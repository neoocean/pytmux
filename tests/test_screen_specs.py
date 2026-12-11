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


# ── P6 — `mdir`: 되돌릴 수 없는 조작이 있는 첫 시민 ──────────────────────────────

def _mdir():
    from pytmuxlib import mdir as FEATURE
    return FEATURE


def _tree(tmp):
    """표본 디렉터리 — 하위 하나 + 파일 둘 + 숨김 하나."""
    import os
    os.makedirs(os.path.join(tmp, "sub"), exist_ok=True)
    for name, body in (("a.txt", "가나다"), ("b.txt", "bbb"), (".hidden", "x")):
        with open(os.path.join(tmp, name), "w", encoding="utf-8") as f:
            f.write(body)
    return tmp


async def test_mdir_lists_a_directory_as_a_panel_the_client_can_draw(tmp_path=None):
    """다열 판 스펙의 모양이 계약이다 — 줄의 `key` 가 **절대경로**(그 줄의 뜻)라야 다음
    액션이 자리가 아니라 그 항목을 가리킨다."""
    import os
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        _tree(tmp)
        mine = {"path": tmp, "tags": []}
        spec = _mdir()._spec(mine, 0, "")
        assert spec["kind"] == "panel" and spec["id"] == "mdir", spec
        labels = [r["label"] for r in spec["rows"]]
        assert labels[0].strip() == "..", labels
        assert spec["rows"][0]["key"] == os.path.dirname(tmp), spec["rows"][0]
        # 디렉터리가 먼저, 그 다음 파일(정본 기본 정렬).
        assert "sub/" in labels[1], labels
        # 숨김은 기본으로 안 보인다.
        assert not any(".hidden" in ln for ln in labels), labels
        # 조작 대상 목록은 `..` 를 안 담는다 — 담기면 부모를 지울 수 있다.
        assert os.path.dirname(tmp) not in mine["items"], mine["items"]
        assert os.path.join(tmp, "a.txt") in mine["items"], mine["items"]
        # 칸 셋(크기·시각·속성 — 정본 정보줄 `크기│날짜│속성` · pytmux-611)이 실린다.
        row = next(r for r in spec["rows"] if r["label"].strip().startswith("a.txt"))
        assert len(row["cols"]) == 3 and row["cols"][0] != "<DIR>", row
        assert row["cols"][2] in ("--", "r-", "-h", "rh"), row
        # 키는 정본 손(Alt+글자·F-키·Space·Insert·Delete)이고 **글자 별칭은 없다** —
        # 정본에서 글자는 빨리찾기다(pytmux-611).
        assert spec["keys"]["enter"] == "into", spec["keys"]
        assert spec["keys"]["alt-d"] == "delete" and spec["keys"]["f4"] == "cd", spec["keys"]
        assert "d" not in spec["keys"] and "p" not in spec["keys"], spec["keys"]
        assert row["find"] == "a.txt" and spec["rows"][0]["find"] == "", row


async def test_mdir_panel_carries_the_column_count_and_the_head_and_foot_lines():
    """다열 판이 스펙으로 나르는 것 셋(pytmux-126 · 설계 §4.3 `panel`).

    ⛔ **셋을 한 칸에 겹치지 않는다.** `note` 는 «실패했거나 비었다»라 평상시엔 비고
    `foot` 은 평상시에 늘 있는 자료다 — 겹쳐 놓으면 실패한 순간 집계가 사라진다.

    ⚠ 열 수는 **제안**이라 `0`(자동)이 기본이고, 정본 `Alt+1~6` 이 그것을 못박는다.
    그 손이 스펙을 못 타면 같은 키가 클라마다 다른 일을 한다."""
    import os
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        _tree(tmp)
        p = _mdir()
        mine = {"path": tmp, "tags": []}
        spec = p._spec(mine, 0, "")
        # ⑴ 기본은 «자동»이다 — 여기서 수를 못박으면 좁은 창에서 이름이 안 보인다.
        assert spec["columns"] == 0, spec["columns"]
        # ⑵ 꼬리줄 = 집계. 셈은 정본 화면과 **같은 함수**라(`listing.counts`) 서식까지 같다.
        assert " File  " in spec["foot"] and " Dir  " in spec["foot"], spec["foot"]
        assert spec["foot"].endswith("N"), ("정렬 표시가 없다: %r" % spec["foot"])
        # ⑶ 평상시 `note` 는 비어 있다 — 빈 목록·실패와 섞이면 안 된다.
        assert spec["note"] == "", spec["note"]
        # 머리줄 = 볼륨. 못 재는 자리면 **빈 줄**이고, 그때 클라는 안 그린다.
        assert spec["head"] == "" or spec["head"].startswith("Free "), spec["head"]

        # 태그를 찍으면 꼬리줄이 그 사실을 말한다 — 손만 있고 눈이 없으면 안 된다.
        a = os.path.join(tmp, "a.txt")
        assert "Sel " in p._tag(mine, a, 2)["foot"], "태그가 집계줄에 안 보인다"

        # 정본 `Alt+3` 이 열을 못박고 `Alt+0` 이 자동으로 되돌린다.
        assert spec["keys"]["alt-3"] == "cols-3", spec["keys"]
        assert spec["keys"]["alt-0"] == "cols-0", spec["keys"]
        assert p._spec({**mine, "cols": 3}, 0, "")["columns"] == 3
        assert p._spec({**mine, "cols": 0}, 0, "")["columns"] == 0

        # 마스크가 걸리면 **제목이** 말한다 — 안 그러면 "파일이 절반 사라졌다"로 보인다.
        masked = p._spec({**mine, "mask": ["*.txt"]}, 0, "")
        assert "[*.txt]" in masked["title"], masked["title"]
        assert "mask" in masked["i18n"]["title"]["args"], masked["i18n"]["title"]


