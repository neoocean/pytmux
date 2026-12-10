"""실 ConPTY 호스트가 폭 2 글자를 **겹쳐 내보내지 않는다** — pytmux/pytmux-208 · pytmux-904 상시 오라클.

pytmux-208(2026-08-10 제보): 패널의 Claude Code 배너가 `조조직직 보보안안` 처럼 폭 2 글자마다
두 번 나왔다. `tests/test_wide_char_no_duplication.py` 가 pytmux **격자 안**(파서·직렬화·클라)은
안 늘린다는 것을 재고, 남은 자리는 **호스트**(ConPTY 가 자기 버퍼를 VT 로 다시 뱉는 곳)였다.
그 의심으로 기본 호스트를 번들 OpenConsole → 시스템 conhost 로 뒤집었다(2026-08-22).
pytmux-904(2026-12-10)가 제보 자극을 두 호스트로 다시 돌려 «둘 다 겹침 없음»을 쟀지만,
번들 OpenConsole 1.24 는 시작 핸드셰이크(DA1 질의)에 답을 기다리느라 코드페이지 강제
(`conpty.force_utf8_codepage`)가 시한을 넘겨 패널이 OEM 코드페이지로 남는다는 것을 함께 찾아
기본을 **안 바꿨다**(아래 둘째 시험이 그 조건을 잰다). pytmux-908 이 그 핸드셰이크에 답하고
pytmux-919 가 자식의 단말 질의까지 풀어 **기본을 번들로 되돌렸다**(2026-12-10). 이 파일은 «지금 기본 호스트»가
겹치지 않는지와 UTF-8 로 서는지를 **매 회차 실기로** 다시 묻는다 — 기본을 다시 뒤집는 CL 은
여기서 먼저 운다.

무엇을 하나 (Windows 에서만 · 그 밖은 명시 SKIP):
  지금 기본 호스트(`conpty.CONPTY_DLL_SOURCE`)로 실 의사콘솔을 띄우고, 자식이 제보 모양의 화면을
  **네 갈래 API** 로 그린다 — VT(UTF-8 바이트) · WriteConsoleW · WriteConsoleOutputW(폭 2 글자를
  lead+trail 두 칸으로 · 옛 콘솔 규약) · Ink 식 지우고 다시 쓰기. 그다음 자식이 **자기 콘솔 버퍼**
  (호스트가 가진 진짜 화면)를 ReadConsoleOutputW 로 떠서 남긴다. 호스트가 뱉은 raw 바이트를
  pytmux `Pane` 에 먹여
    ① 화면에 원문에 없던 «같은 폭 2 글자 연속»이 없고(제보의 지문),
    ② 화면이 호스트 버퍼와 **행마다 같다**(덜 그린 것·더 그린 것 모두 잡는다).
  ③ ⛔ 그 줄이 실제로 왔는지도 단언한다 — 아무것도 안 오면 겹침도 0 이라 「못 쟀다」가 초록으로
     위장한다(pytmux-208 의 `reemit_verdict` 와 같은 규율).

⚠ 재는 것은 «이 상자의 이 호스트 판»이다. 208 제보 상자(한국어 Windows · 당시 호스트 판)를
그대로 재현하지는 못한다 — 그 한계는 pytmux-904 코멘트에 적었다.
"""
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time

import harness  # noqa: F401 (경로 설정)
from run import skip
from pytmuxlib import conpty, pty_backend
from pytmuxlib.cellwidth import char_cells
from pytmuxlib.model import Pane

COLS, ROWS = 100, 24
BANNER = "🔒 이 Claude는 조직 보안 정책에 의해 관리됩니다."
#: 원래 같은 폭 2 글자가 잇달아 오는 멀쩡한 낱말 — 겹침으로 세지 않는다(연속 중복 접기 오답 방지).
LEGIT = "쓸쓸하다 감감무소식 곰곰이 각각"

