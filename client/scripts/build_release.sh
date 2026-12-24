#!/bin/sh
# 배포용 이진을 굽는다 — `build/` 에 넣을 것을 만드는 **유일한 길**.
#
# ★ 굽는 것은 둘이다(pytmux-1044): GUI `pytmux-gui` 와 Rust 서버 `pytmux-server`.
#   `PYTMUX_RELEASE` 로 고른다 — `all`(기본 · 둘 다) · `gui` · `server`.
#   서버는 **맨 이진** `build/pytmux-server-<플랫폼>` 으로 놓는다. 맥에서도 `.app` 번들에 넣지
#   않는다 — 번들 안 파일은 서명이 봉인해서, 서버만 다시 구워도 번들을 다시 서명해야 하고 그러면
#   GUI 이진(25MB)의 서명 바이트까지 바뀐다(까닭 전문 = `build/README.md` §Rust 서버).
#
# 손으로 `cargo build --release -p gui` 를 돌리면 안 되는 이유가 하나 있다. rustc 는
# 패닉 위치·`file!()` 을 위해 **컴파일 시점의 절대경로를 이진에 박는다.** 그 경로에는
# 이 상자의 계정과 워크스페이스 구조가 그대로 들어간다 — 2026-08-01 실측:
#
#   pytmux-gui-macos-arm64      /Users/<계정>/p4/... 16건 · /Users/<계정>/.cargo 329건
#   pytmux-gui-windows-x64.exe  <드라이브>:\<depot 루트>\... 21건 · C:\Users\<계정>\.cargo 1013건
#
# (위 경로를 자리표시자로 적는 것은 멋이 아니다 — 실제 문자열을 적으면 이 파일 자신이
# `scripts/check_mirror.py` ⑤ 에 걸린다. 게이트에 예외를 뚫는 대신 문서가 모양만 적는다.)
#
# `build/` 는 2026-08-01(p4 69022)부터 **공개 git 미러에 함께 올라간다.** 이진은 개정마다
# 통째로 새 blob 이라 한 번 푸시하면 히스토리에서 빼는 길이 history rewrite 뿐이다 —
# 되돌릴 수 없는 방향이므로 굽는 자리에서 막는다. `--remap-path-prefix` 로 두 뿌리
# (워크스페이스 · cargo 홈)를 중립 이름으로 바꾼다. 이것은 **경로 문자열만** 바꾸며
# 파일 접근에는 영향이 없다(백트레이스는 `/pytmux/client/crates/...` 로 읽힌다).
#
# Windows 는 같은 일을 하는 `build_release.ps1` 을 그 상자에서 돌린다(크로스 컴파일
# 불가 — GUI 는 창·GPU 백엔드를 실제로 링크한다. `build/README.md` 참조).

set -eu

cd "$(dirname "$0")/.."          # client/
CLIENT="$(pwd)"
REPO="$(cd .. && pwd)"

# 무엇을 굽나(머리말). 모르는 값은 **멈춘다** — 오타 하나로 「구웠다」고 믿는 것이 가장 나쁘다.
case "${PYTMUX_RELEASE:-all}" in
all)    BAKE_GUI=1; BAKE_SERVER=1 ;;
gui)    BAKE_GUI=1; BAKE_SERVER=0 ;;
server) BAKE_GUI=0; BAKE_SERVER=1 ;;
*)
    echo "build_release: PYTMUX_RELEASE 는 all · gui · server 중 하나다 (받은 값: $PYTMUX_RELEASE)" >&2
    exit 2
    ;;
esac

# 파이썬을 «어떻게 고르나» 는 저장소에 한 자리다(`scripts/pick_python.sh` 머리말 ·
# pytmux-383). 굽는 자리라 조용한 실패가 특히 나쁘다 — 고지를 안 재고 이진이 나간다.
. "$REPO/scripts/pick_python.sh"

if ! command -v cargo >/dev/null 2>&1; then
    echo "build_release: cargo 를 찾을 수 없다 (PATH 에 ~/.cargo/bin 이 있는지 확인)" >&2
    exit 2
fi

