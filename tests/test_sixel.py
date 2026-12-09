"""sixel 그래픽(pytmux-793 S4) — `pytmuxlib.sixelgfx` 디코더 · vtparse DCS q 라우팅 · Pane 배치 ·
DA1 정직 · kitty 와 같은 와이어/영속 길.

관문: ① DCS ``q`` 만 sixel 로 간다(``$q``·``tmux;``·훅 없음은 종전대로 드롭) ② 픽셀이 스펙대로 풀린다
(비트 순서 · 반복 · ``$`` ``-`` · 색 정의 RGB/HLS · 투명/불투명 · 종횡비) ③ 커서 규칙(스크롤 모드 /
DECSDM) ④ 같은 저장소·배치 목록 → ``gfx_wire``·``img-*`` 프레임·영속이 그대로 나른다 ⑤ DA1 의 ``;4``
는 그릴 클라가 있을 때만 ⑥ 병적 입력(거대한 래스터·반복·띠·숫자·본문·일)은 실패로 끊긴다
⑦ 퍼즈(시드 고정): 같은 본문은 조각 경계와 무관하게 같은 결과이고, 실 Pane 에서 본문은 한 글자도
화면에 새지 않으며 뒤따르는 글은 그대로다(pytmux-793 sixel 후속 슬라이스).

뮤테이션 반증(실측 · 보고에 기록): Pane 의 ``dcs_hook=`` 제거 · ``da1_reply`` 꽂기 제거 ·
``put_sixel`` 의 덮인 배치 지우기 제거 · ``_gc_sixel`` 제거 · 커서 이동 제거 · 각 상한 제거.
"""
import base64
import json

import harness  # noqa: F401 (경로 설정)
from harness import patched
from pytmuxlib import kittygfx, model, sixelgfx
from pytmuxlib.kittygfx import GfxError
from pytmuxlib.model import Pane
from pytmuxlib.sixelgfx import SixelDecoder
from pytmuxlib.vtparse import VTTokenizer
from pytmuxlib.nativescreen import NativeScreen

RED = b"\xff\x00\x00\xff"
GREEN = b"\x00\xff\x00\xff"
BLACK = b"\x00\x00\x00\xff"
CLEAR = b"\x00\x00\x00\x00"


# ── 재료 ────────────────────────────────────────────────────────────────────
def decode(body: str, params=(0, 1), step=None):
    """본문 → (w, h, rgba) — ``step`` 을 주면 그 길이 조각으로 먹인다."""
    got = []
    d = SixelDecoder(list(params), done=lambda dd: got.append(dd))
    if step:
        for i in range(0, len(body), step):
            d.feed(body[i:i + step])
    else:
        d.feed(body)
    d.finish()
    assert got == [d], "finish 가 done 을 안 불렀다"
    return d.result()


def px(res, x, y):
    w, _h, data = res
    i = (y * w + x) * 4
    return data[i:i + 4]


class _Pty:
    def __init__(self):
        self.out = b""

    def write(self, b):
        self.out += b

    def set_winsize(self, rows, cols, pixels=None):
        pass


def _pane(rows=10, cols=40, history=None):
    p = Pane(-1, -1, cols, rows, history_limit=history)
    p.pty = _Pty()
    return p


def S(body: bytes, params: bytes = b"0;1") -> bytes:
    return b"\x1bP" + params + b"q" + body + b"\x1b\\"


# 20×40 빨강(10×20 셀 기본값으로 2칸 × 2줄): 래스터 + 띠 7개(42줄 — 칠한 범위가 크기다).
_BOX = b'"1;1;20;40#1;2;100;0;0' + b"-".join([b"!20~"] * 7)


def _text(p, y):
    return "".join(p.screen.buffer[y][x].data for x in range(p.cols)).rstrip()


# ── 디코더: 픽셀 ─────────────────────────────────────────────────────────────

