"""패널 출력은 그 세션에 붙은 **모든** 클라에 간다 — 블랙박스(pytmux-780).

짝지은 프로세스 안 시험: `test_server.py` 의 다중 클라 flush 시험들 — `pane.feed()` 로 바이트를 먹이고
`srv._flush_once()`·`ClientConn._sent_rows` 를 들여다본다. 여기서는 클라 둘을 실제로 붙이고 한 클라만
입력한다. 다른(수동) 클라는 아무것도 보내지 않았는데도 그 출력을 화면 프레임으로 받아야 한다 —
tmux 의 «같은 세션을 두 단말에서 본다» 계약이다. 수동 클라는 출력이 나기 **전에** 붙었으므로,
글을 받았다면 그것은 attach 스냅샷이 아니라 flush 방송이다.

뮤테이션 반증: `scripts/blackbox_mutants.py` 의 `broadcast-first-client-only`(flush 가 세션의 첫
클라에게만 화면을 보낸다).
"""
import sys

import harness  # noqa: F401 (경로 설정)
from blackbox_cmd import ENTER, cmd_server, last, ready, wait_text


def _print_line(a: str, b: str) -> str:
    return '"%s" -c "print(\'%s\'+\'%s\')"%s' % (sys.executable, a, b, ENTER)


async def test_pane_output_reaches_a_passive_client_on_the_same_session():
    async with cmd_server() as bb:
        typist = await bb.connect()
        await ready(typist)
        watcher = await bb.connect()
        await ready(watcher)
        lay = last(watcher.seen, "layout")
        pane = lay["panes"][0]["id"]
        assert pane == last(typist.seen, "layout")["panes"][0]["id"], "두 클라가 같은 패널을 안 본다"
        await typist.quiet(0.5)

        mark = len(watcher.seen)
        await typist.send_input(_print_line("PBB", "CAST4"))
        assert await wait_text(typist, "PBBCAST4", 20, pane), "입력한 클라에도 출력이 없다(시험 전제)"
        assert await wait_text(watcher, "PBBCAST4", 10, pane), (
            "수동 클라가 다른 클라의 셸 출력을 못 받았다. 받은 프레임: "
            f"{[m.get('t') for m in watcher.seen[mark:]]}")
        assert any(m.get("t") in ("screen", "screen-delta") for m in watcher.seen[mark:]), \
            "출력 뒤 수동 클라에 화면 프레임이 없다(시험이 공허)"
