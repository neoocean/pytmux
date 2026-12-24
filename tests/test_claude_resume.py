"""claude-resume 플러그인 배선 회귀 — 마일스톤 2.

서버측(handle_server_request)은 페이크 서버로 단위 검증(실 pty/claude 안 띄움).
클라측(명령/메시지/피커 화면)은 헤드리스 Textual 앱으로 검증."""
import importlib

import harness  # noqa: F401  (sys.path 주입)

cr = importlib.import_module("pytmuxlib.claude.resume")
sess_mod = importlib.import_module("pytmuxlib.claude.resume.sessions")

_UUID = "3c7eadab-718e-4202-ae0d-e98519c729db"


# ---- 서버측: handle_server_request ----

class _FakePty:
    def __init__(self):
        self.written = b""

    def write(self, b):
        self.written += b


class _FakePane:
    def __init__(self):
        self.pty = _FakePty()


class _FakeWin:
    def __init__(self, pane):
        self.active_pane = pane


class _FakeSess:
    active_window = None


class _FakeServer:
    def __init__(self):
        self.pane = _FakePane()
        self.win = _FakeWin(self.pane)
        self.new_window_args = None
        self.broadcasted = False

    def new_window(self, sess, path=None):
        self.new_window_args = (sess, path)
        sess.active_window = self.win        # 새 탭의 활성 패널이 생긴 것을 흉내

    def _broadcast_session(self, sess):
        self.broadcasted = True


async def test_list_sessions_request_returns_sessions():
    """목록 회신 — **awaitable 로** 온다.

    훑기가 `~/.claude/projects` 전체(이 머신 실측 3.1GB · 18초)라 루프에서 하면 그 동안
    모든 패널이 멎는다. 그래서 executor 로 나가고, 디스패처가 awaitable 을 기다린다
    (`handle_server_request` 규약 — mdir 도 같은 길이다)."""
    fake = [{"id": _UUID, "cwd": "D:\\x", "title": "t", "mtime": 1.0,
             "project": "office/x"}]
    with harness.patched(sess_mod, list_sessions=lambda limit=None: fake):
        resp = cr.handle_server_request(object(), _FakeSess(),
                                               "claude_list_sessions", {})
        assert not isinstance(resp, dict), "루프에서 훑고 있다(멎는다)"
        assert await resp == {"t": "claude_sessions", "sessions": fake}


async def test_resume_request_opens_tab_in_cwd_and_injects():
    srv = _FakeServer()
    sess = _FakeSess()
    out = cr.handle_server_request(
        srv, sess, "claude_resume_session",
        {"session_id": _UUID, "cwd": "D:\\p4\\office\\rx"})
    assert out is None                                   # 회신 없음(방송으로 갱신)
    assert srv.new_window_args == (sess, "D:\\p4\\office\\rx")   # 세션 cwd 로 새 탭
    assert srv.pane.pty.written == f"claude --resume {_UUID}\r".encode()
    assert srv.broadcasted


async def test_resume_request_rejects_bad_session_id():
    srv = _FakeServer()
    out = cr.handle_server_request(
        srv, _FakeSess(), "claude_resume_session",
        {"session_id": "bad; rm -rf /", "cwd": None})
    assert out is None
    assert srv.new_window_args is None                   # 새 탭 안 열림
    assert srv.pane.pty.written == b""                   # 주입 없음
    assert not srv.broadcasted


async def test_the_spec_screen_resumes_in_the_listed_cwd_even_from_an_empty_store():
    """★ 네이티브 클라의 길(Tier C 스펙): 목록을 열 때 적어 둔 cwd·제목이 **그 클라의
    보관함**에 남아 있어야 고른 세션이 원래 디렉토리에서 열린다.

    `req["state"]` 는 연결의 `plugin_state` 그 자체다. 종전에는 `req.get("state") or {}` 로
    읽어, 빈 보관함(거짓)이면 **새 dict** 에 적고 버렸다 — 그러면 리줌은 cwd 를 못 찾아
    엉뚱한 디렉토리에서 새 탭을 열고, 안내의 제목도 비었다(정본 `_resume` 과 갈린다)."""
    fake = [{"id": _UUID, "cwd": "D:\\p4\\office\\rx", "title": "리줌할 세션",
             "mtime": 1.0, "project": "office/rx"}]
    store = {}                                   # 연결의 보관함 — 아직 아무것도 없다
    srv, sess = _FakeServer(), _FakeSess()
    with harness.patched(sess_mod, list_sessions=lambda limit=None: fake):
        spec = await cr.plugin_screen(srv, sess, {"do": "open", "name": "claude-resume",
                                                  "state": store})
    assert [r["key"] for r in spec["rows"]] == [_UUID], spec
    assert (store.get("claude-resume") or {}).get("cwds") == {_UUID: "D:\\p4\\office\\rx"}, (
        f"목록의 cwd 가 그 클라의 보관함에 안 남았다(새 dict 에 적고 버렸다): {store}")

    out = cr.plugin_screen(srv, sess, {"id": "claude-resume", "do": "resume", "row": 0,
                                       "input": _UUID, "state": store})
    assert srv.new_window_args == (sess, "D:\\p4\\office\\rx"), srv.new_window_args
    assert srv.pane.pty.written == f"claude --resume {_UUID}\r".encode()
    close, notice = out
    assert close == {"t": "plugin_screen_close", "id": "claude-resume"}, close
    assert notice["key"] == "cresume.opening" and notice["kw"] == {"title": "리줌할 세션"}, notice


