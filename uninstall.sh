#!/bin/sh
# pytmux 제거 — install.sh 가 만든 래퍼 스크립트를 지운다.
#
# 사용법:
#   ./uninstall.sh         # 기본 위치(~/.local/bin)에서 제거
#   ./uninstall.sh DIR     # DIR 에서 제거
#   BIN=pytmux2 ./uninstall.sh   # 다른 이름으로 설치했을 때
#   ./uninstall.sh --issue-focus-only [DIR]  # Mac 링크 수신기만 제거
set -eu

focus_only=0
if [ "${1:-}" = --issue-focus-only ]; then
  focus_only=1
  shift
fi
BIN="${BIN:-pytmux}"
DIR="${1:-$HOME/.local/bin}"
TARGET="$DIR/$BIN"
ENTRY="$(cd "$(dirname "$0")" && pwd)/pytmux.py"

if [ -e "$TARGET" ] || [ -L "$TARGET" ]; then
  if [ -L "$TARGET" ] || [ ! -f "$TARGET" ] ||
     ! grep -Fqx "# pytmux 런처 — install.sh 가 생성. 진입점: $ENTRY" "$TARGET"; then
    echo "다른 설치의 런처를 유지합니다: $TARGET" >&2
    exit 1
  fi
fi

if [ "$(uname -s)" = Darwin ]; then
  app="$HOME/Applications/Pytmux Focus.app"
  resources="$app/Contents/Resources"
  owner="$resources/launcher"
  lsregister=/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister
  if [ -d "$DIR" ] && [ ! -L "$app" ] && [ -f "$owner" ] &&
     [ "$(cat "$owner")" = "$(cd "$DIR" && pwd -P)/$BIN" ] &&
     [ "$(cat "$resources/entry")" = "$ENTRY" ] &&
     [ "$(/usr/libexec/PlistBuddy -c 'Print CFBundleIdentifier' "$app/Contents/Info.plist" 2>/dev/null)" = org.pytmux.issue-focus ]; then
    "$lsregister" -u "$app"
    rm -rf "$app"
    echo "pytmux 링크 수신기 제거 완료: $app"
  fi
fi

if [ "$focus_only" = 1 ]; then
  exit 0
fi

if [ -e "$TARGET" ]; then
  rm -f "$TARGET"
  echo "제거 완료: $TARGET"
else
  echo "이미 없습니다: $TARGET"
fi
