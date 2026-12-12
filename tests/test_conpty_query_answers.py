"""번들 OpenConsole 아래 앱의 단말 질의(DA1·CPR·DSR)에 제때 한 번 답한다 — pytmux/pytmux-919 상시 오라클.

배경(2026-12-10 실측 · 번들 OpenConsole 1.24 / 시스템 conhost 10.0.26100):
  시스템 conhost 는 자식의 `ESC[c`·`ESC[6n`·`ESC[5n` 을 **제 버퍼로 스스로** 답한다(0.1ms) —
  우리 파서까지 안 올라온다. 번들 1.24 는 그 셋을 **답하지 않고 우리에게 넘긴다** — pytmux 가
  Windows 에서 패널 파서의 답을 막아 두었으므로(`model.REPLY_TO_CHILD` · faee4f3c) 그런 앱은 시한까지
  기다렸다. 919 는 pty 가 «질의를 넘기는 호스트»라고 밝힌 패널(`forwards_queries`)에서만 그 셋에
  답하고, 의사콘솔 층이 답한 **시작 핸드셰이크 질의는 스트림에서 걷어** 파서가 두 번 답하지 않게 한다.

이 파일이 재는 것 (Windows 에서만 · 그 밖은 명시 SKIP):
  두 호스트를 **하위 프로세스**로 띄워(호스트는 import 때 정해진다) 실 의사콘솔에 VT 입력 모드 자식을
  붙이고, 호스트 출력을 진짜 `Pane` 에 먹이며 답 배선(`pane.pty`)도 실제처럼 꽂는다. 자식은 자기 콘솔
  버퍼의 커서(정답 CPR)를 재 두고 세 질의를 보낸 뒤, 받은 키 입력과 도착 시각을 적어 낸다.
    ① 번들: 자식이 받은 것이 **정확히** `ESC[?6c`·`ESC[<정답>R`·`ESC[0n` 한 벌이다 — 시작 핸드셰이크
       답이 섞이지 않았고(이중 답 0) · CPR 이 호스트 버퍼의 커서와 같고 · 다 오는 데 0.5초 안이다.
    ② 번들·셸 경로(`PYTMUX_KEEP_CODEPAGE`): 같은 것.
    ③ 시스템: 우리는 **아무것도 안 쓴다** — 호스트가 넘긴 것처럼 파서에 질의를 직접 먹여도(스스로 답하는
       호스트가 질의를 흘리는 판을 흉내) 자식은 호스트의 답 한 벌만 받는다.
  변이(2026-12-10 실측 · 전부 빨강): 답 끄기 → ①② / 호스트 판정 제거(어느 pty 에나 답) → ③ /
  시작 핸드셰이크와의 중복 막기 제거(답한 질의를 스트림에 남김) → ①②(자식이 `ESC[?6c` 를 두 번 받는다).
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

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
hout = wintypes.HANDLE(k.GetStdHandle(wintypes.DWORD(-11 & 0xFFFFFFFF)))
k.SetConsoleMode(hin, wintypes.DWORD(0x200))     # ENABLE_VIRTUAL_TERMINAL_INPUT · raw (node 와 같은 모드)
m = wintypes.DWORD(); k.GetConsoleMode(hout, ctypes.byref(m))
k.SetConsoleMode(hout, wintypes.DWORD(m.value | 5))   # VT 처리 켬(질의가 질의로 읽히게)
class KEY(ctypes.Structure):
    _fields_ = [("down", wintypes.BOOL), ("rep", wintypes.WORD), ("vk", wintypes.WORD),
                ("sc", wintypes.WORD), ("ch", wintypes.WCHAR), ("st", wintypes.DWORD)]
class REC(ctypes.Structure):
    _fields_ = [("type", wintypes.WORD), ("_pad", wintypes.WORD), ("key", KEY)]
class COORD(ctypes.Structure):
    _fields_ = [("X", ctypes.c_short), ("Y", ctypes.c_short)]
class RECT(ctypes.Structure):
    _fields_ = [("L", ctypes.c_short), ("T", ctypes.c_short), ("R", ctypes.c_short), ("B", ctypes.c_short)]
class CSBI(ctypes.Structure):
    _fields_ = [("size", COORD), ("cur", COORD), ("attr", wintypes.WORD), ("win", RECT), ("max", COORD)]
sys.stdout.write("READY\r\nab"); sys.stdout.flush()
time.sleep(0.15)                                   # 호스트가 READY 를 내보낼 틈(시스템 판 대조 주입용)
info = CSBI(); k.GetConsoleScreenBufferInfo(hout, ctypes.byref(info))
exp = "%d;%d" % (info.cur.Y - info.win.T + 1, info.cur.X + 1)
t0 = time.monotonic()
sys.stdout.write("\x1b[c\x1b[6n\x1b[5n"); sys.stdout.flush()
got = []
first = done = None
end = time.monotonic() + 1.5
n = wintypes.DWORD(); buf = (REC * 64)()
while time.monotonic() < end:
    k.GetNumberOfConsoleInputEvents(hin, ctypes.byref(n))
    if n.value:
        k.ReadConsoleInputW(hin, buf, 64, ctypes.byref(n))
        for i in range(n.value):
            r = buf[i]
            if r.type == 1 and r.key.down and r.key.ch != "\0":
                if first is None:
                    first = time.monotonic() - t0
                got.append(r.key.ch)
        if done is None and "".join(got).endswith("\x1b[0n"):
            done = time.monotonic() - t0
    time.sleep(0.002)
sys.stdout.write("\r\nEXP=%s FIRST=%s DONE=%s IN=%s\r\nEND\r\n" % (
    exp, "%.4f" % first if first is not None else "-", "%.4f" % done if done is not None else "-",
    ascii("".join(got))))
sys.stdout.flush()
time.sleep(0.3)
'''

_DRIVER = r'''
import json, os, queue, re, sys, threading, time
sys.path.insert(0, sys.argv[1])
child, inject = sys.argv[2], sys.argv[3] == "1"
from pytmuxlib import conpty, model, pty_backend
from pytmuxlib.model import line_text
t0 = time.monotonic()
pty = pty_backend._OwnedConPty([sys.executable, child], cols=100, rows=24,
                               cwd=os.path.dirname(child), env=dict(os.environ))
pane = model.Pane(-1, -1, 100, 24)
sent = []
_write = pty.write
def _rec(data):
    sent.append(bytes(data))
    return _write(data)
pty.write = _rec                    # 패널이 자식에게 쓴 것을 적는다(경로는 그대로 진짜 pty)
pane.pty = pty                      # 패널의 질의 답 배선 — 서버와 같다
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
injected = False
deadline = time.monotonic() + 15
while time.monotonic() < deadline:
    try:
        d = q.get(timeout=0.05)
    except queue.Empty:
        continue
    if not d:
        break
    raw += d
    pane.feed(d)
    if ready is None and b"READY" in raw:
        ready = time.monotonic() - t0
    if inject and not injected and ready is not None:
        # 스스로 답하는 호스트가 질의를 **흘렸다면** 파서가 보게 될 것 — 우리는 답하면 안 된다.
        pane.feed(b"\x1b[c\x1b[6n\x1b[5n")
        injected = True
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
m = re.search(r"EXP=(\S+) FIRST=(\S+) DONE=(\S+) IN='([^']*)'", raw.decode("utf-8", "replace"))
out = {"source": conpty.CONPTY_DLL_SOURCE, "fwd": pty.forwards_queries,
       "verdict": pty._cp.handshake_da1, "ready": ready,
       "exp": m.group(1) if m else None, "first": m.group(2) if m else None,
       "done": m.group(3) if m else None,
       "child_in": m.group(4).encode("latin-1").decode("unicode_escape") if m else None,
       "sent": [s.decode("latin-1") for s in sent], "injected": injected,
       "text": text, "raw_head": repr(raw[:80]), "n_6n": raw.count(b"\x1b[6n")}
pty.write = _write
pty.terminate()
pty.close()
print("@@" + json.dumps(out))
'''


def _run(dll: str, keep_codepage: bool, inject: bool) -> dict:
    tmp = tempfile.mkdtemp(prefix="pytmux919-")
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
        p = subprocess.run([sys.executable, drv, ROOT, child, "1" if inject else "0"],
                           capture_output=True, timeout=60, env=env, cwd=tmp)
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


def _check_bundled(r, where):
    if r["source"] != "bundled":
        skip("번들 conpty.dll/OpenConsole.exe 가 없다(pywinpty 미설치) — 번들 갈래를 못 잰다")
    assert r["fwd"] is True, (where, "번들 pty 가 «질의를 넘긴다»를 안 밝혔다", r["fwd"])
    assert r["verdict"] == "answered", (where, "핸드셰이크 판정", r["verdict"], r["raw_head"])
    assert r["child_in"] is not None, (where, "자식 결과 줄이 안 왔다", r["raw_head"], r["text"][-400:])
    want = "\x1b[?6c\x1b[%sR\x1b[0n" % r["exp"]
    assert r["child_in"] == want, (
        "%s: 자식이 받은 답이 %r 다(기대 %r) — ESC[?6c 가 둘이면 시작 핸드셰이크에 두 번 답한 것 · "
        "비었으면 질의에 안 답한 것 · CPR 이 다르면 커서가 어긋났다" % (where, r["child_in"], want))
    # 우리가 쓴 것: 끝은 자식 질의 셋의 답 한 벌이다. 그 앞에 올 수 있는 것은 **호스트 제 것** CPR
    # 답뿐이다 — 번들 1.24 의 새 판(pywinpty 3.1.2 · 2026-12-12 CI 실측)은 자식이 콘솔 버퍼를 읽으면
    # 제 커서를 맞추려고 `ESC[6n` 을 스스로 보내고 그 답을 **자기가 먹는다**(자식에게 안 간다 — 위
    # child_in 단언이 잰다). 그 답을 막으면 호스트가 기다린다. 그래서 CPR 답의 수는 스트림에 나온
    # `ESC[6n` 의 수와 같아야 하고, DA1·DSR 답은 정확히 한 번이다(핸드셰이크 이중 답 변이가 여기서 운다).
    tail = ["\x1b[?6c", "\x1b[%sR" % r["exp"], "\x1b[0n"]
    sent = r["sent"]
    assert sent[-3:] == tail, (where, sent)
    assert all(re.fullmatch(r"\x1b\[\d+;\d+R", s) for s in sent[:-3]), (where, "호스트 CPR 밖의 것", sent)
    assert sent.count("\x1b[?6c") == 1 and sent.count("\x1b[0n") == 1, (where, sent)
    n_cpr = sum(1 for s in sent if s.endswith("R"))
    assert n_cpr == r["n_6n"], (where, "CPR 답 %d · 스트림의 ESC[6n %d" % (n_cpr, r["n_6n"]), sent)
    assert r["done"] not in (None, "-") and float(r["done"]) < 0.5, (
        "%s: 세 답이 다 오는 데 %s초 — 시한 안에 와야 한다" % (where, r["done"]))
    assert "^[" not in r["text"], (where, "패널에 캐럿 표기가 보인다", r["text"][-600:])


async def test_bundled_host_answers_child_queries_once():
    """① 번들 + 코드페이지 helper 경로(제품 경로) — 셋 다 한 번씩 · 정답 CPR · 0.5초 안."""
    _need_windows()
    _check_bundled(_run("bundled", keep_codepage=False, inject=False), "번들·helper")


async def test_bundled_host_answers_child_queries_once_on_shell_attach():
    """② 번들 + 코드페이지 강제를 끈 경로 — 셸이 첫 클라라 spawn 이 핸드셰이크에 답한다."""
    _need_windows()
    _check_bundled(_run("bundled", keep_codepage=True, inject=False), "번들·셸")


async def test_system_host_answers_itself_and_we_write_nothing():
    """③ 시스템 conhost — 호스트가 답하고 우리는 한 바이트도 안 쓴다(흘린 질의를 먹여도)."""
    _need_windows()
    r = _run("system", keep_codepage=False, inject=True)
    where = "시스템"
    assert r["source"] == "system", (where, r["source"])
    assert r["fwd"] is False, (where, "시스템 pty 가 «질의를 넘긴다»고 밝혔다")
    assert r["verdict"] is None, (where, r["verdict"])
    assert r["injected"], (where, "대조 주입을 못 했다", r["raw_head"])
    assert r["sent"] == [], (
        "%s: 스스로 답하는 호스트의 패널에 우리가 %r 를 썼다 — 자식이 두 번째 답을 키 입력으로 "
        "받는다" % (where, r["sent"]))
    cin = r["child_in"]
    assert cin is not None, (where, "자식 결과 줄이 안 왔다", r["raw_head"])
    assert len(re.findall(r"\x1b\[\?[\d;]*c", cin)) == 1, (where, "DA 답이 한 벌이 아니다", cin)
    assert re.findall(r"\x1b\[(\d+;\d+)R", cin) == [r["exp"]], (where, "CPR", cin, r["exp"])
    assert cin.count("\x1b[0n") == 1, (where, "DSR", cin)