def test_bits_are_lsb_on_top_and_color_comes_from_register():
    # '@' = 0x40 - 0x3F = 1 → 맨 위 픽셀 하나. 'B' = 3 → 위 두 픽셀.
    res = decode('"1;1#1;2;100;0;0#1@B')
    w, h, _ = res
    assert (w, h) == (2, 2)
    assert px(res, 0, 0) == RED and px(res, 0, 1) == CLEAR
    assert px(res, 1, 0) == RED and px(res, 1, 1) == RED


def test_repeat_dollar_and_dash():
    res = decode('"1;1#1;2;100;0;0#2;2;0;100;0#1!3~$#2@-#1@')
    w, h, _ = res
    assert (w, h) == (3, 7)
    assert px(res, 0, 0) == GREEN, "`$` 뒤 같은 띠를 다시 칠해 덮어야 한다"
    assert px(res, 1, 0) == RED and px(res, 2, 5) == RED
    assert px(res, 0, 6) == RED, "`-` 는 다음 띠(6픽셀 아래) 처음으로"
    assert px(res, 1, 6) == CLEAR


def test_hls_and_default_palette():
    # DEC HLS: 색상각 120 = 빨강, 240 = 초록, 0 = 파랑(표준과 다르다).
    res = decode('"1;1#1;1;120;50;100@#2;1;240;50;100@#3;1;0;50;100@#2@')
    assert px(res, 0, 0) == RED and px(res, 1, 0) == GREEN
    assert px(res, 2, 0) == b"\x00\x00\xff\xff"
    # 기본 팔레트(VT340): 레지스터 2 = 80% 빨강 13% 초록·파랑 → 정의 안 하고 고르면 그 색.
    res = decode('"1;1#2@')
    assert px(res, 0, 0) == bytes((204, 33, 33, 255))


def test_painting_after_redefine_keeps_old_pixels():
    res = decode('"1;1#1;2;100;0;0#1@#1;2;0;100;0#1@')
    assert px(res, 0, 0) == RED and px(res, 1, 0) == GREEN


def test_opaque_fills_with_background_and_raster_is_a_floor():
    res = decode('"1;1;4;3#1;2;100;0;0#1@', params=(0, 0))
    w, h, _ = res
    assert (w, h) == (4, 3), "불투명이면 래스터 크기가 바닥이다"
    assert px(res, 0, 0) == RED and px(res, 3, 2) == BLACK and px(res, 0, 1) == BLACK


def test_transparent_ignores_raster_size():
    res = decode('"1;1;4;3#1;2;100;0;0#1@', params=(0, 1))
    assert res[:2] == (1, 1)


def test_default_aspect_is_2_to_1_and_raster_overrides():
    res = decode("#1;2;100;0;0#1@", params=(0, 1))
    assert res[:2] == (1, 2), "P1=0 이면 비트 하나가 2 픽셀 줄"
    res = decode("#1;2;100;0;0#1@", params=(9, 1))
    assert res[:2] == (1, 1)
    res = decode('"1;1#1;2;100;0;0#1@', params=(0, 1))
    assert res[:2] == (1, 1), "래스터 속성의 1;1 이 P1 을 이긴다"
    res = decode('"1;2#1;2;100;0;0#1@', params=(9, 1))
    assert res[:2] == (2, 1), "Pad=2 → 가로로 두 번"


def test_nothing_painted_is_no_image():
    assert decode("#0;2;0;0;0") is None
    assert decode('"1;1;10;10') is None
    assert decode("") is None


def test_unknown_chars_are_ignored():
    a = decode('"1;1#1;2;100;0;0#1~~')
    b = decode('"1;1 #1;2;100;0;0\r\n#1~\x07~')
    assert a == b


def test_any_chunking_gives_the_same_image():
    body = '"1;1;7;9#1;2;100;0;0#22;1;240;50;100#1!5~$#22!7@-#1?~!3N'
    whole = decode(body, params=(0, 0))
    for step in (1, 2, 3, 5):
        assert decode(body, params=(0, 0), step=step) == whole, step


# ── 디코더: 상한(DoS) ────────────────────────────────────────────────────────

