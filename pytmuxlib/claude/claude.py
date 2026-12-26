"""Claude Code 연동 — 화면 텍스트 휴리스틱(상태/사용량/리밋 파서).

이 모듈은 Claude Code 특화 로직을 코어(멀티플렉서)와 분리해 모은다(docs/internal/HANDOFF.md
§11). 여기 있는 함수들은 **순수 함수**(패널 화면 텍스트 → 상태/사용량/지연)라
서버/클라이언트 어디서도 부담 없이 부를 수 있다. Claude Code 버전이 표시 문구를
바꾸면 가장 먼저 손볼 곳이다(정규식 보강). protocol.py 는 하위호환을 위해 이
세 함수를 re-export 한다.
"""
from __future__ import annotations

import datetime as _dt
import os
import re
from typing import NamedTuple, Optional


# ---- 토큰 리밋 자동 재개: 리밋 해제 시각 파서 ----
_RESET_RE12 = re.compile(r'(\d{1,2})(?::(\d{2}))?\s*([ap]m)', re.I)
_RESET_RE24 = re.compile(r'\b([01]?\d|2[0-3]):([0-5]\d)\b')

# 처리중(busy) 스피너: 현행 Claude Code 는 footer 에 "esc to interrupt" 대신
# "<글리프> <동명사>… (12s · ↑ 1.9k tokens · still thinking)" 형식의 애니메이션
# 줄을 그린다. 동명사(Crunching/Flowing/Baking/…)·글리프(✽✢✳✶✷✻ + 폰트에 따라
# `*`/`·`로 렌더되기도 함)는 매 프레임 바뀌므로 안정적인 시그널만 잡는다.
# 시간 숫자+s 를 요구해 "… +38 lines (ctrl+o)" 같은 도구 출력 오탐을 피한다.
# idle footer("shift+tab to cycle")가 busy 중에도 같이 보이므로 — busy 시그널은
# claude_state 에서 busy 를 먼저 판정한다.
# §3.4: `↑/↓ N tokens` 단독은 busy 신호에서 **제외** — 응답이 끝난 transcript 에
# 토큰 델타 잔재("↓ 1.9k tokens")가 남아 idle 화면을 busy 로 오인했었다(완료알림·
# auto-doc 지연). busy 는 스피너에 앵커된 신호("… (Ns"·글리프+동명사…·still
# thinking)만 보고, 토큰 화살표는 토큰 누계(claude_usage/_TOK_RE) 전용으로 둔다.
_BUSY_SPINNER_RE = re.compile(
    r"…\s*\((?:\d+\s*m\s*)?\d+\s*s"      # "… (20s" / "… (2m 17s"
    r"|[✽✢✳✶✷✻*·]\s+\w+…"                # 스피너 글리프 + "동명사…"(시간 표시 전)
    r"|still\s+thinking"                  # 명시적 진행 표기
)


# ---- §3.2: 사용량 리밋(차단) 정밀 판정 ----
# 예전엔 `"limit" in low AND any(reset/again/…)` 로 화면 아무 곳의 두 키워드 공존만
# 봐서 오탐이 많았다: ① 사용률 경고("used 93% of your session limit · resets …", 차단
# 아님)를 차단으로 오인 ② 사용자가 입력창에 친 'rate limit'·산문 ③ Claude 가 **우리
# 소스/diff**(테스트 코드에 "usage limit reached" 리터럴이 있음 — 실측 캡처로 확인)를
# 띄우면 그 텍스트가 차단으로 오판. 정밀화: **사용자 입력(>)·소스/diff 줄을 제외한**
# Claude 출력에서, **차단 동사**(reached/exceeded/hit · "limit will reset")를 동반한
# 연속 구(phrase)만 차단으로 본다. "used N% … limit"(사용률 경고)는 차단 동사가 없어
# 자연히 빠진다.
_USER_LINE_RE = re.compile(r"^\s*(?:[│|]\s*)?>")          # 사용자 입력/제출 턴
_CODE_LINE_RE = re.compile(r"^\s*(?:\d+\s*[-+|]|[-+]\s)")  # 행번호+diff·diff 접두
# 슬래시 명령 메뉴/도움말 행("  /usage-credits   Configure … when you hit a limit").
# Claude Code 가 `/` 입력 시 띄우는 명령 목록의 도움말 텍스트가 'hit a limit' 같은
# 차단-동사 구를 품어 idle 화면을 차단(limit)으로 오인시키는 실측 오탐 사례(#9 F1,
# 캡처 corpus 의 limit 오판 4/4 가 이 줄). 줄 첫 토큰이 `/명령` 인 행은 UI 크롬이므로
# 리밋/에러 판정 본문에서 제외(차단 배너·전송 에러는 절대 `/` 로 시작하지 않는다).
_SLASH_MENU_RE = re.compile(r"^\s*(?:[│|]\s*)?/[\w-]+(?:\s|$)")
_LIMIT_BLOCKED_RE = re.compile(
    r"\blimit\s+(?:has\s+been\s+)?(?:reached|exceeded)\b"        # "usage limit reached"
    r"|\b(?:reached|hit|exceeded)\s+(?:your|the|a|my)?\s*"
    r"(?:[\w%]+\s+){0,3}limit\b"                                 # "reached your usage limit"
    r"|\blimit\s+will\s+reset\b",                               # "your limit will reset at 5pm"
    re.I)


def _claude_body(text: str) -> str:
    """사용자 입력(>)·소스/diff 줄·슬래시 메뉴 행을 제외한 Claude **출력**만 한
    문자열로(리밋/리셋 판정용). 리밋 배너·전송 에러는 항상 Claude 출력에 뜨고 사용자
    입력·코드 표시·슬래시 명령 도움말엔 안 뜨므로, 그 영역을 떼어 오탐(사용자 타이핑·
    소스 리터럴·`/usage-credits` 도움말 'hit a limit')을 막는다."""
    keep = [ln for ln in (text or "").splitlines()
            if not _USER_LINE_RE.match(ln) and not _CODE_LINE_RE.match(ln)
            and not _SLASH_MENU_RE.match(ln)]
    return "\n".join(keep)


def claude_limit(text: str) -> bool:
    """화면이 **사용량 리밋으로 차단된** 상태면 True(정밀). 사용자 입력·소스/diff 줄을
    제외한 Claude 출력에서 차단 배너 문구(reached/exceeded/hit · "limit will reset")만
    본다 — 사용률 경고("used N% of your limit")·산문 속 'rate limit' 언급·소스 표시를
    리밋으로 오판하지 않는다. claude_state 가 쓰는 단일 신호."""
    # 컨텍스트 하드스톱("Context limit reached · /compact or /clear to continue")은
    # 'limit reached' 로 _LIMIT_BLOCKED_RE 에 걸리지만 사용량/rate 리밋이 아니라
    # *대화 컨텍스트* 가 꽉 찬 별도 신호다(#9 F2). claude_context_hardstop 이 즉시
    # /compact 로 처리하므로, 여기서 단락해 usage-limit 으로 오인(=오지 않을 reset
    # 시각을 기다리는 autoresume 무장)하지 않는다.
    if claude_context_hardstop(text):
        return False
    return bool(_LIMIT_BLOCKED_RE.search(_claude_body(text)))


# Claude Code idle footer/입력 힌트 앵커 — claude_state 가 "idle"(입력 대기)로
# 인정하는 신호 모음. footer 문구는 버전마다 바뀐다(실측 변천: "(shift+tab to
# cycle)" 접미 제거 → "auto mode on · 2 shells · ↵ for agents · ↓ to manage",
# "accept edits on" → "accept edits is on" 등). 그래서 접미·구두점에 휘둘리는 정확
# 문구 대신 **변동 적은 핵심 어구**로 잡아 footer 가 바뀌어도 살아남게 한다:
#   · 권한모드 이름(공식 4모드 auto/plan mode·accept edits·bypass): on/is on/toggled
#     등 **접미 무관** 부분일치 — footer 가 어떻게 조립되든 모드 이름은 그대로다.
#   · 입력 힌트("for shortcuts/help", "shift+tab"): 모드 표시 없는 입력 박스도 idle.
# 새 footer 변형이 나오면 **여기 한 줄만** 추가하면 되고 claude_state 로직은 불변이다
# (요청: 추후 유사 변화에 최소 변경 대응). 프롬프트 프리픽스 ⏵⏵(전 모드 공통)는
# 원문 대소문자를 보존하므로 claude_state 에서 따로 본다.
_IDLE_ANCHORS = (
    "auto mode", "plan mode", "accept edits", "bypass permissions",
    "shift+tab", "for shortcuts", "for help",
)


def claude_busy_signal(text: str, low: str) -> bool:
    """현재 작업 스피너 또는 구버전 중단 안내가 있나."""
    return bool(_BUSY_SPINNER_RE.search(text)
                or "esc to interrupt" in low or "interrupt)" in low)


def claude_state(text: str):
    """패널의 최근 화면 텍스트로 Claude Code CLI 상태를 추정한다.

    반환: "limit"(사용량 리밋으로 멈춤) / "busy"(프롬프트 처리중) /
    "idle"(입력 대기) / None(Claude Code 아님). 화면 특징 문자열로 휴리스틱 판별.

    현행 Claude Code(2026 기준)는 busy 시 작업 스피너("✽ Crunching… (38s …)"),
    idle 시 권한 모드 footer("⏵⏵ auto mode on (shift+tab to cycle)")를 그린다.
    모드 footer 는 busy 중에도 같이 보이므로 반드시 busy 를 먼저 판정한다.
    """
    low = text.lower()
    # 사용량 리밋(차단) — 정밀 판정(§3.2). 자동재개 파서와 동일 신호(claude_limit).
    if claude_limit(text):
        return "limit"
    # 처리중: 현행 작업 스피너 또는 레거시 "esc to interrupt"
    if claude_busy_signal(text, low):
        return "busy"
    # 입력 대기: 권한 모드 footer(_IDLE_ANCHORS) 또는 프롬프트 프리픽스 ⏵⏵.
    # footer 문구는 버전마다 바뀌므로(예전 사례: "(shift+tab to cycle)" 접미 제거로
    # idle 화면이 None 처리돼 '포맷 미인식 — 추적 중단'이 정상 세션에 오발화, 사용자
    # 보고 2026-06-22; 후속: "accept edits on"→"accept edits is on") 접미·구두점에
    # 둔감한 모드 이름·힌트 앵커(_IDLE_ANCHORS)로 잡는다. ⏵⏵(U+23F5×2 — auto/plan/
    # accept/bypass 전 모드 공통, 신·구 포맷 불변)는 대소문자 보존이라 따로 본다.
    if "⏵⏵" in text or any(a in low for a in _IDLE_ANCHORS):
        return "idle"
    return None


# esc 로 끊은 턴에 Claude Code 가 찍는 표식(pytmux-714 · promptblocks `_INTERRUPTED` 와 같은 문구).
_INTERRUPT_MARK_RE = re.compile(r"\bInterrupted(?:\s+·|\s+by user\b)")


def claude_interrupted(text: str) -> bool:
    """마지막 턴이 esc 로 **중단된 채**인가(pytmux-714) — 탭에 「멈춤」을 보이는 근거.

    중단 뒤 화면은 입력 박스와 모드 footer 가 다시 보여 `claude_state` 로는 idle 이라
    「끝났다」와 구별이 안 된다. 그래서 마지막 중단 표식 줄(`Interrupted · What should
    Claude do instead?` / `Interrupted by user`) **뒤에 제출된 프롬프트 에코가 없을 때만**
    참이다 — 새 프롬프트를 보내면 그 에코가 표식 아래에 찍혀 저절로 풀린다. 입력 박스 줄은
    `is_prompt_mark_line` 이 윗줄 구획선으로 걸러 제출로 세지 않는다."""
    lines = text.splitlines()
    last = None
    for i, line in enumerate(lines):
        if _INTERRUPT_MARK_RE.search(line):
            last = i
    if last is None:
        return False
    for j in range(last + 1, len(lines)):
        if is_prompt_mark_line(lines[j].rstrip(), lines[j - 1].rstrip()):
            return False
    return True


def claude_context_hardstop(text: str) -> bool:
    """**컨텍스트 윈도우 하드스톱** 화면인지 — 컨텍스트가 가득 차 Claude Code 가
    더 진행하지 못하고 "Context limit reached · /compact or /clear to continue"
    류 안내로 멈춘 상태. 이때는 /compact(또는 /clear)만이 진행을 잇는 유일한 수단.

    claude_state 의 "limit"(=사용량/rate 리밋, reset·resume 대기)과 **다른 신호**다:
    이건 사용량이 아니라 *대화 컨텍스트*가 꽉 찬 것이고, 시간이 지난다고 풀리지
    않으며 사용자(또는 자동화)가 즉시 /compact·/clear 해야만 풀린다. 그래서 별도
    파서로 둬 서버가 즉시(idle 지연 없이) 자동 /compact 를 주입할 수 있게 한다.

    오탐 방지: 화면에 `/compact` 또는 `/clear` 리터럴이 실제로 떠 있을 때만 True
    (하드스톱 안내는 항상 "· /compact or /clear to continue" 를 동반한다). 셸 출력에
    우연히 'context limit' 문구만 있어도 슬래시 명령 없이는 발화하지 않는다."""
    low = text.lower()
    if "/compact" not in low and "/clear" not in low:
        return False
    return ("context limit reached" in low
            or ("context" in low and "limit" in low and "to continue" in low))


# (전송 에러·자가 재시도 판정 `claude_api_error`·`claude_self_retry` 는 그 소비자인 자동
#  재시도와 함께 pytmux-882(토큰 은퇴 B3)에서 걷었다.)


# **사용량(used)%를 직접** 캡처하는 패턴 — Claude Code 신형 푸터 "98% context used"
# (숫자가 클수록 컨텍스트가 꽉 참 = 잔량 계열과 의미가 반대). 아래 잔량 패턴보다
# **먼저** 본다: "98% context used" 는 잔량 패턴 `(\d)%\s*context` 로도 걸리는데, 그럼
# 98 을 잔량으로 오해해 100-98=2% 로 뒤집혀 표시된다(원격 탭 Claude 가 98% 인데 pytmux
# 상태줄엔 ctx 2% 로 뜨던 실 버그). "used" 를 명시적으로 앵커해 사용%로 바로 채택한다.
_CTX_USED_RES = [
    re.compile(r"(\d{1,3})\s*%\s*context\s+used", re.I),
]
# **잔량(headroom)%**를 캡처하는 패턴 — 작을수록 컨텍스트가 꽉 참. (신형 "context used"
# 와 충돌하지 않도록 bare "N% context" 는 여기서 빼고 remaining/auto-compact 만 남긴다.)
_CTX_PCT_RES = [
    re.compile(r"context\s+(?:low|left|remaining)[^0-9%]*?(\d{1,3})\s*%", re.I),
    re.compile(r"(\d{1,3})\s*%\s*(?:remaining|"
               r"until\s+auto[- ]?compact)", re.I),
    re.compile(r"auto[- ]?compact[^0-9%]*?(\d{1,3})\s*%", re.I),
]
# 확장 컨텍스트 모델 배지: "claude-opus-4-8 (1M context)" / "1M context window" 등.
# 컨텍스트 잔량%·토큰과 별개로 "이 패널은 1M(또는 200k) 컨텍스트 모델"임을 알린다.
# 주의(ReDoS): 선행 `\(?\s*` 를 두면 거대 공백 화면(와이드·대부분 빈 줄)에서 `\s*` 가
# 매 위치마다 백트래킹해 O(n²)로 폭주한다(200x50 빈화면서 ~420ms 관측). 매칭은 항상
# 숫자에서 시작하게 두어(`\d+` 가 공백 위치에서 즉시 실패) 선형 스캔이 되게 한다.
# "(1M context)" 의 여는 괄호는 search 가 알아서 건너뛰므로 굳이 패턴에 안 넣는다.
# 추가(§5.9, 2026-06-13): 숫자 런 자체는 위 '공백서 즉시 실패' 가 안 통한다 — 거대
# 숫자열("9"×4만)에선 `\d+`/`[\d.,]*` 가 끝까지 먹고 뒤 리터럴(context/tokens) 실패 시
# 한 자씩 백트래킹하며 시작점마다 반복해 O(n²)로 폭주한다(_CTX_BADGE_RE 적대입력 ~22초
# 실측). 실제 배지/토큰 수치는 길어야 십수 자리이므로 런 길이를 **상한**으로 묶어
# (`{1,9}`/`{0,19}`) 선형으로 만든다(실 매칭 보존 — 1M·200k·"1,234,567 tokens" 등).
_CTX_BADGE_RE = re.compile(r"(\d{1,9}\s*[kKmM])\s*context\b", re.I)
_TOK_RE = re.compile(r"([\d][\d.,]{0,19}\s?[kKmM]?)\s*tokens?\b", re.I)


