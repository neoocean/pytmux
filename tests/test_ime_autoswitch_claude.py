"""한/영 자동 전환 — `ime-autoswitch claude`(pytmux-962 · 시나리오 부록 C Q9).

뜻: 전경이 Claude Code 인 패널에서는 `on` 처럼, 그 밖 패널에서는 `off` 와 **같은 바이트**(I5).

판정 자리는 **클라**다 — 서버 status 의 `panes_claude[].claude`(작성창 인계 · `claude/editkeys` · GUI
`Session::is_claude_pane` 과 같은 값). 서버 게이트(`ime-fix` 거절)로 두면 셸 패널에서도 낱말 버퍼가 쌓이고
스페이스가 `ime-fix` 로 나가 에코를 기다린다 — I5(«낱말 버퍼조차 쌓지 않는다» · 지연 0)를 못 지킨다.

재는 것:
  · 풀이 표 `resolve_mode` 와 값 목록(`cmdmap.AUTOSWITCH_MODES` == `autoswitch.SETTINGS`).
  · 접착 — Claude 패널은 `on` 과 같은 `ime-fix`, 셸 패널은 `off` 와 한 바이트도 안 다르고 상태도 0.
  · 패널 전환 · Claude 가 끝남(같은 패널이 셸로) — 버퍼가 비워진다.
  · 명령 · 옵션 · 안내 문구 · 토글(`claude` → `off`).
  · 호출부 — 라이브 앱 `on_key` 가 Claude 패널에서만 `ime-fix` 를 낸다.
"""
import types

import harness  # noqa: F401  (경로 설정)
from harness import make_app, server_only, teardown, wait_until
from textual.events import Key

from pytmuxlib import clientfeatures  # noqa: E402
from pytmuxlib import ime as IME  # noqa: E402
from pytmuxlib.ime import autoswitch as A  # noqa: E402
from pytmuxlib.ime import autoswitch_client as C  # noqa: E402
from pytmuxlib.ime import cmdmap  # noqa: E402


class _App:
    """가짜 정본 앱 — `test_ime_autoswitch_client._App` 과 같은 차례(번호를 올리고 → 패스스루 자리)에
    `pane_claude`(서버 status `panes_claude` 를 흡수한 표)를 더했다."""

    def __init__(self, mode="claude", claude_panes=(1,), active=1, knows=True):
        self.layout = {"active": active, "popup": None}
        self.pane_claude = {p: {"id": p, "claude": "idle"} for p in claude_panes}
        self.knows = knows
        self.inputs = []
        self.cmds = []
        self.timers = []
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
        pass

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


# ---- 1) 값과 풀이 ─────────────────────────────────────────────────────────────

async def test_the_setting_list_and_the_resolve_table():
    assert cmdmap.AUTOSWITCH_MODES == A.SETTINGS == ("off", "suggest", "on", "claude")
    assert A.MODES == ("off", "suggest", "on")        # 상태 기계의 모드는 그대로 셋이다
    table = {(m, c): A.resolve_mode(m, c) for m in A.SETTINGS + ("bogus",) for c in (False, True)}
    assert table == {
        ("off", False): "off", ("off", True): "off",
        ("suggest", False): "suggest", ("suggest", True): "suggest",
        ("on", False): "on", ("on", True): "on",
        ("claude", False): "off", ("claude", True): "on",
        ("bogus", False): "off", ("bogus", True): "off",
    }
    # 상태 기계에 설정 값이 그대로 오면 `off` 다(모르면 안 켠다).
    assert A.Tracker(A.MODE_CLAUDE).mode == A.MODE_OFF
    assert cmdmap.autoswitch_arg(["Claude"]) == "claude"


# ---- 2) 접착 ─────────────────────────────────────────────────────────────────

