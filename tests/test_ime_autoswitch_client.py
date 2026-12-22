"""한/영 자동 전환 M1 — 정본 클라(pytmux-868). GUI 의 짝은 pytmux-869.

재는 것:
  · 상태 기계 `autoswitch.Tracker` — **손으로 적은** 기대값(생성기 답지는 이 상태 기계를 돌려 뽑으므로
    그것과 대조하면 공허하다). 교정 · 되돌리기 · 거절 · 창을 닫는 엉뚱한 키 · 꺼짐(I5) · 옛 서버 ·
    덩어리 가르기(§8.1) · 넘침(§8.3).
  · 답지가 낡지 않았나 — 생성기가 지금 뽑는 `tracker` 칸이 픽스처와 같다(Rust 가 그 답지로 잰다).
  · 접착(`ime/autoswitch_client.py`) — 가짜 앱으로 키 → 보낸 것. ★ 거절 갈래(옛 서버)의 바이트는 꺼진
    것과 **한 바이트도 안 다르다**. 놓친 키(키 번호 끊김) · 패널 전환 · 팝업 · 붙여넣기(Q6 잠정).
  · 피드백 — 회신 → 배지 자리에 `[EN→한]`(배지를 꺼 두어도) · 거절은 없음 · 제안은 다음 경계까지.
  · 호출부 — 라이브 앱의 `on_key` 가 스페이스를 `ime-fix` 로 내보내고, `_dispatch` 가 회신을 먹인다
    (값을 만드는 함수만 재면 호출을 지워도 통과한다 — 루트 CLAUDE.md «표시 기능은 호출부까지»).
  · 명령 · 옵션 — `ime-autoswitch [on|suggest|off]` 토글 규칙 · 서버 옵션 · status 칸.
"""
import json
import os
import sys
import time
import types

import harness  # noqa: F401  (경로 설정)
from harness import make_app, server_only, teardown, wait_until
from rich.style import Style
from textual.events import Key

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GEN_DIR = os.path.join(ROOT, "client", "scripts")
if GEN_DIR not in sys.path:
    sys.path.insert(0, GEN_DIR)
import gen_ime_autoswitch  # noqa: E402

from pytmuxlib import clientfeatures  # noqa: E402
from pytmuxlib import ime as IME  # noqa: E402
from pytmuxlib.ime import autoswitch as A  # noqa: E402
from pytmuxlib.ime import autoswitch_client as C  # noqa: E402

BS = "\x7f"


def _fix(fid, expect, replace, fallback=None, undo=False, to_mode="ko", then=" "):
    return {"do": "fix", "id": fid, "expect": expect, "replace": replace, "then": then,
            "fallback": fallback, "undo": undo, "to_mode": to_mode}


def _typed(t, s, **kw):
    out = []
    for c in s:
        out.extend(t.text(c, **kw))
    return out


# ---- 1) 상태 기계(손으로 적은 기대값) ─────────────────────────────────────────

async def test_space_after_a_wrong_layout_word_is_a_fix_and_backspace_undoes_it():
    t = A.Tracker(A.MODE_ON)
    assert _typed(t, "dkssud") == [{"do": "send", "text": c} for c in "dkssud"]
    assert t.text(" ") == [_fix(1, "dkssud", "안녕")]
    assert t.window == (1, "dkssud", "안녕", " ", True)
    # 되돌리기 — 화면의 «안녕 » 을 원문 + 스페이스로, 거절이면 사용자의 Backspace 가 간다(I3).
    assert t.backspace(BS) == [_fix(2, "안녕 ", "dkssud", fallback=BS, undo=True, to_mode=None)]
    # 창은 «다음 입력 하나» 뿐 — 다음 Backspace 는 평소대로.
    assert t.backspace(BS) == [{"do": "send", "text": BS}]
    # 회신: 통과면 피드백 낱말, 모르는 id · 두 번째 회신은 아무것도 아니다.
    assert t.result(1, True) == [{"do": "note", "what": "fix", "to_mode": "ko"}]
    assert t.result(1, True) == []
    assert t.result(2, True) == [{"do": "note", "what": "undo", "to_mode": None}]


