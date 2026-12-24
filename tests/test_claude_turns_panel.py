"""턴 목록 판 — 서버 스펙(pytmux-705 · 설계 `pytmux/claude-turns-transcript-panel-design-2026-12-01` §4).

지키는 것:
1. 목록 판 스펙 모양 — 줄 = 턴, 처음 커서 = 마지막 턴, `enter → detail`.
2. 명령 · 알림 줄은 앞머리로 갈린다(사용자 결정 Q3).
3. Enter → 상세 글 판(프롬프트 · 답 · 도구), 그 판을 닫으면 **고른 자리 그대로** 목록으로.
4. Claude 패널이 아니거나 기록을 못 찾으면 판이 그 까닭을 말한다(조용히 비지 않는다).
5. 열기 경로 — 명령(`turns`)과 바 클릭(`pane=<id>`)이 플러그인 훅으로 닿는다.
6. 이어 읽기 — 판을 다시 열면 새로 붙은 턴이 보인다.
"""
import asyncio
from contextlib import asynccontextmanager
import importlib
import inspect
import json
import os
import tempfile
import threading
from types import SimpleNamespace
from unittest.mock import patch

import harness  # noqa: F401 (경로 설정)

from pytmuxlib.servercmd import ServerCmdMixin
from pytmuxlib.serverio import ServerIOMixin

panel = importlib.import_module("pytmuxlib.claude.turnspanel")


def _line(**ev):
    return json.dumps(ev, ensure_ascii=False) + "\n"


def _user(text):
    return _line(type="user", timestamp="2026-12-01T05:00:00Z",
                 message={"role": "user", "content": text})


def _answer(text, tool=None):
    blocks = [{"type": "text", "text": text}]
    if tool:
        blocks.append({"type": "tool_use", "id": tool, "name": "Bash",
                       "input": {"command": "ls -la"}})
    return _line(type="assistant", message={"role": "assistant", "content": blocks})


class _Pane:
    def __init__(self, pid, claude=True):
        self.id = pid
        self._claude = "idle" if claude else None


class _Win:
    def __init__(self, panes):
        self._panes = {p.id: p for p in panes}
        self.active_pane = panes[0]

    def pane_by_id(self, pid):
        return self._panes.get(pid)


class _Sess:
    def __init__(self, panes):
        self.active_window = _Win(panes)


class _Server(ServerCmdMixin, ServerIOMixin):
    def __init__(self, paths):
        self._paths = paths
        self.clients = []
        self.frames = []

    async def _send_to(self, client, frame):
        self.frames.append((client, frame))

    def _xc_resolve_path(self, pane):
        return self._paths.get(pane.id)


async def _last(reply):
    if inspect.isasyncgen(reply):
        frames = [frame async for frame in reply]
        return frames[-1]
    return reply


async def _open(srv, sess, args, state=None):
    return await _last(panel.screen(srv, sess, {"do": "open", "args": args, "state": state}))


async def _action(srv, sess, req, state):
    return await _last(panel.screen(srv, sess, dict(req, state=state)))


def _setup(text):
    fd, path = tempfile.mkstemp(suffix=".jsonl")
    os.close(fd)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    p1, p2 = _Pane(1), _Pane(2)
    return path, _Server({1: path, 2: path}), _Sess([p1, p2])


async def test_the_list_spec_has_one_row_per_turn_and_starts_on_the_last():
    path, srv, sess = _setup(
        _user("첫 질문") + _answer("첫 답", tool="t1")
        + _user("<command-name>/clear</command-name><command-args></command-args>")
        + _user("둘째 질문\n둘째 줄") + _answer("둘째 답"))
    try:
        spec = await _open(srv, sess, (), state={})
        assert spec["t"] == "plugin_screen" and spec["id"] == "claude-turns"
        assert spec["kind"] == "list" and spec["keys"]["enter"] == "detail"
        labels = [r["label"] for r in spec["rows"]]
        assert labels == ["첫 질문", "⌘ /clear", "둘째 질문"], labels     # 계약 ②
        assert spec["selected"] == 2                                      # 계약 ①
        assert spec["rows"][0]["key"] == "1:0"
        assert spec["rows"][0]["cols"][0] == "1" and "1" in spec["rows"][0]["cols"][2]
        assert spec["note"] == ""
    finally:
        os.unlink(path)


async def test_enter_opens_the_detail_and_closing_it_returns_to_the_same_row():
    path, srv, sess = _setup(_user("첫 질문") + _answer("첫 답", tool="t1")
                             + _user("둘째") + _answer("둘째 답"))
    try:
        state = {}
        await _open(srv, sess, (), state=state)
        detail = await _action(srv, sess, {"id": "claude-turns", "do": "detail", "row": 0,
                                          "input": "1:0"}, state)
        assert detail["id"] == "claude-turn-detail" and detail["kind"] == "text"
        body = detail["text"]
        assert body.startswith("첫 질문") and "첫 답" in body and "ls -la" in body, body
        assert "[running] Bash" in body
        back = await _action(srv, sess, {"id": "claude-turn-detail", "do": "close",
                                        "row": 0, "input": None}, state)
        assert back["id"] == "claude-turns" and back["selected"] == 0      # 계약 ③
        closed = await _action(srv, sess, {"id": "claude-turns", "do": "close",
                                          "row": 0, "input": "1:0"}, state)
        assert closed == {"t": "plugin_screen_close", "id": "claude-turns"}
    finally:
        os.unlink(path)


