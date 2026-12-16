#!/usr/bin/env python3
"""상호작용 계약 «패널 입력 상태» 축의 답지 — 정본이 **실제로** 무엇을 하나(pytmux-858).

# 무엇을 재나

화면(`Screen::all()`) 축은 «판이 떠 있을 때 제 것 아닌 키» 를 잰다. 이 축은 판이 아니라 **패널의
입력 상태**다 — Claude 프롬프트에 직접 선택(pytmux-853)이 서 있는 동안 선택 문법 밖의 키가
「선택 해제 + 평소 길」로 가는지, 선택 문법의 키가 「선택 연산」으로 가는지.

상태 다섯(행 = 상태 × 키):

| 상태 | 무엇 |
|---|---|
| `selecting` | `claude-prompt/선택 있음` — 서버가 layout `psel` 을 방송한 뒤 |
| `idle` | `claude-prompt/선택 없음` — 같은 화면, `psel` 없음 |
| `lossy` | `claude-prompt/선택 흉내 꺼짐(lossy)` — 붙여넣기 자리표시자가 박스에 있다 |
| `vim` | `claude-prompt/선택 흉내 꺼짐(vim)` — 화면 아래에 `-- INSERT --` |
| `edited` | `claude-prompt/되돌릴 수 있음` — 직접 편집(pytmux-855) 뒤 layout `pundo` 가 섰다 · `psel` 없음 |

# 어떻게 재나 (서버 없이 · 앱을 띄우지 않고)

정본 앱 **객체**(`client.build_client_app`)를 만들되 띄우지 않고(Textual 을 안 돌린다), 앱이 판정에
쓰는 상태(layout · pane_claude · pane_content · 서버 능력 · 탭)를 채운 뒤 정본 `on_key` 를 **그대로**
부른다. 밖으로 나가는 문(send_cmd · send_input)과 화면을 띄우는 문(open_menu · open_prompt ·
paste_os_clipboard · 탭 깜빡임)만 기록기로 갈아 끼운다 — 그 사이의 판정(모드 갈래 · 선택 해제 ·
편집 키 번역 · 선택 걸음)은 전부 정본 코드다.

관측값(`effects`)은 순서 있는 낱말 목록이다 — 두 클라가 같은 낱말로 적는다:

- `clear` — `prompt_sel {motion: clear}` (선택 해제)
- `sel:<걸음>` · `sel:<걸음>/<fallback 16진>` — 선택 걸음(거절되면 서버가 fallback 을 패널에 쓴다)
- `edit:<연산>` · `edit:<연산>/<fallback 16진>` — 직접 편집 연산(pytmux-855 · `prompt_edit_op` — delete ·
  cut · replace · undo). 대체의 글자는 fallback 과 같은 바이트라 따로 안 적는다
- `sel:<몸짓>@<행>,<열>` · `sel:drag@<행>,<열><<행>,<열>` — 입력박스 안 마우스 몸짓(pytmux-859 · 뒤엣것은
  누른 셀 = 앵커)
- `pane:<16진>` — 패널로 간 바이트
- `cmd:<action>` — 그 밖의 명령(탭 전환 `select_window` · 붙여넣기 `paste` …)
- 화면 쪽(와이어 뒤에 붙인다): `mode:esc` · `mode:prefix` · `screen:menu` · `screen:command` · `blink`

상태마다 **서버 엔진의 판정**(`engine`)도 함께 적는다 — 선택이 없는 상태에서 Shift+← 를 받은 서버
엔진(`promptsel.step`)이 받나(`select`) 거절하나(`refused:<사유>` → fallback 이 패널로)다. 엔진은 서버에
한 벌이라 두 클라가 맞출 것이 아니지만, 그 칸이 있어야 `lossy`·`vim` 이 정말 «흉내 꺼짐» 인지가 답지
안에서 보인다(아니면 그 상태는 `idle` 과 같은 줄의 사본일 뿐이다).

GUI 쪽 자 = `crates/gui/src/session_view_pane_input_state_tests.rs`(같은 화면을 먹이고 같은 키를 **창
이벤트로** 누른다) · 표와 완전성 = `crates/proto/tests/interaction.rs` §패널 입력 상태.

    python3 scripts/gen_pane_input_state.py [--pytmux ..] [--out …]
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import shutil
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
DEFAULT_PYTMUX = HERE.parent.parent
DEFAULT_OUT = HERE.parent / "crates" / "proto" / "tests" / "fixtures" / "pane_input_state.json"

RULE = "─" * 40
FOOTER = "  ⏵⏵ auto mode on (shift+tab to cycle)"
PANE = 1
W, H = 80, 8
PSEL = [[3, 2, 5]]                      # 서버가 방송한 하이라이트 한 구간(행 3 · 열 2..5)
#: 답지가 재는 설정 — `claude-edit-select` 는 **기본에 기대지 않고 `on`** 으로 박는다(pytmux-861): 기본이 다시 copy 로
#: 내려가도 편집 연산(855 · `edit:*`)의 키 표가 이 축에서 빠지지 않게 가장 넓은 값을 잰다. GUI 자는 같은 값을
#: 답지 `settings` 에서 읽어 세운다. Ctrl+A 는 기본 그대로.
SELECT = "on"

#: 화면 셋 — (줄들, 하드웨어 커서 (x, y)). 행 3 이 입력 줄이다(`❯` + NBSP).
SCREENS = {
    "plain": (["● 이전 대답", "", RULE, "❯\xa0fix teh bug", RULE, FOOTER], (13, 3)),
    "lossy": (["● 이전 대답", "", RULE, "❯\xa0[Pasted text #1 +20 lines]", RULE, FOOTER], (29, 3)),
    "vim": (["● 이전 대답", "", RULE, "❯\xa0fix teh bug", RULE, "  -- INSERT --"], (13, 3)),
}

#: 상태 → (이름표, 화면, psel, pundo).
STATES = {
    "selecting": ("claude-prompt/선택 있음", "plain", PSEL, False),
    "idle": ("claude-prompt/선택 없음", "plain", None, False),
    "lossy": ("claude-prompt/선택 흉내 꺼짐(lossy)", "lossy", None, False),
    "vim": ("claude-prompt/선택 흉내 꺼짐(vim)", "vim", None, False),
    "edited": ("claude-prompt/되돌릴 수 있음", "plain", None, True),
}

#: 누를 키 — (정본 키 이름, 정본 글자, GUI 창 키(상류 `Keystroke`), 그 키가 낸 글자, 왜 넣었나).
#: 창 키는 `{"key", "ctrl", "alt", "shift"}` — Shift 글자는 대문자로 온다(상류 규약).
def _ks(key, ctrl=False, alt=False, shift=False):
    return {"key": key, "ctrl": ctrl, "alt": alt, "shift": shift}


KEYS = [
    ("escape", "\x1b", _ks("escape"), "", "esc 모드 진입"),
    ("grave_accent", "`", _ks("`"), "`", "esc 모드의 다른 입구"),
    ("left", None, _ks("left"), "", "평범한 방향키"),
    ("right", None, _ks("right"), "", "평범한 방향키"),
    ("up", None, _ks("up"), "", "평범한 방향키"),
    ("down", None, _ks("down"), "", "평범한 방향키"),
    ("home", None, _ks("home"), "", "편집 키 번역(pytmux-851)을 지나는 키"),
    ("f10", None, _ks("f10"), "", "메뉴"),
    ("f12", None, _ks("f12"), "", "명령 프롬프트"),
    ("f5", None, _ks("f5"), "", "아무도 안 먹는 F 키"),
    ("ctrl+b", "\x02", _ks("b", ctrl=True), "", "프리픽스"),
    ("alt+1", None, _ks("1", alt=True), "", "있는 탭 번호"),
    ("alt+9", None, _ks("9", alt=True), "", "없는 탭 번호(깜빡임)"),
    ("x", "x", _ks("x"), "x", "글자"),
    ("한", "한", _ks("한"), "한", "한글 글자"),
    ("enter", "\r", _ks("enter"), "", "제출"),
    ("backspace", "\x7f", _ks("backspace"), "", "지우기(선택이 있으면 선택 삭제 · pytmux-855)"),
    ("delete", None, _ks("delete"), "", "앞 지우기(선택이 있으면 선택 삭제 · pytmux-855)"),
    ("tab", "\t", _ks("tab"), "", "탭 키"),
    ("ctrl+c", "\x03", _ks("c", ctrl=True), "", "선택이 있으면 복사 · 없으면 ^C"),
    ("ctrl+x", "\x18", _ks("x", ctrl=True), "", "선택이 있으면 잘라내기(pytmux-855) · 없으면 ^X"),
    ("ctrl+z", "\x1a", _ks("z", ctrl=True), "", "직접 편집 되돌리기(`pundo` 가 설 때만 · pytmux-855)"),
    ("ctrl+v", "\x16", _ks("v", ctrl=True), "", "붙여넣기(크롬 키)"),
    ("ctrl+a", "\x01", _ks("a", ctrl=True), "", "전체 선택(기본 select-all)"),
    ("shift+left", None, _ks("left", shift=True), "", "선택 걸음"),
    ("shift+up", None, _ks("up", shift=True), "", "선택 걸음(☠ 패널로 가면 effort 가 바뀐다)"),
    ("ctrl+shift+right", None, _ks("right", ctrl=True, shift=True), "", "단어 선택 걸음"),
    ("shift+end", None, _ks("end", shift=True), "", "줄 끝 선택 걸음"),
    ("ctrl+shift+home", None, _ks("home", ctrl=True, shift=True), "", "처음까지 선택 걸음"),
]


#: 입력박스 안 마우스(pytmux-859) — 몸짓 하나 = 캔버스 사건 차례. 패널은 (0,0) 에 있어 캔버스 = 패널 좌표다.
#: 행 3 이 입력 줄(행 2·4 는 박스 구획선 — 구획 안), 행 0 은 대화 줄(구획 밖). 사건 = `("down", x, y, 버튼,
#: 수식키)` · `("move", x, y)` · `("up", x, y, 시각)`. 관측은 **선택 엔진으로 간 것만**(`clear` · `sel:…`)이다 —
#: 박스 밖 누름의 평소 갈래(끌기 복사 · 앱 넘김 · 포커스)는 이 축이 아니라 마우스 자들이 잰다.
def _mods(shift=False, ctrl=False, alt=False):
    return {"shift": shift, "ctrl": ctrl, "alt": alt}


MOUSE = [
    ("click_in_box", [("down", 6, 3, 1, _mods()), ("up", 6, 3, 0.0)], "박스 안 클릭 = 커서 이동"),
    ("drag_in_box", [("down", 4, 3, 1, _mods()), ("move", 9, 3), ("up", 9, 3, 0.0)], "박스 안 끌기 = 선택"),
    ("drag_out_of_box", [("down", 4, 3, 1, _mods()), ("move", 30, 0), ("up", 30, 0, 0.0)],
     "박스 안에서 시작해 밖에서 뗌 — 여전히 엔진의 것"),
    ("small_move_is_a_click", [("down", 6, 3, 1, _mods()), ("move", 7, 3), ("up", 7, 3, 0.0)],
     "임계(mouse-drag-threshold) 미만은 클릭"),
    ("double_click_in_box", [("down", 6, 3, 1, _mods()), ("up", 6, 3, 0.0),
                             ("down", 6, 3, 1, _mods()), ("up", 6, 3, 0.2)], "더블클릭 = 낱말"),
    ("slow_second_click", [("down", 6, 3, 1, _mods()), ("up", 6, 3, 0.0),
                           ("down", 6, 3, 1, _mods()), ("up", 6, 3, 1.0)], "창 밖의 두 번째는 클릭"),
    ("click_on_box_rule", [("down", 6, 2, 1, _mods()), ("up", 6, 2, 0.0)], "구획선도 구획 안"),
    ("click_above_box", [("down", 6, 0, 1, _mods()), ("up", 6, 0, 0.0)], "박스 밖 클릭"),
    ("drag_above_box", [("down", 4, 0, 1, _mods()), ("move", 20, 1), ("up", 20, 1, 0.0)], "박스 밖 끌기"),
    ("right_click_in_box", [("down", 6, 3, 3, _mods()), ("up", 6, 3, 0.0)], "박스 안이라도 오른쪽은 아니다"),
    ("shift_click_in_box", [("down", 6, 3, 1, _mods(shift=True)), ("up", 6, 3, 0.0)], "Shift = 앱 넘김"),
    ("ctrl_click_in_box", [("down", 6, 3, 1, _mods(ctrl=True)), ("up", 6, 3, 0.0)], "Ctrl+클릭 = 무동작"),
]


#: 서버 능력 광고(`server_caps`) — 지금 서버가 내는 caps 전부 + 이 축이 쓰는 action. GUI 자가 같은 광고를 먹인다.
ADVERTISED = {"actions": ["prompt_sel", "prompt_edit_op"], "caps": []}


class _Recorder:
    def __init__(self):
        self.wire = []
        self.ui = []


def _isolate():
    """정본을 import 하기 **전에** 이 프로세스를 상자에서 떼어 낸다 — 앱 객체를 만들 때 상태 디렉터리·
    설정 파일을 읽으므로(쓰지는 않는다) 사용자의 것을 안 보게 한다. 서버는 띄우지 않는다."""
    tmp = tempfile.mkdtemp(prefix="pytmux-gen-pane-input-")
    os.environ["PYTMUX_HOME"] = tmp
    cfg = os.path.join(tmp, "config")
    open(cfg, "w").close()
    os.environ["PYTMUX_CONFIG"] = cfg
    os.environ.pop("NO_COLOR", None)
    return tmp


def _app(client, tmp, state):
    label, screen, psel, pundo = STATES[state]
    lines, cursor = SCREENS[screen]
    app = client.build_client_app(os.path.join(tmp, "gen.sock"), {"lang": "ko"})
    app.claude_edit_select = SELECT
    rec = _Recorder()
    pane = {"id": PANE, "x": 0, "y": 0, "w": W, "h": H, "title": "claude", "active": True}
    if psel:
        pane["psel"] = [list(r) for r in psel]
    if pundo:
        pane["pundo"] = True
    app.layout = {"panes": [pane], "dividers": [], "active": PANE, "cols": W, "rows": H}
    app.server_caps = frozenset(ADVERTISED["actions"]) | frozenset(ADVERTISED["caps"])
    app.pane_claude = {PANE: {"id": PANE, "claude": "idle"}}
    app.pane_content[PANE] = ([[(ln, {})] for ln in lines], cursor)
    app.pane_wrap[PANE] = ()
    app.tabbar.tabs = [{"index": 0, "name": "claude", "active": True, "wid": 1}]

    def send_cmd(action, **kw):
        if action == "prompt_sel":
            m = kw.get("motion")
            fb = kw.get("fallback")
            if "cell" in kw:
                r, c = kw["cell"]
                word = f"sel:{m}@{r},{c}"
                if "from" in kw:
                    word += "<{},{}".format(*kw["from"])
                rec.wire.append(word)
            elif m == "clear":
                rec.wire.append("clear")
            elif fb is None:
                rec.wire.append(f"sel:{m}")
            else:
                import base64
                rec.wire.append(f"sel:{m}/{base64.b64decode(fb).hex()}")
        elif action == "prompt_edit_op":
            op, fb = kw.get("op"), kw.get("fallback")
            if fb is None:
                rec.wire.append(f"edit:{op}")
            else:
                import base64
                rec.wire.append(f"edit:{op}/{base64.b64decode(fb).hex()}")
        else:
            rec.wire.append(f"cmd:{action}")

    app.send_cmd = send_cmd
    app.send_input = lambda data: rec.wire.append(f"pane:{bytes(data).hex()}")
    app.open_menu = lambda *a, **k: rec.ui.append("screen:menu")
    app.open_prompt = lambda purpose, *a, **k: rec.ui.append(f"screen:{purpose}")
    app.paste_os_clipboard = lambda *a, **k: rec.wire.append("cmd:paste")
    app.tabbar.blink_active = lambda *a, **k: rec.ui.append("blink")
    app.status.refresh = lambda *a, **k: None
    app.tabbar.refresh = lambda *a, **k: None
    # 이 생성기는 화면을 그리지 않는다. POSIX 에서는 IME 휴리스틱(`ime.client_key`)이 ASCII
    # 글자 키에 배지를 다시 그리려 `_composite` 를 부르고, 돌지 않는 앱에서 그 길은
    # `NoActiveAppError` 로 죽는다. Windows 는 OS 실측(`_ime_os`)이 그 갈래를 막아 지나갔으므로
    # 이 실패는 CI(Linux)와 맥에서만 났다.
    app._composite = lambda *a, **k: None
    return app, rec


def _engine(state):
    """선택이 없는 상태에서 서버 엔진이 Shift+← 를 받나 — `promptsel.server_view` 와 같은 재료로."""
    from pytmuxlib.claude import promptsel as ps, promptvim
    from pytmuxlib.claude.claude import claude_input_map
    if STATES[state][2]:
        return None                              # 선택이 선 상태는 엔진 상태가 앵커를 든다 — 안 잰다
    lines, cursor = SCREENS[STATES[state][1]]
    # vim 화면은 이 엔진이 거절하고, 서버가 `promptvim.select`(Claude 의 v 선택)로 넘긴다(pytmux-860).
    blocked = None if promptvim.screen_mode(lines, cursor[1]) == promptvim.UNKNOWN else "vim"
    view = ps.View(claude_input_map(lines, (), cursor), blocked, cursor)
    _st, acts = ps.step(ps.Sel(), ("motion", "left", view, 0.0))
    kinds = [a[0] for a in acts]
    if "pass" in kinds:
        why = next((a[1] for a in acts if a[0] == "notice"), "?")
        return f"refused:{why}"
    if "send" in kinds:
        return "select"
    return "?:" + ",".join(kinds)


def collect(pytmux_root: pathlib.Path) -> dict:
    tmp = _isolate()
    sys.path.insert(0, str(pytmux_root))
    from pytmuxlib import ipc
    state_dir = os.path.abspath(ipc.default_state_dir())
    if not state_dir.startswith(os.path.abspath(tmp)):
        sys.exit(f"상태 디렉터리가 스크래치 밖이다({state_dir}) — 멈춘다")
    from textual.events import Key
    from pytmuxlib import client
    from pytmuxlib.claude import promptsel as ps
    from pytmuxlib.protocol import SERVER_CAPS

    ADVERTISED["caps"] = sorted(SERVER_CAPS)
    rows = []
    for state in STATES:
        for name, ch, ks, chars, _why in KEYS:
            app, rec = _app(client, tmp, state)
            app.on_key(Key(key=name, character=ch))
            ui = list(rec.ui)
            if app.mode in ("esc", "prefix"):
                ui.append(f"mode:{app.mode}")
            rows.append({"state": state, "key": name, "effects": rec.wire + ui})
    mouse_rows = []
    for state in STATES:
        for name, events, _why in MOUSE:
            app, rec = _app(client, tmp, state)
            for ev in events:
                if ev[0] == "down":
                    m = ev[4]
                    ps.client_mouse_down(app, ev[1], ev[2], ev[3], (m["shift"], m["ctrl"], m["alt"]))
                elif ev[0] == "move":
                    ps.client_mouse_move(app, ev[1], ev[2])
                else:
                    ps.client_mouse_up(app, ev[1], ev[2], now=100.0 + ev[3])
            mouse_rows.append({"state": state, "gesture": name,
                               "effects": [w for w in rec.wire if w == "clear" or w.startswith("sel:")]})
    states = {}
    for state, (label, screen, psel, pundo) in STATES.items():
        lines, cursor = SCREENS[screen]
        states[state] = {"label": label, "lines": lines, "cursor": list(cursor),
                         "psel": psel, "pundo": pundo, "engine": _engine(state)}
    return {
        "_comment": "생성물 — client/scripts/gen_pane_input_state.py 가 정본 on_key 를 실제로 불러 뽑는다"
                    "(pytmux-858). 손으로 고치지 말 것.",
        "pane": PANE,
        "size": [W, H],
        "settings": {"select": SELECT, "ctrl_a": ps.CTRL_A_DEFAULT},
        "server_caps": ADVERTISED,
        "states": states,
        "keys": [{"key": n, "keystroke": ks, "chars": c, "why": why} for n, _ch, ks, c, why in KEYS],
        "rows": rows,
        "mouse": {
            "threshold": 3,
            "gestures": [{"gesture": n, "events": [list(e) for e in ev], "why": why} for n, ev, why in MOUSE],
            "rows": mouse_rows,
        },
    }


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--pytmux", type=pathlib.Path, default=DEFAULT_PYTMUX)
    ap.add_argument("--out", type=pathlib.Path, default=DEFAULT_OUT)
    args = ap.parse_args()
    try:
        data = collect(args.pytmux.resolve())
    finally:
        home = os.environ.get("PYTMUX_HOME", "")
        if os.path.basename(home).startswith("pytmux-gen-pane-input-"):
            shutil.rmtree(home, ignore_errors=True)       # 이 생성기가 만든 스크래치만 치운다
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"{args.out}: 상태 {len(data['states'])} · 키 {len(data['keys'])} · 줄 {len(data['rows'])}"
          f" · 마우스 줄 {len(data['mouse']['rows'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
