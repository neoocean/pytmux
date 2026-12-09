"""행 직렬화 빠른 길(pytmux-888)은 셀마다 스타일 키를 짓던 종전 루프와 **바이트 동일**하다.

`model._serialize_cells` 는 스타일 키를 두 지름길로 얻는다 — 앞 칸과 같은 셀 객체면 앞 칸의
키를, 아니면 셀 값 메모(`_CELL_KEY`)를. 지름길의 위험은 하나다 — 스타일을 가르는 필드 하나를
놓치면 **다른 스타일의 키**를 돌려준다. 그래서 대조군(종전 루프를 그대로 옮긴
`_reference_row`)과 견주되, `Char` 의 스타일 필드마다 «그 필드만 다른 두 셀»을 나란히 둔다.

★ 뮤테이션으로 재 봤다(2026-12-10): 메모 키를 ``ch[:-1]``(링크 빠짐) · ``ch[:3]``(색만) 로
줄이거나 「같은 객체」 지름길을 「같은 글자」(``ch.data == prev.data``)로 바꾸면 아래가 붉어진다.
"""
import random

import harness  # noqa: F401  (경로 설정)
from pytmuxlib import model
from pytmuxlib.model import (Pane, _boost_claude_prompt_bar, _fill_flanked_gaps,
                             _key_to_style, _style_key)
from pytmuxlib.nativescreen import Char


def _reference_row(line, cols):
    """pytmux-888 이전 `Pane._serialize_row` 의 루프(플레이스홀더 없는 줄) — 대조군."""
    segs = []
    cur_text = []
    cur_key = None
    for x in range(cols):
        ch = line[x]
        data = ch.data
        if data == "":
            continue
        if not data:
            data = " "
        key = _style_key(ch.fg, ch.bg, ch.bold, ch.italics,
                         ch.underscore, ch.reverse,
                         getattr(ch, "strikethrough", False),
                         getattr(ch, "ul_kind", 0),
                         getattr(ch, "ul_color", "default"),
                         getattr(ch, "dim", False),
                         getattr(ch, "link", None))
        if key != cur_key:
            if cur_text:
                segs.append(["".join(cur_text), _key_to_style(cur_key)])
            cur_text = [data]
            cur_key = key
        else:
            cur_text.append(data)
    if cur_text:
        segs.append(["".join(cur_text), _key_to_style(cur_key)])
    return _boost_claude_prompt_bar(_fill_flanked_gaps(segs))


# 스타일 필드 → (바탕 값, 바꾼 값). 밑줄 종류·밑줄 색은 밑줄이 켜졌을 때만 뜻이 있어 바탕에 밑줄을 켠다.
_VARIANTS = {
    "fg": ({}, {"fg": "red"}),
    "bg": ({}, {"bg": "blue"}),
    "bold": ({}, {"bold": True}),
    "italics": ({}, {"italics": True}),
    "underscore": ({}, {"underscore": True}),
    "strikethrough": ({}, {"strikethrough": True}),
    "reverse": ({}, {"reverse": True}),
    "blink": ({}, {"blink": True}),
    "ul_kind": ({"underscore": True}, {"underscore": True, "ul_kind": 3}),
    "ul_color": ({"underscore": True}, {"underscore": True, "ul_color": "00ff00"}),
    "dim": ({}, {"dim": True}),
    "link": ({}, {"link": "https://example.com/"}),
}


async def test_every_style_field_is_covered():
    """`Char` 에 스타일 필드가 늘면 이 표도 늘어야 한다 — 안 늘면 아래 시험이 새 필드를 못 잰다."""
    assert set(_VARIANTS) == set(Char._fields) - {"data"}


