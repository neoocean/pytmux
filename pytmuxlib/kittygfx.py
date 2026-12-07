"""kitty 그래픽 프로토콜 엔진 — 서버 쪽(pytmux-793 S1 · 와이어 0).

스펙: https://sw.kovidgoyal.net/kitty/graphics-protocol/ — 앱은 APC ``ESC _ G <키>;<본문> ESC \\``
로 그림을 보낸다. 이 모듈은 **APC 본문 한 개**(``G`` 다음부터 ST 앞까지)를 받아 해석한다:
키 파싱 · ``m=1`` 청크 조립 · base64 / ``o=z`` 디코드 · 포맷 검증 · 저장 · 배치 · 삭제 · 질의 응답.
파서(vtparse)와 패널(model.Pane)은 이것을 **부르기만** 한다 — 상태는 전부 여기 산다.

설계 SSOT = 트래커 `pytmux-793` 댓글(§3 원칙 · §5 S1). 이 파일이 지키는 것:

⛔ **전송 매체는 직접(``t=d``)만 받는다.** ``t=f``(파일) · ``t=t``(임시 파일) · ``t=s``(공유메모리)는
   본문이 **서버 쪽 경로**다 — 그것을 열면 «패널 출력(= 원격 셸·``cat`` 한 파일·남이 만든 글)이
   서버의 파일을 읽게 하는» 통로가 된다(pytmux-22 와 같은 논리). 그래서 이 모듈은 **파일 시스템을
   아예 안 만진다** — ``open``·``os`` 를 import 하지도 않는다. 시험이 그것을 재는 대조군을 갖는다.

⛔ **상한 안에서만 디코드한다**(서버는 단일 스레드 asyncio 루프다). 픽셀 ``MAX_SIDE``² ·
   그림 한 장 ``MAX_IMAGE_BYTES`` · 패널 ``MAX_PANE_BYTES``(넘치면 LRU 축출) · 전체
   ``MAX_TOTAL_BYTES``(공유 예산 — 넘치면 거절) · 패널당 그림 ``MAX_IMAGES`` · 화면당 배치
   ``MAX_PLACEMENTS``. ``o=z`` 압축은 ``max_length`` 로 **기대 크기+1 까지만** 푼다(압축 폭탄).

★ **PNG 는 픽셀을 디코드하지 않는다**(설계 §7 · 사람 결정 2 의 권장안). 새 의존(Pillow 등) 없이
   stdlib 만으로 시그니처 · 청크 구조 · 청크별 CRC · IHDR(폭·높이·비트 깊이·색 형식)·IDAT 존재 ·
   IEND 끝을 검증하고 **크기는 IHDR 에서** 얻는다. 폭탄 PNG(작은 바이트 → 거대한 IHDR)는 IHDR 의
   픽셀 상한으로 거절된다. IDAT 의 zlib 스트림 자체는 서버가 풀지 않는다 — 그것을 푸는 것은
   S2 의 GUI 클라이고, 클라 디코더는 IHDR 크기(= 여기서 상한을 통과한 값)로 버퍼를 잡는다.

★ **배치 앵커 = 스크롤 카운터**(설계 §3-1). 배치는 «화면 몇째 줄» 이 아니라
   ``abs_row = <그때까지 그 화면이 위로 스크롤한 줄 수> + <커서 y>`` 로 저장한다. 화면이 n 줄
   스크롤하면 카운터가 n 늘고 배치의 화면 줄(``abs_row - scrolled``)이 저절로 n 줄 올라간다 —
   배치를 하나하나 고칠 필요가 없다. 스크롤백 보관 한도(``history_len``) 밖으로 밀려난 배치는
   ``prune`` 이 해제한다. 카운터는 **단조 증가**이므로 스크롤백이 잘려도(deque maxlen) 안 어긋난다.

★ **alt 화면은 따로 산다**(kitty 의 main/alt 그래픽 매니저와 같다): 그림과 배치가 화면별로
   있고, alt 를 떠나면 alt 쪽은 통째로 버린다.

★ **질의 정직**(설계 §3-9): 그림을 그릴 클라가 없으면(``display_ok()`` 가 거짓 — S1 에서는
   와이어가 없으므로 늘 거짓) ``a=q`` 에 ``ENOTSUP`` 으로, 화면에 놓는 동작(``a=T``/``a=p``)에도
   ``ENOTSUP`` 으로 답한다. 앱이 «지원한다» 고 믿고 아무도 안 그리는 유령 그림을 막는다. 저장만
   하는 ``a=t`` 는 실제로 저장됐으므로 ``OK`` 다. 응답은 ``reply`` 콜백(= 패널 pty 입력 ·
   ``Pane._reply_to_child`` — Windows 는 거기서 막힌다)으로 나가고, 스펙대로 ``i``/``I`` 가 있을
   때만 · ``q`` 가 허락할 때만 보낸다. 응답 바이트는 **우리가 만든 고정 형식**(숫자 id + 고정
   오류 문구)이다 — 앱이 보낸 글을 되돌려 보내지 않는다(개행 없음 → 셸 주입 불가).

S2(와이어 · pytmux-793): ``wire_placements``·``image_by_hash`` 를 서버(``serverio``)가 불러
``img-put``/``img-place``/``img-data`` 로 나른다. ``display_ok`` 는 이제 «``img`` 를 광고한 클라가
붙어 있나» 다(``Pane.gfx_display_ok`` ← 서버가 꽂는다).

★ **셀 픽셀 크기**(S2 나머지): ``cell_px()`` 가 그 패널의 지금 셀 크기(장치 픽셀)를 준다 —
   GUI 클라가 ``hello``/``resize`` 의 ``cw``·``ch`` 로 알린 값(``Pane.cell_px`` ← 서버가 세션의
   «기준 클라» 값을 꽂는다). 아무도 안 알렸으면 ``DEFAULT_CELL_PX`` 다. ``c``/``r`` 이 없는 배치의
   셀 수가 이 값으로 셈해진다.

★ **재시작 영속**(S3 · 설계 §3-6 의 «2단계»를 당겼다): 세션유지 재시작(``restart-all``)은
   ``export_state``/``restore_state`` 로 그림 **바이트까지** 상태 파일에 싣는다. 결정과 그 상한:
   · 서버 전체 ``PERSIST_MAX_BYTES``(16MiB · 원시 바이트 — base64 로 파일은 ~21MiB)까지,
     **최근에 쓴 그림부터** 싣는다. 넘치는 그림과 그 배치는 재시작 뒤 **사라진다**(평소 상한
     ``MAX_TOTAL_BYTES`` 256MiB 를 다 싣지 않는 까닭: 상태 파일은 ``json.dump`` 한 방이고 재시작
     창 안에서 쓰고 읽는다 — 그 창이 길어지면 셸 출력이 그동안 쌓인다).
   · 배치 줄은 화면 기준(``srow``)으로 싣는다 — 복원이 스크롤백+화면 글을 같은 줄 수로 다시
     피드하므로 같은 글 옆에 다시 선다. 청크 조립 중인 전송(``pending``)은 싣지 않는다(앱은 그
     전송이 끝났다는 답을 못 받았다 — 다시 보낸다).
   · 복원 값은 평소 저장 경로와 **같은 상한·검증**을 다시 지난다(상태 파일 변조 심층방어).

★ **sixel 도 이 엔진에 산다**(S4): ``sixelgfx`` 가 DCS ``q`` 를 RGBA 로 풀고 ``put_sixel`` 이 같은
   저장소·배치 목록에 넣는다 — 그래서 와이어·원격·영속·GUI 는 kitty 그림과 한 길이다.

S1~S3 이 안 하는 것(설계 §5): 애니메이션(``a=f/a/c``) · 유니코드 플레이스홀더(``U=1`` — 아래
S3 결정 참고) · 상대 배치(``P/Q/H/V``) · 역스크롤(RI·SD)로 그림 끌어내리기.

⚠ **유니코드 플레이스홀더(``U=1`` · ``U+10EEEE``)는 S3 에서 안 했다**: 가상 배치(``U=1``)를 서버가
   받아 두는 것은 쉽지만 그림이 실제로 서는 자리는 **글자 셀**(플레이스홀더 + 결합 분음 부호로 줄·열
   번호 + 전경색으로 그림 id)이라 클라가 셀 글자를 읽어 그림 조각으로 바꿔야 한다 — GUI 렌더러의
   셀 경로를 건드리는 별도 슬라이스다. 지금 ``U=1`` 배치는 일반 배치로 놓이지 않도록 거절된다
   (``_place`` 가 ``U`` 를 모르는 채 커서 자리에 놓으면 앱이 그린 플레이스홀더 글자와 겹친다).
"""
from __future__ import annotations