async def test_the_panel_says_why_it_is_empty():
    """계약 ④: Claude 아닌 패널 · 기록 없음 · 턴 없음 — 셋이 다른 말이다."""
    srv = _Server({})
    sess = _Sess([_Pane(1, claude=False)])
    assert (await _open(srv, sess, ()))["note"] == panel.i18n.t("turns.no_pane")
    sess = _Sess([_Pane(1)])
    assert (await _open(srv, sess, ()))["note"] == panel.i18n.t("turns.no_file")
    path, srv, sess = _setup("")
    try:
        assert (await _open(srv, sess, ()))["note"] == panel.i18n.t("turns.empty")
    finally:
        os.unlink(path)


async def test_the_bar_click_targets_the_clicked_pane_and_the_plugin_routes_it():
    """계약 ⑤: `pane=<id>` 를 실으면 그 패널 — 활성 패널이 아니어도. 플러그인 훅 경로."""
    cc = importlib.import_module("pytmuxlib.claude")
    fd, other = tempfile.mkstemp(suffix=".jsonl")
    os.close(fd)
    with open(other, "w", encoding="utf-8") as fh:
        fh.write(_user("둘째 패널의 질문"))
    path, srv, sess = _setup(_user("활성 패널의 질문"))
    srv._paths[2] = other
    try:
        state = {}
        spec = await _last(cc.plugin_screen(srv, sess, {"do": "open", "name": "claude-turns",
                                                   "args": ["pane=2"], "state": state}))
        assert [r["label"] for r in spec["rows"]] == ["둘째 패널의 질문"], spec["rows"]
        spec = await _last(cc.plugin_screen(srv, sess, {"do": "open", "name": "turns",
                                                   "args": [], "state": {}}))
        assert [r["label"] for r in spec["rows"]] == ["활성 패널의 질문"]
        # 동작도 같은 훅으로 닿는다(판 상태에 적어 둔 패널).
        det = await _last(cc.plugin_screen(srv, sess, {"id": "claude-turns", "do": "detail",
                                                  "row": 0, "input": "2:0", "state": state}))
        assert det["text"].startswith("둘째 패널의 질문")
        assert "turns" in {c[0] for c in cc.COMMANDS}
    finally:
        os.unlink(path)
        os.unlink(other)


async def test_copy_keys_send_the_user_clipboard_with_the_right_text():
    """pytmux-706: c · p · r — 판은 그대로 두고 `clipboard`(src=user)만 그 클라에게.
    턴 전체 = 상세 판에 보이는 글. 빈 답을 복사하면 조용히 넘어가지 않고 알린다."""
    import base64
    path, srv, sess = _setup(_user("질문 본문") + _answer("답 본문", tool="t1")
                             + _user("답 없는 질문"))
    try:
        state = {}
        spec = await _open(srv, sess, (), state=state)
        assert spec["keys"] == {"enter": "detail", "c": "copy", "p": "copy-prompt",
                                "r": "copy-answer"}

        async def copied(do, key):
            out = await _action(srv, sess, {"id": "claude-turns", "do": do, "row": 0,
                                           "input": key}, state)
            assert isinstance(out, list) and len(out) == 1, out
            msg = out[0]
            assert msg["t"] == "clipboard" and msg["src"] == "user", msg
            return base64.b64decode(msg["data"]).decode("utf-8")

        assert await copied("copy-prompt", "1:0") == "질문 본문"
        assert await copied("copy-answer", "1:0") == "답 본문"
        whole = await copied("copy", "1:0")
        assert whole.startswith("질문 본문") and "답 본문" in whole and "ls -la" in whole
        none = await _action(srv, sess, {"id": "claude-turns", "do": "copy-answer", "row": 1,
                                        "input": "1:1"}, state)
        assert none["t"] == "notice" and none["key"] == "turns.nothing_answer", none
        # pytmux-1046: 갈래마다 자리 없는 글 하나 — 서버 로케일 낱말을 `kw` 로 실어 보내지 않는다.
        assert none["kw"] == {} and none["text"] == panel.i18n.t("turns.nothing_answer"), none
        # 빈 프롬프트는 다른 글이다(턴 전체 · 프롬프트 복사가 같은 갈래).
        blank = [SimpleNamespace(prompt="  ", answer="", tools=[], interrupted=False)]
        for do in ("copy", "copy-prompt"):
            said = panel._copy_reply(blank, 1, 0, do)
            assert said["key"] == "turns.nothing_prompt" and said["kw"] == {}, said
            assert said["text"] == panel.i18n.t("turns.nothing_prompt"), said
    finally:
        os.unlink(path)


