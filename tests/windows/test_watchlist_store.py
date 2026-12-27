from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest

from windows_app.store import Store


class WatchlistStoreTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = Store(Path(folder.name) / 'market.db')
        self.store.initialize()

    def test_upgrade_existing_v1_and_reopen_preserve_market_and_watchlist(self):
        old = Store(self.store.path.with_name('existing.db'))
        with closing(sqlite3.connect(old.path)) as db:
            db.executescript('''
                PRAGMA user_version=1;
                CREATE TABLE sessions(day TEXT PRIMARY KEY);
                CREATE TABLE minutes(day TEXT, minute TEXT, symbol TEXT, kind TEXT, value REAL,
                    source TEXT, fetchedAt TEXT, PRIMARY KEY(day, minute, symbol, kind));
                INSERT INTO sessions VALUES('2025-01-02');
                INSERT INTO minutes VALUES('2025-01-02','09:30','total','amount',128000000,
                    'existing','2025-01-02T10:00:00+08:00');
            ''')
        old.initialize()
        self.assertEqual(old.watchlist(), [{'id': None, 'name': '未分组', 'stocks': []}])
        sector = old.add_sector(' 消费 ')
        empty = old.add_sector('空板块')
        old.add_stock('600519.SH', sector, ' 贵州茅台 ')
        old.add_stock('  sz000001 ')
        reopened = Store(old.path)
        reopened.initialize()
        self.assertEqual(reopened.watchlist(), [
            {'id': sector, 'name': '消费', 'stocks': [{'code': '600519', 'name': '贵州茅台'}]},
            {'id': empty, 'name': '空板块', 'stocks': []},
            {'id': None, 'name': '未分组', 'stocks': [{'code': '000001', 'name': ''}]},
        ])
        market = reopened.view(minutes_only=True)
        self.assertEqual(market['sessions'], ['2025-01-02'])
        self.assertEqual(market['minutes'][0]['value'], 128000000)
        with reopened.connect(True) as db:
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0], 1)
            self.assertEqual(db.execute('PRAGMA quick_check').fetchone()[0], 'ok')

    def test_rename_move_delete_group_and_remove_single_stock(self):
        first = self.store.add_sector('自选')
        second = self.store.add_sector('银行')
        self.store.add_stock('000001', first, '平安银行')
        self.store.add_stock('600036', second)
        self.store.rename_sector(first, ' 跟踪 ')
        self.assertEqual(self.store.watchlist()[0]['name'], '跟踪')
        self.store.move_stock('000001.sz', second)
        self.store.move_stock('600036', None)
        self.assertEqual(self.store.watchlist()[0]['stocks'], [])
        self.assertEqual(self.store.watchlist()[1]['stocks'], [{'code': '000001', 'name': '平安银行'}])
        self.store.delete_sector(second)
        self.store.initialize()
        self.assertEqual(self.store.watchlist()[-1]['stocks'], [
            {'code': '000001', 'name': '平安银行'}, {'code': '600036', 'name': ''}])
        self.store.remove_stock('SZ000001')
        self.assertEqual(self.store.watchlist()[-1]['stocks'], [{'code': '600036', 'name': ''}])

    def test_update_stock_changes_name_and_group_together_or_neither(self):
        group = self.store.add_sector('银行')
        self.store.add_stock('000001')
        self.store.update_stock('SZ000001', group, ' 平安银行 ')
        before = self.store.watchlist()
        self.assertEqual(before[0]['stocks'], [{'code': '000001', 'name': '平安银行'}])
        with self.assertRaises(ValueError):
            self.store.update_stock('000001', 999, '新名称')
        with self.assertRaises(ValueError):
            self.store.update_stock('000001', None, '测' * 21)
        self.assertEqual(self.store.watchlist(), before)
        self.store.update_stock('000001', None, '')
        self.assertEqual(self.store.watchlist()[-1]['stocks'], [{'code': '000001', 'name': ''}])

    def test_reorder_existing_database_preserves_colors_market_and_stock_cache(self):
        group = self.store.add_sector('关注')
        self.store.add_stock('600519', group)
        self.store.add_stock('000001')
        self.store.add_stock('600036', group)
        self.store.add_stock('300750', group)
        self.store.save_stock_intraday(dict(code='600036', day='2025-01-06', previous=10,
                                            points={'09:30': 10.1}, source='fixture'))
        self.store.save('minutes', [dict(day='2025-01-06', minute='09:30', symbol='total', kind='amount',
                                         value=1e8, source='fixture', fetchedAt='2025-01-06T10:00:00+08:00')])
        tables = ['watch_sectors', 'watch_stocks', 'minutes', 'stock_intraday']

        def snapshot(db):
            return [db.execute(f'SELECT * FROM {table} ORDER BY rowid').fetchall() for table in tables]

        with self.store.connect() as db:
            db.execute('DROP TRIGGER watch_stock_reset_order')
            db.execute('DROP TABLE watch_stock_order')
            before = snapshot(db)
        self.store.initialize()
        self.assertEqual([s['code'] for s in self.store.watchlist()[0]['stocks']], ['600519', '600036', '300750'])
        self.assertTrue(self.store.reorder_stock('600036.SH', -1))
        self.assertTrue(self.store.reorder_stock('600519', 1))
        reopened = Store(self.store.path)
        reopened.initialize()
        ordered = reopened.watchlist(include_color_index=True)[0]['stocks']
        self.assertEqual([(s['code'], s['color_index']) for s in ordered],
                         [('600036', 1), ('300750', 2), ('600519', 0)])
        self.assertNotIn('color_index', reopened.watchlist()[0]['stocks'][0])
        with reopened.connect(True) as db:
            self.assertEqual(snapshot(db), before)
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0], 1)
            self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(), [])

    def test_reorder_group_isolation_transfers_rename_and_delete(self):
        first = self.store.add_sector('甲')
        second = self.store.add_sector('乙')
        for code, group in [('000001', first), ('600519', second), ('600036', first), ('300750', second)]:
            self.store.add_stock(code, group)

        def codes():
            return [[s['code'] for s in g['stocks']] for g in self.store.watchlist()]

        self.store.reorder_stock('000001', 1)
        self.assertEqual(codes(), [['600036', '000001'], ['600519', '300750'], []])
        self.store.reorder_stock('300750', -1)
        self.store.add_stock('002371', second)
        self.store.update_stock('300750', second, '重命名')
        self.store.move_stock('000001', second)
        self.assertEqual(codes(), [['600036'], ['300750', '600519', '002371', '000001'], []])
        self.store.update_stock('300750', first, '转组')
        self.store.remove_stock('600519')
        self.store.add_stock('600519', second)
        self.assertEqual(codes(), [['600036', '300750'], ['002371', '000001', '600519'], []])
        self.store.move_stock('000001', None)
        self.store.move_stock('600036', None)
        self.store.reorder_stock('600036', -1)
        self.store.delete_sector(first)
        self.assertEqual(codes(), [['002371', '600519'], ['600036', '000001', '300750']])

    def test_invalid_reorder_and_group_boundaries_never_move_other_rows(self):
        self.store.add_stock('000001')
        self.store.add_stock('600036')
        before = self.store.watchlist()
        for offset in (None, 0, True, 1.0, 2, -2, '1'):
            with self.subTest(offset=offset), self.assertRaises(ValueError):
                self.store.reorder_stock('000001', offset)
        with self.assertRaises(ValueError):
            self.store.reorder_stock('600519', 1)
        self.assertFalse(self.store.reorder_stock('000001', -1))
        self.assertFalse(self.store.reorder_stock('600036', 1))
        self.assertEqual(self.store.watchlist(), before)

    def test_invalid_or_duplicate_names_leave_groups_untouched(self):
        group = self.store.add_sector('芯片')
        self.store.add_sector('AI')
        before = self.store.watchlist()
        for invalid in ('', '   ', ' 未分组 ', 'A\nB', '测' * 21, ' ai ', None):
            with self.subTest(invalid=invalid):
                with self.assertRaises(ValueError):
                    self.store.add_sector(invalid)
                with self.assertRaises(ValueError):
                    self.store.rename_sector(group, invalid)
        self.assertEqual(self.store.watchlist(), before)

    def test_invalid_stock_inputs_and_duplicate_code_do_not_overwrite(self):
        group = self.store.add_sector('北交所')
        self.store.add_stock('BJ920001', group, '原名称')
        before = self.store.watchlist()
        for code in ('', '123', '12345a', '1234567', '１２３４５６', 'sz000001.sh', '000001.xx', None, 123456):
            with self.subTest(code=code), self.assertRaises(ValueError):
                self.store.add_stock(code)
        with self.assertRaises(ValueError):
            self.store.add_stock('000001', name='测' * 21)
        with self.assertRaisesRegex(ValueError, '已在自选股'):
            self.store.add_stock('920001.bj', name='新名称')
        self.assertEqual(self.store.watchlist(), before)

    def test_unknown_groups_and_stocks_fail_without_creating_orphans(self):
        self.store.add_sector('自选')
        self.store.add_stock('000001')
        before = self.store.watchlist()
        for group in (None, True, 0, 999, '1', 2**63):
            with self.subTest(group=group):
                with self.assertRaises(ValueError):
                    self.store.rename_sector(group, '新名称')
                with self.assertRaises(ValueError):
                    self.store.delete_sector(group)
                if group is not None:
                    with self.assertRaises(ValueError):
                        self.store.add_stock('000002', group)
                    with self.assertRaises(ValueError):
                        self.store.move_stock('000001', group)
        with self.assertRaises(ValueError):
            self.store.remove_stock('000002')
        with self.assertRaises(ValueError):
            self.store.move_stock('000002', None)
        self.assertEqual(self.store.watchlist(), before)

    def test_market_retention_and_legacy_archive_are_independent(self):
        sector = self.store.add_sector('自选')
        self.store.add_stock('000001', sector)
        before = self.store.watchlist()
        days = ['2025-01-02', '2025-01-03', '2025-01-06', '2025-01-07', '2025-01-08', '2025-01-09']
        self.store.save('minutes', [
            dict(day=day, minute='09:30', symbol='total', kind='amount', value=1e8,
                 source='fixture', fetchedAt='2025-01-09T09:30:00+08:00') for day in days])
        self.assertEqual(self.store.view(minutes_only=True)['sessions'], days[-5:])
        archive = self.store.path.with_suffix('.json')
        self.store.backup_json(archive)
        self.assertEqual(self.store.restore_json(archive), 5)
        self.assertEqual(self.store.watchlist(), before)


if __name__ == '__main__':
    unittest.main()
