"""재시작 뒤 Claude Code 세션과 탭 배치를 복원한다(pytmux-974)."""
from __future__ import annotations

import asyncio
from contextlib import suppress
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import tempfile
import threading
import time

from .. import ipc, proc
from ..model import Pane, Session, Split, Tab, Window
from . import namesync, transcript
from .issue_lifecycle import _windows_birth
from .resume import resume_command, resume_session_id, sanitize_resume_args

INTERVAL = 5
_RECORD_CACHE_LIMIT = 256
MISSING_GRACE = 90
CONFIRM_GRACE = 600
OLD_PROCESS_WAIT = 20
LAUNCH_WAIT = 8
SHELL_WAIT = 60
PREPARE_LIMIT = 15  # 접속 게이트(serverio.RESUME_GATE_TIMEOUT)보다 짧아야 한다
EXIT_INPUT_WINDOW = 3
_CWD_HEAD = 256 * 1024


def _process_parents():
    if proc.IS_WINDOWS:
        table = proc._win_proc_table()
        if table is None:
            raise OSError("프로세스 표를 읽을 수 없습니다")
        _, children = table
        return {pid: parent for parent, pids in children.items() for pid in pids}
    result = subprocess.run(["ps", "-Ao", "pid=,ppid="], capture_output=True,
                            text=True, check=True, timeout=5)
    return {int(pid): int(parent) for pid, parent in
            (line.split() for line in result.stdout.splitlines() if line.strip())}


def _process_argv(pid):
    if proc.IS_WINDOWS:
        line = proc._win_process_cmdline(pid) or proc.command_line(pid)
        return proc.split_win_cmdline(line) if line else []
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
        return [os.fsdecode(arg) for arg in raw.removesuffix(b"\0").split(b"\0")] if raw else []
    except OSError:
        return proc.macos_process_argv(pid)


def _process_cwd(pid):
    with suppress(OSError):
        return os.readlink(f"/proc/{pid}/cwd") if not proc.IS_WINDOWS else proc.process_cwd(pid)
    return proc.process_cwd(pid)


def _process_birth(pid):
    return _windows_birth(pid) if proc.IS_WINDOWS else None


def _process_alive(pid):
    if proc.IS_WINDOWS:
        # 세션 파일에 죽은 pid 가 많아도 tasklist 를 파일마다 띄우지 않는다.
        with suppress(OSError):
            with proc.watch_process_exit(pid) as exited:
                return not exited()
    return proc.is_alive(pid)


def _claude_argv(argv):
    if not argv:
        return False
    exe = argv[0].replace("\\", "/").lower()
    name = exe.rsplit("/", 1)[-1]
    if name in ("claude", "claude.exe"):
        return True
    if re.search(r"/claude/versions/\d+\.\d+\.\d+$", exe):
        return True
    return (name in ("node", "node.exe", "bun", "bun.exe") and len(argv) > 1
            and "/claude-code/" in argv[1].replace("\\", "/").lower())


def _command_is_claude(pid, argv):
    if _claude_argv(argv):
        return True
    # argv 를 읽을 수 없는 POSIX 에서는 이름/명령줄로 생존 여부만 판정한다.
    if not argv:
        with suppress(ValueError):
            return _claude_argv(shlex.split(proc.command_line(pid) or ""))
    return False


def _path(value):
    return value if isinstance(value, str) and value and "\0" not in value else None


@dataclass(frozen=True)
class LiveSession:
    pid: int
    start: tuple
    id: str
    cwd: str | None