async def test_mdir_hidden_toggle_and_tagging_live_in_this_clients_state():
    """숨김 토글·태그는 **그 클라의 것**이고, 태그는 그 디렉터리를 벗어나면 사라진다.

    태그가 따라다니면 화면에 안 보이는 것이 지워진다 — 삭제가 있는 화면에서 그건
    사고다."""
    import os
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        _tree(tmp)
        p = _mdir()
        mine = {"path": tmp, "tags": []}
        p._spec(mine, 0, "")
        a = os.path.join(tmp, "a.txt")
        spec = p._tag(mine, a, 2)
        assert mine["tags"] == [a], mine
        assert any(r["label"].startswith("✓") for r in spec["rows"]), spec["rows"]
        # 커서는 한 줄 내려간다(연달아 찍는 것이 이 키의 쓰임이다).
        assert spec["selected"] == 3, spec["selected"]
        # 숨김 토글은 왕복 없이 목록을 늘린다.
        mine["hidden"] = True
        spec = p._spec(mine, 0, "")
        assert any(".hidden" in r["label"] for r in spec["rows"]), spec["rows"]
        # 하위로 들어가면 그 디렉터리의 태그만 남는다 → 여기서는 전부 사라진다.
        p._into(mine, os.path.join(tmp, "sub"), 0)
        assert mine["tags"] == [], mine


async def test_mdir_delete_asks_before_it_does_anything_and_says_what_disappears():
    """되돌릴 수 없는 것 앞의 규칙 — **묻는 단계에서는 아무것도 안 한다**, 그리고
    무엇이 사라지는지를 물음이 들고 간다(클라는 스펙의 `title`·`note` 를 그린다)."""
    import os
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        _tree(tmp)
        p = _mdir()
        mine = {"path": tmp, "tags": []}
        p._spec(mine, 0, "")
        a = os.path.join(tmp, "a.txt")
        ask = p._begin(mine, "delete", a, 2)
        assert ask["kind"] == "confirm", ask
        assert "되돌릴 수 없" in ask["title"], ask
        assert "a.txt" in ask["note"], "무엇이 지워지는지 안 보인다: %r" % (ask,)
        assert ask["keys"] == {"enter": "apply"}, ask
        assert os.path.exists(a), "묻기만 했는데 벌써 지웠다"
        # 답이 오면 그때 지운다.
        spec = p._apply(mine, "y", 2)
        assert not os.path.exists(a), "답했는데 안 지워졌다"
        assert "삭제 1건" in spec["note"], spec["note"]
        assert spec["kind"] == "panel", spec


