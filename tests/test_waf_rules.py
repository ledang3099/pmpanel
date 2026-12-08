import re
import unittest

from waf_helper import WafTestCase

from utils.waf import backup as B
from utils.waf import rules as R


class WafRuleTests(WafTestCase):
    def test_default_rules_are_valid_and_unique(self):
        data = R.defaults()
        ids = [r['id'] for items in data.values() for r in items]
        self.assertEqual(len(ids), len(set(ids)))
        for rtype in R.REGEX_TYPES:
            for r in data.get(rtype, []):
                self.assertEqual(R.check_regex(r['pattern']), r['pattern'])

    def test_ip_networks_ranges_and_limits(self):
        self.assertEqual(R.ip_networks('192.0.2.7'), ['192.0.2.7'])
        self.assertEqual(R.ip_networks('192.0.2.9/24'), ['192.0.2.0/24'])
        self.assertEqual(R.ip_networks('192.0.2.0-192.0.2.255'), ['192.0.2.0/24'])
        self.assertEqual(R.ip_networks('2001:db8::1'), ['2001:db8::1'])
        for bad in ('1.2.3', '10.0.0.0/7', '::/8', '192.0.2.9-192.0.2.1', 'fe80::1%eth0', '1.1.1.1-2001:db8::1',
                    '0.0.0.1-255.255.255.254'):
            with self.assertRaises(R.RuleError, msg=bad):
                R.ip_networks(bad)

    def test_regex_validation_rejects_unsafe_patterns(self):
        for bad in ('', 'a*', '(?:x)?', 'abc\\Z', '(?P<a>x)(?P=a)', '(', 'x' * 401, 'a\nb'):
            with self.assertRaises(R.RuleError, msg=bad):
                R.check_regex(bad)

    def test_ports(self):
        self.assertEqual(R.check_port('3306/tcp'), '3306/TCP')
        self.assertEqual(R.check_port('8000-8100/ALL'), '8000-8100/ALL')
        for bad in ('0/TCP', '70000/TCP', '1-2000/TCP', '22', '22/ICMP'):
            with self.assertRaises(R.RuleError):
                R.check_port(bad)

    def test_add_update_delete_and_whitelist_wins(self):
        data = R.load()
        black = R.add(data, 'ip_black', {'pattern': '198.51.100.7', 'mode': 'block'})
        self.assertEqual(len([r for r in data['ip_black'] if r['pattern'] == '198.51.100.7']), 1)
        R.add(data, 'ip_white', {'pattern': '198.51.100.7', 'mode': 'allow'})
        self.assertFalse([r for r in data['ip_black'] if r['id'] == black['id']])
        rule = R.add(data, 'url', {'pattern': r'/secret\.zip$', 'mode': 'log', 'level': 'low'})
        R.update(data, 'url', rule['id'], {'mode': 'block', 'on': '0'})
        self.assertEqual((rule['mode'], rule['on']) if False else (R.find(data, 'url', rule['id'])['mode'],
                         R.find(data, 'url', rule['id'])['on']), ('block', False))
        with self.assertRaises(R.RuleError):
            R.add(data, 'url', {'pattern': '/x', 'mode': 'allow'})
        with self.assertRaises(R.RuleError):
            R.add(data, 'nosuch', {'pattern': '/x'})
        self.assertEqual(R.delete(data, 'url', [rule['id']]), 1)

    def test_paste_extraction_ttl_and_purge(self):
        text = 'GET from 203.0.113.5:443 and 203.0.113.5 again, net 198.51.100.0/24, ' \
               'range 192.0.2.1 - 192.0.2.2, v6 2001:db8::5, bogus 999.1.1.1'
        found = R.extract_ips(text)
        self.assertIn('203.0.113.5', found)
        self.assertIn('198.51.100.0/24', found)
        self.assertIn('192.0.2.1-192.0.2.2', found)
        self.assertIn('2001:db8::5', found)
        self.assertNotIn('999.1.1.1', ' '.join(found))
        self.assertEqual(R.extract_ips('203.0.113.5', whole24=True), ['203.0.113.0/24'])
        data = R.load()
        added, skipped = R.batch_add_ips(data, 'ip_black', text, ttl_hours=1, now=1000)
        self.assertEqual(skipped, 0)
        self.assertTrue(all(r['expire_at'] == 1000 + 3600 for r in added))
        _, skipped = R.batch_add_ips(data, 'ip_black', text, now=1000)
        self.assertEqual(skipped, len(added))
        self.assertEqual(R.purge_expired(data, now=1000 + 3601), len(added))

    def test_rule_tester(self):
        data = R.load()
        hits = R.test(data, {'uri': '/index.php?id=1%20union%20select%201,2', 'ua': 'sqlmap/1.7'})
        types = {h['type'] for h in hits}
        self.assertIn('sqli', types)
        self.assertTrue({'ua', 'bot'} & types)
        self.assertEqual(R.test(data, {'uri': '/about.html', 'ua': 'Mozilla/5.0 (X11; Linux x86_64)'}), [])
        R.add(data, 'ip_white', {'pattern': '192.0.2.0/24', 'mode': 'allow'})
        hits = R.test(data, {'ip': '192.0.2.9', 'uri': '/?q=<script>alert(1)</script>'})
        self.assertEqual([h['type'] for h in hits], ['ip_white'])

    def test_save_load_roundtrip(self):
        data = R.load()
        R.add(data, 'region', {'pattern': 'us', 'mode': 'block'})
        R.save(data)
        self.assertEqual(R.load()['region'][-1]['pattern'], 'US')


class WafImportTests(WafTestCase):
    def test_imports_own_export(self):
        data = R.load()
        R.add(data, 'ip_black', {'pattern': '203.0.113.9'})
        parsed, _ = B.parse_import(B.export(data))
        merged, added, errors = B.apply_import(R.load(), parsed, 'merge')
        self.assertEqual(errors, [])
        self.assertIn('203.0.113.9', [r['pattern'] for r in merged['ip_black']])

    def test_imports_foreign_formats_and_plain_ips(self):
        foreign = '{"rules": {"ip_black": [{"pattern": "203.0.113.10", "enable": true}, {"pattern": "bad ip"}],' \
                  ' "path_scan": [{"pattern": "\\\\.bak$", "level": "weird"}], "role_admin": []}}'
        parsed, _ = B.parse_import(foreign)
        data, added, errors = B.apply_import(R.load(), parsed, 'merge')
        self.assertEqual(added, 2)
        self.assertEqual(len(errors), 1)
        self.assertIn('\\.bak$', [r['pattern'] for r in data['scan']])
        self.assertIn('203.0.113.10', [r['pattern'] for r in data['ip_black']])
        opwaf = '{"global": {"mode": "block", "allow": ["192.0.2.0/24"], "deny": ["198.51.100.1"]}, "sites": {}}'
        parsed, _ = B.parse_import(opwaf)
        data, added, errors = B.apply_import(R.load(), parsed, 'merge')
        self.assertIn('192.0.2.0/24', [r['pattern'] for r in data['ip_white']])
        self.assertIn('198.51.100.1', [r['pattern'] for r in data['ip_black']])
        parsed, _ = B.parse_import('203.0.113.1\n203.0.113.2\n')
        data, added, _ = B.apply_import(R.load(), parsed, 'merge')
        self.assertEqual(added, 2)

    def test_backup_file_names_are_checked(self):
        for bad in ('../x.json', '/etc/passwd', 'a/b.json', ''):
            with self.assertRaises(R.RuleError):
                B.read_file(bad)


if __name__ == '__main__':
    unittest.main()
