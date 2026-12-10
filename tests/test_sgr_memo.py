"""SGR 메모(pytmux-888)는 메모 없는 계산과 **같은 펜**을 낸다 — 낡은 펜 시험.

`NativeScreen.select_graphic_rendition` 은 결과를 ``(파라미터, 지금 펜, DECSCNM)`` 키로 메모하고,
토크나이저는 원시 파라미터 문자열의 해석을 메모한다(`vtparse._sgr_params_cached`). 메모의
위험은 하나다 — 키가 결과를 정하는 입력 하나를 빠뜨리면 **다른 상태에서 계산한 결과**를
돌려준다(«낡은 펜»). 그래서 여기서는 대조군을 메모 없는 `_sgr_apply` 로 갈아끼운 화면과
비교하고, 키의 세 성분을 하나씩 겨누는 표적 시험을 둔다.

★ 뮤테이션으로 재 봤다(2026-12-10): 키에서 ① 지금 펜을 빼거나 ② DECSCNM 을 빼거나
③ 펜의 링크를 지우면(``cur._replace(link=None)``) 아래가 붉어진다. 파라미터 메모의 키를
``raw[:2]`` 로 자르는 것도 붉어진다.
"""
import random

import harness  # noqa: F401  (경로 설정)
from harness import patched
from pytmuxlib import nativescreen, vtparse
from pytmuxlib.model import Pane
from pytmuxlib.nativescreen import Char, NativeScreen

_SGR = [
    "", "0", "1", "2", "3", "4", "7", "9", "21", "22", "24", "27", "31", "39", "42", "49",
    "59", "90", "107", "9999", "38;5;82", "48;5;300", "38;2;1;2;3", "48;2;9;8;7", "58;2;4;5;6",
    "58;5;12", "4:0", "4:3", "4:5", "4:9", "38:2::10:20:30", "48:5:17", "38;5", "38;2;1",
    "1;31", "0;1;4;33;44", "22;24;39;49", "38", "58",
]
_PIECES = [
    "abc", "가", "x" * 30, " ", "\r\n", "\x1b[H", "\x1b[2J", "\x1b[?5h", "\x1b[?5l",
    "\x1b]8;;https://example.com/a\x1b\\", "\x1b]8;;http://b.test/\x07", "\x1b]8;;\x1b\\",
    "\x1b[?1049h", "\x1b[?1049l", "\x1b[>4;2m", "\x1b[" + "7;" * 40 + "1m",
    # 비-SGR CSI 의 콜론 부파라미터(pytmux-909) — 파라미터 구간 흡수(888)가 `:` 도 담는다.
    "\x1b[1:2H", "\x1b[3:1J", "\x1b[2;5:1H", "\x1b[2:9K",
]


def _stream(rng: random.Random, n: int) -> bytes:
    out = []
    for _ in range(n):
        if rng.random() < 0.55:
            ps = ";".join(rng.choice(_SGR) for _ in range(rng.randint(0, 3)))
            out.append(f"\x1b[{ps}m")
        else:
            out.append(rng.choice(_PIECES))
        out.append(rng.choice("ABCdef"))
    return "".join(out).encode()


def _snap(p: Pane):
    out = []
    for scr in (p._main, p._alt):
        if scr is None:
            out.append(None)
            continue
        out.append([[tuple(scr.buffer[y][x]) for x in range(scr.columns)]
                    for y in range(scr.lines)])
        out.append(tuple(scr.cursor.attrs))
        h = getattr(scr, "history", None)
        if h is not None:
            out.append([[tuple(ln[x]) for x in range(scr.columns)] for ln in h.top])
    out.append(p.render(True))
    return out


def _uncached(self, *attrs):
    self.cursor.attrs = self._sgr_apply(self.cursor.attrs, attrs)


def _run(data: bytes, chunk: int):
    p = Pane(pid=-1, fd=-1, cols=40, rows=8)
    for i in range(0, len(data), chunk):
        p.feed(data[i:i + chunk])
    return _snap(p)


