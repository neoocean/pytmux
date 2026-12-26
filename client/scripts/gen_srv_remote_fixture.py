#!/usr/bin/env python3
"""Rust 서버의 원격 페더레이션 픽스처 — 정본 `serverremote.py` 를 인형 서버에 대고 대본대로 돌려 뽑는다.

⛔ ssh 를 띄우지 않는다. 프로세스를 여는 자리(`asyncio.create_subprocess_exec`)와 소켓을 쓰는 자리를
갈아 끼우고, 정본이 거기에 넘긴 것만 적는다.

    python3 client/scripts/gen_srv_remote_fixture.py [--pytmux ..]

긴 글은 파일을 불리므로 접는다. 입력의 `@rep:<횟수>:<조각>` 은 되풀이한 글이고, 출력의 `@sha:<글자
수>:<sha256 앞 16자>` 는 긴 글의 지문이다.
"""

import argparse
import asyncio
import base64
import copy
import hashlib
import json
import os
import random
import sys
from types import SimpleNamespace as NS

OUT = os.path.join("crates", "server", "tests", "fixtures", "remote", "remote.json")


def _utf8_stdout():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def expand(v):
    if isinstance(v, str) and v.startswith("@rep:"):
        _, n, unit = v.split(":", 2)
        return unit * int(n)
    if isinstance(v, list):
        return [expand(x) for x in v]
    if isinstance(v, dict):
        return {k: expand(x) for k, x in v.items()}
    return v


def fold(v):
    if isinstance(v, str) and len(v) > 200:
        return f"@sha:{len(v)}:{hashlib.sha256(v.encode()).hexdigest()[:16]}"
    if isinstance(v, (list, tuple)):
        return [fold(x) for x in v]
    if isinstance(v, dict):
        return {k: fold(x) for k, x in v.items()}
    return v


def run(coro):
    """기다릴 것이 없는 코루틴을 끝까지 돌린다."""
    try:
        coro.send(None)
    except StopIteration as e:
        return e.value
    coro.close()
    raise RuntimeError("코루틴이 멈춰 섰다")


class Stop(Exception):
    pass


class Table:
    """명령표 자리. 로컬로 내려온 명령을 적는다."""

    def __init__(self, log):
        self.log = log

    def get(self, _action):
        f = sys._getframe(1).f_locals
        self.log.append(["local", copy.deepcopy(f["msg"]), bool(f["window_switch"])])
        return None


def make_server(m):
    base = m.serverremote.ServerRemoteMixin

    class Srv(base):
        _handle_cmd = m.serverio.ServerIOMixin._handle_cmd
        running = True
        sock_path = "/own.sock"
        auth_token = "ownertoken"
        single_border = True
        loop = None

        def __init__(self, tabs=2):
            self.log = []
            self.clients = []
            self.sess = NS(name="main", tabs=[
                NS(index=i, name=f"t{i}", pinned=i == 0, has_bell=i == 1, has_activity=False,
                   has_claude_done=False) for i in range(tabs)])
            self.sessions = {"main": self.sess}
            self.local = {}

        def _spawn(self, coro, _name=""):
            run(coro)

        def _log_error(self, *a, **k):
            pass

        def _status_msg(self, _sess, **_k):
            return dict(self.local)

        async def _send_frames_to(self, c, frames):
            self.log.append(["frames", c.num, copy.deepcopy(frames)])

        async def _send_to(self, _c, msg):
            self.log.append(["notice", copy.deepcopy(msg)])

        async def _send_full(self, _c, **_k):
            pass

        def _accept_copy(self, _c, _n):
            return True

        def _copy_order(self, _c):
            return 1

        async def _link_write(self, link, msg):
            self.log.append(["write", link.host, copy.deepcopy(msg)])

        def _remote_status_push(self, _link, broadcast):
            self.log.append(["push", bool(broadcast)])

        def _remote_status_broadcast(self):
            pass

        async def remote_drop(self, link, notify=True, reconnect=False):
            link.alive = False
            self._remotes_dict().pop(link.host, None)
            self.log.append(["dropped", bool(reconnect)])

        def client(self, num, view=None, caps=()):
            c = NS(num=num, remote_view=view, caps=set(caps), session=self.sess, _img_announced=set())
            self.clients.append(c)
            return c

        def attach(self, spec):
            name = m.serverremote._link_name(spec.get("host"), spec.get("endpoint"), spec.get("via"))
            if name in self._remotes_dict():
                run(self.remote_drop(self._remotes_dict()[name], notify=False))
            link = m.serverremote.RemoteLink(name, None, None)
            link.spec = {"host": spec.get("host"), "endpoint": spec.get("endpoint")}
            for k in ("via", "jump"):
                if spec.get(k):
                    link.spec[k] = spec[k]
            link.sess = self.sess
            self._remote_sticky_bind(link)
            self._remotes_dict()[name] = link
            return link

    return Srv


# ---- 대본 -------------------------------------------------------------------

