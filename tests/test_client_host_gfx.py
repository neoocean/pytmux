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
전체 상자 + 칸 부호(kitty 가 가상 배치의 자르기를 무시한다 · 트래커 pytmux-892 코멘트 251161) — 실측 반증:
  · `geometry` 가 서버 `box` 를 무시하면 → *_placeholder_row_bands_* · test_e2e_panel_placeholders_*
  · 칸 부호에서 상자 안 오프셋을 빼면 → *_cropped_slice_* · *_left_clipped_* · *_row_bands_* · e2e 띠
  · 호스트 키에 자르기(src)를 다시 넣으면 → *_shape_changes_inside_the_box_* 외 넷
  · 호스트 배치를 조각 크기(cols×rows)로 세우면 → *_cropped_slice_* · *_left_clipped_* · 띠 둘
  · `finish_frame` 이 배경만 바뀐 칸도 지우면 → test_e2e_block_start_band_keeps_the_image_row 외 하나
  · 서버 `wire_placeholders` 가 `box` 를 안 실으면 · 띠 자리에서 여백 칸을 안 빼면 → e2e 띠 + test_kitty_placeholder
"""
import asyncio
import base64
import os
import re

import harness  # noqa: F401  (러너 위생 · 경로 설정)
from harness import hush_pane, wait_until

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
    seq = clientgfx.transmit_seq(0x123456, {"fmt": 32, "w": 64, "h": 40}, data, 7, 3)
    parts = _apcs(seq)
    assert len(parts) == 4, len(parts)
    first = parts[0][0]
    assert first["a"] == "T" and first["U"] == "1" and first["i"] == str(0x123456)
    assert first["q"] == "2", "답을 막지 않으면 호스트의 OK 가 Textual 입력으로 샌다"
    assert (first["f"], first["s"], first["v"], first["c"], first["r"]) == ("32", "64", "40", "7", "3")
    assert "x" not in first and "w" not in first     # 자르기 없음 = 그림 전체
    assert [p[0].get("m") for p in parts] == ["1", "1", "1", "0"]
    assert base64.b64decode("".join(p[1] for p in parts)) == data
    # PNG 는 s/v 가 없다 · 한 조각이면 m 을 안 싣는다
    k = _apcs(clientgfx.transmit_seq(9, {"fmt": 100, "w": 64, "h": 40}, b"x", 2, 2))[0][0]
    assert "s" not in k and "m" not in k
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
    """전체 상자가 바뀌면(패널 앱이 같은 그림을 다른 c×r 로 다시 놓음) 바이트를 다시 안 보낸다 — 같은
    호스트 id 의 배치만 갈아 끼운다(사용자 결정 2026-12-12). 칠하는 칸의 전경색(= id)도 그대로다."""
    g, writes, reqs = _gfx()
    data = _feed_image(g)
    pl = {"hash": H64, "row": 0, "col": 0, "cols": 2, "rows": 1, "z": 0, "src": [0, 0, 20, 40]}
    g.on_msg({"t": "img-place", "pane": 1, "placements": [pl]})
    g.on_msg({"t": "img-data", "hash": H64, "off": 0, "total": len(data),
              "data": base64.b64encode(data).decode()})
    assert len(writes) == 1
    g.blobs.clear()                 # 로컬에서 바이트를 버렸어도 재배치는 된다(호스트가 쥐고 있다)
    g.on_msg({"t": "img-place", "pane": 1, "placements": [dict(pl, cols=4, rows=2)]})
    assert reqs == [H64], "재배치하려고 바이트를 다시 청했다"
    assert len(writes) == 2
    seq = _apcs(writes[1])
    assert [k for k, _ in seq] == [
        {"a": "d", "d": "i", "i": str(0x200000), "q": "2"},
        {"a": "p", "U": "1", "i": str(0x200000), "q": "2", "c": "4", "r": "2"}], seq
    assert all(not payload for _, payload in seq), "재배치에 바이트가 실렸다"
    assert dict(g.host) == {(H64, 4, 2): 0x200000}
    # 호출부: 칠하기가 새 모양을 같은 id 로 놓는다
    cells, _ = _grid(10, 4)
    assert g.paint_pane(cells, 1, (0, 0, 10, 4), 0, 10, 4) == 8
    fg = cells[1][3][1].color.triplet
    assert (fg.red, fg.green, fg.blue) == (0x20, 0x00, 0x00) and cells[1][3][0] == cell_text(1, 3)


# ── 자르기 = 전체 상자 + 칸 부호(kitty 는 가상 배치의 x,y,w,h 를 무시한다 · 코멘트 251161) ───────────

def _loaded(g, h=H64, w=60, hh=40, data=b"\x89PNG-fake"):
    """메타 + 바이트가 이미 있는 그림(요청 없이 바로 호스트로 간다)."""
    _feed_image(g, h=h, data=data, w=w, hh=hh)
    g.blobs[h] = data
    return data


def _keys_of(writes):
    return [k for w in writes for k, _ in _apcs(w)]


def test_cropped_slice_places_the_full_box_and_offsets_the_diacritics():
    """60×40 그림의 (20,10)-(60,40) 조각을 4×3 칸에 — 전체 상자는 6×4 칸이고 조각은 그 안 (줄 1, 열 2)부터다.
    APC 에는 자르기 키가 없고, 칸은 전체 상자 기준 (줄, 열) 부호를 단다(세로·가로·둘 다)."""
    g, writes, _r = _gfx()
    _loaded(g)
    both = {"hash": H64, "row": 0, "col": 0, "cols": 4, "rows": 3, "src": [20, 10, 40, 30]}
    g.on_msg({"t": "img-place", "pane": 1, "placements": [both]})
    [k] = _keys_of(writes)
    assert (k["a"], k["c"], k["r"]) == ("T", "6", "4"), k
    assert not {"x", "y", "w", "h"} & set(k), "가상 배치에 자르기를 실었다(호스트가 무시한다)"
    cells, _ = _grid(8, 4)
    g.begin_frame()
    assert g.paint_pane(cells, 1, (0, 0, 8, 4), 0, 8, 4) == 12
    assert cells[0][0][0] == cell_text(1, 2) and cells[2][3][0] == cell_text(3, 5)
    # 세로만 잘림(위 20px = 반) · 가로만 잘림(왼쪽 30px = 반) — 같은 그림 · 같은 전체 상자라야 한다
    g2, w2, _r = _gfx()
    _loaded(g2)
    g2.on_msg({"t": "img-place", "pane": 1, "placements": [
        {"hash": H64, "row": 0, "col": 0, "cols": 6, "rows": 2, "src": [0, 20, 60, 20]},
        {"hash": H64, "row": 5, "col": 0, "cols": 3, "rows": 4, "src": [30, 0, 30, 40]}]})
    assert [(k["c"], k["r"]) for k in _keys_of(w2)] == [("6", "4")], "조각 둘이 호스트 배치를 따로 만들었다"
    cells, _ = _grid(8, 9)
    g2.begin_frame()
    g2.paint_pane(cells, 1, (0, 0, 8, 9), 0, 8, 9)
    assert cells[0][0][0] == cell_text(2, 0) and cells[1][5][0] == cell_text(3, 5)
    assert cells[5][0][0] == cell_text(0, 3) and cells[8][2][0] == cell_text(3, 5)


def test_shape_changes_inside_the_box_send_nothing():
    """같은 그림이 잘림만 바뀌면(패널 경계 · 스크롤 · 다른 조각) 전체 상자가 같아 새 배치도 새 바이트도 없다."""
    g, writes, reqs = _gfx()
    _loaded(g)
    full = {"hash": H64, "row": 0, "col": 0, "cols": 6, "rows": 4, "src": [0, 0, 60, 40]}
    g.on_msg({"t": "img-place", "pane": 1, "placements": [full]})
    assert len(writes) == 1
    for pls in ([dict(full, row=-2)],                                         # 스크롤
                [{"hash": H64, "row": 0, "col": 0, "cols": 4, "rows": 3, "src": [20, 10, 40, 30]}],
                [dict(full, src=[0, 0, 0, 0])]):                              # 0 = 끝까지
        g.on_msg({"t": "img-place", "pane": 1, "placements": pls})
    assert len(writes) == 1 and reqs == [], _keys_of(writes)
    assert list(g.host) == [(H64, 6, 4)]


def test_placeholder_row_bands_share_one_placement_and_one_transmit():
    """패널 앱이 플레이스홀더를 직접 쓰면 서버는 줄마다 띠를 보낸다(``box`` = 가상 배치 상자 + 띠 자리).
    띠 10개 = 호스트 배치 하나 · 바이트 한 벌 · 칸은 상자 기준 (줄, 열)."""
    g, writes, reqs = _gfx()
    data = _feed_image(g, w=600, hh=200)
    bands = [{"hash": H64, "row": 3 + r, "col": 5, "cols": 61, "rows": 1, "z": 0,
              "src": [0, 20 * r, 600, 20], "box": [75, 10, r, 7]} for r in range(10)]
    g.on_msg({"t": "img-place", "pane": 1, "placements": bands})
    assert reqs == [H64], reqs
    g.on_msg({"t": "img-data", "hash": H64, "off": 0, "total": len(data),
              "data": base64.b64encode(data).decode()})
    ks = _keys_of(writes)
    assert [(k["a"], k["c"], k["r"]) for k in ks] == [("T", "75", "10")], ks
    cells, _ = _grid(70, 14)
    g.begin_frame()
    assert g.paint_pane(cells, 1, (0, 0, 70, 14), 0, 70, 14) == 61 * 10
    assert cells[3][5][0] == cell_text(0, 7) and cells[12][65][0] == cell_text(9, 67)
    # 띠 하나만 다시 놓여도(줄 수가 준 화면) 같은 배치다
    g.on_msg({"t": "img-place", "pane": 1, "placements": bands[4:6]})
    assert len(writes) == 1
    # 틀린 box(상자 밖 자리)는 버리고 src 비례로 되돌아간다 — 그래도 표에 든다
    bad = dict(bands[0], box=[75, 10, 10, 0])
    assert clientgfx._sane_placement(bad)["box"] == (75, 10, 10, 0)
    assert clientgfx.geometry(clientgfx._sane_placement(bad), {"w": 600, "h": 200}) == (61, 10, 0, 0)
    assert clientgfx._sane_placement(dict(bad, box=[75, 10, -1, 0]))["box"] is None


def test_left_clipped_placement_keeps_its_column_offset():
    """상대 배치가 왼쪽 밖으로 나가 서버가 왼쪽을 잘라 0열에 세운 것(``kittygfx._clip_left``) — 칸은 전체
    상자의 열 3부터다(찌그러진 그림 전체가 아니라)."""
    from pytmuxlib.kittygfx import _clip_left
    g, writes, _r = _gfx()
    _loaded(g, w=100, hh=40)
    e = _clip_left({"hash": H64, "row": 0, "col": -3, "cols": 10, "rows": 2, "z": 0, "x": 0, "y": 0,
                    "src": [0, 0, 100, 40]})
    assert (e["col"], e["cols"], e["src"]) == (0, 7, [30, 0, 70, 40])
    g.on_msg({"t": "img-place", "pane": 1, "placements": [e]})
    [k] = _keys_of(writes)
    assert (k["c"], k["r"]) == ("10", "2") and "x" not in k
    cells, _ = _grid(12, 2)
    g.begin_frame()
    assert g.paint_pane(cells, 1, (0, 0, 12, 2), 0, 12, 2) == 14
    assert cells[0][0][0] == cell_text(0, 3) and cells[1][6][0] == cell_text(1, 9)


def test_box_beyond_the_diacritics_table_is_not_drawn():
    """아주 작은 조각을 크게 놓아 전체 상자가 부호 표(297)를 넘으면 안 낸다(찌그린 그림 대신 빈칸)."""
    g, writes, reqs = _gfx()
    _loaded(g, w=4000, hh=40)
    g.on_msg({"t": "img-place", "pane": 1, "placements": [
        {"hash": H64, "row": 0, "col": 0, "cols": 10, "rows": 1, "src": [0, 0, 100, 40]}]})
    assert writes == [] and reqs == []
    cells, _ = _grid(12, 1)
    assert g.paint_pane(cells, 1, (0, 0, 12, 1), 0, 12, 1) == 0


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
    g.meta.setdefault(H64, {"fmt": 100, "w": 20, "h": 40, "size": 1})
    g.place[pane] = [clientgfx._sane_placement(pl) for pl in pls]
    for pl in g.place[pane]:
        g.host[g._key(pl)] = 0x0A0B0C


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
    ch, s = cells[0][2]
    cells[0][2] = (ch, s + Style(bgcolor="#203040"))             # 배경만 바뀐 칸(blocks 시작 띠)
    assert g.finish_frame(cells) == 2
    assert [c[0] for c in cells[0]] == [cell_text(0, 0), " ", cell_text(0, 2), " ", " "]
    # 전경색(= 그림 id)이 바뀐 칸 · 다른 부호를 단 칸은 배경이 같아도 지운다
    g.begin_frame()
    cells, st = _grid(5, 1)
    g.paint_pane(cells, 1, (0, 0, 5, 1), 0, 5, 1)
    cells[0][0] = (cells[0][0][0], Style(color="#0a0b0d"))
    cells[0][1] = (cell_text(0, 2), cells[0][1][1])
    assert g.finish_frame(cells) == 2 and cells[0][2][0] == cell_text(0, 2)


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
            _hush_shell(srv, app)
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


def _hush_shell(srv, app):
    """활성 패널에 붙은 **진짜 셸의 입을 막는다** — 본문이 그림을 심기 전에(pytmux-1048 과 같은 부류).

    이 모듈의 끝까지 편은 전부 «심어서 재는» 시험이다: `pane.feed(...)` 로 kitty 그림을 **직접**
    먹이고 「서버 → TUI → 호스트로 나갈 바이트」만 잰다. 그런데 그 패널에는 진짜 PTY(= `$SHELL`)가
    붙어 있고, 그림을 낸 «앱» 이 없으므로 **서버의 kitty 답(`ESC _ G i=5;OK ESC \\`)을 셸이 받는다**
    (`a=T` 는 조용히 하라는 `q=` 가 없으면 답한다 — 프로토콜대로다. 진짜 단말에서도 답을 안 읽고
    끝난 앱의 답은 프롬프트에 떨어진다). zsh 는 그것을 **키 입력**으로 읽는다: `ESC _` 는 emacs
    키맵의 `insert-last-word` 라 **히스토리 마지막 낱말**을 줄에 꽂고, 나머지(`Gi=5;OK`)를 그 뒤에
    친다. 패널이 받은 바이트(macOS · zsh · 2026-12-24 실측 · 프롬프트 29칸 · 패널 100칸):
        0.001  feed  ESC7 ESC[2;3H ESC_Ga=T,f=100,i=5,c=7,r=3,C=1;<PNG> ESC\\ ESC8   ← 시험이 심었다
        0.002  pty ← ESC_Gi=5;OK ESC\\                                             ← 서버의 답
        0.004  zsh → /private/tmp/…/tests/fixtures/claude/banner_mascot.ansi ESC[K \\r iGi=5;OK BEL
    히스토리의 그 낱말(70자)은 **앞서 돈 다른 모듈**이 진짜 셸에 친 명령이다(`test_client_color_depth`
    의 `cat <픽스처>` — 하니스가 `ZDOTDIR` 를 프로세스당 임시 디렉터리 하나로 돌려 두므로 그 안의
    `.zsh_history` 를 한 런의 모든 셸이 함께 쓴다). 낱말이 길어 줄이 다음 행으로 넘치면 **그림의
    첫 행에 글자와 커서가 앉는다** — 커서가 앉은 그림 칸은 스타일이 바뀌어 공백이 되고(`finish_frame`
    — 옳은 동작이다) 「그림이 안 섰다」·「플레이스홀더 20개」로 떨어졌다. 어느 칸에 앉는지는 프롬프트
    길이(= 작업 폴더 이름)가 정한다.
    ⇒ 부하 탓이 아니었다. 히스토리가 빈 격리 실행에서는 `ESC _` 가 벨만 울리고 에코가 0행에서
    끝나 늘 초록이었고, 전체 스위트에서는 앞 모듈이 히스토리를 채운 뒤라 붉었다. 두 모듈만 이어
    돌려도 난다(`tests/run.py test_client_color_depth test_client_host_gfx` — 6회 중 3회. 단언이
    에코보다 먼저 끝나면 통과하는 경합이라 매번은 아니다. 심은 뒤 1.5초를 기다리게 한 판은 3회 중
    3회 떨어지고, 리더를 막으면 같은 판이 3회 중 3회 통과한다).

    리더를 끊으면 셸이 답을 받아 무엇을 에코하든 화면에 못 닿는다(`harness.hush_pane` 머리말).
    패널은 클라가 붙을 때 생기므로 「생긴 직후」에 막을 수는 없다 — 첫 레이아웃 뒤, 본문이 심기
    전에 막는다. 그 전에 닿을 수 있는 것은 셸의 첫 프롬프트(0행)뿐이고 이 모듈은 0행을 안 잰다.
    ⛔ `q=2` 를 실어 답을 없애는 식으로 고치지 않는다 — 그러면 시험이 재는 입력(앱이 답을
    받는 평범한 `a=T`)이 바뀐다. ⛔ 셸을 죽이지도 않는다 — 답은 여전히 pty 로 나간다(서버가
    답한다는 사실은 그대로이고, 그 답이 «화면으로 되돌아오는 길» 만 끊는다).
    """
    hush_pane(_server_pane(srv, app))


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


async def test_e2e_panel_placeholders_become_one_full_box_placement():
    """패널 앱이 유니코드 플레이스홀더를 직접 쓴다(가상 배치 7×3) → 서버가 줄마다 띠를 보내도 TUI 는
    호스트에 **그 상자 그대로** 배치 하나(c=7,r=3 · 자르기 없음)를 바이트 한 벌로 세우고, 칸은 상자 기준
    (줄, 열) 부호를 단다(맥 kitty 실측: 띠마다 그림 전체가 한 줄 높이로 쪼그라들던 결함 · 코멘트 251161)."""
    async def body(app, pilot, srv, writes):
        pane = _server_pane(srv, app)   # 셸의 입은 `_with_gfx_app` 이 이미 막았다(`_hush_shell`)
        ph = "".join("\x1b[%d;3H" % (2 + r) + "".join(cell_text(r, c) for c in range(7))
                     for r in range(3))
        pane.feed(_G(b"a=T,f=100,i=5,U=1,c=7,r=3,q=2", _png())
                  + ("\x1b7\x1b[38;2;0;0;5m" + ph + "\x1b[m\x1b8").encode())
        assert await wait_until(pilot, lambda: app.host_gfx.host, timeout=8.0), "호스트에 안 보냈다"
        rect = [p for p in app.layout["panes"] if p["id"] == pane.id][0]
        # 20×40 그림을 70×60px 상자에 맞추면 가운데 3칸(열 2..4)이 그림이다 — 서버가 띠 셋을 보낸다
        placed = app.host_gfx.place.get(pane.id) or []
        assert len(placed) == 3 and all(p["box"][:2] == (7, 3) for p in placed), placed
        ok = await wait_until(pilot, lambda: app.view._cells[rect["y"] + 3][rect["x"] + 6][0]
                              == cell_text(2, 4), timeout=5.0)
        assert ok, app.view._cells[rect["y"] + 3][rect["x"]:rect["x"] + 10]
        assert app.view._cells[rect["y"] + 1][rect["x"] + 4][0] == cell_text(0, 2)
        apcs = [k for w in writes for k, _ in _apcs(w)]
        assert [(k["a"], k["c"], k["r"]) for k in apcs] == [("T", "7", "3")], apcs
        assert not {"x", "y", "w", "h"} & set(apcs[0])
        assert _terminal_bytes(app).count(PLACEHOLDER) == 3 * 3

    await _with_gfx_app(body, "kitty")


async def test_e2e_block_start_band_keeps_the_image_row():
    """blocks 의 시작 띠는 그 줄 칸에 배경만 얹는다(``style + tint``) — 그림 id(전경색)가 그대로라 그 줄의
    그림 칸이 남아야 한다(맥 kitty 실측: 한 줄이 빠졌다 · 코멘트 251161)."""
    async def body(app, pilot, srv, writes):
        pane = _server_pane(srv, app)
        pane.feed(b"\x1b7\x1b[2;3H" + _G(b"a=T,f=100,i=5,c=7,r=3,C=1", _png()) + b"\x1b8")
        rect = [p for p in app.layout["panes"] if p["id"] == pane.id][0]
        at = (rect["y"] + 1, rect["x"] + 2)
        assert await wait_until(pilot, lambda: app.view._cells[at[0]][at[1]][0] == cell_text(0, 0),
                                timeout=8.0), "그림이 안 섰다"
        app.pane_blocks[pane.id] = [{"start": app.pane_top[pane.id] + 1}]
        app._composite()
        assert app._block_bands, "시작 띠가 안 그려졌다(시험 전제)"
        ch, st = app.view._cells[at[0]][at[1]]
        assert st.bgcolor is not None, "띠가 그 칸에 배경을 안 얹었다(시험 전제)"
        assert ch == cell_text(0, 0), "배경만 바뀐 그림 칸을 지웠다"
        assert app.view._cells[at[0]][at[1] + 6][0] == cell_text(0, 6)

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
