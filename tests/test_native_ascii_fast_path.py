"""ASCII 빠른 길(pytmux-781)은 글자당 길과 **같은 격자**를 낸다 — 차분 퍼저.

서버 처리량(0.5 MB/s)의 거의 전부가 `nativescreen._draw_impl` 의 글자당 루프였다.
그래서 인쇄 가능 ASCII 연속 구간은 `_draw_ascii` 가 줄 단위로 한 번에 쓴다. 이 파일은
같은 바이트를 두 길에 각각 먹여 **화면 전체가 같음**을 잰다 — 셀(글·속성 전부)·커서·
soft-wrap 표식·스크롤백·alt 화면까지.

대조군은 문자표 변환 뒤 모든 글자를 `_draw_chars` 로 그린다. 스트림은 빠른 길이
틀리기 쉬운 자리를 일부러 섞는다: 폭 2 글자 쌍의 앞칸/뒤칸 위에 ASCII 를 덮기 · 줄 끝
넘김 · DECAWM 끄기 · IRM · 군집(ZWJ·지역 지시자·VS16) · 결합 문자 · SGR · 커서 이동 ·
alt 화면 · 스크롤 영역.

★ 뮤테이션으로 재 봤다: `_draw_ascii` 의 구간 끝 `_break_wide_pair` 호출을 지우거나,
줄 넘김 전 `dirty.add` 를 빼면 아래가 붉어진다(후자는 dirty 비교 시험).
"""
import random

import harness  # noqa: F401  (경로 설정)
from harness import patched
from pytmuxlib import cellwidth, nativescreen
from pytmuxlib.model import Pane

_PIECES = [
    "hello", "x", " ", "abc def ghi", "0123456789" * 3, "~!@#$%^&*()_+",
    "가", "나다", "漢字", "😀", "⚠️", "👨‍👩‍👧", "🇰🇷", "🇰",
    "é", "‍", "é", "\t", "\r", "\n", "\r\n", "\b",
    "\x1b[1;31m", "\x1b[0m", "\x1b[4:3m", "\x1b[2m", "\x1b[7m",
    "\x1b[H", "\x1b[5;7H", "\x1b[3G", "\x1b[K", "\x1b[2J", "\x1b[1P", "\x1b[2@",
    "\x1b[?7l", "\x1b[?7h", "\x1b[4h", "\x1b[4l",
    "\x1b[?1049h", "\x1b[?1049l", "\x1b[2;5r", "\x1b[r", "\x1bM", "\x1bD",
    "\x1b(0", "\x1b(B", "lqqk",
]


def _stream(rng: random.Random, n: int) -> bytes:
    out = []
    for _ in range(n):
        p = rng.choice(_PIECES)
        if rng.random() < 0.15:
            p = p * rng.randint(2, 30)      # 긴 구간 — 줄 여러 개를 넘긴다
        out.append(p)
    return "".join(out).encode("utf-8")


def _snap(screen) -> dict:
    rows = []
    for y in range(screen.lines):
        line = screen.buffer[y]
        rows.append((tuple(line[x] for x in range(screen.columns)),
                     bool(getattr(line, "wrapped", False))))
    hist = getattr(screen, "history", None)
    h = None
    if hist is not None:
        h = ([tuple(sorted(r.items())) for r in hist.top],
             [tuple(sorted(r.items())) for r in hist.bottom])
    return {"rows": rows, "cursor": (screen.cursor.x, screen.cursor.y,
                                     screen.cursor.attrs),
            "hist": h}


def _run(data: bytes, cols: int, rows: int, chunk: int) -> dict:
    pane = Pane(0, -1, cols, rows)
    # 청크마다 비우고 그 청크가 찍은 행만 모은다 — 누적하면 2J·스크롤이 전 행을 찍어
    # 빠진 dirty 를 덮는다(실측: 누적 비교로는 「줄 넘김 전 dirty 빼기」 뮤테이션이 초록).
    dirty = []
    for i in range(0, len(data), chunk):
        pane._main.dirty.clear()
        pane.screen.dirty.clear()
        pane.feed(data[i:i + chunk])
        dirty.append(frozenset(pane.screen.dirty) | frozenset(pane._main.dirty))
    out = {"main": _snap(pane._main), "alt_active": pane.screen is not pane._main}
    if pane.screen is not pane._main:
        out["alt"] = _snap(pane.screen)
    out["dirty"] = dirty
    return out


