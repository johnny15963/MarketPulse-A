from market_energy_panel import TENCENT_METHOD

from .core import MINUTES, ZONE, completed, now, parse_stamp, phase


INDEX_OVERLAYS = {'ths_all_a': '全A指数 883421', 'average_price': '平均股价'}
DEFAULT_INDEX_OVERLAYS = tuple(INDEX_OVERLAYS)


def change_pct(current, previous):
    return (current / previous - 1) * 100 if current is not None and previous else None


def make_view(local, selected=None, moment=None, *, index_overlays=DEFAULT_INDEX_OVERLAYS):
    """Adapt saved minute records to the daily report's market energy data model."""
    moment = (moment or now()).astimezone(ZONE)
    today = moment.date().isoformat()
    day, previous_day = local['day'], local['previous']
    records = local['minutes']
    values = {(r['day'], r['minute'], r['symbol'], r['kind']): r['value'] for r in records}

    def amounts(date):
        result = {}
        for minute in MINUTES:
            sh = values.get((date, minute, 'sh000001', 'amount'))
            sz = values.get((date, minute, 'sz399001', 'amount'))
            value = sh + sz if sh is not None and sz is not None else values.get((date, minute, 'total', 'amount'))
            if value is not None:
                result[minute] = value
        return result

    current, previous = amounts(day), amounts(previous_day)
    as_of = max(current, default=None)
    prior_complete = len(previous) == len(MINUTES)
    current_total = current.get(as_of)
    previous_total = previous.get(as_of) if prior_complete else None
    issues = []
    if not current:
        issues.append('本机未保存该日成交额分时。' if selected else '该日分钟成交额暂缺。')
    elif not prior_complete:
        issues.append('前一交易日分时不完整，暂不计算同期差值。')
    if current and completed(day, moment) and len(current) < len(MINUTES):
        issues.append(f'该日已收盘，分时尚未完整，累计成交额截至 {as_of}。')

    current_phase = phase(moment)
    if not selected and current_phase == '盘中':
        if day != today:
            current_phase = '行情待更新'
        elif as_of and (moment - parse_stamp(f'{day}T{as_of}:00+08:00')).total_seconds() >= 180:
            issues.append(f'累计成交额有延迟，截至 {as_of}。')

    avg_latest = {symbol: max((minute for minute in MINUTES if (day, minute, symbol, 'percent') in values), default='')
                  for symbol in ('830000', '800005', '880003')}
    average = '830000' if avg_latest['830000'] else max(('800005', '880003'), key=avg_latest.get)
    sources = {'ths_all_a': ('883421', '同花顺全A 883421'), 'average_price': (average, f'平均股价 {average}')}
    active_overlays = tuple(key for key in INDEX_OVERLAYS if key in index_overlays)
    relevant_errors = {'minutes'}
    points = [{'time': minute} for minute in MINUTES]
    strength = {'points': []}
    for key, (symbol, name) in sources.items():
        active = key in active_overlays
        if active:
            relevant_errors.add('strength:800005' if symbol == '880003' else f'strength:{symbol}')
        last = None
        for point in points:
            minute = point['time']
            value = values.get((day, minute, symbol, 'percent'))
            point[key + '_pct'] = value
            if value is not None:
                last = minute
        if last:
            strength[key] = {'symbol': symbol, 'is_fallback': symbol in ('800005', '880003')}
            strength['points'] = points
            if active and as_of and last < as_of:
                issues.append(f'{name} 分时截至 {last}。')
        elif active and day:
            missing = '未保存该日分时' if selected else '暂无当日分时'
            issues.append(f'{name} {missing}。')

    energy = {
        'current_date': day, 'previous_date': previous_day, 'method': TENCENT_METHOD,
        'current_total': current_total,
        'change': current_total - previous_total if previous_total is not None else None,
        'change_pct': change_pct(current_total, previous_total),
        'can_compare': prior_complete, 'strength': strength, 'index_overlays': active_overlays,
        'points': [{'time': minute, 'current': current.get(minute), 'previous': previous.get(minute)} for minute in MINUTES],
    }
    # Original report imports may retain only the combined series and its own method note.
    total_source = next((r['source'] for r in records if r['day'] == day and r['symbol'] == 'total'), None)
    if total_source and not any(r['day'] == day and r['symbol'] in ('sh000001', 'sz399001') for r in records):
        energy['method'] = total_source

    error_day = day if selected else today
    issues.extend(r['message'] for r in local['marks'] if r['day'] == error_day and r['status'] == 'error' and r['category'] in relevant_errors)
    return {
        'dates': local['sessions'], 'selected_date': selected,
        'trade_date': day, 'as_of': as_of, 'phase': current_phase, 'energy': energy,
        'updated_at': max((r['fetchedAt'] for r in records), key=parse_stamp, default=None),
        'issues': list(dict.fromkeys(issues)), 'has_data': bool(current or strength['points']),
        'status': '', 'busy': False,
    }
