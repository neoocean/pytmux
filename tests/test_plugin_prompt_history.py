"""claude-prompt-history 플러그인 테스트 — 서버 추적/status/스크롤백 점프, 미리보기
렌더, 라이브 팝업 플로, delete-to-disable.

하이픈 패키지라 importlib.import_module 로 가져온다(다른 플러그인 테스트와 동일)."""
import importlib

import harness  # noqa: F401  (sys.path 주입)
from harness import wait_until
from rich.style import Style

import pytmuxlib.plugins as plugins
from pytmuxlib import featurecalls_io   # 서버가 블록을 묻는 자리(pytmux-809 S10)

_PKG = "pytmuxlib.claude.prompthistory"
server = importlib.import_module(_PKG + ".server")
render = importlib.import_module(_PKG + ".render")

_CMDS = {"prompt-history", "prompts", "ph", "prompt-history-lines", "ph-lines"}


# --------------------------------------------------------------------------- #
# server.py — 추적/status/점프 (실제 Pane)
# --------------------------------------------------------------------------- #
def _claude_pane():
    from pytmuxlib.model import Pane
    p = Pane(-1, -1, 40, 6)
    p._claude = "idle"
    p._ph_history = []
    p._ph_inbuf = ""
    return p


async def test_track_input_records_and_dedups():
    p = _claude_pane()
    server.track_input(p, b"first prompt\r")
    server.track_input(p, b"first prompt\r")           # 연속 중복 → 무시
    server.track_input(p, b"multi line one\nline two\r")  # \n=줄바꿈 누적(한 항목)
    server.track_input(p, b"part")                     # 미제출(Enter 없음)
    assert p._ph_history == ["first prompt", "multi line one\nline two"]
    server.track_input(p, b"ial\r")                    # 이어서 제출 → 'partial'
    assert p._ph_history[-1] == "partial"


async def test_track_input_skips_escape_sequences():
    p = _claude_pane()
    # 화살표키(CSI) 가 섞여도 본문만 누적.
    server.track_input(p, b"ab\x1b[Dcd\r")
    assert p._ph_history == ["abcd"]


async def test_track_input_ctrl_c_drops_buffer():
    """Ctrl+C 로 버린 입력이 다음 제출에 붙지 않는다(pytmux-561 — 제보 화면의
    `…4000119401_*/clear` 가 그 모양이었다)."""
    p = _claude_pane()
    server.track_input(p, b"! p4 opened 4000119401_*")
    server.track_input(p, b"\x03")
    server.track_input(p, b"/clear\r")
    assert p._ph_history == ["/clear"], p._ph_history


async def test_track_input_double_esc_drops_buffer():
    """Esc 두 번(800ms 이하 — claude 2.1.300 의 `R4` 창)이면 claude 가 입력칸을 비우므로
    누적분도 버린다(pytmux-562). 패널로 가는 ESC 는 `\\x1b` 한 바이트짜리 입력으로 온다."""
    p = _claude_pane()
    server.track_input(p, b"discarded draft", now=10.0)
    server.track_input(p, b"\x1b", now=10.0)
    server.track_input(p, b"\x1b", now=10.5)
    server.track_input(p, b"fresh\r", now=11.0)
    assert p._ph_history == ["fresh"], p._ph_history
    # 경계: 정확히 800ms 도 두 번이다(claude 는 `<=`).
    server.track_input(p, b"draft", now=20.0)
    server.track_input(p, b"\x1b", now=20.0)
    server.track_input(p, b"\x1b", now=20.8)
    server.track_input(p, b"x\r", now=21.0)
    assert p._ph_history[-1] == "x", p._ph_history
    # 한 입력에 둘이 붙어 와도 두 번이다.
    server.track_input(p, b"draft", now=30.0)
    server.track_input(p, b"\x1b\x1b", now=30.0)
    server.track_input(p, b"y\r", now=30.1)
    assert p._ph_history[-1] == "y", p._ph_history


async def test_track_input_single_or_slow_esc_keeps_buffer():
    """대조군: 맨몸 ESC 한 번·900ms 떨어진 두 번·Alt+키(ESC+글자)·CSI 는 claude 가 안
    비우므로 누적분을 지키고, 비운 뒤 셋째 ESC 는 새 첫 번째다(`R4` 의 대기 해제)."""
    p = _claude_pane()
    server.track_input(p, b"keep", now=1.0)
    server.track_input(p, b"\x1b", now=1.0)              # 한 번
    server.track_input(p, b"\x1b", now=1.9)              # 900ms — 새 첫 번째
    server.track_input(p, b"\x1bb", now=2.0)             # Alt+b — 누름 아님
    server.track_input(p, b"\x1b[D", now=2.1)            # ← — 누름 아님
    server.track_input(p, b" me\r", now=2.2)
    assert p._ph_history == ["keep me"], p._ph_history
    # 둘로 비운 직후의 셋째는 짝이 없다 — 넷째가 와야 다시 비운다.
    server.track_input(p, b"a", now=5.0)
    server.track_input(p, b"\x1b", now=5.0)
    server.track_input(p, b"\x1b", now=5.1)              # 비움
    server.track_input(p, b"b", now=5.2)
    server.track_input(p, b"\x1b", now=5.3)              # 새 첫 번째
    server.track_input(p, b"c\r", now=5.4)
    assert p._ph_history[-1] == "bc", p._ph_history


async def test_track_input_gated_on_claude():
    p = _claude_pane()
    p._claude = None                                   # Claude 아님 → 기록 안 함
    server.track_input(p, b"ignored\r")
    assert p._ph_history == []


async def test_status_fields_debounce():
    p = _claude_pane()
    p._ph_history = ["a", "b"]

    class Srv:
        _ph_max_lines = 2

    class Win:
        def panes(self):
            return [p]

    srv, win = Srv(), Win()
    msg = {}
    server.status_fields(srv, win, msg, False)          # 첫 전송: 실림
    assert msg["ph_max_lines"] == 2
    assert msg["ph_panes"] == [{"id": p.id, "h": ["a", "b"], "ids": [0, 1]}]
    msg2 = {}
    server.status_fields(srv, win, msg2, False)          # 변화 없음 → h 생략
    assert msg2["ph_panes"] == [{"id": p.id}]
    p._ph_history.append("c")
    msg3 = {}
    server.status_fields(srv, win, msg3, False)          # 변함 → 다시 실림
    assert msg3["ph_panes"] == [{"id": p.id, "h": ["a", "b", "c"], "ids": [0, 1, 2]}]
    msg4 = {}
    server.status_fields(srv, win, msg4, True)           # full → 항상 실림
    assert msg4["ph_panes"] == [{"id": p.id, "h": ["a", "b", "c"], "ids": [0, 1, 2]}]