def _per_char(screen, data):
    table = screen.g1_charset if screen.charset else screen.g0_charset
    screen._draw_chars(data.translate(table))


def _both(data, cols, rows, chunk):
    fast = _run(data, cols, rows, chunk)
    with patched(nativescreen._NativeBase, _draw_impl=_per_char):
        slow = _run(data, cols, rows, chunk)
    return fast, slow


async def test_ascii_fast_path_matches_per_char_grid():
    rng = random.Random(781)
    for case in range(300):
        cols = rng.choice([1, 2, 3, 5, 8, 13, 40, 80])
        rows = rng.choice([1, 2, 3, 6, 24])
        chunk = rng.choice([1, 3, 7, 64, 4096])
        data = _stream(rng, rng.randint(5, 80))
        fast, slow = _both(data, cols, rows, chunk)
        fast.pop("dirty"), slow.pop("dirty")
        assert fast == slow, (case, cols, rows, chunk, data)


async def test_ascii_fast_path_dirties_every_row_it_writes():
    """render 의 행 캐시는 dirty 행만 다시 직렬화한다 — 빠른 길이 쓴 행을 안 찍으면
    화면에 옛 내용이 남는다. 대조군보다 **적게** 찍으면 안 된다(더 찍는 것은 무해)."""
    rng = random.Random(7810)
    for case in range(300):
        cols = rng.choice([3, 8, 20])
        rows = rng.choice([3, 6, 24])
        chunk = rng.choice([1, 5, 16, 4096])
        data = _stream(rng, rng.randint(5, 40))
        fast, slow = _both(data, cols, rows, chunk)
        for i, (f, sl) in enumerate(zip(fast["dirty"], slow["dirty"])):
            assert sl <= f, (case, i, sorted(sl - f), data)
    # 줄을 여럿 넘기되 스크롤은 안 하는 순수 ASCII — 다른 연산이 dirty 를 덮지 못한다.
    fast, slow = _both(b"\x1b[H" + b"y" * 50, 10, 24, 4096)
    assert slow["dirty"][-1] <= fast["dirty"][-1], (slow["dirty"], fast["dirty"])


async def test_ascii_over_wide_pair_halves_breaks_the_pair():
    """폭 2 쌍의 **뒤칸**에서 시작하는 ASCII 는 앞칸을 공백으로 끊고, **앞칸**에서 끝나는
    ASCII 는 뒤칸을 공백으로 끊는다 — 고아 반쪽이 남으면 그 줄 폭이 어긋난다(pytmux-495)."""
    pane = Pane(0, -1, 10, 2)
    pane.feed("가나다".encode() + b"\x1b[1;2Hab")   # 「가」의 뒤칸 ~ 「나」의 앞칸
    line = pane.screen.buffer[0]
    assert [line[x].data for x in range(6)] == [" ", "a", "b", " ", "다", ""]


async def test_single_cell_runs_follow_ambiguous_mode():
    boxes = "".join(map(chr, range(0x2500, 0x25a0)))
    screen = nativescreen.NativeScreen(200, 3)
    original = cellwidth.ambiguous_wide()
    calls = []
    try:
        for wide in (False, True, False):
            cellwidth.set_ambiguous_wide(wide)
            assert all(nativescreen._wcwidth(ch) == 1 and not cellwidth.is_pictographic(ch)
                       and not cellwidth.is_ambiguous(ch) for ch in boxes)
            screen.carriage_return()
            calls.clear()
            with patched(screen, _draw_ascii=calls.append):
                screen.draw("a" + boxes + "⎿")
            assert calls == ["a" + boxes + "⎿"]
            screen.draw("─·→")
            assert screen.cursor.x == (5 if wide else 3)
            calls.clear()
            with patched(screen, _draw_ascii=calls.append):
                screen.draw("·→")
            assert calls == ([] if wide else ["·→"])
    finally:
        cellwidth.set_ambiguous_wide(original)


