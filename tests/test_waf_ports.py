import re
import unittest
from unittest import mock

from waf_helper import WafTestCase

from utils.waf import ports as PO
from utils.waf import store
from utils.ssh_manage import parsePorts


def rules(*patterns):
    return {'port': [{'id': 'p%d' % i, 'pattern': p, 'on': True, 'mode': 'block'} for i, p in enumerate(patterns)]}


class FakeFw:
    """Records commands; fails the ones whose text contains a marker."""

    def __init__(self, fail=()):
        self.fail = set(fail)
        self.calls = []

    def __call__(self, cmd, timeout=30):
        text = ' '.join(cmd)
        self.calls.append(text)
        for f in self.fail:
            if f in text:
                return 1, 'boom'
        return 0, ''


class FakeUfw:
    """ufw 0.36: numbered status, prepend works on an empty list, insert 1 does not."""

    def __init__(self, rules=()):
        self.rules = list(rules)  # (spec, comment or None)
        self.calls = []
        self.fail_add = self.fail_delete = False

    def __call__(self, cmd, timeout=30):
        self.calls.append(' '.join(cmd))
        args = cmd[1:]
        if args[:2] == ['status', 'numbered']:
            lines = ['Status: active', '', '     To                         Action      From',
                     '     --                         ------      ----']
            for i, (spec, comment) in enumerate(self.rules, 1):
                action = 'ALLOW IN' if spec == '22/tcp' else 'DENY IN'
                lines.append('[%2d] %-26s %-11s Anywhere%s' % (i, spec, action, ('                   # ' + comment) if comment else ''))
            return 0, '\n'.join(lines) + '\n'
        if args[:1] in (['prepend'], ['deny'], ['insert']):
            if self.fail_add:
                return 1, 'ERROR: boom'
            if args[0] == 'insert' and not self.rules:
                return 1, "ERROR: Invalid position '1'"
            spec = args[args.index('deny') + 1]
            comment = args[args.index('comment') + 1] if 'comment' in args else None
            self.rules = [r for r in self.rules if r[0] != spec] + [(spec, comment)]
            return 0, 'Rule added'
        if args[:2] == ['--force', 'delete']:
            if self.fail_delete:
                return 1, 'ERROR: boom'
            del self.rules[int(args[2]) - 1]
            return 0, 'Rule deleted'
        return 0, ''


class FakeFirewalld:
    def __init__(self, active='', default='public'):
        self.active, self.default = active, default
        self.rich = []  # (zone or None, rule text)
        self.calls = []
        self.fail_reload = False

    def __call__(self, cmd, timeout=30):
        self.calls.append(' '.join(cmd))
        if cmd[1:] == ['--get-active-zones']:
            return 0, self.active
        if cmd[1:] == ['--get-default-zone']:
            return 0, self.default + '\n'
        if cmd[1:] == ['--reload']:
            return (1, 'reload failed') if self.fail_reload else (0, 'success')
        zone = next((c.split('=', 1)[1] for c in cmd if c.startswith('--zone=')), None)
        op = next(c for c in cmd if c.split('=', 1)[0] in ('--add-rich-rule', '--remove-rich-rule', '--query-rich-rule'))
        m = re.search(r'family="(\w+)" port port="([\d-]+)" protocol="(\w+)"', op)
        text = '%s %s %s' % m.groups()
        key = zone or self.default
        present = any((r[0] or self.default) == key and r[1] == text for r in self.rich)
        if op.startswith('--query'):
            return (0, 'yes') if present else (1, 'no')
        if op.startswith('--add'):
            self.rich.append((zone, text))
        else:
            self.rich = [r for r in self.rich if not ((r[0] or self.default) == key and r[1] == text)]
        return 0, 'success'


