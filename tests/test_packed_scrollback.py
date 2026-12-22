"""스크롤백 행을 글자열 + 압축 스타일 런(`PackedRow`)으로 담는다 · 바이트 한도(pytmux-894 ①③).

화면 밖으로 밀려난 행은 셀 dict(78칸이면 약 2.6 KB) 대신 `nativescreen.PackedRow` 로 담긴다.
읽는 쪽은 그 행을 종전 행처럼 읽는다. 여기서 재는 것:

- **등가** — 같은 무작위 흐름(ASCII·SGR·넓은 글자·결합·ZWJ·VS16·링크·EL/ECH/ED·ICH/DCH·
  커서 이동 덮어쓰기·DECSCNM·IRM·DECAWM 꺼짐·스크롤 영역·RI·폭 축소·`U+FFFF` 글자)을 압축하는
  화면과 **안 하는**(스크롤백이 그냥 deque) 화면에 먹여, 스크롤백 행마다 칸 값·`wrapped`·
  `default`·끝 칸 `in`·`line_text`·`_serialize_row`·`_serialize_line` 이 같고, 패널 단위로
  스크롤한 render·`extract_range`·`_export_history` 가 같다.
- **그림자** — 화면 버퍼 행(`_Row`)의 «그린 그대로» 그림자가 살아 있으면 셀과 어긋나지 않는다:
  그림자로 지은 압축 행 == 셀을 읽어 지은 압축 행 == 원래 셀(흐름의 매 조각마다 · 버퍼 전 행).
- **크기** — tracemalloc 으로 잰 행당 바이트: plain·한글·소스 ≤ 400 B · SGR·dense ≤ 1 KB.
- **바이트 한도(③)** — 회계(`nbytes`)가 담긴 행의 합과 같고(append·maxlen 밀어내기·popleft·
  pop·clear), 한도를 넘으면 옛 행부터 버린다.

★ 뮤테이션으로 재 봤다(2026-12-11 · 괄호 안이 붉어진 시험):
  ① `_Row.__setitem__` 이 그림자를 안 버리면(ICH/DCH·결합 문자가 버퍼 행을 dict 길로 고친다)
     → 등가 · 그림자.
  ② `_Row.erase_run` 이 지운 자리 뒤 런을 안 자르면 → 등가 · 그림자.
  ③ `_draw_ascii` 가 덮어쓰기(x0 ≠ 그림자 끝)에도 런을 이어 붙이면 → 등가 · 그림자.
  ④ `pack_row` 가 `wrapped` 를 버리면 → 등가 · dict 꼴 읽기.
  ⑤ `PackedRow.text_range` 가 뒤칸 표지를 공백으로 바꾸면 → 등가(`line_text`).
  ⑥ `_PackedHistory.append` 가 maxlen 밀어내기 때 회계를 안 빼면 → 바이트 한도.
  ⑦ `pack_row` 가 행의 기본 칸(DECSCNM 반전 빈칸)을 버리면 → 등가 · 그림자 · dict 꼴 읽기.
  ⑧ `_draw_ascii` 의 폭 2 쌍 사전 판정을 «안 부름» 으로 바꾸면 → 이 모듈 밖의
     `test_native_ascii_fast_path`·`test_vtparse` 다섯 건(그 판정이 지키는 불변식의 정본).
- **폭 2 빠른 길(pytmux-925)** — `_draw_wide` 가 글자당 길과 같은 격자·스크롤백·dirty 를 내고,
  그 글자 묶음(`_WIDE_CLASS`)이 유니코드 전 범위에서 폭 2 · 군집 안 이음이다.
- **런 단위 직렬화(pytmux-925)** — `model._serialize_packed_line` 이 셀 길과 같은 글을 낸다.

★ pytmux-925 뮤테이션(2026-12-11 · 괄호 안이 붉어진 시험):
  ⑨ `_draw_wide` 의 구간 끝 폭 2 쌍 끊기를 지우면 → 폭 2 빠른 길 등가.
  ⑩ `_draw_wide` 의 줄 넘김 전 `dirty.add` 를 빼면 → 폭 2 빠른 길 dirty.
  ⑪ `_draw_chars` 가 덮어쓰기(x ≠ 그림자 끝)에도 그림자를 이으면 → 등가 · 그림자 · ASCII 빠른 길.
  ⑫ `_draw_wide` 가 그림자에 뒤칸 표지를 빼먹으면 → 등가 · 그림자 · 폭 2 빠른 길.
  ⑬ `_serialize_packed_line` 이 뒤칸 표지를 안 걷으면 → 등가 · 런 단위 직렬화.
  ⑭ `_serialize_packed_line` 이 줄 끝 SGR 리셋을 빼면 → 등가 · 런 단위 직렬화.
  ⑮ `_WIDE_CLASS` 에 반각 가타카나(폭 1)를 넣으면 → 글자 묶음 전수.
  ⑯ `_draw_wide` 가 펜이 달라도 마지막 런에 붙이면 → 그림자 · 폭 2 빠른 길.
"""
import copy
import random
import tracemalloc
from collections import deque

