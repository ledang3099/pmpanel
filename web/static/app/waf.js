// PM-Linux面板 防火墙栏目(网站防火墙): 概览 / 站点 / IP 名单 / 规则库 / CC / 地区 / 端口 / 日志 / 木马查杀 / 告警 / 智能优化 / 备份 / 诊断
/* global $, layer, pmEsc, pmPost, pmResult, pmPager, pmSwitch, pmTabs */

var WAF = { types: null, tab: '', ipType: 'ip_black', ruleType: 'url', logPage: 1, scanTimer: null, sites: [] };
var WAF_LEVELS = { low: '低', medium: '中', high: '高', critical: '严重' };
var WAF_LEVEL_TAG = { low: 'gray', medium: 'blue', high: 'orange', critical: 'red' };
var WAF_MODES = { block: '拦截', log: '记录', allow: '放行' };
var WAF_ACTIONS = { block: '拦截', log: '记录', ban: '封禁' };
var WAF_RULE_TABS = ['url', 'args', 'ua', 'referer', 'sqli', 'xss', 'upload', 'trojan', 'scan', 'bot', 'freq'];
var WAF_TYPE_NAMES = { ip_black: 'IP 黑名单', ip_white: 'IP 白名单', region: '地区', cc: 'CC 攻击', rate: '限速', freq: 'URI 限速',
    url: 'URL', args: '参数', ua: 'User-Agent', referer: 'Referer', sqli: 'SQL 注入', xss: 'XSS', upload: '上传',
    trojan: '木马', scan: '扫描', bot: '爬虫', port: '端口' };

$(function () {
    pmTabs('#wafPanel', function (name) {
        WAF.tab = name;
        if (WAF.scanTimer) { clearTimeout(WAF.scanTimer); WAF.scanTimer = null; }
        var fn = window['wafTab_' + name];
        $('#wafBody').html('<div class="pm-empty">加载中...</div>');
        if (WAF.types) fn(); else wafCall('rule_types', {}, function (d) { WAF.types = d; fn(); }, { silent: true });
    });
});

// ------------------------------------------------------------------ helpers

function wafCall(name, data, done, opts) {
    pmPost('/waf/api/' + name, data || {}, function (r) {
        if (r && r.status) { if (done) done(r.data, r); }
        else pmResult(r || { status: false, msg: '请求失败' });
    }, opts);
}

function wafAct(name, data, done, confirmText) {
    var go = function () { wafCall(name, data, function (d, r) { pmResult(r); if (done) done(d); }); };
    if (confirmText) layer.confirm(pmEsc(confirmText), { icon: 3, title: '确认' }, function (i) { layer.close(i); go(); });
    else go();
}

// POST 表单下载(导出)
function wafDownload(url, data) {
    var form = $('<form method="post" style="display:none"></form>').attr('action', url);
    $.each(data || {}, function (k, v) { $('<input type="hidden">').attr('name', k).val(v).appendTo(form); });
    form.appendTo('body').submit();
    setTimeout(function () { form.remove(); }, 1000);
}

function wafTime(ts) {
    if (!ts) return '-';
    var d = new Date(ts * 1000), p = function (n) { return (n < 10 ? '0' : '') + n; };
    return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate()) + ' ' + p(d.getHours()) + ':' + p(d.getMinutes()) + ':' + p(d.getSeconds());
}

function wafOpts(map, cur) {
    var h = '';
    $.each(map, function (k, v) { h += '<option value="' + pmEsc(k) + '"' + (k == cur ? ' selected' : '') + '>' + pmEsc(v) + '</option>'; });
    return h;
}

function wafLevel(l) { return '<span class="pm-tag ' + (WAF_LEVEL_TAG[l] || 'gray') + '">' + pmEsc(WAF_LEVELS[l] || l || '-') + '</span>'; }
function wafModeTag(m) { return '<span class="pm-tag ' + (m == 'block' ? 'red' : m == 'allow' ? 'green' : 'gray') + '">' + pmEsc(WAF_MODES[m] || m) + '</span>'; }
function wafTypeName(t) { return WAF_TYPE_NAMES[t] || (WAF.types && WAF.types[t] ? WAF.types[t].label : t); }
function wafChecked(box) { return $(box).find('input.waf-ck:checked').map(function () { return $(this).val(); }).get(); }
function wafRefresh() { window['wafTab_' + WAF.tab](); }

function wafTable(head, rowsHtml, cols, empty) {
    return '<div class="table-responsive"><table class="table table-hover pm-table"><thead><tr>' + head + '</tr></thead><tbody>' +
        (rowsHtml || '<tr><td colspan="' + cols + '" class="pm-empty">' + pmEsc(empty || '暂无数据') + '</td></tr>') + '</tbody></table></div>';
}

function wafBindCheckAll(box) {
    $(box).find('input.waf-ck-all').on('change', function () { $(box).find('input.waf-ck').prop('checked', this.checked); });
}

// ------------------------------------------------------------------ 概览

function wafTab_overview(days) {
    days = days || WAF.days || 1;
    WAF.days = days;
    wafCall('overview', {}, function (o) {
        var modes = { observe: '仅观察', loose: '宽松', standard: '标准', strict: '严格' };
        var h = '';
        if (!o.installed) h += '<div class="pm-alert info">开启防火墙时会把检测引擎接入 OpenResty(先做配置检查, 失败自动回滚)。之后修改规则无需重载 OpenResty。</div>';
        if (o.conflicts.length) h += '<div class="pm-alert warn">同时启用了 ' + pmEsc(o.conflicts.join('、')) + '。多个防火墙可以共存, 但同一请求会被重复检测, 误报排查时请注意来源。</div>';
        h += '<div class="pm-toolbar"><span>防护模式</span><span class="pm-subtabs" id="wafModes">' +
            $.map(modes, function (v, k) { return '<span data-mode="' + k + '" class="' + (o.mode == k ? 'on' : '') + '">' + v + '</span>'; }).join('') +
            '</span><span class="pm-muted">站点可在「站点防护」中单独设置模式</span></div>';
        h += '<div class="pm-stats">' +
            '<div class="pm-stat ' + (o.on ? 'ok' : 'warn') + '"><div class="pm-stat-label">网站防火墙</div><div class="pm-stat-value" style="font-size:18px">' +
            (o.on ? '运行中' : '已关闭') + ' ' + pmSwitch('wafOn', o.on) + '</div><div class="pm-stat-sub">防护站点 ' + o.sites_on + ' / ' + o.sites_total +
            ' · <a class="btlink" data-goto="sites">设置</a></div></div>' +
            '<div class="pm-stat"><div class="pm-stat-label">今日请求 / 拦截</div><div class="pm-stat-value">' + o.requests + '<small>/ ' + o.blocked + '</small></div>' +
            '<div class="pm-stat-sub">仅统计已开启防护的站点</div></div>' +
            '<div class="pm-stat ' + (o.bans ? 'bad' : '') + '"><div class="pm-stat-label">CC 封禁中</div><div class="pm-stat-value">' + o.bans + '</div>' +
            '<div class="pm-stat-sub"><a class="btlink" data-goto="ip">查看 / 解封</a></div></div>' +
            '<div class="pm-stat"><div class="pm-stat-label">规则</div><div class="pm-stat-value">' + o.rules + '</div><div class="pm-stat-sub">黑名单 ' + o.black +
            ' · 白名单 ' + o.white + '</div></div>' +
            '<div class="pm-stat ' + (o.pending ? 'warn' : '') + '"><div class="pm-stat-label">待确认规则</div><div class="pm-stat-value">' + o.pending +
            '</div><div class="pm-stat-sub"><a class="btlink" data-goto="learn">智能优化</a></div></div>' +
            '<div class="pm-stat ' + (o.malware ? 'bad' : 'ok') + '"><div class="pm-stat-label">可疑文件</div><div class="pm-stat-value">' + o.malware +
            '</div><div class="pm-stat-sub"><a class="btlink" data-goto="scan">木马查杀</a></div></div>' +
            '</div>';
        var st = o.stats;
        h += '<div class="pm-box"><div class="pm-section-title">攻击趋势 <span class="pm-subtabs" id="wafDays">' +
            [[1, '24 小时'], [7, '7 天'], [30, '30 天']].map(function (x) { return '<span data-days="' + x[0] + '" class="' + (days == x[0] ? 'on' : '') + '">' + x[1] + '</span>'; }).join('') +
            '</span></div><div id="wafChart"></div><div class="pm-muted" id="wafChartSum"></div>' +
            '<div class="waf-inline" style="margin-top:8px"><button class="btn btn-default btn-xs" data-exp="csv">导出 CSV</button><button class="btn btn-default btn-xs" data-exp="json">导出 JSON</button></div></div>' +
            '<div class="pm-grid-2"><div class="pm-box"><div class="pm-section-title">攻击类型</div><div id="wafTopTypes"></div></div>' +
            '<div class="pm-box"><div class="pm-section-title">攻击来源 IP</div><div id="wafTopIps"></div></div>' +
            '<div class="pm-box"><div class="pm-section-title">被攻击 URL</div><div id="wafTopUris"></div></div>' +
            '<div class="pm-box"><div class="pm-section-title">被攻击站点</div><div id="wafTopSites"></div></div></div>';
        $('#wafBody').html(h);
        wafRenderStats(st);
        if (days != 1) wafCall('get_stats', { days: days }, wafRenderStats, { silent: true });
        $('#wafOn').on('change', function () {
            var on = this.checked, el = this;
            layer.confirm(on ? '开启后将在 OpenResty 中启用检测引擎(先检查配置, 失败自动回滚), 并对已开启防护的站点生效。' : '关闭后所有站点停止防护, 确定吗?',
                { icon: 3, title: '网站防火墙' }, function (i) { layer.close(i); wafAct('set_status', { on: on ? 1 : 0 }, function () { wafTab_overview(); }); },
                function () { el.checked = !on; });
        });
        $('#wafModes span').on('click', function () { wafAct('set_mode', { mode: $(this).attr('data-mode') }, function () { wafTab_overview(); }); });
        $('#wafDays span').on('click', function () { wafTab_overview(parseInt($(this).attr('data-days'))); });
        $('[data-exp]').on('click', function () { wafDownload('/waf/export_stats', { days: days, fmt: $(this).attr('data-exp') }); });
        $('[data-goto]').on('click', function () { $('#wafPanel .pm-tab[data-tab="' + $(this).attr('data-goto') + '"]').trigger('click'); });
    });
}

function wafRenderStats(st) {
    var max = 1;
    st.series.forEach(function (s) { if (s[1] > max) max = s[1]; });
    var bars = st.series.map(function (s) {
        return '<div style="height:' + Math.max(1, Math.round(s[1] / max * 100)) + '%" title="' + pmEsc(wafTime(s[0]) + ' 事件 ' + s[1] + ' 拦截 ' + s[2]) +
            '"><i style="height:' + (s[1] ? Math.round(s[2] / s[1] * 100) : 0) + '%"></i></div>';
    }).join('');
    $('#wafChart').html('<div class="waf-chart">' + bars + '</div><div class="waf-chart-axis"><span>' +
        pmEsc(st.series.length ? wafTime(st.series[0][0]).substr(5, 11) : '') + '</span><span>' +
        pmEsc(st.series.length ? wafTime(st.series[st.series.length - 1][0]).substr(5, 11) : '') + '</span></div>');
    $('#wafChartSum').text('事件 ' + st.total + ' 次 · 拦截 ' + st.block + ' 次 · 来源 IP ' + st.ips + ' 个 · 误报标记 ' + st.fp + ' 条(灰色为记录, 红色为拦截)');
    var top = function (id, rows, fmt) {
        $(id).html(rows.length ? '<table class="table pm-table waf-top"><tbody>' + rows.map(function (r) {
            return '<tr><td>' + fmt(r) + '</td><td>' + r.n + '</td></tr>';
        }).join('') + '</tbody></table>' : '<div class="pm-empty">暂无数据</div>');
    };
    top('#wafTopTypes', st.types, function (r) { return pmEsc(wafTypeName(r.name)); });
    top('#wafTopIps', st.top_ips, function (r) { return '<span class="pm-code">' + pmEsc(r.name) + '</span> ' + (r.country ? '<span class="pm-tag gray">' + pmEsc(r.country) + '</span>' : ''); });
    top('#wafTopUris', st.top_uris, function (r) { return '<span class="pm-code waf-ellipsis" title="' + pmEsc(r.name) + '">' + pmEsc(r.name) + '</span>'; });
    top('#wafTopSites', st.top_sites, function (r) { return pmEsc(r.name); });
}

