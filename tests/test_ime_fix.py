"""한/영 자동 전환 M1(서버) — `ime-fix` 명령(pytmux/pytmux-867).

계약 정본 = `pytmuxlib/ime/fix.py` 머리말 + `protocol.py` «한/영 교정 `ime-fix`». 설계 SSOT =
트래커 문서 `pytmux/ime-autoswitch-on-space-scenario` §4 I2·I3·I4 · §6 · §12.4 실행 골든 X1~X12.

여기서 재는 것(화면 상태 × 요청 → 패널에 간 바이트 · 회신):

  · X1~X12 골든 — 실제 `Pane`(진짜 VT 화면) + 줄편집기 대역 PTY(받은 키를 에코한다) 위에서
    **진짜 명령 디스패치**(`serverio._handle_cmd` → `_CMD_TABLE`)를 지난다.
  · 게이트마다 «에코는 우연히 맞는데 그 게이트만 막는» 경우 + 같은 화면의 대조군(게이트를 풀면
    통과) — 게이트 한 줄을 지우면 그 경우가 운다(에코 대조가 대신 막아 주지 못하게 짰다).
  · I3 불변식 — 모든 거절 갈래에서 `then` 이 정확히 한 번(0 번도 2 번도 아님) 간다.
    뮤테이션 «거절 갈래에서 then 생략» · «통과 갈래에서 then 생략» 에 운다.
  · 입력 줄 세우기(X8) — 실 소켓 · 실 읽기 루프에서 에코를 기다리는 동안 뒤따른 키가 교정 **뒤에**
    쓰인다.
  · 실 PTY — POSIX: `bash --norc`(readline) · `cat`(정규 모드) · `read -s`(에코 꺼짐) · `vim`(alt).
    Windows: `cmd.exe` 줄편집기. 바이트가 아니라 **화면 결과**를 잰다.
"""
import asyncio
import base64
import os
import shutil
import sys
import time
import unicodedata
from types import SimpleNamespace

import harness  # noqa: F401 (경로 설정)
from harness import patched, running_server, wait_for
from pytmuxlib import ipc, pty_backend, serverio
from pytmuxlib.ime import autoswitch, fix
from pytmuxlib.model import Pane
from pytmuxlib.protocol import PROTO_VERSION, read_msg, write_msg
from pytmuxlib.server import Server, ServerClaudeMixin
from pytmuxlib.servercmd import _CMD_TABLE, HANDLED, ServerCmdMixin

BS = fix.BS
SPACE = b" "


# ── 대역 ────────────────────────────────────────────────────────────────────
def _wide(ch: str) -> bool:
    return unicodedata.east_asian_width(ch) in ("W", "F")


class EchoPty:
    """줄편집기 대역 — 받은 키를 기록하고, `echo` 면 (`delay` 초 뒤) 화면에 에코한다.

    readline 처럼 BS 는 마지막 글자 하나를 통째로 지운다(넓은 글자는 두 칸). ⛔ 제품 코드(셀 폭
    계산)를 쓰지 않는다 — 대역이 같은 코드를 쓰면 같은 결함을 함께 가져 오라클이 눈이 먼다."""

    def __init__(self, pane, *, echo=True, delay=0.0, real=None):
        self.pane = pane
        self.echo = echo
        self.delay = delay
        self.buf = []
        self.writes = []
        self._due = []             # 지연 에코 대기열(FIFO — write 의 주석)
        self._real = real          # 실 서버에 끼울 때 — 크기 통지 등 나머지는 진짜 PTY 가 받는다

    def __getattr__(self, name):
        real = self.__dict__.get("_real")
        if real is None:
            raise AttributeError(name)
        return getattr(real, name)

    def write(self, data):
        data = bytes(data)
        self.writes.append(data)
        if not self.echo:
            return
        out = self._edit(data)
        if self.delay:
            # ⛔ 글자마다 `call_later(delay, feed, out)` 를 걸면 순서가 보장되지 않는다 — Windows ×
            # Python<3.13 은 시계 해상도가 15.6ms 라 연달아 건 타이머의 시각이 **같아지고**, 같은 시각
            # 끼리는 asyncio 타이머 힙이 순서를 안 지킨다(실측: `dkssud` 가 `dsduks` 로 에코돼
            # x6·x8 이 3.11·3.12 에서만 상시 실패 · pytmux-937). 진짜 PTY 에코는 순서를 안 바꾸므로
            # 대역도 FIFO 로 낸다 — 어느 타이머가 먼저 깨든 맨 앞 것을 낸다.
            self._due.append(out)
            asyncio.get_running_loop().call_later(
                self.delay, lambda: self.pane.feed(self._due.pop(0)))
        else:
            self.pane.feed(out)

    def _edit(self, data: bytes) -> bytes:
        out = []
        for ch in data.decode("utf-8"):
            if ch == "\x7f":
                if self.buf:
                    w = 2 if _wide(self.buf.pop()) else 1
                    out.append("\b" * w + " " * w + "\b" * w)
            else:
                self.buf.append(ch)
                out.append(ch)
        return "".join(out).encode("utf-8")

    def sent(self) -> bytes:
        return b"".join(self.writes)


class _Window:
    def __init__(self, panes):
        self._panes = list(panes)
        self.active_pane = self._panes[0]
        self.sync = False

    def panes(self):
        return self._panes

    def pane_by_id(self, pid):
        return next((p for p in self._panes if p.id == pid), None)


class _Tab:
    def __init__(self, window):
        self.window = window


class _Session:
    def __init__(self, panes):
        self.tabs = [_Tab(_Window(panes))]
        self.popup = None

    @property
    def active_window(self):
        return self.tabs[0].window


