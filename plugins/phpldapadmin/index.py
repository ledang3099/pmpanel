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
import thisdb
from utils.site import sites as MwSites

app_debug = False
if mw.isAppleSystem():
    app_debug = True


def getPluginName():
    return 'phpldapadmin'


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


def getConf():
    return mw.getServerDir() + '/web_conf/nginx/vhost/phpldapadmin.conf'


def isModern():
    return os.path.isfile(getServerDir() + '/phpldapadmin-v2/artisan')


def vhostTemplate():
    name = 'phpldapadmin-v2.conf' if isModern() else 'phpldapadmin.conf'
    return getPluginDir() + '/conf/' + name


def getConfInc():
    if isModern():
        return getServerDir() + '/phpldapadmin-v2/.env'
    return getServerDir() + "/" + getCfg()['path'] + '/config/config.php'


def getPort():
    file = getConf()
    content = mw.readFile(file)
    rep = r'listen\s*(.*);'
    tmp = re.search(rep, content)
    return tmp.groups()[0].strip()


def getHomePage():
    try:
        port = getPort()
        ip = '127.0.0.1'
        if not mw.isAppleSystem():
            ip = mw.getLocalIp()

        cfg = getCfg()
        auth = cfg['username']+':'+cfg['password']
        path = '/' if isModern() else '/' + cfg['path'] + '/index.php'
        url = 'http://' + auth + '@' + ip + ':' + port + path
        return mw.returnJson(True, 'OK', url)
    except Exception as e:
        return mw.returnJson(False, '插件未启动!')


def getPhpVer():
    versions = MwSites.instance().getPhpVersion()
    if isinstance(versions, dict):
        versions = versions['data']
    if not isModern() and any(str(version['version']) == '74' for version in versions) and supportsPhp('74'):
        return '74'
    eligible = []
    for version in versions:
        name = str(version['version'])
        if supportsPhp(name):
            match = re.search(r'(?:^|\D)([578])\.?([0-9])(?:\D|$)', name)
            if match:
                eligible.append((tuple(map(int, match.groups())), name))
    return max(eligible, default=((), ''))[1]


def supportsPhp(name):
    match = re.search(r'(?:^|\D)([578])\.?([0-9])(?:\D|$)', name)
    if not match:
        return False
    version = tuple(map(int, match.groups()))
    if isModern() and version < (8, 4):
        return False
    conf_dir = mw.getServerDir() + '/web_conf/php/conf'
    return os.path.isfile(os.path.join(conf_dir, f'enable-php-{name}.conf'))


def getCachePhpVer():
    cache_file = getServerDir() + '/php.pl'
    if os.path.isfile(cache_file):
        version = mw.readFile(cache_file).strip()
        if supportsPhp(version):
            return version
    version = getPhpVer()
    if version:
        mw.writeFile(cache_file, version)
    return version


def contentReplace(content):
    service_path = mw.getServerDir()
    php_ver = getCachePhpVer()
    tmp = mw.execShell('cat /dev/urandom | head -n 32 | md5sum | head -c 16')
    blowfish_secret = tmp[0].strip()
    # print php_ver
    php_conf_dir = mw.getServerDir() + '/web_conf/php/conf'
    content = content.replace('{$ROOT_PATH}', mw.getFatherDir())
    content = content.replace('{$SERVER_PATH}', service_path)
    content = content.replace('{$PHP_CONF_PATH}', php_conf_dir)
    content = content.replace('{$PHP_VER}', php_ver)
    content = content.replace('{$BLOWFISH_SECRET}', blowfish_secret)

    cfg = getCfg()
    content = content.replace('{$PMA_PATH}', cfg['path'])

    port = cfg["port"]
    rep = r'listen\s*(.*);'
    content = re.sub(rep, "listen " + port + ';', content)
    return content


def initCfg():
    cfg = getServerDir() + "/cfg.json"
    if not os.path.exists(cfg):
        data = {}
        data['port'] = '988'
        data['path'] = ''
        data['username'] = 'admin'
        data['password'] = 'admin'
        mw.writeFile(cfg, json.dumps(data))


def setCfg(key, val):
    cfg = getServerDir() + "/cfg.json"
    data = mw.readFile(cfg)
    data = json.loads(data)
    data[key] = val
    mw.writeFile(cfg, json.dumps(data))


