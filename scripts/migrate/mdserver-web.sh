#!/bin/bash
# ---------------------------------------------------------------------------------
# PM-Linux面板: 把服务器上的 mdserver-web 原地换成 pmpanel
# ---------------------------------------------------------------------------------
# Licensed under the Apache License 2.0. See LICENSE and NOTICE.
# ---------------------------------------------------------------------------------
#
# 用法(root):
#   curl -fsSL https://raw.githubusercontent.com/ledang3099/pmpanel/master/scripts/migrate/mdserver-web.sh -o migrate.sh
#   bash migrate.sh --dry-run     # 只检查, 列出将要迁移的内容
#   bash migrate.sh               # 正式迁移(会再次确认)
#   bash migrate.sh --yes         # 不询问
#
# 做什么:
#   - /www/server 下已安装的软件(OpenResty、PHP、MySQL 等)、网站文件、数据库数据原地保留, 不卸载不重装,
#     网站和数据库服务全程不停。
#   - 面板数据(站点、域名、计划任务、防火墙记录、设置)从旧面板库迁入 pmpanel; 0.17.x 的旧库会先转换。
#   - 旧面板目录中的代码一律不复制, 计划任务脚本、插件下发的 lua 由 pmpanel 重新生成;
#     清空旧 API 密钥和临时登录, 重置管理员密码, 报告可疑的驻留项。
#   - 成功后删除 /www/server/mdserver-web 及 mw 命令/服务; 失败则自动回滚到 mdserver-web。
#   - 备份: /www/backup/panel_migrate/<时间>/

PATH=/bin:/sbin:/usr/bin:/usr/sbin:/usr/local/bin:/usr/local/sbin
export PATH LANG=en_US.UTF-8

OLD=/www/server/mdserver-web
NEW=/www/server/pmpanel
STAMP=$(date +%Y%m%d_%H%M%S)
BACKUP=/www/backup/panel_migrate/${STAMP}
LOG=/var/log/pm-migrate.log
REPO_TARBALL=${PM_TARBALL:-https://github.com/ledang3099/pmpanel/archive/refs/heads/master.tar.gz}

DRY_RUN=0
ASSUME_YES=0
for arg in "$@"; do
    case "$arg" in
        --dry-run) DRY_RUN=1 ;;
        --yes|-y) ASSUME_YES=1 ;;
        -h|--help) sed -n 2,22p "$0"; exit 0 ;;
        *) echo "未知参数: $arg"; exit 2 ;;
    esac
done

STAGE=init
NEW_CREATED=0
MW_STOPPED=0
SERVICES_TOUCHED=0

say()  { echo -e "\033[32m==>\033[0m $*" | tee -a "$LOG"; }
warn() { echo -e "\033[33m[!]\033[0m $*" | tee -a "$LOG"; }
die()  { echo -e "\033[31m[x]\033[0m $*" | tee -a "$LOG"; exit 1; }

SELF_DIR=$(cd "$(dirname "$0")" 2>/dev/null && pwd)
cd / || exit 1
[ "$(id -u)" = "0" ] || die "请用 root 运行"
[ "$(uname)" = "Linux" ] || die "只支持 Linux"
touch "$LOG" && chmod 600 "$LOG"
echo "---- $(date) migrate start ----" >> "$LOG"

# mw_to_pm.py: 迁移前用新代码包里的版本(下载后), 预检阶段用脚本同目录的版本
HELPER=""
RB_HELPER=""
find_helper() {
    local self_dir="$SELF_DIR"
    if [ -f "$NEW/scripts/migrate/mw_to_pm.py" ]; then
        HELPER="$NEW/scripts/migrate/mw_to_pm.py"
    elif [ -n "$self_dir" ] && [ -f "$self_dir/mw_to_pm.py" ]; then
        HELPER="$self_dir/mw_to_pm.py"
    fi
}

