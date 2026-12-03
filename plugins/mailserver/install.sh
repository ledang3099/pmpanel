#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
case "${1:-}" in
    install|upgrade) action=install ;;
    uninstall) action=uninstall ;;
    *) echo '用法: install.sh install|upgrade|uninstall 17.0.0' >&2; exit 1 ;;
esac
exec python3 index.py "$action"
