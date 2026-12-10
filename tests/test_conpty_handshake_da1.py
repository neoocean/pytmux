"""번들 OpenConsole 의 시작 DA1 질의에 답하되 그 답이 패널로 새지 않는다 — pytmux/pytmux-908 상시 오라클.

배경(pytmux-904 코멘트 247065 · 908 실측 2026-12-10):
  번들 OpenConsole 1.24(pywinpty 3.0.5)는 **첫 콘솔 클라가 붙을 때** 깨어나 `ESC[1t ESC[c` 를 내고
  DA1 답을 ~3초 기다린다. pytmux 는 그 질의에 답하지 않았다 — 패널 파서의 답(`model.Pane.
  _reply_to_child`)은 Windows 에서 막혀 있다(2026-07-27: 늦게 간 답이 자식에게 타이핑으로 가
  `^[[?6c` 로 에코됐다). 그래서 코드페이지 helper 가 1.5초 시한에 죽어 패널이 OEM 코드페이지로
  남고, 첫 프롬프트가 ~3초 늦었다. 908 은 그 답을 **의사콘솔 층**(`conpty._ConPty.
  _answer_handshake_da1`)에서 «호스트가 물었을 때 · 기다리는 동안 · 한 번만» 한다.

이 파일이 재는 것 (Windows 에서만 · 그 밖은 명시 SKIP):
  번들·시스템 두 호스트를 **하위 프로세스**로 띄워(호스트는 import 때 정해지므로) 실 의사콘솔에
  VT 입력 모드 자식(Claude Code·node 와 같은 모드)을 붙이고, 호스트 출력을 진짜 `Pane` 에 먹이면서
  패널의 답 배선(`pane.pty`)도 실제처럼 꽂는다. 자식은 받은 키 입력을 전부 적어 낸다.
    ① 번들: 핸드셰이크 판정이 «answered» 이고 자식 첫 출력이 1초 안에 온다(종전 ~3초).
    ② 번들·helper 경로: 패널 코드페이지 65001(종전 437/949).
    ③ ⛔ 자식이 받은 입력이 **빈 것** — DA 답 한 바이트도 타이핑으로 안 갔다.
    ④ ⛔ 패널 화면·스크롤백 어디에도 `?6c`·`^[` 가 없다.
    ⑤ 시스템: 엿보지도 답하지도 않는다(판정 None) — 기본 호스트는 이 수정의 영향 밖이다.
  ③④ 의 변이 확인: 패널 파서가 이미 답한 핸드셰이크 질의에 **두 번째로** 답하면 그 답이 자식에게
  `ESC[?6c` 키 입력으로 가서 ③ 이 떨어진다(2026-12-10 실측). pytmux-919 부터 번들 패널은 파서가
  자식의 질의에 답하므로(`forwards_queries`), 그것을 막는 자리는 «답한 질의를 스트림에서 걷기»
  (`_answer_handshake_da1`)다 — 그 걷기를 빼면 번들 두 시험이 운다(919 실측). 답을 늘 하게(시스템
  호스트에도·셸이 붙은 뒤에도) 바꿔도 같은 자리가 운다.
"""
import json
import os
import subprocess
import sys
import tempfile
import shutil

