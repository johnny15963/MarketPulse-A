"""Visible-sector refresh and a linked intraday chart and legend."""
from concurrent.futures import ThreadPoolExecutor
import logging
import sqlite3

from PySide6.QtCore import QEvent, QSignalBlocker, QTimer, Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QHeaderView, QHBoxLayout,
                               QLabel, QPushButton, QTableWidget, QTableWidgetItem,
                               QVBoxLayout, QWidget)

from .analysis_chart import ComparisonChart, traces_for_day
from .core import now
from .schedule import live_due, minute_slot
from .stock_intraday import fetch_intraday


CHANGE_COLUMN = 4
DESCENDING, ASCENDING, WATCHLIST = range(3)
SORT_LABELS = ('涨跌幅 ▼', '涨跌幅 ▲', '涨跌幅 · 自选')


class ChangeItem(QTableWidgetItem):
    """Sort by the displayed numeric value, never by the formatted percent string."""

    def __lt__(self, other):
        return self.sort_key < other.sort_key


class StockToggle(QCheckBox):
    """Make the full stock-name cell clickable, including the small indicator."""

    def hitButton(self, pos):
        return self.rect().contains(pos)


class SectorAnalysisPage(QWidget):
    manageRequested = Signal()

    def __init__(self):
        super().__init__()
        self.store = None
        self.offline = True
        self.active = False
        self.last_minute = None
        self.market_day = self.day = ''
        self.groups = {}
        self.hidden_by_sector = {}
        self.sort_mode = DESCENDING
        self.cache = {}
        self.errors = {}
        self.jobs = {}
        self.pool = None
        self.poll = QTimer(self)
        self.poll.setInterval(120)
        self.poll.timeout.connect(self._collect)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 9, 10, 7)
        layout.setSpacing(7)
        toolbar = QHBoxLayout()
        toolbar.setSpacing(5)
        toolbar.addWidget(QLabel('板块'))
        self.sector_combo = QComboBox()
        self.sector_combo.setAccessibleName('选择分析板块')
        self.sector_combo.setPlaceholderText('暂无板块')
        self.sector_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.sector_combo.currentIndexChanged.connect(self._select)
        toolbar.addWidget(self.sector_combo, 1)
        self.select_all_button = QPushButton('全选')
        self.deselect_all_button = QPushButton('全不选')
        self.select_all_button.setToolTip('显示当前板块的全部个股分时线')
        self.deselect_all_button.setToolTip('隐藏当前板块的全部分时线，再点击圆点选择想看的股票')
        self.select_all_button.clicked.connect(lambda: self._set_all_lines(True))
        self.deselect_all_button.clicked.connect(lambda: self._set_all_lines(False))
        toolbar.addWidget(self.select_all_button)
        toolbar.addWidget(self.deselect_all_button)
        self.date_label = QLabel()
        self.date_label.setObjectName('muted')
        toolbar.addWidget(self.date_label)
        self.refresh_button = QPushButton('刷新分时')
        self.refresh_button.setObjectName('primary')
        self.refresh_button.clicked.connect(self.refresh)
        toolbar.addWidget(self.refresh_button)
        layout.addLayout(toolbar)

        self.chart = ComparisonChart()
        self.chart.cursorChanged.connect(self._values)
        layout.addWidget(self.chart, 1)
        self.manage_button = QPushButton('前往板块自选')
        self.manage_button.clicked.connect(self.manageRequested.emit)
        layout.addWidget(self.manage_button, 0, Qt.AlignmentFlag.AlignCenter)
        self.legend = QTableWidget(0, 5)
        self.legend.setAccessibleName('个股分时图例与数值')
        self.legend.setHorizontalHeaderLabels(['股票', '代码', '时间', '股价', '涨跌幅'])
        self.legend.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.legend.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.legend.setShowGrid(False)
        self.legend.setMouseTracking(True)
        self.legend.cellEntered.connect(self._hover_row)
        self.legend.viewport().installEventFilter(self)
        self.legend.verticalHeader().hide()
        self.legend.verticalHeader().setMinimumSectionSize(22)
        self.legend.verticalHeader().setDefaultSectionSize(23)
        header = self.legend.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionsClickable(True)
        header.setHighlightSections(False)
        header.sectionClicked.connect(self._sort_clicked)
        self._update_header()
        header.setFixedHeight(23)
        for col, width in enumerate((74, 88, 72, 88), start=1):
            self.legend.setColumnWidth(col, width)
        self.legend.setStyleSheet('''
            QTableWidget { background:#0c192a; border:1px solid #20344c; border-radius:5px; outline:none; }
            QHeaderView::section { background:#14263c; color:#a5b9d0; border:none; }
            QTableWidget::item { border-top:1px solid #192c41; padding:0px 5px; }
            QTableWidget::item:hover { background:#172e47; }
            QScrollBar:vertical { background:#0c192a; width:8px; }
            QScrollBar::handle:vertical { background:#365372; min-height:20px; border-radius:4px; }
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height:0; }
            QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background:transparent; }
        ''')
        layout.addWidget(self.legend)
        self.status = QLabel()
        self.status.setObjectName('muted')
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.status)
        self._render()

    def _update_header(self):
        item = self.legend.horizontalHeaderItem(CHANGE_COLUMN)
        item.setText(SORT_LABELS[self.sort_mode])
        item.setToolTip('点击切换排序：涨跌幅降序 → 涨跌幅升序 → 板块自选顺序')

    def _sort_clicked(self, column):
        if column != CHANGE_COLUMN:
            return
        self.sort_mode = (self.sort_mode + 1) % len(SORT_LABELS)
        self._update_header()
        self.chart.focus_line(-1)
        self._values(self.chart.minute)
        self.legend.scrollToTop()

    def _hover_row(self, row, column):
        toggle = self.legend.cellWidget(row, 0)
        self.chart.focus_line(toggle.trace_index if toggle else -1)

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.Enter and isinstance(watched, StockToggle):
            self.chart.focus_line(watched.trace_index)
        elif event.type() == QEvent.Type.Leave and watched is self.legend.viewport():
            self.chart.focus_line(-1)
        return super().eventFilter(watched, event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._size_legend()

    def _size_legend(self):
        # Preserve plot space in compact windows. The other rows stay scrollable.
        rows = min(self.legend.rowCount(), max(2, min(10, (self.height() - 260) // 30)))
        self.legend.setMaximumHeight(25 + 23 * rows)

    @property
    def stocks(self):
        return self.groups.get(self.sector_combo.currentData(), [])

    @property
    def hidden_codes(self):
        return self.hidden_by_sector.get(self.sector_combo.currentData(), set())

    def bind(self, store, offline):
        self.store, self.offline = store, offline

    def enter(self):
        """Resolve membership again after adding, renaming or deleting a group."""
        selected = self.sector_combo.currentData()
        groups = [g for g in self.store.watchlist(include_color_index=True) if g['id'] is not None]
        self.groups = {g['id']: g['stocks'] for g in groups}
        self.hidden_by_sector = {
            key: self.hidden_by_sector.get(key, set()).intersection(stock['code'] for stock in stocks)
            for key, stocks in self.groups.items()
        }
        self.sector_combo.blockSignals(True)
        try:
            self.sector_combo.clear()
            for group in groups:
                self.sector_combo.addItem(group['name'], group['id'])
            if selected not in self.groups:
                selected = next((k for k, stocks in self.groups.items() if stocks), next(iter(self.groups), None))
            self.sector_combo.setCurrentIndex(self.sector_combo.findData(selected))
            self.sector_combo.setEnabled(bool(groups))
        finally:
            self.sector_combo.blockSignals(False)
        self._select()

    def _select(self):
        self._cancel()
        self.chart.select_minute('')
        self.chart.focus_line(-1)
        self.errors.clear()
        self.sector_combo.setToolTip(self.sector_combo.currentText())
        self.cache = {}
        if self.stocks:
            self._read_cache()
        self._render()
        self.refresh()

    def set_active(self, active):
        active = active and not self.offline
        if active == self.active:
            return
        self.active = active
        if active:
            self.refresh()
        else:
            self._cancel()
        self._render()

    def set_market_day(self, day):
        if day != self.market_day:
            self.market_day = day
            if self.isVisible():
                self._render()

    def on_minute(self, moment):
        if self.active and live_due(moment, self.last_minute):
            self.refresh()

    def refresh(self):
        if not self.active or self.jobs or not self.stocks:
            return
        if self.pool is None:
            self.pool = ThreadPoolExecutor(max_workers=5, thread_name_prefix='stock-intraday')
        self.last_minute = minute_slot(now())
        self.errors.clear()
        self.jobs = {s['code']: self.pool.submit(fetch_intraday, s['code']) for s in self.stocks}
        self.poll.start()
        self._render()

    def _cancel(self):
        # Running HTTP calls have bounded timeouts. Only futures still owned by
        # this selection can reach the database or the chart.
        self.poll.stop()
        for future in self.jobs.values():
            future.cancel()
        self.jobs.clear()

    def shutdown(self):
        self.active = False
        self._cancel()
        if self.pool:
            self.pool.shutdown(wait=False, cancel_futures=True)
            self.pool = None

    def _collect(self):
        done = [code for code, future in self.jobs.items() if future.done()]
        if not done:
            return
        for code in done:
            future = self.jobs.pop(code)
            try:
                series = future.result()
                if series['code'] != code or not self.store.save_stock_intraday(series):
                    self.errors[code] = '未取得更新的分时'
            except ValueError as exc:
                self.errors[code] = str(exc)
            except Exception:
                logging.exception('个股分时更新失败')
                self.errors[code] = '分时更新失败'
        if not self.jobs:
            self.poll.stop()
        self._read_cache()
        self._render()

    def _read_cache(self):
        try:
            self.cache = self.store.sector_intraday(self.sector_combo.currentData())
        except (sqlite3.Error, ValueError):
            logging.exception('读取个股分时失败')
            self.errors = {s['code']: '读取本地分时失败' for s in self.stocks}

    def _render(self):
        stocks = self.stocks
        self._update_selection_buttons()
        self.refresh_button.setEnabled(bool(stocks and self.active and not self.jobs))
        self.refresh_button.setText('更新中…' if self.jobs else '刷新分时')
        self.manage_button.setVisible(not stocks)
        self.legend.setVisible(bool(stocks))
        self.date_label.clear()
        self.status.clear()
        self.day = ''
        if not stocks:
            self.chart.set_data([], '这个板块还没有自选股，请先添加股票' if self.groups else
                                '请先在「板块自选」页新建板块并添加自选股')
            self.legend.setRowCount(0)
            return
        # A suspended stock's older trace cannot appear alongside today's prices.
        self.day = max([self.market_day] + [data['day'] for data in self.cache.values()])
        if self.day:
            prefix = '今日' if self.day == now().date().isoformat() else '最近交易日'
            self.date_label.setText(f'{prefix}  {self.day}  ')
        traces = traces_for_day(stocks, self.cache, self.day, self.errors, self.jobs)
        missing = sum(not line.prices for line in traces)
        message = ''
        if missing == len(traces):
            message = ('正在获取个股分时…' if self.jobs else '暂无该交易日的本地分时' if self.offline
                       else '暂无该交易日的分时，请稍后刷新')
        self.chart.set_data(traces, message, self.hidden_codes)
        if self.legend.rowCount() != len(traces):
            # A smaller sector can leave a sorted widget pointing past its end.
            self.legend.setRowCount(0)
            self.legend.setRowCount(len(traces))
        self._size_legend()
        for row in range(len(traces)):
            # Qt moves each checkbox with its row. Its trace index always refers
            # to the underlying watchlist, never to its current display position.
            toggle = self.legend.cellWidget(row, 0)
            line = traces[toggle.trace_index if toggle else row]
            for col in range(self.legend.columnCount()):
                if self.legend.item(row, col) is None:
                    cell = ChangeItem() if col == CHANGE_COLUMN else QTableWidgetItem()
                    if col:
                        cell.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    self.legend.setItem(row, col, cell)
                self.legend.item(row, col).setToolTip(line.note or f'{line.name}  {line.code}')
            self._update_toggle(row, line)
            self.legend.item(row, 1).setText(line.code)
        self._values(self.chart.minute)
        if self.jobs:
            state = f'更新中  {len(traces) - len(self.jobs)}/{len(traces)}'
        elif self.offline:
            state = '离线查看'
        elif not self.active:
            state = '同步已暂停'
        else:
            state = '腾讯行情 · 盘中整分刷新'
        cached = sum(bool(line.note and line.prices) for line in traces)
        if cached:
            state += f'  ·  {cached} 只沿用缓存'
        if missing and not self.jobs:
            state += f'  ·  {missing} 只暂无分时'
        self._status_prefix = state
        self._update_status()

    def _update_status(self):
        hint = '  ·  悬停查看同刻股价' if self.chart.visible_rows else ''
        self.status.setText(self._status_prefix + hint)

    def _update_toggle(self, row, line):
        toggle = self.legend.cellWidget(row, 0)
        if toggle is None:
            toggle = StockToggle()
            toggle.setCursor(Qt.CursorShape.PointingHandCursor)
            toggle.installEventFilter(self)
            toggle.toggled.connect(lambda checked, box=toggle: self._toggle_line(box.trace_index, checked))
            toggle.trace_index = row
            self.legend.setCellWidget(row, 0, toggle)
        if toggle.property('color') != line.color:
            toggle.setProperty('color', line.color)
            toggle.setStyleSheet(f'''
                QCheckBox, QCheckBox:focus {{ color:{line.color}; padding-left:7px; }}
                QCheckBox::indicator {{ border-color:{line.color}; }}
                QCheckBox::indicator:checked {{ background:{line.color}; }}
            ''')
        name = line.name or line.code
        toggle.setText('━  ' + name.replace('&', '&&'))
        toggle.setAccessibleName(f'{name} 分时线')
        toggle.setToolTip(f'{name}  {line.code}  ·  点击显示或隐藏分时线' + ('\n' + line.note if line.note else ''))
        with QSignalBlocker(toggle):
            toggle.setChecked(line.code not in self.hidden_codes)

    def _toggle_line(self, row, checked):
        code = self.chart.traces[row].code
        if checked:
            self.hidden_codes.discard(code)
        else:
            self.hidden_codes.add(code)
        self._apply_selection()

    def _set_all_lines(self, checked):
        hidden = self.hidden_codes
        hidden.clear()
        if not checked:
            hidden.update(line.code for line in self.chart.traces)
        # Include scrolled-off and pending stocks, and rescale the chart only once.
        for row in range(self.legend.rowCount()):
            toggle = self.legend.cellWidget(row, 0)
            with QSignalBlocker(toggle):
                toggle.setChecked(checked)
        self._apply_selection()

    def _update_selection_buttons(self):
        hidden = len(self.hidden_codes)
        self.select_all_button.setEnabled(hidden > 0)
        self.deselect_all_button.setEnabled(hidden < len(self.stocks))

    def _apply_selection(self):
        self.chart.set_hidden(self.hidden_codes)
        self._update_selection_buttons()
        self._update_status()

    def _values(self, minute):
        for row in range(self.legend.rowCount()):
            index = self.legend.cellWidget(row, 0).trace_index
            line = self.chart.traces[index]
            at = minute or max(line.prices, default='')
            change = line.changes.get(at)
            when = at
            if not line.prices:
                when = '更新中' if line.code in self.jobs else '暂无分时'
            elif line.note:
                when = at + ' 缓存'
            self.legend.item(row, 2).setText(when)
            self.legend.item(row, 3).setText(f'{line.prices[at]:.2f}' if change is not None else '—')
            pct = self.legend.item(row, CHANGE_COLUMN)
            if change is not None:
                change = round(change, 2)
            pct.setText('—' if change is None else f'{change:+.2f}%' if change else '0.00%')
            pct.setForeground(QColor('#a9b9cc' if not change else '#ff7465' if change > 0 else '#36d891'))
            # Missing quotes go last in either ranking. Equal values use the
            # user's manual sequence, regardless of the preceding sort mode.
            if self.sort_mode == WATCHLIST:
                pct.sort_key = (index,)
            else:
                value = change or 0
                pct.sort_key = (change is None, value if self.sort_mode == ASCENDING else -value, index)
        self.legend.sortItems(CHANGE_COLUMN, Qt.SortOrder.AscendingOrder)
