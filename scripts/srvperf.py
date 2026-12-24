#!/usr/bin/env python3
"""서버 성능 측정 하니스와 로컬 회귀 관문(pytmux-897 · M0-a).

설계 SSOT = 트래커 문서 `pytmux/server-latency-throughput-scenario-2026-12-09` §5.
**서버를 띄우지 않는다** — 서버의 두 순수 파이썬 핫패스(`Pane.feed` · flush 한 프레임의
render+델타+JSON)를 같은 프로세스에서 고정 워크로드(`scripts/poc/perf_workloads.py`)로
잰다. 그래서 라이브 데몬을 건드릴 길이 없고, 그래도 CLI 는 시작하자마자 `PYTMUX_HOME` 을
새 스크래치로 세우고 `ipc.default_state_dir()` 이 그 안인지 확인한 뒤에만 잰다.

잰 것(이름 = 리포트 칸):
  feed.<워크로드>        W1~W3 · 200x50 · 8 KiB 슬라이스 · MB/s(클수록 좋다)
  render.<워크로드>      flush 한 프레임의 render ms(200x50 · 8슬라이스마다 · 작을수록)
  echo.p50               W5 대용 — 한 글자 에코의 서버 일(feed+render+델타+프레임) µs
  (관문 밖 · 참고) 슬라이스 p99/max ms(W6 대용 — 폭주 중 입력이 기다리는 한 조각) ·
                 델타 ms · JSON ms · 프레임 KiB · 클라 1·2·4 에 frame_msg 다시 인코딩(W7 대용)
  ⚠ W4(유휴 다패널 CPU)·끝단 E1 은 서버 틱·소켓이 있어야 잰다 — 리포트 `unmeasured` 에 사유와 함께 남긴다.

소음: 반복(--reps) 마다 값을 모아 중앙값·최선·최소·최대를 싣고, (최대−최소)/중앙값 을 그 칸의
소음 추정으로 싣는다. 관문은 **최선값**(MB/s 는 최대 · ms 는 최소)끼리 비교한다 — 이 상자는
P/E 코어 혼합(12세대)이라 같은 코드가 한 반복 통째로 30% 느리게 도는 일이 있고(실측: 중앙값
비교로 5번 중 2번 거짓 붉음), 방해받지 않은 반복이 코드의 속도에 가장 가깝다. 그래도 붉으면
**한 번 다시 재서** 두 측정의 최선값으로 다시 판정한다(확인 재측정) — 진짜 회귀는 두 번 다
느리고, 소음은 두 번 연속 같은 칸을 치기 어렵다.

사용:
  python scripts/srvperf.py run                     # 전체 측정 → 사람용 요약
  python scripts/srvperf.py run --json out.json     # + JSON(`-` 면 표준출력에 JSON 만)
  python scripts/srvperf.py baseline --quick        # 이 상자의 기준값을 쓴다(저장소 밖)
  python scripts/srvperf.py check --quick           # 기준값 대비 회귀 판정(rc 0/1/3)
  python scripts/srvperf.py check --quick --gate    # 합본 게이트 모드(기준 상자에서만 판정)
  python scripts/srvperf.py check --quick --inject-slowdown 1.5   # 관문이 무는지 본다
  python scripts/srvperf.py run --e2e               # + 서버를 격리해 띄워 끝단 W1·W2·W4~W7(1~2분)
  python scripts/srvperf.py run --e2e-only          # 끝단만(프로세스 안 측정을 건너뛴다)
  PYTMUX_SERVER_BIN=<pytmux-server> python scripts/srvperf.py run --e2e-only   # Rust 서버의 끝단(pytmux-1043)
  python scripts/srvperf.py cases --list            # 별도 측정 이름
  python scripts/srvperf.py cases parser-box search-100k --json _scratch/after_server.json
  python scripts/srvperf.py cases all --reps 7 --json _scratch/before_server.json
  python scripts/srvperf.py compare _scratch/before_server.json _scratch/after_server.json
  python scripts/srvperf.py selftest                # 하니스 자기 검사(수 초)
  python scripts/srvperf.py profile color-256       # cProfile + 제거 실험(맞춰 본다)

종료코드(check): 0 통과 · 1 회귀(붉음) · 3 SKIP(기준값 없음·기준 상자 아님·부하·상자/파이썬/인자
불일치 — 사유를 요약 줄에 낸다) · 2 사용 오류. 기준값 파일은 상자별로 **저장소 밖**에 둔다
(`PYTMUX_PERF_BASELINE` 또는 Windows `%LOCALAPPDATA%\\pytmux-perf\\` · 그 밖 `~/.cache/pytmux-perf/`).
합본 게이트(`check_all.py` 「성능 회귀」 스텝 · `--fast` 포함)가 `check --quick --gate` 를 부른다 —
사람 결정 2026-12-10: 기준 상자는 `REFERENCE_BOXES` 의 Windows 상자 하나, 그 밖·기준값 없음·고부하는
사유와 함께 SKIP(게이트 실패 아님). 목표(`TARGETS`)는 리포트에 칸으로만 보이고 관문이 아니다.
⚠ 기준값은 **코드가 빨라지면 다시 쓴다** — 빨라진 뒤에도 옛 기준값이면 관문이 그만큼 느슨해진다
(pytmux-888 의 SGR 메모·`_serialize_row` 지름길이 통합되면 `baseline --quick` 을 다시 친다).

탐지 하한(이 상자 실측 2026-12-10 · 문턱 −20%): `--inject-slowdown 1.5` 는 10칸 전부 붉고
(최저 속도비 0.67), 1.25 는 속도비 0.81 로 **통과한다** — 관문이 잡는 것은 대략 ×1.3 이상이다.
⚠ W1 plain 은 문서 §5.1 대로 80자 줄이다. 문서 §2.2 의 12.9 MB/s 는 200자 줄 시제품 값이라
같은 칸이 아니다(줄바꿈·스크롤이 바이트당 2.5배 많다).
"""
from __future__ import annotations

import argparse
import gc
import hashlib
import json
import os
import platform
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_POC = os.path.join(ROOT, "scripts", "poc")
for _p in (ROOT, _POC):
    if _p not in sys.path:
        sys.path.insert(0, _p)

