"""claude-resume 플러그인 — 이 머신의 Claude Code 세션 목록을 보여주고, 하나를 골라
Enter 하면 새 탭을 열어 그 세션을 리줌한다(사용자 요청 2026-06-18, HANDOFF §10-F).

구성(다른 플러그인과 동일한 계약):
  - `__init__.py` : 코어와의 계약(명령 메타·디스패치·메시지/요청 핸들러). 가벼움.
  - `sessions.py` : 세션 열거(순수 로직 — textual 무관, 서버에서 import).
  - `screen.py`   : 리줌 피커 모달(textual). 클라에서 실제로 열 때 지연 import.

흐름: 클라 `claude-resume` 명령 → 서버에 `claude_list_sessions` 요청 → 서버가
`sessions.list_sessions()`(이 머신 ~/.claude/projects 전체)로 회신 → 클라가 피커를 연다.
행 선택+Enter → 서버에 `claude_resume_session`(session_id·cwd) → 서버가 그 cwd 로 새 탭을
열고(`new_window`) 새 패널 셸에 `claude --resume <id>` 를 주입(Enter 포함)한 뒤 방송한다.
세션 파일이 서버 측에 있으므로 열거·리줌을 **서버에서** 수행한다(remote-attach 안전 +
새 탭 패널 id race 회피).

(종전 «디렉토리를 지우면 조용히 사라진다» delete-to-disable 계약은 플러그인 개념과 함께 걷혔다 — pytmux-812). 무게: 이 모듈은 textual 을 최상단 import 하지 않는다(서버도 읽음)."""
from __future__ import annotations

import re

from pytmuxlib import i18n

# 명령·무인자·선택지·메뉴 줄은 정적 표 `pytmuxlib/tooltable.py` 에 있다(pytmux-807 S08).
from pytmuxlib.tooltable import TOOL_COMMANDS_CLAUDE_RESUME as COMMANDS  # noqa: E402
_ALIASES = ("claude-resume", "claude-sessions", "cr")

# 세션 id 위생 — 셸로 주입하므로 영숫자/.-_ 만 허용(uuid 형식). 그 외면 리줌 거부.
_ID_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
# 피커에 보일 최대 세션 수(아주 오래된 세션까지 무한정 나열하지 않게). 최신순 상위 N.
_LIST_LIMIT = 300


_FLAG_ONLY = {"--dangerously-skip-permissions", "--allow-dangerously-skip-permissions"}
_FLAG_VALUE = {"--permission-mode", "--model", "--effort"}
_ARG_OK = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:\[\]-]*")


def resume_session_id(value):
    sid = value.strip() if isinstance(value, str) else ""
    return sid if _ID_OK.fullmatch(sid) else None


def sanitize_resume_args(args):
    """원래 argv 와 저장 파일에 같은 플래그·값 규칙을 적용한다."""
    if not isinstance(args, (list, tuple)):
        return []
    out = []
    i = 0
    while i < len(args):
        arg = args[i]
        i += 1
        if not isinstance(arg, str):
            continue
        if arg == "--":
            break
        flag, sep, value = arg.partition("=")
        if flag in _FLAG_ONLY and not sep:
            out.append(flag)
        elif flag in _FLAG_VALUE:
            if not sep and i < len(args):
                value = args[i]
                if isinstance(value, str) and not value.startswith("--"):
                    i += 1
            if isinstance(value, str) and _ARG_OK.fullmatch(value):
                out.extend((flag, value))
    return out


def resume_command(session_id, enter: str = "\r", *, args=()):
    """검증된 ID 와 옵션으로 패널 셸에 보낼 리줌 명령을 만든다."""
    sid = resume_session_id(session_id)
    if sid is None:
        return None
    tokens = ["claude", "--resume", sid]
    for arg in sanitize_resume_args(args):
        # zsh 는 대괄호를 글롭으로 해석한다. 값 문법이 따옴표 내부의 치환도 차단한다.
        tokens.append(f'"{arg}"' if "[" in arg or "]" in arg else arg)
    return " ".join(tokens) + enter


