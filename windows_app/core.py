from datetime import datetime, date, timedelta, timezone
import math

ZONE = timezone(timedelta(hours=8))
MINUTES = tuple(f'{h:02d}:{m:02d}' for h in range(24) for m in range(60)
                if '09:30' <= f'{h:02d}:{m:02d}' <= '11:30' or '13:01' <= f'{h:02d}:{m:02d}' <= '15:00')


def now():
    return datetime.now(ZONE)


def stamp():
    return now().isoformat(timespec='seconds')


def parse_stamp(value):
    return datetime.fromisoformat(value.replace('Z', '+00:00'))


def valid_day(value):
    try:
        return isinstance(value, str) and date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def completed(day, moment=None):
    moment = (moment or now()).astimezone(ZONE)
    today = moment.date().isoformat()
    return day < today or (day == today and moment.strftime('%H:%M') >= '15:00')


def phase(moment=None):
    moment = (moment or now()).astimezone(ZONE)
    t = moment.strftime('%H:%M')
    if moment.weekday() >= 5:
        return '休市'
    if '09:30' <= t <= '11:30' or '13:00' <= t <= '15:00':
        return '盘中'
    return '盘前' if t < '09:30' else '午休' if t < '13:00' else '已收盘'


def finite(value, positive=False):
    return not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value) and (not positive or value > 0)


def archive_validate(a):
    if not isinstance(a, dict) or a.get('version') != 1:
        raise ValueError('不支持此备份版本')
    if parse_stamp(a['exportedAt']).tzinfo is None:
        raise ValueError('备份导出时间须含时区')
    sessions = a['sessions']
    if not all(valid_day(d) for d in sessions) or len(set(sessions)) != len(sessions):
        raise ValueError('备份交易日无效或重复')
    fields = {'minutes': ('day', 'minute', 'symbol', 'kind'), 'turnovers': ('day',),
              'financing': ('day',), 'closes': ('day', 'symbol')}
    for kind, keys in fields.items():
        seen = set()
        for row in a[kind]:
            if row['day'] not in sessions or not isinstance(row.get('source'), str) or not row['source']:
                raise ValueError('备份缺少交易日或来源')
            parsed = parse_stamp(row['fetchedAt'])
            if parsed.tzinfo is None:
                raise ValueError('采集时间须含时区')
            key = tuple(row[k] for k in keys)
            if key in seen:
                raise ValueError('备份记录主键重复')
            seen.add(key)
            if kind == 'minutes':
                ok = row['minute'] in MINUTES and finite(row['value'])
                ok = ok and ((row['kind'] == 'amount' and row['symbol'] in ('sh000001', 'sz399001', 'total') and row['value'] >= 0)
                             or (row['kind'] == 'percent' and row['symbol'] in ('800005', '830000', '880003', '883421')))
            elif kind == 'turnovers':
                ok = finite(row['shYuan'], True) and finite(row['szYuan'], True)
            elif kind == 'financing':
                ok = finite(row['balanceYi'], True)
            else:
                ok = finite(row['close'], True) and row['symbol'] in ('800005', '830000', '883421')
            if not ok:
                raise ValueError(f'备份包含无效{kind}数值')
    validate_minutes(a['minutes'])
    marks = a.get('marks', [])
    if not isinstance(marks, list):
        raise ValueError('备份同步状态列表无效')
    seen = set()
    states = {'ready', 'cached', 'pending', 'unavailable', 'error', 'running', 'idle', 'paused'}
    for row in marks:
        if not isinstance(row, dict):
            raise ValueError('备份同步状态无效')
        category, day = row.get('category'), row.get('day')
        if not isinstance(category, str) or not category.strip() or len(category) > 100 or not valid_day(day):
            raise ValueError('备份同步状态类别或日期无效')
        if row.get('status') not in states or not isinstance(row.get('message'), str) or len(row['message']) > 2000:
            raise ValueError('备份同步状态或说明无效')
        try:
            checked = parse_stamp(row['checkedAt'])
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            raise ValueError('备份同步检查时间无效') from exc
        if checked.tzinfo is None:
            raise ValueError('同步检查时间须含时区')
        key = category, day
        if key in seen:
            raise ValueError('备份同步状态主键重复')
        seen.add(key)


def validate_minutes(rows):
    groups = {}
    for r in rows:
        if r['kind'] == 'amount':
            groups.setdefault((r['day'], r['symbol']), {})[r['minute']] = r['value']
    for points in groups.values():
        values = [points[t] for t in sorted(points)]
        if any(b < a for a, b in zip(values, values[1:])):
            raise ValueError('累计成交额倒退，保留已有数据')
