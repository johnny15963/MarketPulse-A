"""Recorded shapes for Tencent's minute and daily stock responses, no network."""
from datetime import datetime, timezone
import json
import unittest
from unittest.mock import MagicMock, patch

import requests

from windows_app import stock_intraday as feed


AFTER = datetime.fromisoformat('2026-11-28T10:00:00+08:00')  # Saturday


def sample(symbol='sz000001', rows=None):
    quote = [''] * 31
    quote[:7] = [{'sz': '51', 'sh': '1', 'bj': '62'}[symbol[:2]],
                 '示例股', symbol[2:], '10.25', '10.00', '10.20', '250']
    quote[30] = '20261127161500'
    if rows is None:
        rows = ['0930 10.20 10 10200', '0931 10.23 20 20430', '1500 10.25 250 255213']
    return {'code': 0, 'data': {symbol: {'qt': {symbol: quote},
                                        'data': {'date': '20261127', 'data': rows}}}}


def response(data, status=200):
    req = MagicMock()
    req.__enter__.return_value = req
    req.status_code = status
    req.iter_content.return_value = [data if isinstance(data, bytes) else json.dumps(data).encode()]
    return req


class StockIntradayTests(unittest.TestCase):
    def test_actual_session_previous_close_and_trading_clock(self):
        rows = ['0925 10 5', '0930 10.20 10', '1130 10.27 20', '1200 12 20',
                '1300 10.27 20', '1301 10.24 30', '1500 10.25 250', '1530 11 251']
        result = feed._parse(sample(rows=rows), 'sz000001', AFTER)
        self.assertEqual(result, {
            'code': '000001', 'name': '示例股', 'source': '腾讯行情',
            'day': '2026-11-27', 'previous': 10.0,
            'points': {'09:30': 10.20, '11:30': 10.27, '13:01': 10.24, '15:00': 10.25},
        })

    def test_uses_beijing_time_and_excludes_future_minutes_and_placeholders(self):
        data = sample('bj920001', ['0930 10 0', '0931 10.22 1', '0932 10.3 2'])
        t = datetime(2026, 11, 27, 1, 31, tzinfo=timezone.utc)
        self.assertEqual(feed._parse(data, 'bj920001', t)['points'], {'09:31': 10.22})
        with self.assertRaises(ValueError):
            feed._parse(data, 'bj920001', t.replace(minute=20))
        with self.assertRaises(ValueError):
            feed._parse(data, 'bj920001', t.replace(day=26))
        data['data']['bj920001']['qt']['bj920001'][30] = '20261127093140'
        self.assertEqual(feed._parse(data, 'bj920001', AFTER)['points'], {'09:31': 10.22})

    def test_rejects_missing_quote_wrong_stock_invalid_previous_and_no_trades(self):
        for field, value in [(0, '1'), (2, '600519'), (4, '0'), (4, 'NaN'), (6, 0),
                             (30, ''), (30, '20261126150000')]:
            data = sample()
            data['data']['sz000001']['qt']['sz000001'][field] = value
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                feed._parse(data, 'sz000001', AFTER)
        for data in [None, {}, sample('sh600519'), {'code': 0, 'data': {'sz000001': {}}}]:
            with self.subTest(data=data), self.assertRaises(ValueError):
                feed._parse(data, 'sz000001', AFTER)

    def test_invalid_or_duplicate_data_never_becomes_a_flat_line(self):
        for rows in [[], ['0930 10.0 0'], ['0930 0 9'], ['0931 -5 1'], ['1000 NaN 9'],
                     ['0930 10 1', '0930 11 2'], ['0930'], ['0930 11 -1']]:
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                feed._parse(sample(rows=rows), 'sz000001', AFTER)

    @patch('windows_app.stock_intraday.requests.get')
    def test_query_uses_validated_symbol_https_and_bounded_transport(self, get):
        for code in [None, 'sh600519', '1234', '000001&foo', '999999']:
            with self.subTest(code=code), self.assertRaises(ValueError):
                feed.fetch_intraday(code)
        get.assert_not_called()
        with patch.object(feed, 'now', return_value=AFTER):
            for symbol in ['sh600519', 'sz000001', 'bj920001']:
                get.return_value = response(sample(symbol))
                self.assertEqual(feed.fetch_intraday(symbol[2:])['code'], symbol[2:])
                self.assertEqual(get.call_args.args[0], 'https://web.ifzq.gtimg.cn/appstock/app/minute/query')
                kwargs = get.call_args.kwargs
                self.assertEqual(kwargs['params'], {'code': symbol})
                self.assertFalse(kwargs['allow_redirects'])
                self.assertTrue(kwargs['stream'])
                self.assertEqual(kwargs['timeout'], (2, 3))
        get.side_effect = [response(b'blocked', 302), response(b'x' * 300000)]
        with self.assertRaisesRegex(ValueError, '过大'):
            feed.fetch_intraday('000001')

    @patch('windows_app.stock_intraday.requests.get')
    def test_retry_chooses_quote_date_only_and_rejects_conflicting_close(self, get):
        data = sample()
        stock = data['data']['sz000001']
        old = {'date': '20261126', 'prec': '9.8', 'data': ['1100 9.99 100']}
        current = dict(stock['data'], prec='10.0')
        stock['data'] = [old, current]
        get.side_effect = [requests.Timeout(), response(data)]
        with patch.object(feed, 'now', return_value=AFTER):
            result = feed.fetch_intraday('000001')
        self.assertEqual(get.call_count, 2)
        self.assertTrue(get.call_args.args[0].endswith('/day/query'))
        self.assertNotIn('11:00', result['points'])
        self.assertEqual(result['previous'], 10)
        current['prec'] = '9.80'
        with self.assertRaisesRegex(ValueError, '昨收'):
            feed._parse(data, 'sz000001', AFTER)
