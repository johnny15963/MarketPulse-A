from contextlib import contextmanager
from datetime import datetime
import json
from pathlib import Path
import re
import sqlite3
import tempfile

from .core import MINUTES, archive_validate, completed, finite, now, stamp, valid_day, validate_minutes, parse_stamp

TABLES = {
    'minutes': ('day', 'minute', 'symbol', 'kind', 'value', 'source', 'fetchedAt'),
    'turnovers': ('day', 'shYuan', 'szYuan', 'source', 'fetchedAt'),
    'financing': ('day', 'balanceYi', 'source', 'fetchedAt'),
    'closes': ('day', 'symbol', 'close', 'source', 'fetchedAt'),
}
KEYS = {'minutes': ('day', 'minute', 'symbol', 'kind'), 'turnovers': ('day',), 'financing': ('day',), 'closes': ('day', 'symbol')}
MINUTE_HISTORY_DAYS = 5
UNGROUPED = '未分组'


def normalize_stock_code(code):
    """Accept six digits with an optional exchange prefix or suffix."""
    value = code.strip().upper() if isinstance(code, str) else ''
    match = re.fullmatch(r'(SH|SZ|BJ)?([0-9]{6})(\.(?:SH|SZ|BJ))?', value)
    if not match or (match[1] and match[3]):
        raise ValueError('请输入 6 位股票代码，例如 000001 或 600519.SH')
    return match[2]


def _watch_name(value, *, sector):
    label = '板块名称' if sector else '股票名称'
    if not isinstance(value, str):
        raise ValueError(f'{label}格式不正确')
    name = value.strip()
    if sector and not name:
        raise ValueError('请输入板块名称')
    if sector and name == UNGROUPED:
        raise ValueError('“未分组”为系统保留名称，请换个板块名称')
    if len(name) > 20 or re.search(r'[\x00-\x1f\x7f]', name):
        raise ValueError(f'{label}最多 20 个字，不能包含控制字符')
    return name


def _check_sector_id(sector_id, *, allow_ungrouped=False):
    if allow_ungrouped and sector_id is None:
        return
    if type(sector_id) is not int or not 0 < sector_id < 2**63:
        raise ValueError('请选择有效的自定义板块')


