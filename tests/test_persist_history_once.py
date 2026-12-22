"""세션 유지 내보내기가 스크롤백을 **한 번만** 싣는다(pytmux/pytmux-922).

종전 `Pane.export_state` 는 같은 스크롤백을 `"screen"`(이력+화면 · viewport 이전 이미지용
하위호환 키)과 `"history"` 두 키에 실어 상태 JSON 이 정확히 2배였다 — 10만 행에서 export
4~7.5 s · import 최대 32 s 동안 단일 스레드 서버 루프가 멈췄다(pytmux-894 측정).

세 가지를 잰다:
  ① 스크롤백 행이 내보낸 JSON 에 한 번만 나온다(크기도 이력 하나 몫).
  ② 왕복(export → JSON → import)의 글자·스타일·커서가 원본과 같다.
  ③ **옛 판이 쓴 상태 파일**을 새 판이 그대로 되살린다 — 세션 유지 재시작은 옛 코드가 쓴
     파일을 새 코드가 읽는다. `_OLD_FILE` 은 수정 전 HEAD(git 2f2983ae)의 `export_state`
     가 실제로 낸 값을 그대로 얼린 것이다(`plugin_state` 만 뺐다 — 없으면 빈 것으로 읽는다).
     더 옛 꼴(`screen` 만 있고 viewport 없음)도 함께 잰다.
"""
import json
import random
from unittest.mock import patch

import harness  # noqa: F401
from pytmuxlib.model import Pane


def _feed_bytes() -> bytes:
    """`_OLD_FILE` 을 만든 것과 같은 입력 — 색·굵게·256색 배경·넓은 글자·밑줄·커서 이동."""
    out = []
    for i in range(12):
        out.append(f"\x1b[3{i % 8}mrow-{i:02d}\x1b[0m "
                   f"\x1b[1;48;5;{100 + i}m한글{i}\x1b[0m tail\r\n")
    out.append("\x1b[4mlast\x1b[0m line\x1b[3;5H")
    return "".join(out).encode()


def _state(p: Pane) -> tuple:
    """복원 결과를 비교할 값 — 스크롤백·화면(SGR 포함 직렬화)과 커서."""
    c = p._main.cursor
    return (p._export_history(), p._export_viewport(), (c.x, c.y, bool(c.hidden)))


