"""자작 native Screen 백엔드 — 화면 상태 의미론(로드맵 #6).

docs/internal/NATIVE_SCREEN_DESIGN_2026-07-10.md 의 명세를 따른다. 이 모듈은
``model._ScrollbackScreen``/``_BCEScreen``(= pyte.Screen + _BCEMixin) 이 하던 화면
상태 의미론을 **pyte.Screen 없이** 재현한다. vtparse.VTTokenizer 가 요구하는 것과
동일한 메서드명·시그니처·의미를 노출하므로, 파서 교체 없이 그대로 붙는다.

M1 범위(설계 §2): Char/Cursor/buffer/dirty 모델 + draw(wide/autowrap 지연)·커서 이동·
cr/lf/index/reverse_index/backspace/tab·erase_*(BCE)·select_graphic_rendition·
set_mode/reset_mode·save/restore_cursor·set/clear_tab_stop·shift_in/out·reset·bell·
set_title/set_icon_name. M2/M3 메서드(insert/delete_*·set_margins·scroll_up/down·
history/alignment_display)도 pyte 동작에 맞춰 함께 구현해 등가 오라클을 코퍼스 전체에서
green 으로 유지한다(스텁이 아니라 실동작 — 설계 §2 "스텁이라도 맞으면 포함").

**M4b(2026-07-18) pyte 완전 은퇴**: SGR 색/속성 룩업 테이블(graphics)·charset 매핑
(charsets)·모드 상수(modes)·wcwidth·CSI 디스패치 테이블을 자작 인라인 모듈
``vtconst`` 로 옮겨 pyte import 를 걷어냈다. 값은 구 pyte 상수와 **바이트 동일**하며
(vtconst 상단 참조), 골든해시(vt_render_golden.json)가 렌더 동일성을 상시 회귀한다.
"""
from __future__ import annotations

import copy
import re
import time
import unicodedata
from collections import defaultdict, deque
from typing import NamedTuple, Optional

# 색/모드/charset 룩업 테이블·wcwidth 는 자작 인라인 모듈(vtconst)에서 가져온다
# (M4b: pyte 완전 은퇴). cs/g/mo 는 한 상수 네임스페이스(vtconst)를 세 갈래로 별칭한
# 것뿐 — charsets/graphics/modes 심볼은 vtconst 안에서 이름 충돌 없이 공존한다.
from . import vtconst
cs = g = mo = vtconst
# 모듈 전역 폭 함수 — draw()/display() 가 호출 시점에 이 이름을 조회하므로, cellwidth
# 가 모호폭(EAW='A') 인지 버전으로 `nativescreen._wcwidth` 를 교체하면 즉시 반영된다.
_wcwidth = vtconst.wcwidth

from .protocol import HISTORY
# 군집 판정 한 벌 — 서버 격자와 두 클라가 **같은 함수**를 봐야 한다(pytmux-407 ⓐ).
# ⚠ `cellwidth` 는 이쪽을 모듈 최상위에서 import 하지 않는다(지연 import 라 순환이
#   안 난다 — `_patch_native_width` 안의 `from . import nativescreen`).
from .cellwidth import joins_previous as _joins
from .cellwidth import vs16_wide as _vs16_wide
from .cellwidth import widens as _widens

#: 인쇄 가능 ASCII 연속 구간 — `_draw_impl` 의 빠른 길(pytmux-781)이 줄 단위로 쓴다.
_ASCII_RUN = re.compile(r"[ -~]+")


class _CellsFor(dict):
    """한 속성(`Char`)으로 찍은 글자 셀 캐시 — 글자 → 셀. 없으면 만들어 담는다.

    `Char` 는 불변(NamedTuple)이라 같은 값의 셀을 여러 칸·여러 패널이 **같은 객체로**
    나눠 가져도 안전하다(셀을 고치는 길은 전부 `_replace` 로 새 셀을 만든다)."""

    __slots__ = ("attrs",)

    def __init__(self, attrs) -> None:
        super().__init__()
        self.attrs = attrs

    def __missing__(self, ch: str):
        global _CELL_COUNT
        if _CELL_COUNT >= _CELL_BUDGET:
            # 셀 총량 상한 — 펜이 그대로여도 펜마다 글자 종류가 늘면 여기서 걸린다.
            # 이 `_CellsFor` 는 캐시에서 빠지지만 지금 그리는 구간은 그대로 쓴다.
            _CELL_CACHE.clear()
            _CELL_COUNT = 0
        cell = self[ch] = self.attrs._replace(data=ch)
        _CELL_COUNT += 1
        return cell


#: 속성 → `_CellsFor`. 값으로 찾으므로 SGR 이 같은 속성을 새 객체로 다시 만들어도 맞는다.
#: 프로세스 하나에 한 벌이다(모든 패널이 나눠 쓴다). 상한은 둘이고, 넘으면 통째로 비운다.
#:
#: ★ 펜 상한 4096(pytmux-920). 종전 512 는 트루컬러 빌드 로그(W2 · 펜 약 515종)에서 1 MB 마다
#:   스무 번 넘게 통째로 비워져, 비울 때마다 글자 셀을 `_replace` 로 다시 만들었다. 4096 이면
#:   그 출력이 한 번도 안 넘친다(실측 수치는 pytmux-920 코멘트).
#: ★ 셀 총량 상한 `_CELL_BUDGET`. 펜 상한만 두면 펜마다 글자 종류가 늘 때 메모리가 펜 상한 ×
#:   글자 종류만큼 자란다(ASCII 만 들던 시절에도 4096 × 95 셀 ≈ 70 MB · CPython 3.13 · 셀
#:   `Char` 144 B). 그래서 셀 수도 센다: 65536 셀 × (144 B + dict 칸 약 35 B) ≈ 12 MB(ASCII ·
#:   tracemalloc 최고점 12.6 MB). 비ASCII 셀은 글자열(한 글자 str 약 76 B)을 하나 더 쥐어
#:   최악이 약 15 MB 다(아래 pytmux-894 ⓪ · tracemalloc 최고점 15.2 MB — 4096 펜 × 한글).
#:   트루컬러 W2 는 펜 514 · 셀 약 7200 개라 두 상한 어느 쪽에도 안 닿는다.
#: ★ `_draw_chars`(넓은 글자·비ASCII·IRM·DECAWM 꺼짐)도 이 캐시를 쓴다(pytmux-894 ⓪). 종전엔
#:   글자마다 `_replace` 로 새 셀을 만들어 한글 한 줄(35자)이 셀 70개 + 글자열 35개를 새로 쥐었다
#:   — 스크롤백 10만 행에서 행당 14.8 KB(ASCII 줄의 5.7배). 셀은 불변(NamedTuple · 고치는 길은
#:   전부 `_replace` 로 새 셀을 만들어 칸에 다시 넣는다 — `_attach_to_base` 도 그렇다)이라 같은
#:   값의 셀을 여러 칸이 나눠 쥐어도 한 칸을 고치는 일이 다른 칸에 번지지 않는다.
#: 정책이 «통째로 비우기» 인 까닭: 적중 길이 `dict.get` 하나로 남는다(LRU 는 적중마다
#:   `move_to_end` 를 더 낸다). 작업 집합이 상한보다 크면 어느 정책이든 거의 다 놓친다 —
#:   그때 비우기의 값은 상한 번 삽입마다 한 번의 해제라 상각 O(1) 이다(pytmux-920 실측 표).
_CELL_CACHE: dict = {}
_CELL_CACHE_MAX = 4096
_CELL_BUDGET = 65536
_CELL_COUNT = 0


def _cells_for(attrs) -> _CellsFor:
    global _CELL_COUNT
    cells = _CELL_CACHE.get(attrs)
    if cells is None:
        if len(_CELL_CACHE) >= _CELL_CACHE_MAX:
            _CELL_CACHE.clear()
            _CELL_COUNT = 0
        cells = _CELL_CACHE[attrs] = _CellsFor(attrs)
    return cells

#: SGR 결과 메모(pytmux-888) — ``(파라미터, 지금 펜, DECSCNM)`` → 새 펜. 색 있는 출력은 같은
#: 몇 가지 SGR 을 펜 몇 가지 위에 되풀이하므로 적중률이 높다(빌드 로그 실측: 색 처리량 ×1.3~1.5).
#: 값(``Char``)은 불변이라 패널끼리 나눠 가져도 안전하다. 상한을 넘으면 통째로 비운다.
#: 파라미터가 많은 SGR 은 담지 않는다(키가 커지기만 하고 되풀이되지 않는다 — 메모리 상한).
_SGR_CACHE: dict = {}
_SGR_CACHE_MAX = 4096
_SGR_KEY_MAX_PARAMS = 32

