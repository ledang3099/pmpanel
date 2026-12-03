/* global $, layer, pmEsc, pmResult */
function pmMailServer(root) {
    var body = root.find('.mail-content');
    var state = {};
    var tab = 'overview';
    var render = {};
    var esc = pmEsc;
    var btn = 'class="btn btn-default btn-sm"';
    var primary = 'class="btn btn-success btn-sm"';
    var input = 'class="bt-input-text mr5"';
    var generation = 0;

    function request(action, args, done, ticket) {
        return $.ajax({
            url: '/plugins/mailserver', method: 'POST',
            contentType: 'application/json', dataType: 'json',
            data: JSON.stringify({ action: action, args: args || {} })
        }).done(function (result) {
            if (ticket !== undefined && ticket !== generation) return;
            if (!result.status) { pmResult(result); return; }
            if (done) done(result.data);
        }).fail(function () {
            layer.msg('邮件服务器请求失败', { icon: 2 });
        });
    }

    function update(action, args) {
        request(action, args, function () {
            layer.msg('操作成功', { icon: 1 });
            refresh();
        });
    }

    function table(headers, rows) {
        return '<div class="divtable"><table class="table table-hover"><thead><tr>' +
            headers.map(function (x) { return '<th>' + esc(x) + '</th>'; }).join('') +
            '</tr></thead><tbody>' + (rows.length ? rows.map(function (row) {
                return '<tr>' + row.map(function (x) { return '<td>' + x + '</td>'; }).join('') + '</tr>';
            }).join('') : '<tr><td colspan="' + headers.length + '">暂无记录</td></tr>') + '</tbody></table></div>';
    }

    function value(id) { return body.find('[name="' + id + '"]').val() || ''; }
    function optionList(items) {
        return items.map(function (item) { return '<option value="' + esc(item) + '">' + esc(item) + '</option>'; }).join('');
    }

    render.overview = function () {
        var settings = state.settings;
        var running = state.running;
        body.html('<h4>邮件服务器</h4><p>' +
            (running ? '运行中' : '已停止') + (state.health ? ' · ' + esc(state.health) : '') +
            ' · ' + esc(settings.host || '尚未配置主机名') + '</p><p>' +
            state.domains.length + ' 个域名 · ' + state.accounts.length + ' 个邮箱 · ' +
            Object.keys(state.aliases).length + ' 条转发</p>' +
            '<button type="button" ' + primary + ' data-mail-action="' + (running ? 'stop' : 'start') + '">' +
            (running ? '停止服务' : '启动服务') + '</button> ' +
            '<button type="button" ' + btn + ' data-mail-action="refresh">刷新状态</button>' +
            (state.exists && !running ? ' <button type="button" ' + btn + ' data-mail-action="remove">移除容器</button>' : '') +
            '<p class="mt10">' + (settings.local ? '仅本机监听 · SMTP 2525 · Submission 1465/1587 · IMAP TLS 1993' :
                'SMTP 25 · Submission 465/587 · IMAP TLS 993') + '</p>');
    };

    render.domains = function () {
        body.html('<form data-mail-form="domain"><input ' + input + ' name="domain" required placeholder="example.com"> ' +
            '<button ' + primary + '>添加域名</button></form><div class="mt10">' +
            table(['邮件域名', '操作'], state.domains.map(function (domain) {
                return [esc(domain), ['records', 'diagnostic', 'dkim', 'domain_delete'].map(function (action, i) {
                    return '<button ' + btn + ' data-mail-action="' + action + '" data-domain="' + esc(domain) + '">' +
                        ['DNS 记录', '查询解析', '生成 DKIM', '删除域名'][i] + '</button>';
                }).join(' ')];
            })) + '</div><div class="mail-records mt10"></div>');
    };

    render.accounts = function () {
        body.html('<form data-mail-form="account"><input ' + input + ' name="address" type="email" required placeholder="user@example.com"> ' +
            '<input ' + input + ' name="password" type="password" minlength="12" maxlength="128" required placeholder="邮箱密码" autocomplete="new-password"> ' +
            '<button ' + primary + '>添加邮箱</button></form><div class="mt10">' +
            table(['邮箱地址', '登录状态', '操作'], state.accounts.map(function (item) {
                return [esc(item.address), item.disabled ? '禁用' : '启用',
                    '<button ' + btn + ' data-mail-action="password" data-address="' + esc(item.address) + '">重设密码</button> ' +
                    '<button ' + btn + ' data-mail-action="quota" data-address="' + esc(item.address) + '">配额</button> ' +
                    '<button ' + btn + ' data-mail-action="disable" data-address="' + esc(item.address) + '">禁用登录</button> ' +
                    '<button ' + btn + ' data-mail-action="delete" data-address="' + esc(item.address) + '">删除账号</button>'];
            })) + '</div><h4>本机转发</h4><form data-mail-form="alias">' +
            '<input ' + input + ' name="source" required placeholder="alias@example.com 或 @example.com"> ' +
            '<select class="bt-input-text mr5" name="target" required>' +
            optionList(state.accounts.map(function (x) { return x.address; })) +
            '</select> <button ' + primary + '>保存转发</button></form><div class="mt10">' +
            table(['源地址', '目标邮箱', '操作'], Object.keys(state.aliases).map(function (source) {
                return [esc(source), esc(state.aliases[source]),
                    '<button ' + btn + ' data-mail-action="alias_delete" data-address="' + esc(source) + '">移除</button>'];
            })) + '</div>');
    };

    render.messages = function () {
        body.html('<form data-mail-form="messages"><select class="bt-input-text mr5" name="mailbox">' +
            optionList(state.accounts.map(function (x) { return x.address; })) +
            '</select> <select class="bt-input-text mr5" name="folder"><option value="INBOX">收件箱</option>' +
            '<option value="Sent">已发送</option></select> <button ' + primary + '>查看邮件</button></form>' +
             '<div class="mail-messages mt10"></div><details class="mt10"><summary>写邮件</summary>' +
            '<form data-mail-form="send" class="mt10"><label>发件邮箱 <select name="sender" class="bt-input-text mr5">' +
            optionList(state.accounts.filter(function (x) { return !x.disabled; }).map(function (x) { return x.address; })) +
            '</select></label> <input ' + input + ' name="sender_password" type="password" required autocomplete="current-password" placeholder="邮箱密码"><br>' +
            '<input ' + input + ' name="recipient" type="email" required placeholder="收件邮箱"> ' +
            '<input ' + input + ' name="subject" required maxlength="250" placeholder="主题"><br>' +
            '<textarea name="message_body" required maxlength="10000" rows="5" cols="48" placeholder="正文"></textarea><br>' +
            '<button ' + primary + '>发送邮件</button></form></details>');
    };

    render.delivery = function () {
        body.html('<select class="bt-input-text mr5" name="days"><option value="1">最近 24 小时</option>' +
            '<option value="7">最近 7 天</option></select>' +
            '<input ' + input + ' name="log_query" placeholder="搜索邮箱、队列 ID 或原因"> ' +
            '<button ' + btn + ' data-mail-action="logs">刷新投递统计与日志</button> ' +
            '<button ' + btn + ' data-mail-action="queue">查看队列</button><div class="mail-delivery mt10"></div>');
        showDelivery('logs');
    };

    render.settings = function () {
        body.html('<form data-mail-form="settings"><label>邮件主机名 <input ' + input + ' name="host" required value="' +
            esc(state.settings.host) + '" placeholder="mail.example.com"></label> ' +
            '<label><input type="checkbox" name="local" ' + (state.settings.local !== false ? 'checked' : '') +
            '> 仅本机测试</label> <button ' + primary + '>保存设置</button></form>' +
            '<h4 class="mt10">TLS 证书</h4><p>对外启用前请保存受信任的证书链和对应私钥。</p>' +
            '<form data-mail-form="tls"><label>证书链<br><textarea name="certificate" rows="4" cols="48" required></textarea></label><br>' +
            '<label>私钥<br><textarea name="key" rows="4" cols="48" required autocomplete="off"></textarea></label><br>' +
            '<button ' + primary + '>保存证书</button></form>');
    };

    function refresh() {
        var ticket = ++generation;
        body.text('正在加载…');
        request('overview', {}, function (data) {
            state = data;
            render[tab]();
        }, ticket);
    }

    function showMessages(page) {
        var mailbox = value('mailbox');
        if (!mailbox) return;
        request('messages', { address: mailbox, folder: value('folder'), page: page }, function (data) {
            var controls = '<p class="mt10">共 ' + data.total + ' 封 · 第 ' + data.page + ' 页 ';
            if (data.page > 1) controls += '<button ' + btn + ' data-mail-page="' + (data.page - 1) + '">上一页</button> ';
            if (data.page * 30 < data.total && data.page < 500) controls += '<button ' + btn + ' data-mail-page="' + (data.page + 1) + '">下一页</button>';
            body.find('.mail-messages').html(table(['时间', '发件人', '收件人', '主题'], data.rows.map(function (row) {
                return [esc(new Date(row.time * 1000).toLocaleString()), esc(row.from), esc(row.to),
                    '<button ' + btn + ' data-mail-message="' + esc(row.id) + '">' + esc(row.subject || '无主题') + '</button>'];
            })) + controls + '</p>');
        }, generation);
    }

    function showDelivery(action) {
        if (!state.exists) {
            body.find('.mail-delivery').text('启动邮件服务后即可查看投递数据。');
            return;
        }
        request(action, action === 'logs' ? {days: value('days'), query: value('log_query')} : {}, function (data) {
            var target = body.find('.mail-delivery');
            if (action === 'queue') {
                target.html(table(['队列 ID', '状态', '发件人', '收件人 / 原因'], data.map(function (row) {
                    return [row.queue_id, row.queue_name, row.sender,
                        (row.recipients || []).map(function (r) { return r.address + (r.delay_reason ? ' · ' + r.delay_reason : ''); }).join('；')
                    ].map(esc);
                })));
                return;
            }
            var statuses = ['local', 'remote', 'deferred', 'bounced', 'expired'];
            function stats(label, counts) {
                return [esc(label)].concat(statuses.map(function (key) { return counts[key] || 0; }));
            }
            var rows = [stats('合计', data.counts)];
            Object.keys(data.daily).sort().reverse().forEach(function (day) {
                rows.push(stats(day, data.daily[day]));
            });
            target.html('<p>最多统计最近 10,000 条日志，按投递尝试计数。对端接受表示对方 SMTP 响应成功。</p>' +
                table(['日期（UTC）', '本机投递', '对端接受', '延迟', '退信', '过期'], rows) +
                '<pre class="mt10" style="max-height:340px;overflow:auto;"></pre>');
            target.find('pre').text(data.events.join('\n'));
        }, generation);
    }

    root.on('click', '[data-mail-tab]', function () {
        root.find('[data-mail-tab]').removeClass('bgw');
        $(this).addClass('bgw');
        tab = $(this).data('mail-tab');
        refresh();
    }).on('submit', '[data-mail-form]', function (event) {
        event.preventDefault();
        var form = $(this).data('mail-form');
        if (form === 'domain') update('domain_add', { domain: value('domain') });
        if (form === 'account') update('account', { operation: 'add', address: value('address'), password: value('password') });
        if (form === 'alias') update('alias', { source: value('source'), target: value('target') });
        if (form === 'messages') showMessages(1);
        if (form === 'send') {
            var sendForm = $(this);
            var submit = sendForm.find('button').prop('disabled', true);
            request('send', { sender: value('sender'), recipient: value('recipient'), password: value('sender_password'),
                subject: value('subject'), body: value('message_body') }, function (data) {
                sendForm[0].reset();
                layer.msg(data.saved ? '已提交投递，副本已保存' : '已提交投递，未能保存到已发送文件夹');
            }).always(function () {
                submit.prop('disabled', false);
            });
        }
        if (form === 'settings') update('configure', { host: value('host'), local: body.find('[name="local"]').prop('checked') ? '1' : '0' });
        if (form === 'tls') update('tls', { certificate: value('certificate'), key: value('key') });
    }).on('click', '[data-mail-page]', function () {
        showMessages($(this).data('mail-page'));
    }).on('click', '[data-mail-message]', function () {
        request('messages', { address: value('mailbox'), folder: value('folder'), id: $(this).attr('data-mail-message') }, function (data) {
            var content = '<pre style="padding:14px;white-space:pre-wrap">' + esc(data.body) + '</pre>';
            layer.open({ type: 1, title: esc(data.subject || '无主题'), area: ['540px', '380px'], content: content });
        }, generation);
    }).on('click', '[data-mail-action]', function () {
        var action = $(this).data('mail-action');
        var address = $(this).attr('data-address');
        var domain = $(this).attr('data-domain');
        if (action === 'refresh') refresh();
        if (action === 'start' || action === 'stop') update(action);
        if (action === 'remove') layer.confirm('移除容器并保留邮件与配置？', function (i) { layer.close(i); update(action); });
        if (action === 'logs' || action === 'queue') showDelivery(action);
        if (action === 'records' || action === 'diagnostic' || action === 'dkim') {
            request(action, { domain: domain }, function (data) {
                body.find('.mail-records').html(table(['记录名', '类型', '值'], data.map(function (row) { return row.map(esc); })));
            }, generation);
        }
        if (action === 'quota') {
            request('quota', { address: address }, function (data) {
                var used = (Number(data.used) / 1024).toFixed(1);
                var limit = data.limit === '-' ? '不限' : (Number(data.limit) / 1024).toFixed(1) + ' MiB';
                layer.prompt({ title: '已用 ' + used + ' MiB · 当前 ' + limit + ' · 输入新配额（MiB，0 为不限）', maxlength: 7 }, function (size, i) {
                    layer.close(i);
                    update('quota', { address: address, limit: size });
                });
            }, generation);
        }
        if (action === 'password') {
            layer.prompt({ title: '设置新邮箱密码', formType: 1, maxlength: 128 }, function (password, i) {
                layer.close(i);
                update('account', { operation: action, address: address, password: password });
            });
        }
        if (action === 'disable' || action === 'delete') {
            layer.confirm(action === 'delete' ? '删除账号并保留磁盘上的历史邮件？' : '禁用此邮箱登录？', function (i) {
                layer.close(i);
                update('account', { operation: action, address: address });
            });
        }
        if (action === 'domain_delete') {
            layer.confirm('删除此域名的管理记录？', function (i) {
                layer.close(i);
                update('domain_delete', { domain: domain });
            });
        }
        if (action === 'alias_delete') update('alias', { operation: 'delete', source: address });
    });
    refresh();
}
