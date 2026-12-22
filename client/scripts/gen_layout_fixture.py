#!/usr/bin/env python3
"""정본 **세션 트리와 레이아웃**을 픽스처로 뽑는다 (pytmux-1034 · Rust 서버 `server::tree`).

재구현하지 않고 정본을 **직접 돌린다**: `Server` 를 `__init__` 없이 세우고(소켓·상태 파일·옵션을
안 건드린다) 셸 띄우기·방송·PTY 정리만 빈 함수로 갈아 끼운다. 트리 조작·배치·저장 형식은 전부
정본 코드다.

담는 것:
- `rects`·`content_rects`·`popups`·`sizes` — 상태 없는 셈의 표
- `cases` — 조작 열. 단계마다 모든 세션의 트리와 `layout` 메시지의 기하 칸을 적는다.
  손으로 쓴 사례와 씨앗을 고정한 난수 열이 함께 있다.
- `resume` — `resume.json` 을 손상·죽은 패널과 함께 되살린 결과

Rust 시험은 `crates/server/tests/tree_layout.rs`.

    python3 scripts/gen_layout_fixture.py [--pytmux ..]
"""

import argparse
import itertools
import json
import os
import random
import sys
import tempfile
from types import SimpleNamespace

OUT = os.path.join("crates", "server", "tests", "fixtures", "tree", "layout.json")

LAYOUTS = ["even-horizontal", "even-vertical", "main-horizontal", "main-vertical", "tiled"]
KNOWN_KINDS = {"info", "stats"}


