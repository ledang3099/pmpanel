# coding:utf-8

import sys
import io
import os
import time
import re
import json
import subprocess

# print(sys.platform)
if sys.platform != "darwin":
    os.chdir("/www/server/pmpanel")


web_dir = os.getcwd() + "/web"
if os.path.exists(web_dir):
    sys.path.append(web_dir)
    os.chdir(web_dir)

import core.mw as mw
import core.db as db

app_debug = False
if mw.isAppleSystem():
    app_debug = True


def getPluginName():
    return 'backup_ftp'


def getPluginDir():
    return mw.getPluginDir() + '/' + getPluginName()


sys.path.append(getPluginDir() + "/class")
from ftp_client import FtpPSClient


def getServerDir():
    return mw.getServerDir() + '/' + getPluginName()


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

def checkArgs(data, ck=[]):
    for i in range(len(ck)):
        if not ck[i] in data:
            return (False, mw.returnJson(False, '参数:(' + ck[i] + ')没有!'))
    return (True, mw.returnJson(True, 'ok'))


def status():
    return 'start'


def getConf():
    cfg = getServerDir() + "/cfg.json"
    if not os.path.exists(cfg):
        rdata = {
            'use_sftp':False,
        }
        return mw.returnJson(False, "未配置", rdata)
    data = mw.readFile(cfg)
    data = json.loads(data)
    return mw.returnJson(True, "OK", data)


def setConf():
    args = getArgs()
    data = checkArgs(args, ['use_sftp', 'ftp_user',
                            'ftp_pass', 'ftp_host', 'backup_path'])
    if not data[0]:
        return data[1]

    cfg = getServerDir() + "/cfg.json"

    values = ['ftp_user',
              'ftp_pass',
              'ftp_host']
    for v in values:
        if args[v] == '':
            return mw.returnJson(False, '必填资料不能为空，请核实!', [])

    if args['backup_path'] == '':
        args['backup_path'] = "/backup"

    try:
        ftp = FtpPSClient(load_config=False)
        ftp.injection_config(args)
        data = ftp.getList("/")
        if data:
            mw.writeFile(cfg, mw.getJson(args))
            return mw.returnJson(True, '设置成功', [])
    except Exception as e:
        return mw.returnJson(False, "FTP校验失败，请核实!\n" + str(e), [])


def getList():
    cfg = getServerDir() + "/cfg.json"
    if not os.path.exists(cfg):
        return mw.returnJson(False, "未配置FTP,请点击`账户设置`", [])

    args = getArgs()
    data = checkArgs(args, ['path'])
    if not data[0]:
        return data[1]

    try:
        ftp = FtpPSClient()
        flist = ftp.getList(args['path'])
        return mw.returnJson(True, "ok", flist)
    except Exception as e:
        return mw.returnJson(False, str(e), [])


def createDir():
    cfg = getServerDir() + "/cfg.json"
    if not os.path.exists(cfg):
        return mw.returnJson(False, "未配置FTP,请点击`账户设置`", [])

    args = getArgs()
    data = checkArgs(args, ['path', 'name'])
    if not data[0]:
        return data[1]

    ftp = FtpPSClient()
    isok = ftp.createDir(args['path'], args['name'])
    if isok:
        return mw.returnJson(True, "创建成功")
    return mw.returnJson(False, "创建失败")


def deleteDir():
    args = getArgs()
    data = checkArgs(args, ['dir_name', 'path'])
    if not data[0]:
        return data[1]

    ftp = FtpPSClient()
    isok = ftp.deleteDir(args['path'], args['dir_name'])
    if isok:
        return mw.returnJson(True, "删除成功")
    return mw.returnJson(False, "删除失败")


def deleteFile():
    args = getArgs()
    data = checkArgs(args, ['path', 'filename'])
    if not data[0]:
        return data[1]

    ftp = FtpPSClient()
    isok = ftp.deleteFile(args['path'] + "/" + args['filename'])
    if isok:
        return mw.returnJson(True, "删除成功")
    return mw.returnJson(False, "删除失败")

def findPathName(path, filename):
    if not os.path.isdir(path):
        return []
    with os.scandir(path) as entries:
        return [
            {'filename': entry.path} for entry in entries
            if entry.is_file() and entry.name.startswith(filename + '_') and entry.name.endswith('.gz')
        ]

def backupAllFunc(stype):

    name = sys.argv[2]
    num = sys.argv[3]

    backup_script = os.path.join(mw.getPanelDir(), 'scripts', 'backup.py')
    args = [stype, name, num]
    if stype in ('site', 'path'):
        args.append(sys.argv[4] if len(sys.argv) > 4 else '')

    backup_dir = mw.getBackupDir()
    if stype.startswith('database_'):
        plugin_name = stype[len('database_'):]
        args = ['database', name, num]
        backup_script = os.path.join(mw.getPanelDir(), 'plugins', plugin_name, 'scripts', 'backup.py')
        directory = os.path.join(backup_dir, 'database', plugin_name)
        prefix = 'db_' + name
        stype = 'database'
    elif stype == 'database':
        directory = os.path.join(backup_dir, 'database', 'mysql')
        prefix = 'db_' + name
    elif stype == 'site':
        directory = os.path.join(backup_dir, 'site')
        prefix = 'web_' + name
    else:
        directory = os.path.join(backup_dir, 'path')
        prefix = 'path_' + os.path.basename(name)

    backups = findPathName(directory, prefix)
    subprocess.run([sys.executable, backup_script, *args], check=True)
    files = findPathName(directory, prefix)
    if not files:
        raise SystemExit('FTP backup did not produce an archive')
    filename = max(item['filename'] for item in files)

    mw.echoInfo("准备上传文件 {}".format(filename))
    ftp = FtpPSClient()
    if not ftp.uploadFile(filename, stype):
        raise SystemExit('FTP backup upload failed')

    # print(backups)
    backups = sorted(backups, key=lambda x: x['filename'], reverse=False)
    mw.echoStart('开始删除远程备份')
    num = int(num)
    sep = len(backups) - num
    if sep > -1:
        for backup in backups:
            fn = os.path.basename(backup['filename'])
            object_name = ftp.buildDirName(stype, fn)
            ftp.deleteFile(object_name)
            mw.echoInfo("已清理远程过期备份文件：" + object_name)
            sep -= 1
            if sep < 0:
                break
    mw.echoEnd('结束删除远程备份')

    return ''


def in_array(name, arr=[]):
    for x in arr:
        if name == x:
            return True
    return False


def installPreInspection():
    return 'ok'

if __name__ == "__main__":
    func = sys.argv[1]
    if func == 'status':
        print(status())
    elif func == 'start':
        print(start())
    elif func == 'stop':
        print(stop())
    elif func == 'restart':
        print(restart())
    elif func == 'reload':
        print(reload())
    elif func == 'install_pre_inspection':
        print(installPreInspection())
    elif func == 'conf':
        print(getConf())
    elif func == 'set_config':
        print(setConf())
    elif func == "get_list":
        print(getList())
    elif func == "create_dir":
        print(createDir())
    elif func == "delete_dir":
        print(deleteDir())
    elif func == 'delete_file':
        print(deleteFile())
    elif in_array(func, ['site', 'database', 'path']) or func.find('database_') > -1:
        print(backupAllFunc(func))
    else:
        print('error')
