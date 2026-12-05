"""콘텐츠 탭 ⑥ 영속·원격(pytmux-747) — 재시작 두 길 + 페더레이션.

시나리오 `pytmux/info-tab-scenario-2026-12-05` §S8·§S9. 가짜 kind 로 돈다(내장 about 모듈 무관).
- 영속: `save_layout`→`restore_layout` · `save_resume_state`→`restore_resume_state` 왕복 —
  탭 수·차례·이름·고정·kind 가 같고 **셸이 아닌 몫은 자식 프로세스 0**. 모르는 kind 는 그
  탭만 조용히 빠지고 index 는 0,1,2… 연속.
- restart-check 드라이런이 콘텐츠 패널을 «fd 없는 패널» 로 세지 않는다.
- 원격: request_content 릴레이(회신은 상류의 것) · open_content 는 로컬 · 상류 불신 입력.
"""
import json
import os
import tempfile
import types

import harness
from harness import server_only, teardown, wait_for
from run import skip
from pytmuxlib import content as _content
from pytmuxlib import ipc
from pytmuxlib import serverremote
from pytmuxlib.protocol import write_msg

import test_remote as _tr


def _fake(title="fake"):
    return types.SimpleNamespace(
        title=title,
        data=lambda srv: {"sock": srv.sock_path},
        fallback_lines=lambda srv, cols: [f"fallback of {title}"])


def _shape(sess):
    return [(t.name, bool(getattr(t, "pinned", False)),
             t.window.active_pane.content and t.window.active_pane.content["kind"])
            for t in sess.tabs]


def _tmp():
    fd, p = tempfile.mkstemp(suffix=".json")
    os.close(fd)
    return p


def _build(srv):
    """셸 탭 둘 + 콘텐츠 탭 하나(고정)."""
    sess = srv.ensure_default_session(80, 24)
    srv.rename_window(sess, "sh0")
    srv.new_window(sess)
    srv.rename_window(sess, "sh1")
    srv.open_content_tab(sess, "fake")
    ct = next(t for t in sess.tabs if srv._tab_content_kind(t))
    ct.pinned = True
    srv._normalize_pins(sess)
    return sess


async def test_layout_roundtrip_content_tab_has_no_child():
    _content.register("fake", _fake())
    srvA, taskA, sockA = await server_only()
    srvB, taskB, sockB = await server_only()
    path = _tmp()
    try:
        sessA = _build(srvA)
        shape = _shape(sessA)
        assert any(k == "fake" for _, _, k in shape), shape
        assert srvA.save_layout(path)
        spawned = []
        real = srvB.spawn_pane
        srvB.spawn_pane = lambda *a, **k: (spawned.append(1), real(*a, **k))[1]
        assert srvB.restore_layout(path)
        sessB = srvB.sessions[sessA.name] if sessA.name in srvB.sessions \
            else [s for s in srvB.sessions.values() if len(s.tabs) == 3][0]
        assert _shape(sessB) == shape, (shape, _shape(sessB))
        panes = list(srvB._all_panes())
        shells = [p for p in panes if p.content is None]
        content = [p for p in panes if p.content is not None]
        assert len(content) == 1 and len(shells) >= 2, (len(content), len(shells))
        # 로드된 세션 몫: 셸 패널 수(spawn)는 콘텐츠를 안 센다
        assert len(spawned) == 2, "셸 패널 수만큼만 spawn(콘텐츠 몫 0)"
        assert all(p.child_pid == -1 and p.pty is None for p in content)
        ct = next(t for t in sessB.tabs if srvB._tab_content_kind(t))
        assert ct.window.auto_rename is False
        assert [t.index for t in sessB.tabs] == list(range(len(sessB.tabs)))
    finally:
        os.unlink(path)
        await teardown(srvA, taskA, sockA)
        await teardown(srvB, taskB, sockB)


