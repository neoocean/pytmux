"""IME 배지의 **자리 규칙 + 런 생성기** — UI 무의존(rich/textual 을 안 읽는다).

# 왜 여기인가

시계(08-02e)·달력(08-02b)·한도(08-02f)가 낸 길이다. 다만 이 배지는 부류가 하나 더
있다 — **입력기 상태는 OS 가 클라 창에만 알려 준다**(설계 §1.2 의 ⑤ · Tier D). 서버는
"지금 한글 모드인가"를 스스로 알 수 없다.

그래서 갈래를 나눈다:

- **사실**(한/영)은 클라만 안다 → 클라가 `client_fact` 로 올려 보낸다.
- **그릴지·어디에·무슨 색으로**는 플러그인이 정한다 → 이 모듈 한 벌.

설계 §4.4 가 적은 그대로다: *"클라가 사실만 서버에 보고하고, 배지를 그릴지 말지·
어떻게는 플러그인이 Tier B 로 정한다. 그러면 로직은 여전히 한 벌이다."*

# 자리 규칙이 왜 이렇게 생겼나

배지는 **커서가 있는 줄**의 활성 패널 오른쪽 끝에 붙는다(2026-06-11 우상단 고정 →
커서 줄 · 2026-06-16 화면 우측 → **활성 패널** 우측). 근거는 두 가지다: 조합(preedit)이
보이는 커서 줄과 같은 높이라 시선을 안 옮겨도 한/영이 보이고, 좌우 분할에서 활성
패널이 화면 왼쪽 절반일 때 배지가 비활성 패널 위에 뜨는 혼동이 없다.

⚠ **2026-08-02i 이전에는 네이티브 클라가 이 규칙을 안 따랐다** — 손으로 옮긴 판이
**활성 패널 우상단 고정**이었고(`proto::session::draw_ime_badge`), 그 자리 주석은
"정본과 같은 자리"라고 적고 있었지만 커서가 첫 줄에 있을 때만 같았다. 두 벌은 갈린다 —
이 모듈이 그 두 벌을 없앤다(자리 통일은 **사용자 결정**: 정본 규칙으로).
"""
from __future__ import annotations

from pytmuxlib.cellwidth import char_cells

# 배지 두 상태의 의미 색. 한글은 강조(success), 영문은 기본 강조색(primary).
# 글자색은 리터럴 `black` 이다 — 강조색 바탕 위에서 읽히기만 하면 되는 자리라
# 테마가 아니라 모양의 일부다(달력 '오늘'과 같은 판단).
_THEME = {"한": "success", "EN": "primary",
          # 한/영 자동 전환 피드백(pytmux-868 · §9.3) — 교정·되돌림은 경고색(입력이 고쳐 쓰였다),
          # 제안은 강조색. 낱말 = `autoswitch.FEEDBACK_LABELS`.
          "EN→한": "warning", "한→EN": "warning", "↶": "warning",
          "한?": "accent", "EN?": "accent"}

# 탭 닫기 `[x]` 와 같은 행일 때 오른쪽으로 비켜 줄 칸 수([x] 가 배지 뒤에 그려진다).
RESERVE_FOR_TAB_CLOSE = 4


def badge_text(label: str) -> str:
    """배지에 실제로 적히는 글자. 캔버스든 판이든 **같은 문구**여야 한다(pytmux-14)."""
    return "[" + label + "]"


def badge_theme(label: str) -> str:
    """배지 바탕의 **의미 색 이름**. 값이 아니라 이름이 옮겨 다닌다(설계 §10).

    ⚠ 여기 없는 이름을 쓰면 그 클라가 색을 못 풀어 **배지가 통째로 안 보인다**
    (pytmux-16: `primary` 가 네이티브 표에 없어 `[EN]` 이 검은 글자만 남았다)."""
    return _THEME.get(label, "primary")


def text_width(s: str) -> int:
    """표시 폭(한글 등 와이드=2칸)."""
    return sum(char_cells(c) for c in s)


def badge_row(cursor_xy, last_row, pane_box, scroll=0):
    """배지를 그릴 **행**을 고른다 — 세 갈래(정본 `client_render` 의 규칙 그대로).

    1. 커서가 보이면 **그 행**.
    2. 안 보이지만 같은 활성 패널의 **직전 커서 행**을 알면 그 행 — Claude 가 '생각 중'
       커서를 숨기면 배지가 화면 맨 위로 튀던 것을 막는다(요청 2026-06-21).
    3. 둘 다 없으면 활성 패널의 **마지막 내용 행**(프롬프트가 있는 쪽), 그마저 없으면 0.

    `pane_box` = `(x, y, w, h)` 또는 None.

    `scroll` = 스크롤백을 올려 본 행 수(pytmux-1017). 그때는 커서가 안 실려 2·3 갈래로 오는데,
    그 행은 라이브 화면 기준이라 보기에서는 `scroll` 만큼 아래에 있다. 패널 아래로 나가면
    **None**(안 그린다) — 종전에는 스크롤백의 무관한 줄 끝에 떠 있었다.
    """
    if cursor_xy is not None:
        return cursor_xy[1]
    if last_row is not None:
        row = last_row
    elif pane_box:
        row = pane_box[1] + pane_box[3] - 1
    else:
        return 0
    if scroll > 0:
        row += scroll
        if pane_box and row > pane_box[1] + pane_box[3] - 1:
            return None
    return row


def badge_span(label, right_edge, reserve_right):
    """배지가 차지할 `(x0, x_end_exclusive)` — 폭이 모자라면 None.

    `right_edge` 는 **exclusive** 한 오른쪽 경계(활성 패널의 우측)다."""
    text = badge_text(label)
    x_end = right_edge - reserve_right
    x0 = x_end - text_width(text)
    if x0 < 0:
        return None
    return (x0, x_end)


def ime_cells(label, row, right_edge, reserve_right=0):
    """`(runs, span)` — 배지 런 하나와 그 칸 범위(없으면 `([], None)`).

    자리는 **창 절대 좌표**다. 색은 `theme` 에 **의미 이름**만 싣고 각 클라가 자기
    테마에서 푼다(서버가 hex 를 실으면 서버가 UI 를 알게 된다 — 설계 §10 위험표).
    """
    if not label or row < 0:
        return [], None
    span = badge_span(label, right_edge, reserve_right)
    if span is None:
        return [], None
    run = {"x": span[0], "y": row, "text": badge_text(label),
           "style": {"f": "black", "bo": 1},
           "theme": {"b": badge_theme(label)}}
    return [run], span
