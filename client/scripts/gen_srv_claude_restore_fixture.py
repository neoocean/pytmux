#!/usr/bin/env python3
"""서버 Claude 의 되살리기 · 편집기 통로 · 제목 표지 · 원격 이슈 지시 픽스처.

정본 함수를 직접 불러 기대값을 뽑는다. `client/crates/server/tests/claude_restore.rs` 가 읽는다.
난수는 씨앗을 고정했고, 경로는 `{ROOT}` 로 적는다 — 다시 돌려도 같은 파일이 나온다.
"""
import argparse
import asyncio
import contextlib
import copy
import json
import os
from pathlib import Path
import random
import sys
import tempfile
from types import SimpleNamespace

sys.dont_write_bytecode = True
client = Path(__file__).resolve().parents[1]
parser = argparse.ArgumentParser()
parser.add_argument("--pytmux", type=Path, default=client.parent)
sys.path.insert(0, str(parser.parse_args().pytmux))

from pytmuxlib import claude, issue_focus, issue_focus_remote as remote, issue_focus_win  # noqa: E402
from pytmuxlib.claude import exact_helper as helper, exactedit as ex, issuehook, resume  # noqa: E402
from pytmuxlib.claude import sessionrestore as sr  # noqa: E402

rng = random.Random(1041)


# ---- 편집기 통로 -------------------------------------------------------------

def exact_words():
    texts = ["", "\n", "\r\n", "Q\n", "Q\n\n", "Q\r\n", "Q\r\n\r\n", "Q\n\r\n", "A\nB\n", "A \n", "\n\n", "가\n", "Q\r"]
    names = ["claude-prompt-1.md", "claude-prompt-.md", "/t/claude-prompt-a-B9.md", "claude-prompt-a_b.md",
             "x-claude-prompt-1.md", "claude-prompt-1.md.bak", "claude-prompt-" + "a" * 64 + ".md",
             "claude-prompt-" + "a" * 65 + ".md", "COMMIT_EDITMSG", "", "claude-prompt-가.md", "/t/claude-prompt-1.md/"]
    commands = ['vim', '"C:\\Program Files\\x y\\Code.exe" --wait', 'C:\\dir\\x.exe -a "b c"', '""', 'a "" b',
                'a\\"b', '"a\\\\" b', "'a b' c", "a 'b", 'a "b', '"a""b" c', '  a\tb  ', '\\\\srv\\share\\e.exe', '']
    commands += ["".join(rng.choices('ab "\\\t\'', k=rng.randint(1, 12))) for _ in range(300)]
    editors = [(None, None), ("", " "), (" vim -f ", "nano"), ("", "nano"), ("'x y' z", None), ('""', None)]

    def real(pair):
        env = {k: v for k, v in zip((helper.ENV_REAL, "EDITOR"), pair) if v is not None}
        return helper.real_argv(env, [])

    split = [[c, nt, helper.split_command(c, nt)] for c in commands for nt in (True, False)]
    # 기본 편집기와 나누는 규칙은 플랫폼마다 다르다. 둘 다 같은 답인 것만 싣는다.
    return {
        "reads": [[t, helper.claude_reads(t)] for t in texts],
        "names": [[n, helper.is_claude_prompt_path(n)] for n in names],
        "split": split,
        "editor": [[*p, real(p)] for p in editors if any(v and v.strip() for v in p) and "'" not in str(p[0])],
    }


class Clock:
    now = 0.0

    def monotonic(self):
        return self.now


