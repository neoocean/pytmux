"""claude-code 상태줄 표식의 **규칙 한 벌** — UI 무의존(rich/textual 을 안 읽는다).

# 왜 여기인가 (M4 P6 후반)

시계(2026-08-02e)·달력(08-02b)·usage-view(08-02f)가 먼저 간 길이다. 그리는 규칙을 한 벌로
모으고 두 소비자가 **같은 목록**을 받는다:

- 정본(`clientstatus.render_segs`) — 이 목록으로 rich 세그먼트를 만들고 클릭존을 찍는다.
- 네이티브 클라 — 서버가 `plugin_badges` 로 같은 목록을 보낸다(설계 Tier B ③).

이 자리는 **"없는 것을 만든다"가 아니라 "두 벌을 합친다"** 였다. GUI 는 종전에 서버가
보내는 날 필드(`claude_model`·`tok5h_pct`)로 자기가 `opus-5 · 12%/5h` 를 조립했고
(`proto::session::claude_badge`), 정본은 여기서 그보다 자세한 것을 그렸다. 두 벌이 갈려
있었다는 뜻이라, 합치기 전에 **정본 출력의 골든**을 떠서 이 모듈이 그것을 재현하는지부터
잰다(`tests/test_claude_statusbadges.py`).

# 무엇을 돌려주나

표식 목록. 하나는 이렇게 생겼다:

    {"kind": "usage",              # 정본이 클릭존·포커스를 붙이는 데 쓴다
     "text": "12%/5h 사용",         # 짓는 쪽 로케일로 지은 글
     "i18n": {"text": {...}},      # 클라가 **자기 로케일로 다시 지을 재료**(로케일 ⓑ)
     "style": {"bo": 1, "f": "white"},
     "theme": {"b": "secondary"}}

- `kind` 는 넷이다: `model` · `ctx` · `usage` · `warn`(옛 `pending`·`retry` 는 걷혔다). 정본은 이 이름으로 종전의
  클릭존(`_model_zone`·`_usage_zone`·`_warn_zone`)을 그대로 붙인다 — 자리 계산은 여전히
  정본 것이다(**내용·선택은 규칙, 표현은 각 클라** — 설계 §6).
- `zone`(pytmux-928) 은 정본에서 **한 클릭존 · 한 esc 포커스 칸**으로 묶이는 배지들의 이름이다
  (ctx · 한도 = `usage`). 동선의 칸은 `nav` 배지 하나지만 강조는 같은 `zone` 전부를 덮는다.
- 색은 **의미 이름**만 싣는다(`secondary`·`warning`·`error`). 서버가 hex 를 실으면
  서버가 UI 를 알게 된다(설계 §10 위험표).
- **원격 분홍은 안 싣는다.** "지금 원격 탭을 보고 있다"는 그 클라만 아는 상태라 정본이
  자기 색으로 덮는다(REC 배지가 포커스 노랑을 안 싣는 것과 같은 규율).

# 로케일

자리가 있는 글은 `i18n.phrase` 로 **원문 포맷 + 값**을 함께 싣는다. 안 그러면 서버가
지은 한국어가 영어 클라에 그대로 뜬다 — GUI 는 종전에 이 줄을 자기가 조립해 그 문제가
없었으므로, 재료 없이 옮기는 것은 **회귀**다(로케일 ⓑ · 2026-08-02m).
"""
from __future__ import annotations

from pytmuxlib import i18n

#: 사용량·컨텍스트 배지를 누르면 도는 이름 — `:claude-usage` 와 같다(OAuth 사용량 API 를 지금
#: 다시 부른다 · pytmux-884 §13 Q2). 정본 클릭존·esc 동선도 같은 명령을 돈다(`clientstatus`).
REFRESH = "claude-usage"

# 배지 두 벌의 표현 — `(축약 스타일, 의미 색)`. 축약 표기는 서버가 화면 런에 쓰는 것과 같다.
_SEC = ({"bo": 1, "f": "white"}, {"b": "secondary"})
_WARN = ({"bo": 1, "f": "black"}, {"b": "warning"})
_ERR = ({"bo": 1, "f": "white"}, {"b": "error"})


#: 정본의 사용량 클릭존(`clientstatus._usage_zone`) 이름 — 그 존이 덮는 배지(ctx · 한도)에 싣는다.
USAGE_ZONE = "usage"


