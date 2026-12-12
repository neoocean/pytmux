"""Claude 프롬프트 직접 편집 — M3(pytmux-859): 입력박스 안 마우스(드래그 = 선택 · 클릭 = 커서 · 더블클릭 = 낱말).

엔진 = `pytmuxlib/claude/promptsel.py`(순수 `step` 의 `("mouse", 몸짓, 셀, 누른 셀, View, 시각)` 사건) ·
표 = `pytmuxlib/spec/claude_prompt_sel.json` 의 `mouse`. 자식 = `tests/_fake_prompt.py`(`mouse=True` 면
fullscreen 흉내 — SGR 누름을 커서 이동으로 받는다 · `honor_clicks=False` 는 그것을 안 받는 결함 주입).

  ① 엔진 골든 — (글 · 커서 · 마우스 모드 · 몸짓) → (자식이 받은 바이트 · 최종 커서 · psel · 복사 글).
  ② 폐루프 — 합성 클릭을 안 받는 앱에서도 ←/→ 로 맞는다 · 정착 전 몸짓은 줄에 선다 · 거절은 패널에
     아무것도 안 보낸다.
  ③ 정본 클라 접착 — 박스 안 누름만 잡는다 · 박스 밖 누름은 잡지 않고 선택이 서 있으면 `clear` 를 먼저
     (마우스 해제 조건) · 뗌이 몸짓 하나(point · drag · word)가 된다 · 설정 off · 옛 서버 대조군.
  ④ 서버 왕복 — 드래그가 실커서를 옮기고 두 클라가 같은 `psel` 을 받는다 · 마우스 추적 패널은 클릭 합성.
  ⑤ 호출부 — `clientwidgets` 의 세 마우스 처리기가 실제로 부른다.

변이(이 파일이 떨어져야 하는 것): `_goto` 의 클릭 합성 갈래 제거 → `test_golden_*` 의 fullscreen 칸 ·
`click_bytes` 가 늘 b"" → 같은 칸 · `_on_screen` 재시도 제거 → `test_ignored_click_falls_back_to_arrows` ·
`_mouse_release` 호출 제거 → `test_client_press_outside_box_releases_selection` · clientwidgets 의 호출
제거 → `test_mouse_call_sites_are_wired` · (pytmux-878 마우스) `_on_mouse` 의 끝 공백 탐침 갈래 제거 →
`test_878_*` 셋 + `test_server_878_*` + 골든 `click_past_line_end_*` · `_tail_line` 의 `include` 무시 · 끌기
방향 반전 → `test_878_mouse_endpoint_*` · 다시 푼 몸짓의 표지(`probed`) 버림 → `test_878_reissued_*`.
"""
import asyncio

import harness  # noqa: F401 (경로 설정)
from _fake_prompt import TOP, FakePrompt

from pytmuxlib.claude import promptsel as ps
from pytmuxlib.claude.claude import claude_input_map

ROW = TOP + 1          # 첫 입력 줄의 행
COL = 2                # 첫 글자의 열(`❯`+NBSP 뒤)


def _view(fp):
    xy = fp.cursor_xy()
    mouse = (2, True) if fp.mouse else (0, False)
    return ps.View(claude_input_map(fp.rows(), (), xy), None, xy, mouse)


def _drive(fp, events, st=None, *, settle_ticks=20, now=0.0):
    """사건마다 엔진에 먹이고 자식에 쓰고, 화면 사건을 몇 틱 돌려 정착시킨다. 사건 = 걸음 이름(str) 또는
    `(몸짓, 셀, 누른 셀)`."""
    st = st or ps.Sel()
    log = []

    def apply(acts):
        for a in acts:
            if a[0] == "send":
                fp.feed(a[1])
            log.append(a)

    for ev in events:
        if isinstance(ev, tuple):
            st, acts = ps.step(st, ("mouse", ev[0], ev[1], ev[2], _view(fp), now))
        else:
            st, acts = ps.step(st, ("motion", ev, _view(fp), now))
        apply(acts)
        for _ in range(settle_ticks):
            now += 0.03
            st, acts = ps.step(st, ("screen", _view(fp), now))
            apply(acts)
    return st, log


def _copied(log):
    return [a[1] for a in log if a[0] == "copy"]