async def test_pairing_picks_the_session_whose_turns_match_what_was_typed():
    """pytmux-707: 같은 cwd 폴더에 세션이 둘이고, `find_transcript` 폴백이 **더 새로운 남의
    파일**을 집었다. 그 패널에서 친 마지막 글(입력 추적 이력)과 맞는 파일을 골라야 한다.
    이력이 비면 «추정», 아무 파일과도 안 맞으면 처음 파일 그대로 «다른 세션일 수 있음»."""
    import time
    folder = tempfile.mkdtemp()
    mine = os.path.join(folder, "mine.jsonl")
    theirs = os.path.join(folder, "theirs.jsonl")
    try:
        with open(mine, "w", encoding="utf-8") as fh:
            fh.write(_user("내 패널의 질문") + _answer("내 답"))
        time.sleep(0.05)
        with open(theirs, "w", encoding="utf-8") as fh:         # 더 새 파일 = 폴백이 집는 쪽
            fh.write(_user("남의 패널의 질문"))
        pane = _Pane(1)
        pane._ph_history = ["내 패널의   질문"]                 # 공백 차이는 같은 글이다
        sess = _Sess([pane])
        srv = _Server({1: theirs})
        spec = await _open(srv, sess, ())
        assert [r["label"] for r in spec["rows"]] == ["내 패널의 질문"], spec["rows"]
        assert spec["head"].startswith("mine.jsonl") and \
            spec["head"] == panel.i18n.t("turns.head_sure", file=spec["head"].split(" · ")[0]), spec["head"]
        # 이력이 비면 추정 — 폴백 파일 그대로.
        pane._ph_history = []
        spec = await _open(srv, sess, ())
        assert spec["head"].startswith("theirs.jsonl") and \
            spec["head"] == panel.i18n.t("turns.head_guess", file=spec["head"].split(" · ")[0]), spec["head"]
        # 어디에도 없는 글이면 처음 파일 그대로, 경고를 단다.
        pane._ph_history = ["아무도 안 친 글"]
        spec = await _open(srv, sess, ())
        assert spec["head"].startswith("theirs.jsonl") and \
            spec["head"] == panel.i18n.t("turns.head_unsure", file=spec["head"].split(" · ")[0]), spec["head"]
    finally:
        for p in (mine, theirs):
            os.unlink(p)
        os.rmdir(folder)


async def test_unresolved_path_short_names_and_empty_stub_sessions():
    """pytmux-708 실측에서 드러난 셋:
    ① 경로 해석이 아직 «해석 중»(None)이면 cwd 폴백으로 찾는다.
    ② Claude 가 cwd 의 **다른 이름**(Windows 8.3 짧은 경로)으로 폴더를 만들었어도 찾는다.
    ③ 더 새로운 **빈 세션 껍데기**(턴 0 · 작은 파일)를 집지 않는다."""
    import time
    tx = importlib.import_module("pytmuxlib.claude.transcript")
    cfg = tempfile.mkdtemp()
    work = tempfile.mkdtemp(prefix="turns long name ")
    saved = os.environ.get("CLAUDE_CONFIG_DIR")
    os.environ["CLAUDE_CONFIG_DIR"] = cfg
    try:
        variants = tx.cwd_variants(work)
        # 진짜 세션은 **마지막 이름**(Windows 면 짧은 경로) 폴더에, 빈 껍데기는 원래 이름 폴더에.
        real_dir = tx.project_dir_for(variants[-1])
        stub_dir = tx.project_dir_for(work)
        os.makedirs(real_dir, exist_ok=True)
        os.makedirs(stub_dir, exist_ok=True)
        with open(os.path.join(real_dir, "real.jsonl"), "w", encoding="utf-8") as fh:
            fh.write(_user("진짜 질문") + _answer("진짜 답") + " " * 5000 + "\n")
        time.sleep(0.05)
        with open(os.path.join(stub_dir, "stub.jsonl"), "w", encoding="utf-8") as fh:
            fh.write(_line(type="system", content="x") + "\n")

        class _Srv:
            def _xc_resolve_path(self, pane):
                return None                                    # ① 아직 해석 중

            def _pane_cwd(self, pane):
                return work
        sess = _Sess([_Pane(1)])
        spec = await _open(_Srv(), sess, ())
        assert [r["label"] for r in spec["rows"]] == ["진짜 질문"], (variants, spec)
        assert spec["head"].startswith("real.jsonl"), spec["head"]
    finally:
        if saved is None:
            os.environ.pop("CLAUDE_CONFIG_DIR", None)
        else:
            os.environ["CLAUDE_CONFIG_DIR"] = saved
        import shutil
        shutil.rmtree(cfg, ignore_errors=True)
        shutil.rmtree(work, ignore_errors=True)


