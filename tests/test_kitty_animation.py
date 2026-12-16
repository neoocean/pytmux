"""kitty 그래픽 애니메이션(``a=f``/``a=a``/``a=c`` · pytmux-793 후속 5회차) — 서버 엔진.

설계(``kittygfx`` 머리말 ★ 애니메이션): 서버가 프레임을 RGBA 완성 한 장씩 저장·합성하고, 와이어에는
«지금 프레임» 을 보통 그림처럼 싣는다 — 지금 프레임이 바뀌면 배치의 ``hash`` 만 바뀌고
``img-put``/``img-get`` 이 그 프레임을 나른다(와이어·GUI 무변경).

관문: ① ``a=f`` 캔버스 규칙(``Y`` 배경 · ``c`` 기준 프레임 · ``r`` 고치기 · 없는 ``r`` = 새 프레임 ·
``x``/``y`` 자리 · 캔버스 밖 잘림) 과 간격(``z``) ② 섞기(스트레이트 알파 over · ``X=1`` 덮어쓰기 ·
RGB 원본은 불투명) ③ ``a=c`` 와 kitty 오류 이름 ④ ``a=a`` 상태·반복·간격·지금 프레임 · 성공엔
무응답 ⑤ 상한(프레임 수 · 패널/전체 예산 · 해제) ⑥ 와이어가 지금 프레임을 싣고 ``img-get`` 이
프레임 바이트를 준다(진짜 Pane + 진짜 ``_append_img_frames``) ⑦ PNG 는 픽셀을 안 푼다(ENOTSUP)
⑧ 자동 재생(후속 6회차 · ``anim_step`` + ``AnimTimer`` · 가짜 시계/루프로 결정적): 간격대로 한 프레임씩 ·
``v`` 반복 수 · 로딩은 마지막 프레임에서 기다림 · 정지 · 간격 0 건너뜀 · 하한 · 서버 전체 동시 재생 상한 ·
안 보이는 패널은 안 넘김(돌아와도 몰아치기 없음) · 닫힌 패널/엔진/배치 없는 그림은 놓음 · 진짜 서버 배선
(``Pane._on_apc`` → ``_gfx_anim_wake`` → ``_gfx_anim_scope`` → ``_append_img_frames``)과 재시작 복원 깨우기.
⑨ 프레임 지우기(후속 7회차 · ``a=d,d=f/F`` · kitty ``handle_delete_frame_command``): ``r`` 번(없으면 뿌리 ·
넘으면 마지막) · 뿌리를 지우면 2 번이 뿌리 · 간격·바이트 함께 · 지금 프레임 당기기와 간격 다시 재기 · 뿌리뿐이면
``f`` 는 그대로 ``F`` 는 그림째(자식 상대 배치까지) · 실패는 무응답 · 진짜 Pane → 와이어 해시와 시계 놓기.
⑩ 기능 질의(후속 7회차 · ``a=q,e=`` · kitty 0.50 ``supported_keys_for_query``): 받는 키만 되돌림 · 거절하는
값(파일 매체·색인 포맷·PNG 프레임 등)은 빼기 · 모르는 동작은 ``e`` 없음 · 정직(ENOTSUP)·``i`` 필수·``q`` ·
청크 조립을 안 깸 · 진짜 Pane → pty 응답.

뮤테이션 반증(실측 · 보고에 기록): 와이어의 ``img.shown`` → ``img`` · ``image_by_hash`` 의 프레임 훑기
제거 · ``_free`` 의 ``held`` → ``nbytes`` · ``_blit`` 반투명 섞기 → 덮어쓰기 · ``_make_room`` 의
«자기는 안 비운다» 제거 · ``_control`` 의 범위 검사 제거 · ``_compose`` 겹침 검사 제거 ·
``_set_frame`` 의 ``anim=`` 승계 제거 · 없는 ``r`` 을 새 프레임으로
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


class Clock:
    """가짜 시계(초) — 시험이 손으로 넘긴다."""

    def __init__(self, t=100.0):
        self.t = t

    def __call__(self):
        return self.t


class Rig:
    def __init__(self, display=True, budget=None, pane_limit=kittygfx.MAX_PANE_BYTES, clock=None):
        self.replies = []
        self.budget = budget or ByteBudget()
        self.eng = ImageEngine(reply=self.replies.append, display_ok=lambda: display,
                               budget=self.budget, pane_limit=pane_limit,
                               **({"clock": clock} if clock is not None else {}))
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

def _png(w=2, h=2, rgba=None, *, idat=None):
    import struct
    import zlib

    def ch(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    if idat is None:
        rgba = px(RED) * (w * h) if rgba is None else rgba
        rows = b"".join(b"\x00" + rgba[i:i + 4 * w] for i in range(0, len(rgba), 4 * w))
        idat = zlib.compress(rows)
    return (b"\x89PNG\r\n\x1a\n" + ch(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
            + ch(b"IDAT", idat) + ch(b"IEND", b""))


def test_frame_refusals():
    r = Rig()
    r.root(px(RED, RED), 2)
    cases = [
        ("a=f,i=5,f=32,s=1,v=1;" + b64(px(GREEN)), "ENOENT"),          # 그림 없음
        ("a=f,i=1,f=32,s=3,v=1;" + b64(px(RED, RED, RED)), "EINVAL"),   # 그림보다 넓다
        ("a=f,i=1,f=32,s=1,v=1,c=5;" + b64(px(RED)), "EINVAL"),         # 기준 프레임 없음
        ("a=f,i=1,t=f,f=32,s=1,v=1;" + b64(b"/etc/passwd"), "EPERM"),   # 파일 매체(같은 가드)
    ]
    for body, code in cases:
        r.send(body)
        assert r.codes() == [code], body
    assert r.img().anim is None or r.img().anim.count == 1


def test_chunked_png_frame_uses_ihdr_and_blends():
    r = Rig()
    r.root(px(BLUE, BLUE), 2)
    enc = b64(_png(1, 1, px((255, 0, 0, 128))))
    r.send("a=f,i=1,f=100,c=1,x=1,s=8,v=8,m=1;" + enc[:20])
    assert r.codes() == [] and r.img().anim is None
    r.send("m=0;" + enc[20:])
    assert r.codes() == ["OK"]
    assert r.frame(2) == [BLUE, (128, 0, 127, 255)]


def test_png_root_is_decoded_for_reference_edit_and_composition():
    r = Rig()
    png = _png(rgba=px(RED, BLUE, RED, RED))
    r.send("a=T,f=100,i=1;" + b64(png))
    assert r.codes() == ["OK"]
    original_hash = r.img().hash
    r.send("a=f,i=1,f=32,s=1,v=1,c=1;" + b64(px(GREEN)))
    assert r.codes() == ["OK"] and r.frame(2) == [GREEN, BLUE, RED, RED]
    r.send("a=c,i=1,r=1,c=2,w=1,h=1,X=1,C=1")
    assert r.codes() == ["OK"] and r.frame(2) == [BLUE, BLUE, RED, RED]
    assert (r.img().fmt, r.img().data, r.img().hash) == (100, png, original_hash)
    assert r.eng.used == len(png) + 16
    r.send("a=c,i=1,r=2,c=1,w=1,h=1,x=1,y=1,C=1")
    assert r.codes() == ["OK"] and r.frame(1) == [RED, BLUE, RED, BLUE]
    assert r.img().fmt == 32 and r.img().hash != original_hash
    assert r.frame(2) == [BLUE, BLUE, RED, RED] and r.eng.used == 32

    r.send("a=t,f=100,i=1;" + b64(png))
    assert r.codes() == ["OK"]
    r.send("a=f,i=1,f=100,r=1,y=1,X=1;" + b64(_png(1, 1, px(BLUE))))
    assert r.codes() == ["OK"] and r.frame(1) == [RED, BLUE, BLUE, RED]
    assert r.img().fmt == 32 and r.eng.used == 16


def test_png_animation_errors_preserve_frames_and_static_passthrough():
    r = Rig()
    broken = _png(2, 2, idat=b"invalid zlib")
    r.send("a=T,f=100,i=1;" + b64(broken))
    assert r.codes() == ["OK"] and r.img().data == broken
    r.send("a=f,i=1,f=32,s=1,v=1,Y=%d;" % 0xFFFFFFFF + b64(px(GREEN)))
    assert r.codes() == ["OK"] and r.frame(2) == [GREEN] + [(255, 255, 255, 255)] * 3
    for command in ("a=f,i=1,f=100,r=2;" + b64(broken),
                    "a=f,i=1,f=32,s=1,v=1,c=1;" + b64(px(BLUE)),
                    "a=c,i=1,r=2,c=1"):
        r.send(command)
        assert r.codes() == ["EINVAL"]
        assert r.img().data == broken and r.img().anim.count == 2
        assert r.frame(2) == [GREEN] + [(255, 255, 255, 255)] * 3
        assert r.eng.used == len(broken) + 16


def test_oversized_png_is_only_refused_when_animation_needs_pixels():
    r = Rig()
    png = _png(1024, 1025, idat=b"")
    r.send("a=T,f=100,i=1;" + b64(png))
    assert r.codes() == ["OK"] and r.img().data == png
    r.send("a=f,i=1,f=100;" + b64(png))
    r.send("a=f,i=1,f=32,s=1,v=1,c=1;" + b64(px(GREEN)))
    assert r.codes() == ["EFBIG", "EFBIG"]
    assert r.img().anim is None and r.eng.used == len(png)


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


def test_restart_carries_frames_gaps_and_play_state():
    """재시작 영속(후속 6회차): 프레임·간격·재생 상태가 함께 간다 — 복원한 그림은 같은 프레임을 보이고
    시계(``shown_at``)는 새 프로세스의 것으로 다시 선다."""
    r = Rig()
    r.root(px(RED), 1)
    r.send("a=f,i=1,f=32,s=1,v=1,z=70;" + b64(px(GREEN)))
    r.send("a=a,i=1,c=2,s=3,v=3")
    a = r.img().anim
    a.loop = 1
    st = r.eng.export_state({"main": 0}, [kittygfx.PERSIST_MAX_BYTES])
    [it] = st["main"]["images"]
    assert base64.b64decode(it["data"]) == px(RED)
    clock = Clock(500.0)
    r2 = Rig(clock=clock)
    assert r2.eng.restore_state(st, {"main": 0}) == 1
    b = r2.img().anim
    assert b is not None and r2.eng.has_anim, "프레임을 싣지 않았다"
    assert (b.gaps, b.current, b.state, b.max_loops, b.loop, b.shown_at) == ([0, 70], 2, 3, 2, 1, 500.0)
    assert pixels(b.frames[0].data) == [GREEN] and r2.wire_hashes() == [b.frames[0].hash]
    assert r2.eng.used == r2.img().held == 8, "프레임 바이트가 예산에 안 들었다"


def test_restart_falls_back_to_the_root_frame_when_frames_do_not_fit_or_are_tampered():
    r = Rig()
    r.root(px(RED), 1)
    r.send("a=f,i=1,f=32,s=1,v=1;" + b64(px(GREEN)))
    r.send("a=a,i=1,c=2")
    st = r.eng.export_state({"main": 0}, [4])          # 뿌리(4)만 든다
    [it] = st["main"]["images"]
    assert "anim" not in it and base64.b64decode(it["data"]) == px(RED)
    r2 = Rig()
    assert r2.eng.restore_state(st, {"main": 0}) == 1
    assert r2.img().anim is None and r2.wire_hashes() == [r2.img().hash]
    good = r.eng.export_state({"main": 0}, [kittygfx.PERSIST_MAX_BYTES])
    bad = [("frames", ["AAAA"]),                       # 프레임 크기가 뿌리와 다르다
           ("gaps", [0]),                              # 간격 수가 프레임 수와 다르다
           ("current", 3), ("state", 4), ("gaps", [0, -1]), ("frames", [])]
    for key, val in bad:
        st = json.loads(json.dumps(good))
        st["main"]["images"][0]["anim"][key] = val
        r3 = Rig()
        assert r3.eng.restore_state(st, {"main": 0}) == 1, key
        assert r3.img().anim is None and r3.eng.used == 4, "변조된 애니메이션을 받았다: %s" % key
    r4 = Rig(pane_limit=6)                             # 프레임까지는 패널 예산에 안 든다
    assert r4.eng.restore_state(good, {"main": 0}) == 1
    assert r4.img().anim is None and r4.eng.used == 4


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


# ── ⑧ 자동 재생(후속 6회차 · ``anim_step`` + ``AnimTimer``) ────────────────────
# 시계와 루프는 가짜다 — ``Loop.run(초)`` 가 걸린 타이머를 시각 차례대로 부르며 시계를 넘긴다(고정 sleep 없음).

class _Handle:
    def __init__(self, at, fn):
        self.at, self.fn, self.cancelled = at, fn, False

    def cancel(self):
        self.cancelled = True


class Loop:
    def __init__(self, clock):
        self.clock = clock
        self.handles = []
        self.delays = []                   # call_later 가 받은 지연 — 하한을 잰다

    def call_later(self, delay, fn):
        self.delays.append(delay)
        h = _Handle(self.clock.t + delay, fn)
        self.handles.append(h)
        return h

    def time(self):
        return self.clock.t

    def pending(self):
        return [h for h in self.handles if not h.cancelled]

    def run(self, secs):
        end = self.clock.t + secs
        while True:
            due = [h for h in self.pending() if h.at <= end + 1e-9]
            if not due:
                break
            h = min(due, key=lambda h: h.at)
            self.handles.remove(h)
            self.clock.t = max(self.clock.t, h.at)
            h.fn()
        self.clock.t = end


class _P:
    """시계가 보는 패널의 모양 — ``gfx`` 와 ``alt_active`` 뿐."""

    def __init__(self, eng):
        self.gfx = eng
        self.alt_active = False


class Play:
    """엔진 + 패널 + 시계 + 가짜 루프. ``visible``/``alive`` 를 시험이 바꾼다."""

    def __init__(self, frames=3, gap=40, n_images=1):
        self.clock = Clock()
        self.loop = Loop(self.clock)
        self.r = Rig(clock=self.clock)
        for i in range(1, n_images + 1):
            self.r.root(px(RED), 1, keys="a=T,i=%d" % i)
            for k in range(2, frames + 1):
                self.r.send("a=f,i=%d,f=32,s=1,v=1,z=%d,c=1;" % (i, gap)
                            + b64(px((k, 0, 0, 255))))
            self.r.send("a=a,i=%d,r=1,z=%d" % (i, gap))     # 뿌리 간격(kitty 도 앱이 정한다)
        self.r.codes()
        self.pane = _P(self.r.eng)
        self.alive = self.visible = True
        self.changes = []
        self.timer = kittygfx.AnimTimer(self.loop.call_later, self.scope, clock=self.clock,
                                        on_change=self.changes.append)

    def scope(self):
        k = {id(self.pane)}
        return (k if self.alive else set()), (k if self.alive and self.visible else set())

    def ctl(self, body, i=1):
        self.r.send("a=a,i=%d,%s" % (i, body))
        self.timer.wake(self.pane)          # 진짜 서버에서는 ``Pane._on_apc`` 가 부른다

    def cur(self, i=1):
        return self.r.img(i).anim.current

    def trace(self, steps, dt=0.010, i=1):
        out = []
        for _ in range(steps):
            self.loop.run(dt)
            out.append(self.cur(i))
        return out


def test_playing_advances_one_frame_per_gap_and_loops_forever():
    pl = Play()
    pl.ctl("s=3,v=1")
    seen = pl.trace(30)                     # 10ms 씩 300ms — 간격 40ms
    assert seen[3] == 2 and seen[7] == 3 and seen[11] == 1, seen
    assert seen.count(1) >= 8 and pl.r.img().anim.loop >= 2, "끝없는 반복(v=1)이 멈췄다"
    assert pl.timer.armed and len(pl.timer) == 1
    assert len(pl.changes) >= 6 and pl.changes[0] is pl.pane, "프레임이 바뀌었다고 알리지 않았다"


def test_loop_count_v_plays_n_minus_one_times_then_stops_and_releases():
    pl = Play()
    pl.ctl("s=3,v=3")                       # kitty: v=n → n-1 번
    seen = pl.trace(60)
    assert seen[-1] == 3 and pl.r.img().anim.loop == 2
    wraps = sum(1 for a, b in zip(seen, seen[1:]) if (a, b) == (3, 1))
    assert wraps == 1, "v=3 인데 %d 번 처음으로 돌아갔다: %s" % (wraps, seen)
    assert not pl.timer.armed and len(pl.timer) == 0, "다 돈 그림이 시계를 붙잡고 있다"


def test_loading_waits_on_the_last_frame_and_a_new_frame_resumes_it():
    pl = Play()
    pl.ctl("s=2")
    seen = pl.trace(20)
    assert seen[-1] == 3 and 1 not in seen[seen.index(3):], "로딩인데 처음으로 돌아갔다"
    assert not pl.timer.armed, "마지막 프레임에서 기다리는 그림이 시계를 붙잡고 있다"
    pl.r.send("a=f,i=1,f=32,s=1,v=1,c=1;" + b64(px(BLUE)))
    pl.timer.wake(pl.pane)
    pl.loop.run(0.001)
    assert pl.cur() == 4, "새 프레임이 왔는데 로딩이 이어지지 않았다"


def test_stopped_or_unset_state_does_not_play():
    for body in ("s=1", "v=1"):            # 정지 · 상태를 안 정함(kitty 기본 = 정지)
        pl = Play()
        pl.ctl(body)
        assert pl.trace(10) == [1] * 10 and not pl.timer.armed and len(pl.timer) == 0, body
    pl = Play()
    pl.ctl("s=3,v=1")
    pl.trace(5)
    pl.ctl("s=1")
    at = pl.cur()
    assert pl.trace(10) == [at] * 10 and not pl.timer.armed, "멈춘 그림이 계속 넘어갔다"


def test_zero_gap_frames_are_skipped_and_an_all_zero_animation_never_arms():
    pl = Play()
    pl.r.send("a=a,i=1,r=2,z=-1")           # 2 번 = 간격 없는 프레임
    pl.ctl("s=3,v=1")
    assert 2 not in pl.trace(30), "간격 0 프레임을 보였다"
    pl = Play(gap=40)
    for k in (1, 2, 3):
        pl.r.send("a=a,i=1,r=%d,z=-1" % k)
    pl.ctl("s=3,v=1")
    pl.loop.run(0.001)                      # 깨우기는 한 번 걸린다 — 첫 차례에 놓아야 한다
    assert not pl.timer.armed and len(pl.timer) == 0, "돌 것이 없는 그림이 타이머를 붙잡았다"
    assert pl.cur() == 1 and pl.r.img().anim.loop == 0, "간격 없는 애니메이션의 반복을 셌다(kitty: 길이 0 = 재생 안 함)"


def test_gap_floor_bounds_the_wakeups():
    pl = Play(frames=4, gap=1)              # 1ms 간격을 달라고 해도
    pl.ctl("s=3,v=1")
    pl.loop.run(0.2)
    assert len(pl.changes) <= 0.2 / (kittygfx.MIN_ANIM_GAP / 1000) + 1, len(pl.changes)
    assert len(pl.changes) >= 5, "하한이 아니라 멈춤이다"
    assert min(pl.loop.delays[1:]) >= kittygfx.MIN_ANIM_GAP / 1000 - 1e-9, "하한보다 짧게 깨었다"
    # APC 폭주(깨우기)도 하한 안에서만 당긴다 — 늦춰 둔(안 보이는) 시계를 깬 직후에 당겨도.
    pl.visible = False
    pl.loop.run(0.5)
    fired = pl.timer._last
    pl.clock.t = fired + 0.001
    for _ in range(50):
        pl.timer.wake(pl.pane)
    assert len(pl.loop.pending()) == 1, "타이머가 둘 이상 걸렸다"
    assert pl.loop.pending()[0].at >= fired + kittygfx.MIN_ANIM_GAP / 1000 - 1e-9, "깨우기가 하한을 넘어 당겼다"


def test_live_animation_cap_is_shared_across_one_wakeup():
    with patched(kittygfx, MAX_LIVE_ANIMS=2):
        pl = Play(n_images=3)
        for i in (1, 2, 3):
            pl.ctl("s=3,v=1", i=i)
        pl.loop.run(0.045)
        moved = [pl.cur(i) != 1 for i in (1, 2, 3)]
    assert moved.count(True) == 2, moved
    assert moved == [False, True, True], "최근에 쓴 그림부터 차례를 주지 않았다"


def test_invisible_pane_is_not_advanced_and_resumes_without_a_burst():
    pl = Play()
    pl.visible = False
    pl.ctl("s=3,v=1")
    assert pl.trace(100) == [1] * 100, "안 보이는 패널의 그림이 넘어갔다"
    assert pl.timer.armed and pl.loop.delays[-1] >= kittygfx.ANIM_IDLE_POLL - 1e-9, "안 보일 때 늦추지 않았다"
    pl.visible = True
    pl.loop.run(kittygfx.ANIM_IDLE_POLL + 0.030)   # 첫 차례 + 간격(40ms)보다 짧은 꼬리
    assert pl.cur() == 2 and len(pl.changes) == 1, "다시 보였는데 밀린 프레임을 몰아 넘겼다"


def test_timer_lets_go_of_dead_panes_and_dropped_engines():
    pl = Play()
    pl.ctl("s=3,v=1")
    pl.trace(5)
    pl.alive = False
    pl.loop.run(0.1)
    assert len(pl.timer) == 0 and not pl.timer.armed and not pl.loop.pending(), "닫힌 패널을 놓지 않았다"
    pl.alive = True
    pl.ctl("s=3,v=1")
    pl.pane.gfx = None                      # respawn — 엔진이 사라졌다
    pl.loop.run(0.1)
    assert len(pl.timer) == 0 and not pl.timer.armed
    pl = Play()
    pl.ctl("s=3,v=1")
    pl.r.send("a=d,d=a")                     # 배치만 다 지우면(그림은 남음) 안 그려지므로 안 돈다(kitty is_drawn)
    assert 1 in pl.r.eng.images()
    pl.loop.run(0.1)
    assert len(pl.timer) == 0 and not pl.timer.armed


def test_alt_screen_plays_only_its_own_layer():
    pl = Play()
    pl.ctl("s=3,v=1")
    pl.pane.alt_active = True                # main 층은 지금 안 보인다
    pl.loop.run(0.2)
    assert pl.cur() == 1 and len(pl.timer) == 0


class _Tab:
    def __init__(self, panes):
        self.window = _Win(panes)


class _Win:
    def __init__(self, panes):
        self._panes = panes

    def panes(self):
        return list(self._panes)


class _Sess:
    def __init__(self, *tabs):
        self.tabs = list(tabs)
        self.active_window = self.tabs[0].window
        self.popup = None


class _Srv:
    """`_gfx_anim_wake`/`_gfx_anim_scope`/`_attach_reader` 가 읽는 서버의 모양."""

    def __init__(self, loop):
        from pytmuxlib.serverio import ServerIOMixin
        from pytmuxlib.serverpty import ServerPtyMixin
        self.loop = loop
        self.running = True
        self.sessions = {}
        self.clients = []
        self._clipboard_panes = ServerIOMixin._clipboard_panes
        self._gfx_anim_wake = lambda p: ServerIOMixin._gfx_anim_wake(self, p)
        self._gfx_anim_scope = lambda: ServerIOMixin._gfx_anim_scope(self)
        self._gfx_display_ok = lambda: True
        self.attach = lambda p: ServerPtyMixin._attach_reader(self, p)

    def _stop_pane_feed(self, pane):
        pass


class _ReaderPty(_Pty):
    def start_reader(self, loop, on_data, on_eof, **kw):
        pass


def _anim_pane(clock):
    p = Pane(-1, -1, 20, 5)
    p.pty = _ReaderPty()
    p._gfx_engine().clock = clock
    return p


G = lambda k, d=b"": b"\x1b_G" + k + b";" + base64.b64encode(d) + b"\x1b\\"


async def test_real_server_wiring_plays_and_the_flush_carries_each_frame():
    """진짜 Pane(APC → ``gfx_anim_wake``) + 진짜 ``_attach_reader`` 배선 + 진짜 ``_gfx_anim_wake``/
    ``_gfx_anim_scope`` + 진짜 ``_append_img_frames`` — 앱이 ``s=3`` 만 보내면 시계가 프레임을 넘기고
    flush 가 바뀐 해시를 ``img-put``/``img-place`` 로 싣는다(패널을 dirty 로 안 만들어도)."""
    from pytmuxlib.serverio import ServerIOMixin
    clock = Clock()
    loop = Loop(clock)
    srv = _Srv(loop)
    p = _anim_pane(clock)
    srv.attach(p)
    assert p.gfx_anim_wake is not None, "_attach_reader 가 시계 훅을 안 꽂았다"
    c = _C()
    c.session = sess = _Sess(_Tab([p]))
    srv.sessions = {"s": sess}
    srv.clients = [c]
    p.feed(G(b"a=T,f=32,s=1,v=1,i=5,q=2", px(RED)))
    p.feed(G(b"a=f,f=32,s=1,v=1,i=5,z=50,q=2", px(GREEN)))
    p.feed(G(b"a=a,i=5,r=1,z=50") + G(b"a=a,i=5,s=3,v=1"))
    p.render(True)
    assert srv._gfx_anim.armed, "s=3 APC 가 서버 시계를 깨우지 않았다"
    img = p.gfx.images()[5]
    hashes = []
    for _ in range(12):                      # 30Hz flush 를 흉내 — dirty 는 안 건드린다
        loop.run(1 / 30)
        frames = {c: []}
        ServerIOMixin._append_img_frames(object(), frames, [c], p)
        for m in _decode(frames[c]):
            if m["t"] == "img-place":
                hashes.append(m["placements"][0]["hash"])
    f2 = img.anim.frames[0].hash
    assert hashes[:3] == [img.hash, f2, img.hash], hashes
    assert len(hashes) >= 6, "프레임이 바뀔 때마다 배치를 안 실었다"
    assert set(c._img_announced) == {img.hash, f2}
    # 그림을 그릴 클라가 떠나면(남은 클라는 ``img`` 를 광고 안 함) 넘기지 않는다 — 시계는 늦춰 둔다.
    plain = _C()
    plain.caps, plain.session = set(), sess
    srv.clients = [plain]
    at = img.anim.current
    seen = []
    for _ in range(20):
        loop.run(1 / 30)
        seen.append(img.anim.current)
    assert seen == [at] * 20 and srv._gfx_anim.armed, seen
    # 서버가 멈추면 시계는 다 놓고 다시 안 건다(종료 경로를 안 건드린다).
    srv.running = False
    loop.run(1.0)
    assert not srv._gfx_anim.armed and len(srv._gfx_anim) == 0 and not loop.pending()


def test_attach_reader_wakes_a_restored_animation():
    """재시작 복원은 APC 없이 애니메이션을 되살린다 — ``_attach_reader`` 가 시계에 올린다."""
    clock = Clock()
    src = _anim_pane(clock)
    src.feed(G(b"a=T,f=32,s=1,v=1,i=5,q=2", px(RED)))
    src.feed(G(b"a=f,f=32,s=1,v=1,i=5,q=2", px(GREEN)) + G(b"a=a,i=5,r=1,z=40,s=3,v=1"))
    st = src.gfx_export([kittygfx.PERSIST_MAX_BYTES])
    loop = Loop(clock)
    srv = _Srv(loop)
    p = _anim_pane(clock)
    p.gfx_restore(st)
    assert p.gfx.has_anim
    c = _C()
    c.session = sess = _Sess(_Tab([p]))
    srv.sessions, srv.clients = {"s": sess}, [c]
    srv.attach(p)
    assert srv._gfx_anim.armed, "복원한 애니메이션을 시계에 안 올렸다"
    loop.run(0.05)
    assert p.gfx.images()[5].anim.current == 2


def test_jumping_to_a_frame_with_c_restarts_its_gap():
    """kitty: ``a=a,c=`` 로 고른 프레임은 그 순간부터 제 간격만큼 보인다(``current_frame_shown_at``)."""
    pl = Play()
    pl.ctl("s=3,v=1")
    pl.loop.run(0.035)
    assert pl.cur() == 1
    pl.ctl("c=3")
    pl.loop.run(0.030)
    assert pl.cur() == 3, "고른 프레임을 제 간격만큼 보이지 않았다"
    pl.loop.run(0.015)
    assert pl.cur() == 1


# ── ⑨ 프레임 지우기(``a=d,d=f``/``d=F`` · 후속 7회차 · kitty ``handle_delete_frame_command``) ──────

def _four_frames(clock=None, budget=None):
    """2×1 그림 · 프레임 4장(뿌리 빨강 · 2 초록 · 3 파랑 · 4 투명) · 간격 10/20/30/40."""
    r = Rig(clock=clock, budget=budget)
    r.root(px(RED, RED), 2)
    for color, z in ((GREEN, 20), (BLUE, 30), (CLEAR, 40)):
        r.send("a=f,i=1,f=32,s=2,v=1,X=1,z=%d;" % z + b64(px(color, color)))
    r.send("a=a,i=1,r=1,z=10")
    r.codes()
    return r


def test_delete_frame_r_drops_that_frame_and_its_gap_and_frees_its_bytes():
    budget = ByteBudget()
    r = _four_frames(budget=budget)
    img = r.img()
    used, total = r.eng.used, budget.used
    r.send("a=d,d=f,i=1,r=2")
    assert r.codes() == [], "프레임 지우기에 답했다(kitty 는 안 한다)"
    a = r.img().anim
    assert a.count == 3 and a.gaps == [10, 30, 40], a.gaps
    assert [r.frame(k)[0] for k in (1, 2, 3)] == [RED, BLUE, CLEAR], "다른 프레임이 바뀌었다"
    assert r.eng.used == used - 8 and budget.used == total - 8, "지운 프레임의 바이트를 안 놓았다"
    assert r.img() is img, "뿌리가 아닌 프레임을 지웠는데 뿌리가 갈렸다"


def test_delete_frame_without_r_drops_the_root_and_promotes_frame_two():
    r = Rig()
    r.root(b"\x01\x02\x03\x04\x05\x06", 2, fmt=24)        # RGB 뿌리(6 바이트)
    r.send("a=f,i=1,f=32,s=2,v=1,z=70;" + b64(px(GREEN, BLUE)))
    r.send("a=f,i=1,f=32,s=2,v=1;" + b64(px(BLUE, BLUE)))
    r.codes()
    f2 = r.img().anim.frames[0]
    used = r.eng.used
    r.send("a=d,d=f,i=1")                                  # r 없음 = 1 번(뿌리 · kitty)
    img = r.img()
    assert img is f2 and img.anim is not None and img.anim.count == 2, "2 번이 새 뿌리가 되지 않았다"
    assert (img.id, img.fmt, r.frame(1)) == (1, 32, [GREEN, BLUE])
    assert img.anim.gaps == [70, kittygfx.DEFAULT_GAP], "뿌리의 간격을 안 지웠다"
    assert r.eng.used == used - 6, "옛 뿌리 바이트를 놓지 않았다"
    assert r.wire_hashes() == [f2.hash], "와이어가 새 뿌리를 안 실었다"
    assert r.eng.image_by_hash(f2.hash) is f2
    r.send("a=d,d=f,i=1,r=99")                             # 넘는 번호 = 마지막(kitty MIN)
    assert img.anim.count == 1 and r.frame(1) == [GREEN, BLUE]
    assert r.eng.used == 8 and r.codes() == []


def test_delete_frame_moves_the_current_frame_like_kitty():
    def at(cur, k):
        clock = Clock()
        r = _four_frames(clock)
        r.send("a=a,i=1,c=%d" % cur)
        shown = r.img().shown
        clock.t += 5
        r.send("a=d,d=f,i=1,r=%d" % k)
        a = r.img().anim
        return a.current, a.shown_at == clock.t, r.img().shown is shown

    # 지운 것보다 뒤 → 한 칸 당김(같은 그림 · 간격 시계는 그대로)
    assert at(3, 2) == (2, False, True)
    # 지운 것보다 앞 → 그대로
    assert at(1, 3) == (1, False, True)
    # 지금 프레임을 지움 → 그 자리에 다음 프레임 · 간격을 지금부터
    cur, reset, same = at(2, 2)
    assert (cur, reset, same) == (2, True, False)
    # 마지막(지금)을 지움 → 새 마지막으로 · 간격을 지금부터
    cur, reset, same = at(4, 4)
    assert (cur, reset, same) == (3, True, False)
    # 뿌리가 지금이고 뿌리를 지움 → 1 번(= 옛 2 번)
    cur, reset, same = at(1, 1)
    assert (cur, reset, same) == (1, True, False)


def test_delete_frame_on_a_lone_root_f_keeps_it_and_F_removes_the_image_and_its_children():
    r = Rig()
    r.root(px(RED), 1)                                     # 배치 있는 그림(프레임 없음)
    r.root(px(BLUE), 1, keys="a=t,i=2")
    r.send("a=p,i=2,P=1,H=2,V=0")                          # 1 번을 부모로 둔 상대 배치
    r.codes()
    r.send("a=d,d=f,i=1")
    assert 1 in r.eng.images() and len(r.eng.placements()) == 2, "d=f 가 뿌리뿐인 그림을 건드렸다"
    r.send("a=d,d=F,i=1")
    assert 1 not in r.eng.images(), "d=F 가 뿌리뿐인 그림을 안 지웠다(kitty remove_image)"
    assert r.eng.placements() == [], "지운 그림의 배치·자식 상대 배치가 남았다"
    assert r.codes() == []
    # 프레임이 있으면 F 도 프레임 하나만 지운다.
    r = _four_frames()
    r.send("a=d,d=F,i=1,r=2")
    assert 1 in r.eng.images() and r.img().anim.count == 3
    # I= 로도 고른다 · 프레임이 다 지워지면 뿌리만 남은 그림이다.
    r = Rig()
    r.root(px(RED), 1, keys="a=T,I=77")
    r.send("a=f,I=77,f=32,s=1,v=1;" + b64(px(GREEN)))
    img = next(iter(r.eng.images().values()))
    r.send("a=d,d=f,I=77,r=2")
    assert img.anim.count == 1 and not img.anim.running()


def test_delete_frame_misses_are_silent_and_touch_nothing():
    r = _four_frames()
    before = [r.frame(k) for k in (1, 2, 3, 4)]
    r.eng.put_sixel(1, 1, px(RED), r.ctx)
    six = next(i for i, im in r.eng.images().items() if im.sixel)
    for body in ("a=d,d=f,i=9,r=2", "a=d,d=f,r=2", "a=d,d=F,i=%d" % six, "a=d,d=F,I=5"):
        r.send(body)
    assert r.codes() == [], "kitty 는 프레임 지우기 실패에 답하지 않는다"
    assert [r.frame(k) for k in (1, 2, 3, 4)] == before
    assert six in r.eng.images(), "sixel 그림을 id 로 지웠다(앱이 부를 id 가 없다)"


def test_real_pane_delete_frame_changes_the_wire_and_releases_the_timer():
    """진짜 Pane(vtparse APC) → ``a=d,d=f`` → 진짜 ``_append_img_frames`` 가 새 지금 프레임의 해시를 싣고,
    프레임이 다 지워진 그림은 자동 재생 시계를 놓는다(진짜 ``_attach_reader``/``_gfx_anim_wake`` 배선)."""
    from pytmuxlib.serverio import ServerIOMixin
    from pytmuxlib import model
    clock = Clock()
    loop = Loop(clock)
    srv = _Srv(loop)
    p = _anim_pane(clock)
    srv.attach(p)
    c = _C()
    c.session = sess = _Sess(_Tab([p]))
    srv.sessions, srv.clients = {"s": sess}, [c]
    p.feed(G(b"a=T,f=32,s=1,v=1,i=5,q=2", px(RED)))
    p.feed(G(b"a=f,f=32,s=1,v=1,i=5,z=50,q=2", px(GREEN)) + G(b"a=a,i=5,r=1,z=50,c=2"))
    p.render(True)
    frames = {c: []}
    ServerIOMixin._append_img_frames(object(), frames, [c], p)
    img = p.gfx.images()[5]
    green = img.anim.frames[0]
    assert [m["placements"][0]["hash"] for m in _decode(frames[c]) if m["t"] == "img-place"] == [green.hash]
    with patched(model, REPLY_TO_CHILD=True):
        p.feed(G(b"a=d,d=f,i=5,r=2"))                     # 지금(초록) 프레임을 지운다 → 끝을 넘어 뿌리로
    p.render(True)
    frames = {c: []}
    ServerIOMixin._append_img_frames(object(), frames, [c], p)
    assert [m["placements"][0]["hash"] for m in _decode(frames[c]) if m["t"] == "img-place"] == [img.hash]
    assert p.pty.out == b"", "프레임 지우기에 답했다(종전 EINVAL 이 남았나)"
    # 돌던 애니메이션에서 프레임을 다 지우면 시계가 그 그림(과 패널)을 놓는다.
    p.feed(G(b"a=f,f=32,s=1,v=1,i=5,z=50,q=2", px(BLUE)) + G(b"a=a,i=5,s=3,v=1"))
    loop.run(0.06)
    assert srv._gfx_anim.armed, "재생을 시작하지 않았다(대조군)"
    p.feed(G(b"a=d,d=f,i=5,r=2"))
    loop.run(0.2)
    assert img.anim.count == 1 and img.anim.current == 1
    assert not srv._gfx_anim.armed and len(srv._gfx_anim) == 0, "프레임 없는 그림이 시계를 붙잡았다"


# ── ⑩ 기능 질의(``a=q,e=`` · 후속 7회차 · 스펙 «Querying support for protocol features») ─────────────

def _fq(body, display=True):
    r = Rig(display=display)
    r.send(body)
    return r.replies


def test_feature_query_echoes_the_supported_non_default_keys():
    # 스펙의 두 예 — 자리표시자·커서 정책 / 애니메이션 고치기·덮어쓰기(우리는 X=1 도 받는다).
    assert _fq("a=q,i=31,e=T,U=1,C=1") == ["\x1b_Gi=31,e=T,C=1,U=1;OK\x1b\\"]
    assert _fq("a=q,i=31,e=f,r=1,X=1") == ["\x1b_Gi=31,e=f,r=1,X=1;OK\x1b\\"]
    # 기본값(0)은 안 싣는다 · 상대 배치(음수 H) · 층(음수 z).
    assert _fq("a=q,i=7,e=p,C=0,P=3,H=-2,z=-1") == ["\x1b_Gi=7,e=p,z=-1,P=3,H=-2;OK\x1b\\"]
    # 지우기 · 재생 · 합성.
    assert _fq("a=q,i=7,e=d,d=F") == ["\x1b_Gi=7,e=d,d=F;OK\x1b\\"]
    assert _fq("a=q,i=7,e=a,s=3,v=1,c=2") == ["\x1b_Gi=7,e=a,s=3,v=1,c=2;OK\x1b\\"]
    assert _fq("a=q,i=7,e=c,r=1,c=2,C=1") == ["\x1b_Gi=7,e=c,r=1,c=2,C=1;OK\x1b\\"]
    assert _fq("a=q,i=7,e=t,f=100,o=z,t=d,N=1") == ["\x1b_Gi=7,e=t,t=d,o=z,f=100,N=1;OK\x1b\\"]


def test_feature_query_leaves_out_what_we_refuse():
    # 파일·공유메모리 매체(EPERM) · 너무 큰 변 · 모르는 지우기 모드 ·
    # 정지/재생 밖의 s · X=2(덮어쓰기는 1 뿐) · 파일용 S/O · 모르는 압축 · 정의 안 된 사용 힌트.
    assert _fq("a=q,i=1,e=T,t=f,f=8") == ["\x1b_Gi=1,e=T,f=8;OK\x1b\\"]
    assert _fq("a=q,i=1,e=t,t=s,f=16,S=9,O=3,o=x,N=2") == ["\x1b_Gi=1,e=t,f=16;OK\x1b\\"]
    assert _fq("a=q,i=1,e=f,f=100") == ["\x1b_Gi=1,e=f,f=100;OK\x1b\\"]
    assert _fq("a=q,i=1,e=f,f=24") == ["\x1b_Gi=1,e=f,f=24;OK\x1b\\"]
    assert _fq("a=q,i=1,e=t,s=%d,v=4" % (kittygfx.MAX_SIDE + 1)) == ["\x1b_Gi=1,e=t,v=4;OK\x1b\\"]
    assert _fq("a=q,i=1,e=d,d=q") == ["\x1b_Gi=1,e=d;OK\x1b\\"]
    assert _fq("a=q,i=1,e=a,s=4") == ["\x1b_Gi=1,e=a;OK\x1b\\"]
    assert _fq("a=q,i=1,e=f,X=2") == ["\x1b_Gi=1,e=f;OK\x1b\\"]
    assert _fq("a=q,i=1,e=T,C=2,U=2") == ["\x1b_Gi=1,e=T;OK\x1b\\"]
    # 모르는 동작 → e 없이 OK(스펙: e 가 없으면 미지원).
    assert _fq("a=q,i=1,e=x,U=1") == ["\x1b_Gi=1;OK\x1b\\"]


def test_feature_query_advertises_indexed_transmission_but_not_frames():
    for fmt in (8, 16):
        for action in "tTqf":
            reported = f",f={fmt}" if action != "f" else ""
            assert _fq(f"a=q,i=1,e={action},f={fmt};!!!!") == [
                f"\x1b_Gi=1,e={action}{reported};OK\x1b\\"]


def test_feature_query_honesty_id_and_quiet():
    assert _fq("a=q,i=31,e=T,U=1", display=False) == [
        "\x1b_Gi=31;ENOTSUP:no graphics capable client\x1b\\"], "그릴 클라가 없는데 지원한다고 답했다"
    assert _fq("a=q,e=T,U=1") == [], "i 없는 질의에 답했다(kitty)"
    assert _fq("a=q,I=5,e=T,U=1") == [], "I 만 있는 질의에 답했다(kitty 는 i 를 요구한다)"
    assert _fq("a=q,i=31,e=T,q=1") == [] and _fq("a=q,i=31,e=T,q=2") == []
    assert _fq("a=q,i=31,e=T,p=4,U=1") == ["\x1b_Gi=31,p=4,e=T,U=1;OK\x1b\\"]


def test_feature_query_stores_nothing_and_does_not_break_a_chunked_load():
    r = Rig()
    whole = b64(px(RED, GREEN))
    r.send("a=T,i=3,f=32,s=2,v=1,m=1;" + whole[:4])
    r.send("a=q,i=31,e=T,U=1;" + b64(px(BLUE)))           # 본문은 무시 · 조립 중인 전송은 그대로
    r.send("m=0;" + whole[4:])
    assert r.codes() == ["OK", "OK"]
    assert list(r.eng.images()) == [3] and pixels(r.img(3).data) == [RED, GREEN], "질의가 조립을 깼다"
    r.send("a=T,i=31,e=T,f=32,s=1,v=1;" + b64(px(BLUE)))  # 질의가 아닌 동작의 e 는 무시(kitty)
    assert r.codes() == ["OK"] and 31 in r.eng.images()


def test_real_pane_feature_query_reaches_the_pty():
    """진짜 Pane(vtparse APC) → 엔진 → ``Pane._reply_to_child`` → pty 로 기능 질의 답이 나간다."""
    from pytmuxlib import model
    p = Pane(-1, -1, 20, 5)
    p.pty = _Pty()
    p.gfx_display_ok = lambda: True
    with patched(model, REPLY_TO_CHILD=True):
        p.feed(G(b"a=q,i=31,e=f,r=1,X=1,f=100"))
    assert p.pty.out == b"\x1b_Gi=31,e=f,f=100,r=1,X=1;OK\x1b\\"
    assert p.gfx.images() == {}, "기능 질의가 그림을 저장했다"
