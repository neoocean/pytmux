"""p4-show-submitted-changelists 화면 — submitted 목록(풀스크린) + 상세 팝업.

ncd 의 `render_line` 기반 단일 위젯 패턴을 따른다(ListView 대신) — ↑↓ 한 칸 이동은 바뀐
두 줄만 refresh 해 ssh 원격에서도 빠르고 위젯 레이아웃 비용이 없다. 와이드 문자(한글
설명)도 `adjust_cell_length` 로 셀 기준 정확히 패딩한다.

화면 2층(코어 screen_stack):
  * ChangesScreen — submitted CL 목록 풀스크린(이게 사용자가 보는 '탭'). Esc=닫기(종료).
  * DescribeScreen — Enter 시 그 위에 올라오는 상세 팝업. Esc=팝업만 닫고 목록으로.
Esc 는 늘 스택 최상단을 닫으므로, 팝업이 떠 있으면 팝업을, 없으면 목록을 닫는다 —
사용자 시나리오(팝업 Esc 닫기 / 탭 닫아 종료)와 정확히 일치한다.

이 모듈은 클라가 화면을 실제로 열 때만 import 된다(textual 의존)."""
from __future__ import annotations

from rich.segment import Segment
from rich.style import Style
from textual import events
from textual.app import ComposeResult
from textual.containers import Vertical
from textual.geometry import Region
from textual.strip import Strip
from textual.widget import Widget
from textual.screen import ModalScreen

from pytmuxlib import i18n

# 퍼포스 풍 팔레트: 진한 슬레이트 패널·시안 선택 막대(NCD 와 같은 결, 색만 다르게).
_BG = Style(color="#d6d6d6", bgcolor="#1c2230")
_SEL = Style(color="#000000", bgcolor="#00aaaa", bold=True)
_SEL_BLUR = Style(color="#ffffff", bgcolor="#2a6a6a")
_DIM = Style(color="#8a93a6", bgcolor="#1c2230")
_CHANGE = Style(color="#ffd866", bgcolor="#1c2230", bold=True)         # CL 번호 강조(비선택)

# 탭 폭 — 패널 단말의 기본 탭 정지(8칸)와 같다. `p4 describe` 를 패널에서 직접 쳤을 때의
# 들여쓰기가 이 팝업에서도 같게 보인다.
_TAB_WIDTH = 8


def _untab(text: str) -> str:
    """한 줄의 탭을 **칸 기준**으로 공백으로 편다(35-p4-describe 결함 · 2026-12-08).

    `p4 describe` 는 설명 줄마다 탭을 앞에 붙인다. 그 탭이 그대로 `Segment` 에 실리면
    앱의 제어문자 무력화 필터(`clientutil.install_control_char_filter` · 검수 2026-09-04)가
    그것을 같은 폭의 기호 `␉` 로 바꿔 줄마다 `␉` 가 찍혔다. 필터는 보안 장치라 약하게
    하지 않는다 — 정당한 탭은 **그리기 전에 여기서** 편다.

    `str.expandtabs` 는 글자 수로 세서 한글(2칸) 뒤의 탭 정지가 어긋난다 — 그리는 쪽과
    같은 `cell_len` 으로 센다."""
    if not text or "\t" not in text:
        return text
    from rich.cells import cell_len
    parts = text.split("\t")
    out = [parts[0]]
    col = cell_len(parts[0])
    for part in parts[1:]:
        pad = _TAB_WIDTH - col % _TAB_WIDTH
        out.append(" " * pad)
        out.append(part)
        col += pad + cell_len(part)
    return "".join(out)


