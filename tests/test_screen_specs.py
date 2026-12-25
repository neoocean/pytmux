"""플러그인 화면 스펙(Tier C) — 서버가 **무엇을 그릴지**를 자료로 준다.

설계 = `docs/internal/PLUGIN_COMPAT_TEXTUAL_GUI_2026-08-01.md` §4.3 · §8-5 (P4).

# 왜 필요한가

`mdir`·`ncd`·`p4changes` 같은 대화형 플러그인은 화면이 **정본 클라의 Textual 위젯**이라
네이티브 클라에는 통째로 없었다 — P1 이 팔레트에 이름을 올린 뒤로는 "보이는데 눌러도
화면이 없다"가 됐다. 이 슬라이스는 그 화면을 **스펙**으로 옮긴다: 플러그인이 목록/글을
자료로 돌려주고 클라는 두 모양만 그릴 줄 알면 된다.

# 여기서 재는 것

1. 명령 표에 두 줄(`plugin_open`·`plugin_action`)이 있고 **요청한 클라에게만** 회신한다.
2. 아무 플러그인도 안 집으면 **조용히 끝나지 않는다**(알림 — 설계 §8-5).
3. 스펙의 모양이 계약대로다(목록 줄의 `key` 가 뜻을 나르고, 클라가 그것을 되돌려준다).
"""

import contextlib
import harness  # noqa: F401  (경로 설정)
from harness import server_only, teardown


def _server_module(plugin):
    """그 기능 패키지의 `server` 서브모듈 — 스펙 함수가 호출 시점에 `from .server import …`
    로 읽으므로, 이 모듈의 속성을 갈아 끼우면 그대로 먹는다."""
    import importlib
    return importlib.import_module(plugin.__name__ + ".server")


class _Spy:
    """`_send_to` 가 이 클라에게 보낸 메시지를 모은다(회신 대상을 재는 자)."""

    def __init__(self):
        self.sent = []


async def _reply(srv, sess, action, msg):
    """명령 하나를 태우고 그 클라에게 간 메시지들을 돌려준다."""
    spy = _Spy()

    async def fake_send_to(self, client, obj):   # 클래스에 심으므로 self 를 받는다
        if client is spy:
            spy.sent.append(obj)
        return True

    from pytmuxlib.servercmd import _CMD_TABLE
    with harness.patched(type(srv), _send_to=fake_send_to):
        handler = _CMD_TABLE[action][0]
        await handler(srv, spy, sess, msg)
    return spy.sent


async def test_the_table_carries_the_two_screen_commands():
    """명령 표에 데이터로 선언돼 있나 — 클라의 적합성 게이트가 이 표를 본다.

    표에 없으면 서버는 그 action 을 플러그인 훅으로 넘기고 **조용히 끝낸다**(오류도
    로그도 없다). 클라 쪽 `command_conformance.rs` 가 정확히 그 침묵을 막는 게이트다.
    """
    srv, task, sock = await server_only()
    try:
        from pytmuxlib.servercmd import _CMD_TABLE
        for action in ("plugin_open", "plugin_action"):
            assert action in _CMD_TABLE, action
            # HANDLED = 핸들러가 응답을 완결한다(요청 클라에게만 회신).
            assert _CMD_TABLE[action][1] == "handled", action
    finally:
        await teardown(srv, task, sock)


async def test_an_unclaimed_name_gets_a_notice_not_silence():
    """아무 플러그인도 안 집으면 **알림**이 간다(설계 §8-5).

    조용한 누락이 이 저장소의 상습 결함이다 — 사용자에게는 "눌렀는데 아무 일도 안 남"
    으로 보이고, 그건 자기가 잘못 골랐다는 신호로 읽힌다.
    """
    srv, task, sock = await server_only()
    try:
        sess = srv.ensure_default_session(80, 24)
        sent = await _reply(srv, sess, "plugin_open",
                            {"name": "그런-플러그인-없음", "args": []})
        assert len(sent) == 1, sent
        assert sent[0]["t"] == "notice", sent[0]
        # 서버발 표면은 t() 를 못 부른다 — 키와 인자를 함께 실어 클라가 번역한다.
        assert sent[0].get("key") == "msg.plugin_screen_missing", sent[0]
        assert sent[0]["kw"]["name"] == "그런-플러그인-없음", sent[0]
    finally:
        await teardown(srv, task, sock)


async def test_the_close_action_reaches_the_plugin_and_comes_back():
    """`do` 칸이 액션 이름이다 — `action` 은 명령 디스패처의 것이라 쓸 수 없다.

    (여기서 p4 를 실제로 부르지 않는 `close` 로 왕복을 잰다 — 이 상자에 P4PORT 가
    없어도 계약은 같다.)
    """
    srv, task, sock = await server_only()
    try:
        sess = srv.ensure_default_session(80, 24)
        sent = await _reply(srv, sess, "plugin_action",
                            {"id": "p4changes", "do": "close"})
        assert sent and sent[0]["t"] == "plugin_screen_close", sent
        assert sent[0]["id"] == "p4changes", sent
    finally:
        await teardown(srv, task, sock)


