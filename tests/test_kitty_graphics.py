"""kitty 그래픽 엔진(pytmux-793 S1 · 서버 · 와이어 0) — `pytmuxlib.kittygfx` 를 직접 먹여 잰다.

관문(설계 §5 S1 · §6): 청크 순서 · 거절 케이스(``t=f`` 는 **대조군**과 함께 — 허용 구현이면
읽었을 파일을 심어 두고 안 읽혔는지) · 스크롤 앵커 · 삭제 · alt 분리 · 상한 · 질의 정직.

뮤테이션 반증(실측 · 보고에 기록): ① ``t=d`` 가드 제거 → `test_t_f_is_refused_*` 가 운다
② 앵커를 화면 줄(``abs_row=ctx.y``)로 → `test_scroll_*` 가 운다 ④ 바이트 상한 제거 →
`test_pane_byte_limit_*`·`test_chunk_encoded_limit_*` 가 운다.

앞 절반은 엔진 단위, 뒤 `test_wiring_*` 은 진짜 Pane 에 바이트를 먹여 vtparse APC → 엔진 → 커서·
pty 응답까지 잰다(뮤테이션: Pane 의 `apc_hook=` 을 빼면 거기가 운다). «이미지 없는 코퍼스 골든
불변» 대조군은 test_replay_golden · test_vt_parser_equivalence 가 맡는다.
"""
import base64
import builtins
import gc
import io
import os
import struct
import tempfile
import zlib

import harness  # noqa: F401 (경로 설정)
from harness import patched
from pytmuxlib import kittygfx, model, pngdecode
from pytmuxlib.model import Pane
from pytmuxlib.kittygfx import ByteBudget, Ctx, ImageEngine, Move


# ── 재료 ────────────────────────────────────────────────────────────────────
def _chunk(ctype: bytes, data: bytes) -> bytes:
    return (struct.pack(">I", len(data)) + ctype + data
            + struct.pack(">I", zlib.crc32(ctype + data) & 0xFFFFFFFF))


def make_png(w: int = 2, h: int = 2, idat: bytes = None) -> bytes:
    """진짜 RGBA PNG(필터 0 행들). ``idat`` 를 주면 그 바이트를 IDAT 로 쓴다(폭탄용)."""
    if idat is None:
        rows = b"".join(b"\x00" + b"\xff\x00\x00\xff" * w for _ in range(h))
        idat = zlib.compress(rows)
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat)
            + _chunk(b"IEND", b""))


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


class Rig:
    """엔진 + 받은 응답 + 화면 사정 하나."""

    def __init__(self, display=False, budget=None, pane_limit=kittygfx.MAX_PANE_BYTES):
        self.replies = []
        self.display = display
        self.eng = ImageEngine(reply=self.replies.append, display_ok=lambda: self.display,
                               budget=budget or ByteBudget(), pane_limit=pane_limit)
        self.ctx = Ctx(alt=False, x=0, y=0, scrolled=0, lines=24, columns=80)

    def send(self, body: str, **ctx):
        c = Ctx(**{**self.ctx.__dict__, **ctx})
        return self.eng.handle(body, c)

    def codes(self):
        """응답의 «OK»/«EXXX» 부분만."""
        out = []
        for r in self.replies:
            assert r.startswith("\x1b_G") and r.endswith("\x1b\\"), r
            out.append(r[3:-2].split(";", 1)[1].split(":", 1)[0])
        return out


# ── 기본 전송 · 배치 ─────────────────────────────────────────────────────────

def test_doc_example_transmit_and_display_png():
    r = Rig()
    png = make_png(30, 45)
    mv = r.send("a=T,f=100,i=7;" + b64(png), x=3, y=4)
    img = r.eng.images()[7]
    assert (img.fmt, img.width, img.height, img.data) == (100, 30, 45, png)
    [p] = r.eng.placements()
    assert (p.image_id, p.col, p.abs_row) == (7, 3, 4)
    # 셀 크기를 아직 모르므로 기본 10×20 픽셀 셀로 센다: 30/10=3칸 · 45/20→3줄.
    assert (p.cols, p.rows) == (3, 3) and mv == Move(3, 3)
    # 그릴 클라가 없으니 «놓았다» 고 거짓말하지 않는다.
    assert r.replies == ["\x1b_Gi=7;ENOTSUP:no graphics capable client\x1b\\"]


def test_display_ok_answers_ok_and_C1_keeps_the_cursor():
    r = Rig(display=True)
    assert r.send("a=T,f=100,i=1,C=1,c=5,r=2;" + b64(make_png())) is None
    assert r.replies == ["\x1b_Gi=1;OK\x1b\\"]
    [p] = r.eng.placements()
    assert (p.cols, p.rows) == (5, 2)


def test_store_only_then_put_with_placement_id_replaces_same_pid():
    r = Rig(display=True)
    r.send("a=t,f=24,s=2,v=1,i=9;" + b64(b"\x01\x02\x03\x04\x05\x06"))
    assert r.codes() == ["OK"] and r.eng.placements() == []
    r.send("a=p,i=9,p=4", y=1)
    r.send("a=p,i=9,p=4", y=6)               # 같은 (i, p) = 옮김
    r.send("a=p,i=9", y=2)                   # p 없는 배치는 누적된다
    r.send("a=p,i=9", y=3)
    rows = sorted((p.pid, p.abs_row) for p in r.eng.placements())
    assert rows == [(0, 2), (0, 3), (4, 6)]


def test_put_of_unknown_image_is_ENOENT():
    r = Rig()
    assert r.send("a=p,i=42") is None
    assert r.codes() == ["ENOENT"] and r.eng.placements() == []


def test_image_number_gets_our_id_reported_back():
    r = Rig()
    r.send("a=t,f=100,I=13;" + b64(make_png()))
    [img] = r.eng.images().values()
    assert img.number == 13 and img.id >= 1 << 24
    assert r.replies == ["\x1b_Gi=%d,I=13;OK\x1b\\" % img.id]


def test_no_id_means_no_reply_and_q_suppresses():
    r = Rig()
    r.send("a=t,f=100;" + b64(make_png()))          # i/I 없음 → 무응답(스펙)
    r.send("a=t,f=100,i=1,q=1;" + b64(make_png()))  # q=1 → OK 생략
    r.send("a=t,f=100,i=2,q=1;!!!!")                # q=1 이어도 오류는 답한다
    r.send("a=t,f=100,i=3,q=2;!!!!")                # q=2 → 전부 생략
    assert r.codes() == ["EINVAL"]


def test_same_id_retransmit_replaces_image_and_its_placements():
    r = Rig()
    r.send("a=T,f=100,i=5;" + b64(make_png(2, 2)))
    r.send("a=t,f=100,i=5;" + b64(make_png(8, 8)))
    assert r.eng.images()[5].width == 8
    assert r.eng.placements() == []


# ── 청크 ────────────────────────────────────────────────────────────────────

def test_chunks_are_joined_in_arrival_order():
    r = Rig()
    raw = bytes(range(48))                       # 4×4 RGB — 순서가 바뀌면 바이트가 달라진다
    enc = b64(raw)
    parts = [enc[0:16], enc[16:40], enc[40:]]
    assert r.send("a=t,f=24,s=4,v=4,i=3,m=1;" + parts[0]) is None
    assert r.eng.images() == {} and r.eng.pending is not None
    r.send("m=1;" + parts[1])
    r.send("m=0;" + parts[2])
    assert r.eng.pending is None
    assert r.eng.images()[3].data == raw
    assert r.codes() == ["OK"]


def test_continuation_keys_other_than_m_and_q_are_ignored():
    r = Rig()
    enc = b64(make_png())
    r.send("a=T,f=100,i=4,m=1;" + enc[:8])
    r.send("a=d,i=99,m=0;" + enc[8:])           # 뒤 조각의 a/i 는 무시(스펙)
    assert list(r.eng.images()) == [4] and len(r.eng.placements()) == 1


def test_chunked_display_lands_at_cursor_of_last_chunk():
    r = Rig()
    enc = b64(make_png())
    r.send("a=T,f=100,i=4,m=1;" + enc[:8], y=1)
    mv = r.send("m=0;" + enc[8:], y=5, scrolled=2)
    [p] = r.eng.placements()
    assert p.abs_row == 7 and mv is not None


def test_malformed_chunk_aborts_the_whole_transfer():
    r = Rig()
    enc = b64(make_png())
    r.send("a=t,f=100,i=4,m=1;" + enc[:8])
    r.send("m=x;" + enc[8:])                     # 깨진 조각
    assert r.eng.pending is None and r.eng.images() == {}
    assert r.codes() == ["EINVAL"]


def test_cut_body_fails_transfer():
    r = Rig()
    r.eng.handle("a=t,f=100,i=1;" + b64(make_png()), r.ctx, cut=True)
    assert r.eng.images() == {} and r.codes() == ["EFBIG"]


# ── 거절 ────────────────────────────────────────────────────────────────────

class _OpenSpy:
    """파일 시스템 진입점을 감싸 호출을 센다(엔진은 하나도 부르면 안 된다)."""

    def __init__(self):
        self.calls = []

    def __enter__(self):
        self._saved = (builtins.open, io.open, os.open, os.stat)
        spy = self

        def wrap(name, fn):
            def inner(*a, **k):
                spy.calls.append((name, a[0] if a else None))
                return fn(*a, **k)
            return inner
        builtins.open = wrap("open", builtins.open)
        io.open = wrap("io.open", io.open)
        os.open = wrap("os.open", os.open)
        os.stat = wrap("os.stat", os.stat)
        return self

    def __exit__(self, *exc):
        builtins.open, io.open, os.open, os.stat = self._saved
        return False


def _planted_file():
    """«허용 구현이면 읽었을 파일» — 경로 바이트 길이가 s*v*4 가 되게 맞춘 RGBA 픽셀 파일.

    경로 길이를 픽셀 바이트와 맞춘 이유: 가드를 지운 엔진은 본문(= 경로)을 **그대로 픽셀로**
    받아 그림을 저장해 버린다 — 그러면 «거절했다» 가 «저장됐다» 로 바뀌어 시험이 분명히 운다."""
    d = tempfile.mkdtemp(prefix="pytmux-793-")
    base = os.path.join(d, "secret")
    path = base + ".rgba"
    pad = (-len(path.encode()) % 4)
    path = base + "_" * pad + ".rgba"
    n = len(path.encode())
    with open(path, "wb") as f:
        f.write(b"\x7f" * n)                     # n 바이트 = (n/4)×1 RGBA
    return d, path, n // 4


def test_t_f_is_refused_and_the_planted_file_is_not_read():
    d, path, w = _planted_file()
    try:
        r = Rig(display=True)
        for medium in "fts":
            with _OpenSpy() as spy:
                mv = r.send("a=T,t=%s,f=32,s=%d,v=1,i=1;%s" % (medium, w, b64(path.encode())))
            assert spy.calls == [], (medium, spy.calls)
            assert mv is None
        assert r.eng.images() == {} and r.eng.placements() == []
        assert r.codes() == ["EPERM", "EPERM", "EPERM"]
        # 대조군: 같은 본문을 t=d 로 보내면 **저장된다** — 위 거절이 «본문이 틀려서» 가 아니라
        # «매체가 금지라서» 였다는 증거(가드를 지우면 위에서도 이렇게 된다).
        r.send("a=t,t=d,f=32,s=%d,v=1,i=2;%s" % (w, b64(path.encode())))
        assert r.eng.images()[2].data == path.encode()
    finally:
        os.remove(path)
        os.rmdir(d)