SCHEMA = "pytmux-srvperf/1"
DEFAULT_TOLERANCE = 0.20          # 문서 §5.4 제안: −20% 에서 실패
CALIB_SLOW_LIMIT = 1.25           # 보정 루프가 기준보다 25% 넘게 느리면 상자가 바쁘다 → SKIP
COLS, ROWS = 200, 50
RENDER_EVERY = 8                  # 8 슬라이스마다 한 프레임(문서 §2.2 (다))
RENDER_STREAMS = ("plain", "color-256", "claude_busy")

#: 모드별 인자. quick = 관문용 축소판(수 초), full = 이슈에 적을 값.
MODES = {
    "quick": {"mb": 0.5, "reps": 5, "echo": 400, "render_frames": 20},
    "full": {"mb": 2.0, "reps": 5, "echo": 2000, "render_frames": 40},
}

#: 목표(사람이 정함 2026-12-10 · 문서 §5.3). **보고만 한다** — 관문은 기준값 대비 회귀 비교이고
#: 목표 미달로는 붉어지지 않는다. 값은 최선값과 비교한다.
TARGETS = {
    "feed.color-256": (">=", 3.0),
    "feed.color-truecolor": (">=", 2.1),
    "render.plain": ("<=", 2.0),
    "render.color-256": ("<=", 2.0),
    "render.claude_busy": ("<=", 2.0),
}

#: 관문을 판정하는 **기준 상자**(사람 결정 2026-12-10). box id 는 `box_id()` 의 해시다.
#: 다른 상자에서 `check --gate` 는 측정 없이 SKIP 한다(그 상자의 기준값을 써 두었어도).
#: 다른 상자에서 일부러 판정하려면 `PYTMUX_PERF_GATE_ANY_BOX=1`.
REFERENCE_BOXES = {
    "af586bd1dd": "Windows 11 · Intel 12세대(Family 6 Model 151) 20코어 · CPython 3.13",
}

UNMEASURED = {
    "W4": "유휴 다패널 CPU — 서버 틱이 있어야 잰다(`run --e2e`)",
    "W5-e2e": "유휴 타이핑 E1 끝단 — 여기 값은 서버 일만(`run --e2e` 가 끝단을 잰다)",
    "W6-e2e": "폭주 중 타이핑 E1 끝단 — 여기 값은 슬라이스 한 조각의 상한 대용(`run --e2e`)",
    "W7-e2e": "클라 1·2·4 끝단 MB/s — 여기 값은 frame_msg 다시 인코딩 비용만(`run --e2e`)",
}


def target_rows(metrics: dict) -> list:
    """목표 표 대비 칸(보고용). 이번 측정에 없는 칸은 건너뛴다."""
    out = []
    for k, (op, goal) in TARGETS.items():
        m = metrics.get(k)
        if m is None:
            continue
        v = m.get("best", m["median"])
        met = v >= goal if op == ">=" else v <= goal
        out.append({"metric": k, "op": op, "target": goal, "value": v, "unit": m["unit"],
                    "met": met, "gap": round(v / goal, 3)})
    return out


# ------------------------------------------------------------------ 통계
def _pct(xs, p):
    if not xs:
        return 0.0
    s = sorted(xs)
    return s[min(len(s) - 1, int(round(p / 100.0 * (len(s) - 1))))]


def _summ(values, better):
    """반복값 → 중앙값·최선·최소·최대·소음((최대−최소)/중앙값). better = higher | lower."""
    med = statistics.median(values)
    best = max(values) if better == "higher" else min(values)
    return {"median": round(med, 4), "best": round(best, 4), "min": round(min(values), 4),
            "max": round(max(values), 4), "n": len(values),
            "noise": round((max(values) - min(values)) / med, 4) if med else 0.0}


def _busy_wait(seconds):
    end = time.perf_counter() + seconds
    while time.perf_counter() < end:
        pass


# ------------------------------------------------------------------ 환경
def box_id() -> str:
    """상자 식별자 — 호스트 이름을 그대로 싣지 않고 해시만(리포트가 트래커에 간다)."""
    raw = "|".join((platform.node(), platform.machine(), platform.processor(),
                    str(os.cpu_count())))
    return hashlib.sha1(raw.encode()).hexdigest()[:10]


def _git_rev():
    try:
        r = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT,
                           capture_output=True, text=True, timeout=5)
        return r.stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def load_average():
    """1분 부하(POSIX). Windows 는 None — 그때는 보정 루프로만 판정한다."""
    try:
        return round(os.getloadavg()[0], 2)
    except (AttributeError, OSError):
        return None


def calibrate(reps: int = 7) -> float:
    """pytmux 코드를 안 타는 고정 파이썬 루프(ms · 최솟값). 상자의 «지금 속도» 지표다 —
    pytmux 가 느려져도 이 값은 안 변하므로, 이 값이 기준보다 크게 느리면 원인은 상자다."""
    best = float("inf")
    for _ in range(reps):
        t0 = time.perf_counter()
        d = {}
        acc = 0
        for i in range(60000):
            d[i & 1023] = i
            acc += len(str(i))
        best = min(best, time.perf_counter() - t0)
    return round(best * 1e3, 3)


def collect_env() -> dict:
    return {
        "box": box_id(),
        "os": platform.system(), "os_release": platform.release(),
        "os_version": platform.version(), "machine": platform.machine(),
        "processor": platform.processor() or platform.machine(),
        "cpu_count": os.cpu_count(),
        "python": platform.python_version(),
        "impl": platform.python_implementation(),
        "compiler": platform.python_compiler(),
        "git": _git_rev(),
        "load1": load_average(),
        "calib_ms": calibrate(),
    }


# ------------------------------------------------------------- 느려짐 주입
@contextmanager
def injected_slowdown(factor: float):
    """`Pane.feed`·`Pane.render` 를 factor 배로 느리게(원래 일 + 그 시간의 (factor−1)배 바쁜
    대기). 관문이 정말 무는지 보는 뮤테이션 — 동작은 그대로라 화면은 같다. 반드시 되돌린다."""
    from pytmuxlib.model import Pane
    if factor <= 1.0:
        yield
        return
    orig_feed, orig_render = Pane.feed, Pane.render

    def slow_feed(self, data):
        t0 = time.perf_counter()
        r = orig_feed(self, data)
        _busy_wait((time.perf_counter() - t0) * (factor - 1.0))
        return r

    def slow_render(self, *a, **kw):
        t0 = time.perf_counter()
        r = orig_render(self, *a, **kw)
        _busy_wait((time.perf_counter() - t0) * (factor - 1.0))
        return r

    Pane.feed, Pane.render = slow_feed, slow_render
    try:
        yield
    finally:
        Pane.feed, Pane.render = orig_feed, orig_render