async def test_punctuation_is_a_boundary_too_and_enter_is_not():
    """pytmux-960 · 863 Q3 — 경계는 스페이스 + `. , ? !`. 그 글자가 `then` 에 실리고(I3), 되돌리기는
    «교정 글 + 그 글자» 를 원문 + 그 글자로 돌린다. Enter 는 경계가 아니다(버퍼만 비운다)."""
    for p in ".,?!":
        t = A.Tracker(A.MODE_ON)
        _typed(t, "dkssud")
        assert t.text(p) == [_fix(1, "dkssud", "안녕", then=p)], p
        assert t.window == (1, "dkssud", "안녕", p, True)
        assert t.backspace(BS) == [_fix(2, "안녕" + p, "dkssud", fallback=BS, undo=True, to_mode=None,
                                        then=p)], p
    # 한글 모드로 친 영어 — 문장부호는 두 자판에서 같은 글자라 낱말에 안 섞인다.
    t = A.Tracker(A.MODE_ON)
    assert t.text("ㅗ디ㅣㅐ!") == [{"do": "send", "text": "ㅗ디ㅣㅐ"},
                                 _fix(1, "ㅗ디ㅣㅐ", "hello", to_mode="en", then="!")]
    # Closing punctuation and the first following space are included in undo.
    t = A.Tracker(A.MODE_ON)
    _typed(t, "dksl")
    assert t.text("?") == [_fix(1, "dksl", "아니", then="?")]
    assert t.text("! ") == [{"do": "send", "text": "! "}]
    assert t.backspace(BS) == [_fix(2, "아니?! ", "dksl", fallback=BS,
                                    undo=True, to_mode=None, then="?! ")]
    # 유지 낱말은 그 글자만 평소대로 · 숫자의 소수점은 낱말이 아니다.
    t = A.Tracker(A.MODE_ON)
    assert _typed(t, "hello, world.") == [{"do": "send", "text": c} for c in "hello, world."]
    assert _typed(t, "3.14 ") == [{"do": "send", "text": c} for c in "3.14 "]
    # Enter 는 경계가 아니다 — 교정 없이 가고 버퍼를 비운다(다음 스페이스도 교정 0).
    t = A.Tracker(A.MODE_ON)
    _typed(t, "dkssud")
    assert t.text("\r") == [{"do": "send", "text": "\r"}]
    assert t.text(" ") == [{"do": "send", "text": " "}]
    assert A.is_boundary(".") and A.is_boundary(" ") and not A.is_boundary("\r") \
        and not A.is_boundary(";") and not A.is_boundary("")


async def test_a_refused_fix_closes_its_undo_window():
    t = A.Tracker(A.MODE_ON)
    _typed(t, "dkssud ")
    assert t.result(1, False) == []
    assert t.window is None
    assert t.backspace(BS) == [{"do": "send", "text": BS}]


async def test_any_other_input_closes_the_undo_window():
    for stray in (lambda t: t.other(), lambda t: t.text("a"), lambda t: t.text(" ")):
        t = A.Tracker(A.MODE_ON)
        _typed(t, "dkssud ")
        stray(t)
        assert t.window is None
        out = t.backspace(BS)
        assert out == [{"do": "send", "text": BS}], out


async def test_off_passes_everything_through_unchanged():
    t = A.Tracker(A.MODE_OFF)
    assert t.text("dkssud ") == [{"do": "send", "text": "dkssud "}]
    assert t.backspace(BS) == [{"do": "send", "text": BS}]
    assert t.other() == [] and t.result(1, True) == []


async def test_suggest_mode_and_an_old_server_send_a_plain_space_with_a_note():
    for t, can in ((A.Tracker(A.MODE_SUGGEST), True), (A.Tracker(A.MODE_ON), False)):
        _typed(t, "dkssud", can_fix=can)
        assert t.text(" ", can_fix=can) == [{"do": "send", "text": " "},
                                            {"do": "note", "what": "suggest", "to_mode": "ko"}]
        assert t.window is None


