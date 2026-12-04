"""PmPanel control plane for OP WAF 1.0."""
from contextlib import contextmanager
from datetime import date, timedelta
import fcntl
import grp
import json
import os
import re
from pathlib import Path
import stat
import sys
import tempfile

plugin = Path(__file__).resolve().parent
if Path("web").is_dir():
    os.chdir("web")
sys.path.insert(0, os.getcwd())
sys.path.insert(0, str(plugin / "v1"))
from core import mw
from policy import DEFAULT, normalize, compile_policy
from utils.site_acme import reload_openresty

server = Path(mw.getServerDir())
runtime = server / "op_waf_v1"
legacy = server / "op_waf"
lua = server / "web_conf/nginx/lua"
site_root = lua.parent / "vhost"
conf = site_root / "opwaf.conf"
preload = lua / "init_by_lua_file/waf_init_preload.lua"
worker = lua / "init_worker_by_lua_file/opwaf_init_worker.lua"
access = lua / "access_by_lua_file/opwaf_init.lua"
config = runtime / "policy.json"
active = runtime / "active.json"
deploy = runtime / "engine.lua"
version = legacy / "version.pl"
HOOKS = (preload, worker, access, conf)
OUTPUTS = tuple(lua / file for file in ("lua.conf", "init_by_lua_file.lua", "init_worker_by_lua_file.lua",
                                        "access_by_lua_file.lua"))
DICT = """# OP WAF 1.0
lua_shared_dict opwaf_rate 16m;
lua_shared_dict opwaf_audit 1m;
"""


def getArgs():
    '''解析插件参数。面板会把插件页面传来的 JSON 对象转成 key:value 参数列表(每个字段一项, 值里可含逗号、冒号、空格);
    兼容旧格式: 单个 "{k1:v1,k2:v2}" 字符串(不带 "字段名:" 前缀的片段属于上一个字段的值)。'''
    args = sys.argv[2:]
    tmp = {}
    key_re = re.compile(r'^\s*([A-Za-z_][A-Za-z0-9_]*):(.*)$', re.S)
    if args and not args[0].lstrip().startswith('{') and all(key_re.match(a) for a in args):
        for a in args:
            m = key_re.match(a)
            tmp[m.group(1)] = m.group(2)
        return tmp
    body = ' '.join(args).strip()
    if body.startswith('{'):
        body = body[1:]
    if body.endswith('}'):
        body = body[:-1]
    if body.strip() == '':
        return tmp
    key = None
    for part in body.split(','):
        m = key_re.match(part)
        if m:
            key = m.group(1)
            tmp[key] = m.group(2)
        elif key is not None:
            tmp[key] += ',' + part
    return tmp


def atomic(path, content, mode=0o644):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        temp = Path(tmp.name)
        try:
            tmp.write(content)
            tmp.flush()
            os.fchmod(tmp.fileno(), mode)
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)


def put(path, text, mode=0o644):
    atomic(path, text.encode("utf-8"), mode)


def snapshot(paths):
    return {path: (path.read_bytes(), stat.S_IMODE(path.stat().st_mode))
            if path.is_file() else None for path in paths}


def restore(saved):
    for path, value in saved.items():
        if value is None:
            path.unlink(missing_ok=True)
        else:
            atomic(path, *value)


