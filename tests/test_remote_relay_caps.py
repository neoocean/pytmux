"""원격 보기 중 action 중계를 상류의 능력 광고로 거른다(pytmux/pytmux-875).

pytmux-865 가 넣은 서버 능력 광고(`server_caps`)를 페더레이션 너머로 잇는다. 계약 정본 =
`pytmuxlib/protocol.py` 의 «원격 보기의 실효 능력» 주석. 여기서 못박는 것:

  · 새 로컬 + 옛 상류(광고 없음): 광고 전부터 중계하던 action 은 종전대로 중계된다(대조군) ·
    그 뒤에 더한 action 은 **중계하지 않고** `rnotice.relay_unknown` 알림으로 답한다
    — 거르기 줄을 지우면 test_old_upstream_new_action_is_refused_with_a_notice 가 떨어진다
  · 새 로컬 + 새 상류(광고에 있음): 중계된다
  · 상류 광고에 그 action 이 없음: 옛 action 이라도 중계하지 않고 알린다
  · 로컬 탭의 action 은 종전 그대로(대조군)
  · 원격 보기 클라의 status 에 `view_lacks` 가 실리고(캐스케이드 합침 포함), 정본 클라의
    `server_knows` 가 그것을 뺀다

시험은 인프로세스 서버 하나 + 가짜 링크(상류 쪽 쓰기를 가로챈다)로 잰다 — 2-서버 E2E
(`test_remote.py`)는 Windows 에서 건너뛰므로 판정을 거기에만 두지 않는다.
"""
import asyncio
from types import SimpleNamespace

import harness
from harness import make_app, server_only, teardown, wait_until
from pytmuxlib import serverio, serverremote
from pytmuxlib.model import ClientConn
from pytmuxlib.protocol import VIEW_LACKS_FIELD
from pytmuxlib.serverremote import RemoteLink

#: 광고 뒤에 중계 목록에 더해질 action 흉내(아직 어디에도 없는 이름).
FUTURE = "zz-future-relay"
HOST = "hostX"


def _new_upstream_caps(extra=()):
    """새 상류의 광고 — 이 판 서버가 싣는 그대로 + 더한 이름."""
    return frozenset(serverio.server_caps_msg()["actions"]) | frozenset(extra)


def _with_future_relay():
    """중계 목록에 FUTURE 를 더한 구간(serverio 는 이름을 import 해 쓰므로 두 모듈 다)."""
    relay = set(serverremote._REMOTE_RELAY_ACTIONS) | {FUTURE}
    return _Both(harness.patched(serverio, _REMOTE_RELAY_ACTIONS=relay),
                 harness.patched(serverremote, _REMOTE_RELAY_ACTIONS=relay))


class _Both:
    def __init__(self, *cms):
        self.cms = cms

    def __enter__(self):
        for cm in self.cms:
            cm.__enter__()

    def __exit__(self, *exc):
        for cm in reversed(self.cms):
            cm.__exit__(*exc)


async def _fixture(srv, caps):
    """세션 + 링크(상류 광고 = caps) + 그 링크를 보는 클라. 상류로 쓴 것과 클라가 받은 것을 모은다."""
    sess = srv.ensure_default_session(80, 24)
    link = RemoteLink(HOST, asyncio.StreamReader(), SimpleNamespace(close=lambda: None))
    link.server_caps = caps
    srv._remotes_dict()[HOST] = link
    client = ClientConn(None)
    client.session = sess
    client.remote_view = HOST
    upstream, sent = [], []

    async def _done():
        return None

    def _capture_link(_link, msg):
        # 호출 순간에 적는다 — `remote_relay` 가 이 코루틴을 `_spawn` 에 넘기므로 태스크가 돌 틈을
        # 기다릴 필요가 없다(고정 대기 없이 · tests/test_wait_convention.py).
        upstream.append(msg)
        return _done()

    async def _capture_send(_c, obj):
        sent.append(obj)
        return True

    async def _noop_full(_c, **_kw):
        return None
    srv._link_write = _capture_link
    srv._send_to = _capture_send
    srv._send_full = _noop_full
    return SimpleNamespace(sess=sess, link=link, client=client, upstream=upstream, sent=sent)