import harness  # noqa: F401  (경로 설정)
from pytmuxlib import nativescreen as ns
from pytmuxlib.model import Pane, line_text

_HANGUL = "가나다라마바사아자차카타파하거너더러머버서어저처커터퍼허"
_PARTS = [
    "abc def ", "hello world ", "x" * 30, "\x1b[31m", "\x1b[0m", "\x1b[1;4m", "\x1b[38;5;99m",
    "\x1b[48;2;10;20;30m", "가나다", "한글넓은글자", "e\u0301", "\U0001F468\u200d\U0001F469",
    "❤\ufe0f", "\r\n", "\r\n", "\r\n", "\n", "\r", "\x1b]8;;http://x\x1b\\", "lnk",
    "\x1b]8;;\x1b\\", "\x1b[K", "\x1b[1K", "\x1b[2K", "\x1b[3X", "\x1b[2@", "\x1b[2P",
    "\x1b[5G", "\x1b[1;1H", "\x1b[24;1H", "\x1b[?5h", "\x1b[?5l", "\x1b[4h", "\x1b[4l",
    "\x1b[?7l", "\x1b[?7h", "\uffff", "\t", "\x1b[2;10r", "\x1b[r", "\x1bM", "\x1b[S",
    "\x1b[J", "\x1b[1J", "\x1b[L", "\x1b[M",
]


def _stream(seed: int, n: int) -> bytes:
    rng = random.Random(seed)
    return "".join(rng.choice(_PARTS) for _ in range(n)).encode()


class _RawHistory(deque):
    dropped = 0         # 패널이 피드마다 읽는 칸(pytmux-1021) — 블록이 없는 기준 패널이라 안 센다


def _raw_pane(cols: int, rows: int, limit: int) -> Pane:
    """스크롤백을 압축하지 **않는** 기준 패널 — 행을 그대로 쥐는 deque."""
    p = Pane(pid=-1, fd=-1, cols=cols, rows=rows, history_limit=limit)
    p._main.history.top = _RawHistory(maxlen=limit)
    p._main.history.bottom = deque(maxlen=limit)
    return p


def _feed_both(a: Pane, b: Pane, data: bytes, chunk: int = 4096, resize_at=None):
    for k, i in enumerate(range(0, len(data), chunk)):
        if resize_at is not None and k == resize_at:
            for p in (a, b):
                p.resize(p.screen.columns - 13, p.screen.lines)
        a.feed(data[i:i + chunk])
        b.feed(data[i:i + chunk])


def _row_view(row, cols: int):
    return ([tuple(row[x]) for x in range(-1, cols + 3)],
            bool(getattr(row, "wrapped", False)), tuple(row.default), (cols - 1) in row)


