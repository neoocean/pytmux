#!/usr/bin/env python3
"""pytmux 서버·GUI 대 설치된 터미널 앱 비교 계측 (pytmux-781) — 다시 돌릴 수 있는 한 벌.

같은 맥에서 «큰 출력 처리량 · 질의 왕복 · 키→서버 프레임 지연 · 메모리» 를 잰다.
**격리 규율**(CLAUDE.md ⛔): pytmux 쪽은 전부 `tests/blackbox.py` 의 `BlackboxServer` 위에서만 돈다 —
스크래치 `PYTMUX_HOME` + 실제로 만든 빈 `PYTMUX_CONFIG`, 띄우기 전 `default_state_dir()` 검사, 정리는
`kill-server --yes` 후 pid 파일의 pid 로만. 이름으로 죽이지 않는다. 외부 터미널 앱은 **내가 연 창 id** 만
닫고 앱을 이름으로 끄지 않는다. 아무것도 설치하지 않는다(없는 터미널은 «미설치» 로 표에 남는다).

## 무엇을 재나 (그리고 무엇을 못 재나)
  drain   64KiB 씩 stdout 에 쓴 뒤 DSR(ESC[6n)로 동기 — 터미널이 앞선 바이트를 **파싱까지** 마친 시각.
          ⚠ «화면에 그려진 시각» 이 아니다(그리기 완료는 화면 기록 권한이 있어야 픽셀로 잰다).
  rtt     DSR 왕복(프로세스→터미널 파서→프로세스). 파서 지연의 하한이지 키→화면 지연이 아니다.
          ⚠ pytmux 에서는 **서버가** DSR 에 답하므로(model.py) GUI 를 거치지 않는다 — 서버 경로만 잰다.
  echo    (pytmux 전용) 소켓 클라가 `input` 을 보내고 그 글자가 든 `screen-delta` 가 돌아오기까지.
          = 키→서버 프레임 지연. GUI 가 그것을 퍼올려 그리는 시간은 **포함하지 않는다**.
  mem     터미널 프로세스 RSS(유휴 → 출력 뒤). pytmux = GUI + 서버 + pid 파일의 pty-host(내 pid 만).
          ⚠ Terminal.app 은 사용자의 다른 창과 한 프로세스라 절대값이 아니라 **증가분** 만 의미가 있다.
  gui-cpu pytmux GUI 의 CPU 초(출력 구간) 와 서버가 끝낸 뒤 GUI 가 조용해지기까지의 꼬리 시간 —
          GUI 가 소화에 얼마나 뒤처지는지의 대리 지표(화면 기록 없이 잴 수 있는 것).

사용:
  python3 scripts/bench_terminals.py                       # 설치된 것 전부, 50MB, 2회
  python3 scripts/bench_terminals.py --mb 20 --reps 1 --only server,gui
  python3 scripts/bench_terminals.py --json out.json       # 결과 JSON 도 저장
대상: server · gui(client/build/pytmux-gui-macos-arm64.app 안 이진 또는 --gui-bin) · terminal-app ·
      iterm2 / ghostty / warp / wezterm / kitty / alacritty (설치 여부만 확인 — 자동 조종은 AppleScript 가
      되는 Terminal.app 뿐이다. 나머지는 «설치됨·조종 미구현» 으로 보고).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import platform
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(_ROOT, "tests"))
sys.path.insert(0, _ROOT)

from blackbox import BlackboxServer, BlackboxError  # noqa: E402

PROBE = os.path.join(_ROOT, "scripts", "bench_term_probe.py")
APPS = {  # 이름 → 후보 경로
    "terminal-app": ["/System/Applications/Utilities/Terminal.app", "/Applications/Utilities/Terminal.app"],
    "iterm2": ["/Applications/iTerm.app", "~/Applications/iTerm.app"],
    "ghostty": ["/Applications/Ghostty.app", "~/Applications/Ghostty.app"],
    "warp": ["/Applications/Warp.app", "~/Applications/Warp.app"],
    "wezterm": ["/Applications/WezTerm.app", "~/Applications/WezTerm.app"],
    "kitty": ["/Applications/kitty.app", "~/Applications/kitty.app"],
    "alacritty": ["/Applications/Alacritty.app", "~/Applications/Alacritty.app"],
}


# ── 공용 ────────────────────────────────────────────────────────────────
def _pct(xs, p):
    s = sorted(xs)
    return s[min(len(s) - 1, int(round(p / 100 * (len(s) - 1))))] if s else None


def rss_mb(pids):
    """내 pid 들의 RSS 합(MB)과 pid 별 값. 죽은 pid 는 뺀다."""
    per = {}
    for p in pids:
        r = subprocess.run(["/bin/ps", "-o", "rss=", "-p", str(p)], capture_output=True, text=True)
        if r.returncode == 0 and r.stdout.strip():
            per[p] = round(int(r.stdout.strip()) / 1024, 1)
    return round(sum(per.values()), 1), per


def cpu_seconds(pid):
    """`ps -o time=` (M:SS.cc 또는 H:MM:SS) → 초."""
    r = subprocess.run(["/bin/ps", "-o", "time=", "-p", str(pid)], capture_output=True, text=True)
    t = r.stdout.strip()
    if not t:
        return None
    parts = [float(x) for x in t.replace("-", ":").split(":")]
    s = 0.0
    for x in parts:
        s = s * 60 + x
    return s


def make_data(dirpath, mb):
    """plain: 80열 줄. color: 줄마다 SGR 색이 바뀌는 판. 둘 다 약 `mb` MB."""
    paths = {}
    for kind in ("plain", "color"):
        p = os.path.join(dirpath, f"{kind}.txt")
        n = tot = 0
        with open(p, "wb") as f:
            while tot < mb * 1e6:
                body = f"line {n:09d} the quick brown fox jumps over the lazy dog 0123456789 abcdefghij"
                if kind == "color":
                    c = 31 + n % 7
                    body = f"\x1b[{c}mline {n:09d}\x1b[0m the \x1b[1;{c}mquick\x1b[0m brown fox jumps over the lazy dog 0123456789"
                b = (body + "\n").encode()
                f.write(b)
                tot += len(b)
                n += 1
        paths[kind] = p
    return paths


def installed():
    out = {}
    for k, cands in APPS.items():
        out[k] = next((os.path.expanduser(c) for c in cands if os.path.isdir(os.path.expanduser(c))), None)
    return out


def read_json(path):
    with open(path) as f:
        return json.load(f)


def wait_file(path, timeout):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if os.path.exists(path):
            try:
                return read_json(path)
            except ValueError:
                pass
        time.sleep(0.2)
    return None


# ── pytmux (서버 + 소켓 클라, 선택적으로 GUI) ──────────────────────────────────
async def _run_in_pane(bb, c, cmd, out, timeout, tick=None):
    """패널에서 `cmd` 를 치고 `out` JSON 이 생길 때까지 프레임을 계속 읽는다(안 읽으면 서버가 막힌다)."""
    if os.path.exists(out):
        os.unlink(out)
    n0 = len(c.seen)
    await c.send_input(cmd + "\n")
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        await c.pump(0.2)
        if tick:
            tick()
        if os.path.exists(out):
            try:
                res = read_json(out)
                break
            except ValueError:
                pass
    else:
        return None, len(c.seen) - n0
    await c.pump(0.5)
    return res, len(c.seen) - n0


async def _echo_latency(c, n):
    """글자 `x` 를 하나씩 보내고 그 글자(누적 i 개)가 든 screen/screen-delta 가 오기까지(ms)."""
    ms = []
    await c.send_input("\x15")                      # ^U: 줄 비움
    await c.quiet(0.5, 3)
    for i in range(1, n + 1):
        mark = len(c.seen)
        t = time.perf_counter()
        await c.send_input("x")
        got = None
        while time.perf_counter() - t < 2.0:
            for m in c.seen[mark:]:
                if m.get("t") in ("screen-delta", "screen") and m.get("pane") is not None:
                    for row in m.get("rows", []):
                        segs = row[1] if (m["t"] == "screen-delta" and len(row) == 2) else row
                        txt = "".join(s[0] for s in segs if isinstance(s, list) and s)
                        if txt.count("x") >= i:
                            got = True
                            break
                if got:
                    break
            if got:
                break
            await c.pump(0.002)
        if got:
            ms.append((time.perf_counter() - t) * 1000)
        await asyncio.sleep(0.03)
    await c.send_input("\x15")
    return ms


async def bench_pytmux(args, data, with_gui):
    label = "gui" if with_gui else "server"
    res = {"target": "pytmux-" + label}
    bb = BlackboxServer()
    gui = None
    try:
        await bb.start()
        # 큰 격자로 붙어 GUI 창이 «가장 작은 뷰어» 가 되게 한다(window-size=smallest).
        c = await bb.connect(cols=args.cols, rows=args.rows)
        await c.pump(2.0)
        if with_gui:
            gb = os.path.abspath(args.gui_bin)
            if not os.path.exists(gb):
                return {"target": "pytmux-gui", "skipped": f"GUI 이진이 없다: {gb}"}
            gui = subprocess.Popen([gb], env=bb.env, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=bb.home)
            await asyncio.sleep(8.0)
            await c.pump(1.0)
            if gui.poll() is not None:
                return {"target": "pytmux-gui", "skipped": f"GUI 가 바로 끝났다 rc={gui.returncode}"}

        def mypids():
            return bb.server_pids() + ([gui.pid] if gui else [])

        res["pids"] = {"server_side": bb.server_pids(), "gui": gui.pid if gui else None}
        res["rss_idle_mb"], res["rss_idle_by_pid"] = rss_mb(mypids())

        out = os.path.join(bb.home, "r.json")
        py = sys.executable
        # rtt (서버가 답하는 DSR)
        r, _ = await _run_in_pane(bb, c, f"{py} {PROBE} rtt {args.rtt} {out}", out, 120)
        res["rtt_dsr_server"] = r
        # echo: 키→서버 프레임
        ms = await _echo_latency(c, args.echo)
        res["echo_ms"] = {"n": len(ms), "p50": round(_pct(ms, 50), 2) if ms else None,
                          "p95": round(_pct(ms, 95), 2) if ms else None,
                          "max": round(max(ms), 2) if ms else None,
                          "mean": round(statistics.fmean(ms), 2) if ms else None}
        # drain
        res["drain"] = {}
        for kind, path in data.items():
            runs = []
            for _ in range(args.reps):
                cpu0 = cpu_seconds(gui.pid) if gui else None
                r, frames = await _run_in_pane(bb, c, f"{py} {PROBE} drain {path} {out}", out, args.timeout)
                if r is None:
                    runs.append({"timeout": True})
                    break
                r["client_frames"] = frames
                if gui:
                    # GUI 꼬리: 서버가 끝낸 뒤에도 GUI CPU 가 계속 오르는 시간
                    t_end = time.monotonic()
                    last, last_t = cpu_seconds(gui.pid), time.monotonic()
                    while time.monotonic() - t_end < 60:
                        await c.pump(0.5)
                        cur = cpu_seconds(gui.pid)
                        if cur is not None and last is not None and cur - last < 0.05:
                            break
                        last = cur
                    r["gui_tail_s"] = round(time.monotonic() - t_end, 1)
                    r["gui_cpu_s"] = round((cpu_seconds(gui.pid) or 0) - (cpu0 or 0), 2)
                runs.append(r)
            res["drain"][kind] = runs
        res["rss_after_mb"], res["rss_after_by_pid"] = rss_mb(mypids())
        res["error_log_tracebacks"] = bb.error_log_tracebacks()
    finally:
        left = []
        if gui and gui.poll() is None:
            gui.terminate()                 # 내가 띄운 pid 만
            try:
                gui.wait(10)
            except subprocess.TimeoutExpired:
                gui.kill()
        left = bb.stop()
        gone = not bb.pidfiles() or not left
        res["cleanup_left_pids"] = left
        bb.cleanup()
    return res


# ── Terminal.app (AppleScript, 내가 연 창 id 만) ─────────────────────────────
def _osa(script, timeout=60):
    try:
        r = subprocess.run(["/usr/bin/osascript", "-e", script], capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:   # 자동화 권한 대화상자가 사람을 기다리는 경우(실측 2026-12-06)
        return 124, "", "osascript 타임아웃 — 자동화(Automation) 권한 대화상자 대기로 보인다"
    return r.returncode, r.stdout.strip(), r.stderr.strip()


def bench_terminal_app(args, data):
    res = {"target": "terminal-app"}
    app_pids = subprocess.run(["/usr/bin/pgrep", "-x", "Terminal"], capture_output=True, text=True).stdout.split()
    res["was_running"] = bool(app_pids)
    rc, out, err = _osa('tell application "Terminal" to do script ""', timeout=20)
    if rc != 0:
        return {"target": "terminal-app", "skipped": f"AppleScript 거절/실패(자동화 권한?): {err[:200]}"}
    m = re.search(r"window id (\d+)", out)
    if not m:
        return {"target": "terminal-app", "skipped": f"창 id 를 못 읽었다: {out!r}"}
    wid = m.group(1)
    tmp = tempfile.mkdtemp(prefix="pbt-", dir="/tmp")
    try:
        time.sleep(3)
        pids = subprocess.run(["/usr/bin/pgrep", "-x", "Terminal"], capture_output=True, text=True).stdout.split()
        pids = [int(p) for p in pids]
        res["pids"] = pids
        res["rss_idle_mb"], res["rss_idle_by_pid"] = rss_mb(pids)

        def run(cmd, out, timeout):
            if os.path.exists(out):
                os.unlink(out)
            _osa('tell application "Terminal" to do script "%s" in window id %s' % (cmd.replace('"', '\\"'), wid))
            return wait_file(out, timeout)

        py = sys.executable
        o = os.path.join(tmp, "r.json")
        res["rtt_dsr"] = run(f"{py} {PROBE} rtt {args.rtt} {o}", o, 120)
        res["drain"] = {}
        for kind, path in data.items():
            runs = []
            for _ in range(args.reps):
                r = run(f"{py} {PROBE} drain {path} {o}", o, args.timeout)
                runs.append(r or {"timeout": True})
                if not r:
                    break
            res["drain"][kind] = runs
        time.sleep(2)
        res["rss_after_mb"], res["rss_after_by_pid"] = rss_mb(pids)
    finally:
        _osa('tell application "Terminal" to close (window id %s) saving no' % wid)
        shutil.rmtree(tmp, ignore_errors=True)
    return res


# ── 보고 ─────────────────────────────────────────────────────────────────
def _med(runs, key):
    xs = [r[key] for r in runs if isinstance(r, dict) and key in r and r[key] is not None]
    return round(statistics.median(xs), 2) if xs else None


def render(results, found, args):
    L = []
    L.append(f"측정 {time.strftime('%Y-%m-%d %H:%M')} · {platform.machine()} · macOS {platform.mac_ver()[0]} · "
             f"load {os.getloadavg()[0]:.1f}/{os.getloadavg()[1]:.1f}/{os.getloadavg()[2]:.1f} · 데이터 {args.mb}MB×2 · reps {args.reps}")
    L.append("")
    L.append("설치 확인: " + ", ".join(f"{k}={'있음' if v else '없음'}" for k, v in found.items()))
    L.append("")
    L.append("| 대상 | plain MB/s | color MB/s | plain 초 | DSR 왕복 p50/p95 ms | 키→서버프레임 p50/p95 ms | RSS 유휴→후 MB (증가) | 비고 |")
    L.append("|---|---|---|---|---|---|---|---|")
    for r in results:
        if "skipped" in r:
            L.append(f"| {r['target']} | - | - | - | - | - | - | 건너뜀: {r['skipped']} |")
            continue
        d = r.get("drain", {})
        rtt = r.get("rtt_dsr") or r.get("rtt_dsr_server") or {}
        e = r.get("echo_ms") or {}
        note = []
        if r["target"] == "pytmux-gui":
            tails = [x.get("gui_tail_s") for x in d.get("plain", []) if x.get("gui_tail_s") is not None]
            cpus = [x.get("gui_cpu_s") for x in d.get("plain", []) if x.get("gui_cpu_s") is not None]
            if tails:
                note.append(f"GUI 꼬리 {statistics.median(tails)}s · GUI CPU {statistics.median(cpus)}s/회")
        if r["target"] == "terminal-app":
            note.append("RSS 는 사용자의 다른 창 포함" if r.get("was_running") else "")
        if any(x.get("sync_ok") is False for k in d for x in d[k] if isinstance(x, dict)):
            note.append("DSR 동기 실패 있음")
        if any(x.get("timeout") for k in d for x in d[k] if isinstance(x, dict)):
            note.append("타임아웃 있음")
        L.append("| %s | %s | %s | %s | %s/%s | %s/%s | %s→%s (+%s) | %s |" % (
            r["target"], _med(d.get("plain", []), "mb_s"), _med(d.get("color", []), "mb_s"),
            _med(d.get("plain", []), "sync_s"), rtt.get("p50"), rtt.get("p95"), e.get("p50"), e.get("p95"),
            r.get("rss_idle_mb"), r.get("rss_after_mb"),
            round((r.get("rss_after_mb") or 0) - (r.get("rss_idle_mb") or 0), 1), "; ".join(n for n in note if n)))
    return "\n".join(L)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--mb", type=int, default=50)
    ap.add_argument("--reps", type=int, default=2)
    ap.add_argument("--rtt", type=int, default=200)
    ap.add_argument("--echo", type=int, default=100)
    ap.add_argument("--cols", type=int, default=200)
    ap.add_argument("--rows", type=int, default=60)
    ap.add_argument("--timeout", type=int, default=400)
    ap.add_argument("--only", default="server,gui,terminal-app")
    ap.add_argument("--gui-bin", default=os.path.join(_ROOT, "client", "build", "pytmux-gui-macos-arm64.app",
                                                    "Contents", "MacOS", "pytmux-gui"))
    ap.add_argument("--json")
    args = ap.parse_args()
    if platform.system() != "Darwin":
        sys.exit("macOS 전용이다(Terminal.app·GUI 이진·ps 형식).")
    only = set(args.only.split(","))
    found = installed()
    tmp = tempfile.mkdtemp(prefix="pbt-data-", dir="/tmp")
    results = []
    try:
        data = make_data(tmp, args.mb)
        def step(name, fn):
            try:
                r = fn()
            except Exception as e:          # 한 대상이 죽어도 앞 결과는 남긴다
                r = {"target": name, "skipped": f"예외 {type(e).__name__}: {e}"[:300]}
            results.append(r)
            if args.json:
                with open(args.json, "w") as f:
                    json.dump(results, f, ensure_ascii=False, indent=1)
        if "server" in only:
            step("pytmux-server", lambda: asyncio.run(bench_pytmux(args, data, False)))
        if "gui" in only:
            step("pytmux-gui", lambda: asyncio.run(bench_pytmux(args, data, True)))
        if "terminal-app" in only and found["terminal-app"]:
            step("terminal-app", lambda: bench_terminal_app(args, data))
        for k, v in found.items():
            if k != "terminal-app" and v and k in only:
                results.append({"target": k, "skipped": "설치돼 있으나 자동 조종 미구현(AppleScript 창 id 가 없다)"})
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print(render(results, found, args))
    if args.json:
        with open(args.json, "w") as f:
            json.dump(results, f, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
