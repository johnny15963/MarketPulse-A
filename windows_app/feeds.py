"""Direct public-market feeds; no original report runtime or external server required.

Amounts are yuan, financing is yi-yuan, and index identities are never substituted.
The small, pure parsers also define the validation boundary before SQLite writes.
"""
from __future__ import annotations

from concurrent.futures import CancelledError
from datetime import date, datetime, timedelta, timezone
import io
import json
import math
from pathlib import Path
import re
import threading
import time
import unicodedata
from urllib.parse import urlsplit
import xml.etree.ElementTree as ET
import zipfile

import requests

from .tdx import average_series


SHANGHAI = timezone(timedelta(hours=8), "Asia/Shanghai")
MINUTES = tuple(f"{m // 60:02d}:{m % 60:02d}" for m in range(24 * 60)
                if 570 <= m <= 690 or 781 <= m <= 900)
_MINUTES = frozenset(MINUTES)
_REQUESTS = threading.BoundedSemaphore(2)
_MAX_BYTES = 8 * 1024 * 1024
AVERAGE_SOURCE = "东方财富 800005 · 830000 备用，非同一指数"
TDX_AVERAGE_SOURCE = "通达信平均股价 880003（备用）"
QQ = {"Referer": "https://finance.qq.com/"}
EM = {"Referer": "https://quote.eastmoney.com/"}


class FeedError(ValueError):
    """Provider unavailable or response fails the persisted-data contract."""


def _require(condition, message):
    if not condition:
        raise FeedError(message)


def parse_day(value):
    value = str(value).strip()
    if re.fullmatch(r"\d{8}", value):
        value = value[:4] + "-" + value[4:6] + "-" + value[6:]
    _require(re.fullmatch(r"\d{4}-\d{2}-\d{2}", value), "交易日期格式无效")
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError as exc:
        raise FeedError("交易日期无效") from exc


def number(value, allow_zero=False):
    _require(not isinstance(value, bool), "行情数值不能为布尔值")
    try:
        result = float(str(value).strip().replace(",", ""))
    except (TypeError, ValueError) as exc:
        raise FeedError("行情数值缺失或无效") from exc
    _require(math.isfinite(result) and (result >= 0 if allow_zero else result > 0), "行情数值无效")
    return result


def _now(stamp):
    value = datetime.fromisoformat(stamp)
    _require(value.tzinfo is not None, "采集时间缺少时区")
    return value.astimezone(SHANGHAI)


def _clock(value):
    _require(re.fullmatch(r"\d{4}", value), "分钟格式无效")
    hour, minute = int(value[:2]), int(value[2:])
    _require(hour < 24 and minute < 60, "分钟时间无效")
    return f"{hour:02d}:{minute:02d}"


def _visible(day, minute, stamp):
    current = _now(stamp)
    today = current.date().isoformat()
    return day < today or day == today and minute <= current.strftime("%H:%M")


def completed_limit(end_day, stamp):
    current = _now(stamp)
    limit = current.date() - timedelta(days=int(current.hour < 15))
    return min(parse_day(end_day), limit.isoformat())


def json_wrapped(text):
    """Parse JSONP as inert data. Never evaluate downloaded JavaScript."""
    start, end = text.find("{"), text.rfind("}")
    _require(start >= 0 and end > start, "行情接口未返回 JSON 数据")
    try:
        result = json.loads(text[start:end + 1])
    except (TypeError, ValueError) as exc:
        raise FeedError("行情 JSON 数据无效") from exc
    _require(isinstance(result, dict), "行情 JSON 数据无效")
    return result


def _branch(payload, *keys):
    try:
        for key in keys:
            payload = payload[key]
        _require(payload is not None, "行情数据尚未提供")
        return payload
    except (KeyError, IndexError, TypeError) as exc:
        raise FeedError("行情响应缺少 " + "/".join(map(str, keys))) from exc


def _array(value):
    _require(isinstance(value, list), "行情行列表无效")
    return value


