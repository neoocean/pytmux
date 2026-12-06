#!/bin/sh
# macOS 선빌드 이진(client/build/pytmux-gui-macos-arm64)을 `pytmux-gui.app` 번들로 감싼다 (pytmux-787).
#
#   sh client/scripts/make_app_bundle.sh [출력 디렉터리]     # 기본 client/target/app
#
# 만드는 것: <out>/pytmux-gui.app 과 <out>/pytmux-gui-macos-arm64.app.zip (ditto — 실행 권한·
# 코드서명 확장속성을 보존한다. 일반 zip 은 번들 서명을 깰 수 있다).
# ⛔ .app 을 client/build/ 에 커밋하지 않는다 — build/ 는 공개 git 이고 이진 사본이 한 벌 더
#   생기면 개정마다 23MB blob 이 둘씩 쌓인다. 번들은 이진에서 **결정적으로 조립**되는 파생물이다.
# 서명은 ad-hoc(`codesign -s -`)이다 — Developer ID·공증은 Apple 계정이 필요하다(README 결정 목록).
# 내장 서버 런타임은 이진 안에 있고 첫 실행 때 ~/Library/Application Support/pytmux/runtime/ 로
# 풀리므로 번들 안 위치와 무관하다(boot.rs find_script 는 개발용 폴백일 뿐).
set -eu
CLIENT="$(cd "$(dirname "$0")/.." && pwd)"
BIN="$CLIENT/build/pytmux-gui-macos-arm64"
ICNS="$CLIENT/crates/gui/assets/pytmux.icns"
OUT="${1:-$CLIENT/target/app}"
[ "$(uname -s)" = Darwin ] || { echo "make_app_bundle: macOS 에서만 돈다" >&2; exit 2; }
[ -f "$BIN" ] && [ -f "$ICNS" ] || { echo "make_app_bundle: 입력이 없다 ($BIN / $ICNS)" >&2; exit 1; }
VERSION="$(sed -n 's/^version *= *"\(.*\)"/\1/p' "$CLIENT/crates/gui/Cargo.toml" | head -1)"
APP="$OUT/pytmux-gui.app"
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
cp "$BIN" "$APP/Contents/MacOS/pytmux-gui"
chmod 755 "$APP/Contents/MacOS/pytmux-gui"
cp "$ICNS" "$APP/Contents/Resources/pytmux.icns"
cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleIdentifier</key><string>org.woojinkim.pytmux-gui</string>
  <key>CFBundleName</key><string>pytmux</string>
  <key>CFBundleDisplayName</key><string>pytmux</string>
  <key>CFBundleExecutable</key><string>pytmux-gui</string>
  <key>CFBundleIconFile</key><string>pytmux</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>$VERSION</string>
  <key>CFBundleVersion</key><string>$VERSION</string>
  <key>LSMinimumSystemVersion</key><string>11.0</string>
  <key>NSHighResolutionCapable</key><true/>
  <key>NSPrincipalClass</key><string>NSApplication</string>
</dict>
</plist>
PLIST
plutil -lint "$APP/Contents/Info.plist" >/dev/null
codesign --force --deep -s - "$APP"
codesign --verify --deep --strict "$APP"
rm -f "$OUT/pytmux-gui-macos-arm64.app.zip"
ditto -c -k --sequesterRsrc --keepParent "$APP" "$OUT/pytmux-gui-macos-arm64.app.zip"
echo "make_app_bundle: $APP ($VERSION) + $OUT/pytmux-gui-macos-arm64.app.zip"
