"""런처가 **어느 서버를 띄우나**(pytmux-1044) — 선택 규칙을 호출부까지 잰다.

    ① `PYTMUX_SERVER_BIN`(이진의 경로) → ② 설정 `set server-impl rust`(이진을 찾아서) → ③ 파이썬

- 기본값은 파이썬이다(설정이 없거나 비었을 때 종전과 **같은 호출**).
- Rust 를 골랐는데 이진이 없으면 **실패한다** — 파이썬으로 조용히 떨어지지 않는다.
- 값을 만드는 함수만 재면 그 값을 붙이는 호출을 지워도 통과한다 — 그래서 `spawn_server` 가
  실제로 띄우는 argv 를 본다.
"""
import contextlib
import os
import tempfile

import harness  # noqa: F401 (sys.path 설정)
import pytmuxlib.launcher as L
from pytmuxlib import keymap


@contextlib.contextmanager
def _env(**kv):
    """환경 변수를 구간에 가둔다(None = 지운다)."""
    saved = {k: os.environ.get(k) for k in kv}
    try:
        for k, v in kv.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        yield
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


envs = []        # 마지막 `_launch` 가 서버에 넘긴 env 들


@contextlib.contextmanager
def _launch(config_text, *, found="/opt/pytmux/pytmux-server", server_bin_env=None):
    """설정 파일 한 편을 세우고 `spawn_server` 가 띄우려는 argv 를 받아 낸다(프로세스는 안 뜬다).

    `found` = `proc.find_server_bin` 이 돌려줄 경로(None 이면 못 찾은 것).
    """
    with tempfile.TemporaryDirectory() as td:
        cfg = os.path.join(td, "config")
        with open(cfg, "w", encoding="utf-8") as f:
            f.write(config_text)
        sock = os.path.join(td, "state", "s.sock")
        spawned, asked = [], []
        envs.clear()

        def find(**kw):
            asked.append(kw)
            return found, ["<힌트 폴더>/pytmux-server", "PATH 의 pytmux-server"]

        def spawn(argv, **kw):
            spawned.append(argv)
            envs.append(kw.get("env"))
            return 4242

        with _env(PYTMUX_CONFIG=cfg, PYTMUX_SERVER_BIN=server_bin_env), \
                harness.patched(L.proc, find_server_bin=find, spawn_detached=spawn):
            yield sock, spawned, asked


def test_default_is_the_python_server():
    """설정이 없거나 `server-impl` 줄이 없으면 파이썬 서버다 — 이진을 찾아보지도 않는다."""
    for text in ("", "# 주석뿐\n", "set mouse on\n", "set server-impl python\n"):
        with _launch(text) as (sock, spawned, asked):
            assert L.server_impl() == "python", text
            assert L.resolve_server_bin() is None, text
            assert L.spawn_server(sock, cold=True) == 4242
            assert len(spawned) == 1 and spawned[0][1].endswith("pytmux.py"), (text, spawned)
            assert spawned[0][-3:] == ["--socket", sock, "server"]
            assert asked == [], "파이썬 서버인데 Rust 이진을 찾았다"


def test_server_impl_rust_launches_the_binary_it_found():
    with _launch("set server-impl rust\n") as (sock, spawned, asked):
        assert L.server_impl() == "rust"
        assert L.spawn_server(sock, cold=True) == 4242
        assert spawned == [["/opt/pytmux/pytmux-server", "--socket", sock, "server"]], spawned
        assert len(asked) == 1
    # 세대 표를 쓰는 길(cold 아님 = attach · start-server · ensure_server)도 같은 것을 띄운다.
    with _launch("set server-impl rust\n") as (sock, spawned, _):
        L.spawn_server(sock, generation=L.ipc.cold_generation(sock))
        assert spawned == [["/opt/pytmux/pytmux-server", "--socket", sock, "server"]], spawned


def test_missing_rust_binary_fails_instead_of_falling_back_to_python():
    """⛔ 못 찾으면 **아무것도 안 띄운다** — 어느 구현이 도는지 모르고 쓰게 하지 않는다."""
    with _launch("set server-impl rust\n", found=None) as (sock, spawned, _):
        try:
            L.spawn_server(sock, cold=True)
        except L.ServerImplError as e:
            msg = str(e)
        else:
            raise AssertionError("Rust 이진이 없는데 서버를 띄웠다")
        assert spawned == [], f"파이썬으로 떨어졌다: {spawned}"
        # 사유에 «어디를 봤나» 와 두 처방이 실린다.
        for needle in ("<힌트 폴더>/pytmux-server", "PATH 의 pytmux-server",
                       "PYTMUX_SERVER_BIN", "set server-impl python"):
            assert needle in msg, (needle, msg)
        # GUI 는 런처 stderr 의 **마지막 줄**만 보인다 — 그 한 줄에 원인과 처방이 다 있어야 한다.
        last = [line for line in msg.splitlines() if line.strip()][-1]
        for needle in ("set server-impl rust", "pytmux-server", "PYTMUX_SERVER_BIN",
                       "set server-impl python"):
            assert needle in last, (needle, last)
        # 기존 호출부가 사유 한 줄로 보고하는 예외 갈래여야 한다.
        assert issubclass(L.ServerImplError, RuntimeError)