async def test_layout_unknown_kind_dropped_indexes_contiguous():
    _content.register("fake", _fake())
    srv, task, sock = await server_only()
    path = _tmp()
    try:
        def leaf(name, content=None):
            root = {"type": "pane", "title": name}
            if content:
                root["content"] = content
            return {"name": name, "root": root, "pinned": False}
        data = {"sessions": [{"name": "s", "windows": [
            leaf("a"), leaf("gone", {"kind": "no-such-kind", "args": {}}),
            leaf("b"), leaf("bad", {"kind": "Bad Kind!", "args": {}}),
            leaf("fake", {"kind": "fake", "args": {}})]}]}
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f)
        assert srv.restore_layout(path)
        sess = srv.sessions["s"]
        assert [t.name for t in sess.tabs] == ["a", "b", "fake"]
        assert [t.index for t in sess.tabs] == [0, 1, 2]
        # 콘텐츠 탭만 남은 세션은 세우지 않는다(§3.3 수명)
        data = {"sessions": [{"name": "only", "windows": [
            leaf("fake", {"kind": "fake", "args": {}})]}]}
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f)
        srv.restore_layout(path)
        assert "only" not in srv.sessions
    finally:
        os.unlink(path)
        await teardown(srv, task, sock)


async def test_resume_roundtrip_content_tab_no_fd():
    if ipc.IS_WINDOWS:
        skip("POSIX 전용(세션유지 재시작은 fd 상속·execv 경로)")
    _content.register("fake", _fake())
    srvA, taskA, sockA = await server_only()
    srvB, taskB, sockB = await server_only()
    path = _tmp()
    try:
        sessA = _build(srvA)
        shape = _shape(sessA)
        # 드라이런: 콘텐츠 패널은 «fd 없는 패널 = 실패» 로 안 센다
        chk = srvA.restart_check()
        assert chk["panes"] == chk["panes_with_fd"] == 2, chk
        assert chk["content_panes"] == 1, chk
        assert chk["serialize_ok"], chk
        assert srvA.save_resume_state(path)
        for p in srvA._all_panes():
            if p.pty is not None:
                p.pty.stop_reader()
        assert srvB.restore_resume_state(path)
        sessB = next(iter(srvB.sessions.values()))
        assert _shape(sessB) == shape, (shape, _shape(sessB))
        assert sessB.active_index == sessA.active_index
        panes = list(srvB._all_panes())
        content = [p for p in panes if p.content is not None]
        assert len(content) == 1 and len(panes) - 1 == 2
        assert all(p.child_pid == -1 and p.master_fd == -1 and p.pty is None
                   for p in content)
        chkB = srvB.restart_check()
        assert chkB["panes"] == chkB["panes_with_fd"] == 2, chkB
        # 폴백 글을 다시 부었다(옛 클라·capture-pane 이 읽는 평문)
        assert "fallback of fake" in harness.pane_text(content[0])
        srvA.sessions.clear()
    finally:
        os.unlink(path)
        await teardown(srvA, taskA, sockA)
        await teardown(srvB, taskB, sockB)


async def test_resume_unknown_kind_dropped_indexes_contiguous():
    if ipc.IS_WINDOWS:
        skip("POSIX 전용(세션유지 재시작은 fd 상속·execv 경로)")
    _content.register("fake", _fake())
    srvA, taskA, sockA = await server_only()
    srvB, taskB, sockB = await server_only()
    path = _tmp()
    try:
        sess = srvA.ensure_default_session(80, 24)
        srvA.rename_window(sess, "sh0")
        srvA.new_window(sess)
        srvA.rename_window(sess, "sh2")
        srvA.open_content_tab(sess, "fake")
        srvA.select_window(sess, 2)
        assert srvA.save_resume_state(path)
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        tabs = data["sessions"][0]["tabs"]
        assert [t["name"] for t in tabs][:3] == ["sh0", "sh2", "fake"] or \
            "fake" in [t["name"] for t in tabs]
        ci = next(i for i, t in enumerate(tabs)
                  if "content" in t["window"]["root"])
        tabs[ci]["window"]["root"]["content"]["kind"] = "feature-removed"
        # 활성 탭은 콘텐츠 탭 뒤쪽 셸이어야 «앞 탭이 빠져도 같은 탭» 을 잰다 — 콘텐츠 탭을 맨 앞으로.
        tabs.insert(0, tabs.pop(ci))
        for i, t in enumerate(tabs):
            t["index"] = i
        data["sessions"][0]["active_index"] = len(tabs) - 1
        data["sessions"][0]["last_index"] = 0       # 버려진 탭 자신
        want_active = tabs[-1]["name"]
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f)
        for p in srvA._all_panes():
            if p.pty is not None:
                p.pty.stop_reader()
        assert srvB.restore_resume_state(path)
        sessB = next(iter(srvB.sessions.values()))
        names = [t.name for t in sessB.tabs]
        assert "fake" not in names and len(names) == len(tabs) - 1, names
        assert [t.index for t in sessB.tabs] == list(range(len(names)))
        assert sessB.active_tab.name == want_active
        assert 0 <= sessB.last_index < len(names)
        srvA.sessions.clear()
    finally:
        os.unlink(path)
        await teardown(srvA, taskA, sockA)
        await teardown(srvB, taskB, sockB)


