#!/usr/bin/env python3
"""Rust 서버 PTY 층(`crates/pty`)의 순수 규칙 픽스처 — 정본을 직접 불러 답을 뽑는다(pytmux-1032).

OS 를 부르는 것은 하나도 없다: 명령줄 잇기·쪼개기, PATH 보강, 번들 호스트의 DA1 걷기, 전경 명령
추정, 셸 이름, 패널 환경, 셸 argv, 시작 디렉터리. OS 분기는 `IS_WINDOWS` 를 갈아 끼워 두 벌 다
뽑으므로 어느 상자에서 돌려도 같은 파일이 나온다.

    python3 scripts/gen_pty_fixture.py [--pytmux ..] [--out <경로>]
"""

import argparse
import json
import os
import random
import shlex
import subprocess
import sys
import types

OUT = os.path.join("crates", "pty", "tests", "fixtures", "pty_canon.json")


def cmdline_cases(proc):
    joins = [
        ["a"], ["a b", "c"], [""], ["a", "", "b"], ['say "hi"'], ["C:\\dir\\"],
        ["C:\\a b\\"], ['\\"'], ['a\\\\"b c'], ["tab\there"], ["한글 경로\\", "x"],
        ["cmd.exe", "/c", 'echo "a b" & dir'], ["\\\\srv\\share\\", '"'],
        # pytmux-1077 — cmd.exe + `/s` + 플래그 + 따옴표 친 꼬리는 날것(`proc.win_cmdline`).
        ["C:\\W\\cmd.exe", "/s", "/k", '"echo hi"'],
        ["C:\\W\\cmd.exe", "/s", "/c", '""C:\\Program Files\\x.exe" -u "a b""'],
        ["C:\\Program Files\\cmd.exe", "/s", "/k", '"echo "a b"> "C:\\t\\b.txt""'],
        ["C:\\W\\pwsh.exe", "/s", "/c", '"echo hi"'],
    ]
    splits = [
        "", "   ", "a", '"a b" c', '"unterminated', 'a "b', 'x a\\\\\\"b', 'x a\\\\"b c"',
        'x "a""b"', 'x ""', 'x "" y', "x a\\b\\", 'x"y z" w', '  x\t y', 'x "한 글" 다',
    ]
    rnd = random.Random(1032)
    for _ in range(200):
        splits.append("".join(rnd.choice('ab \t\\\\""') for _ in range(rnd.randint(1, 14))))
        joins.append(["".join(rnd.choice('ab \t\\\\"') for _ in range(rnd.randint(0, 6)))
                      for _ in range(rnd.randint(1, 4))])
    return ([{"argv": a, "line": proc.win_cmdline(a)} for a in joins],
            [{"line": s, "argv": proc.split_win_cmdline(s)} for s in splits])


def merge_cases(merge_path):
    pairs = [
        ("", "A;B"), ("A", ""), ("C:\\Win;C:\\x\\", "c:\\WIN\\;C:\\X;D:\\new;d:\\NEW\\"),
        (";;A;;", ";B;;A/"), ("A;a", "b;B"),
    ]
    return [{"cur": c, "extra": e, "out": merge_path(c, e)} for c, e in pairs]


def strip_cases(conpty):
    """늦은 핸드셰이크 걷기 — 조각마다 나온 바이트와 그 뒤의 상태."""
    e = "\x1b"
    runs = [
        [f"{e}[1t{e}[c{e}[?1004h{e}[?9001h", f"{e}[c"],
        [f"{e}[0chello", f"{e}[c"],
        ["plain", f"{e}[?9001h{e}[c", f"{e}[c"],
        [f"{e}[c{e}[0c{e}[?9001h"],
        ["x" * 4096, f"{e}[c"],
        ["x" * 4095, "y", f"{e}[c"],
        ["", f"{e}[", "c"],
    ]
    out = []
    for run in runs:
        cp = conpty._ConPty.__new__(conpty._ConPty)
        cp._hs_strip, cp._hs_seen = True, 0
        steps = []
        for chunk in run:
            # 제품의 read() 와 같은 갈림: 꺼졌으면 그대로 지나간다.
            data = chunk.encode()
            got = cp._strip_handshake(data) if cp._hs_strip else data
            steps.append({"in": chunk, "out": got.decode(), "active": cp._hs_strip})
        out.append(steps)
    return out