async def test_claude_pane_corrects_like_on():
    keys = "dkssud "
    on = _App("on")
    on.type(keys)
    cl = _App("claude")
    cl.type(keys)
    assert cl.cmds == on.cmds and cl.inputs == on.inputs
    assert cl.cmds and cl.cmds[0][0] == "ime-fix" and cl.cmds[0][1]["replace"] == "안녕", cl.cmds
    # 되돌리기도 같다.
    on.key("backspace")
    cl.key("backspace")
    assert cl.cmds == on.cmds and cl.inputs == on.inputs
    assert cl.cmds[-1][1]["expect"] == "안녕 " and cl.cmds[-1][1]["fallback"] == "\x7f"


async def test_shell_pane_is_byte_identical_to_off_and_keeps_no_state():
    """I5 — `claude` 설정의 셸 패널은 `off` 와 같은 바이트 · `ime-fix` 0건 · 낱말 버퍼 0."""
    keys = "dkssud gksrmf hello "
    off = _App("off")
    off.type(keys)
    off.key("backspace")
    for claude_panes in ((), (2,)):          # Claude 패널이 없다 · 다른 패널만 Claude 다
        sh = _App("claude", claude_panes=claude_panes)
        sh.type(keys)
        sh.key("backspace")
        assert sh.cmds == [] and off.cmds == []
        assert b"".join(sh.inputs) == b"".join(off.inputs) == keys.encode() + b"\x7f"
        assert sh.inputs == off.inputs        # 보내는 단위까지 같다(키마다 한 번)
        t = C.tracker(sh)
        assert t.mode == A.MODE_OFF and t.buf == "" and t.window is None and not t.pending
        assert getattr(sh, "_ime_seen", None) is None   # 놓친 키 장부조차 안 건드렸다
    # status 의 `claude` 칸이 거짓값(권한 상자 프레임 등)이면 Claude 패널이 아니다.
    sh = _App("claude")
    sh.pane_claude = {1: {"id": 1, "claude": None}}
    sh.type(keys)
    assert sh.cmds == [] and b"".join(sh.inputs) == keys.encode()


async def test_a_pane_switch_or_claude_ending_resolves_again_and_empties_the_word():
    # Claude 패널에서 치다가 셸 패널로 — 스페이스는 평소 입력이다.
    app = _App("claude", claude_panes=(1,))
    app.type("dkssud")
    app.layout = {"active": 2, "popup": None}
    app.type(" ")
    assert app.cmds == [] and app.inputs[-1] == b" "
    # 셸 패널에서 친 낱말을 들고 Claude 패널로 돌아와도 그 낱말은 판정하지 않는다.
    app = _App("claude", claude_panes=(1,), active=2)
    app.type("dkssud")
    app.layout = {"active": 1, "popup": None}
    app.type(" ")
    assert app.cmds == []
    app.type("dkssud ")
    assert [a for a, _ in app.cmds] == ["ime-fix"]
    # 같은 패널에서 Claude 가 끝났다(status 의 항목이 빠졌다) — 낱말 중간이어도 버퍼를 버린다.
    app = _App("claude")
    app.type("dkssud")
    app.pane_claude = {}
    app.type(" ")
    assert app.cmds == [] and C.tracker(app).buf == ""


async def test_shell_pane_drops_a_leftover_feedback():
    app = _App("claude", claude_panes=(1,))
    app._ime_feedback = ("한?", "suggest", None)
    app.layout = {"active": 2, "popup": None}
    app.type("a")
    assert app._ime_feedback is None


# ---- 3) 명령 · 옵션 · 안내 ────────────────────────────────────────────────────

class _CmdApp:
    def __init__(self):
        self.ime_autoswitch = "off"
        self.sent = []
        self.messages = []

    def send_cmd(self, action, **kw):
        self.sent.append((action, kw))

    def display_message(self, m):
        self.messages.append(m)


