import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('mw_to_pm', ROOT / 'scripts/migrate/mw_to_pm.py')
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

SCHEMA = (ROOT / 'web/admin/setup/sql/default.sql').read_text(encoding='utf-8')
OLD = '/www/server/mdserver-web'

OLD_0173_SQL = """
CREATE TABLE sites (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, path TEXT, status TEXT, `index` TEXT,
  type_id INTEGER, ps TEXT, edate TEXT, ssl_effective_date TEXT, ssl_expiration_date TEXT, addtime TEXT);
CREATE TABLE domain (id INTEGER PRIMARY KEY AUTOINCREMENT, pid INTEGER, name TEXT, port INTEGER, addtime TEXT);
CREATE TABLE crontab (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, type TEXT, where1 TEXT, where_hour INTEGER,
  where_minute INTEGER, echo TEXT, addtime TEXT, status INTEGER DEFAULT '1', save INTEGER DEFAULT '3',
  backup_to TEXT DEFAULT 'off', sname TEXT, sbody TEXT, stype TEXT, urladdress TEXT);
CREATE TABLE users (id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT, password TEXT, login_ip TEXT,
  login_time TEXT, phone TEXT, email TEXT);
CREATE TABLE firewall (id INTEGER PRIMARY KEY AUTOINCREMENT, port TEXT, protocol TEXT DEFAULT 'tcp', ps TEXT, addtime TEXT);
INSERT INTO sites (name, path, status, addtime) VALUES ('a.com', '/www/wwwroot/a.com', '1', '2022-01-01 00:00:00');
INSERT INTO domain (pid, name, port, addtime) VALUES (1, 'a.com', 80, '2022-01-01 00:00:00');
INSERT INTO crontab (name, type, echo, sbody, stype, urladdress, addtime)
  VALUES ('t1', 'day', 'abc123', 'cd /www/server/mdserver-web && echo hi', 'toShell', 'http://x', '2022');
INSERT INTO users (username, password) VALUES ('admin', '21232f297a57a5a743894a0e4a801fc3');
INSERT INTO firewall (port, ps, addtime) VALUES ('80', 'web', '2022'), ('8888', 'panel', '2022');
"""


class ConvertOldDbTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        self.old_db = self.d / 'default.db'
        c = sqlite3.connect(self.old_db)
        c.executescript(OLD_0173_SQL)
        c.close()

    def tearDown(self):
        self.tmp.cleanup()

    def test_columns_are_renamed_and_rows_kept(self):
        new_db = self.d / 'panel.db'
        stats = m.convertOldDb(str(self.old_db), str(new_db), SCHEMA)
        self.assertEqual(stats['sites'], 1)
        c = sqlite3.connect(new_db)
        self.assertEqual(c.execute('SELECT name, add_time, update_time FROM sites').fetchone(),
                         ('a.com', '2022-01-01 00:00:00', '2022-01-01 00:00:00'))
        self.assertEqual(c.execute('SELECT url_address FROM crontab').fetchone()[0], 'http://x')
        self.assertEqual(c.execute('SELECT name FROM users').fetchone()[0], 'admin')
        ports = sorted(r[0] for r in c.execute('SELECT port FROM firewall'))
        self.assertEqual(ports, ['80', '8888'])  # 以旧库为准
        c.close()

    def test_old_settings_are_validated(self):
        new_db = self.d / 'panel.db'
        m.convertOldDb(str(self.old_db), str(new_db), SCHEMA)
        data = self.d / 'data'
        data.mkdir()
        (data / 'admin_path.pl').write_text('/abcd1234')
        (data / 'bind_domain.pl').write_text('panel.example.com')
        (data / 'title.pl').write_text('<script>x</script>')
        (data / 'site.pl').write_text('/www/wwwroot')
        (data / 'api.json').write_text('{"open": true}')
        c = sqlite3.connect(new_db)
        rep = m.importOldSettings(c, str(data))
        c.commit()
        self.assertEqual(m.getOption(c, 'admin_path'), 'abcd1234')
        self.assertEqual(m.getOption(c, 'panel_domain'), 'panel.example.com')
        self.assertEqual(m.getOption(c, 'title'), 'PM面板')
        self.assertEqual(json.loads(m.getOption(c, 'panel_api')), {'open': False})
        self.assertIn('api.json', rep['dropped'])
        c.close()


class SanitizeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        self.db = self.d / 'panel.db'
        self.c = sqlite3.connect(self.db)
        m.execSchema(self.c, SCHEMA)
        self.c.execute("INSERT INTO app (name, app_id, app_secret) VALUES ('k', 'id', 'secret')")
        self.c.execute("INSERT INTO temp_login (token) VALUES ('t')")
        self.c.execute("INSERT INTO crontab (name, echo, stype, sbody, sname) VALUES "
                       "('[可删]面板自动更新', 'e1', 'toShell', 'mw update', ''),"
                       "('[OpenResty]检查任务', 'e2', 'toShell', 'mw_dir=%s\nscript_path=%s/plugins/openresty\n', '')"
                       % (OLD, OLD))
        m.setOption(self.c, 'panel_api', json.dumps({'open': True}))
        plugins = self.d / 'plugins'
        (plugins / 'webssh').mkdir(parents=True)
        (plugins / 'webssh' / 'info.json').write_text(json.dumps(
            {'name': 'webssh', 'hook': [{'tag': 'menu', 'menu': {'name': 'webssh', 'title': 'SSH', 'path': 'menu/index.html'}}]}))
        m.setOption(self.c, 'hook_menu', json.dumps([
            {'name': 'webssh', 'title': 'SSH', 'path': 'evil.html'},
            {'name': 'gone', 'title': 'X'},
        ]), 'hook')
        self.c.commit()
        self.plugins = plugins

    def tearDown(self):
        self.c.close()
        self.tmp.cleanup()

    def test_keys_and_hooks(self):
        rep = m.sanitizeDb(self.c, str(self.plugins))
        self.assertEqual(rep['app_keys_removed'], 1)
        self.assertEqual(self.c.execute('SELECT COUNT(*) FROM temp_login').fetchone()[0], 0)
        self.assertEqual(json.loads(m.getOption(self.c, 'panel_api')), {'open': False})
        hooks = json.loads(m.getOption(self.c, 'hook_menu'))
        # 旧库里的钩子内容被 pmpanel info.json 中的定义替换, 不存在的插件被丢弃
        self.assertEqual(hooks, [{'name': 'webssh', 'title': 'SSH', 'path': 'menu/index.html'}])
        self.assertIn('hook_menu:gone', rep['hooks_removed'])

    def test_paths_and_update_command(self):
        m.rewritePaths(self.c)
        rows = dict(self.c.execute('SELECT echo, sbody FROM crontab'))
        self.assertEqual(rows['e1'], 'pm update')
        self.assertNotIn('mdserver-web', rows['e2'])
        self.assertIn('/www/server/pmpanel/plugins/openresty', rows['e2'])


class FixFilesTests(unittest.TestCase):
    def test_replacement_rules(self):
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / 'unit.service'
            p.write_text('ExecStart=/www/server/mdserver-web/bin/supervisord\n')
            text, new = m.needsFix(str(p))
            self.assertEqual(new, 'ExecStart=/www/server/pmpanel/bin/supervisord\n')
            sh = Path(t) / 'system_safe'
            sh.write_text('source $rootPath/mdserver-web/bin/activate\ncd ${rootPath}/mdserver-web\n')
            self.assertNotIn('mdserver-web', m.needsFix(str(sh))[1])
            binf = Path(t) / 'bin'
            binf.write_bytes(b'\x00\x01mdserver-web')
            self.assertIsNone(m.needsFix(str(binf)))
            plain = Path(t) / 'plain'
            plain.write_text('nothing here')
            self.assertIsNone(m.needsFix(str(plain)))

    def test_skipped_dirs(self):
        self.assertTrue(m.isSkipped('/www/server/mdserver-web/x'))
        self.assertTrue(m.isSkipped('/www/server/mysql/data/ibdata1'))
        self.assertFalse(m.isSkipped('/www/server/supervisor/conf/a.ini'))


