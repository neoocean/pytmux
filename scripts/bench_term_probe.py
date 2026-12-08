#!/usr/bin/env python3
"""bench_terminals.py 가 각 터미널 **안에서** 돌리는 프로브 (표준 라이브러리만).

터미널이 큰 출력을 **먹는 속도**와 **질의 왕복**을 잰다. 터미널마다 같은 프로그램이 돈다.
동기점은 DSR(ESC[6n → ESC[row;colR): 터미널은 그 앞의 바이트를 다 파싱한 뒤에야 답하므로,
답이 오면 «앞선 출력을 다 소화했다»가 된다(그리기 완료까지는 아니다 — 보고서에 그렇게 적는다).

  probe.py drain <파일> <결과.json>   파일을 64KiB 씩 stdout 에 쓰고 DSR 로 동기 → 초·MB/s
  probe.py rtt   <N> <결과.json>      DSR 왕복 N 번(10ms 간격) → ms 분위수
"""
import json
import os
import select
import sys
import termios
import time
import tty


def _read_reply(fd, timeout):
    """`ESC [ ... R` 이 올 때까지 읽는다. 못 받으면 False."""
    end = time.perf_counter() + timeout
    buf = b""
    while time.perf_counter() < end:
        r, _, _ = select.select([fd], [], [], max(0.0, end - time.perf_counter()))
        if r:
            buf += os.read(fd, 256)
            if buf.endswith(b"R"):
                return True
    return False


def _pct(xs, p):
    s = sorted(xs)
    return s[min(len(s) - 1, int(round(p / 100 * (len(s) - 1))))]


def main():
    mode, a, out = sys.argv[1], sys.argv[2], sys.argv[3]
    fd = sys.stdin.fileno()
    saved = termios.tcgetattr(fd)
    res = {"mode": mode, "term_env": os.environ.get("TERM_PROGRAM", ""),
           "cols_rows": list(os.get_terminal_size(1))}
    try:
        tty.setraw(fd)
        if mode == "drain":
            size = os.path.getsize(a)
            t0 = time.perf_counter()
            with open(a, "rb") as f:
                while True:
                    b = f.read(65536)
                    if not b:
                        break
                    os.write(1, b)
            t_write = time.perf_counter() - t0
            os.write(1, b"\x1b[6n")
            ok = _read_reply(fd, 300)
            t_sync = time.perf_counter() - t0
            res.update(bytes=size, write_s=round(t_write, 3), sync_s=round(t_sync, 3),
                       sync_ok=ok, mb_s=round(size / 1e6 / t_sync, 2))
        else:
            n = int(a)
            ms = []
            for _ in range(n):
                t = time.perf_counter()
                os.write(1, b"\x1b[6n")
                if not _read_reply(fd, 5):
                    break
                ms.append((time.perf_counter() - t) * 1000)
                time.sleep(0.01)
            res.update(n=len(ms), p50=round(_pct(ms, 50), 3) if ms else None,
                       p95=round(_pct(ms, 95), 3) if ms else None,
                       max=round(max(ms), 3) if ms else None,
                       mean=round(sum(ms) / len(ms), 3) if ms else None)
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, saved)
        with open(out, "w") as f:
            json.dump(res, f)


if __name__ == "__main__":
    main()