// ------------------------------------------------------------------ 站点防护

function wafTab_sites() {
    wafCall('get_sites', {}, function (list) {
        WAF.sites = list;
        var modes = { inherit: '继承全局', observe: '仅观察', loose: '宽松', standard: '标准', strict: '严格' };
        var rows = list.map(function (s) {
            return '<tr><td><input type="checkbox" class="waf-ck" value="' + pmEsc(s.name) + '"></td><td>' + pmEsc(s.name) +
                '<div class="pm-muted">' + pmEsc(s.path) + '</div></td><td>' + pmSwitch('ws_' + s.name, s.on).replace('<input', '<input data-site="' + pmEsc(s.name) + '"') +
                '</td><td><select class="bt-input-text waf-mode" data-site="' + pmEsc(s.name) + '">' + wafOpts(modes, s.mode) + '</select></td><td>' +
                (s.cc ? pmEsc(s.cc.window + ' 秒 ' + s.cc.limit + ' 次 / 封 ' + s.cc.ban + ' 秒') : '<span class="pm-muted">全局</span>') +
                (s.exempt.length ? '<div class="pm-muted">豁免 ' + s.exempt.length + ' 条路径</div>' : '') +
                '</td><td class="ops text-right"><a class="btlink" data-set="' + pmEsc(s.name) + '">设置</a><a class="btlink" data-pre="' + pmEsc(s.name) + '">预览</a></td></tr>';
        }).join('');
        $('#wafBody').html('<div class="pm-toolbar"><button class="btn btn-success btn-sm" data-batch="1">批量开启</button>' +
            '<button class="btn btn-default btn-sm" data-batch="0">批量关闭</button><div class="pm-right"><input class="bt-input-text" id="wafSiteQ" placeholder="搜索站点"></div></div>' +
            '<div class="pm-alert info">站点默认不开启防护。建议先用「仅观察」模式运行一段时间, 在攻击日志中确认没有误报后再改为拦截模式。</div>' +
            wafTable('<th style="width:30px"><input type="checkbox" class="waf-ck-all"></th><th>站点</th><th>防护</th><th>模式</th><th>CC 设置</th><th class="text-right">操作</th>', rows, 6, '还没有站点'));
        var box = $('#wafBody');
        wafBindCheckAll(box);
        box.find('input[data-site]').on('change', function () {
            wafAct('set_sites', { sites: JSON.stringify([$(this).attr('data-site')]), on: this.checked ? 1 : 0 });
        });
        box.find('select.waf-mode').on('change', function () {
            wafAct('set_sites', { sites: JSON.stringify([$(this).attr('data-site')]), mode: $(this).val() });
        });
        box.find('[data-batch]').on('click', function () {
            var sel = wafChecked(box);
            if (!sel.length) { layer.msg('请先勾选站点'); return; }
            wafAct('set_sites', { sites: JSON.stringify(sel), on: $(this).attr('data-batch') }, wafTab_sites);
        });
        box.find('[data-pre]').on('click', function () {
            wafCall('site_preview', { site: $(this).attr('data-pre') }, function (text) {
                layer.open({ type: 1, title: '防护预览', area: ['520px', 'auto'], content: '<pre class="pd15" style="margin:0;white-space:pre-wrap">' + pmEsc(text) + '</pre>' });
            });
        });
        box.find('[data-set]').on('click', function () { wafSiteDialog($(this).attr('data-set')); });
        $('#wafSiteQ').on('input', function () {
            var q = $(this).val().toLowerCase();
            box.find('tbody tr').each(function () { $(this).toggle($(this).text().toLowerCase().indexOf(q) >= 0); });
        });
    });
}

function wafSiteDialog(name) {
    var s = WAF.sites.filter(function (x) { return x.name == name; })[0];
    if (!s) return;
    var cc = s.cc || {};
    var html = '<div class="pd15 pm-form waf-form">' +
        '<div class="line"><span class="tname">自定义 CC</span><label><input type="checkbox" id="wsCcOn"' + (s.cc ? ' checked' : '') + '> 使用站点单独的 CC 设置</label></div>' +
        '<div class="line"><span class="tname">统计周期</span><input class="bt-input-text" id="wsWin" value="' + pmEsc(cc.window || 60) + '"> 秒</div>' +
        '<div class="line"><span class="tname">请求上限</span><input class="bt-input-text" id="wsLim" value="' + pmEsc(cc.limit || 120) + '"> 次</div>' +
        '<div class="line"><span class="tname">封禁时间</span><input class="bt-input-text" id="wsBan" value="' + pmEsc(cc.ban === undefined ? 600 : cc.ban) + '"> 秒(0 为只限流不封禁)</div>' +
        '<div class="line"><span class="tname">豁免路径</span><textarea class="bt-input-text" id="wsEx" placeholder="每行一个正则, 如 ^/api/callback$">' + pmEsc(s.exempt.join('\n')) + '</textarea>' +
        '<span class="pm-help">匹配的路径跳过 CC 与内容检测(IP 黑名单和地区仍生效)</span></div></div>';
    layer.open({
        type: 1, title: '站点设置: ' + pmEsc(name), area: ['600px', 'auto'], content: html, btn: ['保存', '取消'],
        yes: function (idx) {
            var data = { sites: JSON.stringify([name]), exempt: $('#wsEx').val() };
            data.cc = $('#wsCcOn').prop('checked') ? JSON.stringify({ window: $('#wsWin').val(), limit: $('#wsLim').val(), ban: $('#wsBan').val() }) : '';
            wafCall('set_sites', data, function (d, r) { pmResult(r); layer.close(idx); wafTab_sites(); });
        }
    });
}

// ------------------------------------------------------------------ IP 名单 + CC 封禁

function wafTab_ip(page) {
    page = page || 1;
    var t = WAF.ipType, kw = WAF.ipKw || '';
    wafCall('get_rules', { type: t, p: page, limit: 20, keyword: kw }, function (d) {
        var rows = d.list.map(function (r) {
            var exp = r.expire_at ? (r.expire_at * 1000 < Date.now() ? '<span class="pm-tag gray">已过期</span>' : wafTime(r.expire_at)) : '永久';
            return '<tr><td><input type="checkbox" class="waf-ck" value="' + pmEsc(r.id) + '"></td><td class="pm-code">' + pmEsc(r.pattern) + '</td><td>' + pmEsc(r.name) +
                (r.note ? '<div class="pm-muted">' + pmEsc(r.note) + '</div>' : '') + '</td><td>' + wafModeTag(r.mode) + '</td><td>' + exp + '</td><td>' + (r.hits || 0) + '</td><td>' +
                pmSwitch('ipon_' + r.id, r.on).replace('<input', '<input data-on="' + pmEsc(r.id) + '"') + '</td><td class="ops text-right"><a class="btlink" data-del="' + pmEsc(r.id) + '">删除</a></td></tr>';
        }).join('');
        var h = '<div class="pm-toolbar"><span class="pm-subtabs" id="wafIpType"><span data-t="ip_black" class="' + (t == 'ip_black' ? 'on' : '') + '">黑名单</span><span data-t="ip_white" class="' +
            (t == 'ip_white' ? 'on' : '') + '">白名单</span></span>' +
            '<input class="bt-input-text" id="wafIpAdd" style="width:220px" placeholder="IP、网段或范围 1.2.3.0-1.2.3.255">' +
            '<select class="bt-input-text" id="wafIpTtl" style="width:auto">' + wafOpts({ '0': '永久', '1': '1 小时', '24': '24 小时', '168': '7 天', '720': '30 天' }, '0') + '</select>' +
            '<input class="bt-input-text" id="wafIpNote" style="width:140px" placeholder="备注"><button class="btn btn-success btn-sm" id="wafIpAddBtn">添加</button>' +
            '<button class="btn btn-default btn-sm" id="wafIpBatch">批量粘贴</button>' +
            '<div class="pm-right"><input class="bt-input-text" id="wafIpQ" style="width:150px" placeholder="搜索" value="' + pmEsc(kw) + '"></div></div>' +
            wafTable('<th style="width:30px"><input type="checkbox" class="waf-ck-all"></th><th>IP / 网段</th><th>名称 / 备注</th><th>处理</th><th>有效期</th><th>30 天命中</th><th>启用</th><th class="text-right">操作</th>', rows, 8, '暂无记录') +
            '<div class="pm-toolbar" style="margin-top:8px"><button class="btn btn-default btn-xs" id="wafIpDelSel">删除所选</button>' +
            '<button class="btn btn-default btn-xs" id="wafIpDelAll">删除全部匹配项</button><button class="btn btn-default btn-xs" id="wafIpPurge">清理过期</button>' +
            '<button class="btn btn-default btn-xs" data-ipexp="txt">导出 TXT</button><button class="btn btn-default btn-xs" data-ipexp="csv">导出 CSV</button><button class="btn btn-default btn-xs" data-ipexp="json">导出 JSON</button>' +
            '<div class="pm-right" id="wafIpPager"></div></div>' +
            '<div class="pm-box" style="margin-top:16px"><div class="pm-section-title">CC 自动封禁 <span><button class="btn btn-default btn-xs" id="wafUnbanAll">全部解封</button></span></div><div id="wafBans"></div></div>';
        $('#wafBody').html(h);
        var box = $('#wafBody');
        wafBindCheckAll(box);
        pmPager('wafIpPager', d.count, d.page, d.limit, wafTab_ip);
        $('#wafIpType span').on('click', function () { WAF.ipType = $(this).attr('data-t'); wafTab_ip(1); });
        $('#wafIpQ').on('keyup', function (e) { if (e.keyCode == 13) { WAF.ipKw = $(this).val(); wafTab_ip(1); } });
        $('#wafIpAddBtn').on('click', function () {
            var v = $.trim($('#wafIpAdd').val());
            if (!v) { layer.msg('请输入 IP'); return; }
            wafAct('add_rule', { type: t, pattern: v, ttl_hours: $('#wafIpTtl').val(), note: $('#wafIpNote').val(), mode: t == 'ip_white' ? 'allow' : 'block' }, function () { wafTab_ip(1); });
        });
        $('#wafIpBatch').on('click', function () { wafIpBatchDialog(t); });
        box.find('input[data-on]').on('change', function () { wafAct('update_rule', { type: t, id: $(this).attr('data-on'), on: this.checked ? 1 : 0 }); });
        box.find('[data-del]').on('click', function () { wafAct('del_rules', { type: t, ids: JSON.stringify([$(this).attr('data-del')]) }, function () { wafTab_ip(page); }); });
        $('#wafIpDelSel').on('click', function () {
            var sel = wafChecked(box);
            if (!sel.length) { layer.msg('请先勾选'); return; }
            wafAct('del_rules', { type: t, ids: JSON.stringify(sel) }, function () { wafTab_ip(page); }, '删除所选 ' + sel.length + ' 条?');
        });
        $('#wafIpDelAll').on('click', function () {
            wafAct('del_rules', { type: t, all: 1, keyword: kw }, function () { wafTab_ip(1); }, kw ? '删除所有匹配「' + kw + '」的记录?' : '删除全部 ' + d.count + ' 条记录?');
        });
        $('#wafIpPurge').on('click', function () { wafAct('purge_expired', {}, function () { wafTab_ip(1); }); });
        box.find('[data-ipexp]').on('click', function () { wafDownload('/waf/export_ips', { type: t, fmt: $(this).attr('data-ipexp'), keyword: kw }); });
        $('#wafUnbanAll').on('click', function () { wafAct('unban', {}, wafLoadBans, '解除所有 CC 封禁?'); });
        wafLoadBans();
    });
}

