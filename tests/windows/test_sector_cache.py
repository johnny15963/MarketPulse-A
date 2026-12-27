from datetime import datetime
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from windows_app.store import Store


class SectorCacheTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = Store(Path(temp.name) / 'market.db')
        self.store.initialize()
        self.bank = self.store.add_sector('银行')
        self.other = self.store.add_sector('观察')
        self.store.add_stock('000001', self.bank, '自定义名称')
        self.store.add_stock('600036', self.bank)
        self.series = dict(code='000001', name='平安银行', day='2025-01-06', previous=12.05,
                           points={'09:31': 12.12, '09:30': 12.01}, source='腾讯行情')

    def test_upgrade_and_restart_preserve_existing_market_data_and_user_names(self):
        days = ['2025-01-02', '2025-01-03', '2025-01-06', '2025-01-07', '2025-01-08']
        self.store.save('minutes', [
            dict(day=day, minute='09:30', symbol='total', kind='amount', value=2e8,
                 source='fixture', fetchedAt='2025-01-08T10:00:00+08:00') for day in days])
        with self.store.connect() as db:
            db.execute('DROP TABLE stock_intraday')  # Simulate v1.5.0 schema in the temporary DB.
        before = self.store.view(minutes_only=True)
        watchlist = self.store.watchlist()
        self.store.initialize()
        self.assertEqual(self.store.sector_intraday(self.bank), {})
        self.assertTrue(self.store.save_stock_intraday(dict(self.series, day='2025-01-09')))
        reopened = Store(self.store.path)
        reopened.initialize()
        result = reopened.sector_intraday(self.bank)
        self.assertEqual(list(result), ['000001'])
        row = result['000001']
        self.assertIsNotNone(datetime.fromisoformat(row.pop('fetchedAt')).tzinfo)
        self.assertEqual(row, dict(self.series, day='2025-01-09'))
        self.assertEqual(list(row['points']), ['09:30', '09:31'])
        self.assertEqual(reopened.watchlist(), watchlist)
        self.assertEqual(reopened.view(minutes_only=True), before)
        with reopened.connect(True) as db:
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0], 1)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM sessions').fetchone()[0], 5)
            self.assertEqual(db.execute('PRAGMA quick_check').fetchone()[0], 'ok')

    def test_same_day_merges_short_response_and_replaces_reference_only_with_full_coverage(self):
        self.store.save_stock_intraday(self.series)
        self.store.save_stock_intraday(dict(self.series, points={'09:30': 12.03}))
        merged = self.store.sector_intraday(self.bank)['000001']
        self.assertEqual(merged['points'], {'09:30': 12.03, '09:31': 12.12})
        corrected = dict(self.series, previous=12.1, points={'09:32': 12.2})
        self.assertFalse(self.store.save_stock_intraday(corrected))
        self.assertEqual(self.store.sector_intraday(self.bank)['000001'], merged)
        self.assertTrue(self.store.save_stock_intraday(dict(self.series, previous=12.1)))
        updated = self.store.sector_intraday(self.bank)['000001']
        self.assertEqual(updated['previous'], 12.1)
        self.assertEqual(updated['points'], self.series['points'])

    def test_rollover_discards_prior_session_points_and_rejects_delayed_response(self):
        self.store.save_stock_intraday(self.series)
        next_day = dict(self.series, day='2025-01-07', points={'09:30': 12.5})
        self.assertTrue(self.store.save_stock_intraday(next_day))
        self.assertFalse(self.store.save_stock_intraday(self.series))
        saved = self.store.sector_intraday(self.bank)['000001']
        self.assertEqual(saved['day'], next_day['day'])
        self.assertEqual(saved['points'], next_day['points'])
        with self.store.connect(True) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM stock_intraday').fetchone()[0], 1)

    def test_cache_follows_membership_and_is_removed_only_with_stock(self):
        self.store.save_stock_intraday(dict(self.series, code='600036', name=''))
        self.store.save_stock_intraday(self.series)
        self.assertEqual(list(self.store.sector_intraday(self.bank)), ['000001', '600036'])
        self.assertEqual(self.store.sector_intraday(self.other), {})
        self.store.move_stock('000001', self.other)
        self.assertEqual(list(self.store.sector_intraday(self.bank)), ['600036'])
        self.assertEqual(list(self.store.sector_intraday(self.other)), ['000001'])
        self.store.delete_sector(self.other)
        self.store.move_stock('000001', self.bank)
        self.assertIn('000001', self.store.sector_intraday(self.bank))
        self.store.remove_stock('000001')
        self.assertFalse(self.store.save_stock_intraday(self.series))
        self.store.add_stock('000001', self.bank)
        self.assertEqual(list(self.store.sector_intraday(self.bank)), ['600036'])
        with self.store.connect(True) as db:
            self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(), [])

    @patch('windows_app.store.now', return_value=datetime.fromisoformat('2025-01-06T10:00:01+08:00'))
    def test_bad_data_does_not_overwrite_valid_snapshot(self, clock):
        self.store.save_stock_intraday(self.series)
        expected = self.store.sector_intraday(self.bank)
        for invalid in (dict(code='abc'), dict(day='2025-01-07'), dict(day='2025-01-05'),
                        dict(day='2025-02-31'), dict(previous=0), dict(previous=float('nan')),
                        dict(source=' '), dict(points={}), dict(points={'09:30': True}),
                        dict(points={'09:30': -1}), dict(points={'10:01': 1}),
                        dict(day='2025-01-03', points={'12:30': 1}),
                        dict(points={'09:30': float('inf')})):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.store.save_stock_intraday(dict(self.series, **invalid))
        self.assertEqual(self.store.sector_intraday(self.bank), expected)