class _ChangesView(Widget):
    """submitted CL 목록을 한 줄 단위로 그리는 뷰(스크롤·커서 자체 관리). 행 형식:
    `@<CL>  <날짜시간>  <user>  <설명 첫 줄>`. ↑↓ 이동·Enter 상세·Esc 닫기."""
    can_focus = True

    def __init__(self, rows, empty_msg: str = ""):
        super().__init__(id="p4clview")
        self._rows = list(rows or [])
        self._empty = empty_msg
        self._sel = 0
        self._top = 0

    def on_mount(self):
        self.focus()

    def on_resize(self, event):
        self._clamp_view()
        self.refresh()

    # ---- 렌더 ----
    def _row_parts(self, row: dict):
        """행을 (head, mid, desc) 3토막으로 — head=`  @<CL> `(노랑 강조 대상),
        mid=`<날짜>  <user> `(ASCII 고정폭), desc=설명 첫 줄. **desc 를 따로 떼는 게
        핵심**: render_line 이 desc 를 독립 세그먼트로 그려야 한다. 한 세그먼트에
        ASCII(날짜·user)와 CJK(한글 설명)를 섞으면, save_screenshot 의 SVG export 가
        CJK 를 1셀로 과소계산해(textLength) 그 <text> 전체를 압축 → ASCII 접두부까지
        줄어들어 설명 좌측 시작점이 행마다 어긋난다(설명 한글량에 비례). desc 앞을
        ASCII 전용 세그먼트로만 두면 그 폭이 정확히 계산돼 desc 좌측이 모든 행에서
        같은 열에 선다(실 터미널은 본래 정렬됨 — 이건 SVG 정렬 교정)."""
        # 규칙은 `server.row_parts` 한 벌이다(GUI 판도 같은 함수 — pytmux-613).
        from .server import row_parts
        head, mid, desc = row_parts(row)
        return head, mid, _untab(desc)            # 설명의 탭도 ␉ 가 되지 않게 편다

    def render_line(self, y: int) -> Strip:
        width = self.size.width
        if not self._rows:
            # 빈 상태(또는 오류) 안내를 첫 줄에 표시.
            if y == 0 and self._empty:
                return Strip([Segment("  " + self._empty, _DIM)]
                            ).adjust_cell_length(width, _BG)
            return Strip.blank(width, _BG)
        i = self._top + y
        if not (0 <= i < len(self._rows)):
            return Strip.blank(width, _BG)
        row = self._rows[i]
        head, mid, desc = self._row_parts(row)
        if i == self._sel:
            # 선택 행도 동일 스타일 3세그먼트로(desc 분리 유지 — SVG 정렬).
            style = _SEL if self.has_focus else _SEL_BLUR
            return Strip([Segment(head, style), Segment(mid, style),
                          Segment(desc, style)]).adjust_cell_length(width, style)
        # 비선택 행: CL 번호만 노랑(_CHANGE), 날짜·user·desc 는 기본색.
        return Strip([Segment(head, _CHANGE), Segment(mid, _BG),
                      Segment(desc, _BG)]).adjust_cell_length(width, _BG)

    # ---- 커서·스크롤(빠른 부분 갱신, ncd 와 동일) ----
    def _cur(self) -> str | None:
        if 0 <= self._sel < len(self._rows):
            return self._rows[self._sel].get("change") or None
        return None

    def _clamp_view(self):
        n = len(self._rows)
        if n == 0:
            self._sel = self._top = 0
            return
        self._sel = max(0, min(n - 1, self._sel))
        h = self.size.height
        if h <= 0:
            return
        if self._sel < self._top:
            self._top = self._sel
        elif self._sel >= self._top + h:
            self._top = self._sel - h + 1
        self._top = max(0, min(self._top, max(0, n - h)))

    def _move(self, new: int):
        n = len(self._rows)
        if not n:
            return
        new = max(0, min(n - 1, new))
        if new == self._sel:
            return
        old = self._sel
        self._sel = new
        h = self.size.height or 1
        old_top = self._top
        if new < self._top:
            self._top = new
        elif new >= self._top + h:
            self._top = new - h + 1
        if self._top != old_top:
            self.refresh()
        else:                                       # 선택만 이동 → 두 줄만(ssh 최소)
            w = self.size.width
            self.refresh(Region(0, old - self._top, w, 1))
            self.refresh(Region(0, new - self._top, w, 1))

    # ---- 키 ----
    async def on_key(self, event: events.Key):
        k = event.key
        if k in ("escape", "q"):
            event.stop()
            self.screen.dismiss(None)               # 탭 닫기 = 플러그인 종료
            return
        if k == "enter":
            event.stop()
            cur = self._cur()
            if cur is not None:
                self.app.request_p4_describe(cur)   # 상세 팝업(스택 위)
        elif k == "up":
            event.stop(); self._move(self._sel - 1)
        elif k == "down":
            event.stop(); self._move(self._sel + 1)
        elif k in ("home", "end", "pageup", "pagedown"):
            event.stop()
            page = max(1, (self.size.height or 10) - 1)
            if k == "home":
                self._move(0)
            elif k == "end":
                self._move(len(self._rows) - 1)
            elif k == "pageup":
                self._move(self._sel - page)
            else:
                self._move(self._sel + page)

    def on_click(self, event: events.Click):
        i = self._top + event.y
        if 0 <= i < len(self._rows):
            event.stop()
            self._move(i)


class ChangesScreen(ModalScreen):
    """submitted CL 목록 풀스크린. 이게 사용자가 여닫는 '탭'이다(Esc 로 종료)."""
    CSS = """
    ChangesScreen { align: center middle; }
    #p4clbox { width: 96%; height: 92%; padding: 0 1;
               background: #1c2230; color: #d6d6d6;
               border: round #00aaaa;
               border-title-color: #ffffff; border-title-background: #1c2230;
               border-subtitle-color: #6fdcdc; border-subtitle-background: #1c2230; }
    #p4clview { height: 1fr; width: 1fr; }
    """

    def __init__(self, rows, info=None, err=None):
        super().__init__()
        self._rows = list(rows or [])
        self._info = info or {}
        self._err = err
        empty = (i18n.t("p4cl.error", err=err) if err
                 else i18n.t("p4cl.empty"))
        self._view = _ChangesView(self._rows, empty_msg=empty)

    def compose(self) -> ComposeResult:
        with Vertical(id="p4clbox"):
            yield self._view

    def on_mount(self):
        box = self.query_one("#p4clbox", Vertical)
        port = self._info.get("port", "")
        box.border_title = (i18n.t("p4cl.title_port", port=port) if port
                            else i18n.t("p4cl.title"))
        sub = i18n.t("p4cl.nav")
        if self._err and self._rows:
            sub = i18n.t("p4cl.error", err=self._err) + "   " + sub
        box.border_subtitle = sub


