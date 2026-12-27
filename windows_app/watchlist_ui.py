"""Local sector and stock management, independent of the minute refresh loop."""
from functools import partial
import logging
import sqlite3

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QDialog, QFormLayout, QHBoxLayout, QHeaderView,
    QLabel, QLineEdit, QMenu, QMessageBox, QPushButton, QSizePolicy, QToolButton,
    QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from .stock_lookup import StockLookup
from .store import normalize_stock_code


STYLE = '''
QDialog, QMenu { background:#0e1c2d; color:#e4edf8; }
QLabel#heading { font-size:16px; font-weight:bold; }
QLabel#muted { color:#91a5bf; }
QLabel#error { color:#ffc497; }
QLineEdit { background:#0c192a; border:1px solid #304762; border-radius:5px; padding:6px 8px;
            selection-background-color:#326494; }
QLineEdit:focus, QComboBox:focus { border-color:#589bdc; }
QLineEdit:read-only { color:#92a9c6; }
QPushButton { padding:5px 10px; }
QPushButton#primary { background:#2567a9; border-color:#3984cb; color:white; }
QPushButton#primary:hover { background:#327bc0; }
QToolButton { border:none; color:#a4c7eb; padding:4px 6px; border-radius:4px; background:transparent; }
QToolButton:hover, QToolButton:focus { background:#234564; color:white; }
QToolButton#reorder { padding:0; font-size:14px; }
QToolButton#reorder:disabled { color:#445771; background:transparent; }
QToolButton#danger:hover, QToolButton#danger:focus { background:#502932; color:#ffb0ad; }
QWidget#groupHeader { background:#15283f; }
QToolButton#groupToggle { color:#edf5ff; font-weight:bold; text-align:left; }
QTreeWidget { background:#0c1929; border:1px solid #20344c; border-radius:6px; outline:none; }
QTreeWidget::item { height:34px; border-bottom:1px solid #192c41; }
QTreeWidget::item:hover { background:#112238; }
QMenu { border:1px solid #304762; padding:3px; }
QMenu::item { padding:6px 16px; }
QMenu::item:selected { background:#244b71; }
QMenu::item:disabled { color:#768ba5; }
QScrollBar:vertical { background:#0c192a; width:8px; }
QScrollBar::handle:vertical { background:#365372; min-height:20px; border-radius:4px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height:0px; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background:transparent; }
'''


def _action(text, callback, role=''):
    button = QToolButton()
    button.setText(text)
    button.setObjectName(role)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    button.clicked.connect(lambda: callback(button))
    return button


def _storage_error():
    logging.exception('板块与自选股操作失败')
    return '暂时无法读写本地数据库，请稍后重试。'


class EditDialog(QDialog):
    """Validate and commit before accepting, leaving invalid input available to fix."""

    def __init__(self, page, title):
        super().__init__(page)
        self.setWindowTitle(title)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setFixedWidth(340)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 16)
        layout.setSpacing(12)
        self.form = QFormLayout()
        self.form.setSpacing(10)
        self.form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        layout.addLayout(self.form)
        self.error = QLabel()
        self.error.setWordWrap(True)
        self.error.setTextFormat(Qt.TextFormat.PlainText)
        self.error.setObjectName('error')
        layout.addWidget(self.error)
        buttons = QHBoxLayout()
        buttons.addStretch()
        cancel = QPushButton('取消')
        cancel.clicked.connect(self.reject)
        buttons.addWidget(cancel)
        self.save_button = QPushButton('保存')
        self.save_button.setObjectName('primary')
        self.save_button.setDefault(True)
        self.save_button.clicked.connect(self.submit)
        buttons.addWidget(self.save_button)
        layout.addLayout(buttons)

    def submit(self):
        try:
            target = self.commit()
        except ValueError as exc:
            self.error.setText(str(exc))
        except sqlite3.Error:
            self.error.setText(_storage_error())
        else:
            self.parentWidget().reload(target)
            self.accept()


