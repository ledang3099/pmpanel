# coding:utf-8
"""Install the Lua engine into the panel's OpenResty and publish policies.

Hook layout (merged by ``mw.opLuaMakeAll()``)::

    <server>/web_conf/nginx/lua/pm_waf/engine.lua
    <server>/web_conf/nginx/lua/init_by_lua_file/pm_waf.lua
    <server>/web_conf/nginx/lua/init_worker_by_lua_file/pm_waf.lua
    <server>/web_conf/nginx/lua/access_by_lua_file/pm_waf.lua
    <server>/web_conf/nginx/vhost/0.pm_waf.conf      (lua_shared_dict)

Policies are published to ``<runtime>/run/active.json``; the engine reloads
them within two seconds, so rule changes need no OpenResty reload. Installing
or removing the hooks runs ``nginx -t`` and reloads; on any failure every file
is restored to its previous content.
"""
import json
import os
import pwd
import grp
import re
import secrets
import stat
from pathlib import Path

from . import store

DICTS = ('# 由 PM 面板生成: 网站防火墙共享内存\n'
         'lua_shared_dict pm_waf_cc 32m;\n'
         'lua_shared_dict pm_waf_ban 16m;\n'
         'lua_shared_dict pm_waf_limit 32m;\n'
         'lua_shared_dict pm_waf_stat 1m;\n')
PRELOAD = 'package.loaded["pmpanel_waf"] = assert(loadfile("%s"))()\n'
# Each phase file is a concatenation of every plugin's fragments; an error in
# another fragment stops the rest of that file, so the worker and access hooks
# load the engine themselves when the init hook did not run.
LOADER = '''local engine = package.loaded["pmpanel_waf"]
    if not engine then
        local chunk = loadfile("%s")
        local ok, mod = pcall(chunk or error)
        if ok and type(mod) == "table" then
            engine = mod
            package.loaded["pmpanel_waf"] = mod
        end
    end
'''
WORKER = '''do
    %s    if engine then engine.init_worker() end
end
'''
ACCESS = '''do
    %s    if engine then
        local status = engine.check()
        if status then return ngx.exit(status) end
    end
end
'''
SAFE_PATH = re.compile(r'^/[A-Za-z0-9_./-]+$')


class DeployError(RuntimeError):
    pass


def server_dir():
    return Path(os.environ.get('PM_WAF_SERVER') or '/www/server')


def lua_dir():
    return server_dir() / 'web_conf/nginx/lua'


def hook_paths():
    lua = lua_dir()
    return {
        'engine': lua / 'pm_waf/engine.lua',
        'init': lua / 'init_by_lua_file/pm_waf.lua',
        'worker': lua / 'init_worker_by_lua_file/pm_waf.lua',
        'access': lua / 'access_by_lua_file/pm_waf.lua',
        'conf': server_dir() / 'web_conf/nginx/vhost/0.pm_waf.conf',
    }


def merged_paths():
    lua = lua_dir()
    return [lua / 'lua.conf'] + [lua / (p + '.lua') for p in
                                 ('init_by_lua_file', 'init_worker_by_lua_file', 'access_by_lua_file')]


def run_dir():
    return store.path('run')


def events_dir():
    return store.path('events')


def engine_source():
    return (Path(__file__).resolve().parents[2] / 'misc/waf/engine.lua').read_text(encoding='utf-8')


def worker_user():
    """User of the OpenResty worker processes (owner of the event directory)."""
    conf = server_dir() / 'openresty/nginx/conf/nginx.conf'
    name = 'www'
    try:
        m = re.search(r'(?m)^\s*user\s+([A-Za-z0-9_.-]+)', conf.read_text(encoding='utf-8', errors='ignore'))
        if m:
            name = m.group(1)
    except OSError:
        pass
    try:
        return pwd.getpwnam(name)
    except KeyError:
        return None


def prepare_dirs():
    base = store.ensure()
    os.chmod(str(base), 0o711)
    run = run_dir()
    run.mkdir(mode=0o755, exist_ok=True)
    os.chmod(str(run), 0o755)
    ev = events_dir()
    ev.mkdir(mode=0o750, exist_ok=True)
    user = worker_user()
    if os.geteuid() == 0:
        if user is None:
            try:
                user = pwd.getpwnam('nobody')
            except KeyError:
                raise DeployError('找不到 OpenResty worker 用户, 无法设置日志目录权限')
        os.chown(str(ev), user.pw_uid, user.pw_gid)
    os.chmod(str(ev), 0o750)
    return run, ev


