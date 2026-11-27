#!/usr/bin/env bash
# 빌드 → 서명 → TV 설치 → 실행.
#   TV_IP=192.168.0.29 PROFILE=tv-live ./scripts/deploy.sh
# PROFILE은 Tizen Certificate Manager에서 만든 보안 프로필 이름.
set -euo pipefail

TV_IP=${TV_IP:-192.168.0.29}
PROFILE=${PROFILE:?Certificate Manager 보안 프로필 이름을 PROFILE로 지정}
TIZEN_HOME=${TIZEN_HOME:-$HOME/tizen-studio}
APP_ID=TvLive0001.TvLive

PATH="$TIZEN_HOME/tools:$TIZEN_HOME/tools/ide/bin:$PATH"
ROOT=$(cd "$(dirname "$0")/.." && pwd)
TARGET="$TV_IP:26101"

rm -rf "$ROOT/app/.buildResult" "$ROOT/dist"
tizen build-web -- "$ROOT/app"
tizen package -t wgt -s "$PROFILE" -o "$ROOT/dist" -- "$ROOT/app/.buildResult"
# 패키지 이름은 <name>("TV Live")에서 나온다. 공백이 있으면 tizen install이
# 원인 표시 없이 실패하므로 공백 없는 이름으로 바꾼다.
WGT=TvLive.wgt
mv "$ROOT"/dist/*.wgt "$ROOT/dist/$WGT"

sdb connect "$TARGET"
tizen install -s "$TARGET" -n "$WGT" -- "$ROOT/dist"
tizen run -s "$TARGET" -p "$APP_ID"
