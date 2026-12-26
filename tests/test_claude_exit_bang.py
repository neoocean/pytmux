"""pytmux-679 — Claude 패널에서 `exit!`+Enter 로 Claude 를 끝내고 셸까지 exit 한다.

기능 `claude.exitbang` 이 `featurecalls_io.server_input_filter`(pytmux-809 S10 — 종전 레지스트리 훅)로 Enter 를 입력칸 지우기로
바꾸고 `/exit` 를 주입한 뒤, 셸 복귀가 확정되면 `exit\\r` 를 1회 쓴다.

되돌리면 실패해야 하는 오라클:
  · 코어 호출부(serverio._handle_input 의 featurecalls_io.server_input_filter)를 지우면
      → test_exit_bang_quits_claude_through_the_real_input_path 실패
  · 문장 중간 `exit!`·Claude 아닌 패널·sync 창·화면 입력칸 불일치에도 동작하면
      → test_*_passes_through 실패
  · 셸 복귀 확정 전에 `exit` 를 쓰면 / 두 번 쓰면 → test_shell_exit_fires_once_after_claude_really_exited 실패
  · 사용자 입력·만료로 예약을 안 거두면 → test_user_input_disarms · test_arm_expires 실패
"""
import base64
import time

import harness  # noqa: F401  (스위트 공통 부트스트랩)

from pytmuxlib import featurecalls_io, serverio
from pytmuxlib.claude import exitbang as _XB   # 기능 모듈(종전 레지스트리에서 꺼내던 `PLUGIN`)
from pytmuxlib.model import Pane
from pytmuxlib.server import Server, ServerClaudeMixin

_MIXINS = (ServerClaudeMixin,)   # Server 의 정적 베이스(pytmux-803 S04)


class _FakePty:
    def __init__(self):
        self.written = []

    def write(self, data):
        self.written.append(bytes(data))


class _Loop:
    """call_later 를 모았다가 테스트가 손으로 돌린다."""

    def __init__(self):
        self.calls = []

    class _Handle:
        def __init__(self):
            self.cancelled = False

        def cancel(self):
            self.cancelled = True

    def call_later(self, delay, fn, *args):
        h = self._Handle()
        self.calls.append((delay, fn, args, h))
        return h

    def run_all(self):
        calls, self.calls = self.calls, []
        for _d, fn, args, h in calls:
            if not h.cancelled:
                fn(*args)


class _Window:
    def __init__(self, pane):
        self.active_pane = pane
        self._panes = [pane]
        self.sync = False

    def panes(self):
        return self._panes

    def pane_by_id(self, pid):
        return next((p for p in self._panes if p.id == pid), None)


class _Tab:
    def __init__(self, window):
        self.window = window


class _Session:
    def __init__(self, pane):
        self.tabs = [_Tab(_Window(pane))]
        self.popup = None

    @property
    def active_window(self):
        return self.tabs[0].window


class _Client:
    def __init__(self, sess):
        self.session = sess


class _Server(serverio.ServerIOMixin, *_MIXINS):
    """`_handle_input` 과 claude-code 믹스인만 빌린 최소 서버. 셸 복귀·입력칸 판정은 손으로 세운다."""

    def __init__(self):
        # 레지스트리(`self.plugins`)를 안 건넨다 — 입력 경로는 `featurecalls_io` 를 직접
        # 부른다(pytmux-809 S10). 남은 레지스트리 호출이 있으면 여기서 AttributeError 로 운다.
        self.loop = _Loop()
        self.clients = []
        self.exited = False
        self.composer = None

    _reset_view = Server._reset_view

    def _session_of_pane(self, pane):
        return None                 # 붙은 세션이 없다 — status 방송은 여기서 안 잰다

    def _claude_really_exited(self, pane):
        return self.exited

    def _claude_composer_text(self, pane):
        return self.composer


