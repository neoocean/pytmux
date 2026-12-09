"""프롬프트 «통째 대체» — 자식(Claude Code) 입력칸의 글 전체를 새 글로 바꾸는 한 벌(pytmux-854).

# 무엇을 하나

작성창(esc Ins) 적용이 쓰는 연산이고, 뒤에 올 프롬프트 직접 편집(M2 · pytmux-855 — 기술
검토 `pytmux/claude-prompt-inline-edit-feasibility-2026-12-09` §5.4)이 같은 것을 다시 쓴다. 바이트는 두 클라(정본
`clientcmd._prompt_replace` · GUI `session_view::replace_prompt`)가 **이 모듈 한 벌**에서
나온다 — 상수와 골든 사례는 언어 중립 스펙 `pytmuxlib/spec/prompt_replace.json` 에 있고,
GUI 쪽 `client/crates/proto/src/prompt_replace.rs` 가 같은 규칙을 옮겨 그 사례로 대조된다
(`client/scripts/gen_prompt_replace_fixture.py` 가 스펙만 읽어 픽스처로 옮긴다).

차례:

1. ``Ctrl+E`` — 커서를 (그 논리 줄의) 끝으로 옮긴다.
2. ``Ctrl+U`` × N — 커서 앞을 줄 단위로 지운다. Claude Code 의 ``Ctrl+U`` 는 줄 처음에서
   한 번 더 누르면 **앞 줄바꿈**을 지우므로 한 줄에 최대 두 번이 든다 → N = 2·줄 수 + 1
   (상한 :data:`MAX_KILLS`). 빈 입력칸에서의 남는 ``Ctrl+U`` 는 무동작이다.
3. ``DEL`` × 글자 수 — 백스톱. 종전 방식 그대로라, ``Ctrl+U`` 가 줄바꿈이나 소프트랩
   경계에서 멈추는 판이어도 커서 앞은 반드시 다 지워진다(빈 칸의 남는 백스페이스도 무동작).
4. ``paste`` — 새 글(빈 글이면 생략 · pytmux-712).
5. **재긁기로 확인** — :func:`verdict`. 화면이 기대 글과 같아질 때까지 기다리고, 기한
   (:data:`VERIFY_DEADLINE`)이 지나도 다르면 **한 번 알린다**(되풀이하지 않는다).

# 왜 1 이 있나 (pytmux-854)

종전에는 ``DEL × len(글)`` 뿐이었다. 그것은 **커서가 끝에 있을 때만** 맞다 — 사용자가
←로 커서를 옮겨 둔 채 작성창을 열면 커서 **뒤** 글이 살아남아 새 글 앞에 붙었다.

⚠ 커서가 **앞 줄**(여러 줄 입력의 위쪽)에 있으면 ``Ctrl+E`` 는 그 줄 끝까지만 간다 —
그 아래 줄들은 이 차례로는 안 지워진다. 그 자리는 5 의 확인이 잡아 알린다(아래로 가는
``↓`` 는 마지막 줄에서 히스토리로 새므로 쓰지 않는다). ``Ctrl+C`` 도 쓰지 않는다 — 한 번
더 가면 종료 확인이고, 실행 중이면 인터럽트다.

이 모듈은 표준 라이브러리(json·os) 밖을 import 하지 않는다.
"""

import json as _json
import os as _os

# 값 정본 = 언어 중립 스펙 pytmuxlib/spec/prompt_replace.json (pytmux-779 의 길 — GUI 생성기가
# 정본을 import 하지 않고 그 파일만 읽는다). 정본이 스펙의 cases 를 그대로 내는지는
# tests/test_compose_prompt.py::test_prompt_replace_canon_equals_spec 가 잰다.
with open(_os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "spec",
                        "prompt_replace.json"), encoding="utf-8") as _fp:
    SPEC = _json.load(_fp)

CTRL_E = bytes([SPEC["ctrl_e"]])
CTRL_U = bytes([SPEC["ctrl_u"]])
DEL = bytes([SPEC["del"]])

# Ctrl+U 횟수 = KILLS_PER_LINE·줄 수 + KILLS_EXTRA, 상한 MAX_KILLS(수천 줄에도 바이트가 안 불게).
KILLS_PER_LINE = SPEC["kills_per_line"]
KILLS_EXTRA = SPEC["kills_extra"]
MAX_KILLS = SPEC["max_kills"]

# 확인 기한(초)과 정본의 재긁기 간격(초). GUI 는 펌프마다(약 33ms) 본다.
VERIFY_DEADLINE = SPEC["verify_deadline_ms"] / 1000.0
VERIFY_INTERVAL = SPEC["verify_interval_ms"] / 1000.0

# Claude Code 가 긴 붙여넣기를 접어 보이는 자리표시자 — 이것이 보이면 화면 글로는 못 잰다.
PASTE_PLACEHOLDER = SPEC["paste_placeholder"]

# 줄 끝 비교에서 무시하는 공백(파이썬 `str.isspace` 와 Rust `char::is_whitespace` 가
# 갈리는 자리를 피하려고 집합을 못박는다).
_WS = SPEC["ws"]

OK = "ok"            # 화면 글 == 기대 글
PENDING = "pending"  # 아직 다르다(화면이 덜 따라왔거나 잔여가 있다)
UNKNOWN = "unknown"  # 화면으로는 잴 수 없다(긁기 불가 · 자리표시자)


def kill_count(old):
    """``Ctrl+U`` 를 몇 번 보낼까 — 2·줄 수 + 1, 상한 :data:`MAX_KILLS`."""
    lines = old.count("\n") + 1
    return min(KILLS_PER_LINE * lines + KILLS_EXTRA, MAX_KILLS)


def clear_bytes(old):
    """입력칸에 ``old`` 가 들어 있을 때 그것을 통째로 비우는 바이트. 빈 글이면 ``b""``."""
    if not old:
        return b""
    return CTRL_E + CTRL_U * kill_count(old) + DEL * len(old)


def normalize(text):
    """비교용 — 줄 끝 공백과 앞뒤 빈 줄을 지운다(긁기 파서가 줄 끝 공백을 보존하지 않는다)."""
    lines = text.replace("\r\n", "\n").split("\n")
    return "\n".join(ln.rstrip(_WS) for ln in lines).strip("\n" + _WS)


def verdict(expected, scraped):
    """재긁기 한 번의 판정 — :data:`OK` · :data:`PENDING` · :data:`UNKNOWN`.

    ``scraped`` 가 ``None`` 이면(Claude 패널이 아니게 됐다 · 입력칸을 못 찾았다) 잴 수
    없다. 긴 붙여넣기는 Claude 가 자리표시자로 접어 보이므로 그것도 잴 수 없다."""
    if scraped is None:
        return UNKNOWN
    if PASTE_PLACEHOLDER in scraped and PASTE_PLACEHOLDER not in expected:
        return UNKNOWN
    if normalize(scraped) == normalize(expected):
        return OK
    return PENDING