async def test_mdir_copy_asks_where_and_the_two_step_overwrite_protocol_survives():
    """복사는 목적지를 되묻고, 겹치면 **아무것도 안 한 채** 덮어쓸지 다시 묻는다.

    절반만 수행하고 묻는 것보다 결정론적이다(정본 서버의 2단계 프로토콜 그대로)."""
    import os
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        src, dst = os.path.join(tmp, "src"), os.path.join(tmp, "dst")
        os.makedirs(src)
        os.makedirs(dst)
        for d in (src, dst):
            with open(os.path.join(d, "same.txt"), "w") as f:
                f.write("old" if d is dst else "new")
        p = _mdir()
        mine = {"path": src, "tags": []}
        p._spec(mine, 0, "")
        ask = p._begin(mine, "copy", os.path.join(src, "same.txt"), 1)
        assert ask["kind"] == "prompt" and "복사" in ask["title"], ask
        # 답 = 목적지. 겹치니 **수행 없이** 되묻는다 — 정본과 같은 셋(모두 덮어쓰기 /
        # 건너뛰기 / 취소)이고 기본은 '취소'다(pytmux-611 · 정본 `apply_result`).
        again = p._apply(mine, dst, 1)
        assert again["id"] == "mdir-ow" and again["kind"] == "list", again
        assert [r["key"] for r in again["rows"]] == ["all", "skip", "cancel"], again
        assert again["selected"] == 2 and again["keys"] == {"enter": "ow"}, again
        assert "same.txt" in again["note"], again
        with open(os.path.join(dst, "same.txt")) as f:
            assert f.read() == "old", "되묻기 전에 이미 덮어썼다"
        # '모두 덮어쓰기' 면 그때 덮어쓰고, 물음 판을 닫고 mdir 판을 낸다.
        closing, spec = p._overwrite(mine, "all", 1)
        assert closing == {"t": "plugin_screen_close", "id": "mdir-ow"}, closing
        with open(os.path.join(dst, "same.txt")) as f:
            assert f.read() == "new", spec
        assert "복사 1건" in spec["note"], spec["note"]


async def test_mdir_skip_copies_only_what_does_not_collide():
    """덮어쓰기 물음의 **건너뛰기**는 겹치는 것만 거르고 나머지는 복사한다(pytmux-611).

    종전 GUI 판에는 이 갈래가 없었다(예/아니오 둘뿐 — 「터미널 클라에서 하라」는 빚)."""
    import os
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        src, dst = os.path.join(tmp, "src"), os.path.join(tmp, "dst")
        os.makedirs(src)
        os.makedirs(dst)
        for name, body in (("same.txt", "new"), ("fresh.txt", "fresh")):
            with open(os.path.join(src, name), "w") as f:
                f.write(body)
        with open(os.path.join(dst, "same.txt"), "w") as f:
            f.write("old")
        p = _mdir()
        mine = {"path": src, "tags": []}
        p._spec(mine, 0, "")
        mine["tags"] = [os.path.join(src, "same.txt"), os.path.join(src, "fresh.txt")]
        p._begin(mine, "copy", "", 0)
        assert p._apply(mine, dst, 0)["id"] == "mdir-ow"
        _closing, spec = p._overwrite(mine, "skip", 0)
        with open(os.path.join(dst, "same.txt")) as f:
            assert f.read() == "old", "건너뛰기인데 덮어썼다"
        with open(os.path.join(dst, "fresh.txt")) as f:
            assert f.read() == "fresh", "건너뛰기가 겹치지 않는 것까지 걸렀다"
        # 취소는 아무것도 안 한다.
        p._begin(mine, "copy", "", 0)
        mine["tags"] = [os.path.join(src, "same.txt")]
        p._begin(mine, "copy", "", 0)
        assert p._apply(mine, dst, 0)["id"] == "mdir-ow"
        closing, _spec = p._overwrite(mine, "cancel", 0)
        assert closing["id"] == "mdir-ow"
        with open(os.path.join(dst, "same.txt")) as f:
            assert f.read() == "old"


async def test_mdir_delete_of_a_directory_warns_that_the_subtree_goes_too():
    """디렉터리가 섞인 삭제 물음은 **하위까지 지워진다**고 말한다(정본 `_DEL_WARN` · 611)."""
    import os
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        _tree(tmp)
        p = _mdir()
        mine = {"path": tmp, "tags": []}
        p._spec(mine, 0, "")
        ask = p._begin(mine, "delete", os.path.join(tmp, "sub"), 1)
        assert ask["kind"] == "confirm", ask
        assert "하위까지 영구 삭제" in ask["title"], ask["title"]
        assert ask["i18n"]["title"]["args"] == {"n": "1", "d": "1"}, ask["i18n"]
        # 파일 하나면 경고가 없다(대조군).
        ask = p._begin(mine, "delete", os.path.join(tmp, "a.txt"), 2)
        assert "하위까지" not in ask["title"], ask["title"]


