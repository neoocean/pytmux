"""입력 → 상태 — 사용자가 친 키가 서버 상태(`status`)에 남는 자리를 소켓에서 잰다(블랙박스).

  · 셸 패널(Claude 아님)에 친 명령 줄은 Enter 에서 `status.panes_claude[].prompt` 로 확정된다
    (정본 `claude.server_input` → `_track_prompt` — 모든 패널의 입력에서 프롬프트를 모은다).
    Rust 서버는 Claude 가 키를 안 쥔 패널의 키를 코어를 거치지 않는 빠른 길로 PTY 에 바로 써서,
    그 기록을 통째로 건너뛰었다(pytmux-1066 · 2026-12-25 동등성 대조 pytmux-1064·1067).
  · 한 입력 프레임에 다 실려 오든 여러 프레임에 나뉘어 오든 같은 줄이 된다 — 클라는 키마다
    프레임 하나를 보내므로 «나뉜» 쪽이 실제 사용자의 모양이다.

표를 import 하지 않는다 — 두 서버 구현이 같은 시험을 통과해야 한다(`scripts/blackbox_servers.py`).
"""
import harness  # noqa: F401 (경로 설정)
from blackbox_cmd import ENTER, cmd_server, ready


def _prompt(c, pane=None):
    """받은 status 를 차례로 합쳐(부분 status 는 덮어쓴다) 그 패널의 `prompt` 를 돌려준다."""
    merged = {}
    for m in c.seen:
        if m.get("t") == "status":
            merged.update(m)
    rows = merged.get("panes_claude") or []
    for r in rows:
        if pane is None or r.get("id") == pane:
            return r.get("prompt")
    return None


async def _wait_prompt(c, want, timeout=15.0):
    for _ in range(int(timeout / 0.2)):
        if _prompt(c) == want:
            return True
        await c.pump(0.2)
    return _prompt(c) == want


async def test_a_command_typed_into_a_shell_pane_becomes_its_prompt():
    async with cmd_server() as bb:
        c = await bb.connect(cols=80, rows=24)
        await ready(c)
        await c.pump(0.5)
        await c.send_input("echo P1066A" + ENTER)
        assert await _wait_prompt(c, "echo P1066A"), f"prompt={_prompt(c)!r}"


async def test_keys_sent_one_frame_at_a_time_make_the_same_prompt():
    async with cmd_server() as bb:
        c = await bb.connect(cols=80, rows=24)
        await ready(c)
        await c.pump(0.5)
        for chunk in ("ec", "ho P10", "66B", "x\x7f", ENTER):   # 지우개(DEL)까지 셈한다
            await c.send_input(chunk)
            await c.pump(0.1)
        assert await _wait_prompt(c, "echo P1066B"), f"prompt={_prompt(c)!r}"


async def test_every_changed_command_is_sent_without_another_reason():
    """확정된 줄은 그 자체로 status 를 부른다 — 내장 명령(echo)은 전경도 탭 이름도 안 바꾸므로
    다른 계기에 얹혀 가지 못한다. 같은 줄을 되풀이하면 바뀐 것이 없다."""
    async with cmd_server() as bb:
        c = await bb.connect(cols=80, rows=24)
        await ready(c)
        for text in ("echo Q0", "echo Q1", "echo Q2"):
            await c.send_input(text + ENTER)
            assert await _wait_prompt(c, text), f"{text!r} 뒤 prompt={_prompt(c)!r}"