def play(m, Srv, clients, ops):
    srv = Srv()
    people = [srv.client(num, view, caps) for num, view, caps in clients]
    remotes = srv._remotes_dict()
    results = []

    def frame(host, msg):
        link = remotes.get(host)
        if link is None:
            return None
        queue = [expand(copy.deepcopy(msg)), None]

        async def read_msg(_reader):
            return queue.pop(0)
        m.serverremote.read_msg = read_msg
        run(srv._remote_reader(link))
        log = [e for e in srv.log if e[0] != "dropped"]
        end = [e[1] for e in srv.log if e[0] == "dropped"]
        if queue:                     # 프레임이 링크를 끝냈다
            return {"events": log, "end": end[0]}
        remotes_order = list(remotes.items())
        link.alive = True             # 대본의 EOF 는 끊김이 아니다. 자리를 지켜 되돌린다.
        at = order.index(host)
        remotes_order.insert(at, (host, link))
        remotes.clear()
        remotes.update(remotes_order)
        return {"events": log}

    for op in ops:
        kind, args = op[0], op[1:]
        srv.log.clear()
        order = list(remotes)
        if kind == "attach":
            srv.attach(args[0])
            out = None
        elif kind == "frame":
            out = frame(*args)
        elif kind == "tabs":
            out = srv._remote_tabs(args[0], NS(remote_view=args[1]))
        elif kind == "at":
            hit = srv._remote_tab_at(NS(tabs=[None] * args[0]), args[1])
            out = [hit[0].host, hit[1]] if hit else None
        elif kind == "pin":
            srv.set_remote_pinned(NS(tabs=[None] * args[0]), args[1], args[2])
            out = None
        elif kind == "hide":
            ok = srv.remote_detach_tab(NS(tabs=[None] * args[0]), args[1])
            out = "no" if not ok else "last" if len(remotes) < len(order) else "hidden"
        elif kind == "detach":
            srv.remote_detach(args[0])
            out = None
        elif kind == "saved":
            srv._pty_host = None
            out = m.serverpersist.ServerPersistMixin._resume_payload(
                NS(sessions={}, _remotes=remotes, **PERSIST))["remotes"]
        elif kind == "restore":
            srv._remote_resume = args[0]

            async def attach(_sess, **kw):
                srv.attach(kw)
                return True
            srv.remote_attach = attach
            srv.remote_restore_links()
            out = None
        elif kind == "view_status":
            srv.local = args[1]
            out = srv._remote_status_override(srv.sess, NS(remote_view=args[0]))
        elif kind == "active":
            link = remotes.get(args[1])
            gone = []

            async def select(_c, _s, i):
                gone.append(i)
            if link is not None and link.windows:
                srv.remote_select_window = select
                real = dict(remotes)
                fresh = {k: v for k, v in real.items() if k != args[1]}

                async def attach(_s, **_k):
                    remotes.clear()
                    remotes.update(real)
                    return True
                remotes.clear()
                remotes.update(fresh)
                srv.remote_attach = attach
                keep, srv.clients = srv.clients, [NS(session=srv.sess)]
                srv.sess.tabs, tabs = [None] * args[0], srv.sess.tabs
                run(srv._nest_do_attach(srv.sess, args[1]))
                srv.clients, srv.sess.tabs = keep, tabs
                del srv.remote_select_window
            out = gone[0] if gone else None
        elif kind == "cmd":
            out = command(m, srv, *args)
        elif kind == "search":
            out = search(srv, *args)
        else:
            raise SystemExit(kind)
        results.append(fold(copy.deepcopy(out)))
    del people
    return {"clients": clients, "ops": ops, "results": results}


PERSIST = {}


def command(m, srv, view, num, tabs, msg):
    log = srv.log
    c = NS(num=num, remote_view=view, caps=set(), session=NS(name="s", tabs=[None] * tabs))

    def stop(*what):
        log.append(list(what))
        raise Stop

    async def attach(_s, host=None, endpoint=None, via=None):
        stop("attach", host, endpoint, via)

    async def new_window(_c, _s, host=None, endpoint=None):
        stop("new_window", host, endpoint)

    async def refuse(_srv, _c, msg_, why):
        log.append(["refuse", copy.deepcopy(msg_), why])
    srv.remote_attach, srv.remote_new_window = attach, new_window
    srv.remote_detach = lambda name=None: stop("detach", name)
    srv.remote_detach_tab = lambda _s, i: stop("detach_tab", i)
    keep = m.serverio._CMD_TABLE, m.serverio._imefix.refuse
    m.serverio._CMD_TABLE, m.serverio._imefix.refuse = Table(log), refuse
    try:
        run(srv._handle_cmd(c, copy.deepcopy(msg)))
    except (Stop, ValueError, TypeError):
        pass
    finally:
        m.serverio._CMD_TABLE, m.serverio._imefix.refuse = keep
        for name in ("remote_attach", "remote_new_window", "remote_detach", "remote_detach_tab"):
            srv.__dict__.pop(name, None)
    return {"events": list(log), "view": c.remote_view}


def search(srv, tabs, out, hops, replies):
    asked = []

    async def ask(link, query, hops_, limit):
        asked.append([link.host, query, hops_, limit])
        state, reply = replies.get(link.host, ["timeout", None])
        return state, expand(copy.deepcopy(reply))

    async def gather(*cs):
        return [await c for c in cs]
    srv._remote_search_ask = ask
    keep, asyncio.gather = asyncio.gather, gather
    try:
        out = copy.deepcopy(out)
        run(srv.remote_search_merge(NS(tabs=[None] * tabs), out, "q", hops))
    finally:
        asyncio.gather = keep
    return {"out": out, "asked": asked}


WINS = [{"index": 0, "wid": 11, "name": "a", "active": False, "bell": True},
        {"index": 1, "wid": 12, "name": "b", "active": True, "activity": True,
         "panes": [{"id": 3, "cmd": "sh", "title": "x\x1b[2J", "remote": 0}, {"id": "no"}, 5,
                   {"id": True, "cmd": 7, "remote": [1]}]},
         {"index": 2, "wid": 13, "name": "⇄C:deep", "remote": True, "active": False}]


