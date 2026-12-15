# coding:utf-8

# ---------------------------------------------------------------------------------
# PM-Linux面板
# ---------------------------------------------------------------------------------
# Licensed under the Apache License 2.0. See LICENSE and NOTICE.
# ---------------------------------------------------------------------------------

"""
mdserver-web -> pmpanel 原地迁移的数据处理部分, 由 scripts/migrate/mdserver-web.sh 调用。

安全原则: 旧面板目录里的代码一律不复制、不执行, 只读取数据(sqlite 库和少量文本设置),
校验后写入 pmpanel; 计划任务脚本、插件下发的 lua 等"可执行的东西"都由 pmpanel 自己的代码重新生成。

子命令:
  inspect  --old DIR                          输出旧面板概况(JSON), 只读
  convert  --old DIR --new DIR                复制并转换面板数据(只用标准库)
  fixfiles --backup DIR [--dry-run]           替换面板目录外文件里的旧路径, 改前备份
  restore  --backup DIR                       按 manifest 还原 fixfiles 改过的文件
  post     --backup DIR                       在 pmpanel 的 venv 中运行: 重新加密、重建计划任务、
                                              刷新插件 lua、重置管理员密码、驻留检查
  verify   --new DIR --expect FILE            迁移后检查, 输出 JSON, 失败时退出码非 0
"""

import argparse
import datetime
import json
import os
import re
import secrets
import shutil
import sqlite3
import stat
import string
import subprocess
import sys

OLD_PANEL = '/www/server/mdserver-web'
NEW_PANEL = '/www/server/pmpanel'
SERVER_DIR = '/www/server'

OLD_KEY = 'mdserver-web'
NEW_KEY = 'pmpanel'

# 从旧 data/ 目录允许复制的文本设置文件(其余一律不复制)
ALLOWED_DATA_FILES = {
    'port.pl', 'ipv6.pl', 'iplist.txt', 'language.pl', 'osname.pl',
}
MAX_TEXT_FILE = 64 * 1024

# 面板目录外, 需要替换旧路径的扫描范围
SCAN_ROOTS = [
    SERVER_DIR,
    '/etc/init.d', '/etc/rc.d/init.d',
    '/etc/systemd/system', '/lib/systemd/system', '/usr/lib/systemd/system',
    '/etc/supervisor', '/etc/supervisord.d', '/etc/supervisord.conf',
    '/etc/cron.d',
]
# root 的 crontab 不做路径替换: 指向旧面板目录的行不是面板生成的, 在 post 阶段直接删除
# /www/server 下不扫描的目录(数据目录、源码、日志、两个面板本身)
SKIP_DIR_NAMES = {'log', 'logs', 'source', 'recycle_bin', '__pycache__', '.git', 'node_modules'}
SKIP_SERVER_SUBDIRS = {'pmpanel', 'mdserver-web', 'source', 'recycle_bin', 'backup'}
DATA_DIR_PATTERNS = [
    re.compile(r'^/www/server/(mysql[^/]*|mariadb|postgresql|mongodb|redis|valkey|memcached)/(data|var|db)(/|$)'),
]
MAX_SCAN_FILE = 2 * 1024 * 1024

REPLACEMENTS = [
    (OLD_PANEL, NEW_PANEL),
    ('$rootPath/mdserver-web', '$rootPath/pmpanel'),
    ('${rootPath}/mdserver-web', '${rootPath}/pmpanel'),
]


def now():
    return datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')


def out(obj):
    print(json.dumps(obj, ensure_ascii=False, indent=1))


def log(msg):
    sys.stderr.write('[migrate] ' + msg + '\n')
    sys.stderr.flush()


# ------------------------------- 数据库 -------------------------------------------

def sqliteOk(path):
    '''文件必须是完整的 sqlite 库'''
    try:
        with open(path, 'rb') as f:
            if f.read(16) != b'SQLite format 3\x00':
                return False
        conn = sqlite3.connect('file:%s?mode=ro' % path, uri=True)
        try:
            row = conn.execute('PRAGMA integrity_check').fetchone()
            return bool(row) and row[0] == 'ok'
        finally:
            conn.close()
    except (OSError, sqlite3.DatabaseError):
        return False


def tableCols(conn, table):
    return [r[1] for r in conn.execute('PRAGMA table_info(`%s`)' % table)]


def tables(conn):
    return [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]


def execSchema(conn, sql_text):
    '''逐条执行 default.sql; ALTER 重复列、重复索引等错误按 pmpanel 的方式忽略'''
    for stmt in re.split(r';\s*\n', sql_text):
        stmt = stmt.strip()
        if not stmt:
            continue
        try:
            conn.execute(stmt)
        except sqlite3.DatabaseError:
            pass
    conn.commit()


# 0.17.x default.db -> panel.db 的列名映射
OLD_COLUMN_MAP = {
    '*': {'addtime': 'add_time'},
    'crontab': {'urladdress': 'url_address'},
    'users': {'username': 'name'},
    'tasks': {'execstr': 'cmd'},
}
OLD_TABLES = ['backup', 'binding', 'crontab', 'firewall', 'logs', 'sites', 'site_types', 'domain', 'users']


def convertOldDb(old_db, new_db, schema_sql):
    '''把 0.17.x 的 default.db 转换成 pmpanel 的 panel.db'''
    if os.path.exists(new_db):
        os.remove(new_db)
    dst = sqlite3.connect(new_db)
    execSchema(dst, schema_sql)
    src = sqlite3.connect('file:%s?mode=ro' % old_db, uri=True)
    src.row_factory = sqlite3.Row
    stats = {}
    try:
        src_tables = set(tables(src))
        for table in OLD_TABLES:
            if table not in src_tables:
                continue
            dst_cols = set(tableCols(dst, table))
            mapping = dict(OLD_COLUMN_MAP['*'])
            mapping.update(OLD_COLUMN_MAP.get(table, {}))
            n = 0
            for row in src.execute('SELECT * FROM `%s`' % table):
                data = {}
                for k in row.keys():
                    col = mapping.get(k, k)
                    if col in dst_cols:
                        data[col] = row[k]
                if 'update_time' in dst_cols and 'update_time' not in data:
                    data['update_time'] = data.get('add_time') or now()
                if not data:
                    continue
                cols = ','.join('`%s`' % c for c in data)
                marks = ','.join('?' for _ in data)
                # firewall 已有 80/443 种子数据, 端口唯一; 其他表按 id 原样写入
                dst.execute('INSERT OR REPLACE INTO `%s` (%s) VALUES (%s)' % (table, cols, marks), list(data.values()))
                n += 1
            stats[table] = n
        dst.commit()
    finally:
        src.close()
        dst.close()
    return stats


