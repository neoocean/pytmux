"""Claude 상태 스캔과 같은 화면의 클릭존이 하는 일을 센다."""
import asyncio
import os
from pathlib import Path
import tempfile
import threading
from unittest.mock import patch

from pytmuxlib import claude
from pytmuxlib.claude import claude as cc, servermixin as sm
from pytmuxlib.claude import transcript as tr
from pytmuxlib.model import ClientConn, Pane, Session, Tab, Window
from pytmuxlib.server import Server


def test_scan_and_footer_share_live_text_in_either_order():
    srv = Server("")
    pane = Pane(-1, -1, 40, 6)
    sess = Session("scan", pane)
    pane.feed(("예전 줄\r\n" * 7 + "현재 글").encode())
    original = sm.screen_text
    with patch.object(sm, "screen_text", wraps=original) as extract:
        srv._scan_claude(sess, sess.active_window)
        lines = claude.visible_lines(srv, pane)
        assert "\n".join(lines) == original(pane.screen)
        assert "현재 글" in lines[-1] and extract.call_count == 1
        pane.scroll = 1
        assert "현재 글" not in "".join(claude.visible_lines(srv, pane))
        assert "현재 글" in sm._live_screen_text(pane)
        pane.scroll = 0
        assert extract.call_count == 1
        for i, data in enumerate((b"!", b"\033[?1049hALT", b"\033[?1049l"), 2):
            pane.feed(data)
            lines = claude.visible_lines(srv, pane)
            assert extract.call_count == i
            srv._scan_claude(sess, sess.active_window)
            assert "\n".join(lines) == original(pane.screen)
            assert extract.call_count == i
        pane.resize(42, 7)
        assert len(claude.visible_lines(srv, pane)) == 7
        assert sm._live_screen_text(pane) == original(pane.screen)
        assert extract.call_count == 5


def test_account_requires_at_and_preserves_both_email_sources():
    with patch.object(cc, "_ACCT_ORG_RE") as org, patch.object(cc, "_ACCT_LABEL_EMAIL_RE") as label:
        assert cc.claude_account("Account: 팀 이름") is None
        assert cc.claude_account_full("Team’s Organization") is None
        org.search.assert_not_called()
        label.finditer.assert_not_called()
    for text in ("Login: jane@corp.io", "Account: other@corp.io\njane@corp.io’s Organization"):
        assert cc.claude_account(text) == "ja…@corp.io"
        assert cc.claude_account_full(text) == "jane@corp.io"
    assert cc.claude_account("Login: git@github.com:org/repo") is None
    assert cc.claude_account_full("Email: a@example.com") is None


async def test_activity_scan_runs_off_loop_and_joins_waiters():
    srv = Server("")
    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    release = threading.Event()
    calls = []

    def activity(window, now):
        calls.append((threading.get_ident(), window, threading.current_thread().daemon))
        loop.call_soon_threadsafe(started.set)
        release.wait(3)
        return "trusted"

    with patch.object(tr, "recent_activity_cwd", activity):
        first = asyncio.create_task(srv._usage_api_allowed())
        try:
            await asyncio.wait_for(started.wait(), 5)
            second = asyncio.create_task(srv._usage_api_allowed())
            await asyncio.sleep(0)
            assert calls[0] == (calls[0][0], 600, True)
            assert calls[0][0] != threading.get_ident()
            first.cancel()
            await asyncio.gather(first, return_exceptions=True)
        finally:
            release.set()
        assert await second and len(calls) == 1
        assert await srv._usage_api_allowed() and len(calls) == 2


async def test_activity_rechecks_shutdown_and_local_panes():
    srv = Server("")
    # 탐색을 붙잡아 둔다(pytmux-1009) — 가짜 탐색이 바로 돌아오면 빠른 상자에서는 `sleep(0)` 한 번
    # 사이에 작업이 끝나, 「탐색 도중에 서버가 멈췄다」를 재지 못하고 True 가 나왔다.
    scanning = threading.Event()
    release = threading.Event()

    def held_scan(window, now):
        scanning.set()
        release.wait(5)
        return "trusted"

    with patch.object(tr, "recent_activity_cwd", side_effect=held_scan) as scan:
        with patch.object(srv, "_any_claude_pane", return_value=True):
            assert await srv._usage_api_allowed()
            scan.assert_not_called()
        task = asyncio.create_task(srv._usage_api_allowed())
        try:
            assert await asyncio.to_thread(scanning.wait, 5)
            assert not task.done()
            srv.running = False
        finally:
            release.set()
        assert not await task
        srv.running = True
        scan.side_effect = None
        scan.return_value = None
        with patch.object(srv, "_any_claude_pane", side_effect=[False, True]):
            assert await srv._usage_api_allowed()


def test_scandir_preserves_glob_and_activity_window():
    with tempfile.TemporaryDirectory() as root:
        for name, stamp in (("one/old.jsonl", 100), ("two/new.jsonl", 200),
                            ("two/.skip.jsonl", 300), (".skip/a.jsonl", 400),
                            ("one/other.txt", 500), ("one/sub/deep.jsonl", 600)):
            path = Path(root, name)
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_bytes(b'{"cwd":"first"}\n{"cwd":"next"}\n')
            os.utime(path, (stamp, stamp))
        with patch.object(tr.glob, "glob", side_effect=AssertionError):
            assert tr.recent_activity_cwd(600, 800, root) == "first"
            assert tr.recent_activity_cwd(600, 801, root) is None
            assert tr.newest_transcript(root, stat_fn=lambda p: -os.path.getmtime(p)) == str(
                Path(root, "one/old.jsonl"))
            Path(root, "two/new.jsonl").unlink()
            assert tr.recent_activity_cwd(600, 800, root) is None


