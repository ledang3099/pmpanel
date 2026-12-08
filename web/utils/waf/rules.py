# coding:utf-8
"""Rule library of the website firewall: validation, defaults and CRUD.

The default rule set is written for pmpanel. Patterns use the common subset
of Python ``re`` and PCRE, so a pattern accepted here also compiles in
OpenResty (``ngx.re``, options ``ijo``).
"""
import ipaddress
import re
import secrets
import time

from . import store

# type: (label, kind, allowed modes, target description)
TYPES = {
    'ip_white': ('IP 白名单', 'ip', ('allow',), '客户端 IP'),
    'ip_black': ('IP 黑名单', 'ip', ('block', 'log'), '客户端 IP'),
    'region': ('地区', 'region', ('block', 'log'), '客户端 IP 所属国家/地区'),
    'port': ('端口', 'port', ('block', 'log'), '系统防火墙(入站端口)'),
    'url': ('URL', 'regex', ('block', 'log'), '完整请求 URI(含查询串, 已解码)'),
    'args': ('参数', 'regex', ('block', 'log'), 'GET/POST 参数值'),
    'ua': ('User-Agent', 'regex', ('block', 'log'), 'User-Agent'),
    'referer': ('Referer', 'regex', ('block', 'log'), 'Referer'),
    'sqli': ('SQL 注入', 'regex', ('block', 'log'), 'URI 与参数值'),
    'xss': ('XSS', 'regex', ('block', 'log'), 'URI 与参数值'),
    'upload': ('上传', 'regex', ('block', 'log'), '上传文件名'),
    'trojan': ('木马/WebShell', 'regex', ('block', 'log'), 'URI 与参数值'),
    'scan': ('扫描探测', 'regex', ('block', 'log'), '请求路径'),
    'bot': ('爬虫', 'regex', ('block', 'log'), 'User-Agent'),
    'freq': ('URI 限速', 'regex', ('block', 'log'), '请求路径(超过速率返回 429)'),
}
REGEX_TYPES = tuple(k for k, v in TYPES.items() if v[1] == 'regex')
LEVELS = ('low', 'medium', 'high', 'critical')
SOURCES = ('default', 'user', 'learn', 'scan', 'import', 'cc')
MAX_PATTERN = 400
MAX_RULES = 20000
RATE_RE = re.compile(r'^([1-9]\d{0,4})r/([sm])$')
PORT_RE = re.compile(r'^(\d{1,5})(?:-(\d{1,5}))?/(TCP|UDP|ALL)$')
REGION_RE = re.compile(r'^[A-Z]{2}$')


def _d(rtype, n, name, pattern, level='high', mode='block', on=True, note='', **extra):
    rule = {'id': 'd_%s_%02d' % (rtype, n), 'name': name, 'pattern': pattern, 'level': level, 'mode': mode,
            'on': on, 'note': note, 'source': 'default', 'ctime': 0, 'expire_at': 0}
    rule.update(extra)
    return rule