def claude_usage(text: str):
    """Claude Code 화면 텍스트에서 컨텍스트 사용률/토큰 수를 best-effort 추출.

    Claude Code 가 항상 고정 위치에 토큰/컨텍스트를 출력하진 않으므로 휴리스틱이다.
    'ctx NN%' 또는 'NNk tok' 같은 짧은 문자열을 반환(못 찾으면 None).

    우선순위: ① 컨텍스트 잔량%(가장 의미있음) → ② 화살표 없는 토큰 누계.
    확장 컨텍스트 모델 배지(예: "1M")가 보이면 뒤에 덧붙인다.

    **스트리밍 델타 제외**: busy footer 의 "↑/↓ N tokens" 는 한 프레임 분의 송수신
    델타라 누적 컨텍스트가 아니므로 사용량으로 보고하지 않는다(이건 busy 신호로만
    쓰임 — _BUSY_SPINNER_RE). 화살표가 바로 앞에 붙은 토큰 언급은 건너뛴다.
    """
    badge = None
    mb = _CTX_BADGE_RE.search(text)
    if mb:
        badge = mb.group(1).replace(" ", "").upper()   # "1m" → "1M"

    def _join(s):
        return f"{s} {badge}" if badge else s

    for rx in _CTX_USED_RES:
        m = rx.search(text)
        if m:
            # _CTX_USED_RES 는 **사용량%**를 그대로 캡처한다("98% context used" → 98).
            # 잔량 패턴과 달리 뒤집지 않는다 — Claude Code 표시와 동일한 방향.
            used = max(0, min(100, int(m.group(1))))
            return f"ctx:{used}%/{badge}" if badge else f"ctx:{used}%"
    for rx in _CTX_PCT_RES:
        m = rx.search(text)
        if m:
            # _CTX_PCT_RES 는 **잔량(headroom)%**를 캡처한다(작을수록 컨텍스트가 꽉 참).
            # 표시는 **사용량%**로 뒤집어 보인다(2026-06-16 요청: 잔여 7% → 사용 93%) —
            # /usage 의 'N% used'·5h 사용률과 같은 '사용량' 방향으로 통일. 자동화용
            # claude_context_pct 는 잔량 의미를 그대로 유지한다(임계 비교가 잔량 기준).
            used = max(0, min(100, 100 - int(m.group(1))))
            # M18-A: 사용%+윈도우를 'ctx:N%/1M' 콤팩트 포맷(공백 없이, 사용자 요청).
            return f"ctx:{used}%/{badge}" if badge else f"ctx:{used}%"
    for m in _TOK_RE.finditer(text):
        # 화살표 델타(↑/↓ … tokens)와 겹치면 건너뜀
        prefix = text[max(0, m.start() - 4):m.start()]
        if "↑" in prefix or "↓" in prefix:
            continue
        g = m.group(1).replace(" ", "")
        # 단위(k/M/B) 없는 작은 수("1 token" 등)는 컨텍스트 지표가 아니라 대화/도구
        # 출력에 섞인 노이즈다 — 상태줄에 "1 tok" 같은 오표시가 떴다(요청). 컨텍스트
        # 토큰 수는 항상 천 단위 이상(k/M)이므로 단위가 붙은 값만 채택한다.
        if g[-1:].lower() not in ("k", "m", "b"):
            continue
        return _join(f"{g} tok")
    # 토큰/잔량은 못 찾았지만 확장 컨텍스트 모델 배지만 보일 때
    if badge:
        return f"{badge} ctx"
    return None


# busy footer 의 화살표 토큰: "↑ 0.4k tokens" / "↓ 1.9k tokens" / "↑ 419 tokens". 화살표가
# 앞에 붙은 것만(지금 응답의 송수신 진행 수) 잡는다 — "used 45k tokens" 같은 누계 언급
# (`claude_usage` 의 몫)과 구분한다. 길이 상한은 _TOK_RE 와 같은 ReDoS 규율이다.
_ARROW_TOK_RE = re.compile(r"[↑↓]\s*(\d[\d.,]{0,19})\s*([kKmM]?)\s*tokens?", re.I)


def claude_running_tokens(text: str):
    """busy footer 의 `↑/↓ N tokens` 를 더한 **지금 응답 한 건의 진행 수**(int) — 없으면 None.

    응답이 바뀌면 작은 값에서 다시 오르므로, 서버는 이 값이 크게 줄어드는 순간을 «다음 응답
    시작» 경계로만 쓴다(`servermixin._scan_response_swap`). ⛔ 세거나 쌓는 데 쓰지 않는다 —
    토큰 회계는 pytmux-885(토큰 은퇴 B6)에서 걷었다(종전 자리 `tokens.parse_running_tokens`)."""
    total = 0
    found = False
    for m in _ARROW_TOK_RE.finditer(text or ""):
        try:
            v = float(m.group(1).replace(",", ""))
        except ValueError:
            continue
        mul = {"k": 1_000, "m": 1_000_000}.get(m.group(2).lower(), 1)
        total += int(round(v * mul))
        found = True
    return total if found else None


# (M19 `/usage` 패널 파서 `parse_usage` 와 footer 인라인 한도 파서 `parse_inline_limit` 는
#  pytmux-880 에서 걷었다 — 한도 % 의 출처는 OAuth 사용량 API 하나다(usageapi). 한도 **상태**
#  판정 `claude_limit` 은 그 둘을 부르지 않는다.)


# ---- §3.7: Claude 포맷 미인식 가시화(silent failure) ----
def fmt_unknown_update(prev_first, recognized, fg_claude, now, unknown_after):
    """Claude 가 **실행 중인데**(포그라운드 명령에 'claude') 화면 파서가 상태를 못
    읽는 상태가 지속되는지 판정하는 순수 상태전이. 반환 `(first_mono, unknown_bool)`.

    토큰 추적·자동화는 모두 `claude_state`/`claude_usage` 등 현행 화면 포맷 가정에
    강결합돼 있어(§3.7), Claude Code 가 표시 문구를 바꾸면 상태머신이 **조용히 멈춘다**.
    이를 가시화하려면 파서와 **무관한** ground-truth 가 필요한데, 그것이 포그라운드
    프로세스의 명령행에 'claude' 가 있는지(fg_claude)다.

    규약:
      · recognized=True(파서가 상태 인식) 또는 fg_claude=False(Claude 아님)
        → 의심 해제(None, False).
      · recognized=False + fg_claude=True → 의심 누적: 처음 본 시각(first)을 기록하고,
        now-first 가 unknown_after 이상 지속되면 unknown=True.
    호출부(서버)는 fg 검사(ps)가 비싸므로 이 함수를 **throttle 간격**으로만 부른다."""
    if recognized or not fg_claude:
        return None, False
    first = prev_first if prev_first is not None else now
    return first, (now - first >= unknown_after)


# M14c: 모델 배지 파서. 실 캡처 'Opus 4.8 (1M context)' · 'claude-opus-4-8' 둘 다 잡는다.
# 계열 뒤 버전은 점(4.8) 또는 하이픈(4-8) 표기 모두 허용하고 점으로 정규화한다.
# 4-B: 모델 패밀리 화이트리스트를 외부화한다 — 신규 패밀리(Anthropic 이 새 계열을
# 내면)를 **코드 수정 없이** 환경변수 PYTMUX_CLAUDE_MODEL_FAMILIES(쉼표구분)로 보탤
# 수 있다. Fable 은 현행 계열(Fable 5 = claude-fable-5)이라 기본 화이트리스트에
# 포함한다(요청 2026-06-21 — 토큰 모델별 색 분해가 Fable 도 기본 인식하도록).
_DEFAULT_MODEL_FAMILIES = ("Opus", "Sonnet", "Haiku", "Fable")


def _model_families():
    fams = list(_DEFAULT_MODEL_FAMILIES)
    extra = (os.environ.get("PYTMUX_CLAUDE_MODEL_FAMILIES") or "").strip()
    if extra:
        fams += [f.strip() for f in extra.split(",") if f.strip()]
    return fams


def _build_model_re():
    # 버전 토큰은 실 모델 버전 꼴('4.8'·'4-6'·'5'·'4.10')만 받는다 — 각 숫자 성분은
    # 1~2자리, 점/하이픈으로 이음. **임의 길이 숫자(`[0-9]+`)를 받던 것**이 스크롤백/
    # 대화에 섞인 무관한 수를 버전으로 오인하던 원인('Sonnet 255' → 'sonnet-255',
    # 'claude-sonnet-4-5-20250929' → 'sonnet-4.5.20250929' 같은 오표기, 2026-06-22).
    # 끝의 `(?![0-9])` 는 3자리+(255)나 날짜접미(20250929)가 앞부분만 잘려 'sonnet-2'
    # 식으로 매치되지 않도록, 버전을 통째로 포기(→ 계열만 또는 None)하게 한다.
    alt = "|".join(re.escape(f) for f in _model_families())
    return re.compile(
        r"\b(" + alt + r")\b[\s-]*([0-9]{1,2}(?:[.\-][0-9]{1,2})*)?(?![0-9])",
        re.I)


_MODEL_RE = _build_model_re()

# /usage 한도 카테고리 라벨('Current week (Sonnet only)', '(Opus only)' 등)은
# 활성 모델이 **아니다** — 계열명(+버전) 바로 뒤가 'only'면 사용량 분류로 보고 모델
# 매치에서 제외한다(2026-06-22, 오귀속 방지). '(all models)'는 계열명이 없어 애초에
# 안 잡힌다. `_MODEL_RE` 의 `[\s-]*` 가 버전 없는 경우 사이 공백을 이미 먹으므로
# 선행 공백은 0개일 수도 있다 → `\s{0,4}`(상한 — `\s*` 는 §5.9 ReDoS 가드 위반).
_MODEL_CATEGORY_AFTER_RE = re.compile(r"\s{0,4}only\b", re.I)


def claude_model(text):
    """Claude Code 화면 배지에서 모델 계열(+버전)을 best-effort 추출.

    'Opus 4.8 (1M context)' → 'opus-4.8', 'claude-sonnet-4-6' → 'sonnet-4.6',
    계열만 보이면 'opus'. 못 찾으면 None. 모델 과선택 힌트(T3/S4)·표시용 — 현행
    Claude UI 포맷 의존(§5.7)이라 실 골든 픽스처(badge_1m.txt)로 회귀 고정한다.

    배지는 Claude Code UI 하단에 있다(fixture 참고). 대화 내용에 모델명이 언급되면
    첫 번째 매치가 대화 텍스트를 잡을 수 있으므로 **마지막** 매치를 배지로 본다.

    단, /usage 패널의 한도 카테고리('… (Sonnet only)')는 활성 모델이 아니므로
    제외한다 — 사용자가 /usage 를 열고 있을 때 모델이 'sonnet'으로 오귀속되던 것을
    막는다(2026-06-22). 카테고리뿐이면(다른 배지 없음) None(→ 프로브 폴백으로 위임)."""
    matches = [m for m in _MODEL_RE.finditer(text)
               if not _MODEL_CATEGORY_AFTER_RE.match(text, m.end())]
    if not matches:
        return None
    m = matches[-1]
    fam = m.group(1).lower()
    ver = m.group(2)
    return f"{fam}-{ver.replace('-', '.')}" if ver else fam


# 실 Claude Code 푸터 배지의 서명: 모델명 **직후**에 '(… context)' 또는 '/model' 힌트가
# 붙는다(fixture badge_1m.txt: 'Opus 4.8 (1M context) · /model to change'). 이 서명 뒤
# 24자 이내 상한(§5.9 ReDoS: 무제한 `[\s\S]*` 금지)으로 배지를 식별한다. context 뒤의
# 닫는 괄호 `)` 를 요구해 'large context window' 같은 본문 언급은 배제한다.
_MODEL_BADGE_ANCHOR_RE = re.compile(r"[\s\S]{0,24}?(?:context\)|/model)", re.I)

# 화면이 **현재 모델**을 밝히는 자리는 푸터 배지만이 아니다(실캡처 코퍼스 확인
# 2026-07-16). 배지는 상시 표시가 아니라(idle 푸터엔 'auto mode on …'뿐) 배지만 보면
# 사용자가 화면에서 **읽고 있는 모델**이 상태줄에 안 뜬다 — 아래 서명들도 함께 인정해
# 지나가는 즉시 반영한다(제보 2026-07-16: 화면은 'currently Opus 4.8' 인데
# 상태줄은 프로브 폴백값 'sonnet-5'). 넷 다 모델명 **앞**에 붙어서, 뒤 서명
# (_MODEL_BADGE_ANCHOR_RE)과는 별도 규칙으로 검사한다:
#   · '/' 슬래시 메뉴의 /model 설명 — 'Set the AI model for Claude Code (currently Opus 4.8)'
#   · /model 선택기 안내 — 'Currently using claude-fable-5 for this session only.'
#     ('claude-' 접두 ID 꼴 → `(?:claude-)?`. 뒤에 'for this session only' 가 붙지만
#      _MODEL_CATEGORY_AFTER_RE 는 모델명 **직후** only 만 보므로 카테고리 오인 없음.)
#   · /model 선택 확인 — 'Set model to Opus 4.8 and saved as your default…'
#   · 인패널 /status 패널 — 'Model:            Opus 4.8'(라벨 뒤 정렬 공백)
# 선택기가 나열하는 **후보** 모델 행('2. Opus  Opus 4.8 with 1M context · …')엔 이
# 서명이 없어 활성 모델로 오인되지 않는다(닫는 괄호 없는 'context' 라 뒤 서명도 불발).
# §5.9 ReDoS: 가변 반복은 전부 상한(`{0,20}`, `\s*` 금지) + 검사 창 32자 슬라이스.
#
# `model:` 오검출 방어(2026-07-16 검수 COR-1/M-2): 이 짧은 앵커는 좌측 경계가 없으면
# 패널 본문의 파일/툴 출력에도 걸린다 — ① `ANTHROPIC_MODEL:`·`_model:` **내부**(앞이
# 단어문자) ② YAML frontmatter `model: sonnet`(에이전트 정의 .md, 공백 1개). 걸리면
# 라이브 서명으로 오인돼 상태줄 배지 **및 토큰 DB** 가 실행 모델과 다른 값으로 튀고,
# p4 64941 로 프로브가 강한 값을 못 덮어 자가치유도 약하다(2026-07-04 본문 오검출 재발).
# 그래서 `model:` 만 ⓐ 앞이 단어문자면 배제(`(?<![\w])` → 접두 붙은 env 키 제외)
# ⓑ 뒤 공백 ≥2 요구(인패널 /status 는 'Model:' 뒤 정렬 padding, YAML 은 정확히 1칸).
# 프로즈 앵커('(currently'/'currently using'/'set model to')는 문구가 충분히 특이해
# 종전대로 유지한다.
_MODEL_BEFORE_RE = re.compile(
    r"(?:"
    r"(?:\(currently|currently using|set model to)[ \t]{0,20}"
    r"|(?<![\w])model:[ \t]{2,20}"
    r")(?:claude-)?$", re.I)
_MODEL_BEFORE_WINDOW = 32

# 환영 배너 — Claude 를 띄우면 **매번 맨 위에** 뜨는, 화면이 스스로 밝히는 실행 모델:
#     Claude Code v2.1.211
#     Fable 5 · Claude Max        ← 모델명 **뒤** ' · Claude <플랜>'
#     ~/work/project
# 서명을 요구하기 시작하면서(위 두 규칙) 이 자리가 인정 대상에서 빠져, **새 Claude
# 패널은 /usage 프로브가 돌기 전까지 상태줄 모델 배지가 비었다**(라이브 스크린샷
# 재촬영에서 발견 2026-07-16 — 이전 컷은 'opus-4.8 · ?%/5h', 재촬영은 '?%/5h').
# 배너야말로 '화면이 권위' 원칙에 가장 잘 맞는 자리(프로브는 별도 세션이라 --model
# 로 띄운 패널에선 틀린다)이므로 서명으로 인정한다.
#   · 구분자는 ` · `(U+00B7) — 실 캡처 코퍼스 891건 전수 확인(2026-07-16).
#   · 뒤에 **플랜명**(Max/Pro/…)을 요구해 본문의 모델명 언급과 구분한다.
#   · 앞 공백 상한을 넉넉히(20) 둔 건 배너가 커서이동(`ESC[23G`)으로 그려질 때
#     화면상 열 padding 이 공백으로 남기 때문(코퍼스에 실존).
# §5.9 ReDoS: 가변 반복은 전부 상한(`\s*` 금지).
_MODEL_BANNER_AFTER_RE = re.compile(
    r"[ \t]{0,20}·[ \t]{0,4}Claude[ \t]{1,4}"
    r"(?:Max|Pro|Team|Enterprise|Free)\b", re.I)


