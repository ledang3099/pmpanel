import json
import time
import unittest

from waf_helper import WafTestCase

from utils.waf import backup as B
from utils.waf import events as E
from utils.waf import learn as L
from utils.waf import rules as R
from utils.waf import store


def write_events(rows, day='2026-01-01'):
    store.ensure()
    p = store.path('events', day + '.jsonl')
    with open(str(p), 'a', encoding='utf-8') as f:
        for r in rows:
            f.write(json.dumps(r) + '\n')


def ev(t, ip, rtype='sqli', rid='d_sqli_01', ua='Mozilla/5.0', uri='/x', action='block'):
    return {'time': t, 'site': 'a.test', 'ip': ip, 'method': 'GET', 'uri': uri, 'rule_id': rid, 'rule_type': rtype,
            'action': action, 'level': 'high', 'ua': ua, 'referer': '', 'country': '', 'matched': 'x'}


class WafEventTests(WafTestCase):
    def test_ingest_is_incremental_and_ignores_partial_lines(self):
        now = int(time.time())
        write_events([ev(now, '203.0.113.1'), ev(now, '203.0.113.2', 'xss', 'd_xss_01')])
        with open(str(store.path('events', '2026-01-01.jsonl')), 'a') as f:
            f.write('{"time": 1, "ip": "half')
        conn = store.db()
        self.assertEqual(E.ingest(conn), 2)
        self.assertEqual(E.ingest(conn), 0)
        with open(str(store.path('events', '2026-01-01.jsonl')), 'a') as f:
            f.write('"}\nnot json\n')
        self.assertEqual(E.ingest(conn), 1)
        q = E.query({'rule_type': 'xss'}, conn=conn)
        self.assertEqual((q['count'], q['list'][0]['ip']), (1, '203.0.113.2'))
        self.assertEqual(E.query({'keyword': '%'}, conn=conn)['count'], 0)
        ids = [r['id'] for r in E.query({}, conn=conn)['list']]
        self.assertEqual(E.mark_fp(ids[:1], True, conn), 1)
        self.assertEqual(E.query({'fp': '1'}, conn=conn)['count'], 1)
        st = E.stats(1, conn, now=now)
        self.assertEqual(st['total'], 2)
        self.assertEqual(E.rule_hits(30, conn, now=now)['d_sqli_01'][0], 1)
        conn.close()

    def test_csv_export_guards_formulas(self):
        now = int(time.time())
        write_events([ev(now, '203.0.113.1', uri='=cmd|calc')])
        conn = store.db()
        E.ingest(conn)
        text = E.export({}, 'csv', conn)
        self.assertIn("'=cmd|calc", text)
        conn.close()


class WafLearnTests(WafTestCase):
    def test_candidates_approve_and_reject(self):
        now = int(time.time())
        rows = [ev(now - 60, '198.51.100.9', 'sqli' if i % 2 else 'xss') for i in range(40)]
        rows += [ev(now - 60, '192.0.2.%d' % (i % 4), 'scan', 'd_scan_01', ua='evilscan/2.0', uri='/a.bakx')
                 for i in range(25)]
        write_events(rows)
        conn = store.db()
        E.ingest(conn)
        data = R.load()
        R.add(data, 'ip_white', {'pattern': '192.0.2.3', 'mode': 'allow'})
        changed, rep = L.run(data, L.load_config(), conn, now=now, force=True)
        pend = L.pending(conn)
        patterns = {(p['type'], p['pattern']) for p in pend}
        self.assertIn(('ip_black', '198.51.100.9'), patterns)
        self.assertIn(('ua', r'^evilscan\b'), patterns)
        self.assertIn(('scan', r'\.bakx$'), patterns)
        self.assertFalse(changed)
        L.approve(data, conn, '198.51.100.9', True, now=now)
        rule = [r for r in data['ip_black'] if r['pattern'] == '198.51.100.9'][0]
        self.assertEqual((rule['source'], rule['expire_at']), ('learn', now + 24 * 3600))
        L.approve(data, conn, r'\.bakx$', False, now=now)
        L.run(data, L.load_config(), conn, now=now, force=True)
        self.assertNotIn(r'\.bakx$', [p['pattern'] for p in L.pending(conn)])
        conn.close()

    def test_auto_apply_downgrade_and_rollback(self):
        now = int(time.time())
        data = R.load()
        conn = store.db()
        B.snapshot(data, 'stable', stable=True, conn=conn, now=now - 3600)
        rows = [ev(now - 60, '203.0.113.%d' % (i % 50), 'sqli', 'd_sqli_01') for i in range(250)]
        write_events(rows)
        E.ingest(conn)
        ids = [r['id'] for r in E.query({}, limit=500, conn=conn)['list']][:100]
        E.mark_fp(ids, True, conn)
        R.add(data, 'url', {'pattern': '/only-in-new-version'})
        cfg = L.update_config(L.load_config(), {'auto_learn': True, 'auto_apply': 'auto'})
        changed, rep = L.run(data, cfg, conn, now=now)
        self.assertTrue(changed)
        self.assertIn('d_sqli_01', rep['downgraded'])
        self.assertIsNotNone(rep['rollback'])  # 40% false positives over 250 samples
        self.assertNotIn('/only-in-new-version', [r['pattern'] for r in data['url']])
        changed, rep = L.run(data, cfg, conn, now=now + 60)
        self.assertIsNone(rep['rollback'])  # cool-down
        with self.assertRaises(ValueError):
            L.update_config(cfg, {'confidence': 5})
        conn.close()

    def test_disabled_learning_does_nothing(self):
        conn = store.db()
        changed, rep = L.run(R.load(), L.load_config(), conn)
        self.assertFalse(changed)
        self.assertEqual(rep['pending'], 0)
        conn.close()


if __name__ == '__main__':
    unittest.main()
