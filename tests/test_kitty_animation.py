"""kitty 그래픽 애니메이션(``a=f``/``a=a``/``a=c`` · pytmux-793 후속 5회차) — 서버 엔진.

설계(``kittygfx`` 머리말 ★ 애니메이션): 서버가 프레임을 RGBA 완성 한 장씩 저장·합성하고, 와이어에는
«지금 프레임» 을 보통 그림처럼 싣는다 — 지금 프레임이 바뀌면 배치의 ``hash`` 만 바뀌고
``img-put``/``img-get`` 이 그 프레임을 나른다(와이어·GUI 무변경).

관문: ① ``a=f`` 캔버스 규칙(``Y`` 배경 · ``c`` 기준 프레임 · ``r`` 고치기 · 없는 ``r`` = 새 프레임 ·
``x``/``y`` 자리 · 캔버스 밖 잘림) 과 간격(``z``) ② 섞기(스트레이트 알파 over · ``X=1`` 덮어쓰기 ·
RGB 원본은 불투명) ③ ``a=c`` 와 kitty 오류 이름 ④ ``a=a`` 상태·반복·간격·지금 프레임 · 성공엔
무응답 ⑤ 상한(프레임 수 · 패널/전체 예산 · 해제) ⑥ 와이어가 지금 프레임을 싣고 ``img-get`` 이
프레임 바이트를 준다(진짜 Pane + 진짜 ``_append_img_frames``) ⑦ PNG 는 픽셀을 안 푼다(ENOTSUP).

뮤테이션 반증(실측 · 보고에 기록): 와이어의 ``img.shown`` → ``img`` · ``image_by_hash`` 의 프레임 훑기
제거 · ``_free`` 의 ``held`` → ``nbytes`` · ``_blit`` 반투명 섞기 → 덮어쓰기 · ``_make_room`` 의
«자기는 안 비운다» 제거 · ``_control`` 의 범위 검사 제거 · ``_compose`` 겹침 검사 제거 ·
``_pixels`` 의 PNG 가드 제거 · ``_set_frame`` 의 ``anim=`` 승계 제거 · 없는 ``r`` 을 새 프레임으로
당기기 제거 등 — 각각 아래 시험이 운다.
"""
import base64
import json

import harness  # noqa: F401 (경로 설정)
from harness import patched
from pytmuxlib import kittygfx
from pytmuxlib import kittyplaceholder as kp
from pytmuxlib.kittygfx import ByteBudget, Ctx, ImageEngine
from pytmuxlib.model import Pane


# ── 재료 ────────────────────────────────────────────────────────────────────
RED = (255, 0, 0, 255)
GREEN = (0, 255, 0, 255)
BLUE = (0, 0, 255, 255)
CLEAR = (0, 0, 0, 0)


def px(*pixels) -> bytes:
    return b"".join(bytes(p) for p in pixels)


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def pixels(data: bytes) -> list:
    return [tuple(data[i:i + 4]) for i in range(0, len(data), 4)]


class Rig:
    def __init__(self, display=True, budget=None, pane_limit=kittygfx.MAX_PANE_BYTES):
        self.replies = []
        self.budget = budget or ByteBudget()
        self.eng = ImageEngine(reply=self.replies.append, display_ok=lambda: display,
                               budget=self.budget, pane_limit=pane_limit)
        self.ctx = Ctx(alt=False, x=0, y=0, scrolled=0, lines=24, columns=80)

    def send(self, body: str, **ctx):
        return self.eng.handle(body, Ctx(**{**self.ctx.__dict__, **ctx}))

    def codes(self):
        out = [r[3:-2].split(";", 1)[1].split(":", 1)[0] for r in self.replies]
        self.replies.clear()
        return out

    def img(self, iid=1, alt=False):
        return self.eng.images(alt)[iid]

    def frame(self, k, iid=1):
        img = self.img(iid)
        return pixels(img.data if k == 1 else img.anim.frames[k - 2].data)

    def root(self, data: bytes, w: int, h: int = 1, fmt=32, keys="a=T,i=1"):
        self.send("%s,f=%d,s=%d,v=%d;%s" % (keys, fmt, w, h, b64(data)))
        self.codes()

    def wire_hashes(self):
        return [e["hash"] for e in self.eng.wire_placements(False, 0, 0, 0, 24)]


