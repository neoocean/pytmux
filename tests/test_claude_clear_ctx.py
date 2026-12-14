"""Claude context usage across screen updates and session resets (pytmux-965)."""

from harness import running_server


_IDLE = " Done.\n? for shortcuts"
_IDLE_WITH_CTX = f" Done.\n95% context used\n? for shortcuts"
_WELCOME = "Claude Code v2.1.346\n Opus 4.8\n\n? for shortcuts"


def _scan(srv, sess, text):
    win = sess.active_window
    pane = win.active_pane
    pane.feed(b"\x1b[2J\x1b[H" + text.replace("\n", "\r\n").encode("utf-8"))
    srv._scan_claude(sess, win)
    return pane


async def test_context_usage_survives_footer_scrolling():
    async with running_server() as (srv, _, _):
        sess = srv.ensure_default_session(80, 24)
        pane = _scan(srv, sess, _IDLE_WITH_CTX)
        assert pane._claude == "idle"
        assert pane._claude_usage == "ctx:95%"

        _scan(srv, sess, _IDLE)
        assert pane._claude == "idle"
        assert pane._claude_usage == "ctx:95%"


async def test_welcome_banner_clears_context_usage():
    async with running_server() as (srv, _, _):
        sess = srv.ensure_default_session(80, 24)
        pane = _scan(srv, sess, _IDLE_WITH_CTX)
        assert pane._claude_usage == "ctx:95%"

        _scan(srv, sess, _WELCOME)
        assert pane._claude == "idle"
        assert pane._claude_usage is None


async def test_session_reset_clears_context_usage():
    async with running_server() as (srv, _, _):
        sess = srv.ensure_default_session(80, 24)
        pane = _scan(srv, sess, _IDLE_WITH_CTX)
        assert pane._claude_usage == "ctx:95%"

        srv._reset_claude_session(pane)
        assert pane._claude_usage is None
