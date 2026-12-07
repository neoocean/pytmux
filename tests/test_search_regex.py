"""스크롤백 검색의 정규식·전체 강조 (pytmux-789 슬라이스 2).

  · `re:` 접두 = 정규식, 그 밖은 글자 그대로(대소문자 무시). 두 클라는 입력을 그대로
    `search` 명령에 실을 뿐이라 **서버 한 곳**이 두 클라의 동작을 정한다.
  · 보이는 뷰의 맞은 곳은 **전부** 강조 스타일이 붙어 와이어 행에 실린다(호출부 단언 =
    `Pane.render` 가 내는 행을 읽는다).
  · 잘못된 식은 예외가 아니라 notice 로 말하고 이전 검색 상태를 안 건드린다.

되돌리면 실패해야 하는 오라클:
  · render 가 highlight_segs 를 안 부르면 → test_every_visible_match_is_highlighted_in_render
  · `_cmd_search` 의 오류 알림을 지우면 → test_invalid_regex_is_reported_not_raised
  · 정규식 분기를 지우면 → test_regex_query_finds_what_literal_cannot
  · 전역 검색(`search_all_panes`·`search_all_hit_line`)이 글자 그대로로 돌아가면
    → test_search_all_follows_the_same_regex_rule_as_the_pane_search
  · `_cmd_search_all` 의 잘못된 식 판정을 지우면 → test_search_all_bad_regex_is_a_notice_not_an_empty_list
  · 알림을 `_notice_msg` 아닌 맨 dict 로 되돌리면(i18n 재료 없음)
    → test_bad_regex_notice_carries_the_phrase_for_the_native_client
    (Rust 쪽은 `server_strings_conformance` 가 en_server.rs 의 짝을 잰다)
"""
import harness  # noqa: F401
from harness import server_only, teardown, hush_pane
from pytmuxlib.model import (SEARCH_HL_STYLE, compile_search, highlight_segs)


def _hl_texts(rows):
    out = []
    for segs in rows:
        for t, st in segs:
            if st.get("b") == SEARCH_HL_STYLE["b"] and st.get("f") == SEARCH_HL_STYLE["f"]:
                out.append(t)
    return out


def test_highlight_segs_splits_across_runs_and_skips_empty_matches():
    rx, err = compile_search("re:a+")
    assert err == ""
    segs = [["xaay", {"f": "red"}], ["aab", {}]]
    out = highlight_segs(segs, rx)
    assert "".join(t for t, _ in out) == "xaayaab"
    hl = [t for t, st in out if st.get("b") == "yellow"]
    assert hl == ["aa", "aa"], hl
    assert out[0] == ["x", {"f": "red"}], "맞지 않는 앞부분은 원래 스타일"
    # 빈 일치만 하는 식은 아무것도 칠하지 않는다.
    rx2, _ = compile_search("re:z*")
    assert highlight_segs(segs, rx2) == segs


def test_compile_search_literal_regex_and_errors():
    rx, err = compile_search("a.b")
    assert rx.search("A.B") and not rx.search("axb"), "리터럴은 이스케이프 + 대소문자 무시"
    assert compile_search("re:a.b")[0].search("axb")
    for bad in ("re:(", "re:[", "re:", "re:" + "a" * 500):
        rx, err = compile_search(bad)
        assert rx is None and err, bad


async def test_regex_query_finds_what_literal_cannot():
    srv, task, sock = await server_only()
    try:
        sess = srv.ensure_default_session(80, 24)
        p = sess.active_window.active_pane
        hush_pane(p)
        for i in range(60):
            p.feed((f"err code={i * 7}\r\n" if i == 10 else f"L{i}\r\n").encode())
        srv.search_pane(sess, r"re:code=\d+", "up")
        assert p._match_abs == 10, p._match_abs
        p._match_abs = None
        srv.search_pane(sess, r"code=\d+", "up")   # 같은 식을 리터럴로 → 못 찾는다
        assert p._match_abs is None
    finally:
        await teardown(srv, task, sock)


async def test_every_visible_match_is_highlighted_in_render():
    srv, task, sock = await server_only()
    try:
        sess = srv.ensure_default_session(80, 24)
        p = sess.active_window.active_pane
        hush_pane(p)
        for i in range(10):
            p.feed(f"row{i} foo FOO x foo\r\n".encode())
        rows, _ = p.render(False)
        assert _hl_texts(rows) == [], "검색 전에는 강조가 없다"
        srv.search_pane(sess, "foo", "up")
        rows, _ = p.render(False)
        hl = _hl_texts(rows)
        assert len(hl) == 30 and {h.lower() for h in hl} == {"foo"}, len(hl)
        # 정규식도 같은 경로
        srv.search_pane(sess, r"re:row\d", "up")
        rows, _ = p.render(False)
        assert len(_hl_texts(rows)) == 10
        # 검색어를 비우면 강조가 사라진다
        p.search_query = ""
        p._match_abs = None
        rows, _ = p.render(False)
        assert _hl_texts(rows) == []
    finally:
        await teardown(srv, task, sock)


