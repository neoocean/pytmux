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

import harness  # noqa: F401 (경로 설정)
from _fake_prompt import PASTE_CLOSE, PASTE_OPEN, TOP, FakePrompt

from pytmuxlib.claude import promptedit as pe
from pytmuxlib.claude import promptsel as ps
from pytmuxlib.claude.claude import claude_input_map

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
    out = {"copy": [], "draft": [], "notice": [], "done": None, "released": False, "pass": False}
    writes = [0]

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
            elif k == "done":
                out["done"] = (a[1], a[2], a[3])
            elif k == "pass":
                out["pass"] = True
            elif k in ("copy", "draft", "notice"):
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
    assert pr.clear_bytes("hello") in got["bytes"], "통째 대체는 promptreplace.clear_bytes 를 쓴다"


def test_draft_when_whole_replace_fails_too():
    """③ 통째 대체도 안 맞는다 → 멈추고 기대 글을 초안으로 + «어긋났습니다» 알림."""
    fp = FakePrompt("hello world", fault=("many", 5))
    fp.drop_pastes = 9
    got = _edit(fp, ["left"] * 5, "replace", text="X", typed=b"X")
    branch, failed, unverified = got["done"]
    assert branch[-1] == "draft" and failed and not unverified, got["done"]
    assert got["draft"] == ["hello X"], got["draft"]
    assert got["notice"] == ["drift"] and got["released"]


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


def test_gate_cap_force_releases_unverified_and_stops_sending():
    """정상 경로가 상한 안에 검증까지 못 갔다(자식이 멎었다) — 붙든 입력을 놓고 «검증 못 함»."""
    fp = FakePrompt("hello world")
    got = _edit(fp, ["left"] * 5, "replace", text="x", typed=b"x", hold_at=0.0, frozen_after=1)
    assert got["done"][1:] == (False, True), got["done"]
    assert got["done"][0][-1] == "unverified" and got["notice"] == ["unverified"]
    assert got["released"] and got["text"] == "hello worldx"
    # →×5 는 닿았고 Backspace 묶음은 자식이 삼켰다 — 방출 뒤로는 아무것도 더 안 보낸다(사용자 글자를 지우게 된다).
    assert got["bytes"] == R * 5 + b"x", got["bytes"]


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