# 폭 축소 직후 autowrap 을 잠깐 끄는 전환 윈도우(model.WRAP_GUARD_SEC 와 동일값). 순환
# import 를 피하려 상수만 복제한다(값이 갈리면 안 됨 — 둘 다 0.4).
WRAP_GUARD_SEC = 0.4

_DEFAULT_MODE = frozenset((mo.DECAWM, mo.DECTCEM))


def _attaches_to_previous(char: str) -> bool:
    """폭 0 인 이 글자가 **앞 칸의 글자에 얹히나**(pytmux-407).

    # 왜 `unicodedata.combining()` 이 아닌가 (실측 2026-08-26)

    그 함수는 「결합 문자인가」가 아니라 **정규화 결합 «클래스»**(0~254)를 돌려준다.
    악센트(U+0301)는 230 이라 참으로 읽히지만 **변이 선택자**(U+FE0E·U+FE0F)와
    **ZWJ**(U+200D)는 클래스가 **0** 이다 — 앞 글자에 얹히는 글자인데도 거짓이 됐고,
    그래서 그 글자들이 아래 `else` 로 떨어져 **줄의 나머지를 통째로 버렸다**
    (`|A⚠️B| tail` → `|A⚠`).

    판정은 **범주**로 한다: `Mn`(비간격 표시) · `Me`(둘러싸는 표시) · `Cf`(서식 문자 —
    ZWJ·ZWNJ 가 여기다). 폭 0 이라는 사실은 부르는 쪽이 이미 봤다.

    ⛔ 폭 0 이라고 전부 얹지는 않는다 — 그 밖의 것(제어 문자 등)은 건너뛴다. 얹으면
    셀의 글이 화면에 없는 글자를 물고 다니고, 그것을 복사·검색이 그대로 집는다.

    ★ **한글 첫가끝의 중성·종성도 얹는다**(pytmux-905). U+1160–U+11FF 와 U+D7B0–U+D7FF
    는 폭 0 인데 범주가 `Lo`(글자)라 위 세 범주에 안 든다 — 그래서 조합형(NFD) `각`
    (U+1100 U+1161 U+11A8)이 `ᄀ` 만 남기고 나머지를 **버렸다**(macOS `ls` 의 파일명이 그
    꼴이다). 얹을 때 NFC 로 합치므로 현대 한글은 음절 한 글자(`각`)가 되고, NFC 로 안
    합쳐지는 옛한글은 자모째 한 셀에 든다. 클라의 재배치(`cellwidth.attaches` ·
    러스트 `compose::attaches`)는 이미 폭 0 이면 얹으므로 두 클라가 같은 칸을 본다.
    """
    o = ord(char)
    if 0x1160 <= o <= 0x11FF or 0xD7B0 <= o <= 0xD7FF:
        return True
    return unicodedata.category(char) in ("Mn", "Me", "Cf")


def _joins_previous_cell(screen, char: str) -> bool:
    """`char` 가 앞 셀의 군집에 이어지면 **거기 붙이고** 참을 돌려준다(pytmux-407 ⓐ).

    판정은 `cellwidth.joins_previous` 한 벌이다 — 클라도 같은 함수(러스트는 그 동형)로
    행을 다시 격자에 앉히므로, 여기서 따로 적으면 서버와 클라가 **다른 격자**를 갖는다.
    """
    found = screen._base_cell()
    if found is None:
        return False
    line, x = found
    if not _joins(line[x].data, char):
        return False
    return screen._attach_to_base(char, normalize=False)


class Char(NamedTuple):
    """pyte.screens.Char 와 동형인 셀 모델(필드·기본값 동일).

    render/serverio 가 읽는 속성 접근(data/fg/bg/bold/italics/underscore/
    strikethrough/reverse/blink)이 pyte 와 완전히 일치한다. 등가 오라클은 필드
    **값** 을 비교하므로 타입 정체성은 무관하다."""
    data: str
    fg: str = "default"
    bg: str = "default"
    bold: bool = False
    italics: bool = False
    underscore: bool = False
    strikethrough: bool = False
    reverse: bool = False
    blink: bool = False
    # pytmux-784: 밑줄 종류·밑줄 색·흐림. 와이어 키 uk/uc/di 로 나간다.
    # ul_kind: 0=기본(단일) 2=이중 3=물결 4=점선 5=파선 (underscore 가 켜졌을 때만 뜻이 있다).
    ul_kind: int = 0
    ul_color: str = "default"
    dim: bool = False
    # pytmux-783: OSC 8 하이퍼링크 주소(없으면 None). 와이어 키 `ln`. SGR 과 **독립**이다 —
    # SGR 0 이 지우지 않고(`select_graphic_rendition`), 소거 셀은 물려받지 않는다(`_erase_char`).
    link: Optional[str] = None


class Cursor:
    """화면 커서(pyte.screens.Cursor 와 동형: x,y,attrs,hidden)."""

    __slots__ = ("x", "y", "attrs", "hidden")

    def __init__(self, x: int, y: int, attrs: Char = Char(" ")) -> None:
        self.x = x
        self.y = y
        self.attrs = attrs
        self.hidden = False


class Margins(NamedTuple):
    """스크롤 영역 상/하 경계(0-based, 포함)."""
    top: int
    bottom: int


class Savepoint(NamedTuple):
    """DECSC(save_cursor)로 저장하는 커서 스냅샷(pyte 와 동형)."""
    cursor: Cursor
    g0_charset: str
    g1_charset: str
    charset: int
    origin: bool
    wrap: bool


class StaticDefaultDict(dict):
    """조회 시 삽입하지 않는 정적 기본값 dict(pyte.screens.StaticDefaultDict 와 동일).

    dict 서브클래스라 인스턴스 속성(예: 소프트랩 표시용 ``wrapped``)을 붙일 수 있다."""

    def __init__(self, default) -> None:
        super().__init__()
        self.default = default

    def __missing__(self, key):
        return self.default


