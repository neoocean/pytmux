"""Claude 프롬프트 편집 키 번역 — M0-번역(pytmux-851).

Claude Code 의 입력기가 **문서로 약속한** 편집 키는 readline 식(Alt+B/F · Ctrl+A/E · Alt+D ·
Alt+Backspace · Ctrl+_)뿐이다. 사용자가 손에 익은 Ctrl+←/→ · Home/End · Ctrl+Backspace/Delete 는
pytmux 가 지금 xterm 바이트(`CSI 1;5D` …) 그대로 보내고, 그것을 Claude 가 어떻게 읽는지는 버전마다
다르다. 그래서 **Claude 패널이 프롬프트 입력 상태일 때만** 키 **이름**을 바꿔 기존 인코더에 태운다 —
바이트를 여기서 짓지 않으므로 kitty 구별 플래그가 켜진 패널은 목적지 키의 `CSI u` 꼴이 저절로 나간다.

표는 `pytmuxlib/spec/claude_edit_keys.json` 한 벌이다(GUI 는 그 사본 픽스처를 런타임에 읽는다 —
`client/crates/proto/src/claude_edit.rs`). 목적지 여덟 줄은 M0-측정(pytmux-850 · 트래커 문서
`pytmux/claude-prompt-edit-keys-measurement-2026-12-09` · Claude Code v2.1.337 · Windows ConPTY)이
전부 확인했다(`measured: true`) — 버전이 바뀌어 다시 재면 고치는 자리는 그 JSON 하나다.

실측이 더한 것 셋:

- **뜻이 바뀌는 줄은 Ctrl+Delete 하나다** — 원래 바이트(`CSI 3;5~`)는 한 글자 삭제였다. 나머지
  (Ctrl+←/→ · Ctrl+Backspace/^H)는 v2.1.337 에서 원래 바이트도 같은 동작이었고, 번역은 문서로
  약속된 키로 보내는 안전망이다.
- **Home/End ↔ Ctrl+A/E 는 줄 가장자리에서 다르다** — 원래 Home/End 는 이미 줄 처음/끝이면
  윗/아랫줄로 넘어가고, Ctrl+A/E 는 그 줄에 머문다. 번역은 그 넘어감을 없앤다(편집기의 «그 줄에
  머무는 Home/End» 를 문서로 약속된 키로 고정한다). 넘어감이 필요한 합성 편집(pytmux-854 통째
  대체의 End 반복)은 이 번역을 거치지 않고 바이트를 직접 보낸다.
- ⛔ Shift+↑/↓ 는 Claude 의 추론 노력(effort)을 바꾼다 — 이 표에도 합성 편집에도 넣지 않는다.

# «Claude 패널이 프롬프트 입력 상태» 의 판정 — 새로 짓지 않고 있는 신호를 겹친다

1. **Claude 패널** — 서버 status 의 `panes_claude[].claude` 가 참값(`idle`·`busy`·`interrupted`·
   `limit`). 작성창 인계(`client_prompt_text`)가 쓰는 그 게이트이고, GUI 의 `is_claude_pane` 과 같은
   값이다. 서버의 `claude_state` 는 권한 모드 footer 를 앵커로 잡으므로 **권한 확인 상자가 뜬 프레임은
   footer 가 없어 None** 이다(servermixin `_scan_auto_yes` 주석) — 그 자체가 첫 대조군이다.
2. **입력박스를 찾았다** — 작성창 인계와 같은 파서가 구획을 찾는다(`claude_input_region` · 커서가 박스
   안이거나 프롬프트 마커 블록 위). 못 찾으면 거짓.
3. **입력 구획 곁에 선택 메뉴가 없다** — `claude_awaiting_answer` 의 첫 신호(`_CHOICE_RE` = `❯ 1.` 꼴
   선택자)를 **창 안의 행마다** 본다. 창 = 구획 위 경계 행에서 위로 `menu_rows_above`(스펙 · 6)행부터
   화면 끝까지(구획 · footer 포함). footer 가 남는 메뉴(`/model` 고르기 등)는 구획을 갈아 끼우거나 그
   바로 위에 붙어 그려지므로 여기 걸리고, 대화 이력 멀리 위의 `❯ 1. …`(번호로 시작한 지난 프롬프트의
   반향)는 안 걸린다(사람 결정 2026-12-09 — 종전엔 화면 전체를 봐 그런 이력 한 줄이 번역을 껐다).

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
#: 선택 메뉴 판정의 창 — 입력 구획 위 경계에서 위로 몇 행까지 보나(모듈 문서 조건 3).
MENU_ROWS_ABOVE = int(SPEC["menu_rows_above"])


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


def menu_near_box(lines, region) -> bool:
    """선택 메뉴(`❯ 1.` 선택자 — `claude_awaiting_answer` 의 신호 ①)가 입력 구획 `region=(위, 아래)`
    곁의 창(위 경계 − `MENU_ROWS_ABOVE` … 화면 끝)에 있나. 러스트 `claude_edit::menu_near_box`."""
    from .claude import _CHOICE_RE
    lo = max(0, region[0] - MENU_ROWS_ABOVE)
    return any(_CHOICE_RE.search(ln) for ln in lines[lo:])


def prompt_ready(claude_state, lines, wrap=(), cursor_y=None) -> bool:
    """Claude 패널이 **프롬프트 입력 상태**인가(모듈 문서의 세 조건)."""
    if not claude_state:
        return False
    from .claude import claude_input_box, claude_input_region
    region = claude_input_region(lines, cursor_y)
    if region is None:
        return False
    if menu_near_box(lines, region):
        return False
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