async def _cmd(srv, fx, action, **extra):
    fx.upstream.clear()
    fx.sent.clear()
    await srv._handle_cmd(fx.client, {"t": "cmd", "action": action, **extra})
    return [m.get("action") for m in fx.upstream]


def _notices(fx, key="rnotice.relay_unknown"):
    return [m for m in fx.sent if isinstance(m, dict) and m.get("key") == key]


def _panes(sess):
    return sum(len(t.window.panes()) for t in sess.tabs)


# ── 중계 판정 ────────────────────────────────────────────────────────────────
async def test_old_upstream_still_gets_the_actions_relayed_before_caps():
    """대조군: 광고 없는 옛 상류도 광고 전부터 중계하던 action 은 안다고 본다 — 종전 그대로."""
    srv, task, sock = await server_only()
    try:
        fx = await _fixture(srv, None)
        before = _panes(fx.sess)
        assert await _cmd(srv, fx, "split", direction="h") == ["split"]
        assert not _notices(fx)
        assert _panes(fx.sess) == before, "중계한 split 이 로컬 트리를 건드렸다"
        assert serverremote._RELAY_ACTIONS_BEFORE_CAPS <= serverremote._REMOTE_RELAY_ACTIONS
    finally:
        await teardown(srv, task, sock)


async def test_old_upstream_new_action_is_refused_with_a_notice():
    """새 로컬 + 옛 상류: 광고 뒤에 더한 중계 action 은 중계하지 않고 알린다(조용히 버리지 않는다)."""
    srv, task, sock = await server_only()
    try:
        with _with_future_relay():
            fx = await _fixture(srv, None)
            before = _panes(fx.sess)
            assert await _cmd(srv, fx, FUTURE) == [], "옛 상류에 모르는 action 을 중계했다"
            got = _notices(fx)
            assert len(got) == 1, fx.sent
            assert got[0]["kw"] == {"target": HOST, "action": FUTURE}, got[0]
            assert got[0].get("sev") == "warn"
            assert _panes(fx.sess) == before
            assert fx.client.remote_view == HOST, "거절이 원격 보기를 풀었다"
    finally:
        await teardown(srv, task, sock)


async def test_new_upstream_that_advertises_the_action_gets_it_relayed():
    """새 로컬 + 새 상류(광고에 있음): 중계된다 · 알림 없음."""
    srv, task, sock = await server_only()
    try:
        with _with_future_relay():
            fx = await _fixture(srv, _new_upstream_caps({FUTURE}))
            assert await _cmd(srv, fx, FUTURE) == [FUTURE]
            assert await _cmd(srv, fx, "split", direction="h") == ["split"]
            assert not _notices(fx)
    finally:
        await teardown(srv, task, sock)


async def test_upstream_advert_lacking_the_action_refuses_it():
    """상류 광고에 그 action 이 없음: 광고 전부터 중계하던 것이라도 광고가 우선이다."""
    srv, task, sock = await server_only()
    try:
        fx = await _fixture(srv, _new_upstream_caps() - {"rename_window"})
        assert await _cmd(srv, fx, "rename_window", name="X") == []
        assert [n["kw"]["action"] for n in _notices(fx)] == ["rename_window"]
        assert await _cmd(srv, fx, "set_pane_title", title="Y") == ["set_pane_title"]
    finally:
        await teardown(srv, task, sock)


async def test_local_tab_actions_are_unchanged():
    """대조군: 로컬 탭을 보는 중이면 상류의 광고와 무관하게 종전 그대로 로컬에서 돈다."""
    srv, task, sock = await server_only()
    try:
        with _with_future_relay():
            fx = await _fixture(srv, None)
            fx.client.remote_view = None
            before = _panes(fx.sess)
            assert await _cmd(srv, fx, "split", direction="h") == []
            assert _panes(fx.sess) == before + 1, "로컬 split 이 안 돌았다"
            assert await _cmd(srv, fx, FUTURE) == []      # 표에 없는 action — 종전대로 무시
            assert not _notices(fx)
    finally:
        await teardown(srv, task, sock)


