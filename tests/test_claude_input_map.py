"""`claude_input_map` — 입력박스 긁기를 «글 + 셀 지도 + 커서 인덱스 + lossy 사유» 로(pytmux-852).

골든 = `tests/fixtures/claude/input_map.json`(기대값은 손으로 셌다). 같은 표본을 두 길로 잰다:

⑴ 문자열 행 — `screen_text` 한 줄 · 클라 pane_content 를 이은 것(정본 클라가 쥔 모양).
⑵ 셀 객체 행 — 표본을 **서버 화면 모델**(`NativeScreen`)에 실제로 그려 그 `buffer` 를 넘긴다.
   격자를 짓는 쪽이 이 함수와 독립이라, ⑴의 열 계산을 서버 격자와 대조하는 셈이다.

그리고 왕복 성질 — 화면을 `cells` 를 따라 읽으면(폭 0 = 개행) `text` 가 나온다 — 을 서버 격자
위에서 모든 표본에 단언한다. `claude_input_box` 가 껍질이 된 뒤에도 같은 글을 내는지도 함께 본다.
"""
import json
import os
import types

import harness  # noqa: F401  (경로 설정)
from pytmuxlib.cellwidth import line_cells
from pytmuxlib.claude import servermixin
from pytmuxlib.claude.claude import (InputMap, claude_input_box,
                                     claude_input_map)
from pytmuxlib.nativescreen import NativeScreen

_FIXTURE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "fixtures", "claude", "input_map.json")


def _cases():
    with open(_FIXTURE, encoding="utf-8") as fp:
        cases = json.load(fp)["cases"]
    assert len(cases) >= 20, f"골든 표본이 줄었다: {len(cases)}"
    return cases


def _expand(cells):
    """`{"run": [행, 첫 열, 개수]}` 줄임을 폭 1 셀 목록으로 편다."""
    out = []
    for c in cells:
        if isinstance(c, dict):
            r, c0, n = c["run"]
            out.extend((r, c0 + i, 1) for i in range(n))
        else:
            out.append(tuple(c))
    return out


def _draw(lines, reverse=()):
    """표본 줄을 서버 화면 모델에 그린다(열은 그 모델의 폭 규칙이 정한다)."""
    cols = max(line_cells(ln) for ln in lines) + 4
    scr = NativeScreen(cols, len(lines))
    for y, ln in enumerate(lines):
        scr.cursor_position(y + 1, 1)
        scr.draw(ln)
    for x, y in reverse:
        scr.buffer[y][x] = scr.buffer[y][x]._replace(reverse=True)
    return scr


def _cell_rows(scr):
    return [[scr.buffer[y][x] for x in range(scr.columns)] for y in range(scr.lines)]


def _check(name, got, exp, path):
    assert isinstance(got, InputMap)
    where = f"[{path}] {name}"
    assert got.text == exp["text"], f"{where}: text {got.text!r} != {exp['text']!r}"
    assert list(got.cells) == _expand(exp["cells"]), \
        f"{where}: cells {list(got.cells)} != {_expand(exp['cells'])}"
    assert got.cursor == exp["cursor"], f"{where}: cursor {got.cursor} != {exp['cursor']}"
    assert sorted(got.lossy) == sorted(exp["lossy"]), \
        f"{where}: lossy {sorted(got.lossy)} != {sorted(exp['lossy'])}"
    if "clusters" in exp:
        assert list(got.clusters) == exp["clusters"], f"{where}: clusters {got.clusters}"
    # 모양 불변식 — 지도가 글과 따로 놀면 인덱스로 편집할 수 없다.
    assert len(got.cells) == len(got.clusters), where
    if got.text is not None:
        assert "".join(got.clusters) == got.text, where
    assert got.cursor is None or 0 <= got.cursor <= len(got.clusters), where


def _call(c, rows):
    cur = tuple(c["cursor"]) if c.get("cursor") is not None else None
    return claude_input_map(rows, tuple(c.get("wrap", ())), cur,
                            reverse_cursor=bool(c.get("reverse_cursor")))


async def test_golden_string_rows():
    """⑴ 문자열 행 — 글·셀 지도·커서 인덱스·lossy 가 손으로 센 값과 같다."""
    n = 0
    for c in _cases():
        if c.get("string", True) is False:
            continue
        _check(c["name"], _call(c, c["lines"]), c["expect"], "문자열")
        n += 1
    assert n >= 17, n