detect_os() {
    # 按 /etc/os-release 的 ID 精确识别(Ubuntu 的 ID_LIKE=debian, 不能整文件匹配 "Debian")
    local id="" like=""
    if [ -f /etc/os-release ]; then
        id=$(. /etc/os-release && echo "${ID}" | tr 'A-Z' 'a-z')
        like=$(. /etc/os-release && echo "${ID_LIKE}" | tr 'A-Z' 'a-z' | awk '{print $1}')
    fi
    os_from_id "$id" || os_from_id "$like" || OSNAME=unknow
}

os_from_id() {
    case "$1" in
        debian) OSNAME=debian ;;
        # Ubuntu 有意使用 debian.sh: 与 scripts/install.sh 一致, 至今 Ubuntu 安装实际都走 debian.sh,
        # 它按 VERSION_ID 选择新旧包名(24.04 的 libaio1t64、ntpsec-ntpdate); ubuntu.sh 自 1.0.0 起未维护
        ubuntu) OSNAME=debian ;;
        centos|rhel|rocky|almalinux|fedora|anolis|ol|opencloudos|tencentos) OSNAME=rhel ;;
        amzn) OSNAME=amazon ;;
        opensuse*|sles|suse) OSNAME=opensuse ;;
        openeuler|euleros) OSNAME=euler ;;
        alpine) OSNAME=alpine ;;
        *) return 1 ;;
    esac
    return 0
}

stop_mw() {
    MW_STOPPED=1
    say "停止 mdserver-web 面板(网站和数据库服务不受影响)"
    for f in /etc/init.d/mw /etc/rc.d/init.d/mw "$OLD/scripts/init.d/mw"; do
        [ -f "$f" ] && bash "$f" stop >> "$LOG" 2>&1 && break
    done
    command -v systemctl >/dev/null 2>&1 && systemctl stop mw mw-task >> "$LOG" 2>&1
    command -v update-rc.d >/dev/null 2>&1 && update-rc.d -f mw remove >> "$LOG" 2>&1
    command -v chkconfig >/dev/null 2>&1 && chkconfig --del mw >> "$LOG" 2>&1
    command -v systemctl >/dev/null 2>&1 && systemctl disable mw mw-task >> "$LOG" 2>&1
    # 只结束旧面板自身的进程(gunicorn、panel_task.py)。supervisord、system_safe 等插件守护进程
    # 也运行在旧面板的 venv 上, 先保持运行, 等路径换到 pmpanel 后再按清单重启
    local pid i
    [ -s "$RB_HELPER" ] || die "迁移工具丢失: $RB_HELPER"
    for i in 1 2 3; do
        for pid in $(python3 -I "$RB_HELPER" panelpids --old "$OLD" 2>> "$LOG"); do
            [ "$pid" = "$$" ] || [ "$pid" = "$PPID" ] && continue
            kill $([ $i = 3 ] && echo -9) "$pid" 2>/dev/null
        done
        sleep 2
    done
}

# 按迁移前记录的清单重启插件守护进程(迁移中: 换到 pmpanel 的 venv; 回滚: 回到旧 venv)
restart_services() {
    [ -f "$BACKUP/services.json" ] || return 0
    [ -s "$RB_HELPER" ] || { warn "迁移工具丢失, 无法重启插件服务: $RB_HELPER"; return 1; }
    python3 -I "$RB_HELPER" restart-services --file "$BACKUP/services.json" > "$BACKUP/restart_services.json" 2>> "$LOG"
    local rc=$?
    cat "$BACKUP/restart_services.json" >> "$LOG"
    return $rc
}

nginx_check_reload() {
    local ngx=/www/server/openresty/nginx/sbin/nginx conf=/www/server/openresty/nginx/conf/nginx.conf
    [ -x "$ngx" ] || return 0
    if $ngx -t -c $conf >> "$LOG" 2>&1; then
        $ngx -s reload -c $conf >> "$LOG" 2>&1
        return 0
    fi
    return 1
}

