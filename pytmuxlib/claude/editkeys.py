"""Claude 프롬프트 편집 키 번역 — M0-번역(pytmux-851).

Claude Code 의 입력기가 **문서로 약속한** 편집 키는 readline 식(Alt+B/F · Ctrl+A/E · Alt+D ·
Alt+Backspace · Ctrl+_)뿐이다. 사용자가 손에 익은 Ctrl+←/→ · Home/End · Ctrl+Backspace/Delete 는
pytmux 가 지금 xterm 바이트(`CSI 1;5D` …) 그대로 보내고, 그것을 Claude 가 어떻게 읽는지는 버전마다
다르다. 그래서 **Claude 패널이 프롬프트 입력 상태일 때만** 키 **이름**을 바꿔 기존 인코더에 태운다 —
바이트를 여기서 짓지 않으므로 kitty 구별 플래그가 켜진 패널은 목적지 키의 `CSI u` 꼴이 저절로 나간다.

표는 `pytmuxlib/spec/claude_edit_keys.json` 한 벌이다(GUI 는 그 사본 픽스처를 런타임에 읽는다 —
`client/crates/proto/src/claude_edit.rs`). 목적지는 M0-측정(pytmux-850)이 확정할 때까지 잠정이고,
고치는 자리는 그 JSON 하나다.

# «Claude 패널이 프롬프트 입력 상태» 의 판정 — 새로 짓지 않고 있는 신호를 겹친다

1. **Claude 패널** — 서버 status 의 `panes_claude[].claude` 가 참값(`idle`·`busy`·`interrupted`·
   `limit`). 작성창 인계(`client_prompt_text`)가 쓰는 그 게이트이고, GUI 의 `is_claude_pane` 과 같은
   값이다. 서버의 `claude_state` 는 권한 모드 footer 를 앵커로 잡으므로 **권한 확인 상자가 뜬 프레임은
   footer 가 없어 None** 이다(servermixin `_scan_auto_yes` 주석) — 그 자체가 첫 대조군이다.
2. **선택 메뉴가 화면에 없다** — `claude_awaiting_answer` 의 첫 신호(`_CHOICE_RE` = `❯ 1.` 꼴 선택자)를
   **행마다** 본다. footer 가 남는 메뉴(`/model` 고르기 등)를 여기서 거른다. 보수적이다: 사용자가
   프롬프트에 `1. …` 로 시작하는 글을 쳐도 걸리는데, 그때는 번역을 안 할 뿐(종전 바이트) 해가 없다.
3. **입력박스를 찾았다** — 작성창 인계와 같은 파서 `claude_input_box(lines, wrap, 커서행)` 이 None 이
   아니다(커서가 박스 안이거나 프롬프트 마커 블록 위).

하나라도 거짓이면 아무것도 안 바꾼다 — 바이트는 종전과 **같다**(대조군 오라클이 잰다).
"""
from __future__ import annotations

import json
import os

_SPEC_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                          "spec", "claude_edit_keys.json")
with open(_SPEC_PATH, encoding="utf-8") as _fp:
    SPEC = json.load(_fp)

#: 설정 이름 · 값(정본 `clientutil.SETTINGS` 와 GUI `base::config` 가 같은 이름을 쓴다).
EDIT_SETTING = SPEC["groups"]["edit"]          # claude-edit-keys  on|off (기본 on)
UNDO_SETTING = SPEC["groups"]["undo"]          # claude-edit-undo-key off|ctrl+z (기본 off)
UNDO_CHOICES = ("off",) + tuple(r["from"] for r in SPEC["rows"] if r["group"] == "undo")


def chord_of(key: str, character) -> str:
    """정본 키 이벤트 → 표의 `from` 이름. Textual 이 접는 자리 하나만 되가른다:
    `0x08` 은 `backspace` 로 오지만 글자가 `\\x08` 이다 — 레거시 단말의 Ctrl+Backspace 이자 Ctrl+H
    (정본은 둘을 못 가른다 · 허용 갈림 ⓐ). 표에서는 `ctrl+h` 줄이다."""
    if key == "backspace" and character == "\x08":
        return "ctrl+h"
    return key


def translated(chord: str, edit_on: bool, undo_key: str):
    """표의 `from` 이름 → 목적지 이름(설정이 그 줄을 끄면·표에 없으면 None)."""
    for row in SPEC["rows"]:
        if row["from"] != chord:
            continue
        if row["group"] == "edit" and edit_on:
            return row["to"]
        if row["group"] == "undo" and undo_key == row["from"]:
            return row["to"]
    return None


def menu_on_screen(lines) -> bool:
    """선택 메뉴(`❯ 1.` 선택자)가 화면 어느 행에 있나 — `claude_awaiting_answer` 의 신호 ①."""
    from .claude import _CHOICE_RE
    return any(_CHOICE_RE.search(ln) for ln in lines)


def prompt_ready(claude_state, lines, wrap=(), cursor_y=None) -> bool:
    """Claude 패널이 **프롬프트 입력 상태**인가(모듈 문서의 세 조건)."""
    if not claude_state:
        return False
    if menu_on_screen(lines):
        return False
    from .claude import claude_input_box
    return claude_input_box(lines, wrap, cursor_y) is not None


def _target_pane(app):
    """`send_input` 이 쓸 패널 — 팝업이 있으면 팝업, 아니면 활성 패널(clientio `_input_target_kbd` 와 같다)."""
    layout = getattr(app, "layout", None) or {}
    pu = layout.get("popup")
    return pu["id"] if pu else layout.get("active")


def pane_prompt_ready(app, pane_id) -> bool:
    """정본 앱이 이미 들고 있는 것(pane_claude · pane_content · pane_wrap)으로 판정한다."""
    info = (getattr(app, "pane_claude", None) or {}).get(pane_id) or {}
    content = (getattr(app, "pane_content", None) or {}).get(pane_id)
    if not content:
        return False
    rows, cursor = content
    lines = ["".join(seg[0] for seg in row) for row in rows]
    wrap = (getattr(app, "pane_wrap", None) or {}).get(pane_id) or ()
    return prompt_ready(info.get("claude"), lines, wrap, cursor[1] if cursor else None)


def client_edit_key(app, key: str, character):
    """패널로 보내기 직전의 키 → 목적지 키 **이름**(번역 안 하면 None).

    값싼 것부터 본다 — 표에 없는 키는 화면을 안 긁는다."""
    edit_on = bool(getattr(app, "claude_edit_keys", True))
    undo_key = getattr(app, "claude_edit_undo_key", "off") or "off"
    to = translated(chord_of(key, character), edit_on, undo_key)
    if to is None:
        return None
    if not pane_prompt_ready(app, _target_pane(app)):
        return None
    return to
