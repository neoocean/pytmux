#!/usr/bin/env python3
"""스크롤백 메모리 측정(pytmux-894 · 첫 단계 — 측정과 목표).

패널 스크롤백이 행 수 · 입력 종류 · 패널 수에 따라 메모리를 얼마나 쥐는지 잰다. 압축 안을
고르기 **전의** 바탕값이고, 안을 고른 뒤에는 같은 명령으로 수정 전·후를 나란히 잰다.

재는 것(칸마다 **새 자식 프로세스** 하나 — 앞 칸의 할당기 잔여가 다음 칸에 안 섞인다):
  rss      서버와 같은 `model.Pane(-1, -1, …)` 을 만들고 바이트를 먹인 뒤 RSS 증가분
           (Windows = 작업 집합 · private bytes 도 함께, POSIX = VmRSS / ps rss).
  walk     스크롤백 행을 `sys.getsizeof` 로 걷는다 — 행 dict + 셀 `Char`(id 로 중복 제거:
           ASCII 셀은 펜별 캐시가 나눠 쥐어 한 번만 센다) + 글자열. 할당기가 OS 에 안
           돌려준 메모리와 무관한 «객체가 실제로 쥔 바이트».
  trace    (`--trace`) 같은 칸을 tracemalloc 으로 한 번 더 — 피드 동안 할당돼 남은 바이트.
  clear    스크롤백을 비운 뒤 RSS — pymalloc 이 OS 에 얼마나 돌려주나(압축 안의 실효 판단용).
  export   세션 유지 재시작이 내보내는 것: `Pane._export_history()` 시간·JSON 크기와
           `Pane.export_state()` 전체(JSON) 크기·시간, `import_state()` 복원 시간.
  server   (`--server`) 격리한 실서버(PYTMUX_HOME=스크래치)에 패널을 열고 셸에서 같은 줄을
           찍게 한 뒤 **내가 띄운 pid** 의 RSS 를 읽는다.

입력 종류(전부 80열 패널에 78칸짜리 줄 — 줄바꿈 없이 한 줄 = 스크롤백 한 행):
  plain    인쇄 가능 ASCII(빠른 길 `_draw_ascii` · 셀 캐시 공유)
  sgr      빌드 로그 꼴 · 256색 SGR 이 줄마다 8번쯤(펜이 줄마다 바뀐다)
  dense    글자마다 256색 SGR(lolcat 류 최악)
  wide     한글 35자(넓은 글자 · 글자당 길 `_draw_chars` — 셀을 칸마다 새로 만든다)
  source   이 저장소 `pytmuxlib/*.py` 의 실제 줄(코드 + 한글 주석 · 빈 줄 포함) — 실제 글의
           압축률을 보려고 둔다(합성 줄은 되풀이가 많아 zlib 비율이 부푼다)

  estimate (`--estimate`) 같은 스크롤백을 안 ①(글자열 + 스타일 런)·안 ②(256행 블록 zlib)로
           담으면 행당 몇 바이트인가 · 한 화면/한 블록을 되살리는 시간(안을 고르는 근거).

사용:
  python scripts/poc/scrollback_memory.py                # 0/1만/10만 행 × 5종 × 패널 1·8 · 반복 3
  python scripts/poc/scrollback_memory.py --estimate --no-inproc   # 안 ①·② 추정만(10만 행)
  python scripts/poc/scrollback_memory.py --quick        # 0/1천/1만 행 · 반복 1(스모크)
  python scripts/poc/scrollback_memory.py --rows 0 20000 --kinds plain wide --panes 1
  python scripts/poc/scrollback_memory.py --trace        # tracemalloc 칸을 더한다(느리다)
  python scripts/poc/scrollback_memory.py --server       # 격리 실서버 RSS 를 더한다
  python scripts/poc/scrollback_memory.py --json out.json

⚠ 칸 하나가 `--max-mb`(기본 3000) 를 넘을 것으로 추정되면(같은 종류의 앞 칸 행당 바이트로)
  재지 않고 «추정치»로 적는다 — 8 패널 × 10만 행 × 한글은 수 GB 라 공유 머신을 흔든다.
⛔ `--server` 는 PYTMUX_HOME 을 스크래치로 세우고 `ipc.default_state_dir()` 이 그 안인지
  확인한 뒤에만 띄운다(pytmux-508). 정리는 kill-server(스크래치 홈) → 남으면 **pid 로만**.
"""
from __future__ import annotations

import argparse
import asyncio
import gc
import json
import os
import platform
import statistics
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

COLS, ROWS = 80, 24
KINDS = ("plain", "sgr", "dense", "wide", "source")
LIMIT = 100_000          # protocol.HISTORY_MAX — 10만 행을 다 담는다
ENTER, NL = chr(13), chr(10)
CHUNK_LINES = 500        # 피드 한 번에 먹이는 줄 수(생성 시간은 피드 시간에서 뺀다)

_WORDS = ("alpha", "beta", "gamma", "delta", "kernel", "module", "render", "buffer",
          "socket", "thread", "cursor", "scroll")
_HANGUL = "가나다라마바사아자차카타파하거너더러머버서어저처커터퍼허고노도로모보소오조초"