start_mw() {
    command -v update-rc.d >/dev/null 2>&1 && update-rc.d -f mw defaults >> "$LOG" 2>&1
    command -v chkconfig >/dev/null 2>&1 && chkconfig --add mw >> "$LOG" 2>&1
    for f in /etc/init.d/mw /etc/rc.d/init.d/mw "$OLD/scripts/init.d/mw"; do
        [ -f "$f" ] && bash "$f" start >> "$LOG" 2>&1 && return 0
    done
    [ -f "$OLD/cli.sh" ] && (cd "$OLD" && bash cli.sh start >> "$LOG" 2>&1)
}

rollback() {
    local code=$?
    [ "$STAGE" = "done" ] && return
    [ "$STAGE" = "preflight" ] || [ "$STAGE" = "init" ] && { warn "未做任何修改。日志: $LOG"; return; }
    [ "$STAGE" = "cleanup" ] && { warn "清理阶段出错, 迁移本身已完成, 请查看 $LOG"; return; }
    warn "迁移在阶段 [$STAGE] 失败(退出码 $code), 开始回滚 ..."
    if [ -f /etc/init.d/pm ] || [ -f /etc/rc.d/init.d/pm ]; then
        for f in /etc/init.d/pm /etc/rc.d/init.d/pm; do [ -f "$f" ] && bash "$f" stop >> "$LOG" 2>&1; done
    fi
    command -v update-rc.d >/dev/null 2>&1 && update-rc.d -f pm remove >> "$LOG" 2>&1
    command -v chkconfig >/dev/null 2>&1 && chkconfig --del pm >> "$LOG" 2>&1
    rm -f /etc/init.d/pm /etc/rc.d/init.d/pm /usr/bin/pm
    if [ -s "$RB_HELPER" ] && [ -f "$BACKUP/manifest.json" ]; then
        python3 -I "$RB_HELPER" restore --backup "$BACKUP" >> "$LOG" 2>&1 || warn "部分文件还原失败, 原件在 $BACKUP/files"
    fi
    if [ -s "$RB_HELPER" ] && [ "$SERVICES_TOUCHED" = "1" ]; then
        restart_services || warn "部分插件服务未能重新启动, 详见 $BACKUP/restart_services.json"
    fi
    if ! nginx_check_reload; then
        warn "OpenResty 配置检查未通过(网站仍按旧配置运行, 但重启 OpenResty 会失败)。请执行:"
        warn "  /www/server/openresty/nginx/sbin/nginx -t -c /www/server/openresty/nginx/conf/nginx.conf"
        warn "  并把输出和 $LOG 发给维护者"
    fi
    if [ "$NEW_CREATED" = "1" ] && [ -d "$NEW" ]; then
        rm -rf "$NEW"
    fi
    if [ "$MW_STOPPED" = "1" ] && [ -d "$OLD" ]; then
        say "重新启动 mdserver-web"
        start_mw || { warn "无法重新启动 mdserver-web, 请查看日志: $LOG"; return; }
    fi
    warn "已回滚, mdserver-web 保持原样。日志: $LOG"
}
trap rollback EXIT

# 测试用: PM_MIGRATE_TEST_FAIL=<阶段名> 在该阶段结束时模拟失败, 用于验证回滚
failpoint() {
    [ -n "$PM_MIGRATE_TEST_FAIL" ] && [ "$PM_MIGRATE_TEST_FAIL" = "$STAGE" ] && die "测试: 在 $STAGE 阶段模拟失败"
    return 0
}

# ------------------------------------------------------------------ 1. 预检
STAGE=preflight
[ -d "$OLD" ] || die "没有找到 $OLD, 这台服务器似乎没有安装 mdserver-web"
[ -e "$NEW" ] && die "$NEW 已存在。如果之前的迁移中断过, 请先确认 pmpanel 是否在用, 再手动移走该目录"
command -v python3 >/dev/null 2>&1 || die "需要 python3"
command -v curl >/dev/null 2>&1 || die "需要 curl"

