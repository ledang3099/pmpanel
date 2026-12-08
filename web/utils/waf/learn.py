# coding:utf-8
"""Self-learning: candidate rules from attack events, downgrade noisy rules, rollback."""
import json
import re
import time

from . import backup
from . import rules as R
from . import store

DEFAULT = {
    'auto_learn': False, 'auto_apply': 'confirm', 'confidence': 0.6,
    'downgrade_hits': 20, 'downgrade_fp': 0.15, 'dormant_days': 30,
    'rollback_samples': 200, 'rollback_fp': 0.15, 'ban_hours': 24,
    'ip_min_hits': 30,
}
WINDOW = 7 * 86400
COMMON_EXT = {'php', 'html', 'htm', 'js', 'css', 'png', 'jpg', 'jpeg', 'gif', 'svg', 'ico', 'json', 'xml', 'txt',
              'webp', 'woff', 'woff2', 'ttf', 'map', 'asp', 'aspx', 'jsp', 'do', 'action', 'mp4', 'pdf', 'zip'}
ATTACK_TYPES = ('sqli', 'xss', 'trojan', 'scan', 'url', 'args', 'upload', 'ua', 'cc', 'ip_black')


def load_config():
    cfg = dict(DEFAULT)
    cfg.update({k: v for k, v in (store.read_json('learn.json') or {}).items() if k in DEFAULT})
    return cfg


def update_config(cfg, raw):
    cfg = dict(cfg)
    if 'auto_learn' in raw:
        cfg['auto_learn'] = raw['auto_learn'] in (True, 1, '1', 'true', 'on')
    if 'auto_apply' in raw:
        if raw['auto_apply'] not in ('confirm', 'auto'):
            raise ValueError('应用方式不正确')
        cfg['auto_apply'] = raw['auto_apply']
    for key, lo, hi, cast in (('confidence', 0.3, 1.0, float), ('downgrade_hits', 5, 100000, int),
                              ('downgrade_fp', 0.01, 1.0, float), ('dormant_days', 1, 365, int),
                              ('rollback_samples', 50, 1000000, int), ('rollback_fp', 0.01, 1.0, float),
                              ('ban_hours', 1, 8760, int), ('ip_min_hits', 5, 100000, int)):
        if key in raw:
            try:
                v = cast(raw[key])
            except (TypeError, ValueError):
                raise ValueError('%s 格式不正确' % key)
            if not lo <= v <= hi:
                raise ValueError('%s 超出范围' % key)
            cfg[key] = v
    return cfg


def save_config(cfg):
    store.write_json('learn.json', cfg)


def log(conn, action, detail, now=None):
    with conn:
        conn.execute('INSERT INTO learn(time, action, detail) VALUES(?,?,?)',
                     (int(now or time.time()), action, json.dumps(detail, ensure_ascii=False)[:2000]))


def _exists(data, rtype, pattern):
    return any(r.get('pattern') == pattern for r in data.get(rtype, []))


