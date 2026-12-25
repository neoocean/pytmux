"""다시 칠하지 않는 호스트(번들 ConPTY)의 패널은 크기가 바뀌면 줄을 **다시 접는다**(pytmux-1069).

번들 OpenConsole 은 크기가 바뀌면 제 버퍼를 다시 접고 한 바이트도 안 보낸다. 그 뒤 쓰는 자리
(쿡드 리드의 에코 · 프롬프트)는 다시 접힌 버퍼의 자리다. 아래 수치는 실기에서 뜬 것이다
(2026-12-25 alienware · OpenConsole 1.24 · cmd.exe · `_prewrap_heuristic` 를 끈 파이썬 서버):

- 28열에서 친 줄들을 118열로 넓힌 뒤 호스트의 커서는 `(57, 6)` 이었다 — 위에 붙여 다시 접은
  자리와 같다. 그 자리에서 호스트가 `echo BBBBBBBBBB` 를 다시 그렸다.
- 거기서 `X` 를 치고 28열로 되돌린 뒤 호스트의 커서는 `(2, 16)` 이었다.

종전에는 접지 않고 잘라서 줄인 폭 밖의 글자를 잃었고(접힌 프롬프트 둘째 줄), 넓히면 호스트가 한
줄로 아는 것을 우리는 여러 줄로 들고 있어 그 위에 덧써졌다. 같은 규칙의 Rust 판은
`client/crates/vt` 의 `Screen::reflow` 이고 둘은 `vt_screen.json` 픽스처로 맞댄다.

★ 뮤테이션으로 재 봤다: `Pane.resize` 의 `reflow=` 를 `False` 로 · `linefeed` 의 표식 지우기를
빼면 아래가 붉어진다.
"""
import harness  # noqa: F401  (경로 설정)
from pytmuxlib import model
from pytmuxlib.model import Pane

PROMPT = "wjkim@ALIENWARE C:\\Users\\wjkim\\r1069\\tree>"
BANNER = ("Microsoft Windows [Version 10.0.26300.9974]\r\n"
          "(c) Microsoft Corporation. All rights reserved.\r\n\r\n")
A = "A" * 70


class _Pty:
    def __init__(self, fwd):
        self.forwards_queries = fwd

    def write(self, data):
        pass

    def set_winsize(self, *_a):
        pass


def _pane(cols, rows, fwd=True):
    p = Pane(-1, -1, cols, rows, vt_parser="native")
    p.pty = _Pty(fwd)
    return p


def _rows(p):
    s = p._main
    return ["".join(s.buffer[y][x].data for x in range(s.columns)).rstrip() for y in range(s.lines)]


def _cursor(p):
    return (p._main.cursor.x, p._main.cursor.y)


def _session(p):
    p.feed((BANNER + PROMPT + "echo " + A + "\r\n" + A + "\r\n\r\n" + PROMPT
            + "echo BBBBBBBBBB").encode())


def test_widening_lands_where_the_host_put_its_cursor():
    with harness.patched(model, REPLY_TO_CHILD=False):
        p = _pane(28, 40)
        _session(p)
        narrow = _rows(p)
        assert _cursor(p) == (1, 16), _cursor(p)
        p.resize(118, 40)
        assert _cursor(p) == (57, 6), _cursor(p)       # 실기의 호스트 커서
        assert _rows(p)[:7] == [
            "Microsoft Windows [Version 10.0.26300.9974]",
            "(c) Microsoft Corporation. All rights reserved.",
            "",
            PROMPT + "echo " + A,
            A,
            "",
            PROMPT + "echo BBBBBBBBBB",
        ], _rows(p)[:7]
        # 호스트가 그 자리에 쓰는 글이 프롬프트 뒤에 붙는다.
        p.feed(b"X")
        assert _rows(p)[6] == PROMPT + "echo BBBBBBBBBBX"
        p.resize(28, 40)
        assert _cursor(p) == (2, 16), _cursor(p)       # 실기의 호스트 커서
        assert _rows(p)[:16] == narrow[:16]
        assert _rows(p)[16] == "BX"
        assert len(p._main.history.top) == 0
        # 호스트가 줄인 **직후**(가드 창 안) 보낸 바이트 그대로 — 쿡드 리드 줄을 새 폭에서 줄바꿈에
        # 기대어 다시 그린다. 가드가 걸려 있으면 `X` 가 끝 칸을 덮어 `BX` 줄이 지워진다.
        p.feed(b"\x1b[16;15H\x1b[J\x1b[16;15Hecho BBBBBBBBBBX\x1b[17;3H")
        assert _rows(p)[15:17] == [narrow[15], "BX"], _rows(p)[14:18]
        assert _cursor(p) == (2, 16)
        p.feed(b"\x1b[17;3HY\x1b[17;4H")
        assert _rows(p)[16] == "BXY"


