"""가짜 PTY·프로세스·시계로 서버의 Claude 자동 리줌을 잰다(pytmux-974)."""
import asyncio
from contextlib import contextmanager
import json
import os
from pathlib import Path
import tempfile
import threading
import time

from harness import patched
from pytmuxlib import featurecalls_life, ipc, ptyhostmgr
from pytmuxlib.claude import sessionrestore as restore
from pytmuxlib.claude.transcript import project_dir_for
from pytmuxlib.model import Pane, Session, Split, Tab, Window
from pytmuxlib.protocol import frame_msg
from pytmuxlib.server import Server
from pytmuxlib.serverpty import ServerPtyMixin
from run import skip


def test_session_cache_reuses_bytes_but_checks_liveness_and_deletion():
    with world() as w:
        sid = "aaaaaaaa-aaaa-4aaa-aaaa-aaaaaaaaaaaa"
        w.marker(100, sid, 1)
        path = w.marker_path(100)
        old = time.time_ns() - 10_000_000_000
        os.utime(path, ns=(old, old))
        scanner = restore.Scanner(w.sources)
        w.sources.parents = lambda: {}
        opened = []
        original = Path.open

        def counted(path, *args, **kwargs):
            opened.append(path)
            return original(path, *args, **kwargs)

        def scan():
            return scanner.scan({"pane": 100})[0]

        with patched(Path, open=counted):
            assert scan()["pane"]["id"] == sid
            assert scan()["pane"]["id"] == sid
            w.births[100] = "11"
            assert not scan()
            del w.births[100]
            assert not scan()
            assert opened == [path]
            path.unlink()
            assert not scan()
            assert not scanner._records
        w.marker(100, sid.replace("a", "b"), 1)
        os.utime(path, ns=(old, old))
        assert scan()["pane"]["id"] == sid.replace("a", "b")


def test_session_cache_refreshes_changed_and_coarse_timestamps():
    with world() as w:
        path = w.marker_path(100)
        scanner = restore.Scanner(w.sources)
        w.sources.parents = lambda: {}
        now = time.time_ns()
        with patched(time, time_ns=lambda: now):
            for digit, offset, extra in [("1", -10, ""), ("2", -9, ""),
                                         ("3", -9, " "), ("4", -1, ""), ("5", -1, "")]:
                sid = digit * 8 + "-aaaa-4aaa-aaaa-aaaaaaaaaaaa"
                w.marker(100, sid, 1)
                if extra:
                    with path.open("a", encoding="utf-8") as stream:
                        stream.write(extra)
                stamp = now + offset * 1_000_000_000
                os.utime(path, ns=(stamp, stamp))
                assert scanner.scan({"pane": 100})[0]["pane"]["id"] == sid


def test_session_cache_rereads_a_replaced_file_of_the_same_size():
    with world() as w:
        path = w.marker_path(100)
        cache = {}
        for digit in "12":
            sid = digit * 8 + "-aaaa-4aaa-aaaa-aaaaaaaaaaaa"
            w.marker(100, sid, 1)
            body = path.read_bytes()
            fresh = path.with_suffix(".tmp")
            fresh.write_bytes(body)
            # Windows 는 생성 시각을 물려받으므로 mtime 이 한 눈금(100ns)이라도 달라야 가린다.
            tick = int(digit) * 100 if os.name == "nt" else 0
            os.utime(fresh, ns=(10 ** 12, 10 ** 12 + tick))
            time.sleep(0.02)
            os.replace(fresh, path)
            assert [s.id for s in w.sources.live(cache=cache)[0]] == [sid]


def test_session_cache_bounds_retained_records():
    with world() as w, patched(restore, _RECORD_CACHE_LIMIT=2):
        for pid in range(100, 104):
            w.marker(pid, "aaaaaaaa-aaaa-4aaa-aaaa-aaaaaaaaaaaa", 1)
            os.utime(w.marker_path(pid), (1000, 1000))
        cache = {}
        for _ in range(2):
            assert len(w.sources.live(cache=cache)[0]) == 4
            assert len(cache) == 2


class Clock:
    now = 0.0

    async def sleep(self, delay):
        if delay == restore.INTERVAL:
            await asyncio.Future()
        self.now += delay


class Pty:
    def __init__(self, pid, on_write):
        self.pid = pid
        self.write = on_write

    def terminate(self):
        pass

    close = stop_reader = terminate

    def reap(self, *, block=False):
        return 0


