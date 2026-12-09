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
import shutil
import socket
import stat
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import store

DICTS = ('# 由 PM 面板生成: 网站防火墙共享内存\n'
         'lua_shared_dict pm_waf_cc 32m;\n'
         'lua_shared_dict pm_waf_ban 16m;\n'
         'lua_shared_dict pm_waf_limit 32m;\n'
         'lua_shared_dict pm_waf_stat 1m;\n')
# Runs in the OpenResty master on every real config load (start / reload; ``nginx -t``
# does not run init_by_lua). The marker tells the panel that the new hooks were
# actually loaded: a failing init_by_lua makes a reload keep the old config
# while the signal itself still exits 0.
PRELOAD = '''package.loaded["pmpanel_waf"] = assert(loadfile("%(engine)s"))()
do
    local f = io.open("%(marker)s", "w")
    if f then f:write("%(build)s") f:close() end
end
'''
BUILD_RE = re.compile(r'f:write\("([0-9a-f]{16})"\)')
PROBE_CONF = '''daemon off;
master_process off;
worker_processes 1;
error_log @TMP@/logs/error.log error;
pid @TMP@/logs/nginx.pid;
events { worker_connections 64; }
http {
    access_log off;
    client_body_temp_path @TMP@/tmp/body;
    proxy_temp_path @TMP@/tmp/proxy;
    fastcgi_temp_path @TMP@/tmp/fastcgi;
    uwsgi_temp_path @TMP@/tmp/uwsgi;
    scgi_temp_path @TMP@/tmp/scgi;
    lua_package_path "@LUA@/?.lua;@LUALIB@/?.lua;;";
    lua_package_cpath "@LUA@/?.so;@LUALIB@/?.so;;";
@DICTS@
    init_by_lua_block {
        package.loaded["pmpanel_waf"] = assert(loadfile("@ENGINE@"))()
    }
    init_worker_by_lua_block {
        local ok, err = pcall(package.loaded["pmpanel_waf"].init_worker)
        package.loaded["pm_waf_probe"] = ok and "ok" or ("init_worker: " .. tostring(err))
    }
    server {
        listen 127.0.0.1:@PORT@;
        server_name @SITE@;
        location = /__pm_waf_probe {
            content_by_lua_block {
                local state = package.loaded["pm_waf_probe"] or "init_worker: not run"
                if state ~= "ok" then ngx.status = 500 ngx.say(state) return end
                local ok, err = pcall(package.loaded["pmpanel_waf"].check)
                if not ok then ngx.status = 500 ngx.say("check: ", tostring(err)) return end
                ngx.say("ok")
            }
        }
    }
}
'''
SITE_RE = re.compile(r'^[A-Za-z0-9*._-]{1,253}$')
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


def marker_path():
    return run_dir() / 'loaded'


def _render(run=None, ev=None):
    run, ev = str(run or run_dir()), str(ev or events_dir())
    for p in (run, ev):
        if not SAFE_PATH.match(p):
            raise DeployError('运行目录包含不支持的字符: %s' % p)
    return engine_source().replace('__PM_WAF_RUN__', run).replace('__PM_WAF_EVENTS__', ev)


def _free_port():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]
    finally:
        s.close()


def _log_tail(path, limit=600):
    try:
        lines = Path(path).read_text(encoding='utf-8', errors='replace').splitlines()
    except OSError:
        return ''
    keep = [l for l in lines if '[notice]' not in l and '[info]' not in l and l.strip()]
    return '\n'.join(keep)[-limit:]


