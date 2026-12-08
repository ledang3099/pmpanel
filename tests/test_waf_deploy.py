import json
import os
import unittest

from waf_helper import WafTestCase

from utils.waf import deploy as D
from utils.waf import policy as P
from utils.waf import rules as R
from utils.waf import service as SV
from utils.waf import store


class FakePanel(SV.Panel):
    def __init__(self, root, fail_reload=False):
        self.root = root
        self.fail_reload = fail_reload
        self.reloads = 0
        self.logs = []

    def sites(self):
        return {'a.test': str(self.root / 'www/a')}

    def make_lua(self):
        lua = D.lua_dir()
        for phase in ('init_by_lua_file', 'init_worker_by_lua_file', 'access_by_lua_file'):
            parts = sorted((lua / phase).glob('*.lua')) if (lua / phase).is_dir() else []
            (lua / (phase + '.lua')).write_text(''.join(p.read_text() for p in parts))

    def reload_web(self):
        self.reloads += 1
        if self.fail_reload:
            raise RuntimeError('nginx -t failed')

    def write_log(self, msg):
        self.logs.append(msg)


class WafDeployTests(WafTestCase):
    def setUp(self):
        super().setUp()
        self.lua = D.lua_dir()
        self.lua.mkdir(parents=True)
        (self.lua / 'lua.conf').write_text('# panel lua.conf\n')
        (self.lua / 'access_by_lua_file').mkdir()
        (self.lua / 'access_by_lua_file' / 'other.lua').write_text('-- other plugin\n')
        (D.server_dir() / 'web_conf/nginx/vhost').mkdir(parents=True)
        self.panel = FakePanel(self.tmp)
        SV.set_panel(self.panel)

    def tearDown(self):
        SV.set_panel(SV.Panel())
        super().tearDown()

    def test_install_publish_and_uninstall(self):
        self.assertFalse(D.installed())
        SV.set_enabled(True)
        self.assertTrue(D.installed())
        engine = D.hook_paths()['engine'].read_text()
        self.assertNotIn('__PM_WAF_RUN__', engine)
        self.assertIn(str(store.path('run')), engine)
        self.assertIn('lua_shared_dict pm_waf_cc', D.hook_paths()['conf'].read_text())
        merged = (self.lua / 'access_by_lua_file.lua').read_text()
        self.assertIn('other plugin', merged)
        self.assertIn('pmpanel_waf', merged)
        active = json.loads(store.path('run/active.json').read_text())
        self.assertTrue(active['on'])
        self.assertTrue(store.path('run/active.ver').read_text())
        self.assertEqual(oct(os.stat(str(store.path('events'))).st_mode & 0o777), '0o750')
        self.assertFalse(D.engine_outdated())
        # rule changes are published without reloading OpenResty
        reloads = self.panel.reloads
        data = R.load()
        R.add(data, 'ip_black', {'pattern': '203.0.113.7'})
        SV.save_rules(data, 'test')
        self.assertEqual(self.panel.reloads, reloads)
        active = json.loads(store.path('run/active.json').read_text())
        self.assertIn('cb007107', active['black']['4']['32'])
        SV.unban('198.51.100.1')
        self.assertIn('198.51.100.1', json.loads(store.path('run/active.json').read_text())['unban'])
        SV.unban()
        self.assertEqual(P.load_config()['ban_epoch'], 1)
        SV.remove()
        self.assertFalse(D.installed())
        self.assertNotIn('pmpanel_waf', (self.lua / 'access_by_lua_file.lua').read_text())
        self.assertIn('other plugin', (self.lua / 'access_by_lua_file.lua').read_text())

    def test_failed_reload_restores_everything(self):
        before = {p: p.read_bytes() for p in self.lua.rglob('*') if p.is_file()}
        self.panel.fail_reload = True
        with self.assertRaises(D.DeployError):
            SV.set_enabled(True)
        after = {p: p.read_bytes() for p in self.lua.rglob('*') if p.is_file()}
        self.assertEqual(before, after)
        self.assertFalse(D.hook_paths()['conf'].exists())
        self.assertFalse(P.load_config()['on'])

    def test_requires_openresty_and_refuses_symlinks(self):
        (self.lua / 'lua.conf').unlink()
        with self.assertRaises(D.DeployError):
            D.install(self.panel.make_lua, self.panel.reload_web)
        (self.lua / 'lua.conf').write_text('')
        target = self.tmp / 'elsewhere.conf'
        target.write_text('x')
        os.symlink(str(target), str(D.hook_paths()['conf']))
        with self.assertRaises(D.DeployError):
            D.install(self.panel.make_lua, self.panel.reload_web)
        self.assertEqual(target.read_text(), 'x')

    def test_diagnose_and_conflicts(self):
        (self.lua / 'access_by_lua_file' / 'opwaf_init.lua').write_text('')
        info = D.diagnose(lambda: {'ok': True, 'msg': 'syntax is ok'})
        self.assertEqual(info['conflicts'], ['OP 防火墙'])
        self.assertFalse(info['installed'])
        self.assertTrue(info['nginx_test']['ok'])

    def test_background_task_runs_on_empty_state(self):
        report = SV.task()
        self.assertEqual(report['ingested'], 0)
        overview = SV.overview()
        self.assertEqual(overview['sites_total'], 1)
        self.assertFalse(overview['on'])

    def test_site_settings_need_known_sites(self):
        sites = P.set_sites(P.load_sites(), ['a.test'], {'on': True}, self.panel.sites())
        P.save_sites(sites)
        self.assertTrue(SV.site_list()[0]['on'])
        with self.assertRaises(P.PolicyError):
            P.set_sites(sites, ['../../etc'], {'on': True}, self.panel.sites())


if __name__ == '__main__':
    unittest.main()
