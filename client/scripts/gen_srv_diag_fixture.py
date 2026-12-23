#!/usr/bin/env python3
"""Rust 서버의 진단 픽스처 — error.log 글 · 계측 한 장 · 경보 프레임 · 복원 매니페스트를 정본에서 뽑는다.

정본 함수를 인형 서버에 대고 실제로 부른다. 시각은 박아 넣어 다시 돌려도 결과가 같다.

    python3 client/scripts/gen_srv_diag_fixture.py [--pytmux ..]
"""

import argparse
import ast
import json
import os
import random
import re
import sys
import tempfile
from types import SimpleNamespace as NS

OUT = os.path.join("crates", "server", "tests", "fixtures", "diag", "diag.json")
STAMP = "2026-12-23 01:02:03"


def _utf8_stdout():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def _judge_head(root):
    """시험의 오류 판정이 찾는 글자(`tests/harness.py` 의 `_TB_HEAD`). import 하면 딸린 일이 많아 읽기만 한다."""
    with open(os.path.join(root, "tests", "harness.py"), encoding="utf-8") as f:
        for node in ast.parse(f.read()).body:
            if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "_TB_HEAD":
                return ast.literal_eval(node.value)
    raise SystemExit("tests/harness.py 에 _TB_HEAD 가 없다")


def _read(path):
    with open(path, encoding="utf-8", newline="") as f:
        return f.read().replace("\r\n", "\n")


def _errlog(serverio, tmp):
    log = serverio.ServerIOMixin._log_error
    path = os.path.join(tmp, "e.sock.error.log")
    srv = NS(sock_path=os.path.join(tmp, "e.sock"))
    out = []

    def run(name, call, **meta):
        if os.path.exists(path):
            os.unlink(path)
        call()
        # 트레이스백의 파일 경로는 굽는 상자마다 다르다(계정 이름까지 든다) — 이름만 남긴다.
        text = re.sub(r'File "[^"\n]*gen_srv_diag_fixture\.py"',
                      'File "gen_srv_diag_fixture.py"', _read(path))
        out.append({"name": name, "text": text, **meta})

    for place, detail in (("flush_loop", ""), ("acl_verify", "C:\\state: 넓다"), ("x", "a\nb\n")):
        run("note", lambda: log(srv, place, detail, exc=False), place=place, detail=detail)
        run("diagnostic", lambda: log(srv, place, detail), place=place, detail=detail)

    def raised():
        try:
            raise OSError("boom")
        except OSError:
            log(srv, "write_token", "d")
    run("failure", raised, place="write_token", detail="d", error="boom")

    term = NS(sock_path=srv.sock_path, shutdown=lambda: None)
    keep, serverio.sessionrestore = serverio.sessionrestore, NS(stopping=lambda *a: None)
    try:
        run("signal", lambda: serverio.ServerIOMixin._on_term_signal(term, "SIGHUP"),
            signame="SIGHUP")
    finally:
        serverio.sessionrestore = keep
    return out


def _perf(serverperf):
    clock = NS(now=0.0, cpu=0.0)
    keep = serverperf._now, serverperf.time
    serverperf._now = lambda: clock.now
    serverperf.time = NS(process_time=lambda: clock.cpu)
    rng = random.Random(898)
    out = []
    try:
        for name, count in (("empty", 0), ("one", 1), ("two", 2), ("few", 21), ("wrapped", 1300)):
            clock.now = clock.cpu = 0.0
            perf = serverperf.Perf()
            ops = []
            for _ in range(count):
                ph = rng.choice(serverperf.PHASES)
                ns, nb = rng.choice((rng.randrange(3000), rng.randrange(40_000_000))), rng.randrange(9000)
                perf.phases[ph].add(ns / 1e9, nb)
                ops.append([ph, ns, nb])
                if rng.random() < 0.5:
                    late = rng.randrange(-2_000_000, 9_000_000)
                    perf.loop_lag(late / 1e9)
                    ops.append(["lag", late, 0])
                if rng.random() < 0.3:
                    perf.read(nb)
                    ops.append(["read", 0, nb])
            clock.now, clock.cpu = 12.3456, 3.21049
            out.append({"name": name, "ops": ops, "wall_ns": 12_345_600_000, "cpu_ns": 3_210_490_000,
                        "out": perf.snapshot()})
        # 내려가는 경사 — 링이 한 칸이라도 어긋나면 백분위가 달라진다.
        clock.now = clock.cpu = 0.0
        perf = serverperf.Perf()
        ops = [["feed", (1500 - i) * 1000, 1] for i in range(1500)]
        for ph, ns, nb in ops:
            perf.phases[ph].add(ns / 1e9, nb)
        out.append({"name": "ramp", "ops": ops, "wall_ns": 0, "cpu_ns": 0, "out": perf.snapshot()})
    finally:
        serverperf._now, serverperf.time = keep
    return out


