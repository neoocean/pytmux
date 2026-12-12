"""정본 TUI 의 그림 통과(pytmux-892 · `pytmuxlib/clientgfx.py`) — 호스트 kitty 그래픽 + 유니코드 플레이스홀더.

호스트 단말이 그림을 알면 TUI 는 ⑴ hello 에 `img` 를 싣고 ⑵ 받은 그림을 프레임 밖 APC(`a=T,U=1,q=2`)로
호스트에 한 번 넘기고 ⑶ 그림 자리 칸에 «플레이스홀더 + 줄·열 부호 + 24비트 전경색(=호스트 id)» 을 놓는다.
호스트가 모르면 아무것도 안 바뀐다(대조군).

되돌리면 실패해야 하는 오라클(뮤테이션 — 보고에 기록):
  · `_composite` 의 `paint_pane` 호출을 지우면 → test_e2e_*_reaches_the_terminal_bytes
  · `finish_frame` 호출을 지우면 → test_e2e_modal_backdrop_hides_the_image
  · hello 의 `caps.add("img")` 를 지우면 → test_e2e_*(서버가 그림 프레임을 안 보낸다)
  · `_dispatch` 의 `img-*` 갈래를 지우면 → test_e2e_*
  · 패널 사각형 자르기를 빼면 → test_paint_clips_to_the_pane_rect
  · 칸의 부호를 화면 좌표로 매기면 → test_paint_clips_to_the_pane_rect(잘린 그림의 첫 칸이 (0,0) 이 된다)
  · `q=2` 를 빼면 → test_transmit_is_quiet_and_round_trips
"""
import asyncio
import base64
import os
import re

import harness  # noqa: F401  (러너 위생 · 경로 설정)
from harness import wait_until

from pytmuxlib import clientgfx
from pytmuxlib.clientgfx import HostGfx, cell_text, host_supports
from pytmuxlib.kittyplaceholder import DIACRITICS, PLACEHOLDER

H64 = "ab" * 32


# ── 호스트 판별 ──────────────────────────────────────────────────────────────────

def test_host_supports_allowlist():
    lin = "linux"
    assert host_supports({"TERM": "xterm-kitty"}, lin)
    assert host_supports({"TERM": "xterm-ghostty"}, lin)
    assert host_supports({"TERM_PROGRAM": "ghostty", "TERM": "xterm-256color"}, lin)
    assert host_supports({"KITTY_WINDOW_ID": "3"}, "darwin")
    # 대조군 — 그래픽을 모르거나(xterm) 플레이스홀더를 물을 길이 없는 단말은 끈다
    assert not host_supports({"TERM": "xterm-256color"}, lin)
    assert not host_supports({"TERM": "xterm-256color", "TERM_PROGRAM": "WezTerm"}, lin)
    assert not host_supports({}, lin)
    # 멀티플렉서 아래 · Windows(범위 밖)
    assert not host_supports({"TERM": "xterm-kitty", "TMUX": "/tmp/t,1,0"}, lin)
    assert not host_supports({"TERM": "xterm-kitty", "STY": "1.pts"}, lin)
    assert not host_supports({"TERM": "xterm-kitty"}, "win32")
    # 강제
    assert host_supports({"PYTMUX_HOST_GFX": "kitty"}, "win32")
    assert not host_supports({"PYTMUX_HOST_GFX": "off", "TERM": "xterm-kitty"}, lin)


# ── APC ─────────────────────────────────────────────────────────────────────────

_APC_RE = re.compile(r"\x1b_G([^;\x1b]*)(?:;([^\x1b]*))?\x1b\\")


def _apcs(text):
    return [(dict(kv.split("=", 1) for kv in m.group(1).split(",")), m.group(2) or "")
            for m in _APC_RE.finditer(text)]


