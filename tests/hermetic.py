"""스위트 위생(hermetic) — «거두면 오히려 새는» env 를 **세우는** 자리.

`PYTMUX_HOME`·`NO_COLOR` 는 거두는 것이 맞다(`run.py` §위생 · `harness.server_only`).
그런데 설정 파일만은 **거두면 안 된다**. 탐색 차례가

    인자 경로 → `$PYTMUX_CONFIG` → `$PYTMUX_HOME/config`
              → `$XDG_CONFIG_HOME/pytmux/config` → `~/.pytmux.conf`

라서(`pytmuxlib/keymap.py::load_config`), `PYTMUX_HOME` 을 거두면 **두 번째 자리가
사라져 곧장 세 번째 = 사용자의 진짜 설정 파일**로 떨어진다. 위생을 지키려던 한 줄이
오히려 진짜 파일로 가는 길을 연다(pytmux/pytmux-135).

값은 두 방향 모두다.

  · **읽기** — 이 상자의 `~/.config/pytmux/config` 에 `set inactive-dim off` 가 있으면
    스위트는 **다른 상자와 다른 값으로** 돈다. CI 는 그 파일이 없어 초록이라, 로컬에만
    나는 거짓 실패/거짓 통과가 되고 원인이 코드에 없다.
  · **쓰기** — `keymap.config_path_for_write()` 는 같은 후보 순서를 쓴다. 클라의
    `:settings` 경로를 지나는 테스트가 `path` 를 명시하지 않으면 `set_config_option`
    이 **사용자 파일에 줄을 박는다.**

같은 함정이 Rust 쪽에는 이미 사고로 기록돼 있다(`client/CLAUDE.md` 사고 2026-08-04):
스크래치 홈에 `config` 를 안 만들었더니 GUI 가 사용자의 진짜 설정을 읽고 **썼고**,
그 다음 `cargo test -p gui` 에서 배지 자리 오라클 둘이 떨어졌다. 제품도 테스트도
멀쩡한데 **환경이 실패를 만든** 부류라 원인을 코드에서 찾으면 한참 헤맨다.

처방은 그 문서가 적어 둔 것과 같다 — **빈 파일을 하나 만들어 `PYTMUX_CONFIG` 로
가리킨다.** 빈 파일이면 `load_config` 가 기본값 그대로 돌아오고, 쓰기도 그 파일로 간다.

⚠ 이 모듈은 **무거운 것을 import 하지 않는다**(os·tempfile 뿐). `run.py` 의 위생
블록은 `pytmuxlib` 을 물기 **전에** 돌아야 하고, 그 자리에서 하는 import 가 매달리면
스위트가 첫 출력도 없이 멈추던 자리이기 때문이다(`run.py` §_STARTUP_TIMEOUT).
"""
import os
import tempfile

# 이 프로세스(와 그 자식들)에서 이미 격리를 세웠다는 표식. `run.py` 와 `harness.py`
# 둘 다 부르지만 파일은 **한 장**이면 되고, `test_ptyshot` 처럼 자식 프로세스를 띄우는
# 테스트에서는 그 자식이 부모의 파일을 그대로 물려받아야 한다(env 상속).
_MARK = "PYTMUX_TEST_CONFIG_ISOLATED"

_HEADER = (
    "# pytmux 테스트 스위트가 만든 빈 설정 파일(tests/hermetic.py).\n"
    "# 스위트가 사용자의 ~/.config/pytmux/config 를 읽지도 쓰지도 않게 하는 자리다.\n"
)


def isolate_config() -> str:
    """`PYTMUX_CONFIG` 를 **빈 임시 파일로 세운다**(거두는 것이 아니라 세우는 것 —
    거두면 또 사용자의 진짜 파일로 떨어진다). 세운 경로를 돌려준다.

    멱등: 이미 이 프로세스(또는 부모)가 세웠으면 그 경로를 그대로 돌려준다.
    ⛔ 개발자 셸이 `PYTMUX_CONFIG` 를 export 해 뒀어도 **덮어쓴다** — `PYTMUX_HOME`
    을 무조건 거두는 것과 같은 규율이다. 그 값을 존중하면 위생이 셸 상태에 달린다.
    """
    cur = os.environ.get("PYTMUX_CONFIG")
    if os.environ.get(_MARK) == "1" and cur and os.path.isfile(cur):
        return cur
    path = os.path.join(tempfile.mkdtemp(prefix="pytmux-test-config-"), "config")
    with open(path, "w", encoding="utf-8") as f:
        f.write(_HEADER)
    os.environ["PYTMUX_CONFIG"] = path
    os.environ[_MARK] = "1"
    return path


# 같은 모양의 두 번째 자리(pytmux/pytmux-777): Unix 에서 `issue_pane_context._key_path()` 는
# `PYTMUX_HOME` 이 없으면 `$XDG_STATE_HOME`(없으면 `~/.local/state`)/pytmux 로 간다. 위생이
# `PYTMUX_HOME` 을 거두므로 시험 서버가 **사용자의 진짜 `issue-context.key`** 를 읽고, 없으면
# 만들었다(serverio 기동의 `load_install_key(create=True)`). 그 변수를 쓰는 곳은 그 함수
# 하나뿐이라 세워도 다른 경로를 안 바꾼다.
_STATE_MARK = "PYTMUX_TEST_STATE_ISOLATED"


