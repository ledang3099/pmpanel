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


def protected_ports(panel_port=None, ssh_port=None):
    ports = set(ALWAYS_PROTECTED)
    for p in (panel_port, ssh_port):
        try:
            ports.add(int(p))
        except (TypeError, ValueError):
            pass
    return ports


def expand(pattern):
    """'3306/TCP' → (lo, hi, ['tcp'])"""
    m = re.match(r'^(\d{1,5})(?:-(\d{1,5}))?/(TCP|UDP|ALL)$', pattern)
    if not m:
        return None
    lo, hi = int(m.group(1)), int(m.group(2) or m.group(1))
    protos = ['tcp', 'udp'] if m.group(3) == 'ALL' else [m.group(3).lower()]
    return lo, hi, protos


def plan(data, protected):
    """Desired port blocks: list of (lo, hi, proto, rule_id) and skipped list."""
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


def sync(data, enforce, protected, dry_run=False):
    """Make the system firewall match the enabled port rules."""
    kind = backend()
    applied = store.read_json('ports_applied.json', {}) or {}
    current = {tuple(x[:3]) for x in applied.get('rules', [])}
    want, skipped = plan(data, protected) if enforce else ([], [])
    want_set = {(lo, hi, proto) for lo, hi, proto, _ in want}
    to_add = sorted(want_set - current)
    to_del = sorted(current - want_set) if applied.get('backend') in (kind, None, '') else []
    result = {'backend': kind, 'add': to_add, 'delete': to_del, 'skipped': skipped, 'errors': []}
    if dry_run:
        return result
    if (to_add or to_del) and not kind:
        result['errors'].append('未检测到正在运行的系统防火墙(ufw/firewalld/iptables)')
        return result
    done = set(current)
    for lo, hi, proto in to_del:
        for cmd in _cmds(kind, lo, hi, proto, False):
            _run(cmd)
        done.discard((lo, hi, proto))
    for lo, hi, proto in to_add:
        ok = True
        for cmd in _cmds(kind, lo, hi, proto, True):
            if kind == 'iptables':
                check = [cmd[0], '-C'] + cmd[2:]
                if _run(check)[0] == 0:
                    continue
            code, out = _run(cmd)
            if code != 0:
                ok = False
                result['errors'].append('%d-%d/%s: %s' % (lo, hi, proto, out.strip()[-160:]))
        if ok:
            done.add((lo, hi, proto))
    if kind == 'firewalld':
        _run(['firewall-cmd', '--reload'])
    if kind == 'iptables':
        for path, binary in (('/etc/iptables/rules.v4', 'iptables-save'), ('/etc/sysconfig/iptables', 'iptables-save')):
            import os
            if os.path.isdir(os.path.dirname(path)) and shutil.which(binary):
                code, out = _run([binary])
                if code == 0:
                    store.atomic_write(path, out, 0o600)
                break
    store.write_json('ports_applied.json', {'backend': kind, 'rules': [list(x) for x in sorted(done)]})
    return result