def test_transmit_is_quiet_and_round_trips():
    data = bytes(range(256)) * 40                  # 10240 B → base64 4 조각
    seq = clientgfx.transmit_seq(0x123456, {"fmt": 32, "w": 64, "h": 40}, data, (0, 0, 0, 0), 7, 3)
    parts = _apcs(seq)
    assert len(parts) == 4, len(parts)
    first = parts[0][0]
    assert first["a"] == "T" and first["U"] == "1" and first["i"] == str(0x123456)
    assert first["q"] == "2", "답을 막지 않으면 호스트의 OK 가 Textual 입력으로 샌다"
    assert (first["f"], first["s"], first["v"], first["c"], first["r"]) == ("32", "64", "40", "7", "3")
    assert "x" not in first and "w" not in first     # 자르기 없음 = 그림 전체
    assert [p[0].get("m") for p in parts] == ["1", "1", "1", "0"]
    assert base64.b64decode("".join(p[1] for p in parts)) == data
    # 자르기가 있으면 실린다 · PNG 는 s/v 가 없다
    k = _apcs(clientgfx.transmit_seq(9, {"fmt": 100, "w": 64, "h": 40}, b"x", (8, 0, 32, 40), 2, 2))[0][0]
    assert (k["x"], k["y"], k["w"], k["h"]) == ("8", "0", "32", "40") and "s" not in k
    assert "m" not in k                                # 한 조각이면 m 을 안 싣는다
    assert _apcs(clientgfx.delete_seq(77))[0][0] == {"a": "d", "d": "I", "i": "77", "q": "2"}


# ── 와이어 → 호스트 ───────────────────────────────────────────────────────────────

def _gfx(id_base=0x200000):
    writes, reqs = [], []
    return HostGfx(writes.append, reqs.append, id_base=id_base), writes, reqs


def _feed_image(g, h=H64, data=b"\x89PNG-fake", fmt=100, w=20, hh=40):
    g.on_msg({"t": "img-put", "pane": 1, "hash": h, "fmt": fmt, "w": w, "h": hh, "size": len(data)})
    return data


def test_wire_flow_requests_once_and_transmits_on_complete():
    g, writes, reqs = _gfx()
    data = _feed_image(g)
    pl = {"hash": H64, "row": 0, "col": 0, "cols": 2, "rows": 1, "z": 0, "x": 0, "y": 0,
          "src": [0, 0, 20, 40]}
    assert g.on_msg({"t": "img-place", "pane": 1, "alt": False, "placements": [pl]})
    g.on_msg({"t": "img-place", "pane": 1, "alt": False, "placements": [pl]})
    assert reqs == [H64], "같은 그림을 두 번 청했다"
    assert writes == [], "바이트가 오기 전에 썼다"
    b = base64.b64encode(data).decode()
    # 순서가 어긋난 조각은 버리고 다시 청할 수 있게 둔다
    assert not g.on_msg({"t": "img-data", "hash": H64, "off": 3, "total": len(data), "data": b})
    assert H64 not in g.requested
    g.on_msg({"t": "img-place", "pane": 1, "alt": False, "placements": [pl]})
    assert reqs == [H64, H64]
    half = len(data) // 2
    assert not g.on_msg({"t": "img-data", "hash": H64, "off": 0, "total": len(data),
                         "data": base64.b64encode(data[:half]).decode()})
    assert g.on_msg({"t": "img-data", "hash": H64, "off": half, "total": len(data),
                     "data": base64.b64encode(data[half:]).decode()})
    assert len(writes) == 1
    k = _apcs(writes[0])[0][0]
    assert k["i"] == str(0x200000) and k["f"] == "100" and k["c"] == "2" and k["r"] == "1"
    # 같은 모양을 다시 놓아도 다시 안 보낸다 · 다른 모양이 **동시에** 보이면 새 id 로 다시 보낸다
    g.on_msg({"t": "img-place", "pane": 2, "alt": False, "placements": [pl]})
    assert len(writes) == 1
    g.on_msg({"t": "img-place", "pane": 2, "alt": False, "placements": [dict(pl, cols=4, rows=2)]})
    assert len(writes) == 2 and _apcs(writes[1])[0][0]["i"] == str(0x200001)
    assert _apcs(writes[1])[0][1], "동시에 보이는 둘째 모양은 바이트를 실어야 한다"


