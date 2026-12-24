"""정본 클라가 **서버가 지은 스펙 판의 글**을 제 로케일로 읽는다(pytmux-1046 후속).

# 무엇이 결함이었나

서버는 `set_locale` 을 부르지 않아 늘 ko 로 짓는다. Rust GUI 는 스펙의 글을 `PluginScreen::say_*`
로 다시 지어 영어로 그리는데, 정본의 스펙 판(`clientspec.PluginListScreen` · 글 판
`client._open_plugin_text` · 확인 판 `_open_plugin_confirm`)은 서버가 지은 글을 **그대로** 그렸다.
그래서 영어 정본 클라에서 턴 판의 제목 «Claude 턴» · 머리줄 · 꼬리줄 · 줄의 덧말 · 상세의
구분줄이 전부 한국어였다(실측 2026-12-24).

# 재는 것

- **그리는 호출부까지**: 진짜 판을 띄워 위젯의 글을 읽는다(값을 만드는 `clientspec.say*` 만 재면
  판이 그 함수를 안 불러도 통과한다).
- **말은 영어 · 자료는 그대로**: 프롬프트·답이 카탈로그의 한국어 원문과 우연히 같아도(`토글` ·
  `(큐 비어 있음)`) 번역되지 않는다.
- **ko 는 한 바이트도 안 달라진다**: ko 클라가 그린 글 == 서버가 지은 글(종전 조립식 그대로).
- **클라 프로세스의 카탈로그**: 판 모듈을 읽은 적 없는 프로세스에서도 서버가 보내는 글이 전부
  옮겨진다(스위트는 서버와 클라가 한 프로세스라 이 함정을 가린다 — 서브프로세스로 잰다).
- **재료를 버리는 꼴**(`x, _spec = i18n.phrase(…)`)이 소스에 없다.

되돌리면 떨어져야 하는 변이(전부 확인했다 — 보고서):
  · 목록 판이 `say`/`row_line` 대신 날것을 그린다 · 글 판/확인 판이 `clientspec.say*` 를 안 부른다
  · `say_label` 이 재료 없는 줄에 원문 키 번역을 건다 · `say_text` 가 재료 없는 줄을 번역한다
  · `turns.*` 등록을 판 모듈로 되돌린다
  (`_ow_spec` 이 재료를 다시 버린다 — 는 그 물음을 짓던 파일 관리자가 은퇴해 함께 걷혔다 · pytmux-1057.
   재료를 버리는 꼴 전반은 `test_no_server_code_drops_the_ingredients_of_a_phrase` 가 계속 잰다.)
"""
import ast
import glob
import json
import os
import subprocess
import sys

import harness  # noqa: F401  (러너 위생 · 경로 설정)
from harness import info_shown, patched, wait_info_settled, wait_mounted, wait_until

from pytmuxlib import clientspec, closeask, i18n
from pytmuxlib import p4changes as p4_feature
from pytmuxlib.p4changes import server as p4_server

import test_claude_turns_panel as turns_fixture
from test_client import _with_app

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _raw_row_line(row):
    """종전 `clientspec.row_line` 그대로 — «ko 는 종전과 같다» 의 답지(서버 글을 날로 조립)."""
    cols = [str(c) for c in (row.get("cols") or []) if str(c)]
    label = str(row.get("label") or "")
    if len(cols) >= 3:
        return f"{cols[0]:>3}  {cols[1]}  {label}   · {' · '.join(cols[2:])}"
    if cols:
        return f"{'  '.join(cols)}  {label}"
    return label