class _Client:
    def __init__(self, sess):
        self.session = sess
        self.remote_view = None
        self.cell_px = None
        self.last_active = 0.0


class _Srv(serverio.ServerIOMixin, ServerCmdMixin, ServerClaudeMixin):
    """`_handle_cmd` · `_handle_input` · 명령표를 빌린 최소 서버. 회신·재동기·릴레이는 기록만 한다."""

    def __init__(self):
        self.loop = asyncio.get_event_loop()
        self.clients = []
        self.replies = []        # (client, msg)
        self.fulls = []          # _send_full 을 받은 클라
        self.relayed = []        # (client, frame)

    _reset_view = Server._reset_view

    def _claude_really_exited(self, pane):
        return False

    def _claude_composer_text(self, pane):
        return None

    async def _send_to(self, c, obj):
        self.replies.append((c, obj))
        return True

    async def _send_full(self, c, **_kw):
        self.fulls.append(c)

    async def _remirror_if_size_changed(self, sess):
        return None

    def remote_relay(self, client, msg):
        self.relayed.append((client, msg))
        return True

    def _remote_link_for(self, client):
        # 광고 없는 옛 상류 = `ime-fix` 를 중계할 수 없다 → G11 거절 갈래(pytmux-961). 중계 갈래는
        # 실 서버 둘로 잰다(`test_ime_fix_remote.py`).
        return SimpleNamespace(server_caps=None, host="h")


class Rig:
    """패널 하나(또는 둘) + 대역 PTY + 최소 서버. 화면은 진짜 VT 파서가 그린다."""

    def __init__(self, cols=40, rows=6, *, echo=True, delay=0.0, prompt="$ "):
        self.pane = Pane(pid=0, fd=-1, cols=cols, rows=rows)
        self.pty = EchoPty(self.pane, echo=echo, delay=delay)
        self.pane.pty = self.pty
        self.other = Pane(pid=0, fd=-1, cols=cols, rows=rows)
        self.other.pty = EchoPty(self.other)
        self.sess = _Session([self.pane, self.other])
        self.srv = _Srv()
        self.client = _Client(self.sess)
        self.srv.clients = [self.client]
        if prompt:
            self.pane.feed(prompt.encode("utf-8"))
        self.mark = 0

    def win(self):
        return self.sess.active_window

    def type(self, text, client=None):
        """클라가 `input` 프레임으로 친 키 — 서버의 진짜 입력 경로를 지난다."""
        for ch in text:
            self.srv._handle_input(client or self.client, {
                "t": "input", "pane": self.pane.id,
                "data": base64.b64encode(ch.encode("utf-8")).decode()})

    def show(self, raw: bytes):
        """패널 앱이 직접 그린 것(에코가 아닌 출력)."""
        self.pane.feed(raw)

    def since(self) -> bytes:
        """마지막 `fix` 뒤로 이 패널 PTY 에 간 바이트."""
        return b"".join(self.pty.writes[self.mark:])

    async def fix(self, expect, replace, then=" ", **kw):
        self.mark = len(self.pty.writes)
        msg = {"t": "cmd", "action": "ime-fix", "pane": kw.pop("pane", self.pane.id),
               "expect": expect, "replace": replace, "then": then, **kw}
        n = len(self.srv.replies)
        await self.srv._handle_cmd(self.client, msg)
        got = self.srv.replies[n:]
        assert len(got) == 1, f"회신이 정확히 하나가 아니다: {got}"
        c, reply = got[0]
        assert c is self.client and reply["t"] == "ime_fix", reply
        assert not self.srv.fulls, "HANDLED 인데 full 재동기가 붙었다"
        return reply

    def row(self, y=None) -> str:
        scr = self.pane.screen
        y = scr.cursor.y if y is None else y
        line = scr.buffer.get(y)
        return "".join(line[x].data for x in range(scr.columns)) if line is not None else ""


def _fix_bytes(n, replace, then=" "):
    return BS * n + replace.encode("utf-8") + then.encode("utf-8")


# ── 계약 모양 ───────────────────────────────────────────────────────────────
def test_the_command_is_a_handled_table_row():
    assert _CMD_TABLE[fix.ACTION][1] == HANDLED
    assert fix.ACTION == "ime-fix" and fix.REPLY == "ime_fix"
    assert "ime-fix" in serverio.server_caps_msg()["actions"], "광고에 없다 — 클라가 못 쓴다"
    assert "ime-fix-check-left" in serverio.server_caps_msg()["caps"]


def test_bs_comes_from_the_key_table():
    """BS 는 백스페이스 키가 평소 내는 바이트(키→바이트 표) — 여기서 새로 박지 않는다(§6.4)."""
    import json
    path = os.path.join(os.path.dirname(fix.__file__), "..", "spec", "key_bytes.json")
    with open(path, encoding="utf-8") as fh:
        assert BS == bytes(json.load(fh)["keys"]["backspace"])


def test_parse_rejects_bad_shapes_but_keeps_then():
    ok, why = fix.parse({"pane": 1, "expect": "dkssud", "replace": "안녕", "then": " "})
    assert why is None and ok.expect == "dkssud" and ok.wait_ms == fix.WAIT_DEFAULT_MS
    for bad in ({"pane": "1", "expect": "a"}, {"pane": True, "expect": "a"},
                {"pane": 1, "expect": ""}, {"pane": 1, "expect": "   "},
                {"pane": 1, "expect": "a\x1b[A"}, {"pane": 1, "expect": "a", "replace": "\r"},
                {"pane": 1, "expect": "é"}, {"pane": 1, "expect": "x" * (fix.MAX_TEXT + 1)},
                {"pane": 1, "expect": "a", "check_left": "true"},
                {"pane": 1, "expect": 7}, "not a dict"):
        assert fix.parse(bad) == (None, "bad"), bad
    assert fix.parse({"pane": 1, "expect": "a", "wait_ms": 10 ** 9})[0].wait_ms == fix.WAIT_MAX_MS
    assert fix.parse({"pane": 1, "expect": "a", "wait_ms": -5})[0].wait_ms == 0
    assert fix.then_of({"then": 3}) == "" and fix.then_of({"then": " "}) == " "