@contextlib.contextmanager
def exact_world(root, body, dead=()):
    """정본 엔진을 가짜 시계와 가짜 패널 셋 위에 세운다. `dead` 의 패널은 쓰기가 `OSError` 다."""
    clock, timers, said = Clock(), [], []

    def later(delay, fn, *args):
        entry = [clock.now + delay, fn, args, True]
        timers.append(entry)
        return SimpleNamespace(cancel=lambda: entry.__setitem__(3, False))

    async def send(to, msg):
        said.append([to.id, copy.deepcopy(msg)])

    def run(coro, *_):
        try:
            coro.send(None)
        except StopIteration as done:
            return done.value
        raise AssertionError("멈추면 안 된다")

    def write(pane):
        def to(data):
            if pane in dead:
                raise OSError("닫힌 PTY")
            said.append(["key", data.decode()])
        return to

    panes = [SimpleNamespace(id=i, pane_key=f"k{i}", pty=SimpleNamespace(write=write(i))) for i in (1, 2, 3)]
    server = SimpleNamespace(claude_edit_exact=True, _exact_armed={"k1", "k2"}, _send_to=send, _spawn=run)
    sess = SimpleNamespace(tabs=[SimpleNamespace(window=SimpleNamespace(panes=lambda: panes))])
    clients = [SimpleNamespace(id=1, remote_view=None), SimpleNamespace(id=2, remote_view=None),
               SimpleNamespace(id=3, remote_view="x")]
    (root / "claude-prompt-1.md").write_bytes(body.encode())
    real = ex.asyncio, ex.time
    ex.asyncio = SimpleNamespace(get_running_loop=lambda: SimpleNamespace(call_later=later))
    ex.time = clock
    try:
        yield SimpleNamespace(clock=clock, timers=timers, said=said, run=run, panes=panes, server=server, sess=sess,
                              clients=clients)
    finally:
        ex.asyncio, ex.time = real


def fire(w, now):
    """시계를 `now` 로 옮기고 그때까지의 기한을 차례로 돌린다."""
    w.clock.now = now
    for t in sorted((t for t in w.timers if t[3] and t[0] <= now), key=lambda t: t[0]):
        t[3] = False
        t[1](*t[2])
    w.said.sort(key=lambda s: json.dumps(s, sort_keys=True))


def exact_scenes(root):
    """맡기기 · 가져가기 · 끝내기 · 기한을 섞어 돌리고 오간 것을 전부 적는다."""
    path = "{ROOT}/claude-prompt-1.md"
    bodies = ["buffer\n", "\ufeffx", "끝\n\n"]
    out = []
    for n in range(60):
        body = bodies[n % len(bodies)]
        steps, token = [], {}
        with exact_world(root, body) as w:
            clock, said, run, panes, server, clients, sess = w.clock, w.said, w.run, w.panes, w.server, w.clients, w.sess
            for _ in range(14):
                said.clear()
                op = rng.choice(["start", "start", "start", "claim", "claim", "claim", "done", "done", "tick", "gone", "key"])
                pane = rng.choice([1, 1, 1, 2])
                live = [int(k[1:]) for k, j in ex._jobs(server).items() if j.claimed]
                if live and rng.random() < 0.5:
                    op, pane = "done", rng.choice(live)
                if op == "start":
                    pane = rng.choice([1, 1, 1, 1, 2, 3, 9, True, "1"])
                    msg = {"op": rng.choice(["read", "read", "write", "write", "write", "eat", None]), "req": rng.choice([7, 8, None, True, "x"]),
                           "pane": pane}
                    if msg["op"] == "write":
                        msg["text"] = rng.choice(["new", "new\n", "n\n\n", None, 3, "한글"])
                        msg["expect"] = rng.choice([None, "old", "old", 1])
                    who = rng.choice([1, 1, 1, 2, 3])
                    run(ex.start(server, clients[who - 1], sess, copy.deepcopy(msg)))
                    step = ["start", who, msg]
                elif op == "claim":
                    p = rng.choice([path, path, path, "/x/COMMIT_EDITMSG", None])
                    msg = {"op": "claim", "path": p}
                    sent = {**msg, "path": p.replace("{ROOT}", str(root)) if p else p}
                    said.append(ex.handle_request(server, f"k{pane}", sent))
                    job = said[-1].get("job")
                    if job and "job_token" in job:
                        token[pane], job["job_token"] = job["job_token"], "TOKEN"
                    step = ["ask", pane, msg]
                elif op == "done":
                    good = rng.random() < 0.8
                    msg = {"op": "done", "job_token": "TOKEN" if good else "bad", "result": rng.choice(["ok", "ok", "changed", "failed", None])}
                    sent = {**msg, "job_token": token.get(pane, "none") if good else "bad"}
                    said.append(ex.handle_request(server, f"k{pane}", sent))
                    step = ["ask", pane, msg]
                elif op == "tick":
                    fire(w, clock.now + rng.choice([0.5, 1.9, 2.0, 5.0, 31.0]))
                    step = ["tick", clock.now]
                elif op == "gone":
                    ex.forget_client(server, clients[0])
                    step = ["gone", 1]
                else:
                    data = rng.choice([b"a\x07", b"\x07", b"\x1b]11;x\x07", b"abc"])
                    ex.user_input(server, panes[pane - 1], data)
                    step = ["key", pane, data.decode()]
                steps.append([step, copy.deepcopy(said)])
        out.append({"file": body, "steps": steps})
    return out