import harness  # noqa: F401 (경로 설정)
from run import skip
from pytmuxlib import conpty, pty_backend

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_CHILD = r'''
import ctypes, sys, time
from ctypes import wintypes
k = ctypes.WinDLL("kernel32", use_last_error=True)
k.GetStdHandle.restype = wintypes.HANDLE
hin = wintypes.HANDLE(k.GetStdHandle(wintypes.DWORD(-10 & 0xFFFFFFFF)))
k.SetConsoleMode(hin, wintypes.DWORD(0x200))     # ENABLE_VIRTUAL_TERMINAL_INPUT · raw (node 와 같은 모드)
class KEY(ctypes.Structure):
    _fields_ = [("down", wintypes.BOOL), ("rep", wintypes.WORD), ("vk", wintypes.WORD),
                ("sc", wintypes.WORD), ("ch", wintypes.WCHAR), ("st", wintypes.DWORD)]
class REC(ctypes.Structure):
    _fields_ = [("type", wintypes.WORD), ("_pad", wintypes.WORD), ("key", KEY)]
sys.stdout.write("READY\r\n"); sys.stdout.flush()
got = []
end = time.monotonic() + 1.2
n = wintypes.DWORD(); buf = (REC * 64)()
while time.monotonic() < end:
    k.GetNumberOfConsoleInputEvents(hin, ctypes.byref(n))
    if n.value:
        k.ReadConsoleInputW(hin, buf, 64, ctypes.byref(n))
        for i in range(n.value):
            r = buf[i]
            if r.type == 1 and r.key.down and r.key.ch != "\0":
                got.append(r.key.ch)
    time.sleep(0.02)
sys.stdout.write("CP=%d IN=%s\r\nEND\r\n" % (k.GetConsoleOutputCP(), ascii("".join(got))))
sys.stdout.flush()
time.sleep(0.3)
'''

_DRIVER = r'''
import json, os, queue, re, sys, threading, time
sys.path.insert(0, sys.argv[1])
child = sys.argv[2]
from pytmuxlib import conpty, model, pty_backend
from pytmuxlib.model import line_text
t0 = time.monotonic()
pty = pty_backend._OwnedConPty([sys.executable, child], cols=100, rows=24,
                               cwd=os.path.dirname(child), env=dict(os.environ))
pane = model.Pane(-1, -1, 100, 24)
pane.pty = pty                     # 패널의 질의 답 배선 — 서버와 같다(막기는 model.REPLY_TO_CHILD)
q = queue.Queue()
def reader():
    while True:
        try:
            d = pty._cp.read(65536)
        except OSError:
            d = b""
        q.put(d)
        if not d:
            return
threading.Thread(target=reader, daemon=True).start()
raw = b""
ready = None
deadline = time.monotonic() + 15
while time.monotonic() < deadline:
    try:
        d = q.get(timeout=0.1)
    except queue.Empty:
        continue
    if not d:
        break
    raw += d
    if ready is None and b"READY" in raw:
        ready = time.monotonic() - t0
    pane.feed(d)
    if b"END" in raw:
        break
time.sleep(0.2)
while not q.empty():
    d = q.get()
    if d:
        raw += d
        pane.feed(d)
scr = pane._main
rows = list(scr.history.top) + [scr.buffer[y] for y in range(scr.lines)]
text = "\n".join(line_text(r, 0, scr.columns - 1).rstrip() for r in rows)
m = re.search(r"CP=(\d+) IN='([^']*)'", raw.decode("utf-8", "replace"))
out = {"source": conpty.CONPTY_DLL_SOURCE, "verdict": pty._cp.handshake_da1,
       "ready": ready, "cp": int(m.group(1)) if m else None,
       "child_in": m.group(2) if m else None, "text": text,
       "raw_head": repr(raw[:60]), "oemcp": int(conpty._k32.GetOEMCP())}
pty.terminate()
pty.close()
print("@@" + json.dumps(out))
'''


def _run(dll: str, keep_codepage: bool) -> dict:
    tmp = tempfile.mkdtemp(prefix="pytmux908-")
    try:
        child = os.path.join(tmp, "child.py")
        drv = os.path.join(tmp, "driver.py")
        with open(child, "w", encoding="utf-8") as f:
            f.write(_CHILD)
        with open(drv, "w", encoding="utf-8") as f:
            f.write(_DRIVER)
        env = dict(os.environ)
        env.pop("NO_COLOR", None)
        env["PYTMUX_CONPTY_DLL"] = dll
        if keep_codepage:
            env["PYTMUX_KEEP_CODEPAGE"] = "1"
        else:
            env.pop("PYTMUX_KEEP_CODEPAGE", None)
        p = subprocess.run([sys.executable, drv, ROOT, child], capture_output=True,
                           timeout=60, env=env, cwd=tmp)
        line = [x for x in p.stdout.decode("utf-8", "replace").splitlines()
                if x.startswith("@@")]
        assert line, ("드라이버가 결과를 못 냈다", p.returncode,
                      p.stderr.decode("utf-8", "replace")[-1500:])
        return json.loads(line[-1][2:])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _need_windows():
    if not pty_backend.IS_WINDOWS:
        skip("Windows 전용(실 ConPTY 호스트)")
    if not conpty.conpty_supported():
        skip("ConPTY 미지원 OS")


