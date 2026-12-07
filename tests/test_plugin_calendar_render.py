"""calendar 플러그인 render.py(달력 오버레이) 회귀 — 완전 격리 후 가드.

`draw_calendar_overlay` 는 앱 상태 비의존 순수 함수라 앱·소켓 없이 직접 호출해 셀
그리드 출력을 단언한다. clientrender.py 에서 plugins/calendar/render.py 로 옮긴 뒤
(완전한 delete-to-disable) 화면 출력이 불변임을 고정한다.
"""
from datetime import datetime

import harness  # noqa: F401  (경로 설정)
from rich.style import Style

from pytmuxlib.overlays.calendar.render import draw_calendar_overlay


def _grid(w, h):
    """(char, style) 셀 h×w 그리드를 공백으로 초기화."""
    base = Style()
    return [[(" ", base) for _ in range(w)] for _ in range(h)]


def _text_rows(cells):
    """셀 그리드를 글자만 뽑아 행 문자열 리스트로(스타일 무시, 배치 검증용)."""
    return ["".join(c[0] for c in row) for row in cells]


def _theme(name):
    """의미 색 이름 → 실제 색. 정본은 `theme_color(app, name)` 로 사용자 테마에서
    푸는데, 여기서는 테스트 결정성을 위해 고정 표를 쓴다(색의 권위가 **클라 쪽**에
    있다는 계약 자체가 이 인자로 표현된다)."""
    return {"success": "green", "foreground": "white", "accent": "blue"}.get(name)


async def test_calendar_overlay_grid_has_title_and_today_highlight():
    now = datetime(2026, 6, 6)        # 2026-06, 오늘=6일
    panes = [{"id": 1, "x": 0, "y": 0, "w": 30, "h": 12}]
    cells = _grid(30, 12)
    draw_calendar_overlay(cells, panes, {1}, 30, 12, _theme, now=now)
    joined = "".join(_text_rows(cells))
    assert "2026-06" in joined                      # 제목
    assert "Mo" in joined and "Su" in joined        # 요일 헤더
    # 오늘(6일)은 today 스타일(bgcolor=green)로 칠해진 셀이 있어야 한다
    today_cells = [c for row in cells for c in row
                   if c[0] == "6" and c[1].bgcolor is not None]
    assert today_cells, "오늘 날짜 강조 셀 없음"
    # calendar_panes 비면 무동작
    cells2 = _grid(30, 12)
    draw_calendar_overlay(cells2, panes, set(), 30, 12, _theme, now=now)
    assert all(c[0] == " " for row in cells2 for c in row)


async def test_calendar_overlay_big_font_tier_on_huge_pane():
    """큰 달력의 날짜 글자도 **두 단**으로 커진다(요청 2026-07-26).

    아주 넓은 화면이면 한 칸 높이 픽셀의 전각 블록(5행·글자 6칸)으로, 그만큼은 아니면
    종전 반칸 폰트(3행·글자 3칸)로 그린다. 오라클은 글자 자체 — 전각 단에서는 반칸
    글자(`▀`/`▄`)가 하나도 없어야 하고, 중간 단에서는 반칸 글자가 나와야 한다."""
    now = datetime(2026, 7, 26)          # 2026-07, 오늘=26일

    def draw(w, h):
        cells = _grid(w, h)
        draw_calendar_overlay(cells, [{"id": 1, "x": 0, "y": 0, "w": w, "h": h}],
                              {1}, w, h, _theme, now=now)
        return "".join(_text_rows(cells))

    huge = draw(140, 46)
    assert "2026-07" in huge
    assert "█" in huge and "▀" not in huge and "▄" not in huge, "전각 블록 단이어야"
    mid = draw(80, 30)
    assert "2026-07" in mid
    assert "▀" in mid, "그보다 좁으면 종전 반칸 폰트 단"


async def test_calendar_overlay_small_pane_falls_back_to_date_string():
    now = datetime(2026, 6, 6)
    panes = [{"id": 1, "x": 0, "y": 0, "w": 12, "h": 3}]
    cells = _grid(12, 3)
    draw_calendar_overlay(cells, panes, {1}, 12, 3, _theme, now=now)
    assert "2026-06-06" in "".join(_text_rows(cells))


async def test_calendar_overlay_month_offset_shifts_title_and_drops_today():
    """offsets 로 표시 월을 옮긴다 — -1=지난달(2026-05), +1=다음달(2026-07), 연 경계
    -6=2025-12. 오프셋 달엔 '오늘' 강조가 없다(그 달엔 오늘이 없으므로)."""
    now = datetime(2026, 6, 6)        # 2026-06, 오늘=6일
    panes = [{"id": 1, "x": 0, "y": 0, "w": 30, "h": 12}]

    def render(off):
        cells = _grid(30, 12)
        draw_calendar_overlay(cells, panes, {1}, 30, 12, _theme,
                              now=now, offsets={1: off})
        return cells

    # 지난달/다음달 제목
    assert "2026-05" in "".join(_text_rows(render(-1)))
    assert "2026-07" in "".join(_text_rows(render(1)))
    # 해를 넘어가는 큰 오프셋(연 경계)
    assert "2025-12" in "".join(_text_rows(render(-6)))
    assert "2027-06" in "".join(_text_rows(render(12)))
    # 오프셋 달엔 today 강조(bgcolor) 셀이 없다
    nxt = render(1)
    assert not [c for row in nxt for c in row
                if c[1].bgcolor is not None and c[0] != " "], "넘긴 달에 오늘 강조 없음"
    # 이번 달(offset 0)은 여전히 오늘 강조가 있다
    cur = render(0)
    assert [c for row in cur for c in row
            if c[0] == "6" and c[1].bgcolor is not None], "이번 달 오늘 강조 유지"


