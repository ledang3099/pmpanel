# pmpanel

一款清爽的 Linux 服务器管理面板，基于插件管理网站、数据库、FTP、计划任务等常用服务。

## 系统要求

- 推荐 Debian / Ubuntu，也支持 CentOS / Rocky / Alma / Fedora / openEuler / Amazon Linux 等
- 需要 root 权限

## 安装

```
bash <(curl -fsSL https://raw.githubusercontent.com/ledang3099/pmpanel/master/scripts/install.sh)
```

## 更新

```
bash <(curl -fsSL https://raw.githubusercontent.com/ledang3099/pmpanel/master/scripts/update.sh)
```

## 从 mdserver-web 迁移

已经装了 mdserver-web 的服务器，可以原地换成 pmpanel：

```
curl -fsSL https://raw.githubusercontent.com/ledang3099/pmpanel/master/scripts/migrate/mdserver-web.sh -o migrate.sh
bash migrate.sh --dry-run    # 先检查, 不做任何修改
bash migrate.sh              # 正式迁移
```

- **软件和数据原地保留**：OpenResty、PHP、MySQL 等已安装的软件，以及网站文件和数据库数据，都保持原样，不卸载也不重装。迁移期间网站和数据库正常运行，只有面板会停几分钟。
- **迁入的面板数据**：站点、域名、计划任务、防火墙记录和面板设置；支持 0.18 及以上版本和 0.17.x 旧版。
- **彻底清除旧面板**：
  - 旧面板的代码一律不复制，计划任务脚本和插件的 lua 由 pmpanel 重新生成。
  - 旧的 API 密钥、临时登录链接作废，管理员密码重置。
  - 删除不属于任何计划任务的残留脚本，并列出可疑的启动项供核对。
- **出错自动回滚**：中途失败会恢复 mdserver-web；成功后删除 `/www/server/mdserver-web` 和 `mw` 命令。
- **备份和日志**：备份在 `/www/backup/panel_migrate/`，日志在 `/var/log/pm-migrate.log`。

## 卸载

```
wget -O uninstall.sh https://raw.githubusercontent.com/ledang3099/pmpanel/master/scripts/uninstall.sh && bash uninstall.sh
```

## 常用命令

安装完成后系统中注册 `pm` 命令，详见 [cmd.md](cmd.md)：

```
pm default    # 显示面板登录信息
pm start      # 启动面板
pm stop       # 停止面板
pm restart    # 重启面板
pm list       # 显示全部命令
```

面板安装目录：`/www/server/pmpanel`

## 常见问题

安装/更新时 Python 依赖（pip、psutil 等）报错，可清理虚拟环境后重新更新：

```
cd /www/server/pmpanel && rm -rf lib lib64 bin include
pm update
```

## 许可证

Apache License 2.0，见 [LICENSE](LICENSE) 与 [NOTICE](NOTICE)。