# ─────────────────────────────────────────────────────────── 입력 생성(결정적)
def line(kind: str, i: int) -> str:
    """i 번째 줄(줄 끝 CRLF 포함). 보이는 폭은 언제나 78칸."""
    head = f"{i:7d} "                                   # 8칸
    if kind == "plain":
        body, k = [], i
        while sum(map(len, body)) + len(body) < 70:
            body.append(_WORDS[k % len(_WORDS)])
            k += 7
        return head + " ".join(body)[:70].ljust(70) + "\r\n"
    if kind == "sgr":
        # 8 구간 × (SGR + 8칸 글자 + 리셋) ≈ 빌드 로그(perf_workloads.color-256 과 같은 꼴)
        parts = []
        for k in range(7):
            c = 16 + (i * 7 + k * 31) % 216
            bold = "1;" if k == 3 else ""
            parts.append(f"\x1b[{bold}38;5;{c}m{_WORDS[(i + k) % len(_WORDS)][:9].ljust(9)}"
                         f"\x1b[0m ")
        return head + "".join(parts) + "\r\n"           # 8 + 7×10 = 78칸
    if kind == "dense":
        return (head + "".join(f"\x1b[38;5;{16 + (i + k) % 216}m{chr(65 + (i + k) % 26)}"
                               for k in range(70)) + "\x1b[0m\r\n")
    if kind == "wide":
        n = len(_HANGUL)
        return head + "".join(_HANGUL[(i + k) % n] for k in range(35)) + "\r\n"
    if kind == "source":
        src = _source_lines()
        return src[i % len(src)] + "\r\n"
    raise ValueError(kind)


_SRC: list = []


def _source_lines() -> list:
    """`source` 종류 — 이 저장소 `pytmuxlib/*.py` 의 실제 줄(코드 + 한글 주석)을 78칸에서
    자른다. 합성 줄은 되풀이가 많아 zlib 비율을 부풀리므로 «실제 글»의 압축률을 보려고 둔다.
    정렬된 파일 순서라 같은 트리면 같은 바이트다(트리가 바뀌면 값도 조금 바뀐다)."""
    if _SRC:
        return _SRC
    from pytmuxlib.vtconst import wcwidth
    d = os.path.join(ROOT, "pytmuxlib")
    for name in sorted(os.listdir(d)):
        if not name.endswith(".py"):
            continue
        with open(os.path.join(d, name), encoding="utf-8", errors="replace") as f:
            for raw in f:
                s = raw.rstrip("\r\n").expandtabs(4)
                out, w = [], 0
                for c in s:
                    cw = wcwidth(c)
                    if cw < 0 or not c.isprintable():
                        c, cw = "?", 1
                    if w + cw > 78:
                        break
                    out.append(c)
                    w += cw
                _SRC.append("".join(out))
    return _SRC


def chunks(kind: str, nlines: int, start: int = 0):
    for a in range(start, start + nlines, CHUNK_LINES):
        b = min(start + nlines, a + CHUNK_LINES)
        yield "".join(line(kind, i) for i in range(a, b)).encode("utf-8")


# ─────────────────────────────────────────────────────────── RSS(pid 로만)
def rss_of(pid: int | None = None) -> dict:
    """pid(None = 자신)의 상주 메모리. Windows: 작업 집합·피크·private bytes."""
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        class PMC(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                        ("PeakWorkingSetSize", ctypes.c_size_t),
                        ("WorkingSetSize", ctypes.c_size_t),
                        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                        ("PagefileUsage", ctypes.c_size_t),
                        ("PeakPagefileUsage", ctypes.c_size_t),
                        ("PrivateUsage", ctypes.c_size_t)]
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        psapi = ctypes.WinDLL("psapi", use_last_error=True)
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.c_void_p,
                                               wintypes.DWORD]
        own = pid is None
        h = k32.GetCurrentProcess() if own else k32.OpenProcess(0x1000 | 0x0010, False, pid)
        if not h:
            return {}
        try:
            pmc = PMC()
            pmc.cb = ctypes.sizeof(PMC)
            if not psapi.GetProcessMemoryInfo(h, ctypes.byref(pmc), pmc.cb):
                return {}
            return {"rss": pmc.WorkingSetSize, "peak": pmc.PeakWorkingSetSize,
                    "private": pmc.PrivateUsage}
        finally:
            if not own:
                k32.CloseHandle(h)
    p = "self" if pid is None else str(pid)
    try:
        with open(f"/proc/{p}/status") as f:
            kv = dict(ln.split(":", 1) for ln in f if ":" in ln)
        return {"rss": int(kv["VmRSS"].split()[0]) * 1024,
                "peak": int(kv.get("VmHWM", "0 kB").split()[0]) * 1024}
    except (OSError, KeyError, ValueError):
        out = subprocess.run(["ps", "-o", "rss=", "-p", str(pid or os.getpid())],
                             capture_output=True, text=True).stdout.strip()
        return {"rss": int(out) * 1024} if out else {}


# ─────────────────────────────────────────────────────────── 객체 걷기
def _walk_packed(hist) -> dict:
    """압축 행(`PackedRow` · pytmux-894 ①)이 쥔 바이트 — 행 객체 · 글자열 · 런 · 예외 칸 ·
    펜(행들이 나눠 쥐어 id 로 한 번만 센다)."""
    seen = set()
    rows_b = str_b = pen_b = 0
    npen = 0
    for row in hist:
        rows_b += sys.getsizeof(row)
        str_b += sys.getsizeof(row.text)
        if row.runs is not None:
            str_b += sys.getsizeof(row.runs) + sys.getsizeof(row.pens)
            pens = row.pens
        else:
            pens = (row.pens,) if row.pens is not None else ()
        if row.ext is not None:
            str_b += sys.getsizeof(row.ext) + sum(sys.getsizeof(v) for v in row.ext.values())
        for pen in pens + (row.default,):
            if id(pen) not in seen:
                seen.add(id(pen))
                npen += 1
                pen_b += sys.getsizeof(pen)
    deque_b = sys.getsizeof(hist)
    total = rows_b + str_b + pen_b + deque_b
    n = max(1, len(hist))
    return {"rows": len(hist), "cells": sum(len(r) for r in hist), "char_objs": npen,
            "row_dict_B": rows_b, "char_B": pen_b, "str_B": str_b, "deque_B": deque_b,
            "total_B": total, "B_per_row": total / n,
            "objs_per_row": (2 * len(hist) + npen) / n, "packed": True}


