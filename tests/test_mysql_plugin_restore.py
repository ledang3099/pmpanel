"""MySQL-family plugins: restore never resets the instance, manual backup reports failures."""
import ast
import importlib.util
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import types
import unittest

ROOT = Path(__file__).resolve().parents[1]
PLUGINS = ['mysql', 'mysql-community', 'mariadb']
spec = importlib.util.spec_from_file_location("mysql_import_real", ROOT / "web/utils/mysql_import.py")
mysql_import = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mysql_import)


def load_functions(path, names, ns):
    tree = ast.parse(Path(path).read_text(encoding='utf-8'))
    nodes = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names]
    assert {n.name for n in nodes} == set(names), path
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), 'exec'), ns)
    return ns


class FakeMw:
    def __init__(self, panel):
        self.panel = panel

    def returnJson(self, status, msg, data=None):
        return json.dumps({'status': status, 'msg': msg})

    def getPanelDir(self):
        return self.panel


class PluginTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)
        self.backup = self.dir / "backup"
        self.backup.mkdir()
        # utils.mysql_import -> 真实模块
        utils = types.ModuleType('utils')
        utils.mysql_import = mysql_import
        self.saved = {k: sys.modules.get(k) for k in ('utils', 'utils.mysql_import')}
        sys.modules['utils'] = utils
        sys.modules['utils.mysql_import'] = mysql_import
        self.addCleanup(self.restore_modules)

    def restore_modules(self):
        for k, v in self.saved.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v

    def plugin_ns(self, plugin, argv):
        resets = []
        ns = {'sys': sys, 're': re, 'os': os, 'json': json, 'mw': FakeMw(str(self.dir / "panel")),
              'getBackupDir': lambda: str(self.backup), 'getImportDir': lambda: str(self.backup),
              'getServerDir': lambda: str(self.dir / "server"), 'getConf': lambda: str(self.dir / "my.cnf"),
              'rootPwd': lambda: 'pw', 'recognizeDbMode': lambda: 'gtid', 'pMysqlDb': lambda *a: object(),
              'executeResetMaster': lambda *a: resets.append(a) or ''}
        load_functions(ROOT / 'plugins' / plugin / 'index.py',
                       ['getArgs', 'checkArgs', '_importSqlFile', '_importResult', 'setDbBackup'], ns)
        saved = sys.argv
        sys.argv = ['index.py', 'func'] + argv + ['_pm:1']
        self.addCleanup(setattr, sys, 'argv', saved)
        return ns, resets

    def test_restore_never_resets_master(self):
        # 缺失、损坏的备份和正常恢复都不能触发 RESET MASTER(会清掉整个实例的 binlog/GTID)
        (self.backup / "bad.sql.gz").write_bytes(b"not gzip")
        (self.backup / "ok.sql").write_text("SELECT 1;\n")
        for plugin in PLUGINS:
            for name in ("missing.sql.gz", "bad.sql.gz", "ok.sql"):
                ns, resets = self.plugin_ns(plugin, ['file:' + name, 'name:shop'])
                result = json.loads(ns['_importResult']('backup'))
                if name != "ok.sql":
                    self.assertFalse(result['status'], (plugin, name))
                self.assertEqual(resets, [], (plugin, name))

    def test_manual_backup_reports_script_failure(self):
        panel = self.dir / "panel"
        scripts = {'mysql': 'scripts/backup.py', 'mysql-community': 'plugins/mysql-community/scripts/backup.py',
                   'mariadb': 'plugins/mariadb/scripts/backup.py'}
        for plugin, rel in scripts.items():
            script = panel / rel
            script.parent.mkdir(parents=True, exist_ok=True)
            script.write_text('import sys\nprint("★[x] 数据库[" + sys.argv[2] + "]备份失败! Error 2020")\nsys.exit(1)\n')
            ns, _ = self.plugin_ns(plugin, ['name:shop'])
            result = json.loads(ns['setDbBackup']())
            self.assertFalse(result['status'], plugin)
            self.assertIn("Error 2020", result['msg'], plugin)
            script.write_text('print("★[x] 数据库[shop]备份成功,用时[1]秒")\n')
            result = json.loads(ns['setDbBackup']())
            self.assertTrue(result['status'], plugin)


class BackupScriptCliTests(unittest.TestCase):
    """三个 backup.py: 全库备份部分失败、单库失败都以非 0 退出。"""
    SCRIPTS = ['scripts/backup.py', 'plugins/mysql-community/scripts/backup.py', 'plugins/mariadb/scripts/backup.py']

    def load(self, path):
        tree = ast.parse((ROOT / path).read_text(encoding='utf-8'))
        cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'backupTools')
        method = next(n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == 'backupDatabaseAll')
        main = next(n for n in tree.body if isinstance(n, ast.If) and '__main__' in ast.dump(n.test))
        return method, main

    def test_backup_all_aggregates_failures(self):
        for path in self.SCRIPTS:
            method, _ = self.load(path)
            rows = types.SimpleNamespace(field=lambda f: types.SimpleNamespace(select=lambda: [{'name': 'a'}, {'name': 'b'}, {'name': 'c'}]))
            mw = types.SimpleNamespace(getServerDir=lambda: '/x', M=lambda t: types.SimpleNamespace(dbPos=lambda *a: rows))
            ns = {'mw': mw}
            exec(compile(ast.Module(body=[method], type_ignores=[]), path, 'exec'), ns)
            calls = []
            fake = types.SimpleNamespace(backupDatabase=lambda n, s: calls.append(n) or (False if n == 'b' else None))
            self.assertIs(ns['backupDatabaseAll'](fake, '3'), False, path)
            self.assertEqual(calls, ['a', 'b', 'c'], path)  # 一个失败不影响其它库
            fake = types.SimpleNamespace(backupDatabase=lambda n, s: None)
            self.assertIs(ns['backupDatabaseAll'](fake, '3'), True, path)

    def test_cli_exit_code(self):
        for path in self.SCRIPTS:
            _, main = self.load(path)
            for argv, result, code in ((['database', 'shop', '3'], False, 1), (['database', 'ALL@x', '3'], False, 1),
                                       (['database', 'shop', '3'], None, None)):
                class Tools:
                    def backupDatabase(self, *a):
                        return result

                    def backupDatabaseAll(self, *a):
                        return result
                fake_sys = types.SimpleNamespace(argv=['backup.py'] + argv, exit=sys.exit)
                ns = {'__name__': '__main__', 'sys': fake_sys, 'backupTools': Tools}
                try:
                    exec(compile(ast.Module(body=[main], type_ignores=[]), path, 'exec'), ns)
                    got = None
                except SystemExit as e:
                    got = e.code
                self.assertEqual(got, code, (path, argv, result))


if __name__ == '__main__':
    unittest.main()