class World:
    def __init__(self, home):
        self.home = home
        self.config = home / "claude"
        (self.config / "sessions").mkdir(parents=True)
        self.cwd = home / "work"
        self.cwd.mkdir()
        self.parents = {}
        self.births = {}
        self.argv = {}
        self.table_reads = 0
        self.clock = Clock()
        self.next_shell = 100
        self.writes = []
        self.spawns = []
        self.logs = []
        self.on_write = lambda pane, data: None
        self.loop_thread = threading.get_ident()
        self.sources = restore.Sources(
            self.config, parents=self.read_table, alive=self.births.__contains__,
            birth=self.births.get, argv=lambda pid: self.argv[pid],
            cwd=lambda _: str(self.cwd), now=lambda: self.clock.now, sleep=self.clock.sleep)

    def read_table(self):
        assert threading.get_ident() != self.loop_thread
        self.table_reads += 1
        return self.parents.copy()

    def marker(self, pid, sid, parent, *, kind="interactive", argv=None, started=10):
        self.parents[pid] = parent
        self.births[pid] = str(started)
        self.argv[pid] = argv or ["claude"]
        self.marker_path(pid).write_text(json.dumps({
            "pid": pid, "sessionId": sid, "cwd": str(self.cwd), "kind": kind,
            "startedAt": started, "procStart": str(started),
        }), encoding="utf-8")

    def marker_path(self, pid):
        return self.config / "sessions" / f"{pid}.json"

    def history(self, sid, *, cwd=None, user=True):
        project = Path(project_dir_for(str(self.cwd), str(self.config / "projects")))
        project.mkdir(parents=True, exist_ok=True)
        events = [{"type": "assistant", "cwd": str(cwd or self.cwd)},
                  {"cwd": str(self.home)},
                  {"type": "user" if user else "assistant", "message": {"content": "hi"}}]
        (project / f"{sid}.jsonl").write_text("\n".join(map(json.dumps, events)), encoding="utf-8")

    def server(self, *, active=True, resume_path=None):
        srv = Server(str(self.home / "server.sock"), resume_path=resume_path)
        srv.loop = asyncio.get_running_loop()
        srv._close_local_pty = lambda *a, **kw: False
        srv._log_error = lambda *a, **kw: self.logs.append((a, kw))

        def spawn(cols=80, rows=24, cwd=None):
            pid = self.next_shell
            self.next_shell += 1
            pane = Pane(-1, -1, cols, rows)
            pane.pane_key = f"pane-{pid}"

            def write(data):
                self.writes.append((pane.title, data, self.clock.now))
                self.on_write(pane, data)

            pane.pty = Pty(pid, write)
            self.spawns.append((pane, cwd))
            return pane

        srv.spawn_pane = spawn
        if active:
            srv._claude_restore_active = True
            srv._claude_session_restore = restore.SessionRestore(srv, self.sources)
        return srv


@contextmanager
def world():
    with tempfile.TemporaryDirectory(prefix="claude-restore-") as tmp:
        home = Path(tmp)
        with patched(os, environ={**os.environ, "PYTMUX_HOME": tmp,
                                  "CLAUDE_CONFIG_DIR": str(home / "claude")}):
            yield World(home)


async def stop(engine):
    """취소돼도 조회 스레드는 파일을 쥐고 있다. 끝난 뒤에야 임시 폴더를 지울 수 있다(Windows)."""
    await asyncio.gather(*engine.cancel(), return_exceptions=True)
    await asyncio.get_running_loop().shutdown_default_executor()


def add_tab(srv, name, root, *, pinned=False, auto=True):
    session = srv.sessions.setdefault("work", Session.restored("work", []))
    window = Window(root)
    window._active = root if isinstance(root, Pane) else root.first_pane()
    window._fix_parents(root, None)
    window.auto_rename = auto
    tab = Tab(len(session.tabs), name, window)
    tab.pinned = pinned
    session.tabs.append(tab)
    return tab


def payload(srv):
    return srv._claude_session_restore.ledger.read()


def without_keys(node):
    """패널 키는 기동마다 새로 짓는다. 그 밖의 기록은 그대로여야 한다."""
    if isinstance(node, dict):
        return {key: without_keys(value) for key, value in node.items() if key != "key"}
    return [without_keys(value) for value in node] if isinstance(node, list) else node


def tab_names(data):
    return [tab["name"] for session in data["sessions"] for tab in session["tabs"]]


async def test_records_pids_in_same_cwd_and_picks_shallow_claude():
    with world() as fake:
        srv = fake.server()
        a, b = srv.spawn_pane(), srv.spawn_pane()
        add_tab(srv, "both", Split("lr", a, b, 0.3))
        fake.marker(201, "deep", 203)
        fake.marker(203, "shallow", a.pty.pid)
        fake.marker(202, "other", b.pty.pid)
        fake.marker(200, "noninteractive", b.pty.pid, kind="sdk")
        engine = srv._claude_session_restore
        await engine.record_once()
        tree = payload(srv)["sessions"][0]["tabs"][0]["root"]
        assert tree["a"]["claude"]["id"] == "shallow", tree
        assert tree["b"]["claude"]["id"] == "other", tree
        assert fake.table_reads == 1
        fake.marker(203, "after-clear", a.pty.pid)
        await engine.record_once()
        assert fake.table_reads == 1
        assert payload(srv)["sessions"][0]["tabs"][0]["root"]["a"]["claude"]["id"] == "after-clear"
        before = engine.ledger.path.stat().st_mtime_ns
        await engine.record_once()
        assert engine.ledger.path.stat().st_mtime_ns == before


