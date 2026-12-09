# coding:utf-8

# ---------------------------------------------------------------------------------
# PM-Linux面板 防火墙栏目(网站防火墙 / WAF)
# ---------------------------------------------------------------------------------
# Licensed under the Apache License 2.0. See LICENSE and NOTICE.
# ---------------------------------------------------------------------------------

import gzip
import io
import json
import time
import urllib.request

from flask import Blueprint, render_template, request, Response

from admin.user_login_check import panel_login_required

import core.mw as mw
import thisdb

from utils.waf import alerts as A
from utils.waf import backup as B
from utils.waf import deploy as D
from utils.waf import events as E
from utils.waf import geo as G
from utils.waf import learn as L
from utils.waf import policy as P
from utils.waf import ports as PO
from utils.waf import rules as R
from utils.waf import scanner as S
from utils.waf import service as SV
from utils.waf import store
from utils.waf import panel_hooks

blueprint = Blueprint('waf', __name__, url_prefix='/waf', template_folder='../../templates')

API = {}


def api(name):
    def wrap(fn):
        API[name] = fn
        return fn
    return wrap


def ok(msg='操作成功', data=None):
    return mw.returnData(True, msg, data)


def fail(msg):
    return mw.returnData(False, msg)


def arg(name, default=''):
    v = request.form.get(name, default)
    return v if v is not None else default


def jarg(name, default=None):
    raw = request.form.get(name)
    if raw in (None, ''):
        return default
    try:
        return json.loads(raw)
    except ValueError:
        raise R.RuleError('参数 %s 不是有效的 JSON' % name)


def iarg(name, default=0):
    try:
        return int(str(request.form.get(name, default)).strip() or default)
    except ValueError:
        raise R.RuleError('参数 %s 必须是整数' % name)


@blueprint.route('/index', endpoint='index')
@panel_login_required
def index():
    name = thisdb.getOption('template', default='default')
    return render_template('%s/waf.html' % name)


@blueprint.route('/api/<name>', endpoint='api', methods=['POST'])
@panel_login_required
def call(name):
    fn = API.get(name)
    if not fn:
        return fail('接口不存在')
    panel_hooks.install()
    try:
        return fn()
    except (R.RuleError, P.PolicyError, G.GeoError, A.AlertError, D.DeployError, ValueError) as e:
        return fail(str(e))
    except BlockingIOError:
        return fail('另一个任务正在进行, 请稍后重试')
    except RuntimeError as e:
        return fail(str(e))


def download(filename, text, mime='application/octet-stream'):
    resp = Response(text, mimetype=mime)
    resp.headers['Content-Disposition'] = 'attachment; filename="%s"' % filename
    resp.headers['Cache-Control'] = 'no-store'
    return resp


# ----------------------------------------------------------------- overview & global

@api('overview')
def _overview():
    return ok('ok', SV.overview())


@api('set_status')
def _set_status():
    on = arg('on') in ('1', 'true')
    SV.set_enabled(on)
    return ok('网站防火墙已%s' % ('开启' if on else '关闭'))


@api('set_mode')
def _set_mode():
    cfg = P.update_config(P.load_config(), {'mode': arg('mode')})
    SV.save_config(cfg, '网站防火墙模式改为 %s' % P.MODE_LABELS[cfg['mode']])
    return ok('已切换为%s模式' % P.MODE_LABELS[cfg['mode']])


@api('get_settings')
def _get_settings():
    cfg = P.load_config()
    cfg.pop('unban', None)
    return ok('ok', {'config': cfg, 'modes': P.MODE_LABELS, 'static_ext': P.STATIC_EXT})


@api('save_settings')
def _save_settings():
    raw = jarg('config', {}) or {}
    for key in ('unban', 'ban_epoch', 'ban_epoch_time', 'on'):
        raw.pop(key, None)
    old = P.load_config()
    cfg = P.update_config(old, raw)
    SV.save_config(cfg, '修改网站防火墙设置')
    if cfg['ports_enforce'] != old['ports_enforce']:
        r = PO.sync(R.load(), cfg['ports_enforce'], SV.panel().protected_ports())
        if r['errors']:
            return fail('设置已保存, 但端口规则下发失败: ' + '; '.join(r['errors'][:3]))
    return ok('设置已保存')