def candidates(data, cfg, conn, now):
    since = now - 86400
    out = []
    whitelist = data.get('ip_white', [])
    for r in conn.execute(
            "SELECT ip, COUNT(*) AS n, COUNT(DISTINCT rule_type) AS kinds, SUM(fp) AS fp FROM events "
            "WHERE time>=? AND rule_type IN (%s) GROUP BY ip HAVING n>=?" % ','.join('?' * len(ATTACK_TYPES)),
            (since,) + ATTACK_TYPES + (int(cfg['ip_min_hits']),)):
        if r['fp'] or not r['ip'] or _exists(data, 'ip_black', r['ip']):
            continue
        if any(R.ip_in(w, r['ip']) for w in whitelist):
            continue
        conf = min(1.0, 0.35 + 0.1 * r['kinds'] + r['n'] / 300.0)
        out.append({'type': 'ip_black', 'pattern': r['ip'], 'confidence': round(conf, 2),
                    'reason': '24 小时内 %d 次攻击, %d 种类型' % (r['n'], r['kinds']), 'ttl_hours': cfg['ban_hours']})
    for r in conn.execute(
            "SELECT ua, COUNT(*) AS n, COUNT(DISTINCT ip) AS ips, SUM(fp) AS fp FROM events WHERE time>=? "
            "AND rule_type IN ('sqli','xss','trojan','scan','upload','url','args') AND ua<>'' GROUP BY ua "
            "HAVING n>=20 AND ips>=3", (since,)):
        if r['fp']:
            continue
        token = re.match(r'^([A-Za-z][A-Za-z0-9._-]{2,40})(?:/|\s|$)', r['ua'])
        if not token or token.group(1).lower() in ('mozilla', 'opera', 'safari', 'chrome', 'dalvik'):
            continue
        pattern = '^' + re.escape(token.group(1)) + r'\b'
        if _exists(data, 'ua', pattern) or any(re.search(x['pattern'], r['ua'], re.I) for x in data.get('ua', [])):
            continue
        conf = min(1.0, 0.45 + 0.05 * r['ips'])
        out.append({'type': 'ua', 'pattern': pattern, 'confidence': round(conf, 2),
                    'reason': '攻击工具特征: %d 次攻击来自 %d 个 IP' % (r['n'], r['ips'])})
    exts = {}
    for r in conn.execute("SELECT uri, ip FROM events WHERE time>=? AND rule_type IN ('scan','url') AND fp=0", (since,)):
        m = re.search(r'\.([a-z0-9]{2,6})(?:\?|$)', r['uri'].lower())
        if m and m.group(1) not in COMMON_EXT:
            e = exts.setdefault(m.group(1), [0, set()])
            e[0] += 1
            e[1].add(r['ip'])
    for ext, (n, ips) in exts.items():
        pattern = r'\.%s$' % ext
        if n >= 20 and len(ips) >= 3 and not _exists(data, 'scan', pattern):
            out.append({'type': 'scan', 'pattern': pattern, 'confidence': 0.5,
                        'reason': '可疑扩展名 .%s 被 %d 个 IP 探测 %d 次' % (ext, len(ips), n)})
    return out


def pending(conn):
    return store.kv_get(conn, 'pending', []) or []


def _add_rule(data, item, now):
    raw = {'pattern': item['pattern'], 'name': '自学习: ' + item['reason'][:40], 'source': 'learn',
           'mode': 'block', 'level': 'high' if item['confidence'] >= 0.8 else 'medium',
           'note': item['reason'][:200]}
    if item.get('ttl_hours'):
        raw['ttl_hours'] = item['ttl_hours']
    return R.add(data, item['type'], raw, now=now)


def approve(data, conn, pattern, approve_it, now=None):
    now = int(now or time.time())
    items = pending(conn)
    item = next((x for x in items if x['pattern'] == pattern), None)
    if not item:
        raise R.RuleError('候选规则不存在')
    items.remove(item)
    rejected = store.kv_get(conn, 'rejected', []) or []
    if approve_it:
        _add_rule(data, item, now)
        log(conn, 'approve', item, now)
    else:
        rejected = (rejected + [item['type'] + ':' + item['pattern']])[-2000:]
        log(conn, 'reject', item, now)
    with conn:
        store.kv_set(conn, 'pending', items)
        store.kv_set(conn, 'rejected', rejected)
    return item


def evaluate(data, conn, now):
    """Per-rule hits and false positives within the 7-day window."""
    rows = {}
    for r in conn.execute('SELECT rule_id, rule_type, COUNT(*) AS n, SUM(fp) AS fp, MAX(time) AS last '
                          'FROM events WHERE time>=? GROUP BY rule_id', (now - WINDOW,)):
        rows[r['rule_id']] = {'hits': r['n'], 'fp': r['fp'] or 0, 'last': r['last']}
    out = []
    for rtype, items in data.items():
        for rule in items:
            st = rows.get(rule['id'], {'hits': 0, 'fp': 0, 'last': 0})
            rate = st['fp'] / float(st['hits']) if st['hits'] else 0.0
            out.append({'type': rtype, 'id': rule['id'], 'name': rule.get('name'), 'mode': rule.get('mode'),
                        'on': rule.get('on'), 'source': rule.get('source'), 'hits': st['hits'], 'fp': st['fp'],
                        'fp_rate': round(rate, 3), 'last': st['last']})
    return sorted(out, key=lambda x: (-x['hits'], x['id']))


