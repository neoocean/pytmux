#!/usr/bin/env python3
"""끝단 성능 벤치 — 서버를 **띄워서** W1·W2(끝단 MB/s) · W4 · W5 · W6(b) · W7 을 잰다(pytmux-897).

`python scripts/srvperf.py run --e2e` 가 부른다(직접 `python scripts/srvperf_e2e.py` 도 된다).
⛔ 합본 게이트(`check_all.py`)에는 안 넣는다 — 실 셸·실 PTY 를 띄우고 1~2분이 걸린다.

격리와 정리는 전부 `tests/blackbox.BlackboxServer` 한 벌이 한다(따로 만들지 않는다):
  · 새 스크래치 `PYTMUX_HOME`(+ 빈 `PYTMUX_CONFIG` · 토큰 DB · 캡처 · 실 Claude 무접촉).
  · 띄우기 **전에** `ipc.default_state_dir()` 과 기본 엔드포인트의 상태 파일이 스크래치 안인지
    묻는다(`_assert_isolated` — 밖이면 안 띄운다). 연결도 스크래치 안 포트파일·토큰으로만.
  · 정리는 `kill-server --yes` → 남은 것은 **그 홈의 pid 파일의 pid 로만**, 신원 확인 뒤.
    이름으로 죽이지 않는다. 끝나고 그 홈에 `*.port`·`*.sock`·`*.ptyhost.pid` 가 남았는지 리포트에 싣는다.
제품 기본 구성으로 잰다 — 하니스가 세우는 `PYTMUX_PTY_HOST=0` 을 걷어(Windows 기본 = pty-host 켬).

재는 것:
  W5      유휴 셸에 한 글자씩 N타 — E1(입력 전송 → 그 글자가 담긴 프레임 도착) p50/p95/p99 ms
  W1·W2   패널 안에서 `scripts/poc/perf_flood.py` 가 plain·color-256 을 쏟는다 — 끝단 MB/s
  W6(b)   패널 A 에서 color-256 이 흐르는 동안 패널 B 에 타이핑 — E1(폭주 중)
  W7      클라 1·2·4 가 붙은 채 color-256 — 끝단 MB/s
  W4      탭 5 × 패널 4 = 20 패널 · 출력 없음 · 클라 1 — 서버(+pty-host) CPU% 와 초당 프레임
못 재는 것: W6(a) 같은 패널 타이핑(폭주 자식이 stdin 을 안 읽어 셸 에코가 없다 — 실 Claude 패널이
있어야 잰다) · 루프 지연 p95(서버 안 계측 — M0-b/pytmux-898).
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import platform
import statistics
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (ROOT, os.path.join(ROOT, "tests")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

FLOOD = os.path.join(ROOT, "scripts", "poc", "perf_flood.py")
IS_WINDOWS = os.name == "nt"
ENTER = "\r" if IS_WINDOWS else "\n"
CLEAR_LINE = "\x1b" if IS_WINDOWS else "\x15"   # cmd: Esc 가 입력 줄을 지운다 · tty: ^U(KILL)

DEFAULTS = {"echo": 200, "plain_mb": 20.0, "color_mb": 10.0, "reps": 3,
            "fanout_mb": 6.0, "w6_mb": 40.0, "w6_echo": 60, "idle_s": 10.0}
#: 폭주 사이에 화면을 지운다(지난 회차의 스크롤이 다음 회차의 처음을 덮지 않게 · pytmux-902 와 같다).
CLEAR_SCREEN = "cls" if IS_WINDOWS else "clear"


def _pct(xs, p):
    s = sorted(xs)
    return s[min(len(s) - 1, int(round(p / 100 * (len(s) - 1))))] if s else None


def _lat(ms):
    if not ms:
        return {"n": 0}
    return {"n": len(ms), "p50": round(_pct(ms, 50), 2), "p95": round(_pct(ms, 95), 2),
            "p99": round(_pct(ms, 99), 2), "mean": round(statistics.fmean(ms), 2)}


def cpu_seconds(pid):
    """그 pid 의 누적 CPU 초(사용자+커널). 못 읽으면 None. 신호를 쏘지 않는다."""
    if IS_WINDOWS:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = wintypes.HANDLE
        h = k32.OpenProcess(0x1000, False, pid)        # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return None
        try:
            c, e, k, u = (wintypes.FILETIME() for _ in range(4))
            if not k32.GetProcessTimes(h, ctypes.byref(c), ctypes.byref(e),
                                       ctypes.byref(k), ctypes.byref(u)):
                return None
            f = lambda x: ((x.dwHighDateTime << 32) | x.dwLowDateTime) / 1e7  # noqa: E731
            return f(k) + f(u)
        finally:
            k32.CloseHandle(h)
    try:
        out = subprocess.run(["ps", "-o", "time=", "-p", str(pid)], capture_output=True,
                             text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    if not out:
        return None
    days = 0
    if "-" in out:
        d, out = out.split("-", 1)
        days = int(d)
    secs = 0.0
    for part in out.split(":"):
        secs = secs * 60 + float(part)
    return days * 86400 + secs


class Tap:
    """한 클라의 프레임을 쉬지 않고 읽어 (perf_counter, time, msg) 로 쌓는다.
    읽기를 멈추면 서버가 그 클라 때문에 막혀 측정이 틀어진다 — 그래서 늘 읽는다."""

    def __init__(self, reader):
        from pytmuxlib.protocol import read_msg
        self._read = read_msg
        self.reader = reader
        self.seen = []
        self.task = asyncio.get_running_loop().create_task(self._run())

    async def _run(self):
        while True:
            m = await self._read(self.reader)
            if m is None:
                return
            self.seen.append((time.perf_counter(), time.time(), m))

    async def until(self, pred, start, timeout):
        end = time.monotonic() + timeout
        i = start
        while time.monotonic() < end:
            while i < len(self.seen):
                if pred(self.seen[i][2]):
                    return self.seen[i]
                i += 1
            await asyncio.sleep(0.002)
        return None

    def layouts(self, start=0):
        return [m for _, _, m in self.seen[start:] if m.get("t") == "layout"]


def frame_text(m, pane=None):
    if m.get("t") not in ("screen", "screen-delta"):
        return ""
    if pane is not None and m.get("pane") != pane:
        return ""
    return json.dumps(m.get("rows", []), ensure_ascii=False)


class Session:
    def __init__(self, bb, writer, tap):
        self.bb, self.w, self.tap = bb, writer, tap
        self._n = 0
        self.misses = 0

    async def send(self, obj):
        from pytmuxlib.protocol import write_msg
        await write_msg(self.w, obj)

    async def keys(self, text):
        await self.send({"t": "input", "data": base64.b64encode(text.encode()).decode()})

    async def cmd(self, action, **kw):
        await self.send({"t": "cmd", "action": action, **kw})

    async def last_layout(self, pred, timeout=15.0):
        start = 0
        hit = await self.tap.until(lambda m: m.get("t") == "layout" and pred(m), start, timeout)
        return hit[2] if hit else None

    async def echo(self, n, pane=None, stop=None):
        """한 글자씩 쳐서 E1(ms). pane 을 주면 그 패널의 프레임만 본다. stop() 이 참이면 멈춘다."""
        ms = []
        self.misses = 0
        await self.keys(CLEAR_LINE)
        await asyncio.sleep(0.4)
        run = 0
        for _ in range(n):
            if stop and stop():
                break
            if run and run % 10 == 0:          # 좁은 패널에서도 한 줄 안(프롬프트 + 10자)
                await self.keys(CLEAR_LINE)
                await asyncio.sleep(0.3)
                run = 0
            run += 1
            start = len(self.tap.seen)
            t = time.perf_counter()
            await self.keys("x")
            want = "x" * run
            hit = await self.tap.until(lambda m, w=want: w in frame_text(m, pane), start, 3.0)
            if hit:
                ms.append((hit[0] - t) * 1e3)
            else:
                self.misses += 1                # 3초 안에 안 보였다 — 분포에서 빠지니 따로 센다
            await asyncio.sleep(0.03)
        await self.keys(CLEAR_LINE)
        await asyncio.sleep(0.2)
        return ms

    async def flood(self, kind, mb, extra_taps=()):
        """패널 안에서 perf_flood 를 돌려 끝단 MB/s. 끝 = 이 클라 프레임에 FLOODEND<꼬리>."""
        self._n += 1
        tag = f"Q{os.getpid() % 1000}N{self._n}"
        res = os.path.join(self.bb.home, f"flood-{self._n}.json")
        pids = self.bb._pid_entries()
        cpu0 = {f"{k}:{p}": cpu_seconds(p) for p, k in pids}
        start = len(self.tap.seen)
        await self.keys(f'"{sys.executable}" "{FLOOD}" {kind} {mb} "{res}" {tag}{ENTER}')
        hit = await self.tap.until(lambda m: f"FLOODEND{tag}" in frame_text(m), start, 600)
        if hit is None:
            return {"error": "FLOODEND 가 600초 안에 안 왔다"}
        cpu1 = {f"{k}:{p}": cpu_seconds(p) for p, k in pids}
        r = None
        for _ in range(200):
            try:
                with open(res, encoding="utf-8") as f:
                    r = json.load(f)
                break
            except (OSError, ValueError):
                await asyncio.sleep(0.05)
        if r is None:
            return {"error": "폭주 자식의 결과 파일이 없다"}
        dur = hit[1] - r["wall0"]
        frames = sum(1 for x in self.tap.seen[start:] if x[2].get("t") in ("screen", "screen-delta"))
        out = {"mb_s": round(r["bytes"] / 1e6 / dur, 3), "dur_s": round(dur, 3),
               "mb": round(r["bytes"] / 1e6, 2), "child_write_s": round(r["write_s"], 3),
               "frames": frames,
               "cpu_s": {k: (round(cpu1[k] - cpu0[k], 3)
                             if cpu0[k] is not None and cpu1[k] is not None else None)
                         for k in cpu0}}
        if extra_taps:
            out["other_clients_saw_end"] = [
                any(f"FLOODEND{tag}" in frame_text(m) for _, _, m in t.seen) for t in extra_taps]
        await self.keys(CLEAR_SCREEN + ENTER)
        await asyncio.sleep(1.0)
        return out


async def _connect(bb, cols=200, rows=52):
    from pytmuxlib import ipc
    from pytmuxlib.protocol import PROTO_VERSION, write_msg
    portfile, token = bb._guard_endpoint(bb.endpoint)
    reader, writer = await ipc.open_connection(bb.endpoint, portfile=portfile)
    await write_msg(writer, {"t": "hello", "proto": PROTO_VERSION, "cols": cols, "rows": rows,
                             "token": token})
    return writer, Tap(reader)


async def _measure(bb, p, log):
    out = {}
    w, tap = await _connect(bb)
    s = Session(bb, w, tap)
    lay = await s.last_layout(lambda m: m.get("panes"), 20)
    if lay is None:
        raise RuntimeError("첫 layout 이 안 왔다")
    await asyncio.sleep(3.0)                      # 셸 배너·프롬프트가 가라앉게
    out["pids"] = bb._pid_entries()

    log("W5 유휴 타이핑")
    out["W5_idle_e1_ms"] = {**_lat(await s.echo(p["echo"])), "miss": s.misses}

    log("W1·W2 끝단 처리량")
    out["W1_plain"] = [await s.flood("plain", p["plain_mb"]) for _ in range(p["reps"])]
    out["W2_color256"] = [await s.flood("color-256", p["color_mb"]) for _ in range(p["reps"])]

    log("W7 클라 1·2·4")
    w7 = {}
    extras = []
    for n in (1, 2, 4):
        while len(extras) < n - 1:
            extras.append(await _connect(bb))
            await asyncio.sleep(1.0)
        r = await s.flood("color-256", p["fanout_mb"], extra_taps=[t for _, t in extras])
        w7[str(n)] = r
    out["W7_color256_by_clients"] = w7
    for ew, et in extras:
        et.task.cancel()
        ew.close()

    log("W6(b) 다른 패널 폭주 중 타이핑")
    pane_a = lay.get("active")
    mark = len(tap.seen)
    await s.cmd("split", orient="lr")
    lay2 = await tap.until(lambda m: m.get("t") == "layout" and len(m.get("panes", [])) == 2,
                           mark, 20)
    if lay2 is None:
        out["W6b_flood_e1_ms"] = {"error": "split 뒤 패널 둘 layout 이 안 왔다"}
    else:
        pane_b = lay2[2].get("active")
        await asyncio.sleep(2.0)
        await s.cmd("select_pane_id", id=pane_a)
        await asyncio.sleep(0.3)
        s._n += 1
        tag = f"Q{os.getpid() % 1000}N{s._n}"
        res = os.path.join(bb.home, f"flood-{s._n}.json")
        st = len(tap.seen)
        await s.keys(f'"{sys.executable}" "{FLOOD}" color-256 {p["w6_mb"]} "{res}" {tag}{ENTER}')
        began = await tap.until(lambda m: f"FLOODBEGIN{tag}" in frame_text(m, pane_a), st, 30)
        await s.cmd("select_pane_id", id=pane_b)
        await asyncio.sleep(0.6)                   # 자식의 0.4초 쉼이 끝나고 폭주가 시작되게
        ended = {"v": False}

        def done():
            ended["v"] = any(f"FLOODEND{tag}" in frame_text(m, pane_a) for _, _, m in tap.seen[st:])
            return ended["v"]
        ms = await s.echo(p["w6_echo"], pane=pane_b, stop=done)
        out["W6b_flood_e1_ms"] = {**_lat(ms), "miss": s.misses, "flood_began": began is not None,
                                  "flood_still_running_at_end": not done()}
        await tap.until(lambda m: f"FLOODEND{tag}" in frame_text(m, pane_a), st, 600)
        await asyncio.sleep(0.8)

    log("W4 유휴 다패널(탭 5 × 패널 4)")
    per_tab = []
    for t in range(5):
        if t:
            mark = len(tap.seen)
            await s.cmd("new_window")
            await tap.until(lambda m: m.get("t") == "layout" and len(m.get("panes", [])) == 1,
                            mark, 20)
        orient = "tb"
        for _ in range(8):                         # 한 탭에서 패널 4개가 될 때까지(상한 8번)
            cur = tap.layouts()[-1] if tap.layouts() else {}
            have = len(cur.get("panes", []))
            if have >= 4:
                break
            mark = len(tap.seen)
            await s.cmd("split", orient=orient)
            orient = "lr" if orient == "tb" else "tb"
            await tap.until(lambda m, h=have: m.get("t") == "layout"
                            and len(m.get("panes", [])) == h + 1, mark, 20)
        last = tap.layouts()[-1] if tap.layouts() else {}
        per_tab.append(len(last.get("panes", [])))
    total = sum(per_tab)
    await asyncio.sleep(6.0)                       # 셸 20개가 뜨고 가라앉게
    pids = bb._pid_entries()
    cpu0 = {f"{k}:{p_}": cpu_seconds(p_) for p_, k in pids}
    f0 = len(tap.seen)
    t0 = time.perf_counter()
    await asyncio.sleep(p["idle_s"])
    dt = time.perf_counter() - t0
    cpu1 = {f"{k}:{p_}": cpu_seconds(p_) for p_, k in pids}
    frames = sum(1 for x in tap.seen[f0:] if x[2].get("t") in ("screen", "screen-delta"))
    out["W4_idle_20panes"] = {
        "panes_created": total, "seconds": round(dt, 2),
        "cpu_pct": {k: (round((cpu1[k] - cpu0[k]) / dt * 100, 2)
                        if cpu0[k] is not None and cpu1[k] is not None else None) for k in cpu0},
        "frames_per_s": round(frames / dt, 2), "msgs_per_s": round((len(tap.seen) - f0) / dt, 2)}
    tap.task.cancel()
    w.close()
    return out


def run_e2e(params=None, log=print) -> dict:
    """서버 하나를 격리해 띄우고 W1·W2·W4·W5·W6(b)·W7 을 잰 뒤 내린다. 리포트 dict."""
    from blackbox import BlackboxServer, describe_server
    from pytmuxlib import ipc
    p = {**DEFAULTS, **(params or {})}
    # 서버 구현은 `PYTMUX_SERVER_BIN` 스위치를 따른다(pytmux-1043) — `BlackboxServer` 가 그 값을
    # 절대경로로 고쳐 자식에게 넘기고(없는 파일이면 여기서 떨어진다), Windows 는 번들 ConPTY 를 세운다.
    bb = BlackboxServer()
    bb.env.pop("PYTMUX_PTY_HOST", None)            # 제품 기본 구성(Windows = pty-host 켬)
    state_dir = bb._with_env(ipc.default_state_dir)
    rep = {"schema": "pytmux-srvperf-e2e/1", "params": p,
           "generated_utc": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime()),
           "env": {"os": platform.system(), "os_release": platform.release(),
                   "processor": platform.processor() or platform.machine(),
                   "cpu_count": os.cpu_count(), "python": platform.python_version(),
                   # ★ 어느 서버를 쟀나 — 구현(`python`|`rust`)과 이진 식별값(경로·크기·mtime·해시 앞 16자).
                   #   수치만 남으면 다음 사람이 그 수치를 어느 이진에 댈지 모른다.
                   "server": describe_server(bb.env)},
           "isolation": {"home": bb.home, "state_dir": state_dir,
                         "state_dir_inside_home": os.path.commonpath(
                             [os.path.realpath(state_dir), os.path.realpath(bb.home)])
                         == os.path.realpath(bb.home),
                         "pty_host": os.environ.get("PYTMUX_PTY_HOST") or "제품 기본"},
           "unmeasured": {
               "W6a": "같은 패널 타이핑 — 폭주 자식이 stdin 을 안 읽어 셸 에코가 없다(실 Claude 패널 필요)",
               "loop_p95": "이벤트 루프 지연 p95 — 서버 안 계측(M0-b · pytmux-898)"}}
    try:
        if not rep["isolation"]["state_dir_inside_home"]:
            raise RuntimeError(f"격리 실패 — {state_dir} 가 {bb.home} 밖이다. 안 띄운다")

        async def go():
            await bb.start()
            # ⛔ 재기 전에 **실제로 뜬 것**을 본다. 스위치가 안 먹었으면(런처가 변수를 안 읽으면) 수치는
            #    다른 구현의 것이고, 그것을 이 구현의 이름으로 싣는 것이 가장 나쁜 결과다.
            seen = bb.server_identity()
            rep["server_observed"] = seen
            if seen["impl"] != seen["expected"]:
                raise RuntimeError(f"서버 구현 불일치 — {seen['expected']} 를 재려 했는데 뜬 것은 "
                                   f"{seen['impl']} 다({seen['image']}). 재지 않았다")
            return await _measure(bb, p, log)
        rep["results"] = asyncio.run(go())
        rep["tracebacks"] = bb.error_log_tracebacks()
    except Exception as e:                          # 리포트에 남기고 정리는 반드시 한다
        rep["error"] = repr(e)
        try:
            rep["boot"] = bb.start_failure_context()
        except Exception:
            pass
    finally:
        rep["cleanup_left_pids"] = bb.stop()
        try:
            left = sorted(os.listdir(bb.state_dir))
        except OSError:
            left = []
        rep["state_files_after"] = left
        rep["leftover_endpoints"] = [n for n in left
                                     if n.endswith((".port", ".sock", ".ptyhost.pid"))]
        bb.cleanup()
    return rep


def server_line(rep) -> str:
    """리포트의 「어느 서버를 쟀나」 한 줄. 옛 리포트(칸 없음)는 파이썬 서버다."""
    srv = rep.get("env", {}).get("server") or {"impl": "python"}
    if srv.get("impl") != "rust":
        return "서버: python(정본)"
    return (f"서버: rust · {srv.get('bin')} · {srv.get('bin_size')} B · {srv.get('bin_mtime')} · "
            f"sha256 {srv.get('bin_sha256')}"
            + (f" · ConPTY {srv.get('conpty_dir')}" if srv.get("conpty_dir") else ""))


def summarize_e2e(rep) -> str:
    L = [f"pytmux srvperf e2e — {rep['env']['os']} {rep['env']['os_release']} · "
         f"{rep['env']['processor']} · 파이썬 {rep['env']['python']} · pty-host "
         f"{rep['isolation']['pty_host']}",
         server_line(rep),
         f"격리: 상태 디렉터리가 스크래치 안 = {rep['isolation']['state_dir_inside_home']}"]
    if rep.get("error"):
        L.append(f"✗ 오류: {rep['error']}")
    r = rep.get("results") or {}
    if "W5_idle_e1_ms" in r:
        x = r["W5_idle_e1_ms"]
        L.append(f"W5  유휴 E1          p50 {x.get('p50')} · p95 {x.get('p95')} · p99 {x.get('p99')} ms (n={x['n']} · 놓침 {x.get('miss')})")
    for key, label in (("W1_plain", "W1  plain 끝단"), ("W2_color256", "W2  color-256 끝단")):
        if key in r:
            vals = [x.get("mb_s") for x in r[key] if x.get("mb_s")]
            L.append(f"{label:20s} " + " · ".join(f"{v} MB/s" for v in vals)
                     + (f"  (최선 {max(vals)} · 중앙값 {statistics.median(vals)})" if vals else ""))
    if "W7_color256_by_clients" in r:
        L.append("W7  color-256 클라별  " + " · ".join(
            f"클라 {n}: {x.get('mb_s')} MB/s" for n, x in r["W7_color256_by_clients"].items()))
    if "W6b_flood_e1_ms" in r:
        x = r["W6b_flood_e1_ms"]
        L.append(f"W6b 폭주 중 E1(다른 패널) p50 {x.get('p50')} · p95 {x.get('p95')} · "
                 f"p99 {x.get('p99')} ms (n={x.get('n')} · 놓침 {x.get('miss')} · 끝까지 폭주 중={x.get('flood_still_running_at_end')})")
    if "W4_idle_20panes" in r:
        x = r["W4_idle_20panes"]
        L.append(f"W4  유휴 {x['panes_created']}패널   CPU% {x['cpu_pct']} · 프레임 {x['frames_per_s']}/s")
    L.append(f"정리: 남은 pid {rep.get('cleanup_left_pids')} · 남은 엔드포인트 파일 "
             f"{rep.get('leftover_endpoints')}")
    if rep.get("tracebacks"):
        L.append(f"⚠ 서버 트레이스백 {len(rep['tracebacks'])}건")
    L.append("못 잰 것: " + " · ".join(f"{k}({v.split(' — ')[0]})" for k, v in rep["unmeasured"].items()))
    return "\n".join(L)


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError, OSError):
        pass
    _rep = run_e2e(log=lambda s: print(f"  … {s}", flush=True))
    print(summarize_e2e(_rep))
    if len(sys.argv) > 1:
        with open(sys.argv[1], "w", encoding="utf-8") as _f:
            json.dump(_rep, _f, ensure_ascii=False, indent=1)