async def _turn_specs():
    """**서버가 짓는 그대로**의 턴 목록·상세 스펙(ko). 끊긴 턴 하나와, 프롬프트·답이 카탈로그의
    한국어 원문과 같은 턴 하나를 둔다(`토글` → Toggle · `(큐 비어 있음)` → (queue empty) 가 표에 있다)."""
    assert i18n.get_locale() == "ko"
    path, srv, sess = turns_fixture._setup(
        turns_fixture._user("첫 질문") + turns_fixture._answer("첫 답", tool="t1")
        + turns_fixture._user("끊긴 것") + turns_fixture._user("[Request interrupted by user]")
        + turns_fixture._user("토글") + turns_fixture._answer("(큐 비어 있음)"))
    try:
        state = {}
        lst = await turns_fixture._open(srv, sess, (), state=state)
        cut = await turns_fixture._action(
            srv, sess, {"id": "claude-turns", "do": "detail", "row": 1, "input": "1:1"}, state)
        last = await turns_fixture._action(
            srv, sess, {"id": "claude-turns", "do": "detail", "row": 2, "input": "1:2"}, state)
    finally:
        os.unlink(path)
    return os.path.basename(path), lst, cut, last


def _list_drawn(scr):
    from textual.widgets import Label
    text = {k: str(scr.query_one("#" + k, Label).render())
            for k in ("pltitle", "plhead", "plnote", "plhint")}
    text["rows"] = [str(lb.render()) for lb in scr.query("#pllist ListItem Label")]
    return text


async def _draw(app, pilot, lang, specs):
    """`lang` 로케일의 클라에 스펙들을 차례로 보내 **판에 그려진 글**을 모은다."""
    drawn = []
    prev = i18n.get_locale()
    i18n.set_locale(lang)
    try:
        for spec in specs:
            app._dispatch(spec)
            if spec["kind"] == "list":
                scr = await wait_mounted(pilot, "PluginListScreen", "#pllist")
                assert await wait_until(
                    pilot, lambda: len(scr.query("#pllist ListItem Label")) == len(spec["rows"])), scr
                drawn.append(_list_drawn(scr))
            elif spec["kind"] == "confirm":
                scr = await wait_mounted(pilot, "ConfirmScreen", "#confirmmsg")
                drawn.append({"message": scr._message})
            else:
                scr = await wait_info_settled(pilot)
                assert scr.__class__.__name__ == "InfoScreen", scr
                drawn.append({"title": scr._title, "lines": info_shown(scr)})
            scr.dismiss()
            await wait_until(pilot, lambda: app.screen is not scr)
    finally:
        i18n.set_locale(prev)
    return drawn


# ── 그리는 호출부: 턴 판(목록 · 상세) ─────────────────────────────────────────
async def test_an_english_client_draws_the_turns_panel_in_english_and_leaves_the_data():
    name, lst, cut, last = await _turn_specs()
    # 대조군 — 서버가 지은 글은 한국어다(이것이 영어였다면 아래는 아무것도 못 잰다).
    assert lst["title"] == "Claude 턴" and lst["rows"][1]["label"] == "끊긴 것  (중단됨)", lst
    assert "──── 답 ────" in last["text"].split("\n"), last["text"]

    async def body(app, pilot, srv):
        en_list, en_cut, en_last = await _draw(app, pilot, "en", [lst, cut, last])
        # 목록 — 제목·머리줄·꼬리줄·줄의 덧말은 말이다.
        assert en_list["pltitle"] == "Claude turns", en_list
        assert en_list["plhead"] == f"{name} · session guessed (no input history)", en_list
        assert en_list["plhint"] == \
            "↑↓ move · Enter detail · c copy turn · p prompt · r answer · Esc close", en_list
        rows = en_list["rows"]
        assert len(rows) == 3, rows
        # 프롬프트는 자료(그대로) · 셋째 칸은 말(재료 `col2`).
        assert "첫 질문" in rows[0] and rows[0].endswith("· answer 3 chars · tools 1"), rows
        # 끊긴 줄의 «(중단됨)» 은 말(재료 `label`) — 프롬프트 «끊긴 것» 은 그 재료의 값이라 그대로.
        assert "끊긴 것  (interrupted)" in rows[1], rows
        # ★ 자료가 카탈로그의 원문과 같아도 번역하지 않는다(`토글` → Toggle 이 표에 있다).
        assert _in("en", i18n.from_ko, "토글") == "Toggle"              # 대조군: 표에 있다
        assert "토글" in rows[2] and "Toggle" not in rows[2], rows
        # 상세(끊긴 턴) — 제목과 «(중단됨)» 줄.
        assert en_cut["title"] == "Turn #2", en_cut
        assert en_cut["lines"][:2] == ["끊긴 것", "(interrupted)"], en_cut
        # 상세(마지막 턴) — 구분줄은 말, 프롬프트·답은 자료(답 한 줄이 표의 원문과 같아도 그대로).
        assert _in("en", i18n.from_ko, "(큐 비어 있음)") == "(queue empty)"   # 대조군
        assert en_last["title"] == "Turn #3", en_last
        assert en_last["lines"] == ["토글", "", "──── answer ────", "(큐 비어 있음)",
                                    "", "↑↓ scroll · Esc back to list"], en_last
        for said in (en_list["pltitle"], en_list["plhint"], en_cut["title"], en_last["lines"][-1]):
            assert not any("가" <= ch <= "힣" for ch in said), said

        # ko 클라 — 서버가 지은 글 **그대로**(종전 조립식과 한 글자도 안 다르다).
        ko_list, ko_cut, ko_last = await _draw(app, pilot, "ko", [lst, cut, last])
        assert ko_list == {"pltitle": lst["title"], "plhead": lst["head"], "plnote": lst["note"],
                           "plhint": lst["hint"],
                           "rows": [_raw_row_line(r) for r in lst["rows"]]}, ko_list
        for drawn, spec in ((ko_cut, cut), (ko_last, last)):
            assert drawn == {"title": spec["title"],
                             "lines": spec["text"].splitlines() + ["", spec["hint"]]}, drawn

    await _with_app(body, size=(110, 34))


