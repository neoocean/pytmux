#!/usr/bin/env python3
"""정본 **명령 표·옵션·control 한 줄**을 픽스처로 뽑는다 (pytmux-1035 · Rust 서버 `server::cmd`).

정본 `Server` 를 임시 폴더의 소켓 이름으로 **진짜 세우고**(데몬은 안 띄운다 · 소켓도 안 연다)
`_handle_cmd` 와 `handle_control` 을 그대로 부른다. 갈아 끼우는 것은 바깥일뿐이다: 셸 띄우기,
PTY 닫기와 쓰기, 화면 글, 클라로 보내기. 그 호출들이 `events` 로 남고 Rust 쪽 가짜 `Host` 가
같은 목록을 낸다.

담는 것:
- `table`·`names`·`controls` — 이름 전수
- `options` — 기본값, 읽기 사례, 고치기 사례
- `shlex` — 낱말 가르기
- `close_ask` — 두 언어의 닫기 확인 판
- `cases` — 명령 열. 단계마다 바깥일·트리·클라 상태·바뀐 파일을 적는다.

Rust 시험은 `crates/server/tests/cmd_table.rs`·`cmd_dispatch.rs`.

    python3 scripts/gen_srv_cmd_fixture.py [--pytmux ..]
"""

import argparse
import ast
import asyncio
import inspect
import json
import os
import random
import shlex
import sys
import tempfile
import textwrap
from types import SimpleNamespace

OUT = os.path.join("crates", "server", "tests", "fixtures", "cmd", "cmd.json")
KNOWN_KINDS = {"info", "stats"}
FIRST = {"remote_attach", "remote_detach", "remote_new_window"}


class FakePty:
    def __init__(self, oracle, pane):
        self.oracle, self.pane = oracle, pane

    def tree_capable(self):
        return self.oracle.tree_capable

    def write(self, data):
        self.oracle.events.append(["write", self.pane, data.decode("latin-1")])