def table_cases(proc):
    tables = [
        [(1, 0, "init"), (10, 1, "cmd.exe")],
        [(10, 1, "cmd.exe"), (11, 10, "ssh.EXE"), (12, 10, "node.exe"), (13, 12, "git.exe")],
        [(10, 1, "cmd.exe"), (11, 10, "a.exe"), (12, 10, "b.exe"), (13, 10, "c")],
        [(10, 12, "loop.exe"), (11, 10, "x.exe"), (12, 11, "y.exe")],
        [(10, 1, ".exe")], [(10, 1, "")], [(10, 1, "한글.exe")],
    ]
    rnd = random.Random(7)
    for _ in range(30):
        n = rnd.randint(2, 12)
        tables.append([(10 + i, rnd.randint(9, 9 + n), f"P{i}.exe") for i in range(n)])
    out = []
    real = proc._win_proc_table
    windows, proc.IS_WINDOWS = proc.IS_WINDOWS, True
    try:
        for rows in tables:
            exe_of, children = {}, {}
            for pid, ppid, name in rows:
                exe_of[pid] = name
                children.setdefault(ppid, []).append(pid)
            proc._win_proc_table = lambda t=(exe_of, children): t
            for root in (10, 99):
                names = proc.tree_command_names(root)
                out.append({"rows": rows, "root": root,
                            "deepest": proc.foreground_command(root),
                            "names": None if names is None else sorted(names)})
    finally:
        proc._win_proc_table, proc.IS_WINDOWS = real, windows
    return out


def with_environ(env, fn):
    keep = dict(os.environ)
    try:
        os.environ.clear()
        os.environ.update(env)
        return fn()
    finally:
        os.environ.clear()
        os.environ.update(keep)


