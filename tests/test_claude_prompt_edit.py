"""Claude 프롬프트 직접 편집 — M2(pytmux-855): 선택 지우기·대체·잘라내기를 «양끝 셀 검증» 폐루프로.

엔진 = `pytmuxlib/claude/promptedit.py`(순수 `step`) · 표 = `pytmuxlib/spec/claude_prompt_sel.json` 의 `edit`.
자식 = `tests/_fake_prompt.py`(실측 v2.1.337 반응 + 결함 주입 `fault=("few"|"many", k)` · `drop_pastes`).

  ① 엔진 골든 — (글 · 커서 · 고르기 · 연산 · 결함) → (자식이 받은 바이트, 끝 글, 끝 커서, 복구 분기, 실패?).
  ② 변이 — `verify` 호출을 빼면(«L 셀에 닿았으니 됐다») 골든이 운다(`test_mutation_*` 가 그 자리에서 잰다).
  ③ 서버 왕복(실 서버 + 가짜 패널) — 게이트가 합성 중 사용자 입력(두 클라)을 **온 차례 그대로** 놓는다 ·
     초안 회신은 요청 클라에만 · 연속 2회 어긋나면 그 패널의 선택 흉내가 꺼진다 · 되돌리기(`pundo`).
  ④ 정본 호출부 — `on_key` 가 선택 중 Backspace·Delete·Ctrl+X·글자를 편집 연산으로 · 초안이 작성창 시드로.
"""
import asyncio
import base64
import time

import harness  # noqa: F401 (경로 설정)
from _fake_prompt import PASTE_CLOSE, PASTE_OPEN, TOP, FakePrompt

from pytmuxlib.claude import promptedit as pe
from pytmuxlib.claude import promptsel as ps
from pytmuxlib.claude.claude import claude_input_map, fold_rows_text

ROW = TOP + 1
COL = 2
BS = b"\x7f"
R = b"\x1b[C"
L = b"\x1b[D"


def _view(fp, blocked=None):
    xy = fp.cursor_xy()
    return ps.View(claude_input_map(fp.rows(), (), xy), blocked, xy)


def _select(fp, motions):
    """M1 엔진으로 선택을 세운다(자식에 이동 키를 실제로 쓴다)."""
    st, now = ps.Sel(), 0.0
    for m in motions:
        st, acts = ps.step(st, ("motion", m, _view(fp), now))
        for a in acts:
            if a[0] == "send":
                fp.feed(a[1])
        for _ in range(12):
            now += 0.03
            st, acts = ps.step(st, ("screen", _view(fp), now))
            for a in acts:
                if a[0] == "send":
                    fp.feed(a[1])
    return st


def _edit(fp, motions, op, *, text="", typed=b"", undo=None, hold_at=None, frozen_after=None,
          ticks=400, sel=None):
    """선택을 세우고 편집 연산 하나를 끝까지 몬다. `typed` = 게이트가 붙든 사용자 입력(방출되면 자식에).
    `frozen_after` = 자식이 그만큼의 쓰기 뒤로 반응하지 않는다(게이트 상한 시험)."""
    st = sel if sel is not None else _select(fp, motions)
    mark = len(fp.received)
    now = 10.0
    out = {"copy": [], "draft": [], "notice": [], "done": None, "released": False, "pass": False,
           "dropped": False}
    writes = [0]
    # 접착이 하는 대로 — 게이트에 선 입력(대체를 연 글자가 첫 줄)을 `drop` 하면 그 글이 초안에 든다.
    gate = [("input", None, {"data": base64.b64encode(typed).decode()},
             "opener" if op == "replace" else "")] if typed else []
    dropped = [None]

    def apply(acts):
        for a in acts:
            k = a[0]
            if k in ("send", "paste"):
                writes[0] += 1
                if frozen_after is not None and writes[0] > frozen_after:
                    continue
                fp.feed(a[1] if k == "send" else PASTE_OPEN + a[1].encode() + PASTE_CLOSE)
            elif k == "release":
                out["released"] = True
                if typed:
                    fp.feed(typed)
            elif k == "drop":
                out["dropped"] = True
                dropped[0] = gate
            elif k == "done":
                out["done"] = (a[1], a[2], a[3])
            elif k == "pass":
                out["pass"] = True
            elif k == "draft":
                splice = a[2] if len(a) > 2 else None
                held = pe.held_text(dropped[0], splice[1] if splice else "") \
                    if dropped[0] is not None else None
                out["draft"].append(pe.splice_held(a[1], splice, held))
            elif k in ("copy", "notice"):
                out[k].append(a[1])

    ed, acts = pe.step(pe.Ed(), ("start", op, st, _view(fp), now, {"text": text, "undo": undo}))
    apply(acts)
    if hold_at is not None:
        ed, _ = pe.step(ed, ("hold", now + hold_at))
    for _ in range(ticks):
        if not ed.busy:
            break
        now += 0.03
        ed, acts = pe.step(ed, ("screen", _view(fp), now))
        apply(acts)
    out["bytes"] = fp.received[mark:]
    out["text"], out["cur"] = fp.text(), fp.cur
    return out


def _paste(s):
    return PASTE_OPEN + s.encode() + PASTE_CLOSE


# ── ① 골든 ─────────────────────────────────────────────────────────────────
# (이름, 글, 커서, 고르기, 연산, 결함, 자식이 받은 바이트, 끝 글, 끝 커서, 분기, 실패?)
GOLDEN = [
    # Shift+← 로 고르면 실커서가 L 에 있다 — →×(R−L) 로 R 에 세우고(셀 확인) 지운다.
    ("delete_left_sel", "fix teh bug", None, ["left"] * 3, "delete", None,
     R * 3 + BS * 1 + BS * 2, "fix teh ", 8, ("bulk",), False),
    # Shift+→ 로 고르면 실커서가 이미 R — → 없이 바로 Backspace.
    ("delete_right_sel_cursor_at_R", "fix teh bug", 4, ["right"] * 3, "delete", None,
     BS * 1 + BS * 2, "fix  bug", 4, ("bulk",), False),
    ("delete_cursor_at_L_walks_to_R", "fix teh bug", 7, ["left"] * 3, "delete", None,
     R * 3 + BS * 1 + BS * 2, "fix  bug", 4, ("bulk",), False),
    ("delete_two_lines_select_all", "first\nsecond", None, ["select_all"], "delete", None,
     BS * 10 + BS * 2, "", 0, ("bulk",), False),
    ("delete_mid_two_lines", "first line\nsecond", 8, ["down"], "delete", None,
     BS * 7 + BS * 2, "first li", 8, ("bulk",), False),
    ("delete_wide_chars", "abc 가나다 xyz", None, ["left"] * 5, "delete", None,
     R * 5 + BS * 3 + BS * 2, "abc 가나", 6, ("bulk",), False),
    ("delete_one_char", "abc", None, ["left"], "delete", None,
     R + BS, "ab", 2, ("bulk",), False),
    # 결함 주입 — 한 글자 덜 지움(few): 폐루프가 작은 묶음을 더 보낸다(실패가 아니다).
    ("few_extra_batch", "hello world", None, ["left"] * 5, "delete", ("few", 2),
     R * 5 + BS * 3 + BS * 3, "hello ", 6, ("bulk", "extra"), False),
    # 결함 주입 — 한 글자 더 지움(many · 마지막 Backspace): L 을 지나쳤다 → ① 조각 되넣기.
    ("many_chunk_paste_back", "hello world", None, ["left"] * 5, "delete", ("many", 5),
     R * 5 + BS * 3 + BS * 2 + _paste(" "), "hello ", 6, ("bulk", "chunk"), True),
    ("cut_copies_and_deletes", "fix teh bug", 7, ["left"] * 3, "cut", None,
     R * 3 + BS * 1 + BS * 2, "fix  bug", 4, ("bulk",), False),
]


def _run_golden(rows=GOLDEN):
    bad = []
    for name, text, cur, motions, op, fault, want_bytes, want_text, want_cur, branch, failed in rows:
        fp = FakePrompt(text, cur, fault=fault)
        got = _edit(fp, motions, op)
        row = (got["bytes"], got["text"], got["cur"], got["done"] and got["done"][0],
               got["done"] and got["done"][1])
        want = (want_bytes, want_text, want_cur, branch, failed)
        if row != want:
            bad.append((name, row, want))
    return bad


def test_golden_delete_and_recovery_branches():
    bad = _run_golden()
    assert not bad, "\n".join(f"{n}: 얻음 {g} · 기대 {w}" for n, g, w in bad)


def test_cut_copies_the_selection():
    fp = FakePrompt("fix teh bug", 7)
    got = _edit(fp, ["left"] * 3, "cut")
    assert got["copy"] == ["teh"] and got["text"] == "fix  bug"


def test_whole_replace_when_the_chunk_paste_is_lost():
    """① 조각 되넣기도 삼켜졌다 → ② 통째 대체(pytmux-854 의 공용 연산) + ←로 커서를 L 에."""
    fp = FakePrompt("hello world", fault=("many", 5))
    fp.drop_pastes = 1
    got = _edit(fp, ["left"] * 5, "delete")
    assert got["done"][:2] == (("bulk", "chunk", "whole"), True), got["done"]
    assert got["text"] == "hello " and got["cur"] == 6
    from pytmuxlib import promptreplace as pr
    # 통째 대체는 promptreplace 의 비우기를 **단계로** 쓴다(pytmux-861 결함 A) — 커서가 이미 버퍼 끝이라
    # End 단계는 건너뛴다(보내면 무반응 단계로 SETTLE_MAX 를 통째 기다린다).
    # Ctrl+U 단계가 칸을 비웠으니 남은 DEL 단계는 건너뛰고 곧바로 붙인다.
    _end, kills, _dels = pr.clear_stages("hello")
    assert got["bytes"].split(_paste(" "))[-1] == kills + _paste("hello "), got["bytes"]