def exact_unwritten(root):
    """`Ctrl+G` 를 못 쓰는 셸. 정본은 기한을 안 기다리고 거절하며 일도 흔적도 안 남긴다."""
    path = "{ROOT}/claude-prompt-1.md"
    plan = [["start", 1, {"op": "read", "req": 7, "pane": 1}], ["ask", 1, {"op": "claim", "path": path}],
            ["start", 2, {"op": "write", "req": 8, "pane": 1, "text": "new", "expect": None}],
            ["start", 1, {"op": "read", "req": 9, "pane": 2}], ["start", 1, {"op": "read", "req": 10, "pane": 1}],
            ["tick", 1.0], ["ask", 2, {"op": "claim", "path": path}], ["tick", 2.5], ["ask", 1, {"op": "claim", "path": path}],
            ["tick", 6.0], ["start", 2, {"op": "read", "req": 11, "pane": 1}]]
    steps = []
    with exact_world(root, "buffer\n", dead={1}) as w:
        for step in plan:
            w.said.clear()
            if step[0] == "start":
                w.run(ex.start(w.server, w.clients[step[1] - 1], w.sess, copy.deepcopy(step[2])))
            elif step[0] == "ask":
                w.said.append(ex.handle_request(w.server, f"k{step[1]}", {**step[2], "path": path.replace("{ROOT}", str(root))}))
                job = w.said[-1].get("job")
                if job and "job_token" in job:
                    job["job_token"] = "TOKEN"
            else:
                fire(w, step[1])
            steps.append([step, copy.deepcopy(w.said)])
    return {"file": "buffer\n", "dead": [1], "steps": steps}


# ---- 훅과 은퇴 정리 -----------------------------------------------------------

def retire(root):
    """`이름: 내용` 의 나무에서 무엇이 지워지고 무엇이 남나."""
    out = []
    for n, files in enumerate([
            {}, {"bin/claude": "x", "sl/a.json": "1", "titled/b": "", "settings.json": "python ccbridge.py", "namesync.json": "{}",
                 "issue-lifecycle.json": "{}"},
            {"bin/claude": "x", "bin/other": "x", "settings.json": '{"mine":1}'}, {"namesync.json": "{}"}]):
        cc = root / f"cc{n}"
        for name, body in files.items():
            (cc / name).parent.mkdir(parents=True, exist_ok=True)
            (cc / name).write_text(body, encoding="utf-8")
        gone = issuehook.retire_statusline_bridge(str(cc))
        left = sorted(p.relative_to(cc).as_posix() for p in cc.rglob("*") if p.is_file())
        out.append([files, gone, left])
    return out


# (`titles()` — SessionStart 훅의 `OSC 777 pytmux;cc-title` 표식 판정 — 은 그것을 읽던 이름 동기화와
#  함께 pytmux-1056 에서 걷었다.)


# ---- 되살리기 ---------------------------------------------------------------

ARGS = [[], ["--model=sonnet[1m]", "--effort", "high", "--bad=x", "--model", "bad;v"], ["--permission-mode", "plan", "글", "--model"],
        ["--dangerously-skip-permissions", "--", "--model", "x"], ["--dangerously-skip-permissions=1", "--allow-dangerously-skip-permissions"],
        ["--model", "--effort", "low"], ["--model", "-x", "--effort", "max"], [3, "--model", 4, "--effort=lo w"], ["--model="]]