class SectorDialog(EditDialog):
    def __init__(self, page, group=None):
        super().__init__(page, '新建板块' if group is None else '重命名板块')
        self.sector_id = group['id'] if group else None
        self.name = QLineEdit(group['name'] if group else '')
        self.name.setPlaceholderText('例如 半导体，最多 20 个字')
        self.name.selectAll()
        self.form.addRow('板块名称', self.name)

    def commit(self):
        store = self.parentWidget().store
        if self.sector_id is None:
            return store.add_sector(self.name.text())
        store.rename_sector(self.sector_id, self.name.text())
        return self.sector_id


class StockDialog(EditDialog):
    def __init__(self, page, sector_id=None, stock=None):
        super().__init__(page, '编辑自选股' if stock else '添加自选股')
        self.stock = stock
        self.code = QLineEdit(stock['code'] if stock else '')
        self.code.setPlaceholderText('6 位代码，例如 000001')
        self.code.setReadOnly(bool(stock))
        self.form.addRow('股票代码', self.code)
        self.name = QLineEdit(stock['name'] if stock else '')
        self.name.setPlaceholderText('选填，可直接保存代码')
        name_row = QHBoxLayout()
        name_row.addWidget(self.name, 1)
        self.lookup_button = QPushButton('查名称')
        self.lookup_button.setAutoDefault(False)
        self.lookup_button.setEnabled(not page.offline)
        self.lookup_button.setToolTip('离线模式下可手填名称' if page.offline else '将此代码发送到腾讯行情查询股票名称')
        self.lookup_button.clicked.connect(self.lookup)
        name_row.addWidget(self.lookup_button)
        self.form.addRow('股票名称', name_row)
        self.sector = QComboBox()
        self.sector.setAccessibleName('所属板块')
        for group in page.groups:
            self.sector.addItem(group['name'], group['id'])
            if group['id'] == sector_id:
                self.sector.setCurrentIndex(self.sector.count() - 1)
        self.form.addRow('所属板块', self.sector)
        self._lookup = self._requested = None
        self._auto_name = False
        self.code.textChanged.connect(self._code_changed)
        self.name.textEdited.connect(self._name_edited)
        if stock:
            self.name.setFocus()

    def _code_changed(self):
        if self._auto_name:
            self.name.clear()
            self._auto_name = False
        self._requested = None

    def _name_edited(self):
        self._auto_name = False
        self._requested = None

    def lookup(self):
        try:
            self._requested = normalize_stock_code(self.code.text())
        except ValueError as exc:
            self.error.setText(str(exc))
            return
        if self._lookup is None:
            self._lookup = StockLookup(self)
            self._lookup.finished.connect(self._looked_up)
        self.lookup_button.setEnabled(False)
        self.lookup_button.setText('查询中')
        self.error.clear()
        self._lookup.lookup(self._requested)

    def _looked_up(self, code, name):
        self.lookup_button.setEnabled(True)
        self.lookup_button.setText('查名称')
        if code != self._requested:
            return
        if name:
            self.name.setText(name)
            self._auto_name = True
        else:
            self.error.setText('暂未查到名称，可手填或仅保存代码。')

    def commit(self):
        store = self.parentWidget().store
        code = normalize_stock_code(self.code.text())
        save = store.update_stock if self.stock else store.add_stock
        save(code, self.sector.currentData(), self.name.text())
        return code