def test_windows_skips_default_ps_but_keeps_injection():
    with patch.object(tr.os, "name", "nt"), patch("subprocess.run") as run:
        assert tr._default_ps_list() == []
        with patch.object(tr, "_default_ps_list") as ps:
            assert tr.find_transcript(42, None) is None
            ps.assert_not_called()
        assert tr.find_transcript(42, None, ps_list=lambda: [(43, 42, "claude")],
                                  open_jsonl=lambda pid: ["session.jsonl"]) == "session.jsonl"
        run.assert_not_called()


def scan_tick(srv, sess, win, ticks=1):
    """프레임을 직접 공급하는 기존 시험의 30Hz 시계."""
    srv._test_tick = getattr(srv, "_test_tick", 0) + ticks
    return srv._scan_claude(sess, win, now=srv._test_tick / 30)


_BUSY = "✽ Crunching… (3s · ↑ 1k tokens)"
_IDLE = "? for shortcuts"


def _scene():
    srv = Server("")
    srv._xc_refresh_prompt_anchors = lambda p: None
    srv._fg_is_claude = lambda p: False
    sess = Session("scan", Pane(-1, -1, 80, 12))
    tab = Tab(1, "back", Window(Pane(-1, -1, 80, 12)))
    sess.tabs.append(tab)
    client = ClientConn(None)
    client.session = sess
    srv.clients = {client}
    srv.sessions = {sess.name: sess}
    srv._scan_claude(sess, sess.active_window, now=0)
    return srv, sess, client, tab, tab.window.active_pane


def _feed(pane, text):
    pane.feed(b"\033[H\033[2J" + text.replace("\n", "\r\n").encode())


def test_hidden_scan_interval_preview_remote_and_immediate_return():
    srv, sess, client, tab, pane = _scene()
    other = ClientConn(None)
    other.session = sess
    srv.clients.add(other)
    with patch.object(sm, "claude_state", wraps=cc.claude_state) as parse:
        for i in range(30):
            _feed(pane, _BUSY + str(i))
            srv._scan_claude(sess, sess.active_window, now=i / 30)
        assert parse.call_count == 10 and pane._scan_seq < pane._feed_seq
        other.preview_wid = tab.wid
        srv._scan_claude(sess, sess.active_window, now=.97)
        assert parse.call_count == 11 and pane._scan_seq == pane._feed_seq
        other.preview_wid = None
        sess.active_index = 1
        other.remote_view = client.remote_view = "remote"
        _feed(pane, _BUSY)
        srv._scan_claude(sess, sess.active_window, now=.98)
        assert parse.call_count == 11
        other.remote_view = None
        srv._scan_claude(sess, sess.active_window, now=.99)
        assert parse.call_count == 12
        for i in range(30):
            srv._scan_claude(sess, sess.active_window, now=1 + i / 30)
        assert parse.call_count == 12


def test_elapsed_time_controls_model_header_promotion_and_done():
    for preview in (False, True):
        srv, sess, client, tab, pane = _scene()
        if preview:
            client.preview_wid = tab.wid

        def scan(now, text=None):
            if text is not None:
                _feed(pane, text)
            srv._scan_claude(sess, sess.active_window, now=now)

        scan(0, _BUSY + "\nOpus 4.8 · /model")
        assert pane._claude_model == "opus-4.8"
        pane.pending_prompts.append("다음")
        scan(.1, _IDLE + "\nHaiku 4.5 · /model")
        for i in range(1, 12):
            scan(.1 + i / 400)
        assert not tab.has_claude_done and not pane.last_prompt
        assert pane._claude_model == "opus-4.8"
        scan(.1 + 1/30)
        assert pane.last_prompt == "다음"
        scan(.166)
        assert not tab.has_claude_done and pane._claude_model == "opus-4.8"
        scan(.1 + 2/30)
        assert tab.has_claude_done and pane._claude_model == "haiku-4.5"
        scan(.3, "$ ")
        for i in range(40):
            scan(.3 + i / 50)
        scan(.3 + 29/30 - .001)
        assert pane._hdr_claude
        scan(.3 + 29/30)
        assert not pane._hdr_claude


def test_hidden_question_and_done_within_two_tenths():
    srv, sess, client, tab, pane = _scene()
    _feed(pane, _BUSY)
    srv._scan_claude(sess, sess.active_window, now=0)
    _feed(pane, "  ❯ 1. Yes\n    2. No\n\n  Esc to cancel · Tab to amend")
    with patch.object(sm, "claude_select_panel", wraps=cc.claude_select_panel) as select:
        for i in range(1, 4):
            srv._scan_claude(sess, sess.active_window, now=i / 30)
        assert select.call_count == 1 and pane._claude == "busy" and pane._turn_open
    _feed(pane, _IDLE)
    for i in range(4, 9):
        srv._scan_claude(sess, sess.active_window, now=i / 30)
    assert tab.has_claude_done and not pane._turn_open


def test_hidden_short_turn_and_idle_gap_are_not_lost():
    srv, sess, client, tab, pane = _scene()

    def scan(tick, text):
        _feed(pane, text)
        srv._scan_claude(sess, sess.active_window, now=tick / 30)

    scan(0, _IDLE)
    scan(1, _BUSY)
    assert pane._claude == "busy"
    for i in range(2, 5):
        scan(i, _IDLE)
    assert tab.has_claude_done
    scan(5, _BUSY)
    assert pane._turn_open