async def test_no_table_without_panes_or_without_live_markers():
    with world() as fake:
        srv = fake.server()
        fake.marker(210, "unrelated", 1)
        engine = srv._claude_session_restore
        await engine.record_once()
        assert fake.table_reads == 0
        fake.births.clear()
        add_tab(srv, "plain", srv.spawn_pane())
        await engine.record_once()
        assert fake.table_reads == 0
        assert not engine.ledger.path.exists()


async def _record_two(srv, fake):
    a, shell, pinned = [srv.spawn_pane() for _ in range(3)]
    a.title, shell.title, pinned.title = "a", "ordinary", "p"
    add_tab(srv, "first", Split("tb", a, shell, 0.65), auto=False)
    add_tab(srv, "pinned", pinned, pinned=True)
    add_tab(srv, "unused", srv.spawn_pane())
    srv.sessions["work"].active_index = 1
    fake.marker(220, "a-session", a.pty.pid,
                argv=["claude", "--model=sonnet[1m]", "--effort", "high", "--bad=discard",
                      "--allow-dangerously-skip-permissions", "--model", "bad;value"])
    fake.marker(221, "pin-session", pinned.pty.pid, argv=["claude", "--permission-mode=plan"])
    fake.history("a-session")
    actual_cwd = fake.home / "first-cwd"
    actual_cwd.mkdir()
    fake.history("pin-session", cwd=actual_cwd)
    await srv._claude_session_restore.record_once()
    return actual_cwd


async def test_round_trip_appends_tabs_and_writes_serially_in_active_order():
    with world() as fake:
        old = fake.server()
        actual_cwd = await _record_two(old, fake)
        assert tab_names(payload(old)) == ["first", "pinned"]
        assert payload(old)["sessions"][0]["active_index"] == 1
        fake.births.clear()
        new = fake.server()
        add_tab(new, "layout", new.spawn_pane(), pinned=True)
        engine = new._claude_session_restore
        await engine.start(resumed=False)
        try:
            session = new.sessions["work"]
            assert [t.name for t in session.tabs] == ["first", "layout", "pinned"]
            assert [t.index for t in session.tabs] == [0, 1, 2]
            assert session.active_tab.name == "pinned"
            first = session.tabs[0].window
            assert (first.root.orient, first.root.ratio, first.auto_rename) == ("tb", 0.65, False)
            assert (first.root.a.title, first.root.b.title) == ("a", "ordinary")
            assert fake.spawns[-2][1] == str(fake.cwd)
            assert fake.spawns[-1][1] == str(actual_cwd)
            await engine._resume_task
            assert [(name, data) for name, data, _ in fake.writes] == [
                ("p", b"claude --resume pin-session --permission-mode plan\r"),
                ("a", b'claude --resume a-session --model "sonnet[1m]" --effort high '
                      b'--allow-dangerously-skip-permissions\r'),
            ]
            assert fake.writes[1][2] - fake.writes[0][2] >= 8
        finally:
            await stop(engine)