def test_draft_when_whole_replace_fails_too():
    """③ 통째 대체도 안 맞는다 → 멈추고 기대 글을 초안으로 + «어긋났습니다» 알림."""
    fp = FakePrompt("hello world", fault=("many", 5))
    fp.drop_pastes = 9
    got = _edit(fp, ["left"] * 5, "replace", text="X", typed=b"X")
    branch, failed, unverified = got["done"]
    assert branch[-1] == "draft" and failed and not unverified, got["done"]
    assert got["draft"] == ["hello X"], got["draft"]
    assert got["notice"] == ["drift"] and got["dropped"] and not got["released"]
    assert "X" not in got["text"], got["text"]


# ── pytmux-949 — 대체가 ③ 초안으로 끝나면 게이트의 타자는 자식에 안 가고 초안의 L 자리에 전부 든다 ──────
# 실측(FS·DF 2/2): 통째 대체 뒤 `←` 되돌리기가 기한 안에 안 맞아 ③ 으로 떨어지면 게이트가 붙든 `QQ␣` 가 글 끝
# (`…veniamQQ `)에 방출됐고 초안에는 첫 글자 `Q` 만 들었다(`…Lorem Qamet…`).
def _replace_to_draft(typed=b"QQ ", stuck_left=True):
    """`hello world foo` 의 `world` 를 대체 — 한 글자 더 지움(many) → ① 되넣기가 삼켜짐 → ② 통째 대체는 서지만
    `←` 를 자식이 안 먹어 L 로 못 돌아간다 → ③. 커서는 통째 대체가 남긴 **글 끝**에 있다(실측의 그 꼴)."""
    fp = FakePrompt("hello world foo", 11, fault=("many", 5))
    fp.drop_pastes = 1
    real, landed = fp.feed, [False]

    def feed(data):
        if stuck_left and landed[0] and data and not data.replace(L, b""):
            return                                         # 통째 대체 뒤의 ← 묶음을 삼킨다(L 되돌리기 실패)
        if PASTE_OPEN in data and fp.drop_pastes == 0:
            landed[0] = True                               # 통째 대체의 붙여넣기가 섰다
        real(data)
    fp.feed = feed
    return fp, _edit(fp, ["left"] * 5, "replace", text="Q", typed=typed)


def test_949_replace_draft_drops_held_typing_and_drafts_all_of_it():
    fp, got = _replace_to_draft()
    assert got["done"][0] == ("bulk", "chunk", "whole", "draft") and got["done"][1], got["done"]
    assert got["dropped"] and not got["released"], "③ 에서 게이트를 방출했다"
    assert got["text"] == "hello  foo" and "Q" not in got["text"], got["text"]  # 자식에 타자 잔존 0
    assert got["draft"] == ["hello QQ  foo"], got["draft"]                      # 사용자가 친 글 전부
    # 변이 — 종전 `_draft`(방출 + 여는 글자만)로 되돌리면 실측의 그 꼴이 그대로 난다.
    from harness import patched

    def old_draft(ed):
        branch = ed.branch + ("draft",)
        return pe.Ed(), [("release",), ("draft", pe.draft_text(ed)), ("notice", "drift"),
                         ("done", branch, True, False)]
    with patched(pe, _draft=old_draft):
        fp, got = _replace_to_draft()
    assert got["text"] == "hello  fooQQ " and got["draft"] == ["hello Q foo"], (got["text"], got["draft"])


def test_949_non_draft_endings_still_release():
    """대조군 — ok·recovered(②로 L 에 돌아감) 결말은 종전대로 게이트를 **온 차례 그대로** 방출한다."""
    fp, got = _replace_to_draft(stuck_left=False)
    assert got["done"][0] == ("bulk", "chunk", "whole") and got["released"] and not got["dropped"]
    assert got["text"] == "hello QQ  foo" and got["draft"] == [], (got["text"], got["draft"])
    fp = FakePrompt("fix teh bug", 7)
    got = _edit(fp, ["left"] * 3, "replace", text="t", typed=b"the")
    assert got["released"] and not got["dropped"] and got["text"] == "fix the bug"


def test_949_held_text_reads_what_the_user_typed():
    def inp(b, *tag, **kw):
        return ("input", None, {"data": base64.b64encode(b).decode(), **kw}, *tag)
    gate = [inp(b"Q", "opener"), inp(b"Q"), inp(b" "), inp(b"x\x7f"), inp(b"\x1b[D\x1b[1;2C"),
            inp(b"\x1b[<0;3;4M", mouse=True), ("paste", None, None, "a\r\nb", 1), inp(b"\r"),
            inp("한".encode())]
    assert pe.held_text(gate, "Q") == "QQ a\nb한"
    assert pe.held_text(gate[1:3], "Q") == "QQ ", "여는 글자가 게이트에 없으면 앞에 둔다"
    assert pe.held_text([], "Q") == "Q" and pe.held_text([], "") == ""
    assert pe.splice_held("hello Q", (6, "Q"), "QQ ") == "hello QQ "
    assert pe.splice_held("hello Q", (6, "Q"), "") == "hello Q"
    assert pe.splice_held("ab", (1, ""), "xy") == "axyb", "삭제 중 친 글도 L 에"


def test_replace_deletes_then_releases_the_typed_text_in_order():
    fp = FakePrompt("fix teh bug", 7)
    got = _edit(fp, ["left"] * 3, "replace", text="t", typed=b"the")
    assert got["text"] == "fix the bug" and got["cur"] == 7
    assert got["done"] == (("bulk",), False, False)
    assert got["bytes"].endswith(BS * 2 + b"the"), got["bytes"]


def test_replace_hangul_first_committed_char():
    fp = FakePrompt("가나다라", None)
    got = _edit(fp, ["left"] * 2, "replace", text="마", typed="마".encode())
    assert got["text"] == "가나마", got["text"]


def test_gate_cap_force_releases_before_sending_backspaces():
    """R 에 닿기 전에 상한이 지나면 붙든 입력을 놓고 Backspace 는 보내지 않는다."""
    fp = FakePrompt("hello world")
    got = _edit(fp, ["left"] * 5, "replace", text="x", typed=b"x", hold_at=0.0, frozen_after=0)
    assert got["done"] == (("bulk", "unverified"), False, True), got
    assert got["notice"] == ["unverified"] and got["released"], got
    assert got["text"] == "hello xworld" and got["bytes"] == b"x", got


def test_956_replace_recovers_a_space_when_the_gate_cap_expires_during_deletion():
    """다섯째 DEL 이 공백도 지우고 검증 틱이 400ms 를 넘는다. 공백 복구 뒤에 타자를 방출한다."""
    fp = FakePrompt("hello world", fault=("many", 5))
    with harness.patched(pe, STABLE=0.12):
        got = _edit(fp, ["left"] * 5, "replace", text="t", typed=b"there", hold_at=0.0)
    assert (got["text"], got["cur"]) == ("hello there", 11), got
    assert got["done"] == (("bulk", "chunk"), True, False) and got["released"], got
    assert got["bytes"] == R * 5 + BS * 5 + _paste(" ") + b"there", got


def test_956_unresponsive_deletion_sends_held_typing_to_draft():
    """Backspace 를 보낸 뒤 자식이 응답하지 않으면 기한에 타자를 초안으로 보낸다."""
    fp = FakePrompt("hello world")
    got = _edit(fp, ["left"] * 5, "replace", text="t", typed=b"there", hold_at=0.0, frozen_after=1)
    assert got["done"][0][-1] == "draft" and got["dropped"] and not got["released"], got
    assert got["text"] == "hello world" and got["draft"] == ["hello there"], got


def test_undo_restores_the_before_text():
    fp = FakePrompt("fix teh bug")
    _edit(fp, ["left"] * 3, "delete")
    assert fp.text() == "fix teh "
    got = _edit(fp, [], "undo", undo="fix teh bug", sel=ps.Sel())
    assert fp.text() == "fix teh bug" and got["done"] == (("undo",), False, False)


def test_refusals_pass_the_old_bytes():
    for text, motions in (("/help me", ["left"]), ("see @src/ma", ["left"])):
        fp = FakePrompt(text)
        st = _select(fp, motions)
        ed, acts = pe.step(pe.Ed(), ("start", "delete", st, _view(fp), 0.0, {}))
        assert ("pass",) in acts and ("notice", "popup") in acts, (text, acts)
        assert not ed.busy
    fp = FakePrompt("abc")
    ed, acts = pe.step(pe.Ed(), ("start", "delete", ps.Sel(), _view(fp), 0.0, {}))
    assert acts == [("pass",)], "선택이 없으면 종전 키"
    st = _select(fp, ["left"])
    ed, acts = pe.step(pe.Ed(), ("start", "delete", st, _view(fp, "off"), 0.0, {}))
    assert ("notice", "off") in acts and ("pass",) in acts


def test_fail_policy_two_in_a_row_disables():
    c, off = pe.fail_count(0, True)
    assert (c, off) == (1, False)
    c, off = pe.fail_count(c, False)
    assert (c, off) == (0, False), "성공 하나가 셈을 0 으로"
    c, off = pe.fail_count(1, True)
    assert (c, off) == (2, True)
    assert pe.fail_count(1, False, unverified=True) == (1, False), "검증 못 함은 셈을 그대로"


def test_missing_chunk_shape():
    assert pe.missing_chunk("hello", 5, tuple("hello"), "hello ") == " "
    assert pe.missing_chunk("helo", 3, tuple("helo"), "hello") == "l"
    assert pe.missing_chunk("hxllo", 1, tuple("hxllo"), "hello!") is None


