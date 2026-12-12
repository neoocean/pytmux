"""kitty 유니코드 플레이스홀더(``U=1``) — 셀 글자를 그림 조각으로 읽는 법(pytmux-793 후속).

스펙: https://sw.kovidgoyal.net/kitty/graphics-protocol/#unicode-placeholders — 앱은 그림을
``a=T,U=1``(또는 ``a=p,U=1``)로 **가상 배치**만 만들고, 그림이 설 자리에는 스스로 글자를 찍는다:

  · 글자 = ``U+10EEEE`` (사설 영역 플레이스홀더) + 결합 분음 부호 최대 셋
    — 첫째 = 그림 안 **줄** 번호 · 둘째 = **열** 번호 · 셋째 = 그림 id 의 **최상위 바이트**
    (번호 = 아래 ``DIACRITICS`` 표의 차례).
  · **전경색** = 그림 id 의 아래 24비트(``38;2;r;g;b`` → ``r<<16|g<<8|b`` · ``38;5;n`` → ``n``).
  · **밑줄색** = 배치 id(없으면 그 그림의 아무 가상 배치 — 가장 최근 것).
  · 분음 부호가 빠지면 **왼쪽 칸에서 잇는다**: 왼쪽 칸이 같은 그림·배치·줄의 플레이스홀더면
    줄은 그대로 · 열은 +1 · 최상위 바이트도 그대로. 이을 칸이 없으면 0.

이 방식은 그림이 **보통 글자**로 화면에 서므로 스크롤·스크롤백·재접속·원격·접힘이 글과 함께
공짜로 맞는다 — kitty 가 tmux 같은 멀티플렉서 안에서도 그림이 서게 만든 모드다.

★ **어디서 풀까 — 서버다**(결정 · pytmux-793 후속): 서버가 화면 셀을 읽어 플레이스홀더 칸의
   연속 구간마다 **보통 배치**(``img-place`` 의 한 줄짜리 항목 · ``src`` = 그 칸들이 덮는 그림 조각)
   를 만들어 기존 와이어로 보낸다. 그래서
   · GUI 클라는 **바뀌지 않는다**(와이어·픽스처·패리티 래칫 불변 — 옛 GUI 도 그대로 그린다).
   · 원격 보기는 상류 서버가 이미 풀어 보낸 배치를 중계하므로 하류도 그대로다.
   · 접힌 패널은 원본 행 좌표의 배치라 ``serverio._fold_img_wire`` 의 숨김·옮김을 그대로 탄다.
   글리프: 살아 있는 가상 배치로 풀리는 칸은 서버가 클라에 **빈칸**(바탕은 그대로)으로 보낸다
   (``Pane._serialize_row`` ← ``ImageEngine.placeholder_blanks``) — 투명 그림·``z<0`` 그림 아래로
   사설 영역 글리프가 비치지 않는다. 격자(스크롤백·재시작 영속·``capture-pane``)의 셀은 그대로다.
   원격 보기는 상류가 이미 비운 행을 중계하고, 접힘은 같은 ``_serialize_row`` 를 탄다.

★ **맞춤(fit)**: 가상 배치의 상자(``cols × rows`` 칸) 안에 그림을 **종횡비를 지켜 맞추고 가운데에**
   둔다(kitty 와 같다). 칸 경계를 그림 픽셀로 옮긴 값을 반올림해 쓰므로 이웃 구간 사이에 틈이 없다.
   상자의 여백에만 걸친 칸은 그리지 않고, 여백에 **반쯤** 걸친 가장자리 칸은 그 조각을 칸 하나에
   늘려 그린다(와이어가 칸 안 크기를 못 실어서 — 왜곡은 가장자리 한 칸 안이다).

표(``DIACRITICS``)의 출처: kitty 의 ``gen/rowcolumn-diacritics.txt``(297자). kitty 는 GPLv3 이지만
**그 파일을 베끼지 않았다** — 그 파일 머리말이 밝힌 규칙(Unicode 6.0.0 에 있던 글자 중 일반 범주
``Mn`` · 결합 클래스 230 · 분해 매핑 없음 · 다른 글자의 정준 분해에 안 쓰임 — 그래야 NFC 가 순서를
바꾸거나 합치지 않는다)으로 **Unicode 데이터에서 다시 뽑았다**(이 상자의 오프라인 자료: Python
``unicodedata`` 15.1 + Git for Windows 의 Perl ``unicore/lib/In/6_0.pl``). 결과 297자 · 첫머리
``U+0305 U+030D U+030E …`` · 끝 ``U+1D244`` 가 kitty 표와 같다. Unicode 데이터는 Unicode License v3
(https://www.unicode.org/license.txt) 아래 자유롭게 쓸 수 있다. 성질 검증 =
``tests/test_kitty_placeholder.py::test_diacritics_table_*``.
"""
from __future__ import annotations

