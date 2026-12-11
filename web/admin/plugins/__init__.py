# coding:utf-8

# ---------------------------------------------------------------------------------
# PM-Linux面板
# ---------------------------------------------------------------------------------
# Licensed under the Apache License 2.0. See LICENSE and NOTICE.
# ---------------------------------------------------------------------------------

import os
import json
import subprocess
import sys

from flask import Blueprint, render_template
from flask import request

from utils.plugin import plugin as MwPlugin
from admin.user_login_check import panel_login_required


import core.mw as mw
import utils.security as security
import utils.config as utils_config
import thisdb


blueprint = Blueprint('plugins', __name__, url_prefix='/plugins', template_folder='../../templates')
@blueprint.route('/index', endpoint='index')
@panel_login_required
def index():
    name = thisdb.getOption('template', default='default')
    return render_template('%s/soft.html' % name)

# 初始化检查,首页提示选择安装
@blueprint.route('/init', endpoint='init', methods=['POST'])
@panel_login_required
def init():
    return MwPlugin.instance().init()

# 初始化安装
@blueprint.route('/init_install', endpoint='init_install', methods=['POST'])
@panel_login_required
def init_install(): 
    plugin_list = request.form.get('list', '')
    return MwPlugin.instance().initInstall(plugin_list)

# 首页软件展示
@blueprint.route('/index_list', endpoint='index_list', methods=['GET','POST'])
@panel_login_required
def index_list():
    pg = MwPlugin.instance()
    return pg.getIndexList()

# 插件列表
@blueprint.route('/list', endpoint='list', methods=['GET'])
@panel_login_required
def list():
    plugins_type = request.args.get('type', '0')
    page = request.args.get('p', '1')
    search = request.args.get('search', '').lower()

    if not mw.isNumber(plugins_type.lstrip('-')):
        plugins_type = '0'

    if not mw.isNumber(page) or int(page) < 1:
        page = 1

    size = request.args.get('row', '10')
    if not mw.isNumber(size):
        size = 10
    size = min(max(int(size), 1), 60)

    pg = MwPlugin.instance()
    return pg.getList(plugins_type, search, int(page), size)

# 插件设置是否在首页展示
@blueprint.route('/set_index', endpoint='set_index', methods=['POST'])
@panel_login_required
def set_index():
    name = request.form.get('name', '')
    status = request.form.get('status', '0')
    version = request.form.get('version', '')
    if not security.is_safe_name(name) or not security.is_safe_version(version):
        return mw.returnData(False, '参数错误!')

    pg = MwPlugin.instance()
    if status == '1':
        return pg.addIndex(name, version)
    return pg.removeIndex(name, version)

# 首页软件排序(前端拖动后调用, 旧版缺少此接口)
@blueprint.route('/index_sort', endpoint='index_sort', methods=['POST'])
@panel_login_required
def index_sort():
    ssort = request.form.get('ssort', '')
    return MwPlugin.instance().setIndexSort(ssort)

# 插件安装
@blueprint.route('/install', endpoint='install', methods=['POST'])
@panel_login_required
def install():
    name = request.form.get('name', '')
    version = request.form.get('version', '')

    upgrade = None
    # request.form 是 MultiDict，判断字段是否存在要用 in，hasattr 检查的是对象属性永远为 False
    if 'upgrade' in request.form:
        upgrade = True

    pg = MwPlugin.instance()
    return pg.install(name, version, upgrade=upgrade)

# 插件更新(不卸载, 原地升级或重新执行安装脚本)
@blueprint.route('/update', endpoint='update', methods=['POST'])
@panel_login_required
def update():
    name = request.form.get('name', '')
    version = request.form.get('version', '')
    pg = MwPlugin.instance()
    return pg.update(name, version)

# 插件卸载
@blueprint.route('/uninstall', endpoint='uninstall', methods=['POST'])
@panel_login_required
def uninstall():
    name = request.form.get('name', '')
    version = request.form.get('version', '')
    pg = MwPlugin.instance()
    return pg.uninstall(name, version)