async def test_invalid_regex_is_reported_not_raised():
    srv, task, sock = await server_only()
    try:
        sess = srv.ensure_default_session(80, 24)
        p = sess.active_window.active_pane
        hush_pane(p)
        for i in range(40):
            p.feed(f"L{i} keep\r\n".encode())
        srv.search_pane(sess, "keep", "up")
        before = (p.search_query, p._match_abs)
        sent = []

        async def _cap(client, msg):
            sent.append(msg)
            return True
        srv._send_to = _cap
        await srv._cmd_search(object(), sess, {"query": "re:(unclosed", "direction": "up"})
        assert len(sent) == 1 and sent[0]["t"] == "notice", sent
        assert sent[0]["key"] == "msg.search_bad_regex" and sent[0]["kw"]["err"]
        assert (p.search_query, p._match_abs) == before, "잘못된 식은 이전 검색 상태를 안 건드린다"
        srv.search_pane(sess, None, "up")   # n/N 도 살아 있다
    finally:
        await teardown(srv, task, sock)


def _capture_sends(srv):
    sent = []

    async def _cap(client, msg):
        sent.append(msg)
        return True
    srv._send_to = _cap
    return sent


async def test_bad_regex_notice_carries_the_phrase_for_the_native_client():
    # 네이티브 GUI 는 `key` 를 못 읽고 `i18n.text` 재료로 자기 로케일 문구를 다시 짓는다
    # (로케일 ⓑ). 그 칸이 없으면 영어 GUI 에 한국어 알림이 뜬다 — 정본 클라와 갈린다.
    srv, task, sock = await server_only()
    try:
        sess = srv.ensure_default_session(80, 24)
        hush_pane(sess.active_window.active_pane)
        sent = _capture_sends(srv)
        await srv._cmd_search(object(), sess, {"query": "re:[", "direction": "up"})
        assert len(sent) == 1, sent
        spec = sent[0]["i18n"]["text"]
        assert spec["fmt"] == "잘못된 정규식입니다: {err}" and spec["args"]["err"], spec
        assert sent[0]["sev"] == "warn"
    finally:
        await teardown(srv, task, sock)


async def test_search_all_follows_the_same_regex_rule_as_the_pane_search():
    # 전역 검색이 `re:` 를 글자 그대로 보면, 점프한 뒤 그 검색어를 이어 쓰는 n/N(정규식)과
    # 목록(글자)이 같은 검색어를 다르게 읽는다.
    srv, task, sock = await server_only()
    try:
        sess = srv.ensure_default_session(80, 24)
        p = sess.active_window.active_pane
        hush_pane(p)
        for i in range(30):
            p.feed((f"err code={i * 7}\r\n" if i in (5, 20) else f"L{i}\r\n").encode())
        res = await srv.search_all_panes(sess, r"re:code=\d+")
        assert len(res["items"]) == 2, res["items"]
        assert all("code=" in it["text"] for it in res["items"])
        lit = await srv.search_all_panes(sess, r"code=\d+")
        assert lit["items"] == [], "리터럴은 그대로 리터럴"
        plain = await srv.search_all_panes(sess, "CODE=35")
        assert len(plain["items"]) == 1, "리터럴 대소문자 무시는 종전 그대로"
        # 점프 자리 재탐색도 같은 규칙 — 어긋난 번호에서 가장 가까운 정규식 히트로 간다.
        texts = srv._pane_text_lines(p)
        hit = res["items"][1]["line"]
        assert srv.search_all_hit_line(texts, hit + 2, r"re:code=\d+") == hit
        assert srv.search_all_hit_line(texts, hit, r"re:code=\d+") == hit
    finally:
        await teardown(srv, task, sock)


async def test_search_all_bad_regex_is_a_notice_not_an_empty_list():
    srv, task, sock = await server_only()
    try:
        sess = srv.ensure_default_session(80, 24)
        hush_pane(sess.active_window.active_pane)
        sent = _capture_sends(srv)
        await srv._cmd_search_all(object(), sess, {"query": " re:(oops "})
        assert [m["t"] for m in sent] == ["notice"], sent
        assert sent[0]["key"] == "msg.search_bad_regex"
        # 다운스트림이 중계한 요청은 회신을 기다린다 — 알림이 아니라 빈 목록으로 답한다.
        sent.clear()
        await srv._cmd_search_all(object(), sess, {"query": "re:(oops", "_req_token": 7})
        assert [m["t"] for m in sent] == ["search_results"], sent
        assert sent[0]["items"] == [] and sent[0]["_req_token"] == 7
    finally:
        await teardown(srv, task, sock)


async def test_highlight_goes_away_when_the_view_returns_to_live():
    # 검색을 끝내고 라이브로 돌아오면(`_reset_view` — 키 입력 등) 검색어가 남아 있어도
    # 강조는 사라져야 한다. 검색어는 셸이 새로 뜰 때까지 안 지워지므로 그것만 보고 칠하면
    # 노란 칸이 라이브 화면에 영영 남는다(통합 검수에서 잡음).
    srv, task, sock = await server_only()
    try:
        sess = srv.ensure_default_session(80, 24)
        p = sess.active_window.active_pane
        hush_pane(p)
        for i in range(10):
            p.feed(f"row{i} foo\r\n".encode())
        srv.search_pane(sess, "foo", "up")
        rows, _ = p.render(False)
        assert len(_hl_texts(rows)) == 10, "검색 중에는 강조가 있다"
        srv._reset_view(p)
        assert p.search_query == "foo", "전제: 검색어는 남는다(n/N 이 이어 쓴다)"
        rows, _ = p.render(False)
        assert _hl_texts(rows) == [], "라이브로 돌아왔는데 강조가 남았다"
    finally:
        await teardown(srv, task, sock)
