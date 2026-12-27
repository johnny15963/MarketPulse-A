import json
import os
from pathlib import Path
import tempfile
import unittest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import QEvent, QEventLoop, QTimer, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMenu, QPushButton

from windows_app.app import Controller
from windows_app.store import Store
from windows_app.ui import MainWindow
from windows_app.view import make_view


class WindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.window = MainWindow()
        self.view = make_view({'day': '2026-11-30', 'previous': '2026-11-27', 'minutes': [],
                               'sessions': ['2026-11-27', '2026-11-30'], 'marks': []})
        self.window.render(self.view)
        self.window.show()

    def tearDown(self):
        self.window.close()
        self.window.deleteLater()
        self.app.sendPostedEvents(self.window, QEvent.Type.DeferredDelete)

    def dom(self, script):
        for _ in range(100):
            if self.window.energy_rendered:
                break
            QTest.qWait(20)
        self.assertTrue(self.window.energy_rendered)
        result = []
        loop = QEventLoop()

        def receive(value):
            result.append(value)
            loop.quit()

        self.window.energy_view.page().runJavaScript(script, receive)
        QTimer.singleShot(2500, loop.quit)
        loop.exec()
        self.assertTrue(result)
        return result[0]

    def test_date_and_refresh_controls_without_data_management(self):
        days, refreshes = [], []
        self.window.daySelected.connect(days.append)
        self.window.refreshRequested.connect(lambda: refreshes.append(True))
        self.assertEqual(self.window.date_combo.count(), 2)
        self.assertEqual(self.window.date_combo.itemText(0), '2026-11-30 · 自动更新')
        self.window.date_combo.setFocus()
        QTest.keyClick(self.window.date_combo, Qt.Key.Key_Down)
        self.assertEqual(days, ['2026-11-27'])
        self.window.render(dict(self.view, selected_date=days[-1]))
        self.assertEqual(len(days), 1)
        QTest.mouseClick(self.window.latest_button, Qt.MouseButton.LeftButton)
        QTest.mouseClick(self.window.refresh_button, Qt.MouseButton.LeftButton)
        self.assertIsNone(days[-1])
        self.assertEqual(refreshes, [True])
        energy_page = self.window.energy_page
        self.assertEqual({button.text() for button in energy_page.findChildren(QPushButton)}, {'返回最新', '刷新行情'})
        self.assertFalse(energy_page.findChildren(QMenu))

    def test_only_daily_report_energy_panel_is_mounted(self):
        self.assertEqual((self.window.width(), self.window.height()), (610, 440))
        self.assertEqual(self.window.energy_view.zoomFactor(), 0.5)
        state = json.loads(self.dom('''JSON.stringify({
            titles: [...document.querySelectorAll('h2')].map(h => h.textContent),
            sections: document.querySelectorAll('section').length,
            tables: document.querySelectorAll('.energy-panel table').length,
            empty: document.querySelector('.empty').textContent,
            color: getComputedStyle(document.querySelector('.energy-panel')).backgroundColor
        })'''))
        self.assertEqual(state, {'titles': ['市场量能'], 'sections': 1,
                                 'tables': 0,
                                 'empty': '暂无分钟量能数据', 'color': 'rgb(8, 11, 17)'})
        self.window.render(dict(self.view, busy=True))
        self.assertFalse(self.window.refresh_button.isEnabled())

    def test_index_dots_control_curves_and_axis_with_fixed_legends(self):
        def chart():
            return json.loads(self.dom('''JSON.stringify({
                indexes: [...document.querySelectorAll('path.average-price-line, path.all-a-line')]
                    .map(path => path.getAttribute('class').split(' ').pop()),
                legends: [...document.querySelectorAll('line.average-price-line, line.all-a-line')]
                    .map(line => [line.nextElementSibling.textContent, getComputedStyle(line).stroke,
                                  line.getAttribute('x1'), line.getAttribute('y1')]),
                ticks: [...document.querySelectorAll('.strength-axis')].map(tick => tick.textContent),
                amount: document.querySelector('path.current-line').getAttribute('d'),
                notes: document.querySelectorAll('.energy-note').length,
                tables: document.querySelectorAll('.energy-panel table').length
            })'''))

        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / 'market.db')
            store.initialize()
            base = {'day': '2026-11-30', 'source': 'unit-test', 'fetchedAt': '2026-11-30T10:00:00+08:00'}
            store.save('minutes', [
                dict(base, minute='09:30', symbol='total', kind='amount', value=20e8),
                dict(base, minute='09:31', symbol='total', kind='amount', value=30e8),
                dict(base, minute='09:30', symbol='883421', kind='percent', value=1),
                dict(base, minute='09:31', symbol='883421', kind='percent', value=2),
                dict(base, minute='09:30', symbol='800005', kind='percent', value=-5),
                dict(base, minute='09:31', symbol='800005', kind='percent', value=-8),
            ])
            controller = Controller(self.app, self.window, store, offline=True)
            try:
                all_a_toggle = self.window.index_toggles['ths_all_a']
                average_toggle = self.window.index_toggles['average_price']
                self.assertTrue(all_a_toggle.isChecked())
                self.assertTrue(average_toggle.isChecked())
                initial = chart()
                self.assertEqual(initial['indexes'], ['average-price-line', 'all-a-line'])
                self.assertEqual(initial['legends'], [
                    ['平均股价 800005（备用）', 'rgb(53, 208, 186)', '0', '26'],
                    ['同花顺全A 883421', 'rgb(232, 121, 249)', '250', '26'],
                ])
                self.assertEqual(initial['ticks'][0], '-9.0%')
                self.assertEqual(initial['ticks'][-1], '+3.0%')
                self.assertEqual(initial['notes'], 0)
                self.assertEqual(initial['tables'], 0)

                QTest.mouseClick(all_a_toggle, Qt.MouseButton.LeftButton)
                average = chart()
                self.assertEqual(average['indexes'], ['average-price-line'])
                self.assertEqual(average['legends'], initial['legends'])
                self.assertEqual(average['ticks'][0], '-8.8%')
                self.assertEqual(average['amount'], initial['amount'])
                controller.refresh()
                self.assertEqual(chart(), average)

                QTest.mouseClick(average_toggle, Qt.MouseButton.LeftButton)
                self.assertEqual(chart(), dict(initial, indexes=[], ticks=[]))
                QTest.mouseClick(all_a_toggle, Qt.MouseButton.LeftButton)
                all_a = chart()
                self.assertEqual(all_a['indexes'], ['all-a-line'])
                self.assertEqual(all_a['legends'], initial['legends'])
                self.assertEqual(all_a['ticks'][-1], '+2.2%')
                QTest.mouseClick(average_toggle, Qt.MouseButton.LeftButton)
                self.assertEqual(chart(), initial)
            finally:
                controller.shutdown()