# 수정 전 HEAD 의 export_state 출력(20x5 패널 · _feed_bytes) — 손으로 고치지 않는다.
_OLD_FILE = r'''
{
 "_claude_account": null,
 "_claude_account_full": null,
 "_claude_account_manual": false,
 "_pending_rename": null,
 "bracketed": false,
 "child_pid": -1,
 "cols": 20,
 "cursor": {
  "hidden": false,
  "x": 4,
  "y": 2
 },
 "history": [
  "\u001b[0;30mrow-00\u001b[0m \u001b[0;1;48;2;135;135;0m\ud55c\uae000\u001b[0m tail",
  "\u001b[0;31mrow-01\u001b[0m \u001b[0;1;48;2;135;135;95m\ud55c\uae001\u001b[0m tail",
  "\u001b[0;32mrow-02\u001b[0m \u001b[0;1;48;2;135;135;135m\ud55c\uae002\u001b[0m tail",
  "\u001b[0;33mrow-03\u001b[0m \u001b[0;1;48;2;135;135;175m\ud55c\uae003\u001b[0m tail",
  "\u001b[0;34mrow-04\u001b[0m \u001b[0;1;48;2;135;135;215m\ud55c\uae004\u001b[0m tail",
  "\u001b[0;35mrow-05\u001b[0m \u001b[0;1;48;2;135;135;255m\ud55c\uae005\u001b[0m tail",
  "\u001b[0;36mrow-06\u001b[0m \u001b[0;1;48;2;135;175;0m\ud55c\uae006\u001b[0m tail",
  "\u001b[0;37mrow-07\u001b[0m \u001b[0;1;48;2;135;175;95m\ud55c\uae007\u001b[0m tail"
 ],
 "host_pane_id": null,
 "kbd_alt": [],
 "kbd_main": [],
 "master_fd": -1,
 "mouse_modes": [],
 "mouse_owner_pgid": 0,
 "mouse_sgr": false,
 "pane_key": null,
 "prompt_clear_queue": [],
 "rows": 5,
 "screen": [
  "\u001b[0;30mrow-00\u001b[0m \u001b[0;1;48;2;135;135;0m\ud55c\uae000\u001b[0m tail",
  "\u001b[0;31mrow-01\u001b[0m \u001b[0;1;48;2;135;135;95m\ud55c\uae001\u001b[0m tail",
  "\u001b[0;32mrow-02\u001b[0m \u001b[0;1;48;2;135;135;135m\ud55c\uae002\u001b[0m tail",
  "\u001b[0;33mrow-03\u001b[0m \u001b[0;1;48;2;135;135;175m\ud55c\uae003\u001b[0m tail",
  "\u001b[0;34mrow-04\u001b[0m \u001b[0;1;48;2;135;135;215m\ud55c\uae004\u001b[0m tail",
  "\u001b[0;35mrow-05\u001b[0m \u001b[0;1;48;2;135;135;255m\ud55c\uae005\u001b[0m tail",
  "\u001b[0;36mrow-06\u001b[0m \u001b[0;1;48;2;135;175;0m\ud55c\uae006\u001b[0m tail",
  "\u001b[0;37mrow-07\u001b[0m \u001b[0;1;48;2;135;175;95m\ud55c\uae007\u001b[0m tail",
  "\u001b[0;30mrow-08\u001b[0m \u001b[0;1;48;2;135;175;135m\ud55c\uae008\u001b[0m tail",
  "\u001b[0;31mrow-09\u001b[0m \u001b[0;1;48;2;135;175;175m\ud55c\uae009\u001b[0m tail",
  "\u001b[0;32mrow-10\u001b[0m \u001b[0;1;48;2;135;175;215m\ud55c\uae0010\u001b[0m tail",
  "\u001b[0;33mrow-11\u001b[0m \u001b[0;1;48;2;135;175;255m\ud55c\uae0011\u001b[0m tail",
  "\u001b[0;4:1mlast\u001b[0m line"
 ],
 "title": "shell",
 "viewport": [
  "\u001b[0;30mrow-08\u001b[0m \u001b[0;1;48;2;135;175;135m\ud55c\uae008\u001b[0m tail",
  "\u001b[0;31mrow-09\u001b[0m \u001b[0;1;48;2;135;175;175m\ud55c\uae009\u001b[0m tail",
  "\u001b[0;32mrow-10\u001b[0m \u001b[0;1;48;2;135;175;215m\ud55c\uae0010\u001b[0m tail",
  "\u001b[0;33mrow-11\u001b[0m \u001b[0;1;48;2;135;175;255m\ud55c\uae0011\u001b[0m tail",
  "\u001b[0;4:1mlast\u001b[0m line"
 ]
}
'''


async def test_export_carries_each_scrollback_row_once():
    p = Pane(-1, -1, 80, 24, history_limit=5000)
    p.feed("".join(f"marker-{i:05d} body\r\n" for i in range(2000)).encode())
    d = p.export_state()
    hist = d["history"]
    assert len(hist) > 1900, len(hist)
    blob = json.dumps(d)
    dup = [m for m in ("marker-00000", "marker-00977", "marker-01950")
           if blob.count(m) != 1]
    assert not dup, ("스크롤백 행이 상태 파일에 두 번 이상 실렸다(pytmux-922)", dup,
                     sorted(k for k, v in d.items() if isinstance(v, list)
                            and any("marker-00000" in str(x) for x in v)))
    # 크기: 이력 + 화면 몫에 작은 머리만 붙는다(종전은 이력이 한 벌 더 = ~2배).
    body = len(json.dumps(hist)) + len(json.dumps(d["viewport"]))
    assert len(blob) <= body + 4096, (len(blob), body)
    assert "screen" not in d, "하위호환 키 screen 을 다시 쓰기 시작했다(이력 이중 기록)"