async def test_the_list_spec_shape_is_the_contract():
    """목록 스펙의 모양 — 클라가 그리는 것과 되돌려주는 것이 여기 달렸다.

    p4 서브프로세스를 부르지 않으려고 데이터 생성 함수만 바꿔치기한다(스펙을 만드는
    코드가 이 테스트의 대상이지, p4 가 대상이 아니다).
    """
    srv, task, sock = await server_only()
    try:
        sess = srv.ensure_default_session(80, 24)
        plugin = _plugin(srv, "p4-show-submitted-changelists")
        def fake_list(server, sess_, count, cwd):
            return {"t": "p4_changes", "info": "srv:1666", "err": None, "rows": [
                {"change": "68995", "desc": "플러그인 호환 P2", "user": "woojinkim",
                 "when": "2026/08/01", "client": "playground"},
            ]}
        srvmod = _server_module(plugin)
        with harness.patched(srvmod, list_changes_msg=fake_list):
            spec = plugin._changes_spec(srv, sess, 50, None)
        assert spec["t"] == "plugin_screen" and spec["kind"] == "list"
        assert spec["id"] == "p4changes"
        row = spec["rows"][0]
        # ★ `key` 는 **그 줄의 뜻**(CL 번호)이다 — 클라가 액션에 이것을 실어 보낸다.
        #   자리(번호)로 가리키면 목록이 바뀔 때 엉뚱한 CL 을 연다.
        assert row["key"] == "68995", row
        # ★ 줄은 정본 `_ChangesView` 와 같은 토막·같은 차례다(pytmux-613) —
        #   `@CL · 날짜 · 유저 · 설명 첫 줄`.
        assert row["label"] == "@68995", row
        assert row["cols"] == ["2026/08/01", "woojinkim", "플러그인 호환 P2"], row
        # 제목은 정본 `p4cl.title_port`(포트 그대로 — dict 표기가 아니다).
        assert spec["title"] == "submitted changelists — srv:1666", spec["title"]
        # 키 표에 있는 것만 클라가 되돌려준다 — 정본처럼 `q` 도 닫는다.
        assert spec["keys"]["enter"] == "describe", spec
        assert spec["keys"]["q"] == "close", spec
        # 빈 목록과 실패를 가르는 자리.
        assert spec["note"] == "", spec
    finally:
        await teardown(srv, task, sock)


async def test_an_empty_list_says_so_and_an_error_says_something_else():
    """빈 목록과 **실패**는 화면에서 달라야 한다 — 둘 다 "줄이 없다"로 보이면 사용자는
    p4 가 죽은 것을 모른다."""
    srv, task, sock = await server_only()
    try:
        sess = srv.ensure_default_session(80, 24)
        plugin = _plugin(srv, "p4-show-submitted-changelists")
        srvmod = _server_module(plugin)

        def empty(server, sess_, count, cwd):
            return {"t": "p4_changes", "rows": [], "err": None, "info": ""}

        def failed(server, sess_, count, cwd):
            return {"t": "p4_changes", "rows": [], "err": "p4: command not found",
                    "info": ""}

        with harness.patched(srvmod, list_changes_msg=empty):
            spec = plugin._changes_spec(srv, sess, 50, None)
        assert "없습니다" in spec["note"], spec
        with harness.patched(srvmod, list_changes_msg=failed):
            spec = plugin._changes_spec(srv, sess, 50, None)
        assert "command not found" in spec["note"], spec
    finally:
        await teardown(srv, task, sock)


# (토큰 판들 — 일별·기간·세션·머신·한도·경고 이력과 그 탭 띠·모델 고르개 — 의 시험은 pytmux-884
#  (토큰 은퇴 B5)에서 그 판들과 함께 걷었다. 그 이름이 이제 은퇴 안내로 답하는지는
#  `tests/test_token_retire_b5.py` 가 잰다.)


async def test_the_screen_state_belongs_to_the_client_connection():
    """화면 상태는 **그 클라의 것**이다(설계 P5).

    서버 전역에 두면 두 클라가 같은 화면을 열었을 때 서로의 자리를 옮기고, 연결이 끊겨도
    남는다. `ClientConn.plugin_state` 에 매달아 수명을 연결에 묶는다.
    """
    from pytmuxlib.model import ClientConn
    a, b = ClientConn(None), ClientConn(None)
    assert a.plugin_state == {} and b.plugin_state == {}
    a.plugin_state.setdefault("ncd", {})["path"] = "/a"
    assert b.plugin_state == {}, "한 클라의 상태가 다른 클라에 샜다"


class _FakePty:
    """패널의 pty — 받은 바이트만 들고 있는다.

    ☠ **`patched(type(pane), write=…)` 로 심지 마라**(pytmux-173). 프로덕션
    `pytmuxlib.model.Pane` 에는 `write` 가 **없다** — 시험이 그 이름을 진짜 클래스에
    만들어 붙이는 바람에, 플러그인 셋이 `pane.write` 오타로 라이브에서 늘
    `AttributeError` 로 죽는 동안 이 파일의 두 시험은 늘 초록이었다. 가짜는
    프로덕션에 **있는** 이름(`pane.pty`)에만 단다. 전수 오라클은
    `tests/test_pane_write_typo.py`.
    """

    def __init__(self, sink):
        self.sink = sink

    def write(self, data):
        self.sink.append(data)


@contextlib.contextmanager
def _pty_capture(pane):
    """`pane.pty` 를 가짜로 바꿔 쓴 바이트를 모은다(끝나면 되돌린다)."""
    wrote = []
    real = pane.pty
    pane.pty = _FakePty(wrote)
    try:
        yield wrote
    finally:
        pane.pty = real


