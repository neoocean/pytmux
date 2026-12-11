"""명령 한 줄 → **서버 액션 + 인자**의 규칙 한 벌 — UI 무의존(rich/textual 을 안 읽는다).

# 왜 여기인가 (pytmux-35 의 본줄기)

팔레트에 보이는데 눌러도 안 먹는 줄이 열여덟 있었다. 뿌리는 네이티브 클라가 플러그인
명령을 **전부** `plugin_open`("화면을 다오")으로 보낸다는 것이고, 리포트가 나눈 처방 셋
중 *"가장 옳은 길"* 로 적은 것이 **서버가 플러그인 명령을 직접 받는 것**이었다.

그런데 그 길에는 걸림돌이 하나 있었다: 명령을 액션으로 옮기는 규칙이 **정본 클라 안에**
있었다(`handle_command` 의 `elif` 사슬). 그 안에는 액션 이름뿐 아니라

- **인자 칸 이름**이 액션마다 다르다는 사실(`value` · `msg` · `name` · `sub`+`arg`)과
- **인자 파싱**(3-state `corruption|idle|off`, `strict|weak|off`, on/off)

이 함께 들어 있다. 이것을 클라(네이티브)가 알게 하면 그 표가 서버와 갈리고, 갈린 순간
명령은 **조용히 아무 일도 안 한다** — 죽은 명령이 생긴 원인 그대로다.

그래서 규칙을 여기 한 벌로 빼고 **두 소비자**가 같은 것을 쓴다:

- 정본 — `handle_command` 가 이 표로 액션을 얻어 `send_cmd` 한다.
- 서버 — 네이티브 클라가 보낸 `plugin_cmd {name, arg}` 를 받아 같은 표로 풀고
  자기 `server_command` 로 넘긴다.

`cells.py`(자리 규칙)·`statusbadges.py`(표식 규칙)가 먼저 낸 길이고, 이것은 **명령 규칙**
판이다.

# 여기에 무엇을 두지 않나

**화면을 여는 명령은 여기 없다**(`claude-detail`·`turns` …).
그것들은 액션이 아니라 팝업이고, 그 길은 Tier C 화면 스펙이다(pytmux-20). 여기 두면
"서버로 보냈는데 아무 일도 안 나는" 칸이 생긴다. (`model`·`claude-token-log`·`usage-panel`
은 pytmux-884 에서 은퇴했다 — 아래 `RETIRED`.)

**알림이 딸린 것도 없다**(옛 `claude-token-debug` 는 보내고 나서 알림을 띄웠다 —
pytmux-885 에서 은퇴). 알림은 클라의 일이라 이 표가 나를 수 없다.

# 인자에 따라 갈리는 것 (`prompt-clear-queue`)

한 이름이 **화면이기도 하고 액션이기도** 할 수 있다. `prompt-clear-queue` 는 무인자면
큐를 보여 주고(화면), 인자가 있으면 쌓거나 비운다(액션). 그 갈래는 여기서 정한다 —
무인자에 `None` 을 돌려주면 서버가 그대로 **화면 경로**로 넘어간다(`servercmd`
`_cmd_plugin_cmd` 의 3단계). 클라는 어느 쪽인지 몰라도 된다.
"""
from __future__ import annotations

from pytmuxlib.tooltable import onoff


def redraw_arg(args):
    """`claude-auto-redraw` 3-state. corruption/idle/off 명시면 그 모드,
    on→idle, off→off, 무인자/toggle→None(서버가 순환). 빈 선택지("")도 None."""
    s = " ".join(a for a in args if a).lower()
    if any(k in s for k in ("corrupt", "감지", "깨짐")):
        return "corruption"
    if "idle" in s or "완료" in s:
        return "idle"
    v = onoff(args)
    return "idle" if v is True else "off" if v is False else None


def pc_queue_arg(args):
    """`prompt-clear-queue` 의 갈래 — `(액션, 인자)` 이거나 `None`(무인자 = 화면).

    `-c`/`clear`/`--clear` 는 비우기, 그 밖의 말은 그대로 큐에 쌓는다(정본
    `_pc_queue` 와 같은 규칙 — 두 벌이 되면 같은 글자가 클라마다 다른 일을 한다)."""
    if not args:
        return None
    if str(args[0]).lower() in ("-c", "clear", "--clear"):
        return "pc_queue_clear", {}
    return "pc_queue_add", {"cmd": " ".join(args).strip()}


