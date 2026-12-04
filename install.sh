#!/bin/sh
# pytmux 설치 — 의존성을 설치하고, 어디서든 `pytmux` 로 실행되도록 PATH 상의
# 디렉터리에 얇은 래퍼 스크립트를 만든다. 래퍼는 이 저장소의 pytmux.py
# 절대경로를 가리키므로 저장소를 옮기지 않는 한 그대로 동작한다.
# (POSIX 에서는 python3 이 표준이라 Windows 같은 `python` shim 은 불필요.)
#
# 사용법:
#   ./install.sh            # 의존성 설치 + 기본 위치(~/.local/bin)에 래퍼 설치
#   ./install.sh DIR        # DIR 에 설치(예: /usr/local/bin)
#   BIN=pytmux2 ./install.sh   # 다른 이름으로 설치
#   SKIP_DEPS=1 ./install.sh   # 의존성 설치 건너뜀
#
# Mac 링크 수신: office1 인수 후 PYTMUX_ISSUE_FOCUS=1 ./install.sh
# 이슈 웹에서 기기 승인 후 ~/Library/Application Support/pytmux/issue-focus.json 에
# origin(HTTPS), deviceCredential 을 적고 chmod 600 으로 보호한다.
# 제거: ./uninstall.sh (같은 인자 규칙), Mac 수신기만: ./uninstall.sh --issue-focus-only
set -eu

# 이 스크립트(=저장소 루트)의 절대경로.
REPO="$(cd "$(dirname "$0")" && pwd)"
ENTRY="$REPO/pytmux.py"
BIN="${BIN:-pytmux}"
DIR="${1:-$HOME/.local/bin}"
TARGET="$DIR/$BIN"

if [ ! -f "$ENTRY" ]; then
  echo "오류: 진입점을 찾을 수 없습니다: $ENTRY" >&2
  exit 1
fi

# 인터프리터는 **절대경로로 고정**한다(PYTHON 으로 지정 가능).
# 종전 래퍼는 `exec python3 ...` 였는데, 그러면 실행 시점의 PATH 가 고른 python3 로
# 돌아간다 — 의존성을 설치한 인터프리터와 다를 수 있다. 실측(2026-07-28): 원격
# 호스트의 homebrew `python3` 가 3.13→3.14 로 옮겨가 requirements 없는 인터프리터를
# 가리켰고, 그 뒤 원격 탭이 "서버 자동 기동 실패" 로 열리지 않았다(데몬이
# ModuleNotFoundError 로 즉사). 비대화식 ssh 처럼 PATH 가 다른 경로에서 특히 잘 터진다.
PY="${PYTHON:-}"
if [ -n "$PY" ]; then
  command -v "$PY" >/dev/null 2>&1 || { echo "오류: PYTHON=$PY 를 실행할 수 없습니다." >&2; exit 1; }
  PY="$(command -v "$PY")"
elif command -v python3 >/dev/null 2>&1; then
  PY="$(command -v python3)"
fi

have_py3=0
if [ -n "$PY" ]; then
  have_py3=1
  echo "인터프리터: $PY ($("$PY" -c 'import sys;print(sys.version.split()[0])' 2>/dev/null))"
else
  echo "경고: python3 를 PATH 에서 찾지 못했습니다. 설치는 계속하지만 실행 시 필요합니다." >&2
  PY=python3          # 폴백: 래퍼는 종전대로 PATH 조회에 맡긴다
fi

# 의존성 설치.
if [ "${SKIP_DEPS:-0}" != "1" ] && [ "$have_py3" = "1" ] && [ -f "$REPO/requirements.txt" ]; then
  echo "의존성 설치: $PY -m pip install -r requirements.txt"
  "$PY" -m pip install -r "$REPO/requirements.txt" || \
    echo "경고: 의존성 설치 실패. 수동 실행: \"$PY\" -m pip install -r \"$REPO/requirements.txt\"" >&2
fi

# 바이트코드 사전컴파일(A5): 설치 시 .pyc 를 미리 만들어 첫 실행이 컴파일을 지불하지
# 않게 한다(attach cold import 단축, 런타임 동작 불변·패키징만). 실패해도 설치는 계속
# (런타임이 어차피 lazily 컴파일하므로 치명적이지 않음).
if [ "$have_py3" = "1" ] && [ -d "$REPO/pytmuxlib" ]; then
  echo "바이트코드 사전컴파일: $PY -m compileall pytmuxlib"
  "$PY" -m compileall -q "$REPO/pytmuxlib" "$ENTRY" || \
    echo "경고: 사전컴파일 실패(무시 가능 — 첫 실행 시 자동 컴파일됨)." >&2
fi

