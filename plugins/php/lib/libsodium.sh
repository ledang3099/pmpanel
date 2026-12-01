#!/bin/bash
PATH=/bin:/sbin:/usr/bin:/usr/sbin:/usr/local/bin:/usr/local/sbin:~/bin:/opt/homebrew/bin
export PATH

curPath=`pwd`
rootPath=$(dirname "$curPath")
rootPath=$(dirname "$rootPath")
rootPath=$(dirname "$rootPath")
rootPath=$(dirname "$rootPath")

SOURCE_ROOT=$rootPath/source/lib

# 优先使用系统软件包; 没有包管理器时才源码编译(装到 /usr/local)
#----------------------------- libsodium start -------------------------#
if command -v apt-get >/dev/null 2>&1; then
    DEBIAN_FRONTEND=noninteractive apt-get install -y libsodium-dev </dev/null && exit 0
elif command -v dnf >/dev/null 2>&1; then
    dnf install -y libsodium-devel </dev/null && exit 0
elif command -v yum >/dev/null 2>&1; then
    yum install -y libsodium-devel </dev/null && exit 0
fi

if pkg-config --exists libsodium 2>/dev/null || [ -f /usr/local/lib/libsodium.so ]; then
    exit 0
fi

VERSION=1.0.20
SHA256=ebb65ef6ca439333c2bb41a0c1990587288da07f6c7fd07cb3a18cc18d30ce19
ARCHIVE=${SOURCE_ROOT}/libsodium-${VERSION}.tar.gz
mkdir -p ${SOURCE_ROOT}
source "${rootPath}/scripts/tools/verified-download.sh" || exit 1
verified_download "https://download.libsodium.org/libsodium/releases/libsodium-${VERSION}.tar.gz" "$ARCHIVE" "$SHA256" || exit 1

build_dir=$(mktemp -d "${SOURCE_ROOT}/libsodium-build.XXXXXX") || exit 1
trap 'rm -rf -- "$build_dir"' EXIT
tar -zxf "$ARCHIVE" -C "$build_dir" || exit 1
cd "$build_dir/libsodium-${VERSION}" || exit 1
./configure && make -j"$(getconf _NPROCESSORS_ONLN 2>/dev/null || echo 2)" && make install || exit 1
ldconfig 2>/dev/null
#----------------------------- libsodium end -------------------------#
