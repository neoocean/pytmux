"""clock 플러그인 — 패널 전체를 큰 시계로 덮는 오버레이(코드네임 clock-mode).

기능 전체가 이 디렉토리 안에 있다. 디렉토리를 통째로 지우면 clock-mode/open-clock/
close-clock 명령은 검색·자동완성·디스패치 어디에도 잡히지 않고, 상태줄 시각 클릭·
ESC 동선의 'clock' 버튼·prefix `t` 키는 조용히 no-op 이 된다 — 코어가 toggle_clock 을
getattr 로만 부르고, 오버레이 그리기/1초 틱/닫기는 plugins 레지스트리 훅
(client_overlay/client_tick/client_close_overlay)으로만 닿기 때문이다.

무게: 이 `__init__` 은 textual/rich 를 모듈 최상단에서 import 하지 않는다(서버
프로세스도 plugins.load() 로 같은 코드를 읽는다). 무거운 의존(Style·테마·렌더 헬퍼)은
실제 그릴 때 메서드 안에서 지연 import 한다.

상호 배타: 한 패널엔 시계/달력 중 하나만 띄운다. 시계를 켜면 같은 패널의 달력(있으면)을
닫는다 — calendar 플러그인이 설치한 `app.calendar_panes` 를 getattr 로 부드럽게
참조하므로 달력 플러그인이 없어도 안전하다."""
from __future__ import annotations

# 로케일 카탈로그(§6 ③ delete-to-disable: 플러그인이 자기 메뉴 라벨 번역을 register).
# i18n 은 os/ipc 만 의존하는 순수 모듈이라 서버 프로세스에서 import 해도 안전(textual/
# rich 와 달리 최상단 import 가능). 메뉴 렌더는 i18n.t("menu.clock-mode", default=raw)
# 라 en 만 넣어도 ko 는 raw 로 폴백하지만, 카탈로그 완결성을 위해 ko 도 함께 등록한다.
from pytmuxlib import i18n  # noqa: E402

i18n.register({
    "ko": {"menu.clock-mode": "시계 모드 토글(현재 패널 큰 시계)"},
    "en": {"menu.clock-mode": "Toggle clock mode (big clock on current pane)"},
})

# 명령·무인자·선택지·메뉴 줄은 정적 표 `pytmuxlib/tooltable.py` 에 있다(pytmux-807 S08).


# ---- 정본 클라 측(pytmux-811 S12) ----
# 상태는 `init_client` 가 세우고, 동작은 모듈 함수다 — 앱 클래스의 `FeatureAppMixin`
# (`pytmuxlib/clientfeatures.py`)이 같은 이름의 메서드로 이것을 부른다. 종전에는
# `attach_client` 가 인스턴스에 클로저를 붙였고, 코어는 그것을 `getattr` 로만 불렀다.


def init_client(app):
    """앱 인스턴스마다 1회 — 시계 상태를 세운다."""
    app.clock_panes = set()   # clock-mode 가 켜진 패널 id 집합


def toggle_clock(app, pane_id):
    if pane_id is None:
        return
    if pane_id in app.clock_panes:
        app.clock_panes.discard(pane_id)
    else:
        app.clock_panes.add(pane_id)
        # 한 패널엔 한 오버레이만 — 달력을 닫는다.
        app.calendar_panes.discard(pane_id)
    app._composite()


def set_clock(app, pane_id, on):
    """시계 오버레이를 명시적으로 켜거나(open-clock) 끈다(close-clock).
    토글이 아니라 멱등 — 이미 원하는 상태면 그대로. open 시 같은 패널의
    달력은 닫는다(한 패널엔 한 오버레이)."""
    if pane_id is None:
        return
    if on:
        app.clock_panes.add(pane_id)
        app.calendar_panes.discard(pane_id)
    else:
        app.clock_panes.discard(pane_id)
    app._composite()


