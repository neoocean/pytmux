#!/usr/bin/env python3
"""Rust 서버의 IPC 픽스처 — 엔드포인트 문법·상태 파일 자리·파일 형식·상한을 정본에서 뽑는다.

`gen_endpoint_fixture.py` 는 **클라가 서버를 찾는** 후보를 뽑는다. 여기는 **서버가 여는** 자리다
(Unix 의 XDG 자리가 서로 다르다). 부수효과(디렉터리 만들기 · ACL)는 막고 규칙만 뽑는다. 경로는
구성요소 배열이다 — 구분자는 각 OS 가 붙인다.

    python3 client/scripts/gen_ipc_fixture.py [--pytmux ..]
"""

import argparse
import json
import os
import sys

OUT = os.path.join("crates", "server", "tests", "fixtures", "ipc", "ipc.json")
UID = 501
ENV = ("XDG_RUNTIME_DIR", "XDG_STATE_HOME", "LOCALAPPDATA", "PYTMUX_HOME", "HOME",
       "USERPROFILE", "HOMEDRIVE", "HOMEPATH")


def _parts(path):
    if path is None:
        return None
    # Windows 의 abspath 는 드라이브를 붙인다 — 규칙이 아니라 이 상자의 값이라 뗀다.
    path = os.path.splitdrive(path)[1]
    return [p for p in path.replace("\\", "/").split("/") if p]


def _utf8_stdout():
    """Windows 콘솔(cp949)에서 한글 요약을 찍다 죽지 않게(gen_endpoint_fixture 와 같다)."""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def _parse_cases(ipc):
    out = []
    for spec in ("tcp:127.0.0.1:0", "tcp:127.0.0.1:54321", "tcp:5000", "tcp:0", "tcp::5000",
                 "tcp:", "tcp:host:abc", "tcp:localhost:1", "tcp:work@127.0.0.1:0",
                 "tcp:a.b_c-1@127.0.0.1:7", "tcp:@127.0.0.1:0", "tcp:../x@127.0.0.1:0",
                 "tcp:.hidden@127.0.0.1:0", "tcp:a/b@127.0.0.1:0", "tcp:x@5000",
                 "tcp:" + "n" * 64 + "@127.0.0.1:0", "tcp:" + "n" * 65 + "@127.0.0.1:0",
                 "/tmp/pytmux-501/default.sock", "relative.sock"):
        case = {"spec": spec}
        try:
            kind = ipc.parse_endpoint(spec)
        except ValueError:
            case["error"] = True
        else:
            if kind[0] == "tcp":
                name = ipc.endpoint_name(spec)
                case["tcp"] = {"name": name, "host": kind[1], "port": kind[2],
                               "resolved": ipc.tcp_endpoint(name, kind[1], 4242)}
            else:
                case["unix"] = kind[1]
        out.append(case)
    return out


def _place_cases(ipc):
    out = []

    def run(name, *, windows, env, endpoint=None):
        keep = {k: os.environ.pop(k, None) for k in ENV}
        os.environ.update(env)
        ipc.IS_WINDOWS = windows
        try:
            ep = endpoint or ipc.default_endpoint()
            durable = ipc.durable_state_base(ep)
            out.append({
                "name": name, "windows": windows, "env": env,
                "endpoint": ep if ipc.is_tcp(ep) else _parts(ep),
                "explicit": endpoint is not None,
                "state_dir": _parts(ipc.default_state_dir()),
                "portfile": _parts(ipc.portfile_for(ep)),
                "token": _parts(ipc.token_path(ep)),
                "server_pid": _parts(ipc.server_pidfile(ep)),
                "startlock": _parts(ipc.state_base(ep) + ".server.startlock"),
                "cold": _parts(ipc.cold_reservation_path(ep)),
                "durable": _parts(durable),
            })
        finally:
            for k, v in keep.items():
                os.environ.pop(k, None)
                if v is not None:
                    os.environ[k] = v

    home = {"HOME": "/home/u", "USERPROFILE": "/home/u"}
    run("unix_xdg", windows=False, env={**home, "XDG_RUNTIME_DIR": "/run/user/501"})
    run("unix_xdg_state_home", windows=False,
        env={**home, "XDG_RUNTIME_DIR": "/run/user/501", "XDG_STATE_HOME": "/st"})
    run("unix_tmp", windows=False, env=dict(home))
    run("unix_home", windows=False,
        env={**home, "XDG_RUNTIME_DIR": "/run/user/501", "PYTMUX_HOME": "/ph"})
    run("unix_explicit", windows=False, env=dict(home), endpoint="/srv/x.sock")
    run("windows_local", windows=True, env={**home, "LOCALAPPDATA": "/lad"})
    run("windows_no_local", windows=True, env=dict(home))
    run("windows_home", windows=True,
        env={**home, "LOCALAPPDATA": "/lad", "PYTMUX_HOME": "/ph"})
    run("windows_named", windows=True, env={**home, "LOCALAPPDATA": "/lad"},
        endpoint="tcp:work@127.0.0.1:0")
    return out