# ── 원격 ──────────────────────────────────────────────────────────────────
def test_sanitize_windows_content_fields():
    sw = serverremote.ServerRemoteMixin._sanitize_windows
    good = {"index": 0, "name": "about", "kind": "content", "content": "about", "wid": 3}
    out = sw([good])
    assert out[0]["kind"] == "content" and out[0]["content"] == "about"
    for bad in ({"kind": "content", "content": "x\x1b[2J"},
                {"kind": "content", "content": "A" * 5000},
                {"kind": "content", "content": ["list"]},
                {"kind": "content", "content": None},
                {"kind": "content"},
                {"kind": {"a": 1}, "content": "about"},
                {"kind": "shell", "content": "about"},
                {"content": "about"}):
        rw = dict({"index": 0, "name": "t"}, **bad)
        o = sw([rw])[0]
        assert "kind" not in o and "content" not in o, (bad, o)


def test_sanitize_content_frames():
    clean = serverremote._sanitize_content_reply({
        "t": "content", "pane": 4, "kind": "ab\x1bc",
        "data": {"x": "a\x1b[2Jb\nc" + "z" * 70000,
                 "n": float("nan"), "l": [1, {"k": "v"}]}})
    assert clean["kind"] is None                        # 식별자 꼴이 아니면 None
    assert "\x1b" not in clean["data"]["x"] and "\n" in clean["data"]["x"]
    assert len(clean["data"]["x"]) <= serverremote._REMOTE_CONTENT_STR_MAX
    assert clean["data"]["n"] is None
    assert serverremote._sanitize_content_reply(
        {"t": "content", "pane": 1, "kind": "about", "data": "str"})["data"] is None
    deep = cur = {}
    for _ in range(50):
        cur["a"] = {}
        cur = cur["a"]
    serverremote._sanitize_content_reply(
        {"t": "content", "pane": 1, "kind": "x", "data": deep})
    assert serverremote._relay_frame_ok("content", {"pane": 1})
    assert not serverremote._relay_frame_ok("content", {"pane": "x"})
    assert not serverremote._relay_frame_ok("content", {})
    lay = serverremote._sanitize_layout_content({"t": "layout", "panes": [
        {"id": 1, "content": {"kind": "about", "args": {"a": 1}}},
        {"id": 2, "content": {"kind": "BAD KIND", "args": {}}},
        {"id": 3, "content": "str"}, {"id": 4}, "junk"]})
    assert lay["panes"][0]["content"] == {"kind": "about", "args": {"a": 1}}
    assert "content" not in lay["panes"][1] and "content" not in lay["panes"][2]
    assert lay["panes"][4] == "junk"


def test_request_content_in_relay_lists_open_content_is_local():
    assert "request_content" in serverremote._REMOTE_RELAY_ACTIONS
    assert "request_content" in serverremote._REMOTE_REQ_TOKEN_ACTIONS
    # open_content: 릴레이도 차단도 아니다 — new_window 와 같은 쪽(로컬)
    assert "open_content" not in serverremote._REMOTE_RELAY_ACTIONS
    assert "open_content" not in serverremote._REMOTE_BLOCK_ACTIONS