class _ClockPlugin:
    name = "clock"
    description = "시계 오버레이 — 패널을 큰 시계로 덮음(clock-mode)"
    category = "오버레이"

    # ---- 클라이언트 측 ----
    def attach_client(self, app):
        init_client(app)    # S13 에서 걷는다 — 정본 클라는 `clientfeatures.init_state` 로 부른다

    def handle_command(self, app, c, args):
        if c in ("clock-mode", "clock"):
            app.toggle_clock(app.layout.get("active"))
            return True
        if c == "open-clock":
            app.set_clock(app.layout.get("active"), True)
            return True
        if c == "close-clock":
            app.set_clock(app.layout.get("active"), False)
            return True
        return False

    # ---- 클라이언트 렌더/오버레이 훅 ----
    def client_overlay(self, app, cells, W, H, active):
        """clock-mode 패널을 큰 시계로 덮는다(런 생성기 `cells.py` 의 그림을 이 플러그인
        render 모듈이 셀 격자에 얹는다). 뒤의 패널 출력은 흐리게(dim) 계속 보인다.

        색은 **이름으로** 내려오고 여기서 이 클라의 테마로 푼다 — 그래서 테마를 바꾸면
        시계도 같이 바뀐다(달력과 같은 규칙)."""
        if not getattr(app, "clock_panes", None):
            return
        from pytmuxlib.clientutil import theme_color
        from .render import draw_clock_overlay
        draw_clock_overlay(cells, app.layout.get("panes", []),
                           app.clock_panes, W, H,
                           lambda name: theme_color(app, name))

    def client_tick(self, app):
        """1초마다 시계가 떠 있으면 True(코어가 재합성해 초 단위 갱신)."""
        return bool(getattr(app, "clock_panes", None))

    def client_overlay_covers(self, app, pane_id):
        """이 패널이 시계에 덮여 있나 — 코어가 클릭존을 남길지 정하는 데 쓴다."""
        return pane_id in (getattr(app, "clock_panes", None) or ())

    def client_close_overlay(self, app, pane_id):
        """해당 패널의 시계를 닫는다(Shift+ESC/패널 클릭). 닫았으면 True."""
        cp = getattr(app, "clock_panes", None)
        if cp and pane_id in cp:
            cp.discard(pane_id)
            return True
        return False

    # ---- 서버 측: 셀 기여(Tier B · P3) ----
    #
    # 위 `client_overlay` 와 **같은 그림**이다 — 이제 **말 그대로 한 벌**이라서다
    # (2026-08-02d, 달력 P3b 가 먼저 간 길). 그리는 규칙은 `cells.py` 한 곳에 있고,
    # 다른 것은 도착 방식뿐이다: 정본은 그 런을 자기 프로세스에서 격자에 얹고, 네이티브
    # 클라는 같은 런을 서버에게서 받는다.
    def plugin_cells(self, server, sess, req):
        # ⛔ **네이티브로 그리는 클라에는 런을 안 준다**(pytmux-458·459) — 주면 벡터
        #    시계 위에 격자 글자가 겹쳐 두 벌이 한 화면에 뜬다. 그 클라는 아래
        #    `plugin_native` 가 준 **상태**로 자기 시계를 그린다.
        if req.get("native"):
            return []
        from .cells import clock_cells
        panes = [p for p in req.get("panes") or []
                 if p["id"] in (req.get("overlays") or {}).get("clock", ())]
        if not panes:
            return []
        return clock_cells(panes)

    def plugin_native(self, server, sess, req):
        """네이티브로 그리는 클라에 줄 **상태**(Tier D 탈출구 · pytmux-459).

        ⛔ 주는 것은 **재료**이지 그림이 아니다. 시각의 권위는 서버 그대로이고
        (`clock_time` 이 정본 런과 **같은 함수**로 짓는다) 자리는 이미 `panes` 에 있다 —
        클라는 그 패널 안에 그 글자를 자기 방식으로 크게 그릴 뿐이다.

        ⛔ 딤은 여기 없다 — 종전대로 [`plugin_dim_panes`] 가 정한다. 표현만 클라가
        가져가고 뜻·상태·입구는 서버 것이라는 것이 이 장치의 계약이다(설계 §4.1).
        """
        from .cells import clock_time
        panes = [p for p in req.get("panes") or []
                 if p["id"] in (req.get("overlays") or {}).get("clock", ())]
        if not panes:
            return {}
        text = clock_time()
        return {p["id"]: {"time": text} for p in panes}

    def plugin_dim_panes(self, server, sess, req):
        """시계가 켜진 패널은 **뒤를 흐리게** 한다(정본 `dim_pane` 과 같은 뜻).
        딤은 있는 셀을 바꾸는 일이라 화면을 든 클라만 할 수 있다 — 서버는 어느
        패널인지만 말한다."""
        return sorted((req.get("overlays") or {}).get("clock", ()))


PLUGIN = _ClockPlugin()

# 정본 클라 훅 — `pytmuxlib/clientfeatures.py` 가 이 이름으로 **직접** 부른다(pytmux-811 S12 ·
# 종전 `Registry.client_*` 순회). 본문은 아직 PLUGIN 메서드다 — S13 이 PLUGIN 을 걷을 때 모듈 함수가 된다.
handle_command = PLUGIN.handle_command
client_overlay = PLUGIN.client_overlay
client_tick = PLUGIN.client_tick
client_overlay_covers = PLUGIN.client_overlay_covers
client_close_overlay = PLUGIN.client_close_overlay
