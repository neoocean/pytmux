#!/bin/sh
# macOS GUI 를 `.app` 번들로 조립·서명한다 (pytmux-787 · pytmux-836 · pytmux-849).
#
#   sh client/scripts/make_app_bundle.sh build [이진] [출력 디렉터리]
#       이진(기본 client/target/release/pytmux-gui)을 <출력>/pytmux-gui-macos-arm64.app 으로 감싸
#       ad-hoc 서명하고 엄격 검증한다(기본 출력 client/build). 이미 있던 번들은 **다 지은 뒤에**
#       갈아 끼운다 — 도중에 죽어도 반쪽 번들이 client/build 에 남지 않는다.
#   sh client/scripts/make_app_bundle.sh zip [번들] [zip 디렉터리]
#       번들(기본 client/build/pytmux-gui-macos-arm64.app)을 엄격 검증한 뒤
#       <zip 디렉터리>/pytmux-gui-macos-arm64.app.zip 으로 묶는다(ditto — 실행 권한·서명 확장속성 보존).
#
# 부르는 곳: `build` = 맥 선빌드(`client/scripts/build_release.sh` · `release-binaries.yml` 의 macOS 잡).
#   `zip` = Pages 배포의 macOS 잡(.github/workflows/pages.yml `app` — 그 zip 을 웹 /download/ 에 싣는다).
#   이름을 바꾸면 그 워크플로·landing_downloads.py·웹 링크를 같이 고친다(tests/test_mac_app_bundle.py 가 맞춰 본다).
#
# ★ client/build 의 맥 선빌드는 **번들 하나**다(pytmux-849 · 사용자 지시 2026-12-09). 종전에는 맨 Mach-O
#   (`client/build/pytmux-gui-macos-arm64`)를 두고 번들은 배포 순간에만 조립했는데, Finder 는 번들 없는
#   실행 파일을 «Unix 실행 파일» 로 보고 **Terminal.app 안에서** 띄웠다 — 두 번 누르면 터미널이 먼저 떴다.
#   이진 사본을 두 벌 두지 않는다는 원칙은 그대로다: 맨 이진을 **갈아 끼웠다**.
# ⛔ 번들 안 파일은 서명(_CodeSignature/CodeResources)이 바이트로 봉인한다 — 줄끝이 바뀌면 서명이 깨진다.
#   그래서 depot 은 `binary`(실행 파일은 `binary+x`), git 은 `-text`(.gitattributes)로 싣는다.
# 서명은 ad-hoc(`codesign -s -`)이다 — Developer ID·공증은 Apple 계정이 필요하다(README 결정 목록).
#   그래서 웹에서 받은 번들은 첫 실행에 Gatekeeper 가 한 번 막는다(우클릭 → 열기 · 설정 «그래도 열기»).
#   p4·git 으로 받은 번들은 격리 속성이 없어 막히지 않는다.
# 내장 서버 런타임은 이진 안에 있고 첫 실행 때 ~/Library/Application Support/pytmux/runtime/ 로
# 풀리므로 번들 안 위치와 무관하다(boot.rs find_script 는 개발용 폴백일 뿐).
set -eu
CLIENT="$(cd "$(dirname "$0")/.." && pwd)"
REPO="$(cd "$CLIENT/.." && pwd)"
NAME="pytmux-gui-macos-arm64.app"
ZIP="pytmux-gui-macos-arm64.app.zip"
die() { echo "make_app_bundle: $*" >&2; exit 1; }
[ "$(uname -s)" = Darwin ] || { echo "make_app_bundle: macOS 에서만 돈다" >&2; exit 2; }

# 번들이 온전한가 — 실행 파일 · arm64 · 엄격 서명 검증. `build` 끝과 `zip` 앞이 같은 자로 잰다.
verify() {
  app="$1"
  [ -f "$app/Contents/Info.plist" ] || die "Info.plist 가 없다 ($app)"
  plutil -lint "$app/Contents/Info.plist" >/dev/null
  # Info.plist 의 이름과 복사한 이름이 갈리면 Finder 는 «응용 프로그램을 열 수 없습니다» 만 말한다.
  exe="$(plutil -extract CFBundleExecutable raw "$app/Contents/Info.plist")"
  [ -x "$app/Contents/MacOS/$exe" ] || die "CFBundleExecutable($exe) 이 번들에 없거나 실행 권한이 없다"
  lipo -archs "$app/Contents/MacOS/$exe" | grep -qw arm64 || die "arm64 이진이 아니다"
  codesign --verify --deep --strict "$app"
}

MODE="${1:-}"
case "$MODE" in
build)
  BIN="${2:-$CLIENT/target/release/pytmux-gui}"
  OUT="${3:-$CLIENT/build}"
  ICNS="$CLIENT/crates/gui/assets/pytmux.icns"
  NOTICES="$CLIENT/THIRD-PARTY-NOTICES.md"
  LICENSE="$REPO/LICENSE"
  for f in "$BIN" "$ICNS" "$NOTICES" "$LICENSE"; do
    [ -f "$f" ] || die "입력이 없다 ($f)"
  done
  VERSION="$(sed -n 's/^version *= *"\(.*\)"/\1/p' "$CLIENT/crates/gui/Cargo.toml" | head -1)"
  [ -n "$VERSION" ] || die "crates/gui/Cargo.toml 에서 version 을 못 읽었다"
  mkdir -p "$OUT"
  STAGE="$OUT/.$NAME.tmp"
  APP="$STAGE/$NAME"
  rm -rf "$STAGE"
  mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
  cp "$BIN" "$APP/Contents/MacOS/pytmux-gui"
  chmod 755 "$APP/Contents/MacOS/pytmux-gui"
  cp "$ICNS" "$APP/Contents/Resources/pytmux.icns"
  # 재배포 고지(pytmux-193) — 번들은 고지와 라이선스를 품고 나간다.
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
  # 복사가 남긴 확장속성(격리 등)은 서명을 깬다 — 서명 전에 걷는다.
  xattr -cr "$APP"
  codesign --force --deep -s - "$APP"
  verify "$APP"
  rm -rf "${OUT:?}/$NAME"
  mv "$APP" "$OUT/$NAME"
  rmdir "$STAGE"
  echo "make_app_bundle: $OUT/$NAME ($VERSION)"
  ;;
zip)
  APP="${2:-$CLIENT/build/$NAME}"
  ZOUT="${3:-$CLIENT/target/app}"
  [ "$(basename "$APP")" = "$NAME" ] || die "번들 이름이 $NAME 가 아니다: $APP"
  verify "$APP"
  mkdir -p "$ZOUT"
  rm -f "$ZOUT/$ZIP"
  ditto -c -k --sequesterRsrc --keepParent "$APP" "$ZOUT/$ZIP"
  echo "make_app_bundle: $ZOUT/$ZIP"
  ;;
*)
  echo "쓰는 법: make_app_bundle.sh build [이진] [출력 디렉터리] | zip [번들] [zip 디렉터리]" >&2
  exit 2
  ;;
esac