def probe(nginx, source, site='_', timeout=10):
    """Start a throw-away OpenResty with the new engine (own prefix, port, runtime
    copies) and make one request through it: the engine must load, run
    init_worker and check() without error. Nothing of the live setup is touched.
    Raises DeployError with the reason."""
    nginx = str(nginx)
    if not os.path.isfile(nginx):
        raise DeployError('未找到 OpenResty: %s' % nginx)
    tmp = tempfile.mkdtemp(prefix='pm_waf_probe_')
    proc = None
    try:
        for d in ('conf', 'logs', 'tmp', 'run', 'events'):
            os.mkdir(os.path.join(tmp, d), 0o700)
        if not SAFE_PATH.match(tmp):
            raise DeployError('临时目录包含不支持的字符: %s' % tmp)
        live_run = run_dir()
        if live_run.is_dir():
            for name in ('active.json', 'active.ver', 'geo.json'):
                f = live_run / name
                if f.is_file() and not f.is_symlink():
                    shutil.copyfile(str(f), os.path.join(tmp, 'run', name))
        engine = os.path.join(tmp, 'engine.lua')
        with open(engine, 'w', encoding='utf-8') as f:
            f.write(source.replace(str(run_dir()), tmp + '/run').replace(str(events_dir()), tmp + '/events'))
        port = _free_port()
        lualib = server_dir() / 'openresty/lualib'
        conf = (PROBE_CONF.replace('@TMP@', tmp).replace('@LUA@', str(lua_dir())).replace('@LUALIB@', str(lualib))
                .replace('@DICTS@', DICTS).replace('@ENGINE@', engine).replace('@PORT@', str(port))
                .replace('@SITE@', site if SITE_RE.match(site or '') else '_'))
        conf_path = os.path.join(tmp, 'conf', 'nginx.conf')
        with open(conf_path, 'w', encoding='utf-8') as f:
            f.write(conf)
        proc = subprocess.Popen([nginx, '-p', tmp + '/', '-c', conf_path], stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        req = urllib.request.Request('http://127.0.0.1:%d/__pm_waf_probe' % port, headers={'Host': site or '_'})
        deadline = time.time() + timeout
        while time.time() < deadline:
            if proc.poll() is not None:
                out = proc.stdout.read().decode('utf-8', 'replace') if proc.stdout else ''
                raise DeployError('新引擎无法启动 OpenResty(退出码 %d): %s' % (
                    proc.returncode, (_log_tail(os.path.join(tmp, 'logs/error.log')) or out).strip()[-600:]))
            try:
                with opener.open(req, timeout=2) as resp:
                    body = resp.read(2000).decode('utf-8', 'replace').strip()
                if body == 'ok':
                    # the engine fails open and only logs its own errors: those count as failures here
                    log = _log_tail(os.path.join(tmp, 'logs/error.log'), 4000)
                    # rule/policy problems (bad user regex, policy file) are reported elsewhere and handled
                    bad = [l for l in log.splitlines() if 'pm_waf' in l and ('[error]' in l or '[crit]' in l)
                           and 'bad pattern' not in l and 'invalid policy' not in l]
                    if bad:
                        raise DeployError('新引擎自检时报错: %s' % '\n'.join(bad)[-600:])
                    return True
                raise DeployError('新引擎自检失败: %s' % body[:600])
            except urllib.error.HTTPError as e:
                body = e.read(2000).decode('utf-8', 'replace').strip()
                raise DeployError('新引擎自检失败: %s %s' % (
                    body[:400], _log_tail(os.path.join(tmp, 'logs/error.log'), 300)))
            except (urllib.error.URLError, OSError):
                time.sleep(0.2)
        raise DeployError('新引擎自检超时: %s' % _log_tail(os.path.join(tmp, 'logs/error.log')))
    finally:
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(5)
        if proc is not None and proc.stdout:
            proc.stdout.close()
        shutil.rmtree(tmp, ignore_errors=True)


def master_pid():
    conf = server_dir() / 'openresty/nginx/conf/nginx.conf'
    pid_file = server_dir() / 'openresty/nginx/logs/nginx.pid'
    try:
        m = re.search(r'(?m)^\s*pid\s+([^;\s]+)\s*;', conf.read_text(encoding='utf-8', errors='ignore'))
        if m:
            pid_file = Path(m.group(1)) if m.group(1).startswith('/') else server_dir() / 'openresty/nginx' / m.group(1)
    except OSError:
        pass
    try:
        pid = int(pid_file.read_text().strip())
        os.kill(pid, 0)
        return pid
    except (OSError, ValueError):
        return 0


def worker_pids(master=None):
    """Live worker processes of the OpenResty master (not those shutting down)."""
    master = master or master_pid()
    out = set()
    if not master:
        return out
    for name in os.listdir('/proc'):
        if not name.isdigit():
            continue
        try:
            with open('/proc/%s/stat' % name, 'rb') as f:
                fields = f.read().rsplit(b')', 1)[1].split()
            if int(fields[1]) != master:
                continue
            with open('/proc/%s/cmdline' % name, 'rb') as f:
                cmd = f.read().replace(b'\0', b' ')
        except (OSError, IndexError, ValueError):
            continue
        if b'worker process' in cmd and b'shutting down' not in cmd:
            out.add(int(name))
    return out


def _error_log():
    return server_dir() / 'openresty/nginx/logs/error.log'


def _log_size():
    try:
        return _error_log().stat().st_size
    except OSError:
        return 0


def _log_since(offset, limit=4000):
    try:
        with open(str(_error_log()), 'rb') as f:
            f.seek(offset if offset <= f.seek(0, 2) else 0)
            return f.read(limit * 4).decode('utf-8', 'replace')[-limit:]
    except OSError:
        return ''


def wait_loaded(build, before, timeout=10, log_offset=None):
    """After a reload: the master must have started a new generation of workers
    (a config that fails to initialise - in any plugin's fragment - starts none)
    and the init hook must have recorded this build during that load."""
    deadline = time.time() + timeout
    new = set()
    while time.time() < deadline:
        new = worker_pids() - set(before or ())
        try:
            marker = marker_path().read_text().strip()
        except OSError:
            marker = ''
        if new and (build is None or marker == build):
            return True
        time.sleep(0.25)
    # only what this reload wrote (the panel's OpenResty may log at "crit", then nothing shows)
    text = _log_since(log_offset) if log_offset is not None else ''
    detail = '\n'.join(l for l in text.splitlines() if '[notice]' not in l and '[info]' not in l
                       and l.strip())[-400:]
    reason = '没有启动新的 worker' if not new else '新 worker 没有加载本次部署的钩子'
    raise DeployError('OpenResty 没有加载新的配置(%s, 重载未生效, 可能是某个 Lua 片段初始化失败)%s' % (
        reason, ': ' + detail if detail else ''))


def deployed_build():
    try:
        m = BUILD_RE.search(hook_paths()['init'].read_text(encoding='utf-8'))
    except OSError:
        return ''
    return m.group(1) if m else ''


def loaded_build():
    try:
        return marker_path().read_text().strip()
    except OSError:
        return ''


def install(make_lua, reload_web, nginx=None, site='_', wait=10):
    """Write the hooks, merge the Lua phases and reload OpenResty (rollback on failure).

    With ``nginx`` (the OpenResty binary) the new engine is first tried in a
    separate OpenResty instance, and after the reload the live master must
    report loading this build; otherwise everything is restored."""
    if not (lua_dir() / 'lua.conf').is_file():
        raise DeployError('未检测到 OpenResty 或面板 Lua 接入配置(请先在应用市场安装 OpenResty)')
    hooks = hook_paths()
    source = _render()
    build = secrets.token_hex(8)
    if nginx:
        prepare_dirs()
        probe(nginx, source, site)
    saved = snapshot(list(hooks.values()) + merged_paths())
    try:
        prepare_dirs()
        store.atomic_write(hooks['engine'], source, 0o644)
        store.atomic_write(hooks['init'], PRELOAD % {'engine': hooks['engine'], 'marker': marker_path(),
                                                     'build': build}, 0o644)
        loader = LOADER % hooks['engine']
        store.atomic_write(hooks['worker'], WORKER % loader, 0o644)
        store.atomic_write(hooks['access'], ACCESS % loader, 0o644)
        store.atomic_write(hooks['conf'], DICTS, 0o644)
        make_lua()
        before, offset = (worker_pids(), _log_size()) if nginx else (None, None)
        reload_web()
        if nginx:
            wait_loaded(build, before, wait, offset)
    except Exception as e:
        # the merged phase files are part of the snapshot, so restoring is enough
        restore(saved)
        try:
            reload_web()
        except Exception:
            pass
        raise DeployError('部署失败, 已恢复原配置: %s' % e)


def uninstall(make_lua, reload_web, nginx=None, wait=10):
    hooks = hook_paths()
    saved = snapshot(list(hooks.values()) + merged_paths())
    try:
        for p in hooks.values():
            if p.exists():
                p.unlink()
        make_lua()
        before, offset = (worker_pids(), _log_size()) if nginx else (None, None)
        reload_web()
        if nginx:
            wait_loaded(None, before, wait, offset)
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
        # the live OpenResty master has loaded the hooks written by the last deploy
        'config_loaded': (loaded_build() == deployed_build()) if installed() and deployed_build() else None,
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
