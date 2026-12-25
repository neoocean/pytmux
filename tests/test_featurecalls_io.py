"""서버 입력·스캔·상태·명령 자리의 기능 직접 호출(pytmux-809 S10 · `pytmuxlib/featurecalls_io.py`).

재는 것 넷:

1. **차례표** — 함수마다 어느 기능을 어떤 차례로 부르나(종전 레지스트리 순회 차례와 같아야 한다)와
   돌려주는 값의 규칙(OR · 첫 비-None · 거르기 결과 · 블록 출처 우선순위).
2. **명령표** — 기능 액션이 `servercmd._CMD_TABLE` 의 정식 줄이고, 그 응답 방식이 기능 소스가
   돌려주는 지시와 같다. 핸들러가 지시대로 방송·재동기·회신을 한다(어긋나면 던진다).
3. **중계** — 종전 `relay_actions()` 기여분 8개가 정적 `_REMOTE_RELAY_ACTIONS` 에 있다.
4. **호출 자리** — 코어가 그 함수를 실제로 부른다(값 만드는 함수만 재면 호출을 지워도 통과한다 —
   공허 통과 방지). 코어가 레지스트리로 되돌아가면 AST 검사가 운다.
"""
import ast
import asyncio
import base64
import contextlib
import inspect
import os
import re
import sys

from harness import patched, running_server, wait_for
from pytmuxlib import blocks, claude, ime, ncd, p4changes, servercmd
from pytmuxlib import featurecalls_io as fio
from pytmuxlib.claude import exitbang, prompthistory, resume
from pytmuxlib.model import Pane

_FEATURES = {
    "blocks": blocks, "claude-code": claude,
    "claude-exit-bang": exitbang,
    "claude-prompt-history": prompthistory, "claude-resume": resume,
    "ime-indicator": ime, "ncd": ncd,
    "p4-show-submitted-changelists": p4changes,
}

#: ★ 골든 차례표 — 종전 레지스트리가 훅마다 부르던 기능과 그 차례. 줄을 바꾸는 것은 동작을 바꾸는 것이다.
EXPECTED = {
    # (셋째였던 claude-name-sync 의 이름 동기화 스캔은 pytmux-1056 에서 은퇴했다.)
    "server_scan": ["claude-code", "claude-exit-bang"],
    "server_status": ["blocks", "claude-code", "claude-prompt-history", "ime-indicator"],
    "server_pane_overview": ["claude-code"],
    "server_input_filter": ["claude-exit-bang"],
    "server_input": ["claude-code", "claude-exit-bang", "claude-prompt-history"],
    "server_paste": ["claude-code", "claude-exit-bang", "claude-prompt-history"],
    # (`server_pty_output` — REC 캡처 — 는 pytmux-930 에서 걷었다.)
    "server_control": ["blocks", "claude-code"],
    "plugin_command_action": ["claude-code", "claude-prompt-history", "ime-indicator"],
}


@contextlib.contextmanager
def _feature_patched(cls, name, value):
    saved = cls.__dict__[name]
    setattr(cls, name, value)
    try:
        yield
    finally:
        setattr(cls, name, saved)


def _call(hook):
    srv, pane = object(), object()
    args = {
        "server_scan": (srv, None, None), "server_status": (srv, None, None, {}, True),
        "server_pane_overview": (srv, pane, {}), "server_input_filter": (srv, pane, b"x"),
        "server_input": (srv, pane, b"x"), "server_paste": (srv, pane, b"x"),
        "server_control": (srv, None, "c", []),
        "plugin_command_action": ("name", []),
    }[hook]
    return getattr(fio, hook)(*args)


async def test_call_order_matches_the_golden_table():
    """함수마다 부르는 기능·차례가 골든 표와 같다(아무도 값을 안 내 끝까지 도는 경우)."""
    for hook, want in EXPECTED.items():
        log = []
        stack = []
        for name in want:
            cls = _FEATURES[name]
            assert hook in cls.__dict__, (hook, name, "기능이 그 훅을 안 가진다")
            stack.append(_feature_patched(
                cls, hook, lambda *a, _n=name, **k: log.append(_n)))
        for cm in stack:
            cm.__enter__()
        try:
            _call(hook)
        finally:
            for cm in reversed(stack):
                cm.__exit__(None, None, None)
        assert log == want, (hook, log, want)