def scripts():
    boxes = {"host": "box"}
    clients = [[1, "box", ["blocks", "claude", "cwd", "img"]], [2, "box", []], [3, None, ["blocks", "img"]],
               [4, "far", ["img"]], [5, "box", ["img"]]]
    junk = [None, 0, True, "x", [], {}, -1, 1.5]

    def f(msg):
        return ["frame", "box", msg]

    h32, h33 = "a" * 32, "b" * 32
    img = {"t": "img-put", "pane": 1, "hash": h32, "w": 4, "h": 4, "size": 64, "fmt": 32}
    frames = [
        f([]), f(42), f({"t": "pong", "ts": 1}), f({}), f({"t": 5}),
        f({"t": "server_caps", "actions": ["split", 3, "fold"], "caps": ["x"]}),
        f({"t": "screen", "pane": 1, "rows": []}), f({"t": "screen", "rows": []}),
        f({"t": "screen-delta", "pane": 1, "rows": {}}), f({"t": "nc_list", "a": 1}),
        f({"t": "buffers", "_req_token": 2, "items": []}), f({"t": "buffers", "_req_token": 99}),
        f({"t": "buffers", "_req_token": "s"}), f({"t": "buffers", "_req_token": None}),
        f({"t": "search_results", "_req_token": "sa:1"}), f({"t": "search_results", "_req_token": 1}),
        f({"t": "selection", "text": "hi", "_req_token": 1}),
        f({"t": "ime_fix", "ok": True, "why": "x", "_req_token": 5}), f({"t": "ime_fix", "ok": 1, "why": "x"}),
        f({"t": "ime_fix", "ok": True, "why": "@rep:33:가"}), f({"t": "ime_fix", "ok": True, "why": "@rep:32:가"}),
        f({"t": "cwd", "pane": 1, "cwd": "/a\x1b[2J\u0085b"}), f({"t": "cwd", "pane": 1}),
        f({"t": "cwd", "pane": 1, "cwd": ""}), f({"t": "cwd", "pane": 1, "cwd": 3}),
        f({"t": "cwd", "pane": 1, "cwd": "@rep:2000:가"}), f({"t": "cwd", "cwd": "/"}),
        f({"t": "claude", "pane": 1, "tail": "a\nb\r\nc\u2028d\n"}), f({"t": "claude", "pane": 1, "tail": None}),
        f({"t": "claude", "pane": 1, "tail": "@rep:500:줄\n"}),
        f({"t": "claude", "pane": 1, "tail": "@rep:3000:" + "나" * 99 + "\n"}),
        f({"t": "claude", "pane": 1, "tail": "@rep:300000:x"}),
        f(img), f(img), f(dict(img, hash=h33, _req_token=5)), f(dict(img, w=0)), f(dict(img, fmt=True)),
        f(dict(img, hash="a-b")), f(dict(img, size=1 << 40)), f(dict(img, pane="1")),
        f({"t": "img-place", "pane": 1, "placements": [{"hash": h33}, {"hash": h32}, {"hash": "c1"}]}),
        f({"t": "img-place", "pane": 1, "placements": [{"hash": h33}, {"hash": h32}]}),
        f({"t": "img-place", "pane": 1, "placements": [{"hash": ""}]}), f({"t": "img-place", "pane": 1}),
        f({"t": "img-data", "hash": h32, "total": 4, "off": 0, "data": "AAAA", "_req_token": 5}),
        f({"t": "img-data", "hash": h32, "total": 4, "off": -1, "data": "AAAA"}),
        f({"t": "img-data", "hash": h32, "total": 4, "off": 0, "data": "@rep:90000:A"}),
    ]
    blocks = [{"cmd": "ls\x07", "cwd": "/x", "state": "done", "start": 3, "end": 9, "exit": 0},
              "no", {}, {"cmd": "@rep:1500:가", "state": "weird", "start": True, "exit": 1 << 40},
              {"state": "turn", "start": 5, "end": 9, "body": 6, "turn_state": "done", "clear_before": True,
               "history_id": 7},
              {"state": "turn", "start": 5, "end": 9, "body": 9, "turn_state": "x", "clear_before": 1,
               "history_id": -1},
              {"state": "turn", "start": 5, "body": 5}, {"state": "turn", "body": 1, "exit": -5},
              {"state": "turn", "start": -3, "body": 0, "end": None}, {"exit": -(1 << 31)}, {"exit": True},
              {"state": [], "cmd": "", "cwd": 5, "start": 1.0}]
    frames += [f({"t": "blocks", "pane": 1, "blocks": blocks}), f({"t": "blocks", "pane": 1, "blocks": {}}),
               f({"t": "blocks", "pane": 1, "blocks": [{}] * 501}), f({"t": "blocks", "pane": 1, "blocks": [0] * 500})]
    deep = "x"
    for _ in range(9):
        deep = [deep, {"k\x01": 1.5}]
    frames += [f({"t": "content", "pane": 1, "kind": k, "data": d}) for k, d in (
        ("about", {"v": "a\x1b\nb\tc\u0090", "n": 1, "x": None, "deep": deep}), ("About", {"a": 1}),
        ("a" * 33, []), (None, "x"), ("a" * 32, {"l": list(range(5))}), ("a\n", {}), ("a_b-1", {"@": "@rep:70000:z"}))]
    frames += [f({"t": "content", "pane": True, "kind": "a"}), f({"t": "content", "kind": "a", "data": {}})]
    frames += [f({"t": "layout", "panes": p}) for p in (
        "x", [], [{"id": 1}, 4], [{"id": 1, "content": {"kind": "about", "args": {"a": "é\"\\\n\x7f😀", "b": [1, {}]}}}],
        [{"id": 1, "content": {"kind": "X"}}, {"id": 2, "content": 3}, {"id": 3, "content": {"kind": "a", "args": []}}],
        [{"content": {"kind": "a", "args": {"k": "@rep:%d:가" % n}}} for n in (681, 682, 683)],
        [{"content": {"kind": "a", "args": {"k": "@rep:%d:x" % n, "z": [1, 2]}}} for n in (4070, 4071, 4072, 4073)])]
    frames += [f({"t": "layout"}), f({"t": "bye"}), ["attach", boxes], f({"t": "restarting"}), f({"t": "pong"})]

    # 상태 흡수와 저장
    st = {"t": "status", "session": "r", "windows": WINS, "boot_id": "b1", "claude_model": "m",
          "claude_tokens": 5, "capture_path": "/s", "history_limit": 9, "ime_autoswitch": "off",
          "plugin_badges": [{"kind": "rec"}, {"name": "rec"}, {"kind": "ok"}, 3], "view_lacks": ["zoom", 1]}
    local = {"t": "status", "session": "main", "single_border": True, "vt_parser": "native",
             "ime_autoswitch": "on", "boot_id": "local", "windows": []}
    status = [["attach", boxes], ["view_status", "box", local], ["frame", "box", st], ["view_status", "box", local],
              ["tabs", 2, "box"], ["tabs", 2, None], ["pin", 2, 3, None], ["pin", 2, 4, True], ["pin", 2, 1, True],
              ["pin", 2, 9, None], ["tabs", 2, "box"], ["saved"], ["attach", {"host": "box", "jump": "j"}],
              ["frame", "box", st], ["tabs", 2, "box"], ["saved"], ["active", 2, "box"],
              ["hide", 2, 2], ["hide", 2, 0], ["tabs", 2, None], ["at", 2, 2], ["at", 2, 4], ["at", 2, -1],
              ["active", 2, "box"], ["frame", "box", {"t": "status", "windows": WINS, "x": 1}],
              ["frame", "box", dict(st, boot_id="b2")], ["tabs", 2, None], ["saved"],
              ["frame", "box", {"t": "status", "windows": WINS[:1]}], ["hide", 2, 2], ["tabs", 2, None],
              ["attach", boxes], ["frame", "box", {"t": "status", "windows": WINS[:1]}], ["tabs", 2, None],
              ["restore", [{"host": "C", "via": "B", "boot_id": "q", "pinned_windows": [12], "detached_windows": [11]},
                           {"host": "D", "jump": "J", "pinned_windows": [1]}, {"endpoint": "/e"}]],
              ["saved"], ["frame", "B>C", dict(st, boot_id="q")], ["tabs", 0, "B>C"],
              ["frame", "D", dict(st, windows=[{"index": 1, "name": "old"}, {"index": 1, "name": "⇄Z:c", "remote": 1},
                                               {"index": 2, "wid": True, "name": None}])],
              ["tabs", 0, "D"], ["pin", 0, 4, None], ["tabs", 0, None], ["saved"], ["detach", "B>C"], ["tabs", 0, None],
              ["detach", None], ["saved"], ["attach", {"host": "D"}],
              ["frame", "D", dict(st, windows=[{"index": 1, "name": "old"}])], ["tabs", 0, None]]
    status += [["frame", "D", {"t": "status", "windows": w}] for w in
               ("x", ["x", 1], [{"name": 5}], [{"name": "@rep:300:가\x1b"}], [{"panes": 3}], [{"panes": [{"id": 1}] * 40}],
                [{"kind": "content", "content": "about"}], [{"kind": "content", "content": "A"}], [{"content": "about"}],
                [{"kind": "x"}], [{"wid": i, "name": "n"} for i in range(520)])]
    status += [["tabs", 1, "D"], ["frame", "D", dict({"t": "status"}, **{f"junk{i:02}": i for i in range(30)})],
               ["view_status", "D", local], ["frame", "D", {"t": "status", "junk00": "새 값", "zzz": 1, "windows": [{}]}],
               ["view_status", "D", {"session": "s"}]]

    # 명령의 갈 곳
    S = {"t": "cmd"}
    two = [["attach", boxes], ["attach", {"host": "far"}],
           ["frame", "box", {"t": "status", "windows": WINS}], ["frame", "far", {"t": "status", "windows": WINS[:2]}]]
    known = ["split", "fold", "copy_range", "ime-fix", "ime-fix-check-left", "next_window"]
    msgs = [{"action": "remote_attach", "host": "h", "via": "v", "jump": "j"}, {"action": "remote_attach"},
            {"action": "remote_attach", "endpoint": "/e"},
            {"action": "remote_detach"}, {"action": "remote_detach", "host": "box"},
            {"action": "remote_detach", "index": 3}, {"action": "remote_new_window", "host": "h", "via": "v"},
            {"action": "search_goto", "win": 1}, {"action": "search_goto", "route": []},
            {"action": "search_goto", "route": "x"}, {"action": "search_goto", "route": ["gone"]},
            {"action": "search_goto", "route": [3]},
            {"action": "search_goto", "route": ["far", "C", 4], "win": 1, "wid": None, "pane": 2, "line": 3,
             "query": "q", "junk": 1},
            {"action": "search_goto", "route": ["box"], "query": 5},
            {"action": "ime-fix", "fallback": " "}, {"action": "ime-fix", "check_left": True},
            {"action": "ime-fix", "check_prompt": True}, {"action": "ime-fix", "check_left": 0},
            {"action": "open_content", "kind": "about"}, {"action": "new_window"}, {"action": "nope"}, {}]
    msgs += [{"action": a, "redraw": r, **i} for a in ("select_window", "next_window", "prev_window", "last_window")
             for r in (True, 1) for i in ({}, {"index": 1}, {"index": 2}, {"index": 6}, {"index": 99}, {"index": "3"},
                                          {"index": "x"}, {"index": -1})]
    acts = ["split", "fold", "copy_range", "zoom", "request_buffers", "request_content", "paste", "kill_pane", "close_window"]
    msgs += [{"action": "plugin_action", "id": i, "do": "apply"} for i in ("close-busy", "ncd", None)]
    msgs += [{"action": a, "x": 1} for a in acts]
    msgs += [{"action": a, **i} for a in ("break_pane", "join_pane", "move_pane_to_tab", "kill_window",
                                          "move_tab", "move_window", "swap_window", "move_current_tab")
             for i in ({}, {"src": 1}, {"src": 2, "to": 0}, {"src": 5}, {"index": 4}, {"src": "x"}, {"to": True},
                       {"src": None})]
    route = list(two)
    for caps in (None, known, known + ["ime-fix-check-prompt", "zoom"]):
        if caps is not None:
            route.append(["frame", "box", {"t": "server_caps", "actions": caps}])
        route.append(["frame", "box", {"t": "status", "windows": WINS,
                                       "view_lacks": ["ime-fix-check-left"] if caps and "zoom" in caps else []}])
        for view in ("box", None, "dead"):
            route += [["cmd", view, 7, 2, dict(S, **msg)] for msg in msgs]
    route.append(["cmd", None, 7, 1, dict(S, action="join_pane", src=True)])

    # 전역 검색
    hit = {"win": 0, "wid": 11, "pane": 2, "line": 3, "title": "t\x07", "text": "@rep:500:가", "route": []}
    empty = {"items": [], "cap": 5, "panes": 1, "capped_panes": 0}
    replies = {"box": ["ok", {"panes": 4, "capped_panes": True, "truncated": 1, "items": [
                   hit, dict(hit, gwin=1, win=9, route=["C", 5, "D", "E", "F"]), dict(hit, gwin=7), dict(hit, line=-1),
                   dict(hit, pane="x"), 3, dict(hit, win=None), dict(hit, wid="x", title=3), dict(hit, gwin=True)]}],
               "far": ["ok", {"items": [hit] * 4, "panes": "많음"}]}
    srch = [["search", 2, empty, 0, replies], *two, ["search", 2, empty, 0, replies], ["search", 2, empty, 3, {}],
            ["search", 2, empty, 4, replies], ["search", 2, empty, -(1 << 40), {"box": ["down", None]}],
            ["search", 2, empty, True, {}], ["search", 2, empty, "x", {}],
            ["search", 2, dict(empty, items=[1] * 5), 0, replies], ["search", 2, dict(empty, cap=0), 0, replies],
            ["hide", 2, 2], ["search", 2, dict(empty, cap=300), 1, replies],
            ["search", 0, dict(empty, cap=300), 1, {"box": ["ok", {"items": [hit] * 201}], "far": ["ok", {"items": {}}]}]]

    out = [[clients, [["attach", boxes], *frames]], [clients, status], [[], route], [[], srch]]

    # 아무렇게나 섞은 대본
    rng = random.Random(1039)
    for _ in range(25):
        ops = []
        for _ in range(40):
            host = rng.choice(["p", "q", "r"])
            roll = rng.random()
            n = rng.randrange(3)
            if roll < 0.18:
                ops.append(["attach", {"host": host}])
            elif roll < 0.5:
                wins = []
                for i in range(rng.randrange(5)):
                    w = {"index": i, "name": rng.choice(["a", "⇄x:b", 5]), "active": rng.random() < 0.3}
                    if rng.random() < 0.8:
                        w["wid"] = rng.choice([rng.randrange(1, 6), *junk])
                    if rng.random() < 0.3:
                        w["remote"] = rng.choice(junk)
                    wins.append(w)
                msg = {"t": "status", "windows": wins}
                if rng.random() < 0.5:
                    msg["boot_id"] = rng.choice(["b1", "b1", "b1", "b2", "", 3])
                ops.append(["frame", host, msg])
            elif roll < 0.6:
                ops.append(["pin", n, rng.randrange(9), rng.choice([None, True, False])])
            elif roll < 0.7:
                ops.append(["hide", n, rng.randrange(9)])
            elif roll < 0.73:
                ops.append(["detach", rng.choice([host, None])])
            elif roll < 0.8:
                ops.append(["active", n, host])
            elif roll < 0.85:
                ops.append(["saved"])
            else:
                ops.append(["tabs", n, rng.choice([host, None])])
        out.append([[], ops])
    return out