def walk(hist) -> dict:
    """스크롤백 행들이 쥔 객체 바이트(중복 제거). 행 dict · 인스턴스 dict · 셀 · 글자열."""
    if hist and type(hist[0]).__name__ == "PackedRow":
        return _walk_packed(hist)
    seen = set()
    rows_b = cells_b = str_b = 0
    ncell = nchar_obj = 0
    for row in hist:
        rows_b += sys.getsizeof(row)
        d = getattr(row, "__dict__", None)
        if d:
            rows_b += sys.getsizeof(d)
        for ch in row.values():
            ncell += 1
            if id(ch) in seen:
                continue
            seen.add(id(ch))
            nchar_obj += 1
            cells_b += sys.getsizeof(ch)
            for v in ch:
                if isinstance(v, str) and id(v) not in seen:
                    seen.add(id(v))
                    str_b += sys.getsizeof(v)
    deque_b = sys.getsizeof(hist)
    total = rows_b + cells_b + str_b + deque_b
    n = max(1, len(hist))
    return {"rows": len(hist), "cells": ncell, "char_objs": nchar_obj,
            "row_dict_B": rows_b, "char_B": cells_b, "str_B": str_b, "deque_B": deque_b,
            "total_B": total, "B_per_row": total / n,
            "objs_per_row": (len(hist) + nchar_obj) / n}


# ─────────────────────────────────────────────────────────── 자식: 칸 하나
def estimate(pane, block: int = 256) -> dict:
    """같은 스크롤백을 안 ①(글자열 + 스타일 런)·안 ②(블록 zlib)로 담으면 몇 바이트인가 —
    구현이 아니라 **크기와 읽기 비용의 추정**이다(안을 고르는 근거용).

    ① 행 = (text, runs) — text 는 칸 글자를 이은 str(넓은 글자의 뒤칸 "" 는 빠진다),
       runs 는 펜이 바뀌는 자리의 (열, 펜) 튜플. 펜(`Char` 에서 data 를 뺀 값)은 한 벌만
       쥐고 나눈다. 읽기 = 한 화면(24행)을 셀 dict 로 되살리는 시간.
    ② 행 `block` 개를 `_serialize_line`(SGR 포함 · 재시작 내보내기와 같은 꼴)으로 이어
       zlib 으로 압축. 읽기 = 블록 하나를 풀고 그 글을 새 패널에 먹여 셀로 되살리는 시간."""
    import zlib
    from pytmuxlib.model import Pane
    from pytmuxlib.nativescreen import StaticDefaultDict, _wcwidth
    hist = list(pane._main.history.top)
    cols = pane._main.columns
    if not hist:
        return {}
    pens: dict = {}
    packed = []
    size1 = 0
    t = time.perf_counter()
    for row in hist:
        chars, runs, prev = [], [], None
        for x in sorted(row):
            ch = row[x]
            if ch.data == "" and x:              # 넓은 글자 뒤칸 — 되살릴 때 다시 끼운다
                continue
            pen = ch._replace(data="")
            pen = pens.setdefault(pen, pen)
            if pen is not prev:
                runs.append((x, pen))
                prev = pen
            chars.append(ch.data)
        text, runs = "".join(chars), tuple(runs)
        rec = (text, runs)
        packed.append(rec)
        size1 += (sys.getsizeof(rec) + sys.getsizeof(text) + sys.getsizeof(runs)
                  + sum(sys.getsizeof(r) for r in runs))
    pack_s = time.perf_counter() - t
    size1 += sum(sys.getsizeof(p) for p in pens) + sys.getsizeof(packed)
    # 되살리기(한 화면 = 24행): text 를 칸으로 펼친다(넓은 글자는 뒤칸 "" 를 다시 끼운다)
    default = pane._main.default_char
    sample = packed[-24 * 40:]
    t = time.perf_counter()
    for text, runs in sample:
        line = StaticDefaultDict(default)
        ri, pen, x = 0, runs[0][1] if runs else default, 0
        for c in text:
            while ri < len(runs) and runs[ri][0] <= x:
                pen = runs[ri][1]
                ri += 1
            line[x] = pen._replace(data=c)
            x += 1
            if _wcwidth(c) == 2:
                line[x] = pen._replace(data="")
                x += 1
    unpack_page_ms = (time.perf_counter() - t) / max(1, len(sample)) * 24 * 1000
    out = {"opt1_B_per_row": size1 / len(hist), "opt1_pens": len(pens),
           "opt1_pack_s": pack_s, "opt1_unpack_page_ms": unpack_page_ms}
    for level in (1, 6):
        comp = 0
        ct = dt = ft = 0.0
        nblk = 0
        for a in range(0, len(hist), block):
            blob = "\n".join(pane._serialize_line(r, cols)
                             for r in hist[a:a + block]).encode("utf-8")
            t = time.perf_counter()
            z = zlib.compress(blob, level)
            ct += time.perf_counter() - t
            comp += len(z) + 33                  # bytes 객체 머리
            nblk += 1
            if nblk <= 8:                        # 읽기 비용은 블록 몇 개로 잰다
                t = time.perf_counter()
                raw = zlib.decompress(z)
                dt += time.perf_counter() - t
                q = Pane(-1, -1, COLS, ROWS, history_limit=LIMIT)
                t = time.perf_counter()
                q.feed(raw.replace(b"\n", b"\r\n"))
                ft += time.perf_counter() - t
        k = min(nblk, 8)
        out[f"opt2_z{level}_B_per_row"] = comp / len(hist)
        out[f"opt2_z{level}_compress_ms_per_block"] = ct / nblk * 1000
        out[f"opt2_z{level}_decompress_ms_per_block"] = dt / k * 1000
        out[f"opt2_z{level}_refeed_ms_per_block"] = ft / k * 1000
    out["opt2_block_rows"] = block
    return out


