"""Claude 프롬프트 편집 키 번역 — M0-번역(pytmux-851).

Claude 패널이 프롬프트 입력 상태일 때만 Ctrl+←/→ · Home/End · Ctrl+Backspace/Delete(옵트인 Ctrl+Z)를
Claude Code 가 문서로 약속한 키로 **이름을 바꿔** 같은 인코더에 태운다(`pytmuxlib/claude/editkeys.py` ·
표 `pytmuxlib/spec/claude_edit_keys.json`).

  ① 골든 표 — (패널 종류 × 프롬프트 상태 × kitty 플래그 × 키) → 바이트. 양성 칸은 **리터럴 바이트**로 적고,
     대조군(비-Claude · Claude 가 끝났는데 박스가 남은 화면 · 권한 확인 상자 · 메뉴 · 박스 없음 · 설정 꺼짐)은
     «종전 `key_to_bytes` 와 같다» 로 잰다.
  ② 호출부 — 실제 앱의 `on_key` 가 패널로 싣는 바이트(헬퍼만 재면 호출을 지워도 통과한다).
  ③ 설정 — `claude-edit-keys`·`claude-edit-undo-key` 가 설정 파일·`set`·설정 판 값에 닿는다.
GUI 와의 칸별 대조는 Rust `key_bytes_conformance.rs`(격자 `key_grid.json` 의 `claude_edit` 칸).
"""
import harness  # noqa: F401 (경로 설정)
from textual import events

from pytmuxlib import clientfeatures
from pytmuxlib.claude import editkeys
from pytmuxlib.clientutil import key_to_bytes

_RULE = "─" * 40
PROMPT = ["● 이전 대답", "", _RULE, "❯ fix teh bug in parser", _RULE,
          "  ⏵⏵ auto mode on (shift+tab to cycle)"]
DIALOG = [" Bash command", " rm -rf build", " Do you want to proceed?", " ❯ 1. Yes", "   2. No",
          " Esc to cancel"]
MENU = [_RULE, " Select model", " ❯ 1. Default (recommended)", "   2. Opus", _RULE,
        "  ⏵⏵ auto mode on (shift+tab to cycle)"]
SHELL = ["user@host:~/src$ ls", "a b c", "user@host:~/src$ "]

# 이름 → (정본 이벤트 key, character)
EVENTS = {
    "ctrl+left": ("ctrl+left", None), "ctrl+right": ("ctrl+right", None),
    "home": ("home", None), "end": ("end", None),
    "ctrl+backspace": ("ctrl+backspace", None), "ctrl+h": ("backspace", "\x08"),
    "ctrl+delete": ("ctrl+delete", None), "ctrl+z": ("ctrl+z", "\x1a"),
    "left": ("left", None), "ctrl+a": ("ctrl+a", "\x01"), "a": ("a", "a"),
    "shift+home": ("shift+home", None), "backspace": ("backspace", "\x7f"),
}
# ① 양성 칸의 골든 바이트 — (레거시, kitty 구별 플래그 1)
GOLDEN = {
    "ctrl+left": (b"\x1bb", b"\x1b[98;3u"),
    "ctrl+right": (b"\x1bf", b"\x1b[102;3u"),
    "home": (b"\x01", b"\x1b[97;5u"),
    "end": (b"\x05", b"\x1b[101;5u"),
    "ctrl+backspace": (b"\x1b\x7f", b"\x1b[127;3u"),
    "ctrl+h": (b"\x1b\x7f", b"\x1b[127;3u"),
    "ctrl+delete": (b"\x1bd", b"\x1b[100;3u"),
}
UNDO_GOLDEN = (b"\x1f", b"\x1b[95;5u")


class _App:
    """판정이 읽는 칸만 가진 정본 앱 모양(`pane_claude`·`pane_content`·`pane_wrap`·`layout`·설정)."""

    def __init__(self, state, lines, cy, edit=True, undo="off", popup=None):
        self.layout = {"active": 1, "panes": [{"id": 1}]}
        if popup is not None:
            self.layout["popup"] = {"id": popup}
        self.pane_claude = {1: {"id": 1, "claude": state}}
        self.pane_content = {1: ([[(ln, {})] for ln in lines], None if cy is None else (0, cy))}
        self.pane_wrap = {1: ()}
        self.claude_edit_keys = edit
        self.claude_edit_undo_key = undo