# ── 보는 클라에게 알리는 실효 능력(status `view_lacks`) ──────────────────────
async def test_viewer_status_carries_view_lacks():
    srv, task, sock = await server_only()
    try:
        with _with_future_relay():
            fx = await _fixture(srv, None)
            fx.link.last_status = {"t": "status", "windows": []}
            st = srv._status_msg(fx.sess, client=fx.client)
            # 광고 뒤에 더한 중계 action 전부(실제 것 — `ime-fix` · pytmux-961 — 와 FUTURE).
            later = serverremote._REMOTE_RELAY_ACTIONS - serverremote._RELAY_ACTIONS_BEFORE_CAPS
            assert {FUTURE, "ime-fix"} <= later
            checks = {"ime-fix-check-left", "ime-fix-check-prompt"}
            assert st[VIEW_LACKS_FIELD] == sorted(later | checks), st.get(VIEW_LACKS_FIELD)
            # 상류가 ime-fix 만 지원하면 추가 화면 검사의 능력만 빠진다.
            fx.link.server_caps = _new_upstream_caps({FUTURE}) - checks
            st = srv._status_msg(fx.sess, client=fx.client)
            assert st[VIEW_LACKS_FIELD] == sorted(checks)
            fx.link.server_caps |= checks
            st = srv._status_msg(fx.sess, client=fx.client)
            assert VIEW_LACKS_FIELD not in st
            # 캐스케이드 — 상류가 제 status 에 실은 목록을 합친다. 조각 status 는 안 건드리고,
            # 탭 목록이 실린 온전한 status 에서 칸이 빠지면 비운다.
            up = {"t": "status", "windows": [], VIEW_LACKS_FIELD: ["deep", 7]}
            srv._absorb_upstream_view_lacks(fx.link, up)
            assert VIEW_LACKS_FIELD not in up, "상류의 칸을 누적본에 흘렸다"
            assert srv._status_msg(fx.sess, client=fx.client)[VIEW_LACKS_FIELD] == ["deep"]
            srv._absorb_upstream_view_lacks(fx.link, {"t": "status", "gui_focus": {}})
            assert srv._status_msg(fx.sess, client=fx.client)[VIEW_LACKS_FIELD] == ["deep"]
            srv._absorb_upstream_view_lacks(fx.link, {"t": "status", "windows": []})
            assert VIEW_LACKS_FIELD not in srv._status_msg(fx.sess, client=fx.client)
            # 로컬 탭 status 에는 없다.
            fx.client.remote_view = None
            assert VIEW_LACKS_FIELD not in srv._status_msg(fx.sess, client=fx.client)
    finally:
        await teardown(srv, task, sock)


async def test_canonical_client_server_knows_follows_view_lacks():
    """정본 클라: 광고로 아는 이름도 원격 보기에서 빠졌다고 들으면 모른다고 답한다."""
    srv, task, sock = await server_only()
    app = make_app(sock)
    try:
        async with app.run_test(size=(100, 30)) as pilot:
            await wait_until(pilot, lambda: app.layout.get("panes"))
            await wait_until(pilot, lambda: app.server_caps is not None)
            assert app.server_knows("split")
            wins = [{"index": 0, "name": "t", "active": True}]
            app._dispatch({"t": "status", "windows": wins, VIEW_LACKS_FIELD: ["split"]})
            assert not app.server_knows("split"), "원격 보기에서 빠진 action 을 안다고 답한다"
            assert app.server_knows("kill_pane")
            app._dispatch({"t": "status", "gui_focus": {}})         # 조각 — 안 건드린다
            assert not app.server_knows("split")
            app._dispatch({"t": "status", "windows": wins})         # 로컬 탭 복귀 — 비운다
            assert app.server_knows("split")
    finally:
        await teardown(srv, task, sock)