@api('diagnose')
def _diagnose():
    info = D.diagnose(SV.panel().nginx_test)
    info['geo'] = G.info()
    info['ports'] = PO.sync(R.load(), P.load_config()['ports_enforce'], SV.panel().protected_ports(), dry_run=True)
    return ok('ok', info)


@api('reinstall')
def _reinstall():
    SV.reinstall()
    return ok('引擎已重新部署并通过 OpenResty 配置检查')


@api('uninstall')
def _uninstall():
    SV.remove()
    return ok('引擎已从 OpenResty 中移除')


# ----------------------------------------------------------------- sites

@api('get_sites')
def _get_sites():
    return ok('ok', SV.site_list())


@api('set_sites')
def _set_sites():
    names = jarg('sites', []) or []
    if not isinstance(names, list) or not names:
        return fail('请选择站点')
    raw = {}
    if arg('on') != '':
        raw['on'] = arg('on') in ('1', 'true')
    if arg('mode'):
        raw['mode'] = arg('mode')
    if request.form.get('cc') is not None:
        raw['cc'] = jarg('cc', None)
    if request.form.get('exempt') is not None:
        raw['exempt'] = [x for x in arg('exempt').splitlines() if x.strip()]
    if raw.get('on') and not D.installed():
        SV.set_enabled(True)
    sites = P.set_sites(P.load_sites(), names, raw, SV.panel().sites())
    P.save_sites(sites)
    SV.publish(sites=sites)
    SV.panel().write_log('修改站点防火墙设置: %s' % ', '.join(names[:10]))
    return ok('站点设置已保存')


@api('site_preview')
def _site_preview():
    site = arg('site')
    if site not in SV.panel().sites():
        return fail('站点不存在')
    return ok('ok', P.preview(P.load_config(), P.load_sites(), R.load(), site))


# ----------------------------------------------------------------- rules

@api('rule_types')
def _rule_types():
    return ok('ok', {k: {'label': v[0], 'kind': v[1], 'modes': list(v[2]), 'target': v[3]} for k, v in R.TYPES.items()})


@api('get_rules')
def _get_rules():
    on = arg('on')
    hits = E.rule_hits(30)
    return ok('ok', R.page(R.load(), arg('type'), iarg('p', 1), iarg('limit', 20), arg('keyword'),
                           None if on == '' else on == '1', hits))


def _fields():
    raw = {}
    for key in ('pattern', 'name', 'note', 'level', 'mode', 'ttl_hours', 'rate', 'burst'):
        if key in request.form:
            raw[key] = request.form.get(key)
    if 'on' in request.form:
        raw['on'] = request.form.get('on')
    return raw


@api('add_rule')
def _add_rule():
    data = R.load()
    rule = R.add(data, arg('type'), _fields())
    SV.save_rules(data, '添加防火墙规则[%s]: %s' % (R.TYPES[arg('type')][0], rule['pattern'][:80]))
    return ok('规则已添加', rule)


@api('update_rule')
def _update_rule():
    data = R.load()
    rule = R.update(data, arg('type'), arg('id'), _fields())
    SV.save_rules(data, '修改防火墙规则[%s]: %s' % (R.TYPES[arg('type')][0], rule['pattern'][:80]))
    return ok('规则已保存', rule)


@api('del_rules')
def _del_rules():
    data = R.load()
    n = R.delete(data, arg('type'), jarg('ids', []), arg('keyword'), arg('all') == '1')
    SV.save_rules(data, '删除防火墙规则[%s] %d 条' % (R.TYPES[arg('type')][0], n))
    return ok('已删除 %d 条规则' % n)


@api('batch_ips')
def _batch_ips():
    data = R.load()
    added, skipped = R.batch_add_ips(data, arg('type', 'ip_black'), arg('text'), arg('ttl_hours') or 0,
                                     arg('whole24') == '1', arg('note')[:200])
    if added:
        SV.save_rules(data, '批量添加 IP 名单 %d 条' % len(added))
    return ok('已添加 %d 个, 跳过已存在 %d 个' % (len(added), skipped))


@api('block_ip')
def _block_ip():
    data = R.load()
    ip = arg('ip').strip()
    existing = [r for r in data['ip_black'] if r['pattern'] == ip]
    if existing:
        return fail('该 IP 已在黑名单中')
    R.add(data, 'ip_black', {'pattern': ip, 'ttl_hours': arg('ttl_hours') or 0, 'mode': 'block',
                             'level': 'high', 'note': '从攻击日志封禁'})
    SV.save_rules(data, '封禁 IP %s' % ip)
    return ok('已封禁 %s' % ip)