def test_why_vocabulary_is_closed():
    """회신의 why 는 닫힌 어휘다 — 클라(정본·GUI)가 배지 피드백·통계를 이 낱말로 가른다."""
    assert len(set(fix.WHY)) == len(fix.WHY) and fix.WHY[0] == "ok"


# ── §12.4 실행 골든 ─────────────────────────────────────────────────────────
async def test_check_prompt_only_corrects_the_first_word_of_a_shell_prompt():
    for prompt, claude, expected in (("C:>", False, True), ("PS C:>  ", False, True),
                                     ("$ ", False, True), ("# ", False, True), ("% ", False, True),
                                     ("C:>echo ", False, False), ("", False, False),
                                     ("C:>", True, False)):
        r = Rig(prompt=prompt)
        if claude:
            r.pane._claude = "busy"
        r.type("약")
        reply = await r.fix("약", "dir", check_prompt=True)
        assert (reply["ok"], reply["why"]) == (expected, "ok" if expected else "prompt"), (prompt, reply)
        assert r.since() == (_fix_bytes(1, "dir") if expected else b" ")


async def test_check_prompt_candidate_preserves_space_and_can_be_undone():
    tracker = autoswitch.Tracker(autoswitch.MODE_ON)
    assert tracker.text("친 ", can_check_prompt=False) == [{"do": "send", "text": "친 "}]
    assert tracker.text("echo 친 약 ", can_check_prompt=True) == [{"do": "send", "text": "echo 친 약 "}]
    tracker.other()
    r = Rig(prompt="C:>")
    r.type("약")
    _, correction = tracker.text("약 ", can_check_prompt=True)
    assert correction["check_prompt"] and correction["replace"] == "dir"
    reply = await r.fix("약", "dir", check_prompt=True)
    assert reply["ok"] and r.since() == _fix_bytes(1, "dir")
    tracker.result(correction["id"], True)
    undo, = tracker.backspace(BS.decode())
    assert (undo["expect"], undo["replace"], undo["then"]) == ("dir ", "약", " ")
    reply = await r.fix(undo["expect"], undo["replace"], fallback=undo["fallback"])
    assert reply["ok"]
    assert r.since() == _fix_bytes(4, "약")


async def test_check_left_accepts_line_start_space_and_prompt_symbol():
    for prompt in ("", "$ ", "C:\\repo>", "界>"):
        r = Rig(prompt=prompt)
        r.type(BS.decode() * 3)
        r.type("gksrmf")
        reply = await r.fix("gksrmf", "한글", check_left=True)
        assert reply["ok"], (prompt, reply)
        assert r.since() == _fix_bytes(6, "한글")


async def test_check_left_after_undo_and_deletion_on_the_same_prompt():
    r = Rig(prompt="C:>")
    tracker = autoswitch.Tracker(autoswitch.MODE_ON)
    bs = BS.decode()

    async def press(key):
        actions = (tracker.backspace(bs) if key == bs
                   else tracker.text(key, can_check_left=True))
        for action in actions:
            if action["do"] == "send":
                r.type(action["text"])
            elif action["do"] == "fix":
                fields = {name: action[name] for name in
                          ("expect", "replace", "then", "fallback", "id", "check_left")
                          if name in action}
                reply = await r.fix(**fields)
                tracker.result(reply["id"], reply["ok"])
                return reply
            else:
                raise AssertionError(action)

    async def type_word(word):
        for ch in word:
            await press(ch)
        return await press(" ")

    assert (await type_word("gksrmf"))["ok"]
    assert (await press(bs))["ok"]
    for _ in range(7):
        await press(bs)
    assert r.row().rstrip() == "C:>"
    assert (await type_word("gksrmf"))["ok"]
    assert r.since() == _fix_bytes(6, "한글")
    assert r.row().rstrip() == "C:>한글"

    # Leave gk on screen by undoing, then deleting the restored space and suffix.
    assert (await press(bs))["ok"]
    for _ in range(5):
        await press(bs)
    assert r.row().rstrip() == "C:>gk"
    reply = await type_word("rmf")
    assert (reply["ok"], reply["why"], r.since()) == (False, "left", SPACE)
    assert r.row().rstrip() == "C:>gkrmf"


async def test_remote_checks_require_the_upstream_capabilities():
    for field in ("check_left", "check_prompt"):
        await _remote_check_requires_capability(field)


async def _remote_check_requires_capability(field):
    from pytmuxlib.serverremote import ServerRemoteMixin

    capability = "ime-fix-" + field.replace("_", "-")
    for caps, lacks, relay in (
            ({fix.ACTION}, set(), False),
            ({fix.ACTION, capability}, {capability}, False),
            ({fix.ACTION, capability}, set(), True)):
        r = Rig()
        r.client.remote_view = "h"
        link = SimpleNamespace(server_caps=caps, upstream_view_lacks=lacks)
        r.srv._remote_link_for = lambda client: link
        assert (capability in ServerRemoteMixin.relay_lacks(link)) is not relay
        msg = {"action": fix.ACTION, "pane": r.pane.id, "expect": "gksrmf",
               "replace": "한글", "then": " ", field: True}
        await r.srv._handle_cmd(r.client, msg)
        [(_, frame)] = r.srv.relayed
        if relay:
            assert frame == msg and not r.srv.replies
        else:
            assert frame["t"] == "input" and base64.b64decode(frame["data"]) == SPACE
            [(_, reply)] = r.srv.replies
            assert (reply["ok"], reply["why"]) == (False, "remote")


