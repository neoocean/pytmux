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
from pytmuxlib import kittygfx, model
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
        ("a=f,i=1;", "EINVAL"),                                   # 애니메이션(S1 밖)
        ("a=t,ii=1;", None),                                      # 키 두 글자 → 무응답(i 를 못 읽음)
    ]
    for body, code in cases:
        r.replies.clear()
        r.send(body)
        assert r.codes() == ([code] if code else []), (body, r.replies)
    assert r.eng.images() == {}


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
    p = _wpane()
    p.feed(b"x\x1b_Hello\x1b\\y\x1bPqdata\x1b\\z")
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
        self._img_place = {}
        self._img_announced = set()


def _appender():
    from pytmuxlib.serverio import ServerIOMixin
    return ServerIOMixin._append_img_frames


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


def test_s2_folded_pane_sends_empty_until_s3():
    p = _placed_pane()
    c = _C({"img"})
    c.fold = {p.id: [(0, 1)]}
    frames = {c: []}
    _appender()(object(), frames, [c], p)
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
    """**호출 제거** 뮤테이션: 위 단위 시험은 함수만 부른다 — flush 가 부르는 자리를 센다."""
    from pytmuxlib import serverio
    assert len(_calls(serverio, "_append_img_frames")) == 1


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