@api('purge_expired')
def _purge_expired():
    data = R.load()
    n = R.purge_expired(data)
    if n:
        SV.save_rules(data, '清理过期 IP 规则 %d 条' % n, snapshot=False)
    return ok('已清理 %d 条过期规则' % n)


@api('test_rule')
def _test_rule():
    req = {k: arg(k) for k in ('ip', 'uri', 'ua', 'referer', 'filename', 'body')}
    return ok('ok', R.test(R.load(), req))


@blueprint.route('/export_ips', endpoint='export_ips', methods=['POST'])
@panel_login_required
def export_ips():
    rtype = arg('type', 'ip_black')
    if rtype not in ('ip_black', 'ip_white'):
        return fail('类型不正确')
    rows = [r for r in R.load()[rtype] if R.matches(r, arg('keyword'))]
    fmt = arg('fmt', 'txt')
    if fmt == 'json':
        return download('%s.json' % rtype, json.dumps(rows, ensure_ascii=False, indent=1), 'application/json')
    if fmt == 'csv':
        out = io.StringIO()
        import csv
        w = csv.writer(out)
        w.writerow(['pattern', 'name', 'mode', 'on', 'expire_at', 'note'])
        for r in rows:
            w.writerow([r['pattern'], r.get('name'), r.get('mode'), r.get('on'), r.get('expire_at'),
                        ("'" + r.get('note', '')) if r.get('note', '')[:1] in ('=', '+', '-', '@') else r.get('note', '')])
        return download('%s.csv' % rtype, out.getvalue(), 'text/csv')
    return download('%s.txt' % rtype, '\n'.join(r['pattern'] for r in rows) + '\n', 'text/plain')


# ----------------------------------------------------------------- CC bans

@api('get_bans')
def _get_bans():
    return ok('ok', E.active_bans(P.load_config()))


@api('unban')
def _unban():
    SV.unban(arg('ip').strip() or None)
    return ok('已解除封禁')


# ----------------------------------------------------------------- region

@api('geo_info')
def _geo_info():
    return ok('ok', G.info())


@blueprint.route('/geo_upload', endpoint='geo_upload', methods=['POST'])
@panel_login_required
def geo_upload():
    panel_hooks.install()
    f = request.files.get('file')
    if not f:
        return fail('请选择 mmdb 文件')
    data = f.read(G.MAX_DB + 1)
    if len(data) > G.MAX_DB:
        return fail('文件过大')
    try:
        if data[:2] == b'\x1f\x8b':
            data = gzip.GzipFile(fileobj=io.BytesIO(data)).read(G.MAX_DB + 1)
        info = G.install(data)
        store.write_json('geo_countries.json', [])
        SV.save_rules(R.load(), '上传 IP 地区数据库', snapshot=False)
    except (G.GeoError, OSError, EOFError) as e:
        return fail('数据库无效: %s' % e)
    return ok('数据库已更新', info)


@api('geo_download')
def _geo_download():
    """DB-IP IP to Country Lite (CC BY 4.0), monthly file."""
    t = time.localtime()
    months = [(t.tm_year, t.tm_mon), (t.tm_year - (t.tm_mon == 1), 12 if t.tm_mon == 1 else t.tm_mon - 1)]
    last = ''
    for y, m in months:
        url = 'https://download.db-ip.com/free/dbip-country-lite-%04d-%02d.mmdb.gz' % (y, m)
        try:
            req = urllib.request.Request(url, headers={'User-Agent': 'pmpanel'})
            with urllib.request.urlopen(req, timeout=120) as resp:
                raw = resp.read(200 * 1024 * 1024)
            data = gzip.GzipFile(fileobj=io.BytesIO(raw)).read(G.MAX_DB + 1)
            info = G.install(data)
        except Exception as e:
            last = str(e)[:200]
            continue
        store.write_json('geo_countries.json', [])
        SV.save_rules(R.load(), '下载 IP 地区数据库(DB-IP %04d-%02d)' % (y, m), snapshot=False)
        return ok('已下载 DB-IP Country Lite %04d-%02d' % (y, m), info)
    return fail('下载失败: %s(可手动上传 mmdb 文件)' % last)


# ----------------------------------------------------------------- ports