def publish(compiled):
    """Write active.json for the running engine (no reload)."""
    run, _ = prepare_dirs()
    store.atomic_write(run / 'active.json', json.dumps(compiled, ensure_ascii=False, separators=(',', ':')), 0o644)
    geo = store.path('geo.json')
    if geo.is_file():
        store.atomic_write(run / 'geo.json', geo.read_bytes(), 0o644)
    store.atomic_write(run / 'active.ver', '%s-%s' % (compiled.get('ver', 0), secrets.token_hex(4)), 0o644)


def snapshot(paths):
    out = {}
    for p in paths:
        p = Path(p)
        if p.is_symlink():
            raise DeployError('拒绝处理符号链接: %s' % p)
        out[p] = (p.read_bytes(), stat.S_IMODE(p.stat().st_mode)) if p.is_file() else None
    return out


def restore(saved):
    for p, value in saved.items():
        if value is None:
            if p.exists() or p.is_symlink():
                p.unlink()
        else:
            store.atomic_write(p, value[0], value[1])


def installed():
    hooks = hook_paths()
    return all(hooks[k].is_file() for k in ('init', 'worker', 'access', 'conf', 'engine'))


def _render():
    run, ev = str(run_dir()), str(events_dir())
    for p in (run, ev):
        if not SAFE_PATH.match(p):
            raise DeployError('运行目录包含不支持的字符: %s' % p)
    return engine_source().replace('__PM_WAF_RUN__', run).replace('__PM_WAF_EVENTS__', ev)


def install(make_lua, reload_web):
    """Write the hooks, merge the Lua phases and reload OpenResty (rollback on failure)."""
    if not (lua_dir() / 'lua.conf').is_file():
        raise DeployError('未检测到 OpenResty 或面板 Lua 接入配置(请先在应用市场安装 OpenResty)')
    hooks = hook_paths()
    saved = snapshot(list(hooks.values()) + merged_paths())
    try:
        prepare_dirs()
        store.atomic_write(hooks['engine'], _render(), 0o644)
        store.atomic_write(hooks['init'], PRELOAD % hooks['engine'], 0o644)
        loader = LOADER % hooks['engine']
        store.atomic_write(hooks['worker'], WORKER % loader, 0o644)
        store.atomic_write(hooks['access'], ACCESS % loader, 0o644)
        store.atomic_write(hooks['conf'], DICTS, 0o644)
        make_lua()
        reload_web()
    except Exception as e:
        # the merged phase files are part of the snapshot, so restoring is enough
        restore(saved)
        try:
            reload_web()
        except Exception:
            pass
        raise DeployError('部署失败, 已恢复原配置: %s' % e)


def uninstall(make_lua, reload_web):
    hooks = hook_paths()
    saved = snapshot(list(hooks.values()) + merged_paths())
    try:
        for p in hooks.values():
            if p.exists():
                p.unlink()
        make_lua()
        reload_web()
    except Exception as e:
        restore(saved)
        raise DeployError('卸载失败, 已恢复原配置: %s' % e)


def engine_outdated():
    p = hook_paths()['engine']
    try:
        return p.read_text(encoding='utf-8') != _render()
    except (OSError, DeployError):
        return True


def conflicts():
    """Other request-inspection engines active on the same OpenResty."""
    lua = lua_dir()
    out = []
    if (lua / 'access_by_lua_file/opwaf_init.lua').is_file():
        out.append('OP 防火墙')
    if (server_dir() / 'web_conf/nginx/vhost/0.modsecurity.conf').is_file():
        out.append('ModSecurity 防火墙')
    return out


def diagnose(nginx_test=None):
    hooks = hook_paths()
    run = run_dir()
    info = {
        'openresty': (server_dir() / 'openresty/nginx/sbin/nginx').is_file(),
        'lua_conf': (lua_dir() / 'lua.conf').is_file(),
        'hooks': {k: v.is_file() for k, v in hooks.items()},
        'installed': installed(),
        'outdated': installed() and engine_outdated(),
        'policy': (run / 'active.json').is_file(),
        'conflicts': conflicts(),
        'events_writable': False,
    }
    ev = events_dir()
    user = worker_user()
    if ev.is_dir():
        st = ev.stat()
        info['events_writable'] = bool(user and st.st_uid == user.pw_uid) or bool(st.st_mode & 0o002)
    info['worker_user'] = user.pw_name if user else ''
    if nginx_test is not None:
        info['nginx_test'] = nginx_test()
    stats = events_dir() / 'stats.json'
    info['engine_alive'] = stats.is_file() and stats.stat().st_mtime > __import__('time').time() - 30
    return info