class Oracle:
    """정본 서버의 트리 부분만 세운 것."""

    def __init__(self, cols=80, rows=24):
        from pytmuxlib import model, server
        model._pid_seq[0] = model._split_seq[0] = model._win_seq[0] = 0
        self.model = model
        srv = self.srv = server.Server.__new__(server.Server)
        srv.sessions, srv.clients = {}, []
        srv._session_seq = 0
        srv.exit_empty = False
        srv.single_border = True
        srv.win_mouse_motion = True
        srv.window_size = "smallest"
        srv.history_limit = 100
        srv.loop = None
        srv._pane_seq = 0
        self.spawned = []

        def spawn_pane(c, r, cwd=None, cmd=None, keep_shell=False):
            pane = model.Pane(-1, -1, max(3, c), max(3, r), history_limit=100)
            self.spawned.append([pane.id, c, r])
            return pane

        def content_pane(c, r, kind, args=None, vt_parser="native"):
            pane = model.Pane(-1, -1, c, r, history_limit=100)
            pane.content = {"kind": kind, "args": dict(args or {})}
            self.spawned.append([pane.id, c, r])
            return pane

        srv.spawn_pane = spawn_pane
        model.Pane.content_pane = content_pane
        for name in ("_broadcast_session", "_apply_cell_px", "_stop_pane_feed", "_attach_reader",
                     "_notify_no_sessions", "_content_feed_fallback", "_write_restore_manifest",
                     "_induce_redraw_all", "_log_error"):
            setattr(srv, name, lambda *a, **k: None)
        srv._pane_cwd = lambda pane: None
        srv._pane_overview = lambda pane: {"id": pane.id}
        self.view = [cols, rows]
        self.client = SimpleNamespace(session=None, cols=cols, rows=rows, last_active=0.0,
                                      focus_at=0.0)
        srv.clients.append(self.client)

    @property
    def sess(self):
        return self.client.session

    # ── 조작 ────────────────────────────────────────────────────────────
    def apply(self, op):
        """조작 하나. 돌려주는 것은 정본의 답(없으면 None). 새 패널 번호는 `op["new"]` 에 적는다."""
        srv, sess = self.srv, self.sess
        do = op["do"]
        self.spawned = []
        ret = None
        if do == "view":
            self.client.cols, self.client.rows = op["cols"], op["rows"]
        elif do == "single_border":
            srv.single_border = op["on"]
        elif do == "new_session":
            self.client.session = srv.new_session(self.client.cols, self.client.rows, op.get("name"))
        elif do == "switch_session":
            ret = srv.switch_session(self.client, op["name"])
        elif do == "rename_session":
            srv.rename_session(sess, op["name"])
        elif do == "kill_session":
            srv.kill_session(op["name"])
        elif do == "split":
            srv.split_pane(sess, op["orient"])
            ret = self.spawned[0][1:] if self.spawned else None
        elif do == "remove_pane":
            pane = next(p for s in srv.sessions.values() for t in s.tabs
                        for p in t.window.panes() if p.id == op["pane"])
            srv._remove_pane_from_tree(pane)
        elif do == "resize":
            srv.resize_split(sess, op["split"], op["ratio"])
        elif do == "resize_dir":
            srv.resize_dir(sess, op["dir"], op["cells"])
        elif do == "rotate":
            srv.rotate_panes(sess, op["fwd"])
        elif do == "swap_pane":
            srv.swap_pane(sess, op["fwd"])
        elif do == "swap_ids":
            ret = srv.swap_pane_ids(sess, op["a"], op["b"])
        elif do == "break":
            srv.break_pane(sess)
        elif do == "join":
            srv.join_pane(sess, op.get("src"), op["orient"])
        elif do == "move_to_tab":
            ret = srv.move_pane_to_tab(sess, op["pane"], op["to"])
        elif do == "zoom":
            srv.toggle_zoom(sess)
        elif do == "select_layout":
            srv.select_layout(sess, op["preset"])
        elif do == "cycle_layout":
            srv.cycle_layout(sess)
        elif do == "select_dir":
            srv.select_pane_dir(sess, op["dir"])
        elif do == "select_id":
            p = sess.active_window.pane_by_id(op["pane"])
            if p:
                sess.active_window.active_pane = p
        elif do == "cycle_pane":
            srv.select_pane_cycle(sess)
        elif do == "last_pane":
            srv.last_pane(sess)
        elif do == "new_tab":
            srv.new_window(sess)
        elif do == "content_tab":
            srv.open_content_tab(sess, op["kind"])
        elif do == "kill_tab":
            srv.kill_window(sess)
        elif do == "select_tab":
            srv.select_window(sess, op["index"])
        elif do == "next_tab":
            srv.select_window(sess, (sess.active_index + 1) % len(sess.tabs))
        elif do == "prev_tab":
            srv.select_window(sess, (sess.active_index - 1) % len(sess.tabs))
        elif do == "last_tab":
            srv.last_window(sess)
        elif do == "move_tab_active":
            srv.move_window(sess, op["to"])
        elif do == "swap_tab":
            srv.swap_window(sess, op["to"])
        elif do == "move_tab":
            srv.move_tab(sess, op["index"], op["to"])
        elif do == "move_current":
            srv.move_current_tab(sess, op["where"])
        elif do == "set_pinned":
            srv.set_pinned(sess, op["index"], op["on"])
        elif do == "toggle_pin":
            srv.toggle_pin(sess, op.get("index"))
        elif do == "sync":
            srv.set_sync(sess, op["value"])
        elif do == "border_status":
            srv.set_border_status(sess, op["value"])
        elif do == "auto_rename":
            srv.set_auto_rename(sess, op["value"])
        elif do == "monitor":
            srv.set_monitor(sess, op["which"], op["value"])
        elif do == "rename_tab":
            srv.rename_window(sess, op["name"])
        elif do == "popup":
            pane = srv.spawn_pane(3, 3)
            sess.popup = {"pane": pane, "title": "팝업", "want_w": op["w"], "want_h": op["h"],
                          "cmd": "x"}
        elif do == "popup_close":
            sess.popup = None
        elif do == "save_restore":
            op["saved"] = self.save_restore()
            op["news"] = [p[0] for p in self.spawned]
        elif do == "export":
            ret = self.export()
        elif do == "load_node":
            # 이름 붙인 탭 레이아웃(`slots.json`) — 새 탭으로, 또는 지금 탭에 덮어쓴다.
            spec = srv._serialize_node(sess.active_window.root)
            srv._load_slots = lambda: {"n": spec}
            srv.load_tab_layout(sess, "n", new_tab=op["new_tab"])
            op["spec"] = spec
            op["news"] = [p[0] for p in self.spawned]
        else:
            raise AssertionError(do)
        if self.spawned and "news" not in op:
            op["new"] = self.spawned[0][0]
        return ret

    def save_restore(self):
        """`layout.json` 을 쓰고 빈 서버에 다시 읽는다. 셸은 전부 새 패널이다."""
        srv = self.srv
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "layout.json")
            assert srv.save_layout(path)
            with open(path, encoding="utf-8") as fp:
                saved = json.load(fp)
            srv.sessions = {}
            assert srv.restore_layout(path)
        self.client.session = next(iter(srv.sessions.values()), None)
        return saved

    def export(self):
        """`resume.json` 의 `sessions` 칸. 패널 상태는 번호와 크기만 싣는다."""
        real = self.model.Pane.export_state
        self.model.Pane.export_state = lambda p, gfx_budget=None: {
            "host_pane_id": p.host_pane_id, "cols": 80, "rows": 24}
        try:
            for p in self.srv._all_panes():
                p.host_pane_id = None if p.content is not None else p.id + 1000
            self.srv._remotes = {}
            return json.loads(json.dumps(self.srv._resume_payload()))["sessions"]
        finally:
            self.model.Pane.export_state = real

    # ── 적기 ────────────────────────────────────────────────────────────
    def node(self, n):
        if isinstance(n, self.model.Split):
            return [n.id, n.orient, n.ratio, self.node(n.a), self.node(n.b)]
        return n.id

    def state(self):
        out = []
        for s in self.srv.sessions.values():
            s.active_tab            # 범위 밖 위치를 정본이 고치는 자리
            tabs = []
            for t in s.tabs:
                w = t.window
                assert t.index == len(tabs)
                bits = [w.zoomed, w.sync, w.border_status, w.auto_rename, t.pinned,
                        t.monitor_activity, t.monitor_bell]
                tabs.append([t.wid, t.name, "".join("1" if b else "0" for b in bits),
                             w.layout_idx, w.active_pane.id, [p.id for p in w.panes()],
                             self.node(w.root)])
            out.append([s.name, s.active_index, s.last_index, tabs])
        return out

    def layout(self):
        """`_layout_msg` 의 기하 칸과, 그 호출이 바꾼 PTY 크기."""
        if self.sess is None:
            return None
        sizes = []
        real = self.model.Pane.resize
        self.model.Pane.resize = lambda p, c, r: sizes.append([p.id, c, r])
        try:
            msg = self.srv._layout_msg(self.sess)
        finally:
            self.model.Pane.resize = real
        msg = json.loads(json.dumps(msg))
        for p in [*msg["panes"], msg["popup"] or {}]:
            for k in ("mouse", "mouse_sgr", "title"):
                p.pop(k, None)
        for t in msg["titlebars"]:
            t.pop("title")
        msg["resizes"] = sizes
        return msg


