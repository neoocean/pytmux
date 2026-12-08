"""콘텐츠 탭 ① 서버(pytmux-742) — PTY 없는 콘텐츠 패널·탭 모형과 open_content/request_content.

시나리오 `pytmux/info-tab-scenario-2026-12-05` §3.3·§3.4. 가짜 kind 로 돈다 — 내장 kind
(`about`)의 모듈이 아직 없어도 이 시험은 선다(content.py 는 내장 kind 를 지연 import 한다).
"""
import asyncio
import json
import types

import harness
from harness import server_only, teardown
from pytmuxlib import content as _content
from pytmuxlib.model import ClientConn, Pane
from pytmuxlib.protocol import frame_msg


class _Writer:
    """클라 소켓 대역 — 서버가 쓴 프레임을 모아 메시지 목록으로 푼다."""

    def __init__(self):
        self.buf = b""

    def write(self, data):
        self.buf += data

    async def drain(self):
        pass

    def close(self):
        pass

    def msgs(self):
        out, b = [], self.buf
        while len(b) >= 4:
            n = int.from_bytes(b[:4], "big")
            if len(b) < 4 + n:
                break
            try:
                out.append(json.loads(b[4:4 + n].decode("utf-8")))
            except ValueError:
                pass
            b = b[4 + n:]
        return out


def _fake_provider(title="fake", lines=("hello fake",), data=None):
    return types.SimpleNamespace(
        title=title,
        data=lambda srv: dict(data if data is not None else {"x": 1}),
        fallback_lines=lambda srv, cols: list(lines))


async def _setup(srv, sess_cols=80, sess_rows=24):
    sess = srv.ensure_default_session(sess_cols, sess_rows)
    w = _Writer()
    client = ClientConn(w)
    client.session = sess
    client.cols, client.rows = sess_cols, sess_rows
    return sess, client, w


def _notices(w):
    return [m for m in w.msgs() if m.get("t") == "notice"]


async def _cmd(srv, client, action, **kw):
    await srv._handle_cmd(client, {"t": "cmd", "action": action, **kw})


async def test_open_adds_tab_without_child_process():
    """열면 탭 +1 · 패널은 pty/child/master 가 비어 있고 **셸을 안 띄운다**(spawn_pane 호출 0)."""
    _content.register("fake", _fake_provider())
    srv, task, sock = await server_only()
    real = srv.spawn_pane
    try:
        sess, client, w = await _setup(srv)
        spawned = []
        srv.spawn_pane = lambda *a, **k: (spawned.append(1), real(*a, **k))[1]
        n = len(sess.tabs)
        await _cmd(srv, client, "open_content", kind="fake", args={})
        assert len(sess.tabs) == n + 1
        assert spawned == [], "콘텐츠 탭이 셸을 띄웠다"
        tab = sess.tabs[sess.active_index]
        pane = tab.window.root
        assert isinstance(pane, Pane) and pane.content == {"kind": "fake", "args": {}}
        assert pane.pty is None and pane.child_pid == -1 and pane.master_fd == -1
        assert pane.host_pane_id is None and pane.pane_key is None
        assert tab.name == "fake" and tab.window.auto_rename is False
        # 양성 단언: 패널은 늘었다(위 «프로세스 0» 이 공허 통과가 아니게).
        assert sum(len(t.window.panes()) for t in sess.tabs) == n + 1
        # 폴백 글이 패널 화면에 부어졌다.
        assert "hello fake" in harness.pane_text(pane)
        # 프로세스 이름 조회 자리는 None(자동 이름·ssh 감지가 터지지 않는다).
        assert srv._fg_command(pane) is None
        assert srv._pane_shell_pid(pane) == -1
    finally:
        srv.spawn_pane = real
        _content.unregister("fake")
        await teardown(srv, task, sock)


async def test_same_kind_twice_is_one_tab_and_goes_there():
    _content.register("fake", _fake_provider())
    srv, task, sock = await server_only()
    try:
        sess, client, w = await _setup(srv)
        await _cmd(srv, client, "open_content", kind="fake")
        n = len(sess.tabs)
        ci = sess.active_index
        await _cmd(srv, client, "select_window", index=0)
        assert sess.active_index == 0
        await _cmd(srv, client, "open_content", kind="fake")
        assert len(sess.tabs) == n, "같은 kind 가 두 번째 탭을 만들었다"
        assert sess.active_index == ci
    finally:
        _content.unregister("fake")
        await teardown(srv, task, sock)


