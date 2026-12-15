# coding: utf-8

# ---------------------------------------------------------------------------------
# PM-Linux面板
# ---------------------------------------------------------------------------------
# Licensed under the Apache License 2.0. See LICENSE and NOTICE.
# ---------------------------------------------------------------------------------

# ---------------------------------------------------------------------------------
# MySQL / MariaDB 导入 SQL 文件(.sql / .sql.gz / .gz / .zip / .tar.gz), 只依赖标准库。
#
# 以前的问题(会导致导入的数据不全却不报错):
#   - 手动导入命令带 -f(--force), 出错的语句直接跳过;
#   - .gz 先解压成 .sql 再导入, 解压中途失败(磁盘满/请求中断)留下半个 .sql 文件,
#     下次看到 .sql 已存在就直接导入了这半个文件;
#   - mysql 客户端默认 max_allowed_packet 只有 16M, 大行会失败;
#   - 旧插件页面无论成败都提示"执行成功"。
# 现在: 边解压边通过管道写给 mysql, 不落临时文件; 不带 -f, 任何一条语句失败都整体报错;
# 密码通过环境变量传递, 不出现在命令行。
# ---------------------------------------------------------------------------------

import gzip
import itertools
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import time
import zipfile
import zlib

CHUNK = 1024 * 1024
SUFFIXES = ('.sql', '.sql.gz', '.gz', '.zip', '.tar.gz', '.tgz')
DB_NAME_RE = re.compile(r'^[A-Za-z0-9_.\-]{1,64}$')
FILE_NAME_RE = re.compile(r'^[A-Za-z0-9_.@\-]{1,255}$')


def valid_db_name(name):
    return bool(DB_NAME_RE.match(str(name)))


def valid_file_name(name):
    name = str(name)
    return bool(FILE_NAME_RE.match(name)) and '..' not in name and name.lower().endswith(SUFFIXES)


def resolve_in_dir(directory, name):
    """目录内的普通文件(拒绝路径穿越和符号链接), 否则返回 None。"""
    if not valid_file_name(name):
        return None
    base = os.path.realpath(directory)
    path = os.path.join(base, name)
    if os.path.islink(path) or not os.path.isfile(path):
        return None
    if os.path.dirname(os.path.realpath(path)) != base:
        return None
    return path


class ImportError_(Exception):
    pass


def _sql_streams(path, raw):
    """按顺序产出可读的二进制流。raw 是已打开的原始文件(用于计算进度)。

    压缩包里只取 .sql 文件(zip 按文件名排序, tar 按包内顺序)。
    """
    lower = path.lower()
    if lower.endswith('.zip'):
        with zipfile.ZipFile(raw) as zf:
            infos = [i for i in zf.infolist() if i.filename.lower().endswith('.sql') and not i.is_dir()]
            if not infos:
                raise ImportError_('压缩包里没有 .sql 文件')
            seen = set()
            for i in infos:
                if i.filename in seen:
                    # 同名成员按名字读取会两次读到同一个, 无法判断用户想导入哪个
                    raise ImportError_('压缩包里有重名文件: %s' % i.filename)
                seen.add(i.filename)
            for i in sorted(infos, key=lambda x: x.filename):
                with zf.open(i) as fp:
                    yield fp
        return
    if lower.endswith('.tar.gz') or lower.endswith('.tgz'):
        with tarfile.open(fileobj=raw, mode='r|gz') as tf:
            found = False
            for m in tf:
                if m.isfile() and m.name.lower().endswith('.sql'):
                    found = True
                    yield tf.extractfile(m)
            if not found:
                raise ImportError_('压缩包里没有 .sql 文件')
        return
    if lower.endswith('.gz'):
        with gzip.GzipFile(fileobj=raw, mode='rb') as fp:
            yield fp
        return
    yield raw


