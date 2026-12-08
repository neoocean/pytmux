"""영역 ③ 페더레이션 attach/detach·재연결의 **블랙박스** 짝(pytmux-780).

짝지은 프로세스 안 시험: `test_remote.py`(두 서버를 한 프로세스에 띄우고 `srv._remotes_dict()`·
`link.last_status` 를 단언) · `test_fuzz_nest_egress.py`(`_nest_do_attach` 직접 호출).
여기서는 서버 **둘을 별 프로세스로** 띄운다 — 같은 홈의 이름 붙은 엔드포인트 두 개(`default`·`up`).
ssh 는 쓰지 않는다: `remote_attach` 의 `endpoint` 갈래(같은 상자 직결)가 같은 업스트림 클라
코드(hello·status 병합·재연결 루프)를 탄다.

  ⑴ attach 하면 요청 클라가 `rnotice.attach_merged` 를 받고, status 의 탭 목록에 `remote: true`
     탭이 생긴다. detach 하면 그 탭이 사라진다.
  ⑵ 업스트림이 **질서 없이** 죽었다가(pid 로 강제 종료 = 크래시·단절) 다시 서면 자동 재연결이
     `rnotice.reconnected` 를 알리고 원격 탭이 돌아온다. (`kill-server` 는 업스트림이 `bye` 를
     보내는 «고의 해제» 라 재연결하지 않는 것이 계약이다 — 그래서 여기서는 쓰지 않는다.)

뮤테이션 반증: `scripts/blackbox_mutants.py` 의 `fed-detach-noop` · `fed-no-reconnect`.
"""
import harness  # noqa: F401 (경로 설정)
from blackbox_cmd import cmd_server, last, ready


def _remote_tabs(msg):
    return [w for w in (msg or {}).get("windows", []) if w.get("remote")]


async def _status_with(c, pred, timeout):
    """`pred(status)` 가 참인 **가장 최근** status 를 기다린다."""
    mark = len(c.seen)
    got = await c.wait_for(lambda m: m.get("t") == "status" and pred(m), timeout)
    if got is None:
        st = last(c.seen[mark:], "status") or last(c.seen, "status")
        raise AssertionError("기다린 status 가 안 왔다. 마지막 status 탭: %r"
                             % [(w.get("name"), w.get("remote")) for w in (st or {}).get("windows", [])])
    return got


async def _attach(c, up):
    mark = len(c.seen)
    await c.send({"t": "cmd", "action": "remote_attach", "endpoint": up})
    note = await c.wait_for(lambda m: m.get("t") == "notice" and str(m.get("key", "")).startswith(
        "rnotice.attach"), 20)
    assert note is not None, "attach 결과 notice 가 안 왔다: %r" % [m.get("t") for m in c.seen[mark:]]
    assert note.get("key") == "rnotice.attach_merged", note
    return await _status_with(c, lambda m: _remote_tabs(m), 15)


async def test_attach_merges_remote_tabs_and_detach_removes_them():
    async with cmd_server() as bb:
        up = await bb.start_peer("up")
        c = await bb.connect()
        await ready(c)
        st = last(c.seen, "status")
        assert st is not None and not _remote_tabs(st), "attach 전인데 원격 탭이 있다"

        st = await _attach(c, up)
        assert len(_remote_tabs(st)) == 1, st["windows"]

        c.seen.clear()
        await c.send({"t": "cmd", "action": "remote_detach", "host": up})
        await _status_with(c, lambda m: not _remote_tabs(m), 15)
        await c.quiet(1.0)
        assert not _remote_tabs(last(c.seen, "status")), "detach 뒤 원격 탭이 다시 나타났다"


async def test_an_upstream_crash_is_followed_by_automatic_reconnect():
    # 재연결 시도 중 업스트림이 아직 안 섰으면 `remote_attach(...)`·`remote_reader(...)` 진단이
    # 트레이스백과 함께 남는다 — 설계된 경로라 그 라벨만 좁게 허용한다.
    async with cmd_server(allow_errors=("remote_",)) as bb:
        up = await bb.start_peer("up")
        c = await bb.connect()
        await ready(c)
        await _attach(c, up)

        c.seen.clear()
        assert bb.kill_hard(up), "업스트림 pid 를 못 쐈다"
        await _status_with(c, lambda m: not _remote_tabs(m), 20)

        await bb.start_peer("up")
        note = await c.wait_for(lambda m: m.get("t") == "notice"
                                and m.get("key") in ("rnotice.reconnected", "rnotice.reconnect_giveup"), 40)
        assert note is not None and note.get("key") == "rnotice.reconnected", (
            "업스트림이 다시 섰는데 자동 재연결이 안 됐다", note)
        await _status_with(c, lambda m: _remote_tabs(m), 15)
