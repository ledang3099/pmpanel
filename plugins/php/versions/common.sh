#!/bin/bash
PATH=/bin:/sbin:/usr/bin:/usr/sbin:/usr/local/bin:/usr/local/sbin:~/bin:/opt/homebrew/bin
export PATH=$PATH:/opt/homebrew/bin

curPath=`pwd`
rootPath=$(dirname "$curPath")
rootPath=$(dirname "$rootPath")
rootPath=$(dirname "$rootPath")
serverPath=$(dirname "$rootPath")

version=$1
action=$2
extName=$3

# echo $1,$2,$3

# echo $curPath
# echo $rootPath
# echo $serverPath

FILE=${curPath}/${version}/${extName}.sh
FILE_COMMON=${curPath}/common/${extName}.sh

# 编译内置扩展(bcmath、exif、gd 等)需要 PHP 源码树 ${serverPath}/source/php/php${version}。
# 8.2+ 的安装脚本在临时目录编译、装完即删除源码, 这里按需从缓存的源码包(或重新下载并校验)解压出来。
ensure_php_source()
{
	local src_dir=${serverPath}/source/php/php${version}
	local ver_install=${curPath}/${version}/install.sh
	if [ -d "${src_dir}/ext" ] || [ ! -f "$ver_install" ];then
		return 0
	fi
	local full sha archive tmp
	full=$(grep -m1 '^version=' "$ver_install" | cut -d= -f2)
	sha=$(grep -m1 '^source_sha256=' "$ver_install" | cut -d= -f2)
	if [ -z "$full" ] || [ -z "$sha" ];then
		return 0
	fi
	archive=${serverPath}/source/php/php-${full}.tar.xz
	mkdir -p ${serverPath}/source/php
	source "${rootPath}/scripts/tools/verified-download.sh" || return 1
	verified_download "https://www.php.net/distributions/php-${full}.tar.xz" "$archive" "$sha" || return 1
	tmp=$(mktemp -d "${serverPath}/source/php/src-${full}.XXXXXX") || return 1
	if tar -Jxf "$archive" -C "$tmp" && [ -d "$tmp/php-${full}/ext" ];then
		rm -rf -- "$src_dir"
		mv "$tmp/php-${full}" "$src_dir"
	fi
	rm -rf -- "$tmp"
	[ -d "${src_dir}/ext" ]
}


if [ "$action" = 'install' ];then
	ensure_php_source || echo "PHP-${version} 源码准备失败, 无法编译扩展"

	if [ -f $FILE ];then
		cd ${curPath}/${version} && bash ${extName}.sh install ${version}
	elif [ -f $FILE_COMMON ];then
		cd ${curPath}/common && bash ${extName}.sh install ${version}
	else
		echo 'no such extension'
	fi
fi


if [ "$action" = 'uninstall' ];then
		if [ -f $FILE ];then
		cd ${curPath}/${version} && bash ${extName}.sh uninstall ${version}
	elif [ -f $FILE_COMMON ];then
		cd ${curPath}/common && bash ${extName}.sh uninstall ${version}
	else
		echo 'no such extension'
	fi
fi

echo "cd ${curPath}/common && bash ${extName}.sh install ${version}"
echo "cd ${curPath}/${version} && bash ${extName}.sh install ${version}"
echo "cd ${curPath}/common && bash ${extName}.sh uninstall ${version}"
echo "cd ${curPath}/${version} && bash ${extName}.sh uninstall ${version}"