def resumes():
    ids = ["a-1", " a.b_c ", "-a", "", "a b", "a;b", "가", 3, None, "a\n"]
    return {"ids": [[i, resume.resume_session_id(i)] for i in ids],
            "args": [[a, resume.sanitize_resume_args(a)] for a in ARGS],
            "commands": [[i, a, resume.resume_command(i, args=a)] for i in ("a-1", "a;b") for a in ARGS]}


def argvs():
    cases = [[], ["claude"], ["C:\\x\\Claude.EXE", "-r"], ["/h/.local/share/claude/versions/2.1.3"], ["/h/claude/versions/2.1"],
             ["/h/claude/versions/2.1.3a"], ["node", "/x/claude-code/cli.js"], ["node.exe", "C:\\x\\Claude-Code\\cli.js"], ["node"],
             ["node", "x.js", "/claude-code/"], ["bun", "/a/claude-code/b"], ["claudex"], ["bash", "claude"], ["claude/versions/1.2.3"]]
    return [[a, sr._claude_argv(a)] for a in cases]


def lines(root):
    """인자를 못 읽은 프로세스는 `ps` 가 보여 주는 한 줄로 가린다. 읽은 것은 그 줄을 안 본다."""
    cases = [[[], "claude --model opus"], [[], "/h/.local/share/claude/versions/2.1.3 --resume x"], [[], "node /x/claude-code/cli.js"],
             [[], "'/a b/claude' -r"], [[], '"C:\\x\\claude.exe" -r'], [[], "C:\\x\\claude.exe"], [[], "node.exe 'C:\\x\\Claude-Code\\cli.js'"],
             [[], "claude\\ code"], [[], "claude\t-r\n"], [[], "bash claude"], [[], "-zsh"], [[], "claude 'x"], [[], 'node "/x/claude-code/'],
             [[], ""], [[], "  "], [[], None], [["python", "x"], "claude"], [["claude"], None], [["bash"], "claude 'x"]]

    def scan(n, argv, shown):
        config = root / f"lines{n}"
        (config / "sessions").mkdir(parents=True)
        shells = {"k0": 10, "k1": 11}
        parents = {20: 10, 21: 11, 22: 10, 23: 11}
        births = dict.fromkeys(parents)
        files = {f"{pid}.json": json.dumps({"pid": pid, "sessionId": f"s{pid}", "cwd": "/w", "startedAt": 5}) for pid in parents}
        for name, body in files.items():
            (config / "sessions" / name).write_text(body, encoding="utf-8")
        sr.proc.command_line = shown.get
        sources = sr.Sources(config, parents=lambda: parents, alive=births.__contains__, birth=births.get, argv=argv.__getitem__,
                             cwd=lambda pid: f"/cwd/{pid}" if pid % 2 else None)
        found, cwds = sr.Scanner(sources).scan(shells, False)
        return {"files": files, "shells": shells, "parents": sorted(parents.items()), "births": sorted(births.items()),
                "argv": sorted(argv.items()), "lines": sorted(shown.items()), "retained": False, "claude": found, "cwd": cwds}

    real = sr.proc.command_line
    try:
        judged = []
        for argv, line in cases:
            sr.proc.command_line = lambda pid, line=line: line
            judged.append([argv, line, sr._command_is_claude(1, argv)])
        scans = [scan(0, {20: [], 21: [], 22: ["python", "x"], 23: []}, {20: "claude --model opus", 21: "bash claude", 22: "claude"}),
                 scan(1, {20: [], 21: [], 22: [], 23: []},
                      {20: "claude 'x", 21: "node /x/claude-code/cli.js --effort high", 22: "'/a b/claude' -r", 23: ""}),
                 scan(2, {20: ["claude", "--model", "opus"], 21: [], 22: [], 23: []}, {})]
    finally:
        sr.proc.command_line = real
    return {"judge": judged, "scan": scans}