def _fails(body, params=(0, 1), step=None):
    try:
        decode(body, params, step)
    except GfxError as e:
        return e.code
    return None


def test_huge_raster_is_refused():
    assert _fails('"1;1;5000;10#1@') == "EFBIG"
    assert _fails('"1;1;10;5000#1@') == "EFBIG"
    assert _fails('"1;1;4096;4096#1@') is None


def test_huge_repeat_is_refused_without_painting_it():
    assert _fails("#1!4097~") == "EFBIG"
    assert _fails("#1!1234567890~") == "EFBIG", "10자리 숫자는 세지 않는다"
    assert _fails("#1!4096~") is None
    # 수천 자리 숫자 — int() 가 ValueError(자릿수 한도)를 내거나 오래 걸리기 전에 끊는다.
    assert _fails("#1!" + "9" * 5000 + "~") == "EFBIG"


def test_running_off_the_right_or_bottom_is_refused():
    assert _fails("#1" + "!4000~" + "!97~") == "EFBIG"
    assert _fails("#1@" + "-" * 683) == "EFBIG", "띠가 MAX_SIDE 밖으로"
    assert _fails('"1;1#1@' + "-" * 682 + "@") is None


def test_huge_parameter_numbers_are_refused():
    assert _fails("#1234567890;2;0;0;0") == "EFBIG"
    assert _fails('"1;1;1234567890;1') == "EFBIG"
    # 숫자만 끝없이 이어지는 미완성 명령(조각 경계 이월)도 끝이 있다.
    assert _fails("#" + "1" * 200, step=7) == "EFBIG"
    assert _fails("#" + ";" * 500, step=7) == "EFBIG", "세미콜론만 끝없이 — 이월이 자라지 않게"


def test_input_and_work_caps():
    with patched(sixelgfx, MAX_INPUT=100):
        assert _fails("#1" + "~$" * 60) == "EFBIG"
        assert _fails("#1" + "~$" * 40) is None
    with patched(sixelgfx, MAX_WORK=1000):
        assert _fails('"1;1#1' + "~" * 200) == "EFBIG", "글자당 6 번 쓰기 = 1400 일"
        assert _fails('"1;1#1' + "@" * 200) is None


def test_after_a_failure_the_rest_is_not_parsed():
    d = SixelDecoder([0, 1])
    d.feed('"1;1;9999;1#1')
    assert d.error is not None and d.rows == []
    d.feed("#1" + "~" * 1000)
    assert d.rows == [] and d.work == 0


def test_register_number_wraps():
    res = decode('"1;1#257;2;100;0;0#1@')
    assert px(res, 0, 0) == RED


def test_a_command_too_long_to_be_one_fails_however_it_is_split():
    """명령 하나(``#``·``"`` 의 매개변수 글)의 길이 상한은 조각 경계와 무관하다(이 슬라이스 · 퍼즈가
    찾음). 종전엔 이월(조각 끝)만 길이를 쟀다 — 그래서 ``#`` + 세미콜론 500 개는 통째로 오면 받고
    7 글자씩 오면 EFBIG 였고, 자릿수 9 를 지킨 다섯 매개변수(50 글자)는 그 반대였다. pty 가 읽는
    경계는 앱이 고르지 않으니 같은 바이트가 다른 그림이 되면 안 된다."""
    full = "#" + ";".join(["000000001", "000000002", "000000100", "000000000", "000000000"])
    assert len(full) == 50
    for step in (None, 7, len(full)):
        assert _fails(full + "@", step=step) is None, step
        assert _fails("#" + ";" * 500 + "@", step=step) == "EFBIG", step
        assert _fails(full + ";@", step=step) == "EFBIG", step
        # 데이터 글자 없이 끝나는 반복도 자릿수를 잰다(이월은 그 글자가 올지 모른 채 쥐고 있다).
        assert _fails("#1!" + "1" * 20 + "$@", step=step) == "EFBIG", step
        assert _fails("#1!5$@", step=step) is None, step


