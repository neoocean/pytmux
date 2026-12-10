"""Claude 프롬프트 직접 선택 — M1(pytmux-853): 서버 엔진 · Shift 선택 · 전체 선택 · `psel` 방송 · 복사.

엔진 = `pytmuxlib/claude/promptsel.py`(순수 `step`) · 표 = `pytmuxlib/spec/claude_prompt_sel.json`.
자식 = `tests/_fake_prompt.py`(실측 v2.1.337 의 반응만 흉내 · Shift+↑/↓ 는 effort 를 바꾼다).

  ① 엔진 골든 — (화면 표본 · 커서 · 걸음 차례) → (자식이 받은 바이트, psel, 복사 글).
  ② 변이(이 파일이 떨어져야 하는 것):
       · 재판독 제거(정착 뒤 머리를 화면 커서에서 다시 읽지 않음) → `test_golden_*` 의 단어·줄 칸이 운다
       · 선택 중 Shift+↑/↓ 가 패널로 샘 → `test_shift_up_down_never_reach_the_pane_*` 가 운다
  ③ 서버 왕복(실 서버 + 가짜 패널) — 두 클라가 같은 `psel` 을 받는다 · 복사는 요청 클라에만 ·
     사용자 입력이 선택을 지운다 · 거절이면 종전 바이트 그대로 · 옛 서버(광고 없음) 대조군.
  ④ 정본 호출부 — `on_key` 가 걸음을 서버로 보내고(키를 패널로 안 보내고) · 서버 모르면 종전 바이트 ·
     `_composite` 가 `psel` 칸을 반전으로 칠한다. GUI 는 같은 칸 구간을 `session_view_prompt_sel_tests.rs`.
"""
import asyncio
import base64

import harness  # noqa: F401 (경로 설정)
from _fake_prompt import TOP, FakePrompt

from pytmuxlib.claude import promptsel as ps
from pytmuxlib.claude.claude import claude_input_map

ROW = TOP + 1          # 첫 입력 줄의 행
COL = 2                # 첫 글자의 열(`❯`+NBSP 뒤)


def _view(fp, blocked=None):
    xy = fp.cursor_xy()
    return ps.View(claude_input_map(fp.rows(), (), xy), blocked, xy)


def _drive(fp, motions, st=None, *, settle_ticks=12, now=0.0):
    """걸음마다 엔진에 먹이고 자식에 쓰고, 화면 사건을 몇 틱 돌려 정착시킨다."""
    st = st or ps.Sel()
    log = []

    def apply(acts):
        for a in acts:
            if a[0] == "send":
                fp.feed(a[1])
            log.append(a)

    for m in motions:
        st, acts = ps.step(st, ("motion", m, _view(fp), now))
        apply(acts)
        for _ in range(settle_ticks):
            now += 0.03
            st, acts = ps.step(st, ("screen", _view(fp), now))
            apply(acts)
    return st, log


def _copied(log):
    return [a[1] for a in log if a[0] == "copy"]


