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

    def test_rejects_overly_broad_trusted_proxies(self):
        self.assertIsNone(auth_ip.checkProxies(['127.0.0.1', '::1', '10.0.0.0/8', '192.168.1.0/24']))
        for bad in (['0.0.0.0/0'], ['127.0.0.1', '1.0.0.0/7'], ['::/0'], ['2001:db8::/16']):
            self.assertIsNotNone(auth_ip.checkProxies(bad), bad)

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

    def test_resolve_without_trusted_proxy_ignores_headers(self):
        self.assertEqual(auth_ip.resolveClientIp('127.0.0.1', '1.2.3.4', '1.2.3.4', []), '127.0.0.1')
        nets = auth_ip.networks(['127.0.0.1'])
        # 不是来自可信代理: 访问者自己带的头一律忽略(防伪造)
        self.assertEqual(auth_ip.resolveClientIp('8.8.8.8', '1.2.3.4', '1.2.3.4', nets), '8.8.8.8')

    def test_resolve_through_trusted_proxy(self):
        nets = auth_ip.networks(['127.0.0.1', '::1', '10.0.0.0/8'])
        # 代理用 $proxy_add_x_forwarded_for 追加真实地址到最右边; 左边是访问者自带(可伪造)的值
        self.assertEqual(auth_ip.resolveClientIp('127.0.0.1', '1.2.3.4, 203.0.113.9', '', nets), '203.0.113.9')
        # 多级代理: 跳过可信的内网代理
        self.assertEqual(auth_ip.resolveClientIp('127.0.0.1', '203.0.113.9, 10.1.2.3', '', nets), '203.0.113.9')
        self.assertEqual(auth_ip.resolveClientIp('::ffff:127.0.0.1', '', '198.51.100.7', nets), '198.51.100.7')
        # 本机脚本直接访问(无头): 仍是回环地址
        self.assertEqual(auth_ip.resolveClientIp('127.0.0.1', '', '', nets), '127.0.0.1')

    def test_resolve_rejects_garbage_header(self):
        nets = auth_ip.networks(['127.0.0.1'])
        ip = auth_ip.resolveClientIp('127.0.0.1', 'not-an-ip', '', nets)
        self.assertEqual(ip, '')
        self.assertFalse(auth_ip.isAllowed(ip, auth_ip.networks(['1.2.3.4'])))

    def test_proxy_config_defaults(self):
        self.assertEqual(auth_ip.proxyConfig(''), (False, ['127.0.0.1', '::1']))
        self.assertEqual(auth_ip.proxyConfig('{"open": true, "proxies": ["10.0.0.1"]}'), (True, ['10.0.0.1']))
        self.assertEqual(auth_ip.proxyConfig('garbage'), (False, ['127.0.0.1', '::1']))

    def test_load_proxy_only_when_open(self):
        self.assertEqual(auth_ip.loadProxy(lambda n, default='': '{"open": false}'), [])
        auth_ip.clearCache()
        self.assertEqual(len(auth_ip.loadProxy(lambda n, default='': '{"open": true}')), 2)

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