def test_op_for_table():
    assert pe.op_for("backspace", None, True, False) == "delete"
    assert pe.op_for("delete", None, True, False) == "delete"
    assert pe.op_for("ctrl+x", "\x18", True, False) == "cut"
    assert pe.op_for("ctrl+x", "\x18", False, False) is None, "선택이 없으면 Ctrl+X 는 종전"
    assert pe.op_for("x", "x", True, False) == "replace"
    assert pe.op_for("한", "한", True, False) == "replace"
    assert pe.op_for("space", " ", True, False) == "replace"
    assert pe.op_for("enter", "\r", True, False) is None
    assert pe.op_for("tab", "\t", True, False) is None
    assert pe.op_for("x", "x", False, False) is None
    assert pe.op_for("ctrl+z", "\x1a", False, True) == "undo"
    assert pe.op_for("ctrl+z", "\x1a", False, False) is None
    from pytmuxlib.servercmd import _CMD_TABLE
    assert pe.ACTION in _CMD_TABLE


# ── pytmux-861 실 Claude 매트릭스(코멘트 251401)가 드러낸 결함 ─────────────────────────
# 가짜 자식의 꼴 = `_fake_prompt` 모듈 문서(burst · hint · bottom · footer).
BURST = (64, 3)          # 실측: 62 바이트까지 정상 · 66 바이트부터 앞 3글자가 남는다


def _undo_on_bursty(whole_next=None):
    """결함 A — 되돌리기(통째 대체)를 «한 덩어리가 넘치면 앞 3글자를 남기는» 자식에 한다."""
    from harness import patched
    fp = FakePrompt("fix teh bug in parser", burst=BURST)
    if whole_next is None:
        return fp, _edit(fp, [], "undo", undo="fix the bug in parser", sel=ps.Sel())
    with patched(pe, _whole_next=whole_next):
        return fp, _edit(fp, [], "undo", undo="fix the bug in parser", sel=ps.Sel())


def _whole_at_once(ed, im, now, obs):
    """변이 — 종전처럼 비우기 단계를 다 잇고 붙여넣기까지 **한 걸음에** 보낸다."""
    from dataclasses import replace
    acts = [("send", b"".join(ed.stages))] + ([("paste", ed.expected)] if ed.expected else [])
    return replace(ed, stages=(), pasted=True, wait=(now, obs), seen=None), acts


def test_861a_whole_replace_clears_in_settled_stages():
    """A(S2) — 실 Claude 는 비우기 + 붙여넣기를 한 쓰기로 받으면 66 바이트부터 앞 3글자를 남겼다
    (`fixfix teh bug in parser`). 단계마다 정착을 기다리면 깨끗하다 — 넘친 덩어리가 하나도 없다."""
    from pytmuxlib import promptreplace as pr
    fp, got = _undo_on_bursty()
    assert fp.text() == "fix the bug in parser", fp.text()
    assert got["done"] == (("undo",), False, False), got["done"]
    assert not [b for b in fp.bursts if b[1]], f"넘친 덩어리가 있다: {fp.bursts}"
    # 호출부 — promptreplace.clear_stages 의 단계가 따로 갔다: End 는 버퍼 끝이라 건너뛰고 · Ctrl+U 단계가
    # 칸을 비웠으니 DEL 단계도 건너뛰고 · 붙여넣기는 그다음 덩어리다.
    _end, kills, _dels = pr.clear_stages("fix teh bug in parser")
    assert fp.bursts == [(len(kills), False), (len(_paste("fix the bug in parser")), False)], fp.bursts


def test_861a_mutation_sending_at_once_leaves_three_chars():
    """변이 — 단계로 나누지 않으면(종전) 같은 자식에서 실측의 그 꼴이 그대로 난다."""
    fp, got = _undo_on_bursty(_whole_at_once)
    assert fp.text().startswith("fixfix"), fp.text()
    assert got["done"][1], "어긋났는데 성공으로 셌다"


def test_861a_compose_apply_clears_in_settled_stages():
    """A — 작성창 적용(`clientcmd._prompt_replace`)도 같은 단계 비우기다. 앱 없이 확인 틱을 직접 민다."""
    from pytmuxlib import promptreplace as pr
    fp, app = _compose_rig("fix teh bug in parser", burst=BURST)
    got = _apply(app, "fix the bug in parser")
    assert app.first == [pr.clear_stages("fix teh bug in parser")[0]], "첫 단계만 곧바로"
    assert got == pr.OK and fp.text() == "fix the bug in parser", (got, fp.text(), fp.bursts)
    assert not [b for b in fp.bursts if b[1]], fp.bursts
    stages = pr.clear_stages("fix teh bug in parser")
    assert app.sent_in == stages[:len(app.sent_in)] and len(app.sent_in) > 1, app.sent_in
    # 변이 — 남은 단계를 붙여넣기와 함께 한꺼번에(종전) 보내면 실측의 그 꼴이 난다.
    fp, app = _compose_rig("fix teh bug in parser", burst=BURST)
    app._prompt_stage_send = lambda v, now, scraped: (app._prompt_stage_flush(), True)[1]
    got = _apply(app, "fix the bug in parser")
    assert fp.text().startswith("fixfix") and got == "mismatch", (got, fp.text())


class _ComposeApp:
    """`_prompt_replace`·`_prompt_verify_tick` 만 쓰는 맨 앱 — 화면은 가짜 자식에서 긁는다."""

    def __init__(self, fp):
        self.fp, self.sent_in, self.msgs = fp, [], []
        self._prompt_buf = {}
        self._prompt_verify = None

    def send_input(self, data):
        self.sent_in.append(data)
        self.fp.feed(data)

    def send_cmd(self, action, **kw):
        if action == "paste":
            self.fp.feed(PASTE_OPEN + kw["text"].encode() + PASTE_CLOSE)

    def display_message(self, text, *a, **kw):
        self.msgs.append(text)

    def set_timer(self, *_a, **_k):
        raise RuntimeError("단위 시험 — 확인은 시험이 직접 민다")


def _compose_rig(text, **fake):
    """정본 `clientcmd._CommandMixin` 의 대체·확인 메서드를 그대로 쓰는 맨 앱 + 가짜 자식."""
    from pytmuxlib import clientcmd
    cls = type("ComposeApp", (_ComposeApp, clientcmd._CommandMixin), {})
    fp = FakePrompt(text, **fake)
    app = cls(fp)

    def prompt_text(_app, _pane, rows=False):
        im = claude_input_map(fp.rows(), (), fp.cursor_xy())
        if im is None:
            return None
        return fold_rows_text(im) if rows else im.text     # rows = 통째 대체의 횟수 셈(pytmux-942)
    app._prompt_text = prompt_text
    return fp, app


def _apply(app, new, ticks=120):
    """`_prompt_replace(new)` 후 확인 틱을 0.1초 간격(정본 VERIFY_INTERVAL)으로 민다 → 마지막 판정.
    `app.first` = 대체를 연 순간 보낸 바이트(첫 단계)."""
    import time as _t
    from harness import patched
    from pytmuxlib import clientfeatures
    got = None
    with patched(clientfeatures, prompt_text=app._prompt_text):
        app._prompt_replace(1, new)
        app.first = list(app.sent_in)
        t0 = _t.monotonic()
        for i in range(1, ticks):
            got = app._prompt_verify_tick(now=t0 + 0.1 * i)
            if app._prompt_verify is None:
                break
    return got


def test_861b_emptying_with_the_hint_is_a_success():
    """B(S3) — 다 지운 칸에 Claude 가 `Try "…"` 안내 글자를 그린다. 첫 검증이 그것을 «빈 칸» 으로 봐야
    한다 — 종전엔 글로 읽어 통째 대체로 넘어가고 실패 1회로 셌다(맞게 지웠는데도)."""
    fp = FakePrompt("first\nsecond", hint=True)
    got = _edit(fp, ["select_all"], "delete")
    assert fp.text() == "" and got["done"] == (("bulk",), False, False), got["done"]
    # 변이 — 안내 글자 예외를 빼면 첫 검증이 운다(복구 사다리로 간다).
    from harness import patched
    fp = FakePrompt("first\nsecond", hint=True)
    with patched(pe, _cleared=lambda im: (im.text or "") == ""):
        got = _edit(fp, ["select_all"], "delete")
    assert got["done"][1] or len(got["done"][0]) > 1, got["done"]


def test_861b_compose_apply_emptied_with_the_hint_verifies_ok():
    from pytmuxlib import promptreplace as pr
    fp, app = _compose_rig("한글넷", hint=True)
    assert _apply(app, "") == pr.OK and fp.text() == "" and app.msgs == [], (fp.rows(), app.msgs)


def test_861c_fullscreen_box_moving_down_still_verifies_at_L():
    """C(S3, FS) — 입력박스가 화면 아래에 붙어 있어 줄이 줄면 박스가 내려온다. L 의 셀을 박스와 함께
    옮겨야 한다 — 종전엔 셀 비교가 거짓이라 정확히 지운 여러 줄 삭제가 복구로 갔다."""
    fp = FakePrompt("keep\nsecond\nthird", bottom=20)
    got = _edit(fp, ["up", "up"], "delete")
    assert fp.text() == "keep" and got["done"] == (("bulk",), False, False), (fp.text(), got["done"])
    from harness import patched
    fp = FakePrompt("keep\nsecond\nthird", bottom=20)
    with patched(pe, _lcell_now=lambda ed, im: ed.lcell):
        got = _edit(fp, ["up", "up"], "delete")
    assert got["done"] != (("bulk",), False, False), "변이(박스 이동 무시)가 안 울었다"


