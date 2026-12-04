# OP 防火墙 1.0

在 **软件管理 → OP防火墙** 安装。需要 Linux、PmPanel 管理的 OpenResty 和 C 编译器。安装脚本校验并编译固定版本的 libinjection 4.0.3，检测逻辑借助 OpenResty 的 Lua 访问阶段与请求限速模块。旧版配置和事件文件保留在 `/www/server/op_waf`，旧版规则不会直接转成新版拦截策略。新版默认仅观察。

| aaPanel Nginx WAF 功能 | OP 防火墙 1.0 |
| --- | --- |
| 全局配置和按站点设置 | 全局默认，站点可覆盖或恢复继承；模式可选关闭、观察、拦截 |
| IP 白名单与黑名单 | IPv4、IPv6 及 CIDR；允许规则优先，客户端 IP 由 OpenResty 的可信反代配置决定 |
| CC 防护 | 按站点和 IP 限速，可设置突发容量；超限拦截返回 429 |
| SQL 注入、XSS 请求检查 | libinjection 检测查询参数，按站点可选检查 URL 编码表单 |
| URL 白名单和误报调整 | 以精确路径为范围排除指定规则；SQL 注入和 XSS 支持按字段排除 |
| 拦截及操作日志 | 按站点、日期范围及观察/拦截筛选。事件只保存路径、规则、IP、处理结果等信息，参数值和请求正文不写入。修改规则及清理日志记入面板操作日志 |
| 地区封禁、验证码、防扫描专项和完整 CRS | 当前版本尚未实现这些功能 |

[aaPanel Nginx WAF 说明](https://www.aapanel.com/forum/d/3351-nginx-waf-instructions) · [libinjection](https://github.com/libinjection/libinjection) · [OpenResty 请求限速模块](https://github.com/openresty/lua-resty-limit-traffic)

## 配置和排查

1. 保持观察模式，检查正常登录、搜索、表单提交、API 调用等日常操作。
2. 在 **审计事件** 查看命中规则及字段名。针对确认的误报，给具体站点、精确路径和字段添加例外，然后启用拦截。SQL 注入和 XSS 默认仍只观察，即使站点已进入拦截模式。确认误报后可独立开启「拦截 SQL 注入 / XSS 命中」。
3. 请求体大小规则依据声明的 `Content-Length`。URL 编码表单检测受 64 KiB 检测上限和 OpenResty 请求缓冲配置限制。JSON、multipart 上传及分块请求体尚未纳入内容检测。
4. 事件文件位于 `/www/server/op_waf_v1/events`，每天最多记录 20,000 条。打开审计页面时清理 30 天前的文件，也可以按天清空近期记录。
5. 代码和配置通过 OpenResty 校验并平滑重载。校验或重载失败会恢复上一次配置。请求检测异常时继续处理请求，OpenResty 错误日志会记录检测异常。

内容检测提供一层补充防护。应用仍需使用参数化查询和正确的输出编码。