# ── 퍼즈(시드 고정) — 아무 본문 · 아무 조각 경계 ─────────────────────────────

_FUZZ_TOKENS = ["#1", "#2;2;100;0;0", "#3;1;120;50;100", "#999", '"1;1;30;12', '"2;1',
                "!3~", "!0@", "!40N", "!", "$", "-", "~", "@", "?", "A", "o", ";", "1", "99",
                "\r\n", "\x07", "\x18", "é", "٣", "#", '"', "#;;;", "#1;2;300;300;300",
                ";" * 12, "000000001;"]


def _fuzz_body(rnd) -> str:
    return "".join(rnd.choice(_FUZZ_TOKENS) for _ in range(rnd.randrange(0, 60)))


def _outcome(body, params, step):
    try:
        return decode(body, params, step)
    except GfxError as e:
        return e.code


def test_fuzz_decoder_never_raises_and_does_not_depend_on_chunking():
    """같은 본문은 어떻게 쪼개 와도 같은 결과(그림 또는 같은 오류 코드)다. 그림이면 크기 상한 안이고
    바이트 길이가 맞다. GfxError 밖의 예외는 그대로 시험을 떨군다(서버 루프로 새는 것과 같다)."""
    import random
    rnd = random.Random(793)
    for _ in range(400):
        body = _fuzz_body(rnd)
        params = (rnd.choice((0, 1, 2, 7, 9, 12345)), rnd.choice((0, 1, 2)))
        whole = _outcome(body, params, None)
        if isinstance(whole, tuple):
            w, h, data = whole
            assert 0 < w <= kittygfx.MAX_SIDE and 0 < h <= kittygfx.MAX_SIDE
            assert len(data) == w * h * 4
        for step in (1, rnd.randrange(2, 9)):
            assert _outcome(body, params, step) == whole, (body, params, step)


# ── vtparse: DCS q 만 sixel ──────────────────────────────────────────────────

class _Sink:
    def __init__(self, params, log):
        self.params, self.parts, self.done = params, [], False
        log.append(self)

    def feed(self, s):
        self.parts.append(s)

    def finish(self):
        self.done = True


def _tok():
    log = []
    scr = NativeScreen(20, 3)
    t = VTTokenizer(scr, dcs_hook=lambda params: _Sink(params, log))
    return t, scr, log


def _row(scr, y=0):
    return "".join(scr.buffer[y][x].data for x in range(scr.columns)).rstrip()


def test_vtparse_routes_dcs_q_with_params_and_prints_nothing():
    t, scr, log = _tok()
    t.feed(b"a\x1bP9;1;0q#1~~\x1b\\b")
    [s] = log
    assert s.params == [9, 1, 0] and "".join(s.parts) == "#1~~" and s.done
    assert _row(scr) == "ab"


def test_vtparse_no_params_and_c1_st():
    t, scr, log = _tok()
    t.feed("\x1bPq#1~\x9cz".encode("utf-8"))
    [s] = log
    assert s.params == [0] and "".join(s.parts) == "#1~" and s.done and _row(scr) == "z"


def test_vtparse_head_split_across_feeds():
    t, scr, log = _tok()
    data = b"\x1bP0;1q\"1;1#1~-~\x1b\\ok"
    for i in range(len(data)):
        t.feed(data[i:i + 1])
    [s] = log
    assert s.params == [0, 1] and "".join(s.parts) == '"1;1#1~-~' and s.done
    assert _row(scr) == "ok"


def test_vtparse_other_dcs_are_still_dropped():
    t, scr, log = _tok()
    t.feed(b"a\x1bP$qm\x1b\\b\x1bPtmux;\x1b\x1b[1m\x1b\\c\x1bP+q544e\x1b\\d"
           b"\x1bP" + b"1" * 40 + b"q~\x1b\\e")
    assert log == [], "sixel 이 아닌 DCS 가 sink 로 갔다"
    assert _row(scr) == "abcde"


