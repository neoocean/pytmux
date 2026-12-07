"""영역 ② 엔드포인트 게시·퇴거의 **블랙박스** 짝(pytmux-780).

짝지은 프로세스 안 시험:
  · `test_server_endpoint_owner.py` — `_publish_server_pid`·`_evict_previous_owner`·`_finish_eviction` 를
    서버 객체 위에서 부른다.
  · `test_endpoint_keeper.py` — `_keep_endpoint_files` 를 직접 부른다.
여기서는 그 결과를 **상태 디렉터리의 게시 파일과 소켓**으로만 잰다:

  ⑴ 도는 서버는 엔드포인트에 자기 pid·토큰을 게시하고, 그 토큰을 가진 hello 에만 layout 을 준다.
  ⑵ 앞 주인이 도달 불가가 된 엔드포인트(포트파일/소켓 파일이 사라짐)에 두 번째 서버를 띄우면
     **앞 주인이 사라진다** — 한 엔드포인트에 서버는 하나(pytmux-435). 이것이 pytmux-508 사고에서
     거꾸로 물린 그 메커니즘이다(그때는 시험 서버가 라이브 엔드포인트의 새 주인이 됐다).
  ⑶ 토큰·pid 파일이 지워진 뒤 인증 실패가 오면 서버가 **같은 토큰**을 다시 게시한다(pytmux-543).

뮤테이션 반증: `scripts/blackbox_mutants.py` 의 `endpoint-publish-pid` · `endpoint-no-evict` ·
`endpoint-no-heal`.
"""
import asyncio
import os
import time

import harness  # noqa: F401 (경로 설정)
from blackbox_cmd import IS_WINDOWS, cmd_server, ready


async def _poll(cond, timeout=15.0, step=0.2):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        await asyncio.sleep(step)
    return bool(cond())


async def test_a_running_server_publishes_its_pid_and_token():
    async with cmd_server() as bb:
        pid = bb.published_pid()
        assert pid is not None, f"pid 파일이 없다: {bb.pidfile()}"
        assert bb.alive(pid), f"게시된 pid {pid} 가 살아 있지 않다"
        tok = bb.read_token()
        assert tok, f"토큰 파일이 없다: {bb.token_file()}"

        good = await bb.connect(token=tok)
        await ready(good)

        bad = await bb.connect(token="0" * len(tok))
        got = await bad.wait_for(lambda m: m.get("t") in ("error", "layout"), 10)
        assert got is not None and got.get("t") == "error" and got.get("error") == "auth_failed", (
            "틀린 토큰에 auth_failed 가 아니었다", got)


async def test_a_second_owner_evicts_the_first():
    async with cmd_server() as bb:
        old = bb.published_pid()
        assert old and bb.alive(old), old
        # 앞 주인을 도달 불가로 만든다 — 사용자 상자에서 정리 작업이 포트파일/소켓을 지운 것과 같다.
        os.unlink(bb.portfile() if IS_WINDOWS else bb.endpoint)

        r = await bb.cli("start-server")
        assert r.returncode == 0, (r.returncode, r.stdout, r.stderr)
        bb.note_pids()
        new = bb.published_pid()
        assert new and new != old, ("두 번째 서버가 자기 pid 를 게시하지 않았다", old, new)
        gone = await _poll(lambda: not bb.alive(old), timeout=20)
        assert gone, f"앞 주인 pid {old} 가 새 주인(pid {new}) 기동 뒤에도 살아 있다 — 엔드포인트에 서버가 둘"
        assert bb.alive(new), "새 주인이 죽었다"
        c = await bb.connect()
        await ready(c)


async def test_deleted_token_is_republished_with_the_same_value():
    async with cmd_server() as bb:
        tok = bb.read_token()
        assert tok
        for p in (bb.token_file(), bb.pidfile()):
            os.unlink(p)
        assert bb.read_token() is None and bb.published_pid() is None

        # 지워진 토큰을 모르는 클라가 붙으려 한다 → auth_failed → 서버의 자가 점검.
        probe = await bb.connect(token="")
        await probe.wait_for(lambda m: m.get("t") == "error", 10)
        ok = await _poll(lambda: bb.read_token() is not None, timeout=15)
        assert ok, "인증 실패 뒤에도 토큰 파일이 다시 게시되지 않았다"
        assert bb.read_token() == tok, "다시 게시된 토큰이 처음 값과 다르다(붙어 있던 클라가 끊긴다)"
        assert bb.published_pid() is not None, "pid 파일이 다시 게시되지 않았다"
        c = await bb.connect(token=tok)
        await ready(c)