find_helper
if [ -z "$HELPER" ]; then
    # 单独下载 migrate.sh 运行时, 取同仓库的 helper 用于预检
    mkdir -p "$BACKUP" && chmod 700 "$BACKUP"
    curl -fsSL "${PM_HELPER_URL:-${HTTP_PREFIX}https://raw.githubusercontent.com/ledang3099/pmpanel/master/scripts/migrate/mw_to_pm.py}" \
        -o "$BACKUP/mw_to_pm.py" || die "下载迁移工具失败"
    HELPER="$BACKUP/mw_to_pm.py"
fi

mkdir -p "$BACKUP" && chmod 700 "$BACKUP"
python3 -I "$HELPER" inspect --old "$OLD" > "$BACKUP/inspect.json" 2>> "$LOG" || die "检查旧面板失败, 详见 $LOG"
python3 -I - "$BACKUP/inspect.json" <<'EOF'
import json, sys
d = json.load(open(sys.argv[1]))
print('  旧面板数据库: %s (%s)' % (d['db'], '新版 panel.db' if d['layout'] == 'new' else ('0.17.x 旧版 default.db' if d['layout'] == 'old' else '未识别')))
print('  数据库完整: %s' % ('是' if d['db_ok'] else '否'))
c = d.get('counts', {})
print('  站点 %s 个, 域名 %s 个, 计划任务 %s 个' % (c.get('sites', 0), c.get('domain', 0), c.get('crontab', 0)))
for k, v in d.get('plugin_dbs', {}).items():
    print('  %s 记录: %s' % (k, v))
soft = ', '.join(s['name'] + ('(' + ','.join(s['versions']) + ')' if 'versions' in s else (' ' + s['version'] if s.get('version') else '')) for s in d.get('software', []))
print('  已安装软件(原地保留): ' + (soft or '无'))
print('  面板目录外写有旧路径的文件: %d 个' % len(d.get('old_path_files', [])))
for p in d.get('old_path_files', [])[:30]:
    print('    ' + p)
if not d['db_ok']:
    sys.exit(3)
EOF
[ $? -eq 0 ] || die "旧面板数据库无法读取, 停止迁移"

avail=$(df -Pm /www | awk 'NR==2{print $4}')
need=$(du -sm --exclude=bin --exclude=lib --exclude=lib64 --exclude=include "$OLD" 2>/dev/null | awk '{print $1+600}')
[ -n "$avail" ] && [ -n "$need" ] && [ "$avail" -lt "$need" ] && die "/www 剩余空间 ${avail}MB, 至少需要 ${need}MB"

if [ "$DRY_RUN" = "1" ]; then
    echo
    say "预检完成(--dry-run, 未做任何修改)。正式迁移请去掉 --dry-run 重新运行。"
    STAGE=done
    exit 0
fi

echo
warn "即将把 mdserver-web 换成 pmpanel: 面板会停止几分钟, 网站和数据库不受影响。"
warn "迁移完成后会删除 $OLD(先打包备份到 $BACKUP), 管理员密码会重置。"
if [ "$ASSUME_YES" != "1" ]; then
    read -r -p "确认继续? 输入 yes: " answer < /dev/tty
    [ "$answer" = "yes" ] || { STAGE=done; die "已取消"; }
fi

# 回滚时 /www/server/pmpanel 会被删除, 用备份目录里的 helper 副本
# (单独下载 migrate.sh 运行时, helper 本来就下载在备份目录里, 不能再复制到自身)
if [ "$HELPER" != "$BACKUP/mw_to_pm.py" ]; then
    cp "$HELPER" "$BACKUP/mw_to_pm.py" || die "复制迁移工具到 $BACKUP 失败"
fi
RB_HELPER="$BACKUP/mw_to_pm.py"
[ -s "$RB_HELPER" ] || die "迁移工具 $RB_HELPER 不存在"
python3 -I "$RB_HELPER" services --out "$BACKUP/services.json" >> "$LOG" 2>&1 || die "检查插件服务失败"

# ------------------------------------------------------------------ 2. 停止 mw
STAGE=stop_mw
stop_mw