# ── 그리는 호출부: 다른 기능의 판(목록) · 확인 판 · 빈 글 판의 한 줄 ─────────────
async def test_an_english_client_draws_other_features_specs_in_english():
    assert i18n.get_locale() == "ko"
    # p4changes 의 목록 판 — 꼬리줄은 고정 글(원문이 곧 키), 덧말은 재료째 실린 말(«오류: {err}»)이고
    # 그 안의 오류 글·제목의 포트·줄의 CL/날짜/유저/설명은 자료다. p4 는 부르지 않는다(답을 준다).
    # (종전에는 파일 관리자의 덮어쓰기 물음으로 쟀다 — 그 기능이 은퇴했다 · pytmux-1057. 줄의
    #  `label` 이 말인 경우는 위 턴 판 시험과 아래 규칙 시험이 잰다.)
    def p4_answer(server, sess, count, cwd=None):
        return {"t": "p4_changes", "info": {"port": "ssl:p4.test:1666"}, "err": "no such depot",
                "rows": [{"change": "42", "when": "2026-12-24", "user": "dev", "client": "ws",
                          "desc": "fix the thing"}]}

    with patched(p4_server, list_changes_msg=p4_answer):
        ow = p4_feature._changes_spec(None, None, 5, None)
    assert ow["kind"] == "list" and len(ow["rows"]) == 1, ow
    assert ow["note"] == "오류: no such depot", ow                          # 서버 글은 한국어다
    assert ow["hint"] == "↑↓ 이동 · Enter 상세 · Esc 닫기", ow
    raw_rows = [_raw_row_line(r) for r in ow["rows"]]
    # 앱이 도는 패널을 닫을 때의 확인 판 — 정본이 실제로 받는 `confirm` 스펙.
    ask = closeask.spec("kill_pane", ["python"])
    # 턴이 없는 상세 판 — 본문이 비면 `note` 한 줄을 그린다.
    empty = turns_fixture.panel._detail_spec((), "turns.no_file", 0)

    async def body(app, pilot, srv):
        en_ow, en_ask, en_empty = await _draw(app, pilot, "en", [ow, ask, empty])
        assert en_ow["pltitle"] == "submitted changelists — ssl:p4.test:1666", en_ow
        assert en_ow["plhint"] == "↑↓ move · Enter details · Esc close", en_ow
        assert en_ow["rows"] == raw_rows, en_ow                               # 줄은 전부 자료다
        # 오류 글은 자료(값으로 실려 그대로) · «오류:» 만 말.
        assert en_ow["plnote"] == "Error: no such depot", en_ow
        assert en_ask["message"] == "python is running in this pane. Close it anyway?", en_ask
        assert en_empty["lines"][0] == "Couldn't find this pane's Claude session transcript", en_empty

        ko_ow, ko_ask, ko_empty = await _draw(app, pilot, "ko", [ow, ask, empty])
        assert ko_ow == {"pltitle": ow["title"], "plhead": "", "plnote": ow["note"],
                         "plhint": ow["hint"], "rows": raw_rows}, ko_ow
        assert ko_ask["message"] == ask["title"], ko_ask
        assert ko_empty["lines"][0] == empty["note"], ko_empty

    await _with_app(body, size=(110, 34))


