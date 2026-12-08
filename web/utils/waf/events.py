# coding:utf-8
"""Attack events: ingest the engine's JSONL files into SQLite, query, stats, export."""
import csv
import io
import json
import os
import re
import time

from . import store

DAY_FILE = re.compile(r'^\d{4}-\d{2}-\d{2}\.jsonl$')
FIELDS = ('time', 'site', 'ip', 'method', 'uri', 'rule_id', 'rule_type', 'action', 'level',
          'ua', 'referer', 'country', 'matched')
TEXT_LIMITS = {'site': 255, 'ip': 64, 'method': 16, 'uri': 512, 'rule_id': 64, 'rule_type': 16,
               'action': 8, 'level': 10, 'ua': 256, 'referer': 256, 'country': 4, 'matched': 128}
MAX_INGEST = 200000


def _clean(row):
    if not isinstance(row, dict):
        return None
    try:
        t = int(row.get('time') or 0)
    except (TypeError, ValueError):
        return None
    out = [t]
    for key in FIELDS[1:]:
        value = row.get(key)
        value = '' if value is None else str(value)
        out.append(value[:TEXT_LIMITS[key]])
    return out


def ingest(conn=None, now=None):
    """Read new lines from events/*.jsonl (cursor per file). Returns rows added.

    The cursor is read, and rows inserted, under one process-wide lock, so the
    page and the background task importing at the same time add each line once."""
    own = conn is None
    conn = conn or store.db()
    try:
        with store.lock('.ingest.lock'):
            return _ingest(conn)
    finally:
        if own:
            conn.close()


def _ingest(conn):
    ev_dir = store.path('events')
    if not ev_dir.is_dir():
        return 0
    cursor = store.kv_get(conn, 'cursor', {}) or {}
    added = 0
    names = sorted(n for n in os.listdir(str(ev_dir)) if DAY_FILE.match(n))
    for name in names:
        p = ev_dir / name
        if p.is_symlink() or not p.is_file():
            continue
        st = p.stat()
        pos = int(cursor.get(name, {}).get('pos', 0))
        if cursor.get(name, {}).get('ino') != st.st_ino or pos > st.st_size:
            pos = 0
        if pos >= st.st_size:
            continue
        rows = []
        with open(str(p), 'rb') as f:
            f.seek(pos)
            while added + len(rows) < MAX_INGEST:
                line = f.readline()
                if not line or not line.endswith(b'\n'):
                    break
                pos += len(line)
                try:
                    row = _clean(json.loads(line.decode('utf-8', 'replace')))
                except ValueError:
                    row = None
                if row:
                    rows.append(row)
        with conn:
            conn.executemany('INSERT INTO events(%s) VALUES(%s)' % (','.join(FIELDS), ','.join('?' * len(FIELDS))), rows)
            cursor[name] = {'pos': pos, 'ino': st.st_ino}
            store.kv_set(conn, 'cursor', cursor)
        added += len(rows)
    # forget cursors of deleted files
    for name in list(cursor):
        if name not in names:
            cursor.pop(name)
    with conn:
        store.kv_set(conn, 'cursor', cursor)
    return added


def cleanup(keep_days, conn=None, now=None):
    now = int(now or time.time())
    own = conn is None
    conn = conn or store.db()
    cutoff = now - int(keep_days) * 86400
    with conn:
        n = conn.execute('DELETE FROM events WHERE time<?', (cutoff,)).rowcount
        conn.execute('DELETE FROM alerts WHERE id NOT IN (SELECT id FROM alerts ORDER BY id DESC LIMIT 3000)')
        conn.execute('DELETE FROM learn WHERE id NOT IN (SELECT id FROM learn ORDER BY id DESC LIMIT 3000)')
    ev_dir = store.path('events')
    day = time.strftime('%Y-%m-%d', time.localtime(now - 3 * 86400))
    if ev_dir.is_dir():
        for name in os.listdir(str(ev_dir)):
            if DAY_FILE.match(name) and name[:10] < day:
                os.unlink(str(ev_dir / name))
    if own:
        conn.close()
    return n


