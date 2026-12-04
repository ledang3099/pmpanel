#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
plugin=$(pwd)
panel=$(cd ../.. && pwd)
server=$(dirname "$panel")
runtime="$server/op_waf_v1"
python=python3
if [[ -x "$panel/bin/python3" ]]; then python="$panel/bin/python3"; fi

case "${1:-}" in
    install|upgrade)
        [[ $(uname -s) == Linux ]]
        if [[ "${2:-}" != 1.0 && !( "$1" == upgrade && "${2:-}" == 0.4.1 ) ]]; then
            echo '不支持的 OP 防火墙版本' >&2
            exit 1
        fi
        command -v cc >/dev/null || { echo '请先安装 C 编译器' >&2; exit 1; }
        mkdir -p "$runtime"
        chmod 755 "$runtime"
        source "$panel/scripts/tools/verified-download.sh"
        stage=$(mktemp -d "$runtime/build.XXXXXX")
        trap 'rm -rf -- "$stage"' EXIT
        verified_download 'https://codeload.github.com/libinjection/libinjection/tar.gz/refs/tags/v4.0.3' \
            "$stage/libinjection.tar.gz" 213c3e4dc9d795b8c89533ae179f241399dcd2ecf735e14dac53f1afee151837
        tar -xzf "$stage/libinjection.tar.gz" -C "$stage"
        src="$stage/libinjection-4.0.3/src"
        cc -O2 -fPIC -shared -o "$stage/libinjection.so" "$src/libinjection_sqli.c" "$src/libinjection_xss.c" "$src/libinjection_html5.c"
        install -m 0644 "$stage/libinjection-4.0.3/COPYING" "$runtime/libinjection-LICENSE"
        mv -f "$stage/libinjection.so" "$runtime/libinjection.so"
        cd "$panel"
        "$python" "$plugin/index.py" install
        ;;
    uninstall)
        cd "$panel"
        output=$("$python" "$plugin/index.py" uninstall)
        if [[ "$output" != ok ]]; then printf '%s\n' "$output" >&2; exit 1; fi
        ;;
    *) exit 1 ;;
esac