def parse_calendar(payload, stamp):
    rows = _array(_branch(payload, "data", "sh000001", "day"))
    today = _now(stamp).date().isoformat()
    days = sorted({parse_day(row[0]) for row in rows if isinstance(row, list) and len(row) >= 6})
    days = [day for day in days if day <= today]
    _require(len(days) >= 20, "实际行情交易日不足 20 日")
    return days


def _minute(day, minute, symbol, kind, value, source, stamp):
    return dict(day=day, minute=minute, symbol=symbol, kind=kind, value=value, source=source, fetchedAt=stamp)


def parse_cumulative(payload, symbol, stamp):
    _require(symbol in ("sh000001", "sz399001"), "累计成交额指数代码无效")
    days = _array(_branch(payload, "data", symbol, "data"))
    output, seen_days = [], set()
    for record in days:
        day = parse_day(_branch(record, "date"))
        _require(day not in seen_days, "分时日期重复")
        seen_days.add(day)
        values = {}
        for raw in _array(_branch(record, "data")):
            fields = str(raw).strip().split()
            _require(len(fields) >= 4, "缺少真实分钟累计成交额")
            minute = _clock(fields[0])
            if minute not in _MINUTES or not _visible(day, minute, stamp):
                continue
            _require(minute not in values, "累计成交额分钟重复")
            values[minute] = number(fields[3], allow_zero=True)
        if not values:
            continue
        _require("09:30" in values, "缺少 09:30 累计成交额")
        ordered = sorted(values.items())
        _require(all(b[1] >= a[1] for a, b in zip(ordered, ordered[1:])), "累计成交额倒退")
        output.extend(_minute(day, m, symbol, "amount", v, "腾讯财经 · 沪深真实累计成交额（元）", stamp)
                      for m, v in ordered)
    _require(output, "分钟累计成交额为空")
    return sorted(output, key=lambda r: (r["day"], r["minute"]))


def parse_average_strength(payload, stamp):
    data = _branch(payload, "data")
    _require(str(_branch(data, "code")) == "800005", "平均股价代码不匹配")
    previous = number(_branch(data, "preClose"))
    output, keys = [], set()
    for raw in _array(_branch(data, "trends")):
        fields = str(raw).split(",")
        _require(len(fields) >= 3 and len(fields[0]) >= 16, "平均股价分时格式无效")
        day, minute = parse_day(fields[0][:10]), fields[0][11:16]
        _clock(minute.replace(":", ""))
        if minute not in _MINUTES or not _visible(day, minute, stamp):
            continue
        key = day, minute
        _require(key not in keys, "平均股价分钟重复")
        keys.add(key)
        percent = (number(fields[2]) / previous - 1.0) * 100
        _require(math.isfinite(percent), "平均股价涨跌幅无效")
        output.append(_minute(day, minute, "800005", "percent", percent, AVERAGE_SOURCE, stamp))
    _require(output, "平均股价分时为空")
    _require(len({r["day"] for r in output}) == 1, "平均股价分时跨日，昨收口径不明确")
    return sorted(output, key=lambda r: r["minute"])


def parse_ths_strength(payload, symbol, stamp):
    _require(symbol == "883421", "全 A 分时指数代码不匹配")
    data = _branch(payload, "bk_" + symbol)
    day, previous = parse_day(_branch(data, "date")), number(_branch(data, "pre"))
    output, keys = [], set()
    for raw in str(_branch(data, "data")).split(";"):
        if not raw.strip():
            continue
        fields = raw.split(",")
        _require(len(fields) >= 2, "全 A 分时格式无效")
        minute = _clock(fields[0])
        if minute not in _MINUTES or not _visible(day, minute, stamp):
            continue
        _require(minute not in keys, "全 A 分钟重复")
        keys.add(minute)
        percent = (number(fields[1]) / previous - 1) * 100
        _require(math.isfinite(percent), "全 A 涨跌幅无效")
        output.append(_minute(day, minute, symbol, "percent", percent, "同花顺全 A 883421", stamp))
    _require(output, "全 A 分时为空")
    return sorted(output, key=lambda r: r["minute"])