def test_vtparse_without_hook_drops_dcs_q():
    scr = NativeScreen(20, 3)
    t = VTTokenizer(scr)
    t.feed(b"a\x1bPq#1~~\x1b\\b")
    assert _row(scr) == "ab"


# ── Pane: 배치 · 커서 ─────────────────────────────────────────────────────────

def test_pane_places_sixel_at_cursor_and_cursor_goes_below_the_image_col_0():
    """커서 규칙 = tmux(``screen_write_sixelimage``): 그림 **아래 줄 · 0열**(pytmux-793 후속 —
    글이 덮으면 sixel 을 지우므로 마지막 줄에 서면 다음 프롬프트가 그림을 지운다)."""
    p = _pane()
    p.feed(b"ab" + S(_BOX) + b"cd")
    imgs = p.gfx.images()
    [img] = imgs.values()
    assert (img.fmt, img.width, img.height, img.sixel) == (32, 20, 42, True)
    assert img.data[:4] == RED
    [pl] = p.gfx.placements()
    assert (pl.col, pl.abs_row, pl.cols, pl.rows) == (2, 0, 2, 3)
    assert (p.screen.cursor.x, p.screen.cursor.y) == (2, 3)
    assert _text(p, 3) == "cd", "커서는 그림 아래 줄 · 0열"


def test_pane_sixel_at_bottom_scrolls_and_the_image_moves_with_the_text():
    p = _pane(rows=5)
    p.feed(b"\x1b[5;3H" + S(_BOX))
    [pl] = p.gfx.placements()
    assert pl.abs_row == p.screen.scrolled + 1, "바닥에서 시작한 그림은 화면을 밀어 올린다"
    assert p.screen.scrolled == 3 and p.screen.cursor.y == 4 and p.screen.cursor.x == 0


def test_pane_decsdm_places_at_origin_clips_and_keeps_the_cursor():
    p = _pane(rows=2)
    p.feed(b"\x1b[?80h\x1b[2;5H" + S(_BOX))
    [pl] = p.gfx.placements()
    assert (pl.col, pl.abs_row, pl.rows) == (0, 0, 2)
    assert pl.src == (0, 0, 20, 40), "화면 높이(2줄 × 20px)에서 잘린다"
    assert (p.screen.cursor.x, p.screen.cursor.y) == (4, 1) and p.screen.scrolled == 0


def test_pane_redraw_in_place_replaces_and_frees_the_old_sixel():
    p = _pane()
    for _ in range(5):
        p.feed(b"\x1b[1;1H" + S(_BOX))
    assert len(p.gfx.placements()) == 1, "같은 자리를 다시 그리면 배치가 쌓이면 안 된다"
    assert len(p.gfx.images()) == 1, "덮인 sixel 그림은 놓아야 한다"


def test_pane_partial_overlap_keeps_both():
    p = _pane()
    p.feed(b"\x1b[1;1H" + S(_BOX) + b"\x1b[1;2H" + S(_BOX))
    assert len(p.gfx.placements()) == 2


def test_pane_cleared_sixels_are_freed_at_once():
    """ED 2 로 배치를 잃은 sixel 그림은 그 자리에서 놓는다(후속 4회차 — 종전엔 다음 sixel 이 올
    때까지 쓰레기로 패널·전체 예산과 재시작 영속 예산을 쥐고 있었다. 앱이 다시 부를 id 가 없다)."""
    p = _pane()
    p.feed(S(_BOX) + b"\x1b[2J")
    assert p.gfx.placements() == [] and p.gfx.images() == {}
    p.feed(b"\x1b[5;10H" + S(_BOX))
    assert len(p.gfx.images()) == 1, "배치 없는 sixel 그림(쓰레기)이 남았다"