def readSmallText(path):
    try:
        st = os.lstat(path)
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_TEXT_FILE:
        return None
    with open(path, 'rb') as f:
        raw = f.read()
    if b'\x00' in raw:
        return None
    try:
        return raw.decode('utf-8').strip()
    except UnicodeDecodeError:
        return None


DEFAULT_OPTIONS = [
    # (name, value, type) 与 web/admin/setup/option.py 的初始化保持一致
    ('title', 'PM面板', 'common'),
    ('recycle_bin', 'open', 'common'),
    ('template', 'default', 'common'),
    ('ssl_email', '', 'common'),
    ('admin_close', 'no', 'common'),
    ('unauthorized_status', '0', 'common'),
    ('debug', 'close', 'common'),
    ('basic_auth', json.dumps({'open': False}), 'common'),
    ('two_step_verification', json.dumps({'open': False}), 'common'),
    ('display_index', '[]', 'common'),
    ('monitor_status', 'open', 'monitor'),
    ('monitor_day', '30', 'monitor'),
    ('monitor_only_netio', 'open', 'monitor'),
    ('panel_api', json.dumps({'open': False}), 'common'),
    ('backup_path', '/www/backup', 'common'),
    ('site_path', '/www/wwwroot', 'common'),
    ('notify_email', json.dumps({'open': False}), 'notify'),
    ('notify_tgbot', json.dumps({'open': False}), 'notify'),
]


def setOption(conn, name, value, otype='common'):
    row = conn.execute('SELECT id FROM `option` WHERE name=?', (name,)).fetchone()
    if row:
        conn.execute('UPDATE `option` SET value=? WHERE id=?', (value, row[0]))
    else:
        conn.execute('INSERT INTO `option` (name, type, value) VALUES (?,?,?)', (name, otype, value))


def getOption(conn, name, default=None):
    row = conn.execute('SELECT value FROM `option` WHERE name=?', (name,)).fetchone()
    return row[0] if row else default


def importOldSettings(conn, old_data):
    '''0.17.x 把面板设置存在 data/*.pl; 只导入能校验的项, 其余用 pmpanel 默认值'''
    report = {}
    for name, value, otype in DEFAULT_OPTIONS:
        if getOption(conn, name) is None:
            setOption(conn, name, value, otype)
    setOption(conn, 'server_ip', '')

    def rd(name):
        return readSmallText(os.path.join(old_data, name))

    admin_path = (rd('admin_path.pl') or '').strip('/')
    if re.fullmatch(r'[A-Za-z0-9_\-]{4,32}', admin_path or ''):
        setOption(conn, 'admin_path', admin_path)
        report['admin_path'] = admin_path
    else:
        setOption(conn, 'admin_path', secrets.token_hex(4))
        report['admin_path'] = 'random'

    domain = rd('bind_domain.pl') or ''
    if re.fullmatch(r'[A-Za-z0-9.\-]{1,253}', domain):
        setOption(conn, 'panel_domain', domain.lower())
        report['panel_domain'] = domain.lower()

    for fname, opt in (('site.pl', 'site_path'), ('backup.pl', 'backup_path')):
        v = rd(fname) or ''
        if v.startswith('/') and re.fullmatch(r'[\w./\-]{2,200}', v):
            setOption(conn, opt, v)
            report[opt] = v

    title = rd('title.pl')
    if title and len(title) <= 60 and '<' not in title:
        setOption(conn, 'title', title)
    default_site = rd('default_site.pl')
    if default_site and re.fullmatch(r'[A-Za-z0-9.\-_]{1,253}', default_site):
        setOption(conn, 'default_site', default_site)
    status = rd('unauthorized_status.pl')
    if status in ('0', '404', '403', '401', '416', '408', '400'):
        setOption(conn, 'unauthorized_status', status)
    if os.path.exists(os.path.join(old_data, 'close.pl')):
        setOption(conn, 'admin_close', 'yes')
    # bind_limitip.pl 在 0.17.x 中已停用(相关代码被注释), 不导入为授权 IP, 以免把管理员挡在外面
    # 不迁移: basic_auth.json / auth_secret.pl(两步验证) / api.json / notify.json / hook_*.json
    report['dropped'] = [f for f in ('basic_auth.json', 'auth_secret.pl', 'api.json', 'api_login.txt', 'notify.json',
                                     'tempToken.json', 'bind_limitip.pl') if os.path.exists(os.path.join(old_data, f))]
    return report


def hookFromPlugin(plugins_dir, plugin, tag):
    '''按 web/utils/plugin.py 的 hookInstall 规则, 从 pmpanel 插件的 info.json 取钩子定义'''
    if not plugin or not re.fullmatch(r'[A-Za-z0-9_\-]+', str(plugin)):
        return None
    info_file = os.path.join(plugins_dir, plugin, 'info.json')
    try:
        with open(info_file, encoding='utf-8') as f:
            info = json.load(f)
    except (OSError, ValueError):
        return None
    for h in info.get('hook', []) or []:
        if isinstance(h, dict) and h.get('tag') == tag and isinstance(h.get(tag), dict):
            return h[tag]
        if isinstance(h, str) and h == tag and tag in ('backup', 'database'):
            return info
    return None


def rebuildHooksForInstalled(conn, plugins_dir):
    '''0.17.x 的钩子存在 data/hook_*.json, 不沿用; 按已安装插件从 pmpanel 的 info.json 重新登记'''
    added = []
    try:
        names = sorted(os.listdir(plugins_dir))
    except OSError:
        return added
    for plugin in names:
        try:
            with open(os.path.join(plugins_dir, plugin, 'info.json'), encoding='utf-8') as f:
                info = json.load(f)
        except (OSError, ValueError):
            continue
        checks = str(info.get('checks') or '')
        if not checks or 'VERSION' in checks:
            continue
        path = checks if checks.startswith('/') else '/www/' + checks
        if not os.path.exists(path):
            continue
        for h in info.get('hook', []) or []:
            tag = h.get('tag') if isinstance(h, dict) else (h if h in ('backup', 'database') else None)
            if not tag:
                continue
            fresh = hookFromPlugin(plugins_dir, plugin, tag)
            if fresh is None:
                continue
            cur = getOption(conn, 'hook_' + tag)
            try:
                items = json.loads(cur) if cur else []
            except ValueError:
                items = []
            if fresh not in items:
                items.append(fresh)
                setOption(conn, 'hook_' + tag, json.dumps(items, ensure_ascii=False), 'hook')
                added.append('%s:%s' % (tag, plugin))
    conn.commit()
    return added