def run_case(name, script, cols=80, rows=24):
    """조작 열을 돌려 단계마다 상태를 적는다. `script(o, step)` 가 다음 조작을 내고 None 이면 끝."""
    o = Oracle(cols, rows)
    steps = []
    for i in itertools.count():
        op = script(o, i)
        if op is None:
            break
        op = dict(op)
        ret = o.apply(op)
        step = {"op": op, "state": o.state()}
        if ret is not None:
            step["ret"] = ret
        # 배치를 건너뛰는 단계도 둔다 — 새 노드의 자리는 다음 배치 전까지 옛 값이고, 방향 이동과
        # 방향 크기 조정이 그 값을 본다.
        if not op.pop("nolayout", False):
            step["layout"] = o.layout()
        steps.append(step)
    return {"name": name, "cols": cols, "rows": rows, "steps": steps,
            "tree_msg": o.srv._tree_msg()}


def fixed(*ops):
    ops = [{"do": "new_session"}, *ops]
    return lambda o, i: ops[i] if i < len(ops) else None


def hand_cases():
    sp = lambda o: {"do": "split", "orient": o}
    do = lambda d, **k: {"do": d, **k}
    four = [sp("lr"), sp("tb"), do("select_dir", dir="left"), sp("tb")]
    yield "나누기와 방향 이동", fixed(*four, *[do("select_dir", dir=d) for d in
                                       ("right", "down", "up", "left", "nowhere")]), 80, 24
    yield "프리셋 순환", fixed(*four, sp("lr"), *[do("cycle_layout")] * 6,
                          *[do("select_layout", preset=p) for p in
                            [*LAYOUTS, "even-h", "even-v", "없는것"]]), 101, 37
    yield "회전과 스왑", fixed(*four, do("rotate", fwd=True), do("rotate", fwd=False),
                          do("swap_pane", fwd=True), do("swap_pane", fwd=False),
                          do("swap_ids", a=1, b=3), do("swap_ids", a=1, b=1),
                          do("swap_ids", a=1, b=99)), 80, 24
    yield "제거와 형제 승격", fixed(*four, do("remove_pane", pane=2), do("last_pane"),
                             do("remove_pane", pane=1), do("remove_pane", pane=4),
                             do("remove_pane", pane=3)), 80, 24
    yield "줌", fixed(*four, do("zoom"), do("view", cols=60, rows=20), do("select_dir", dir="up"),
                    do("zoom"), do("zoom"), do("remove_pane", pane=4), do("zoom"), sp("lr"),
                    do("zoom"), do("border_status", value=True), do("popup", w=None, h=None),
                    do("popup", w=20, h=6), do("popup_close")), 120, 40
    yield "경계 끌기와 방향 크기 조정", fixed(
        *four, *[do("resize", split=s, ratio=r) for s, r in
                 ((1, .25), (2, .9), (3, 5.0), (1, -1.0), (9, .5), (1, .5))],
        *[do("resize_dir", dir=d, cells=c) for d, c in
          (("left", 3), ("right", 7), ("up", 2), ("down", 100), ("left", 100), ("right", .5))],
        do("split", orient="lr", nolayout=True), do("resize_dir", dir="left", cells=3)), 90, 30
    yield "떼기·합치기·옮기기", fixed(
        *four, do("break"), do("join", src=None, orient="lr"), do("break"), do("break"),
        do("new_tab"), do("join", src=0, orient="tb"), do("join", src=9, orient="tb"),
        do("join", src=-1, orient="tb"), do("export"), do("select_tab", index=0),
        do("move_to_tab", pane=1, to=1), do("move_to_tab", pane=2, to=0),
        do("move_to_tab", pane=999, to=1), do("move_to_tab", pane=2, to=77)), 80, 24
    yield "탭 이동과 고정", fixed(
        *[do("new_tab")] * 4, do("set_pinned", index=1, on=True), do("toggle_pin", index=0),
        do("new_tab"), do("move_current", where="right"), do("move_current", where="first"),
        do("move_tab_active", to=9), do("swap_tab", to=5), do("swap_tab", to=0),
        do("move_tab", index=4, to=0), do("move_tab", index=0, to=2), do("last_tab"),
        do("select_tab", index=5), do("move_current", where="left"), do("toggle_pin"),
        do("next_tab"), do("prev_tab"), do("prev_tab"), do("select_tab", index=-1), do("break"),
        sp("lr"), do("break"), do("save_restore"), do("load_node", new_tab=True)), 80, 24
    yield "뒷탭의 마지막 패널이 끝난다", fixed(
        do("new_tab"), do("new_tab"), do("select_tab", index=1), do("remove_pane", pane=1),
        do("last_tab"), do("kill_tab"), do("kill_tab")), 80, 24
    yield "콘텐츠 탭", fixed(
        do("content_tab", kind="info"), sp("lr"), do("break"), do("swap_pane", fwd=True),
        do("join", src=0, orient="tb"), do("select_tab", index=0), do("join", src=1, orient="tb"),
        sp("tb"), do("move_to_tab", pane=1, to=1), do("content_tab", kind="stats"),
        do("content_tab", kind="info"), do("content_tab", kind="gone"), do("save_restore"),
        do("select_tab", index=0), do("kill_tab")), 80, 24
    yield "세션 여럿", fixed(
        do("new_session", name="일"), do("new_session", name="일"), do("new_session"), sp("lr"),
        do("rename_session", name="0"), do("rename_session", name="앞"),
        do("switch_session", name="일"), do("switch_session", name="없음"),
        do("rename_session", name="뒤로"), do("save_restore"), do("kill_session", name="0"),
        do("kill_session", name="뒤로"), do("kill_session", name="앞"),
        do("kill_session", name="없음"), do("kill_session", name="일-1"), do("new_session")), 80, 24
    yield "이름", fixed(do("rename_tab", name="한글 \x1b[31m탭\r\n\x7f\x9b"), do("rename_tab", name="\x07"),
                     do("rename_tab", name="가" * 200), do("auto_rename", value=None),
                     do("monitor", which="activity", value=None),
                     do("monitor", which="bell", value=False), do("sync", value=None),
                     do("sync", value=True), do("border_status", value=None),
                     do("single_border", on=False), sp("lr")), 80, 24
    for cols, rows in ((3, 3), (4, 4), (6, 5), (12, 7)):
        yield f"아주 작은 화면 {cols}x{rows}", fixed(
            *four, sp("lr"), sp("tb"), do("zoom"), do("zoom"), do("select_layout", preset="tiled"),
            do("resize_dir", dir="right", cells=1), do("popup", w=None, h=None)), cols, rows


