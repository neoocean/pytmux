"""정본 TUI 의 그림 통과(pytmux-892) — 서버가 쥔 kitty 그림을 **호스트 단말의 kitty 그래픽**으로 다시 세운다.

서버는 그림과 배치를 이미 쥐고 와이어(``img-put``·``img-place``·``img-data`` · ``serverio`` §kitty 그래픽
와이어)로 내보낸다. GUI 는 그것을 픽셀로 그리고, 이 모듈은 **호스트가 kitty 그래픽을 알 때만** 같은 것을
호스트에 넘긴다. 호스트가 모르면 이 모듈은 아무것도 안 만든다(``make`` 가 None) — hello ``caps`` 에
``img`` 가 안 실리고 서버는 그림 프레임을 한 바이트도 안 보낸다. 그래서 출력 바이트도 지금과 같다.

★ **길 = 유니코드 플레이스홀더**(``U=1`` · 결정과 실험 = 트래커 pytmux-892 코멘트):
  · 그림 바이트와 **가상 배치**만 프레임 밖 APC 로 한 번 쓴다(``a=T,U=1,q=2``).
  · 화면 자리는 합성 격자(``clientio._composite`` 의 ``cells``) 안 **보통 셀 글자**다 —
    ``U+10EEEE`` + 줄·열 결합 부호(``kittyplaceholder.DIACRITICS``) + 24비트 전경색 = 호스트 그림 id.
  그래서 패널 경계로 자르기 · 팝업/모달/메뉴 겹침 · 탭 전환 · 분할/크기 변경 · 스크롤이 전부 «그 칸을
  마지막에 누가 썼나»로 정해진다. 지우기·다시 놓기를 따로 짜지 않는다 — 잔상이 설 자리가 없다.

★ **덮인 칸 걸러내기**(``finish_frame``): 합성은 칸의 글자는 두고 스타일만 바꾸는 층이 많다(비활성 딤 ·
  선택 반전 · 모달 뒤 어둡게 · 커서 반전). 전경색이 바뀐 플레이스홀더는 **다른 그림 id** 를 가리키므로,
  이 모듈이 이번 프레임에 놓은 그 스타일 그대로가 아닌 플레이스홀더 칸은 공백으로 바꾼다. 패널 앱이
  스스로 찍었는데 서버가 못 푼 플레이스홀더(``kittyplaceholder`` — 서버는 풀린 것만 비운다)도 같다 —
  호스트에서는 아무 그림 id 나 가리키게 되므로.

⚠ 제약(실험으로 잰 것):
  · **전경색은 24비트여야 한다** — ``38;5;n`` 은 Textual 의 ``ANSIToTruecolor`` 필터가 팔레트 RGB 로
    바꿔 id 를 깬다. 콘솔이 256색이면 Rich 가 24비트를 근사로 내린다 → 그때는 그림 칸을 안 낸다
    (``active``). kitty·Ghostty 는 ``COLORTERM=truecolor`` 를 세운다.
  · **밑줄색(배치 id)은 못 낸다** — Rich ``Style`` 에 SGR 58 칸이 없다. 그래서 호스트 id 하나에 가상
    배치 하나다(``_key``). 같은 그림이 다른 모양(자르기·칸 크기)으로 **동시에** 보이면 호스트 id 를 따로
    쓰고 바이트도 따로 보낸다.
  · ★ **모양만 바뀐 것은 바이트를 다시 안 보낸다**(사용자 결정 2026-12-12 · ``_reshape_seq``): 옛 모양이
    더는 안 보이면 그 호스트 id 를 그대로 쓰고 배치만 갈아 끼운다(``a=d,d=i`` 소문자 = 배치만 지우고
    데이터는 남김 → ``a=p,U=1``). 크기 변경·스크롤 자르기가 그 경우다. 호스트가 그 사이 데이터를
    버렸으면(저장 한도) 그 그림은 빈칸으로 남는다 — ``q=2`` 라 알 길이 없다.
  · 칸 안 픽셀 오프셋(``x``·``y``)은 플레이스홀더에 자리가 없어 버린다. 호스트는 상자(cols×rows)에
    그림을 **종횡비를 지켜 맞춘다** — 서버가 셀 픽셀을 모르면(10×20 가정) 가장자리에 여백이 생길 수 있다.

호스트 판별(``host_supports``) = 환경 변수 허용 목록이다. kitty ``a=q`` 질의는 «그래픽을 안다» 까지만
답하고 **플레이스홀더 지원은 따로 물을 길이 없다**(그래픽은 알고 플레이스홀더는 모르는 단말이 있다).
강제: ``PYTMUX_HOST_GFX=kitty``(켜기) · ``off``(끄기). tmux/screen 아래는 통과 봉투가 따로 필요해 끈다.
범위 밖: sixel 통과 · Windows 호스트 단말.
"""
from __future__ import annotations

