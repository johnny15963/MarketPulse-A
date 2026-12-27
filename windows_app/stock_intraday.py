"""Bounded, single-stock requests for the sector comparison worker."""
from datetime import datetime
import json
import re
import time

import requests

from .core import MINUTES, ZONE, now
from .feeds import QQ, number, parse_day
from .stock_lookup import _exchange


_CLOCK = {minute.replace(':', ''): minute for minute in MINUTES}
_MARKETS = {'sh': '1', 'sz': '51', 'bj': '62'}


def _parse(payload, symbol, moment):
    if not isinstance(payload, dict) or payload.get('code') not in (0, '0'):
        raise ValueError('个股分时暂不可用')
    try:
        stock = payload['data'][symbol]
        quote = stock['qt'][symbol]
        series = stock['data']
    except (KeyError, TypeError) as exc:
        raise ValueError('没有该股票的分时数据') from exc
    if not isinstance(quote, list) or len(quote) < 31:
        raise ValueError('个股报价缺少交易日期')
    if str(quote[0]) != _MARKETS[symbol[:2]] or quote[2] != symbol[2:]:
        raise ValueError('股票代码或市场不匹配')
    try:
        quoted = datetime.strptime(quote[30], '%Y%m%d%H%M%S').replace(tzinfo=ZONE)
    except (TypeError, ValueError) as exc:
        raise ValueError('个股报价时间无效') from exc
    day = quoted.date().isoformat()
    moment = moment.astimezone(ZONE)
    if quoted.weekday() >= 5 or quoted.date() > moment.date():
        raise ValueError('个股交易日期无效')
    # qt[4] is the reference close for this quote date. qt[5] is today's open.
    previous = number(quote[4])
    if number(quote[6], allow_zero=True) == 0:
        raise ValueError('停牌或当日尚无成交')

    # minute/query supplies one record. day/query can supply five in any order.
    # Only the record matching the quote can use that quote's previous close.
    records = series if isinstance(series, list) else [series]
    same_day = [r for r in records if isinstance(r, dict) and parse_day(r.get('date')) == day]
    if len(same_day) != 1 or not isinstance(same_day[0].get('data'), list):
        raise ValueError('分时与报价交易日不匹配')
    record = same_day[0]
    if 'prec' in record and number(record['prec']) != previous:
        raise ValueError('个股昨收不一致')

    cutoff = min(moment, quoted).strftime('%H:%M')
    points = {}
    for raw in record['data']:
        fields = raw.split() if isinstance(raw, str) else []
        if len(fields) < 3 or not re.fullmatch(r'[0-9]{4}', fields[0]):
            raise ValueError('个股分时格式无效')
        minute = _CLOCK.get(fields[0])
        if not minute or minute > cutoff:
            continue
        if minute in points:
            raise ValueError('个股分时分钟重复')
        # An illiquid stock may show yesterday's close with zero cumulative volume
        # before the first trade. This is not a price observation for today.
        if number(fields[2], allow_zero=True) == 0:
            continue
        points[minute] = number(fields[1])
    if not points:
        raise ValueError('当日尚无有效分时')
    name = quote[1].strip() if isinstance(quote[1], str) else ''
    return {'code': symbol[2:], 'name': name[:20] if name.isprintable() else '',
            'day': day, 'previous': previous, 'points': dict(sorted(points.items())), 'source': '腾讯行情'}


def _request(endpoint, symbol):
    started = time.monotonic()
    data = bytearray()
    try:
        with requests.get(f'https://web.ifzq.gtimg.cn/appstock/app/{endpoint}/query',
                          params={'code': symbol}, headers={**QQ, 'User-Agent': 'Mozilla/5.0'},
                          stream=True, allow_redirects=False, timeout=(2, 3)) as response:
            if response.status_code != 200:
                raise ValueError(f'腾讯行情返回 HTTP {response.status_code}')
            for chunk in response.iter_content(8192):
                if time.monotonic() - started > 5:
                    raise ValueError('个股分时请求超时')
                data.extend(chunk)
                if len(data) > 256 * 1024:
                    raise ValueError('个股行情响应过大')
    except requests.RequestException as exc:
        raise ValueError('个股分时网络请求失败') from exc
    try:
        return json.loads(data)
    except (ValueError, RecursionError) as exc:
        raise ValueError('个股行情响应无效') from exc


def fetch_intraday(code: str) -> dict:
    """Fetch one session, retrying a transport failure once via the daily endpoint."""
    market = _exchange(code) if isinstance(code, str) else ''
    if not market:
        raise ValueError('暂不支持该股票代码')
    symbol = market + code
    try:
        payload = _request('minute', symbol)
    except ValueError:
        payload = _request('day', symbol)
    return _parse(payload, symbol, now())