def run(data, cfg, conn, now=None, force=False):
    """One learning cycle. Returns (changed, report). The caller saves data when changed."""
    now = int(now or time.time())
    report = {'added': [], 'pending': 0, 'downgraded': [], 'dormant': [], 'rollback': None, 'stable': None}
    if not cfg.get('auto_learn') and not force:
        return False, report
    changed = False
    rejected = set(store.kv_get(conn, 'rejected', []) or [])
    items = pending(conn)
    known = {(x['type'], x['pattern']) for x in items}
    for c in candidates(data, cfg, conn, now):
        if (c['type'], c['pattern']) in known or c['type'] + ':' + c['pattern'] in rejected:
            continue
        if cfg['auto_apply'] == 'auto' and c['confidence'] >= float(cfg['confidence']):
            try:
                _add_rule(data, c, now)
                changed = True
                report['added'].append(c)
                log(conn, 'auto_add', c, now)
            except R.RuleError:
                pass
        else:
            items.append(dict(c, time=now))
            known.add((c['type'], c['pattern']))
    items = items[-500:]
    report['pending'] = len(items)
    with conn:
        store.kv_set(conn, 'pending', items)
    # downgrade noisy block rules, put idle learned rules to sleep
    for st in evaluate(data, conn, now):
        rule = R.find(data, st['type'], st['id'])
        if not rule:
            continue
        if (rule.get('mode') == 'block' and st['hits'] >= int(cfg['downgrade_hits'])
                and st['fp_rate'] > float(cfg['downgrade_fp']) and st['type'] not in ('ip_white',)):
            rule['mode'] = 'log'
            rule['note'] = ('自动降级: 误报率 %.0f%%; ' % (st['fp_rate'] * 100) + rule.get('note', ''))[:200]
            changed = True
            report['downgraded'].append(st['id'])
            log(conn, 'downgrade', st, now)
        elif (rule.get('source') == 'learn' and rule.get('on') and
              now - int(rule.get('ctime') or now) > int(cfg['dormant_days']) * 86400 and
              (not st['last'] or now - st['last'] > int(cfg['dormant_days']) * 86400)):
            rule['on'] = False
            rule['note'] = ('休眠: %d 天无命中; ' % cfg['dormant_days'] + rule.get('note', ''))[:200]
            changed = True
            report['dormant'].append(st['id'])
            log(conn, 'dormant', st, now)
    # rollback to the last stable version when the false-positive rate is high
    total, fp = conn.execute('SELECT COUNT(*), SUM(fp) FROM events WHERE time>=?', (now - WINDOW,)).fetchone()
    fp = fp or 0
    rate = fp / float(total) if total else 0.0
    last_rb = int(store.kv_get(conn, 'last_rollback', 0) or 0)
    if total >= int(cfg['rollback_samples']) and rate > float(cfg['rollback_fp']) and now - last_rb > 6 * 3600:
        row = conn.execute('SELECT id FROM versions WHERE stable=1 ORDER BY id DESC LIMIT 1').fetchone()
        if row:
            restored = backup.version_data(row['id'], conn)
            data.clear()
            data.update(restored)
            changed = True
            report['rollback'] = {'version': row['id'], 'fp_rate': round(rate, 3)}
            with conn:
                store.kv_set(conn, 'last_rollback', now)
            log(conn, 'rollback', report['rollback'], now)
    elif rate <= float(cfg['rollback_fp']):
        day = time.strftime('%Y-%m-%d', time.localtime(now))
        if store.kv_get(conn, 'stable_day') != day:
            report['stable'] = backup.snapshot(data, '每日稳定快照', stable=True, conn=conn, now=now)
            with conn:
                store.kv_set(conn, 'stable_day', day)
    return changed, report


def history(page=1, limit=20, conn=None):
    own = conn is None
    conn = conn or store.db()
    total = conn.execute('SELECT COUNT(*) FROM learn').fetchone()[0]
    rows = []
    for r in conn.execute('SELECT * FROM learn ORDER BY id DESC LIMIT ? OFFSET ?',
                          (int(limit), (max(1, int(page)) - 1) * int(limit))):
        d = dict(r)
        try:
            d['detail'] = json.loads(d['detail'])
        except ValueError:
            pass
        rows.append(d)
    if own:
        conn.close()
    return {'list': rows, 'count': total}