async def test_status_fields_debounce_is_per_client_and_resends_after_absence():
    """pytmux-692: 고정 프롬프트 바가 간혹 안 섰다. 클라는 `ph_panes` 에 없는 패널의 이력을
    버리는데, 「보냈다」 기록이 패널 하나에 있어 ① 목록에서 빠졌다 돌아온 패널과 ② 둘째
    클라에게는 `h` 가 다시 안 실렸다 — 클라는 빈 이력을 들고 바를 못 세운다."""
    p = _claude_pane()
    p._ph_history = ["a"]

    class Srv:
        _ph_max_lines = 3

    class Win:
        def __init__(self, panes):
            self._p = panes

        def panes(self):
            return self._p

    class Client:
        pass

    srv, win, gui, phone = Srv(), Win([p]), Client(), Client()

    def send(c, w=win, full=False):
        msg = {}
        server.status_fields(srv, w, msg, full, c)
        return msg["ph_panes"]

    assert send(gui) == [{"id": p.id, "h": ["a"], "ids": [0]}]
    assert send(gui) == [{"id": p.id}]                      # 디바운스는 그대로
    # ② 클라 둘 — 한쪽이 받아 갔어도 다른 쪽은 자기 몫을 받는다.
    p._ph_history.append("b")
    assert send(gui) == [{"id": p.id, "h": ["a", "b"], "ids": [0, 1]}]
    assert send(phone) == [{"id": p.id, "h": ["a", "b"], "ids": [0, 1]}]
    assert send(phone) == [{"id": p.id}]
    # ① 패널이 목록에서 빠졌다(다른 탭이 활성) 돌아오면 다시 싣는다.
    assert send(gui, w=Win([])) == []
    assert send(gui) == [{"id": p.id, "h": ["a", "b"], "ids": [0, 1]}]
    # ①' Claude 판정이 잠깐 꺼졌다 켜져도 같다.
    p._claude = None
    assert send(gui) == []
    p._claude = "idle"
    assert send(gui) == [{"id": p.id, "h": ["a", "b"], "ids": [0, 1]}]
    # 클라를 모르는 구 호출부도 빠졌다 돌아오면 다시 싣는다.
    assert send(None)[0].get("h") == ["a", "b"]
    assert send(None) == [{"id": p.id}]
    p._claude = None
    send(None)
    p._claude = "idle"
    assert send(None) == [{"id": p.id, "h": ["a", "b"], "ids": [0, 1]}]


async def test_registry_passes_client_only_to_plugins_that_ask():
    """pytmux-692: 레지스트리는 `server_status_wants_client` 를 세운 플러그인에만
    `client=` 를 넘긴다 — 나머지 훅의 모양(인자 다섯)은 그대로다."""
    from pytmuxlib.plugins import Registry
    got = {}

    class Old:
        name = "old"

        def server_status(self, server, sess, win, msg, full):
            got["old"] = True

    class New:
        name = "new"
        server_status_wants_client = True

        def server_status(self, server, sess, win, msg, full, client=None):
            got["new"] = client

    reg = Registry([Old(), New()])
    marker = object()
    reg.server_status(None, None, None, {}, False, client=marker)
    assert got == {"old": True, "new": marker}, got


async def test_scroll_to_prompt_finds_and_guards():
    p = _claude_pane()
    for i in range(10):
        p.feed(f"before{i:02d}\r\n".encode())
    p.feed(b"> jump target line\r\n")
    p._ph_history = ["jump target line"]
    for i in range(30):
        p.feed(f"after{i:02d}\r\n".encode())

    class Sess:
        class active_window:
            active_pane = p

    assert p.scroll == 0
    assert server.scroll_to_prompt(None, Sess(), 0) is True
    assert p.scroll > 0
    rows, _ = p.render(False)
    top = "".join(s[0] for s in rows[0])
    assert "jump target line" in top, top
    # 범위 밖 인덱스 → False
    assert server.scroll_to_prompt(None, Sess(), 9) is False
    # 스크롤백에 없는 텍스트 → False
    p._ph_history = ["not in scrollback at all"]
    assert server.scroll_to_prompt(None, Sess(), 0) is False


def _two_pane_sess():
    """활성 패널 a(이력 없음) + 비활성 패널 b(점프 대상이 스크롤백에 있음)."""
    a = _claude_pane()
    b = _claude_pane()
    a.id, b.id = 101, 102
    for i in range(10):
        b.feed(f"before{i:02d}\r\n".encode())
    b.feed(b"> only in b\r\n")
    for i in range(30):
        b.feed(f"after{i:02d}\r\n".encode())
    b._ph_history = ["only in b"]

    class Win:
        active_pane = a

        def panes(self):
            return [a, b]

    class Sess:
        active_window = Win()

    return a, b, Sess()


async def test_jump_goes_to_the_pane_the_popup_showed():
    """pytmux-587 ①: 비활성 패널의 고정 바로 연 판에서 점프하면 **그 패널**이 굴러간다.
    종전에는 index 만 가 서버가 활성 패널을 굴렸다(여기서는 a — 이력이 없어 실패)."""
    a, b, sess = _two_pane_sess()
    assert server.scroll_to_prompt(None, sess, 0) is False          # 옛 길 = 활성 패널
    assert server.scroll_to_prompt(None, sess, 0, pane_id=102) is True
    assert b.scroll > 0 and a.scroll == 0
    # 없는 id 는 활성 패널로 물러난다(구버전 클라와 같은 답).
    assert server.scroll_to_prompt(None, sess, 0, pane_id=999) is False