def random_script(seed, count):
    rng = random.Random(seed)
    single = ("lr", "tb")

    def script(o, i):
        if i >= count:
            return None
        if o.sess is None:
            return {"do": "new_session"}
        s, w = o.sess, o.sess.active_window
        ids = [p.id for p in w.panes()]
        every = [p.id for x in o.srv.sessions.values() for t in x.tabs for p in t.window.panes()]
        n = len(s.tabs)
        at = lambda: rng.randint(-1, n)
        maybe = lambda: rng.choice([None, True, False])
        splits, stack = [], [w.root]
        while stack:
            x = stack.pop()
            if isinstance(x, o.model.Split):
                splits.append(x.id)
                stack += [x.a, x.b]
        full = len(every) >= 11
        table = [
            (0 if full else 9, lambda: {"do": "split", "orient": rng.choice(single)}),
            (7 if full else 2, lambda: {"do": "remove_pane", "pane": rng.choice(every)}),
            (4 if splits else 0, lambda: {"do": "resize", "split": rng.choice(splits),
                                          "ratio": round(rng.uniform(-.1, 1.1), 3)}),
            (4, lambda: {"do": "resize_dir", "dir": rng.choice(["left", "right", "up", "down"]),
                         "cells": rng.randint(1, 12)}),
            (2, lambda: {"do": "rotate", "fwd": rng.random() < .5}),
            (2, lambda: {"do": "swap_pane", "fwd": rng.random() < .5}),
            (2, lambda: {"do": "swap_ids", "a": rng.choice(ids), "b": rng.choice(every)}),
            (2, lambda: {"do": "break"}),
            (3, lambda: {"do": "join", "src": rng.choice([None, at()]), "orient": rng.choice(single)}),
            (3, lambda: {"do": "move_to_tab", "pane": rng.choice(every), "to": at()}),
            (3, lambda: {"do": "zoom"}),
            (2, lambda: {"do": "select_layout", "preset": rng.choice(LAYOUTS)}),
            (2, lambda: {"do": "cycle_layout"}),
            (4, lambda: {"do": "select_dir", "dir": rng.choice(["left", "right", "up", "down"])}),
            (2, lambda: {"do": "select_id", "pane": rng.choice(every)}),
            (2, lambda: {"do": "cycle_pane"}),
            (2, lambda: {"do": "last_pane"}),
            (0 if full else 2, lambda: {"do": "new_tab"}),
            (0 if full else .5, lambda: {"do": "content_tab", "kind": rng.choice(["info", "stats"])}),
            (1, lambda: {"do": "kill_tab"}),
            (3, lambda: {"do": "select_tab", "index": at()}),
            (1, lambda: {"do": "next_tab"}),
            (1, lambda: {"do": "prev_tab"}),
            (1, lambda: {"do": "last_tab"}),
            (1, lambda: {"do": "move_tab_active", "to": at()}),
            (1, lambda: {"do": "swap_tab", "to": at()}),
            (1, lambda: {"do": "move_tab", "index": at(), "to": at()}),
            (1, lambda: {"do": "move_current",
                         "where": rng.choice(["left", "right", "first", "last", "?"])}),
            (1, lambda: {"do": "set_pinned", "index": at(), "on": rng.random() < .5}),
            (1, lambda: {"do": "toggle_pin", "index": rng.choice([None, at()])}),
            (.5, lambda: {"do": "sync", "value": maybe()}),
            (1, lambda: {"do": "border_status", "value": maybe()}),
            (1, lambda: {"do": "single_border", "on": rng.random() < .5}),
            (1, lambda: {"do": "view", "cols": rng.randint(3, 200), "rows": rng.randint(3, 70)}),
            (.4, lambda: {"do": "popup", "w": rng.choice([None, 0, 30, 500]),
                          "h": rng.choice([None, 10, 500])}),
            (.4, lambda: {"do": "popup_close"}),
            (0 if full else .4, lambda: {"do": "new_session",
                                         "name": rng.choice([None, "가", "나"])}),
            (.3, lambda: {"do": "switch_session", "name": rng.choice([*o.srv.sessions])}),
            (.2, lambda: {"do": "kill_session", "name": rng.choice([*o.srv.sessions])}),
            (.2, lambda: {"do": "rename_session", "name": rng.choice(["다", "라", "0"])}),
            (.4, lambda: {"do": "save_restore"}),
            (.8, lambda: {"do": "export"}),
            (0 if full else .4, lambda: {"do": "load_node", "new_tab": rng.random() < .5}),
        ]
        op = rng.choices([f for _, f in table], [k for k, _ in table])[0]()
        if rng.random() < .15:
            op["nolayout"] = True
        return op

    return script


