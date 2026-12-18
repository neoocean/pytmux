"""앱이 도는 패널·탭을 **명령으로** 닫을 때의 확인 판(pytmux-1006).

클라는 사람이 친 `kill-pane`·`kill-tab`·`close-tab` 에만 `ask: true` 를 싣는다. 대상 패널 중
포그라운드가 셸이 아닌 것이 있으면 서버(`servercmd`)는 닫지 않고 이 모듈이 짓는 판을 그
클라에게만 보낸다. 판은 Tier C 화면 스펙의 `confirm` 모양이라 두 클라가 이미 그린다
(GUI `SpecAsk` · 정본 `_open_plugin_confirm`). 답은 `plugin_action{id: ID, do: "apply"}` 다.

이 파일이 따로 선 까닭: 판을 짓는 함수는 서버 글 게이트(`client/scripts/gen_server_strings.py`)
가 같은 파일 안의 호출 그래프째 훑는다. `servercmd` 안에 두면 닫기 핸들러 전체가 그 축에
딸려 들어간다 — 여기 글은 전부 카탈로그(`close.*`)를 거친다.
"""
from __future__ import annotations

import os

from . import i18n

#: 화면 id — 서버의 `plugin_action` 이 이 id 를 기능 표보다 먼저 집는다.
ID = "close-busy"

#: 판에 적는 앱 이름의 수 — 넘으면 `…` 로 줄인다.
MAX_SHOWN = 4


def busy_names(commands) -> list:
    """포그라운드 명령 이름들 중 **셸이 아닌 것**(중복 없이 · 차례대로 · 경로는 뗀다).

    None(못 구함)은 빼다 — 「모름」을 「바쁨」으로 읽으면 확인 판이 늘 떠서 값을 잃는다."""
    from . import proc
    out = []
    for cmd in commands:
        if not cmd or proc.is_shell_name(cmd):
            continue
        name = os.path.basename(str(cmd))
        if name not in out:
            out.append(name)
    return out


def spec(action: str, procs) -> dict:
    """그 클라에게 보낼 확인 판. 글은 이 프로세스 로케일로 짓고, 클라가 제 말로 다시 지을
    재료(`i18n.title`)를 함께 싣는다."""
    shown = ", ".join(procs[:MAX_SHOWN]) + (" …" if len(procs) > MAX_SHOWN else "")
    # 열쇠를 **글자로** 적는다 — 서버 글 생성기가 `phrase("…")` 꼴만 읽어 GUI 의 재료 표에
    # 싣는다(`KEYS[action]` 로 부르면 그 표에 안 들어가 영어 GUI 에 서버 로케일 글이 뜬다).
    if action == "kill_pane":
        title, carried = i18n.phrase("close.busy_pane", procs=shown)
    elif action == "close_window":
        title, carried = i18n.phrase("close.busy_close_tab", procs=shown)
    else:
        title, carried = i18n.phrase("close.busy_tab", procs=shown)
    return {
        "t": "plugin_screen", "id": ID, "kind": "confirm",
        "title": title, "hint": "", "rows": [], "text": "", "note": "",
        "selected": 0, "keys": {"enter": "apply"}, "i18n": {"title": carried},
    }