async def test_roundtrip_keeps_text_styles_and_cursor():
    p = Pane(-1, -1, 20, 5, history_limit=1000)
    p.feed(_feed_bytes())
    p.feed("".join(f"\x1b[38;2;{i};200;9m색{i}\x1b[0m \x1b[7m반전\x1b[0m\r\n"
                   for i in range(30)).encode())
    p.feed(b"\x1b[2;7H")
    q = Pane(-1, -1, 20, 5, history_limit=1000)
    q.import_state(json.loads(json.dumps(p.export_state())))
    assert _state(q) == _state(p)
    assert len(q._main.history.top) == len(p._main.history.top)
    # 셀 단위 — 렌더(글자 + 스타일)도 같다.
    assert q.render(True)[0] == p.render(True)[0]
    assert q._export_screen() == p._export_screen()


async def test_old_version_file_imports_identically():
    """옛 판(screen+history+viewport 셋 다)이 쓴 파일을 새 판이 되살린 결과 = 원본 패널."""
    old = json.loads(_OLD_FILE)
    assert {"screen", "history", "viewport"} <= set(old), "얼린 옛 파일이 망가졌다"
    ref = Pane(-1, -1, 20, 5, history_limit=1000)
    ref.feed(_feed_bytes())
    q = Pane(-1, -1, 20, 5, history_limit=1000)
    q.import_state(old)
    assert _state(q) == _state(ref)
    assert q.render(True)[0] == ref.render(True)[0]
    # 되살린 패널이 다시 내보내면(다음 재시작) 새 꼴이다 — 이력은 한 번.
    again = q.export_state()
    assert "screen" not in again
    assert again["history"] == old["history"] and again["viewport"] == old["viewport"]


async def test_pre_viewport_file_with_screen_only_still_imports():
    """더 옛 꼴(viewport·cursor·history 없음 · screen 만) — 평문 경로로 줄과 스타일이 산다."""
    old = json.loads(_OLD_FILE)
    lines = old["screen"]
    q = Pane(-1, -1, 20, 5, history_limit=1000)
    q.import_state({"cols": 20, "rows": 5, "screen": lines})
    got = q._export_history() + q._export_viewport()
    while got and not got[-1]:
        got.pop()
    assert got == lines, (got, lines)


def _restored_screen(scr):
    def row(line):
        return (getattr(line, "wrapped", False), tuple(line), tuple(line[x] for x in range(scr.columns)))
    c = scr.cursor
    return (scr.scrolled, scr.dirty_shift, scr.dirty.copy(), (c.x, c.y, c.hidden, c.attrs),
            [row(scr.buffer[y]) for y in range(scr.lines)])


def test_direct_history_matches_vt():
    rng = random.Random(983)
    colors = ["\x1b[0;31m", "\x1b[0;1;4:3;58;2;10;20;30;38;2;40;50;60m",
              "\x1b[38;5;123m", "\x1b[0;48;2;20;30;40m"]
    other = ["\x1b]8;;https://example.org\x1b\\link\x1b]8;;\x1b\\",
             "👩‍💻🙂", "e\u0301", "\u0301", "끝\uffff", "x" * 33, "\x1b[31mred", "\x1b[0m"]
    for i in range(64):
        height = rng.choice([1, 2, 4, 7])
        limit = rng.choice([1, 21, 250])
        panes = [Pane(-1, -1, 16, height, history_limit=limit) for _ in range(2)]
        for p in panes:
            p._main.history.top.budget = 1500 if i % 3 == 0 else None
        hist = []
        for _ in range(14):
            hist += [rng.choice(["", "abc   ", "한글  ", "x" * 16, "a한b",
                                 rng.choice(colors) + "hi한" + "\x1b[0m tail"])
                     for _ in range(rng.randrange(1, 16))]
            hist.append(rng.choice(other))
        hist += ["a", "b"] * 6
        if i % 4 == 0:
            hist += ["\x1b[2Aoverwrite", "x" * 16, "\x1b[3J"]
        d = dict(history=hist, viewport=["\u0301", "z", "", "\x1b[32mend"][:height],
                 cursor=dict(x=3, y=1, hidden=True), alt_active=i % 2,
                 alt_viewport=["alt", "글"], alt_cursor=dict(x=1, y=1))
        a, b = panes
        with patch.object(Pane, "_restore_history", lambda p, h, v:
                          p.feed("\r\n".join(h + v).encode("utf-8", "ignore"))):
            a.import_state(d)
        b.import_state(d)
        for data in (b"", b"\x1b[?1049l\r\nnext\r\nmore"):
            if data:
                a.feed(data)
                b.feed(data)
            assert a._feed_seq == b._feed_seq and a._child_wrote == b._child_wrote
            assert a.alt_active == b.alt_active and a._gfx_scrolled() == b._gfx_scrolled()
            assert _restored_screen(a.screen) == _restored_screen(b.screen), i
            assert _restored_screen(a._main) == _restored_screen(b._main), i
            left, right = [p._main.history.top for p in panes]
            assert (len(left), left.nbytes) == (len(right), right.nbytes), i
            for x, y in zip(left, right):
                assert all(getattr(x, k) == getattr(y, k) for k in x.__slots__), (i, x, y)


