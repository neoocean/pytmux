"""정본(Textual) 클라가 기능 패키지에 닿는 **한 자리** — 직접 호출(pytmux-811 S12).

# 무엇이 바뀌었나

종전에는 렌더·상태줄·키·클릭·틱마다 클라가 레지스트리의 `client_*(…)` 를 불러
«이 훅을 가진 플러그인» 을 `getattr` 로 찾았고, 기능의 진입점(`toggle_clock`·
`request_mdir_list` …)은 `attach_client` 가 앱 인스턴스에 **런타임에** 붙였다. 그래서 코어의
호출 자리마다 «없으면 None» 인 `getattr` 방어가 퍼져 있었다.

이제 기능은 코어 패키지이고(S06·S07) 늘 실린다. 그래서:

- 훅마다 이 모듈의 함수 하나가 **기능을 이름으로, 정해진 차례로** 부른다. 차례는 종전
  레지스트리 순회 차례(`features.FEATURE_PACKAGES` — 옛 디렉터리 이름 정렬) 그대로다 — 키·클릭은
  «첫 처리자가 먹는다» 라 차례가 곧 결과다. `tests/test_clientfeatures.py` 가 그 차례를
  `FEATURE_PACKAGES` 와 대조한다(차례 오라클).
- 진입점은 앱 클래스의 정식 메서드다(`FeatureAppMixin`). `getattr` 방어는 지웠다.
- 상태는 `init_state(app)` 가 앱마다 1회 세운다(종전 `attach_client` 순회).

# 의미를 바꾸지 않는다

종전 `Registry` 의 모양을 훅마다 그대로 옮겼다 —

- «하나라도 True» 인데 **끊지 않는** 것: `close_overlay`·`tick` (모든 기능이 한 번씩 돈다 —
  닫기는 같은 패널의 오버레이를 전부 닫고, 틱은 IME 폴링이 매번 돌아야 한다).
- «첫 True 가 먹는다»(끊는다): `handle_command`·`handle_message`·`mode_key`·`click`·
  `band_click`·`hit`·`overlay_key`·`overlay_covers`.
- 폭 이어쓰기: `statusbar_badges`·`statusbar` — 반환이 `None` 이면 직전 폭을 지킨다.
- 첫 참값: `tab_glyph`(빈 글자는 없는 것으로 접는다) · 첫 비-None: `prompt_text`·
  `input_badge`(예외는 None 으로 삼킨다) · `unload` 는 기능마다 예외를 가둔다(종료 경로).

# 무게

⛔ 이 모듈은 textual 을 import 하지 않는다(시험이 잰다). 기능 패키지의 `__init__` 은 서버도
읽는 가벼운 모듈이고, `blocks.clientside`(rich·`pytmuxlib.client` 를 읽는다)는 **지연
import** 다 — 최상단에서 읽으면 `client` ↔ `clientfeatures` 순환이 된다.
"""
from __future__ import annotations

from . import ime, mdir, ncd, p4changes
from . import claude as _claude
from .claude import namesync, prompthistory, resume
from .overlays import calendar as _calendar
from .overlays import clock

# 블록은 `blocks/__init__` 의 상태 세우기만 최상단에서 읽는다(그것도 안에서 지연 import 한다).
from . import blocks as _blocks_pkg


def _blocks():
    from .blocks import clientside
    return clientside


#: 정본 클라가 hello 에 실을 능력 중 기능이 기여하는 것(종전 `Registry.client_caps`).
#: `blocks` 가 이것을 싣지 않으면 서버는 블록 프레임을 한 바이트도 안 보낸다(§10-13).
CAPS = ("blocks",)

#: `init_state` 의 차례 — 종전 `attach_client` 순회 차례(`FEATURE_PACKAGES` 에서 진입점 없는
#: `claude.exitbang` 을 뺀 것). 차례 오라클이 `FEATURE_PACKAGES` 와 대조한다.
INIT_ORDER = (_blocks_pkg, _calendar, _claude, namesync, prompthistory, resume,
              clock, ime, mdir, ncd, p4changes)


def caps():
    return sorted(CAPS)


def init_state(app):
    """앱 인스턴스마다 1회 — 기능마다 클라 상태를 세운다(종전 `Registry.attach_client`)."""
    for mod in INIT_ORDER:
        mod.init_client(app)


def unload(app):
    """클라 종료(on_unmount) 시 1회 — `init_state` 의 짝. 종료 경로라 기능 하나의 실패가
    다른 정리를 막지 않게 개별로 가둔다."""
    for fn in (ime.client_unload,):
        try:
            fn(app)
        except Exception:
            pass


