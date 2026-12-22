#!/usr/bin/env python3
"""정본 p4changes 의 서버 쪽 답을 뽑는다(pytmux-1040).

⛔ **진짜 p4 를 부르지 않는다** — `subprocess.run` 을 녹화한 바이트로 갈아 끼운다(`p4 -G` 의 출력은
파이썬 marshal 사전의 연속이라 여기서 같은 모양으로 굽는다). 시각은 UTC 로 푼다.
`crates/server/tests/feat_p4changes.rs` 가 같은 바이트를 Rust 에 먹여 맞댄다.

    python3 scripts/gen_feat_p4changes_fixture.py [--pytmux ..]
"""

import argparse
import asyncio
import base64
import json
import marshal
import os
import subprocess
import sys
import time
from types import SimpleNamespace as NS

OUT = os.path.join("crates", "server", "tests", "fixtures", "features", "p4changes.json")


def rec(**kw):
    return marshal.dumps({k.encode(): v.encode() if isinstance(v, str) else v
                          for k, v in kw.items()}, 0)


def out(stdout=b"", stderr=b"", rc=0):
    return {"stdout": stdout, "stderr": stderr, "rc": rc}


INFO = out(rec(code="info", serverAddress="ssl:p4.example:1666", userName="kim", clientName="ws"))
ONE = rec(code="stat", change="72996", time="1786000000", user="kim", client="ws",
          status="submitted", desc="첫 줄\r\n둘째 줄\n\n")
TWO = rec(code="stat", change="9", time="soon", user="a-very-long-user-name", desc="  \n\t")
ERR = rec(code="error", data="Perforce client error:\n\tConnect to server failed\n", severity=3,
          generic=38)
DESC = ("Change 9 by kim@ws on 2026/12/23 09:00:00\r\n\r\n\t설명  \r\n\r\nAffected files ...\r\n\r\n"
        "... //depot/a#1 edit\r\n\r\n").encode()

WORLDS = {
    "보통": {"info": INFO, "changes": out(ONE + TWO), "describe": out(DESC)},
    "빈 목록": {"info": out(), "changes": out(), "describe": out(b"no boundary\x0bline\n")},
    "오류 레코드": {"info": out(ERR), "changes": out(ONE + ERR), "describe": out(b"", b" no such \n", 1)},
    "글 없는 오류": {"info": out(rec(code="info")), "changes": out(rec(code="error")),
                "describe": out(b"part", b"\n", 1)},
    "p4 없음": {"info": "[WinError 2] none", "changes": "[WinError 2] none", "describe": "[Errno 2] x"},
    "시한": {"info": None, "changes": None, "describe": None},
    "깨진 흐름": {"info": INFO, "changes": out(ONE + TWO[:-9]),
              "describe": out(b"\xff\xea\xb0\x80\xe3\x81\n" + b"Affected files ...")},
    "쓰레기": {"info": out(b"Perforce password"), "changes": out(ONE + b"?" + TWO), "describe": out()},
    "이웃 형": {"info": INFO, "describe": out(b"\n \n"), "changes": out(
        marshal.dumps({b"change": 12, b"desc": "글자", b"user": True, b"client": None,
                       b"time": b" 1_7 ", "ascii": "x" * 300, b"n": False}, 4)
        + marshal.dumps({b"change": b"\xff1", b"time": b"99999999999999999999"}, 0))},
}