async def test_golden_table_matches_the_old_registry_order():
    """골든 표 = 종전 `Registry` 가 발견 차례대로 순회하던 결과 — 글자로 얼린 `EXPECTED`.
    레지스트리는 S13b(pytmux-812)에서 지워졌고, 기능 모듈을 `FEATURE_PACKAGES` 차례로 훑은
    결과가 이 얼린 표와 같아야 한다."""
    from pytmuxlib import features
    mods = features.import_all()
    for hook, want in EXPECTED.items():
        got = [p.NAME for p in mods if getattr(p, hook, None) is not None]
        assert got == want, (hook, got, want)
    # 구현이 0 이라 호출 자리째 지운 훅 — 누가 다시 달면 여기서 운다(자리를 되살려야 한다).
    for hook in ("server_filter_rows", "server_pending"):
        assert not [p.NAME for p in mods if getattr(p, hook, None)], hook
    # 블록·꼬리 출처: 둘 다 `blocks_wire` 를 낸다 — 차례(claude 턴 먼저)는 `fio.pane_blocks` 가
    # 정하고 `test_pane_blocks_prefers_the_claude_turns...` 가 잰다(종전 blocks_rank).
    assert [p.NAME for p in mods if getattr(p, "blocks_wire", None)] == ["blocks", "claude-code"]
    assert [p.NAME for p in mods if getattr(p, "blocks_dirty", None)] == ["blocks", "claude-code"]
    assert [p.NAME for p in mods if getattr(p, "claude_tail", None)] == ["claude-code"]

async def test_return_rules():
    srv = object()
    # server_scan — 하나라도 True 면 True, 둘 다 부른다.
    calls = []
    with _feature_patched(claude, "server_scan",
                        lambda *a: calls.append("cc") or True), \
            _feature_patched(exitbang, "server_scan",
                           lambda *a: calls.append("xb") or False):
        assert fio.server_scan(srv, None, None) is True
    assert calls == ["cc", "xb"]
    # server_input_filter — None 이면 원본, 바이트면 그것(빈 바이트 = 삼킴).
    with _feature_patched(exitbang, "server_input_filter", lambda s, p, d: None):
        assert fio.server_input_filter(srv, None, b"abc") == b"abc"
    with _feature_patched(exitbang, "server_input_filter", lambda s, p, d: b""):
        assert fio.server_input_filter(srv, None, b"abc") == b""
    # server_control — 첫 비-None(blocks 가 먼저).
    with _feature_patched(blocks, "server_control", lambda *a: "B"), \
            _feature_patched(claude, "server_control", lambda *a: "C"):
        assert fio.server_control(srv, None, "x", []) == "B"
    with _feature_patched(blocks, "server_control", lambda *a: None), \
            _feature_patched(claude, "server_control", lambda *a: "C"):
        assert fio.server_control(srv, None, "x", []) == "C"
    # 실물: 어느 기능도 모르는 명령은 None(코어가 unknown).
    assert fio.server_control(srv, None, "no-such-control", []) is None
    # server_status — prompthistory 에만 client= 가 간다.
    seen = {}
    with _feature_patched(prompthistory, "server_status",
                        lambda s, ss, w, m, f, client=None: seen.update(ph=client)), \
            _feature_patched(claude, "server_status",
                           lambda s, ss, w, m, f: seen.update(cc=True)), \
            _feature_patched(ime, "server_status",
                           lambda s, ss, w, m, f: seen.update(ime=True)):
        marker = object()
        fio.server_status(srv, None, None, {}, True, client=marker)
    assert seen == {"ph": marker, "cc": True, "ime": True}, seen


async def test_plugin_command_action_matches_the_registry_for_every_tool_name():
    from pytmuxlib import clientutil as cu
    from pytmuxlib import features
    owners = [m for m in features.import_all() if hasattr(m, "plugin_command_action")]

    def old_loop(name, args):          # 종전 `Registry.plugin_command_action` — 첫 비-None
        for m in owners:
            r = m.plugin_command_action(name, args)
            if r is not None:
                return r
        return None
    names = [n for n, *_r in list(cu.COMMANDS) + list(cu.TOOL_COMMANDS)]
    mapped = 0
    for name in names:
        for args in ([], ["on"], ["off"], ["2"], ["-c"], ["make", "x"]):
            want = old_loop(name, args)
            assert fio.plugin_command_action(name, args) == want, (name, args)
            mapped += want is not None
    assert mapped > 20, mapped        # 오라클이 헛돌지 않게(사상이 실제로 있다)