# ---- 전송 -------------------------------------------------------------------

def transport(m, Srv):
    specs = [{"host": "h"}, {"host": "u@h", "jump": "b1, b2"}, {"host": "h", "via": "b"},
             {"host": "h", "via": "b", "jump": "j"}, {"host": "-oProxyCommand=x"}, {"host": "a b"},
             {"host": "a\u3000b"}, {"host": "a\x1cb"}, {"host": "it's\t"}, {"host": "h", "via": "-x"},
             {"host": "h", "jump": "a\nb"}, {}]
    allows = [[], ["h"], ["h", "b", "b1", "b2", "u@h"]]
    argv = []
    srv = Srv()
    seen = {}

    async def spawn(*args, **_kw):
        seen["argv"] = list(args)
        raise Stop
    keep = asyncio.create_subprocess_exec, m.serverremote._kill_proc
    asyncio.create_subprocess_exec = spawn

    async def no_kill(_p):
        pass
    m.serverremote._kill_proc = no_kill

    def attempt(spec):
        seen.clear()
        try:
            got = run(srv._remote_transport(spec.get("host"), None, spec.get("via"), spec.get("jump")))
            return {"token": got[2]}
        except Stop:
            return {"argv": seen["argv"]}
        except m.serverremote.RemoteError as e:
            srv._set_err(e.err_key, e.err_ko, **e.err_kw)
        except ConnectionError as e:
            srv._set_err(None, str(e))
        return {"error": srv._remote_err}

    for allow in allows:
        srv.remote_allowed_hosts = allow
        argv += [{"spec": s, "allow": allow, "out": attempt(s)} for s in specs]
    srv.remote_allowed_hosts = []

    async def wait_for(aw, _t):
        return await aw
    lines = [(b"TOKEN abc\n", b""), (b"TOKEN \n", b""), (b"TOKEN  a b \r\n", b""), (b"TOKEN ownertoken\n", b""),
             (b"", b""), (b"hello\n", b""), (b"TOKENabc\n", b""), (b"", b"  \n\n"),
             (b"", b"warn\nssh: connect to host h port 22: Connection refused\n"),
             (b"", b"me@h: Permission denied (publickey).\r\n"), (b"", "이름@h: Permission denied, x".encode()),
             (b"", b"note\nme@h: Permission denied (publickey)."), (b"", b"me@h: Permission deniedx"),
             (b"", b"m e@h: Permission denied"), (b"", b"@h: Permission denied"), (b"", b"me@: Permission denied"),
             (b"", b"bash: pytmux: command not found\n"), (b"", b"\x1b[31mred\x1b[0m"),
             (b"", b"relay-proxy(c): refused by remote_allowed_hosts"), (b"", b"relay-proxy(c): Permission denied\nbye"),
             (b"", "'pytmux' 은(는) 인식할 수 없는".encode()), (b"", "a\u2028relay-proxy(c): x\u2028end".encode()),
             (b"", "a\u2028\u2028  b {host} \u2028 ".encode())]
    shakes = []
    keep_wait, asyncio.wait_for = asyncio.wait_for, wait_for
    try:
        for spec in ({"host": "h"}, {"host": "u@h"}, {"host": "c", "via": "b"}):
            for line, err in lines:
                async def readline(line=line):
                    return line

                async def read(_n, err=err):
                    return err

                async def proc(*_a, **_k):
                    return NS(stdout=NS(readline=readline), stdin=None, stderr=NS(read=read), returncode=0)
                asyncio.create_subprocess_exec = proc
                srv._spawn = lambda coro, _n="": coro.close()
                shakes.append({"spec": spec, "line": line.decode(), "stderr": err.decode(), "out": attempt(spec)})
    finally:
        asyncio.wait_for = keep_wait
        asyncio.create_subprocess_exec, m.serverremote._kill_proc = keep
    return {"argv": argv, "handshakes": shakes, "own_token": srv.auth_token}