def claude_model_badge(text):
    """`claude_model` 과 같되, **화면이 현재 모델을 밝히는 서명**이 붙은 매치만
    인정한다 — **라이브 화면 스크랩 전용**. 서명은 두 갈래다:
      · 모델명 **뒤** — 실 푸터 배지('(… context)'/'/model', _MODEL_BADGE_ANCHOR_RE)
        · 환영 배너 'Fable 5 · Claude Max'(_MODEL_BANNER_AFTER_RE) — 띄울 때마다
          맨 위에 뜨는 자리라, 이게 빠지면 새 패널은 프로브 전까지 배지가 빈다.
      · 모델명 **앞** — /model 메뉴 '(currently X)'·선택기 'Currently using X'·
        선택 확인 'Set model to X'·인패널 /status 'Model: X'(_MODEL_BEFORE_RE)
    푸터 배지는 상시 표시가 아니라(idle 푸터엔 없음) 앞 서명들이 실제로는 사용자가
    모델을 확인하는 주 경로다 — 지나가는 즉시 잡아야 상태줄이 화면과 일치한다.

    화면 스크랩은 전체 화면(screen_text)을 먹으므로, 대화/문서 본문이 모델명을 언급하면
    (예: 이 저장소 온보딩·환경 텍스트의 "Fable 5: 'claude-fable-5'" 같은 모델 ID 설명)
    `claude_model` 의 '마지막 매치=배지' 가정이 깨져 상태줄 모델 배지가 **실행 중 모델과
    다른 모델로 튄다**(제보 2026-07-04: 팝업/프로브는 opus 인데 상태줄은 'fable-5').
    실 배지에만 있는 서명을 요구해 본문 언급(서명 없음)을 배제한다. 배지가 화면에 없으면
    None → 호출부(servermixin)는 마지막 본 값을 지킨다(한 번도 못 봤으면 «모름» — 그림자
    /usage 프로브의 모델은 이 패널의 것이 아니라 끌어오지 않는다 · pytmux-910).

    카테고리('… (Sonnet only)') 제외는 `claude_model` 과 동일. 서명 있는 매치 중
    **마지막**(화면 하단 = 가장 최근 표시)을 쓴다."""
    hit = None
    for m in _MODEL_RE.finditer(text):
        if _MODEL_CATEGORY_AFTER_RE.match(text, m.end()):
            continue
        if (_MODEL_BADGE_ANCHOR_RE.match(text, m.end())
                or _MODEL_BANNER_AFTER_RE.match(text, m.end())
                or _MODEL_BEFORE_RE.search(
                    text[max(0, m.start() - _MODEL_BEFORE_WINDOW):m.start()])):
            hit = m
    if hit is None:
        return None
    fam = hit.group(1).lower()
    ver = hit.group(2)
    return f"{fam}-{ver.replace('-', '.')}" if ver else fam


# ---- 화면이 말하지 않을 때의 출처: 이 패널의 세션 기록(pytmux-1107) ----
# 전체화면 Claude(`tui: fullscreen`)처럼 화면에 모델 서명도 `ctx:N%` 도 없는 세션에서는 상태줄에
# 한도 배지만 남았다(제보 2026-12-26). 그때는 이 패널의 기록 파일 마지막 응답이 말하는 것을 쓴다:
# `message.model`(API 모델 id)과 `message.usage`(그 호출에 실린 입력 토큰 = 지금 컨텍스트).
# ⛔ 세거나 쌓지 않는다 — 마지막 한 건을 읽을 뿐이다(토큰 회계는 pytmux-885 에서 걷었다).
# id 꼬리의 날짜(`-20250929`)와 표식(`[1m]`)은 이름이 아니라서 뗀다.
_MODEL_ID_TAIL_RE = re.compile(r"(?:-\d{8}|\[[^\]]{0,16}\])+$")


def claude_model_from_id(model_id):
    """API 모델 id → 상태줄 표기. `claude-fable-5-2` → `fable-5.2`, `claude-haiku-4-5-20251001`
    → `haiku-4.5`. Claude 의 id 가 아니면(`<synthetic>` 등) None."""
    if not isinstance(model_id, str) or not model_id.startswith("claude-"):
        return None
    return claude_model(_MODEL_ID_TAIL_RE.sub("", model_id[:64]))


def ctx_tokens_text(tokens):
    """컨텍스트에 실린 토큰 수 → `ctx:184k` · `ctx:1.2M`. 0 이하나 수가 아니면 None.

    ⚠ 퍼센트가 아니다 — 창 크기(200k · 1M)는 기록에 없어서 비율을 지으면 거짓이 된다. 화면이
    `ctx:N%` 를 보이면 그쪽이 이긴다(`servermixin._usage_text`)."""
    if isinstance(tokens, bool) or not isinstance(tokens, int) or tokens <= 0:
        return None
    if tokens >= 999_500:
        tenths = (tokens + 50_000) // 100_000
        return f"ctx:{tenths // 10}.{tenths % 10}M"
    return f"ctx:{max(1, (tokens + 500) // 1000)}k"


# (배지 문자열에서 컨텍스트 윈도우 토큰 수를 뽑던 `ctx_window_tokens` 는 세션 토큰 누계로
#  짓던 근사 `ctx:~N%` 의 분모였다 — 그 근사와 함께 pytmux-885 에서 걷었다.)


def claude_context_pct(text: str):
    """Claude Code 화면에서 **컨텍스트 잔량(headroom) %**를 best-effort 추출(int|None).

    `claude_usage` 가 표시용 문자열을 내는 것과 달리, 이 함수는 **자동 정리 트리거
    (M11)에 쓸 숫자**를 낸다. 같은 `_CTX_PCT_RES` 정규식(잔량 캡처)을 재사용하되,
    **이 함수는 잔량을 그대로** 돌려준다(임계 비교가 잔량 기준). 표시(`claude_usage`)
    는 2026-06-16부터 `100-잔량`=**사용량**으로 뒤집어 보이므로(요청), 표시 숫자와
    이 반환값은 더는 같지 않다(예: 표시 'ctx:93%' ↔ 이 함수 7).

    **의미 규약**: 반환값은 "남은 여유 %"로 해석한다 — **작을수록 컨텍스트가 꽉 참**.
    Claude Code 의 세 표기를 모두 이 의미로 본다:
      · "context left/remaining N%"  → N = 남은 여유(작을수록 참)
      · "N% until auto-compact"      → N = 압축까지 남은 %(작을수록 곧 압축=참)
      · "auto-compact … N%"          → 위와 동일 계열로 취급
    따라서 호출부(M11)는 **값 < 임계** 일 때 정리를 발화한다. 못 찾으면 None 을 내고,
    호출부는 None 을 0%로 오해하지 말고 발화를 보류해야 한다(§5.5 미동작 편향).

    **주의(휴리스틱)**: "사용 %"(used)와 "잔량 %"(left)가 화면에서 반대 의미인데,
    현행 정규식은 left/remaining/until-compact 계열만 잡는다. Claude 가 "82% used"
    같은 표기를 쓰면 의미가 뒤집히므로 골든 픽스처(tests/fixtures/claude)로 실제
    표기를 회귀 고정한다(docs/internal/TOKEN_SAVING_SCENARIO.md §7)."""
    for rx in _CTX_USED_RES:
        m = rx.search(text)
        if m:
            # "98% context used" 는 **사용량**이므로 잔량으로 뒤집어 반환(100-used).
            try:
                v = int(m.group(1))
            except (TypeError, ValueError):
                return None
            return (100 - v) if 0 <= v <= 100 else None
    for rx in _CTX_PCT_RES:
        m = rx.search(text)
        if m:
            try:
                v = int(m.group(1))
            except (TypeError, ValueError):
                return None
            return v if 0 <= v <= 100 else None
    return None


# ---- 계정 식별(토큰 로깅 계정별 구분, docs/internal/HANDOFF.md §10 #7) ----
# Claude Code UI 가 직접 그린 계정 신호(<email>'s Organization · 계정 라벨)에서만
# 계정을 추정한다. 화면 본문(코드·git URL·예시)의 임의 이메일은 계정이 아니므로
# 잡지 않고, 신뢰 신호가 없으면 None(서버가 "unknown" 으로 묶는다 — 사용자 지시).
# RFC 2606/6761 예약·플레이스홀더 도메인 — 실제 로그인 계정일 수 없다. Claude 가
# 처리 중인 transcript/문서 본문의 예시 이메일(user@example.com 등)을 계정으로
# 오검출하던 제보를 차단한다(상태줄에 @us…@example.com 으로 튐 —
# docs/internal/TOKEN_SAVING_SCENARIO.md §5.7 휴리스틱 포맷 오탐의 실제 사례).
_RESERVED_EMAIL_DOMAINS = frozenset({
    "example.com", "example.net", "example.org", "example.edu",
})
_RESERVED_EMAIL_TLDS = frozenset({"example", "invalid", "localhost", "test"})
# ① 가장 신뢰할 수 있는 신호: Claude Code 계정/조직 표시 "<email>'s Organization"
# (계정 패널·릴리스노트 푸터에 실측). 화면 본문(코드·diff·git URL·예시)에 흩어진
# 임의 이메일이 아니라 Claude UI 가 직접 그린 계정이므로 이걸 최우선·사실상 유일
# 출처로 본다. 아포스트로피는 곧은(') / 둥근(') 둘 다 허용.
# §5.9 ReDoS: 무제한 `+` 로컬/도메인은 거대 문자열("a"×4만)에서 뒤 `@`/구조 실패 시
# 시작점마다 한 자씩 백트래킹해 O(n²)로 폭주(_ACCT_ORG_RE 적대입력 ~14초 실측). 실
# 이메일은 RFC 상 로컬≤64·도메인≤255·TLD 짧으므로 길이 상한으로 묶어 선형화한다
# (실 매칭 보존). 상한은 위치당 비용을 상수로 제한 → 전체 O(n).
_ACCT_ORG_RE = re.compile(
    r"([A-Za-z0-9._%+\-]{1,64})@([A-Za-z0-9.\-]{1,255}\.[A-Za-z]{2,24})"
    r"['’]s\s+Organization", re.I)
# ② 계정 라벨 **바로 뒤**의 이메일(Login:/Account:/Email: <addr> 류 /status 출력).
# 키워드와 이메일이 인접해야만 매치 → transcript 산문("…email someone at x@y.com")이나
# 본문 예시는 안 잡힌다. git SSH URL(git@host:path)은 매치 뒤 ':' 검사로 따로 배제.
_ACCT_LABEL_EMAIL_RE = re.compile(
    r"(?:account|logged\s+in(?:\s+as)?|signed\s+in(?:\s+as)?|login|e-?mail)"
    r"\s*[:·\-]?\s+([A-Za-z0-9._%+\-]{1,64})@([A-Za-z0-9.\-]{1,255}\.[A-Za-z]{2,24})",
    re.I)  # §5.9 ReDoS: 이메일 부분 길이 상한(위 _ACCT_ORG_RE 와 동일 사유)


def _is_reserved_email_domain(domain: str) -> bool:
    """예약/플레이스홀더 도메인(절대 실계정 아님)이면 True."""
    d = domain.lower()
    return d in _RESERVED_EMAIL_DOMAINS or d.rsplit(".", 1)[-1] in _RESERVED_EMAIL_TLDS


# (조직/팀명 라벨 `_ORG_RE`·플랜명 `_PLAN_RE` 약신호는 2026-06-12 제거: Claude 가
# 산문/도구 출력에 띄운 임의 구절을 계정으로 오검출해 — 실측 사례 'Account: Running 1
# shell command' 류가 토큰 DB 에 "Running 1 shell command" 계정으로 적재 — 존재하지
# 않는 계정이 토큰을 쓴 것처럼 보였다. 계정 신호는 이메일 기반 ①②만 신뢰한다.
# 정확히 못 잡으면 None → unknown(2026-06-07 사용자 지시)이 옳다.)


# Claude Code 세션 종료 시 뜨는 피드백 프롬프트("How is Claude doing this session?
# 1:Bad 2:Fine 3:Good 0:Dismiss"). 자동으로 Esc 를 눌러 치우기 위한 감지(#26).
# 주의: 표시는 "0:Dismiss" 지만 이 배너는 컴포저 위 비모달이라 '0' 을 쏘면 닫히지
# 않고 컴포저에 찍힌다 — 실제 Dismiss 는 Esc/Space/Enter. serverclaude 참조.
_FEEDBACK_RE = re.compile(r"How is Claude doing this session", re.I)


def claude_feedback_prompt(text: str) -> bool:
    """화면에 Claude 세션 피드백 프롬프트가 떠 있으면 True(자동 Dismiss 대상)."""
    return bool(_FEEDBACK_RE.search(text))


# /clear·세션 시작 직후의 환영(splash) 배너 = 컨텍스트가 비워진 신호. 버전 줄
# "Claude Code v2.1.168" 은 빈/정리된 화면에만 뜨고 대화 중엔 안 보인다. 사용자가
# 직접 /clear 하면 pytmux 자동화 경로(_pc_advance)를 안 타 토큰 누계가 안 끊기므로,
# 이 배너로 수동 /clear(빈 컨텍스트)를 감지해 누계를 새 세션으로 끊는다(상태줄 ctx 근사%).
_WELCOME_RE = re.compile(r"Claude Code v\d+\.\d", re.I)


def claude_welcome(text: str) -> bool:
    """Claude Code 환영/시작 배너(버전 splash)가 보이면 True. /clear 직후·세션 시작
    화면에 뜬다 = 컨텍스트(transcript)가 비워진 신호."""
    return bool(_WELCOME_RE.search(text or ""))


# 조직 관리 설정(managed settings) 최초 승인 화면. 조직 계정으로 `claude` 를 띄우면
# 부팅 직후 "Managed settings require approval / ❯ 1. Yes, I trust these settings /
# 2. No, exit Claude Code / Enter to confirm · Esc to exit" 로 멈춰 선다. 사람이 매번
# 1 을 고르는 것 외에 선택지가 없어(요청 2026-07-24) 자동으로 기본선택을 확정한다 —
# 그림자 /usage 프로브가 쓰던 판정(2026-07-15)과 **같은 함수**를 패널 스캔도 쓴다.
#
# 안전(2026-07-16 검수 SEC-1): 헤더 문구만 보고 Enter 를 치면 향후 빌드가 옵션 순서를
# 바꾸거나 기본을 "No, exit" 로 두었을 때 **미지의 선택**을 확정한다. 그래서 셀렉터
# (❯ 또는 구 CLI 의 '>')가 실제로 "Yes, I trust these settings" 줄에 있을 때만 True.
#
# ⛔ **판정은 "지금 대기 중인 승인 화면이 있나"이지 "화면 어딘가에 그 문구가 있나"가
# 아니다**(pytmux/pytmux-151 · 제보 2026-08-06). Claude 는 승인이 끝나도 화면을 지우지
# 않고 아래로 이어 그리므로, 통과된 승인 화면의 **머리글과 `❯ 1. Yes…` 줄이 화면에
# 그대로 남는다**. 그 잔상까지 True 로 세면 servermixin 의 재주입 방지 래치
# (`_managed_ok_active`)가 한 번도 안 풀려, **같은 패널에서 claude 를 두 번째로 띄웠을
# 때 진짜 승인 화면이 자동 통과되지 않는다.** 그래서 둘로 좁힌다:
#   ① **마지막 머리글 이후 구간만** 본다 — 그 앞의 잔상은 판정에서 빠진다.
#   ② 그 구간에 **미해결 신호**("No, exit Claude Code")를 요구한다 — 통과된 잔상은
#      다음 프레임이 그 옵션 줄을 덮어쓰므로(실측 첨부: 그 자리에 "Resume this session
#      with:") 자연히 False 가 되어 래치가 풀린다.
# ⚠ ②는 잔상이 옵션 줄까지 통째로 남는 경우까지는 못 가른다(그때는 새 인스턴스가 뜨는
# 순간 ①이 가른다). 둘 다 **좁히는** 조건이라 SEC-1 을 넓히지 않는다 — 못 가르면
# 키를 안 보내고 화면을 사람에게 남긴다.
_MANAGED_SETTINGS_MARK = "Managed settings require approval"
_MANAGED_SETTINGS_YES = "Yes, I trust these settings"
_MANAGED_SETTINGS_NO = "No, exit Claude Code"


def claude_managed_settings_yes(text: str) -> bool:
    """조직 관리 설정 승인 화면이 **지금 응답을 기다리며** 떠 있고 **긍정 기본선택**
    (❯/> 셀렉터가 'Yes, I trust these settings' 줄)이 실제로 선택돼 있으면 True
    (= Enter 자동 확정 대상).

    판정 구간은 **마지막** 'Managed settings require approval' 이후다 — 앞서 통과된
    승인 화면의 잔상은 화면에 남아도 보지 않는다. 그 구간에 미결 옵션
    ('No, exit Claude Code')이 함께 보여야 한다(pytmux-151).

    셀렉터가 다른 줄(예: 'No, exit Claude Code')로 옮겨갔거나 문구가 바뀌면 False —
    자동화는 아무 키도 보내지 않고 사람에게 화면을 남긴다(SEC-1)."""
    t = text or ""
    i = t.rfind(_MANAGED_SETTINGS_MARK)
    if i < 0:
        return False
    live = t[i:]                      # ① 마지막 인스턴스 구간만
    if _MANAGED_SETTINGS_NO not in live:   # ② 미해결(응답 대기) 신호
        return False
    for ln in live.splitlines():
        if _MANAGED_SETTINGS_YES in ln and ("❯" in ln or ln.lstrip().startswith(">")):
            return True
    return False