ASKS = [
    ("request", "request_p4_changes", {}),
    *(("request", "request_p4_changes", {"count": c})
      for c in (3, 0, -5, 501, "7", " 1_2 ", "x", None, 2.9, True, [], 10 ** 30)),
    ("request", "request_p4_describe", {"change": 9}),
    ("request", "request_p4_describe", {"change": "9"}),
    ("request", "request_p4_describe", {}),
    ("request", "request_p4_describe", {"change": None}),
    ("request", "request_other", {}),
    *(("screen", None, {"do": "open", "name": n}) for n in ("p4changes", "submitted", "p4-changes", "ncd")),
    *(("screen", None, {"do": "open", "name": "submitted", "args": a})
      for a in ([], ["20"], ["0"], ["9999"], ["x"], ["-3"], [5], [""], None)),
    ("screen", None, {"id": "p4changes", "do": "describe", "input": "9"}),
    ("screen", None, {"id": "p4changes", "do": "describe", "input": 9}),
    ("screen", None, {"id": "p4changes", "do": "describe", "input": ""}),
    ("screen", None, {"id": "p4changes", "do": "describe"}),
    ("screen", None, {"id": "p4changes", "do": "close"}),
    ("screen", None, {"id": "p4changes", "do": "zzz"}),
    ("screen", None, {"id": "mdir", "do": "close"}),
]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pytmux", default=os.path.join(os.path.dirname(__file__), "..", ".."))
    ap.add_argument("--out", default=OUT)
    a = ap.parse_args()
    sys.path.insert(0, os.path.abspath(a.pytmux))
    from pytmuxlib import p4changes as mod
    from pytmuxlib.p4changes import server as srv

    asyncio.get_event_loop = lambda: NS(run_in_executor=lambda _pool, fn, *x: fn(*x))
    time.localtime = time.gmtime
    calls, world = [], [None]

    def run(argv, capture_output, timeout, cwd, **_kw):
        assert argv[0] == "p4" and capture_output and cwd == os.path.abspath("/w")
        calls.append([argv[1:], timeout])
        kind = "describe" if argv[1] == "describe" else argv[2]
        got = world[0][kind]
        if got is None:
            raise subprocess.TimeoutExpired(argv, timeout)
        if isinstance(got, str):
            raise OSError(got)
        return NS(stdout=got["stdout"], stderr=got["stderr"], returncode=got["rc"])

    srv.subprocess = NS(run=run, SubprocessError=subprocess.SubprocessError)
    server = NS(_resolve_start_cwd=lambda s, how: "/w")
    cases = []
    for name, w in WORLDS.items():
        world[0] = w
        # 요청 모양은 첫 세계에서 다 재고, 나머지 세계에서는 출력을 읽는 갈래만 잰다.
        asks = ASKS if name == "보통" else [k for k in ASKS if k in (
            ("request", "request_p4_changes", {}), ("request", "request_p4_describe", {"change": "9"}),
            ("screen", None, {"do": "open", "name": "submitted"}),
            ("screen", None, {"id": "p4changes", "do": "describe", "input": "9"}))]
        rows = []
        for kind, action, msg in asks:
            calls.clear()
            got = (mod.handle_server_request(server, None, action, msg) if kind == "request"
                   else mod.plugin_screen(server, None, msg))
            rows.append({"action": action, "msg": msg, "want": got, "calls": list(calls)})
        tape = {k: v if not isinstance(v, dict) else
                {"stdout": base64.b64encode(v["stdout"]).decode(),
                 "stderr": base64.b64encode(v["stderr"]).decode(), "ok": v["rc"] == 0}
                for k, v in w.items()}
        cases.append({"name": name, "tape": tape, "asks": rows})
    if not any(r["want"] and r["want"].get("rows") for c in cases for r in c["asks"]):
        sys.exit("줄이 하나도 없다 — 공허한 픽스처")
    with open(a.out, "w", encoding="utf-8", newline="\n") as f:
        f.write("[\n")
        for i, c in enumerate(cases):
            asks = ",\n".join(json.dumps(r, ensure_ascii=False) for r in c.pop("asks"))
            head = json.dumps(c, ensure_ascii=False)[:-1]
            f.write(f'{head}, "asks": [\n{asks}\n]}}' + (",\n" if i + 1 < len(cases) else "\n"))
        f.write("]\n")
    print(f"{a.out}: 녹화 {len(cases)} · 물음 {len(ASKS)}")


if __name__ == "__main__":
    main()