function wafLoadBans() {
    wafCall('get_bans', {}, function (list) {
        var rows = list.map(function (b) {
            return '<tr><td class="pm-code">' + pmEsc(b.ip) + '</td><td>' + pmEsc(b.site) + '</td><td>' + wafTime(b.time) + '</td><td>' + wafTime(b.until) +
                '</td><td class="ops text-right"><a class="btlink" data-unban="' + pmEsc(b.ip) + '">解封</a><a class="btlink" data-perm="' + pmEsc(b.ip) + '">永久拉黑</a></td></tr>';
        }).join('');
        $('#wafBans').html(wafTable('<th>IP</th><th>站点</th><th>封禁时间</th><th>到期</th><th class="text-right">操作</th>', rows, 5, '当前没有被 CC 封禁的 IP'));
        $('#wafBans [data-unban]').on('click', function () { wafAct('unban', { ip: $(this).attr('data-unban') }, wafLoadBans); });
        $('#wafBans [data-perm]').on('click', function () { wafAct('block_ip', { ip: $(this).attr('data-perm'), ttl_hours: 0 }, function () { wafTab_ip(1); }); });
    }, { silent: true });
}

function wafIpBatchDialog(t) {
    var html = '<div class="pd15 waf-form"><textarea class="bt-input-text" id="wbText" style="height:180px;max-width:none" placeholder="粘贴任意文本: 日志、URL、IP:端口、网段、范围, 会自动提取 IP"></textarea>' +
        '<div class="waf-inline" style="margin-top:8px">有效期 <select class="bt-input-text" id="wbTtl">' + wafOpts({ '0': '永久', '1': '1 小时', '24': '24 小时', '168': '7 天' }, t == 'ip_black' ? '24' : '0') +
        '</select><label><input type="checkbox" id="wb24"> 单个 IP 扩展为整个 /24 网段</label><input class="bt-input-text" id="wbNote" placeholder="备注"></div></div>';
    layer.open({
        type: 1, title: '批量添加到' + (t == 'ip_white' ? '白名单' : '黑名单'), area: ['620px', 'auto'], content: html, btn: ['添加', '取消'],
        yes: function (idx) {
            wafCall('batch_ips', { type: t, text: $('#wbText').val(), ttl_hours: $('#wbTtl').val(), whole24: $('#wb24').prop('checked') ? 1 : 0, note: $('#wbNote').val() },
                function (d, r) { pmResult(r); layer.close(idx); wafTab_ip(1); });
        }
    });
}

// ------------------------------------------------------------------ 规则库

function wafTab_rules(page) {
    page = page || 1;
    var t = WAF.ruleType, info = WAF.types[t], kw = WAF.ruleKw || '';
    wafCall('get_rules', { type: t, p: page, limit: 20, keyword: kw }, function (d) {
        var rows = d.list.map(function (r) {
            return '<tr><td>' + pmSwitch('ron_' + r.id, r.on).replace('<input', '<input data-on="' + pmEsc(r.id) + '"') + '</td><td>' + pmEsc(r.name) +
                (r.note ? '<div class="pm-muted">' + pmEsc(r.note) + '</div>' : '') + '</td><td><span class="pm-code waf-ellipsis" title="' + pmEsc(r.pattern) + '">' + pmEsc(r.pattern) + '</span>' +
                (t == 'freq' ? '<div class="pm-muted">' + pmEsc(r.rate + ' 突发 ' + r.burst) + '</div>' : '') + '</td><td>' + wafModeTag(r.mode) + '</td><td>' + wafLevel(r.level) +
                '</td><td><span class="pm-tag gray">' + pmEsc({ 'default': '内置', user: '自定义', learn: '自学习', scan: '查杀', 'import': '导入' }[r.source] || r.source) + '</span></td><td>' +
                (r.hits || 0) + (r.fp ? ' <span class="pm-tag orange">误报 ' + r.fp + '</span>' : '') +
                '</td><td class="ops text-right"><a class="btlink" data-edit="' + pmEsc(r.id) + '">编辑</a><a class="btlink" data-del="' + pmEsc(r.id) + '">删除</a></td></tr>';
        }).join('');
        WAF.ruleList = d.list;
        var tabs = WAF_RULE_TABS.map(function (k) { return '<span data-t="' + k + '" class="' + (k == t ? 'on' : '') + '">' + pmEsc(WAF.types[k].label) + '</span>'; }).join('');
        var h = '<div class="pm-toolbar"><span class="pm-subtabs" id="wafRuleType" style="flex-wrap:wrap">' + tabs + '</span></div>' +
            '<div class="pm-muted" style="margin-bottom:8px">匹配对象: ' + pmEsc(info.target) + '。规则为正则表达式(不区分大小写)。「记录」只写日志不拦截。</div>' +
            '<div class="pm-toolbar"><input class="bt-input-text" id="wrPat" style="width:280px" placeholder="正则表达式"><input class="bt-input-text" id="wrName" style="width:140px" placeholder="名称">' +
            '<select class="bt-input-text" id="wrMode" style="width:auto">' + wafOpts({ block: '拦截', log: '记录' }, 'block') + '</select>' +
            '<select class="bt-input-text" id="wrLevel" style="width:auto">' + wafOpts(WAF_LEVELS, 'medium') + '</select>' +
            (t == 'freq' ? '<input class="bt-input-text" id="wrRate" style="width:90px" placeholder="20r/m"><input class="bt-input-text" id="wrBurst" style="width:70px" placeholder="突发">' : '') +
            '<button class="btn btn-success btn-sm" id="wrAdd">添加</button><div class="pm-right"><input class="bt-input-text" id="wrQ" style="width:150px" placeholder="搜索" value="' + pmEsc(kw) + '"></div></div>' +
            wafTable('<th style="width:50px">启用</th><th>名称</th><th>规则</th><th>处理</th><th>级别</th><th>来源</th><th>30 天命中</th><th class="text-right">操作</th>', rows, 8, '暂无规则') +
            '<div id="wrPager"></div>' +
            '<div class="pm-box" style="margin-top:16px"><div class="pm-section-title">规则测试</div><div class="waf-inline">' +
            '<input class="bt-input-text" id="wtIp" style="width:140px" placeholder="IP"><input class="bt-input-text" id="wtUri" style="width:320px" placeholder="/index.php?id=1 union select 1">' +
            '<input class="bt-input-text" id="wtUa" style="width:200px" placeholder="User-Agent"><input class="bt-input-text" id="wtRef" style="width:160px" placeholder="Referer">' +
            '<input class="bt-input-text" id="wtFile" style="width:140px" placeholder="上传文件名"><button class="btn btn-default btn-sm" id="wtGo">测试</button></div><div id="wtOut" style="margin-top:8px"></div></div>';
        $('#wafBody').html(h);
        pmPager('wrPager', d.count, d.page, d.limit, wafTab_rules);
        $('#wafRuleType span').on('click', function () { WAF.ruleType = $(this).attr('data-t'); WAF.ruleKw = ''; wafTab_rules(1); });
        $('#wrQ').on('keyup', function (e) { if (e.keyCode == 13) { WAF.ruleKw = $(this).val(); wafTab_rules(1); } });
        $('#wrAdd').on('click', function () {
            var data = { type: t, pattern: $('#wrPat').val(), name: $('#wrName').val(), mode: $('#wrMode').val(), level: $('#wrLevel').val() };
            if (t == 'freq') { data.rate = $('#wrRate').val() || '20r/m'; data.burst = $('#wrBurst').val() || 0; }
            wafAct('add_rule', data, function () { wafTab_rules(1); });
        });
        $('#wafBody input[data-on]').on('change', function () { wafAct('update_rule', { type: t, id: $(this).attr('data-on'), on: this.checked ? 1 : 0 }); });
        $('#wafBody [data-del]').on('click', function () { wafAct('del_rules', { type: t, ids: JSON.stringify([$(this).attr('data-del')]) }, function () { wafTab_rules(page); }, '删除这条规则?'); });
        $('#wafBody [data-edit]').on('click', function () { wafRuleDialog(t, $(this).attr('data-edit'), page); });
        $('#wtGo').on('click', function () {
            wafCall('test_rule', { ip: $('#wtIp').val(), uri: $('#wtUri').val(), ua: $('#wtUa').val(), referer: $('#wtRef').val(), filename: $('#wtFile').val() }, function (hits) {
                $('#wtOut').html(hits.length ? hits.map(function (x) {
                    return '<div>' + wafModeTag(x.mode) + ' ' + pmEsc(wafTypeName(x.type)) + ' · ' + pmEsc(x.name) + ' · 命中 <span class="pm-code">' + pmEsc(x.matched) + '</span></div>';
                }).join('') : '<span class="pm-tag green">未命中任何规则</span>');
            });
        });
    });
}

function wafRuleDialog(t, id, page) {
    var r = (WAF.ruleList || []).filter(function (x) { return x.id == id; })[0];
    if (!r) return;
    var html = '<div class="pd15 pm-form waf-form">' +
        '<div class="line"><span class="tname">名称</span><input class="bt-input-text" style="width:380px" id="reName" value="' + pmEsc(r.name) + '"></div>' +
        '<div class="line"><span class="tname">规则</span><input class="bt-input-text" style="width:380px" id="rePat" value="' + pmEsc(r.pattern) + '"></div>' +
        '<div class="line"><span class="tname">处理</span><select class="bt-input-text" id="reMode">' + wafOpts({ block: '拦截', log: '记录' }, r.mode) + '</select> ' +
        '<select class="bt-input-text" id="reLevel">' + wafOpts(WAF_LEVELS, r.level) + '</select></div>' +
        (t == 'freq' ? '<div class="line"><span class="tname">速率</span><input class="bt-input-text" id="reRate" value="' + pmEsc(r.rate) + '"> 突发 <input class="bt-input-text" id="reBurst" style="width:70px" value="' + pmEsc(r.burst) + '"></div>' : '') +
        '<div class="line"><span class="tname">备注</span><input class="bt-input-text" style="width:380px" id="reNote" value="' + pmEsc(r.note) + '"></div></div>';
    layer.open({
        type: 1, title: '编辑规则', area: ['560px', 'auto'], content: html, btn: ['保存', '取消'],
        yes: function (idx) {
            var data = { type: t, id: id, name: $('#reName').val(), pattern: $('#rePat').val(), mode: $('#reMode').val(), level: $('#reLevel').val(), note: $('#reNote').val() };
            if (t == 'freq') { data.rate = $('#reRate').val(); data.burst = $('#reBurst').val(); }
            wafCall('update_rule', data, function (d, res) { pmResult(res); layer.close(idx); wafTab_rules(page); });
        }
    });
}