def _where(f):
    sql, args = ['1=1'], []
    for key in ('site', 'ip', 'rule_type', 'level', 'action', 'country', 'rule_id'):
        value = str(f.get(key) or '').strip()
        if value:
            sql.append('%s=?' % key)
            args.append(value[:255])
    for key, op in (('start', '>='), ('end', '<=')):
        value = str(f.get(key) or '').strip()
        if value:
            try:
                args.append(int(value))
            except ValueError:
                continue
            sql.append('time%s?' % op)
    kw = str(f.get('keyword') or '').strip()[:200]
    if kw:
        like = '%' + kw.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_') + '%'
        sql.append("(uri LIKE ? ESCAPE '\\' OR rule_id LIKE ? ESCAPE '\\' OR ua LIKE ? ESCAPE '\\' OR matched LIKE ? ESCAPE '\\')")
        args += [like] * 4
    if str(f.get('fp') or '') in ('0', '1'):
        sql.append('fp=?')
        args.append(int(f['fp']))
    return ' AND '.join(sql), args


def query(f, page=1, limit=20, conn=None):
    own = conn is None
    conn = conn or store.db()
    where, args = _where(f)
    limit = max(1, min(int(limit), 200))
    page = max(1, int(page))
    total = conn.execute('SELECT COUNT(*) FROM events WHERE ' + where, args).fetchone()[0]
    rows = [dict(r) for r in conn.execute('SELECT * FROM events WHERE %s ORDER BY id DESC LIMIT ? OFFSET ?' % where,
                                          args + [limit, (page - 1) * limit])]
    if own:
        conn.close()
    return {'list': rows, 'count': total, 'page': page, 'limit': limit}


def export(f, fmt='csv', conn=None):
    own = conn is None
    conn = conn or store.db()
    where, args = _where(f)
    rows = [dict(r) for r in conn.execute('SELECT * FROM events WHERE %s ORDER BY id DESC LIMIT 50000' % where, args)]
    if own:
        conn.close()
    if fmt == 'json':
        return json.dumps(rows, ensure_ascii=False, indent=1)
    out = io.StringIO()
    w = csv.writer(out)
    cols = ['id', 'time', 'site', 'ip', 'country', 'method', 'uri', 'rule_type', 'rule_id', 'action', 'level',
            'matched', 'ua', 'referer', 'fp']
    w.writerow(cols)
    for r in rows:
        r['time'] = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(r['time']))
        # 防止表格软件把以 = + - @ 开头的内容当成公式
        w.writerow([("'" + str(r[c])) if str(r[c])[:1] in ('=', '+', '-', '@', '\t', '\r') else r[c] for c in cols])
    return out.getvalue()


def mark_fp(ids, value, conn=None):
    own = conn is None
    conn = conn or store.db()
    ids = [int(i) for i in ids][:1000]
    with conn:
        n = conn.executemany('UPDATE events SET fp=? WHERE id=?', [(1 if value else 0, i) for i in ids]).rowcount
    if own:
        conn.close()
    return n


def clear(before_days=0, conn=None, now=None):
    now = int(now or time.time())
    own = conn is None
    conn = conn or store.db()
    with conn:
        if int(before_days) <= 0:
            n = conn.execute('DELETE FROM events').rowcount
        else:
            n = conn.execute('DELETE FROM events WHERE time<?', (now - int(before_days) * 86400,)).rowcount
    if own:
        conn.close()
    return n


def rule_hits(days=30, conn=None, now=None):
    """{rule_id: (hits, fp)} within the window."""
    now = int(now or time.time())
    own = conn is None
    conn = conn or store.db()
    out = {r[0]: (r[1], r[2] or 0) for r in conn.execute(
        'SELECT rule_id, COUNT(*), SUM(fp) FROM events WHERE time>=? GROUP BY rule_id', (now - days * 86400,))}
    if own:
        conn.close()
    return out


def engine_stats():
    data = store.read_json('events/stats.json') or {}
    return data if isinstance(data, dict) else {}