def test_reshape_reuses_the_host_id_without_bytes():
    """모양만 바뀌면(크기 변경·스크롤 자르기) 바이트를 다시 안 보낸다 — 같은 호스트 id 의 배치만
    갈아 끼운다(사용자 결정 2026-12-12). 칠하는 칸의 전경색(= id)도 그대로다."""
    g, writes, reqs = _gfx()
    data = _feed_image(g)
    pl = {"hash": H64, "row": 0, "col": 0, "cols": 2, "rows": 1, "z": 0, "src": [0, 0, 20, 40]}
    g.on_msg({"t": "img-place", "pane": 1, "placements": [pl]})
    g.on_msg({"t": "img-data", "hash": H64, "off": 0, "total": len(data),
              "data": base64.b64encode(data).decode()})
    assert len(writes) == 1
    g.blobs.clear()                 # 로컬에서 바이트를 버렸어도 재배치는 된다(호스트가 쥐고 있다)
    g.on_msg({"t": "img-place", "pane": 1,
              "placements": [dict(pl, cols=4, rows=2, src=[0, 10, 20, 30])]})
    assert reqs == [H64], "재배치하려고 바이트를 다시 청했다"
    assert len(writes) == 2
    seq = _apcs(writes[1])
    assert [k for k, _ in seq] == [
        {"a": "d", "d": "i", "i": str(0x200000), "q": "2"},
        {"a": "p", "U": "1", "i": str(0x200000), "q": "2", "c": "4", "r": "2",
         "x": "0", "y": "10", "w": "20", "h": "30"}], seq
    assert all(not payload for _, payload in seq), "재배치에 바이트가 실렸다"
    key = clientgfx._key(clientgfx._sane_placement(dict(pl, cols=4, rows=2, src=[0, 10, 20, 30])))
    assert dict(g.host) == {key: 0x200000}
    # 호출부: 칠하기가 새 모양을 같은 id 로 놓는다
    cells, _ = _grid(10, 4)
    assert g.paint_pane(cells, 1, (0, 0, 10, 4), 0, 10, 4) == 8
    fg = cells[1][3][1].color.triplet
    assert (fg.red, fg.green, fg.blue) == (0x20, 0x00, 0x00) and cells[1][3][0] == cell_text(1, 3)


def test_hostile_placements_and_data_are_dropped():
    g, writes, reqs = _gfx()
    _feed_image(g)
    bad = [
        {"hash": "zz;a=d", "row": 0, "col": 0, "cols": 1, "rows": 1},     # 해시에 APC 글자
        {"hash": H64, "row": "0", "col": 0, "cols": 1, "rows": 1},
        {"hash": H64, "row": 0, "col": 0, "cols": 0, "rows": 1},
        {"hash": H64, "row": 0, "col": 0, "cols": len(DIACRITICS) + 1, "rows": 1},
        {"hash": H64, "row": 0, "col": -1, "cols": 1, "rows": 1},
        "nope",
    ]
    assert g.on_msg({"t": "img-place", "pane": 1, "placements": bad})
    assert g.place == {} and reqs == []
    # 그 클라가 청하지 않은 해시의 조각 · base64 가 아닌 조각
    assert not g.on_msg({"t": "img-data", "hash": H64, "off": 0, "total": 9, "data": "AAAA"})
    g.on_msg({"t": "img-place", "pane": 1,
              "placements": [{"hash": H64, "row": 0, "col": 0, "cols": 1, "rows": 1}]})
    assert not g.on_msg({"t": "img-data", "hash": H64, "off": 0, "total": 9, "data": "\x1b[2J"})
    assert writes == []