# ── 규칙: 어느 칸이 말이고 어느 칸이 자료인가(Rust `say_*` 와 같은 표) ───────────
def _in(lang, fn, *args):
    prev = i18n.get_locale()
    i18n.set_locale(lang)
    try:
        return fn(*args)
    finally:
        i18n.set_locale(prev)


def test_which_fields_are_words_and_which_are_data():
    # 기능이 칸에 적는 말 하나(카탈로그에 있는 글 · 종전 표본은 은퇴한 파일 관리자의 `<상위>` 였다).
    up_ko, up_en = i18n._CATALOG["ko"]["p4cl.no_detail"], i18n._CATALOG["en"]["p4cl.no_detail"]
    assert up_ko != up_en
    # 줄의 칸 — 재료가 없으면 원문 키로(기능이 적은 말이다) · 재료가 있으면 재료로.
    row = {"label": "토글", "cols": [up_ko, "600초 이상", "", "a.txt"],
           "i18n": {"col1": {"fmt": "{pct}%/5h 사용", "args": {"pct": "7"}}}}
    assert _in("en", clientspec.say_cols, row) == [up_en, "7%/5h used", "", "a.txt"]
    assert _in("ko", clientspec.say_cols, row) == row["cols"]
    # 줄의 글 — 재료가 없으면 **자료**(원문 키로도 안 찾는다) · 재료가 오면 말.
    assert _in("en", clientspec.say_label, row) == "토글"
    said = dict(row, i18n={"label": {"fmt": "{label}  (중단됨)", "args": {"label": "토글"}}})
    assert _in("en", clientspec.say_label, said) == "토글  (interrupted)"
    assert _in("ko", clientspec.say_label, dict(said, label="서버 글")) == "서버 글"
    # 재료의 차례는 **거르기 전** 칸 차례다 — 빈 칸이 앞에 있어도 밀리지 않는다.
    gap = {"label": "x", "cols": ["", "", "답 3자 · 도구 1"],
           "i18n": {"col2": {"fmt": "답 {chars}자 · 도구 {tools}",
                             "args": {"chars": "3", "tools": "1"}}}}
    assert _in("en", clientspec.row_line, gap) == "answer 3 chars · tools 1  x"
    assert _in("ko", clientspec.row_line, gap) == _raw_row_line(gap)

    # 스펙의 말 칸 — 재료가 있으면 재료로, 없으면 원문 키로, 모르는 글은 그대로.
    spec = {"title": "Claude 턴", "head": "s.jsonl · 이 패널의 세션", "hint": "모르는 글",
            "note": "", "i18n": {"head": {"fmt": "{file} · 이 패널의 세션",
                                          "args": {"file": "s.jsonl"}}}}
    assert _in("en", clientspec.say, spec, "title") == "Claude turns"
    assert _in("en", clientspec.say, spec, "head") == "s.jsonl · this pane's session"
    assert _in("en", clientspec.say, spec, "hint") == "모르는 글"
    assert _in("en", clientspec.say, spec, "note") == ""
    assert _in("en", clientspec.say, spec, "foot") == ""

    # 글 판의 본문 — ① 통째의 재료 ② 줄 재료(나머지 줄은 자료라 손대지 않는다) ③ 재료가 전혀
    # 없으면 통째를 원문 키로.
    body = "(큐 비어 있음)\n(중단됨)\n\n──── 도구 2 ────\n토글"
    lines = {"line1": {"fmt": "(중단됨)", "args": {}},
             "line3": {"fmt": "──── 도구 {n} ────", "args": {"n": "2"}}}
    text = {"text": body, "i18n": dict(lines)}
    assert _in("en", clientspec.say_text, text) == \
        "(큐 비어 있음)\n(interrupted)\n\n──── tools 2 ────\n토글"
    assert _in("ko", clientspec.say_text, text) == body
    whole = {"text": body, "i18n": dict(lines, text={"fmt": "턴 #{n}", "args": {"n": "7"}})}
    assert _in("en", clientspec.say_text, whole) == "Turn #7"
    assert _in("en", clientspec.say_text, {"text": "(큐 비어 있음)"}) == "(queue empty)"
    assert _in("en", clientspec.say_text, {"text": body}) == body
    # 줄 번호가 본문 밖이거나 재료가 비었으면 그 줄은 자료다.
    odd = {"text": "토글", "i18n": {"line9": {"fmt": "(중단됨)", "args": {}}, "line0": {"fmt": ""}}}
    assert _in("en", clientspec.say_text, odd) == "토글"
    # 부르는 쪽이 자른 본문을 주면 그것을 옮긴다(크기 상한 — `_open_plugin_text`).
    assert _in("en", clientspec.say_text, text, "토글\n(중단됨)") == "토글\n(interrupted)"


