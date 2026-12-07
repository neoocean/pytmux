"""서버 수명·패널·옵션 자리의 기능 직접 호출(pytmux-808 S09 · `pytmuxlib/featurecalls_life.py`).

재는 것 셋:

1. **차례표** — 함수마다 어느 기능을 어떤 차례로 부르나. 차례는 종전 레지스트리 순회 차례
   (`plugins.PLUGIN_MODULES`)와 같아야 한다(`*_serialize` 의 dict 합치기는 뒤가 이긴다).
2. **예외 가드** — `pane_env`·`shell_launch` 의 실패가 패널 spawn 을 막지 않는다.
3. **호출 자리** — 코어(model·server·serverio·serverpty·serverpersist·servertree)가 실제로
   그 함수를 부른다(값 만드는 함수만 재면 호출을 지워도 통과한다 — 공허 통과 방지). 저장 형식
   (`plugin_state` · `plugin_opts`)은 구판 픽스처를 읽어 같은 상태를 내야 한다(R4).
"""
import ast
import asyncio
import base64
import contextlib
import inspect
import os

from harness import patched, running_server, wait_for
from pytmuxlib import blocks, claude, featurecalls_life as fc, ime, rec
from pytmuxlib.claude import exitbang, namesync, prompthistory
from pytmuxlib.model import Pane

#: 기능 이름 → PLUGIN 객체. 차례표 오라클이 이 객체들의 메서드를 갈아끼워 부름을 기록한다.
_FEATURES = {
    "blocks": blocks.PLUGIN, "claude-code": claude.PLUGIN,
    "claude-exit-bang": exitbang.PLUGIN, "claude-name-sync": namesync.PLUGIN,
    "claude-prompt-history": prompthistory.PLUGIN, "ime-indicator": ime.PLUGIN,
    "rec": rec.PLUGIN,
}

#: ★ 골든 차례표 — 종전 레지스트리가 훅마다 부르던 기능과 그 차례(PLUGIN_MODULES 차례).
#: 줄을 바꾸는 것은 동작을 바꾸는 것이다.
EXPECTED = {
    "server_opts_init": ["blocks", "claude-code", "claude-name-sync",
                         "claude-prompt-history", "ime-indicator", "rec"],
    "server_opts_serialize": ["blocks", "claude-code", "claude-name-sync",
                              "claude-prompt-history", "ime-indicator", "rec"],
    "server_init": ["claude-code", "rec"],
    "server_shutdown": ["rec"],
    "server_background": ["claude-code"],
    "server_usage_refresh": ["claude-code"],
    "pane_init": ["claude-code", "claude-exit-bang", "claude-prompt-history"],
    "pane_reset": ["claude-code", "claude-exit-bang", "claude-name-sync",
                   "claude-prompt-history"],
    "pane_closing": ["claude-code"],
    "pane_serialize": ["claude-code", "claude-name-sync", "claude-prompt-history"],
    "pane_restore": ["claude-code", "claude-name-sync", "claude-prompt-history"],
    "pane_env": ["claude-code"],
    "shell_launch": ["blocks"],
    "pane_osc": ["blocks", "claude-code"],
    "pane_cwd": ["blocks"],
}


def _recorders(hook, log):
    """훅 `hook` 을 가진 기능마다 기록기를 만든다 — {기능 클래스: {hook: 대체}}."""
    out = {}
    for name, plugin in _FEATURES.items():
        cls = type(plugin)
        orig = inspect.getattr_static(cls, hook, None)
        if orig is None:
            continue
        static = isinstance(orig, staticmethod)
        is_async = inspect.iscoroutinefunction(getattr(plugin, hook))

        def body(*args, _n=name):
            log.append(_n)
            if hook.endswith("serialize"):
                return {"order": _n, _n: True}      # 같은 키 "order" — 뒤가 이겨야 한다
            if hook == "shell_launch":
                return args[-2] + [_n]
            return None

        if is_async:
            async def fn(*args, _b=body):
                return _b(*args)
        else:
            fn = body
        if not static:
            fn = (lambda f: (lambda self, *a: f(*a)))(fn)     # 메서드 자리 — self 를 떼고 넘긴다
        out[cls] = staticmethod(fn) if static else fn
    return out