async def test_a_folder_named_by_another_spelling_of_the_same_cwd_is_found():
    """pytmux-708 실측: Claude 가 칸마다 긴/짧은 이름이 섞인 표기로 cwd 를 적어, 그 표기를
    인코딩한 폴더에 기록을 남겼다. 이름 나열로는 못 잡는다 — 폴더 이름 끝이 같고 기록에
    적힌 `cwd` 가 **같은 폴더**(samefile)면 찾는다. 이름만 같은 남의 폴더는 안 잡는다."""
    import shutil
    tx = importlib.import_module("pytmuxlib.claude.transcript")
    cfg = tempfile.mkdtemp()
    work = tempfile.mkdtemp(prefix="samefile-")
    other = tempfile.mkdtemp(prefix="samefile-")       # 다른 폴더(이름 끝을 맞춰 흉내)
    saved = os.environ.get("CLAUDE_CONFIG_DIR")
    os.environ["CLAUDE_CONFIG_DIR"] = cfg
    try:
        base = os.path.basename(work)
        mine_dir = os.path.join(tx.projects_dir(), "X--odd-spelling-" + tx.encode_project_name(base))
        fake_dir = os.path.join(tx.projects_dir(), "Y--not-the-same-" + tx.encode_project_name(base))
        os.makedirs(mine_dir)
        os.makedirs(fake_dir)
        with open(os.path.join(mine_dir, "mine.jsonl"), "w", encoding="utf-8") as fh:
            fh.write(_line(type="system", cwd=work) + _user("내 질문") + " " * 5000 + "\n")
        with open(os.path.join(fake_dir, "fake.jsonl"), "w", encoding="utf-8") as fh:
            fh.write(_line(type="system", cwd=other) + _user("남의 질문") + " " * 5000 + "\n")
        dirs = panel._same_folder_dirs(work)
        assert [os.path.basename(d) for d in dirs] == [os.path.basename(mine_dir)], dirs

        class _Srv:
            def _xc_resolve_path(self, pane):
                return None

            def _pane_cwd(self, pane):
                return work
        pane = _Pane(1)
        pane._ph_history = ["내 질문"]
        spec = await _open(_Srv(), _Sess([pane]), ())
        assert [r["label"] for r in spec["rows"]] == ["내 질문"], spec
        assert spec["head"] == panel.i18n.t("turns.head_sure", file=spec["head"].split(" · ")[0]), spec["head"]
    finally:
        if saved is None:
            os.environ.pop("CLAUDE_CONFIG_DIR", None)
        else:
            os.environ["CLAUDE_CONFIG_DIR"] = saved
        for p in (cfg, work, other):
            shutil.rmtree(p, ignore_errors=True)


async def test_cwd_variants_include_the_windows_short_name():
    """Windows: 공백이 든 긴 이름 폴더는 8.3 짧은 이름도 갖는다 — 둘 다 후보다(있으면)."""
    import sys
    tx = importlib.import_module("pytmuxlib.claude.transcript")
    work = tempfile.mkdtemp(prefix="turns long name ")
    try:
        v = tx.cwd_variants(work)
        assert v[0] == work
        if sys.platform == "win32":
            short = tx._win_path_form(work, False)
            if short and short != work:
                assert short in v, v
        assert tx.cwd_variants("/no/such/dir/xyz") == ["/no/such/dir/xyz"]
    finally:
        os.rmdir(work)


async def test_reopening_shows_turns_appended_since():
    """계약 ⑥: 이어 읽기 캐시 — 새로 붙은 줄만 더 묶는다."""
    path, srv, sess = _setup(_user("하나"))
    try:
        parsed = []
        push = panel._turns.TurnParser.push_event

        def count(parser, event):
            parsed.append(event["message"]["content"])
            return push(parser, event)

        with patch.object(panel._turns.TurnParser, "push_event", count):
            assert len((await _open(srv, sess, ()))["rows"]) == 1
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(_user("둘").rstrip("\n"))
            assert len((await _open(srv, sess, ()))["rows"]) == 1
            with open(path, "a", encoding="utf-8") as fh:
                fh.write("\n")
            rows = (await _open(srv, sess, ()))["rows"]
            assert [r["label"] for r in rows] == ["하나", "둘"]
            assert parsed == ["하나", "둘"], parsed
    finally:
        os.unlink(path)


def _client(srv, sess):
    client = SimpleNamespace(session=sess, remote_view=None, plugin_state={})
    srv.clients.append(client)
    return client


