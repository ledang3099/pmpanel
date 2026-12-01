# coding:utf-8

# ---------------------------------------------------------------------------------
# PM-Linux面板
# ---------------------------------------------------------------------------------
# Licensed under the Apache License 2.0. See LICENSE and NOTICE.
# ---------------------------------------------------------------------------------

# 面板授权 IP: 设置后只有列表中的 IP/网段可以访问面板(参考 aaPanel 的"授权IP")。
# - 列表为空表示不限制
# - 本机(127.0.0.1、::1)始终放行, 便于在服务器上用 pm 命令和本地脚本管理
# - 误把自己挡在外面时, 在服务器终端执行 `pm 30` 清除限制

import ipaddress
import re
import time

OPTION = 'panel_auth_ip'
MAX_ITEMS = 100
_CACHE = {'at': 0.0, 'raw': None, 'nets': []}
_CACHE_SECONDS = 3


def parse(text):
    '''把用户输入(每行一个, 也可用逗号或空格分隔)解析为规范化的 IP/网段列表。
    返回 (list, error); error 为 None 表示成功。'''
    items = [x for x in re.split(r'[\s,;，；]+', str(text or '')) if x]
    result = []
    for item in items:
        try:
            net = ipaddress.ip_network(item, strict=False)
        except ValueError:
            return None, 'IP 格式不正确: %s(示例: 1.2.3.4、10.0.0.0/24、2001:db8::/64)' % item[:60]
        text_net = str(net.network_address) if net.num_addresses == 1 else str(net)
        if text_net not in result:
            result.append(text_net)
    if len(result) > MAX_ITEMS:
        return None, '最多只能设置 %d 个 IP 或网段' % MAX_ITEMS
    return result, None


def networks(items):
    nets = []
    for item in items:
        try:
            nets.append(ipaddress.ip_network(item, strict=False))
        except ValueError:
            continue
    return nets


def normalizeIp(ip):
    ip = str(ip or '').strip()
    if ip.startswith('::ffff:'):
        ip = ip[7:]
    return ip


def isLoopback(ip):
    try:
        return ipaddress.ip_address(normalizeIp(ip)).is_loopback
    except ValueError:
        return False


def isAllowed(ip, nets):
    '''nets 为空表示不限制'''
    if not nets:
        return True
    try:
        addr = ipaddress.ip_address(normalizeIp(ip))
    except ValueError:
        return False
    if addr.is_loopback:
        return True
    return any(addr.version == n.version and addr in n for n in nets)


def load(get_option):
    '''读取配置(短时间缓存, 避免每个请求都查库); get_option 为 thisdb.getOption'''
    now = time.time()
    if now - _CACHE['at'] < _CACHE_SECONDS:
        return _CACHE['nets']
    raw = get_option(OPTION, default='') or ''
    if raw != _CACHE['raw']:
        _CACHE['raw'] = raw
        _CACHE['nets'] = networks([x for x in raw.split(',') if x])
    _CACHE['at'] = now
    return _CACHE['nets']


def clearCache():
    _CACHE['at'] = 0.0
    _CACHE['raw'] = None
    _PROXY_CACHE['at'] = 0.0
    _PROXY_CACHE['raw'] = None


# ------------------------------- 可信代理模式 ---------------------------------
# 面板经本机(或指定)反向代理访问时, 所有请求的 remote_addr 都是代理地址(如 127.0.0.1),
# 授权 IP 和登录失败计数都会失效。开启后, 只有来自可信代理的请求才读取 X-Forwarded-For /
# X-Real-IP 得到访问者真实 IP; 其他来源的请求忽略这两个头, 防止伪造。
# 反向代理需设置: proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
#                 proxy_set_header X-Real-IP $remote_addr;

PROXY_OPTION = 'panel_trusted_proxy'
DEFAULT_PROXIES = ['127.0.0.1', '::1']
_PROXY_CACHE = {'at': 0.0, 'raw': None, 'nets': []}


def checkProxies(items):
    '''可信代理范围过大(如 0.0.0.0/0)时任何人都能伪造 X-Forwarded-For, 拒绝保存。
    返回错误信息, 合法时返回 None'''
    for net in networks(items):
        if net.prefixlen < (8 if net.version == 4 else 32):
            return '可信代理范围过大: %s。请只填写反向代理服务器的地址或较小的内网网段' % net
    return None


def proxyConfig(raw):
    '''配置以 JSON 保存: {"open": bool, "proxies": [...]}; 返回 (open, proxies)'''
    import json
    try:
        data = json.loads(raw) if raw else {}
    except ValueError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    proxies = data.get('proxies')
    if not isinstance(proxies, list) or not proxies:
        proxies = list(DEFAULT_PROXIES)
    return bool(data.get('open')), [str(x) for x in proxies]


def loadProxy(get_option):
    '''返回可信代理网段列表; 未开启可信代理模式时返回空列表'''
    now = time.time()
    if now - _PROXY_CACHE['at'] < _CACHE_SECONDS:
        return _PROXY_CACHE['nets']
    raw = get_option(PROXY_OPTION, default='') or ''
    if raw != _PROXY_CACHE['raw']:
        _PROXY_CACHE['raw'] = raw
        is_open, proxies = proxyConfig(raw)
        _PROXY_CACHE['nets'] = networks(proxies) if is_open else []
    _PROXY_CACHE['at'] = now
    return _PROXY_CACHE['nets']


def _inNets(ip, nets):
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return any(addr.version == n.version and addr in n for n in nets)


def resolveClientIp(remote_addr, forwarded_for='', real_ip='', proxy_nets=None):
    '''计算访问者真实 IP。
    - 未开启可信代理, 或请求不是来自可信代理: 直接使用 remote_addr
    - 来自可信代理: 从 X-Forwarded-For 最右边开始跳过可信代理, 取第一个不可信地址
      (最右边的地址由离面板最近的代理写入, 不能被访问者伪造); 没有该头时用 X-Real-IP
    - 头里的地址不合法时返回空字符串, 授权 IP 检查会按"不允许"处理'''
    remote = normalizeIp(remote_addr)
    if not proxy_nets or not _inNets(remote, proxy_nets):
        return remote
    chain = [normalizeIp(x) for x in str(forwarded_for or '').split(',') if x.strip()]
    for ip in reversed(chain):
        try:
            ipaddress.ip_address(ip)
        except ValueError:
            return ''
        if not _inNets(ip, proxy_nets):
            return ip
    real = normalizeIp(real_ip)
    if real:
        try:
            ipaddress.ip_address(real)
        except ValueError:
            return ''
        if not _inNets(real, proxy_nets):
            return real
    return remote