async def test_new_content_tab_goes_before_pinned_tabs():
    _content.register("fake", _fake_provider())
    srv, task, sock = await server_only()
    try:
        sess, client, w = await _setup(srv)
        srv.new_window(sess)
        srv.set_pinned(sess, 1, True)
        pinned = sess.tabs[-1]
        srv.open_content_tab(sess, "fake")
        assert sess.tabs[-1] is pinned
        assert srv._tab_content_kind(sess.tabs[-2]) == "fake"
    finally:
        _content.unregister("fake")
        await teardown(srv, task, sock)


async def test_unknown_kind_is_refused_with_a_notice():
    _content.register("fake", _fake_provider())
    srv, task, sock = await server_only()
    saved = dict(_content._BUILTIN)
    try:
        sess, client, w = await _setup(srv)
        n = len(sess.tabs)
        # 모양 위반 · 미등록 · 내장 표에 있으나 모듈이 없는 kind — 전부 거절, 탭 수 불변.
        _content._BUILTIN["ghost"] = "pytmuxlib._no_such_content_module"
        for bad in ("nope", "Bad Kind", "", None, 7, "ghost"):
            w.buf = b""
            await _cmd(srv, client, "open_content", kind=bad)
            assert len(sess.tabs) == n, bad
            ns = _notices(w)
            assert ns and ns[0]["key"] == "msg.content_kind_unknown", (bad, ns)
        assert _content.get("ghost") is None
    finally:
        _content._BUILTIN.clear()
        _content._BUILTIN.update(saved)
        _content.unregister("fake")
        await teardown(srv, task, sock)


async def test_input_to_a_content_pane_is_dropped():
    """키·붙여넣기·동기화 입력이 버려진다 — 플러그인 입력 훅도 안 지난다."""
    import base64
    _content.register("fake", _fake_provider())
    srv, task, sock = await server_only()
    seen = []
    # 입력 부수효과의 자리는 `featurecalls_io` 다(pytmux-809 S10 — 서버가 부르는 곳).
    from pytmuxlib import featurecalls_io as fio
    real_in, real_paste = fio.server_input, fio.server_paste
    try:
        sess, client, w = await _setup(srv)
        fio.server_input = lambda *a, **k: seen.append("input")
        fio.server_paste = lambda *a, **k: seen.append("paste")
        srv.open_content_tab(sess, "fake")
        pane = sess.active_window.root
        writes = []
        pane.pty = types.SimpleNamespace(write=lambda d: writes.append(d))
        client.session = sess
        data = base64.b64encode(b"abc").decode()
        srv._handle_input(client, {"t": "input", "data": data, "pane": pane.id})
        srv._write_paste(pane, "pasted")
        sess.active_index = 0
        assert writes == [] and seen == [], (writes, seen)
        # 대조군: 셸 패널 입력은 훅을 지난다(위 단언이 공허하지 않게).
        srv._handle_input(client, {"t": "input", "data": data,
                                   "pane": sess.tabs[0].window.active_pane.id})
        assert seen == ["input"], seen
    finally:
        fio.server_input, fio.server_paste = real_in, real_paste
        _content.unregister("fake")
        await teardown(srv, task, sock)