@api('ports_plan')
def _ports_plan():
    return ok('ok', PO.sync(R.load(), True, SV.panel().protected_ports(), dry_run=True))


@api('ports_sync')
def _ports_sync():
    cfg = P.load_config()
    r = PO.sync(R.load(), cfg['ports_enforce'], SV.panel().protected_ports())
    SV.panel().write_log('同步端口规则到系统防火墙: 新增 %d, 移除 %d, 失败 %d' % (
        len(r['added']), len(r['removed']), len(r['failed'])))
    if r['errors']:
        return fail('; '.join(r['errors'][:5]))
    where = ('(firewalld 区域: %s)' % ', '.join(r['zones'])) if r.get('zones') else ''
    msg = '端口规则已同步%s: 新增 %d, 移除 %d' % (where, len(r['added']), len(r['removed']))
    if r.get('notes'):
        msg += '。' + '; '.join(r['notes'][:3])
    return ok(msg, r)


# ----------------------------------------------------------------- logs & stats

LOG_FILTERS = ('site', 'ip', 'rule_type', 'level', 'action', 'country', 'start', 'end', 'keyword', 'fp', 'rule_id')


def _filters():
    return {k: arg(k) for k in LOG_FILTERS}


@api('get_logs')
def _get_logs():
    conn = store.db()
    try:
        E.ingest(conn)
        return ok('ok', E.query(_filters(), iarg('p', 1), iarg('limit', 20), conn))
    finally:
        conn.close()


@api('get_stats')
def _get_stats():
    conn = store.db()
    try:
        E.ingest(conn)
        return ok('ok', E.stats(iarg('days', 1), conn))
    finally:
        conn.close()


@api('mark_fp')
def _mark_fp():
    n = E.mark_fp(jarg('ids', []), arg('value', '1') == '1')
    return ok('已更新 %d 条记录' % n)


@api('clear_logs')
def _clear_logs():
    n = E.clear(iarg('before_days', 0))
    SV.panel().write_log('清理网站防火墙攻击日志 %d 条' % n)
    return ok('已清理 %d 条日志' % n)


@blueprint.route('/export_logs', endpoint='export_logs', methods=['POST'])
@panel_login_required
def export_logs():
    fmt = 'json' if arg('fmt') == 'json' else 'csv'
    text = E.export(_filters(), fmt)
    return download('waf_logs_%s.%s' % (time.strftime('%Y%m%d%H%M'), fmt), text)


@blueprint.route('/export_stats', endpoint='export_stats', methods=['POST'])
@panel_login_required
def export_stats():
    st = E.stats(iarg('days', 1))
    if arg('fmt') == 'json':
        return download('waf_stats.json', json.dumps(st, ensure_ascii=False, indent=1))
    out = io.StringIO()
    import csv
    w = csv.writer(out)
    w.writerow(['time', 'events', 'blocked'])
    for t, n, b in st['series']:
        w.writerow([time.strftime('%Y-%m-%d %H:%M', time.localtime(t)), n, b])
    return download('waf_stats.csv', out.getvalue(), 'text/csv')


# ----------------------------------------------------------------- scanner

@api('scan_start')
def _scan_start():
    auto = arg('auto') == '1'
    SV.start_scan(quick=arg('quick') == '1', auto_quarantine=True if auto else None,
                  threshold=iarg('threshold', 0) or None)
    SV.panel().write_log('开始木马查杀(%s%s)' % ('快速' if arg('quick') == '1' else '全量', ', 自动隔离' if auto else ''))
    return ok('扫描已开始')


@api('scan_progress')
def _scan_progress():
    return ok('ok', S.progress())


@api('scan_stop')
def _scan_stop():
    S.request_stop()
    return ok('正在停止')


@api('scan_results')
def _scan_results():
    return ok('ok', S.results(iarg('p', 1), iarg('limit', 20), arg('status', 'found'), arg('level')))


@api('scan_stats')
def _scan_stats():
    return ok('ok', S.stats())


@api('scan_action')
def _scan_action():
    action, rid = arg('action'), iarg('id')
    roots = SV.scan_roots()
    if action == 'quarantine':
        S.quarantine(rid, roots)
    elif action == 'restore':
        S.restore(rid)
    elif action == 'delete':
        S.delete(rid, roots)
    elif action in ('fp', 'unfp'):
        cfg = S.mark_fp(rid, S.load_config(), action == 'fp')
        S.save_config(cfg)
    else:
        return fail('操作不正确')
    SV.panel().write_log('木马查杀: %s 记录 #%d' % (action, rid))
    return ok('操作成功')


