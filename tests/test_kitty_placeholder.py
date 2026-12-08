"""kitty 유니코드 플레이스홀더(``U=1`` · ``U+10EEEE``) · sixel 덮어쓰기 해제 · 역스크롤 배치 이동
(pytmux-793 후속).

관문: ① ``U=1`` 은 가상 배치만 만든다(화면 자리·커서 이동 없음) ② 앱이 찍은 플레이스홀더 셀이
**기존 와이어**의 보통 배치(한 줄짜리 · ``src`` = 그 칸들의 그림 조각)로 나간다 — 줄/열 분음 부호 ·
왼쪽 잇기 · 전경색(24비트·256색) = 그림 id · 셋째 분음 부호 = 최상위 바이트 · 밑줄색 = 배치 id ·
맞춤(종횡비·가운데) ③ 스크롤·스크롤백·접힘·영속이 글과 함께 맞는다 ④ 분음 부호 표가 규칙을 지킨다
⑤ sixel 은 글·지우기가 덮으면 지워지고(kitty 는 그대로) ⑥ RI·SD 는 배치를 함께 내린다.

뮤테이션 반증(실측 · 보고에 기록): ``_place`` 의 ``U`` 갈래 제거 · ``gfx_wire`` 의 플레이스홀더 합치기
제거 · ``_fold_img_wire`` 의 플레이스홀더 합치기 제거 · ``_on_sixel`` 의 훅 꽂기 제거 · 지우기 훅 제거 ·
``on_scroll_down`` 꽂기 제거 · 엔진 ``scroll_down`` 의 영역 밖 버리기 제거.
"""
import base64
import json
import struct
import unicodedata
import zlib

import harness  # noqa: F401 (경로 설정)
from pytmuxlib import kittygfx
from pytmuxlib import kittyplaceholder as kp
from pytmuxlib.kittygfx import ByteBudget, Ctx, ImageEngine
from pytmuxlib.model import Pane

PH = kp.PLACEHOLDER
D = [chr(c) for c in kp.DIACRITICS]