def records():
    def pane(**kw):
        return {"type": "pane", "title": "t", "cwd": "/w", "key": "k1", "claude": {"id": "s1", "cwd": "/w", "args": ["--model", "x"]}, **kw}

    def split(**kw):
        return {"type": "split", "orient": "lr", "ratio": 0.5, "a": pane(), "b": pane(key="k2", claude=None), **kw}

    def tab(root, **kw):
        return {"name": "n", "auto_rename": True, "pinned": False, "root": root, **kw}

    def whole(*tabs, **kw):
        return {"version": 1, "sessions": [{"name": "s", "active_index": 1, "tabs": list(tabs), **kw}]}

    near = pane()
    for _ in range(40):
        near = split(a=near)
    roots = [pane(), split(), split(ratio=0), split(ratio=1), split(ratio=True), split(ratio="x"), split(orient="x"), split(b=None),
             pane(content="x"), pane(title=3), pane(cwd="a\0b"), pane(cwd=""), pane(key="a b"), pane(claude={"id": "x;y"}),
             pane(claude={"id": "s2", "cwd": 3, "args": "x"}), pane(type="x"), near, None]
    cases = [whole(tab(r), tab(pane(key="z"))) for r in roots]
    cases += [None, [], {}, {"version": 2, "sessions": []}, {"version": True, "sessions": []}, {"version": 1.0, "sessions": []},
              {"version": 1, "sessions": {}}, {"version": 1, "sessions": [3, {"name": ""}, {"name": "x", "tabs": 3}]},
              whole(tab(pane(), name=3), tab(pane(), auto_rename=1, pinned=True), active_index=1), whole(tab(pane()), active_index=True),
              whole(tab(pane()), active_index=-1), whole(tab(pane(claude=None))), whole(3, tab(pane()))]
    return [[c, sr._safe_record(copy.deepcopy(c))] for c in cases]


def scans(root):
    """세션 파일과 프로세스 표를 난수로 짓는다."""
    out = []
    for n in range(80):
        config = root / f"scan{n}"
        (config / "sessions").mkdir(parents=True)
        shells = {f"k{i}": 10 + i for i in range(rng.randint(0, 3))}
        parents, births, argv, files = {}, {}, {}, {}
        for pid in range(20, 20 + rng.randint(0, 6)):
            parents[pid] = rng.choice([1, 0, *shells.values(), *range(20, 26)])
            if rng.random() < 0.9:
                births[pid] = rng.choice(["5", "5", "5", "6", None])
            argv[pid] = rng.choice([["claude", "--model", "opus"], ["claude"], ["python", "x"], ["node", "/x/claude-code/c.js", "--effort=high"]])
            rec = {"pid": pid, "sessionId": f"s{pid}", "cwd": rng.choice(["/w", "", None]), "kind": "interactive", "startedAt": 5, "procStart": "5"}
            for key, value in [("kind", "sdk"), ("pid", pid + 1), ("sessionId", "a b"), ("procStart", ""), ("procStart", 5), ("pid", str(pid))]:
                if rng.random() < 0.07:
                    rec[key] = value
            if rng.random() < 0.1:
                del rec["kind"]
            files[f"{pid}.json"] = "{" if rng.random() < 0.05 else json.dumps(rec)
        if rng.random() < 0.2:
            parents[21] = 22
            parents[22] = 21
        if rng.random() < 0.3:
            files["021.json"] = files["x.json"] = files["20.txt"] = json.dumps({"pid": 21, "sessionId": "no"})
        if shells and rng.random() < 0.2:
            # `exec claude`: 셸의 자리에 그대로 선다.
            births[10], argv[10] = "5", ["claude"]
            files["10.json"] = json.dumps({"pid": 10, "sessionId": "exec", "startedAt": 5, "procStart": "5"})
        for name, body in files.items():
            (config / "sessions" / name).write_text(body, encoding="utf-8")
        sources = sr.Sources(config, parents=lambda: parents, alive=births.__contains__, birth=births.get, argv=argv.__getitem__,
                             cwd=lambda pid: f"/cwd/{pid}" if pid % 2 else None)
        retained = rng.random() < 0.5
        found, cwds = sr.Scanner(sources).scan(shells, retained)
        out.append({"files": files, "shells": shells, "parents": sorted(parents.items()), "births": sorted(births.items()),
                    "argv": sorted(argv.items()), "retained": retained, "claude": found, "cwd": cwds})
    return out


