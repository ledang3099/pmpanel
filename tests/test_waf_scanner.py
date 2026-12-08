import os
import unittest
from unittest import mock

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


class WafScannerStaleTests(WafTestCase):
    def _found(self):
        site = self.tmp / 'site'
        site.mkdir(exist_ok=True)
        (site / 'shell.php').write_bytes(SHELL)
        roots = {'a.test': str(site)}
        S.scan(roots)
        return site, roots, S.results()['list'][0]

    def test_changed_content_is_refused(self):
        site, roots, row = self._found()
        (site / 'shell.php').write_bytes(SHELL.replace(b'x', b'y'))  # same size, other content
        for fn in (S.quarantine, S.delete):
            with self.assertRaises(ValueError):
                fn(row['id'], roots)
        self.assertTrue((site / 'shell.php').exists())
        self.assertEqual(S.results(status='found')['list'], [])  # marked stale

    def test_replaced_by_symlink_or_other_size_is_refused(self):
        site, roots, row = self._found()
        target = site / 'index.php'
        target.write_bytes(SHELL)
        (site / 'shell.php').unlink()
        os.symlink(str(target), str(site / 'shell.php'))
        with self.assertRaises(ValueError):
            S.delete(row['id'], roots)
        self.assertTrue(target.exists())
        site2, roots2, row2 = self._found_other()
        (site2 / 'b.php').write_bytes(SHELL + b' ')
        with self.assertRaises(ValueError):
            S.quarantine(row2['id'], roots2)
        self.assertTrue((site2 / 'b.php').exists())

    def _found_other(self):
        site = self.tmp / 'site2'
        site.mkdir()
        (site / 'b.php').write_bytes(SHELL)
        roots = {'b.test': str(site)}
        S.scan(roots)
        row = next(r for r in S.results()['list'] if r['path'].endswith('b.php'))
        return site, roots, row

    def test_swap_between_check_and_move_is_put_back(self):
        site, roots, row = self._found()
        real = S._identity

        def swap(path, r):
            ident = real(path, r)
            os.unlink(path)
            with open(path, 'wb') as f:
                f.write(b'innocent')
            return ident
        with mock.patch.object(S, '_identity', swap):
            with self.assertRaises(ValueError):
                S.delete(row['id'], roots)
        self.assertEqual((site / 'shell.php').read_bytes(), b'innocent')
        self.assertEqual([p.name for p in site.iterdir() if p.name.startswith('.pm_waf')], [])

    def test_metadata_write_failure_rolls_back(self):
        site, roots, row = self._found()
        with mock.patch.object(S.store, 'atomic_write', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                S.quarantine(row['id'], roots)
        self.assertEqual((site / 'shell.php').read_bytes(), SHELL)
        self.assertEqual(list(store.path('quarantine').iterdir()), [])
        self.assertEqual([p.name for p in site.iterdir() if p.name.startswith('.pm_waf')], [])
        self.assertEqual(S.results(status='found')['list'][0]['id'], row['id'])
        S.quarantine(row['id'], roots)  # works once the disk is fine again
        self.assertFalse((site / 'shell.php').exists())

    def test_database_failure_rolls_back(self):
        site, roots, row = self._found()
        conn = store.db()
        real = conn.execute

        class Conn:
            def __getattr__(self, name):
                return getattr(conn, name)

            def __enter__(self):
                return conn.__enter__()

            def __exit__(self, *a):
                return conn.__exit__(*a)

            def execute(self, sql, *a):
                if sql.startswith("UPDATE scan SET status='quarantined'"):
                    raise S.store.sqlite3.OperationalError('database is locked')
                return real(sql, *a)
        with self.assertRaises(Exception):
            S.quarantine(row['id'], roots, Conn())
        conn.close()
        self.assertEqual((site / 'shell.php').read_bytes(), SHELL)
        self.assertEqual(list(store.path('quarantine').iterdir()), [])
        self.assertEqual(S.results(status='found')['list'][0]['id'], row['id'])

    def test_unrecoverable_rollback_keeps_restorable_record(self):
        site, roots, row = self._found()
        real_move = S.shutil.move
        calls = []

        def move(src, dst):
            calls.append(dst)
            if dst == str(site / 'shell.php'):
                raise OSError('cannot put back')
            return real_move(src, dst)
        with mock.patch.object(S.shutil, 'move', move), \
                mock.patch.object(S.store, 'atomic_write', side_effect=[OSError('disk full'), None]):
            with self.assertRaises(OSError):
                S.quarantine(row['id'], roots)
        rec = S.results(status='quarantined')['list']
        self.assertEqual([r['id'] for r in rec], [row['id']])
        S.restore(row['id'])
        self.assertEqual((site / 'shell.php').read_bytes(), SHELL)

    def test_unchanged_file_still_works(self):
        site, roots, row = self._found()
        S.delete(row['id'], roots)
        self.assertFalse((site / 'shell.php').exists())

if __name__ == '__main__':
    unittest.main()