async def test_structure_commands_are_refused_on_a_content_tab():
    _content.register("fake", _fake_provider())
    srv, task, sock = await server_only()
    try:
        sess, client, w = await _setup(srv)
        srv.new_window(sess)                      # 셸 탭 둘(0,1) + 콘텐츠 탭(2)
        await _cmd(srv, client, "open_content", kind="fake")
        ci = sess.active_index
        cpane = sess.active_window.root
        shapes = [(len(sess.tabs), len(sess.active_window.panes()))]
        for action, kw in (("split", {"orient": "lr"}), ("break_pane", {}),
                           ("join_pane", {"src": 0}), ("swap_pane", {}),
                           ("swap_pane_to", {"id": cpane.id, "to_id": 0}),
                           ("respawn_pane", {}),
                           ("move_pane_to_tab", {"id": cpane.id, "to": 0})):
            w.buf = b""
            await _cmd(srv, client, action, **kw)
            ns = _notices(w)
            assert ns and ns[0]["key"] == "msg.content_tab_refused", (action, ns)
            assert (len(sess.tabs), len(sess.active_window.panes())) == shapes[0], action
            assert sess.active_index == ci and sess.active_window.root is cpane
        # 셸 탭에서 콘텐츠 탭을 끌어 합치려는 join·move 도 거절한다.
        sess.active_index = 0
        for action, kw in (("join_pane", {"src": ci}),
                           ("move_pane_to_tab", {"id": sess.active_window.active_pane.id,
                                                 "to": ci})):
            w.buf = b""
            n_panes = len(sess.active_window.panes())
            await _cmd(srv, client, action, **kw)
            assert _notices(w), action
            assert len(sess.active_window.panes()) == n_panes
            assert len(sess.tabs) == 3
        # 서버 메서드 자체도 같은 가드를 가진다(명령 밖 호출자 방어).
        sess.active_index = ci
        srv.split_pane(sess, "lr")
        srv.break_pane(sess)
        assert len(sess.tabs) == 3 and len(sess.active_window.panes()) == 1
    finally:
        _content.unregister("fake")
        await teardown(srv, task, sock)


async def test_kill_window_closes_a_content_tab():
    _content.register("fake", _fake_provider())
    srv, task, sock = await server_only()
    try:
        sess, client, w = await _setup(srv)
        await _cmd(srv, client, "open_content", kind="fake")
        n = len(sess.tabs)
        await _cmd(srv, client, "kill_window")
        assert len(sess.tabs) == n - 1
        assert all(srv._tab_content_kind(t) is None for t in sess.tabs)
    finally:
        _content.unregister("fake")
        await teardown(srv, task, sock)


async def test_last_shell_tab_closing_closes_content_tabs_too():
    _content.register("fake", _fake_provider())
    srv, task, sock = await server_only()
    try:
        sess, client, w = await _setup(srv)
        await _cmd(srv, client, "open_content", kind="fake")
        await _cmd(srv, client, "select_window", index=0)
        assert srv._tab_content_kind(sess.tabs[0]) is None
        name = sess.name
        await _cmd(srv, client, "kill_window")      # 마지막 셸 탭
        assert sess.tabs == [] and name not in srv.sessions
        # 패널 종료(EOF) 경로로 마지막 셸이 사라질 때도 같다.
        sess2 = srv.new_session(80, 24, "second")
        srv.open_content_tab(sess2, "fake")
        shell = sess2.tabs[0].window.root
        srv._pane_eof(shell)
        assert "second" not in srv.sessions and sess2.tabs == []
    finally:
        _content.unregister("fake")
        await teardown(srv, task, sock)


async def test_wire_shell_tabs_unchanged_and_content_tab_carries_fields():
    _content.register("fake", _fake_provider())
    srv, task, sock = await server_only()
    try:
        sess, client, w = await _setup(srv)
        # 열기 전: 셸 탭의 status/layout 에는 새 칸이 없다.
        st0 = srv._status_msg(sess)
        for wd in st0["windows"]:
            assert "kind" not in wd and "content" not in wd, wd
        lay0 = srv._layout_msg(sess)
        for pm in lay0["panes"]:
            assert "content" not in pm, pm
        shell_windows = json.dumps(st0["windows"], sort_keys=True)
        shell_layout_panes = json.dumps(lay0["panes"], sort_keys=True)
        await _cmd(srv, client, "open_content", kind="fake", args={"a": 1})
        st = srv._status_msg(sess)
        cw = st["windows"][sess.active_index]
        assert cw["kind"] == "content" and cw["content"] == "fake"
        assert all("kind" not in wd for i, wd in enumerate(st["windows"])
                   if i != sess.active_index)
        lay = srv._layout_msg(sess)
        assert lay["panes"][0]["content"] == {"kind": "fake", "args": {"a": 1}}
        # 다시 셸 탭으로 가면 layout 은 종전과 바이트 동일.
        sess.active_index = 0
        assert json.dumps(srv._layout_msg(sess)["panes"], sort_keys=True) == shell_layout_panes
        assert frame_msg(st)        # 직렬화 가능
    finally:
        _content.unregister("fake")
        await teardown(srv, task, sock)


