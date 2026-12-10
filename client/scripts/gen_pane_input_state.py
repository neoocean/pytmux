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
            if m == "clear":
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
    return app, rec


def _engine(state):
    """선택이 없는 상태에서 서버 엔진이 Shift+← 를 받나 — `promptsel.server_view` 와 같은 재료로."""
    from pytmuxlib.claude import promptsel as ps
    from pytmuxlib.claude.claude import claude_input_map
    if STATES[state][2]:
        return None                              # 선택이 선 상태는 엔진 상태가 앵커를 든다 — 안 잰다
    lines, cursor = SCREENS[STATES[state][1]]
    blocked = "vim" if any(ps._VIM_RE.match(ln) for ln in lines[-ps._VIM_TAIL:]) else None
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
        "settings": {"select": ps.SELECT_DEFAULT, "ctrl_a": ps.CTRL_A_DEFAULT},
        "server_caps": ADVERTISED,
        "states": states,
        "keys": [{"key": n, "keystroke": ks, "chars": c, "why": why} for n, _ch, ks, c, why in KEYS],
        "rows": rows,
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
    print(f"{args.out}: 상태 {len(data['states'])} · 키 {len(data['keys'])} · 줄 {len(data['rows'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
