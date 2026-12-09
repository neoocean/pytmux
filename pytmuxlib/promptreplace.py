"""프롬프트 «통째 대체» — 자식(Claude Code) 입력칸의 글 전체를 새 글로 바꾸는 한 벌(pytmux-854).

# 무엇을 하나

작성창(esc Ins) 적용이 쓰는 연산이고, 뒤에 올 프롬프트 직접 편집(M2 · pytmux-855 — 기술
검토 `pytmux/claude-prompt-inline-edit-feasibility-2026-12-09` §5.4)이 같은 것을 다시 쓴다. 바이트는 두 클라(정본
`clientcmd._prompt_replace` · GUI `session_view::replace_prompt`)가 **이 모듈 한 벌**에서
나온다 — 상수와 골든 사례는 언어 중립 스펙 `pytmuxlib/spec/prompt_replace.json` 에 있고,
GUI 쪽 `client/crates/proto/src/prompt_replace.rs` 가 같은 규칙을 옮겨 그 사례로 대조된다
(`client/scripts/gen_prompt_replace_fixture.py` 가 스펙만 읽어 픽스처로 옮긴다).

차례:

1. ``End`` × M — 커서를 **버퍼 끝**으로 옮긴다. 실측(`pytmux/claude-prompt-edit-keys-measurement-2026-12-09`
   §2 · Claude Code v2.1.337 · 두 렌더러)으로 Claude 의 ``End`` 는 「줄 끝 — **이미 줄 끝이면
   아랫줄 끝**」이고 버퍼 끝에서는 무동작이다. 그러니 어느 자리에서 시작해도 **논리 줄 수**
   번이면 버퍼 끝에 닿는다 → M = 줄 수 + :data:`ENDS_EXTRA`(상한 :data:`MAX_ENDS`).
2. ``Ctrl+U`` × N — 버퍼 끝에서 거꾸로 지운다. 실측으로 ``Ctrl+U`` 는 한 번에 **반 줄씩**
   간다(줄 내용 → 앞 줄바꿈 → 윗줄 내용 → …) — N 줄이면 **2N−1 번**이 든다. 여유 2 를 얹어
   N = 2·줄 수 + 1(상한 :data:`MAX_KILLS`). 빈 입력칸에서의 남는 ``Ctrl+U`` 는 무동작이다.
3. ``DEL`` × 글자 수 — 백스톱. 커서가 버퍼 끝에만 있으면 이것만으로도 다 지워진다(종전
   방식 그대로 · 빈 칸의 남는 백스페이스도 무동작) — ``Ctrl+U`` 는 빠르게 하는 것일 뿐이다.
4. ``paste`` — 새 글(빈 글이면 생략 · pytmux-712).
5. **재긁기로 확인** — :func:`verdict`. 화면이 기대 글과 같아질 때까지 기다리고, 기한
   (:data:`VERIFY_DEADLINE`)이 지나도 다르면 **한 번 알린다**(되풀이하지 않는다).

# 왜 1 이 ``End`` 반복인가 (pytmux-854)

종전에는 ``DEL × len(글)`` 뿐이었고(커서가 끝일 때만 맞다), 첫 고침(p4 88769)은 그 앞에
``Ctrl+E`` 한 번을 두었다. 실측으로 ``Ctrl+E`` 는 **현재 논리 줄 끝**까지만 가고 반복해도
그 줄에 머문다 — 여러 줄 입력의 위쪽 줄에 커서가 있으면 아래 줄이 남았다. ``Ctrl+U`` 반복도
커서 **앞**만 지우므로 버퍼 끝이 아닌 데서 시작하면 커서 뒤 글이 남는다(실측 §2.1).

다른 길을 안 쓴 이유:

- ``→``/``↓`` 반복 — fullscreen Claude 는 방향키 묶음을 **마우스 휠로 의심**한다(실측 §4:
  ``↑`` 15개에 휠 안내가 떴다). ``↓`` 는 마지막 줄에서 히스토리로 샐 수도 있다.
- ``Ctrl+End`` — Claude 입력칸에서 무반응(실측 §1).
- ``Ctrl+G``(외부 편집기) — 정확하지만 빈 화면 한 번이 끼고 ``$VISUAL`` 설정이 든다(pytmux-857).
- ``Ctrl+C`` — 한 번 더 가면 종료 확인이고, 실행 중이면 인터럽트다.

⚠ 못 잰 것: 소프트랩(한 논리 줄이 화면 여러 행)에서 ``End`` 가 «논리 줄» 단위인지 «화면 행»
단위인지 — 화면 행 단위라면 M 이 모자랄 수 있다. 그 자리는 5 의 확인이 잡아 알린다.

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

END = bytes(SPEC["end"])
CTRL_U = bytes([SPEC["ctrl_u"]])
DEL = bytes([SPEC["del"]])

# End 횟수 = 줄 수 + ENDS_EXTRA, 상한 MAX_ENDS.
ENDS_EXTRA = SPEC["ends_extra"]
MAX_ENDS = SPEC["max_ends"]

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

# ── 정확 채널(pytmux-857) ── 작성창 인계·적용이 Claude 의 Ctrl+G 외부 편집기에 심은 도우미로
# 정확한 버퍼를 읽고 통째로 바꾼다(서버 `claude/exactedit.py` · 클라 `clientcmd.open_compose`).
# 와이어 글자와 클라 보호 기한은 스펙 `exact` 칸 한 벌이다(GUI 는 픽스처로 대조한다).
_EXACT = SPEC["exact"]
EXACT_ACTION = _EXACT["action"]        # 클라 → 서버 action
EXACT_MSG = _EXACT["msg"]              # 서버 → 클라 회신 `t`
EXACT_OPS = tuple(_EXACT["ops"])       # ("read", "write")
EXACT_OK = _EXACT["ok"]
EXACT_CHANGED = _EXACT["changed"]      # 쓰기 직전 버퍼가 기대와 달라 안 덮었다 → 멈추고 알린다
EXACT_REASONS = tuple(_EXACT["reasons"])
EXACT_GUARD = _EXACT["guard_ms"] / 1000.0

OK = "ok"            # 화면 글 == 기대 글
PENDING = "pending"  # 아직 다르다(화면이 덜 따라왔거나 잔여가 있다)
UNKNOWN = "unknown"  # 화면으로는 잴 수 없다(긁기 불가 · 자리표시자)


def line_count(old):
    """논리 줄 수 — 줄바꿈 수 + 1."""
    return old.count("\n") + 1


def end_count(old):
    """``End`` 를 몇 번 보낼까 — 줄 수 + :data:`ENDS_EXTRA`, 상한 :data:`MAX_ENDS`.

    Claude 의 ``End`` 는 줄 끝에서 한 번 더 누르면 아랫줄 끝으로 가므로(실측) 어느 자리에서
    시작해도 줄 수 번이면 버퍼 끝이다. 버퍼 끝의 남는 ``End`` 는 무동작이다."""
    return min(line_count(old) + ENDS_EXTRA, MAX_ENDS)


def kill_count(old):
    """``Ctrl+U`` 를 몇 번 보낼까 — 2·줄 수 + 1(실측 필요량 2N−1 + 여유 2), 상한 :data:`MAX_KILLS`."""
    return min(KILLS_PER_LINE * line_count(old) + KILLS_EXTRA, MAX_KILLS)


def clear_bytes(old):
    """입력칸에 ``old`` 가 들어 있을 때 그것을 통째로 비우는 바이트. 빈 글이면 ``b""``.

    ``End``×(줄 수+여유) · ``Ctrl+U``×(2·줄 수+1) · ``DEL``×글자 수 — 커서가 어느 줄 어느
    자리에 있어도(실측한 Claude 키 뜻 기준) 입력칸이 빈다."""
    if not old:
        return b""
    return END * end_count(old) + CTRL_U * kill_count(old) + DEL * len(old)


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