def random_cases():
    views = [(80, 24), (200, 60), (120, 33), (41, 17), (9, 9), (211, 50), (100, 100), (23, 70)]
    for seed in range(24):
        cols, rows = views[seed % len(views)]
        yield f"난수 {seed}", random_script(seed, 45), cols, rows


# ── 되살리기 ────────────────────────────────────────────────────────────


def restore(sessions, alive):
    """저장된 세션들을 빈 서버에 되살린다. `alive` 는 host 에 살아 있는 패널 번호."""
    new = Oracle()
    new.srv._pty_host = SimpleNamespace(make_pane=lambda *a: None)
    new.srv._host_resume_alive = set(alive)
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "resume.json")
        with open(path, "w", encoding="utf-8") as fp:
            json.dump({"version": 1, "sessions": sessions}, fp)
        new.srv.restore_resume_state(path)
    return {"data": sessions, "alive": alive, "state": new.state()}


def resume_cases():
    """난수 트리를 `resume.json` 모양으로 내보내고, 일부를 죽이거나 망가뜨린 뒤 되살린다."""
    from pytmuxlib import model
    real = model.Pane.import_state
    model.Pane.import_state = lambda p, ps: None
    out = []
    try:
        for seed in range(100, 116):
            rng = random.Random(seed)
            script = random_script(seed, 40)
            o = Oracle()
            for i in range(40):
                o.apply(dict(script(o, i)))
            if o.sess is None:
                o.apply({"do": "new_session"})
            data = {"version": 1, "sessions": o.export()}
            alive = sorted(p.host_pane_id for p in o.srv._all_panes()
                           if p.host_pane_id is not None and (seed < 104 or rng.random() < .7))
            tabs = [t for s in data["sessions"] for t in s["tabs"]]
            if seed >= 108:
                hurt = rng.choice(tabs)
                hurt["window"]["root"] = rng.choice([
                    {"type": "split", "a": hurt["window"]["root"], "b": {"type": "pane", "pane": {}}},
                    {"type": "split", "orient": "lr", "a": hurt["window"]["root"]},
                    {"type": "pane", "content": {"kind": "gone", "args": {}}}])
            if seed >= 112:
                for key in ("zoomed", "auto_rename", "layout_idx", "active_pid"):
                    rng.choice(tabs)["window"].pop(key, None)
                rng.choice(tabs).pop("monitor_bell", None)
                rng.choice(data["sessions"])["active_index"] = rng.choice([-3, 50, None])
            out.append(restore(data["sessions"], alive))
        # 버린 탭 때문에 활성·직전 탭의 위치가 밀리는 경우. 0·2 번이 버려진다.
        good = lambda k: {"type": "pane", "pane": {"host_pane_id": k, "cols": 80, "rows": 24}}
        tabs = [{"name": f"t{k}", "pinned": k == 1, "window": {"root": good(k), "active_pid": k}}
                for k in range(5)]
        for active in (0, 1, 2, 3, 4, 9, -2, True, None, "1"):
            out.append(restore([{"name": "밀림", "tabs": tabs, "active_index": active,
                                 "last_index": 4 if active == 1 else 2}], [1, 3, 4]))
    finally:
        model.Pane.import_state = real
    return out