# `.cargo/config.toml` 의 macOS 링크 인자를 여기서 **다시 적는다** — cargo 는 rustflags
# 를 합치지 않고 한 출처만 쓴다(RUSTFLAGS 환경변수 > target.cfg > build). 즉 이 스크립트가
# RUSTFLAGS 를 세우는 순간 config 쪽 값은 통째로 무시된다. 조용히 빠지면 dylib 재배치
# 여지(headerpad)가 사라지므로, 값이 어긋나면 **여기서 멈춘다**.
LINK_ARGS="-Wl,-headerpad_max_install_names"
case "$(uname -s)" in
Darwin)
    if ! grep -q -- "$LINK_ARGS" .cargo/config.toml; then
        echo "build_release: .cargo/config.toml 의 macOS 링크 인자가 바뀌었다." >&2
        echo "  RUSTFLAGS 를 세우면 config 쪽 rustflags 는 통째로 무시된다 —" >&2
        echo "  이 스크립트의 LINK_ARGS 도 같이 고칠 것." >&2
        exit 2
    fi
    EXTRA="-C link-args=$LINK_ARGS"
    ;;
*)
    EXTRA=""
    ;;
esac

case "$(uname -s)/$(uname -m)" in
Darwin/arm64)   OUT=pytmux-gui-macos-arm64 ;;
Darwin/x86_64)  OUT=pytmux-gui-macos-x64 ;;
Linux/x86_64)   OUT=pytmux-gui-linux-x64 ;;
Linux/aarch64)  OUT=pytmux-gui-linux-arm64 ;;
*)
    echo "build_release: 이 플랫폼($(uname -s)/$(uname -m))의 이름 규칙이 없다 —" >&2
    echo "  build/README.md 의 표와 이 case 문에 함께 더할 것." >&2
    exit 2
    ;;
esac
# 서버 이진의 이름은 GUI 것에서 «무엇» 만 바꾼다 — 플랫폼 표를 두 벌 두지 않는다.
OUT_SERVER="pytmux-server-${OUT#pytmux-gui-}"

# cargo 홈은 환경변수가 있으면 그것이 정본이다(CI·격리 빌드가 옮겨 쓴다).
CARGO_ROOT="${CARGO_HOME:-$HOME/.cargo}"
# rustup 홈도 가린다(pytmux-463 · 2026-10-16 실측): 툴체인에 `rust-src` 가 깔린 상자에서는
# rustc 가 표준 라이브러리 경로를 `/rustc/<hash>` 대신 **그 상자의 실경로**
# (`<rustup 홈>/toolchains/<판>/lib/rustlib/src/rust/library/...`)로 박는다 — macOS 상자에서
# 132건이 나와 아래 `check_mirror.py --scan` 이 이진을 거부했다. 없는 상자에서는 무동작이다.
RUSTUP_ROOT="${RUSTUP_HOME:-$HOME/.rustup}"

RUSTFLAGS="--remap-path-prefix=$REPO=/pytmux --remap-path-prefix=$CARGO_ROOT=/cargo --remap-path-prefix=$RUSTUP_ROOT=/rustup $EXTRA"
export RUSTFLAGS

NAMES=""
[ "$BAKE_GUI" = 1 ] && NAMES="$OUT"
[ "$BAKE_SERVER" = 1 ] && NAMES="${NAMES:+$NAMES · }$OUT_SERVER"
echo "build_release: $NAMES"
echo "  워크스페이스 $REPO -> /pytmux"
echo "  cargo 홈     $CARGO_ROOT -> /cargo"

# 내장 서버 런타임(pytmux-739 · macOS 는 pytmux-741) — 파이썬 + pytmuxlib + 서버 의존을 한 덩어리로
# 구워 이진에 싣는다. 이것이 있어야 pytmux·파이썬이 없는 상자에서도 GUI 가 서버를 띄운다.
# macOS arm64 는 `build_runtime.py` 에 판(python-build-standalone)과 정적 링크 고지가 있어 스스로
# 굽는다. ⛔ 못 구우면 **멈춘다**(ps1 과 같다). 다른 플랫폼은 덩어리 판이 없어 런타임 없이 굽는다 —
# 그때 `PYTMUX_GUI_RUNTIME` 이 세워져 있으면 그대로 물려준다(시험용).
RUNTIME_TARGET=""
if [ "$BAKE_GUI" = 1 ]; then
    case "$OUT" in
    pytmux-gui-macos-arm64) RUNTIME_TARGET=macos-arm64; RUNTIME_INTERP="python/bin/python3" ;;
    esac