# ── ① 골든 ─────────────────────────────────────────────────────────────────
GOLDEN = [
    # (이름, 글, 커서, 걸음, 자식이 받은 바이트, psel, 복사)
    ("shift_left_x3", "fix teh bug", None, ["left"] * 3 + ["copy"],
     b"\x1b[D" * 3, ((ROW, COL + 8, COL + 11),), ["bug"]),
    ("word_left_x2", "fix teh bug in parser", None, ["word_left", "word_left", "copy"],
     b"\x1bb\x1bb", ((ROW, COL + 12, COL + 21),), ["in parser"]),
    ("word_right_mid", "fix teh bug in parser", 4, ["word_right", "copy"],
     b"\x1bf", ((ROW, COL + 4, COL + 7),), ["teh"]),
    ("line_start_2nd_line", "first\nsecond line", None, ["line_start", "copy"],
     b"\x01", ((ROW + 1, COL, COL + 11),), ["second line"]),
    ("line_end_from_mid", "first\nsecond line", 2, ["line_end", "copy"],
     b"\x05", ((ROW, COL + 2, COL + 5),), ["rst"]),
    ("down_then_up", "first line one\nsecond line two\nthird", 20, ["down", "copy"],
     b"\x1b[C" * 16, ((ROW + 1, COL + 5, COL + 15), (ROW + 2, COL, COL + 5)),
     ["d line two\nthird"]),
    ("up_on_first_row_goes_to_start", "abc def", 4, ["up", "copy"],
     b"\x1b[D" * 4, ((ROW, COL, COL + 4),), ["abc "]),
    ("down_on_last_row_goes_to_end", "abc def", 4, ["down", "copy"],
     b"\x1b[C" * 3, ((ROW, COL + 4, COL + 7),), ["def"]),
    ("wide_chars", "abc 가나다 xyz", None, ["left"] * 5 + ["copy"],
     b"\x1b[D" * 5, ((ROW, COL + 8, COL + 14),), ["다 xyz"]),
    ("select_all", "one\ntwo", 2, ["select_all", "copy"],
     b"\x1b[C" * 5, ((ROW, COL, COL + 3), (ROW + 1, COL, COL + 3)), ["one\ntwo"]),
    ("start_end", "hello world", 5, ["start", "end", "copy"],
     b"\x1b[D" * 5 + b"\x1b[C" * 11, ((ROW, COL + 5, COL + 11),), [" world"]),
    ("shrink_back_to_nothing", "abc", None, ["left", "right"],
     b"\x1b[D\x1b[C", (), []),
    ("edge_is_silent", "abc", None, ["right", "line_end", "word_right"], b"", (), []),
]


def test_golden_engine_bytes_psel_and_copy():
    for name, text, cur, motions, want_bytes, want_psel, want_copy in GOLDEN:
        fp = FakePrompt(text, cur)
        st, log = _drive(fp, motions)
        assert fp.received == want_bytes, f"{name}: 바이트 {fp.received!r} != {want_bytes!r}"
        assert st.psel == want_psel, f"{name}: psel {st.psel} != {want_psel}"
        assert _copied(log) == want_copy, f"{name}: 복사 {_copied(log)} != {want_copy}"
        assert fp.typed == [], f"{name}: 자식이 글자를 받았다 {fp.typed}"
        assert fp.effort_changes == 0, name


def test_head_is_reread_not_predicted():
    """머리는 엔진이 예측하지 않고 정착한 화면에서 다시 읽는다 — 자식이 단어 경계를 우리와 다르게
    정해도(여기서는 자식이 `ESC b` 를 두 단어로 먹는다) 칠한 칸은 자식의 커서를 따른다."""
    fp = FakePrompt("alpha beta gamma")
    orig = fp._do

    def greedy(what):
        orig(what)
        if what == "wl":
            orig(what)
    fp._do = greedy
    st, _log = _drive(fp, ["word_left"])
    assert fp.cur == 6
    assert st.head == 6 and st.psel == ((ROW, COL + 6, COL + 16),)


def test_queue_while_waiting_and_order_is_kept():
    """정착 전 걸음은 줄에 서고 차례대로 간다(자식이 늦게 그려도 바이트 차례가 같다)."""
    fp = FakePrompt("hello world")
    st = ps.Sel()
    st, a1 = ps.step(st, ("motion", "left", _view(fp), 0.0))
    st, a2 = ps.step(st, ("motion", "word_left", _view(fp), 0.01))   # 화면은 아직 그대로
    assert [a for a in a1 if a[0] == "send"] == [("send", b"\x1b[D")]
    assert not [a for a in a2 if a[0] == "send"] and st.queue == ("word_left",)
    fp.feed(b"\x1b[D")
    st, a3 = ps.step(st, ("screen", _view(fp), 0.02))
    assert ("send", b"\x1bb") in a3


def test_text_change_clears_selection():
    fp = FakePrompt("hello world")
    st, _ = _drive(fp, ["left", "left"])
    assert st.psel
    fp.buf = list("hello worlX")                 # 다른 클라가 쳤다 · 히스토리 · 제출
    st, acts = ps.step(st, ("screen", _view(fp), 99.0))
    assert st == ps.Sel() and ("psel", ()) in acts