class Sources:
    def __init__(self, config=None, *, parents=_process_parents, alive=_process_alive,
                 birth=_process_birth, argv=_process_argv, cwd=_process_cwd,
                 now=time.monotonic, sleep=asyncio.sleep):
        self.config = Path(transcript.projects_dir()).parent if config is None else Path(config)
        self.parents = parents
        self.alive = alive
        self.birth = birth
        self.argv = argv
        self.cwd = cwd
        self.now = now
        self.sleep = sleep

    def live(self, only_id=None, *, cache=None):
        found = []
        argv_by_pid = {}
        # 주기 스캐너만 캐시를 소유한다. 동시에 실행되는 복원 확인은 늘 직접 읽는다.
        previous = cache.copy() if cache is not None else {}
        if cache is not None:
            cache.clear()
        try:
            with os.scandir(self.config / "sessions") as directory:
                entries = list(directory)
        except FileNotFoundError:
            return found, argv_by_pid
        stable_before = time.time_ns() - 2_000_000_000
        for entry in entries:
            path = Path(entry.path)
            if path.suffix != ".json" or not path.stem.isascii() or not path.stem.isdecimal():
                continue
            try:
                key = None
                if cache is not None:
                    stat = entry.stat()
                    # 저해상도 시각의 덮어쓰기와 큰 JSON의 장기 보관을 피한다.
                    if stat.st_mtime_ns < stable_before and stat.st_size <= 64 * 1024:
                        # POSIX 의 st_ctime 은 변경 시각이라 mtime 을 되돌려 놓은 교체도 가린다. Windows 는
                        # 생성 시각이고 NTFS 가 같은 이름의 옛 값을 물려줘 mtime 과 크기만 남는다 —
                        # Claude 는 쓸 때마다 mtime 이 새로 찍히므로 그것으로 충분하다.
                        key = (path, stat.st_mtime_ns, stat.st_size, stat.st_ctime_ns)
                if key in previous:
                    record = previous[key]
                else:
                    record = json.loads(path.read_bytes())
                if key is not None and len(cache) < _RECORD_CACHE_LIMIT:
                    cache[key] = record
            except (FileNotFoundError, ValueError, RecursionError):
                continue
            if not isinstance(record, dict) or record.get("kind", "interactive") != "interactive":
                continue
            sid = resume_session_id(record.get("sessionId"))
            pid = record.get("pid")
            if (sid is None or (only_id is not None and sid != only_id)
                    or type(pid) is not int or not 0 < pid <= 0xFFFFFFFF
                    or str(pid) != path.stem or not self.alive(pid)):
                continue
            birth = self.birth(pid)
            recorded = record.get("procStart")
            if birth is not None and str(recorded).isdecimal():
                if str(birth) != str(recorded):
                    continue
            else:
                argv_by_pid[pid] = self.argv(pid)
                if not _command_is_claude(pid, argv_by_pid[pid]):
                    continue
            born = (str(record.get("startedAt", "")), str(recorded or ""))
            found.append(LiveSession(pid, born, sid, _path(record.get("cwd"))))
        return found, argv_by_pid


def _leaves(node):
    if node is not None:
        if node["type"] == "split":
            yield from _leaves(node["a"])
            yield from _leaves(node["b"])
        else:
            yield node


def _split(node, a, b):
    return {**node, "a": a, "b": b} if a is not None and b is not None else a or b


def _map_tree(node, leaf):
    if node is None:
        return None
    if node["type"] == "split":
        return _split(node, _map_tree(node["a"], leaf), _map_tree(node["b"], leaf))
    return leaf(node)


def _has_claude(node):
    return any("claude" in p for p in _leaves(node))


def _safe_tree(node, depth=0):
    if not isinstance(node, dict) or depth >= 128:
        return None
    if node.get("type") == "split":
        orient, ratio = node.get("orient"), node.get("ratio")
        if orient not in ("lr", "tb") or type(ratio) not in (int, float) or not 0 < ratio < 1:
            return None
        a = _safe_tree(node.get("a"), depth + 1)
        b = _safe_tree(node.get("b"), depth + 1)
        if a is not None and b is not None:
            return {"type": "split", "orient": orient, "ratio": ratio, "a": a, "b": b}
        return None
    if node.get("type") != "pane" or "content" in node:
        return None
    title = node.get("title")
    safe = {"type": "pane", "title": title if isinstance(title, str) else "shell",
            "cwd": _path(node.get("cwd")), "key": resume_session_id(node.get("key"))}
    claude = node.get("claude")
    if isinstance(claude, dict):
        sid = resume_session_id(claude.get("id"))
        if sid is not None:
            safe["claude"] = {"id": sid, "cwd": _path(claude.get("cwd")),
                              "args": sanitize_resume_args(claude.get("args"))}
    return safe