def sanitizeDb(conn, plugins_dir):
    '''清掉旧面板可能留下的"钥匙": API 密钥、临时登录、未完成任务、指向不存在插件的钩子'''
    rep = {}
    names = set(tables(conn))
    if 'app' in names:
        rep['app_keys_removed'] = conn.execute('DELETE FROM app').rowcount
    for t in ('temp_login', 'tasks'):
        if t in names:
            rep[t + '_removed'] = conn.execute('DELETE FROM `%s`' % t).rowcount
    if 'option' in names:
        api = getOption(conn, 'panel_api')
        setOption(conn, 'panel_api', json.dumps({'open': False}))
        rep['panel_api_was'] = api
        rep['hooks_removed'] = []
        for name, value in conn.execute("SELECT name, value FROM `option` WHERE name LIKE 'hook_%'").fetchall():
            try:
                items = json.loads(value or '[]')
            except ValueError:
                items = None
            if not isinstance(items, list):
                conn.execute('DELETE FROM `option` WHERE name=?', (name,))
                rep['hooks_removed'].append(name)
                continue
            keep = []
            for it in items:
                plugin = it.get('name') if isinstance(it, dict) else None
                # 钩子内容(菜单、全局静态资源等)会在浏览器里加载, 不沿用旧库里的值,
                # 改用 pmpanel 插件 info.json 中的定义; 找不到就丢弃
                fresh = hookFromPlugin(plugins_dir, plugin, name[len('hook_'):])
                if fresh is not None:
                    if fresh not in keep:
                        keep.append(fresh)
                else:
                    rep['hooks_removed'].append('%s:%s' % (name, plugin))
            setOption(conn, name, json.dumps(keep, ensure_ascii=False), 'hook')
    conn.commit()
    return rep


def rewritePaths(conn):
    '''库里保存的旧面板路径和 mw 命令'''
    rep = {'crontab': 0, 'option': 0}
    names = set(tables(conn))
    if 'crontab' in names:
        cols = set(tableCols(conn, 'crontab'))
        for cid, name, sbody, sname in conn.execute('SELECT id, name, sbody, sname FROM crontab').fetchall():
            nb = sbody or ''
            for a, b in REPLACEMENTS:
                nb = nb.replace(a, b)
            # 面板自动更新任务: mw update -> pm update
            nb = re.sub(r'(?m)^(\s*)mw(\s+update\s*)$', r'\1pm\2', nb)
            ns = (sname or '').replace(OLD_PANEL, NEW_PANEL)
            if nb != (sbody or '') or ns != (sname or ''):
                conn.execute('UPDATE crontab SET sbody=?, sname=? WHERE id=?', (nb, ns, cid))
                rep['crontab'] += 1
        if 'url_address' in cols:
            pass
    if 'option' in names:
        for oid, value in conn.execute('SELECT id, value FROM `option`').fetchall():
            if value and OLD_PANEL in value:
                conn.execute('UPDATE `option` SET value=? WHERE id=?', (value.replace(OLD_PANEL, NEW_PANEL), oid))
                rep['option'] += 1
    conn.commit()
    return rep


def userInfo(conn):
    try:
        row = conn.execute('SELECT id, name FROM users ORDER BY id LIMIT 1').fetchone()
    except sqlite3.DatabaseError:
        return None
    return {'id': row[0], 'name': row[1]} if row else None


def counts(db):
    res = {}
    if not db or not os.path.exists(db):
        return res
    conn = sqlite3.connect('file:%s?mode=ro' % db, uri=True)
    try:
        names = set(tables(conn))
        for t in ('sites', 'domain', 'binding', 'crontab', 'backup', 'users', 'firewall'):
            if t in names:
                res[t] = conn.execute('SELECT COUNT(*) FROM `%s`' % t).fetchone()[0]
    finally:
        conn.close()
    return res


# ------------------------------- inspect ------------------------------------------

def detectLayout(old):
    data = os.path.join(old, 'data')
    if os.path.exists(os.path.join(data, 'panel.db')):
        return 'new', os.path.join(data, 'panel.db')
    if os.path.exists(os.path.join(data, 'default.db')):
        return 'old', os.path.join(data, 'default.db')
    return 'unknown', None


def pluginDbCounts():
    res = {}
    for name, rel, table in (('mysql', 'mysql/mysql.db', 'databases'), ('mariadb', 'mariadb/mariadb.db', 'databases'),
                             ('mysql-community', 'mysql-community/mysql.db', 'databases'),
                             ('postgresql', 'postgresql/pgsql.db', 'databases'),
                             ('mongodb', 'mongodb/mongodb.db', 'databases'),
                             ('pureftp', 'pureftp/ftps.db', 'ftps')):
        p = os.path.join(SERVER_DIR, rel)
        if not os.path.exists(p):
            continue
        try:
            conn = sqlite3.connect('file:%s?mode=ro' % p, uri=True)
            try:
                res[name] = conn.execute('SELECT COUNT(*) FROM `%s`' % table).fetchone()[0]
            finally:
                conn.close()
        except sqlite3.DatabaseError:
            res[name] = 'unreadable'
    return res


def installedSoftware():
    res = []
    try:
        for name in sorted(os.listdir(SERVER_DIR)):
            if name in SKIP_SERVER_SUBDIRS or name in ('web_conf', 'cron', 'lib', 'source'):
                continue
            p = os.path.join(SERVER_DIR, name)
            if not os.path.isdir(p) or os.path.islink(p):
                continue
            ver = readSmallText(os.path.join(p, 'version.pl'))
            if name == 'php':
                vers = sorted(v for v in os.listdir(p) if os.path.exists(os.path.join(p, v, 'bin', 'php')))
                res.append({'name': 'php', 'versions': vers})
            else:
                res.append({'name': name, 'version': ver or ''})
    except OSError:
        pass
    return res


def cmdInspect(a):
    layout, db = detectLayout(a.old)
    info = {
        'old': a.old,
        'layout': layout,
        'db': db,
        'db_ok': bool(db) and sqliteOk(db),
        'counts': counts(db) if db else {},
        'plugin_dbs': pluginDbCounts(),
        'software': installedSoftware(),
        'old_path_files': [p for p, _ in scanFiles(dry=True)][:500],
    }
    if db and info['db_ok']:
        conn = sqlite3.connect('file:%s?mode=ro' % db, uri=True)
        try:
            names = set(tables(conn))
            if 'users' in names:
                col = 'name' if 'name' in tableCols(conn, 'users') else 'username'
                row = conn.execute('SELECT `%s` FROM users ORDER BY id LIMIT 1' % col).fetchone()
                info['username'] = row[0] if row else ''
        finally:
            conn.close()
    out(info)
    return 0


# ------------------------------- convert ------------------------------------------