def at(col, row=0):
    """글의 (줄, 글자 열) → 패널 셀 (행, 열)."""
    return (ROW + row, COL + col)


# ── ① 골든 ─────────────────────────────────────────────────────────────────
# (이름, 글, 커서, fullscreen, 사건들, 자식이 받은 바이트, 최종 커서, psel, 복사)
GOLDEN = [
    ("click_moves_cursor_arrows", "fix teh bug", None, False, [("point", at(4), None)],
     b"\x1b[D" * 7, 4, (), []),
    # 글 끝 너머 빈 칸 클릭(pytmux-878 마우스): 그 칸이 안 보이는 끝 공백일 수 있다 — 그 줄을 먼저 탐침한다
    # (→ 3 으로 아는 끝 → ^E). 공백이 없으면 ^E 가 무반응이고 다시 푼 클릭이 그 끝에 그대로 선다(종전 = → 3 뿐).
    ("click_past_line_end_goes_to_line_end", "one\ntwo", 0, False, [("point", at(30), None)],
     b"\x1b[C" * 3 + b"\x05", 3, (), []),
    ("click_below_box_goes_to_end", "one\ntwo", 0, False, [("point", (ROW + 5, COL), None)],
     b"\x1b[C" * 7, 7, (), []),
    ("click_fullscreen_synthesizes_sgr", "fix teh bug", None, True, [("point", at(4), None)],
     f"\x1b[<0;{COL + 5};{ROW + 1}M\x1b[<0;{COL + 5};{ROW + 1}m".encode(), 4, (), []),
    ("drag_forward_includes_release_glyph", "fix teh bug", None, False,
     [("drag", at(6), at(4)), "copy"],
     b"\x1b[D" * 4, 7, ((ROW, COL + 4, COL + 7),), ["teh"]),
    ("drag_backward_includes_press_glyph", "fix teh bug", None, False,
     [("drag", at(4), at(6)), "copy"],
     b"\x1b[D" * 7, 4, ((ROW, COL + 4, COL + 7),), ["teh"]),
    ("drag_fullscreen_two_lines", "first line\nsecond", None, True,
     [("drag", at(2, 1), at(6)), "copy"],
     # 복사 전에 첫 줄 끝 공백 탐침(pytmux-878): ← 4 로 그 줄 끝 → ^E → → 4 로 머리에 돌아온다.
     f"\x1b[<0;{COL + 4};{ROW + 2}M\x1b[<0;{COL + 4};{ROW + 2}m".encode()
     + b"\x1b[D" * 4 + b"\x05" + b"\x1b[C" * 4, 14,
     ((ROW, COL + 6, COL + 10), (ROW + 1, COL, COL + 3)), ["line\nsec"]),
    ("drag_off_the_bottom_selects_to_end", "abc def", 0, False,
     [("drag", (ROW + 6, COL), at(4)), "copy"],
     b"\x1b[C" * 7, 7, ((ROW, COL + 4, COL + 7),), ["def"]),
    ("word_uses_claude_boundaries", "fix teh bug", None, False, [("word", at(5), None), "copy"],
     b"\x1b[D" * 5 + b"\x1bb\x1bf", 7, ((ROW, COL + 4, COL + 7),), ["teh"]),
    ("wide_chars_cell_maps_to_cluster", "가나다 xy", None, False, [("drag", at(3), at(0)), "copy"],
     b"\x1b[D" * 4, 2, ((ROW, COL, COL + 4),), ["가나"]),
    ("click_on_cursor_sends_nothing", "abc", None, False, [("point", at(3), None)], b"", 3, (), []),
]


def test_golden_engine_mouse_bytes_cursor_psel_and_copy():
    for name, text, cur, mouse, events, want_bytes, want_cur, want_psel, want_copy in GOLDEN:
        fp = FakePrompt(text, cur)
        fp.mouse = mouse
        st, log = _drive(fp, events)
        assert fp.received == want_bytes, f"{name}: 바이트 {fp.received!r} != {want_bytes!r}"
        assert fp.cur == want_cur, f"{name}: 커서 {fp.cur} != {want_cur}"
        assert st.psel == want_psel, f"{name}: psel {st.psel} != {want_psel}"
        assert _copied(log) == want_copy, f"{name}: 복사 {_copied(log)} != {want_copy}"
        assert fp.typed == [] and fp.effort_changes == 0, name


