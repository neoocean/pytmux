"""서버 능력 광고(`server_caps` · pytmux/pytmux-865)의 와이어 계약.

서버 → 클라 방향의 «내가 아는 action·능력». 계약 정본 = `pytmuxlib/protocol.py` 의 «서버 능력
광고» 주석. 여기서 못박는 것:

  · 서버는 hello 직후 **첫 프레임**으로 광고를 보낸다 — 보내는 줄을 지우면
    test_new_server_sends_the_advert_as_the_first_frame · test_new_client_on_new_server_knows_actions 실패
  · actions 는 명령표에서 **뽑는다**(손 목록 아님) — 표에 새 줄을 더하면 저절로 실린다
  · `_handle_cmd` 가 표 앞에서 직접 받는 action 도 빠지지 않는다(소스를 긁어 잰다)
  · 광고 없는 옛 서버 × 새 클라 → `server_knows` 는 전부 False, 거동은 종전 그대로
  · 첫 프레임이 아닌 광고는 버린다 · 재접속(hello)마다 다시 듣는다
  · 새 서버는 상류(페더레이션)의 광고를 흡수만 하고 보는 클라에 흘리지 않는다
"""
import asyncio
import os
import re
from types import SimpleNamespace

import harness  # noqa: F401 (경로 설정)
from harness import make_app, running_server, server_only, teardown, wait_until
from pytmuxlib import ipc, serverio
from pytmuxlib.protocol import (PROTO_VERSION, SERVER_CAPS, SERVER_CAPS_MAX, frame_msg,
                                parse_server_caps, read_msg, server_caps_known, write_msg)
from pytmuxlib.servercmd import _CMD_TABLE

#: 아직 어디에도 없는 action — «모른다» 쪽 대조군. (종전 값 `ime-fix` 는 pytmux-867 에서 표에 들어왔다 ·
#: 그 줄은 아래 `test_ime_fix_is_advertised` 가 잰다.)
FUTURE = "zz_not_a_server_action"


# ── 프레임 모양 ──────────────────────────────────────────────────────────────
def test_advert_is_derived_from_the_command_table():
    msg = serverio.server_caps_msg()
    assert msg["t"] == "server_caps"
    assert msg["actions"] == sorted(msg["actions"]), "이름순이 아니다(같은 서버 = 같은 바이트)"
    assert set(msg["actions"]) == set(_CMD_TABLE) | set(serverio._DIRECT_ACTIONS)
    assert msg["caps"] == sorted(SERVER_CAPS)
    assert FUTURE not in msg["actions"]


def test_ime_fix_is_advertised():
    """한/영 교정(pytmux-867)은 새 클라가 `server_knows("ime-fix")` 로 확인한 뒤에만 보낸다 —
    광고에 없으면 클라는 스페이스를 평소 입력으로 보낸다(옛 서버 폴백)."""
    assert "ime-fix" in serverio.server_caps_msg()["actions"]


def test_advert_follows_a_new_table_row():
    """표에 줄을 더하면 광고에 저절로 실린다 — 손으로 유지하는 목록이 없다."""
    _CMD_TABLE["zz_test_only_action"] = (None, "handled")
    try:
        assert "zz_test_only_action" in serverio.server_caps_msg()["actions"]
    finally:
        del _CMD_TABLE["zz_test_only_action"]


def test_gui_fixture_is_exactly_the_canonical_frame():
    """GUI 픽스처(스펙만 읽는 생성기 `gen_server_caps.py` 가 짓는다)가 정본 서버의 프레임과 같다 —
    Rust 적합성 시험이 읽는 것이 곧 서버가 싣는 것이다. 갈리면 `check_fixtures.py --write`."""
    import json
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    path = os.path.join(root, "client", "crates", "proto", "tests", "fixtures", "server_caps.json")
    with open(path, encoding="utf-8") as fp:
        assert json.load(fp)["frame"] == serverio.server_caps_msg()


def test_hand_parts_come_from_the_spec():
    import json
    from pytmuxlib import protocol
    path = os.path.join(os.path.dirname(protocol.__file__), "spec", "server_caps.json")
    with open(path, encoding="utf-8") as fp:
        doc = json.load(fp)
    assert doc["type"] == serverio.server_caps_msg()["t"]
    assert SERVER_CAPS == tuple(doc["caps"])
    assert serverio._DIRECT_ACTIONS == tuple(doc["direct_actions"])
    assert not set(serverio._DIRECT_ACTIONS) & set(_CMD_TABLE), "직접 action 이 표에도 있다(군더더기)"