import base64
import binascii
import os
import random
import re
import sys
from collections import OrderedDict
from typing import Callable, Optional

from .kittyplaceholder import DIACRITICS, PLACEHOLDER

ENV_FORCE = "PYTMUX_HOST_GFX"
# 호스트에 그림 바이트를 남겨 둘 상한(다른 모양으로 다시 보낼 때 쓴다) · 호스트 id 수 상한.
KEEP_BYTES = 64 * 1024 * 1024
MAX_HOST_IDS = 128
APC_CHUNK = 4096                 # kitty 권장 조각(base64 글자 수)
_HASH_RE = re.compile(r"[0-9a-fA-F]{1,128}\Z")
_MAX_SIDE = 1 << 16


def host_supports(env=None, platform: Optional[str] = None) -> bool:
    """호스트 단말이 kitty 그래픽 + 유니코드 플레이스홀더를 아는가 — 환경 변수로 정한다(모듈 머리말)."""
    env = os.environ if env is None else env
    platform = sys.platform if platform is None else platform
    force = (env.get(ENV_FORCE) or "").strip().lower()
    if force in ("off", "0", "no", "none"):
        return False
    if force == "kitty":
        return True
    if platform.startswith("win"):
        return False                 # 범위 밖(pytmux-793 의 남은 결정)
    if env.get("TMUX") or env.get("STY"):
        return False                 # 멀티플렉서 아래 — 통과 봉투가 따로 필요하다
    term = env.get("TERM") or ""
    if term in ("xterm-kitty", "xterm-ghostty"):
        return True
    if (env.get("TERM_PROGRAM") or "").lower() == "ghostty":
        return True
    return bool(env.get("KITTY_WINDOW_ID"))


def _int(v, lo, hi):
    return type(v) is int and lo <= v <= hi


def _sane_placement(pl) -> Optional[dict]:
    """와이어 배치 한 줄 — 상류가 신뢰 불가(원격 보기)일 수 있어 APC 에 실을 값을 전부 가둔다."""
    if not isinstance(pl, dict):
        return None
    h = pl.get("hash")
    if not isinstance(h, str) or not _HASH_RE.match(h):
        return None
    row, col, cols, rows = (pl.get(k) for k in ("row", "col", "cols", "rows"))
    if not (_int(row, -(1 << 31), 1 << 31) and _int(col, 0, 1 << 16)
            and _int(cols, 1, len(DIACRITICS)) and _int(rows, 1, len(DIACRITICS))):
        return None
    z = pl.get("z", 0)
    if not _int(z, -(1 << 31), 1 << 31):
        z = 0
    src = pl.get("src")
    if not (isinstance(src, list) and len(src) == 4 and all(_int(v, 0, _MAX_SIDE) for v in src)):
        src = [0, 0, 0, 0]
    return {"hash": h, "row": row, "col": col, "cols": cols, "rows": rows, "z": z,
            "src": tuple(src)}


def _key(pl) -> tuple:
    """호스트 id 하나 = (그림, 자르기, 상자) — 밑줄색이 없어 배치 id 로 가를 수 없다(머리말)."""
    return (pl["hash"], pl["src"], pl["cols"], pl["rows"])


def apc(keys: str, payload: str = "") -> str:
    return "\x1b_G%s%s\x1b\\" % (keys, (";" + payload) if payload else "")