async def test_golden_server_grid_rows():
    """⑵ 셀 객체 행 — 표본을 서버 화면 모델에 그린 격자로 같은 골든을 낸다(역상 폴백 포함)."""
    n = 0
    for c in _cases():
        if c.get("screen", True) is False:
            continue
        scr = _draw(c["lines"], [tuple(r) for r in c.get("reverse", ())])
        _check(c["name"], _call(c, _cell_rows(scr)), c["expect"], "서버 격자")
        n += 1
    assert n >= 20, n


async def test_round_trip_reading_screen_along_cells_yields_text():
    """왕복 성질 — 서버 격자를 `cells` 를 따라 읽으면(폭 0 = 개행, 되살린 공백 = 빈 칸)
    `text` 가 그대로 나온다. 셀 지도가 한 칸이라도 밀리면 다른 글자를 집는다."""
    n = 0
    for c in _cases():
        if c.get("screen", True) is False:
            continue
        scr = _draw(c["lines"], [tuple(r) for r in c.get("reverse", ())])
        for rows in (_cell_rows(scr), None if c.get("string", True) is False else c["lines"]):
            if rows is None:
                continue
            m = _call(c, rows)
            if m.text is None:
                continue
            read = "".join("\n" if w == 0 else scr.buffer[r][col].data
                           for r, col, w in m.cells)
            assert read == m.text, f"{c['name']}: {read!r} != {m.text!r}"
            # 폭도 격자와 맞아야 한다 — 폭 2 묶음 뒤 칸은 연속 칸("")이다.
            for r, col, w in m.cells:
                if w == 2:
                    assert scr.buffer[r][col + 1].data == "", (c["name"], r, col)
            n += 1
    assert n >= 30, n


async def test_input_box_wrapper_text_unchanged():
    """`claude_input_box` 는 껍질이다 — 커서 열이 없으니 줄 끝 공백 복원이 없고, 글은
    `box_text`(없으면 골든 글)와 같다."""
    for c in _cases():
        if c.get("string", True) is False:
            continue
        cy = c["cursor"][1] if c.get("cursor") is not None else None
        want = c.get("box_text", c["expect"]["text"])
        got = claude_input_box(c["lines"], tuple(c.get("wrap", ())), cy)
        assert got == want, f"{c['name']}: {got!r} != {want!r}"


async def test_input_map_rows_are_box_rows_only():
    """대조군 — 박스 밖(대화 본문·footer)의 글자는 셀 지도에 들어오지 않는다."""
    lines = ["⏺ 출력 본문", " ─────", " ❯\xa0hi", " ─────", "   ? for shortcuts"]
    m = claude_input_map(lines, (), (5, 2))
    assert {r for r, _c, _w in m.cells} == {2}
    assert m.text == "hi" and m.cursor == 2 and not m.lossy


def _rule_screen(cols, rows):
    scr = NativeScreen(cols, rows)
    for y in (0, rows - 2):
        scr.cursor_position(y + 1, 1)
        scr.draw("─" * (cols - 1))
    scr.cursor_position(rows, 1)
    scr.draw("? for shortcuts"[:cols - 1])
    return scr


async def test_screen_input_map_autowrap_joins_rows():
    """서버 입구 — 화면 줄의 soft-wrap 태그(「다음 줄로 넘어간다」)를 **그대로** 넘긴다.
    파서의 `wrap` 규약이 서버 규약과 같기 때문이다(pytmux-852)."""
    scr = _rule_screen(8, 5)
    scr.cursor_position(2, 1)
    scr.draw(" ❯\xa0abcdefgh")          # 8칸 폭 — "fgh" 가 오토랩으로 다음 줄에 간다
    assert getattr(scr.buffer[1], "wrapped", False)
    assert servermixin.screen_wrap_rows(scr) == [1]
    m = servermixin.screen_input_map(scr)
    assert m.text == "abcdefgh", m
    assert list(m.cells) == [(1, c, 1) for c in range(3, 8)] + [(2, c, 1) for c in range(3)]
    assert (scr.cursor.x, scr.cursor.y) == (3, 2)
    assert m.cursor == 8 and not m.lossy
    # 대조군 — 종전 읽기(「윗줄에 붙는 행」= 한 칸 내린 값)로 넘기면 이어 붙지 않는다.
    rows = [[scr.buffer[y][x] for x in range(8)] for y in range(5)]
    assert claude_input_map(rows, [2], (3, 2)).text == "abcde\nfgh"
    # `/rename` 게이트 입구(`_claude_composer_text`)도 같은 태그를 쓴다.
    mixin = servermixin.ServerClaudeMixin
    assert mixin._claude_composer_text(None, types.SimpleNamespace(screen=scr)) == "abcdefgh"