# ── ①b 끝 공백 칸의 끝점(pytmux-878 마우스) ─────────────────────────────────────
# 실측(트래커 pytmux-878 코멘트 251153 · Claude v2.1.337 · ConPTY): 키 선택은 끝 공백을 지켰는데 마우스 끌기만
# 잃었다 — 끝점이 아직 안 본 끝 공백 칸에 떨어지면 `cell_hit` 이 보이는 글 끝으로 접었다(앵커 idx 5 → 3 ·
# 머리 쪽 공백 둘 빠짐). 이제 그 줄을 먼저 탐침(아는 끝 → ^E)해 확정한 뒤 같은 몸짓을 다시 푼다.
# 변이(이 표가 떨어져야 하는 것): `_on_mouse` 의 탐침 갈래 제거 → 전부 · `_tail_line` 의 `include` 무시(늘
# False) → `*_first_trailing_space` 둘 · 끌기 방향 뒤집기(`fwd` 반전) → 같은 둘.
TAIL = "abc   \n한글  \n\nxyz"

TAIL_GESTURES = [
    # (이름, 사건들, 기대 복사(원 버퍼 조각) 또는 None, 기대 최종 커서)
    ("live_drag1_press_in_trailing", [("drag", at(2, 3), at(5, 0)), "copy"], TAIL[5:], 16),
    ("live_drag2_release_in_trailing", [("drag", at(5, 1), at(1, 0)), "copy"], TAIL[1:11], 11),
    ("release_on_first_trailing_space", [("drag", at(4, 1), at(1, 0)), "copy"], TAIL[1:10], 10),
    ("backward_press_on_first_trailing_space", [("drag", at(1, 0), at(4, 1)), "copy"], TAIL[1:10], 1),
    ("point_on_hidden_trailing_space", [("point", at(5, 0), None)], None, 5),
    ("point_past_the_true_end", [("point", at(30, 1), None)], None, 11),
]


def test_878_mouse_endpoint_in_hidden_trailing_spaces_is_byte_exact():
    for mouse in (False, True):
        for name, events, want, want_cur in TAIL_GESTURES:
            name = f"{name}[fullscreen={mouse}]"
            fp = FakePrompt(TAIL)
            fp.mouse = mouse
            st, log = _drive(fp, events, settle_ticks=120)
            got = _copied(log)
            if want is None:
                assert got == [], (name, got)
            else:
                assert got and got[-1].encode("utf-8") == want.encode("utf-8"), f"{name}: 복사 {got!r} != {want!r}"
            assert fp.cur == want_cur, f"{name}: 커서 {fp.cur} != {want_cur}"
            assert b"\x05" in fp.received, f"{name}: 탐침(^E)이 안 돌았다"
            assert fp.text() == TAIL and fp.typed == [] and fp.effort_changes == 0, name
            assert st.probe is None and st.wait is None and not st.queue, (name, st)


def test_878_drag_anchor_in_trailing_paints_from_the_pressed_cell():
    """끌기 직후(복사 전) 칠한 첫 칸이 누른 공백 칸이다 — 종전에는 앵커가 글 끝으로 당겨져 COL+3 부터 칠했다."""
    fp = FakePrompt(TAIL)
    st, _log = _drive(fp, [("drag", at(2, 3), at(5, 0))], settle_ticks=120)
    assert st.anchor is not None and st.psel[0] == (ROW, COL + 5, COL + 6), st.psel
    assert 0 in st.exact, "누른 줄을 탐침으로 확정했다"


def test_878_reissued_gesture_does_not_probe_again():
    """탐침 뒤 다시 푸는 몸짓(`("mouse", …, True)`)은 줄이 끝내 확정되지 않았어도 또 탐침하지 않는다 — 한 번만
    (자식이 ^E 를 어떻게 받든 탐침이 돌고 도는 일이 없다). 변이: `_on_motion` 이 그 표지를 버리면 운다."""
    fp = FakePrompt(TAIL)
    st0 = ps.Sel(text=ps.normalized_text(TAIL))
    st, acts = ps._on_motion(st0, ("mouse", "point", at(5, 0), None, True), _view(fp), 0.0)
    sent = b"".join(a[1] for a in acts if a[0] == "send")
    # 아는 끝(보인 글 기준 11 → 3)으로 곧장 가고 ^E 를 줄에 세우지 않는다
    assert sent == b"\x1b[D" * 8 and not st.queue, (sent, st.queue)
    st, acts = ps._on_motion(st0, ("mouse", "point", at(5, 0), None), _view(fp), 0.0)
    assert st.queue == (("eol",), ("mouse", "point", at(5, 0), None, True)), st.queue    # 대조군