async def test_sgr_memo_matches_uncached_screen():
    """무작위 스트림 — 메모 길과 메모 없는 길이 셀·펜·스크롤백·render 까지 같다."""
    rng = random.Random(888)
    for _ in range(30):
        data = _stream(rng, 400)
        chunk = rng.choice([1, 3, 17, 4096])
        nativescreen._SGR_CACHE.clear()
        vtparse._SGR_PARAMS_CACHE.clear()
        got = _run(data, chunk)
        with patched(nativescreen._NativeBase, select_graphic_rendition=_uncached), \
                patched(vtparse, _sgr_params_cached=lambda raw: (
                    None if (r := vtparse._sgr_params_from_raw(raw)) is None else tuple(r))):
            want = _run(data, chunk)
        assert got == want, f"메모 길이 갈렸다: {data[:120]!r}…"


def _apply(scr, params):
    scr.select_graphic_rendition(*params)
    return scr.cursor.attrs


async def test_same_params_from_a_different_pen_is_not_stale():
    """같은 파라미터라도 **지금 펜**이 다르면 결과가 다르다(키의 첫 성분)."""
    nativescreen._SGR_CACHE.clear()
    scr = NativeScreen(10, 2)
    scr.cursor.attrs = Char(" ", fg="red")
    assert _apply(scr, (1,)) == Char(" ", fg="red", bold=True)
    scr.cursor.attrs = Char(" ", bg="blue", italics=True)
    assert _apply(scr, (1,)) == Char(" ", bg="blue", italics=True, bold=True)
    # 같은 펜 → 같은 결과(메모 적중)
    scr.cursor.attrs = Char(" ", fg="red")
    assert _apply(scr, (1,)) == Char(" ", fg="red", bold=True)


async def test_link_on_the_pen_is_part_of_the_key():
    """SGR 0 은 링크를 남긴다 — 링크가 다른 펜에서 계산한 결과를 돌려주면 링크가 새거나 사라진다."""
    nativescreen._SGR_CACHE.clear()
    scr = NativeScreen(10, 2)
    scr.cursor.attrs = Char(" ", fg="red", link="https://a.test/")
    assert _apply(scr, (0,)).link == "https://a.test/"
    assert _apply(scr, (1,)) == Char(" ", bold=True, link="https://a.test/")
    scr.cursor.attrs = Char(" ", fg="red")
    assert _apply(scr, (0,)).link is None
    assert _apply(scr, (1,)) == Char(" ", bold=True)
    scr.cursor.attrs = Char(" ", fg="red", link="https://b.test/")
    assert _apply(scr, (0,)).link == "https://b.test/"


async def test_reverse_screen_mode_is_part_of_the_key():
    """DECSCNM 이 `default_char` 를 바꾼다 — SGR 0 의 결과가 모드에 따라 다르다."""
    nativescreen._SGR_CACHE.clear()
    scr = NativeScreen(10, 2)
    scr.cursor.attrs = Char(" ", fg="red")
    assert _apply(scr, (0,)).reverse is False
    assert _apply(scr, (31, 0)).reverse is False
    scr.set_mode(5, private=True)                       # DECSCNM 켬 — SGR 7 이 함께 걸린다
    scr.cursor.attrs = Char(" ", fg="red")
    assert _apply(scr, (0,)).reverse is True
    assert _apply(scr, (31, 0)).reverse is True
    scr.reset_mode(5, private=True)
    scr.cursor.attrs = Char(" ", fg="red")
    assert _apply(scr, (0,)).reverse is False


async def test_pen_through_the_parser():
    """파서를 거친 블랙박스 — 같은 `ESC[1m` 이 앞 펜에 따라 다른 셀을 찍는다."""
    nativescreen._SGR_CACHE.clear()
    vtparse._SGR_PARAMS_CACHE.clear()
    p = Pane(pid=-1, fd=-1, cols=10, rows=2)
    p.feed(b"\x1b[31mA\x1b[1mB\x1b[0m\x1b[1mC\x1b[0;32m\x1b[1mD")
    row = p.screen.buffer[0]
    assert (row[1].fg, row[1].bold) == ("red", True)
    assert (row[2].fg, row[2].bold) == ("default", True)
    assert (row[3].fg, row[3].bold) == ("green", True)


