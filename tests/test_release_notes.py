"""`release-note` 콘텐츠 탭(pytmux-843) — 피드 파싱 · 정렬 · 문서 · 명령 표면 · 실 서버/TUI.

판(version) = 공개 변경 피드 `docs/landing/changes.html` 의 날짜 섹션 하나. 노트의 정본은 그 파일
하나뿐이라, 파서 시험은 **작은 고정 HTML** 과 **실제 피드** 둘 다에 댄다.

되돌리면 실패해야 하는 오라클:
  · `parse` 의 날짜 내림차순 정렬을 빼면 → test_fixture_versions_sorted_newest_first ·
    test_new_section_appended_at_the_bottom_still_shows_on_top
  · `clientcmd` 의 `release-note` 갈래(또는 그 send_cmd)를 빼면 → test_command_opens_release_note_tab_newest_on_top
  · `content._BUILTIN` 의 `release-note` 줄을 빼면 → test_registered_as_builtin_kind ·
    test_server_opens_tab_and_replies_with_versions
"""
import json
import os
import re
import shutil
import tempfile

import harness
from harness import make_app, server_only, teardown, wait_until
from pytmuxlib import clientcontent as cc
from pytmuxlib import content as _content
from pytmuxlib import i18n, releasenotes as rn

FEED = os.path.join(rn.PROJECT_DIR, *rn.FEED_REL)

FIXTURE = """<!doctype html><html><body>
<header><div class="callout"><ul><li>머리말 안내 — 판이 아니다</li></ul></div></header>
<main>
<section class="cl-day" id="d-2026-06-02">
  <h2>2026-06-02 <span class="pill ship">화요일 · 탄생</span></h2>
  <ul><li><strong>첫 구현.</strong> A &amp; B</li></ul>
  <p style="x">첫 커밋입니다.</p>
</section>
<section class="cl-day" id="d-2026-07-10">
  <h2>2026-07-10 <span class="pill">금요일</span> <a class="day-zip" href="https://example.invalid/a.zip">pytmux zip ⬇</a> <a class="day-zip" href="https://example.invalid/b.zip">pytmux-gui.zip ⬇</a></h2>
  <ul>
    <li><span class="pill stable">탭</span> <strong>새 탭</strong> <span class="inline-code nb">about</span> 이
      생겼습니다.<br>둘째 줄
      <ul>
        <li>하위 하나 <kbd>q</kbd></li>
        <li>하위 둘<ul><li>하위의 하위</li></ul></li>
      </ul></li>
    <li>두 번째 항목</li>
  </ul>
</section>
<section class="cl-day" id="d-2026-06-20">
  <h2>2026-06-20 <span class="pill">토요일</span></h2>
  <ul><li>가운데 <code>set x</code> <a href="/guide/gui">안내</a> <a href="javascript:x">나쁜 링크</a></li></ul>
</section>
<section class="cl-day" id="not-a-date"><h2>날짜 없음</h2><ul><li>버린다</li></ul></section>
</main></body></html>
"""


def _feed_dates():
    with open(FEED, encoding="utf-8") as fh:
        return re.findall(r'<section class="cl-day" id="d-(\d{4}-\d{2}-\d{2})"', fh.read())


def _t(loc):
    i18n.set_locale(loc)
    return i18n.t


# ── 파서(고정 HTML) ──────────────────────────────────────────────────────────
def test_fixture_versions_sorted_newest_first():
    vs = rn.parse(FIXTURE)
    assert [v["date"] for v in vs] == ["2026-07-10", "2026-06-20", "2026-06-02"], vs