def prepares(root):
    config = root / "config"
    (root / "work").mkdir()
    (root / "other").mkdir()
    user = {"type": "user", "message": {"content": "hi"}}
    logs = {"ok": [{"type": "x", "cwd": "{ROOT}/other"}, {"cwd": "{ROOT}/work"}, user], "fallback": [user], "robot": [{"cwd": "{ROOT}/work"}],
            "empty": [{"type": "user", "message": {"content": ""}}], "gone": [{"cwd": "{ROOT}/none"}, user], "broken": ["{", 3, user],
            "late": [user, {"cwd": "{ROOT}/other"}]}
    (config / "projects" / "any").mkdir(parents=True)
    files = {}
    for sid, lines in logs.items():
        text = "\n".join(li if isinstance(li, str) else json.dumps(li) for li in lines)
        files[f"{sid}.jsonl"] = text
        (config / "projects" / "any" / f"{sid}.jsonl").write_text(text.replace("{ROOT}", root.as_posix()), encoding="utf-8")

    def pane(sid, cwd="{ROOT}/work"):
        return {"type": "pane", "title": "t", "cwd": cwd, "key": sid, **({"claude": {"id": sid, "cwd": cwd, "args": []}} if sid else {})}

    def tab(root_):
        return {"name": "n", "auto_rename": False, "pinned": True, "root": root_}

    names = [*logs, "missing"]
    data = {"version": 1, "sessions": [
        {"name": "one", "active_index": 2, "tabs": [tab(pane(s)) for s in names]},
        {"name": "two", "active_index": 0, "tabs": [tab(pane("robot")), tab({"type": "split", "orient": "tb", "ratio": 0.3, "a": pane("gone"),
                                                                             "b": {"type": "split", "orient": "lr", "ratio": 0.6, "a": pane("ok"), "b": pane(None, "{ROOT}/none")}})]},
        {"name": "three", "active_index": 0, "tabs": [tab(pane("fallback", None))]}]}
    placed = json.loads(json.dumps(data).replace("{ROOT}", root.as_posix()))
    skipped = []
    got = sr._prepare_restore(SimpleNamespace(read=lambda: placed), config, skipped)
    want = [{"name": name, "active_index": next(i for i, t in enumerate(tabs) if t["active"]),
             "tabs": [{k: v for k, v in t.items() if k != "active"} for t in tabs]} for name, tabs in got]
    want = json.loads(json.dumps(want).replace(root.as_posix(), "{ROOT}"))
    return {"files": files, "data": data, "want": want, "skipped": skipped}