async def test_restored_fixed_name_survives_when_claude_returns():
    """재시작 뒤 복원이 사용자가 고정한 탭 이름을 바꾸지 않는다 — 리줌된 Claude 가 그 탭에 떠도
    탭 이름·패널 제목·자동 이름 여부가 기록 그대로다.

    pytmux-1047 은 이것을 이름 동기화(namesync)의 가드(`mark_restored`)로 지켰다. 그 기능이
    pytmux-1056 에서 은퇴해 가드도 함께 걷혔고, 이제 이 성질은 **가드 없이** 참이어야 한다:
    모든 디렉터리에 맞는 규칙이 저장돼 있어도 스캔(flush 가 부르는 `featurecalls_io.server_scan`)이
    아무 이름도 건드리지 않는다. 자동 이름 탭도 키워드로 덮이지 않는다."""
    from pytmuxlib import featurecalls_io
    with world() as fake:
        old = fake.server()
        await _record_two(old, fake)
        fake.births.clear()
        new = fake.server()
        engine = new._claude_session_restore
        await engine.start(resumed=False)
        try:
            session = new.sessions["work"]
            first, pinned = session.tabs
            assert (first.name, first.window.auto_rename) == ("first", False)
            assert pinned.window.auto_rename is True
            assert not hasattr(restore, "namesync"), "복원이 아직 이름 동기화를 부른다"
            assert not any(hasattr(p, "_ns_synced") for t in session.tabs for p in t.window.panes())
            await engine._resume_task
            # 저장된 규칙(모든 머신·OS · 복원된 패널의 디렉터리)과 은퇴 전 판이 읽던 서버 속성.
            rules = [{"host": "", "os": "", "path": str(fake.cwd), "keyword": "KEYWORD"}]
            new._plugin_opts_carry = {"namesync_rules": rules}
            new._namesync_rules, new.namesync_auto = [dict(r) for r in rules], True
            new._pane_cwd = lambda pane: str(fake.cwd)
            before = [(t.name, t.window.auto_rename, [p.title for p in t.window.panes()])
                      for t in session.tabs]
            sent = len(fake.writes)
            # 리줌된 Claude 가 두 탭에 뜬다 — 입력 준비된 idle 화면.
            for index, tab in enumerate(session.tabs):
                session.active_index = index
                for pane in tab.window.panes():
                    pane.feed(b"\x1b[2J\x1b[H? for shortcuts\r\n")
                for _ in range(2):
                    featurecalls_io.server_scan(new, session, tab.window)
                    await asyncio.sleep(0.15)
                assert all(p._claude == "idle" for p in tab.window.panes()), \
                    "대조군 — Claude 가 뜬 것으로 보이지 않으면 이 시험은 공허하다"
            after = [(t.name, t.window.auto_rename, [p.title for p in t.window.panes()])
                     for t in session.tabs]
            assert after == before, (before, after)
            assert first.name == "first"
            assert (first.window.root.a.title, first.window.root.b.title) == ("a", "ordinary")
            assert not [w for w in fake.writes[sent:] if b"/rename" in w[1]], fake.writes[sent:]
            assert not any(p._pending_rename for t in session.tabs for p in t.window.panes())
        finally:
            await stop(engine)


async def test_eof_grace_and_user_tab_close():
    with world() as fake:
        srv = fake.server()
        srv.exit_empty = False
        a, b, c = [srv.spawn_pane() for _ in range(3)]
        add_tab(srv, "lost-pane", Split("lr", a, b))
        add_tab(srv, "closed-by-user", c)
        fake.marker(210, "eof", a.pty.pid)
        fake.marker(211, "closed", c.pty.pid)
        engine = srv._claude_session_restore
        await engine.record_once()
        fake.births.clear()
        srv._pane_eof(a)
        await engine.record_once()
        fake.clock.now = 89.9
        await engine.record_once()
        assert tab_names(payload(srv)) == ["lost-pane", "closed-by-user"]
        assert payload(srv)["sessions"][0]["tabs"][0]["root"]["type"] == "split"
        session = srv.sessions["work"]
        session.active_index = 1
        srv.kill_window(session)
        await engine._forget_task
        assert tab_names(payload(srv)) == ["lost-pane"]
        engine.ledger.path.write_bytes(b"")
        assert tab_names(payload(srv)) == ["lost-pane"]
        fake.clock.now = 90
        await engine.record_once()
        assert tab_names(payload(srv)) == []


async def test_eof_grace_keeps_a_whole_tab_after_its_last_shell_exits():
    with world() as fake:
        srv = fake.server()
        srv.exit_empty = False
        pane = srv.spawn_pane()
        add_tab(srv, "gone", pane)
        fake.marker(212, "saved", pane.pty.pid)
        engine = srv._claude_session_restore
        await engine.record_once()
        fake.births.clear()
        srv._pane_eof(pane)
        await engine.record_once()
        assert not srv.sessions
        assert tab_names(payload(srv)) == ["gone"]
        fake.clock.now = 90
        await engine.record_once()
        assert tab_names(payload(srv)) == []


async def test_staggered_eof_keeps_the_shell_split_during_shutdown():
    with world() as fake:
        srv = fake.server()
        srv.exit_empty = False
        claude, shell = srv.spawn_pane(), srv.spawn_pane()
        add_tab(srv, "split", Split("tb", claude, shell))
        fake.marker(212, "kept", claude.pty.pid)
        engine = srv._claude_session_restore
        await engine.record_once()
        expected = payload(srv)
        srv._pane_eof(shell)
        await engine.record_once()
        assert payload(srv) == expected
        fake.clock.now = 10
        fake.births.clear()
        srv._pane_eof(claude)
        await engine.record_once()
        assert payload(srv) == expected
        fake.clock.now = 90
        await engine.record_once()
        assert payload(srv)["sessions"][0]["tabs"][0]["root"]["type"] == "pane"
        fake.clock.now = 100
        await engine.record_once()
        assert tab_names(payload(srv)) == []


