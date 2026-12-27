"""Optional, single-symbol Tencent name lookup for the stock editor."""
import re

from PySide6.QtCore import QObject, QUrl, Signal, Slot
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest


def _exchange(code):
    if not re.fullmatch(r'[0-9]{6}', code):
        return ''
    if code.startswith(('60', '68')):
        return 'sh'
    if code.startswith(('00', '30')):
        return 'sz'
    if code.startswith(('4', '8', '92')):
        return 'bj'
    return ''


def _parse_name(code, payload):
    market = _exchange(code)
    if not market or len(payload) > 4096:
        return ''
    try:
        text = payload.decode('gb18030').strip()
    except UnicodeDecodeError:
        return ''
    # Check both the quoted symbol and the exchange/code in the payload.
    market_id = {'sh': '1', 'sz': '51', 'bj': '62'}[market]
    match = re.fullmatch(
        rf'v_s_{market}{code}="{market_id}~([^~"<>]{{1,20}})~{code}~[^"\r\n]*";', text)
    name = match[1].strip() if match else ''
    return name if name.isprintable() else ''


class StockLookup(QObject):
    finished = Signal(str, str)

    def __init__(self, parent):
        super().__init__(parent)
        self._manager = QNetworkAccessManager(self)
        self._manager.finished.connect(self._receive)

    def lookup(self, code):
        market = _exchange(code)
        if not market:
            self.finished.emit(code, '')
            return
        request = QNetworkRequest(QUrl(f'https://qt.gtimg.cn/q=s_{market}{code}'))
        request.setTransferTimeout(5000)
        request.setAttribute(QNetworkRequest.Attribute.RedirectPolicyAttribute,
                             QNetworkRequest.RedirectPolicy.SameOriginRedirectPolicy)
        self._manager.get(request).setProperty('stockCode', code)

    @Slot(QNetworkReply)
    def _receive(self, reply):
        code = reply.property('stockCode')
        name = ''
        if reply.error() == QNetworkReply.NetworkError.NoError:
            name = _parse_name(code, bytes(reply.read(4097)))
        reply.deleteLater()
        self.finished.emit(code, name)
