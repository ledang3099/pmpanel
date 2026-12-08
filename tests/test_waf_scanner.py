import os
import unittest

from waf_helper import WafTestCase

from utils.waf import scanner as S
from utils.waf import store

SHELL = b'<?php @eval($_POST["x"]); ?>'
CLEAN = b'<?php echo "hello world"; $a = base64_encode("x"); ?>'


class WafScannerTests(WafTestCase):
    def test_scores(self):
        score, reasons, _ = S.analyze('/www/a/x.php', SHELL)
        self.assertGreaterEqual(score, 80)
        self.assertEqual(S.level_of(score), 'critical')
        self.assertEqual(S.analyze('/www/a/ok.php', CLEAN)[0], 0)
        self.assertEqual(S.analyze('/www/a/logo.png', b'\x89PNG....')[0], 0)
        score, reasons, _ = S.analyze('/www/a/uploads/logo.png', b'\x89PNG<?php system($_GET[1]); ?>')
        self.assertIn('图片中嵌入脚本代码', reasons)
        score, reasons, _ = S.analyze('/www/a/.user.ini', b'auto_prepend_file=/tmp/x.jpg')
        self.assertGreaterEqual(score, 55)
        score, reasons, md5 = S.analyze('/www/a/x.php', CLEAN)
        self.assertEqual(S.analyze('/www/a/x.php', CLEAN, hash_blacklist={md5})[0], 100)

    def test_scan_quarantine_restore_delete_and_symlinks(self):
        site = self.tmp / 'site'
        (site / 'uploads').mkdir(parents=True)
        (site / 'node_modules').mkdir()
        (site / 'shell.php').write_bytes(SHELL)
        (site / 'ok.php').write_bytes(CLEAN)
        (site / 'uploads' / 'a.php').write_bytes(b'<?php system($_GET["c"]);')
        (site / 'node_modules' / 'skip.php').write_bytes(SHELL)
        outside = self.tmp / 'outside.php'
        outside.write_bytes(SHELL)
        os.symlink(str(outside), str(site / 'link.php'))
        roots = {'a.test': str(site)}
        summary = S.scan(roots)
        self.assertEqual(summary['status'], 'done')
        self.assertEqual(summary['found'], 2)
        found = S.results(status='found')['list']
        paths = {r['path'] for r in found}
        self.assertEqual(paths, {str(site / 'shell.php'), str(site / 'uploads' / 'a.php')})
        shell = next(r for r in found if r['path'].endswith('shell.php'))
        S.quarantine(shell['id'], roots)
        self.assertFalse((site / 'shell.php').exists())
        qfile = next(store.path('quarantine').glob('*.q'))
        self.assertEqual(oct(qfile.stat().st_mode & 0o777), '0o600')
        with self.assertRaises(ValueError):
            S.quarantine(shell['id'], roots)
        S.restore(shell['id'])
        self.assertEqual((site / 'shell.php').read_bytes(), SHELL)
        # files outside the site roots are never touched
        with self.assertRaises(ValueError):
            S.quarantine(shell['id'], {'b.test': str(self.tmp / 'nope')})
        S.delete(shell['id'], roots)
        self.assertFalse((site / 'shell.php').exists())
        self.assertTrue(outside.exists())
        # quick scan skips unchanged files
        self.assertEqual(S.scan(roots, quick=True)['found'], 0)
        (site / 'ok.php').write_bytes(SHELL + b'\n')
        self.assertEqual(S.scan(roots, quick=True)['found'], 1)

    def test_false_positive_whitelist_and_auto_quarantine(self):
        site = self.tmp / 'site'
        site.mkdir()
        (site / 'shell.php').write_bytes(SHELL)
        roots = {'a.test': str(site)}
        S.scan(roots)
        row = S.results()['list'][0]
        cfg = S.mark_fp(row['id'], S.load_config(), True)
        S.save_config(cfg)
        self.assertEqual(S.scan(roots)['found'], 0)
        S.save_config(S.mark_fp(row['id'], S.load_config(), False))
        summary = S.scan(roots, auto_quarantine=True, threshold=60)
        self.assertEqual(summary['quarantined'], 1)
        self.assertFalse((site / 'shell.php').exists())

    def test_config_validation(self):
        cfg = S.update_config(S.load_config(), {'threshold': '70', 'exclude': 'cache2\n/www/x\n',
                                                'custom': '[{"name": "t", "pattern": "evil_fn\\\\(", "score": 50}]'})
        self.assertEqual(cfg['threshold'], 70)
        self.assertEqual(cfg['exclude'], ['cache2', '/www/x'])
        self.assertEqual(S.analyze('/x.php', b'<?php evil_fn(1);', custom=S._custom(cfg))[0], 50)
        for bad in ({'threshold': 'x'}, {'custom': '[{"name":"t","pattern":"(","score":5}]'}):
            with self.assertRaises(ValueError):
                S.update_config(S.load_config(), bad)


if __name__ == '__main__':
    unittest.main()
