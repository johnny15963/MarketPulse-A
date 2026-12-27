import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import QEvent, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMenu, QMessageBox, QToolButton

from windows_app.app import Controller
from windows_app.stock_lookup import StockLookup
from windows_app.store import Store
from windows_app.ui import MainWindow
from windows_app.watchlist_ui import SectorDialog, StockDialog


class WatchlistUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'market.db'
        self.start()

    def start(self):
        self.store = Store(self.path)
        self.store.initialize()
        self.window = MainWindow()
        self.controller = Controller(self.app, self.window, self.store, offline=True)
        self.window.show()
        self.app.processEvents()
        self.page = self.window.watchlist_page
        self.tree = self.page.tree

    def tearDown(self):
        self.controller.shutdown()
        self.window.close()
        self.window.deleteLater()
        self.app.sendPostedEvents(self.window, QEvent.Type.DeferredDelete)

    def tab(self, index):
        tabs = self.window.tabs
        QTest.mouseClick(tabs, Qt.MouseButton.LeftButton, pos=tabs.tabRect(index).center())
        self.app.processEvents()
        self.assertEqual(self.window.pages.currentIndex(), index)

    def click(self, button):
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        self.app.processEvents()

    def action(self, group, text, stock=None):
        parent = self.tree.topLevelItem(group)
        widget = (self.tree.itemWidget(parent, 0) if stock is None else
                  self.tree.itemWidget(parent.child(stock), 2))
        button = next(b for b in widget.findChildren(QToolButton) if b.text() == text)
        self.click(button)

    def dialog(self, kind):
        window = self.app.activeModalWidget()
        self.assertIsInstance(window, kind)
        return window

    def test_default_and_tab_round_trip_preserve_historical_day_and_index_choices(self):
        self.assertEqual([self.window.tabs.tabText(i) for i in range(self.window.tabs.count())],
                         ['市场量能', '板块自选', '板块分时'])
        self.assertTrue(self.window.energy_page.isVisible())
        self.assertFalse(self.page.isVisible())
        self.store.save('minutes', [
            dict(day=day, minute='09:30', symbol='total', kind='amount', value=1e8,
                 source='ui', fetchedAt='2025-01-09T09:30:00+08:00')
            for day in ['2025-01-08', '2025-01-09']])
        self.controller.render()
        self.window.date_combo.setCurrentIndex(1)
        self.click(self.window.index_toggles['average_price'])
        self.tab(1)
        self.assertTrue(self.page.empty.isVisible())
        self.assertFalse(self.window.energy_view.isVisible())
        self.click(self.page.add_sector_button)
        dialog = self.dialog(SectorDialog)
        dialog.name.setText('芯片')
        self.controller.tick()
        self.assertEqual(dialog.name.text(), '芯片')
        self.click(dialog.save_button)
        self.tab(0)
        self.assertTrue(self.window.energy_view.isVisible())
        self.assertEqual(self.window.date_combo.currentData(), '2025-01-08')
        self.assertEqual(self.controller.index_overlays, {'ths_all_a'})
        self.assertTrue(self.window.latest_button.isVisible())

    def test_create_stock_by_code_select_sector_rename_and_restart(self):
        self.tab(1)
        self.click(self.page.add_sector_button)
        dialog = self.dialog(SectorDialog)
        self.click(dialog.save_button)
        self.assertIn('请输入', dialog.error.text())
        dialog.name.setText('金融')
        QTest.keyClick(dialog.name, Qt.Key.Key_Return)
        self.app.processEvents()
        self.click(self.page.add_stock_button)
        dialog = self.dialog(StockDialog)
        self.assertFalse(dialog.lookup_button.isEnabled())
        dialog.code.setText('00001')
        self.click(dialog.save_button)
        self.assertIn('6 位', dialog.error.text())
        dialog.code.setText('sz000001')
        dialog.sector.setCurrentText('金融')
        self.click(dialog.save_button)
        self.assertEqual(self.tree.topLevelItem(0).child(0).text(0), '000001')
        self.action(0, '重命名')
        dialog = self.dialog(SectorDialog)
        dialog.name.setText('银行')
        self.click(dialog.save_button)
        self.action(0, '＋ 添加')
        dialog = self.dialog(StockDialog)
        self.assertEqual(dialog.sector.currentText(), '银行')
        dialog.code.setText('000001.SZ')
        self.click(dialog.save_button)
        self.assertIn('已在自选股', dialog.error.text())
        dialog.code.setText('600036')
        dialog.name.setText('招商银行')
        self.click(dialog.save_button)
        self.tearDown()
        self.start()
        self.assertEqual(self.window.tabs.currentIndex(), 0)
        self.tab(1)
        self.assertEqual(self.page.groups[0]['name'], '银行')
        self.assertEqual(self.page.groups[0]['stocks'], [
            {'code': '000001', 'name': ''}, {'code': '600036', 'name': '招商银行'}])
        self.assertEqual(self.tree.topLevelItem(0).childCount(), 2)
        self.assertEqual(self.tree.topLevelItem(0).child(1).text(1), '招商银行')

    def test_move_by_menu_edit_and_confirm_or_cancel_removal(self):
        bank = self.store.add_sector('银行')
        self.store.add_sector('观察')
        self.store.add_stock('000001', bank)
        self.page.reload()
        self.tab(1)
        self.action(0, '移至板块', 0)
        menu = self.app.activePopupWidget()
        self.assertIsInstance(menu, QMenu)
        self.assertEqual([a.text() for a in menu.actions()], ['银行', '观察', '未分组'])
        self.assertFalse(menu.actions()[0].isEnabled())
        QTest.mouseClick(menu, Qt.MouseButton.LeftButton, pos=menu.actionGeometry(menu.actions()[1]).center())
        self.app.processEvents()
        self.assertEqual(self.tree.topLevelItem(0).childCount(), 0)
        self.assertEqual(self.tree.topLevelItem(1).child(0).text(0), '000001')
        self.action(1, '编辑', 0)
        dialog = self.dialog(StockDialog)
        self.assertTrue(dialog.code.isReadOnly())
        dialog.sector.setCurrentText('银行')
        dialog.name.setText('平安银行')
        self.click(dialog.save_button)
        self.assertEqual(self.tree.topLevelItem(0).child(0).text(1), '平安银行')

        def respond(text):
            box = self.app.activeModalWidget()
            if isinstance(box, QMessageBox):
                next(b for b in box.buttons() if b.text() == text).click()

        QTimer.singleShot(0, lambda: respond('取消'))
        self.action(0, '删除')
        self.assertEqual(self.tree.topLevelItemCount(), 2)
        QTimer.singleShot(0, lambda: respond('删除板块'))
        self.action(0, '删除')
        self.assertEqual(self.store.watchlist()[-1]['stocks'], [{'code': '000001', 'name': '平安银行'}])
        QTimer.singleShot(0, lambda: respond('移除自选股'))
        self.action(1, '移除', 0)
        self.assertFalse(self.store.watchlist()[-1]['stocks'])
        self.assertEqual(self.tree.topLevelItemCount(), 1)

    def test_filter_keeps_membership_and_restores_collapsed_groups(self):
        first = self.store.add_sector('银行')
        self.store.add_stock('000001', first, '平安银行')
        self.store.add_stock('600036', first, '招商银行')
        self.store.add_stock('300750')
        self.page.reload()
        self.tab(1)
        self.action(0, '银行')
        group = self.tree.topLevelItem(0)
        self.assertFalse(group.isExpanded())
        self.page.search.setText('000001')
        self.assertTrue(group.isExpanded())
        self.assertFalse(group.child(0).isHidden())
        self.assertTrue(group.child(1).isHidden())
        self.assertTrue(self.tree.topLevelItem(1).isHidden())
        self.page.search.setText('招商')
        self.assertFalse(group.child(1).isHidden())
        self.page.search.setText('未分组')
        self.assertTrue(group.isHidden())
        self.page.search.setText('无匹配')
        self.assertTrue(self.page.empty.isVisible())
        self.page.search.clear()
        self.assertFalse(group.isExpanded())
        self.assertEqual(self.store.watchlist(), self.page.groups)

    def test_stock_order_buttons_respect_group_boundaries_filter_and_restart(self):
        sector = self.store.add_sector('银行')
        for code in ('000001', '600036', '601398'):
            self.store.add_stock(code, sector)
        self.store.add_stock('300750')
        self.page.reload()
        self.window.resize(525, 320)
        self.tab(1)

        def buttons(group, row):
            stock = self.tree.topLevelItem(group).child(row)
            actions = self.tree.itemWidget(stock, 2)
            return {button.accessibleName(): button
                    for button in actions.findChildren(QToolButton, 'reorder')}

        def codes():
            parent = self.tree.topLevelItem(0)
            return [parent.child(i).text(0) for i in range(parent.childCount())]

        self.assertFalse(buttons(0, 0)['上移'].isEnabled())
        self.assertFalse(buttons(0, 2)['下移'].isEnabled())
        self.assertEqual(len(buttons(1, 0)), 2)
        self.assertFalse(any(b.isEnabled() for b in buttons(1, 0).values()))
        self.assertEqual(self.window.width(), 525)
        actions = self.tree.itemWidget(self.tree.topLevelItem(0).child(1), 2)
        for button in actions.findChildren(QToolButton):
            self.assertTrue(actions.rect().contains(button.geometry()))
        self.page.search.setText('600036')
        for button in buttons(0, 1).values():
            self.assertFalse(button.isEnabled())
            self.assertIn('清空搜索', button.toolTip())
        self.page.search.clear()
        self.click(buttons(0, 1)['上移'])
        self.assertEqual(codes(), ['600036', '000001', '601398'])
        self.assertEqual(self.tree.currentItem().text(0), '600036')
        self.assertFalse(buttons(0, 0)['上移'].isEnabled())
        self.click(buttons(0, 1)['下移'])
        self.assertEqual(codes(), ['600036', '601398', '000001'])
        self.assertEqual(self.tree.currentItem().text(0), '000001')
        self.assertFalse(buttons(0, 2)['下移'].isEnabled())
        self.tearDown()
        self.start()
        self.tab(1)
        self.assertEqual(codes(), ['600036', '601398', '000001'])
        self.assertEqual(self.tree.topLevelItem(1).child(0).text(0), '300750')

    @patch.object(StockLookup, 'lookup')
    def test_optional_lookup_does_not_overwrite_a_changed_code_or_manual_edit(self, lookup):
        self.tab(1)
        self.page.offline = False
        self.click(self.page.add_stock_button)
        dialog = self.dialog(StockDialog)
        dialog.code.setText('000001.SZ')
        lookup.assert_not_called()
        self.click(dialog.lookup_button)
        lookup.assert_called_once_with('000001')
        dialog.code.setText('600036')
        dialog._lookup.finished.emit('000001', '平安银行')
        self.assertEqual(dialog.name.text(), '')
        self.click(dialog.lookup_button)
        dialog._lookup.finished.emit('600036', '招商银行')
        self.assertEqual(dialog.name.text(), '招商银行')
        dialog.code.setText('000001')
        self.assertEqual(dialog.name.text(), '')
        self.click(dialog.lookup_button)
        QTest.keyClicks(dialog.name, 'manual')
        dialog._lookup.finished.emit('000001', '平安银行')
        self.assertEqual(dialog.name.text(), 'manual')
        self.click(dialog.save_button)
        self.assertEqual(self.store.watchlist()[-1]['stocks'], [{'code': '000001', 'name': 'manual'}])