def _safe_record(data):
    if (not isinstance(data, dict) or type(data.get("version")) is not int
            or data["version"] != 1 or not isinstance(data.get("sessions"), list)):
        return None
    sessions = []
    for session in data["sessions"]:
        if not isinstance(session, dict):
            continue
        name, tabs = session.get("name"), session.get("tabs")
        if not isinstance(name, str) or not name or not isinstance(tabs, list):
            continue
        active = session.get("active_index")
        kept = []
        active_index = 0
        for i, tab in enumerate(tabs):
            if not isinstance(tab, dict) or not isinstance(tab.get("name"), str):
                continue
            root = _safe_tree(tab.get("root"))
            if _has_claude(root):
                if type(active) is int and i == active:
                    active_index = len(kept)
                kept.append({"name": tab["name"], "auto_rename": tab.get("auto_rename") is True,
                             "pinned": tab.get("pinned") is True, "root": root})
        if kept:
            sessions.append({"name": name, "active_index": active_index, "tabs": kept})
    return {"version": 1, "sessions": sessions}


class Ledger:
    def __init__(self, path):
        self.path = Path(path)
        self.backup = self.path.with_name(self.path.name + ".bak")
        self._lock = threading.Lock()

    @staticmethod
    def _read(path):
        try:
            raw = path.read_bytes()
            data = _safe_record(json.loads(raw))
            return (data, raw) if data is not None else (None, None)
        except (FileNotFoundError, ValueError, RecursionError):
            return None, None

    def read(self):
        data, _ = self._read(self.path)
        return data if data is not None else self._read(self.backup)[0]

    @staticmethod
    def _replace(path, payload, permit):
        fd, temporary = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(payload)
                f.flush()
                os.fsync(f.fileno())
            if not permit.is_set():
                os.replace(temporary, path)
                return True
            return False
        finally:
            with suppress(FileNotFoundError):
                os.unlink(temporary)

    def write(self, data, permit, *, forget=False):
        with self._lock:
            if permit.is_set():
                return False
            previous, raw = self._read(self.path)
            if previous == data and not forget:
                return True
            if previous is None and not data["sessions"] and self.read() is None:
                return True
            payload = json.dumps(data, ensure_ascii=True, separators=(",", ":")).encode("utf-8")
            # 사용자가 닫은 패널은 본 파일이 깨져도 백업에서 되살아나면 안 된다.
            backup = payload if forget else raw
            if backup is not None and not self._replace(self.backup, backup, permit):
                return False
            return previous == data or self._replace(self.path, payload, permit)

    def clear(self):
        with self._lock:
            # 본 파일을 먼저 지우면 중간 종료 시 백업으로 닫은 세션이 살아난다.
            for path in (self.backup, self.path):
                path.unlink(missing_ok=True)


def _transcript_cwd(path, fallback):
    cwd = None
    has_user = False
    offset = 0
    with path.open("rb") as f:
        for line in f:
            in_head = offset < _CWD_HEAD
            offset += len(line)
            if not has_user or (cwd is None and in_head):
                try:
                    event = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                if not isinstance(event, dict):
                    continue
                if cwd is None and in_head:
                    cwd = _path(event.get("cwd"))
                if event.get("type") == "user" and isinstance(event.get("message"), dict):
                    has_user |= bool(event["message"].get("content"))
            if has_user and (cwd or offset >= _CWD_HEAD):
                break
    cwd = cwd or fallback
    return cwd if has_user and cwd and os.path.isdir(cwd) else None


def _prepare_restore(ledger, config, skipped=None):
    data = ledger.read()
    if data is None:
        return []
    projects = config / "projects"
    slugs = None

    def prepare(pane):
        nonlocal slugs
        pane = dict(pane)
        claude = pane.pop("claude", None)
        if claude is not None:
            sid = claude["id"]
            fallback = claude["cwd"] or pane["cwd"]
            candidates = [Path(transcript.project_dir_for(cwd, str(projects))) / f"{sid}.jsonl"
                          for cwd in transcript.cwd_variants(fallback)] if fallback else []
            path = next((p for p in candidates if p.is_file()), None)
            if path is None:
                if slugs is None:
                    slugs = list(projects.iterdir()) if projects.is_dir() else []
                path = next((d / f"{sid}.jsonl" for d in slugs if (d / f"{sid}.jsonl").is_file()),
                            None)
            if path is not None:
                with suppress(FileNotFoundError):
                    cwd = _transcript_cwd(path, fallback)
                    if cwd is not None:
                        pane["claude"] = claude
                        pane["start_cwd"] = cwd
            if "claude" not in pane and skipped is not None:
                skipped.append(sid)
        if pane["cwd"] and not os.path.isdir(pane["cwd"]):
            pane["cwd"] = None
        return pane

    prepared = []
    for session in data["sessions"]:
        tabs = []
        for i, tab in enumerate(session["tabs"]):
            root = _map_tree(tab["root"], prepare)
            if _has_claude(root):
                tabs.append({**tab, "root": root, "active": i == session["active_index"]})
        if tabs:
            if not any(tab["active"] for tab in tabs):
                tabs[0]["active"] = True
            prepared.append((session["name"], tabs))
    return prepared