def test_lost_screen_queues_then_clears():
    fp = FakePrompt("hello world")
    st, _ = _drive(fp, ["left"])
    gone = ps.View(None, "not_prompt", None)
    st, acts = ps.step(st, ("motion", "down", gone, 10.0))
    assert acts == [] and st.queue == ("down",), "선택 중엔 거절해도 패널로 안 보낸다"
    st, acts = ps.step(st, ("screen", gone, 10.5))
    assert st.anchor is not None
    st, acts = ps.step(st, ("screen", gone, 10.0 + ps.LOST_MAX + 0.6))
    assert st == ps.Sel() and ("psel", ()) in acts


def test_refusals_pass_through_with_one_reason():
    cases = [
        ("", None, None, "empty"),
        ("abc", None, "vim", "vim"),
        ("abc", None, "not_prompt", "not_prompt"),
        ("abc", None, "sync", "sync"),
    ]
    for text, cur, blocked, why in cases:
        fp = FakePrompt(text, cur)
        st, acts = ps.step(ps.Sel(), ("motion", "left", _view(fp, blocked), 0.0))
        assert ("pass",) in acts and ("notice", why) in acts, (why, acts)
        assert st == ps.Sel()
    # lossy — 붙여넣기 자리표시자
    fp = FakePrompt("[Pasted text #1 +40 lines] tail")
    st, acts = ps.step(ps.Sel(), ("motion", "left", _view(fp), 0.0))
    assert ("pass",) in acts and ("notice", "placeholder") in acts, acts


def test_copy_without_selection_does_nothing():
    fp = FakePrompt("abc")
    st, acts = ps.step(ps.Sel(), ("motion", "copy", _view(fp), 0.0))
    assert acts == [] and st == ps.Sel()


def test_default_ctrl_a_selects_all_at_once_without_passing():
    """기본 `claude-edit-ctrl-a`(select-all · 사용자 결정 2026-12-09) — 정본 클라가 기본 설정으로 만드는
    걸음을 엔진에 먹이면 첫 Ctrl+A 에 전체가 골라지고 `pass` 가 없다(자식은 ^A 를 못 받는다)."""
    fp = FakePrompt("one two\nthree", 3)
    motion = ps.motion_for("ctrl+a", ps.ctrl_a_value(ps.CTRL_A_DEFAULT), False)
    assert motion == "select_all", motion
    st, log = _drive(fp, [motion, "copy"])
    assert ("pass",) not in log and b"\x01" not in fp.received, (log, fp.received)
    assert _copied(log) == ["one two\nthree"]
    assert st.psel == ((ROW, COL, COL + 7), (ROW + 1, COL, COL + 5))


def test_smart_ctrl_a_second_press_selects_all():
    fp = FakePrompt("one two", 3)
    st, acts = ps.step(ps.Sel(), ("motion", "ctrl_a", _view(fp), 0.0))
    assert acts == [("pass",)] and st.armed, "첫 Ctrl+A 는 Claude 본래 뜻 그대로"
    fp.feed(b"\x01")                              # 통과한 ^A 가 자식을 줄 처음으로
    st, log = _drive(fp, ["ctrl_a", "copy"], st)
    assert _copied(log) == ["one two"]
    st, acts = ps.step(st, ("input",))
    assert st == ps.Sel()


def test_input_clears():
    fp = FakePrompt("abc")
    st, _ = _drive(fp, ["left"])
    st, acts = ps.step(st, ("input",))
    assert st == ps.Sel() and acts == [("psel", ())]