# ---- 명령 · 메시지 ──────────────────────────────────────────────────────────
def handle_command(app, c, args):
    """명령 프롬프트의 명령 `c` 를 처리한 기능이 있으면 True(첫 처리자가 먹는다)."""
    b = _blocks()
    for fn in (b.handle_command, _calendar.handle_command, _claude.handle_command,
               namesync.handle_command, prompthistory.handle_command, resume.handle_command,
               clock.handle_command, ime.handle_command,
               mdir.handle_command, ncd.handle_command, p4changes.handle_command):
        if fn(app, c, args):
            return True
    return False


def handle_message(app, msg):
    """코어가 모르는 서버 메시지(t)를 처리한 기능이 있으면 True(첫 처리자가 먹는다)."""
    b = _blocks()
    # (claude 의 `token_log` 갈래는 pytmux-884 에서 토큰 팝업과 함께 걷었다.)
    for fn in (b.handle_message, namesync.handle_message,
               resume.handle_message, mdir.handle_message, ncd.handle_message,
               p4changes.handle_message):
        if fn(app, msg):
            return True
    return False


# ---- 그림 ────────────────────────────────────────────────────────────────────
def render(app, cells, W, H):
    """패널 내용 위 콘텐츠-레이어 장식. 블록 띠·스티키 바는 **맨 뒤**다 — 다른 장식이 그린
    자리(프롬프트 히스토리 고정 바)를 읽는다(종전 `client_render_after` · pytmux-695)."""
    _claude.client_render(app, cells, W, H)
    prompthistory.client_render(app, cells, W, H)
    ime.client_render(app, cells, W, H)
    _blocks().client_render(app, cells, W, H)


def overlay(app, cells, W, H, active):
    """패널 전체를 덮는 오버레이(달력·시계)."""
    _calendar.client_overlay(app, cells, W, H, active)
    clock.client_overlay(app, cells, W, H, active)


def overlay_covers(app, pane_id):
    """그 패널이 지금 오버레이에 덮여 있나(달력·시계)."""
    return bool(_calendar.client_overlay_covers(app, pane_id)
                or clock.client_overlay_covers(app, pane_id))


def overlay_key(app, event):
    """활성 패널 오버레이가 키 1건을 먹었나(달력 월 이동)."""
    return bool(_calendar.client_overlay_key(app, event))


def close_overlay(app, pane_id):
    """그 패널의 오버레이를 **전부** 닫는다 — 하나라도 닫았으면 True(끊지 않는다)."""
    a = _calendar.client_close_overlay(app, pane_id)
    c = clock.client_close_overlay(app, pane_id)
    return bool(a or c)


def tick(app):
    """1초 틱 — 재합성이 필요한 기능이 하나라도 있으면 True. ⛔ 끊지 않는다: IME 폴링은
    앞의 오버레이가 True 여도 매 틱 돌아야 한다."""
    a = _calendar.client_tick(app)
    c = clock.client_tick(app)
    d = ime.client_tick(app)
    return bool(a or c or d)


# ---- 키 · 클릭 ──────────────────────────────────────────────────────────────
def key(app, event):
    """normal 모드에서 패널로 보낼 확정 키 1건을 관찰한다(IME 한/영 추정)."""
    ime.client_key(app, event)


def autoswitch_key(app, event, data):
    """한/영 자동 전환(pytmux-868): 평소 모드에서 패널로 갈 키 한 건(`data` = 보낼 바이트). 켜져
    있으면 낱말 버퍼에 먹이고 **그쪽이 보낸다**(True) — 호출부는 안 보낸다. 꺼져 있으면 False
    (호출부가 종전 그대로 보낸다 — I5)."""
    from .ime import autoswitch_client
    return bool(autoswitch_client.key(app, event, data))


def autoswitch_paste(app, text):
    """한/영 자동 전환: 단말 붙여넣기 한 건 — 버퍼를 비운다(IME 확정분 모양이면 친 글로 본다)."""
    from .ime import autoswitch_client
    autoswitch_client.paste(app, text)


def autoswitch_reset(app):
    """한/영 자동 전환: 그 밖의 사건(판 열림 · 포커스 잃음 · 재접속) — 버퍼와 되돌리기 창을 비운다."""
    from .ime import autoswitch_client
    autoswitch_client.reset(app)


def autoswitch_target_changed(app):
    """Invalidate a pending OS switch before another layout can restore the old pane."""
    if getattr(app, "_ime_mode_change", None) is not None:
        from .ime import autoswitch_client
        autoswitch_client.invalidate_os_target(app)


def autoswitch_reply(app, msg):
    """한/영 자동 전환: 서버 회신 `ime_fix`(요청한 클라에게만 온다) → 배지 피드백."""
    from .ime import autoswitch_client
    autoswitch_client.reply(app, msg)


