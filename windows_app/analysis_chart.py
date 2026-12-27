"""A shared trading-minute and percentage scale for every stock in a sector."""
from dataclasses import dataclass
import math

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QWidget

from .core import MINUTES


PALETTE = ('#58b1ff', '#ffba5a', '#4edac2', '#dc94ff', '#ff7589',
           '#b4e36a', '#8c92ff', '#ef9ad1', '#54deff', '#e3d68c')
SLOTS = {minute: idx for idx, minute in enumerate(MINUTES)}
TICKS = ((0, '09:30'), (60, '10:30'), (120, '11:30 / 13:00'), (180, '14:00'), (240, '15:00'))


@dataclass
class Trace:
    code: str
    name: str
    color: str
    prices: dict
    changes: dict
    note: str


def traces_for_day(stocks, cache, day, errors, pending):
    """Keep the order and legend entries stable as requests finish out of order."""
    traces = []
    for i, stock in enumerate(stocks):
        code = stock['code']
        data = cache.get(code, {})
        prices, changes = {}, {}
        note = errors.get(code, '')
        if data and data['day'] == day:
            prices = data['points']
            changes = {t: (p / data['previous'] - 1) * 100 for t, p in prices.items()}
        elif code in pending:
            note = '更新中'
        elif data and not note:
            note = f"仅有 {data['day']} 分时"
        # The saved watchlist can be reordered. Use the original color slot,
        # independently of both the watchlist order and the percentage ranking.
        slot = stock.get('color_index', i)
        color = PALETTE[slot] if slot < len(PALETTE) else QColor.fromHsvF((slot * 0.618034) % 1, .60, 1).name()
        name = stock['name'] or data.get('name', '')
        traces.append(Trace(code, name, color, prices, changes, note))
    return traces


def percent_ticks(traces):
    lo = hi = 0.0
    for line in traces:
        if line.changes:
            lo = min(lo, min(line.changes.values()))
            hi = max(hi, max(line.changes.values()))
    if lo == hi:
        return [-1, -.5, 0, .5, 1]
    padding = (hi - lo) * .055
    target = max(.01, (hi - lo + 2 * padding) / 5)
    scale = 10 ** math.floor(math.log10(target))
    step = next(x * scale for x in (1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10) if x * scale >= target)
    return [i * step for i in range(math.floor((lo - padding) / step),
                                    math.ceil((hi + padding) / step) + 1)]


