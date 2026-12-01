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