class _NativeBase:
    """pyte.Screen + model._BCEMixin 의 화면 의미론을 pyte.Screen 없이 재현한 native
    화면 기반 클래스. 스크롤백(history)은 하위 :class:`NativeScrollbackScreen` 가 더한다.

    :class:`NativeScreen` = 대체 화면(alt, 스크롤백 없음, model._BCEScreen 대응).
    """

    def __init__(self, columns: int, lines: int) -> None:
        self.savepoints: list = []
        self.columns = columns
        self.lines = lines
        self.buffer = defaultdict(self._default_line)
        self.dirty: set = set()
        # 화면 전체 스크롤을 «다 dirty» 대신 «dirty 를 한 줄 민다» 로 적은 횟수(단조 증가 ·
        # pytmux-899 · `index`). render 의 행 캐시가 직전 render 이후 늘어난 만큼 캐시를
        # 밀어 읽는다 — 그 둘이 짝이라 한쪽만 고치면 낡은 행이 나간다.
        self.dirty_shift = 0
        # BCE draw/linefeed 소프트랩 태깅·폭축소 autowrap 가드 상태.
        self._drawing = False
        self._wrap_guard_until = 0.0
        # 이 화면이 **위로 스크롤한 줄 수**(단조 증가 — pytmux-793). 그림 배치가 이 값을
        # 앵커로 쓴다(kittygfx 모듈 docstring). 스크롤백 deque 의 길이는 maxlen 에서 멈추므로
        # 그 대신 쓸 수 없다.
        self.scrolled = 0
        # ED 2/3 을 패널에 알리는 훅(그림 배치를 지운다) — 안 꽂혀 있으면 무동작.
        self.on_erase_display = None
        # 글·지우기가 덮은 사각형을 알리는 훅 ``(절대 줄0, 절대 줄1, 열0, 열1)`` — 반열린 구간 ·
        # 절대 줄 = ``scrolled + y``(pytmux-793 후속: sixel 은 덮이면 지운다 — tmux
        # ``image_check_area``). ⛔ 패널은 **sixel 배치가 있을 때만** 꽂는다 — ``draw`` 는 출력의
        # 뜨거운 길이라 평소 비용은 속성 하나 읽기뿐이어야 한다.
        self.on_overwrite = None
        # 역스크롤(RI 가 영역 맨 윗줄에서 · SD)을 알리는 훅 ``(top, bottom, n)`` — 화면 줄.
        self.on_scroll_down = None
        # 카운터를 안 올리는 영역 안 위로 밀기(DL — 커서 줄 ~ 영역 바닥)를 알리는 훅
        # ``(top, bottom, n)`` — 화면 줄. IL 은 같은 범위의 역스크롤이라 ``on_scroll_down`` 을 탄다.
        self.on_scroll_up_region = None
        # **화면 전체가 아닌** 영역이 위로 한 줄 스크롤했음(LF·SU — 카운터는 이미 올랐다)을
        # 알리는 훅 ``(top, bottom, 1)`` — 영역 밖 줄은 안 움직였으니 그림 배치를 되돌려 세운다
        # (pytmux-793 후속 4회차 · kittygfx ``region_scroll_up``).
        self.on_region_scroll_up = None
        self.reset()
        self.mode = set(_DEFAULT_MODE)
        self.margins = None

    # ── 버퍼 팩토리 ──────────────────────────────────────────────────────────
    def _default_line(self) -> StaticDefaultDict:
        return StaticDefaultDict(self.default_char)

    @property
    def default_char(self) -> Char:
        reverse = mo.DECSCNM in self.mode
        return Char(data=" ", fg="default", bg="default", reverse=reverse)

    @property
    def display(self) -> list:
        """화면 각 행을 유니코드 문자열로. pyte.Screen.display 와 **바이트 동일** —
        wide 문자(폭 2)의 stub 셀(빈 data)을 건너뛰어 pyte 와 같은 열 정렬을 낸다.
        render() 만 태우던 M1 오라클이 안 잡았던 표면(비-render 소비자: serverpersist
        재시작 매니페스트·vtparse 테스트·nest DCS 가 `.display` 를 직접 읽는다). M4
        기본 native 전환의 선결로 pyte.Screen 읽기 표면을 완성한다."""
        def render(line):
            is_wide = False
            for x in range(self.columns):
                if is_wide:               # wide 문자의 stub 셀 skip
                    is_wide = False
                    continue
                char = line[x].data
                is_wide = (_wcwidth(char[0]) == 2 or _vs16_wide(char)) \
                    if char else False
                yield char
        return ["".join(render(self.buffer[y])) for y in range(self.lines)]

    def __repr__(self) -> str:
        return "{0}({1}, {2})".format(self.__class__.__name__,
                                      self.columns, self.lines)

    # ── 리셋/리사이즈 ────────────────────────────────────────────────────────
    def reset(self) -> None:
        self.dirty.update(range(self.lines))
        self.buffer.clear()
        self.margins = None
        self.mode = set(_DEFAULT_MODE)
        self.title = ""
        self.icon_name = ""
        self.charset = 0
        self.g0_charset = cs.LAT1_MAP
        self.g1_charset = cs.VT100_MAP
        self.tabstops = set(range(8, self.columns, 8))
        self.cursor = Cursor(0, 0)
        self.cursor_position()
        self.saved_columns = None

    def resize(self, lines=None, columns=None, *, wrap_guard=True) -> None:
        old_cols = self.columns
        lines = lines or self.lines
        columns = columns or self.columns
        if lines == self.lines and columns == self.columns:
            return
        self.dirty.update(range(lines))
        if lines < self.lines:
            # 행 축소는 **아래에서** 버린다(대개 빈 줄). 커서가 새 화면 밖으로 나갈
            # 때만, 나가는 만큼만 **위에서** 걷어 스크롤백으로 넘긴다(xterm/tmux 규칙).
            # ☠ 종전엔 줄어드는 수만큼 전부 위에서 delete_lines 로 걷어(그것도 스크롤백에
            # 안 넣고) 잘라, 커서가 위쪽에 있는 화면 — 셸 배너 직후처럼 아래가 다 빈
            # 화면 — 은 **내용이 통째로 사라졌다**(§10-21ⓙ3. 30행→26행이면 위 4줄 =
            # 배너 전부). 화면 모델을 pyte 에서 그대로 옮겨 온 자리이고 pyte 도 같다.
            # 커서를 같이 옮기는 것도 이 결함의 반쪽이다 — 종전엔 restore_cursor() 가
            # **옛 y** 를 되돌려 내용만 위로 가고 커서는 제자리였다(§10-21ⓨ: 프롬프트와
            # 이어 친 글자가 어긋난다. conhost 는 절대 주소로 그려 어긋남이 그대로 남는다).
            scroll_off = max(0, min(self.lines - lines,
                                    self.cursor.y - (lines - 1)))
            self.margins = None      # 아래 set_margins() 와 같은 값 — 먼저 푼다
            if scroll_off:
                self.scroll_up(scroll_off)   # 스크롤백을 든 화면은 여기서 밀어 넣는다
                self.cursor.y -= scroll_off
            for y in range(lines, self.lines):
                self.buffer.pop(y, None)     # 화면 밖 줄이 되살아나지 않게
        if columns < self.columns:
            for line in self.buffer.values():
                for x in range(columns, self.columns):
                    line.pop(x, None)
            for line in self.buffer.values():
                self._break_row_edge(line, columns)   # 뒤칸이 잘려 나간 앞칸(pytmux-495)
        self.lines, self.columns = lines, columns
        self.set_margins()
        # model._BCEMixin.resize: 폭 축소 시 autowrap 가드 + 탭스톱 재계산.
        # ★ wrap_guard=False 면 가드를 안 건다 — **자식이 아직 한 바이트도 안 보낸**
        #   화면이 그것이다(pytmux-418). 가드는 「옛 폭으로 그려진 것을 앱이 다시
        #   그린다」를 전제로 오버플로를 버리는데, 아무것도 안 그려진 화면에는 다시
        #   그릴 것이 없고 앱도 없다 — 그 자리에서 버리는 것은 **영구 손실**이다.
        if columns < old_cols and wrap_guard:
            self._wrap_guard_until = time.monotonic() + WRAP_GUARD_SEC
        self.tabstops = set(range(8, self.columns, 8))

    def set_margins(self, top=None, bottom=None) -> None:
        if (top is None or top == 0) and bottom is None:
            self.margins = None
            return
        margins = self.margins or Margins(0, self.lines - 1)
        if top is None:
            top = margins.top
        else:
            top = max(0, min(top - 1, self.lines - 1))
        if bottom is None:
            bottom = margins.bottom
        else:
            bottom = max(0, min(bottom - 1, self.lines - 1))
        if bottom - top >= 1:
            self.margins = Margins(top, bottom)
            self.cursor_position()

    # ── 모드 ────────────────────────────────────────────────────────────────
    def set_mode(self, *modes: int, **kwargs) -> None:
        mode_list = list(modes)
        if kwargs.get("private"):
            mode_list = [m << 5 for m in modes]
            if mo.DECSCNM in mode_list:
                self.dirty.update(range(self.lines))
        self.mode.update(mode_list)
        if mo.DECCOLM in mode_list:
            self.saved_columns = self.columns
            self.resize(columns=132)
            self.erase_in_display(2)
            self.cursor_position()
        if mo.DECOM in mode_list:
            self.cursor_position()
        if mo.DECSCNM in mode_list:
            for line in self.buffer.values():
                line.default = self.default_char
                for x in line:
                    line[x] = line[x]._replace(reverse=True)
            self.select_graphic_rendition(7)
        if mo.DECTCEM in mode_list:
            self.cursor.hidden = False

    def reset_mode(self, *modes: int, **kwargs) -> None:
        mode_list = list(modes)
        if kwargs.get("private"):
            mode_list = [m << 5 for m in modes]
            if mo.DECSCNM in mode_list:
                self.dirty.update(range(self.lines))
        self.mode.difference_update(mode_list)
        if mo.DECCOLM in mode_list:
            if self.columns == 132 and self.saved_columns is not None:
                self.resize(columns=self.saved_columns)
                self.saved_columns = None
            self.erase_in_display(2)
            self.cursor_position()
        if mo.DECOM in mode_list:
            self.cursor_position()
        if mo.DECSCNM in mode_list:
            for line in self.buffer.values():
                line.default = self.default_char
                for x in line:
                    line[x] = line[x]._replace(reverse=False)
            self.select_graphic_rendition(27)
        if mo.DECTCEM in mode_list:
            self.cursor.hidden = True

    # ── charset ─────────────────────────────────────────────────────────────
    def define_charset(self, code: str, mode: str) -> None:
        if code in cs.MAPS:
            if mode == "(":
                self.g0_charset = cs.MAPS[code]
            elif mode == ")":
                self.g1_charset = cs.MAPS[code]

    def shift_in(self) -> None:
        self.charset = 0

    def shift_out(self) -> None:
        self.charset = 1

    # ── 그리기 ──────────────────────────────────────────────────────────────
    def draw(self, data: str) -> None:
        # model._BCEMixin.draw: 폭 축소 전환 윈도우 동안 autowrap 을 꺼 cascade 대신
        # truncate. _drawing 은 linefeed 가 soft-wrap 을 구분하게 하는 플래그.
        self._drawing = True
        guard = (mo.DECAWM in self.mode
                 and time.monotonic() < self._wrap_guard_until)
        if guard:
            self.mode.discard(mo.DECAWM)
        hook = self.on_overwrite
        if hook is not None:
            x0, a0 = self.cursor.x, self.scrolled + self.cursor.y
        try:
            self._draw_impl(data)
        finally:
            if guard:
                self.mode.add(mo.DECAWM)
            self._drawing = False
        if hook is not None:
            self._report_drawn(hook, a0, x0, self.scrolled + self.cursor.y, self.cursor.x)

    def _report_drawn(self, hook, a0: int, x0: int, a1: int, x1: int) -> None:
        """``draw`` 한 번이 쓴 칸들(시작 커서 → 끝 커서 · 절대 줄)을 사각형 셋 이하로 알린다.
        줄을 넘겨 쓴 경우 첫 줄은 ``x0`` 부터 끝까지 · 가운데 줄은 통째 · 마지막 줄은 ``x1`` 앞까지."""
        cols = self.columns
        if a1 <= a0:
            lo, hi = min(x0, x1), max(x0, x1)
            if hi == lo:
                hi = lo + 1               # 끝 열에 멈춰 같은 칸을 덮어쓴 경우(DECAWM 꺼짐)
            hook(a0, a0 + 1, lo, min(hi, cols))
            return
        hook(a0, a0 + 1, x0, cols)
        if a1 - a0 > 1:
            hook(a0 + 1, a1, 0, cols)
        hook(a1, a1 + 1, 0, max(1, min(x1, cols)))

    def _base_cell(self):
        """커서 **바로 앞**의 밑글자 셀 — `(줄, x)`. 없으면 `None`.

        ⛔ `cursor.x - 1` 로는 부족하다: 넓은 글자는 뒤에 **연속 셀**(`data == ""`)을
        두므로 그 자리가 앞 셀이면 얹는 글자가 **연속 표식을 덮어쓴다**. 실측
        (2026-09-01)으로 `|🧑‍💻|` 의 ZWJ 가 그렇게 연속 셀에 앉아 있었다 — 화면에는
        안 보이지만 그 셀은 더 이상 「앞 글자의 뒤칸」이 아니고, 군집 판정
        (`cellwidth.joins_previous`)도 밑글자를 못 본다.

        줄 맨 앞이면 **앞 줄의 마지막 셀**을 본다(종전 결합 문자 갈래와 같은 규칙 —
        줄바꿈으로 갈린 군집도 한 덩어리다).
        """
        line, x = self.buffer[self.cursor.y], self.cursor.x
        if x == 0:
            if not self.cursor.y:
                return None
            line, x = self.buffer[self.cursor.y - 1], self.columns
        x -= 1
        # 연속 셀을 건너 밑글자까지 되짚는다(넓은 글자는 한 칸이지만 방어적으로 센다).
        while x > 0 and line[x].data == "":
            x -= 1
        return (line, x)

    def _attach_to_base(self, char: str, normalize: bool) -> bool:
        """`char` 를 앞 밑글자 셀에 얹는다 — 얹었으면 참(커서는 안 움직인다).

        ★ 단 하나 커서가 움직이는 경우: VS16 이 1칸 그림 글자를 **2칸으로 넓힐 때**
        (`cellwidth.widens` · pytmux-556). 그때는 뒤 칸을 연속 칸으로 바꾸고 커서를 한 칸
        더 민다 — 단말(WT·tmux 3.5)과 앱(Claude Code)이 그 글자를 2칸으로 세므로 격자도
        같게 선다. 넓힐 자리가 없으면(밑글자가 커서 바로 앞이 아니거나 줄 끝) **버린다**:
        1칸 셀에 VS16 을 두면 클라가 그 셀을 2칸으로 읽어 줄이 넘친다."""
        found = self._base_cell()
        if found is None:
            return False
        line, x = found
        last = line[x]
        if _widens(last.data, char):
            cx = self.cursor.x
            if not (line is self.buffer[self.cursor.y] and x == cx - 1
                    and cx < self.columns):
                return True                         # 넓힐 자리가 없다 — 버린다
            self._break_wide_pair(line, cx)
            line[x] = last._replace(data=last.data + char)
            line[cx] = last._replace(data="")
            self.cursor.x = cx + 1
            return True
        text = last.data + char
        if normalize:
            text = unicodedata.normalize("NFC", text)
        line[x] = last._replace(data=text)
        if line is not self.buffer[self.cursor.y]:
            # **앞 행**을 고쳤으니 그 행도 dirty 다(아래 dirty.add 는 현재 행만 찍는다).
            # 안 찍으면 render 의 행 캐시(dirty 행만 재직렬화)가 그 행을 옛 내용 그대로
            # 재사용해, 화면엔 빠진 채 남고 전체 재그리기 전까지 안 고쳐진다 —
            # dirty 퍼저가 잡았다.
            self.dirty.add(self.cursor.y - 1)
        return True

    def _draw_impl(self, data: str) -> None:
        data = data.translate(
            self.g1_charset if self.charset else self.g0_charset)
        # ★ 빠른 길(pytmux-781): 서버 처리량 0.5 MB/s 의 거의 전부가 아래 글자당 루프였다
        #   (cProfile — feed 시간의 ~90%). 출력 대부분인 **인쇄 가능 ASCII 연속 구간**은
        #   폭이 1 이고 앞 군집에 이어질 수 없으므로(`cellwidth.joins_previous` 세 갈래가
        #   전부 비ASCII) 줄 단위로 한 번에 쓴다. 자동 줄바꿈이 꺼졌거나 삽입 모드면
        #   글자당 길 그대로다. 등가는 `tests/test_native_ascii_fast_path.py` 가 잰다.
        if mo.DECAWM in self.mode and mo.IRM not in self.mode:
            if data.isascii() and data.isprintable():
                self._draw_ascii(data)
                return
            pos = 0
            for m in _ASCII_RUN.finditer(data):
                if m.start() > pos:
                    self._draw_chars(data[pos:m.start()])
                self._draw_ascii(m.group())
                pos = m.end()
            if pos < len(data):
                self._draw_chars(data[pos:])
            return
        self._draw_chars(data)

    def _draw_ascii(self, data: str) -> None:
        """인쇄 가능 ASCII 만 든 `data` 를 그린다 — `_draw_chars` 와 **같은 격자**를
        낸다(DECAWM 켜짐 · IRM 꺼짐일 때만 부른다).

        글자당 길과 같은 이유로 같다:
        - 폭 2 쌍 끊기는 **구간의 양 끝**만 본다. 안쪽 칸의 쌍은 끊겨도 곧바로 이 구간의
          글자로 덮이므로 결과가 같다.
        - 줄 끝에 닿으면 다음 글자를 쓰기 **직전에** 줄을 넘긴다(그 줄을 dirty 로 찍고
          CR+LF) — 글자당 길의 `cursor.x == columns` 갈래와 같은 순서다.
        """
        cell = _cells_for(self.cursor.attrs).__getitem__
        n = len(data)
        i = 0
        cols = self.columns
        while i < n:
            if self.cursor.x >= cols:
                self.dirty.add(self.cursor.y)
                self.carriage_return()
                self.linefeed()
            x0 = self.cursor.x
            take = min(cols - x0, n - i)
            line = self.buffer[self.cursor.y]
            self._break_wide_pair(line, x0)
            last = x0 + take - 1
            if last != x0:
                self._break_wide_pair(line, last)
            line.update(zip(range(x0, x0 + take), map(cell, data[i:i + take])))
            self.cursor.x = x0 + take
            i += take
        self.dirty.add(self.cursor.y)

    def _draw_chars(self, data: str) -> None:
        """글자당 그리기(넓은 글자·군집·결합 문자·IRM·DECAWM 꺼짐까지 다 다룬다)."""
        # 셀은 펜별 캐시에서 집는다(pytmux-894 ⓪ — `_CELL_CACHE` 머리말). 이 루프 안에서는
        # 펜(`cursor.attrs`)이 안 바뀌므로 한 번만 찾는다(캐시가 도중에 비워져도 이 dict 는 쓸 수 있다).
        cell = _cells_for(self.cursor.attrs).__getitem__
        for char in data:
            char_width = _wcwidth(char)
            # ★ **군집이 이어지면 앞 셀에 붙이고 칸을 안 쓴다**(pytmux-407 ⓐ · 사람이
            #   고른 규약 2026-09-01: 군집의 폭 = 밑글자의 폭 · tmux 3.4 와 같다).
            #   종전에는 폭 0 인 조각만 얹었고, 제 폭을 가진 조각(둘째 이모지 · 둘째
            #   지역 지시자 · 피부톤 수정자)은 **새 칸을 열었다** — 그래서 `👨‍👩‍👧` 가
            #   여섯 칸이었고 화면에는 이모지 셋이 떴다.
            #
            #   ⚠ 폭 판정보다 **먼저** 본다: 이 자리에서 잇지 않으면 아래 줄바꿈 검사가
            #     먼저 돌아 군집 한가운데서 줄이 넘어간다.
            if char_width > 0 and _joins_previous_cell(self, char):
                continue
            # ★ 남은 칸에 **폭만큼** 안 들어가면 넘긴다(pytmux-495). 종전엔 `x ==
            #   columns` 만 봐서, 마지막 한 칸에 폭 2 글자가 뒤칸 없이 앉았다 — 직렬화가
            #   그 글자를 그대로 실어 그 줄만 렌더 폭이 한 칸 넘쳤다. `columns - char_width`
            #   는 종전 값의 일반화다(폭 1 이면 columns-1, 폭 2 면 columns-2).
            if self.cursor.x == self.columns or (
                    char_width == 2 and self.cursor.x + 2 > self.columns):
                if mo.DECAWM in self.mode:
                    self.dirty.add(self.cursor.y)
                    self.carriage_return()
                    self.linefeed()
                elif char_width > 0:
                    self.cursor.x = max(0, self.columns - char_width)
            if mo.IRM in self.mode and char_width > 0:
                self.insert_characters(char_width)
            line = self.buffer[self.cursor.y]
            if char_width == 1:
                self._break_wide_pair(line, self.cursor.x)
                line[self.cursor.x] = cell(char)
            elif char_width == 2:
                self._break_wide_pair(line, self.cursor.x)
                self._break_wide_pair(line, self.cursor.x + 1)
                line[self.cursor.x] = cell(char)
                if self.cursor.x + 1 < self.columns:
                    line[self.cursor.x + 1] = cell("")
            elif char_width == 0 and _attaches_to_previous(char):
                # ⛔ `cursor.x - 1` 을 직접 잡지 않는다 — 넓은 글자 뒤의 **연속 셀**을
                #    덮어써 격자가 그 자리를 더는 「뒤칸」으로 못 읽는다(`_base_cell`).
                self._attach_to_base(char, normalize=True)
            else:
                # ⛔ **여기서 `break` 하면 그 줄의 나머지를 통째로 버린다**(pytmux-407).
                #    pyte 에서 물려받은 손인데, 실측(2026-08-26)으로 `|A⚠️B| tail` 이
                #    `|A⚠` 로 잘렸다 — 색이 아니라 **내용 손실**이다. 못 그리는 글자
                #    하나 때문에 뒤따르는 멀쩡한 글자를 버릴 이유가 없고, 실제 단말도
                #    그것을 **건너뛸 뿐** 스트림을 끊지 않는다.
                #
                # ⚠ 커서도 안 움직인다(`char_width > 0` 이 아니다) — 이 갈래로 오는 것은
                #    폭이 0 이거나 음수(못 찍는 글자)뿐이다.
                continue
            if char_width > 0:
                self.cursor.x = min(self.cursor.x + char_width, self.columns)
        self.dirty.add(self.cursor.y)

    # ── 기본 커서/개행 ──────────────────────────────────────────────────────
    def set_title(self, param: str) -> None:
        self.title = param

    def set_icon_name(self, param: str) -> None:
        self.icon_name = param

    def carriage_return(self) -> None:
        self.cursor.x = 0

    def index(self) -> None:
        top, bottom = self.margins or Margins(0, self.lines - 1)
        if self.cursor.y == bottom:
            d = self.dirty
            if top or bottom != self.lines - 1 or len(d) >= self.lines:
                d.update(range(self.lines))
            else:
                # 화면 전체가 한 줄 올라간다(pytmux-899): 줄 객체는 그대로 한 칸씩 위로 옮겨
                # 가므로 «다 다시 그려라» 가 아니라 **dirty 를 같이 민다** — 그리고
                # `dirty_shift` 를 올려 render 의 행 캐시가 같은 만큼 밀어 읽게 한다.
                # 그래서 `tail -f` 의 한 줄 스크롤이 행 50개가 아니라 «새 줄 수» 만큼만
                # 다시 직렬화된다. 이미 (거의) 다 dirty 면 종전대로 다 찍는다 — 폭주 중에는
                # 그 갈래라 비용이 종전과 같다(민 집합을 다시 짓는 것은 dirty 가 적을 때뿐).
                shifted = [y - 1 for y in d if y > 0]
                d.clear()
                d.update(shifted)
                d.add(bottom)
                self.dirty_shift += 1
            for y in range(top, bottom):
                self.buffer[y] = self.buffer[y + 1]
            self.buffer.pop(bottom, None)
            self.scrolled += 1
            if self.on_region_scroll_up is not None and (top or bottom != self.lines - 1):
                self.on_region_scroll_up(top, bottom, 1)
        else:
            self.cursor_down()

    def reverse_index(self) -> None:
        top, bottom = self.margins or Margins(0, self.lines - 1)
        if self.cursor.y == top:
            self.dirty.update(range(self.lines))
            for y in range(bottom, top, -1):
                self.buffer[y] = self.buffer[y - 1]
            self.buffer.pop(top, None)
            if self.on_scroll_down is not None:
                self.on_scroll_down(top, bottom, 1)
        else:
            self.cursor_up()

    def linefeed(self) -> None:
        # model._BCEMixin.linefeed: draw 중 개행이면 떠나는 줄을 soft-wrap 연속원으로
        # 태그(줄 객체는 스크롤백으로 밀려도 같은 참조라 태그가 따라간다).
        if self._drawing:
            try:
                self.buffer[self.cursor.y].wrapped = True
            except Exception:
                pass
        self.index()
        if mo.LNM in self.mode:
            self.carriage_return()

    def newline(self) -> None:
        """NEL(`ESC E`) — 한 줄 내리고 **열을 1 로** 되돌린다(LNM 과 무관).

        ⛔ 종전엔 `vtconst.ESCAPE["E"]` 가 `linefeed` 를 가리켰다 — 그래서 NEL 의
        CR 은 **LNM 이 켜져 있다는 우연**에 얹혀 있었다(pytmux-511). LNM 을 실기
        단말과 같은 기본값(reset)으로 되돌리면 그 우연이 사라져 NEL 이 조용히
        IND 로 격하되므로, 제 뜻을 제 메서드로 적는다."""
        self.index()
        self.carriage_return()

    def tab(self) -> None:
        for stop in sorted(self.tabstops):
            if self.cursor.x < stop:
                column = stop
                break
        else:
            column = self.columns - 1
        self.cursor.x = column

    def backspace(self) -> None:
        self.cursor_back()

    # ── 저장/복원 ────────────────────────────────────────────────────────────
    def save_cursor(self) -> None:
        self.savepoints.append(Savepoint(
            copy.copy(self.cursor), self.g0_charset, self.g1_charset,
            self.charset, mo.DECOM in self.mode, mo.DECAWM in self.mode))

    def restore_cursor(self) -> None:
        if self.savepoints:
            savepoint = self.savepoints.pop()
            self.g0_charset = savepoint.g0_charset
            self.g1_charset = savepoint.g1_charset
            self.charset = savepoint.charset
            if savepoint.origin:
                self.set_mode(mo.DECOM)
            if savepoint.wrap:
                self.set_mode(mo.DECAWM)
            self.cursor = savepoint.cursor
            self.ensure_hbounds()
            self.ensure_vbounds(use_margins=True)
        else:
            self.reset_mode(mo.DECOM)
            self.cursor_position()

    # ── 삽입/삭제(행) ───────────────────────────────────────────────────────
    def insert_lines(self, count=None) -> None:
        count = count or 1
        top, bottom = self.margins or Margins(0, self.lines - 1)
        if top <= self.cursor.y <= bottom:
            self.dirty.update(range(self.cursor.y, self.lines))
            for y in range(bottom, self.cursor.y - 1, -1):
                if y + count <= bottom and y in self.buffer:
                    self.buffer[y + count] = self.buffer[y]
                self.buffer.pop(y, None)
            if self.on_scroll_down is not None:      # 그림 배치도 함께 내린다(pytmux-793)
                self.on_scroll_down(self.cursor.y, bottom,
                                    min(count, bottom - self.cursor.y + 1))
            self.carriage_return()

    def delete_lines(self, count=None) -> None:
        count = count or 1
        top, bottom = self.margins or Margins(0, self.lines - 1)
        if top <= self.cursor.y <= bottom:
            self.dirty.update(range(self.cursor.y, self.lines))
            for y in range(self.cursor.y, bottom + 1):
                if y + count <= bottom and y + count in self.buffer:
                    self.buffer[y] = self.buffer.pop(y + count)
                else:
                    # ☠ 종전엔 여기가 **없었다**(pytmux-506): 끌어올릴 원본 행이
                    #    버퍼에 없으면 — `buffer` 는 희소 defaultdict 라 **한 번도
                    #    안 그린 줄은 키가 없다 — 아무것도 안 해서 `buffer[y]` 가
                    #    옛 내용 그대로 남았다. 「빈 줄로 덮는다」가 통째로 빠져
                    #    지운 줄이 화면에 잔상으로 남는다(폭 2 와 무관 · ASCII 로도
                    #    재현 · tmux 대조: `가나` + `ESC[1M` 은 빈 줄이다).
                    #    `insert_lines` 는 내림차순이라 대상 행을 먼저 pop 하고
                    #    지나가므로 같은 손이 없다.
                    self.buffer.pop(y, None)
            if self.on_scroll_up_region is not None:  # 그림 배치도 함께 올린다(pytmux-793)
                self.on_scroll_up_region(self.cursor.y, bottom,
                                         min(count, bottom - self.cursor.y + 1))
            self.carriage_return()

    # ── 삽입/삭제/소거(문자) ────────────────────────────────────────────────
    def insert_characters(self, count=None) -> None:
        self.dirty.add(self.cursor.y)
        count = count or 1
        line = self.buffer[self.cursor.y]
        # 삽입 지점을 **가로지르는** 폭 2 쌍만 끊는다(pytmux-506). 그 자리에서
        # **시작하는** 쌍은 통째로 밀려 살아남아야 한다 — tmux 실측.
        self._break_straddling_pair(line, self.cursor.x)
        for x in range(self.columns, self.cursor.x - 1, -1):
            if x + count < self.columns:
                line[x + count] = line[x]
            line.pop(x, None)
        self._break_row_edge(line)   # 화면 밖으로 뒤칸이 밀려난 앞칸
        # 그 줄 전체를 덮인 것으로 알린다(tmux 의 ICH 는 ``image_redraw_area(0, cy, sx, 1)`` —
        # 그 줄에 걸친 sixel 을 지운다 · kitty 배치는 훅이 안 건드린다 · pytmux-793).
        self._report_erased(self.cursor.y, self.cursor.y + 1, 0, self.columns)

    def delete_characters(self, count=None) -> None:
        self.dirty.add(self.cursor.y)
        count = count or 1
        line = self.buffer[self.cursor.y]
        # 이동 경계가 폭 2 쌍 한가운데면 반쪽만 남거나 가짜 뒤칸이 생긴다(pytmux-495).
        # ⛔ **가로지르는 쌍만** 끊는다(pytmux-506) — 경계에서 시작하는 쌍은 통째로
        #    당겨져 살아남는다. 종전엔 그것까지 공백으로 부숴 글자를 잃었다.
        self._break_straddling_pair(line, self.cursor.x)
        self._break_straddling_pair(line, self.cursor.x + count)
        for x in range(self.cursor.x, self.columns):
            if x + count < self.columns:
                line[x] = line.pop(x + count, self.default_char)
            else:
                line.pop(x, None)
        self._break_row_edge(line)   # 오른쪽이 비면서 뒤칸을 잃은 앞칸
        self._report_erased(self.cursor.y, self.cursor.y + 1, 0, self.columns)   # ICH 와 같다

    # BCE: 소거 셀 속성은 배경/전경/반전만 보존(글자 장식은 버림) — model._BCEMixin.
    def _erase_char(self) -> Char:
        return self.cursor.attrs._replace(
            data=" ", bold=False, italics=False, underscore=False,
            strikethrough=False, blink=False, ul_kind=0, ul_color="default",
            dim=False, link=None)   # 지운 칸은 링크가 아니다(pytmux-783)

    def set_link(self, url) -> None:
        """OSC 8 — 펜에 링크를 건다(``None`` = 끝). 다음에 찍는 글자부터 붙는다(pytmux-783)."""
        if self.cursor.attrs.link != url:
            self.cursor.attrs = self.cursor.attrs._replace(link=url)

    def _break_wide_pair(self, line, x: int) -> None:
        """열 ``x`` 를 건드리기 **전에**, 그 자리를 물고 있는 폭 2 문자 쌍을 공백
        둘로 끊는다(pytmux-495).

        격자는 폭 2 문자를 「앞칸 = 글자 · 뒤칸 = 빈 data」 두 셀로 둔다. 직렬화
        (`model.Pane._serialize_row`)는 **빈 data 를 건너뛰어** 그 쌍을 복원하므로,
        「빈 data == 바로 앞칸이 폭 2 문자」가 격자의 불변식이다. 쌍의 **한쪽만** 덮이면
        반쪽이 고아로 남아 그 줄의 렌더 폭이 격자 폭과 달라지고, 뒤가 한 칸씩 밀린다 —
        제보(2026-09-14)의 「pytmux 안 Claude Code 글자 겹침」이 그것이다. 실제 단말
        (xterm·VTE·tmux·conhost)도 이때 쌍의 나머지 반쪽을 공백으로 지운다.
        """
        if not 0 <= x < self.columns:
            return
        # 공백 셀은 **끊을 때만** 만든다(pytmux-781) — 그리기마다 이 함수를 지나는데
        # 쌍이 걸리는 일은 드물어, 미리 만들면 글자당 `_replace` 한 번이 그냥 버려졌다.
        if line[x].data == "":                      # x 는 뒤칸
            blank = self._erase_char()
            if x and line[x - 1].data != "":
                line[x - 1] = blank
            line[x] = blank
        elif x + 1 < self.columns and line[x + 1].data == "":
            blank = self._erase_char()
            line[x] = blank                         # x 는 앞칸
            line[x + 1] = blank

    def _break_straddling_pair(self, line, x: int) -> None:
        """열 ``x`` 를 **가로지르는** 폭 2 쌍만 끊는다(pytmux-506).

        ⛔ `_break_wide_pair` 와 갈라 쓰는 이유 — 셀을 건드리는 조작은 두 종류다.

        - **덮어쓰는** 조작(draw·EL·ECH·ED): 그 자리의 쌍은 어느 쪽이 걸리든 사라진다
          → `_break_wide_pair`(앞칸 갈래까지 끊는다).
        - **미는/당기는** 조작(ICH·DCH, 그리고 IRM 삽입 그리기): 경계에서 **시작하는**
          쌍은 통째로 옮겨 **온전히 살아남는다** → 여기. 종전에는 `_break_wide_pair`
          를 그대로 불러 그 쌍까지 공백으로 부숴 **글자를 통째로 잃었다**(제보
          2026-09-14 「여전히 좌우가 깨진다」 · tmux 3.6 대조 실측:
          `가나` + `ESC[1G` + `ESC[3@` 가 tmux `   가나` 인데 `   ` 였다).

        끊을 것은 쌍이 경계를 **가로지를** 때뿐 — 즉 ``x`` 가 뒤칸(빈 data)일 때다.
        그때는 앞칸이 경계 밖에 남아 이동에서 빠지므로 반쪽이 고아가 된다.
        """
        if not 0 <= x < self.columns:
            return
        if line[x].data != "":
            return                                  # 앞칸이거나 보통 글자 — 그대로 민다
        # 여기부터는 `_break_wide_pair` 의 **뒤칸 갈래와 같은 코드**다(앞칸 갈래만 뺐다).
        blank = self._erase_char()
        if x and line[x - 1].data != "":
            line[x - 1] = blank
        line[x] = blank

    def _break_row_edge(self, line, columns: int | None = None) -> None:
        """행 끝에 **뒤칸을 잃은 폭 2 글자**가 남았으면 지운다(pytmux-495).

        오른쪽으로 밀거나(ICH) 오른쪽을 버리는(DCH·열 축소) 조작은 쌍을 화면 밖으로
        밀어낸다 — 그때 마지막 칸에 앞칸만 남으면 그 줄이 한 칸 넘친다."""
        last = (self.columns if columns is None else columns) - 1
        if last < 0:
            return
        data = line[last].data
        if data and (_wcwidth(data[0]) == 2 or _vs16_wide(data)):
            line[last] = self._erase_char()

    def _erase_span(self, line, lo: int, hi: int, blank) -> None:
        """``[lo, hi)`` 를 blank 로 지우되, 양 경계에 걸친 폭 2 쌍을 먼저 끊는다."""
        lo = max(0, lo)
        hi = min(hi, self.columns)
        if lo >= hi:
            return
        self._break_wide_pair(line, lo)
        self._break_wide_pair(line, hi - 1)
        for x in range(lo, hi):
            line[x] = blank

    def erase_characters(self, count=None) -> None:
        self.dirty.add(self.cursor.y)
        count = count or 1
        line = self.buffer[self.cursor.y]
        self._erase_span(line, self.cursor.x, self.cursor.x + count,
                         self._erase_char())
        self._report_erased(self.cursor.y, self.cursor.y + 1,
                            self.cursor.x, self.cursor.x + count)

    def _report_erased(self, y0: int, y1: int, x0: int, x1: int) -> None:
        """지운 사각형(화면 줄 ``[y0, y1)`` × 열 ``[x0, x1)``)을 ``on_overwrite`` 에 알린다."""
        hook = self.on_overwrite
        if hook is not None and y1 > y0:
            hook(self.scrolled + y0, self.scrolled + y1, max(0, x0), min(x1, self.columns))

    def erase_in_line(self, how=0, private=False) -> None:
        self.dirty.add(self.cursor.y)
        line = self.buffer[self.cursor.y]
        blank = self._erase_char()
        if how == 0:
            span = (self.cursor.x, self.columns)
        elif how == 1:
            span = (0, self.cursor.x + 1)
        else:
            span = (0, self.columns)
        self._erase_span(line, span[0], span[1], blank)
        self._report_erased(self.cursor.y, self.cursor.y + 1, *span)

    def erase_in_display(self, how=0, *args, **kwargs) -> None:
        if how == 0:
            interval = range(self.cursor.y + 1, self.lines)
        elif how == 1:
            interval = range(self.cursor.y)
        elif how in (2, 3):
            interval = range(self.lines)
        else:
            interval = range(0)
        self.dirty.update(interval)
        blank = self._erase_char()
        for y in interval:
            line = self.buffer[y]
            for x in list(line):
                line[x] = blank
        if how == 0 or how == 1:
            if interval:
                self._report_erased(interval.start, interval.stop, 0, self.columns)
            self.erase_in_line(how)
        elif how in (2, 3) and self.on_erase_display is not None:
            self.on_erase_display(how)

    # ── 탭스톱 ──────────────────────────────────────────────────────────────
    def set_tab_stop(self) -> None:
        self.tabstops.add(self.cursor.x)

    def clear_tab_stop(self, how=0) -> None:
        if how == 0:
            self.tabstops.discard(self.cursor.x)
        elif how == 3:
            self.tabstops = set()

    # ── 커서 경계/이동 ──────────────────────────────────────────────────────
    def ensure_hbounds(self) -> None:
        self.cursor.x = min(max(0, self.cursor.x), self.columns - 1)

    def ensure_vbounds(self, use_margins=None) -> None:
        if (use_margins or mo.DECOM in self.mode) and self.margins is not None:
            top, bottom = self.margins
        else:
            top, bottom = 0, self.lines - 1
        self.cursor.y = min(max(top, self.cursor.y), bottom)

    def cursor_up(self, count=None) -> None:
        top, _bottom = self.margins or Margins(0, self.lines - 1)
        self.cursor.y = max(self.cursor.y - (count or 1), top)

    def cursor_up1(self, count=None) -> None:
        self.cursor_up(count)
        self.carriage_return()

    def cursor_down(self, count=None) -> None:
        _top, bottom = self.margins or Margins(0, self.lines - 1)
        self.cursor.y = min(self.cursor.y + (count or 1), bottom)

    def cursor_down1(self, count=None) -> None:
        self.cursor_down(count)
        self.carriage_return()

    def cursor_back(self, count=None) -> None:
        if self.cursor.x == self.columns:
            self.cursor.x -= 1
        self.cursor.x -= count or 1
        self.ensure_hbounds()

    def cursor_forward(self, count=None) -> None:
        self.cursor.x += count or 1
        self.ensure_hbounds()

    def cursor_position(self, line=None, column=None) -> None:
        column = (column or 1) - 1
        line = (line or 1) - 1
        if self.margins is not None and mo.DECOM in self.mode:
            line += self.margins.top
            if not self.margins.top <= line <= self.margins.bottom:
                return
        self.cursor.x = column
        self.cursor.y = line
        self.ensure_hbounds()
        self.ensure_vbounds()

    def cursor_to_column(self, column=None) -> None:
        self.cursor.x = (column or 1) - 1
        self.ensure_hbounds()

    def cursor_to_line(self, line=None) -> None:
        self.cursor.y = (line or 1) - 1
        if mo.DECOM in self.mode:
            assert self.margins is not None
            self.cursor.y += self.margins.top
        self.ensure_vbounds()

    # ── SU/SD(스크롤 영역) — model._BCEMixin ─────────────────────────────────
    def scroll_up(self, count=None) -> None:
        count = count or 1
        top, bottom = self.margins or Margins(0, self.lines - 1)
        self.dirty.update(range(self.lines))
        for _ in range(min(count, bottom - top + 1)):
            self._scroll_region_up(top, bottom)

    def _scroll_region_up(self, top, bottom) -> None:
        for y in range(top, bottom):
            self.buffer[y] = self.buffer[y + 1]
        self.buffer.pop(bottom, None)
        self.scrolled += 1
        if self.on_region_scroll_up is not None and (top or bottom != self.lines - 1):
            self.on_region_scroll_up(top, bottom, 1)

    def scroll_down(self, count=None) -> None:
        count = count or 1
        top, bottom = self.margins or Margins(0, self.lines - 1)
        self.dirty.update(range(self.lines))
        n = min(count, bottom - top + 1)
        for _ in range(n):
            for y in range(bottom, top, -1):
                self.buffer[y] = self.buffer[y - 1]
            self.buffer.pop(top, None)
        if self.on_scroll_down is not None and n > 0:
            self.on_scroll_down(top, bottom, n)

    # ── 기타 ────────────────────────────────────────────────────────────────
    def bell(self, *args) -> None:
        pass

    def alignment_display(self) -> None:
        self.dirty.update(range(self.lines))
        for y in range(self.lines):
            for x in range(self.columns):
                self.buffer[y][x] = self.buffer[y][x]._replace(data="E")

    def select_graphic_rendition(self, *attrs: int) -> None:
        """SGR — 펜(``cursor.attrs``)을 바꾼다. 결과는 메모에서 꺼낸다(pytmux-888).

        결과는 ``(attrs, 지금 펜, DECSCNM)`` 셋만의 함수다 — ``_sgr_apply`` 가 그 밖의 것을
        안 읽는다(``default_char`` 는 DECSCNM 하나로 정해진다). 그래서 그 셋을 통째로 키에
        넣는다. 펜은 ``Char`` 전체라 링크(OSC 8)·밑줄 종류까지 키에 든다 — 하나라도 빠지면
        다른 펜에서 계산한 결과를 돌려주는 «낡은 펜» 결함이 된다
        (``tests/test_sgr_memo.py`` 가 키를 하나씩 끊어 그것을 잰다)."""
        cur = self.cursor.attrs
        key = (attrs, cur, mo.DECSCNM in self.mode)
        cache = _SGR_CACHE
        try:
            hit = cache.get(key)
        except TypeError:                 # 해시 못 하는 펜(시험의 가짜 셀 등) — 메모 없이
            self.cursor.attrs = self._sgr_apply(cur, attrs)
            return
        if hit is None:
            hit = self._sgr_apply(cur, attrs)
            if len(attrs) <= _SGR_KEY_MAX_PARAMS:
                if len(cache) >= _SGR_CACHE_MAX:
                    cache.clear()
                cache[key] = hit
        self.cursor.attrs = hit

    def _sgr_apply(self, cur: Char, attrs: tuple) -> Char:
        """메모 없는 SGR 계산 — 펜 ``cur`` 에 ``attrs`` 를 얹은 새 펜을 돌려준다.

        ⛔ ``self`` 에서는 ``default_char`` 만 읽는다(메모 키의 DECSCNM 이 그것을 대신한다).
        다른 상태를 읽게 고치면 그 상태도 ``select_graphic_rendition`` 의 키에 넣어야 한다."""
        replace: dict = {}
        # ⚠ SGR 0 은 링크를 **안 지운다**(OSC 8 은 SGR 과 독립 — xterm·VTE·kitty 동일).
        #   `ls --hyperlink` 가 링크 안에서 색을 리셋한다.
        link = cur.link
        if not attrs or attrs == (0,):
            return (self.default_char if link is None
                    else self.default_char._replace(link=link))
        attrs_list = list(reversed(attrs))
        while attrs_list:
            attr = attrs_list.pop()
            if attr == 0:
                replace.update(self.default_char._asdict())
                replace["link"] = link
            elif attr in g.FG_ANSI:
                replace["fg"] = g.FG_ANSI[attr]
            elif attr in g.BG:
                replace["bg"] = g.BG_ANSI[attr]
            elif attr == 2:
                replace["dim"] = True
            elif attr == 22:
                replace["bold"] = False
                replace["dim"] = False
            elif attr == 21:
                replace["underscore"] = True
                replace["ul_kind"] = 2
            elif attr == 4:
                replace["underscore"] = True
                replace["ul_kind"] = 0
            elif attr == 24:
                replace["underscore"] = False
                replace["ul_kind"] = 0
            elif g.UL_KIND_BASE <= attr <= g.UL_KIND_BASE + 5:
                # vtparse 가 `4:N` 을 옮겨 준 내부 코드(10040+N). N=1 은 단일.
                replace["underscore"] = True
                n = attr - g.UL_KIND_BASE
                replace["ul_kind"] = 0 if n == 1 else n
            elif attr == 59:
                replace["ul_color"] = "default"
            elif attr == 58:
                try:
                    n = attrs_list.pop()
                    if n == 5:
                        m = attrs_list.pop()
                        replace["ul_color"] = g.FG_BG_256[m]
                    elif n == 2:
                        replace["ul_color"] = "{0:02x}{1:02x}{2:02x}".format(
                            attrs_list.pop(), attrs_list.pop(),
                            attrs_list.pop())
                except IndexError:
                    pass
            elif attr in g.TEXT:
                attr_str = g.TEXT[attr]
                replace[attr_str[1:]] = attr_str.startswith("+")
            elif attr in g.FG_AIXTERM:
                replace.update(fg=g.FG_AIXTERM[attr])
            elif attr in g.BG_AIXTERM:
                replace.update(bg=g.BG_AIXTERM[attr])
            elif attr in (g.FG_256, g.BG_256):
                key = "fg" if attr == g.FG_256 else "bg"
                try:
                    n = attrs_list.pop()
                    if n == 5:
                        m = attrs_list.pop()
                        replace[key] = g.FG_BG_256[m]
                    elif n == 2:
                        replace[key] = "{0:02x}{1:02x}{2:02x}".format(
                            attrs_list.pop(), attrs_list.pop(),
                            attrs_list.pop())
                except IndexError:
                    pass
        return cur._replace(**replace)

    # DA1 응답 글을 고르는 훅 — 패널이 꽂는다(pytmux-793 S4 · ``Pane._da1``: sixel 을 그릴 클라가
    # 붙어 있을 때만 ``;4`` 를 광고한다). 안 꽂힌 화면(시험·리플레이)은 종전 그대로 VT102.
    da1_reply = None

    def report_device_attributes(self, mode=0, **kwargs) -> None:
        if mode == 0 and not kwargs.get("private"):
            fn = self.da1_reply
            self.write_process_input(fn() if fn is not None else "\x1b[?6c")

    def report_device_status(self, mode) -> None:
        if mode == 5:
            self.write_process_input("\x1b[0n")
        elif mode == 6:
            x = self.cursor.x + 1
            y = self.cursor.y + 1
            if mo.DECOM in self.mode:
                assert self.margins is not None
                y -= self.margins.top
            self.write_process_input("\x1b[{0};{1}R".format(y, x))

    def write_process_input(self, data: str) -> None:
        pass

    def debug(self, *args, **kwargs) -> None:
        pass