def test_eviction_deletes_only_shapes_no_longer_placed():
    g, writes, reqs = _gfx()
    old = clientgfx.MAX_HOST_IDS
    clientgfx.MAX_HOST_IDS = 2
    try:
        hs = [("%x" % (0xA0 + n)) * 32 for n in range(3)]      # 그림 셋 — 재배치(같은 그림)와 가른다
        for h in hs:
            g.blobs[h] = _feed_image(g, h=h)
        for n in range(3):          # 패널 셋에 그림 셋 — 마지막에는 패널 0 의 것만 안 보인다
            g.on_msg({"t": "img-place", "pane": n,
                      "placements": [{"hash": hs[n], "row": 0, "col": 0, "cols": n + 1, "rows": 1}]})
            if n == 1:
                g.on_msg({"t": "img-place", "pane": 0, "placements": []})
        dels = [k for w in writes for k, _ in _apcs(w) if k.get("a") == "d"]
        assert dels == [{"a": "d", "d": "I", "i": str(0x200000), "q": "2"}], dels
        assert len(g.host) == 2
    finally:
        clientgfx.MAX_HOST_IDS = old


# ── 합성: 자르기 · 덮인 칸 ─────────────────────────────────────────────────────────

def _grid(W, H):
    from rich.style import Style
    st = Style()
    return [[(" ", st) for _ in range(W)] for _ in range(H)], st


def _placed(g, pls, pane=1):
    for pl in pls:
        g.host[clientgfx._key(clientgfx._sane_placement(pl))] = 0x0A0B0C
    g.place[pane] = [clientgfx._sane_placement(pl) for pl in pls]


def test_paint_clips_to_the_pane_rect():
    """그림이 패널 왼쪽·위로 잘려 나가면 남은 칸은 그림 안 좌표(줄 1·열 2부터)를 단다."""
    g, _w, _r = _gfx()
    _placed(g, [{"hash": H64, "row": 9, "col": 0, "cols": 6, "rows": 3}])
    cells, _st = _grid(20, 10)
    g.begin_frame()
    # 패널 = (5, 2) 에서 4×4 · top = 10 → 배치 row 9 는 화면 줄 -1(첫 줄은 위로 잘림)
    n = g.paint_pane(cells, 1, (5, 2, 4, 4), 10, 20, 10)
    assert n == 2 * 4, n                          # 줄 2(1·2) × 열 4(0..3 · 4·5 는 패널 밖)
    assert cells[2][5][0] == cell_text(1, 0) and cells[3][8][0] == cell_text(2, 3)
    assert cells[2][9][0] == " " and cells[1][5][0] == " " and cells[4][5][0] == " "
    st = cells[2][5][1]
    assert (st.color.triplet.red, st.color.triplet.green, st.color.triplet.blue) == (0x0A, 0x0B, 0x0C)
    assert cells[2][5][0][0] == PLACEHOLDER and ord(cells[3][8][0][1]) == DIACRITICS[2]
    # 다른 패널 id · 아직 호스트에 없는 모양은 안 그린다
    assert g.paint_pane(cells, 2, (0, 0, 20, 10), 0, 20, 10) == 0
    g.host.clear()
    assert g.paint_pane(cells, 1, (5, 2, 4, 4), 10, 20, 10) == 0


def test_paint_keeps_text_over_a_below_text_image_and_mends_wide_pairs():
    from rich.style import Style
    g, _w, _r = _gfx()
    _placed(g, [{"hash": H64, "row": 0, "col": 0, "cols": 3, "rows": 1, "z": -1}])
    cells, st = _grid(6, 1)
    cells[0][1] = ("a", st)
    g.begin_frame()
    assert g.paint_pane(cells, 1, (0, 0, 6, 1), 0, 6, 1) == 2
    assert cells[0][1][0] == "a"                  # z<0 — 글이 이긴다
    # 넓은 글자의 반쪽을 덮으면 남은 반쪽을 공백으로(격자가 안 밀린다)
    g2, _w, _r = _gfx()
    _placed(g2, [{"hash": H64, "row": 0, "col": 1, "cols": 1, "rows": 1}])
    cells, st = _grid(4, 1)
    cells[0][0] = ("한", Style())
    cells[0][1] = ("", Style())
    g2.begin_frame()
    g2.paint_pane(cells, 1, (0, 0, 4, 1), 0, 4, 1)
    assert cells[0][0][0] == " " and cells[0][1][0] == cell_text(0, 0)