async def test_ncd_walks_with_state_and_cd_closes_the_screen():
    """`ncd` — 상태 있는 첫 시민. 들어가면 그 클라의 자리가 바뀌고, `cd` 는 화면을 닫는다.

    정본과 **모양이 다르다**(트리 vs 평면 목록)는 것이 설계 §6 이 그은 선이다 — 스펙은
    내용과 선택을 정하고 표현은 각 클라 관례를 따른다. 결과(어디로 cd 하나)는 같다.
    """
    import os
    srv, task, sock = await server_only()
    try:
        sess = srv.ensure_default_session(80, 24)
        from pytmuxlib import ncd as plugin   # 직접(pytmux-810 S11 — 레지스트리 목록 훑기 아님)
        state = {}
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        # ★ 계약이 바뀌었다(pytmux-11 B): 이 화면은 **평면 목록이 아니라 트리**다.
        #   종전에는 첫 줄이 `..`(부모로 올라가는 길)였는데, 트리에서는 부모가 **실제
        #   줄로 위에 있고** 올라가는 손은 `←` 다 — 제보가 요구한 그 변화다.
        spec = plugin._open_tree({"path": here, "cwd": here})
        assert spec["kind"] == "list" and spec["id"] == "ncd"
        # 지금 서 있는 자리가 트리 안에 있고, 커서가 거기 선다.
        assert spec["rows"][spec["selected"]]["key"] == here, spec["selected"]
        # 그리고 그 줄은 **현재 자리**로 표시된다(정본은 노랑 + 표식).
        assert spec["rows"][spec["selected"]]["tag"] == "cwd", spec["rows"][spec["selected"]]
        # 스펙이 자기 키를 정한다(클라는 이 표에 있는 것만 먹는다). 글자뿐 아니라
        # **이름 있는 키**도 실린다 — 트리는 `←→` 로 접고 편다.
        # ★ 정본 `_NcdView.on_key` 의 손 그대로다(pytmux-612) — 글자는 타이핑 찾기라
        #   글자 키(`c`)가 없고, `⇧Enter`/`Ctrl+O` 가 새 패널이다.
        assert spec["keys"] == {"enter": "into",
                                "right": "expand", "left": "collapse",
                                "shift-enter": "newpane", "ctrl-o": "newpane"}
        assert spec["typeahead"]["server"] == "find", spec["typeahead"]

        # `cd` 는 패널에 명령을 넣고 화면을 닫는다 — 정본 Enter 와 같은 결과다.
        pane = sess.active_window.active_pane
        with _pty_capture(pane) as wrote:
            resp = plugin.plugin_screen(srv, sess, {
                "id": "ncd", "do": "cd", "input": here, "state": state,
            })
        assert resp == {"t": "plugin_screen_close", "id": "ncd"}
        assert wrote and here.encode() in wrote[0], wrote
        assert wrote[0].endswith(b"\r"), "Enter 없이 보내면 셸이 실행하지 않는다"
    finally:
        await teardown(srv, task, sock)


async def test_a_path_with_spaces_survives_the_shell():
    """공백·따옴표가 든 경로가 셸에서 쪼개지지 않는다."""
    from pytmuxlib.ncd import _quote
    assert _quote("/a b/c") == '"/a b/c"'
    assert _quote("/plain") == "/plain"


# ── P6 — `mdir`(되돌릴 수 없는 조작이 있던 첫 시민)는 은퇴했다(pytmux-1057) ────────────
#
# 여기 있던 시험 열하나(다열 판 스펙 · 머리/집계 줄 · 숨김·태그 · 삭제 물음 · 복사의 두 단계 덮어쓰기 ·
# 건너뛰기 · 디렉터리 삭제 경고 · 압축 보기 · 패널 cd · «지금 목록에 있는 것만» 관문)는 그 기능과 함께
# 걷었다. 은퇴한 뒤의 계약(이름·옛 와이어가 안내로 답한다 · 파일시스템 불변)은 `tests/test_mdir.py`.

def _tree(tmp):
    """표본 디렉터리 — 하위 하나 + 파일 둘 + 숨김 하나."""
    import os
    os.makedirs(os.path.join(tmp, "sub"), exist_ok=True)
    for name, body in (("a.txt", "가나다"), ("b.txt", "bbb"), (".hidden", "x")):
        with open(os.path.join(tmp, name), "w", encoding="utf-8") as f:
            f.write(body)
    return tmp


async def test_the_core_names_no_feature_and_the_closed_hook_is_gone():
    """☠ 검수 2026-09-05 S-8 — **코어는 플러그인을 모른다.**

    ncd→mdir 연동(pytmux-207)은 한때 `servercmd` 안에서 `p.name == "mdir"` 로 플러그인을 찾아
    그 **사설** `_spec` 을 불렀다. 그것을 훅(`plugin_screen_closed`)으로 고쳤고, 그 훅을 듣는
    기능이 mdir 하나였으므로 은퇴(pytmux-1057)와 함께 훅도 걷었다.

    잰다: ⓐ 코어 소스에 기능 이름이 글자로 없다(은퇴 안내도 표 `featurecalls_io.retired_*` 로 간다)
    ⓑ 코어가 «닫혔다» 를 흘리던 자리가 남아 있지 않다(듣는 이 없는 훅을 부르지 않는다)."""
    import ast
    import inspect as _inspect

    from pytmuxlib import featurecalls_screens, servercmd

    src = _inspect.getsource(servercmd)
    for banned in ('"mdir"', "'mdir'", '"ncd"', "'ncd'", '"mdir-arc"', '"mdir-ow"'):
        assert banned not in src, \
            f"코어가 플러그인 이름 {banned} 를 안다 — «코어는 기능 이름을 글자로 안 가른다» 위반"
    tree = ast.parse(src)
    calls = [n for n in ast.walk(tree)
             if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
             and n.func.attr == "plugin_screen_closed"]
    assert calls == [], "듣는 기능이 없는 «닫혔다» 훅을 코어가 아직 부른다"
    assert not hasattr(featurecalls_screens, "plugin_screen_closed")
    # 은퇴 답은 표를 거친다 — 그 호출이 남아 있다(지우면 옛 판의 키가 «화면 스펙 없음» 으로 떨어진다).
    for hook in ("retired_screen", "retired_request", "retired_command"):
        assert [n for n in ast.walk(tree)
                if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                and n.func.attr == hook], hook