@contextlib.contextmanager
def _class_patched(cls, name, value):
    """클래스 칸을 이 블록 동안만 갈아끼운다. `harness.patched` 는 `getattr` 로 원래 값을 잡아
    staticmethod 를 **벗긴 함수**로 되돌리므로(그러면 다음 호출에 self 가 끼어든다) 여기서는
    `__dict__` 의 원본을 그대로 쥔다."""
    saved = cls.__dict__[name]
    setattr(cls, name, value)
    try:
        yield
    finally:
        setattr(cls, name, saved)


async def _call(hook, pane):
    srv = object()
    args = {
        "server_opts_init": (srv, {}), "server_opts_serialize": (srv,),
        "server_init": (srv,), "server_shutdown": (srv,),
        "server_background": (srv,), "server_usage_refresh": (srv,),
        "pane_init": (pane,), "pane_reset": (pane,), "pane_closing": (srv, pane),
        "pane_serialize": (pane,), "pane_restore": (pane, {}),
        "pane_env": (srv, {}, "k"), "shell_launch": (srv, ["sh"], {}),
        "pane_osc": (pane, "133", "A"), "pane_cwd": (pane,),
    }[hook]
    r = getattr(fc, hook)(*args)
    if inspect.isawaitable(r):
        r = await r
    return r


async def test_call_order_matches_the_golden_table():
    """함수마다 부르는 기능·차례가 골든 표와 같다. 하나를 지우거나 차례를 바꾸면 운다."""
    for hook, want in EXPECTED.items():
        log = []
        pane = Pane(-1, -1, 20, 5)          # 기록기를 꽂기 전에 — 생성자도 pane_init 을 부른다
        reps = _recorders(hook, log)
        assert [n for n in _FEATURES if type(_FEATURES[n]) in reps] == sorted(
            want, key=list(_FEATURES).index), (hook, "골든 표와 기능이 가진 훅이 다르다")
        stack = [_class_patched(cls, hook, fn) for cls, fn in reps.items()]
        for cm in stack:
            cm.__enter__()
        try:
            r = await _call(hook, pane)
        finally:
            for cm in reversed(stack):
                cm.__exit__(None, None, None)
        assert log == want, (hook, log, want)
        if hook.endswith("serialize"):
            assert r["order"] == want[-1], (hook, r, "dict 합치기는 뒤가 이긴다")
            assert all(r[n] for n in want), (hook, r)
        if hook == "shell_launch":
            assert r == ["sh"] + want, r


async def test_golden_table_matches_the_old_registry_order():
    """골든 표 = 종전 `Registry` 가 발견 차례대로 순회하던 결과(S13 이 레지스트리를 지울 때까지
    대조한다). 기능이 새 훅을 달았는데 차례표에 안 적으면 여기서 운다."""
    from pytmuxlib import plugins
    reg = plugins.load()
    for hook, want in EXPECTED.items():
        got = [p.name for p in reg.plugins if getattr(p, hook, None) is not None]
        assert got == want, (hook, got, want)
    assert fc.upstream_caps() == reg.upstream_caps()


async def test_upstream_caps_is_the_sorted_union():
    assert fc.upstream_caps() == sorted(set(blocks.PLUGIN.upstream_caps)
                                        | set(claude.PLUGIN.upstream_caps))
    assert {"blocks", "claude", "cwd"} <= set(fc.upstream_caps())


async def test_failing_pane_env_and_shell_launch_do_not_block_spawn():
    logged = []
    srv = type("S", (), {"_log_error": lambda self, where: logged.append(where)})()

    def boom(*_a):
        raise RuntimeError("simulated")

    with patched(type(claude.PLUGIN), pane_env=boom):
        env = {"A": "1"}
        fc.pane_env(srv, env, "k")              # 삼킨다
        assert env == {"A": "1"}
    with patched(type(blocks.PLUGIN), shell_launch=boom):
        assert fc.shell_launch(srv, ["sh"], {}) == ["sh"]     # 원래 argv 로 간다
    with patched(type(blocks.PLUGIN), shell_launch=lambda self, s, a, e: None):
        assert fc.shell_launch(srv, ["sh"], {}) == ["sh"]     # None → 원래 argv
    assert logged == ["pane_env", "shell_launch"], logged