def transmit_seq(host_id: int, meta: dict, data: bytes, src, cols: int, rows: int) -> str:
    """그림 바이트 + 가상 배치(``a=T,U=1``) — 조각낸 APC 열. ``q=2``: 호스트가 답을 안 한다
    (답이 오면 Textual 입력으로 새어 들어간다)."""
    fmt = meta["fmt"]
    keys = ["a=T", "U=1", "i=%d" % host_id, "f=%d" % fmt, "q=2", "c=%d" % cols, "r=%d" % rows]
    if fmt != 100:
        keys += ["s=%d" % meta["w"], "v=%d" % meta["h"]]
    keys += _crop_keys(meta, src)
    b64 = base64.b64encode(data).decode("ascii")
    parts = [b64[i:i + APC_CHUNK] for i in range(0, len(b64), APC_CHUNK)] or [""]
    out = []
    for n, part in enumerate(parts):
        more = "m=%d" % (1 if n + 1 < len(parts) else 0)
        if n == 0:
            out.append(apc(",".join(keys + ([more] if len(parts) > 1 else [])), part))
        else:
            out.append(apc(more, part))
    return "".join(out)


def _crop_keys(meta: dict, src) -> list:
    sx, sy, sw, sh = src
    if sw and sh and (sx or sy or sw != meta["w"] or sh != meta["h"]):
        return ["x=%d" % sx, "y=%d" % sy, "w=%d" % sw, "h=%d" % sh]
    return []


def reshape_seq(host_id: int, meta: dict, src, cols: int, rows: int) -> str:
    """이미 호스트에 있는 그림의 가상 배치를 갈아 끼운다 — 바이트 없이(머리말 ★). 소문자 ``d=i`` 는
    배치만 지우고 데이터는 남긴다. 배치가 둘이면 플레이스홀더가 어느 것을 쓸지 정해지지 않으므로 먼저 지운다."""
    keys = ["a=p", "U=1", "i=%d" % host_id, "q=2", "c=%d" % cols, "r=%d" % rows] + _crop_keys(meta, src)
    return apc("a=d,d=i,i=%d,q=2" % host_id) + apc(",".join(keys))


def delete_seq(host_id: int) -> str:
    return apc("a=d,d=I,i=%d,q=2" % host_id)


def cell_text(row: int, col: int) -> str:
    """그림 안 (줄, 열) 칸의 글자 — 플레이스홀더 + 줄 부호 + 열 부호(id 최상위 바이트는 0 이라 생략)."""
    return PLACEHOLDER + chr(DIACRITICS[row]) + chr(DIACRITICS[col])


