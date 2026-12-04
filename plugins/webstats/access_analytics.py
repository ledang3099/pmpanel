"""Index native web-server access logs without trusting forwarded IP headers."""
from datetime import datetime, timedelta
import gzip
import hashlib
import ipaddress
import math
import os
from pathlib import Path
import re
import sqlite3
import stat
import time

LINE = re.compile(
    r'^(\S+) \S+ \S+ \[([^]]+)\] "([^"]*)" (\d{3}) (\d+|-)'
    r'(?: "([^"]*)" "([^"]*)"(?: "[^"]*" "([^"]*)")?)?$'
)
STATIC = re.compile(r'\.(?:js|css|jpe?g|png|webp|svg|gif|avif|ico|woff2?|ttf|map|mp4|pdf)$', re.I)
BOT = re.compile(r'bot\b|spider|crawler|slurp|lighthouse|headlesschrome', re.I)
SITE = re.compile(r'[A-Za-z0-9_][A-Za-z0-9_.-]{0,252}')
ROTATION = re.compile(r'^[.-][0-9][0-9._-]*(?:\.gz)?$')
BATCH = 20000

SCHEMA = """
CREATE TABLE IF NOT EXISTS records (
 id INTEGER PRIMARY KEY, site TEXT NOT NULL, time INTEGER NOT NULL, ip TEXT NOT NULL,
 visitor TEXT, pv INTEGER NOT NULL, method TEXT NOT NULL, path TEXT NOT NULL,
 status INTEGER NOT NULL, size INTEGER NOT NULL, duration REAL,
 referer TEXT NOT NULL, agent TEXT NOT NULL, bot INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS records_site_time ON records(site, time);
CREATE INDEX IF NOT EXISTS records_time ON records(time);
CREATE TABLE IF NOT EXISTS cursors (
 site TEXT, device INTEGER, inode INTEGER, offset INTEGER, prefix TEXT, anchor TEXT,
 parsed INTEGER NOT NULL DEFAULT 0, invalid INTEGER NOT NULL DEFAULT 0,
 PRIMARY KEY(site, device, inode)
);
CREATE TABLE IF NOT EXISTS deleted_ranges (site TEXT, start INTEGER, until INTEGER);
CREATE TABLE IF NOT EXISTS scanned_gzip (
 site TEXT, device INTEGER, inode INTEGER, size INTEGER, mtime INTEGER,
 PRIMARY KEY(site, device, inode)
);
"""


def parse(line):
    match = LINE.fullmatch(line.rstrip('\r\n'))
    if not match:
        return None
    ip, date, request, status, size, referer, agent, duration = match.groups()
    try:
        ip = ipaddress.ip_address(ip).compressed
        timestamp = int(datetime.strptime(date, "%d/%b/%Y:%H:%M:%S %z").timestamp())
        duration = float(duration) if duration not in (None, "", "-") else None
        method, path, _protocol = request.split(" ", 2) if request != "-" else ("-", "-", "-")
    except (ValueError, OverflowError):
        return None
    if duration is not None and (not math.isfinite(duration) or duration < 0):
        duration = None
    path = path.split("?", 1)[0][:2048]
    agent = (agent or "")[:1024]
    referer = (referer or "")[:2048]
    bot = int(bool(BOT.search(agent)))
    visitor = None if bot else hashlib.sha256((ip + "\0" + agent).encode()).hexdigest()
    pv = int(not bot and method == "GET" and 200 <= int(status) < 400 and not STATIC.search(path))
    return timestamp, ip, visitor, pv, method[:16], path, int(status), int(size) if size != "-" else 0, duration, referer, agent, bot


def open_log(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    raw = os.fdopen(fd, "rb")
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode):
        raw.close()
        raise OSError("not a regular log file")
    return raw, info


def tail_error(path, keyword):
    try:
        file, info = open_log(path)
    except FileNotFoundError:
        return {"lines": [], "bytes": 0}
    with file:
        start = max(0, info.st_size - 1024 * 1024)
        file.seek(start)
        if start:
            file.readline()
        content = file.read(info.st_size - file.tell()).decode("utf-8", "replace")
    return {"lines": [line for line in content.splitlines() if keyword.casefold() in line.casefold()][-300:],
            "bytes": info.st_size}