# ── ① a=f 캔버스 · 간격 ───────────────────────────────────────────────────────

def test_new_frame_lands_on_a_transparent_canvas_at_x_y():
    r = Rig()
    r.root(px(RED, RED, RED), 3)
    r.send("a=f,i=1,f=32,s=1,v=1,x=1;" + b64(px(GREEN)))
    assert r.codes() == ["OK"]
    img = r.img()
    assert img.anim.count == 2 and img.anim.gaps == [0, kittygfx.DEFAULT_GAP]
    assert r.frame(2) == [CLEAR, GREEN, CLEAR]
    assert r.frame(1) == [RED, RED, RED], "새 프레임이 뿌리를 건드렸다"
    assert img.anim.current == 1, "프레임을 보냈다고 지금 프레임이 바뀌면 안 된다"


def test_background_color_Y_and_base_frame_c():
    r = Rig()
    r.root(px(RED, BLUE), 2)
    r.send("a=f,i=1,f=32,s=1,v=1,Y=%d;" % 0x11223344 + b64(px(GREEN)))
    assert r.frame(2) == [GREEN, (0x11, 0x22, 0x33, 0x44)]
    r.send("a=f,i=1,f=32,s=1,v=1,c=1,x=1;" + b64(px(GREEN)))      # 뿌리 위에
    assert r.frame(3) == [RED, GREEN]
    r.send("a=f,i=1,f=32,s=1,v=1,c=3;" + b64(px(BLUE)))             # 3 번 위에
    assert r.frame(4) == [BLUE, GREEN]
    assert r.codes() == ["OK", "OK", "OK"]


def test_rgb_root_is_an_opaque_base_and_rgb_data_is_opaque():
    r = Rig()
    r.root(b"\x01\x02\x03\x04\x05\x06", 2, fmt=24)
    r.send("a=f,i=1,f=24,s=1,v=1,c=1,x=1;" + b64(b"\x09\x08\x07"))
    assert r.frame(2) == [(1, 2, 3, 255), (9, 8, 7, 255)]
    with patched(kittygfx, MAX_BLEND_PIXELS=0):      # RGB 원본은 섞을 반투명이 없다(상한에 안 걸린다)
        r.send("a=f,i=1,f=24,s=1,v=1,r=2;" + b64(b"\x07\x07\x07"))
    assert r.codes()[-1] == "OK" and r.frame(2)[0] == (7, 7, 7, 255)


def test_r_edits_an_existing_frame_and_an_unknown_r_appends():
    r = Rig()
    r.root(px(RED, RED), 2)
    r.send("a=f,i=1,f=32,s=1,v=1,z=70;" + b64(px(GREEN)))
    r.send("a=f,i=1,f=32,s=1,v=1,x=1,r=2;" + b64(px(BLUE)))        # 2 번을 고친다 — 그 위에 얹기
    img = r.img()
    assert img.anim.count == 2 and r.frame(2) == [GREEN, BLUE]
    assert img.anim.gaps[1] == 70, "z 없는 고치기가 간격을 바꿨다"
    r.send("a=f,i=1,f=32,s=1,v=1,r=9,z=-5;" + b64(px(BLUE)))      # 없는 번호 = 새 프레임(kitty)
    assert img.anim.count == 3 and r.frame(3) == [BLUE, CLEAR]
    assert img.anim.gaps[2] == 0, "음수 z 는 간격 없는 프레임(0)이다"
    r.send("a=f,i=1,f=32,s=1,v=1,r=2,z=33;" + b64(px(RED)))
    assert img.anim.gaps[1] == 33 and r.frame(2) == [RED, BLUE]
    assert r.codes() == ["OK"] * 4