from typing import Callable, Iterable, Optional

PLACEHOLDER = "\U0010EEEE"

# 줄·열 번호 분음 부호(차례 = 번호). 위 머리말의 규칙으로 Unicode 데이터에서 다시 뽑은 표.
DIACRITICS = (
    0x0305, 0x030D, 0x030E, 0x0310, 0x0312, 0x033D, 0x033E, 0x033F, 0x0346, 0x034A,
    0x034B, 0x034C, 0x0350, 0x0351, 0x0352, 0x0357, 0x035B, 0x0363, 0x0364, 0x0365,
    0x0366, 0x0367, 0x0368, 0x0369, 0x036A, 0x036B, 0x036C, 0x036D, 0x036E, 0x036F,
    0x0483, 0x0484, 0x0485, 0x0486, 0x0487, 0x0592, 0x0593, 0x0594, 0x0595, 0x0597,
    0x0598, 0x0599, 0x059C, 0x059D, 0x059E, 0x059F, 0x05A0, 0x05A1, 0x05A8, 0x05A9,
    0x05AB, 0x05AC, 0x05AF, 0x05C4, 0x0610, 0x0611, 0x0612, 0x0613, 0x0614, 0x0615,
    0x0616, 0x0617, 0x0657, 0x0658, 0x0659, 0x065A, 0x065B, 0x065D, 0x065E, 0x06D6,
    0x06D7, 0x06D8, 0x06D9, 0x06DA, 0x06DB, 0x06DC, 0x06DF, 0x06E0, 0x06E1, 0x06E2,
    0x06E4, 0x06E7, 0x06E8, 0x06EB, 0x06EC, 0x0730, 0x0732, 0x0733, 0x0735, 0x0736,
    0x073A, 0x073D, 0x073F, 0x0740, 0x0741, 0x0743, 0x0745, 0x0747, 0x0749, 0x074A,
    0x07EB, 0x07EC, 0x07ED, 0x07EE, 0x07EF, 0x07F0, 0x07F1, 0x07F3, 0x0816, 0x0817,
    0x0818, 0x0819, 0x081B, 0x081C, 0x081D, 0x081E, 0x081F, 0x0820, 0x0821, 0x0822,
    0x0823, 0x0825, 0x0826, 0x0827, 0x0829, 0x082A, 0x082B, 0x082C, 0x082D, 0x0951,
    0x0953, 0x0954, 0x0F82, 0x0F83, 0x0F86, 0x0F87, 0x135D, 0x135E, 0x135F, 0x17DD,
    0x193A, 0x1A17, 0x1A75, 0x1A76, 0x1A77, 0x1A78, 0x1A79, 0x1A7A, 0x1A7B, 0x1A7C,
    0x1B6B, 0x1B6D, 0x1B6E, 0x1B6F, 0x1B70, 0x1B71, 0x1B72, 0x1B73, 0x1CD0, 0x1CD1,
    0x1CD2, 0x1CDA, 0x1CDB, 0x1CE0, 0x1DC0, 0x1DC1, 0x1DC3, 0x1DC4, 0x1DC5, 0x1DC6,
    0x1DC7, 0x1DC8, 0x1DC9, 0x1DCB, 0x1DCC, 0x1DD1, 0x1DD2, 0x1DD3, 0x1DD4, 0x1DD5,
    0x1DD6, 0x1DD7, 0x1DD8, 0x1DD9, 0x1DDA, 0x1DDB, 0x1DDC, 0x1DDD, 0x1DDE, 0x1DDF,
    0x1DE0, 0x1DE1, 0x1DE2, 0x1DE3, 0x1DE4, 0x1DE5, 0x1DE6, 0x1DFE, 0x20D0, 0x20D1,
    0x20D4, 0x20D5, 0x20D6, 0x20D7, 0x20DB, 0x20DC, 0x20E1, 0x20E7, 0x20E9, 0x20F0,
    0x2CEF, 0x2CF0, 0x2CF1, 0x2DE0, 0x2DE1, 0x2DE2, 0x2DE3, 0x2DE4, 0x2DE5, 0x2DE6,
    0x2DE7, 0x2DE8, 0x2DE9, 0x2DEA, 0x2DEB, 0x2DEC, 0x2DED, 0x2DEE, 0x2DEF, 0x2DF0,
    0x2DF1, 0x2DF2, 0x2DF3, 0x2DF4, 0x2DF5, 0x2DF6, 0x2DF7, 0x2DF8, 0x2DF9, 0x2DFA,
    0x2DFB, 0x2DFC, 0x2DFD, 0x2DFE, 0x2DFF, 0xA66F, 0xA67C, 0xA67D, 0xA6F0, 0xA6F1,
    0xA8E0, 0xA8E1, 0xA8E2, 0xA8E3, 0xA8E4, 0xA8E5, 0xA8E6, 0xA8E7, 0xA8E8, 0xA8E9,
    0xA8EA, 0xA8EB, 0xA8EC, 0xA8ED, 0xA8EE, 0xA8EF, 0xA8F0, 0xA8F1, 0xAAB0, 0xAAB2,
    0xAAB3, 0xAAB7, 0xAAB8, 0xAABE, 0xAABF, 0xAAC1, 0xFE20, 0xFE21, 0xFE22, 0xFE23,
    0xFE24, 0xFE25, 0xFE26, 0x10A0F, 0x10A38, 0x1D185, 0x1D186, 0x1D187, 0x1D188, 0x1D189,
    0x1D1AA, 0x1D1AB, 0x1D1AC, 0x1D1AD, 0x1D242, 0x1D243, 0x1D244,
)
_INDEX = {chr(c): i for i, c in enumerate(DIACRITICS)}

