"""넓은 글자·비ASCII 셀도 펜별 셀 캐시를 나눠 쓴다(pytmux-894 ⓪).

종전 `_draw_chars` 는 글자마다 `cursor.attrs._replace(data=…)` 로 새 셀을 만들었다 — 한글 한 줄
(35자)이 셀 70개(글자 + 뒤칸 `""`)와 글자열 35개를 새로 쥐어, 스크롤백 10만 행에서 행당 14.8 KB
였다(ASCII 줄은 2.6 KB · `scripts/poc/scrollback_memory.py` 실측).

재는 것:
- **나눠 쥐나** — 같은 한글 줄을 여러 번 찍으면 스크롤백의 셀 객체 수가 줄 수와 무관하게
  (글자 종류 + 뒤칸)으로 묶이고, tracemalloc 으로 잰 행당 바이트가 ASCII 줄 수준이다.
- **내용·스타일이 그대로인가** — 넓은 글자·결합 문자·VS16·색·IRM·DECAWM 꺼짐·줄 끝 넓은 글자가 섞인
  흐름을 캐시 길과 «매번 새로 만드는» 길로 각각 먹여 격자·스크롤백·커서 펜·render 가 같다.
- **공유 셀을 고쳐도 번지지 않나** — 같은 셀을 나눠 쥔 두 칸 중 하나에 결합 문자를 얹어도 다른
  칸은 그대로다(셀이 불변이라 고치는 길은 새 셀을 만든다).

★ 뮤테이션으로 재 봤다(2026-12-10): ① `_draw_chars` 를 종전 `_replace` 로 되돌리면(캐시 우회)
«나눠 쥐나» 두 시험과 결합 시험이, ② `_draw_chars` 가 펜 대신 기본 펜으로 캐시를 찾으면 «펜»
시험과 결합 시험이, ③ 캐시를 펜과 무관한 한 벌로 두면 «내용·스타일» 등가 시험이 붉어진다.
"""
import random
import tracemalloc

import harness  # noqa: F401  (경로 설정)
from harness import patched
from pytmuxlib import nativescreen
from pytmuxlib.model import Pane

_HANGUL = "가나다라마바사아자차카타파하거너더러머버서어저처커터퍼허고노도로모보소오조초"


def _reset():
    nativescreen._CELL_CACHE.clear()
    nativescreen._CELL_COUNT = 0


class _Fresh:
    """캐시를 거치지 않는 `_cells_for` — 셀을 부를 때마다 새로 만든다(종전 `_replace` 와 같은 값)."""

    def __init__(self, attrs):
        self.attrs = attrs

    def __getitem__(self, ch):
        return self.attrs._replace(data=ch)


def _wide_lines(n: int, start: int = 0) -> bytes:
    k = len(_HANGUL)
    return "".join(f"{i:7d} " + "".join(_HANGUL[(i + j) % k] for j in range(35)) + "\r\n"
                   for i in range(start, start + n)).encode()


def _feed(p: Pane, data: bytes, chunk: int = 8192) -> None:
    for i in range(0, len(data), chunk):
        p.feed(data[i:i + chunk])


async def test_wide_cells_are_shared_across_rows():
    """한글 줄 400개 — 스크롤백 셀 객체가 줄 수가 아니라 글자 종류로 묶인다."""
    _reset()
    p = Pane(pid=-1, fd=-1, cols=80, rows=24, history_limit=1000)
    _feed(p, _wide_lines(424))
    hist = list(p._main.history.top)
    assert len(hist) >= 400
    hangul = [c for row in hist for c in row.values() if not c.data.isascii() or c.data == ""]
    assert len(hangul) >= 400 * 70, len(hangul)
    distinct = len({id(c) for c in hangul})
    # 글자 35종(돌려 쓰는 표가 46자라 줄마다 다르지만 합해 46종) + 뒤칸 "" 하나 — 펜은 하나다.
    assert distinct <= len(_HANGUL) + 1, f"한글 셀 {len(hangul)}칸이 객체 {distinct}개를 쥔다"
    _reset()


async def test_wide_scrollback_bytes_per_row_near_ascii():
    """tracemalloc 으로 잰 한글 줄의 행당 바이트가 ASCII 줄 수준이다(종전 약 15.5 KB/행)."""
    _reset()
    rows = 2000
    _feed(Pane(pid=-1, fd=-1, cols=80, rows=24, history_limit=rows + 10), _wide_lines(50))
    tracemalloc.start()
    try:
        base = tracemalloc.get_traced_memory()[0]
        p = Pane(pid=-1, fd=-1, cols=80, rows=24, history_limit=rows + 10)
        _feed(p, _wide_lines(rows + 24, start=50))
        used = tracemalloc.get_traced_memory()[0] - base
    finally:
        tracemalloc.stop()
    per_row = used / len(p._main.history.top)
    # ASCII 78칸 줄의 행 dict 가 약 2.6 KB · 여유를 두어 4 KB. 종전 길은 약 15.5 KB 라 크게 넘는다.
    assert per_row < 4000, f"한글 스크롤백 행당 {per_row:.0f} B"
    _reset()