def read_costs(pane) -> dict:
    """스크롤백을 읽는 비용(pytmux-894 목표 «옛 화면 한 장 복원 ≤ 5 ms · 검색이 안 느려짐»).

    restore  스크롤 모드에서 옛 화면 한 장(24행)을 render 하는 ms — 스크롤백 여러 깊이(맨 위 ·
             3/4 · 1/2 · 1/4)에서 차가운 render(행 캐시 없음)의 중앙값.
    search   10만 행 검색: `Server._pane_text_lines`(전 행 글자열 · 캐시 없이) 시간 + 안 맞는
             검색어로 전 행을 훑는 `search_spans` 시간(n/N 이 끝까지 가는 최악)."""
    from pytmuxlib.model import compile_search, search_spans
    hl = pane._history_len()
    out = {}
    ts = []
    for frac in (1.0, 0.75, 0.5, 0.25):
        pane.scroll = max(1, int(hl * frac))
        pane._row_cache = None
        t = time.perf_counter()
        pane.render(True)
        ts.append((time.perf_counter() - t) * 1000)
    pane.scroll = 0
    pane._row_cache = None
    out["restore_page_ms"] = med(ts)
    out["restore_page_ms_all"] = ts
    try:
        from pytmuxlib.server import Server
    except Exception:                       # noqa: BLE001 — 서버 import 가 깨진 트리
        return out
    pane._txt_cache = None
    t = time.perf_counter()
    texts = Server._pane_text_lines(pane)
    out["search_text_s"] = time.perf_counter() - t
    rx = compile_search("zq_no_such_text")[0]
    t = time.perf_counter()
    hits = sum(1 for x in texts if search_spans(rx, x))
    out["search_scan_s"] = time.perf_counter() - t
    out["search_hits"] = hits
    pane._txt_cache = None
    return out


def child(kind: str, rows: int, npanes: int, trace: bool, export: bool,
          est: bool = False) -> dict:
    from pytmuxlib import features
    try:
        features.import_all()           # 서버와 같은 import 상태(export_state 의 기능 훅)
    except Exception:                   # noqa: BLE001 — 측정은 기능 없이도 돈다
        pass
    try:                                # `read_costs` 가 쓰는 서버 모듈도 바탕값에 넣는다
        import pytmuxlib.server  # noqa: F401
    except Exception:                   # noqa: BLE001
        pass
    from pytmuxlib.model import Pane
    if kind == "source":
        _source_lines()                 # 원문 줄 목록은 바탕값에 넣는다(스크롤백 몫이 아니다)
    if trace:
        import tracemalloc
        tracemalloc.start()
    gc.collect()
    r0 = rss_of()
    t_base = tracemalloc.get_traced_memory()[0] if trace else 0
    panes = [Pane(-1, -1, COLS, ROWS, history_limit=LIMIT) for _ in range(npanes)]
    gc.collect()
    r1 = rss_of()
    feed_s = 0.0
    for p in panes:
        for data in chunks(kind, rows + ROWS):
            t = time.perf_counter()
            for k in range(0, len(data), 8192):          # protocol.FEED_SLICE
                p.feed(data[k:k + 8192])
            feed_s += time.perf_counter() - t
    gc.collect()
    r2 = rss_of()
    out = {"kind": kind, "rows_req": rows, "panes": npanes,
           "rss_base": r0.get("rss"), "rss_panes": r1.get("rss"), "rss_fed": r2.get("rss"),
           "private_fed": r2.get("private"), "private_panes": r1.get("private"),
           "peak": r2.get("peak"), "feed_s": feed_s}
    if trace:
        import tracemalloc
        out["traced_B"] = tracemalloc.get_traced_memory()[0] - t_base
        tracemalloc.stop()
    hist = panes[0]._main.history.top
    out["hist_rows"] = len(hist)
    out["walk"] = walk(hist)
    if rows:
        out.update(read_costs(panes[0]))
    if export:
        p = panes[0]
        t = time.perf_counter()
        lines = p._export_history()
        out["export_history_s"] = time.perf_counter() - t
        out["export_history_json_B"] = len(json.dumps(lines))
        t = time.perf_counter()
        st = p.export_state()
        blob = json.dumps(st)
        out["export_state_s"] = time.perf_counter() - t
        out["export_state_json_B"] = len(blob)
        q = Pane(-1, -1, COLS, ROWS, history_limit=LIMIT)
        t = time.perf_counter()
        q.import_state(json.loads(blob))
        out["import_state_s"] = time.perf_counter() - t
        out["import_rows"] = len(q._main.history.top)
        del q, st, blob, lines
    if est:
        out["estimate"] = estimate(panes[0])
    # 비운 뒤 — 할당기가 OS 에 돌려주나
    for p in panes:
        p._main.history.top.clear()
    gc.collect()
    r3 = rss_of()
    out["rss_cleared"] = r3.get("rss")
    out["private_cleared"] = r3.get("private")
    return out


def run_child(kind, rows, npanes, trace=False, export=False, est=False) -> dict:
    cmd = [sys.executable, os.path.abspath(__file__), "--child", kind, str(rows),
           str(npanes)] + (["--trace"] if trace else []) + (["--export"] if export else []) \
        + (["--estimate"] if est else [])
    env = dict(os.environ)
    env.pop("NO_COLOR", None)
    r = subprocess.run(cmd, capture_output=True, text=True, env=env)
    for ln in reversed(r.stdout.splitlines()):
        if ln.startswith("{"):
            return json.loads(ln)
    raise RuntimeError(f"자식 실패({kind} {rows} {npanes}): {r.stderr[-2000:]}")