import binascii
import hashlib
import struct
import weakref
import zlib
from collections import OrderedDict
from dataclasses import dataclass
from typing import Callable, Optional

# ── 상한 ────────────────────────────────────────────────────────────────────
MAX_APC_BODY = 1 << 20          # vtparse 가 APC 한 개 본문을 모으는 상한(넘으면 cut)
MAX_SIDE = 4096                 # 그림 한 변 픽셀
MAX_IMAGE_BYTES = 64 << 20      # 그림 한 장(디코드 뒤 저장 바이트 — PNG 면 PNG 바이트)
MAX_PANE_BYTES = 64 << 20       # 패널 하나(main+alt) — 넘치면 LRU 로 축출
MAX_TOTAL_BYTES = 256 << 20     # 서버 전체(공유 예산) — 넘치면 거절
MAX_IMAGES = 256                # 패널당 그림 수(화면 합)
MAX_PLACEMENTS = 1024           # 화면당 배치 수 — 넘치면 가장 오래된 배치부터 버린다
MAX_CELLS = 1000                # 배치 한 개의 c/r 상한
# 청크 조립 중 모으는 base64 글의 상한 — 압축 안 한 최대 그림의 base64 길이.
MAX_ENCODED = (MAX_IMAGE_BYTES + 2) // 3 * 4
DEFAULT_CELL_PX = (10, 20)      # 셀 픽셀 크기를 알린 클라가 없을 때(단말 클라뿐일 때)
PERSIST_MAX_BYTES = 16 << 20    # 세션유지 재시작이 상태 파일에 싣는 그림 바이트(서버 전체 · S3)

_PNG_SIG = b"\x89PNG\r\n\x1a\n"
# PNG 색 형식 → 허용 비트 깊이(PNG 스펙 §11.2.2)
_PNG_DEPTHS = {0: (1, 2, 4, 8, 16), 2: (8, 16), 3: (1, 2, 4, 8),
               4: (8, 16), 6: (8, 16)}
_BPP = {24: 3, 32: 4}

_INT_KEYS = set("sSvOixyIpXYcrzCUmqwhHVPQ")    # 값이 정수인 키
_CHAR_KEYS = set("atodf")                       # 값이 한 글자인 키(f 는 정수지만 아래서 처리)
_MAX_U32 = (1 << 32) - 1


class GfxError(Exception):
    """프로토콜 오류 — ``code`` 는 kitty 식 errno 이름, ``msg`` 는 **우리가 고정한** 문구."""

    def __init__(self, code: str, msg: str) -> None:
        super().__init__(f"{code}:{msg}")
        self.code = code
        self.msg = msg


class ByteBudget:
    """서버 전체가 나눠 쓰는 바이트 예산(모든 패널의 엔진이 같은 객체를 쥔다).

    쓴 양을 따로 세지 않고 **살아 있는 엔진들의 ``used`` 합**으로 잰다(약한 참조) — 패널이
    ``close`` 없이 사라져도(서버의 어느 정리 경로가 빠뜨려도) 예산이 새지 않는다. 패널 수는
    수십이라 합을 매번 내도 싸다."""

    def __init__(self, limit: int = MAX_TOTAL_BYTES) -> None:
        self.limit = limit
        self._engines: "weakref.WeakSet" = weakref.WeakSet()

    def register(self, engine) -> None:
        self._engines.add(engine)

    @property
    def used(self) -> int:
        return sum(e.used for e in list(self._engines))

    def allows(self, n: int) -> bool:
        return self.used + n <= self.limit