@api('scan_quarantine_all')
def _scan_quarantine_all():
    th = iarg('threshold', 60)
    conn = store.db()
    n = 0
    try:
        for row in conn.execute("SELECT id FROM scan WHERE status='found' AND score>=?", (th,)).fetchall():
            try:
                S.quarantine(row['id'], SV.scan_roots(), conn)
                n += 1
            except (OSError, ValueError):
                pass
    finally:
        conn.close()
    SV.panel().write_log('木马查杀: 一键隔离 %d 个文件(≥%d 分)' % (n, th))
    return ok('已隔离 %d 个文件' % n)


@api('scan_config')
def _scan_config():
    cfg = S.load_config()
    cfg['hash_blacklist_count'] = len(cfg.pop('hash_blacklist', []))
    cfg['signatures'] = [{'id': i, 'name': n, 'score': s} for i, n, _, s in S.SIGNATURES if s]
    return ok('ok', cfg)


@api('scan_save_config')
def _scan_save_config():
    raw = jarg('config', {}) or {}
    raw.pop('whitelist', None)
    if raw.get('hash_blacklist') == '':
        raw.pop('hash_blacklist')
    cfg = S.update_config(S.load_config(), raw)
    S.save_config(cfg)
    SV.panel().write_log('修改木马查杀设置')
    return ok('设置已保存')


@api('scan_whitelist')
def _scan_whitelist():
    cfg = S.load_config()
    wl = cfg.setdefault('whitelist', {'md5': [], 'paths': []})
    op, value = arg('op'), arg('value').strip()
    key = 'md5' if len(value) == 32 and all(c in '0123456789abcdef' for c in value.lower()) else 'paths'
    if key == 'paths' and (not value.startswith('/') or '\x00' in value or len(value) > 500):
        return fail('请填写绝对路径或 32 位 MD5')
    items = set(wl.get(key) or [])
    if op == 'add':
        items.add(value.lower() if key == 'md5' else value)
    elif op == 'del':
        items.discard(value)
    elif op != 'list':
        return fail('操作不正确')
    wl[key] = sorted(items)
    if op != 'list':
        S.save_config(cfg)
    return ok('ok', wl)


@api('scan_clear')
def _scan_clear():
    return ok('已清除 %d 条记录' % S.clear())


@blueprint.route('/scan_report', endpoint='scan_report', methods=['POST'])
@panel_login_required
def scan_report():
    fmt = 'json' if arg('fmt') == 'json' else 'csv'
    return download('scan_report.%s' % fmt, S.report(fmt))


# ----------------------------------------------------------------- alerts / push

@api('alert_config')
def _alert_config():
    cfg = A.mask(A.load_config())
    notify = panel_hooks.notify_data()
    cfg['panel_notify'] = {k: bool((notify.get(k) or {}).get('enable')) for k in ('email', 'tgbot')}
    return ok('ok', cfg)


@api('alert_save')
def _alert_save():
    cfg = A.update_config(A.load_config(), jarg('config', {}) or {})
    A.save_config(cfg)
    SV.panel().write_log('修改网站防火墙告警设置')
    return ok('告警设置已保存')


@api('alert_test')
def _alert_test():
    idx = iarg('index', 0)
    res = A.dispatch(A.load_config(), 'PM 面板防火墙告警测试', '这是一条测试消息, 收到说明渠道配置正确。',
                     'info', 'attack', force=True, panel=SV.panel().notify, only=idx)
    if not res:
        return fail('渠道不存在')
    name, good, msg = res[0]
    return ok('发送成功') if good else fail('发送失败: %s' % msg)


@api('alert_history')
def _alert_history():
    return ok('ok', A.history(iarg('p', 1), 20))


@api('push_now')
def _push_now():
    res = SV.push_now('deter' if arg('kind') == 'deter' else 'status')
    if not res:
        return fail('没有可用的推送渠道')
    bad = [r for r in res if not r[1]]
    return ok('已推送到 %d 个渠道' % (len(res) - len(bad))) if not bad else fail('部分渠道失败: %s' % bad[0][2])


@api('push_preview')
def _push_preview():
    conn = store.db()
    try:
        s = SV.summary_for_push(conn)
    finally:
        conn.close()
    fmt = 'text' if arg('fmt') == 'text' else 'markdown'
    return ok('ok', {'status': A.status_body(s, fmt), 'deter': A.deter_body(s, fmt)})