async def test_first_scan_preserves_pending_resume_and_uses_ten_minute_grace():
    with world() as fake:
        old = fake.server()
        await _record_two(old, fake)
        fake.births.clear()
        new = fake.server()
        engine = new._claude_session_restore
        expected = payload(old)
        prepared = restore._prepare_restore(engine.ledger, fake.config)
        engine.restore_tabs(prepared)
        engine._resume_task.cancel()
        await asyncio.gather(engine._resume_task, return_exceptions=True)
        await engine.record_once()
        assert without_keys(payload(new)) == without_keys(expected)
        assert tab_names(payload(new)) == ["first", "pinned"]
        fake.clock.now = 599.9
        await engine.record_once()
        assert tab_names(payload(new)) == ["first", "pinned"]
        fake.clock.now = 600
        await engine.record_once()
        assert tab_names(payload(new)) == []


async def test_matching_live_process_waits_and_reused_pid_allows_resume():
    with world() as fake:
        old = fake.server()
        await _record_two(old, fake)
        fake.births[220] = "999"  # 같은 pid 에 다른 시작 시각
        srv = fake.server()
        engine = srv._claude_session_restore
        engine.restore_tabs(restore._prepare_restore(engine.ledger, fake.config))
        pane = srv.sessions["work"].tabs[0].window.root.a
        shell_pid = pane.pty.pid
        pane.pty.pid = -1
        first_poll = []
        old_sleep = fake.sources.sleep

        async def ready(delay):
            if delay == 0.1:
                first_poll.append(fake.clock.now)
                pane.pty.pid = shell_pid
            await old_sleep(delay)

        fake.sources.sleep = ready
        await engine._resume_task
        assert fake.logs == [(("claude_restore_busy", "pin-session"), {"exc": False})]
        assert first_poll == [20.0]
        assert [(name, at) for name, _, at in fake.writes] == [("a", 20.1)]


async def test_next_resume_follows_pid_file_without_waiting_full_interval():
    with world() as fake:
        old = fake.server()
        await _record_two(old, fake)
        fake.births.clear()

        def on_write(pane, data):
            if pane.title == "p":
                fake.marker(222, "pin-session", pane.pty.pid)

        fake.on_write = on_write
        srv = fake.server()
        engine = srv._claude_session_restore
        engine.restore_tabs(restore._prepare_restore(engine.ledger, fake.config))
        await engine._resume_task
        assert [(name, at) for name, _, at in fake.writes] == [("p", 0), ("a", 0)]
        await engine.record_once()
        assert engine.tracked[srv.sessions["work"].active_window.active_pane.pane_key].pending_until == 0


async def test_process_appearing_while_the_shell_starts_waits_before_injection():
    with world() as fake:
        old = fake.server()
        await _record_two(old, fake)
        fake.births.clear()
        srv = fake.server()
        engine = srv._claude_session_restore
        engine.restore_tabs(restore._prepare_restore(engine.ledger, fake.config))
        pane = srv.sessions["work"].active_window.active_pane
        pid, pane.pty.pid = pane.pty.pid, -1
        old_sleep = fake.sources.sleep

        async def ready(delay):
            if delay == 0.1:
                pane.pty.pid = pid
                fake.marker(222, "pin-session", 1)
            elif fake.clock.now >= 1:
                fake.births.pop(222, None)
            await old_sleep(delay)

        fake.sources.sleep = ready
        await engine._resume_task
        assert [name for name, _, _ in fake.writes] == ["p", "a"]
        assert fake.writes[0][2] >= 1
        assert not fake.logs


async def test_backup_and_untrusted_fields():
    with world() as fake:
        srv = fake.server()
        await _record_two(srv, fake)
        engine = srv._claude_session_restore
        initial = payload(srv)
        srv.sessions["work"].tabs[0].name = "changed"
        await engine.record_once()
        assert engine.ledger.backup.is_file()
        if os.name != "nt":
            assert engine.ledger.backup.stat().st_mode & 0o777 == 0o600
            assert engine.ledger.path.stat().st_mode & 0o777 == 0o600
        engine.ledger.path.write_bytes(b"")
        assert payload(srv) == initial

        tabs = initial["sessions"][0]["tabs"]
        tabs[0]["root"]["a"]["claude"]["args"] = [
            "--effort=high", "--model", "sonnet[1m]", "--bogus", "$oops",
            "--permission-mode=plan\rwhoami", "--dangerously-skip-permissions=bad"]
        tabs[0]["root"]["b"]["claude"] = {"id": "x\rwhoami", "cwd": str(fake.cwd), "args": []}
        invalid = {"name": "bad-split", "root": {"type": "split", "orient": "lr",
                                                "ratio": "invalid", "a": tabs[0]["root"]}}
        missing = {"type": "pane", "title": "missing", "claude": {"id": "missing"}}
        empty = {"type": "pane", "title": "empty", "claude": {"id": "empty"}}
        fake.history("empty", user=False)
        tabs.extend([invalid, {"name": "missing", "root": missing},
                     {"name": "empty", "root": empty}])
        engine.ledger.path.write_text(json.dumps(initial), encoding="utf-8")
        read = payload(srv)
        assert tab_names(read) == ["first", "pinned", "missing", "empty"]
        prepared = restore._prepare_restore(engine.ledger, fake.config)
        assert [t["name"] for t in prepared[0][1]] == ["first", "pinned"]
        tree = prepared[0][1][0]["root"]
        assert tree["a"]["claude"]["args"] == ["--effort", "high", "--model", "sonnet[1m]"]
        assert "claude" not in tree["b"]