# auto mode 인 패널의 권한 확인(yes/no)을 자동으로 «예» 확정하기 위한 판정
# (pytmux-475 · 요청 2026-09-03). Claude Code 는 **auto mode on 이어도** 분류기가
# 위험하다고 본 동작은 사람에게 묻고, 그 상자에서 패널이 선다 — 자리를 비운 사이
# 진행이 통째로 멎는 것이 제보의 내용이다.
#
# 규율은 claude_managed_settings_yes(SEC-1)의 것을 **그대로** 잇는다:
#   화면에 **이미 선택돼 있는** 긍정을 Enter 로 확정할 뿐, 선택을 옮기는 키(↑↓·숫자)
#   는 보내지 않는다. 기본선택이 긍정이 아닌 화면은 그대로 사람에게 남는다.
#
# ★ 모양은 **실측**이다 — 캡처 3건(2026-06-04·06-15·06-16)에서 뽑은 프레임:
#
#     Compound command contains cd with output redirection - manual approval …
#
#     Do you want to proceed?                              ← ① 머리글(물음)
#     ❯ 1. Yes                                             ← ③ 셀렉터가 놓인 «맨» 긍정
#       2. No                                              ← ② 미해결 신호
#
#     Esc to cancel · Tab to amend · ctrl+e to explain      ← ② 미해결 신호(상자 footer)
#
#   (다른 두 건은 `Do you want to make this edit to proc.py?` 와
#    `2. Yes, allow all edits during this session (shift+tab)` / `3. No` 였다.)
#
# ⛔ **그 화면에는 권한모드 footer 가 없다** — 상자가 입력칸 자리를 대신 그리고 그 아래는
# `Esc to cancel …` 한 줄뿐이다. 실측으로 그 프레임은 `claude_state()==None`,
# `claude_perm_mode(anchored=True)==None` 이다. 그래서 「지금 auto 인가」는 이 텍스트로
# 못 재고 **부르는 쪽이 앵커드로 관측해 둔 값**을 댄다(servermixin `p._perm_seen`) —
# 판정의 출처가 언제나 footer tail 이라는 F3 벡터 2 방어는 그대로 선다.
_AUTO_YES_ASK_RE = re.compile(r"Do you want to [^\n]*\?")
_AUTO_YES_PENDING = "esc to cancel"        # 상자 자기 footer = 아직 응답을 기다린다
_AUTO_YES_NO_RE = re.compile(r"^\d+[.)]\s*No\b", re.I)
# 자동 확정하는 긍정은 **맨 `Yes` 한 줄**뿐이다. `Yes, and don't ask again for: …` ·
# `Yes, allow all edits during this session` 처럼 **권한 범위를 넓히는** 긍정은 사람에게
# 남긴다 — SEC-1 이 막는 「미지의 선택 확정」과 같은 종류의 위험(그쪽은 다음 빌드가
# 옵션을 바꾸는 것, 이쪽은 한 번의 Enter 가 세션 내내 되묻지 않게 만드는 것)이고,
# 실측 3건의 기본 셀렉터는 전부 `❯ 1. Yes` 라 실사용에서 잃는 것이 없다.
_AUTO_YES_PICK_RE = re.compile(r"^[❯>]\s*\d+[.)]\s*Yes\s*$")

# 상자의 **번호 붙은 선택지** 한 줄(`❯ 1. Yes` · `> 2. No` · `│   3. No`).
# _auto_yes_body 가 «사용자 입력 줄» 가드에서 이 모양만 예외로 남기는 데 쓴다.
# (§5.9 ReDoS: 인접한 무제한 `\s*` 는 안 쓴다 — 전부 상한을 둔다.)
_AUTO_YES_CHOICE_RE = re.compile(r"^[ \t]{0,8}(?:[│|][ \t]{0,4})?[>❯]?[ \t]{0,4}\d{1,3}[.)]\s")


def _auto_yes_body(text: str) -> str:
    """`_claude_body` 와 같은 가드지만 **번호 붙은 선택지 줄은 남긴다**.

    가드가 필요한 이유는 `_claude_body` 를 쓰는 형제(`claude_limit` 등)와 같다 —
    Claude 가 **소스/diff**(예: 이 파일의 픽스처)나 슬래시 메뉴 도움말을 화면에 띄우면
    그 안의 `Do you want to proceed?` / `❯ 1. Yes` / `2. No` / `Esc to cancel` 넉 줄이
    살아 있는 권한 상자로 오인돼 **Enter 가 pty 로 들어간다**(검수 2026-09-05 S-6).
    diff 줄은 `+`/`-`/행번호 접두를 달고 오므로 `_CODE_LINE_RE` 가 통째로 걷는다.

    다만 `_claude_body` 를 그대로 쓰면 **구 CLI 의 `>` 셀렉터**(`> 1. Yes`)가
    `_USER_LINE_RE`(사용자 입력 턴)에 걸려 함께 사라진다 — 그래서 그 가드만
    「번호 붙은 선택지」에는 안 물린다. 그 모양은 컴포저에 사람이 치는 글이 아니라
    상자 크롬이고, diff 안에서는 접두가 있어 위 `_CODE_LINE_RE` 가 이미 걷는다."""
    keep = []
    for ln in (text or "").splitlines():
        if _CODE_LINE_RE.match(ln) or _SLASH_MENU_RE.match(ln):
            continue
        if _USER_LINE_RE.match(ln) and not _AUTO_YES_CHOICE_RE.match(ln):
            continue
        keep.append(ln)
    return "\n".join(keep)


def _auto_yes_line(ln: str) -> str:
    """상자 테두리와 앞뒤 공백을 뗀 줄. 셀렉터 글리프는 **남긴다** — 그것이 판정 대상이다."""
    return ln.strip().lstrip("│|┃╎").strip()


def claude_auto_yes_ready(text: str) -> bool:
    """권한 확인 상자가 **지금 응답을 기다리며** 떠 있고 셀렉터가 **맨 `Yes`** 에 놓여
    있으면 True(= Enter 자동 확정 대상).

    판정 구간은 **마지막** `Do you want to …?` 이후다(①) — 앞서 답한 상자의 잔상은
    보지 않는다(claude_managed_settings_yes 의 같은 좁히기). 그 구간에 미해결 신호가
    **둘 다** 보여야 한다(②): 상자 자기 footer `Esc to cancel` 과 번호 붙은 거절지
    (`2. No`). 그리고 셀렉터가 맨 `Yes` 줄에 있어야 한다(③).

    셀렉터가 `No` 로 옮겨갔거나, 범위를 넓히는 긍정(`Yes, and don't ask again …`)에
    놓여 있거나, 문구가 바뀌면 False — 아무 키도 안 보내고 화면을 사람에게 남긴다.

    ⚠ 좁은 폭에서 `Esc to cancel` 이 줄바꿈으로 쪼개지면 못 알아본다. 그때도 하는 일은
    **아무것도 안 하는 것**이라 안전한 쪽으로 진다.

    판정 **전에** `_auto_yes_body` 로 소스/diff·슬래시 메뉴 줄을 걷는다 — 형제
    (`claude_limit`)와 같은 규약(검수 2026-09-05 S-6)."""
    t = _auto_yes_body(text)
    m = None
    for m in _AUTO_YES_ASK_RE.finditer(t):   # ① 마지막 인스턴스
        pass
    if m is None:
        return False
    live = t[m.start():]
    if _AUTO_YES_PENDING not in live.lower():          # ② 상자 footer(응답 대기)
        return False
    lines = [_auto_yes_line(ln) for ln in live.splitlines()]
    if not any(_AUTO_YES_NO_RE.match(ln.lstrip("❯>").strip()) for ln in lines):
        return False                                   # ② 거절지가 함께 보인다
    return any(_AUTO_YES_PICK_RE.match(ln) for ln in lines)   # ③ 셀렉터 = 맨 Yes


def _alias_email(local: str, domain: str) -> str:
    """이메일을 `로컬앞2글자…@도메인` 별칭으로(원문 미노출). 로컬이 2글자 이하면 그대로."""
    alias = (local[:2] + "…") if len(local) > 2 else local
    return f"{alias}@{domain}"


def _resolve_account(text: str):
    """화면 텍스트에서 신뢰할 수 있는 계정을 (전체, 별칭) 튜플로 추출(없으면 None).

    이메일이면 전체=`local@domain`, 별칭=`local앞2글자…@domain`(원문 미노출). 조직/팀명·
    플랜처럼 이메일이 아닌 식별자는 전체=별칭(가릴 게 없음). claude_account(별칭, 로그·
    이벤트용)와 claude_account_full(전체, footer 표시용)이 같은 판정을 공유하게 한다."""
    # 조직 표시와 계정 라벨 모두 이메일만 받는다.
    if "@" not in text:
        return None
    # ① Claude 계정/조직 표시 — 사실상 유일하게 믿을 수 있는 출처.
    m = _ACCT_ORG_RE.search(text)
    if m and not _is_reserved_email_domain(m.group(2)):
        local, domain = m.group(1), m.group(2)
        return (f"{local}@{domain}", _alias_email(local, domain))
    # ② 계정 라벨 바로 뒤 이메일(예약 도메인·git SSH URL 배제).
    for m in _ACCT_LABEL_EMAIL_RE.finditer(text):
        local, domain = m.group(1), m.group(2)
        if _is_reserved_email_domain(domain):
            continue
        if text[m.end():m.end() + 1] == ":":   # git@host:path 등 SSH URL → 배제
            continue
        return (f"{local}@{domain}", _alias_email(local, domain))
    # (③ 조직/팀명·플랜 약신호는 제거 — 위 _ORG_RE/_PLAN_RE 제거 주석 참조.)
    return None


def claude_account(text: str):
    """Claude Code 화면 텍스트에서 **신뢰할 수 있는** 계정 식별자(별칭)만 추출(없으면 None).

    개인/팀 계정을 토큰 로그에서 구분하기 위함(요금·한도 별개). 화면 본문에는 코드·
    diff·git URL·예시 등 **계정과 무관한 이메일**이 흔하므로(예: git SSH URL
    `git@github.com:user/repo` → 과거 `gi…@github.com` 오검출), 임의 이메일을 계정으로
    잡지 않는다. **정확히 못 잡으면 None 을 돌려 서버가 "unknown" 으로 묶게 한다**
    (사용자 지시 2026-06-07 — 잘못된 계정 표시보다 Unknown 이 옳다).

    우선순위(이메일 신호만 — 비이메일 약신호 ③은 2026-06-12 오검출로 제거):
      ① Claude UI 의 `<email>'s Organization` 표시(가장 신뢰).
      ② 계정 라벨 바로 뒤 이메일(Login:/Account:/Email: <addr>). git SSH URL 제외.
    어디서도 못 찾으면 None. 이메일은 별칭화(_alias_email)해 원문을 로그·이벤트에 안
    남긴다(footer 표시용 전체 이메일은 claude_account_full 참조)."""
    r = _resolve_account(text)
    return r[1] if r else None


def claude_account_full(text: str):
    """claude_account 과 동일 판정의 **별칭 미적용(전체)** 계정 — footer 표시 전용.

    별칭(claude_account)은 디스크 토큰 로그·훅 이벤트 env 에 원문 이메일을 남기지 않으려는
    프라이버시 장치다. 반면 하단 상태줄은 사용자 본인의 휘발성 화면이라, 폭이 충분하면
    전체 계정명을 보이고 싶다는 요청(2026-06-12)이 있었다. 이 값은 상태 메시지로만 클라에
    전달돼 footer 가 폭에 맞춰 전체/별칭을 고르는 데 쓰인다(로그·이벤트는 별칭 그대로)."""
    r = _resolve_account(text)
    return r[0] if r else None


# ---- 화면에서 사용자 프롬프트 추출(데스크탑 앱 원격제어 등 입력 경로 미경유, §10) ----
# Claude Code transcript 는 사용자 턴을 "> 내용" 으로 그린다(바닥 입력박스도 "> ").
# 제출된 프롬프트(transcript)와 라이브 입력박스를 구분하려고 하단 몇 줄은 건너뛴다.
_PROMPT_LINE_RE = re.compile(r"^\s*(?:[│|]\s*)?>\s+(\S.*?)\s*$")
_PROMPT_TAIL_SKIP = 3   # 하단 N줄(입력박스+footer) 제외


def claude_prompt(text: str):
    """Claude Code 화면 transcript 에서 최신 사용자 프롬프트 줄을 best-effort 추출.

    사용자 턴은 보통 "> 내용"(테두리 안이면 "│ > 내용")으로 렌더된다. 라이브 입력
    박스의 "> 타이핑중" 을 제출된 프롬프트로 오인하지 않도록 뒤쪽 빈 줄을 떼고 하단
    _PROMPT_TAIL_SKIP 줄은 건너뛴 뒤, 그 위에서 가장 최근 매치를 고른다. 못 찾으면
    None. **Claude UI 포맷 의존이라 best-effort** — 오검출 시 헤더가 잠깐 어긋날 뿐
    이고, 서버는 입력 경로로 안 잡힌(히스토리에 없는) 경우에만 이 값을 쓴다."""
    lines = text.splitlines()
    while lines and not lines[-1].strip():
        lines.pop()
    cutoff = len(lines) - _PROMPT_TAIL_SKIP
    found = None
    for i, line in enumerate(lines):
        if i >= cutoff:
            break
        m = _PROMPT_LINE_RE.match(line)
        if m:
            cand = m.group(1).strip()
            if len(cand) >= 2:   # 한 글자 등 잡음 제외
                found = cand
    return found


# ---- 라이브 입력박스(지금 타이핑 중인 프롬프트) 추출 — claude_prompt 의 역(逆) ----
# claude_prompt 은 **제출된** transcript 줄을 뽑고 하단 라이브 입력박스를 건너뛴다.
# 여기서는 반대로 화면 맨 아래 **입력박스에 현재 들어 있는 텍스트**를 긁는다. 작성창
# open_compose 의 '프롬프트 인계' 가 클라 키 추적(_prompt_buf)이 빈 경우 — 원격제어
# (/rc)·재접속처럼 클라 on_key 를 안 거친 입력 — 시드/비우기 길이로 쓰는 fallback.
# **Claude UI 포맷 의존 best-effort**: 박스 구조가 불분명하면 None 을 돌려 호출부가
# 안전히 기존 동작(추적치/초안)으로 떨어지게 한다. 단일 줄은 견고, 멀티라인은 근사치.
_BOX_TOP = "╭┌"          # 박스 위 모서리(좌)
_BOX_BOTTOM = "╰└"       # 박스 아래 모서리(좌)
_BOX_SIDE = "│|"         # 박스 세로 테두리(유니코드/ASCII 폴백)
_PROMPT_MARK = ("❯", ">")   # 입력 프롬프트 마커: 최신 Claude=❯(U+276F), 구=">"

# **현행 Claude UI 는 모서리 박스를 안 그린다** — 입력 구획을 위아래 **가로줄**로만
# 나눈다(fixture idle.txt·badge_1m.txt 가 이미 이 모양):
#     ────────────────────────────────
#     ❯ 첫 줄
#       둘째 줄
#     ────────────────────────────────
# 모서리(╭╰)도 세로 테두리(│)도 없어서, 모서리만 찾던 종전 탐색은 top/bottom 을 못
# 잡고 `rows=[cursor_y]`(박스 없음 폴백)로 떨어졌다 → ESC→Insert 작성창에 **커서가
# 있던 줄만** 인계됨(제보 2026-07-16). p4 64741 의 '화면 긁기 우선' 은 맞는
# 수정이었지만, 정작 파서가 현행 박스 모양에 눈이 멀어 한 줄만 긁고 있었다 — 회귀
# 테스트가 **구 UI(모서리 박스)** 로만 고정돼 있어 초록불이었다(픽스처는 현행인데).
_BOX_RULE_CHARS = "─━═-"    # 가로줄 구획(유니코드 실선/굵은선/겹선 + ASCII 폴백)
_BOX_RULE_MIN = 3           # 이보다 짧으면 구획선으로 안 봄('--' 같은 본문 배제)


def _is_box_rule(line: str) -> bool:
    """모서리·세로 테두리 없이 **가로줄만**으로 입력 구획을 그리는 현행 Claude UI 의
    구획선인지. 대화 본문의 '---'(마크다운 구분선) 같은 것도 참이 될 수 있지만,
    탐색은 커서에서 **가장 가까운** 줄만 취하므로(커서=입력 구획 안) 먼 오검출은
    닿지 않는다."""
    s = (line or "").strip()
    return len(s) >= _BOX_RULE_MIN and all(c in _BOX_RULE_CHARS for c in s)


# fullscreen 렌더러는 입력이 박스 높이를 넘으면 **박스 안에서 스크롤**하고, 가려진 쪽을
# 구획선 위에 적는다 — `─── ↑ 19 more ───` / `─── ↓ 10 more ───`(실측 `pytmux/claude-prompt-
# edit-keys-measurement-2026-12-09` §4). 글자가 섞여 `_is_box_rule` 은 이 줄을 구획선으로
# 못 본다 — 그러면 탐색이 구획을 지나쳐 대화 이력의 `❯` 를 프롬프트로 집을 수 있었다.
_MORE_RULE_RE = re.compile(
    "^[" + re.escape(_BOX_RULE_CHARS) + r"]{2,}\s*[↑↓]\s*[0-9]+\s+more\s*["
    + re.escape(_BOX_RULE_CHARS) + "]*$")


def _is_more_rule(line: str) -> bool:
    """가려진 줄 수를 적은 구획선(`─── ↑ 19 more ───`)인가 — 경계는 경계인데 **그 너머에
    글이 더 있다**. 긁기는 이 경계를 만나면 `clipped` 로 본다(보이는 조각만 글로 내지 않는다)."""
    return bool(_MORE_RULE_RE.match((line or "").strip()))


def _is_edge_rule(line: str) -> bool:
    """입력 구획의 가로 경계 — 맨 구획선이거나 «N more» 구획선."""
    return _is_box_rule(line) or _is_more_rule(line)


