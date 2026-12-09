"""sixel 그래픽 디코더 — 서버 쪽(pytmux-793 S4).

스펙: DEC VT330/340 Graphics Programming 14장(https://vt100.net/docs/vt3xx-gp/chapter14.html).
앱은 DCS ``ESC P <P1>;<P2>;<P3> q <sixel 데이터> ESC \\`` 로 그림을 보낸다. 이 모듈은 그 **본문을
흘러오는 대로(조각 단위로)** 받아 RGBA 픽셀로 푼다 — 파서(vtparse)는 DCS ``q`` 만 여기로 넘기고,
패널(model.Pane)은 다 푼 결과를 kitty 엔진(``kittygfx.ImageEngine.put_sixel``)의 **같은 그림 저장소와
배치 목록**에 넣는다. 그래서 와이어(``img-*``)·원격 중계·재시작 영속·GUI 그리기는 kitty 것을 그대로 탄다.

해석하는 것:
  · 데이터 글자 ``?``..``~`` (값 = 글자 - 0x3F, 아래로 6 픽셀 · 낮은 비트가 위)
  · ``!<n><글자>`` 반복 · ``#<c>`` 색 고르기 · ``#<c>;<u>;<x>;<y>;<z>`` 색 정의(u=1 HLS · u=2 RGB %)
  · ``"<Pan>;<Pad>;<Ph>;<Pv>`` 래스터 속성(픽셀 종횡비 + 크기) · ``$`` 줄 처음으로 · ``-`` 다음 띠(6 픽셀 아래)
  그 밖의 글자는 무시한다(스펙: 알 수 없는 글자는 버린다).

결정(foot 의 sixel.c 와 같은 쪽으로 — xterm·foot·mlterm 이 대체로 같다):
  · ``P1`` 종횡비: 2→5:1 · 3,4→3:1 · 7,8,9→1:1 · 그 밖(0,1,5,6 포함)→2:1. 래스터 속성의 ``Pan;Pad`` 가
    오면(아직 아무 픽셀도 안 칠했을 때만) 그것이 이긴다(각각 1..5 로 자른다). ``img2sixel`` 은 ``"1;1;W;H``
    를 내므로 실제 그림은 거의 1:1 이다.
  · ``P2=1`` 이면 안 칠한 픽셀은 **투명**, 아니면 레지스터 0 의 처음 색(검정)으로 **불투명**하게 채운다.
  · 크기 = 칠한 범위. 불투명이면 래스터 속성의 ``Ph×Pv`` 가 바닥이다(그보다 작아지지 않는다).
  · 색은 **칠할 때** 정해진다(나중에 레지스터를 고쳐도 이미 칠한 픽셀은 안 바뀐다 — 요즘 단말의 동작).
  · 색 레지스터는 ``MAX_REGISTERS``(256)개 — 번호가 넘으면 나머지로 접는다.

⛔ **상한(DoS)** — 서버는 단일 스레드 asyncio 루프라 이 디코드가 곧 모든 패널의 지연이다:
  · 그림 한 변 ``kittygfx.MAX_SIDE``(4096) — 래스터 속성이 그보다 크거나, 반복(``!``)·띠(``-``)가 그 밖으로
    나가면 그 그림은 **통째로 실패**한다(앞부분만 그리지 않는다 — 반쪽 그림은 잘린 base64 처럼 쓰레기다).
  · 반복 수·매개변수 숫자는 9자리까지(그 이상은 실패) — 거대한 숫자 문자열의 ``int()`` 비용을 막는다.
  · 본문 전체 ``MAX_INPUT`` 글자 — 넘으면 실패하고 나머지는 **세지도 않고** 버린다.
  · 칠하기 일 ``MAX_WORK`` — 글자 수만 세면 「모든 비트가 선 글자 × 세로 배율 5」 같은 입력이 글자당
    30 번 쓰기를 시킨다. 실측(이 Windows 박스): 800×600·64색 실사형 본문 179K 글자 = 0.055초, 최악형
    본문 1MiB = 0.8~2.3초(상한 없을 때) → 두 상한을 걸고 최악형을 끝까지 먹이면 0.9~1.3초에서
    실패로 끊긴다. 그보다 큰
    그림은 실패한다(상한이지 조용한 손실이 아니다 — 앱은 DA1 을 보고 sixel 을 고른 것이다).
  · 메모리는 칠한 범위만큼만 잡는다(줄마다 bytearray · 최대 MAX_SIDE² × 4 = ``MAX_IMAGE_BYTES``).
  실패한 그림은 조용히 버린다 — sixel 에는 응답 통로가 없다(kitty 의 ``a=q`` 같은 것이 없다).
"""
from __future__ import annotations