# ── P7 — Claude 쪽 둘: 화면이 없던 마지막 플러그인들 ────────────────────────────

def _plugin(srv, name):
    from pytmuxlib import features         # 기능 모듈(S13a — 서버에 레지스트리가 없다)
    return next(p for p in features.import_all() if p.NAME == name)


async def test_claude_resume_lists_sessions_and_remembers_where_each_one_lives():
    """세션 목록 스펙 — 줄의 **뜻**은 세션 id 이고, 리줌에 필요한 cwd 는 그 클라의
    화면 상태에 적어 둔다.

    왜 상태에 적나: 리줌할 때 `~/.claude/projects` 를 **다시 훑으면** 수백 개 jsonl 을
    두 번 읽는다. 그렇다고 cwd 를 줄의 key 에 붙이면 key 가 뜻 하나를 나른다는 계약이
    깨진다(그 key 는 목록이 바뀌어도 같은 세션을 가리켜야 한다).
    """
    srv, task, sock = await server_only()
    try:
        sess = srv.ensure_default_session(80, 24)
        plugin = _plugin(srv, "claude-resume")
        found = [{"id": "abc-1", "cwd": "/work/one", "title": "첫 세션",
                  "project": "work/one", "mtime": 1_700_000_000.0},
                 {"id": "abc-2", "cwd": "/work/two", "title": "둘",
                  "project": "work/two", "mtime": 1_700_000_100.0}]
        mod = __import__("pytmuxlib.claude.resume.sessions",
                         fromlist=["sessions"])
        state = {}
        with harness.patched(mod, list_sessions=lambda **kw: found):
            spec = await plugin._open_spec(state)
        assert spec["kind"] == "list" and spec["id"] == "claude-resume"
        assert [r["key"] for r in spec["rows"]] == ["abc-1", "abc-2"]
        # ★ 칸 차례는 정본 줄 `시각 · 프로젝트 · 제목` 그대로다(pytmux-614).
        import time as _time
        assert spec["rows"][0]["label"] == _time.strftime(
            "%m-%d %H:%M", _time.localtime(1_700_000_000.0)), spec["rows"][0]
        assert spec["rows"][0]["cols"] == ["work/one", "첫 세션"], spec["rows"][0]
        assert spec["keys"] == {"enter": "resume"}
        assert state["claude-resume"]["cwds"] == {"abc-1": "/work/one",
                                                  "abc-2": "/work/two"}

        # 고른 줄 → 그 세션의 **원래 디렉토리**에서 새 탭 + 리줌 명령 주입.
        opened = []
        with harness.patched(type(srv),
                             new_window=lambda self, s, path=None: opened.append(path),
                             _broadcast_session=lambda self, s: None):
            resp = plugin.plugin_screen(srv, sess, {
                "id": "claude-resume", "do": "resume", "input": "abc-2",
                "state": state,
            })
        # 닫으면서 정본처럼 「새 탭에서 세션 리줌: …」 안내를 낸다(pytmux-614 — 정본
        # `_resume` 의 `cresume.opening`). 서버발 글이라 키+재료로 간다.
        assert resp[0] == {"t": "plugin_screen_close", "id": "claude-resume"}, resp
        assert resp[1]["t"] == "notice" and resp[1]["key"] == "cresume.opening", resp
        assert resp[1]["kw"] == {"title": "둘"}, resp
        # pytmux-1046: `key`+`kw` 는 정본 클라만 읽는다 — 원문이 곧 키인 네이티브 클라가 제 말로
        # 다시 짓게 **재료**(`i18n.text`)도 싣는다. 종전에는 `phrase` 가 돌려준 재료를 버렸다.
        assert resp[1]["i18n"] == {"text": {"fmt": "새 탭에서 세션 리줌: {title}",
                                            "args": {"title": "둘"}}}, resp
        assert opened == ["/work/two"], "적어 둔 cwd 로 안 열었다: %r" % opened
    finally:
        await teardown(srv, task, sock)


async def test_claude_resume_refuses_a_session_id_that_is_not_one():
    """세션 id 는 셸로 들어간다 — 위생 실패면 **탭도 안 연다**(스펙 경로도 같은 문).

    종전에는 이 문이 `handle_server_request` 안에만 있었다. 화면 스펙이 두 번째 입구가
    되면서 같은 함수를 부르게 묶었다 — 입구가 둘인데 문이 하나여야 한다.
    """
    srv, task, sock = await server_only()
    try:
        sess = srv.ensure_default_session(80, 24)
        plugin = _plugin(srv, "claude-resume")
        opened = []
        with harness.patched(type(srv),
                             new_window=lambda self, s, path=None: opened.append(path),
                             _broadcast_session=lambda self, s: None):
            plugin.plugin_screen(srv, sess, {
                "id": "claude-resume", "do": "resume",
                "input": "; rm -rf ~", "state": {},
            })
        assert opened == [], "위생 실패인데 탭을 열었다"
    finally:
        await teardown(srv, task, sock)


