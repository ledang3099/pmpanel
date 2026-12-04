#!/bin/bash
PATH=/bin:/sbin:/usr/bin:/usr/sbin:/usr/local/bin:/usr/local/sbin:~/bin
export PATH=$PATH:/opt/homebrew/bin


## https://www.yangshuaibin.com/detail/392251
# cd /www/server/pmpanel/plugins/webstats && bash install.sh install 0.2.5
# cd /Users/dev/Desktop/pmdev/server/pmpanel/plugins/webstats && bash install.sh install 0.2.5

cd "$(dirname "$0")" || exit 1
curPath=$(pwd)
rootPath=$(dirname "$curPath")
rootPath=$(dirname "$rootPath")
serverPath=$(dirname "$rootPath")

VERSION=$2

if [ -f ${rootPath}/bin/activate ];then
	. ${rootPath}/bin/activate
fi

Install_App()
{
	echo '正在安装脚本文件...'
	mkdir -p $serverPath/source/webstats
	mkdir -p $serverPath/webstats

    runtime="$serverPath/webstats"
    sources="$serverPath/source/webstats"
    source "$rootPath/scripts/tools/install-lua-sqlite.sh" || return 1
    install_lua_sqlite "$rootPath" "$runtime" "$runtime/lua" || return 1
    python3 -m pip install geoip2 || return 1

    # GeoLite is optional. Keep any existing database installed by the operator.
    cd "$rootPath" || return 1
    [ "$(python3 plugins/webstats/index.py start)" = ok ] || return 1
    printf '%s\n' "$VERSION" > "$runtime/version.pl" || return 1
    echo '网站统计安装完成'

}

Uninstall_App()
{
    cd "$rootPath" || return 1
    [ "$(python3 plugins/webstats/index.py stop)" = ok ] || return 1
    rm -f -- "$serverPath/webstats/version.pl"
	echo "网站统计卸载完成"
}

action=$1
case "$action" in
    install|upgrade) Install_App ;;
    uninstall) Uninstall_App ;;
    *) exit 1 ;;
esac