@asynccontextmanager
async def _blocked_read():
    path, srv, sess = _setup(_user("결과"))
    pane = sess.active_window.active_pane
    pane._xc_path = path
    pane._claude_session_id = 1
    client = _client(srv, sess)
    loop = asyncio.get_running_loop()
    started, finished = asyncio.Event(), asyncio.Event()
    release = threading.Event()
    calls = []
    refresh = panel._turns.TurnFile.refresh
    loop_id = threading.get_ident()

    def held(file):
        assert threading.get_ident() != loop_id and threading.current_thread().daemon
        calls.append(file.path)
        loop.call_soon_threadsafe(started.set)
        try:
            assert release.wait(10), "기록 읽기를 풀어 주지 않았다"
            return refresh(file)
        finally:
            loop.call_soon_threadsafe(finished.set)

    with patch.object(panel._turns.TurnFile, "refresh", held), patch.object(panel, "_LOADING_DELAY", 0):
        try:
            await srv._cmd_plugin_open(client, sess, {"name": "turns"})
            await asyncio.wait_for(started.wait(), 5)
            await harness.wait_for(lambda: srv.frames)
            assert len(srv.frames) == 1 and srv.frames[0][0] is client
            loading = srv.frames[0][1]
            assert loading["id"] == panel.LIST_ID and not loading["rows"]
            assert loading["note"] == panel.i18n.t("content.loading")
            yield srv, sess, client, calls
        finally:
            release.set()
            if started.is_set():
                await asyncio.wait_for(finished.wait(), 5)
            jobs = list(srv._bg_tasks or ())
            await asyncio.gather(*jobs, return_exceptions=True)
            os.unlink(path)


async def test_overlapping_opens_share_one_off_loop_read_across_panes():
    async with _blocked_read() as (srv, sess, first, calls):
        second = _client(srv, sess)
        await srv._cmd_plugin_open(second, sess, {"name": "claude-turns", "args": ["pane=2"]})
        await harness.wait_for(lambda: len(srv.frames) == 2)
    assert len(calls) == 1
    for client, key in ((first, "1:0"), (second, "2:0")):
        assert [f["rows"][0]["key"] for c, f in srv.frames if c is client and f["rows"]] == [key]


async def test_closing_a_pane_discards_the_pending_turn_list():
    async with _blocked_read() as (srv, sess, client, _):
        # 같은 번호를 재사용해도 옛 패널의 턴이 새 패널에 붙으면 안 된다.
        sess.active_window._panes[1] = _Pane(1)
    assert [f["t"] for _, f in srv.frames] == ["plugin_screen", "plugin_screen_close"]


async def test_changing_the_claude_session_discards_the_pending_turn_list():
    async with _blocked_read() as (srv, sess, client, _):
        sess.active_window.active_pane._claude_session_id += 1
    assert [f["t"] for _, f in srv.frames] == ["plugin_screen", "plugin_screen_close"]


async def test_changing_the_transcript_path_discards_the_pending_turn_list():
    async with _blocked_read() as (srv, sess, client, _):
        sess.active_window.active_pane._xc_path = "another.jsonl"
    assert [f["t"] for _, f in srv.frames] == ["plugin_screen", "plugin_screen_close"]


async def test_disconnecting_the_client_discards_the_pending_turn_list():
    async with _blocked_read() as (srv, sess, client, _):
        srv.clients.remove(client)
    assert len(srv.frames) == 1


async def test_closing_the_loading_screen_discards_only_that_clients_reply():
    async with _blocked_read() as (srv, sess, first, calls):
        second = _client(srv, sess)
        await srv._cmd_plugin_open(second, sess, {"name": "turns"})
        await harness.wait_for(lambda: len(srv.frames) == 2)
        await srv._cmd_plugin_action(first, sess, {"id": panel.LIST_ID, "do": "close"})
    assert len(calls) == 1
    assert [f["t"] for c, f in srv.frames if c is first] == ["plugin_screen", "plugin_screen_close"]
    assert [f["rows"][0]["label"] for c, f in srv.frames if c is second and f["rows"]] == ["결과"]


async def test_closing_the_list_still_delivers_the_requested_copy():
    async with _blocked_read() as (srv, sess, client, _):
        await srv._cmd_plugin_action(client, sess, {
            "id": panel.LIST_ID, "do": "copy-prompt", "input": "1:0"})
        await srv._cmd_plugin_action(client, sess, {"id": panel.LIST_ID, "do": "close"})
    assert [f["t"] for _, f in srv.frames] == ["plugin_screen", "plugin_screen_close", "clipboard"]


async def test_json_parser_for_list_detail_and_copy_runs_off_loop():
    path, srv, sess = _setup(_user("첫 질문"))
    state = {}
    threads = []
    push = panel._turns.TurnParser.push_event

    def record(parser, event):
        threads.append(threading.get_ident())
        return push(parser, event)

    try:
        with patch.object(panel._turns.TurnParser, "push_event", record):
            await _open(srv, sess, (), state)
            for action in ("detail", "copy-answer"):
                with open(path, "a", encoding="utf-8") as fh:
                    fh.write(_answer(action))
                await _action(srv, sess, {"id": panel.LIST_ID, "do": action, "input": "1:0"}, state)
        assert len(threads) == 3 and threading.get_ident() not in threads, threads
    finally:
        os.unlink(path)