def getCfg():
    cfg = getServerDir() + "/cfg.json"
    data = mw.readFile(cfg)
    data = json.loads(data)
    return data


def returnCfg():
    cfg = getServerDir() + "/cfg.json"
    data = mw.readFile(cfg)
    return data


def status():
    conf = getConf()
    conf_inc = getConfInc() if os.path.isfile(getServerDir() + '/cfg.json') else ''
    # 两个文件都在，才算启动成功
    if os.path.exists(conf) and os.path.exists(conf_inc):
        return 'start'
    return 'stop'


def __release_port(port):
    from collections import namedtuple
    try:
        from utils.firewall import Firewall as MwFirewall
        MwFirewall.instance().addAcceptPort(port, 'phpLDAPadmin默认端口', 'port')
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
        return "Release failed {}".format(e)


def openPort():
    conf = getCfg()
    port = conf['port']
    for i in [port]:
        __release_port(i)
    return True


def delPort():
    conf = getCfg()
    port = conf['port']
    for i in [port]:
        __delete_port(i)
    return True


def start():
    if not getCachePhpVer():
        return '请先配置 PHP-FPM，phpLDAPadmin 2.x 需要 PHP 8.4 或更高版本。'
    initCfg()
    openPort()

    pma_dir = getServerDir() + "/phpldapadmin"
    if os.path.exists(pma_dir):
        rand_str = mw.getRandomString(6)
        rand_str = rand_str.lower()
        pma_dir_dst = pma_dir + "_" + rand_str
        mw.execShell("mv " + pma_dir + " " + pma_dir_dst)
        setCfg('path', 'phpldapadmin_' + rand_str)

    file_tpl = vhostTemplate()
    file_run = getConf()
    if not os.path.exists(file_run):
        centent = mw.readFile(file_tpl)
        centent = contentReplace(centent)
        mw.writeFile(file_run, centent)

    pma_path = getServerDir() + '/pma.pass'
    if not os.path.exists(pma_path):
        username = mw.getRandomString(8)
        password = mw.getRandomString(10)
        pass_cmd = username + ':' + mw.hasPwd(password)
        setCfg('username', username)
        setCfg('password', password)
        mw.writeFile(pma_path, pass_cmd)

    if not isModern():
        tmp = getServerDir() + "/" + getCfg()["path"] + '/tmp'
        if not os.path.exists(tmp):
            os.mkdir(tmp)
            mw.execShell("chown -R www:www " + tmp)

        conf_run = getServerDir() + "/" + getCfg()["path"] + '/config/config.php'
        if not os.path.exists(conf_run):
            conf_tpl = getPluginDir() + '/conf/config.php'
            centent = mw.readFile(conf_tpl)
            centent = contentReplace(centent)
            mw.writeFile(conf_run, centent)

    log_a = accessLog()
    log_e = errorLog()

    for i in [log_a, log_e]:
        if os.path.exists(i):
            cmd = "echo '' > " + i
            mw.execShell(cmd)

    mw.restartWeb()
    return 'ok'


def stop():
    conf = getConf()
    if os.path.exists(conf):
        os.remove(conf)
    delPort()
    mw.restartWeb()
    return 'ok'


def restart():
    return start()


def reload():
    file_tpl = vhostTemplate()
    file_run = getConf()
    if os.path.exists(file_run):
        centent = mw.readFile(file_tpl)
        centent = contentReplace(centent)
        mw.writeFile(file_run, centent)
    return start()


def setPhpVer():
    args = getArgs()

    if not 'phpver' in args:
        return 'phpver missing'

    if not supportsPhp(args['phpver']):
        return '当前 PHP 版本不满足要求。'
    cacheFile = getServerDir() + '/php.pl'
    mw.writeFile(cacheFile, args['phpver'])

    file_tpl = vhostTemplate()
    file_run = getConf()

    content = mw.readFile(file_tpl)
    content = contentReplace(content)
    mw.writeFile(file_run, content)

    mw.restartWeb()
    return 'ok'


def getSetPhpVer():
    cacheFile = getServerDir() + '/php.pl'
    if os.path.exists(cacheFile):
        return mw.readFile(cacheFile).strip()
    return ''