class NativeScreen(_NativeBase):
    """대체 화면(alt-screen, 스크롤백 없음) — model._BCEScreen 의 native 대응."""


class _History:
    """model._History 와 동일한 경량 스크롤백 홀더(top/bottom deque)."""

    __slots__ = ("top", "bottom")

    def __init__(self, maxlen: int) -> None:
        self.top = deque(maxlen=maxlen)
        self.bottom = deque(maxlen=maxlen)


class NativeScrollbackScreen(_NativeBase):
    """메인 화면 + 위로 밀려난 줄만 모으는 스크롤백 — model._ScrollbackScreen 의 native
    대응. 수집 조건/대상 줄은 pyte.HistoryScreen(및 model._ScrollbackScreen)과 동일해
    render/capture_pane/clear_history 가 읽는 .history.top/.bottom 인터페이스도 같다."""

    def __init__(self, columns: int, lines: int,
                 history: int = HISTORY, ratio: float = 0.5) -> None:
        # super().__init__ 가 reset() 을 부르므로 history 를 먼저 만든다.
        self.history = _History(history)
        # 스크롤백이 **앱의 명령으로** 비워졌음을 알리는 훅(model.Pane 이 꽂는다 —
        # write_process_input 과 같은 자리). 화면 모델은 패널을 모르는데 스크롤 위치·
        # 검색 매치는 스크롤백 길이를 기준으로 한 **절대 인덱스**라, 비운 사실을
        # 패널이 알아야 그 좌표계를 함께 되돌린다. 안 꽂혀 있으면 무동작.
        self.on_history_cleared = None
        # 이 monotonic 시각까지, **`history_skip` 줄만큼** 밀려난 줄을 스크롤백에 안 담는다
        # (pytmux-553). Windows 리드로우 넛지가 ConPTY 를 한 줄 **늘린** 동안 conhost 가
        # H+1 행을 다시 칠하면 H 행 모델에서는 맨 윗줄 하나가 밀려나 스크롤백에 중복으로
        # 쌓인다(실측: 넛지마다 1줄). ⛔ 시간 창만으로 막으면 그 사이 **진짜 출력**의 줄까지
        # 버린다(pytmux-34 서버 검수 #3 — attach 마다 모든 패널이 넛지된다) — 그래서 개수
        # 예산(늘린 행 수)을 쓰고 시한은 안 쓰인 예산을 거두는 안전장치로만 둔다.
        self.history_hold_until = 0.0
        self.history_skip = 0
        super().__init__(columns, lines)

    def erase_in_display(self, how=0, *args, **kwargs) -> None:
        """ED 3(`ESC[3J`)은 화면뿐 아니라 **스크롤백까지** 지운다(pytmux-510).

        ⛔ 종전엔 `_NativeBase.erase_in_display` 가 `how in (2, 3)` 을 **같게** 다뤄
        뷰포트만 비고 `history.top/bottom` 은 손도 안 댔다 — `/clear` 류가 ED 2 와
        함께 보내는 것이 정확히 이 시퀀스라, 「지웠는데 위로 올리면 옛 대화가 그대로」
        였다(실측 2026-09-21: 스크롤백 5줄에 `ESC[3J` → 그대로 5줄). xterm 의 「clear
        saved lines」·tmux 와 같게 맞춘다.
        """
        super().erase_in_display(how, *args, **kwargs)
        if how != 3:
            return
        if not (self.history.top or self.history.bottom):
            return      # 비울 것이 없으면 훅도 안 부른다(공회전 방지)
        self.history.top.clear()
        self.history.bottom.clear()
        if self.on_history_cleared is not None:
            self.on_history_cleared()

    # ★ 영역 맨 윗줄이 밀려나면 **영역 top 과 무관하게** 스크롤백에 담는다 — LF(index)와
    #   SU(_scroll_region_up)가 같은 규칙이다(pytmux-509 · tmux 3.6a 오라클: 영역 `3;7r`
    #   에서 LF 넷 → 히스토리 R0..R3 · `ESC[2S` → R0,R1. tmux `grid_scroll_history_region`
    #   이 그 일을 한다). 종전 SU 만 `top == 0` 일 때 담아 두 경로가 다른 답을 냈고,
    #   Claude classic 렌더러가 `ESC[2;16r`+`ESC[1S` 로 굴린 본문은 스크롤백에 안 남았다.
    def _collect(self, row) -> None:
        if self.history_skip:
            if time.monotonic() < self.history_hold_until:
                self.history_skip -= 1
                return
            self.history_skip = 0       # 시한이 지났다 — 안 쓰인 예산은 버린다
        self.history.top.append(row)

    def index(self) -> None:
        top, bottom = self.margins or Margins(0, self.lines - 1)
        if self.cursor.y == bottom:
            self._collect(self.buffer[top])
        super().index()

    def _scroll_region_up(self, top, bottom) -> None:
        self._collect(self.buffer[top])
        super()._scroll_region_up(top, bottom)

    def reverse_index(self) -> None:
        top, bottom = self.margins or Margins(0, self.lines - 1)
        if self.cursor.y == top:
            self.history.bottom.append(self.buffer[bottom])
        super().reverse_index()

    def reset(self) -> None:
        super().reset()
        self.history.top.clear()
        self.history.bottom.clear()