def blocked_between(start, end, stats=None, now=None):
    """Blocked requests counted by the engine in the whole minutes [start, end).

    Every block is counted, also those whose event was sampled out or throttled.
    Returns None when the engine has not written per-minute counters recently
    (old engine or not running): the caller then falls back to the event rows."""
    now = int(now or time.time())
    if stats is None:
        p = store.path('events/stats.json')
        try:
            if now - p.stat().st_mtime > 120:
                return None
        except OSError:
            return None
        stats = engine_stats()
    minutes = stats.get('minutes')
    if not isinstance(minutes, dict):
        return None
    lo, hi = int(start) // 60, int(end) // 60
    total = 0
    for k, v in minutes.items():
        try:
            m, v = int(k), int(v)
        except (TypeError, ValueError):
            continue
        if lo <= m < hi:
            total += v
    return total


def stats(days=1, conn=None, now=None):
    now = int(now or time.time())
    days = int(days) if int(days) in (1, 7, 30) else 1
    own = conn is None
    conn = conn or store.db()
    start = now - days * 86400
    q = lambda sql, *a: conn.execute(sql, (start,) + a).fetchall()
    out = {
        'days': days,
        'total': q('SELECT COUNT(*) FROM events WHERE time>=?')[0][0],
        'block': q("SELECT COUNT(*) FROM events WHERE time>=? AND action IN ('block','ban')")[0][0],
        'ips': q('SELECT COUNT(DISTINCT ip) FROM events WHERE time>=?')[0][0],
        'fp': q('SELECT COUNT(*) FROM events WHERE time>=? AND fp=1')[0][0],
        'types': [dict(r) for r in conn.execute(
            'SELECT rule_type AS name, COUNT(*) AS n FROM events WHERE time>=? GROUP BY rule_type ORDER BY n DESC LIMIT 15', (start,))],
        'top_ips': [dict(r) for r in conn.execute(
            'SELECT ip AS name, COUNT(*) AS n, MAX(country) AS country FROM events WHERE time>=? GROUP BY ip ORDER BY n DESC LIMIT 10', (start,))],
        'top_uris': [dict(r) for r in conn.execute(
            'SELECT uri AS name, COUNT(*) AS n FROM events WHERE time>=? GROUP BY uri ORDER BY n DESC LIMIT 10', (start,))],
        'top_sites': [dict(r) for r in conn.execute(
            'SELECT site AS name, COUNT(*) AS n FROM events WHERE time>=? GROUP BY site ORDER BY n DESC LIMIT 10', (start,))],
    }
    bucket = 3600 if days == 1 else 86400
    series = {}
    for r in conn.execute('SELECT (time/?)*? AS b, COUNT(*) AS n, SUM(action IN (\'block\',\'ban\')) AS blk '
                          'FROM events WHERE time>=? GROUP BY b', (bucket, bucket, start)):
        series[int(r['b'])] = (r['n'], r['blk'] or 0)
    first = (start // bucket + 1) * bucket
    out['series'] = [[t, series.get(t, (0, 0))[0], series.get(t, (0, 0))[1]]
                     for t in range(first, now + 1, bucket)]
    if own:
        conn.close()
    return out


def active_bans(cfg, conn=None, now=None):
    """CC bans still running (engine side), minus manual unbans."""
    now = int(now or time.time())
    own = conn is None
    conn = conn or store.db()
    rows = conn.execute("SELECT ip, site, MAX(time) AS t, matched FROM events WHERE rule_type='cc' AND action='ban' "
                        'AND time>=? GROUP BY ip', (now - 30 * 86400,)).fetchall()
    if own:
        conn.close()
    unban = cfg.get('unban') or {}
    out = []
    for r in rows:
        try:
            dur = int(r['matched'])
        except (TypeError, ValueError):
            continue
        if r['t'] + dur > now and int(unban.get(r['ip'], 0)) < r['t'] and int(cfg.get('ban_epoch_time', 0)) < r['t']:
            out.append({'ip': r['ip'], 'site': r['site'], 'time': r['t'], 'until': r['t'] + dur})
    return out