def test_cap_words_do_not_collide_with_action_names():
    """actions 와 caps 는 클라에서 한 집합이 된다 — 겹치면 낱말의 뜻이 둘이 된다."""
    assert not set(SERVER_CAPS) & (set(_CMD_TABLE) | set(serverio._DIRECT_ACTIONS))


def test_every_direct_action_branch_is_advertised():
    """`_handle_cmd` 의 `if action == "x":` 갈래가 표에도 `_DIRECT_ACTIONS` 에도 없으면, 서버는
    받는데 광고는 «모른다» 가 된다. 소스를 긁어 잰다(생성기 `gen_command_fixture` 와 같은 정규식)."""
    path = os.path.join(os.path.dirname(serverio.__file__), "serverio.py")
    with open(path, encoding="utf-8") as fp:
        names = set(re.findall(r'if action == "(\w+)"', fp.read()))
    assert names, "직접 갈래를 하나도 못 찾았다 — 정규식이 낡았다(빈 결과는 고장이다)"
    advertised = set(serverio.server_caps_msg()["actions"])
    assert names <= advertised, sorted(names - advertised)


def test_parse_is_defensive():
    assert parse_server_caps({"actions": ["a", 1, None, {"x": 1}], "caps": "no"}) == {"a"}
    assert parse_server_caps({"t": "server_caps"}) == frozenset()
    assert parse_server_caps(["not", "a", "dict"]) == frozenset()
    big = {"actions": [f"a{i}" for i in range(SERVER_CAPS_MAX + 5)]}
    assert len(parse_server_caps(big)) == SERVER_CAPS_MAX
    assert server_caps_known(None, "split") is False, "못 들었으면 무엇이든 모른다"
    assert server_caps_known(frozenset({"split"}), "split") is True


# ── 서버: hello 직후 첫 프레임 ───────────────────────────────────────────────
async def test_new_server_sends_the_advert_as_the_first_frame():
    async with running_server() as (srv, task, sock):
        srv.ensure_default_session(80, 24)
        reader, writer = await ipc.open_connection(sock)
        await write_msg(writer, {"t": "hello", "proto": PROTO_VERSION, "cols": 80, "rows": 24,
                                 "token": srv.auth_token})
        first = await asyncio.wait_for(read_msg(reader), 5)
        assert first and first.get("t") == "server_caps", first
        assert "split" in first["actions"] and "remote_attach" in first["actions"]
        # 그 뒤는 종전 그대로 full 재동기다.
        second = await asyncio.wait_for(read_msg(reader), 5)
        assert second and second.get("t") != "server_caps", second
        writer.close()


# ── 정본 클라: 새 서버 / 옛 서버 ─────────────────────────────────────────────
async def _with_app(body, *, old_server=False):
    srv, task, sock = await server_only()
    if old_server:
        # 광고를 안 하는 옛 서버 — 프레임 하나가 빠지는 것 말고는 같다.
        async def _silent(_client):
            return True
        srv._advertise_server_caps = _silent
    app = make_app(sock)
    try:
        async with app.run_test(size=(100, 30)) as pilot:
            await wait_until(pilot, lambda: app.layout.get("panes"))
            await body(app, pilot, srv)
    finally:
        await teardown(srv, task, sock)


async def test_new_client_on_new_server_knows_actions():
    async def body(app, pilot, srv):
        assert app.server_caps is not None, "새 서버의 광고를 못 들었다"
        assert app.server_knows("split") and app.server_knows("remote_attach")
        assert not app.server_knows(FUTURE)
    await _with_app(body)


async def test_new_client_on_old_server_knows_nothing_and_works_as_before():
    async def body(app, pilot, srv):
        assert app.server_caps is None
        assert not app.server_knows("split"), "광고 없는 서버를 아는 것으로 읽었다"
        assert not app.server_knows(FUTURE)
        # 거동은 종전 그대로 — 화면이 그려졌고, 늘 보내던 명령은 그대로 먹는다.
        assert app.view._cells
        before = len(app.layout.get("panes") or ())
        app.send_cmd("split", orient="lr")
        assert await wait_until(pilot, lambda: len(app.layout.get("panes") or ()) == before + 1)
    await _with_app(body, old_server=True)