# 文件读取
@blueprint.route('/menu', endpoint='menu', methods=['GET'])
@panel_login_required
def menu():
    data = utils_config.getGlobalVar()
    pg = MwPlugin.instance()
    tag = request.args.get('tag', '')

    hook_menu = thisdb.getOptionByJson('hook_menu',type='hook',default=[])
    content = ''
    for menu_data in hook_menu:
        if tag == menu_data['name'] and 'path' in menu_data:
            t = pg.menuGetAbsPath(tag, menu_data['path'])
            if t:
                content = mw.readFile(t)
    #------------------------------------------------------------
    data['hook_tag'] = tag
    data['plugin_content'] = content
    return render_template('plugin_menu.html', data=data)

# 文件读取
@blueprint.route('/file', endpoint='file', methods=['GET'])
@panel_login_required
def file():
    name = request.args.get('name', '')
    if name.strip() == '':
        return ''

    f = request.args.get('f', '')
    if f.strip() == '':
        return ''

    if not security.is_safe_name(name):
        return ''
    # 只允许读取插件目录内的文件
    file = security.safe_join(mw.getPluginDir() + '/' + name, f)
    if file is None or not os.path.isfile(file):
        return ''

    suffix = mw.getPathSuffix(file)
    if suffix == '.css':
        content = mw.readFile(file)
        from flask import Response
        from flask import make_response
        v = Response(content, headers={'Content-Type': 'text/css; charset="utf-8"'})
        return make_response(v)
    content = open(file, 'rb').read()
    return content


# 插件上传
@blueprint.route('/update_zip', endpoint='update_zip', methods=['POST'])
@panel_login_required
def update_zip():
    request_zip = request.files['plugin_zip']
    return MwPlugin.instance().updateZip(request_zip)


@blueprint.route('/input_zip', endpoint='input_zip', methods=['POST'])
@panel_login_required
def input_zip():
    plugin_name = request.form.get('plugin_name', '')
    tmp_path = request.form.get('tmp_path', '')
    return MwPlugin.instance().inputZipApi(plugin_name,tmp_path)


# 插件设置页
@blueprint.route('/setting', endpoint='setting', methods=['GET'])
@panel_login_required
def setting():
    name = request.args.get('name', '')
    if not security.is_safe_name(name):
        return ''
    html = mw.getPluginDir() + '/' + name + '/index.html'
    return mw.readFile(html)


@blueprint.post('/mailserver')
@panel_login_required
def mailserver():
    # Pass passwords and private keys on stdin, outside argv and plugin debug logs.
    if request.content_length is None or request.content_length > 100000:
        return mw.returnData(False, '邮件请求过大')
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return mw.returnData(False, '请求格式错误')
    script = os.path.join(mw.getPluginDir(), 'mailserver', 'index.py')
    try:
        result = subprocess.run(
            [sys.executable, script, 'panel'], input=json.dumps(payload),
            cwd=mw.getPanelDir() + '/web',
            text=True, capture_output=True,
            timeout=510 if payload.get("action") in ("tls_issue", "tls_renew") else 120,
            check=True,
        )
        response = json.loads(result.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        return mw.returnData(False, '邮件服务操作失败，请检查服务状态')
    return response, 200, {'Cache-Control': 'no-store'}


# 插件统一回调入口API
@blueprint.route('/run', endpoint='run', methods=['GET','POST'])
@panel_login_required
def run():
    name = request.form.get('name', '')
    func = request.form.get('func', '')
    version = request.form.get('version', '')
    args = request.form.get('args', '')
    script = request.form.get('script', 'index')

    pg = MwPlugin.instance()
    data = pg.run(name, func, version, args, script)
    if data[1] == '':
        r = mw.returnData(True, "OK", data[0].strip())
    else:
        r = mw.returnData(False, data[1].strip())
    return r


# 插件统一回调入口API
@blueprint.route('/callback', endpoint='callback', methods=['GET','POST'])
@panel_login_required
def callback():
    name = request.form.get('name', '')
    func = request.form.get('func', '')
    args = request.form.get('args', '')
    script = request.form.get('script', 'index')

    pg = MwPlugin.instance()
    data = pg.callback(name, func, args=args, script=script)
    if data[0]:
        return mw.returnData(True, "OK", data[1])
    return mw.returnData(False, data[1])


