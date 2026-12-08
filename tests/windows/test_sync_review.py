import json
from concurrent.futures import CancelledError
from datetime import date, datetime, timedelta
from pathlib import Path
import tempfile
import unittest

from windows_app.core import ZONE, archive_validate, completed
from windows_app.store import Store
from windows_app.sync import SyncEngine


MOMENT = datetime(2026, 11, 30, 16, tzinfo=ZONE)
STAMP = MOMENT.isoformat()
DAYS = [(date(2026, 11, 3) + timedelta(days=i)).isoformat() for i in range(28)
        if (date(2026, 11, 3) + timedelta(days=i)).weekday() < 5]


class FakeFeed:
    def __init__(self):
        self.turnover_requests = []

    def calendar(self):
        return DAYS

    def financing(self, end):
        return [dict(day=d, balanceYi=21000, source='test finance', fetchedAt=STAMP) for d in DAYS[:-1]]

    def closes(self, symbol, end):
        return [dict(day=d, symbol=symbol, close=100, source='test close', fetchedAt=STAMP) for d in DAYS[:-1]]

    def turnover(self, day):
        self.turnover_requests.append(day)
        return dict(day=day, shYuan=100_000_000, szYuan=200_000_000, source='test exchange', fetchedAt=STAMP)


class SyncReviewTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.folder = Path(self.temporary.name)
        self.store = Store(self.folder / 'market.sqlite3')
        self.store.initialize()

    def marks(self, store=None):
        with (store or self.store).connect(True) as db:
            return {(r['category'], r['day']): dict(r) for r in db.execute('SELECT * FROM marks')}

    def test_successful_bulk_request_keeps_last_day_pending(self):
        feed = FakeFeed()
        SyncEngine(self.store, feed, clock=lambda: MOMENT).run('history')
        marks = self.marks()
        self.assertEqual(len(DAYS), 20)
        for category in ('financing', 'close:800005', 'close:830000', 'close:883421'):
            self.assertEqual(marks[(category, DAYS[-1])]['status'], 'pending')
            self.assertEqual(marks[(category, DAYS[-2])]['status'], 'ready')
        self.assertEqual(len(self.store.view(moment=MOMENT)['financing']), 19)

    def test_resume_skips_saved_turnovers_without_duplicate_rows(self):
        feed = FakeFeed()
        engine = SyncEngine(self.store, feed, clock=lambda: MOMENT)
        engine.run('history')
        feed.turnover_requests.clear()
        engine.run('history', revise_recent=False)
        self.assertEqual(feed.turnover_requests, [])
        with self.store.connect(True) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM turnovers').fetchone()[0], 20)
            self.assertEqual(db.execute('SELECT count(*) FROM financing').fetchone()[0], 19)
        self.assertEqual(self.marks()[('financing', DAYS[-1])]['status'], 'pending')

    def test_cancelled_feed_is_paused_not_reported_as_source_failure(self):
        class CancelledFeed:
            def cumulative(self):
                raise CancelledError()
        SyncEngine(self.store, CancelledFeed(), clock=lambda: MOMENT).run('live')
        marks = self.marks()
        self.assertEqual(marks[('job:live', DAYS[-1])]['status'], 'paused')
        self.assertNotIn(('minutes', DAYS[-1]), marks)

    def test_feed_failure_preserves_valid_rows_and_explains_http_error(self):
        self.store.save('financing', [dict(day=DAYS[-1], balanceYi=123, source='cached', fetchedAt=STAMP)])
        engine = SyncEngine(self.store, FakeFeed(), clock=lambda: MOMENT)
        def fails():
            raise ValueError('d.10jqka.com.cn 返回 HTTP 404')
        self.assertFalse(engine.attempt('financing', DAYS[-1], fails))
        self.assertEqual(self.store.view(moment=MOMENT)['financing'][0]['balanceYi'], 123)
        self.assertIn('HTTP 404', self.marks()[('financing', DAYS[-1])]['message'])

    def seed_mark(self, store, category='financing', day=DAYS[-1], status='pending', checked='2026-11-30T10:00:00+08:00'):
        with store.connect() as db:
            db.execute('INSERT OR REPLACE INTO marks VALUES(?,?,?,?,?)', (category, day, status, '实际披露日期暂缺', checked))

    def test_backup_retains_disclosure_marks_and_omits_active_jobs(self):
        self.store.sessions(DAYS)
        self.seed_mark(self.store)
        self.seed_mark(self.store, category='job:history', status='running')
        backup = self.folder / 'backup.json'
        self.store.backup_json(backup)
        archive = json.loads(backup.read_text(encoding='utf-8'))
        self.assertEqual(len(archive['marks']), 1)
        self.assertEqual(archive['marks'][0]['status'], 'pending')
        other = Store(self.folder / 'restore.sqlite3')
        other.initialize()
        other.restore_json(backup)
        self.assertEqual(self.marks(other)[('financing', DAYS[-1])]['message'], '实际披露日期暂缺')
        self.assertNotIn(('job:history', DAYS[-1]), self.marks(other))

    def test_restore_marks_uses_real_timestamp_order_and_skips_imported_jobs(self):
        self.store.sessions(DAYS)
        self.seed_mark(self.store, status='ready', checked='2026-11-30T10:00:00+08:00')
        archive = self.store.all_records()
        archive['marks'][0].update(status='pending', checkedAt='2026-11-30T01:00:00Z')
        archive['marks'].append(dict(category='job:live', day=DAYS[-1], status='running', message='foreign process', checkedAt=STAMP))
        backup = self.folder / 'incoming.json'
        backup.write_text(json.dumps(archive), encoding='utf-8')
        self.store.restore_json(backup)
        self.assertEqual(self.marks()[('financing', DAYS[-1])]['status'], 'ready')
        self.assertNotIn(('job:live', DAYS[-1]), self.marks())
        archive['marks'][0].update(status='cached', checkedAt='2026-11-30T03:00:00Z')
        backup.write_text(json.dumps(archive), encoding='utf-8')
        self.store.restore_json(backup)
        self.assertEqual(self.marks()[('financing', DAYS[-1])]['status'], 'cached')

    def test_invalid_mark_aborts_restore_before_any_new_data(self):
        self.store.sessions(DAYS)
        archive = self.store.all_records()
        archive['financing'] = [dict(day=DAYS[-1], balanceYi=21000, source='imported', fetchedAt=STAMP)]
        archive['marks'] = [dict(category='financing', day=DAYS[-1], status='pending', message='missing', checkedAt='2026-11-30T16:00:00')]
        backup = self.folder / 'invalid.json'
        backup.write_text(json.dumps(archive), encoding='utf-8')
        with self.assertRaisesRegex(ValueError, '时区'):
            self.store.restore_json(backup)
        self.assertEqual(self.store.view(moment=MOMENT)['financing'], [])
        archive['marks'][0]['checkedAt'] = STAMP
        archive['marks'].append(dict(archive['marks'][0]))
        with self.assertRaisesRegex(ValueError, '主键重复'):
            archive_validate(archive)

    def test_year_backup_filters_marks_and_legacy_empty_marks_remain_compatible(self):
        self.seed_mark(self.store, day='2025-11-28')
        self.seed_mark(self.store, day=DAYS[-1])
        archive = self.store.all_records('2026')
        self.assertEqual([r['day'] for r in archive['marks']], [DAYS[-1]])
        archive.pop('marks')
        archive_validate(archive)

    def test_closed_day_comparison_uses_shanghai_not_input_timezone(self):
        self.assertFalse(completed('2026-11-30', datetime.fromisoformat('2026-11-30T06:59:00+00:00')))
        self.assertTrue(completed('2026-11-30', datetime.fromisoformat('2026-11-30T07:00:00+00:00')))


if __name__ == '__main__':
    unittest.main()