async def test_calendar_overlay_records_nav_click_zones():
    """nav_zones 가 주어지면 제목 ‹/› 의 클릭 영역을 패널별로 기록한다 — 좌=이전 달
    (delta -1), 우=다음 달(delta +1). 기록된 행/열에 실제 화살표 글리프가 그려져 있다."""
    now = datetime(2026, 6, 6)
    panes = [{"id": 1, "x": 0, "y": 0, "w": 30, "h": 12}]
    cells = _grid(30, 12)
    zones = {}
    draw_calendar_overlay(cells, panes, {1}, 30, 12, _theme,
                          now=now, nav_zones=zones)
    assert 1 in zones and len(zones[1]) == 2
    assert sorted(d for (_, _, _, d) in zones[1]) == [-1, 1]
    for (x0, x1, y, delta) in zones[1]:
        glyph = "‹" if delta == -1 else "›"
        row = "".join(c[0] for c in cells[y])
        assert glyph in row[x0:x1], f"{glyph} not in click zone {x0}:{x1}@{y}"
    # 단순 날짜 폴백(작은 패널)엔 화살표가 없어 zone 도 기록되지 않는다
    small = {}
    draw_calendar_overlay(_grid(12, 3), [{"id": 1, "x": 0, "y": 0, "w": 12, "h": 3}],
                          {1}, 12, 3, _theme, now=now, nav_zones=small)
    assert small == {}, "작은 폴백엔 클릭존 없음"


async def test_calendar_overlay_key_home_returns_to_current_month():
    """요청 2026-06-22(감사+회귀가드): 달력 오버레이가 활성 패널에 떠 있을 때 Home
    (또는 '.')을 누르면 표시 월이 **이번 달(offset 0)** 로 복귀한다. ←/→ 는 이전/다음
    달. 기능은 이미 `_CalendarPlugin.client_overlay_key` 에 구현돼 있어(clientio.on_key
    가 ctrl+v·shift+esc 다음, 스크롤백/패스스루보다 **앞**에서 디스패치) 이를 고정하는
    가드 — 라이브에서 안 되면 이 디스패치 순서/활성 패널 매칭을 점검."""
    import importlib
    cal = importlib.import_module("pytmuxlib.overlays.calendar")

    class _Ev:
        def __init__(self, key, character=None):
            self.key = key
            self.character = character

    class _App:
        def __init__(self):
            self.calendar_panes = {1}
            self.calendar_offset = {1: -3}     # 3달 전을 보던 중
            self.layout = {"active": 1}
            self.composited = 0

        def _composite(self):
            self.composited += 1

    app = _App()
    # Home → 이번 달(0)로 복귀, 소비(True), 재합성 호출.
    assert cal.PLUGIN.client_overlay_key(app, _Ev("home")) is True
    assert app.calendar_offset[1] == 0, "Home 으로 이번 달 복귀"
    assert app.composited >= 1, "재합성(_composite) 호출"
    # '.' 문자도 동일하게 이번 달로.
    app.calendar_offset[1] = 5
    assert cal.PLUGIN.client_overlay_key(app, _Ev("x", ".")) is True
    assert app.calendar_offset[1] == 0
    # ←/→ 는 이전/다음 달(기존 동작 보존).
    cal.PLUGIN.client_overlay_key(app, _Ev("left"))
    assert app.calendar_offset[1] == -1
    cal.PLUGIN.client_overlay_key(app, _Ev("right"))
    assert app.calendar_offset[1] == 0
    # 활성 패널에 달력이 없으면 소비하지 않음(False) → 키가 셸로 흘러야.
    app.layout = {"active": 99}
    assert cal.PLUGIN.client_overlay_key(app, _Ev("home")) is False
    app.layout = {"active": 1}
    app.calendar_panes = set()
    assert cal.PLUGIN.client_overlay_key(app, _Ev("home")) is False


async def test_the_drawn_month_is_pinned_to_a_golden():
    """**그림 자체를 못박는다** — 자리 셈이 한 벌이 된 뒤로는(`cells.py`) 정본과
    네이티브 클라가 같은 런을 받으므로, 그림이 바뀌면 두 클라가 **함께** 바뀐다.
    그러면 "두 경로 대조" 오라클로는 아무것도 안 잡힌다(둘 다 같이 틀린다).

    그래서 여기서 재는 것은 대조가 아니라 **모양**이다: 한 자리 날짜의 앞 공백
    (오늘 강조가 두 칸이라야 하는 이유)·요일 칸 간격·제목 화살표까지 포함한 한 판."""
    now = datetime(2026, 8, 2)
    W, H = 34, 14
    cells = _grid(W, H)
    draw_calendar_overlay(cells, [{"id": 1, "x": 0, "y": 0, "w": W, "h": H}],
                          {1}, W, H, _theme, now=now)
    assert _text_rows(cells) == [
        "                                  ",
        "                                  ",
        "           ‹ 2026-08 ›            ",
        "                                  ",
        " Su   Mo   Tu   We   Th   Fr   Sa ",
        "                                  ",
        "                                1 ",
        "  2    3    4    5    6    7    8 ",
        "  9   10   11   12   13   14   15 ",
        " 16   17   18   19   20   21   22 ",
        " 23   24   25   26   27   28   29 ",
        " 30   31                          ",
        "                                  ",
        "                                  ",
    ], "\n".join(_text_rows(cells))
