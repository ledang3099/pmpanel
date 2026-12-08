# coding:utf-8
"""Alert channels (WeCom, DingTalk, webhook, panel e-mail / Telegram) and status pushes."""
import base64
import hashlib
import hmac
import http.client
import ipaddress
import json
import re
import socket
import ssl
import time
import urllib.parse

from . import store

LEVELS = ('info', 'warn', 'high', 'critical')
EVENTS = ('attack', 'malware', 'rollback', 'digest', 'status', 'deter')
CHANNEL_TYPES = ('wecom', 'dingtalk', 'webhook', 'email', 'telegram')
SECRET_KEYS = ('url', 'secret')
HHMM = re.compile(r'^([01]\d|2[0-3]):[0-5]\d$')

DEFAULT = {
    'channels': [],
    'min_level': 'warn',
    'cooldown': 300,
    'silence': {'enable': False, 'start': '23:00', 'end': '07:00'},
    'attack_peak': 100,
    'push': {'status_on': False, 'status_hours': 6, 'deter_on': False, 'deter_min': 5, 'deter_gap': 60,
             'format': 'markdown'},
}


class AlertError(ValueError):
    pass


def load_config():
    cfg = json.loads(json.dumps(DEFAULT))
    data = store.read_json('alerts.json') or {}
    for k in DEFAULT:
        if k in data:
            cfg[k] = data[k]
    return cfg


def save_config(cfg):
    store.write_json('alerts.json', cfg)


def mask(cfg):
    """Copy for the browser with secrets hidden."""
    out = json.loads(json.dumps(cfg))
    for ch in out['channels']:
        for key in SECRET_KEYS:
            if ch.get(key):
                ch[key] = '***'
    return out


def _bool(v):
    return v in (True, 1, '1', 'true', 'on')


def _global(ip):
    addr = ipaddress.ip_address(ip.split('%', 1)[0])
    if addr.version == 6 and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    return addr.is_global


def resolve_public(host, port=443):
    """Resolve once and return the addresses, all of which must be public."""
    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except socket.gaierror:
        raise AlertError('无法解析 Webhook 域名: %s' % host)
    addrs = []
    for info in infos:
        ip = info[4][0]
        if not _global(ip):
            raise AlertError('Webhook 地址指向内网或保留地址, 已拒绝')
        if ip not in addrs:
            addrs.append(ip)
    if not addrs:
        raise AlertError('无法解析 Webhook 域名: %s' % host)
    return addrs


def check_url(url, resolve=True):
    """Webhook URLs must be https and point to public addresses (no SSRF into the LAN)."""
    url = str(url or '').strip()
    p = urllib.parse.urlsplit(url)
    if p.scheme != 'https' or not p.hostname or len(url) > 500 or p.username or p.password:
        raise AlertError('Webhook 地址必须是 https:// 开头的公网地址')
    if resolve:
        resolve_public(p.hostname, p.port or 443)
    return url


def update_config(old, raw):
    """raw: full config from the page; '***' keeps the stored secret."""
    cfg = json.loads(json.dumps(DEFAULT))
    if raw.get('min_level') in LEVELS:
        cfg['min_level'] = raw['min_level']
    try:
        cfg['cooldown'] = max(0, min(86400, int(raw.get('cooldown', old.get('cooldown', 300)))))
        cfg['attack_peak'] = max(10, min(1000000, int(raw.get('attack_peak', old.get('attack_peak', 100)))))
    except (TypeError, ValueError):
        raise AlertError('冷却时间和峰值阈值必须是整数')
    s = raw.get('silence') or {}
    if s.get('start') and not HHMM.match(s['start']) or s.get('end') and not HHMM.match(s['end']):
        raise AlertError('免打扰时间格式为 HH:MM')
    cfg['silence'] = {'enable': _bool(s.get('enable')), 'start': s.get('start') or '23:00', 'end': s.get('end') or '07:00'}
    p = raw.get('push') or {}
    try:
        cfg['push'] = {'status_on': _bool(p.get('status_on')),
                       'status_hours': max(1, min(168, int(p.get('status_hours', 6)))),
                       'deter_on': _bool(p.get('deter_on')),
                       'deter_min': max(1, min(100000, int(p.get('deter_min', 5)))),
                       'deter_gap': max(10, min(10080, int(p.get('deter_gap', 60)))),
                       'format': 'text' if p.get('format') == 'text' else 'markdown'}
    except (TypeError, ValueError):
        raise AlertError('推送设置必须是整数')
    old_channels = old.get('channels') or []
    channels = raw.get('channels') or []
    if not isinstance(channels, list) or len(channels) > 10:
        raise AlertError('最多 10 个告警渠道')
    for i, ch in enumerate(channels):
        if not isinstance(ch, dict) or ch.get('type') not in CHANNEL_TYPES:
            raise AlertError('第 %d 个渠道类型不正确' % (i + 1))
        prev = old_channels[i] if i < len(old_channels) and old_channels[i].get('type') == ch['type'] else {}
        item = {'type': ch['type'], 'name': str(ch.get('name') or ch['type'])[:40], 'enable': _bool(ch.get('enable')),
                'min_level': ch.get('min_level') if ch.get('min_level') in LEVELS else 'warn',
                'events': [e for e in (ch.get('events') or list(EVENTS)) if e in EVENTS]}
        if ch['type'] in ('wecom', 'dingtalk', 'webhook'):
            url = prev.get('url', '') if ch.get('url') == '***' else ch.get('url')
            item['url'] = check_url(url, resolve=False)
            if ch['type'] == 'wecom' and not item['url'].startswith('https://qyapi.weixin.qq.com/'):
                raise AlertError('企业微信机器人地址应以 https://qyapi.weixin.qq.com/ 开头')
            if ch['type'] == 'dingtalk' and not item['url'].startswith('https://oapi.dingtalk.com/'):
                raise AlertError('钉钉机器人地址应以 https://oapi.dingtalk.com/ 开头')
        if ch['type'] == 'dingtalk':
            secret = prev.get('secret', '') if ch.get('secret') == '***' else str(ch.get('secret') or '')
            if secret and not re.match(r'^[A-Za-z0-9]{8,128}$', secret):
                raise AlertError('钉钉加签密钥格式不正确')
            item['secret'] = secret
        cfg['channels'].append(item)
    return cfg