def test_editing_the_rgb_root_makes_it_rgba_and_keeps_the_animation():
    r = Rig()
    r.root(b"\x01\x02\x03\x04\x05\x06", 2, fmt=24)
    r.send("a=f,i=1,f=32,s=1,v=1;" + b64(px(GREEN)))
    before = r.eng.used
    r.send("a=f,i=1,f=32,s=1,v=1,r=1,x=1;" + b64(px(BLUE)))
    img = r.img()
    assert (img.fmt, r.frame(1)) == (32, [(1, 2, 3, 255), BLUE])
    assert img.anim is not None and img.anim.count == 2, "뿌리를 고치자 프레임을 잃었다"
    assert r.eng.used == before + 2, "RGB→RGBA 로 는 바이트를 예산이 안 셌다"


def test_frame_data_outside_the_canvas_is_clipped():
    r = Rig()
    r.root(px(RED, RED, RED, RED), 2, 2)
    r.send("a=f,i=1,f=32,s=2,v=2,x=1,y=1;" + b64(px(GREEN, BLUE, BLUE, BLUE)))
    assert r.codes() == ["OK"]
    assert r.frame(2) == [CLEAR, CLEAR, CLEAR, GREEN]


# ── ② 섞기 ──────────────────────────────────────────────────────────────────

def test_alpha_blend_is_straight_over_and_X1_replaces():
    r = Rig()
    r.root(px((255, 255, 255, 255), (255, 255, 255, 255), (10, 20, 30, 255)), 3)
    half = (0, 0, 0, 128)
    data = px(half, (200, 100, 50, 0), (1, 2, 3, 255))
    r.send("a=f,i=1,f=32,s=3,v=1,c=1;" + b64(data))
    # 흰 바탕 위 반투명 검정 = 회색 · 알파 0 은 바탕 그대로 · 불투명은 그대로 덮는다.
    assert r.frame(2) == [(127, 127, 127, 255), (255, 255, 255, 255), (1, 2, 3, 255)]
    r.send("a=f,i=1,f=32,s=3,v=1,c=1,X=1;" + b64(data))
    assert r.frame(3) == pixels(data), "X=1 은 섞지 않고 덮어쓴다"
    # 투명 바탕 위 반투명 — 색은 원본 그대로 · 알파는 원본 알파.
    r.send("a=f,i=1,f=32,s=1,v=1;" + b64(px((200, 100, 50, 128))))
    assert r.frame(4)[0] == (200, 100, 50, 128)


def test_blend_on_half_transparent_destination():
    r = Rig()
    r.root(px((0, 0, 255, 128)), 1)
    r.send("a=f,i=1,f=32,s=1,v=1,c=1;" + b64(px((255, 0, 0, 128))))
    # oa = 128·255 + 128·127 → 알파 ≈ 192 · 빨강 = 128·255·255 / oa ≈ 170 · 파랑 ≈ 85
    assert r.frame(2) == [(170, 0, 85, 192)]


# ── ③ a=c ───────────────────────────────────────────────────────────────────

def _three_frames():
    r = Rig()
    r.root(px(RED, RED, RED, RED), 2, 2)
    r.send("a=f,i=1,f=32,s=2,v=2,X=1;" + b64(px(GREEN, BLUE, BLUE, GREEN)))
    r.send("a=f,i=1,f=32,s=2,v=2,X=1;" + b64(px(CLEAR, CLEAR, CLEAR, CLEAR)))
    r.codes()
    return r


def test_compose_copies_a_rectangle_between_frames():
    r = _three_frames()
    r.send("a=c,i=1,r=2,c=1,X=1,Y=0,x=0,y=1,w=1,h=1")
    assert r.codes() == ["OK"]
    assert r.frame(1) == [RED, RED, BLUE, RED]
    r.send("a=c,i=1,r=3,c=2")                         # 투명 원본을 섞으면 그대로
    assert r.frame(2) == [GREEN, BLUE, BLUE, GREEN]
    r.send("a=c,i=1,r=3,c=2,C=1")                     # 덮어쓰기면 지워진다
    assert r.frame(2) == [CLEAR] * 4
    r.send("a=c,i=1,r=1,c=1,X=0,Y=0,x=1,y=0,w=1,h=2")   # 같은 프레임 · 안 겹침 = 된다
    assert r.frame(1) == [RED, RED, BLUE, BLUE]
    assert r.codes() == ["OK"] * 3