async def test_pane_blocks_prefers_the_claude_turns_and_clears_both_dirty_marks():
    pane = Pane(-1, -1, 20, 5)
    with patched(blocks, blocks_wire=lambda p: [{"src": "shell"}]):
        with _feature_patched(claude, "blocks_wire",
                            lambda p: [{"src": "turn"}]):
            assert fio.pane_blocks(pane) == [{"src": "turn"}]
        with _feature_patched(claude, "blocks_wire", lambda p: None):
            assert fio.pane_blocks(pane) == [{"src": "shell"}]
    # dirty: blocks 의 표식 + claude 의 표식 — 둘 다 묻고 둘 다 내린다.
    cleared = []
    with _feature_patched(claude, "blocks_dirty", lambda p: True), \
            _feature_patched(claude, "clear_blocks_dirty",
                           lambda p: cleared.append("cc")):
        pane._blocks_dirty = True
        assert fio.pane_blocks_changed(pane) is True
        assert pane._blocks_dirty is False and cleared == ["cc"]
    pane._blocks_dirty = False
    assert fio.pane_blocks_changed(Pane(-1, -1, 20, 5)) is False


async def test_featurecalls_module_imports_nothing_heavy_at_top():
    src = open(fio.__file__, encoding="utf-8").read()
    tops = [n for n in ast.parse(src).body if isinstance(n, (ast.Import, ast.ImportFrom))]
    assert all(getattr(n, "module", None) == "__future__" for n in tops), \
        [ast.dump(n) for n in tops]


# ---- 명령표 -----------------------------------------------------------------

def _gen_command_fixture():
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    path = os.path.join(here, "client", "scripts")
    if path not in sys.path:
        sys.path.insert(0, path)
    import gen_command_fixture
    return gen_command_fixture, here


async def test_every_feature_command_is_a_table_row_with_the_sources_directive():
    """기능 소스의 `server_command` 갈래 전수가 표의 줄이고, 표가 선언한 지시가 소스가 돌려주는
    지시와 같다(소스 긁기 = 클라 픽스처 생성기와 같은 판정)."""
    gen, root = _gen_command_fixture()
    disp, _keys = gen._plugin_commands(root)
    # pytmux-882: 자동 재시도·종료 요약·턴 경고 셋터 셋을 걷었다 · pytmux-883: 토큰 동기화 `token_sync` ·
    # pytmux-885: 토큰 회계 진단 로그 `set_token_debug` · pytmux-930: REC 토글 `set_capture`(코어의 은퇴
    # 안내 핸들러로 옮겼다 — 기능 줄이 아니다).
    assert len(disp) >= 14, disp
    declared = {a: d for a, d, _c in servercmd._FEATURE_COMMANDS}
    assert "set_capture" not in disp and "set_capture" not in declared
    assert set(disp) == set(declared), (sorted(set(disp) ^ set(declared)))
    for action, d in disp.items():
        entry = servercmd._CMD_TABLE[action]
        if declared[action] == servercmd.DYNAMIC:
            assert entry[1] == servercmd.DYNAMIC
            continue
        assert entry[1] == servercmd._DIRECTIVE_DISP[declared[action]], action
        assert gen._PLUGIN_DIRECTIVE[declared[action]] == d, (action, declared[action], d)


def _request_actions():
    """기능 소스의 `handle_server_request` 가 받는 액션 전수(소스에서 긁는다)."""
    gen, _root = _gen_command_fixture()
    out = {}
    for name, plugin in _FEATURES.items():
        src_path = inspect.getsourcefile(plugin)
        text = open(src_path, encoding="utf-8").read()
        body = gen._method_source(text, "handle_server_request")
        if body is None:
            continue
        for grp in re.findall(r'action (?:==|in) (\([^)]*\)|"[^"]+")', body):
            for a in re.findall(r'"([^"]+)"', grp):
                out[a] = name
    return out