def hellos(m, Srv):
    out = []
    sr = m.serverremote
    keep = sr.write_msg, sr.featurecalls_life.upstream_caps, m.cellwidth.ambiguous_wide
    for wide, caps, px, tok in ((False, [], None, ""), (True, ["claude", "blocks", "img"], (9, 18), "tk")):
        srv = Srv()
        srv.loop = NS(create_task=lambda c: c.close())
        sent = []

        async def write(_w, msg):
            sent.append(msg)
            return True

        async def transport_(*_a):
            return None, None, tok, None
        srv._remote_transport = transport_
        srv._session_size, srv._session_cell_px = (lambda _s: (100, 30)), (lambda _s: px)
        sr.write_msg = write
        sr.featurecalls_life.upstream_caps = lambda: list(caps)
        m.cellwidth.ambiguous_wide = lambda: wide
        assert run(srv.remote_attach(srv.sess, host="h"))
        out.append({"wide": wide, "caps": caps, "px": px, "token": tok, "out": sent[0]})
    sr.write_msg, sr.featurecalls_life.upstream_caps, m.cellwidth.ambiguous_wide = keep
    return out


# ---- 알림 -------------------------------------------------------------------

def notices(m, Srv):
    """정본의 부르는 자리를 실제로 지나 알림을 받는다."""
    out = {}
    err = {"key": "rerr.x", "text": "사유 {n}", "kw": {"n": "1"}}

    async def nap(_s):
        pass
    keep, asyncio.sleep = asyncio.sleep, nap

    def one(name, call, attach_ok=False, windows=(), fail=None, silent=False, tries=0):
        srv = Srv()
        c = srv.client(1)
        srv._remote_err = fail
        left = [tries]

        async def attach(_s, host=None, endpoint=None, via=None, jump=None):
            if left[0] > 0:
                left[0] -= 1
                return False
            if attach_ok:
                srv.attach({"host": host, "endpoint": endpoint, "via": via}).windows = list(windows)
            return attach_ok
        srv.remote_attach = attach
        call(srv, c)
        got = [e[1] for e in srv.log if e[0] == "notice"]
        assert len(got) == 1, (name, got)
        out[name] = got[0]

    def cmd(**kw):
        return lambda srv, c: run(srv._handle_cmd(c, {"t": "cmd", **kw}))

    def nest(srv, _c):
        srv.remote_select_window = lambda *a: nap(0)
        run(srv._nest_do_attach(srv.sess, "h"))

    def reconnect(srv, _c):
        link = m.serverremote.RemoteLink("h", None, None)
        link.sess, link.spec = srv.sess, {"host": "h"}
        run(srv._remote_reconnect_loop(link))

    def late(srv, _c):
        link = srv.attach({"host": "h"})
        link.silent_notified = True
        queue = [{"t": "status", "windows": [{"name": "a"}]}, None]

        async def read_msg(_r):
            return queue.pop(0)
        m.serverremote.read_msg = read_msg
        run(srv._remote_reader(link))

    def restore(srv, _c):
        srv._remote_resume = [{"host": "h"}]
        srv.remote_restore_links()

    try:
        win = [{"name": "a"}]
        one("attach_merged", cmd(action="remote_attach", host="h"), True, win)
        one("attach_silent", cmd(action="remote_attach", host="h"), True)
        for tag, e in (("", None), ("_why", err)):
            one("attach_failed" + tag, cmd(action="remote_attach", host="h"), fail=e)
            one("new_tab_failed" + tag, cmd(action="remote_new_window", host="h"), fail=e)
            one("reconnect_gave_up" + tag, reconnect, fail=e)
            one("restore_failed" + tag, restore, fail=e)
            one("nest_failed" + tag, nest, fail=e)
        one("reconnected", reconnect, True, win, tries=2)
        one("attach_merged_late", late)
        one("nest_merged", nest, True, win)
        one("nest_blocked", lambda srv, _c: run(srv._nest_do_attach(srv.sess, "tcp:far:1")))
    finally:
        asyncio.sleep = keep
    return {"err": err, "out": out, "delays": list(Srv._RECONNECT_DELAYS)}