async def test_prompt_history_lists_the_same_tail_the_jump_indexes():
    """프롬프트 목록 — **오래된 것이 위, 최신이 아래**이고 처음 커서는 최신이다(정본
    `_HistView._sel = len - 1` · pytmux-616). 줄의 뜻은 tail 슬라이스 안의 자리다.

    ⚠ 여기가 조용히 틀리는 자리다: 점프(`scroll_to_prompt`)의 index 는 tail 기준인데
    목록을 전체 히스토리로 만들면 오래된 패널에서 **엉뚱한 자리로** 점프한다. 그래서
    이 오라클은 tail 보다 긴 히스토리를 준다.
    """
    srv, task, sock = await server_only()
    try:
        sess = srv.ensure_default_session(80, 24)
        plugin = _plugin(srv, "claude-prompt-history")
        pane = sess.active_window.active_pane
        pane._ph_history = ["p%d" % i for i in range(40)]
        spec = plugin._open_spec(srv, sess)
        assert spec["kind"] == "list" and spec["id"] == "prompt-history"
        # tail 슬라이스라 30개, 그리고 그 안의 자리가 key 다(오름차순 · 마지막 = 29).
        assert len(spec["rows"]) == 30, len(spec["rows"])
        # key = `<패널>:<자리>`(pytmux-587 — 점프가 이 판의 패널로 간다).
        assert [r["key"] for r in spec["rows"]] == [f"{pane.id}:{i}" for i in range(30)]
        assert spec["rows"][-1]["label"] == "p39", "최신이 아래가 아니다"
        assert spec["selected"] == 29, "처음 커서가 최신이 아니다"

        jumped = []
        srvmod = _server_module(plugin)
        with harness.patched(srvmod, scroll_to_prompt=lambda s, ss, i, pane_id=None:
                             jumped.append((i, pane_id)) is None), \
             harness.patched(type(srv), _broadcast_session=lambda self, s: None):
            resp = plugin.plugin_screen(srv, sess, {
                "id": "prompt-history", "do": "jump", "input": spec["rows"][-1]["key"],
                "state": {}})
        assert resp == {"t": "plugin_screen_close", "id": "prompt-history"}
        assert jumped == [(29, pane.id)], "고른 줄의 뜻(자리·패널)이 그대로 안 갔다: %r" % jumped
    finally:
        await teardown(srv, task, sock)


def test_ncd_into_closes_without_carrying_the_chosen_path():
    """`ncd` 의 "into"(Enter) 응답은 «닫아라» 뿐이다 — 고른 경로를 싣지 않는다.

    종전에는 `input` 에 경로를 실었다(pytmux-207): 파일 관리자(mdir)의 F10 이 연 트리에서 고른
    자리로 그 판을 옮기는 데만 쓰던 칸이다. mdir 이 은퇴(pytmux-1057)해 읽는 이가 없다."""
    import os
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        _tree(tmp)
        sub = os.path.join(tmp, "sub")
        from pytmuxlib import ncd as ncd_plugin
        resp = ncd_plugin.plugin_screen(None, None, {
            "id": "ncd", "do": "into", "input": sub, "state": {},
        })
        assert resp == {"t": "plugin_screen_close", "id": "ncd"}, resp


async def test_prompt_history_says_it_is_empty_instead_of_showing_nothing():
    """빈 목록은 **빈 화면이 아니다** — 왜 비었는지 한 줄이 있어야 한다(설계 §8-5)."""
    srv, task, sock = await server_only()
    try:
        sess = srv.ensure_default_session(80, 24)
        plugin = _plugin(srv, "claude-prompt-history")
        sess.active_window.active_pane._ph_history = []
        spec = plugin._open_spec(srv, sess)
        assert spec["rows"] == [] and spec["note"], spec
    finally:
        await teardown(srv, task, sock)


# ── 스펙의 글은 **카탈로그를 거친다**(로케일 2026-08-02o) ──────────────────────
#
# 게이트가 못 보던 자리였다: 픽스처는 정본 카탈로그에서 뽑히므로, 스펙에 **직접 적은**
# 한국어는 영어 표(`en_server.rs`)에 못 들어가고 영어 사용자에게 그대로 한국어로 뜬다.
# 정적 스캔은 생성기가 하고(`wire_literals` 래칫), 여기서는 **실제로 지어진 스펙**을
# 재서 그 스캔이 재는 것과 제품이 내보내는 것이 같은지 붙잡는다.