async def test_every_feature_request_is_a_handled_table_row():
    got = _request_actions()
    # 바닥 — pytmux-884 가 토큰 팝업 조회(`request_token_log`)를 걷어 12 가 됐다.
    # pytmux-1057 이 파일 관리자의 넷(`request_mdir_*`)을, pytmux-1056 이 이름 동기화의 둘
    # (`namesync_get`·`namesync_set`)을 걷어 6 이 됐다 — 그 여섯은 표에 **은퇴 안내** 줄로 남지만
    # (`servercmd._cmd_request_mdir_*` · `_cmd_namesync_*`) 기능 요청은 아니다.
    assert len(got) >= 6, got
    for gone in ("request_mdir_list", "request_mdir_op", "request_mdir_view", "request_mdir_arc",
                 "namesync_get", "namesync_set"):
        assert gone not in got and gone in servercmd._CMD_TABLE, gone
    assert "request_token_log" not in got and "request_token_log" not in servercmd._CMD_TABLE
    rows = dict(servercmd._FEATURE_REQUESTS)
    assert set(got) == set(rows), sorted(set(got) ^ set(rows))
    for action in got:
        assert servercmd._CMD_TABLE[action][1] == servercmd.HANDLED, action


async def test_relay_set_holds_the_old_feature_contributions():
    """종전 `Registry.relay_actions()`(claude 3 · mdir 4)가 정적 집합에 있다 — 원격 보기 중
    같은 명령이 계속 상류로 중계된다. (claude 의 넷째였던 `token_sync` 는 pytmux-883 에서,
    셋째였던 `request_token_log` 는 pytmux-884 에서, mdir 의 넷 `request_mdir_*` 는 pytmux-1057
    에서 그 기능과 함께 걷었다 — 기여에도 정적 집합에도 없어야 한다.)"""
    from pytmuxlib import features, serverremote
    old = set()
    for m in features.import_all():
        old |= set(getattr(m, "relay_actions", None) or ())
    assert old == {"set_prompt_clear", "jump_prompt"}, old
    assert old <= serverremote._REMOTE_RELAY_ACTIONS
    for gone in ("request_mdir_list", "request_mdir_op", "request_mdir_view", "request_mdir_arc"):
        assert gone not in serverremote._REMOTE_RELAY_ACTIONS, gone
    assert "token_sync" not in serverremote._REMOTE_RELAY_ACTIONS
    assert "request_token_log" not in serverremote._REMOTE_RELAY_ACTIONS
    assert "request_token_log" not in serverremote._REMOTE_REQ_TOKEN_ACTIONS


class _W:
    def write(self, *_a):
        pass

    async def drain(self):
        pass

    def close(self):
        pass


@contextlib.asynccontextmanager
async def _captured_server():
    """`_send_full`·`_broadcast_session`·`_send_to` 를 기록기로 바꾼 실 서버(라우팅만 본다)."""
    from pytmuxlib.model import ClientConn
    async with running_server() as (srv, task, sock):
        sess = srv.ensure_default_session(80, 24)
        client = ClientConn(_W())
        client.session, client.cols, client.rows, client.remote_view = sess, 80, 24, None
        log = []

        async def _full(c, **_k):
            log.append(("full",))
        srv._send_full = _full
        srv._broadcast_session = lambda s: log.append(("bcast",))

        async def _to(c, obj):
            log.append(("to", obj))
            return True
        srv._send_to = _to

        async def run(action, **msg):
            log.clear()
            await srv._handle_cmd(client, {"t": "cmd", "action": action, **msg})
            # executor 회신은 수신 루프 밖에서 나간다(pytmux-1068) — 그 job 까지 기다린다.
            job = getattr(client, "_feature_reply_job", None)
            if job is not None:
                await asyncio.wait([job])
                client._feature_reply_job = None
            return list(log)
        yield srv, client, run


async def test_feature_rows_answer_the_way_the_directive_said():
    async with _captured_server() as (srv, _client, run):
        # broadcast → 세션 방송 다음 요청 클라 full(종전 `_dispatch_plugin_cmd` 차례)
        assert await run("set_ime_indicator", value=False) == [("bcast",), ("full",)]
        assert srv.ime_show is False
        # send_full → full 만
        with _feature_patched(claude, "server_command",
                            lambda s, c, ss, a, m: "send_full"):
            assert await run("set_prompt_clear", value=False) == [("full",)]
        # handled → 아무것도
        assert await run("set_prompt_clear_message", msg="x") == []
        # DYNAMIC(ph_scroll_to) — 기능이 고른 대로
        with _feature_patched(prompthistory, "server_command",
                            lambda s, c, ss, a, m: "broadcast"):
            assert await run("ph_scroll_to", index=0) == [("bcast",), ("full",)]
        with _feature_patched(prompthistory, "server_command",
                            lambda s, c, ss, a, m: "handled"):
            assert await run("ph_scroll_to", index=0) == []
        # 모르는 액션 → 아무것도(종전에도 훅이 아무도 안 받으면 조용히 끝났다)
        assert await run("no_such_action_s10") == []