def test_the_ingredients_are_someone_elses_bytes():
    """재료는 남(서버·상류)이 보낸 값이다 — 모양이 틀려도 죽지 않고 서버 글로 떨어지며, 자리는
    `{이름}` 만 채운다(`safe_format` 과 같은 이유 · 검수 2026-09-04 S4)."""
    for bad in (None, "x", 7, [], {"title": "x"}, {"title": {"fmt": 7}}, {"title": {"args": {}}},
                {"title": {"fmt": "", "args": {"n": "1"}}}):
        assert _in("en", clientspec.say, {"title": "Claude 턴", "i18n": bad}, "title") \
            == "Claude turns", bad
        assert _in("en", clientspec.say_label, {"label": "이름", "i18n": bad}) == "이름", bad
        assert _in("en", clientspec.say_cols, {"cols": ["a"], "i18n": bad}) == ["a"], bad
        assert _in("en", clientspec.say_text, {"text": "a\nb", "i18n": bad}) == "a\nb", bad
    # 값이 문자열이 아니어도 글이 된다 · 모르는 자리는 그대로 남는다.
    got = _in("en", i18n.say, {"t": {"fmt": "턴 #{n}", "args": {"n": 3}}}, "t", "x")
    assert got == "Turn #3", got
    assert _in("en", i18n.say, {"t": {"fmt": "턴 #{n}", "args": "x"}}, "t", "x") == "Turn #{n}"
    # 속성·첨자·서식 지정은 글자 그대로 — 형식 문자열로 읽지 않는다.
    evil = {"t": {"fmt": "{a.__class__} {a:>99999999} {a}", "args": {"a": "v"}}}
    assert _in("en", i18n.say, evil, "t", "x") == "{a.__class__} {a:>99999999} v"
    # 값 안의 `{…}` 는 자료다 — 다른 자리의 값으로 다시 채워지지 않는다.
    nested = {"t": {"fmt": "답 {chars}자 · 도구 {tools}", "args": {"chars": "{tools}", "tools": "2"}}}
    assert _in("en", i18n.say, nested, "t", "x") == "answer {tools} chars · tools 2"
    # ko 클라는 재료가 무엇이든 서버가 지은 글 그대로다.
    assert _in("ko", i18n.say, evil, "t", "서버 글") == "서버 글"


# ── 원문 색인: 겹치는 원문의 차례 · 서버 글에는 겹침이 없다 ────────────────────
def _collisions():
    ko, en = i18n._CATALOG["ko"], i18n._CATALOG["en"]
    seen = {}
    for key, text in ko.items():
        if key in en:
            seen.setdefault(text, set()).add(en[key])
    return {text: said for text, said in seen.items() if len(said) > 1}