# ── ② 변이: Shift+↑/↓ 는 선택 중 어떤 길로도 패널에 안 간다 ─────────────────
def test_shift_up_down_never_reach_the_pane_while_selecting():
    """선택이 선 뒤의 위/아래 — 읽히는 화면 · 정착 대기 중 · 화면을 잠깐 못 읽는 틈 · 글이 빈 화면 ·
    막힌 화면 어느 경우에도 엔진은 `pass` 를 안 내고 자식은 ↑↓ 바이트를 한 번도 못 받는다."""
    texts = ["first line one\nsecond line two\nthird", "abc", "가나다\n라마"]
    for text in texts:
        fp = FakePrompt(text, 2)
        st, log = _drive(fp, ["left", "up", "down", "down", "up", "start", "end", "up"])
        # 정착 대기 중 연타
        st2 = st
        for i in range(10):
            st2, acts = ps.step(st2, ("motion", "up" if i % 2 else "down", _view(fp), 50.0 + i * 0.001))
            log.extend(acts)
            for a in acts:
                if a[0] == "send":
                    fp.feed(a[1])
        # 못 읽는 틈 · 막힌 화면 · 빈 글
        for v in (ps.View(None, None, None), ps.View(None, "not_prompt", None),
                  ps.View(None, "vim", None)):
            st2, acts = ps.step(st2, ("motion", "up", v, 60.0))
            log.extend(acts)
        assert ("pass",) not in log, (text, log)
        assert b"\x1b[A" not in fp.received and b"\x1b[B" not in fp.received
        assert b"\x1b[1;2A" not in fp.received and b"\x1b[1;2B" not in fp.received
        assert fp.effort_changes == 0 and fp.typed == [], text


def test_empty_after_submit_clears_without_passing():
    fp = FakePrompt("abc")
    st, _ = _drive(fp, ["left"])
    st = ps.replace(st, text=st.text)            # 선택이 선 상태
    fp.buf, fp.cur = [], 0                       # 제출됨 — 글이 비었다
    st2, acts = ps.step(st, ("motion", "down", _view(fp), 5.0))
    # 비어 있어도 화면은 읽힌다 → 글이 바뀐 것으로 선택이 풀리고 키는 패널로 안 간다.
    assert ("pass",) not in acts


# ── 정규화 · 표 ─────────────────────────────────────────────────────────────
def test_spec_values_and_normalizers():
    # 사용자 결정 2026-12-09 — 기본은 on · select-all(Ctrl+A 한 번 = 전체 선택 · 줄 처음은 Home).
    assert ps.SELECT_DEFAULT == "on" and ps.CTRL_A_DEFAULT == "select-all"
    assert ps.select_value("bogus") == "off" and ps.select_value("ON") == "on"
    assert ps.ctrl_a_value("bogus") == "line"
    assert ps.motion_for("shift+up", "smart", False) == "up"
    assert ps.motion_for("ctrl+a", "line", False) is None
    assert ps.motion_for("ctrl+a", "smart", False) == "ctrl_a"
    assert ps.motion_for("ctrl+a", "select-all", False) == "select_all"
    assert ps.motion_for("ctrl+c", "smart", False) is None, "선택이 없으면 Ctrl+C 는 종전 뜻"
    assert ps.motion_for("ctrl+c", "smart", True) == "copy"
    from pytmuxlib import keymap
    assert keymap.CLAUDE_EDIT_SELECT_VALUES == ps.SELECT_VALUES
    assert keymap.CLAUDE_EDIT_CTRL_A_VALUES == ps.CTRL_A_VALUES
    from pytmuxlib.protocol import SERVER_CAPS
    assert ps.CAP in SERVER_CAPS
    from pytmuxlib.servercmd import _CMD_TABLE
    assert ps.ACTION in _CMD_TABLE


def test_valid_psel_is_defensive():
    assert ps.valid_psel([[1, 2, 5], [1, 5, 2], ["x", 1, 2], [2, 0, 3, 4], [True, 0, 1]]) == ((1, 2, 5),)
    assert ps.valid_psel([[1, -3, 100]], w=10, h=5) == ((1, 0, 10),)
    assert ps.valid_psel([[9, 0, 1]], w=10, h=5) == ()
    assert ps.valid_psel("nope") == ()