# ------------------------------------------------------------------ 3. 备份
STAGE=backup
archive="$BACKUP/mdserver-web.tar.gz"
say "备份旧面板到 $archive"
if ! tar --exclude="./bin" --exclude="./lib" --exclude="./lib64" --exclude="./include" --exclude="./logs" \
    -czf "$archive.partial" -C "$OLD" . >> "$LOG" 2>&1 ||
    ! mv "$archive.partial" "$archive" >> "$LOG" 2>&1; then
    rm -f "$archive.partial"
    die "备份失败"
fi
for f in /var/spool/cron/crontabs/root /var/spool/cron/root; do
    [ -f "$f" ] && cp -a "$f" "$BACKUP/crontab.root"
done
[ -d /www/server/cron ] && tar -czf "$BACKUP/cron.tar.gz" -C /www/server cron >> "$LOG" 2>&1

# ------------------------------------------------------------------ 4. 部署 pmpanel 代码
STAGE=download
say "下载 pmpanel"
if [ -n "$PM_SRC_DIR" ] && [ -d "$PM_SRC_DIR" ]; then
    # 测试用: 使用本地源码目录
    mkdir -p "$NEW" && NEW_CREATED=1
    tar -C "$PM_SRC_DIR" --exclude=.git -cf - . | tar -C "$NEW" -xf -
else
    tmp=$(mktemp -d)
    curl -fsSL "${HTTP_PREFIX}${REPO_TARBALL}" -o "$tmp/pm.tar.gz" || die "下载 pmpanel 失败"
    tar -xzf "$tmp/pm.tar.gz" -C "$tmp" || die "解压失败"
    src=$(find "$tmp" -mindepth 1 -maxdepth 1 -type d | head -1)
    [ -f "$src/web/app.py" ] || die "下载的代码包不完整"
    mv "$src" "$NEW" && NEW_CREATED=1
    rm -rf "$tmp"
fi
find_helper

failpoint

# ------------------------------------------------------------------ 5. 迁移数据
STAGE=convert
say "迁移面板数据"
python3 -I "$HELPER" convert --old "$OLD" --new "$NEW" > "$BACKUP/convert.json" 2>> "$LOG" || die "数据转换失败, 详见 $LOG"

# ------------------------------------------------------------------ 6. 安装运行环境并启动
STAGE=install
detect_os
say "安装 pmpanel 运行环境($OSNAME), 需要几分钟"
[ -f "$NEW/scripts/install/${OSNAME}.sh" ] || die "不支持的系统: $OSNAME"
(cd "$NEW" && bash "scripts/install/${OSNAME}.sh") >> "$LOG" 2>&1 || die "安装运行环境失败"
[ -f "$NEW/bin/activate" ] || die "Python 环境创建失败"

(cd "$NEW" && bash cli.sh start) >> "$LOG" 2>&1
n=0
while [ ! -f /etc/rc.d/init.d/pm ] && [ ! -f /etc/init.d/pm ]; do
    sleep 1; n=$((n+1)); [ $n -gt 30 ] && die "pmpanel 启动失败"
done
PMINIT=/etc/init.d/pm; [ -f /etc/rc.d/init.d/pm ] && PMINIT=/etc/rc.d/init.d/pm
(cd "$NEW" && bash $PMINIT stop && bash $PMINIT start) >> "$LOG" 2>&1
[ -e /usr/bin/pm ] || ln -s $PMINIT /usr/bin/pm

# ------------------------------------------------------------------ 7. 修正面板目录外的旧路径
STAGE=fixfiles
say "修正写有旧面板路径的系统文件"
python3 -I "$HELPER" fixfiles --backup "$BACKUP" > "$BACKUP/fixfiles.json" 2>> "$LOG" || die "修正文件失败"
say "重启使用面板环境的插件服务(supervisor 等)"
SERVICES_TOUCHED=1
restart_services || die "插件服务重启失败, 详见 $BACKUP/restart_services.json"