def test_colliding_originals_are_resolved_in_a_fixed_order():
    """같은 한국어 원문에 영어가 둘이면 ① 원문을 키로 직접 등록한 것 ② 키 이름 차례로 첫째.
    import 차례에 기대지 않는다 — 등록 차례를 뒤집어도 답이 같다."""
    ko, en = i18n._CATALOG["ko"], i18n._CATALOG["en"]
    junk = ("zz.spec_i18n_probe", "aa.spec_i18n_probe", "겹친 원문 ⓟ")
    try:
        # 뒤에 오는 키를 **먼저** 등록한다.
        i18n.register({"ko": {junk[0]: "겹친 원문 ⓟ"}, "en": {junk[0]: "late key"}})
        assert _in("en", i18n.from_ko, "겹친 원문 ⓟ") == "late key"
        i18n.register({"ko": {junk[1]: "겹친 원문 ⓟ"}, "en": {junk[1]: "early key"}})
        assert _in("en", i18n.from_ko, "겹친 원문 ⓟ") == "early key"       # 색인이 다시 지어졌다
        i18n.register({"ko": {junk[2]: "겹친 원문 ⓟ"}, "en": {junk[2]: "direct"}})
        assert _in("en", i18n.from_ko, "겹친 원문 ⓟ") == "direct"
        assert _in("ko", i18n.from_ko, "겹친 원문 ⓟ") == "겹친 원문 ⓟ"
    finally:
        for key in junk:
            ko.pop(key, None)
            en.pop(key, None)
        i18n.register({})                       # 색인을 버린다
    assert _in("en", i18n.from_ko, "겹친 원문 ⓟ") == "겹친 원문 ⓟ"
    assert _in("en", i18n.from_ko, "") == ""


def _server_strings():
    """서버가 소켓 너머로 보내는 글의 ko→en 짝(정본에서 뽑은 픽스처 — `gen_server_strings.py`)."""
    path = os.path.join(ROOT, "client", "crates", "proto", "tests", "fixtures",
                        "server_strings.json")
    with open(path, encoding="utf-8") as fp:
        doc = json.load(fp)
    pairs = {}
    for part in ("fixed", "formatted_en", "carried"):
        assert doc[part], part
        pairs.update(doc[part])
    # 바닥 — 이름 동기화 규칙 편집기의 글 열넷(`nsync.*` · `nsmsg.saved`)이 pytmux-1056 에서 빠져 91 이 됐다.
    assert len(pairs) > 80, len(pairs)
    return pairs


_CLIENT_PROBE = r"""
import importlib, json, sys
sys.path.insert(0, sys.argv[1])
import pytmuxlib.client                              # 정본 클라가 읽는 것
from pytmuxlib import features, i18n
features.import_all()                                # (client.py 가 기동 때 부른다)
assert 'pytmuxlib.claude.turnspanel' not in sys.modules, '판 모듈이 import 됨(격리 실패)'
pairs = json.loads(sys.stdin.read())
i18n.set_locale('en')
wrong = {ko: i18n.from_ko(ko) for ko, en in pairs.items() if i18n.from_ko(ko) != en}
sys.stdout.write(json.dumps(wrong))
"""


