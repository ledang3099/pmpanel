# -*- coding: utf-8 -*-
#!/bin/bash
PATH=/bin:/sbin:/usr/bin:/usr/sbin:/usr/local/bin:/usr/local/sbin:~/bin:/opt/homebrew/bin
export PATH

#https://dev.mysql.com/downloads/mysql/5.7.html
#https://dev.mysql.com/downloads/file/?id=489855

# cd /www/server/pmpanel/plugins/mysql && bash install.sh install 5.7

curPath=`pwd`
rootPath=$(dirname "$curPath")
rootPath=$(dirname "$rootPath")
serverPath=$(dirname "$rootPath")
sysName=`uname`

mysqlDir=${serverPath}/source/mysql

VERSION=5.7.44

_os=`uname`
echo "use system: ${_os}"
if [[ "${_os}" = "Darwin" ]]; then
	OSNAME='macos'
elif grep -Eq "openSUSE" /etc/*-release; then
	OSNAME='opensuse'
	zypper refresh
elif grep -Eq "FreeBSD" /etc/*-release; then
	OSNAME='freebsd'
	pkg install -y wget unzip
elif grep -Eqi "Arch" /etc/issue || grep -Eq "Arch" /etc/*-release; then
	OSNAME='arch'
	echo y | pacman -Sy unzip
elif grep -Eqi "CentOS" /etc/issue || grep -Eq "CentOS" /etc/*-release; then
	OSNAME='centos'
	yum install -y wget zip unzip
elif grep -Eqi "Fedora" /etc/issue || grep -Eq "Fedora" /etc/*-release; then
	OSNAME='fedora'
	yum install -y wget zip unzip
elif grep -Eqi "Rocky" /etc/issue || grep -Eq "Rocky" /etc/*-release; then
	OSNAME='rocky'
	yum install -y wget zip unzip
elif grep -Eqi "AlmaLinux" /etc/issue || grep -Eq "AlmaLinux" /etc/*-release; then
	OSNAME='alma'
	yum install -y wget zip unzip
elif grep -Eqi "Debian" /etc/issue || grep -Eq "Debian" /etc/*-release; then
	OSNAME='debian'
	apt update -y
	apt install -y devscripts
	apt-get install -y libtirpc-dev || exit 1
	apt install -y wget zip unzip
elif grep -Eqi "Ubuntu" /etc/issue || grep -Eq "Ubuntu" /etc/*-release; then
	OSNAME='ubuntu'
	apt install -y wget zip unzip
else
	OSNAME='unknow'
fi

VERSION_ID=`cat /etc/*-release | grep VERSION_ID | awk -F = '{print $2}' | awk -F "\"" '{print $2}'`


fail(){
	echo "MySQL ${VERSION} 安装失败: $*" >&2
	exit 1
}

Install_common(){
	apt install -y rpcsvc-proto
	apt install -y libudev-dev
	apt install -y libtirpc-dev
	apt install -y libssl-dev
	apt install -y libgssglue-dev
	apt install -y software-properties-common

	apt install -y build-essential
	apt install -y cmake 
	apt install -y pkg-config 
	apt install -y libncurses5-dev
	apt install -y libsystemd-dev 
	apt install -y libsasl2-dev 
	apt install -y libldap2-dev 
}

# 安装依赖
Install_dep(){
	Install_common

	export PKG_CONFIG_PATH=/usr/lib/pkgconfig
	# 5.7 用 gcc 13 以上编译不过, 固定用 gcc-11。Ubuntu 20.04 及以上的官方源里就有 gcc-11,
	# 只有装不上时才添加 toolchain PPA(连 launchpad 慢或不通时会卡很久)
	apt install -y gcc-11 g++-11
	if [ ! -x /usr/bin/gcc-11 ] || [ ! -x /usr/bin/g++-11 ];then
		add-apt-repository -y ppa:ubuntu-toolchain-r/test && apt update -y
		apt install -y gcc-11 g++-11
	fi
	[ -x /usr/bin/gcc-11 ] && [ -x /usr/bin/g++-11 ] || fail "无法安装编译器 gcc-11/g++-11, 请检查 apt 源"
	WHERE_DIR_GCC=/usr/bin/gcc-11
	WHERE_DIR_GPP=/usr/bin/g++-11
}

Install_dep_debain13(){
	Install_common

	# add-apt-repository -y ppa:ubuntu-toolchain-r/test
	export PKG_CONFIG_PATH=/usr/lib/pkgconfig
	apt install -y gcc-12 g++-12
	[ -x /usr/bin/gcc-12 ] && [ -x /usr/bin/g++-12 ] || fail "无法安装编译器 gcc-12/g++-12, 请检查 apt 源"
	WHERE_DIR_GCC=/usr/bin/gcc-12
	WHERE_DIR_GPP=/usr/bin/g++-12
}

# 下载并校验源码包; 失败直接退出(以前 wget 失败会留下空文件, 后面解压/编译全部失败却不报错)
Download_mysql(){
	local pkg=${mysqlDir}/mysql-boost-${VERSION}.tar.gz
	local md5_ok=1a637fce4599d9bf5f1c81699f086274
	if [ -f "$pkg" ] && [ "$(md5sum "$pkg" | awk '{print $1}')" = "$md5_ok" ];then
		echo "mysql5.7 file check ok"
		return 0
	fi
	rm -f "$pkg" "$pkg.tmp"
	rm -rf ${mysqlDir}/mysql-${VERSION}
	for url in \
		https://cdn.mysql.com/archives/mysql-5.7/mysql-boost-${VERSION}.tar.gz \
		https://downloads.mysql.com/archives/get/p/23/file/mysql-boost-${VERSION}.tar.gz \
		https://cdn.mysql.com/Downloads/MySQL-5.7/mysql-boost-${VERSION}.tar.gz
	do
		echo "下载 $url"
		if wget --no-check-certificate --tries=3 --timeout=60 --progress=dot:giga -O "$pkg.tmp" "$url" &&
		   [ "$(md5sum "$pkg.tmp" | awk '{print $1}')" = "$md5_ok" ];then
			mv "$pkg.tmp" "$pkg"
			echo "mysql5.7 file check ok"
			return 0
		fi
		echo "下载失败或校验不通过: $url"
		rm -f "$pkg.tmp"
	done
	fail "源码包 mysql-boost-${VERSION}.tar.gz 下载失败, 请检查服务器能否访问 cdn.mysql.com, 或手动下载后放到 ${mysqlDir}/"
}

# 编译 5.7 很吃内存, 内存+swap 太小会在编译到一半时被系统杀掉(OOM)
Check_memory(){
	local mem_mb swap_mb
	mem_mb=$(awk '/^MemTotal:/{printf "%d", $2/1024}' /proc/meminfo 2>/dev/null)
	swap_mb=$(awk '/^SwapTotal:/{printf "%d", $2/1024}' /proc/meminfo 2>/dev/null)
	[ -z "$mem_mb" ] && return 0
	echo "内存 ${mem_mb}MB, swap ${swap_mb}MB"
	if [ $((mem_mb + swap_mb)) -lt 1800 ];then
		fail "内存+swap 只有 $((mem_mb + swap_mb))MB, 编译 MySQL 5.7 至少需要约 2GB。请先添加 swap(例如: fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile)后重试"
	fi
}

Install_mysql()
{
	mkdir -p ${mysqlDir}
	echo '正在安装脚本文件...'

	if [ "$sysName" != "Darwin" ];then
		mkdir -p /var/log/mariadb
		touch /var/log/mariadb/mariadb.log
	fi

	# ----- cpu start ------
	if [ -z "${cpuCore}" ]; then
    	cpuCore="1"
	fi

	if [ -f /proc/cpuinfo ];then
		cpuCore=`cat /proc/cpuinfo | grep "processor" | wc -l`
	fi

	MEM_INFO=$(free -m|grep Mem|awk '{printf("%.f",($2)/1024)}')
	if [ "${cpuCore}" != "1" ] && [ "${MEM_INFO}" != "0" ];then
	    if [ "${cpuCore}" -gt "${MEM_INFO}" ];then
	        cpuCore="${MEM_INFO}"
	    fi
	else
	    cpuCore="1"
	fi

	if [ "$cpuCore" -gt "2" ];then
		cpuCore=`echo "$cpuCore" | awk '{printf("%.f",($1)*0.8)}'`
	else
		cpuCore="1"
	fi
	# ----- cpu end ------

	Check_memory
	# 每个编译进程按约 1GB 内存估算, 避免并发太高被 OOM 杀掉
	MEM_SWAP_GB=$(awk '/^(MemTotal|SwapTotal):/{s+=$2} END{printf "%d", s/1024/1024}' /proc/meminfo 2>/dev/null)
	if [ -n "${MEM_SWAP_GB}" ] && [ "${MEM_SWAP_GB}" -ge 1 ] && [ "${cpuCore}" -gt "${MEM_SWAP_GB}" ];then
		cpuCore=${MEM_SWAP_GB}
	fi
	[ "${cpuCore}" -ge 1 ] 2>/dev/null || cpuCore=1
	echo "编译并发数: ${cpuCore}"

	cd ${rootPath}/plugins/mysql/lib && /bin/bash rpcgen.sh
	which rpcgen > /dev/null 2>&1 || fail "缺少 rpcgen(rpcsvc-proto), 请检查依赖安装"

	INSTALL_CMD=cmake
	# check cmake version
	CMAKE_VERSION=`cmake -version | grep version | awk '{print $3}' | awk -F '.' '{print $1}'`
	if [ "$CMAKE_VERSION" -eq "2" ];then
		mkdir -p /var/log/mariadb
		touch /var/log/mariadb/mariadb.log
		INSTALL_CMD=cmake3
	fi


	Download_mysql

	if [ ! -d ${mysqlDir}/mysql-${VERSION}/boost/boost_1_59_0 ];then
		rm -rf ${mysqlDir}/mysql-${VERSION}
		cd ${mysqlDir} && tar -zxf ${mysqlDir}/mysql-boost-${VERSION}.tar.gz || fail "解压源码包失败"
	fi

	WHERE_DIR_GCC=/usr/bin/gcc
	WHERE_DIR_GPP=/usr/bin/g++
	if [ ! -f $WHERE_DIR_GCC ];then
		WHERE_DIR_GCC=`which gcc`
	fi

	if [ ! -f $WHERE_DIR_GPP ];then
		WHERE_DIR_GPP=`which g++`
	fi

	if [ "$OSNAME" = "ubuntu" ];then
		Install_dep
	fi

	if [ "$OSNAME" = "debian" ] && [ "$VERSION_ID" = "13" ];then
		Install_dep_debain13
	fi

	OPTIONS=''
	##check openssl version
	OPENSSL_VERSION=`openssl version|awk '{print $2}'|awk -F '.' '{print $1}'`
	if [ "${OPENSSL_VERSION}" -ge "3" ];then
		#openssl version to high
		cd ${rootPath}/plugins/php/lib && /bin/bash openssl_11.sh
		[ -f $serverPath/lib/openssl11/include/openssl/ssl.h ] || fail "系统 OpenSSL 是 3.x, MySQL 5.7 需要 OpenSSL 1.1.1, 但编译 OpenSSL 1.1.1 失败(见上面的输出)"
		export PKG_CONFIG_PATH=$serverPath/lib/openssl11/lib/pkgconfig
		OPTIONS="-DWITH_SSL=${serverPath}/lib/openssl11"
	fi

	# -DCMAKE_EXE_LINKER_FLAGS="-ltirpc" \
  	# -DCMAKE_C_FLAGS="-I/usr/include/tirpc" \
  	# -DCMAKE_CXX_FLAGS="-I/usr/include/tirpc" \

	if [ -d $serverPath/mysql ];then
		fail "$serverPath/mysql 已存在, 为保护数据不会覆盖, 请备份后手动删除或改名"
	fi
	if [ ! -d $serverPath/mysql ];then
		cd ${mysqlDir}/mysql-${VERSION} || fail "源码目录不存在"
		rm -f CMakeCache.txt
		${INSTALL_CMD} \
		-DCMAKE_INSTALL_PREFIX=$serverPath/mysql \
		-DMYSQL_USER=mysql \
		-DMYSQL_TCP_PORT=3306 \
		-DMYSQL_UNIX_ADDR=/var/tmp/mysql.sock \
		-DWITH_MYISAM_STORAGE_ENGINE=1 \
		-DWITH_INNOBASE_STORAGE_ENGINE=1 \
		-DWITH_MEMORY_STORAGE_ENGINE=1 \
		-DENABLED_LOCAL_INFILE=1 \
		-DWITH_PARTITION_STORAGE_ENGINE=1 \
		-DEXTRA_CHARSETS=all \
		-DDEFAULT_CHARSET=utf8mb4 \
		-DDEFAULT_COLLATION=utf8mb4_general_ci \
		-DDOWNLOAD_BOOST=1 \
		-DCMAKE_POLICY_VERSION_MINIMUM=3.5 \
		-DWITH_CRYPT=system \
		-DWITH_SSL=system \
		-DWITH_ZLIB=system \
        -DWITH_EMBEDDED_SERVER=OFF \
        -DHAVE_GETHOSTBYNAME_R_6_ARG=1 \
        -DHAVE_GETHOSTBYNAME_R=1 \
        -DWITHOUT_TOKUDB=1 \
        -DWITHOUT_ROCKSDB=1 \
		$OPTIONS \
		-DCMAKE_C_COMPILER=${WHERE_DIR_GCC} \
		-DCMAKE_CXX_COMPILER=${WHERE_DIR_GPP} \
		-DWITH_BOOST=${mysqlDir}/mysql-${VERSION}/boost/boost_1_59_0 || fail "cmake 配置失败, 请查看上面的错误信息"

		make -j${cpuCore} || fail "编译失败(内存不足时会出现 Killed signal terminated program cc1plus), 请查看上面的错误信息"
		if ! make install;then
			rm -rf $serverPath/mysql
			fail "make install 失败"
		fi
		if [ ! -x $serverPath/mysql/bin/mysqld ];then
			rm -rf $serverPath/mysql
			fail "安装后找不到 $serverPath/mysql/bin/mysqld"
		fi
		make clean
		rm -rf ${mysqlDir}/mysql-${VERSION}
		echo '5.7' > $serverPath/mysql/version.pl
		echo "${VERSION}安装完成"
	fi
}

Uninstall_mysql()
{
	rm -rf $serverPath/mysql
	echo '卸载完成'
}

action=$1
if [[ "${1}" = "install" ]];then
	Install_mysql
else
	Uninstall_mysql
fi