def clear_raw(path):
    try:
        fd = os.open(path, os.O_WRONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("目标不是普通日志文件")
        os.ftruncate(fd, 0)
    finally:
        os.close(fd)


def enable_static_logging(path, reload_service):
    import tempfile

    with open_log(path)[0] as config:
        original = config.read().decode("utf-8")
    # Match the panel's generated static-resource location only.
    pattern = r"(^[ \t]*location[ \t]+~[ \t]+[^\n]*woff2[^\n]*\n[ \t]*\{\n[ \t]*expires[ \t]+30d;\n)[ \t]*access_log[ \t]+/dev/null;[ \t]*\n"
    updated = re.sub(pattern, r"\1", original, flags=re.M)
    if updated == original:
        raise ValueError("此站点未发现旧版静态资源日志排除规则。自定义规则请在站点配置中检查。")
    info = path.lstat()

    def replace_config(content):
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as temp:
            temporary = Path(temp.name)
            try:
                temp.write(content)
                temp.flush()
                os.fchmod(temp.fileno(), stat.S_IMODE(info.st_mode))
                os.fchown(temp.fileno(), info.st_uid, info.st_gid)
                os.replace(temporary, path)
            finally:
                temporary.unlink(missing_ok=True)
    replace_config(updated)
    try:
        reload_service()
    except (OSError, RuntimeError):
        replace_config(original)
        raise


def fingerprint(data):
    return f"{len(data)}:{hashlib.sha256(data).hexdigest()}"


def log_head(file):
    file.seek(0)
    return file.read(1024)


def collect_file(db, site, path, limit):
    try:
        raw, info = open_log(path)
    except OSError:
        return 0
    with raw:
        compressed = path.suffix == ".gz"
        signature = (site, info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)
        if compressed and db.execute(
            "SELECT 1 FROM scanned_gzip WHERE site=? AND device=? AND inode=? AND size=? AND mtime=?", signature
        ).fetchone():
            return 0
        stream = gzip.GzipFile(fileobj=raw) if compressed else raw
        try:
            used = ingest(db, site, stream, info, limit)
            if compressed and used < limit:
                db.execute("INSERT OR REPLACE INTO scanned_gzip VALUES(?,?,?,?,?)", signature)
            return used
        except (OSError, EOFError):
            # An incomplete rotating gzip is retried on the next refresh.
            return 0
        finally:
            if stream is not raw:
                stream.close()


def ingest(db, site, file, info, limit):
    head = log_head(file)
    if not head:
        return 0
    key = (site, info.st_dev, info.st_ino)
    saved = db.execute("SELECT offset,prefix,anchor,parsed,invalid FROM cursors WHERE site=? AND device=? AND inode=?", key).fetchone()
    # Use checkpoints from the original file when rotation copied or compressed it.
    candidates = []
    if not saved:
        sizes = db.execute("SELECT DISTINCT CAST(prefix AS INTEGER) FROM cursors WHERE site=?", (site,))
        prefixes = [fingerprint(head[:row[0]]) for row in sizes if 0 < row[0] <= len(head)]
        for prefix in prefixes:
            candidates.extend(db.execute(
                "SELECT offset,prefix,anchor,0,0 FROM cursors WHERE site=? AND prefix=? ORDER BY offset DESC",
                (site, prefix)).fetchall())
        candidates.sort(reverse=True)
    offset = parsed = invalid = 0
    previous = None
    for position, old_prefix, anchor, good, bad in ([saved] if saved else []) + candidates:
        anchor_start = max(0, position - 1024)
        old_size = int(old_prefix.partition(":")[0])
        file.seek(anchor_start)
        if fingerprint(head[:old_size]) == old_prefix and fingerprint(file.read(position - anchor_start)) == anchor:
            offset, parsed, invalid = position, good, bad
            previous = position
            break
    file.seek(offset)
    deleted = list(db.execute("SELECT start,until FROM deleted_ranges WHERE site=?", (site,)))
    rows, count = [], 0
    while count < limit:
        raw = file.readline(256 * 1024)
        if not raw:
            break
        if not raw.endswith(b'\n'):
            if len(raw) < 256 * 1024:
                break
            while raw and not raw.endswith(b'\n'):
                raw = file.readline(256 * 1024)
            if not raw:
                break
            row = None
        else:
            row = parse(raw.decode("utf-8", "replace"))
        offset = file.tell()
        count += 1
        if row is None:
            invalid += 1
        else:
            parsed += 1
            if not any(start <= row[0] < end for start, end in deleted):
                rows.append((site, *row))
    if count or previous is None:
        start = max(0, offset - 1024)
        file.seek(start)
        anchor = fingerprint(file.read(offset - start))
        db.executemany("INSERT INTO records(site,time,ip,visitor,pv,method,path,status,size,duration,referer,agent,bot)"
                       " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
        db.execute("INSERT OR REPLACE INTO cursors VALUES(?,?,?,?,?,?,?,?)", (*key, offset, fingerprint(head), anchor, parsed, invalid))
    return count


def collect(db, root, site, limit=BATCH):
    base = site + ".log"
    candidates = [path for path in root.glob(base + "*")
                  if path.name == base or ROTATION.fullmatch(path.name[len(base):])]
    def modified(path):
        try:
            return path.lstat().st_mtime
        except FileNotFoundError:
            return 0
    candidates.sort(key=lambda p: (p.name == base, modified(p)))
    used = 0
    for path in candidates:
        used += collect_file(db, site, path, limit - used)
        if used >= limit:
            break
    return used


def time_range(args):
    now = datetime.now().astimezone()
    if bool(args.get("start")) != bool(args.get("end")):
        raise ValueError("请选择完整的开始与结束日期")
    try:
        if args.get("start") and args.get("end"):
            start = datetime.strptime(args["start"], "%Y-%m-%d")
            end = datetime.strptime(args["end"], "%Y-%m-%d") + timedelta(days=1)
        else:
            days = int(args.get("days", 1))
            start = datetime.combine(now.date() - timedelta(days=days - 1), datetime.min.time())
            end = datetime.combine(now.date() + timedelta(days=1), datetime.min.time())
    except (ValueError, OverflowError):
        raise ValueError("日期范围无效") from None
    if not 0 < (end - start).days <= 366:
        raise ValueError("日期范围须为 1–366 天")
    return int(start.timestamp()), int(end.timestamp())


MEASURES = """COUNT(*) AS requests, COUNT(DISTINCT ip) AS ips, COUNT(DISTINCT visitor) AS uv,
 SUM(pv) AS pv, SUM(size) AS bytes, SUM(bot) AS bots,
 SUM(status BETWEEN 400 AND 499) AS http4xx, SUM(status BETWEEN 500 AND 599) AS http5xx,
 ROUND(AVG(duration)*1000,2) AS avg_ms"""


def where_clause(site, start, end, args):
    query, values = "time>=? AND time<?", [start, end]
    if site:
        query += " AND site=?"
        values.append(site)
    for field in ("ip", "method", "bot"):
        if args.get(field) not in (None, ""):
            query += f" AND {field}=?"
            values.append(args[field])
    if args.get("status"):
        value = args["status"]
        if re.fullmatch(r"[1-5]xx", value):
            low = int(value[0]) * 100
            query += " AND status BETWEEN ? AND ?"
            values.extend((low, low + 99))
        elif re.fullmatch(r"[1-5][0-9]{2}", value):
            query += " AND status=?"
            values.append(int(value))
        else:
            raise ValueError("状态码格式无效")
    if args.get("slow"):
        try:
            threshold = int(args["slow"])
        except ValueError:
            raise ValueError("耗时必须为整数毫秒") from None
        if not 0 < threshold <= 3600000:
            raise ValueError("耗时须在 1–3600000 毫秒之间")
        query += " AND duration>=?"
        values.append(threshold / 1000)
    if args.get("keyword"):
        term = args["keyword"][:250]
        query += " AND (instr(path,?)>0 OR instr(referer,?)>0 OR instr(agent,?)>0)"
        values.extend([term] * 3)
    return query, values


def dashboard(db, condition, values, start, end):
    total = dict(db.execute(f"SELECT {MEASURES} FROM records WHERE {condition}", values).fetchone())
    now = int(time.time())
    total["avg_qps"] = round(total["requests"] / max(1, min(end, now) - start), 6)
    recent = db.execute(
        f"SELECT COUNT(*) FROM records WHERE {condition} AND time>=? AND time<=?",
        [*values, now - 59, now]).fetchone()[0]
    total["recent_qps"] = round(recent / 60, 3)
    total["peak_qps"] = db.execute(
        f"SELECT COALESCE(MAX(count),0) FROM (SELECT COUNT(*) AS count FROM records WHERE {condition} GROUP BY time)",
        values).fetchone()[0]
    top = {}
    for field in ("site", "ip", "path", "status", "method", "referer", "agent"):
        top[field] = [dict(row) for row in db.execute(
            f"SELECT {field} AS name,COUNT(*) AS requests,SUM(size) AS bytes FROM records WHERE {condition}"
            f" GROUP BY {field} ORDER BY requests DESC,name LIMIT 20", values)]
    span = end - start
    interval = 3600 if span <= 2 * 86400 else 86400
    label = "%Y-%m-%d %H:00" if interval == 3600 else "%Y-%m-%d"
    trend = [dict(row) for row in db.execute(
        f"SELECT strftime(?,time,'unixepoch','localtime') AS bucket,{MEASURES} FROM records WHERE {condition}"
        " GROUP BY bucket ORDER BY bucket", [label, *values])]
    top["bot_agent"] = [dict(row) for row in db.execute(
        f"SELECT agent AS name, COUNT(*) AS requests, SUM(size) AS bytes FROM records WHERE {condition}"
        " AND bot=1 GROUP BY agent ORDER BY requests DESC,name LIMIT 20", values)]
    per_site = [dict(row) for row in db.execute(
        f"SELECT site,{MEASURES} FROM records WHERE {condition} GROUP BY site ORDER BY requests DESC", values)]
    return {"total": total, "top": top, "trend": trend, "bucket_seconds": interval, "per_site": per_site}


def run_action(runtime, root, sites, args, action):
    site = args.get("site", "")
    if site and (site not in sites or not SITE.fullmatch(site)):
        raise ValueError("站点不存在")
    start, end = time_range(args)
    runtime.mkdir(mode=0o700, parents=True, exist_ok=True)
    with sqlite3.connect(runtime / "access-analytics.db", timeout=15) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA auto_vacuum=INCREMENTAL")
        db.executescript(SCHEMA)
        condition, values = where_clause(site, start, end, args)
        if action == "delete":
            if not site or args.get("confirm") != site:
                raise ValueError("请选择站点并确认删除日期范围")
            end = min(end, int(time.time()) + 1)
            if start >= end:
                return {"deleted": 0}
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT INTO deleted_ranges VALUES(?,?,?)", (site, start, end))
            deleted = db.execute("DELETE FROM records WHERE site=? AND time>=? AND time<?", (site, start, end)).rowcount
            db.commit()
            db.execute("PRAGMA incremental_vacuum(512)")
            return {"deleted": deleted}
        selected = [site] if site else [name for name in sites if SITE.fullmatch(name)]
        if args.get("sync") != "0":
            db.execute("BEGIN IMMEDIATE")
            per_site_limit = min(BATCH, max(100, BATCH // max(1, len(selected))))
            pending = [name for name in selected if collect(db, root, name, per_site_limit) == per_site_limit]
            db.commit()
        else:
            pending = []
        quality_sql = "SELECT COALESCE(SUM(parsed),0),COALESCE(SUM(invalid),0) FROM cursors"
        quality = db.execute(quality_sql + (" WHERE site=?" if site else ""), [site] if site else []).fetchone()
        if action in ("logs", "export"):
            if action == "export":
                query = ("SELECT site,time,ip,method,path,status,size,duration,referer,agent,bot "
                         f"FROM records WHERE {condition} ORDER BY time DESC,id DESC LIMIT 10000")
                return {"rows": [dict(row) for row in db.execute(query, values)]}

            page = max(1, min(100000, int(args.get("page", 1))))
            count = db.execute(f"SELECT count(*) FROM records WHERE {condition}", values).fetchone()[0]
            rows = [dict(row) for row in db.execute(
                f"SELECT site,time,ip,method,path,status,size,duration,referer,agent,bot FROM records WHERE {condition}"
                " ORDER BY time DESC,id DESC LIMIT 50 OFFSET ?", [*values, (page - 1) * 50])]
            return {"rows": rows, "total": count, "page": page, "pending": pending}
        result = dashboard(db, condition, values, start, end)
        result.update({"sites": sites, "pending": pending, "invalid": quality[1]})
        return result
