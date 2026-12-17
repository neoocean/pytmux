"""GUI 200×50 헤드리스 프레임 측정(pytmux-993). 저장소 루트에서 실행한다.

  python client/scripts/frame_bench.py --list
  python client/scripts/frame_bench.py claude-line ko-line --json _scratch/after_gui.json
  python client/scripts/frame_bench.py all --reps 7 --json _scratch/before_gui.json
  python scripts/srvperf.py compare _scratch/before_gui.json _scratch/after_gui.json

release의 무시된 시험을 정확한 이름으로 골라 실행한다. 한 회 예열 4프레임 뒤
8프레임 평균을 낸다. 화면 적용·렌더 트리·Scene과 와이어 디코드를 잰다.
시험 글꼴을 쓰며 실제 글꼴 셰이핑, 창, GPU, 서버 연결은 쓰지 않는다.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "scripts" / "poc"), str(ROOT)]

from perf_report import print_report
from perf_workloads import CLAUDE_FIXTURES, _color_line, digest
from srvperf import REFERENCE_BOXES, _stdout_utf8, _summ, box_id

CASES = {
    "claude-line": ("claude", 1, True, "16s"),
    "ko-line": ("ko", 1, True, "1125"),
    "color-full": ("color", 1, False, "1100"),
    "plain-full": ("plain", 1, False, "1100"),
    "claude-quad": ("claude", 4, True, "16s"),
}
COLS, ROWS = 200, 50


def screen(work, geo, variant):
    from pytmuxlib.model import Pane

    cols, rows = geo["w"], geo["h"]
    pid = geo["id"]
    pane = Pane(pid=-1, fd=-1, cols=cols, rows=rows)
    lines = []
    if work == "claude":
        lines = (CLAUDE_FIXTURES / "busy.txt").read_text(encoding="utf-8").splitlines()
        if variant == 2:
            lines = [s.replace("✻", "✽").replace("15s", "16s") for s in lines]
    else:
        for y in range(rows):
            changed = variant == 1 or (variant == 2 and y == rows // 2)
            i = pid * 100 + y + 1000 * changed
            if work == "plain":
                line = f"{i:7d}  " + "x" * 71
            elif work == "color":
                line = _color_line(i, "256").rstrip("\r\n")
            else:
                text = "한국어화면출력빌드결과검증중이에요" if changed else "한글화면출력빌드결과검증중입니다"
                line = f"{i:04d} " + (text * 10)[:(cols - 6) // 2]
            lines.append(line)
    pane.feed(("\r\n".join(lines) + "\x1b[2;3H").encode())
    rows_data, cursor = pane.render(pid == 1)
    return {"t": "screen", "pane": pid, "rows": rows_data, "cursor": cursor,
            "wrap": pane._last_wrap or [], "top": 0}


def layout_for(count):
    if count == 1:
        panes = [{"id": 1, "x": 0, "y": 0, "w": COLS, "h": ROWS}]
        dividers = []
    else:
        panes = []
        for i in range(count):
            x, y = 99 * (i % 2), 24 * (i // 2)
            w, h = 100 + i % 2, 25 + i // 2
            panes.append({"id": i + 1, "x": x + 1, "y": y + 1, "w": w - 2, "h": h - 2,
                          "box": [x, y, w, h]})
        dividers = [
            {"split_id": 5, "orient": "lr", "x": 99, "y": 0, "w": 1, "h": 50},
            {"split_id": 6, "orient": "tb", "x": 0, "y": 24, "w": 100, "h": 1},
            {"split_id": 7, "orient": "tb", "x": 100, "y": 24, "w": 100, "h": 1},
        ]
    for pane in panes:
        pane.update(title=f"sh-{pane['id']}", active=pane["id"] == 1)
    return {"t": "layout", "cols": COLS, "rows": ROWS, "active": 1, "panes": panes,
            "dividers": dividers}


def delta(old, new):
    changed = [[y, row] for y, row in enumerate(new["rows"]) if row != old["rows"][y]]
    if len(changed) != 1:
        raise ValueError(f"한 행 변경 입력에 {len(changed)}행이 바뀌었다")
    return {**new, "t": "screen-delta", "rows": changed}


def write_case(name, dest, frames):
    from pytmuxlib.protocol import frame_msg

    work, count, one_line, marker = CASES[name]
    layout = layout_for(count)
    panes = layout["panes"]
    status = {"t": "status", "windows": [
        {"index": i, "name": tab, "active": i == 0}
        for i, tab in enumerate(("dev", "shell", "docs"))
    ]}
    before = [screen(work, pane, 0) for pane in panes]
    after = [screen(work, pane, 2 if one_line else 1)
             for pane in (panes[:1] if one_line else panes)]
    a, b = before, after
    if one_line:
        a, b = [delta(after[0], before[0])], [delta(before[0], after[0])]
    dest.mkdir()
    data = {}
    for filename, pack in (("init", [layout, status, *before]), ("a", a), ("b", b)):
        data[filename] = b"".join(map(frame_msg, pack))
        (dest / filename).write_bytes(data[filename])
    (dest / "marker").write_text(marker, encoding="utf-8")
    return {"cols": COLS, "rows": ROWS, "panes": count, "delta": one_line,
            "sha": digest(b"".join(data.values())), "frames_per_rep": frames,
            "font": "warpui-test"}


def measure(names, reps, frames):
    scratch = ROOT / "_scratch"
    scratch.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="frame-bench-", dir=scratch) as tmp:
        directory = Path(tmp)
        # 구성과 소켓에서 사용자의 상태를 읽지 않게 한다.
        config = directory / "empty.conf"
        config.touch()
        env = {**os.environ, "PYTMUX_CONFIG": str(config), "PYTMUX_HOME": tmp,
               "PYTHON": sys.executable, "PYTHONDONTWRITEBYTECODE": "1",
               "CARGO_TARGET_DIR": str(ROOT / "_target"), "TEMP": tmp, "TMP": tmp,
               "TMPDIR": tmp, "CARGO_INCREMENTAL": "0", "PYTMUX_FRAME_BENCH_INPUT": tmp,
               "PYTMUX_FRAME_BENCH_CASES": ",".join(names), "PYTMUX_FRAME_BENCH_REPS": str(reps),
               "PYTMUX_FRAME_BENCH_FRAMES": str(frames)}
        workloads = {n: write_case(n, directory / n, frames) for n in names}
        cargo = shutil.which("cargo") or str(Path.home() / ".cargo" / "bin" / "cargo")
        command = [cargo, "test", "--offline", "--locked", "--release", "-p", "gui",
                   "--bin", "pytmux-gui", "frame_bench::frame_bench", "--", "--exact",
                   "--ignored", "--nocapture", "--test-threads=1"]
        run = subprocess.run(command, cwd=ROOT / "client", env=env, stdout=subprocess.PIPE,
                             encoding="utf-8", errors="replace")
    if run.returncode:
        raise RuntimeError(run.stdout.strip())
    raw = {n: [] for n in names}
    for line in run.stdout.splitlines():
        if line.startswith("test result:"):
            print(line, file=sys.stderr)
        _, separator, value = line.partition("FRAME_BENCH ")
        if separator:
            name, payload = value.split(" ", 1)
            raw[name].append(json.loads(payload))
    metrics = {}
    for name, samples in raw.items():
        if len(samples) != reps:
            raise RuntimeError(f"{name}: {reps}회 중 {len(samples)}회 결과를 받았다")
        for key in samples[0]:
            values = [s[key] for s in samples]
            if None not in values:
                metrics[f"{name}.{key}"] = {
                    "unit": "cycles/frame" if key == "thread_cycles" else "ms/frame",
                    "better": "lower", "case": name, **_summ(values, "lower"), "samples": values,
                }
    box = box_id()
    return {"schema": "pytmux-gui-frame/1", "reps": reps,
            "env": {"box": box, "reference_box": box in REFERENCE_BOXES,
                    "os": platform.platform(), "profile": "release"},
            "metrics": metrics, "workloads": workloads, "unmeasured": {}}


def main():
    _stdout_utf8()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("names", nargs="*")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--reps", type=int, default=7)
    ap.add_argument("--frames", type=int, default=8)
    ap.add_argument("--json")
    args = ap.parse_args()
    if args.list:
        print("\n".join(CASES))
        return
    names = list(CASES) if args.names == ["all"] else list(dict.fromkeys(args.names))
    if not names or any(name not in CASES for name in names) or min(args.reps, args.frames) < 1:
        ap.error("등록된 조건 이름(--list) 또는 all, 그리고 양수 반복·프레임 수가 필요하다")
    try:
        print_report(measure(names, args.reps, args.frames), args.json)
    except (OSError, RuntimeError, ValueError) as exc:
        ap.error(str(exc))


if __name__ == "__main__":
    main()
