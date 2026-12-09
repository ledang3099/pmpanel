# coding:utf-8
"""Glue between the firewall modules and the panel (routes / background task).

Panel specific functions are passed in through ``Panel`` so this module stays
importable in tests.
"""
import json
import threading
import time

from . import alerts as A
from . import backup as B
from . import deploy as D
from . import events as E
from . import geo as G
from . import learn as L
from . import policy as P
from . import ports as PO
from . import rules as R
from . import scanner as S
from . import store


class Panel(object):
    """Hooks into the panel; the defaults do nothing (tests)."""
    def sites(self):                 # {name: root_path}
        return {}

    def make_lua(self):
        pass

    def reload_web(self):
        pass

    def nginx_test(self):
        return {'ok': True, 'msg': ''}

    def write_log(self, msg):
        pass

    def notify(self, kind, title, body):
        return False, '未配置'

    def protected_ports(self):
        return set()

    def site_aliases(self):
        return {}

    def nginx_bin(self):
        """OpenResty binary used to try a new engine before deploying (None: skip, e.g. in tests)."""
        return None


_panel = Panel()
_scan_thread = None


def set_panel(panel):
    global _panel
    _panel = panel


def panel():
    return _panel


# ------------------------------------------------------------------ policy

def geo_ready(data):
    return any(r.get('on') for r in data.get('region', [])) and store.path('geo.json').is_file()


def _aliases():
    try:
        return _panel.site_aliases() or {}
    except Exception:
        return {}


def refresh_aliases():
    """Re-publish when subdirectory bindings changed since the last compile."""
    active = store.read_json('run/active.json') or {}
    if not isinstance(active, dict) or not active.get('sites'):
        return False
    want = {d: s for d, s in _aliases().items() if s in active['sites'] and d not in active['sites']}
    if want == (active.get('alias') or {}):
        return False
    publish()
    return True


def publish(cfg=None, sites=None, data=None):
    cfg = cfg or P.load_config()
    sites = sites if sites is not None else P.load_sites()
    data = data or R.load()
    compiled = P.compile_policy(cfg, sites, data, geo_ready(data), aliases=_aliases())
    D.publish(compiled)
    return compiled


def save_rules(data, note, snapshot=True):
    with store.lock():
        R.save(data)
        if snapshot:
            B.snapshot(data, note)
    regions = sorted({r['pattern'] for r in data.get('region', []) if r.get('on')})
    if regions != (store.read_json('geo_countries.json') or []):
        try:
            G.build(regions)
            store.write_json('geo_countries.json', regions)
        except (G.GeoError, OSError):
            pass
    publish(data=data)
    _panel.write_log(note)


def save_config(cfg, note):
    P.save_config(cfg)
    publish(cfg=cfg)
    _panel.write_log(note)


def _nginx():
    try:
        return _panel.nginx_bin()
    except Exception:
        return None


def _install():
    nginx = _nginx()
    site = next((n for n, e in sorted(P.load_sites().items()) if e.get('on')), '_')
    D.install(_panel.make_lua, _panel.reload_web, nginx=nginx, site=site)


def set_enabled(on):
    cfg = P.load_config()
    if on and not D.installed():
        _install()
    cfg['on'] = bool(on)
    P.save_config(cfg)
    publish(cfg=cfg)
    _panel.write_log('网站防火墙已%s' % ('开启' if on else '关闭'))
    return cfg


def reinstall():
    _install()
    publish()
    _panel.write_log('重新部署网站防火墙引擎')


def remove():
    D.uninstall(_panel.make_lua, _panel.reload_web, nginx=_nginx())
    cfg = P.load_config()
    cfg['on'] = False
    P.save_config(cfg)
    _panel.write_log('卸载网站防火墙引擎')


def site_list():
    cfg, sites = P.load_config(), P.load_sites()
    out = []
    for name, root in sorted(_panel.sites().items()):
        entry = sites.get(name) or {'on': False, 'mode': 'inherit', 'cc': None, 'exempt': []}
        out.append({'name': name, 'path': root, 'on': bool(entry.get('on')), 'mode': entry.get('mode', 'inherit'),
                    'effective': P.effective_mode(cfg, entry), 'cc': entry.get('cc'), 'exempt': entry.get('exempt') or []})
    return out


def unban(ip=None):
    cfg = P.load_config()
    now = int(time.time())
    if ip:
        R.ip_networks(ip)
        cfg['unban'] = dict(cfg.get('unban') or {})
        cfg['unban'][ip] = now
    else:
        cfg['ban_epoch'] = int(cfg.get('ban_epoch') or 0) + 1
        cfg['ban_epoch_time'] = now
    P.save_config(cfg)
    publish(cfg=cfg)
    _panel.write_log('网站防火墙解除 CC 封禁: %s' % (ip or '全部'))


# ------------------------------------------------------------------ overview

