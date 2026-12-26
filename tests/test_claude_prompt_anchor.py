"""JSONL 사용자 턴이 Claude 패널의 블록 경계를 확정한다."""
import asyncio
import importlib
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

import harness  # noqa: F401 (경로 설정)
from pytmuxlib import featurecalls_io, featurecalls_life
from pytmuxlib.blocks import pane_osc
from test_claude_prompt_blocks import _FakePane


claude = importlib.import_module("pytmuxlib.claude.claude")
promptblocks = importlib.import_module("pytmuxlib.claude.promptblocks")
servermixin = importlib.import_module("pytmuxlib.claude.servermixin")
turns = importlib.import_module("pytmuxlib.claude.turns")


def _user(content, **fields):
    return {"type": "user", "message": {"content": content}, **fields}


async def _drain_callbacks():
    """이미 예약된 루프 콜백(퓨처 완료 콜백 등)이 다 돈 뒤에 돌아온다 — 고정 대기 없이.

    `call_soon` 은 FIFO 라, 지금 예약한 표시가 서면 그보다 먼저 예약된 것은 끝났다."""
    done = asyncio.Event()
    asyncio.get_running_loop().call_soon(done.set)
    await done.wait()


def _append(path, *events):
    with path.open("a", encoding="utf-8") as fh:
        for event in events:
            fh.write(json.dumps(event, ensure_ascii=False) + "\n")


def _connect(pane, *events):
    with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as folder:
        path = Path(folder) / "session.jsonl"
        _append(path, *events)
        prompts = turns.TurnFile(str(path)).refresh_prompts(None)
    assert prompts is not None
    promptblocks.set_anchor_prompts(pane, prompts)


def _starts(pane):
    return [block["start"] for block in promptblocks.wire(pane)]


async def test_only_submitted_turns_anchor_scrollback():
    pane = _FakePane(cols=80, rows=6).write(
        "배너", "❯ 첫 번째 작업을 해줘", "⏺ 작업 중 질문",
        "❯ 1. Yes", "  2. No", "Enter to select · Esc to cancel",
        "❯ 무엇", "❯ 두 번째 작업도 해줘", "⏺ 끝났습니다",
    )
    first, second = _user("첫 번째   작업을 해줘"), _user("두 번째 작업도 해줘")
    _connect(pane, first, second)
    assert _starts(pane) == [1, 7]

    # 선택 커서는 스크롤백 끝, 안내는 화면에 있다. 예전 턴과 같은 글이어도 제외한다.
    _connect(pane, first, _user("1. Yes\n2. No"), second)
    assert _starts(pane) == [1, 7]


async def test_numbered_prompt_and_command_anchor_but_metadata_does_not():
    pane = _FakePane(cols=80, rows=16).write(
        "❯ 1. 숫자로 시작하는 프롬프트", "⏺ 답",
        "❯ 1. Yes", "  2. No", "Enter to select · Esc to cancel",
        "❯ 숨은 기록", "❯ 서브에이전트 입력", "❯ 도구 결과", "❯ 작업 완료",
        "❯ /model opus", "⏺ 변경",
    )
    _connect(pane,
             _user("1. 숫자로 시작하는 프롬프트"),
             _user("1. Yes"),
             _user("숨은 기록", isMeta=True),
             _user("서브에이전트 입력", isSidechain=True),
             _user([{"type": "tool_result", "content": "도구 결과"}]),
             _user("<task-notification><summary>작업 완료</summary></task-notification>"),
             _user("<command-name>/model</command-name><command-args>opus</command-args>"))
    assert _starts(pane) == [0, 9]


async def test_wrapped_and_indented_lines_disambiguate_the_same_first_line():
    pane = _FakePane(cols=20, rows=7).write(
        "❯ Compare the identically named file", "⏺ Done",
        "❯ Compare the identically wrong file", "⏺ Wrong",
        "❯ 다음 단계", "  이 파일을 확인해", "⏺ Done",
    )
    assert pane.screen.history.top[0].wrapped
    _connect(pane,
             _user("Compare the identically named file"),
             _user("다음 단계\n    이 파일을 확인해"))
    assert _starts(pane) == [0, 6]


async def test_indented_output_can_follow_a_complete_prompt():
    pane = _FakePane(cols=40, rows=9).write(
        "❯ 결과를 확인해 줘", "  들여쓴 응답", "⏺ 답",
        "❯ 결과를 확인해 줘 잘못된 후보", "⏺ 답",
    )
    _connect(pane, _user("결과를 확인해 줘"))
    assert _starts(pane) == [0]


async def test_malformed_records_do_not_hide_a_submitted_turn():
    pane = _FakePane().write("❯ 제출한 작업", "⏺ 답")
    _connect(pane, _user("제출한 작업"),
             {"type": "user", "message": "broken"},
             _user([{"type": "tool_result", "tool_use_id": {}, "content": "broken"}]),
             {"type": "assistant", "message": 42})
    assert _starts(pane) == [0]


async def test_a_wide_character_wrap_does_not_insert_a_space():
    pane = _FakePane(cols=11, rows=7).write("❯ 가나다라마바", "⏺ 답")
    assert pane.screen.buffer[0].wrapped
    _connect(pane, _user("가나다라마바"))
    assert _starts(pane) == [0]