class WatchlistPage(QWidget):
    def __init__(self):
        super().__init__()
        self.setStyleSheet(STYLE)
        self.store = None
        self.groups = []
        self._collapsed = set()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 10)
        layout.setSpacing(10)
        header = QHBoxLayout()
        title = QLabel('自选股')
        title.setObjectName('heading')
        header.addWidget(title)
        self.stats = QLabel()
        self.stats.setObjectName('muted')
        header.addWidget(self.stats)
        header.addStretch()
        self.add_sector_button = QPushButton('＋ 新建板块')
        self.add_sector_button.clicked.connect(lambda: SectorDialog(self).open())
        header.addWidget(self.add_sector_button)
        self.add_stock_button = QPushButton('＋ 添加自选股')
        self.add_stock_button.setObjectName('primary')
        self.add_stock_button.clicked.connect(lambda: StockDialog(self).open())
        header.addWidget(self.add_stock_button)
        layout.addLayout(header)

        self.search = QLineEdit()
        self.search.setPlaceholderText('搜索股票代码、名称或板块')
        self.search.setAccessibleName('搜索自选股和板块')
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._filter)
        layout.addWidget(self.search)
        self.tree = QTreeWidget()
        self.tree.setAccessibleName('按板块分组的自选股')
        self.tree.setColumnCount(3)
        self.tree.setHeaderLabels(['股票代码', '股票名称', '操作'])
        self.tree.setHeaderHidden(True)
        self.tree.setIndentation(0)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.tree.setExpandsOnDoubleClick(False)
        self.tree.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.tree.header().setStretchLastSection(False)
        self.tree.header().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.tree.setColumnWidth(0, 98)
        self.tree.setColumnWidth(2, 216)
        self.tree.itemExpanded.connect(lambda item: self._expanded(item, True))
        self.tree.itemCollapsed.connect(lambda item: self._expanded(item, False))
        self.tree.itemDoubleClicked.connect(self._edit_row)
        layout.addWidget(self.tree, 1)
        self.empty = QLabel()
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty.setObjectName('muted')
        layout.addWidget(self.empty, 1)
        self.setEnabled(False)

    def bind(self, store, offline):
        self.store, self.offline = store, offline
        self.setEnabled(True)
        self.reload()

    def reload(self, target=None):
        try:
            self.groups = self.store.watchlist()
        except sqlite3.Error:
            self.empty.setText(_storage_error())
            self.empty.show()
            self.tree.hide()
            return
        count = sum(len(group['stocks']) for group in self.groups)
        self.stats.setText(f'{len(self.groups) - 1} 个板块  ·  {count} 只股票')
        self.search.setVisible(bool(count or len(self.groups) > 1))
        position = self.tree.verticalScrollBar().value()
        self.tree.clear()
        self.search.clear()
        focus = None
        for group in self.groups:
            key = group['id']
            if key is None and not group['stocks']:
                continue
            parent = QTreeWidgetItem(self.tree)
            parent.setFirstColumnSpanned(True)
            parent.setData(0, Qt.ItemDataRole.UserRole, key)
            parent.setData(0, Qt.ItemDataRole.AccessibleTextRole, group['name'])
            self.tree.setItemWidget(parent, 0, self._header(parent, group))
            if target is not None and key == target:
                focus = parent
            for stock in group['stocks']:
                row = QTreeWidgetItem(parent, [stock['code'], stock['name'] or '—'])
                row.setData(0, Qt.ItemDataRole.UserRole, stock)
                row.setTextAlignment(0, Qt.AlignmentFlag.AlignCenter)
                row.setForeground(0, QColor('#9ecfff'))
                row.setToolTip(1, stock['name'] or '双击可填写股票名称')
                self.tree.setItemWidget(row, 2, self._actions(group, stock))
                if stock['code'] == target:
                    focus = row
                    self._collapsed.discard(key)
            parent.setExpanded(key not in self._collapsed)
        self._filter()
        self.tree.verticalScrollBar().setValue(position)
        if focus:
            self.tree.setCurrentItem(focus)
            self.tree.scrollToItem(focus)

    def _header(self, item, group):
        header = QWidget()
        header.setObjectName('groupHeader')
        layout = QHBoxLayout(header)
        layout.setContentsMargins(4, 0, 5, 0)
        layout.setSpacing(2)
        key = group['id']
        toggle = _action(group['name'].replace('&', '&&'), lambda _: item.setExpanded(not item.isExpanded()), 'groupToggle')
        toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        toggle.setIconSize(QSize(10, 10))
        toggle.setArrowType(Qt.ArrowType.RightArrow)
        toggle.setToolTip(group['name'])
        toggle.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        layout.addWidget(toggle)
        count = QLabel(f"{len(group['stocks'])} 只")
        count.setObjectName('muted')
        layout.addWidget(count)
        layout.addStretch()
        layout.addWidget(_action('＋ 添加', lambda _: StockDialog(self, key).open()))
        if key is not None:
            layout.addWidget(_action('重命名', lambda _: SectorDialog(self, group).open()))
            layout.addWidget(_action('删除', lambda _: self._delete_group(group), 'danger'))
        return header

    def _actions(self, group, stock):
        actions = QWidget()
        layout = QHBoxLayout(actions)
        layout.setContentsMargins(0, 0, 5, 0)
        layout.setSpacing(2)
        layout.addStretch()
        code = stock['code']
        for arrow, direction, label in [('↑', -1, '上移'), ('↓', 1, '下移')]:
            button = _action(arrow, lambda _, step=direction:
                             self._change(partial(self.store.reorder_stock, code, step), code), 'reorder')
            button.setAccessibleName(label)
            button.setFixedSize(22, 24)
            button.setProperty('direction', direction)
            layout.addWidget(button)
        layout.addWidget(_action('编辑', lambda _: StockDialog(self, group['id'], stock).open()))
        layout.addWidget(_action('移至板块', partial(self._move_menu, group, stock)))
        layout.addWidget(_action('移除', lambda _: self._remove_stock(stock), 'danger'))
        return actions

    def _expanded(self, item, expanded):
        header = self.tree.itemWidget(item, 0)
        if header:
            toggle = header.findChild(QToolButton, 'groupToggle')
            toggle.setArrowType(Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow)
            if not self.search.text().strip():
                key = item.data(0, Qt.ItemDataRole.UserRole)
                if expanded:
                    self._collapsed.discard(key)
                else:
                    self._collapsed.add(key)

    def _filter(self):
        text = self.search.text().strip().casefold()
        visible = False
        for i in range(self.tree.topLevelItemCount()):
            item = self.tree.topLevelItem(i)
            match = text in item.data(0, Qt.ItemDataRole.AccessibleTextRole).casefold()
            show = match
            for n in range(item.childCount()):
                child = item.child(n)
                hit = match or text in child.text(0) or text in child.text(1).casefold()
                child.setHidden(not hit)
                # Reordering uses actual neighbors, which may be hidden by search.
                actions = self.tree.itemWidget(child, 2)
                for button in actions.findChildren(QToolButton, 'reorder'):
                    dest = n + button.property('direction')
                    button.setEnabled(not text and 0 <= dest < item.childCount())
                    button.setToolTip('请清空搜索后调整顺序' if text else button.accessibleName())
                show |= hit
            item.setHidden(not show)
            item.setExpanded(bool(text) or item.data(0, Qt.ItemDataRole.UserRole) not in self._collapsed)
            visible |= show
        self.tree.setVisible(visible)
        self.empty.setVisible(not visible)
        self.empty.setText('没有匹配的股票或板块' if text else '还没有自选股\n\n新建板块，或按股票代码添加自选股')

    def _edit_row(self, item, column):
        if item.parent():
            stock = item.data(0, Qt.ItemDataRole.UserRole)
            StockDialog(self, item.parent().data(0, Qt.ItemDataRole.UserRole), stock).open()

    def _change(self, action, target=None):
        try:
            action()
        except ValueError as exc:
            QMessageBox.warning(self, '未能保存', str(exc))
        except sqlite3.Error:
            QMessageBox.warning(self, '未能保存', _storage_error())
        else:
            self.reload(target)

    def _move_menu(self, current, stock, button):
        menu = QMenu(self)
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        code = stock['code']
        for group in self.groups:
            key = group['id']
            action = menu.addAction(group['name'].replace('&', '&&'))
            action.setEnabled(key != current['id'])
            action.triggered.connect(lambda checked=False, dest=key:
                                     self._change(partial(self.store.move_stock, code, dest), code))
        menu.popup(button.mapToGlobal(button.rect().bottomLeft()))

    def _confirm(self, title, message):
        box = QMessageBox(QMessageBox.Icon.Question, title, '', parent=self)
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText(message)
        confirm = box.addButton(title, QMessageBox.ButtonRole.DestructiveRole)
        box.setDefaultButton(box.addButton('取消', QMessageBox.ButtonRole.RejectRole))
        box.exec()
        return box.clickedButton() == confirm

    def _delete_group(self, group):
        message = f"确定删除板块“{group['name']}”吗？"
        if group['stocks']:
            message += f"\n其中 {len(group['stocks'])} 只自选股会保留在“未分组”中。"
        if self._confirm('删除板块', message):
            self._change(partial(self.store.delete_sector, group['id']))

    def _remove_stock(self, stock):
        if self._confirm('移除自选股', f"确定从自选股中移除 {stock['code']} {stock['name']} 吗？"):
            self._change(partial(self.store.remove_stock, stock['code']))