async def test_a_directive_that_disagrees_with_the_table_raises():
    async with _captured_server() as (_srv, _client, run):
        with _feature_patched(ime, "server_command",
                            lambda s, c, ss, a, m: "send_full"):
            try:
                await run("set_ime_indicator")
            except RuntimeError as e:
                assert "set_ime_indicator" in str(e)
            else:
                raise AssertionError("표와 다른 지시를 조용히 넘겼다")


async def test_request_rows_reply_to_the_requester_only():
    async with _captured_server() as (_srv, _client, run):
        async def slow():
            return {"t": "nc_list", "dirs": []}

        with _feature_patched(ncd, "handle_server_request",
                            lambda s, ss, a, m: slow()):
            got = await run("request_nc_list", _req_token=7)      # awaitable → 기다린다
        assert got == [("to", {"t": "nc_list", "dirs": [], "_req_token": 7})], got
        with _feature_patched(resume, "handle_server_request",
                            lambda s, ss, a, m: None):
            assert await run("claude_resume_session") == []        # None → 회신 없음
        with _feature_patched(resume, "handle_server_request",
                            lambda s, ss, a, m: {"t": "claude_sessions", "sessions": []}):
            got = await run("claude_list_sessions")                # dict → 그대로 회신
        assert got == [("to", {"t": "claude_sessions", "sessions": []})], got
        # (실물 dict 회신의 예였던 `namesync_get` 은 pytmux-1056 에서 은퇴했다 — 기능 요청 줄이
        #  아니라 코어 표의 은퇴 안내 핸들러가 받는다: `test_claude_name_sync.py`.)


async def test_plugin_cmd_reaches_feature_rows_through_the_table():
    """`plugin_cmd`(GUI 팔레트) → 이름 사상 → 표의 기능 줄. 종전 표 → 플러그인 `server_command`
    두 단계가 표 하나가 됐어도 응답 방식은 같다."""
    async with _captured_server() as (srv, _client, run):
        assert await run("plugin_cmd", name="ime-indicator", args=["off"]) == \
            [("bcast",), ("full",)]
        assert srv.ime_show is False
        with patched(fio, plugin_command_action=lambda n, a: ("set_prompt_clear", {"value": None})), \
                _feature_patched(claude, "server_command",
                               lambda s, c, ss, a, m: "send_full"):
            assert await run("plugin_cmd", name="whatever") == [("full",)]


async def test_remote_view_relays_the_feature_actions():
    async with _captured_server() as (srv, client, run):
        relayed = []
        srv.remote_relay = lambda c, m: relayed.append(m["action"]) or True
        client.remote_view = "host"
        # (`request_token_log` 는 pytmux-884 에서 걷었다 — 옛 클라가 보내도 중계하지 않고,
        #  표에 없는 action 의 규약대로 조용히 끝난다. `request_mdir_op` 는 pytmux-1057 에서
        #  걷었다 — 중계하지 않고 이 서버가 은퇴 안내로 답한다: `tests/test_mdir.py`.)
        for action in ("jump_prompt", "request_mdir_op", "request_token_log"):
            await srv._handle_cmd(client, {"t": "cmd", "action": action})
        client.remote_view = None
    assert relayed == ["jump_prompt"]


# ---- 코어 호출 자리 ----------------------------------------------------------

#: 이 단계가 레지스트리에서 걷은 훅. 코어가 다시 레지스트리로 부르면(되살아남) 운다.
_CONVERTED = ("server_scan", "server_filter_rows", "server_status", "server_pane_overview",
              "server_input_filter", "server_input", "server_paste", "server_pending",
              "server_command", "server_control", "server_pty_output",
              "handle_server_request", "plugin_command_action", "relay_actions",
              "pane_blocks", "pane_blocks_changed", "pane_claude_tail")