def test_fixture_fields():
    vs = {v["date"]: v for v in rn.parse(FIXTURE)}
    jul = vs["2026-07-10"]
    assert jul["label"] == "금요일"
    assert jul["links"] == [{"text": "pytmux zip ⬇", "url": "https://example.invalid/a.zip"},
                            {"text": "pytmux-gui.zip ⬇", "url": "https://example.invalid/b.zip"}]
    assert [{"text": it["text"], "depth": it["depth"]} for it in jul["items"]] == [
        {"text": "[탭] 새 탭 about 이 생겼습니다. 둘째 줄", "depth": 0},
        {"text": "하위 하나 q", "depth": 1},
        {"text": "하위 둘", "depth": 1},
        {"text": "하위의 하위", "depth": 2},
        {"text": "두 번째 항목", "depth": 0},
    ], jul["items"]
    # 같은 글의 마크다운(pytmux-844) — 이름표는 굵은 [..], <strong> 은 **..**
    assert jul["items"][0]["md"] == "**\\[탭\\]** **새 탭** `about` 이 생겼습니다. 둘째 줄", jul["items"][0]
    # ↑ 피드는 코드를 `<code>`(3곳)보다 `span.inline-code`(474곳)로 쓴다 — 그것도 코드다(2026-12-09).
    assert jul["notes"] == [] and jul["notes_md"] == []
    first = vs["2026-06-02"]
    assert first["label"] == "화요일 · 탄생"
    assert [(it["text"], it["depth"]) for it in first["items"]] == [("첫 구현. A & B", 0)]  # 엔티티 풀림
    assert first["items"][0]["md"] == "**첫 구현.** A & B"
    assert first["notes"] == ["첫 커밋입니다."] and first["notes_md"] == ["첫 커밋입니다."]
    # <code> → `코드` · 사이트 안 링크 → 절대 주소 · 못 옮기는 링크(javascript:)는 평문
    mid = vs["2026-06-20"]["items"][0]
    assert mid["text"] == "가운데 set x 안내 나쁜 링크"
    assert mid["md"] == "가운데 `set x` [안내](https://pytmux.woojinkim.org/guide/gui) 나쁜 링크", mid
    # 섹션 밖(머리말 안내)·날짜 없는 섹션은 판이 아니다.
    texts = [it["text"] for v in vs.values() for it in v["items"]]
    assert "머리말 안내 — 판이 아니다" not in texts and "버린다" not in texts


def test_broken_markup_does_not_raise():
    assert rn.parse("") == [] and rn.parse(None) == []
    vs = rn.parse('<section class="cl-day" id="d-2026-01-01"><h2>x</h2><ul><li>열린 채')
    assert vs == [{"date": "2026-01-01", "label": "", "links": [],
                   "items": [{"text": "열린 채", "md": "열린 채", "depth": 0}], "notes": [],
                   "notes_md": []}], vs
    # 닫히지 않은 굵게·코드·링크도 마크다운을 닫아 준다
    vs = rn.parse('<section class="cl-day" id="d-2026-01-01"><h2>x</h2><ul><li><strong>a '
                  '<a href="https://x.org/">b')
    assert vs[0]["items"][0]["md"] == "**a [b](https://x.org/)**", vs
    # inline-code span: 안의 span 이 닫혀도 코드는 제 span 이 닫힐 때 닫히고, 닫히지 않으면 평문으로 닫힌다
    vs = rn.parse('<section class="cl-day" id="d-2026-01-01"><h2>x</h2><ul>'
                  '<li><span class="inline-code">a <span>b</span> c</span> d</li>'
                  '<li><span class="inline-code">열린 코드</li></ul>')
    assert [i["md"] for i in vs[0]["items"]] == ["`a b c` d", "열린 코드"], vs


# ── 실제 피드 ────────────────────────────────────────────────────────────────
def test_real_feed_every_version_newest_first():
    dates = _feed_dates()
    vs = rn.load_versions(FEED)
    got = [v["date"] for v in vs]
    assert len(got) == len(dates) and len(got) > 50, (len(got), len(dates))
    assert got[0] == max(dates) and got[-1] == "2026-06-02" == min(dates)
    assert all(a > b for a, b in zip(got, got[1:])), "날짜가 엄격히 내림차순이 아니다"
    assert all(v["items"] for v in vs), [v["date"] for v in vs if not v["items"]]
    birth = vs[-1]
    assert "탄생" in birth["label"] and birth["notes"]