def pushes(m):
    """상류 status 재전송 합치기. 가짜 시계로 정본의 예약까지 돌린다."""
    rng = random.Random(2)
    base = m.serverremote.ServerRemoteMixin
    out = []
    for _ in range(12):
        now, timers, log = [100_000], [], []
        loop = NS(time=lambda: now[0] / 1000, call_later=lambda gap, f: timers.append((round(gap * 1000), f)) or "예약")
        srv = NS(loop=loop, _remote_status_broadcast=lambda: log.append("all"),
                 _remote_viewer_status=lambda _l: log.append("viewers"))
        srv._remote_status_flush = lambda link: base._remote_status_flush(srv, link)
        link = m.serverremote.RemoteLink("h", None, None)
        steps, due = [], None
        for _ in range(30):
            at = now[0] + rng.choice([1, 7, 20, 49, 50, 51, 120])
            if due is not None and due[0] <= at:
                now[0], fire = due
                due = None
                log.clear()
                fire()
                steps.append(["fire", now[0], list(log)])
            now[0] = max(at, now[0])
            if now[0] == round(link._status_push_at * 1000) + 50:
                now[0] += 1           # 꼭 50ms 는 정본의 부동소수 오차가 정한다. 재지 않는다.
            tabs = rng.random() < 0.3
            log.clear()
            timers.clear()
            base._remote_status_push(srv, link, tabs)
            if timers:
                due = (now[0] + timers[0][0], timers[0][1])
            steps.append(["request", now[0], tabs, list(log), timers[0][0] if timers else None])
        out.append(steps)
    return out


