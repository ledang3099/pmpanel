# coding:utf-8
"""Rule versions, backups and import/export.

Import accepts:
  * pmpanel exports: {"format": "pmpanel-waf", "rules": {type: [rule, ...]}}
  * btfirewall rule exports / rules.json: {type: [{"pattern", "name", "mode", ...}]}
    (type names such as path_scan / ip_region / port_proto are mapped)
  * OP WAF 1.0 policy.json: {"global": {"allow": [...], "deny": [...]}, "sites": {...}}
  * plain text: one IP / CIDR per line (added to the IP blacklist)
"""
import json
import re
import time

from . import rules as R
from . import store

KEEP_VERSIONS = 50
TYPE_MAP = {'path_scan': 'scan', 'ip_region': 'region', 'port_proto': 'port', 'webshell': 'trojan',
            'cc': 'freq', 'rate': 'freq'}


def snapshot(data, note='', stable=False, conn=None, now=None):
    now = int(now or time.time())
    own = conn is None
    conn = conn or store.db()
    with conn:
        cur = conn.execute('INSERT INTO versions(time, note, stable, data) VALUES(?,?,?,?)',
                           (now, str(note)[:200], 1 if stable else 0, json.dumps(data, ensure_ascii=False)))
        conn.execute('DELETE FROM versions WHERE stable=0 AND id NOT IN '
                     '(SELECT id FROM versions WHERE stable=0 ORDER BY id DESC LIMIT ?)', (KEEP_VERSIONS,))
        conn.execute('DELETE FROM versions WHERE stable=1 AND id NOT IN '
                     '(SELECT id FROM versions WHERE stable=1 ORDER BY id DESC LIMIT 30)')
        vid = cur.lastrowid
    if own:
        conn.close()
    return vid


def versions(conn=None):
    own = conn is None
    conn = conn or store.db()
    rows = []
    for r in conn.execute('SELECT id, time, note, stable, data FROM versions ORDER BY id DESC LIMIT 200'):
        try:
            n = R.count(json.loads(r['data']))
        except ValueError:
            n = 0
        rows.append({'id': r['id'], 'time': r['time'], 'note': r['note'], 'stable': r['stable'], 'count': n})
    if own:
        conn.close()
    return rows


def version_data(vid, conn=None):
    own = conn is None
    conn = conn or store.db()
    row = conn.execute('SELECT data FROM versions WHERE id=?', (int(vid),)).fetchone()
    if own:
        conn.close()
    if not row:
        raise R.RuleError('版本不存在')
    data = json.loads(row['data'])
    return {t: data.get(t, []) for t in R.TYPES}


def delete_version(vid, conn=None):
    own = conn is None
    conn = conn or store.db()
    with conn:
        n = conn.execute('DELETE FROM versions WHERE id=?', (int(vid),)).rowcount
    if own:
        conn.close()
    return n


def export(data):
    return json.dumps({'format': 'pmpanel-waf', 'version': 1, 'time': int(time.time()), 'rules': data},
                      ensure_ascii=False, indent=1)