# ------------------------------------------------------------------ 측정
def _new_pane():
    from pytmuxlib.model import Pane
    return Pane(pid=-1, fd=-1, cols=COLS, rows=ROWS)


def _slices(data):
    from pytmuxlib.protocol import FEED_SLICE
    return [data[i:i + FEED_SLICE] for i in range(0, len(data), FEED_SLICE)]


def measure_feed(data: bytes):
    """한 번 먹이고 (총 초, 슬라이스별 초)."""
    pane = _new_pane()
    times = []
    feed = pane.feed
    for s in _slices(data):
        t0 = time.perf_counter()
        feed(s)
        times.append(time.perf_counter() - t0)
    return sum(times), times


def _delta(prev, rows):
    if prev is None or len(prev) != len(rows):
        return None
    return [[y, rows[y]] for y in range(len(rows)) if rows[y] != prev[y]]


def measure_render(data: bytes, max_frames: int):
    """flush 한 프레임 모방: 8 슬라이스 먹일 때마다 render → 델타 → frame_msg.
    반환: render·델타·JSON 의 프레임당 ms 와 프레임 KiB."""
    from pytmuxlib.protocol import frame_msg
    pane = _new_pane()
    tr = td = tj = 0.0
    nbytes = frames = 0
    prev = None
    sl = _slices(data)
    for i, s in enumerate(sl, 1):
        pane.feed(s)
        if i % RENDER_EVERY and not (i == len(sl) and not frames):   # 짧아도 한 프레임은 잰다
            continue
        t0 = time.perf_counter()
        rows, cur = pane.render(True)
        t1 = time.perf_counter()
        _delta(prev, rows)
        t2 = time.perf_counter()
        b = frame_msg({"t": "screen", "pane": 1, "rows": rows, "cursor": cur,
                       "wrap": [], "top": 0})
        t3 = time.perf_counter()
        tr += t1 - t0
        td += t2 - t1
        tj += t3 - t2
        nbytes += len(b)
        frames += 1
        prev = rows
        if frames >= max_frames:
            break
    if not frames:
        return None
    return {"render_ms": tr / frames * 1e3, "delta_ms": td / frames * 1e3,
            "json_ms": tj / frames * 1e3, "frame_kib": nbytes / frames / 1024,
            "frames": frames}


def measure_echo(n: int):
    """W5 대용 — 한 글자 에코의 서버 일(feed b"a" → render → 델타 → frame_msg). µs 목록."""
    import perf_workloads as wl
    from pytmuxlib.protocol import frame_msg
    pane = _new_pane()
    pane.feed(wl.echo_prelude(COLS, ROWS))
    prev, _ = pane.render(True)
    out = []
    size = 0
    for i in range(n):
        t0 = time.perf_counter()
        pane.feed(b"a")
        rows, cur = pane.render(True)
        changed = _delta(prev, rows) or []
        b = frame_msg({"t": "screen-delta", "pane": 1, "rows": changed, "cursor": cur,
                       "wrap": [], "top": 0})
        out.append((time.perf_counter() - t0) * 1e6)
        size = len(b)
        prev = rows
        if i % 150 == 149:
            pane.feed(b"\r\n\x1b[32muser@box\x1b[0m:~$ ")
            prev, _ = pane.render(True)
    return out, size


def measure_fanout(data: bytes, reps: int = 60):
    """W7 대용 — 같은 full 화면을 클라 N 명에게 frame_msg 로 다시 인코딩(ms/프레임)."""
    from pytmuxlib.protocol import frame_msg
    pane = _new_pane()
    pane.feed(data[:60000])
    rows, cur = pane.render(True)
    msg = {"t": "screen", "pane": 1, "rows": rows, "cursor": cur, "wrap": [], "top": 0}
    out = {}
    for n in (1, 2, 4):
        best = float("inf")
        for _ in range(3):
            t0 = time.perf_counter()
            for _ in range(reps):
                for _ in range(n):
                    frame_msg(msg)
            best = min(best, (time.perf_counter() - t0) / reps)
        out[str(n)] = round(best * 1e3, 4)
    return out


