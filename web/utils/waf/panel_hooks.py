# coding:utf-8
"""Panel implementations of service.Panel (imports the panel; not used by unit tests)."""
import subprocess

import core.mw as mw

from . import service


def notify_data():
    """Panel notification settings; {} when they are missing or unreadable (fresh installs)."""
    try:
        data = mw.getNotifyData(True)
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


class PanelHooks(service.Panel):
    def sites(self):
        rows = mw.M('sites').field('name,path').order('name').select() or []
        return {r['name']: r['path'] for r in rows if isinstance(r, dict) and r.get('name')}

    def site_aliases(self):
        """{subdirectory binding domain: site name}, joined on binding.pid = sites.id."""
        sites = mw.M('sites').field('id,name').select() or []
        names = {int(r['id']): r['name'] for r in sites if isinstance(r, dict) and r.get('name')}
        out = {}
        for r in mw.M('binding').field('pid,domain').select() or []:
            if not isinstance(r, dict):
                continue
            try:
                parent = names.get(int(r.get('pid')))
            except (TypeError, ValueError):
                continue
            dom = str(r.get('domain') or '').strip()
            if parent and dom:
                out[dom] = parent
        return out

    def nginx_bin(self):
        return mw.getServerDir() + '/openresty/nginx/sbin/nginx'

    def make_lua(self):
        mw.opLuaMakeAll()

    def reload_web(self):
        from utils.site_acme import reload_openresty
        reload_openresty(mw.getServerDir())

    def nginx_test(self):
        nginx = mw.getServerDir() + '/openresty/nginx/sbin/nginx'
        conf = mw.getServerDir() + '/openresty/nginx/conf/nginx.conf'
        try:
            p = subprocess.run([nginx, '-t', '-c', conf], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               text=True, timeout=15)
            return {'ok': p.returncode == 0, 'msg': p.stdout.strip()[-800:]}
        except (OSError, subprocess.TimeoutExpired) as e:
            return {'ok': False, 'msg': str(e)}

    def write_log(self, msg):
        mw.writeLog('网站防火墙', msg)

    def notify(self, kind, title, body):
        data = notify_data()
        if kind == 'email':
            item = data.get('email') or {}
            if not item.get('enable'):
                return False, '面板邮件通知未开启(面板设置 → 通知)'
            t = dict(item['data'])
            t['subject'] = title
            t['content'] = body
            r = mw.emailNotifyMessage(t)
            return r is True, 'ok' if r is True else str(r)
        if kind == 'telegram':
            item = data.get('tgbot') or {}
            if not item.get('enable'):
                return False, '面板 Telegram 通知未开启(面板设置 → 通知)'
            t = item['data']
            r = mw.tgbotNotifyMessage(t['app_token'], t['chat_id'], title + '\n' + body)
            return bool(r), 'ok' if r else '发送失败'
        return False, '未知渠道'

    def protected_ports(self):
        """Panel port and every port sshd listens on (sshd -T, Include-aware fallback)."""
        ports = set()
        try:
            ports.add(int(mw.getPanelPort()))
        except Exception:
            pass
        try:
            from utils.ssh_manage import SshManage
            ports.update(SshManage.instance().ports())
        except Exception:
            try:
                ports.add(int(mw.getSSHPort()))
            except Exception:
                pass
        return ports


_installed = False


def install():
    global _installed
    if not _installed:
        service.set_panel(PanelHooks())
        _installed = True


def bindings_changed():
    """Called after a subdirectory binding is added or removed: bound domains follow the parent site's policy."""
    try:
        install()
        service.refresh_aliases()
    except Exception:
        pass
