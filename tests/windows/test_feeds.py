"""Pure parser/transport tests; ordinary runs never contact market providers."""
import io
import json
from pathlib import Path
import threading
import unittest
from unittest.mock import patch
import zipfile
from concurrent.futures import CancelledError

from windows_app import feeds as f, tdx


STAMP = "2026-11-30T10:00:00+08:00"
AFTER_CLOSE = "2026-11-30T16:00:00+08:00"


def workbook(amount="123,456.78", header="成交金额（元）", duplicate=False, shared=False):
    values = ["证券类别", header, "股票", amount]
    cells = []
    for index, (ref, value) in enumerate(zip(("A1", "B1", "A2", "B2"), values)):
        if shared:
            cells.append(f'<c r="{ref}" t="s"><v>{index}</v></c>')
        else:
            cells.append(f'<c r="{ref}" t="inlineStr"><is><t>{value}</t></is></c>')
    first = '<row r="1">' + ''.join(cells[:2]) + '</row>'
    second = '<row r="2">' + ''.join(cells[2:]) + '</row>'
    xml = '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>' + first + second + (second if duplicate else '') + '</sheetData></worksheet>'
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as out:
        out.writestr("xl/worksheets/sheet1.xml", xml)
        if shared:
            out.writestr("xl/sharedStrings.xml", '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">' + ''.join(f'<si><t>{v}</t></si>' for v in values) + '</sst>')
    return stream.getvalue()