def measure(mode: str = "quick", *, mb=None, reps=None, echo=None, render_frames=None,
            only=None, slowdown: float = 1.0, progress=None) -> dict:
    """전체 측정 → 리포트 dict(JSON 직렬화 가능). `slowdown` > 1 이면 느려짐 주입."""
    import perf_workloads as wl
    from pytmuxlib.protocol import FEED_SLICE
    p = dict(MODES[mode])
    for k, v in (("mb", mb), ("reps", reps), ("echo", echo), ("render_frames", render_frames)):
        if v is not None:
            p[k] = v
    names = [n for n in wl.STREAMS if not only or n in only]
    env = collect_env()
    data = {n: wl.generate(n, int(p["mb"] * 1e6), COLS, ROWS) for n in names}
    feed_vals = {n: [] for n in names}
    slice_ms = {n: [] for n in names}
    render_vals = {n: [] for n in names if n in RENDER_STREAMS}
    render_side = {}
    echo_p50, echo_all, echo_bytes = [], [], 0
    with injected_slowdown(slowdown):
        for n in names:          # 데우기(정규식·캐시) — 재지 않는다
            measure_feed(data[n][:65536])
        for r in range(p["reps"]):
            if progress:
                progress(f"rep {r + 1}/{p['reps']}")
            for n in names:
                gc.collect()
                total, times = measure_feed(data[n])
                feed_vals[n].append(len(data[n]) / 1e6 / total)
                slice_ms[n].extend(t * 1e3 for t in times)
                if n in render_vals:
                    rr = measure_render(data[n], p["render_frames"])
                    if rr:
                        render_vals[n].append(rr["render_ms"])
                        render_side.setdefault(n, []).append(rr)
            if p["echo"] and not only:
                gc.collect()
                us, echo_bytes = measure_echo(p["echo"])
                echo_p50.append(_pct(us, 50))
                echo_all.extend(us)
        fanout = (measure_fanout(data["color-256"]) if "color-256" in data else None)

    metrics = {}
    for n in names:
        metrics[f"feed.{n}"] = {"unit": "MB/s", "better": "higher",
                                "workload": wl.STREAMS[n][0], **_summ(feed_vals[n], "higher")}
    for n, vals in render_vals.items():
        if vals:
            metrics[f"render.{n}"] = {"unit": "ms/frame", "better": "lower",
                                      "workload": wl.STREAMS[n][0], **_summ(vals, "lower")}
    if echo_p50:
        metrics["echo.p50"] = {"unit": "us", "better": "lower", "workload": "W5",
                               **_summ(echo_p50, "lower")}
    info = {
        "slices": {n: {"p50_ms": round(_pct(v, 50), 3), "p99_ms": round(_pct(v, 99), 3),
                       "max_ms": round(max(v), 3)} for n, v in slice_ms.items() if v},
        "frame": {n: {k: round(statistics.median(x[k] for x in v), 4)
                      for k in ("delta_ms", "json_ms", "frame_kib")}
                  for n, v in render_side.items()},
        "echo": ({"p50_us": round(_pct(echo_all, 50), 1),
                  "p95_us": round(_pct(echo_all, 95), 1),
                  "p99_us": round(_pct(echo_all, 99), 1),
                  "frame_bytes": echo_bytes} if echo_all else None),
        "fanout_frame_msg_ms": fanout,
    }
    return {
        "schema": SCHEMA,
        "generated_utc": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime()),
        "mode": mode,
        "params": {**p, "cols": COLS, "rows": ROWS, "feed_slice": FEED_SLICE,
                   "render_every": RENDER_EVERY, "only": sorted(only) if only else None},
        "workloads": {n: {"id": wl.STREAMS[n][0], "desc": wl.STREAMS[n][1],
                          "bytes": len(data[n]), "sha": wl.digest(data[n])}
                      for n in names},
        "env": env,
        "injected_slowdown": slowdown if slowdown > 1.0 else None,
        "metrics": metrics,
        "info": info,
        "unmeasured": UNMEASURED,
        "noise_max": max((m["noise"] for m in metrics.values()), default=0.0),
        "targets": target_rows(metrics),
    }


# ------------------------------------------------------------------ 요약
def summarize(rep: dict) -> str:
    e = rep["env"]
    L = [f"pytmux srvperf ({rep['mode']}) — {e['os']} {e['os_release']} · {e['processor']} · "
         f"{e['cpu_count']}코어 · {e['impl']} {e['python']} · git {e['git']} · box {e['box']}",
         f"params: {json.dumps(rep['params'], ensure_ascii=False)} · "
         f"calib {e['calib_ms']} ms · load1 {e['load1']}"]
    if rep.get("injected_slowdown"):
        L.append(f"⚠ 느려짐 주입 ×{rep['injected_slowdown']} (뮤테이션 — 이 값을 기준값으로 쓰지 말 것)")
    L.append(f"{'지표':28s} {'최선':>10s} {'중앙값':>10s} {'단위':9s} {'최소':>9s} {'최대':>9s} "
             f"{'소음':>6s}  목표")
    goals = {t["metric"]: t for t in rep.get("targets", [])}
    for k, m in rep["metrics"].items():
        g = goals.get(k)
        gtxt = (f"  {'≥' if g['op'] == '>=' else '≤'}{g['target']} "
                f"{'달성' if g['met'] else '미달'}(×{g['gap']})" if g else "")
        L.append(f"{m['workload']} {k:25s} {m['best']:10.3f} {m['median']:10.3f} {m['unit']:9s} "
                 f"{m['min']:9.3f} {m['max']:9.3f} {m['noise'] * 100:5.1f}%{gtxt}")
    if goals:
        hit = sum(1 for t in goals.values() if t["met"])
        L.append(f"목표(보고만 · 관문 아님): {hit}/{len(goals)} 달성")
    info = rep["info"]
    for n, s in info["slices"].items():
        L.append(f"  slice {n:16s} p50 {s['p50_ms']:.3f} · p99 {s['p99_ms']:.3f} · "
                 f"max {s['max_ms']:.3f} ms")
    for n, f in info["frame"].items():
        L.append(f"  frame {n:16s} delta {f['delta_ms']:.3f} ms · json {f['json_ms']:.3f} ms · "
                 f"{f['frame_kib']:.1f} KiB")
    if info["echo"]:
        x = info["echo"]
        L.append(f"  echo  p50 {x['p50_us']} · p95 {x['p95_us']} · p99 {x['p99_us']} µs · "
                 f"{x['frame_bytes']} B")
    if info["fanout_frame_msg_ms"]:
        L.append("  fanout frame_msg ms/프레임: " + " · ".join(
            f"클라 {k} {v}" for k, v in info["fanout_frame_msg_ms"].items()))
    L.append("못 잰 것: " + " · ".join(f"{k}({v.split(' — ')[0]})"
                                    for k, v in rep["unmeasured"].items()))
    L.append(f"소음(최대): {rep['noise_max'] * 100:.1f}%")
    return "\n".join(L)


# ------------------------------------------------------------- 기준값·관문
def default_baseline_path(mode: str, box: str = None) -> str:
    env = os.environ.get("PYTMUX_PERF_BASELINE")
    if env:
        return env
    if os.name == "nt":
        base = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"),
                            "pytmux-perf")
    else:
        base = os.path.join(os.path.expanduser("~"), ".cache", "pytmux-perf")
    return os.path.join(base, f"baseline-{box or box_id()}-{mode}.json")