async def test_wrap_from_the_real_server_render_path_joins():
    """회귀 오라클(pytmux-852) — **실제 서버 렌더 길**(`Pane.feed` → `Pane.render` 의
    `_last_wrap`, 클라에 `screen` 프레임 `wrap` 으로 그대로 가는 값)로 만든 soft-wrap 프롬프트가
    정본 파서에서 한 줄로 이어진다. 두 클라는 이 값을 그대로 넘긴다(정본 `client_prompt_text`
    · GUI `Session::prompt_text`). 종전 읽기(`ri in wrap`)로 되돌리면 넘어간 자리에 개행이
    끼어 `"abcdefg\\nhijk"` 가 된다."""
    from pytmuxlib.claude import client_prompt_text
    from pytmuxlib.model import Pane

    pane = Pane(0, -1, 10, 5)
    pane.feed("\x1b[H─────────\r\n ❯\xa0abcdefghijk\r\n─────────\r\n"
              "? help\x1b[3;5H".encode("utf-8"))   # footer 는 폭 안에(넘치면 화면이 스크롤)
    rows, cursor = pane.render(True)
    wrap = list(pane._last_wrap)
    assert wrap == [1], wrap                      # 서버 규약: 1행이 2행으로 넘어간다
    lines = ["".join(seg[0] for seg in row) for row in rows]
    assert lines[2].startswith("hijk"), lines
    assert claude_input_box(lines, wrap, cursor[1]) == "abcdefghijk"
    # 정본 클라 입구 — 서버 프레임을 받은 그대로(pane_content · pane_wrap)를 넘긴다.
    app = types.SimpleNamespace(pane_claude={7: {"claude": True}},
                                pane_content={7: (rows, cursor)},
                                pane_wrap={7: set(wrap)})
    assert client_prompt_text(app, 7) == "abcdefghijk"


async def test_screen_input_map_hidden_cursor_and_reverse_fallback():
    """숨긴 커서는 인덱스를 안 낸다(`cursor_off`). 역상 폴백은 켰을 때만 그 자리를 쓴다."""
    scr = _rule_screen(10, 4)
    scr.cursor_position(2, 1)
    scr.draw(" ❯\xa0abc")
    scr.buffer[1][4] = scr.buffer[1][4]._replace(reverse=True)
    scr.cursor.x, scr.cursor.y = 6, 1
    assert servermixin.screen_input_map(scr).cursor == 3        # 보이는 커서 = 글 끝
    scr.cursor.hidden = True
    off = servermixin.screen_input_map(scr)
    assert off.text == "abc" and off.cursor is None and "cursor_off" in off.lossy
    on = servermixin.screen_input_map(scr, reverse_cursor=True)
    assert on.cursor == 1 and not on.lossy
    # 메서드 입구 — 화면을 못 읽으면 None(예외를 서버 루프로 올리지 않는다).
    mixin = servermixin.ServerClaudeMixin
    assert mixin._claude_composer_map(None, types.SimpleNamespace(screen=scr)).text == "abc"
    assert mixin._claude_composer_map(None, types.SimpleNamespace(screen=None)) is None