def test_click_clears_an_existing_selection():
    """클릭 한 번 = 커서 이동 · 선택 없음 — 키로 세운 선택이 클릭으로 풀린다."""
    fp = FakePrompt("fix teh bug")
    st, _ = _drive(fp, ["left", "left"])
    assert st.psel
    st, log = _drive(fp, [("point", at(1), None)], st)
    assert st.anchor is None and st.psel == () and ("psel", ()) in log
    assert fp.cur == 1


def test_ignored_click_falls_back_to_arrows():
    """합성 클릭을 안 받는 앱(결함 주입) — 엔진은 정착 마감 뒤 재판독해 ←/→ 로 맞춘다(폐루프)."""
    fp = FakePrompt("fix teh bug")
    fp.mouse, fp.honor_clicks = True, False
    st, _log = _drive(fp, [("drag", at(6), at(4))])
    assert fp.clicks == 2, "클릭(누름+뗌)을 한 번 합성했다"
    assert fp.cur == 7 and st.psel == ((ROW, COL + 4, COL + 7),), (fp.cur, st.psel)
    assert fp.received.endswith(b"\x1b[D" * 4), fp.received


def test_gesture_while_waiting_is_queued_and_the_last_wins():
    fp = FakePrompt("hello world")
    st = ps.Sel()
    st, a1 = ps.step(st, ("mouse", "point", at(2), None, _view(fp), 0.0))
    assert [a for a in a1 if a[0] == "send"] == [("send", b"\x1b[D" * 9)]
    st, a2 = ps.step(st, ("mouse", "point", at(8), None, _view(fp), 0.01))
    st, a3 = ps.step(st, ("mouse", "point", at(5), None, _view(fp), 0.02))
    assert a2 == [] and a3 == [] and st.queue == (("mouse", "point", at(5), None),)
    fp.feed(b"\x1b[D" * 9)
    st, a4 = ps.step(st, ("screen", _view(fp), 0.03))
    assert ("send", b"\x1b[C" * 3) in a4, a4


def test_refusal_sends_nothing_to_the_pane():
    """거절(붙여넣기 자리표시자 · 빈 글) — 마우스에는 종전 바이트가 없다: 패널로 아무것도 안 가고 사유만."""
    fp = FakePrompt("[Pasted text #1 +20 lines]")
    st, acts = ps.step(ps.Sel(), ("mouse", "point", at(3), None, _view(fp), 0.0))
    assert not [a for a in acts if a[0] in ("send", "pass")], acts
    assert ("notice", "placeholder") in acts
    fp = FakePrompt("")
    st, acts = ps.step(ps.Sel(), ("mouse", "drag", at(3), at(0), _view(fp), 0.0))
    assert acts == [("notice", "empty")]


def test_malformed_cells_are_ignored():
    fp = FakePrompt("abc")
    for cell, frm in ((None, None), ([1], None), ([1, "x"], None), ([True, 1], None), ([1, 2], [3])):
        st, acts = ps.step(ps.Sel(), ("mouse", "drag", cell, frm, _view(fp), 0.0))
        assert st == ps.Sel() and acts == [], (cell, frm)
    st, acts = ps.step(ps.Sel(), ("mouse", "lasso", at(1), None, _view(fp), 0.0))
    assert acts == []


def test_spec_mouse_table():
    assert ps.GESTURES == {"point", "drag", "word"} and ps.CLICK == "point"
    assert 0.2 <= ps.DOUBLE_CLICK_S <= 0.6
    assert ps.gesture_for(1, (3, 4), True, (3, 9), None, 0.0) == "drag"
    assert ps.gesture_for(1, (3, 4), False, (3, 4), None, 0.0) == "point"
    assert ps.gesture_for(1, (3, 4), False, (3, 4), (1, (3, 4), 0.0), 0.3) == "word"
    assert ps.gesture_for(1, (3, 4), False, (3, 4), (1, (3, 4), 0.0), 0.9) == "point", "늦은 두 번째"
    assert ps.gesture_for(1, (3, 4), False, (3, 4), (1, (3, 5), 0.0), 0.1) == "point", "다른 셀"
    assert ps.gesture_for(1, (3, 4), False, (3, 4), (2, (3, 4), 0.0), 0.1) == "point", "다른 패널"