def test_pane_garbage_is_freed_before_the_shared_budget_is_asked():
    """배치 없는 sixel 그림은 새 그림을 **저장하기 전에** 놓는다 — 서버 전체 예산이 빠듯할 때
    쓰레기 때문에 새 그림이 ENOSPC 로 거절되면 안 된다."""
    one = 20 * 42 * 4
    with patched(kittygfx, GLOBAL_BUDGET=kittygfx.ByteBudget(limit=one + one // 2)):
        p = _pane()
        p.feed(S(_BOX) + b"[2J" + b"[5;10H" + S(_BOX))
        assert len(p.gfx.placements()) == 1 and len(p.gfx.images()) == 1
        p.gfx.close()


def test_pane_kitty_placement_is_not_replaced_by_sixel():
    p = _pane()
    png = base64.b64encode(_png())
    p.feed(b"\x1b[1;1H\x1b_Ga=T,f=100,i=9,c=1,r=1,C=1;" + png + b"\x1b\\")
    p.feed(b"\x1b[1;1H" + S(_BOX))
    assert 9 in p.gfx.images() and len(p.gfx.placements()) == 2


def test_pane_failed_or_empty_sixel_leaves_no_engine_and_prints_nothing():
    p = _pane()
    p.feed(b"x" + S(b'"1;1;9999;9999#1~') + S(b"#0;2;0;0;0") + b"y")
    assert p.gfx is None and _text(p, 0) == "xy"


def test_pane_alt_screen_sixel_lives_in_the_alt_layer():
    p = _pane()
    p.feed(b"\x1b[?1049h" + S(_BOX))
    assert len(p.gfx.images(alt=True)) == 1 and p.gfx.images() == {}
    p.feed(b"\x1b[?1049l")
    assert p.gfx.images(alt=True) == {}


def test_fuzz_pane_stream_never_leaks_text_and_text_after_survives():
    """퍼즈(시드 고정) — 실 Pane 에 sixel·다른 DCS·tmux 통과를 섞은 바이트를 아무 경계로 쪼개 먹인다.
    본문 글자는 한 칸도 화면에 새면 안 되고(화면의 글 = 우리가 쓴 표지뿐), 뒤따르는 표지는 그대로
    남아야 하며, 예외는 하나도 Pane 밖으로 나오면 안 된다. 배치는 늘 그림을 가리킨다."""
    import random
    rnd = random.Random(7930)
    for n in range(120):
        p = _pane(rows=12, cols=40)
        parts = []
        for _ in range(rnd.randrange(1, 4)):
            kind = rnd.randrange(4)
            body = _fuzz_body(rnd).encode("utf-8")
            if kind == 0:
                parts.append(S(body, rnd.choice((b"", b"0;1", b"9;0", b"2;1;0", b"7"))))
            elif kind == 1:
                parts.append(b"\x1bP$q" + body + b"\x1b\\")            # DECRQSS — 드롭
            elif kind == 2:
                parts.append(b"\x1bPtmux;" + S(body).replace(b"\x1b", b"\x1b\x1b") + b"\x1b\\")
            else:
                parts.append(b"\x1bP+q544e\x1b\\")                     # XTGETTCAP — 드롭
        tag = ("Z%dQ" % n).encode()
        data = b"".join(parts) + b"\x1b[1;30H" + tag
        i = 0
        while i < len(data):
            k = rnd.randrange(1, 40)
            p.feed(data[i:i + k])
            i += k
        text = "".join(_text(p, y) for y in range(p.rows)).replace(" ", "")
        assert text == tag.decode(), (n, text, data[:200])
        if p.gfx is not None:
            for alt in (False, True):
                imgs = p.gfx.images(alt=alt)
                for pl in p.gfx.placements(alt=alt):
                    assert pl.image_id in imgs
                for img in imgs.values():
                    assert len(img.data) == img.width * img.height * 4
            p.gfx.close()


def test_control_no_image_corpus_never_builds_an_engine():
    """대조군: 이미지 없는 바이트열(sixel 이 아닌 DCS 포함)은 엔진을 만들지 않는다."""
    p = _pane()
    p.feed(b"hello\r\n\x1b[31mred\x1b[0m\r\n\x1bP$qm\x1b\\\x1bP1$r0m\x1b\\done")
    assert p.gfx is None and _text(p, 2) == "done"


# ── DA1 정직 ─────────────────────────────────────────────────────────────────

def test_da1_advertises_sixel_only_with_a_drawing_client():
    p = _pane()
    with patched(model, REPLY_TO_CHILD=True):
        p.feed(b"\x1b[c")
        assert p.pty.out == b"\x1b[?6c"
        p.pty.out = b""
        p.gfx_display_ok = lambda: True
        p.feed(b"\x1b[c")
        assert p.pty.out == b"\x1b[?62;4c"
        p.pty.out = b""
        p.feed(b"\x1b[?1049h\x1b[c")              # alt 화면도 같은 훅
        assert p.pty.out == b"\x1b[?62;4c"
        p.pty.out = b""
        p.gfx_display_ok = lambda: False
        p.feed(b"\x1b[c")
        assert p.pty.out == b"\x1b[?6c", "클라가 떠나면 광고도 접는다"


def test_da1_has_no_reply_on_windows_conpty():
    p = _pane()
    p.gfx_display_ok = lambda: True
    with patched(model, REPLY_TO_CHILD=False):
        p.feed(b"\x1b[c")
    assert p.pty.out == b""


def test_da1_follows_the_server_display_judgement():
    """서버의 판정(`_gfx_display_ok` — img 광고 · 원격 보기 제외)이 DA1 에도 그대로 간다."""
    from pytmuxlib.serverio import ServerIOMixin

    class _Cl:
        def __init__(self, caps, remote_view=False):
            self.caps, self.remote_view = set(caps), remote_view

    class _Srv:
        clients = [_Cl({"cwd"}), _Cl({"img"}, remote_view=True)]

    srv = _Srv()
    p = _pane()
    p.gfx_display_ok = lambda: ServerIOMixin._gfx_display_ok(srv)
    assert p._da1() == model.Pane.DA1_PLAIN
    srv.clients = srv.clients + [_Cl({"img"})]
    assert p._da1() == model.Pane.DA1_SIXEL


# ── 같은 와이어 · 영속 ───────────────────────────────────────────────────────

def _png():
    import struct
    import zlib

    def ch(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    rows = b"\x00" + b"\x00\x00\xff\xff"
    return (b"\x89PNG\r\n\x1a\n" + ch(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 6, 0, 0, 0))
            + ch(b"IDAT", zlib.compress(rows)) + ch(b"IEND", b""))


class _C:
    def __init__(self, caps):
        self.caps = set(caps)
        self.remote_view = False
        self.fold = {}
        self.fold_scroll = {}
        self._img_place = {}
        self._img_announced = set()


def test_sixel_rides_the_kitty_wire():
    from pytmuxlib.serverio import ServerIOMixin
    p = _pane()
    p.feed(b"\x1b[2;3H" + S(_BOX))
    p.render(True)
    [img] = p.gfx.images().values()
    [w] = p.gfx_wire()
    assert w["hash"] == img.hash and (w["col"], w["cols"], w["rows"]) == (2, 2, 3)
    assert w["row"] - p._last_top == 1
    c = _C({"img"})
    frames = {c: []}
    ServerIOMixin._append_img_frames(object(), frames, [c], p)
    put, place = [json.loads(bytes(f)[4:].decode("utf-8")) for f in frames[c]]
    assert put["t"] == "img-put" and put["fmt"] == 32 and (put["w"], put["h"]) == (20, 42)
    assert place["placements"][0]["hash"] == img.hash
    assert p.gfx.image_by_hash(img.hash) is img


def test_sixel_survives_restart_export_and_keeps_its_flag():
    p = _pane()
    p.feed(b"\x1b[2;3H" + S(_BOX))
    d = p.gfx_export([kittygfx.PERSIST_MAX_BYTES])
    assert d["main"]["images"][0]["sixel"] == 1
    q = _pane()
    q.gfx_restore(d)
    [img] = q.gfx.images().values()
    assert img.sixel and img.fmt == 32 and img.data[:4] == RED
    [pl] = q.gfx.placements()
    assert (pl.col, pl.abs_row) == (2, 1)