async def test_check_left_refuses_a_partial_word_and_soft_wrap():
    for prefix in ("gk", "1", "_", "한", "界"):
        r = Rig(prompt="")
        r.type(prefix + "rmf")
        reply = await r.fix("rmf", "글", check_left=True)
        assert (reply["ok"], reply["why"], r.since()) == (False, "left", SPACE), prefix
    for prewrap in (False, True):
        r = Rig(cols=8, prompt="")
        r.pane._prewrap_heuristic = prewrap
        r.show(b"12345678\r\n" if prewrap else b"12345678")
        r.type("rmf")
        assert r.pane.screen.cursor.x == 3
        reply = await r.fix("rmf", "글", check_left=True)
        assert (reply["ok"], reply["why"], r.since()) == (False, "wrap", SPACE)


async def test_x1_echo_matches_corrects_in_one_write():
    r = Rig()
    r.type("dkssud")
    reply = await r.fix("dkssud", "안녕")
    assert reply == {"t": "ime_fix", "ok": True, "why": "ok", "pane": r.pane.id}
    assert r.pty.writes[-1] == _fix_bytes(6, "안녕"), "한 번의 쓰기가 아니다"
    assert r.row().rstrip() == "$ 안녕", r.row()


async def test_x2_password_prompt_without_echo_sends_only_the_space():
    r = Rig(echo=False, prompt="Password: ")
    r.type("dkssud")
    reply = await r.fix("dkssud", "안녕", wait_ms=30)
    assert (reply["ok"], reply["why"]) == (False, "echo")
    assert r.since() == SPACE


async def test_x2b_canonical_noecho_blocks_even_if_the_screen_coincides():
    """G3 — 화면이 «우연히» 같아도(앞서 찍힌 글) 정규 모드 + ECHO 꺼짐이면 안 고친다."""
    r = Rig(echo=False)
    r.show(b"dkssud")
    cooked_noecho = fix.TtyModes(canon=True, echo=False, iutf8=True, verase=BS)
    with patched(fix, tty_modes=lambda p: cooked_noecho):
        reply = await r.fix("dkssud", "안녕")
    assert (reply["ok"], reply["why"]) == (False, "noecho") and r.since() == SPACE
    # 대조군: 같은 화면에서 원시 모드(줄편집기 — ECHO·ICANON 둘 다 꺼짐)는 통과한다.
    raw = fix.TtyModes(canon=False, echo=False, iutf8=True, verase=BS)
    with patched(fix, tty_modes=lambda p: raw):
        reply = await r.fix("dkssud", "안녕")
    assert reply["ok"] and r.since() == _fix_bytes(6, "안녕")


async def test_x3_alt_screen_blocks_even_if_echo_matches():
    r = Rig()
    r.show(b"\x1b[?1049h")
    r.type("dkssud")
    reply = await r.fix("dkssud", "안녕")
    assert (reply["ok"], reply["why"]) == (False, "alt") and r.since() == SPACE
    c = Rig()                                         # 대조군(§13 Q2 의 다른 답) — 같은 화면
    c.show(b"\x1b[?1049h")
    c.type("dkssud")
    with patched(fix, ALT_SCREEN_ALLOWED=True):
        reply = await c.fix("dkssud", "안녕")
    assert reply["ok"], reply


async def test_x3b_alt_screen_passes_for_claude_pane():
    """pytmux-963(사용자 결정 ⓐ) — 전체화면 Claude(`tui: fullscreen`)는 대체 화면이지만 고친다.
    판정 값은 `pane._claude`(status `panes_claude[].claude`). Claude 가 아니면(vim 등) 종전대로 `alt`."""
    r = Rig()
    r.show(b"\x1b[?1049h")
    r.pane._claude = "idle"
    r.type("dkssud")
    reply = await r.fix("dkssud", "안녕")
    assert reply["ok"], reply
    assert r.since() == _fix_bytes(6, "안녕")
    for state in ("busy", "interrupted"):
        b = Rig()
        b.show(b"\x1b[?1049h")
        b.pane._claude = state
        b.type("dkssud")
        assert (await b.fix("dkssud", "안녕"))["ok"], state
    c = Rig()                                         # 대조군 — 같은 화면 · Claude 아님
    c.show(b"\x1b[?1049h")
    c.pane._claude = None
    c.type("dkssud")
    reply = await c.fix("dkssud", "안녕")
    assert (reply["ok"], reply["why"]) == (False, "alt") and c.since() == SPACE
    e = Rig()                                         # Claude 여도 에코 대조는 그대로 지킨다
    e.show(b"\x1b[?1049h")
    e.pane._claude = "idle"
    e.type("dkssxx")
    reply = await e.fix("dkssud", "안녕", wait_ms=0)
    assert (reply["ok"], reply["why"]) == (False, "echo") and e.since() == SPACE


async def test_x4_plain_text_after_cursor_blocks():
    r = Rig()
    r.type("dkssud")
    r.show(b" --flag\x1b[7D")                        # 커서 뒤에 보통 글자
    reply = await r.fix("dkssud", "안녕")
    assert (reply["ok"], reply["why"]) == (False, "tail") and r.since() == SPACE


async def test_x5_faint_suggestion_after_cursor_passes():
    for sgr in (b"\x1b[90m", b"\x1b[2m", b"\x1b[38;5;244m", b"\x1b[38;2;128;128;128m"):
        r = Rig()
        r.type("dkssud")
        r.show(sgr + b" --flag\x1b[0m\x1b[7D")
        reply = await r.fix("dkssud", "안녕")
        assert reply["ok"], (sgr, reply)
        assert r.since() == _fix_bytes(6, "안녕")