import colorsys
import re
from typing import Callable, Optional

from .kittygfx import MAX_IMAGE_BYTES, MAX_SIDE, GfxError

MAX_INPUT = 4 << 20             # DCS q 본문 한 개의 글자 수 상한
MAX_WORK = 6_000_000            # 그림 한 장의 칠하기 일(픽셀 줄 조각 쓰기 + 데이터 글자) 상한
MAX_REGISTERS = 256
_MAX_DIGITS = 9
# 명령 하나(``#``·``"`` 뒤)의 매개변수 글 길이 상한 — 9자리 숫자 다섯과 세미콜론 넷(색 정의가 가장
# 길다). 통째로 온 명령(``_nums``)과 조각 끝에 걸린 이월(``feed``)이 **같은 값**을 잰다: 종전엔
# 이월만 재서 같은 본문이 pty 읽기 경계에 따라 받히기도 하고 거절되기도 했다(퍼즈가 찾음).
_MAX_PARAM_TEXT = 5 * _MAX_DIGITS + 4

# VT340 기본 팔레트(0..15 · RGB 백분율) — 스펙 표 2-3.
_VT340 = ((0, 0, 0), (20, 20, 80), (80, 13, 13), (20, 80, 20), (80, 20, 80), (20, 80, 80),
          (80, 80, 20), (53, 53, 53), (26, 26, 26), (33, 33, 60), (60, 26, 26), (33, 60, 33),
          (60, 33, 60), (33, 60, 60), (60, 60, 33), (80, 80, 80))

# ``!`` 뒤 데이터 글자는 선택이다 — 글자 없는 ``!<숫자>`` 도 한 토큰으로 읽어 자릿수 상한을 잰다(그래야
# 이월이 쥔 ``!<숫자>`` 와 통째로 온 것이 같은 판정을 받는다). 글자가 없으면 반복할 것이 없어 무시.
_TOKEN = re.compile(r'!(\d*)([?-~]?)|#([\d;]*)|"([\d;]*)|([?-~]+)|([$-])')
# 조각 끝에 걸린 미완성 명령(다음 조각과 이어 읽는다) — 숫자·세미콜론만 남은 ``#`` ``"`` ``!``.
_TAIL = re.compile(r'(?:[#"][\d;]*|!\d*)\Z')
_BITS = [tuple(b for b in range(6) if v >> b & 1) for v in range(64)]
_TRANSPARENT = b"\0\0\0\0"


def _pct(v: int) -> int:
    return min(100, v) * 255 // 100


def _rgba(r: int, g: int, b: int) -> bytes:
    return bytes((r, g, b, 255))


def _default_palette() -> list:
    pal = [_rgba(_pct(r), _pct(g), _pct(b)) for r, g, b in _VT340]
    pal.extend([_rgba(0, 0, 0)] * (MAX_REGISTERS - len(pal)))
    return pal


def _aspect(p1: int) -> int:
    """P1 → 세로 배율(pan)."""
    if p1 == 2:
        return 5
    if p1 in (3, 4):
        return 3
    if p1 in (7, 8, 9):
        return 1
    return 2