def test_t_f_chunked_start_is_refused_too():
    r = Rig()
    r.send("a=t,t=f,f=100,i=1,m=1;" + b64(b"/etc/passwd"))
    assert r.eng.pending is None and r.codes() == ["EPERM"]


def test_bad_inputs_are_refused_with_codes():
    r = Rig()
    cases = [
        ("a=t,f=100,i=1;@@@@", "EINVAL"),                         # base64 아님
        ("a=t,f=24,s=2,v=2,i=1;" + b64(b"abc"), "ENODATA"),      # 픽셀 바이트 모자람
        ("a=t,f=24,s=1,v=1,i=1;" + b64(b"abcd"), "EINVAL"),      # 남음
        ("a=t,f=24,s=0,v=1,i=1;", "EINVAL"),                      # 크기 0
        ("a=t,f=7,i=1;" + b64(b"x"), "EINVAL"),                   # 모르는 포맷
        ("a=t,f=100,i=1;" + b64(b"GIF89a....."), "EINVAL"),       # PNG 아님
        ("a=t,f=100,i=1;" + b64(make_png()[:-6]), "EINVAL"),      # 잘린 PNG
        ("a=t,f=100,i=1,o=x;" + b64(make_png()), "EINVAL"),       # 모르는 압축
        ("a=t,i=1,I=2,f=100;" + b64(make_png()), "EINVAL"),       # i 와 I 동시
        ("a=f,i=1;", "EINVAL"),                                   # 프레임인데 크기(s/v) 없음
        ("a=x,i=1;", "EINVAL"),                                   # 모르는 동작
        ("a=t,ii=1;", None),                                      # 키 두 글자 → 무응답(i 를 못 읽음)
    ]
    for body, code in cases:
        r.replies.clear()
        r.send(body)
        assert r.codes() == ([code] if code else []), (body, r.replies)
    assert r.eng.images() == {}


def test_indexed_pixels_use_terminal_palette_and_keep_alpha():
    r = Rig(display=True)
    indices = bytes((1, 21, 232, 247, 248, 249, 250, 251, 252, 253, 254, 255))
    r.send("a=t,f=8,i=1,s=12,v=1;" + b64(indices))
    r.send("a=T,f=16,i=2,s=3,v=1,C=1;" + b64(bytes((254, 0, 1, 0x80, 248, 0xff))))

    rgb, rgba = r.eng.images()[1], r.eng.images()[2]
    assert (rgb.fmt, rgb.data) == (24, bytes.fromhex(
        "cd0000 0000ff 080808 9e9e9e 000000 dddddd fffacd 000000 cccccc 111111 0087bd dddddd"))
    assert (rgba.fmt, rgba.data) == (32, bytes.fromhex("0087bd00 cd000080 000000ff"))
    wire = r.eng.wire_placements(False, 0, 0, 0, 24)
    assert len(wire) == 1 and wire[0]["hash"] == rgba.hash
    assert r.eng.image_by_hash(rgba.hash).data == rgba.data
    assert r.codes() == ["OK", "OK"]


def test_indexed_query_checks_length_without_storing_or_replacing():
    r = Rig(display=True)
    r.send("a=t,f=24,i=1,s=1,v=1;AAAA")
    original = r.eng.images()[1]
    for fmt, pixel in ((8, b"\xf9"), (16, b"\xf9\xff")):
        query = f"a=q,f={fmt},i=1,s=1,v=1;"
        r.send(query + b64(pixel))
        r.send(query + b64(pixel[:-1]))
        r.send(query + b64(pixel + b"\0"))
        assert r.codes()[-3:] == ["OK", "ENODATA", "EINVAL"]
    assert r.eng.images()[1] is original and r.eng.used == 3


def test_indexed_alpha_chunk_can_split_a_pixel():
    r = Rig(display=True)
    payload = b64(bytes((1, 127, 21, 64)))
    r.send("a=T,f=16,i=5,s=2,v=1,m=1;" + payload[:4])
    assert not r.eng.images() and not r.eng.placements() and not r.replies
    r.send("m=0;" + payload[4:], x=4, y=2)
    assert r.codes() == ["OK"] and r.eng.pending is None
    assert r.eng.images()[5].data == bytes.fromhex("cd00007f 0000ff40")
    assert (r.eng.placements()[0].col, r.eng.placements()[0].abs_row) == (4, 2)


def test_indexed_inflate_is_bounded_by_packed_size():
    r = Rig()
    for fmt, pixel, expanded in ((8, b"\xf9", bytes.fromhex("dddddd")),
                                  (16, b"\xf9\x80", bytes.fromhex("dddddd80"))):
        tx = f"a=t,f={fmt},i=1,s=1,v=1,o=z;"
        compressed = zlib.compress(pixel)
        r.send(tx + b64(compressed))
        assert r.eng.images()[1].data == expanded
        r.send(tx + b64(compressed[:-1]))
        r.send(tx + b64(zlib.compress(pixel + b"\0")))
        r.send(tx + b64(zlib.compress(b"\0" * (1 << 20))))
        assert r.codes()[-4:] == ["OK", "EINVAL", "EFBIG", "EFBIG"]
        assert r.eng.images()[1].data == expanded


def test_indexed_budgets_use_expanded_bytes():
    tx = "a=t,f=8,s=2,v=1,i=1;" + b64(b"\1\2")
    image_limit = Rig()
    with patched(kittygfx, MAX_IMAGE_BYTES=5):
        image_limit.send(tx)
    image_limit.send(f"a=t,f=8,s={kittygfx.MAX_SIDE + 1},v=1,i=1;AA==")
    assert image_limit.codes() == ["EFBIG", "EFBIG"] and not image_limit.eng.images()

    panel = Rig(pane_limit=5)
    panel.send(tx)
    assert panel.codes() == ["EFBIG"] and panel.eng.used == 0
    shared = Rig(budget=ByteBudget(5))
    shared.send(tx)
    assert shared.codes() == ["ENOSPC"] and shared.eng.used == 0

    panel = Rig(pane_limit=7)
    panel.send(tx)
    panel.send("a=t,f=16,s=1,v=1,i=2;" + b64(b"\1\xff"))
    assert panel.codes() == ["OK", "OK"]
    assert list(panel.eng.images()) == [2] and panel.eng.used == 4


def test_indexed_images_and_frames_cannot_be_animated_even_after_restore():
    r = Rig()
    r.send("a=t,f=24,i=1,s=2,v=1;" + b64(b"\0" * 6))
    r.send("a=t,f=8,i=2,s=2,v=1;" + b64(b"\1\2"))
    for fmt, pixel in ((8, b"\x01"), (16, b"\x01\xff")):
        r.send(f"a=f,f={fmt},i=1,s=1,v=1;" + b64(pixel))
        assert r.codes()[-1] == "EINVAL"
    assert r.eng.images()[1].anim is None

    scroll = {"main": 0}
    state = r.eng.export_state(scroll, [r.eng.used])
    restored = Rig()
    assert restored.eng.restore_state(state, scroll) == 2
    for rig in (r, restored):
        rig.send("a=f,f=24,i=2,s=1,v=1;AAAA")
        rig.send("a=c,i=2,r=1,c=1,x=1,w=1,h=1")
        rig.send("a=a,i=2,s=3")
        assert rig.codes()[-2:] == ["EINVAL", "EINVAL"]
        image = rig.eng.images()[2]
        assert image.anim is None and image.data == bytes.fromhex("cd0000 00cd00")
        assert rig.eng.used == 12


def test_png_bad_crc_is_refused():
    png = bytearray(make_png())
    png[20] ^= 0xFF                              # IHDR 안 한 바이트
    r = Rig()
    r.send("a=t,f=100,i=1;" + b64(bytes(png)))
    assert r.codes() == ["EINVAL"] and r.eng.images() == {}


def test_png_bomb_small_bytes_huge_ihdr_is_refused():
    # IHDR 가 100000×100000 이라고 우기는 수십 바이트 PNG — 픽셀 상한으로 거절.
    bomb = make_png(100000, 100000, idat=zlib.compress(b"\x00" * 64))
    assert len(bomb) < 200
    r = Rig()
    r.send("a=t,f=100,i=1;" + b64(bomb))
    assert r.codes() == ["EFBIG"] and r.eng.images() == {}


def _png_rows(w, h, depth, color, rows, *, inter=0, before=(), idat=None, after=()):
    hdr = struct.pack(">IIBBBBB", w, h, depth, color, 0, 0, inter)
    packed = zlib.compress(rows) if idat is None else idat
    chunks = [(b"IHDR", hdr), *before, (b"IDAT", packed[:5]), (b"IDAT", packed[5:]),
              *after, (b"IEND", b"")]
    return b"\x89PNG\r\n\x1a\n" + b"".join(_chunk(t, d) for t, d in chunks)


def test_png_pixels_cover_grayscale_and_palette_at_each_sample_depth():
    for depth in (1, 2, 4, 8):
        level = (1 << depth) - 1
        samples = b"\x00" + (b"\x00\xff\x00" if depth == 8 else
                              bytes((level << (8 - 2 * depth),)) + b"\x00" * (depth == 4))
        transparent = ((b"tRNS", b"\xff\xff"),)
        png = _png_rows(3, 1, depth, 0, samples, before=transparent)
        assert pngdecode.decode_rgba(png) == bytes((0, 0, 0, 255, 255, 255, 255, 0, 0, 0, 0, 255))

        palette = ((b"PLTE", b"\x01\x02\x03\x04\x05\x06"), (b"tRNS", b"\x40"))
        samples = b"\x00" + (b"\x00\x01\x00" if depth == 8 else
                              bytes((1 << (8 - 2 * depth),)) + b"\x00" * (depth == 4))
        png = _png_rows(3, 1, depth, 3, samples, before=palette)
        assert pngdecode.decode_rgba(png) == b"\x01\x02\x03\x40\x04\x05\x06\xff\x01\x02\x03\x40"


def test_png_pixels_handle_full_precision_trns_and_alpha_channels():
    cases = (
        (0, 16, "12341235", "1234", "12121200121212ff"),
        (2, 8, "123456123457", "ff12ff34ff56", "12345600123457ff"),
        (2, 16, "123434565678123434565679", "123434565678", "12345600123456ff"),
        (4, 8, "1280ab00", "", "12121280ababab00"),
        (4, 16, "12348056abcd0023", "", "12121280ababab00"),
        (6, 8, "12345680abcdef00", "", "12345680abcdef00"),
        (6, 16, "12343456567880ababc0cdc0efc00023", "", "12345680abcdef00"),
    )
    for color, depth, pixels, trns, rgba in cases:
        before = ((b"tRNS", bytes.fromhex(trns)),) if trns else ()
        png = _png_rows(2, 1, depth, color, b"\0" + bytes.fromhex(pixels), before=before)
        assert pngdecode.decode_rgba(png) == bytes.fromhex(rgba), (color, depth)