@dataclass
class SavedTab:
    wid: int
    session: str
    index: int
    active: bool
    name: str
    auto_rename: bool
    pinned: bool
    root: dict


@dataclass
class Observation:
    claude: dict
    missing_since: float | None = None
    pending_until: float = 0


def _capture(server):
    def capture_node(node):
        if isinstance(node, Split):
            return _split({"type": "split", "orient": node.orient, "ratio": node.ratio},
                          capture_node(node.a), capture_node(node.b))
        if node.content is not None:
            return None
        host = getattr(node.pty, "client", None)
        return {"type": "pane", "key": node.pane_key, "pid": server._pane_shell_pid(node),
                "title": node.title, "cwd": None, "host": id(host) if host is not None else None}

    tabs = {}
    for session in server.sessions.values():
        active = session.active_tab
        for index, tab in enumerate(session.tabs):
            root = capture_node(tab.window.root)
            if root is not None:
                tabs[tab.wid] = SavedTab(tab.wid, session.name, index, tab is active, tab.name,
                                         tab.window.auto_rename, tab.pinned, root)
    return tabs


def _pids(tabs):
    return {p["key"]: p["pid"] for tab in tabs.values() for p in _leaves(tab.root)
            if p["pid"] > 0}


def _graft(root, anchors, attach):
    if root["type"] == "split" and anchors:
        for side in ("a", "b"):
            if anchors <= {p["key"] for p in _leaves(root[side])}:
                return {**root, side: _graft(root[side], anchors, attach)}
    return attach(root)


def _retain_missing(previous, current, missing):
    """EOF 로 접힌 가지를 살아 있는 형제 쪽 위치에 유예 동안 붙여 둔다."""
    present = {p["key"] for p in _leaves(current)}

    def retain(node):
        return _map_tree(node, lambda p: p if p["key"] in missing else None)

    def merge(old, root):
        if old["type"] == "pane":
            return root
        anchors = [{p["key"] for p in _leaves(old[side])} & present for side in ("a", "b")]
        if not any(anchors):
            gone = retain(old)
            return _split(old, root, gone) if gone else root
        for i, side in enumerate(("a", "b")):
            if anchors[i]:
                root = merge(old[side], root)
            else:
                gone = retain(old[side])
                if gone is not None:
                    def attach(branch):
                        return _split(old, gone, branch) if i == 0 else _split(old, branch, gone)
                    root = _graft(root, anchors[1 - i], attach)
        return root

    return merge(previous, current)


class Scanner:
    def __init__(self, sources):
        self.sources = sources
        self.identities = None
        self.ancestors = {}
        self.args = {}
        self._records = {}

    def scan(self, pids, retained=False):
        if not pids:
            self._records.clear()
            self.identities = None
            return {}, {}
        live, argv_by_pid = self.sources.live(cache=self._records)
        identities = {(entry.pid, entry.start) for entry in live}
        if not identities:
            self.identities = None
            self.ancestors.clear()
            self.args.clear()
            return {}, ({key: self.sources.cwd(pid) for key, pid in pids.items()}
                        if retained else {})
        if identities != self.identities:
            parents = self.sources.parents()
            self.ancestors = {}
            for entry in live:
                # `exec claude` 는 셸의 pid 를 그대로 물려받는다.
                path, seen = [entry.pid], {entry.pid}
                parent = parents.get(entry.pid)
                while parent and parent not in seen:
                    path.append(parent)
                    seen.add(parent)
                    parent = parents.get(parent)
                self.ancestors[entry.pid] = path
            self.args = {key: value for key, value in self.args.items() if key in identities}
            self.identities = identities

        key_by_pid = {pid: key for key, pid in pids.items()}
        closest = {}
        for entry in sorted(live, key=lambda entry: entry.pid):
            for depth, pid in enumerate(self.ancestors[entry.pid]):
                key = key_by_pid.get(pid)
                if key is not None:
                    if key not in closest or depth < closest[key][0]:
                        closest[key] = depth, entry
                    break
        matches = {}
        for key, (_, entry) in closest.items():
            identity = (entry.pid, entry.start)
            if identity not in self.args:
                argv = argv_by_pid.get(entry.pid)
                if argv is None:
                    argv = self.sources.argv(entry.pid)
                self.args[identity] = sanitize_resume_args(argv[1:])
            matches[key] = {"id": entry.id, "cwd": entry.cwd, "args": self.args[identity]}
        cwds = ({key: self.sources.cwd(pid) for key, pid in pids.items()}
                if matches or retained else {})
        return matches, cwds