@contextmanager
def locked():
    runtime.mkdir(mode=0o755, exist_ok=True)
    fd = os.open(runtime / ".lock", os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as file:
        fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def makeOpDstRunLua(conf_reload=False):
    """Regenerate Lua for legacy panel migrations until the operator upgrades."""
    if (runtime / "libinjection.so").is_file():
        return
    sys.path.insert(0, str(plugin))
    import op_waf_index
    op_waf_index.makeOpDstRunLua(conf_reload)


def sites():
    return [row["name"] for row in mw.M("sites").field("name").order("name").select() or []]


def load():
    if config.is_file():
        return json.loads(config.read_text(encoding="utf-8"))
    return {"global": DEFAULT.copy(), "sites": {}}


def installed():
    return active.is_file() and conf.is_file() and access.is_file()


def apply(data, enabled):
    saved = snapshot((*HOOKS, *OUTPUTS, config, active, deploy, version))
    try:
        if enabled:
            if not (runtime / "libinjection.so").is_file():
                raise ValueError("请先安装 OP 防火墙 1.0")
            if not (lua / "lua.conf").is_file():
                raise ValueError("OpenResty 的面板 Lua 接入配置不存在")
            if not str(runtime).startswith("/") or any(c in str(runtime) for c in '"\\\n\r'):
                raise ValueError("运行目录含有不支持的字符")
            effective = {name: compile_policy(data["sites"].get(name, data["global"])) for name in sites()}
            put(active, json.dumps({"sites": effective}, ensure_ascii=False))
            put(deploy, (plugin / "v1/engine.lua").read_text(encoding="utf-8").replace("__OP_WAF_RUNTIME__", str(runtime)))
            put(conf, DICT)
            put(preload, f'package.loaded["pmpanel_op_waf"] = assert(loadfile("{deploy}"))()\n')
            put(access, '''do
    local engine = package.loaded["pmpanel_op_waf"]
    if engine then
        local ok, status = pcall(engine.check)
        if ok and status then return ngx.exit(status) end
        if not ok then ngx.log(ngx.ERR, "OP WAF: request inspection failed: ", status) end
    end
end
''')
            worker.unlink(missing_ok=True)
        else:
            for path in HOOKS:
                path.unlink(missing_ok=True)
        mw.opLuaMakeAll()
        reload_openresty(server)
        put(config, json.dumps(data, ensure_ascii=False), 0o600)
        if enabled:
            put(version, "1.0\n")
    except (OSError, RuntimeError, ValueError):
        restore(saved)
        # If the first reload was dispatched but a later persistence step
        # failed, return both the next generation and disk to the old policy.
        try:
            reload_openresty(server)
        except (OSError, RuntimeError):
            pass
        raise


def change(args):
    name = args.get("site", "")
    if name and name not in sites():
        raise ValueError("站点不存在")
    data = load()
    raw = json.loads(args.get("policy", "{}"))
    if name:
        if raw is None:
            data["sites"].pop(name, None)
        else:
            data["sites"][name] = normalize(raw)
    elif raw is not None:
        data["global"] = normalize(raw)
    else:
        raise ValueError("全局策略不能继承")
    if installed():
        apply(data, True)
    else:
        put(config, json.dumps(data, ensure_ascii=False), 0o600)
    return {}


def events(args, clear=False):
    days = max(1, min(30, int(args.get("days", 7))))
    site = args.get("site", "")
    action = args.get("action", "")
    root = runtime / "events"
    cutoff = date.today() - timedelta(days=29)
    for item in root.glob("????-??-??.jsonl"):
        try:
            day = date.fromisoformat(item.stem)
        except ValueError:
            continue
        if day < cutoff:
            item.unlink(missing_ok=True)
    rows, counts = [], {"observe": 0, "block": 0}
    for offset in range(days):
        name = date.today() - timedelta(days=offset)
        path = root / (name.isoformat() + ".jsonl")
        if clear:
            path.unlink(missing_ok=True)
            continue
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            continue
        with os.fdopen(fd, "rb") as file:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                continue
            for _ in range(20000):
                line = file.readline(8192)
                if not line:
                    break
                if not line.endswith(b"\n"):
                    continue
                try:
                    row = json.loads(line)
                except (ValueError, UnicodeError):
                    continue
                if not isinstance(row, dict) or row.get("action") not in ("block", "observe"):
                    continue
                if site and row.get("site") != site or action and row["action"] != action:
                    continue
                counts[row["action"]] += 1
                rows.append(row)
            # Keep the latest 300 rows across scanned days.
            rows.sort(key=lambda row: row["time"] if type(row.get("time")) is int else 0, reverse=True)
            del rows[300:]
    return {"rows": rows, "counts": counts}


def dispatch(function, args):
    if function == "upgrade_check":
        old_release = version.is_file() and version.read_text(encoding="utf-8").strip() == "0.4.1"
        return mw.returnJson(old_release, "ok", "1.0" if old_release else "")
    if function == "status":
        return "start" if installed() else "stop"
    if function == "install_pre_inspection":
        if sys.platform != "linux":
            return "OP 防火墙 1.0 需要 Linux 和 OpenResty"
        return "ok" if (lua / "lua.conf").is_file() else "请先安装 OpenResty"
    if function == "inspect":
        return mw.returnJson(True, "ok", {"enabled": installed(), "policy": load(), "sites": sites()})
    if function == "reload_hook" and not installed():
        return "ok"
    with locked():
        if function == "install":
            group = grp.getgrnam("www").gr_gid
            event_dir = runtime / "events"
            event_dir.mkdir(mode=0o770, exist_ok=True)
            os.chown(event_dir, 0, group)
            event_dir.chmod(0o2770)
            apply(load(), True)
        elif function in ("start", "restart", "reload", "reload_hook"):
            apply(load(), True)
        elif function in ("stop", "uninstall"):
            if any(path.is_file() for path in HOOKS):
                apply(load(), False)
            if function == "uninstall":
                version.unlink(missing_ok=True)
        elif function == "save_policy":
            change(args)
            mw.writeLog("OP防火墙", "更新策略 " + (args.get("site") or "全局"))
            return mw.returnJson(True, "已保存", {})
        elif function == "events":
            return mw.returnJson(True, "ok", events(args))
        elif function == "clear_events":
            if args.get("confirm") != "clear":
                raise ValueError("请确认清理日志")
            events(args, clear=True)
            mw.writeLog("OP防火墙", "清理防火墙事件")
            return mw.returnJson(True, "已清理", {})
        else:
            raise ValueError("无效的防火墙操作")
    return "ok"


if __name__ == "__main__":
    function = sys.argv[1] if len(sys.argv) > 1 else ""
    try:
        # The software manager may provide a version token for service actions.
        if len(sys.argv) > 2 and re.fullmatch(r"\d+(?:\.\d+)+", sys.argv[2]):
            del sys.argv[2]
        print(dispatch(function, getArgs()))
    except (OSError, RuntimeError, ValueError, KeyError, TypeError) as error:
        if function in ("inspect", "save_policy", "events", "clear_events"):
            print(mw.returnJson(False, str(error)))
        elif function == "install":
            print(str(error), file=sys.stderr)
            sys.exit(1)
        else:
            print(str(error))