_CHILD = r'''
import ctypes, json, sys, time
from ctypes import wintypes
k = ctypes.WinDLL("kernel32", use_last_error=True)
class COORD(ctypes.Structure): _fields_ = [("X", ctypes.c_short), ("Y", ctypes.c_short)]
class RECT(ctypes.Structure): _fields_ = [("L", ctypes.c_short), ("T", ctypes.c_short), ("R", ctypes.c_short), ("B", ctypes.c_short)]
class CSBI(ctypes.Structure): _fields_ = [("size", COORD), ("cur", COORD), ("attr", wintypes.WORD), ("win", RECT), ("mx", COORD)]
class CI(ctypes.Structure): _fields_ = [("Char", wintypes.WCHAR), ("Attr", wintypes.WORD)]
k.GetStdHandle.restype = wintypes.HANDLE
H = k.GetStdHandle(wintypes.DWORD(-11 & 0xFFFFFFFF))
k.GetConsoleMode.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
k.SetConsoleMode.argtypes = [wintypes.HANDLE, wintypes.DWORD]
k.WriteConsoleW.argtypes = [wintypes.HANDLE, wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID]
k.GetConsoleScreenBufferInfo.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
k.ReadConsoleOutputW.argtypes = [wintypes.HANDLE, ctypes.c_void_p, COORD, COORD, ctypes.c_void_p]
k.WriteConsoleOutputW.argtypes = [wintypes.HANDLE, ctypes.c_void_p, COORD, COORD, ctypes.c_void_p]
LEAD, TRAIL = 0x100, 0x200
BANNER, LEGIT, dump = sys.argv[1], sys.argv[2], sys.argv[3]
m = wintypes.DWORD(); k.GetConsoleMode(H, ctypes.byref(m)); k.SetConsoleMode(H, m.value | 5)
k.SetConsoleOutputCP(65001)
def vt(s):
    sys.stdout.buffer.write(s.encode("utf-8")); sys.stdout.buffer.flush()
def wcw(s):
    n = wintypes.DWORD(); k.WriteConsoleW(H, s, len(s.encode("utf-16-le")) // 2, ctypes.byref(n), None)
def wco(s, y):
    import unicodedata
    recs = []
    for ch in s:
        if unicodedata.east_asian_width(ch) in "WF":
            recs += [(ch, 7 | LEAD), (ch, 7 | TRAIL)]
        else:
            recs.append((ch, 7))
    buf = (CI * len(recs))()
    for i, (ch, a) in enumerate(recs):
        buf[i].Char, buf[i].Attr = ch, a
    r = RECT(0, y, len(recs) - 1, y)
    k.WriteConsoleOutputW(H, buf, COORD(len(recs), 1), COORD(0, 0), ctypes.byref(r))
time.sleep(0.3)
vt("\x1b[2J\x1b[H")
vt("\x1b[1;33mMessage from Nexongames RX:\x1b[0m\r\n\x1b[33m" + BANNER + "\x1b[0m\r\n")
wcw("WCW " + BANNER + "\r\n")
vt("\r\n" + LEGIT + "\r\n")
wco("WCO 조직 보안 정책에 의해 관리됩니다", 4)
vt("\x1b[7;1H")
prev = 0
for f in range(6):
    lines = ["✻ 생각하는 중… " + str(f), "> 조직 보안 정책 " + "한글" * (f % 3)]
    vt(("\x1b[2K\x1b[1A" * (prev - 1) + "\x1b[2K\x1b[G" if prev else "") + "\r\n".join(lines))
    prev = len(lines)
    time.sleep(0.03)
vt("\x1b[10;1H이\x1b[C\x1b[CClaude는 덮어쓰기\x1b[10;1H이")
time.sleep(0.6)
c = CSBI(); k.GetConsoleScreenBufferInfo(H, ctypes.byref(c)); w = c.win
cols = w.R - w.L + 1
out = []
for y in range(w.T, w.B + 1):
    buf = (CI * cols)(); r = RECT(w.L, y, w.R, y)
    k.ReadConsoleOutputW(H, buf, COORD(cols, 1), COORD(0, 0), ctypes.byref(r))
    out.append("".join("�" if 0xD800 <= ord(ci.Char or " ") <= 0xDFFF else ci.Char
                       for ci in buf if not ci.Attr & TRAIL))
open(dump + ".tmp", "w", encoding="utf-8").write(json.dumps(out, ensure_ascii=False))
import os; os.replace(dump + ".tmp", dump)
time.sleep(0.8)
'''