async def test_an_appended_tool_result_cannot_change_an_earlier_snapshot():
    path, srv, sess = _setup(_user("질문") + _answer("처음 답", tool="t1"))
    pane = sess.active_window.active_pane
    try:
        before = await panel._read_file(srv, pane, path)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(_line(type="user", message={"content": [
                {"type": "tool_result", "tool_use_id": "t1", "content": "ok"}]}))
            fh.write(_answer("다음 답"))
        after = await panel._read_file(srv, pane, path)
        assert before[0].answer == "처음 답" and before[0].tools[0].state == "running"
        assert after[0].answer.endswith("다음 답") and after[0].tools[0].state == "ok"
    finally:
        os.unlink(path)


async def test_a_late_copy_from_a_closed_screen_never_overwrites_a_newer_copy():
    path, srv, sess = _setup(_user("질문"))
    os.unlink(path)
    client = _client(srv, sess)
    for first in ("old", "new"):
        srv.frames.clear()
        gates = {"old": asyncio.Event(), "new": asyncio.Event()}

        async def copy(name):
            await gates[name].wait()
            yield {"t": "clipboard", "data": name}

        def screen(server, sess, req):
            return copy(req["input"]) if req["do"] == "copy" else {"t": "plugin_screen_close"}

        with patch("pytmuxlib.servercmd.featurecalls_screens.plugin_screen", screen):
            for req in ({"do": "copy", "input": "old"}, {"do": "close"}, {"do": "copy", "input": "new"}):
                await srv._cmd_plugin_action(client, sess, dict(req, id="x"))
            jobs = list(srv._bg_tasks)
            gates[first].set()
            await harness.wait_for(lambda: any(f["t"] == "clipboard" for _, f in srv.frames))
            for gate in gates.values():
                gate.set()
            await asyncio.gather(*jobs)
        copied = [f["data"] for _, f in srv.frames if f["t"] == "clipboard"]
        assert copied[-1] == "new" and (first == "old") == ("old" in copied), copied


async def test_late_turn_copy_yields_to_user_selection():
    from pytmuxlib.claude import promptedit

    for drag in (True, False):
        srv, pane = _Server({}), _Pane(1)
        sess = _Sess([pane])
        client = _client(srv, sess)
        entered, release = asyncio.Event(), asyncio.Event()

        async def copy():
            yield [{"t": "notice"}, {"t": "clipboard", "data": "old"}]

        async def send(client, frame):
            if frame["t"] == "notice":
                entered.set()
                await release.wait()
            srv.frames.append((client, frame))

        srv._send_to = send
        with patch("pytmuxlib.servercmd.featurecalls_screens.plugin_screen", return_value=copy()):
            await srv._cmd_plugin_action(client, sess, {"id": "x", "do": "copy"})
            await entered.wait()
            if drag:
                srv._popup_pane_for = lambda *_: None
                pane.extract_range = lambda *_: "new"
                await srv._cmd_copy_range(client, sess, {"pane": 1, "_req_token": 7})
            else:
                pane._pedit_out, pane._pedit_token = [("selection", "new")], 7
                await promptedit._flush_out(srv, client, pane)
            release.set()
            await asyncio.gather(*srv._bg_tasks)
        assert [f for _, f in srv.frames] == [
            {"t": "selection", "text": "new", "_req_token": 7}, {"t": "notice"}]


async def test_copies_keep_the_order_they_were_requested_in():
    """늦게 나온 프롬프트 복사(끝 공백 탐침·잘라내기)와 빈 선택은 그 뒤에 요청한 턴 복사를 못 이긴다."""
    srv, pane = _Server({}), _Pane(1)
    sess = _Sess([pane])
    client = _client(srv, sess)
    turn = {"t": "clipboard", "data": "new"}

    for prompt_first in (True, False):
        srv.frames.clear()
        prompt = srv._copy_order(client)          # 탐침이 도는 동안 턴 목록에서 다시 복사한다
        order = srv._copy_order(client)
        late = [srv._send_user_copy(client, {"t": "selection", "text": "old"}, prompt),
                srv._send_plugin_screen_response(client, sess, {}, turn, order)]
        for reply in late if prompt_first else late[::-1]:
            await reply
        # 선택 회신은 클라가 기다리므로 빠지지 않고 글만 빈다.
        assert [f.get("text", f.get("data")) for _, f in srv.frames] == (
            ["old", "new"] if prompt_first else ["new", ""])

    srv.frames.clear()
    order = srv._copy_order(client)
    srv._popup_pane_for = lambda *_: None
    pane.extract_range = lambda *_: ""
    await srv._cmd_copy_range(client, sess, {"pane": 1})
    await srv._send_plugin_screen_response(client, sess, {}, turn, order)
    assert [f for _, f in srv.frames] == [{"t": "selection", "text": ""}, turn]