fi
if [ -n "$RUNTIME_TARGET" ]; then
    PY=$(pick_python) || {
        echo "build_release: 쓸 만한 파이썬 3 을 못 찾았다 — 내장 서버 런타임을 못 굽는다" >&2
        exit 2
    }
    PYTMUX_GUI_RUNTIME="$CLIENT/target/runtime/$RUNTIME_TARGET.bin"
    if ! "$PY" scripts/build_runtime.py --target "$RUNTIME_TARGET" --out "$PYTMUX_GUI_RUNTIME"; then
        echo "build_release: 내장 서버 런타임을 못 구웠다 — 굽지 않는다." >&2
        exit 1
    fi
    export PYTMUX_GUI_RUNTIME
    echo "  내장 런타임 $PYTMUX_GUI_RUNTIME"
elif [ -n "${PYTMUX_GUI_RUNTIME:-}" ]; then
    echo "  내장 런타임 $PYTMUX_GUI_RUNTIME (⚠ 이 플랫폼은 고지를 안 모았다 — 배포하지 말 것)"
fi

# 남은 인자는 cargo 로 넘긴다 — CI 는 `--locked` 를 붙여 Cargo.lock 이 조용히 움직이는
# 것을 막는다(사람이 손으로 구울 때는 대개 안 붙인다).
PACKAGES=""
[ "$BAKE_GUI" = 1 ] && PACKAGES="-p gui"
[ "$BAKE_SERVER" = 1 ] && PACKAGES="$PACKAGES -p server"
# shellcheck disable=SC2086  # 낱말로 쪼개져야 한다(-p gui -p server)
cargo build --release $PACKAGES "$@"

BIN="target/release/pytmux-gui"
BIN_SERVER="target/release/pytmux-server"
BAKED=""
[ "$BAKE_GUI" = 1 ] && BAKED="$BIN"
[ "$BAKE_SERVER" = 1 ] && BAKED="$BAKED $BIN_SERVER"
for b in $BAKED; do
    [ -f "$b" ] || { echo "build_release: $b 이 안 나왔다" >&2; exit 1; }
done

# 굽자마자 **같은 자**로 잰다 — 미러 문턱(`scripts/check_mirror.py` ⑤)이 쓰는 규칙
# 그대로다. 자가 한 벌이라 여기서 통과한 것이 저기서 떨어지는 일이 없다.
# ⛔ **"있나" 가 아니라 "도나" 로 고른다**(pytmux-383) — `command -v` 는 Windows Store
# 별칭을 못 가르고, 그 별칭이 rc 0 으로 끝나는 판에서는 아래 둘이 **아무것도 안 재고**
# 통과한다. 여기서 못 고르면 굽지 않는다.
PY=$(pick_python) || {
    echo "build_release: 쓸 만한 파이썬 3 을 못 찾았다 — 경로 유출·서드파티 고지를 못 쟀다" >&2
    echo "  → 못 쟀으면 통과가 아니다. PYTHON=<경로> 로 지정할 것" >&2
    exit 2
}
# 굽힌 이진에 런타임이 **실제로** 실렸나 — build.rs 가 env 를 못 봤으면 빈 조각이 실린다.
# ⚠ 매직 글자만 찾으면 안 된다 — `proto::bundle::MAGIC` 상수로 이진에 늘 들어 있다. 덩어리
#   머리의 «인터프리터 줄 + 진입점 줄» 은 덩어리에만 있다(ps1 과 같은 자).
if [ -n "$RUNTIME_TARGET" ]; then
    if ! "$PY" -c "import re, sys; sys.exit(0 if re.search(rb'PYTMUXRT1\n[0-9a-f]{16}\n' + re.escape(sys.argv[2].encode()) + rb'\npytmux/pytmux\.py\n', open(sys.argv[1], 'rb').read()) else 1)" "$BIN" "$RUNTIME_INTERP"; then
        echo "build_release: 이진에 내장 서버 런타임이 없다 — build/ 에 넣지 않는다." >&2
        exit 1
    fi
fi
for b in $BAKED; do
    if ! "$PY" "$REPO/scripts/check_mirror.py" --scan "$CLIENT/$b"; then
        echo "build_release: 갓 구운 이진($b)에 이 상자의 경로가 남았다 — build/ 에 넣지 않는다." >&2
        echo "  remap 이 안 먹었다는 뜻이다(cargo 홈이 다른 데 있나? CARGO_HOME 확인)." >&2
        exit 1
    fi
done