def _box_inner(line: str) -> str:
    """박스 한 줄에서 좌우 세로 테두리(│)와 바깥 패딩 한 칸을 떼고 안쪽 내용을
    돌려준다. 테두리가 없으면(박스 없는 입력 줄) 줄 전체를 우측 공백만 떼고 돌려준다.
    판정은 `_box_inner_span` 한 벌이다(pytmux-852 — 셀 지도가 오프셋을 함께 쓴다)."""
    s, e, _r = _box_inner_span(line)
    return line[s:e]


# 트랜스크립트에 **제출된** 사용자 프롬프트 줄: 열 0 의 마커(`> `/`❯ `)+내용. 라이브
# 입력박스 안의 `> ` 는 박스 테두리(`│`)가 앞서므로 열 0 앵커가 그것을 자연히 배제한다
# (박스 없는 구버전 입력줄은 맨 아래 하나만 걸리는데, 그건 '지금 프롬프트'라 무해).
# 멀티라인 프롬프트는 첫 줄에만 마커가 있고 이어지는 줄은 들여쓰기라 프롬프트당 1개.
_PROMPT_MARK_LINE_RE = re.compile(r"^[>❯][ \xa0]+\S")

#: 마커 줄의 **첫 글자** 전수 — 위 정규식이 열 0 에 못 박아 둔 것과 같은 집합이다.
#:
#: 스크롤백을 훑는 쪽(`promptblocks`)이 「첫 칸만 보고 후보를 거르는」 축소에 쓴다.
#: 1만 줄을 통째로 문자열로 만들어 정규식을 거는 것은 실측 0.45초라 프레임마다 못 한다 —
#: 첫 칸만 보면 4.4ms 다. **판정 자체는 그래도 위 정규식 하나**이고, 이 표는 그 정규식이
#: 절대 매치할 수 없는 줄을 미리 버리는 것뿐이다. 기록이 없을 때 블록 경계와
#: 프롬프트 점프가 같은 화면 판정을 쓰는지 시험에서 대조한다.
PROMPT_MARK_FIRST = (">", "❯")


def claude_prompt_marks(texts) -> list:
    """스크롤백과 화면에서 프롬프트 후보 행을 위→아래 순서로 돌려준다.
    세션 기록이 없을 때 블록과 프롬프트 점프(`esc ctrl+↑/↓`)의 경계로 쓴다.

    ★ **입력 박스 줄은 빼낸다**(pytmux-702): 현행 Claude 의 입력칸은 위아래 가로줄 사이의
    `❯ …` 줄이라 위 정규식에 그대로 걸린다. 칸이 비면 몸글이 없어 안 걸리지만, 첫 화면
    안내 글자(`Try "…"`)나 **다음 프롬프트 제안**(회색 글자)이 떠 있으면 아직 제출하지 않은
    글이 프롬프트가 됐다(P0 실측 2026-12-01). 제출된 프롬프트 줄 바로 위는 구획선이 아니다."""
    texts = list(texts or ())
    return [i for i, ln in enumerate(texts)
            if is_prompt_mark_line(ln, texts[i - 1] if i else None)
            and not is_selection_cursor(ln, texts[i + 1:i + 1 + _SELECT_LOOKAHEAD])]


# ★ Claude 의 **선택 목록**(AskUserQuestion · 권한 묻기 · /model 고르기)은 고른 항목에
#   `❯ N. …` 커서를 단다 — 0열 `❯` + 공백 + 내용이라 프롬프트 줄 정규식을 그대로 통과한다.
#   그래서 질문 화면 한가운데(선택지 사이)에 블록 경계가 그어졌다(pytmux-724 제보).
#   가르는 근거는 목록 **아래의 조작 안내**다: 그 화면은 언제나 `Enter to select ·
#   … · Esc to cancel` 류 꼬리줄을 단다. 제출된 프롬프트 뒤에는 응답 머리(`⏺`)가 오므로
#   찾기는 거기서 멈춘다 — `1.` 로 시작하는 진짜 프롬프트를 잘못 빼지 않게.
_SELECT_CURSOR_RE = re.compile(r"^❯\s+\d+\.\s")
_SELECT_FOOTER_RE = re.compile(
    r"\bEnter to (?:select|confirm)\b|\bEsc to (?:cancel|exit|go back)\b", re.I)
_SELECT_PANEL_CURSOR_RE = re.compile(r"^\s{0,8}❯\s+\d+\.\s")
_SELECT_STOP_RE = re.compile(r"^[⏺●]\s")
_SELECT_LOOKAHEAD = 40


def is_selection_cursor(text, after) -> bool:
    """`text` 가 선택 목록의 커서 줄(`❯ 1. …`)인가 — `after` 는 그 아래 줄들(위→아래).

    아래에 선택 화면의 조작 안내가 있으면 참이다. 응답 머리(`⏺`)나 다른 마커 줄을 만나면
    그 앞까지만 본다(그 너머는 다른 턴이다)."""
    if not _SELECT_CURSOR_RE.match(text or ""):
        return False
    for n, ln in enumerate(after or ()):
        if n >= _SELECT_LOOKAHEAD:
            break
        ln = ln or ""
        if _SELECT_FOOTER_RE.search(ln):
            return True
        if _SELECT_STOP_RE.match(ln) or _SELECT_CURSOR_RE.match(ln):
            break
    return False


def claude_select_panel(text) -> bool:
    """화면 맨 아래에 응답을 기다리는 선택 화면(질문 · 권한 확인)이 떠 있나(pytmux-724).

    이 화면에는 권한 모드 줄이 없어 `claude_state` 가 None 이다. 조작 안내가 **마지막 줄들**에
    있을 때만 참이라, 셸로 돌아가 위에 남은 잔상은 세지 않는다."""
    lines = (text or "").rstrip().splitlines()
    if not any(_SELECT_FOOTER_RE.search(ln) for ln in lines[-2:]):
        return False
    return any(_SELECT_PANEL_CURSOR_RE.match(ln) for ln in lines[-_SELECT_LOOKAHEAD:])


def is_prompt_mark_line(text, prev=None) -> bool:
    """`text` 가 화면의 프롬프트 후보인가. `prev` 는 바로 윗줄(모르면 None).

    `claude_prompt_marks` 와 줄 단위로 훑는 쪽(`promptblocks`)이 **같은 판정**을 쓰게 한
    자리다. 윗줄이 입력 구획선이면 입력 박스 줄이다(pytmux-702)."""
    if not _PROMPT_MARK_LINE_RE.match(text or ""):
        return False
    return not (prev is not None and _is_box_rule(prev))


# 큐된 메시지 대기 중 라이브 입력칸에 뜨는 플레이스홀더(실제 입력 아님). 이 문구를
# 작성창 시드로 인계하면 안 된다(제보 2026-07-18: 팝업에 이 안내문이 들어옴).
_INPUT_PLACEHOLDER_RE = re.compile(r"^Press up to edit queued messages", re.I)


def _prompt_block_rows(lines, anchor):
    """박스 구획선(가로줄/모서리)이 없을 때 — 현행 Claude 는 **busy·큐 대기 중** 입력
    구획선을 안 그린다 — 커서(anchor)를 품은 **논리 프롬프트 블록**의 행 인덱스를
    돌려준다(없으면 None → 입력줄 아님, 추적치 폴백).

    블록 = 프롬프트 마커(❯/>) 줄 하나 + 그 아래로 이어지는 **들여쓴 연속 줄**(다음
    마커·빈 줄·구획선·footer 힌트 전까지). 종전엔 이 자리에서 `[anchor]` 한 줄만 긁어,
    여러 줄 프롬프트에서 커서 줄만 오고 이웃 줄이 빠졌다(제보: 커서 윗줄만 옴).
    커서가 busy 스피너처럼 마커 없는 줄에 얹히면 None → 그 텍스트를 안 긁는다."""
    n = len(lines)
    start = None
    for i in range(anchor, -1, -1):
        s = lines[i].strip()
        if not s:
            break                    # 위쪽 빈 줄 = 블록 경계
        if lines[i].lstrip("\xa0 ")[:1] in _PROMPT_MARK:
            start = i
            break
        if _is_edge_rule(lines[i]) or _FOOTER_HINT_RE.search(s):
            break                    # 구획선/footer 를 먼저 만남 = 입력 블록 밖
    if start is None:
        return None
    rows = [start]
    for i in range(start + 1, n):
        s = lines[i].strip()
        if not s or _is_edge_rule(lines[i]) or _FOOTER_HINT_RE.search(s):
            break
        if lines[i].lstrip("\xa0 ")[:1] in _PROMPT_MARK:
            break                    # 다음 프롬프트 블록 시작
        rows.append(i)
    return rows


def _input_box_rows(lines, cursor_y):
    """`_input_box_scan` 의 `(rows, how)` — 긁기가 쓰는 것."""
    rows, how, _region = _input_box_scan(lines, cursor_y)
    return rows, how


def claude_input_region(lines, cursor_y=None):
    """입력 구획이 화면에서 차지하는 **행 범위** `(위, 아래)`(양끝 포함) 또는 None(pytmux-851).

    긁기(`claude_input_box`·`claude_input_map`)와 **같은 탐색**이 찾은 자리다:
      - `box`   — 위아래 경계 행(구획선·모서리) 그 자체. 박스가 비어도 경계는 있다.
      - `block` — 경계가 없어(busy·큐 대기) 마커로 찾은 프롬프트 블록의 첫·끝 행.
      - 못 찾았거나 위가 잘렸으면(`clipped`) None.
    러스트 `proto::prompt_box::input_region` 과 같은 값이다."""
    _rows, _how, region = _input_box_scan(lines, cursor_y)
    return region


def claude_box_holds_cursor(lines, cursor_y) -> bool:
    """하드웨어 커서가 현행 Claude 입력박스 **안**에 있나 — 위아래 구획선 사이이고 첫 줄이 `❯` 다
    (pytmux-861 결함 E).

    모드 footer(`⏵⏵ …`)는 `claude_state` 의 idle 앵커인데, 자동완성 목록(default 렌더러의 `@` 파일 목록)과
    붙여넣기 안내(`paste again to expand`)가 그 자리를 **덮는다** — 그 프레임에서 `claude_state` 는 None 이고
    패널은 «Claude 아님» 이 되어 두 클라의 싼 판정(`pane_prompt_ready`)이 선택 키를 서버로 안 보냈다(알림 없이
    종전 바이트). 직전이 idle 이고 커서가 이 박스 안이면 아직 입력 대기다 — 스캔이 그것을 잇는다."""
    if cursor_y is None or not (0 <= cursor_y < len(lines or ())):
        return False
    _rows, how, region = _input_box_scan(lines, cursor_y)
    if how != "box" or region is None:
        return False
    top, bottom = region
    if not (top < cursor_y < bottom):
        return False
    return (lines[top + 1] or "").lstrip().startswith("❯")


def _input_box_scan(lines, cursor_y):
    """입력박스의 **행 인덱스 목록**과 그것을 어떻게 찾았는지를 돌려준다(pytmux-852 에서
    `claude_input_box` 본문을 떼어 낸 것 — 판정은 한 글자도 안 바꿨다).

    반환 `(rows, how)`:
      - `("box")`     — 위아래 경계(가로줄/모서리) 쌍 사이. `rows` 가 빈 목록일 수 있다.
      - `("block")`   — 경계를 못 찾아 프롬프트 마커로 논리 블록을 찾았다(busy·큐 대기).
      - `("clipped")` — `rows=None`. 입력이 보이는 것보다 길다(실측 §4 — 두 렌더러가 다르다):
                        ⑴ default 렌더러 — 박스가 끝없이 자라 **위 경계가 화면 위로** 밀렸다
                        (아래 경계는 보이는데 위 경계가 없다). 이때 하드웨어 커서는 논리 커서가
                        화면 위에 있으면 0행에 걸린 채 같은 열에 선다 — 커서도 글도 못 믿는다.
                        ⑵ fullscreen — 박스 안에서 스크롤하고 경계에 `↑/↓ N more` 를 적는다.
      - `("none")`    — `rows=None`. 입력박스를 못 찾았다."""
    n = len(lines)
    if not n:
        return None, "none", None
    # 앵커 행: 커서 행 우선. 없으면 아래에서부터 박스 테두리/footer/빈 줄을 건너뛴 첫 줄.
    if cursor_y is None or not (0 <= cursor_y < n):
        cursor_y = None
        for i in range(n - 1, -1, -1):
            s = lines[i].strip()
            if not s:
                continue
            if s[0] in _BOX_TOP or s[0] in _BOX_BOTTOM or _is_edge_rule(s):
                continue
            if _FOOTER_HINT_RE.search(s):
                continue
            cursor_y = i
            break
        if cursor_y is None:
            return None, "none", None
    # 앵커를 감싸는 박스 테두리 탐색(위로 top·아래로 bottom). 다른 박스 경계를 먼저
    # 만나면 앵커가 박스 밖(박스 없는 입력)인 것으로 본다.
    # 구획선(현행 UI)은 위아래가 같은 모양이라 **탐색 방향**이 top/bottom 을 정한다:
    # 커서 위의 첫 구획선=top, 아래의 첫 구획선=bottom(커서는 입력 구획 안).
    # 주의: `c` 는 반드시 **비었는지 먼저** 본다 — `"" in _BOX_TOP` 은 파이썬에서
    # True(빈 문자열은 모든 문자열의 부분문자열)라, 빈 줄이 모서리로 오인된다. 구 UI
    # 에선 박스 안 빈 줄에도 세로 테두리(│)가 있어 c 가 빌 일이 없어 안 드러났지만,
    # 테두리 없는 현행 UI 에선 멀티라인 프롬프트 **중간의 빈 줄**이 곧장 이 함정을
    # 밟아 거짓 top 이 잡혔다(→ 커서 줄만 인계, 2026-07-16).
    top = bottom = None
    for i in range(cursor_y, -1, -1):
        if i != cursor_y and _is_edge_rule(lines[i]):
            top = i
            break
        c = lines[i].lstrip()[:1]
        if c and c in _BOX_TOP:
            top = i
            break
        if c and c in _BOX_BOTTOM and i != cursor_y:
            break
    for i in range(cursor_y, n):
        if i != cursor_y and _is_edge_rule(lines[i]):
            bottom = i
            break
        c = lines[i].lstrip()[:1]
        if c and c in _BOX_BOTTOM:
            bottom = i
            break
        if c and c in _BOX_TOP and i != cursor_y:
            break
    if top is not None and bottom is not None and top < bottom:
        if _is_more_rule(lines[top]) or _is_more_rule(lines[bottom]):
            # fullscreen 박스 안 스크롤 — 보이는 것은 글의 조각이다(실측 §4).
            return None, "clipped", None
        return list(range(top + 1, bottom)), "box", (top, bottom)
    if top is None and bottom is not None:
        # 아래 경계는 보이는데 위 경계가 없다 — 입력이 패널보다 길어 박스 윗부분(위 구획선 ·
        # 대개 `❯` 줄까지)이 스크롤백으로 밀렸다(default 렌더러 · 실측 §4). `❯` 줄이 마침
        # 0행에 걸려 보여도 그 위 구획선이 안 보이면 같다 — 위 경계가 안 보이는 화면에서는
        # 하드웨어 커서가 0행에 걸려 논리 커서와 어긋날 수 있다(실측: 0행 `line 11` 에 선
        # 커서가 실제로는 `line 00`). 종전엔 마커 블록 탐색으로 떨어져, 마커가 보이면 빈 줄
        # 앞까지만 긁고 마커가 위에 보이는 대화 이력 줄이면 그것을 집었다.
        return None, "clipped", None
    # 박스(가로줄/모서리)를 못 찾음 — busy·큐 대기 중 현행 Claude 는 입력 구획선을
    # 안 그린다. 그땐 프롬프트 마커(❯/>)로 **논리 프롬프트 블록**을 찾아 전체를
    # 인계한다(커서 줄 + 이웃 줄). 마커를 못 찾으면(입력줄 아님) None → 추적치 폴백.
    rows = _prompt_block_rows(lines, cursor_y)
    if rows is not None:
        return rows, "block", (rows[0], rows[-1])
    return None, "none", None


def _box_inner_span(line):
    """`_box_inner` 의 **오프셋판** — 같은 판정으로 안쪽 내용의 `[시작, 끝)` 글자 오프셋을
    돌려준다(`line[s:e] == _box_inner(line)`). 셋째 값 `r` 은 `rstrip` 전의 안쪽 끝(오른쪽
    세로 테두리 자리 · 없으면 줄 끝)이다. 열 좌표를 들고 다니려면 잘라 낸 글이
    아니라 그 글이 원래 줄의 **어디서 왔는지**가 필요하다."""
    l = -1
    for i, ch in enumerate(line):
        if ch in _BOX_SIDE:
            l = i
            break
    if l == -1:
        return 0, len(line.rstrip()), len(line)
    r = len(line)
    for i in range(len(line) - 1, l, -1):
        if line[i] in _BOX_SIDE:
            r = i
            break
    s = l + 1
    if s < r and line[s] == " ":      # 박스 안쪽 패딩 한 칸 제거
        s += 1
    return s, s + len(line[s:r].rstrip()), r


def _cell_data(cell) -> str:
    return cell if isinstance(cell, str) else cell.data


def _row_line(row) -> str:
    """행 한 개를 문자열로 — 문자열이면 그대로, 셀 목록이면 셀 data 를 잇는다(와이드 글자의
    연속 칸은 `""` 라 자연히 빠진다 — `servermixin.screen_text` 와 같은 규칙)."""
    return row if isinstance(row, str) else "".join(_cell_data(c) for c in row)