# ── ③ 서버 왕복 ─────────────────────────────────────────────────────────────
class _FakeChildPty:
    """서버 패널의 PTY 자리 — 쓴 바이트를 가짜 Claude 프롬프트에 먹이고 그 화면을 패널에 다시 그린다.
    쓰기 말고는 진짜 PTY(리더를 끊어 둔 셸)에 넘긴다 — 정리(`cleanup`)가 그 셸을 그대로 회수한다."""

    def __init__(self, pane, fp, real):
        self.pane, self.fp, self._real = pane, fp, real
        self.written = []
        self.redraw()

    def __getattr__(self, name):
        return getattr(self._real, name)

    def redraw(self):
        out = "\x1b[H\x1b[2J" + "\r\n".join(self.fp.rows())
        x, y = self.fp.cursor_xy()
        out += f"\x1b[{y + 1};{x + 1}H"
        self.pane.feed(out.encode("utf-8"))

    def write(self, data):
        self.written.append(bytes(data))
        self.fp.feed(bytes(data))
        self.redraw()
        return len(data)


async def _hello(sock, srv):
    from pytmuxlib import ipc
    from pytmuxlib.protocol import PROTO_VERSION, write_msg
    reader, writer = await ipc.open_connection(sock)
    await write_msg(writer, {"t": "hello", "proto": PROTO_VERSION, "cols": 80, "rows": 24,
                             "token": srv.auth_token})
    return reader, writer


async def _frames(reader, store, until, timeout=4.0):
    from pytmuxlib.protocol import read_msg
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while loop.time() < end:
        if until(store):
            return True
        try:
            m = await asyncio.wait_for(read_msg(reader), max(0.01, end - loop.time()))
        except asyncio.TimeoutError:
            break
        if m is None:
            break
        store.append(m)
    return until(store)


def _last_psel(store, pid):
    for m in reversed(store):
        if m.get("t") in ("full", "layout") and "layout" in m:
            lay = m["layout"]
        elif m.get("t") == "layout":
            lay = m
        else:
            continue
        for p in lay.get("panes", []):
            if p.get("id") == pid:
                return p.get("psel")
    return "none-yet"


async def _scene(srv, text="fix teh bug in parser"):
    from harness import hush_pane
    sess = srv.ensure_default_session(80, 24)
    p = sess.active_window.active_pane
    hush_pane(p)
    p._claude = "idle"
    fp = FakePrompt(text)
    p.pty = _FakeChildPty(p, fp, p.pty)
    return sess, p, fp


async def test_server_round_trip_two_clients_see_the_same_psel():
    from harness import running_server
    from pytmuxlib.protocol import write_msg
    async with running_server() as (srv, task, sock):
        sess, p, fp = await _scene(srv)
        ra, wa = await _hello(sock, srv)
        rb, wb = await _hello(sock, srv)
        sa, sb = [], []
        await _frames(ra, sa, lambda s: any(m.get("t") == "full" for m in s))
        await _frames(rb, sb, lambda s: any(m.get("t") == "full" for m in s))
        assert _last_psel(sa, p.id) is None, "선택이 없으면 칸이 없다(옛 서버와 같은 바이트)"
        from harness import wait_for
        for n, motion in enumerate(("word_left", "word_left"), 1):
            await write_msg(wa, {"t": "cmd", "action": "prompt_sel", "motion": motion,
                                 "pane": p.id, "fallback": base64.b64encode(b"\x1b[1;2D").decode()})
            # 정착(자식이 그린 화면을 엔진이 다시 읽음)까지 기다린다 — 다음 걸음은 그 뒤에.
            assert await wait_for(lambda n=n: len(p.pty.written) >= n
                                  and getattr(p, "_psel", None) is not None
                                  and p._psel.wait is None)
        want = [[ROW, COL + 12, COL + 21]]
        assert await _frames(ra, sa, lambda s: _last_psel(s, p.id) == want), _last_psel(sa, p.id)
        assert await _frames(rb, sb, lambda s: _last_psel(s, p.id) == want), _last_psel(sb, p.id)
        assert b"".join(p.pty.written) == b"\x1bb\x1bb", p.pty.written
        # 복사 — 요청 클라에만
        await write_msg(wa, {"t": "cmd", "action": "prompt_sel", "motion": "copy", "pane": p.id})
        assert await _frames(ra, sa, lambda s: any(m.get("t") == "selection" for m in s))
        assert [m["text"] for m in sa if m.get("t") == "selection"] == ["in parser"]
        await _frames(rb, sb, lambda s: False, timeout=0.5)
        assert not any(m.get("t") == "selection" for m in sb), "복사가 다른 클라에 갔다"
        # 다른 클라의 직접 입력 — 선택이 풀려 두 클라 모두 칸이 사라진다
        await write_msg(wb, {"t": "input", "data": base64.b64encode(b"!").decode(), "pane": p.id})
        assert await _frames(ra, sa, lambda s: _last_psel(s, p.id) is None), _last_psel(sa, p.id)
        assert await _frames(rb, sb, lambda s: _last_psel(s, p.id) is None)
        for w in (wa, wb):
            w.close()