def cmdConvert(a):
    old_data = os.path.join(a.old, 'data')
    new_data = os.path.join(a.new, 'data')
    os.makedirs(new_data, mode=0o755, exist_ok=True)
    schema = os.path.join(a.new, 'web/admin/setup/sql/default.sql')
    with open(schema, encoding='utf-8') as f:
        schema_sql = f.read()

    layout, db = detectLayout(a.old)
    report = {'layout': layout, 'time': now()}
    if not db:
        log('找不到旧面板数据库(data/panel.db 或 data/default.db)')
        return 2
    if not sqliteOk(db):
        log('旧面板数据库损坏或不是 sqlite 文件: ' + db)
        return 2

    new_db = os.path.join(new_data, 'panel.db')
    if layout == 'new':
        shutil.copyfile(db, new_db)
        conn = sqlite3.connect(new_db)
        execSchema(conn, schema_sql)   # 补齐 pmpanel 新增的表/列
        # 补齐缺失的默认设置(值已存在的不动)
        for name, value, otype in DEFAULT_OPTIONS:
            if getOption(conn, name) is None:
                setOption(conn, name, value, otype)
        conn.commit()
    else:
        report['tables'] = convertOldDb(db, new_db, schema_sql)
        conn = sqlite3.connect(new_db)
        report['settings'] = importOldSettings(conn, old_data)
        report['hooks_added'] = rebuildHooksForInstalled(conn, os.path.join(a.new, 'plugins'))
    os.chmod(new_db, 0o600)

    try:
        report['sanitize'] = sanitizeDb(conn, os.path.join(a.new, 'plugins'))
        report['paths'] = rewritePaths(conn)
        report['user'] = userInfo(conn)
        if layout == 'new':
            tsv = getOption(conn, 'two_step_verification')
            try:
                report['two_step_open'] = bool(json.loads(tsv or '{}').get('open'))
            except ValueError:
                report['two_step_open'] = False
        conn.commit()
    finally:
        conn.close()

    # 监控数据库: 只在完整时复制
    sys_db = os.path.join(old_data, 'system.db')
    if os.path.exists(sys_db) and sqliteOk(sys_db):
        shutil.copyfile(sys_db, os.path.join(new_data, 'system.db'))
        report['system_db'] = 'copied'

    # 少量文本设置
    copied = []
    for name in sorted(ALLOWED_DATA_FILES):
        v = readSmallText(os.path.join(old_data, name))
        if v is None:
            continue
        if name == 'port.pl' and not (v.isdigit() and 1 <= int(v) <= 65535):
            continue
        if name == 'iplist.txt' and not re.fullmatch(r'[0-9a-fA-F:.\s]*', v):
            continue
        if name in ('ipv6.pl', 'language.pl', 'osname.pl') and not re.fullmatch(r'[\w.\-]{0,40}', v):
            continue
        with open(os.path.join(new_data, name), 'w') as f:
            f.write(v)
        copied.append(name)
    report['data_files'] = copied

    # 面板自身证书: 只复制 PEM 文本
    ssl_copied = []
    for sub in ('local', 'nginx'):
        for name in ('cert.pem', 'private.pem'):
            src = os.path.join(a.old, 'ssl', sub, name)
            v = readSmallText(src)
            if v and v.startswith('-----BEGIN ') and '-----END ' in v:
                dst_dir = os.path.join(a.new, 'ssl', sub)
                os.makedirs(dst_dir, mode=0o700, exist_ok=True)
                dst = os.path.join(dst_dir, name)
                with open(dst, 'w') as f:
                    f.write(v + '\n')
                os.chmod(dst, 0o600)
                ssl_copied.append(sub + '/' + name)
    report['ssl'] = ssl_copied

    with open(os.path.join(new_data, 'migrate_report.json'), 'w') as f:
        json.dump(report, f, ensure_ascii=False, indent=1)
    os.chmod(os.path.join(new_data, 'migrate_report.json'), 0o600)
    out(report)
    return 0


# ------------------------------- fixfiles / restore -------------------------------

def isSkipped(path):
    if path.startswith(SERVER_DIR + '/'):
        rest = path[len(SERVER_DIR) + 1:]
        top = rest.split('/', 1)[0]
        # 两个面板目录及其备份副本(如 mdserver-web.bak)都不扫描
        if top in SKIP_SERVER_SUBDIRS or top.startswith('pmpanel') or top.startswith('mdserver-web'):
            return True
        for pat in DATA_DIR_PATTERNS:
            if pat.match(path):
                return True
    return False


# mw 自己的服务文件在收尾时删除, 不做替换
OLD_SERVICE_FILES = {'/etc/init.d/mw', '/etc/rc.d/init.d/mw'}


def iterCandidateFiles():
    for root in SCAN_ROOTS:
        if not os.path.exists(root):
            continue
        if os.path.isfile(root):
            yield root
            continue
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            if isSkipped(dirpath + '/'):
                dirnames[:] = []
                continue
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIR_NAMES and not isSkipped(os.path.join(dirpath, d) + '/')]
            for fn in filenames:
                if fn.endswith('.log') or fn.endswith('.db') or fn.endswith('.gz'):
                    continue
                path = os.path.join(dirpath, fn)
                if path in OLD_SERVICE_FILES or re.fullmatch(r'mw(-task)?\.service', fn):
                    continue
                yield path


def needsFix(path):
    try:
        st = os.lstat(path)
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_SCAN_FILE or st.st_size == 0:
        return None
    try:
        with open(path, 'rb') as f:
            raw = f.read()
    except OSError:
        return None
    if b'\x00' in raw[:8192] or b'mdserver-web' not in raw:
        return None
    try:
        text = raw.decode('utf-8')
    except UnicodeDecodeError:
        return None
    new = text
    for a, b in REPLACEMENTS:
        new = new.replace(a, b)
    return text, new


def scanFiles(dry=True):
    for path in iterCandidateFiles():
        r = needsFix(path)
        if r is None:
            continue
        yield path, r


def cmdFixfiles(a):
    files_dir = os.path.join(a.backup, 'files')
    os.makedirs(files_dir, mode=0o700, exist_ok=True)
    manifest_path = os.path.join(a.backup, 'manifest.json')
    manifest = []
    if os.path.exists(manifest_path):
        with open(manifest_path) as f:
            manifest = json.load(f)
    changed, remaining = [], []
    for path, (text, new) in scanFiles(dry=a.dry_run):
        if new == text:
            remaining.append(path)
            continue
        if a.dry_run:
            changed.append(path)
            continue
        backup = os.path.join(files_dir, path.lstrip('/'))
        os.makedirs(os.path.dirname(backup), exist_ok=True)
        if not os.path.exists(backup):      # 只保留迁移前的原件
            shutil.copy2(path, backup)
        st = os.stat(path)
        with open(path, 'w', encoding='utf-8') as f:
            f.write(new)
        os.chmod(path, stat.S_IMODE(st.st_mode))
        os.chown(path, st.st_uid, st.st_gid)
        manifest.append({'path': path, 'backup': backup})
        changed.append(path)
        if 'mdserver-web' in new:
            remaining.append(path)
    if not a.dry_run:
        with open(manifest_path, 'w') as f:
            json.dump(manifest, f, ensure_ascii=False, indent=1)
    out({'changed': changed, 'still_mentions_mdserver_web': remaining})
    return 0