async def test_a_chunk_splits_at_the_space_and_preedit_is_not_judged():
    t = A.Tracker(A.MODE_ON)
    assert t.text("ㅗ디ㅣㅐ 가") == [{"do": "send", "text": "ㅗ디ㅣㅐ"},
                                   _fix(1, "ㅗ디ㅣㅐ", "hello", to_mode="en"),
                                   {"do": "send", "text": "가"}]
    t = A.Tracker(A.MODE_ON)
    assert t.text("ㅗ디ㅣㅐ ", preedit=True) == [{"do": "send", "text": "ㅗ디ㅣㅐ "}]


async def test_overflow_blocks_even_when_the_server_can_check_the_left_boundary():
    t = A.Tracker(A.MODE_ON)
    _typed(t, "a" * A.MAX_WORD + "dkssud")
    assert t.backspace(BS) == [{"do": "send", "text": BS}]
    _typed(t, "dkssud")
    assert t.text(" ", can_check_left=True) == [{"do": "send", "text": " "}]
    _typed(t, "dkssud")
    assert t.text(" ")[0]["do"] == "fix"                          # 경계를 지나면 다시 본다


async def test_classify_key_only_takes_plain_text_and_plain_backspace():
    assert A.classify_key("a", "a", b"a") == ("text", "a")
    assert A.classify_key("가", "가", "가".encode()) == ("text", "가")
    assert A.classify_key("backspace", None, b"\x7f") == ("bs", "\x7f")
    assert A.classify_key("left", None, b"\x1b[D")[0] == "other"
    assert A.classify_key("ctrl+c", "\x03", b"\x03")[0] == "other"
    # kitty 패널이 CSI u 로 바꾼 글자 · 편집 키 번역이 바꾼 키는 «글자» 가 아니다.
    assert A.classify_key("a", "a", b"\x1b[97u")[0] == "other"
    assert A.classify_key("home", None, None)[0] == "other"


async def test_the_answer_sheet_is_what_the_canonical_tracker_does_now():
    """Rust 는 답지(`tracker` 칸)로 잰다 — 답지가 정본보다 낡으면 그 대조는 옛 정본을 잰다."""
    path = os.path.join(ROOT, "client", "crates", "proto", "tests", "fixtures", "ime_autoswitch.json")
    with open(path, encoding="utf-8") as f:
        fx = json.load(f)
    assert fx["tracker"] == json.loads(json.dumps(gen_ime_autoswitch.tracker_rows()))
    assert fx["feedback_labels"] == [list(r) for r in A.FEEDBACK_LABELS]
    assert len(fx["tracker"]) >= 25


# ---- 2) 접착(가짜 앱) ─────────────────────────────────────────────────────────

class _App:
    def __init__(self, mode="on", knows=True, popup=None, config_path=None):
        self._config_path = config_path
        self.layout = {"active": 1, "popup": popup}
        self.knows = knows
        self.inputs = []
        self.cmds = []
        self.timers = []
        self.composited = 0
        self._key_seq = 0
        self.ime_show = True
        self.ime_state = "EN"
        C.set_mode(self, mode)

    def server_knows(self, name):
        return self.knows

    def send_input(self, data):
        self.inputs.append(data)

    def send_cmd(self, action, **kw):
        self.cmds.append((action, kw))

    def set_timer(self, secs, cb):
        self.timers.append((secs, cb))

    def _composite(self):
        self.composited += 1

    # ---- 키 한 건(정본 `on_key` 의 차례 그대로: 번호를 올리고 → 패스스루 자리) ----
    def key(self, name, ch=None):
        from pytmuxlib.clientutil import key_to_bytes
        self._key_seq += 1
        ev = Key(name, ch)
        data = key_to_bytes(ev)
        if data and not clientfeatures.autoswitch_key(self, ev, data):
            self.send_input(data)

    def type(self, s):
        for c in s:
            self.key("space" if c == " " else c, c)


