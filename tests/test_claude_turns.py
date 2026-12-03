"""Claude 세션 기록 → 턴 묶기(pytmux-704 · 설계 `pytmux/claude-turns-transcript-panel-design-2026-12-01` §3).

# 지키는 계약

1. **Rust 항목 파서와 같은 규칙** — 같은 픽스처(`client/crates/claude/tests/fixtures/session.jsonl`)
   에서 프롬프트 · 답 · 도구 상태가 Rust 시험(`lib_tests.rs`)의 기대와 같다. 둘이 갈리면
   GUI Summary 판과 턴 목록 판이 같은 기록을 다르게 말한다.
2. 사람이 친 것만 턴이 된다 — `isMeta` · 하네스 안내 줄 · tool_result 전용 줄은 아니다.
3. 슬래시 명령은 **명령 턴**이다(사용자 결정 Q3) · 그 출력은 그 턴의 답이다.
4. 중단 문구는 턴이 아니라 앞 턴의 표시다. 서브에이전트(sidechain)는 뺀다.
5. 이어 읽기는 반쪽 줄을 보류하고, 파일이 줄면 처음부터 다시 묶는다. 상한을 지킨다.
"""
import importlib
import json
import os
import tempfile

import harness  # noqa: F401 (경로 설정)

turns = importlib.import_module("pytmuxlib.plugins.claude-code.turns")

_FIXTURE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "client", "crates", "claude", "tests", "fixtures", "session.jsonl")


def _parse(lines):
    p = turns.TurnParser()
    p.feed_lines(json.dumps(x, ensure_ascii=False) if isinstance(x, dict) else x for x in lines)
    return p.turns


def _user(text, **kw):
    return {"type": "user", "message": {"role": "user", "content": text}, **kw}


def _assistant(*blocks, **kw):
    return {"type": "assistant", "message": {"role": "assistant", "content": list(blocks)}, **kw}


async def test_the_rust_fixture_gives_the_same_prompt_answer_and_tool_states():
    """계약 ①: Rust `lib_tests.rs` 의 기대 — 프롬프트 하나 · `isMeta` 제외 · 상태
    (Bash 실패 · Read/Edit 성공 · 거부 둘 · 거부 문구 «인용»은 성공 · 플랜 승인 · 마지막 Bash 실행 중)."""
    with open(_FIXTURE, encoding="utf-8") as fh:
        got = _parse(fh.read().splitlines())
    assert [t.prompt for t in got] == ["테스트를 돌리고 실패를 고쳐 줘"], [t.prompt for t in got]
    turn = got[0]
    assert turn.answer.startswith("먼저 스위트를 돌려 보겠습니다."), turn.answer
    states = [(t.name, t.state) for t in turn.tools]
    assert states[0] == ("Bash", "failed"), states
    assert ("Read", "ok") in states, states
    assert [s for n, s in states if s == "denied"] == ["denied", "denied"], states
    assert ("Grep", "ok") in states, "거부 문구를 «인용»한 결과는 거부가 아니다"
    assert ("ExitPlanMode", "ok") in states, states
    assert states[-1] == ("Bash", "running"), states
    assert "사람이 친 것이 아니다" not in turn.prompt


async def test_only_what_a_person_typed_starts_a_turn():
    """계약 ②: isMeta · 하네스 안내(caveat · system-reminder) · tool_result 전용 줄."""
    got = _parse([
        _user("<local-command-caveat>The command below…</local-command-caveat>", isMeta=True),
        _user("<system-reminder>안내</system-reminder>"),
        _user("첫 프롬프트"),
        _assistant({"type": "tool_use", "id": "x", "name": "Read", "input": {"file_path": "/a"}}),
        {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "x",
                                                  "content": "본문"}]}},
        _assistant({"type": "text", "text": "다 읽었다"}),
    ])
    assert [t.prompt for t in got] == ["첫 프롬프트"]
    assert got[0].answer == "다 읽었다"
    assert [(t.name, t.summary, t.state) for t in got[0].tools] == [("Read", "/a", "ok")]