def write_baseline(rep: dict, path: str) -> None:
    if rep.get("injected_slowdown"):
        raise ValueError("느려짐을 주입한 측정은 기준값이 될 수 없다")
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(rep, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def read_baseline(path: str):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return None


def _comparable_params(p):
    return {k: p.get(k) for k in ("mb", "reps", "echo", "render_frames", "cols", "rows",
                                  "feed_slice", "render_every", "only")}


def gate_preflight(base, box: str, gate: bool):
    """측정 **전에** 알 수 있는 SKIP 사유(없으면 None) — 재 봐야 버릴 측정을 안 한다."""
    if gate and box not in REFERENCE_BOXES and os.environ.get("PYTMUX_PERF_GATE_ANY_BOX") != "1":
        return (f"기준 상자가 아니다(box {box}) — 성능 관문은 기준 상자"
                f"({', '.join(REFERENCE_BOXES)})에서만 판정한다")
    if base is None:
        return "기준값 없음 — `srvperf.py baseline --quick` 으로 이 상자의 기준값을 먼저 쓴다"
    if base.get("env", {}).get("box") != box:
        return f"다른 상자의 기준값이다(box {base.get('env', {}).get('box')} ≠ {box})"
    return None


def load_skip_reason(base, cur):
    """**부하** 때문에 비교를 접는 사유(없으면 None) — 상자가 바쁘거나 기준보다 느리게 돈다.

    `skip_reason` 의 마지막 두 갈래다. 따로 둔 까닭(pytmux-1051~1054 · 1022): 「주입한 ×3 느려짐을
    무는가」를 재는 뮤테이션은 이 사유와 무관하게 답이 나온다(소음보다 훨씬 큰 차이다). 그런데
    관문이 판정을 접으면 그 시험이 SKIP 을 「못 물었다」로 읽어, 부하가 높은 상자에서 늘 붉었다.
    """
    be, ce = base["env"], cur["env"]
    load = ce.get("load1")
    if load is not None and load >= max(4.0, 0.7 * (ce.get("cpu_count") or 1)):
        return f"상자가 바쁘다(load1 {load} · 코어 {ce.get('cpu_count')})"
    bc, cc = be.get("calib_ms"), ce.get("calib_ms")
    if bc and cc and cc > bc * CALIB_SLOW_LIMIT:
        return (f"상자가 기준보다 느리게 돈다(보정 루프 {cc} ms ≥ 기준 {bc} ms × "
                f"{CALIB_SLOW_LIMIT}) — 부하 의심")
    return None


def skip_reason(base, cur, judge_under_load: bool = False):
    """비교하면 안 되는 사유(없으면 None). 순서 = 가장 근본적인 것부터.

    `judge_under_load` — 부하 사유(`load_skip_reason`)를 건너뛴다. ⛔ 관문(`check`)은 쓰지 않는다:
    바쁜 상자의 측정으로 회귀를 판정하면 헛붉음이 난다. 뮤테이션 자기 검사 전용이다."""
    if base is None:
        return "기준값 없음 — `srvperf.py baseline` 으로 이 상자의 기준값을 먼저 쓴다"
    if base.get("schema") != SCHEMA:
        return f"기준값 형식이 다르다({base.get('schema')} ≠ {SCHEMA})"
    be, ce = base["env"], cur["env"]
    if be.get("box") != ce.get("box"):
        return f"다른 상자의 기준값이다(box {be.get('box')} ≠ {ce.get('box')})"
    if be.get("python", "").rsplit(".", 1)[0] != ce.get("python", "").rsplit(".", 1)[0]:
        return f"파이썬 판이 다르다({be.get('python')} → {ce.get('python')})"
    if _comparable_params(base["params"]) != _comparable_params(cur["params"]):
        return "측정 인자가 다르다(quick/full · mb · reps) — 같은 모드의 기준값이 필요하다"
    return None if judge_under_load else load_skip_reason(base, cur)


def _gate_value(m):
    """관문이 비교하는 값 — 최선값(옛 리포트에 없으면 중앙값)."""
    return m.get("best", m["median"])


def merge_confirm(first: dict, second: dict) -> dict:
    """확인 재측정: 두 측정의 칸마다 **더 나은 최선값**을 쓴 리포트(second 가 바탕).
    진짜 회귀는 두 측정 다 느려 그대로 붉고, 한 번 튄 소음은 걷힌다."""
    out = json.loads(json.dumps(second))
    for k, m in out["metrics"].items():
        f = first["metrics"].get(k)
        if f is None:
            continue
        pick = max if m["better"] == "higher" else min
        m["best"] = pick(_gate_value(f), _gate_value(m))
        m["n"] = m.get("n", 0) + f.get("n", 0)
    out["confirmed"] = True
    return out


def compare(base, cur, tolerance: float = DEFAULT_TOLERANCE,
            judge_under_load: bool = False) -> dict:
    """기준값 대비 판정. verdict = pass | fail | skip. 속도 비(1 = 같음 · 작을수록 느려짐)를
    칸마다 내고, 1 − tolerance 아래면 그 칸이 붉다. `judge_under_load` 는 `skip_reason` 참조
    (뮤테이션 자기 검사 전용 — 관문은 기본값으로 부른다)."""
    reason = skip_reason(base, cur, judge_under_load)
    if reason:
        return {"verdict": "skip", "reason": reason, "rows": [], "tolerance": tolerance}
    rows = []
    for k, bm in base["metrics"].items():
        cm = cur["metrics"].get(k)
        if cm is None:
            rows.append({"metric": k, "base": _gate_value(bm), "cur": None, "ratio": None,
                         "ok": False, "note": "이번 측정에 없는 칸"})
            continue
        b, c = _gate_value(bm), _gate_value(cm)
        if bm["better"] == "higher":
            ratio = c / b if b else 0.0
        else:
            ratio = b / c if c else 0.0
        rows.append({"metric": k, "base": b, "cur": c, "unit": bm["unit"],
                     "ratio": round(ratio, 4), "ok": ratio >= 1.0 - tolerance})
    # 기준값보다 새로 생긴 칸(워크로드를 더했다 — 예: pytmux-925 의 feed.wide)은 붉히지 않되
    # **조용히 빼지도 않는다** — 관문 밖이라는 사실이 요약에 보여야 기준값을 다시 쓴다.
    for k in cur["metrics"]:
        if k not in base["metrics"]:
            rows.append({"metric": k, "base": None, "cur": _gate_value(cur["metrics"][k]),
                         "ratio": None, "ok": True,
                         "note": "기준값에 없는 칸 — 관문 밖(`baseline` 을 다시 쓰면 잰다)"})
    bad = [r for r in rows if not r["ok"]]
    return {"verdict": "fail" if bad else "pass", "reason": None, "rows": rows,
            "tolerance": tolerance, "worst": min((r["ratio"] for r in rows
                                                 if r["ratio"] is not None), default=None)}


def format_verdict(v: dict) -> str:
    if v["verdict"] == "skip":
        return f"srvperf check: SKIP — {v['reason']}"
    L = []
    for r in v["rows"]:
        mark = "ok " if r["ok"] else "RED"
        if r["ratio"] is None:
            L.append(f"  {mark} {r['metric']:28s} {r['note']}")
        else:
            L.append(f"  {mark} {r['metric']:28s} 기준 {r['base']:10.3f} → {r['cur']:10.3f} "
                     f"{r['unit']:9s} 속도비 {r['ratio']:.3f}")
    n_bad = sum(1 for r in v["rows"] if not r["ok"])
    head = ("PASS" if v["verdict"] == "pass" else "FAIL")
    L.append(f"srvperf check: {head} — {len(v['rows'])}칸 중 붉음 {n_bad} · 최저 속도비 "
             f"{v['worst']} · 문턱 {1 - v['tolerance']:.2f}"
             + (" · 확인 재측정 뒤" if v.get("confirmed") else ""))
    return "\n".join(L)


# ------------------------------------------------------------------ 격리
@contextmanager
def isolated_home(*, parent=None):
    """새 스크래치를 `PYTMUX_HOME` 으로 세우고, `ipc.default_state_dir()` 이 그 안인지
    **쓰기 전에** 확인한다(root CLAUDE.md ☠ pytmux-508). 이 하니스는 서버를 안 띄우지만
    import 하는 코드가 상태 디렉터리를 읽을 수 있으므로 라이브 홈을 아예 안 보게 한다."""
    saved = {k: os.environ.get(k) for k in ("PYTMUX_HOME", "PYTMUX_CONFIG")}
    scratch = tempfile.mkdtemp(prefix="pytmux-srvperf-", dir=parent)
    cfg = os.path.join(scratch, "config")
    open(cfg, "w").close()
    os.environ["PYTMUX_HOME"] = scratch
    os.environ["PYTMUX_CONFIG"] = cfg
    try:
        from pytmuxlib import ipc
        sd = os.path.realpath(ipc.default_state_dir())
        root = os.path.realpath(scratch)
        if os.path.commonpath([sd, root]) != root:
            raise SystemExit(f"격리 실패: 상태 디렉터리 {sd} 가 스크래치 {root} 밖이다 — 안 잰다")
        yield scratch
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(scratch, ignore_errors=True)


# ------------------------------------------------------------------ 자기 검사
def _fake_report(scale=1.0, box="b0x", mode="quick"):
    """비교기 검사용 합성 리포트. scale > 1 이면 그만큼 느린 측정."""
    return {"schema": SCHEMA, "mode": mode,
            "params": {**MODES[mode], "cols": COLS, "rows": ROWS, "feed_slice": 8192,
                       "render_every": RENDER_EVERY, "only": None},
            "env": {"box": box, "python": "3.13.6", "load1": None, "cpu_count": 8,
                    "calib_ms": 5.0},
            "metrics": {"feed.plain": {"unit": "MB/s", "better": "higher",
                                       "median": 10.0 / scale, "best": 10.0 / scale},
                        "render.plain": {"unit": "ms/frame", "better": "lower",
                                         "median": 3.0 * scale, "best": 3.0 * scale}}}


def selftest() -> list:
    """하니스 자기 검사. 실패 문장 목록(빈 목록 = 통과)."""
    import perf_workloads as wl
    errs = []
    for n in wl.STREAMS:
        a, b = wl.generate(n, 20000), wl.generate(n, 20000)
        if a != b:
            errs.append(f"{n}: 같은 인자인데 바이트가 다르다(결정적이지 않다)")
        if len(a) < 20000:
            errs.append(f"{n}: 목표 크기보다 작다({len(a)})")
    base = _fake_report()
    if compare(base, _fake_report())["verdict"] != "pass":
        errs.append("같은 값이 pass 가 아니다")
    if compare(base, _fake_report(1.10))["verdict"] != "pass":
        errs.append("10% 느려짐(문턱 안)이 pass 가 아니다")
    if compare(base, _fake_report(1.5))["verdict"] != "fail":
        errs.append("50% 느려짐이 fail 이 아니다")
    if compare(None, _fake_report())["verdict"] != "skip":
        errs.append("기준값 없음이 skip 이 아니다")
    if compare(base, _fake_report(box="other"))["verdict"] != "skip":
        errs.append("다른 상자 기준값이 skip 이 아니다")
    if compare(base, _fake_report(mode="full"))["verdict"] != "skip":
        errs.append("다른 모드 기준값이 skip 이 아니다")
    # 실측 뮤테이션 — 아주 작은 측정 두 번(주입 없음/×3). 비교기가 아니라 측정이 무는가.
    small = dict(mb=0.05, reps=1, echo=30, render_frames=2, only={"plain", "color-256"})
    clean = measure("quick", **small)
    slow = measure("quick", slowdown=3.0, **small)
    # 부하가 높아도 잰다 — 여기서 묻는 것은 「측정이 ×3 을 무는가」이지 관문의 SKIP 정책이 아니다.
    # 기본값으로 부르면 바쁜 상자에서 관문이 판정을 접고, 그 SKIP 이 「못 잡았다」로 읽힌다.
    v = compare(clean, slow, judge_under_load=True)
    if v["verdict"] != "fail":
        errs.append(f"×3 느려짐 주입을 관문이 못 잡았다: {format_verdict(v)}")
    from pytmuxlib.model import Pane
    if getattr(Pane.feed, "__name__", "") == "slow_feed":
        errs.append("느려짐 주입이 되돌려지지 않았다")
    return errs


# ------------------------------------------------------------------ 프로파일
def profile(name: str, mb: float = 1.0, top: int = 15) -> str:
    """cProfile 상위 + 제거 실험(SGR 적용·draw 를 무동작으로) — 둘을 **맞춰 본다**.
    cProfile 은 호출 수가 많은 함수를 부풀린다(문서 §1 의 6: 42% 로 본 `_on_csi` 를 바꿔도
    안 빨라졌다). 제거 실험은 동작이 바뀌어 ±수 % 오차가 있다. 한쪽만 믿지 않는다."""
    import cProfile
    import io
    import pstats
    import perf_workloads as wl
    from pytmuxlib import nativescreen
    data = wl.generate(name, int(mb * 1e6), COLS, ROWS)
    measure_feed(data[:65536])
    pr = cProfile.Profile()
    pane = _new_pane()
    pr.enable()
    for s in _slices(data):
        pane.feed(s)
    pr.disable()
    buf = io.StringIO()
    pstats.Stats(pr, stream=buf).sort_stats("tottime").print_stats(top)
    out = [f"== cProfile tottime 상위 {top} — {name} {len(data) / 1e6:.2f} MB", buf.getvalue()]

    def best(n=3):
        return min(measure_feed(data)[0] for _ in range(n))
    full = best()
    out.append(f"== 제거 실험(3회 최소) — 전체 {full * 1e3:.1f} ms")
    cls = nativescreen._NativeBase
    for attr in ("select_graphic_rendition", "draw"):
        orig = cls.__dict__.get(attr)
        if orig is None:
            out.append(f"  {attr}: 클래스에 없다 — 제거 실험 불가")
            continue
        setattr(cls, attr, lambda self, *a, **kw: None)
        try:
            t = best()
        finally:
            setattr(cls, attr, orig)
        out.append(f"  {attr:26s} 끄면 {t * 1e3:7.1f} ms → 몫 약 {(full - t) / full * 100:4.0f}%")
    return "\n".join(out)


# ------------------------------------------------------------------ main
def _stdout_utf8():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError, OSError):
        pass