mkdir -p "$DIR"
cat > "$TARGET" <<EOF
#!/bin/sh
# pytmux 런처 — install.sh 가 생성. 진입점: $ENTRY
# 인터프리터는 설치 시점에 고정한다(PATH 가 다른 python3 를 고르면 서버 데몬이
# 의존성 없이 떠 조용히 죽는다 — install.sh 주석 참조).
exec "$PY" "$ENTRY" "\$@"
EOF
chmod +x "$TARGET"

echo "설치 완료: $TARGET -> $ENTRY"

register_issue_focus() (
  focus_sources="$REPO/tools/pytmux-focus-macos"
  apps="$HOME/Applications"
  app="$apps/Pytmux Focus.app"
  launcher="$(cd "$DIR" && pwd -P)/$BIN"
  lsregister=/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister

  if [ "$have_py3" != 1 ] || [ ! -x "$lsregister" ] ||
     ! /usr/bin/xcode-select -p >/dev/null 2>&1; then
    echo "pytmux 링크 수신기 설치에는 Python과 Xcode Command Line Tools가 필요합니다." >&2
    exit 1
  fi
  case "$PY" in
    /*) interpreter="$PY" ;;
    *) interpreter="$(cd "$(dirname "$PY")" && pwd -P)/$(basename "$PY")" ;;
  esac

  mkdir -p "$apps" || exit 1
  stage="$(mktemp -d "$apps/.pytmux-focus.XXXXXXXX")" || exit 1
  trap 'if [ ! -d "$stage/previous.app" ] || [ "${registered:-0}" = 1 ]; then rm -rf "$stage"; fi' 0
  bundle="$stage/Pytmux Focus.app"
  contents="$bundle/Contents"
  mkdir -p "$contents/MacOS" "$contents/Resources" || exit 1
  /usr/bin/xcrun swiftc -parse-as-library -framework AppKit \
    "$focus_sources/FocusReceiver.swift" -o "$contents/MacOS/FocusReceiver" || exit 1
  cp "$focus_sources/Info.plist" "$contents/Info.plist" || exit 1
  printf '%s' "$launcher" > "$contents/Resources/launcher" || exit 1
  printf '%s' "$interpreter" > "$contents/Resources/python" || exit 1
  printf '%s' "$ENTRY" > "$contents/Resources/entry" || exit 1

  if [ -e "$app" ] || [ -L "$app" ]; then
    resources="$app/Contents/Resources"
    if [ -L "$app" ] || ! cmp -s "$resources/launcher" "$contents/Resources/launcher" ||
       ! cmp -s "$resources/entry" "$contents/Resources/entry" ||
       [ "$(/usr/libexec/PlistBuddy -c 'Print CFBundleIdentifier' "$app/Contents/Info.plist" 2>/dev/null)" != org.pytmux.issue-focus ]; then
      echo "다른 설치의 Pytmux Focus.app 등록을 유지합니다." >&2
      exit 1
    fi
    mv "$app" "$stage/previous.app" || exit 1
  fi
  if mv "$bundle" "$app"; then
    if "$lsregister" -f "$app"; then
      registered=1
      echo "pytmux 링크 수신기 등록 완료: $app"
      exit 0
    fi
    "$lsregister" -u "$app" 2>/dev/null
    mv "$app" "$stage/failed.app" || exit 1
  fi
  if [ -d "$stage/previous.app" ]; then
    mv "$stage/previous.app" "$app" || exit 1
    "$lsregister" -f "$app"
  fi
  exit 1
)

if [ "$(uname -s)" = Darwin ] && [ "${PYTMUX_ISSUE_FOCUS:-0}" = 1 ]; then
  register_issue_focus || {
    echo "pytmux 링크 수신기 등록 실패. 이슈 상세에서 계속 읽을 수 있습니다." >&2
    exit 1
  }
fi

# 설치 검증: 래퍼가 쓸 **바로 그 인터프리터**로 서버 의존성이 import 되는지 본다.
# 여기서 잡지 못하면 다음 실패 지점은 "attach 는 되는데 서버가 안 뜬다" 라 진단이
# 훨씬 비싸다(특히 ssh 원격 탭).
if [ "$have_py3" = "1" ]; then
  if ! "$PY" -c 'import pyte, wcwidth, textual' >/dev/null 2>&1; then
    echo "경고: 이 인터프리터에서 의존성 import 에 실패했습니다 — 서버가 뜨지 않습니다." >&2
    echo "      설치: \"$PY\" -m pip install -r \"$REPO/requirements.txt\"" >&2
  fi
fi

# DIR 이 PATH 에 없으면 안내.
case ":$PATH:" in
  *":$DIR:"*) ;;
  *)
    echo
    echo "주의: $DIR 가 PATH 에 없습니다. 셸 설정(예: ~/.zshrc)에 추가하세요:"
    echo "  export PATH=\"$DIR:\$PATH\""
    ;;
esac