def _row_grid(row):
    """행 한 개의 **열 지도**: `(line, col_at, starts, reverse_cols)`.

    - `line`  — `_row_line(row)`.
    - `col_at[k]` — `line` 의 k 번째 글자가 놓인 열. 길이는 `len(line)+1` 이고 마지막
      칸은 행의 총 열 수다(줄 끝 다음 칸). 군집에 얹힌 글자(결합 표시·ZWJ·VS16)는 밑글자와
      같은 열이다.
    - `starts` — 군집이 **시작하는** 글자 오프셋 집합.
    - `reverse_cols` — 역상(`.reverse`) 셀의 열 목록(셀 객체 행에서만 — 문자열 행은 빈 목록).

    셀 목록 행(서버 화면 `screen.buffer[y]` 의 `Char` 들, 또는 셀 문자열 목록)은 **격자가
    권위**다 — 폭 2 글자는 셀 하나 + 빈 연속 칸(`""`)이다. 문자열 행은 격자를 그 자리에서
    다시 짓는다 — 판정은 화면 모델이 쓰는 `cellwidth.attaches`/`cluster_cells` 한 벌이다."""
    if isinstance(row, str):
        from pytmuxlib.cellwidth import attaches, cluster_cells
        datas = []
        last = None
        for ch in row:
            if last is not None and attaches(datas[last], ch):
                datas[last] += ch
                if cluster_cells(datas[last]) == 2 and len(datas) == last + 1:
                    datas.append("")    # VS16 이 1칸 그림 글자를 2칸으로 넓혔다
                continue
            last = len(datas)
            datas.append(ch)
            if cluster_cells(ch) == 2:
                datas.append("")
        rev = []
    else:
        datas = [_cell_data(c) for c in row]
        rev = [x for x, c in enumerate(row)
               if not isinstance(c, str) and getattr(c, "reverse", False)]
    col_at = []
    starts = set()
    for x, d in enumerate(datas):
        if d:
            starts.add(len(col_at))
        col_at.extend([x] * len(d))
    col_at.append(len(datas))
    return "".join(datas), col_at, starts, rev


# 자리표시자 — 화면에 보이는 것이 글이 아니라 **글을 대신한 표지**다. `[Pasted text #1
# +120 lines]`(800자·3줄을 넘는 붙여넣기)와 `[Image #1]`. 셀 지도는 표지의 글자를 가리키고
# 논리 버퍼는 그 뒤에 숨은 원문을 든다 — 둘의 인덱스가 어긋나므로 `lossy` 로 알린다.
_PASTE_PLACEHOLDER_RE = re.compile(r"\[(?:Pasted (?:text|image)|Image) #\d+", re.I)

#: `claude_input_map` 의 `lossy` 사유 — 이 사유가 하나라도 있으면 지도를 믿고 편집하지 않는다.
LOSSY_PLACEHOLDER = "placeholder"   # 자리표시자(위)가 글 안에 있다
LOSSY_CLIPPED = "clipped"           # 박스 위 경계가 패널 위로 넘쳤다(입력이 화면보다 길다)
LOSSY_NO_BOX = "no_box"             # 위아래 경계가 없다 — 마커 블록으로만 찾았다(busy) · 못 찾았다
LOSSY_CURSOR_OFF = "cursor_off"     # 커서를 글의 인덱스에 대지 못했다(박스 밖 · 모름 · 표에 없는 칸)
LOSSY_TAB = "tab"                   # 글 안에 탭 글자가 있다(칸 수와 글자 수가 어긋난다)


class InputMap(NamedTuple):
    """`claude_input_map` 의 결과(pytmux-852).

    - `text` — `claude_input_box` 와 같은 글(커서 줄 끝 공백 복원만 다르다). 박스를
      못 찾으면 None.
    - `clusters` — `text` 를 **자소 묶음**(격자의 셀 하나에 든 군집) 단위로 나눈 것.
      `"".join(clusters) == text`. 개행은 `"\\n"` 한 개가 한 묶음이다.
    - `cells[i] = (row, col, width)` — i 번째 묶음이 놓인 셀. 개행은 **그 줄 끝 다음 칸**
      (윗줄 행 · 윗줄 글 끝 열 · 폭 0)이다. 행은 패널 절대 행이다.
    - `cursor` — 하드웨어 커서 셀을 위 표에 대어 얻은 논리 인덱스(0…len(clusters)).
      표에 없는 칸이면 None.
    - `lossy` — 믿을 수 없는 사유(`LOSSY_*`)의 frozenset. 비어 있어야 지도로 편집해도 된다.
    - `folds` — **Claude 가 스스로 접은** 행 경계(pytmux-942 · `fold_join`)마다 `(i, sep, row)`:
      `sep == " "` 이면 `clusters[i]` 가 접힌 자리의 공백(윗행 끝 다음 칸 · 폭 1)이고, `sep == ""`
      이면 `clusters[i]` 가 아랫행 첫 묶음이다(긴 낱말을 칸으로 자름 — 사이에 글자가 없다). `row` = 윗행.
      ★ **숨은 공백**(pytmux-948): 윗행이 폭을 꽉 채우고 낱말 경계에서 접혔으면 사이 공백은 화면에
      **없다** — `sep == " "` 이고 `clusters[i] == " "` 인데 셀은 `(아랫행, 글 시작 열, 0)`(폭 0)이다
      (`hidden_space`). Claude 는 그 공백에 선 커서를 아랫행 처음에 그린다 — 아랫행 첫 묶음 앞과 같은
      칸이라 커서 인덱스는 뒤쪽(아랫행 첫 묶음)으로 읽는다(`same_spot` 이 둘을 같은 자리로 본다).
      ⚠ 화면만으로는 «접힘» 과 «긴 줄 뒤의 진짜 줄바꿈» 을 못 가르는 자리다 — 그 판정을 확정하려면
      `Ctrl+E` 탐침(`promptsel` 의 복사 탐침)이 있어야 한다. 검증 비교는 `fold_align` 이 이 자리만 너그럽게 본다.
    - `ambig` — `sep == ""`(칸으로 자름)으로 읽었지만 **숨은 공백일 수도 있는** 접힘의 `i` 집합(pytmux-950 ·
      `fold_ambiguous`). 그 자리의 글은 «공백 없음» 으로 지은 것이라 사용자 글에 공백 하나가 더 있을 수 있다 —
      편집 엔진은 이 글을 통째 대체로 프롬프트에 굽지 않는다(`promptedit` ②의 ★).
    """
    text: Optional[str]
    clusters: tuple
    cells: tuple
    cursor: Optional[int]
    lossy: frozenset
    folds: tuple = ()
    ambig: frozenset = frozenset()


#: 접힘 판정을 켜는 최소 글 폭 — 이보다 좁은 박스(합성 시험 표본의 짧은 구획선 등)는 접힘을 안 본다.
FOLD_MIN_WIDTH = 20


def claude_fold_width(pane_cols: int, origin: int) -> int:
    """Claude 입력칸이 글을 접는 폭(칸) — 0 이면 접힘을 안 본다(pytmux-942).

    근거(Claude Code v2.1.337 번들 판독 · 2026-12-12): 프롬프트 입력의 `columns` 는 터미널 폭 − 3
    (`ey = ts - LW` · `LW = 3` · 접두 폭이 넓은 모드는 `ts - (접두 폭 + 1)`)이고, 글 측정
    (`Cursor.fromText(text, columns)`)은 그 −1(커서 한 칸 몫)로 `wrap-ansi(text, W, {hard:true,
    trim:false})` 를 돈다. 접두 `❯\\xa0`(2칸) 기준 W = 폭 − 4 = **폭 − 글 시작 열 − 2**. 구 UI 꼴
    (`│ > ` · 글 시작 4열 · 오른쪽 ` │`)의 대역(`qa/fake_claude.py`)도 같은 식(폭 − 6)이다.
    실측(pytmux-861 코멘트 251401 원자료): 108열 패널에서 `❯ Lorem … labore et` 가 100자에서 접혔다 —
    다음 낱말 `dolore` 는 101 + 6 > 104 라 못 들어갔다."""
    w = pane_cols - origin - 2
    return w if w >= FOLD_MIN_WIDTH else 0


def fold_join(upper_w, upper_last_w, upper_word_w, lower_word_w, lower_first_w, width):
    """두 박스 행 사이가 **Claude 가 스스로 접은 자리**인가(pytmux-942) — 한 판정을 긁기·선택 인덱스·
    복사·검증이 같이 쓴다(전부 `claude_input_map` 을 지난다).

    인자는 칸 폭이다: 윗행 글 폭(글 시작 열부터 · 커서가 되살린 끝 공백 포함 · **윗행 머리의 숨은 공백
    포함** — wrap-ansi 는 그 공백을 행 폭에 센다) · 윗행 마지막 묶음 폭 · 윗행 마지막 낱말 폭(마지막 공백
    뒤 · **칸으로 잘려 넘어온 앞 행들의 조각까지 이어 센** 낱말 전체) · 아랫행 첫 낱말 폭(공백으로 시작하면
    0) · 아랫행 첫 묶음 폭(비었으면 0) · 접는 폭 `width`(`claude_fold_width` — 0 이면 늘 진짜 줄바꿈).

    돌려주는 것: `None` = 진짜 줄바꿈(`\\n`) · `" "` = 낱말 접힘(사이 공백 하나) · `""` = 긴 낱말을 칸으로
    자름(사이 글자 없음). `" "` 의 공백이 어디 있나는 윗행 폭으로 갈린다: `upper_w < width` 면 윗행 끝에
    남은 공백(`trim:false`)이고, `upper_w >= width` 면 **숨은 공백**이다(pytmux-948 — 아래).

    ★ 꽉 찬 행(pytmux-948 · Claude Code v2.1.337 번들 판독 + 실측 코멘트 251577): wrap-ansi(`hard:true,
    trim:false`)는 윗행이 폭을 꽉 채운 뒤 다음 낱말을 만나면 **새 행을 열고 그 머리에 공백을 붙인다**
    (`rowLength >= columns` → `rows.push('')` → `+= ' '`). 그런데 Claude 의 줄 객체는 개행 뒤가 아닌 행의
    그림을 `text.trimStart()` 로 만든다(`displayText` · `displayStartOffset`) — 그래서 그 공백은 **화면
    어디에도 없다**(윗행 끝에도 · 아랫행 머리에도). 실측: `… tempor`(104칸) 다음 행 `incididunt` 앞에서
    ← 한 번(= 공백)은 커서가 안 움직이고 한 번 더 ← 가 윗행 `r` 로 간다. 이 꼴을 «칸으로 자름» 과 가르는
    것은 낱말 길이다 — wrapWord 는 **폭보다 긴 낱말**만 자르므로 `upper_word_w + lower_word_w <= width` 면
    자름일 수 없다 → 숨은 공백. 넘으면 자름으로 읽되, 아랫행 첫 낱말이 **정확히 폭 − 1** 이고 윗행 마지막 낱말이
    윗행 **안에서** 시작했으면(윗행에 사이 공백이 있다 · `upper_word_w < upper_w - 1`) 숨은 공백이다 — 숨은 공백
    뒤에서 시작한 긴 낱말은 그 공백 한 칸을 뺀 폭 − 1 칸을 채우고 다음 행으로 잘려 넘어간다. 잘린 긴 낱말의
    아랫행 조각은 폭(다음 행으로 이어짐)이거나 꼬리인데, 꼬리가 하필 폭 − 1 인 꼴은 윗행이 통째로 그 낱말의
    조각이라(사이 공백 없음) 이 조건에 안 든다.
    ⚠ 남는 모호함(화면이 같다 — 자름 쪽에 건다): 폭보다 긴 낱말이 **정확히 행 끝에서 끝나고** 다음 낱말이
    이어지는 꼴 · 꽉 찬 행 끝에서 끝난 긴 낱말 둘(각각 폭 이하 · 합이 폭 초과) · 넓은 글자 긴 낱말이 숨은 공백
    뒤에서 폭 − 2 칸에 멈춘 꼴. 같은 자리 공백 둘 이상(`a  b`)은 하나로 읽는다.
    같은 까닭으로 접힌 행은 화면에서 **공백으로 시작하지 않는다**(trimStart) — 아랫행이 공백으로 시작하면
    (`lower_word_w == 0`) 진짜 줄바꿈 뒤 사용자가 친 들여쓰기다.

    규칙 = wrap-ansi 의 접기 조건을 거꾸로 읽은 것: 낱말은 «윗행 + 공백 + 낱말» 이 폭을 넘을 때만 다음 행으로
    간다. 그러니 `upper_w + 1 + lower_word_w <= width` 면 접힘일 수 없다 — **진짜 줄바꿈이 확실하다**.
    넘으면 접힘으로 읽는다. ⚠ 그 반대는 확실하지 않다: 폭 가까이 긴 줄 끝에서 사용자가 친 Shift+Enter 는
    접힘과 같은 그림이다(실 Claude 화면에 구별 표지가 없다). 그 자리는 복사 때 `Ctrl+E`(논리 줄 끝 —
    번들 판독으로 확인) 탐침이 확정한다(`promptsel`).
    아랫행이 비었으면 진짜 줄바꿈으로 본다(빈 줄 · 대역의 «꽉 찬 행 끝 커서» 빈 행)."""
    if width <= 0 or lower_first_w <= 0 or lower_word_w <= 0:
        return None
    if upper_w > width:
        return None                 # 폭 추정이 틀렸다(박스가 더 넓다) — 접힘을 안 본다
    if upper_w + 1 + lower_word_w <= width:
        return None
    if upper_w >= width:
        if upper_word_w + lower_word_w <= width or (lower_word_w == width - 1 and upper_word_w < upper_w - 1):
            return " "              # 숨은 공백(pytmux-948)
        return ""                   # 긴 낱말을 칸으로 자름
    if (upper_w == width - 1 and upper_last_w == 2 and lower_first_w == 2
            and upper_word_w + lower_word_w > width):
        return ""                   # 넓은 글자 낱말을 칸으로 자르다 한 칸이 남았다(wrapWord)
    return " "


def fold_ambiguous(upper_w, upper_last_w, upper_word_w, lower_word_w, lower_first_w, width) -> bool:
    """`fold_join` 이 `""`(칸으로 자름)로 읽은 자리가 **숨은 공백일 수도 있나**(pytmux-950) — 인자는 `fold_join` 과 같다.

    폭보다 긴 낱말이 행 끝에서 **정확히 끝나고** 다음 낱말이 이어지면 wrap-ansi 는 새 행 머리에 공백을 붙이고
    Claude 는 그것을 trimStart 로 숨긴다(pytmux-948) — 화면은 «더 긴 낱말을 칸으로 자름» 과 같다. 가르는 길은
    아랫행 첫 낱말 폭뿐이다: 숨은 공백 뒤 낱말은 그 공백 한 칸을 뺀 **폭 − 1 칸까지만** 그 행에 놓인다. 그러니
    아랫행 첫 낱말이 폭을 꽉 채우면 자름이 확실하고, 그보다 짧으면 두 읽기가 다 맞는다(실측: 205자 낱말 + ` next`
    — 2행 끝에서 정확히 끝났는데 자름으로 읽어 공백이 사라졌다). 넓은 글자 자름(폭 − 1 행)도 같은 까닭으로 본다.
    ⚠ 이 판정은 **읽기를 바꾸지 않는다**(복사·선택은 종전처럼 자름 쪽에 건다) — 편집이 그 읽기를 프롬프트에
    굽지 않게 하는 표지일 뿐이다."""
    if fold_join(upper_w, upper_last_w, upper_word_w, lower_word_w, lower_first_w, width) != "":
        return False
    return lower_word_w < width


def hidden_space(im, i) -> bool:
    """묶음 `i` 가 **숨은 공백**인가(pytmux-948 · `InputMap.folds` 머리말) — 글에는 있고 화면에는 없는 공백
    (셀 폭 0). `im` 은 `clusters`·`cells` 를 가진 것이면 된다(`InputMap` · `promptsel._Norm`)."""
    if i is None or not 0 <= i < len(im.clusters):
        return False
    return im.clusters[i] == " " and im.cells[i][2] == 0


def same_spot(im, cur, want) -> bool:
    """긁은 커서 인덱스 `cur` 가 `want` 자리인가 — 숨은 공백(pytmux-948)에 선 커서는 화면이 아랫행 첫 묶음
    앞과 같아 긁기가 `want + 1` 로 읽는다. 그 둘은 화면으로 못 가르므로 같은 자리로 본다."""
    if cur is None or want is None:
        return False
    return cur == want or (cur == want + 1 and hidden_space(im, want))


def fold_rows_text(im) -> str:
    """접힌 자리마다 행을 나눈 글 — 화면 **행 수**만큼 줄이 있는 글(pytmux-942).

    통째 대체(`promptreplace.clear_bytes`)가 `End`·`Ctrl+U` 횟수를 줄 수로 세는데, Claude 의 `End`·`Ctrl+U`
    는 **화면 행** 단위다(번들 판독: `end` → `endOfLine`(접힌 행) · `Ctrl+U` → `deleteToLineStart` 가
    `startOfLine`(접힌 행)). 접힘을 공백으로 읽은 글을 그대로 넘기면 줄 수가 모자라 커서 뒤 글이 남는다.
    글자 수는 같거나(공백 → 개행) 많다(꽉 찬 행에 개행을 끼움) — `DEL` × 글자 수 백스톱도 모자라지 않다."""
    text = im.text or ""
    folds = getattr(im, "folds", ()) or ()
    if not folds:
        return text
    cl = list(im.clusters)
    for i, sep, _row in sorted(folds, reverse=True):
        if sep == " " and i < len(cl):
            cl[i] = "\n"
        elif sep == "":
            cl.insert(i, "\n")
    return "".join(cl)