async def test_featurecalls_module_imports_no_textual_or_rich_at_top():
    """서버·model 이 읽는 모듈이다 — 머리에서 기능·textual·rich 를 읽지 않는다(기능은 지연 import)."""
    src = open(fc.__file__, encoding="utf-8").read()
    tops = [n for n in ast.parse(src).body if isinstance(n, (ast.Import, ast.ImportFrom))]
    assert all(getattr(n, "module", None) == "__future__" for n in tops), \
        [ast.dump(n) for n in tops]


# ---- 코어 호출 자리 ----------------------------------------------------------

#: 이 단계가 레지스트리에서 걷은 훅. 코어가 다시 레지스트리로 부르면(되살아남) 운다.
_CONVERTED = ("server_init", "server_shutdown", "server_opts_init", "server_opts_serialize",
              "pane_init", "pane_reset", "pane_closing", "pane_serialize", "pane_restore",
              "pane_env", "pane_osc", "pane_cwd", "shell_launch", "upstream_caps",
              "server_background", "server_usage_refresh")
_CORE = ("model.py", "server.py", "serverio.py", "serverpty.py", "serverpersist.py",
         "serverremote.py", "servertree.py")


async def test_core_no_longer_reaches_these_hooks_through_the_registry():
    lib = os.path.dirname(fc.__file__)
    bad = []
    for name in _CORE:
        tree = ast.parse(open(os.path.join(lib, name), encoding="utf-8").read())
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Attribute) and node.attr in _CONVERTED):
                continue
            base = node.value
            # self.plugins.<훅> · plugins.get().<훅> · reg.<훅>
            text = ast.unparse(base)
            if text != "featurecalls_life" and not text.endswith("_featurecalls()"):
                bad.append(f"{name}:{node.lineno} {text}.{node.attr}")
    assert not bad, bad


async def test_new_pane_installs_feature_fields():
    """`Pane.__init__` → pane_init: claude · exit-bang · prompt-history 의 칸이 선다."""
    p = Pane(-1, -1, 20, 5)
    assert p._tok_state == {"peak": 0, "total": 0}               # claude
    assert p._xb_own is None and p._xb_until == 0.0               # exit-bang
    assert p._ph_history == [] and p._ph_inbuf == ""              # prompt-history


async def test_respawn_resets_feature_fields():
    """`Pane.reinit` → pane_reset: 네 기능의 새 셸 리셋."""
    p = Pane(-1, -1, 20, 5)
    p._xb_own, p._xb_dirty = "claude", True
    p._ph_inbuf, p._ph_history = "half typed", ["kept"]
    p._ns_synced, p._ns_last_kw = True, "proj"
    p.reinit(-1, -1, 20, 5)
    assert p._xb_own is None and p._xb_dirty is False            # exit-bang
    assert p._ph_inbuf == "" and p._ph_history == ["kept"]        # prompt-history(이력 유지)
    assert p._ns_synced is False and p._ns_last_kw is None        # name-sync
    assert p._session_tokens == 0                                 # claude


#: 구판이 쓴 패널 스냅샷의 `plugin_state`(평평한 dict · 세 기능 키가 섞여 있다).
_OLD_PLUGIN_STATE = {
    "_claude": None, "_claude_usage": None, "last_prompt": "fix the bug",
    "_claude_session_id": 4, "prompt_clear_mode": True, "pending_prompts": ["next one"],
    "_tok_state": {"peak": 10, "total": 99}, "_session_tokens": 99,
    "_ns_synced": True, "_ns_last_kw": "proj",
    "_ph_history": ["first", "second"], "_ph_ids": [0, 1], "_ph_next_id": 2,
}