class Oracle:
    """정본 서버 하나와 가짜 클라들."""

    def __init__(self, home, sizes, opts=None):
        from pytmuxlib import model, server
        for seq in (model._pid_seq, model._split_seq, model._win_seq):
            seq[0] = 0
        self.model = model
        self.dir = tempfile.mkdtemp(dir=home)
        self.srv = srv = server.Server(os.path.join(self.dir, "s.sock"))
        for path in (srv.opts_path, srv.slots_path, srv.layout_path):
            assert os.path.abspath(path).startswith(os.path.abspath(home)), path
        self.files = {"opts": srv.opts_path, "slots": srv.slots_path, "layout": srv.layout_path}
        self.events, self.closed = [], []
        self.fg, self.tree_capable, self.hold, self.restart_ok = {}, True, False, True
        self.killing, self.whole, self.last = False, False, {}
        self.patch()
        self.clients = [self.client(c, r, i) for i, (c, r) in enumerate(sizes)]
        srv.clients = list(self.clients)
        first = srv.new_session(*sizes[0])
        for c in self.clients:
            c.session = first
        self.events.clear()
        self.seen = {k: self.read(k) for k in self.files}

    def client(self, cols, rows, i):
        return SimpleNamespace(
            i=i, session=None, cols=cols, rows=rows, last_active=0.0, focus_at=0.0,
            remote_view=None, plugin_state={}, preview_wid=None, fold={}, fold_scroll={},
            _cells_at=1.0)

    def read(self, which):
        try:
            with open(self.files[which], encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return None

    def note(self, *event):
        self.events.append(list(event))

    def patch(self):
        srv, model, o = self.srv, self.model, self

        def spawn_pane(c, r, cwd=None, cmd=None, keep_shell=False):
            pane = model.Pane(-1, -1, max(3, c), max(3, r), history_limit=100)
            pane.pty = FakePty(o, pane.id)
            o.note("spawn", pane.id, c, r, cwd, cmd, keep_shell)
            return pane

        def content_pane(c, r, kind, args=None, vt_parser="native"):
            pane = model.Pane(-1, -1, c, r, history_limit=100)
            pane.content = {"kind": kind, "args": dict(args or {})}
            o.note("content", pane.id, c, r, kind, pane.content["args"])
            return pane

        def close_pty(pty, terminate=False, tree=False, **_):
            if pty is None:
                return False
            o.closed.append(pty.pane)
            o.whole = o.whole or tree
            return True

        async def send_to(client, msg):
            msg = json.loads(json.dumps(msg))
            if msg.get("t") == "version":
                msg.update(version="v", uptime=0, pid=0)
            o.note("send", client.i, msg)

        async def send_full(client, window_switch=None, **_):
            switched = bool(await window_switch()) if window_switch else False
            o.note("full", client.i, switched)

        def spawn(coro, _name=None):
            try:
                coro.send(None)
            except StopIteration:
                return
            raise AssertionError("기다리는 코루틴")

        def broadcast(sess):
            if srv.sessions.get(sess.name) is sess:
                o.note("broadcast", sess.name)

        def stop():
            o.note("stop", "kill" if o.killing else "empty")
            o.killing = False

        def restart(relaunch_clients=False):
            o.note("restart", relaunch_clients)
            return o.restart_ok

        async def warm(*_):
            return True

        save = srv._save_opts

        def save_opts():
            save()
            o.note("save")

        active = lambda sess: sess.active_window.active_pane
        model.Pane.content_pane = content_pane
        model.Pane.extract_range = lambda p, *at: f"{p.id}:{at}"
        srv.spawn_pane = spawn_pane
        srv._close_local_pty = close_pty
        srv._send_to = send_to
        srv._send_full = send_full
        srv._spawn = spawn
        srv._broadcast_session = broadcast
        srv._notify_no_sessions = stop
        srv.restart_server = restart
        srv._warm_tree = warm
        srv._save_opts = save_opts
        srv._pane_cwd = lambda p: f"/cwd/{p.id}"
        srv._pane_overview = lambda p: {"id": p.id}
        srv._queue_fg = lambda panes: []
        srv._fg_command_cached = lambda p: o.fg.get(p.id)
        srv._pane_text_lines = lambda p: [f"옛 {p.id}", "", ""]
        srv._reset_view = lambda p: o.note("reset", p.id)
        srv._reset_fold_view = lambda p: None
        srv._write_paste = lambda p, text: o.note("paste", p.id, text)
        srv.respawn_pane = lambda s: o.note("respawn", active(s).id)
        srv.clear_history = lambda s: o.note("clear", active(s).id)
        srv.pipe_pane = lambda s, cmd: o.note("pipe", active(s).id, cmd)
        srv._nudge_window_for_switch = lambda w: o.note("redraw", [p.id for p in w.panes()])
        srv._induce_redraw_all = lambda *a, **k: o.note("redraw", None)
        srv.set_remote_pinned = lambda s, i, v: o.note(
            "remote_pin", i, None if v is None else bool(v))
        srv._tab_preview_msg = lambda c, s, tab, *a, **k: {"t": "preview", "wid": tab.wid}
        srv.restart_check = lambda: {"ok": True}

        def prompt_clear(sess, value=None):
            value = None if value is None else bool(value)
            o.note("prompt_clear", active(sess).id, value)
            return True if value is None else value

        srv.set_prompt_clear = prompt_clear
        for name in ("_stop_pane_feed", "_attach_reader", "_content_feed_fallback",
                     "_write_restore_manifest", "_finish_pipe", "_log_error"):
            setattr(srv, name, lambda *a, **k: None)

    # ── 적기 ────────────────────────────────────────────────────────────
    def node(self, n):
        if isinstance(n, self.model.Split):
            return [n.id, n.orient, n.ratio, self.node(n.a), self.node(n.b)]
        return n.id

    def state(self):
        out = []
        for s in self.srv.sessions.values():
            s.active_tab
            tabs = []
            for t in s.tabs:
                w = t.window
                bits = [w.zoomed, w.sync, w.border_status, w.auto_rename, t.pinned,
                        t.monitor_activity, t.monitor_bell]
                tabs.append([t.wid, t.name, "".join("1" if b else "0" for b in bits),
                             w.layout_idx, w.active_pane.id, [p.id for p in w.panes()],
                             self.node(w.root)])
            pop = s.popup and [s.popup["pane"].id, s.popup["title"], s.popup["cmd"],
                               s.popup["want_w"], s.popup["want_h"]]
            out.append([s.name, s.active_index, s.last_index, tabs, pop or None])
        return out

    def view(self):
        out = []
        for c in self.clients:
            st = c.plugin_state
            ask = st.get("close-busy")
            out.append({
                "session": c.session.name if c.session else None,
                "preview": c.preview_wid,
                "overlays": {n: {str(p): s for p, s in d.items()}
                             for n, d in st.get("overlays", {}).items()},
                "facts": st.get("facts", {}),
                "ask": ask and [ask["action"], ask["wid"], ask["pane"]],
            })
        return out

    def step(self, op):
        """`op` = {"c": 클라, "msg": …} 또는 {"line": …} 또는 가짜 환경 {"env": {...}}."""
        self.events.clear()
        self.closed.clear()
        self.whole = False
        out = {"op": json.loads(json.dumps(op))}
        if "env" in op:
            for k, v in op["env"].items():
                if k == "fg":
                    self.fg = {int(p): n for p, n in v.items()}
                elif k == "buffers":
                    self.srv.buffers = list(v)
                elif k == "layout_file":
                    with open(self.files["layout"], "w", encoding="utf-8") as f:
                        json.dump(v, f)
                    self.seen["layout"] = v
                elif k == "slots_file":
                    with open(self.files["slots"], "w", encoding="utf-8") as f:
                        json.dump(v, f)
                    self.seen["slots"] = v
                elif k == "size":
                    c = self.clients[v[0]]
                    c.cols, c.rows, c.last_active = v[1:]
                else:
                    assert hasattr(self, k), k
                    setattr(self, k, v)
            return out
        # 셈이 자리를 보므로 화면 하나를 먼저 놓는다(라이브에서는 재동기가 한다).
        for s in self.srv.sessions.values():
            if s.active_window is not None:
                s.active_window.compute_layout(0, 0, 80, 24)
        if "line" in op:
            out["reply"] = self.srv.handle_control(op["line"])
        else:
            try:
                asyncio.run(self.srv._handle_cmd(
                    self.clients[op["c"]], dict(op["msg"], t="cmd")))
            except AssertionError:
                raise
            except Exception:           # noqa: BLE001 — 정본이 예외를 내는 인자도 사례다
                out["error"] = True
        out["events"] = json.loads(json.dumps(self.events))
        if self.closed:
            out["closed"] = [sorted(self.closed), self.whole]
        # 앞 단계와 같으면 안 적는다.
        for k, now in (("state", self.state()), ("view", json.loads(json.dumps(self.view())))):
            if now != self.last.get(k):
                self.last[k] = out[k] = now
        for k in self.files:
            now = self.read(k)
            if now != self.seen[k]:
                self.seen[k] = out[k] = now
        return out


# ── 사례 ────────────────────────────────────────────────────────────────────

def cmd(action, c=0, **kw):
    return {"c": c, "msg": {"action": action, **kw}}


def ctl(line):
    return {"line": line}


def env(**kw):
    return {"env": kw}


def hand_cases():
    one, two = [(80, 24)], [(100, 40), (80, 24)]
    four = [cmd("split"), cmd("split", orient="tb"), cmd("select_pane", dir="left"),
            cmd("split", orient="tb", path="home/x")]
    yield "나누기·이동·크기", two, [
        # 모르는 orient 는 뺀다 — 정본은 그 글을 트리에 담고 Rust 트리는 tb 로 읽는다(의도한 차이).
        *four, cmd("split", path="  current "),
        cmd("split", path="/abs dir"), cmd("split", path=3),
        cmd("select_pane", dir="right"), cmd("select_pane", dir="nowhere"), cmd("select_pane"),
        cmd("select_pane_id", id=1), cmd("select_pane_id", id="1"), cmd("select_pane_id", id=2.0),
        cmd("select_pane_id", id=999), cmd("cycle_pane"), cmd("last_pane"), cmd("last_pane"),
        cmd("resize", split_id=1, ratio=0.3), cmd("resize", split_id=2), cmd("resize", split_id=99),
        cmd("resize", split_id=1, ratio="넓게"), cmd("resize", split_id=1, ratio=9),
        cmd("resize_dir", dir="left"), cmd("resize_dir", dir="down", cells=5),
        cmd("resize_dir", dir="up", cells=0.5), cmd("resize_dir"),
        cmd("zoom"), cmd("split"), cmd("zoom"), cmd("zoom"),
        cmd("rotate"), cmd("rotate", forward=False), cmd("rotate", forward=0),
        cmd("swap_pane"), cmd("swap_pane", forward=False), cmd("swap_pane_to", id=1, to_id=2),
        cmd("swap_pane_to", id="1", to_id="3"), cmd("swap_pane_to", id="x", to_id=3),
        cmd("swap_pane_to"), cmd("select_layout"), cmd("select_layout", preset="even-horizontal"),
        cmd("select_layout", preset="없는것"), cmd("cycle_layout"), cmd("cycle_layout"),
        cmd("set_sync"), cmd("set_sync", value=False), cmd("set_sync", value="x"),
        cmd("set_border_status"), cmd("set_border_status", value=0), cmd("set_auto_rename"),
        cmd("set_auto_rename", value=None), cmd("set_auto_rename", value=[]),
        cmd("set_pane_title", title="제목"), cmd("set_pane_title"), cmd("respawn_pane"),
        cmd("save_tab_layout", name="t")]
    yield "탭", two, [
        cmd("new_window"), cmd("new_window", path="home", cmd="  top "), cmd("new_window", c=1),
        cmd("new_window", cmd="   "), cmd("new_window", cmd=5),
        cmd("select_window", index=1), cmd("select_window", index=0, redraw=True),
        cmd("select_window", index=0, redraw=True), cmd("select_window", index=0, wid=3),
        cmd("select_window", index=2, wid=777), cmd("select_window", index="1"),
        cmd("select_window", index=99), cmd("select_window", index=-1),
        cmd("select_window", index="가"), cmd("next_window"), cmd("next_window", redraw=True),
        cmd("next_window", redraw=1), cmd("prev_window", redraw=True), cmd("last_window"),
        cmd("last_window", redraw=True), cmd("set_pinned"), cmd("set_pinned", index=2, value=True),
        cmd("set_pinned", index=2, value=None), cmd("set_pinned", index=0),
        cmd("set_pinned", index=9, value=1), cmd("set_pinned", index=9), cmd("set_pinned", index="z"),
        cmd("new_window"), cmd("move_window", index=0), cmd("move_window", index="2"),
        cmd("move_window", index=50), cmd("move_window", index=None), cmd("swap_window", index=0),
        cmd("swap_window", index=1), cmd("move_tab", index=0, to=3), cmd("move_tab", index=3, to=99),
        cmd("move_tab", index=-1, to=0), cmd("move_tab"), cmd("move_current_tab", where="left"),
        cmd("move_current_tab", where="last"), cmd("move_current_tab"),
        cmd("rename_window", name="  새 이름 "), cmd("rename_window", name="  "),
        cmd("rename_window"), cmd("rename_window", name=12), cmd("rename_window", name="줄\n바꿈\x1b[0m"),
        cmd("set_monitor"), cmd("set_monitor", which="bell"), cmd("set_monitor", which="bell", value=True),
        cmd("set_monitor", which="activity", value=False), cmd("set_monitor", which="이상"),
        cmd("tab_preview", wid=2, on=True), cmd("tab_preview", wid=2, on=False),
        cmd("tab_preview", wid=2.0, on=True), cmd("tab_preview", wid=2, on=1),
        cmd("tab_preview", wid=99, on=True), cmd("tab_preview", c=1, wid=1, on=True),
        cmd("tab_preview", c=1, wid=3, on=False), cmd("tab_preview", c=1, wid=1, on=True),
        cmd("tab_preview", c=1, wid=1, on=False), cmd("request_tree")]
    yield "떼기·합치기·옮기기", one, [
        *four, cmd("break_pane"), cmd("join_pane"), cmd("break_pane"), cmd("break_pane"),
        cmd("break_pane"), cmd("join_pane", src=0, orient="lr"), cmd("join_pane", src="0"),
        cmd("join_pane", src=-1), cmd("join_pane", src=99), cmd("new_window"),
        cmd("move_pane_to_tab", id=1, to=0), cmd("move_pane_to_tab", id=1, to=1),
        cmd("move_pane_to_tab", id=5, to=0), cmd("move_pane_to_tab", to=0),
        cmd("move_pane_to_tab", id=1), cmd("move_pane_to_tab", id=1, to=77),
        cmd("join_pane", src=1), cmd("join_pane", src=0)]
    yield "콘텐츠 탭", two, [
        cmd("open_content", kind="info", args={"a": 1}), cmd("open_content", kind="stats"),
        cmd("open_content", kind="info"), cmd("open_content", kind="nope"),
        cmd("open_content", kind="N" * 50), cmd("open_content", kind=4), cmd("open_content"),
        cmd("split"), cmd("respawn_pane"), cmd("swap_pane"), cmd("swap_pane_to", id=1, to_id=2),
        cmd("break_pane"), cmd("join_pane"), cmd("move_pane_to_tab", id=1, to=0), cmd("zoom"),
        cmd("request_content", pane=2), cmd("request_content", pane="3", _req_token="r1"),
        cmd("request_content", pane=1), cmd("request_content", pane=True), cmd("request_content"),
        cmd("save_layout"), cmd("kill_pane"), cmd("kill_window"),
        cmd("open_content", kind="info", args={"big": "x" * 5000}), cmd("select_window", index=0),
        cmd("join_pane", src=1), cmd("move_pane_to_tab", id=1, to=1), cmd("kill_window")]
    yield "세션", two, [
        cmd("new_session", name=" 둘 "), cmd("new_session", c=1), cmd("new_session", name="둘"),
        cmd("rename_session", name="하나"), cmd("rename_session", name="둘"), cmd("rename_session"),
        cmd("switch_session", name="둘"), cmd("switch_session", name="없음"), cmd("switch_session"),
        cmd("switch_session", c=1, name="둘"), cmd("detach_others"), cmd("new_window"),
        cmd("kill_session", name="없음"), cmd("kill_session", name="0"),
        cmd("kill_session"), cmd("kill_window", c=1), cmd("request_tree"),
        cmd("kill_server"), cmd("restart_server"), cmd("kill_session", c=1),
        cmd("kill_session"), cmd("next_window"), cmd("new_window"), cmd("next_window")]
    yield "세션이 비어도 사는 서버", two, [
        cmd("set_exit_empty", value=False), cmd("split"), cmd("kill_pane"), cmd("kill_pane"),
        cmd("kill_pane"), cmd("zoom"), cmd("new_window"), cmd("new_window", c=1),
        cmd("kill_window", c=1), cmd("close_window", c=1), cmd("new_window"),
        cmd("kill_session"), cmd("new_window"), cmd("set_exit_empty"), cmd("kill_window")]
    yield "마지막 패널", one, [
        cmd("popup_open", cmd="htop"), cmd("new_session"), cmd("kill_pane"),
        cmd("popup_open", cmd="a"), cmd("kill_pane")]
    yield "닫기 확인", two, [
        *four, env(fg={"1": "bash", "2": "/usr/bin/vim", "3": "vim", "4": "PowerShell"}),
        cmd("select_pane_id", id=1), cmd("kill_pane", ask=1), cmd("select_pane_id", id=2),
        cmd("kill_pane", ask=True), cmd("plugin_action", id="close-busy", do="esc"),
        cmd("plugin_action", id="close-busy", do="apply"), cmd("kill_pane", ask=True),
        cmd("new_window"), cmd("plugin_action", id="close-busy", do="apply"),
        cmd("plugin_action", c=1, id="close-busy", do="apply"), cmd("select_window", index=0),
        env(fg={"3": "a", "4": "b"}), cmd("kill_window", ask=True), cmd("select_window", index=1),
        cmd("plugin_action", id="close-busy", do="apply"),
        *four, env(fg={str(i): f"p{i}" for i in range(20)}, tree_capable=False),
        cmd("split"), cmd("split"), cmd("close_window", ask=True), cmd("new_window"),
        cmd("plugin_action", id="close-busy", do="apply"), cmd("close_window", ask=True),
        cmd("new_window"), cmd("select_window", index=0), cmd("close_window"),
        cmd("plugin_action", id="close-busy", do="apply"), cmd("kill_pane", ask=True),
        cmd("kill_window"), cmd("plugin_action", id="close-busy", do="apply")]
    yield "버퍼와 글", one, [
        cmd("request_buffers"), cmd("paste_buffer"), cmd("set_buffer", text="첫 줄\n둘째"),
        cmd("set_buffer", text=""), cmd("set_buffer"), cmd("set_buffer", text="나" * 60),
        cmd("set_buffer", text="\n앞이 빈"), cmd("set_buffer", text="a\x0bb"),
        cmd("request_buffers"), cmd("request_buffers", _req_token=7),
        cmd("paste_buffer", index=1), cmd("paste_buffer", index=99), cmd("paste_buffer", index=-1),
        cmd("paste_buffer", index="2"), cmd("paste_buffer", index=None), cmd("paste", text="글"),
        cmd("paste", text="글", pane=1), cmd("paste", text=""), cmd("paste", text=5),
        cmd("popup_open", cmd="fzf", w=30, h=9), cmd("paste", text="팝업", pane=2),
        cmd("paste", text="트리", pane=1), cmd("copy_range", pane=2, y0=1, x0=2, y1=3, x1="4"),
        cmd("copy_range", pane=1, y0=1.9, x0=True, y1=None), cmd("copy_range", pane=77, _req_token=[1]),
        cmd("copy_range"), env(hold=True), cmd("paste", text="붙듦"), env(hold=False),
        cmd("capture_pane"), cmd("capture_pane", full=True), cmd("clear_history"),
        cmd("pipe_pane", cmd="cat > x"), cmd("pipe_pane"),
        env(buffers=[str(i) for i in range(50)]), cmd("set_buffer", text="새것"),
        cmd("request_buffers")]
    yield "팝업", two, [
        cmd("popup_close"), cmd("popup_open"), cmd("popup_open", cmd="  "),
        cmd("popup_open", cmd=" ls -la ", title="제" * 50), cmd("popup_open", cmd="b", w=5, h=2),
        cmd("popup_open", cmd="c", w=0, h=None, title=""), cmd("popup_open", cmd="d", w=500, h=500),
        cmd("popup_close"), cmd("set_window_size", value="largest"), cmd("popup_open", cmd="e"),
        env(size=[1, 50, 12, 5.0]), cmd("set_window_size", value="latest"), cmd("popup_open", cmd="f"),
        cmd("split")]
    slot = {"type": "split", "orient": "lr", "ratio": 0.3, "a": {"type": "pane", "title": "왼"},
            "b": {"type": "split", "orient": "tb", "a": {"type": "pane"},
                  "b": {"type": "pane", "content": {"kind": "gone"}}}}
    yield "레이아웃 파일", two, [
        *four, cmd("list_layouts"), cmd("save_tab_layout", name=" 넷 "), cmd("save_tab_layout"),
        cmd("save_tab_layout", name="가"), cmd("save_tab_layout", name="B"), cmd("list_layouts"),
        cmd("new_window"), cmd("load_tab_layout", name="넷"), cmd("load_tab_layout", name="가", new=True),
        cmd("load_tab_layout", name="없음"), cmd("load_tab_layout"),
        env(slots_file={"s": slot, "빈": {}, "c": {"type": "pane", "content": {"kind": "info"}}}),
        cmd("load_tab_layout", name="s", new=1), cmd("load_tab_layout", name="빈"),
        cmd("load_tab_layout", name="c", new=True), cmd("select_window", index=0),
        cmd("save_layout"), cmd("restore_layout"), cmd("request_tree"),
        env(layout_file={"sessions": [
            {"name": "x", "windows": [{"name": "w", "root": slot, "pinned": 1},
                                      {"root": {"type": "pane"}}]},
            {"name": "콘", "windows": [{"root": {"type": "pane", "content": {"kind": "info"}}}]}]}),
        cmd("restore_layout"), cmd("switch_session", name="x")]
    yield "조회와 기능", two, [
        cmd("request_version"), cmd("request_restart_check"), cmd("debug_stats"),
        cmd("split"), cmd("request_redraw"), cmd("request_redraw", scope="window"),
        cmd("set_prompt_clear"), cmd("set_prompt_clear", value=False), cmd("set_prompt_clear", value=1),
        cmd("set_capture"), cmd("plugin_cmd", name="Replay "), cmd("plugin_open", name="record"),
        cmd("plugin_cmd", name="ime", args=["off"]), cmd("plugin_open", name="ime", args=["", "on"]),
        cmd("plugin_cmd", name="prompt-clear-message", args=["새", "글"]),
        cmd("plugin_open", name="prompt-clear-message", args=[]),
        cmd("plugin_cmd", name="ncd", args=["", "/x"]), cmd("plugin_open", name="ncd", args=["", "/x"]),
        cmd("plugin_cmd", name="none"), cmd("plugin_open", name="none"), cmd("plugin_cmd"),
        cmd("plugin_cmd", name="pc-queue"), cmd("plugin_action", id="ncd", do="enter", row=3, input="q"),
        cmd("plugin_action", id="none", do="x"), cmd("plugin_action"),
        # 은퇴한 파일 관리자(pytmux-1057) — 이름·화면 id·옛 요청이 전부 안내로 답한다.
        cmd("plugin_cmd", name="mdir"), cmd("plugin_open", name=" M ", args=["/x"]),
        cmd("plugin_action", id="mdir", do="enter", row=0, input="/x"),
        cmd("plugin_action", id="mdir-ow", do="apply"), cmd("plugin_action", id="mdir-arc", do="esc"),
        cmd("plugin_action", id="MDIR", do="x"), cmd("request_mdir_list", path="/x"),
        cmd("request_mdir_op", op="rename", src=["no-such-1057"], dst="no-such-1057b"),
        cmd("request_mdir_op"),
        cmd("request_mdir_view", path="/x"), cmd("request_mdir_arc", path=5),
        cmd("plugin_overlay", name="clock", pane=1, on=True),
        cmd("plugin_overlay_action", name="clock", pane=1, do="next"),
        cmd("plugin_overlay_action", name="clock", pane=2, do="next"),
        cmd("plugin_overlay_action", name="없음", pane=1),
        cmd("plugin_overlay", c=1, name="clock", pane=1, on=1), cmd("plugin_overlay", name="clock", pane=2, on=1),
        cmd("plugin_overlay", name="clock", pane=1, on=True), cmd("plugin_overlay", name="clock", pane=1),
        cmd("plugin_overlay", name="clock", pane=2, on=False), cmd("plugin_overlay", pane=2, on=True),
        cmd("plugin_overlay", name="clock"), cmd("client_fact", name="ime", value="ko"),
        cmd("client_fact", name="n", value=5), cmd("client_fact", name="long", value="가" * 40),
        cmd("client_fact", name="ime", value=""), cmd("client_fact", name="n"),
        cmd("client_fact", value="x"),
        # 이름 동기화는 은퇴했다(pytmux-1056) — 옛 액션 셋 · 이름 · 화면 id 가 은퇴 안내로 답하고
        # 아무것도 저장하지 않는다.
        cmd("namesync_set", rules=[{"path": " /a ", "keyword": "b\x00 "}, {"path": "/c"}, 5]),
        cmd("namesync_set", _req_token="z"), cmd("namesync_get"), cmd("namesync_get", _req_token=5),
        cmd("plugin_open", name="namesync"), cmd("plugin_cmd", name="NSync", args=["x"]),
        cmd("plugin_cmd", name="namesync-auto", args=["off"]),
        cmd("plugin_action", id="namesync", do="enter", row=0),
        cmd("plugin_action", id="namesync-form", do="apply", input="/x"),
        cmd("plugin_action", id="NameSync", do="x"),
        cmd("모르는 것"), cmd("set_claude_account"),
        cmd("join_pane", src=5), cmd("move_tab", index=0, to=True), cmd("swap_window", index=1)]
    yield "control", two, [ctl(x) for x in [
        "", "   ", 5, None, ["ls"], "new", "new-session -s 'a b'", "new -s", "neww -t 'a b' -c /tmp",
        "newt -c", "splitw", "splitw -h -c ~", "split-window -t 'a b' -v", "selectw 0", "selectw -t 0 1",
        "selectw -3", "selectw x", "selectt 99", "renamew -t 새 이름", "renamew '따옴표 이름'", "renamew",
        "rename-tab a\\ b", "neww", "move-tab-left", "move-tab-first", "move-tab-last", "move-tab-right",
        "layout-save 넷 -x", "save-tab-layout", "layout-load 넷", "layout-load -n 넷", "layout-load 없음",
        "send ls Enter", "send-keys C-c C-Z Tab Space Escape BSpace -x C-1 C- C-ab 한글", "send -x", "send",
        "single-border", "single-border on off", "pane-border off", "win-mouse-motion", "winsize",
        "window-size SMALLEST", "window-size 이상", "history-limit", "history-limit 50", "history-limit x",
        "history-limit 1_000", "vt-parser", "vt-parser PYTE", "vt-parser none", "exit-empty off",
        "exit-empty", "coalesce", "coalesce-repaints on", "nest-attach off", "nest-auto-attach",
        "exit-bang", "prompt-history-bar", "namesync-auto", "namesync-auto off", "namesync", "NSync x",
        "claude-restore off", "claude-restore",
        "shell-integration", "shell-integration on", "auto-redraw", "claude-auto-redraw 깨짐",
        "auto-redraw on", "claude-auto-redraw", "claude-auto-yes", "auto-yes on", "claude-edit-exact on",
        "claude-edit-exact", "prompt-clear", "prompt-clear-mode off", "capture-output", "Record",
        "mdir", "M /tmp",
        "모르는 명령", "new-session -t none", "zoom -t none", "kill-session -t none",
        "kill-window -t 0-", "restart", "restart-all", "close-tab", "killw", "kills -t 'a b'",
        "killt 'unclosed", "kills", "kill-tab", "kills", "neww", "kill-server", "exit-bang"]]
    # 정본은 틀린 값을 **쓸 때** 예외를 낸다. 쓸 자리가 없으면(맞는 분할이 없다 · 탭이 하나다) 조용하다.
    yield "쓰이지 않는 틀린 인자", one, [
        cmd("resize", split_id=99, ratio="x"), cmd("resize", ratio=None), cmd("resize", split_id="x", ratio=[]),
        cmd("resize_dir", dir="left", cells="x"), cmd("resize_dir", cells=None),
        cmd("join_pane", src="x"), cmd("join_pane", src=True), cmd("join_pane", src=[]),
        cmd("split"), cmd("resize_dir", dir="up", cells="x"), cmd("resize_dir", dir="left", cells="x"),
        cmd("resize", split_id=1, ratio=None), cmd("resize", split_id=1, ratio=True),
        cmd("new_window"), cmd("join_pane", src="x"), cmd("join_pane", src=True),
        cmd("join_pane", src=False), cmd("join_pane", src=True)]
    yield "control — 못 하는 재시작", one, [
        env(restart_ok=False), ctl("restart-server"), ctl("full-restart"),
        ctl("restart-client-server"), cmd("restart_server")]
    yield "옵션", two, [
        *[cmd(a, **kw) for a in (
            "set_single_border", "set_win_mouse_motion", "set_coalesce", "set_nest_auto_attach",
            "set_exit_empty", "set_exit_bang", "set_prompt_history_bar", "set_namesync_auto",
            "set_claude_restore", "set_claude_auto_yes", "set_ime_indicator", "set_shell_integration")
          for kw in ({}, {"value": True}, {"value": 0}, {"value": "off"}, {"value": None})],
        *[cmd("set_window_size", value=v) for v in (
            None, None, None, None, " Latest ", "이상", 5, "smallest", True)],
        *[cmd("set_history_limit", value=v) for v in (
            None, True, "x", 5, " 300 ", 1e5, 10**9, "+5_00", [], "-7")],
        *[cmd("set_vt_parser", value=v) for v in ("pyte", "PYTE", None, 3, "native", "")],
        *[cmd("set_claude_auto_redraw", value=v) for v in (
            None, None, "", "IDLE", True, "x", "corruption", False)],
        *[cmd("set_prompt_clear_message", msg=v) for v in ("", "  ", " 글 \n", 5, None)],
        *[cmd("set_ph_max_lines", n=v) for v in (None, None, None, 0, 9, "2", "x", 1.9, True)],
        *[cmd("set_ime_autoswitch", value=v) for v in (None, None, "claude", None, "x", "suggest", 3, "off")],
        *[cmd("set_ime_autoswitch_mode", value=v) for v in (True, 1, "on", None)]]


def random_case(seed, steps):
    """트리를 바꾸는 명령의 난수 열. 번호는 있을 법한 값과 빗나간 값을 섞는다."""
    rnd = random.Random(seed)
    n = lambda: rnd.choice([0, 0, 1, 1, 2, 3, 4, -1, 9])
    pane = lambda: rnd.randint(1, 14)
    ops = [
        (6, lambda: cmd("split", orient=rnd.choice(["lr", "tb"]))), (4, lambda: cmd("new_window")),
        (2, lambda: cmd("kill_pane")), (1, lambda: cmd("kill_window")), (1, lambda: cmd("close_window")),
        (3, lambda: cmd("select_pane", dir=rnd.choice(["left", "right", "up", "down"]))),
        (2, lambda: cmd("select_pane_id", id=pane())), (1, lambda: cmd("cycle_pane")),
        (1, lambda: cmd("last_pane")), (2, lambda: cmd("zoom")), (2, lambda: cmd("cycle_layout")),
        (2, lambda: cmd("rotate", forward=rnd.random() < .5)),
        (2, lambda: cmd("swap_pane", forward=rnd.random() < .5)),
        (2, lambda: cmd("swap_pane_to", id=pane(), to_id=pane())), (2, lambda: cmd("break_pane")),
        (3, lambda: cmd("join_pane", src=rnd.choice([None, n()]), orient=rnd.choice(["lr", "tb"]))),
        (3, lambda: cmd("move_pane_to_tab", id=pane(), to=n())),
        (3, lambda: cmd("select_window", index=n(), redraw=rnd.random() < .5)),
        (1, lambda: cmd("next_window")), (1, lambda: cmd("prev_window")), (1, lambda: cmd("last_window")),
        (2, lambda: cmd("move_window", index=n())), (2, lambda: cmd("swap_window", index=n())),
        (2, lambda: cmd("move_tab", index=n(), to=n())),
        (2, lambda: cmd("move_current_tab", where=rnd.choice(["left", "right", "first", "last"]))),
        (2, lambda: cmd("set_pinned", index=rnd.choice([None, n()]))),
        (2, lambda: cmd("resize", split_id=rnd.randint(1, 9), ratio=rnd.random())),
        (2, lambda: cmd("resize_dir", dir=rnd.choice(["left", "right", "up", "down"]), cells=rnd.randint(1, 9))),
        (1, lambda: cmd("open_content", kind=rnd.choice(["info", "stats"]))),
        (1, lambda: cmd("new_session")), (1, lambda: cmd("switch_session", name=str(rnd.randint(0, 3)))),
        (1, lambda: cmd("popup_open", cmd="x")), (1, lambda: cmd("popup_close")),
        (1, lambda: cmd("kill_session", name=str(rnd.randint(0, 5)))),
        (1, lambda: cmd("set_exit_empty", value=False)),
        (1, lambda: cmd("rename_window", name=f"t{rnd.randint(0, 9)}")),
    ]
    out = [cmd("set_exit_empty", value=False)]
    for _ in range(steps):
        op = rnd.choices([f for _, f in ops], [w for w, _ in ops])[0]()
        op["c"] = rnd.choice([0, 0, 1])
        out.append(op)
    return f"난수 {seed}", [(120, 45), (90, 30)], out


LOADS = [
    None, {}, [], 5,
    {"single_border": 0, "win_mouse_motion": "", "coalesce_repaints": None, "exit_empty": "false"},
    {"window_size": " Smallest "}, {"window_size": 7}, {"window_size": None},
    {"vt_parser": "pyte"}, {"vt_parser": 3}, {"vt_parser": "이상"},
    *[{"history_limit": v} for v in (None, True, 5, 50_000, 1e4, "700", " 1_000 ", "x", -3, 10**12, [1])],
    {"remote_allowed_hosts": "h1"}, {"remote_allowed_hosts": ["a", 5, None]}, {"remote_allowed_hosts": {"a": 1}},
    {"exit_bang": False, "prompt_history_bar": False, "namesync_auto": False, "claude_restore": False,
     "nest_auto_attach": False, "모름": 1},
    {"claude_auto_redraw": True, "prompt_clear_message": None, "claude_auto_yes": 1,
     "claude_edit_exact": "y", "ph_max_lines": "2", "namesync_rules": [{"path": "/a", "keyword": "k"}],
     "ime_show": False, "ime_autoswitch": "off", "shell_integration": False},
    {"claude_auto_yes": True, "plugin_opts": {"claude_auto_yes": False, "claude_auto_redraw": "IDLE"}},
    {"plugin_opts": {"claude_auto_redraw": 3, "prompt_clear_message": 5, "ph_max_lines": 99,
                     "ime_show": 0, "ime_autoswitch": "없음", "ime_autoswitch_mode": "on",
                     "shell_integration": 0, "모름": {"a": [1]}}},
    {"plugin_opts": {"ph_max_lines": None, "ime_autoswitch": "claude", "ime_autoswitch_mode": True,
                     "capture": True, "token_sync": 1, "token_debug": 0}},
    {"plugin_opts": {"ph_max_lines": 0.5, "ime_autoswitch": None}}, {"plugin_opts": []}, {"plugin_opts": None},
    {"plugin_opts": {"namesync_rules": [
        {"path": " p ", "keyword": "\x01k\x7f ", "host": " H ", "os": None, "더": 1},
        {"path": "", "keyword": "k"}, {"path": "p", "keyword": "\x00"}, {"path": 5, "keyword": 6}, "x"]}},
    {"plugin_opts": {"namesync_rules": "x"}},
    # 은퇴한 이름 동기화의 규칙(pytmux-1056)은 **읽은 그대로** 남는다 — 정제하지 않는다. 아주 옛 판의
    # 최상위 칸은 `plugin_opts` 밑으로 옮겨 쥐고, 둘 다 있으면 `plugin_opts` 가 이긴다.
    {"namesync_rules": [{"path": "/top", "keyword": "t"}], "namesync_auto": True},
    {"namesync_rules": [{"path": "/top", "keyword": "t"}],
     "plugin_opts": {"namesync_rules": [{"path": "/nested", "keyword": "n"}]}},
    {"namesync_rules": None}, {"namesync_rules": "x", "plugin_opts": {"모름": 1}},
    # 토글 `namesync_auto` 는 설정값이라 어디에 있든 버린다(규칙만 남는다).
    {"plugin_opts": {"namesync_auto": True, "namesync_rules": [{"path": "/kept", "keyword": "k"}]}},
    {"plugin_opts": {"namesync_auto": False}},
    {"claude_rules": "  옛 규칙\n둘 \n"}, {"claude_rules": "위", "plugin_opts": {"claude_rules": "아래"}},
    {"claude_rules": "위", "plugin_opts": {"claude_rules": ""}}, {"claude_rules": 5},
    {"disabled_plugins": ["claude-exit-bang", "claude-prompt-history", "claude-name-sync", "ime-indicator",
                          "blocks", "claude-code", "rec", "ncd", 3]},
    {"disabled_plugins": ["blocks", "claude-code"], "plugin_opts": [], "claude_auto_yes": True},
    {"disabled_plugins": ["blocks", "claude-exit-bang", "blocks"], "disabled_plugins_migrated": ["blocks", "x"],
     "plugin_opts": {"shell_integration": True}},
    {"disabled_plugins": ["ncd"]}, {"disabled_plugins": "blocks"}, {"disabled_plugins_migrated": ["a"]},
]

LINES = [
    "", " ", "a b", "a  b\tc\r\nd", "'a b' c", '"a b"c', "a'b'c", "''", '""', "a '' b", r"a\ b", r"\a", "\\\n",
    'a "b\\"c"', r'"\$x \`y \n \\"', r"'\a'", "'열린", '"열린', "끝\\", '"끝\\', "a#b # c", "전각\u3000공백",
    "a\x0bb", "a\u00a0b", "\"줄\\\n바꿈\"", "x\x1cy 'z",
]

NAME_ARGS = [
    [], ["on"], ["off"], ["toggle"], ["On"], ["on", "off"], [" 2 "], ["-4"], ["x", "7"], ["corruption"], ["IDLE"],
    ["깨짐", "on"], ["", "완료"], ["-c"], ["CLEAR"], ["둘", " 말 "], [" Suggest"], ["claude", "off"], ["x"],
]


# ── 뽑기 ────────────────────────────────────────────────────────────────────

def control_names(server, claude, cmdmap):
    """`handle_control` 이 이름으로 견주는 글자 전부. 소스를 걸어 모아 빠뜨리지 않는다."""
    src = textwrap.dedent(inspect.getsource(server.Server.handle_control))
    names = set()
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, ast.Compare) and isinstance(node.left, ast.Name) and node.left.id == "c":
            for right in node.comparators:
                names |= {x.value for x in ast.walk(right)
                          if isinstance(x, ast.Constant) and isinstance(x.value, str)}
    names |= set(server.Server._ONOFF_CONTROLS) | set(claude._CLI_TOGGLES) | set(claude._CLI_SETTERS)
    return sorted(names | {"shell-integration"} | set(cmdmap.RETIRED_COMMANDS))


