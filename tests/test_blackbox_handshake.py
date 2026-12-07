"""핸드셰이크·단발 요청의 **블랙박스** 짝(pytmux-780 · 영역 ⑥ «첫 프레임 계약»).

짝지은 프로세스 안 시험:
  · `test_security_runtime.py` · `test_redteam.py` — `handle_client` 에 가짜 reader/writer 를 물려
    비-dict 첫 프레임·잘못된 caps·토큰 누락을 먹이고 서버 객체의 상태를 본다.
  · `test_server.py` 의 `handle_control` 직접 호출 시험들 — 반환 문자열만 본다.
여기서는 같은 약속을 **소켓에서 보이는 것**으로만 잰다(서버 객체를 만들지 않는다). 다른 언어의 서버가
같은 자리에 꽂혀도 이 표를 그대로 만족해야 한다:

  ⑴ 다른 `proto` 의 hello 는 `{"t":"error","error":"proto_mismatch","server_proto":<int>}` 로
     **이름을 대고** 거절되고 연결이 닫힌다 — layout 은 없다.
  ⑵ 토큰 칸이 **아예 없는** hello 는 `auth_failed` 로 거절된다(틀린 토큰은 `test_blackbox_endpoint`).
  ⑶ hello 가 아닌 첫 프레임(비-dict JSON · 모르는 `t`)은 아무것도 붙이지 않고 닫힌다. 서버는 산다.
  ⑷ 해시 못 하는 항목이 섞인 `caps` 는 걸러질 뿐 attach 를 죽이지 않는다(검수 2026-07-27f).
  ⑸ 단발 `control` 은 `{"t":"ok","result":...}` 하나로 답하고 닫으며, 상태를 바꾼 명령이면 붙어
     있는 클라에 full 재동기(새 layout)를 **방송**한다. 모르는 명령은 `unknown: <명령>` 이다.
  ⑹ 단발 `list` 는 세션마다 `{name, windows, panes}` 를 세어 답하고 닫는다(`pytmux ls` 의 와이어).

뮤테이션 반증: `scripts/blackbox_mutants.py` 의 `hs-proto-ignored` · `hs-no-auth` · `hs-any-first-frame`
· `hs-caps-unfiltered` · `hs-control-no-broadcast` · `hs-list-miscount`.
"""
import time

import harness  # noqa: F401 (경로 설정)
from blackbox_cmd import WIRE_PROTO, cmd_server, last, ready, wait_after


def _types(msgs):
    return [m.get("t") for m in msgs]


async def _oneshot(bb, first, timeout=15.0):
    """첫 프레임 하나를 보내고 서버가 닫을 때까지 받은 것을 돌려준다(닫지 않으면 실패).

    layout 이 오면(= 세션이 붙었다) 닫히기를 더 기다리지 않고 곧장 실패한다 — 단발·거절 연결에는
    어느 경우에도 layout 이 없어야 하고, 붙어 버린 연결은 서버가 닫지 않으니 시한까지 기다릴 까닭이 없다."""
    c = await bb.connect_raw(first)
    end = time.monotonic() + timeout
    while not c.eof and time.monotonic() < end and "layout" not in _types(c.seen):
        await c.pump(0.2)
    await c.pump(0)
    assert "layout" not in _types(c.seen), (
        f"단발/거절이어야 할 첫 프레임에 세션이 붙었다: first={first!r} 받은 것={_types(c.seen)[:8]}")
    assert c.eof, f"서버가 단발 연결을 닫지 않았다: first={first!r} 받은 것={_types(c.seen)}"
    return c.seen


async def test_a_hello_from_another_protocol_version_is_refused_by_name():
    async with cmd_server() as bb:
        tok = bb.read_token()
        got = await _oneshot(bb, {"t": "hello", "proto": WIRE_PROTO + 1000, "cols": 80, "rows": 24,
                                  "token": tok})
        assert "layout" not in _types(got), f"다른 proto 의 hello 가 붙었다: {_types(got)}"
        err = last(got, "error")
        assert err is not None and err.get("error") == "proto_mismatch", (
            "다른 proto 에 proto_mismatch 로 답하지 않았다", got)
        assert err.get("server_proto") == WIRE_PROTO, ("server_proto 가 서버 버전이 아니다", err)
        c = await bb.connect()                  # 거절 뒤에도 서버는 산다
        await ready(c)


async def test_a_hello_without_a_token_is_refused():
    async with cmd_server() as bb:
        got = await _oneshot(bb, {"t": "hello", "proto": WIRE_PROTO, "cols": 80, "rows": 24})
        assert "layout" not in _types(got), f"토큰 없는 hello 가 붙었다: {_types(got)}"
        err = last(got, "error")
        assert err is not None and err.get("error") == "auth_failed", (
            "토큰 없는 hello 에 auth_failed 로 답하지 않았다", got)
        c = await bb.connect()
        await ready(c)