_CORE = ("model.py", "server.py", "serverio.py", "serverpty.py", "serverpersist.py",
         "serverremote.py", "servertree.py", "servercmd.py",
         os.path.join("claude", "prompthistory", "__init__.py"))


async def test_core_no_longer_reaches_these_hooks_through_the_registry():
    lib = os.path.dirname(fio.__file__)
    bad = []
    for name in _CORE:
        text = open(os.path.join(lib, name), encoding="utf-8").read()
        assert "_dispatch_plugin_cmd(" not in text, name
        for node in ast.walk(ast.parse(text)):
            if not (isinstance(node, ast.Attribute) and node.attr in _CONVERTED):
                continue
            base = ast.unparse(node.value)
            if base not in ("featurecalls_io", "_fio"):
                bad.append(f"{name}:{node.lineno} {base}.{node.attr}")
    assert not bad, bad


@contextlib.contextmanager
def _recording(log, **names):
    """`featurecalls_io` 의 함수를 원본을 부르는 기록기로 바꾼다."""
    reps = {}
    for name, ret in names.items():
        orig = getattr(fio, name)

        def rec_(*a, _n=name, _o=orig, _r=ret, **k):
            log.append(_n)
            return _o(*a, **k) if _r is None else _r
        reps[name] = rec_
    with patched(fio, **reps):
        yield


async def test_core_calls_the_input_status_and_output_functions():
    log = []
    async with running_server() as (srv, _task, _sock):
        sess = srv.ensure_default_session(80, 24)
        pane = sess.active_window.active_pane
        written = []

        class _P:
            def write(self, d):
                written.append(bytes(d))
        real_pty = pane.pty
        pane.pty = _P()
        try:
            with _recording(log, server_input_filter=None, server_input=None):
                with patched(fio, server_input_filter=lambda s, p, d: d.upper()):
                    srv._handle_input(type("C", (), {"session": sess, "remote_view": None})(),
                                      {"t": "input", "pane": pane.id,
                                       "data": base64.b64encode(b"ab").decode()})
                assert written and written[-1] == b"AB", written   # 거른 결과가 PTY 로 간다
            assert "server_input" in log, log
            log.clear()
            with _recording(log, server_paste=None):
                srv._write_paste(pane, "pasted")
            assert log == ["server_paste"], log
        finally:
            pane.pty = real_pty
        log.clear()
        with _recording(log, server_status=None, server_pane_overview=None,
                        server_control="handled-by-feature"):
            st = srv._status_msg(sess, full=True)
            assert "ime_show" in st                          # 실 기능 칸이 실린다
            assert "capture" not in st                       # REC 칸은 은퇴했다(pytmux-930)
            srv._pane_overview(pane)
            assert srv.handle_control("s10-unknown") == "handled-by-feature"
        assert log == ["server_status", "server_pane_overview", "server_control"], log


async def test_flush_loop_scans_and_sends_blocks_and_claude_tail():
    """flush 루프가 스캔하고(`server_scan`), 바뀐 블록(`pane_blocks_changed` → `pane_blocks`)과
    Claude 꼬리(`pane_claude_tail`)를 능력을 광고한 클라에 보낸다."""
    from test_remote import _attach_client, _read_until
    log = []
    async with running_server() as (srv, _task, sock):
        srv.ensure_default_session(80, 24)
        reader, writer = await _attach_client(sock, caps=["blocks", "claude"])
        try:
            await _read_until(reader, lambda m: m.get("t") == "status", what="status")
            pane = next(iter(srv.sessions.values())).active_window.active_pane
            fired = {"blocks": False}

            def changed(p):
                if p is pane and not fired["blocks"]:
                    fired["blocks"] = True
                    return True
                return False
            with _recording(log, server_scan=False), \
                    patched(fio, pane_blocks_changed=changed,
                            pane_blocks=lambda p: [{"start": 0, "end": 1}] if p is pane else None,
                            pane_claude_tail=lambda s, p, force=False: (
                                "{\"tail\":1}\n" if p is pane else None)):
                pane.dirty = True
                got = await _read_until(reader, lambda m: m.get("t") == "blocks", what="blocks")
                assert got["blocks"] == [{"start": 0, "end": 1}]
                got = await _read_until(reader, lambda m: m.get("t") == "claude", what="claude")
                assert got["tail"]
                await wait_for(lambda: "server_scan" in log, timeout=5.0)
                assert "server_scan" in log, log
        finally:
            writer.close()