# ─────────────────────────────────────────────────────────── 실서버(격리)
def _isolated_env(scratch: str, kind: str, nlines: int) -> dict:
    home = os.path.join(scratch, "home")
    os.makedirs(home, exist_ok=True)
    cfg = os.path.join(scratch, "empty.conf")
    open(cfg, "w").close()                    # 빈 파일을 실제로 만든다(pytmux-643)
    env = dict(os.environ)
    env.pop("NO_COLOR", None)
    env.update({"PYTMUX_HOME": home, "PYTMUX_CONFIG": cfg, "PYTMUX_NO_DB_MIGRATE": "1",
                "PYTMUX_TOKEN_SYNC_URL": "https://127.0.0.1:9",
                "PYTMUX_TOKENS_DB": os.path.join(scratch, "tokens.db"),
                "PYTMUX_CLAUDE_USAGE_API": "0", "PYTMUX_CLAUDE_USAGE_PROBE": "0"})
    # 패널의 «셸» 을 방출기로 바꾼다 — 키 입력 경로(어느 패널로 가나)에 기대지 않고 패널마다
    # 제 출력을 낸다. `go` 표식이 선 뒤에 열린 패널만 찍고, 찍은 뒤에는 정리 신호까지 논다.
    me = [sys.executable, os.path.abspath(__file__), "--emit-auto", scratch, kind, str(nlines)]
    if os.name == "nt":
        env["LOCALAPPDATA"] = scratch
        sh = os.path.join(scratch, "emit.cmd")
        with open(sh, "w") as f:
            f.write("@" + " ".join(f'"{x}"' for x in me) + "\r\n")
        env["PYTMUX_SHELL"] = sh
    else:
        sh = os.path.join(scratch, "emit.sh")
        with open(sh, "w") as f:
            f.write("#!/bin/sh\nexec " + " ".join(f"'{x}'" for x in me) + "\n")
        os.chmod(sh, 0o700)
        env["SHELL"] = sh
    return env


def server_measure(kinds, rows_list, npanes_list, timeout: float, max_mb: float,
                   per_row_hint: dict) -> list:
    """격리 실서버: 칸마다 서버를 새로 띄우고 패널마다 같은 줄을 찍게 한 뒤 pid RSS."""
    results = []
    for kind in kinds:
        for npanes in npanes_list:
            for rows in rows_list:
                est = per_row_hint.get(kind, 0) * rows * npanes / 1048576
                if est > max_mb:
                    results.append({"kind": kind, "rows_req": rows, "panes": npanes,
                                    "skipped": True, "est_MB": est})
                    print(f"  server {kind:6s} rows={rows:>6d} panes={npanes}: "
                          f"~{est:.0f} MB 추정 · 생략", flush=True)
                    continue
                results.append(asyncio.run(_server_cell(kind, rows, npanes, timeout)))
                r = results[-1]
                d = (r["rss_fed"] - r["rss_idle"]) if r.get("rss_fed") and r.get(
                    "rss_idle") else None
                hr = r.get("server_hist_rows")
                bpr = f"{d / (hr * npanes):.0f}" if d and hr and rows > 0 else "-"
                print(f"  server {kind:6s} rows={rows:>6d} panes={npanes}: "
                      f"rss={_mb(r.get('rss_fed'))} MB (idle {_mb(r.get('rss_idle'))} · "
                      f"Δ {_mb(d)} · B/행 {bpr} · 서버 이력 행 {hr}) "
                      f"pty-host={_mb(r.get('host_rss'))} settle={r.get('settle_s', 0):.1f}s "
                      f"{r.get('note', '')}", flush=True)
    return results


