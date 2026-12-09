"""콘텐츠 탭의 한정 마크다운(pytmux-844) — `pytmuxlib/mdtext.py`.

양성 오라클만 둔다(「깨지지 않았다」가 아니라 「이 표식이 이 역할로 나온다」). 되돌리면 죽어야 하는 것:
  · 굵게 해석을 빼면 → test_inline_roles · test_bold_needs_a_closing_mark
  · 코드 해석을 빼면 → test_inline_roles · test_code_block_is_verbatim
  · 링크 해석을 빼면 → test_inline_roles · test_link_requires_a_safe_url
  · escape 를 빼면 → test_escape_round_trips_plain_text
  · 표 머리 없는 판정을 빼면 → test_headless_table_is_key_value
Rust 짝(`proto::content`)은 같은 입력을 `client/scripts/gen_about.py` 의 답지로 맞댄다.
"""
import harness  # noqa: F401  (경로 설정)
from pytmuxlib import mdtext as m


def _flat(lines):
    return [(t, r) for ln in lines for t, r, _u in ln]


def test_inline_roles():
    sp = m.inline("a **b** `c` [d](https://x.org/) <mailto:e@f.g> h", "text")
    assert sp == [("a ", "text", None), ("b", "bold", None), (" ", "text", None),
                  ("c", "code", None), (" ", "text", None),
                  ("d", "link", "https://x.org/"), (" ", "text", None),
                  ("mailto:e@f.g", "link", "mailto:e@f.g"), (" h", "text", None)], sp


def test_bold_needs_a_closing_mark():
    assert m.inline("a ** b", "text") == [("a ** b", "text", None)]
    assert m.inline("**x** y", "td") == [("x", "bold", None), (" y", "td", None)]
    # 머리 칸은 이미 굵다 — 역할을 바꾸지 않는다
    assert m.inline("**x**", "th") == [("x", "th", None)]


def test_link_requires_a_safe_url():
    for bad in ("[a](javascript x)", "[a](b c)", "[a]()", "[a](u", "<ftp://x>", "<https://a b>"):
        assert all(r != "link" for _t, r, _u in m.inline(bad, "text")), bad
    # 빈 글 링크는 주소를 글로 쓴다 · 링크 글 안의 escape 는 풀린다
    assert m.inline("[](https://x.org/)", "text") == [("https://x.org/", "link", "https://x.org/")]
    assert m.inline("[a\\]b](https://x.org/)", "text") == [("a]b", "link", "https://x.org/")]


def test_escape_round_trips_plain_text():
    for s in ("a*b", "**x**", "`c`", "[a](https://x.org/)", "<https://x.org/>", "a|b",
              "# 제목 아님", "- 목록 아님", "  - 들여 쓴 목록 아님", "  ---", "   # x", "+ x", "_x", "\\", "C:\\path\\*"):
        e = m.escape(s)
        assert m.inline(e, "text") == [(s, "text", None)], (s, e)
        # 줄머리에 놓여도 블록이 되지 않는다
        assert m.fold(e, 80) == [[(s, "text", None)]], (s, e)
    assert m.escape("a\nb\tc") == "a b c"


def test_blocks():
    md = "# 제목 **굵게**\n\n문단\n---\n- 하나\n  - 둘\n      - 깊다\n"
    lines = m.fold(md, 40)
    assert lines[0] == [("# 제목 굵게", "heading", None)]
    assert lines[1] == []
    assert lines[2] == [("문단", "text", None)]
    assert lines[3] == [("─" * 40, "dim", None)]
    assert lines[4] == [("• 하나", "text", None)]
    assert lines[5] == [("  – 둘", "text", None)]
    assert lines[6] == [("      – 깊다", "text", None)]       # 단계 상한 3
    assert len(lines) == 7                                      # 끝 줄바꿈은 빈 줄이 아니다


def test_wrap_hangs_under_the_bullet():
    lines = m.fold("- " + "가나다 " * 10, 16)
    assert lines[0][0][0].startswith("• ")
    assert all(ln[0][0].startswith("  ") for ln in lines[1:]), lines
    assert all(sum(m.cells(t) for t, _r, _u in ln) <= 16 for ln in lines), lines
    # 낱말이 줄보다 길면 글자 단위로 자른다(무한 루프 없이)
    lines = m.fold("x" * 50, 8)
    assert [ln[0][0] for ln in lines] == ["x" * 8] * 6 + ["x" * 2]
    # 폭보다 넓은 한 글자도 진행한다
    assert m.fold("      - 가나", 8)


def test_headless_table_is_key_value():
    lines = m.fold("| | |\n|---|---|\n| 이름 | **값** |\n| 주소 | <https://x.org/> |", 40)
    assert lines[0] == [("이름  ", "key", None), ("값", "bold", None)], lines
    assert lines[1] == [("주소  ", "key", None), ("https://x.org/", "link", "https://x.org/")]
    assert len(lines) == 2                     # 머리 줄·구분선을 그리지 않는다


def test_headed_table_truncates_widest_column():
    lines = m.fold("| a | b |\n|---|---|\n| " + "x" * 30 + " | `y\\|z` |", 20)
    assert lines[0][0][1] == "th" and lines[1][0][1] == "dim"
    row = lines[2]
    assert sum(m.cells(t) for t, _r, _u in row) <= 20
    assert any("…" in t for t, _r, _u in row), row
    assert ("y|z", "code") in _flat([row]), row            # 칸 안의 \| 는 코드 안에서도 |


def test_table_without_separator_is_paragraphs():
    lines = m.fold("| a |\n| b |", 20)
    assert lines == [[("| a |", "text", None)], [("| b |", "text", None)]]


def test_code_block_is_verbatim():
    lines = m.fold("```\n**not bold** [x](https://x.org/)\n ``` 안 닫힘\n```\n뒤", 60)
    assert lines[0] == [("**not bold** [x](https://x.org/)", "pre", None)]
    assert lines[1] == [(" ``` 안 닫힘", "pre", None)]
    assert lines[2] == [("뒤", "text", None)]
    assert m.code_line("```x") == " ```x"
    # 안 닫힌 코드 블록은 끝까지
    assert m.fold("```\na", 20) == [[("a", "pre", None)]]


def test_hostile_input():
    assert m.fold(None, 20) == [] and m.fold(3, 20) == []
    big = "- a\n" * (m.MAX_LINES + 50)
    assert len(m.fold(big, 20)) == m.MAX_LINES
    assert m.fold("[" * 5000 + "`" * 3 + "*" * 5000, 20)
