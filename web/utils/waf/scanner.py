# coding:utf-8
"""Webshell / malware scanner for site directories.

Three layers: MD5 blacklist, signatures, heuristic score. Files are only read
(never executed); symlinks are skipped; quarantine moves files into a 0700
directory and can be restored.
"""
import copy
import hashlib
import json
import math
import os
import re
import shutil
import stat
import time

from . import store

SCRIPT_EXT = {'php', 'php3', 'php4', 'php5', 'php7', 'php8', 'phtml', 'pht', 'phar', 'inc', 'jsp', 'jspx',
              'asp', 'aspx', 'asa', 'cer', 'ashx', 'cgi', 'pl'}
IMAGE_EXT = {'jpg', 'jpeg', 'png', 'gif', 'ico', 'bmp', 'webp'}
SPECIAL = {'.user.ini', '.htaccess'}
SKIP_DIRS = {'node_modules', '.git', '.svn', '.hg', 'vendor', 'cache', 'logs', '.well-known'}
UPLOAD_DIR = re.compile(r'/(?:uploads?|upfiles?|attachments?|images?|files)/', re.I)

DEFAULT = {
    'auto_quarantine': False, 'threshold': 60, 'daily_full': True, 'hourly_quick': True,
    'max_size_kb': 2048, 'max_files': 60000, 'timeout': 900, 'auto_rule': False,
    'exclude': [], 'hash_blacklist': [], 'whitelist': {'md5': [], 'paths': []},
    'custom': [],
}

# (id, name, regex, score)
SIGNATURES = [
    ('s01', '请求参数直接执行', r'\b(?:eval|assert)\s*\(\s*@?\$(?:_(?:GET|POST|REQUEST|COOKIE|SERVER)|\{\s*["\']?_(?:GET|POST))', 90),
    ('s02', '解码后执行', r'\b(?:eval|assert)\s*\(\s*@?(?:base64_decode|gzinflate|gzuncompress|gzdecode|str_rot13|strrev|hex2bin|convert_uudecode)\s*\(', 80),
    ('s03', 'preg_replace /e 执行', r'preg_replace\s*\(\s*["\'][^"\']{0,200}/[a-df-z]*e[a-z]*["\']\s*,', 70),
    ('s04', 'create_function 接收请求', r'create_function\s*\([^;]{0,200}\$_(?:GET|POST|REQUEST|COOKIE)', 80),
    ('s05', '命令执行接收请求', r'\b(?:system|passthru|shell_exec|exec|popen|proc_open|pcntl_exec)\s*\(\s*@?\$_(?:GET|POST|REQUEST|COOKIE)', 90),
    ('s06', '请求参数作为函数名', r'\$_(?:GET|POST|REQUEST|COOKIE)\s*\[[^\]]{1,40}\]\s*\(', 85),
    ('s07', '写文件接收请求', r'\b(?:file_put_contents|fwrite|fputs)\s*\([^;]{0,200}\$_(?:GET|POST|REQUEST)', 45),
    ('s08', 'JSP 命令执行', r'Runtime\.getRuntime\(\)\.exec\s*\(\s*request\.getParameter', 90),
    ('s09', 'JSP 动态加载类', r'defineClass\s*\([^;]{0,200}\)\s*\.newInstance\s*\(', 70),
    ('s10', 'ASP 执行请求', r'\b(?:eval|execute(?:global)?)\s*\(?\s*request\s*[.(]', 90),
    ('s11', '远程文件包含', r'\b(?:include|require)(?:_once)?\s*\(?\s*["\'](?:https?|ftp)://', 50),
    ('s12', '已知木马特征', r'(?:c99shell|r57shell|wso\s*shell|b374k|FilesMan|IndoXploit|AntSword|Godzilla|Behinder)', 70),
    ('s13', 'chr 拼接混淆', r'(?:chr\s*\(\s*\d{2,3}\s*\)\s*\.\s*){10,}', 40),
    ('s14', '变量函数执行输入流', r'php://input', 0),   # only scored in combination (heuristics)
    ('s15', '.user.ini 自动包含', r'auto_(?:prepend|append)_file', 0),
    ('s16', '.htaccess 解析为脚本', r'(?:AddType\s+application/x-httpd-php|SetHandler\s+application/x-httpd-php|AddHandler\s+[\w-]*php)', 0),
]
_COMPILED = [(i, n, re.compile(p, re.I), s) for i, n, p, s in SIGNATURES]
DECODERS = re.compile(r'\b(?:base64_decode|gzinflate|gzuncompress|gzdecode|str_rot13|strrev|hex2bin|convert_uudecode)\s*\(', re.I)
EXEC_FUNCS = re.compile(r'\b(?:eval|assert|system|passthru|shell_exec|exec|popen|proc_open|openssl_decrypt)\s*\(', re.I)
BLOB = re.compile(r'[A-Za-z0-9+/=]{1200,}')