def books():
    """패널이 생기고 접히고 옮겨 다니는 동안 장부가 무엇을 적나."""
    out = []
    for _ in range(50):
        clock = Clock()
        engine = object.__new__(sr.SessionRestore)
        panes = []
        server = SimpleNamespace(_spawn=lambda coro, *_: coro.close(), _log_error=lambda *a, **k: None,
                                 _all_panes=lambda: [SimpleNamespace(pane_key=k, pty=SimpleNamespace(client=HOST if hosted(k) else None)) for k in panes])
        engine.server, engine.sources = server, SimpleNamespace(now=lambda: clock.now)
        engine.tabs, engine.tracked, engine._lost_host_keys, engine._missing_shells = {}, {}, set(), {}
        engine._forget_generation, engine._forget_task, engine._emptied_by_failure = 0, None, False
        serial = [0]

        def leaf():
            serial[0] += 1
            key = f"p{serial[0]}"
            return {"type": "pane", "key": key, "pid": 1, "title": key, "cwd": None, "host": id(HOST) if hosted(key) else None}

        def grow(depth):
            if depth and rng.random() < 0.6:
                return {"type": "split", "orient": rng.choice(["lr", "tb"]), "ratio": rng.choice([0.25, 0.5]), "a": grow(depth - 1), "b": grow(depth - 1)}
            return leaf()

        tabs = {w: [rng.choice(["s", "t"]), grow(3)] for w in range(1, 4)}

        def shot():
            made = {w: sr.SavedTab(w, s, w, w == 2, f"tab{w}", w == 1, w == 3, copy.deepcopy(r)) for w, (s, r) in tabs.items()}
            panes[:] = [p["key"] for t in made.values() for p in sr._leaves(t.root)]
            return made

        def wire(made):
            def strip(p):
                return {"type": "pane", "title": p["key"], "hosted": p["host"] is not None}
            return [[t.wid, t.session, sr._map_tree(t.root, strip)] for t in made.values()]

        steps, seen = [], {}
        if rng.random() < 0.3:
            now = shot()
            engine.tabs = shot()
            keys = [k for k in panes if rng.random() < 0.5]
            data = {"sessions": [{"tabs": [{"root": {"type": "pane", "key": k, "claude": {"id": f"old-{k}", "cwd": None, "args": []}}} for k in keys + ["dead"]]}]}
            sr._capture, real = (lambda _: now), sr._capture
            engine.adopt(data)
            sr._capture = real
            steps.append([["adopt", keys + ["dead"], wire(now)], engine.payload(), engine._forget_generation])
        for _ in range(16):
            op = rng.choice(["scan"] * 6 + ["kill", "kill", "move", "forget", "tab", "session", "lost", "emptied"])
            made = shot()
            step = [op]
            if op in ("kill", "move") and panes:
                key = rng.choice(panes)
                w = next(w for w, (_, r) in tabs.items() if any(p["key"] == key for p in sr._leaves(r)))
                moved = next(p for p in sr._leaves(tabs[w][1]) if p["key"] == key)
                left = sr._map_tree(tabs[w][1], lambda p: p if p["key"] != key else None)
                if op == "move" and len(tabs) > 1 and left:
                    to = rng.choice([t for t in tabs if t != w])
                    tabs[to][1] = {"type": "split", "orient": "lr", "ratio": 0.5, "a": tabs[to][1], "b": moved}
                    tabs[w][1] = left
                elif left:
                    tabs[w][1] = left
                else:
                    del tabs[w]
                continue
            if op == "forget" and panes:
                keys = rng.sample(panes, 1)
                step += [keys, None, None, list(panes)]
                engine.forget([SimpleNamespace(pane_key=k) for k in keys])
            elif op == "tab":
                w = rng.randint(1, 3)
                step = ["forget", [], w, None, list(panes)]
                engine.forget([], tabs=(w,))
            elif op == "session":
                step = ["forget", [], None, "t", list(panes)]
                engine.forget([], session="t")
            elif op == "lost":
                step.append([k for k in panes if hosted(k)])
                engine.on_host_lost(HOST)
            elif op == "emptied":
                step.append(engine.restore_emptied_server())
            else:
                clock.now += rng.choice([5, 5, 30, 60, 100])
                for k in panes:
                    if rng.random() < 0.3:
                        seen[k] = {"id": rng.choice(["a", "b"]) + k, "cwd": "/w", "args": []}
                    elif rng.random() < 0.3:
                        seen.pop(k, None)
                found = {k: seen[k] for k in panes if k in seen}
                cwds = {k: rng.choice([f"/{k}", None]) for k in panes} if rng.random() < 0.7 else {}
                step = ["scan", clock.now, wire(made), {k: v["id"] for k, v in found.items()}, cwds]
                engine.reconcile(made, copy.deepcopy(found), cwds)
            steps.append([step, engine.payload(), engine._forget_generation])
        out.append(steps)
    return out


HOST = object()


def hosted(key):
    return int(key[1:]) % 3 == 0


# ---- 원격 이슈 지시 ------------------------------------------------------------