def test_compose_errors_have_kittys_names():
    r = _three_frames()
    before = [r.frame(k) for k in (1, 2, 3)]
    cases = [
        ("a=c,i=1,r=4,c=1", "ENOENT"),                 # 원본 프레임 없음
        ("a=c,i=1,r=1,c=0", "ENOENT"),                 # 대상 프레임 없음
        ("a=c,i=9,r=1,c=2", "ENOENT"),                 # 그림 없음
        ("a=c,i=1,r=1,c=2,x=1", "EINVAL"),             # 대상 사각형(기본 = 전체)이 밖
        ("a=c,i=1,r=1,c=2,X=1,w=2,h=1", "EINVAL"),     # 원본 사각형이 밖
    ]
    for body, code in cases:
        r.send(body)
        assert r.codes() == [code], body
    r.send("a=c,i=1,r=2,c=2,w=2,h=1,y=1")              # 같은 프레임 · 원본 (0,0,2,1) 대상 (0,1) — 안 겹침
    assert r.codes() == ["OK"]
    r.send("a=c,i=1,r=2,c=2,w=2,h=2")                  # 같은 프레임 · 같은 사각형 = 겹침
    assert r.codes() == ["EINVAL"]
    assert [r.frame(k) for k in (1, 3)] == [before[0], before[2]], "실패한 합성이 프레임을 바꿨다"


# ── ④ a=a ───────────────────────────────────────────────────────────────────

def test_control_sets_state_loops_gaps_and_current_without_replying():
    r = _three_frames()
    a = r.img().anim
    r.send("a=a,i=1,s=3,v=1")
    assert (a.state, a.max_loops) == (3, 0)
    r.send("a=a,i=1,v=4,r=1,z=100")
    assert (a.max_loops, a.gaps[0]) == (3, 100)
    r.send("a=a,i=1,r=2,z=-1")
    assert a.gaps[1] == 0
    r.send("a=a,i=1,r=2,z=0")
    assert a.gaps[1] == 0, "z=0 은 없는 것이다"
    r.send("a=a,i=1,c=3")
    assert a.current == 3
    for bad in ("c=4", "c=0", "r=7,z=5"):            # 없는 번호는 조용히 무시(kitty)
        r.send("a=a,i=1," + bad)
    assert a.current == 3 and a.gaps == [100, 0, kittygfx.DEFAULT_GAP]
    a.loop = 5
    r.send("a=a,i=1,s=1")
    assert (a.state, a.loop) == (1, 0), "멈추면 반복 수를 되돌린다"
    assert r.codes() == [], "a=a 성공에 답했다(kitty 는 안 한다)"
    r.send("a=a,i=2,c=1")
    assert r.codes() == ["ENOENT"]


def test_control_on_an_image_without_frames_and_by_number():
    r = Rig()
    r.root(px(RED), 1, keys="a=T,I=77")
    img = next(iter(r.eng.images().values()))
    r.send("a=a,I=77,s=2,c=1")
    assert img.anim is not None and (img.anim.state, img.anim.current) == (2, 1)
    assert r.codes() == []


# ── ⑦ 거절 ──────────────────────────────────────────────────────────────────