def test_new_section_appended_at_the_bottom_still_shows_on_top():
    """양성 오라클: 피드 사본의 **맨 아래**에 새 날짜 섹션을 붙여도 문서 맨 위에 선다."""
    with open(FEED, encoding="utf-8") as fh:
        text = fh.read()
    new = ('<section class="cl-day" id="d-2099-01-01"><h2>2099-01-01 '
           '<span class="pill">목요일</span></h2><ul><li>미래의 판</li></ul></section>')
    i = text.rindex("</main>")
    d = tempfile.mkdtemp(prefix="pytmux-relnote-")
    try:
        p = os.path.join(d, "changes.html")
        with open(p, "w", encoding="utf-8") as fh:
            fh.write(text[:i] + new + text[i:])
        vs = rn.load_versions(p)
        assert vs[0]["date"] == "2099-01-01" and vs[0]["items"][0]["text"] == "미래의 판"
        assert len(vs) == len(_feed_dates()) + 1
        md = rn.doc({"versions": vs, "site": rn.SITE}, None, _t("ko"))
        assert md.splitlines()[0] == "# 2099-01-01  목요일"
    finally:
        shutil.rmtree(d, ignore_errors=True)
        i18n.set_locale("ko")


def test_missing_feed_is_empty_not_an_error():
    d = tempfile.mkdtemp(prefix="pytmux-relnote-none-")
    try:
        assert rn.load_versions(os.path.join(d, "nope.html")) == []
        with harness.patched(rn, PROJECT_DIR=d):
            assert rn.data(None) == {"versions": [], "site": rn.SITE}
            fb = rn.fallback_lines(None, 80)
            assert fb and rn.SITE in fb
        for loc, msg in (("ko", "릴리스 노트를 찾지 못했습니다"), ("en", "No release notes found")):
            src = rn.doc({"versions": [], "site": rn.SITE}, None, _t(loc)).splitlines()
            assert len(src) == 2 and src[0].startswith(msg), src
            assert src[1].endswith(f" <{rn.SITE}>"), src
    finally:
        shutil.rmtree(d, ignore_errors=True)
        i18n.set_locale("ko")


def test_real_data_fits_the_gui_cap_with_headroom():
    """GUI(`proto::content::sanitize_data`)는 직렬화가 `MAX_DATA_BYTES` 를 넘는 자료를 **통째로 버린다**.
    피드는 날마다 자라므로 반의 여유를 단언한다 — 여기가 울면 상한을 올리거나 자료를 줄일 때다."""
    src = open(os.path.join(rn.PROJECT_DIR, "client", "crates", "proto", "src", "content.rs"),
               encoding="utf-8").read()
    m = re.search(r"pub const MAX_DATA_BYTES: usize = ([\d\s*]+);", src)
    cap = 1
    for f in m.group(1).split("*"):
        cap *= int(f)
    size = len(json.dumps(rn.data(None), ensure_ascii=False).encode("utf-8"))
    assert size * 2 < cap, (size, cap)


def test_fallback_starts_with_the_newest_version():
    """폴백은 패널에 그대로 부어진다 — 패널보다 길거나(줄 수) 넓으면(셀 폭 · 접혀서 줄이 는다)
    터미널이 밀어 올려 최신 판이 화면 밖으로 간다. 판마다 한 줄 · 흔한 높이 안 · 셀 폭 안."""
    from pytmuxlib.cellwidth import char_cells
    fb = rn.fallback_lines(None, 60)
    dates = sorted(set(_feed_dates()), reverse=True)
    assert fb[0].startswith(dates[0]) and fb[1].startswith(dates[1]), fb[:2]
    assert len(fb) <= 20 and fb[-1] == rn.SITE
    assert all(sum(char_cells(c) for c in x) <= 60 for x in fb), fb