async def test_mdir_enter_on_an_archive_opens_the_read_only_archive_view():
    """압축 파일 `Enter` 는 **안 보기 판**을 연다(정본 `_open_file` → `apply_arc` · 611).

    안에서 디렉터리로 들어가고, 최상위 `..` 는 그 판만 닫고 mdir 판을 압축 파일 줄에
    커서를 둔 채로 다시 낸다(정본 `_exit_arc`). 조작 키는 「읽기전용」을 말한다."""
    import os
    import tempfile
    import zipfile
    with tempfile.TemporaryDirectory() as tmp:
        arc = os.path.join(tmp, "box.zip")
        with zipfile.ZipFile(arc, "w") as z:
            z.writestr("docs/readme.txt", "hi")
            z.writestr("top.txt", "x")
        p = _mdir()
        mine = {"path": tmp, "tags": []}
        p._spec(mine, 0, "")
        spec = p._into(mine, arc, 1)
        assert spec["id"] == "mdir-arc" and spec["kind"] == "panel", spec
        keys = [r["key"] for r in spec["rows"]]
        assert keys == ["..", "d:docs", "f:top.txt"], keys
        req = {"id": "mdir-arc", "state": {"mdir": mine}}
        inner = p.plugin_screen(None, None, dict(req, do="arc-into", input="d:docs", row=1))
        assert [r["key"] for r in inner["rows"]] == ["..", "f:readme.txt"], inner["rows"]
        ro = p.plugin_screen(None, None, dict(req, do="ro", row=1))
        assert ro["note"] == "압축 보기: 읽기전용", ro
        up = p.plugin_screen(None, None, dict(req, do="arc-up", row=0))
        assert up["rows"][up["selected"]]["key"] == "d:docs", up
        out = await p.plugin_screen(None, None, dict(req, do="arc-up", row=0))
        closing, panel = out
        assert closing == {"t": "plugin_screen_close", "id": "mdir-arc"}, closing
        assert panel["id"] == "mdir" and panel["rows"][panel["selected"]]["key"] == arc


async def test_a_closed_screen_reaches_the_other_plugins_through_a_hook():
    """☠ 검수 2026-09-05 S-8 — **코어는 플러그인을 모른다.**

    ncd→mdir 연동(pytmux-207)은 `servercmd` 안에서 `p.name == "mdir"` 로 플러그인을
    찾아 그 **사설** `_spec` 을 불렀다. delete-to-disable 의 계약은 「코어는 플러그인을
    직접 import 하지도 이름으로 부르지도 않는다」였고, 사설 메서드 호출은 그 계약 밖이다 —
    mdir 은 그 이름도 그 내부도 못 바꾼다. (delete-to-disable 은 끝났지만 «코어는 기능
    이름을 글자로 안 가른다»는 남는다 — 담당은 `featurecalls_screens` 표가 쥔다 · pytmux-810 S11.)

    잰다: ⓐ 코어 소스에 플러그인 이름이 없다 ⓑ 코어가 **훅을 부르는 자리**가 있다
    (호출부 오라클 — 훅만 재면 그 줄을 지워도 통과한다) ⓒ mdir 이 그 훅으로 같은
    일을 한다."""
    import ast
    import inspect as _inspect
    import os
    import tempfile

    from pytmuxlib import servercmd

    src = _inspect.getsource(servercmd)
    for banned in ('"mdir"', "'mdir'", '"ncd"', "'ncd'"):
        assert banned not in src, \
            f"코어가 플러그인 이름 {banned} 를 안다 — delete-to-disable 계약 위반"
    tree = ast.parse(src)
    calls = [n for n in ast.walk(tree)
             if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
             and n.func.attr == "plugin_screen_closed"]
    assert len(calls) == 1, \
        "코어가 «닫혔다»를 흘리는 자리가 하나여야 한다(지우면 연동이 조용히 죽는다)"

    # ⓒ mdir 쪽 — ncd 가 남긴 경로로 옮겨간 판을 낸다.
    p = _mdir()
    with tempfile.TemporaryDirectory() as tmp:
        os.mkdir(os.path.join(tmp, "sub"))
        req = {"state": {"mdir": {"path": os.sep, "tags": [], "items": []}}}
        closed = {"t": "plugin_screen_close", "id": "ncd", "input": tmp}
        spec = await p.plugin_screen_closed(None, None, req, closed)
        assert spec["kind"] == "panel" and spec["id"] == "mdir", spec
        assert req["state"]["mdir"]["path"] == tmp, "상태가 안 옮겨갔다"
        assert any(r.get("tag") == "dir" and "sub" in r.get("label", "")
                   for r in spec["rows"]), spec["rows"][:3]
        # 남의 화면이 닫힌 것에는 안 반응한다.
        assert p.plugin_screen_closed(
            None, None, req, dict(closed, id="p4changes")) is None
        # 내 판이 안 열려 있으면 안 튀어나온다(delete-to-disable 의 다른 쪽).
        assert p.plugin_screen_closed(
            None, None, {"state": {}}, closed) is None


