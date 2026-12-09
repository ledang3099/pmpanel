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


ZONE_RE = re.compile(r'^[A-Za-z0-9_-]{1,64}$')
UFW_LINE = re.compile(r'^\[\s*(\d+)\]\s+(\S+)(?: \(v6\))?\s+(ALLOW|DENY|REJECT|LIMIT)(?: (IN|OUT|FWD))?\s+'
                      r'(Anywhere(?: \(v6\))?)\s*(?:#\s*(.*?))?\s*$')


def _rng(lo, hi, sep):
    return str(lo) if lo == hi else '%d%s%d' % (lo, sep, hi)


FAMILIES = ('ipv4', 'ipv6')


def _rich(rule):
    lo, hi, proto, _zone, fam = rule
    return 'rule family="%s" port port="%s" protocol="%s" drop' % (fam, _rng(lo, hi, '-'), proto)


def _cmds(kind, rule, add):
    """Commands for one block. A firewalld block is one rich rule: (lo, hi, proto, zone, family)."""
    lo, hi, proto = rule[:3]
    if kind == 'firewalld':
        return [['firewall-cmd', '--permanent', '--zone=' + rule[3],
                 ('--add-rich-rule=' if add else '--remove-rich-rule=') + _rich(rule)]]
    if kind == 'iptables':
        out = []
        for binary in ('iptables', 'ip6tables'):
            if not shutil.which(binary):
                continue
            spec = ['INPUT', '-p', proto, '--dport', _rng(lo, hi, ':'), '-m', 'comment', '--comment', COMMENT, '-j', 'DROP']
            out.append([binary, '-I' if add else '-D'] + spec)
        return out
    return []


def _fw_query(rule):
    """True / False, or an error string. Rich rules carry no comment, so ownership is
    decided before adding: a rule that is already there belongs to the administrator."""
    code, out = _run(['firewall-cmd', '--permanent', '--zone=' + rule[3], '--query-rich-rule=' + _rich(rule)])
    if code == 0:
        return True
    if code == 1:
        return False
    return '查询 firewalld 规则失败(%d): %s' % (code, out.strip()[-160:])


def _label(rule):
    text = '%s/%s' % (_rng(rule[0], rule[1], '-'), rule[2])
    if len(rule) > 3 and rule[3]:
        text += '@' + rule[3]
    if len(rule) > 4:
        text += '/' + rule[4]
    return text


def _key(rule):
    return tuple('' if v is None else v for v in rule)


# ------------------------------------------------------------------ ufw

def _ufw_rules():
    """Parsed `ufw status numbered`, or an error string."""
    code, out = _run(['ufw', 'status', 'numbered'])
    if code != 0:
        return '读取 ufw 规则失败: ' + out.strip()[-160:]
    rules = []
    for line in out.splitlines():
        m = UFW_LINE.match(line.strip())
        if m:
            rules.append({'num': int(m.group(1)), 'to': m.group(2), 'action': m.group(3),
                          'dir': m.group(4) or 'IN', 'from': m.group(5), 'comment': (m.group(6) or '').strip()})
    return rules


def _ufw_matching(rules, spec):
    return [r for r in rules if r['to'] == spec and r['action'] == 'DENY' and r['dir'] == 'IN'
            and r['from'].startswith('Anywhere')]


def _ufw_add(spec):
    """Returns (error, owned). An identical rule the administrator made is left alone (owned False):
    adding ours on top would make ufw take it over ("Rule updated") and a later removal delete it."""
    rules = _ufw_rules()
    if isinstance(rules, str):
        return rules, False
    same = _ufw_matching(rules, spec)
    if any(r['comment'] == COMMENT for r in same):
        return '', True
    if same:
        return '', False
    # prepend works on an empty rule list, where "insert 1" fails with "Invalid position '1'"
    code, out = _run(['ufw', 'prepend', 'deny', spec, 'comment', COMMENT])
    if code != 0:
        code, out = _run(['ufw', 'deny', spec, 'comment', COMMENT])
    if code != 0:
        return out.strip()[-160:] or 'exit %d' % code, False
    return '', True


