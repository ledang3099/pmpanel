import base64
import hashlib
import hmac
import time
import unittest
from unittest import mock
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


class FakeResp:
    def __init__(self, status, body=b'{"errcode":0}'):
        self.status, self.body = status, body

    def read(self, n):
        return self.body[:n]


class FakeConn:
    seen = []
    status = 200

    def __init__(self, host, ip, port=443, timeout=10):
        FakeConn.seen.append((host, ip, port))

    def request(self, method, path, body=None, headers=None):
        self.path = path

    def getresponse(self):
        return FakeResp(FakeConn.status)

    def close(self):
        pass


class WafWebhookPinTests(WafTestCase):
    def test_connects_to_the_checked_address(self):
        answers = [[(2, 1, 6, '', ('93.184.216.34', 443))], [(2, 1, 6, '', ('127.0.0.1', 443))]]
        FakeConn.seen, FakeConn.status = [], 200
        with mock.patch.object(A.socket, 'getaddrinfo', side_effect=answers):
            ok, msg = A.http_post('https://hooks.example.com/h?k=1', {'a': 1}, connection=FakeConn)
        self.assertTrue(ok)
        self.assertEqual(FakeConn.seen, [('hooks.example.com', '93.184.216.34', 443)])

    def test_private_answer_and_redirect_rejected(self):
        with mock.patch.object(A.socket, 'getaddrinfo', return_value=[(10, 1, 6, '', ('::ffff:10.0.0.1', 443, 0, 0))]):
            with self.assertRaises(A.AlertError):
                A.http_post('https://hooks.example.com/h', {}, connection=FakeConn)
        FakeConn.status = 302
        with mock.patch.object(A.socket, 'getaddrinfo', return_value=[(2, 1, 6, '', ('93.184.216.34', 443))]):
            ok, msg = A.http_post('https://hooks.example.com/h', {}, connection=FakeConn)
        self.assertFalse(ok)
        self.assertIn('302', msg)
        FakeConn.status = 200

    def test_pinned_connection_keeps_hostname_for_tls(self):
        conn = A.PinnedHTTPSConnection('hooks.example.com', '93.184.216.34')
        self.assertEqual(conn.host, 'hooks.example.com')
        self.assertTrue(conn._context.check_hostname)
        wrapped = {}

        class Ctx:
            check_hostname = True

            def wrap_socket(self, sock, server_hostname=None):
                wrapped['sni'] = server_hostname
                return sock
        conn._context = Ctx()
        with mock.patch.object(A.socket, 'create_connection', return_value='sock') as cc:
            conn.connect()
        cc.assert_called_once_with(('93.184.216.34', 443), conn.timeout)
        self.assertEqual(wrapped['sni'], 'hooks.example.com')


class WafPeakTests(WafTestCase):
    def test_attack_peak_uses_engine_counters(self):
        from utils.waf import service as SV
        sent = []
        now = int(time.time())
        cut = now - now % 60
        store.ensure()
        store.path('events').mkdir(exist_ok=True)
        store.write_json('events/stats.json', {'minutes': {str(cut // 60 - 3): 150, str(cut // 60): 999}})
        conn = store.db()
        acfg = dict(A.load_config(), channels=[{'type': 'webhook', 'on': True, 'url': 'https://h.example.com/'}],
                    attack_peak=100, min_level='info')
        with mock.patch.object(A, 'dispatch', lambda cfg, title, body, *a, **k: sent.append((title, body))):
            SV._alerts(acfg, conn, now)
        conn.close()
        titles = [t for t, _ in sent]
        self.assertIn('网站遭受攻击高峰', titles)
        body = dict(sent)['网站遭受攻击高峰']
        self.assertIn('拦截 150 次', body)

if __name__ == '__main__':
    unittest.main()