def test_finish_frame_blanks_restyled_and_foreign_placeholders():
    from rich.style import Style
    g, _w, _r = _gfx()
    _placed(g, [{"hash": H64, "row": 0, "col": 0, "cols": 3, "rows": 1}])
    cells, st = _grid(5, 1)
    cells[0][4] = (cell_text(0, 0), Style(color="#010203"))    # 패널 앱이 찍었는데 안 풀린 것
    g.begin_frame()
    g.paint_pane(cells, 1, (0, 0, 5, 1), 0, 5, 1)
    ch, s = cells[0][1]
    cells[0][1] = (ch, s + Style(reverse=True))                  # 선택 반전 같은 뒤 층
    assert g.finish_frame(cells) == 2
    assert [c[0] for c in cells[0]] == [cell_text(0, 0), " ", cell_text(0, 2), " ", " "]


# ── 끝까지: 실 서버 + 실 클라 앱 ─────────────────────────────────────────────────────

def _G(keys, payload=b""):
    return b"\x1b_G" + keys + b";" + base64.b64encode(payload) + b"\x1b\\"


def _png(w=20, h=40):
    import struct
    import zlib

    def ch(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    rows = b"".join(b"\x00" + b"\x00\x00\xff\xff" * w for _ in range(h))
    return (b"\x89PNG\r\n\x1a\n" + ch(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
            + ch(b"IDAT", zlib.compress(rows)) + ch(b"IEND", b""))


async def _with_gfx_app(body, force):
    from rich.console import ColorSystem

    from harness import make_app, server_only, teardown
    old = os.environ.get(clientgfx.ENV_FORCE)
    os.environ[clientgfx.ENV_FORCE] = force
    srv, task, sock = await server_only()
    try:
        app = make_app(sock)
    finally:
        if old is None:
            os.environ.pop(clientgfx.ENV_FORCE, None)
        else:
            os.environ[clientgfx.ENV_FORCE] = old
    try:
        async with app.run_test(size=(100, 30)) as pilot:
            assert await wait_until(pilot, lambda: (app.layout or {}).get("panes"), timeout=8.0), \
                "첫 레이아웃이 안 왔다"
            app.console._color_system = ColorSystem.TRUECOLOR    # 헤드리스 기본은 256 이다
            writes = []
            drv = app._driver
            orig = drv.write

            def capture(data):
                writes.append(data)
                return orig(data)
            drv.write = capture
            await body(app, pilot, srv, writes)
    finally:
        await teardown(srv, task, sock)


def _server_pane(srv, app):
    pid = app.layout.get("active")
    for sess in srv.sessions.values():
        for p in sess.active_window.panes():
            if p.id == pid:
                return p
    raise AssertionError("활성 패널을 서버에서 못 찾았다")


def _terminal_bytes(app):
    return app.screen._compositor.render_update(full=True).render_segments(app.console)


async def test_e2e_image_reaches_the_terminal_bytes():
    """패널 앱의 kitty 그림 → 서버 → TUI → 호스트로 나갈 바이트: APC 한 벌 + 제자리 플레이스홀더."""
    async def body(app, pilot, srv, writes):
        assert app.host_gfx is not None and "img" in app._hello_msg()["caps"]
        pane = _server_pane(srv, app)
        pane.feed(b"\x1b7\x1b[2;3H" + _G(b"a=T,f=100,i=5,c=7,r=3,C=1", _png()) + b"\x1b8")
        ok = await wait_until(pilot, lambda: app.host_gfx.host, timeout=8.0)
        assert ok, "호스트에 그림을 안 보냈다"
        apcs = [k for w in writes for k, _ in _apcs(w)]
        assert len(apcs) == 1 and apcs[0]["U"] == "1" and apcs[0]["q"] == "2", apcs
        assert (apcs[0]["c"], apcs[0]["r"]) == ("7", "3")
        hid = int(apcs[0]["i"])
        rect = [p for p in app.layout["panes"] if p["id"] == pane.id][0]
        ok = await wait_until(pilot, lambda: app.view._cells[rect["y"] + 1][rect["x"] + 2][0]
                              == cell_text(0, 0), timeout=5.0)
        assert ok, app.view._cells[rect["y"] + 1][rect["x"]:rect["x"] + 12]
        assert app.view._cells[rect["y"] + 3][rect["x"] + 8][0] == cell_text(2, 6)
        out = _terminal_bytes(app)
        sgr = "\x1b[38;2;%d;%d;%dm" % ((hid >> 16) & 255, (hid >> 8) & 255, hid & 255)
        assert sgr + cell_text(0, 0) + cell_text(0, 1) in out, repr(out[:400])
        assert out.count(PLACEHOLDER) == 7 * 3, out.count(PLACEHOLDER)

    await _with_gfx_app(body, "kitty")


async def test_e2e_modal_backdrop_hides_the_image():
    """모달 뒤 어둡게(전경색이 바뀐다 = 다른 그림 id)가 칠한 칸에 플레이스홀더가 남으면 안 된다."""
    from pytmuxlib.clientscreens import ChooseBufferScreen

    async def body(app, pilot, srv, writes):
        pane = _server_pane(srv, app)
        pane.feed(b"\x1b7\x1b[2;3H" + _G(b"a=T,f=100,i=5,c=7,r=3,C=1", _png()) + b"\x1b8")
        assert await wait_until(pilot, lambda: any(PLACEHOLDER in c[0] for row in app.view._cells
                                                   for c in row), timeout=8.0)
        app.push_screen(ChooseBufferScreen([{"i": 0, "preview": "x"}]))
        assert await wait_until(pilot, lambda: not any(c[0][:1] == PLACEHOLDER
                                                       for row in app.view._cells for c in row),
                                timeout=5.0), "모달 뒤에 플레이스홀더가 남았다"
        app.pop_screen()
        assert await wait_until(pilot, lambda: len(app.screen_stack) == 1, timeout=5.0)
        app._composite()
        assert any(c[0][:1] == PLACEHOLDER for row in app.view._cells for c in row), "닫으면 돌아온다"

    await _with_gfx_app(body, "kitty")


async def test_e2e_host_without_graphics_is_unchanged():
    """대조군: 호스트가 모르면 `img` 를 안 싣고, 서버는 그림 프레임을 안 보내고, 호스트로 APC 도
    플레이스홀더도 안 나간다."""
    async def body(app, pilot, srv, writes):
        assert app.host_gfx is None and "img" not in app._hello_msg()["caps"]
        pane = _server_pane(srv, app)
        # 부정 단언 앞의 양성 동기점: 그림 뒤에 표지 글을 실어, 그 글이 클라 화면에 오면 같은 흘림의
        # 그림 프레임(있었다면)도 이미 왔다(고정 대기 대신 · test_wait_convention).
        pane.feed(b"\x1b7\x1b[2;3H" + _G(b"a=T,f=100,i=5,c=7,r=3,C=1", _png()) + b"\x1b8gfx892sync")
        assert await wait_until(pilot, lambda: any(
            "gfx892sync" in "".join(s[0] for s in row)
            for row in (app.pane_content.get(pane.id) or ((),))[0]), timeout=8.0), "표지 글이 안 왔다"
        app._composite()
        assert not any("img" in getattr(c, "caps", ()) for c in srv.clients)
        assert not any("\x1b_G" in w for w in writes)
        assert PLACEHOLDER not in _terminal_bytes(app)

    await _with_gfx_app(body, "off")


async def test_e2e_256_colour_console_places_nothing():
    """콘솔이 24비트가 아니면 전경색(그림 id)이 근사로 내려가 엉뚱한 그림을 가리킨다 — 칸을 안 낸다."""
    from rich.console import ColorSystem

    async def body(app, pilot, srv, writes):
        pane = _server_pane(srv, app)
        pane.feed(b"\x1b7\x1b[2;3H" + _G(b"a=T,f=100,i=5,c=7,r=3,C=1", _png()) + b"\x1b8")
        assert await wait_until(pilot, lambda: app.host_gfx.host, timeout=8.0)
        app.console._color_system = ColorSystem.EIGHT_BIT
        app._composite()
        assert not any(c[0][:1] == PLACEHOLDER for row in app.view._cells for c in row)

    await _with_gfx_app(body, "kitty")