class WafPortTests(WafTestCase):
    def test_fixed_ports_protected_without_caller(self):
        want, skipped = PO.plan(rules('22/TCP', '80/TCP', '443/ALL', '3306/TCP', '20-25/TCP'))
        self.assertEqual([w[:3] for w in want], [(3306, 3306, 'tcp')])
        self.assertEqual(len(skipped), 4)
        want, skipped = PO.plan(rules('2222/TCP', '8888/TCP'), {2222, 8888})
        self.assertEqual(want, [])
        self.assertEqual(PO.protected_ports([2222, '2200'], 8888, None, 'x'), {22, 80, 443, 2222, 2200, 8888})

    def test_dry_run_never_lists_protected(self):
        with mock.patch.object(PO, 'backend', return_value='ufw'):
            r = PO.sync(rules('22/TCP', '443/TCP', '3306/TCP'), True, set(), dry_run=True)
        self.assertEqual(r['add'], [(3306, 3306, 'tcp')])

    def test_ssh_ports_multi_and_listenaddress(self):
        out = 'port 22\nport 2222\nlistenaddress [::]:2200\nlistenaddress 0.0.0.0:22\naddressfamily any\n'
        self.assertEqual(parsePorts(out, ignore_match=False), [22, 2222, 2200])
        self.assertEqual(parsePorts('# Port 1\nPort 2022\nPort 2023\nMatch User x\n  Port 9\n'), [2022, 2023])

    def test_failed_delete_is_retried(self):
        ufw = FakeUfw([('3306/tcp', 'pm_waf')])
        store.write_json('ports_applied.json', {'backend': 'ufw', 'ufw_marked': True, 'rules': [[3306, 3306, 'tcp']]})
        ufw.fail_delete = True
        r = self._ufw(ufw, rules())
        self.assertTrue(r['errors'])
        self.assertEqual(r['failed'][0]['op'], 'delete')
        self.assertEqual(store.read_json('ports_applied.json')['rules'], [[3306, 3306, 'tcp']])
        ufw.fail_delete = False
        r = self._ufw(ufw, rules())
        self.assertFalse(r['errors'])
        self.assertEqual(ufw.rules, [])
        self.assertEqual(store.read_json('ports_applied.json')['rules'], [])

    def test_failed_add_is_not_recorded_and_retried(self):
        ufw = FakeUfw()
        ufw.fail_add = True
        r = self._ufw(ufw, rules('3306/TCP'))
        self.assertTrue(r['errors'])
        state = store.read_json('ports_applied.json')
        self.assertEqual(state['rules'], [])
        self.assertEqual(state['partial'], [[3306, 3306, 'tcp']])
        ufw.fail_add = False
        r = self._ufw(ufw, rules('3306/TCP'))
        self.assertFalse(r['errors'])
        self.assertEqual(ufw.rules, [('3306/tcp', 'pm_waf')])
        self.assertEqual(store.read_json('ports_applied.json')['rules'], [[3306, 3306, 'tcp']])

    def _ufw(self, fake, data, dry_run=False):
        with mock.patch.object(PO, 'backend', return_value='ufw'), mock.patch.object(PO, '_run', fake):
            return PO.sync(data, True, set(), dry_run=dry_run)

    def test_ufw_first_rule_on_empty_list(self):
        ufw = FakeUfw()
        r = self._ufw(ufw, rules('3306/TCP', '8000-8100/ALL'))
        self.assertFalse(r['errors'], r['errors'])
        self.assertEqual(sorted(ufw.rules), [('3306/tcp', 'pm_waf'), ('8000:8100/tcp', 'pm_waf'),
                                             ('8000:8100/udp', 'pm_waf')])
        self.assertFalse(any('insert 1' in c for c in ufw.calls))
        r = self._ufw(ufw, rules())
        self.assertFalse(r['errors'])
        self.assertEqual(ufw.rules, [])

    def test_ufw_keeps_administrator_rules(self):
        ufw = FakeUfw([('22/tcp', None), ('3306/tcp', None), ('5432/tcp', 'db team')])
        r = self._ufw(ufw, rules('3306/TCP', '5432/TCP', '6379/TCP'))
        self.assertFalse(r['errors'])
        self.assertEqual(len(r['existing']), 2)
        self.assertEqual(store.read_json('ports_applied.json')['rules'], [[6379, 6379, 'tcp']])
        self._ufw(ufw, rules())  # sync turned off: only our own rule goes
        self.assertEqual(sorted(ufw.rules), [('22/tcp', None), ('3306/tcp', None), ('5432/tcp', 'db team')])
        self.assertFalse(any('comment pm_waf' in c and '3306' in c for c in ufw.calls))

    def test_ufw_legacy_records_are_never_deleted(self):
        ufw = FakeUfw([('3306/tcp', None)])
        store.write_json('ports_applied.json', {'backend': 'ufw', 'rules': [[3306, 3306, 'tcp']]})
        r = self._ufw(ufw, rules())
        self.assertFalse(r['errors'])
        self.assertTrue(r['notes'])
        self.assertEqual(ufw.rules, [('3306/tcp', None)])
        self.assertEqual(store.read_json('ports_applied.json'), {'backend': 'ufw', 'ufw_marked': True, 'rules': []})

    def _fwd(self, fake, data, dry_run=False):
        with mock.patch.object(PO, 'backend', return_value='firewalld'), mock.patch.object(PO, '_run', fake):
            return PO.sync(data, True, set(), dry_run=dry_run)

    def test_firewalld_uses_active_zones(self):
        fw = FakeFirewalld(active='public\n  interfaces: eth0\nwork\n  interfaces: eth1\n')
        plan = self._fwd(fw, rules('3306/TCP'), dry_run=True)
        self.assertEqual(plan['zones'], ['public', 'work'])
        r = self._fwd(fw, rules('3306/TCP'))
        self.assertFalse(r['errors'])
        self.assertEqual(sorted(z for z, _ in fw.rich), ['public', 'public', 'work', 'work'])
        self.assertEqual(store.read_json('ports_applied.json')['rules'],
                         [[3306, 3306, 'tcp', 'public', 'ipv4'], [3306, 3306, 'tcp', 'public', 'ipv6'],
                          [3306, 3306, 'tcp', 'work', 'ipv4'], [3306, 3306, 'tcp', 'work', 'ipv6']])
        # interface moved away from "work": the rule follows
        fw.active = 'public\n  interfaces: eth0 eth1\n'
        r = self._fwd(fw, rules('3306/TCP'))
        self.assertEqual([z for z, _ in fw.rich], ['public', 'public'])
        self._fwd(fw, rules())
        self.assertEqual(fw.rich, [])

    def test_firewalld_default_zone_and_legacy_records(self):
        fw = FakeFirewalld(active='', default='drop')
        fw.rich = [(None, 'ipv4 3306 tcp'), (None, 'ipv6 3306 tcp')]
        store.write_json('ports_applied.json', {'backend': 'firewalld', 'rules': [[3306, 3306, 'tcp']]})
        r = self._fwd(fw, rules('3306/TCP'))
        self.assertFalse(r['errors'])
        self.assertEqual(r['zones'], ['drop'])
        self.assertTrue(r['notes'])
        # the old rule is already in the default zone: kept, not taken over, nothing duplicated
        self.assertEqual(fw.rich, [(None, 'ipv4 3306 tcp'), (None, 'ipv6 3306 tcp')])
        self.assertEqual(store.read_json('ports_applied.json')['rules'], [])
        self._fwd(fw, rules())
        self.assertEqual(len(fw.rich), 2)  # never deleted

    def test_firewalld_keeps_administrator_rules_per_zone_and_family(self):
        fw = FakeFirewalld(active='public\n  interfaces: eth0\nwork\n  interfaces: eth1\n')
        fw.rich = [('work', 'ipv4 3306 tcp')]  # the administrator's own rule
        r = self._fwd(fw, rules('3306/TCP'))
        self.assertFalse(r['errors'])
        self.assertEqual([_ for _ in r['existing']], [(3306, 3306, 'tcp', 'work', 'ipv4')])
        self.assertNotIn([3306, 3306, 'tcp', 'work', 'ipv4'], store.read_json('ports_applied.json')['rules'])
        self.assertEqual(len(fw.rich), 4)
        self._fwd(fw, rules())  # sync off: only ours go
        self.assertEqual(fw.rich, [('work', 'ipv4 3306 tcp')])

    def test_firewalld_query_failure_is_an_error(self):
        fw = FakeFirewalld(active='public\n  interfaces: eth0\n')
        real = fw.__call__

        def broken(cmd, timeout=30):
            if any(c.startswith('--query-rich-rule=') for c in cmd):
                return 252, 'FirewallD is not running'
            return real(cmd, timeout)
        r = self._fwd(broken, rules('3306/TCP'))
        self.assertTrue(r['errors'])
        self.assertEqual(fw.rich, [])
        self.assertEqual(store.read_json('ports_applied.json')['rules'], [])

    def test_firewalld_reload_failure(self):
        fw = FakeFirewalld(active='public\n  interfaces: eth0\n')
        fw.fail_reload = True
        r = self._fwd(fw, rules('3306/TCP'))
        self.assertTrue(any('--reload' in e for e in r['errors']))
        self.assertEqual(r['added'], [])
        self.assertTrue(r['reload_pending'])
        self.assertTrue(store.read_json('ports_applied.json')['reload_pending'])
        fw.fail_reload = False
        fw.calls = []
        r = self._fwd(fw, rules('3306/TCP'))
        self.assertIn('firewall-cmd --reload', fw.calls)
        self.assertFalse(r['errors'])
        self.assertNotIn('reload_pending', store.read_json('ports_applied.json'))

