import os
import unittest
from unittest.mock import MagicMock, patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtNetwork import QNetworkReply
from PySide6.QtWidgets import QApplication

from windows_app.stock_lookup import StockLookup, _parse_name


class StockLookupTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_name_requires_matching_exchange_and_code(self):
        valid = 'v_s_sz000001="51~平安银行~000001~12.01~";\n'
        self.assertEqual(_parse_name('000001', valid.encode('gb18030')), '平安银行')
        for invalid in (valid.replace('sz', 'sh'), valid.replace('51~', '1~'),
                        valid.replace('~000001~', '~000002~'), valid + 'alert(1)',
                        valid.replace('平安银行', 'x' * 21), 'v_pv_none_match="1";'):
            with self.subTest(invalid=invalid):
                self.assertEqual(_parse_name('000001', invalid.encode('gb18030')), '')
        self.assertEqual(_parse_name('000001', b'\xff'), '')

    @patch('windows_app.stock_lookup.QNetworkAccessManager')
    def test_queries_one_symbol_only_on_request_and_handles_timeout(self, manager):
        lookup = StockLookup(None)
        result = []
        lookup.finished.connect(lambda code, name: result.append((code, name)))
        get = manager.return_value.get
        receive = manager.return_value.finished.connect.call_args.args[0]
        lookup.lookup('000001,600519')
        self.assertEqual(result.pop(), ('000001,600519', ''))
        get.assert_not_called()
        for symbol, market_id, name in [('sh600519', '1', '贵州茅台'), ('sz000001', '51', '平安银行'),
                                        ('bj920001', '62', '纬达光电')]:
            code = symbol[2:]
            reply = get.return_value = MagicMock()
            lookup.lookup(code)
            request = get.call_args.args[0]
            self.assertEqual(request.url().toString(), f'https://qt.gtimg.cn/q=s_{symbol}')
            self.assertEqual(request.transferTimeout(), 5000)
            self.assertEqual(result, [])
            reply.setProperty.assert_called_once_with('stockCode', code)
            reply.property.return_value = code
            reply.error.return_value = QNetworkReply.NetworkError.NoError
            reply.read.return_value = f'v_s_{symbol}="{market_id}~{name}~{code}~";'.encode('gb18030')
            receive(reply)
            self.assertEqual(result.pop(), (code, name))
            reply.deleteLater.assert_called_once()
        reply.error.return_value = QNetworkReply.NetworkError.TimeoutError
        receive(reply)
        self.assertEqual(result.pop(), (code, ''))