async def test_mdir_cd_writes_to_the_pane_and_closes_the_screen():
    """`p` 는 정본 F4 와 **같은 결과**다 — 패널에 cd 를 치고 판을 닫는다.
    셸 방언은 **이 서버의** OS 가 정한다(원격이면 원격 셸의 방언이라야 한다)."""
    import tempfile
    srv, task, sock = await server_only()
    try:
        sess = srv.ensure_default_session(80, 24)
        p = _mdir()
        with tempfile.TemporaryDirectory() as tmp:
            pane = sess.active_window.active_pane
            with _pty_capture(pane) as wrote:
                resp = p.plugin_screen(srv, sess, {
                    "id": "mdir", "do": "cd", "row": 0, "input": "",
                    "state": {"mdir": {"path": tmp, "tags": [], "items": []}},
                })
            assert resp == {"t": "plugin_screen_close", "id": "mdir"}, resp
            assert wrote and tmp.encode() in wrote[0], wrote
            assert wrote[0].endswith(b"\n"), "Enter 없이 보내면 셸이 실행하지 않는다"
    finally:
        await teardown(srv, task, sock)


async def test_mdir_only_operates_on_what_the_current_listing_holds():
    """클라가 되돌려준 경로는 **지금 목록에 있는 것**이라야 한다.

    옛 목록의 줄(또는 지어낸 경로)이 그대로 삭제 대상이 되면, 화면에 없던 것이
    사라진다. 목록을 만들 때 담아 둔 `items` 가 그 관문이다."""
    import os
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        _tree(tmp)
        p = _mdir()
        mine = {"path": tmp, "tags": []}
        p._spec(mine, 0, "")
        outsider = os.path.join(tmp, "..", "somewhere-else")
        assert p._targets(mine, outsider) == [], "목록 밖 경로가 대상이 됐다"
        # `..` 줄도 대상이 아니다(정본 동형).
        assert p._targets(mine, os.path.dirname(tmp)) == []
        spec = p._begin(mine, "delete", outsider, 0)
        # 대상이 없으면 묻지 않는다 — 빈 확인 화면은 "누르면 뭔가 지워진다"로 읽힌다.
        assert not isinstance(spec, dict) or spec.get("kind") != "confirm", spec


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


def test_ncd_into_includes_the_chosen_path_for_mdir_update():
    """`ncd` 의 "into" 응답에 경로가 실린다 — mdir 갱신용(pytmux-207).

    정본과 달리 콜백이 없으므로, ncd 응답에 경로를 담아 돌려준다."""
    import os
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        _tree(tmp)
        sub = os.path.join(tmp, "sub")
        state = {}
        # ncd 의 "into"(Enter) 응답은 경로를 담아 돌려준다
        from pytmuxlib import ncd as ncd_plugin
        resp = ncd_plugin.plugin_screen(None, None, {
            "id": "ncd", "do": "into", "input": sub, "state": state,
        })
        assert resp["t"] == "plugin_screen_close" and resp["id"] == "ncd"
        assert resp.get("input") == sub, f"경로가 없다: {resp}"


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