def _badge(kind, text, st, phrase=None, do=None, nav=False, zone=None):
    style, theme = st
    out = {"kind": kind, "text": text, "style": dict(style), "theme": dict(theme)}
    # `nav` = 정본 esc 모드 **하단 동선**(`client._status_buttons`)에 드는 배지인가(pytmux-604).
    # 정본 동선은 usage·rec 만 담는다(model 은 pytmux-884 에서 빠졌다) — 그 판정을 클라가 `kind` 로 하지 않게 서버가 선언한다.
    if nav:
        out["nav"] = True
    # `zone` = 정본에서 **한 클릭존 · 한 포커스 칸**으로 묶이는 배지들의 이름(pytmux-928).
    # 정본은 ctx 글과 한도 글을 한 세그먼트로 그려 esc «사용량» 포커스가 **둘을 함께** 칠한다
    # (`clientstatus.render_segs` 의 `rest`). 클라는 동선에서 고른 칸(`nav`)과 `zone` 이 같은
    # 배지를 함께 강조한다 — 갈래(`kind`)로 묶음을 짐작하지 않게 서버가 선언한다.
    if zone:
        out["zone"] = zone
    if phrase is not None:
        out["i18n"] = {"text": phrase}
    if do is not None:
        out["do"] = do
    return out


def _limit_badge(fields):
    """5시간(또는 주간 Sonnet) 사용률 배지 하나. 없으면 `?%/5h` 로라도 띄운다.

    ⚠ **비워 두지 않는다**: Claude 를 막 시작해 그림자 `/usage` 가 아직 없으면 두 값이
    모두 `None` 인데, 그때 아무것도 안 그리면 사용자는 "사용량 표시가 없는 클라"를 본다
    (제보 2026-06-18). 값 미상이라도 자리를 잡아 두면 실측이 오는 순간 숫자로 바뀐다.

    5h ↔ 주간 Sonnet 은 **상호배타**다 — Anthropic 이 5h 를 모델 통합으로만 줘서 활성
    모델이 Sonnet 이면 서버가 5h 대신 주간을 채운다(2026-06-16 사용자 결정)."""
    t5 = fields.get("tok5h_pct")
    if isinstance(t5, (int, float)):
        # 주간(전체 모델) % 가 있으면 **같은 배지에** 잇는다(2026-11-30 요청) — 한 배지라
        # 클릭존·esc 동선이 그대로다. 없으면(그림자 /usage 전) 종전 글 그대로.
        tw = fields.get("tok7d_pct")
        if isinstance(tw, (int, float)) and not isinstance(tw, bool):
            return i18n.phrase("claude.limit_used_week", pct=max(0, min(100, int(t5))),
                               wk=max(0, min(100, int(tw))))
        return i18n.phrase("claude.limit_used", pct=max(0, min(100, int(t5))))
    ws = fields.get("week_sonnet_pct")
    if isinstance(ws, (int, float)):
        return i18n.phrase("claude.limit_week_sonnet", pct=max(0, min(100, int(ws))))
    # pytmux-799: 5h 값이 없는데 주간 값은 있다 — 5시간 창이 없는 요금제(OAuth 사용량 API 가
    # `five_hour: null` 을 준다)이거나 5h 가 아직 안 왔다. `?%/5h` 로 두면 값이 영영 안 오는
    # 계정에서 배지가 「미상」에 머문다(제보 2026-12-06) — 아는 값을 보인다.
    tw = fields.get("tok7d_pct")
    if isinstance(tw, (int, float)) and not isinstance(tw, bool):
        return i18n.phrase("claude.limit_week_only", wk=max(0, min(100, int(tw))))
    # 자리가 없는 글이라 재료가 필요 없다(원문이 곧 키 — 로케일 ⓐ).
    return i18n.t("claude.limit_unknown"), None


def _warn_text(fields):
    """경고 배지의 글. 남은 종류(포맷 미인식)는 로케일 판이 있다.

    장기 턴·반복 루프 경고는 pytmux-882(토큰 은퇴 B3)에서 걷었다 — 옛 서버가 그 종류를
    보내면 아래 «종류 미상» 폴백(서버 글 그대로)으로 간다.

    ⚠ `⚠`(U+26A0)는 wcwidth=1 이지만 터미널이 컬러 이모지(2칸)로 그려서 바로 뒤 한 칸이
    둘째 칸에 먹힌다 — 표시용으로만 공백을 하나 더 넣는다(저장값·파서는 원문 그대로).
    제보 2026-06-17."""
    kind = fields.get("claude_warn_kind")
    if kind == "fmt_unknown":
        text, spec = i18n.t("claude.warn_fmt_badge"), None
    else:
        # 종류 미상(구버전 서버)이면 서버 문자열 폴백 — 한국어일 수 있으나 호환 유지.
        text, spec = fields.get("claude_warn") or "", None
    if text.startswith("⚠ "):
        text = "⚠  " + text[2:]
    return f" {text} ", spec