def test_history_bypasses_tokenizer_between_complex_rows():
    p = Pane(-1, -1, 24, 3)
    colored = "\x1b[0;1;31mred\x1b[0m plain"
    lines = ["abc"] * 20 + ["👋", "\x1b[32m", "green", "\x1b[0m"] + [colored] * 20
    with patch.object(p._tok, "feed", wraps=p._tok.feed) as feed:
        p.import_state(dict(history=lines, viewport=["a", "", ""]))
    seen = b"".join(c.args[0] for c in feed.call_args_list)
    assert seen.count(b"abc") <= 2 and seen.count(b"red") <= 2
    assert b"green" in seen and "👋".encode() in seen
    assert p._main.scrolled == len(lines)


def test_history_cap_keeps_absolute_image_and_prompt_positions():
    from pytmuxlib import blocks

    source = Pane(-1, -1, 40, 5)
    source.feed(b"\x1b[2;4H\x1b_Ga=T,f=24,s=1,v=1,i=7,c=1,r=1,C=1;AQID\x1b\\")
    state = source.export_state()
    assert state["gfx"]
    state["history"] = [f"row {i}" for i in range(2100)]
    state["viewport"][1] = "\x1b]133;A\x07prompt"
    p = Pane(-1, -1, 40, 5, history_limit=100)
    p.osc_handler = blocks.pane_osc
    p.import_state(state)
    assert p._main.scrolled == 2100
    assert len(p._main.history.top) == 100 and p._main.history.top[0].text == "row 2000"
    assert p.gfx.placements()[0].abs_row == 2101
    # OSC가 도착하는 순간(104)은 마지막 세 줄이 아직 밀려들기 전이다. 그 세 줄이 상한에서 맨 위를
    # 밀어내므로 블록도 101 로 당겨져 프롬프트 글이 있는 행을 가리킨다(pytmux-1021).
    ref = Pane(-1, -1, 40, 5, history_limit=100)
    ref.osc_handler = blocks.pane_osc
    ref.feed("\r\n".join(state["history"] + state["viewport"]).encode())
    assert p._blocks_segmenter.blocks[0].start_row == ref._blocks_segmenter.blocks[0].start_row == 101
    for q in (p, ref):
        assert "".join(q._main.buffer[101 - 100][x].data for x in range(40)).strip() == "prompt"
    assert p._blocks_dirty


def test_empty_last_view_preserves_child_output_flag():
    for hist in (["abc"], ["", ""], ["👋"], ["\x1b[31mred", "\x1b[0m"]):
        p = Pane(-1, -1, 8, 1)
        p.import_state(dict(history=hist, viewport=[""]))
        assert p._child_wrote and p._feed_seq == 2, hist  # 화면과 커서 이동
        assert p._main.scrolled == len(hist)