# cmd.<name> 번역 — ko 는 도구 표 줄(COMMANDS)에서 자동 시드(원본=ko), en 보강 + 피커 화면 문자열.
i18n.register({
    "ko": dict(
        [(f"cmd.{n}", d) for n, d, *_ in COMMANDS]
        + [("cresume.title", "Claude 세션 리줌"),
           ("cresume.none", "(이 머신에 리줌할 세션이 없습니다)"),
           ("cresume.hint", "↑↓ 이동 · Enter 새 탭에서 리줌 · Esc 닫기"),
           ("cresume.opening", "새 탭에서 세션 리줌: {title}")]),
    "en": {
        "cmd.claude-resume": "List this machine's Claude Code sessions — ↑↓ browse · "
                             "Enter resume in a new tab (alias claude-sessions·cr)",
        "cresume.title": "Resume Claude session",
        "cresume.none": "(no resumable sessions on this machine)",
        "cresume.hint": "↑↓ move · Enter resume in new tab · Esc close",
        "cresume.opening": "Resuming in new tab: {title}",
    },
})


# ---- 정본 클라 측(pytmux-811 S12) — `clientfeatures.FeatureAppMixin` 이 부른다 ----
def init_client(app):
    """세울 상태가 없다 — 진입점은 앱 클래스의 메서드다(`request_claude_sessions`)."""


def request_claude_sessions(app):
    """피커를 여는 진입점 — 명령/메뉴가 호출한다. 서버에 목록을 요청하고, 응답
    (t==claude_sessions)이 오면 handle_message 가 화면을 연다."""
    app._want_claude_sessions = True
    app.send_cmd("claude_list_sessions")


NAME = "claude-resume"


# ---- 클라이언트 측 ----
def handle_command(app, c, args):
    if c in _ALIASES:
        app.request_claude_sessions()
        return True
    return False


def handle_message(app, msg):
    if msg.get("t") == "claude_sessions":
        if not getattr(app, "_want_claude_sessions", False):
            return True                 # 요청 안 했는데 온 응답은 무시(방어)
        app._want_claude_sessions = False
        from .screen import ClaudeResumeScreen
        app.push_screen(ClaudeResumeScreen(msg.get("sessions") or []))
        return True
    return False


# ---- 서버 측 ----
def handle_server_request(server, sess, action, msg):
    if action == "claude_list_sessions":
        # ★ **executor 로** 나간다. 이 훑기는 `~/.claude/projects` 의 jsonl 을 전부
        #   읽어 이 머신에서 실측 **5.5초**다(세션 300개) — 루프에서 하면 그 동안
        #   모든 패널의 출력이 멎는다(단일 스레드 asyncio). 종전에는 그대로 루프에서
        #   했고, 증상이 "리줌 목록을 열면 pytmux 가 잠깐 먹통"이라 원인이 이 훅으로
        #   안 보였다(2026-08-02 화면 스펙을 붙이며 시간을 재다 드러났다).
        return _list_sessions()
    if action == "claude_resume_session":
        _resume(server, sess, msg.get("session_id"), msg.get("cwd"))
        return None
    return None


def _list_sessions():
    import asyncio
    from . import sessions
    return asyncio.get_event_loop().run_in_executor(
        None, lambda: {"t": "claude_sessions",
                       "sessions": sessions.list_sessions(limit=_LIST_LIMIT)})


def _resume(server, sess, session_id, cwd):
    """그 세션의 원래 디렉토리에서 새 탭을 열고 리줌 명령을 주입한다. 했으면 True.

    **정본과 네이티브 클라가 같이 부른다** — 한쪽만 고치면 "GUI 에서만 cd 가 안
    된다" 같은 것이 생긴다(사용자 결정: cd 후 리줌)."""
    cmd = resume_command(session_id)
    if cmd is None:
        return False                    # 위생 실패 — 아무것도 안 함
    server.new_window(sess, path=cwd)
    win = sess.active_window
    pane = win.active_pane if win else None
    try:
        if pane is not None and pane.pty is not None:
            pane.pty.write(cmd.encode("utf-8"))
    except OSError:
        pass
    # 새 탭이 보이도록 세션 전 클라에 전체 동기화 방송.
    server._broadcast_session(sess)
    return True


