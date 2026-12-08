"""Export chart-only history from the original report SQLite into Android backup v1.

Reads an online backup of the source; never migrates or writes to the report database.
Usage: python scripts/export_android_history.py --source data/market_report.db --output data/android-history.json
"""
import argparse
from datetime import datetime, timezone, timedelta
import json
import math
from pathlib import Path
import sqlite3
import tempfile


def export_history(source):
    buckets = {key: {} for key in ('minutes', 'turnovers', 'financing', 'closes')}
    sessions, skipped = set(), 0

    def save(key, identity, value):
        old = buckets[key].get(identity)
        if old is None or datetime.fromisoformat(value['fetchedAt']) >= datetime.fromisoformat(old['fetchedAt']):
            buckets[key][identity] = value
            sessions.add(value['day'])

    def finite(value):
        return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)

    with tempfile.TemporaryDirectory(prefix='android-report-export-') as directory:
        snapshot = sqlite3.connect(str(Path(directory) / 'snapshot.db'))
        original = sqlite3.connect(Path(source).resolve().as_uri() + '?mode=ro', uri=True, timeout=5)
        try:
            original.backup(snapshot, pages=256, sleep=0.01)
        finally:
            original.close()
        try:
            for (raw,) in snapshot.execute('SELECT report_json FROM report_snapshots ORDER BY trade_date'):
                report = json.loads(raw)
                stamp = report.get('updated_at') or report['generated_at']
                parsed = datetime.fromisoformat(stamp)
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=timezone(timedelta(hours=8)))
                stamp = parsed.isoformat()
                day = report['trade_date']
                sessions.add(day)
                energy = report.get('energy') or {}
                if energy and not energy.get('is_estimate'):
                    for point in energy.get('points', []):
                        for field, date in (('current', energy.get('current_date')), ('previous', energy.get('previous_date'))):
                            value = point.get(field)
                            if date and finite(value) and value >= 0:
                                identity = (date, point['time'], 'total', 'amount')
                                save('minutes', identity, dict(day=date, minute=point['time'], symbol='total', kind='amount', value=value,
                                     source='原日报保存的沪深真实累计成交额（合计，元）', fetchedAt=stamp))
                    strength = energy.get('strength') or {}
                    for key, field in (('average_price', 'average_price_pct'), ('ths_all_a', 'ths_all_a_pct')):
                        meta = strength.get(key) or {}
                        symbol = meta.get('symbol')
                        if symbol not in ('800005', '830000', '883421'):
                            continue
                        strength_day = strength.get('date', energy.get('current_date', day))
                        for point in strength.get('points', []):
                            if finite(point.get(field)):
                                identity = (strength_day, point['time'], symbol, 'percent')
                                save('minutes', identity, dict(day=strength_day, minute=point['time'], symbol=symbol, kind='percent', value=point[field],
                                     source=meta.get('source') or '原日报指数分时', fetchedAt=stamp))
                for row in (report.get('market_turnover') or {}).get('history', []):
                    # Never invent Shanghai/Shenzhen splits when an old snapshot only contains a total.
                    if not all(finite(row.get(k)) and row[k] > 0 for k in ('sh_amount_yuan', 'sz_amount_yuan')):
                        skipped += 1
                        continue
                    save('turnovers', row['date'], dict(day=row['date'], shYuan=row['sh_amount_yuan'], szYuan=row['sz_amount_yuan'],
                         source=row.get('source') or '原日报交易所日统计', fetchedAt=stamp))
                leverage = report.get('leverage') or {}
                for row in leverage.get('history', []):
                    value = row.get('financing_balance_yi')
                    if finite(value) and value > 0:
                        save('financing', row['date'], dict(day=row['date'], balanceYi=value, source=leverage.get('source') or '原日报融资余额', fetchedAt=stamp))
                for index in (leverage.get('daily_indices') or {}).values():
                    if not isinstance(index, dict) or index.get('symbol') not in ('800005', '830000', '883421'):
                        continue
                    for row in index.get('history', []):
                        if row['date'] <= day and finite(row.get('close')) and row['close'] > 0:
                            save('closes', (row['date'], index['symbol']), dict(day=row['date'], symbol=index['symbol'], close=row['close'],
                                 source=index.get('source') or '原日报指数收盘', fetchedAt=stamp))
        finally:
            snapshot.close()
    archive = dict(version=1, exportedAt=datetime.now(timezone(timedelta(hours=8))).isoformat(), sessions=sorted(sessions),
                   **{key: [rows[k] for k in sorted(rows)] for key, rows in buckets.items()}, marks=[])
    return archive, skipped


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, default=Path('data/market_report.db'))
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.output.resolve() == args.source.resolve():
        parser.error('输出文件不能覆盖源数据库')
    if args.output.exists():
        parser.error('输出文件已经存在，请选择新的文件名')
    archive, skipped = export_history(args.source)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open('x', encoding='utf-8') as handle:
        json.dump(archive, handle, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
    print(json.dumps({'output': str(args.output), 'sessions': len(archive['sessions']),
          **{key: len(archive[key]) for key in ('minutes', 'turnovers', 'financing', 'closes')},
          'skipped_turnover_rows_without_splits': skipped}, ensure_ascii=False))


if __name__ == '__main__':
    main()