// ------------------------------------------------------------------ CC 与限速 / 全局设置

function wafTab_cc() {
    wafCall('get_settings', {}, function (d) {
        var c = d.config;
        var h = '<div class="pm-form waf-form">' +
            '<div class="pm-section-title">CC 防护</div>' +
            '<div class="line"><span class="tname">统计周期</span><input class="bt-input-text" id="ccWin" value="' + c.cc.window + '"> 秒内单个 IP 超过 <input class="bt-input-text" id="ccLim" value="' + c.cc.limit + '"> 次请求</div>' +
            '<div class="line"><span class="tname">封禁时间</span><input class="bt-input-text" id="ccBan" value="' + c.cc.ban + '"> 秒 <span class="pm-help">0 表示只返回 429 不封禁。宽松模式不启用 CC 防护, 仅观察模式只记录。</span></div>' +
            '<div class="line"><span class="tname">静态资源</span><label><input type="checkbox" id="ccStatic"' + (c.static_exempt ? ' checked' : '') + '> 图片、JS、CSS、字体、音视频不计入 CC, 不做内容检测</label></div>' +
            '<div class="line"><span class="tname">豁免路径</span><textarea class="bt-input-text" id="ccEx" placeholder="每行一个正则, 如 ^/api/heartbeat$">' + pmEsc(c.cc_exempt.join('\n')) + '</textarea></div>' +
            '<div class="pm-section-title" style="margin-top:16px">全局限速</div>' +
            '<div class="line"><span class="tname">启用</span><label><input type="checkbox" id="rtOn"' + (c.rate.on ? ' checked' : '') + '> 每个 IP 每秒最多 </label> <input class="bt-input-text" id="rtRate" value="' + c.rate.rate +
            '"> 次, 允许突发 <input class="bt-input-text" id="rtBurst" value="' + c.rate.burst + '"> 次(超出返回 429)</div>' +
            '<div class="pm-section-title" style="margin-top:16px">其他</div>' +
            '<div class="line"><span class="tname">拦截状态码</span><select class="bt-input-text" id="stCode">' + wafOpts({ 403: '403 Forbidden', 404: '404 Not Found', 444: '444 断开连接', 400: '400', 406: '406', 418: '418', 451: '451', 503: '503' }, String(c.block_status)) + '</select></div>' +
            '<div class="line"><span class="tname">请求体检测</span><label><input type="checkbox" id="stBody"' + (c.inspect_body ? ' checked' : '') + '> 检测表单参数(≤64KB) 和上传文件名</label></div>' +
            '<div class="line"><span class="tname">日志保留</span><input class="bt-input-text" id="stKeep" value="' + c.log_keep_days + '"> 天, 每天最多记录 <input class="bt-input-text" id="stLimit" value="' + c.event_limit + '"> 条事件</div>' +
            '<div class="line"><span class="tname"></span><button class="btn btn-success btn-sm" id="ccSave">保存</button></div></div>' +
            '<div class="pm-box" style="margin-top:16px"><div class="pm-section-title">模式说明</div><table class="table pm-table"><tbody>' +
            '<tr><td>仅观察</td><td>所有规则命中只记录, 不拦截; 用于上线前排查误报</td></tr>' +
            '<tr><td>宽松</td><td>IP 名单、地区、规则库生效; 不做 CC 与限速</td></tr>' +
            '<tr><td>标准</td><td>宽松 + CC 防护 + URI 限速 + 全局限速(推荐)</td></tr>' +
            '<tr><td>严格</td><td>标准 + 拦截空 User-Agent 和不常用的请求方法</td></tr></tbody></table></div>';
        $('#wafBody').html(h);
        $('#ccSave').on('click', function () {
            var cfg = {
                cc: { window: $('#ccWin').val(), limit: $('#ccLim').val(), ban: $('#ccBan').val() }, static_exempt: $('#ccStatic').prop('checked'),
                cc_exempt: $('#ccEx').val(), rate: { on: $('#rtOn').prop('checked'), rate: $('#rtRate').val(), burst: $('#rtBurst').val() },
                block_status: $('#stCode').val(), inspect_body: $('#stBody').prop('checked'), log_keep_days: $('#stKeep').val(), event_limit: $('#stLimit').val()
            };
            wafAct('save_settings', { config: JSON.stringify(cfg) }, wafTab_cc);
        });
    });
}

// ------------------------------------------------------------------ 地区封禁

function wafTab_region() {
    wafCall('geo_info', {}, function (g) {
        wafCall('get_rules', { type: 'region', p: 1, limit: 500 }, function (d) {
            var rows = d.list.map(function (r) {
                return '<tr><td><b>' + pmEsc(r.pattern) + '</b></td><td>' + pmEsc(r.name) + '</td><td>' + wafModeTag(r.mode) + '</td><td>' + (r.hits || 0) + '</td><td>' +
                    pmSwitch('rg_' + r.id, r.on).replace('<input', '<input data-on="' + pmEsc(r.id) + '"') + '</td><td class="ops text-right"><a class="btlink" data-del="' + pmEsc(r.id) + '">删除</a></td></tr>';
            }).join('');
            var h = '<div class="pm-alert ' + (g.ready ? 'info' : 'warn') + '">' + (g.ready ?
                'IP 地区数据库: ' + pmEsc(g.type) + ', 生成于 ' + pmEsc(wafTime(g.build)) + ', ' + Math.round(g.size / 1048576 * 10) / 10 + ' MB' :
                '还没有 IP 地区数据库, 地区规则暂不生效。可以一键下载 DB-IP 免费国家库(CC BY 4.0, 每月更新), 或上传 MaxMind GeoLite2-Country 等 mmdb 文件。') + '</div>' +
                '<div class="pm-toolbar"><button class="btn btn-default btn-sm" id="geoDl">下载 DB-IP 国家库</button><label class="btn btn-default btn-sm" style="margin:0">上传 mmdb<input type="file" id="geoUp" accept=".mmdb,.gz" style="display:none"></label>' +
                '<span class="pm-muted">IP 地区数据由 <a class="btlink" href="https://db-ip.com" target="_blank" rel="noopener">DB-IP.com</a> 提供(使用该库时)</span></div>' +
                '<div class="pm-toolbar"><input class="bt-input-text" id="rgCode" style="width:120px" placeholder="国家代码, 如 US"><input class="bt-input-text" id="rgName" style="width:160px" placeholder="名称(可选)">' +
                '<select class="bt-input-text" id="rgMode" style="width:auto">' + wafOpts({ block: '拦截', log: '只记录' }, 'block') + '</select><button class="btn btn-success btn-sm" id="rgAdd">添加</button></div>' +
                wafTable('<th>代码</th><th>名称</th><th>处理</th><th>30 天命中</th><th>启用</th><th class="text-right">操作</th>', rows, 6, '还没有地区规则') +
                '<div class="pm-muted">国家代码使用 ISO 3166-1 两位字母, 如 CN 中国、HK 香港、US 美国、RU 俄罗斯。IP 白名单优先于地区规则。</div>';
            $('#wafBody').html(h);
            $('#rgAdd').on('click', function () { wafAct('add_rule', { type: 'region', pattern: $('#rgCode').val(), name: $('#rgName').val(), mode: $('#rgMode').val(), level: 'medium' }, wafTab_region); });
            $('#wafBody input[data-on]').on('change', function () { wafAct('update_rule', { type: 'region', id: $(this).attr('data-on'), on: this.checked ? 1 : 0 }); });
            $('#wafBody [data-del]').on('click', function () { wafAct('del_rules', { type: 'region', ids: JSON.stringify([$(this).attr('data-del')]) }, wafTab_region); });
            $('#geoDl').on('click', function () { wafAct('geo_download', {}, wafTab_region); });
            $('#geoUp').on('change', function () {
                var f = this.files[0];
                if (!f) return;
                var fd = new FormData();
                fd.append('file', f);
                var load = layer.msg('正在上传并校验...', { icon: 16, time: 0, shade: [0.15, '#000'] });
                $.ajax({ url: '/waf/geo_upload', type: 'POST', data: fd, processData: false, contentType: false, dataType: 'json',
                    success: function (r) { layer.close(load); pmResult(r, wafTab_region); },
                    error: function (x) { layer.close(load); layer.msg('上传失败: ' + x.status, { icon: 2 }); } });
            });
        }, { silent: true });
    });
}

// ------------------------------------------------------------------ 端口规则

function wafTab_ports() {
    wafCall('get_settings', {}, function (s) {
        wafCall('get_rules', { type: 'port', p: 1, limit: 500 }, function (d) {
            var rows = d.list.map(function (r) {
                return '<tr><td class="pm-code">' + pmEsc(r.pattern) + '</td><td>' + pmEsc(r.name) + '</td><td>' + wafModeTag(r.mode) + '</td><td>' +
                    pmSwitch('pt_' + r.id, r.on).replace('<input', '<input data-on="' + pmEsc(r.id) + '"') + '</td><td class="ops text-right"><a class="btlink" data-del="' + pmEsc(r.id) + '">删除</a></td></tr>';
            }).join('');
            var h = '<div class="pm-stats"><div class="pm-stat ' + (s.config.ports_enforce ? 'ok' : 'warn') + '"><div class="pm-stat-label">下发到系统防火墙</div><div class="pm-stat-value" style="font-size:18px">' +
                (s.config.ports_enforce ? '已启用' : '未启用') + ' ' + pmSwitch('ptEnf', s.config.ports_enforce) + '</div><div class="pm-stat-sub">ufw / firewalld / iptables</div></div></div>' +
                '<div class="pm-alert info">端口规则拦截外部访问服务器端口(如数据库端口)。面板端口、SSH 端口、22、80、443 受保护, 不会被拦截。端口放行请在「安全 → 系统防火墙」中设置。</div>' +
                '<div class="pm-toolbar"><input class="bt-input-text" id="ptPat" style="width:160px" placeholder="3306/TCP 或 8000-8100/ALL"><input class="bt-input-text" id="ptName" style="width:160px" placeholder="名称">' +
                '<button class="btn btn-success btn-sm" id="ptAdd">添加</button><div class="pm-right"><button class="btn btn-default btn-sm" id="ptPlan">预演</button><button class="btn btn-default btn-sm" id="ptSync">立即同步</button></div></div>' +
                wafTable('<th>端口</th><th>名称</th><th>处理</th><th>启用</th><th class="text-right">操作</th>', rows, 5, '暂无端口规则') + '<div id="ptOut"></div>';
            $('#wafBody').html(h);
            $('#ptEnf').on('change', function () {
                var on = this.checked, el = this;
                layer.confirm(on ? '启用后, 已开启且处理方式为「拦截」的端口规则会写入系统防火墙。确定吗?' : '停用后会移除本页下发的端口规则, 确定吗?', { icon: 3, title: '端口规则' },
                    function (i) { layer.close(i); wafAct('save_settings', { config: JSON.stringify({ ports_enforce: on }) }, wafTab_ports); }, function () { el.checked = !on; });
            });
            $('#ptAdd').on('click', function () { wafAct('add_rule', { type: 'port', pattern: $('#ptPat').val(), name: $('#ptName').val(), mode: 'block', level: 'medium' }, wafTab_ports); });
            $('#wafBody input[data-on]').on('change', function () { wafAct('update_rule', { type: 'port', id: $(this).attr('data-on'), on: this.checked ? 1 : 0 }); });
            $('#wafBody [data-del]').on('click', function () { wafAct('del_rules', { type: 'port', ids: JSON.stringify([$(this).attr('data-del')]) }, wafTab_ports); });
            var show = function (p) {
                var f = function (a) { return (a || []).map(function (x) { return x[0] + (x[0] != x[1] ? '-' + x[1] : '') + '/' + x[2] + (x[3] ? '@' + x[3] : '') + (x[4] ? '/' + x[4] : ''); }).join(', ') || '无'; };
                $('#ptOut').html('<div class="pm-box"><div>防火墙: ' + pmEsc(p.backend || '未检测到') + '</div>' +
                    (p.zones && p.zones.length ? '<div>firewalld 区域: ' + pmEsc(p.zones.join(', ')) + '</div>' : '') +
                    '<div>将新增: ' + pmEsc(f(p.add)) + '</div><div>将移除: ' + pmEsc(f(p['delete'])) + '</div>' +
                    (p.notes && p.notes.length ? '<div class="pm-alert info">' + pmEsc(p.notes.join('; ')) + '</div>' : '') +
                    (p.skipped.length ? '<div>跳过: ' + pmEsc(p.skipped.map(function (x) { return x.pattern + '(' + x.reason + ')'; }).join('; ')) + '</div>' : '') +
                    (p.reload_pending ? '<div class="pm-alert warn">firewalld 有未生效的修改, 下次同步会重新执行 --reload</div>' : '') +
                    (p.errors && p.errors.length ? '<div class="pm-alert danger">' + pmEsc(p.errors.join('; ')) + '</div>' : '') + '</div>');
            };
            $('#ptPlan').on('click', function () { wafCall('ports_plan', {}, show); });
            $('#ptSync').on('click', function () { wafCall('ports_sync', {}, function (p, r) { pmResult(r); show(p); }); });
        }, { silent: true });
    });
}