GLOBAL_BUDGET = ByteBudget()


@dataclass
class Image:
    id: int
    number: int          # I= (0 = 없음)
    fmt: int             # 24 / 32 / 100
    width: int
    height: int
    data: bytes          # 24/32 = 원시 픽셀 · 100 = PNG 파일 바이트 그대로
    # sixel 로 온 그림(S4 · ``put_sixel``) — 앱이 부를 id 가 없어 배치가 다 사라지면 쓰레기다.
    sixel: bool = False

    @property
    def nbytes(self) -> int:
        return len(self.data)

    @property
    def hash(self) -> str:
        """내용 해시(S2 와이어의 키) — 같은 그림은 패널·클라·재접속을 넘어 한 번만 나른다.
        포맷·크기도 섞는다(같은 바이트가 RGB 와 RGBA 로 다른 그림일 수 있다). 처음 물을 때
        한 번만 센다(그림은 바뀌지 않는다 — 같은 id 재전송은 새 Image 다)."""
        h = self.__dict__.get("_hash")
        if h is None:
            d = hashlib.sha256(b"%d:%d:%d:" % (self.fmt, self.width, self.height))
            d.update(self.data)
            h = self.__dict__["_hash"] = d.hexdigest()[:32]
        return h


@dataclass
class Placement:
    image_id: int
    pid: int             # p= (0 = 이름 없는 배치 — 누적된다)
    abs_row: int         # 스크롤 카운터 기준 절대 줄(⛔ 화면 줄이 아니다)
    col: int
    cols: int
    rows: int
    z: int = 0
    x_off: int = 0       # X= 셀 안 픽셀 오프셋
    y_off: int = 0
    src: tuple = (0, 0, 0, 0)   # x,y,w,h (0 = 전체)

    def screen_row(self, scrolled: int) -> int:
        return self.abs_row - scrolled


@dataclass
class Ctx:
    """명령이 도착한 순간의 화면 사정 — 패널이 채워 넘긴다."""
    alt: bool = False
    x: int = 0           # 커서 열(0 기준)
    y: int = 0           # 커서 화면 줄(0 기준)
    scrolled: int = 0    # 그 화면의 스크롤 카운터(단조 증가)
    lines: int = 24
    columns: int = 80


@dataclass
class Move:
    """배치 뒤 커서를 옮길 양(``C=0``일 때) — 패널이 적용한다(오른쪽 cols · 아래 rows-1 줄)."""
    cols: int
    rows: int


class _Layer:
    __slots__ = ("images", "placements")

    def __init__(self) -> None:
        self.images: "OrderedDict[int, Image]" = OrderedDict()   # LRU 순서(뒤 = 최근)
        self.placements: list = []                               # 삽입 순서


class _Pending:
    __slots__ = ("keys", "parts", "size", "error", "alt")

    def __init__(self, keys: dict, alt: bool) -> None:
        self.keys = keys
        self.parts: list = []
        self.size = 0
        self.error: Optional[GfxError] = None
        self.alt = alt


# ── 파싱 ────────────────────────────────────────────────────────────────────
def parse_command(body: str) -> tuple:
    """``k=v,k=v;payload`` → (dict, payload). 형식이 틀리면 GfxError(EINVAL)."""
    ctrl, _, payload = body.partition(";")
    keys: dict = {}
    if ctrl:
        for item in ctrl.split(","):
            if not item:
                continue
            k, eq, v = item.partition("=")
            if len(k) != 1 or not eq or not v:
                raise GfxError("EINVAL", "malformed control data")
            if k in _CHAR_KEYS and k != "f":
                if len(v) != 1:
                    raise GfxError("EINVAL", "malformed control data")
                keys[k] = v
                continue
            try:
                n = int(v, 10)
            except ValueError:
                raise GfxError("EINVAL", "malformed control data") from None
            if k == "z":
                if not -(1 << 31) <= n < (1 << 31):
                    raise GfxError("EINVAL", "value out of range")
            elif not 0 <= n <= _MAX_U32:
                raise GfxError("EINVAL", "value out of range")
            keys[k] = n
    return keys, payload


def _b64(text: str) -> bytes:
    if len(text) % 4:
        text += "=" * (-len(text) % 4)     # kitty 는 패딩 생략을 받는다
    try:
        return binascii.a2b_base64(text.encode("ascii"), strict_mode=True)
    except (binascii.Error, UnicodeEncodeError, ValueError):
        raise GfxError("EINVAL", "bad base64 data") from None


def _inflate(data: bytes, limit: int) -> bytes:
    """``o=z`` — **limit+1 바이트까지만** 푼다. 넘으면 EFBIG(압축 폭탄), 덜 끝났으면 EINVAL."""
    d = zlib.decompressobj()
    try:
        out = d.decompress(data, limit + 1)
    except zlib.error:
        raise GfxError("EINVAL", "bad zlib data") from None
    if len(out) > limit or d.unconsumed_tail:
        raise GfxError("EFBIG", "image too large")
    if not d.eof:
        raise GfxError("EINVAL", "truncated zlib data")
    return out