def isolate_state_home() -> str:
    """`XDG_STATE_HOME` 을 **빈 임시 디렉터리로 세운다**. 규칙은 `isolate_config` 와 같다 —
    멱등(부모가 세웠으면 그대로) · 셸이 export 한 값도 덮어쓴다."""
    cur = os.environ.get("XDG_STATE_HOME")
    if os.environ.get(_STATE_MARK) == "1" and cur and os.path.isdir(cur):
        return cur
    path = tempfile.mkdtemp(prefix="pytmux-test-state-")
    os.environ["XDG_STATE_HOME"] = path
    os.environ[_STATE_MARK] = "1"
    return path


# 셋째 자리(pytmux/pytmux-830): **런타임 상태 디렉터리**. `ipc.default_state_dir()` 는
# `PYTMUX_HOME` 이 없으면 Windows `%LOCALAPPDATA%\pytmux`, POSIX `$XDG_RUNTIME_DIR`(없으면
# `/tmp/pytmux-<uid>`)로 간다 — 위생이 `PYTMUX_HOME` 을 거두므로 그 자리가 곧 **사용자의
# 라이브 서버 상태 디렉터리**다(포트·토큰 파일). 종전에는 `harness.server_only()` 가
# **부를 때마다** env 를 돌려 막았을 뿐이라, 그 전에 기본 엔드포인트를 푸는 시험(중첩 attach
# 가드 · `Server(ipc.default_endpoint())` · 토큰 DB 자리)이 라이브 자리를 보고 만들고 ACL 을
# 조였다. 두 변수를 **같은 스크래치 한 벌**로 기동 때 세운다(설정해도 무해한 쪽까지 둘 다 —
# `PYTMUX_TEST_TCP=1` 리허설처럼 플랫폼과 다른 축을 타는 시험이 있다).
_RUNTIME_MARK = "PYTMUX_TEST_RUNTIME_ISOLATED"
RUNTIME_KEYS = ("LOCALAPPDATA", "XDG_RUNTIME_DIR")
#: 이 프로세스가 처음 덮기 **직전**의 값(= 사용자의 진짜 자리). 시험이 «겹치지 않는다» 를 잰다.
REAL_RUNTIME = {}


def isolate_runtime_dir() -> str:
    """`LOCALAPPDATA`·`XDG_RUNTIME_DIR` 를 **같은 빈 임시 디렉터리로 세운다**. 규칙은
    `isolate_config` 와 같다 — 멱등(부모가 세웠으면 그대로) · 셸이 export 한 값도 덮어쓴다."""
    cur = os.environ.get("XDG_RUNTIME_DIR")
    if (os.environ.get(_RUNTIME_MARK) == "1" and cur and os.path.isdir(cur)
            and all(os.environ.get(k) == cur for k in RUNTIME_KEYS)):
        return cur
    for k in RUNTIME_KEYS:
        REAL_RUNTIME.setdefault(k, os.environ.get(k))
    path = tempfile.mkdtemp(prefix="pytmux-test-runtime-")
    for k in RUNTIME_KEYS:
        os.environ[k] = path
    os.environ[_RUNTIME_MARK] = "1"
    return path


def _inside(path, root):
    path, root = os.path.realpath(path), os.path.realpath(root)
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def assert_runtime_isolated(scratch: str) -> str:
    """기본 상태 디렉터리·엔드포인트가 `scratch` 안으로 풀리는지 **시끄럽게** 단언한다
    (어긋나면 RuntimeError — 러너는 첫 시험 전에 죽는다). 풀린 상태 디렉터리를 돌려준다.

    ⛔ 순서가 요점이다: `default_state_dir()` 는 디렉터리를 **만들고 ACL 을 조이는**
    부작용이 있어, 그것을 불러 놓고 «밖이었다» 를 알면 이미 라이브 자리를 만진 뒤다.
    그래서 env 만 보는 사전 점검을 먼저 하고, 통과했을 때만 실제 해석을 부른다."""
    def fail(why):
        raise RuntimeError(f"pytmux-830 시험 격리 실패 — {why} (스크래치 {scratch}). "
                           "사용자의 라이브 서버 상태 디렉터리를 밟을 수 있어 멈춘다.")
    if os.environ.get("PYTMUX_HOME"):
        fail(f"PYTMUX_HOME={os.environ['PYTMUX_HOME']} 이 서 있다(그러면 아래 변수는 안 읽힌다)")
    for k in RUNTIME_KEYS:
        v = os.environ.get(k)
        if not v or not _inside(v, scratch):
            fail(f"{k}={v!r} 가 스크래치 밖")
    from pytmuxlib import ipc      # 지연 import — 이 모듈은 무거운 것을 안 문다(머리말)
    if ipc.pytmux_home() is not None:
        fail("ipc.pytmux_home() 이 None 이 아니다")
    state = ipc.default_state_dir()
    if not _inside(state, scratch):
        fail(f"default_state_dir()={state}")
    tok = ipc.token_path(ipc.default_endpoint())
    if not _inside(tok, scratch):
        fail(f"기본 엔드포인트 토큰 자리={tok}")
    return state