// ------------------------------------------------------------------ 攻击日志

function wafLogFilter() {
    var f = WAF.logFilter || {};
    return { site: f.site || '', ip: f.ip || '', rule_type: f.rule_type || '', action: f.action || '', level: f.level || '', keyword: f.keyword || '',
        start: f.start || '', end: f.end || '', fp: f.fp || '' };
}

function wafTab_logs(page) {
    page = page || WAF.logPage || 1;
    WAF.logPage = page;
    var f = wafLogFilter();
    var data = $.extend({ p: page, limit: 20 }, f);
    wafCall('get_logs', data, function (d) {
        var types = { '': '全部类型' };
        $.each(WAF_TYPE_NAMES, function (k, v) { if (k != 'port') types[k] = v; });
        var rows = d.list.map(function (e) {
            return '<tr><td><input type="checkbox" class="waf-ck" value="' + e.id + '"></td><td>' + wafTime(e.time) + '</td><td>' + pmEsc(e.site) + '</td><td><span class="pm-code">' + pmEsc(e.ip) + '</span>' +
                (e.country ? ' <span class="pm-tag gray">' + pmEsc(e.country) + '</span>' : '') + '</td><td><span class="pm-code waf-ellipsis" title="' + pmEsc(e.method + ' ' + e.uri) + '">' +
                pmEsc(e.method + ' ' + e.uri) + '</span></td><td>' + pmEsc(wafTypeName(e.rule_type)) + '</td><td><span class="pm-tag ' + (e.action == 'log' ? 'gray' : 'red') + '">' +
                pmEsc(WAF_ACTIONS[e.action] || e.action) + '</span>' + (e.fp ? ' <span class="pm-tag orange">误报</span>' : '') + '</td><td class="ops text-right"><a class="btlink" data-det="' + e.id +
                '">详情</a><a class="btlink" data-fp="' + e.id + '" data-v="' + (e.fp ? 0 : 1) + '">' + (e.fp ? '取消误报' : '误报') + '</a><a class="btlink" data-ban="' + pmEsc(e.ip) + '">封 IP</a></td></tr>';
        }).join('');
        WAF.logList = d.list;
        var h = '<div class="pm-toolbar waf-inline">' +
            '<input class="bt-input-text" id="lgIp" style="width:130px" placeholder="IP" value="' + pmEsc(f.ip) + '"><input class="bt-input-text" id="lgSite" style="width:130px" placeholder="站点" value="' + pmEsc(f.site) + '">' +
            '<select class="bt-input-text" id="lgType">' + wafOpts(types, f.rule_type) + '</select><select class="bt-input-text" id="lgAction">' + wafOpts({ '': '全部处理', block: '拦截', ban: '封禁', log: '记录' }, f.action) + '</select>' +
            '<select class="bt-input-text" id="lgLevel">' + wafOpts($.extend({ '': '全部级别' }, WAF_LEVELS), f.level) + '</select><select class="bt-input-text" id="lgFp">' + wafOpts({ '': '全部', '1': '误报', '0': '非误报' }, f.fp) + '</select>' +
            '<input class="bt-input-text" type="datetime-local" id="lgStart" value="' + pmEsc(WAF.logStartText || '') + '"><input class="bt-input-text" type="datetime-local" id="lgEnd" value="' + pmEsc(WAF.logEndText || '') + '">' +
            '<input class="bt-input-text" id="lgKw" style="width:150px" placeholder="URL / 规则 / 内容" value="' + pmEsc(f.keyword) + '"><button class="btn btn-success btn-sm" id="lgGo">查询</button><button class="btn btn-default btn-sm" id="lgReset">重置</button></div>' +
            wafTable('<th style="width:30px"><input type="checkbox" class="waf-ck-all"></th><th>时间</th><th>站点</th><th>IP</th><th>请求</th><th>类型</th><th>处理</th><th class="text-right">操作</th>', rows, 8, '暂无攻击记录') +
            '<div class="pm-toolbar" style="margin-top:8px"><button class="btn btn-default btn-xs" id="lgFpSel">所选标记误报</button><button class="btn btn-default btn-xs" data-lgexp="csv">导出 CSV</button>' +
            '<button class="btn btn-default btn-xs" data-lgexp="json">导出 JSON</button><button class="btn btn-default btn-xs" id="lgClear">清理日志</button><div class="pm-right" id="lgPager"></div></div>';
        $('#wafBody').html(h);
        var box = $('#wafBody');
        wafBindCheckAll(box);
        pmPager('lgPager', d.count, d.page, d.limit, wafTab_logs);
        var toTs = function (v) { return v ? Math.floor(new Date(v).getTime() / 1000) : ''; };
        $('#lgGo').on('click', function () {
            WAF.logStartText = $('#lgStart').val(); WAF.logEndText = $('#lgEnd').val();
            WAF.logFilter = { ip: $('#lgIp').val(), site: $('#lgSite').val(), rule_type: $('#lgType').val(), action: $('#lgAction').val(), level: $('#lgLevel').val(),
                fp: $('#lgFp').val(), keyword: $('#lgKw').val(), start: toTs(WAF.logStartText), end: toTs(WAF.logEndText) };
            wafTab_logs(1);
        });
        $('#lgReset').on('click', function () { WAF.logFilter = {}; WAF.logStartText = WAF.logEndText = ''; wafTab_logs(1); });
        box.find('[data-det]').on('click', function () { wafLogDetail(parseInt($(this).attr('data-det'))); });
        box.find('[data-fp]').on('click', function () { wafAct('mark_fp', { ids: JSON.stringify([$(this).attr('data-fp')]), value: $(this).attr('data-v') }, function () { wafTab_logs(page); }); });
        box.find('[data-ban]').on('click', function () { wafBanDialog($(this).attr('data-ban')); });
        $('#lgFpSel').on('click', function () {
            var sel = wafChecked(box);
            if (!sel.length) { layer.msg('请先勾选'); return; }
            wafAct('mark_fp', { ids: JSON.stringify(sel), value: 1 }, function () { wafTab_logs(page); });
        });
        box.find('[data-lgexp]').on('click', function () { wafDownload('/waf/export_logs', $.extend({ fmt: $(this).attr('data-lgexp') }, wafLogFilter())); });
        $('#lgClear').on('click', function () {
            layer.open({ type: 1, title: '清理攻击日志', area: ['360px', 'auto'], btn: ['清理', '取消'],
                content: '<div class="pd15">清理 <select class="bt-input-text" id="lgDays" style="width:auto">' + wafOpts({ 0: '全部', 7: '7 天前', 30: '30 天前', 90: '90 天前' }, '30') + '</select> 的日志</div>',
                yes: function (i) { var v = $('#lgDays').val(); layer.close(i); wafAct('clear_logs', { before_days: v }, function () { wafTab_logs(1); }); } });
        });
    });
}

function wafLogDetail(id) {
    var e = (WAF.logList || []).filter(function (x) { return x.id == id; })[0];
    if (!e) return;
    var rows = [['时间', wafTime(e.time)], ['站点', e.site], ['IP', e.ip + (e.country ? ' (' + e.country + ')' : '')], ['请求', e.method + ' ' + e.uri],
        ['类型', wafTypeName(e.rule_type)], ['规则', e.rule_id], ['处理', WAF_ACTIONS[e.action] || e.action], ['级别', WAF_LEVELS[e.level] || e.level],
        ['命中内容', e.matched], ['User-Agent', e.ua], ['Referer', e.referer]];
    layer.open({ type: 1, title: '攻击详情', area: ['640px', 'auto'], content: '<div class="pd15"><table class="waf-detail" style="width:100%">' +
        rows.map(function (r) { return '<tr><td>' + pmEsc(r[0]) + '</td><td>' + pmEsc(r[1]) + '</td></tr>'; }).join('') + '</table></div>' });
}

function wafBanDialog(ip) {
    layer.open({ type: 1, title: '封禁 IP', area: ['380px', 'auto'], btn: ['封禁', '取消'],
        content: '<div class="pd15">将 <b>' + pmEsc(ip) + '</b> 加入黑名单, 有效期 <select class="bt-input-text" id="banTtl" style="width:auto">' +
            wafOpts({ 1: '1 小时', 24: '24 小时', 168: '7 天', 0: '永久' }, '24') + '</select></div>',
        yes: function (i) { var ttl = $('#banTtl').val(); layer.close(i); wafAct('block_ip', { ip: ip, ttl_hours: ttl }); } });
}

// ------------------------------------------------------------------ 木马查杀