def firstEntries(entries):
    '''同一路径可能被多个步骤记录: 以最早的一条(迁移前的状态)为准'''
    first = {}
    for item in entries:
        first.setdefault(item['path'], item)
    return list(first.values())


CRON_SPOOLS = ('/var/spool/cron/crontabs/root', '/var/spool/cron/root')


def reloadCronIfRestored(paths):
    '''还原了 crontab 文件时, 让 cron 重新读取(只改文件内容不会被 Debian/Ubuntu 的 cron 发现)'''
    restored = [p for p in paths if p in CRON_SPOOLS and os.path.isfile(p)]
    for p in restored:
        try:
            os.utime(os.path.dirname(p))
        except OSError:
            pass
    if not restored:
        return
    for unit in ('cron', 'crond'):
        r = subprocess.run(['systemctl', 'try-restart', unit + '.service'],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if r.returncode == 0:
            return


def cmdRestore(a):
    manifest_path = os.path.join(a.backup, 'manifest.json')
    if not os.path.exists(manifest_path):
        out({'restored': []})
        return 0
    with open(manifest_path) as f:
        manifest = json.load(f)
    entries = firstEntries(manifest)
    failed = restoreEntries(entries)
    reloadCronIfRestored([e['path'] for e in entries])
    out({'restored': [e['path'] for e in entries], 'failed': failed})
    return 1 if failed else 0


# ------------------------------- post (pmpanel venv) ------------------------------

def fernet(key):
    import base64
    import hashlib
    from cryptography.fernet import Fernet
    return Fernet(base64.urlsafe_b64encode(hashlib.md5(key.encode('utf-8')).hexdigest().encode('utf-8')))


def recrypt(value):
    '''旧密钥解密, 新密钥加密; 失败返回 None'''
    from cryptography.fernet import InvalidToken
    try:
        plain = fernet(OLD_KEY).decrypt(value.encode('utf-8'))
    except (InvalidToken, ValueError):
        try:
            fernet(NEW_KEY).decrypt(value.encode('utf-8'))
            return value          # 已经是新密钥
        except (InvalidToken, ValueError):
            return None
    return fernet(NEW_KEY).encrypt(plain).decode('utf-8')


def backupFile(backup_dir, path, manifest):
    files_dir = os.path.join(backup_dir, 'files')
    dst = os.path.join(files_dir, path.lstrip('/'))
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    if os.path.exists(path):
        # 同一文件在本次迁移中可能被多个步骤修改: 只保留第一次(迁移前)的原件
        if not os.path.exists(dst):
            shutil.copy2(path, dst)
        manifest.append({'path': path, 'backup': dst})
    else:
        manifest.append({'path': path, 'created': True})


def loadManifest(backup_dir):
    p = os.path.join(backup_dir, 'manifest.json')
    if os.path.exists(p):
        with open(p) as f:
            return json.load(f)
    return []


def saveManifest(backup_dir, manifest):
    with open(os.path.join(backup_dir, 'manifest.json'), 'w') as f:
        json.dump(manifest, f, ensure_ascii=False, indent=1)


def postRecrypt(report, backup_dir, manifest):
    import thisdb
    tsv = thisdb.getOptionByJson('two_step_verification', default={'open': False})
    if isinstance(tsv, dict) and tsv.get('secret'):
        nv = recrypt(tsv['secret'])
        if nv is None:
            tsv = {'open': False}
            report['two_step'] = 'disabled (secret could not be decrypted)'
        else:
            tsv['secret'] = nv
            report['two_step'] = 'kept' if tsv.get('open') else 'kept (off)'
        thisdb.setOption('two_step_verification', json.dumps(tsv))

    host_dir = SERVER_DIR + '/webssh/host'
    hosts = {'ok': [], 'failed': []}
    if os.path.isdir(host_dir):
        for name in sorted(os.listdir(host_dir)):
            info = os.path.join(host_dir, name, 'info.json')
            if not os.path.isfile(info) or os.path.islink(info):
                continue
            with open(info) as f:
                value = f.read().strip()
            nv = recrypt(value)
            if nv is None:
                hosts['failed'].append(name)
                continue
            if nv != value:
                backupFile(backup_dir, info, manifest)
                with open(info, 'w') as f:
                    f.write(nv)
            hosts['ok'].append(name)
    report['webssh_hosts'] = hosts


def postCron(report, backup_dir, manifest):
    import core.mw as mw
    import thisdb
    from utils.crontab import crontab as MwCrontab
    cron = MwCrontab.instance()
    cron_dir = SERVER_DIR + '/cron'
    rows = mw.M('crontab').field('id,name,echo,status,stype,sbody').select() or []
    echos = set()
    shell_tasks = []
    for row in rows:
        echo = str(row.get('echo') or '')
        if not re.fullmatch(r'[A-Za-z0-9_\-]{1,120}', echo):
            continue
        echos.add(echo)
        cron.removeForCrond(echo)
        script = os.path.join(cron_dir, echo)
        if os.path.exists(script):
            backupFile(backup_dir, script, manifest)
            os.remove(script)
        if str(row.get('status')) == '1':
            cron.syncToCrond(row['id'])
        if row.get('stype') == 'toShell' and 'mw_dir=' not in (row.get('sbody') or ''):
            shell_tasks.append({'id': row['id'], 'name': row['name'], 'sbody': (row.get('sbody') or '')[:500]})
    report['cron_regenerated'] = len(echos)
    report['shell_tasks_to_review'] = shell_tasks

    # /www/server/cron 下不属于任何计划任务的脚本: 移到备份目录
    orphans = []
    if os.path.isdir(cron_dir):
        for fn in os.listdir(cron_dir):
            base = fn[:-4] if fn.endswith('.log') else fn
            p = os.path.join(cron_dir, fn)
            if base in echos or not os.path.isfile(p):
                continue
            backupFile(backup_dir, p, manifest)
            os.remove(p)
            orphans.append(fn)
    report['cron_orphans_removed'] = orphans

    # root crontab: 删除指向孤儿脚本的行, 列出其他非面板行(通过 crontab 命令读写, cron 会立即生效)
    import utils.root_crontab as root_crontab
    other = []
    try:
        lines = root_crontab.read().splitlines()
    except Exception as e:
        lines = []
        report['crontab_error'] = str(e)
    keep = []
    removed = []
    for line in lines:
        m = re.search(r'/www/server/cron/([^\s>]+)', line)
        if m and m.group(1) not in echos and not line.lstrip().startswith('#'):
            removed.append(line)
            continue
        if 'mdserver-web' in line:
            removed.append(line)
            continue
        if line.strip() and not line.lstrip().startswith('#') and not m and 'acme.sh' not in line:
            other.append(line)
        keep.append(line)
    if removed:
        for spool in root_crontab.SPOOL_FILES:
            if os.path.isfile(spool):
                backupFile(backup_dir, spool, manifest)
        root_crontab.write('\n'.join(keep) + '\n')
    report['crontab_lines_removed'] = removed
    report['crontab_lines_to_review'] = other


NGINX_BIN = SERVER_DIR + '/openresty/nginx/sbin/nginx'
NGINX_CONF = SERVER_DIR + '/openresty/nginx/conf/nginx.conf'
WEBSTATS_CONF = SERVER_DIR + '/web_conf/nginx/vhost/webstats.conf'
# postLua 会改动的目录/文件: 改之前全部记入 manifest, 回滚或自检失败时可原样还原
LUA_PATHS = [
    SERVER_DIR + '/web_conf/nginx/lua',
    SERVER_DIR + '/webstats/lua',
    SERVER_DIR + '/op_waf/waf/lua',
    WEBSTATS_CONF,
]


def luaFiles():
    files = set()
    for p in LUA_PATHS:
        if os.path.isfile(p) and not os.path.islink(p):
            files.add(p)
        elif os.path.isdir(p):
            for dirpath, _, names in os.walk(p):
                for n in names:
                    fp = os.path.join(dirpath, n)
                    if os.path.isfile(fp) and not os.path.islink(fp):
                        files.add(fp)
    return files


def webstatsOldFormat():
    '''很早安装的 webstats: conf 里 include lua 文件, lua 文件本身是 log_by_lua_block{...} 指令'''
    conf = readSmallText(WEBSTATS_CONF) or ''
    if re.search(r'(?m)^\s*include\s+\S*webstats_log\.lua', conf):
        return True
    log_lua = readSmallText(SERVER_DIR + '/webstats/lua/webstats_log.lua') or ''
    return log_lua.lstrip().startswith('log_by_lua_block')


def nginxTest():
    if not os.path.exists(NGINX_BIN):
        return True, 'openresty not installed'
    code, out = run([NGINX_BIN, '-t', '-c', NGINX_CONF])
    return code == 0, out.strip()[-500:]


def loadPluginModule(plugins, name):
    import importlib.util
    spec = importlib.util.spec_from_file_location('pm_' + name, plugins + '/' + name + '/index.py')
    mod = importlib.util.module_from_spec(spec)
    cwd = os.getcwd()
    sys.path.insert(0, plugins + '/' + name)
    try:
        spec.loader.exec_module(mod)
    finally:
        os.chdir(cwd)
    return mod


def postLua(report, backup_dir, manifest):
    '''插件下发到 /www/server 并被 OpenResty 加载的 lua 代码, 用 pmpanel 的模板重新生成。
    改动前备份全部相关文件; 生成后 nginx -t 不通过则立即还原, 不让 OpenResty 配置停留在坏的状态'''
    import core.mw as mw
    res = {}
    plugins = mw.getPluginDir()
    before = luaFiles()
    start = len(manifest)
    for f in sorted(before):
        backupFile(backup_dir, f, manifest)

    ok0, out0 = nginxTest()
    res['nginx_before'] = 'ok' if ok0 else out0

    if os.path.isdir(SERVER_DIR + '/op_waf'):
        try:
            loadPluginModule(plugins, 'op_waf').makeOpDstRunLua(True)
            res['op_waf'] = 'regenerated'
        except Exception as e:
            res['op_waf'] = 'failed: %s' % e
    if os.path.isdir(SERVER_DIR + '/webstats'):
        try:
            enabled = os.path.exists(WEBSTATS_CONF)
            old_format = webstatsOldFormat()
            mod = loadPluginModule(plugins, 'webstats')
            if old_format:
                # 旧版生成的派生 lua 与新模板不兼容, 删掉由 pmpanel 按 config.json 重新生成
                for fn in ('webstats_config.lua', 'webstats_sites.lua'):
                    fp = SERVER_DIR + '/webstats/lua/' + fn
                    if os.path.isfile(fp):
                        os.remove(fp)
            mod.initDreplace()
            for fl in ('webstats_common.lua', 'webstats_log.lua'):
                mod.loadLuaFileReload(fl)
            if hasattr(mod, 'loadDebugLogFile'):
                mod.loadDebugLogFile()
            if enabled:
                mod.makeOpDstRunLua(True)
                # conf 按当前模板整体重写(新格式: log_by_lua_file + 共享字典)
                content = mw.readFile(mod.getPluginDir() + '/conf/webstats.conf')
                mw.writeFile(WEBSTATS_CONF, mod.contentReplace(content))
            elif os.path.exists(WEBSTATS_CONF):
                os.remove(WEBSTATS_CONF)       # 原本未启用, initDreplace 不应顺带启用
            res['webstats'] = 'regenerated' + (' (upgraded from old format)' if old_format else '')
        except Exception as e:
            res['webstats'] = 'failed: %s' % e

    # 新建的文件也记入 manifest, 还原时删除
    for f in sorted(luaFiles() - before):
        manifest.append({'path': f, 'created': True})

    ok, out = nginxTest()
    if not ok:
        restoreEntries(manifest[start:])
        ok2, out2 = nginxTest()
        res['nginx_after'] = out
        res['restored'] = True
        res['nginx_after_restore'] = 'ok' if ok2 else out2
        report['lua'] = res
        raise RuntimeError('OpenResty 配置检查未通过, 已还原插件 lua 文件: ' + out[-200:])
    res['nginx_after'] = 'ok'

    lua_root = SERVER_DIR + '/web_conf/nginx/lua'
    entries = []
    if os.path.isdir(lua_root):
        for dirpath, _, files in os.walk(lua_root):
            for fn in files:
                entries.append(os.path.join(dirpath, fn)[len(lua_root) + 1:])
    res['lua_entries'] = sorted(entries)
    report['lua'] = res


def restoreEntries(entries):
    '''按 manifest 条目还原(同一路径以最早一条为准): 有备份的复制回去, 迁移中新建的删除'''
    failed = []
    for item in reversed(firstEntries(entries)):
        try:
            if item.get('backup') and os.path.exists(item['backup']):
                os.makedirs(os.path.dirname(item['path']), exist_ok=True)
                shutil.copy2(item['backup'], item['path'])
            elif item.get('created') and os.path.lexists(item['path']):
                os.remove(item['path'])
        except OSError as e:
            failed.append('%s: %s' % (item['path'], e))
    return failed


def postPassword(report, new_dir):
    import thisdb
    info = thisdb.getUserByRoot()
    if info and info.get('name') in ('admin', 'root', ''):
        name = ''.join(secrets.choice(string.ascii_lowercase) for _ in range(8))
        thisdb.setUserByRoot(name=name)
    alphabet = string.ascii_letters + string.digits
    pwd = ''.join(secrets.choice(alphabet) for _ in range(16))
    thisdb.setUserByRoot(password=pwd)
    p = os.path.join(new_dir, 'data/default.pl')
    with open(p, 'w') as f:
        f.write(pwd)
    os.chmod(p, 0o600)
    report['password_reset'] = True
    report['username'] = thisdb.getUserByRoot().get('name')


def run(cmd, timeout=60):
    try:
        r = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           text=True, timeout=timeout)
        return r.returncode, r.stdout
    except (OSError, subprocess.TimeoutExpired) as e:
        return -1, str(e)


