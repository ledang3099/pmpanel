#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
panel=$(cd ../.. && pwd)
runtime="$(dirname "$panel")/webstats"

case "${1:-}" in
    install|upgrade)
        if [[ "${2:-}" != 0.3.0 ]]; then
            echo '网站统计仅支持安装当前版本 0.3.0' >&2
            exit 1
        fi
        mkdir -p "$runtime"
        printf '%s\n' "$2" > "$runtime/version.pl"
        echo '网站日志统计安装完成'
        ;;
    uninstall)
        # The panel's pre-inspection stops a running legacy collector.
        # Keep the historical databases and native access index.
        rm -f -- "$runtime/version.pl"
        echo '网站统计已卸载，历史数据已保留'
        ;;
    *) exit 1 ;;
esac