def defaults():
    return {
        'ip_white': [_d('ip_white', 1, '本机 IPv4', '127.0.0.1', 'low', 'allow'),
                     _d('ip_white', 2, '本机 IPv6', '::1', 'low', 'allow')],
        'ip_black': [], 'region': [],
        'port': [_d('port', 1, 'MySQL 公网访问', '3306/TCP', 'medium', on=False, note='启用端口规则下发后生效'),
                 _d('port', 2, 'Redis 公网访问', '6379/TCP', 'high', on=False),
                 _d('port', 3, 'MongoDB 公网访问', '27017/TCP', 'high', on=False)],
        'url': [_d('url', 1, '版本库目录', r'/\.(?:git|svn|hg|bzr)(?:/|$)'),
                _d('url', 2, '目录穿越', r'(?:\.\.[/\\]|%2e%2e(?:[/\\]|%2f|%5c))'),
                _d('url', 3, '系统敏感文件', r'(?:/etc/(?:passwd|shadow|group)\b|[a-z]:\\windows\\|/proc/self/environ)'),
                _d('url', 4, '数据库管理器探测', r'/(?:phpmyadmin|myadmin|pma|adminer)(?:/|\.php|$)', 'low', 'log'),
                _d('url', 5, 'XML-RPC 接口', r'/xmlrpc\.php', 'medium', 'log')],
        'args': [_d('args', 1, 'PHP 伪协议', r'^(?:php|phar|zip|data|expect|glob)://', 'high'),
                 _d('args', 2, '远程文件包含', r'^(?:https?|ftp)://[^/]+/.*\.(?:txt|php|jpg|gif)\?$', 'medium', 'log')],
        'ua': [_d('ua', 1, '渗透测试工具', r'\b(?:sqlmap|nikto|nessus|acunetix|netsparker|wpscan|dirbuster|dirsearch|gobuster|feroxbuster|ffuf|nuclei|w3af|arachni|openvas)\b'),
               _d('ua', 2, '端口/口令扫描器', r'\b(?:masscan|zgrab|nmap|hydra|medusa)\b'),
               _d('ua', 3, '脚本客户端', r'^(?:python-requests|python-urllib|go-http-client|libwww-perl|curl|wget)\b', 'low', 'log')],
        'referer': [_d('referer', 1, '垃圾来源关键词', r'\b(?:casino|viagra|cialis|porn|bet365)\b', 'low', 'log')],
        'sqli': [_d('sqli', 1, 'UNION 查询', r'\bunion\b[\s/*()+]+(?:all[\s/*()+]+|distinct[\s/*()+]+)?select\b'),
                 _d('sqli', 2, '时间盲注函数', r'\b(?:sleep|benchmark|pg_sleep)\s*\(\s*\d|\bwaitfor\s+delay\s'),
                 _d('sqli', 3, '系统表访问', r'\b(?:information_schema|mysql\.user|pg_catalog|sysobjects)\b'),
                 _d('sqli', 4, '恒真条件', r'[\'"]\s*(?:or|and|\|\||&&)\s*[\'"]?\d+[\'"]?\s*(?:=|<|>|like)\s*[\'"]?\d+'),
                 _d('sqli', 5, '堆叠语句', r';\s*(?:drop|truncate|alter|create|delete|update|insert)\s+(?:table|database|from|into)?\b'),
                 _d('sqli', 6, '文件读写函数', r'\b(?:load_file\s*\(|into\s+(?:out|dump)file\b)')],
        'xss': [_d('xss', 1, 'script 标签', r'<\s*/?\s*script\b'),
                _d('xss', 2, '事件属性', r'<[^>]*\bon(?:error|load|mouseover|focus|click|animationstart|toggle|pointerover)\s*='),
                _d('xss', 3, '脚本伪协议', r'(?:java|vb)script\s*:'),
                _d('xss', 4, '危险标签', r'<\s*(?:iframe|frame|object|embed|svg|math|base)\b', 'medium')],
        'upload': [_d('upload', 1, '可执行脚本上传', r'\.(?:php\d?|phtml|phar|pht|jspx?|aspx?|asa|cer|ashx|cgi|pl)$'),
                   _d('upload', 2, '服务器配置文件', r'^\.(?:htaccess|user\.ini)$'),
                   _d('upload', 3, '双扩展名', r'\.(?:php\d?|phtml|jsp|asp)\.[a-z0-9]{2,5}$', 'medium', 'log')],
        'trojan': [_d('trojan', 1, '编码执行', r'\b(?:eval|assert)\s*\(\s*(?:base64_decode|gzinflate|gzuncompress|str_rot13|\$_(?:get|post|request|cookie))', 'critical'),
                   _d('trojan', 2, '命令执行函数', r'\b(?:system|passthru|shell_exec|proc_open|popen|pcntl_exec)\s*\(', 'high'),
                   _d('trojan', 3, '常见木马文件名', r'/(?:c99|r57|wso|b374k|alfa|webshell|cmd)\.(?:php|jsp|asp|aspx)$', 'critical')],
        'scan': [_d('scan', 1, '敏感配置文件', r'/(?:\.env(?:\.\w+)?|\.aws/credentials|\.ssh/|\.bash_history|\.htpasswd|\.DS_Store|web\.config|wp-config\.php\.\w+)$'),
                 _d('scan', 2, '备份文件', r'\.(?:bak|old|orig|swp|save|sql|dump)$', 'medium'),
                 _d('scan', 3, '管理后台探测', r'/(?:manager/html|actuator(?:/|$)|jenkins/|solr/admin|wp-admin/install\.php)', 'low', 'log')],
        'bot': [_d('bot', 1, '整站下载工具', r'\b(?:httrack|webcopier|webzip|offline explorer|teleport ?pro)\b', 'medium'),
                _d('bot', 2, 'SEO 爬虫', r'\b(?:ahrefsbot|semrushbot|mj12bot|dotbot|blexbot|dataforseobot|petalbot|serpstatbot)\b', 'low', 'log')],
        'freq': [_d('freq', 1, '登录接口防爆破', r'/(?:wp-login\.php|login|signin|admin/login|user/login)(?:\.php)?$', 'high',
                    rate='20r/m', burst=10)],
    }


