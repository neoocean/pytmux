"""claude-code 의 모달 화면 — 권한모드 선택 팝업(`PermModeScreen`) 하나가 남았다.

옛 토큰 절감 설정 `ClaudeSaverScreen` 은 pytmux-882(토큰 은퇴 B3)에서, 토큰 사용량 팝업
`TokenLogScreen`(기간·계정·세션·머신·경고·`[한도]` 탭)과 모델·컨텍스트 모달 `ModelCtxScreen`
은 pytmux-884(토큰 은퇴 B5 · 시나리오 `pytmux/claude_token_tracking_retirement_scenario_2026-12-09`
§13 Q3·Q4)에서 걷었다 — 사용량은 Claude Code 의 `/usage` 와 상태줄 배지가, 모델은 Claude Code 의
`/model` 이 맡는다.

textual 의존이 있어 이 모듈은 **실제로 팝업을 열 때** 지연 import 된다(플러그인 __init__
은 가벼움 — 서버 프로세스도 features.import_all() 로 읽기 때문)."""
from __future__ import annotations

from textual.screen import ModalScreen
from textual import events
from textual.app import ComposeResult
from textual.widgets import Label, ListItem, ListView

from pytmuxlib import i18n


class PermModeScreen(ModalScreen):
    """Claude 권한모드 선택 팝업(하단 footer 클릭, §10 item 2). 현재 모드를 표시
    하고 목표 모드를 고르면 그 키를 dismiss → 서버가 shift+tab 폐루프로 목표까지
    순환 주입한다. bypass(권한 우회)는 **가용할 때만** 목록 맨 아래에 노출한다
    (`bypass_available` — 서버가 idle footer 에서 bypass 모드를 관측해 시작 시
    `--dangerously-skip-permissions` 가 활성임을 안 경우). 가용하지 않은 세션에는
    숨겨 실수로 도달 불가 모드를 고르는 걸 막는다.

    배치(§10-A #2): 클릭한 footer('auto mode on …') 줄 **바로 위**에, 그리고
    **좌측 정렬**(footer 가 시작하는 패널 왼쪽 x 에 맞춤)로 띄운다. 그래서 팝업이
    클릭한 그 줄에 붙어 보인다(화면 중앙이 아님). anchor 가 없으면 화면 중앙.
    (clientscreens 에서 이리로 이전.)"""
    CSS = """
    PermModeScreen { align: left top; }
    #perm { width: 60; height: auto; max-height: 80%;
            border: round $accent; background: $panel; }
    #perm ListItem Label { width: 1fr; }
    """
    # 박스 폭(CSS #perm width 와 일치) — 좌측 정렬 오프셋/중앙 계산에 쓴다.
    _BOX_W = 60

    def __init__(self, current, anchor_y=None, anchor_x=None,
                 bypass_available=False):
        super().__init__()
        self._current = current
        # 목록도 bypass 노출 규칙도 **정본 표 한 벌**이다(`__init__.py:perm_modes`) —
        # GUI 의 화면 스펙이 같은 함수를 부른다(pytmux-2). 여기 다시 적으면 그 순간
        # 두 벌이 되고, 갈리는 순간 한쪽만 위험 모드를 숨긴다.
        from . import perm_modes
        self._modes = perm_modes(current, bypass_available)
        # 클릭한 footer 행(화면 y). 아래에 공간이 있으면 그 아래, 없으면 위에 띄운다.
        # None 이면 화면 세로 중앙(기존 동작).
        self._anchor_y = anchor_y
        # 클릭한 footer 가 시작하는 화면 x(패널 왼쪽). 좌측 정렬 기준(#2).
        # None 이면 화면 가로 중앙.
        self._anchor_x = anchor_x

    def compose(self) -> ComposeResult:
        items = []
        for key, label in self._modes:
            mark = i18n.t("pscreen.perm_now") if key == self._current else ""
            items.append(ListItem(Label(i18n.t(label) + mark, markup=False),
                                  id=f"M_{key}"))
        lv = ListView(*items, id="perm")
        lv.border_title = i18n.t("pscreen.perm_title",
                                 current=self._current or '?')
        yield lv

    def on_mount(self):
        lv = self.query_one(ListView)
        lv.focus()
        # 클릭 위치 기준 세로 배치: 아래 공간이 충분하면 클릭 행 바로 아래, 아니면 위.
        box_h = len(self._modes) + 2          # 테두리 포함 대략 높이
        sh = self.size.height
        if self._anchor_y is None:
            y = max(0, (sh - box_h) // 2)     # 앵커 없으면 중앙
        elif self._anchor_y - box_h >= 0:
            y = self._anchor_y - box_h        # 클릭한 줄 **바로 위**(우선, #29)
        else:
            y = self._anchor_y + 1            # 위 공간이 없을 때만 아래
        # 가로 배치(#2): footer 시작 x 에 좌측 정렬(align:left top 기준 offset).
        # 박스가 화면 오른쪽을 넘지 않게 클램프. 앵커 없으면 가로 중앙.
        sw = self.size.width
        if self._anchor_x is None:
            x = max(0, (sw - self._BOX_W) // 2)
        else:
            x = max(0, min(self._anchor_x, sw - self._BOX_W))
        lv.styles.offset = (x, y)

    def on_list_view_selected(self, event):
        self.dismiss(event.item.id[2:])   # "M_auto" → "auto"

    def on_click(self, event: events.Click):
        # 박스(#perm) 바깥(백드롭) 클릭 → 닫기(§10-A #3). InfoScreen 패턴 재사용.
        w = getattr(event, "widget", None)
        inside = False
        while w is not None:
            if getattr(w, "id", None) == "perm":
                inside = True
                break
            w = w.parent
        if not inside:
            event.stop()
            self.dismiss(None)

    def on_key(self, event: events.Key):
        if event.key == "escape":
            event.stop()
            self.dismiss(None)