def png_size(data: bytes) -> tuple:
    """PNG 의 구조를 검증하고 (폭, 높이)를 돌려준다 — **픽셀은 풀지 않는다**.

    시그니처 · 청크 길이/CRC · 첫 청크 IHDR(13바이트, 비트 깊이·색 형식 조합, 압축/필터 0,
    인터레이스 0/1) · IDAT ≥1 · 마지막 IEND. 틀리면 GfxError(EINVAL)."""
    if not data.startswith(_PNG_SIG):
        raise GfxError("EINVAL", "not a PNG")
    pos, n = len(_PNG_SIG), len(data)
    first = True
    width = height = 0
    seen_idat = seen_iend = False
    while pos < n:
        if seen_iend:
            raise GfxError("EINVAL", "data after PNG IEND")
        if pos + 12 > n:
            raise GfxError("EINVAL", "truncated PNG")
        (length,) = struct.unpack(">I", data[pos:pos + 4])
        ctype = data[pos + 4:pos + 8]
        end = pos + 12 + length
        if length > 0x7FFFFFFF or end > n:
            raise GfxError("EINVAL", "truncated PNG")
        cdata = data[pos + 8:pos + 8 + length]
        (crc,) = struct.unpack(">I", data[end - 4:end])
        if zlib.crc32(ctype + cdata) & 0xFFFFFFFF != crc:
            raise GfxError("EINVAL", "bad PNG checksum")
        if first:
            if ctype != b"IHDR" or length != 13:
                raise GfxError("EINVAL", "PNG IHDR missing")
            width, height, depth, color, comp, filt, inter = struct.unpack(">IIBBBBB", cdata)
            if (width == 0 or height == 0 or depth not in _PNG_DEPTHS.get(color, ())
                    or comp != 0 or filt != 0 or inter not in (0, 1)):
                raise GfxError("EINVAL", "bad PNG header")
            first = False
        elif ctype == b"IDAT":
            seen_idat = True
        elif ctype == b"IEND":
            seen_iend = True
        pos = end
    if first or not seen_idat or not seen_iend:
        raise GfxError("EINVAL", "truncated PNG")
    return width, height


def _check_side(w: int, h: int) -> None:
    if w <= 0 or h <= 0:
        raise GfxError("EINVAL", "bad image size")
    if w > MAX_SIDE or h > MAX_SIDE:
        raise GfxError("EFBIG", "image too large")


def decode_image(keys: dict, payload_b64: str) -> tuple:
    """전송 키 + base64 본문 → (fmt, w, h, 저장 바이트). 매체 검사는 부르는 쪽 몫이다."""
    fmt = keys.get("f", 32)
    if fmt not in (24, 32, 100):
        raise GfxError("EINVAL", "unknown format")
    comp = keys.get("o")
    if comp not in (None, "z"):
        raise GfxError("EINVAL", "unknown compression")
    if len(payload_b64) > MAX_ENCODED:
        raise GfxError("EFBIG", "image too large")
    raw = _b64(payload_b64)
    if fmt == 100:
        if comp == "z":
            raw = _inflate(raw, MAX_IMAGE_BYTES)
        if len(raw) > MAX_IMAGE_BYTES:
            raise GfxError("EFBIG", "image too large")
        w, h = png_size(raw)
        _check_side(w, h)
        return fmt, w, h, raw
    w, h = keys.get("s", 0), keys.get("v", 0)
    _check_side(w, h)
    expected = w * h * _BPP[fmt]
    if expected > MAX_IMAGE_BYTES:
        raise GfxError("EFBIG", "image too large")
    if comp == "z":
        raw = _inflate(raw, expected)
    if len(raw) < expected:
        raise GfxError("ENODATA", "insufficient image data")
    if len(raw) > expected:
        raise GfxError("EINVAL", "too much image data")
    return fmt, w, h, raw


def _int_in(v, lo: int, hi: int) -> bool:
    return type(v) is int and lo <= v <= hi


def _restored_image(it) -> Optional[Image]:
    """재시작 상태 파일의 그림 한 장 → Image(틀리면 None). 평소 저장과 같은 상한으로 다시 잰다."""
    if not isinstance(it, dict):
        return None
    iid, number, fmt, w, h, data = (it.get(k) for k in ("id", "number", "fmt", "w", "h", "data"))
    if (not _int_in(iid, 1, _MAX_U32) or not _int_in(number, 0, _MAX_U32)
            or fmt not in (24, 32, 100) or type(fmt) is not int
            or not _int_in(w, 1, MAX_SIDE) or not _int_in(h, 1, MAX_SIDE)
            or not isinstance(data, str) or len(data) > MAX_ENCODED):
        return None
    try:
        raw = _b64(data)
        if fmt == 100:
            if png_size(raw) != (w, h):
                return None
        elif len(raw) != w * h * _BPP[fmt]:
            return None
    except GfxError:
        return None
    if len(raw) > MAX_IMAGE_BYTES:
        return None
    return Image(iid, number, fmt, w, h, raw, sixel=it.get("sixel") == 1 and fmt == 32)


def _restored_placement(it, base: int) -> Optional[Placement]:
    if not isinstance(it, dict):
        return None
    src = it.get("src")
    vals = [it.get(k) for k in ("image_id", "pid", "srow", "col", "cols", "rows", "z", "x", "y")]
    if not all(type(v) is int for v in vals):
        return None
    iid, pid, srow, col, cols, rows, z, x, y = vals
    if (not _int_in(cols, 1, MAX_CELLS) or not _int_in(rows, 1, MAX_CELLS)
            or not _int_in(pid, 0, _MAX_U32) or not _int_in(col, 0, 1 << 16)
            or not _int_in(srow, -(1 << 31), 1 << 16)
            or not _int_in(x, 0, _MAX_U32) or not _int_in(y, 0, _MAX_U32)
            or not -(1 << 31) <= z < (1 << 31)
            or not (isinstance(src, list) and len(src) == 4
                    and all(_int_in(v, 0, _MAX_U32) for v in src))):
        return None
    return Placement(image_id=iid, pid=pid, abs_row=base + srow, col=col, cols=cols,
                     rows=rows, z=z, x_off=x, y_off=y, src=tuple(src))