#: 명령 이름(별칭 포함) → `(액션, 인자 만드는 함수)`.
#:
#: 인자 함수는 `args`(낱말 목록)를 받아 **그 액션이 실제로 읽는 칸**의 dict 를 돌려준다 —
#: 칸 이름이 액션마다 다르다는 사실이 이 표의 존재 이유의 절반이다.
_TABLE = {
    ("claude-usage", "usage", "refresh-usage"):
        ("refresh_usage", lambda a: {}),
    # (`claude-token-account` → 코어 표의 `set_claude_account` 는 pytmux-885 에서 은퇴했다 —
    #  아래 `RETIRED`. 액션을 어디가 받든(코어 `_CMD_TABLE` · 플러그인 `server_command`) 이 표가
    #  하는 일은 같다: 이름을 액션과 인자로 옮긴다.)
    ("prompt-clear", "prompt-clear-mode"):
        ("set_prompt_clear", lambda a: {"value": onoff(a)}),
    ("claude-auto-redraw", "auto-redraw"):
        ("set_claude_auto_redraw", lambda a: {"value": redraw_arg(a)}),
    ("claude-auto-yes", "auto-yes"):
        ("set_claude_auto_yes", lambda a: {"value": onoff(a)}),
    ("prompt-clear-message",):
        ("set_prompt_clear_message", lambda a: {"msg": " ".join(a).strip()}),
}

#: 인자에 따라 **액션 자체가 갈리는** 이름. 값은 `args → (액션, 인자) | None` 이고
#: `None` 은 *"이번엔 액션이 아니다"* = 서버가 화면 경로로 넘어간다.
_BRANCH = {
    ("prompt-clear-queue", "pc-queue"): pc_queue_arg,
}

_BY_NAME = {name: spec for names, spec in _TABLE.items() for name in names}
_BY_NAME_BRANCH = {name: fn for names, fn in _BRANCH.items() for name in names}


def to_action(name, args):
    """`(액션, 인자 dict)` — 이 표에 없는 이름이면 `None`.

    ⚠ `None` 은 **"내 것이 아니다"** 이지 실패가 아니다. 부르는 쪽은 다른 길(화면 스펙 ·
    클라 전용 팝업)로 넘어간다.
    """
    args = list(args or [])
    branch = _BY_NAME_BRANCH.get(name)
    if branch is not None:
        return branch(args)
    spec = _BY_NAME.get(name)
    if spec is None:
        return None
    action, mk = spec
    return action, mk(args)


