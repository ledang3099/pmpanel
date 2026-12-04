# coding:utf-8

import sys
import io
import os
import time
import json
import fcntl
import report
from datetime import datetime, timedelta

web_dir = os.getcwd() + "/web"
if os.path.exists(web_dir):
    sys.path.append(web_dir)
    os.chdir(web_dir)

import core.mw as mw
from utils.crontab import crontab as MwCrontab

app_debug = False
if mw.isAppleSystem():
    app_debug = True


def getPluginName():
    return 'webstats'


def getPluginDir():
    return mw.getPluginDir() + '/' + getPluginName()


def getServerDir():
    return mw.getServerDir() + '/' + getPluginName()


def getConf():
    conf = getServerDir() + "/lua/config.json"
    return conf


def getGlobalConf():
    conf = getConf()
    content = mw.readFile(conf)
    result = json.loads(content)
    return result

def pSqliteDb(dbname='web_logs', site_name='unset', fn="logs"):
    db_dir = getServerDir() + '/logs/' + site_name
    if not os.path.exists(db_dir):
        mw.execShell('mkdir -p ' + db_dir)

    name = fn
    file = db_dir + '/' + name + '.db'

    if not os.path.exists(file):
        conn = mw.M(dbname).dbPos(db_dir, name)
        sql = mw.readFile(getPluginDir() + '/conf/init.sql')
        sql_list = sql.split(';')
        for index in range(len(sql_list)):
            conn.execute(sql_list[index], ())
    else:
        conn = mw.M(dbname).dbPos(db_dir, name)

    conn.execute("PRAGMA synchronous = 0", ())
    conn.execute("PRAGMA page_size = 4096", ())
    conn.execute("PRAGMA journal_mode = wal", ())

    conn.autoTextFactory()

    return conn


def migrateSiteHotLogs(site_name, query_date):
    # Keep new writes in logs.db. Old history databases remain readable.
    # Copying only the main file of a live WAL database loses pending writes.
    day = datetime.now().date()
    retention = int(getGlobalConf()['global']['save_day'])
    cutoff = int(datetime.combine(day - timedelta(days=max(1, retention)), datetime.min.time()).timestamp())
    aggregate_cutoff = int((day - timedelta(days=180)).strftime('%Y%m%d00'))
    try:
        report.retain(report.directory(getServerDir(), site_name), cutoff, aggregate_cutoff)
    except (OSError, ValueError, report.sqlite3.Error) as error:
        return mw.returnMsg(False, f"{site_name} 保留策略失败: {error}")
    return mw.returnMsg(True, f"{site_name} 保留策略完成")


def migrateHotLogs(query_date="today"):
    # 使用文件锁防止并发迁移
    lock_file = getServerDir() + "/logs/migrate_hot_logs.lock"
    lock_fd = None

    try:
        lock_fd = os.fdopen(os.open(lock_file, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600), 'w')
        fcntl.flock(lock_fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

        print("开始迁移热日志...")
        sites = mw.M('sites').field('name').order("add_time").select()

        unset_site = {"name": "unset"}
        sites.append(unset_site)

        total_sites = len(sites)
        success_count = 0
        fail_count = 0

        for i, site_info in enumerate(sites):
            site_name = site_info["name"]
            print(f"\n[{i+1}/{total_sites}] 处理站点: {site_name}")
            migrate_res = migrateSiteHotLogs(site_name, query_date)
            if migrate_res["status"]:
                success_count += 1
            else:
                fail_count += 1
                print(f"[{site_name}] 迁移失败: {migrate_res['msg']}")

        print(f"\n迁移完成! 成功: {success_count}, 失败: {fail_count}")

        return mw.returnMsg(True, f"logs migrate ok, success: {success_count}, fail: {fail_count}")

    except BlockingIOError:
        print("正在迁移中，跳过")
        return mw.returnMsg(True, "正在迁移中，跳过")
    except Exception as e:
        print(f"migrateHotLogs error: {e}")
        return mw.returnMsg(False, f"migrateHotLogs error: {e}")
    finally:
        if lock_fd:
            try:
                fcntl.flock(lock_fd.fileno(), fcntl.LOCK_UN)
                lock_fd.close()
            except:
                pass