async def test_glue_space_sends_ime_fix_to_the_active_pane():
    app = _App()
    app.type("dkssud ")
    assert b"".join(app.inputs) == b"dkssud", app.inputs
    assert app.cmds == [("ime-fix", {"pane": 1, "expect": "dkssud", "replace": "안녕", "then": " ",
                                     "wait_ms": A.FIX_WAIT_MS, "id": 1})]
    app.key("backspace")
    assert app.cmds[-1] == ("ime-fix", {"pane": 1, "expect": "안녕 ", "replace": "dkssud", "then": " ",
                                        "wait_ms": A.FIX_WAIT_MS, "id": 2, "fallback": "\x7f"})


async def test_glue_retypes_after_undo_and_repeated_backspaces():
    app = _App()
    app.type("gksrmf ")
    for _ in range(8):  # undo, then delete the restored word and space
        app.key("backspace")
    app.type("gksrmf ")
    assert b"".join(app.inputs) == b"gksrmf" + b"\x7f" * 7 + b"gksrmf"
    assert [kw.get("check_left") for _, kw in app.cmds] == [None, None, True]
    assert app.cmds[-1][1]["replace"] == "한글"


async def test_glue_empty_backspaces_need_server_capability_and_suppress_suggest():
    for mode, supports_check in (("on", True), ("on", False), ("suggest", True)):
        app = _App(mode)
        app.server_knows = lambda name: name == A.ACTION_FIX or supports_check
        for _ in range(3):
            app.key("backspace")
        app.type("gksrmf ")
        if mode == "on" and supports_check:
            assert [kw["check_left"] for _, kw in app.cmds] == [True]
            assert b"".join(app.inputs) == b"\x7f" * 3 + b"gksrmf"
        else:
            assert not app.cmds
            assert b"".join(app.inputs) == b"\x7f" * 3 + b"gksrmf "
        assert C.current_feedback(app) is None


async def test_glue_punctuation_sends_ime_fix_with_that_key_as_then():
    app = _App()
    app.type("dkssud.")
    assert b"".join(app.inputs) == b"dkssud", app.inputs
    assert app.cmds == [("ime-fix", {"pane": 1, "expect": "dkssud", "replace": "안녕", "then": ".",
                                     "wait_ms": A.FIX_WAIT_MS, "id": 1})]
    app.key("backspace")
    assert app.cmds[-1] == ("ime-fix", {"pane": 1, "expect": "안녕.", "replace": "dkssud", "then": ".",
                                        "wait_ms": A.FIX_WAIT_MS, "id": 2, "fallback": "\x7f"})
    # 제안 표시도 문장부호 경계에서 끝난다.
    app = _App("suggest")
    app.type("dkssud ")
    assert C.current_feedback(app) == "한?"
    app.type("x,")
    assert C.current_feedback(app) is None


async def test_glue_off_and_old_server_are_byte_identical():
    """I5 + 거절 갈래 — 꺼짐 · 옛 서버 · 제안만 모두 같은 바이트, `ime-fix` 0건."""
    keys = "dkssud gksrmf hello "
    outs = []
    for mode, knows in (("off", True), ("on", False), ("suggest", True)):
        app = _App(mode, knows)
        app.type(keys)
        app.key("backspace")
        assert app.cmds == [], (mode, knows, app.cmds)
        outs.append(b"".join(app.inputs))
    assert outs[0] == keys.encode() + b"\x7f"
    assert outs[0] == outs[1] == outs[2]


async def test_glue_off_does_not_touch_the_send_path():
    app = _App("off")
    from pytmuxlib.clientutil import key_to_bytes
    ev = Key("a", "a")
    assert clientfeatures.autoswitch_key(app, ev, key_to_bytes(ev)) is False
    assert app.inputs == [] and app.cmds == []


