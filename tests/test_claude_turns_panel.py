"""턴 목록 판 — 서버 스펙(pytmux-705 · 설계 `pytmux/claude-turns-transcript-panel-design-2026-12-01` §4).

지키는 것:
1. 목록 판 스펙 모양 — 줄 = 턴, 처음 커서 = 마지막 턴, `enter → detail`.
2. 명령 · 알림 줄은 앞머리로 갈린다(사용자 결정 Q3).
3. Enter → 상세 글 판(프롬프트 · 답 · 도구), 그 판을 닫으면 **고른 자리 그대로** 목록으로.
4. Claude 패널이 아니거나 기록을 못 찾으면 판이 그 까닭을 말한다(조용히 비지 않는다).
5. 열기 경로 — 명령(`turns`)과 바 클릭(`pane=<id>`)이 플러그인 훅으로 닿는다.
6. 이어 읽기 — 판을 다시 열면 새로 붙은 턴이 보인다.
"""
import importlib
import json
import os
import tempfile

import harness  # noqa: F401 (경로 설정)

panel = importlib.import_module("pytmuxlib.plugins.claude-code.turnspanel")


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


class _Server:
    def __init__(self, paths):
        self._paths = paths

    def _xc_resolve_path(self, pane):
        return self._paths.get(pane.id)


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
        spec = panel.open_spec(srv, sess, (), state={})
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
        panel.open_spec(srv, sess, (), state=state)
        detail = panel.action(srv, sess, {"id": "claude-turns", "do": "detail", "row": 0,
                                          "input": "1:0"}, state)
        assert detail["id"] == "claude-turn-detail" and detail["kind"] == "text"
        body = detail["text"]
        assert body.startswith("첫 질문") and "첫 답" in body and "ls -la" in body, body
        assert "[running] Bash" in body
        back = panel.action(srv, sess, {"id": "claude-turn-detail", "do": "close",
                                        "row": 0, "input": None}, state)
        assert back["id"] == "claude-turns" and back["selected"] == 0      # 계약 ③
        closed = panel.action(srv, sess, {"id": "claude-turns", "do": "close",
                                          "row": 0, "input": "1:0"}, state)
        assert closed == {"t": "plugin_screen_close", "id": "claude-turns"}
    finally:
        os.unlink(path)


async def test_the_panel_says_why_it_is_empty():
    """계약 ④: Claude 아닌 패널 · 기록 없음 · 턴 없음 — 셋이 다른 말이다."""
    srv = _Server({})
    sess = _Sess([_Pane(1, claude=False)])
    assert panel.open_spec(srv, sess, ())["note"] == panel.i18n.t("turns.no_pane")
    sess = _Sess([_Pane(1)])
    assert panel.open_spec(srv, sess, ())["note"] == panel.i18n.t("turns.no_file")
    path, srv, sess = _setup("")
    try:
        assert panel.open_spec(srv, sess, ())["note"] == panel.i18n.t("turns.empty")
    finally:
        os.unlink(path)


async def test_the_bar_click_targets_the_clicked_pane_and_the_plugin_routes_it():
    """계약 ⑤: `pane=<id>` 를 실으면 그 패널 — 활성 패널이 아니어도. 플러그인 훅 경로."""
    cc = importlib.import_module("pytmuxlib.plugins.claude-code")
    fd, other = tempfile.mkstemp(suffix=".jsonl")
    os.close(fd)
    with open(other, "w", encoding="utf-8") as fh:
        fh.write(_user("둘째 패널의 질문"))
    path, srv, sess = _setup(_user("활성 패널의 질문"))
    srv._paths[2] = other
    try:
        state = {}
        spec = cc.PLUGIN.plugin_screen(srv, sess, {"do": "open", "name": "claude-turns",
                                                   "args": ["pane=2"], "state": state})
        assert [r["label"] for r in spec["rows"]] == ["둘째 패널의 질문"], spec["rows"]
        spec = cc.PLUGIN.plugin_screen(srv, sess, {"do": "open", "name": "turns",
                                                   "args": [], "state": {}})
        assert [r["label"] for r in spec["rows"]] == ["활성 패널의 질문"]
        # 동작도 같은 훅으로 닿는다(판 상태에 적어 둔 패널).
        det = cc.PLUGIN.plugin_screen(srv, sess, {"id": "claude-turns", "do": "detail",
                                                  "row": 0, "input": "2:0", "state": state})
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
        spec = panel.open_spec(srv, sess, (), state=state)
        assert spec["keys"] == {"enter": "detail", "c": "copy", "p": "copy-prompt",
                                "r": "copy-answer"}

        def copied(do, key):
            out = panel.action(srv, sess, {"id": "claude-turns", "do": do, "row": 0,
                                           "input": key}, state)
            assert isinstance(out, list) and len(out) == 1, out
            msg = out[0]
            assert msg["t"] == "clipboard" and msg["src"] == "user", msg
            return base64.b64decode(msg["data"]).decode("utf-8")

        assert copied("copy-prompt", "1:0") == "질문 본문"
        assert copied("copy-answer", "1:0") == "답 본문"
        whole = copied("copy", "1:0")
        assert whole.startswith("질문 본문") and "답 본문" in whole and "ls -la" in whole
        none = panel.action(srv, sess, {"id": "claude-turns", "do": "copy-answer", "row": 1,
                                        "input": "1:1"}, state)
        assert none["t"] == "notice" and none["key"] == "turns.nothing", none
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
        spec = panel.open_spec(srv, sess, ())
        assert [r["label"] for r in spec["rows"]] == ["내 패널의 질문"], spec["rows"]
        assert spec["head"].startswith("mine.jsonl") and \
            panel.i18n.t("turns.conf_sure") in spec["head"], spec["head"]
        # 이력이 비면 추정 — 폴백 파일 그대로.
        pane._ph_history = []
        spec = panel.open_spec(srv, sess, ())
        assert spec["head"].startswith("theirs.jsonl") and \
            panel.i18n.t("turns.conf_guess") in spec["head"], spec["head"]
        # 어디에도 없는 글이면 처음 파일 그대로, 경고를 단다.
        pane._ph_history = ["아무도 안 친 글"]
        spec = panel.open_spec(srv, sess, ())
        assert spec["head"].startswith("theirs.jsonl") and \
            panel.i18n.t("turns.conf_unsure") in spec["head"], spec["head"]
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
    tx = importlib.import_module("pytmuxlib.plugins.claude-code.transcript")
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
        spec = panel.open_spec(_Srv(), sess, ())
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
    tx = importlib.import_module("pytmuxlib.plugins.claude-code.transcript")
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
        spec = panel.open_spec(_Srv(), _Sess([pane]), ())
        assert [r["label"] for r in spec["rows"]] == ["내 질문"], spec
        assert panel.i18n.t("turns.conf_sure") in spec["head"], spec["head"]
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
    tx = importlib.import_module("pytmuxlib.plugins.claude-code.transcript")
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
        assert len(panel.open_spec(srv, sess, ())["rows"]) == 1
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(_user("둘"))
        assert [r["label"] for r in panel.open_spec(srv, sess, ())["rows"]] == ["하나", "둘"]
    finally:
        os.unlink(path)