async def test_server_view_blocks_only_a_menu_near_the_box():
    """서버 판정(`server_view`)은 클라의 `prompt_ready` 와 같은 메뉴 규칙을 쓴다(pytmux-851 후속) —
    입력 구획 곁의 `❯ 1.` 선택 메뉴만 막고, 이력 멀리 위의 메뉴는 안 막는다. ☠ 853 이 851 의 개명
    (`menu_on_screen` → `menu_near_box`)을 못 따라 서버가 import 에서 터진 회차(2026-12-10)의 시험."""
    from harness import running_server
    from pytmuxlib.claude.editkeys import MENU_ROWS_ABOVE
    async with running_server() as (srv, task, sock):
        sess, p, fp = await _scene(srv)

        def show(rows):
            fp_y = len(rows) - len(fp.rows())
            x, y = fp.cursor_xy()
            p.feed(("\x1b[H\x1b[2J" + "\r\n".join(rows) + f"\x1b[{fp_y + y + 1};{x + 1}H").encode())
            return ps.server_view(srv, p, sess.active_window)

        far = ["❯ 1. Yes", "  2. No"] + [""] * (MENU_ROWS_ABOVE + 3) + fp.rows()
        v = show(far)
        assert v.blocked is None and v.imap is not None, v
        near = ["❯ 1. Yes", "  2. No"] + fp.rows()
        assert show(near).blocked == "not_prompt"


async def test_server_refusal_writes_the_old_bytes():
    """거절(Claude 패널이 아님) — 클라가 실어 온 종전 바이트가 입력 길 그대로 자식에 간다 + 사유 1회."""
    from harness import running_server
    from pytmuxlib.protocol import write_msg
    async with running_server() as (srv, task, sock):
        sess, p, fp = await _scene(srv)
        p._claude = None
        ra, wa = await _hello(sock, srv)
        sa = []
        old = b"\x1b[1;2D"
        for _ in range(2):
            await write_msg(wa, {"t": "cmd", "action": "prompt_sel", "motion": "left", "pane": p.id,
                                 "fallback": base64.b64encode(old).decode()})
        assert await _frames(ra, sa, lambda s: len(p.pty.written) >= 2)
        assert p.pty.written == [old, old]
        await _frames(ra, sa, lambda s: False, timeout=0.3)
        notes = [m for m in sa if m.get("t") == "notice" and m.get("key") == "ccmsg.psel_not_prompt"]
        assert len(notes) == 1, notes
        wa.close()