async def test_glue_a_missed_key_or_a_pane_switch_empties_the_word():
    app = _App()
    app.type("dkssud")
    app._key_seq += 1                          # 판·모드가 먹은 키 하나(패스스루 자리를 안 지났다)
    app.type(" ")
    assert app.cmds == []
    app = _App()
    app.type("dkssud")
    app.layout = {"active": 2, "popup": None}  # 패널이 바뀌었다
    app.type(" ")
    assert app.cmds == []
    app = _App()
    app.type("dkssud")
    C.reset(app)                               # 판 · 마우스 · 포커스 · 재접속
    app.type(" ")
    assert app.cmds == []


async def test_glue_a_popup_is_left_alone():
    app = _App(popup={"id": 99})
    app.type("dkssud ")
    assert app.cmds == [] and b"".join(app.inputs) == b"dkssud "


async def test_glue_paste_empties_the_word_unless_it_is_ime_commit_shaped():
    """Q6 잠정 — Textual 은 한글 확정분을 Paste 로 주는 단말이 있다(`on_paste` 주석). 짧은 한글
    낱자·음절만이면 친 글로 보고, 그 밖의 붙여넣기는 버퍼를 비운다."""
    app = _App()
    app.type("dkssud")
    C.paste(app, "hello world")
    app.type(" ")
    assert app.cmds == []
    app = _App()
    C.paste(app, "ㅗ디ㅣㅐ")
    app.type(" ")
    assert app.cmds and app.cmds[-1][1]["replace"] == "hello", app.cmds
    assert app.inputs == [b" "] or app.inputs == [], app.inputs  # 붙여넣기 글은 호출부의 `paste` 가 보낸다


async def test_glue_reply_shows_feedback_even_with_the_badge_off():
    app = _App()
    app.ime_show = False
    app.type("dkssud ")
    assert C.current_feedback(app) is None
    clientfeatures.autoswitch_reply(app, {"t": "ime_fix", "ok": True, "why": "ok", "pane": 1, "id": 1})
    assert C.current_feedback(app) == "EN→한"
    assert app.timers and app.timers[-1][0] >= C.FEEDBACK_SECONDS["fix"]
    # 그 낱말이 배지 자리에 실제로 그려진다(호출부 — `client_render`).
    cells = [[(" ", Style()) for _ in range(40)] for _ in range(3)]
    app._active_cursor_xy = (0, 1)
    app._active_pane_right = 40
    app._tab_close_zone = (0, 0, 9)
    app.theme_variables = {}
    IME.client_render(app, cells, 40, 3)
    row = "".join(c[0] for c in cells[1])
    assert "[EN→한]" in row, row
    # 시간이 지나면 걷힌다.
    app._ime_feedback = ("EN→한", "fix", time.monotonic() - 1)
    assert C.current_feedback(app) is None


async def test_glue_refused_reply_has_no_feedback_and_suggest_ends_at_the_next_boundary():
    app = _App()
    app.type("dkssud ")
    clientfeatures.autoswitch_reply(app, {"t": "ime_fix", "ok": False, "why": "noecho", "pane": 1, "id": 1})
    assert C.current_feedback(app) is None
    app = _App("suggest")
    app.type("dkssud ")
    assert C.current_feedback(app) == "한?"
    app.type("x ")
    assert C.current_feedback(app) is None


# ---- 3) 명령 · 옵션 ──────────────────────────────────────────────────────────

class _CmdApp:
    def __init__(self):
        self.ime_autoswitch = "off"
        self.sent = []
        self.messages = []

    def send_cmd(self, action, **kw):
        self.sent.append((action, kw))

    def display_message(self, m):
        self.messages.append(m)


async def test_the_command_toggles_and_carries_explicit_values():
    app = _CmdApp()
    assert IME.handle_command(app, "ime-autoswitch", []) is True
    assert app.ime_autoswitch == "on" and app.sent[-1] == ("set_ime_autoswitch", {"value": None})
    IME.handle_command(app, "ime-autoswitch", ["suggest"])
    assert app.ime_autoswitch == "suggest" and app.sent[-1][1] == {"value": "suggest"}
    IME.handle_command(app, "ime-autoswitch", [])
    assert app.ime_autoswitch == "off"          # suggest 의 토글은 off
    IME.handle_command(app, "ime-autoswitch", ["bogus"])
    assert app.ime_autoswitch == "on" and app.sent[-1][1] == {"value": None}  # 모르는 인자 = 토글
    assert app.messages