#: `--e2e-small` 의 끝단 인자(스모크 · 수십 초).
E2E_SMALL = {"echo": 30, "plain_mb": 3, "color_mb": 2, "reps": 1, "fanout_mb": 1,
             "w6_mb": 4, "w6_echo": 20, "idle_s": 3}


def e2e_params(args):
    """끝단 인자 — `--e2e-small` 의 작은 값에 `--e2e-set 키=값` 을 덮는다(둘 다 없으면 None = 기본값).

    키는 `srvperf_e2e.DEFAULTS` 의 것만 받는다(모르는 키는 ValueError — 오타가 조용히 기본값으로
    재는 일이 없게). 쓰는 자리: 폭주가 타이핑보다 먼저 끝나는 빠른 서버에서 `w6_mb` 를 키운다 —
    기본 40 MB 는 수십 MB/s 를 내는 서버에서 1초도 못 가 «폭주 중» 표본이 0 이 된다(pytmux-1043)."""
    import srvperf_e2e
    out = dict(E2E_SMALL) if getattr(args, "e2e_small", False) else {}
    for item in getattr(args, "e2e_set", None) or ():
        key, sep, val = item.partition("=")
        if not sep or key not in srvperf_e2e.DEFAULTS:
            raise ValueError(f"--e2e-set {item!r}: 키=값 이어야 하고 키는 "
                             f"{sorted(srvperf_e2e.DEFAULTS)} 가운데 하나다")
        out[key] = type(srvperf_e2e.DEFAULTS[key])(float(val))
    return out or None