# ── 문서 지음새 ──────────────────────────────────────────────────────────────
def test_doc_layout():
    """문서 = 마크다운(pytmux-844) — 판마다 `# 날짜  이름표` · 내려받기 줄 · 목록(중첩 두 칸) · 덧말."""
    vs = rn.parse(FIXTURE)
    try:
        md = rn.doc({"versions": vs, "site": rn.SITE}, {"version": "v"}, _t("ko"))
    finally:
        i18n.set_locale("ko")
    src = md.splitlines()
    assert [ln for ln in src if ln.startswith("# ")] == [
        "# 2026-07-10  금요일", "# 2026-06-20  토요일", "# 2026-06-02  화요일 · 탄생"]
    assert src[1] == "pytmux zip ⬇ <https://example.invalid/a.zip>"
    assert "- **\\[탭\\]** **새 탭** `about` 이 생겼습니다. 둘째 줄" in src
    assert "  - 하위 하나 q" in src and "    - 하위의 하위" in src
    assert src[-1] == "첫 커밋입니다."
    assert src.count("") == 2                     # 판 사이 빈 줄 — 판이 셋이면 둘
    # 접으면: 제목 · 링크 조각(주소) · 굵은 이름표 · 글머리 • / –
    lines = cc.fold(md, 80)
    flat = [(t, r) for ln in lines for t, r, _u in ln]
    assert ("# 2026-07-10  금요일", "heading") in flat
    assert ("https://example.invalid/a.zip", "link") in flat
    assert ("[탭]", "bold") in flat and ("새 탭", "bold") in flat
    assert ("set x", "code") in flat and ("안내", "link") in flat
    urls = [u for ln in lines for _t, r, u in ln if r == "link"]
    assert "https://pytmux.woojinkim.org/guide/gui" in urls
    assert any(ln and ln[0][0].startswith("    – 하위의 하위") for ln in lines), lines


def test_doc_survives_hostile_data():
    t = _t("ko")
    for bad in (None, 3, "x", {"versions": "x"}, {"versions": [None, 3, {"items": "x"}]},
                {"versions": [{"date": "\x1b[31m2026", "items": [{"text": {"a": 1}, "depth": True},
                                                                 {"text": "x", "depth": 99}]}]},
                {"versions": [{"date": "2026-01-01",
                               "items": [{"text": "t", "md": "a\n# 제목\n| 표 |\x1b[0m"}],
                               "notes": ["n"], "notes_md": [{"x": 1}]}]}):
        md = rn.doc(bad, None, t)
        assert isinstance(md, str) and "\x1b" not in md
        assert cc.fold(md, 30) is not None
    # 서버가 준 md 의 줄바꿈이 블록(제목·표)을 만들지 못한다 — 항목 한 줄로 남는다
    md = rn.doc({"versions": [{"date": "2026-01-01",
                               "items": [{"text": "t", "md": "a\n# 제목\n| 표 |"}]}]}, None, t)
    assert md.splitlines() == ["# 2026-01-01", "- a # 제목 | 표 |"], md
    md = rn.doc({"versions": [{"date": "2026-01-01", "items": [{"text": "x", "depth": 99}]}]}, None, t)
    assert md.splitlines()[-1] == "      - x"          # depth 는 상한(3)으로 눌린다


def test_tui_does_not_refold_the_whole_feed_every_second():
    """about 은 업타임 줄 때문에 매초 다시 접는다 — 피드 전체를 매초 다시 접으면(실측 31ms) 1초 틱마다
    UI 를 붙잡는다. release-note 는 자료·폭·로케일이 같으면 같은 줄 목록을 돌려준다(대조군 = about)."""
    import types
    app = types.SimpleNamespace(_code_version="p4:1", _boot_time=0.0)
    clock = {"now": 1000.0}
    fake_time = types.SimpleNamespace(time=lambda: clock["now"])
    with harness.patched(cc, time=fake_time):
        st = cc.ContentState("release-note")
        st.data = {"versions": rn.parse(FIXTURE), "site": rn.SITE}
        first = cc.build_lines(app, st, 80)
        clock["now"] += 5
        assert cc.build_lines(app, st, 80) is first
        ab = cc.ContentState("about")
        ab.data = {"app": {}, "server": {"uptime": 1.0}}
        a1 = cc.build_lines(app, ab, 80)
        clock["now"] += 5
        assert cc.build_lines(app, ab, 80) is not a1


# ── 등록 · 명령 표면 ──────────────────────────────────────────────────────────
def test_registered_as_builtin_kind():
    """서버 프로세스는 클라 모듈을 안 물므로 kind 는 `_BUILTIN` 의 **지연 import** 로만 선다 — 새
    프로세스에서 아무것도 미리 import 하지 않고 잰다(이 프로세스는 clientcontent 가 이미 물었다)."""
    import subprocess
    import sys
    probe = ("import sys; from pytmuxlib import content as c; "
             "assert 'pytmuxlib.releasenotes' not in sys.modules; "
             "p = c.get('release-note'); print(p.__name__, p.title)")
    r = subprocess.run([sys.executable, "-c", probe], cwd=rn.PROJECT_DIR, capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=60)
    assert r.returncode == 0 and r.stdout.split() == ["pytmuxlib.releasenotes", "release-note"], (
        r.stdout, r.stderr[-400:])
    assert _content.get("release-note") is rn
    assert cc.DOC_BUILDERS.get("release-note") is rn.doc
    assert cc.known({"kind": "release-note"})