async def test_canon_popup_sends_its_own_pane_with_the_jump():
    """정본 팝업 `jump_to` 가 자기 패널을 싣는다 — 빼면 위 서버 고침이 정본에서 안 쓰인다."""
    screen = importlib.import_module(_PKG + ".screen")
    sent = []

    class App:
        def send_cmd(self, action, **kw):
            sent.append((action, kw))

    s = screen.PromptHistoryScreen.__new__(screen.PromptHistoryScreen)
    s._pane_id = 102
    s.dismiss = lambda _v: None
    type(s).app = property(lambda self: App())
    try:
        s.jump_to(0)
    finally:
        del type(s).app
    assert sent == [("ph_scroll_to", {"index": 0, "pane": 102})], sent


async def test_plugin_screen_opens_and_jumps_for_the_named_pane():
    """GUI 길(pytmux-587): `plugin_open prompt-history pane=<id>` 는 그 패널의 이력을, 줄 key 는
    `<패널>:<자리>` 라 jump 도 그 패널로 간다."""
    plugin = importlib.import_module(_PKG).PLUGIN
    a, b, sess = _two_pane_sess()

    class Srv:
        _ph_max_lines = 3

        def _broadcast_session(self, _s):
            pass

    spec = plugin.plugin_screen(Srv(), sess, {"do": "open", "name": "prompt-history",
                                              "args": ["pane=102"]})
    assert [r["label"] for r in spec["rows"]] == ["only in b"], spec
    key = spec["rows"][0]["key"]
    assert key == "102:0", key
    out = plugin.plugin_screen(Srv(), sess, {"id": "prompt-history", "do": "jump",
                                             "row": 0, "input": key})
    assert out == {"t": "plugin_screen_close", "id": "prompt-history"}, out
    assert b.scroll > 0 and a.scroll == 0
    # 인자 없이 열면 종전대로 활성 패널(a — 비었다).
    spec = plugin.plugin_screen(Srv(), sess, {"do": "open", "name": "prompt-history",
                                              "args": []})
    assert spec["rows"] == [], spec


def _prompt_history_spec_context(pane):
    from types import SimpleNamespace
    from pytmuxlib.servercmd import ServerCmdMixin
    from pytmuxlib.serverremote import ServerRemoteMixin

    class Srv(ServerCmdMixin):
        _notice_msg = staticmethod(ServerRemoteMixin._notice_msg)

        def __init__(self):
            self.plugins = plugins.load()
            self.broadcasts = []
            self.sent = []

        def _broadcast_session(self, sess):
            self.broadcasts.append(sess)

        async def _send_to(self, client, msg):
            self.sent.append((client, msg))

    win = SimpleNamespace(active_pane=pane, panes=lambda: [pane])
    srv, sess = Srv(), SimpleNamespace(active_window=win)
    return srv, sess, SimpleNamespace(plugin_state={})


async def _open_prompt_history_spec(srv, sess, client):
    await srv._cmd_plugin_open(client, sess, {"name": "prompt-history"})
    recipient, spec = srv.sent.pop()
    assert recipient is client and spec["t"] == "plugin_screen"
    return spec


async def test_plugin_screen_jumps_to_selected_history_id_with_duplicate_prompts():
    p = _claude_pane()
    for text in ("same first line", "between", "same first line"):
        server.track_input(p, text.encode() + b"\r")
        p.feed(f"> {text}\r\nanswer\r\n".encode())
    p.feed(b"after\r\n" * 12)
    srv, sess, client = _prompt_history_spec_context(p)
    blocks = featurecalls_io.pane_blocks(p)
    assert [b.get("history_id") for b in blocks] == [0, 1, 2]
    spec = await _open_prompt_history_spec(srv, sess, client)
    assert spec["rows"][0]["label"] == spec["rows"][2]["label"] == "same first line"
    # 판을 연 뒤 새 제출로 tail 의 자리가 바뀌어도 화면에 남은 두 블록을 각각 고른다.
    for n in range(server._TAIL):
        server.track_input(p, f"new {n}\r".encode())
    for index in (0, 2):
        await srv._cmd_plugin_action(client, sess, {"id": spec["id"], "do": "jump",
                                                   "row": index, "input": spec["rows"][index]["key"]})
        assert p._history_len() - p.scroll == blocks[index]["start"]
        assert srv.sent.pop() == (client, {"t": "plugin_screen_close", "id": spec["id"]})
    assert srv.broadcasts == [sess, sess]


async def test_plugin_screen_selects_the_block_for_the_chosen_history_id():
    p = _claude_pane()
    for prompt in ("same first line", "between", "same first line"):
        server.track_input(p, prompt.encode() + b"\r")
        p.feed(f"> {prompt}\r\nanswer\r\n".encode())
    srv, sess, client = _prompt_history_spec_context(p)
    spec = await _open_prompt_history_spec(srv, sess, client)
    first, _, last = spec["rows"]
    assert first["label"] == last["label"] == "same first line"
    blocks = featurecalls_io.pane_blocks(p)
    assert blocks[0]["start"] != blocks[2]["start"]
    await srv._cmd_plugin_action(client, sess, {"id": spec["id"], "do": spec["keys"]["b"],
                                               "row": 0, "input": first["key"]})
    assert srv.sent == [
        (client, {"t": "enter_block_mode", "pane": p.id,
                  "start": blocks[0]["start"], "history_id": 0}),
        (client, {"t": "plugin_screen_close", "id": spec["id"]}),
    ]
    assert p.scroll == 0 and srv.broadcasts == []


async def test_plugin_screen_falls_back_to_text_for_restored_legacy_history():
    plugin = importlib.import_module(_PKG).PLUGIN
    p = _claude_pane()
    plugin.pane_restore(p, {"_ph_history": ["old prompt"]})
    old_state = plugin.pane_serialize(p)
    plugin.pane_restore(p, old_state)     # 채운 번호를 저장했다 읽어도 옛 줄이다
    p.feed(b"old prompt in plain text\r\n" + b"after\r\n" * 12)
    srv, sess, client = _prompt_history_spec_context(p)
    assert featurecalls_io.pane_blocks(p) is None
    spec = await _open_prompt_history_spec(srv, sess, client)
    row = spec["rows"][0]
    assert row["label"] == "old prompt" and row["key"] == f"{p.id}:0"
    await srv._cmd_plugin_action(client, sess, {"id": spec["id"], "do": "select_block",
                                               "row": 0, "input": row["key"]})
    (recipient, notice), = srv.sent
    assert recipient is client and notice["t"] == "notice"
    assert notice["key"] == "ph.block_missing" and notice["sev"] == "warn"
    srv.sent.clear()
    await srv._cmd_plugin_action(client, sess, {"id": spec["id"], "do": "jump",
                                               "row": 0, "input": row["key"]})
    assert p.scroll == p._history_len() > 0
    assert srv.broadcasts == [sess]


