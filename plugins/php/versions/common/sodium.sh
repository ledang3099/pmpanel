#!/bin/bash
PATH=/bin:/sbin:/usr/bin:/usr/sbin:/usr/local/bin:/usr/local/sbin:~/bin:/opt/homebrew/bin
export PATH=$PATH:/opt/homebrew/bin

curPath=`pwd`

rootPath=$(dirname "$curPath")
rootPath=$(dirname "$rootPath")
rootPath=$(dirname "$rootPath")
rootPath=$(dirname "$rootPath")
serverPath=$(dirname "$rootPath")
sourcePath=${serverPath}/source/php


actionType=$1
version=$2

sysName=`uname`
LIBNAME=sodium
LIBV=2.0.23


LIB_PATH_NAME=lib/php
if [ -d $serverPath/php/${version}/lib64 ];then
	LIB_PATH_NAME=lib64
fi

NON_ZTS_FILENAME=`ls $serverPath/php/${version}/${LIB_PATH_NAME}/extensions | grep no-debug-non-zts`
extFile=$serverPath/php/${version}/${LIB_PATH_NAME}/extensions/${NON_ZTS_FILENAME}/${LIBNAME}.so

if [ "$sysName" = "Darwin" ];then
	BAK='_bak'
else
	BAK=''
fi

Install_lib()
{
	
	isInstall=`cat $serverPath/php/$version/etc/php.ini|grep -E "^[[:space:]]*(zend_)?extension[[:space:]]*=[[:space:]]*([^[:space:]]*/)?${LIBNAME}\.so"`
	if [ "${isInstall}" != "" ];then
		echo "php-$version 已安装${LIBNAME},请选择其它版本!"
		return
	fi

	if [ "$sysName" != "Darwin" ];then
		cd ${rootPath}/plugins/php/lib && bash libsodium.sh
	fi
	
	
	if [ ! -f "$extFile" ];then
		OPTIONS=""
		if [ "$sysName" = "Darwin" ];then
			BREW_DIR=`which brew`
			BREW_DIR=${BREW_DIR/\/bin\/brew/}
			LIB_DEPEND_DIR=`brew info libsodium | grep ${BREW_DIR}/Cellar/libsodium | cut -d \  -f 1 | awk 'END {print}'`
			OPTIONS="$OPTIONS --with-sodium=${LIB_DEPEND_DIR}"
		elif [ -f /usr/local/lib/libsodium.so ] && ! pkg-config --exists libsodium 2>/dev/null;then
			# 源码编译安装在 /usr/local 的 libsodium
			OPTIONS="$OPTIONS --with-sodium=/usr/local"
			export PKG_CONFIG_PATH=$PKG_CONFIG_PATH:/usr/local/lib/pkgconfig
		else
			OPTIONS="$OPTIONS --with-sodium"
		fi

		build_dir=""
		if [ -d $sourcePath/php${version}/ext/${LIBNAME} ];then
			# PHP 7.2+ 自带 sodium 扩展, 直接用对应版本的源码编译
			cd $sourcePath/php${version}/ext/${LIBNAME}
		else
			php_lib=$sourcePath/php_lib
			mkdir -p $php_lib
			if [ ! -s $php_lib/${LIBNAME}-${LIBV}.tgz ];then
				wget -O $php_lib/${LIBNAME}-${LIBV}.tgz https://pecl.php.net/get/lib${LIBNAME}-${LIBV}.tgz
			fi
			cd $php_lib && tar xvf ${LIBNAME}-${LIBV}.tgz
			build_dir=$php_lib/lib${LIBNAME}-${LIBV}
			cd $build_dir
		fi

		$serverPath/php/$version/bin/phpize
		./configure --with-php-config=$serverPath/php/$version/bin/php-config $OPTIONS
		make clean && make && make install && make clean

		if [ -n "$build_dir" ] && [ -d "$build_dir" ];then
			rm -rf "$build_dir"
		fi
	fi

	if [ ! -f "$extFile" ];then
		echo "ERROR!"
		return
	fi
	
	echo  "" >> $serverPath/php/$version/etc/php.ini
	echo  "[${LIBNAME}]" >> $serverPath/php/$version/etc/php.ini
	echo  "extension=${LIBNAME}.so" >> $serverPath/php/$version/etc/php.ini
	
	cd  ${curPath} && bash ${rootPath}/plugins/php/versions/lib.sh $version restart
	echo '==========================================================='
	echo 'successful!'
}


Uninstall_lib()
{
	if [ ! -f "$serverPath/php/$version/bin/php-config" ];then
		echo "php-$version 未安装,请选择其它版本!"
		return
	fi

	if [ ! -f "$extFile" ];then
		echo "php-$version 未安装${LIBNAME},请选择其它版本!"
		return
	fi
	
	echo $serverPath/php/$version/etc/php.ini
	sed -i $BAK "/[=\/]${LIBNAME}\.so[[:space:]]*$/d" $serverPath/php/$version/etc/php.ini
	sed -i $BAK "/\[${LIBNAME}\]/d"  $serverPath/php/$version/etc/php.ini
		
	rm -rf $extFile
	cd  ${curPath} && bash ${rootPath}/plugins/php/versions/lib.sh $version restart
	echo '==============================================='
	echo 'successful!'
}


if [ "$actionType" = 'install' ];then
	Install_lib
elif [ "$actionType" = 'uninstall' ];then
	Uninstall_lib
fi