# 读取/解压时可能出现的错误(zlib.error: 压缩数据损坏; RuntimeError: 加密的 zip; NotImplementedError: 不支持的压缩方式)
READ_ERRORS = (ImportError_, OSError, EOFError, zlib.error, zipfile.BadZipFile, tarfile.TarError,
               gzip.BadGzipFile, RuntimeError, NotImplementedError, ValueError)


def _chunks(path, raw):
    """依次产出要写给 mysql 的数据块; 多个文件之间补一个换行。"""
    for stream in _sql_streams(path, raw):
        while True:
            chunk = stream.read(CHUNK)
            if not chunk:
                break
            yield chunk
        yield b'\n'


def mysql_command(mysql_bin, dbname, defaults_file=None, socket=None, user='root'):
    cmd = [mysql_bin]
    if defaults_file:
        # --defaults-file 必须是第一个参数
        cmd.append('--defaults-file=' + defaults_file)
    if socket:
        cmd.append('--socket=' + socket)
    cmd += ['--user=' + user, '--max-allowed-packet=1073741824', '--', dbname]
    return cmd


def import_sql_file(path, dbname, mysql_bin, password='', defaults_file=None, socket=None,
                    progress=None):
    """把 path 导入到 dbname。成功返回 (True, 信息), 失败返回 (False, 错误)。

    progress(done_bytes, total_bytes): 可选, 按读取的原始(压缩)文件字节数回调。
    """
    if not valid_db_name(dbname):
        return False, '数据库名不正确'
    if not os.path.isfile(path):
        return False, '导入文件不存在'
    total = os.path.getsize(path)
    env = os.environ.copy()
    env['MYSQL_PWD'] = password or ''
    cmd = mysql_command(mysql_bin, dbname, defaults_file=defaults_file, socket=socket)

    raw = open(path, 'rb')
    chunks = _chunks(path, raw)
    # 先读到第一段有内容的数据再启动 mysql: 空文件/解压后为空的压缩包直接报错, 不能提示"导入成功"。
    # 前导的纯空白块直接丢弃(对 SQL 没有意义), 只保留第一个有内容的块, 内存不随空白长度增长。
    head = []
    try:
        for chunk in chunks:
            if chunk.strip():
                head.append(chunk)
                break
        else:
            raw.close()
            return False, '导入文件是空的(或解压后没有内容), 没有导入任何数据'
    except READ_ERRORS as e:
        raw.close()
        return False, '读取导入文件失败(文件损坏或不完整, 没有导入任何数据): %s' % (str(e) or e.__class__.__name__)

    err_file = tempfile.TemporaryFile()
    try:
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                stderr=err_file, env=env)
    except OSError as e:
        err_file.close()
        raw.close()
        return False, '无法启动 mysql 客户端: %s' % e

    fed = 0
    read_error = ''
    broken = False
    last = 0
    try:
        for chunk in itertools.chain(head, chunks):
            try:
                proc.stdin.write(chunk)
            except BrokenPipeError:
                broken = True
                break
            fed += len(chunk)
            if progress and time.time() - last >= 1:
                last = time.time()
                progress(min(raw.tell(), total), total)
    except READ_ERRORS as e:
        read_error = str(e) or e.__class__.__name__
    finally:
        raw.close()
        try:
            proc.stdin.close()
        except BrokenPipeError:
            pass
    code = proc.wait()
    err_file.seek(0)
    stderr = err_file.read().decode('utf-8', 'replace')
    err_file.close()
    stderr = '\n'.join(l for l in stderr.splitlines()
                       if 'Using a password on the command line' not in l).strip()

    if read_error:
        return False, '读取导入文件失败(文件可能损坏或不完整, 已导入的部分数据不完整): %s' % read_error
    if code != 0 or broken:
        msg = stderr[-2000:] if stderr else 'mysql 退出码 %s' % code
        return False, '导入失败, 已停止(之前的语句已执行, 数据不完整): ' + msg
    if progress:
        progress(total, total)
    return True, '导入成功, 共写入 %s SQL' % human_size(fed)