async def test_plugin_screen_marks_missing_block_and_warns_instead_of_jumping():
    from pytmuxlib import i18n

    p = _claude_pane()
    server.track_input(p, b"old prompt\r")
    p.feed(b"> old prompt\r\n" + b"after\r\n" * 12)
    srv, sess, client = _prompt_history_spec_context(p)
    spec = await _open_prompt_history_spec(srv, sess, client)
    assert spec["rows"][0]["label"] == "old prompt"
    # 판이 열린 뒤 블록이 사라지고 같은 글자만 보인다. 옛 판에서 골라도 점프하면 안 된다.
    p.feed(b"\x1b[2J\x1b[3J\x1b[H" + b"output: old prompt\r\n" + b"after\r\n" * 12)
    assert featurecalls_io.pane_blocks(p) is None
    locale = i18n.get_locale()
    try:
        for loc, suffix in (("ko", "(화면에 없음)"), ("en", "(not on screen)")):
            i18n.set_locale(loc)
            refreshed = await _open_prompt_history_spec(srv, sess, client)
            assert refreshed["rows"][0]["label"].endswith(suffix)
            assert refreshed["rows"][0]["i18n"]["label"]["args"] == {"prompt": "old prompt"}
    finally:
        i18n.set_locale(locale)

    for action in ("jump", "copy", "select_block"):
        await srv._cmd_plugin_action(client, sess, {"id": spec["id"], "do": action,
                                                   "row": 0, "input": spec["rows"][0]["key"]})
        expected = ["plugin_screen_close", "notice"] if action == "jump" else ["notice"]
        assert [msg["t"] for _, msg in srv.sent] == expected
        assert srv.sent[-1][1]["key"] == "ph.block_missing"
        srv.sent.clear()
    assert p.scroll == 0 and srv.broadcasts == []


async def test_plugin_screen_copy_replies_with_entire_block_row_range():
    import base64

    p = _claude_pane()
    server.track_input(p, b"copy me\r")
    server.track_input(p, b"next prompt\r")
    p.feed("> copy me\r\n한글 응답\r\nlast row\r\n> next prompt\r\n".encode())
    srv, sess, client = _prompt_history_spec_context(p)
    spec = await _open_prompt_history_spec(srv, sess, client)
    await srv._cmd_plugin_action(client, sess, {"id": spec["id"], "do": spec["keys"]["c"],
                                               "row": 0, "input": spec["rows"][0]["key"]})
    (recipient, reply), = srv.sent
    assert recipient is client
    assert (reply["t"], reply["src"], reply["pane"]) == ("clipboard", "user", p.id)
    assert base64.b64decode(reply["data"]).decode() == "> copy me\n한글 응답\nlast row"
    assert p.scroll == 0 and srv.broadcasts == []


async def test_remote_view_switch_drops_the_local_history_table():
    """pytmux-587 ②: 로컬 ↔ 원격 보기 전이에서 표를 버린다 — 두 서버는 패널 id 가 겹쳐,
    안 버리면 원격 패널 위에 로컬 프롬프트가 고정 바로 선다."""
    plugin = importlib.import_module(_PKG).PLUGIN

    class App:
        ph_panes = {}
        ph_max_lines = 3

    app = App()
    local = [{"index": 0, "name": "a", "active": True}]
    remote = [{"index": 0, "name": "a"}, {"index": 1, "name": "⇄box:b", "active": True,
                                         "remote": True}]
    plugin.client_status(app, {"windows": local, "ph_panes": [{"id": 1, "h": ["local secret"]}]})
    assert app.ph_panes[1]["h"] == ["local secret"]
    # ⓐ 상류에 플러그인이 없어 `ph_panes` 가 안 와도 로컬 표가 남으면 안 된다.
    plugin.client_status(app, {"windows": remote})
    assert app.ph_panes == {}, app.ph_panes
    # ⓑ 상류 델타의 `h` 없는 같은 id 가 로컬 `h` 를 물려받으면 안 된다.
    plugin.client_status(app, {"windows": local, "ph_panes": [{"id": 1, "h": ["local secret"]}]})
    plugin.client_status(app, {"windows": remote, "ph_panes": [{"id": 1}]})
    assert "h" not in app.ph_panes[1], app.ph_panes
    # 같은 보기 안의 델타는 종전대로 직전 `h` 를 지킨다(대조군).
    plugin.client_status(app, {"windows": remote, "ph_panes": [{"id": 1, "h": ["remote"]}]})
    plugin.client_status(app, {"windows": remote, "ph_panes": [{"id": 1}]})
    assert app.ph_panes[1]["h"] == ["remote"]


# --------------------------------------------------------------------------- #
# render.py — 미리보기 패널(셀 그리드 직접 검증)
# --------------------------------------------------------------------------- #
class _FakeApp:
    def __init__(self, pid, hist, max_lines, target):
        self.layout = {"panes": [{"id": pid, "x": 0, "y": 0, "w": 30, "h": 6}],
                       "active": pid}
        self.ph_panes = {pid: {"id": pid, "h": hist}}
        self.ph_max_lines = max_lines
        self._cmd_target_pane = target
        self._theme = None


def _grid(w, h):
    base = Style()
    return [[(" ", base) for _ in range(w)] for _ in range(h)]


def _text(cells):
    return "".join("".join(c[0] for c in row) for row in cells)


async def test_preview_draws_only_when_target_set():
    cells = _grid(30, 6)
    # 대상 없음(_cmd_target_pane=None) → no-op.
    render.draw_preview(_FakeApp(1, ["hi there"], 3, None), cells, 30, 6)
    assert all(c[0] == " " for row in cells for c in row)
    # 대상 설정 → 직전 프롬프트가 1행에 그려진다.
    render.draw_preview(_FakeApp(1, ["hi there"], 3, 1), cells, 30, 6)
    assert "hi there" in _text(cells)
    assert "▷" in _text(cells)


