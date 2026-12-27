"""Windows navigation and controls around the daily report's market energy panel."""
import json

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen, QPolygonF
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import (QCheckBox, QComboBox, QHBoxLayout, QLabel, QMainWindow,
                               QPushButton, QStackedWidget, QTabBar, QVBoxLayout, QWidget)

from market_energy_panel import render_energy_document, render_energy_panel

from .view import INDEX_OVERLAYS
from .sector_analysis import SectorAnalysisPage
from .watchlist_ui import WatchlistPage


STYLE = '''
QMainWindow, QWidget#canvas { background:#091322; color:#e4edf8; }
QWidget#navigation { background:#0c192a; border-right:1px solid #22344a; }
QWidget { color:#e4edf8; font-family:"Microsoft YaHei UI","Segoe UI"; font-size:11px; }
QLabel { background:transparent; }
QLabel#muted { color:#91a5bf; }
QLabel#issue { color:#e9c58c; background:#30291f; border:1px solid #57452a; border-radius:5px; padding:4px 6px; }
QPushButton { background:#172a42; border:1px solid #304762; border-radius:5px; padding:4px 7px; }
QPushButton:hover { background:#233e5c; border-color:#547fa8; }
QPushButton:disabled { color:#708299; }
QPushButton#primary { background:#295d8d; border-color:#3c78ac; }
QComboBox { background:#14283f; border:1px solid #304762; border-radius:5px; padding:4px 7px; min-width:110px; }
QComboBox QAbstractItemView { background:#15283e; selection-background-color:#30577e; border:1px solid #3f5a79; }
QCheckBox { spacing:4px; }
QCheckBox:focus { color:#fff; }
QCheckBox::indicator { width:8px; height:8px; border-radius:5px; border:1px solid #91a5bf; background:transparent; }
QCheckBox[overlay="ths_all_a"]::indicator:checked { background:#e879f9; border-color:#e879f9; }
QCheckBox[overlay="average_price"]::indicator:checked { background:#35d0ba; border-color:#35d0ba; }
'''