async def test_the_server_owns_the_value_and_status_carries_it():
    srv = types.SimpleNamespace(saved=0)
    srv._save_opts = lambda: setattr(srv, "saved", srv.saved + 1)
    IME.server_opts_init(srv, {})
    assert srv.ime_autoswitch == "on"            # 저장값 없으면 on(pytmux-873 · 사용자 결정 2026-12-22)
    assert IME.server_opts_serialize(srv)["ime_autoswitch"] == "on"
    msg = {}
    IME.server_status(srv, None, None, msg, True)
    assert msg["ime_autoswitch"] == "on"         # 붙는 클라에게도 on 이 간다
    IME.server_opts_init(srv, {"plugin_opts": {"ime_autoswitch": "off"}})
    assert srv.ime_autoswitch == "off"           # 사용자가 끈 값은 지킨다
    IME.server_opts_init(srv, {"plugin_opts": {"ime_autoswitch": "weird"}})
    assert srv.ime_autoswitch == "off"           # 모르는 값도 off
    assert IME.server_command(srv, None, None, "set_ime_autoswitch", {"value": None}) == "broadcast"
    assert srv.ime_autoswitch == "on" and srv.saved == 1
    assert IME.server_opts_serialize(srv)["ime_autoswitch"] == "on"
    msg = {}
    IME.server_status(srv, None, None, msg, True)
    assert msg["ime_autoswitch"] == "on"
    msg = {}
    IME.server_status(srv, None, None, msg, False)
    assert "ime_autoswitch" not in msg
    app = _App("off")
    IME.client_status(app, {"ime_autoswitch": "on"})
    assert app.ime_autoswitch == "on" and C.tracker(app).mode == "on"
    IME.client_status(app, {})                    # 키가 없으면 지킨다
    assert app.ime_autoswitch == "on"


# ---- 4) 호출부(라이브 앱) ─────────────────────────────────────────────────────

async def test_on_key_sends_ime_fix_and_dispatch_feeds_the_reply_live():
    srv, task, sock = await server_only()
    try:
        app = make_app(sock, None, None)
        async with app.run_test(size=(80, 24)) as pilot:
            await wait_until(pilot, lambda: app.layout.get("active") is not None
                             and app.server_knows("ime-fix"))
            app.mode = "normal"
            C.set_mode(app, "on")
            sent = []
            real = app.send_cmd

            def spy(action, **kw):
                sent.append((action, kw))
                if action != "ime-fix":
                    return real(action, **kw)
            app.send_cmd = spy
            for c in "dkssud":
                app.on_key(Key(c, c))
            app.on_key(Key("space", " "))
            fixes = [kw for a, kw in sent if a == "ime-fix"]
            assert fixes and fixes[0]["expect"] == "dkssud" and fixes[0]["replace"] == "안녕", sent
            assert fixes[0]["pane"] == app.layout.get("active")
            # 회신 한 줄이 `_dispatch` 를 지나 배지 피드백이 된다.
            app._dispatch({"t": "ime_fix", "ok": True, "why": "ok",
                           "pane": fixes[0]["pane"], "id": fixes[0]["id"]})
            assert C.current_feedback(app) == "EN→한"
            # 꺼져 있으면 스페이스는 평소 입력이다(호출부의 I5).
            C.set_mode(app, "off")
            sent.clear()
            for c in "dkssud ":
                app.on_key(Key("space" if c == " " else c, c))
            assert not [a for a, _ in sent if a == "ime-fix"]
    finally:
        await teardown(srv, task, sock)