# 방금 링크된 서드파티 크레이트가 **전부** 저작권 고지 안에 있나(pytmux-193).
#
# MIT·BSD·ISC·Zlib·Apache-2.0 은 이진 재배포에도 고지 재현을 요구한다 — 이진만 받아 간
# 사람 손에 그 글이 닿아야 한다. 그래서 고지 파일이 이진 **옆에** 간다.
#
# ⛔ 여기서 재는 것은 「고지가 이 이진을 덮나」이지 「고지가 최신인가」가 아니다. 후자는
# 커밋 게이트(`check_licenses.sh`)가 트리플 다섯을 다 펴서 잰다 — 그것을 굽는 자리에도
# 걸면 러너 셋이 글자 한 벌의 동일성에 걸려 릴리스를 통째로 못 낸다.
if ! "$PY" scripts/third_party_notices.py --covers; then
    echo "build_release: 이 이진의 서드파티 고지가 모자라다 — build/ 에 넣지 않는다." >&2
    exit 1
fi

SHIP=""
SHIP_BIN=""
if [ "$BAKE_GUI" = 1 ]; then
case "$OUT" in
pytmux-gui-macos-*)
    # ★ 맥 선빌드는 맨 이진이 아니라 **`.app` 번들**이다(pytmux-849 · 사용자 지시 2026-12-09).
    #   번들 없는 Mach-O 는 Finder 가 «Unix 실행 파일» 로 보고 Terminal.app 안에서 띄운다 —
    #   두 번 누르면 터미널이 먼저 떴다. 조립·ad-hoc 서명·엄격 검증은 `make_app_bundle.sh` 한 자리다.
    sh scripts/make_app_bundle.sh build "$BIN" build
    SHIP="build/$OUT.app"
    SHIP_BIN="$SHIP/Contents/MacOS/pytmux-gui"
    # 서명이 이진을 고쳐 썼다(코드 서명 블록) — 실리는 그 바이트를 같은 자로 한 번 더 잰다.
    if ! "$PY" "$REPO/scripts/check_mirror.py" --scan "$CLIENT/$SHIP_BIN"; then
        echo "build_release: 번들 안 이진에 이 상자의 경로가 남았다 — 지운다." >&2
        rm -rf "$SHIP"
        exit 1
    fi
    ;;
*)
    cp "$BIN" "build/$OUT"
    # ⚠ `cp` 는 **대상이 이미 있으면 대상의 모드를 유지한다** — 갱신할 때마다 실행 권한이
    # 조용히 사라진다(실제로 그랬다: depot filetype 이 `binary` 라 받은 사람이 chmod 를 손으로
    # 해야 했다. 이제 `binary+x` 이고 git 도 100755 로 싣는다). 굽는 자리에서 못박는다.
    chmod +x "build/$OUT"
    SHIP="build/$OUT"
    SHIP_BIN="$SHIP"
    ;;
esac
fi

# Rust 서버(pytmux-1044) — 어느 OS 에서나 맨 이진이다(머리말). 런처는 이 이름으로 찾는다
# (`pytmuxlib/proc.py` `server_bin_candidates`).
if [ "$BAKE_SERVER" = 1 ]; then
    cp "$BIN_SERVER" "build/$OUT_SERVER"
    chmod +x "build/$OUT_SERVER"         # `cp` 는 있던 대상의 모드를 유지한다(위 ⚠ 와 같다)
fi

# 고지를 이진 옆에 둔다. 정본은 `client/THIRD-PARTY-NOTICES.md` 한 벌이고 이것은 그
# 사본이다 — 이진과 **같은 순간에** 놓이므로 배포 디렉터리 안에서 둘의 짝이 맞는다.
# ⚠ 러너 셋이 각자 이 줄을 돌지만 같은 바이트를 복사한다(생성기가 트리플 다섯의
# 합집합을 담아 상자와 무관하게 같은 파일을 낸다 — 그래서 서로의 커밋을 안 덮는다).
cp THIRD-PARTY-NOTICES.md build/THIRD-PARTY-NOTICES.md

if [ -n "$SHIP" ]; then
    echo "build_release: $SHIP ($(wc -c < "$SHIP_BIN" | tr -d ' ') bytes) — p4 edit/add 후 제출할 것"
fi
case "$SHIP" in
*.app) echo "build_release: 번들 안 파일은 서명이 봉인한다 — p4 는 binary(실행 파일은 binary+x)로 담을 것" ;;
esac
if [ "$BAKE_SERVER" = 1 ]; then
    echo "build_release: build/$OUT_SERVER ($(wc -c < "build/$OUT_SERVER" | tr -d ' ') bytes) — p4 는 binary+x 로 담을 것"
fi
echo "build_release: build/THIRD-PARTY-NOTICES.md 도 함께 갱신했다 — 같이 제출할 것"
