"""정본 TUI 의 알림(pytmux-788) — 서버의 `t:"alert"` 를 **바깥 단말에 되쓴다**.

TUI 는 OS 와 직접 닿지 않는다 — 그 자리는 바깥 단말(Windows Terminal·iTerm2·WezTerm·
Ghostty·kitty …)이다. 그래서 «같게 군다» 의 범위는 **패스스루**다: 패널 앱이 낸 것을
pytmux 가 삼키지 않고, 바깥 단말이 원래 받았을 모양 그대로 넘긴다.

- ``bell`` → BEL(``\\a``). 바깥 단말이 벨을 알림·작업표시줄 깜빡임·Dock 배지로 바꾼다.
- ``osc`` → 제목이 있으면 OSC 777 notify, 없으면 OSC 9 — 앱이 보낸 꼴을 되살린다.

`desktop-notify off`(기본)면 아무것도 안 쓴다 — GUI 와 같은 이름 같은 스위치다. 창이 앞에
있을 때 거르는 일은 바깥 단말이 한다(우리는 바깥 단말의 포커스를 모른다).

GUI 만 하는 것(허용 갈림 ⓒ OS 창 통합): Claude 턴 끝·한도 알림 · OS 토스트 · Dock/작업표시줄
주의 요청. TUI 에서 그것을 원하면 훅(`alert-bell` 등)이 그 자리다.
"""
from __future__ import annotations

import re

_CTRL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def _clean(s) -> str:
    """서버가 이미 다듬어 보내지만, 바깥 단말에 쓰는 자리라 한 번 더 막는다 — 상류가
    신뢰 불가(원격 보기)일 수 있다. 제어 문자가 남으면 OSC 를 끊고 임의 시퀀스가 들어간다."""
    return _CTRL_RE.sub(" ", s if isinstance(s, str) else "")


def term_sequence(msg) -> str:
    """`alert` 프레임 하나 → 바깥 단말에 쓸 바이트(문자열). 쓸 것이 없으면 빈 문자열."""
    kind = msg.get("kind")
    if kind == "bell":
        return "\a"
    if kind != "osc":
        return ""
    title, body = _clean(msg.get("title")), _clean(msg.get("body"))
    if title:
        # `;` 는 777 의 칸 구분자라 제목에서는 못 쓴다(본문은 끝까지가 본문이라 괜찮다).
        return "\x1b]777;notify;%s;%s\x1b\\" % (title.replace(";", ","), body)
    if not body:
        return ""
    return "\x1b]9;%s\x1b\\" % body


def on_alert(app, msg) -> None:
    """`_dispatch` 가 부른다. 설정이 꺼져 있으면 아무 일도 안 한다."""
    if not getattr(app, "desktop_notify", False):
        return
    seq = term_sequence(msg)
    if seq:
        app._term_write(seq)
