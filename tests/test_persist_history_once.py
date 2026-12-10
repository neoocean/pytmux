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