def human_size(n):
    for unit in ('B', 'KB', 'MB', 'GB'):
        if n < 1024 or unit == 'GB':
            return ('%d%s' % (n, unit)) if unit == 'B' else ('%.1f%s' % (n, unit))
        n /= 1024.0


def print_progress(done, total):
    pct = int(done * 100 / total) if total else 100
    sys.stdout.write('\r导入进度: %3d%%  %s / %s' % (pct, human_size(done), human_size(total)))
    if done >= total:
        sys.stdout.write('\n')
    sys.stdout.flush()


def analyze_database(mysql_bin, dbname, password='', defaults_file=None):
    """导入后刷新表统计信息。

    InnoDB 的行数/大小是估算值, MySQL 8.0 还会把 information_schema 的统计缓存 24 小时
    (information_schema_stats_expiry), 刚导入完时面板显示的大小会明显偏小(实测 1.19GB 显示约 0.9GB),
    看起来像"数据丢了"。ANALYZE TABLE 之后显示正常。失败不影响导入结果。
    """
    if not valid_db_name(dbname):
        return False
    env = os.environ.copy()
    env['MYSQL_PWD'] = password or ''
    base = [mysql_bin] + (['--defaults-file=' + defaults_file] if defaults_file else []) + ['--user=root']
    sql = ("SELECT table_name FROM information_schema.tables WHERE table_schema='%s' "
           "AND table_type='BASE TABLE'" % dbname)
    try:
        r = subprocess.run(base + ['-N', '-B', '-e', sql], capture_output=True, env=env, timeout=120)
        if r.returncode != 0:
            return False
        tables = [t for t in r.stdout.decode('utf-8', 'replace').splitlines() if t]
        for i in range(0, len(tables), 50):
            names = ', '.join('`%s`.`%s`' % (dbname, t.replace('`', '``')) for t in tables[i:i + 50])
            subprocess.run(base + ['-N', '-e', 'ANALYZE TABLE ' + names], capture_output=True, env=env,
                           timeout=600)
    except (OSError, subprocess.SubprocessError):
        return False
    return True


def run_import(directory, file_name, dbname, mysql_bin, password='', defaults_file=None, progress=False):
    """插件导入入口: 校验文件名/库名, 只允许 directory 里的文件, 导入后刷新统计。返回 (ok, msg)。"""
    if not valid_db_name(dbname):
        return False, '数据库名不正确!'
    if not valid_file_name(file_name):
        return False, '文件名不正确, 只支持 .sql/.sql.gz/.gz/.zip/.tar.gz, 文件名只能包含字母、数字、下划线、点、@和连字符!'
    path = resolve_in_dir(directory, file_name)
    if not path:
        return False, '导入文件不存在: ' + file_name
    ok, msg = import_sql_file(path, dbname, mysql_bin, password=password, defaults_file=defaults_file,
                              progress=print_progress if progress else None)
    if ok:
        analyze_database(mysql_bin, dbname, password=password, defaults_file=defaults_file)
    return ok, msg


TABLE_NAME_RE = re.compile(r'^[A-Za-z0-9_$\-]{1,64}$')