# ── ③ 정본 클라 접착 ─────────────────────────────────────────────────────────
class _App:
    """정본 앱이 이 판정에 쓰는 것만 — 레이아웃 · Claude 상태 · 화면 · 서버 광고 · 설정 · 나가는 문."""

    def __init__(self, text="fix teh bug", *, psel=None, caps=True, active=True):
        fp = FakePrompt(text)
        self.pid = 1
        pane = {"id": 1, "x": 10, "y": 1, "w": 60, "h": 10, "active": active}
        if psel:
            pane["psel"] = psel
        other = {"id": 2, "x": 0, "y": 1, "w": 9, "h": 10, "active": not active}
        self.layout = {"panes": [pane, other], "active": 1 if active else 2}
        self.pane_claude = {1: {"id": 1, "claude": "idle"}}
        self.pane_content = {1: ([[(ln, {})] for ln in fp.rows()], fp.cursor_xy())}
        self.pane_wrap = {1: ()}
        self.mode = "normal"
        self.claude_edit_select = "on"
        self.mouse_drag_threshold = 3
        self._caps = caps
        self.sent = []

    def server_knows(self, name):
        return self._caps and name == ps.CAP

    def send_cmd(self, action, **kw):
        self.sent.append((action, kw))


def cx(col):
    """패널 1 의 글자 열 → 캔버스 x."""
    return 10 + COL + col


CY = 1 + ROW              # 첫 입력 줄의 캔버스 y


def test_client_click_in_box_is_a_point_gesture():
    app = _App()
    assert ps.client_mouse_down(app, cx(4), CY, 1, (False, False, False)) is True
    assert app.sent == [], "누름에는 아무것도 안 나간다(뗄 때 정한다)"
    assert ps.client_mouse_up(app, cx(4), CY, now=10.0) is True
    assert app.sent == [(ps.ACTION, {"motion": "point", "pane": 1, "cell": [ROW, COL + 4]})]


def test_client_drag_in_box_is_a_drag_gesture_with_the_press_as_anchor():
    app = _App()
    ps.client_mouse_down(app, cx(4), CY, 1, ())
    assert ps.client_mouse_move(app, cx(5), CY) is True
    assert ps.client_mouse_move(app, cx(9), CY + 40) is True     # 패널 밖으로 — 뗀 셀은 패널 안으로 자른다
    ps.client_mouse_up(app, cx(9), CY + 40, now=1.0)
    assert app.sent == [(ps.ACTION, {"motion": "drag", "pane": 1, "cell": [9, COL + 9],
                                     "from": [ROW, COL + 4]})], app.sent


def test_client_double_click_is_a_word_gesture():
    app = _App()
    for t in (5.0, 5.2):
        ps.client_mouse_down(app, cx(5), CY, 1, ())
        ps.client_mouse_up(app, cx(5), CY, now=t)
    assert [kw["motion"] for _a, kw in app.sent] == ["point", "word"]
    ps.client_mouse_down(app, cx(5), CY, 1, ())
    ps.client_mouse_up(app, cx(5), CY, now=5.3)
    assert app.sent[-1][1]["motion"] == "point", "세 번째는 다시 클릭(줄 선택은 없다)"


def test_client_press_outside_box_is_not_taken():
    """대조군 — 박스 밖(대화 줄 · 다른 패널 · 테두리 밖) 누름은 잡지 않고 아무것도 안 보낸다(선택이 없으면)."""
    app = _App()
    for x, y in ((cx(2), 1 + 0), (3, CY), (cx(2), 1 + ROW + 3)):
        assert ps.client_mouse_down(app, x, y, 1, ()) is False, (x, y)
        assert app._psel_mouse is None
    assert ps.client_mouse_move(app, cx(3), CY) is False
    assert ps.client_mouse_up(app, cx(3), CY) is False
    assert app.sent == []