async def test_remote_content_tab_request_open_and_hostile_upstream():
    if os.name == "nt":
        skip("in-process 페더레이션 코어는 POSIX 소켓 기준")
    _content.register("fake", _fake())
    srvA, taskA, sockA = await server_only()     # 로컬(하류)
    srvB, taskB, sockB = await server_only()     # 상류
    reader = writer = None
    try:
        sessB = srvB.ensure_default_session(80, 24)
        srvB.open_content_tab(sessB, "fake")
        ctB = next(t for t in sessB.tabs if srvB._tab_content_kind(t))
        pidB = ctB.window.active_pane.id
        sessA = srvA.ensure_default_session(80, 24)
        reader, writer = await _tr._attach_client(sockA)
        st0 = await _tr._read_until(reader, lambda m: m.get("t") == "status",
                                    what="initial status")
        n_local = len(st0["windows"])
        await write_msg(writer, {"t": "cmd", "action": "remote_attach",
                                 "endpoint": sockB})
        stm = await _tr._read_until(
            reader, lambda m: m.get("t") == "status"
            and sum(1 for w in m["windows"] if w["name"].startswith("⇄")) == 2,
            what="merged status")
        rtabs = [w for w in stm["windows"] if w["name"].startswith("⇄")]
        # 상류 콘텐츠 탭의 kind/content 가 하류 클라까지 닿는다. 셸 탭은 칸이 없다.
        ctabs = [w for w in rtabs if w.get("kind") == "content"]
        assert len(ctabs) == 1 and ctabs[0]["content"] == "fake", rtabs
        assert all("kind" not in w for w in rtabs if w is not ctabs[0])
        gi = ctabs[0]["index"]
        # 원격 콘텐츠 탭 진입 → layout.panes[].content 가 하류까지
        await write_msg(writer, {"t": "cmd", "action": "select_window", "index": gi})
        lay = await _tr._read_until(
            reader, lambda m: m.get("t") == "layout" and m.get("active") == pidB,
            what="remote content layout")
        lp = next(p for p in lay["panes"] if p["id"] == pidB)
        assert lp["content"]["kind"] == "fake", lp
        # request_content: 원격 보기 중이면 회신은 **상류** 의 것(sock = B)
        await write_msg(writer, {"t": "cmd", "action": "request_content",
                                 "pane": pidB})
        rep = await _tr._read_until(reader, lambda m: m.get("t") == "content",
                                    what="content reply")
        assert rep["pane"] == pidB and rep["data"] == {"sock": sockB}, rep
        assert "_req_token" not in rep, "라우팅 전용 필드는 클라에 안 나간다"
        # 원격 보기 중 open_content = 로컬에 연다(원격 탭은 안 건드린다)
        n_b = len(sessB.tabs)
        await write_msg(writer, {"t": "cmd", "action": "open_content",
                                 "kind": "fake"})
        await wait_for(lambda: any(srvA._tab_content_kind(t) == "fake"
                                   for t in sessA.tabs), timeout=4.0)
        assert len(sessB.tabs) == n_b
        loc = next(i for i, t in enumerate(sessA.tabs) if srvA._tab_content_kind(t))
        assert loc == n_local
        await _tr._read_until(
            reader, lambda m: m.get("t") == "status"
            and m["windows"][loc].get("kind") == "content", what="local content tab")

        # 불신: 상류가 kind/content 에 제어문자·초장문·비문자열을 실어도 flush 루프가 산다
        link = next(iter(srvA._remotes_dict().values()))
        hostile = [{"index": 0, "name": "x", "kind": "content", "content": "\x1b[2J"},
                   {"index": 1, "name": "y", "kind": "content", "content": "Z" * 100000},
                   {"index": 2, "name": "z", "kind": ["a"], "content": {"b": 1}},
                   {"index": 3, "name": "w", "kind": "content", "content": 7}]
        link.windows = srvA._sanitize_windows(hostile)
        assert all("kind" not in w for w in link.windows)
        srvA._remote_status_broadcast()
        await _tr._read_until(
            reader, lambda m: m.get("t") == "status"
            and sum(1 for w in m["windows"] if w["name"].startswith("⇄")) == 4,
            what="status after hostile windows")
    finally:
        if writer is not None:
            writer.close()
        await teardown(srvA, taskA, sockA)
        await teardown(srvB, taskB, sockB)