def test_png_pixels_reverse_all_five_filters():
    rows = [bytes((29 * x + 71 * y + x * y * 11) % 256 for x in range(28)) for y in range(5)]
    filtered = bytearray()
    above = bytes(28)
    for filt, row in enumerate(rows):
        filtered.append(filt)
        for i, value in enumerate(row):
            a, b, c = (row[i - 4] if i >= 4 else 0), above[i], (above[i - 4] if i >= 4 else 0)
            paeth = min((a, b, c), key=lambda sample: abs(a + b - c - sample))
            pred = (0, a, b, (a + b) // 2, paeth)[filt]
            filtered.append((value - pred) % 256)
        above = row
    assert pngdecode.decode_rgba(_png_rows(7, 5, 8, 6, filtered)) == b"".join(rows)


def test_png_adam7_reassembles_odd_and_tiny_images():
    pass_rows = ((0,), (4,), (20, 24), (2,), (22,), (10, 12, 14),
                 (1, 3), (11, 13), (21, 23), (5, 6, 7, 8, 9), (15, 16, 17, 18, 19))
    colors = [bytes((i, i * 3, 255 - i, i * 10)) for i in range(25)]
    rows = b"".join(b"\0" + b"".join(colors[i] for i in row) for row in pass_rows)
    assert pngdecode.decode_rgba(_png_rows(5, 5, 8, 6, rows, inter=1)) == b"".join(colors)
    assert pngdecode.decode_rgba(_png_rows(1, 1, 1, 0, b"\0\x80", inter=1)) == b"\xff" * 4


def test_png_pixel_validation_rejects_bad_streams_and_chunks():
    data = b"\x00\x01\x02\x03\x04"
    packed = zlib.compress(data)
    valid = _png_rows(1, 1, 8, 6, data)
    bad_crc = bytearray(valid)
    bad_crc[29] ^= 1
    cases = (
        bytes(bad_crc), valid[:-1], valid + b"x",
        _png_rows(1, 1, 8, 6, b"", idat=packed[:-1]),
        _png_rows(1, 1, 8, 6, b"", idat=packed + packed),
        _png_rows(1, 1, 8, 6, data[:-1]),
        _png_rows(1, 1, 8, 6, data + bytes(1 << 20)),
        _png_rows(1, 1, 8, 6, b"\x05" + data[1:]),
        _png_rows(1, 1, 1, 3, b"\0\0"),
        _png_rows(1, 1, 1, 3, b"\0\x80", before=((b"PLTE", b"\0\0\0"),)),
        _png_rows(1, 1, 1, 3, b"\0\0", before=((b"PLTE", b"\0\0"),)),
        _png_rows(1, 1, 8, 6, data, before=((b"tRNS", b"\x00"),)),
        _png_rows(1, 1, 8, 6, data, before=((b"ABCD", b""),)),
        _png_rows(1, 1, 8, 6, data, after=((b"tEXt", b"k\0v"), (b"IDAT", b""))),
    )
    for i, png in enumerate(cases):
        try:
            pngdecode.decode_rgba(png)
        except pngdecode.PNGError:
            continue
        raise AssertionError(f"invalid PNG accepted: case {i}")


def test_png_inflate_is_capped_by_declared_scanlines():
    png = _png_rows(1, 1, 8, 6, bytes(1 << 20))
    make_inflater = zlib.decompressobj

    class CheckedInflater:
        def __init__(self):
            self.inner = make_inflater()

        def __getattr__(self, name):
            return getattr(self.inner, name)

        def decompress(self, data, max_length=0):
            assert 0 < max_length <= 6
            return self.inner.decompress(data, max_length)

    with patched(pngdecode.zlib, decompressobj=CheckedInflater):
        try:
            pngdecode.decode_rgba(png)
        except pngdecode.PNGError as e:
            assert str(e) == "excess PNG pixel data"
        else:
            raise AssertionError("excess scanline data accepted")


def test_png_slow_filter_and_chunk_work_are_bounded():
    side = 257
    slow = (b"\x04" + bytes(side * 4)) * side
    cases = (_png_rows(side, side, 8, 6, slow),
             _png_rows(1, 1, 8, 6, bytes(5), before=((b"tEXt", b"k\0v"),) * 4096))
    for png in cases:
        try:
            pngdecode.decode_rgba(png)
        except pngdecode.PNGTooLarge:
            continue
        raise AssertionError("PNG work limit ignored")


def test_zlib_bomb_raw_is_refused_without_inflating_it_all():
    bomb = zlib.compress(b"\x00" * (8 << 20))    # 8MiB 0 → 수 KB
    r = Rig()
    r.send("a=t,f=32,s=2,v=2,o=z,i=1;" + b64(bomb))
    assert r.codes() == ["EFBIG"] and r.eng.images() == {}
    # 정상 o=z 는 받는다.
    r.replies.clear()
    r.send("a=t,f=32,s=2,v=2,o=z,i=2;" + b64(zlib.compress(b"\x01" * 16)))
    assert r.codes() == ["OK"] and r.eng.images()[2].data == b"\x01" * 16


def test_raw_pixel_side_limit():
    r = Rig()
    side = kittygfx.MAX_SIDE + 1
    r.send("a=t,f=24,s=%d,v=1,i=1;" % side)
    assert r.codes() == ["EFBIG"]


# ── 상한 ────────────────────────────────────────────────────────────────────

def test_pane_byte_limit_evicts_least_recently_used():
    png = make_png()
    n = len(png)
    r = Rig(pane_limit=n * 2)
    r.send("a=t,f=100,i=1;" + b64(png))
    r.send("a=t,f=100,i=2;" + b64(png))
    r.send("a=p,i=1")                            # 1 을 최근에 썼다 → 2 가 가장 오래됐다
    r.send("a=t,f=100,i=3;" + b64(png))
    assert sorted(r.eng.images()) == [1, 3]
    assert r.eng.used == n * 2 <= r.eng.pane_limit


def test_pane_byte_limit_refuses_a_single_too_big_image():
    png = make_png()
    r = Rig(pane_limit=len(png) - 1)
    r.send("a=t,f=100,i=1;" + b64(png))
    assert r.codes() == ["EFBIG"] and r.eng.images() == {} and r.eng.used == 0


def test_global_budget_is_shared_and_released_on_close():
    png = make_png()
    budget = ByteBudget(limit=len(png) * 2)
    a, b = Rig(budget=budget), Rig(budget=budget)
    a.send("a=t,f=100,i=1;" + b64(png))
    b.send("a=t,f=100,i=1;" + b64(png))
    a.send("a=t,f=100,i=2;" + b64(png))
    assert a.codes() == ["OK", "ENOSPC"] and budget.used == len(png) * 2
    b.eng.close()
    assert budget.used == len(png)
    a.send("a=t,f=100,i=2;" + b64(png))
    assert a.codes()[-1] == "OK"
    # close 를 안 불러도(패널이 그냥 버려져도) 예산은 새지 않는다 — 살아 있는 엔진의 합으로 잰다.
    c = Rig(budget=budget)
    a.eng.close()
    c.send("a=t,f=100,i=1;" + b64(png))
    assert budget.used == len(png)
    del c
    gc.collect()
    assert budget.used == 0


def test_chunk_encoded_limit_stops_collecting():
    r = Rig()
    with patched(kittygfx, MAX_ENCODED=64):
        r.send("a=t,f=100,i=1,m=1;" + "A" * 40)
        r.send("m=1;" + "A" * 40)                # 80 > 64 → 실패 표시 · 모은 것을 놓는다
        assert r.eng.pending.parts == []
        r.send("m=1;" + "A" * 40)
        assert r.eng.pending.parts == []         # 그 뒤 조각도 안 모은다
        r.send("m=0;")
    assert r.codes() == ["EFBIG"] and r.eng.images() == {}


def test_placement_count_limit_drops_oldest():
    r = Rig()
    r.send("a=t,f=100,i=1;" + b64(make_png()))
    with patched(kittygfx, MAX_PLACEMENTS=3):
        for y in range(5):
            r.send("a=p,i=1", y=y)
    assert [p.abs_row for p in r.eng.placements()] == [2, 3, 4]


def test_image_count_limit_evicts():
    r = Rig()
    with patched(kittygfx, MAX_IMAGES=2):
        for i in (1, 2, 3):
            r.send("a=t,f=100,i=%d;" % i + b64(make_png()))
    assert sorted(r.eng.images()) == [2, 3]


# ── 스크롤 앵커 ─────────────────────────────────────────────────────────────

def test_scroll_moves_placement_up_with_the_text():
    r = Rig()
    r.send("a=T,f=100,i=1,c=2,r=2;" + b64(make_png()), y=5, scrolled=10)
    view = Ctx(lines=24, scrolled=13)            # 화면이 3줄 스크롤했다
    [(p, row)] = r.eng.visible(view)
    assert row == 2
    # 더 스크롤해 화면 위로 넘어가면 «보이는 것» 에서 빠진다(스크롤백에는 남아 있다).
    assert r.eng.visible(Ctx(lines=24, scrolled=10 + 5 + 2)) == []
    assert len(r.eng.placements()) == 1


def test_scroll_prune_releases_only_what_left_the_history():
    r = Rig()
    r.send("a=T,f=100,i=1,c=1,r=2;" + b64(make_png()), y=0, scrolled=0)   # 줄 0..1
    r.send("a=T,f=100,i=2,c=1,r=1;" + b64(make_png()), y=4, scrolled=0)   # 줄 4
    # 스크롤 6 · 스크롤백 4줄 → 바닥 = 2: 줄 0..1 은 밀려났고 줄 4 는 아직 스크롤백 안.
    assert r.eng.prune(False, scrolled=6, history_len=4) == 1
    assert [p.image_id for p in r.eng.placements()] == [2]
    assert r.eng.prune(False, scrolled=9, history_len=4) == 1
    assert r.eng.placements() == []
    assert sorted(r.eng.images()) == [1, 2]      # 그림 데이터는 남는다(다시 a=p 가능)


# ── 삭제 ────────────────────────────────────────────────────────────────────

def _three(r):
    for i, (x, y, z) in enumerate([(0, 0, 0), (10, 3, 5), (20, 6, -1)], 1):
        r.send("a=T,f=100,i=%d,c=2,r=2,z=%d;" % (i, z) + b64(make_png()), x=x, y=y)


def test_delete_all_visible_keeps_data_and_A_frees_it():
    r = Rig()
    _three(r)
    r.send("a=d")                                # 기본 d=a
    assert r.eng.placements() == [] and len(r.eng.images()) == 3
    r.send("a=p,i=1")
    r.send("a=d,d=A")
    assert r.eng.placements() == [] and r.eng.images().keys() == {2, 3}


def test_delete_by_id_cell_column_row_z():
    r = Rig()
    _three(r)
    r.send("a=d,d=i,i=1")
    assert {p.image_id for p in r.eng.placements()} == {2, 3}
    r.send("a=d,d=p,x=11,y=4")                   # 1 기준 (11,4) = 0 기준 (10,3) → 그림 2
    assert {p.image_id for p in r.eng.placements()} == {3}
    _three(r)
    r.send("a=d,d=x,x=21")
    r.send("a=d,d=y,y=1")
    assert {p.image_id for p in r.eng.placements()} == {2}
    r.send("a=d,d=z,z=5")
    assert r.eng.placements() == []
    r.send("a=d,d=I,i=2")                        # 배치가 없어도 데이터를 놓는다
    assert 2 not in r.eng.images()


def test_delete_at_cursor_respects_scroll():
    r = Rig()
    r.send("a=T,f=100,i=1,c=2,r=2;" + b64(make_png()), x=0, y=5, scrolled=0)
    r.send("a=d,d=c", x=1, y=5, scrolled=3)      # 3줄 스크롤 뒤 그림은 화면 줄 2..3
    assert len(r.eng.placements()) == 1
    r.send("a=d,d=c", x=1, y=3, scrolled=3)
    assert r.eng.placements() == []


def test_unknown_delete_is_EINVAL():
    r = Rig()
    r.send("a=d,d=w,i=1")
    assert r.codes() == ["EINVAL"]


def test_clear_display_and_reset():
    r = Rig()
    _three(r)
    r.eng.clear_display(False, scrolled=0, lines=24)
    assert r.eng.placements() == [] and len(r.eng.images()) == 3
    r.send("a=p,i=1", y=0, scrolled=0)
    r.send("a=p,i=2", y=10, scrolled=0)
    # 30줄 스크롤 → 둘 다 스크롤백. ED 2 는 화면만, ED 3 은 스크롤백까지.
    r.eng.clear_display(False, scrolled=30, lines=24)
    assert len(r.eng.placements()) == 2
    r.eng.clear_display(False, scrolled=30, lines=24, history=True)
    assert r.eng.placements() == []
    r.eng.reset()
    assert r.eng.images() == {} and r.eng.empty and r.eng.budget.used == 0


# ── alt 분리 ────────────────────────────────────────────────────────────────

def test_alt_screen_has_its_own_images_and_placements():
    r = Rig()
    r.send("a=T,f=100,i=1;" + b64(make_png()))
    r.send("a=p,i=1", alt=True)                  # main 의 그림은 alt 에서 안 보인다
    assert r.codes()[-1] == "ENOENT"
    r.send("a=T,f=100,i=1;" + b64(make_png(4, 4)), alt=True)
    assert r.eng.images(alt=True)[1].width == 4 and r.eng.images()[1].width == 2
    r.send("a=d,d=A", alt=True)                  # alt 의 삭제는 main 을 안 건드린다
    assert len(r.eng.placements()) == 1 and r.eng.images(alt=True) == {}
    r.send("a=T,f=100,i=2;" + b64(make_png()), alt=True)
    used = r.eng.used
    r.eng.drop_alt()                             # alt 이탈 = alt 층 통째로 폐기
    assert r.eng.images(alt=True) == {} and r.eng.placements(alt=True) == []
    assert len(r.eng.placements()) == 1 and r.eng.used < used


# ── 질의 ────────────────────────────────────────────────────────────────────

def test_query_is_honest_and_stores_nothing():
    r = Rig()
    r.send("a=q,i=31,s=1,v=1,f=24;AAAA")
    assert r.replies == ["\x1b_Gi=31;ENOTSUP:no graphics capable client\x1b\\"]
    r.display = True
    r.send("a=q,i=32,s=1,v=1,f=24;AAAA")
    assert r.replies[-1] == "\x1b_Gi=32;OK\x1b\\"
    r.send("a=q,i=33,s=1,v=1,f=24;!!")           # 질의도 본문을 검증한다
    assert r.codes()[-1] == "EINVAL"
    r.send("a=q,i=34,t=f,f=100;" + b64(b"/etc/passwd"))
    assert r.codes()[-1] == "EPERM"
    assert r.eng.images() == {} and r.eng.placements() == []


def test_replies_are_fixed_ascii_without_newlines():
    r = Rig()
    r.send("a=t,f=100,i=1;" + "\n\r$(reboot)")
    r.send("a=p,i=4294967295,p=7")
    for rep in r.replies:
        assert rep.isascii() and "\n" not in rep and "\r" not in rep
        assert "reboot" not in rep
    assert r.replies[-1] == "\x1b_Gi=4294967295,p=7;ENOENT:image not found\x1b\\"

# ── 배선: Pane.feed → vtparse APC → 엔진 (pytmux-793 S1 배선) ──────────────────
# 엔진만 재면 «APC 를 엔진에 넘기는 호출» 을 지워도 위 시험이 전부 통과한다(공허 통과) —
# 아래는 진짜 Pane 에 바이트를 먹여 끝까지 닿는지 잰다.

def _wpng(w=20, h=40):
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


def _wpane(rows=10, history=None):
    p = Pane(-1, -1, 40, rows, history_limit=history)
    p.pty = _Pty()
    return p


def G(keys, payload=b""):
    return b"\x1b_G" + keys + b";" + base64.b64encode(payload) + b"\x1b\\"


def _wtext(p, y):
    return "".join(p.screen.buffer[y][x].data for x in range(p.cols)).rstrip()


def test_wiring_apc_reaches_engine_and_prints_nothing():
    p = _wpane()
    p.feed(b"ab" + G(b"a=T,f=100,i=1,c=3,r=2", _wpng()) + b"cd")
    assert p.gfx is not None and list(p.gfx.images()) == [1]
    [pl] = p.gfx.placements()
    assert (pl.col, pl.abs_row, pl.cols, pl.rows) == (2, 0, 3, 2)
    # 커서는 그림 오른쪽 · 마지막 줄로: "cd" 는 줄 1, 열 5 에서.
    assert _wtext(p, 0) == "ab" and _wtext(p, 1) == "     cd"


def test_wiring_reply_goes_to_pty_and_is_split_safe():
    p = _wpane()
    data = G(b"a=q,i=31,s=1,v=1,f=24", b"\0\0\0")
    with patched(model, REPLY_TO_CHILD=True):
        for i in range(len(data)):                 # 한 바이트씩(읽기 경계 아무 데나)
            p.feed(data[i:i + 1])
    assert p.pty.out == b"\x1b_Gi=31;ENOTSUP:no graphics capable client\x1b\\"


def test_wiring_scroll_moves_and_prunes():
    p = _wpane(rows=5, history=1)
    hl = p._main.history.top.maxlen
    p.feed(b"\x1b[3;1H" + G(b"a=T,f=100,i=1,c=1,r=1,C=1", _wpng()))
    assert p.gfx.placements()[0].abs_row == 2
    p.feed(b"\x1b[5;1H" + b"\n" * 2)
    [(_, row)] = p.gfx.visible(Ctx(lines=5, scrolled=p.screen.scrolled))
    assert row == 0
    p.feed(b"\n" * (hl + 3))                       # 스크롤백 한도 밖으로
    assert len(p._main.history.top) == hl          # deque 는 maxlen 에서 멈췄다 — 카운터는 안 멈춘다
    assert p.gfx.placements() == []


def test_wiring_ed2_alt_ris():
    p = _wpane()
    p.feed(G(b"a=T,f=100,i=1,C=1", _wpng()))
    p.feed(b"\x1b[2J")
    assert p.gfx.placements() == [] and 1 in p.gfx.images()
    p.feed(b"\x1b[?1049h" + G(b"a=T,f=100,i=2,C=1", _wpng()))
    assert list(p.gfx.images(alt=True)) == [2]
    p.feed(b"\x1b[?1049l")
    assert p.gfx.images(alt=True) == {}
    p.feed(b"\x1bc")
    assert p.gfx.empty


def test_wiring_non_g_apc_and_dcs_still_dropped():
    # DCS `q`(sixel)는 S4 부터 그림이 된다(test_sixel) — 여기는 sixel 이 아닌 DCS(`$q` DECRQSS)를 쓴다.
    p = _wpane()
    p.feed(b"x\x1b_Hello\x1b\\y\x1bP$qdata\x1b\\z")
    assert _wtext(p, 0) == "xyz" and p.gfx is None


def test_wiring_oversized_apc_is_cut():
    p = _wpane()
    p.feed(b"\x1b_Ga=t,f=100,i=1;" + b"A" * ((1 << 20) + 10) + b"\x1b\\ok")
    assert p.gfx.images() == {} and _wtext(p, 0) == "ok"


def test_wiring_no_image_corpus_is_byte_identical():
    """대조군: 이미지 없는 바이트열은 배선 전후 화면이 같다 — gfx 가 생기지도 않는다."""
    p = _wpane()
    p.feed(b"hello\r\n\x1b[31mred\x1b[0m\r\n\x1b]0;t\x07\x1bPq#0;2;0;0;0\x1b\\done")
    assert p.gfx is None and _wtext(p, 2) == "done"


# ── S2: 와이어(caps `img` · img-put / img-place / img-get → img-data) ─────────────
# 뮤테이션 반증(보고에 기록): ③ 광고 검사 제거 → `test_s2_only_img_clients_*` 가 운다 ·
# flush 의 `_append_img_frames` 호출 제거 → `test_s2_flush_calls_the_img_appender`·e2e 가 운다 ·
# `_attach_reader` 의 `gfx_display_ok` 꽂기 제거 → `test_s2_attach_reader_wires_display_ok` 가 운다.

class _C:
    """`_append_img_frames` 가 읽는 칸만 가진 클라."""

    def __init__(self, caps, remote_view=False):
        self.caps = set(caps)
        self.remote_view = remote_view
        self.fold = {}
        self.fold_scroll = {}
        self._img_place = {}
        self._img_announced = set()


def _appender():
    from pytmuxlib.serverio import ServerIOMixin
    return ServerIOMixin._append_img_frames


class _FoldSelf:
    """`_append_img_frames` 가 접힌 패널에서 부르는 칸만 가진 서버(S3)."""

    @staticmethod
    def _fold_img_wire(c, pane, folded):
        from pytmuxlib.serverio import ServerIOMixin
        return ServerIOMixin._fold_img_wire(c, pane, folded)


def _frames(frames):
    import json
    out = []
    for fr in frames:
        raw = bytes(fr)
        out.append(json.loads(raw[4:].decode("utf-8")))   # 4바이트 길이 머리 + JSON
    return out


def _placed_pane():
    p = _wpane()
    p.feed(b"\x1b[3;2H" + G(b"a=T,f=100,i=7,c=4,r=2,C=1", _wpng()))
    p.render(True)
    return p


def test_s2_frame_shape_decodes():
    """시험 보조(`_frames`)가 진짜 `frame_msg` 모양을 푸는지 — 공허한 보조면 아래가 다 빈다."""
    from pytmuxlib.protocol import frame_msg
    assert _frames([frame_msg({"t": "x", "a": 1})]) == [{"t": "x", "a": 1}]


def test_s2_only_img_clients_get_frames_and_put_precedes_place():
    p = _placed_pane()
    from pytmuxlib import clientfeatures, protocol
    canon = _C(set(protocol.CLIENT_CAPS) | set(clientfeatures.caps()))   # 정본 클라의 hello 그대로
    gui = _C({"img", "cwd"})
    remote = _C({"img"}, remote_view=True)
    frames = {canon: [], gui: [], remote: []}
    _appender()(object(), frames, [canon, gui, remote], p)
    assert frames[canon] == [] and frames[remote] == [], "광고 안 한 클라·원격 보기에 그림 프레임이 갔다"
    put, place = _frames(frames[gui])
    img = p.gfx.images()[7]
    assert put == {"t": "img-put", "pane": p.id, "hash": img.hash, "fmt": 100,
                   "w": 20, "h": 40, "size": img.nbytes}
    assert place["t"] == "img-place" and place["alt"] is False
    [pl] = place["placements"]
    assert (pl["hash"], pl["col"], pl["cols"], pl["rows"]) == (img.hash, 1, 4, 2)
    assert pl["row"] - p._last_top == 2, "화면 줄 = row - top 이어야 한다"


def test_s2_unchanged_sends_nothing_and_put_is_once():
    p = _placed_pane()
    c = _C({"img"})
    frames = {c: []}
    _appender()(object(), frames, [c], p)
    assert len(frames[c]) == 2
    frames[c] = []
    _appender()(object(), frames, [c], p)
    assert frames[c] == [], "바뀐 것이 없는데 또 보냈다"
    # 같은 그림을 한 번 더 놓는다 → 배치는 바뀌었지만 메타는 이미 알렸다(img-put 없음).
    p.feed(b"\x1b[6;1H" + G(b"a=p,i=7,c=1,r=1,C=1"))
    p.render(True)
    _appender()(object(), frames, [c], p)
    [place] = _frames(frames[c])
    assert place["t"] == "img-place" and len(place["placements"]) == 2


def test_s2_delete_sends_an_empty_list_once():
    p = _placed_pane()
    c = _C({"img"})
    frames = {c: []}
    _appender()(object(), frames, [c], p)
    frames[c] = []
    p.feed(G(b"a=d,d=A"))
    _appender()(object(), frames, [c], p)
    [place] = _frames(frames[c])
    assert place["placements"] == [], "지운 배치가 클라에 남는다"
    frames[c] = []
    _appender()(object(), frames, [c], p)
    assert frames[c] == []


def test_s2_folded_pane_hides_a_placement_inside_the_fold():
    # S2 는 접힌 패널에 늘 빈 목록이었다 — S3 부터는 접힌 구간에 걸친 배치만 숨긴다
    # (`_placed_pane` 의 배치는 원본 2·3 줄 → 접힘 (0,2) 에 걸친다).
    p = _placed_pane()
    c = _C({"img"})
    c.fold = {p.id: [(0, 2)]}
    frames = {c: []}
    _appender()(_FoldSelf(), frames, [c], p)
    assert frames[c] == []          # 빈 목록은 처음부터 «보낼 것 없음»


def test_s2_wire_row_tracks_top_through_scroll_and_trim():
    """`row - top` = 화면 줄 — 스크롤해도, 스크롤백이 maxlen 에서 잘려도(카운터만 는다)."""
    p = _wpane(rows=5, history=3)
    p.feed(b"\x1b[3;1H" + G(b"a=T,f=100,i=1,c=1,r=1,C=1", _wpng()))
    p.render(True)
    assert p.gfx_wire()[0]["row"] - p._last_top == 2
    p.feed(b"\x1b[5;1H\n")
    p.render(True)
    assert p.gfx_wire()[0]["row"] - p._last_top == 1
    hl = p._main.history.top.maxlen
    p.feed(b"x" + b"\n" * hl)                   # 스크롤백이 가득 찬 뒤로도 민다
    p.render(True)
    assert len(p._main.history.top) == hl
    rows = [pl["row"] - p._last_top for pl in p.gfx_wire()]
    assert rows == [] or rows[0] < 0, rows      # 화면 위로 올라갔다(+여유 안이면 음수 줄)


def test_s2_wire_is_the_visible_layer_only():
    p = _placed_pane()
    p.feed(b"\x1b[?1049h")
    p.render(True)
    assert p.gfx_wire() == [], "alt 화면에서 main 배치가 보였다"
    p.feed(G(b"a=T,f=100,i=9,c=1,r=1,C=1", _wpng(4, 4)))
    p.render(True)
    [pl] = p.gfx_wire()
    assert pl["hash"] == p.gfx.images(alt=True)[9].hash


def test_s2_display_ok_follows_the_pane_hook():
    p = _wpane()
    p.gfx_display_ok = lambda: True
    with patched(model, REPLY_TO_CHILD=True):
        p.feed(G(b"a=q,i=31,s=1,v=1,f=24", b"\0\0\0"))
    assert p.pty.out == b"\x1b_Gi=31;OK\x1b\\"
    q = _wpane()                                 # 꽂지 않은 패널 = 정직하게 «없다»
    with patched(model, REPLY_TO_CHILD=True):
        q.feed(G(b"a=q,i=31,s=1,v=1,f=24", b"\0\0\0"))
    assert b"ENOTSUP" in q.pty.out


def test_s2_server_display_ok_counts_only_img_clients():
    from pytmuxlib.serverio import ServerIOMixin

    class S:
        clients = [_C({"cwd"}), _C({"img"}, remote_view=True)]
    assert ServerIOMixin._gfx_display_ok(S()) is False
    S.clients = S.clients + [_C({"img"})]
    assert ServerIOMixin._gfx_display_ok(S()) is True


def _calls(module, attr):
    import ast
    import inspect
    tree = ast.parse(inspect.getsource(module))
    return [n for n in ast.walk(tree) if isinstance(n, ast.Call)
            and isinstance(n.func, ast.Attribute) and n.func.attr == attr]


def test_s2_flush_calls_the_img_appender():
    """**호출 제거** 뮤테이션: 위 단위 시험은 함수만 부른다 — flush 가 부르는 자리를 센다.
    둘이다: 활성 창의 트리 패널 · 라이브 팝업 패널(S2 나머지 ③)."""
    from pytmuxlib import serverio
    calls = _calls(serverio, "_append_img_frames")
    assert len(calls) == 2
    import ast
    targets = [ast.unparse(c.args[2]) for c in calls]
    assert "pu['pane']" in targets, f"팝업 패널의 그림 배치를 안 보낸다: {targets}"


def test_s2_attach_reader_wires_display_ok():
    import inspect
    from pytmuxlib.serverpty import ServerPtyMixin
    src = inspect.getsource(ServerPtyMixin._attach_reader)
    assert "pane.gfx_display_ok = self._gfx_display_ok" in src


def test_s2_canon_client_does_not_advertise_img():
    """허용 갈림 ⓑ — 정본 TUI 는 픽셀을 못 그린다. 광고하면 질의에 «지원» 이 나가 유령 그림이 된다."""
    from pytmuxlib import clientfeatures, protocol
    assert "img" not in set(protocol.CLIENT_CAPS) | set(clientfeatures.caps())


async def test_s2_end_to_end_place_then_get_bytes():
    """실 서버 flush 루프 → img-put·img-place, img-get → img-data 조각을 이어 붙이면 원래 PNG.
    대조군: 같은 서버에 광고 없이 붙은 클라는 그림 프레임을 하나도 안 받는다."""
    import asyncio
    import contextlib
    import time as _time

    from pytmuxlib import ipc
    from pytmuxlib.model import Pane as _Pane, Tab, Window
    from pytmuxlib.protocol import PROTO_VERSION, read_msg, write_msg

    png = _wpng(70, 30)
    srv, task, sock = await harness.server_only()
    writers = []
    try:
        sess = srv.ensure_default_session(80, 24)
        pane = _Pane(pid=0, fd=-1, cols=80, rows=24)
        sess.tabs.append(Tab(1, "img", Window(pane)))
        sess.active_index = len(sess.tabs) - 1

        async def connect(caps):
            r, w = await ipc.open_connection(sock)
            writers.append(w)
            await write_msg(w, {"t": "hello", "proto": PROTO_VERSION, "cols": 80, "rows": 24,
                                "token": srv.auth_token, "caps": caps})
            return r, w

        r_gui, w_gui = await connect(["img"])
        r_tui, _ = await connect(["cwd", "clipboard", "alert"])
        pane.feed(b"\x1b[2;3H" + G(b"a=T,f=100,i=5,c=7,r=3,C=1", png))

        async def collect(reader, until, budget=5.0):
            got = []
            end = _time.monotonic() + budget
            while _time.monotonic() < end and not until(got):
                try:
                    m = await asyncio.wait_for(read_msg(reader), max(0.01, end - _time.monotonic()))
                except asyncio.TimeoutError:
                    break
                if m is None:
                    break
                got.extend(m.get("frames") or ([m] if m.get("t") else []))
            return got

        def has(kind):
            return lambda got: any(f.get("t") == kind for f in got)

        got = await collect(r_gui, has("img-place"))
        puts = [f for f in got if f.get("t") == "img-put"]
        places = [f for f in got if f.get("t") == "img-place"]
        assert puts and places, [f.get("t") for f in got]
        h = puts[0]["hash"]
        assert places[-1]["pane"] == pane.id and places[-1]["placements"][0]["hash"] == h
        assert places[-1]["placements"][0]["col"] == 2

        await write_msg(w_gui, {"t": "img-get", "hash": h})
        datas = await collect(r_gui, lambda g: sum(
            len(base64.b64decode(f["data"])) for f in g if f.get("t") == "img-data") >= len(png))
        chunks = sorted((f["off"], base64.b64decode(f["data"]))
                        for f in datas if f.get("t") == "img-data")
        assert b"".join(c for _o, c in chunks) == png
        assert all(f["total"] == len(png) for f in datas if f.get("t") == "img-data")

        tui = await collect(r_tui, lambda g: False, budget=0.5)
        assert not [f for f in tui if str(f.get("t", "")).startswith("img-")], \
            "광고 안 한 클라에 그림 프레임이 갔다"
    finally:
        for w in writers:
            with contextlib.suppress(Exception):
                w.close()
        await harness.teardown(srv, task, sock)


# ── S2 나머지: 셀 픽셀 크기 보고(hello/resize `cw`·`ch`) ──────────────────────────────
# 뮤테이션 반증(보고에 기록): 엔진의 `self.cell_px()` 를 DEFAULT 로 되돌림 → `*_placement_math`
# 가 운다 · `_on_winop` 훅 꽂기 제거 → `*_winop_*` 가 운다 · `_notify_winsize` 의 픽셀 인자 제거 →
# `*_renotifies_*` 가 운다 · 넛지의 `_pixels` 제거 → `*_nudge_keeps_pixels` 가 운다 · `_layout_msg`
# 의 `_apply_cell_px` 제거 → e2e 가 운다 · ptyhost 의 `px` 읽기 제거 → `*_ptyhost_*` 가 운다.

def test_cell_px_of_takes_only_a_sane_pair():
    from pytmuxlib.serverio import _cell_px_of
    assert _cell_px_of({"cw": 9, "ch": 18}) == (9, 18)
    assert _cell_px_of({}) is None                              # 정본 TUI 의 hello
    assert _cell_px_of({"cw": 9}) is None                       # 반쪽은 통째로 버린다
    assert _cell_px_of({"cw": True, "ch": 18}) is None          # bool 은 정수가 아니다
    assert _cell_px_of({"cw": 9.5, "ch": 18}) is None
    assert _cell_px_of({"cw": 0, "ch": 18}) is None
    assert _cell_px_of({"cw": 9, "ch": 513}) is None
    assert _cell_px_of({"cw": "9", "ch": "18"}) is None


def test_cell_px_drives_the_placement_math():
    """c/r 없는 배치의 셀 수 = 그림 픽셀 ÷ 셀 픽셀. 대조군: 아무도 안 알렸으면 10×20(종전)."""
    p = _wpane()
    p.feed(G(b"a=T,f=100,i=1,C=1", _wpng(40, 80)))
    [pl] = p.gfx.placements()
    assert (pl.cols, pl.rows) == (4, 4), "기본 셀(10×20) 산수가 아니다"
    q = _wpane()
    q.set_cell_px((20, 40))
    q.feed(G(b"a=T,f=100,i=1,C=1", _wpng(40, 80)))
    [pl] = q.gfx.placements()
    assert (pl.cols, pl.rows) == (2, 2), "알린 셀 크기로 셈하지 않았다"


def test_winop_14t_16t_answer_only_when_the_cell_size_is_known():
    p = _wpane(rows=10)                 # 40×10
    with patched(model, REPLY_TO_CHILD=True):
        p.feed(b"\x1b[16t\x1b[14t")
        assert p.pty.out == b"", "셀 크기를 모르는데 지어내 답했다"
        p.set_cell_px((9, 18))
        p.feed(b"\x1b[16t")
        assert p.pty.out == b"\x1b[6;18;9t"
        p.pty.out = b""
        p.feed(b"\x1b[14t")
        assert p.pty.out == b"\x1b[4;180;360t"            # 10줄×18 · 40칸×9
        p.pty.out = b""
        p.feed(b"\x1b[18t\x1b[?16t\x1b[8;5;5t")           # 다른 질의·사적 마커·창 조작 = 무응답
        assert p.pty.out == b""
    assert _wtext(p, 0) == "", "질의가 글자로 샜다"


def test_winop_has_no_reply_on_windows_conpty():
    """ConPTY 패널에는 답하지 않는다(`REPLY_TO_CHILD` — 응답이 타이핑으로 샌다)."""
    p = _wpane()
    p.set_cell_px((9, 18))
    with patched(model, REPLY_TO_CHILD=False):
        p.feed(b"\x1b[16t")
    assert p.pty.out == b""


class _SizePty(_Pty):
    def __init__(self):
        super().__init__()
        self.sizes = []

    def set_winsize(self, rows, cols, pixels=None):
        self.sizes.append((rows, cols, pixels))


def test_set_cell_px_renotifies_the_pty_with_pixels():
    p = _wpane(rows=10)
    p.pty = _SizePty()
    p.set_cell_px((9, 18))
    assert p.pty.sizes == [(10, 40, (360, 180))]
    p.set_cell_px((9, 18))
    assert len(p.pty.sizes) == 1, "같은 값인데 pty 를 또 흔들었다(SIGWINCH)"
    p.resize(50, 12)
    assert p.pty.sizes[-1] == (12, 50, (450, 216)), "크기가 바뀌면 픽셀도 따라가야 한다"
    p.set_cell_px(None)
    assert p.pty.sizes[-1] == (12, 50, None), "모르게 되면 픽셀 칸을 0 으로(두 인자 호출)"


def test_pack_winsize_carries_pixels_and_clamps():
    from pytmuxlib.protocol import pack_winsize
    assert struct.unpack("HHHH", pack_winsize(24, 80)) == (24, 80, 0, 0)
    assert struct.unpack("HHHH", pack_winsize(24, 80, 720, 432)) == (24, 80, 720, 432)
    assert struct.unpack("HHHH", pack_winsize(0, 0, -5, 1 << 20)) == (1, 1, 0, 0xFFFF)


def test_unix_pty_set_winsize_puts_pixels_into_tiocswinsz():
    """POSIX 백엔드가 실제로 ioctl 에 픽셀을 싣는가 — fcntl/termios 를 가짜로 끼워 OS 를 안 탄다."""
    import sys
    import types
    from pytmuxlib import pty_backend
    calls = []
    fake_fcntl = types.SimpleNamespace(ioctl=lambda fd, req, buf: calls.append((fd, req, buf)))
    fake_termios = types.SimpleNamespace(TIOCSWINSZ=0x5414)
    saved = {k: sys.modules.get(k) for k in ("fcntl", "termios")}
    sys.modules["fcntl"], sys.modules["termios"] = fake_fcntl, fake_termios
    try:
        pty = pty_backend._UnixPty.__new__(pty_backend._UnixPty)
        pty._fd = 7
        pty.set_winsize(24, 80, (720, 432))
        pty.set_winsize(24, 80)
    finally:
        for k, v in saved.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v
    assert [struct.unpack("HHHH", c[2]) for c in calls] == [(24, 80, 720, 432), (24, 80, 0, 0)]


def test_pending_pty_replays_pixels():
    from pytmuxlib import pty_backend
    pend = pty_backend.PendingPty(on_overflow=None)
    pend.set_winsize(24, 80, (720, 432))
    target = _SizePty()
    pend.activate(target)
    assert target.sizes == [(24, 80, (720, 432))]


def test_remote_pty_resize_frame_carries_px():
    from pytmuxlib import ptyhostclient
    sent = []
    client = ptyhostclient.PtyHostClient.__new__(ptyhostclient.PtyHostClient)
    client._send = lambda raw: sent.append(raw)
    client.resize(3, 80, 24, pixels=(720, 432))
    client.resize(3, 80, 24)
    import json
    msgs = [json.loads(bytes(r)[r.index(b"{"):].decode("utf-8")) for r in sent]
    assert msgs[0]["px"] == [720, 432] and "px" not in msgs[1]


async def test_ptyhost_resize_applies_px_and_ignores_garbage():
    from pytmuxlib import ptyhost
    host = ptyhost.PtyHost()
    fake = _SizePty()
    host.panes[1] = ptyhost._PaneEntry(1, fake, 80, 24, 0)
    await host._on_control({"op": "resize", "pane": 1, "cols": 90, "rows": 30,
                            "px": [810, 540]}, None)
    await host._on_control({"op": "resize", "pane": 1, "cols": 90, "rows": 30,
                            "px": ["x", True]}, None)
    await host._on_control({"op": "resize", "pane": 1, "cols": 90, "rows": 30}, None)
    assert fake.sizes == [(30, 90, (810, 540)), (30, 90, None), (30, 90, None)]


def test_nudge_keeps_pixels():
    """리드로 넛지(hello 직후 `_induce_redraw_all` 이 부른다)가 픽셀 칸을 0 으로 되돌리지 않는다."""
    from pytmuxlib import pty_backend
    from pytmuxlib.serverpersist import ServerPersistMixin
    p = _wpane(rows=10)
    p.pty = _SizePty()
    p.set_cell_px((9, 18))
    p.pty.sizes.clear()

    class S(ServerPersistMixin):
        loop = None
    with patched(pty_backend, IS_WINDOWS=False):
        S()._nudge_winsize(p)            # POSIX: 한 줄 줄였다가 곧바로 되돌린다
    assert p.pty.sizes == [(9, 40, (360, 162)), (10, 40, (360, 180))], p.pty.sizes


def test_nudge_restore_on_a_remote_pty_mid_switch_keeps_pixels():
    """원격 pty-host 패널의 탭 전환 넛지 복원(``switch=`` 갈래)도 픽셀 칸을 싣는다."""
    from pytmuxlib.ptyhostclient import _RemotePtyProcess
    from pytmuxlib.serverpersist import ServerPersistMixin
    calls = []

    class _R(_RemotePtyProcess):
        def __init__(self):
            pass

        def set_winsize(self, rows, cols, pixels=None, *, switch=None):
            calls.append((rows, cols, pixels, switch))
    p = _wpane(rows=10)
    p.set_cell_px((9, 18))
    p.pty = _R()
    wait = (7, 0.5)
    p._switch_wait = wait
    ServerPersistMixin._nudge_restore(p, p.pty, None, wait)
    assert calls == [(10, 40, (360, 180), 7)], calls


def test_fd_fallback_carries_pixels():
    """pty 객체가 없는 렌더 전용 패널의 fd 폴백도 픽셀 칸을 싣는다."""
    from pytmuxlib import model
    calls = []
    p = _wpane(rows=10)
    p.pty = None
    p.master_fd = 5
    with patched(model, set_winsize=lambda *a: calls.append(a)):
        p.set_cell_px((9, 18))
    p.master_fd = -1                     # 가짜 fd 를 누가 닫으려 들지 않게
    assert calls == [(5, 10, 40, 360, 180)], calls


class _SC:
    """`_session_cell_px` 가 읽는 칸만 가진 클라."""

    def __init__(self, sess, px, at, remote=None):
        self.session, self.cell_px, self.last_active, self.remote_view = sess, px, at, remote


def test_session_cell_px_is_the_latest_reporting_client_and_reaches_every_pane():
    from pytmuxlib.model import Session, Tab, Window
    from pytmuxlib.serverio import ServerIOMixin
    a, b = _wpane(), _wpane()
    sess = Session("s", a)
    sess.tabs.append(Tab(2, "b", Window(b)))
    pop = _wpane()
    sess.popup = {"pane": pop}

    class S(ServerIOMixin):
        pass
    srv = S()
    srv.clients = [_SC(sess, None, 9.0), _SC(sess, (9, 18), 1.0), _SC(sess, (12, 24), 2.0),
                   _SC(sess, (50, 50), 99.0, remote="up"), _SC(object(), (7, 7), 50.0)]
    assert srv._session_cell_px(sess) == (12, 24), "기준이 «가장 최근에 조작한, 알린 클라» 가 아니다"
    srv._apply_cell_px(sess)
    assert a.cell_px == b.cell_px == pop.cell_px == (12, 24), "뒷탭·팝업까지 안 닿았다"
    srv.clients = [_SC(sess, None, 9.0)]
    assert srv._session_cell_px(sess) is None
    srv._apply_cell_px(sess)
    assert a.cell_px is None


def test_layout_and_input_apply_the_cell_px():
    """**호출 제거** 뮤테이션: 배치(새 패널·뒷탭·팝업 포함)와 입력(기준 클라가 바뀜) 두 자리."""
    import inspect
    from pytmuxlib.serverio import ServerIOMixin
    assert "self._apply_cell_px(sess)" in inspect.getsource(ServerIOMixin._layout_msg)
    from pytmuxlib import serverio
    assert len(_calls(serverio, "_apply_cell_px")) == 2


async def test_cell_px_end_to_end_hello_then_resize():
    """실 서버: GUI 가 hello 에 `cw`·`ch` 를 실으면 패널이 그 크기를 받고, resize 가 바꾸고, 칸
    없는 resize 는 안 지운다. 대조군: 광고 없는 TUI 만 붙은 세션은 None(픽셀 0)."""
    import asyncio
    import contextlib
    import time as _time

    from pytmuxlib import ipc
    from pytmuxlib.model import Pane as _Pane, Tab, Window
    from pytmuxlib.protocol import PROTO_VERSION, read_msg, write_msg

    srv, task, sock = await harness.server_only()
    writers = []
    try:
        sess = srv.ensure_default_session(80, 24)
        pane = _Pane(pid=0, fd=-1, cols=80, rows=24)
        sess.tabs.append(Tab(1, "img", Window(pane)))
        sess.active_index = len(sess.tabs) - 1

        async def until_layout(reader, budget=5.0):
            end = _time.monotonic() + budget
            while _time.monotonic() < end:
                try:
                    m = await asyncio.wait_for(read_msg(reader), max(0.01, end - _time.monotonic()))
                except asyncio.TimeoutError:
                    return False
                if m is None:
                    return False
                if m.get("t") == "layout":
                    return True
            return False

        r_tui, w_tui = await ipc.open_connection(sock)
        writers.append(w_tui)
        await write_msg(w_tui, {"t": "hello", "proto": PROTO_VERSION, "cols": 80, "rows": 24,
                                "token": srv.auth_token, "caps": ["cwd"]})
        assert await until_layout(r_tui)
        assert pane.cell_px is None, "아무도 안 알렸는데 셀 크기가 섰다"

        r_gui, w_gui = await ipc.open_connection(sock)
        writers.append(w_gui)
        await write_msg(w_gui, {"t": "hello", "proto": PROTO_VERSION, "cols": 80, "rows": 24,
                                "token": srv.auth_token, "caps": ["img"], "cw": 15, "ch": 30})
        assert await until_layout(r_gui)
        assert pane.cell_px == (15, 30)
        await write_msg(w_gui, {"t": "resize", "cols": 80, "rows": 24, "cw": 18, "ch": 36})
        assert await until_layout(r_gui)
        assert pane.cell_px == (18, 36)
        await write_msg(w_gui, {"t": "resize", "cols": 80, "rows": 24})
        assert await until_layout(r_gui)
        assert pane.cell_px == (18, 36), "칸 없는 resize 가 알린 값을 지웠다"
    finally:
        for w in writers:
            with contextlib.suppress(Exception):
                w.close()
        await harness.teardown(srv, task, sock)


# ── S3: 접힌 패널 · 원격 중계 · 재시작 영속 · 유니코드 플레이스홀더 거절 ────────────────
# 뮤테이션 반증(보고에 기록): `_append_img_frames` 의 `_fold_img_wire` 호출 제거 → `*_fold_*` 가
# 운다 · 리더의 `_relay_img_frame` 호출 제거 → `*_reader_routes_*`·e2e 가 운다 · `img-get` 릴레이
# 호출 제거 → `*_dispatch_relays_img_get` 가 운다 · `_handle_img_get` 의 표식 되돌림 제거 →
# `*_echoes_the_req_token` 이 운다 · `export_state` 의 `gfx` 싣기/`import_state` 의 복원 호출 제거 →
# `*_restart_*` 가 운다 · 메타 캐시 앞붙임 제거 → `*_late_viewer_*` 가 운다.

def _fold_pane():
    """10줄 패널 · 원본 5 줄 · 열 2 에 2×1 그림(이력 없음 → 원본 행 = 화면 줄)."""
    p = _wpane()
    p.feed(b"\x1b[6;3H" + G(b"a=T,f=100,i=7,c=2,r=1,C=1", _wpng()))
    p.render(True)
    return p


def _fold_wire(p, folded, scroll=0):
    from pytmuxlib.serverio import ServerIOMixin
    c = _C({"img"})
    c.fold = {p.id: folded}
    if scroll:
        c.fold_scroll = {p.id: scroll}
    return ServerIOMixin._fold_img_wire(c, p, folded)


def test_s3_fold_moves_the_row_to_display_coords():
    p = _fold_pane()
    [plain] = p.gfx_wire()
    assert plain["row"] == 5
    # 위의 (1..3) 을 접으면 표시 행은 (0)(1..3)(4)(5)… → 원본 5 는 표시 행 3. top = 0.
    [pl] = _fold_wire(p, [(1, 3)])
    assert pl["row"] == 3 and pl["col"] == 2 and pl["hash"] == plain["hash"]
    # 대조군: 그림 **아래**를 접으면 줄이 그대로다.
    [pl] = _fold_wire(p, [(7, 8)])
    assert pl["row"] == 5


def test_s3_fold_hides_what_the_fold_covers_or_cuts():
    p = _fold_pane()
    assert _fold_wire(p, [(4, 6)]) == [], "접힌 구간 안의 그림이 보였다"
    # 두 줄짜리 그림이 접힌 구간에 **걸치면** 숨긴다(줄이 이어지지 않는다).
    q = _wpane()
    q.feed(b"\x1b[5;1H" + G(b"a=T,f=100,i=1,c=1,r=2,C=1", _wpng()))
    q.render(True)
    assert _fold_wire(q, [(5, 6)]) == []
    assert len(_fold_wire(q, [(6, 7)])) == 1 and _fold_wire(q, [(6, 7)])[0]["row"] == 4


def test_s3_fold_row_follows_the_viewport_with_history():
    """스크롤백이 있는 패널: 접힌 뷰의 `top` = 뷰포트 첫 표시 행의 원본 행 — 클라 산수 `row - top`
    이 화면 줄이 되는지(`_screen_frame` 의 접힘 갈래와 같은 뷰포트를 재는지)."""
    from pytmuxlib import foldview
    p = _wpane(rows=5)
    p.feed(b"\r\n".join(b"L%d" % i for i in range(12)))      # 스크롤백 7줄 + 화면 5줄
    p.feed(b"\x1b[4;1H" + G(b"a=T,f=100,i=1,c=1,r=1,C=1", _wpng()))
    p.render(True)
    live = len(p._main.history.top)
    raw = live + 3
    folded = [(2, 4)]
    [pl] = _fold_wire(p, folded)
    dmap = foldview.fold_map(live + 5, folded)
    first, mapping = foldview.viewport(dmap, 5, 0)
    top = mapping[0][0]
    y = pl["row"] - top
    assert mapping[y] == (raw, raw), (pl, mapping)       # 클라가 그릴 화면 줄 = 그 원본 행


def test_s3_append_calls_the_fold_wire():
    """**호출 제거** 뮤테이션: 접힌 패널 갈래가 `_fold_img_wire` 를 부르는지(빈 목록 회귀 방지)."""
    import inspect
    from pytmuxlib.serverio import ServerIOMixin
    src = inspect.getsource(ServerIOMixin._append_img_frames)
    assert "self._fold_img_wire(c, pane, folded)" in src
    p = _fold_pane()
    c = _C({"img"})
    c.fold = {p.id: [(1, 3)]}
    frames = {c: []}
    _appender()(_FoldSelf(), frames, [c], p)
    put, place = _frames(frames[c])
    assert put["t"] == "img-put" and place["placements"][0]["row"] == 3


# ── 원격 중계 ──

def test_s3_relay_frame_shapes():
    from pytmuxlib.serverremote import _REMOTE_IMG_PLACEMENTS_MAX, _relay_frame_ok
    put = {"pane": 3, "hash": "ab12", "fmt": 100, "w": 2, "h": 2, "size": 9}
    assert _relay_frame_ok("img-put", put)
    for bad in ({**put, "hash": "a/b"}, {**put, "w": 0}, {**put, "w": 5000},
                {**put, "pane": "x"}, {k: v for k, v in put.items() if k != "size"},
                {**put, "size": True}):
        assert not _relay_frame_ok("img-put", bad), bad
    place = {"pane": 3, "alt": False, "placements": [{"hash": "ab12", "row": 1}]}
    assert _relay_frame_ok("img-place", place)
    assert not _relay_frame_ok("img-place", {**place, "placements": "x"})
    assert not _relay_frame_ok("img-place", {**place, "placements": [{"row": 1}]})
    assert not _relay_frame_ok("img-place", {
        **place, "placements": [{"hash": "a"}] * (_REMOTE_IMG_PLACEMENTS_MAX + 1)})
    data = {"hash": "ab12", "off": 0, "total": 3, "data": "AQID"}
    assert _relay_frame_ok("img-data", data)
    assert not _relay_frame_ok("img-data", {**data, "data": "A" * 200_000})
    assert not _relay_frame_ok("img-data", {**data, "off": -1})


class _Relay:
    """`_relay_img_frame` 이 읽는 칸만 가진 하류 서버."""

    def __init__(self, clients):
        self.clients = clients
        self.sent = {}

    async def _send_frames_to(self, c, frames):
        self.sent.setdefault(c, []).extend(_frames(frames))
        return True


class _Link:
    host = "up"

    def __init__(self):
        self.img_meta = {}


async def test_s3_relay_img_frames_go_to_img_viewers_of_that_link_only():
    from pytmuxlib.serverremote import ServerRemoteMixin
    relay = ServerRemoteMixin._relay_img_frame
    viewer = _C({"img"}, remote_view="up")
    tui = _C({"cwd"}, remote_view="up")            # 광고 안 함
    local = _C({"img"})                            # 로컬을 본다
    other = _C({"img"}, remote_view="elsewhere")   # 다른 링크를 본다
    s, link = _Relay([viewer, tui, local, other]), _Link()
    put = {"t": "img-put", "pane": 9, "hash": "h1", "fmt": 24, "w": 1, "h": 1, "size": 3}
    await relay(s, link, "img-put", put, None)
    assert s.sent == {viewer: [put]}
    assert link.img_meta == {"h1": put}
    place = {"t": "img-place", "pane": 9, "alt": False, "placements": [{"hash": "h1", "row": 0}]}
    await relay(s, link, "img-place", place, None)
    assert s.sent[viewer] == [put, place], "이미 알린 메타를 또 붙였다"
    assert set(s.sent) == {viewer}


async def test_s3_relay_late_viewer_gets_the_cached_meta_before_the_place():
    """상류는 링크에 메타를 한 번만 보낸다 — 나중에 들어온 보는 클라는 하류 캐시로 받는다."""
    from pytmuxlib.serverremote import ServerRemoteMixin
    relay = ServerRemoteMixin._relay_img_frame
    first = _C({"img"}, remote_view="up")
    s, link = _Relay([first]), _Link()
    put = {"t": "img-put", "pane": 9, "hash": "h1", "fmt": 24, "w": 1, "h": 1, "size": 3}
    await relay(s, link, "img-put", put, None)
    late = _C({"img"}, remote_view="up")
    s.clients.append(late)
    place = {"t": "img-place", "pane": 9, "alt": False, "placements": [{"hash": "h1", "row": 0}]}
    await relay(s, link, "img-place", place, None)
    assert s.sent[late] == [put, place], s.sent.get(late)
    assert s.sent[first] == [put, place]


async def test_s3_relay_img_data_follows_the_req_token():
    from pytmuxlib.serverremote import ServerRemoteMixin
    relay = ServerRemoteMixin._relay_img_frame
    a, b = _C({"img"}, remote_view="up"), _C({"img"}, remote_view="up")
    s, link = _Relay([a, b]), _Link()
    data = {"t": "img-data", "hash": "h1", "off": 0, "total": 3, "data": "AQID"}
    await relay(s, link, "img-data", data, id(b))
    assert list(s.sent) == [b], "청하지 않은 클라에 바이트가 갔다"
    s.sent.clear()
    await relay(s, link, "img-data", data, None)       # 옛 상류(표식 없음) = 광고한 보는 클라 전체
    assert set(s.sent) == {a, b}


async def test_s3_remote_viewer_img_get_is_relayed_with_its_token():
    from pytmuxlib.serverremote import ServerRemoteMixin
    wrote, spawned = [], []

    class S:
        def __init__(self, link):
            self.link = link

        def _remote_link_for(self, c):
            return self.link

        async def _link_write(self, link, msg):
            wrote.append(msg)

        def _spawn(self, coro, _name):
            spawned.append(coro)            # 시험이 직접 기다린다(고정 대기 없이)

    async def drain():
        while spawned:
            await spawned.pop(0)

    go = ServerRemoteMixin.remote_relay_img_get
    c = _C({"img"}, remote_view="up")
    assert go(S(_Link()), c, {"t": "img-get", "hash": "h1"}) is True
    await drain()
    assert wrote == [{"t": "img-get", "hash": "h1", "_req_token": id(c)}]
    wrote.clear()
    assert go(S(_Link()), _C({"cwd"}, remote_view="up"), {"hash": "h1"}) is True   # 광고 안 함
    assert go(S(_Link()), c, {"hash": "../x"}) is True                              # 모양 틀림
    await drain()
    assert wrote == []
    assert go(S(None), c, {"hash": "h1"}) is False       # 링크가 막 죽었다 → 로컬 폴백


async def test_s3_upstream_echoes_the_req_token_on_img_data():
    from pytmuxlib.serverio import ServerIOMixin
    p = _placed_pane()
    img = p.gfx.images()[7]
    out = []

    class S:
        IMG_CHUNK = ServerIOMixin.IMG_CHUNK

        def _img_lookup(self, c, h):
            return img if h == img.hash else None

        async def _send_to(self, c, msg):
            out.append(msg)
            return True

    c = _C({"img"})
    await ServerIOMixin._handle_img_get(S(), c, {"hash": img.hash, "_req_token": 4242})
    assert out and all(m.get("_req_token") == 4242 for m in out)
    out.clear()
    await ServerIOMixin._handle_img_get(S(), c, {"hash": img.hash})       # 대조군: 로컬 클라
    assert out and all("_req_token" not in m for m in out)
    out.clear()
    await ServerIOMixin._handle_img_get(S(), c, {"hash": img.hash, "_req_token": "x"})
    assert out and all("_req_token" not in m for m in out), "정수 아닌 표식을 되돌려 보냈다"


def test_s3_reader_routes_and_dispatch_relays_img_get():
    """**호출 제거** 뮤테이션: 리더가 `img-*` 를 `_relay_img_frame` 으로 보내는 자리 · 클라 디스패치가
    원격 보기의 `img-get` 을 릴레이하는 자리 · 링크 hello 가 `img` 를 싣는 자리."""
    import inspect
    from pytmuxlib import serverio
    from pytmuxlib.serverremote import ServerRemoteMixin
    assert "await self._relay_img_frame(link, t, msg, req_token)" in \
        inspect.getsource(ServerRemoteMixin._remote_reader)
    assert len(_calls(serverio, "remote_relay_img_get")) == 1
    assert '{"img"}' in inspect.getsource(ServerRemoteMixin.remote_attach)


async def test_s3_remote_view_end_to_end_place_then_get_bytes():
    """실 서버 둘(A = 하류 · B = 상류, 실 소켓 직결): B 패널의 그림이 A 의 원격 보기 GUI 에
    `img-put`·`img-place` 로 오고, `img-get` 이 B 로 릴레이돼 바이트가 그대로 돌아온다.
    B 는 탭을 고르기 **전**에 링크에 메타를 이미 보냈다 — A 의 캐시가 그것을 붙여야 한다.
    대조군: 같은 A 에 광고 없이 붙어 같은 원격 탭을 보는 클라는 그림 프레임을 하나도 안 받는다."""
    import asyncio
    import contextlib
    import time as _time

    from pytmuxlib import ipc
    from pytmuxlib.model import Pane as _Pane, Tab, Window
    from pytmuxlib.protocol import PROTO_VERSION, read_msg, write_msg

    png = _wpng(30, 30)
    srvA, taskA, sockA = await harness.server_only()
    srvB, taskB, sockB = await harness.server_only()
    writers = []
    try:
        sessB = srvB.ensure_default_session(80, 24)
        pane = _Pane(pid=0, fd=-1, cols=80, rows=24)
        sessB.tabs.append(Tab(1, "img", Window(pane)))
        sessB.active_index = len(sessB.tabs) - 1
        pane.feed(b"\x1b[2;3H" + G(b"a=T,f=100,i=5,c=7,r=3,C=1", png))
        srvA.ensure_default_session(80, 24)

        async def connect(caps):
            r, w = await ipc.open_connection(sockA)
            writers.append(w)
            await write_msg(w, {"t": "hello", "proto": PROTO_VERSION, "cols": 80, "rows": 24,
                                "token": srvA.auth_token, "caps": caps})
            return r, w

        async def collect(reader, until, budget=8.0):
            got = []
            end = _time.monotonic() + budget
            while _time.monotonic() < end and not until(got):
                try:
                    m = await asyncio.wait_for(read_msg(reader), max(0.01, end - _time.monotonic()))
                except asyncio.TimeoutError:
                    break
                if m is None:
                    break
                got.extend(m.get("frames") or ([m] if m.get("t") else []))
            return got

        def has(pred):
            return lambda got: any(pred(f) for f in got)

        r_gui, w_gui = await connect(["img"])
        r_tui, w_tui = await connect(["cwd"])
        st = await collect(r_gui, has(lambda f: f.get("t") == "status"))
        n_local = len([f for f in st if f.get("t") == "status"][-1]["windows"])
        await write_msg(w_gui, {"t": "cmd", "action": "remote_attach", "endpoint": sockB})
        merged = await collect(r_gui, has(lambda f: f.get("t") == "status" and sum(
            w["name"].startswith("⇄") for w in f["windows"]) == 2))
        assert merged, "원격 탭이 병합되지 않았다"
        link = next(iter(srvA._remotes_dict().values()))
        # 상류는 우리(링크)를 `img` 광고 클라로 본다 — 탭을 고르기 전에 메타가 이미 왔다.
        assert await harness.wait_for(lambda: link.img_meta, timeout=8.0), \
            "상류가 링크에 메타를 안 보냈다(링크 hello 가 `img` 를 광고하나)"
        target = n_local + 1                         # B 의 두 번째 탭(그림 탭)
        for w in (w_gui, w_tui):
            await write_msg(w, {"t": "cmd", "action": "select_window", "index": target})
        got = await collect(r_gui, has(lambda f: f.get("t") == "img-place"
                                       and f.get("pane") == pane.id and f["placements"]))
        puts = [f for f in got if f.get("t") == "img-put"]
        places = [f for f in got if f.get("t") == "img-place" and f.get("pane") == pane.id]
        assert puts and places, [f.get("t") for f in got]
        h = puts[0]["hash"]
        assert places[-1]["placements"][0]["hash"] == h
        assert places[-1]["placements"][0]["col"] == 2

        await write_msg(w_gui, {"t": "img-get", "hash": h})
        datas = await collect(r_gui, lambda g: sum(
            len(base64.b64decode(f["data"])) for f in g if f.get("t") == "img-data") >= len(png))
        chunks = sorted((f["off"], base64.b64decode(f["data"]))
                        for f in datas if f.get("t") == "img-data")
        assert b"".join(c for _o, c in chunks) == png
        assert not any("_req_token" in f for f in datas), "라우팅 표식이 클라까지 샜다"

        tui = await collect(r_tui, lambda g: False, budget=0.5)
        assert any(f.get("t") == "layout" for f in tui), "대조군이 원격 탭을 안 봤다"
        assert not [f for f in tui if str(f.get("t", "")).startswith("img-")], \
            "광고 안 한 클라에 그림 프레임이 갔다"
    finally:
        for w in writers:
            with contextlib.suppress(Exception):
                w.close()
        await harness.teardown(srvA, taskA, sockA)
        await harness.teardown(srvB, taskB, sockB)


# ── 재시작 영속 ──

def test_s3_restart_round_trip_keeps_images_next_to_the_same_text():
    p = _wpane(rows=5)
    p.feed(b"\r\n".join(b"L%d" % i for i in range(9)))       # 스크롤백 4 + 화면 5
    p.feed(b"\x1b[2;4H" + G(b"a=T,f=100,i=7,I=0,c=2,r=1,C=1,z=-1,p=3", _wpng()))
    p.feed(b"\x1b[1;1H" + G(b"a=t,f=24,s=1,v=1,i=8", b"\x01\x02\x03"))   # 저장만 한 그림
    p.render(True)
    before = p.gfx.placements()[0]
    srow = before.abs_row - p._main.scrolled
    d = p.export_state()
    import json
    d = json.loads(json.dumps(d))                             # 상태 파일은 JSON 이다
    assert "gfx" in d
    q = _wpane(rows=5)
    q.import_state(d)
    assert q.gfx is not None and set(q.gfx.images()) == {7, 8}
    assert q.gfx.images()[7].data == p.gfx.images()[7].data
    [after] = q.gfx.placements()
    assert after.abs_row - q._main.scrolled == srow, "화면 기준 줄이 어긋났다"
    assert (after.col, after.cols, after.rows, after.z, after.pid) == (3, 2, 1, -1, 3)
    # 같은 글 옆이다: 그 줄의 글이 같다.
    y = srow
    assert _wtext(q, y) == _wtext(p, y)
    # 되살린 패널에서 앱이 같은 id 로 지울 수 있다(id 가 보존됐다).
    q.feed(G(b"a=d,d=I,i=7"))
    assert 7 not in q.gfx.images()


def test_s3_restart_alt_layer_survives_reentry():
    p = _wpane(rows=5)
    p.feed(b"\x1b[?1049h\x1b[3;1H" + G(b"a=T,f=100,i=2,c=1,r=1,C=1", _wpng()))
    d = p.export_state()
    q = _wpane(rows=5)
    q.import_state(d)
    assert q.alt_active and list(q.gfx.images(alt=True)) == [2]
    [pl] = q.gfx.placements(alt=True)
    assert pl.abs_row - q._alt.scrolled == 2


def test_s3_restart_no_image_pane_state_is_byte_identical():
    """대조군: 그림이 없는 패널의 상태에는 `gfx` 키가 없다(옛 상태 파일과 같은 모양)."""
    p = _wpane()
    p.feed(b"hello")
    assert "gfx" not in p.export_state()
    q = _wpane()
    q.feed(G(b"a=d,d=A"))                     # 엔진만 생기고 그림 없음
    assert "gfx" not in q.export_state()


def test_s3_restart_budget_is_shared_and_drops_the_oldest():
    a, b = _wpane(), _wpane()
    big = b"\x07" * (40 * 40 * 3)
    a.feed(G(b"a=T,f=24,s=40,v=40,i=1,C=1", big))
    b.feed(G(b"a=T,f=24,s=40,v=40,i=1,C=1", big))
    a.feed(G(b"a=T,f=24,s=40,v=40,i=2,C=1", big))            # a 의 최근 그림 = 2
    budget = [len(big) * 2]
    da, db = a.export_state(gfx_budget=budget), b.export_state(gfx_budget=budget)
    assert [i["id"] for i in da["gfx"]["main"]["images"]] == [1, 2]
    assert "gfx" not in db, "예산을 다 쓴 뒤의 패널이 그림을 실었다"
    budget = [len(big)]
    da = a.export_state(gfx_budget=budget)
    assert [i["id"] for i in da["gfx"]["main"]["images"]] == [2], "최근 그림부터 실어야 한다"
    assert all(pl["image_id"] == 2 for pl in da["gfx"]["main"]["placements"])


def test_s3_restart_tampered_state_is_skipped_per_item():
    p = _wpane()
    p.feed(G(b"a=T,f=100,i=7,c=1,r=1,C=1", _wpng()))
    d = p.export_state()
    g = d["gfx"]["main"]
    good = g["images"][0]
    g["images"] = [
        {**good, "w": 99},                                     # IHDR 와 다른 크기
        {**good, "id": 8, "data": "!!!"},                      # base64 아님
        {**good, "id": 9, "fmt": 24},                          # 길이가 안 맞는 원시 픽셀
        {**good, "id": 10, "w": 9999},                         # 한 변 상한
        good,
    ]
    g["placements"] = g["placements"] + [{**g["placements"][0], "cols": 0},
                                         {**g["placements"][0], "image_id": 99}, "x"]
    q = _wpane()
    q.import_state(d)
    assert list(q.gfx.images()) == [7]
    assert q.gfx.images()[7].width == 20, "IHDR 와 다른 크기를 적은 항목을 받아들였다"
    assert len(q.gfx.placements()) == 1


def test_s3_resume_payload_threads_one_budget():
    """서버 전체가 예산 하나를 나눠 쓴다 — `_resume_payload` 가 노드마다 같은 목록을 넘기는지."""
    import inspect
    from pytmuxlib import serverpersist
    src = inspect.getsource(serverpersist)
    assert "node.export_state(gfx_budget=gfx_budget)" in src
    assert "self._serialize_resume_window(t.window, gfx_budget)" in src


# ── 유니코드 플레이스홀더(U=1) — 가상 배치만(화면 자리 없음) · 자세한 것은 test_kitty_placeholder ──

def test_s3_unicode_placeholder_placement_is_virtual_and_not_placed():
    r = Rig(display=True)
    mv = r.send("a=T,f=24,s=1,v=1,i=4,U=1;" + b64(b"\x01\x02\x03"))
    assert r.eng.placements() == [] and mv is None, "가상 배치를 커서 자리에 진짜로 놓았다"
    assert r.codes() == ["OK"] and list(r.eng.layer(False).virtual) == [(4, 0)]
    r.send("a=p,i=4,U=1")
    assert r.eng.placements() == [] and r.codes()[-1] == "OK"
    r.send("a=p,i=4")                                         # 대조군: 평범한 배치는 된다
    assert len(r.eng.placements()) == 1 and r.codes()[-1] == "OK"