async def test_unhashable_pen_falls_back_to_plain_compute():
    """해시 못 하는 펜(시험의 가짜 셀)이면 메모를 건너뛰고 계산만 한다 — 예외가 새지 않는다."""
    class _Pen:
        __hash__ = None
        link = None

        def _replace(self, **kw):
            return ("replaced", tuple(sorted(kw)))

    scr = NativeScreen(10, 2)
    scr.cursor.attrs = _Pen()
    scr.select_graphic_rendition(1)
    assert scr.cursor.attrs == ("replaced", ("bold",))


async def test_caches_are_bounded():
    """두 메모 모두 상한을 넘지 않고, 긴 키는 아예 담지 않는다."""
    nativescreen._SGR_CACHE.clear()
    vtparse._SGR_PARAMS_CACHE.clear()
    scr = NativeScreen(10, 2)
    for i in range(nativescreen._SGR_CACHE_MAX + 50):
        scr.cursor.attrs = Char(" ", fg=f"{i:06x}")
        scr.select_graphic_rendition(1)
    assert len(nativescreen._SGR_CACHE) <= nativescreen._SGR_CACHE_MAX
    nativescreen._SGR_CACHE.clear()
    scr.select_graphic_rendition(*([1] * (nativescreen._SGR_KEY_MAX_PARAMS + 1)))
    assert not nativescreen._SGR_CACHE
    for i in range(vtparse._SGR_PARAMS_CACHE_MAX + 50):
        assert vtparse._sgr_params_cached(f"38;5;{i}") == (38, 5, min(i, 9999))
    assert len(vtparse._SGR_PARAMS_CACHE) <= vtparse._SGR_PARAMS_CACHE_MAX
    vtparse._SGR_PARAMS_CACHE.clear()
    long_raw = ";".join(["1"] * 40)
    assert vtparse._sgr_params_cached(long_raw) == (1,) * 40
    assert long_raw not in vtparse._SGR_PARAMS_CACHE


async def test_params_memo_matches_uncached_parse():
    """파라미터 메모 — 같은 raw 를 두 번 물어도(두 번째는 적중) 메모 없는 해석과 같다."""
    vtparse._SGR_PARAMS_CACHE.clear()
    raws = [s for s in _SGR] + ["4:", "38:2:1:2", "1;;3", ";", "38;5;;", "58:2::1:2:3"]
    for _ in range(2):
        for raw in raws:
            want = vtparse._sgr_params_from_raw(raw)
            assert vtparse._sgr_params_cached(raw) == (None if want is None else tuple(want)), raw


async def test_csi_param_run_keeps_the_raw_cap():
    """CSI 파라미터를 구간째 담아도 상한(`_RAW_MAX`)은 글자당 길과 같은 자리에서 자른다."""
    for chunk in (1, 7, 100000):
        p = Pane(pid=-1, fd=-1, cols=20, rows=2)
        data = b"\x1b[" + b"1" * 5000 + b";31mA"
        for i in range(0, len(data), chunk):
            p.feed(data[i:i + chunk])
        # 상한 4096 자의 `1…1` 은 9999 로 눌린 뒤 9999 는 모르는 SGR 이다 — 뒤의 `;31` 은 잘려 나갔다.
        assert p.screen.buffer[0][0].data == "A"
        assert p.screen.buffer[0][0].fg == "default", chunk
        p.feed(b"\x1b[" + b"2" * 5000)                 # 미종결 — 상한에서 멈춘다
        assert len(p._tok._raw) == p._tok._RAW_MAX
        p.feed(b"m")
        assert p._tok.state == p._tok._GROUND