def e2e_failed(e2e) -> bool:
    """끝단 리포트가 실패인가 — 오류 · 정리 뒤 남은 pid · 남은 엔드포인트 파일."""
    return bool(e2e and (e2e.get("error") or e2e.get("cleanup_left_pids")
                         or e2e.get("leftover_endpoints")))


def run_e2e_only(args, prog) -> int:
    """`run --e2e-only` — 끝단만 잰다(pytmux-1043).

    프로세스 안 측정(`measure`)은 **파이썬 서버의** 핫패스라 서버 구현을 바꿔도 같은 값이 나온다 —
    두 서버를 번갈아 잴 때 회차마다 그것을 다시 도는 것은 시간만 쓴다. 상자의 «지금 속도» 는
    끝단 앞뒤로 보정 루프(`calib_ms`)와 부하(`load1`)를 재서 함께 싣는다: 두 서버의 표를 나란히
    놓을 때 「같은 부하였나」를 그 값으로 본다."""
    import srvperf_e2e
    rep = {"schema": SCHEMA, "mode": "e2e-only",
           "generated_utc": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime()),
           "env": collect_env()}
    rep["e2e"] = srvperf_e2e.run_e2e(e2e_params(args), log=prog or (lambda s: None))
    rep["env_after"] = {"load1": load_average(), "calib_ms": calibrate()}
    if args.json == "-":
        print(json.dumps(rep, ensure_ascii=False, indent=1))
    else:
        e = rep["env"]
        print(f"pytmux srvperf (e2e-only) — box {e['box']} · git {e['git']} · "
              f"calib {e['calib_ms']} → {rep['env_after']['calib_ms']} ms · "
              f"load1 {e['load1']} → {rep['env_after']['load1']}")
        print(srvperf_e2e.summarize_e2e(rep["e2e"]))
        if args.json:
            with open(args.json, "w", encoding="utf-8") as f:
                json.dump(rep, f, ensure_ascii=False, indent=1)
    return 1 if e2e_failed(rep["e2e"]) else 0