def parse_sse(payload, requested_day):
    day = parse_day(requested_day)
    rows = [row for row in _array(_branch(payload, "result")) if str(row.get("PRODUCT_CODE")) == "17"]
    _require(len(rows) == 1 and parse_day(_branch(rows[0], "TRADE_DATE")) == day,
             "上交所股票汇总日期或类别不匹配")
    value = number(_branch(rows[0], "TRADE_AMT")) * 100_000_000.0
    _require(math.isfinite(value), "上交所成交金额无效")
    return value


def _xml(raw):
    try:
        text = raw.decode("utf-8-sig")
        _require("\x00" not in text, "Excel XML 必须为 UTF-8")
        _require(not re.search(r"<!\s*(DOCTYPE|ENTITY)", text, re.I), "Excel XML 不允许实体声明")
        return ET.fromstring(text)
    except (UnicodeError, ET.ParseError) as exc:
        raise FeedError("Excel XML 格式无效") from exc


def _nodes(root, name):
    return (node for node in root.iter() if node.tag.rsplit("}", 1)[-1] == name)


def _child_text(root, name):
    return "".join(next(_nodes(root, name), ET.Element("empty")).itertext())


def parse_szse(raw):
    """Read precisely the stock/yuan cell, including OOXML shared or inline strings."""
    _require(4 <= len(raw) <= 4 * 1024 * 1024 and raw[:2] == b"PK", "深交所未返回 Excel 报表")
    files = {}
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            entries = archive.infolist()
            _require(len(entries) <= 100, "Excel 包含过多文件")
            _require(sum(i.file_size for i in entries) <= _MAX_BYTES, "Excel 解压后过大")
            for entry in entries:
                keep = entry.filename == "xl/sharedStrings.xml" or re.fullmatch(r"xl/worksheets/sheet\d+\.xml", entry.filename)
                if keep:
                    _require(entry.filename not in files, "Excel 文件重复")
                    files[entry.filename] = archive.read(entry)
    except (zipfile.BadZipFile, RuntimeError, OSError) as exc:
        raise FeedError("深交所 Excel 压缩包无效") from exc
    shared = ["".join(n.itertext()) for n in _nodes(_xml(files["xl/sharedStrings.xml"]), "si")] if "xl/sharedStrings.xml" in files else []
    amounts = []
    for path, xml in files.items():
        if not path.startswith("xl/worksheets/"):
            continue
        type_column = amount_column = None
        for row_node in _nodes(_xml(xml), "row"):
            row = {}
            for cell in _nodes(row_node, "c"):
                reference = cell.get("r", "")
                match = re.fullmatch(r"([A-Z]+)[1-9]\d*", reference)
                _require(match, "Excel 单元格坐标无效")
                column = match.group(1)
                _require(column not in row, "Excel 同行单元格重复")
                value = _child_text(cell, "v")
                if cell.get("t") == "s":
                    _require(re.fullmatch(r"\d+", value) and int(value) < len(shared), "Excel 文本索引无效")
                    value = shared[int(value)]
                elif cell.get("t") == "inlineStr":
                    value = "".join("".join(n.itertext()) for n in _nodes(cell, "t"))
                row[column] = unicodedata.normalize("NFKC", value).strip()
            if "证券类别" in row.values() and "成交金额(元)" in row.values():
                _require(type_column is None, "Excel 统计表头重复")
                types = [c for c, v in row.items() if v == "证券类别"]
                amounts_columns = [c for c, v in row.items() if v == "成交金额(元)"]
                _require(len(types) == len(amounts_columns) == 1, "Excel 统计列重复")
                type_column, amount_column = types[0], amounts_columns[0]
            elif type_column and row.get(type_column) == "股票":
                amounts.append(number(row.get(amount_column)))
    _require(len(amounts) == 1, "深交所股票汇总行缺失或重复，或成交金额单位不为元")
    return amounts[0]


