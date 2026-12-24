#!/usr/bin/env python3
"""ConPTY 상한 — 서버 없이 ConPTY 만 지나는 출력 처리량(pytmux-1043 · Windows 전용).

문서 `pytmux/server-speed-ceiling-python-vs-rust-2026-12-22` §2.3 의 방법이다(그때의 스크립트는
세션 스크래치에만 있었다 — 다시 잴 수 있게 여기 둔다). 실제 ConPTY 에 자식 프로세스가 N MB 를
쓰고, 읽는 쪽은 **해석 없이 버린다**. 서버는 안 띄운다. 쓰는 쪽·읽는 쪽 모두 파이썬 · 200x50.
처리량 = 자식이 쓴 바이트 / (읽는 쪽이 시작 표식을 본 때 ~ 끝 표식을 본 때). 워크로드는
끝단 벤치와 같은 `perf_workloads` 의 바이트다. 리포트의 `read_bytes` 는 읽는 쪽이 받은 바이트 —
쓴 바이트와 같으면 그 ConPTY 는 출력을 그대로 넘긴 것이다(다시 그려 줄이지 않았다).

    python scripts/poc/conpty_ceiling.py [--mb 30] [--reps 3] [--chunk 8192] [--json out.json]

⚠ 쓰는 쪽이 파이썬이라 실제 상한은 이 값 **이상**이다. ConPTY 는 정본 서버와 같은 규칙으로 고른다
(`pytmuxlib/conpty.py` — pywinpty 번들이 있으면 그것). 서버를 안 띄우므로 상태 디렉터리에 쓰지 않는다.
"""
import argparse
import json
import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

CHILD = r'''
import sys, time
data = open(sys.argv[1], "rb").read()
out = sys.stdout.buffer
out.write(b"\r\nPBB" + b"START\r\n"); out.flush()
t0 = time.perf_counter()
mv = memoryview(data)
for i in range(0, len(mv), 65536):
    out.write(mv[i:i + 65536])
out.flush()
dt = time.perf_counter() - t0
out.write(b"\r\nPBB" + b"DONE\r\n"); out.flush()
open(sys.argv[2], "w").write(repr(dt))
'''

STREAMS = [("평문", "plain"), ("256색", "color-256"), ("트루컬러", "color-truecolor"),
           ("Claude 화면 합성본", "claude_busy")]


def one(conpty, data_path, nbytes, tmp, chunk=8192):
    wt = os.path.join(tmp, "wt.txt")
    if os.path.exists(wt):
        os.remove(wt)
    cp = conpty._ConPty(200, 50)
    try:
        cp.spawn([sys.executable, os.path.join(tmp, "child.py"), data_path, wt])
        tail = b""
        t_start = t_done = None
        got = 0
        deadline = time.monotonic() + 300
        while time.monotonic() < deadline:
            chunk_ = cp.read(chunk)
            if not chunk_:
                if not cp.is_alive():
                    break
                continue
            now = time.perf_counter()
            buf = tail + chunk_
            if t_start is None and b"PBBSTART" in buf:
                t_start = now
            if t_start is not None:
                got += len(chunk_)
                if b"PBBDONE" in buf:
                    t_done = now
                    break
            tail = buf[-16:]
        cp.wait(5000)
        write_s = None
        try:
            write_s = float(open(wt).read())
        except (OSError, ValueError):
            pass
        if t_start is None or t_done is None:
            return {"error": "표식을 못 봤다", "start": t_start is not None, "read_bytes": got}
        dt = t_done - t_start
        return {"mb_s": round(nbytes / 1e6 / dt, 1), "read_s": round(dt, 3),
                "write_s": round(write_s, 3) if write_s else None,
                "write_mb_s": round(nbytes / 1e6 / write_s, 1) if write_s else None,
                "read_bytes": got}
    finally:
        try:
            cp.terminate()
        except Exception:
            pass
        cp.close()


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("--mb", type=float, default=30)
    ap.add_argument("--reps", type=int, default=3)
    ap.add_argument("--chunk", type=int, default=8192)
    ap.add_argument("--json")
    a = ap.parse_args()
    if os.name != "nt":
        print("conpty_ceiling: SKIP — Windows 전용(ConPTY)")
        return 3
    import perf_workloads as wl
    from pytmuxlib import conpty
    if not conpty.conpty_supported():
        print("conpty_ceiling: SKIP — 이 Windows 는 ConPTY 를 지원하지 않는다")
        return 3
    tmp = tempfile.mkdtemp(prefix="pbb-conpty-")
    with open(os.path.join(tmp, "child.py"), "w", encoding="utf-8") as f:
        f.write(CHILD)
    rep = {"mb": a.mb, "reps": a.reps, "read_chunk": a.chunk, "size": "200x50",
           "python": sys.version.split()[0], "utc": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime()),
           "results": {}}
    try:
        for label, name in STREAMS:
            data = wl.generate(name, int(a.mb * 1e6), 200, 50)
            path = os.path.join(tmp, name + ".bin")
            with open(path, "wb") as f:
                f.write(data)
            runs = [one(conpty, path, len(data), tmp, a.chunk) for _ in range(a.reps)]
            rep["results"][name] = {"label": label, "bytes": len(data), "runs": runs}
            vals = sorted(r["mb_s"] for r in runs if "mb_s" in r)
            print(f"{label:20s} {' · '.join(str(v) for v in vals)} MB/s"
                  + (f"   (쓰는 쪽 기준 {' · '.join(str(r.get('write_mb_s')) for r in runs)})")
                  + ("" if len(vals) == len(runs) else f"   ⚠ 실패 {[r for r in runs if 'error' in r]}"),
                  flush=True)
            os.remove(path)
    finally:
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)
    if a.json:
        with open(a.json, "w", encoding="utf-8") as f:
            json.dump(rep, f, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    sys.exit(main() or 0)