def test_in_command_palette_ko_en():
    from pytmuxlib import clientutil as cu
    row = next(c for c in cu.COMMANDS if c[0] == "release-note")
    assert "릴리스 노트" in row[1] and row[2] == "설정/기타"
    assert "release-note" in cu.COMMAND_NOARG
    try:
        assert "Release notes" in _t("en")("cmd.release-note")
    finally:
        i18n.set_locale("ko")


# ── 실 서버 · TUI ─────────────────────────────────────────────────────────────
def _screen(app):
    return "\n".join("".join(c for c, _ in row) for row in app.view._cells)


def _state(app):
    p = cc.active_pane(app)
    return (getattr(app, "_content_states", {}) or {}).get(p["id"]) if p else None


async def test_server_opens_tab_and_replies_with_versions():
    """서버 명령 길 그대로: `open_content kind=release-note` → 탭 · `request_content` → 판 자료(최신이 위)."""
    from test_content_tab import _setup
    srv, task, sock = await server_only()
    try:
        sess, client, w = await _setup(srv)

        await srv._handle_cmd(client, {"t": "cmd", "action": "open_content", "kind": "release-note"})
        tab = sess.tabs[sess.active_index]
        assert tab.name == "release-note" and srv._tab_content_kind(tab) == "release-note"
        pane = tab.window.panes()[0]
        # 폴백 셀(옛 클라·capture-pane)도 가장 최근 판부터다.
        assert max(_feed_dates()) in rn.fallback_lines(srv, pane.cols)[0]
        await srv._handle_cmd(client, {"t": "cmd", "action": "request_content", "pane": pane.id})
        reply = [m for m in w.msgs() if m.get("t") == "content"][-1]
        assert reply["kind"] == "release-note" and reply["pane"] == pane.id
        dates = [v["date"] for v in reply["data"]["versions"]]
        assert dates[0] == max(_feed_dates()) and dates[-1] == "2026-06-02"
        # 같은 kind 를 다시 열면 새 탭이 아니라 그 탭이다.
        n = len(sess.tabs)
        await srv._handle_cmd(client, {"t": "cmd", "action": "open_content", "kind": "release-note"})
        assert len(sess.tabs) == n and sess.tabs[sess.active_index] is tab
    finally:
        await teardown(srv, task, sock)


async def test_command_opens_release_note_tab_newest_on_top():
    """`:release-note` → `open_content kind=release-note` 가 나가고(호출부 단언), 탭이 열려 문서
    맨 위에 피드의 가장 최근 날짜가 그려진다. 제목들은 날짜 내림차순이다."""
    srv, task, sock = await server_only()
    app = make_app(sock, None, None)
    try:
        async with app.run_test(size=(110, 16)) as pilot:
            await wait_until(pilot, lambda: app.layout.get("panes") and app.view._cells)
            sent = []
            orig = app.send_cmd
            app.send_cmd = lambda action, **kw: (sent.append((action, kw)), orig(action, **kw))[1]
            app._run_command("release-note")
            assert ("open_content", {"kind": "release-note"}) in sent, sent
            await wait_until(pilot, lambda: _state(app) is not None and _state(app).data is not None)
            st = _state(app)
            assert st.kind == "release-note" and not st.failed
            newest = max(_feed_dates())
            await wait_until(pilot, lambda: newest in _screen(app))
            heads = [ln[0][0][2:] for ln in st.lines if ln and ln[0][1] == "heading"]
            dates = [h[:10] for h in heads]
            assert dates[0] == newest and dates[-1] == "2026-06-02", dates[:3]
            assert dates == sorted(dates, reverse=True) and len(dates) == len(_feed_dates())
            # 패널 맨 위 줄이 가장 최근 판이다.
            p = cc.active_pane(app)
            top = "".join(c for c, _ in app.view._cells[p["y"]])
            assert newest in top, top
    finally:
        await teardown(srv, task, sock)