async def test_cells_differing_in_one_field_split_runs_like_reference():
    for field, (base_kw, var_kw) in _VARIANTS.items():
        model._CELL_KEY.clear()
        base = Char("a", **base_kw)
        var = Char("a", **var_kw)
        other = Char("b", **var_kw)
        # 같은 글자·같은 객체 연속 · 같은 글자 다른 스타일 연속 · 다른 글자 같은 스타일 — 순서를 바꿔 두 번
        for line in ([base, base, var, var, other, base, var],
                     [var, var, base, base, other, var, base]):
            got = model._serialize_cells(line, len(line))
            want = _reference_row(line, len(line))
            assert got == want, f"{field}: {got} != {want}"


async def test_random_lines_match_reference():
    rng = random.Random(8880)
    pool_kw = [{}, {"fg": "red"}, {"bg": "0a0b0c"}, {"bold": True, "fg": "brightred"},
               {"underscore": True, "ul_kind": 2}, {"underscore": True, "ul_color": "123456"},
               {"reverse": True}, {"dim": True}, {"link": "https://a.test/"},
               {"link": "https://b.test/", "bg": "blue"}, {"strikethrough": True},
               {"bg": "373737", "fg": "505050"}, {"blink": True}, {"italics": True}]
    datas = ["a", "b", " ", "가", "", "x", None, "é", "🌟"]
    cells = [Char(d, **kw) for d in datas for kw in pool_kw]
    for _ in range(400):
        model._CELL_KEY.clear() if rng.random() < 0.2 else None
        n = rng.randint(1, 60)
        line = []
        for _ in range(n):
            if line and rng.random() < 0.4:
                line.append(line[-1])                 # 같은 객체 연속(빈칸·같은 펜의 같은 글자)
            else:
                c = rng.choice(cells)
                # 값은 같고 객체는 다른 셀도 섞는다(메모는 값으로 찾는다)
                line.append(c._replace() if rng.random() < 0.3 else c)
        assert model._serialize_cells(line, n) == _reference_row(line, n), line


async def test_unhashable_cells_fall_back():
    """해시 못 하는 셀(시험의 가짜 셀)도 같은 결과 — 메모를 건너뛴다."""
    class _Cell:
        __hash__ = None

        def __init__(self, data, fg="default"):
            self.data, self.fg, self.bg = data, fg, "default"
            self.bold = self.italics = self.underscore = self.reverse = False

    line = [_Cell("a"), _Cell("b"), _Cell("c", fg="red")]
    assert model._serialize_cells(line, 3) == _reference_row(line, 3)


async def test_cell_memo_is_bounded():
    model._CELL_KEY.clear()
    line = [Char(chr(0x4e00 + i)) for i in range(model._CELL_KEY_MAX + 100)]
    model._serialize_cells(line, len(line))
    assert len(model._CELL_KEY) <= model._CELL_KEY_MAX


async def test_pane_render_matches_reference_rows():
    """호출부까지 — `Pane.render`(빠른 길·전체 길)·`preview_rows` 의 행이 대조군과 같다."""
    rng = random.Random(888)
    pieces = ["abc ", "가나", "🌟", "\x1b[31m", "\x1b[1;4:3m", "\x1b[0m", "\x1b[48;2;55;55;55m",
              "\x1b[38;2;80;80;80m", "\x1b[7m", "\x1b]8;;https://x.test/\x1b\\", "\x1b]8;;\x1b\\",
              "\r\n", "\x1b[H", "\x1b[K", "x" * 25, "\t", "\x1b[58;5;9m", "\x1b[2m"]
    data = "".join(rng.choice(pieces) for _ in range(800)).encode()
    p = Pane(pid=-1, fd=-1, cols=50, rows=10)
    for i in range(0, len(data), 97):
        p.feed(data[i:i + 97])
        rows, _cur = p.render(True)
        scr = p.screen
        want = [_reference_row(scr.buffer[y], scr.columns) for y in range(scr.lines)]
        assert rows == want
    p._row_cache = None
    rows, _cur = p.render(True)
    assert rows == [_reference_row(p.screen.buffer[y], 50) for y in range(10)]
    assert p.preview_rows(50, 10) == rows