def test_client_press_outside_box_releases_selection():
    """마우스 해제 조건 — 선택이 서 있을 때 잡지 않는 누름(박스 밖 · 다른 버튼 · 수식키)은 `clear` 를 먼저."""
    for x, y, button, mods in ((cx(2), 1, 1, ()), (cx(4), CY, 3, ()), (cx(4), CY, 1, (True, False, False)),
                               (3, CY, 1, ())):
        app = _App(psel=[[ROW, COL, COL + 3]])
        assert ps.client_mouse_down(app, x, y, button, mods) is False
        assert app.sent == [(ps.ACTION, {"motion": "clear", "pane": 1})], (x, y, button, mods, app.sent)
    # 박스 안 누름은 그 몸짓이 선택을 다시 정한다 — 따로 `clear` 를 안 보낸다.
    app = _App(psel=[[ROW, COL, COL + 3]])
    assert ps.client_mouse_down(app, cx(4), CY, 1, ()) is True and app.sent == []


def test_client_mouse_is_off_with_the_setting_or_an_old_server():
    for app in (_App(caps=False), _App()):
        if app._caps:
            app.claude_edit_select = "off"
        assert ps.client_mouse_down(app, cx(4), CY, 1, ()) is False
        assert app.sent == []
    app = _App()
    app.mode = "scroll"
    assert ps.client_mouse_down(app, cx(4), CY, 1, ()) is False
    app = _App()
    app.pane_claude = {1: {"id": 1, "claude": None}}
    assert ps.client_mouse_down(app, cx(4), CY, 1, ()) is False, "Claude 패널이 아니다"
    app = _App()
    app.layout["popup"] = {"id": 9}
    assert ps.client_mouse_down(app, cx(4), CY, 1, ()) is False, "팝업이 떠 있다"


def test_client_click_in_an_inactive_pane_focuses_it_first():
    app = _App(active=False)
    ps.client_mouse_down(app, cx(1), CY, 1, ())
    ps.client_mouse_up(app, cx(1), CY, now=0.0)
    assert app.sent == [("select_pane_id", {"id": 1}),
                        (ps.ACTION, {"motion": "point", "pane": 1, "cell": [ROW, COL + 1]})]


# ── ④ 서버 왕복 ─────────────────────────────────────────────────────────────
async def test_server_drag_and_click_round_trip():
    from harness import running_server, wait_for
    from pytmuxlib.protocol import write_msg
    from test_claude_prompt_sel import _frames, _hello, _last_psel, _scene
    async with running_server() as (srv, task, sock):
        sess, p, fp = await _scene(srv, "fix teh bug in parser")
        ra, wa = await _hello(sock, srv)
        rb, wb = await _hello(sock, srv)
        sa, sb = [], []
        await _frames(ra, sa, lambda s: any(m.get("t") == "full" for m in s))
        await _frames(rb, sb, lambda s: any(m.get("t") == "full" for m in s))
        await write_msg(wa, {"t": "cmd", "action": "prompt_sel", "motion": "drag", "pane": p.id,
                             "cell": list(at(6)), "from": list(at(4))})
        assert await wait_for(lambda: getattr(p, "_psel", None) is not None and p._psel.wait is None
                              and fp.cur == 7)
        want = [[ROW, COL + 4, COL + 7]]
        assert await _frames(ra, sa, lambda s: _last_psel(s, p.id) == want), _last_psel(sa, p.id)
        assert await _frames(rb, sb, lambda s: _last_psel(s, p.id) == want), _last_psel(sb, p.id)
        await write_msg(wa, {"t": "cmd", "action": "prompt_sel", "motion": "copy", "pane": p.id})
        assert await _frames(ra, sa, lambda s: any(m.get("t") == "selection" for m in s))
        assert [m["text"] for m in sa if m.get("t") == "selection"] == ["teh"]
        # 클릭 = 커서만 · 선택 해제 — 두 클라 모두 칸이 사라진다
        await write_msg(wb, {"t": "cmd", "action": "prompt_sel", "motion": "point", "pane": p.id,
                             "cell": list(at(0))})
        assert await wait_for(lambda: fp.cur == 0)
        assert await _frames(ra, sa, lambda s: _last_psel(s, p.id) is None)
        assert fp.typed == []
        for w in (wa, wb):
            w.close()


