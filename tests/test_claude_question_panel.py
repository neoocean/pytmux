"""질문 화면이 떠 있는 동안에도 Claude 의 턴은 열려 있다(pytmux-724)."""
from test_claude_scan_cost import scan_tick
import importlib

from harness import running_server

cc = importlib.import_module("pytmuxlib.claude.claude")
promptblocks = importlib.import_module("pytmuxlib.claude.promptblocks")
DONE = importlib.import_module("pytmuxlib.claude.servermixin")._DONE_IDLE_FRAMES

RULE = "─" * 40
FIRST = "❯ 첫 질문\n\n● 첫 답\n\n"
ASKED = "❯ 색을 물어봐\n\n"
# Claude Code 2.1.348 의 실제 화면 모양(2026-12-17 격리 실기).
PANEL = (RULE + "\n  Ask · Color\n\n  Which color?\n  ❯ 1. Red\n       warm\n"
         "    2. Green\n       calm\n\n  ↑/↓ to navigate · enter to select · esc to cancel")
BUSY = "✽ Crunching… (3s · ↑ 1k tokens)\n"
BOX = RULE + "\n❯ \n" + RULE + "\n  ⏵⏵ auto mode on (shift+tab to cycle)"


def _scan(srv, sess, text):
    win = sess.active_window
    pane = win.active_pane
    pane.feed(b"\x1b[2J\x1b[H" + text.replace("\n", "\r\n").encode("utf-8"))
    scan_tick(srv, sess, win)
    return pane


def _starts(pane):
    return [b["start"] for b in promptblocks.wire(pane) or []]


async def test_the_question_panel_keeps_the_turn_and_its_blocks():
    async with running_server() as (srv, _, _):
        sess = srv.ensure_default_session(80, 30)
        pane = _scan(srv, sess, FIRST + ASKED + BUSY + BOX)
        assert pane._claude == "busy"

        # 질문이 뜨면 줄이 위로 하나 당겨진다. 블록 행도 새 화면을 따라가야 한다.
        _scan(srv, sess, FIRST[FIRST.index("\n") + 1:] + ASKED + PANEL)
        assert cc.claude_state(PANEL) is None
        assert pane._claude == "busy"
        assert _starts(pane) == [3]

        _scan(srv, sess, FIRST + ASKED + "● 빨강\n\n" + BOX)
        assert pane._claude == "idle"


async def test_a_panel_left_on_a_shell_screen_is_not_a_turn():
    async with running_server() as (srv, _, _):
        sess = srv.ensure_default_session(80, 30)
        # Claude 를 본 적이 없는 패널.
        pane = _scan(srv, sess, PANEL)
        assert pane._claude is None

        # 질문 아래로 셸 프롬프트가 나온 화면.
        _scan(srv, sess, ASKED + BUSY + BOX)
        _scan(srv, sess, PANEL + "\n\nC:\\work>\nC:\\work>")
        assert pane._claude is None


async def test_a_panel_opened_from_an_idle_prompt_is_not_busy():
    # `/model` 같은 설정 목록이다. 도는 턴이 없다.
    async with running_server() as (srv, _, _):
        sess = srv.ensure_default_session(80, 30)
        _scan(srv, sess, ASKED + BUSY + BOX)
        pane = None
        for _ in range(DONE):
            pane = _scan(srv, sess, ASKED + "● 끝\n\n" + BOX)
        _scan(srv, sess, ASKED + "● 끝\n\n" + PANEL)
        assert pane._claude is None


def _footer(text):
    return cc.claude_select_panel("  ❯ 1. Yes\n    2. No\n\n" + text)


async def test_select_panel_reads_both_footer_spellings():
    assert _footer("  Esc to cancel · Tab to amend")
    assert _footer("  ↑/↓ to navigate · enter to select · esc to cancel")
    assert not _footer("  아무 안내 없음")
    assert not cc.claude_select_panel("설명: press esc to cancel")
    assert not cc.claude_select_panel("")
    assert not cc.claude_select_panel(None)