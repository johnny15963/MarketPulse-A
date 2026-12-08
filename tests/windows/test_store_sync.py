from datetime import datetime, timedelta
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from windows_app.core import MINUTES, ZONE, phase
from windows_app.schedule import live_due, history_due, milliseconds_to_next_minute, minute_slot
from windows_app.store import Store
from windows_app.sync import SyncEngine


MOMENT = datetime(2026, 11, 30, 16, 0, tzinfo=ZONE)
STAMP = MOMENT.isoformat()
DAYS = sorted((MOMENT.date()-timedelta(days=i)).isoformat() for i in range(42) if (MOMENT-timedelta(days=i)).weekday() < 5)


def record(day, **kw):
    return {'day': day, 'source': 'fixture: unit test', 'fetchedAt': STAMP, **kw}


class Feed:
    def __init__(self):
        self.turn_requests = []
        self.failed = set()
        self.on_turn = lambda day: None

    def calendar(self):
        return DAYS

    def turnover(self, day):
        self.turn_requests.append(day)
        self.on_turn(day)
        if day in self.failed:
            raise OSError('network unavailable')
        return record(day, shYuan=900e9, szYuan=1100e9)

    def financing(self, end):
        return [record(d, balanceYi=18000+i) for i, d in enumerate(DAYS) if d <= end]

    def closes(self, symbol, end):
        return [record(d, symbol=symbol, close=1000+i) for i, d in enumerate(DAYS) if d <= end]

    def cumulative(self):
        return [record(d, minute=m, symbol=s, kind='amount', value=(i+1)*1e8) for d in DAYS[-2:] for s in ('sh000001', 'sz399001') for i,m in enumerate(MINUTES)]

    def strength(self, symbol):
        return [record(DAYS[-1], minute=m, symbol=symbol, kind='percent', value=i/100) for i,m in enumerate(MINUTES)]


class StoreAndSyncTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.folder = Path(self.temp.name)
        self.store = Store(self.folder/'market.db')
        self.store.initialize()
        self.feed = Feed()
        self.engine = SyncEngine(self.store, self.feed, clock=lambda: MOMENT)

    def tearDown(self):
        self.temp.cleanup()

    def test_empty_initialization_and_missing_only_resume(self):
        self.engine.run('history', revise_recent=False)
        self.assertEqual(set(self.feed.turn_requests), set(DAYS[-20:]))
        self.assertEqual(len(self.store.view(moment=MOMENT)['turnovers']), 20)
        self.feed.turn_requests.clear()
        self.engine.run('history', revise_recent=False)
        self.assertEqual(self.feed.turn_requests, [])
        with self.store.connect(True) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM turnovers').fetchone()[0],20)

    def test_failed_date_only_retried_and_valid_revision_retained(self):
        missing = DAYS[-4]
        self.feed.failed = {missing}
        self.engine.run('history', revise_recent=False)
        self.assertEqual(len(self.store.view(moment=MOMENT)['turnovers']),19)
        self.feed.failed.clear()
        self.feed.turn_requests.clear()
        self.engine.run('history', revise_recent=False)
        self.assertEqual(self.feed.turn_requests,[missing])
        self.feed.failed = set(DAYS[-2:])
        self.engine.run('history', revise_recent=True)
        self.assertEqual(len(self.store.view(moment=MOMENT)['turnovers']),20)

    def test_interrupted_batches_resume_without_restarting(self):
        stop = threading.Event()
        self.feed.on_turn = lambda day: stop.set() if len(self.feed.turn_requests)==4 else None
        SyncEngine(self.store,self.feed,clock=lambda:MOMENT,stop_event=stop).run('history',revise_recent=False)
        self.assertEqual(len(self.store.view(moment=MOMENT)['turnovers']),3)
        self.feed.on_turn = lambda day: None
        self.feed.turn_requests.clear()
        self.engine.run('history', revise_recent=False)
        self.assertEqual(len(self.feed.turn_requests),17)

    def test_not_yet_closed_is_not_formal_daily_value(self):
        midday = MOMENT.replace(hour=11)
        SyncEngine(self.store,self.feed,clock=lambda:midday).run('history',revise_recent=False)
        data = self.store.all_records()
        for table in ('turnovers','financing','closes'):
            self.assertFalse(any(r['day']==DAYS[-1] for r in data[table]))

    def test_minutes_upsert_and_short_response_retains_tail(self):
        self.engine.run('live')
        original = self.store.all_records()['minutes']
        self.engine.run('live')
        self.assertEqual(len(self.store.all_records()['minutes']),len(original))
        self.store.save('minutes',original[:2])
        self.assertEqual(len(self.store.all_records()['minutes']),len(original))
        broken = dict(original[0],value=1e15)
        with self.assertRaises(ValueError):
            self.store.save('minutes',[broken])
        self.assertEqual(self.store.all_records()['minutes'], original)

    @patch('windows_app.store.now', return_value=MOMENT)
    def test_startup_prunes_legacy_minutes_without_removing_daily_records(self, _clock):
        days = DAYS[-7:]
        self.store.sessions(days)
        self.store.save('turnovers', [record(days[0], shYuan=1e12, szYuan=1e12)])
        with self.store.connect() as db:
            db.executemany('INSERT INTO minutes VALUES(?,?,?,?,?,?,?)',
                           ((day, '09:30', 'total', 'amount', 1e8, 'legacy', STAMP) for day in days))
        local = self.store.view(selected=days[0], moment=MOMENT, minutes_only=True)
        self.assertEqual(local['day'], days[-1])
        self.assertEqual(local['sessions'], days[-5:])
        self.store.initialize()
        records = self.store.all_records()
        self.assertEqual([row['day'] for row in records['minutes']], days[-5:])
        self.assertEqual(records['sessions'], days)
        self.assertEqual([row['day'] for row in records['turnovers']], days[:1])

    @patch('windows_app.store.now', return_value=MOMENT)
    def test_writes_roll_the_window_and_old_data_cannot_reenter(self, _clock):
        days = DAYS[-6:]
        rows = [record(day, minute='09:30', symbol='total', kind='amount', value=1e8) for day in days]
        self.store.save('minutes', rows[:-1])
        self.store.save('minutes', rows[-1:])
        self.store.save('minutes', rows[:1])
        self.assertEqual(self.store.all_records()['minutes'], rows[-5:])

        archive = self.store.all_records()
        archive['minutes'] = rows
        path = self.folder / 'legacy.json'
        path.write_text(json.dumps(archive), encoding='utf-8')
        self.assertEqual(self.store.restore_json(path), 5)
        self.assertEqual(self.store.all_records()['minutes'], rows[-5:])
        oldest = self.store.view(selected=days[-5], moment=MOMENT, minutes_only=True)
        self.assertEqual(oldest['previous'], days[-6])
        self.assertEqual(oldest['minutes'], rows[-5:-4])

    def test_backup_restore_offline_restart_and_newer_record(self):
        self.engine.run('history')
        self.engine.run('live')
        backup = self.folder/'backup.json'
        self.store.backup_json(backup)
        other = Store(self.folder/'restored.db')
        other.initialize()
        other.restore_json(backup)
        self.assertEqual(other.view(moment=MOMENT)['minutes'],self.store.view(moment=MOMENT)['minutes'])
        row = dict(other.all_records()['financing'][-1],balanceYi=99999,fetchedAt='2026-12-01T12:00:00Z')
        other.save('financing',[row])
        other.restore_json(backup)
        self.assertEqual(other.all_records()['financing'][-1]['balanceYi'],99999)
        reopened = Store(other.path)
        reopened.initialize()
        self.assertEqual(len(reopened.view(moment=MOMENT)['turnovers']),20)
        with reopened.connect(True) as db:
            self.assertEqual(db.execute('PRAGMA quick_check').fetchone()[0],'ok')

    def test_invalid_restore_atomic_and_database_not_backup_destination(self):
        self.engine.run('live')
        backup = self.folder/'bad.json'
        before = self.store.all_records()['minutes']
        a=self.store.all_records()
        a['minutes'][0]['value']=1e16
        backup.write_text(json.dumps(a),encoding='utf-8')
        with self.assertRaises(ValueError):
            self.store.restore_json(backup)
        self.assertEqual(before,self.store.all_records()['minutes'])
        with self.assertRaises(ValueError):
            self.store.backup_json(self.store.path)

    def test_new_day_retains_all_old_records_and_historical_window(self):
        self.engine.run('history',revise_recent=False)
        next_day=MOMENT+timedelta(days=1)
        self.store.sessions([next_day.date().isoformat()])
        self.store.save('turnovers',[record(next_day.date().isoformat(),shYuan=1e12,szYuan=1e12)])
        self.assertEqual(len(self.store.view(moment=next_day)['turnovers']),20)
        self.assertEqual(len(self.store.all_records()['turnovers']),21)
        old = DAYS[-10]
        self.engine.run('history',selected=old,revise_recent=False)
        self.assertEqual(len(self.store.view(old,MOMENT)['turnovers']),20)
        self.assertGreater(len(self.store.all_records()['turnovers']),21)

class ScheduleTests(unittest.TestCase):
    def test_automatic_refresh_uses_wall_clock_boundaries(self):
        morning=MOMENT.replace(hour=10)
        launch=morning.replace(second=43,microsecond=750000)
        self.assertEqual(milliseconds_to_next_minute(launch), 16250)
        self.assertEqual(milliseconds_to_next_minute(morning), 60000)
        self.assertEqual(milliseconds_to_next_minute(morning.replace(second=59,microsecond=999999)), 1)
        self.assertFalse(live_due(launch, None))
        self.assertFalse(live_due(morning, minute_slot(launch)))
        self.assertTrue(live_due(morning.replace(minute=1), minute_slot(launch)))
        self.assertFalse(live_due(morning.replace(hour=12), None))
        self.assertTrue(live_due(morning.replace(hour=13), None))
        self.assertTrue(live_due(morning.replace(hour=15,minute=5), None))
        self.assertFalse(live_due(morning.replace(hour=15,minute=6), None))
        self.assertFalse(live_due(morning-timedelta(days=1), None))

    def test_daily_fifteen_minutes_and_initial(self):
        self.assertTrue(history_due(MOMENT,None,0,True))
        self.assertFalse(history_due(MOMENT,0,899,True))
        self.assertTrue(history_due(MOMENT,0,900,True))
        self.assertFalse(history_due(MOMENT.replace(hour=12),0,900,False))


if __name__=='__main__':
    unittest.main()