def postPersistence(report):
    '''只报告, 不自动删除'''
    res = {}
    v = readSmallText('/etc/ld.so.preload')
    if v:
        res['ld_so_preload'] = v.splitlines()
    rc = readSmallText('/etc/rc.local') or ''
    lines = [l for l in rc.splitlines() if l.strip() and not l.strip().startswith('#') and l.strip() not in ('exit 0',)]
    if lines:
        res['rc_local'] = lines
    keys = {}
    for home in ['/root'] + ['/home/' + d for d in (os.listdir('/home') if os.path.isdir('/home') else [])]:
        ak = os.path.join(home, '.ssh/authorized_keys')
        t = readSmallText(ak)
        if t:
            keys[ak] = [l.split()[-1] if len(l.split()) >= 3 else l[:40] + '...'
                        for l in t.splitlines() if l.strip() and not l.startswith('#')]
    res['authorized_keys'] = keys
    units = []
    for d in ('/etc/systemd/system', '/lib/systemd/system', '/usr/lib/systemd/system', '/etc/init.d', '/etc/rc.d/init.d'):
        if not os.path.isdir(d):
            continue
        for fn in os.listdir(d):
            p = os.path.join(d, fn)
            if p in OLD_SERVICE_FILES or re.fullmatch(r'mw(-task)?\.service', fn):
                continue      # 收尾时删除
            t = readSmallText(p) if os.path.isfile(p) else None
            if not t:
                continue
            if 'mdserver-web' in t:
                units.append(p)
            elif fn.endswith('.service') and re.search(r'(?m)^\s*Exec\w*\s*=.*(/tmp/|/dev/shm/|/var/tmp/)', t):
                units.append(p)
    res['suspicious_services'] = units
    code, o = run(['find', '/www', '-xdev', '-perm', '-4000', '-type', 'f'], timeout=120)
    res['setuid_under_www'] = [l for l in o.splitlines() if l.startswith('/')] if code == 0 else []
    procs = []
    for pid in os.listdir('/proc'):
        if not pid.isdigit():
            continue
        try:
            exe = os.readlink('/proc/%s/exe' % pid)
            cwd = os.readlink('/proc/%s/cwd' % pid)
        except OSError:
            continue
        if OLD_PANEL in exe or OLD_PANEL in cwd or exe.endswith(' (deleted)') and exe.startswith('/www/'):
            procs.append({'pid': int(pid), 'exe': exe, 'cwd': cwd})
    res['processes_from_old_panel'] = procs
    report['persistence'] = res


