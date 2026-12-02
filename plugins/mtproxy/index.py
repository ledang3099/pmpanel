# coding:utf-8

import sys
import io
import os
import time
import re
import subprocess

web_dir = os.getcwd() + "/web"
if os.path.exists(web_dir):
    sys.path.append(web_dir)
    os.chdir(web_dir)

import core.mw as mw

app_debug = False
if mw.isAppleSystem():
    app_debug = True


def getPluginName():
    return 'mtproxy'


def getPluginDir():
    return mw.getPluginDir() + '/' + getPluginName()


def getServerDir():
    return mw.getServerDir() + '/' + getPluginName()


def getServiceTpl():
    path = getPluginDir() + "/init.d/" + getPluginName() + ".service.tpl"
    return path


def getConfEnvTpl():
    path = getPluginDir() + "/conf/mt.toml"
    return path


def getConfEnv():
    path = getServerDir() + "/mt.toml"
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

def status():
    cmd = "ps -ef|grep mtproxy| grep mtg |grep -v grep | grep -v python  | awk '{print $2}'"
    data = mw.execShell(cmd)
    if data[0] == '':
        return 'stop'
    return 'start'


def getServiceFile():
    systemDir = mw.systemdCfgDir()
    return systemDir + '/mtproxy.service'


def getMtproxyPort():
    return '8349'


def __release_port(port):
    from collections import namedtuple
    try:
        from utils.firewall import Firewall as MwFirewall
        MwFirewall.instance().addAcceptPort(port, 'mtproxy', 'port')
        return port
    except Exception as e:
        return "Release failed {}".format(e)

def __delete_port(port):
    from collections import namedtuple
    try:
        from utils.firewall import Firewall as MwFirewall
        MwFirewall.instance().delAcceptPortCmd(port, 'tcp')
        return port
    except Exception as e:
        return "Delete failed {}".format(e)

def openPort():
    port = getMtproxyPort()
    for i in [port]:
        __release_port(i)
    return True

def delPort():
    port = getMtproxyPort()
    for i in [port]:
        __delete_port(i)
    return True


def initDreplace():

    envTpl = getConfEnvTpl()
    dstEnv = getConfEnv()
    current = mw.readFile(dstEnv) if os.path.isfile(dstEnv) else ''
    if not current or re.search(r'^secret\s*=\s*""\s*$', current, re.MULTILINE):
        secret = subprocess.check_output(
            [getServerDir() + '/mtg/mtg', 'generate-secret', '--hex', 'www.telegram.org'],
            text=True,
        ).strip()
        if current:
            env_content = re.sub(r'^secret\s*=\s*""[ \t]*$', f'secret = "{secret}"', current,
                                 count=1, flags=re.MULTILINE)
        else:
            env_content = mw.readFile(envTpl)
            env_content = env_content.replace('{$PORT}', getMtproxyPort())
            env_content = env_content.replace('{$SECRET}', secret)
        fd = os.open(dstEnv, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, 'w') as config:
            os.fchmod(config.fileno(), 0o600)
            config.write(env_content)
        openPort()

    # systemd
    systemDir = mw.systemdCfgDir()
    systemService = systemDir + '/mtproxy.service'
    systemServiceTpl = getServiceTpl()
    if os.path.exists(systemDir) and not os.path.exists(systemService):
        service_path = mw.getServerDir()
        se_content = mw.readFile(systemServiceTpl)
        se_content = se_content.replace('{$SERVER_PATH}', service_path)
        mw.writeFile(systemService, se_content)
        mw.execShell('systemctl daemon-reload')

    return 'ok'


def mtOp(method):
    file = initDreplace()

    if not mw.isAppleSystem():
        mw.execShell('systemctl daemon-reload')
        data = mw.execShell('systemctl ' + method + ' mtproxy')
        if data[1] == '':
            return 'ok'
        return data[1]

    return 'fail'


def start():
    return mtOp('start')


def stop():
    return mtOp('stop')


def restart():
    return mtOp('restart')


def reload():
    return mtOp('reload')


def initdStatus():
    if mw.isAppleSystem():
        return "Apple Computer does not support"

    shell_cmd = 'systemctl status mtproxy | grep loaded | grep "enabled;"'
    data = mw.execShell(shell_cmd)
    if data[0] == '':
        return 'fail'
    return 'ok'

def initdInstall():
    if mw.isAppleSystem():
        return "Apple Computer does not support"
    mw.execShell('systemctl enable mtproxy')
    return 'ok'


def initdUinstall():
    if mw.isAppleSystem():
        return "Apple Computer does not support"
    mw.execShell('systemctl disable mtproxy')
    return 'ok'

def getMtproxyUrl():
    conf = getConfEnv()
    content = mw.readFile(conf)


    rep = r'bind-to\s*=\s*(.*)'
    tmp = re.search(rep, content)
    bind_to = tmp.groups()[0].strip()
    bind_to = bind_to.strip('"')

    rep = r'secret\s*=\s*(.*)'
    tmp = re.search(rep, content)
    secret = tmp.groups()[0].strip()
    secret = secret.strip('"')

    info = bind_to.split(":")

    ip = mw.getLocalIp()

    url = 'tg://proxy?server={0}&port={1}&secret={2}'.format(ip, info[1], secret)
    return mw.returnJson(True, 'ok', url)

def installPreInspection():
    sys = mw.execShell("cat /etc/*-release | grep PRETTY_NAME |awk -F = '{print $2}' | awk -F '\"' '{print $2}'| awk '{print $1}'")

    if sys[1] != '':
        return '不支持该系统'

    sys_id = mw.execShell("cat /etc/*-release | grep VERSION_ID | awk -F = '{print $2}' | awk -F '\"' '{print $2}'")

    sysName = sys[0].strip().lower()
    sysId = sys_id[0].strip()

    if sysName in ('opensuse'):
        return '不支持该系统'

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
    elif func == 'initd_status':
        print(initdStatus())
    elif func == 'initd_install':
        print(initdInstall())
    elif func == 'initd_uninstall':
        print(initdUinstall())
    elif func == 'install_pre_inspection':
        print(installPreInspection())
    elif func == 'conf':
        print(getServiceFile())
    elif func == 'conf_env':
        print(getConfEnv())
    elif func == 'url':
        print(getMtproxyUrl())
    else:
        print('error')