class ComparisonChart(QWidget):
    cursorChanged = Signal(str)

    def __init__(self):
        super().__init__()
        self.setAccessibleName('板块个股分时涨跌幅叠加图')
        self.setMouseTracking(True)
        self.setMinimumHeight(126)
        self.traces = []
        self.visible_rows = ()
        self.minute = ''
        self.highlight = -1
        self.message = self._data_message = ''
        self._paths = []

    def set_data(self, traces, message, hidden=()):
        self.traces, self._data_message = traces, message
        self._paths = []
        for line in traces:
            path = QPainterPath()
            dots = []
            for minute, change in line.changes.items():
                i = SLOTS[minute]
                # Missing observations break the path. Retain even isolated trades.
                if i and MINUTES[i - 1] in line.changes:
                    path.lineTo(i, change)
                else:
                    path.moveTo(i, change)
                    if i == 240 or MINUTES[i + 1] not in line.changes:
                        dots.append(QPointF(i, change))
            if line.changes:
                dots.append(path.currentPosition())
            self._paths.append((path, dots))
        self.set_hidden(hidden)

    def set_hidden(self, hidden):
        # Keep original row indices for the legend, colors and hover highlighting.
        selected = [i for i, line in enumerate(self.traces) if line.code not in hidden]
        self.visible_rows = tuple(i for i in selected if self.traces[i].changes)
        self.ticks = percent_ticks(self.traces[i] for i in self.visible_rows)
        self.message = self._data_message
        if self.traces and not selected:
            self.message = '已隐藏全部分时线，点击下方圆点选择个股，或点击「全选」'
        elif selected and not self.visible_rows and not self.message:
            self.message = '已选股票暂无分时，可点击下方圆点显示其他股票'
        if self.highlight not in self.visible_rows:
            self.highlight = -1
        if not self.visible_rows:
            self.select_minute('')
        self.update()

    def plot(self):
        return QRectF(57, 34, self.width() - 80, self.height() - 61)

    def focus_line(self, row):
        if row not in self.visible_rows:
            row = -1
        if self.highlight != row:
            self.highlight = row
            self.update()

    def select_minute(self, minute):
        if self.minute != minute:
            self.minute = minute
            self.cursorChanged.emit(minute)
            self.update()

    def mouseMoveEvent(self, event):
        rect = self.plot()
        minute = ''
        if rect.contains(event.position()) and not self.message:
            slot = round((event.position().x() - rect.left()) * 240 / rect.width())
            minute = MINUTES[slot]
        self.select_minute(minute)

    def leaveEvent(self, event):
        self.select_minute('')
        super().leaveEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        try:
            self._draw(painter)
        finally:
            painter.end()

    def _draw(self, painter):
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(QColor('#0a111d'))
        painter.setPen(QColor('#203248'))
        painter.drawRoundedRect(QRectF(self.rect()).adjusted(.5, .5, -.5, -.5), 7, 7)
        painter.setPen(QColor('#a6bcd5'))
        if self.message or not self.traces:
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self.message)
            return
        rect = self.plot()
        lo, hi = self.ticks[0], self.ticks[-1]
        right = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        center = Qt.AlignmentFlag.AlignCenter
        painter.drawText(12, 19, '涨跌幅 · 较昨收')
        caption = self.minute or f'{len(self.visible_rows)} / {len(self.traces)} 只'
        if 0 <= self.highlight < len(self.traces):
            line = self.traces[self.highlight]
            painter.setPen(QColor(line.color))
            caption = f'{line.name}  {line.code}'
        painter.drawText(QRectF(110, 3, self.width() - 124, 24), right, caption)

        def x(i):
            return rect.left() + rect.width() * i / 240

        def y(change):
            return rect.bottom() - (change - lo) / (hi - lo) * rect.height()

        for slot, label in TICKS:
            px = x(slot)
            painter.setPen(QPen(QColor('#394961' if slot == 120 else '#1c2b40'), 1,
                                Qt.PenStyle.DashLine if slot == 120 else Qt.PenStyle.SolidLine))
            painter.drawLine(QPointF(px, rect.top()), QPointF(px, rect.bottom()))
            painter.setPen(QColor('#8fa4bc'))
            painter.drawText(QRectF(px - 47, rect.bottom() + 3, 94, 20), center, label)
        for tick in self.ticks:
            py = y(tick)
            painter.setPen(QPen(QColor('#52657d' if tick == 0 else '#1f3043'), 1,
                                Qt.PenStyle.DashLine if tick == 0 else Qt.PenStyle.SolidLine))
            painter.drawLine(QPointF(rect.left(), py), QPointF(rect.right(), py))
            painter.setPen(QColor('#aabdd1'))
            label = f'{tick:+.2f}'.rstrip('0').rstrip('.') + '%' if tick else '0%'
            painter.drawText(QRectF(1, py - 8, 49, 16), right, label)

        painter.save()
        painter.translate(rect.left(), rect.bottom() + lo * rect.height() / (hi - lo))
        painter.scale(rect.width() / 240, -rect.height() / (hi - lo))
        transform = painter.worldTransform()
        painter.restore()
        painter.setBrush(Qt.BrushStyle.NoBrush)
        for idx in sorted(self.visible_rows, key=lambda i: i == self.highlight):
            path, dots = self._paths[idx]
            color = QColor(self.traces[idx].color)
            if self.highlight >= 0 and self.highlight != idx:
                color.setAlpha(60)
            painter.setPen(QPen(color, 2.1 if self.highlight == idx else 1.4,
                                Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            painter.drawPath(transform.map(path))
            for dot in dots:
                painter.drawEllipse(transform.map(dot), 1.35, 1.35)
        if self.minute:
            px = x(SLOTS[self.minute])
            painter.setPen(QPen(QColor('#b6c8dc'), 1, Qt.PenStyle.DashLine))
            painter.drawLine(QPointF(px, rect.top()), QPointF(px, rect.bottom()))
            for idx in self.visible_rows:
                line = self.traces[idx]
                if self.minute in line.changes:
                    painter.setPen(QPen(QColor('#091322'), 1))
                    painter.setBrush(QColor(line.color))
                    painter.drawEllipse(QPointF(px, y(line.changes[self.minute])), 3.5, 3.5)