async def test_late_advert_is_ignored_and_reconnect_relistens():
    async def body(app, pilot, srv):
        assert app.server_knows("split")
        # 첫 프레임이 아닌 광고(옛 중간 서버가 흘린 상류의 것일 수 있다)는 버린다.
        app._dispatch({"t": "server_caps", "actions": [FUTURE]})
        assert not app.server_knows(FUTURE), "첫 프레임이 아닌 광고를 받아들였다"
        assert app.server_knows("split")
        # 재접속 hello 는 들은 것을 버리고 다음 첫 프레임을 다시 듣는다.
        app._hello_msg()
        assert app.server_caps is None and not app.server_knows("split")
        app._dispatch({"t": "server_caps", "actions": ["split"]})
        assert app.server_knows("split")
        # 첫 프레임이 광고가 아니면(옛 서버) 창이 닫히고, 늦은 광고는 버린다.
        app._hello_msg()
        app._dispatch({"t": "pong", "ts": None})
        app._dispatch({"t": "server_caps", "actions": ["split"]})
        assert app.server_caps is None
    await _with_app(body)


# ── 페더레이션: 상류의 광고는 흡수만 한다 ─────────────────────────────────────
async def test_upstream_advert_is_absorbed_not_relayed():
    from pytmuxlib.model import ClientConn
    from pytmuxlib.serverremote import RemoteLink
    srv, task, sock = await server_only()
    try:
        sess = srv.ensure_default_session(80, 24)
        reader = asyncio.StreamReader()
        reader.feed_data(frame_msg({"t": "server_caps", "actions": ["split", FUTURE],
                                    "caps": []}))
        reader.feed_data(frame_msg({"t": "bye"}))     # 고의 해제 — 재연결을 안 건다
        reader.feed_eof()
        link = RemoteLink("hostX", reader, SimpleNamespace(close=lambda: None))
        srv._remotes_dict()["hostX"] = link
        client = ClientConn(None)
        client.session = sess
        client.remote_view = "hostX"
        srv.clients.append(client)
        sent = []

        async def _capture(c, frames):
            sent.append(list(frames))
            return True

        async def _noop_full(c, **_kw):
            return None
        srv._send_frames_to = _capture
        srv._send_full = _noop_full
        await srv._remote_reader(link)

        assert link.server_caps == frozenset({"split", FUTURE})
        relayed = [f for frames in sent for f in frames if b'"server_caps"' in f]
        assert not relayed, "상류의 광고를 보는 클라에게 흘렸다"
    finally:
        await teardown(srv, task, sock)


async def test_remote_copy_takes_its_place_in_this_clients_copy_order():
    """상류는 자기 연결에만 순번을 남긴다 — 원격 드래그 복사도 여기 사용자의 순번을 받아야 먼저 요청한
    로컬 복사가 뒤늦게 덮지 않고, 거꾸로 늦은 원격 회신도 새 로컬 복사를 못 덮는다."""
    import json
    from pytmuxlib.model import ClientConn
    from pytmuxlib.serverremote import RemoteLink
    srv, task, sock = await server_only()
    try:
        sess = srv.ensure_default_session(80, 24)
        client = ClientConn(None)
        client.session = sess
        srv.clients.append(client)
        got = []

        async def _frames(c, frames):
            got.extend(m.get("text") for m in (json.loads(f[4:]) for f in frames)
                       if m["t"] == "selection")
            return True

        async def _nothing(*_a, **_kw):
            return None

        async def _direct(c, msg):
            got.append(msg["data"])
        srv._send_frames_to, srv._send_to = _frames, _direct
        srv._send_full = srv._link_write = _nothing
        for remote_first in (False, True):
            got.clear()
            reader = asyncio.StreamReader()
            link = RemoteLink("hostX", reader, SimpleNamespace(close=lambda: None))
            srv._remotes_dict()["hostX"] = link
            client.remote_view = "hostX"
            local = None if remote_first else srv._copy_order(client)
            assert srv.remote_relay(client, {"t": "cmd", "action": "copy_range"})
            if remote_first:
                local = srv._copy_order(client)
                await srv._send_plugin_screen_response(
                    client, sess, {}, {"t": "clipboard", "data": "local"}, local)
            reader.feed_data(frame_msg({"t": "selection", "text": "remote", "_req_token": id(client)}))
            reader.feed_data(frame_msg({"t": "bye"}))
            reader.feed_eof()
            await srv._remote_reader(link)
            if not remote_first:
                await srv._send_plugin_screen_response(
                    client, sess, {}, {"t": "clipboard", "data": "local"}, local)
            assert got == (["local", ""] if remote_first else ["remote"]), got
    finally:
        await teardown(srv, task, sock)