def level_of(score):
    if score >= 80:
        return 'critical'
    if score >= 55:
        return 'high'
    if score >= 30:
        return 'medium'
    if score >= 15:
        return 'low'
    return ''


def entropy(text):
    if not text:
        return 0.0
    counts = {}
    for ch in text:
        counts[ch] = counts.get(ch, 0) + 1
    n = float(len(text))
    return -sum(c / n * math.log(c / n, 2) for c in counts.values())


def interesting(name):
    lower = name.lower()
    if lower in SPECIAL:
        return True
    ext = lower.rsplit('.', 1)[-1] if '.' in lower else ''
    return ext in SCRIPT_EXT or ext in IMAGE_EXT


def analyze(path, data, mtime=None, now=None, custom=None, hash_blacklist=None):
    """Score one file. Returns (score, reasons, md5)."""
    now = now or time.time()
    md5 = hashlib.md5(data).hexdigest()
    name = os.path.basename(path).lower()
    ext = name.rsplit('.', 1)[-1] if '.' in name else ''
    reasons, score = [], 0
    if hash_blacklist and md5 in hash_blacklist:
        return 100, ['MD5 命中黑名单'], md5
    text = data.decode('latin-1')
    sig = set()
    for sid, sname, rx, sscore in _COMPILED + list(custom or []):
        if rx.search(text):
            sig.add(sid)
            if sscore:
                score += sscore
                reasons.append(sname)
    is_script = ext in SCRIPT_EXT
    if ext in IMAGE_EXT:
        if re.search(r'<\?(?:php|=)|<%@?|<script\s+language\s*=\s*["\']?php', text[:65536], re.I):
            score += 30
            reasons.append('图片中嵌入脚本代码')
            if EXEC_FUNCS.search(text):
                score += 25
                reasons.append('图片中含执行函数')
        else:
            return 0, [], md5
    if name == '.user.ini' and 's15' in sig:
        score += 60
        reasons.append('.user.ini 设置自动包含文件')
    if name == '.htaccess' and 's16' in sig:
        score += 55
        reasons.append('.htaccess 让其他扩展名按脚本解析')
    if is_script:
        n_dec = len(DECODERS.findall(text))
        if n_dec >= 2 and EXEC_FUNCS.search(text):
            score += 15
            reasons.append('多层编码后执行')
        if 's14' in sig and EXEC_FUNCS.search(text):
            score += 40
            reasons.append('读取请求体并执行或解密')
        long_line = max((len(l) for l in text.splitlines()), default=0)
        if long_line > 5000:
            score += 10
            reasons.append('超长单行(%d 字符)' % long_line)
        blob = BLOB.search(text)
        if blob and entropy(blob.group(0)[:4096]) > 5.2:
            score += 12
            reasons.append('高熵编码数据')
        if re.search(r'\.(?:jpe?g|png|gif|txt|ico)\.[a-z0-9]+$', name) or re.search(r'\.php\d?\.', name):
            score += 10
            reasons.append('双扩展名')
        if name.startswith('.') and name not in SPECIAL:
            score += 20
            reasons.append('隐藏脚本文件')
        if UPLOAD_DIR.search(path.replace('\\', '/')) and score:
            score += 20
            reasons.append('位于上传目录')
    if score and mtime and now - mtime < 86400:
        score += 5
        reasons.append('24 小时内修改')
    return min(score, 100), reasons, md5


def load_config():
    cfg = copy.deepcopy(DEFAULT)
    cfg.update({k: v for k, v in (store.read_json('scan.json') or {}).items() if k in DEFAULT})
    return cfg