def _setup(claude="idle"):
    p = Pane(pid=0, fd=-1, cols=80, rows=24)
    p.pty = _FakePty()
    p._claude = claude
    p._hdr_claude = bool(claude)
    srv = _Server()
    sess = _Session(p)
    return srv, sess, p, _Client(sess)


def _type(srv, client, pane, data: bytes):
    srv._handle_input(client, {"t": "input", "pane": pane.id,
                               "data": base64.b64encode(data).decode()})


def _type_keys(srv, client, pane, text: str):
    for ch in text:
        _type(srv, client, pane, ch.encode())


def test_plugin_is_discovered():
    from pytmuxlib import features
    assert _XB.NAME == "claude-exit-bang" and _MIXINS, "claude-exit-bang·claude-code 전제"
    assert _XB.__name__ in features.FEATURE_PACKAGES, "exit-bang 이 실리는 기능 목록에 없다"


def test_exit_bang_quits_claude_through_the_real_input_path():
    srv, sess, p, c = _setup()
    _type_keys(srv, c, p, "exit!")
    _type(srv, c, p, b"\r")
    w = b"".join(p.pty.written)
    assert w == b"exit!" + b"\x7f" * 5, w        # Enter 는 삼키고 입력칸을 지웠다
    assert getattr(p, "_inbuf", "") == "", "claude-code 누적 버퍼도 비어야 한다"
    assert p._xb_until > time.monotonic(), "셸 exit 예약이 걸려야 한다"
    assert len(srv.loop.calls) == 1
    srv.loop.run_all()
    assert p.pty.written[-1] == b"/exit\r"


def test_batched_frame_is_handled():
    srv, sess, p, c = _setup()
    _type(srv, c, p, b"exit!\r")
    assert b"".join(p.pty.written) == b"exit!" + b"\x7f" * 5
    assert p._xb_until


def _assert_passthrough(srv, p):
    assert p.pty.written[-1] == b"\r", p.pty.written
    assert not p._xb_until
    assert not srv.loop.calls


def test_mid_text_passes_through():
    srv, sess, p, c = _setup()
    _type_keys(srv, c, p, "please exit!")
    _type(srv, c, p, b"\r")
    _assert_passthrough(srv, p)


def test_plain_exit_passes_through():
    srv, sess, p, c = _setup()
    _type_keys(srv, c, p, "exit")
    _type(srv, c, p, b"\r")
    _assert_passthrough(srv, p)


def test_non_claude_pane_passes_through():
    srv, sess, p, c = _setup(claude=None)
    _type_keys(srv, c, p, "exit!")
    _type(srv, c, p, b"\r")
    _assert_passthrough(srv, p)


def test_sync_window_passes_through():
    srv, sess, p, c = _setup()
    sess.active_window.sync = True
    _type_keys(srv, c, p, "exit!")
    _type(srv, c, p, b"\r")
    _assert_passthrough(srv, p)


def test_composer_mismatch_passes_through():
    """누적 버퍼는 `exit!` 인데 화면 입력칸이 다른 글이면(버퍼가 낡았다) 손대지 않는다."""
    srv, sess, p, c = _setup()
    srv.composer = "hello world"
    _type_keys(srv, c, p, "exit!")
    _type(srv, c, p, b"\r")
    _assert_passthrough(srv, p)


def test_composer_lagging_one_char_is_accepted():
    srv, sess, p, c = _setup()
    srv.composer = "exit"                        # 마지막 `!` 가 아직 안 그려졌다
    _type_keys(srv, c, p, "exit!")
    _type(srv, c, p, b"\r")
    assert p._xb_until


