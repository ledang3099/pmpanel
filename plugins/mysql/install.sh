#!/bin/bash
PATH=/bin:/sbin:/usr/bin:/usr/sbin:/usr/local/bin:/usr/local/sbin:~/bin:/opt/homebrew/bin
export PATH

# 手动主从设置
# https://www.cnblogs.com/whiteY/p/17331882.html

# cd /www/server/pmpanel/plugins/mysql && bash install.sh install 5.7
# cd /www/server/pmpanel && . bin/activate && python3 plugins/mysql/index.py try_slave_sync_bugfix {}
# cd /www/server/pmpanel && . bin/activate && python3 plugins/mysql/index.py do_full_sync  {"db":"xxx","sign":"","begin":1}
# cd /www/server/pmpanel && . bin/activate && python3 plugins/mysql/index.py sync_database_repair  {"db":"xxx","sign":""}
# cd /www/server/pmpanel && . bin/activate && python3 plugins/mysql/index.py init_slave_status
# cd /www/server/pmpanel && . bin/activate && python3 plugins/mysql/index.py install_pre_inspection
# cd /www/server/pmpanel && . bin/activate && python3 plugins/mysql/index.py set_slave_status {"close":"change"}
# cd /www/server/pmpanel && . bin/activate && python3 plugins/mysql/index.py set_root_pwd {"password":"root","force":"2"}
# cd /www/server/pmpanel && . bin/activate && python3 plugins/mysql/index.py get_table_list  {"dbname":"demo"}
curPath=`pwd`
rootPath=$(dirname "$curPath")
rootPath=$(dirname "$rootPath")
serverPath=$(dirname "$rootPath")

if [ -f ${rootPath}/bin/activate ];then
	. ${rootPath}/bin/activate
fi

action=$1
type=$2

if id mysql &> /dev/null ;then 
    echo "mysql UID is `id -u mysql`"
    echo "mysql Shell is `grep "^mysql:" /etc/passwd |cut -d':' -f7 `"
else
    groupadd mysql
	useradd -g mysql -s /usr/sbin/nologin mysql
fi

if [ "${2}" = "" ];then
	echo '缺少安装脚本...'
	exit 0
fi 

if [ ! -d $curPath/versions/$2 ];then
	echo '缺少安装脚本2...'
	exit 0
fi

unit_file=$(systemctl show --property=FragmentPath --value mysql.service 2>/dev/null)
if [ -n "$unit_file" ] && ! grep -Fq "ExecStart=$serverPath/mysql/bin/mysqld " "$unit_file"; then
	echo "The mysql.service unit belongs to another installation: $unit_file" >&2
	exit 1
fi

mysql_data_in_use() {
	# data 目录里有文件就视为有数据, 一律不动
	[ -d "$serverPath/mysql/data" ] && [ -n "$(ls -A "$serverPath/mysql/data" 2>/dev/null)" ]
}

if [ -d "$serverPath/mysql" ] && [ "$action" = install ] &&
   [ ! -x "$serverPath/mysql/bin/mysqld" ] && ! mysql_data_in_use; then
	# 上次编译/安装中途失败留下的残缺目录(没有 mysqld, 也没有数据), 清掉后重新安装
	echo "清理上次未完成的安装: $serverPath/mysql"
	rm -rf "$serverPath/mysql"
fi

if [ -d "$serverPath/mysql" ]; then
	installed_ver=$(cat "$serverPath/mysql/version.pl" 2>/dev/null)
	if [ "$action" != install ]; then
		# 卸载不删除数据目录(防止误删数据), 由 uninstall_pre_inspection 提示手动删除
		echo "MySQL 数据保留在 $serverPath/mysql, 如需彻底删除请备份后手动删除该目录"
		exit 0
	fi
	if [ ! -x "$serverPath/mysql/bin/mysqld" ] || [ "$installed_ver" != "$type" ]; then
		# 以前这里直接 exit 0: 面板显示"安装完成"但什么都没装, 进度和错误都看不到
		echo "安装失败: $serverPath/mysql 已存在(版本: ${installed_ver:-未知}), 其中可能有数据库数据, 面板不会覆盖。" >&2
		echo "请先备份, 然后手动删除或改名该目录(如 mv $serverPath/mysql $serverPath/mysql.bak), 再重新安装 MySQL ${type}。" >&2
		exit 1
	fi
else
	if [ "$action" = uninstall ] &&
	   { [ -f /usr/lib/systemd/system/mysql.service ] || [ -f /lib/systemd/system/mysql.service ]; }; then
		systemctl stop mysql
		systemctl disable mysql
		rm -rf /usr/lib/systemd/system/mysql.service
		rm -rf /lib/systemd/system/mysql.service
		systemctl daemon-reload
	fi
	bash -x "$curPath/versions/$type/install.sh" "$action" || exit $?
fi

if [[ "${action}" = "install" ]] && [[ -d $serverPath/mysql ]]; then
	#初始化 
	cd "$rootPath" || exit 1
	python3 plugins/mysql/index.py start "$type" || exit $?
	for attempt in {1..30}; do
		if [ "$(python3 plugins/mysql/index.py status "$type")" = start ]; then
			python3 plugins/mysql/index.py initd_install "$type"
			exit $?
		fi
		sleep 1
	done
	echo "MySQL failed to start. Check the MySQL error log." >&2
	exit 1
fi