def main():
    _utf8_stdout()
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    ap = argparse.ArgumentParser()
    ap.add_argument("--pytmux", default=os.path.join(here, ".."))
    ap.add_argument("--out", default=os.path.join(here, OUT))
    args = ap.parse_args()
    root = os.path.abspath(args.pytmux)
    if not os.path.isdir(root):
        sys.exit(f"pytmux 저장소를 못 찾았다: {root}")
    sys.path.insert(0, root)
    from pytmuxlib import ipc, protocol, serverio, serverpersist

    dims = []
    for raw in ("null", "0", "2", "3", "80", "2000", "2001", "-5", "79.9", "1e30", "-1e30",
                "99999999999999999999", "true", "false", '"120"', '" 90 "', '"1_00"', '"1__0"',
                '"+7"', '"12.5"', '""', '"abc"', "[]", "{}"):
        dims.append({"value": raw,
                     "out": protocol.clamp_dim(json.loads(raw), protocol.MIN_W,
                                               protocol.MAX_W, 80)})
    cells = []
    for raw in ('{"cw":9,"ch":18}', '{"cw":1,"ch":512}', '{"cw":0,"ch":18}', '{"cw":9,"ch":513}',
                '{"cw":9}', '{}', '{"cw":true,"ch":18}', '{"cw":9.0,"ch":18}', '{"cw":"9","ch":18}'):
        cells.append({"msg": raw, "out": serverio._cell_px_of(json.loads(raw))})

    real = (os.makedirs, os.chmod, getattr(os, "getuid", None), ipc._harden_win_acl,
            ipc._validate_state_dir, ipc.IS_WINDOWS)
    os.makedirs = os.chmod = lambda *a, **k: None
    os.getuid = lambda: UID
    ipc._harden_win_acl = ipc._validate_state_dir = lambda *a, **k: None
    try:
        parse, places = _parse_cases(ipc), _place_cases(ipc)
    finally:
        (os.makedirs, os.chmod, getuid, ipc._harden_win_acl, ipc._validate_state_dir,
         ipc.IS_WINDOWS) = real
        if getuid is None:
            del os.getuid
        else:
            os.getuid = getuid

    payload = {
        "_comment": "python3 client/scripts/gen_ipc_fixture.py 로 생성. 출처 = pytmuxlib/ipc.py · "
                    "protocol.py · serverio.py · serverpersist.py",
        "uid": UID,
        "parse": parse,
        "places": places,
        "clamp_dim": dims,
        "cell_px": cells,
        "limits": {
            "proto_version": protocol.PROTO_VERSION,
            "handshake_max_frame": protocol.HANDSHAKE_MAX_FRAME,
            "handshake_timeout": protocol.HANDSHAKE_TIMEOUT,
            "max_preauth": serverio._MAX_PREAUTH_CONNS,
            "max_caps": serverio._MAX_CAPS,
            "resume_gate": serverio.RESUME_GATE_TIMEOUT,
            "host_gate": serverio.HOST_GATE_TIMEOUT,
            "write_high_water": serverio._CLIENT_WRITE_HIGH_WATER,
            "write_timeout": serverio._CLIENT_WRITE_TIMEOUT,
            "evict_ask": serverpersist._EVICT_ASK_TIMEOUT,
            "keep_interval": serverpersist._ENDPOINT_KEEP_INTERVAL,
            "heal_min_gap": serverpersist._ENDPOINT_HEAL_MIN_GAP,
            "start_lock_wait": ipc.START_LOCK_WAIT,
            "cold_reservation_wait": ipc.COLD_RESERVATION_WAIT,
        },
    }
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as fp:
        json.dump(payload, fp, ensure_ascii=False, indent=1)
        fp.write("\n")
    print(f"{args.out} — 문법 {len(parse)} · 자리 {len(places)} · 치수 {len(dims)}")


if __name__ == "__main__":
    main()