def test_shell_exit_fires_once_after_claude_really_exited():
    srv, sess, p, c = _setup()
    _type_keys(srv, c, p, "exit!")
    _type(srv, c, p, b"\r")
    srv.loop.run_all()
    n = len(p.pty.written)
    # claude-code 가 아직 종료를 확정 안 함(_hdr_claude) → 안 쓴다
    srv.exited = True
    _XB.server_scan(srv, sess, sess.active_window)
    assert len(p.pty.written) == n
    # 종료 확정됐지만 fg 가 아직 셸이 아님 → 안 쓴다
    p._hdr_claude = False
    srv.exited = False
    _XB.server_scan(srv, sess, sess.active_window)
    assert len(p.pty.written) == n
    # 셸 복귀 확정 → exit 1회
    srv.exited = True
    p._xb_next_check = 0.0
    _XB.server_scan(srv, sess, sess.active_window)
    assert p.pty.written[n:] == [b"exit\r"]
    assert not p._xb_until
    p._xb_next_check = 0.0
    _XB.server_scan(srv, sess, sess.active_window)
    assert p.pty.written[n:] == [b"exit\r"], "두 번 쓰면 안 된다"


def test_user_input_disarms():
    srv, sess, p, c = _setup()
    _type_keys(srv, c, p, "exit!")
    _type(srv, c, p, b"\r")
    assert p._xb_until
    _type(srv, c, p, b"l")                       # 사용자가 셸에 뭔가 치기 시작했다
    assert not p._xb_until
    p._hdr_claude = False
    srv.exited = True
    _XB.server_scan(srv, sess, sess.active_window)
    assert b"exit\r" not in p.pty.written


def test_typing_during_the_delay_cancels_slash_exit():
    """Enter 를 삼킨 뒤 `/exit` 를 쓰기 전(0.15초)에 사용자가 치면 `/exit` 도 안 나간다."""
    srv, sess, p, c = _setup()
    _type(srv, c, p, b"exit!\r")
    _type(srv, c, p, b"h")
    srv.loop.run_all()
    assert b"/exit\r" not in p.pty.written
    assert not p._xb_until


def test_slash_exit_is_not_sent_if_claude_is_gone():
    srv, sess, p, c = _setup()
    _type(srv, c, p, b"exit!\r")
    p._claude = None                             # 그새 Claude 가 스스로 끝났다(셸 화면)
    srv.loop.run_all()
    assert b"/exit\r" not in p.pty.written
    assert not p._xb_until


def test_untracked_edit_keys_make_the_line_ambiguous():
    """Ctrl+U·화살표는 누적 버퍼가 못 따라간다 — 그 줄에서는 판정하지 않는다."""
    for edit in (b"\x15", b"\x1b[D", b"\t"):
        srv, sess, p, c = _setup()
        _type_keys(srv, c, p, "abc")
        _type(srv, c, p, edit)
        _type_keys(srv, c, p, "exit!")
        _type(srv, c, p, b"\r")
        _assert_passthrough(srv, p)
        # 다음 줄은 다시 판정한다(Enter 가 표시를 지운다)
        p._inbuf = ""
        _type(srv, c, p, b"exit!\r")
        assert p._xb_until, edit


def test_paste_disarms():
    srv, sess, p, c = _setup()
    _type(srv, c, p, b"exit!\r")
    featurecalls_io.server_paste(srv, p, b"ls")    # 서버 `_write_paste` 가 부르는 그 자리
    assert not p._xb_until


def test_arm_expires():
    srv, sess, p, c = _setup()
    _type(srv, c, p, b"exit!\r")
    p._xb_until = time.monotonic() - 1
    p._hdr_claude = False
    srv.exited = True
    _XB.server_scan(srv, sess, sess.active_window)
    assert b"exit\r" not in p.pty.written
    assert not p._xb_until


def test_exit_bang_filter_is_identity_for_non_claude_pane():
    # Claude 패널로 확정되지 않은 패널(서버 밖에서 지은 `Pane`)에서는 exit-bang 이 아무것도
    # 안 한다. (종전 앞 단언 «레지스트리에서 exit-bang 을 빼면 입력이 항등» 은 레지스트리와
    # 함께 개념 소멸 — pytmux-812 S13b.)
    p = Pane(pid=0, fd=-1, cols=80, rows=24)
    p._claude = "idle"
    assert _XB.server_input_filter(object(), p, b"exit!\r") == b"exit!\r"