class RuleError(ValueError):
    pass


def _text(value, size, field, allow_empty=True):
    value = '' if value is None else str(value).strip()
    if not value and not allow_empty:
        raise RuleError('%s不能为空' % field)
    if len(value) > size or any(ord(c) < 32 for c in value):
        raise RuleError('%s过长或包含控制字符' % field)
    return value


def ip_networks(value):
    """IP, CIDR or range a-b → list of normalized network strings."""
    value = str(value).strip()
    if not value or len(value) > 90 or '%' in value:
        raise RuleError('IP 格式不正确: %s' % value[:90])
    try:
        if '-' in value:
            first, last = (ipaddress.ip_address(x.strip()) for x in value.split('-', 1))
            if first.version != last.version or first > last:
                raise RuleError('IP 范围不正确: %s' % value)
            nets = list(ipaddress.summarize_address_range(first, last))
            if len(nets) > 64:
                raise RuleError('IP 范围过于零散, 请拆分或改用网段: %s' % value)
        else:
            nets = [ipaddress.ip_network(value, strict=False)]
    except ValueError:
        raise RuleError('IP 格式不正确: %s' % value)
    out = []
    for net in nets:
        if net.version == 4 and net.prefixlen < 8 or net.version == 6 and net.prefixlen < 16:
            raise RuleError('网段过大: %s' % net)
        out.append(str(net.network_address) if net.num_addresses == 1 else str(net))
    return out


def check_regex(pattern):
    pattern = _text(pattern, MAX_PATTERN, '规则内容', False)
    if '\\Z' in pattern or '(?P=' in pattern or '\\N{' in pattern:
        raise RuleError('规则使用了 OpenResty 不支持的写法')
    try:
        re.compile(pattern, re.I)
    except re.error as e:
        raise RuleError('正则表达式错误: %s' % e)
    if re.compile(pattern, re.I).search('') is not None:
        raise RuleError('正则会匹配空字符串, 将拦截所有请求')
    return pattern


def check_port(pattern):
    m = PORT_RE.match(str(pattern).strip().upper())
    if not m:
        raise RuleError('端口规则格式: 端口/TCP、端口/UDP、端口/ALL, 或 起始-结束/TCP')
    lo, hi = int(m.group(1)), int(m.group(2) or m.group(1))
    if not 1 <= lo <= hi <= 65535 or hi - lo > 1000:
        raise RuleError('端口范围不正确(最多 1000 个端口)')
    return '%s/%s' % (lo if lo == hi else '%d-%d' % (lo, hi), m.group(3))


def normalize(rtype, raw, old=None, now=None):
    """Validate one rule. ``raw`` is a dict of user supplied fields."""
    if rtype not in TYPES:
        raise RuleError('规则类型不正确')
    label, kind, modes, _ = TYPES[rtype]
    now = int(now or time.time())
    rule = dict(old or {})
    if not old:
        rule.update({'id': 'u' + secrets.token_hex(6), 'source': 'user', 'ctime': now, 'expire_at': 0,
                     'level': 'medium', 'mode': modes[0], 'on': True, 'name': '', 'note': ''})
    if 'source' in raw and raw['source'] in SOURCES and not old:
        rule['source'] = raw['source']
    if 'pattern' in raw:
        pattern = raw['pattern']
        if kind == 'ip':
            nets = ip_networks(pattern)
            rule['pattern'] = str(pattern).strip()
            rule['nets'] = nets
        elif kind == 'region':
            pattern = str(pattern).strip().upper()
            if not REGION_RE.match(pattern):
                raise RuleError('地区请填写两位国家/地区代码, 如 CN、US')
            rule['pattern'] = pattern
        elif kind == 'port':
            rule['pattern'] = check_port(pattern)
        else:
            rule['pattern'] = check_regex(pattern)
    if 'pattern' not in rule:
        raise RuleError('规则内容不能为空')
    if 'name' in raw:
        rule['name'] = _text(raw['name'], 64, '名称')
    if not rule.get('name'):
        rule['name'] = rule['pattern'][:40]
    if 'note' in raw:
        rule['note'] = _text(raw['note'], 200, '备注')
    if 'level' in raw:
        if raw['level'] not in LEVELS:
            raise RuleError('级别不正确')
        rule['level'] = raw['level']
    if 'mode' in raw:
        if raw['mode'] not in modes:
            raise RuleError('处理方式不正确')
        rule['mode'] = raw['mode']
    if 'on' in raw:
        rule['on'] = raw['on'] in (True, 1, '1', 'true', 'on')
    if 'ttl_hours' in raw and str(raw['ttl_hours']).strip() != '':
        try:
            hours = int(str(raw['ttl_hours']).strip())
        except ValueError:
            raise RuleError('有效期必须是整数小时')
        if not 0 <= hours <= 8760:
            raise RuleError('有效期为 0(永久) 到 8760 小时')
        rule['expire_at'] = now + hours * 3600 if hours else 0
    if rtype == 'freq':
        rate = str(raw.get('rate', rule.get('rate', ''))).strip()
        if not RATE_RE.match(rate):
            raise RuleError('速率格式: 数字r/s 或 数字r/m, 如 20r/m')
        try:
            burst = int(str(raw.get('burst', rule.get('burst', 0))).strip() or 0)
        except ValueError:
            raise RuleError('突发值必须是整数')
        if not 0 <= burst <= 10000:
            raise RuleError('突发值为 0 到 10000')
        rule['rate'], rule['burst'] = rate, burst
    for key in ('hits', 'fp'):
        rule.pop(key, None)
    return rule