# ── Claude 가 스스로 접은 행(pytmux-942) ─────────────────────────────────────────────
# Claude Code 는 긴 프롬프트 줄을 단말 자동 줄바꿈 없이 **스스로** 접어 그린다(단말 wrap 표식이 없다).
# 접는 폭 = 패널 폭 − 글 시작 열 − 2(번들 판독 · `claude_fold_width`) · `wrap-ansi` 의 `trim:false` 라
# 접힌 자리의 공백은 윗행 끝에 남는다. 판정 = `fold_join`: 「윗행 + 공백 + 아랫행 첫 낱말」 이 폭 안에
# 들었다면 진짜 줄바꿈(확실) · 넘으면 접힘.
# 변이(이 절이 떨어져야 하는 것): `claude_input_map` 의 접힘 판정 호출을 빼면(늘 "\n") 실측 표본이 운다 ·
# 판정의 「폭 안에 들면 줄바꿈」 을 빼면 진짜 줄바꿈 대조군이 운다.
LOREM = ("Lorem ipsum dolor sit amet consectetur adipiscing elit sed do eiusmod tempor "
         "incididunt ut labore et dolore magna aliqua Ut enim ad minim veniam")

#: 실측(pytmux-861 코멘트 251401 원자료 · v2.1.337 · fullscreen · 108열 패널) — 캡처 그대로(끝 공백은 잘렸다).
MEASURED_FOLD = [
    "",
    "─" * 108,
    "❯\xa0Lorem ipsum dolor sit amet consectetur adipiscing elit sed do eiusmod tempor "
    "incididunt ut labore et",
    "  dolore magna aliqua Ut enim ad minim veniam",
    "─" * 108,
    "  ⏵⏵ auto mode on (shift+tab to cycle)",
]


async def test_942_measured_claude_fold_reads_as_a_space():
    """실측 표본 — 윗행 100자에서 접힌 글이 원 버퍼와 바이트로 같다(가짜 `\\n` 없음). 접힌 공백은 윗행 끝
    다음 칸(102열 · 폭 1)의 묶음이다 — 실측으로 그 칸에 커서가 섰다(Ctrl+U 뒤 103열)."""
    assert len(MEASURED_FOLD[2]) == 102
    for rows in (MEASURED_FOLD, _cell_rows(_draw(MEASURED_FOLD))):
        m = claude_input_map(rows, (), (2 + 43, 3))
        assert m.text == LOREM, repr(m.text)
        assert m.folds == ((100, " ", 2),), m.folds
        assert m.cells[100] == (2, 102, 1), m.cells[100]
        assert m.cursor == len(LOREM) and not m.lossy
    # 껍질(작성창 시드 · /rename 게이트)도 같은 글이다.
    assert claude_input_box(MEASURED_FOLD, (), 3) == LOREM


async def test_942_real_newline_controls():
    """대조군 — 진짜 줄바꿈은 그대로다: ⑴ 짧은 줄 뒤(아랫행 첫 낱말이 윗행에 들어갈 자리가 있었다) ·
    ⑵ 빈 줄 · ⑶ 폭을 모르는 블록(경계 없는 busy · 문자열 행)."""
    rule = "─" * 108
    for text in ("short line\nsecond line", "a\n\nb", LOREM[:80] + "\n" + "word"):
        rows = ["", rule] + [("❯\xa0" if i == 0 else "  ") + ln
                             for i, ln in enumerate(text.split("\n"))] + [rule]
        m = claude_input_map(rows)
        assert m.text == text and m.folds == (), (text, m.text, m.folds)
    # ⑶ 경계 없는 블록(문자열 행) — 폭을 모르니 접힘을 안 본다(종전 그대로).
    block = ["⏺ 일하는 중", "❯\xa0" + LOREM[:100], "  " + LOREM[101:], "", "  esc to interrupt"]
    m = claude_input_map(block, (), (3, 2))
    assert m.text == LOREM[:100] + "\n" + LOREM[101:] and m.folds == (), m


async def test_942_fold_join_table():
    """판정 표 — `fold_join(윗행 폭, 윗행 끝 묶음 폭, 윗행 끝 낱말 폭, 아랫행 첫 낱말 폭, 아랫행 첫 묶음 폭, W)`."""
    from pytmuxlib.claude.claude import claude_fold_width, fold_join
    W = 104
    assert claude_fold_width(108, 2) == W and claude_fold_width(20, 2) == 0
    assert fold_join(100, 1, 2, 6, 1, W) == " "          # 실측 — dolore(6) 가 못 들어갔다
    assert fold_join(97, 1, 2, 6, 1, W) is None           # 들어갈 자리가 있었다 = 진짜 줄바꿈
    assert fold_join(104, 1, 104, 5, 1, W) == ""          # 꽉 찬 행(긴 낱말을 칸으로 잘랐다)
    assert fold_join(104, 1, 3, 0, 1, W) == ""            # 꽉 찬 행 뒤 공백이 아랫행 머리로 갔다
    assert fold_join(103, 2, 103, 2, 2, W) == ""          # 넓은 글자 낱말 — 한 칸이 남았다
    assert fold_join(103, 2, 4, 2, 2, W) == " "           # 넓은 글자지만 낱말 접힘
    assert fold_join(100, 1, 2, 6, 0, W) is None          # 아랫행이 비었다
    assert fold_join(100, 1, 2, 6, 1, 0) is None          # 폭을 모른다


