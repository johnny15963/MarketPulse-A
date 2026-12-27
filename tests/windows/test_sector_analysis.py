from concurrent.futures import Future
from datetime import datetime
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, Qt, Signal
from PySide6.QtGui import QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QCheckBox, QStyle, QStyleOptionButton

from windows_app.analysis_chart import percent_ticks, traces_for_day
from windows_app.app import Controller
from windows_app.core import MINUTES
from windows_app.sector_analysis import SectorAnalysisPage
from windows_app.store import Store
from windows_app.ui import MainWindow


def sample(code, previous=10, day='2025-01-06', **options):
    return dict({'code': code, 'name': '行情名称', 'day': day, 'previous': previous,
                 'source': 'fixture', 'points': {'09:30': previous * 1.03, '09:31': previous * .98,
                                                '11:30': previous, '13:01': previous * 1.01}},
                **options)


class AppState(QObject):
    applicationStateChanged = Signal(object)
    aboutToQuit = Signal()

    def applicationState(self):
        return Qt.ApplicationState.ApplicationActive


class AnalysisTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(Path(tmp.name) / 'market.db')
        self.store.initialize()
        self.window = MainWindow()
        self.app = AppState()
        self.controller = Controller(self.app, self.window, self.store, offline=True)
        self.controller.timer.stop()
        self.window.show()
        self.qt.processEvents()
        self.page = self.window.analysis_page
        self.combo = self.page.sector_combo

    def tearDown(self):
        self.controller.shutdown()
        self.window.close()
        self.window.deleteLater()
        self.qt.sendPostedEvents(self.window, QEvent.Type.DeferredDelete)

    def tab(self, index):
        tabs = self.window.tabs
        QTest.mouseClick(tabs, Qt.MouseButton.LeftButton, pos=tabs.tabRect(index).center())
        self.qt.processEvents()
        self.assertEqual(self.window.pages.currentIndex(), index)

    def click_dot(self, row):
        toggle = self.page.legend.cellWidget(row, 0)
        self.assertIsInstance(toggle, QCheckBox)
        option = QStyleOptionButton()
        toggle.initStyleOption(option)
        dot = toggle.style().subElementRect(QStyle.SubElement.SE_CheckBoxIndicator, option, toggle)
        QTest.mouseClick(toggle, Qt.MouseButton.LeftButton, pos=dot.center())
        self.qt.processEvents()

    def legend_labels(self):
        legend = self.page.legend
        result = []
        for row in range(legend.rowCount()):
            box = legend.cellWidget(row, 0)
            color = box.palette().color(box.foregroundRole()).name()
            result.append((box.text(), color, [legend.item(row, col).text() for col in range(1, 5)]))
        return result

    def click_header(self, column=4):
        header = self.page.legend.horizontalHeader()
        x = header.sectionViewportPosition(column) + header.sectionSize(column) // 2
        QTest.mouseClick(header.viewport(), Qt.MouseButton.LeftButton, pos=QPoint(x, header.height() // 2))
        self.qt.processEvents()

    def legend_codes(self):
        table = self.page.legend
        return [table.item(row, 1).text() for row in range(table.rowCount())]

    def legend_state(self):
        table = self.page.legend
        return {cells[0]: (color, table.cellWidget(row, 0).isChecked())
                for row, (_, color, cells) in enumerate(self.legend_labels())}

    def test_change_header_cycles_numeric_rank_and_watchlist_with_ties_and_missing(self):
        sector = self.store.add_sector('排行')
        manual = ['000001', '600519', '300750', '002371', '688981']
        for code, price in zip(manual, (10.2, None, 9.8, 11, 10.2)):
            self.store.add_stock(code, sector)
            if price:
                self.store.save_stock_intraday(sample(code, points={'09:30': price}))
        self.tab(2)
        descending = ['002371', '000001', '688981', '300750', '600519']
        ascending = ['300750', '000001', '688981', '002371', '600519']
        self.assertEqual(self.legend_codes(), descending)
        self.click_header(3)
        self.assertEqual(self.legend_codes(), descending)
        self.click_dot(0)
        self.assertEqual(self.page.hidden_codes, {'002371'})
        original = self.legend_state()
        for label, expected in [('▲', ascending), ('自选', manual), ('▼', descending)]:
            self.click_header()
            self.assertIn(label, self.page.legend.horizontalHeaderItem(4).text())
            self.assertEqual(self.legend_codes(), expected)
            self.assertEqual(self.legend_state(), original)
            self.assertEqual(self.page.chart.visible_rows, (0, 2, 4))
        self.page.deselect_all_button.click()
        self.click_header()
        self.click_dot(0)
        self.assertEqual(self.page.chart.visible_rows, (2,))
        self.page.select_all_button.click()
        self.assertTrue(all(checked for _, checked in self.legend_state().values()))

    def test_rank_tracks_cursor_and_latest_refresh_without_reassigning_dots(self):
        sector = self.store.add_sector('盘中')
        for code, points in [('000001', {'09:30': 10.3, '09:31': 10.1}),
                             ('600519', {'09:30': 10.1, '09:31': 10.5}),
                             ('300750', {'09:31': 10.2})]:
            self.store.add_stock(code, sector)
            self.store.save_stock_intraday(sample(code, points=points))
        self.tab(2)
        self.click_dot(0)
        state = self.legend_state()
        self.page.chart.select_minute('09:30')
        self.assertEqual(self.legend_codes(), ['000001', '600519', '300750'])
        self.assertEqual(self.page.legend.item(2, 4).text(), '—')
        self.assertEqual(self.legend_state(), state)
        self.page.chart.select_minute('')
        self.assertEqual(self.legend_codes(), ['600519', '300750', '000001'])
        self.store.save_stock_intraday(sample('600519', points={'09:32': 9.8}))
        self.page._read_cache()
        self.page._render()
        self.assertEqual(self.legend_codes(), ['300750', '000001', '600519'])
        self.assertEqual(self.legend_state(), state)
        self.assertEqual(self.page.legend.item(2, 4).text(), '-2.00%')
        self.page.legend.cellEntered.emit(0, 1)
        self.assertEqual(self.page.chart.highlight, 2)
        self.click_dot(2)
        self.assertEqual(self.page.chart.visible_rows, (0, 1, 2))

    def test_watchlist_order_follows_moves_while_colors_and_hidden_codes_stay_put(self):
        sector = self.store.add_sector('排序')
        for code, price in [('000001', 9.9), ('600519', 10.8), ('300750', 10.2)]:
            self.store.add_stock(code, sector)
            self.store.save_stock_intraday(sample(code, points={'09:30': price}))
        self.tab(2)
        self.click_dot(0)
        self.click_header()
        self.click_header()
        original = self.legend_state()
        self.tab(1)
        self.store.reorder_stock('600519', -1)
        self.tab(2)
        self.assertEqual(self.legend_codes(), ['600519', '000001', '300750'])
        self.assertEqual(self.legend_state(), original)
        self.assertEqual(self.page.chart.visible_rows, (1, 2))
        reopened = SectorAnalysisPage()
        self.addCleanup(reopened.deleteLater)
        reopened.bind(Store(self.store.path), offline=True)
        reopened.enter()
        self.assertEqual([t.code for t in reopened.chart.traces], self.legend_codes())
        self.assertEqual([t.color for t in reopened.chart.traces], [original[c][0] for c in self.legend_codes()])
        self.assertEqual([reopened.legend.item(i, 1).text() for i in range(3)], ['600519', '300750', '000001'])

    def test_bulk_selection_includes_offscreen_and_missing_rows_and_redraws_once(self):
        sector = self.store.add_sector('观察')
        for i in range(12):
            code = f'{i + 1:06d}'
            self.store.add_stock(code, sector)
            if i != 10:
                self.store.save_stock_intraday(sample(code))
        self.tab(2)
        chart, legend = self.page.chart, self.page.legend
        select, clear = self.page.select_all_button, self.page.deselect_all_button
        self.assertEqual((select.text(), clear.text()), ('全选', '全不选'))
        self.assertGreater(legend.verticalScrollBar().maximum(), 0)
        initial = self.legend_labels()
        self.assertFalse(select.isEnabled())
        self.assertTrue(clear.isEnabled())
        with patch.object(chart, 'set_hidden', wraps=chart.set_hidden) as redraw:
            QTest.mouseClick(clear, Qt.MouseButton.LeftButton)
            redraw.assert_called_once()
        self.assertTrue(select.isEnabled())
        self.assertFalse(clear.isEnabled())
        self.assertEqual(chart.visible_rows, ())
        self.assertTrue(all(not legend.cellWidget(i, 0).isChecked() for i in range(12)))
        self.assertEqual(self.legend_labels(), initial)
        self.click_dot(0)
        self.click_dot(1)
        self.assertEqual(chart.visible_rows, (0, 1))
        self.assertTrue(select.isEnabled() and clear.isEnabled())
        with patch.object(chart, 'set_hidden', wraps=chart.set_hidden) as redraw:
            QTest.mouseClick(select, Qt.MouseButton.LeftButton)
            redraw.assert_called_once()
        self.assertFalse(select.isEnabled())
        self.assertTrue(clear.isEnabled())
        self.assertTrue(all(legend.cellWidget(i, 0).isChecked() for i in range(12)))
        self.assertEqual(chart.visible_rows, (*range(10), 11))
        self.assertEqual(self.legend_labels(), initial)

    def test_bulk_selection_is_per_sector_and_survives_refresh(self):
        one = self.store.add_sector('第一组')
        two = self.store.add_sector('第二组')
        self.store.add_sector('空组')
        for code, group in [('000001', one), ('600519', one), ('300750', two)]:
            self.store.add_stock(code, group)
            self.store.save_stock_intraday(sample(code))
        self.tab(2)
        select, clear = self.page.select_all_button, self.page.deselect_all_button
        QTest.mouseClick(clear, Qt.MouseButton.LeftButton)
        self.click_dot(1)
        self.page._render()
        self.assertEqual(self.page.chart.visible_rows, (1,))
        self.combo.setCurrentIndex(1)
        self.assertEqual(self.page.chart.visible_rows, (0,))
        QTest.mouseClick(clear, Qt.MouseButton.LeftButton)
        self.combo.setCurrentIndex(0)
        self.assertEqual(self.page.chart.visible_rows, (1,))
        QTest.mouseClick(select, Qt.MouseButton.LeftButton)
        self.combo.setCurrentIndex(1)
        self.assertEqual(self.page.chart.visible_rows, ())
        self.assertTrue(select.isEnabled())
        self.assertFalse(clear.isEnabled())
        self.combo.setCurrentIndex(2)
        self.assertFalse(select.isEnabled() or clear.isEnabled())

    def test_stock_dots_toggle_lines_and_axis_without_changing_legend(self):
        group = self.store.add_sector('对比')
        self.store.add_stock('000001', group, '平安银行')
        self.store.add_stock('600519', group, '贵州茅台')
        self.store.save_stock_intraday(sample('000001'))
        self.store.save_stock_intraday(sample('600519', points={'09:30': 10.1, '09:31': 10.9}))
        self.tab(2)
        chart, legend = self.page.chart, self.page.legend

        initial = self.legend_labels()
        self.assertEqual(chart.visible_rows, (0, 1))
        self.assertEqual(self.legend_codes(), ['600519', '000001'])
        maotai, bank = 0, 1
        for row, line in enumerate(reversed(chart.traces)):
            self.assertTrue(legend.cellWidget(row, 0).isChecked())
            self.assertIn(line.name, initial[row][0])
            self.assertEqual(initial[row][1], line.color)
        ticks = chart.ticks
        legend.cellEntered.emit(maotai, 1)
        self.assertEqual(chart.highlight, 1)
        self.click_dot(maotai)
        self.assertEqual(chart.visible_rows, (0,))
        self.assertEqual(chart.highlight, -1)
        self.assertLess(chart.ticks[-1], ticks[-1])
        self.assertFalse(legend.cellWidget(maotai, 0).isChecked())
        self.assertEqual(self.legend_labels(), initial)
        legend.cellEntered.emit(maotai, 1)
        self.assertEqual(chart.highlight, -1)

        QTest.keyClick(legend.cellWidget(bank, 0), Qt.Key.Key_Space)
        self.assertEqual(chart.visible_rows, ())
        self.assertIn('圆点', chart.message)
        self.assertEqual(self.legend_labels(), initial)
        self.click_dot(maotai)
        self.assertEqual(chart.visible_rows, (1,))
        self.assertFalse(chart.message)
        self.click_dot(bank)
        self.assertEqual(chart.visible_rows, (0, 1))
        self.assertEqual(chart.ticks, ticks)
        self.assertEqual(self.legend_labels(), initial)

    def test_stock_dots_distinguish_no_data_from_all_hidden(self):
        group = self.store.add_sector('观察')
        self.store.add_stock('000001', group)
        self.store.add_stock('600519', group)
        self.store.save_stock_intraday(sample('000001'))
        self.tab(2)
        chart = self.page.chart
        self.assertEqual(chart.visible_rows, (0,))
        self.assertTrue(self.page.legend.cellWidget(1, 0).isChecked())
        self.click_dot(0)
        self.assertEqual(chart.visible_rows, ())
        self.assertIn('暂无', chart.message)
        self.click_dot(1)
        self.assertIn('隐藏', chart.message)
        self.click_dot(0)
        self.assertEqual(chart.visible_rows, (0,))
        self.assertFalse(chart.message)

    def test_stock_dots_follow_codes_across_refresh_and_sector_changes_for_this_session(self):
        first = self.store.add_sector('第一组')
        second = self.store.add_sector('第二组')
        for code, group in [('000001', first), ('600519', first), ('300750', second)]:
            self.store.add_stock(code, group)
            self.store.save_stock_intraday(sample(code))
        self.tab(2)
        self.click_dot(1)

        def refreshed(func, code):
            future = Future()
            future.set_result(sample(code, points={'14:00': 10.5}))
            return future

        self.page.pool = Mock()
        self.page.pool.submit.side_effect = refreshed
        self.page.offline = False
        self.page.set_active(True)
        self.page._collect()
        self.page.set_active(False)
        self.assertEqual(self.page.chart.visible_rows, (0,))
        self.assertEqual(self.page.legend.item(1, 3).text(), '10.50')
        self.combo.setCurrentIndex(1)
        self.assertTrue(self.page.legend.cellWidget(0, 0).isChecked())
        self.assertEqual(self.page.chart.visible_rows, (0,))
        self.combo.setCurrentIndex(0)
        self.assertFalse(self.page.legend.cellWidget(1, 0).isChecked())
        self.assertEqual(self.page.chart.visible_rows, (0,))

        self.tab(1)
        self.store.move_stock('000001', second)
        self.store.add_stock('002371', first)
        self.store.save_stock_intraday(sample('002371'))
        self.tab(2)
        self.assertEqual(self.page.legend.item(0, 1).text(), '600519')
        self.assertFalse(self.page.legend.cellWidget(0, 0).isChecked())
        self.assertTrue(self.page.legend.cellWidget(1, 0).isChecked())
        self.assertEqual(self.page.chart.visible_rows, (1,))
        reopened = SectorAnalysisPage()
        self.addCleanup(reopened.deleteLater)
        reopened.bind(self.store, offline=True)
        reopened.enter()
        self.assertEqual(reopened.chart.visible_rows, (0, 1))
        self.assertTrue(all(reopened.legend.cellWidget(row, 0).isChecked() for row in (0, 1)))

    def test_group_membership_refreshes_on_return_and_keeps_selection_by_id(self):
        self.assertEqual(self.window.tabs.currentIndex(), 0)
        self.tab(2)
        self.assertEqual(self.combo.count(), 0)
        self.assertIn('新建板块', self.page.chart.message)
        QTest.mouseClick(self.page.manage_button, Qt.MouseButton.LeftButton)
        self.assertEqual(self.window.tabs.currentIndex(), 1)
        empty = self.store.add_sector('空板块')
        first = self.store.add_sector('消费')
        second = self.store.add_sector('观察')
        self.store.add_stock('600519', first)
        self.store.add_stock('000001')
        self.tab(2)
        self.assertEqual([self.combo.itemText(i) for i in range(self.combo.count())], ['空板块', '消费', '观察'])
        self.assertEqual(self.combo.currentData(), first)
        self.assertEqual([s.code for s in self.page.chart.traces], ['600519'])
        self.combo.setCurrentIndex(0)
        self.assertIn('没有自选股', self.page.chart.message)
        self.assertEqual(self.page.legend.rowCount(), 0)
        self.combo.setCurrentIndex(2)
        self.tab(1)
        self.store.delete_sector(empty)
        self.store.rename_sector(second, '重点跟踪')
        self.store.move_stock('600519', second)
        self.tab(2)
        self.assertEqual(self.combo.currentData(), second)
        self.assertEqual(self.combo.currentText(), '重点跟踪')
        self.assertEqual([s.code for s in self.page.chart.traces], ['600519'])
        self.tab(1)
        self.store.delete_sector(second)
        self.tab(2)
        self.assertEqual(self.combo.currentData(), first)
        self.assertEqual(self.page.chart.traces, [])

    def test_overlay_shared_percent_scale_cursor_missing_minutes_and_local_names(self):
        sector = self.store.add_sector('组合')
        self.store.add_stock('000001', sector, '自定义名称')
        self.store.add_stock('600519', sector)
        self.store.save_stock_intraday(sample('000001'))
        self.store.save_stock_intraday(sample('600519', 1000, points={'09:30': 1030, '13:01': 1000}))
        self.tab(2)
        self.assertFalse(self.page.jobs)
        self.assertFalse(self.page.refresh_button.isEnabled())
        chart = self.page.chart
        left, right = chart.traces
        self.assertEqual(left.name, '自定义名称')
        self.assertEqual(right.name, '行情名称')
        self.assertNotEqual(left.color, right.color)
        self.assertAlmostEqual(left.changes['09:30'], 3)
        self.assertAlmostEqual(right.changes['09:30'], 3)
        self.assertAlmostEqual(left.changes['09:31'], -2)
        self.assertIn(0, chart.ticks)
        self.assertLessEqual(chart.ticks[0], -2)
        self.assertGreaterEqual(chart.ticks[-1], 3)
        self.assertEqual(len(chart._paths), 2)
        self.assertEqual(len(chart._paths[0][0].toSubpathPolygons()), 2)
        self.assertTrue(chart._paths[1][0].isEmpty())  # isolated dots, no invented segment
        self.assertTrue(chart._paths[1][1])
        self.assertFalse(self.window.grab().isNull())

        def hover(t):
            rect = chart.plot()
            point = QPointF(rect.left() + rect.width() * MINUTES.index(t) / 240, rect.center().y())
            event = QMouseEvent(QEvent.Type.MouseMove, point, point, Qt.MouseButton.NoButton,
                                Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier)
            self.qt.sendEvent(chart, event)
            self.assertEqual(chart.minute, t)

        legend = self.page.legend
        hover('09:31')
        self.assertEqual(legend.item(0, 3).text(), '9.80')
        self.assertEqual(legend.item(0, 4).text(), '-2.00%')
        self.assertEqual(legend.item(1, 3).text(), '—')
        hover('11:30')
        self.assertEqual(legend.item(0, 4).text(), '0.00%')
        hover('13:01')
        self.assertEqual(legend.item(1, 3).text(), '1000.00')
        self.qt.sendEvent(chart, QEvent(QEvent.Type.Leave))
        self.assertEqual(chart.minute, '')
        self.assertEqual(legend.item(0, 2).text(), '13:01')
        self.page.legend.cellEntered.emit(1, 0)
        self.assertEqual(chart.highlight, 1)
        self.qt.sendEvent(legend.viewport(), QEvent(QEvent.Type.Leave))
        self.assertEqual(chart.highlight, -1)

    def test_no_mixed_days_even_with_market_history_selected(self):
        group = self.store.add_sector('自选')
        for code, day in [('000001', '2025-01-06'), ('600519', '2025-01-03')]:
            self.store.add_stock(code, group)
            self.store.save_stock_intraday(sample(code, day=day))
        self.tab(2)
        self.assertEqual(self.page.day, '2025-01-06')
        self.assertFalse(self.page.chart.traces[1].prices)
        self.assertIn('2025-01-03', self.page.chart.traces[1].note)
        self.store.save('minutes', [dict(day=d, minute='09:30', symbol='total', kind='amount',
                                         value=1e8, source='fixture', fetchedAt='2025-01-07T10:10:00+08:00')
                                    for d in ['2025-01-06', '2025-01-07']])
        self.controller.select_day('2025-01-06')
        self.assertEqual(self.page.day, '2025-01-07')
        self.assertFalse(any(line.prices for line in self.page.chart.traces))

    @patch('windows_app.sector_analysis.fetch_intraday')
    def test_fetch_every_member_cache_and_survive_partial_failure(self, fetch):
        group = self.store.add_sector('组合')
        for code in ['000001', '600519', '920001']:
            self.store.add_stock(code, group)
        self.store.add_stock('300750', self.store.add_sector('其他'))
        self.store.save_stock_intraday(sample('600519'))

        def feed(code):
            if code != '000001':
                raise ValueError('暂无成交')
            return sample(code)

        fetch.side_effect = feed
        self.page.offline = False
        self.controller.active = True
        self.tab(2)
        for _ in range(100):
            QTest.qWait(10)
            if not self.page.jobs:
                break
        self.assertFalse(self.page.jobs)
        self.assertCountEqual([c.args[0] for c in fetch.call_args_list], ['000001', '600519', '920001'])
        self.assertEqual(len(self.page.chart.traces), 3)
        self.assertEqual(self.page.errors, {'600519': '暂无成交', '920001': '暂无成交'})
        self.assertIn('缓存', self.page.legend.item(1, 2).text())
        self.assertIn('暂无分时', self.page.legend.item(2, 2).text())
        self.assertEqual(set(self.store.sector_intraday(group)), {'000001', '600519'})
        self.assertTrue(self.page.refresh_button.isEnabled())

    def test_switch_or_lock_discards_late_requests_resumes_once_at_whole_minute(self):
        one = self.store.add_sector('甲')
        two = self.store.add_sector('乙')
        self.store.add_stock('600519', one)
        self.store.add_stock('000001', two)
        futures = []

        def start(func, code):
            future = Future()
            future.set_running_or_notify_cancel()
            futures.append(future)
            return future

        self.page.pool = Mock()
        self.page.pool.submit.side_effect = start
        self.controller.offline = self.page.offline = False
        self.controller.active = True
        self.tab(2)
        self.assertEqual(len(futures), 1)
        self.combo.setCurrentIndex(1)
        self.assertEqual(len(futures), 2)
        futures[0].set_result(sample('600519'))
        self.page._collect()
        self.assertEqual(self.store.sector_intraday(one), {})
        self.assertEqual([s.code for s in self.page.chart.traces], ['000001'])
        self.controller.system_locked = True
        self.controller.activity()
        self.assertFalse(self.page.jobs)
        futures[1].set_result(sample('000001'))
        self.page._collect()
        self.assertEqual(self.store.sector_intraday(two), {})
        self.controller.system_locked = False
        with patch.object(self.controller, 'refresh'):
            self.controller.activity()
            self.controller.activity()
        self.assertEqual(len(futures), 3)
        futures[2].set_result(sample('000001'))
        self.page._collect()
        self.assertIn('000001', self.store.sector_intraday(two))
        at = datetime.fromisoformat('2025-01-06T10:00:00+08:00')
        self.controller.selected = '2025-01-03'
        with patch('windows_app.app.now', return_value=at), patch('windows_app.sector_analysis.now', return_value=at):
            self.page.on_minute(at.replace(hour=12))
            self.page.on_minute(at.replace(second=1))
            self.assertEqual(len(futures), 3)
            self.controller.refresh_on_minute()
            self.assertEqual(len(futures), 4)
            futures[3].set_result(sample('000001'))
            self.page._collect()
            self.controller.refresh_on_minute()
            self.assertEqual(len(futures), 4)
            self.tab(0)
            self.page.on_minute(at.replace(minute=1))
            self.assertEqual(len(futures), 4)
        self.assertFalse(self.page.poll.isActive())

    def test_many_members_and_flat_percentages_share_one_nonzero_range(self):
        stocks = [{'code': f'{i:06d}', 'name': ''} for i in range(45)]
        cache = {s['code']: sample(s['code'], points={'09:30': 10}) for s in stocks}
        lines = traces_for_day(stocks, cache, '2025-01-06', {}, {})
        self.assertEqual(len(lines), 45)
        self.assertEqual(len({line.color for line in lines}), 45)
        self.assertLess(min(percent_ticks(lines)), 0)
        self.assertGreater(max(percent_ticks(lines)), 0)