async def test_request_content_reply_shape():
    _content.register("fake", _fake_provider(data={"k": "v"}))
    srv, task, sock = await server_only()
    try:
        sess, client, w = await _setup(srv)
        await _cmd(srv, client, "open_content", kind="fake")
        pane = sess.active_window.root
        w.buf = b""
        await _cmd(srv, client, "request_content", pane=pane.id)
        rep = [m for m in w.msgs() if m.get("t") == "content"]
        assert rep == [{"t": "content", "pane": pane.id, "kind": "fake",
                        "data": {"k": "v"}}], rep
        # 콘텐츠 패널이 아니면(셸 패널 · 없는 id · 쓰레기) data=null.
        shell = sess.tabs[0].window.root
        for pid in (shell.id, 999999, "x"):
            w.buf = b""
            await _cmd(srv, client, "request_content", pane=pid)
            rep = [m for m in w.msgs() if m.get("t") == "content"]
            assert len(rep) == 1 and rep[0]["data"] is None and rep[0]["kind"] is None, rep
    finally:
        _content.unregister("fake")
        await teardown(srv, task, sock)


async def test_fallback_text_refeeds_when_the_size_changes():
    _content.register("fake", _fake_provider(
        lines=("one",)))
    srv, task, sock = await server_only()
    try:
        sess, client, w = await _setup(srv)
        srv.open_content_tab(sess, "fake")
        pane = sess.active_window.root
        srv._layout_msg(sess, 60, 20)
        assert pane._content_fb_size == (pane.cols, pane.rows)
        first = pane._content_fb_size
        srv._layout_msg(sess, 70, 22)
        assert pane._content_fb_size != first
        assert "one" in harness.pane_text(pane)
    finally:
        _content.unregister("fake")
        await teardown(srv, task, sock)


async def test_provider_failure_does_not_break_the_server():
    boom = types.SimpleNamespace(
        title="boom",
        data=lambda s: (_ for _ in ()).throw(RuntimeError("x")),
        fallback_lines=lambda s, c: (_ for _ in ()).throw(RuntimeError("y")))
    _content.register("boom", boom)
    srv, task, sock = await server_only()
    try:
        sess, client, w = await _setup(srv)
        await _cmd(srv, client, "open_content", kind="boom")
        pane = sess.active_window.root
        assert pane.content["kind"] == "boom"
        w.buf = b""
        await _cmd(srv, client, "request_content", pane=pane.id)
        rep = [m for m in w.msgs() if m.get("t") == "content"]
        assert rep and rep[0]["data"] is None
        # provider 결함은 error.log 에 남는다 — 이 시험은 그것을 의도했다.
    finally:
        _content.unregister("boom")
        await teardown(srv, task, sock, allow_errors=("content_fallback", "request_content"))


async def test_content_tab_survives_restart_serialization_without_crashing():
    """영속은 ⑥ 의 몫이다 — 여기서는 직렬화가 **터지지 않는 것**만 본다(결과는 모른다)."""
    _content.register("fake", _fake_provider())
    srv, task, sock = await server_only()
    try:
        sess, client, w = await _setup(srv)
        srv.open_content_tab(sess, "fake")
        node = srv._serialize_resume_node(sess.active_window.root)
        json.dumps(node)                       # 직렬화가 터지지 않고 JSON 이 된다
        srv.restart_check()
        srv.save_layout(sess, "content-probe") if False else None
    finally:
        _content.unregister("fake")
        await teardown(srv, task, sock)


def test_registry_lazy_builtin_missing_module_only_rejects_that_kind():
    saved = dict(_content._BUILTIN)
    try:
        _content._BUILTIN["ghost"] = "pytmuxlib._no_such_content_module"
        assert _content.get("ghost") is None
        assert not _content.valid_kind("Bad") and _content.valid_kind("about")
        try:
            _content.register("Bad Kind", object())
        except ValueError:
            pass
        else:
            raise AssertionError("잘못된 kind 가 등록됐다")
    finally:
        _content._BUILTIN.clear()
        _content._BUILTIN.update(saved)