async def test_box_frame_after_cursor_passes():
    """Claude 입력 상자 `│ > 글 │` — 오른쪽 테두리는 편집할 글이 아니다."""
    r = Rig(prompt="│ > ")
    r.type("dkssud")
    r.show(b"          \xe2\x94\x82\x1b[11D")          # 공백 10 + `│` 뒤 커서를 글 끝으로
    reply = await r.fix("dkssud", "안녕")
    assert reply["ok"], reply


async def test_x6_late_echo_is_awaited():
    r = Rig(delay=0.08)
    r.type("dkssud")
    t0 = time.monotonic()
    reply = await r.fix("dkssud", "안녕", wait_ms=150)
    took = time.monotonic() - t0
    assert reply["ok"], reply
    assert r.since() == _fix_bytes(6, "안녕")
    assert 0.06 <= took < 0.15 + 0.2, took


async def test_x7_echo_never_arrives_within_the_deadline():
    r = Rig(echo=False)
    r.type("dkssud")
    r.show(b"dkssu")                                  # 마지막 글자가 아직 안 왔다
    t0 = time.monotonic()
    reply = await r.fix("dkssud", "안녕", wait_ms=150)
    took = time.monotonic() - t0
    assert (reply["ok"], reply["why"]) == (False, "echo") and r.since() == SPACE
    assert took >= 0.14, f"시한까지 안 기다렸다: {took:.3f}s"


async def test_x9_undo_restores_the_original():
    r = Rig()
    r.type("dkssud")
    assert (await r.fix("dkssud", "안녕"))["ok"]
    assert r.row().rstrip() == "$ 안녕"
    reply = await r.fix("안녕 ", "dkssud", then=" ", fallback="\x7f")
    assert reply["ok"], reply
    assert r.since() == BS * 3 + b"dkssud" + SPACE
    assert r.row().rstrip() == "$ dkssud" and r.pane.screen.cursor.x == len("$ dkssud ")


async def test_x10_undo_after_more_typing_falls_back_to_one_backspace():
    """교정 뒤 `x` 를 쳤으면 되돌리기 창은 닫혔다(클라 몫). 그래도 클라가 되돌리기를 보냈다면 에코
    대조가 막고 `fallback` — 평소 Backspace 하나 — 만 간다."""
    r = Rig()
    r.type("dkssud")
    assert (await r.fix("dkssud", "안녕"))["ok"]
    r.type("x")
    reply = await r.fix("안녕 ", "dkssud", then=" ", fallback="\x7f", wait_ms=20)
    assert (reply["ok"], reply["why"]) == (False, "echo")
    assert r.since() == BS


async def test_x11_cooked_without_iutf8_blocks_hangul_to_english_only():
    r = Rig()
    r.type("ㅣㄴ")
    cooked = fix.TtyModes(canon=True, echo=True, iutf8=False, verase=BS)
    with patched(fix, tty_modes=lambda p: cooked):
        reply = await r.fix("ㅣㄴ", "ls")
        assert (reply["ok"], reply["why"]) == (False, "iutf8") and r.since() == SPACE
        # 대조군 ①: 영문 → 한글 방향은 ASCII 를 지우므로 안전하다.
        r2 = Rig()
        r2.type("dkssud")
        assert (await r2.fix("dkssud", "안녕"))["ok"]
    # 대조군 ②: IUTF8 이 켜져 있으면 한글 → 영문도 된다.
    c = Rig()
    c.type("ㅣㄴ")
    with patched(fix, tty_modes=lambda p: cooked._replace(iutf8=True)):
        reply = await c.fix("ㅣㄴ", "ls")
    assert reply["ok"] and c.since() == _fix_bytes(2, "ls"), reply


async def test_x12_another_client_just_typed_into_the_pane():
    r = Rig()
    other = _Client(r.sess)
    r.srv.clients.append(other)
    r.type("dkssu")
    r.type("d", client=other)                         # 다른 사람이 방금 그 패널에
    reply = await r.fix("dkssud", "안녕")
    assert (reply["ok"], reply["why"]) == (False, "other") and r.since() == SPACE
    c = Rig()                                         # 대조군: 같은 화면 · 창을 닫으면 통과
    c.type("dkssu")
    c.type("d", client=_Client(c.sess))
    with patched(fix, OTHER_CLIENT_MS=-1):
        reply = await c.fix("dkssud", "안녕")
    assert reply["ok"], reply
    c = Rig()                                         # 대조군: 같은 클라가 친 것은 막지 않는다
    c.type("dkssud")
    assert (await c.fix("dkssud", "안녕"))["ok"]


# ── 나머지 게이트 ───────────────────────────────────────────────────────────
async def test_g7_word_across_a_soft_wrap():
    r = Rig(cols=10, prompt="$ abcdef")
    r.type("dkssud")                                  # `$ abcdefdk` | `ssud`
    assert r.pane.screen.cursor.y == 1
    reply = await r.fix("dkssud", "안녕", wait_ms=0)
    assert (reply["ok"], reply["why"]) == (False, "wrap") and r.since() == SPACE


async def test_g8_synchronized_input_blocks():
    r = Rig()
    r.type("dkssud")
    r.win().sync = True
    reply = await r.fix("dkssud", "안녕")
    assert (reply["ok"], reply["why"]) == (False, "sync")
    # 동기화 창의 `then` 은 평소 입력처럼 창의 모든 패널에 간다.
    assert r.since() == SPACE and r.other.pty.sent() == SPACE