# 기본 16색 이름(``vtconst.FG_ANSI``·``FG_AIXTERM`` 의 값) → 256색 번호. ``30``~``37``·``90``~``97`` 로
# 칠한 플레이스홀더도 ``38;5;n`` 과 같은 번호로 읽는다(오타 이름 ``bfightmagenta`` 는 배경 표뿐).
_NAMED = {name: i for i, name in enumerate(
    ("black", "red", "green", "brown", "blue", "magenta", "cyan", "white"))}
_NAMED.update({"bright" + name: i + 8 for name, i in list(_NAMED.items())})


def _palette() -> dict:
    from .vtconst import FG_BG_256
    out: dict = {}
    for i, h in enumerate(FG_BG_256):
        out.setdefault(h, []).append(i)
    return out


_PALETTE: Optional[dict] = None


def color_ids(color: str) -> tuple:
    """셀의 색 값 → 그 색이 뜻할 수 있는 id 후보(앞이 먼저). ``default`` 는 ``()``.

    격자는 ``38;5;n`` 을 **팔레트의 RGB 글**로 담아(``vtconst.FG_BG_256`` · pyte 동형) 번호를 잃는다
    — 그래서 6자리 글은 «트루컬러 값» 을 먼저, 그 RGB 를 갖는 팔레트 번호들을 그다음 후보로 낸다
    (부르는 쪽이 실제로 있는 그림/배치로 고른다)."""
    global _PALETTE
    if not color or color == "default":
        return ()
    if color in _NAMED:
        return (_NAMED[color],)
    if len(color) == 6:
        try:
            v = int(color, 16)
        except ValueError:
            return ()
        if _PALETTE is None:
            _PALETTE = _palette()
        return (v, *[i for i in _PALETTE.get(color, ()) if i != v])
    return ()


def parse_cell(data: str) -> Optional[tuple]:
    """셀 글 → (줄, 열, 최상위 바이트) — 빠진 것은 None. 플레이스홀더가 아니면 None.
    분음 부호가 아닌 글자를 만나면 거기서 멈춘다(그 뒤는 안 읽는다)."""
    if not data.startswith(PLACEHOLDER):
        return None
    out = [None, None, None]
    for k, ch in enumerate(data[1:4]):
        i = _INDEX.get(ch)
        if i is None:
            break
        out[k] = i
    return tuple(out)


def scan_line(line, columns: int) -> list:
    """한 행의 플레이스홀더 칸들 → ``[(x, fg, ul, 줄, 열, 최상위)]`` (왼쪽 잇기 규칙을 적용한 값).

    ``line`` = 열 → 셀(``.data``·``.fg``·``.ul_color``) 매핑(격자의 희소 dict). 플레이스홀더가 없는
    행은 값들을 한 번 훑고 빈 목록이다."""
    items = line.items() if hasattr(line, "items") else enumerate(line)   # 목록 행(미리보기 빈 행)
    xs = sorted(x for x, c in items
                if 0 <= x < columns and c.data.startswith(PLACEHOLDER))
    out = []
    prev = None                       # 바로 왼쪽 칸의 결과(이어질 때만 쓴다)
    for x in xs:
        cell = line[x]
        row, col, msb = parse_cell(cell.data)
        fg, ul = cell.fg, getattr(cell, "ul_color", "default")
        p = prev if prev is not None and prev[0] == x - 1 else None
        if (p is not None and p[1] == fg and p[2] == ul
                and (row is None or row == p[3])
                and (msb is None or msb == p[5])):
            if row is None:
                row = p[3]
            if col is None:
                col = p[4] + 1
            if msb is None:
                msb = p[5]
        cur = (x, fg, ul, row or 0, col or 0, msb or 0)
        out.append(cur)
        prev = cur
    return out


