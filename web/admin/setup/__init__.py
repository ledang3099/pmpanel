# coding:utf-8

# ---------------------------------------------------------------------------------
# PM-Linux面板
# ---------------------------------------------------------------------------------
# Licensed under the Apache License 2.0. See LICENSE and NOTICE.
# ---------------------------------------------------------------------------------

import os

from .user import init_admin_user
from .option import init_option
from .init_db_system import init_db_system
from .init_cmd import init_cmd
from .init_cron import init_cron,init_acme_cron, init_auto_update

from utils.firewall import Firewall as MwFirewall

import thisdb
import config
import core.mw as mw
import utils.root_crontab as root_crontab


def init_root_crontab():
    if mw.isAppleSystem():
        return
    try:
        adopted = root_crontab.adopt_stray(mw.getServerDir() + '/cron')
        if adopted:
            mw.writeFileLog('crontab: adopted %d panel task line(s) from a file cron does not read' % len(adopted))
        root_crontab.refresh()
    except Exception as e:
        mw.writeFileLog('init_root_crontab: ' + str(e))

def init():    
    init_cmd()

    # 检查数据库是否存在。如果没有就创建它。
    if not os.path.isfile(config.SQLITE_PATH):
        # 初始化用户信息
        thisdb.initPanelData()
        init_admin_user()
        init_option()
        init_db_system()

        # --------
        init_acme_cron()
        init_auto_update()
        # init_cron()

    thisdb.reinstallPanelData()

    # 旧版本直接改写 crontab 文件, cron 可能一直没有加载(或写进了本机 cron 不读的文件):
    # 启动时把面板任务并入生效的 crontab, 再原样重装一次让 cron 读取
    init_root_crontab()

    # 自动识别防火墙配置
    firewall_port = thisdb.getOption('setpu_auto_identify_firewall_port', default='no')
    if firewall_port == 'no':
        MwFirewall.instance().aIF()
        thisdb.setOption('setpu_auto_identify_firewall_port', 'yes')

