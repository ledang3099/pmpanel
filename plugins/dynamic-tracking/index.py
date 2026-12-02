# coding:utf-8

import sys
import io
import os
import time
import re

web_dir = os.getcwd() + "/web"
if os.path.exists(web_dir):
    sys.path.append(web_dir)
    os.chdir(web_dir)

import core.mw as mw


app_debug = False
if mw.isAppleSystem():
    app_debug = True


def getPluginName():
    return 'dynamic-tracking'


def getPluginDir():
    return mw.getPluginDir() + '/' + getPluginName()


def getServerDir():
    return mw.getServerDir() + '/' + getPluginName()


def getInitDFile():
    if app_debug:
        return '/tmp/' + getPluginName()
    return '/etc/init.d/' + getPluginName()


def getInitDTpl():
    path = getPluginDir() + "/init.d/" + getPluginName() + ".tpl"
    return path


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
    dir_path = getServerDir() + '/trace'
    if not os.path.exists(dir_path):
        os.mkdir(dir_path)
    return 'start'


def dtOp(method):
    return 'ok'


def start():
    return dtOp('start')


def stop():
    return dtOp('stop')


def restart():
    status = dtOp('restart')
    return status


def reload():
    return dtOp('reload')


def initdStatus():
    return 'ok'


def initdInstall():
    return 'ok'


def initdUinstall():
    return 'ok'


def get_file(args):
    dir_path = getServerDir() + '/trace'

    path = dir_path + '/' + args['file'] + '/main.svg'

    if os.path.exists(path):
        d = mw.readFile(path)
        return mw.returnData(True, 'ok', d)
    else:
        return mw.returnData(False, '无效目录')


def get_file_path(args):
    dir_path = getServerDir() + '/trace'
    path = dir_path + '/' + args['file'] + '/main.svg'
    if os.path.exists(path):
        return mw.returnData(True, 'ok', path)
    else:
        return mw.returnData(False, '无效目录')


def dtGetFilePath():
    args = getArgs()
    data = checkArgs(args, ['file'])
    if not data[0]:
        return data[1]

    dir_path = getServerDir() + '/trace'
    path = dir_path + '/' + args['file'] + '/main.svg'
    if os.path.exists(path):
        return mw.returnJson(True, 'ok', path)
    else:
        return mw.returnJson(False, '无效目录')


def dtRemoveFilePath():
    args = getArgs()
    data = checkArgs(args, ['file'])
    if not data[0]:
        return data[1]

    dir_path = getServerDir() + '/trace'
    path = dir_path + '/' + args['file']
    if os.path.exists(path):
        mw.execShell('rm -rf ' + path)
    return mw.returnJson(True, '删除成功!')


def dtFileList():
    dir_path = getServerDir() + '/trace'
    if not os.path.exists(dir_path):
        os.mkdir(dir_path)

    file_info = []
    for name in os.listdir(dir_path):
        if name == ".DS_Store":
            continue

        # print(name)
        info = {}
        try:
            info['name'] = name
            info['abs_path'] = dir_path + '/' + name + '/main.svg'
        except Exception as e:
            return mw.returnJson(False, str(e))

        file_info.append(info)

    file_info = sorted(file_info, key=lambda x: x['name'], reverse=False)
    return mw.returnJson(True, 'ok!', file_info)


def dtSimpleTrace():
    if mw.isAppleSystem():
        return mw.returnJson(False, 'macosx只能手动执行!')

    args = getArgs()
    data = checkArgs(args, ['pid'])
    if not data[0]:
        return data[1]

    plugins_shell = getPluginDir() + '/shell/simple_trace.sh'
    cmd = plugins_shell + ' "' + args['pid'] + '"'

    data = mw.execShell("bash " + cmd + " &")
    return mw.returnJson(True, '执行成功!')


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
    elif func == 'initd_status':
        print(initdStatus())
    elif func == 'initd_install':
        print(initdInstall())
    elif func == 'initd_uninstall':
        print(initdUinstall())
    elif func == 'run_info':
        print(runInfo())
    elif func == 'conf':
        print(getConf())
    elif func == 'run_log':
        print(runLog())
    elif func == 'file_list':
        print(dtFileList())
    elif func == 'get_file_path':
        print(dtGetFilePath())
    elif func == 'remove_file_path':
        print(dtRemoveFilePath())
    elif func == 'simple_trace':
        print(dtSimpleTrace())
    else:
        print('error')