def _sent(app, name, kbd):
    """정본 `on_key` 의 패스스루 두 줄과 같은 길."""
    ev = events.Key(*EVENTS[name])
    to = clientfeatures.claude_edit_key(app, ev)
    return key_to_bytes(events.Key(to, None) if to else ev, kbd)


def _before(name, kbd):
    return key_to_bytes(events.Key(*EVENTS[name]), kbd)


async def test_golden_table_claude_prompt_translates():
    for state in ("idle", "busy", "interrupted", "limit"):
        for cy in (3, None):
            app = _App(state, PROMPT, cy)
            for name, want in GOLDEN.items():
                for kbd in (0, 1):
                    assert _sent(app, name, kbd) == want[kbd], (state, cy, name, kbd)
            # Ctrl+Z 는 옵트인 — 기본(off)에서는 종전 바이트
            for kbd in (0, 1):
                assert _sent(app, "ctrl+z", kbd) == _before("ctrl+z", kbd)
    app = _App("idle", PROMPT, 3, undo="ctrl+z")
    for kbd in (0, 1):
        assert _sent(app, "ctrl+z", kbd) == UNDO_GOLDEN[kbd]


async def test_control_group_is_byte_identical_to_before():
    """대조군 — 번역이 켜지면 안 되는 자리는 **종전 바이트 그대로**다."""
    controls = [
        ("셸 패널", None, SHELL, 2, True, "ctrl+z"),
        ("Claude 가 아닌 패널(박스가 남은 화면)", None, PROMPT, 3, True, "ctrl+z"),
        ("권한 확인 상자", None, DIALOG, 3, True, "ctrl+z"),
        ("Claude 패널의 선택 메뉴(footer 있음)", "idle", MENU, 2, True, "ctrl+z"),
        ("입력박스를 못 찾는 Claude 화면", "idle", ["● 긴 대답의 가운데", "계속되는 본문"], None, True,
         "ctrl+z"),
        ("설정 끔", "idle", PROMPT, 3, False, "off"),
    ]
    for label, state, lines, cy, edit, undo in controls:
        app = _App(state, lines, cy, edit=edit, undo=undo)
        for name in EVENTS:
            for kbd in (0, 1):
                assert _sent(app, name, kbd) == _before(name, kbd), (label, name, kbd)
    # 표 밖 키는 프롬프트 상태에서도 종전 그대로
    app = _App("idle", PROMPT, 3, undo="ctrl+z")
    for name in ("left", "ctrl+a", "a", "shift+home", "backspace"):
        for kbd in (0, 1):
            assert _sent(app, name, kbd) == _before(name, kbd), name
    # 팝업이 입력을 가져가면 그 패널(Claude 아님)로 판정한다
    app = _App("idle", PROMPT, 3, popup=9)
    assert _sent(app, "home", 0) == _before("home", 0)


async def test_the_permission_dialog_parses_as_a_box_so_the_menu_check_is_load_bearing():
    """공허 방지 — 권한 상자·메뉴는 입력박스 파서에는 **글이 있는 박스**로 읽힌다. 메뉴 판정이 없으면
    footer 가 남는 메뉴에서 Home 이 Ctrl+A 로 바뀐다."""
    from pytmuxlib.claude.claude import claude_input_box
    assert claude_input_box(DIALOG, (), 3) is not None
    assert claude_input_box(MENU, (), 2) is not None
    assert editkeys.menu_on_screen(MENU) and editkeys.menu_on_screen(DIALOG)
    assert not editkeys.menu_on_screen(PROMPT)
    assert editkeys.prompt_ready("idle", PROMPT, (), 3)
    assert not editkeys.prompt_ready("idle", MENU, (), 2)