class SideTabs(QTabBar):
    """Keep horizontal labels and native tab keyboard navigation on the left."""

    def __init__(self):
        super().__init__()
        self.setShape(QTabBar.Shape.RoundedWest)
        self.setExpanding(False)
        self.setDrawBase(False)
        self.setUsesScrollButtons(False)
        self.setMouseTracking(True)
        self.setAccessibleName('页面切换')
        self.addTab('市场量能')
        self.addTab('板块自选')
        self.addTab('板块分时')

    def tabSizeHint(self, index):
        return QSize(66, 64)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        for i in range(self.count()):
            rect = self.tabRect(i)
            active = i == self.currentIndex()
            painter.save()
            painter.translate(rect.topLeft())
            painter.setPen(Qt.PenStyle.NoPen)
            if active or rect.contains(self.mapFromGlobal(self.cursor().pos())):
                painter.setBrush(QColor('#183655' if active else '#12263e'))
                painter.drawRoundedRect(5, 3, 56, 58, 7, 7)
            if active:
                painter.setBrush(QColor('#58a9ff'))
                painter.drawRoundedRect(0, 18, 3, 28, 1.5, 1.5)
            color = QColor('#80c1ff' if active else '#9daec6')
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(color, 1.7, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            if i == 0:
                painter.drawPolyline(QPolygonF([QPointF(x, y) for x, y in (
                    (23, 25), (27, 25), (31, 17), (35, 30), (39, 22), (43, 22))]))
            elif i == 1:
                for x in (25, 35):
                    for y in (15, 25):
                        painter.drawRoundedRect(QRectF(x, y, 6.5, 6.5), 1.4, 1.4)
            else:
                painter.drawPolyline(QPolygonF([QPointF(x, y) for x, y in (
                    (24, 24), (30, 18), (36, 21), (42, 15))]))
                painter.drawPolyline(QPolygonF([QPointF(x, y) for x, y in (
                    (24, 29), (30, 26), (36, 30), (42, 23))]))
            if self.hasFocus() and active:
                painter.setPen(QPen(color, 1, Qt.PenStyle.DotLine))
                painter.drawRoundedRect(6, 4, 54, 56, 6, 6)
            painter.setPen(QColor('#eff7ff') if active else color)
            painter.drawText(0, 34, rect.width(), 21, Qt.AlignmentFlag.AlignCenter, self.tabText(i))
            painter.restore()
        painter.end()


class MainWindow(QMainWindow):
    refreshRequested = Signal()
    daySelected = Signal(object)
    indexToggled = Signal(str, bool)

    def __init__(self):
        super().__init__()
        self.setWindowTitle('市场量能 · 本地行情')
        self.resize(610, 440)
        self.setMinimumSize(525, 320)
        self.setStyleSheet(STYLE)
        self._dates = None
        self._energy = None
        self._panel = ''
        self._loaded = False
        self.energy_rendered = False

        canvas = QWidget()
        canvas.setObjectName('canvas')
        self.setCentralWidget(canvas)
        outer = QHBoxLayout(canvas)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        rail = QWidget()
        rail.setObjectName('navigation')
        navigation = QVBoxLayout(rail)
        navigation.setContentsMargins(0, 4, 1, 0)
        self.tabs = SideTabs()
        navigation.addWidget(self.tabs)
        navigation.addStretch()
        outer.addWidget(rail)
        self.pages = QStackedWidget()
        outer.addWidget(self.pages, 1)
        self.energy_page = QWidget()
        self.watchlist_page = WatchlistPage()
        self.analysis_page = SectorAnalysisPage()
        self.pages.addWidget(self.energy_page)
        self.pages.addWidget(self.watchlist_page)
        self.pages.addWidget(self.analysis_page)
        self.analysis_page.manageRequested.connect(lambda: self.tabs.setCurrentIndex(1))
        self.tabs.currentChanged.connect(self.pages.setCurrentIndex)
        self.tabs.currentChanged.connect(lambda i: self.setWindowTitle(f'{self.tabs.tabText(i)} · 本地行情'))
        self.tabs.setCurrentIndex(0)

        layout = QVBoxLayout(self.energy_page)
        layout.setContentsMargins(10, 7, 10, 6)
        layout.setSpacing(5)
        toolbar = QHBoxLayout()
        layout.addLayout(toolbar)

        self.date_combo = QComboBox()
        self.date_combo.setAccessibleName('交易日期')
        self.date_combo.currentIndexChanged.connect(lambda _: self.daySelected.emit(self.date_combo.currentData()))
        toolbar.addWidget(self.date_combo)
        self.latest_button = QPushButton('返回最新')
        self.latest_button.clicked.connect(lambda: self.daySelected.emit(None))
        self.latest_button.hide()
        toolbar.addWidget(self.latest_button)
        toolbar.addStretch()
        self.index_toggles = {}
        for key, label in INDEX_OVERLAYS.items():
            toggle = QCheckBox(label)
            toggle.setProperty('overlay', key)
            toggle.setToolTip(f'显示或隐藏{label}曲线')
            toggle.setChecked(True)
            toggle.toggled.connect(lambda checked, index=key: self.indexToggled.emit(index, checked))
            self.index_toggles[key] = toggle
            toolbar.addWidget(toggle)
        self.refresh_button = QPushButton('刷新行情')
        self.refresh_button.setObjectName('primary')
        self.refresh_button.clicked.connect(self.refreshRequested.emit)
        toolbar.addWidget(self.refresh_button)

        self.issue_label = QLabel()
        self.issue_label.setObjectName('issue')
        self.issue_label.setTextFormat(Qt.TextFormat.PlainText)
        self.issue_label.setWordWrap(True)
        self.issue_label.hide()
        layout.addWidget(self.issue_label)
        self.energy_view = QWebEngineView()
        self.energy_view.setAccessibleName('市场量能')
        self.energy_view.setZoomFactor(0.5)
        self.energy_view.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
        self.energy_view.page().setBackgroundColor(QColor('#091322'))
        self.energy_view.loadFinished.connect(self._document_loaded)
        layout.addWidget(self.energy_view, 1)
        self.activity_label = QLabel()
        self.activity_label.setObjectName('muted')
        self.activity_label.setTextFormat(Qt.TextFormat.PlainText)
        self.activity_label.setWordWrap(True)
        self.stamp_label = QLabel()
        self.stamp_label.setObjectName('muted')
        footer = QHBoxLayout()
        footer.addWidget(self.activity_label, 1)
        footer.addWidget(self.stamp_label)
        layout.addLayout(footer)
        self.energy_view.setHtml(render_energy_document(''))
        self.render({})

    def _document_loaded(self, success):
        self._loaded = success
        if success:
            self._update_panel()
        else:
            self.activity_label.setText('市场量能页面加载失败。')

    def _update_panel(self):
        panel = self._panel
        self.energy_rendered = False
        if self._loaded:
            def rendered(result):
                if self._panel == panel:
                    self.energy_rendered = result is True

            self.energy_view.page().runJavaScript(
                'document.getElementById("energy").innerHTML = ' + json.dumps(panel) + '; true', rendered
            )

    def render(self, view):
        dates = tuple(sorted(view.get('dates', []), reverse=True))
        selected = view.get('selected_date')
        self.date_combo.blockSignals(True)
        try:
            if dates != self._dates:
                self._dates = dates
                self.date_combo.clear()
                latest = dates[0] if dates else '最新交易日'
                self.date_combo.addItem(f'{latest} · 自动更新', None)
                for day in dates[1:]:
                    self.date_combo.addItem(day, day)
            self.date_combo.setCurrentIndex(max(0, self.date_combo.findData(selected)))
        finally:
            self.date_combo.blockSignals(False)
        self.latest_button.setVisible(selected is not None)

        busy = view.get('busy', False)
        self.refresh_button.setEnabled(not busy)
        self.refresh_button.setText('更新中…' if busy else '刷新行情')
        stamp = view.get('updated_at')
        self.stamp_label.setText('最近采集  ' + stamp.replace('T', ' ') if stamp else '')
        issues = view.get('issues', [])
        self.issue_label.setText('　'.join(issues))
        self.issue_label.setVisible(bool(issues))
        self.activity_label.setText(view.get('status', ''))

        energy = view.get('energy')
        if energy is not None and energy != self._energy:
            self._energy = energy
            self._panel = render_energy_panel(energy, include_checkpoints=False, include_note=False, keep_index_legends=True)
            self._update_panel()