def mode_key(app, event):
    """기능 입력 모드(`block`)의 키와 코어가 위임한 키(스크롤 모드 `b`). 먹었으면 True."""
    return bool(_blocks().client_mode_key(app, event))


def click(app, x, y, button):
    """캔버스 클릭 한 번 — 코어의 나머지 갈래보다 먼저(블록 스티키 바 → 고정 바)."""
    if _blocks().client_click(app, x, y, button):
        return True
    return bool(prompthistory.client_click(app, x, y, button))


def band_click(app, x, y, button):
    """블록 시작 띠 클릭(pytmux-695) — `click` 뒤, 경로 밑줄·드래그보다 앞."""
    return bool(_blocks().client_band_click(app, x, y, button))


def hit(app, x, y):
    """그 칸을 왼쪽으로 누르면 기능이 받는가 — 묻기만 한다(`click` 과 같은 자리)."""
    if _blocks().client_hit(app, x, y):
        return True
    return bool(prompthistory.client_hit(app, x, y))


def panes_changed(app, live_ids):
    """살아 있는 패널 집합이 바뀌었다 — 패널별 캐시를 버린다."""
    _blocks().forget_panes(app, live_ids)


# ---- 상태 · 상태줄 ────────────────────────────────────────────────────────────
def status(app, msg):
    """서버 status 의 기능 소유 필드를 흡수한다."""
    _claude.client_status(app, msg)
    prompthistory.client_status(app, msg)
    ime.client_status(app, msg)


def statusbar_init(app, status):
    """하단 상태줄 위젯 생성 직후 — 기능 속성을 기본값으로 세운다."""
    _claude.client_statusbar_init(app, status)


def statusbar_update(app, status, msg):
    """status 메시지의 기능 필드를 상태줄 위젯에 흡수한다."""
    _claude.client_statusbar_update(app, status, msg)


def statusbar_badges(app, status, segs, w, w0=0):
    """시스템 배지 영역(SYNC/AR 직후)에 기능 배지를 잇는다 — 새 누적 폭을 돌려준다
    (반환 None 이면 직전 폭을 지킨다). (REC 배지는 pytmux-930 에서 걷었다 — 지금은 blocks 뿐이다.)"""
    r = _blocks().client_statusbar_badges(app, status, segs, w, w0)
    return w0 if r is None else r


def statusbar(app, status, segs, w, w0=0):
    """좌하단 Claude 세그먼트 — 새 누적 폭(반환 None 이면 직전 폭)."""
    r = _claude.client_statusbar(app, status, segs, w, w0)
    return w0 if r is None else r


# (`status_tabs` — 통합 상태 팝업에 기능이 기여하던 탭 — 의 유일한 기여자가 REC 탭이었다. pytmux-930
#  에서 출력 캡처와 함께 걷어, 그 팝업은 서버 탭 하나다.)


def tab_glyph(app, tab):
    """탭바 한 탭 앞에 붙일 상태 글리프(Claude) — 빈 값이면 None."""
    return _claude.client_tab_glyph(app, tab) or None


def prompt_text(app, pane_id, rows=False):
    """패널 프롬프트에 지금 든 입력 텍스트(작성창 시드 fallback). 실패는 None.
    `rows` 면 Claude 가 접은 행마다 줄을 나눈 꼴(통째 대체의 횟수 셈 · pytmux-942)."""
    try:
        return _claude.client_prompt_text(app, pane_id, rows)
    except Exception:
        return None


def claude_edit_key(app, event):
    """Claude 프롬프트 편집 키 번역(pytmux-851) — 패널로 보낼 키의 **목적지 이름** 또는 None.
    None 이면 종전 그대로 보낸다(실패도 None — 번역이 키를 삼키면 안 된다)."""
    try:
        from .claude.editkeys import client_edit_key
        return client_edit_key(app, event.key, event.character)
    except Exception:
        return None


def prompt_sel_release(app, event):
    """Claude 프롬프트 직접 선택(pytmux-853) — normal 모드 키의 맨 앞: 선택이 서 있는데 선택 문법 밖의
    키면 선택을 지우라고 서버에 알린다(키는 그대로 평소 길). 실패는 조용히(키를 잃으면 안 된다)."""
    try:
        from .claude.promptsel import client_release
        client_release(app, event)
    except Exception:
        pass


def prompt_sel_key(app, event, fallback) -> bool:
    """Claude 프롬프트 직접 선택(pytmux-853) — 패널로 보내기 직전: 선택 걸음이면 서버로 보내고 True.
    실패는 False(= 종전 바이트 그대로)."""
    try:
        from .claude.promptsel import client_key
        if client_key(app, event, fallback):
            return True
    except Exception:
        return False
    # 직접 편집(pytmux-855): 선택이 있을 때 Backspace·Delete·Ctrl+X·글자, 되돌릴 수 있을 때 Ctrl+Z 는
    # 서버 편집 엔진의 연산으로 간다(거절되면 서버가 `fallback` 을 그대로 쓴다).
    try:
        from .claude.promptedit import client_key as edit_key
        return bool(edit_key(app, event, fallback))
    except Exception:
        return False