class RecryptTests(unittest.TestCase):
    def test_old_key_to_new_key(self):
        try:
            import cryptography  # noqa: F401
        except ImportError:
            self.skipTest('cryptography not installed')
        token = m.fernet(m.OLD_KEY).encrypt(b'secret-value').decode()
        new = m.recrypt(token)
        self.assertEqual(m.fernet(m.NEW_KEY).decrypt(new.encode()), b'secret-value')
        self.assertEqual(m.recrypt(new), new)
        self.assertIsNone(m.recrypt('garbage'))


class ProcessAndBackupTests(unittest.TestCase):
    def test_only_panel_processes_are_stopped(self):
        old = '/www/server/mdserver-web'
        panel = [
            (old + '/bin/python3 ' + old + '/bin/gunicorn -c setting.py app:app', old + '/bin/python3', old + '/web'),
            ('python3 panel_task.py', '/usr/bin/python3.13', old),
        ]
        daemons = [
            (old + '/bin/python3 ' + old + '/bin/supervisord -c /www/server/supervisor/supervisor.conf',
             old + '/bin/python3', '/'),
            ('python3 plugins/system_safe/system_safe.py start', old + '/bin/python3', old),
        ]
        for p in panel:
            self.assertTrue(m.isPanelProcess(*p), p)
        for p in daemons:
            self.assertFalse(m.isPanelProcess(*p), p)
            self.assertTrue(m.usesOldPanel(*p), p)
        self.assertFalse(m.usesOldPanel('/usr/sbin/nginx', '/usr/sbin/nginx', '/'))

    def test_first_backup_wins_and_created_files_are_removed(self):
        with tempfile.TemporaryDirectory() as t:
            f = os.path.join(t, 'a.conf')
            Path(f).write_text('original')
            manifest = []
            m.backupFile(os.path.join(t, 'bk'), f, manifest)
            Path(f).write_text('changed once')
            m.backupFile(os.path.join(t, 'bk'), f, manifest)      # 第二个步骤再次备份
            Path(f).write_text('changed twice')
            new = os.path.join(t, 'new.lua')
            m.backupFile(os.path.join(t, 'bk'), new, manifest)    # 迁移前不存在
            Path(new).write_text('x')
            m.backupFile(os.path.join(t, 'bk'), new, manifest)
            self.assertEqual(m.restoreEntries(manifest), [])
            self.assertEqual(Path(f).read_text(), 'original')
            self.assertFalse(os.path.exists(new))

    def test_old_webstats_format_is_detected(self):
        with tempfile.TemporaryDirectory() as t:
            saved = (m.SERVER_DIR, m.WEBSTATS_CONF)
            try:
                m.SERVER_DIR = t
                m.WEBSTATS_CONF = os.path.join(t, 'web_conf/nginx/vhost/webstats.conf')
                os.makedirs(os.path.dirname(m.WEBSTATS_CONF))
                os.makedirs(os.path.join(t, 'webstats/lua'))
                Path(m.WEBSTATS_CONF).write_text('lua_need_request_body off;\ninclude %s/webstats/lua/webstats_log.lua;\n' % t)
                self.assertTrue(m.webstatsOldFormat())
                Path(m.WEBSTATS_CONF).write_text('log_by_lua_file %s/webstats/lua/webstats_log.lua;\n' % t)
                Path(t, 'webstats/lua/webstats_log.lua').write_text('local x = 1\n')
                self.assertFalse(m.webstatsOldFormat())
                Path(t, 'webstats/lua/webstats_log.lua').write_text('log_by_lua_block {\n}\n')
                self.assertTrue(m.webstatsOldFormat())
            finally:
                m.SERVER_DIR, m.WEBSTATS_CONF = saved


if __name__ == '__main__':
    unittest.main()
