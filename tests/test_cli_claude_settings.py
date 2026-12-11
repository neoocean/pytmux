"""헤드리스 CLI 로 Claude 설정 셋이 닿는다 — `pytmux cmd claude-auto-redraw` · `prompt-clear`(pytmux-926).

`:settings` 의 Claude 줄은 셋이다(`tooltable.TOOL_SETTINGS` · pytmux-882) — `claude-auto-yes` ·
`claude-auto-redraw` · `prompt-clear`. 종전 CLI 는 `claude-auto-yes` 만 알고 나머지 둘에
`unknown: …` 으로 답했다(B3 이전 HEAD 부터 같았다). 같은 부류의 옵션 셋 중 하나만 CLI 로 닿는
비대칭이라, 둘을 같은 표(`claude._CLI_TOGGLES` · `server_control`)에 더했다.

재는 것 — 답과 **서버 상태** 둘 다(답만 재면 셋터를 안 불러도 글자만 맞으면 통과한다):

- `claude-auto-redraw <off|idle|corruption|on>` → 그 모드로 답하고 `srv.claude_auto_redraw` 가 바뀐다.
  인자가 없으면 정본 명령처럼 다음 모드로 돈다(`set_claude_auto_redraw(None)`).
- `prompt-clear on|off` → `on`/`off` 로 답하고 **활성 패널**의 `prompt_clear_mode` 가 바뀐다.
- 진짜 제어 소켓(`launcher.control_request` — `pytmux cmd` 가 쓰는 그 함수)으로 한 번 더 왕복한다.
"""
import asyncio

import harness  # noqa: F401  (sys.path 주입)
from harness import server_only, teardown

from pytmuxlib import launcher


def _active_pane(srv):
    sess = next(iter(srv.sessions.values()))
    return sess.active_window.active_pane


async def test_claude_auto_redraw_answers_and_changes_the_server():
    srv, task, sock = await server_only()
    try:
        srv.new_session(80, 24)
        assert srv.handle_control("claude-auto-redraw idle") == "idle"
        assert srv.claude_auto_redraw == "idle"
        assert srv.handle_control("claude-auto-redraw corruption") == "corruption"
        assert srv.claude_auto_redraw == "corruption"
        assert srv.handle_control("claude-auto-redraw off") == "off"
        assert srv.claude_auto_redraw == "off"
        # `on` 은 정본 명령과 같이 idle 이다(`cmdmap.redraw_arg`).
        assert srv.handle_control("claude-auto-redraw on") == "idle"
        assert srv.claude_auto_redraw == "idle"
        # 무인자 = 다음 모드로 순환(정본 `:claude-auto-redraw` 와 같다).
        assert srv.handle_control("claude-auto-redraw") == "corruption"
        assert srv.claude_auto_redraw == "corruption"
        # 별칭도 같은 표다(`cmdmap` 의 `auto-redraw`).
        assert srv.handle_control("auto-redraw off") == "off"
        assert srv.claude_auto_redraw == "off"
    finally:
        await teardown(srv, task, sock)


async def test_prompt_clear_answers_and_changes_the_active_pane():
    srv, task, sock = await server_only()
    try:
        srv.new_session(80, 24)
        pane = _active_pane(srv)
        assert pane.prompt_clear_mode is False
        assert srv.handle_control("prompt-clear on") == "on"
        assert pane.prompt_clear_mode is True
        assert srv.handle_control("prompt-clear off") == "off"
        assert pane.prompt_clear_mode is False
        assert srv.handle_control("prompt-clear-mode on") == "on"
        assert pane.prompt_clear_mode is True
        # 무인자 = 뒤집기(셋터의 `value=None`).
        assert srv.handle_control("prompt-clear") == "off"
        assert pane.prompt_clear_mode is False
    finally:
        await teardown(srv, task, sock)


async def test_the_real_control_socket_reaches_both():
    """`pytmux cmd …` 가 쓰는 그 함수(`launcher.control_request`)로 진짜 소켓을 지난다."""
    srv, task, sock = await server_only()
    try:
        srv.new_session(80, 24)

        async def cmd(line):
            reply = await asyncio.to_thread(
                launcher.control_request, sock, {"t": "control", "line": line}, timeout=10)
            return (reply or {}).get("result")

        assert await cmd("claude-auto-redraw corruption") == "corruption"
        assert srv.claude_auto_redraw == "corruption"
        assert await cmd("prompt-clear on") == "on"
        assert _active_pane(srv).prompt_clear_mode is True
        # 대조군 — 표에 없는 이름은 여전히 unknown 이다(배선이 «아무거나 on» 이 아니다).
        assert (await cmd("claude-no-such-setting on")).startswith("unknown")
    finally:
        await teardown(srv, task, sock)