async def test_shift_down_never_reaches_the_pane_through_the_server():
    """서버 왕복 변이: 선택이 선 뒤 화면이 잠깐 못 읽히는(메뉴가 뜬) 동안의 Shift+↓ — 클라는 종전
    바이트(`CSI 1;2B`)를 fallback 으로 실었지만 서버는 그것을 자식에 쓰지 않는다."""
    from harness import running_server
    from pytmuxlib.protocol import write_msg
    async with running_server() as (srv, task, sock):
        sess, p, fp = await _scene(srv, "first line\nsecond")
        ra, wa = await _hello(sock, srv)
        sa = []
        await write_msg(wa, {"t": "cmd", "action": "prompt_sel", "motion": "left", "pane": p.id,
                             "fallback": base64.b64encode(b"\x1b[1;2D").decode()})
        assert await _frames(ra, sa, lambda s: _last_psel(s, p.id) not in (None, "none-yet"))
        p._claude = None                           # 상태가 잠깐 흔들린다
        for _ in range(3):
            await write_msg(wa, {"t": "cmd", "action": "prompt_sel", "motion": "down", "pane": p.id,
                                 "fallback": base64.b64encode(b"\x1b[1;2B").decode()})
        await _frames(ra, sa, lambda s: False, timeout=0.5)
        assert b"\x1b[1;2B" not in b"".join(p.pty.written) and fp.effort_changes == 0
        wa.close()


async def test_old_server_control_client_sends_the_old_bytes():
    """옛 서버(광고 없음) × 새 클라 — Shift+← 는 종전 바이트로 패널에 간다(걸음 명령을 안 보낸다)."""
    from textual.events import Key

    async def body(app, pilot, srv):
        assert not app.server_knows(ps.CAP)
        sent, cmds = [], []
        app.send_input = lambda data: sent.append(data)
        app.send_cmd = lambda action, **kw: cmds.append((action, kw))
        pid = app.layout["active"]
        _prompt_scene(app, pid)
        app.on_key(Key(key="shift+left", character=None))
        app.on_key(Key(key="shift+up", character=None))
        assert sent == [b"\x1b[1;2D", b"\x1b[1;2A"], sent
        assert not [c for c in cmds if c[0] == ps.ACTION]
    await _with_app_old(body)


async def _with_app_old(body):
    from test_server_caps import _with_app as caps_app
    await caps_app(body, old_server=True)


def _prompt_scene(app, pid, text="fix teh bug"):
    rows = FakePrompt(text).rows()
    xy = FakePrompt(text).cursor_xy()
    app.pane_claude = {pid: {"id": pid, "claude": "idle"}}
    app.pane_content[pid] = ([[(ln, {})] for ln in rows], xy)
    app.pane_wrap[pid] = ()