async def _server_cell(kind, rows, npanes, timeout) -> dict:
    scratch = tempfile.mkdtemp(prefix="pytmux-sbmem-")
    env = _isolated_env(scratch, kind, rows + ROWS)
    saved = {k: os.environ.get(k) for k in env}
    os.environ.update(env)                    # ipc 가 같은 홈을 보게(포트파일·토큰)
    from pytmuxlib import ipc, proc
    from pytmuxlib.protocol import read_msg, write_msg
    endpoint = "tcp:sbmem@127.0.0.1:0" if ipc.IS_WINDOWS else os.path.join(
        scratch, "sbmem.sock")
    # ⛔ 띄우기 전에 «어디에 쓸 것인가» — 스크래치 밖이면 안 띄운다(pytmux-508).
    state = os.path.realpath(ipc.default_state_dir())
    sroot = os.path.realpath(scratch)
    try:
        inside = os.path.commonpath([state, sroot]) == sroot
    except ValueError:
        inside = False
    if not inside:
        raise RuntimeError(f"격리 실패: state={state} scratch={sroot} — 서버를 안 띄웠다")
    out = {"kind": kind, "rows_req": rows, "panes": npanes, "scratch": scratch}
    pid = proc.spawn_detached(proc.server_argv(endpoint), env=env,
                              stderr_path=os.path.join(scratch, "server.stderr"))
    out["pid"] = pid
    try:
        end = time.monotonic() + 40
        while time.monotonic() < end and not ipc.probe(endpoint):
            await asyncio.sleep(0.1)
        if not ipc.probe(endpoint):
            out["note"] = "서버 기동 실패"
            return out
        token = ipc.read_token(endpoint)

        async def control(line_):
            r, w = await ipc.open_connection(endpoint)
            await write_msg(w, {"t": "control", "line": line_, "token": token})
            reply = await asyncio.wait_for(read_msg(r), timeout=10)
            w.close()
            return (reply or {}).get("result", "")

        async def attach(tabs, secs, sink):
            """클라 하나로 붙어 탭마다 골라(`select_window` → full 재동기) 화면 메시지를
            받는다 — 라이브 뷰의 `top` = 그 패널의 스크롤백 행 수."""
            r, w = await ipc.open_connection(endpoint)
            await write_msg(w, {"t": "hello", "cols": COLS, "rows": ROWS + 1, "token": token})
            for idx in [None] + list(tabs):
                if idx is not None:
                    await write_msg(w, {"t": "cmd", "action": "select_window", "index": idx})
                end_ = time.monotonic() + secs
                while time.monotonic() < end_:
                    try:
                        m = await asyncio.wait_for(read_msg(r), timeout=0.5)
                    except asyncio.TimeoutError:
                        continue
                    if m is None:
                        break
                    if m.get("t") == "screen":
                        sink[m["pane"]] = (m.get("top"), ["".join(seg[0] for seg in row)
                                                          for row in m.get("rows", [])])
            w.close()

        # ⚠ `history-limit` 은 세션이 있어야 받고(없으면 "no session") 새 패널부터 먹는다.
        #   서버는 기동 때 기본 세션(탭 0 — `go` 전이라 안 찍고 논다)을 연다 — 거기에 한도를
        #   세운 뒤 `go` 를 세우고 **새 탭** npanes 개를 연다(그 패널들만 찍는다). ⛔ 따로
        #   `new-session -s` 를 열면 클라(hello)는 첫 세션에 붙어 그 탭들을 못 본다(실측).
        reply = await control(f"history-limit {LIMIT}")
        if reply == "no session":
            await control("new-session")
            reply = await control(f"history-limit {LIMIT}")
        out["history_limit_reply"] = reply
        await asyncio.sleep(2.0)
        out["rss_idle"] = rss_of(pid).get("rss")
        out["private_idle"] = rss_of(pid).get("private")
        open(os.path.join(scratch, "go"), "w").close()
        for _ in range(npanes):
            await control("new-window")
        host = _ptyhost_pid(env["PYTMUX_HOME"])
        out["host_pid"] = host
        dones = [os.path.join(scratch, f"done{i}") for i in range(npanes)]
        t0 = time.monotonic()
        while time.monotonic() - t0 < timeout and not all(map(os.path.exists, dones)):
            await asyncio.sleep(0.5)
        out["emit_s"] = time.monotonic() - t0
        if not all(map(os.path.exists, dones)):
            out["note"] = "방출 시한 초과"
        # 서버가 ConPTY 뒤의 나머지를 다 먹을 때까지 — RSS 가 1 MB 안에서 4번 연속 멎으면
        prev, still = -1, 0
        while time.monotonic() - t0 < timeout and still < 4:
            await asyncio.sleep(0.5)
            cur = rss_of(pid).get("rss") or 0
            still = still + 1 if abs(cur - prev) < (1 << 20) else 0
            prev = cur
        out["settle_s"] = time.monotonic() - t0
        m = rss_of(pid)
        out["rss_fed"], out["private_fed"], out["peak"] = (m.get("rss"), m.get("private"),
                                                           m.get("peak"))
        if host:
            out["host_rss"] = rss_of(host).get("rss")
        # 검증: 클라로 붙어 활성 패널(마지막에 연 탭)의 `top` = 그 패널의 스크롤백 행 수.
        # ⚠ 붙는 순간 클라 몫(행 캐시·직렬화)이 더해지므로 RSS 는 **붙기 전에** 읽었다.
        seen: dict = {}
        await attach(range(1, npanes + 1), 1.5, seen)
        tops = [t for t, _ in seen.values() if isinstance(t, int)]
        out["server_hist_rows_all"] = sorted(tops)
        out["server_hist_rows"] = max(tops) if tops else None
        out["screen_last"] = [ln for _, rows_ in seen.values() for ln in rows_
                              if ln.strip()][-2:]
        out["rss_after_attach"] = rss_of(pid).get("rss")
        return out
    finally:
        await _stop_server(endpoint, pid, env, out)
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def _ptyhost_pid(home: str):
    st = os.path.join(home, "state")
    try:
        for n in os.listdir(st):
            if n.endswith(".ptyhost.pid"):
                with open(os.path.join(st, n)) as f:
                    return int(f.read().split()[0])
    except (OSError, ValueError, IndexError):
        pass
    return None


async def _stop_server(endpoint, pid, env, out) -> None:
    """kill-server(스크래치 홈) → 상태 파일로 판정 → 남으면 내 pid 로만."""
    from pytmuxlib import proc
    host = _ptyhost_pid(env["PYTMUX_HOME"])
    try:        # 방출기(패널의 «셸»)에게 끝내라는 표식 — 서버가 못 거둔 것도 스스로 끝난다
        open(os.path.join(os.path.dirname(env["PYTMUX_HOME"]), "stop"), "w").close()
    except OSError:
        pass
    subprocess.run([sys.executable, os.path.join(ROOT, "pytmux.py"), "--socket", endpoint,
                    "kill-server", "--yes"], env=env, capture_output=True, timeout=30)
    end = time.monotonic() + 8
    while time.monotonic() < end and (proc.is_alive(pid) or _ptyhost_pid(env["PYTMUX_HOME"])):
        time.sleep(0.25)
    left = []
    for p in (pid, host):
        if p and proc.is_alive(p):
            proc.terminate(p, force=True)       # ⛔ 이름이 아니라 내가 띄운 pid
            left.append(p)
    st = os.path.join(env["PYTMUX_HOME"], "state")
    rest = [n for n in os.listdir(st) if n.endswith((".port", ".sock", ".ptyhost.pid"))] \
        if os.path.isdir(st) else []
    out["cleanup"] = {"forced_pids": left, "state_left": rest}
    if not rest and not out.get("note") and not any(proc.is_alive(p) for p in (pid, host) if p):
        import shutil
        shutil.rmtree(os.path.dirname(env["PYTMUX_HOME"]), ignore_errors=True)