async def test_a_screen_spec_says_the_same_words_the_catalog_does():
    """스펙의 제목·안내·빈 줄은 카탈로그 값이어야 한다 — 손으로 적으면 영어가 안 된다.

    ⚠ 이 오라클은 "카탈로그에 있나"만 보고 **문구가 예쁜가**는 안 본다. 그래도 값이
    있다: 손으로 적은 판은 카탈로그 판과 **괄호 하나가 달랐고**, 그 한 글자 때문에
    `t()` 가 못 찾아 한국어로 떴다(실측 — p4changes·ncd·prompt-history·claude-resume).
    """
    from pytmuxlib import i18n
    srv, task, sock = await server_only()
    try:
        sess = srv.ensure_default_session(80, 24)
        values = set(i18n._CATALOG["ko"].values())

        plugin = _plugin(srv, "claude-prompt-history")
        sess.active_window.active_pane._ph_history = []
        spec = plugin._open_spec(srv, sess)
        for field in ("title", "note"):
            assert spec[field] in values, (
                "prompt-history 스펙의 %s 가 카탈로그에 없다: %r" % (field, spec[field]))
        # 꼬리줄은 **자리가 있는 글**이다(정본 `ph.popup_sub` 의 `{n}` · pytmux-616) — 그
        # 포맷이 카탈로그 값이고 재료째 실려야 영어 클라가 제 말로 짓는다.
        assert spec["i18n"]["hint"]["fmt"] in values, spec["i18n"]

        plugin = _plugin(srv, "claude-resume")
        spec = await plugin._open_spec({})
        # `note` 는 세션이 있으면 빈 문자열이다 — 빈 것은 글이 아니라 "할 말 없음"이라
        # 카탈로그를 안 거친다(빈 줄까지 번역 대상으로 세면 오라클이 거짓말을 한다).
        # 빈 note 의 문구는 위 prompt-history 가 덮는다(거기서는 비게 만들 수 있다).
        for field in ("title", "hint", "note"):
            assert not spec[field] or spec[field] in values, (
                "claude-resume 스펙의 %s 가 카탈로그에 없다: %r" % (field, spec[field]))
    finally:
        await teardown(srv, task, sock)


# (`mdir` 의 «모든 칸이 카탈로그를 거친다» · «실패 사유가 번역되는 글로 온다» 시험 둘은 pytmux-1057 에서
#  그 기능과 함께 걷었다.)


async def test_a_composed_title_carries_the_ingredients_not_just_the_words():
    """자리가 있는 제목은 **재료**(`i18n`)도 실어야 한다 — 원문이 키가 못 되기 때문.

    `ncd` 의 제목은 `디렉터리 — {path}` 다. 글만 보내면 영어 클라가 그 문자열을 표에서
    못 찾아 한국어가 그대로 뜬다. 그래서 `fmt`+`args` 를 같이 싣고 클라가 `tf` 로
    자기 로케일에서 다시 짓는다(`i18n_say`).
    """
    import os
    srv, task, sock = await server_only()
    try:
        sess = srv.ensure_default_session(80, 24)
        plugin = _plugin(srv, "ncd")
        path = os.path.abspath(os.sep)
        spec = plugin._open_tree({"path": path, "cwd": path})
        assert spec["i18n"]["title"]["fmt"] == "디렉터리 — {path}", spec["i18n"]
        assert spec["i18n"]["title"]["args"] == {"path": path}, spec["i18n"]
        # 글도 그대로 온다 — 재료를 모르는 클라는 종전과 똑같은 것을 본다.
        assert spec["title"].endswith(path), spec["title"]
    finally:
        await teardown(srv, task, sock)


# ---------------------------------------------------------------------------
# claude-perm-mode(pytmux-2) — 팔레트에 없는 화면이다. **패널 안 footer 를 눌러야**
# 열리고, 그래서 "어느 패널을 눌렀나"가 뜻의 일부다.
# ---------------------------------------------------------------------------

class _ScreenSpy:
    """`plugin_state` 를 가진 클라 — 화면이 판 상태를 여기 적는다(Tier C · P5)."""

    def __init__(self):
        self.sent = []
        self.plugin_state = {}


async def _screen(srv, sess, client, action, msg):
    """화면 명령 하나를 태우고 그 클라에게 간 스펙을 돌려준다."""
    async def fake_send_to(self, c, obj):
        if c is client:
            client.sent.append(obj)
        return True

    from pytmuxlib.servercmd import _CMD_TABLE
    with harness.patched(type(srv), _send_to=fake_send_to):
        await _CMD_TABLE[action][0](srv, client, sess, msg)
    return client.sent[-1] if client.sent else None


async def test_the_permission_screen_lists_what_the_canonical_popup_lists():
    """정본 `PermModeScreen` 과 **같은 표**에서 나와야 한다 — 두 벌이면 한쪽만 모드를
    하나 더 갖거나 위험 모드를 덜 숨긴다."""
    import importlib
    plugin = importlib.import_module("pytmuxlib.claude")

    srv, task, sock = await server_only()
    try:
        sess = srv.ensure_default_session(80, 24)
        p = sess.active_window.active_pane
        p._perm_mode = "plan"
        c = _ScreenSpy()
        spec = await _screen(srv, sess, c, "plugin_open",
                             {"name": "claude-perm-mode", "args": [p.id]})
        assert spec and spec["t"] == "plugin_screen", spec
        assert spec["id"] == "claude-perm-mode" and spec["kind"] == "list", spec
        keys = [r["key"] for r in spec["rows"]]
        assert keys == [k for k, _ in plugin.perm_modes("plan", False)], keys
        # 위험 모드는 가용할 때만 — 안 그러면 도달 못 하는 모드를 고르게 된다.
        assert "bypass" not in keys, keys
        # 지금 모드에 표가 붙는다(어디에 있는지 모른 채 고르면 안 된다).
        marked = [r["key"] for r in spec["rows"] if r["cols"]]
        assert marked == ["plan"], spec["rows"]

        p._bypass_seen = True
        spec2 = await _screen(srv, sess, c, "plugin_open",
                              {"name": "claude-perm-mode", "args": [p.id]})
        assert "bypass" == spec2["rows"][-1]["key"], spec2["rows"]
    finally:
        await teardown(srv, task, sock)