def runs(cells: list, resolve: Callable) -> list:
    """``scan_line`` 의 칸들 → 연속 구간 ``[(x0, n, key, 줄, 열0)]``.

    ``resolve(fg, ul, msb)`` → 그 칸이 가리키는 가상 배치의 키(없으면 None — 그 칸은 그리지 않는다).
    같은 키 · 같은 줄 · 열이 1씩 느는 이웃 칸은 한 구간이다."""
    out: list = []
    cache: dict = {}
    for x, fg, ul, row, col, msb in cells:
        k = (fg, ul, msb)
        if k not in cache:
            cache[k] = resolve(fg, ul, msb)
        key = cache[k]
        if key is None:
            continue
        if out:
            x0, n, pkey, prow, pcol = out[-1]
            if pkey == key and prow == row and x0 + n == x and pcol + n == col:
                out[-1] = (x0, n + 1, pkey, prow, pcol)
                continue
        out.append((x, 1, key, row, col))
    return out


def box_size(cols: int, rows: int, sw: int, sh: int, cell_px: tuple) -> tuple:
    """가상 배치의 상자(칸) — ``c``/``r`` 중 빠진 것은 그림 종횡비로 채운다(kitty 와 같다)."""
    cw, ch = cell_px
    if cols and rows:
        return cols, rows
    if cols:
        return cols, max(1, -(-(cols * cw * sh) // (sw * ch)))
    if rows:
        return max(1, -(-(rows * ch * sw) // (sh * cw))), rows
    return max(1, -(-sw // cw)), max(1, -(-sh // ch))


def tile(src: tuple, box: tuple, cell_px: tuple, row: int, col0: int, n: int) -> Optional[tuple]:
    """상자 안 ``row`` 줄 · ``[col0, col0+n)`` 열이 덮는 그림 조각 → (앞에서 뺀 칸, 칸 수, src).

    ``src`` = 그림에서 쓸 사각형(sx, sy, sw, sh — 픽셀). 상자 밖 칸이나 여백에만 걸친 칸은 빼고,
    남는 것이 없으면 None. src 의 폭·높이는 늘 1 이상이다(0 은 와이어에서 «끝까지» 다)."""
    sx, sy, sw, sh = src
    cols, rows = box
    cw, ch = cell_px
    if not (0 <= row < rows) or sw <= 0 or sh <= 0:
        return None
    lo, hi = max(col0, 0), min(col0 + n, cols)
    if lo >= hi:
        return None
    s = min(cols * cw / sw, rows * ch / sh)
    ox = (cols * cw - sw * s) / 2
    oy = (rows * ch - sh * s) / 2

    def ex(k: int) -> int:
        return min(max(sx + round((k * cw - ox) / s), sx), sx + sw)

    def ey(k: int) -> int:
        return min(max(sy + round((k * ch - oy) / s), sy), sy + sh)

    y0, y1 = ey(row), ey(row + 1)
    if y1 <= y0:
        return None
    while lo < hi and ex(lo + 1) <= ex(lo):       # 왼쪽 여백에만 걸친 칸
        lo += 1
    while hi > lo and ex(hi) <= ex(hi - 1):       # 오른쪽 여백에만 걸친 칸
        hi -= 1
    if lo >= hi:
        return None
    x0, x1 = ex(lo), ex(hi)
    return lo - col0, hi - lo, (x0, y0, max(1, x1 - x0), max(1, y1 - y0))


def wire_rows(rows: Iterable, columns: int, resolve: Callable, emit: Callable) -> None:
    """``rows`` = ``(절대 행, 행)`` 들 → 구간마다 ``emit(절대 행, x, 칸 수, key, src, (줄, 열))``.
    ``resolve(fg, ul, msb)`` → ``(key, src, box, cell_px)`` 또는 None(``key`` 는 해시 가능한
    가상 배치 이름 — 같은 key 의 이웃 칸이 한 구간이 된다). 마지막 ``(줄, 열)`` 은 그 구간 첫 칸이
    가상 배치 **상자 안에서** 차지하는 자리다(정본 TUI 의 호스트 통과가 상자 하나로 다시 세운다 ·
    pytmux-892 · ``kittygfx.wire_placeholders`` 의 ``box``)."""
    found: dict = {}

    def res(fg, ul, msb):
        got = resolve(fg, ul, msb)
        if got is None:
            return None
        found[got[0]] = got
        return got[0]

    for absrow, line in rows:
        cells = scan_line(line, columns)
        if not cells:
            continue
        for x0, n, key, row, col in runs(cells, res):
            _key, src, box, cell_px = found[key]
            t = tile(src, box, cell_px, row, col, n)
            if t is None:
                continue
            skip, m, s = t
            emit(absrow, x0 + skip, m, key, s, (row, col + skip))