class DeferredLoop:
    def __init__(self):
        self.callbacks = []

    def call_later(self, _delay, callback):
        self.callbacks.append(callback)

    def is_running(self):
        return True


class Writer:
    def write(self, _data):
        pass

    def close(self):
        pass

    async def drain(self):
        pass

    def get_extra_info(self, _name):
        return None


async def request(srv, **msg):
    reader = asyncio.StreamReader()
    reader.feed_data(frame_msg({**msg, "token": srv.auth_token}))
    reader.feed_eof()
    await srv.handle_client(reader, Writer())


async def test_shutdown_reasons_clear_only_intentional_exit():
    for reason, deletes in (
        ("control", True), ("command", True), ("action", True), ("eviction", False),
        ("SIGTERM", False), ("windows", False), ("windows-kill", False),
        ("host", False), ("cold", False),
        ("empty", True), ("empty-unexplained", False), ("empty-signal", False),
        ("host-restart", False),
        ("execv-failed", False),
    ):
        with world() as fake:
            srv = fake.server()
            await _record_two(srv, fake)
            engine = srv._claude_session_restore
            assert engine.ledger.path.exists()
            srv.loop = DeferredLoop()
            finished = []

            def finish(_self):
                finished.append(True)

            async def no_host():
                pass

            with (patched(ServerPtyMixin, shutdown=finish),
                  patched(restore, windows_shutting_down=lambda: reason.startswith("windows"))):
                if reason in ("control", "windows-kill"):
                    await request(srv, t="kill-server")
                elif reason == "command":
                    assert srv.handle_control("kill-server") == "ok"
                elif reason == "action":
                    await srv._cmd_kill_server(None, None, {})
                elif reason == "eviction":
                    srv._resume_gate = asyncio.Event()
                    await asyncio.wait_for(
                        request(srv, t="kill-server", reason="evict-previous-owner"), 1)
                elif reason == "cold":
                    srv.auth_token = "cold-token"
                    await request(srv, t="cold-restart-stop", pid=os.getpid())
                elif reason == "SIGTERM":
                    srv._on_term_signal("SIGTERM")
                elif reason == "host-restart":
                    with patched(srv, loop=None):
                        srv._host_restart_exit()
                elif reason == "execv-failed":
                    def denied(*_):
                        raise OSError("fake execv")
                    with patched(os, execv=denied):
                        srv._do_execv(["fake"])
                else:
                    if reason == "host":
                        srv._reconnect_host = no_host
                        srv._pty_host = object()
                        for pane in srv._all_panes():
                            pane.pty.client = srv._pty_host
                        srv._on_host_lost()
                    if reason in ("empty", "empty-signal"):
                        for pane in srv._all_panes():
                            pane._input_at = time.monotonic()
                            engine.pane_eof(pane)
                    srv._notify_no_sessions()
                    if reason == "empty-signal":
                        srv._on_term_signal("SIGHUP")
                if not finished and reason != "host-restart":
                    srv.loop.callbacks.pop(0)()
                if getattr(srv, "_claude_shutdown_task", None):
                    await srv._claude_shutdown_task
                await engine.record_once()
                assert engine.ledger.path.exists() is not deletes, reason
                if deletes:
                    assert not engine.ledger.backup.exists(), reason


async def test_option_off_and_production_gate():
    with world() as fake:
        old = fake.server()
        await _record_two(old, fake)
        disabled = fake.server()
        engine = disabled._claude_session_restore
        disabled.set_claude_restore(False)
        await engine._clear_task
        assert not engine.ledger.path.exists()
        assert not engine.ledger.backup.exists()
        reads = fake.table_reads
        await engine.start(resumed=False)
        await asyncio.gather(engine._clear_task, return_exceptions=True)
        await engine.record_once()
        assert not disabled.sessions and fake.table_reads == reads and not fake.writes
        await stop(engine)
        inactive = fake.server(active=False)
        assert restore.controller(inactive) is None
        inactive.set_claude_restore(False)
        inactive.set_claude_restore(True)
        assert not hasattr(inactive, "_claude_session_restore")


class Listener:
    def __init__(self):
        self.ready = asyncio.Event()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        pass

    async def serve_forever(self):
        self.ready.set()
        await asyncio.Future()