def _hls(h: int, l: int, s: int) -> bytes:
    # DEC HLS 의 색상각은 파랑=0 · 빨강=120 · 초록=240 → 표준(빨강=0)으로 240 돌린다.
    r, g, b = colorsys.hls_to_rgb(((h % 360) + 240) % 360 / 360.0,
                                  min(100, l) / 100.0, min(100, s) / 100.0)
    return _rgba(round(r * 255), round(g * 255), round(b * 255))


def _nums(text: str) -> list:
    """``1;2;;3`` → [1, 2, 0, 3]. 9자리를 넘는 숫자 · ``_MAX_PARAM_TEXT`` 를 넘는 글은 GfxError(EFBIG)."""
    if len(text) > _MAX_PARAM_TEXT:
        raise GfxError("EFBIG", "sixel parameter too large")
    out = []
    for p in text.split(";"):
        if len(p) > _MAX_DIGITS:
            raise GfxError("EFBIG", "sixel parameter too large")
        out.append(int(p) if p else 0)
    return out


class SixelDecoder:
    """DCS ``q`` 본문 하나 — ``feed`` 로 조각을 받고 ``finish`` 에서 끝난다.

    ``params`` = DCS 의 P1;P2;P3. ``done(decoder)`` — ``finish`` 가 부른다(패널이 ``result()`` 를
    읽어 배치한다). ``feed`` 는 예외를 내지 않는다 — 오류는 ``error`` 에 담고 나머지 입력을 버린다."""

    def __init__(self, params: list, done: Optional[Callable[["SixelDecoder"], None]] = None) -> None:
        p1 = params[0] if len(params) > 0 else 0
        p2 = params[1] if len(params) > 1 else 0
        self.done = done
        self.transparent = p2 == 1
        self.pan = _aspect(p1)          # 세로 배율(sixel 비트 하나가 칠하는 픽셀 줄 수)
        self.pad = 1                    # 가로 배율
        self.palette = _default_palette()
        self.fill = _TRANSPARENT if self.transparent else self.palette[0]
        self.color = self.palette[0]
        self.rows: list = []            # 픽셀 줄마다 RGBA bytearray(칠한 데까지만)
        self.x = 0                      # 지금 픽셀 열
        self.band = 0                   # 지금 띠의 맨 위 픽셀 줄
        self.width = 0                  # 칠한 범위(가장 오른쪽 + 1)
        self.raster = (0, 0)            # 래스터 속성 Ph×Pv(배율 적용 뒤)
        self.painted = False
        self.size = 0                   # 지금까지 받은 글자 수
        self.work = 0                   # 지금까지 한 칠하기 일(MAX_WORK)
        self.carry = ""
        self.error: Optional[GfxError] = None
        self.finished = False

    # ── 입력 ──
    def feed(self, s: str) -> None:
        if self.error is not None or not s:
            return
        self.size += len(s)
        if self.size > MAX_INPUT:
            self._fail(GfxError("EFBIG", "sixel data too long"))
            return
        if self.carry:
            s, self.carry = self.carry + s, ""
        m = _TAIL.search(s)
        if m is not None:
            self.carry, s = s[m.start():], s[:m.start()]
            if len(self.carry) > 1 + _MAX_PARAM_TEXT:      # 숫자만 끝없이 — 명령이 아니다
                self._fail(GfxError("EFBIG", "sixel parameter too large"))
                return
        try:
            self._parse(s)
        except GfxError as e:
            self._fail(e)

    def finish(self) -> None:
        """ST 가 왔다 — 남은 조각을 마저 읽고 ``done`` 을 부른다."""
        if self.finished:
            return
        self.finished = True
        if self.carry and self.error is None:
            tail, self.carry = self.carry, ""
            try:
                self._parse(tail)
            except GfxError as e:
                self._fail(e)
        if self.done is not None:
            self.done(self)

    def _fail(self, e: GfxError) -> None:
        self.error = e
        self.rows = []                  # 모은 픽셀도 즉시 놓는다
        self.carry = ""

    # ── 해석 ──
    def _parse(self, s: str) -> None:
        for m in _TOKEN.finditer(s):
            run = m.group(5)
            if run is not None:
                for ch in run:
                    self._sixel(ord(ch) - 0x3F, 1)
                continue
            rep = m.group(2)
            if rep is not None:
                n = m.group(1)
                if len(n) > _MAX_DIGITS:
                    raise GfxError("EFBIG", "sixel repeat too large")
                if not rep:
                    continue
                self._sixel(ord(rep) - 0x3F, max(1, int(n) if n else 1))
                continue
            col = m.group(3)
            if col is not None:
                self._color(_nums(col))
                continue
            ras = m.group(4)
            if ras is not None:
                self._raster(_nums(ras))
                continue
            if m.group(6) == "$":
                self.x = 0
            else:
                self.x = 0
                self.band += 6 * self.pan
                if self.band >= MAX_SIDE:
                    raise GfxError("EFBIG", "image too large")

    def _color(self, nums: list) -> None:
        idx = nums[0] % MAX_REGISTERS
        if len(nums) >= 5:
            u, a, b, c = nums[1:5]
            if u == 1:
                self.palette[idx] = _hls(a, b, c)
            elif u == 2:
                self.palette[idx] = _rgba(_pct(a), _pct(b), _pct(c))
            # 그 밖의 좌표계는 무시(스펙)
        self.color = self.palette[idx]

    def _raster(self, nums: list) -> None:
        nums = nums + [0] * (4 - len(nums))
        pan, pad, ph, pv = nums[:4]
        if not self.painted:
            if pan:
                self.pan = max(1, min(5, pan))
            if pad:
                self.pad = max(1, min(5, pad))
        w, h = ph * self.pad, pv * self.pan
        if w > MAX_SIDE or h > MAX_SIDE:
            raise GfxError("EFBIG", "image too large")
        self.raster = (w, h)

    def _sixel(self, v: int, n: int) -> None:
        span = n * self.pad
        x0, x1 = self.x, self.x + span
        if x1 > MAX_SIDE:
            raise GfxError("EFBIG", "image too large")
        self.x = x1
        bits = _BITS[v]
        pan = self.pan
        self.work += 1 + len(bits) * pan
        if self.work > MAX_WORK:
            raise GfxError("EFBIG", "sixel data too complex")
        if not bits:
            return
        top = self.band + bits[-1] * pan + pan
        if top > MAX_SIDE:
            raise GfxError("EFBIG", "image too large")
        rows, fill = self.rows, self.fill
        while len(rows) < top:
            rows.append(bytearray())
        paint = self.color * span
        a, b = x0 * 4, x1 * 4
        for bit in bits:
            y = self.band + bit * pan
            for k in range(pan):
                row = rows[y + k]
                if len(row) < a:
                    row.extend(fill * ((a - len(row)) // 4))
                row[a:b] = paint
        if x1 > self.width:
            self.width = x1
        self.painted = True

    # ── 결과 ──
    def result(self) -> Optional[tuple]:
        """(폭, 높이, RGBA 바이트) — 칠한 것이 없으면 None. 실패했으면 GfxError."""
        if self.error is not None:
            raise self.error
        if not self.painted:
            return None
        w, h = self.width, len(self.rows)
        if not self.transparent:
            w, h = max(w, self.raster[0]), max(h, self.raster[1])
        if w * h * 4 > MAX_IMAGE_BYTES:
            raise GfxError("EFBIG", "image too large")
        stride, fill = w * 4, self.fill
        out = bytearray()
        for y in range(h):
            row = self.rows[y] if y < len(self.rows) else b""
            if len(row) >= stride:
                out += row[:stride]
            else:
                out += row
                out += fill * ((stride - len(row)) // 4)
        self.rows = []
        return w, h, bytes(out)
