"""콘텐츠 탭(about · release-note) — 여는 명령부터 서버 자료까지 소켓에서 잰다(블랙박스).

  · `open_content` 가 그 kind 의 탭을 연다 — layout 의 패널에 `content.kind` 가 서고 탭 이름이 kind 다.
  · 같은 kind 를 또 열면 새 탭을 안 만들고 그 탭으로 간다.
  · `request_content` 회신의 `data` 가 차 있다. release-note 는 저장소의 실제 공개 피드
    (`docs/landing/changes.html`)의 `cl-day` 섹션마다 판 하나다 — 날짜 차례·개수를 그 파일에서 직접 센다.
    (정본 파서와 판 단위 전체가 같은 것은 2026-12-25 에 정본 `releasenotes.parse` 를 기대값으로 두고
    두 서버에 재서 확인했다 — 이 모듈은 정본을 import 하지 않아 «두 서버 공통» 으로 분류된다.)
  · 패널 화면에는 폴백 글(콘텐츠 탭을 모르는 클라가 읽는 평문)이 부어져 있다.
  · 모르는 kind 는 탭을 만들지 않고 알림(`msg.content_kind_unknown`)으로 답한다.

Rust 서버는 종전에 두 kind 를 다 몰라서 「알 수 없는 콘텐츠 종류」로 답했다(pytmux-1065 ·
2026-12-25 동등성 대조 pytmux-1064·1067). 두 서버 구현이 같은 시험을 통과해야 한다
(`scripts/blackbox_servers.py`).
"""
import os
import re

import harness  # noqa: F401 (경로 설정)
from blackbox_cmd import cmd_server, ready, screen_text, wait_after


def _content_panes(msg):
    return {p["id"]: p["content"]["kind"] for p in msg.get("panes") or [] if p.get("content")}


async def _open(c, kind):
    mark = len(c.seen)
    await c.send({"t": "cmd", "action": "open_content", "kind": kind})
    lay = await wait_after(c, mark, lambda m: m.get("t") == "layout" and kind in _content_panes(m).values(), 15)
    assert lay is not None, f"{kind} 탭이 안 섰다: {[m.get('t') for m in c.seen[mark:]]}"
    pane = next(p for p, k in _content_panes(lay).items() if k == kind)
    return pane, lay


async def _data(c, pane):
    mark = len(c.seen)
    await c.send({"t": "cmd", "action": "request_content", "pane": pane})
    r = await wait_after(c, mark, lambda m: m.get("t") == "content" and m.get("pane") == pane, 15)
    assert r is not None, "request_content 회신이 안 왔다"
    return r


def _tab_names(c):
    for m in reversed(c.seen):
        if m.get("t") == "status" and isinstance(m.get("windows"), list):
            return [w.get("name") for w in m["windows"]]
    return []


async def test_about_opens_with_its_data():
    async with cmd_server() as bb:
        c = await bb.connect(cols=100, rows=30)
        await ready(c)
        pane, _ = await _open(c, "about")
        r = await _data(c, pane)
        assert r.get("kind") == "about", r
        d = r.get("data") or {}
        assert d.get("app", {}).get("name") == "pytmux", d
        assert "MIT" in (d["app"].get("license_text") or ""), d["app"]
        assert d.get("server", {}).get("version"), d.get("server")
        assert isinstance(d.get("deps"), list), d
        await c.pump(0.5)
        assert "https://pytmux.woojinkim.org/" in screen_text(c.seen, pane), "폴백 글이 패널에 없다"
        assert "about" in _tab_names(c), _tab_names(c)


def _feed_dates():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(root, "docs", "landing", "changes.html"), encoding="utf-8") as fh:
        html = fh.read()
    ids = re.findall(r'<section\s+class="cl-day"\s+id="d-(\d{4}-\d{2}-\d{2})"', html)
    return sorted(ids, reverse=True)


async def test_release_note_carries_one_version_per_feed_section_newest_first():
    want = _feed_dates()
    assert want, "피드에 판이 없다 — 시험의 전제가 무너졌다"
    async with cmd_server() as bb:
        c = await bb.connect(cols=100, rows=30)
        await ready(c)
        pane, _ = await _open(c, "release-note")
        r = await _data(c, pane)
        d = r.get("data") or {}
        assert d.get("site") == "https://pytmux.woojinkim.org/changes", d.get("site")
        got = d.get("versions") or []
        assert [v.get("date") for v in got] == want, ([v.get("date") for v in got][:5], want[:5])
        for v in got:
            assert v.get("items"), f"판 {v['date']} 에 항목이 없다"
            assert all(i.get("text") and i.get("md") and isinstance(i.get("depth"), int) for i in v["items"]), v
            assert any(i["depth"] == 0 for i in v["items"]), v["date"]
        assert any(i["depth"] > 0 for v in got for i in v["items"]), "하위 항목(depth>0)이 하나도 없다"
        await c.pump(0.5)
        assert want[0] in screen_text(c.seen, pane), "폴백 글(최신 판 줄)이 패널에 없다"


async def test_opening_the_same_kind_again_goes_to_that_tab():
    async with cmd_server() as bb:
        c = await bb.connect(cols=100, rows=30)
        await ready(c)
        first, _ = await _open(c, "about")
        await c.send({"t": "cmd", "action": "select_window", "index": 0})
        await c.quiet(0.5)
        again, lay = await _open(c, "about")
        assert again == first, (first, again)
        assert _tab_names(c).count("about") == 1, _tab_names(c)


async def test_an_unknown_kind_gets_a_notice_and_no_tab():
    async with cmd_server() as bb:
        c = await bb.connect(cols=100, rows=30)
        await ready(c)
        mark = len(c.seen)
        await c.send({"t": "cmd", "action": "open_content", "kind": "no-such-kind"})
        n = await wait_after(c, mark, lambda m: m.get("t") == "notice", 10)
        assert n is not None and n.get("key") == "msg.content_kind_unknown", n
        assert not any(_content_panes(m) for m in c.seen[mark:] if m.get("t") == "layout")