# ---- 중첩 -------------------------------------------------------------------

def nests(m):
    sw, sr = m.sshwrap, m.serverremote
    argvs = [["ssh", "h"], ["ssh", "-p", "22", "u@h", "ls", "-J"], ["ssh", "-p2222", "h"], ["ssh", "-J", "B", "C"],
             ["ssh", "-JB", "C"], ["ssh", "-4J", "B", "C"], ["ssh", "-4AJB", "C"], ["ssh", "-J", "a", "-J", "b", "C"],
             ["ssh", "--", "-x"], ["ssh", "--"], ["ssh", "-"], ["ssh"], [], ["ssh", "-J"], ["ssh", "-M", "h"],
             ["/usr/bin/autossh", "-M", "0", "h"], ["ssh", "-oProxyJump=B", "h"], ["ssh", "-vvv", "h"],
             ["ssh", "-W", "C:22", "B"], ["", "x"], ["ssh", "", "x"], ["ssh", "-J", "", "h"], ["ssh", "-가p", "1", "h"]]
    parse = [{"argv": a, "out": list(sw.parse_dest_jump(a))} for a in argvs]
    trees = [[], [argvs[0]], [argvs[0], argvs[0]], [argvs[0], argvs[1]], [argvs[3], argvs[18]], [[], argvs[9]],
             [argvs[3], ["ssh", "C"]]]
    tree = [{"argvs": t, "out": list(sr._nest_tree_dest(t))} for t in trees]
    names = ["", "h", "u@h", "h.local", "BOX1.local", "u@box1", "playground-host", "playground.local", "100.1.2.3",
             "100-1", "a@b@c", "c", "::1", "::1-x", "pre", "prefix", "pre_x.y", "7", "7-a", " h "]
    match = [[a, b, sr._nest_host_match(a, b)] for a in names for b in names]
    dests = ["h", "/x", "tcp:127.0.0.1:1", "tcp:LOCALHOST:1", "tcp:far:1", "tcp:A@127.0.0.1:1", "tcp:[::1]:1", "tcp:::1:5",
             "tcp:localhost", "tcp:"]
    local = [[d, sr._nest_local_endpoint(d)] for d in dests]

    def b(s):
        return base64.b64encode(s.encode()).decode()

    tok = "0123abcd"
    good, st = f"\x1bP>|pytmux-ssh;{b(tok + chr(10) + 'ssh' + chr(10) + 'u@h')}\x1b\\", "\x1b\\"
    req = f"\x1bP>|pytmux-nest;{b(' me@box' + chr(10))}\x1b\\"
    streams = [good + req, "out" + good + "mid" + req + "end\x1b", f"\x1bP>|pytmux-ssh;{b('bad' + chr(10) + 'ssh' + chr(10) + 'evil')}{st}" + req,
               "\x1bP>|pytmux-nest;!!" + st + req, "\x1bP>|pytmux-nope;QQ==" + st, "\x1bP>|pytmux-nest;" + req, req + req,
               "\x1bP>|pytmux-nest;" + "A" * 8193 + st + good, "\x1bP>|pytmux-nest;" + "A" * 8192 + st,
               f"\x1bP>|pytmux-ssh;{b(tok + chr(10) + 'ssh' + chr(10) + '-J' + chr(10) + 'B' + chr(10) * 2 + 'C')}{st}",
               f"\x1bP>|pytmux-ssh;{b(tok + chr(10) + 'ssh' + chr(10) + '-J')}{st}", f"\x1bP>|pytmux-ssh;{b(tok + chr(10) + '-p' + chr(10) + '22' + chr(10) + 'h')}{st}", "\x1bP>|pytmux-nest;Q" + st, "\x1bP>|pytmux-nest;QQ" + st,
               "\x1bP>|pytmux-nest;QQ=QUFB" + st, "\x1bP>|pytmux-nest;=QUFB" + st, "\x1bP>|pytmux-nest;QUFBQ===QUFB" + st,
               "\x1bP>|pytmux-nest;/w==" + st, "\x1bP>|pytmux-nest;" + st]
    # 래퍼가 실제로 보내는 꼴(pytmux-1045). 첫 줄이 프로그램 이름인 지금 래퍼와, 인자만 싣던 옛 래퍼
    # 둘 다 같은 목적지로 읽혀야 한다 — 옛 래퍼 파일은 패널을 새로 띄울 때까지 남는다.
    typed = [["myhost"], ["-p", "22", "myhost"], ["-J", "jump", "myhost"], ["myhost", "ls"], ["-4", "myhost"]]
    reports = [[name] + args for name in ("ssh", "autossh") for args in typed] + typed
    reports += [["autossh", "-M", "0", "myhost"], ["-M", "0", "myhost"], [], ["ssh"], ["ssh", "ssh"], ["", "ssh", "", "h"],
                ["/usr/bin/ssh", "h"], ["ssh.exe", "h"], ["--", "ssh"]]
    report = [{"lines": r, "argv": sw.report_argv(r), "out": list(sw.parse_dest_jump(sw.report_argv(r)))} for r in reports]
    streams += [f"\x1bP>|pytmux-ssh;{b(chr(10).join([tok] + r))}{st}" for r in reports]
    rng = random.Random(7)
    scans = []
    Pty = m.serverpty.ServerPtyMixin
    for s in streams:
        raw = s.encode()
        cutsets = [[len(raw)], [1] * len(raw) if len(raw) < 300 else [4096, 4096, 4096]]
        for _ in range(3):
            cuts, left = [], len(raw)
            while left > 0:
                n = min(left, rng.randrange(1, max(2, len(raw) // 2)))
                cuts.append(n)
                left -= n
            cutsets.append(cuts)
        for cuts in cutsets:
            pane, asked = NS(_nestd_carry=b"", _ssh_dest="", _ssh_jump=""), []
            srv = NS(_sshwrap_token=lambda: tok, _nest_attach_request=lambda _p, t: asked.append(t),
                     _nest_tail_carry=Pty._nest_tail_carry)
            srv._nest_dcs_handle = lambda *a: Pty._nest_dcs_handle(srv, *a)
            at = 0
            for n in cuts:
                Pty._nest_dcs_scan(srv, pane, raw[at:at + n])
                at += n
            scans.append({"text": s if len(s) < 200 else None, "stream": streams.index(s), "cuts": cuts,
                          "dest": pane._ssh_dest, "jump": pane._ssh_jump, "asked": asked})
    long = {str(i): s for i, s in enumerate(streams) if len(s) >= 200}
    folded = {k: s.replace("A" * 8192, "{A8192}") for k, s in long.items()}
    return {"parse": parse, "tree": tree, "report": report, "match": match, "local": local, "token": tok, "scans": scans,
            "long": folded,
            "ack": sw.NEST_ACK.decode(),
            "wrapper": sw._WRAPPER_SH % {"marker": sw.NEST_MARKER, "tokenv": sw.NEST_TOKEN_ENV},
            "env": [sw.NEST_MARKER, sw.NEST_TOKEN_ENV]}


def main():
    _utf8_stdout()
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--pytmux", default="..")
    ap.add_argument("--out", default=OUT)
    args = ap.parse_args()
    sys.path.insert(0, os.path.abspath(args.pytmux))
    from pytmuxlib import cellwidth, serverio, serverpersist, serverpty, serverremote, sshwrap
    m = NS(cellwidth=cellwidth, serverio=serverio, serverpersist=serverpersist, serverpty=serverpty,
           serverremote=serverremote, sshwrap=sshwrap)
    # 클라 표식을 메모리 주소가 아니라 대본의 번호로.
    serverremote.id = lambda c: c.num
    serverremote.frame_msg = copy.deepcopy
    Srv = make_server(m)

    plays = [play(m, Srv, *s) for s in scripts()]
    payload = {
        "_comment": "python3 client/scripts/gen_srv_remote_fixture.py 로 생성. 출처 = pytmuxlib/serverremote.py · "
                    "serverio.py · serverpty.py · serverpersist.py · sshwrap.py",
        "actions": {
            "before": sorted(serverremote._RELAY_ACTIONS_BEFORE_CAPS),
            "relay": sorted(serverremote._REMOTE_RELAY_ACTIONS),
            "token": sorted(serverremote._REMOTE_REQ_TOKEN_ACTIONS),
            "block": sorted(serverremote._REMOTE_BLOCK_ACTIONS),
        },
        "plays": plays,
        "transport": transport(m, Srv),
        "hellos": hellos(m, Srv),
        "notices": notices(m, Srv),
        "pushes": pushes(m),
        "nest": nests(m),
    }
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    with open(args.out, "w", encoding="utf-8", newline="\n") as fp:
        json.dump(payload, fp, ensure_ascii=False, sort_keys=True)
        fp.write("\n")
    steps = sum(len(p["ops"]) for p in plays)
    print(f"{args.out} — 대본 {len(plays)}(걸음 {steps}) · {os.path.getsize(args.out) // 1024}KiB")


if __name__ == "__main__":
    main()