def emit(kind: str, nlines: int, done: str) -> None:
    w = sys.stdout.buffer
    for data in chunks(kind, nlines):
        w.write(data)
    w.flush()
    with open(done, "w") as f:
        f.write("ok")


def emit_auto(scratch: str, kind: str, nlines: int) -> None:
    """실서버 패널의 «셸» — `go` 가 섰으면 빈 슬롯 번호를 하나 잡아 찍고, 그 뒤(또는 `go`
    전에 열린 패널이면 곧바로) 스크래치가 사라지거나 `stop` 이 설 때까지 논다(패널이 닫히면
    스크롤백도 사라지므로). 서버를 내리면 패널과 함께 끝나고, 못 끝나도 1시간 뒤 스스로 끝난다."""
    if os.path.exists(os.path.join(scratch, "go")):
        i = 0
        while True:
            try:
                os.close(os.open(os.path.join(scratch, f"slot{i}"),
                                 os.O_CREAT | os.O_EXCL | os.O_WRONLY))
                break
            except FileExistsError:
                i += 1
        emit(kind, nlines, os.path.join(scratch, f"done{i}"))
    end = time.monotonic() + 3600
    while (time.monotonic() < end and os.path.isdir(scratch)
           and not os.path.exists(os.path.join(scratch, "stop"))):
        time.sleep(1.0)


# ─────────────────────────────────────────────────────────── 표
def _mb(b) -> str:
    return "-" if b is None else f"{b / 1048576:.1f}"


def med(vals):
    vals = [v for v in vals if v is not None]
    return statistics.median(vals) if vals else None


def summarize(reps: list[dict]) -> dict:
    r = dict(reps[0])
    for k in ("rss_base", "rss_panes", "rss_fed", "rss_cleared", "private_fed",
              "private_panes", "private_cleared", "feed_s", "export_history_s",
              "export_state_s", "import_state_s", "restore_page_ms", "search_text_s",
              "search_scan_s"):
        if k in r:
            r[k] = med([x.get(k) for x in reps])
    d = [x["rss_fed"] - x["rss_panes"] for x in reps if x.get("rss_fed")]
    r["rss_delta"] = med(d)
    r["rss_delta_all"] = d
    pd = [x["private_fed"] - x["private_panes"] for x in reps if x.get("private_fed")]
    r["private_delta"] = med(pd)
    total_rows = r["hist_rows"] * r["panes"]
    r["rss_B_per_row"] = (r["rss_delta"] / total_rows) if total_rows and r["rss_delta"] else None
    r["reps"] = len(reps)
    return r


