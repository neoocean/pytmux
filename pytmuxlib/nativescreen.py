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
import operator
import re
import time
import unicodedata
from bisect import bisect_right
from collections import defaultdict, deque
from itertools import accumulate, groupby
from sys import getsizeof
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
from . import cellwidth
from .cellwidth import joins_previous as _joins
from .cellwidth import vs16_wide as _vs16_wide
from .cellwidth import widens as _widens

#: 폭 2 이고 앞 군집에 이어질 수 없는 글자의 연속 구간 — 한글 음절 · CJK 통합 한자(확장 A
#: 포함) · 히라가나 · 가타카나(pytmux-925). `cellwidth.joins_previous` 의 세 갈래(ZWJ 뒤 그림
#: 글자 · 피부톤 · 지역 지시자) 어디에도 안 들고 `_wcwidth` 가 2 다 — 둘 다
#: `tests/test_packed_scrollback.py` 가 전수로 잰다.
_WIDE_CLASS = "\u3041-\u3096\u30a1-\u30fa\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7a3"
#: 넓은 글자의 뒤칸(`data == ""`)과 «한 글자가 아닌 칸»(결합 군집 · None · 이 글자 자체)의
#: 자리 표지. 넓은 글자 뒤칸이면 그냥 "" 이고, 나머지는 `PackedRow.ext` 가 진짜 값을 쥔다.
_SENT = "\uffff"

_EXTRA = "·\xa0—…§↑↓→←↔×•●○◆◇▶◀⏵⏺⎿⏸⏹–‘’“”«»"


def _make_runs(wide: bool) -> re.Pattern[str]:
    # 상자·블록은 모호폭 설정과 무관하게 한 칸이다. 나머지 기호는 폭과 군집 조건을
    # 모두 확인한다. wide 설정에서 두 칸이 되는 기호는 글자당 길에 남긴다.
    safe = "".join(ch for ch in _EXTRA if ch != _SENT and cs.wcwidth(ch) == 1
                   and not cellwidth.is_pictographic(ch)
                   and not (wide and cellwidth.is_ambiguous(ch)))
    return re.compile(r"[ -~\u2500-\u259f" + _WIDE_CLASS + re.escape(safe) + "]+")


_FAST_RUN = (_make_runs(False), _make_runs(True))
_WIDE_RUN = re.compile("[" + _WIDE_CLASS + "]+")
_ASCII_RUN = re.compile(r"[ -~]+")     # 재시작 때 이력 직접 복원(model._restore_history)이 쓴다


class _ExpandCells(dict):
    """혼합 구간 전용 translate 표. 폭 2 목록은 모호폭 설정에 따라 바뀌지 않는다."""

    def __missing__(self, code: int) -> str:
        ch = chr(code)
        if len(self) >= 4096:
            self.clear()
        text = ch + _SENT if _WIDE_RUN.fullmatch(ch) else ch
        self[code] = text
        return text


_EXPAND = _ExpandCells()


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


_dict_setitem = dict.__setitem__
_dict_update = dict.update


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


#: 행의 기본 셀 두 벌(`_NativeBase.default_char`) — DECSCNM 꺼짐·켜짐.
_DEFAULT_PLAIN = Char(data=" ", fg="default", bg="default", reverse=False)
_DEFAULT_REV = Char(data=" ", fg="default", bg="default", reverse=True)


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