def update_config(cfg, raw):
    cfg = copy.deepcopy(cfg)
    for key in ('auto_quarantine', 'daily_full', 'hourly_quick', 'auto_rule'):
        if key in raw:
            cfg[key] = raw[key] in (True, 1, '1', 'true', 'on')
    for key, lo, hi in (('threshold', 15, 100), ('max_size_kb', 16, 65536), ('max_files', 100, 1000000),
                        ('timeout', 30, 7200)):
        if key in raw:
            try:
                v = int(raw[key])
            except (TypeError, ValueError):
                raise ValueError('%s 必须是整数' % key)
            if not lo <= v <= hi:
                raise ValueError('%s 范围 %d-%d' % (key, lo, hi))
            cfg[key] = v
    if 'exclude' in raw:
        items = raw['exclude'] if isinstance(raw['exclude'], list) else str(raw['exclude']).splitlines()
        cfg['exclude'] = [s.strip()[:255] for s in items if s.strip() and '\x00' not in s][:100]
    if 'hash_blacklist' in raw:
        items = raw['hash_blacklist'] if isinstance(raw['hash_blacklist'], list) else re.findall(r'\b[0-9a-fA-F]{32}\b', str(raw['hash_blacklist']))
        cfg['hash_blacklist'] = sorted({h.lower() for h in items if re.match(r'^[0-9a-fA-F]{32}$', h)})[:100000]
    if 'custom' in raw:
        items = raw['custom']
        if isinstance(items, str):
            items = json.loads(items or '[]')
        out = []
        for i, item in enumerate(items[:200]):
            if not isinstance(item, dict):
                raise ValueError('自定义特征格式: [{"name":..,"pattern":..,"score":..}]')
            pattern = str(item.get('pattern', ''))[:400]
            try:
                re.compile(pattern, re.I)
            except re.error as e:
                raise ValueError('特征 %d 正则错误: %s' % (i + 1, e))
            if not pattern or re.compile(pattern, re.I).search(''):
                raise ValueError('特征 %d 内容无效' % (i + 1))
            score = max(1, min(100, int(item.get('score', 50))))
            out.append({'name': str(item.get('name') or '自定义特征')[:40], 'pattern': pattern, 'score': score})
        cfg['custom'] = out
    return cfg


def save_config(cfg):
    store.write_json('scan.json', cfg)


def _custom(cfg):
    return [('c%02d' % i, c['name'], re.compile(c['pattern'], re.I), int(c['score']))
            for i, c in enumerate(cfg.get('custom') or [])]


def whitelisted(cfg, path, md5):
    wl = cfg.get('whitelist') or {}
    if md5 in (wl.get('md5') or []):
        return True
    return any(path == p or path.startswith(p.rstrip('/') + '/') for p in (wl.get('paths') or []))


def progress():
    return store.read_json('tmp/scan_progress.json', {}) or {}


def _set_progress(**kw):
    p = progress()
    p.update(kw)
    store.write_json('tmp/scan_progress.json', p)


def request_stop():
    store.atomic_write(store.path('tmp/scan_stop'), '1', 0o600)


def _read(path, limit):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | getattr(os, 'O_NONBLOCK', 0))
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return None, st
        return os.read(fd, limit), st
    finally:
        os.close(fd)