async def test_the_command_sets_claude_and_says_where_it_is_on():
    from pytmuxlib import i18n
    app = _CmdApp()
    assert IME.handle_command(app, "ime-autoswitch", ["claude"]) is True
    assert app.ime_autoswitch == "claude" and app.sent[-1] == ("set_ime_autoswitch", {"value": "claude"})
    assert app.messages[-1] == i18n.t("ime.autoswitch.now_claude")
    assert "Claude" in app.messages[-1]
    IME.handle_command(app, "ime-autoswitch", [])
    assert app.ime_autoswitch == "off"           # claude 의 토글은 off(suggest 와 같다)
    assert IME.next_autoswitch("claude", None) == "off"
    assert IME.next_autoswitch("on", "claude") == "claude"


async def test_the_server_keeps_claude_as_an_option():
    srv = types.SimpleNamespace(saved=0)
    srv._save_opts = lambda: setattr(srv, "saved", srv.saved + 1)
    IME.server_opts_init(srv, {"plugin_opts": {"ime_autoswitch": "claude"}})
    assert srv.ime_autoswitch == "claude"
    IME.server_opts_init(srv, {})
    assert IME.server_command(srv, None, None, "set_ime_autoswitch", {"value": "claude"}) == "broadcast"
    assert srv.ime_autoswitch == "claude" and srv.saved == 1
    assert IME.server_opts_serialize(srv)["ime_autoswitch"] == "claude"
    msg = {}
    IME.server_status(srv, None, None, msg, True)
    assert msg["ime_autoswitch"] == "claude"
    # 클라는 설정 값을 지키고 상태 기계에는 푼 값을 먹인다.
    app = _App("off", claude_panes=())
    IME.client_status(app, {"ime_autoswitch": "claude"})
    assert app.ime_autoswitch == "claude" and C.tracker(app).mode == "off"
    app.pane_claude = {1: {"id": 1, "claude": "busy"}}
    IME.client_status(app, {"ime_autoswitch": "claude"})
    assert C.tracker(app).mode == "on"


async def test_the_choice_prompt_offers_claude():
    from pytmuxlib import tooltable
    choices = tooltable.TOOL_COMMAND_OPTIONS["ime-autoswitch"][0]["choices"]
    assert ("Claude 패널만", "claude") in choices
    assert {v for _, v in choices if v} == set(A.SETTINGS)


# ---- 4) 호출부(라이브 앱) ─────────────────────────────────────────────────────

async def test_on_key_corrects_only_in_a_claude_pane_live():
    srv, task, sock = await server_only()
    try:
        app = make_app(sock, None, None)
        async with app.run_test(size=(80, 24)) as pilot:
            await wait_until(pilot, lambda: app.layout.get("active") is not None
                             and app.server_knows("ime-fix"))
            app.mode = "normal"
            C.set_mode(app, "claude")
            sent = []
            inputs = []
            real = app.send_cmd
            real_in = app.send_input

            def spy(action, **kw):
                sent.append((action, kw))
                if action != "ime-fix":
                    return real(action, **kw)

            def spy_in(data):
                inputs.append(data)
                return real_in(data)
            app.send_cmd = spy
            app.send_input = spy_in
            active = app.layout.get("active")
            # 셸 패널(서버가 Claude 라고 안 한다) — 평소 입력이다. (키 사이에 await 가 없어 status 가
            # 끼어들지 않는다.)
            app.pane_claude = {}
            for c in "dkssud ":
                app.on_key(Key("space" if c == " " else c, c))
            assert not [a for a, _ in sent if a == "ime-fix"], sent
            assert b"".join(inputs) == b"dkssud "
            # 같은 패널을 Claude 패널로 — 스페이스가 `ime-fix` 로 나간다.
            app.pane_claude = {active: {"id": active, "claude": "idle"}}
            for c in "dkssud ":
                app.on_key(Key("space" if c == " " else c, c))
            fixes = [kw for a, kw in sent if a == "ime-fix"]
            assert fixes and fixes[0]["expect"] == "dkssud" and fixes[0]["pane"] == active, sent
    finally:
        await teardown(srv, task, sock)