def dump_database(dump_bin, dbname, filename, password='', defaults_file=None, table='', extra=None):
    """mysqldump/mariadb-dump 备份到 filename(.sql.gz)。返回 (ok, msg)。

    以前是 "mysqldump ... | gzip > 文件", 管道的退出码是 gzip 的: mysqldump 中途失败
    (MySQL 5.7 的 mysqldump 默认 max_allowed_packet 只有 24M, 遇到大行报 Error 2020)
    只留下半个备份, 却提示"备份成功", 恢复后数据缺失。现在:
      - 客户端 max_allowed_packet 提到 1G;
      - 同时备份存储过程/函数(--routines)、事件(--events)和触发器;
      - 统一 utf8mb4, 防止表情等 4 字节字符变成 ?;
      - 先写临时文件, 只有 mysqldump 正常结束才改名为正式备份, 失败返回错误原文。
    """
    if not valid_db_name(dbname):
        return False, '数据库名不正确'
    if table and not TABLE_NAME_RE.match(table):
        return False, '表名不正确'
    cmd = [dump_bin]
    if defaults_file:
        cmd.append('--defaults-file=' + defaults_file)
    cmd += ['--user=root', '--single-transaction', '--quick', '--default-character-set=utf8mb4',
            '--max-allowed-packet=1073741824', '--triggers']
    if not table:
        # 整库备份才带上存储过程/函数和事件(单表备份恢复时不应改动库里的其它对象)
        cmd += ['--routines', '--events']
    cmd += list(extra or [])
    cmd.append(dbname)
    if table:
        cmd.append(table)
    env = os.environ.copy()
    env['MYSQL_PWD'] = password or ''

    directory = os.path.dirname(os.path.abspath(filename))
    fd, tmp = tempfile.mkstemp(dir=directory, prefix='.dump_', suffix='.tmp')
    err_file = tempfile.TemporaryFile()
    try:
        with os.fdopen(fd, 'wb') as raw:
            with gzip.GzipFile(fileobj=raw, mode='wb') as gz:
                try:
                    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=err_file, env=env)
                except OSError as e:
                    return False, '无法启动备份程序: %s' % e
                while True:
                    chunk = proc.stdout.read(CHUNK)
                    if not chunk:
                        break
                    gz.write(chunk)
                proc.stdout.close()
                code = proc.wait()
        err_file.seek(0)
        stderr = err_file.read().decode('utf-8', 'replace')
        stderr = '\n'.join(l for l in stderr.splitlines()
                           if 'Using a password on the command line' not in l
                           and 'Warning: A partial dump from a server that has GTIDs' not in l).strip()
        if code != 0:
            return False, '备份失败(退出码 %s): %s' % (code, stderr[-2000:] or '未知错误')
        os.replace(tmp, filename)
        tmp = None
        return True, filename
    except OSError as e:
        return False, '备份失败: %s' % e
    finally:
        err_file.close()
        if tmp and os.path.exists(tmp):
            os.unlink(tmp)


def run_backup_script(panel_dir, script, dbname, keep='3'):
    """手动备份: 运行插件的备份脚本, 按退出码返回 (ok, msg)。

    以前 setDbBackup 用 os.system 执行后一律返回成功, 备份失败界面也显示"备份完成"。
    脚本的日志行(★ 开头)作为提示信息返回。
    """
    if not valid_db_name(dbname):
        return False, '数据库名不正确!'
    python_bin = os.path.join(panel_dir, 'bin', 'python3')
    if not os.path.exists(python_bin):
        python_bin = sys.executable or 'python3'
    try:
        r = subprocess.run([python_bin, script, 'database', dbname, str(keep)], cwd=panel_dir,
                           stdin=subprocess.DEVNULL, capture_output=True, timeout=6 * 3600)
    except subprocess.TimeoutExpired:
        return False, '备份超时'
    except OSError as e:
        return False, '无法运行备份脚本: %s' % e
    out = r.stdout.decode('utf-8', 'replace')
    err = r.stderr.decode('utf-8', 'replace').strip()
    lines = [l.strip().lstrip('★').strip() for l in out.splitlines() if l.strip().startswith('★')]
    msg = '\n'.join(lines)
    if r.returncode != 0:
        detail = msg or err[-2000:] or ('退出码 %s' % r.returncode)
        if '备份失败' not in detail:
            detail = '备份失败: ' + detail
        return False, detail
    if not lines or '备份失败' in msg or '不存在' in msg:
        return False, msg or (err[-2000:] if err else '备份失败: 备份脚本没有输出结果')
    return True, msg