def scan(roots, quick=False, cfg=None, now=None, auto_quarantine=None, threshold=None):
    """Scan site roots {site: path}. Returns summary; results stored in the scan table."""
    cfg = cfg or load_config()
    now = now or time.time()
    store.ensure()
    with store.lock('.scan.lock', blocking=False):
        stop = store.path('tmp/scan_stop')
        if stop.exists():
            stop.unlink()
        index = store.read_json('tmp/scan_index.json', {}) if quick else {}
        new_index = dict(index) if quick else {}
        limit = int(cfg['max_size_kb']) * 1024
        custom = _custom(cfg)
        blacklist = set(cfg.get('hash_blacklist') or [])
        excludes = [e for e in cfg.get('exclude') or []]
        files = found = 0
        started = time.time()
        _set_progress(running=True, quick=quick, start=int(started), files=0, found=0, current='', done=False, stopped=False)
        conn = store.db()
        status = 'done'
        scanned_paths = []
        try:
            for site, root in sorted(roots.items()):
                root = os.path.realpath(root)
                if not os.path.isdir(root):
                    continue
                for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
                    dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and
                                   not any(os.path.join(dirpath, d).startswith(e.rstrip('/')) for e in excludes if e.startswith('/'))
                                   and d not in excludes]
                    for fname in filenames:
                        if not interesting(fname):
                            continue
                        full = os.path.join(dirpath, fname)
                        if files >= int(cfg['max_files']) or time.time() - started > int(cfg['timeout']):
                            status = 'limit'
                            raise StopIteration
                        if files % 200 == 0:
                            if stop.exists():
                                status = 'stopped'
                                raise StopIteration
                            _set_progress(files=files, found=found, current=full[-200:])
                            time.sleep(0.01)
                        try:
                            st = os.lstat(full)
                        except OSError:
                            continue
                        if not stat.S_ISREG(st.st_mode) or st.st_size > limit:
                            continue
                        files += 1
                        key = [int(st.st_mtime), st.st_size]
                        if quick and index.get(full) == key:
                            continue
                        new_index[full] = key
                        try:
                            data, _ = _read(full, limit)
                        except OSError:
                            continue
                        if data is None:
                            continue
                        scanned_paths.append(full)
                        score, reasons, md5 = analyze(full, data, st.st_mtime, now, custom, blacklist)
                        with conn:
                            conn.execute("DELETE FROM scan WHERE path=? AND status IN ('found','stale')", (full,))
                        lvl = level_of(score)
                        if not lvl or whitelisted(cfg, full, md5):
                            continue
                        found += 1
                        with conn:
                            conn.execute('INSERT INTO scan(time, site, path, md5, size, score, level, reasons) '
                                         'VALUES(?,?,?,?,?,?,?,?)',
                                         (int(now), site, full, md5, st.st_size, score, lvl, json.dumps(reasons, ensure_ascii=False)))
        except StopIteration:
            pass
        finally:
            store.write_json('tmp/scan_index.json', new_index)
            quarantined = 0
            aq = cfg['auto_quarantine'] if auto_quarantine is None else auto_quarantine
            th = int(threshold or cfg['threshold'])
            if aq and status != 'stopped':
                for row in conn.execute("SELECT id FROM scan WHERE status='found' AND score>=?", (th,)).fetchall():
                    try:
                        quarantine(row['id'], roots, conn)
                        quarantined += 1
                    except (OSError, ValueError):
                        pass
            conn.close()
            summary = {'running': False, 'done': True, 'status': status, 'files': files, 'found': found,
                       'quarantined': quarantined, 'end': int(time.time()), 'quick': quick}
            _set_progress(**summary)
            store.write_json('tmp/scan_last.json', summary)
        return summary


def results(page=1, limit=20, status='found', level='', conn=None):
    own = conn is None
    conn = conn or store.db()
    where, args = ['1=1'], []
    if status in ('found', 'quarantined', 'deleted', 'ignored'):
        where.append('status=?')
        args.append(status)
    if level in ('critical', 'high', 'medium', 'low'):
        where.append('level=?')
        args.append(level)
    sql = ' AND '.join(where)
    total = conn.execute('SELECT COUNT(*) FROM scan WHERE ' + sql, args).fetchone()[0]
    limit = max(1, min(int(limit), 200))
    rows = []
    for r in conn.execute('SELECT * FROM scan WHERE %s ORDER BY score DESC, id DESC LIMIT ? OFFSET ?' % sql,
                          args + [limit, (max(1, int(page)) - 1) * limit]):
        d = dict(r)
        d['reasons'] = json.loads(d['reasons'] or '[]')
        d.pop('qpath', None)
        rows.append(d)
    counts = {r[0]: r[1] for r in conn.execute('SELECT level, COUNT(*) FROM scan WHERE status=\'found\' GROUP BY level')}
    if own:
        conn.close()
    return {'list': rows, 'count': total, 'levels': counts}


def _row(conn, rid):
    row = conn.execute('SELECT * FROM scan WHERE id=?', (int(rid),)).fetchone()
    if not row:
        raise ValueError('记录不存在')
    return row


def _inside(path, roots):
    real = os.path.realpath(os.path.dirname(path))
    return any(real == os.path.realpath(r) or real.startswith(os.path.realpath(r).rstrip('/') + '/')
               for r in roots.values())


class StaleError(ValueError):
    pass