def _ufw_delete(spec):
    """Delete only rules carrying our comment, by number (highest first so numbers stay valid)."""
    rules = _ufw_rules()
    if isinstance(rules, str):
        return rules
    nums = sorted((r['num'] for r in _ufw_matching(rules, spec) if r['comment'] == COMMENT), reverse=True)
    for n in nums:
        code, out = _run(['ufw', '--force', 'delete', str(n)])
        if code != 0:
            return out.strip()[-160:] or 'exit %d' % code
    return ''


# ------------------------------------------------------------------ firewalld

def firewalld_zones():
    """Zones that currently have interfaces or sources (where traffic is filtered); the default zone
    when none is active. Returns (zones, error)."""
    code, out = _run(['firewall-cmd', '--get-active-zones'])
    zones = []
    if code == 0:
        for line in out.splitlines():
            name = line.strip().split(' ')[0]
            if line and not line[0].isspace() and ZONE_RE.match(name) and name not in zones:
                zones.append(name)
    if not zones:
        code, out = _run(['firewall-cmd', '--get-default-zone'])
        name = out.strip()
        if code != 0 or not ZONE_RE.match(name):
            return [], '无法读取 firewalld 区域: ' + out.strip()[-160:]
        zones = [name]
    return zones, ''


# ------------------------------------------------------------------ apply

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


def _delete(kind, rule):
    """Remove one block. Returns an error string or ''. A rule confirmed absent counts as removed."""
    if kind == 'ufw':
        return _ufw_delete('%s/%s' % (_rng(rule[0], rule[1], ':'), rule[2]))
    if kind == 'firewalld':
        state = _fw_query(rule)
        if state is False:
            return ''
        if state is not True:
            return state
    for cmd in _cmds(kind, rule, False):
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


def _add(kind, rule):
    """Returns (error, owned)."""
    if kind == 'ufw':
        return _ufw_add('%s/%s' % (_rng(rule[0], rule[1], ':'), rule[2]))
    if kind == 'firewalld':
        state = _fw_query(rule)
        if state is True:
            return '', False
        if state is not False:
            return state, False
    for cmd in _cmds(kind, rule, True):
        if kind == 'iptables':
            state = _exists(cmd)
            if state is True:
                continue
            if state is not False:
                return state, False
        code, out = _run(cmd)
        if code != 0:
            return out.strip()[-160:] or 'exit %d' % code, False
    return '', True


def _persist_iptables():
    import os
    for path in ('/etc/iptables/rules.v4', '/etc/sysconfig/iptables'):
        if os.path.isdir(os.path.dirname(path)) and shutil.which('iptables-save'):
            code, out = _run(['iptables-save'])
            if code == 0:
                store.atomic_write(path, out, 0o600)
            break


def _norm(kind, items):
    out = set()
    for x in items or []:
        try:
            rule = (int(x[0]), int(x[1]), str(x[2]))
        except (TypeError, ValueError, IndexError):
            continue
        if kind == 'firewalld':
            zone = x[3] if len(x) > 3 and isinstance(x[3], str) and ZONE_RE.match(x[3]) else None
            fam = x[4] if len(x) > 4 and x[4] in FAMILIES else None
            rule += (zone, fam)
        out.add(rule)
    return out


