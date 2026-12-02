# coding:utf-8

import sys
import io
import os
import time
import re
import json

web_dir = os.getcwd() + "/web"
if os.path.exists(web_dir):
    sys.path.append(web_dir)
    os.chdir(web_dir)

import core.mw as mw

app_debug = False
if mw.isAppleSystem():
    app_debug = True


def getPluginName():
    return 'webhook'


def getPluginDir():
    return mw.getPluginDir() + '/' + getPluginName()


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


def getCfgFilePath():
    return getServerDir() + "/cfg.json"


def initCfg():
    cfg = getCfgFilePath()
    data = []
    mw.writeFile(cfg, json.dumps(data))


def getCfg():
    cfg = getCfgFilePath()
    if not os.path.exists(cfg):
        initCfg()

    data = mw.readFile(cfg)
    data = json.loads(data)
    return data


def addCfg(val):
    cfg = getCfgFilePath()
    data = getCfg()
    data.append(val)
    mw.writeFile(cfg, json.dumps(data))


def status():
    return 'start'


def addHook():
    args = getArgs()
    data = checkArgs(args, ['title', "shell"])
    if not data[0]:
        return data[1]

    hook = {}
    hook['title'] = args['title']
    if hook['title'] == '':
        return mw.returnJson(False, '名称不能为空!')

    import secrets
    hook['access_key'] = secrets.token_hex(16)
    hook['count'] = 0
    hook['addtime'] = int(time.time())
    hook['uptime'] = 0

    script_dir = getServerDir() + "/scripts"
    if not os.path.exists(script_dir):
        os.mkdir(script_dir)

    addCfg(hook)
    shellFile = script_dir + '/' + hook['access_key']
    mw.writeFile(shellFile, args['shell'])
    return mw.returnJson(True, '添加成功!')

def addHookShell(args):
    if args['title'] == '':
        return mw.returnJson(False, '名称不能为空!')

    hook = {}
    hook['title'] = args['title']
    import secrets
    hook['access_key'] = secrets.token_hex(16)
    hook['count'] = 0
    hook['addtime'] = int(time.time())
    hook['uptime'] = 0

    script_dir = getServerDir() + "/scripts"
    if not os.path.exists(script_dir):
        os.mkdir(script_dir)

    addCfg(hook)
    shellFile = script_dir + '/' + hook['access_key']
    mw.writeFile(shellFile, args['shell'])
    return mw.returnJson(True, '添加成功!')


def getList():
    data = getCfg()

    rdata = {}
    rdata['list'] = data
    rdata['script_dir'] = getServerDir() + "/scripts"
    return mw.returnJson(True, 'ok', rdata)


def getLog():
    args = getArgs()
    check_arg = checkArgs(args, ['path'])
    if not check_arg[0]:
        return check_arg[1]

    logPath = args['path']

    content = mw.getLastLine(logPath, 500)
    return mw.returnJson(True, 'ok', content)

def getLogCb(args):
    # print(args)
    logPath = args['path']
    content = mw.getLastLine(logPath, 3000)
    return mw.returnData(True, 'ok', content)


def runShellArgs(args):
    import hmac
    import subprocess
    access_key = str(args.get('access_key', ''))
    if not re.match(r'^[0-9a-f]{32}$', access_key):
        return mw.returnJson(False, '指定Hook不存在!')
    data = getCfg()
    for i in range(len(data)):
        if hmac.compare_digest(str(data[i]['access_key']), access_key):
            script_dir = getServerDir() + "/scripts"
            shellFile = script_dir + '/' + data[i]['access_key']
            param = args['params']
            if param == '':
                param = 'no-parameters'

            # 旧版把参数直接拼接进shell命令, 可注入任意命令; 现在作为独立参数传递, 不经过shell
            params = re.sub("\"", '', param).split()
            log = open(shellFile + '.log', 'ab')
            subprocess.Popen(['bash', shellFile] + params, stdout=log, stderr=subprocess.STDOUT,
                             stdin=subprocess.DEVNULL, start_new_session=True)
            log.close()
            data[i]['count'] += 1
            data[i]['uptime'] = int(time.time())
            mw.writeFile(getCfgFilePath(), json.dumps(data))
            return mw.returnJson(True, '运行成功!')
    return mw.returnJson(False, '指定Hook不存在!')

def getRunShellCmd():
    args = getArgs()
    check_arg = checkArgs(args, ['access_key'])
    if not check_arg[0]:
        return check_arg[1]

    script_dir = getServerDir() + "/scripts"
    shellFile = script_dir + '/' + args['access_key']
    param = ''
    if 'params' in args:
        param = args['params']
    param = re.sub("\"", '', param)
    
    cmd = ""
    cmd += "git config --global credential.helper store\n"
    cmd += "git config --global pull.rebase false\n"
    cmd += "bash {} {}".format(shellFile, param)
    return mw.returnJson(True, 'ok', cmd)


def runShell():
    args = getArgs()
    check_arg = checkArgs(args, ['access_key'])
    if not check_arg[0]:
        return check_arg[1]

    args['params'] = 'panel-test'
    return runShellArgs(args)


def delHook():
    args = getArgs()
    check_arg = checkArgs(args, ['access_key'])
    if not check_arg[0]:
        return check_arg[1]

    data = getCfg()
    newdata = []
    for hook in data:
        if hook['access_key'] == args['access_key']:
            continue
        newdata.append(hook)

    jsonFile = getCfgFilePath()
    shellFile = getServerDir() + "/scripts/" + args['access_key']
    if not os.path.exists(shellFile):
        return mw.returnJson(False, '删除失败!')
    os.remove(shellFile)
    log_file = "{}.log".format(shellFile)
    if os.path.exists(log_file):
        os.remove(log_file)

    mw.writeFile(jsonFile, json.dumps(newdata))
    return mw.returnJson(True, '删除成功!')


def contentReplace(content):
    service_path = mw.getServerDir()
    content = content.replace('{$ROOT_PATH}', mw.getFatherDir())
    return content


def configTpl():
    path = getPluginDir() + '/tpl'
    pathFile = os.listdir(path)
    tmp = []
    for one in pathFile:
        file = path + '/' + one
        tmp.append(file)
    return mw.getJson(tmp)

def readConfigTpl():
    args = getArgs()
    data = checkArgs(args, ['file', 'title'])
    if not data[0]:
        return data[1]

    if args['title'] == '':
        return mw.returnJson(False, '名称不能为空!')

    content = mw.readFile(args['file'])
    content = contentReplace(content)

    content = content.replace('{$REPO}', args['title'])
    content = content.replace('{$REPO_NAME}', mw.md5(args['title']))

    return mw.returnJson(True, 'ok', content)

if __name__ == "__main__":
    func = sys.argv[1]
    if func == 'status':
        print(status())
    elif func == "add_hook":
        print(addHook())
    elif func == "get_list":
        print(getList())
    elif func == "run_shell":
        print(runShell())
    elif func == 'run_shell_cmd':
        print(getRunShellCmd())
    elif func == 'del_hook':
        print(delHook())
    elif func == 'get_log':
        print(getLog())
    elif func == 'config_tpl':
        print(configTpl())
    elif func == 'read_config_tpl':
        print(readConfigTpl())
    else:
        print('error')