def _png(w=2, h=2):
    import struct
    import zlib

    def ch(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    rows = b"".join(b"\x00" + b"\xff\x00\x00\xff" * w for _ in range(h))
    return (b"\x89PNG\r\n\x1a\n" + ch(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
            + ch(b"IDAT", zlib.compress(rows)) + ch(b"IEND", b""))


def test_frame_refusals():
    r = Rig()
    r.root(px(RED, RED), 2)
    cases = [
        ("a=f,i=5,f=32,s=1,v=1;" + b64(px(GREEN)), "ENOENT"),          # 그림 없음
        ("a=f,i=1,f=100;" + b64(_png()), "ENOTSUP"),                    # PNG 프레임
        ("a=f,i=1,f=32,s=3,v=1;" + b64(px(RED, RED, RED)), "EINVAL"),   # 그림보다 넓다
        ("a=f,i=1,f=32,s=1,v=1,c=5;" + b64(px(RED)), "EINVAL"),         # 기준 프레임 없음
        ("a=f,i=1,t=f,f=32,s=1,v=1;" + b64(b"/etc/passwd"), "EPERM"),   # 파일 매체(같은 가드)
    ]
    for body, code in cases:
        r.send(body)
        assert r.codes() == [code], body
    assert r.img().anim is None or r.img().anim.count == 1


def test_png_root_takes_new_frames_but_not_its_own_pixels():
    r = Rig()
    r.send("a=T,f=100,i=1;" + b64(_png(2, 2)))
    r.codes()
    r.send("a=f,i=1,f=32,s=1,v=1,Y=%d;" % 0xFFFFFFFF + b64(px(GREEN)))
    assert r.codes() == ["OK"] and r.frame(2) == [GREEN] + [(255, 255, 255, 255)] * 3
    for body in ("a=f,i=1,f=32,s=1,v=1,c=1;" + b64(px(GREEN)),
                 "a=f,i=1,f=32,s=1,v=1,r=1;" + b64(px(GREEN)),
                 "a=c,i=1,r=1,c=2", "a=c,i=1,r=2,c=1"):
        r.send(body)
        assert r.codes() == ["ENOTSUP"], body
    assert r.img().fmt == 100 and r.img().anim.count == 2


def test_sixel_images_cannot_be_animated():
    r = Rig()
    r.eng.put_sixel(1, 1, px(RED), r.ctx)
    [img] = r.eng.images().values()
    r.send("a=f,i=%d,f=32,s=1,v=1;" % img.id + b64(px(GREEN)))
    r.send("a=a,i=%d,c=1" % img.id)
    assert r.codes() == ["ENOENT", "ENOENT"] and img.anim is None


# ── ⑤ 상한 · 예산 ────────────────────────────────────────────────────────────

def test_frame_count_limit():
    r = Rig()
    r.root(px(RED), 1)
    with patched(kittygfx, MAX_FRAMES=3):
        for _ in range(3):
            r.send("a=f,i=1,f=32,s=1,v=1;" + b64(px(GREEN)))
    assert r.codes() == ["OK", "OK", "ENOSPC"] and r.img().anim.count == 3


def test_frames_count_against_the_budget_and_are_freed_with_the_image():
    budget = ByteBudget()
    r = Rig(budget=budget)
    r.root(px(RED, RED), 2)
    for _ in range(3):
        r.send("a=f,i=1,f=32,s=1,v=1;" + b64(px(GREEN)))
    assert r.eng.used == 8 * 4 and budget.used == 32
    r.send("a=d,d=I,i=1")
    assert r.eng.used == 0 and budget.used == 0, "그림을 지웠는데 프레임 바이트가 예산에 남았다"


def test_pane_budget_evicts_others_but_never_the_animated_image():
    r = Rig(pane_limit=32)
    r.root(px(BLUE, BLUE), 2, keys="a=t,i=2")         # 8 바이트 — 비워질 그림
    r.root(px(RED, RED), 2)                            # 8 바이트 — 애니메이션
    for _ in range(3):
        r.send("a=f,i=1,f=32,s=1,v=1;" + b64(px(GREEN)))   # 16 → 24 → 32 → 셋째에 2 번이 비워진다
    assert r.codes() == ["OK"] * 3
    assert list(r.eng.images()) == [1] and r.eng.used == 32
    r.send("a=f,i=1,f=32,s=1,v=1;" + b64(px(GREEN)))       # 자기밖에 없다 — 자기를 비우지 않고 거절
    assert r.codes() == ["ENOSPC"]
    assert r.img().anim.count == 4 and r.eng.used == 32


def test_translucent_blend_work_is_capped_before_writing():
    r = Rig()
    r.root(px(RED, RED, RED), 3)
    r.send("a=f,i=1,f=32,s=1,v=1;" + b64(px(GREEN)))
    semi = px((0, 0, 0, 128), (0, 0, 0, 1), (0, 0, 0, 254))
    with patched(kittygfx, MAX_BLEND_PIXELS=2):
        r.send("a=f,i=1,f=32,s=3,v=1,r=2;" + b64(semi))
        assert r.codes()[-1] == "EFBIG" and r.frame(2) == [GREEN, CLEAR, CLEAR]
        r.send("a=c,i=1,r=1,c=2")                      # 불투명·투명 픽셀은 안 센다
        r.send("a=f,i=1,f=32,s=3,v=1,r=2,X=1;" + b64(semi))   # 덮어쓰기는 안 센다
        r.send("a=f,i=1,f=32,s=3,v=1,r=2;" + b64(px((0, 0, 0, 255), (0, 0, 0, 0), (0, 0, 0, 9))))
    assert r.codes() == ["OK", "OK", "OK"]


def test_global_budget_refuses_frames():
    budget = ByteBudget(limit=12)
    r = Rig(budget=budget)
    r.root(px(RED, RED), 2)
    r.send("a=f,i=1,f=32,s=1,v=1;" + b64(px(GREEN)))
    assert r.codes() == ["ENOSPC"] and r.img().anim.count == 1 and r.eng.used == 8


def test_chunked_frame_and_alt_layer():
    r = Rig()
    r.root(px(RED, RED), 2, keys="a=T,i=1")
    data = b64(px(GREEN, BLUE))
    r.send("a=f,i=1,f=32,s=2,v=1,m=1;" + data[:4], alt=True)
    r.send("a=f,m=0;" + data[4:], alt=True)
    assert r.codes() == ["ENOENT"], "alt 층에는 그 그림이 없다"
    r.send("a=f,i=1,f=32,s=2,v=1,m=1;" + data[:4])
    r.send("a=f,m=0;" + data[4:])
    assert r.codes() == ["OK"] and r.frame(2) == [GREEN, BLUE]


def test_restart_export_carries_only_the_root_frame():
    r = Rig()
    r.root(px(RED), 1)
    r.send("a=f,i=1,f=32,s=1,v=1;" + b64(px(GREEN)))
    r.send("a=a,i=1,c=2")
    st = r.eng.export_state({"main": 0}, [kittygfx.PERSIST_MAX_BYTES])
    [it] = st["main"]["images"]
    assert base64.b64decode(it["data"]) == px(RED)
    r2 = Rig()
    assert r2.eng.restore_state(st, {"main": 0}) == 1
    assert r2.img().anim is None and r2.wire_hashes() == [r2.img().hash]


# ── ⑥ 와이어 ────────────────────────────────────────────────────────────────

def test_wire_carries_the_current_frame_and_img_get_finds_it():
    r = Rig()
    r.root(px(RED), 1)
    root = r.img()
    r.send("a=f,i=1,f=32,s=1,v=1;" + b64(px(GREEN)))
    f2 = root.anim.frames[0]
    assert r.wire_hashes() == [root.hash]
    r.send("a=a,i=1,c=2")
    assert r.wire_hashes() == [f2.hash] and f2.hash != root.hash
    got = r.eng.image_by_hash(f2.hash)
    assert got is f2 and (got.fmt, got.width, got.height, got.nbytes, got.data) == (32, 1, 1, 4,
                                                                                    px(GREEN))
    r.send("a=a,i=1,c=1")
    assert r.wire_hashes() == [root.hash]


def test_relative_child_and_placeholder_tiles_follow_the_current_frame():
    r = Rig()
    r.root(px(RED), 1)                                       # 부모(배치 있음)
    r.root(px(BLUE), 1, keys="a=t,i=2")
    r.send("a=p,i=2,P=1,H=2,V=0")
    r.send("a=f,i=2,f=32,s=1,v=1;" + b64(px(GREEN)))
    r.send("a=a,i=2,c=2")
    child = r.img(2)
    assert child.anim.frames[0].hash in r.wire_hashes(), "상대 배치가 지금 프레임을 안 실었다"
    # 유니코드 자리표시자 칸도 같은 그림 경로다.
    p = Pane(-1, -1, 20, 5)
    p.gfx_display_ok = lambda: True
    G = lambda k, d=b"": b"\x1b_G" + k + b";" + base64.b64encode(d) + b"\x1b\\"
    p.feed(G(b"a=T,f=32,s=1,v=1,i=42,U=1,c=1,r=1,q=2", px(RED)))
    p.feed(G(b"a=f,f=32,s=1,v=1,i=42,q=2", px(GREEN)) + G(b"a=a,i=42,c=2"))
    p.feed(("\x1b[38;5;42m" + kp.PLACEHOLDER + chr(kp.DIACRITICS[0]) + chr(kp.DIACRITICS[0])
            + "\x1b[0m").encode())
    p.render(True)
    img = p.gfx.images()[42]
    assert [e["hash"] for e in p.gfx_wire()] == [img.anim.frames[0].hash]
    # 뿌리가 가상 배치(자리표시자)인 상대 배치 — 자리는 칸에서 풀리고 그림은 지금 프레임.
    p.feed(G(b"a=T,f=32,s=1,v=1,i=43,P=42,H=1,V=0,q=2", px(BLUE)))
    p.feed(G(b"a=f,f=32,s=1,v=1,i=43,q=2", px(RED)) + G(b"a=a,i=43,c=2"))
    p.render(True)
    kid = p.gfx.images()[43]
    assert kid.anim.frames[0].hash in [e["hash"] for e in p.gfx_wire()], "가상 뿌리 자식이 지금 프레임을 안 실었다"


class _Pty:
    def __init__(self):
        self.out = b""

    def write(self, b):
        self.out += b

    def set_winsize(self, rows, cols, pixels=None):
        pass


class _C:
    def __init__(self):
        self.caps = {"img"}
        self.remote_view = False
        self.fold = {}
        self.fold_scroll = {}
        self._img_place = {}
        self._img_announced = set()


def _decode(frames):
    return [json.loads(bytes(f)[4:].decode("utf-8")) for f in frames]


async def test_real_pane_flush_announces_the_frame_and_img_get_sends_its_bytes():
    """진짜 Pane(vtparse APC) → 진짜 ``_append_img_frames``/``_handle_img_get`` — 프레임이 바뀌면
    그 해시의 ``img-put``(RGBA 메타)과 바뀐 ``img-place`` 가 나가고, 청하면 그 프레임 바이트가 온다."""
    from pytmuxlib.serverio import ServerIOMixin
    p = Pane(-1, -1, 20, 5)
    p.pty = _Pty()
    p.gfx_display_ok = lambda: True
    G = lambda k, d=b"": b"\x1b_G" + k + b";" + base64.b64encode(d) + b"\x1b\\"
    p.feed(G(b"a=T,f=24,s=2,v=1,i=3,q=2", b"\x01\x02\x03\x04\x05\x06"))
    p.feed(G(b"a=f,f=32,s=1,v=1,c=1,i=3,q=2", px(GREEN)))
    p.render(True)
    c = _C()
    frames = {c: []}
    ServerIOMixin._append_img_frames(object(), frames, [c], p)
    put, place = _decode(frames[c])
    root = p.gfx.images()[3]
    assert (put["hash"], put["fmt"]) == (root.hash, 24) and place["placements"][0]["hash"] == root.hash
    frames[c] = []
    p.feed(G(b"a=a,i=3,c=2"))
    p.render(True)
    ServerIOMixin._append_img_frames(object(), frames, [c], p)
    put, place = _decode(frames[c])
    f2 = root.anim.frames[0]
    assert put == {"t": "img-put", "pane": p.id, "hash": f2.hash, "fmt": 32, "w": 2, "h": 1,
                   "size": 8}
    assert [e["hash"] for e in place["placements"]] == [f2.hash]
    assert p.pty.out == b"", "a=a 에 답했다(또는 q=2 를 어겼다)"

    out = []

    class S:
        IMG_CHUNK = ServerIOMixin.IMG_CHUNK

        def _img_lookup(self, client, h):
            return p.gfx.image_by_hash(h)

        async def _send_to(self, client, msg):
            out.append(msg)
            return True

    await ServerIOMixin._handle_img_get(S(), c, {"hash": f2.hash})
    assert [(m["hash"], m["total"]) for m in out] == [(f2.hash, 8)]
    assert base64.b64decode(out[0]["data"]) == px(GREEN, (4, 5, 6, 255))
