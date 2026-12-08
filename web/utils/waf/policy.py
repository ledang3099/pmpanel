# coding:utf-8
"""Global settings, per-site settings and compilation to the Lua policy (active.json)."""
import copy
import ipaddress
import re
import time

from . import rules as R
from . import store

MODES = ('observe', 'loose', 'standard', 'strict')
MODE_LABELS = {'observe': '仅观察', 'loose': '宽松', 'standard': '标准', 'strict': '严格'}
SITE_MODES = ('inherit',) + MODES
STATIC_EXT = r'\.(?:js|css|png|jpe?g|gif|webp|avif|svg|ico|bmp|woff2?|ttf|eot|otf|map|mp4|webm|mp3|ogg)$'
SITE_RE = re.compile(r'^[A-Za-z0-9_][A-Za-z0-9_.-]{0,252}$')

DEFAULT = {
    'on': False,
    'mode': 'standard',
    'block_status': 403,
    'cc': {'limit': 120, 'window': 60, 'ban': 600},
    'rate': {'on': False, 'rate': 20, 'burst': 40},
    'static_exempt': True,
    'cc_exempt': [],
    'inspect_body': True,
    'log_keep_days': 90,
    'event_limit': 20000,
    'ports_enforce': False,
    'unban': {},
    'ban_epoch': 0,
    'ban_epoch_time': 0,
}


class PolicyError(ValueError):
    pass


def _int(value, lo, hi, name):
    try:
        value = int(str(value).strip())
    except (TypeError, ValueError):
        raise PolicyError('%s必须是整数' % name)
    if not lo <= value <= hi:
        raise PolicyError('%s的范围是 %d 到 %d' % (name, lo, hi))
    return value


def _bool(value):
    return value in (True, 1, '1', 'true', 'on')


def _cc(raw, base=None):
    base = dict(base or DEFAULT['cc'])
    raw = raw or {}
    if 'limit' in raw:
        base['limit'] = _int(raw['limit'], 5, 100000, 'CC 请求数')
    if 'window' in raw:
        base['window'] = _int(raw['window'], 1, 3600, 'CC 统计周期')
    if 'ban' in raw:
        base['ban'] = _int(raw['ban'], 0, 30 * 86400, 'CC 封禁时间')
    return base


def _regex_list(values, maximum=50):
    if isinstance(values, str):
        values = [v for v in values.splitlines() if v.strip()]
    if not isinstance(values, list) or len(values) > maximum:
        raise PolicyError('最多填写 %d 条' % maximum)
    out = []
    for v in values:
        try:
            out.append(R.check_regex(str(v).strip()))
        except R.RuleError as e:
            raise PolicyError(str(e))
    return list(dict.fromkeys(out))


def load_config():
    data = store.read_json('config.json') or {}
    cfg = copy.deepcopy(DEFAULT)
    for key, value in data.items():
        if key in cfg:
            cfg[key] = value
    return cfg


def save_config(cfg):
    store.write_json('config.json', cfg)


def update_config(cfg, raw):
    """Validate a partial settings update (from the settings / CC pages)."""
    cfg = copy.deepcopy(cfg)
    if 'on' in raw:
        cfg['on'] = _bool(raw['on'])
    if 'mode' in raw:
        if raw['mode'] not in MODES:
            raise PolicyError('防护模式不正确')
        cfg['mode'] = raw['mode']
    if 'block_status' in raw:
        status = _int(raw['block_status'], 400, 599, '拦截状态码')
        if status not in (400, 403, 404, 405, 406, 418, 429, 444, 451, 499, 500, 503):
            raise PolicyError('拦截状态码不在可选范围内')
        cfg['block_status'] = status
    if 'cc' in raw:
        cfg['cc'] = _cc(raw['cc'], cfg['cc'])
    if 'rate' in raw:
        r = raw['rate'] or {}
        cfg['rate'] = {'on': _bool(r.get('on', cfg['rate']['on'])),
                       'rate': _int(r.get('rate', cfg['rate']['rate']), 1, 100000, '每秒请求数'),
                       'burst': _int(r.get('burst', cfg['rate']['burst']), 0, 100000, '突发请求数')}
    if 'static_exempt' in raw:
        cfg['static_exempt'] = _bool(raw['static_exempt'])
    if 'cc_exempt' in raw:
        cfg['cc_exempt'] = _regex_list(raw['cc_exempt'])
    if 'inspect_body' in raw:
        cfg['inspect_body'] = _bool(raw['inspect_body'])
    if 'log_keep_days' in raw:
        cfg['log_keep_days'] = _int(raw['log_keep_days'], 1, 3650, '日志保留天数')
    if 'event_limit' in raw:
        cfg['event_limit'] = _int(raw['event_limit'], 100, 1000000, '每日事件上限')
    if 'ports_enforce' in raw:
        cfg['ports_enforce'] = _bool(raw['ports_enforce'])
    return cfg


def load_sites():
    data = store.read_json('sites.json') or {}
    return {k: v for k, v in data.items() if isinstance(v, dict) and SITE_RE.match(k)}


def save_sites(sites):
    store.write_json('sites.json', sites)


def site_entry(raw, old=None):
    entry = dict(old or {'on': False, 'mode': 'inherit', 'cc': None, 'exempt': []})
    if 'on' in raw:
        entry['on'] = _bool(raw['on'])
    if 'mode' in raw:
        if raw['mode'] not in SITE_MODES:
            raise PolicyError('站点防护模式不正确')
        entry['mode'] = raw['mode']
    if 'cc' in raw:
        entry['cc'] = None if raw['cc'] in (None, '', {}) else _cc(raw['cc'])
    if 'exempt' in raw:
        entry['exempt'] = _regex_list(raw['exempt'])
    return entry