def test_861f_rearm_on_new_session_and_after_cooldown():
    """F(S3) — 자가 차단은 회로 차단기다: 세션이 바뀌면 곧바로 · 같은 세션이면 쉬는 시간 뒤 반쯤(한 번 더
    어긋나면 곧바로 다시 끈다)."""
    from types import SimpleNamespace
    p = SimpleNamespace(_psel_off=True, _psel_off_at=(7, 100.0), _claude_session_id=7,
                        _pedit_fails=2, _psel_noticed={"off"})
    assert not pe.rearm_if_due(p, 100.0 + pe.OFF_COOLDOWN - 1) and p._psel_off
    assert pe.rearm_if_due(p, 100.0 + pe.OFF_COOLDOWN)
    assert not p._psel_off and p._pedit_fails == pe.FAILS_TO_DISABLE - 1 and "off" not in p._psel_noticed
    assert pe.fail_count(p._pedit_fails, True) == (pe.FAILS_TO_DISABLE, True), "반쯤 — 한 번에 다시 끈다"
    p = SimpleNamespace(_psel_off=True, _psel_off_at=(7, 100.0), _claude_session_id=8, _pedit_fails=2)
    assert pe.rearm_if_due(p, 101.0) and not p._psel_off and p._pedit_fails == 0
    p = SimpleNamespace(_psel_off=True, _claude_session_id=3)          # 끈 때 기록이 없다(옛 상태)
    assert not pe.rearm_if_due(p, 5.0) and p._psel_off_at == (3, 5.0)
    assert not pe.rearm_if_due(SimpleNamespace(_psel_off=False), 1e9)