def _convert(item, rtype):
    """Map a foreign rule object to the fields normalize() accepts."""
    raw = {'pattern': item.get('pattern') if isinstance(item, dict) else item}
    if isinstance(item, dict):
        for key in ('name', 'note', 'level', 'rate', 'burst'):
            if item.get(key) not in (None, ''):
                raw[key] = item[key]
        mode = item.get('mode')
        modes = R.TYPES[rtype][2]
        raw['mode'] = mode if mode in modes else modes[0]
        if 'on' in item:
            raw['on'] = item.get('on')
        elif 'enable' in item:
            raw['on'] = item.get('enable')
        if item.get('expire_at'):
            left = int(item['expire_at']) - int(time.time())
            if left <= 0:
                return None
            raw['ttl_hours'] = max(1, left // 3600)
        if raw.get('level') and raw['level'] not in R.LEVELS:
            raw['level'] = 'medium'
    if rtype == 'freq' and not R.RATE_RE.match(str(raw.get('rate', ''))):
        raw['rate'] = '30r/m'
    raw['source'] = 'import'
    return raw


def parse_import(text):
    """→ (rules_by_type, notes). Raises RuleError on unknown formats."""
    text = str(text or '').strip()
    if not text:
        raise R.RuleError('导入内容为空')
    if len(text) > 20 * 1024 * 1024:
        raise R.RuleError('导入内容过大')
    try:
        obj = json.loads(text)
    except ValueError:
        obj = None
    out = {t: [] for t in R.TYPES}
    notes = []
    if obj is None:
        ips = R.extract_ips(text)
        if not ips:
            raise R.RuleError('无法识别的导入格式')
        out['ip_black'] = [{'pattern': ip, 'mode': 'block', 'source': 'import'} for ip in ips]
        notes.append('按纯文本识别 %d 个 IP' % len(ips))
        return out, notes
    if isinstance(obj, dict) and obj.get('format') == 'pmpanel-waf':
        obj = obj.get('rules') or {}
    elif isinstance(obj, dict) and isinstance(obj.get('global'), dict) and 'sites' in obj:
        g = obj['global']
        for ip in g.get('allow') or []:
            out['ip_white'].append({'pattern': ip, 'mode': 'allow', 'source': 'import', 'note': 'OP 防火墙'})
        for ip in g.get('deny') or []:
            out['ip_black'].append({'pattern': ip, 'mode': 'block', 'source': 'import', 'note': 'OP 防火墙'})
        notes.append('按 OP 防火墙 1.0 策略导入 IP 名单')
        return out, notes
    elif isinstance(obj, dict) and isinstance(obj.get('rules'), dict):
        obj = obj['rules']
    if not isinstance(obj, dict):
        raise R.RuleError('无法识别的导入格式')
    for key, items in obj.items():
        rtype = TYPE_MAP.get(key, key)
        if rtype not in R.TYPES or not isinstance(items, list):
            if isinstance(items, list):
                notes.append('忽略未知类型 %s' % str(key)[:30])
            continue
        for item in items[:R.MAX_RULES]:
            raw = _convert(item, rtype)
            if raw:
                out[rtype].append(raw)
    return out, notes


def apply_import(data, parsed, mode='merge'):
    """Validate and merge (or overwrite). Returns (new_data, added, errors)."""
    new = {t: [] for t in R.TYPES} if mode == 'overwrite' else {t: list(v) for t, v in data.items()}
    added, errors = 0, []
    for rtype, items in parsed.items():
        seen = {r.get('pattern') for r in new[rtype]}
        for raw in items:
            try:
                rule = R.normalize(rtype, raw)
            except R.RuleError as e:
                if len(errors) < 50:
                    errors.append('%s: %s' % (R.TYPES[rtype][0], e))
                continue
            if rule['pattern'] in seen:
                continue
            seen.add(rule['pattern'])
            new[rtype].append(rule)
            added += 1
    if R.count(new) > R.MAX_RULES:
        raise R.RuleError('导入后规则总数超过 %d 条' % R.MAX_RULES)
    return new, added, errors


SAFE_NAME = re.compile(r'^rules_\d{14}(?:_\d+)?\.json$')


def write_file(data, now=None):
    store.ensure()
    name = 'rules_%s.json' % time.strftime('%Y%m%d%H%M%S', time.localtime(now or time.time()))
    store.atomic_write(store.path('backup', name), export(data), 0o600)
    files = sorted(list_files(), key=lambda x: x['name'])
    for old in files[:-30]:
        store.path('backup', old['name']).unlink()
    return name


def list_files():
    d = store.path('backup')
    if not d.is_dir():
        return []
    out = []
    for p in d.iterdir():
        if SAFE_NAME.match(p.name) and p.is_file() and not p.is_symlink():
            out.append({'name': p.name, 'size': p.stat().st_size, 'time': int(p.stat().st_mtime)})
    return sorted(out, key=lambda x: x['name'], reverse=True)


def read_file(name):
    if not SAFE_NAME.match(str(name)):
        raise R.RuleError('备份文件名不正确')
    p = store.path('backup', name)
    if p.is_symlink() or not p.is_file():
        raise R.RuleError('备份文件不存在')
    return p.read_text(encoding='utf-8')


def delete_file(name):
    if not SAFE_NAME.match(str(name)):
        raise R.RuleError('备份文件名不正确')
    p = store.path('backup', name)
    if p.is_file() and not p.is_symlink():
        p.unlink()