async def _boot(srv):
    listener = Listener()

    async def start_server(endpoint, *_a, **_kw):
        return listener, endpoint

    async def no_private_state():
        return False

    async def no_background(*_):
        pass

    srv._ensure_private_state = no_private_state
    srv._capture_version = no_background
    with (patched(ipc, start_server=start_server),
          patched(ptyhostmgr, host_enabled=lambda: False),
          patched(featurecalls_life, server_background=no_background)):
        task = asyncio.create_task(srv.serve())
        try:
            await asyncio.wait_for(listener.ready.wait(), 5)
        finally:
            if not task.done():
                task.cancel()
            await task
            await asyncio.get_running_loop().shutdown_default_executor()


async def test_resume_state_boot_never_injects_into_surviving_shell():
    with world() as fake:
        old = fake.server()
        await _record_two(old, fake)
        path = fake.home / "resume.json"
        path.touch()
        srv = fake.server(resume_path=str(path))
        survived = srv.spawn_pane()

        def adopt(_path):
            add_tab(srv, "adopted", survived)
            return True

        srv.restore_resume_state = adopt
        await _boot(srv)
        assert [t.name for t in srv.sessions["work"].tabs] == ["adopted"]
        assert not fake.writes
        assert srv._claude_session_restore._resume_task is None
        assert not path.exists()


async def test_boot_creates_recorded_tabs_after_layout_and_before_prewarm():
    with world() as fake:
        old = fake.server()
        await _record_two(old, fake)
        fake.births.clear()
        srv = fake.server()
        srv._prewarm_session = True
        srv.ensure_default_session = lambda *_: fake.logs.append(("unexpected prewarm",))
        Path(srv.layout_path).touch()
        srv.restore_layout = lambda: add_tab(srv, "from-layout", srv.spawn_pane())
        await _boot(srv)
        assert [t.name for t in srv.sessions["work"].tabs] == ["from-layout", "first", "pinned"]
        assert srv._resume_gate.is_set()
        assert not fake.logs


async def test_restore_failure_keeps_record_and_allows_prewarm():
    with world() as fake:
        old = fake.server()
        await _record_two(old, fake)
        expected = payload(old)
        srv = fake.server()
        srv._prewarm_session = True
        srv.ensure_default_session = lambda *_: add_tab(srv, "prewarmed", srv.spawn_pane())

        def unreadable(*_):
            raise OSError("fake read failure")

        with patched(restore, _prepare_restore=unreadable):
            await _boot(srv)
        assert payload(srv) == expected
        assert [tab.name for tab in srv.sessions["work"].tabs] == ["prewarmed"]
        assert fake.logs == [(("claude_restore",), {})]
        assert not fake.writes

async def test_typed_exit_forgets_at_once_but_unexplained_eof_waits():
    with world() as fake:
        srv = fake.server()
        srv.exit_empty = False
        typed, unexplained = srv.spawn_pane(), srv.spawn_pane()
        add_tab(srv, "typed", typed)
        add_tab(srv, "unexplained", unexplained)
        fake.marker(213, "a", typed.pty.pid)
        fake.marker(214, "b", unexplained.pty.pid)
        engine = srv._claude_session_restore
        await engine.record_once()
        fake.births.clear()
        typed._input_at = time.monotonic()
        unexplained._input_at = time.monotonic() - restore.EXIT_INPUT_WINDOW - 1
        srv._pane_eof(typed)
        srv._pane_eof(unexplained)
        await engine._forget_task
        assert tab_names(payload(srv)) == ["unexplained"]


async def test_closing_the_old_tab_keeps_a_pane_moved_out_of_it():
    with world() as fake:
        srv = fake.server()
        moved, left, other = [srv.spawn_pane() for _ in range(3)]
        add_tab(srv, "old", Split("lr", moved, left))
        add_tab(srv, "new", other)
        fake.marker(215, "moved", moved.pty.pid)
        fake.marker(216, "left", left.pty.pid)
        engine = srv._claude_session_restore
        await engine.record_once()
        session = srv.sessions["work"]
        session.active_index = 0
        assert srv.move_pane_to_tab(session, moved.id, 1)
        session.active_index = next(i for i, tab in enumerate(session.tabs) if tab.name == "old")
        srv.kill_window(session)
        assert set(engine.tracked) == {moved.pane_key}
        await engine.record_once()
        assert tab_names(payload(srv)) == ["new"]


async def test_claude_that_replaced_the_shell_is_recorded():
    with world() as fake:
        srv = fake.server()
        pane = srv.spawn_pane()
        add_tab(srv, "exec", pane)
        fake.marker(pane.pty.pid, "exec-session", 1)
        await srv._claude_session_restore.record_once()
        assert payload(srv)["sessions"][0]["tabs"][0]["root"]["claude"]["id"] == "exec-session"