def main(argv=None) -> int:
    _stdout_utf8()
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("run", "baseline", "check"):
        sp = sub.add_parser(name)
        sp.add_argument("--quick", action="store_true", help="관문용 축소판(수 초)")
        sp.add_argument("--mb", type=float)
        sp.add_argument("--reps", type=int)
        sp.add_argument("--json", help="리포트 JSON 경로(`-` = 표준출력에 JSON 만)")
        if name in ("baseline", "check"):
            sp.add_argument("--baseline", help="기준값 파일(기본: 상자별 · 저장소 밖)")
        if name in ("run", "check"):
            sp.add_argument("--inject-slowdown", type=float, default=1.0,
                            help="Pane.feed/render 를 이 배수로 느리게(뮤테이션)")
        if name == "run":
            sp.add_argument("--e2e", action="store_true",
                            help="서버를 격리해 띄워 W1·W2·W4·W5·W6(b)·W7 끝단도 잰다(1~2분)")
            sp.add_argument("--e2e-small", action="store_true",
                            help="끝단을 작게(스모크 · 수십 초)")
            sp.add_argument("--e2e-only", action="store_true",
                            help="끝단만 잰다 — 프로세스 안 측정(파이썬 핫패스)을 건너뛴다. 서버 구현을 "
                                 "바꿔 가며(PYTMUX_SERVER_BIN) 나란히 잴 때 쓴다 · --e2e-small 과 함께 쓸 수 있다")
            sp.add_argument("--e2e-set", action="append", metavar="키=값",
                            help="끝단 인자 하나를 덮는다(여러 번 · 키는 srvperf_e2e.DEFAULTS — 예: w6_mb=400)")
        if name == "check":
            sp.add_argument("--tolerance", type=float, default=DEFAULT_TOLERANCE)
            sp.add_argument("--no-confirm", action="store_true",
                            help="붉어도 확인 재측정을 안 한다(한 번의 측정으로 판정)")
            sp.add_argument("--gate", action="store_true",
                            help="합본 게이트 모드 — 기준 상자에서만 판정(다른 상자는 측정 없이 SKIP)")
    cases = sub.add_parser("cases", help="선택형 서버 측정(pytmux-993)")
    cases.add_argument("names", nargs="*", help="조건 이름(모두 재려면 all)")
    cases.add_argument("--list", action="store_true", help="조건 목록")
    cases.add_argument("--small", action="store_true", help="작은 입력으로 실행 경로 확인")
    cases.add_argument("--reps", type=int, default=7)
    cases.add_argument("--json", help="리포트 경로(표준출력은 -)")
    compare_args = sub.add_parser("compare", help="선택형 서버·GUI 리포트의 뒤/앞 비")
    compare_args.add_argument("before")
    compare_args.add_argument("after")
    sub.add_parser("selftest")
    pp = sub.add_parser("profile")
    pp.add_argument("workload")
    pp.add_argument("--mb", type=float, default=1.0)
    args = ap.parse_args(argv)

    if args.cmd == "compare":
        from perf_report import compare_reports

        try:
            compare_reports(args.before, args.after)
        except (OSError, ValueError, KeyError) as exc:
            ap.error(str(exc))
        return 0
    if args.cmd == "cases":
        import asyncio
        from perf_report import print_report
        from srvperf_cases import CASES, measure_cases

        if args.list:
            for name, description in CASES.items():
                print(f"{name:<24} {description}")
            return 0
        names = list(CASES) if args.names == ["all"] else list(dict.fromkeys(args.names))
        if not names or any(name not in CASES for name in names) or args.reps < 1:
            cases.error("등록된 조건 이름(--list) 또는 all, 그리고 양수 반복 횟수가 필요하다")
        scratch = os.path.join(ROOT, "_scratch")
        os.makedirs(scratch, exist_ok=True)
        with isolated_home(parent=scratch):
            report = asyncio.run(measure_cases(names, reps=args.reps, small=args.small))
        print_report(report, args.json)
        return 0

    with isolated_home():
        if args.cmd == "selftest":
            t0 = time.perf_counter()
            errs = selftest()
            for e in errs:
                print("  ✗", e)
            print(f"srvperf selftest: {'FAIL' if errs else 'PASS'} — 실패 {len(errs)} · "
                  f"{time.perf_counter() - t0:.1f}s")
            return 1 if errs else 0
        if args.cmd == "profile":
            print(profile(args.workload, args.mb))
            return 0
        mode = "quick" if args.quick else "full"
        if args.cmd == "check":
            path = args.baseline or default_baseline_path(mode)
            pre = gate_preflight(read_baseline(path), box_id(), args.gate)
            if pre:
                print(f"기준값: {path}")
                print(format_verdict({"verdict": "skip", "reason": pre}))
                return 3
        quiet = args.json == "-"
        prog = None if quiet else (lambda s: print(f"  … {s}", flush=True))
        try:
            e2e_params(args)
        except ValueError as e:
            print(f"srvperf: {e}", file=sys.stderr)
            return 2
        if getattr(args, "e2e_only", False):
            return run_e2e_only(args, prog)
        rep = measure(mode, mb=args.mb, reps=args.reps,
                      slowdown=getattr(args, "inject_slowdown", 1.0), progress=prog)
        if (getattr(args, "e2e", False) or getattr(args, "e2e_small", False)
                or getattr(args, "e2e_set", None)):
            import srvperf_e2e
            rep["e2e"] = srvperf_e2e.run_e2e(e2e_params(args), log=prog or (lambda s: None))
        if args.json == "-":
            print(json.dumps(rep, ensure_ascii=False, indent=1))
        else:
            print(summarize(rep))
            if rep.get("e2e"):
                import srvperf_e2e
                print(srvperf_e2e.summarize_e2e(rep["e2e"]))
            if args.json:
                with open(args.json, "w", encoding="utf-8") as f:
                    json.dump(rep, f, ensure_ascii=False, indent=1)
        if args.cmd == "run":
            e2e = rep.get("e2e")
            if e2e and (e2e.get("error") or e2e.get("cleanup_left_pids")
                        or e2e.get("leftover_endpoints")):
                return 1
            return 0
        path = args.baseline or default_baseline_path(mode, rep["env"]["box"])
        if args.cmd == "baseline":
            write_baseline(rep, path)
            print(f"기준값 작성: {path}")
            return 0
        base = read_baseline(path)
        print(f"기준값: {path}")
        v = compare(base, rep, args.tolerance)
        if v["verdict"] == "fail" and not args.no_confirm:
            print(format_verdict(v))
            print("붉은 칸이 있다 — 확인 재측정 1회(두 측정의 최선값으로 다시 판정)", flush=True)
            again = measure(mode, mb=args.mb, reps=args.reps,
                            slowdown=args.inject_slowdown, progress=prog)
            v = compare(base, merge_confirm(rep, again), args.tolerance)
            v["confirmed"] = True
        print(format_verdict(v))
        return {"pass": 0, "fail": 1, "skip": 3}[v["verdict"]]


if __name__ == "__main__":
    raise SystemExit(main())