# ------------------------------------------------------------------ 8. 重建计划任务、插件 lua、重置密码
STAGE=post
say "重新生成计划任务和插件脚本, 重置管理员密码"
(cd "$NEW" && "$NEW/bin/python3" "$HELPER" post --backup "$BACKUP" --new "$NEW") > "$BACKUP/post.json" 2>> "$LOG"
prc=$?
cat "$BACKUP/post.json" >> "$LOG"
[ $prc -eq 2 ] && die "插件脚本重建后 OpenResty 配置检查未通过, 详见 $BACKUP/post.json"
[ $prc -ne 0 ] && warn "部分后续步骤有错误, 详见 $BACKUP/post.json"
nginx_check_reload || die "OpenResty 配置检查未通过"
(cd "$NEW" && bash $PMINIT restart) >> "$LOG" 2>&1

failpoint

# ------------------------------------------------------------------ 9. 验证
STAGE=verify
say "验证"
sleep 3
python3 -I "$HELPER" verify --new "$NEW" --expect "$BACKUP/inspect.json" > "$BACKUP/verify.json" 2>> "$LOG"
vcode=$?
python3 -I - "$BACKUP/verify.json" <<'EOF' | tee -a "$LOG"
import json, sys
d = json.load(open(sys.argv[1]))
for k, v in d['checks'].items():
    print('  [%s] %s %s' % ('OK' if v['ok'] else '失败', k, v['detail'] if not v['ok'] else ''))
EOF
[ $vcode -eq 0 ] || die "验证未通过"

# ------------------------------------------------------------------ 10. 删除 mdserver-web
STAGE=cleanup
say "删除 mdserver-web"
rm -f /etc/init.d/mw /etc/rc.d/init.d/mw /usr/bin/mw
for d in /etc/systemd/system /lib/systemd/system /usr/lib/systemd/system; do
    rm -f "$d/mw.service" "$d/mw-task.service"
done
command -v systemctl >/dev/null 2>&1 && systemctl daemon-reload >> "$LOG" 2>&1
rm -rf "$OLD"
STAGE=done

echo
say "迁移完成"
python3 -I - "$BACKUP/post.json" "$BACKUP/convert.json" <<'EOF'
import json, sys
try:
    p = json.load(open(sys.argv[1]))
except Exception:
    p = {}
c = json.load(open(sys.argv[2]))
if p.get('two_step'):
    print('  两步验证: ' + p['two_step'])
w = p.get('webssh_hosts', {})
if w.get('failed'):
    print('  需要在 WebSSH 中重新填写的主机: ' + ', '.join(w['failed']))
s = c.get('sanitize', {})
if s.get('app_keys_removed'):
    print('  已作废旧面板 API 密钥 %d 个' % s['app_keys_removed'])
if p.get('shell_tasks_to_review'):
    print('  请在"计划任务"中核对以下 Shell 任务的内容:')
    for t in p['shell_tasks_to_review']:
        print('    #%s %s' % (t['id'], t['name']))
if p.get('crontab_lines_to_review'):
    print('  root 的 crontab 中有不是面板创建的任务, 请确认是否需要:')
    for l in p['crontab_lines_to_review']:
        print('    ' + l)
per = p.get('persistence', {})
for k, label in (('ld_so_preload', '/etc/ld.so.preload 有内容'), ('rc_local', '/etc/rc.local 有启动命令'),
                 ('suspicious_services', '可疑的服务文件'), ('setuid_under_www', '/www 下的 setuid 文件'),
                 ('processes_from_old_panel', '仍在运行的旧面板进程')):
    if per.get(k):
        print('  [检查] %s: %s' % (label, per[k]))
keys = per.get('authorized_keys', {})
for f, items in keys.items():
    print('  [检查] %s 中有 %d 个 SSH 公钥: %s' % (f, len(items), ', '.join(items)))
EOF
echo
bash $PMINIT default 2>/dev/null | tee -a "$LOG"
echo
echo "  管理员密码已重置, 新密码见上方; 旧面板备份: $BACKUP"
echo "  建议: 登录后检查网站、数据库、计划任务; 核对上面列出的 [检查] 项。"