def dingtalk_url(url, secret, now_ms=None):
    if not secret:
        return url
    ts = str(int(now_ms if now_ms is not None else time.time() * 1000))
    sign = base64.b64encode(hmac.new(secret.encode(), ('%s\n%s' % (ts, secret)).encode(), hashlib.sha256).digest())
    return url + ('&' if '?' in url else '?') + 'timestamp=%s&sign=%s' % (ts, urllib.parse.quote_plus(sign))


class PinnedHTTPSConnection(http.client.HTTPSConnection):
    """Connects to an address that was already checked, while TLS still uses
    the host name (SNI and certificate verification), so a second DNS answer
    cannot point the request somewhere else."""

    def __init__(self, host, ip, port=443, timeout=10, context=None):
        super().__init__(host, port, timeout=timeout, context=context or ssl.create_default_context())
        self._pinned_ip = ip

    def connect(self):
        sock = socket.create_connection((self._pinned_ip, self.port), self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


def http_post(url, payload, timeout=10, connection=PinnedHTTPSConnection):
    url = check_url(url, resolve=False)
    p = urllib.parse.urlsplit(url)
    port = p.port or 443
    addrs = resolve_public(p.hostname, port)
    path = (p.path or '/') + ('?' + p.query if p.query else '')
    body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    last = None
    for ip in addrs[:4]:
        conn = connection(p.hostname, ip, port, timeout=timeout)
        try:
            conn.request('POST', path, body=body, headers={'Content-Type': 'application/json',
                                                           'User-Agent': 'pmpanel-waf'})
            resp = conn.getresponse()
            status = resp.status
            text = resp.read(4096).decode('utf-8', 'replace')
        except OSError as e:
            last = e
            continue
        finally:
            conn.close()
        # redirects are not followed: they could lead the request into the LAN
        if status >= 300:
            return False, 'HTTP %d' % status
        try:
            data = json.loads(text)
        except ValueError:
            return True, text[:200]
        if not isinstance(data, dict):
            return True, 'ok'
        code = data.get('errcode', 0)
        return code in (0, '0'), data.get('errmsg', 'ok')
    raise AlertError('Webhook 连接失败: %s' % last)


def to_text(body):
    return re.sub(r'[*#`>]', '', body)


def send(ch, title, body, level='warn', fmt='markdown', post=http_post, panel=None):
    kind = ch['type']
    if kind == 'wecom':
        if fmt == 'markdown':
            payload = {'msgtype': 'markdown', 'markdown': {'content': ('### %s\n%s' % (title, body))[:3800]}}
        else:
            payload = {'msgtype': 'text', 'text': {'content': ('%s\n%s' % (title, to_text(body)))[:1800]}}
        return post(ch['url'], payload)
    if kind == 'dingtalk':
        url = dingtalk_url(ch['url'], ch.get('secret'))
        if fmt == 'markdown':
            payload = {'msgtype': 'markdown', 'markdown': {'title': title[:60], 'text': ('### %s\n%s' % (title, body))[:3800]}}
        else:
            payload = {'msgtype': 'text', 'text': {'content': ('%s\n%s' % (title, to_text(body)))[:1800]}}
        return post(url, payload)
    if kind == 'webhook':
        return post(ch['url'], {'title': title, 'level': level, 'body': body, 'time': int(time.time())})
    if kind in ('email', 'telegram'):
        if not panel:
            return False, '面板通知不可用'
        return panel(kind, title, to_text(body))
    return False, 'unknown channel'


def in_silence(cfg, now=None):
    s = cfg.get('silence') or {}
    if not s.get('enable'):
        return False
    t = time.strftime('%H:%M', time.localtime(now or time.time()))
    start, end = s.get('start', '23:00'), s.get('end', '07:00')
    return start <= t < end if start <= end else (t >= start or t < end)


def dispatch(cfg, title, body, level='warn', event='attack', force=False, post=http_post, panel=None,
             conn=None, now=None, only=None):
    """Send to matching channels; records history. Returns list of (channel, ok, msg)."""
    now = int(now or time.time())
    own = conn is None
    conn = conn or store.db()
    results = []
    try:
        if not force:
            if LEVELS.index(level) < LEVELS.index(cfg.get('min_level', 'warn')) and event not in ('status', 'deter', 'digest'):
                return results
            if in_silence(cfg, now) and level != 'critical':
                return results
            key = re.sub(r'\d+', '#', title)[:120]
            last = store.kv_get(conn, 'alert_last', {}) or {}
            if now - int(last.get(key, 0)) < int(cfg.get('cooldown', 300)):
                return results
            last[key] = now
            last = {k: v for k, v in last.items() if now - v < 86400}
            with conn:
                store.kv_set(conn, 'alert_last', last)
        fmt = (cfg.get('push') or {}).get('format', 'markdown')
        for i, ch in enumerate(cfg.get('channels') or []):
            if only is not None and i != only:
                continue
            if only is None and not ch.get('enable'):
                continue
            if not force:
                if not ch.get('enable') or event not in (ch.get('events') or EVENTS):
                    continue
                if LEVELS.index(level) < LEVELS.index(ch.get('min_level', 'warn')) and event not in ('status', 'deter'):
                    continue
            try:
                ok, msg = send(ch, title, body, level, fmt, post, panel)
            except Exception as e:
                ok, msg = False, str(e)[:200]
            results.append((ch.get('name') or ch['type'], ok, msg))
            with conn:
                conn.execute('INSERT INTO alerts(time, channel, level, title, ok, msg) VALUES(?,?,?,?,?,?)',
                             (now, ('push:' + event if event in ('status', 'deter') else ch.get('name') or ch['type'])[:40],
                              level, title[:200], 1 if ok else 0, str(msg)[:200]))
    finally:
        if own:
            conn.close()
    return results


def history(page=1, limit=20, conn=None):
    own = conn is None
    conn = conn or store.db()
    total = conn.execute('SELECT COUNT(*) FROM alerts').fetchone()[0]
    rows = [dict(r) for r in conn.execute('SELECT * FROM alerts ORDER BY id DESC LIMIT ? OFFSET ?',
                                          (max(1, min(int(limit), 100)), (max(1, int(page)) - 1) * int(limit)))]
    if own:
        conn.close()
    return {'list': rows, 'count': total}


# ------------------------------------------------------------ message bodies

TYPE_NAMES = {'ip_black': 'IP 黑名单', 'region': '地区', 'cc': 'CC 攻击', 'rate': '限速', 'freq': 'URI 限速',
              'url': 'URL', 'args': '参数', 'ua': 'User-Agent', 'referer': 'Referer', 'sqli': 'SQL 注入',
              'xss': 'XSS', 'upload': '恶意上传', 'trojan': '木马/WebShell', 'scan': '扫描探测', 'bot': '爬虫'}


def status_body(summary, fmt='markdown'):
    b = '**' if fmt == 'markdown' else ''
    lines = [
        '- 防火墙: %s%s%s(%s)' % (b, '运行中' if summary['on'] else '已关闭', b, summary['mode']),
        '- 防护站点: %d 个' % summary['sites'],
        '- 今日拦截: %s%d%s 次, 来源 IP %d 个' % (b, summary['block'], b, summary['ips']),
        '- 黑名单 %d 条 / 白名单 %d 条, 启用规则 %d 条' % (summary['black'], summary['white'], summary['rules']),
        '- 7 天误报率: %.1f%%' % summary['fp_rate'],
        '- 待确认规则: %d 条, 待处理可疑文件: %d 个' % (summary['pending'], summary['malware']),
    ]
    if summary.get('types'):
        lines.append('- 攻击类型: ' + ', '.join('%s %d' % (TYPE_NAMES.get(t['name'], t['name']), t['n'])
                                              for t in summary['types'][:5]))
    return '\n'.join(lines)


def deter_body(summary, fmt='markdown'):
    lines = ['今日已拦截 %d 次攻击, 来源 IP %d 个。' % (summary['block'], summary['ips'])]
    for ip in summary.get('top_ips', [])[:8]:
        lines.append('- %s %s: %d 次' % (ip['name'], ip.get('country') or '', ip['n']))
    if summary.get('types'):
        lines.append('主要类型: ' + ', '.join(TYPE_NAMES.get(t['name'], t['name']) for t in summary['types'][:5]))
    lines.append('所有攻击请求均已记录。')
    return '\n'.join(lines)