class FeedParserTests(unittest.TestCase):
    def test_calendar_uses_actual_dates_and_excludes_future(self):
        days = [f"2026-11-{n:02d}" for n in range(1, 31)] + ["2026-12-01"]
        data = {"data": {"sh000001": {"day": [[d, 1, 1, 1, 1, 1] for d in days]}}}
        result = f.parse_calendar(data, STAMP)
        self.assertEqual(result, days[:-1])
        self.assertEqual(len(f.MINUTES), 241)
        self.assertNotIn("13:00", f.MINUTES)

    def test_cumulative_retains_all_dates_and_true_yuan_not_volume(self):
        data = {"data": {"sh000001": {"data": [
            {"date": "20261127", "data": ["0930 1 8 1234567", "1500 1 9 2000000"]},
            {"date": "20261130", "data": ["0930 1 18 1000000", "1000 1 19 1500000", "1001 1 20 9999999"]},
            {"date": "20261201", "data": ["0930 1 0 100"]},
        ]}}}
        result = f.parse_cumulative(data, "sh000001", STAMP)
        self.assertEqual(len(result), 4)
        self.assertEqual(result[0]["value"], 1234567)
        self.assertEqual(result[-1]["minute"], "10:00")
        self.assertEqual(result[-1]["symbol"], "sh000001")

    def test_cumulative_rejects_decrease_duplicate_or_missing_open(self):
        for rows in (["0930 1 1 200", "0931 1 1 100"],
                     ["0930 1 1 100", "0930 1 1 100"], ["0931 1 1 100"]):
            with self.subTest(rows=rows), self.assertRaises(f.FeedError):
                f.parse_cumulative({"data": {"sh000001": {"data": [{"date": "20261127", "data": rows}]}}}, "sh000001", STAMP)

    def test_average_keeps_fallback_identity_and_negative_changes(self):
        data = {"data": {"code": "800005", "preClose": 10, "trends": ["2026-11-30 09:30,0,9.5", "2026-11-30 10:01,0,11"]}}
        result = f.parse_average_strength(data, STAMP)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["symbol"], "800005")
        self.assertAlmostEqual(result[0]["value"], -5)
        data["data"]["code"] = "830000"
        with self.assertRaises(f.FeedError):
            f.parse_average_strength(data, STAMP)

    def test_average_rejects_shared_denominator_across_days(self):
        data = {"data": {"code": "800005", "preClose": 10, "trends": ["2026-11-27 09:30,0,9.5", "2026-11-30 09:30,0,11"]}}
        with self.assertRaisesRegex(f.FeedError, "跨日"):
            f.parse_average_strength(data, STAMP)

    def test_ths_jsonp_is_only_parsed_as_data(self):
        payload = f.json_wrapped('callback({"bk_883421":{"date":"20261130","pre":100,"data":"0930,101;1300,123;1500,102;"}});')
        result = f.parse_ths_strength(payload, "883421", STAMP)
        self.assertEqual(len(result), 1)
        self.assertAlmostEqual(result[0]["value"], 1)
        with self.assertRaises(f.FeedError):
            f.json_wrapped("window.anything()")

    def test_tdx_minute_parser_reads_price_deltas_and_rejects_truncation(self):
        payload = bytes.fromhex('020000000000a4010000450000')
        self.assertEqual(tdx.parse_prices(payload), [1.0, 0.95])
        with self.assertRaisesRegex(ValueError, '截断'):
            tdx.parse_prices(payload[:-1])

    def test_sse_uses_stock_summary17_and_yi_to_yuan_once(self):
        data = {"result": [{"PRODUCT_CODE": "01", "TRADE_DATE": "20261127", "TRADE_AMT": "99"},
                           {"PRODUCT_CODE": "17", "TRADE_DATE": "20261127", "TRADE_AMT": "1234.56"}]}
        self.assertEqual(f.parse_sse(data, "2026-11-27"), 123456000000)
        with self.assertRaises(f.FeedError):
            f.parse_sse(data, "2026-11-26")

    def test_financing_is_already_yi_and_never_zero_filled(self):
        data = {"result": {"data": [{"STATISTICS_DATE": "2026-11-27 00:00:00", "FIN_BALANCE": 21142.33913319}]}}
        result = f.parse_financing(data, "2026-11-30", STAMP)
        self.assertEqual(result[0]["balanceYi"], 21142.33913319)
        self.assertEqual(result[0]["day"], "2026-11-27")
        data["result"]["data"][0]["FIN_BALANCE"] = None
        with self.assertRaises(f.FeedError):
            f.parse_financing(data, "2026-11-30", STAMP)

    def test_index_close_excludes_unclosed_today_and_retains_code(self):
        payload = {"data": "20261127,10,12,9,11;20261130,11,13,10,12;"}
        result = f.parse_ths_closes(payload, "830000", "2026-11-30", STAMP)
        self.assertEqual([(r["day"], r["symbol"], r["close"]) for r in result], [("2026-11-27", "830000", 11)])
        self.assertEqual(len(f.parse_ths_closes(payload, "830000", "2026-11-30", AFTER_CLOSE)), 2)

    def test_em_ohlc_order_and_invalid_high_low(self):
        data = {"data": {"code": "800005", "klines": ["2026-11-27,10,11,12,9,100"]}}
        self.assertEqual(f.parse_average_closes(data, "2026-11-30", STAMP)[0]["close"], 11)
        data["data"]["klines"] = ["2026-11-27,10,11,9,12,100"]
        with self.assertRaises(f.FeedError):
            f.parse_average_closes(data, "2026-11-30", STAMP)

    def test_dates_numbers_and_timezone_are_strict(self):
        self.assertEqual(f.parse_day("20261127"), "2026-11-27")
        for bad in ("2026-02-30", "27/11/2026"):
            with self.assertRaises(f.FeedError):
                f.parse_day(bad)
        for bad in (None, True, "NaN", "Inf", -1):
            with self.assertRaises(f.FeedError):
                f.number(bad)
        self.assertEqual(f.completed_limit("2026-11-30", "2026-11-30T06:59:00+00:00"), "2026-11-29")
        self.assertEqual(f.completed_limit("2026-11-30", "2026-11-30T07:00:00+00:00"), "2026-11-30")

    def test_xlsx_shared_and_inline_strings(self):
        for shared in (False, True):
            self.assertEqual(f.parse_szse(workbook(shared=shared)), 123456.78)

    def test_xlsx_rejects_wrong_units_duplicate_rows_and_html(self):
        for raw in (workbook(header="成交金额(亿元)"), workbook(duplicate=True), b'<html>Error</html>'):
            with self.assertRaises(f.FeedError):
                f.parse_szse(raw)

    def test_xlsx_rejects_entity_declarations_and_expansion(self):
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as out:
            out.writestr("xl/worksheets/sheet1.xml", '<!DOCTYPE x [<!ENTITY a "x">]><worksheet/>')
        with self.assertRaisesRegex(f.FeedError, "实体"):
            f.parse_szse(stream.getvalue())
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as out:
            out.writestr("other", b"0" * (8 * 1024 * 1024 + 1))
        with self.assertRaisesRegex(f.FeedError, "过大"):
            f.parse_szse(stream.getvalue())

    def test_real_szse_fixture_20261127(self):
        path = Path(__file__).resolve().parents[2] / "windows_app/assets/fixtures/szse_2026-11-27.xlsx"
        self.assertEqual(f.parse_szse(path.read_bytes()), 1071287179287.79)


