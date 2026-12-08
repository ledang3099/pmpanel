# coding:utf-8
"""Port rules applied to the system firewall (ufw / firewalld / iptables).

Rules are only pushed when "端口规则下发" is enabled. Applied rules are
recorded in ports_applied.json so that removed rules are taken back out.
Ports needed to manage the server are never blocked.
"""
import re
import shutil
import subprocess

from . import store

ALWAYS_PROTECTED = {22, 80, 443}
COMMENT = 'pm_waf'


def _run(cmd, timeout=30):
    try:
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=timeout)
        return p.returncode, p.stdout
    except FileNotFoundError:
        return 127, cmd[0] + ': not found'
    except subprocess.TimeoutExpired:
        return 124, 'timeout'


def backend():
    if shutil.which('firewall-cmd') and _run(['firewall-cmd', '--state'])[0] == 0:
        return 'firewalld'
    if shutil.which('ufw'):
        code, out = _run(['ufw', 'status'])
        if code == 0 and 'Status: active' in out:
            return 'ufw'
    if shutil.which('iptables'):
        return 'iptables'
    return ''


def protected_ports(*extra):
    """22/80/443 plus any extra ports (ints or iterables of ints): never blocked."""
    ports = set(ALWAYS_PROTECTED)
    stack = list(extra)
    while stack:
        p = stack.pop()
        if isinstance(p, (set, list, tuple, frozenset)):
            stack.extend(p)
            continue
        try:
            p = int(p)
        except (TypeError, ValueError):
            continue
        if 0 < p < 65536:
            ports.add(p)
    return ports


def expand(pattern):
    """'3306/TCP' → (lo, hi, ['tcp'])"""
    m = re.match(r'^(\d{1,5})(?:-(\d{1,5}))?/(TCP|UDP|ALL)$', pattern)
    if not m:
        return None
    lo, hi = int(m.group(1)), int(m.group(2) or m.group(1))
    protos = ['tcp', 'udp'] if m.group(3) == 'ALL' else [m.group(3).lower()]
    return lo, hi, protos


def plan(data, protected=()):
    """Desired port blocks: list of (lo, hi, proto, rule_id) and skipped list.

    The fixed ports are always protected, whatever the caller passes."""
    protected = protected_ports(protected)
    want, skipped = [], []
    for r in data.get('port', []):
        if not r.get('on') or r.get('mode') != 'block':
            continue
        spec = expand(r['pattern'])
        if not spec:
            continue
        lo, hi, protos = spec
        hit = sorted(p for p in protected if lo <= p <= hi)
        if hit:
            skipped.append({'id': r['id'], 'pattern': r['pattern'], 'reason': '包含受保护端口 %s' % ','.join(map(str, hit))})
            continue
        for proto in protos:
            want.append((lo, hi, proto, r['id']))
    return want, skipped


def _cmds(kind, lo, hi, proto, add):
    rng = str(lo) if lo == hi else '%d:%d' % (lo, hi)
    if kind == 'ufw':
        spec = '%s/%s' % (rng, proto)
        return [['ufw', 'insert', '1', 'deny', spec]] if add else [['ufw', 'delete', 'deny', spec]]
    if kind == 'firewalld':
        port = str(lo) if lo == hi else '%d-%d' % (lo, hi)
        out = []
        for fam in ('ipv4', 'ipv6'):
            rule = 'rule family="%s" port port="%s" protocol="%s" drop' % (fam, port, proto)
            out.append(['firewall-cmd', '--permanent', ('--add-rich-rule=' if add else '--remove-rich-rule=') + rule])
        return out
    if kind == 'iptables':
        out = []
        for binary in ('iptables', 'ip6tables'):
            if not shutil.which(binary):
                continue
            spec = ['INPUT', '-p', proto, '--dport', rng, '-m', 'comment', '--comment', COMMENT, '-j', 'DROP']
            out.append([binary, '-I' if add else '-D'] + spec)
        return out
    return []


def _label(lo, hi, proto):
    return '%s/%s' % (lo if lo == hi else '%d-%d' % (lo, hi), proto)


def _exists(cmd):
    """iptables -C: True (present), False (confirmed absent) or an error string (probe failed).

    Exit code 1 means "no such rule"; anything else (bad parameters, xtables
    lock, timeout, missing binary) says nothing about the rule."""
    code, out = _run([cmd[0], '-C'] + cmd[2:])
    if code == 0:
        return True
    if code == 1:
        return False
    return '检查规则失败(%d): %s' % (code, out.strip()[-160:])