class Store:
    def __init__(self, path):
        self.path = Path(path)

    @contextmanager
    def connect(self, readonly=False):
        db = sqlite3.connect(self.path.resolve().as_uri() + '?mode=ro', uri=True, timeout=5) if readonly else sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA busy_timeout=5000')
        db.execute('PRAGMA foreign_keys=ON')
        try:
            yield db
            if not readonly:
                db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def initialize(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            version = db.execute('PRAGMA user_version').fetchone()[0]
            if version not in (0, 1):
                raise ValueError('数据库版本较新，请使用更新的软件版本')
            db.execute('PRAGMA journal_mode=WAL')
            db.executescript('''
                CREATE TABLE IF NOT EXISTS sessions(day TEXT PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS minutes(day TEXT NOT NULL, minute TEXT NOT NULL, symbol TEXT NOT NULL, kind TEXT NOT NULL,
                    value REAL NOT NULL, source TEXT NOT NULL, fetchedAt TEXT NOT NULL, PRIMARY KEY(day,minute,symbol,kind));
                CREATE TABLE IF NOT EXISTS turnovers(day TEXT PRIMARY KEY, shYuan REAL NOT NULL, szYuan REAL NOT NULL, source TEXT NOT NULL, fetchedAt TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS financing(day TEXT PRIMARY KEY, balanceYi REAL NOT NULL, source TEXT NOT NULL, fetchedAt TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS closes(day TEXT NOT NULL, symbol TEXT NOT NULL, close REAL NOT NULL, source TEXT NOT NULL, fetchedAt TEXT NOT NULL, PRIMARY KEY(day,symbol));
                CREATE TABLE IF NOT EXISTS marks(category TEXT NOT NULL, day TEXT NOT NULL, status TEXT NOT NULL, message TEXT NOT NULL, checkedAt TEXT NOT NULL, PRIMARY KEY(category,day));
                CREATE TABLE IF NOT EXISTS watch_sectors(
                    id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL COLLATE NOCASE UNIQUE);
                CREATE TABLE IF NOT EXISTS watch_stocks(
                    id INTEGER PRIMARY KEY, code TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
                    sector_id INTEGER REFERENCES watch_sectors(id) ON DELETE SET NULL);
                CREATE TABLE IF NOT EXISTS watch_stock_order(
                    code TEXT PRIMARY KEY REFERENCES watch_stocks(code) ON DELETE CASCADE,
                    position INTEGER NOT NULL);
                CREATE TRIGGER IF NOT EXISTS watch_stock_reset_order
                    AFTER UPDATE OF sector_id ON watch_stocks WHEN OLD.sector_id IS NOT NEW.sector_id
                    BEGIN
                        DELETE FROM watch_stock_order WHERE code=NEW.code;
                    END;
                CREATE TABLE IF NOT EXISTS stock_intraday(
                    code TEXT PRIMARY KEY REFERENCES watch_stocks(code) ON DELETE CASCADE,
                    name TEXT NOT NULL, day TEXT NOT NULL, previous REAL NOT NULL CHECK(previous > 0),
                    points TEXT NOT NULL, source TEXT NOT NULL, fetchedAt TEXT NOT NULL);
                PRAGMA user_version=1;
            ''')
            self._prune_minutes(db, now().date().isoformat())

    def watchlist(self, *, include_color_index=False):
        """Read custom display order without changing the original color order."""
        with self.connect(True) as db:
            db.execute('BEGIN')
            groups = {row['id']: {**row, 'stocks': []}
                      for row in db.execute('SELECT id, name FROM watch_sectors ORDER BY id')}
            groups[None] = {'id': None, 'name': UNGROUPED, 'stocks': []}
            rows = db.execute('''SELECT s.code, s.name, s.sector_id,
                    ROW_NUMBER() OVER (PARTITION BY s.sector_id ORDER BY s.id) - 1 AS color_index
                FROM watch_stocks s LEFT JOIN watch_stock_order o USING(code)
                ORDER BY s.sector_id, o.position NULLS LAST, s.id''')
            for row in rows:
                stock = {'code': row['code'], 'name': row['name']}
                if include_color_index:
                    stock['color_index'] = row['color_index']
                groups[row['sector_id']]['stocks'].append(stock)
            return list(groups.values())

    @staticmethod
    def _ordered_codes(db, sector_id):
        return [row[0] for row in db.execute('''SELECT s.code FROM watch_stocks s
            LEFT JOIN watch_stock_order o USING(code) WHERE s.sector_id IS ?
            ORDER BY o.position NULLS LAST, s.id''', (sector_id,))]

    def reorder_stock(self, code, offset):
        """Swap adjacent stocks only inside their own group, including ungrouped."""
        code = normalize_stock_code(code)
        if type(offset) is not int or offset not in (-1, 1):
            raise ValueError('只支持上移或下移一位')
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            stock = db.execute('SELECT sector_id FROM watch_stocks WHERE code=?', (code,)).fetchone()
            if stock is None:
                raise ValueError(f'{code} 不在自选股中')
            codes = self._ordered_codes(db, stock['sector_id'])
            index = codes.index(code)
            target = index + offset
            if not 0 <= target < len(codes):
                return False
            codes[index], codes[target] = codes[target], codes[index]
            db.executemany('''INSERT INTO watch_stock_order(position, code) VALUES(?, ?)
                ON CONFLICT(code) DO UPDATE SET position=excluded.position
                WHERE position<>excluded.position''', enumerate(codes))
            return True

    @staticmethod
    def _append_if_ordered(db, sector_id, codes):
        # Untouched groups keep legacy order. A same-group rename keeps its slot.
        last = db.execute('''SELECT MAX(position) FROM watch_stock_order JOIN watch_stocks USING(code)
            WHERE sector_id IS ?''', (sector_id,)).fetchone()[0]
        if last is not None:
            db.executemany('INSERT OR IGNORE INTO watch_stock_order(position, code) VALUES(?, ?)',
                           enumerate(codes, start=last + 1))

    def add_sector(self, name):
        name = _watch_name(name, sector=True)
        with self.connect() as db:
            try:
                return db.execute('INSERT INTO watch_sectors(name) VALUES(?)', (name,)).lastrowid
            except sqlite3.IntegrityError as exc:
                raise ValueError('板块名称已存在，请换个名称') from exc

    def rename_sector(self, sector_id, name):
        _check_sector_id(sector_id)
        name = _watch_name(name, sector=True)
        with self.connect() as db:
            try:
                changed = db.execute('UPDATE watch_sectors SET name=? WHERE id=?', (name, sector_id))
            except sqlite3.IntegrityError as exc:
                raise ValueError('板块名称已存在，请换个名称') from exc
            if not changed.rowcount:
                raise ValueError('板块不存在')

    def delete_sector(self, sector_id):
        _check_sector_id(sector_id)
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            moved = self._ordered_codes(db, sector_id)
            if not db.execute('DELETE FROM watch_sectors WHERE id=?', (sector_id,)).rowcount:
                raise ValueError('板块不存在')
            self._append_if_ordered(db, None, moved)

    def add_stock(self, code, sector_id=None, name=''):
        code = normalize_stock_code(code)
        _check_sector_id(sector_id, allow_ungrouped=True)
        name = _watch_name(name, sector=False)
        with self.connect() as db:
            try:
                added = db.execute('''INSERT INTO watch_stocks(code, name, sector_id)
                    VALUES(?, ?, ?) ON CONFLICT(code) DO NOTHING''', (code, name, sector_id))
            except sqlite3.IntegrityError as exc:
                raise ValueError('板块不存在，请重新选择') from exc
            if not added.rowcount:
                raise ValueError(f'{code} 已在自选股中，可直接修改所属板块')
            self._append_if_ordered(db, sector_id, [code])

    def move_stock(self, code, sector_id):
        self._edit_stock(code, sector_id, None)

    def update_stock(self, code, sector_id, name):
        self._edit_stock(code, sector_id, _watch_name(name, sector=False))

    def _edit_stock(self, code, sector_id, name):
        code = normalize_stock_code(code)
        _check_sector_id(sector_id, allow_ungrouped=True)
        with self.connect() as db:
            try:
                changed = db.execute('''UPDATE watch_stocks SET sector_id=?, name=COALESCE(?, name)
                    WHERE code=?''', (sector_id, name, code))
            except sqlite3.IntegrityError as exc:
                raise ValueError('板块不存在，请重新选择') from exc
            if not changed.rowcount:
                raise ValueError(f'{code} 不在自选股中')
            self._append_if_ordered(db, sector_id, [code])

    def remove_stock(self, code):
        code = normalize_stock_code(code)
        with self.connect() as db:
            if not db.execute('DELETE FROM watch_stocks WHERE code=?', (code,)).rowcount:
                raise ValueError(f'{code} 不在自选股中')

    def save_stock_intraday(self, series):
        """Store one trading day per watched stock, independent of the market calendar."""
        if not isinstance(series, dict):
            raise ValueError('个股分时格式错误')
        code = normalize_stock_code(series.get('code'))
        name = _watch_name(series.get('name', ''), sector=False)
        day, previous = series.get('day'), series.get('previous')
        points, source = series.get('points'), series.get('source')
        moment = now()
        today = moment.date().isoformat()
        if not valid_day(day) or day > today or datetime.fromisoformat(day).weekday() >= 5:
            raise ValueError('个股分时交易日无效')
        if not finite(previous, True) or not isinstance(source, str) or not source.strip():
            raise ValueError('个股昨收价或数据来源无效')
        limit = moment.strftime('%H:%M') if day == today else MINUTES[-1]
        if not isinstance(points, dict) or not points or any(
                t not in MINUTES or t > limit or not finite(price, True) for t, price in points.items()):
            raise ValueError('个股分时时刻或价格无效')

        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            old = db.execute('''SELECT cache.day, cache.previous, cache.points FROM watch_stocks AS stock
                LEFT JOIN stock_intraday AS cache USING(code) WHERE stock.code=?''', (code,)).fetchone()
            # A late response must not resurrect a removed stock or replace a newer session.
            if old is None or (old['day'] and day < old['day']):
                return False
            if day == old['day']:
                cached = json.loads(old['points'])
                if previous == old['previous']:
                    points = {**cached, **points}
                elif not cached.keys() <= points.keys():
                    # A corrected reference price requires a complete replacement series.
                    return False
            encoded = json.dumps(points, sort_keys=True, allow_nan=False, separators=(',', ':'))
            db.execute('''INSERT OR REPLACE INTO stock_intraday
                (code, name, day, previous, points, source, fetchedAt) VALUES(?,?,?,?,?,?,?)''',
                       (code, name, day, previous, encoded, source.strip(), moment.isoformat(timespec='seconds')))
            return True

    def sector_intraday(self, sector_id):
        """Resolve current membership at read time so moving a stock retains its cache."""
        _check_sector_id(sector_id)
        with self.connect(True) as db:
            rows = db.execute('''SELECT cache.* FROM watch_stocks AS stock
                JOIN stock_intraday AS cache USING(code) WHERE stock.sector_id=? ORDER BY stock.id''',
                              (sector_id,))
            return {r['code']: {**r, 'points': json.loads(r['points'])} for r in rows}

    def sessions(self, days):
        with self.connect() as db:
            self._insert_sessions(db, sorted(set(days)))
            self._prune_minutes(db, now().date().isoformat())

    @staticmethod
    def _insert_sessions(db, days):
        db.executemany('INSERT OR IGNORE INTO sessions VALUES(?)', ((d,) for d in days))

    @staticmethod
    def _minute_cutoff(db, today):
        row = db.execute('SELECT day FROM sessions WHERE day<=? ORDER BY day DESC LIMIT 1 OFFSET ?',
                         (today, MINUTE_HISTORY_DAYS - 1)).fetchone()
        return row[0] if row else ''

    @classmethod
    def _prune_minutes(cls, db, today):
        cutoff = cls._minute_cutoff(db, today)
        if cutoff:
            db.execute('DELETE FROM minutes WHERE day<?', (cutoff,))
        return cutoff

    @staticmethod
    def _save(db, table, rows, prefer_newer=False):
        columns, keys = TABLES[table], KEYS[table]
        if table == 'minutes' and rows:
            days = sorted({r['day'] for r in rows})
            old = [dict(r) for r in db.execute(f'SELECT * FROM minutes WHERE day IN ({",".join("?" for _ in days)})', days)]
            merged = {tuple(r[k] for k in keys): r for r in old}
            for r in rows:
                key = tuple(r[k] for k in keys)
                if not prefer_newer or key not in merged or parse_stamp(r['fetchedAt']) >= parse_stamp(merged[key]['fetchedAt']):
                    merged[key] = r
            validate_minutes(merged.values())
        update = ','.join(f'{c}=excluded.{c}' for c in columns if c not in keys)
        newer = f' WHERE julianday(excluded.fetchedAt)>=julianday({table}.fetchedAt)' if prefer_newer else ''
        query = f'INSERT INTO {table} ({",".join(columns)}) VALUES({",".join("?" for _ in columns)}) ON CONFLICT({",".join(keys)}) DO UPDATE SET {update}{newer}'
        db.executemany(query, (tuple(r[c] for c in columns) for r in rows))

    def save(self, table, rows):
        if table not in TABLES:
            raise ValueError('无效数据类别')
        rows = list(rows)
        # Validate every network response before an atomic commit, including units and identities.
        sample = {'version': 1, 'exportedAt': stamp(), 'sessions': sorted({r['day'] for r in rows}), **{t: [] for t in TABLES}}
        sample[table] = rows
        archive_validate(sample)
        if not rows:
            return
        with self.connect() as db:
            self._insert_sessions(db, sample['sessions'])
            today = now().date().isoformat()
            cutoff = self._prune_minutes(db, today)
            if table == 'minutes':
                rows = [r for r in rows if cutoff <= r['day'] <= today]
            self._save(db, table, rows)

    def mark(self, category, day, status, message):
        with self.connect() as db:
            db.execute('INSERT OR REPLACE INTO marks VALUES(?,?,?,?,?)', (category, day, status, str(message)[:500], stamp()))

    def view(self, selected=None, moment=None, *, minutes_only=False):
        moment = moment or now()
        today = moment.date().isoformat()
        with self.connect(True) as db:
            db.execute('BEGIN')
            if minutes_only:
                cutoff = self._minute_cutoff(db, today)
                days = [r[0] for r in db.execute('SELECT DISTINCT day FROM minutes WHERE day BETWEEN ? AND ? ORDER BY day',
                                                (cutoff, today))]
                day = selected if selected in days else (days[-1] if days else None)
                previous = db.execute('SELECT MAX(day) FROM sessions WHERE day<?', (day,)).fetchone()[0]
                minutes = [dict(r) for r in db.execute('SELECT * FROM minutes WHERE day IN (?,?) AND day>=? ORDER BY day,minute',
                                                       (day, previous, cutoff))]
                marks = [dict(r) for r in db.execute('''SELECT * FROM marks WHERE day IN (?,?)
                    AND category IN ('minutes','strength:800005','strength:883421','job:live')''', (day, today))]
                return {'sessions': days, 'day': day, 'previous': previous, 'minutes': minutes, 'marks': marks}
            days = [r[0] for r in db.execute('SELECT day FROM sessions WHERE day<=? ORDER BY day', (today,))]
            day = selected or (days[-1] if days else None)
            previous = max((d for d in days if day and d < day), default=None)
            window = [d for d in days if day and d <= day and completed(d, moment)][-20:]
            minute_rows = [dict(r) for r in db.execute('SELECT * FROM minutes WHERE day IN (?,?) ORDER BY day,minute', (day, previous))]
            result = {'sessions': days, 'day': day, 'previous': previous, 'window': window, 'minutes': minute_rows}
            for table in ('turnovers', 'financing', 'closes'):
                result[table] = [dict(r) for r in db.execute(f'SELECT * FROM {table} WHERE day BETWEEN ? AND ? ORDER BY day', (window[0] if window else '', day or ''))]
            result['marks'] = [dict(r) for r in db.execute('SELECT * FROM marks WHERE day>=? OR category LIKE ?', (window[0] if window else '', 'job:%'))]
            return result

    def all_records(self, year=None):
        with self.connect(True) as db:
            db.execute('BEGIN')
            suffix = ' WHERE day LIKE ?' if year else ''
            params = (f'{year}-%',) if year else ()
            data = {t: [dict(r) for r in db.execute(f'SELECT * FROM {t}{suffix} ORDER BY day', params)] for t in TABLES}
            data['sessions'] = [r[0] for r in db.execute(f'SELECT day FROM sessions{suffix} ORDER BY day', params)]
            data['marks'] = [dict(r) for r in db.execute(f'SELECT * FROM marks{suffix} ORDER BY day,category', params)
                             if not r['category'].startswith('job:')]
            return {'version': 1, 'exportedAt': stamp(), **data}

    def backup_json(self, destination, year=None):
        destination = Path(destination)
        self._check_destination(destination)
        data = self.all_records(year)
        archive_validate(data)
        # Write beside destination and replace only after a complete, validated JSON has been produced.
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=destination.parent, prefix='.market-backup-', suffix='.tmp', delete=False) as handle:
                temporary = Path(handle.name)
                json.dump(data, handle, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
            if temporary.stat().st_size > 64 * 1024 * 1024:
                raise ValueError('备份超过64MB，请改为按年份备份')
            temporary.replace(destination)
        finally:
            if temporary and temporary.exists():
                temporary.unlink()

    def _check_destination(self, path):
        if path.resolve() in {self.path.resolve(), Path(str(self.path)+'-wal').resolve(), Path(str(self.path)+'-shm').resolve()}:
            raise ValueError('不能覆盖正在使用的数据库文件')
        path.parent.mkdir(parents=True, exist_ok=True)

    def restore_json(self, source):
        source = Path(source)
        if source.stat().st_size > 64 * 1024 * 1024:
            raise ValueError('备份超过64MB，请使用按年备份文件')
        with source.open(encoding='utf-8-sig') as handle:
            data = json.load(handle)
        archive_validate(data)
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            self._insert_sessions(db, data['sessions'])
            today = now().date().isoformat()
            cutoff = self._prune_minutes(db, today)
            data['minutes'] = [r for r in data['minutes'] if cutoff <= r['day'] <= today]
            for table in TABLES:
                self._save(db, table, data[table], prefer_newer=True)
            for row in data.get('marks', []):
                # Running jobs belong to the originating process, not an archive.
                if row['category'].startswith('job:'):
                    continue
                old = db.execute('SELECT checkedAt FROM marks WHERE category=? AND day=?',
                                 (row['category'], row['day'])).fetchone()
                if old and parse_stamp(old['checkedAt']) > parse_stamp(row['checkedAt']):
                    continue
                db.execute('INSERT OR REPLACE INTO marks VALUES(?,?,?,?,?)',
                           tuple(row[c] for c in ('category', 'day', 'status', 'message', 'checkedAt')))
        return sum(len(data[t]) for t in TABLES)