async def test_erase_char_mismatch_blocks_in_cooked_mode():
    r = Rig()
    r.type("dkssud")
    with patched(fix, tty_modes=lambda p: fix.TtyModes(True, True, True, b"\x08")):
        reply = await r.fix("dkssud", "안녕")
    assert (reply["ok"], reply["why"]) == (False, "erase")


async def test_g11_remote_view_relays_only_the_space():
    r = Rig()
    r.type("dkssud")
    r.client.remote_view = "host-a"
    reply = await r.fix("dkssud", "안녕")
    assert (reply["ok"], reply["why"]) == (False, "remote")
    assert r.since() == b"", "원격 보기인데 로컬 패널에 썼다"
    (c, frame), = r.srv.relayed
    assert frame["t"] == "input" and base64.b64decode(frame["data"]) == SPACE


async def test_missing_pane_content_dead_and_popup():
    r = Rig()
    r.type("dkssud")
    reply = await r.fix("dkssud", "안녕", pane=987654)
    assert reply["why"] == "pane" and reply["pane"] == 987654
    assert r.since() == SPACE, "그 id 가 없으면 평소 입력처럼 활성 패널로 간다"
    r.pane.content = {"kind": "about"}
    assert (await r.fix("dkssud", "안녕"))["why"] == "content"
    r.pane.content = None
    real, r.pane.pty = r.pane.pty, None
    assert (await r.fix("dkssud", "안녕"))["why"] == "dead"
    r.pane.pty = real
    popup = Pane(pid=0, fd=-1, cols=20, rows=4)
    popup.pty = EchoPty(popup)
    r.sess.popup = {"pane": popup}
    reply = await r.fix("dkssud", "안녕", pane=popup.id)
    assert reply["why"] == "popup" and popup.pty.sent() == SPACE


async def test_bad_request_still_delivers_the_space_and_echoes_the_id():
    r = Rig()
    r.type("dkssud")
    reply = await r.fix("", "안녕", id=41)
    assert (reply["ok"], reply["why"], reply["id"]) == (False, "bad", 41)
    assert r.since() == SPACE


# ── I3 — 스페이스는 정확히 한 번 ─────────────────────────────────────────────
#: 갈래마다 (이름, 화면·상태를 세우는 함수, fix 인자, 패치). 세우는 함수는 같은 상태를 두 벌
#: 만들 수 있어야 한다 — 하나는 `ime-fix`, 하나는 «기능이 없을 때 스페이스를 친 것» 대조군.
def _branches():
    def typed(r):
        r.type("dkssud")

    def remote(r):
        typed(r)
        r.client.remote_view = "h"

    def content(r):
        typed(r)
        r.pane.content = {"kind": "x"}

    def alt(r):
        r.show(b"\x1b[?1049h")
        typed(r)

    def tail(r):
        typed(r)
        r.show(b" --x\x1b[4D")

    def other(r):
        r.type("dkssud", client=_Client(r.sess))

    def sync(r):
        typed(r)
        r.win().sync = True

    noecho = fix.TtyModes(True, False, True, BS)
    return [
        ("ok", {}, typed, ("dkssud", "안녕"), {}, None),
        ("bad", {}, typed, ("", "안녕"), {}, None),
        ("left", {}, lambda r: r.type("gkrmf"), ("rmf", "글"), {"check_left": True}, None),
        ("prompt", {"prompt": "C:>echo "}, lambda r: r.type("약"),
         ("약", "dir"), {"check_prompt": True}, None),
        ("remote", {}, remote, ("dkssud", "안녕"), {}, None),
        ("pane", {}, typed, ("dkssud", "안녕"), {"pane": 424242}, None),
        ("content", {}, content, ("dkssud", "안녕"), {}, None),
        ("alt", {}, alt, ("dkssud", "안녕"), {}, None),
        ("tail", {}, tail, ("dkssud", "안녕"), {}, None),
        ("echo", {"echo": False}, lambda r: None, ("dkssud", "안녕"), {"wait_ms": 0}, None),
        ("wrap", {"cols": 10, "prompt": "$ abcdef"}, typed, ("dkssud", "안녕"), {}, None),
        ("other", {}, other, ("dkssud", "안녕"), {}, None),
        ("noecho", {}, typed, ("dkssud", "안녕"), {}, {"tty_modes": lambda p: noecho}),
        ("sync", {}, sync, ("dkssud", "안녕"), {}, None),
    ]


def _out(rig, before):
    """`before` 표시 뒤로 «어디로든» 나간 바이트 — 그 패널 · 같은 창의 다른 패널 · 상류 릴레이."""
    w0, o0, r0 = before
    return (b"".join(rig.pty.writes[w0:]) + b"".join(rig.other.pty.writes[o0:])
            + b"".join(base64.b64decode(f["data"]) for _c, f in rig.srv.relayed[r0:]))


def _mark(rig):
    return len(rig.pty.writes), len(rig.other.pty.writes), len(rig.srv.relayed)