async def test_deferred_prompt_copies_carry_the_order_of_their_request():
    from pytmuxlib.claude import promptedit, promptsel

    srv, pane = _Server({}), _Pane(1)
    sess = _Sess([pane])
    sess.tabs = [SimpleNamespace(window=sess.active_window)]
    sess.active_window.panes = lambda: [pane]
    client = _client(srv, sess)
    srv._popup_pane_for = lambda *_: None
    srv._broadcast_session = lambda *_: None
    sent = []

    async def send(client, msg, order=None):
        sent.append((msg["text"], order))

    srv._send_user_copy = send
    view = promptsel.View()
    with patch.object(promptsel, "server_view", return_value=view):
        # 첫 걸음은 탐침만 세우고(복사 동작 없음), 다음 틱이 글을 낸다.
        steps = iter([(promptsel.Sel(anchor=0, queue=("copy",)), []),
                      (promptsel.Sel(), [("copy", "글")])])
        with patch.object(promptsel, "step", lambda *_: next(steps)):
            await promptsel.server_prompt_sel(srv, client, sess, "copy", 1, "")
            asked = client._plugin_screen_order
            srv._copy_order(client)
            promptsel.server_tick(srv, sess)
            await asyncio.gather(*srv._bg_tasks)
        assert sent == [("글", asked)]

        pane._psel = promptsel.Sel(anchor=0, queue=("x",))   # 선택이 정착할 때까지 잘라내기가 선다
        await promptedit.server_prompt_edit(srv, client, sess, "cut", 1, "", "")
        asked = client._plugin_screen_order
        srv._copy_order(client)
        pane._psel = promptsel.Sel()
        with patch.object(promptedit, "start", return_value=(promptedit.Ed(), [])):
            promptedit._try_start(srv, sess, pane, sess.active_window, 0.0)
        pane._pedit_out = [("selection", "잘린 글")]
        await promptedit._flush_out(srv, client, pane)
        assert sent[1:] == [("잘린 글", asked)]


async def test_a_late_detail_reply_does_not_move_the_row_chosen_after_it():
    path, srv, sess = _setup(_user("하나") + _user("둘"))
    try:
        state = {}
        req = {"id": panel.LIST_ID, "do": "detail", "state": state}
        early = panel.screen(srv, sess, dict(req, input="1:0"))
        later = panel.screen(srv, sess, dict(req, input="1:1"))
        assert (await _last(later))["text"].startswith("둘")
        assert (await _last(early))["text"].startswith("하나")
        back = await _action(srv, sess, {"id": panel.DETAIL_ID, "do": "close"}, state)
        assert back["selected"] == 1
    finally:
        os.unlink(path)


# ── pytmux-1046: 자리 있는 글은 재료째 싣는다 ─────────────────────────────────
def _said_in(loc, phrase):
    """클라가 하는 일을 흉내낸다 — 실려 온 재료(`{fmt, args}`)로 `loc` 로케일의 글을 짓는다.

    네이티브 클라는 **한국어 원문 포맷을 키로** 제 표에서 번역을 찾는다(`base::i18n::tf`).
    여기서는 정본 카탈로그가 그 표다: `fmt` 와 같은 ko 글의 열쇠를 찾아 그 열쇠의 `loc` 글에
    인자를 채운다. 열쇠를 못 찾으면 그 재료로는 아무도 번역을 못 한다 — 그것이 곧 결함이다."""
    cat = panel.i18n._CATALOG
    keys = [k for k, v in cat["ko"].items() if v == phrase["fmt"]]
    assert keys, "재료의 원문 포맷이 카탈로그에 없다 — 클라가 못 옮긴다: %r" % (phrase,)
    assert all(isinstance(v, str) for v in phrase["args"].values()), phrase
    return cat[loc][keys[0]].format(**phrase["args"])