async def test_prefixes_and_repetitions_require_a_unique_ordered_pair():
    pane = _FakePane(cols=60, rows=16).write(
        "❯ 진행 상황을 알려", "⏺ 답",
        "❯ 반복할 작업", "⏺ 답",
        "❯ 네", "⏺ 답",
        "❯ 반복할 작업", "⏺ 답",
        "❯ 네", "⏺ 답",
        "❯ 유일한 마지막 행", "⏺ 답",
    )
    _connect(pane,
             _user("진행 상황을 알려 줘"),
             _user("반복할 작업"),
             _user("네"),
             _user("반복할 작업"),
             _user("유일한 마지막 행"))
    # 두 반복의 대응은 순서로 확정된다. 짧은 두 후보 중에는 첫 번째만 그 사이에 있다.
    assert _starts(pane) == [0, 2, 4, 6, 10]

    _connect(pane, _user("네"), _user("반복할 작업"))
    assert _starts(pane) == [4, 6]

    _connect(pane, _user("네"), _user("유일한 마지막 행"))
    assert _starts(pane) == [10]


async def test_crossing_candidates_are_not_arbitrarily_chosen():
    pane = _FakePane(rows=10).write("❯ 둘째 요청", "⏺ 답", "❯ 첫째 요청", "⏺ 답",
                                     "❯ 셋째 요청", "⏺ 답")
    _connect(pane, _user("첫째 요청"), _user("둘째 요청"), _user("셋째 요청"))
    assert _starts(pane) == [4]


async def test_without_a_transcript_the_screen_fallback_is_unchanged():
    pane = _FakePane(cols=80, rows=10).write(
        "❯ 첫 작업", "⏺ 응답", "❯ 1. Yes", "  2. No",
        "Enter to select · Esc to cancel", "❯ 화면 후보",
    )
    assert _starts(pane) == claude.claude_prompt_marks(pane.texts()) == [0, 5]


async def test_even_a_matching_live_input_line_is_not_a_block():
    rule = "─" * 24
    pane = _FakePane(rows=9).write("❯ 첫 작업", "⏺ 답", rule, "❯ 첫 작업", rule)
    pane.screen.cursor.y = 3
    _connect(pane, _user("첫 작업"))
    assert _starts(pane) == [0]

    pane = _FakePane(rows=9).write(
        "❯ 첫 작업", "  다음 줄", "⏺ 답", "❯ 첫 작업", "  다음 줄")
    pane.screen.cursor.y = 4
    _connect(pane, _user("첫 작업\n다음 줄"))
    assert _starts(pane) == [0]


async def test_confirmed_empty_payload_overrides_shell_blocks_and_clears_old_boundaries():
    pane = _FakePane().write("❯ 화면 후보", "⏺ 답")
    pane.osc_handler = featurecalls_life.pane_osc
    for code, param in (("133", "A"), ("633", "E;claude;n"), ("133", "C")):
        pane_osc(pane, code, param)
    assert featurecalls_io.pane_blocks_changed(pane)
    assert featurecalls_io.pane_blocks(pane)[0]["state"] == "turn"
    _connect(pane)
    assert pane.dirty
    assert featurecalls_io.pane_blocks_changed(pane)
    assert featurecalls_io.pane_blocks(pane) == []
    assert not featurecalls_io.pane_blocks_changed(pane)


async def test_path_resolution_discards_a_result_for_a_replaced_shell():
    pane = _FakePane()
    pane.child_pid = 11
    srv = servermixin.ServerClaudeMixin()
    srv._pane_shell_pid = lambda p: p.child_pid
    loop = asyncio.get_running_loop()
    old, current = loop.create_future(), loop.create_future()
    seen = []

    with patch.object(loop, "run_in_executor", side_effect=[old, current]) as executor:
        assert srv._xc_resolve_path(pane, on_ready=lambda: seen.append(pane._xc_path)) is None
        pane.child_pid = 22
        old.set_result("old.jsonl")
        await _drain_callbacks()
        assert getattr(pane, "_xc_path", None) is None
        assert seen == []

        assert srv._xc_resolve_path(pane) is None
        assert executor.call_args.args[-1] == 22
        current.set_result("current.jsonl")
        await _drain_callbacks()
        assert seen == ["current.jsonl"]


async def test_executor_refresh_dirties_an_unchanged_screen_after_a_delayed_append():
    pane = _FakePane().write("❯ 늦게 기록된 작업", "⏺ 답")
    pane._scan_seq = pane._feed_seq
    pane._was_busy = pane._hdr_claude = pane._fmt_unknown = False
    pane._busy_exit_miss = 0
    pane._claude_model_cand = None
    sess = SimpleNamespace(tabs=[SimpleNamespace(window=SimpleNamespace(panes=lambda: [pane]))])
    srv = servermixin.ServerClaudeMixin()
    srv._pane_shell_pid = lambda p: -1
    with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as folder:
        path = Path(folder) / "session.jsonl"
        path.touch()
        srv._xc_apply_path(pane, str(path))

        async def refresh():
            pane.dirty = False
            with patch.object(servermixin, "_XC_ANCHOR_INTERVAL", 0):
                assert srv._scan_claude(sess, sess.tabs[0].window) is False
            # 작업이 아니라 **반영**을 기다린다 — 이미 끝난 future 를 await 하면 루프에 양보하지
            # 않아 완료 콜백이 돌기 전에 단언한다(pytmux-1096 · 부하에서 절반 넘게 떨어졌다).
            assert pane._xc_anchor_job is not None
            assert await harness.wait_for(lambda: pane._xc_anchor_job is None, timeout=5, step=0)

        await refresh()
        assert pane.dirty and promptblocks.wire(pane) == []
        promptblocks.clear_dirty(pane)
        _append(path, _user("늦게 기록된 작업"))
        await refresh()
        assert pane._scan_seq == pane._feed_seq
        assert pane.dirty and promptblocks.dirty(pane)
        assert _starts(pane) == [0]

        # 절단으로 턴이 사라져도 같은 화면에 빈 목록을 새로 보낸다.
        promptblocks.clear_dirty(pane)
        path.write_bytes(b"")
        await refresh()
        assert pane.dirty and promptblocks.dirty(pane)
        assert promptblocks.wire(pane) == []