def _identity(path, row):
    """Open without following links and check the file is still the one that was scanned.

    Returns (dev, ino, size, mtime_ns). Raises StaleError when it changed."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | getattr(os, 'O_NONBLOCK', 0))
    except OSError:
        raise StaleError('文件已变化或不存在, 请重新扫描')
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or (row['size'] is not None and st.st_size != int(row['size'])):
            raise StaleError('文件已变化, 请重新扫描')
        h = hashlib.md5()
        left = st.st_size
        while left > 0:
            chunk = os.read(fd, min(left, 1 << 20))
            if not chunk:
                break
            h.update(chunk)
            left -= len(chunk)
        if h.hexdigest() != row['md5']:
            raise StaleError('文件内容已变化, 请重新扫描')
        return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns
    finally:
        os.close(fd)


def _claim(path, row, roots):
    """Verify the scanned file and atomically move it aside in its own directory.

    The rename is checked against the verified inode, so a file swapped in between
    the check and the move is put back and refused. Returns the temporary path."""
    if not _inside(path, roots) or os.path.islink(path):
        raise ValueError('文件不存在或不在站点目录内')
    ident = _identity(path, row)
    tmp = os.path.join(os.path.dirname(path), '.pm_waf_%d_%s.tmp' % (row['id'], os.urandom(4).hex()))
    os.rename(path, tmp)
    st = os.lstat(tmp)
    same = stat.S_ISREG(st.st_mode) and (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns) == ident
    if same:
        # inode numbers can be reused: the moved file must still hash the same
        try:
            same = _identity(tmp, row) == ident
        except StaleError:
            same = False
    if not same:
        try:
            if not os.path.lexists(path):
                os.rename(tmp, path)
        finally:
            raise StaleError('文件在操作过程中被替换, 已放回, 请重新扫描')
    return tmp, st


def _mark_stale(conn, rid):
    with conn:
        conn.execute("UPDATE scan SET status='stale' WHERE id=? AND status='found'", (rid,))


def _undo_quarantine(conn, rid, path, tmp, qpath, meta):
    """Quarantine failed half way: put the file back. If that is impossible, keep
    a record the panel can restore from, so no file is left orphaned."""
    src = qpath if os.path.lexists(qpath) else tmp
    try:
        if os.path.lexists(src) and not os.path.lexists(path):
            shutil.move(src, path)
            try:
                os.chmod(path, meta['mode'])
            except OSError:
                pass
        if os.path.lexists(path) and not os.path.lexists(src):
            if os.path.lexists(qpath + '.json'):
                os.unlink(qpath + '.json')
            with conn:
                conn.execute("UPDATE scan SET status='found', qpath=NULL WHERE id=?", (rid,))
            return
    except Exception:
        pass
    try:
        if src != qpath and os.path.lexists(src):
            shutil.move(src, qpath)
        if os.path.lexists(qpath):
            try:
                store.atomic_write(qpath + '.json', json.dumps(meta), 0o600)
            except Exception:
                pass  # restore() falls back to the path stored in the database
            with conn:
                conn.execute("UPDATE scan SET status='quarantined', qpath=? WHERE id=?", (qpath, rid))
    except Exception:
        pass


def quarantine(rid, roots, conn=None):
    own = conn is None
    conn = conn or store.db()
    try:
        row = _row(conn, rid)
        if row['status'] != 'found':
            raise ValueError('该文件不在待处理状态')
        path = row['path']
        if not _inside(path, roots) or os.path.islink(path) or not os.path.isfile(path):
            raise ValueError('文件不存在或不在站点目录内')
        store.ensure()
        qdir = store.path('quarantine')
        os.chmod(str(qdir), 0o700)
        qpath = str(qdir / ('%d_%s.q' % (row['id'], row['md5'])))
        try:
            tmp, st = _claim(path, row, roots)
        except StaleError:
            _mark_stale(conn, row['id'])
            raise
        meta = {'path': path, 'mode': stat.S_IMODE(st.st_mode), 'uid': st.st_uid, 'gid': st.st_gid}
        try:
            shutil.move(tmp, qpath)
            os.chmod(qpath, 0o600)
            store.atomic_write(qpath + '.json', json.dumps(meta), 0o600)
            with conn:
                conn.execute("UPDATE scan SET status='quarantined', qpath=? WHERE id=?", (qpath, row['id']))
        except Exception:
            _undo_quarantine(conn, row['id'], path, tmp, qpath, meta)
            raise
    finally:
        if own:
            conn.close()


def restore(rid, conn=None):
    own = conn is None
    conn = conn or store.db()
    try:
        row = _row(conn, rid)
        if row['status'] != 'quarantined' or not row['qpath']:
            raise ValueError('该文件未被隔离')
        qpath = row['qpath']
        if not qpath.startswith(str(store.path('quarantine')) + '/') or not os.path.isfile(qpath):
            raise ValueError('隔离文件不存在')
        meta = {'path': row['path']}
        if os.path.isfile(qpath + '.json'):
            with open(qpath + '.json', encoding='utf-8') as f:
                meta = json.load(f)
        target = meta.get('path') or row['path']
        if target != row['path']:
            raise ValueError('隔离记录不一致')
        if os.path.lexists(target):
            raise ValueError('原位置已存在同名文件, 无法恢复')
        if not os.path.isdir(os.path.dirname(target)) or os.path.islink(os.path.dirname(target)):
            raise ValueError('原目录不存在')
        shutil.move(qpath, target)
        try:
            os.chmod(target, int(meta.get('mode', 0o644)))
            if os.geteuid() == 0 and 'uid' in meta:
                os.chown(target, int(meta['uid']), int(meta['gid']))
        except (OSError, ValueError):
            pass
        if os.path.exists(qpath + '.json'):
            os.unlink(qpath + '.json')
        with conn:
            conn.execute("UPDATE scan SET status='found', qpath=NULL WHERE id=?", (row['id'],))
    finally:
        if own:
            conn.close()


def delete(rid, roots, conn=None):
    own = conn is None
    conn = conn or store.db()
    try:
        row = _row(conn, rid)
        if row['status'] == 'quarantined' and row['qpath']:
            for p in (row['qpath'], row['qpath'] + '.json'):
                if p.startswith(str(store.path('quarantine')) + '/') and os.path.isfile(p):
                    os.unlink(p)
        elif row['status'] == 'found':
            path = row['path']
            if not _inside(path, roots) or os.path.islink(path):
                raise ValueError('文件不在站点目录内')
            if os.path.lexists(path):
                try:
                    tmp, _ = _claim(path, row, roots)
                except StaleError:
                    _mark_stale(conn, row['id'])
                    raise
                os.unlink(tmp)
        else:
            raise ValueError('该记录无法删除')
        with conn:
            conn.execute("UPDATE scan SET status='deleted', qpath=NULL WHERE id=?", (row['id'],))
    finally:
        if own:
            conn.close()


def mark_fp(rid, cfg, value=True, conn=None):
    """Mark as false positive: add MD5 to the whitelist (or remove it)."""
    own = conn is None
    conn = conn or store.db()
    try:
        row = _row(conn, rid)
        wl = cfg.setdefault('whitelist', {'md5': [], 'paths': []})
        md5s = set(wl.get('md5') or [])
        if value:
            md5s.add(row['md5'])
            new = 'ignored'
        else:
            md5s.discard(row['md5'])
            new = 'found'
        wl['md5'] = sorted(md5s)
        with conn:
            conn.execute('UPDATE scan SET status=? WHERE id=? AND status IN (\'found\',\'ignored\')', (new, row['id']))
        return cfg
    finally:
        if own:
            conn.close()


def clear(conn=None):
    own = conn is None
    conn = conn or store.db()
    with conn:
        n = conn.execute("DELETE FROM scan WHERE status IN ('found','ignored','deleted','stale')").rowcount
    if own:
        conn.close()
    store.write_json('tmp/scan_index.json', {})
    return n


def stats(conn=None):
    own = conn is None
    conn = conn or store.db()
    out = {r[0]: r[1] for r in conn.execute('SELECT status, COUNT(*) FROM scan GROUP BY status')}
    if own:
        conn.close()
    out['last'] = store.read_json('tmp/scan_last.json', {}) or {}
    return out


def report(fmt='csv', conn=None):
    own = conn is None
    conn = conn or store.db()
    rows = [dict(r) for r in conn.execute('SELECT id, time, site, path, md5, size, score, level, reasons, status FROM scan ORDER BY score DESC')]
    if own:
        conn.close()
    if fmt == 'json':
        return json.dumps(rows, ensure_ascii=False, indent=1)
    import csv
    import io
    out = io.StringIO()
    w = csv.writer(out)
    cols = ['id', 'time', 'site', 'path', 'md5', 'size', 'score', 'level', 'reasons', 'status']
    w.writerow(cols)
    for r in rows:
        r['time'] = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(r['time']))
        w.writerow([("'" + str(r[c])) if str(r[c])[:1] in ('=', '+', '-', '@') else r[c] for c in cols])
    return out.getvalue()


def path_rules(roots, min_level='high', conn=None):
    """URL path rules for found high-risk files (自动生成拦截规则)."""
    own = conn is None
    conn = conn or store.db()
    levels = ('critical',) if min_level == 'critical' else ('critical', 'high')
    out = []
    for r in conn.execute("SELECT site, path FROM scan WHERE status IN ('found','quarantined') AND level IN (%s)"
                          % ','.join('?' * len(levels)), levels):
        root = roots.get(r['site'])
        if not root:
            continue
        root = os.path.realpath(root)
        if r['path'].startswith(root + '/'):
            rel = r['path'][len(root):]
            out.append('^' + re.escape(rel) + '$')
    if own:
        conn.close()
    return sorted(set(out))