def test_m4_leading_dot_keeps_a_hidden_filename():
    t = A.Tracker("on")
    assert t.text(".dkssud ") == [{"do": "send", "text": ".dkssud "}]
    assert t.why_counts == {"not-word": 1}
    assert t.text("dkssud ")[-1]["do"] == "fix"
    assert t.text(".dkssud ") == [{"do": "send", "text": ".dkssud "}]
    assert t.why_counts["not-word"] == 2


def test_m4_undo_survives_closing_punctuation_and_space():
    t = A.Tracker("on")
    assert t.text('"dkssud,')[-1] == _fix(1, '"dkssud', '"\uc548\ub155', then=",")
    assert t.text('")! ') == [{"do": "send", "text": '")! '}]
    assert t.backspace(BS) == [_fix(2, '"\uc548\ub155,")! ', '"dkssud',
                                    fallback=BS, undo=True, to_mode=None, then=',")! ')]


def test_m4_learns_two_accepted_undos_next_to_the_real_scratch_config(tmp_path):
    import os
    from unittest.mock import patch
    from pytmuxlib.keymap import config_path_for_write

    config = tmp_path / "gate" / "config"
    config.parent.mkdir()
    path = config.with_name("ime-keep.txt")
    config.touch()
    initial = b"\xef\xbb\xbfGksrmf\r\n"
    path.write_bytes(initial)
    assert config.is_file() and path.is_file() and path.parent == config.parent

    fallback = tmp_path / "home"
    fallback.mkdir()
    (fallback / "config").touch()
    with patch.dict(os.environ, {"PYTMUX_CONFIG": str(config), "PYTMUX_HOME": str(fallback)}):
        app = _App(config_path=config_path_for_write())
        tracker = C.tracker(app)
    assert tracker.keep_path == path and tracker.keep_path.is_file()
    assert tracker.text("gksrmf ") == [{"do": "send", "text": "gksrmf "}]

    def undo(word, fix_ok=True, undo_ok=True):
        fix = tracker.text(word + " ")[-1]
        assert fix["do"] == "fix"
        undo_fix = tracker.backspace(BS)[0]
        assert undo_fix["undo"]
        tracker.result(fix["id"], fix_ok)
        tracker.result(undo_fix["id"], undo_ok)

    undo("“dkssud”", fix_ok=False)
    undo("“dkssud”", undo_ok=False)
    undo("“dkssud”")
    assert path.read_bytes() == initial
    undo("dkssud")
    learned = initial + b"dkssud\r\n"
    assert path.read_bytes() == learned
    assert tracker.text("dkssud ") == [{"do": "send", "text": "dkssud "}]

    undo("ㅗ디ㅣㅐ")
    undo("ㅗ디ㅣㅐ")
    assert path.read_bytes() == learned
    assert A.Tracker("on", keep_path=path).text("dkssud ") == [{"do": "send", "text": "dkssud "}]
    from pytmuxlib import clientdiag
    from pytmuxlib.clientcmd import _CommandMixin

    stats = clientdiag.collect_stats(app)
    assert stats["ime_why"] == {"user-keep": 2, "e-implausible": 4, "e-certain": 2}
    screens = []
    app.aliases = {}
    app.push_screen = screens.append
    _CommandMixin._run_command(app, "debug-stats")
    assert app.cmds[-1] == ("debug_stats", {})
    table = "\n".join(map(str, screens[0]._lines))
    assert "e-certain: 2" in table and "user-keep: 2" in table
    assert all(word not in table for word in ("dkssud", "gksrmf", "ㅗ디ㅣㅐ"))


def test_m4_live_keep_reload(tmp_path):
    path = tmp_path / "ime-keep.txt"
    t = A.Tracker("on", user_keep=["gksrmf"], keep_path=path)
    assert t.text("dkssud ")[-1]["do"] == "fix"
    path.write_text("dkssud\n", encoding="utf-8")
    assert t.text("dkssud ") == [{"do": "send", "text": "dkssud "}]
    path.write_text("dkssud-longer\n", encoding="utf-8")
    assert t.text("dkssud ")[-1]["do"] == "fix"
    path.unlink()
    assert t.text("gksrmf ") == [{"do": "send", "text": "gksrmf "}]