def fold_align(im, expected: str, xfolds=()):
    """긁은 글을 기대 글 쪽으로 **접힌 자리에서만** 맞춘다 → `(맞춘 글, 행 보정)`(pytmux-942).

    화면만으로는 «폭 가까이 긴 줄 뒤의 진짜 줄바꿈» 과 «접힘» 을 못 가른다(`fold_join`) — 그 자리의 읽기는
    편집 전후로 갈릴 수 있다(앞 글이 짧아지면 같은 줄바꿈이 «확실한 줄바꿈» 으로 읽힌다). 그래서 두 쪽을 본다:

    - 지금 화면의 접힌 자리(`im.folds`)에서 기대 글이 `"\\n"` 이면 맞춘 글도 `"\\n"` 이다.
    - 기대 글의 접힌 자리(`xfolds` — 편집 전 화면의 접힘을 기대 글 좌표로 옮긴 `(오프셋, sep)`)에서 지금 화면이
      `"\\n"` 이면 맞춘 글은 기대 글의 것(`" "` · 빈 이음)이다.

    - 기대 글의 **모호한 자름**(`xfolds` 의 sep `"?"` · pytmux-950)에서 지금 화면이 공백을 보이면 그 공백은 원래
      있던 숨은 공백이다 — 맞춘 글에서 뺀다(개행이면 `""` 처럼 뺀다).

    그 밖의 글자는 한 글자도 안 바꾼다(검증이 너그러워지는 곳은 접힌 자리뿐이다). 줄 끝 공백 차이(긁기가 커서 줄
    밖에서 잃는 것)는 정렬을 잃지 않게 건너뛰기만 한다 — 판정은 부르는 쪽(`promptedit.matches`)이 줄마다 한다.

    `행 보정(o)` = 긁은 글의 오프셋 o 앞에서 맞추느라 늘거나 준 개행 수 — 커서가 든 줄 번호를 맞춘 글에서 센다."""
    got = im.text or ""
    exp = expected or ""
    folds = fold_offsets(im)
    xf = dict(xfolds or ())
    if not folds and not xf:
        return got, (lambda o: 0)
    out, conv = [], []          # conv: (긁은 글 오프셋, 개행 증감, 그 자리 포함인가)
    i = j = 0
    while i < len(got):
        sep = folds.get(i)
        cj = exp[j] if j < len(exp) else None
        if sep == " " and got[i] == " " and cj == "\n":
            out.append("\n")
            conv.append((i, 1, False))
            i += 1
            j += 1
            continue
        if sep == "" and cj == "\n" and got[i] != "\n":
            out.append("\n")
            conv.append((i, 1, True))
            j += 1
            continue
        if got[i] == "\n" and xf.get(j) == " " and cj == " ":
            out.append(" ")
            conv.append((i, -1, False))
            i += 1
            j += 1
            continue
        if got[i] == "\n" and xf.get(j) in ("", "?") and cj != "\n":
            conv.append((i, -1, False))
            i += 1
            xf.pop(j)
            continue
        if got[i] == " " and xf.get(j) == "?" and cj != " ":
            # 모호한 자름(pytmux-950) — 편집 전 긁기는 «공백 없음» 으로 읽었는데 지금 화면(리플로 뒤)은 공백을
            # 보인다: 그 공백은 원래 있던 숨은 공백이다. 프롬프트가 맞고 기대 글이 틀렸다.
            i += 1
            xf.pop(j)
            continue
        if got[i] == cj:
            out.append(got[i])
            i += 1
            j += 1
            continue
        # 줄 끝 공백 차이 — 한쪽에만 있는 공백을 줄 끝(개행·글 끝) 앞까지 건너뛴다.
        if cj == " ":
            k = j
            while k < len(exp) and exp[k] == " ":
                k += 1
            if k == len(exp) or exp[k] == "\n":
                j = k
                continue
        if got[i] == " ":
            k = i
            while k < len(got) and got[k] == " " and folds.get(k) is None:
                k += 1
            if k == len(got) or got[k] == "\n":
                out.append(got[i:k])
                i = k
                continue
        out.append(got[i:])
        break

    def shift(o):
        return sum(d for at, d, incl in conv if at < o or (incl and at <= o))
    return "".join(out), shift


def fold_offsets(im) -> dict:
    """`InputMap.folds` → `{글자 오프셋: sep}`(`fold_align` 이 쓴다)."""
    out = {}
    cl = im.clusters
    for i, sep, _row in getattr(im, "folds", ()) or ():
        out[len("".join(cl[:i]))] = sep
    return out


def fold_ambig_offsets(im) -> frozenset:
    """`InputMap.ambig` → 그 자리의 글자 오프셋 집합(pytmux-950)."""
    cl = im.clusters
    return frozenset(len("".join(cl[:i])) for i in getattr(im, "ambig", ()) or ())


def claude_input_map(rows, wrap=(), cursor_xy=None, *, reverse_cursor=False):
    """라이브 입력박스를 **글 + 셀 지도 + 커서 인덱스 + lossy 사유**로 긁는다(pytmux-852).

    rows: 패널 행(위→아래). 행마다 ⑴ 문자열(`screen_text` 의 한 줄 · 클라 pane_content
      를 이은 것) 또는 ⑵ 셀 목록(`screen.buffer[y]` 의 `Char` 들 · 셀 data 문자열 목록 —
      폭 2 글자 뒤 연속 칸은 `""`). ⑵가 권위다 — 폭이 격자에서 곧장 온다.
    wrap: 서버 `screen` 프레임의 `wrap` **그대로** — 자동 줄바꿈으로 **다음 행으로 넘어가는**
      행 인덱스(`model.render._last_wrap`). 행 `i` 가 들어 있으면 행 `i+1` 을 개행 없이 잇는다.
      규약은 이 하나다(`claude_input_box` · 러스트 `proto::prompt_box::input_text` 도 같다).
    cursor_xy: `(x, y)` 하드웨어 커서(패널 좌표). `x` 가 None 이면 행만 앵커로 쓰고 인덱스는
      안 낸다. None 이면 아래에서부터 앵커를 찾는다(`claude_input_box` 와 같다).
    reverse_cursor: 커서가 박스 밖(또는 모름)일 때 박스 안의 **유일한 역상 셀**을 커서로
      쓴다. ⚠ **기본 꺼짐이고 꺼 둔다** — M0 실측(pytmux-850 · `pytmux/claude-prompt-edit-keys-
      measurement-2026-12-09` §2.2 · v2.1.337 · 두 렌더러 약 385 장)에서 박스 안 역상 셀은
      **한 장도 없었고** 프롬프트 커서는 언제나 하드웨어 커서였다(그리는 동안 `?25l/h` 로 감쌀
      뿐). 켜면 근거 없는 신호를 커서로 믿게 된다 — 이 폴백은 다른 그림(버전·고장 주입 대역
      `qa/fake_claude.py --soft-cursor`)을 위한 자리로만 남긴다. 셀 객체 행(⑵의 `Char`)에서만
      뜻이 있다.

    넘침(`clipped`) — 입력이 보이는 것보다 길면 글도 커서도 내지 않는다(`text=None` ·
    `cursor=None`). 두 렌더러가 다르게 넘친다(실측 §4): default 는 박스가 자라 **위 경계가 화면
    위로** 밀리고(아래 경계만 보인다) 그때 하드웨어 커서는 0행에 걸려 논리 커서와 어긋날 수
    있다. fullscreen 은 박스 안에서 스크롤하며 경계에 `↑ N more`·`↓ N more` 를 적는다.

    프롬프트 표식은 `❯` 다음 **NBSP(U+00A0)** 다(raw `e2 9d af c2 a0` · 실측 §2.2) — 구 UI 는
    `>` + 공백. 둘 다 표식과 그 뒤 한 칸을 떼고, 연속 줄은 첫 줄의 글 시작 열에 맞춘 들여쓰기
    (현행 2칸)를 뗀다.

    줄 끝 공백 — 화면은 줄 끝 공백과 빈 칸을 구별하지 못한다. **커서 줄**만은 「커서 열 −
    보이는 글 끝 열」만큼 공백을 되살린다(커서가 글 끝보다 오른쪽이면 그 사이는 공백이다).
    ⚠ **다른 줄의 줄 끝 공백은 잃는다** — 그 줄의 글은 `rstrip` 한 것이고, 그 손실은
    lossy 사유로도 안 잡힌다(알 길이 없다). 그래서 편집 엔진은 삭제를 글자 개수가 아니라
    셀 도달로 끝내야 한다(검토 §5.3).

    탭 — 실 화면 격자에서는 탭이 빈 칸으로 펼쳐져 흔적이 없다. `tab` 사유는 행 글자에
    날 `\\t` 가 남아 있을 때만(문자열 행) 선다 — 펼쳐진 탭은 이 함수가 못 본다."""
    lines = [_row_line(r) for r in rows]
    cx, cy = cursor_xy if cursor_xy is not None else (None, None)
    box, how, region = _input_box_scan(lines, cy)
    if box is None:
        lossy = {LOSSY_CLIPPED if how == "clipped" else LOSSY_NO_BOX,
                 LOSSY_CURSOR_OFF}
        return InputMap(None, (), (), None, frozenset(lossy))
    lossy = set()
    if how == "block":
        lossy.add(LOSSY_NO_BOX)
    in_box = set(box)
    if reverse_cursor and (cx is None or cy not in in_box):
        # 하드웨어 커서가 박스 밖(또는 모름) — 박스 안 **유일한** 역상 셀을 커서로 본다.
        hits = [(x, ri) for ri in box for x in _row_grid(rows[ri])[3]]
        if len(hits) == 1:
            cx, cy = hits[0]
    if cx is None or cy not in in_box:
        cx = cy = None
    wrap = set(wrap or ())
    # 접는 폭(pytmux-942) — 박스면 위 경계(구획선·모서리) 행이 패널 폭을 다 덮는다. 경계가 없는
    # 블록(busy)은 셀 행이면 격자 폭을, 문자열 행이면 모른다(접힘을 안 본다).
    if how == "box":
        pane_cols = _drawn_cols(rows[region[0]])
    elif rows and not isinstance(rows[box[0]], str):
        pane_cols = len(rows[box[0]])
    else:
        pane_cols = 0
    folds = []
    ambig = []          # 숨은 공백일 수도 있는 `""` 접힘(pytmux-950)
    upper = None        # 윗행의 접힘 재료: (글 폭, 마지막 묶음 폭, 마지막 낱말 폭, 되살린 끝 공백 인덱스)
    clusters, cells = [], []
    spans = {}          # 행 → (첫 묶음 인덱스, 끝 인덱스, 글 시작 열, 글 끝 열)
    indent = 2          # 연속 줄에서 떼어낼 정렬 들여쓰기 폭(첫 줄에서 학습)
    origin = 0          # 정렬 열 — 첫 줄 글이 시작하는 열(마커·패딩 다음 칸)
    prev = None         # (윗행, 그 행 글 끝 열) — 개행 묶음이 놓일 자리
    for k, ri in enumerate(box):
        line, col_at, starts, _rev = _row_grid(rows[ri])
        s, e, r = _box_inner_span(line)
        hidden = 0      # 이 행 머리에 숨은 공백이 있나(pytmux-948) — 행 폭 셈에 든다
        if k == 0:
            p = e - len(line[s:e].lstrip("\xa0 "))   # 앞 공백/비분리공백(마커 앞 패딩)
            if p < e and line[p] in _PROMPT_MARK:   # 프롬프트 마커("> "/"❯ ") 제거
                # 최신 Claude 는 U+276F(❯)+비분리공백(\xa0), 구버전은 ">"+공백.
                # 마커를 안 떼면 ESC→Insert 작성창 시드에 마커가 딸려 온다(제보).
                p += 1
                if p < e and line[p] in ("\xa0", " "):
                    p += 1
            # 연속 줄은 첫 줄의 **텍스트 시작 열**에 맞춰 들여써진다 → 첫 줄이 마커·
            # 패딩으로 소비한 폭이 곧 그 정렬 폭이다. 종전엔 2칸으로 못박아, 세로
            # 테두리가 없어 바깥 패딩이 inner 에 남는 현행 UI 에서 한 칸이 덜 떼여
            # 둘째 줄부터 공백이 붙어 나왔다(2026-07-16).
            indent = p - s
            # 정렬 열은 `rstrip` 전의 줄에서 다시 잰다 — 빈 입력(`❯\xa0` 뒤가 전부 공백)
            # 이면 `rstrip` 이 마커 뒤 공백까지 먹어 위 `p` 가 한 칸 모자란다.
            q = s
            while q < r and line[q] in "\xa0 ":
                q += 1
            if q < r and line[q] in _PROMPT_MARK:
                q += 1
                if q < r and line[q] in "\xa0 ":
                    q += 1
                origin = col_at[q]
            else:
                origin = col_at[p]
        else:
            # 연속 줄: 첫 줄 아래 정렬용 들여쓰기(indent 칸까지)를 떼고 잇는다. 그 이상의
            # 들여쓰기는 사용자가 친 것이므로 보존한다(붙여넣은 코드 블록 등). soft-wrap
            # (윗행이 wrap 집합 = 윗행이 이 행으로 넘어왔다)은 개행 없이, 하드 개행
            # (Shift+Enter)은 "\n" 으로 잇는다.
            # ★ 묻는 것은 **윗행**이다(pytmux-852): 서버 `wrap` 은 「다음 행으로 넘어가는
            # 행」이다. 종전엔 `ri in wrap`(이 행이 윗행에 붙는다)으로 읽어, 서버 값을 그대로
            # 받는 두 클라에서 넘어간 줄 다음에 개행이 끼고 엉뚱한 줄이 붙었다.
            p = s
            while p - s < indent and p < e and line[p] == " ":
                p += 1
            if ri - 1 not in wrap:
                # Claude 가 스스로 접은 행인가(pytmux-942) — 단말 wrap 표식이 없는 접힘.
                fw = claude_fold_width(pane_cols, origin)
                sep = _fold_between(line, col_at, starts, p, e, upper, fw, origin)
                if sep is None:
                    clusters.append("\n")
                    cells.append((prev[0], prev[1], 0))
                elif sep == " " and upper[0] >= fw:
                    # 숨은 공백(pytmux-948) — 꽉 찬 윗행 뒤 공백은 화면에 없다. 셀 = 아랫행 글 시작 칸 · 폭 0
                    # (Claude 가 그 공백에 선 커서를 그리는 자리). 이 행의 폭은 그 공백만큼 넓다(wrap-ansi 셈).
                    folds.append((len(clusters), " ", prev[0]))
                    clusters.append(" ")
                    cells.append((ri, origin, 0))
                    hidden = 1
                elif sep == " " and upper[3] is not None:
                    folds.append((upper[3], " ", prev[0]))   # 커서가 되살린 끝 공백이 곧 접힌 공백
                elif sep == " ":
                    folds.append((len(clusters), " ", prev[0]))
                    clusters.append(" ")
                    cells.append((prev[0], prev[1], 1))
                else:
                    if _fold_is_ambiguous(line, col_at, starts, p, e, upper, fw, origin):
                        ambig.append(len(clusters))     # 숨은 공백일 수도 있다(pytmux-950)
                    folds.append((len(clusters), "", prev[0]))
        first = len(clusters)
        if p < e:
            # 묶음 경계 = 군집 시작 오프셋. 잘라 낸 자리(p)가 군집 한가운데여도 글은 그대로
            # 이어지게 p 를 첫 경계로 둔다 — `"".join(clusters)` 가 종전 글과 글자 단위로 같다.
            bounds = [p] + sorted(o for o in starts if p < o < e) + [e]
            for u, v in zip(bounds, bounds[1:]):
                clusters.append(line[u:v])
                cells.append((ri, col_at[u], col_at[v] - col_at[u]))
            start_col, end_col = col_at[p], col_at[e]
        else:
            start_col = end_col = origin
        restored = None
        if ri == cy and cx > end_col:
            # 커서 줄 끝 공백 복원: 커서가 보이는 글 끝보다 오른쪽이면 그 사이는 공백이다.
            for c in range(end_col, cx):
                clusters.append(" ")
                cells.append((ri, c, 1))
            end_col = cx
            restored = len(clusters) - 1
        spans[ri] = (first, len(clusters), start_col, end_col)
        prev = (ri, end_col)
        upper = _fold_upper(clusters, cells, first, end_col - origin + hidden, restored)
    text = "".join(clusters)
    if _INPUT_PLACEHOLDER_RE.match(text.strip()):
        # 큐 대기 플레이스홀더("Press up to edit queued messages")는 실제 입력이 아니므로
        # 작성창에 시드하지 않는다 — 라이브 입력칸은 실제로 비어 있다(빈 시드 = "").
        cur = 0 if cy is not None else None
        if cur is None:
            lossy.add(LOSSY_CURSOR_OFF)
        return InputMap("", (), (), cur, frozenset(lossy))
    cursor = None
    if cy is not None:
        first, end, _sc, end_col = spans[cy]
        for i in range(first, end):
            _r, c, w = cells[i]
            if c <= cx < c + w:
                cursor = i
                break
        else:
            if cx == end_col:
                cursor = end
    if cursor is None:
        lossy.add(LOSSY_CURSOR_OFF)
    if _PASTE_PLACEHOLDER_RE.search(text):
        lossy.add(LOSSY_PLACEHOLDER)
    if "\t" in text:
        lossy.add(LOSSY_TAB)
    return InputMap(text, tuple(clusters), tuple(cells), cursor, frozenset(lossy),
                    tuple(folds), frozenset(ambig))