def getPmaOption():
    data = getCfg()
    data['has_custom_path'] = not isModern()
    return mw.returnJson(True, 'ok', data)


def getPmaPort():
    try:
        port = getPort()
        return mw.returnJson(True, 'OK', port)
    except Exception as e:
        # print(e)
        return mw.returnJson(False, '插件未启动!')


def setPmaPort():
    args = getArgs()
    data = checkArgs(args, ['port'])
    if not data[0]:
        return data[1]

    port = args['port']
    if not re.fullmatch(r'[0-9]{1,5}', port) or not 81 <= int(port) <= 65535:
        return mw.returnJson(False, '端口必须在 81 至 65535 之间。')

    file = getConf()
    if not os.path.exists(file):
        return mw.returnJson(False, '插件未启动!')
    content = mw.readFile(file)
    rep = r'listen\s*(.*);'
    content = re.sub(rep, "listen " + port + ';', content)
    mw.writeFile(file, content)

    setCfg("port", port)
    mw.restartWeb()
    return mw.returnJson(True, '修改成功!')


def setPmaUsername():
    args = getArgs()
    data = checkArgs(args, ['username'])
    if not data[0]:
        return data[1]

    username = args['username']
    setCfg('username', username)

    cfg = getCfg()
    pma_path = getServerDir() + '/pma.pass'
    username = mw.getRandomString(10)
    pass_cmd = cfg['username'] + ':' + mw.hasPwd(cfg['password'])
    mw.writeFile(pma_path, pass_cmd)

    mw.restartWeb()
    return mw.returnJson(True, '修改成功!')


def setPmaPassword():
    args = getArgs()
    data = checkArgs(args, ['password'])
    if not data[0]:
        return data[1]

    password = args['password']
    setCfg('password', password)

    cfg = getCfg()
    pma_path = getServerDir() + '/pma.pass'
    username = mw.getRandomString(10)
    pass_cmd = cfg['username'] + ':' + mw.hasPwd(cfg['password'])
    mw.writeFile(pma_path, pass_cmd)

    mw.restartWeb()
    return mw.returnJson(True, '修改成功!')


def setPmaPath():
    if isModern():
        return mw.returnJson(False, 'phpLDAPadmin 2.x 使用独立站点根目录。')
    args = getArgs()
    data = checkArgs(args, ['path'])
    if not data[0]:
        return data[1]

    path = args['path']

    if not re.fullmatch(r'[A-Za-z0-9_-]{5,64}', path):
        return mw.returnJson(False, '路径名须由 5 至 64 位字母、数字、下划线或连字符组成。')

    old_path = getServerDir() + "/" + getCfg()['path']
    new_path = getServerDir() + "/" + path

    if os.path.exists(new_path):
        return mw.returnJson(False, '路径已存在。')
    try:
        os.rename(old_path, new_path)
    except OSError:
        return mw.returnJson(False, '无法更改路径。')
    setCfg('path', path)
    return mw.returnJson(True, '修改成功!')


def accessLog():
    return getServerDir() + '/access.log'


def errorLog():
    return getServerDir() + '/error.log'


def installVersion():
    return mw.readFile(getServerDir() + '/version.pl')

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
    elif func == 'conf':
        print(getConf())
    elif func == 'version':
        print(installVersion())
    elif func == 'get_cfg':
        print(returnCfg())
    elif func == 'config_inc':
        print(getConfInc())
    elif func == 'get_home_page':
        print(getHomePage())
    elif func == 'set_php_ver':
        print(setPhpVer())
    elif func == 'get_set_php_ver':
        print(getSetPhpVer())
    elif func == 'get_pma_port':
        print(getPmaPort())
    elif func == 'set_pma_port':
        print(setPmaPort())
    elif func == 'get_pma_option':
        print(getPmaOption())
    elif func == 'set_pma_username':
        print(setPmaUsername())
    elif func == 'set_pma_password':
        print(setPmaPassword())
    elif func == 'set_pma_path':
        print(setPmaPath())
    elif func == 'access_log':
        print(accessLog())
    elif func == 'error_log':
        print(errorLog())
    else:
        print('error')