def set_sites(sites, names, raw, known):
    for name in names:
        if not SITE_RE.match(str(name)) or name not in known:
            raise PolicyError('站点不存在: %s' % name)
        sites[name] = site_entry(raw, sites.get(name))
    return sites


def effective_mode(cfg, entry):
    mode = (entry or {}).get('mode') or 'inherit'
    return cfg['mode'] if mode == 'inherit' else mode


# ------------------------------------------------------------------ compile

def _nets(rule_list, now, with_mode):
    """Group networks by family and prefix length → {v4: {len: {hexkey: value}}}."""
    out = {'4': {}, '6': {}}
    for r in rule_list:
        if not r.get('on') or (r.get('expire_at') and r['expire_at'] <= now):
            continue
        value = [r['id'], r.get('mode', 'block'), int(r.get('expire_at') or 0)] if with_mode else r['id']
        for text in r.get('nets') or R.ip_networks(r['pattern']):
            net = ipaddress.ip_network(text, strict=False)
            fam = str(net.version)
            out[fam].setdefault(str(net.prefixlen), {})[net.network_address.packed.hex()] = value
    return out


def compile_policy(cfg, sites, data, geo_ready=False, now=None, aliases=None):
    """aliases: {bound domain: site name} (subdirectory bindings use the parent site's policy)."""
    now = int(now or time.time())
    rules = {}
    for rtype in R.REGEX_TYPES:
        if rtype == 'freq':
            continue
        items = [{'id': r['id'], 'p': r['pattern'], 'm': r['mode'], 'lv': r.get('level', 'medium'),
                  'n': r.get('name', '')[:40]}
                 for r in data.get(rtype, []) if r.get('on') and r.get('mode') in ('block', 'log')]
        if items:
            rules[rtype] = items
    freq = []
    for r in data.get('freq', []):
        if not r.get('on') or not R.RATE_RE.match(str(r.get('rate', ''))):
            continue
        n, unit = R.RATE_RE.match(r['rate']).groups()
        freq.append({'id': r['id'], 'p': r['pattern'], 'm': r['mode'], 'n': r.get('name', '')[:40],
                     'rate': int(n) / (60.0 if unit == 'm' else 1.0), 'burst': int(r.get('burst') or 0)})
    region = {}
    for r in data.get('region', []):
        if r.get('on'):
            region[r['pattern']] = [r['id'], r['mode']]
    out_sites = {}
    for name, entry in sorted(sites.items()):
        if not entry.get('on'):
            continue
        mode = effective_mode(cfg, entry)
        active_cc = mode in ('observe', 'standard', 'strict')
        out_sites[name] = {
            'mode': mode,
            'cc': _cc({}, entry.get('cc') or cfg['cc']) if active_cc else False,
            'rate': {'rate': cfg['rate']['rate'], 'burst': cfg['rate']['burst']}
            if active_cc and cfg['rate']['on'] else False,
            'freq': active_cc,
            'empty_ua': mode == 'strict',
            'methods': mode == 'strict',
            'body': bool(cfg['inspect_body']),
            'exempt': list(entry.get('exempt') or []),
        }
    alias = {}
    for dom, parent in sorted((aliases or {}).items()):
        if parent in out_sites and dom not in out_sites and isinstance(dom, str) and 0 < len(dom) <= 255:
            alias[dom] = parent
    unban = {ip: int(t) for ip, t in (cfg.get('unban') or {}).items() if int(t) > now - 31 * 86400}
    return {
        'ver': now,
        'on': bool(cfg['on']),
        'status': int(cfg['block_status']),
        'static': STATIC_EXT if cfg['static_exempt'] else '',
        'cc_exempt': list(cfg.get('cc_exempt') or []),
        'event_limit': int(cfg['event_limit']),
        'ban_epoch': int(cfg.get('ban_epoch') or 0),
        'unban': unban,
        'white': _nets(data.get('ip_white', []), now, False),
        'black': _nets(data.get('ip_black', []), now, True),
        'region': region if geo_ready else {},
        'rules': rules,
        'freq': freq,
        'sites': out_sites,
        'alias': alias,
    }


def preview(cfg, sites, data, name):
    """Human readable summary of what a site gets (配置预览)."""
    entry = sites.get(name) or {}
    mode = effective_mode(cfg, entry)
    lines = ['站点: %s' % name, '防火墙: %s' % ('开启' if entry.get('on') else '关闭'),
             '模式: %s%s' % (MODE_LABELS.get(mode, mode), '(继承全局)' if entry.get('mode', 'inherit') == 'inherit' else '')]
    if entry.get('on'):
        cc = entry.get('cc') or cfg['cc']
        if mode in ('observe', 'standard', 'strict'):
            lines.append('CC 防护: %d 秒内超过 %d 次请求%s' % (cc['window'], cc['limit'],
                         ', 封禁 %d 秒' % cc['ban'] if cc['ban'] and mode != 'observe' else '(只记录)'))
        else:
            lines.append('CC 防护: 宽松模式不启用')
        for rtype in R.REGEX_TYPES:
            on = [r for r in data.get(rtype, []) if r.get('on')]
            if on:
                lines.append('%s规则: %d 条(拦截 %d, 记录 %d)' % (R.TYPES[rtype][0], len(on),
                             sum(1 for r in on if r['mode'] == 'block'), sum(1 for r in on if r['mode'] == 'log')))
        if entry.get('exempt'):
            lines.append('豁免路径: ' + ', '.join(entry['exempt']))
        if mode == 'strict':
            lines.append('严格模式: 拦截空 User-Agent 和非常用请求方法')
        if mode == 'observe':
            lines.append('仅观察: 所有命中只记录, 不拦截')
    return '\n'.join(lines)