async def test_mdir_says_everything_through_the_catalog():
    """`mdir` 이 내보내는 **모든 칸**이 카탈로그를 거친다(2026-08-02p).

    다른 스펙과 달리 이 화면은 제목·안내·빈 줄만이 아니라 **줄의 칸**(`<상위>`·
    `<드라이브>`)과 **물음**(삭제·복사)과 **결과 한 줄**까지 서버가 짓는다. 그 자리
    하나가 손으로 적힌 채 남으면 영어 사용자에게 그 줄만 한국어로 뜬다.

    이름(`label`)은 일부러 안 본다 — 파일 이름은 자료라 번역 대상이 아니다."""
    import os
    import tempfile
    from pytmuxlib import i18n
    values = set(i18n._CATALOG["ko"].values())
    with tempfile.TemporaryDirectory() as tmp:
        _tree(tmp)
        p = _mdir()
        mine = {"path": tmp, "tags": []}
        spec = p._spec(mine, 0, "")
        # 제목은 자리가 있어(`{path}`) 지어진 글이 아니라 **포맷**이 카탈로그의 것이다.
        assert spec["i18n"]["title"]["fmt"] in values, spec["i18n"]
        assert spec["hint"] in values, (
            "mdir 스펙의 hint 가 카탈로그에 없다: %r" % (spec["hint"],))
        # `..` 와 드라이브 줄의 칸도 카탈로그 값이다(크기·시각은 자료라 제외).
        assert spec["rows"][0]["cols"] == [i18n.t("mdir.parent")], spec["rows"][0]
        # 빈 디렉터리·물음·결과 — 서버가 짓는 나머지 자리.
        empty = p._spec({"path": os.path.join(tmp, "sub"), "tags": []}, 0, "")
        assert empty["note"] in values, empty["note"]
        ask = p._begin(mine, "delete", os.path.join(tmp, "a.txt"), 1)
        assert ask["i18n"]["title"]["fmt"] in values, ask["i18n"]
        assert p._begin(mine, "mkdir", "", 0)["title"] in values, "mkdir 물음"
        # ⚠ **머리·꼬리줄은 일부러 카탈로그 밖이다**(pytmux-126). `Free`·`File`·`Dir`·
        #   `Byte`·`free` 는 Mdir III 원조의 서식이고 색과 같은 부류다 — 정본도 로케일과
        #   무관하게 이 글자를 쓴다. 여기서 `i18n.t` 를 부르면 **서버 로케일이 스펙에
        #   실려** 영어 클라로 샌다(그 자리가 이 시험이 지키는 것의 반대편이다).
        assert not spec["head"] or spec["head"].startswith("Free "), spec["head"]
        assert "File" in spec["foot"] and spec["foot"] not in values, spec["foot"]


async def test_mdir_tells_why_it_failed_in_words_the_client_can_translate():
    """왜 안 됐는지는 **그 줄의 칸**으로 간다 — 결과 한 줄은 수만 말한다.

    종전에는 `실패 2건 — a(이미 있습니다)` 처럼 사유를 결과 줄에 이어 붙였다. 그러면
    번역이 안 된다: 사유를 인자로 넘기면 영어 클라가 자기 포맷에 한국어 조각을 끼우고
    (`i18n.phrase` 의 그 함정), 판을 조작×사유로 만들면 쉰 개가 된다. 사유가 **그 자체로
    카탈로그의 한 줄**이면 클라가 `t()` 로 읽는다(`PluginRow::say_cols`).
    """
    import os
    import tempfile
    from pytmuxlib import i18n
    values = set(i18n._CATALOG["ko"].values())
    with tempfile.TemporaryDirectory() as tmp:
        _tree(tmp)
        p = _mdir()
        mine = {"path": tmp, "tags": []}
        p._spec(mine, 0, "")
        # 둘을 `sub` 로 옮긴다 — 파일은 되고 `sub` 자신은 **자기 안으로**라 안 된다.
        # 일괄 작업이 절반만 성공하는 것이 정상이고(서버가 개별 실패를 모아 계속한다)
        # 바로 그때 "무엇이 왜 안 됐나"가 필요하다.
        sub = os.path.join(tmp, "sub")
        mine["tags"] = [os.path.join(tmp, "a.txt"), sub]
        p._begin(mine, "move", "", 1)
        spec = p._apply(mine, sub, 1)
        row = next(r for r in spec["rows"] if r["label"].strip().startswith("sub"))
        assert "✗" in row["cols"], "안 된 줄에 표식이 없다: %r" % (row,)
        why = [c for c in row["cols"] if c in values]
        assert why, "사유가 카탈로그를 안 거쳤다(영어 클라엔 한국어로 뜬다): %r" % (row,)
        # 표식과 사유는 **다른 칸**이다 — 이어 붙이면 그 칸은 카탈로그의 글이 아니다.
        assert not any(c.startswith("✗ ") and len(c) > 2 for c in row["cols"]), row
        # 결과 한 줄은 수만 말하고, 재료를 싣는다.
        assert spec["i18n"]["note"]["fmt"] in values, spec["i18n"]
        assert "f" in spec["i18n"]["note"]["args"], spec["i18n"]["note"]
        # 사유는 한 번만 보인다 — 다음 화면에는 안 남는다.
        assert "✗" not in str(p._spec(mine, 0, "")["rows"]), "표식이 눌러앉았다"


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