def test_widening_then_the_hosts_repaint_bytes():
    """넓힌 직후 호스트가 실제로 보낸 바이트(`CSI 7;43H ESC[J …`)가 다시 접은 자리에 맞는다."""
    with harness.patched(model, REPLY_TO_CHILD=False):
        p = _pane(28, 38)
        _session(p)
        p.resize(118, 38)
        p.feed(b"\x1b[7;43H\x1b[J\x1b[7;43Hecho BBBBBBBBBB\x1b[K\x1b[7;58H")
        assert _rows(p)[3:7] == [PROMPT + "echo " + A, A, "", PROMPT + "echo BBBBBBBBBB"]
        assert all(r == "" for r in _rows(p)[7:])
        assert _cursor(p) == (57, 6)


def test_shrinking_keeps_the_folded_tail_of_a_wide_prompt():
    """1069 의 본 증상 — 넓게 그린 프롬프트를 좁히면 둘째 줄이 사라지던 것."""
    with harness.patched(model, REPLY_TO_CHILD=False):
        p = _pane(118, 10)
        p.feed((BANNER + PROMPT).encode())
        p.resize(29, 10)
        rows = _rows(p)
        assert rows[5:7] == [PROMPT[:29], PROMPT[29:]], rows
        assert _cursor(p) == (len(PROMPT) - 29, 6)
        assert rows[0] == BANNER[:29] and rows[1] == BANNER[29:43]


def test_a_repainting_host_is_still_cut_not_refolded():
    """대조군 — 질의를 안 넘기는 호스트(시스템 conhost · Unix pty)는 종전대로 자른다."""
    with harness.patched(model, REPLY_TO_CHILD=False):
        p = _pane(118, 10, fwd=False)
        p.feed((BANNER + PROMPT).encode())
        p.resize(29, 10)
        assert _rows(p)[3] == PROMPT[:29]
        assert _rows(p)[4] == ""


def test_rows_pushed_past_the_top_go_to_the_scrollback():
    with harness.patched(model, REPLY_TO_CHILD=False):
        p = _pane(40, 4)
        p.feed(b"".join(b"%d " % i + b"x" * 30 + b"\r\n" for i in range(3)) + b"$ ")
        p.resize(10, 4)
        hist = [r.text.rstrip() for r in p._main.history.top]
        # 32글자 줄 셋 = 4행씩 12행 + 프롬프트 1행 → 4행 화면에 넘친 9행이 스크롤백으로 간다.
        assert hist == ["0 xxxxxxxx", "xxxxxxxxxx", "xxxxxxxxxx", "xx", "1 xxxxxxxx",
                        "xxxxxxxxxx", "xxxxxxxxxx", "xx", "2 xxxxxxxx"], hist
        assert _rows(p) == ["xxxxxxxxxx", "xxxxxxxxxx", "xx", "$"]
        assert _cursor(p) == (2, 3)


def test_wide_characters_fold_whole_and_rejoin():
    with harness.patched(model, REPLY_TO_CHILD=False):
        p = _pane(20, 6)
        p.feed("ab가나다라마바사아자차카타".encode())     # 2 + 24칸 → 20칸에서 접힌다
        p.resize(7, 6)
        # 넓은 글자는 끝 칸에 반쪽으로 안 들어간다 — 그 칸을 비우고 다음 행으로 넘긴다.
        assert _rows(p)[:5] == ["ab가나", "다라마", "바사아", "자차카", "타"], _rows(p)
        assert _cursor(p) == (2, 4)
        p.resize(20, 6)
        assert _rows(p)[:2] == ["ab가나다라마바사아자", "차카타"], _rows(p)
        assert _cursor(p) == (6, 1)


def test_an_explicit_line_feed_clears_a_stale_wrap_mark():
    """다시 그린 줄에 남은 낡은 표식이 남의 줄과 이어 붙이지 않는다(tmux·conhost 와 같다)."""
    with harness.patched(model, REPLY_TO_CHILD=False):
        p = _pane(20, 6)
        p.feed(b"W" * 30)                       # 0행이 접혀 표식을 단다
        assert getattr(p._main.buffer[0], "wrapped", False)
        p.feed(b"\x1b[1;1Hredrawn\x1b[K\r\nnext\x1b[K")
        assert not getattr(p._main.buffer[0], "wrapped", False)
        p.resize(40, 6)
        assert _rows(p)[:2] == ["redrawn", "next"], _rows(p)
