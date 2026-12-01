import importlib.util
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('panel_auth_ip', ROOT / 'web/utils/panel_auth_ip.py')
auth_ip = importlib.util.module_from_spec(spec)
spec.loader.exec_module(auth_ip)


class PanelAuthIpTests(unittest.TestCase):
    def setUp(self):
        auth_ip.clearCache()

    def test_parse_accepts_lines_commas_and_networks(self):
        items, err = auth_ip.parse('1.2.3.4\n10.0.0.1/24, 1.2.3.4；2001:db8::1/64  192.168.1.5/32')
        self.assertIsNone(err)
        self.assertEqual(items, ['1.2.3.4', '10.0.0.0/24', '2001:db8::/64', '192.168.1.5'])

    def test_parse_rejects_invalid(self):
        items, err = auth_ip.parse('1.2.3.4\nnot-an-ip')
        self.assertIsNone(items)
        self.assertIn('not-an-ip', err)
        self.assertEqual(auth_ip.parse('')[0], [])

    def test_parse_limits_count(self):
        items, err = auth_ip.parse('\n'.join('10.0.%d.%d' % (i // 250, i % 250) for i in range(101)))
        self.assertIsNone(items)

    def test_is_allowed(self):
        nets = auth_ip.networks(['1.2.3.4', '10.0.0.0/24', '2001:db8::/64'])
        self.assertTrue(auth_ip.isAllowed('1.2.3.4', nets))
        self.assertTrue(auth_ip.isAllowed('10.0.0.99', nets))
        self.assertTrue(auth_ip.isAllowed('::ffff:10.0.0.7', nets))
        self.assertTrue(auth_ip.isAllowed('2001:db8::5', nets))
        self.assertFalse(auth_ip.isAllowed('10.0.1.1', nets))
        self.assertFalse(auth_ip.isAllowed('8.8.8.8', nets))
        self.assertFalse(auth_ip.isAllowed('garbage', nets))

    def test_loopback_always_allowed_and_empty_means_unrestricted(self):
        nets = auth_ip.networks(['1.2.3.4'])
        self.assertTrue(auth_ip.isAllowed('127.0.0.1', nets))
        self.assertTrue(auth_ip.isAllowed('::1', nets))
        self.assertTrue(auth_ip.isAllowed('8.8.8.8', []))

    def test_load_reads_option_and_caches(self):
        calls = []

        def get_option(name, default=''):
            calls.append(name)
            return '1.2.3.4,10.0.0.0/24'
        nets = auth_ip.load(get_option)
        self.assertEqual(len(nets), 2)
        auth_ip.load(get_option)
        self.assertEqual(calls, [auth_ip.OPTION])


if __name__ == '__main__':
    unittest.main()