def test_862_off_notice_says_when_it_comes_back():
    """자가 차단 알림이 다시 켜지는 때를 말한다(pytmux-862) — 그 말의 분은 `OFF_COOLDOWN` 과 같아야 한다."""
    from pytmuxlib import i18n
    import pytmuxlib.claude  # noqa: F401 (문구 등록)
    mins = int(pe.OFF_COOLDOWN // 60)
    for key in ("ccmsg.psel_off", "ccmsg.pedit_off"):
        ko, en = i18n._CATALOG["ko"][key], i18n._CATALOG["en"][key]
        assert f"새 Claude 세션이면 곧바로, 아니면 {mins}분 뒤 다시 켜집니다" in ko, ko
        assert f"new Claude session, otherwise after {mins} minutes" in en, en


def test_862_keys_tab_lists_the_claude_prompt_keys():
    """설정 판 «키» 탭에 Claude 입력박스 직접 선택·편집 절이 prefix 와 사용자 바인딩 사이에 선다(pytmux-862) ·
    그 표가 스펙의 선택·편집 키를 빠짐없이 말한다 · 두 로케일에 글이 있다."""
    from pytmuxlib import clientscreens as cs, i18n
    from pytmuxlib.clientutil import CLAUDE_PROMPT_KEYS
    scr = cs.SettingsScreen.__new__(cs.SettingsScreen)
    scr._cats, scr._cat_first, scr._flat = [], {}, []
    scr._prefix_key, scr._user_bindings, scr._root_bindings = "ctrl+b", {}, {}
    scr._build_keys_category()
    rows = [d for d, _ in scr._flat]
    subs = [d["sub"] for d in rows if "sub" in d]
    assert subs.index(i18n.t("klist.sub_claude")) == subs.index(i18n.t("klist.sub_user")) - 1, subs
    kids = [d.get("kid") for d in rows if d.get("kid", "") and d["kid"].startswith("c_")]
    assert kids == [r[0] for r in CLAUDE_PROMPT_KEYS], kids
    # 스펙 키(Shift 이동 · 편집 · 복사 · 되돌리기)가 표 어딘가에 이름으로 든다.
    shown = " ".join(r[1] for r in CLAUDE_PROMPT_KEYS).lower().replace(" ", "")
    for want in ("shift+", "ctrl+shift+", "ctrl+a", "ctrl+c", "ctrl+x", "backspace", "delete", "ctrl+z"):
        assert want in shown, want
    for loc in ("ko", "en"):
        for kid, *_ in CLAUDE_PROMPT_KEYS:
            assert i18n._CATALOG[loc].get(f"klist.{kid}"), (loc, kid)
        assert i18n._CATALOG[loc].get("klist.sub_claude"), loc


# ── ② 변이 ─────────────────────────────────────────────────────────────────
def test_mutation_without_verify_the_golden_fails():
    """`verify` 를 «셀에 닿았으니 됐다» 로 바꾸면 결함 주입 줄이 운다 — 이 시험이 공허하지 않다는 증거."""
    from harness import patched
    with patched(pe, verify=lambda ed, im, now: pe._finish(ed)):
        bad = _run_golden()
    assert any(n == "many_chunk_paste_back" for n, _g, _w in bad), bad


# ── ③ 서버 왕복 ─────────────────────────────────────────────────────────────
async def _scene(srv, text):
    from test_claude_prompt_sel import _scene as sel_scene
    return await sel_scene(srv, text)


def _cmd(action, **kw):
    return {"t": "cmd", "action": action, **kw}


def _b64(b):
    return base64.b64encode(b).decode()


async def _sel_left(wa, p, n, end=0):
    """끝에서 `end` 칸 앞(= 지금 실커서)부터 Shift+← n 번."""
    from harness import wait_for
    from pytmuxlib.protocol import write_msg
    for _ in range(n):
        await write_msg(wa, _cmd("prompt_sel", motion="left", pane=p.id, fallback=_b64(b"\x1b[1;2D")))
    assert await wait_for(lambda: getattr(p, "_psel", None) is not None
                          and p._psel.anchor is not None and p._psel.wait is None
                          and not p._psel.queue
                          and p.pty.fp.cur == len(p.pty.fp.buf) - end - n)


async def test_server_replace_keeps_typing_order_from_two_clients():
    """합성 중 두 클라가 친 글자가 게이트에 섰다가 검증 뒤 **온 차례 그대로** 자식에 간다."""
    from harness import running_server, wait_for
    from test_claude_prompt_sel import _frames, _hello
    from pytmuxlib.protocol import write_msg
    async with running_server() as (srv, task, sock):
        sess, p, fp = await _scene(srv, "fix teh bug")
        ra, wa = await _hello(sock, srv)
        rb, wb = await _hello(sock, srv)
        sa, sb = [], []
        await _frames(ra, sa, lambda s: any(m.get("t") == "full" for m in s))
        await _frames(rb, sb, lambda s: any(m.get("t") == "full" for m in s))
        # "fix teh bug" 의 "teh" 를 고른다(끝에서 ← 4 → 실커서 7 · 그다음 Shift+← 3).
        fp.cur = 7
        p.pty.redraw()
        await _sel_left(wa, p, 3, end=4)
        # 자식의 화면을 잠깐 멈춘다 — 편집이 도는 동안 두 클라의 입력이 게이트에 서는 것을 차례로 확인한다
        # (두 소켓의 도착 차례는 정해지지 않으므로 하나가 선 것을 본 뒤에 다음을 보낸다). 상한은 늘려 둔다.
        from harness import patched
        real = p.pty.redraw
        p.pty.redraw = lambda: None
        with patched(pe, GATE_CAP=10.0, SETTLE_MAX=10.0):
            await write_msg(wa, _cmd(pe.ACTION, op="replace", pane=p.id, text="t",
                                     fallback=_b64(b"t")))
            assert await wait_for(lambda: len(getattr(p, "_pedit_gate", None) or ()) == 1)
            for n, (w, msg) in enumerate((
                    (wb, {"t": "input", "data": _b64(b"h"), "pane": p.id}),
                    (wa, {"t": "input", "data": _b64(b"e"), "pane": p.id}),
                    (wb, _cmd("paste", text="!", pane=p.id))), 2):
                await write_msg(w, msg)
                assert await wait_for(lambda n=n: len(getattr(p, "_pedit_gate", None) or ()) == n)
            assert fp.text() == "fix teh bug" or "!" not in fp.text(), "게이트가 새는 입력을 막는다"
            p.pty.redraw = real
            real()
            assert await wait_for(lambda: fp.text() == "fix the! bug", timeout=6.0), fp.text()
        assert getattr(p, "_pedit_gate", None) is None
        assert await _frames(ra, sa, lambda s: any(m.get("t") == pe.REPLY for m in s))
        rep = [m for m in sa if m.get("t") == pe.REPLY][-1]
        assert rep["result"] == "ok" and rep["op"] == "replace", rep
        await _frames(rb, sb, lambda s: False, timeout=0.3)
        assert not any(m.get("t") == pe.REPLY for m in sb), "회신은 요청 클라에만"
        for w in (wa, wb):
            w.close()


async def test_server_delete_then_undo_with_pundo():
    from harness import running_server, wait_for
    from test_claude_prompt_sel import _frames, _hello
    from pytmuxlib.protocol import write_msg

    def pundo(store):
        for m in reversed(store):
            lay = m.get("layout") if m.get("t") == "full" else (m if m.get("t") == "layout" else None)
            if lay:
                for q in lay.get("panes", []):
                    if q.get("id") == p.id:
                        return q.get(pe.UNDO_FIELD)
        return None

    async with running_server() as (srv, task, sock):
        sess, p, fp = await _scene(srv, "fix teh bug")
        ra, wa = await _hello(sock, srv)
        sa = []
        await _frames(ra, sa, lambda s: any(m.get("t") == "full" for m in s))
        await _sel_left(wa, p, 3)
        await write_msg(wa, _cmd(pe.ACTION, op="delete", pane=p.id, fallback=_b64(b"\x7f")))
        assert await wait_for(lambda: fp.text() == "fix teh ", timeout=6.0), fp.text()
        assert await _frames(ra, sa, lambda s: pundo(s) == 1, timeout=6.0), "pundo 가 서야 한다"
        await write_msg(wa, _cmd(pe.ACTION, op="undo", pane=p.id, fallback=_b64(b"\x1a")))
        assert await wait_for(lambda: fp.text() == "fix teh bug", timeout=6.0), fp.text()
        assert await _frames(ra, sa, lambda s: pundo(s) is None, timeout=6.0)
        # 되돌릴 것이 없으면 Ctrl+Z 는 종전 바이트
        n = len(p.pty.written)
        await write_msg(wa, _cmd(pe.ACTION, op="undo", pane=p.id, fallback=_b64(b"\x1a")))
        assert await wait_for(lambda: len(p.pty.written) > n)
        assert p.pty.written[-1] == b"\x1a"
        wa.close()


async def test_server_draft_and_self_disable_after_two_failures():
    """두 번 연속 어긋나면(초안 착지) 그 패널의 선택 흉내가 꺼지고 알림이 간다(키 번역은 그대로)."""
    from harness import running_server, wait_for
    from test_claude_prompt_sel import _frames, _hello
    from pytmuxlib.protocol import write_msg
    async with running_server() as (srv, task, sock):
        sess, p, fp = await _scene(srv, "hello world")
        ra, wa = await _hello(sock, srv)
        sa = []
        await _frames(ra, sa, lambda s: any(m.get("t") == "full" for m in s))
        for round_ in (1, 2):
            fp.fault, fp.bs_seen, fp.drop_pastes = ("many", 5), 0, 99
            fp.buf, fp.cur = list("hello world"), 11
            p.bracketed = True                       # 붙여넣기 결함 주입은 bracketed 마커를 본다
            p.pty.redraw()
            # 다시 그린 판에서 지난 바퀴의 선택이 풀릴 때까지(서버 틱이 화면 변화를 본다)
            assert await wait_for(lambda: getattr(p, "_psel", None) is None
                                  or p._psel.anchor is None)
            await _sel_left(wa, p, 5)
            await write_msg(wa, _cmd(pe.ACTION, op="delete", pane=p.id, fallback=_b64(b"\x7f")))
            assert await _frames(ra, sa, lambda s: sum(m.get("t") == pe.REPLY for m in s) >= round_,
                                 timeout=8.0)
            rep = [m for m in sa if m.get("t") == pe.REPLY][-1]
            assert rep["result"] == "draft" and rep["text"] == "hello ", rep
            assert await wait_for(lambda: not getattr(p, "_pedit", pe.Ed()).busy)
        assert getattr(p, "_psel_off", False)
        await _frames(ra, sa, lambda s: any(m.get("key") == "ccmsg.pedit_off" for m in s))
        keys = [m.get("key") for m in sa if m.get("t") == "notice"]
        assert keys.count("ccmsg.pedit_drift") == 2 and "ccmsg.pedit_off" in keys, keys
        # 꺼진 패널 — 선택 걸음은 종전 바이트(Shift+← 그대로)로
        fp.drop_pastes = 0
        n = len(p.pty.written)
        await write_msg(wa, _cmd("prompt_sel", motion="left", pane=p.id, fallback=_b64(b"\x1b[1;2D")))
        assert await wait_for(lambda: len(p.pty.written) > n)
        assert p.pty.written[-1] == b"\x1b[1;2D"
        # pytmux-959: 끈 순간 `pedit_off` 로 알렸으니 그 뒤 거절된 Shift+← 가 `psel_off` 를 또 말하지 않는다
        assert not await _frames(ra, sa, lambda s: any(m.get("key") == "ccmsg.psel_off" for m in s),
                                 timeout=1.0), [m.get("key") for m in sa if m.get("t") == "notice"]
        wa.close()


async def test_949_server_replace_draft_keeps_typing_out_of_the_prompt():
    """pytmux-949 호출부(실 서버 + 가짜 패널) — 대체가 ③ 으로 끝나면 게이트의 타자(`Q` 로 연 대체 + 뒤이은
    `Q`·`␣`)는 자식에 안 가고, 요청 클라의 초안 회신에 L 자리로 **전부** 든다."""
    from harness import running_server, wait_for
    from test_claude_prompt_sel import _frames, _hello
    from pytmuxlib.protocol import write_msg
    async with running_server() as (srv, task, sock):
        sess, p, fp = await _scene(srv, "hello world foo")
        ra, wa = await _hello(sock, srv)
        sa = []
        await _frames(ra, sa, lambda s: any(m.get("t") == "full" for m in s))
        fp.fault, fp.drop_pastes = ("many", 5), 99        # 되넣기도 통째 대체의 붙여넣기도 삼킨다 → ③
        fp.cur = 11
        p.bracketed = True
        p.pty.redraw()
        await _sel_left(wa, p, 5, end=4)
        await write_msg(wa, _cmd(pe.ACTION, op="replace", pane=p.id, text="Q", fallback=_b64(b"Q")))
        for b in (b"Q", b" "):                             # 같은 소켓 — 게이트가 선 뒤에 온다
            await write_msg(wa, {"t": "input", "data": _b64(b), "pane": p.id})
        assert await _frames(ra, sa, lambda s: any(m.get("t") == pe.REPLY for m in s), timeout=8.0)
        rep = [m for m in sa if m.get("t") == pe.REPLY][-1]
        assert rep["result"] == "draft" and rep["text"] == "hello QQ  foo", rep
        assert getattr(p, "_pedit_gate", None) is None, "게이트가 닫혀야 한다"
        await asyncio.sleep(0.2)
        assert b"Q" not in fp.received and "Q" not in fp.text(), (fp.received, fp.text())
        wa.close()


async def test_861e_footer_covered_keeps_idle_and_says_lossy_once():
    """E(S4) — 붙여넣기 안내(`paste again to expand`)·자동완성 목록이 모드 footer 를 덮으면 `claude_state` 가
    None 이고 패널이 «Claude 아님» 이 되어 두 클라의 싼 판정이 선택 키를 서버로 안 보냈다(알림 없이 종전
    바이트). 커서가 아직 Claude 입력박스 안이면 스캔이 idle 을 잇는다 → 서버가 1회 «lossy» 를 알린다."""
    from harness import patched, running_server, wait_for
    from test_claude_prompt_sel import _frames, _hello
    from pytmuxlib.claude import servermixin
    from pytmuxlib.protocol import write_msg
    async with running_server() as (srv, task, sock):
        sess, p, fp = await _scene(srv, "before [Pasted text #1 +39 lines] after")
        fp.footer = "  paste again to expand"
        p.pty.redraw()
        srv._scan_claude(sess, sess.active_window)
        assert p._claude == "idle", "footer 가 덮였는데 Claude 를 놓쳤다"
        # 변이 — 잇는 규칙을 빼면 그 프레임에서 «Claude 아님» 이 된다.
        p.pty.redraw()
        with patched(servermixin, claude_box_holds_cursor=lambda *_a: False):
            srv._scan_claude(sess, sess.active_window)
        assert not p._claude, p._claude
        p._claude = "idle"
        # 대조군 — 입력박스가 아예 없는 화면(셸로 돌아감)은 잇지 않는다.
        p.feed(b"\x1b[H\x1b[2JC:\\> ")
        srv._scan_claude(sess, sess.active_window)
        assert not p._claude, p._claude
        p._claude = "idle"
        p.pty.redraw()
        srv._scan_claude(sess, sess.active_window)
        assert p._claude == "idle"
        # 호출부 — 그 화면에서 선택 걸음은 서버로 가고 «lossy» 를 **한 번** 말한다(키는 종전 바이트).
        ra, wa = await _hello(sock, srv)
        sa = []
        await _frames(ra, sa, lambda s: any(m.get("t") == "full" for m in s))
        for _ in range(2):
            await write_msg(wa, _cmd("prompt_sel", motion="left", pane=p.id, fallback=_b64(b"\x1b[1;2D")))
        assert await wait_for(lambda: p.pty.written.count(b"\x1b[1;2D") == 2), p.pty.written
        await _frames(ra, sa, lambda s: False, timeout=0.5)
        keys = [m.get("key") for m in sa if m.get("t") == "notice"]
        assert keys.count("ccmsg.psel_lossy") == 1, keys
        wa.close()


async def test_861f_self_disable_rearms_on_a_new_claude_session():
    """F — 호출부: 끈 패널에서 Claude 세션이 바뀌면(재시작·`/clear`) 다음 선택 걸음이 다시 엔진으로 간다."""
    from harness import running_server, wait_for
    from test_claude_prompt_sel import _frames, _hello
    from pytmuxlib.protocol import write_msg
    async with running_server() as (srv, task, sock):
        sess, p, fp = await _scene(srv, "hello world")
        p._psel_off, p._pedit_fails = True, 2
        p._psel_off_at = (getattr(p, "_claude_session_id", None), time.monotonic())
        ra, wa = await _hello(sock, srv)
        sa = []
        await _frames(ra, sa, lambda s: any(m.get("t") == "full" for m in s))
        await write_msg(wa, _cmd("prompt_sel", motion="left", pane=p.id, fallback=_b64(b"\x1b[1;2D")))
        assert await wait_for(lambda: b"\x1b[1;2D" in p.pty.written), "꺼진 패널 — 종전 바이트"
        srv._next_claude_session_id(p)                    # Claude 가 다시 떴다(또는 /clear)
        await write_msg(wa, _cmd("prompt_sel", motion="left", pane=p.id, fallback=_b64(b"\x1b[1;2D")))
        assert await wait_for(lambda: getattr(p, "_psel", None) is not None
                              and p._psel.anchor is not None), "다시 켜지지 않았다"
        assert not p._psel_off and p._pedit_fails == 0
        wa.close()


# ── ④ 정본 호출부 ───────────────────────────────────────────────────────────
async def test_on_key_routes_edit_keys_to_the_engine():
    from test_claude_prompt_sel import _prompt_scene
    from test_client import _with_app
    from textual.events import Key

    async def body(app, pilot, srv):
        assert app.server_knows(pe.ACTION), "새 서버는 prompt_edit_op 를 광고한다"
        sent, cmds = [], []
        app.send_input = lambda data: sent.append(data)
        app.send_cmd = lambda action, **kw: cmds.append((action, kw))
        pid = app.layout["active"]
        _prompt_scene(app, pid)
        # 기본은 on(pytmux-861 · 사용자 결정 2026-12-13) — 편집 연산은 on 에서만 켜진다.
        assert app.claude_edit_select == "on"
        app.claude_edit_select = "on"

        def press(key, ch=None):
            sent.clear()
            cmds.clear()
            app.on_key(Key(key=key, character=ch))
            return list(sent), [(a, kw.get("op") or kw.get("motion")) for a, kw in cmds]

        # 선택이 없으면 — 편집 키는 종전대로
        assert press("backspace", "\x7f")[1] == []
        assert press("ctrl+x", "\x18") == ([b"\x18"], []), "선택 없는 Ctrl+X 는 패널로"
        for pane in app.layout["panes"]:
            if pane["id"] == pid:
                pane["psel"] = [[ROW, COL, COL + 3]]
        assert press("backspace", "\x7f") == ([], [(pe.ACTION, "delete")])
        assert base64.b64decode(cmds[0][1]["fallback"]) == b"\x7f"
        assert press("delete") == ([], [(pe.ACTION, "delete")])
        assert press("ctrl+x", "\x18") == ([], [(pe.ACTION, "cut")])
        assert "fallback" not in cmds[0][1]
        assert press("x", "x") == ([], [(pe.ACTION, "replace")])
        assert cmds[0][1]["text"] == "x" and base64.b64decode(cmds[0][1]["fallback"]) == b"x"
        assert press("한", "한") == ([], [(pe.ACTION, "replace")])
        assert cmds[0][1]["text"] == "한"
        # 설정 copy — 고르고 복사만(편집 연산 없음)
        app.claude_edit_select = "copy"
        assert press("backspace", "\x7f")[1] == [(ps.ACTION, "clear")]
        app.claude_edit_select = "on"
        # 되돌리기 — pundo 가 설 때만
        for pane in app.layout["panes"]:
            pane.pop("psel", None)
        assert press("ctrl+z", "\x1a") == ([b"\x1a"], [])
        for pane in app.layout["panes"]:
            if pane["id"] == pid:
                pane[pe.UNDO_FIELD] = 1
        assert press("ctrl+z", "\x1a") == ([], [(pe.ACTION, "undo")])
    await _with_app(body)


async def test_draft_reply_seeds_the_composer():
    from test_client import _with_app

    async def body(app, pilot, srv):
        pid = app.layout["active"]
        app._current_prompt_text = lambda _pid: "something on screen"
        from pytmuxlib import clientfeatures
        clientfeatures.prompt_edit_reply(app, {"t": pe.REPLY, "pane": pid, "op": "delete",
                                               "result": "draft", "branch": ["bulk", "draft"],
                                               "text": "expected text"})
        assert app._compose_draft == "expected text"
        app.open_compose()
        from test_compose_prompt import _wait_compose
        _scr, ta = await _wait_compose(pilot, app)
        assert ta.text == "expected text", repr(ta.text)
        assert getattr(app, "_compose_draft_force", None) is None, "한 번 쓰면 걷는다"
    await _with_app(body)


def test_call_sites_are_wired():
    import inspect

    from pytmuxlib import client, clientcmd, clientfeatures, featurecalls_io, servercmd, serverio
    from pytmuxlib.claude import promptsel
    assert "featurecalls_io.server_input_held(self, client, p, msg)" in inspect.getsource(serverio)
    assert "_fio.server_paste_held(self, client, sess, text, pane)" in inspect.getsource(servercmd)
    assert "promptedit.put_undo(msg, pane)" in inspect.getsource(featurecalls_io)
    assert "promptedit.server_tick(server, sess)" in inspect.getsource(promptsel)
    assert "client_is_edit_key(app, event)" in inspect.getsource(promptsel)
    assert "edit_key(app, event, fallback)" in inspect.getsource(clientfeatures)
    assert "prompt_edit_reply(self, msg)" in inspect.getsource(client)
    assert "_compose_draft_force" in inspect.getsource(clientcmd)
    # pytmux-949 — ③ 은 게이트를 방출하지 않고 그 글을 초안에(접착의 두 줄).
    src = inspect.getsource(pe._apply)
    assert "dropped = _drop(p)" in src and "splice_held(a[1], splice, held)" in src


# ── Claude 가 스스로 접은 행(pytmux-942) ─────────────────────────────────────────────
# 실측 10번(pytmux-861 코멘트 251401): 접힌 프롬프트를 편집하면 Claude 가 다시 접어 끊김 자리가 바뀐다 — 긁기가
# 접힘을 개행으로 읽던 동안 검증이 늘 어긋나 whole → draft 였다. 대역 = `FakePrompt(width=108)`.
# 변이(이 절이 떨어져야 하는 것): 긁기의 접힘 판정을 끄면 첫 판 검증이 무너진다 · 검증의 접힌 자리 맞춤
# (`fold_align`)을 빼면 진짜 줄바꿈 대조군이 무너진다 · 통째 대체가 화면 행으로 안 세면(`fold_rows_text`)
# 접힌 프롬프트에 잔여가 남아 초안으로 떨어진다.
from test_claude_input_map import LOREM  # noqa: E402

LOREM_HARD = LOREM[:100] + "\n" + LOREM[101:]
LONG = LOREM + " " + LOREM                  # 108열에서 세 행
LONG5 = " ".join([LOREM] * 3)               # 108열에서 다섯 행 — End 셈(줄 수 + 2)이 원 글로는 모자란다


def _fold_edit(buf, cur, motions, op="delete", **kw):
    fp = FakePrompt(buf, cur, width=108)
    pre = None if fp.mouse else fp.text()
    st = _select(fp, motions)
    lo = min(fp.cur, cur if cur is not None else len(buf))
    hi = max(fp.cur, cur if cur is not None else len(buf))
    want = pre[:lo] + kw.pop("insert", "") + pre[hi:]
    got = _edit(fp, motions, op, sel=st, **kw)
    return fp, got, want


def test_942_folded_edit_verifies_on_the_first_try():
    """접힌 줄을 편집하면 다시 접혀도 검증이 **첫 판에** 통과한다(branch = bulk) — 윗행 안 · 접힘을 건넘 ·
    아랫행 · 대체 · 세 행."""
    rows = [("row1_words", LOREM, LOREM.index(" dolore"), ["word_left"] * 2),
            ("across_fold", LOREM, LOREM.index(" magna"), ["word_left"] * 3),
            ("row2_words", LOREM, None, ["word_left"] * 3),
            ("long_three_rows", LONG, 150, ["word_left"] * 5),
            ("long_from_row1", LONG, 40, ["word_right"] * 3)]
    for name, text, cur, motions in rows:
        fp, got, want = _fold_edit(text, cur, motions)
        assert got["done"] == (("bulk",), False, False), (name, got["done"], got["draft"])
        assert got["text"] == want, (name, got["text"], want)
        assert got["draft"] == [] and got["notice"] == [], name
    fp, got, want = _fold_edit(LOREM, LOREM.index(" dolore"), ["word_left"] * 2, "replace",
                               text="X", typed=b"X", insert="X")
    assert got["done"][:2] == (("bulk",), False) and got["text"] == want, (got["done"], got["text"])


def test_942_real_newline_near_the_edge_still_verifies():
    """대조군 — 폭 가까이 긴 줄 뒤의 진짜 줄바꿈(화면은 접힘과 같다)이 든 글도 첫 판에 통과한다: 검증이 기대
    글의 개행을 접힌 자리에서만 맞춰 본다(`fold_align`). 그 밖의 차이는 봐주지 않는다(결함 주입은 여전히 복구)."""
    for name, cur, motions in [("after_edge", None, ["word_left"] * 3),
                               ("before_edge", LOREM_HARD.index(" et\n"), ["word_left"] * 2)]:
        fp, got, want = _fold_edit(LOREM_HARD, cur, motions)
        assert got["done"] == (("bulk",), False, False), (name, got["done"])
        assert got["text"] == want and "\n" in got["text"], (name, got["text"])
    fp = FakePrompt(LOREM_HARD, fault=("many", 5), width=108)
    got = _edit(fp, ["left"] * 5, "delete")
    assert got["done"][:2] == (("bulk", "chunk"), True), got["done"]
    assert got["text"] == LOREM_HARD[:-5]


def test_942_whole_replace_clears_a_folded_prompt():
    """② 통째 대체가 접힌 프롬프트를 남김없이 비운다 — End·Ctrl+U 는 **화면 행** 단위라 횟수를 접힌 행으로 센다
    (`fold_rows_text`). 커서가 윗행에 있을 때가 그 자리다(종전 셈이면 아래 행이 남는다)."""
    from pytmuxlib import promptreplace as pr
    from pytmuxlib.claude.claude import claude_input_map, fold_rows_text
    cur = LONG5.index(" consectetur")
    fp = FakePrompt(LONG5, cur, fault=("many", 8), width=108)
    fp.drop_pastes = 1
    got = _edit(fp, ["word_left"] * 2, "delete")
    assert got["done"][:2] == (("bulk", "chunk", "whole"), True), (got["done"], got["draft"])
    want = LONG5[:LONG5.index("sit amet")] + LONG5[cur:]
    assert got["text"] == want, got["text"]
    # 셈이 실제로 다르다 — 화면 행 셈은 다섯 줄 · 원 글 셈은 한 줄.
    im = claude_input_map(FakePrompt(LONG5, width=108).rows())
    assert fold_rows_text(im).count("\n") == 4 and im.text.count("\n") == 0
    assert pr.clear_bytes(fold_rows_text(im)) != pr.clear_bytes(im.text)


def test_942_mutations_bite():
    from harness import patched
    from pytmuxlib.claude import claude as cc
    # ① 긁기가 접힘을 모르면(종전 · 결함 D) 접힌 줄 편집이 첫 판 검증을 못 지난다.
    with patched(cc, fold_join=lambda *a: None):
        _fp, got, _w = _fold_edit(LOREM, LOREM.index(" magna"), ["word_left"] * 3)
    assert got["done"][0] != ("bulk",), got["done"]
    # ② 검증의 접힌 자리 맞춤이 없으면 진짜 줄바꿈이 든 글은 첫 판을 못 지난다(앞 글이 짧아져 같은 줄바꿈이
    #    «확실한 줄바꿈» 으로 읽히는데 기대 글은 편집 전 읽기 그대로 공백이다).
    with patched(pe, fold_align=lambda im, exp, xf=(): (im.text or "", lambda o: 0)):
        _fp, got, _w = _fold_edit(LOREM_HARD, LOREM_HARD.index(" et\n"), ["word_left"] * 2)
    assert got["done"][0] != ("bulk",), got["done"]
    # ③ 통째 대체가 원 글로 세면 접힌 프롬프트에 잔여가 남아 초안으로 떨어진다.
    cur = LONG5.index(" consectetur")
    fp = FakePrompt(LONG5, cur, fault=("many", 8), width=108)
    fp.drop_pastes = 1
    with patched(pe, fold_rows_text=lambda im: im.text or ""):
        got = _edit(fp, ["word_left"] * 2, "delete")
    assert got["done"][0][-1] == "draft", got["done"]


# ── 꽉 찬 행의 숨은 공백(pytmux-948) ─────────────────────────────────────────────────
# 실측 10c(pytmux-861 코멘트 251577): 3행 프롬프트 `L + " " + L` 의 2행에서 `ipsum dolor sit ` 를 지우면 2행이
# 정확히 104칸이 된다 — 다음 낱말 앞 공백이 화면에서 사라져 종전 긁기는 `temporincididunt` 로 읽었고, 정확히 지운
# 편집인데 첫 검증이 어긋나 whole → 같은 까닭으로 또 어긋나 draft(FS 4/4 · DF 3/3). 대조군 10d(`ipsum dolor `)는
# 꽉 찬 행이 안 생겨 ok 였다. 대역 `FakePrompt(width=108)` 가 실 Claude 처럼 숨은 공백을 안 그린다.
from test_claude_input_map import RAW_9X, _fold_join_before_948  # noqa: E402

L10C = LOREM + " " + LOREM
AMET2 = L10C.index("amet", len(LOREM))       # 둘째 `amet` 앞 — ←단어 셋이 `ipsum dolor sit ` 를 고른다


def test_948_edit_that_makes_a_full_row_verifies_on_the_first_try():
    """실측 10c 그대로 — 삭제·대체 모두 첫 판(bulk)에 통과하고 프롬프트가 기대 글이다. 대조군 10d 도 그대로.
    숨은 공백에서 시작하는 선택(커서가 끝나는 자리 = 숨은 공백 · 화면은 아랫행 처음)도 첫 판에 통과한다."""
    fp, got, want = _fold_edit(L10C, AMET2, ["word_left"] * 3)
    assert want == LOREM + " Lorem amet" + L10C[AMET2 + 4:]
    row2 = claude_input_map(FakePrompt(want, width=108).rows()).text
    assert row2 == want                                       # 편집 뒤 화면을 긁어도 기대 글(숨은 공백 포함)
    assert FakePrompt(want, width=108).rows()[4].endswith("tempor"), "2행이 꽉 찬 행이어야 시험이 뜻이 있다"
    assert got["done"] == (("bulk",), False, False), (got["done"], got["draft"])
    assert got["text"] == want and got["draft"] == [] and got["notice"] == [], got["text"]
    fp, got, want = _fold_edit(L10C, AMET2, ["word_left"] * 3, "replace", text="Q", typed=b"Q", insert="Q")
    assert got["done"][:2] == (("bulk",), False) and got["text"] == want, (got["done"], got["text"])
    # 대조군 10d — 꽉 찬 행이 안 생기는 삭제.
    fp, got, want = _fold_edit(L10C, L10C.index("sit", len(LOREM)), ["word_left"] * 2)
    assert got["done"] == (("bulk",), False, False) and got["text"] == want, got["done"]
    # 숨은 공백에서 시작하는 선택 ` incididunt` — 지운 뒤 커서가 숨은 공백에 선다(긁기는 한 칸 뒤로 읽는다).
    i9 = RAW_9X.index("incididunt", 150)
    fp, got, want = _fold_edit(RAW_9X, i9 + len("incididunt"), ["word_left", "left"])
    assert want == RAW_9X[:i9 - 1] + RAW_9X[i9 + len("incididunt"):]
    assert got["done"] == (("bulk",), False, False), (got["done"], got["draft"])
    assert got["text"] == want


def test_948_mutations_bite():
    """변이 — ① 꽉 찬 행을 종전처럼 «사이 글자 없음» 으로 읽으면 10c 가 첫 판을 못 지난다(실측 그대로 draft)
    ② 숨은 공백 위 커서를 L 과 같은 자리로 안 보면(`same_spot` → 같음만) 숨은 공백에서 끝나는 편집이 어긋난다."""
    from harness import patched
    from pytmuxlib.claude import claude as cc
    with patched(cc, fold_join=_fold_join_before_948):
        _fp, got, _w = _fold_edit(L10C, AMET2, ["word_left"] * 3)
    assert got["done"][0][-1] == "draft" and got["done"][1], got["done"]
    i9 = RAW_9X.index("incididunt", 150)
    with patched(pe, same_spot=lambda im, cur, want: cur == want):
        _fp, got, _w = _fold_edit(RAW_9X, i9 + len("incididunt"), ["word_left", "left"])
    assert got["done"][0] != ("bulk",), got["done"]


# ── 긴 낱말이 행 끝에서 정확히 끝난 모호한 자름(pytmux-950) ──────────────────────────────────────
# 실측 3회차(pytmux-861 코멘트 251769): `ab ` + x×205 + ` next words here`(108열 · W=104) — 205자 낱말이 1행 101칸 +
# 2행 104칸으로 잘려 2행 끝에서 정확히 끝나고 이어지는 공백은 화면에 없다(숨은 공백). 긁기는 그것을 «칸으로 자름»
# 으로 읽는다(`…xnext`). 1행 `ab ` 를 지우면 리플로로 화면이 진짜 공백을 보여 첫 검증이 어긋나고, 종전에는
# 통째 대체가 긁기가 지은 공백 없는 글을 붙여 넣어 사용자 글의 공백이 말없이 사라졌다(recovered · FS 2/2 · DF 2/2).
X950 = "ab " + "x" * 205 + " next words here"


def test_950_scrape_marks_the_ambiguous_cut():
    """긁기는 종전처럼 자름 쪽에 건다(글이 `…xnext`) — 다만 그 자리를 `ambig` 로 표시한다. 대조군: 낱말이 아랫행을
    꽉 채우며 이어지는 진짜 자름(x×300)은 모호하지 않다 · 숨은 공백이 확실한 꼴(948 의 10c)도 아니다."""
    im = claude_input_map(FakePrompt(X950, width=108).rows())
    assert im.text == "ab " + "x" * 205 + "next words here", im.text
    assert im.ambig == frozenset({3 + 205}), (im.ambig, im.folds)
    long = claude_input_map(FakePrompt("ab " + "x" * 300, width=108).rows())
    assert long.text == "ab " + "x" * 300 and [s for _i, s, _r in long.folds] == ["", ""]
    assert long.ambig == frozenset({3 + 101 + 104}), long.ambig      # 둘째 자름(꼬리 95칸)만 모호하다
    assert claude_input_map(FakePrompt(L10C, width=108).rows()).ambig == frozenset()


def test_950_edit_keeps_the_hidden_space():
    """1행 `ab ` 삭제·대체 — 첫 판(bulk)에 통과하고 프롬프트에 공백이 남는다. 검증이 모호한 자리에서만 «지금 화면의
    공백 = 원래 있던 숨은 공백» 으로 본다(`fold_align` 의 `"?"`)."""
    fp, got, want = _fold_edit(X950, 3, ["word_left"])
    assert want == "x" * 205 + " next words here"
    assert got["done"] == (("bulk",), False, False), (got["done"], got["draft"])
    assert got["text"] == want and got["draft"] == [], got["text"][-24:]
    fp, got, want = _fold_edit(X950, 3, ["word_left"], "replace", text="c", typed=b"c ", insert="c ")
    assert got["done"][:2] == (("bulk",), False), (got["done"], got["draft"])
    assert got["text"] == want and " next" in got["text"], got["text"][-24:]


def test_950_whole_never_bakes_the_ambiguous_reading():
    """복구가 ② 까지 가야 하는 편집(결함 주입)이어도 통째 대체를 건너뛰고 초안으로 간다 — 프롬프트의 공백이 산다."""
    def run():
        # 3행 `words ` 를 지우는데 여섯째 Backspace 가 두 글자를 지운다(L 을 지나침) · 조각 되넣기도 삼킨다 → ②.
        fp = FakePrompt(X950, X950.index("here"), fault=("many", 6), width=108)
        fp.drop_pastes = 1
        return fp, _edit(fp, ["word_left"], "delete")
    fp, got = run()
    assert "whole" not in got["done"][0] and got["done"][0][-1] == "draft", got["done"]
    assert "x next" in fp.text(), fp.text()[-24:]
    assert got["draft"], got
    # 변이 — 가드가 없으면 같은 편집이 ② 로 가서 프롬프트의 숨은 공백을 지운다(실측의 무성 손상).
    from harness import patched
    with patched(pe, fold_ambig_offsets=lambda im: frozenset()):
        fp, got = run()
    assert "whole" in got["done"][0] and "xnext" in fp.text(), (got["done"], fp.text()[-24:])


def test_950_mutations_bite():
    """변이 — ① 모호함 표지를 끄면 실측 그대로 통째 대체가 공백을 지운다(recovered) ② 검증의 `"?"` 너그러움을 끄면
    첫 판을 못 지난다(초안 — 손상은 없다)."""
    from harness import patched
    from pytmuxlib.claude import claude as cc
    with patched(cc, fold_ambiguous=lambda *a: False):
        _fp, got, _w = _fold_edit(X950, 3, ["word_left"])
    assert "whole" in got["done"][0] and "xnext" in got["text"], (got["done"], got["text"][-24:])
    real = cc.fold_align

    def strict(im, exp, xf=()):
        return real(im, exp, tuple((o, "" if s == "?" else s) for o, s in xf))
    with patched(pe, fold_align=strict):
        _fp, got, _w = _fold_edit(X950, 3, ["word_left"])
    assert got["done"][0] != ("bulk",) and "x next" in got["text"], (got["done"], got["text"][-24:])


# ── pytmux-951 — 지우기(bs) 도중 게이트 밖 쓰기가 커서를 R 너머로 옮기면 Backspace 를 더 보내지 않는다 ──────
# 실측(FS 2/2 · control `send-keys C-e Z`): 엔진이 `rem = 커서 − L` 로 남은 수를 세어 글 끝을 지웠다
# (`the quick brfox jumps over thQQ …` — 사용자 글 10여 자 손실).
T951 = "the quick brown fox jumps over the lazy dog"


def _bs_hijacked():
    """`brown ` 을 Shift+→ 로 골라(커서 = R) `Q` 대체 — 첫 Backspace 묶음이 닿은 직후 밖에서 `C-e Z`."""
    fp = FakePrompt(T951, 10)
    real, hit = fp.feed, [False]

    def feed(data):
        real(data)
        if not hit[0] and BS in data:
            hit[0] = True
            real(b"\x05Z")                                 # 게이트 밖 쓰기 — 커서를 글 끝으로
    st = _select(fp, ["right"] * 6)
    fp.feed = feed
    return fp, _edit(fp, [], "replace", text="Q", typed=b"Q", sel=st)


def test_951_bs_stops_when_cursor_jumps_past_R():
    fp, got = _bs_hijacked()
    after = got["bytes"].split(b"\x05Z", 1)[-1]
    assert BS not in after, f"커서가 R 너머로 간 뒤에도 Backspace 를 보냈다: {after!r}"
    assert got["text"].endswith("lazy dogZ"), got["text"]           # 글 끝은 그대로
    assert got["done"][0][-1] == "draft" and got["done"][1], got["done"]
    assert got["dropped"] and not got["released"] and got["draft"] == ["the quick Qfox jumps over the lazy dog"]


def test_951_mutation_without_the_guard_eats_the_tail():
    """변이 — 가드를 빼면(종전 `rem = 커서 − L`) 실측 그대로 글 끝을 지운다."""
    from harness import patched
    with patched(pe, _jumped_past_r=lambda ed, im: False):
        _fp, got = _bs_hijacked()
    assert not got["text"].endswith("lazy dogZ"), got["text"]


def test_942_call_sites():
    import inspect
    from pytmuxlib import clientcmd
    assert "fold_align(im, expected, xfolds)" in inspect.getsource(pe.matches)
    # 숨은 공백 위 커서는 L·R 과 같은 자리(pytmux-948) — 셀 검증·끝 판정이 같은 `same_spot` 을 쓴다.
    # 모호한 자름(pytmux-950) — 통째 대체·되돌리기 기준이 그 읽기를 굽지 않는다 · 긁기가 표지를 세운다.
    assert '"whole" in ed.branch or ed.ambig' in inspect.getsource(pe._whole)
    assert "None if ed.ambig" in inspect.getsource(pe._try_start)
    assert "fold_ambig_offsets(im)" in inspect.getsource(pe.start)
    from pytmuxlib.claude import claude as cc
    assert "_fold_is_ambiguous(" in inspect.getsource(cc.claude_input_map)
    assert "same_spot(im, im.cursor, ed.lo)" in inspect.getsource(pe._at_l)
    assert "same_spot(im, im.cursor, ed.lo)" in inspect.getsource(pe.verify)
    assert "same_spot(im, im.cursor, ed.hi)" in inspect.getsource(pe.on_screen)
    assert "ps._reread(nm, im.cursor, sel.head)" in inspect.getsource(pe.start)
    # 통째 대체의 비우기는 «화면 행으로 센 글을 단계로»(pytmux-942 × 861 결함 A) — 엔진 whole·undo·한 바퀴 더.
    assert "pr.clear_stages(fold_rows_text(im))" in inspect.getsource(pe._whole)
    assert "pr.clear_stages(fold_rows_text(im))" in inspect.getsource(pe.start)
    assert "pr.clear_stages(fold_rows_text(im))" in inspect.getsource(pe.on_screen)
    assert "clientfeatures.prompt_text(self, pane_id, rows=True)" in inspect.getsource(clientcmd)
    assert "scraped if rows is None else rows" in inspect.getsource(clientcmd._CommandMixin._prompt_replace)


# ── 942 × 861 결함 A 합성 — 접힌 긴 줄을 66 바이트 넘는 글로 통째 대체 ─────────────────────────
# 두 고침이 따로는 각자 초록이었다: A 는 비우기를 단계로 나눴고(넘친 덩어리 없음) D 는 횟수를 화면 행으로 셌다
# (접힌 행 잔여 없음). 합치면 «화면 행으로 센 글을 단계로» 보내야 한다 — 둘 중 하나라도 빠지면 아래가 운다.
NEW_LONG = "fix the bug in parser and keep the folded prompt clean " * 2     # 붙여넣기만 100 바이트 넘음


def _undo_folded_bursty():
    cur = LONG5.index(" consectetur")                     # 윗행 커서 — 원 글 셈이면 아래 행이 남는 자리
    return FakePrompt(LONG5, cur, width=108, burst=BURST)


def test_942x861a_whole_replace_of_folded_prompt_clears_on_the_first_round():
    """엔진(되돌리기 = 통째 대체) — 접힌 다섯 행 + 넘치면 앞 3글자를 남기는 자식에서 첫 바퀴의 단계로
    깨끗이 비고(«한 바퀴 더» 없음) 새 글이 그대로 선다. 넘친 덩어리는 하나도 없다."""
    from harness import patched
    from pytmuxlib import promptreplace as pr
    assert len(_paste(NEW_LONG)) > 66 and len(pr.clear_bytes(LONG5)) > 66
    calls = []

    def spy(im):
        calls.append(im.text)
        return fold_rows_text(im)
    fp = _undo_folded_bursty()
    with patched(pe, fold_rows_text=spy):
        got = _edit(fp, [], "undo", undo=NEW_LONG, sel=ps.Sel())
    assert fp.text() == NEW_LONG, fp.text()
    assert got["done"] == (("undo",), False, False), got["done"]
    assert not [b for b in fp.bursts if b[1]], f"넘친 덩어리가 있다: {fp.bursts}"
    assert calls == [LONG5], f"첫 바퀴에 안 비었다(한 바퀴 더): {len(calls)}"
    # 변이 ① — 원 글로 세면(942 이전) End·Ctrl+U 가 모자라 커서 뒤 접힌 행이 남고 초안으로 떨어진다.
    fp = _undo_folded_bursty()
    with patched(pe, fold_rows_text=lambda im: im.text or ""):
        got = _edit(fp, [], "undo", undo=NEW_LONG, sel=ps.Sel())
    assert fp.text() != NEW_LONG and got["done"][1], (fp.text()[:40], got["done"])
    # 변이 ② — 화면 행으로 세도 한 쓰기로 보내면(861 이전) 넘친 덩어리가 앞 글자를 남긴다.
    fp = _undo_folded_bursty()
    with patched(pe, _whole_next=_whole_at_once):
        got = _edit(fp, [], "undo", undo=NEW_LONG, sel=ps.Sel())
    assert fp.text() != NEW_LONG and got["done"][1], (fp.text()[:40], got["done"])


def test_942x861a_compose_apply_of_folded_prompt_clears_in_row_counted_stages():
    """작성창 적용(`clientcmd._prompt_replace`) — 보낸 단계가 **화면 행 셈** 의 `clear_stages` 이고 첫 판에
    기대 글이 선다. 원 글 셈으로 바꾸면 접힌 아래 행이 남아 확인이 어긋난다."""
    from pytmuxlib import promptreplace as pr
    cur = LONG5.index(" consectetur")
    fp, app = _compose_rig(LONG5, cursor=cur, width=108, burst=BURST)
    rows_text = fold_rows_text(claude_input_map(fp.rows(), (), fp.cursor_xy()))
    assert rows_text.count("\n") == 4
    got = _apply(app, NEW_LONG)
    assert got == pr.OK and fp.text() == NEW_LONG, (got, fp.text()[:60], fp.bursts)
    assert not [b for b in fp.bursts if b[1]], fp.bursts
    stages = pr.clear_stages(rows_text)
    assert app.sent_in == stages[:len(app.sent_in)] and len(app.sent_in) >= 2, app.sent_in
    assert all(len(b) <= pr.STAGE_MAX_BYTES for b in app.sent_in), [len(b) for b in app.sent_in]
    # 변이 — 횟수를 원 글로 세면(942 이전) 같은 자식에 잔여가 남는다.
    fp, app = _compose_rig(LONG5, cursor=cur, width=108, burst=BURST)
    raw = app._prompt_text
    app._prompt_text = lambda a, p, rows=False: raw(a, p)
    got = _apply(app, NEW_LONG)
    assert fp.text() != NEW_LONG and got == "mismatch", (got, fp.text()[:60])
