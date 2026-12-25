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
  · HANDLED `plugin_open`·`plugin_action` 은 **그 연결의 화면 상태**에 대고 답한다 — 연결의
    보관함이 비어 있던 클라(`client_fact` 를 안 올린 클라)의 화면도 다음 요청까지 남는다.
  · 은퇴한 파일 관리자(pytmux-1057)의 이름(`mdir`·`m`) · 판 id · 옛 요청(`request_mdir_*`)은
    **은퇴 안내 notice 하나**로 답한다 — 조용히 무시하지도, 옛 `mdir_*` 프레임으로 답하지도 않고,
    실려 온 경로의 파일시스템을 건드리지도 않는다.
  · 은퇴한 이름 동기화(namesync · pytmux-1056)의 옛 이름은 **은퇴 안내** 한 줄로 답한다 — 옛 화면도
    옛 회신도 안 오고, 저장해 둔 규칙은 다음 설정 저장 뒤에도 파일에 그대로 남는다.

아래 `HANDLED_REPLIES` 는 **와이어 계약**이다 — 다른 서버 구현이 이 표를 그대로 만족해야 한다.

뮤테이션 반증: `scripts/blackbox_mutants.py` 의 `cmd-full-to-handled` · `cmd-handled-to-full` ·
`cmd-kill-pane-noop` · `cmd-missing-arg-raises` · `screen-state-empty-store` · `cmd-retired-mdir-silent` ·
`namesync-retired-silent` · `namesync-name-not-retired` · `namesync-screen-not-retired` ·
`namesync-rules-dropped`.
"""
import json
import os
import tempfile

import harness  # noqa: F401 (경로 설정)
import blackbox
from blackbox_cmd import cmd_server, last, ready, type_line, wait_after, wait_text

#: 기능 화면(Tier C)을 받는 클라의 능력 낱말 — GUI 가 hello 에 싣는 것.
SCREEN_CAPS = ["plugin_surface", "plugin_screen", "plugin_badges", "plugin_action"]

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


# ── 인자 없는 action (pytmux-1036) ───────────────────────────────────────────────

#: 서버나 세션을 끝낸다 — 그 길은 `test_blackbox_session_end`·`test_blackbox_restart` 가 잰다.
ENDS_THE_SERVER = {"kill_server", "restart_server", "kill_session"}
#: 바깥 프로그램(`p4`)을 부른다 — 이 상자의 Perforce 서버에 닿으므로 여기서는 안 보낸다.
REACHES_OUTSIDE = {"request_p4_changes", "request_p4_describe"}
#: 패널·탭을 닫는다. 닫을 것을 먼저 만들어 두고 **맨 끝에** 보낸다(세션이 남게).
CLOSERS = ["kill_pane", "kill_window", "close_window"]


async def test_no_action_logs_an_error_when_its_arguments_are_missing():
    """서버가 광고하는 action 을 **인자 없이**(`{"t":"cmd","action":…}` 뿐) 하나씩 보낸다. 칸이 없으면
    핸들러는 기본값으로 돌거나 조용히 넘어간다 — 오류 로그에 트레이스백을 남기는 action 은 없다.

    이름은 표를 import 하지 않고 서버가 `server_caps` 로 말한 것을 쓴다. 판정은 `cmd_server` 의
    정리가 하는 것(`error_blocks`)과 같되, 어느 action 이 남겼는지 말하려고 하나씩 본다."""
    async with cmd_server() as bb:
        c = await bb.connect()
        await ready(c)
        caps = last(c.seen, "server_caps")
        assert caps is not None, "server_caps 가 안 왔다: %r" % _types(c.seen)
        skipped = ENDS_THE_SERVER | REACHES_OUTSIDE | set(CLOSERS)
        actions = [a for a in caps["actions"] if a not in skipped]
        assert len(actions) > 80, f"광고한 action 이 너무 적다: {len(caps['actions'])}"
        # 닫을 패널·탭을 만들어 두고 닫는 것을 끝에 둔다.
        order = actions + ["split", "new_window", "new_window"] + CLOSERS
        blamed = {}
        for n, action in enumerate(order):
            await c.send({"t": "cmd", "action": action})
            await c.send({"t": "ping", "ts": 1000 + n})
            pong = await c.wait_for(lambda m, n=n: m.get("t") == "pong" and m.get("ts") == 1000 + n, 20)
            assert pong is not None, f"{action}: 인자 없는 명령 뒤 서버가 답하지 않는다(ping)"
            for block in bb.error_blocks():
                blamed.setdefault(block, action)
        # 기능 스레드로 넘어간 요청이 끝날 틈.
        await c.quiet(1.0)
        for block in bb.error_blocks():
            blamed.setdefault(block, "(끝난 뒤)")
        assert not blamed, "인자 없는 명령이 오류 로그를 남겼다:\n" + "\n".join(
            f"[{a}] {b}" for b, a in blamed.items())


def _screen_answer(m):
    """기능 화면에 대한 답(알림 · 화면 · 닫기)."""
    return m.get("t") in ("notice", "plugin_screen", "plugin_screen_close")


def _open_keys(spec):
    return [r["key"] for r in spec["rows"] if r.get("expand") == "open"]


async def test_a_screen_keeps_its_state_for_a_client_that_told_the_server_nothing_else():
    """화면 상태(ncd 트리의 펼침)는 **그 연결의 보관함**에 산다 — 보관함이 아직 비어 있어도.

    GUI 는 붙자마자 `client_fact`(입력기 배지)를 올려 보관함에 무언가를 넣어 두므로 이 자리를
    안 밟는다. 그 프레임도 `plugin_overlay` 도 안 보낸 클라는 보관함이 **빈 채로** 화면을 연다 —
    그때 서버가 빈 보관함을 «없음» 으로 읽으면 연 트리를 버리고, 다음 요청(접기)은 뿌리 한
    줄짜리 새 트리에 대고 답한다(Windows 면 다른 드라이브 줄까지 사라진다).

    ⚠ 줄 전체를 견주지 않는다 — 사슬 옆 형제(임시 디렉터리)는 다른 시험이 만들고 지운다.
    견주는 것은 **펼친 줄의 집합**(= 뿌리에서 셸 자리까지의 사슬)이다."""
    async with cmd_server() as bb:
        c = await bb.connect(caps=SCREEN_CAPS)
        await ready(c)
        # 셸이 떠야 서버가 그 자리를 안다(그 전에는 뿌리를 보인다).
        await type_line(c, "echo zq-up")
        assert await wait_text(c, "zq-up"), "셸이 안 떴다"

        async def ask(frame, what):
            mark = len(c.seen)
            await c.send({"t": "cmd", **frame})
            got = await wait_after(c, mark, _screen_answer, 20)
            assert got is not None and got.get("t") == "plugin_screen" and got.get("id") == "ncd", (
                f"{what}: ncd 화면이 안 왔다: {got if got is not None else _types(c.seen[mark:])}")
            return got

        tree = await ask({"action": "plugin_open", "name": "ncd", "args": []}, "열기")
        rows = tree["rows"]
        # 접을 줄 = 펼쳐져 있고 그 아래에 줄이 달린 것 중 가장 깊은 것(셸 자리 또는 그 부모).
        cand = [i for i, r in enumerate(rows[:-1])
                if r.get("expand") == "open" and rows[i + 1]["depth"] > r["depth"]]
        assert cand, f"시험이 접을 것이 없다: {[(r['depth'], r['key'], r['expand']) for r in rows]}"
        at = cand[-1]
        here, depth = rows[at]["key"], rows[at]["depth"]
        opened = _open_keys(tree)
        assert len(opened) >= 2, f"시험이 뿌리에서 돈다(펼친 줄이 하나뿐이라 버려도 티가 안 난다): {opened}"

        def act(do):
            return {"action": "plugin_action", "id": "ncd", "do": do, "row": at, "input": here}

        shut = await ask(act("collapse"), "접기")
        srows = shut["rows"]
        assert at < len(srows) and (srows[at]["key"], srows[at]["expand"]) == (here, "shut"), (
            f"접은 줄이 제자리에 접힌 채로 있지 않다 — 연 트리를 버렸다: "
            f"{[(r['depth'], r['key'], r['expand']) for r in srows[:at + 2]]}")
        assert shut["selected"] == at, (shut["selected"], at)
        assert at + 1 == len(srows) or srows[at + 1]["depth"] <= depth, "접었는데 그 아래 줄이 남았다"
        assert _open_keys(shut) == [k for k in opened if k != here], (
            f"접은 줄 말고도 펼침이 바뀌었다: {_open_keys(shut)} != {opened} - {here!r}")

        again = await ask(act("expand"), "펴기")
        arows = again["rows"]
        assert _open_keys(again) == opened and again["selected"] == at, (_open_keys(again), opened)
        assert arows[at]["key"] == here and arows[at + 1]["depth"] > depth, "편 줄 아래가 안 돌아왔다"


# ── 은퇴한 파일 관리자 (pytmux-1057) ─────────────────────────────────────────────

#: 은퇴 안내 — 정본 `ccmsg.retired_mdir` 의 두 언어(서버가 제 로케일로 고른다).
RETIRED_MDIR_TEXTS = {
    "파일 관리자(mdir)는 은퇴했습니다. 디렉터리 트리는 ncd 로 엽니다.",
    "The file manager (mdir) has been retired. Open the directory tree with ncd.",
}
#: 서버가 제 박자로 보내는 프레임 — 회신으로 세지 않는다.
_AMBIENT = ("screen", "screen-delta", "status", "pong")


def _tree_snapshot(root):
    out = {}
    for d, dirs, files in os.walk(root):
        for n in dirs:
            out[os.path.relpath(os.path.join(d, n), root)] = None
        for n in files:
            path = os.path.join(d, n)
            with open(path, "rb") as f:
                out[os.path.relpath(path, root)] = f.read()
    return out


async def test_the_retired_file_manager_answers_with_one_notice_and_touches_nothing():
    """옛 판 클라가 보내던 것을 소켓으로 그대로 보낸다 — 이름(`plugin_cmd`·`plugin_open` 의 `mdir`·`m`),
    옛 요청 넷(`request_mdir_list/_op/_view/_arc`), 그 판들의 키(`plugin_action`). 서버는

      · 요청마다 **은퇴 안내 notice 하나**로 답한다(판의 키에는 그 판을 걷는 `plugin_screen_close` 가
        뒤따른다). 옛 회신 프레임(`mdir_list`·`mdir_result`·…)도 화면(`plugin_screen`)도 안 보낸다.
      · 실려 온 경로를 **읽지도 쓰지도 않는다** — 삭제·이동·새 디렉터리 요청 뒤에도 임시 디렉터리가
        그대로다(⛔ 실리는 경로는 전부 그 임시 디렉터리 안이다).
      · 오류 로그를 남기지 않는다(`cmd_server` 의 정리가 잰다) · 연결은 산다.

    두 서버 구현이 같은 답을 낸다(`scripts/blackbox_servers.py --server both`)."""
    with tempfile.TemporaryDirectory(prefix="pbb-1057-") as td:
        os.makedirs(os.path.join(td, "sub"))
        os.makedirs(os.path.join(td, "dst"))
        for rel, body in (("a.txt", b"alpha"), (os.path.join("sub", "b.txt"), b"beta")):
            with open(os.path.join(td, rel), "wb") as f:
                f.write(body)
        before = _tree_snapshot(td)
        a_txt, sub, dst = (os.path.join(td, n) for n in ("a.txt", "sub", "dst"))
        async with cmd_server() as bb:
            c = await bb.connect(caps=SCREEN_CAPS)
            await ready(c)
            caps = last(c.seen, "server_caps")
            assert caps is not None, "server_caps 가 안 왔다: %r" % _types(c.seen)
            n = [0]

            async def answers(frame, what):
                """그 요청과 뒤이은 ping 의 pong 사이에 온 프레임(서버가 제 박자로 보내는 것 제외)."""
                n[0] += 1
                ts = 5700 + n[0]
                mark = len(c.seen)
                await c.send({"t": "cmd", **frame})
                await c.send({"t": "ping", "ts": ts})
                pong = await wait_after(c, mark, lambda m: m.get("t") == "pong" and m.get("ts") == ts, 20)
                assert pong is not None, f"{what}: 서버가 답하지 않는다(ping)"
                await c.quiet(0.3)
                return [m for m in c.seen[mark:] if m.get("t") not in _AMBIENT]

            def is_notice(m):
                return (m.get("t"), m.get("sev"), m.get("key"), m.get("kw")) == (
                    "notice", "info", "ccmsg.retired_mdir", {}) and m.get("text") in RETIRED_MDIR_TEXTS

            asks = [
                ({"action": "plugin_cmd", "name": "mdir", "args": []}, "plugin_cmd mdir"),
                ({"action": "plugin_cmd", "name": "m", "args": [td]}, "plugin_cmd m <dir>"),
                ({"action": "plugin_open", "name": "mdir", "args": []}, "plugin_open mdir"),
                ({"action": "plugin_open", "name": "m", "args": []}, "plugin_open m"),
                ({"action": "request_mdir_list", "path": td}, "request_mdir_list"),
                ({"action": "request_mdir_list"}, "request_mdir_list(인자 없음)"),
                ({"action": "request_mdir_op", "op": "delete", "src": [a_txt, sub]}, "op delete"),
                ({"action": "request_mdir_op", "op": "move", "src": [a_txt], "dst": dst}, "op move"),
                ({"action": "request_mdir_op", "op": "copy", "src": [sub], "dst": dst}, "op copy"),
                ({"action": "request_mdir_op", "op": "mkdir", "dst": td, "name": "made"}, "op mkdir"),
                ({"action": "request_mdir_op", "op": "rename", "src": [a_txt], "name": "z.txt"}, "op rename"),
                ({"action": "request_mdir_view", "path": a_txt}, "request_mdir_view"),
                ({"action": "request_mdir_arc", "path": a_txt, "sub": ""}, "request_mdir_arc"),
            ]
            for frame, what in asks:
                assert frame["action"] in caps["actions"], f"{what}: 서버가 그 action 을 광고하지 않는다"
                got = await answers(frame, what)
                assert len(got) == 1 and is_notice(got[0]), (
                    f"{what}: 은퇴 안내 하나가 아니다: {got if len(got) < 4 else _types(got)}")
                assert _tree_snapshot(td) == before, f"{what}: 은퇴한 요청이 파일시스템을 건드렸다"
            for sid in ("mdir", "mdir-arc", "mdir-ow"):
                got = await answers({"action": "plugin_action", "id": sid, "do": "delete",
                                     "row": 0, "input": a_txt}, f"plugin_action {sid}")
                assert len(got) == 2 and is_notice(got[0]) and got[1] == {
                    "t": "plugin_screen_close", "id": sid}, f"plugin_action {sid}: {got}"
                assert _tree_snapshot(td) == before, f"{sid}: 은퇴한 판의 키가 파일시스템을 건드렸다"
            # 대조군 — 산 화면은 여전히 화면으로 답한다(안내가 모든 이름을 삼키지 않는다).
            got = await answers({"action": "plugin_open", "name": "ncd", "args": []}, "plugin_open ncd")
            assert [m.get("t") for m in got] == ["plugin_screen"] and got[0].get("id") == "ncd", _types(got)
        assert _tree_snapshot(td) == before

# ── 은퇴한 이름 동기화(namesync · pytmux-1056) ───────────────────────────────────

#: 은퇴 안내의 와이어 모양(REC 은퇴 `ccmsg.retired_rec` 와 같은 틀). 글은 서버의 로케일을 따른다.
NAMESYNC_RETIRED_KEY = "ccmsg.retired_namesync"
NAMESYNC_RETIRED_TEXT = (
    "디렉토리별 이름 동기화(namesync)는 은퇴했습니다. 탭·패널·Claude 세션 이름을 자동으로 바꾸지 "
    "않습니다(저장해 둔 규칙은 지우지 않았습니다).",
    "Per-directory name sync (namesync) has been retired. Tab, pane and Claude session names are no "
    "longer changed automatically (your saved rules were not deleted).",
)
#: 옛 클라가 보내던 줄 전부 — 정본 클라의 편집기(`namesync_get`·`namesync_set`) · 설정 판의 토글
#: (`set_namesync_auto`) · GUI 가 팔레트에서 보내던 `plugin_open`·`plugin_cmd`(별칭 `nsync` 포함).
NAMESYNC_OLD_FRAMES = [
    {"action": "namesync_get"},
    {"action": "namesync_set", "rules": [{"path": "/zq-new", "keyword": "zq-new"}]},
    {"action": "set_namesync_auto", "value": False},
    {"action": "plugin_open", "name": "namesync", "args": []},
    {"action": "plugin_open", "name": "nsync", "args": []},
    {"action": "plugin_cmd", "name": "namesync-auto", "args": ["off"]},
]
#: 은퇴한 규칙 편집기의 화면 id — 규칙 표와 규칙 하나를 고치는 폼/물음.
NAMESYNC_OLD_SCREENS = ("namesync", "namesync-form")
#: 사용자가 은퇴 전에 저장해 둔 규칙(모르는 칸까지 — 서버는 이 값을 읽어 고치지 않는다).
NAMESYNC_SAVED_RULES = [
    {"host": "", "os": "", "path": "/zq/kept", "keyword": "zq-kept"},
    {"path": " /zq/raw ", "keyword": "zq raw", "모름": 1},
]


def _opts_file(bb):
    """이 홈의 옵션 파일 경로 — 경로 규약은 제품(`ipc.state_base`)에게 묻는다."""
    return bb._in_env(lambda: blackbox._wire_ipc.state_base(bb.endpoint)) + ".opts.json"


async def test_the_retired_namesync_names_answer_with_the_notice():
    """은퇴한 이름 동기화의 옛 이름은 어느 길로 와도 **은퇴 안내 한 줄**로 답한다(pytmux-1056).

    조용히 무시하지 않고(친 사람이 왜 안 먹는지 안다) · 옛 화면(`plugin_screen`)이나 옛 회신
    (`namesync_config`)을 보내지 않고 · 오류 로그에 트레이스백을 남기지 않는다(정리가 본다).
    옛 판에서 온 키(`plugin_action`)에는 안내 뒤에 그 판을 걷는 `plugin_screen_close` 가 뒤따른다.
    저장해 둔 규칙은 서버가 설정을 다시 저장한 뒤에도 파일에 **읽은 그대로** 남고, 옛 action 에
    실린 규칙은 저장되지 않으며, 토글 `namesync_auto` 는 status 에도 파일에도 없다."""
    async with cmd_server(start=False) as bb:
        path = _opts_file(bb)
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"plugin_opts": {"namesync_rules": NAMESYNC_SAVED_RULES, "namesync_auto": True}}, f)
        await bb.start()
        c = await bb.connect(caps=SCREEN_CAPS)
        await ready(c)
        for frame in NAMESYNC_OLD_FRAMES:
            mark = len(c.seen)
            await c.send({"t": "cmd", **frame})
            got = await wait_after(c, mark, lambda m: m.get("t") == "notice", 10)
            assert got is not None, f"{frame}: 은퇴 안내가 안 왔다(조용히 무시했다): {_types(c.seen[mark:])}"
            assert (got.get("key"), got.get("sev"), got.get("kw")) == (NAMESYNC_RETIRED_KEY, "info", {}), (
                f"{frame}: 은퇴 안내가 아닌 알림이 왔다: {got}")
            assert got.get("text") in NAMESYNC_RETIRED_TEXT, f"{frame}: 안내 글이 다르다: {got.get('text')!r}"
            await c.quiet(0.6)
            after = c.seen[mark:]
            old = [m for m in after if m.get("t") in ("plugin_screen", "namesync_config")]
            assert not old, f"{frame}: 은퇴한 화면·회신이 왔다: {old}"
            assert len([m for m in after if m.get("t") == "notice"]) == 1, (
                f"{frame}: 안내가 한 줄이 아니다: {[m for m in after if m.get('t') == 'notice']}")
        # 은퇴 전 판 GUI 가 규칙 편집기를 띄운 채 붙어 그 판에서 키를 보낸다 — 안내 하나와 그 판을
        # 걷는 `plugin_screen_close` 로 답한다(죽은 판이 남아 키마다 같은 안내를 띄우지 않게).
        for sid in NAMESYNC_OLD_SCREENS:
            mark = len(c.seen)
            await c.send({"t": "cmd", "action": "plugin_action", "id": sid, "do": "enter", "row": 0,
                          "input": "/zq-new"})
            got = await wait_after(c, mark, lambda m: m.get("t") == "plugin_screen_close", 10)
            assert got == {"t": "plugin_screen_close", "id": sid}, (
                f"plugin_action {sid}: 은퇴한 판을 걷지 않았다: {_types(c.seen[mark:])}")
            await c.quiet(0.6)
            after = [m for m in c.seen[mark:] if m.get("t") in ("notice", "plugin_screen", "plugin_screen_close")]
            assert [m.get("t") for m in after] == ["notice", "plugin_screen_close"], (
                f"plugin_action {sid}: 안내 하나 + 판 닫기가 아니다: {after}")
            assert (after[0].get("key"), after[0].get("sev"), after[0].get("kw")) == (
                NAMESYNC_RETIRED_KEY, "info", {}) and after[0].get("text") in NAMESYNC_RETIRED_TEXT, after[0]
        # 서버가 설정을 저장하게 한다 — 그 저장이 규칙을 떨구면 안 된다.
        mark = len(c.seen)
        await c.send({"t": "cmd", "action": "set_exit_bang", "value": False})
        got = await wait_after(c, mark, lambda m: m.get("t") == "status" and m.get("exit_bang") is False, 10)
        assert got is not None, f"set_exit_bang 뒤 status 가 안 왔다: {_types(c.seen[mark:])}"
        assert "namesync_auto" not in got, f"status 에 은퇴한 토글이 남았다: {got.get('namesync_auto')!r}"
        await c.quiet(0.6)
        with open(path, encoding="utf-8") as f:
            saved = json.load(f)
        assert saved != {"plugin_opts": {"namesync_rules": NAMESYNC_SAVED_RULES, "namesync_auto": True}}, (
            "서버가 옵션 파일을 다시 쓰지 않았다 — 이 시험이 저장 길을 못 잰다")
        kept = (saved.get("plugin_opts") or {}).get("namesync_rules")
        assert kept == NAMESYNC_SAVED_RULES, f"저장해 둔 규칙이 저장 뒤 달라졌다(사용자의 기록이다): {kept!r}"
        assert "namesync_auto" not in saved and "namesync_auto" not in saved["plugin_opts"], (
            f"은퇴한 토글이 파일에 남았다: {saved}")
        await c.send({"t": "ping", "ts": 1056})
        pong = await c.wait_for(lambda m: m.get("t") == "pong" and m.get("ts") == 1056, 5)
        assert pong is not None, "은퇴 안내 뒤 연결이 죽었다"


async def test_a_slow_feature_reply_does_not_hold_back_the_same_clients_next_frames():
    """pytmux-1068 — 회신형 기능 요청(`request_nc_find`)이 executor 로 나간 동안에도 **같은 클라**가
    뒤이어 보낸 프레임(질의 · 키 입력)이 먼저 처리된다.

    종전 파이썬 서버는 그 회신을 클라 수신 루프 안에서 기다려, 찾기가 끝날 때까지 그 클라의 다음
    프레임을 읽지 않았다(alienware 실측 0.4~0.9초 · 맥 1.0초 · 느린 P4PORT 의 p4changes 면 수 초).
    Rust 서버는 처음부터 안 기다렸다. 여기서는 순서로 잰다: 디렉터리 3000개를 훑는 찾기를 보낸 뒤
    곧바로 `request_version` 을 보내면 `version` 회신이 `nc_found` 보다 **먼저** 와야 한다.
    찾기 회신 자체도 와야 한다(떼어 놓았다고 잃으면 안 된다)."""
    with tempfile.TemporaryDirectory(prefix="pbb-ncfind-") as tree:
        for i in range(60):
            for j in range(50):
                os.makedirs(os.path.join(tree, f"d{i:02d}", f"e{j:02d}"))
        async with cmd_server() as bb:
            c = await bb.connect()
            await ready(c)
            await c.pump(0.5)
            n0 = len(c.seen)
            await c.send({"t": "cmd", "action": "request_nc_find", "query": "zzznomatchzzz",
                          "root": tree})
            await c.send({"t": "cmd", "action": "request_version"})
            got = []
            for _ in range(150):                 # 최대 30초
                await c.pump(0.2)
                got = [m.get("t") for m in c.seen[n0:] if m.get("t") in ("nc_found", "version")]
                if len(got) >= 2:
                    break
            assert got == ["version", "nc_found"], (
                f"뒤에 보낸 질의가 찾기 회신을 기다렸다(또는 회신을 잃었다): {got}")