def _drawn_cols(row) -> int:
    """행에 **그려진** 폭(칸) — 끝 공백을 뺀 마지막 글자 다음 열. 입력박스 위 경계 행(구획선 ·
    `╭─╮`)이 패널 폭을 끝까지 덮으므로 그 행에서 패널 폭을 읽는다(pytmux-942)."""
    line, col_at, _starts, _rev = _row_grid(row)
    n = len(line.rstrip())
    return col_at[n] if n else 0


def _fold_upper(clusters, cells, first, width, restored):
    """방금 끝난 행의 접힘 재료 — `(글 폭, 마지막 묶음 폭, 마지막 낱말 폭, 되살린 끝 공백 인덱스)`.
    마지막 낱말은 공백·개행을 만날 때까지 **앞 행으로도** 거슬러 센다 — 칸으로 잘려(`""` 접힘 · 단말 wrap)
    넘어온 긴 낱말은 사이 묶음이 없어 그대로 이어진다(pytmux-948 — 자름과 숨은 공백을 낱말 길이로 가른다)."""
    end = len(clusters)
    last_w = cells[end - 1][2] if end > first else 0
    word = 0
    k = end - 1
    while k >= 0 and clusters[k] not in (" ", "\n"):
        word += cells[k][2]
        k -= 1
    return (width, last_w, word, restored)


def _fold_args(line, col_at, starts, p, e, upper, width, origin):
    """`fold_join`·`fold_ambiguous` 의 인자 — 볼 것이 없으면 None(진짜 줄바꿈)."""
    if upper is None or width <= 0 or p >= e:
        return None
    if col_at[p] != origin:
        return None             # 정렬 열 밖에서 시작한다 — 접힌 행은 늘 글 시작 열에서 시작한다
    nxt = min((o for o in starts if p < o <= e), default=e)
    first_w = col_at[nxt] - col_at[p]
    sp = line.find(" ", p, e)
    word = col_at[sp if sp >= 0 else e] - col_at[p]
    return upper[0], upper[1], upper[2], word, first_w, width


def _fold_between(line, col_at, starts, p, e, upper, width, origin):
    """윗행(`upper` — `_fold_upper`)과 지금 행(`line[p:e]`) 사이를 `fold_join` 으로 가른다."""
    a = _fold_args(line, col_at, starts, p, e, upper, width, origin)
    return None if a is None else fold_join(*a)


def _fold_is_ambiguous(line, col_at, starts, p, e, upper, width, origin) -> bool:
    """그 `""` 읽기가 숨은 공백일 수도 있나(pytmux-950 · `fold_ambiguous`)."""
    a = _fold_args(line, col_at, starts, p, e, upper, width, origin)
    return a is not None and fold_ambiguous(*a)


def claude_input_box(lines, wrap=(), cursor_y=None):
    """패널 화면 행 문자열 목록에서 라이브 입력박스의 현재 텍스트를 추출(best-effort).

    lines: 패널 콘텐츠 행 문자열(위→아래). wrap: 서버 `screen` 프레임의 `wrap` 그대로 —
    자동 줄바꿈으로 **다음 행으로 넘어가는** 행 인덱스 집합. 그 다음 행은 **개행 없이**
    이어 붙인다(한 논리 줄). cursor_y: 하드웨어 커서 행(있으면 그 행이 입력박스 안이므로
    앵커로 쓴다). 반환: 입력 텍스트(빈 박스면 ""), 입력박스를 못 찾으면 None.

    `claude_input_map` 의 얇은 껍질이다(pytmux-852) — 커서 열을 안 주므로 줄 끝 공백
    복원도 커서 인덱스도 없다. ⚠ wrap 규약은 pytmux-852 에서 서버 규약으로 고쳤다 — 종전엔
    「윗행에 붙는 행」으로 읽어 서버 값과 한 칸 어긋났다."""
    return claude_input_map(
        lines, wrap, None if cursor_y is None else (None, cursor_y)).text


# ---- 자동 /compact 억제: Claude 가 사용자에게 질문/선택을 요청 중인지(요청) ----
# 화면이 질문으로 끝나면(=사용자 답을 기다리는 중) 자동 /compact 를 넣지 않는다 —
# 답하기 전에 압축하면 진행 중 상호작용을 끊거나(선택지 사라짐) 무의미하다. 두 신호:
#   ① 대화형 선택 박스(❯ 선택자 + "1." 류 번호 옵션) — 권한 확인·옵션 선택 등
#   ② 입력박스("> ")·footer 힌트를 제외한 마지막 본문 줄이 물음표로 끝남
_CHOICE_RE = re.compile(r"❯\s*\d+[.)]\s")
_FOOTER_HINT_RE = re.compile(
    r"for shortcuts|/help|shift\s*\+\s*tab|esc to|ctrl\s*\+", re.I)


def claude_awaiting_answer(text: str) -> bool:
    """Claude 화면이 사용자 답변을 기다리는 질문/선택으로 끝나면 True(best-effort).
    자동 /compact 가 질문 직후 끼어드는 것을 막는 가드(요청). 보수적으로 잡는다 —
    오탐이어도 자동 /compact 한 번을 건너뛸 뿐이다."""
    text = text or ""
    # ① 대화형 선택 박스 — ❯ + 번호 옵션. 가장 확실한 '답 대기' 신호.
    if _CHOICE_RE.search(text):
        return True
    # ② 입력박스·footer 힌트·글리프·빈 줄을 아래에서부터 건너뛴 첫 본문 줄을 본다.
    for line in reversed(text.splitlines()):
        s = line.strip().strip("│|").strip()
        if not s or s.startswith(">"):            # 빈 줄 / 라이브 입력박스
            continue
        if _FOOTER_HINT_RE.search(s):             # footer 힌트 줄
            continue
        if not any(c.isalnum() for c in s):       # 글리프/구분선만
            continue
        return s.endswith("?") or s.endswith("？")   # ASCII/전각 물음표
    return False


# F3 벡터 2 완화(2026-07-25b 후속): 화면 텍스트에는 Claude **모델이 출력한 임의
# 텍스트**가 섞이므로, 본문 어디서든 "bypass permissions" 를 그리면 스크래퍼가 그대로
# 믿는다. 한도 배너(옵션 A/B)와 달리 권한모드 footer 는 **진짜로 화면 아래쪽**에만
# 그려지므로, 여기서는 검수가 지적한 "진짜 앵커는 행 위치" 가 성립한다 → 행위에 쓰는
# 판정은 footer tail 로 좁힌다. 비어 있지 않은 마지막 줄들만 보므로(하단 패딩 무시)
# 좁은 폭·긴 footer 에도 견딘다.
# 창 크기 3줄의 근거(실측): 실 화면 픽스처 12종은 **마지막 비어있지 않은 1줄**만 봐도
# 전부 같은 판정이 나온다(권한모드 footer 가 항상 마지막 줄) — 그런데 좁은 폭에서는
# footer 가 줄바꿈돼 모드명이 마지막 줄이 아니게 되므로(모바일 폭 회귀 전례) 여유 2줄을
# 둔다. **남는 한계(정직하게)**: 위조 줄이 입력박스 바로 위(=창 안)에 오면 여전히 창에
# 들어온다. 이 완화는 위조를 **불가능**하게 만드는 게 아니라 "화면 아무 곳"에서 "footer
# 직전 3줄"로 좁혀 비용을 올리는 것이다(in-band 방어의 원리적 한계 — F3 설계문서 §2).
_FOOTER_TAIL_LINES = 3


def footer_tail(text: str, lines: int = _FOOTER_TAIL_LINES) -> str:
    """화면 아래쪽 **비어 있지 않은 마지막 N줄**(= footer 후보 영역)만 반환."""
    src = [ln for ln in (text or "").splitlines() if ln.strip()]
    return "\n".join(src[-lines:])


def claude_perm_mode(text: str, *, anchored: bool = False):
    """Claude Code idle 권한모드 footer 에서 현재 권한모드를 best-effort 추정.

    반환:
      "auto"    — 진짜 auto 모드("auto mode on"): 모든 동작을 분류기 안전검사 후
                  자동 수락. acceptEdits 와 **다른** 모드다(Claude Code v2.1.x).
      "accept"  — acceptEdits("accept edits on" / 구버전 "auto-accept edits on"):
                  파일 편집·기본 FS 명령만 자동 수락(다른 Bash·네트워크는 확인).
      "bypass"  — 권한 우회("bypass permissions"). 명시적·위험 모드라 건드리지 않음.
      "plan"    — 플랜 모드("plan mode on")
      "default" — 일반 모드(footer 는 보이나 위 어느 것도 아님)
      None      — 권한모드 footer 신호가 안 보임(판정 불가)

    주의: acceptEdits 와 auto 는 **둘 다 ⏵⏵ 글리프**를 쓴다(공식 permission-modes
    문서). 그래서 글리프가 아니라 **문구**("auto mode" vs "accept edits")로만 가른다 —
    예전엔 ⏵⏵·"accept edits on" 을 모두 auto 로 봐, 새 세션이 acceptEdits 에서 멈춰
    진짜 auto 까지 못 가던 버그가 있었다(제보). 버전이 footer 문구를 바꾸면
    가장 먼저 손볼 곳이다(claude_state 와 같은 footer 를 본다).

    anchored=True 면 **footer 영역(비어 있지 않은 마지막 줄들)만** 본다 — 본문에 위조
    footer 를 그려 권한모드 판정을 흔드는 것(F3 벡터 2)을 막는다. 행위를 바꾸는 소비자
    (_drive_perm_mode 의 shift+tab 폐루프·bypass 관측 sticky)는 반드시 anchored 로
    부른다. 위조가 아니라도 본문 스캔은 오탐원이다(Claude 가 권한모드를 *설명*하는
    출력·소스 리터럴)."""
    if anchored:
        text = footer_tail(text)
    low = text.lower()
    # 명시적 권한모드 문구부터 판정한다(모드명은 footer 줄 앞쪽이라 좁은 폭(모바일)
    # 에서 뒤가 잘려도 살아남는다). ⏵⏵ 글리프는 auto·accept 공용이라 단독 신호로 안 쓴다.
    if "bypass permissions" in low:
        return "bypass"
    if "auto mode" in low:                 # 진짜 auto(모든 동작 자동, 분류기 검사)
        return "auto"
    if "accept edits" in low or "auto-accept" in low:   # acceptEdits(편집만)
        return "accept"
    if "plan mode" in low or "⏸" in text:
        return "plan"
    # 글리프가 없으면 default(일반) 모드 후보. 실제 Claude default 모드는 권한 글리프
    # 없이 입력 힌트("? for shortcuts" / "/help for help")만 그린다(claude_state 의
    # idle 신호와 동일). 이전엔 default 신호로 "shift+tab to cycle" 만 봤는데 — 실제
    # default footer 엔 그 문구가 없어서 — None 을 반환했고, 그 결과 default→auto
    # 자동전환(_maybe_auto_mode)이 시작조차 못 했다(폭 무관한 근본 버그였지만, 좁은
    # 폭 모바일에서 auto/plan 글리프 footer 마저 안 보일 때 특히 두드러졌다). idle
    # 입력 힌트가 보이면 default 로 판정해 자동전환 폐루프가 시작되게 한다.
    if ("shift+tab to" in low or "mode on (shift" in low
            or "? for shortcuts" in low or "for shortcuts" in low
            or "/help for help" in low):
        return "default"
    return None


# ---- /usage 리셋 표기 → 절대 시각(epoch) 파서 ----
# /usage 패널·footer 인라인이 주는 **리셋 표기 문자열**("6:59pm (Asia/Seoul)" ·
# "Jun 13 at 3am (Asia/Seoul)")을 epoch 로 바꾼다 — 토큰 팝업이 ① 리셋까지 남은
# 시간 표시 ② 현재 5h/주간 창 구간 역산(창 시작 = 리셋 - 5h/7일)에 쓴다.
_RESET_MD_RE = re.compile(
    r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+(\d{1,2})"
    r"(?:\s+at\s+(\d{1,2})(?::(\d{2}))?\s*([ap]m)?)?", re.I)
_MONTHS = {"jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
           "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12}


def parse_reset_ts(reset, now: "_dt.datetime | None" = None):
    """`/usage` 리셋 표기 문자열을 epoch 초(float)로 변환한다(못 읽으면 None).

    실측 표기 형태(옛 parse_usage 가 긁던 그대로): 세션 "6:59pm (Asia/Seoul)" ·
    "7pm (Asia/Seoul)", 주간 "Jun 13 at 3am (Asia/Seoul)", 드물게 24시간 "14:30".
    표기 타임존은 이 머신 로컬과 같다고 가정한다 — 실측은 같은 머신에서 띄운
    claude(그림자 프로브/인패널)의 표기라 로컬 타임존으로 그려진다.

    해석 규약: 월·일이 있으면 그 달력일(200일 넘게 지난 월일이면 내년 — 12월 말
    실측의 'Jan 2' 연도 롤오버). **약간 지난** 월일은 그대로 과거를 돌려줘 호출부가
    stale 실측을 판단하게 한다(내년으로 잘못 점프하지 않음). 시각만 있으면 지금
    이후 가장 가까운 그 시각(지났으면 다음날)."""
    text = reset or ""
    now = now or _dt.datetime.now()
    m = _RESET_MD_RE.search(text)
    if m and m.group(2):
        month = _MONTHS[m.group(1).lower()[:3]]
        day = int(m.group(2))
        hour = minute = 0
        if m.group(3):
            hour = int(m.group(3))
            minute = int(m.group(4) or 0)
            ap = (m.group(5) or "").lower()
            if ap == "pm" and hour != 12:
                hour += 12
            if ap == "am" and hour == 12:
                hour = 0
        if hour > 23 or minute > 59:
            return None
        try:
            target = now.replace(month=month, day=day, hour=hour,
                                 minute=minute, second=0, microsecond=0)
        except ValueError:
            return None                      # 잘못된 월일(예: Feb 30)
        if (now - target).days > 200:        # 한참 지난 월일 → 내년(연도 롤오버)
            try:
                target = target.replace(year=now.year + 1)
            except ValueError:
                return None                  # 내년에 없는 날(2/29)
        return target.timestamp()
    m = _RESET_RE12.search(text)
    if m:
        hour = int(m.group(1))
        minute = int(m.group(2) or 0)
        ap = m.group(3).lower()
        if ap == "pm" and hour != 12:
            hour += 12
        if ap == "am" and hour == 12:
            hour = 0
    else:
        m = _RESET_RE24.search(text)
        if not m:
            return None
        hour, minute = int(m.group(1)), int(m.group(2))
    if hour > 23 or minute > 59:
        return None
    target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if target <= now:
        target += _dt.timedelta(days=1)      # 지난 시각 → 다음날 그 시각
    return target.timestamp()


# ---- M16: PTY 밖 에스컬레이션 훅 — status 전이 → (event, env) (§8) ----
# 클라(PytmuxApp)가 status 마다 호출한다. 이미 송신되는 신호(활성패널 limit)의
# **상승 에지에서만** 1회 발화하도록 (event, env)
# 목록을 계산하고 prev(가변 dict)를 갱신한다. PytmuxApp 은 import 불가(함수 내부
# 정의)라 여기 모듈 함수로 빼서 단위 테스트가 가능하게 한다(alert-bell 전이 패턴과 동형).
def saver_hook_events(prev: dict, msg: dict) -> list:
    """status 전이에서 발화할 [(event, env_dict), …] 을 계산하고 prev 를 갱신한다.

    prev 키: limit(bool). 상승 에지(False→True)에서만
    이벤트를 낸다 — 같은 화면을 여러 프레임 봐도 중복 발화하지 않는다(§5.6). env 는
    사용자 훅 셸 명령이 참조할 PYTMUX_* 컨텍스트. 계정은 별칭(claude_account)만 —
    원문 이메일은 싣지 않는다."""
    events = []
    acct = msg.get("claude_account") or ""

    # (`claude-auto-armed` 는 걷었다 — 그 재료인 자동재개 예약이 pytmux-526 에서
    #  사라졌다. 한도 뒤 이어 가기는 CLI 가 하고, 그 순간은 CLI 의 Notification 훅
    #  `quota_auto_resume_*` 가 알린다.)
    apid = msg.get("active_pane")
    astate = None
    for e in msg.get("panes_claude", []):
        if e.get("id") == apid:
            astate = e.get("claude")
            break
    is_limit = (astate == "limit")
    if is_limit and not prev.get("limit"):
        events.append(("claude-limit", {
            "PYTMUX_HOOK_EVENT": "claude-limit", "PYTMUX_ACCOUNT": acct}))
    prev["limit"] = is_limit
    return events
