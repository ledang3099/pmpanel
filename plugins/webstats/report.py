"""Queries shared by the original WebStats overview, retention and log pages."""
from contextlib import closing, contextmanager
from datetime import datetime, timedelta
import fcntl
import os
from pathlib import Path
import re
import sqlite3
import time

SITE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,252}")
STAT_TABLES = ("request_stat", "client_stat", "spider_stat", "referer_stat")


def date_bounds(selection, today=None):
    today = today or datetime.now().date()
    presets = {"today": (0, 1), "yesterday": (1, 0), "l7": (6, 1), "l30": (29, 1)}
    if selection in presets:
        back, forward = presets[selection]
        start = datetime.combine(today - timedelta(days=back), datetime.min.time())
        end = datetime.combine(today + timedelta(days=forward), datetime.min.time())
        return int(start.timestamp()), int(end.timestamp())
    match = re.fullmatch(r"(\d{1,11})-(\d{1,11})", selection)
    if not match:
        raise ValueError("无效的日志日期范围")
    start, end = map(int, match.groups())
    if not start <= end:
        raise ValueError("开始时间须早于结束时间")
    return start, end + 1


def directory(runtime, site):
    if not SITE.fullmatch(site) or '..' in site:
        raise ValueError("站点名称无效")
    parent = Path(runtime) / "logs"
    path = parent / site
    if path.resolve().parent != parent.resolve():
        raise ValueError("站点日志目录无效")
    return path


def files(path):
    return [p for p in (path / "logs.db", path / "history_logs.db") if p.is_file() and not p.is_symlink()]


# Columns of web_logs in conf/init.sql. history_logs.db files written by older releases can lack some
# of them or order them differently, so never UNION them with "SELECT *".
LOG_COLUMNS = ("time", "scheme", "ip", "domain", "server_name", "method", "is_spider", "protocol",
               "status_code", "request_headers", "ip_list", "client_port", "body_length", "user_agent",
               "referer", "request_time", "uri")
LOG_DEFAULTS = {"referer": "''", "request_headers": "''", "ip_list": "''", "client_port": "-1", "is_spider": "0"}
SCHEMA = re.compile(r"[a-z][a-z0-9_]{0,31}")


def log_columns(execute, schema):
    """Columns of <schema>.web_logs; execute(sql, params) returns a cursor, or an error string."""
    if not SCHEMA.fullmatch(schema):
        raise ValueError("invalid schema")
    try:
        result = execute(f"PRAGMA {schema}.table_info(web_logs)", ())
        rows = [] if isinstance(result, str) else result.fetchall()
    except sqlite3.Error:
        rows = []
    names = set()
    for row in rows:
        name = row[1].decode() if isinstance(row[1], bytes) else row[1]
        names.add(name)
    return names


def log_select(schema, available):
    """SELECT of every LOG_COLUMNS column, defaulting the ones this database lacks; None if unusable."""
    if not SCHEMA.fullmatch(schema) or "time" not in available:
        return None
    columns = [c if c in available else f"{LOG_DEFAULTS.get(c, 'NULL')} AS {c}" for c in LOG_COLUMNS]
    return f"SELECT {','.join(columns)} FROM {schema}.web_logs"


def log_source(execute, path, history=True):
    """FROM source for the access log pages on an open logs.db connection.

    Returns None to keep the plain web_logs table: logs.db has every column and there is no usable
    history database. A history database that cannot be attached or has no web_logs table is skipped
    instead of failing the whole page.
    """
    current = log_columns(execute, "main")
    main = log_select("main", current)
    if main is None:
        return None
    parts = [main]
    file = path / "history_logs.db"
    if history and file.is_file() and not file.is_symlink():
        attached = execute("ATTACH DATABASE ? AS history_logs", (str(file),))
        if not isinstance(attached, str):
            old = log_select("history_logs", log_columns(execute, "history_logs"))
            if old is not None:
                parts.append(old)
    if len(parts) == 1 and set(LOG_COLUMNS) <= current:
        return None
    return "(" + " UNION ALL ".join(parts) + ")"


@contextmanager
def maintenance(path):
    parent = path.parent
    parent.mkdir(exist_ok=True, parents=True)
    lock = os.open(parent / "migrate_hot_logs.lock", os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(lock, "w") as file:
        fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def purge(path, start, end):
    """Delete only access details; originally persisted rollups remain intact."""
    deleted = 0
    with maintenance(path):
        for file in files(path):
            with closing(sqlite3.connect(file, timeout=15)) as db, db:
                db.execute("PRAGMA synchronous=NORMAL")
                deleted += db.execute("DELETE FROM web_logs WHERE time>=? AND time<?", (start, end)).rowcount
    return deleted


def retain(path, cutoff, aggregate_cutoff):
    for file in files(path):
        with closing(sqlite3.connect(file, timeout=15)) as db:
            db.execute("PRAGMA synchronous=NORMAL")
            tables = ["web_logs"]
            if file.name == "logs.db":
                tables += [table for table in STAT_TABLES if db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
                ).fetchone()]
            for table in tables:
                before = cutoff if table == "web_logs" else aggregate_cutoff
                while True:
                    with db:
                        count = db.execute(
                            f"DELETE FROM {table} WHERE rowid IN "
                            f"(SELECT rowid FROM {table} WHERE time<? ORDER BY time LIMIT 5000)", (before,)
                        ).rowcount
                    if count < 5000:
                        break


def details(path, start, end):
    empty = {"logged": 0, "unique_ip": 0, "estimated_uv": 0, "http4xx": 0, "http5xx": 0,
             "avg_ms": None, "recent_qps": 0, "top_paths": [], "top_sources": []}
    sources = files(path)
    if not sources:
        return empty
    with closing(sqlite3.connect("file::memory:", timeout=10, uri=True)) as db:
        db.row_factory = sqlite3.Row
        selections = []
        args = []
        for i, file in enumerate(sources):
            db.execute(f"ATTACH DATABASE ? AS db{i}", (file.as_uri() + "?mode=ro",))
            select = log_select(f"db{i}", log_columns(db.execute, f"db{i}"))
            if select is None:
                continue
            selections.append(f"{select} WHERE time>=? AND time<?")
            args.extend((start, end))
        if not selections:
            return empty
        source = "(" + " UNION ALL ".join(selections) + ")"
        row = db.execute(f"""SELECT COUNT(*) AS logged,
            COUNT(DISTINCT NULLIF(NULLIF(ip,''),'unknown')) AS unique_ip,
            COUNT(DISTINCT CASE WHEN is_spider=0 AND ip NOT IN ('','unknown') AND user_agent <> ''
                THEN ip || CHAR(0) || lower(user_agent) END) AS estimated_uv,
            SUM(status_code BETWEEN 400 AND 499) AS http4xx, SUM(status_code BETWEEN 500 AND 599) AS http5xx,
            ROUND(AVG(request_time),2) AS avg_ms,
            ROUND(SUM(time>=?)/60.0,3) AS recent_qps
            FROM {source}""", [int(time.time()) - 59, *args]).fetchone()
        result = dict(row)
        for key, column in (("top_paths", "uri"), ("top_sources", "referer")):
            result[key] = [dict(row) for row in db.execute(
                f"SELECT {column} AS value, COUNT(*) AS requests, SUM(body_length) AS bytes FROM {source} "
                f"WHERE {column} IS NOT NULL AND {column} NOT IN ('','-') "
                f"GROUP BY {column} ORDER BY requests DESC,value LIMIT 15", args)]
        return result