async def test_only_identity_charset_skips_translation():
    class Traced(str):
        def translate(self, table):
            calls.append(table)
            return super().translate(table)

    screen = nativescreen.NativeScreen(10, 2)
    calls = []
    screen.draw(Traced("q"))
    screen.shift_out()
    screen.draw(Traced("q"))
    screen.shift_in()
    screen.define_charset("0", "(")
    screen.draw(Traced("q"))
    assert calls == [nativescreen.cs.VT100_MAP] * 2
    assert [screen.buffer[0][x].data for x in range(3)] == ["q", "─", "─"]


async def test_mixed_runs_match_per_char_streams():
    rng = random.Random(995)
    pieces = _PIECES + [
        "a가─b漢", "나 한글A나", "AカナかなB", "┌─┐│░▒▓█▟", "·→한⎿", "가A" * 12,
        "가a\u0301나", "\uffff", "👨‍💻A한", "\x0e", "\x0f", nativescreen._EXTRA,
    ]
    original = cellwidth.ambiguous_wide()
    try:
        for wide in (False, True):
            cellwidth.set_ambiguous_wide(wide)
            for case in range(80):
                cols = rng.choice([1, 2, 3, 5, 8, 13, 40])
                rows = rng.choice([1, 2, 6])
                chunk = rng.choice([1, 3, 7, 32, 4096])
                data = ("한A─" + "".join(rng.choices(pieces, k=36))).encode()
                fast, slow = _both(data, cols, rows, chunk)
                assert fast == slow, (wide, case, cols, rows, chunk, data)
    finally:
        cellwidth.set_ambiguous_wide(original)


async def test_mixed_run_wrap_and_overwrite():
    # 두 경계가 모두 옛 쌍을 자르는 경우와 마지막 한 칸을 남기는 경우.
    for text in ("가나다\r\x1b[2GA한B", "abcd한A", "가나A한B", "한A가\u0301나B",
                 "나A가\x1b[4h한B", "나A가\x1b[?7l한B", "한A\uffff나B"):
        for cols in (1, 2, 5, 8):
            fast, slow = _both(text.encode(), cols, 5, 4096)
            assert fast == slow, (text, cols)
    screen = nativescreen.NativeScreen(5, 3)
    screen.dirty.clear()
    screen.draw("abcd한A나")
    assert screen.dirty == {0, 1}
    assert (screen.cursor.x, screen.cursor.y) == (5, 1)
    screen.draw("B다")
    assert (screen.cursor.x, screen.cursor.y) == (3, 2)


async def test_mixed_run_keeps_cell_shadow_and_pens():
    screen = Pane(0, -1, 20, 3).screen
    calls = []
    draw = screen._draw_mixed

    def record(data):
        calls.append(data)
        draw(data)

    with patched(screen, _draw_mixed=record):
        screen.draw("a한─B나")
        screen.draw("다X")
        screen.select_graphic_rendition(31)
        screen.draw("Y字")
    assert calls == ["a한─B나", "다X", "Y字"]
    line = screen.buffer[0]
    sh = line._sh
    assert sh[0] == 13 and sh[1] != sh[3]
    assert sh[2::2] == ["a한\uffff─B나\uffff다\uffffX", "Y字\uffff"]
    assert nativescreen.pack_row(line).cells(13) == [line[x] for x in range(13)]
    screen.carriage_return()
    screen.draw("가A")
    assert line._sh is None


async def test_fresh_ascii_line_skips_pair_lookups():
    class FreshRow(nativescreen.StaticDefaultDict):
        def get(self, key, default=None):
            raise AssertionError("빈 행의 폭 2 쌍을 조회했다")

    screen = nativescreen.NativeScreen(10, 2)
    screen.buffer[0] = FreshRow(screen.default_char)
    screen.draw("hello")
    assert screen.cursor.x == 5
