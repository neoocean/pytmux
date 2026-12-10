"""셀 캐시(`nativescreen._CELL_CACHE`) 상한 — 넘쳐도 결과가 같고, 메모리가 묶인다(pytmux-920).

캐시는 「펜 → 글자 → 셀」 이고 `_draw_ascii` 만 쓴다. 위험은 둘이다.
- 넘쳐 비울 때 **지금 그리는 구간**이 낡은 셀이나 다른 펜의 셀을 집으면 격자가 갈린다.
- 상한이 펜 수만 세면 펜마다 글자 종류가 늘 때 메모리가 펜 상한 × 95 셀까지 자란다.

★ 뮤테이션으로 재 봤다(2026-12-10): ① `_cells_for` 의 비우기를 지우면 펜 상한 시험이,
② `__missing__` 의 총량 검사를 지우면 셀 총량 시험이, ③ 펜 상한을 512 로 되돌리면 트루컬러
작업 집합 시험이 붉어진다. ④ 비울 때 `_CELL_COUNT` 를 0 으로 안 돌리면 같은 펜의 다음
글자마다 다시 비워 적중이 사라진다 — 총량 시험의 「비운 뒤에는 다시 쌓인다」 단언이 붉어진다.
"""
import os
import random
import sys

import harness  # noqa: F401  (경로 설정)
from harness import patched
from pytmuxlib import nativescreen
from pytmuxlib.model import Pane
from pytmuxlib.nativescreen import Char

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                "scripts", "poc"))
import perf_workloads as wl  # noqa: E402


def _reset():
    nativescreen._CELL_CACHE.clear()
    nativescreen._CELL_COUNT = 0


def _cells_total():
    return sum(len(c) for c in nativescreen._CELL_CACHE.values())


def _stream(rng: random.Random, n: int) -> bytes:
    """펜이 무척 많은 색 출력 — 트루컬러 단어 · 256색 · 굵게 · 줄바꿈 · 화면 지우기."""
    out = []
    for _ in range(n):
        r = rng.random()
        if r < 0.5:
            out.append("\x1b[38;2;%d;%d;%dm" % (rng.randrange(256), rng.randrange(256),
                                               rng.randrange(256)))
        elif r < 0.6:
            out.append("\x1b[1;38;5;%dm" % rng.randrange(256))
        elif r < 0.65:
            out.append("\x1b[0m")
        elif r < 0.7:
            out.append("\r\n")
        elif r < 0.72:
            out.append("\x1b[H\x1b[2J")
        out.append("".join(rng.choice("abcXYZ019 _-~") for _ in range(rng.randint(1, 30))))
    return "".join(out).encode()


def _snap(p: Pane):
    scr = p.screen
    rows = [[tuple(scr.buffer[y][x]) for x in range(scr.columns)] for y in range(scr.lines)]
    hist = [[tuple(ln[x]) for x in range(scr.columns)] for ln in scr.history.top]
    return rows, hist, tuple(scr.cursor.attrs), p.render(True)


def _run(data: bytes, chunk: int):
    p = Pane(pid=-1, fd=-1, cols=60, rows=10)
    for i in range(0, len(data), chunk):
        p.feed(data[i:i + chunk])
    return _snap(p)


async def test_overflow_keeps_the_grid_identical():
    """상한을 아주 작게 해 계속 넘쳐도 — 캐시 없이 매번 새로 만든 길과 셀·스크롤백·render 가 같다."""
    rng = random.Random(920)
    for _ in range(12):
        data = _stream(rng, 300)
        chunk = rng.choice([1, 5, 64, 8192])
        with patched(nativescreen, _CELL_CACHE_MAX=3, _CELL_BUDGET=7):
            _reset()
            tight = _run(data, chunk)
        with patched(nativescreen, _cells_for=lambda attrs: nativescreen._CellsFor(attrs)):
            want = _run(data, chunk)
        _reset()
        roomy = _run(data, chunk)
        assert tight == want, f"넘치는 캐시가 격자를 바꿨다: {data[:120]!r}…"
        assert roomy == want, f"캐시 길이 격자를 바꿨다: {data[:120]!r}…"
    _reset()


async def test_pen_cap_bounds_the_cache():
    """펜이 상한보다 많이 와도 캐시의 펜 수는 상한을 안 넘는다."""
    _reset()
    for i in range(nativescreen._CELL_CACHE_MAX + 50):
        nativescreen._cells_for(Char(" ", fg=f"{i:06x}"))["x"]
        assert len(nativescreen._CELL_CACHE) <= nativescreen._CELL_CACHE_MAX
    _reset()


async def test_cell_budget_bounds_memory_even_when_pens_stay():
    """펜은 상한 안이어도 펜마다 글자 종류가 늘면 — 셀 총량이 `_CELL_BUDGET` 을 안 넘는다.

    펜 상한만 두면 최악이 펜 상한 × 95 셀이다(인쇄 가능 ASCII · CPython 3.13 에서 약 73 MB)."""
    ascii95 = [chr(c) for c in range(32, 127)]
    with patched(nativescreen, _CELL_CACHE_MAX=64, _CELL_BUDGET=500):
        _reset()
        pens = [Char(" ", fg=f"{i:06x}") for i in range(50)]      # 펜 상한(64) 안
        peak = 0
        for _ in range(3):
            for pen in pens:
                cell = nativescreen._cells_for(pen).__getitem__
                for ch in ascii95:
                    got = cell(ch)
                    assert got == pen._replace(data=ch)
                    peak = max(peak, _cells_total())
        assert peak <= nativescreen._CELL_BUDGET, peak
        # 비운 뒤에는 다시 쌓인다(카운터가 비우기와 함께 0 으로 돌아간다). 안 돌아가면 그 뒤로는
        # 놓칠 때마다 비워 캐시가 늘 빈다 — 상한은 지키지만 캐시가 아무것도 안 한다.
        # 3 바퀴 × 50 펜 × 95 = 14250 셀 · 상한 500 → 마지막 비우기 뒤 250 셀이 남아야 한다.
        assert _cells_total() >= len(ascii95), _cells_total()
        assert any(len(c) == len(ascii95) for c in nativescreen._CELL_CACHE.values())
    _reset()


async def test_truecolor_build_log_fits_without_clearing():
    """W2 트루컬러(펜 약 515종)가 한 번도 안 비우고 다 든다 — 종전 상한 512 는 1 MB 마다
    스무 번 넘게 통째로 비워 처리량을 깎았다(pytmux-920 · 2.5 → 3.7 MB/s)."""
    data = wl.generate("color-truecolor", 300_000)
    _reset()
    p = Pane(pid=-1, fd=-1, cols=200, rows=50)
    for i in range(0, len(data), 8192):
        p.feed(data[i:i + 8192])
    pens = len(nativescreen._CELL_CACHE)
    assert pens > 512, f"트루컬러 작업 집합이 캐시에 안 남았다(펜 {pens})"
    assert pens < nativescreen._CELL_CACHE_MAX
    assert nativescreen._CELL_COUNT == _cells_total() < nativescreen._CELL_BUDGET
    _reset()