def _stats(serverdiag):
    real = serverdiag.time
    serverdiag.time = NS(time=lambda: 1000.0, monotonic=lambda: 500.0)
    try:
        hist = NS(top=[1, 2], bottom=[3])
        win = NS(panes=lambda: [NS(_main=NS(history=hist)), NS(_main=NS())])
        srv = NS(clients=[NS(last_seen=487.75), NS(last_seen=0.0), NS(last_seen=499.9375)],
                 sessions={"0": NS(tabs=[NS(window=win), NS(window=win)])},
                 sock_path="/nonexistent/x.sock", _boot_time=1000.0 - 61.25,
                 _remotes={"h": 1}, _remote_reconn={})
        got = serverdiag.collect_stats(srv)
    finally:
        serverdiag.time = real
    keep = ("uptime_s", "clients", "client_idle_s", "sessions", "windows", "panes",
            "scrollback_rows", "remote_links", "remote_reconnecting", "usage_probe",
            "error_log_bytes", "perf")
    return {"keys": sorted(got), "idle_ns": [12_250_000_000, None, 62_500_000],
            "uptime_ns": 61_250_000_000, "out": {k: got[k] for k in keep}}


def _alerts(model, serveralert):
    parse = []
    for code, param in (("9", "빌드 끝"), ("9", "4;1;50"), ("9", "9;C:\\x"), ("9", "12"), ("9", "12\n"),
                        ("9", "12\n\n"), ("9", "3 tests failed"), ("9", ""), ("9", "  \x07 "),
                        ("9", "a\x1b]0;x\x07\x9cb"), ("9", "가" * 600), ("9", " " * 10 + "나" * 600),
                        ("777", "notify;제목;본문;더;있다"), ("777", "notify;제목"), ("777", "notify;;b"),
                        ("777", "notify;;"), ("777", "notify"), ("777", "pytmux;cc-title;x"),
                        ("777", "notify;" + "t" * 200 + ";b\r\nc"), ("52", "c;AAAA"), ("9", "\u3000x\u00a0"),
                        ("9", ";x"), ("9", "-1;2")):
        got = model.parse_osc_alert(code, param)
        parse.append({"code": code, "param": param, "out": list(got) if got else None})

    def queue(ops):
        pane = NS(_alerts=None, _bell=False)
        pane._push_alert = lambda *a: model.Pane._push_alert(pane, *a)
        for op in ops:
            if op == "bell":
                model.Pane._on_bell(pane)
            else:
                got = model.parse_osc_alert("9", op)
                if got is not None:
                    pane._push_alert("osc", *got)
        return pane

    queues = []
    for ops in ([], ["bell"], ["bell", "bell"], ["a", "bell", "b", "bell"], list("abcdef"),
                ["bell", *"abcd", "bell"]):
        queues.append({"ops": ops, "out": [list(a) for a in model.Pane.take_alerts(queue(ops))]})

    def pane(pid, ops):
        q = queue(ops)
        return NS(id=pid, take_alerts=lambda: model.Pane.take_alerts(q))

    spec = [{"pane": 1, "tab": {"wid": 7, "name": "앞", "active": True, "monitor_bell": True},
             "ops": ["bell", "x"]},
            {"pane": 2, "tab": {"wid": 7, "name": "앞", "active": True, "monitor_bell": True}, "ops": []},
            {"pane": 3, "tab": {"wid": 8, "name": "뒤", "active": False, "monitor_bell": True},
             "ops": ["bell", "y"]},
            {"pane": 9, "tab": None, "ops": ["z", "bell"]}]
    muted = [{"pane": 4, "tab": {"wid": 9, "name": "끔", "active": True, "monitor_bell": False},
              "ops": ["bell", "w"]}]
    collects = []
    for rows in (spec, muted):
        tabs, wins, popup, active = [], {}, None, None
        for r in rows:
            p = pane(r["pane"], r["ops"])
            if r["tab"] is None:
                popup = {"pane": p}
                continue
            t = r["tab"]
            if t["wid"] not in wins:
                members = []
                wins[t["wid"]] = members
                win = NS(panes=lambda m=members: m)
                tabs.append(NS(wid=t["wid"], name=t["name"], monitor_bell=t["monitor_bell"], window=win))
                if t["active"]:
                    active = win
            wins[t["wid"]].append(p)
        collects.append({"sources": rows,
                         "out": serveralert.collect(NS(tabs=tabs, active_window=active, popup=popup))})
    return {"parse": parse, "queues": queues, "collects": collects,
            "limits": {"cap": serveralert.CAP, "title": model.ALERT_TITLE_MAX,
                       "body": model.ALERT_BODY_MAX, "pending": model.ALERT_MAX_PENDING}}


