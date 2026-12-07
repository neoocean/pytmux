"""pytmux-833 — 뒷탭 status 의 벨 표식(`windows[].bell` · `Tab.has_bell`)은 **파서가 실제로
실행한 BEL** 만 센다. 알림 경로(pytmux-788 · `Pane._on_bell`)와 같은 한 출처다.

종전에는 serverpty `_ingest_slice` 가 PTY 바이트 안의 `\\x07` 을 보고 `pane._bell` 을 세웠다 —
셸이 프롬프트마다 내는 `ESC]0;제목 BEL`(OSC 를 끝맺는 BEL)에도 켜져서, 그런 셸이 뒷탭에
있으면 프롬프트가 한 번 그려질 때마다 탭에 `!` 가 붙었다(거짓 양성).

되돌리면 실패해야 하는 오라클:
  · 바이트 검사(`b"\\x07" in data`)를 되살리면 → test_title_osc_does_not_flag_a_back_tab ·
                                                  test_serverpty_no_longer_scans_bytes_for_bel 실패
  · `_on_bell` 이 `_bell` 을 안 세우면        → test_real_bel_flags_a_back_tab ·
                                                  test_core_executed_bel_raises_bell_flag 등 4건 실패
  · 세우는 줄을 알림 중복 억제(early return) 뒤로 옮기면
                                               → test_core_flag_and_alert_share_one_source 실패
  · monitor-bell off 를 무시하면              → test_monitor_bell_off_keeps_back_tab_quiet 실패
(2026-12-07 스크래치 사본에서 셋 다 실측.)
"""
import asyncio
import time

import harness  # noqa: F401  (스위트 공통 부트스트랩)

from pytmuxlib.model import Pane, Tab, Window

# 프롬프트마다 셸이 내는 꼴: 제목(OSC 0)·cwd(OSC 7) 를 BEL 로 끝맺는다.
_PROMPT_OSC = b"\x1b]0;user@host: ~\x07\x1b]7;file://h/tmp\x07$ "


def _pane():
    return Pane(pid=0, fd=-1, cols=80, rows=24)


# ---- 코어: 플래그의 출처 ----

def test_core_title_osc_leaves_bell_flag_down():
    p = _pane()
    p.feed(_PROMPT_OSC)
    assert p._bell is False, "OSC 를 끝맺는 BEL 로 벨 플래그가 섰다"


def test_core_executed_bel_raises_bell_flag():
    p = _pane()
    p.feed(b"done\x07")
    assert p._bell is True, "파서가 실행한 BEL 이 벨 플래그를 안 세웠다"


def test_core_bel_on_alt_screen_raises_bell_flag():
    p = _pane()
    p.feed(b"\x1b[?1049h\x07")
    assert p._bell is True


def test_core_flag_and_alert_share_one_source():
    """한 출처 — 알림을 이미 걷지 않은 채 또 울려도(알림은 하나로 친다) 플래그는 선다."""
    p = _pane()
    p.feed(b"\x07")
    p._bell = False               # flush 가 걷은 뒤
    p.feed(b"\x07")               # 알림 재료는 아직 안 걷었다 → _on_bell 이 일찍 돌아가는 길
    assert p._bell is True, "알림 중복 억제 길에서 벨 플래그가 빠졌다"


# ---- 서버: 실제 _ingest_slice + flush 루프 ----

async def _with_back_tab(body):
    srv, task, sock = await harness.server_only()
    writers = []
    try:
        from pytmuxlib import ipc
        from pytmuxlib.protocol import PROTO_VERSION, write_msg
        sess = srv.ensure_default_session(80, 24)
        front, back = _pane(), _pane()
        sess.tabs.append(Tab(len(sess.tabs), "front", Window(front)))
        sess.tabs.append(Tab(len(sess.tabs), "back", Window(back)))
        sess.active_index = len(sess.tabs) - 2          # front 를 «보고 있다»
        back_tab = sess.tabs[-1]
        # 대조 표식: activity 가 켜지면 flush 가 그 출력을 이미 훑었다(기본값은 꺼짐).
        back_tab.monitor_activity = True
        # flush 루프는 붙은 클라가 있는 세션만 돈다.
        _r, w = await ipc.open_connection(sock)
        writers.append(w)
        await write_msg(w, {"t": "hello", "proto": PROTO_VERSION, "cols": 80, "rows": 24,
                            "token": srv.auth_token})
        assert await _poll(lambda: any(c.session is sess for c in srv.clients)), \
            "클라가 세션에 안 붙었다"
        await body(srv, back, back_tab)
    finally:
        for w in writers:
            try:
                w.close()
            except Exception:
                pass
        await harness.teardown(srv, task, sock)


async def _poll(cond, timeout=5.0, step=0.02):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        await asyncio.sleep(step)
    return bool(cond())


async def test_title_osc_does_not_flag_a_back_tab():
    """관문 — 프롬프트마다 OSC 0 을 내는 셸이 뒷탭에 있어도 bell 표식이 안 켜진다.
    activity 표식이 켜진 것으로 flush 가 그 출력을 이미 훑었음을 확인한다(공허 통과 방지)."""
    async def body(srv, back, tab):
        for _ in range(3):                              # 프롬프트 세 번
            srv._ingest_slice(back, _PROMPT_OSC)
        assert await _poll(lambda: tab.has_activity), "flush 가 뒷탭을 안 훑었다(대조 실패)"
        await asyncio.sleep(0.1)                        # 몇 틱 더
        assert tab.has_bell is False, "OSC 를 끝맺는 BEL 로 뒷탭 벨 표식이 켜졌다"
    await _with_back_tab(body)


async def test_real_bel_flags_a_back_tab():
    """대조 — 같은 뒷탭에서 실제 BEL 은 켠다."""
    async def body(srv, back, tab):
        srv._ingest_slice(back, _PROMPT_OSC + b"\x07")
        assert await _poll(lambda: tab.has_bell), "실제 BEL 이 뒷탭 벨 표식을 안 켰다"
    await _with_back_tab(body)


async def test_monitor_bell_off_keeps_back_tab_quiet():
    async def body(srv, back, tab):
        tab.monitor_bell = False
        srv._ingest_slice(back, b"\x07")
        assert await _poll(lambda: tab.has_activity), "flush 가 뒷탭을 안 훑었다(대조 실패)"
        await asyncio.sleep(0.1)
        assert tab.has_bell is False, "monitor-bell off 인데 벨 표식이 켜졌다"
    await _with_back_tab(body)


def test_serverpty_no_longer_scans_bytes_for_bel():
    """한 출처 — 바이트 검사가 되살아나면 위 서버 시험이 먼저 울지만, 무엇이 갈렸는지를
    이름으로 알려 준다."""
    import inspect

    from pytmuxlib import serverpty
    src = inspect.getsource(serverpty)
    assert 'b"\\x07" in data' not in src and "b'\\x07' in data" not in src
