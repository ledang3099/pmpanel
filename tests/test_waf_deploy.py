import json
import os
import re
import unittest
from unittest import mock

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


class LoadingPanel(FakePanel):
    """Like OpenResty: a reload runs the init hook, which writes the load marker (unless broken)."""
    broken_live = False      # our init hook fails: no marker, no new workers
    later_fragment = False   # our hook ran (marker written), a later fragment fails: no new workers
    generation = 1

    def nginx_bin(self):
        return '/fake/openresty'

    def workers(self, master=None):
        return {self.generation * 100, self.generation * 100 + 1}

    def reload_web(self):
        super().reload_web()
        if self.broken_live:
            return  # the master keeps the old config; the signal still "succeeds"
        if not self.later_fragment:
            self.generation += 1
        init = D.hook_paths()['init']
        if init.is_file():
            m = re.search(r'io.open\("([^"]+)", "w"\)[^\n]*\n?.*?f:write\("([0-9a-f]+)"\)', init.read_text(), re.S)
            if m:
                with open(m.group(1), 'w') as f:
                    f.write(m.group(2))


NGINX = '/www/server/openresty/nginx/sbin/nginx'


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

    def _loading(self):
        self.panel = LoadingPanel(self.tmp)
        SV.set_panel(self.panel)
        patcher = mock.patch.object(D, 'worker_pids', self.panel.workers)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_failed_probe_touches_nothing(self):
        self._loading()
        before = {p: p.read_bytes() for p in self.lua.rglob('*') if p.is_file()}
        with mock.patch.object(D, 'probe', side_effect=D.DeployError('新引擎无法启动 OpenResty')) as pr:
            with self.assertRaises(D.DeployError):
                SV.set_enabled(True)
        pr.assert_called_once()
        self.assertEqual(pr.call_args[0][0], '/fake/openresty')
        self.assertEqual(before, {p: p.read_bytes() for p in self.lua.rglob('*') if p.is_file()})
        self.assertEqual(self.panel.reloads, 0)

    def test_live_load_is_confirmed(self):
        self._loading()
        with mock.patch.object(D, 'probe', return_value=True):
            SV.set_enabled(True)
        self.assertTrue(D.installed())
        self.assertTrue(D.deployed_build())
        self.assertEqual(D.loaded_build(), D.deployed_build())
        self.assertTrue(D.diagnose()['config_loaded'])

    def test_reload_that_keeps_old_config_rolls_back(self):
        for flag in ('broken_live', 'later_fragment'):
            self._loading()
            with mock.patch.object(D, 'probe', return_value=True):
                SV.set_enabled(True)
            good = {p: p.read_bytes() for p in self.lua.rglob('*') if p.is_file()}
            setattr(self.panel, flag, True)
            real_wait = D.wait_loaded
            with mock.patch.object(D, 'probe', return_value=True), \
                    mock.patch.object(D, 'wait_loaded', lambda b, before, timeout=10, off=None: real_wait(b, before, 0.3, off)):
                with self.assertRaises(D.DeployError, msg=flag) as ctx:
                    SV.reinstall()
            self.assertIn('没有加载新的配置', str(ctx.exception))
            self.assertEqual(good, {p: p.read_bytes() for p in self.lua.rglob('*') if p.is_file()}, flag)
            setattr(self.panel, flag, False)
            SV.remove()

    def test_uninstall_confirms_reload(self):
        self._loading()
        with mock.patch.object(D, 'probe', return_value=True):
            SV.set_enabled(True)
        self.panel.later_fragment = True
        real_wait = D.wait_loaded
        with mock.patch.object(D, 'wait_loaded', lambda b, before, timeout=10, off=None: real_wait(b, before, 0.3, off)):
            with self.assertRaises(D.DeployError):
                SV.remove()
        self.assertTrue(D.installed())  # restored: the live config still has the engine

    @unittest.skipUnless(os.path.isfile(NGINX) and os.geteuid() == 0, 'needs OpenResty')
    def test_probe_with_real_openresty(self):
        D.prepare_dirs()
        self.assertTrue(D.probe(NGINX, D._render()))
        src = D._render()
        for bad in (src.replace('local M = {}', 'local M = {', 1),
                    src.replace('local M = {}', 'local M = {}\nerror("broken build")', 1),
                    src.replace('function M.init_worker()', 'function M.init_worker()\n    error("broken worker")', 1),
                    src.replace('local function check()', 'local function check()\n    error("broken check")', 1)):
            with self.assertRaises(D.DeployError):
                D.probe(NGINX, bad)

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