# ── 상태 없는 표 ────────────────────────────────────────────────────────


def tables():
    from pytmuxlib import server
    from pytmuxlib.model import Split
    ratios = [0.0, .05, .25, 1 / 3, .5, .625, 2 / 3, .95, 1.0]
    rects = []
    for n in [-1, 0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 21, 22, 80, 81, 200]:
        for r in ratios:
            for orient, box in (("lr", (2, 1, n, 9)), ("tb", (2, 1, 9, n))):
                rects.append([orient, r, box, Split.child_rects(orient, r, *box)])
    content = [[r, b, t, server.Server._content_rect(r, b, t)]
               for r in ((0, 0, 80, 24), (3, 4, 3, 3), (3, 4, 2, 9), (1, 1, 9, 2), (0, 0, 5, 1))
               for b in (True, False) for t in (True, False)]
    srv = server.Server.__new__(server.Server)
    popups = [[c, r, w, h, srv._popup_rect(c, r, w, h)]
              for c, r in ((80, 24), (10, 4), (33, 9), (201, 61))
              for w in (None, 0, 5, 40, 999) for h in (None, 3, 12, 999)]
    sizes = []
    rng = random.Random(7)
    sess = object()
    for mode in ("smallest", "latest", "largest", "focused"):
        for k in range(12):
            views = [[rng.randint(1, 200), rng.randint(1, 60), rng.choice([0, 1, 2, 5]),
                      rng.choice([0, 1, 3, 9])] for _ in range(k % 5)]
            srv.window_size = mode
            srv.clients = [SimpleNamespace(session=sess, cols=c, rows=r, last_active=a, focus_at=f)
                           for c, r, a, f in views]
            sizes.append([mode, views, srv._session_size(sess)])
    return {"rects": rects, "content_rects": content, "popups": popups, "sizes": sizes}