def badges(fields) -> list:
    """상태줄에 붙일 표식 목록. `fields` 는 status 메시지(또는 그와 같은 키의 dict).

    순서가 곧 정본의 종전 순서다: 모델 → 컨텍스트 → 사용량 → 경고. 자리는 각 클라가
    정하지만 **순서는 뜻의 일부**라 여기서 정한다(정본은 왼쪽부터, GUI 는 칩 줄에서
    같은 순서로 그린다)."""
    out = []
    if fields.get("claude_active"):
        model = fields.get("claude_model")
        if model:
            # 모델 이름은 번역하지 않는다 — `opus-5` 는 철자 그 자체다.
            #
            # ⛔ **누르는 자리가 아니다**(pytmux-884 · 시나리오 §13 Q3). 이 배지는 오래
            #   모델·컨텍스트 고르개(정본 토큰 팝업의 `[한도]` 탭 · GUI `usage-panel`)를 열었는데
            #   그 고르개를 지웠다 — 모델은 Claude Code 의 `/model` 로 바꾼다. 그래서 `do` 도
            #   `nav`(esc 하단 동선)도 안 싣는다: 실으면 눌리는 것처럼 보이고 아무 일도 안 나는
            #   칸이 생긴다(pytmux-20 의 규율). 정본도 같은 자리를 누를 수 없다(`clientstatus`).
            out.append(_badge("model", str(model), _SEC))
        # 컨텍스트 사용률(pytmux-923) — 이 패널 화면 footer 에서 읽은 `ctx:N%`(서버
        # `claude_usage` · G3). `ctx` 로 시작할 때만 보인다 — 토큰 폴백(`12k tok`)·배지만
        # 있는 값(`1M ctx`)은 수치가 아니라서 정본도 안 그렸다. 글은 화면에서 읽은 그대로라
        # 번역할 재료가 없다(모델 이름과 같은 자리 — 로케일 ⓐ).
        # 누르면 **사용량 배지와 같은 일**이다 — 정본은 이 글과 한도 글을 **한 클릭존**
        # (`_usage_zone`)으로 묶는다. ⚠ `nav` 는 안 싣는다: 정본 esc 하단 동선의 «사용량»
        # 한 칸이 이 글과 한도 글을 함께 덮으므로, 여기에 또 실으면 GUI 동선에만 칸이 하나 는다.
        # 그 «함께 덮는다» 는 `zone` 이 말한다(pytmux-928) — 한도 배지와 같은 존이다.
        cu = fields.get("claude_usage")
        if isinstance(cu, str) and cu.startswith("ctx"):
            out.append(_badge("ctx", cu, _SEC, do=REFRESH, zone=USAGE_ZONE))
        text, spec = _limit_badge(fields)
        # ★ **누르면 OAuth 사용량 API 를 지금 다시 부른다**(pytmux-884 · 시나리오 §13 Q2).
        #   화면은 안 연다 — 종전 목적지(토큰 팝업 `claude-token-log`)는 은퇴했다. 이름은
        #   `:` 줄의 그 명령(`claude-usage` → 액션 `refresh_usage` · `cmdmap`)이고, 클라는 뜻을
        #   모른 채 서버로 되돌려 보낸다(오버레이의 `do` 와 같은 규약 — 행동은 서버가 정한다).
        out.append(_badge("usage", text, _SEC, spec, do=REFRESH, nav=True, zone=USAGE_ZONE))
    # (전송 에러 자동 재시도 배지 `retry` 는 pytmux-882(토큰 은퇴 B3)에서 걷었다 — 옛 서버가
    #  `claude_retry` 를 실어 보내도 여기서는 읽지 않는다.)
    if fields.get("claude_warn"):
        text, spec = _warn_text(fields)
        out.append(_badge("warn", text, _ERR, spec))
    return out
