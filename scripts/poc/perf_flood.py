#!/usr/bin/env python3
"""끝단 벤치(`scripts/srvperf_e2e.py`)가 패널 **안에서** 돌리는 출력 폭주 자식(pytmux-897).

  perf_flood.py <워크로드> <MB> <결과.json> [표식 꼬리]

`perf_workloads` 의 같은 바이트(64 KiB 블록 반복)를 표준출력에 쓴다. 앞뒤에 표식
`FLOODBEGIN<꼬리>`·`FLOODEND<꼬리>` 를 찍고(꼬리 = 회차마다 다른 값 — 화면에 남은 지난
회차의 표식을 이번 끝으로 오독하지 않게), 쓴 바이트 수와 시작 벽시계를 결과 파일에 남긴다 —
끝단 MB/s = 바이트 / (서버 프레임에 FLOODEND 가 보인 시각 − 시작 시각).
"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import perf_workloads as wl  # noqa: E402

name, mb, res_path = sys.argv[1], float(sys.argv[2]), sys.argv[3]
tag = (sys.argv[4] if len(sys.argv) > 4 else "").encode()
block = wl.generate(name, 65536)
reps = max(1, int(mb * 1e6 / len(block)))
out = sys.stdout.buffer
out.write(b"\x1b[0m\r\nFLOODBEGIN" + tag + b"\r\n")
out.flush()
time.sleep(0.4)
w0 = time.time()
t0 = time.perf_counter()
for _ in range(reps):
    out.write(block)
out.flush()
t1 = time.perf_counter()
out.write(b"\x1b[0m\r\nFLOODEND" + tag + b"\r\n")
out.flush()
with open(res_path, "w", encoding="utf-8") as f:
    json.dump({"bytes": reps * len(block), "write_s": t1 - t0, "wall0": w0}, f)