async def test_preview_multiline_expands_capped():
    cells = _grid(30, 6)
    prompt = "L1\nL2\nL3\nL4\nL5"
    render.draw_preview(_FakeApp(1, [prompt], 3, 1), cells, 30, 6)
    t = _text(cells)
    assert "L1" in t and "L2" in t and "L3" in t      # 최대 3행
    assert "L4" not in t and "L5" not in t            # 3행 초과는 안 보임
    assert "▾" in t                                   # 더 있음 표시


async def test_preview_single_line_one_row():
    cells = _grid(30, 6)
    render.draw_preview(_FakeApp(1, ["just one"], 3, 1), cells, 30, 6)
    # 1행만 칠해지고(바 스타일) 2행은 비어 있음.
    row1_painted = any(c[0] != " " for c in cells[1])
    assert not row1_painted, "단일행 프롬프트가 2행을 침범"


async def test_preview_undims_rows_and_bright_text():
    """미리보기 바는 명령 프롬프트(ModalScreen) backdrop-dim 에 흰 글자가 회색으로
    뭉개져 배경과 대비가 무너지던 것(제보: 텍스트가 배경색과 비슷해 안 읽힘)을
    막기 위해, 그린 행을 app._undim_rows 에 실어 딤에서 제외하고 순백(#FFFFFF) 볼드로
    그린다. 대상 해제 시엔 등록분을 회수해 stale 유령 밝은 줄을 남기지 않는다."""
    cells = _grid(30, 6)
    app = _FakeApp(1, ["a\nb"], 3, 1)      # 2행 미리보기(행 0·1)
    render.draw_preview(app, cells, 30, 6)
    # ① 그린 두 행이 딤 제외 집합에 실린다.
    assert app._undim_rows == {0, 1}, app._undim_rows
    # ② 글자 스타일이 순백 볼드(옅은 회색 ANSI "white" 아님).
    st = next(c[1] for c in cells[0] if c[0] not in (" ", ""))
    assert st.bold and tuple(st.color.get_truecolor()) == (255, 255, 255), st
    # ③ 대상 해제 후 재합성 → 우리 undim 행 회수(다른 팝업 딤에 유령 밝은 줄 방지).
    app._cmd_target_pane = None
    render.draw_preview(app, cells, 30, 6)
    assert not app._undim_rows, app._undim_rows


async def test_preview_undim_preserves_other_owners_rows():
    """딤 제외 회수는 **내 기여분(_ph_undim_rows)** 만 뺀다 — perm-mode 등 다른 소유자가
    실어둔 행은 그대로 둔다(공유 집합 오염 방지)."""
    cells = _grid(30, 6)
    app = _FakeApp(1, ["x"], 3, 1)
    app._undim_rows = {5}                  # 다른 소유자(예: perm-mode footer)
    render.draw_preview(app, cells, 30, 6)
    assert 5 in app._undim_rows and 0 in app._undim_rows
    app._cmd_target_pane = None
    render.draw_preview(app, cells, 30, 6)
    assert app._undim_rows == {5}, app._undim_rows   # 남의 행은 보존


# --------------------------------------------------------------------------- #
# render.py — 고정 프롬프트 바(pytmux-560)
# --------------------------------------------------------------------------- #
def _put(cells, y, text):
    for x, ch in enumerate(text):
        cells[y][x] = (ch, cells[y][x][1])


def _row(cells, y):
    return "".join(c[0] for c in cells[y])


def _pinned_app(hist, target=None, scroll=0):
    app = _FakeApp(1, hist, 3, target)
    app.pane_scroll = {1: scroll}
    return app


async def test_pinned_bar_shows_latest_prompt_on_first_row():
    cells = _grid(30, 6)
    _put(cells, 0, "older transcript text")
    app = _pinned_app(["old one", "latest ask"])
    render.draw_pinned(app, cells, 30, 6)
    assert _row(cells, 0).startswith(" ❯ latest ask"), _row(cells, 0)
    assert "old one" not in _text(cells)
    # 한 줄 프롬프트는 한 행만 덮는다 — 둘째 행은 앱 글 그대로.
    assert not _row(cells, 1).strip(), _row(cells, 1)
    st = cells[0][3][1]
    assert st.bold and tuple(st.color.get_truecolor()) == (255, 255, 255), st


async def test_pinned_bar_respects_server_option_off():
    """호출부 단언(pytmux-801): 서버가 `prompt_history_bar=False` 를 실으면 바를 안 그린다.
    키가 없으면(구버전 서버) 종전대로 선다."""
    cells = _grid(30, 6)
    app = _pinned_app(["latest ask"])
    app.server_opts = {"prompt_history_bar": False}
    render.draw_pinned(app, cells, 30, 6)
    assert not _row(cells, 0).strip(), _row(cells, 0)
    assert render.pinned_at(app, 3, 0) is None
    app.server_opts = {}
    render.draw_pinned(app, cells, 30, 6)
    assert _row(cells, 0).startswith(" ❯ latest ask"), _row(cells, 0)


async def test_pinned_bar_caps_at_two_rows_with_ellipsis():
    # 여러 줄: 처음 두 줄만, 끝에 …
    cells = _grid(30, 6)
    render.draw_pinned(_pinned_app(["L1\nL2\nL3\nL4"]), cells, 30, 6)
    assert "L1" in _row(cells, 0) and "L2" in _row(cells, 1)
    assert "L3" not in _text(cells) and "…" in _row(cells, 1), _text(cells)
    assert not _row(cells, 2).strip()
    # 긴 한 줄: 폭에 맞춰 두 행으로 접히고 넘치면 …
    cells = _grid(30, 6)
    long = "".join(chr(ord("a") + i % 26) for i in range(100))
    render.draw_pinned(_pinned_app([long]), cells, 30, 6)
    assert _row(cells, 0).startswith(" ❯ abc"), _row(cells, 0)
    assert _row(cells, 1).rstrip().endswith("…"), _row(cells, 1)
    assert not _row(cells, 2).strip()
    # 두 줄짜리는 잘린 게 아니다 — … 가 없다.
    cells = _grid(30, 6)
    render.draw_pinned(_pinned_app(["one\ntwo"]), cells, 30, 6)
    assert "…" not in _text(cells) and "two" in _row(cells, 1)