def parse_financing(payload, end_day, stamp):
    limit = completed_limit(end_day, stamp)
    output = {}
    for row in _array(_branch(payload, "result", "data")):
        day = parse_day(str(_branch(row, "STATISTICS_DATE"))[:10])
        if day > limit:
            continue
        value = number(_branch(row, "FIN_BALANCE"))
        _require(day not in output or output[day]["balanceYi"] == value, "融资余额同日数据冲突")
        output[day] = dict(day=day, balanceYi=value, source="东方财富两融账户统计 · FIN_BALANCE（亿元）", fetchedAt=stamp)
    _require(output, "融资余额尚未返回")
    return [output[d] for d in sorted(output)]


def _close_rows(rows, symbol, end_day, stamp, em_order=False):
    limit, output = completed_limit(end_day, stamp), {}
    for fields in rows:
        _require(len(fields) >= 5, "指数日 K 格式无效")
        day = parse_day(fields[0])
        if day > limit:
            continue
        opening = number(fields[1])
        closing = number(fields[2 if em_order else 4])
        high = number(fields[3 if em_order else 2])
        low = number(fields[4 if em_order else 3])
        _require(low <= min(opening, closing) <= max(opening, closing) <= high, "指数日 K 高低价无效")
        _require(day not in output or output[day]["close"] == closing, "指数同日收盘冲突")
        source = AVERAGE_SOURCE if symbol == "800005" else f"同花顺 {symbol} 日 K"
        output[day] = dict(day=day, symbol=symbol, close=closing, source=source, fetchedAt=stamp)
    return [output[d] for d in sorted(output)]


def parse_average_closes(payload, end_day, stamp):
    data = _branch(payload, "data")
    _require(str(_branch(data, "code")) == "800005", "平均股价日 K 代码不匹配")
    rows = [str(row).split(",") for row in _array(_branch(data, "klines"))]
    output = _close_rows(rows, "800005", end_day, stamp, True)
    _require(output, "平均股价日 K 为空")
    return output


def parse_ths_closes(payload, symbol, end_day, stamp):
    _require(symbol in ("830000", "883421"), "同花顺日 K 代码无效")
    rows = [row.split(",") for row in str(_branch(payload, "data")).split(";") if row.strip()]
    return _close_rows(rows, symbol, end_day, stamp)