# ── ④ 정본 호출부 ───────────────────────────────────────────────────────────
async def test_on_key_routes_selection_keys_to_the_engine():
    from test_client import _with_app
    from textual.events import Key

    async def body(app, pilot, srv):
        assert app.server_knows(ps.CAP), "새 서버는 prompt_edit 을 광고한다"
        assert app.claude_edit_select == "on" and app.claude_edit_ctrl_a == "select-all", "기본값"
        sent, cmds = [], []
        app.send_input = lambda data: sent.append(data)
        app.send_cmd = lambda action, **kw: cmds.append((action, kw))
        pid = app.layout["active"]
        _prompt_scene(app, pid)

        def press(key, ch=None):
            sent.clear()
            cmds.clear()
            app.on_key(Key(key=key, character=ch))
            return list(sent), [(a, kw.get("motion")) for a, kw in cmds]

        assert press("shift+left") == ([], [(ps.ACTION, "left")])
        _a, kw = cmds[0]
        assert base64.b64decode(kw["fallback"]) == b"\x1b[1;2D", "fallback = 종전 바이트"
        assert kw["pane"] == pid
        assert press("shift+up") == ([], [(ps.ACTION, "up")]), "Shift+↑ 는 패널로 안 간다"
        assert press("ctrl+shift+right") == ([], [(ps.ACTION, "word_right")])
        assert press("ctrl+shift+end") == ([], [(ps.ACTION, "end")])
        # ★ 기본(select-all): 첫 Ctrl+A 가 곧 전체 선택이고 Claude 로 **통과하지 않는다**(fallback 은
        #   거절될 때만 쓰인다). 기본을 smart 로 되돌리면 이 줄이 운다.
        assert press("ctrl+a", "\x01") == ([], [(ps.ACTION, "select_all")])
        app.claude_edit_ctrl_a = "smart"
        assert press("ctrl+a", "\x01") == ([], [(ps.ACTION, "ctrl_a")])
        app.claude_edit_ctrl_a = "select-all"
        # 선택이 없으면 Ctrl+C 는 종전 뜻(패널로 ^C)
        assert press("ctrl+c", "\x03") == ([b"\x03"], [])
        # 선택이 섰다(서버가 psel 을 방송) — Ctrl+C 는 복사, 다른 키는 먼저 선택을 지운다
        for pane in app.layout["panes"]:
            if pane["id"] == pid:
                pane["psel"] = [[ROW, COL, COL + 3]]
        assert press("ctrl+c", "\x03") == ([], [(ps.ACTION, "copy")])
        assert app._copy_unwrap_geom == (0, 0)
        # 선택 중 글자는 이제 대체(pytmux-855 · `test_claude_prompt_edit`) — 선택 문법·편집 밖의 키(Enter)는
        # 종전대로 선택을 지우고 패널로.
        assert press("x", "x") == ([], [("prompt_edit_op", None)]), "선택 중 글자 = 대체"
        assert press("enter", "\r") == ([b"\r"], [(ps.ACTION, "clear")]), "Enter 는 선택을 지우고 패널로"
        # 설정 off · 서버가 모름 · Claude 아님 — 종전 바이트
        for pane in app.layout["panes"]:
            pane.pop("psel", None)
        app.claude_edit_select = "off"
        assert press("shift+left") == ([b"\x1b[1;2D"], [])
        app.claude_edit_select = "copy"
        app.pane_claude = {pid: {"id": pid, "claude": None}}
        assert press("shift+left") == ([b"\x1b[1;2D"], [])
        _prompt_scene(app, pid)
        app.claude_edit_ctrl_a = "line"
        assert press("ctrl+a", "\x01") == ([b"\x01"], [])
        # 설정 값이 닿는다
        app._run_command("set claude-edit-select off")
        assert app.claude_edit_select == "off" and app.setting_current("claude-edit-select") == "off"
        app._run_command("set claude-edit-ctrl-a select-all")
        assert app.claude_edit_ctrl_a == "select-all"
    await _with_app(body)


async def test_composite_paints_psel_reversed():
    """`_composite` 가 layout 의 `psel` 칸을 반전으로 칠한다(호출을 지우면 운다)."""
    from test_client import _with_app

    async def body(app, pilot, srv):
        pid = app.layout["active"]
        pane = next(p for p in app.layout["panes"] if p["id"] == pid)
        base = _reversed_cells(app, pane)
        pane["psel"] = [[1, 2, 5]]
        app._composite()
        got = sorted(set(_reversed_cells(app, pane)) - set(base))
        assert got == [(pane["y"] + 1, pane["x"] + x) for x in (2, 3, 4)], got
        pane.pop("psel")
        app._composite()
        assert _reversed_cells(app, pane) == base
    await _with_app(body)


def _reversed_cells(app, pane):
    cells = app.view._cells
    out = []
    for gy in range(pane["y"], pane["y"] + pane["h"]):
        for gx in range(pane["x"], pane["x"] + pane["w"]):
            _ch, st = cells[gy][gx]
            if st is not None and getattr(st, "reverse", False):
                out.append((gy, gx))
    return out


def test_call_sites_are_wired():
    """헬퍼만 재면 호출을 지워도 통과한다 — 부르는 자리를 소스로 잰다."""
    import inspect

    from pytmuxlib import clientio, featurecalls_io, serverio
    from pytmuxlib import claude as cl
    src = inspect.getsource(clientio)
    assert "clientfeatures.prompt_sel_release(self, event)" in src
    assert "clientfeatures.prompt_sel_key(self, event, data)" in src
    assert "clientfeatures.prompt_sel_paint(self, cells, W, H)" in src
    assert "featurecalls_io.server_layout_pane(self, pm, p)" in inspect.getsource(serverio)
    assert "promptsel.put_psel(msg, pane)" in inspect.getsource(featurecalls_io)
    s = inspect.getsource(cl)
    assert "promptsel.server_tick(server, sess)" in s
    assert s.count("promptsel.server_input(server, pane)") == 2