class FeedTransportTests(unittest.TestCase):
    def test_average_uses_separate_tdx_code_after_eastmoney_failure(self):
        feed = f.HttpMarketFeed()
        feed._minute_days = ('2026-11-27', '2026-11-30')
        with patch.object(feed, '_json', side_effect=f.FeedError('connection closed')), \
                patch.object(feed, '_stamp', return_value=STAMP), \
                patch.object(f, 'average_series', return_value=(10, [11, 9])) as fetch:
            rows = feed.strength('800005')
        fetch.assert_called_once_with('2026-11-30', '2026-11-27', feed._check)
        self.assertEqual([(r['minute'], r['symbol']) for r in rows], [('09:31', '880003'), ('09:32', '880003')])
        self.assertAlmostEqual(rows[0]['value'], 10)
        self.assertAlmostEqual(rows[1]['value'], -10)

    def test_ths_today_fallback_keeps_the_hushen_index(self):
        feed = f.HttpMarketFeed()
        feed._minute_days = ('2026-11-27', '2026-11-30')
        payload = {'bk_883421': {'date': '20261130', 'pre': 100, 'data': '0930,101;'}}
        with patch.object(feed, '_ths_headers', return_value={'Cookie': 'test'}), \
                patch.object(feed, '_stamp', return_value=STAMP), \
                patch.object(feed, '_json', side_effect=[f.FeedError('unavailable'), payload]) as request:
            rows = feed.strength('883421')
        self.assertEqual(rows[0]['symbol'], '883421')
        self.assertTrue(request.call_args.args[0].endswith('bk_883421/today.js'))
        self.assertNotIn('Cookie', request.call_args.kwargs['headers'])

    def test_cancelled_request_never_contacts_provider(self):
        stop = threading.Event()
        stop.set()
        with patch.object(f.requests, "get") as request, self.assertRaises(CancelledError):
            f.HttpMarketFeed(stop).calendar()
        request.assert_not_called()

    def test_insecure_url_is_rejected_before_request(self):
        with patch.object(f.requests, "get") as request, self.assertRaises(f.FeedError):
            f.HttpMarketFeed()._get("http://example.com")
        request.assert_not_called()

    def test_host_retry_does_not_swallow_cancellation(self):
        feed = f.HttpMarketFeed()
        with self.assertRaises(CancelledError):
            feed._try_hosts(["a", "b"], lambda host: (_ for _ in ()).throw(CancelledError()))

    def test_bundled_token_runs_with_pinned_modern_mini_racer(self):
        from importlib.metadata import version
        self.assertEqual(version("mini-racer"), "0.12.4")
        feed = f.HttpMarketFeed()
        headers = feed._ths_headers()
        self.assertRegex(headers["Cookie"], r"^v=[A-Za-z0-9_-]{20,512}$")
        self.assertEqual(feed._ths_headers()["Cookie"], headers["Cookie"])


if __name__ == "__main__":
    unittest.main()