class HttpMarketFeed:
    """Bounded HTTPS access with cooperative cancellation and two shared request slots."""
    def __init__(self, stop_event: threading.Event | None = None):
        self.stop_event = stop_event or threading.Event()
        self._token_lock = threading.Lock()
        self._token = ""
        self._token_until = 0.0
        self._minute_days = ()

    def _check(self):
        if self.stop_event.is_set():
            raise CancelledError("行情采集已停止")

    @staticmethod
    def _stamp():
        return datetime.now(SHANGHAI).isoformat(timespec="seconds")

    def _get(self, url, params=None, headers=None):
        self._check()
        _require(urlsplit(url).scheme == "https", "行情接口必须使用 HTTPS")
        while not _REQUESTS.acquire(timeout=0.2):
            self._check()
        try:
            self._check()
            started = time.monotonic()
            request_headers = {"User-Agent": "Mozilla/5.0", **(headers or {})}
            # Redirects are rejected so an upstream redirect cannot downgrade HTTPS.
            with requests.get(url, params=params, headers=request_headers, timeout=(4, 8),
                              stream=True, allow_redirects=False) as response:
                _require(200 <= response.status_code < 300, f"{urlsplit(url).hostname} 返回 HTTP {response.status_code}")
                length = response.headers.get("Content-Length")
                _require(not length or int(length) <= _MAX_BYTES, "行情响应过大")
                chunks, size = [], 0
                for chunk in response.iter_content(chunk_size=8192):
                    self._check()
                    _require(time.monotonic() - started <= 25, "行情请求超过 25 秒")
                    size += len(chunk)
                    _require(size <= _MAX_BYTES, "行情响应过大")
                    chunks.append(chunk)
                self._check()
                return b"".join(chunks)
        except requests.RequestException as exc:
            self._check()
            raise FeedError(f"{urlsplit(url).hostname} 网络请求失败（{type(exc).__name__}）") from exc
        finally:
            _REQUESTS.release()

    def _json(self, url, params=None, headers=None):
        try:
            return json_wrapped(self._get(url, params, headers).decode("utf-8-sig"))
        except UnicodeError as exc:
            raise FeedError("行情响应编码无效") from exc

    def _ths_headers(self):
        self._check()
        with self._token_lock:
            if time.monotonic() >= self._token_until:
                # Only this bundled, MIT-licensed script is executed; no remote JS.
                from py_mini_racer import MiniRacer
                script = (Path(__file__).parent / "assets" / "ths.js").read_text(encoding="utf-8")
                with MiniRacer() as engine:
                    engine.eval(script, timeout_sec=3, max_memory=64 * 1024 * 1024)
                    token = engine.call("v", timeout_sec=3)
                _require(isinstance(token, str) and re.fullmatch(r"[A-Za-z0-9_-]{20,512}", token), "同花顺本地请求标识生成失败")
                self._token, self._token_until = token, time.monotonic() + 300
            headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/122 Safari/537.36",
                       "Referer": "https://q.10jqka.com.cn/", "Cookie": "v=" + self._token}
        self._check()
        return headers

    def _try_hosts(self, hosts, callback):
        errors = []
        for host in hosts:
            self._check()
            try:
                return callback(host)
            except (FeedError, KeyError, TypeError, ValueError) as exc:
                errors.append(f"{host}: {str(exc)[:100]}")
        raise FeedError("东方财富接口暂不可用；" + "；".join(errors))

    def calendar(self):
        payload = self._json("https://web.ifzq.gtimg.cn/appstock/app/fqkline/get",
                             {"param": "sh000001,day,,,180,"}, QQ)
        return parse_calendar(payload, self._stamp())

    def cumulative(self):
        output = []
        for symbol in ("sh000001", "sz399001"):
            payload = self._json("https://web.ifzq.gtimg.cn/appstock/app/day/query", {"code": symbol}, QQ)
            output.extend(parse_cumulative(payload, symbol, self._stamp()))
        self._minute_days = tuple(sorted({row['day'] for row in output}))
        return output

    def strength(self, symbol):
        if symbol == "800005":
            def fetch(host):
                data = self._json(f"https://{host}.eastmoney.com/api/qt/stock/trends2/get", {
                    "secid": "47.800005", "fields1": "f1,f2,f3,f4,f5,f6,f7,f8,f9,f10,f11,f12,f13",
                    "fields2": "f51,f52,f53,f54,f55,f56,f57,f58", "ndays": "1", "iscr": "0"}, EM)
                rows = parse_average_strength(data, self._stamp())
                _require(not self._minute_days or rows[-1]['day'] == self._minute_days[-1], '东方财富返回历史交易日')
                return rows
            try:
                return self._try_hosts(("push2delay", "push2", "push2his"), fetch)
            except FeedError as original:
                try:
                    return self._tdx_average_strength()
                except (FeedError, OSError) as fallback:
                    raise FeedError(f'东方财富 800005 和通达信备用 880003 均不可用：{fallback}') from original
        _require(symbol == "883421", f"未配置 {symbol} 分时来源")
        base = 'https://d.10jqka.com.cn/v4/time/bk_883421/'
        try:
            data = self._json(base + 'last.js', headers=self._ths_headers())
            rows = parse_ths_strength(data, symbol, self._stamp())
            _require(not self._minute_days or rows[-1]['day'] == self._minute_days[-1], '同花顺 last.js 返回历史交易日')
            return rows
        except FeedError:
            data = self._json(base + 'today.js', headers={
                'Referer': 'https://q.10jqka.com.cn/',
                'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124 Safari/537.36',
            })
            rows = parse_ths_strength(data, symbol, self._stamp())
            _require(not self._minute_days or rows[-1]['day'] == self._minute_days[-1], '同花顺 today.js 返回历史交易日')
            return rows

    def _tdx_average_strength(self):
        days = self._minute_days if len(self._minute_days) >= 2 else self.calendar()
        previous, day = days[-2:]
        prior_close, prices = average_series(day, previous, self._check)
        stamp = self._stamp()
        rows = [_minute(day, minute, '880003', 'percent', (price / prior_close - 1) * 100, TDX_AVERAGE_SOURCE, stamp)
                for minute, price in zip(MINUTES[1:], prices) if _visible(day, minute, stamp)]
        _require(rows, '通达信分时尚未开始')
        return rows

    def turnover(self, day):
        day = parse_day(day)
        _require(day <= completed_limit(day, self._stamp()), "未收盘交易日不能保存正式日成交额")
        sh = self._json("https://query.sse.com.cn/commonQuery.do", {
            "sqlId": "COMMON_SSE_SJ_GPSJ_CJGK_MRGK_C", "PRODUCT_CODE": "01,02,03,11,17", "type": "inParams",
            "SEARCH_DATE": day}, {"Referer": "https://www.sse.com.cn/"})
        sh_yuan = parse_sse(sh, day)
        sz = self._get("https://www.szse.cn/api/report/ShowReport", {
            "SHOWTYPE": "xlsx", "CATALOGID": "1803_sczm", "TABKEY": "tab1", "txtQueryDate": day,
            "random": "0.39339437497296137"}, {"Referer": "https://www.szse.cn/"})
        return dict(day=day, shYuan=sh_yuan, szYuan=parse_szse(sz),
                    source="上交所每日股票概况＋深交所证券类别统计（股票，元）", fetchedAt=self._stamp())

    def financing(self, end_day):
        end_day = parse_day(end_day)
        data = self._json("https://datacenter-web.eastmoney.com/api/data/v1/get", {
            "reportName": "RPTA_WEB_MARGIN_DAILYTRADE", "columns": "ALL", "pageNumber": "1", "pageSize": "80",
            "sortColumns": "STATISTICS_DATE", "sortTypes": "-1", "filter": f"(STATISTICS_DATE<='{end_day}')"}, EM)
        return parse_financing(data, end_day, self._stamp())

    def closes(self, symbol, end_day):
        end_day = parse_day(end_day)
        if symbol == "800005":
            def fetch(host):
                data = self._json(f"https://{host}.eastmoney.com/api/qt/stock/kline/get", {
                    "secid": "47.800005", "fields1": "f1,f2,f3,f4,f5,f6", "fields2": "f51,f52,f53,f54,f55,f56,f57",
                    "klt": "101", "fqt": "0", "beg": "0", "end": end_day.replace("-", ""), "lmt": "80",
                    "ut": "fa5fd1943c7b386f172d6893dbfba10b"}, EM)
                return parse_average_closes(data, end_day, self._stamp())
            return self._try_hosts(("push2his", "push2delay", "push2"), fetch)
        _require(symbol in ("830000", "883421"), "未知指数代码")
        output, headers = {}, self._ths_headers()
        year = date.fromisoformat(end_day).year
        for y in (year, year - 1):
            data = self._json(f"https://d.10jqka.com.cn/v4/line/bk_{symbol}/01/{y}.js", headers=headers)
            for row in parse_ths_closes(data, symbol, end_day, self._stamp()):
                day = row["day"]
                _require(day not in output or output[day]["close"] == row["close"], "指数跨年收盘数据冲突")
                output[day] = row
            if len(output) >= 20:
                break
        _require(output, f"{symbol} 日 K 暂不可用")
        return [output[day] for day in sorted(output)]