def _stream(rng: random.Random, n: int) -> str:
    """넓은 글자·결합·VS16·색·IRM·DECAWM 꺼짐·커서 이동이 섞인 흐름."""
    parts = []
    pool = ["가", "나", "한", "글", "漢", "字", "👍", "🧑‍💻", "é", "가",
            "☺️", "a", "Z", " ", "~", "́", "️", "é", "ñ", "Ω"]
    for _ in range(n):
        r = rng.random()
        if r < 0.15:
            parts.append("\x1b[38;5;%dm" % rng.randrange(256))
        elif r < 0.2:
            parts.append("\x1b[1;48;2;%d;%d;%dm" % (rng.randrange(256), rng.randrange(256),
                                                     rng.randrange(256)))
        elif r < 0.23:
            parts.append("\x1b[0m")
        elif r < 0.27:
            parts.append("\r\n")
        elif r < 0.29:
            parts.append("\x1b[4h" if rng.random() < 0.5 else "\x1b[4l")       # IRM
        elif r < 0.31:
            parts.append("\x1b[?7l" if rng.random() < 0.5 else "\x1b[?7h")     # DECAWM
        elif r < 0.34:
            parts.append("\x1b[%d;%dH" % (rng.randrange(1, 9), rng.randrange(1, 31)))
        parts.append("".join(rng.choice(pool) for _ in range(rng.randint(1, 25))))
    return "".join(parts)


def _snap(p: Pane):
    scr = p.screen
    rows = [[tuple(scr.buffer[y][x]) for x in range(scr.columns)] for y in range(scr.lines)]
    hist = [[tuple(ln[x]) for x in range(scr.columns)] for ln in scr.history.top]
    return rows, hist, tuple(scr.cursor.attrs), (scr.cursor.x, scr.cursor.y), p.render(True)


def _run(data: bytes, chunk: int):
    p = Pane(pid=-1, fd=-1, cols=30, rows=8)
    _feed(p, data, chunk)
    return _snap(p)


async def test_wide_grid_and_style_unchanged():
    """캐시 길과 «매번 새로 만드는» 길이 셀·스크롤백·커서·render 를 똑같이 낸다."""
    rng = random.Random(894)
    for _ in range(20):
        data = _stream(rng, 200).encode("utf-8")
        chunk = rng.choice([1, 3, 64, 8192])
        with patched(nativescreen, _cells_for=_Fresh):
            want = _run(data, chunk)
        _reset()
        got = _run(data, chunk)
        with patched(nativescreen, _CELL_CACHE_MAX=2, _CELL_BUDGET=5):   # 계속 넘쳐 비워질 때도
            _reset()
            tight = _run(data, chunk)
        assert got == want, f"캐시 길이 격자를 바꿨다: {data[:120]!r}…"
        assert tight == want, f"넘치는 캐시가 격자를 바꿨다: {data[:120]!r}…"
    _reset()


async def test_wide_cells_carry_the_pen_in_effect():
    """넓은 글자·좁은 비ASCII·뒤칸이 **그 순간의 펜**을 그대로 쥔다 — 색·굵게·밑줄·반전·링크.

    위 등가 시험은 기준 길도 같은 `_draw_chars` 를 지나므로 «펜을 잘못 집는» 결함은 양쪽이 같이
    틀려 못 잡는다. 여기서는 같은 SGR 을 **ASCII 빠른 길**(`_draw_ascii` · 다른 코드)로 그린 칸을
    기준으로 삼아 펜(글자만 뺀 셀)을 대조한다."""
    seq = ["\x1b[38;5;196m{0}", "\x1b[1;4;48;2;1;2;3m{1}{2}", "\x1b[7m{3}",
           "\x1b]8;;https://x.test\x1b\{4}\x1b]8;;\x1b\\", "\x1b[0m{5}"]
    wide = ("가", "한", "é", "字", "글", "나")
    _reset()
    p = Pane(pid=-1, fd=-1, cols=20, rows=4)
    p.feed("".join(seq).format(*wide).encode())
    q = Pane(pid=-1, fd=-1, cols=20, rows=4)
    q.feed("".join(seq).format(*"ABCDEF").encode())
    got, ref = p.screen.buffer[0], q.screen.buffer[0]
    # 넓은 글자는 두 칸(글자 + 뒤칸 "") · é 는 한 칸 — ASCII 기준의 x 와 짝지운다.
    pairs = [(0, 0), (1, 0), (2, 1), (3, 1), (4, 2), (5, 3), (6, 3), (7, 4), (8, 4),
             (9, 5), (10, 5)]
    for gx, rx in pairs:
        assert got[gx]._replace(data="") == ref[rx]._replace(data=""), (gx, got[gx], ref[rx])
    assert [got[x].data for x in (0, 1, 2, 4, 5, 6, 9)] == ["가", "", "한", "é", "字", "", "나"]
    assert ref[0].fg != "default" and ref[1].bold and ref[3].reverse and ref[4].link
    # 같은 펜·같은 글자는 같은 셀이고, 펜이 다르면 다른 셀이다.
    p.feed("\r\n\x1b[38;5;196m가\x1b[0m가".encode())
    row = p.screen.buffer[1]
    assert row[0] is got[0] and row[2] is not got[0] and row[2].fg == "default"
    _reset()


async def test_attaching_to_a_shared_cell_does_not_leak():
    """같은 셀을 나눠 쥔 두 칸 — 한 칸에 결합 문자를 얹어도 다른 칸은 그대로다."""
    _reset()
    p = Pane(pid=-1, fd=-1, cols=20, rows=4)
    p.feed("\x1b[31m가\r\n가́".encode())
    scr = p.screen
    first, second = scr.buffer[0][0], scr.buffer[1][0]
    assert first.data == "가" and first.fg == "red", first
    assert second.data == "가́", second
    assert first is not second
    # 처음 «가» 를 찍은 셀이 캐시에 그대로 남아 있다(결합이 그것을 제자리에서 바꾸지 않았다).
    assert nativescreen._cells_for(first._replace(data=" "))["가"] is first
    p.feed("\r\n가".encode())
    assert scr.buffer[2][0] is first, "같은 펜·같은 글자인데 셀을 나눠 쥐지 않았다"
    assert scr.buffer[0][0].data == "가"
    _reset()
