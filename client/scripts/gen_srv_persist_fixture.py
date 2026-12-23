#!/usr/bin/env python3
"""Rust 서버의 저장 픽스처 — 정본이 실제로 쓴 상태 파일 넷의 글자와, `json.dumps` 의 숫자·글자 표기.

정본 서버 객체를 띄우지 않고 세워 저장 함수를 그대로 부른다. pid·fd·패널 이름은 박아 넣는다.

    python3 client/scripts/gen_srv_persist_fixture.py [--pytmux ..]
"""

import argparse
import json
import os
import random
import struct
import sys
import tempfile

OUT = os.path.join("crates", "server", "tests", "fixtures", "persist", "persist.json")

LINES = [
    "\x1b[1;38;5;196mred\x1b[0m plain \x1b[4;48;2;1;2;3mtrue\x1b[0m",
    "한글과 ❤️ 😀 e\u0301",
    '"quoted" \\back\\ /slash/ \x1b]8;;https://example.com/a?b=c\x1b\\link\x1b]8;;\x1b\\',
    "",
]


def _read(path):
    with open(path, encoding="utf-8", newline="") as f:
        return f.read()


def _pane(model, n, *, host=None, cols=40, rows=6, feed=b"", title="shell"):
    p = model.Pane(-1 if host else 4000 + n, -1 if host else 10 + n, cols, rows)
    p.host_pane_id = host
    p.pane_key = "%016x" % n
    p.title = title
    p.ingest(feed) if hasattr(p, "ingest") else p.feed(feed)
    return p


def _server(home):
    from pytmuxlib import model, protocol  # noqa: F401
    from pytmuxlib.server import Server
    srv = Server(os.path.join(home, "p.sock"))
    text = "\r\n".join(LINES * 4).encode()
    a = _pane(model, 1, host=7, feed=text, title="작업 \"하나\"")
    b = _pane(model, 2, host=8, feed=b"\x1b[?1049h\x1b[2J\x1b[3;5Halt screen\x1b[?1002h\x1b[?1006h"
                                    b"\x1b[>5u\x1b[?2004h\x1b[?25l", title="vim")
    c = _pane(model, 3, host=9, feed=b"$ ", title="shell")
    d = _pane(model, 4, cols=80, rows=24, feed=b"$ ls\r\n\x1b[>4;2m", title="local")
    s = model.Session("0", a)
    w = s.tabs[0].window
    w.root = model.Split("lr", a, model.Split("tb", b, c, 1 / 3), 0.5)
    for ch in (a, w.root.b):
        ch.parent = w.root
    for ch in (b, c):
        ch.parent = w.root.b
    w.active_pane = b
    w.zoomed = True
    w.sync = True
    s.tabs[0].name = "둘로"
    w2 = model.Window(d)
    w2.auto_rename = False
    t2 = model.Tab(1, "local", w2)
    t2.monitor_activity = t2.pinned = True
    s.tabs.append(t2)
    s.active_index, s.last_index = 1, 0
    srv.sessions["0"] = s
    return srv


def _json_cases(rng):
    floats = [0.0, -0.0, 1.0, 0.5, 0.1, 1 / 3, 1e15, 1e16, 123456789012345680.0, 1e-4, 1e-5, 1.5e-7,
              1e22, 1e100, 5e-324, 1.7976931348623157e308, 9007199254740993.0, -2.5e-10]
    while len(floats) < 400:
        f = struct.unpack("<d", struct.pack("<Q", rng.getrandbits(64)))[0]
        if f == f and abs(f) != float("inf"):
            floats.append(f)
    texts = ["".join(map(chr, range(0x30))), "\x7f\x80\x9f\u2028\ufeff\uffff", "한글 😀 \U0010ffff", "\\\"/"]
    ints = [0, -1, 2**31, 2**63 - 1, -(2**63), 2**64 - 1]
    # 실수는 비트로 싣는다 — 읽는 쪽의 십진 해석이 시험에 끼지 않게.
    return {"floats": [[struct.pack(">d", f).hex(), json.dumps(f)] for f in floats],
            "values": [json.dumps(v) for v in [*texts, ints, {}, [], [{}, [[]]], [None, True, False]]]}


def main():
    ap = argparse.ArgumentParser()
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    ap.add_argument("--pytmux", default=os.path.dirname(here))
    ap.add_argument("--out", default=os.path.join(here, OUT))
    args = ap.parse_args()
    sys.path.insert(0, os.path.abspath(args.pytmux))
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    with tempfile.TemporaryDirectory(prefix="gen-persist-") as home:
        # 정본 경로 함수가 사용자의 상태 디렉터리를 가리키지 않게 한다.
        os.environ["PYTMUX_HOME"] = home
        os.environ["PYTMUX_CONFIG"] = os.path.join(home, "config")
        open(os.environ["PYTMUX_CONFIG"], "w").close()
        srv = _server(home)
        for p in (srv.resume_state_path, srv.opts_path, srv.slots_path):
            if not os.path.abspath(p).startswith(os.path.abspath(home)):
                raise SystemExit(f"격리 실패: {p}")
        out = {"json": _json_cases(random.Random(1037))}

        layout = os.path.join(home, "layout.json")
        srv.save_layout(layout)
        out["layout"] = _read(layout)
        srv._save_slots({"둘로": srv._serialize_node(srv.sessions["0"].tabs[0].window.root)})
        out["slots"] = _read(srv.slots_path)
        if not srv.save_resume_state():
            raise SystemExit("정본이 재시작 파일을 못 썼다")
        out["resume"] = _read(srv.resume_state_path)

        srv._save_opts()
        out["opts"] = [_read(srv.opts_path)]
        srv.history_limit = 5000
        srv.window_size = "smallest"
        srv.remote_allowed_hosts = ["build-1", "집"]
        srv._save_opts()
        out["opts"].append(_read(srv.opts_path))
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    with open(args.out, "w", encoding="utf-8", newline="\n") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
        f.write("\n")
    print(f"{args.out}: {len(out['json']['floats'])} floats, resume {len(out['resume'])}자")


if __name__ == "__main__":
    main()
    # 정본이 띄운 배경 스레드가 끝나기를 기다리지 않는다.
    sys.stdout.flush()
    os._exit(0)
