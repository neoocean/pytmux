"""영역 ⑤ 리사이즈·window-size 의 **블랙박스** 짝(pytmux-780).

짝지은 프로세스 안 시험: `test_server.py` 의 window-size 시험들 — `srv._session_size(sess)` 를 직접
부르고 `ClientConn.cols/last_active` 를 손으로 세운다. 여기서는 클라 둘을 실제로 붙이고 **각자 받은
layout 의 cols/rows** 만 본다(tmux window-size 동형 계약):

  · 아무도 조작하지 않았으면 공유 격자는 **가장 작은** 클라에 맞는다(기본 focused → smallest 폴백).
  · `set_window_size largest` 면 가장 큰 클라에, `smallest` 면 가장 작은 클라에 맞고, 같은 세션의
    **모든** 클라가 새 크기의 layout 을 받는다.
  · `resize` 프레임은 그 클라의 크기를 바꾸고 공유 격자를 다시 잰다.

뮤테이션 반증: `scripts/blackbox_mutants.py` 의 `wsize-largest-ignored` · `wsize-resize-ignored`.
"""
import harness  # noqa: F401 (경로 설정)
from blackbox_cmd import cmd_server, last, ready, wait_after


def _size(m):
    return (m.get("cols"), m.get("rows"))


async def _both_get(clients, cols, rows, marks, timeout=10):
    for name, c in clients.items():
        got = await wait_after(c, marks[name], lambda m: m.get("t") == "layout"
                               and _size(m) == (cols, rows), timeout)
        assert got is not None, (
            f"{name} 이 {cols}x{rows} layout 을 못 받았다. 받은 layout: "
            f"{[_size(m) for m in c.seen[marks[name]:] if m.get('t') == 'layout']}")


async def test_window_size_rule_picks_the_shared_grid_for_every_client():
    async with cmd_server() as bb:
        big = await bb.connect(cols=100, rows=30)
        await ready(big)
        small = await bb.connect(cols=80, rows=24)
        await ready(small)
        both = {"big": big, "small": small}
        # 아무 조작 전: 작은 쪽에 맞는다. 늦게 붙은 small 이 들어오며 big 도 다시 받는다.
        await _both_get(both, 80, 24, {"big": 0, "small": 0})

        marks = {k: len(c.seen) for k, c in both.items()}
        await big.send({"t": "cmd", "action": "set_window_size", "value": "largest"})
        await _both_get(both, 100, 30, marks)
        st = last(big.seen, "status")
        assert st and st.get("window_size") == "largest", st and st.get("window_size")

        marks = {k: len(c.seen) for k, c in both.items()}
        await big.send({"t": "cmd", "action": "set_window_size", "value": "smallest"})
        await _both_get(both, 80, 24, marks)


async def test_a_resize_frame_regrids_the_session():
    async with cmd_server() as bb:
        a = await bb.connect(cols=100, rows=30)
        await ready(a)
        b = await bb.connect(cols=80, rows=24)
        await ready(b)
        both = {"a": a, "b": b}
        await a.send({"t": "cmd", "action": "set_window_size", "value": "largest"})
        await _both_get(both, 100, 30, {"a": 0, "b": 0})

        marks = {k: len(c.seen) for k, c in both.items()}
        await b.send({"t": "resize", "cols": 120, "rows": 40})
        await _both_get(both, 120, 40, marks)

        marks = {k: len(c.seen) for k, c in both.items()}
        await b.send({"t": "resize", "cols": 90, "rows": 26})
        await _both_get(both, 100, 30, marks)
