import json
import threading
import unittest

from waf_helper import WafTestCase

from utils.waf import events as E
from utils.waf import store


class WafEventTests(WafTestCase):
    def _write(self, n):
        store.ensure()
        ev = store.path('events')
        ev.mkdir(exist_ok=True)
        with open(str(ev / '2026-12-08.jsonl'), 'a') as f:
            for i in range(n):
                f.write(json.dumps({'time': 1765000000 + i, 'site': 'a.test', 'ip': '203.0.113.%d' % (i % 200),
                                    'rule_type': 'sqli', 'action': 'block', 'uri': '/?%d' % i}) + '\n')

    def test_concurrent_ingest_adds_each_line_once(self):
        self._write(3000)
        errors = []

        def run():
            try:
                E.ingest()
            except Exception as e:  # pragma: no cover
                errors.append(e)
        threads = [threading.Thread(target=run) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        conn = store.db()
        n = conn.execute('SELECT COUNT(*) FROM events').fetchone()[0]
        conn.close()
        self.assertEqual(n, 3000)
        self.assertEqual(E.ingest(), 0)

    def test_blocked_between_uses_whole_minutes(self):
        stats = {'minutes': {'100': 5, '101': 7, '102': 9, 'x': 1}}
        self.assertEqual(E.blocked_between(100 * 60, 102 * 60, stats=stats), 12)
        self.assertEqual(E.blocked_between(100 * 60 + 30, 103 * 60, stats=stats), 21)
        self.assertIsNone(E.blocked_between(0, 60, stats={'2026-12-08': {'block': 3}}))
        self.assertIsNone(E.blocked_between(0, 60))  # no stats file: fall back


if __name__ == '__main__':
    unittest.main()