class HostGfx:
    """한 클라 앱의 호스트 그림 상태. 쓰기(``write``)와 서버 요청(``request``)만 밖에서 받는다 —
    그래서 앱 없이 시험한다."""

    def __init__(self, write: Callable[[str], None], request: Callable[[str], None],
                 id_base: Optional[int] = None):
        self.write = write
        self.request = request
        # 호스트 그림 id — 전경색 24비트에 담는다. 호스트에 이미 있을 남의 작은 id 와 안 겹치게
        # 무작위 바닥에서 센다(최상위 바이트 = 0 → 셋째 부호가 필요 없다).
        self._next_id = id_base if id_base is not None else random.randrange(0x100000, 0xE00000)
        self.meta = {}                     # hash -> {fmt,w,h,size}
        self.partial = {}                  # hash -> bytearray(조립 중)
        self.requested = set()
        self.blobs = OrderedDict()         # hash -> bytes (LRU · KEEP_BYTES)
        self.place = {}                    # pane id -> [배치]
        self.host = OrderedDict()          # key -> host id (호스트에 보낸 것 · LRU)
        self._styles = {}                  # host id -> Style
        self._painted = {}                 # (y, x) -> Style — 이번 프레임에 놓은 칸

    # ── 연결 ──
    def reset_connection(self):
        """새 hello — 서버의 «알린 것» 기억이 새로 시작한다(``img-put`` 을 다시 받는다). 호스트에
        보낸 그림은 그대로 둔다(같은 해시면 다시 안 보낸다)."""
        self.meta.clear()
        self.partial.clear()
        self.requested.clear()
        self.place.clear()

    # ── 와이어 ──
    def on_msg(self, msg) -> bool:
        """``img-*`` 프레임 하나. 화면이 바뀔 수 있으면 True(합성을 다시 청한다)."""
        t = msg.get("t")
        if t == "img-put":
            h = msg.get("hash")
            fmt, w, hh, size = (msg.get(k) for k in ("fmt", "w", "h", "size"))
            if (isinstance(h, str) and _HASH_RE.match(h) and fmt in (24, 32, 100)
                    and _int(w, 1, _MAX_SIDE) and _int(hh, 1, _MAX_SIDE)
                    and _int(size, 0, KEEP_BYTES)):
                self.meta[h] = {"fmt": fmt, "w": w, "h": hh, "size": size}
            return False
        if t == "img-place":
            pid = msg.get("pane")
            raw = msg.get("placements")
            if pid is None or not isinstance(raw, list):
                return False
            pls = [p for p in (_sane_placement(x) for x in raw) if p is not None]
            if pls:
                self.place[pid] = pls
            else:
                self.place.pop(pid, None)
            # 먼저 호스트가 이미 쥔 것으로 채우고(재배치 포함) 그래도 바이트가 모자란 것만 청한다.
            self._fetch(self._sync_host())
            return True
        if t == "img-data":
            return self._on_data(msg)
        return False

    def _fetch(self, hashes):
        for h in hashes:
            if h in self.blobs or h in self.requested or h not in self.meta:
                continue
            self.requested.add(h)
            self.request(h)

    def _on_data(self, msg) -> bool:
        h, off, total, data = (msg.get(k) for k in ("hash", "off", "total", "data"))
        if h not in self.requested or not isinstance(data, str):
            return False
        meta = self.meta.get(h)
        if meta is None or total != meta["size"] or not _int(off, 0, total):
            return False
        try:
            chunk = base64.b64decode(data, validate=True)
        except (binascii.Error, ValueError):
            return False
        buf = self.partial.setdefault(h, bytearray())
        if off != len(buf):
            # 순서가 어긋났다(다른 요청의 조각) — 버리고 처음부터 다시 청한다.
            self.partial.pop(h, None)
            self.requested.discard(h)
            return False
        buf += chunk
        if len(buf) < total:
            return False
        self.partial.pop(h, None)
        self.requested.discard(h)
        self.blobs[h] = bytes(buf[:total])
        self._trim_blobs()
        self._sync_host()
        return True

    def _trim_blobs(self):
        size = sum(len(b) for b in self.blobs.values())
        while size > KEEP_BYTES and len(self.blobs) > 1:
            _, b = self.blobs.popitem(last=False)
            size -= len(b)

    def _live_keys(self) -> dict:
        live = {}
        for pls in self.place.values():
            for pl in pls:
                live.setdefault(_key(pl), pl)
        return live

    def _sync_host(self) -> set:
        """보이는 배치가 가리키는 모양 중 아직 호스트에 없는 것을 세우고(재배치 · 바이트 전송), 상한을
        넘으면 안 쓰는 것부터 호스트에서 지운다. 바이트가 없어 못 세운 그림의 해시를 돌려준다."""
        live = self._live_keys()
        missing = set()
        for key, pl in live.items():
            if pl["hash"] in self.blobs:
                self.blobs.move_to_end(pl["hash"])     # 보이는 그림의 바이트는 LRU 에서 앞으로
            if key in self.host:
                self.host.move_to_end(key)
                continue
            meta = self.meta.get(pl["hash"])
            if meta is None:
                continue
            # 같은 그림의 옛 모양이 더는 안 보이면 그 id 를 물려받는다 — 바이트 없이 배치만(머리말 ★).
            old = next((k for k in self.host if k[0] == pl["hash"] and k not in live), None)
            if old is not None:
                hid = self.host.pop(old)
                self.write(reshape_seq(hid, meta, pl["src"], pl["cols"], pl["rows"]))
                self.host[key] = hid
                continue
            data = self.blobs.get(pl["hash"])
            if data is None:
                missing.add(pl["hash"])
                continue
            hid = self._next_id
            self._next_id += 1
            if self._next_id > 0xFFFFFF:
                self._next_id = 0x100000
            self.write(transmit_seq(hid, meta, data, pl["src"], pl["cols"], pl["rows"]))
            self.host[key] = hid
        while len(self.host) > MAX_HOST_IDS:
            victim = next((k for k in self.host if k not in live), None)
            if victim is None:
                break
            hid = self.host.pop(victim)
            self._styles.pop(hid, None)
            self.write(delete_seq(hid))
        return missing

    def close(self):
        """호스트에 보낸 그림을 전부 지운다(최선 — 대체 화면을 떠나면 호스트가 어차피 버린다)."""
        for hid in self.host.values():
            self.write(delete_seq(hid))
        self.host.clear()
        self._styles.clear()

    # ── 합성 ──
    @staticmethod
    def active(app) -> bool:
        """이번 프레임에 그림 칸을 낼 수 있나 — 콘솔이 24비트 색이어야 id 가 그대로 나간다."""
        try:
            return app.console.color_system == "truecolor"
        except Exception:
            return False

    def begin_frame(self):
        self._painted = {}

    def _style(self, hid):
        st = self._styles.get(hid)
        if st is None:
            from rich.color import Color
            from rich.style import Style
            st = self._styles[hid] = Style(
                color=Color.from_rgb((hid >> 16) & 0xFF, (hid >> 8) & 0xFF, hid & 0xFF))
        return st

    def paint_pane(self, cells, pane_id, rect, top: int, W: int, H: int) -> int:
        """패널 하나의 배치를 그 패널 내용 사각형(``rect`` = x, y, w, h) 안 칸에 놓는다.
        배치 ``row`` 는 서버 ``top`` 과 같은 절대 좌표라 화면 줄 = ``row - top``. 놓은 칸 수를 준다."""
        pls = self.place.get(pane_id)
        if not pls:
            return 0
        from .clientrender import put_cell
        px, py, pw, ph = rect
        n = 0
        for pl in pls:
            hid = self.host.get(_key(pl))
            if hid is None:
                continue                  # 아직 호스트에 없다(바이트를 기다린다)
            st = self._style(hid)
            sr = pl["row"] - (top or 0)
            for r in range(pl["rows"]):
                y = sr + r
                if not 0 <= y < ph:
                    continue
                gy = py + y
                if not 0 <= gy < H:
                    continue
                for c in range(pl["cols"]):
                    x = pl["col"] + c
                    if not 0 <= x < pw:
                        continue
                    gx = px + x
                    if not 0 <= gx < W:
                        continue
                    if pl["z"] < 0 and cells[gy][gx][0] not in (" ", ""):
                        continue          # 글 아래 그림(z<0) — 글이 이긴다
                    put_cell(cells, gx, gy, cell_text(r, c), st, W, H)
                    self._painted[(gy, gx)] = st
                    n += 1
        return n

    def finish_frame(self, cells) -> int:
        """이번 프레임에 놓은 스타일 그대로가 아닌 플레이스홀더 칸을 공백으로(머리말 ★). 바꾼 칸 수."""
        painted = self._painted
        n = 0
        for y, row in enumerate(cells):
            for x, (ch, st) in enumerate(row):
                if ch[:1] == PLACEHOLDER and painted.get((y, x)) is not st:
                    row[x] = (" ", st)
                    n += 1
        return n


def make(app) -> Optional[HostGfx]:
    """호스트가 그림을 알면 앱에 붙일 상태를, 모르면 None — None 이면 지금과 바이트로 같다."""
    if not host_supports():
        return None

    def request(h):
        import asyncio
        from .protocol import write_msg
        w = getattr(app, "writer", None)
        if w is not None:
            asyncio.create_task(write_msg(w, {"t": "img-get", "hash": h}))

    return HostGfx(app._term_write, request)
