#!/usr/bin/env bash
# 화면 글자 번인 도구(tools/burnkit.swift)를 빌드한다. macOS 기본 Swift/Vision/AppKit만 쓴다.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
swiftc -O -o "$ROOT/tools/burnkit" "$ROOT/tools/burnkit.swift"
echo "built $ROOT/tools/burnkit"