def prompt_mouse_down(app, x, y, button, mods) -> bool:
    """입력박스 안 마우스(pytmux-859) — 캔버스 누름 맨 앞. 잡았으면 True(실패는 False = 평소 길)."""
    try:
        from .claude.promptsel import client_mouse_down
        return bool(client_mouse_down(app, x, y, button, mods))
    except Exception:
        app._psel_mouse = None
        return False


def prompt_mouse_move(app, x, y) -> bool:
    try:
        from .claude.promptsel import client_mouse_move
        return bool(client_mouse_move(app, x, y))
    except Exception:
        return False


def prompt_mouse_up(app, x, y) -> bool:
    try:
        from .claude.promptsel import client_mouse_up
        return bool(client_mouse_up(app, x, y))
    except Exception:
        app._psel_mouse = None
        return False


def prompt_edit_reply(app, msg):
    """직접 편집 회신(pytmux-855) — 초안 착지면 그 패널의 작성창 초안으로. 실패는 조용히."""
    try:
        from .claude.promptedit import client_reply
        client_reply(app, msg)
    except Exception:
        pass


def prompt_sel_paint(app, cells, W, H):
    """layout `psel`(서버가 방송한 프롬프트 선택)을 합성 캔버스에 반전으로 칠한다(pytmux-853)."""
    try:
        from .claude.promptsel import paint
        paint(app, cells, W, H)
    except Exception:
        pass


def input_badge(app):
    """글자를 받는 판의 입력줄 오른쪽 배지 `(문구, 의미색)` 또는 None. 실패는 None."""
    try:
        return ime.client_input_badge(app)
    except Exception:
        return None


class FeatureAppMixin:
    """기능 진입점 — 종전 `attach_client` 가 인스턴스에 붙이던 것을 앱 클래스의 정식
    메서드로 올렸다(pytmux-811 S12). 본문은 각 기능 모듈의 같은 이름 함수다."""

    # ---- 시계 · 달력 ----
    def toggle_clock(self, pane_id):
        clock.toggle_clock(self, pane_id)

    def set_clock(self, pane_id, on):
        clock.set_clock(self, pane_id, on)

    def toggle_calendar(self, pane_id):
        _calendar.toggle_calendar(self, pane_id)

    def set_calendar(self, pane_id, on):
        _calendar.set_calendar(self, pane_id, on)

    def calendar_nav(self, pane_id, delta):
        _calendar.calendar_nav(self, pane_id, delta)

    # ---- Claude ----
    def _update_claude(self, pc):
        return _claude._update_claude(self, pc)

    def interrupt_pane(self, pid):
        return _claude._interrupt_pane(self, pid)

    def _toggle_remote_control(self, pid):
        return _claude._toggle_remote_control(self, pid)

    def open_remote_control(self, pid):
        return _claude._open_remote_control(self, pid)

    def _footer_zone_at(self, x, y):
        return _claude.footer_zone_at(self, x, y)

    def open_perm_mode(self, pane_id):
        return _claude._open_perm_mode(self, pane_id)

    def refresh_claude_usage(self):
        """사용량 배지·esc 동선 «사용량» — `:claude-usage` 와 같은 길(pytmux-884 §13 Q2)."""
        return _claude.refresh_usage(self)

    def open_namesync(self):
        namesync.open_namesync(self)

    def open_prompt_history(self, pane_id=None):
        prompthistory.open_prompt_history(self, pane_id)

    def request_claude_sessions(self):
        resume.request_claude_sessions(self)

    # ---- 탐색 · Perforce ----
    def request_mdir_list(self, path=None):
        mdir.request_mdir_list(self, path)

    def request_mdir_op(self, **kw):
        mdir.request_mdir_op(self, **kw)

    def request_mdir_view(self, path):
        mdir.request_mdir_view(self, path)

    def request_mdir_arc(self, path):
        mdir.request_mdir_arc(self, path)

    def request_nc_list(self, path=None):
        ncd.request_nc_list(self, path)

    def request_nc_find(self, query, root=None):
        ncd.request_nc_find(self, query, root)

    def request_p4_changes(self, count=p4changes._DEFAULT_COUNT):
        p4changes.request_p4_changes(self, count)

    def request_p4_describe(self, change):
        p4changes.request_p4_describe(self, change)

    # (REC 정보 판 `show_capture_info` 는 pytmux-930 에서 출력 캡처와 함께 걷었다.)