function wafTab_scan(page) {
    page = page || 1;
    WAF.scanStatus = WAF.scanStatus || 'found';
    wafCall('scan_stats', {}, function (st) {
        wafCall('scan_results', { p: page, limit: 20, status: WAF.scanStatus, level: WAF.scanLevel || '' }, function (d) {
            var last = st.last || {};
            var rows = d.list.map(function (r) {
                var ops = '';
                if (r.status == 'found') ops = '<a class="btlink" data-sa="quarantine" data-id="' + r.id + '">隔离</a><a class="btlink" data-sa="fp" data-id="' + r.id + '">误报</a><a class="btlink" data-sa="delete" data-id="' + r.id + '">删除</a>';
                if (r.status == 'quarantined') ops = '<a class="btlink" data-sa="restore" data-id="' + r.id + '">恢复</a><a class="btlink" data-sa="delete" data-id="' + r.id + '">彻底删除</a>';
                if (r.status == 'ignored') ops = '<a class="btlink" data-sa="unfp" data-id="' + r.id + '">取消误报</a>';
                return '<tr><td><span class="pm-code waf-ellipsis" title="' + pmEsc(r.path) + '">' + pmEsc(r.path) + '</span><div class="pm-muted">' + pmEsc(r.site) + ' · ' + Math.ceil(r.size / 1024) + ' KB · ' +
                    pmEsc(r.md5) + '</div></td><td>' + r.score + ' ' + wafLevel(r.level) + '</td><td>' + pmEsc(r.reasons.join('、')) + '</td><td>' + wafTime(r.time) + '</td><td class="ops text-right">' + ops + '</td></tr>';
            }).join('');
            var lv = d.levels || {};
            var h = '<div class="pm-stats">' +
                '<div class="pm-stat ' + (lv.critical ? 'bad' : '') + '"><div class="pm-stat-label">严重 / 高危</div><div class="pm-stat-value">' + (lv.critical || 0) + '<small>/ ' + (lv.high || 0) + '</small></div><div class="pm-stat-sub">中 ' + (lv.medium || 0) + ' · 低 ' + (lv.low || 0) + '</div></div>' +
                '<div class="pm-stat"><div class="pm-stat-label">已隔离</div><div class="pm-stat-value">' + (st.quarantined || 0) + '</div><div class="pm-stat-sub">可随时恢复</div></div>' +
                '<div class="pm-stat"><div class="pm-stat-label">上次扫描</div><div class="pm-stat-value" style="font-size:15px">' + (last.end ? wafTime(last.end) : '从未') + '</div><div class="pm-stat-sub">' +
                (last.end ? pmEsc((last.quick ? '快速' : '全量') + ' · ' + last.files + ' 个文件 · 发现 ' + last.found) : '') + '</div></div></div>' +
                '<div class="pm-toolbar"><button class="btn btn-success btn-sm" data-scan="quick">快速扫描</button><button class="btn btn-default btn-sm" data-scan="full">全量扫描</button>' +
                '<button class="btn btn-default btn-sm" data-scan="auto">一键查杀</button><button class="btn btn-default btn-sm" id="scStop">停止</button>' +
                '<div class="pm-right"><button class="btn btn-default btn-sm" id="scSet">查杀设置</button><button class="btn btn-default btn-sm" id="scWl">白名单</button></div></div>' +
                '<div id="scProg"></div>' +
                '<div class="pm-toolbar"><span class="pm-subtabs" id="scStatus">' + $.map({ found: '待处理', quarantined: '已隔离', ignored: '误报', deleted: '已删除' }, function (v, k) {
                    return '<span data-s="' + k + '" class="' + (WAF.scanStatus == k ? 'on' : '') + '">' + v + '</span>'; }).join('') + '</span>' +
                '<select class="bt-input-text" id="scLevel" style="width:auto">' + wafOpts($.extend({ '': '全部级别' }, WAF_LEVELS), WAF.scanLevel || '') + '</select>' +
                '<div class="pm-right"><button class="btn btn-default btn-xs" id="scQAll">隔离所有 ≥60 分</button><button class="btn btn-default btn-xs" data-rep="csv">导出报告</button><button class="btn btn-default btn-xs" id="scClear">清空记录</button></div></div>' +
                wafTable('<th>文件</th><th>评分</th><th>原因</th><th>发现时间</th><th class="text-right">操作</th>', rows, 5, '没有记录') + '<div id="scPager"></div>' +
                '<div class="pm-muted">扫描面板中所有站点的根目录, 只读取文件内容不执行; 跳过符号链接、node_modules、.git、vendor、cache 等目录。隔离文件保存在防火墙数据目录, 权限 0600。</div>';
            $('#wafBody').html(h);
            pmPager('scPager', d.count, page, 20, wafTab_scan);
            $('#scStatus span').on('click', function () { WAF.scanStatus = $(this).attr('data-s'); wafTab_scan(1); });
            $('#scLevel').on('change', function () { WAF.scanLevel = $(this).val(); wafTab_scan(1); });
            $('[data-scan]').on('click', function () {
                var k = $(this).attr('data-scan');
                if (k == 'auto') {
                    layer.confirm('一键查杀: 全量扫描后自动隔离评分 ≥ 60 的文件(可在「已隔离」中恢复)。确定吗?', { icon: 3, title: '一键查杀' }, function (i) {
                        layer.close(i); wafAct('scan_start', { quick: 0, auto: 1, threshold: 60 }, wafScanPoll); });
                } else wafAct('scan_start', { quick: k == 'quick' ? 1 : 0 }, wafScanPoll);
            });
            $('#scStop').on('click', function () { wafAct('scan_stop', {}); });
            $('#wafBody [data-sa]').on('click', function () {
                var a = $(this).attr('data-sa'), id = $(this).attr('data-id');
                var txt = { 'delete': '删除后无法恢复, 确定删除这个文件吗?' }[a];
                wafAct('scan_action', { action: a, id: id }, function () { wafTab_scan(page); }, txt);
            });
            $('#scQAll').on('click', function () { wafAct('scan_quarantine_all', { threshold: 60 }, function () { wafTab_scan(1); }, '隔离所有评分 ≥ 60 的待处理文件?'); });
            $('[data-rep]').on('click', function () { wafDownload('/waf/scan_report', { fmt: 'csv' }); });
            $('#scClear').on('click', function () { wafAct('scan_clear', {}, function () { wafTab_scan(1); }, '清空扫描记录(不影响已隔离文件)?'); });
            $('#scSet').on('click', wafScanSettings);
            $('#scWl').on('click', wafScanWhitelist);
            wafScanPoll();
        });
    }, { silent: true });
}

function wafScanPoll() {
    wafCall('scan_progress', {}, function (p) {
        if (WAF.tab != 'scan') return;
        if (p.running) {
            $('#scProg').html('<div class="pm-box">正在' + (p.quick ? '快速' : '全量') + '扫描: 已检查 ' + p.files + ' 个文件, 发现 ' + p.found + ' 个可疑 <div class="pm-muted waf-ellipsis" style="max-width:100%">' +
                pmEsc(p.current || '') + '</div><div class="waf-progress"><i style="width:100%;opacity:.5"></i></div></div>');
            WAF.scanTimer = setTimeout(wafScanPoll, 2000);
        } else if (p.done && $('#scProg').children().length) {
            $('#scProg').empty();
            layer.msg('扫描结束: ' + (p.status == 'stopped' ? '已停止' : p.status == 'limit' ? '达到数量或时间上限' : p.status == 'error' ? '出错 ' + (p.error || '') : '完成') +
                ', 检查 ' + (p.files || 0) + ' 个文件, 发现 ' + (p.found || 0) + ' 个', { icon: 1 });
            wafTab_scan(1);
        }
    }, { silent: true });
}

function wafScanSettings() {
    wafCall('scan_config', {}, function (c) {
        var html = '<div class="pd15 pm-form waf-form">' +
            '<div class="line"><span class="tname">定时扫描</span><label><input type="checkbox" id="scDaily"' + (c.daily_full ? ' checked' : '') + '> 每天 3 点全量</label> <label><input type="checkbox" id="scHourly"' + (c.hourly_quick ? ' checked' : '') + '> 每小时快速(只查新增和修改)</label></div>' +
            '<div class="line"><span class="tname">自动隔离</span><label><input type="checkbox" id="scAq"' + (c.auto_quarantine ? ' checked' : '') + '> 定时扫描后隔离评分 ≥ </label> <input class="bt-input-text" id="scTh" value="' + c.threshold + '"> 的文件</div>' +
            '<div class="line"><span class="tname">联动规则</span><label><input type="checkbox" id="scAr"' + (c.auto_rule ? ' checked' : '') + '> 发现高危木马时生成访问拦截规则</label></div>' +
            '<div class="line"><span class="tname">限制</span>单文件 <input class="bt-input-text" id="scSize" value="' + c.max_size_kb + '"> KB, 最多 <input class="bt-input-text" id="scMax" value="' + c.max_files + '"> 个文件, <input class="bt-input-text" id="scTo" value="' + c.timeout + '"> 秒</div>' +
            '<div class="line"><span class="tname">排除目录</span><textarea class="bt-input-text" id="scEx" placeholder="每行一个目录名或绝对路径">' + pmEsc((c.exclude || []).join('\n')) + '</textarea></div>' +
            '<div class="line"><span class="tname">MD5 黑名单</span><textarea class="bt-input-text" id="scHash" placeholder="粘贴已知木马文件的 MD5, 留空保持不变(当前 ' + c.hash_blacklist_count + ' 条)"></textarea></div>' +
            '<div class="line"><span class="tname">自定义特征</span><textarea class="bt-input-text" id="scCustom" placeholder=\'[{"name":"特征名","pattern":"正则","score":60}]\'>' + pmEsc(c.custom.length ? JSON.stringify(c.custom, null, 1) : '') + '</textarea>' +
            '<span class="pm-help">内置特征 ' + c.signatures.length + ' 条: ' + pmEsc(c.signatures.map(function (s) { return s.name; }).join('、')) + '</span></div></div>';
        layer.open({ type: 1, title: '查杀设置', area: ['720px', '600px'], content: html, btn: ['保存', '取消'],
            yes: function (i) {
                var cfg = { daily_full: $('#scDaily').prop('checked'), hourly_quick: $('#scHourly').prop('checked'), auto_quarantine: $('#scAq').prop('checked'), threshold: $('#scTh').val(),
                    auto_rule: $('#scAr').prop('checked'), max_size_kb: $('#scSize').val(), max_files: $('#scMax').val(), timeout: $('#scTo').val(), exclude: $('#scEx').val(),
                    custom: $('#scCustom').val() || '[]' };
                if ($.trim($('#scHash').val())) cfg.hash_blacklist = $('#scHash').val();
                wafCall('scan_save_config', { config: JSON.stringify(cfg) }, function (d, r) { pmResult(r); layer.close(i); });
            } });
    });
}

function wafScanWhitelist() {
    var render = function (wl) {
        var items = (wl.paths || []).concat(wl.md5 || []);
        $('#scWlList').html(items.length ? items.map(function (x) { return '<div class="waf-inline"><span class="pm-code">' + pmEsc(x) + '</span><a class="btlink" data-wd="' + pmEsc(x) + '">删除</a></div>'; }).join('') :
            '<div class="pm-muted">白名单为空</div>');
        $('#scWlList [data-wd]').on('click', function () { wafCall('scan_whitelist', { op: 'del', value: $(this).attr('data-wd') }, render); });
    };
    layer.open({ type: 1, title: '查杀白名单', area: ['560px', 'auto'],
        content: '<div class="pd15"><div class="waf-inline"><input class="bt-input-text" id="scWlIn" style="width:360px" placeholder="绝对路径(目录前缀)或文件 MD5"><button class="btn btn-success btn-sm" id="scWlAdd">添加</button></div><div id="scWlList" style="margin-top:10px"></div></div>',
        success: function () {
            wafCall('scan_whitelist', { op: 'list', value: '/' }, render);
            $('#scWlAdd').on('click', function () { wafCall('scan_whitelist', { op: 'add', value: $('#scWlIn').val() }, function (wl) { $('#scWlIn').val(''); render(wl); }); });
        } });
}

// ------------------------------------------------------------------ 告警推送

var WAF_CH = { wecom: '企业微信机器人', dingtalk: '钉钉机器人', webhook: '通用 Webhook', email: '邮件(面板通知)', telegram: 'Telegram(面板通知)' };
var WAF_EVENTS = { attack: '攻击', malware: '木马', rollback: '规则回滚', digest: '10 分钟摘要', status: '状态推送', deter: '威慑推送' };
var WAF_ALEVELS = { info: '信息', warn: '警告', high: '高', critical: '严重' };

