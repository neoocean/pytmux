"""서버 능력 광고(`server_caps`) — 블랙박스(pytmux-1043 · 두 서버가 같은 시험을 받는다).

짝지은 프로세스 안 시험: `test_server_caps.py` — `serverio.server_caps_msg()` 를 직접 부르고
`running_server()` 로 프로세스 안 서버에 붙어 첫 프레임을 본다. 여기서는 서버를 **별 프로세스**로
띄우고 소켓으로 받은 것만 본다. 서버 구현(`PYTMUX_SERVER_BIN`)이 바뀌어도 이 표는 같아야 한다:

  ⑴ 받아들인 hello 의 **첫 프레임**이 `server_caps` 다 — 그 뒤가 full 재동기(layout…)이고,
     광고는 연결마다 한 번이다(클라는 첫 프레임일 때만 듣는다 · `protocol.py` «서버 능력 광고»).
  ⑵ `actions` 는 **정렬된** 문자열 목록(겹침 없음)이고, 정본이 광고하는 것(GUI 픽스처
     `server_caps.json` 의 `frame`) **밖의 이름을 싣지 않는다**. 정본 서버는 픽스처와 **같다**.
     다른 구현은 아직 안 옮긴 action 을 뺄 수 있다 — 클라는 그것을 «이 서버는 모른다» 로 다룬다.
     그 빠진 것은 아래 `NOT_YET` 에 **이름으로** 적힌 것뿐이어야 한다(조용히 줄어들지 않는다).
  ⑶ 거절된 hello(다른 proto)에는 광고가 없다 — 붙지 못한 연결에 능력을 알리지 않는다.

못 옮긴 것(와이어로 못 잰다): 광고를 **표에서 파생**하는가(`test_advert_follows_a_new_table_row` —
명령 표를 프로세스 안에서 늘려 본다) · 정본 클라가 광고를 어떻게 쓰는가(Textual 앱 상태) ·
상류 광고를 흡수하고 중계하지 않는가(페더레이션 링크 객체를 직접 먹인다).
"""
import json
import os

import harness  # noqa: F401 (경로 설정)
from blackbox_cmd import WIRE_PROTO, cmd_server, ready

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_FIXTURE = os.path.join(_ROOT, "client", "crates", "proto", "tests", "fixtures", "server_caps.json")

#: 정본이 아닌 구현이 **아직 광고하지 않아도 되는** action — 이름으로 적는다(Rust 서버
#: `cmd/dispatch.rs` 의 `UNIMPLEMENTED` 와 같은 넷). 옮기면 여기서도 지운다.
#: (파일 관리자의 `request_mdir_*` 넷은 pytmux-1057 에서 여기서 빠졌다 — 은퇴 안내로 답하는 줄이라
#:  Rust 서버도 정본과 같이 받고 같이 광고한다.)
NOT_YET = frozenset({
    "request_nc_list", "request_nc_find", "request_p4_changes", "request_p4_describe",
})


def _canonical():
    with open(_FIXTURE, encoding="utf-8") as f:
        return json.load(f)["frame"]


async def test_the_advert_is_the_first_frame_and_comes_once():
    async with cmd_server() as bb:
        c = await bb.connect()
        await ready(c)
        types = [m.get("t") for m in c.seen]
        assert types and types[0] == "server_caps", f"첫 프레임이 능력 광고가 아니다: {types[:5]}"
        assert types.count("server_caps") == 1, f"광고가 한 번이 아니다: {types.count('server_caps')}"
        assert "layout" in types[1:], f"광고 뒤에 full 재동기가 없다: {types[:8]}"
        first = c.seen[0]
        assert "split" in first["actions"] and "remote_attach" in first["actions"], first["actions"][:10]
        # 두 번째 연결도 같은 광고를 받는다(연결마다 한 번 — 서버 상태에 따라 달라지지 않는다).
        d = await bb.connect()
        await ready(d)
        assert d.seen[0] == first, "두 연결의 광고가 다르다"


async def test_the_advert_names_only_canonical_actions_and_caps():
    want = _canonical()
    async with cmd_server() as bb:
        c = await bb.connect()
        await ready(c)
        got = c.seen[0]
        assert got.get("t") == "server_caps", got
        acts, caps = got.get("actions"), got.get("caps")
        assert isinstance(acts, list) and all(isinstance(a, str) for a in acts), acts
        assert acts == sorted(set(acts)), "actions 가 정렬된 집합이 아니다"
        assert isinstance(caps, list) and all(isinstance(a, str) for a in caps), caps
        extra = sorted(set(acts) - set(want["actions"]))
        assert not extra, f"정본이 광고하지 않는 action 을 광고한다: {extra}"
        assert not sorted(set(caps) - set(want["caps"])), f"정본에 없는 능력 낱말: {caps}"
        assert not set(caps) & set(acts), "능력 낱말이 action 이름과 겹친다"
        missing = set(want["actions"]) - set(acts)
        if bb.server_bin is None:
            # 정본 서버 — GUI 픽스처는 이 프레임 그대로다(픽스처가 낡으면 여기서 운다).
            assert got == want, (f"정본 서버의 광고가 픽스처와 다르다 — "
                                 f"빠짐 {sorted(missing)} · caps {caps} vs {want['caps']}")
        else:
            assert missing <= NOT_YET, (
                f"이름 없이 빠진 action 이 있다(NOT_YET 에 없다): {sorted(missing - NOT_YET)}")
            assert caps == want["caps"], f"능력 낱말이 정본과 다르다: {caps} vs {want['caps']}"


async def test_a_refused_hello_gets_no_advert():
    async with cmd_server() as bb:
        c = await bb.connect_raw({"t": "hello", "proto": WIRE_PROTO + 1000, "cols": 80, "rows": 24,
                                  "token": bb.read_token()})
        assert await c.wait_eof(15), "거절된 hello 의 연결이 닫히지 않았다"
        types = [m.get("t") for m in c.seen]
        assert "server_caps" not in types, f"붙지 못한 연결에 능력을 광고했다: {types}"
        assert "error" in types, f"거절인데 error 가 없다: {types}"