async def test_i3_the_space_goes_exactly_once_in_every_branch():
    """거절 갈래의 결과는 «기능이 없을 때 스페이스를 친 것» 과 **바이트 단위로 같다**(어디로 가든 —
    활성 패널 · 동기화 창의 패널들 · 상류). 통과 갈래는 교정 뒤에 스페이스가 정확히 한 번."""
    seen = set()
    for name, rig_kw, setup, args, kw, patch in _branches():
        r, plain = Rig(**rig_kw), Rig(**rig_kw)
        setup(r)
        setup(plain)
        mark = _mark(plain)
        # 대조군 = 읽기 루프의 `input` 갈래 그대로(원격 보기면 상류로 · 아니면 `_handle_input`).
        frame = _input(kw.get("pane", plain.pane.id), " ")
        if not (plain.client.remote_view and plain.srv.remote_relay(plain.client, frame)):
            plain.srv._handle_input(plain.client, frame)
        expected_plain = _out(plain, mark)
        mark = _mark(r)
        if patch:
            with patched(fix, **patch):
                reply = await r.fix(*args, **kw)
        else:
            reply = await r.fix(*args, **kw)
        sent = _out(r, mark)
        seen.add(reply["why"])
        assert reply["why"] == name, (name, reply)
        if reply["ok"]:
            assert sent == _fix_bytes(6, "안녕"), (name, sent)
            assert sent.count(SPACE) == 1 and sent.endswith(SPACE)
        else:
            assert sent == expected_plain, (name, sent, expected_plain)
            if name not in ("content", "sync"):
                assert sent == SPACE, (name, sent)
    assert seen >= set(fix.WHY) - {"popup", "dead", "erase", "iutf8"}, sorted(set(fix.WHY) - seen)


# ── X8 — 입력 줄 세우기(실 소켓 · 실 읽기 루프) ─────────────────────────────
async def _hello(sock, srv):
    reader, writer = await ipc.open_connection(sock)
    await write_msg(writer, {"t": "hello", "proto": PROTO_VERSION, "cols": 60, "rows": 10,
                             "token": srv.auth_token})
    return reader, writer