def test_ensure_server_reports_the_reason_and_exits():
    """`ensure_server` 는 예외를 안 잡던 호출부다 — 트레이스백이 아니라 사유 한 줄 + rc 1."""
    import io
    with _launch("set server-impl rust\n", found=None) as (sock, spawned, _):
        err = io.StringIO()
        with harness.patched(L.ipc, probe=lambda *a, **k: False), \
                contextlib.redirect_stderr(err):
            try:
                L.ensure_server(sock)
            except SystemExit as e:
                assert e.code == 1, e.code
            else:
                raise AssertionError("서버를 못 띄웠는데 돌아왔다")
        assert spawned == []
        assert "pytmux: 서버 기동 실패" in err.getvalue() and "pytmux-server" in err.getvalue()


def test_the_env_switch_beats_the_config():
    """`PYTMUX_SERVER_BIN` 이 서 있으면 설정을 읽지도 이진을 찾지도 않는다."""
    with _launch("set server-impl rust\n", found=None,
                 server_bin_env="/env/pytmux-server") as (sock, spawned, asked):
        assert L.resolve_server_bin() is None
        L.spawn_server(sock, cold=True)
        assert spawned == [["/env/pytmux-server", "--socket", sock, "server"]], spawned
        assert asked == []
    # 모르는 값이 적혀 있어도 변수가 이긴다(설정 탓에 못 띄우는 일이 없다).
    with _launch("set server-impl bogus\n", server_bin_env="/env/pytmux-server") as (sock, sp, _):
        L.spawn_server(sock, cold=True)
        assert sp[0][0] == "/env/pytmux-server"


def test_an_unknown_value_is_an_error_not_python():
    with _launch("set server-impl rsut\n") as (sock, spawned, asked):
        try:
            L.spawn_server(sock, cold=True)
        except L.ServerImplError as e:
            assert "rsut" in str(e) and "python" in str(e) and "rust" in str(e), str(e)
        else:
            raise AssertionError("모르는 값을 조용히 넘겼다")
        assert spawned == [] and asked == []


def test_the_line_is_read_like_every_other_set_line():
    """마지막 줄이 이긴다 · 밑줄 표기도 받는다 · 대소문자와 공백은 안 가린다 · 주석은 줄이 아니다."""
    cases = {
        "set server-impl rust\nset server-impl python\n": "python",
        "set server-impl python\nset server-impl rust\n": "rust",
        "set server_impl rust\n": "rust",
        "  set   server-impl   RUST  \n": "rust",
        "# set server-impl rust\n": "python",
        "set server-implx rust\n": "python",
    }
    for text, want in cases.items():
        with _launch(text):
            assert L.server_impl() == want, (text, want)


def test_the_launcher_reads_the_same_file_as_the_client():
    """런처와 클라가 서로 다른 설정 파일을 읽으면 `server-impl` 이 «안 먹는다» — 고르는 자리는 하나다."""
    with tempfile.TemporaryDirectory() as td:
        explicit, home = os.path.join(td, "explicit"), os.path.join(td, "home")
        os.makedirs(home)
        with open(os.path.join(home, "config"), "w", encoding="utf-8") as f:
            f.write("set server-impl rust\n")
        # ① $PYTMUX_CONFIG 가 있는 파일이면 그것.
        with open(explicit, "w", encoding="utf-8") as f:
            f.write("set server-impl python\n")
        with _env(PYTMUX_CONFIG=explicit, PYTMUX_HOME=home):
            assert keymap.config_file_for_read() == explicit
            assert keymap.read_set_option("server-impl") == "python"
        # ② 그 변수가 **없는 파일**을 가리키면 건너뛰어 <PYTMUX_HOME>/config.
        with _env(PYTMUX_CONFIG=os.path.join(td, "nope"), PYTMUX_HOME=home):
            assert keymap.config_file_for_read() == os.path.join(home, "config")
            assert keymap.read_set_option("server-impl") == "rust"
            # `load_config` 도 같은 파일을 읽는다(같은 함수를 지난다).
            seen = []
            real = keymap.config_file_for_read
            with harness.patched(keymap, config_file_for_read=lambda *a, **k: (
                    seen.append(1), real(*a, **k))[1]):
                keymap.load_config()
            assert seen, "load_config 가 config_file_for_read 를 안 지난다"
        # ③ 값 하나만 읽는 길은 사용자의 홈에 파일을 만들지 않는다(1회 복사를 안 한다).
        empty_home = os.path.join(td, "empty-home")
        os.makedirs(empty_home)
        with _env(PYTMUX_CONFIG=None, PYTMUX_HOME=empty_home):
            keymap.read_set_option("server-impl")
            assert os.listdir(empty_home) == [], os.listdir(empty_home)


def test_the_folder_hint_stops_at_the_launcher():
    """`PYTMUX_SERVER_DIR` 는 런처가 이진을 찾는 데만 쓴다 — 서버(와 패널의 셸)로 새지 않는다."""
    with _env(PYTMUX_SERVER_DIR=os.path.join("X", "bin")):
        for cold in (True, False):
            with _launch("") as (sock, spawned, _):
                if cold:
                    L.spawn_server(sock, cold=True)
                else:
                    L.spawn_server(sock, generation=L.ipc.cold_generation(sock))
                assert len(envs) == 1 and envs[0] is not None, envs
                assert "PYTMUX_SERVER_DIR" not in envs[0], cold
                # 런처 자신의 환경은 그대로다(찾을 때는 그 값을 본다).
                assert os.environ["PYTMUX_SERVER_DIR"] == os.path.join("X", "bin")
                assert L.proc.server_bin_candidates()[0].startswith(os.path.join("X", "bin"))