async def test_slash_commands_are_command_turns_and_keep_their_output():
    """계약 ③(사용자 결정 Q3): /clear · /compact 는 흐린 «명령 줄» — kind=command.
    실제 기록 모양(2.1.333): 내용 문자열 안의 command-name · command-args 태그."""
    got = _parse([
        _user("<command-name>/clear</command-name>\n            <command-message>clear</command-message>\n"
              "            <command-args></command-args>"),
        _user("<command-name>/model</command-name><command-args>opus</command-args>"),
        _user("<local-command-stdout>Set model to opus</local-command-stdout>"),
        _user("다음 질문"),
    ])
    assert [(t.kind, t.prompt) for t in got] == [
        ("command", "/clear"), ("command", "/model opus"), ("prompt", "다음 질문")]
    assert got[1].answer == "Set model to opus"


async def test_harness_notifications_are_notice_turns():
    """하네스 알림(`<task-notification>`)은 사람이 친 글이 아니지만 Claude 가 답하는 경계다 —
    kind=notice 로 따로 서고, 그 답이 앞 턴에 안 붙는다(실측 2026-12-01: 13건)."""
    got = _parse([
        _user("일을 맡긴다"),
        _assistant({"type": "text", "text": "백그라운드로 돌립니다"}),
        _user("<task-notification>\n<task-id>b1</task-id>\n<status>completed</status>\n"
              "<summary>Background command \"Run tests\" completed (exit code 0)</summary>\n"
              "</task-notification>"),
        _assistant({"type": "text", "text": "끝났습니다"}),
    ])
    assert [(t.kind, t.prompt) for t in got] == [
        ("prompt", "일을 맡긴다"),
        ("notice", 'Background command "Run tests" completed (exit code 0)')]
    assert got[0].answer == "백그라운드로 돌립니다" and got[1].answer == "끝났습니다"


async def test_interrupts_mark_the_turn_and_sidechains_are_left_out():
    """계약 ④."""
    got = _parse([
        _user("길게 해 줘"),
        _assistant({"type": "text", "text": "시작합니다"}),
        {"type": "user", "message": {"content": [{"type": "text",
                                                  "text": "[Request interrupted by user]"}]}},
        _user("서브에이전트에게 간 글", isSidechain=True),
        _assistant({"type": "text", "text": "서브에이전트의 답"}, isSidechain=True),
        _user("다시"),
    ])
    assert [t.prompt for t in got] == ["길게 해 줘", "다시"]
    assert got[0].interrupted and not got[1].interrupted
    assert "서브에이전트" not in got[0].answer


async def test_text_blocks_and_images_make_one_prompt():
    got = _parse([{"type": "user", "message": {"content": [
        {"type": "image", "source": {}}, {"type": "text", "text": "이 그림을 봐"}]}}])
    assert got[0].prompt == "[이미지]\n이 그림을 봐"


async def test_control_characters_never_reach_the_panel():
    got = _parse([_user("앞\x1b[31m빨강\x07"), _assistant({"type": "text", "text": "답\x1b]0;t\x07"})])
    assert "\x1b" not in got[0].prompt and "\x07" not in got[0].prompt
    assert "\x1b" not in got[0].answer


async def test_the_turn_list_is_capped():
    p = turns.TurnParser()
    p.feed_lines(json.dumps(_user(f"p{i}")) for i in range(turns.MAX_TURNS + 25))
    assert len(p.turns) == turns.MAX_TURNS
    assert p.turns[0].prompt == "p25" and p.turns[-1].prompt == f"p{turns.MAX_TURNS + 24}"


async def test_the_file_reader_holds_half_lines_and_restarts_on_truncation():
    """계약 ⑤: 쓰는 중인 반쪽 줄은 보류 · 다음 읽기에 이어 붙는다 · 파일이 줄면 처음부터."""
    fd, path = tempfile.mkstemp(suffix=".jsonl")
    os.close(fd)
    try:
        line1 = json.dumps(_user("하나"), ensure_ascii=False) + "\n"
        line2 = json.dumps(_user("둘"), ensure_ascii=False) + "\n"
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(line1 + line2[:10])
        tf = turns.TurnFile(path)
        assert tf.refresh() and [t.prompt for t in tf.turns] == ["하나"]
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(line2[10:])
        assert tf.refresh() and [t.prompt for t in tf.turns] == ["하나", "둘"]
        assert not tf.refresh()                       # 바뀐 것 없음
        with open(path, "w", encoding="utf-8") as fh:  # 절단(새 세션처럼)
            fh.write(json.dumps(_user("새"), ensure_ascii=False) + "\n")
        assert tf.refresh() and [t.prompt for t in tf.turns] == ["새"]
    finally:
        os.unlink(path)