def load():
    data = store.read_json('rules.json')
    if not isinstance(data, dict):
        data = defaults()
    for rtype in TYPES:
        if not isinstance(data.get(rtype), list):
            data[rtype] = []
    return {k: v for k, v in data.items() if k in TYPES}


def count(data):
    return sum(len(v) for v in data.values())


def save(data):
    if count(data) > MAX_RULES:
        raise RuleError('规则总数超过 %d 条' % MAX_RULES)
    store.write_json('rules.json', data)


def find(data, rtype, rid):
    for rule in data.get(rtype, []):
        if rule.get('id') == rid:
            return rule
    return None


def _drop_whitelisted(data, rule):
    """Whitelisting an address removes the same blacklist entries."""
    nets = set(rule.get('nets') or [])
    data['ip_black'] = [r for r in data['ip_black'] if not nets.intersection(r.get('nets') or [])]


def add(data, rtype, raw, now=None):
    rule = normalize(rtype, raw, now=now)
    for other in data[rtype]:
        if other.get('pattern') == rule['pattern'] and TYPES[rtype][1] in ('ip', 'region', 'port'):
            raise RuleError('规则已存在: %s' % rule['pattern'])
    data[rtype].append(rule)
    if rtype == 'ip_white':
        _drop_whitelisted(data, rule)
    return rule


def update(data, rtype, rid, raw, now=None):
    old = find(data, rtype, rid)
    if not old:
        raise RuleError('规则不存在')
    new = normalize(rtype, raw, old=old, now=now)
    data[rtype][data[rtype].index(old)] = new
    if rtype == 'ip_white':
        _drop_whitelisted(data, new)
    return new


def matches(rule, keyword):
    keyword = (keyword or '').lower()
    return not keyword or any(keyword in str(rule.get(k, '')).lower() for k in ('pattern', 'name', 'note'))


def delete(data, rtype, ids=None, keyword=None, all_matching=False):
    if rtype not in TYPES:
        raise RuleError('规则类型不正确')
    before = len(data[rtype])
    if all_matching:
        data[rtype] = [r for r in data[rtype] if not matches(r, keyword)]
    else:
        ids = set(ids or [])
        data[rtype] = [r for r in data[rtype] if r.get('id') not in ids]
    return before - len(data[rtype])


def page(data, rtype, page=1, limit=20, keyword='', on=None, hits=None):
    if rtype not in TYPES:
        raise RuleError('规则类型不正确')
    rows = [r for r in data[rtype] if matches(r, keyword) and (on is None or bool(r.get('on')) == on)]
    rows = sorted(rows, key=lambda r: -int(r.get('ctime') or 0))
    total = len(rows)
    limit = max(1, min(int(limit), 500))
    page = max(1, int(page))
    out = []
    for r in rows[(page - 1) * limit: page * limit]:
        item = dict(r)
        if hits is not None:
            item['hits'], item['fp'] = hits.get(r['id'], (0, 0))
        out.append(item)
    return {'list': out, 'count': total, 'page': page, 'limit': limit}