def cmdPost(a):
    report = {}
    manifest = loadManifest(a.backup)
    steps = [
        ('recrypt', lambda: postRecrypt(report, a.backup, manifest)),
        ('cron', lambda: postCron(report, a.backup, manifest)),
        ('lua', lambda: postLua(report, a.backup, manifest)),
        ('password', lambda: postPassword(report, a.new)),
        ('persistence', lambda: postPersistence(report)),
    ]
    errors = []
    for name, fn in steps:
        try:
            fn()
        except Exception as e:
            errors.append('%s: %s' % (name, e))
        saveManifest(a.backup, manifest)
    report['errors'] = errors
    path = os.path.join(a.new, 'data/migrate_post.json')
    with open(path, 'w') as f:
        json.dump(report, f, ensure_ascii=False, indent=1)
    os.chmod(path, 0o600)
    out(report)
    # 2: 插件 lua 重建后 OpenResty 配置检查未通过(已还原), 需要回滚
    if any(e.startswith('lua:') for e in errors):
        return 2
    return 1 if errors else 0


# ------------------------------- 进程与服务 ----------------------------------------

def procInfo(pid):
    try:
        with open('/proc/%s/cmdline' % pid, 'rb') as f:
            cmdline = f.read().replace(b'\x00', b' ').decode('utf-8', 'ignore').strip()
        exe = os.readlink('/proc/%s/exe' % pid) if os.path.exists('/proc/%s/exe' % pid) else ''
        cwd = os.readlink('/proc/%s/cwd' % pid) if os.path.exists('/proc/%s/cwd' % pid) else ''
    except OSError:
        return None
    return cmdline, exe, cwd


def inDir(path, base):
    return path == base or path.startswith(base + '/')


def usesOldPanel(cmdline, exe, cwd, old=OLD_PANEL):
    return inDir(exe, old) or inDir(cwd, old) or (old + '/') in cmdline


def isPanelProcess(cmdline, exe, cwd, old=OLD_PANEL):
    '''旧面板自身的进程(gunicorn / panel_task.py), 停面板时只结束这些;
    插件守护进程(supervisord、system_safe 等)虽然也用旧面板的 venv, 但要等换到新 venv 后再重启'''
    if not usesOldPanel(cmdline, exe, cwd, old):
        return False
    return bool(re.search(r'(^|[\s/])(gunicorn|panel_task\.py)(\s|$)', cmdline) or ' app:app' in cmdline
                or re.search(r'(^|[\s/])web/app\.py(\s|$)', cmdline))


def oldPanelProcesses():
    res = []
    for pid in os.listdir('/proc'):
        if not pid.isdigit() or int(pid) in (os.getpid(), os.getppid()):
            continue
        info = procInfo(pid)
        if info and usesOldPanel(*info):
            res.append({'pid': int(pid), 'cmdline': info[0][:300], 'exe': info[1], 'cwd': info[2],
                        'panel': isPanelProcess(*info)})
    return res


def cmdPanelPids(a):
    print(' '.join(str(p['pid']) for p in oldPanelProcesses() if p['panel']))
    return 0


SERVICE_DIRS = ['/etc/systemd/system', '/lib/systemd/system', '/usr/lib/systemd/system']
INIT_DIRS = ['/etc/init.d', '/etc/rc.d/init.d']


def hasSystemd():
    return os.path.isdir('/run/systemd/system') and shutil.which('systemctl') is not None


def refsOldPanel(text):
    return OLD_PANEL in text or re.search(r'\$\{?rootPath\}?/mdserver-web', text) is not None