def sync(data, enforce, protected=(), dry_run=False):
    """Make the system firewall match the enabled port rules.

    ports_applied.json lists the blocks this module put in place. A block whose
    removal failed stays listed, so the next sync removes it again. With
    firewalld, rules go into every active zone (recorded per zone) and permanent
    changes only take effect after --reload: when the reload fails the state is
    saved with reload_pending and the error returned; the next sync retries it.
    With ufw, rules carry the comment "pm_waf"; only those are ever removed, and
    an identical rule the administrator already has is left alone. firewalld
    rich rules cannot carry a marker: each (zone, family) rule is queried before
    adding, and one that already exists is the administrator's and never recorded.
    """
    kind = backend()
    applied = store.read_json('ports_applied.json', {}) or {}
    same_backend = applied.get('backend') in (kind, None, '')
    norm_kind = kind if same_backend else applied.get('backend')
    current = _norm(norm_kind, applied.get('rules'))
    partial = _norm(norm_kind, applied.get('partial')) - current
    want, skipped = plan(data, protected) if enforce else ([], [])
    zones, zone_err = [], ''
    if kind == 'firewalld' and (want or not dry_run):
        zones, zone_err = firewalld_zones()
    if kind == 'firewalld':
        want_set = {(lo, hi, proto, z, f) for lo, hi, proto, _ in want for z in zones for f in FAMILIES}
    else:
        want_set = {(lo, hi, proto) for lo, hi, proto, _ in want}
    legacy = set()
    if kind == 'ufw' and same_backend and not applied.get('ufw_marked'):
        # 1.2.8 added ufw rules without a marker: they cannot be told apart from the administrator's.
        # Forget them (never delete); wanted ones are re-checked and only added when absent.
        legacy, current, partial = current | partial, set(), set()
    if kind == 'firewalld' and same_backend:
        # earlier records (no zone/family) were added without checking ownership: same treatment
        old_fw = {r for r in current | partial if r[3] is None or r[4] is None}
        legacy |= {r[:3] + (r[3] or '默认区域',) for r in old_fw}
        current, partial = current - old_fw, partial - old_fw
    to_add = sorted(want_set - current if same_backend else want_set, key=_key)
    to_del = sorted((current | partial) - want_set, key=_key) if same_backend else []
    reload_pending = bool(applied.get('reload_pending')) and kind == 'firewalld'
    result = {'backend': kind, 'add': to_add, 'delete': to_del, 'skipped': skipped, 'errors': [], 'notes': [],
              'added': [], 'removed': [], 'existing': [], 'failed': [], 'reload_pending': reload_pending,
              'zones': zones}
    if zone_err:
        result['errors'].append(zone_err)
        if want:
            return result
    if dry_run:
        return result
    if (to_add or to_del) and not kind:
        result['errors'].append('未检测到正在运行的系统防火墙(ufw/firewalld/iptables)')
        return result
    if not same_backend and applied.get('rules'):
        result['errors'].append('系统防火墙已从 %s 切换为 %s, 旧规则请手动清理: %s' % (
            applied.get('backend'), kind, ', '.join(_label(x) for x in sorted(current, key=_key))))
    done = set(current) if same_backend else set()
    failed_add = set()
    for rule in sorted(legacy - want_set, key=_key):
        result['notes'].append('%s 由旧版本下发, 无法与管理员自己的规则区分, 已停止管理但未删除, '
                               '请在「安全 → 系统防火墙」确认后手动删除' % _label(rule))
    for rule in to_del:
        err = _delete(kind, rule)
        if err:
            if rule in partial:
                failed_add.add(rule)
            result['failed'].append({'rule': _label(rule), 'op': 'delete', 'error': err})
            result['errors'].append('移除 %s 失败: %s' % (_label(rule), err))
        else:
            done.discard(rule)
            result['removed'].append(rule)
    for rule in to_add:
        err, owned = _add(kind, rule)
        if err:
            # not applied: retried next time; kept in "partial" so a later removal cleans up what did go in
            failed_add.add(rule)
            result['failed'].append({'rule': _label(rule), 'op': 'add', 'error': err})
            result['errors'].append('添加 %s 失败: %s' % (_label(rule), err))
        elif owned:
            done.add(rule)
            result['added'].append(rule)
        else:
            result['existing'].append(rule)
            result['notes'].append('%s 已有相同的拒绝规则(非本功能创建), 保留原规则, 不重复添加' % _label(rule))
    state = {'backend': kind, 'rules': [list(x) for x in sorted(done, key=_key)]}
    if kind == 'ufw':
        state['ufw_marked'] = True
    if failed_add:
        state['partial'] = [list(x) for x in sorted(failed_add - done, key=_key)]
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