def overview():
    cfg, sites, data = P.load_config(), P.load_sites(), R.load()
    conn = store.db()
    try:
        E.ingest(conn)
        today = time.strftime('%Y-%m-%d')
        engine = E.engine_stats().get(today, {})
        st = E.stats(1, conn)
        bans = E.active_bans(cfg, conn)
        pend = len(L.pending(conn))
        malware = conn.execute("SELECT COUNT(*) FROM scan WHERE status='found'").fetchone()[0]
    finally:
        conn.close()
    return {
        'on': cfg['on'], 'mode': cfg['mode'], 'installed': D.installed(),
        'sites_on': sum(1 for v in sites.values() if v.get('on')), 'sites_total': len(_panel.sites()),
        'requests': engine.get('req', 0), 'blocked': engine.get('block', 0), 'logged': engine.get('log', 0),
        'stats': st, 'bans': len(bans),
        'black': len(data['ip_black']), 'white': len(data['ip_white']),
        'rules': sum(1 for t in R.REGEX_TYPES for r in data[t] if r.get('on')),
        'pending': pend, 'malware': malware, 'conflicts': D.conflicts(),
        'geo': G.info().get('ready', False),
    }


def summary_for_push(conn):
    cfg, sites, data = P.load_config(), P.load_sites(), R.load()
    st = E.stats(1, conn)
    st7 = E.stats(7, conn)
    return {
        'on': cfg['on'], 'mode': P.MODE_LABELS.get(cfg['mode'], cfg['mode']),
        'sites': sum(1 for v in sites.values() if v.get('on')),
        'block': st['block'], 'ips': st['ips'], 'types': st['types'], 'top_ips': st['top_ips'],
        'black': len(data['ip_black']), 'white': len(data['ip_white']),
        'rules': sum(1 for t in R.REGEX_TYPES for r in data[t] if r.get('on')),
        'fp_rate': (100.0 * st7['fp'] / st7['total']) if st7['total'] else 0.0,
        'pending': len(L.pending(conn)),
        'malware': conn.execute("SELECT COUNT(*) FROM scan WHERE status='found'").fetchone()[0],
    }


# ------------------------------------------------------------------ scanner

def scan_roots():
    return {k: v for k, v in _panel.sites().items() if v}


def start_scan(quick=False, auto_quarantine=None, threshold=None):
    global _scan_thread
    if _scan_thread and _scan_thread.is_alive():
        raise RuntimeError('扫描正在进行')

    def work():
        try:
            summary = S.scan(scan_roots(), quick=quick, auto_quarantine=auto_quarantine, threshold=threshold)
            after_scan(summary)
        except BlockingIOError:
            pass
        except Exception as e:
            store.write_json('tmp/scan_progress.json', {'running': False, 'done': True, 'status': 'error',
                                                         'error': str(e)[:200]})

    _scan_thread = threading.Thread(target=work, name='pm-waf-scan')
    _scan_thread.daemon = True
    _scan_thread.start()


def after_scan(summary):
    cfg = S.load_config()
    conn = store.db()
    try:
        crit = conn.execute("SELECT path, score FROM scan WHERE status='found' AND level='critical' "
                            "AND time>=? ORDER BY score DESC LIMIT 10", (int(time.time()) - 3600,)).fetchall()
    finally:
        conn.close()
    if crit:
        body = '\n'.join('- %s (%d 分)' % (r['path'], r['score']) for r in crit)
        A.dispatch(A.load_config(), '木马查杀发现 %d 个高危文件' % len(crit), body, 'critical', 'malware',
                   panel=_panel.notify)
    if cfg.get('auto_rule'):
        patterns = S.path_rules(scan_roots())
        data = R.load()
        added = 0
        for p in patterns:
            if not any(r['pattern'] == p for r in data['scan']):
                try:
                    R.add(data, 'scan', {'pattern': p, 'name': '木马文件访问', 'mode': 'block', 'level': 'critical',
                                         'source': 'scan', 'note': '木马查杀自动生成'})
                    added += 1
                except R.RuleError:
                    pass
        if added:
            save_rules(data, '木马查杀自动生成 %d 条拦截规则' % added)
    _panel.write_log('木马查杀完成: 扫描 %d 个文件, 发现 %d 个可疑文件' % (summary.get('files', 0), summary.get('found', 0)))


# ------------------------------------------------------------------ background task

def task(now=None):
    """Runs every 10 minutes from panel_task.py."""
    now = int(now or time.time())
    cfg = P.load_config()
    conn = store.db()
    report = {}
    try:
        report['ingested'] = E.ingest(conn)
        E.cleanup(cfg['log_keep_days'], conn, now)
        data = R.load()
        if R.purge_expired(data, now):
            save_rules(data, '网站防火墙清理过期 IP 规则', snapshot=False)
        acfg = A.load_config()
        _alerts(acfg, conn, now)
        lcfg = L.load_config()
        data = R.load()
        changed, lrep = L.run(data, lcfg, conn, now)
        report['learn'] = lrep
        if changed:
            save_rules(data, '网站防火墙自学习调整规则')
        if lrep.get('rollback'):
            A.dispatch(acfg, '防火墙规则已自动回滚', '误报率 %.1f%%, 已回滚到稳定版本 #%d' % (
                lrep['rollback']['fp_rate'] * 100, lrep['rollback']['version']), 'high', 'rollback',
                panel=_panel.notify, conn=conn, now=now)
        report['alias_refreshed'] = refresh_aliases()
        _scheduled_scan(now)
    finally:
        conn.close()
    return report