# ---- 서버 측: 화면 스펙(Tier C) ----
#
# 정본은 위 `handle_message` 에서 자기 Textual 피커를 띄운다. 네이티브 클라는
# 파이썬을 못 읽으므로 **무엇을 그릴지**를 스펙으로 준다 — 목록의 자료도 리줌하는
# 손도 위와 **같은 함수**라, 두 클라에서 다른 세션이 보이거나 다른 디렉토리에서
# 열릴 자리가 없다.
def plugin_screen(server, sess, req):
    do = req.get("do")
    # ⛔ `req.get("state") or {}` 가 아니다 — **빈 보관함은 거짓**이라 그렇게 적으면 아직
    #   아무것도 안 담긴 연결의 보관함을 버리고 새 dict 에 목록의 cwd·제목을 적는다. 그러면
    #   고른 세션이 **원래 디렉토리가 아닌 데서** 열리고(cwd 를 못 찾는다) 안내의 제목도 빈다.
    #   칸이 아예 없을 때만 새로 만든다(상태 없는 호출 — 종전과 같다).
    state = req.get("state")
    if state is None:
        state = {}
    if do == "open":
        if req.get("name") not in _ALIASES:
            return None                 # 내 이름이 아니다
        return _open_spec(state)
    if req.get("id") != "claude-resume":
        return None
    if do == "resume":
        sid = str(req.get("input") or "")
        mine = state.get("claude-resume") or {}
        # cwd 는 **목록을 만들 때 적어 둔 것**을 쓴다(그 클라의 화면 상태 —
        # 설계 Tier C · P5). 여기서 다시 훑으면 수백 개 jsonl 을 두 번 읽는다.
        cwd = (mine.get("cwds") or {}).get(sid)
        _resume(server, sess, sid, cwd)
        # ★ 정본 `_resume` 은 고른 뒤 「새 탭에서 세션 리줌: …」 안내를 띄운다(pytmux-614).
        #   종전 GUI 길은 아무 말 없이 닫혀, 새 탭이 뜰 때까지 무엇이 일어나는지 몰랐다.
        #   서버발 글이라 키+재료로 싣는다(클라가 제 로케일로 짓는다).
        title = str((mine.get("titles") or {}).get(sid) or "")
        # ⚠ 재료(`carried`)를 **실제로 싣는다**(pytmux-1046). 종전에는 `phrase` 를 불러 놓고
        #   돌려받은 재료를 버려, 서버 글 게이트는 «실린다» 로 세는데(호출을 소스에서 긁는다)
        #   영어 GUI 에는 한국어가 떴다 — `key`+`kw` 는 정본 클라만 읽는다.
        text, carried = i18n.phrase("cresume.opening", title=title)
        return [{"t": "plugin_screen_close", "id": "claude-resume"},
                {"t": "notice", "sev": "info", "key": "cresume.opening",
                 "kw": {"title": title}, "text": text, "i18n": {"text": carried}}]
    if do == "close":
        return {"t": "plugin_screen_close", "id": "claude-resume"}
    return None


async def _open_spec(state):
    """세션 목록 스펙. 훑기는 **executor 로** 나간다 — `~/.claude/projects` 전체를
    읽는 일이라 루프에서 하면 그동안 모든 패널이 멎는다."""
    import time
    found = (await _list_sessions())["sessions"]
    # 고른 줄로 리줌할 때 쓸 cwd 를 적어 둔다(위 `resume` 주석).
    mine = state.setdefault("claude-resume", {})
    mine["cwds"] = {s["id"]: s.get("cwd") for s in found}
    # 「여는 중」 안내에 쓸 제목도 같이(정본 `cresume.opening` 의 `title`).
    mine["titles"] = {s["id"]: s.get("title", "") for s in found}

    def when(mtime):
        try:
            return time.strftime("%m-%d %H:%M", time.localtime(mtime or 0))
        except (ValueError, OSError, TypeError):
            return ""

    return {
        "t": "plugin_screen", "id": "claude-resume", "kind": "list",
        # ⚠ 손으로 적으면 게이트가 못 본다(2026-08-02o) — 카탈로그가 곧 영어 표다.
        "title": i18n.t("cresume.title"),
        "hint": i18n.t("cresume.hint"),
        # `key` 는 그 줄의 **뜻**(세션 id)이다 — 자리로 가리키면 목록이 바뀔 때
        # 엉뚱한 세션이 열린다.
        # ★ 칸 차례는 정본 줄(`ClaudeResumeScreen._row`)과 같다 — `시각 · 프로젝트 · 제목`
        #   (pytmux-614). 제목이 없으면 정본처럼 빈 칸이다(id 로 대신하지 않는다).
        "rows": [{"key": s["id"], "label": when(s.get("mtime")),
                  "cols": [s.get("project") or "", s.get("title") or ""]}
                 for s in found],
        "selected": 0,
        "keys": {"enter": "resume"},
        "note": "" if found else i18n.t("cresume.none"),
    }