def lines(key, items):
    """배열을 한 원소에 한 줄로 — 통째로 들여쓰면 수십만 줄이 된다."""
    body = ",\n".join(json.dumps(x, ensure_ascii=False, separators=(",", ":")) for x in items)
    return f"{json.dumps(key)}: [\n{body}\n]"


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    ap = argparse.ArgumentParser()
    ap.add_argument("--pytmux", default=os.path.join(here, ".."))
    ap.add_argument("--out", default=os.path.join(here, OUT))
    args = ap.parse_args()
    sys.path.insert(0, os.path.abspath(args.pytmux))
    from pytmuxlib import content
    from pytmuxlib.claude import sessionrestore
    content.get = lambda kind: (SimpleNamespace(title=f"{kind} 탭") if kind in KNOWN_KINDS else None)
    sessionrestore.forget = lambda *a, **k: None
    sessionrestore.restore_emptied_server = lambda *a, **k: False

    cases = [run_case(*c) for c in [*hand_cases(), *random_cases()]]
    seen = {s["op"]["do"] for c in cases for s in c["steps"]}
    steps = sum(len(c["steps"]) for c in cases)
    if len(seen) < 40 or steps < 1000:
        sys.exit(f"조작이 모자라다: 종류 {len(seen)} · 단계 {steps}")
    resume = resume_cases()
    parts = [lines("_comment", ["python3 scripts/gen_layout_fixture.py 로 생성. 출처 = 정본 "
                                "model.Split·Window·Session, servertree, server, serverio._layout_msg, "
                                "serverpersist 를 직접 돌린 값."])]
    parts += [lines(k, v) for k, v in tables().items()]
    parts += [lines("cases", cases), lines("resume", resume)]
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as fp:
        fp.write("{\n" + ",\n".join(parts) + "\n}\n")
    print(f"사례 {len(cases)} · 단계 {steps} · 조작 종류 {len(seen)} · 되살리기 {len(resume)} "
          f"· {os.path.getsize(args.out) // 1024} KB → {args.out}")


if __name__ == "__main__":
    main()
