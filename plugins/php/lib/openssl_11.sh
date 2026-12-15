#!/bin/bash
PATH=/bin:/sbin:/usr/bin:/usr/sbin:/usr/local/bin:/usr/local/sbin:~/bin:/opt/homebrew/bin
export PATH

# 编译 OpenSSL 1.1.1 到 $serverPath/lib/openssl11(系统 OpenSSL 是 3.x 时, MySQL 5.7 / 旧版 PHP 扩展需要它)。
# 失败时以非 0 退出并说明原因。

curPath=`pwd`
rootPath=$(dirname "$curPath")
rootPath=$(dirname "$rootPath")
rootPath=$(dirname "$rootPath")
rootPath=$(dirname "$rootPath")
# 1.1.1 系列的最后一个版本
opensslVersion="1.1.1w"
opensslSha256="cf3098950cb4d853ad95c0841f1f9c6d3dc102dccfcacd521d93925208b76ac8"
# echo $rootPath

SERVER_ROOT=$rootPath/lib
SOURCE_ROOT=$rootPath/source/lib
mkdir -p $SOURCE_ROOT

PKG=${SOURCE_ROOT}/openssl-${opensslVersion}.tar.gz

openssl11_ok(){
    [ -f ${SERVER_ROOT}/openssl11/include/openssl/ssl.h ] && ls ${SERVER_ROOT}/openssl11/lib/libssl.* > /dev/null 2>&1
}

if openssl11_ok; then
    exit 0
fi

# 上次中途失败留下的残缺目录
rm -rf ${SERVER_ROOT}/openssl11

if [ ! -f "$PKG" ] || [ "$(sha256sum "$PKG" | awk '{print $1}')" != "$opensslSha256" ]; then
    rm -f "$PKG"
    # www.openssl.org 的旧版本下载地址已经变动, 先用 GitHub 发布页
    for url in \
        https://github.com/openssl/openssl/releases/download/OpenSSL_1_1_1w/openssl-${opensslVersion}.tar.gz \
        https://www.openssl.org/source/openssl-${opensslVersion}.tar.gz \
        https://www.openssl.org/source/old/1.1.1/openssl-${opensslVersion}.tar.gz
    do
        echo "下载 $url"
        if wget --no-check-certificate --tries=3 --timeout=60 -O "$PKG.tmp" "$url" &&
           [ "$(sha256sum "$PKG.tmp" | awk '{print $1}')" = "$opensslSha256" ]; then
            mv "$PKG.tmp" "$PKG"
            break
        fi
        echo "下载失败或校验不通过: $url"
        rm -f "$PKG.tmp"
    done
fi
if [ ! -f "$PKG" ]; then
    echo "OpenSSL ${opensslVersion} 源码下载失败, 请检查服务器能否访问 github.com" >&2
    exit 1
fi

cd ${SOURCE_ROOT} && rm -rf openssl-${opensslVersion} && tar -zxf "$PKG" || { echo "解压 OpenSSL 失败" >&2; exit 1; }
cd openssl-${opensslVersion} || exit 1
./config --prefix=${SERVER_ROOT}/openssl11 zlib-dynamic shared || { echo "OpenSSL 配置失败" >&2; exit 1; }
if ! make || ! make install_sw install_ssldirs; then
    echo "OpenSSL ${opensslVersion} 编译失败" >&2
    rm -rf ${SERVER_ROOT}/openssl11
    exit 1
fi

# export LD_LIBRARY_PATH=$LD_LIBRARY_PATH:/www/server/lib/openssl11/lib
# if [ -d /etc/ld.so.conf.d ];then
#     echo "/www/server/lib/openssl11/lib" > /etc/ld.so.conf.d/openssl11.conf
# elif [ -f /etc/ld.so.conf ]; then
#     echo "/www/server/lib/openssl11/lib" >> /etc/ld.so.conf
# fi

ldconfig
# ldconfig -p  | grep openssl

cd $SOURCE_ROOT && rm -rf $SOURCE_ROOT/openssl-${opensslVersion}
openssl11_ok || { echo "OpenSSL 安装不完整" >&2; exit 1; }
echo "OpenSSL ${opensslVersion} 安装完成"