def cmdServices(a):
    '''记录引用旧面板路径、迁移前正在运行的服务; 换到新 venv 后按这份清单重启'''
    services = []
    seen = set()
    systemd = hasSystemd()
    for d in SERVICE_DIRS:
        if not os.path.isdir(d):
            continue
        for fn in sorted(os.listdir(d)):
            if not fn.endswith('.service') or re.fullmatch(r'mw(-task)?\.service', fn) or fn in seen:
                continue
            t = readSmallText(os.path.join(d, fn))
            if not t or not refsOldPanel(t):
                continue
            seen.add(fn)
            name = fn[:-len('.service')]
            active = systemd and run(['systemctl', 'is-active', '--quiet', name])[0] == 0
            services.append({'name': name, 'kind': 'systemd', 'active': active})
    for d in INIT_DIRS:
        if not os.path.isdir(d):
            continue
        for fn in sorted(os.listdir(d)):
            path = os.path.join(d, fn)
            if fn in ('mw', 'pm') or fn + '.service' in seen or not os.path.isfile(path):
                continue
            t = readSmallText(path)
            if not t or not refsOldPanel(t):
                continue
            seen.add(fn + '.service')
            if systemd:
                active = run(['systemctl', 'is-active', '--quiet', fn])[0] == 0
            else:
                active = run(['bash', path, 'status'])[0] == 0
            services.append({'name': fn, 'kind': 'initd', 'path': path, 'active': active})
    with open(a.out, 'w') as f:
        json.dump(services, f, ensure_ascii=False, indent=1)
    out(services)
    return 0


def cmdRestartServices(a):
    '''按清单重启迁移前在运行的服务, 并确认已恢复运行'''
    with open(a.file) as f:
        services = json.load(f)
    systemd = hasSystemd()
    if systemd:
        run(['systemctl', 'daemon-reload'])
    res = {'ok': [], 'failed': []}
    for svc in services:
        if not svc.get('active'):
            continue
        name = svc['name']
        if systemd:
            run(['systemctl', 'reset-failed', name])
            code, o = run(['systemctl', 'restart', name], timeout=120)
            ok = code == 0 and run(['systemctl', 'is-active', '--quiet', name])[0] == 0
            detail = '' if ok else run(['journalctl', '-u', name, '-n', '30', '--no-pager'])[1][-2000:]
        else:
            path = svc.get('path') or '/etc/init.d/' + name
            code, o = run(['bash', path, 'restart'], timeout=120)
            ok = code == 0
            detail = '' if ok else o[-2000:]
        (res['ok'] if ok else res['failed']).append({'name': name, 'detail': detail} if not ok else name)
    out(res)
    return 1 if res['failed'] else 0


# ------------------------------- verify -------------------------------------------

def cmdVerify(a):
    with open(a.expect) as f:
        expect = json.load(f)
    res = {'ok': True, 'checks': {}}

    def check(name, ok, detail=''):
        res['checks'][name] = {'ok': bool(ok), 'detail': detail}
        if not ok:
            res['ok'] = False

    new_db = os.path.join(a.new, 'data/panel.db')
    got = counts(new_db)
    for k in ('sites', 'domain', 'binding', 'crontab'):
        if k in expect.get('counts', {}):
            check('count_' + k, got.get(k, 0) >= expect['counts'][k], '%s -> %s' % (expect['counts'][k], got.get(k)))
    check('plugin_dbs', pluginDbCounts() == expect.get('plugin_dbs', {}), json.dumps(pluginDbCounts()))

    leftovers = []
    cron_dir = SERVER_DIR + '/cron'
    if os.path.isdir(cron_dir):
        for fn in os.listdir(cron_dir):
            if fn.endswith('.log'):
                continue
            t = readSmallText(os.path.join(cron_dir, fn)) or ''
            if 'mdserver-web' in t:
                leftovers.append(os.path.join(cron_dir, fn))
    for f in ('/var/spool/cron/crontabs/root', '/var/spool/cron/root'):
        t = readSmallText(f) or ''
        if 'mdserver-web' in t:
            leftovers.append(f)
    leftovers += [p for p, (t, n) in scanFiles(dry=True) if OLD_PANEL in t]
    check('no_old_paths', not leftovers, ', '.join(leftovers[:20]))

    procs = ['%s %s' % (p['pid'], p['cmdline'][:120]) for p in oldPanelProcesses()]
    check('no_old_processes', not procs, ' | '.join(procs))

    port = (readSmallText(os.path.join(a.new, 'data/port.pl')) or '').strip()
    status, seen = '', []
    if port.isdigit():
        for scheme in ('http', 'https'):
            code, o = run(['curl', '-sk', '-o', '/dev/null', '-m', '10', '-w', '%{http_code}',
                           '%s://127.0.0.1:%s/' % (scheme, port)], timeout=20)
            status = o.strip()
            seen.append('%s=%s' % (scheme, status))
            if status[:1] in ('2', '3', '4') and status != '000':
                break
    check('panel_http', status[:1] in ('2', '3', '4') and status != '000',
          'port %s -> %s (详见 %s/logs/panel_error.log)' % (port, ' '.join(seen), a.new))

    nginx = SERVER_DIR + '/openresty/nginx/sbin/nginx'
    if os.path.exists(nginx):
        code, o = run([nginx, '-t', '-c', SERVER_DIR + '/openresty/nginx/conf/nginx.conf'])
        check('openresty_config', code == 0, o.strip()[-300:])
    out(res)
    return 0 if res['ok'] else 1


def main():
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest='cmd', required=True)
    s = sub.add_parser('inspect'); s.add_argument('--old', default=OLD_PANEL)
    s = sub.add_parser('convert'); s.add_argument('--old', default=OLD_PANEL); s.add_argument('--new', default=NEW_PANEL)
    s = sub.add_parser('fixfiles'); s.add_argument('--backup', required=True); s.add_argument('--dry-run', action='store_true')
    s = sub.add_parser('restore'); s.add_argument('--backup', required=True)
    s = sub.add_parser('post'); s.add_argument('--backup', required=True); s.add_argument('--new', default=NEW_PANEL)
    s = sub.add_parser('panelpids'); s.add_argument('--old', default=OLD_PANEL)
    s = sub.add_parser('services'); s.add_argument('--out', required=True)
    s = sub.add_parser('restart-services'); s.add_argument('--file', required=True)
    s = sub.add_parser('verify'); s.add_argument('--new', default=NEW_PANEL); s.add_argument('--expect', required=True)
    a = p.parse_args()
    if a.cmd == 'post':
        # 在 pmpanel 的 web 目录中运行, 才能复用面板代码
        web = os.path.join(a.new, 'web')
        os.chdir(web)
        sys.path.insert(0, web)
    return {'inspect': cmdInspect, 'convert': cmdConvert, 'fixfiles': cmdFixfiles, 'restore': cmdRestore,
            'post': cmdPost, 'verify': cmdVerify, 'panelpids': cmdPanelPids, 'services': cmdServices,
            'restart-services': cmdRestartServices}[a.cmd](a)


if __name__ == '__main__':
    sys.exit(main())