async def test_pinned_rows_wide_chars_fit_budget():
    from pytmuxlib.clientutil import _char_cells
    rows = render.pinned_rows("가나다라마바사아자차카타파하" * 3, 20)
    assert len(rows) == 2 and rows[-1].endswith("…"), rows
    for r in rows:
        assert sum(_char_cells(c) for c in r) <= 20, r


async def test_pinned_bar_yields():
    # ① `:` 미리보기 대상 패널 — 미리보기가 그 자리를 쓴다.
    cells = _grid(30, 6)
    render.draw_pinned(_pinned_app(["ask"], target=1), cells, 30, 6)
    assert not _text(cells).strip()
    # ② pytmux 스크롤 중 — 블록 스티키 바의 몫.
    cells = _grid(30, 6)
    render.draw_pinned(_pinned_app(["ask"], scroll=3), cells, 30, 6)
    assert not _text(cells).strip()
    # ③ 첫 줄이 이미 claude 자신의 스티키 바(표식으로 시작).
    cells = _grid(30, 6)
    _put(cells, 0, "❯ some earlier prompt…")
    render.draw_pinned(_pinned_app(["ask"]), cells, 30, 6)
    assert _row(cells, 0).startswith("❯ some earlier"), _row(cells, 0)
    # ④ 그 프롬프트가 패널 안에 표식 줄로 보인다.
    cells = _grid(30, 6)
    _put(cells, 0, "header")
    _put(cells, 3, "> latest ask")
    render.draw_pinned(_pinned_app(["latest ask"]), cells, 30, 6)
    assert _row(cells, 0).startswith("header"), _row(cells, 0)
    # 대조군: 다른 프롬프트의 표식 줄만 보이면 바가 선다.
    cells = _grid(30, 6)
    _put(cells, 0, "header")
    _put(cells, 3, "> something else")
    render.draw_pinned(_pinned_app(["latest ask"]), cells, 30, 6)
    assert "latest ask" in _row(cells, 0), _row(cells, 0)
    # 이력 없음 → 없음.
    cells = _grid(30, 6)
    render.draw_pinned(_pinned_app([]), cells, 30, 6)
    assert not _text(cells).strip()


async def test_pinned_bar_hidden_after_clear():
    """`/clear`(별칭 `/reset`·`/new`)가 가장 최근 제출이면 바가 서지 않는다 — 지운 대화의
    프롬프트를 새 대화 위에 띄우지 않는다(pytmux-561)."""
    for cmd in ("/clear", "/reset", "/new", " /CLEAR "):
        cells = _grid(30, 6)
        _put(cells, 0, "new conversation")
        render.draw_pinned(_pinned_app(["old ask", cmd]), cells, 30, 6)
        assert _row(cells, 0).startswith("new conversation"), (cmd, _row(cells, 0))
        assert "old ask" not in _text(cells), cmd
    # 대조군: 지운 뒤 새로 낸 프롬프트는 다시 선다.
    cells = _grid(30, 6)
    render.draw_pinned(_pinned_app(["old ask", "/clear", "fresh ask"]), cells, 30, 6)
    assert _row(cells, 0).startswith(" ❯ fresh ask"), _row(cells, 0)
    # `/clear` 로 시작하지 않는 글은 경계가 아니다.
    cells = _grid(30, 6)
    render.draw_pinned(_pinned_app(["explain /clear please"]), cells, 30, 6)
    assert "explain /clear" in _row(cells, 0), _row(cells, 0)


async def test_pinned_bar_click_and_hit_via_plugin_hooks():
    """누르면 그 패널의 **턴 목록 판**을 서버에 청하고(pytmux-705 · 결정 Q1), 바 밖은 받지
    않는다. **플러그인 훅 경로**로 재서 `client_render` 에서 `draw_pinned` 호출을 지우면 이
    시험이 문다."""
    plugin = importlib.import_module(_PKG).PLUGIN
    cells = _grid(30, 6)
    app = _pinned_app(["a\nb"])
    sent = []
    app.send_cmd = lambda action, **kw: sent.append((action, kw))
    plugin.client_render(app, cells, 30, 6)
    assert plugin.client_hit(app, 5, 0) and plugin.client_hit(app, 5, 1)
    assert not plugin.client_hit(app, 5, 2)
    assert plugin.client_click(app, 5, 2, 1) is False and not sent
    assert plugin.client_click(app, 5, 1, 3) is False      # 오른쪽 클릭은 안 받는다
    assert plugin.client_click(app, 5, 1, 1) is True
    assert sent == [("plugin_open", {"name": "claude-turns", "args": ["pane=1"]})], sent
    # 바가 비킨 프레임에서는 받지 않는다(표가 프레임마다 다시 선다).
    app.pane_scroll = {1: 2}
    plugin.client_render(app, _grid(30, 6), 30, 6)
    assert not plugin.client_hit(app, 5, 0)


async def test_popup_multiline_expands_into_rows_capped():
    """항목3(2026-06-22): 팝업 _HistView 가 멀티라인 프롬프트를 **여러 표시 행**으로
    펼친다(프롬프트당 최대 max_lines 줄, 초과 시 마지막 줄 ellipsis). 선택 단위는
    프롬프트라 _sel 은 프롬프트 idx 이고 _sel_rows 가 그 블록의 표시 행 범위를 준다.
    (size 를 만지는 _clamp_view 는 호출하지 않고 행 모델만 검증.)"""
    screen = importlib.import_module(_PKG + ".screen")
    hist = ["one", "two\nliner\nthree", "tail"]
    v = screen._HistView(hist, max_lines=2)
    # 프롬프트0=1행, 프롬프트1=2행(3줄→capped), 프롬프트2=1행 → 총 4 표시행.
    assert v._prow == {0: 0, 1: 1, 2: 3}, v._prow
    assert len(v._rows) == 4, v._rows
    assert v._rows[1] == (1, 0, False), v._rows
    assert v._rows[2] == (1, 1, True), v._rows        # 둘째 표시행에 ellipsis 표식
    # 선택은 최신 프롬프트(idx 2), 그 블록은 표시행 3 하나.
    assert v._sel == 2 and v._sel_rows() == (3, 3)
    # 상한을 늘린 새 뷰: 3줄 다 펼쳐지고 ellipsis 없음.
    v3 = screen._HistView(hist, max_lines=3)
    assert v3._prow == {0: 0, 1: 1, 2: 4}, v3._prow
    assert v3._rows[3] == (1, 2, False), v3._rows
    assert v3._sel_rows() == (4, 4)