class CodeFw:
    """iptables stand-in: '-C' answers with probe_code, everything else succeeds."""

    def __init__(self, probe_code):
        self.probe_code = probe_code
        self.calls = []

    def __call__(self, cmd, timeout=30):
        self.calls.append(' '.join(cmd))
        if cmd[1] == '-C':
            return self.probe_code, 'timeout' if self.probe_code == 124 else 'probe'
        return 0, ''


class WafIptablesProbeTests(WafTestCase):
    def _sync(self, fw, data):
        with mock.patch.object(PO, 'backend', return_value='iptables'), mock.patch.object(PO, '_run', fw), \
                mock.patch.object(PO.shutil, 'which', return_value='/usr/sbin/x'):
            return PO.sync(data, True, set())

    def test_probe_failure_keeps_rule_for_retry(self):
        for code in (124, 4, 2):
            store.write_json('ports_applied.json', {'backend': 'iptables', 'rules': [[3306, 3306, 'tcp']]})
            fw = CodeFw(code)
            r = self._sync(fw, rules())
            self.assertTrue(r['errors'], code)
            self.assertEqual(r['removed'], [])
            self.assertFalse(any(' -D ' in c for c in fw.calls))
            self.assertEqual(store.read_json('ports_applied.json')['rules'], [[3306, 3306, 'tcp']])
        # probe works again: rule present -> deleted
        r = self._sync(CodeFw(0), rules())
        self.assertFalse(r['errors'])
        self.assertEqual(store.read_json('ports_applied.json')['rules'], [])

    def test_confirmed_absent_counts_as_removed(self):
        store.write_json('ports_applied.json', {'backend': 'iptables', 'rules': [[3306, 3306, 'tcp']]})
        fw = CodeFw(1)
        r = self._sync(fw, rules())
        self.assertFalse(r['errors'])
        self.assertFalse(any(' -D ' in c for c in fw.calls))
        self.assertEqual(store.read_json('ports_applied.json')['rules'], [])

    def test_probe_failure_on_add_is_retried(self):
        fw = CodeFw(124)
        r = self._sync(fw, rules('3306/TCP'))
        self.assertTrue(r['errors'])
        self.assertFalse(any(' -I ' in c for c in fw.calls))
        state = store.read_json('ports_applied.json')
        self.assertEqual(state['rules'], [])
        fw = CodeFw(1)
        r = self._sync(fw, rules('3306/TCP'))
        self.assertFalse(r['errors'])
        self.assertTrue(any(' -I ' in c for c in fw.calls))
        self.assertEqual(store.read_json('ports_applied.json')['rules'], [[3306, 3306, 'tcp']])

if __name__ == '__main__':
    unittest.main()