function wafTab_alerts() {
    wafCall('alert_config', {}, function (c) {
        WAF.alertCfg = c;
        var p = c.push;
        var h = '<div class="pm-section-title">告警渠道 <span><select class="bt-input-text" id="alNew" style="width:auto">' + wafOpts(WAF_CH, 'wecom') + '</select> <button class="btn btn-default btn-xs" id="alAdd">添加渠道</button></span></div>' +
            '<div id="alChannels"></div>' +
            '<div class="pm-form waf-form" style="margin-top:12px"><div class="pm-section-title">告警策略</div>' +
            '<div class="line"><span class="tname">最低级别</span><select class="bt-input-text" id="alMin">' + wafOpts(WAF_ALEVELS, c.min_level) + '</select> 冷却 <input class="bt-input-text" id="alCool" value="' + c.cooldown + '"> 秒(同类告警不重复发送)</div>' +
            '<div class="line"><span class="tname">攻击高峰</span>10 分钟内拦截超过 <input class="bt-input-text" id="alPeak" value="' + c.attack_peak + '"> 次时告警</div>' +
            '<div class="line"><span class="tname">免打扰</span><label><input type="checkbox" id="alSil"' + (c.silence.enable ? ' checked' : '') + '> 启用</label> <input class="bt-input-text" id="alS1" value="' + pmEsc(c.silence.start) + '"> 至 <input class="bt-input-text" id="alS2" value="' + pmEsc(c.silence.end) + '"> (严重告警不受影响)</div>' +
            '<div class="pm-section-title" style="margin-top:16px">状态 / 威慑推送</div>' +
            '<div class="line"><span class="tname">状态推送</span><label><input type="checkbox" id="puSt"' + (p.status_on ? ' checked' : '') + '> 每</label> <input class="bt-input-text" id="puStH" value="' + p.status_hours + '"> 小时推送运行状态</div>' +
            '<div class="line"><span class="tname">威慑推送</span><label><input type="checkbox" id="puDe"' + (p.deter_on ? ' checked' : '') + '> 新增拦截 ≥</label> <input class="bt-input-text" id="puDeN" value="' + p.deter_min + '"> 次且距上次 ≥ <input class="bt-input-text" id="puDeG" value="' + p.deter_gap + '"> 分钟时推送</div>' +
            '<div class="line"><span class="tname">消息格式</span><select class="bt-input-text" id="puFmt">' + wafOpts({ markdown: 'Markdown', text: '纯文本' }, p.format) + '</select> ' +
            '<button class="btn btn-default btn-xs" id="puPre">预览</button> <button class="btn btn-default btn-xs" data-push="status">立即推送状态</button> <button class="btn btn-default btn-xs" data-push="deter">立即推送威慑</button></div>' +
            '<div class="line"><span class="tname"></span><button class="btn btn-success btn-sm" id="alSave">保存</button></div></div>' +
            '<div class="pm-box"><div class="pm-section-title">发送记录</div><div id="alHist"></div></div>';
        $('#wafBody').html(h);
        wafRenderChannels();
        $('#alAdd').on('click', function () { wafCollectChannels(); WAF.alertCfg.channels.push({ type: $('#alNew').val(), name: WAF_CH[$('#alNew').val()], enable: true, min_level: 'warn', events: Object.keys(WAF_EVENTS) }); wafRenderChannels(); });
        $('#alSave').on('click', function () { wafAct('alert_save', { config: JSON.stringify(wafAlertPayload()) }, wafTab_alerts); });
        $('#puPre').on('click', function () {
            wafCall('push_preview', { fmt: $('#puFmt').val() }, function (d) {
                layer.open({ type: 1, title: '推送预览', area: ['560px', 'auto'], content: '<div class="pd15"><b>状态推送</b><pre style="white-space:pre-wrap">' + pmEsc(d.status) + '</pre><b>威慑推送</b><pre style="white-space:pre-wrap">' + pmEsc(d.deter) + '</pre></div>' });
            });
        });
        $('[data-push]').on('click', function () { wafAct('push_now', { kind: $(this).attr('data-push') }, function () { wafAlertHist(1); }); });
        wafAlertHist(1);
    });
}

function wafRenderChannels() {
    var c = WAF.alertCfg;
    var h = c.channels.map(function (ch, i) {
        var url = (ch.type == 'wecom' || ch.type == 'dingtalk' || ch.type == 'webhook');
        return '<div class="waf-ch" data-i="' + i + '"><div class="waf-inline"><b>' + pmEsc(WAF_CH[ch.type]) + '</b><input class="bt-input-text ch-name" style="width:160px" value="' + pmEsc(ch.name) + '">' +
            '<label><input type="checkbox" class="ch-en"' + (ch.enable ? ' checked' : '') + '> 启用</label>最低级别 <select class="bt-input-text ch-min" style="width:auto">' + wafOpts(WAF_ALEVELS, ch.min_level) + '</select>' +
            '<a class="btlink ch-test">测试</a><a class="btlink ch-del">删除</a></div>' +
            (url ? '<div style="margin-top:6px"><input class="bt-input-text ch-url" placeholder="https://..." value="' + pmEsc(ch.url || '') + '"></div>' : '<div class="pm-muted" style="margin-top:6px">使用「面板设置 → 通知」中配置的' + (ch.type == 'email' ? '邮件' : ' Telegram') + '(' +
                ((c.panel_notify || {})[ch.type == 'email' ? 'email' : 'tgbot'] ? '已开启' : '未开启') + ')</div>') +
            (ch.type == 'dingtalk' ? '<div style="margin-top:6px"><input class="bt-input-text ch-secret" placeholder="加签密钥 SEC...(可选)" value="' + pmEsc(ch.secret || '') + '"></div>' : '') +
            '<div class="waf-inline" style="margin-top:6px">' + $.map(WAF_EVENTS, function (v, k) {
                return '<label><input type="checkbox" class="ch-ev" value="' + k + '"' + ((ch.events || []).indexOf(k) >= 0 ? ' checked' : '') + '> ' + v + '</label>'; }).join('') + '</div></div>';
    }).join('');
    $('#alChannels').html(h || '<div class="pm-muted">还没有告警渠道</div>');
    $('#alChannels .ch-del').on('click', function () { wafCollectChannels(); WAF.alertCfg.channels.splice(parseInt($(this).closest('.waf-ch').attr('data-i')), 1); wafRenderChannels(); });
    $('#alChannels .ch-test').on('click', function () {
        var i = parseInt($(this).closest('.waf-ch').attr('data-i'));
        layer.msg('先保存设置再测试(测试使用已保存的配置)', { time: 1500 });
        setTimeout(function () { wafAct('alert_test', { index: i }); }, 300);
    });
}

function wafCollectChannels() {
    $('#alChannels .waf-ch').each(function () {
        var ch = WAF.alertCfg.channels[parseInt($(this).attr('data-i'))];
        ch.name = $(this).find('.ch-name').val();
        ch.enable = $(this).find('.ch-en').prop('checked');
        ch.min_level = $(this).find('.ch-min').val();
        if ($(this).find('.ch-url').length) ch.url = $(this).find('.ch-url').val();
        if ($(this).find('.ch-secret').length) ch.secret = $(this).find('.ch-secret').val();
        ch.events = $(this).find('.ch-ev:checked').map(function () { return $(this).val(); }).get();
    });
}

function wafAlertPayload() {
    wafCollectChannels();
    return { channels: WAF.alertCfg.channels, min_level: $('#alMin').val(), cooldown: $('#alCool').val(), attack_peak: $('#alPeak').val(),
        silence: { enable: $('#alSil').prop('checked'), start: $('#alS1').val(), end: $('#alS2').val() },
        push: { status_on: $('#puSt').prop('checked'), status_hours: $('#puStH').val(), deter_on: $('#puDe').prop('checked'), deter_min: $('#puDeN').val(), deter_gap: $('#puDeG').val(), format: $('#puFmt').val() } };
}

function wafAlertHist(page) {
    wafCall('alert_history', { p: page }, function (d) {
        var rows = d.list.map(function (r) {
            return '<tr><td>' + wafTime(r.time) + '</td><td>' + pmEsc(r.channel) + '</td><td>' + pmEsc(WAF_ALEVELS[r.level] || r.level) + '</td><td>' + pmEsc(r.title) + '</td><td>' +
                (r.ok ? '<span class="pm-tag green">成功</span>' : '<span class="pm-tag red" title="' + pmEsc(r.msg) + '">失败</span>') + '</td></tr>';
        }).join('');
        $('#alHist').html(wafTable('<th>时间</th><th>渠道</th><th>级别</th><th>标题</th><th>结果</th>', rows, 5, '暂无记录') + '<div id="alPager"></div>');
        pmPager('alPager', d.count, page, 20, wafAlertHist);
    }, { silent: true });
}

// ------------------------------------------------------------------ 智能优化

function wafTab_learn() {
    wafCall('learn_config', {}, function (c) {
        var h = '<div class="pm-stats"><div class="pm-stat ' + (c.auto_learn ? 'ok' : '') + '"><div class="pm-stat-label">自学习</div><div class="pm-stat-value" style="font-size:18px">' + (c.auto_learn ? '已开启' : '已关闭') + ' ' +
            pmSwitch('lnOn', c.auto_learn) + '</div><div class="pm-stat-sub">每 10 分钟分析攻击日志</div></div></div>' +
            '<div class="pm-form waf-form"><div class="line"><span class="tname">新规则</span><select class="bt-input-text" id="lnApply" style="width:auto">' + wafOpts({ confirm: '人工确认后生效', auto: '置信度达标自动生效' }, c.auto_apply) +
            '</select> 置信度 ≥ <input class="bt-input-text" id="lnConf" value="' + c.confidence + '"></div>' +
            '<div class="line"><span class="tname">攻击 IP</span>24 小时内攻击 ≥ <input class="bt-input-text" id="lnIp" value="' + c.ip_min_hits + '"> 次的 IP 封禁 <input class="bt-input-text" id="lnBan" value="' + c.ban_hours + '"> 小时</div>' +
            '<div class="line"><span class="tname">自动降级</span>命中 ≥ <input class="bt-input-text" id="lnDh" value="' + c.downgrade_hits + '"> 次且误报率 > <input class="bt-input-text" id="lnDf" value="' + c.downgrade_fp + '"> 的拦截规则改为只记录</div>' +
            '<div class="line"><span class="tname">休眠</span>自学习规则 <input class="bt-input-text" id="lnDd" value="' + c.dormant_days + '"> 天无命中自动停用</div>' +
            '<div class="line"><span class="tname">自动回滚</span>7 天样本 ≥ <input class="bt-input-text" id="lnRs" value="' + c.rollback_samples + '"> 且误报率 > <input class="bt-input-text" id="lnRf" value="' + c.rollback_fp + '"> 时回滚到上一个稳定版本(6 小时内最多一次)</div>' +
            '<div class="line"><span class="tname"></span><button class="btn btn-success btn-sm" id="lnSave">保存</button> <button class="btn btn-default btn-sm" id="lnRun">立即分析</button></div></div>' +
            '<div class="pm-box"><div class="pm-section-title">待确认规则</div><div id="lnPend"></div></div>' +
            '<div class="pm-box"><div class="pm-section-title">规则评估(7 天)</div><div id="lnEval"></div></div>' +
            '<div class="pm-box"><div class="pm-section-title">学习记录</div><div id="lnHist"></div></div>';
        $('#wafBody').html(h);
        var payload = function (on) {
            return { auto_learn: on, auto_apply: $('#lnApply').val(), confidence: $('#lnConf').val(), ip_min_hits: $('#lnIp').val(), ban_hours: $('#lnBan').val(),
                downgrade_hits: $('#lnDh').val(), downgrade_fp: $('#lnDf').val(), dormant_days: $('#lnDd').val(), rollback_samples: $('#lnRs').val(), rollback_fp: $('#lnRf').val() };
        };
        $('#lnOn').on('change', function () { wafAct('learn_save', { config: JSON.stringify(payload(this.checked)) }, wafTab_learn); });
        $('#lnSave').on('click', function () { wafAct('learn_save', { config: JSON.stringify(payload($('#lnOn').prop('checked'))) }, wafTab_learn); });
        $('#lnRun').on('click', function () { wafAct('learn_run', {}, wafTab_learn); });
        wafCall('learn_pending', {}, function (list) {
            var rows = list.map(function (x) {
                return '<tr><td>' + pmEsc(wafTypeName(x.type)) + '</td><td class="pm-code">' + pmEsc(x.pattern) + '</td><td>' + pmEsc(x.reason) + '</td><td>' + Math.round(x.confidence * 100) +
                    '%</td><td class="ops text-right"><a class="btlink" data-ap="1" data-p="' + pmEsc(x.pattern) + '">采纳</a><a class="btlink" data-ap="0" data-p="' + pmEsc(x.pattern) + '">忽略</a></td></tr>';
            }).join('');
            $('#lnPend').html(wafTable('<th>类型</th><th>规则</th><th>依据</th><th>置信度</th><th class="text-right">操作</th>', rows, 5, '没有待确认的规则'));
            $('#lnPend [data-ap]').on('click', function () { wafAct('learn_approve', { pattern: $(this).attr('data-p'), approve: $(this).attr('data-ap') }, wafTab_learn); });
        }, { silent: true });
        wafCall('learn_eval', {}, function (list) {
            var rows = list.filter(function (x) { return x.hits; }).slice(0, 50).map(function (x) {
                return '<tr><td>' + pmEsc(wafTypeName(x.type)) + '</td><td>' + pmEsc(x.name) + '</td><td>' + wafModeTag(x.mode) + '</td><td>' + x.hits + '</td><td>' + x.fp + '</td><td>' +
                    (x.fp_rate > 0.15 ? '<span class="pm-tag orange">' : '<span>') + Math.round(x.fp_rate * 1000) / 10 + '%</span></td><td>' + wafTime(x.last) + '</td></tr>';
            }).join('');
            $('#lnEval').html(wafTable('<th>类型</th><th>规则</th><th>处理</th><th>命中</th><th>误报</th><th>误报率</th><th>最后命中</th>', rows, 7, '7 天内没有规则命中'));
        }, { silent: true });
        wafCall('learn_history', { p: 1 }, function (d) {
            var names = { approve: '采纳', reject: '忽略', auto_add: '自动添加', downgrade: '降级', dormant: '休眠', rollback: '回滚' };
            var rows = d.list.map(function (x) {
                var det = x.detail || {};
                return '<tr><td>' + wafTime(x.time) + '</td><td>' + pmEsc(names[x.action] || x.action) + '</td><td class="pm-code">' + pmEsc(det.pattern || det.name || det.id || JSON.stringify(det)) + '</td></tr>';
            }).join('');
            $('#lnHist').html(wafTable('<th>时间</th><th>动作</th><th>内容</th>', rows, 3, '暂无记录'));
        }, { silent: true });
    });
}