class _Row(StaticDefaultDict):
    """화면 버퍼 행 — 셀 dict 에 **«그린 그대로» 그림자**(`_sh`)를 단다(pytmux-894 ①).

    `_sh` 는 열 0 부터 빈틈없이 이어 그린 런들 ``[끝 열, 펜0, 글자열0, 펜1, 글자열1, …]`` 이다
    (런 시작 열은 글자열 길이의 누적합이라 따로 안 담는다 · 납작한 목록이라 그리기마다 튜플을
    안 짓는다) — 그리기와 줄 끝 지우기(`erase_run`)만 이어 붙인다. 행이 스크롤백으로
    밀려날 때 그림자가 살아 있으면 셀을 하나도 안 읽고 `PackedRow` 를 짓는다(`pack_row`).

    ⛔ 그림자는 **셀과 어긋나면 안 된다** — 그래서 셀을 바꾸는 dict 길(`[]=` · `del` · `pop` ·
    `update` · `clear` · `setdefault` · `popitem` · `|=`)은 **전부** 그림자를 버린다. 그림자를
    지키며 쓰는 것은 이 클래스의 두 메서드와 그리기의 인라인 길뿐이다. 그래서 이 행에
    무엇이 어떻게 쓰이든 그림자는 «맞거나 없거나» 다(없으면 `pack_row` 가 셀을 읽는다)."""

    def __init__(self, default) -> None:
        dict.__init__(self)
        self.default = default
        self._sh = [0]

    # ── 셀을 바꾸는 dict 길 — 전부 그림자를 버린다 ────────────────────────────
    def __setitem__(self, key, value) -> None:
        self._sh = None
        dict.__setitem__(self, key, value)

    def __delitem__(self, key) -> None:
        self._sh = None
        dict.__delitem__(self, key)

    def pop(self, *args):
        self._sh = None
        return dict.pop(self, *args)

    def popitem(self):
        self._sh = None
        return dict.popitem(self)

    def update(self, *args, **kwargs) -> None:
        self._sh = None
        dict.update(self, *args, **kwargs)

    def setdefault(self, *args):
        self._sh = None
        return dict.setdefault(self, *args)

    def clear(self) -> None:
        self._sh = None
        dict.clear(self)

    def __ior__(self, other):
        self._sh = None
        dict.update(self, other)
        return self

    def __copy__(self):
        new = _Row(self.default)
        dict.update(new, self)
        new._sh = None
        if "wrapped" in self.__dict__:
            new.wrapped = self.wrapped
        return new

    # ── 그림자를 지키며 쓰는 길 ─────────────────────────────────────────────
    def erase_run(self, lo: int, hi: int, blank) -> None:
        """``[lo, hi)`` 를 ``blank`` 로 — `_erase_span` 의 칸 쓰기(경계의 폭 2 쌍은 부른 쪽이
        먼저 끊는다). 그림자 끝에서 시작하거나 그 끝을 덮어 지우면 그림자를 이어 간다."""
        dict.update(self, dict.fromkeys(range(lo, hi), blank))
        sh = self._sh
        if sh is None:
            return
        end = sh[0]
        if blank.data != " " or hi < end or lo > end:
            self._sh = None             # 가운데를 지웠거나 틈이 생겼다 — 셀을 읽게 둔다
            return
        cut = end
        while cut > lo:                 # lo 뒤로 뻗은 런을 걷거나 자른다
            text = sh[-1]
            x0 = cut - len(text)
            if x0 >= lo:
                del sh[-2:]
            else:
                sh[-1] = text[:lo - x0]
            cut = x0 if x0 >= lo else lo
        sh[0] = hi
        sh += (_intern_pen(blank), " " * (hi - lo))

    def erase_all(self, blank) -> None:
        """쓰인 칸 전부를 ``blank`` 로(ED 의 줄 지우기)."""
        sh = self._sh
        n = len(self)
        dict.update(self, dict.fromkeys(self, blank))
        if sh is None:
            return
        if blank.data != " " or n != sh[0]:
            self._sh = None
            return
        self._sh = [n, _intern_pen(blank), " " * n] if n else [0]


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
        return _Row(self.default_char)

    @property
    def default_char(self) -> Char:
        # 셀은 불변이라 두 값(DECSCNM 꺼짐·켜짐)을 한 객체씩 나눠 준다(pytmux-894 ① — 종전엔
        # 새 줄마다 `Char` 를 새로 지어 그 줄이 스크롤백에 가도 따라갔다).
        return _DEFAULT_REV if mo.DECSCNM in self.mode else _DEFAULT_PLAIN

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

    def resize(self, lines=None, columns=None, *, wrap_guard=True, reflow=False) -> None:
        old_cols = self.columns
        lines = lines or self.lines
        columns = columns or self.columns
        if lines == self.lines and columns == self.columns:
            return
        self.dirty.update(range(lines))
        if reflow:
            # 폭과 높이를 호스트처럼 한 번에 다시 접는다(pytmux-1069 · 높이 = pytmux-1071).
            # 커서가 새 화면 안에 들어오므로 아래의 행 축소는 바닥의 남는 줄만 자른다.
            self._reflow(columns, lines)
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

    def _reflow(self, columns: int, lines: int | None = None) -> None:
        """크기를 바꾸며 화면의 줄을 새 폭으로 **다시 접는다**(pytmux-1069) — 다시 칠하지 않는 호스트용.

        번들 ConPTY(질의를 넘기는 호스트)는 크기가 바뀌면 제 버퍼를 다시 접고 **한 바이트도 안
        보낸다**(실측 2026-12-25 alienware: 118→29열 뒤 0바이트). 단말이 같은 일을 한다고 믿는
        것이다 — 그 뒤 호스트가 쓰는 절대 자리(쿡드 리드의 에코 등)는 다시 접힌 버퍼의 자리다.
        그래서 접지 않고 자르면 줄인 폭 밖 글자를 잃고, 넓히면 호스트가 한 줄로 아는 것을 우리는
        여러 줄로 들고 있어 그 위에 덧써진다. 규칙은 호스트(``TextBuffer::Reflow``)의 것이다:

        - 논리 줄 = ``wrapped`` 로 이어진 행들. 마지막 행은 끝의 빈칸(공백·안 쓴 칸)을 뗀다 —
          단 떼어 낸 칸도 **그 행에 자리가 남는 만큼은** 옮긴다(배경색 막대를 지키려고).
        - 다시 접을 때 넓은 글자가 끝 칸에 안 들어가면 그 칸을 비우고 다음 행으로 넘긴다. 접힌
          행의 끝 칸이 비었고 다음 행이 넓은 글자로 시작하면 그 빈칸은 그 넘김의 자국이라 버린다.
        - 커서는 논리 줄 안의 글자 위치로 따라간다(글 뒤의 빈 자리면 글 끝에서 그만큼 나아간다).
        - 대상은 맨 위부터 «글이 있는 마지막 행·커서 행» 까지이고 위에 붙여 쌓는다. 새 높이
          (``lines``)보다 많아지면 넘친 만큼 **위에서** 스크롤백으로 보낸다 — 커서 아래에 글이
          있어도 그 글을 지키고 위를 버린다. 다만 **커서 행보다 위까지만** 버린다: 그래도 넘치면
          커서 행이 맨 윗줄이 되고 아래가 잘린다(pytmux-1071 · alienware 실측 — 높이만 줄여도
          호스트는 이렇게 다시 쌓는다). 넓힐 때 스크롤백을 되가져오지 않는다(호스트에는 없다).
          ⚠ 커서 행이 접힌 줄의 뒷행이고 그 행이 맨 윗줄이 되는 자리에서 실 1.24 는 화면을 한 줄
          **돌려 놓는다**(맨 윗줄이 바닥에 간다 — 원형 버퍼 결함으로 본다). 그것은 따르지 않는다.
        - 명시 줄바꿈이 ``wrapped`` 를 지우는 것(`linefeed`)이 이 규칙의 짝이다 — 앱이 다시 그린
          줄에 낡은 표식이 남으면 남의 줄과 이어 붙는다.
        """
        old = self.columns
        lines = lines or self.lines
        if columns < 1 or (columns == old and lines == self.lines):
            return
        buf = self.buffer
        cur = self.cursor
        cy = min(cur.y, self.lines - 1)

        def blank(c) -> bool:
            return c is None or c.data in (" ", "")

        def get(row, x):
            return dict.get(row, x)

        last = cy
        for y in list(buf):
            if y > last and y < self.lines and any(
                    x < old and c.data not in (" ", "") for x, c in buf[y].items()):
                last = y
        out = []
        new_cur = None
        y = 0
        while y <= last:
            group = [y]
            while group[-1] < last and getattr(buf[group[-1]], "wrapped", False):
                group.append(group[-1] + 1)
            y = group[-1] + 1
            src = []
            off = None
            for i, gy in enumerate(group):
                row = buf[gy]
                n = old
                if i + 1 < len(group):
                    nxt = buf[group[i + 1]]
                    a, b = get(nxt, 0), get(nxt, 1)
                    pad = get(row, old - 1)       # 넘김 자국 = 빈칸·안 쓴 칸(넓은 글자의 뒤칸은 아니다)
                    if ((pad is None or pad.data == " ") and a is not None and a.data != ""
                            and b is not None and b.data == ""):
                        n = old - 1      # 넓은 글자를 넘긴 자국
                if gy == cy:
                    off = len(src) + cur.x
                src.extend(get(row, x) for x in range(n))
            cend = 0
            for i in range(len(src) - 1, -1, -1):
                if not blank(src[i]):
                    cend = i + 1
                    if cend < len(src) and src[cend] is not None and src[cend].data == "":
                        cend += 1
                    break
            rows = [self._default_line()]
            x = 0
            i = 0
            pos = {}
            while i < cend:
                c = src[i]
                wide = (c is not None and c.data != "" and i + 1 < cend
                        and src[i + 1] is not None and src[i + 1].data == "")
                w = 2 if wide and columns >= 2 else 1
                if x + w > columns:
                    rows[-1].wrapped = True
                    rows.append(self._default_line())
                    x = 0
                pos[i] = (len(rows) - 1, x)
                if c is not None and c.data != "":
                    rows[-1][x] = c
                    if w == 2:
                        rows[-1][x + 1] = src[i + 1]
                x += w
                i += 2 if wide else 1
            end_r, end_x = len(rows) - 1, x
            for j in range(cend, len(src)):
                if x >= columns:
                    break
                if src[j] is not None and src[j].data != "":
                    rows[-1][x] = src[j]
                x += 1
            if off is not None:
                if off < cend and off in pos:
                    r, cx = pos[off]
                elif off < cend:                 # 넓은 글자의 뒤칸 — 그 글자의 뒤칸 자리
                    r, cx = pos[off - 1]
                    cx += 1
                else:
                    t = end_x + (off - cend)
                    r, cx = end_r + t // columns, t % columns
                    while len(rows) <= r:
                        rows[-1].wrapped = True
                        rows.append(self._default_line())
                new_cur = (len(out) + r, cx)
            if getattr(buf[group[-1]], "wrapped", False):
                rows[-1].wrapped = True
            out.extend(rows)
        drop = max(0, len(out) - lines)
        if new_cur is not None:
            drop = min(drop, new_cur[0])    # 커서 행까지는 남긴다
        if drop:
            hist = getattr(self, "history", None)
            if hist is not None:
                for row in out[:drop]:
                    hist.top.append(row)
            self.scrolled += drop
        buf.clear()
        for i, row in enumerate(out[drop:drop + max(lines, self.lines)]):
            buf[i] = row
        if new_cur is not None:
            cur.y = max(0, new_cur[0] - drop)
            cur.x = new_cur[1]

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
        table = self.g1_charset if self.charset else self.g0_charset
        if table is not cs.LAT1_MAP:
            data = data.translate(table)
        if mo.DECAWM not in self.mode or mo.IRM in self.mode:
            self._draw_chars(data)
        elif data.isascii() and data.isprintable():
            self._draw_ascii(data)
        else:
            self._draw_runs(data)

    def _draw_runs(self, data: str) -> None:
        pos = 0
        for m in _FAST_RUN[cellwidth.ambiguous_wide()].finditer(data):
            if m.start() > pos:
                self._draw_chars(data[pos:m.start()])
            run = m.group()
            wide = _WIDE_RUN.search(run)
            if wide is None:
                self._draw_ascii(run)
            elif wide.start() == 0 and wide.end() == len(run):
                self._draw_wide(run)
            else:
                self._draw_mixed(run)
            pos = m.end()
        if pos < len(data):
            self._draw_chars(data[pos:])

    def _draw_mixed(self, data: str) -> None:
        """폭 1·2 혼합 구간을 그림자와 같은 칸 단위 문자열로 펴서 줄마다 쓴다."""
        cols = self.columns
        if cols < 2:
            self._draw_chars(data)
            return
        text = data.translate(_EXPAND)
        cells = _cells_for(self.cursor.attrs)
        pen = cells.attrs
        stub = cells[""]
        i = 0
        n = len(text)
        while i < n:
            x = self.cursor.x
            # 한 칸만 남고 다음 글자가 넓으면 그 칸을 건드리지 않고 넘긴다.
            if x >= cols or (x == cols - 1 and i + 1 < n and text[i + 1] == _SENT):
                self.dirty.add(self.cursor.y)
                self.carriage_return()
                self.linefeed()
                x = self.cursor.x
            stop = min(n, i + cols - x)
            if stop < n and text[stop] == _SENT:
                stop -= 1
            end = x + (stop - i)
            line = self.buffer[self.cursor.y]
            # 안쪽은 전부 덮으므로 양쪽 경계를 가로지르는 쌍만 끊는다.
            self._break_straddling_pair(line, x)
            self._break_straddling_pair(line, end)
            run = text[i:stop]
            vals = [stub if ch == _SENT else cells[ch] for ch in run]
            if type(line) is _Row:
                _dict_update(line, zip(range(x, end), vals))
                sh = line._sh
                if sh is not None:
                    if sh[0] == x:
                        sh[0] = end
                        if len(sh) > 1 and sh[-2] is pen:
                            sh[-1] += run
                        else:
                            sh += (pen, run)
                    else:
                        line._sh = None
            else:
                line.update(zip(range(x, end), vals))
            self.cursor.x = end
            i = stop
        self.dirty.add(self.cursor.y)

    def _draw_wide(self, data: str) -> None:
        """폭 2 글자(`_WIDE_CLASS`)만 든 `data` 를 그린다 — `_draw_ascii` 의 폭 2 판(pytmux-925).
        `_draw_chars` 와 **같은 격자**를 낸다(DECAWM 켜짐 · IRM 꺼짐일 때만 부른다).

        같은 이유로 같다: 글자마다 «글자 셀 + 뒤칸("")» 두 칸을 쓰고, 폭 2 쌍 끊기는 구간의 양
        끝만 보며(안쪽은 곧바로 덮인다), 남은 칸이 둘보다 적으면 쓰기 **직전에** 줄을 넘긴다
        (글자당 길의 `x + 2 > columns` 갈래 — 마지막 한 칸은 손대지 않는다)."""
        cols = self.columns
        if cols < 2:                        # 뒤칸을 둘 자리가 없는 화면 — 글자당 길이 다룬다
            self._draw_chars(data)
            return
        cells = _cells_for(self.cursor.attrs)
        cell = cells.__getitem__
        pen = cells.attrs
        stub = cell("")
        n = len(data)
        i = 0
        while i < n:
            if self.cursor.x + 2 > cols:
                self.dirty.add(self.cursor.y)
                self.carriage_return()
                self.linefeed()
            x0 = self.cursor.x
            take = min((cols - x0) // 2, n - i)
            end = x0 + 2 * take
            line = self.buffer[self.cursor.y]
            get = line.get
            c = get(x0)
            d = get(x0 + 1)
            if (c is not None and c.data == "") or (d is not None and d.data == ""):
                self._break_wide_pair(line, x0)
            last = end - 1
            c = get(last)
            d = get(end)
            if (c is not None and c.data == "") or (d is not None and d.data == ""):
                self._break_wide_pair(line, last)
            run = data[i:i + take]
            vals = [stub] * (2 * take)
            vals[0::2] = map(cell, run)
            if type(line) is _Row:
                _dict_update(line, zip(range(x0, end), vals))
                sh = line._sh
                if sh is not None:
                    if sh[0] == x0:
                        sh[0] = end
                        text = _SENT.join(run) + _SENT
                        if len(sh) > 1 and sh[-2] is pen:
                            sh[-1] += text
                        else:
                            sh += (pen, text)
                    else:
                        line._sh = None
            else:
                line.update(zip(range(x0, end), vals))
            self.cursor.x = end
            i += take
        self.dirty.add(self.cursor.y)

    def _draw_ascii(self, data: str) -> None:
        """앞 군집에 붙지 않는 폭 1 글자만 든 `data` 를 그린다 — `_draw_chars` 와 **같은 격자**를
        낸다(DECAWM 켜짐 · IRM 꺼짐일 때만 부른다).

        글자당 길과 같은 이유로 같다:
        - 폭 2 쌍 끊기는 **구간의 양 끝**만 본다. 안쪽 칸의 쌍은 끊겨도 곧바로 이 구간의
          글자로 덮이므로 결과가 같다.
        - 줄 끝에 닿으면 다음 글자를 쓰기 **직전에** 줄을 넘긴다(그 줄을 dirty 로 찍고
          CR+LF) — 글자당 길의 `cursor.x == columns` 갈래와 같은 순서다.
        """
        cells = _cells_for(self.cursor.attrs)
        cell = cells.__getitem__
        pen = cells.attrs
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
            # 새 행에는 끊을 쌍이 없다. 기존 행도 양 끝에 뒤칸이 보일 때만 끊는다.
            if line:
                get = line.get
                c = get(x0)
                d = get(x0 + 1)
                if (c is not None and c.data == "") or (d is not None and d.data == ""):
                    self._break_wide_pair(line, x0)
                last = x0 + take - 1
                if last != x0:
                    c = get(last)
                    d = get(last + 1)
                    if (c is not None and c.data == "") or (d is not None and d.data == ""):
                        self._break_wide_pair(line, last)
            run = data[i:i + take]
            if type(line) is _Row:
                # `_Row.update` 는 그림자를 버리므로 dict 길로 쓰고 그림자를 여기서 잇는다
                # (`_Row` 머리말 — 열 0 부터 빈틈없이 이어 그릴 때만 런을 붙인다).
                _dict_update(line, zip(range(x0, x0 + take), map(cell, run)))
                sh = line._sh
                if sh is not None:
                    if sh[0] == x0:
                        sh[0] = x0 + take
                        if len(sh) > 1 and sh[-2] is pen:
                            sh[-1] += run       # 같은 펜으로 이어 그렸다 — 런을 늘리지 않는다
                        else:
                            sh += (pen, run)
                    else:
                        line._sh = None
            else:
                line.update(zip(range(x0, x0 + take), map(cell, run)))
            self.cursor.x = x0 + take
            i += take
        self.dirty.add(self.cursor.y)

    def _draw_chars(self, data: str) -> None:
        """글자당 그리기(넓은 글자·군집·결합 문자·IRM·DECAWM 꺼짐까지 다 다룬다)."""
        # 셀은 펜별 캐시에서 집는다(pytmux-894 ⓪ — `_CELL_CACHE` 머리말). 이 루프 안에서는
        # 펜(`cursor.attrs`)이 안 바뀌므로 한 번만 찾는다(캐시가 도중에 비워져도 이 dict 는 쓸 수 있다).
        cells = _cells_for(self.cursor.attrs)
        cell = cells.__getitem__
        pen = cells.attrs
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
                x = self.cursor.x
                self._break_wide_pair(line, x)
                _dict_setitem(line, x, cell(char))
                if type(line) is _Row:
                    # 그림자 잇기(`_Row` 머리말 · pytmux-925) — 그림자 끝에서 쓸 때만. 같은 펜이면
                    # 마지막 런에 글자를 붙인다(런 수가 글자 수만큼 늘지 않게). 진짜 `_SENT` 글자는
                    # 뒤칸 표지와 헷갈리므로 그림자를 버린다(`pack_row` 가 셀을 읽어 `ext` 에 둔다).
                    sh = line._sh
                    if sh is not None:
                        if sh[0] == x and char != _SENT:
                            sh[0] = x + 1
                            if len(sh) > 1 and sh[-2] is pen:
                                sh[-1] += char
                            else:
                                sh += (pen, char)
                        else:
                            line._sh = None
            elif char_width == 2:
                x = self.cursor.x
                self._break_wide_pair(line, x)
                self._break_wide_pair(line, x + 1)
                _dict_setitem(line, x, cell(char))
                if x + 1 < self.columns:
                    _dict_setitem(line, x + 1, cell(""))
                    if type(line) is _Row:
                        sh = line._sh       # 넓은 글자 = 글자 + 뒤칸 표지(`PackedRow.text` 와 같은 꼴)
                        if sh is not None:
                            if sh[0] == x and char != _SENT:
                                sh[0] = x + 2
                                if len(sh) > 1 and sh[-2] is pen:
                                    sh[-1] += char + _SENT
                                else:
                                    sh += (pen, char + _SENT)
                            else:
                                line._sh = None
                else:
                    line._sh = None         # 뒤칸이 없는 넓은 글자(1칸 화면) — 셀을 읽게 둔다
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
        # 명시 줄바꿈은 그 표식을 **지운다**(pytmux-1069 · tmux `screen_write_linefeed` · conhost
        # `_DoLineFeed` 와 같다) — 다시 그린 줄에 남은 낡은 표식은 리플로가 남의 줄과 잇게 한다.
        line = self.buffer[self.cursor.y]
        if self._drawing:
            line.wrapped = True
        elif line.__dict__.get("wrapped"):
            line.wrapped = False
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
        if type(line) is _Row:
            line.erase_run(lo, hi, blank)
            return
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
            if type(line) is _Row:
                line.erase_all(blank)
                continue
            for x in list(line):
                line[x] = blank
        if how == 0 or how == 1:
            if interval:
                self._report_erased(interval.start, interval.stop, 0, self.columns)
            self.erase_in_line(how)
            if (how == 0 and self.cursor.y == 0 and self.cursor.x == 0
                    and self.on_erase_display is not None):
                # `ESC[H ESC[J` — 홈에서의 ED 0 은 화면 전체 지움이다(Node `console.clear()` 등).
                # 화면 행을 가리키던 것(셸 블록)이 함께 지워지게 알린다(pytmux-1015).
                self.on_erase_display(0)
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


# ── 스크롤백 행의 압축 보관(pytmux-894 ①③) ─────────────────────────────────────
#
# 화면 밖으로 밀려난 행은 더는 고쳐지지 않는다(`_collect` 이후 그 행을 쥔 길이 없다 — 화면
# 버퍼에서 빠지고, DECSCNM·결합 문자(`_base_cell`)·소프트랩 태그는 전부 **화면 버퍼** 행만
# 건드린다). 그래서 밀려나는 순간 셀 dict(78칸이면 약 2.6 KB) 대신 **글자열 + 스타일 런**
# (`PackedRow` · plain 행 약 200 B)으로 바꿔 담는다. 읽는 쪽은 그 행을 종전 행
# (`StaticDefaultDict`)처럼 읽는다 — `row[x]` · `x in row` · `row.wrapped` · `row.default` ·
# `items()` 가 같은 값을 낸다. 글자만 필요한 독자(`model.line_text` — 검색·복사·캡처)와 행을
# 통째로 펴는 독자(`model._serialize_cells` · `_serialize_line`)는 `cells()`·`text_range()`
# 로 셀 dict 를 안 거친다.
#
# ⛔ 셀 하나하나를 dict 로 되살리지 않는다 — `row[x]` 는 그 칸의 셀만 짓는다(펜별 디코드
#   캐시가 같은 셀을 나눠 준다). 행 하나를 통째로 펴는 것은 `cells()` 하나다.

_DATA = operator.itemgetter(0)
_TAIL = operator.itemgetter(slice(1, None))
_STUB = {"": _SENT}
#: `pack_row` 의 «열이 0..n-1 차례로 들었나» 판정용 — n 칸짜리 열 목록(n ≤ 1024).
_RANGES = [list(range(k + 1)) for k in range(1024)]

#: 스타일(셀에서 글자를 뺀 필드 튜플) → 펜 `Char`(data " "). 행들이 같은 펜 객체를 나눠 쥔다.
#: 상한을 넘으면 통째로 비운다 — 이미 담긴 행은 제 펜을 계속 쥐므로 값은 안 바뀐다.
_PENS: dict = {}
_PENS_MAX = 4096


def _pen_for(tail) -> Char:
    pen = _PENS.get(tail)
    if pen is None:
        if len(_PENS) >= _PENS_MAX:
            _PENS.clear()
        pen = _PENS[tail] = Char(" ", *tail)
    return pen


_DEFAULTS: dict = {}


def _intern_pen(cell) -> Char:
    """값이 같은 셀(펜)을 한 객체로 — `erase_run` 의 지운 칸 펜(`_erase_char` 가 부를 때마다
    새로 짓는다)을 행들이 따로 쥐지 않게."""
    return _pen_for_default(cell)


def _pen_for_default(cell) -> Char:
    got = _DEFAULTS.get(cell)
    if got is None:
        if len(_DEFAULTS) >= _PENS_MAX:
            _DEFAULTS.clear()
        got = _DEFAULTS[cell] = cell
    return got


class _DecodeCells(dict):
    """펜 하나로 글자열을 셀로 펴는 캐시 — 글자 → 셀. `_SENT` 는 넓은 글자의 뒤칸("")이다.

    그리기 캐시(`_CellsFor`)와 따로 둔다: 그리기 쪽에서 `_SENT` 글자가 실제로 찍히면 그것은
    뒤칸이 아니라 그 글자다."""

    __slots__ = ("pen",)

    def __init__(self, pen) -> None:
        super().__init__()
        self.pen = pen

    def __missing__(self, ch: str):
        global _DEC_COUNT
        if _DEC_COUNT >= _CELL_BUDGET:
            _DEC_CACHE.clear()
            _DEC_COUNT = 0
        cell = self[ch] = self.pen._replace(data="" if ch == _SENT else ch)
        _DEC_COUNT += 1
        return cell


_DEC_CACHE: dict = {}
_DEC_COUNT = 0


def _decoder(pen) -> _DecodeCells:
    global _DEC_COUNT
    dec = _DEC_CACHE.get(pen)
    if dec is None:
        if len(_DEC_CACHE) >= _CELL_CACHE_MAX:
            _DEC_CACHE.clear()
            _DEC_COUNT = 0
        dec = _DEC_CACHE[pen] = _DecodeCells(pen)
    return dec


class PackedRow:
    """스크롤백 한 행의 압축 꼴 — 종전 행(`StaticDefaultDict`: 열 → 셀)처럼 읽힌다.

    - ``text``: 칸마다 한 글자(열 0..n-1). 넓은 글자의 뒤칸과 예외 칸은 `_SENT`.
    - ``ext``: 예외 칸의 진짜 `data`(결합 군집 · `_SENT` 글자 자체 · None) — 없으면 None.
    - ``runs``·``pens``: 펜이 하나면 ``runs`` 가 None 이고 ``pens`` 가 그 펜이다. 여럿이면
      ``runs`` 는 런 시작 열을 글자로 이은 str(``chr(열)`` — 열 배열을 str 로 담아 작고 bisect 가
      된다), ``pens`` 는 런마다의 펜 튜플이다.
    - ``default``: 원래 행의 기본 셀(DECSCNM 이 켜진 때 밀려난 행은 반전 빈칸이다).
    - ``wrapped``: 소프트랩 연속원 태그.

    칸 수 n 은 원래 행의 «가장 큰 열 + 1» 이다. 그 안의 비어 있던 칸은 기본 셀로 채워 담는다
    (`row[x]` 의 값은 같다). 뒤의 기본 칸은 안 자른다 — `x in row` 가 «그 칸이 쓰였나» 를
    지금처럼 답해야 하는 독자가 있다(`claude/promptblocks` 의 끝 칸 공백 판정)."""

    __slots__ = ("text", "ext", "runs", "pens", "default", "wrapped")

    def __init__(self, text, ext, runs, pens, default, wrapped=False) -> None:
        self.text = text
        self.ext = ext
        self.runs = runs
        self.pens = pens
        self.default = default
        self.wrapped = wrapped

    # ── 행(dict) 꼴 읽기 ──────────────────────────────────────────────────
    def _pen_at(self, x: int):
        runs = self.runs
        if runs is None:
            return self.pens
        return self.pens[bisect_right(runs, chr(x)) - 1]

    def __getitem__(self, x):
        t = self.text
        if not 0 <= x < len(t):
            return self.default
        c = t[x]
        if c == _SENT:
            ext = self.ext
            if ext is not None and x in ext:
                return self._pen_at(x)._replace(data=ext[x])
        return _decoder(self._pen_at(x))[c]

    def get(self, x, default=None):
        return self[x] if x in self else default

    def __contains__(self, x) -> bool:
        return type(x) is int and 0 <= x < len(self.text)

    def __len__(self) -> int:
        return len(self.text)

    def __bool__(self) -> bool:
        return bool(self.text)

    def __iter__(self):
        return iter(range(len(self.text)))

    def keys(self):
        return range(len(self.text))

    def values(self):
        return self.cells()

    def items(self):
        return list(zip(range(len(self.text)), self.cells()))

    def __eq__(self, other):
        if isinstance(other, PackedRow):
            return (self.default == other.default
                    and self.cells() == other.cells())
        if isinstance(other, dict):
            return dict(self.items()) == other
        return NotImplemented

    __hash__ = None

    def __repr__(self) -> str:
        return "PackedRow(%r)" % (self.text,)

    def cells(self, n=None) -> list:
        """열 0..n-1 의 셀 목록(기본 n = 담긴 칸 수 · 그 뒤는 기본 셀). 행을 통째로 펴는 길."""
        t = self.text
        m = len(t)
        if n is None:
            n = m
        k = n if n < m else m
        runs = self.runs
        if runs is None:
            out = list(map(_decoder(self.pens).__getitem__, t[:k])) if k > 0 else []
        else:
            out = []
            pens = self.pens
            last = len(runs) - 1
            for i, pen in enumerate(pens):
                a = ord(runs[i])
                if a >= k:
                    break
                b = ord(runs[i + 1]) if i < last else m
                out += map(_decoder(pen).__getitem__, t[a:min(b, k)])
        ext = self.ext
        if ext is not None:
            for x, d in ext.items():
                if x < k:
                    out[x] = self._pen_at(x)._replace(data=d)
        if n > m:
            out += [self.default] * (n - m)
        return out

    def text_range(self, sx: int, ex: int) -> str:
        """`model.line_text(row, sx, ex)` 와 같은 값 — 칸 `[sx..ex]` 의 글자(뒤칸은 건너뛴다)."""
        t = self.text
        m = len(t)
        if ex < sx:
            return ""
        lo = sx if sx > 0 else 0
        s = t[lo:ex + 1]
        if _SENT in s:
            ext = self.ext
            if ext is None:
                s = s.replace(_SENT, "")
            else:
                parts = []
                for x in range(lo, min(ex + 1, m)):
                    c = t[x]
                    if c == _SENT:
                        d = ext.get(x, "")
                        c = " " if d is None else d
                    parts.append(c)
                s = "".join(parts)
        pad = ex + 1 - max(m, lo)
        if pad > 0:
            d = self.default.data
            if d != "":
                s += (" " if d is None else d) * pad
        return s

    def nbytes(self) -> int:
        """이 행이 쥔 바이트의 추정(바이트 한도 ③ 의 회계 단위 — 펜은 행들이 나눠 쥐어 안 센다)."""
        b = _ROW_OBJ_B + getsizeof(self.text)
        if self.runs is not None:
            b += getsizeof(self.runs) + getsizeof(self.pens)
        if self.ext is not None:
            b += getsizeof(self.ext) + _EXT_ITEM_B * len(self.ext)
        return b


try:                                    # 행을 dict 꼴로 받는 독자가 Mapping 으로도 알아보게
    from collections.abc import Mapping as _Mapping
    _Mapping.register(PackedRow)
except Exception:                       # noqa: BLE001 — 등록은 덤이다
    pass

#: `PackedRow` 객체 하나(슬롯 6 · GC 머리 포함)와 deque 칸 — `nbytes` 의 고정 몫.
_ROW_OBJ_B = 96
#: 예외 칸 하나의 몫(dict 칸 + 군집 글자열) — 추정치.
_EXT_ITEM_B = 80


def pack_row(line) -> PackedRow:
    """화면 행(열 → 셀 dict)을 `PackedRow` 로. 이미 압축된 행은 그대로 돌려준다."""
    if type(line) is PackedRow:
        return line
    default = getattr(line, "default", None)
    if default is None:
        default = Char(" ")
    # 기본 셀은 값으로 한 벌만 쥔다 — 화면의 두 벌(`_DEFAULT_PLAIN`·`_DEFAULT_REV`)이 아닌 것
    # (시험이 지은 행 등)을 그대로 쥐면 행마다 `Char` 하나(약 150 B)가 따라온다.
    if default is not _DEFAULT_PLAIN and default is not _DEFAULT_REV:
        default = _pen_for_default(default)
    wrapped = bool(getattr(line, "wrapped", False))
    if not line:
        return PackedRow("", None, None, None, default, wrapped)
    # 빠른 길 — `_Row` 의 그림자(`_Row` 머리말)가 살아 있고 칸 수가 맞으면 셀을 안 읽는다.
    # 그림자는 열 0 부터 빈틈없이 이어지므로 «칸 수 == 그림자 끝» 이면 열이 정확히 0..끝-1 이다.
    sh = getattr(line, "_sh", None)
    if sh is not None and len(sh) > 1 and len(line) == sh[0]:
        if len(sh) == 3:
            return PackedRow(sh[2], None, None, sh[1], default, wrapped)
        texts = sh[2::2]
        pens = tuple(sh[1::2])
        text = "".join(texts)
        # 같은 펜(같은 객체)으로 이어 그린 런은 그리는 쪽이 이미 합쳤다 — 여기서 펜끼리 값을 견주지
        # 않는다(필드 열셋 튜플 비교가 SGR 촘촘한 행에서 팩 비용의 대부분이었다 · pytmux-925).
        # 값만 같은 다른 객체가 이웃하면 런이 하나 더 남을 뿐 값은 같다(bisect 가 고른다).
        starts = list(accumulate(map(len, texts), initial=0))
        starts.pop()
        return PackedRow(text, None, "".join(map(chr, starts)), pens, default, wrapped)
    n = len(line)
    if n <= len(_RANGES) and list(line) == _RANGES[n - 1]:
        cells = list(line.values())     # 열이 0..n-1 차례로 들었다(거의 전부) — 값만 복사
    else:
        n = max(line) + 1
        cells = list(map(line.get, range(n)))
        if len(line) != n:
            cells = [default if c is None else c for c in cells]
    datas = list(map(_DATA, cells))
    ext = None
    stubs = datas.count("")
    try:
        # 뒤칸("")을 표지로 바꿔 잇는다 — 칸마다 한 글자 이상이 되므로 «글자 수 == 칸 수» 면 군집이
        # 없고, 표지 수 == 뒤칸 수 면 진짜 `_SENT` 글자도 없다.
        text = "".join(map(_STUB.get, datas, datas)) if stubs else "".join(datas)
    except TypeError:                   # data 가 str 이 아닌 칸(None) — 아래 느린 길
        text = None
    if text is not None and len(text) == n and text.count(_SENT) == stubs:
        pass
    else:
        chars = []
        ext = {}
        for x, d in enumerate(datas):
            if d == "":
                chars.append(_SENT)
            elif type(d) is str and len(d) == 1 and d != _SENT:
                chars.append(d)
            else:
                chars.append(_SENT)
                ext[x] = d
        text = "".join(chars)
        ext = ext or None
    # 펜 — 거의 모든 행은 한 펜이다. 첫 칸의 펜으로 그리기 캐시(`_cells_for`)에서 집은 셀이 원래
    # 셀과 같으면 끝이다(셀이 그 캐시에서 왔으면 같은 객체라 비교가 거의 공짜다).
    first = cells[0]
    pen = _pen_for(_TAIL(first))
    if ext is None and list(map(_cells_for(pen).__getitem__, datas)) == cells:
        return PackedRow(text, None, None, pen, default, wrapped)
    starts, pens = [], []
    x = 0
    for tail, grp in groupby(map(_TAIL, cells)):
        starts.append(chr(x))
        pens.append(_pen_for(tail))
        x += sum(1 for _ in grp)
    if len(pens) == 1:
        return PackedRow(text, ext, None, pens[0], default, wrapped)
    return PackedRow(text, ext, "".join(starts), tuple(pens), default, wrapped)


#: 행 하나가 평균으로 쓸 수 있는 바이트(③ 바이트 한도 = history-limit × 이 값). 넘으면 가장 옛
#: 행부터 버린다 — 행 한도(maxlen)와 함께 거는 안전망이다. 보통 글(plain·한글·소스)은 행당
#: 200~300 B · 색이 칸마다 바뀌는 최악(dense)도 1 KB 안쪽이라 10만 행에서도 안 걸린다. 걸리는
#: 것은 아주 넓은 패널이나 결합 군집투성이 출력처럼 행 하나가 이 값을 크게 넘는 경우다.
HISTORY_ROW_BUDGET = 1536


class _PackedHistory(deque):
    """스크롤백 deque — 넣는 행을 `PackedRow` 로 압축하고 바이트 한도(③)를 지킨다.

    deque 그대로라 `len` · 인덱스 · 순회 · `maxlen` · `clear` 는 C 로 돈다. 바이트 회계는
    `append`·`clear`·`popleft`·`pop` 만 맞춘다(스크롤백을 고치는 길은 이것뿐이다).

    `dropped` = 한도(행 수·바이트)에 밀려 **맨 위에서 버린 행의 누적 수**(줄지 않는다 · `clear` 는
    안 센다). 절대 행의 원점이 그만큼 내려온 것이라 `Pane` 이 이 값의 차이로 셸 블록을 당긴다
    (pytmux-1021)."""

    __slots__ = ("nbytes", "budget", "dropped")

    def __init__(self, iterable=(), maxlen=None, budget=None) -> None:
        super().__init__((), maxlen)
        self.nbytes = 0
        self.dropped = 0
        self.budget = (budget if budget is not None
                       else (maxlen or 0) * HISTORY_ROW_BUDGET or None)
        for row in iterable:
            self.append(row)

    def __reduce__(self):
        return (type(self), (list(self), self.maxlen, self.budget))

    def __copy__(self):
        return type(self)(self, self.maxlen, self.budget)

    def append(self, row) -> None:
        if type(row) is not PackedRow:
            row = pack_row(row)
        maxlen = self.maxlen
        if maxlen is not None:
            if maxlen == 0:
                self.dropped += 1
                return
            if len(self) == maxlen:
                self.nbytes -= self[0].nbytes()
                self.dropped += 1
        deque.append(self, row)
        self.nbytes += row.nbytes()
        budget = self.budget
        if budget is not None and self.nbytes > budget:
            popleft = deque.popleft
            while self.nbytes > budget and len(self) > 1:
                self.nbytes -= popleft(self).nbytes()
                self.dropped += 1

    def extend(self, rows) -> None:
        for row in rows:
            self.append(row)

    def popleft(self):
        row = deque.popleft(self)
        self.nbytes -= row.nbytes()
        return row

    def pop(self):
        row = deque.pop(self)
        self.nbytes -= row.nbytes()
        return row

    def clear(self) -> None:
        deque.clear(self)
        self.nbytes = 0


class _History:
    """model._History 와 동일한 경량 스크롤백 홀더(top/bottom deque).

    두 deque 모두 행을 `PackedRow` 로 담는다(pytmux-894 ① · 위 머리말)."""

    __slots__ = ("top", "bottom")

    def __init__(self, maxlen: int) -> None:
        self.top = _PackedHistory(maxlen=maxlen)
        self.bottom = _PackedHistory(maxlen=maxlen)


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
        # 늘린 호스트가 홈부터 칠하는 중인가 · 그러다 딱 한 번 넘쳐 밀려난 맨 윗줄(pytmux-1104).
        self._nudge_painting = False
        self._nudge_lost = None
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

    def append_restored_history(self, rows) -> None:
        """복원 중 다음 한 화면이 통째로 확정돼 밀려날 행들. CRLF 뒤 커서는 새 줄 맨 앞이다."""
        # 직전 파서 구간도 먼저 밀어야 상한에 닿은 뒤의 순서·바이트 회계가 같다.
        top = self.history.top
        y = self.cursor.y
        for i in range(y):
            top.append(self.buffer[i])
        self.buffer.clear()
        self.cursor.y = 0
        top.extend(rows)
        self.scrolled += y + len(rows)

    # ★ 영역 맨 윗줄이 밀려나면 **영역 top 과 무관하게** 스크롤백에 담는다 — LF(index)와
    #   SU(_scroll_region_up)가 같은 규칙이다(pytmux-509 · tmux 3.6a 오라클: 영역 `3;7r`
    #   에서 LF 넷 → 히스토리 R0..R3 · `ESC[2S` → R0,R1. tmux `grid_scroll_history_region`
    #   이 그 일을 한다). 종전 SU 만 `top == 0` 일 때 담아 두 경로가 다른 답을 냈고,
    #   Claude classic 렌더러가 `ESC[2;16r`+`ESC[1S` 로 굴린 본문은 스크롤백에 안 남았다.
    def _collect(self, row) -> None:
        painting, self._nudge_painting, self._nudge_lost = self._nudge_painting, False, None
        if self.history_skip:
            if time.monotonic() < self.history_hold_until:
                self.history_skip -= 1
                if painting:
                    self._nudge_lost = row
                return
            self.history_skip = 0       # 시한이 지났다 — 안 쓰인 예산은 버린다
        self.history.top.append(row)

    def index(self) -> None:
        top, bottom = self.margins or Margins(0, self.lines - 1)
        if self.cursor.y == bottom:
            self._collect(self.buffer[top])
        super().index()

    def cursor_position(self, line=None, column=None) -> None:
        lost, self._nudge_lost = self._nudge_lost, None
        if lost is not None:
            self._undo_taller_repaint(lost, line or 1)
        super().cursor_position(line, column)
        self._nudge_painting = bool(
            self.history_skip and self.margins is None and not (self.cursor.x or self.cursor.y))

    def _undo_taller_repaint(self, lost, line) -> None:
        """늘린 호스트가 칠한 화면의 넘침을 되돌린다(pytmux-1104 · Rust `undo_taller_repaint`).

        호스트가 우리보다 한 줄 커서 칠하기가 맨 아래에서 한 줄 넘치고, 곧이어 온 CUP 은 넘치기
        **전** 의 줄을 말한다. 그대로 두면 되돌린 화면이 다시 올 때까지 글이 한 줄 위에 있고, 그동안
        친 글이 프롬프트 아랫줄에 찍힌다. 늘어난 줄이 비었고 커서가 우리 화면 안일 때만 한다."""
        bottom = self.lines - 1
        if line > self.lines or self.cursor.y != bottom or self.margins is not None:
            return
        if any(c.data not in (" ", "") for c in self.buffer[bottom].values()):
            return
        for y in range(bottom, 0, -1):
            self.buffer[y] = self.buffer[y - 1]
        self.buffer[0] = lost
        self.scrolled -= 1
        self.history_skip += 1      # 안 버렸다 — 다음에 넘칠 때 쓸 몫으로 돌려놓는다
        self.dirty.update(range(self.lines))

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
        # RIS(`ESC c`)도 화면과 스크롤백을 비운다 — 그 좌표계를 쓰는 것(스크롤·검색 매치·셸
        # 블록)이 ED 3 때와 같게 되돌려지도록 알린다(pytmux-1015). 생성 중에는 훅이 아직 없다.
        hook = getattr(self, "on_history_cleared", None)
        if hook is not None:
            hook()