class SessionRestore:
    def __init__(self, server, sources=None):
        self.server = server
        self.sources = sources or Sources()
        self.ledger = Ledger(ipc.durable_state_base(server.sock_path) + ".claude-sessions.json")
        self.scanner = Scanner(self.sources)
        self.tabs = {}
        self.tracked = {}
        self.saved = None
        self._lock = asyncio.Lock()
        self._permit = threading.Event()
        self._clear_task = None
        self._resume_task = None
        self._record_task = None
        self._forget_task = None
        self._forget_generation = self._saved_forget_generation = 0
        self._restore_failed = False
        self._emptied_by_failure = False
        self._stop_reason = None
        self._lost_host_keys = set()
        self._missing_shells = {}

    def enabled(self):
        return self.server.running and self.server.claude_restore and not self._permit.is_set()

    def stop(self, reason):
        # EOF 뒤의 SIGTERM 은 exit_empty 판정을 뒤집는다. 명시적 kill-server 는 유지한다.
        if self._stop_reason in (None, "exit_empty"):
            self._stop_reason = reason
        self._permit.set()

    def on_host_lost(self, host):
        if host is not None:
            # 연결이 끊기기 직전에 EOF 가 먼저 처리된 패널도 같은 host 소유다.
            self._lost_host_keys.update(p["key"] for tab in self.tabs.values()
                                        for p in _leaves(tab.root) if p["host"] == id(host))
            self._lost_host_keys.update(p.pane_key for p in self.server._all_panes()
                                        if getattr(p.pty, "client", None) is host)

    def delete_on_shutdown(self):
        if self._stop_reason not in ("kill", "exit_empty") or windows_shutting_down():
            return False
        # 사용자가 닫은 패널은 이미 잊었다. 남아 있으면 원인 모를 EOF(재부팅)라 기록을 지킨다.
        return self._stop_reason == "kill" or not self.tracked

    def pane_eof(self, pane):
        """사용자가 방금 친 입력으로 끝난 셸만 바로 잊는다. 나머지는 유예에 맡긴다."""
        if (pane.pane_key in self.tracked and pane.pane_key not in self._lost_host_keys
                and time.monotonic() - pane._input_at <= EXIT_INPUT_WINDOW
                and not windows_shutting_down()):
            self.forget((pane,))

    def restore_emptied_server(self):
        """되살린 셸이 하나도 못 떴으면 서버를 내리지 않고 다음 attach 가 새 세션을 열게 한다."""
        now = self.sources.now()
        if self._emptied_by_failure or not any(
                now < item.pending_until for item in self.tracked.values()):
            return False
        self._emptied_by_failure = True
        self.server._log_error("claude_restore_shells_failed", exc=False)
        return True

    def option_changed(self):
        if self.server.claude_restore:
            if self._stop_reason is None and self._permit.is_set():
                self._permit = threading.Event()
                self._restore_failed = False
        else:
            self._permit.set()
            self.tracked.clear()
            self._lost_host_keys.clear()
            self._missing_shells.clear()
            self.tabs.clear()
            self.saved = None
            self._saved_forget_generation = self._forget_generation
            if self._resume_task is not None:
                self._resume_task.cancel()
            if self._clear_task is None or self._clear_task.done():
                self._clear_task = self.server._spawn(self.clear(), "claude_restore_clear")

    async def clear(self, *, shutdown=False):
        async with self._lock:
            if shutdown and not self.delete_on_shutdown():
                return
            try:
                await asyncio.to_thread(self.ledger.clear)
            except OSError:
                self.server._log_error("claude_restore_clear")

    async def start(self, resumed):
        if not self.server.claude_restore:
            await self.clear()
        else:
            permit = self._permit
            skipped = []
            try:
                if resumed:
                    self.adopt(await asyncio.to_thread(self.ledger.read))
                else:
                    prepared = await asyncio.wait_for(asyncio.to_thread(
                        _prepare_restore, self.ledger, self.sources.config, skipped), PREPARE_LIMIT)
                    if self.enabled() and permit is self._permit:
                        self.restore_tabs(prepared)
                for sid in skipped:
                    self.server._log_error("claude_restore_skipped", sid, exc=False)
            except Exception:
                self._restore_failed = True
                self.server._log_error("claude_restore")
        if self.server.running:
            self._record_task = self.server._spawn(self.record_loop(), "claude_restore_record")

    def cancel(self):
        tasks = [task for task in (self._record_task, self._resume_task, self._forget_task)
                 if task is not None]
        self._permit.set()
        for task in tasks:
            task.cancel()
        return tasks

    def adopt(self, data):
        """작업 보존 재시작은 셸 pid 를 나중에 안다. 그동안 빈 기록으로 덮지 않게 이어받는다."""
        self.tabs = _capture(self.server)
        living = {p["key"] for tab in self.tabs.values() for p in _leaves(tab.root)}
        for session in (data or {}).get("sessions", ()):
            for tab in session["tabs"]:
                for pane in _leaves(tab["root"]):
                    if "claude" in pane and pane["key"] in living:
                        self.tracked[pane["key"]] = Observation(pane["claude"])

    def restore_tabs(self, prepared):
        server = self.server
        spawned, staged, jobs = [], [], []

        def build(node, active):
            if node["type"] == "split":
                return Split(node["orient"], build(node["a"], active), build(node["b"], active),
                             node["ratio"])
            claude = node.get("claude")
            pane = server.spawn_pane(80, 24, cwd=node.get("start_cwd", node["cwd"]))
            spawned.append((pane, node["cwd"]))
            pane.title = node["title"]
            if claude:
                jobs.append((active, pane, pane.pane_key, claude))
            return pane

        try:
            for name, specs in prepared:
                tabs = []
                for spec in specs:
                    root = build(spec["root"], spec["active"])
                    window = Window(root)
                    window._active = root if isinstance(root, Pane) else root.first_pane()
                    window._fix_parents(root, None)
                    window.auto_rename = spec["auto_rename"]
                    if not window.auto_rename:
                        # 고정된 이름은 기록이 권위다 — 리줌된 Claude 가 뜰 때 namesync 가
                        # 새 패널로 보고 키워드로 덮지 않게 한다(pytmux-1047).
                        for pane in window.panes():
                            namesync.mark_restored(pane)
                    tab = Tab(len(tabs), spec["name"], window)
                    tab.pinned = spec["pinned"]
                    tabs.append(tab)
                active = next(i for i, spec in enumerate(specs) if spec["active"])
                staged.append((name, tabs, active))
        except Exception:
            for pane, _ in spawned:
                with suppress(Exception):
                    server._destroy_pane_proc(pane)
            raise

        for name, tabs, active in staged:
            session = server.sessions.get(name)
            if session is None:
                session = Session.restored(name, tabs, active_index=active)
                server.sessions[name] = session
            else:
                session.active_index = len(session.tabs) + active
                session.tabs.extend(tabs)
            server._normalize_pins(session)

        if jobs:
            expiry = self.sources.now() + CONFIRM_GRACE
            self.tracked.update({key: Observation(claude, pending_until=expiry)
                                 for _, _, key, claude in jobs})
            self.tabs = _capture(server)
            cwds = {pane.pane_key: cwd for pane, cwd in spawned}
            for tab in self.tabs.values():
                for leaf in _leaves(tab.root):
                    leaf["cwd"] = cwds.get(leaf["key"])
            jobs.sort(key=lambda job: not job[0])
            self._resume_task = server._spawn(self.inject(jobs), "claude_restore_inject")

    async def inject(self, jobs):
        for _, pane, key, claude in jobs:
            sid = claude["id"]

            def pending():
                return (self.enabled() and key in self.tracked and pane.pane_key == key
                        and pane.pty is not None and key not in self._lost_host_keys
                        and any(p is pane for p in self.server._all_panes()))

            def untouched():
                return pending() and pane._input_at < 0

            try:
                deadline = self.sources.now() + SHELL_WAIT
                while untouched() and self.server._pane_shell_pid(pane) <= 0:
                    if self.sources.now() >= deadline:
                        break
                    await self.sources.sleep(0.1)
                cmd = resume_command(sid, args=claude["args"])
                if untouched() and self.server._pane_shell_pid(pane) > 0 and cmd is not None:
                    # 셸 준비를 기다리는 새에 같은 세션이 다시 열릴 수 있다.
                    free = await self.wait_for_process(sid, untouched, OLD_PROCESS_WAIT, alive=False)
                    if untouched() and free:
                        pane.pty.write(cmd.encode("utf-8"))
                        await self.wait_for_process(sid, pending, LAUNCH_WAIT, alive=True)
                        continue
                    if untouched():
                        self.server._log_error("claude_restore_busy", sid, exc=False)
                if pending() and pane._input_at >= 0:
                    # 사용자가 먼저 쓰기 시작한 셸(또는 거기서 연 Claude)에 명령을 섞지 않는다.
                    self.tracked[key].pending_until = 0
                    self.server._log_error("claude_restore_user_input", sid, exc=False)
            except Exception:
                self.server._log_error("claude_restore_inject", sid)

    async def wait_for_process(self, sid, pending, timeout, *, alive):
        deadline = self.sources.now() + timeout
        while pending():
            remaining = deadline - self.sources.now()
            if remaining <= 0:
                break
            try:
                found, _ = await asyncio.wait_for(
                    asyncio.to_thread(self.sources.live, sid), remaining)
            except asyncio.TimeoutError:
                break
            if bool(found) == alive:
                return True
            await self.sources.sleep(min(0.25, max(0, deadline - self.sources.now())))
        return False

    def forget(self, panes, *, tabs=(), session=None):
        keys = {p.pane_key for p in panes}
        # 마지막 스캔 뒤 다른 탭으로 옮긴 패널은 옛 탭과 함께 잊지 않는다.
        moved = {p.pane_key for p in self.server._all_panes()} - keys
        for tab in self.tabs.values():
            if tab.wid in tabs or tab.session == session:
                keys.update(p["key"] for p in _leaves(tab.root) if p["key"] not in moved)
        self._lost_host_keys.difference_update(keys)
        affected = False
        for tab in self.tabs.values():
            tab_keys = {p["key"] for p in _leaves(tab.root)}
            if tab_keys & keys:
                affected |= bool(tab_keys & self.tracked.keys())
                tab.root = _map_tree(tab.root, lambda p: p if p["key"] not in keys else None)
        for key in keys:
            self.tracked.pop(key, None)
            self._missing_shells.pop(key, None)
        if not affected:
            return
        self._forget_generation += 1
        if self._forget_task is None or self._forget_task.done():
            self._forget_task = self.server._spawn(self.publish(), "claude_restore_forget")

    def reconcile(self, current, matches, cwds):
        now = self.sources.now()
        for key, found in matches.items():
            old = self.tracked.get(key)
            if old is None or now >= old.pending_until or old.claude["id"] == found["id"]:
                self.tracked[key] = Observation(found)
                self._lost_host_keys.discard(key)
        observed_keys = set(self.tracked)
        for key, observation in list(self.tracked.items()):
            if key in matches and matches[key]["id"] == observation.claude["id"]:
                continue
            if observation.missing_since is None:
                observation.missing_since = now
            if (key not in self._lost_host_keys
                    and now >= max(observation.pending_until, observation.missing_since + MISSING_GRACE)):
                del self.tracked[key]

        old_panes = {p["key"]: p for tab in self.tabs.values() for p in _leaves(tab.root)}
        current_keys = {p["key"] for tab in current.values() for p in _leaves(tab.root)}
        missing = self.tracked.keys() - current_keys
        # 셸들이 차례로 EOF 를 내도 직전의 분할과 일반 셸 cwd 를 함께 남긴다.
        for tab in self.tabs.values():
            keys = {pane["key"] for pane in _leaves(tab.root)}
            if keys & self.tracked.keys():
                for key in keys - current_keys - observed_keys:
                    self._missing_shells.setdefault(key, now)
        self._missing_shells = {key: since for key, since in self._missing_shells.items()
                                if key not in current_keys and now < since + MISSING_GRACE}
        missing |= self._missing_shells.keys()
        for wid, tab in current.items():
            old = self.tabs.get(wid)
            if old is not None and old.root is not None and missing:
                if any(p["key"] in missing for p in _leaves(old.root)):
                    tab.root = _retain_missing(old.root, tab.root, missing)
            for pane in _leaves(tab.root):
                key = pane["key"]
                pane["cwd"] = cwds.get(key) or old_panes.get(key, {}).get("cwd")
        for wid, tab in self.tabs.items():
            if wid not in current:
                # 다른 탭으로 옮긴 패널은 그 자리에만 한 번 기록한다.
                root = _map_tree(tab.root, lambda p: p if p["key"] in missing else None)
                if any(p["key"] in self.tracked for p in _leaves(root)):
                    tab.root = root
                    current[wid] = tab
        self.tabs = current

    def payload(self):
        sessions = {}
        for tab in self.tabs.values():
            def leaf(pane):
                clean = {key: pane[key] for key in ("type", "title", "cwd", "key")}
                if pane["key"] in self.tracked:
                    clean["claude"] = self.tracked[pane["key"]].claude
                return clean

            root = _map_tree(tab.root, leaf)
            if _has_claude(root):
                sessions.setdefault(tab.session, []).append((tab, root))
        output = []
        for name, tabs in sessions.items():
            tabs.sort(key=lambda item: item[0].index)
            active = next((i for i, (tab, _) in enumerate(tabs) if tab.active), 0)
            output.append({"name": name, "active_index": active, "tabs": [
                {"name": tab.name, "auto_rename": tab.auto_rename, "pinned": tab.pinned,
                 "root": root} for tab, root in tabs]})
        return {"version": 1, "sessions": output}

    async def publish(self):
        async with self._lock:
            while self.enabled() and not windows_shutting_down():
                if self._clear_task is not None and not self._clear_task.done():
                    return  # 다음 회차는 끄기 정리가 끝난 뒤에만 쓴다.
                data = self.payload()
                if self._restore_failed and not data["sessions"]:
                    return  # 되살리지 못한 기록을 빈 것으로 덮지 않는다.
                forget_generation = self._forget_generation
                forget = forget_generation != self._saved_forget_generation
                if data == self.saved and not forget:
                    return
                permit = self._permit
                if not await asyncio.to_thread(self.ledger.write, data, permit, forget=forget):
                    return
                if permit is self._permit and not permit.is_set():
                    self.saved = data
                    self._restore_failed = False
                    self._saved_forget_generation = forget_generation

    async def record_once(self):
        if not self.enabled() or windows_shutting_down():
            return
        permit = self._permit
        pids = _pids(_capture(self.server))
        matches, cwds = await asyncio.to_thread(self.scanner.scan, pids, bool(self.tracked))
        if not self.enabled() or permit is not self._permit:
            return
        # 조회 중 패널이 닫히거나 respawn 됐을 수 있어 최신 트리에서 다시 대조한다.
        current = _capture(self.server)
        stable = {key for key, pid in _pids(current).items() if pid == pids.get(key)}
        self.reconcile(current, {key: matches[key] for key in matches.keys() & stable},
                       {key: cwds[key] for key in cwds.keys() & stable})
        await self.publish()

    async def record_loop(self):
        while self.server.running:
            try:
                await self.record_once()
            except Exception:
                self.server._log_error("claude_restore_record")
            await self.sources.sleep(INTERVAL)


def windows_shutting_down():
    if not proc.IS_WINDOWS:
        return False
    import ctypes
    return bool(ctypes.windll.user32.GetSystemMetrics(0x2000))


def active(server):
    return getattr(server, "_claude_restore_active", False)


def controller(server):
    if not active(server):
        return None
    restore = getattr(server, "_claude_session_restore", None)
    if restore is None:
        restore = server._claude_session_restore = SessionRestore(server)
    return restore


def forget(server, panes, **scope):
    restore = getattr(server, "_claude_session_restore", None)
    if restore is not None and restore.enabled():
        restore.forget(panes, **scope)


def pane_eof(server, pane):
    restore = getattr(server, "_claude_session_restore", None)
    if restore is not None and restore.enabled():
        restore.pane_eof(pane)


def restore_emptied_server(server):
    restore = getattr(server, "_claude_session_restore", None)
    return restore is not None and restore.enabled() and restore.restore_emptied_server()


def stopping(server, reason):
    restore = controller(server)
    if restore is not None:
        restore.stop(reason)