// ------------------------------------------------------------------ 备份与导入

function wafTab_backup() {
    wafCall('versions', {}, function (d) {
        var vrows = d.versions.map(function (v) {
            return '<tr><td>#' + v.id + '</td><td>' + wafTime(v.time) + '</td><td>' + pmEsc(v.note) + (v.stable ? ' <span class="pm-tag green">稳定</span>' : '') + '</td><td>' + v.count +
                '</td><td class="ops text-right"><a class="btlink" data-vr="' + v.id + '">恢复</a><a class="btlink" data-vd="' + v.id + '">删除</a></td></tr>';
        }).join('');
        var frows = d.files.map(function (f) {
            return '<tr><td class="pm-code">' + pmEsc(f.name) + '</td><td>' + wafTime(f.time) + '</td><td>' + Math.ceil(f.size / 1024) + ' KB</td><td class="ops text-right"><a class="btlink" data-fdl="' +
                pmEsc(f.name) + '">下载</a><a class="btlink" data-fr="' + pmEsc(f.name) + '">恢复</a><a class="btlink" data-fd="' + pmEsc(f.name) + '">删除</a></td></tr>';
        }).join('');
        var h = '<div class="pm-toolbar"><input class="bt-input-text" id="bkNote" style="width:220px" placeholder="备份说明"><button class="btn btn-success btn-sm" id="bkNew">备份当前规则</button>' +
            '<button class="btn btn-default btn-sm" id="bkExp">导出规则</button><button class="btn btn-default btn-sm" id="bkImp">导入规则</button></div>' +
            '<div class="pm-box"><div class="pm-section-title">规则版本 <span class="pm-muted">每次修改自动保存, 保留最近 50 个; 稳定版本每天一个, 用于自动回滚</span></div>' +
            wafTable('<th>版本</th><th>时间</th><th>说明</th><th>规则数</th><th class="text-right">操作</th>', vrows, 5, '暂无版本') + '</div>' +
            '<div class="pm-box"><div class="pm-section-title">备份文件</div>' + wafTable('<th>文件</th><th>时间</th><th>大小</th><th class="text-right">操作</th>', frows, 4, '暂无备份文件') + '</div>';
        $('#wafBody').html(h);
        $('#bkNew').on('click', function () { wafAct('backup_create', { note: $('#bkNote').val() }, wafTab_backup); });
        $('#bkExp').on('click', function () { wafDownload('/waf/export_rules', {}); });
        $('#bkImp').on('click', wafImportDialog);
        $('[data-vr]').on('click', function () { wafAct('version_restore', { id: $(this).attr('data-vr') }, wafTab_backup, '恢复到版本 #' + $(this).attr('data-vr') + '? 当前规则会先自动保存为新版本。'); });
        $('[data-vd]').on('click', function () { wafAct('version_delete', { id: $(this).attr('data-vd') }, wafTab_backup, '删除这个版本?'); });
        $('[data-fdl]').on('click', function () { wafDownload('/waf/backup_download', { name: $(this).attr('data-fdl') }); });
        $('[data-fr]').on('click', function () { wafAct('backup_restore', { name: $(this).attr('data-fr') }, wafTab_backup, '用这个备份覆盖当前所有规则?'); });
        $('[data-fd]').on('click', function () { wafAct('backup_delete', { name: $(this).attr('data-fd') }, wafTab_backup, '删除这个备份文件?'); });
    });
}

function wafImportDialog() {
    var html = '<div class="pd15 waf-form"><div class="pm-muted" style="margin-bottom:6px">支持: 本面板导出的规则、btfirewall 规则 JSON、OP 防火墙 1.0 策略(IP 名单)、纯文本 IP 列表(导入到黑名单)。</div>' +
        '<input type="file" id="imFile" accept=".json,.txt"><textarea class="bt-input-text" id="imText" style="height:200px;max-width:none;margin-top:8px" placeholder="或直接粘贴内容"></textarea>' +
        '<div class="waf-inline" style="margin-top:8px"><label><input type="radio" name="imMode" value="merge" checked> 合并(跳过重复)</label><label><input type="radio" name="imMode" value="overwrite"> 覆盖全部规则</label></div></div>';
    layer.open({ type: 1, title: '导入规则', area: ['640px', 'auto'], content: html, btn: ['导入', '取消'],
        yes: function (idx) {
            var fd = new FormData();
            var f = $('#imFile')[0].files[0];
            if (f) fd.append('file', f);
            fd.append('data', $('#imText').val());
            fd.append('mode', $('input[name=imMode]:checked').val());
            var load = layer.msg('正在导入...', { icon: 16, time: 0, shade: [0.15, '#000'] });
            $.ajax({ url: '/waf/api/import_rules', type: 'POST', data: fd, processData: false, contentType: false, dataType: 'json',
                success: function (r) {
                    layer.close(load);
                    if (r.status && r.data && r.data.errors && r.data.errors.length) {
                        layer.alert(pmEsc(r.msg) + '<br>' + r.data.errors.slice(0, 10).map(pmEsc).join('<br>'), { title: '导入结果' });
                    } else pmResult(r);
                    if (r.status) { layer.close(idx); wafTab_backup(); }
                },
                error: function (x) { layer.close(load); layer.msg('导入失败: ' + x.status, { icon: 2 }); } });
        } });
}

// ------------------------------------------------------------------ 部署诊断

function wafTab_diag() {
    wafCall('diagnose', {}, function (d) {
        var yes = function (b) { return b ? '<span class="pm-tag green">正常</span>' : '<span class="pm-tag red">异常</span>'; };
        var hooks = $.map(d.hooks, function (v, k) { return '<span class="pm-tag ' + (v ? 'green' : 'gray') + '">' + pmEsc(k) + '</span>'; }).join(' ');
        var rows = [
            ['OpenResty', yes(d.openresty), 'web_conf/nginx 由面板管理的 OpenResty'],
            ['Lua 接入配置', yes(d.lua_conf), 'lua.conf(init / init_worker / access 阶段)'],
            ['引擎文件', yes(d.installed) + ' ' + hooks, d.outdated ? '<span class="pm-tag orange">引擎版本与面板不一致, 请重新部署</span>' : ''],
            ['策略文件', yes(d.policy), 'run/active.json(修改规则后 2 秒内生效)'],
            ['配置已加载', d.config_loaded === null ? '<span class="pm-tag gray">未知</span>' : yes(d.config_loaded),
                d.config_loaded === false ? '<span class="pm-tag orange">OpenResty 运行的不是最近一次部署的配置, 请重新部署并查看错误日志</span>' : (d.config_loaded ? 'OpenResty 已加载最近一次部署' : '旧版本部署, 重新部署后可检测')],
            ['引擎心跳', yes(d.engine_alive), d.engine_alive ? 'OpenResty worker 正在运行检测引擎' : '30 秒内没有收到 worker 统计(未开启或未重载)'],
            ['日志目录', yes(d.events_writable), 'worker 用户: ' + pmEsc(d.worker_user || '未知')],
            ['配置检查', d.nginx_test ? yes(d.nginx_test.ok) : '-', d.nginx_test ? '<pre style="white-space:pre-wrap;margin:0" class="pm-code">' + pmEsc(d.nginx_test.msg) + '</pre>' : ''],
            ['地区数据库', d.geo.ready ? yes(true) : '<span class="pm-tag gray">未安装</span>', pmEsc(d.geo.type || d.geo.error || '')],
            ['其他防火墙', d.conflicts.length ? '<span class="pm-tag orange">' + pmEsc(d.conflicts.join('、')) + '</span>' : '<span class="pm-tag green">无</span>', '多个防火墙可共存, 请求会依次检测'],
            ['端口规则', '<span class="pm-tag gray">' + pmEsc(d.ports.backend || '未检测到防火墙') + '</span>', '待新增 ' + d.ports.add.length + ' · 待移除 ' + d.ports['delete'].length]
        ];
        $('#wafBody').html(wafTable('<th style="width:120px">项目</th><th style="width:180px">状态</th><th>说明</th>', rows.map(function (r) { return '<tr><td>' + r[0] + '</td><td>' + r[1] + '</td><td>' + r[2] + '</td></tr>'; }).join(''), 3) +
            '<div class="pm-toolbar"><button class="btn btn-success btn-sm" id="dgRe">重新部署引擎</button><button class="btn btn-default btn-sm" id="dgUn">从 OpenResty 移除引擎</button></div>' +
            '<div class="pm-muted">部署和移除都会先执行 nginx -t 检查, 失败时自动恢复原配置。</div>');
        $('#dgRe').on('click', function () { wafAct('reinstall', {}, wafTab_diag); });
        $('#dgUn').on('click', function () { wafAct('uninstall', {}, wafTab_diag, '移除后所有站点失去网站防火墙保护(规则和日志保留), 确定吗?'); });
    });
}