# ── 재료 ────────────────────────────────────────────────────────────────────
def _png(w=40, h=40):
    def ch(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    rows = b"".join(b"\x00" + b"\x00\x00\xff\xff" * w for _ in range(h))
    return (b"\x89PNG\r\n\x1a\n" + ch(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
            + ch(b"IDAT", zlib.compress(rows)) + ch(b"IEND", b""))


class _Pty:
    def __init__(self):
        self.out = b""

    def write(self, b):
        self.out += b

    def set_winsize(self, rows, cols, pixels=None):
        pass


def _pane(rows=10, cols=40, history=None, display=True):
    p = Pane(-1, -1, cols, rows, history_limit=history)
    p.pty = _Pty()
    p.gfx_display_ok = lambda: display
    return p


def G(keys: bytes, payload: bytes = b"") -> bytes:
    return b"\x1b_G" + keys + b";" + base64.b64encode(payload) + b"\x1b\\"


def cells(row: int, cols: int, full=True, msb=None) -> str:
    """한 줄의 플레이스홀더 — ``full`` 이면 칸마다 줄·열(·최상위) 분음 부호, 아니면 첫 칸만 줄."""
    out = []
    for c in range(cols):
        if full or c == 0:
            out.append(PH + D[row] + (D[c] if full else "") + (D[msb] if msb is not None else ""))
        else:
            out.append(PH)
    return "".join(out)


def wire(p):
    p.render(True)
    return p.gfx_wire()


def _put_virtual(p, keys=b"a=T,f=100,i=42,U=1,c=4,r=2,q=2", png=None):
    p.feed(G(keys, png or _png()))


# ── ④ 분음 부호 표 ──────────────────────────────────────────────────────────

def test_diacritics_table_has_kittys_size_and_ends():
    assert len(kp.DIACRITICS) == 297 and len(set(kp.DIACRITICS)) == 297
    assert kp.DIACRITICS[:6] == (0x0305, 0x030D, 0x030E, 0x0310, 0x0312, 0x033D)
    assert kp.DIACRITICS[-1] == 0x1D244 and list(kp.DIACRITICS) == sorted(kp.DIACRITICS)


def test_diacritics_table_obeys_the_derivation_rule():
    """머리말의 규칙(Mn · 결합 클래스 230 · 분해 없음 · 남의 정준 분해에 안 쓰임) — 그래서 NFC 가
    순서를 안 바꾸고 합치지도 않는다(격자의 ``_attach_to_base`` 가 NFC 로 얹는다)."""
    used = set()
    for c in range(0x110000):
        d = unicodedata.decomposition(chr(c))
        if d and not d.startswith("<"):
            used.update(int(x, 16) for x in d.split())
    for c in kp.DIACRITICS:
        ch = chr(c)
        assert unicodedata.category(ch) == "Mn" and unicodedata.combining(ch) == 230, hex(c)
        assert unicodedata.decomposition(ch) == "" and c not in used, hex(c)
    s = PH + D[296] + D[5] + D[0]
    assert unicodedata.normalize("NFC", s) == s


def test_parse_cell_and_color_ids():
    assert kp.parse_cell("x") is None
    assert kp.parse_cell(PH) == (None, None, None)
    assert kp.parse_cell(PH + D[3] + D[7] + D[2]) == (3, 7, 2)
    assert kp.parse_cell(PH + D[3] + "é") == (3, None, None), "분음 부호가 아닌 글자에서 멈춘다"
    assert kp.color_ids("default") == ()
    assert kp.color_ids("00002a") == (42,)
    assert kp.color_ids("000000") == (0, 16), "팔레트 번호(38;5;16)가 뒤 후보"
    assert kp.color_ids("red") == (1,) and kp.color_ids("brightred") == (9,)


# ── ① 가상 배치 ─────────────────────────────────────────────────────────────

def test_U1_makes_only_a_virtual_placement_and_keeps_the_cursor():
    p = _pane()
    p.feed(b"ab")
    _put_virtual(p, b"a=T,f=100,i=42,U=1,c=4,r=2")
    eng = p.gfx
    assert eng.placements() == [] and p.screen.cursor.x == 2
    assert eng.layer(False).virtual[(42, 0)].cols == 4
    assert wire(p) == [], "플레이스홀더를 안 찍었으면 아무것도 안 그린다"


def test_U1_without_a_drawing_client_is_ENOTSUP_but_stored():
    r = []
    eng = ImageEngine(reply=r.append, budget=ByteBudget())
    eng.handle("a=T,f=100,i=5,U=1;" + base64.b64encode(_png()).decode(), Ctx())
    assert r == ["\x1b_Gi=5;ENOTSUP:no graphics capable client\x1b\\"]
    assert (5, 0) in eng.layer(False).virtual


def test_virtual_box_fills_missing_side_from_aspect():
    assert kp.box_size(0, 0, 40, 40, (10, 20)) == (4, 2)
    assert kp.box_size(8, 0, 40, 40, (10, 20)) == (8, 4)
    assert kp.box_size(0, 3, 40, 40, (10, 20)) == (6, 3)
    assert kp.box_size(5, 7, 40, 40, (10, 20)) == (5, 7)


# ── ② 셀 → 배치 ─────────────────────────────────────────────────────────────

def test_full_diacritics_rows_become_row_tiles_on_the_existing_wire():
    p = _pane()
    _put_virtual(p)
    p.feed(("\x1b[38;5;42m" + cells(0, 4) + "\r\n" + cells(1, 4) + "\x1b[0m").encode())
    w = wire(p)
    img = p.gfx.images()[42]
    assert [(x["row"], x["col"], x["cols"], x["rows"], x["src"]) for x in w] == [
        (0, 0, 4, 1, [0, 0, 40, 20]), (1, 0, 4, 1, [0, 20, 40, 20])]
    assert all(x["hash"] == img.hash and set(x) == {"hash", "row", "col", "cols", "rows", "z",
                                                    "x", "y", "src"} for x in w)


def test_left_inheritance_like_kitten_icat():
    """첫 칸만 줄 분음 부호 · 나머지는 맨 플레이스홀더 → 열이 1씩 는다(왼쪽 잇기)."""
    p = _pane()
    _put_virtual(p)
    p.feed(("\x1b[3;5H\x1b[38;2;0;0;42m" + cells(0, 4, full=False) + "\r\n\x1b[4C"
            + cells(1, 4, full=False) + "\x1b[m").encode())
    w = wire(p)
    assert [(x["row"], x["col"], x["cols"], x["src"]) for x in w] == [
        (2, 4, 4, [0, 0, 40, 20]), (3, 4, 4, [0, 20, 40, 20])]


def test_partial_row_maps_only_its_columns():
    p = _pane()
    _put_virtual(p)
    p.feed(("\x1b[38;5;42m" + PH + D[1] + D[2] + PH).encode())   # 줄 1 · 열 2·3
    [x] = wire(p)
    assert (x["col"], x["cols"], x["src"]) == (0, 2, [20, 20, 20, 20])


def test_cells_outside_the_box_or_unknown_image_draw_nothing():
    p = _pane()
    _put_virtual(p)
    p.feed(("\x1b[38;5;42m" + PH + D[5] + D[0] + "\x1b[38;5;43m" + PH + D[0] + D[0]
            + "\x1b[39m" + PH + D[0] + D[0]).encode())
    assert wire(p) == []


def test_msb_diacritic_and_24bit_color_build_large_ids():
    p = _pane()
    iid = (3 << 24) | 0x0A0B0C
    _put_virtual(p, b"a=T,f=100,i=%d,U=1,c=2,r=1,q=2" % iid)
    p.feed(("\x1b[38;2;10;11;12m" + cells(0, 2, msb=3) + "\x1b[m").encode())
    [x] = wire(p)
    assert x["hash"] == p.gfx.images()[iid].hash and x["cols"] == 2
    p.feed(("\r\n\x1b[38;2;10;11;12m" + cells(0, 2)).encode())      # 최상위 바이트 없음 = 다른 id
    assert len(wire(p)) == 1


def test_256_color_index_that_aliases_another_rgb():
    """``38;5;16`` 은 격자에 ``000000`` 으로 담긴다 — id 0 은 없으므로 팔레트 번호 16 으로 찾는다."""
    p = _pane()
    _put_virtual(p, b"a=T,f=100,i=16,U=1,c=2,r=1,q=2")
    p.feed(("\x1b[38;5;16m" + cells(0, 2) + "\x1b[m").encode())
    [x] = wire(p)
    assert x["hash"] == p.gfx.images()[16].hash


def test_underline_color_selects_the_placement_id():
    p = _pane()
    _put_virtual(p, b"a=t,f=100,i=7,q=2")
    p.feed(G(b"a=p,i=7,U=1,p=1,c=2,r=1,q=2") + G(b"a=p,i=7,U=1,p=2,c=4,r=2,q=2"))
    p.feed(("\x1b[38;5;7;58;5;1m" + cells(0, 2) + "\x1b[m").encode())
    [x] = wire(p)
    assert x["src"] == [0, 0, 40, 40], "배치 1(2칸 상자) — 그림 전체가 2칸에"
    p.feed(("\r\n\x1b[38;5;7m" + cells(0, 4) + "\x1b[m").encode())
    w = wire(p)
    assert len(w) == 2 and w[1]["cols"] == 4, "밑줄색이 없으면 가장 최근 가상 배치(2)"


def test_fit_keeps_aspect_and_centres_dropping_margin_cells():
    """40×40 그림을 6칸×2줄(60×40 px) 상자에 — 가운데 40px(1칸 여백 양쪽)만 그림이다."""
    p = _pane()
    _put_virtual(p, b"a=T,f=100,i=42,U=1,c=6,r=2,q=2")
    p.feed(("\x1b[38;5;42m" + cells(0, 6) + "\x1b[m").encode())
    [x] = wire(p)
    assert (x["col"], x["cols"], x["src"]) == (1, 4, [0, 0, 40, 20])


def test_overwritten_placeholder_disappears_and_reprint_restores():
    p = _pane()
    _put_virtual(p)
    line = ("\x1b[38;5;42m" + cells(0, 4) + "\x1b[m").encode()
    p.feed(line)
    assert len(wire(p)) == 1
    p.feed(b"\x1b[2J")
    assert wire(p) == [] and (42, 0) in p.gfx.layer(False).virtual, "ED 는 가상 배치를 안 지운다"
    p.feed(b"\x1b[1;1H" + line)
    assert len(wire(p)) == 1


def test_delete_by_id_drops_virtual_but_delete_all_visible_does_not():
    p = _pane()
    _put_virtual(p)
    p.feed(("\x1b[38;5;42m" + cells(0, 4) + "\x1b[m").encode())
    p.feed(G(b"a=d,d=a,q=2"))
    assert len(wire(p)) == 1, "d=a 는 화면의 배치만 — 가상 배치는 남는다"
    p.feed(G(b"a=d,d=i,i=42,q=2"))
    assert wire(p) == [] and 42 in p.gfx.images()
    _put_virtual(p, b"a=p,i=42,U=1,c=4,r=2,q=2")
    p.feed(G(b"a=d,d=I,i=42,q=2"))
    assert p.gfx.images() == {} and p.gfx.layer(False).virtual == {}


# ── ③ 스크롤 · 접힘 · 와이어 · 영속 ─────────────────────────────────────────

def test_placeholders_scroll_with_the_text_into_scrollback():
    p = _pane(rows=4, history=100)
    _put_virtual(p)
    p.feed(("\x1b[38;5;42m" + cells(0, 4) + "\r\n" + cells(1, 4) + "\x1b[m").encode())
    p.feed(b"\r\n" * 5)
    w = wire(p)
    assert len(p.screen.history.top) == 3
    assert [x["row"] for x in w] == [0, 1], "스크롤백 행 인덱스(top 과 같은 좌표계)"
    assert p._last_top == 3 and all(x["row"] - p._last_top < 0 for x in w)
    p.scroll = 3
    w = wire(p)
    assert [x["row"] - p._last_top for x in w] == [0, 1], "위로 올려 보면 그 자리에 선다"


def test_wire_is_cached_until_the_next_output():
    p = _pane()
    _put_virtual(p)
    p.feed(("\x1b[38;5;42m" + cells(0, 4) + "\x1b[m").encode())
    p.render(True)
    a = p.gfx_placeholder_wire(-10, 20)
    assert p.gfx_placeholder_wire(-10, 20) is a
    p.feed(b"x")
    assert p.gfx_placeholder_wire(-10, 20) is not a


class _C:
    def __init__(self, caps):
        self.caps = set(caps)
        self.remote_view = False
        self.fold = {}
        self.fold_scroll = {}
        self._img_place = {}
        self._img_announced = set()


def test_frames_put_and_place_for_placeholders():
    from pytmuxlib.serverio import ServerIOMixin
    p = _pane()
    _put_virtual(p)
    p.feed(("\x1b[38;5;42m" + cells(0, 4) + "\x1b[m").encode())
    p.render(True)
    c = _C({"img"})
    frames = {c: []}
    ServerIOMixin._append_img_frames(object(), frames, [c], p)
    put, place = [json.loads(bytes(f)[4:].decode("utf-8")) for f in frames[c]]
    assert put["t"] == "img-put" and put["hash"] == p.gfx.images()[42].hash
    assert place["t"] == "img-place" and place["placements"][0]["cols"] == 4


def test_folded_pane_carries_placeholder_tiles():
    from pytmuxlib.serverio import ServerIOMixin
    p = _pane(rows=6, history=100)
    p.feed(b"a\r\nb\r\nc\r\n")
    _put_virtual(p)
    p.feed(("\x1b[38;5;42m" + cells(0, 4) + "\x1b[m").encode())
    p.render(True)
    c = _C({"img"})
    c.fold = {p.id: [(0, 1)]}                       # 원본 행 0-1 접힘 → 표시 행 하나
    out = ServerIOMixin._fold_img_wire(c, p, c.fold[p.id])
    assert len(out) == 1 and out[0]["cols"] == 4
    c.fold = {p.id: [(2, 3)]}                       # 플레이스홀더 행(3)을 접으면 숨는다
    assert ServerIOMixin._fold_img_wire(c, p, c.fold[p.id]) == []


def test_virtual_survives_restart_export():
    p = _pane()
    _put_virtual(p)
    d = p.gfx_export([kittygfx.PERSIST_MAX_BYTES])
    assert d["main"]["virtual"] == [{"image_id": 42, "pid": 0, "cols": 4, "rows": 2, "z": 0,
                                     "src": [0, 0, 40, 40]}]
    q = _pane()
    q.gfx_restore(d)
    assert q.gfx.layer(False).virtual[(42, 0)].rows == 2
    bad = json.loads(json.dumps(d))
    bad["main"]["virtual"][0]["src"] = [0, 0, 999, 40]       # 그림보다 큰 사각형
    r = _pane()
    r.gfx_restore(bad)
    assert r.gfx.layer(False).virtual == {}


# ── ⑦ 글리프 숨김: 풀리는 플레이스홀더는 클라에 빈칸(바탕 유지)으로 ─────────

def _row_text(p, y=0):
    rows, _ = p.render(True)
    return "".join(t for t, _st in rows[y])


def test_resolved_placeholder_cells_go_out_blank_keeping_the_background():
    p = _pane()
    _put_virtual(p, b"a=T,f=100,i=42,U=1,p=3,c=4,r=2,q=2")
    p.feed(("ab\x1b[38;5;42;48;5;21;58;5;3m" + cells(0, 4) + "\x1b[mcd").encode())
    rows, _ = p.render(True)
    text = "".join(t for t, _ in rows[0])
    assert text.startswith("ab    cd") and PH not in text
    [blank] = [st for t, st in rows[0] if t == "    "]
    assert set(blank) == {"b"} and blank["b"], \
        "바탕만 남는다(전경=그림 id · 밑줄색=배치 id 는 빠진다)"
    assert p.screen.buffer[0][2].data.startswith(PH), "격자 셀은 그대로(영속·capture)"
    assert len(wire(p)) == 1, "그림은 여전히 그 자리에 선다"


def test_reverse_placeholder_keeps_the_visible_background():
    p = _pane()
    _put_virtual(p)
    p.feed(("\x1b[7;38;5;42m" + cells(0, 4) + "\x1b[m").encode())
    rows, _ = p.render(True)
    t, st = rows[0][0]
    assert t == "    " and st.get("rv") == 1 and st.get("f"), "반전이면 보이는 바탕 = 전경색"


def test_unresolved_placeholder_cells_keep_their_glyph():
    p = _pane()
    p.feed(("\x1b[38;5;42m" + cells(0, 2) + "\x1b[m").encode())   # 가상 배치 없음(엔진도 없음)
    assert _row_text(p).startswith(PH)
    _put_virtual(p, b"a=T,f=100,i=43,U=1,c=4,r=2,q=2")           # 다른 그림의 배치뿐
    p.feed(b"\x1b[2J\x1b[1;1H" + ("\x1b[38;5;42m" + cells(0, 2) + "\x1b[m").encode())
    assert _row_text(p).startswith(PH), "id 42 의 배치가 없으면 글리프 그대로"


def test_deleting_the_virtual_placement_brings_the_glyph_back_on_the_fast_path():
    """셀은 그대로인데 ``a=d`` 로 배치만 사라진다 — 행 캐시(빠른 길)가 그것을 알아야 한다."""
    p = _pane()
    _put_virtual(p)
    p.feed(("\x1b[38;5;42m" + cells(0, 4) + "\x1b[m").encode())
    assert PH not in _row_text(p)
    p.feed(G(b"a=d,d=i,i=42,q=2"))
    assert _row_text(p).startswith(PH)
    _put_virtual(p, b"a=p,i=42,U=1,c=4,r=2,q=2")
    assert PH not in _row_text(p), "다시 놓으면 다시 숨는다"


def test_folded_fallback_rows_and_preview_also_hide_the_glyph():
    """접힘 갈래(``serverio`` 가 원본 버퍼 행을 ``_serialize_row`` 로 직접 읽는다)와 미리보기도
    같은 함수를 탄다."""
    p = _pane()
    _put_virtual(p)
    p.feed(("\x1b[38;5;42m" + cells(0, 4) + "\x1b[m").encode())
    segs = p._serialize_row(p.screen.buffer[0], p.screen.columns)
    assert PH not in "".join(t for t, _ in segs)
    assert PH not in "".join(t for t, _ in p.preview_rows(40, 2)[0])


def test_alt_screen_uses_its_own_virtual_layer_for_hiding():
    p = _pane()
    _put_virtual(p)                                                  # main 층에만 배치
    p.feed(("\x1b[?1049h\x1b[38;5;42m" + cells(0, 4) + "\x1b[m").encode())
    assert _row_text(p).startswith(PH), "alt 층엔 배치가 없다"
    _put_virtual(p)
    assert PH not in _row_text(p)


# ── ⑧ tmux 통과 봉투(`ESC P tmux; … ST`) — 그림 알맹이만 벗겨 다시 먹인다 ────

def T(inner: bytes, double_last=True) -> bytes:
    body = inner.replace(b"\x1b", b"\x1b\x1b")
    if not double_last:                              # 알맹이 마지막 ST 를 안 겹친 앱
        assert body.endswith(b"\x1b\x1b\\")
        body = body[:-3]
    return b"\x1bPtmux;" + body + b"\x1b\\"


def _kitty_img():
    return G(b"a=T,f=100,i=7,c=2,r=1,q=2", _png())


def test_tmux_passthrough_kitty_is_unwrapped_and_placed():
    p = _pane()
    p.feed(b"ab" + T(_kitty_img()) + b"cd")
    [pl] = p.gfx.placements()
    assert (pl.image_id, pl.abs_row, pl.col, pl.cols) == (7, 0, 2, 2)
    assert _row_text(p).startswith("ab  cd"), "봉투 앞뒤 글은 그대로 · 커서는 그림 옆으로"


def test_tmux_passthrough_sixel_is_unwrapped_and_placed():
    p = _pane()
    p.feed(b"\x1b[2;3H" + T(S()))
    [pl] = p.gfx.placements()
    assert (pl.col, pl.abs_row, pl.cols, pl.rows) == (2, 1, 2, 3)


def test_tmux_passthrough_survives_any_feed_boundary():
    data = b"x" + T(_kitty_img()) + b"y"
    for cut in range(1, len(data)):
        p = _pane()
        p.feed(data[:cut])
        p.feed(data[cut:])
        assert len(p.gfx.placements()) == 1, cut
        assert _row_text(p).startswith("x  y"), cut


def test_tmux_passthrough_chunked_transfer_and_query_reply():
    raw = base64.b64encode(_png()).decode()
    a, b = raw[:40], raw[40:]
    from harness import patched
    from pytmuxlib import model
    p = _pane()
    with patched(model, REPLY_TO_CHILD=True):
        p.feed(T(b"\x1b_Ga=T,f=100,i=9,m=1,c=1,r=1;" + a.encode() + b"\x1b\\"
                 + b"\x1b_Gm=0;" + b.encode() + b"\x1b\\"))   # 한 봉투에 조각 둘
    assert [pl.image_id for pl in p.gfx.placements()] == [9]
    assert p.pty.out == b"\x1b_Gi=9;OK\x1b\\", "질의 응답도 알맹이대로"


def test_tmux_passthrough_accepts_an_undoubled_final_st():
    p = _pane()
    p.feed(T(_kitty_img(), double_last=False) + b"z")
    assert len(p.gfx.placements()) == 1 and _row_text(p).startswith("  z")


def test_tmux_passthrough_drops_anything_but_graphics():
    for inner in (b"hello", b"\x1b[2J", b"\x1b]0;title\x07", b"\x1bP$qm\x1b\\",
                  _kitty_img() + b"text", b"\x1b[31m" + _kitty_img(),
                  T(_kitty_img()),                       # 중첩 통과(깊이 상한 1)
                  b"\x1b_Ga=T,f=100,i=7;\x1b[2J\x1b\\",   # 알맹이 본문 안의 다른 ESC
                  _kitty_img()[:-2] + b"\x1bZ" + _kitty_img()):   # ST 대신 다른 ESC 로 끊긴 알맹이
        p = _pane()
        p.feed(b"ab" + T(inner) + b"cd")
        assert p.gfx is None or p.gfx.placements() == [], inner
        assert _row_text(p).startswith("abcd "), inner
        assert p.screen.title in ("", None), inner


def test_tmux_passthrough_over_the_cap_is_dropped_whole():
    p = _pane()
    p._tok._PT_MAX = 64                                 # 이 파서 한 개만(클래스는 그대로)
    p.feed(b"ab" + T(_kitty_img()) + b"cd")
    assert p.gfx is None or p.gfx.placements() == []
    assert _row_text(p).startswith("abcd")
    p.feed(T(_kitty_img()))                             # 상한은 봉투마다 새로 센다
    assert p.gfx is None or p.gfx.placements() == []
    p._tok._PT_MAX = 1 << 20
    p.feed(T(_kitty_img()))
    assert len(p.gfx.placements()) == 1


def test_tmux_passthrough_cap_covers_the_largest_sixel_body():
    from pytmuxlib import sixelgfx
    from pytmuxlib.vtparse import VTTokenizer
    assert VTTokenizer._PT_MAX >= sixelgfx.MAX_INPUT + 64
    assert VTTokenizer._PT_MAX >= kittygfx.MAX_APC_BODY + 64


# ── ⑤ sixel: 글·지우기가 덮으면 지운다(tmux image_check_area) ──────────────

_BOX = b'"1;1;20;40#1;2;100;0;0' + b"-".join([b"!20~"] * 7)   # 2칸 × 3줄


def S(body=_BOX):
    return b"\x1bP0;1q" + body + b"\x1b\\"


def _sixel_pane(at=b"\x1b[2;3H", **kw):
    p = _pane(**kw)
    p.feed(at + S())
    [pl] = p.gfx.placements()
    assert (pl.col, pl.abs_row, pl.cols, pl.rows) == (2, 1, 2, 3)
    return p


def test_sixel_text_after_the_image_does_not_erase_it():
    p = _sixel_pane()
    p.feed(b"$ prompt")
    assert len(p.gfx.placements()) == 1, "커서가 그림 아래 줄에 서야 한다"


def test_sixel_text_over_the_image_removes_it_and_frees():
    p = _sixel_pane()
    p.feed(b"\x1b[3;4Hx")
    assert p.gfx.placements() == [] and p.gfx.images() == {}
    assert p.screen.on_overwrite is None, "sixel 이 다 사라지면 훅을 거둔다(뜨거운 길)"


def test_sixel_text_beside_the_image_keeps_it():
    p = _sixel_pane()
    p.feed(b"\x1b[3;5Hxx\x1b[2;1Hab\x1b[5;1Hzzzz")
    assert len(p.gfx.placements()) == 1


def test_sixel_wrapped_text_into_the_image_rows_removes_it():
    p = _sixel_pane(cols=10)
    p.feed(b"\x1b[1;9H" + b"y" * 5)                  # 1줄 9열에서 줄을 넘겨 2줄 0-2열까지
    assert p.gfx.placements() == []


def test_sixel_erases_remove_it():
    for seq in (b"\x1b[3;1H\x1b[K", b"\x1b[3;4H\x1b[1K", b"\x1b[3;3H\x1b[2X",
                b"\x1b[1;1H\x1b[J", b"\x1b[5;1H\x1b[1J", b"\x1b[3;1H\x1b[2K"):
        p = _sixel_pane()
        p.feed(seq)
        assert p.gfx.placements() == [], seq


def test_sixel_erases_elsewhere_keep_it():
    for seq in (b"\x1b[3;5H\x1b[K", b"\x1b[3;2H\x1b[1K", b"\x1b[3;5H\x1b[2X",
                b"\x1b[5;1H\x1b[J", b"\x1b[2;1H\x1b[1J"):
        p = _sixel_pane()
        p.feed(seq)
        assert len(p.gfx.placements()) == 1, seq


def test_kitty_placement_survives_text_over_it():
    p = _pane()
    p.feed(b"\x1b[2;3H" + G(b"a=T,f=100,i=1,c=2,r=2,C=1,q=2", _png()) + b"xyz\x1b[K")
    assert len(p.gfx.placements()) == 1
    assert p.screen.on_overwrite is None, "kitty 만 있으면 훅을 안 꽂는다"


def test_sixel_overwrite_hook_on_alt_screen_and_after_restore():
    p = _pane()
    p.feed(b"\x1b[?1049h\x1b[2;3H" + S() + b"\x1b[3;3Hq")
    assert p.gfx.placements(alt=True) == []
    q = _sixel_pane()
    d = q.gfx_export([kittygfx.PERSIST_MAX_BYTES])
    r = _pane()
    r.gfx_restore(d)
    assert r.screen.on_overwrite is not None
    r.feed(b"\x1b[3;3Hq")
    assert r.gfx.placements() == []


# ── ⑥ 역스크롤 ───────────────────────────────────────────────────────────────

def _kitty_at(p, row, col=1):
    p.feed(b"\x1b[%d;%dH" % (row, col) + G(b"a=T,f=100,i=%d,c=1,r=1,C=1,q=2" % row, _png()))


def test_ri_at_top_moves_placements_down_and_drops_the_bottom_one():
    p = _pane(rows=5)
    _kitty_at(p, 1)
    _kitty_at(p, 5)
    p.feed(b"\x1b[1;1H\x1bM")
    rows = sorted(pl.abs_row - p.screen.scrolled for pl in p.gfx.placements())
    assert rows == [1], "위 배치는 한 줄 내려가고 바닥 배치는 화면을 떠났다"
    w = wire(p)
    assert [x["row"] - p._last_top for x in w] == [1]


def test_ri_not_at_top_moves_nothing():
    p = _pane(rows=5)
    _kitty_at(p, 1)
    p.feed(b"\x1b[3;1H\x1bM")
    [pl] = p.gfx.placements()
    assert pl.abs_row - p.screen.scrolled == 0


def test_sd_moves_by_count_and_respects_margins():
    p = _pane(rows=6)
    _kitty_at(p, 1)
    _kitty_at(p, 3)
    _kitty_at(p, 6)
    p.feed(b"\x1b[2;5r\x1b[2T")                     # 영역 2-5 줄(화면 1-4)에서 2줄 내림
    got = sorted((pl.image_id, pl.abs_row - p.screen.scrolled) for pl in p.gfx.placements())
    assert got == [(1, 0), (3, 4), (6, 5)], "영역 밖(1·6줄)은 그대로 · 영역 안은 2줄 아래"
    p.feed(b"\x1b[5T")
    got = sorted(pl.image_id for pl in p.gfx.placements())
    assert got == [1, 6], "영역 아래로 나간 배치는 버린다"


def test_sixel_moves_down_on_reverse_scroll():
    p = _sixel_pane()
    p.feed(b"\x1b[1;1H\x1bM")
    [pl] = p.gfx.placements()
    assert pl.abs_row - p.screen.scrolled == 2

# ── ⑨ IL/DL 은 배치를 함께 옮기고, ICH/DCH 는 그 줄의 sixel 만 지운다 ──────────

def _rows(p):
    return sorted((pl.image_id, pl.abs_row - p.screen.scrolled) for pl in p.gfx.placements())


def test_il_moves_placements_below_the_cursor_down_and_drops_the_pushed_out():
    p = _pane(rows=6)
    for r in (1, 3, 6):
        _kitty_at(p, r)
    scrolled = p.screen.scrolled
    p.feed(b"[3;1H[2L")                    # 3줄(화면 2)에서 2줄 삽입
    assert _rows(p) == [(1, 0), (3, 4)], "커서 위는 그대로 · 아래는 2줄 아래 · 바닥은 밀려 나갔다"
    assert p.screen.scrolled == scrolled, "카운터는 안 는다(스크롤백에 안 들어간다)"


def test_dl_moves_placements_below_the_cursor_up_and_drops_the_deleted():
    p = _pane(rows=6)
    for r in (1, 3, 4, 6):
        _kitty_at(p, r)
    p.feed(b"[3;1H[1M")                    # 3줄(화면 2) 삭제
    assert _rows(p) == [(1, 0), (4, 2), (6, 4)], "지운 줄의 배치는 버리고 아래는 한 줄 위로"


def test_il_dl_respect_the_scroll_region_and_ignore_a_cursor_outside_it():
    p = _pane(rows=6)
    for r in (2, 4, 6):
        _kitty_at(p, r)
    p.feed(b"[2;4r[2;1H[1L")          # 영역 2-4 줄 · 커서 2줄
    assert _rows(p) == [(2, 2), (6, 5)], "4줄 배치는 영역 밖으로 · 6줄(영역 밖)은 그대로"
    p.feed(b"[6;1H[3M")                    # 영역 밖 커서 — IL/DL 무시
    assert _rows(p) == [(2, 2), (6, 5)]
    p.feed(b"[2;1H[9M")                    # 영역 높이보다 큰 수
    assert _rows(p) == [(6, 5)]


def test_il_dl_move_sixel_too():
    p = _sixel_pane()                                # 화면 줄 1-3 · 열 2-3
    p.feed(b"[1;1H[L")
    [pl] = p.gfx.placements()
    assert pl.abs_row - p.screen.scrolled == 2
    p.feed(b"[1;1H[M")
    [pl] = p.gfx.placements()
    assert pl.abs_row - p.screen.scrolled == 1


def test_ich_dch_on_a_sixel_row_remove_it_like_tmux():
    for seq in (b"[3;9H[@", b"[2;30H[2P", b"[4;1H[P"):
        p = _sixel_pane()
        p.feed(seq)
        assert p.gfx.placements() == [], seq


def test_ich_dch_elsewhere_keep_sixel_and_never_touch_kitty():
    for seq in (b"[1;3H[@", b"[5;3H[P"):
        p = _sixel_pane()
        p.feed(seq)
        assert len(p.gfx.placements()) == 1, seq
    p = _pane()
    _kitty_at(p, 2, 3)
    p.feed(b"[2;1H[3@[2;1H[5P")
    assert len(p.gfx.placements()) == 1, "kitty 배치는 ICH/DCH 에 그대로"
