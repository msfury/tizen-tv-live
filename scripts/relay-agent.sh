#!/usr/bin/env bash
# Mac 중계·자막 서비스를 launchd 에이전트로 설치/제거/재시작/상태 확인.
#   scripts/relay-agent.sh install | uninstall | restart | status
set -euo pipefail

LABEL=dev.msfury.tvlive-relay
SRC="$(cd "$(dirname "$0")" && pwd)/$LABEL.plist"
DST="$HOME/Library/LaunchAgents/$LABEL.plist"
DOMAIN="gui/$(id -u)"

case "${1:-status}" in
    install)
        plutil -lint "$SRC" >/dev/null
        cp "$SRC" "$DST"
        launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
        launchctl bootstrap "$DOMAIN" "$DST"
        ;;
    uninstall)
        launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
        rm -f "$DST"
        ;;
    restart)
        launchctl kickstart -k "$DOMAIN/$LABEL"
        ;;
    status)
        launchctl print "$DOMAIN/$LABEL" | grep -E "state =|pid =|last exit" || echo "not loaded"
        curl -s -m 3 http://192.168.0.49:8765/api/status || echo "(not answering)"
        echo
        ;;
    *)
        echo "usage: $0 install|uninstall|restart|status" >&2
        exit 2
        ;;
esac