# --------------------------------------------------------------------------- #
# delete-to-disable 계약
# --------------------------------------------------------------------------- #
def _registry_without():
    found = plugins._discover()
    return plugins.Registry([p for p in found
                             if getattr(p, "name", "") != "claude-prompt-history"])


async def test_contract_present_when_loaded():
    from pytmuxlib import clientutil as cu       # 명령 줄은 도구 표다(pytmux-807 S08)
    names = {n for (n, *_rest) in cu.TOOL_COMMANDS}
    assert "prompt-history" in names
    assert "prompt-history" in cu.TOOL_PANE_SCOPED


async def test_contract_gone_without_plugin():
    reg = _registry_without()
    # (명령·패널 대상 줄의 «부재 시 사라짐»은 pytmux-807 S08 에서 끝났다 — 정적 표다.)
    assert reg.handle_command(None, "prompt-history", []) is False
    assert reg.server_command(None, None, None, "ph_scroll_to", {}) is None
    # 이 플러그인의 client_status 흡수가 사라져도 코어 무에러(ph 키는 무시).
    assert reg.handle_message(None, {"t": "ph_scroll_to"}) is False


# --------------------------------------------------------------------------- #
# 라이브 통합 — 실제 Textual 클라이언트
# --------------------------------------------------------------------------- #
async def test_live_popup_and_preview():
    from harness import make_app, server_only, teardown

    # (종전의 `_PLUGIN_SERVER_MIXINS` poison 가드는 pytmux-803 S04 에서 걷었다 — Server 의
    #  베이스가 정적이라 앞 모듈이 `plugins.load` 를 갈아끼워도 Claude 믹스인이 안 빠진다.)
    srv, task, sock = await server_only()
    try:
        app = make_app(sock, None, None)
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause(0.4)
            pid = app.layout.get("active")
            # ① status 흡수 — ph_panes/ph_max_lines.
            app._dispatch({"t": "status", "windows": [],
                           "ph_max_lines": 2,
                           "ph_panes": [{"id": pid,
                                         "h": ["첫 프롬프트", "둘째\n둘째줄2", "셋째"]}]})
            await wait_until(pilot, lambda: app.ph_panes.get(pid, {}).get("h"))
            assert app.ph_panes.get(pid, {}).get("h"), "ph_panes 흡수 실패"
            assert app.ph_max_lines == 2

            # ② 미리보기 — _cmd_target_pane 설정 후 합성하면 직전 프롬프트가 그려진다.
            app._cmd_target_pane = pid
            app._composite()
            await pilot.pause(0.05)
            txt = "".join("".join(c[0] for c in row) for row in app.view._cells)
            assert "셋째" in txt, "미리보기 패널에 직전 프롬프트 없음"
            app._cmd_target_pane = None
            app._composite()

            # ③ 팝업 — prompt-history 명령 → PromptHistoryScreen.
            sent = []
            app.send_cmd = lambda action, **kw: sent.append((action, kw))
            app._run_command("prompt-history")
            await pilot.pause(0.15)
            top = app.screen_stack[-1]
            assert top.__class__.__name__ == "PromptHistoryScreen", top.__class__.__name__
            view = top._view
            assert view._sel == 2, view._sel               # 최신 선택
            # ④ ↑ 로 이전 프롬프트.
            await pilot.press("up")
            await wait_until(pilot, lambda: view._sel == 1)
            assert view._sel == 1
            # ⑤ +/− 로 미리보기 행수 → set_ph_max_lines 전송.
            await pilot.press("plus")
            await wait_until(pilot, lambda: ("set_ph_max_lines", {"n": 3}) in sent)
            assert ("set_ph_max_lines", {"n": 3}) in sent, sent
            # ⑥ Enter → ph_scroll_to(현재 인덱스 · **이 판의 패널** — pytmux-587) 전송 + 팝업 닫힘.
            await pilot.press("enter")
            want = ("ph_scroll_to", {"index": 1, "pane": pid})
            await wait_until(pilot, lambda: want in sent)
            assert want in sent, sent
            assert app.screen_stack[-1].__class__.__name__ != "PromptHistoryScreen"

            # ⑦ 다시 열어 Esc 로 닫기.
            app._run_command("prompt-history")
            await wait_until(
                pilot, lambda: app.screen_stack[-1].__class__.__name__ == "PromptHistoryScreen")
            assert app.screen_stack[-1].__class__.__name__ == "PromptHistoryScreen"
            await pilot.press("escape")
            await pilot.pause(0.1)
            assert app.screen_stack[-1].__class__.__name__ != "PromptHistoryScreen"
    finally:
        await teardown(srv, task, sock)


