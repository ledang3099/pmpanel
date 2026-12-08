import base64
import hashlib
import hmac
import unittest
from urllib.parse import parse_qs, urlsplit

from waf_helper import WafTestCase

from utils.waf import alerts as A
from utils.waf import store


class WafAlertTests(WafTestCase):
    def test_webhook_urls_must_be_public_https(self):
        self.assertEqual(A.check_url('https://hooks.example.com/x', resolve=False), 'https://hooks.example.com/x')
        for bad in ('http://hooks.example.com/x', 'https://user:pw@example.com/', 'ftp://x', 'https:///x', ''):
            with self.assertRaises(A.AlertError, msg=bad):
                A.check_url(bad, resolve=False)
        for internal in ('https://127.0.0.1/x', 'https://10.0.0.8/x', 'https://[::1]/x', 'https://169.254.169.254/'):
            with self.assertRaises(A.AlertError, msg=internal):
                A.check_url(internal, resolve=True)

    def test_dingtalk_signature(self):
        url = A.dingtalk_url('https://oapi.dingtalk.com/robot/send?access_token=t', 'SECabc12345', now_ms=1700000000000)
        q = parse_qs(urlsplit(url).query)
        expected = base64.b64encode(hmac.new(b'SECabc12345', b'1700000000000\nSECabc12345', hashlib.sha256).digest()).decode()
        self.assertEqual(q['timestamp'], ['1700000000000'])
        self.assertEqual(q['sign'], [expected])
        self.assertEqual(q['access_token'], ['t'])

    def test_config_keeps_masked_secrets_and_validates(self):
        raw = {'channels': [{'type': 'dingtalk', 'name': 'dd', 'enable': True,
                             'url': 'https://oapi.dingtalk.com/robot/send?access_token=abc', 'secret': 'SECabc12345'}]}
        cfg = A.update_config(A.load_config(), raw)
        masked = A.mask(cfg)
        self.assertEqual(masked['channels'][0]['secret'], '***')
        self.assertNotIn('abc', masked['channels'][0]['url'].split('access_token=')[-1])
        again = A.update_config(cfg, masked)
        self.assertEqual(again['channels'][0]['secret'], 'SECabc12345')
        self.assertEqual(again['channels'][0]['url'], cfg['channels'][0]['url'])
        for bad in ({'channels': [{'type': 'wecom', 'url': 'https://evil.example.com/'}]},
                    {'channels': [{'type': 'shell'}]}, {'silence': {'start': '25:99'}}):
            with self.assertRaises(A.AlertError):
                A.update_config(A.load_config(), bad)

    def test_dispatch_levels_cooldown_and_silence(self):
        sent = []

        def post(url, payload, timeout=10):
            sent.append((url, payload))
            return True, 'ok'
        cfg = A.update_config(A.load_config(), {
            'min_level': 'warn', 'cooldown': 300,
            'channels': [{'type': 'webhook', 'enable': True, 'min_level': 'high',
                          'url': 'https://hooks.example.com/a', 'events': ['attack']}]})
        conn = store.db()
        self.assertEqual(A.dispatch(cfg, 'info', 'b', 'info', post=post, conn=conn, now=1000), [])
        self.assertEqual(A.dispatch(cfg, 'warn only', 'b', 'warn', post=post, conn=conn, now=1000), [])
        self.assertEqual(len(A.dispatch(cfg, '攻击 5 次', 'b', 'high', post=post, conn=conn, now=1000)), 1)
        self.assertEqual(A.dispatch(cfg, '攻击 9 次', 'b', 'high', post=post, conn=conn, now=1100), [])  # cooldown
        self.assertEqual(len(A.dispatch(cfg, '攻击 9 次', 'b', 'high', post=post, conn=conn, now=1400)), 1)
        self.assertEqual(A.dispatch(cfg, 'malware', 'b', 'critical', event='malware', post=post, conn=conn, now=5000), [])
        self.assertEqual(A.history(conn=conn)['count'], 2)
        cfg['silence'] = {'enable': True, 'start': '00:00', 'end': '23:59'}
        self.assertTrue(A.in_silence(cfg, now=__import__('time').mktime((2026, 1, 1, 12, 0, 0, 0, 0, -1))))
        conn.close()

    def test_bodies(self):
        s = {'on': True, 'mode': '标准', 'sites': 2, 'block': 3, 'ips': 1, 'black': 4, 'white': 1, 'rules': 40,
             'fp_rate': 1.5, 'pending': 0, 'malware': 0, 'types': [{'name': 'sqli', 'n': 3}],
             'top_ips': [{'name': '203.0.113.1', 'country': 'ZZ', 'n': 3}]}
        for fmt in ('markdown', 'text'):
            self.assertTrue(A.status_body(s, fmt))
            self.assertTrue(A.deter_body(s, fmt))


if __name__ == '__main__':
    unittest.main()