async def test_a_first_frame_that_is_not_hello_attaches_nothing():
    async with cmd_server() as bb:
        tok = bb.read_token()
        for first in ([1, 2, 3], "hello", {"t": "no_such_kind_pbb780", "token": tok,
                                           "proto": WIRE_PROTO, "cols": 80, "rows": 24}):
            got = await _oneshot(bb, first)
            assert not [t for t in _types(got) if t in ("layout", "status", "screen")], (
                f"hello 가 아닌 첫 프레임 {first!r} 에 세션이 붙었다: {_types(got)}")
        c = await bb.connect()
        await ready(c)
        st = await c.wait_for(lambda m: m.get("t") == "status", 10)
        assert st is not None and len(st.get("windows") or []) == 1, (
            "거절된 첫 프레임들이 세션/탭을 만들었다", st)


async def test_unhashable_caps_are_filtered_and_the_attach_lives():
    async with cmd_server() as bb:
        c = await bb.connect(caps=[{"a": 1}, ["x"], 3, "no_such_cap_pbb780"])
        first = await c.wait_for(lambda m: m.get("t") == "layout", 20)
        assert first is not None, f"해시 못 하는 caps 항목에 attach 가 죽었다: {_types(c.seen)}"
        await c.send({"t": "ping", "ts": 11})
        pong = await c.wait_for(lambda m: m.get("t") == "pong", 5)
        assert pong is not None and pong.get("ts") == 11, "잘못된 caps 뒤 연결이 죽었다"


async def test_control_replies_once_and_broadcasts_a_state_change():
    async with cmd_server() as bb:
        tok = bb.read_token()
        a = await bb.connect()
        await ready(a)
        st = await a.wait_for(lambda m: m.get("t") == "status", 10)
        assert st is not None and isinstance(st.get("single_border"), bool), st
        want = not st["single_border"]          # 기본값을 가정하지 않고 지금 값의 반대로 뒤집는다

        # single-border 는 스스로 방송하지 않는 옵션이다. 값 자체는 status 차분으로도 흘러가지만,
        # 그 옵션이 바꾸는 **격자**(패널 하나에도 테두리 → layout.bordered)는 full 재동기로만 간다 —
        # 붙은 클라가 새 layout 을 받는 길은 control 의 «상태를 바꿨으면 모든 클라에 재동기» 하나뿐이다.
        mark = len(a.seen)
        got = await _oneshot(bb, {"t": "control", "line": "single-border " + ("on" if want else "off"),
                                  "token": tok})
        assert _types(got) == ["ok"] and got[0].get("result") == "ok", (
            "control single-border 의 회신이 ok 하나가 아니다", got)
        lay = await wait_after(a, mark, lambda m: m.get("t") == "layout"
                               and m.get("bordered") is want, 15)
        assert lay is not None, (f"control 로 테두리 옵션을 바꾼 뒤 붙어 있던 클라에 새 layout 이 안 왔다: "
                                 f"{_types(a.seen[mark:])[:12]}")
        on = await wait_after(a, mark, lambda m: m.get("t") == "status"
                              and m.get("single_border") is want, 10)
        assert on is not None, "control 로 바꾼 값이 status 에 안 실렸다"

        got = await _oneshot(bb, {"t": "control", "line": "no-such-cmd-pbb780", "token": tok})
        assert _types(got) == ["ok"] and got[0].get("result") == "unknown: no-such-cmd-pbb780", got


async def test_list_counts_sessions_windows_and_panes():
    async with cmd_server() as bb:
        tok = bb.read_token()
        a = await bb.connect()
        await ready(a)
        await a.send({"t": "cmd", "action": "split", "orient": "lr"})
        two = await a.wait_for(lambda m: m.get("t") == "layout" and len(m.get("panes", [])) == 2, 15)
        assert two is not None, "split 뒤 패널 둘 layout 이 안 왔다"
        mark = len(a.seen)
        await _oneshot(bb, {"t": "control", "line": "new-window", "token": tok})
        assert await wait_after(a, mark, lambda m: m.get("t") == "status"
                                and len(m.get("windows") or []) == 2, 15) is not None
        st = last(a.seen, "status")

        got = await _oneshot(bb, {"t": "list", "token": tok})
        assert _types(got) == ["list"], f"list 회신이 list 하나가 아니다: {_types(got)}"
        sessions = got[0].get("sessions")
        assert sessions == [{"name": st.get("session"), "windows": 2, "panes": 3}], (
            "list 가 세션·탭·패널을 바로 세지 않았다", sessions)
