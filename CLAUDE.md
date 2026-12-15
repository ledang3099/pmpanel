# pmpanel 项目说明(给 Claude Code 的上下文)

pmpanel 是基于 mdserver-web 二次开发的 Linux 服务器管理面板(Apache-2.0, 保留 LICENSE 与 NOTICE)。
当前版本 1.2.9(`web/version.py`)。

## 仓库与协作规则

- 只在 `ledang3099/pmpanel` 开发和推送; 旧仓库 pmserver-web 已删除, 不再使用。
- 维护者希望先在本地(`~/Desktop/panle`)开发测试, 确认后再推送。
- 另一位协作者 paomo2(Codex)通过 PR 提交插件更新。流程: 先审核, 等维护者说"提交完了"再合并;
  合并前确认 master 上的安全修复没有被冲掉, 合并后跑回归测试再推送。
- 提交作者信息不要带个人邮箱或主机名(使用 `noreply@users.noreply.github.com` 一类的地址)。
- 不要把开发者个人信息写进代码。

## 命名

- 系统命令 `pm`(原 `mw`), 安装目录 `/www/server/pmpanel`。
- 侧边栏: 首页、网站、数据库、监控、防火墙、安全、文件、日志、终端、计划任务、应用市场(原"软件管理")、面板设置。

## 代码结构(新增/重写的部分)

| 功能 | 后端 | 前端 |
| --- | --- | --- |
| 安全: 防火墙、SSH 管理、SSH 登录日志、系统账号 | `web/utils/ssh_manage.py`, `web/utils/sys_user.py`, `web/utils/firewall.py`, 路由 `web/admin/firewall/` | `web/templates/default/firewall.html`, `web/static/app/security.js` |
| 数据库: MySQL/MariaDB、PgSQL、MongoDB、Redis | `web/utils/database.py`(调用数据库插件, 白名单+参数校验), `web/utils/redis_manage.py`, 路由 `web/admin/database/` | `database.html`, `database.js` |
| 日志中心 | `web/utils/log_center.py`, 路由 `web/admin/logs/` | `logs.html`, `logs.js` |
| 终端(本机 pty, 多标签) | `web/utils/ssh/pty_terminal.py`, Socket.IO 事件在 `web/admin/__init__.py`, 路由 `web/admin/terminal/` | `terminal.html`, `terminal.js` |
| 全局文件编辑器(非模态、多标签、跨页面保留) | `/files/get_body`, `/files/save_body` | `web/static/app/pm-editor.js`, `onlineEditFile()` 在 `public.js` |
| 面板在线更新 | `web/utils/system/update.py`, 覆盖脚本 `scripts/update/apply_release.py` | `index.js` |
| 防火墙栏目(网站防火墙, OpenResty Lua 引擎; 规则/CC/地区/端口/日志/木马查杀/告警/自学习/备份) | `web/utils/waf/`(标准库, 面板钩子在 `panel_hooks.py`), 引擎 `web/misc/waf/engine.lua`, 路由 `web/admin/waf/`, 后台 `panel_task.py` 的 `wafTask()`, 文档 `docs/waf.md` | `waf.html`, `waf.js` |
| ModSecurity + OWASP CRS 防火墙插件 | `plugins/modsecurity/` | 同目录 |
| 从 mdserver-web 原地迁移(只迁数据, 不复制旧代码; 失败回滚) | `scripts/migrate/mw_to_pm.py`(inspect/convert/fixfiles/post/verify/restore) | `scripts/migrate/mdserver-web.sh` |
| 新页面公共样式与工具 | — | `pm-theme.css` 末尾的 `pm-*` 组件, `web/static/app/pm-ui.js` |

## 安全约定(已多次修过同类漏洞, 新代码请保持)

- 执行命令用参数列表(`subprocess.run([...])`), 不拼接 shell 字符串; 密码通过 stdin 传入。
- 文件只通过"名称 -> 路径"白名单定位, 或 `realpath` 后检查必须在允许的目录内; 拒绝符号链接。
- 插件函数的参数要逐项校验后再拼进 SQL/命令; 数据库插件里的 `getArgs()` 协议很脆弱,
  新代码通过 `Database.call()` 以 `key:value` 参数列表调用插件。
- 前端输出一律转义(`pmEsc` / `htmlAttrEscape` / `jsAttrEscape`)。
- 会修改状态的接口用 POST(面板对 POST 做 Origin 校验)。

## 运行方式注意

- gunicorn 必须是 1 个 worker(`web/setting.py`): Socket.IO 线程模式下多进程会出现 "Invalid session",
  终端和 WebSSH 都依赖它。线程数 32, 不按请求数重启进程。