def test_a_client_process_translates_every_string_the_server_ships():
    """클라 프로세스는 서버 쪽 판 모듈을 읽지 않는다 — 그래도 **서버가 보내는 글 전부**가 그
    프로세스의 원문 색인에서 정본의 영어로 풀려야 한다.

    스위트는 서버와 클라가 한 프로세스라 «등록이 서버만 읽는 모듈에 있다» 를 못 본다(`turns.*` 가
    그랬다 — 판 모듈 `turnspanel` 은 서버가 판을 열 때에야 import 된다). 그래서 **서브프로세스**
    에서 클라가 읽는 것만 읽고 잰다. 같은 원문이 겹쳐 다른 영어가 뽑혀도 여기서 운다."""
    env = dict(os.environ)
    env.pop("NO_COLOR", None)
    out = subprocess.run([sys.executable, "-c", _CLIENT_PROBE, ROOT],
                         input=json.dumps(_server_strings()), capture_output=True, text=True,
                         encoding="utf-8", env=env, timeout=180)
    assert out.returncode == 0, out.stderr
    wrong = json.loads(out.stdout)
    assert not wrong, (f"클라 프로세스가 서버 글 {len(wrong)}개를 못 옮긴다(원문 → 클라가 낸 글): "
                       f"{dict(list(wrong.items())[:5])} — 그 글의 `i18n.register` 가 클라가 읽는 "
                       f"모듈(기능 패키지의 `__init__`)에 있어야 한다")


def test_no_server_string_shares_its_original_with_another_translation():
    """겹치는 원문(같은 ko · 다른 en)은 지금 전부 클라 로컬 글이다. 서버가 보내는 글이 겹치기
    시작하면 원문만으로는 어느 영어인지 못 가른다 — 그때는 원문을 달리 적거나 재료에 키를 싣는다."""
    from pytmuxlib import clientdiag, clientutil, features  # noqa: F401  (import 때 register)
    features.import_all()
    clash = _collisions()
    assert clash, "겹치는 원문이 하나도 없다 — 이 시험이 아무것도 안 잰다(고르는 차례도 못 잰다)"
    shipped = set(_server_strings())
    assert not shipped & set(clash), {k: clash[k] for k in shipped & set(clash)}


# ── 보내는 쪽: 재료를 버리지 않는다 ───────────────────────────────────────────
def _dropped_phrases(source, path="<src>"):
    """`i18n.phrase(…)` 가 돌려준 **재료를 버리는 꼴**을 찾는다 `(줄 번호, 까닭)`.

    `gen_server_strings.py` 는 «`phrase("키"` 호출이 소스에 있나» 만 센다 — 호출은 있는데 재료를
    버리면(글만 스펙에 싣는다) 그 게이트는 초록이고 영어 클라에는 한국어가 뜬다. 잡는 꼴:
      · `글, _재료 = phrase(…)`  — 둘째 이름이 `_` 로 시작한다
      · `글, 재료 = phrase(…)`   — 그 이름을 그 함수 안에서 한 번도 안 읽는다
      · `phrase(…)[0]`           — 글만 꺼낸다"""
    def is_phrase(node):
        return isinstance(node, ast.Call) and (
            (isinstance(node.func, ast.Attribute) and node.func.attr == "phrase")
            or (isinstance(node.func, ast.Name) and node.func.id == "phrase"))

    found = []
    tree = ast.parse(source, path)
    scopes = [n for n in ast.walk(tree)
              if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Module))]
    for scope in scopes:
        inner = {id(n) for sub in ast.walk(scope) if sub is not scope
                 and isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef))
                 for n in ast.walk(sub)}
        own = [n for n in ast.walk(scope) if id(n) not in inner]
        # 안쪽 함수가 읽는 이름도 «읽었다» 로 친다(클로저).
        read = {n.id for n in ast.walk(scope)
                if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}
        for node in own:
            if isinstance(node, ast.Subscript) and is_phrase(node.value):
                found.append((node.lineno, "phrase(…)[…] — 글만 꺼낸다"))
            if not (isinstance(node, ast.Assign) and is_phrase(node.value)):
                continue
            for target in node.targets:
                if not (isinstance(target, ast.Tuple) and len(target.elts) == 2):
                    continue
                second = target.elts[1]
                if isinstance(second, ast.Name):
                    if second.id.startswith("_"):
                        found.append((node.lineno, f"재료를 `{second.id}` 로 버린다"))
                    elif second.id not in read:
                        found.append((node.lineno, f"재료 `{second.id}` 를 안 쓴다"))
    return found