def _assert_no_leak(r, where):
    # ③ 자식이 받은 입력이 비었다 — 핸드셰이크 답이 타이핑으로 가지 않았다.
    assert r["child_in"] is not None, (where, "자식 결과 줄이 안 왔다", r["raw_head"], r["text"][-400:])
    assert r["child_in"] == "", (
        "%s: DA 답이 자식에게 키 입력으로 갔다 %r — 2026-07-27 `^[[?6c` 에코 사고 모양" % (
            where, r["child_in"]))
    # ④ 화면·스크롤백 어디에도 답의 흔적이 없다.
    for needle in ("?6c", "?61", "^["):
        assert needle not in r["text"], ("%s: 패널에 %r 가 보인다" % (where, needle), r["text"][-600:])


async def test_bundled_host_handshake_answered_and_codepage_forced():
    """번들 + 코드페이지 helper 경로(제품 기본 경로) — 답하고 · 빨리 서고 · 65001 · 새지 않는다."""
    _need_windows()
    r = _run("bundled", keep_codepage=False)
    if r["source"] != "bundled":
        skip("번들 conpty.dll/OpenConsole.exe 가 없다(pywinpty 미설치) — 번들 갈래를 못 잰다")
    where = "번들·helper"
    assert r["verdict"] == "answered", (where, "핸드셰이크 판정", r["verdict"], r["raw_head"])
    assert r["ready"] is not None and r["ready"] < 1.0, (
        "%s: 자식 첫 출력이 %.2fs 늦다(답을 못 받은 호스트는 ~3초 기다린다)" % (where, r["ready"] or -1))
    if r["oemcp"] != 65001:
        assert r["cp"] == 65001, (
            "%s: 패널 코드페이지가 %s 다 — helper 가 핸드셰이크에 막혀 시한에 죽었다" % (where, r["cp"]))
    _assert_no_leak(r, where)


async def test_bundled_host_handshake_answered_on_shell_attach():
    """번들 + 코드페이지 강제를 끈 경로(PYTMUX_KEEP_CODEPAGE · OEM 이 이미 UTF-8 인 상자) — 셸이
    첫 클라라 spawn 이 답한다. 답이 셸에게 가지 않아야 한다(셸은 이미 붙어 있다)."""
    _need_windows()
    r = _run("bundled", keep_codepage=True)
    if r["source"] != "bundled":
        skip("번들 conpty.dll/OpenConsole.exe 가 없다(pywinpty 미설치) — 번들 갈래를 못 잰다")
    where = "번들·셸"
    assert r["verdict"] == "answered", (where, "핸드셰이크 판정", r["verdict"], r["raw_head"])
    assert r["ready"] is not None and r["ready"] < 1.0, (
        "%s: 자식 첫 출력이 %.2fs 늦다" % (where, r["ready"] or -1))
    _assert_no_leak(r, where)


async def test_system_host_is_not_touched_by_handshake_answer():
    """시스템 conhost(기본)는 묻지 않는다 — 엿보지도 답하지도 않고(판정 None) 아무것도 안 샌다."""
    _need_windows()
    r = _run("system", keep_codepage=False)
    where = "시스템"
    assert r["source"] == "system", (where, r["source"])
    assert r["verdict"] is None, (where, "시스템 호스트에서 핸드셰이크를 건드렸다", r["verdict"])
    if r["oemcp"] != 65001:
        assert r["cp"] == 65001, (where, "코드페이지", r["cp"])
    _assert_no_leak(r, where)