async def test_server_878_drag_from_hidden_trailing_space_copies_byte_exact():
    """pytmux-878 마우스 — 실측 끌기 1(앵커 = 안 보이던 끝 공백 칸)을 서버 왕복으로: 끌기가 그 줄을 탐침(^E)하고
    복사 회신이 원 버퍼와 바이트로 같다(종전: 앵커가 글 끝으로 당겨져 `␣␣␣⏎…`). 마우스 추적 패널."""
    from harness import running_server, wait_for
    from pytmuxlib.protocol import write_msg
    from test_claude_prompt_sel import _frames, _hello, _scene
    async with running_server() as (srv, task, sock):
        sess, p, fp = await _scene(srv, TAIL)
        fp.mouse = True
        p.mouse_track, p.mouse_sgr = 2, True
        ra, wa = await _hello(sock, srv)
        sa = []
        await _frames(ra, sa, lambda s: any(m.get("t") == "full" for m in s))
        await write_msg(wa, {"t": "cmd", "action": "prompt_sel", "motion": "drag", "pane": p.id,
                             "cell": list(at(2, 3)), "from": list(at(5, 0))})
        assert await wait_for(lambda: getattr(p, "_psel", None) is not None and p._psel.anchor is not None
                              and p._psel.wait is None and not p._psel.queue, timeout=8.0)
        assert b"\x05" in b"".join(p.pty.written), "끌기가 누른 줄을 탐침하지 않았다"
        assert 0 in p._psel.exact
        await write_msg(wa, {"t": "cmd", "action": "prompt_sel", "motion": "copy", "pane": p.id})
        assert await _frames(ra, sa, lambda s: any(m.get("t") == "selection" for m in s), timeout=8.0)
        got = [m["text"] for m in sa if m.get("t") == "selection"]
        assert [g.encode("utf-8") for g in got] == [TAIL[5:].encode("utf-8")], got
        assert fp.text() == TAIL and fp.typed == [] and fp.effort_changes == 0
        wa.close()


async def test_server_click_on_a_mouse_tracking_pane_is_synthesized():
    from harness import running_server, wait_for
    from pytmuxlib.protocol import write_msg
    from test_claude_prompt_sel import _hello, _scene
    async with running_server() as (srv, task, sock):
        sess, p, fp = await _scene(srv, "fix teh bug")
        fp.mouse = True
        p.mouse_track, p.mouse_sgr = 2, True
        ra, wa = await _hello(sock, srv)
        await write_msg(wa, {"t": "cmd", "action": "prompt_sel", "motion": "point", "pane": p.id,
                             "cell": list(at(4))})
        assert await wait_for(lambda: fp.cur == 4)
        assert p.pty.written[0] == f"\x1b[<0;{COL + 5};{ROW + 1}M\x1b[<0;{COL + 5};{ROW + 1}m".encode()
        # 스크롤백을 보는 패널이면 클라의 행이 라이브 화면의 행이 아니다 — 아무것도 안 한다.
        n = len(p.pty.written)
        p.scroll = 3
        await write_msg(wa, {"t": "cmd", "action": "prompt_sel", "motion": "point", "pane": p.id,
                             "cell": list(at(0))})
        await asyncio.sleep(0.3)
        assert len(p.pty.written) == n and fp.cur == 4
        p.scroll = 0
        wa.close()


# ── ⑤ 호출부 ───────────────────────────────────────────────────────────────
def test_mouse_call_sites_are_wired():
    """헬퍼만 재면 호출을 지워도 통과한다 — 부르는 자리를 소스로 잰다."""
    import inspect

    from pytmuxlib import clientwidgets, servercmd
    w = inspect.getsource(clientwidgets)
    assert "clientfeatures.prompt_mouse_down(" in w
    assert "clientfeatures.prompt_mouse_move(self.app, event.x, event.y)" in w
    assert "clientfeatures.prompt_mouse_up(self.app, event.x, event.y)" in w
    down = inspect.getsource(clientwidgets.MultiplexerView.on_mouse_down)
    # 팝업 관문 **뒤**, 평드래그 미결(`_sel_pending`)·Shift 넘김 **앞**이다.
    i = down.index("prompt_mouse_down")
    assert down.index("_popup_mouse_down") < i < down.index("self._sel_pending = (event.x, event.y)")
    assert 'msg.get("cell"), msg.get("from")' in inspect.getsource(servercmd)