def test_no_server_code_drops_the_ingredients_of_a_phrase():
    # 자가 검사 — 세 꼴을 실제로 잡고, 쓰는 꼴은 안 잡는다.
    bad = ("def f():\n    a, _spec = i18n.phrase('k')\n    return a\n"
           "def g():\n    a, spec = i18n.phrase('k')\n    return a\n"
           "def h():\n    return i18n.phrase('k')[0]\n")
    assert [why.split(" ")[0] for _ln, why in _dropped_phrases(bad)] == \
        ["재료를", "재료", "phrase(…)[…]"], _dropped_phrases(bad)
    good = ("def f():\n    a, spec = i18n.phrase('k')\n    return {'t': a, 'i18n': {'t': spec}}\n"
            "def g():\n    a, carried['note'] = i18n.phrase('k')\n    return a\n"
            "def h():\n    return i18n.phrase('k')\n"
            "def k():\n    a, spec = phrase('k')\n    def inner():\n        return spec\n    return a\n")
    assert _dropped_phrases(good) == [], _dropped_phrases(good)

    calls, dropped = 0, []
    for path in sorted(glob.glob(os.path.join(ROOT, "pytmuxlib", "**", "*.py"), recursive=True)):
        with open(path, encoding="utf-8") as fp:
            source = fp.read()
        calls += source.count("i18n.phrase(")
        rel = os.path.relpath(path, ROOT).replace(os.sep, "/")
        dropped += [f"{rel}:{ln} {why}" for ln, why in _dropped_phrases(source, rel)]
    # 바닥 40→20(pytmux-1057): 파일 관리자(mdir)가 은퇴해 그 패키지의 호출이 사라졌다(실측 25).
    assert calls >= 20, f"`i18n.phrase(` 호출을 {calls}개밖에 못 찾았다 — 스캐너가 눈을 감았다"
    assert not dropped, ("재료를 버리는 `i18n.phrase` — 글만 실으면 영어 클라에 한국어가 뜬다: "
                         f"{dropped}")


# (`test_the_overwrite_question_carries_what_it_says` — 파일 관리자 덮어쓰기 물음의 «외 N개» 와 고를 것
#  셋이 재료째 실리는지 — 는 그 물음(`mdir._ow_spec`)이 은퇴해 함께 걷었다 · pytmux-1057.)


# ── 호출부 배선: 판이 번역 함수를 실제로 부른다(한 프로세스 · 판을 안 띄우는 빠른 축) ──
def test_the_text_and_confirm_panels_read_the_spec_through_clientspec():
    """글 판·확인 판이 스펙의 글을 읽는 자리는 전부 `clientspec.say*` 다 — 날것(`msg.get("title")`)
    으로 읽는 줄이 다시 생기면 그 칸만 한국어로 남는다(위 판 시험이 행동으로 재고, 이것은 어느
    줄인지를 이름으로 말한다)."""
    from pytmuxlib import client
    with open(client.__file__, encoding="utf-8") as fp:
        tree = ast.parse(fp.read())
    spoken = {"title", "head", "hint", "scroll_hint", "note", "foot", "text"}
    for name, want in (("_open_plugin_text", {"title", "hint", "scroll_hint", "note"}),
                       ("_open_plugin_confirm", {"title", "note"})):
        fn = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == name)
        said, raw = set(), set()
        for node in ast.walk(fn):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                continue
            arg = node.args[-1] if node.args else None
            field = arg.value if isinstance(arg, ast.Constant) else None
            if node.func.attr == "say" and getattr(node.func.value, "id", "") == "clientspec":
                said.add(field)
            elif node.func.attr == "get" and getattr(node.func.value, "id", "") == "msg" \
                    and node.args and isinstance(node.args[0], ast.Constant):
                raw.add(node.args[0].value)
        assert want <= said, (name, said)
        # 본문(`text`)은 날로 읽어 자른 뒤 `say_text` 에 넘긴다 — 그 밖의 말 칸은 날로 안 읽는다.
        assert not (raw & spoken) - {"text"}, (name, raw & spoken)
    src = ast.unparse(next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)
                           and n.name == "_open_plugin_text"))
    assert "clientspec.say_text(msg, body)" in src, src
