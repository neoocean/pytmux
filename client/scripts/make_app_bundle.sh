#!/bin/sh
# macOS 선빌드 이진(client/build/pytmux-gui-macos-arm64)을 `pytmux-gui.app` 번들로 감싼다 (pytmux-787 · pytmux-836).
#
#   sh client/scripts/make_app_bundle.sh [출력 디렉터리]     # 기본 client/target/app
#
# 만드는 것: <out>/pytmux-gui.app 과 <out>/pytmux-gui-macos-arm64.app.zip (ditto — 실행 권한·
# 코드서명 확장속성을 보존한다. 일반 zip 은 번들 서명을 깰 수 있다).
# 부르는 곳: 사람(맥에서 손으로) · Pages 배포의 macOS 잡(.github/workflows/pages.yml `app` — 그 zip 을
#   웹 /download/ 에 싣는다 · pytmux-836). 이름을 바꾸면 그 워크플로·landing_downloads.py·웹 링크를 같이
#   고친다(tests/test_mac_app_bundle.py 가 셋을 맞춰 본다).
# ⛔ .app 을 client/build/ 에 커밋하지 않는다 — build/ 는 공개 git 이고 이진 사본이 한 벌 더
#   생기면 개정마다 23MB blob 이 둘씩 쌓인다. 번들은 이진에서 **결정적으로 조립**되는 파생물이다.
# 서명은 ad-hoc(`codesign -s -`)이다 — Developer ID·공증은 Apple 계정이 필요하다(README 결정 목록).
#   그래서 웹에서 받은 번들은 첫 실행에 Gatekeeper 가 한 번 막는다(우클릭 → 열기 · 설정 «그래도 열기»).
# 내장 서버 런타임은 이진 안에 있고 첫 실행 때 ~/Library/Application Support/pytmux/runtime/ 로
# 풀리므로 번들 안 위치와 무관하다(boot.rs find_script 는 개발용 폴백일 뿐).
set -eu
CLIENT="$(cd "$(dirname "$0")/.." && pwd)"
REPO="$(cd "$CLIENT/.." && pwd)"
BIN="$CLIENT/build/pytmux-gui-macos-arm64"
ICNS="$CLIENT/crates/gui/assets/pytmux.icns"
NOTICES="$CLIENT/build/THIRD-PARTY-NOTICES.md"
LICENSE="$REPO/LICENSE"
OUT="${1:-$CLIENT/target/app}"
[ "$(uname -s)" = Darwin ] || { echo "make_app_bundle: macOS 에서만 돈다" >&2; exit 2; }
for f in "$BIN" "$ICNS" "$NOTICES" "$LICENSE"; do
  [ -f "$f" ] || { echo "make_app_bundle: 입력이 없다 ($f)" >&2; exit 1; }
done
VERSION="$(sed -n 's/^version *= *"\(.*\)"/\1/p' "$CLIENT/crates/gui/Cargo.toml" | head -1)"
[ -n "$VERSION" ] || { echo "make_app_bundle: crates/gui/Cargo.toml 에서 version 을 못 읽었다" >&2; exit 1; }
APP="$OUT/pytmux-gui.app"
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
cp "$BIN" "$APP/Contents/MacOS/pytmux-gui"
chmod 755 "$APP/Contents/MacOS/pytmux-gui"
cp "$ICNS" "$APP/Contents/Resources/pytmux.icns"
# 재배포 고지(pytmux-193) — 낱 이진 zip 처럼 번들도 고지와 라이선스를 품고 나간다.
cp "$NOTICES" "$APP/Contents/Resources/THIRD-PARTY-NOTICES.md"
cp "$LICENSE" "$APP/Contents/Resources/LICENSE"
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
  <key>CFBundleInfoDictionaryVersion</key><string>6.0</string>
  <key>CFBundleShortVersionString</key><string>$VERSION</string>
  <key>CFBundleVersion</key><string>$VERSION</string>
  <key>LSApplicationCategoryType</key><string>public.app-category.developer-tools</string>
  <key>LSArchitecturePriority</key><array><string>arm64</string></array>
  <key>LSMinimumSystemVersion</key><string>11.0</string>
  <key>NSHighResolutionCapable</key><true/>
  <key>NSPrincipalClass</key><string>NSApplication</string>
</dict>
</plist>
PLIST
plutil -lint "$APP/Contents/Info.plist" >/dev/null
# 번들이 가리키는 실행 파일이 정말 있고 실행 가능한가 — Info.plist 의 이름과 복사한 이름이 갈리면
# Finder 는 «응용 프로그램을 열 수 없습니다» 만 말한다.
EXE="$(plutil -extract CFBundleExecutable raw "$APP/Contents/Info.plist")"
[ -x "$APP/Contents/MacOS/$EXE" ] || { echo "make_app_bundle: CFBundleExecutable($EXE) 이 번들에 없다" >&2; exit 1; }
lipo -archs "$APP/Contents/MacOS/$EXE" | grep -qw arm64 || { echo "make_app_bundle: arm64 이진이 아니다" >&2; exit 1; }
codesign --force --deep -s - "$APP"
codesign --verify --deep --strict "$APP"
rm -f "$OUT/pytmux-gui-macos-arm64.app.zip"
ditto -c -k --sequesterRsrc --keepParent "$APP" "$OUT/pytmux-gui-macos-arm64.app.zip"
echo "make_app_bundle: $APP ($VERSION) + $OUT/pytmux-gui-macos-arm64.app.zip"