def _adjacent_wide_dups(lines):
    """원문에 없던 «같은 폭 2 글자가 잇달아» 자리 — 제보의 지문(`조조`·`직직`)."""
    src = BANNER + LEGIT + "조직 보안 정책에 의해 관리됩니다 생각하는 중 한글한글"
    hits = []
    for y, line in enumerate(lines):
        for i in range(len(line) - 1):
            ch = line[i]
            if ch == line[i + 1] and char_cells(ch) == 2 and ch * 2 not in src:
                hits.append((y, i, ch))
    return hits


def _bmp(line):
    # CHAR_INFO 한 칸은 UTF-16 한 단위라 BMP 밖(이모지)을 못 담는다 — 그 자리는 U+FFFD 로 맞춰 비교한다.
    return "".join("�" if ord(c) > 0xFFFF else c for c in line).rstrip()


async def test_default_conpty_host_does_not_double_wide_chars():
    if not pty_backend.IS_WINDOWS:
        skip("Windows 전용(실 ConPTY 호스트)")
    if not conpty.conpty_supported():
        skip("ConPTY 미지원 OS")
    tmp = tempfile.mkdtemp(prefix="pytmux904-")
    child = os.path.join(tmp, "child.py")
    dump = os.path.join(tmp, "host_buffer.json")
    with open(child, "w", encoding="utf-8") as f:
        f.write(_CHILD)
    env = dict(os.environ)
    env.pop("NO_COLOR", None)
    pty = pty_backend._OwnedConPty([sys.executable, child, BANNER, LEGIT, dump],
                                   cols=COLS, rows=ROWS, cwd=tmp, env=env)
    chunks, stop = [], threading.Event()

    def reader():
        while not stop.is_set():
            try:
                d = pty._cp.read(65536)
            except OSError:
                return
            if not d:
                return
            chunks.append(d)

    t = threading.Thread(target=reader, daemon=True)
    t.start()
    try:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and not os.path.exists(dump):
            time.sleep(0.05)
        assert os.path.exists(dump), (
            "자식이 호스트 버퍼를 못 떴다(30초) — 받은 바이트: %r" % b"".join(chunks)[-400:])
        time.sleep(0.5)          # 호스트가 마지막 프레임을 흘릴 시간(자식은 0.8초 더 산다)
        host = [_bmp(x) for x in json.load(open(dump, encoding="utf-8"))]
    finally:
        stop.set()
        pty.terminate()
        pty.close()
        shutil.rmtree(tmp, ignore_errors=True)

    pane = Pane(-1, -1, COLS, ROWS)
    for c in list(chunks):
        pane.feed(c)
    scr = pane.screen
    got = ["".join(scr.buffer[y][x].data for x in range(scr.columns)).rstrip()
           for y in range(scr.lines)]

    where = "호스트=%s" % conpty.CONPTY_DLL_SOURCE
    # ③ 먼저 «잰 것»인지 — 그 줄이 호스트 버퍼와 pytmux 화면 둘 다에 있어야 한다.
    assert any("관리됩니다" in x for x in host), (where, "호스트 버퍼에 배너가 없다", host[:6])
    # (ASCII 머리줄로 본다 — 배너 줄 자체로 보면 겹친 회차가 ①이 아니라 여기서 걸려 지문이 흐려진다.)
    assert any("Nexongames" in x for x in got), (where, "pytmux 화면에 배너가 안 왔다", got[:6])
    # ① 제보의 지문이 없다.
    dups = _adjacent_wide_dups(got)
    assert not dups, "%s 가 폭 2 글자를 겹쳐 내보냈다 %r\n%s" % (where, dups, "\n".join(got[:12]))
    # ② 화면이 호스트 버퍼와 행마다 같다.
    diff = [(y, host[y], _bmp(got[y])) for y in range(min(len(host), len(got)))
            if host[y] != _bmp(got[y])]
    assert not diff, "%s: pytmux 화면이 호스트 버퍼와 다르다 %r" % (where, diff[:4])