async def test_the_table_is_the_spec_and_names_reach_the_encoder():
    rows = editkeys.SPEC["rows"]
    froms = [r["from"] for r in rows]
    assert len(froms) == len(set(froms)), "같은 키가 두 줄"
    assert {"ctrl+left", "ctrl+right", "home", "end", "ctrl+backspace", "ctrl+h",
            "ctrl+delete", "ctrl+z"} <= set(froms)
    for r in rows:
        assert r["group"] in editkeys.SPEC["groups"], r
        assert key_to_bytes(events.Key(r["to"], None)), f"{r['to']}: 인코더가 모르는 목적지"
        assert "measured" in r
    from pytmuxlib.keymap import CLAUDE_EDIT_UNDO_VALUES
    assert editkeys.UNDO_CHOICES == CLAUDE_EDIT_UNDO_VALUES
    from pytmuxlib.clientutil import SETTINGS
    keys = {s["key"] for s in SETTINGS}
    assert editkeys.EDIT_SETTING in keys and editkeys.UNDO_SETTING in keys


async def test_on_key_sends_the_translated_bytes_only_in_a_claude_prompt():
    """② **호출부**: 실제 앱의 `on_key` 가 패널로 싣는 바이트. 번역 호출을 지우면 양성 단언이,
    Claude 판정을 지우면 대조군 단언이 운다."""
    from test_client import _with_app
    from textual.events import Key

    async def body(app, pilot, srv):
        sent = []
        app.send_input = lambda data: sent.append(data)
        pid = app.layout["active"]

        def press(key, ch=None):
            sent.clear()
            app.on_key(Key(key=key, character=ch))
            return list(sent)

        def scene(state, lines, cy):
            # await 없이 바로 누른다 — 서버의 다음 프레임이 주입한 화면을 덮을 틈이 없다.
            app.pane_claude = {pid: {"id": pid, "claude": state}}
            app.pane_content[pid] = ([[(ln, {})] for ln in lines], (0, cy))
            app.pane_wrap[pid] = ()

        assert app.mode == "normal"
        assert app.claude_edit_keys is True and app.claude_edit_undo_key == "off", "기본값"
        scene("idle", PROMPT, 3)
        assert press("ctrl+left") == [b"\x1bb"]
        assert press("end") == [b"\x05"]
        assert press("backspace", "\x08") == [b"\x1b\x7f"]
        assert press("ctrl+z", "\x1a") == [b"\x1a"], "Ctrl+Z 는 옵트인"
        app.claude_edit_undo_key = "ctrl+z"
        assert press("ctrl+z", "\x1a") == [b"\x1f"]
        app.claude_edit_keys = False
        assert press("ctrl+left") == [b"\x1b[1;5D"], "설정 끔"
        app.claude_edit_keys = True
        scene(None, PROMPT, 3)                      # 대조군: Claude 가 아닌 패널
        assert press("ctrl+left") == [b"\x1b[1;5D"]
        assert press("home") == [b"\x1b[H"]
        scene(None, DIALOG, 3)                      # 대조군: 권한 확인 상자
        assert press("home") == [b"\x1b[H"]
        scene("idle", MENU, 2)                      # 대조군: 메뉴
        assert press("end") == [b"\x1b[F"]
    await _with_app(body)


async def test_settings_reach_the_client():
    """③ 설정 파일 · `set` · 설정 판 값."""
    import os
    import tempfile

    from pytmuxlib import keymap
    d = tempfile.mkdtemp()
    p = os.path.join(d, "config")
    with open(p, "w", encoding="utf-8") as f:
        f.write("set claude-edit-keys off\nset claude_edit_undo_key ctrl-z\n")
    cfg = keymap.load_config(p)
    assert cfg["claude_edit_keys"] is False and cfg["claude_edit_undo_key"] == "ctrl+z"
    keymap.set_config_option("claude-edit-undo-key", "off", p)
    assert keymap.load_config(p)["claude_edit_undo_key"] == "off"
    with open(p, encoding="utf-8") as f:
        assert "claude_edit_undo_key" not in f.read(), "별칭 줄을 치환하지 않고 덧붙였다"
    assert keymap.claude_edit_undo_value("bogus") == "off", "모르는 값은 off"
    from test_client import _with_app

    async def body(app, pilot, srv):
        app._run_command("set claude-edit-keys off")
        assert app.claude_edit_keys is False
        assert app.setting_current("claude-edit-keys") == "off"
        app._run_command("set claude-edit-undo-key ctrl+z")
        assert app.claude_edit_undo_key == "ctrl+z"
        assert app.setting_current("claude-edit-undo-key") == "ctrl+z"
        app._run_command("set claude-edit-keys on")
        assert app.claude_edit_keys is True
    await _with_app(body)