def remotes(root):
    now = 1_000_000
    target = {"deviceId": "B", "generation": "g", "gid": "p/p-1", "paneRef": "0123456789abcdef", "registrationId": "r",
              "serverLifetimeId": "boot", "sessionRef": "s", "wid": 1}
    good = {"receipt": "00000000-0000-4000-8000-000000000001", "startBy": now + 3000, "expiresAt": now + 8000, "target": target}
    changes = [{}, {"receipt": "x"}, {"receipt": good["receipt"].replace("8", "G")}, {"receipt": None}, {"startBy": now}, {"expiresAt": now},
               {"startBy": now + 4001}, {"startBy": now + 4000}, {"expiresAt": now + 9001}, {"expiresAt": now + 9000}, {"startBy": 1.5}, {"expiresAt": True},
               {"startBy": "1"}, {"target": None}, {"target": {**target, "deviceId": "C"}}, {"target": {**target, "serverLifetimeId": "old"}},
               {"target": {**target, "paneRef": "x"}}, {"target": {**target, "wid": -1}}]
    applied = []
    real = remote.time, issue_focus.focus_verified_target

    async def focus(server, target):
        return "focused"

    remote.time = SimpleNamespace(time=lambda: now / 1000, monotonic=lambda: 0.0)
    issue_focus.focus_verified_target = focus
    try:
        for closing in (False, True):
            server = SimpleNamespace(issue_device_id="B", boot_id="boot", running=True, issue_registrations=SimpleNamespace(closing=closing))
            for change in changes:
                delivery = {**good, **change}
                applied.append([delivery, closing, asyncio.run(remote.apply_delivery(server, delivery))])
            applied.append([[], closing, asyncio.run(remote.apply_delivery(server, []))])
    finally:
        remote.time, issue_focus.focus_verified_target = real
    base = {"origin": "https://tracker.example", "deviceCredential": "ifd_" + "a" * 43}
    changes = [{}, {"origin": "https://tracker.example/"}, {"origin": "https://h:8443/"}, {"origin": "https://[::1]:1"}, {"origin": "https://[::1]"},
               {"origin": "http://h"}, {"origin": "https://h/x"}, {"origin": "https://u@h"}, {"origin": "https://h:0"}, {"origin": "https://h:"},
               {"origin": "https://h:99999"}, {"origin": "https://"}, {"origin": "https://[]"}, {"origin": "https://h//"}, {"origin": 3},
               {"origin": "https://h\n"}, {"deviceCredential": "ifd_a"},
               {"deviceCredential": "xfd_" + "a" * 43}, {"deviceCredential": "ifd_" + "!" * 43}, {"endpoint": "tcp:127.0.0.1:5"}, {"endpoint": "tcp:LOCALHOST:5"},
               {"endpoint": "tcp:10.0.0.1:5"}, {"endpoint": "unix:/x"}, {"endpoint": 3}, {"endpoint": "tcp:127.0.0.1:70000"}, {"pad": "x" * 16384}]
    texts = [json.dumps({**base, **c}) for c in changes] + ["[]", "{", ""]
    configs = []
    file = root / "pytmux" / "issue-focus.json"
    file.parent.mkdir()
    old, os.environ["LOCALAPPDATA"] = os.environ.get("LOCALAPPDATA"), str(root)
    real = issue_focus_win.ipc.default_endpoint
    issue_focus_win.ipc.default_endpoint = lambda: "tcp:127.0.0.1:0"
    try:
        for text in texts:
            file.write_text(text, encoding="utf-8")
            try:
                got = list(issue_focus_win._load_config())
            except (OSError, KeyError, ValueError):
                got = None
            configs.append([text, got])
    finally:
        issue_focus_win.ipc.default_endpoint = real
        if old is None:
            del os.environ["LOCALAPPDATA"]
        else:
            os.environ["LOCALAPPDATA"] = old
    return {"now": now, "apply": applied, "config": configs}


with tempfile.TemporaryDirectory(prefix="gen-restore-") as tmp:
    tmp = Path(tmp).resolve()
    data = {"words": exact_words(), "exact": exact_scenes(tmp), "unwritten": exact_unwritten(tmp), "retire": retire(tmp),
            "resume": resumes(), "argv": argvs(), "lines": lines(tmp),
            "records": records(), "scan": scans(tmp), "prepare": prepares(tmp), "books": books(), "remote": remotes(tmp)}
dest = client / "crates/server/tests/fixtures/claude/restore.json"
body = ",\n".join(f"{json.dumps(k)}:{json.dumps(v, ensure_ascii=False, separators=(',', ':'))}" for k, v in data.items())
dest.write_text("{" + body + "}\n", encoding="utf-8", newline="\n")
print({k: len(v) for k, v in data.items()}, dest.stat().st_size)