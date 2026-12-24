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
은 pytmux-884 에서 은퇴했다.)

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
    # (`claude-token-account` 는 pytmux-885 에서 은퇴했다.)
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


# 출력 캡처와 재생의 옛 이름은 REC 은퇴 안내로 답한다.
RETIRED_REC_NOTICE = "ccmsg.retired_rec"
RETIRED_REC_COMMANDS = {
    "capture-output": RETIRED_REC_NOTICE,
    "capture-toggle": RETIRED_REC_NOTICE,
    "replay": RETIRED_REC_NOTICE,
    "record": RETIRED_REC_NOTICE,
}


# Mdir III 풍 파일 관리자(mdir)의 옛 이름(pytmux-1057) — `mdir` 와 별칭 `m`. 기능이 사라졌어도
# 친 사람은 «왜 안 먹는지» 를 들어야 한다(팔레트·명령줄·키 바인딩·옛 설정이 이 이름을 친다).
RETIRED_MDIR_NOTICE = "ccmsg.retired_mdir"
RETIRED_MDIR_COMMANDS = {
    "mdir": RETIRED_MDIR_NOTICE,
    "m": RETIRED_MDIR_NOTICE,
}

#: 은퇴한 파일 관리자의 **화면 id**(판 · 압축 보기 · 덮어쓰기 물음) → 안내 열쇠. 은퇴 전 판 클라가
#: 그 판을 띄운 채 새 서버에 붙어 `plugin_action` 을 보내면 이 표로 답한다(`retired_screen`).
RETIRED_MDIR_SCREENS = {
    "mdir": RETIRED_MDIR_NOTICE,
    "mdir-arc": RETIRED_MDIR_NOTICE,
    "mdir-ow": RETIRED_MDIR_NOTICE,
}

#: 은퇴한 파일 관리자의 **요청 액션**(옛 정본 클라가 보낸다) → 안내 열쇠. 서버 명령 표에는 줄이
#: 남아 있고(`servercmd._cmd_request_mdir_*`) 그 줄이 이 표로 답한다(`retired_request`).
RETIRED_MDIR_REQUESTS = {
    "request_mdir_list": RETIRED_MDIR_NOTICE,
    "request_mdir_op": RETIRED_MDIR_NOTICE,
    "request_mdir_view": RETIRED_MDIR_NOTICE,
    "request_mdir_arc": RETIRED_MDIR_NOTICE,
}

# 디렉토리별 이름 동기화(namesync)의 옛 이름(pytmux-1056) — 규칙 편집기 `namesync`(별칭 `nsync`)와
# 자동 통일 토글 `namesync-auto`. 기능이 사라졌어도 친 사람은 «왜 안 먹는지» 를 들어야 한다.
RETIRED_NAMESYNC_NOTICE = "ccmsg.retired_namesync"
RETIRED_NAMESYNC_COMMANDS = {
    "namesync": RETIRED_NAMESYNC_NOTICE,
    "nsync": RETIRED_NAMESYNC_NOTICE,
    "namesync-auto": RETIRED_NAMESYNC_NOTICE,
}

#: 은퇴한 규칙 편집기의 **화면 id**(규칙 표 · 규칙 하나를 고치는 폼/물음) → 안내 열쇠. 은퇴 전 판
#: GUI 가 그 판을 띄운 채 새 서버에 붙어 `plugin_action` 을 보내면 이 표로 답한다(`retired_screen`).
RETIRED_NAMESYNC_SCREENS = {
    "namesync": RETIRED_NAMESYNC_NOTICE,
    "namesync-form": RETIRED_NAMESYNC_NOTICE,
}

#: 은퇴한 이름 동기화의 **요청 액션**(옛 정본 클라의 편집기 `namesync_get`·`namesync_set` · 옛 설정
#: 판의 토글 `set_namesync_auto`) → 안내 열쇠. 서버 명령 표에는 줄이 남아 있고 그 줄이 이 표로
#: 답한다(`retired_request`). 실려 온 규칙·값은 읽지 않는다 — 저장된 `namesync_rules` 는 그대로다.
RETIRED_NAMESYNC_REQUESTS = {
    "namesync_get": RETIRED_NAMESYNC_NOTICE,
    "namesync_set": RETIRED_NAMESYNC_NOTICE,
    "set_namesync_auto": RETIRED_NAMESYNC_NOTICE,
}

#: 은퇴한 명령 이름 전부 → 그 이름이 답할 안내의 i18n 열쇠. 은퇴가 늘면 여기에 표를 더한다.
RETIRED_COMMANDS = {**RETIRED_REC_COMMANDS, **RETIRED_MDIR_COMMANDS, **RETIRED_NAMESYNC_COMMANDS}
#: 은퇴한 화면 id 전부 → 안내 열쇠(`retired_screen`).
RETIRED_SCREENS = {**RETIRED_MDIR_SCREENS, **RETIRED_NAMESYNC_SCREENS}
#: 은퇴한 요청 액션 전부 → 안내 열쇠(`retired_request`).
RETIRED_REQUESTS = {**RETIRED_MDIR_REQUESTS, **RETIRED_NAMESYNC_REQUESTS}


def retired(name):
    """은퇴한 명령이면 답할 안내의 i18n 열쇠, 아니면 `None`."""
    return RETIRED_COMMANDS.get(str(name or "").strip().lower())


def retired_screen(screen_id):
    """은퇴한 기능의 화면 id 면 답할 안내의 i18n 열쇠, 아니면 `None`(와이어 값이라 글자만 본다)."""
    if not isinstance(screen_id, str):
        return None
    return RETIRED_SCREENS.get(screen_id)


def retired_request(action):
    """은퇴한 기능의 요청 액션이면 답할 안내의 i18n 열쇠, 아니면 `None`."""
    if not isinstance(action, str):
        return None
    return RETIRED_REQUESTS.get(action)


def names():
    """이 표가 다루는 이름 전부(오라클이 전수를 재는 데 쓴다).

    갈리는 이름(`_BRANCH`)도 이 표의 것이다 — 무인자일 때 액션이 안 나올 뿐이다."""
    return sorted(set(_BY_NAME) | set(_BY_NAME_BRANCH))