async def test_packed_history_equals_raw_rows():
    """무작위 흐름 30개 — 압축 스크롤백이 행 그대로 쥔 스크롤백과 칸·태그·읽기 결과가 같다."""
    for seed in range(30):
        a = Pane(pid=-1, fd=-1, cols=40, rows=8, history_limit=400)
        b = _raw_pane(40, 8, 400)
        _feed_both(a, b, _stream(seed, 3000), resize_at=(5 if seed % 3 == 0 else None))
        ha, hb = a._main.history.top, b._main.history.top
        assert len(ha) == len(hb) > 0, (seed, len(ha), len(hb))
        assert all(type(r) is ns.PackedRow for r in ha)
        cols = a._main.columns
        for i, (ra, rb) in enumerate(zip(ha, hb)):
            assert _row_view(ra, cols) == _row_view(rb, cols), (seed, i)
            for sx, ex in ((0, cols - 1), (3, 17), (cols - 5, cols + 4), (9, 2)):
                assert line_text(ra, sx, ex) == line_text(rb, sx, ex), (seed, i, sx, ex)
            assert a._serialize_row(ra, cols) == b._serialize_row(rb, cols), (seed, i)
            assert a._serialize_line(ra, cols) == b._serialize_line(rb, cols), (seed, i)
        # 역스크롤(RI)로 모인 아래쪽 스크롤백도 같은 꼴로 담는다
        assert [_row_view(r, cols) for r in a._main.history.bottom] == \
            [_row_view(r, cols) for r in b._main.history.bottom], seed
        # 패널 단위 읽기 — 스크롤한 화면 · 범위 복사 · 재시작 내보내기
        for sc in (1, len(ha) // 3, len(ha)):
            a.scroll = b.scroll = sc
            a._row_cache = b._row_cache = None
            assert a.render(True) == b.render(True), (seed, sc)
            assert a._last_wrap == b._last_wrap, (seed, sc)
        a.scroll = b.scroll = 0
        assert a.extract_range(0, 3, len(ha) + 2, 20) == b.extract_range(0, 3, len(hb) + 2, 20)
        assert a._export_history() == b._export_history(), seed


async def test_row_shadow_never_disagrees_with_cells():
    """버퍼 행의 그림자가 살아 있으면 — 그림자로 지은 압축 행 == 셀로 지은 압축 행 == 셀."""
    checked = fast = 0
    for seed in range(40):
        p = Pane(pid=-1, fd=-1, cols=30, rows=6, history_limit=200)
        data = _stream(1000 + seed, 1500)
        for i in range(0, len(data), 97):
            p.feed(data[i:i + 97])
            scr = p.screen
            for line in list(scr.buffer.values()):
                if type(line) is not ns._Row or not line:
                    continue
                sh = line._sh
                via_shadow = ns.pack_row(line)
                plain = copy.copy(line)                 # 그림자 없는 사본 — 셀을 읽는 길
                assert plain._sh is None
                via_cells = ns.pack_row(plain)
                n = max(line) + 3
                truth = [line[x] for x in range(n)]
                assert via_shadow.cells(n) == truth, (seed, i, sh)
                assert via_cells.cells(n) == truth, (seed, i)
                assert via_shadow.text_range(0, n) == via_cells.text_range(0, n)
                checked += 1
                if sh is not None and len(sh) > 1 and len(line) == sh[0]:
                    fast += 1
    assert checked > 1000 and fast > 300, (checked, fast)   # 두 길이 실제로 돌았다


def _lines(kind: str, n: int) -> bytes:
    out = []
    for i in range(n):
        head = f"{i:7d} "
        if kind == "plain":
            out.append(head + ("lorem ipsum dolor sit amet " * 3)[:70])
        elif kind == "wide":
            out.append(head + "".join(_HANGUL[(i + j) % len(_HANGUL)] for j in range(35)))
        elif kind == "source":
            out.append(head + f"    def f_{i}(self, x):  # 한글 주석 {i % 97} — 값을 돌려준다")
        elif kind == "sgr":
            out.append(head + "".join(f"\x1b[38;5;{16 + (i + k) % 200}m{'word':9s}\x1b[0m "
                                      for k in range(7)))
        elif kind == "dense":
            out.append(head + "".join(f"\x1b[38;5;{16 + (i + k) % 200}m{chr(65 + k % 26)}"
                                      for k in range(70)) + "\x1b[0m")
    return ("\r\n".join(out) + "\r\n").encode()


async def test_bytes_per_row_meet_the_target():
    """tracemalloc 행당 바이트 — plain·한글·소스 ≤ 400 B · SGR·dense ≤ 1 KB(사용자 목표 248481)."""
    limits = {"plain": 400, "wide": 400, "source": 400, "sgr": 1024, "dense": 1024}
    got = {}
    for kind, limit in limits.items():
        p = Pane(pid=-1, fd=-1, cols=80, rows=24, history_limit=5000)
        data = _lines(kind, 3024)
        # 같은 흐름을 한 번 먹여 셀 캐시·펜 표·SGR 메모를 데운다 — 캐시는 상한(약 15 MB)이 있어
        # 10만 행에서는 행당 몫이 0 에 가깝지만 3천 행에서는 dense 가 행당 300 B 를 얹는다.
        for i in range(0, len(data), 8192):
            p.feed(data[i:i + 8192])
        p._main.history.top.clear()
        tracemalloc.start()
        base = tracemalloc.get_traced_memory()[0]
        for i in range(0, len(data), 8192):
            p.feed(data[i:i + 8192])
        used = tracemalloc.get_traced_memory()[0] - base
        tracemalloc.stop()
        n = len(p._main.history.top)
        got[kind] = used / n
        assert n >= 3000, (kind, n)
        assert got[kind] <= limit, got


async def test_byte_budget_accounting_and_cap():
    """회계(`nbytes`)가 담긴 행의 합과 늘 같고, 한도를 넘으면 옛 행부터 버린다(③)."""
    rows = []
    for i in range(300):
        r = ns._Row(ns._DEFAULT_PLAIN)
        for x, ch in enumerate(f"row {i} " + "가" * (i % 7) + "z" * (i % 40)):
            r[x] = ns.Char(ch, fg="red" if (x + i) % 5 == 0 else "default")
        rows.append(r)

    def check(h):
        assert h.nbytes == sum(r.nbytes() for r in h), (h.nbytes, sum(r.nbytes() for r in h))

    h = ns._PackedHistory(maxlen=50, budget=10 ** 9)
    for r in rows:
        h.append(r)
        check(h)                                    # maxlen 밀어내기 회계
    assert len(h) == 50
    h.popleft()
    h.pop()
    check(h)
    h.clear()
    assert h.nbytes == 0 and not h

    budget = 40 * 250
    h = ns._PackedHistory(maxlen=1000, budget=budget)
    for r in rows:
        h.append(r)
        check(h)
        assert h.nbytes <= budget or len(h) == 1
    assert 0 < len(h) < 300
    assert h[-1].text_range(0, 80).startswith("row 299 ")     # 남은 것은 가장 새 행들
    # 행 한도가 한도 계산의 바탕이다(history-limit × HISTORY_ROW_BUDGET)
    assert ns._PackedHistory(maxlen=100).budget == 100 * ns.HISTORY_ROW_BUDGET
    # 화면이 쓰는 스크롤백도 이 deque 다
    p = Pane(pid=-1, fd=-1, cols=80, rows=24, history_limit=1000)
    assert type(p._main.history.top) is ns._PackedHistory
    assert p._main.history.top.maxlen == 1000


async def test_packed_row_reads_like_a_row_dict():
    """`PackedRow` 의 dict 꼴 읽기 — 칸 · 기본 칸 · `in` · `get` · `items` · 사본 · 같음."""
    r = ns._Row(ns._DEFAULT_REV)
    r[0] = ns.Char("가", fg="red")
    r[1] = ns.Char("", fg="red")
    r[2] = ns.Char("e\u0301")
    r[3] = ns.Char("\uffff")
    r[5] = ns.Char("z", link="http://x")
    r.wrapped = True
    pr = ns.pack_row(r)
    assert pr.wrapped is True and pr.default == ns._DEFAULT_REV
    assert [pr[x] for x in range(-2, 9)] == [r[x] for x in range(-2, 9)]
    assert 5 in pr and 6 not in pr and -1 not in pr and "a" not in pr
    assert pr.get(9) is None and pr.get(0) == r[0]
    assert dict(pr.items()) == {x: r[x] for x in range(6)}
    assert pr == {x: r[x] for x in range(6)} and pr == ns.pack_row(copy.copy(r))
    assert len(pr) == 6 and list(pr) == list(range(6)) and bool(pr)
    assert line_text(pr, 0, 7) == line_text(r, 0, 7) == "가e\u0301\uffff z  "
    assert pr.ext == {2: "e\u0301", 3: "\uffff"}
    assert not ns.pack_row(ns._Row(ns._DEFAULT_PLAIN))


# ── 폭 2 빠른 길(pytmux-925) ─────────────────────────────────────────────────────
_WIDE_PIECES = [
    "가", "나다라", "漢字かなカナ", "한글넓은글자" * 3, "ぁ", "鿿", "힣", "x", "ab", " ",
    "\U0001F600", "\u200d", "\U0001F1F0", "\u0301", "\ufe0f", "ᄀ", "\x1b[31m", "\x1b[0m",
    "\x1b]8;;http://x\x1b\\", "\x1b]8;;\x1b\\", "\r", "\n", "\r\n", "\x1b[2G", "\x1b[1;3H",
    "\x1b[K", "\x1b[2@", "\x1b[1P", "\x1b[3X", "\x1b[?7l", "\x1b[?7h", "\x1b[4h", "\x1b[4l",
    "\x1b[?1049h", "\x1b[?1049l", "\x1b[2;4r", "\x1b[r", "\x1bM",
]


def _wide_stream(rng: random.Random, n: int) -> bytes:
    out = []
    for _ in range(n):
        p = rng.choice(_WIDE_PIECES)
        if rng.random() < 0.2:
            p = p * rng.randint(2, 25)
        out.append(p)
    return "".join(out).encode("utf-8")


async def test_wide_fast_path_matches_per_char_grid():
    """폭 2 빠른 길(`_draw_wide`)은 글자당 길과 같은 격자 · 스크롤백 · dirty 를 낸다 —
    대조군은 `_draw_wide` 를 `_draw_chars` 로 갈아끼운 것(ASCII 빠른 길 시험과 같은 틀)."""
    import test_native_ascii_fast_path as af
    from harness import patched
    rng = random.Random(925)
    ran = 0
    for case in range(300):
        cols = rng.choice([1, 2, 3, 4, 5, 8, 13, 40])
        rows = rng.choice([1, 2, 3, 6])
        chunk = rng.choice([1, 3, 7, 64, 4096])
        data = _wide_stream(rng, rng.randint(5, 60))
        fast = af._run(data, cols, rows, chunk)
        with patched(ns._NativeBase, _draw_wide=ns._NativeBase._draw_chars):
            slow = af._run(data, cols, rows, chunk)
        for i, (f, sl) in enumerate(zip(fast.pop("dirty"), slow.pop("dirty"))):
            assert sl <= f, (case, i, sorted(sl - f), data)
        assert fast == slow, (case, cols, rows, chunk, data)
        ran += 1
    assert ran == 300


async def test_wide_fast_path_class_is_width_two_and_never_joins():
    """`_WIDE_CLASS` 의 글자는 전부 폭 2 이고 어떤 앞 셀에도 군집으로 이어지지 않는다(전수)."""
    import re
    from pytmuxlib import cellwidth
    rx = re.compile("[" + ns._WIDE_CLASS + "]")
    chars = [chr(o) for o in range(0x110000) if rx.match(chr(o))]     # 유니코드 전 범위
    assert len(chars) > 30000
    prevs = ("a", "가", "\u200d", "x\u200d", "\U0001F468\u200d", "\U0001F1F0", "ᄀ", "")
    for c in chars:
        assert ns._wcwidth(c) == 2, hex(ord(c))
        assert not any(cellwidth.joins_previous(p, c) for p in prevs), hex(ord(c))
    # 빠른 길이 실제로 탄다 — 넓은 글자 줄은 그림자 하나(한 펜 런)로 스크롤백에 간다
    p = Pane(pid=-1, fd=-1, cols=80, rows=4, history_limit=100)
    p.feed(("\r\n".join("%3d " % i + _HANGUL[:30] for i in range(20)) + "\r\n").encode())
    assert all(r.runs is None and r.ext is None for r in p._main.history.top)
    from harness import patched

    def boom(screen, data):                         # 폭 2 구간이 글자당 길로 새면 붉다
        raise AssertionError("글자당 길로 갔다: %r" % data)
    with patched(ns._NativeBase, _draw_chars=boom):
        p.feed(("漢字かなカナ가나다" * 9 + "\r\n").encode())


async def test_packed_line_serializer_matches_cell_path():
    """`_serialize_line` 의 런 단위 길(`_serialize_packed_line`)이 셀 길과 같은 글을 낸다 —
    무작위 흐름의 모든 스크롤백 행 · 행보다 좁은/넓은 폭 · 링크 · 넓은 글자 뒤칸 · 반전 기본 칸."""
    from pytmuxlib import model
    rows = 0
    for seed in range(20):
        p = Pane(pid=-1, fd=-1, cols=40, rows=6, history_limit=500)
        p.feed(_stream(5000 + seed, 2500))
        p.feed(_wide_stream(random.Random(seed), 200))
        for r in p._main.history.top:
            if r.ext is not None:
                continue
            for cols in (40, 27, 3, 1, 60):
                cell_path = p._serialize_line({x: c for x, c in enumerate(r.cells(cols))}, cols)
                assert model._serialize_packed_line(r, cols) == cell_path, (seed, cols, r)
                assert p._serialize_line(r, cols) == cell_path
            rows += 1
    assert rows > 2000, rows

async def test_a_scrolled_up_view_stays_on_its_text_at_the_limit():
    """상한에 닿은 스크롤백은 길이가 더 안 는다 — 길이만 보고 보기를 고정하면 올려 둔 화면이
    출력만큼 아래로 밀린다(pytmux-1023). 버린 행 수까지 쳐서 같은 글에 머물러야 하고, 그 글이
    버려지면 맨 위에 멈춘다. 검색 매치의 절대 행도 같이 당겨진다."""
    p = Pane(pid=-1, fd=-1, cols=20, rows=5, history_limit=100)
    for i in range(140):
        p.feed(b"line %d\r\n" % i)
    top = p._main.history.top
    assert len(top) == 100, "전제: 상한에 닿았다"

    def first_visible():
        return line_text(top[len(top) - p.scroll], 0, 20).strip()

    p.scroll = 30
    p._match_abs = len(top) - 30
    seen = first_visible()
    p.feed(b"more\r\n" * 12)
    assert len(top) == 100
    assert p.scroll == 42 and first_visible() == seen, (p.scroll, first_visible(), seen)
    assert p._match_abs == len(top) - 42
    p.feed(b"more\r\n" * 200)           # 보던 글이 버려졌다 — 맨 위에 멈추고 매치는 잊는다
    assert p.scroll == 100 and p._match_abs is None
