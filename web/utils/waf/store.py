# coding:utf-8
"""Runtime directory, JSON files and the SQLite database of the website firewall."""
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import threading

_local = threading.RLock()


def root():
    """Runtime directory; overridable for tests with PM_WAF_ROOT."""
    return Path(os.environ.get('PM_WAF_ROOT') or '/www/server/pm_waf')


def path(*parts):
    return root().joinpath(*parts)


def ensure():
    base = root()
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    for sub in ('events', 'backup', 'quarantine', 'tmp'):
        (base / sub).mkdir(mode=0o700, exist_ok=True)
    os.chmod(base / 'quarantine', 0o700)
    return base


def atomic_write(target, data, mode=0o600):
    """Write bytes or text atomically; refuses to replace a symlink."""
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.is_symlink():
        raise OSError('拒绝写入符号链接: %s' % target)
    if isinstance(data, str):
        data = data.encode('utf-8')
    fd, tmp = tempfile.mkstemp(dir=str(target.parent), prefix='.' + target.name + '.')
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(data)
            f.flush()
            os.fchmod(f.fileno(), mode)
        os.replace(tmp, str(target))
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def read_json(name, default=None):
    p = path(name)
    try:
        if p.is_symlink():
            return default
        with open(p, 'r', encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def write_json(name, data, mode=0o600):
    ensure()
    atomic_write(path(name), json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True), mode)


@contextmanager
def lock(name='.lock', blocking=True):
    """Process-wide and thread-wide lock for read-modify-write cycles."""
    ensure()
    with _local:
        fd = os.open(str(path(name)), os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'w') as f:
            fcntl.flock(f, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
            try:
                yield
            finally:
                fcntl.flock(f, fcntl.LOCK_UN)


SCHEMA = '''
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    time INTEGER NOT NULL, site TEXT, ip TEXT, method TEXT, uri TEXT,
    rule_id TEXT, rule_type TEXT, action TEXT, level TEXT, ua TEXT, referer TEXT,
    country TEXT, matched TEXT, fp INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_events_time ON events(time);
CREATE INDEX IF NOT EXISTS idx_events_ip ON events(ip);
CREATE INDEX IF NOT EXISTS idx_events_rule ON events(rule_id);
CREATE TABLE IF NOT EXISTS alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT, time INTEGER NOT NULL, channel TEXT,
    level TEXT, title TEXT, ok INTEGER, msg TEXT
);
CREATE TABLE IF NOT EXISTS learn (
    id INTEGER PRIMARY KEY AUTOINCREMENT, time INTEGER NOT NULL, action TEXT, detail TEXT
);
CREATE TABLE IF NOT EXISTS versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT, time INTEGER NOT NULL, note TEXT,
    stable INTEGER NOT NULL DEFAULT 0, data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS scan (
    id INTEGER PRIMARY KEY AUTOINCREMENT, time INTEGER NOT NULL, site TEXT, path TEXT,
    md5 TEXT, size INTEGER, score INTEGER, level TEXT, reasons TEXT,
    status TEXT NOT NULL DEFAULT 'found', qpath TEXT
);
CREATE INDEX IF NOT EXISTS idx_scan_path ON scan(path);
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT);
'''


def db():
    ensure()
    conn = sqlite3.connect(str(path('waf.db')), timeout=15)
    conn.row_factory = sqlite3.Row
    # switching to WAL and creating tables do not honour the busy timeout:
    # serialize them so connections opened at the same moment don't fail
    with lock('.db.lock'):
        conn.execute('PRAGMA journal_mode=WAL')
        conn.executescript(SCHEMA)
    os.chmod(str(path('waf.db')), 0o600)
    return conn


def kv_get(conn, key, default=None):
    row = conn.execute('SELECT v FROM kv WHERE k=?', (key,)).fetchone()
    if not row:
        return default
    try:
        return json.loads(row[0])
    except ValueError:
        return default


def kv_set(conn, key, value):
    conn.execute('INSERT OR REPLACE INTO kv(k, v) VALUES(?, ?)', (key, json.dumps(value, ensure_ascii=False)))