async def test_user_input_before_injection_cancels_only_that_pane():
    with world() as fake:
        old = fake.server()
        await _record_two(old, fake)
        fake.births.clear()
        srv = fake.server()
        engine = srv._claude_session_restore
        engine.restore_tabs(restore._prepare_restore(engine.ledger, fake.config))
        pane = srv.sessions["work"].active_window.active_pane
        pane._input_at = time.monotonic()
        await engine._resume_task
        assert [name for name, _, _ in fake.writes] == ["a"]
        assert fake.logs == [(("claude_restore_user_input", "pin-session"), {"exc": False})]
        fake.marker(230, "opened-by-user", pane.pty.pid)
        await engine.record_once()
        assert engine.tracked[pane.pane_key].claude["id"] == "opened-by-user"


async def test_server_survives_when_no_restored_shell_starts():
    with world() as fake:
        old = fake.server()
        await _record_two(old, fake)
        fake.births.clear()
        expected = tab_names(payload(old))
        srv = fake.server()
        stopped = []
        srv._notify_no_sessions = lambda: stopped.append(True)
        engine = srv._claude_session_restore
        engine.restore_tabs(restore._prepare_restore(engine.ledger, fake.config))
        for pane in list(srv._all_panes()):
            srv._pane_eof(pane)
        assert not srv.sessions and not stopped
        assert fake.logs == [(("claude_restore_shells_failed",), {"exc": False})]
        await engine.record_once()
        assert tab_names(payload(srv)) == expected
        # 한 번만 버틴다. 다음에 연 세션까지 비면 평소처럼 내려간다.
        plain = srv.spawn_pane()
        add_tab(srv, "plain", plain)
        srv._pane_eof(plain)
        assert stopped == [True]
        await stop(engine)


async def test_work_preserving_restart_inherits_the_record_until_pids_return():
    with world() as fake:
        srv = fake.server()
        pane = srv.spawn_pane()
        add_tab(srv, "kept", pane)
        fake.marker(217, "kept", pane.pty.pid)
        await srv._claude_session_restore.record_once()
        successor = fake.server()
        pid, pane.pty.pid = pane.pty.pid, -1
        successor.sessions = srv.sessions
        engine = successor._claude_session_restore
        await engine.start(resumed=True)
        try:
            await engine.record_once()
            assert tab_names(payload(successor)) == ["kept"]
            pane.pty.pid = pid
            fake.marker(217, "after-clear", pid)
            await engine.record_once()
            assert engine.tracked[pane.pane_key].claude["id"] == "after-clear"
            assert not fake.writes
        finally:
            await stop(engine)


async def test_unrestorable_session_is_logged_and_failure_does_not_stop_recording():
    with world() as fake:
        old = fake.server()
        await _record_two(old, fake)
        fake.births.clear()
        next(fake.config.glob("projects/*/a-session.jsonl")).unlink()
        srv = fake.server()
        engine = srv._claude_session_restore
        await engine.start(resumed=False)
        await asyncio.gather(*engine.cancel(), return_exceptions=True)
        assert (("claude_restore_skipped", "a-session"), {"exc": False}) in fake.logs

        failed = fake.server()
        engine = failed._claude_session_restore
        engine._restore_failed = True
        pane = failed.spawn_pane()
        add_tab(failed, "fresh", pane)
        before = payload(failed)
        await engine.record_once()
        assert payload(failed) == before
        fake.marker(218, "fresh", pane.pty.pid)
        await engine.record_once()
        assert tab_names(payload(failed)) == ["fresh"]
        assert engine.ledger._read(engine.ledger.backup)[0] == before
        await stop(engine)


def test_record_leaves_the_runtime_directory_that_a_reboot_empties():
    if os.name == "nt":
        skip("Unix 기본 상태 디렉터리의 휘발성만 잰다")
    with tempfile.TemporaryDirectory(prefix="claude-restore-") as tmp:
        env = {k: v for k, v in os.environ.items() if k != "PYTMUX_HOME"}
        runtime = os.path.join(tmp, "run")
        state = os.path.join(tmp, "state")
        os.makedirs(runtime)
        with patched(os, environ={**env, "XDG_RUNTIME_DIR": runtime, "XDG_STATE_HOME": state}):
            assert ipc.durable_state_base(f"{runtime}/default.sock") == f"{state}/pytmux/default.sock"
            assert ipc.durable_state_base(
                f"/tmp/pytmux-{os.getuid()}/work.sock") == f"{state}/pytmux/work.sock"
            assert ipc.durable_state_base(f"{tmp}/chosen.sock") == f"{tmp}/chosen.sock"
            assert os.stat(f"{state}/pytmux").st_mode & 0o777 == 0o700
        with patched(os, environ={**env, "PYTMUX_HOME": tmp}):
            assert ipc.durable_state_base(f"{runtime}/default.sock") == f"{runtime}/default.sock"
