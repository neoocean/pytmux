#!/usr/bin/env python3
"""출력 폭주 중 처리량과 키 지연 — 시나리오 W2 · W5 · W6 (pytmux-899 · pytmux-900).

`server-latency-throughput-scenario-2026-12-09` §5.1 의 고정 워크로드 셋을 **격리 서버 하나**에서
차례로 잰다. 서버 쪽 숫자는 `debug-stats` 의 단계별 계측(pytmux-898 `serverperf`)에서 읽는다.

  W2  color 출력 N 바이트를 200x50 패널에 흘린다 → 끝단 MB/s(명령 전송 → 끝 표식이 든 프레임) ·
      서버 CPU 초 · 그 패널의 screen 프레임 수와 초당 프레임 · feed/flush/render 합.
  W5  유휴 셸에 키 N 번 → E1(키 전송 → 그 글자가 든 screen 프레임) p50/p95/p99.
  W6b 좌우로 나눈 뒤 왼쪽 패널에 color 를 계속 흘리는 동안 **오른쪽 패널**에 키 N 번 → E1.
  W6a 같은 폭주 중 **폭주하는 그 패널**에 키 N 번 → 키 전송 → 그 패널의 다음 screen 프레임.
      (폭주하는 프로그램은 stdin 을 안 읽으므로 «에코»가 없다 — 그래서 «그 패널이 다음 화면을
      내기까지»를 잰다. 입력이 프레임을 당기는지가 이 값이다.)

**격리**(CLAUDE.md ⛔): `tests/blackbox.py` 의 `BlackboxServer` 위에서만 돈다 — 스크래치
`PYTMUX_HOME` + 실제로 만든 빈 `PYTMUX_CONFIG`, 띄우기 전 `default_state_dir()` 검사, 정리는
`kill-server --yes` 후 상태 디렉터리의 pid 로만. `--scratch` 를 주면 그 아래에 홈을 만든다.

사용:
  python scripts/bench_flood_echo.py --scratch <디렉터리> [--mb 4] [--keys 200] [--json out.json]
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import random
import statistics
import sys
import tempfile
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(_ROOT, "tests"))
sys.path.insert(0, _ROOT)

FLOOD_PY = r'''
import sys, time
mode, arg = sys.argv[1], float(sys.argv[2])
out = sys.stdout.buffer
rows = []
for n in range(2000):
    c = 31 + n % 7
    rows.append(("\x1b[%dmline %09d\x1b[0m the \x1b[1;%dmquick\x1b[0m brown fox jumps over "
                 "the lazy dog 0123456789\n" % (c, n, c)).encode())
block = b"".join(rows)
if mode == "bytes":
    total, sent = int(arg), 0
    while sent < total:
        b = block[: total - sent]
        out.write(b)
        sent += len(b)
    out.write(b"\x1b[0m\nFLOOD" + b"DONE\n")
else:
    end = time.time() + arg
    while time.time() < end:
        out.write(block)
    out.write(b"\x1b[0m\nFLOOD" + b"OVER\n")
out.flush()
'''


def _pct(xs, p):
    s = sorted(xs)
    return s[min(len(s) - 1, int(round(p / 100 * (len(s) - 1))))] if s else None


def _summ(ms):
    if not ms:
        return {"n": 0}
    return {"n": len(ms), "p50": round(_pct(ms, 50), 2), "p95": round(_pct(ms, 95), 2),
            "p99": round(_pct(ms, 99), 2), "max": round(max(ms), 2),
            "mean": round(statistics.fmean(ms), 2)}


def _row_text(segs):
    return "".join(s[0] for s in segs if isinstance(s, list) and s and isinstance(s[0], str))


class Tracker:
    """소켓을 **끊김 없이** 읽는 태스크(시한으로 읽기를 취소하면 프레임 경계가 깨진다) +
    패널별 화면 텍스트 모델(screen 은 통째로 · screen-delta 는 바뀐 행만)."""

    def __init__(self, reader, writer):
        from pytmuxlib.protocol import read_msg
        self._read = read_msg
        self.reader, self.writer = reader, writer
        self.rows: dict = {}          # pane → [text, ...]
        self.frames: list = []        # (도착 perf_counter, pane)
        self.layout = None
        self.stats = []
        self.event = asyncio.Event()
        self.task = asyncio.create_task(self._run())

    async def _run(self):
        while True:
            m = await self._read(self.reader)
            if m is None:
                return
            now = time.perf_counter()
            t = m.get("t")
            if t in ("screen", "screen-delta") and m.get("pane") is not None:
                pid = m["pane"]
                cur = self.rows.setdefault(pid, [])
                if t == "screen":
                    self.rows[pid] = [_row_text(r) for r in m.get("rows", [])]
                else:
                    for y, segs in m.get("rows", []):
                        while len(cur) <= y:
                            cur.append("")
                        cur[y] = _row_text(segs)
                self.frames.append((now, pid))
            elif t == "layout":
                self.layout = m
            elif t == "debug_stats":
                self.stats.append(m.get("stats") or {})
            self.event.set()

    async def wait(self, pred, timeout):
        end = time.perf_counter() + timeout
        while not pred():
            left = end - time.perf_counter()
            if left <= 0:
                return False
            self.event.clear()
            try:
                await asyncio.wait_for(self.event.wait(), min(left, 0.05))
            except asyncio.TimeoutError:
                pass
        return True

    def text(self, pane):
        return "\n".join(self.rows.get(pane, []))

    async def send(self, obj):
        from pytmuxlib.protocol import write_msg
        await write_msg(self.writer, obj)

    async def keys(self, text, pane=None):
        msg = {"t": "input", "data": base64.b64encode(text.encode()).decode()}
        if pane is not None:
            msg["pane"] = pane
        await self.send(msg)

    async def perf(self):
        n = len(self.stats)
        await self.send({"t": "cmd", "action": "debug_stats"})
        await self.wait(lambda: len(self.stats) > n, 10)
        return (self.stats[-1] if len(self.stats) > n else {}).get("perf") or {}


def _perf_delta(a, b):
    """두 `perf` 한 장의 차이(누적 칸) + 뒤 장의 루프 지연."""
    if not a or not b:
        return None
    out = {"cpu_s": round(b["cpu_s"] - a["cpu_s"], 3), "wall_s": round(b["wall_s"] - a["wall_s"], 3)}
    for name in ("feed", "flush_tick", "flush_kick", "render", "serialize", "write", "scan"):
        pa, pb = a["phases"].get(name, {}), b["phases"].get(name, {})
        out[name] = {"n": pb.get("n", 0) - pa.get("n", 0),
                     "s": round(pb.get("total_s", 0) - pa.get("total_s", 0), 3)}
    out["feed"]["MB"] = round((b["phases"]["feed"]["bytes"] - a["phases"]["feed"]["bytes"]) / 1e6, 3)
    out["loop_lag"] = b.get("loop_lag")
    return out


def _panes(tr):
    lay = tr.layout or {}
    return [p for p in lay.get("panes", []) if isinstance(p, dict)]


async def _active_pane(tr):
    await tr.wait(lambda: _panes(tr), 10)
    act = [p["id"] for p in _panes(tr) if p.get("active")]
    return act[0] if act else _panes(tr)[0]["id"]


async def _idle(tr, quiet=0.6, cap=8.0):
    """화면 프레임이 `quiet` 초 동안 안 올 때까지(상한 `cap`)."""
    end = time.perf_counter() + cap
    while time.perf_counter() < end:
        n = len(tr.frames)
        await asyncio.sleep(quiet)
        if len(tr.frames) == n:
            return


def _gap():
    """키 사이 간격 — 무작위(20~50ms)라야 프레임 박자와 위상이 안 맞물린다."""
    return random.uniform(0.02, 0.05)


async def _echo(tr, pane, n):
    """키 `x` 를 하나씩 보내고 그 패널의 텍스트에 x 가 하나 더 늘 때까지(ms)."""
    base = tr.text(pane).count("x")
    ms = []
    for i in range(1, n + 1):
        t = time.perf_counter()
        await tr.keys("x", pane)
        ok = await tr.wait(lambda: tr.text(pane).count("x") >= base + i, 2.0)
        if ok:
            ms.append((time.perf_counter() - t) * 1000)
        else:
            base = tr.text(pane).count("x") - i     # 놓친 것은 기준을 다시 잡는다
        await asyncio.sleep(_gap())
    return ms


async def _next_frame(tr, pane, n):
    """키를 보내고 **그 패널의 다음 screen 프레임**이 오기까지(ms) — 폭주하는 그 패널(W6a)."""
    ms = []
    for _ in range(n):
        mark = len(tr.frames)
        t = time.perf_counter()
        await tr.keys("x", pane)
        ok = await tr.wait(lambda: any(p == pane for _, p in tr.frames[mark:]), 2.0)
        if ok:
            at = next(a for a, p in tr.frames[mark:] if p == pane)
            ms.append((at - t) * 1000)
        await asyncio.sleep(_gap())
    return ms


def _fps(tr, pane, t0, t1):
    n = sum(1 for a, p in tr.frames if p == pane and t0 <= a <= t1)
    return n, (round(n / (t1 - t0), 1) if t1 > t0 else None)


async def run(args):
    from blackbox import BlackboxServer, ENTER
    from pytmuxlib import ipc
    if args.scratch:
        os.makedirs(args.scratch, exist_ok=True)
        tempfile.tempdir = os.path.abspath(args.scratch)
    bb = BlackboxServer()
    if args.pty_host is not None:
        bb.env["PYTMUX_PTY_HOST"] = args.pty_host      # 블랙박스 기본은 0 · Windows 제품 기본은 1
    res = {"python": sys.version.split()[0], "platform": sys.platform,
           "pty_host": bb.env.get("PYTMUX_PTY_HOST")}
    try:
        await bb.start()
        res["home"] = bb.home
        portfile, token = bb._guard_endpoint(bb.endpoint)
        reader, writer = await ipc.open_connection(bb.endpoint, portfile=portfile)
        from pytmuxlib.protocol import PROTO_VERSION, write_msg
        await write_msg(writer, {"t": "hello", "proto": PROTO_VERSION, "cols": args.cols,
                                 "rows": args.rows, "token": token})
        tr = Tracker(reader, writer)
        bb.clients.append(type("C", (), {"close": lambda self: writer.close()})())
        flood = os.path.join(bb.home, "flood.py")
        with open(flood, "w", encoding="utf-8") as f:
            f.write(FLOOD_PY)
        py = sys.executable
        a = await _active_pane(tr)
        await _idle(tr, 1.0, 15)

        only = set(args.only.split(",")) if args.only else None
        # ── W2: 끝단 처리량(200x50 패널 하나) ──
        runs = []
        for _ in range(args.reps if not only or "W2" in only else 0):
            await tr.keys('cls' + ENTER, a)
            await _idle(tr)
            p0 = await tr.perf()
            t0 = time.perf_counter()
            await tr.keys(f'"{py}" "{flood}" bytes {int(args.mb * 1e6)}{ENTER}', a)
            ok = await tr.wait(lambda: "FLOODDONE" in tr.text(a), args.timeout)
            t1 = time.perf_counter()
            p1 = await tr.perf()
            n, fps = _fps(tr, a, t0, t1)
            runs.append({"ok": ok, "s": round(t1 - t0, 3),
                         "MB_s": round(args.mb / (t1 - t0), 3) if ok else None,
                         "frames": n, "fps": fps, "perf": _perf_delta(p0, p1)})
            await _idle(tr)
        res["W2"] = runs

        # ── W5: 유휴 E1 ──
        await tr.keys('cls' + ENTER, a)
        await _idle(tr)
        res["W5"] = _summ(await _echo(tr, a, args.keys if not only or "W5" in only else 0))
        await tr.keys("\x1b", a)          # cmd: 입력 줄 비우기
        await tr.keys('cls' + ENTER, a)
        await _idle(tr)

        # ── W6: 좌우로 나누고 왼쪽(a)에 계속 흘린다 ──
        await tr.send({"t": "cmd", "action": "split", "orient": "lr"})
        await tr.wait(lambda: len(_panes(tr)) >= 2, 10)
        b = await _active_pane(tr)
        await _idle(tr, 1.0, 15)
        for label, target, fn in (("W6b", b, _echo), ("W6a", a, _next_frame)):
            if only and label not in only:
                continue
            secs = args.keys * 0.06 + 3
            await tr.keys(f'"{py}" "{flood}" secs {secs:.0f}{ENTER}', a)
            await tr.wait(lambda: "line 0" in tr.text(a), 10)
            await asyncio.sleep(0.5)                       # 폭주 판정이 서게
            p0 = await tr.perf()
            t0 = time.perf_counter()
            ms = await fn(tr, target, args.keys)
            t1 = time.perf_counter()
            p1 = await tr.perf()
            n, fps = _fps(tr, a, t0, t1)
            res[label] = {"e1": _summ(ms), "flood_frames": n, "flood_fps": fps,
                          "perf": _perf_delta(p0, p1)}
            await tr.wait(lambda: "FLOODOVER" in tr.text(a), secs + 30)
            await tr.keys("\x1b", target)
            await tr.keys('cls' + ENTER, a)
            await _idle(tr)
        res["error_log_tracebacks"] = bb.error_log_tracebacks()
    finally:
        left = bb.stop()
        res["cleanup_left_pids"] = left
        res["pidfiles_after"] = bb.pidfiles()
        bb.cleanup()
    return res


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--scratch", help="격리 홈을 만들 디렉터리(없으면 시스템 임시 디렉터리)")
    ap.add_argument("--mb", type=float, default=4.0)
    ap.add_argument("--reps", type=int, default=3)
    ap.add_argument("--keys", type=int, default=200)
    ap.add_argument("--cols", type=int, default=200)
    ap.add_argument("--rows", type=int, default=51)
    ap.add_argument("--timeout", type=float, default=120)
    ap.add_argument("--pty-host", choices=("0", "1"),
                    help="PYTMUX_PTY_HOST (블랙박스 기본 0 · Windows 제품 기본 1)")
    ap.add_argument("--seed", type=int, default=899)
    ap.add_argument("--only", help="쉼표로 고른 워크로드만(W2,W5,W6b,W6a)")
    ap.add_argument("--json")
    args = ap.parse_args()
    os.environ.pop("NO_COLOR", None)
    random.seed(args.seed)
    res = asyncio.run(run(args))
    text = json.dumps(res, ensure_ascii=False, indent=1)
    print(text)
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            f.write(text)


if __name__ == "__main__":
    main()