async def test_default_conpty_host_panes_start_in_utf8_codepage():
    """기본 호스트로 띄운 패널의 콘솔 코드페이지가 UTF-8(65001)이다(pytmux-904).

    `conpty.force_utf8_codepage` 는 셸 spawn 전에 같은 의사콘솔에 `chcp 65001` 을 잠깐
    붙인다 — 한국어 Windows(OEM 949)에서 바이트 API 로 UTF-8 을 쓰는 CLI 가 깨지지 않게 하는
    자리다(LESSONS 2026-06-12 §2). 2026-12-10 실측: 번들 OpenConsole 1.24 는 시작할 때 호스트에게
    DA1(`ESC[c`)을 묻고 답을 ~3초 기다리는데, pytmux 는 Windows 에서 그 질의에 답하지 않는다
    (`model.Pane._reply_to_child` 주석) — 그동안 helper 가 안 끝나 1.5초 시한에 죽고 패널은
    OEM 코드페이지(이 상자 437 · 한국어 상자 949)로 남는다. 시스템 conhost 는 65001 로 선다.
    ⇒ 기본을 번들로 뒤집는 CL 은 이 시험에서 먼저 운다(그 핸드셰이크를 풀기 전에는).
    908 이 그 핸드셰이크를 의사콘솔 층에서 풀었고 919 가 기본을 번들로 되돌렸다 — 이제 이 시험은
    번들 기본에서 그 수정이 사는지를 잰다(`PYTMUX_CONPTY_DLL=system` 으로 돌리면 시스템을 잰다)."""
    if not pty_backend.IS_WINDOWS:
        skip("Windows 전용(실 ConPTY 호스트)")
    if not conpty.conpty_supported():
        skip("ConPTY 미지원 OS")
    if int(conpty._k32.GetOEMCP()) == 65001:
        skip("이 상자의 OEM 코드페이지가 이미 UTF-8 — 강제가 생략되는 상자라 못 가른다")
    comspec = os.environ.get("COMSPEC") or "cmd.exe"
    tmp = tempfile.mkdtemp(prefix="pytmux904cp-")
    # 스위트는 강제를 끈다(`tests/run.py` 의 PYTMUX_KEEP_CODEPAGE=1 — 셸 spawn 마다 helper 비용).
    # 이 시험은 그 강제 자체를 재므로 spawn 하는 동안만 되살린다.
    keep = os.environ.pop("PYTMUX_KEEP_CODEPAGE", None)
    try:
        pty = pty_backend._OwnedConPty([comspec, "/d", "/c", "chcp"],
                                       cols=COLS, rows=ROWS, cwd=tmp, env=dict(os.environ))
    finally:
        if keep is not None:
            os.environ["PYTMUX_KEEP_CODEPAGE"] = keep
    chunks, stop = [], threading.Event()

    def reader():
        while not stop.is_set():
            try:
                d = pty._cp.read(65536)
            except OSError:
                return
            if not d:
                return
            chunks.append(d)

    t = threading.Thread(target=reader, daemon=True)
    t.start()
    try:
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline and b": " not in b"".join(chunks).split(b"chcp")[-1]:
            time.sleep(0.05)
        time.sleep(0.3)
    finally:
        stop.set()
        pty.terminate()
        pty.close()
        shutil.rmtree(tmp, ignore_errors=True)
    pane = Pane(-1, -1, COLS, ROWS)
    for c in list(chunks):
        pane.feed(c)
    scr = pane.screen
    text = "\n".join("".join(scr.buffer[y][x].data for x in range(scr.columns)).rstrip()
                     for y in range(scr.lines))
    m = re.search(r":\s*(\d{3,5})", text)
    where = "호스트=%s" % conpty.CONPTY_DLL_SOURCE
    assert m, "%s: chcp 출력이 안 왔다 %r" % (where, b"".join(chunks)[-300:])
    assert m.group(1) == "65001", (
        "%s: 패널 코드페이지가 %s 다 — UTF-8 강제가 안 먹었다(한국어 상자면 949 로 남아 "
        "바이트 API 로 쓰는 CLI 가 깨진다)" % (where, m.group(1)))