# ----------------------------------------------------------------- self-learning

@api('learn_config')
def _learn_config():
    return ok('ok', L.load_config())


@api('learn_save')
def _learn_save():
    cfg = L.update_config(L.load_config(), jarg('config', {}) or {})
    L.save_config(cfg)
    SV.panel().write_log('修改网站防火墙自学习设置: %s' % ('开启' if cfg['auto_learn'] else '关闭'))
    return ok('设置已保存')


@api('learn_run')
def _learn_run():
    conn = store.db()
    try:
        E.ingest(conn)
        data = R.load()
        changed, rep = L.run(data, L.load_config(), conn, force=True)
    finally:
        conn.close()
    if changed:
        SV.save_rules(data, '网站防火墙手动运行自学习')
    return ok('分析完成: 新增候选 %d 条, 自动添加 %d 条, 降级 %d 条' % (
        rep['pending'], len(rep['added']), len(rep['downgraded'])), rep)


@api('learn_pending')
def _learn_pending():
    conn = store.db()
    try:
        return ok('ok', L.pending(conn))
    finally:
        conn.close()


@api('learn_approve')
def _learn_approve():
    data = R.load()
    conn = store.db()
    try:
        approve = arg('approve') == '1'
        item = L.approve(data, conn, arg('pattern'), approve)
    finally:
        conn.close()
    if approve:
        SV.save_rules(data, '采纳自学习规则: %s' % item['pattern'][:80])
    return ok('已采纳' if approve else '已忽略')


@api('learn_eval')
def _learn_eval():
    conn = store.db()
    try:
        return ok('ok', L.evaluate(R.load(), conn, int(time.time()))[:300])
    finally:
        conn.close()


@api('learn_history')
def _learn_history():
    return ok('ok', L.history(iarg('p', 1), 20))


# ----------------------------------------------------------------- versions / backups

@api('versions')
def _versions():
    return ok('ok', {'versions': B.versions(), 'files': B.list_files()})


@api('version_restore')
def _version_restore():
    data = B.version_data(iarg('id'))
    SV.save_rules(data, '恢复防火墙规则版本 #%d' % iarg('id'))
    return ok('已恢复')


@api('version_delete')
def _version_delete():
    B.delete_version(iarg('id'))
    return ok('已删除')


@api('backup_create')
def _backup_create():
    data = R.load()
    B.snapshot(data, arg('note')[:200] or '手动备份')
    name = B.write_file(data)
    SV.panel().write_log('备份防火墙规则 %s' % name)
    return ok('已备份 %s' % name)


@api('backup_delete')
def _backup_delete():
    B.delete_file(arg('name'))
    return ok('已删除')


@api('backup_restore')
def _backup_restore():
    parsed, _ = B.parse_import(B.read_file(arg('name')))
    data, added, errors = B.apply_import(R.load(), parsed, 'overwrite')
    SV.save_rules(data, '从备份 %s 恢复防火墙规则' % arg('name'))
    return ok('已恢复 %d 条规则' % added)


@blueprint.route('/backup_download', endpoint='backup_download', methods=['POST'])
@panel_login_required
def backup_download():
    try:
        return download(arg('name'), B.read_file(arg('name')), 'application/json')
    except R.RuleError as e:
        return fail(str(e))


@blueprint.route('/export_rules', endpoint='export_rules', methods=['POST'])
@panel_login_required
def export_rules():
    return download('pm_waf_rules_%s.json' % time.strftime('%Y%m%d%H%M'), B.export(R.load()), 'application/json')


@api('import_rules')
def _import_rules():
    text = arg('data')
    f = request.files.get('file')
    if f:
        text = f.read(20 * 1024 * 1024 + 1).decode('utf-8', 'replace')
    parsed, notes = B.parse_import(text)
    mode = 'overwrite' if arg('mode') == 'overwrite' else 'merge'
    data, added, errors = B.apply_import(R.load(), parsed, mode)
    SV.save_rules(data, '导入防火墙规则 %d 条(%s)' % (added, '覆盖' if mode == 'overwrite' else '合并'))
    msg = '已导入 %d 条规则' % added
    if errors:
        msg += ', %d 条无效已跳过' % len(errors)
    return ok(msg, {'notes': notes, 'errors': errors})
