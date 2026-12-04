/* global $, layer, pmEsc, pmResult, pmPost */
function wsAccessAnalytics() {
    var box = $('.soft-man-con').last();
    var esc = pmEsc;
    var siteSelection = '';
    var page = 1;
    var tab = 'overview';
    var seq = 0;
    var options = [];
    var timer;
    var label = {
        requests: '请求', ips: '独立 IP', uv: '估算 UV', pv: 'PV', bytes: '响应正文流量',
        bots: '爬虫请求', http4xx: '4xx', http5xx: '5xx', avg_ms: '平均耗时（ms）', avg_qps: '平均 QPS', recent_qps: '近 60 秒 QPS', peak_qps: '峰值 QPS'
    };

    function request(action, args, done) {
        pmPost('/plugins/run', {name: 'webstats', func: 'access_' + action, args: JSON.stringify(args)}, function (outer) {
            if (!outer.status) { pmResult(outer); return; }
            var result;
            try { result = JSON.parse(outer.data); } catch (_) {
                layer.msg('网站统计返回了无效数据', {icon: 2}); return;
            }
            if (!result.status) { pmResult(result); return; }
            done(result.data);
        });
    }

    function bytes(value) {
        var number = Number(value || 0);
        var unit = ['B', 'KiB', 'MiB', 'GiB', 'TiB'];
        var i = 0;
        while (number >= 1024 && i < unit.length - 1) { number /= 1024; i += 1; }
        return number.toFixed(i ? 2 : 0) + ' ' + unit[i];
    }

    function table(headers, rows) {
        return '<div class="divtable" style="overflow:auto"><table class="table table-hover"><thead><tr>' +
            headers.map(function (x) { return '<th>' + esc(x) + '</th>'; }).join('') + '</tr></thead><tbody>' +
            (rows.length ? rows.map(function (row) {
                return '<tr>' + row.map(function (x) {
                    return '<td style="overflow-wrap:anywhere">' + esc(x === null ? '—' : x) + '</td>';
                }).join('') + '</tr>';
            }).join('') : '<tr><td colspan="' + headers.length + '">该范围暂无可用记录</td></tr>') +
            '</tbody></table></div>';
    }

    function field(name) { return box.find('[name="' + name + '"]').val() || ''; }
    function params() {
        return {
            site: field('site'), days: field('days'), start: field('start'), end: field('end'),
            ip: field('ip'), method: field('method'), status: field('status'), bot: field('bot'),
            slow: field('slow'), keyword: field('keyword'), page: page
        };
    }

    function output() { return box.find('.ws-access-output'); }

    function sites(list) {
        if (!list || options.join() === list.join()) return;
        options = list;
        box.find('[name=site]').html('<option value="">全部站点</option>' + list.map(function (site) {
            return '<option value="' + esc(site) + '">' + esc(site) + '</option>';
        }).join('')).val(siteSelection);
    }

    function formatStat(row, key) {
        if (key === 'bytes') return bytes(row[key]);
        if (key === 'avg_ms' && row[key] == null) return '—';
        return row[key] || 0;
    }

    function overview(data) {
        sites(data.sites);
        box.closest(".bt-w-main").find(".ws-legacy").toggle(!!data.legacy);
        var columns = ['requests', 'ips', 'uv', 'pv', 'bytes', 'bots', 'http4xx', 'http5xx', 'avg_ms'];
        var html = '<div class="overview_list">' + columns.concat('avg_qps', 'recent_qps', 'peak_qps').map(function (key) {
            return '<div class="overview_box"><strong>' + esc(label[key]) + '</strong><div class="ov_num">' +
                esc(formatStat(data.total, key)) + '</div></div>';
        }).join('') + '</div>';
        html += '<p class="mt10">日期按服务器时区。UV 按 IP 与客户端标识去重估算，爬虫按客户端标识识别。' +
            '统计以实际写入的访问日志为准。无法解析 ' + esc(data.invalid) + ' 行。</p>';
        html += '<h4>站点汇总</h4>' + table(['站点'].concat(columns.map(function (key) { return label[key]; })),
            data.per_site.map(function (row) { return [row.site].concat(columns.map(function (key) { return formatStat(row, key); })); }));
        html += '<details open class="mt10"><summary>请求趋势</summary>' +
            table(['时间'].concat(columns.map(function (key) { return label[key]; })),
                data.trend.map(function (row) { return [row.bucket].concat(columns.map(function (key) { return formatStat(row, key); })); })) + '</details>';
        var names = {site: '站点', ip: '访问 IP', path: '请求路径', status: '状态码', method: '请求方法',
            referer: '来源', agent: '客户端', bot_agent: '爬虫客户端'};
        Object.keys(names).forEach(function (key) {
            html += '<details class="mt10"><summary>' + names[key] + '排行</summary>' +
                table([names[key], '请求', '响应正文流量'], data.top[key].map(function (row) {
                    return [row.name || '—', row.requests, bytes(row.bytes)];
                })) + '</details>';
        });
        return html;
    }

    var logHeaders = ['时间', '站点', 'IP', '方法', '路径', '状态', '流量（B）', '耗时（ms）', '来源', '客户端', '爬虫'];
    function logRow(row) {
        return [new Date(row.time * 1000).toISOString(), row.site, row.ip, row.method, row.path, row.status, row.size,
            row.duration == null ? '—' : Math.round(row.duration * 1000), row.referer, row.agent, row.bot ? '是' : ''];
    }

    function load() {
        var ticket = ++seq;
        var args = params();
        siteSelection = args.site;
        if (!!args.start !== !!args.end) { layer.msg('请选择完整的开始与结束日期'); return; }
        if (tab === 'error' && !args.site) {
            output().text('请选择站点后查看实际错误日志。');
            return;
        }
        output().text('正在读取日志…');
        request(tab, args, function (data) {
            if (ticket !== seq || !box.find('.ws-access-output').length) return;
            if (tab === 'error') {
                output().html('<p>当前错误日志大小 ' + esc(bytes(data.bytes)) +
                    ' · 最多显示 300 行</p><pre style="white-space:pre-wrap"></pre>').find('pre').text(data.lines.join('\n'));
                return;
            }
            var hint = data.pending.length ? '<p>仍有历史记录正在分批导入，点击刷新继续。</p>' : '';
            if (tab === 'overview') {
                output().html(hint + overview(data));
                return;
            }
            output().html(hint + table(logHeaders, data.rows.map(logRow)) +
                '<p class="mt10">共 ' + data.total + ' 条 · 第 ' + page + ' 页 ' +
                (page > 1 ? '<button class="btn btn-default btn-xs" data-wsa="prev">上一页</button> ' : '') +
                (page * 50 < data.total ? '<button class="btn btn-default btn-xs" data-wsa="next">下一页</button>' : '') + '</p>');
        });
    }

    function exportCsv() {
        request('export', params(), function (data) {
            function csv(value) {
                var cell = String(value == null ? '' : value);
                if (/^[=+\-@\t\r\n]/.test(cell)) cell = "'" + cell;
                return '"' + cell.replace(/"/g, '""') + '"';
            }
            var text = [logHeaders].concat(data.rows.map(logRow)).map(function (row) {
                return row.map(csv).join(',');
            }).join('\r\n');
            var url = URL.createObjectURL(new Blob(['\ufeff', text], {type:'text/csv;charset=utf-8'}));
            var a = $('<a>').attr({href: url, download:'website-access.csv'}).appendTo(box);
            a[0].click();
            a.remove();
            setTimeout(function () { URL.revokeObjectURL(url); }, 1000);
        });
    }

    box.html('<form class="ws-access-controls">' +
        '<select name="site" class="bt-input-text mr5"><option value="">全部站点</option></select>' +
        '<select name="days" class="bt-input-text mr5"><option value="1">今天</option><option value="7">最近 7 天</option>' +
        '<option value="30">最近 30 天</option><option value="90">最近 90 天</option></select>' +
        '<label>日期 <input type="date" name="start"></label> 至 <input type="date" name="end"> ' +
        '<button class="btn btn-success btn-sm">查询 / 刷新</button> <label><input type="checkbox" name="auto_refresh"> 每 30 秒刷新汇总</label>' +
        '<div class="mt10"><input class="bt-input-text mr5" name="ip" placeholder="访问 IP" size="14">' +
        '<input class="bt-input-text mr5" name="method" placeholder="GET / POST" size="9">' +
        '<input class="bt-input-text mr5" name="status" placeholder="200 / 4xx" size="9">' +
        '<input class="bt-input-text mr5" name="slow" type="number" min="1" placeholder="最慢阈值 ms" style="width:112px">' +
        '<select class="bt-input-text mr5" name="bot"><option value="">全部客户端</option>' +
        '<option value="1">爬虫</option><option value="0">非爬虫</option></select>' +
        '<input class="bt-input-text" name="keyword" placeholder="路径、来源、客户端"></div></form>' +
        '<div class="mt10"><button class="btn btn-default btn-sm" data-wsa="overview">汇总</button> ' +
        '<button class="btn btn-default btn-sm" data-wsa="logs">访问明细</button> ' +
        '<button class="btn btn-default btn-sm" data-wsa="error">错误日志</button> ' +
        '<button class="btn btn-default btn-sm" data-wsa="export">导出明细 CSV（最多 1 万条）</button> ' +
        '<button class="btn btn-default btn-sm" data-wsa="delete">删除日期范围内的统计明细</button> ' +
        '<button class="btn btn-default btn-sm" data-wsa="clear_raw">清空当前原始日志</button> ' +
        '<button class="btn btn-default btn-sm" data-wsa="enable_static">启用静态资源日志</button></div>' +
        '<div class="ws-access-output mt10"></div>');
    box.off('.wsAccess').on('submit.wsAccess', 'form.ws-access-controls', function (event) {
        event.preventDefault();
        page = 1;
        load();
    }).on('click.wsAccess', '[data-wsa]', function () {
        var action = $(this).data('wsa');
        if (['overview', 'logs', 'error'].indexOf(action) >= 0) { tab = action; page = 1; load(); }
        if (action === 'export') exportCsv();
        if (action === 'enable_static') {
            var site = field('site');
            if (!site) { layer.msg('请选择站点'); return; }
            request(action, {site: site}, function () { layer.msg('静态资源日志已启用'); load(); });
        }
        if (action === 'next' || action === 'prev') { page += action === 'next' ? 1 : -1; load(); }
        if (action === 'delete' || action === 'clear_raw') {
            var args = params();
            if (!args.site) { layer.msg('请选择要操作的站点'); return; }
            if (action === 'delete' && (!args.start || !args.end)) { layer.msg('请选择明确的开始与结束日期'); return; }
            args.confirm = args.site;
            args.kind = tab === 'error' ? 'error' : 'access';
            var warning = action === 'delete' ? '删除 ' + args.start + ' 至 ' + args.end +
                ' 的统计明细？此日期范围将从统计中排除，原始日志仍保留。' :
                '清空当前' + (args.kind === 'error' ? '错误' : '访问') + '原始日志？已建立的统计索引仍保留。';
            layer.confirm('站点 ' + esc(args.site) + '。' + esc(warning), function (i) {
                layer.close(i);
                request(action, args, function (data) {
                    layer.msg(action === 'delete' ? '已删除 ' + data.deleted + ' 条统计明细' : '当前原始日志已清空');
                    page = 1;
                    load();
                });
            });
        }
    });
    var controls = box.find('.ws-access-controls')[0];
    timer = setInterval(function () {
        if (!document.body.contains(controls)) {
            clearInterval(timer);
            return;
        }
        if (tab === 'overview' && !document.hidden && box.find('[name=auto_refresh]').prop('checked')) load();
    }, 30000);
    load();
}