async def test_strings_with_slots_carry_the_ingredients_to_rebuild_them_in_english():
    """pytmux-1046: 서버 로케일은 ko 다. 자리(`{n}`)가 있는 글을 완성된 글로만 보내면 영어 GUI 가
    원문을 못 찾아 한국어가 그대로 뜬다 — 재료(`i18n`)를 함께 실어야 클라가 제 말로 다시 짓는다.

    재는 것은 **재료로 지은 영어**다(값을 만드는 `phrase` 가 아니라 스펙에 실린 것)."""
    assert panel.i18n.get_locale() == "ko"
    path, srv, sess = _setup(_user("첫 질문") + _answer("첫 답", tool="t1")
                             + _user("둘째") + _answer("둘째 답"))
    try:
        state = {}
        spec = await _open(srv, sess, (), state=state)
        # ① 목록 줄의 셋째 칸(`turns.meta`) — 줄의 `i18n.col2`.
        row = spec["rows"][0]
        assert row["cols"][2] == "답 3자 · 도구 1", row
        assert _said_in("en", row["i18n"]["col2"]) == "answer 3 chars · tools 1", row
        assert _said_in("ko", row["i18n"]["col2"]) == row["cols"][2], row
        # 끊기지 않은 줄의 글은 자료다 — 재료가 없어야 클라가 번역하지 않는다.
        assert "label" not in row["i18n"], row
        # 판 위 한 줄(파일 · 확신도) — `i18n.head`.
        name = os.path.basename(path)
        assert spec["head"] == f"{name} · 세션 추정(입력 이력 없음)", spec["head"]
        assert _said_in("en", spec["i18n"]["head"]) == \
            f"{name} · session guessed (no input history)", spec["i18n"]

        detail = await _action(srv, sess, {"id": "claude-turns", "do": "detail", "row": 0,
                                          "input": "1:0"}, state)
        # ② 상세 판 제목(`turns.detail_title`) — `i18n.title`.
        assert detail["title"] == "턴 #1"
        assert _said_in("en", detail["i18n"]["title"]) == "Turn #1", detail["i18n"]
        # ③ 본문의 구분줄(`turns.tools` · `turns.answer`) — 그 **줄 번호**로 실린다.
        lines = detail["text"].split("\n")
        said = {int(k[4:]): v for k, v in detail["i18n"].items() if k.startswith("line")}
        assert sorted(lines[i] for i in said) == ["──── 답 ────", "──── 도구 1 ────"], (lines, said)
        english = [_said_in("en", said[i]) if i in said else line for i, line in enumerate(lines)]
        assert english == ["첫 질문", "", "──── answer ────", "첫 답", "",
                           "──── tools 1 ────", "[running] Bash  ls -la"], english
        # 재료로 ko 를 지으면 서버가 지은 글 그대로다(줄 번호가 어긋나면 여기서 운다).
        assert [_said_in("ko", said[i]) if i in said else line
                for i, line in enumerate(lines)] == lines
    finally:
        os.unlink(path)


async def test_line_ingredients_point_at_the_right_line_when_the_prompt_has_many():
    """본문의 줄 번호는 `\\n` 으로 센다 — 프롬프트·답이 여러 줄이어도 말인 줄을 가리킨다.
    끊긴 턴의 «(중단됨)» 은 줄의 글(`i18n.label`)과 본문(`line<n>`) 둘 다에 재료가 실린다."""
    turn = SimpleNamespace(prompt="한 줄\n두 줄\n\n넷째 줄", answer="답 하나\n답 둘", interrupted=True,
                           kind="prompt", at="", tools=[
                               SimpleNamespace(state="ok", name="Bash", summary="a\nb"),
                               SimpleNamespace(state="error", name="Read", summary="")])
    text, carried = panel._detail_body(turn)
    lines = text.split("\n")
    assert {k: lines[int(k[4:])] for k in carried} == {
        "line4": "(중단됨)", "line6": "──── 답 ────", "line10": "──── 도구 2 ────"}, (lines, carried)
    assert panel.detail_text(turn) == text                      # 복사하는 글 = 판에 보이는 글
    assert _said_in("en", carried["line4"]) == "(interrupted)"
    assert _said_in("en", carried["line10"]) == "──── tools 2 ────"

    spec = panel._list_spec(1, None, "/x/s.jsonl", [turn], "sure", "")
    row = spec["rows"][0]
    assert row["label"] == "한 줄  (중단됨)", row
    assert _said_in("en", row["i18n"]["label"]) == "한 줄  (interrupted)", row
    assert _said_in("en", spec["i18n"]["head"]) == "s.jsonl · this pane's session", spec
    # 기록을 못 찾은 판에는 머리줄도 그 재료도 없다(빈 재료는 클라가 빈 글로 덮는다).
    assert panel._list_spec(1, None, None, (), "", "turns.no_file")["i18n"] == {}


async def test_the_empty_copy_notice_is_translated_by_a_client_that_never_opened_the_panel():
    """pytmux-1046: 정본 클라는 알림을 `key` 로 제 카탈로그에서 찾는다(`client._notice_text`).
    `turnspanel` 은 **서버가 판을 열 때에야** import 되므로, 알림 키의 등록이 거기 있으면 클라
    카탈로그에 그 키가 없어 서버가 지은 글(한국어)이 영어 클라에 그대로 뜬다. 등록은 클라가 늘
    읽는 `pytmuxlib.claude` 에 있어야 한다 — **서브프로세스**에서 그 모듈만 import 해 잰다
    (이름 동기화의 저장 알림 `nsmsg.saved` 가 먼저 밟은 함정이다 — 그 알림과 시험은 pytmux-1056 에서 은퇴)."""
    import subprocess
    import sys
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    code = (
        "import importlib, sys;"
        "importlib.import_module('pytmuxlib.claude');"
        "from pytmuxlib import i18n;"
        "assert 'pytmuxlib.claude.turnspanel' not in sys.modules, '판 모듈이 import 됨(격리 실패)';"
        "i18n.set_locale('en');"
        "got=[i18n.has(k) and i18n.t(k) for k in ('turns.nothing_prompt','turns.nothing_answer')];"
        "assert got==['Nothing to copy (empty prompt)','Nothing to copy (empty answer)'], got;"
        "print('OK')"
    )
    r = subprocess.run([sys.executable, "-c", code], cwd=root,
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and "OK" in r.stdout, (r.stdout, r.stderr)