async def test_old_snapshot_plugin_state_round_trips():
    """구판 스냅샷 → import_state(pane_restore) → export_state(pane_serialize) 가 같은
    `plugin_state` 를 낸다. 키 이름·안쪽 모양 그대로(R4)."""
    old = Pane(-1, -1, 20, 5).export_state()
    old["plugin_state"] = dict(_OLD_PLUGIN_STATE)
    p = Pane(-1, -1, 20, 5)
    p.import_state(old)
    assert p.pending_prompts == ["next one"] and p._session_tokens == 99
    assert p._ns_synced is True and p._ph_history == ["first", "second"]
    assert p.export_state()["plugin_state"] == _OLD_PLUGIN_STATE


async def test_legacy_snapshot_without_plugin_state_keeps_pending_prompts():
    old = Pane(-1, -1, 20, 5).export_state()
    del old["plugin_state"]
    old["pending_prompts"] = ["legacy"]
    p = Pane(-1, -1, 20, 5)
    p.import_state(old)
    assert p.pending_prompts == ["legacy"]


#: 구판 opts.json 의 `plugin_opts` — 기능마다 기본값이 아닌 값.
_OLD_PLUGIN_OPTS = {
    "shell_integration": False, "claude_auto_retry": False, "claude_long_turn_sec": 42,
    "namesync_rules": [{"host": "", "os": "", "path": "/w", "keyword": "kw"}], "ph_max_lines": 2,
    "ime_show": False, "capture": True,
}


async def test_old_opts_json_round_trips_through_a_real_server():
    """구판 opts.json → `Server.__init__`(server_opts_init) → 런타임 변경 → `_save_opts`
    (server_opts_serialize). 읽은 값이 서야 하고, 바꾼 값이 `plugin_opts` 밑으로 가야 한다."""
    import json

    import pytmux
    async with running_server() as (srv, _task, _sock):
        try:
            with open(srv.opts_path, "w", encoding="utf-8") as f:
                json.dump({"plugin_opts": _OLD_PLUGIN_OPTS}, f)
            again = pytmux.Server(srv.sock_path)      # 같은 상태 파일을 읽는다(listen 안 함)
            assert again.shell_integration is False                 # blocks
            assert again.claude_auto_retry is False                 # claude
            assert again.claude_long_turn_sec == 42
            assert again._namesync_rules == _OLD_PLUGIN_OPTS["namesync_rules"]   # name-sync
            assert again._ph_max_lines == 2                         # prompt-history
            assert again.ime_show is False                          # ime
            assert again.capture is True                            # rec
            # 런타임 변경이 저장에 실려야 한다 — carry(읽은 plugin_opts 를 그대로 이어받기)만으로는
            # 이 값이 안 바뀐다(serialize 호출을 지우면 여기서 운다).
            again.ime_show, again.shell_integration = True, True
            again._save_opts()
            saved = json.load(open(srv.opts_path, encoding="utf-8"))["plugin_opts"]
            assert saved["ime_show"] is True and saved["shell_integration"] is True
            for k in ("claude_auto_retry", "claude_long_turn_sec", "namesync_rules",
                      "ph_max_lines", "capture"):
                assert saved[k] == _OLD_PLUGIN_OPTS[k], (k, saved[k])
        finally:
            try:
                os.unlink(srv.opts_path)
            except OSError:
                pass


async def test_real_server_pane_gets_the_osc_observer():
    """실 서버가 만든 패널: OSC 7(blocks → cwd) 과 OSC 777 cc-title(claude) 이 둘 다 닿는다."""
    async with running_server() as (srv, _task, _sock):
        sess = srv.ensure_default_session(80, 24)
        pane = sess.active_window.active_pane
        assert pane.osc_handler is fc.pane_osc
        pane.feed(b"\x1b]7;file://host/tmp/s09\x1b\\")
        cwd = fc.pane_cwd(pane)
        assert cwd and cwd.replace("\\", "/").endswith("/tmp/s09"), cwd
        kw = base64.b64encode("제목".encode()).decode()
        pane.feed(f"\x1b]777;pytmux;cc-title;{pane.pane_key};{kw}\x1b\\".encode())
        assert getattr(pane, "_cc_titled", None) == "제목"