async def test_942_fake_claude_word_wrap_round_trips():
    """성질 — 대역(`FakePrompt(width=…)` · wrap-ansi trim:false 꼴)이 접은 화면을 긁으면 **줄바꿈 없는** 글은
    언제나 원 버퍼 그대로다(낱말 접힘 · 긴 낱말 자름 · 꽉 찬 행 뒤 공백 · 넓은 글자). 셀 지도도 격자와 맞는다."""
    import random
    from _fake_prompt import FakePrompt
    from pytmuxlib.claude.claude import fold_rows_text
    rnd = random.Random(942)
    vocab = ["a", "to", "the", "fold", "Lorem", "ipsum", "consectetur", "가나", "한국어로", "x" * 70,
             "y" * 130, "접힘을", "z" * 34]
    n = 0
    for width in (40, 60, 108):
        for _ in range(60):
            words = [rnd.choice(vocab) for _ in range(rnd.randint(1, 40))]
            text = " ".join(words)       # ⚠ 낱말 사이 공백 둘 이상이 접힌 자리는 못 잰다(머리말 · 보고)
            fp = FakePrompt(text, rnd.randint(0, len(text)), width=width)
            rows = fp.rows()
            m = claude_input_map(rows, (), fp.cursor_xy())
            assert m.text == text, (width, text, m.text)
            assert m.cursor == fp.cur, (width, text, m.cursor, fp.cur)
            assert len(m.cells) == len(m.clusters)
            # 행 수만큼 줄이 있는 글(통째 대체가 End·Ctrl+U 를 세는 글)은 화면 행과 같다.
            assert fold_rows_text(m).count("\n") + 1 == len(rows) - 5, (width, text)
            n += 1
    assert n == 180


async def test_942_space_moved_to_next_row_and_wide_hard_break():
    """꽉 찬 행 뒤의 공백은 아랫행 머리로 간다(`trim:false`) — 그 공백은 글이고 이음은 빈 이음이다.
    넓은 글자 낱말을 자르다 한 칸이 남은 행도 빈 이음이다."""
    from _fake_prompt import FakePrompt
    W = 36                                            # 폭 40 패널
    t1 = "x" * W + " tail"
    fp = FakePrompt(t1, width=40)
    assert fp.rows()[3:5] == ["❯\xa0" + "x" * W, "   tail"], fp.rows()
    m = claude_input_map(fp.rows(), (), fp.cursor_xy())
    assert m.text == t1 and m.folds == ((W, "", 3),), m.folds
    t2 = "가" * 40
    fp = FakePrompt(t2, width=40)
    m = claude_input_map(fp.rows(), (), fp.cursor_xy())
    assert m.text == t2 and [s for _i, s, _r in m.folds] == ["", ""], m.folds


async def test_942_client_clear_text_counts_rows():
    """정본 클라 입구 — `client_prompt_text(rows=True)` 는 접힌 행마다 줄을 나눈 글(통째 대체가 End·Ctrl+U 를
    화면 행 수로 세게) · 기본은 원 버퍼 글(작성창 시드)."""
    from pytmuxlib.claude import client_prompt_text
    content = [[(ln, {})] for ln in MEASURED_FOLD]
    app = types.SimpleNamespace(pane_claude={7: {"claude": "idle"}},
                                pane_content={7: (content, (45, 3))}, pane_wrap={7: set()})
    assert client_prompt_text(app, 7) == LOREM
    assert client_prompt_text(app, 7, rows=True) == LOREM[:100] + "\n" + LOREM[101:]