class _TextView(Widget):
    """describe 텍스트를 줄 단위로 스크롤하는 뷰(↑↓·PgUp/PgDn·Home/End·Esc)."""
    can_focus = True

    def __init__(self, lines):
        super().__init__(id="p4descview")
        self._lines = list(lines)
        self._top = 0

    def on_mount(self):
        self.focus()

    def set_lines(self, lines):
        # 탭은 여기서 편다 — 남겨 두면 제어문자 필터가 줄마다 ␉ 로 그린다(`_untab`).
        self._lines = [_untab(ln) for ln in lines] or [i18n.t("p4cl.no_detail")]
        self._top = 0
        self.refresh()

    def render_line(self, y: int) -> Strip:
        width = self.size.width
        i = self._top + y
        if not (0 <= i < len(self._lines)):
            return Strip.blank(width, _BG)
        return Strip([Segment(self._lines[i], _BG)]).adjust_cell_length(width, _BG)

    def _scroll(self, delta: int):
        h = self.size.height or 1
        maxtop = max(0, len(self._lines) - h)
        new = max(0, min(maxtop, self._top + delta))
        if new != self._top:
            self._top = new
            self.refresh()

    def on_key(self, event: events.Key):
        k = event.key
        if k == "escape":
            event.stop()
            self.screen.dismiss(None)               # 팝업만 닫고 목록으로
            return
        h = self.size.height or 10
        if k == "up":
            event.stop(); self._scroll(-1)
        elif k == "down":
            event.stop(); self._scroll(1)
        elif k == "pageup":
            event.stop(); self._scroll(-(h - 1))
        elif k == "pagedown":
            event.stop(); self._scroll(h - 1)
        elif k == "home":
            event.stop(); self._top = 0; self.refresh()
        elif k == "end":
            event.stop(); self._scroll(len(self._lines))


class DescribeScreen(ModalScreen):
    """단일 CL 의 `p4 describe` 상세 팝업(목록 위에 중앙 모달). Esc 로 닫는다."""
    CSS = """
    DescribeScreen { align: center middle; }
    #p4descbox { width: 86%; height: 84%; padding: 0 1;
                 background: #1c2230; color: #d6d6d6;
                 border: double #ffd866;
                 border-title-color: #ffd866; border-title-background: #1c2230;
                 border-subtitle-color: #6fdcdc; border-subtitle-background: #1c2230; }
    #p4descview { height: 1fr; width: 1fr; }
    """

    # 구역 사이에 긋는 선. 폭은 화면이 넘치지 않을 만큼만 — `_TextView` 가 줄을
    # 자르지 않으므로 길면 가로로 밀린다. 정본의 다른 판들이 쓰는 것과 같은 글자다.
    _DIVIDER = "─" * 60

    def __init__(self, change: str):
        super().__init__()
        self._change = str(change)
        self._view = _TextView([i18n.t("p4cl.loading")])

    def compose(self) -> ComposeResult:
        with Vertical(id="p4descbox"):
            yield self._view

    def on_mount(self):
        box = self.query_one("#p4descbox", Vertical)
        box.border_title = f"@{self._change}"
        box.border_subtitle = i18n.t("p4cl.detail_nav")

    def fill(self, text, err):
        """서버 응답을 채운다 — 오류면 오류문구, 아니면 줄 단위 텍스트.

        §10-21ⓛ2: 설명과 파일 목록 **사이에 선**을 긋는다. 경계를 아는 쪽은 서버측
        플러그인이므로 나누는 것은 그쪽 함수(`describe_sections`)가 하고, 여기서는
        구역 사이에 선문자 줄 하나를 끼운다 — GUI 는 같은 자리를 **실제 선**으로 긋는다
        (테두리에서 이미 그렇게 갈라 그리는 것과 같은 결이다)."""
        if err:
            self._view.set_lines([i18n.t("p4cl.error", err=err)])
            return
        from .server import describe_sections
        parts = describe_sections(text or "")
        if not parts:
            self._view.set_lines([i18n.t("p4cl.no_detail")])
            return
        lines = []
        for i, part in enumerate(parts):
            if i:
                lines.append(self._DIVIDER)
            lines.extend(part.splitlines())
        self._view.set_lines(lines or [i18n.t("p4cl.no_detail")])