def _alerts(acfg, conn, now):
    if not acfg.get('channels'):
        return
    # whole minutes, so consecutive runs never count the same minute twice
    cut = now - now % 60
    last = int(store.kv_get(conn, 'alert_scan', cut - 600) or cut - 600)
    with conn:
        store.kv_set(conn, 'alert_scan', cut)
    sampled = conn.execute("SELECT COUNT(*) FROM events WHERE time>=? AND time<? AND action IN ('block','ban')",
                           (last, cut)).fetchone()[0]
    counted = E.blocked_between(last, cut, now=now)
    n = sampled if counted is None else max(counted, sampled)
    mins = max(1, (cut - last) // 60)
    if n >= int(acfg.get('attack_peak', 100)):
        top = conn.execute("SELECT ip, COUNT(*) AS c FROM events WHERE time>=? AND time<? AND action IN ('block','ban') "
                           "GROUP BY ip ORDER BY c DESC LIMIT 5", (last, cut)).fetchall()
        body = '最近 %d 分钟拦截 %d 次攻击\n' % (mins, n) + '\n'.join('- %s: %d 次' % (r['ip'], r['c']) for r in top)
        if top and counted is not None:
            body += '\n(IP 排行来自攻击日志, 日志有抽样, 次数可能偏低)'
        A.dispatch(acfg, '网站遭受攻击高峰', body, 'high', 'attack', panel=_panel.notify, conn=conn, now=now)
    for r in conn.execute("SELECT ip, COUNT(*) AS c, COUNT(DISTINCT rule_type) AS k FROM events WHERE time>=? AND time<? "
                          "AND action IN ('block','ban') GROUP BY ip HAVING c>=50", (last, cut)).fetchall():
        A.dispatch(acfg, '高频攻击 IP %s' % r['ip'], '%d 次攻击, %d 种类型' % (r['c'], r['k']), 'warn', 'attack',
                   panel=_panel.notify, conn=conn, now=now)
    if n:
        A.dispatch(acfg, '网站防火墙摘要', '最近 %d 分钟拦截 %d 次' % (mins, n), 'info', 'digest',
                   panel=_panel.notify, conn=conn, now=now)
    push = acfg.get('push') or {}
    fmt = push.get('format', 'markdown')
    if push.get('status_on'):
        lp = int(store.kv_get(conn, 'push_status', 0) or 0)
        if now - lp >= int(push.get('status_hours', 6)) * 3600:
            A.dispatch(acfg, '网站防火墙运行状态', A.status_body(summary_for_push(conn), fmt), 'info', 'status',
                       force=False, panel=_panel.notify, conn=conn, now=now)
            with conn:
                store.kv_set(conn, 'push_status', now)
    if push.get('deter_on'):
        ld = int(store.kv_get(conn, 'push_deter', 0) or 0)
        new = conn.execute("SELECT COUNT(*) FROM events WHERE time>? AND action IN ('block','ban')", (ld,)).fetchone()[0]
        if new >= int(push.get('deter_min', 5)) and now - ld >= int(push.get('deter_gap', 60)) * 60:
            A.dispatch(acfg, '攻击拦截通报', A.deter_body(summary_for_push(conn), fmt), 'warn', 'deter',
                       panel=_panel.notify, conn=conn, now=now)
            with conn:
                store.kv_set(conn, 'push_deter', now)


def push_now(kind):
    acfg = A.load_config()
    conn = store.db()
    try:
        fmt = (acfg.get('push') or {}).get('format', 'markdown')
        s = summary_for_push(conn)
        if kind == 'deter':
            return A.dispatch(acfg, '攻击拦截通报', A.deter_body(s, fmt), 'warn', 'deter', force=True,
                              panel=_panel.notify, conn=conn)
        return A.dispatch(acfg, '网站防火墙运行状态', A.status_body(s, fmt), 'info', 'status', force=True,
                          panel=_panel.notify, conn=conn)
    finally:
        conn.close()


def _scheduled_scan(now):
    cfg = S.load_config()
    state = store.read_json('tmp/scan_cron.json', {}) or {}
    day = time.strftime('%Y-%m-%d', time.localtime(now))
    hour = time.strftime('%Y-%m-%d %H', time.localtime(now))
    lt = time.localtime(now)
    try:
        if cfg.get('daily_full') and state.get('full') != day and lt.tm_hour == 3:
            state['full'] = day
            store.write_json('tmp/scan_cron.json', state)
            start_scan(quick=False)
        elif cfg.get('hourly_quick') and state.get('quick') != hour:
            state['quick'] = hour
            store.write_json('tmp/scan_cron.json', state)
            start_scan(quick=True)
    except RuntimeError:
        pass