def load_note() -> str:
    try:
        if os.name == "nt":
            out = subprocess.run(
                ["powershell", "-NoProfile", "-Command",
                 "(Get-CimInstance Win32_Processor | Measure-Object LoadPercentage -Average)"
                 ".Average; (Get-CimInstance Win32_OperatingSystem).FreePhysicalMemory"],
                capture_output=True, text=True, timeout=30).stdout.split()
            return f"CPU {out[0]}% · 여유 메모리 {int(out[1]) // 1024} MB"
        return "loadavg " + " ".join(f"{x:.1f}" for x in os.getloadavg())
    except Exception:                   # noqa: BLE001
        return "?"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--child", nargs=3, metavar=("KIND", "ROWS", "PANES"), help=argparse.SUPPRESS)
    ap.add_argument("--emit", nargs=3, metavar=("KIND", "N", "DONE"), help=argparse.SUPPRESS)
    ap.add_argument("--emit-auto", nargs=3, metavar=("SCRATCH", "KIND", "N"),
                    help=argparse.SUPPRESS)
    ap.add_argument("--export", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--rows", type=int, nargs="+", default=[0, 10_000, 100_000])
    ap.add_argument("--kinds", nargs="+", default=list(KINDS), choices=KINDS)
    ap.add_argument("--panes", type=int, nargs="+", default=[1, 8])
    ap.add_argument("--reps", type=int, default=3)
    ap.add_argument("--quick", action="store_true", help="0/1천/1만 행 · 반복 1")
    ap.add_argument("--trace", action="store_true", help="tracemalloc 칸을 더한다")
    ap.add_argument("--estimate", action="store_true",
                    help="안 ①(글자열+런)·안 ②(블록 zlib) 크기·읽기 비용 추정 칸을 더한다")
    ap.add_argument("--estimate-rows", type=int, default=100_000)
    ap.add_argument("--server", action="store_true", help="격리 실서버 RSS 를 더한다")
    ap.add_argument("--server-rows", type=int, nargs="+", default=[0, 10_000, 100_000])
    ap.add_argument("--server-kinds", nargs="+", default=["plain", "wide"], choices=KINDS)
    ap.add_argument("--server-panes", type=int, nargs="+", default=[1])
    ap.add_argument("--server-timeout", type=float, default=600.0)
    ap.add_argument("--no-inproc", action="store_true", help="프로세스 안 표를 건너뛴다")
    ap.add_argument("--max-mb", type=float, default=3000.0)
    ap.add_argument("--json", help="결과 전부를 JSON 으로")
    a = ap.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError, OSError):
        pass
    if a.child:
        k, r, n = a.child
        print(json.dumps(child(k, int(r), int(n), a.trace, a.export, a.estimate)))
        return 0
    if a.emit:
        emit(a.emit[0], int(a.emit[1]), a.emit[2])
        return 0
    if a.emit_auto:
        emit_auto(a.emit_auto[0], a.emit_auto[1], int(a.emit_auto[2]))
        return 0
    if a.quick:
        a.rows, a.reps = [0, 1000, 10_000], 1
        a.server_rows = [0, 10_000]

    print(f"# 스크롤백 메모리 — {platform.system()} {platform.release()} · "
          f"Python {platform.python_version()} · {COLS}x{ROWS} · history-limit {LIMIT}")
    print(f"# 부하(시작): {load_note()}")
    results = {"meta": {"os": platform.platform(), "python": platform.python_version(),
                        "cols": COLS, "rows": ROWS, "load_start": load_note()},
               "inproc": [], "trace": [], "server": []}
    if not a.no_inproc:
        print("\n| 종류 | 패널 | 행 | RSS Δ MB | B/행(RSS) | B/행(객체) | 객체/행 | "
              "피드 s | 비운 뒤 RSS 남음 MB | export 이력 s · KB | export_state KB · s | "
              "import s | 옛 화면 ms | 검색 글자열 s · 훑기 s |")
        print("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
        for kind in a.kinds:
            for npanes in a.panes:
                per_row = None
                for rows in a.rows:
                    est = (per_row or 0) * rows * npanes / 1048576
                    if per_row and est > a.max_mb:
                        results["inproc"].append({"kind": kind, "panes": npanes,
                                                  "rows_req": rows, "skipped": True,
                                                  "est_MB": est})
                        print(f"| {kind} | {npanes} | {rows} | ~{est:.0f}(추정·생략) | "
                              f"{per_row:.0f} | | | | | | | | | |", flush=True)
                        continue
                    reps = [run_child(kind, rows, npanes, export=(npanes == 1))
                            for _ in range(a.reps)]
                    s = summarize(reps)
                    results["inproc"].append(s)
                    w = s["walk"]
                    if rows and s.get("rss_B_per_row"):
                        per_row = max(s["rss_B_per_row"], w["B_per_row"])
                    left = (s["rss_cleared"] - s["rss_panes"]) if s.get("rss_cleared") else None
                    exp = (f"{s['export_history_s']:.2f} · {s['export_history_json_B'] / 1024:.0f}"
                           if "export_history_s" in s else "")
                    exs = (f"{s['export_state_json_B'] / 1024:.0f} · {s['export_state_s']:.2f}"
                           if "export_state_s" in s else "")
                    imp = f"{s['import_state_s']:.2f}" if "import_state_s" in s else ""
                    brow = (f"{s['rss_B_per_row']:.0f}"
                            if s.get("rss_B_per_row") and s["hist_rows"] > 1 else "-")
                    rst = (f"{s['restore_page_ms']:.2f}" if s.get("restore_page_ms") is not None
                           else "")
                    srch = (f"{s['search_text_s']:.2f} · {s['search_scan_s']:.2f}"
                            if s.get("search_text_s") is not None else "")
                    print(f"| {kind} | {npanes} | {s['hist_rows']} | {_mb(s['rss_delta'])} | "
                          f"{brow} | {w['B_per_row']:.0f} | {w['objs_per_row']:.1f} | "
                          f"{s['feed_s']:.2f} | {_mb(left)} | {exp} | {exs} | {imp} | "
                          f"{rst} | {srch} |", flush=True)
    if a.trace:
        print("\n| 종류 | 행 | tracemalloc B/행 |")
        print("|---|---|---|")
        for kind in a.kinds:
            for rows in [r for r in a.rows if r]:
                t = run_child(kind, rows, 1, trace=True)
                results["trace"].append(t)
                print(f"| {kind} | {t['hist_rows']} | {t['traced_B'] / max(1, t['hist_rows']):.0f} |",
                      flush=True)
    if a.estimate:
        print("\n| 종류 | 행 | 지금 B/행(객체) | ① B/행 | ① 펜 수 | ① 한 화면 되살리기 ms | "
              "② zlib1 B/행 | ② zlib6 B/행 | ② 블록 압축 ms(z1) | ② 블록 풀기+재피드 ms(z1) |")
        print("|---|---|---|---|---|---|---|---|---|---|")
        results["estimate"] = []
        for kind in a.kinds:
            e = run_child(kind, a.estimate_rows, 1, est=True)
            results["estimate"].append(e)
            x = e["estimate"]
            print(f"| {kind} | {e['hist_rows']} | {e['walk']['B_per_row']:.0f} | "
                  f"{x['opt1_B_per_row']:.0f} | {x['opt1_pens']} | "
                  f"{x['opt1_unpack_page_ms']:.2f} | {x['opt2_z1_B_per_row']:.1f} | "
                  f"{x['opt2_z6_B_per_row']:.1f} | {x['opt2_z1_compress_ms_per_block']:.2f} | "
                  f"{x['opt2_z1_decompress_ms_per_block'] + x['opt2_z1_refeed_ms_per_block']:.2f} |",
                  flush=True)
    if a.server:
        print("\n# 격리 실서버(PYTMUX_HOME=스크래치 · pid RSS)")
        # 칸이 `--max-mb` 를 넘을지 — 프로세스 안 표가 있으면 그 값, 없으면 실측 근사(B/행)
        hint = {"plain": 3000, "sgr": 3000, "dense": 3000, "wide": 17000, "source": 5000}
        for s_ in results["inproc"]:
            if s_.get("rss_B_per_row") and s_.get("hist_rows", 0) > 1:
                hint[s_["kind"]] = max(s_["rss_B_per_row"], s_["walk"]["B_per_row"])
        results["server"] = server_measure(a.server_kinds, a.server_rows, a.server_panes,
                                           a.server_timeout, a.max_mb, hint)
    results["meta"]["load_end"] = load_note()
    print(f"\n# 부하(끝): {results['meta']['load_end']}")
    if a.json:
        with open(a.json, "w", encoding="utf-8") as f:
            json.dump(results, f, ensure_ascii=False, indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