def _delete(kind, lo, hi, proto):
    """Remove one block. Returns an error string or ''. A rule confirmed absent counts as removed."""
    for cmd in _cmds(kind, lo, hi, proto, False):
        if kind == 'iptables':
            state = _exists(cmd)
            if state is False:
                continue
            if state is not True:
                return state
        code, out = _run(cmd)
        if code != 0:
            return out.strip()[-160:] or 'exit %d' % code
    return ''


def _add(kind, lo, hi, proto):
    for cmd in _cmds(kind, lo, hi, proto, True):
        if kind == 'iptables':
            state = _exists(cmd)
            if state is True:
                continue
            if state is not False:
                return state
        code, out = _run(cmd)
        if code != 0:
            return out.strip()[-160:] or 'exit %d' % code
    return ''


def _persist_iptables():
    import os
    for path in ('/etc/iptables/rules.v4', '/etc/sysconfig/iptables'):
        if os.path.isdir(os.path.dirname(path)) and shutil.which('iptables-save'):
            code, out = _run(['iptables-save'])
            if code == 0:
                store.atomic_write(path, out, 0o600)
            break


def sync(data, enforce, protected=(), dry_run=False):
    """Make the system firewall match the enabled port rules.

    ports_applied.json lists the blocks this module put in place. A block whose
    removal failed stays listed, so the next sync removes it again. With
    firewalld, permanent changes only take effect after --reload: when the
    reload fails the state is saved with reload_pending and the error returned;
    the next sync retries the reload.
    """
    kind = backend()
    applied = store.read_json('ports_applied.json', {}) or {}
    current = {tuple(x[:3]) for x in applied.get('rules', [])}
    partial = {tuple(x[:3]) for x in applied.get('partial', [])} - current
    want, skipped = plan(data, protected) if enforce else ([], [])
    want_set = {(lo, hi, proto) for lo, hi, proto, _ in want}
    same_backend = applied.get('backend') in (kind, None, '')
    to_add = sorted(want_set - current) if same_backend else sorted(want_set)
    to_del = sorted((current | partial) - want_set) if same_backend else []
    reload_pending = bool(applied.get('reload_pending')) and kind == 'firewalld'
    result = {'backend': kind, 'add': to_add, 'delete': to_del, 'skipped': skipped, 'errors': [],
              'added': [], 'removed': [], 'failed': [], 'reload_pending': reload_pending}
    if dry_run:
        return result
    if (to_add or to_del) and not kind:
        result['errors'].append('未检测到正在运行的系统防火墙(ufw/firewalld/iptables)')
        return result
    if not same_backend and applied.get('rules'):
        result['errors'].append('系统防火墙已从 %s 切换为 %s, 旧规则请手动清理: %s' % (
            applied.get('backend'), kind, ', '.join(_label(*x) for x in sorted(current))))
    done = set(current) if same_backend else set()
    failed_add = set()
    for rule in to_del:
        err = _delete(kind, *rule)
        if err:
            if rule in partial:
                failed_add.add(rule)
            result['failed'].append({'rule': _label(*rule), 'op': 'delete', 'error': err})
            result['errors'].append('移除 %s 失败: %s' % (_label(*rule), err))
        else:
            done.discard(rule)
            result['removed'].append(rule)
    for rule in to_add:
        err = _add(kind, *rule)
        if err:
            # not applied: retried next time; kept in "partial" so a later removal cleans up what did go in
            failed_add.add(rule)
            result['failed'].append({'rule': _label(*rule), 'op': 'add', 'error': err})
            result['errors'].append('添加 %s 失败: %s' % (_label(*rule), err))
        else:
            done.add(rule)
            result['added'].append(rule)
    state = {'backend': kind, 'rules': [list(x) for x in sorted(done)]}
    if failed_add:
        state['partial'] = [list(x) for x in sorted(failed_add - done)]
    if kind == 'firewalld' and (result['added'] or result['removed'] or result['failed'] or reload_pending):
        code, out = _run(['firewall-cmd', '--reload'])
        if code != 0:
            state['reload_pending'] = True
            result['reload_pending'] = True
            result['errors'].append('firewall-cmd --reload 失败, 规则已写入永久配置但未生效: ' + out.strip()[-160:])
            result['added'], result['removed'] = [], []
        else:
            result['reload_pending'] = False
    if kind == 'iptables' and (result['added'] or result['removed']):
        _persist_iptables()
    store.write_json('ports_applied.json', state)
    return result
