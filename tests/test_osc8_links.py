"""OSC 8 하이퍼링크(pytmux-783) — 파서 → 셀 → 와이어(`ln`) → 재시작 스냅샷 → 정본 TUI 가 연다.

관문: `printf '\\e]8;;https://example.com\\e\\\\x\\e]8;;\\e\\\\'` 가 링크로 보이고 열린다 · 허용 목록
(pytmux-22 `http`/`https`) 밖 주소는 안 열린다 · 옛 클라는 모르는 칸(`ln`)을 무시한다.

⛔ 값을 만드는 함수만 재면 안 된다(공허 통과 2회) — 아래는 `_composite` 를 실제로 돌려 셀을 보고,
여는 것은 **OS 호출 대역**(`links._system_open` 을 갈아 끼운 것)의 호출 횟수로 잰다.
"""
from unittest.mock import patch

import harness  # noqa: F401 (경로 설정)
from harness import make_app, server_only, teardown, wait_until
from pytmuxlib import clientfeatures, links
from pytmuxlib.model import Pane
from pytmuxlib.vtparse import OSC8_URI_MAX, osc8_uri

GATE = b"\x1b]8;;https://example.com\x1b\\x\x1b]8;;\x1b\\"


def _row(seq: bytes, cols=40):
    pane = Pane(-1, -1, cols, 3)
    pane.feed(seq)
    rows, _ = pane.render(True)
    return pane, rows[0]


def _links(row):
    return [(t.strip(), st.get("ln")) for t, st in row if t.strip()]


# ── 파서 · 셀 ───────────────────────────────────────────────────────────────

async def test_the_gate_printf_puts_a_link_on_exactly_the_x_cell():
    pane, row = _row(b"a" + GATE + b"b")
    buf = pane.screen.buffer[0]
    assert [buf[i].link for i in range(3)] == [None, "https://example.com", None]
    assert _links(row) == [("a", None), ("x", "https://example.com"), ("b", None)]


async def test_bel_terminator_and_id_param_work_too():
    _, row = _row(b"\x1b]8;id=42;https://x.dev/a\x07AB\x1b]8;;\x07C")
    assert _links(row) == [("AB", "https://x.dev/a"), ("C", None)]


async def test_sgr_0_does_not_end_a_link_but_erase_does_not_inherit_it():
    # ls --hyperlink 은 링크 안에서 색을 리셋한다 — 링크가 끊기면 안 된다.
    pane, row = _row(b"\x1b]8;;https://x.dev/\x1b\\\x1b[31mR\x1b[0mN\x1b[mM\x1b]8;;\x1b\\")
    assert [ln for _, ln in _links(row)] == ["https://x.dev/"] * len(_links(row))
    assert "".join(t for t, _ in _links(row)) == "RNM"
    # 지운 칸(EL)은 펜의 링크를 물려받지 않는다.
    pane.feed(b"\x1b]8;;https://x.dev/\x1b\\\r\x1b[K")
    assert all(pane.screen.buffer[0][i].link is None for i in range(10))


async def test_a_link_spans_a_line_wrap_and_wide_characters():
    pane = Pane(-1, -1, 10, 3)
    pane.feed(b"\x1b]8;;https://x.dev/\x1b\\abcdefgh" + "한ij".encode() + b"\x1b]8;;\x1b\\z")
    rows, _ = pane.render(True)
    assert _links(rows[0]) == [("abcdefgh한", "https://x.dev/")]
    assert _links(rows[1]) == [("ij", "https://x.dev/"), ("z", None)], "줄바꿈을 넘어 이어진다"


async def test_bad_uris_draw_their_text_without_a_link():
    for body in (b"no-scheme", b"https://a\x01b", b"https://a b",
                 b"https://" + b"a" * OSC8_URI_MAX):
        _, row = _row(b"\x1b]8;;" + body + b"\x1b\\T\x1b]8;;\x1b\\", cols=40)
        assert _links(row) == [("T", None)], body[:20]
    assert osc8_uri(";file:///etc/passwd") == "file:///etc/passwd", \
        "서버는 스킴을 좁히지 않는다 — 여는 쪽 한 곳의 결정이다"
    assert osc8_uri(";") is None and osc8_uri("") is None


async def test_ris_and_an_overlong_osc_clear_the_pen():
    _, row = _row(b"\x1b]8;;https://x.dev/\x1b\\\x1bcR")
    assert _links(row) == [("R", None)], "RIS 뒤에도 링크가 남았다"
    # 잘린 OSC(4096 초과)는 링크를 **닫는다** — 앞 링크가 번지면 안 된다.
    _, row = _row(b"\x1b]8;;https://x.dev/\x1b\\A\x1b]8;;https://y/" + b"q" * 5000
                  + b"\x1b\\B")
    assert _links(row) == [("A", "https://x.dev/"), ("B", None)]