async def _until(reader, pred, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        msg = await asyncio.wait_for(read_msg(reader), max(0.05, end - time.monotonic()))
        if msg is None:
            return None
        if pred(msg):
            return msg
    return None


def _input(pane_id, text):
    return {"t": "input", "pane": pane_id,
            "data": base64.b64encode(text.encode("utf-8")).decode()}


async def test_x8_input_typed_while_waiting_is_written_after_the_correction():
    async with running_server() as (srv, task, sock):
        srv.ensure_default_session(60, 10)
        reader, writer = await _hello(sock, srv)
        try:
            await _until(reader, lambda m: m.get("t") == "layout")
            sess = next(iter(srv.sessions.values()))
            pane = sess.active_window.active_pane
            real = pane.pty
            real.stop_reader()                        # 진짜 셸의 출력이 화면을 흔들지 않게
            pane.feed(b"\x1b[2J\x1b[H$ ")
            fake = EchoPty(pane, delay=0.08, real=real)
            pane.pty = fake
            try:
                for ch in "dkssud":
                    await write_msg(writer, _input(pane.id, ch))
                await write_msg(writer, {"t": "cmd", "action": "ime-fix", "pane": pane.id,
                                         "expect": "dkssud", "replace": "안녕", "then": " ",
                                         "wait_ms": 300, "id": 7})
                await write_msg(writer, _input(pane.id, "a"))   # 기다리는 동안 친 키
                reply = await _until(reader, lambda m: m.get("t") == "ime_fix")
                assert reply == {"t": "ime_fix", "ok": True, "why": "ok", "pane": pane.id,
                                 "id": 7}, reply
                assert await wait_for(lambda: fake.sent().endswith(b"a"), 3)
                assert fake.writes == [c.encode() for c in "dkssud"] + [
                    _fix_bytes(6, "안녕"), b"a"], fake.writes
                assert await wait_for(lambda: "$ 안녕 a" in "".join(
                    pane.screen.buffer[0][x].data for x in range(pane.screen.columns)), 3)
            finally:
                pane.pty = real
        finally:
            writer.close()


# ── 실 PTY ──────────────────────────────────────────────────────────────────
def _screen_text(pane) -> str:
    scr = pane.screen
    rows = []
    for y in range(scr.lines):
        line = scr.buffer.get(y)
        rows.append("".join(line[x].data for x in range(scr.columns)) if line is not None else "")
    return "\n".join(rows)


async def _real_pane(srv, sess, cmd):
    srv.new_window(sess, cmd=cmd)
    pane = sess.active_window.active_pane
    return pane


async def _fix_real(reader, writer, pane, text, expect, replace, *, echoed=True):
    """`text` 를 한 글자씩 친 뒤(에코하는 앱이면 화면에 설 때까지 기다린다) `ime-fix` 를 보낸다."""
    before = _screen_text(pane).count(text)
    for ch in text:
        await write_msg(writer, _input(pane.id, ch))
    if echoed:
        assert await wait_for(lambda: _screen_text(pane).count(text) > before, 10), \
            _screen_text(pane)
    await write_msg(writer, {"t": "cmd", "action": "ime-fix", "pane": pane.id, "expect": expect,
                             "replace": replace, "then": " ", "wait_ms": 400})
    return await _until(reader, lambda m: m.get("t") == "ime_fix", 8)


async def _with_real(cmd, ready, body):
    async with running_server() as (srv, task, sock):
        sess = srv.ensure_default_session(70, 12)
        reader, writer = await _hello(sock, srv)
        try:
            await _until(reader, lambda m: m.get("t") == "layout")
            pane = await _real_pane(srv, sess, cmd)
            assert await wait_for(lambda: ready(_screen_text(pane)), 15), _screen_text(pane)
            await body(srv, reader, writer, pane)
        finally:
            writer.close()


async def test_real_pty_line_editor_corrects_on_screen():
    """실 줄편집기 — POSIX `bash --norc`(readline), Windows `cmd.exe`. 화면에 교정 결과가 선다."""
    if pty_backend.IS_WINDOWS:
        cmd, ready = "prompt $$$S", (lambda s: "$ " in s)
    else:
        if not shutil.which("bash"):
            from run import skip
            skip("bash 없음")
        cmd, ready = "PS1='$ ' bash --norc --noprofile", (lambda s: s.rstrip().endswith("$"))

    async def body(srv, reader, writer, pane):
        reply = await _fix_real(reader, writer, pane, "dkssud", "dkssud", "안녕")
        assert reply and reply["ok"], (reply, _screen_text(pane))
        assert await wait_for(lambda: "$ 안녕" in _screen_text(pane), 5), _screen_text(pane)
        assert "dkssud" not in _screen_text(pane).split("$ ")[-1], _screen_text(pane)

    await _with_real(cmd, ready, body)


async def test_real_pty_psreadline_corrects_on_screen():
    """Windows PowerShell 의 PSReadLine — 원시 모드 줄편집기(에코 대조만으로 통과해야 한다)."""
    exe = next((n for n in ("pwsh", "powershell") if shutil.which(n)), None)
    if not pty_backend.IS_WINDOWS or not exe:
        from run import skip
        skip("Windows PowerShell(PSReadLine) 전용")

    async def body(srv, reader, writer, pane):
        reply = await _fix_real(reader, writer, pane, "dkssud", "dkssud", "안녕")
        assert reply and reply["ok"], (reply, _screen_text(pane))
        assert await wait_for(lambda: "> 안녕" in _screen_text(pane), 5), _screen_text(pane)

    await _with_real(f"{exe} -NoLogo -NoProfile", lambda s: s.rstrip().endswith(">"), body)


def _posix_only():
    if pty_backend.IS_WINDOWS:
        from run import skip
        skip("POSIX termios 전용(Windows ConPTY 에는 termios 가 없다 — 에코 대조에만 기댄다)")


async def test_real_pty_cat_canonical_mode():
    """`cat` — 커널 정규 모드. 영문 → 한글은 고친다. 한글 → 영문은 IUTF8 에 달렸다(X11)."""
    _posix_only()
    import termios

    async def body(srv, reader, writer, pane):
        reply = await _fix_real(reader, writer, pane, "dkssud", "dkssud", "안녕")
        assert reply and reply["ok"], (reply, _screen_text(pane))
        assert await wait_for(lambda: "안녕" in _screen_text(pane), 5), _screen_text(pane)
        await write_msg(writer, _input(pane.id, "\r"))            # cat 이 그 줄을 되찍는다
        assert await wait_for(lambda: _screen_text(pane).count("안녕") >= 2, 5), _screen_text(pane)
        iutf8 = bool(termios.tcgetattr(pane.master_fd)[0] & getattr(termios, "IUTF8", 0))
        reply = await _fix_real(reader, writer, pane, "ㅣㄴ", "ㅣㄴ", "ls")
        assert reply, _screen_text(pane)
        if iutf8:
            assert reply["ok"], reply
        else:
            assert (reply["ok"], reply["why"]) == (False, "iutf8"), reply

    await _with_real("stty -echoctl 2>/dev/null; cat", lambda s: True, body)


async def test_real_pty_read_s_is_refused_by_termios():
    _posix_only()

    async def body(srv, reader, writer, pane):
        # `read -s` 가 줄 규율을 바꿀 때까지(정규 모드 · ECHO 꺼짐) — 조건 대기.
        assert await wait_for(lambda: fix.tty_gate(fix.tty_modes(pane), "x") == "noecho", 10)
        t0 = time.monotonic()
        reply = await _fix_real(reader, writer, pane, "dkssud", "dkssud", "안녕", echoed=False)
        assert reply and (reply["ok"], reply["why"]) == (False, "noecho"), reply
        # termios 가 곧바로 막는다 — 에코를 wait_ms(400ms)까지 기다리지 않는다.
        assert time.monotonic() - t0 < 0.35

    await _with_real("bash --norc --noprofile -c 'echo READY; read -s x; echo GOT:$x'",
                     lambda s: "READY" in s, body)


async def test_real_pty_vim_alt_screen_is_refused():
    _posix_only()
    if not shutil.which("vim"):
        from run import skip
        skip("vim 없음")

    async def body(srv, reader, writer, pane):
        assert await wait_for(lambda: pane.alt_active, 10)
        await write_msg(writer, _input(pane.id, "i"))            # 입력 모드 — 친 글이 화면에 선다
        reply = await _fix_real(reader, writer, pane, "dkssud", "dkssud", "안녕")
        assert reply and (reply["ok"], reply["why"]) == (False, "alt"), reply
        await write_msg(writer, _input(pane.id, "\x1b:q!\r"))

    await _with_real("vim -u NONE -N", lambda s: True, body)


async def test_real_tty_modes_read_from_the_master_fd():
    """`tty_modes` 가 pty master 에서 slave 의 줄 규율을 읽는다(Linux `tty->link` · BSD 공유)."""
    _posix_only()
    import termios
    master, slave = os.openpty()
    try:
        attrs = termios.tcgetattr(slave)
        attrs[3] = (attrs[3] | termios.ICANON) & ~termios.ECHO
        termios.tcsetattr(slave, termios.TCSANOW, attrs)

        class _P:
            master_fd = master
        modes = fix.tty_modes(_P())
        assert modes is not None and modes.canon and not modes.echo, modes
        assert fix.tty_gate(modes, "dkssud") == "noecho"
        attrs[3] = attrs[3] & ~termios.ICANON
        termios.tcsetattr(slave, termios.TCSANOW, attrs)
        modes = fix.tty_modes(_P())
        assert not modes.canon and fix.tty_gate(modes, "dkssud") is None, "원시 모드를 막았다"
    finally:
        os.close(master)
        os.close(slave)


def test_tty_modes_unknown_without_a_master_fd():
    class _P:
        master_fd = -1
    assert fix.tty_modes(_P()) is None and fix.tty_gate(None, "ㅣㄴ") is None


if __name__ == "__main__":
    sys.exit("python tests/run.py test_ime_fix 로 돌린다")
