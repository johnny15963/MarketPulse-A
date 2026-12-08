from contextlib import contextmanager
from datetime import datetime
import json
from pathlib import Path
import sqlite3
import tempfile

from .core import archive_validate, completed, now, stamp, validate_minutes, parse_stamp

TABLES = {
    'minutes': ('day', 'minute', 'symbol', 'kind', 'value', 'source', 'fetchedAt'),
    'turnovers': ('day', 'shYuan', 'szYuan', 'source', 'fetchedAt'),
    'financing': ('day', 'balanceYi', 'source', 'fetchedAt'),
    'closes': ('day', 'symbol', 'close', 'source', 'fetchedAt'),
}
KEYS = {'minutes': ('day', 'minute', 'symbol', 'kind'), 'turnovers': ('day',), 'financing': ('day',), 'closes': ('day', 'symbol')}
MINUTE_HISTORY_DAYS = 5


class Store:
    def __init__(self, path):
        self.path = Path(path)

    @contextmanager
    def connect(self, readonly=False):
        db = sqlite3.connect(self.path.resolve().as_uri() + '?mode=ro', uri=True, timeout=5) if readonly else sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA busy_timeout=5000')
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
                PRAGMA user_version=1;
            ''')
            self._prune_minutes(db, now().date().isoformat())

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

