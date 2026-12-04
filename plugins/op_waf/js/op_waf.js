/* global $, layer, pmPost, pmEsc, pmResult */
function pmOpWaf(root) {
    var content = root.find('.waf-content');
    var state;
    var selected = '';
    var tab = 'policy';
    var modeLabels = {off:'关闭', observe:'仅观察', block:'启用拦截'};
    var rules = {
        ip_deny:'IP 拒绝', method:'请求方法', rate:'请求速率', body_size:'声明的请求体大小',
        sqli:'SQL 注入', xss:'跨站脚本', inspection_limit:'超出检测范围',
        inspection_error:'检测异常', rate_unavailable:'限速不可用'
    };

    function call(func, args, done) {
        pmPost('/plugins/run', {name:'op_waf', func:func, args:JSON.stringify(args || {})}, function (response) {
            if (!response.status) { pmResult(response); return; }
            var result;
            try { result = JSON.parse(response.data); } catch (_) { result = null; }
            if (result && result.status) { if (done) done(result.data); return; }
            if (response.data === 'ok') { if (done) done(); return; }
            layer.msg(result ? result.msg : response.data, {icon:2});
        });
    }

    function options(map, value) {
        return Object.keys(map).map(function (key) {
            return '<option value="' + pmEsc(key) + '"' + (key === value ? ' selected' : '') + '>' +
                pmEsc(map[key]) + '</option>';
        }).join('');
    }

    function scope(title, value) {
        var map = {'':title};
        state.sites.forEach(function (name) { map[name] = name; });
        return options(map, value);
    }

    function input(name, label, value, limit) {
        return '<label class="mr10">' + pmEsc(label) + ' <input class="bt-input-text" type="number" name="' + name +
            '" required min="0" max="' + limit + '" value="' + value + '" style="width:84px"></label>';
    }

    function lines(name, label, values) {
        return '<label style="display:inline-block;margin-right:14px">' + pmEsc(label) + '<br><textarea name="' + name +
            '" rows="4" cols="22">' + pmEsc(values.join('\n')) + '</textarea></label>';
    }

    function policy() {
        var local = state.policy.sites[selected];
        var data = local || state.policy.global;
        var exclusions = data.exceptions.map(function (rule) {
            return rule.path + '\t' + rule.rule + (rule.field ? '\t' + rule.field : '');
        });
        content.html('<div><strong>' + (state.enabled ? '防火墙已接入 OpenResty' : '防火墙未接入 OpenResty') + '</strong> ' +
            '<button class="btn btn-default btn-sm" data-waf-action="' + (state.enabled ? 'stop' : 'start') + '">' +
            (state.enabled ? '停用' : '启用') + '</button></div>' +
            '<form class="mt10" data-waf-form="policy"><label>站点 <select name="site" class="bt-input-text">' +
            scope('全局默认策略', selected) + '</select></label> ' +
            '<label>模式 <select name="mode" class="bt-input-text">' + options(modeLabels, data.mode) +
            '</select></label> ' + (selected && !local ? '<span>继承全局策略</span>' : '') +
            '<p class="mt10">仅观察模式记录命中。启用拦截前，在审计事件中检查站点的正常流量。</p>' +
            '<div>' + lines('allow','允许 IP / CIDR（优先）',data.allow) + lines('deny','拒绝 IP / CIDR',data.deny) +
            lines('methods','允许的方法（留空不限）',data.methods) + '</div><div class="mt10">' +
            input('rate','每 IP 每秒请求数',data.rate,10000) + input('burst','额外突发请求',data.burst,10000) +
            input('body_limit','声明的请求体上限（字节）',data.body_limit,104857600) +
            '<p>速率或大小填写 0 表示关闭。IP 使用 OpenResty 可信代理设置计算的地址。</p></div>' +
            '<label><input name="sqli" type="checkbox"' + (data.sqli ? ' checked' : '') + '> SQL 注入检测</label>　' +
            '<label><input name="xss" type="checkbox"' + (data.xss ? ' checked' : '') + '> XSS 检测</label>　' +
            '<label><input name="inspect_body" type="checkbox"' + (data.inspect_body ? ' checked' : '') +
            '> 检测 URL 编码表单</label>　' +
            '<label><input name="content_block" type="checkbox"' + (data.content_block ? ' checked' : '') +
            '> 拦截 SQL 注入 / XSS 命中</label>' +
            '<details class="mt10"><summary>按路径或字段排除误报</summary>' +
            '<p>每行填「精确路径、规则 ID、可选字段名」，用 Tab 或空格分隔。留空字段时，排除该路径上的整条规则。</p>' +
            '<p>规则 ID · ip_deny / method / rate / body_size / sqli / xss</p>' +
            '<textarea name="exceptions" rows="5" cols="65" placeholder="/search sqli keyword">' + pmEsc(exclusions.join('\n')) +
            '</textarea></details><button class="btn btn-success mt10">保存策略</button> ' +
            (selected && local ? '<button type="button" class="btn btn-default mt10" data-waf-action="inherit">恢复继承全局</button>' : '') +
            '</form>');
    }

    function audit() {
        content.html('<form data-waf-form="events"><select name="site" class="bt-input-text mr5">' + scope('全部站点', '') +
            '</select><select name="days" class="bt-input-text mr5"><option value="1">今天</option>' +
            '<option value="7" selected>最近 7 天</option><option value="30">最近 30 天</option></select>' +
            '<select name="action" class="bt-input-text mr5"><option value="">全部事件</option>' +
            '<option value="observe">仅观察</option><option value="block">拦截</option></select>' +
            '<button class="btn btn-success btn-sm">查询事件</button> ' +
            '<button type="button" class="btn btn-default btn-sm" data-waf-action="clear">清理所选天数的全部站点事件</button>' +
            '</form><div class="waf-events mt10"></div>');
        query();
    }

    function field(name) { return content.find('[name=' + name + ']').val(); }
    function query() {
        call('events', {site:field('site'), days:field('days'), action:field('action')}, function (data) {
            var target = content.find('.waf-events').empty();
            $('<p>').text('已记录观察 ' + data.counts.observe + ' 条 · 拦截 ' + data.counts.block +
                ' 条 · 显示最近 300 条').appendTo(target);
            var table = $('<table class="table table-hover">').appendTo(target);
            var head = $('<tr>').appendTo(table);
            ['时间','站点','IP','请求','规则','处理','字段'].forEach(function (cell) { $('<th>').text(cell).appendTo(head); });
            data.rows.forEach(function (row) {
                var line = $('<tr>').appendTo(table);
                [new Date(row.time * 1000).toLocaleString(), row.site, row.ip, row.method + ' ' + row.path,
                    (rules[row.rule] || row.rule) + ' (' + row.rule + ')',
                    row.action === 'block' ? '拦截' : '观察', row.field].forEach(function (cell) {
                    $('<td>').css('overflow-wrap','anywhere').text(cell).appendTo(line);
                });
            });
        });
    }

    function refresh() {
        call('inspect', {}, function (data) {
            state = data;
            if (tab === 'policy') policy(); else audit();
        });
    }

    function split(name) {
        return field(name).split('\n').map(function (line) { return line.trim(); }).filter(Boolean);
    }

    root.on('click', '[data-waf-tab]', function () {
        root.find('[data-waf-tab]').removeClass('bgw');
        $(this).addClass('bgw');
        tab = $(this).data('waf-tab');
        refresh();
    }).on('change', '[data-waf-form=policy] select[name=site]', function () {
        selected = $(this).val();
        policy();
    }).on('submit', 'form[data-waf-form]', function (event) {
        event.preventDefault();
        if ($(this).data('waf-form') === 'events') { query(); return; }
        var exceptions = split('exceptions').map(function (line) {
            var words = line.split(/\s+/);
            return {path:words[0], rule:words[1] || '', field:words.slice(2).join(' ')};
        });
        var data = {mode:field('mode'), allow:split('allow'), deny:split('deny'), methods:split('methods'),
            rate:Number(field('rate')), burst:Number(field('burst')), body_limit:Number(field('body_limit')),
            exceptions:exceptions};
        ['sqli','xss','inspect_body','content_block'].forEach(function (key) {
            data[key] = content.find('[name=' + key + ']').prop('checked');
        });
        call('save_policy', {site:selected, policy:JSON.stringify(data)}, function () {
            layer.msg('策略已保存'); refresh();
        });
    }).on('click', '[data-waf-action]', function () {
        var action = $(this).data('waf-action');
        if (action === 'inherit') call('save_policy', {site:selected, policy:'null'}, refresh);
        if (action === 'start' || action === 'stop') call(action, {}, refresh);
        if (action === 'clear') {
            var days = field('days');
            layer.confirm('清理最近 ' + pmEsc(days) + ' 天的全部站点防火墙事件？', function (index) {
                layer.close(index);
                call('clear_events', {days:days, confirm:'clear'}, query);
            });
        }
    });
    refresh();
}