def _manifest(serverpersist, tmp):
    path = os.path.join(tmp, "m.sock.restartdbg.jsonl")
    specs = [{"pane": 3, "alt": True, "rows": 4, "cols": 80, "cursor": [2, 1, False], "mouse": 2,
              "mouse_sgr": True, "display": ["머리" + "x" * 80, "", "끝" * 70 + " ", "   "]},
             {"pane": 4, "alt": False, "rows": 2, "cols": 10, "cursor": None, "mouse": 0,
              "mouse_sgr": False, "display": ["  ", "\u3000"]},
             {"pane": 5, "alt": False, "rows": 1, "cols": 1, "cursor": [0, 0, True], "mouse": 0,
              "mouse_sgr": False, "display": []}]
    panes = []
    for s in specs:
        cur = s["cursor"]
        panes.append(NS(id=s["pane"], alt_active=s["alt"], rows=s["rows"], cols=s["cols"],
                        mouse_track=s["mouse"], mouse_sgr=s["mouse_sgr"],
                        _main=NS(display=s["display"],
                                 cursor=NS(x=cur[0], y=cur[1], hidden=cur[2]) if cur else None)))
    srv = NS(sock_path=os.path.join(tmp, "m.sock"), _all_panes=lambda: panes)
    write = serverpersist.ServerPersistMixin._write_restore_manifest
    for i in range(100):
        write(srv, "restored" if i % 2 else "post_repaint")
    lines = _read(path).splitlines()
    last = json.loads(lines[-1])
    last["ts"] = 1.5
    return {"panes": specs, "kept_after_100": len(lines), "line": last}


def main():
    _utf8_stdout()
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--pytmux", default="..")
    ap.add_argument("--out", default=OUT)
    args = ap.parse_args()
    root = os.path.abspath(args.pytmux)
    sys.path.insert(0, root)
    from pytmuxlib import model, serveralert, serverdiag, serverio, serverperf, serverpersist

    real = serverio.time
    serverio.time = NS(strftime=lambda fmt: STAMP)
    try:
        with tempfile.TemporaryDirectory() as tmp:
            errlog = _errlog(serverio, tmp)
    finally:
        serverio.time = real
    with tempfile.TemporaryDirectory() as tmp:
        manifest = _manifest(serverpersist, tmp)
    payload = {
        "_comment": "python3 client/scripts/gen_srv_diag_fixture.py 로 생성. 출처 = pytmuxlib/serverio.py · "
                    "serverperf.py · serverdiag.py · serveralert.py · model.py · serverpersist.py",
        "judge_head": _judge_head(root),
        "stamp": STAMP,
        "errlog": errlog,
        "recent": serverperf.RECENT,
        "perf": _perf(serverperf),
        "stats": _stats(serverdiag),
        "alerts": _alerts(model, serveralert),
        "manifest": manifest,
    }
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    with open(args.out, "w", encoding="utf-8", newline="\n") as fp:
        json.dump(payload, fp, ensure_ascii=False)
        fp.write("\n")
    print(f"{args.out} — error.log {len(errlog)} · 계측 {len(payload['perf'])}")


if __name__ == "__main__":
    main()
