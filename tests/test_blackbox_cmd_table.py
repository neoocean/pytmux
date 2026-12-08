"""영역 ④ 명령표(`_CMD_TABLE`) action 의 **응답 모양** — 블랙박스 짝(pytmux-780).

짝지은 프로세스 안 시험: `test_server.py::test_command_table_disposition_golden` — 표를 import 해서
action → disposition(FULL/HANDLED/DYNAMIC) 을 골든과 대조한다. 그것은 «표가 그렇게 적혀 있다» 를 잰다.
여기서는 그 선언이 **소켓에서 어떻게 보이는가**를 잰다(표를 import 하지 않는다):

  · HANDLED 질의(request_version·request_tree·request_restart_check)는 **자기 회신 프레임 하나**를
    요청 클라에 보내고, full 재동기(layout)를 덧붙이지 않는다.
  · FULL 명령(cycle_pane·last_pane·select_pane)은 **요청 클라에만** layout+status 를 다시 보낸다 —
    같은 세션의 다른 클라에는 아무것도 안 간다(상태가 안 바뀌었으므로).
  · DYNAMIC kill_pane 은 죽일 패널이 있으면 트리 방송으로 **세션의 모든 클라**에 새 layout 을 보낸다.
  · 표에 없는 action 은 조용히 무시되고 연결은 산다.

아래 `HANDLED_REPLIES` 는 **와이어 계약**이다 — 다른 서버 구현이 이 표를 그대로 만족해야 한다.

뮤테이션 반증: `scripts/blackbox_mutants.py` 의 `cmd-full-to-handled` · `cmd-handled-to-full` ·
`cmd-kill-pane-noop`.
"""
import harness  # noqa: F401 (경로 설정)
from blackbox_cmd import cmd_server, last, ready, wait_after

#: action → (회신 프레임 t, 회신에 반드시 있는 칸)
HANDLED_REPLIES = {
    "request_version": ("version", {"version", "uptime", "pid"}),
    "request_tree": ("tree", {"sessions"}),
    "request_restart_check": ("restart_check", {"reexec_supported", "server_os", "has_sessions",
                                                "panes", "serialize_ok"}),
}

#: 패널 하나짜리 세션에서 상태를 바꾸지 않는 FULL 명령들.
FULL_NOOPS = [
    {"action": "cycle_pane"},
    {"action": "last_pane"},
    {"action": "select_pane", "dir": "left"},
]


def _types(msgs):
    return [m.get("t") for m in msgs]


async def test_handled_queries_reply_with_their_own_frame_and_no_resync():
    async with cmd_server() as bb:
        c = await bb.connect()
        await ready(c)
        for action, (t, keys) in HANDLED_REPLIES.items():
            mark = len(c.seen)
            await c.send({"t": "cmd", "action": action})
            got = await wait_after(c, mark, lambda m, t=t: m.get("t") == t, 10)
            assert got is not None, f"{action}: 회신 {t} 가 안 왔다: {_types(c.seen[mark:])}"
            missing = keys - set(got)
            assert not missing, f"{action}: 회신에 칸이 없다 {sorted(missing)}: {sorted(got)}"
            await c.quiet(0.8)
            after = _types(c.seen[mark:])
            assert "layout" not in after, f"{action}: HANDLED 인데 full 재동기(layout)가 붙었다: {after}"
        tree = last(c.seen, "tree")
        assert tree["sessions"] and tree["sessions"][0]["windows"], tree


async def test_full_commands_resync_only_the_requester():
    async with cmd_server() as bb:
        a = await bb.connect()
        await ready(a)
        b = await bb.connect()
        await ready(b)
        await a.quiet(0.8)
        for cmd in FULL_NOOPS:
            ma, mb = len(a.seen), len(b.seen)
            await a.send({"t": "cmd", **cmd})
            got = await wait_after(a, ma, lambda m: m.get("t") == "layout", 10)
            assert got is not None, f"{cmd}: FULL 인데 요청 클라에 layout 이 안 왔다: {_types(a.seen[ma:])}"
            await a.quiet(0.6)
            assert "status" in _types(a.seen[ma:]), f"{cmd}: full 재동기에 status 가 없다"
            await b.quiet(0.6)
            assert "layout" not in _types(b.seen[mb:]), (
                f"{cmd}: 상태가 안 바뀐 FULL 명령이 다른 클라까지 방송됐다: {_types(b.seen[mb:])}")


async def test_kill_pane_broadcasts_the_new_layout_to_every_client():
    async with cmd_server() as bb:
        a = await bb.connect()
        await ready(a)
        b = await bb.connect()
        await ready(b)
        await a.send({"t": "cmd", "action": "split", "orient": "lr"})
        two = await a.wait_for(lambda m: m.get("t") == "layout" and len(m.get("panes", [])) == 2, 15)
        assert two is not None, "split 뒤 패널 둘 layout 이 안 왔다"
        await b.wait_for(lambda m: m.get("t") == "layout" and len(m.get("panes", [])) == 2, 10)
        await a.quiet(0.8)
        await b.quiet(0.3)

        ma, mb = len(a.seen), len(b.seen)
        await a.send({"t": "cmd", "action": "kill_pane"})
        for who, c, mark in (("요청 클라", a, ma), ("다른 클라", b, mb)):
            got = await wait_after(c, mark, lambda m: m.get("t") == "layout"
                                   and len(m.get("panes", [])) == 1, 15)
            assert got is not None, f"kill_pane 뒤 {who}에 패널 하나 layout 이 안 왔다: {_types(c.seen[mark:])}"


async def test_an_unknown_action_is_ignored_and_the_connection_lives():
    async with cmd_server() as bb:
        c = await bb.connect()
        await ready(c)
        mark = len(c.seen)
        await c.send({"t": "cmd", "action": "no_such_action_pbb780"})
        await c.quiet(1.0)
        # status·화면 프레임은 서버가 제 박자로 보내는 것이라(스캔 틱) 회신으로 세지 않는다.
        after = [t for t in _types(c.seen[mark:]) if t not in ("screen", "screen-delta", "status")]
        assert after == [], f"모르는 action 에 무언가 회신했다: {after}"
        await c.send({"t": "ping", "ts": 7})
        pong = await c.wait_for(lambda m: m.get("t") == "pong", 5)
        assert pong is not None and pong.get("ts") == 7, "모르는 action 뒤 연결이 죽었다"