async def test_no_link_keeps_the_old_wire_shape():
    """대조군 — 링크가 없는 출력의 와이어는 한 글자도 안 바뀐다(옛 골든이 그대로)."""
    _, row = _row(b"\x1b[1mbold\x1b[0m plain")
    assert all("ln" not in st for _, st in row)


# ── 재시작 스냅샷(세션유지) · 델타 ───────────────────────────────────────────

async def test_restart_snapshot_round_trips_links():
    p = Pane(1234, -1, 40, 4)
    p.feed(b"pre " + b"\x1b]8;;https://x.dev/a\x1b\\\x1b[1mL\x1b[0mK\x1b]8;;\x1b\\ post\r\n")
    q = Pane(1234, -1, 40, 4)
    q.import_state(p.export_state())
    assert q.render(True)[0][0] == p.render(True)[0][0]
    assert ("LK", None) not in _links(q.render(True)[0][0])
    assert any(st.get("ln") == "https://x.dev/a" for _, st in q.render(True)[0][0])


# ── 정본 TUI: 보이고 · 열리고 · 밖은 안 열린다 ────────────────────────────────

async def test_make_style_carries_only_openable_links():
    from pytmuxlib.clientutil import make_style
    assert make_style({"ln": "https://example.com"}).link == "https://example.com"
    for bad in ("file:///etc/passwd", "javascript:alert(1)", "https://",
                "https://a/\x1b]0;pwn\x07", 7):
        assert not make_style({"ln": bad}).link, bad


async def _with_app(coro, size=(60, 12)):
    srv, task, sock = await server_only()
    app = make_app(sock)
    try:
        async with app.run_test(size=size) as pilot:
            assert await wait_until(pilot, lambda: app.layout.get("panes")), "첫 레이아웃"
            await coro(app, pilot, srv)
    finally:
        await teardown(srv, task, sock)


def _click(app, x, y):
    from textual import events
    ev = events.MouseDown(app.view, x=x, y=y, delta_x=0, delta_y=0, button=1,
                          shift=False, meta=False, ctrl=False)
    app.view.on_mouse_down(ev)


async def test_the_tui_shows_and_opens_an_osc8_link_and_refuses_others():
    async def body(app, pilot, srv):
        pane = app.layout.get("active")
        rect = next(p for p in app.layout["panes"] if p["id"] == pane)
        x, y = rect["x"], rect["y"]
        # 서버가 관문 printf 를 실어 보낸 모양 그대로(`a` + 링크 `x` + 허용 밖 링크 `f`).
        app._dispatch({"t": "screen", "pane": pane, "top": 0, "rows": [[
            ["a", {}], ["x", {"ln": "https://example.com"}],
            ["f", {"ln": "file:///etc/passwd"}]]]})
        app._composite()
        assert app.view._cells[y][x + 1][1].link == "https://example.com", "셀에 링크가 없다"
        opened = []
        with (patch.object(clientfeatures, "hit", return_value=False),
              patch.object(links, "_system_open", side_effect=lambda u: opened.append(u) or True),
              patch.object(app, "copy_text") as copy):
            span = app.view._span_at(x + 1, y)
            assert span == (y, x + 1, x + 2, "https://example.com", "link"), span
            _click(app, x + 1, y)
            assert opened == ["https://example.com"], "눌렀는데 안 열렸다"
            # 허용 목록 밖: 존도 없고 눌러도 OS 호출이 0 이다.
            assert app.view._span_at(x + 2, y) is None
            _click(app, x + 2, y)
            assert opened == ["https://example.com"], "허용 목록 밖 주소를 열었다"
            copy.assert_not_called()
    await _with_app(body)


async def test_open_link_rechecks_the_allowlist_at_the_opening_spot():
    calls = []
    with patch.object(links, "_system_open", side_effect=lambda u: calls.append(u) or True):
        assert links.open_link("https://x.dev/a")
        for bad in ("file:///etc/passwd", "javascript:alert(1)", "https://", "http://a b", None):
            assert not links.open_link(bad), bad
    assert calls == ["https://x.dev/a"]


# ── 옛 클라 호환 ────────────────────────────────────────────────────────────

async def test_an_old_client_reads_ln_as_an_unknown_key_and_draws_plain_text():
    """`ln` 을 모르는 클라(784 이전 make_style 과 같은 모양: 아는 키만 집는다)는 그 칸을 그냥
    글로 그린다 — 링크만 없는 화면이다."""
    from rich.style import Style
    _, row = _row(GATE)
    st = dict(row[0][1])
    known = {k: v for k, v in st.items() if k in ("f", "b", "bo", "it", "un", "rv", "st")}
    assert known == {} and Style(bold=bool(known.get("bo"))) == Style(bold=False)
    assert "".join(t for t, _ in row).strip() == "x"