async def test_textual_prompt_history_block_reply_selects_and_reveals_the_exact_block():
    from harness import make_app, server_only, teardown, wait_mounted
    from pytmuxlib import i18n

    srv, task, sock = await server_only()
    try:
        app = make_app(sock)
        async with app.run_test(size=(100, 30)) as pilot:
            assert await wait_until(pilot, lambda: app.layout.get("active") is not None)
            pid = app.layout["active"]
            previous = pid + 1
            # After attach, use only the synthetic frames below. A live layout
            # could change the active pane before the simulated focus reply.
            app._dispatch_guarded = lambda _msg: None

            def focus(pane):
                app._dispatch({"t": "layout", "active": pane, "cols": 100, "rows": 29,
                               "dividers": [], "panes": [
                                   {"id": p, "x": x, "y": 0, "w": 49, "h": 29,
                                    "title": "sh", "active": p == pane}
                                   for p, x in ((pid, 0), (previous, 50))]})

            focus(previous)
            sent, scrolled, notices = [], [], []
            app.send_cmd = lambda action, **kw: sent.append((action, kw))
            app.send_scroll = lambda pane, **kw: scrolled.append((pane, kw))
            app.display_message = lambda message, **kw: notices.append((message, kw))
            app._dispatch({"t": "blocks", "pane": pid, "blocks": [
                {"start": 3, "end": 8, "state": "turn", "history_id": 7},
                {"start": 20, "state": "turn", "history_id": 8},
            ]})
            reply = {"t": "enter_block_mode", "pane": pid, "start": 3, "history_id": 7}
            close = {"t": "plugin_screen_close", "id": "prompt-history"}
            spec = {"t": "plugin_screen", "id": "prompt-history", "kind": "list",
                    "keys": {"b": "select_block"}, "rows": [
                        {"key": f"{pid}:h7", "label": "same"},
                        {"key": f"{pid}:h8", "label": "same"},
                    ]}
            app._dispatch(spec)
            popup = await wait_mounted(pilot, "PluginListScreen", "#pllist")
            assert popup.query("#pllist")
            await pilot.press("b")
            app._dispatch(dict(spec, selected=1))
            app._dispatch(reply)
            assert len(app.screen_stack) == 2
            assert app.mode == "normal" and app._block_pick is None

            await pilot.pause()
            await pilot.press("b")
            assert sent[-1][1]["input"] == f"{pid}:h8"
            await pilot.press("escape")
            app._dispatch(dict(reply, start=20, history_id=8))
            app._dispatch(close)
            assert app.mode == "normal" and app._block_pick is None

            app._dispatch(spec)
            popup = await wait_mounted(pilot, "PluginListScreen", "#pllist")
            assert popup.query("#pllist")
            await pilot.press("b")
            assert sent[-1] == ("plugin_action", {"id": "prompt-history", "do": "select_block",
                                                   "row": 0, "input": f"{pid}:h7"})
            app.pane_top[pid] = 20
            app._dispatch(reply)
            app._dispatch(close)
            await pilot.pause()
            assert len(app.screen_stack) == 1
            assert app.mode == "normal" and app._block_pick is None, (
                app.mode, app._block_pick, app.layout["active"])
            assert sent[-1] == ("select_pane_id", {"id": pid}), sent
            assert scrolled == []
            focus(pid)
            assert app.mode == "block" and app._block_pick == (pid, 0)
            assert scrolled == [(pid, {"delta": 17})], scrolled
            await pilot.press("escape")

            app._dispatch({"t": "status", "ph_panes": [{"id": pid, "h": ["same"], "ids": [7]}]})
            app._dispatch({"t": "status", "ph_panes": [{"id": pid}]})
            app.open_prompt_history(pid)
            popup = await wait_mounted(pilot, "PromptHistoryScreen", "#phview")
            assert popup.query("#phview")
            await pilot.press("c")
            assert sent[-1] == ("plugin_action", {"id": "prompt-history", "do": "copy",
                                                   "row": 0, "input": f"{pid}:h7"}), sent
            assert app.screen is popup and popup.pending_block_key is None
            await pilot.press("b")
            assert sent[-1][1]["input"] == f"{pid}:h7"
            app._dispatch(dict(reply, start=4))
            await pilot.pause()
            assert notices[-1] == (i18n.t("ph.block_missing"), {"severity": "warn"})
            assert len(app.screen_stack) == 1
            assert app.mode == "normal" and app._block_pick is None
    finally:
        await teardown(srv, task, sock)


async def test_prompt_history_ids_stay_parallel_and_survive_restore():
    from types import SimpleNamespace

    p = _claude_pane()
    win = SimpleNamespace(panes=lambda: [p])
    srv = SimpleNamespace()
    server.track_input(p, b"one\r")
    msg = {}
    server.status_fields(srv, win, msg, False)
    assert msg["ph_panes"] == [{"id": p.id, "h": ["one"], "ids": [0]}]
    server.track_input(p, b"one\r")
    msg = {}
    server.status_fields(srv, win, msg, False)
    assert msg["ph_panes"] == [{"id": p.id, "h": ["one"], "ids": [1]}]
    for i in range(server._HIST_CAP + 3):
        server.track_input(p, f"prompt {i}\r".encode())
    server.status_fields(srv, win, msg, True)
    entry = msg["ph_panes"][0]
    assert len(entry["h"]) == len(entry["ids"]) == server._TAIL
    assert entry["ids"] == sorted(set(entry["ids"]))
    ph = next(plugin for plugin in plugins.load().plugins
              if plugin.name == "claude-prompt-history")
    data = ph.pane_serialize(p)
    q = _claude_pane()
    ph.pane_restore(q, data)
    assert q._ph_ids == data["_ph_ids"]
    server.track_input(q, b"next\r")
    assert q._ph_ids[-1] == data["_ph_next_id"]
    ph.pane_restore(q, {"_ph_history": ["legacy"]})
    assert q._ph_ids == [0]

async def test_preview_line_count_survives_a_server_restart():
    """pytmux-820: 줄 수는 opts.json 의 `plugin_opts` 밑에 저장되는데 기동 때 최상위 키만
    읽어 재시작마다 기본값 3 으로 돌아갔다. 실 서버로 저장 → 재기동 왕복을 잰다."""
    import json, os
    import pytmux
    from harness import server_only, teardown
    srv, task, sock = await server_only()
    try:
        srv._ph_max_lines = 1                                   # 기본(3)과 다른 값
        srv._save_opts()
        saved = json.load(open(srv.opts_path, encoding="utf-8"))
        assert saved["plugin_opts"]["ph_max_lines"] == 1, saved   # 저장 자리 전제
        assert "ph_max_lines" not in saved
        s2 = pytmux.Server(sock)                                   # 재기동 흉내
        assert s2._ph_max_lines == 1, "재시작 뒤 기본값으로 돌아갔다"
        # 옛 판(최상위 키만 있던 파일)도 그대로 읽힌다.
        with open(srv.opts_path, "w", encoding="utf-8") as f:
            json.dump({"ph_max_lines": 2}, f)
        assert pytmux.Server(sock)._ph_max_lines == 2
    finally:
        try:
            os.unlink(srv.opts_path)
        except OSError:
            pass
        await teardown(srv, task, sock)