def load_cases(server, home):
    for data in LOADS:
        d = tempfile.mkdtemp(dir=home)
        sock = os.path.join(d, "s.sock")
        probe = server.Server(sock)
        path = probe.opts_path
        assert os.path.abspath(path).startswith(os.path.abspath(home)), path
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f)
        before = os.stat(path).st_mtime_ns, open(path, "rb").read()
        srv = server.Server(sock)
        saved = (os.stat(path).st_mtime_ns, open(path, "rb").read()) != before
        retired = [n for n in os.listdir(d) if n.endswith(".claude-rules.retired.txt")]
        text = None
        if retired:
            with open(os.path.join(d, retired[0]), encoding="utf-8") as f:
                text = f.read()
        srv._save_opts()
        with open(path, encoding="utf-8") as f:
            yield {"in": data, "out": json.load(f), "save": saved, "retired": text}


def split_line(line):
    try:
        return shlex.split(line)
    except ValueError:
        return line.split()


def lines(key, items):
    body = ",\n".join("  " + json.dumps(x, ensure_ascii=False) for x in items)
    return f" {json.dumps(key)}: [\n{body}\n ]"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pytmux", default=os.path.join("..",))
    ap.add_argument("--out", default=OUT)
    args = ap.parse_args()
    sys.path.insert(0, os.path.abspath(args.pytmux))
    sys.dont_write_bytecode = True
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as home:
        # 라이브 상태와 사용자 설정을 건드리지 않는다.
        os.environ["PYTMUX_HOME"] = home
        os.environ["PYTMUX_CONFIG"] = os.path.join(home, "config")
        os.environ["PYTMUX_CLAUDE_USAGE_API"] = "0"
        open(os.environ["PYTMUX_CONFIG"], "w").close()
        text, summary = build(home)
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    with open(args.out, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    print(f"{args.out}: {summary}")


def build(home):
    from pytmuxlib import (claude, closeask, content, featurecalls_io, featurecalls_screens, i18n, ipc,
                           pty_backend, server, servercmd, serverdiag)
    from pytmuxlib.claude import cmdmap, sessionrestore
    from pytmuxlib.claude.prompthistory import cmdmap as ph_cmdmap
    from pytmuxlib.ime import cmdmap as ime_cmdmap
    assert os.path.abspath(ipc.default_state_dir()).startswith(os.path.abspath(home))
    i18n.set_locale("ko")
    pty_backend.IS_WINDOWS = True       # 새 탭의 명령을 `keep_shell` 로 넘기는 갈래
    os.path.expanduser = lambda p: "/home" + p[1:] if p == "~" or p.startswith("~/") else p
    oracle = [None]

    def provider(kind):
        if not isinstance(kind, str) or kind not in KNOWN_KINDS:
            return None
        data = (lambda srv: {"k": kind}) if kind == "info" else (lambda srv: None)
        return SimpleNamespace(title=f"{kind} 탭", data=data)

    def screen(srv, sess, req):
        o = oracle[0]
        client = next(c.i for c in o.clients if c.plugin_state is req["state"])
        o.note("screen", client, {k: v for k, v in req.items() if k != "state"})
        return [] if (req.get("name") or req.get("id")) == "ncd" else None

    def overlay(srv, sess, req):
        req["state"]["n"] = req["state"].get("n", 0) + 1
        oracle[0].note("overlay", req["name"], req["pane"], req["do"])

    def stopping(srv, reason):
        oracle[0].killing = reason == "kill"

    content.get = provider
    featurecalls_screens.plugin_screen = screen
    featurecalls_screens.plugin_overlay_action = overlay
    featurecalls_io.server_paste_held = lambda *a: oracle[0].hold
    serverdiag.collect_stats = lambda srv: {"n": 1}
    server._screen_texts = lambda s: ["화면", "글", ""]
    sessionrestore.forget = sessionrestore.pane_eof = lambda *a, **k: None
    sessionrestore.restore_emptied_server = lambda srv: False
    sessionrestore.stopping = stopping
    sessionrestore.controller = lambda srv: SimpleNamespace(
        option_changed=lambda: oracle[0].note("restore_changed", srv.claude_restore))

    asks = []
    for loc in ("ko", "en"):
        i18n.set_locale(loc)
        for action in ("kill_pane", "kill_window", "close_window"):
            for procs in (["vim"], list("abcd"), list("abcde")):
                asks.append([loc, action, procs, closeask.spec(action, procs)])
        asks.append([loc, "retired", [], i18n.t(cmdmap.RETIRED_REC_NOTICE)])
        asks.append([loc, "retired-mdir", [], i18n.t(cmdmap.RETIRED_MDIR_NOTICE)])
        asks.append([loc, "retired-namesync", [], i18n.t(cmdmap.RETIRED_NAMESYNC_NOTICE)])
    i18n.set_locale("ko")

    names = sorted({*cmdmap.names(), *ph_cmdmap.names(), *ime_cmdmap.names()})
    mapped = [[n, a, featurecalls_io.plugin_command_action(n, list(a))] for n in names for a in NAME_ARGS]
    loads = list(load_cases(server, home))

    cases, used = [], set()
    for name, sizes, ops in [*hand_cases(), *(random_case(s, 260) for s in range(6))]:
        o = oracle[0] = Oracle(home, sizes)
        steps = [o.step(op) for op in ops]
        used |= {op["msg"]["action"] for op in ops if "msg" in op}
        cases.append({"name": name, "sizes": sizes, "steps": steps})

    table = {a: d for a, (_, d) in servercmd._CMD_TABLE.items()}
    head = {
        "_comment": "python3 scripts/gen_srv_cmd_fixture.py 로 생성. 출처 = pytmuxlib/servercmd.py · "
                    "server.py(handle_control · 옵션) · 기능들의 server_opts_*",
        "table": table,
        "controls": control_names(server, claude, cmdmap),
        "plugin_names": names,
        "retired_names": sorted(cmdmap.RETIRED_COMMANDS),
        "persisted": list(server.Server._PERSISTED_OPT_KEYS),
        "exercised": sorted(used & set(table)),
    }
    parts = [f" {json.dumps(k)}: {json.dumps(v, ensure_ascii=False)}" for k, v in head.items()]
    parts += [lines("names", mapped), lines("loads", loads), lines("close_ask", asks),
              lines("shlex", [[x, split_line(x)] for x in LINES])]
    body = []
    for c in cases:
        steps = ",\n".join("    " + json.dumps(s, ensure_ascii=False) for s in c["steps"])
        body.append(f'  {{"name": {json.dumps(c["name"], ensure_ascii=False)}, '
                    f'"sizes": {json.dumps(c["sizes"])}, "steps": [\n{steps}\n  ]}}')
    parts.append(' "cases": [\n' + ",\n".join(body) + "\n ]")
    total = sum(len(c["steps"]) for c in cases)
    return ("{\n" + ",\n".join(parts) + "\n}\n",
            f"action {len(table)} · 읽기 {len(loads)} · 사례 {len(cases)} · 단계 {total}")


if __name__ == "__main__":
    main()