async def test_the_spec_screen_without_a_store_still_answers():
    """`state` 칸이 아예 없는 호출(상태 없는 화면)은 종전대로 돈다 — 목록은 오고, 리줌은
    cwd 없이(서버 기본 자리에서) 연다. 터지지 않는다."""
    fake = [{"id": _UUID, "cwd": "D:\\x", "title": "t", "mtime": 1.0, "project": "office/x"}]
    srv, sess = _FakeServer(), _FakeSess()
    with harness.patched(sess_mod, list_sessions=lambda limit=None: fake):
        spec = await cr.plugin_screen(srv, sess, {"do": "open", "name": "claude-resume"})
    assert [r["key"] for r in spec["rows"]] == [_UUID], spec
    out = cr.plugin_screen(srv, sess, {"id": "claude-resume", "do": "resume", "input": _UUID})
    assert srv.new_window_args == (sess, None), srv.new_window_args
    assert out[0] == {"t": "plugin_screen_close", "id": "claude-resume"}, out


async def test_unknown_action_returns_none():
    assert cr.handle_server_request(object(), _FakeSess(),
                                           "something_else", {}) is None


# ---- 클라측: 명령/메시지/화면 ----

async def test_command_requests_list_and_message_opens_picker():
    from harness import make_app, server_only, teardown
    srv, task, sock = await server_only()
    try:
        app = make_app(sock, None, None)
        async with app.run_test(size=(100, 36)) as pilot:
            await pilot.pause(0.3)
            sent = []
            app.send_cmd = lambda c, **kw: sent.append((c, kw))
            # 명령 → 서버에 목록 요청
            assert cr.handle_command(app, "cr", []) is True
            assert ("claude_list_sessions", {}) in sent
            assert getattr(app, "_want_claude_sessions", False) is True
            # 응답 메시지 → 피커 화면 push
            ok = cr.handle_message(app, {"t": "claude_sessions", "sessions": [
                {"id": _UUID, "cwd": "D:\\x", "title": "제목", "mtime": 1.0,
                 "project": "office/x"}]})
            assert ok is True
            await pilot.pause(0.2)
            assert app.screen_stack[-1].__class__.__name__ == "ClaudeResumeScreen"
            assert getattr(app, "_want_claude_sessions", True) is False
    finally:
        await teardown(srv, task, sock)


async def test_picker_enter_resumes_selected_session():
    from harness import make_app, server_only, teardown
    screen_mod = importlib.import_module("pytmuxlib.claude.resume.screen")
    srv, task, sock = await server_only()
    try:
        app = make_app(sock, None, None)
        async with app.run_test(size=(100, 36)) as pilot:
            await pilot.pause(0.3)
            sent = []
            app.send_cmd = lambda c, **kw: sent.append((c, kw))
            app.display_message = lambda *a, **k: None
            sessions = [
                {"id": _UUID, "cwd": "D:\\p4\\office\\rx", "title": "리줌할 세션",
                 "mtime": 1.0, "project": "office/rx"},
                {"id": "11111111-2222-3333-4444-555555555555", "cwd": "D:\\y",
                 "title": "다른 세션", "mtime": 2.0, "project": "x/y"},
            ]
            app.push_screen(screen_mod.ClaudeResumeScreen(sessions))
            await pilot.pause(0.2)
            scr = app.screen_stack[-1]
            scr._resume(0)                       # 첫 행 리줌
            await pilot.pause(0.1)
            assert ("claude_resume_session",
                    {"session_id": _UUID, "cwd": "D:\\p4\\office\\rx"}) in sent
            # 리줌 후 화면 닫힘
            assert not any(s.__class__.__name__ == "ClaudeResumeScreen"
                           for s in app.screen_stack)
    finally:
        await teardown(srv, task, sock)


async def test_picker_empty_list_shows_none_and_esc_closes():
    from harness import make_app, server_only, teardown
    screen_mod = importlib.import_module("pytmuxlib.claude.resume.screen")
    srv, task, sock = await server_only()
    try:
        app = make_app(sock, None, None)
        async with app.run_test(size=(100, 36)) as pilot:
            await pilot.pause(0.3)
            app.push_screen(screen_mod.ClaudeResumeScreen([]))
            await pilot.pause(0.2)
            scr = app.screen_stack[-1]
            assert scr.query_one("#crnone")          # 빈 안내 표시
            await pilot.press("escape")
            await pilot.pause(0.1)
            assert not any(s.__class__.__name__ == "ClaudeResumeScreen"
                           for s in app.screen_stack)
    finally:
        await teardown(srv, task, sock)