- 终端页 Socket.IO 使用长轮询; 输入需合并发送(否则超过 engine.io 单包上限会丢字)。
- 插件回调模块会按文件修改时间自动重新加载(`web/utils/plugin.py`)。
- 后台任务(插件安装/更新等)由 `panel_task.py` 通过 `web/utils/task_runner.py` 执行: 整串命令的输出都写进进度日志,
  失败追加"任务执行失败(退出码 N)"。不要再用 `命令 > 日志` 拼接(重定向只作用于最后一个 && 命令, 1.2.9 因此进度空白)。
- MySQL/MariaDB 的导入与备份统一走 `web/utils/mysql_import.py`: 边解压边导入、不带 -f、失败即报错;
  备份先写临时文件, mysqldump 正常结束才改名, 客户端 max_allowed_packet 1G(5.7 的 mysqldump 默认 24M 会在大行处中断)。
  MySQL 8.0 的 information_schema 大小有 24 小时缓存, 导入后要 ANALYZE TABLE 才显示准确大小。
- MySQL 插件入口 `plugins/mysql/install.sh`: 卸载不删除 `/www/server/mysql`(保护数据); 安装时目录已存在且不是同版本完整安装就报错退出,
  从不自动删除(datadir 可能不在默认 data 下)。版本脚本只清理自己本次创建失败的目录。
- 恢复单个库前不要 RESET MASTER(会清空整个实例的 binlog/GTID); 手动备份 `setDbBackup` 按备份脚本退出码返回结果。
- 应用市场「更新」: 安装/更新任务成功后由 `web/utils/plugin_revision.py` 在 `data/plugin_revision/` 记录插件部署文件的指纹
  (install.sh、对应 versions/<版本>/、模板等 + info.json 中该版本的上游发行版; 不含面板实时读取的 .py、index.html、js/)。
  指纹变化即显示"有更新"; `/plugins/update` 不卸载, 插件支持 upgrade 的走 `install.sh upgrade`, 否则原地重新执行 `install.sh install`。
  旧安装没有记录, 首次显示时以当前指纹为基线。
- root 的 crontab 只能通过 `web/utils/root_crontab.py`(系统 `crontab` 命令)读写, 不要直接改 `/var/spool/cron/...`:
  Debian/Ubuntu 的 cron 不会发现原地改写的文件, RHEL 系 cronie 读的是 `/var/spool/cron/root`。
  面板启动时会把旧版本写进"cron 不读的文件"里的任务并入生效的 crontab 并重装一次。

## 测试

- 单元测试: `python3 -m unittest discover -s tests`(只依赖标准库, CI 也运行这些)。
- CI: `.github/workflows/ci.yml` 做 Shell/Python/JSON/JS 语法检查和单元测试。
- 很多功能(SSH、系统账号、ufw、pty 终端、OpenResty)只能在 Linux 上验证; macOS 上请用 Ubuntu 24.04 /
  Debian 12 的容器或虚拟机测试, 面板装在 `/www/server/pmpanel`。

## 发布新版本

1. 版本规则: 每次大更新修订号 +1(1.2.0 -> 1.2.1 -> 1.2.2), 修改 `web/version.py` 的 `APP_SMALL_VERSION` 并推送。
2. 在 GitHub 新建 Release: 标签名与标题都写成版本号(如 `1.2.0`, 不带 v, 不勾选 pre-release),
   说明里写更新内容。面板右上角"更新"读取的就是最新 Release。
   1.0.x 的旧版面板用 Release 标题作为版本号下载, 所以标题必须与标签一致。

## 待办 / 已知事项

- 已发布 Release 1.2.0、1.2.1、1.2.3、1.2.5、1.2.6、1.2.7、1.2.8(防火墙栏目 PR #26、#28)、1.2.9(PR #29: 应用市场插件更新按钮、网站统计日志列表修复)。残留的 `1.22` 标签可在 Tags 页面删除。
- 已合并可删除的分支: `update/plugin-runtime-verification`, `update/plugin-releases`, `fix/panel-audit-debian`, `feat/firewall`, `fix/waf-issue-27`, `fix/plugin-update-webstats`
  (云端会话没有删除分支的权限, 需在 GitHub 网页上删除)。
- 未验证: 防火墙 IPv6 屏蔽(测试容器的 ufw 未开 IPv6); PgSQL/MongoDB 页面(测试环境未安装); 应用市场「更新」只用临时插件端到端验证过, 真实插件(如 MySQL)原地更新未实测;
  #28 最后一次提交(16beaae, firewalld 按区域+地址族判断归属、按新 worker 确认重载)未经 Codex 在真实 firewalld 上复核。
- 未验证: MySQL 5.7 一键安装只在容器里按安装脚本的同样参数编译成功(Ubuntu 24.04 + gcc-11 + OpenSSL 1.1.1w), 容器访问不了 cdn.mysql.com,
  未在可联网的真实服务器上从下载开始完整跑过。
- 可改进: 插件中非固定版本的下载没有哈希校验; op_waf 的 GeoIP 数据库固定在 2026.11.25 版本。