async def test_closing_a_pane_runs_the_feature_close_step():
    """servertree 가 패널을 트리에서 뺄 때 pane_closing(claude) 이 돈다 — 무장된 재시도 타이머를 거둔다."""
    async with running_server() as (srv, _task, _sock):
        sess = srv.ensure_default_session(80, 24)
        srv.split_pane(sess, "tb")
        pane = sess.active_window.active_pane
        handle = asyncio.get_running_loop().call_later(3600, lambda: None)
        pane._retry_handle, pane._retry_pending = handle, True
        srv.kill_pane(sess, pane)
        assert handle.cancelled() and pane._retry_handle is None


async def test_panel_env_runs_the_feature_env_step():
    """serverpty `_panel_env` → pane_env(claude) 가 실제로 불린다."""
    called = []
    async with running_server() as (srv, _task, _sock):
        with patched(type(claude.PLUGIN),
                     pane_env=lambda self, s, env, key: called.append(key)):
            srv._panel_env("k" * 16)
    assert called == ["k" * 16], called


async def test_link_hello_advertises_the_upstream_caps():
    """serverremote `remote_attach` 의 링크 hello 가 `caps` 에 기능 능력을 싣는다(페더레이션).
    실제 업스트림 없이 전송을 가짜로 세우고, hello 를 잡은 뒤 송신 실패로 접어 정리한다 —
    실 링크 시험(test_remote)은 Windows 에서 건너뛰어 이 자리를 못 잰다."""
    from pytmuxlib import serverremote

    sent = []

    async def fake_write(_writer, msg):
        sent.append(msg)
        return False                       # 송신 실패 → remote_attach 가 정리하고 False

    class _W:
        def close(self):
            pass

    async with running_server(allow_errors=("remote_attach hello",)) as (srv, _task, _sock):
        async def transport(*_a):
            return None, _W(), None, None
        srv._remote_transport = transport
        sess = srv.ensure_default_session(80, 24)
        with patched(serverremote, write_msg=fake_write):
            ok = await srv.remote_attach(sess, endpoint="tcp:127.0.0.1:1")
    assert ok is False
    hello = next(m for m in sent if m.get("t") == "hello")
    assert hello.get("caps") == fc.upstream_caps(), hello


async def test_server_shutdown_runs_the_feature_shutdown_step():
    """serverio `shutdown` → server_shutdown(rec: 캡처 파일 닫기). 소켓·루프 없는 최소 서버로
    부른다 — 엔드포인트 파일·pty-host 정리는 막아 둔다(라이브 상태를 안 건드린다)."""
    import tempfile

    from pytmuxlib import ptyhostmgr
    from pytmuxlib.server import Server

    called = []
    srv = Server.__new__(Server)
    srv.running, srv.sessions, srv._pty_host, srv.loop = True, {}, None, None
    srv.sock_path = os.path.join(tempfile.mkdtemp(prefix="pytmux-s09-"), "s09.sock")
    srv.remote_shutdown = lambda: None
    srv._cleanup_endpoint_files = lambda owned_only: None
    with patched(ptyhostmgr, shutdown_host_sync=lambda *a, **k: None),             patched(type(rec.PLUGIN), server_shutdown=lambda self, s: called.append(s)):
        srv.shutdown()
    assert called == [srv], called


async def test_serve_starts_the_feature_background_work():
    """serverio `serve` → server_background(claude: 토큰 동기화·statusline·사용량 API 루프)를
    태스크로 띄운다."""
    started = []

    async def bg(self, server):
        started.append(server)
        await asyncio.Event().wait()           # 서버 수명 동안 산다(종료 때 취소)

    with patched(type(claude.PLUGIN), server_background=bg):
        async with running_server() as (srv, _task, _sock):
            await wait_for(lambda: started, timeout=5.0)
            assert started == [srv]


async def test_usage_loop_runs_the_feature_usage_refresh():
    """serverio `_usage_loop` → server_usage_refresh(claude: 그림자 /usage 1회)."""
    calls = []
    async with running_server() as (srv, _task, _sock):
        async def refresh(self, server):
            calls.append(server)
            server.running = False             # 한 바퀴만

        srv.usage_refresh_sec = 0.01
        with patched(type(claude.PLUGIN), server_usage_refresh=refresh):
            await asyncio.wait_for(srv._usage_loop(), 5.0)
        srv.running = True                     # teardown 은 제 손으로 내린다
    assert calls == [srv], calls