async def test_the_permission_screen_changes_the_pane_that_was_clicked():
    """★ 비활성 Claude 패널의 footer 를 눌렀는데 **활성 패널**의 모드가 바뀌면 안 된다.

    화면 안 동작(`plugin_action`) 프레임에는 패널 칸이 없다(계약이 id·do·row·input
    넷이다). 그래서 연 패널을 판 상태에 적어 두는데, 그 적기를 빠뜨리면 증상은 조용하다
    — 팝업은 제대로 뜨고 고르기도 되며 **엉뚱한 패널**이 바뀔 뿐이다."""
    srv, task, sock = await server_only()
    try:
        sess = srv.ensure_default_session(80, 24)
        win = sess.active_window
        srv.split_pane(sess, "h")
        panes = win.panes()
        assert len(panes) == 2, panes
        clicked = next(p for p in panes if p is not win.active_pane)

        c = _ScreenSpy()
        await _screen(srv, sess, c, "plugin_open",
                      {"name": "claude-perm-mode", "args": [clicked.id]})
        got = []
        with harness.patched(type(srv), set_claude_perm_mode=(
                lambda self, s, target, pane_id=None: got.append((target, pane_id)))):
            closed = await _screen(srv, sess, c, "plugin_action",
                                   {"id": "claude-perm-mode", "do": "apply",
                                    "row": 0, "input": "accept"})
        assert got == [("accept", clicked.id)], (got, clicked.id,
                                                 win.active_pane.id)
        # 고르면 닫는다 — 모드는 바로 안 바뀌므로(서버가 idle 을 기다려 순환 주입한다)
        # 판을 열어 둔 채 다시 그리면 "안 먹었다"로 보인다.
        assert closed["t"] == "plugin_screen_close", closed
    finally:
        await teardown(srv, task, sock)


async def test_the_permission_labels_travel_as_keys_not_as_korean():
    """이 줄들은 이제 소켓을 건넌다 — 한국어 원문을 키로 쓰면 로케일 그물
    (`gen_server_strings.py` 가 네임스페이스로 고른다)에 안 걸려 **영어 사용자에게
    한국어로** 뜬다. 종전 자리(`screens.py` 클래스 속성)가 딱 그 모양이었다."""
    import importlib
    plugin = importlib.import_module("pytmuxlib.claude")
    from pytmuxlib import i18n

    for _key, label in plugin.PERM_MODES + [plugin.PERM_BYPASS]:
        assert label.startswith("pscreen."), label
        assert i18n._CATALOG["en"].get(label), f"{label} 에 영어 짝이 없다"
        assert i18n._CATALOG["ko"].get(label), f"{label} 에 한국어 원문이 없다"


async def test_a_pane_id_that_arrived_as_text_still_names_that_pane():
    """★ 와이어의 패널 id 는 **문자열**이다 — 그걸 안 고치면 조용히 활성 패널이 된다.

    GUI 는 자리를 누를 때 `args: ["7"]` 로 보낸다(`pane.to_string()`). 그런데
    `Window.pane_by_id` 는 `p.id == pid` 로 비교하므로 `3 == "3"` 이 거짓이고, 부르는
    쪽은 죄다 `... or win.active_pane` 으로 우아하게 내려간다 — 그래서 비활성 Claude
    패널의 footer 를 눌러도 **활성 패널**이 바뀌었다. id 를 실어 보낸 이유가 통째로
    사라지는데 증상은 조용하다(팝업은 제대로 뜬다).

    위 오라클이 이걸 못 잡은 이유도 적어 둔다: 그 테스트는 `args: [p.id]` 로 **int** 를
    넘긴다. 정본이 부르는 모양이지 GUI 가 보내는 모양이 아니었다."""
    srv, task, sock = await server_only()
    try:
        sess = srv.ensure_default_session(80, 24)
        win = sess.active_window
        srv.split_pane(sess, "h")
        clicked = next(p for p in win.panes() if p is not win.active_pane)

        c = _ScreenSpy()
        await _screen(srv, sess, c, "plugin_open",
                      {"name": "claude-perm-mode", "args": [str(clicked.id)]})
        got = []
        with harness.patched(type(srv), set_claude_perm_mode=(
                lambda self, s, target, pane_id=None: got.append((target, pane_id)))):
            await _screen(srv, sess, c, "plugin_action",
                          {"id": "claude-perm-mode", "do": "apply",
                           "row": 0, "input": "accept"})
        assert got == [("accept", clicked.id)], (got, clicked.id,
                                                 win.active_pane.id)
    finally:
        await teardown(srv, task, sock)


# ---------------------------------------------------------------------------
# claude-remote-control(pytmux-2 잔여) — 이것도 팔레트에 없다. 정본에서 그 자리는
# 곧바로 토글이 아니라 **판을 먼저 열고** `[r]` 로 토글한다.
# ---------------------------------------------------------------------------

async def test_the_remote_control_screen_says_what_the_canonical_popup_says():
    """글이 두 벌이 되면 두 클라의 설명이 갈린다 — 같은 카탈로그 키에서 와야 한다."""
    from pytmuxlib import i18n

    srv, task, sock = await server_only()
    try:
        sess = srv.ensure_default_session(80, 24)
        p = sess.active_window.active_pane
        c = _ScreenSpy()
        spec = await _screen(srv, sess, c, "plugin_open",
                             {"name": "claude-remote-control", "args": [str(p.id)]})
        assert spec and spec["t"] == "plugin_screen", spec
        assert spec["id"] == "claude-remote-control", spec
        assert spec["kind"] == "text", spec
        assert spec["title"] == i18n.t("ccmsg.rc_title"), spec
        assert spec["text"] == i18n.t("ccmsg.rc_body"), spec
        # ★ `[r]` 이 **실제로 실린다** — 안 실으면 정본에는 있는 손이 GUI 에만 없고,
        #   그건 "판은 뜨는데 아무것도 못 한다"가 된다(본문은 [r] 을 쓰라고 적는다).
        assert spec["keys"] == {"r": "toggle"}, spec
        assert "[r]" in spec["text"], spec["text"]
    finally:
        await teardown(srv, task, sock)