def server_cases(serverpty, servertree):
    mixin = serverpty.ServerPtyMixin
    # 다른 모듈의 몫(ssh 래퍼 · 기능)은 «더하는 것이 하나 있다» 로만 흉내낸다.
    serverpty.sshwrap.panel_env = lambda env, _dir: env.update(LC_PYTMUX="1")
    serverpty.featurecalls_life.pane_env = lambda _s, env, _k: env.update(ADDED="yes")
    serverpty.featurecalls_life.shell_launch = lambda _s, argv, _e: argv
    serverpty.ipc.default_state_dir = lambda: "/state"
    serverpty.ipc.pytmux_home = lambda: os.environ.get("PYTMUX_HOME")

    def server(device):
        s = types.SimpleNamespace(resolved_endpoint="tcp:127.0.0.1:4321", issue_device_id=device)
        s._panel_env = lambda key=None: mixin._panel_env(s, key)
        return s

    base = {"PATH": "C:\\Win", "TERM": "dumb", "LINES": "9", "COLUMNS": "9", "KEEP": "1",
            "PYTMUX": "old", "PYTMUX_PANE_REF": "stale", "PYTMUX_DEVICE_ID": "stale"}
    envs = []
    for extra, reg, device, key in (
            ({}, "", None, None), ({}, "c:\\win;D:\\tools", "dev", None),
            ({}, "", None, "0011223344556677"), ({}, "", "dev", "0011223344556677"),
            ({"PYTMUX_HOME": "/home/p"}, "D:\\t", "dev", "0011223344556677")):
        serverpty.registry_path = lambda reg=reg: reg
        env = {**base, **extra}
        got = with_environ(env, lambda: mixin._panel_env(server(device), key))
        envs.append({"env": env, "registry": reg, "device": device, "key": key,
                     "home": extra.get("PYTMUX_HOME"), "out": got})
    serverpty.registry_path = lambda: ""

    shells = []
    real = serverpty.pty_backend.IS_WINDOWS
    try:
        for windows in (True, False):
            serverpty.pty_backend.IS_WINDOWS = windows
            for env in ({}, {"COMSPEC": "C:\\W\\cmd.exe"},
                        {"COMSPEC": "C:\\W\\cmd.exe", "PYTMUX_SHELL": "pwsh.exe"},
                        {"PYTMUX_SHELL": "", "COMSPEC": ""},
                        {"SHELL": "/bin/zsh"}, {"SHELL": "/opt/my shell/it's"}):
                for cmd, keep in ((None, False), ("", False), ("ls -la", False), ("ls -la", True)):
                    def run():
                        s = server(None)
                        # 부르는 쪽(new_window)이 하는 일: POSIX 는 문자열로, Windows 는 /k 로 남긴다.
                        line = mixin._cmd_then_shell(s, cmd) if keep and cmd else cmd
                        return mixin._shell_argv_env(s, line, keep_shell=keep)[0]
                    shells.append({"windows": windows, "env": env, "cmd": cmd, "keep": keep,
                                   "argv": with_environ(env, run)})
    finally:
        serverpty.pty_backend.IS_WINDOWS = real

    tree = next(v for v in vars(servertree).values()
                if isinstance(v, type) and "_resolve_start_cwd" in vars(v))
    pane = types.SimpleNamespace()
    sess = types.SimpleNamespace(active_window=types.SimpleNamespace(active_pane=pane))
    fake = types.SimpleNamespace(_pane_cwd=lambda _p: "<pane>")
    dirs = [{"setting": v, "out": tree._resolve_start_cwd(fake, sess, v)}
            for v in (None, "", " current ", "CURRENT", "pane_current_path", "/a/b", " /a b ")]
    home = os.path.expanduser("~")
    if tree._resolve_start_cwd(fake, sess, "Home") != home:
        sys.exit("home 규칙이 바뀌었다")
    dirs.append({"setting": "Home", "out": "<home>"})
    dirs.append({"setting": "~", "out": "<home>"})
    return envs, shells, dirs


def main():
    for s in (sys.stdout, sys.stderr):
        if hasattr(s, "reconfigure"):
            s.reconfigure(encoding="utf-8", errors="replace")
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    ap = argparse.ArgumentParser()
    ap.add_argument("--pytmux", default=os.path.join(here, ".."))
    ap.add_argument("--out", default=os.path.join(here, OUT))
    args = ap.parse_args()
    root = os.path.abspath(args.pytmux)
    if not os.path.isdir(root):
        sys.exit(f"pytmux 저장소를 못 찾았다: {root}")
    sys.path.insert(0, root)
    from pytmuxlib import conpty, proc, serverpty, servertree

    join, split = cmdline_cases(proc)
    quotes = ["", "a", "a b", "it's", "/bin/zsh", "$x", "한", "a@%+=:,./-_b"]
    names = sorted(proc.SHELL_FG_NAMES) + ["/bin/ZSH", "PowerShell", "vim", "", "/", "bash5"]
    envs, shells, dirs = server_cases(serverpty, servertree)
    payload = {
        "_comment": "python3 scripts/gen_pty_fixture.py 로 생성. 출처 = pytmuxlib 의 proc · conpty ·"
                    " serverpty · servertree.",
        "join": join,
        "split": split,
        "merge_path": merge_cases(serverpty.merge_path),
        "strip": strip_cases(conpty),
        "table": table_cases(proc),
        "quote": [{"in": q, "out": shlex.quote(q)} for q in quotes],
        "shell_name": [{"in": n, "out": proc.is_shell_name(n)} for n in names],
        "panel_env": envs,
        "shell_argv": shells,
        "start_dir": dirs,
    }
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as fp:
        json.dump(payload, fp, ensure_ascii=False, indent=1)
        fp.write("\n")
    print(f"{args.out} — 표 {len(payload) - 1}개")


if __name__ == "__main__":
    main()