# ── 은퇴한 명령(pytmux-880 · 시나리오 `pytmux/claude_token_tracking_retirement_scenario_2026-12-09`
#    §3.2 · §5.2) ────────────────────────────────────────────────────────────────────────────
#: 이름 → 답할 안내의 i18n 열쇠. 이 이름들은 팔레트·메뉴·`list-commands`·도움말에서 빠지지만
#: **친 사람에게는 안내로 답한다**(한 릴리스 동안 · 그 뒤 스텁을 지우는 일은 따로 이슈로 선다).
#: 답하는 자리가 셋이고 셋 다 이 표 하나를 본다 — 정본 클라(`handle_command`) · 서버
#: (`plugin_cmd` — GUI 가 이 이름을 보낸다) · 헤드리스 CLI(`server_control`). 글이 한 벌이라
#: 두 클라가 같은 문구를 낸다. GUI 는 이 이름 목록을 `client_cmds.json` 의 `retired` 칸으로
#: 받아(픽스처) `base::cmdline::RETIRED_COMMANDS` 와 대조한다.
#: ⚠ 뒤 묶음(B2~B6)이 이름을 더할 때 **안내 열쇠는 그대로 둔다** — 문구가 한 벌이라는 것이
#:   이 표의 계약이다(시나리오 §3.2 「안내 문구는 한 벌이다」).
RETIRED_NOTICE = "ccmsg.retired_usage"
#: 모델 고르개(`model` 과 별칭)의 안내 — pytmux-884(시나리오 §13 Q3)가 그 고르개를 걷었다.
#: 시나리오 §3.2 는 이 셋을 «남긴다» 로 적었지만 §13 Q3 이 고르개를 지웠고, 이름이 여는 곳이
#: 없어졌다. 사용량 문구(`/usage`)는 이 이름을 친 사람에게 엉뚱한 길이라 **갈 곳(`/model`)만
#: 다른 같은 꼴의 한 문장**을 둔다 — 열쇠가 다를 뿐 답하는 자리 셋·표 한 벌은 그대로다.
RETIRED_MODEL_NOTICE = "ccmsg.retired_model"
#: 출력 캡처(REC)·replay 의 안내 — pytmux-930 이 패널 출력 캡처와 그 재생 도구를 걷었다(사용자 지시
#: 2026-12-11: 초기 디버깅용 무손실 기록이 지금은 쓸모없고 정보 노출 위험이 있다). 토큰 문구를 빌리지
#: 않고 **제 문구**를 둔다 — 열쇠가 다를 뿐 답하는 자리 셋·표 한 벌은 그대로다(이 표가 토큰 기능만의
#: 것이 아니게 된 첫 줄들이다).
RETIRED_REC_NOTICE = "ccmsg.retired_rec"
RETIRED = {
    # B1 (pytmux-880) — statusline 다리. 헤드리스 CLI 토글로만 있던 이름이다.
    "claude-statusline-bridge": RETIRED_NOTICE,
    # B2 (pytmux-881) — 리셋 카운트다운 화면(옛 `claude.usageview` 기능 패키지 · 세 모드
    # popup·tab·pane)과 그 별칭 둘. 사용자 config 의 `bind-key … usage-view` 도 여기로 온다.
    "usage-view": RETIRED_NOTICE,
    "token-viewer": RETIRED_NOTICE,
    "usage-clock": RETIRED_NOTICE,
    # B3 (pytmux-882) — 전송 에러 자동 재시도(«계속» 주입) · 세션 종료 토큰 요약 · 토큰 절감
    # 설정 팝업(`claude-settings` — 옛 이름 `token-saver`). 별칭까지 답한다. 그 팝업의 줄 중
    # 남은 셋(`claude-auto-yes`·`claude-auto-redraw`·`prompt-clear`)은 제 명령과 `:settings` 로 간다.
    "auto-retry": RETIRED_NOTICE,
    "retry": RETIRED_NOTICE,
    "auto-token-on-exit": RETIRED_NOTICE,
    "auto-token": RETIRED_NOTICE,
    "token-on-exit": RETIRED_NOTICE,
    "claude-settings": RETIRED_NOTICE,
    "token-saver": RETIRED_NOTICE,
    # B4 (pytmux-883) — 여러 머신 간 토큰 동기화(`claude-token-sync` · 헤드리스 CLI 별칭
    # `claude-tokens-sync`). 하위 명령(status·on·enroll·invite·adopt·now·resync)이 무엇이든 같은
    # 안내다 — 서버는 동기화 서버로 연결을 열지 않는다.
    "claude-token-sync": RETIRED_NOTICE,
    "claude-tokens-sync": RETIRED_NOTICE,
    # B5 (pytmux-884) — 토큰 팝업(`claude-token-log` · 별칭 `token-usage`)과 그 탭을 따로 여는
    # 이름들(기간·세션·머신·경고 이력), 한도 팝업(`usage-panel` · 별칭 `usage-limits`·`limits` ·
    # 판 id `claude-usage-panel`). 경고 이력은 §13 Q4 로 함께 걷었다.
    "claude-token-log": RETIRED_NOTICE,
    "token-usage": RETIRED_NOTICE,
    "claude-token-period": RETIRED_NOTICE,
    "token-period": RETIRED_NOTICE,
    "claude-token-sessions": RETIRED_NOTICE,
    "token-sessions": RETIRED_NOTICE,
    "claude-token-machines": RETIRED_NOTICE,
    "token-machines": RETIRED_NOTICE,
    "claude-warn-history": RETIRED_NOTICE,
    "claude-warns": RETIRED_NOTICE,
    "warn-history": RETIRED_NOTICE,
    "usage-panel": RETIRED_NOTICE,
    "usage-limits": RETIRED_NOTICE,
    "limits": RETIRED_NOTICE,
    "claude-usage-panel": RETIRED_NOTICE,
    # B5 (pytmux-884) — 모델·컨텍스트 고르개(§13 Q3). 모델은 Claude Code 의 `/model` 로 바꾼다.
    "model": RETIRED_MODEL_NOTICE,
    "model-config": RETIRED_MODEL_NOTICE,
    "claude-model": RETIRED_MODEL_NOTICE,
    # B6 (pytmux-885) — 토큰 회계. 활성 패널의 Claude 계정 수동 지정(`claude-token-account` —
    # 시나리오 §13 Q7 이 수동 지정을 없앴다)과 토큰 회계 진단 로그(`claude-token-debug`). 짧은
    # 이름 `token-account`·`token-debug` 는 옛 도움말·README 가 그 이름으로 적어 보였던 것이라 함께
    # 답한다. 계정은 화면에서만 읽고(훅 `claude-limit` 의 `PYTMUX_ACCOUNT`), 토큰은 세지 않는다.
    "claude-token-account": RETIRED_NOTICE,
    "token-account": RETIRED_NOTICE,
    "claude-token-debug": RETIRED_NOTICE,
    "token-debug": RETIRED_NOTICE,
    # pytmux-930 — 출력 캡처(REC) 토글 `capture-output`(별칭 `capture-toggle`)과 캡처 파일을 다시
    # 그리던 `replay`(그 짝 녹화 `record`). 뒤 둘은 헤드리스 CLI 하위 명령(`pytmux replay <파일>`)이
    # 기도 했다 — 그 자리도 같은 글로 답한다(`launcher`). 서버는 캡처 파일을 열지도 만들지도 않는다.
    "capture-output": RETIRED_REC_NOTICE,
    "capture-toggle": RETIRED_REC_NOTICE,
    "replay": RETIRED_REC_NOTICE,
    "record": RETIRED_REC_NOTICE,
}


def retired(name):
    """은퇴한 명령이면 답할 안내의 i18n 열쇠, 아니면 `None`."""
    return RETIRED.get(str(name or "").strip().lower())


def names():
    """이 표가 다루는 이름 전부(오라클이 전수를 재는 데 쓴다).

    갈리는 이름(`_BRANCH`)도 이 표의 것이다 — 무인자일 때 액션이 안 나올 뿐이다."""
    return sorted(set(_BY_NAME) | set(_BY_NAME_BRANCH))