async def test_the_remote_control_toggle_types_rc_into_the_pane_that_was_clicked():
    """`[r]` → 그 패널에 `/rc` 주입 + 닫기(정본 `InfoScreen` 의 hide_key 와 같은 손).

    ★ 여기도 **누른 그 패널**이다. 권한모드가 먼저 밟은 자리라 같은 자를 댄다 —
    화면 안 동작 프레임에는 패널 칸이 없으니 여는 쪽이 판 상태에 적어야 한다."""
    srv, task, sock = await server_only()
    try:
        sess = srv.ensure_default_session(80, 24)
        win = sess.active_window
        srv.split_pane(sess, "h")
        clicked = next(p for p in win.panes() if p is not win.active_pane)

        c = _ScreenSpy()
        await _screen(srv, sess, c, "plugin_open",
                      {"name": "claude-remote-control", "args": [str(clicked.id)]})
        got = []
        with harness.patched(type(srv), _pc_inject=(
                lambda self, pane, text: got.append((pane.id, text)))):
            closed = await _screen(srv, sess, c, "plugin_action",
                                   {"id": "claude-remote-control", "do": "toggle",
                                    "row": 0, "input": None})
        assert got == [(clicked.id, "/rc")], (got, clicked.id, win.active_pane.id)
        assert closed["t"] == "plugin_screen_close", closed
        assert closed["id"] == "claude-remote-control", closed
    finally:
        await teardown(srv, task, sock)


async def test_an_executor_screen_does_not_hold_the_receive_loop_and_queues_the_next_request():
    """pytmux-1068 — 기능 화면이 executor 로 나간 회신(p4changes 목록 · ncd 트리)을 돌려줘도
    **핸들러는 그것을 기다리지 않고 돌아온다**(그 클라의 수신 루프가 다음 프레임을 읽는다).

    대신 그 일이 끝나기 전에 온 **다음 화면 요청은 그 뒤로 줄을 선다** — ncd 의 펴기·접기는
    executor 스레드에서 그 클라의 보관함을 고치므로 둘이 겹쳐 돌면 안 된다. 그리고 기다리는 사이
    Esc(close)가 오면 늦게 도착한 판은 버리고 닫힘만 보낸다."""
    import asyncio
    from pytmuxlib import featurecalls_screens
    from pytmuxlib.servercmd import _CMD_TABLE
    srv, task, sock = await server_only()
    try:
        sess = srv.ensure_default_session(80, 24)
        loop = asyncio.get_running_loop()
        calls, gates = [], []

        def fake_screen(server, s, req):
            calls.append(req["do"])
            if req["do"] == "close":
                return {"t": "plugin_screen_close", "id": "q1068"}
            fut = loop.create_future()
            gates.append(fut)
            return fut

        spy = _Spy()

        async def fake_send_to(self, client, obj):
            if client is spy:
                spy.sent.append(obj)
            return True

        async def until(cond):
            await harness.wait_for(cond, timeout=2.0, step=0.01)
            return cond()

        open_, act = _CMD_TABLE["plugin_open"][0], _CMD_TABLE["plugin_action"][0]
        with harness.patched(featurecalls_screens, plugin_screen=fake_screen), \
                harness.patched(type(srv), _send_to=fake_send_to):
            # ⓐ 회신을 기다리지 않고 돌아온다
            await asyncio.wait_for(open_(srv, spy, sess, {"name": "q1068", "args": []}), 1.0)
            assert calls == ["open"] and spy.sent == [], (calls, spy.sent)
            # ⓑ 앞 일이 끝나기 전의 다음 요청은 기능에 아직 안 닿는다
            await asyncio.wait_for(act(srv, spy, sess, {"id": "q1068", "do": "expand"}), 1.0)
            # 부정 단언: 겹쳐 돌면 곧장 드러난다(그때는 일찍 돌아온다) — 짧게만 지켜본다.
            await harness.wait_for(lambda: calls != ["open"], timeout=0.2, step=0.01)
            assert calls == ["open"], f"앞 executor 일과 겹쳐 돌았다: {calls}"
            gates[0].set_result({"t": "plugin_screen", "id": "q1068", "rows": ["one"]})
            assert await until(lambda: calls == ["open", "expand"]), calls
            assert await until(lambda: len(spy.sent) == 1), spy.sent
            assert spy.sent[0]["rows"] == ["one"], spy.sent
            # ⓒ 기다리는 사이 Esc 가 오면 늦은 판은 버린다
            await asyncio.wait_for(act(srv, spy, sess, {"id": "q1068", "do": "close"}), 1.0)
            gates[1].set_result({"t": "plugin_screen", "id": "q1068", "rows": ["two"]})
            assert await until(lambda: calls == ["open", "expand", "close"]), calls
            assert await until(lambda: len(spy.sent) == 2), spy.sent
            assert [m["t"] for m in spy.sent] == ["plugin_screen", "plugin_screen_close"], spy.sent
    finally:
        await teardown(srv, task, sock)