def purge_expired(data, now=None):
    now = int(now or time.time())
    removed = 0
    for rtype in ('ip_black', 'ip_white'):
        before = len(data[rtype])
        data[rtype] = [r for r in data[rtype] if not r.get('expire_at') or r['expire_at'] > now]
        removed += before - len(data[rtype])
    return removed


IP_TOKEN = re.compile(r'(?:\d{1,3}\.){3}\d{1,3}(?:\s*-\s*(?:\d{1,3}\.){3}\d{1,3}|/\d{1,2})?|'
                      r'(?<![0-9A-Fa-f:])(?:[0-9A-Fa-f]{1,4}:){2,7}[0-9A-Fa-f:]{0,4}(?:/\d{1,3})?')


def extract_ips(text, whole24=False):
    """Extract IPs/CIDRs/ranges from pasted text (logs, URLs, ip:port lists)."""
    found, seen = [], set()
    for token in IP_TOKEN.findall(str(text)[:200000]):
        token = re.sub(r'\s+', '', token)
        try:
            nets = ip_networks(token)
        except RuleError:
            continue
        if whole24 and '/' not in token and '-' not in token and ':' not in token:
            token = str(ipaddress.ip_network(token + '/24', strict=False))
        if token not in seen:
            seen.add(token)
            found.append(token)
        if len(found) >= 5000:
            break
    return found


def batch_add_ips(data, rtype, text, ttl_hours=0, whole24=False, note='', now=None):
    if rtype not in ('ip_black', 'ip_white'):
        raise RuleError('只能批量添加 IP 名单')
    existing = {r['pattern'] for r in data[rtype]}
    added, skipped = [], 0
    for token in extract_ips(text, whole24):
        if token in existing:
            skipped += 1
            continue
        raw = {'pattern': token, 'note': note, 'ttl_hours': ttl_hours,
               'mode': 'allow' if rtype == 'ip_white' else 'block', 'level': 'medium'}
        rule = add(data, rtype, raw, now=now)
        existing.add(token)
        added.append(rule)
    return added, skipped


def ip_in(rule, ip):
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if addr.version == 6 and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    for net in rule.get('nets') or []:
        n = ipaddress.ip_network(net, strict=False)
        if n.version == addr.version and addr in n:
            return True
    return False


def test(data, req, now=None):
    """Evaluate a sample request against the rule library (rule tester)."""
    from urllib.parse import unquote_plus, urlsplit, parse_qsl
    now = int(now or time.time())
    ip = str(req.get('ip') or '').strip()
    uri = str(req.get('uri') or '/')[:4096]
    ua = str(req.get('ua') or '')[:1024]
    referer = str(req.get('referer') or '')[:1024]
    filename = str(req.get('filename') or '')[:255]
    parts = urlsplit(uri)
    path = unquote_plus(parts.path) or '/'
    args = [unquote_plus(v) for _, v in parse_qsl(parts.query, keep_blank_values=True)]
    args += [unquote_plus(v) for _, v in parse_qsl(str(req.get('body') or '')[:65536], keep_blank_values=True)]
    targets = {
        'url': [unquote_plus(uri)], 'args': args, 'ua': [ua], 'referer': [referer],
        'sqli': [unquote_plus(uri)] + args, 'xss': [unquote_plus(uri)] + args, 'trojan': [path] + args,
        'upload': [filename] if filename else [], 'scan': [path], 'bot': [ua], 'freq': [path],
    }
    hits = []
    live = lambda r: r.get('on') and (not r.get('expire_at') or r['expire_at'] > now)
    if ip:
        for r in data['ip_white']:
            if live(r) and ip_in(r, ip):
                return [{'type': 'ip_white', 'id': r['id'], 'name': r['name'], 'mode': 'allow', 'matched': ip}]
        for r in data['ip_black']:
            if live(r) and ip_in(r, ip):
                hits.append({'type': 'ip_black', 'id': r['id'], 'name': r['name'], 'mode': r['mode'], 'matched': ip})
    for rtype in REGEX_TYPES:
        for r in data[rtype]:
            if not live(r):
                continue
            rx = re.compile(r['pattern'], re.I)
            for value in targets[rtype]:
                m = rx.search(value or '')
                if m:
                    hits.append({'type': rtype, 'id': r['id'], 'name': r['name'], 'mode': r['mode'],
                                 'matched': m.group(0)[:120]})
                    break
    return hits