# ── 엔진 ────────────────────────────────────────────────────────────────────
class ImageEngine:
    """패널 하나의 kitty 그래픽 상태(main/alt 두 층 + 청크 조립 중인 전송 하나).

    ``reply(str)`` — 앱에게 돌려줄 응답(패널 pty 입력). ``display_ok()`` — 지금 그림을 그릴 클라가
    있는가(S1 에선 늘 거짓). ``budget`` — 서버 전체 공유 예산(시험은 자기 것을 준다).
    ``cell_px()`` — 지금 셀 하나의 (폭, 높이) 픽셀(없으면 ``DEFAULT_CELL_PX``)."""

    def __init__(self, reply: Optional[Callable[[str], None]] = None,
                 display_ok: Optional[Callable[[], bool]] = None,
                 budget: Optional[ByteBudget] = None,
                 pane_limit: int = MAX_PANE_BYTES,
                 cell_px: Optional[Callable[[], tuple]] = None) -> None:
        self.reply = reply
        self.display_ok = display_ok or (lambda: False)
        self.cell_px = cell_px or (lambda: DEFAULT_CELL_PX)
        self.budget = budget if budget is not None else GLOBAL_BUDGET
        self.pane_limit = pane_limit
        self.main = _Layer()
        self.alt = _Layer()
        self.pending: Optional[_Pending] = None
        self.used = 0
        self._next_auto = 1 << 24     # 이름 없는 그림·I= 그림에 우리가 붙이는 id
        self.budget.register(self)

    # ── 공개: 상태 보기 ──
    def layer(self, alt: bool) -> _Layer:
        return self.alt if alt else self.main

    def images(self, alt: bool = False) -> dict:
        return dict(self.layer(alt).images)

    def placements(self, alt: bool = False) -> list:
        return list(self.layer(alt).placements)

    def visible(self, ctx: Ctx) -> list:
        """화면에 걸치는 배치 → [(Placement, 화면 줄)]."""
        out = []
        for p in self.layer(ctx.alt).placements:
            row = p.screen_row(ctx.scrolled)
            if row + p.rows > 0 and row < ctx.lines:
                out.append((p, row))
        return out

    # ── 공개: 와이어(S2) ──
    def wire_placements(self, alt: bool, scrolled: int, history_len: int,
                        top: int, lines: int) -> list:
        """S2 ``img-place`` 의 ``placements`` — 보이는 창 **+ 위아래 한 화면 여유**에 걸치는 배치.

        ``row`` 는 «스크롤백+화면» 절대 인덱스다 — ``screen``/``screen-delta`` 의 ``top`` 과
        **같은 좌표계**(``Pane.viewport_window`` 의 start)라 클라가 ``row - top`` 으로 화면 줄을
        얻는다. 스크롤 카운터 앵커(``abs_row``)를 그 계열로 옮기는 식은
        ``abs_row - scrolled + len(history)`` 이다(스크롤백이 deque maxlen 으로 잘리면 카운터는
        늘고 길이는 그대로라 그 차가 줄어 — 그림이 글과 함께 올라간다)."""
        layer = self.layer(alt)
        base = history_len - scrolled
        lo, hi = top - lines, top + 2 * lines
        out = []
        for p in layer.placements:
            img = layer.images.get(p.image_id)
            if img is None:
                continue
            row = p.abs_row + base
            if row + p.rows <= lo or row >= hi:
                continue
            out.append({"hash": img.hash, "row": row, "col": p.col, "cols": p.cols,
                        "rows": p.rows, "z": p.z, "x": p.x_off, "y": p.y_off,
                        "src": list(p.src)})
        return out

    def image_by_hash(self, h: str) -> Optional[Image]:
        """``img-get`` 이 찾는 그림(두 층 모두). 없으면 None."""
        for layer in (self.main, self.alt):
            for img in layer.images.values():
                if img.hash == h:
                    return img
        return None

    @property
    def empty(self) -> bool:
        return (self.used == 0 and not self.main.placements and not self.alt.placements
                and self.pending is None)

    # ── 공개: 파서가 부른다 ──
    def handle(self, body: str, ctx: Ctx, cut: bool = False) -> Optional[Move]:
        """APC ``G`` 본문 하나를 처리한다. 커서를 옮겨야 하면 Move 를 돌려준다.

        ``cut`` = 파서가 본문을 상한(MAX_APC_BODY)에서 잘랐다 — 반쪽 base64 는 쓰레기이므로
        그 전송을 실패로 접는다(OSC 52 의 «잘렸으면 안 쓴다» 와 같은 규칙)."""
        try:
            keys, payload = parse_command(body)
        except GfxError as e:
            if self.pending is not None:      # 청크 조립 중 깨진 조각 → 전송 전체 실패
                pend, self.pending = self.pending, None
                self._respond(pend.keys, e)
            return None
        if self.pending is not None:
            return self._continue(keys, payload, ctx, cut)
        if cut:
            self._respond(keys, GfxError("EFBIG", "escape code too long"))
            return None
        action = keys.get("a", "t")
        try:
            if action in ("t", "T", "q"):
                return self._transmit(keys, payload, ctx, action)
            if action == "p":
                return self._put(keys, ctx)
            if action == "d":
                self._delete(keys, ctx)
                return None
            raise GfxError("EINVAL", "unsupported action")
        except GfxError as e:
            self._respond(keys, e)
            return None

    # ── 전송 ──
    def _transmit(self, keys: dict, payload: str, ctx: Ctx, action: str) -> Optional[Move]:
        # ⛔ 매체 가드 — 본문이 **서버 쪽 경로**인 매체는 열지 않는다(모듈 docstring).
        medium = keys.get("t", "d")
        if medium != "d":
            raise GfxError("EPERM", "transmission medium not allowed")
        if keys.get("i") and keys.get("I"):
            raise GfxError("EINVAL", "both i and I given")
        if keys.get("m", 0) == 1:
            pend = _Pending(keys, ctx.alt)
            self.pending = pend
            self._append(pend, payload)
            return None
        return self._finish(keys, payload, ctx, action)

    def _append(self, pend: _Pending, part: str) -> None:
        if pend.error is not None:
            return
        pend.size += len(part)
        if pend.size > MAX_ENCODED:
            pend.error = GfxError("EFBIG", "image too large")
            pend.parts = []                   # 이미 모은 것도 즉시 놓는다
            return
        pend.parts.append(part)

    def _continue(self, keys: dict, payload: str, ctx: Ctx, cut: bool) -> Optional[Move]:
        """청크 이어받기 — 뒤 청크의 키는 ``m``(과 ``q``)만 본다(스펙). 배치는 **마지막 조각이
        도착한 순간**의 커서에 놓인다(``ctx`` — kitty 와 같다)."""
        pend = self.pending
        assert pend is not None
        if cut and pend.error is None:
            pend.error = GfxError("EFBIG", "escape code too long")
            pend.parts = []
        self._append(pend, payload)
        if "q" in keys:
            pend.keys["q"] = keys["q"]
        if keys.get("m", 0) == 1:
            return None
        self.pending = None
        if pend.error is not None:
            self._respond(pend.keys, pend.error)
            return None
        action = pend.keys.get("a", "t")
        try:
            return self._finish(pend.keys, "".join(pend.parts), ctx, action)
        except GfxError as e:
            self._respond(pend.keys, e)
            return None

    def _finish(self, keys: dict, payload: str, ctx: Ctx, action: str) -> Optional[Move]:
        fmt, w, h, data = decode_image(keys, payload)
        if action == "q":
            # 질의: 검증만 하고 저장하지 않는다. 그릴 클라가 없으면 정직하게 «미지원».
            if not self.display_ok():
                raise GfxError("ENOTSUP", "no graphics capable client")
            self._respond(keys, None)
            return None
        img = self._store(keys, fmt, w, h, data, ctx.alt)
        if action == "T":
            return self._place(img, keys, ctx)
        self._respond(keys, None, img)
        return None

    def _store(self, keys: dict, fmt: int, w: int, h: int, data: bytes, alt: bool) -> Image:
        n = len(data)
        if n > self.pane_limit:
            raise GfxError("EFBIG", "image too large")
        layer = self.layer(alt)
        iid = keys.get("i", 0)
        number = keys.get("I", 0)
        if iid and iid in layer.images:
            self._free(layer, iid)            # 같은 id 재전송 = 옛 그림·배치를 갈아 끼운다
        if not iid:
            iid = self._alloc_id(layer)
        # 패널 예산: LRU 로 비운다(방금 넣을 것은 아직 없다).
        while self.used + n > self.pane_limit or self._count() >= MAX_IMAGES:
            if not self._evict_one():
                raise GfxError("EFBIG", "image too large")
        if not self.budget.allows(n):
            raise GfxError("ENOSPC", "graphics memory exhausted")
        img = Image(iid, number, fmt, w, h, data)
        layer.images[iid] = img
        self.used += n
        return img

    def _alloc_id(self, layer: _Layer) -> int:
        while True:
            iid = self._next_auto
            self._next_auto = iid + 1 if iid < _MAX_U32 else 1 << 24
            if iid not in self.main.images and iid not in self.alt.images:
                return iid

    def _count(self) -> int:
        return len(self.main.images) + len(self.alt.images)

    def _evict_one(self) -> bool:
        """가장 오래 안 쓴 그림 하나(배치 포함)를 버린다. alt 쪽(곧 버려질 층)부터."""
        for layer in (self.alt, self.main):
            if layer.images:
                iid = next(iter(layer.images))
                self._free(layer, iid)
                return True
        return False

    def _free(self, layer: _Layer, iid: int) -> None:
        img = layer.images.pop(iid, None)
        if img is not None:
            self.used -= img.nbytes
        layer.placements = [p for p in layer.placements if p.image_id != iid]

    # ── 배치 ──
    def _find(self, layer: _Layer, keys: dict) -> Optional[Image]:
        iid, number = keys.get("i", 0), keys.get("I", 0)
        if iid:
            return layer.images.get(iid)
        if number:
            # 같은 번호가 여럿이면 가장 최근 것(스펙).
            for img in reversed(layer.images.values()):
                if img.number == number:
                    return img
        return None

    def _put(self, keys: dict, ctx: Ctx) -> Optional[Move]:
        img = self._find(self.layer(ctx.alt), keys)
        if img is None:
            raise GfxError("ENOENT", "image not found")
        return self._place(img, keys, ctx)

    def _place(self, img: Image, keys: dict, ctx: Ctx) -> Optional[Move]:
        if keys.get("U", 0):
            # 유니코드 플레이스홀더용 가상 배치(모듈 docstring ⚠) — 커서 자리에 진짜로 놓으면 앱이
            # 뒤이어 찍는 플레이스홀더 글자와 그림이 겹친다. 정직하게 «미지원» 으로 답한다.
            raise GfxError("ENOTSUP", "unicode placeholders not supported")
        layer = self.layer(ctx.alt)
        layer.images.move_to_end(img.id)      # LRU: 놓인 그림은 최근에 쓴 것
        sx, sy = keys.get("x", 0), keys.get("y", 0)
        sw = keys.get("w", 0) or max(0, img.width - sx)
        sh = keys.get("h", 0) or max(0, img.height - sy)
        cw, ch = self.cell_px()          # 클라가 알린 셀 크기(S2 나머지) — 없으면 10×20
        cols = keys.get("c", 0) or max(1, -(-(sw + keys.get("X", 0)) // cw))
        rows = keys.get("r", 0) or max(1, -(-(sh + keys.get("Y", 0)) // ch))
        if cols > MAX_CELLS or rows > MAX_CELLS:
            raise GfxError("EINVAL", "placement too large")
        pid = keys.get("p", 0)
        if pid:
            layer.placements = [p for p in layer.placements
                                if not (p.image_id == img.id and p.pid == pid)]
        layer.placements.append(Placement(
            image_id=img.id, pid=pid,
            abs_row=ctx.scrolled + ctx.y,     # ★ 스크롤 카운터 앵커(모듈 docstring)
            col=ctx.x, cols=cols, rows=rows, z=keys.get("z", 0),
            x_off=keys.get("X", 0), y_off=keys.get("Y", 0), src=(sx, sy, sw, sh)))
        if len(layer.placements) > MAX_PLACEMENTS:
            del layer.placements[0]
        if self.display_ok():
            self._respond(keys, None, img)
        else:
            self._respond(keys, GfxError("ENOTSUP", "no graphics capable client"), img)
        if keys.get("C", 0) == 1:
            return None
        return Move(cols, rows)

    # ── sixel(S4 · ``sixelgfx`` 가 푼 RGBA 를 같은 저장소·배치 목록에) ──
    def put_sixel(self, w: int, h: int, data: bytes, ctx: Ctx, clip_rows: int = 0) -> tuple:
        """sixel 그림 한 장을 저장하고 ``ctx`` 의 커서 자리에 놓는다 → (cols, rows).

        포맷은 RGBA(``f=32``)라 와이어·GUI·영속은 kitty 그림과 한 길이다. 차이 셋:
          · id 는 늘 우리가 붙인다(앱이 다시 부를 수 없다) — 그래서 **배치가 다 사라진 sixel 그림은
            쓰레기**다. 다음 sixel 이 올 때 그 층에서 치운다(``_gc_sixel``).
          · 새 배치가 **완전히 덮는** 옛 sixel 배치는 지운다 — 같은 자리를 다시 그리는 앱(진행 막대·
            ``lsix`` 재실행·alt 화면 다시 그리기)이 배치를 쌓지 않게. kitty 배치는 건드리지 않는다.
          · ``clip_rows`` > 0 (DECSDM — 스크롤 없는 모드)이면 그림을 그 줄 수에서 자른다.
        응답은 없다(sixel 에는 응답 통로가 없다). 상한은 ``_store`` 와 같다(GfxError)."""
        layer = self.layer(ctx.alt)
        self._gc_sixel(layer)                 # 쓰레기를 먼저 놓아야 예산(패널·전체)이 새 그림을 받는다
        img = self._store({}, 32, w, h, data, ctx.alt)
        img.sixel = True
        cw, ch = self.cell_px()
        cols = max(1, -(-w // cw))
        rows = max(1, -(-h // ch))
        sh = h
        if clip_rows > 0 and rows > clip_rows:
            rows, sh = clip_rows, min(h, clip_rows * ch)
        if cols > MAX_CELLS or rows > MAX_CELLS:
            self._free(layer, img.id)
            raise GfxError("EINVAL", "placement too large")
        top, left = ctx.scrolled + ctx.y, ctx.x

        def covered(p: Placement) -> bool:
            old = layer.images.get(p.image_id)
            return (old is not None and old.sixel and left <= p.col
                    and p.col + p.cols <= left + cols and top <= p.abs_row
                    and p.abs_row + p.rows <= top + rows)

        layer.placements = [p for p in layer.placements if not covered(p)]
        layer.placements.append(Placement(
            image_id=img.id, pid=0, abs_row=top, col=left, cols=cols, rows=rows,
            src=(0, 0, w, sh)))
        if len(layer.placements) > MAX_PLACEMENTS:
            del layer.placements[0]
        self._gc_sixel(layer)
        return cols, rows

    def _gc_sixel(self, layer: _Layer) -> None:
        """배치가 하나도 안 남은 sixel 그림을 놓는다(``put_sixel`` docstring)."""
        live = {p.image_id for p in layer.placements}
        for iid in [i for i, img in layer.images.items() if img.sixel and i not in live]:
            self._free(layer, iid)

    # ── 삭제 ──
    def _delete(self, keys: dict, ctx: Ctx) -> None:
        what = keys.get("d", "a")
        layer = self.layer(ctx.alt)
        lower = what.lower()
        free_data = what.isupper()

        if lower not in "aincpxyzr":
            raise GfxError("EINVAL", "unsupported delete")

        def hits(p: Placement) -> bool:
            row = p.screen_row(ctx.scrolled)
            if lower == "a":
                return row + p.rows > 0 and row < ctx.lines        # 화면에 보이는 것
            if lower == "i":
                return (p.image_id == keys.get("i", 0)
                        and (not keys.get("p") or p.pid == keys["p"]))
            if lower == "n":
                img = self._find(layer, {"I": keys.get("I", 0)})
                return img is not None and p.image_id == img.id and (
                    not keys.get("p") or p.pid == keys["p"])
            if lower in ("c", "p"):
                cx, cy = ((ctx.x, ctx.y) if lower == "c"
                          else (keys.get("x", 1) - 1, keys.get("y", 1) - 1))
                hit = p.col <= cx < p.col + p.cols and row <= cy < row + p.rows
                if lower == "p" and "z" in keys:
                    hit = hit and p.z == keys["z"]
                return hit
            if lower == "x":
                cx = keys.get("x", 1) - 1
                return p.col <= cx < p.col + p.cols
            if lower == "y":
                cy = keys.get("y", 1) - 1
                return row <= cy < row + p.rows
            if lower == "z":
                return p.z == keys.get("z", 0)
            if lower == "r":
                return keys.get("x", 0) <= p.image_id <= keys.get("y", 0)
            return False

        gone = {p.image_id for p in layer.placements if hits(p)}
        layer.placements = [p for p in layer.placements if not hits(p)]
        if free_data:
            # 대문자 = 배치가 하나도 안 남은 그림의 데이터까지 놓는다. d=I/N 은 배치가 없어도 놓는다.
            if lower == "i" and keys.get("i") in layer.images:
                gone.add(keys["i"])
            if lower == "n":
                img = self._find(layer, {"I": keys.get("I", 0)})
                if img is not None:
                    gone.add(img.id)
            still = {p.image_id for p in layer.placements}
            for iid in gone - still:
                self._free(layer, iid)

    # ── 공개: 패널이 화면 사건을 알린다 ──
    def prune(self, alt: bool, scrolled: int, history_len: int) -> int:
        """스크롤백 보관 한도 밖으로 **완전히** 밀려난 배치를 해제한다(돌려준 값 = 버린 수).
        alt 화면은 스크롤백이 없으므로 history_len=0 으로 부른다."""
        layer = self.layer(alt)
        floor = scrolled - history_len
        keep = [p for p in layer.placements if p.abs_row + p.rows > floor]
        dropped = len(layer.placements) - len(keep)
        if dropped:
            layer.placements = keep
        return dropped

    def clear_display(self, alt: bool, scrolled: int, lines: int, history: bool = False) -> None:
        """ED 2(화면 지우기) — 보이는 배치를 지운다. ``history=True``(ED 3)면 스크롤백 위의
        배치까지 지운다. 그림 데이터는 남는다(kitty — 다시 ``a=p`` 할 수 있다)."""
        layer = self.layer(alt)

        def gone(p: Placement) -> bool:
            row = p.screen_row(scrolled)
            if history and row < lines:
                return True
            return row + p.rows > 0 and row < lines

        layer.placements = [p for p in layer.placements if not gone(p)]

    def drop_alt(self) -> None:
        """alt 화면에 들어가거나 떠날 때 — alt 층 전체(그림·배치)를 버린다."""
        for iid in list(self.alt.images):
            self._free(self.alt, iid)
        self.alt.placements = []
        if self.pending is not None and self.pending.alt:
            self.pending = None

    def reset(self) -> None:
        """RIS — 전부 버린다."""
        for layer in (self.main, self.alt):
            for iid in list(layer.images):
                self._free(layer, iid)
            layer.placements = []
        self.pending = None

    close = reset          # 패널이 닫힐 때 — 공유 예산을 돌려준다

    # ── 공개: 서버 재시작 영속(S3) ──
    def export_state(self, scrolled: dict, budget: list) -> Optional[dict]:
        """세션유지 재시작(``serverpersist._resume_payload``)에 실을 그림 상태.

        ``scrolled`` = ``{"main": n, "alt": m}`` 각 화면의 지금 스크롤 카운터(``alt`` 키가 없으면
        alt 층은 안 싣는다 — alt 를 떠나 있으면 그 층은 이미 비었다). ``budget`` = ``[남은 바이트]``
        — 서버 전체가 한 목록을 나눠 쓴다(``PERSIST_MAX_BYTES``). 그림은 **최근에 쓴 것부터**
        담고, 남은 예산에 안 드는 그림과 그 배치는 버린다(재시작 뒤 사라진다 — 조용한 손실이 아니라
        상한이다: 모듈 docstring §재시작 영속).

        배치의 줄은 **화면 기준**(``abs_row - scrolled`` · 음수 = 스크롤백)으로 싣는다. 복원은
        스크롤백 + 화면 글을 같은 줄 수로 다시 피드하므로 화면 기준 줄이 같은 글을 가리킨다 —
        카운터 값 자체는 새 서버에서 달라도 된다. 실을 것이 없으면 None."""
        out = {}
        for name in ("main", "alt"):
            if name not in scrolled:
                continue
            layer = self.layer(name == "alt")
            base = scrolled[name]
            imgs, kept = [], set()
            for img in reversed(list(layer.images.values())):   # 최근에 쓴 것부터
                if img.nbytes > budget[0]:
                    continue
                budget[0] -= img.nbytes
                kept.add(img.id)
                imgs.append({"id": img.id, "number": img.number, "fmt": img.fmt,
                             "w": img.width, "h": img.height,
                             "data": binascii.b2a_base64(img.data, newline=False)
                             .decode("ascii"), **({"sixel": 1} if img.sixel else {})})
            if not imgs:
                continue
            imgs.reverse()                                       # LRU 차례(뒤 = 최근)를 되살린다
            places = [{"image_id": p.image_id, "pid": p.pid, "srow": p.abs_row - base,
                       "col": p.col, "cols": p.cols, "rows": p.rows, "z": p.z,
                       "x": p.x_off, "y": p.y_off, "src": list(p.src)}
                      for p in layer.placements if p.image_id in kept]
            out[name] = {"images": imgs, "placements": places}
        return out or None

    def restore_state(self, d, scrolled: dict) -> int:
        """``export_state`` 가 만든 값을 되살린다 — 돌려준 값 = 되살린 그림 수.

        상태 파일은 0600 이지만 **바깥에서 온 값처럼** 검증한다(``serverpersist`` 의 fd/pid 의미검증과
        같은 심층방어): 포맷·크기·바이트 길이(PNG 는 ``png_size`` 구조 검증)·상한·패널/전체 예산을
        평소 저장 경로와 같은 규칙으로 다시 재고, 틀린 항목은 **그 항목만** 건너뛴다."""
        if not isinstance(d, dict):
            return 0
        n = 0
        for name in ("main", "alt"):
            sub = d.get(name)
            if name not in scrolled or not isinstance(sub, dict):
                continue
            layer = self.layer(name == "alt")
            for it in sub.get("images") or ():
                img = _restored_image(it)
                if (img is None or img.id in self.main.images or img.id in self.alt.images
                        or self.used + img.nbytes > self.pane_limit
                        or self._count() >= MAX_IMAGES or not self.budget.allows(img.nbytes)):
                    continue
                layer.images[img.id] = img
                self.used += img.nbytes
                if img.id >= 1 << 24:
                    self._next_auto = max(self._next_auto, min(img.id + 1, _MAX_U32))
                n += 1
            base = scrolled[name]
            for it in sub.get("placements") or ():
                p = _restored_placement(it, base)
                if p is not None and p.image_id in layer.images:
                    layer.placements.append(p)
            del layer.placements[:-MAX_PLACEMENTS]
        return n

    # ── 응답 ──
    def _respond(self, keys: dict, err: Optional[GfxError], img: Optional[Image] = None) -> None:
        """스펙: ``i``/``I`` 가 있을 때만 답한다. ``q=1`` 은 OK 를, ``q=2`` 는 전부 끈다."""
        if self.reply is None:
            return
        iid, number = keys.get("i", 0), keys.get("I", 0)
        if not iid and not number:
            return
        q = keys.get("q", 0)
        if q >= 2 or (err is None and q == 1):
            return
        if img is not None and not iid:
            iid = img.id                      # I= 전송이면 우리가 붙인 id 를 알려 준다
        head = []
        if iid:
            head.append("i=%d" % iid)
        if number:
            head.append("I=%d" % number)
        if keys.get("p"):
            head.append("p=%d" % keys["p"])
        msg = "OK" if err is None else "%s:%s" % (err.code, err.msg)
        self.reply("\x1b_G%s;%s\x1b\\" % (",".join(head), msg))
