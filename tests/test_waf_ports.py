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
        store.write_json('ports_applied.json', {'backend': 'ufw', 'rules': [[3306, 3306, 'tcp']]})
        fw = FakeFw(fail=['delete'])
        with mock.patch.object(PO, 'backend', return_value='ufw'), mock.patch.object(PO, '_run', fw):
            r = PO.sync(rules(), True, set())
        self.assertTrue(r['errors'])
        self.assertEqual(r['failed'][0]['op'], 'delete')
        self.assertEqual(store.read_json('ports_applied.json')['rules'], [[3306, 3306, 'tcp']])
        fw = FakeFw()
        with mock.patch.object(PO, 'backend', return_value='ufw'), mock.patch.object(PO, '_run', fw):
            r = PO.sync(rules(), True, set())
        self.assertFalse(r['errors'])
        self.assertIn('ufw delete deny 3306/tcp', fw.calls)
        self.assertEqual(store.read_json('ports_applied.json')['rules'], [])

    def test_failed_add_is_not_recorded_and_retried(self):
        fw = FakeFw(fail=['insert'])
        with mock.patch.object(PO, 'backend', return_value='ufw'), mock.patch.object(PO, '_run', fw):
            r = PO.sync(rules('3306/TCP'), True, set())
        self.assertTrue(r['errors'])
        state = store.read_json('ports_applied.json')
        self.assertEqual(state['rules'], [])
        self.assertEqual(state['partial'], [[3306, 3306, 'tcp']])
        with mock.patch.object(PO, 'backend', return_value='ufw'):
            self.assertEqual(PO.sync(rules('3306/TCP'), True, set(), dry_run=True)['add'], [(3306, 3306, 'tcp')])
        # rule removed meanwhile: the partial add is cleaned up
        fw = FakeFw()
        with mock.patch.object(PO, 'backend', return_value='ufw'), mock.patch.object(PO, '_run', fw):
            r = PO.sync(rules(), True, set())
        self.assertIn('ufw delete deny 3306/tcp', fw.calls)
        self.assertNotIn('partial', store.read_json('ports_applied.json'))

    def test_firewalld_reload_failure(self):
        fw = FakeFw(fail=['--reload'])
        with mock.patch.object(PO, 'backend', return_value='firewalld'), mock.patch.object(PO, '_run', fw):
            r = PO.sync(rules('3306/TCP'), True, set())
        self.assertTrue(any('--reload' in e for e in r['errors']))
        self.assertEqual(r['added'], [])
        self.assertTrue(r['reload_pending'])
        self.assertTrue(store.read_json('ports_applied.json')['reload_pending'])
        # nothing else changed: the next sync still retries the reload
        fw = FakeFw()
        with mock.patch.object(PO, 'backend', return_value='firewalld'), mock.patch.object(PO, '_run', fw):
            r = PO.sync(rules('3306/TCP'), True, set())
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
