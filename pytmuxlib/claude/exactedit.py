"""Claude 프롬프트 **정확 채널** — `Ctrl+G` 외부 편집기에 pytmux 도우미를 건다(pytmux-857).

# 왜

작성창 인계·적용은 지금 **화면 긁기 + 키 합성**이다(`promptreplace`). 긁기는 줄 끝 공백을
잃고(`rstrip`), 긴 붙여넣기는 `[Pasted text #N]` 자리표시자로만 보이고, 화면 밖으로 넘친
입력은 일부만 보인다. Claude Code 의 `Ctrl+G` 는 프롬프트를 `$VISUAL` 임시 파일로 열고
편집기가 끝나면 그 파일을 다시 읽는다 — 그 편집기 자리에 pytmux 도우미를 세우면 **정확한
논리 버퍼**를 읽고, 백스페이스 없이 **통째로** 바꿀 수 있다.

실측(트래커 문서 `pytmux/claude-prompt-edit-keys-measurement-2026-12-09` §5 · v2.1.337 ·
Windows ConPTY): 임시 파일 `%TEMP%\\claude\\claude-prompt-<UUIDv4>.md`(호출마다 새로, 돌아온
뒤 지운다) · 호출 꼴 = `VISUAL` 을 따옴표를 존중해 나눈 토큰 + 마지막 인자 경로 · 편집기 환경에
`PYTMUX`·`PYTMUX_PANE_REF` 가 그대로 보인다 · 파일 = 정확한 버퍼(UTF-8·BOM 없음·LF·끝 줄바꿈
없음·줄 끝 공백 보존 · 붙여넣기는 **펼쳐져** 있다) · 그대로 끝내면 프롬프트·커서 무변 ·
고쳐 쓰면 정확히 대체(파일이 줄바꿈 «정확히 하나»로 끝나면 그것을 뗀다 — 안 고친 파일도 ·
`exact_helper.claude_reads` · 커서는 버퍼 끝 · 붙여넣기 본문이 그대로면
같은 자리표시자로 다시 접힘) · 종료 코드 ≠ 0 이면 적용 안 함 · 대체는 Ctrl+_ 한 단계 ·
기동 지연 66 ms · 편집기가 도는 동안 패널이 **빈 화면**이 된다(없앨 수 없는 깜빡임).

# 누가 무엇을

- **설정** `claude-edit-exact on|off`(서버 opt `claude_edit_exact` · 기본 off · CLI
  `pytmux cmd claude-edit-exact on|off`). 켜면 **새로 띄우는 패널부터** 셸 환경에
  `VISUAL=<도우미>` · `PYTMUX_REAL_VISUAL=<원래 값>` 을 심는다(:func:`pane_env`). 떠 있는 셸의
  환경은 못 바꾼다 — 그런 패널은 «무장 안 됨» 이고 종전 경로(키 합성)로 간다.
- **클라**가 `{"action": "claude_exact", "op": "read"|"write", "pane", "req", "text"?,
  "expect"?}` 를 보낸다(:func:`start` · `servercmd` 표의 줄). 서버는 일을 걸고 패널에
  `Ctrl+G`(0x07)를 쓴다.
- Claude 가 `$VISUAL` 로 **도우미**(`exact_helper.py`)를 띄운다. 도우미는 자기 패널 참조
  (`PYTMUX_PANE_REF`)와 설치 키 증명으로 서버에 「이 패널에 걸린 일」을 묻는다
  (:data:`REQUEST_TYPE` · :func:`handle_request`) — 읽기면 그대로 끝내고, 쓰기면 파일이
  기대 글과 같을 때만 새 글로 덮는다. 걸린 일이 없으면(사용자가 직접 `Ctrl+G` · Claude 의
  다른 호출자) **원래 편집기를 같은 인자로** 돌린다.
- 서버가 결과를 요청한 클라에게 `{"t": "claude_exact", "req", "op", "pane", "ok",
  "reason", "text"}` 로 알린다. 클라는 ok 가 아니면 **종전 경로로 떨어진다**(읽기 = 화면
  긁기 시드, 쓰기 = 키 합성 통째 대체). `changed`(쓰기 직전 버퍼가 기대와 다르다)만은
  떨어지지 않고 적용을 멈춘다 — 그 사이 남이 바꾼 글을 덮지 않는다.

# 왜 파일을 서버가 읽나

도우미 → 서버 첫 프레임은 인증 전 상한(`HANDSHAKE_MAX_FRAME` 64 KiB)에 묶인다. 펼쳐진 긴
붙여넣기는 그보다 크다. 그래서 도우미는 **경로만** 알리고(claim) 글은 서버가 그 파일에서
직접 읽는다 — 도우미는 서버의 답을 받고 나서야 끝나므로 Claude 가 파일을 지우기 전이다.
서버는 claim 이 실은 경로 중 이름이 `claude-prompt-*.md` 인 정규 파일만, 상한까지 읽는다.

⛔ 패널에 쓰는 것은 `Ctrl+G` 한 바이트뿐이다. 프롬프트 입력 상태인지(권한 상자·선택 메뉴가
아닌지)는 **클라가** 화면 긁기 게이트(`prompt_text` 가 None 이 아님)로 먼저 거른다.
"""
from __future__ import annotations

import asyncio
import os
import re
import secrets
import time

from pytmuxlib import promptreplace as _pr

from .exact_helper import claude_reads   # 실측 규칙 한 벌(도우미는 이 모듈을 import 못 한다)

REQUEST_TYPE = "claude-exact-edit"   # 도우미 → 서버 한 방 요청(issue-pane-context 와 같은 인증)
ACTION = _pr.EXACT_ACTION            # 클라 → 서버 action(`servercmd` 표 · server_caps 광고)
MSG = _pr.EXACT_MSG                  # 서버 → 클라 회신 `t`

OPS = _pr.EXACT_OPS
CTRL_G = b"\x07"

ENV_VISUAL = "VISUAL"
ENV_REAL = "PYTMUX_REAL_VISUAL"
ENV_HELPER = "PYTMUX_EXACT_HELPER"   # 심었다는 표식(중첩 서버가 자기 도우미를 «원래 값» 으로 삼지 않게)

#: Ctrl+G 를 쓴 뒤 도우미가 claim 하기까지의 기한(초). 실측 기동 지연은 66 ms 다 — 넉넉히.
CLAIM_TIMEOUT = 2.0
#: claim 뒤 done 까지의 기한(초). 도우미는 파일 하나를 읽고 쓰고 끝난다.
DONE_TIMEOUT = 5.0
#: 기한이 지나 거둔 일의 흔적을 들고 있는 시간(초). 그 사이 늦게 뜬 도우미는 원래 편집기를
#: 띄우지 않고 **아무것도 안 하고** 끝난다(`abort`) — 클라는 이미 종전 경로로 떨어졌다.
STALE_KEEP = 30.0
#: 서버가 읽는 임시 파일의 상한(바이트). 넘으면 `too_large` — 클라는 종전 경로로.
MAX_FILE = 4 * 1024 * 1024
#: 쓰기 글의 상한(글자). 클라 → 서버 프레임은 MAX_FRAME(64 MiB)이라 이 값이 먼저 문다.
MAX_TEXT = 1024 * 1024

# 회신 사유(클라가 갈래를 고르는 낱말 — 정본·GUI 가 같은 글자를 본다 · 목록 정본 = 스펙
# `prompt_replace.json` 의 `exact.reasons` · 같은지는 시험이 잰다).
OK = "ok"
NOT_ARMED = "not_armed"     # 이 패널 셸에 도우미가 없다(설정 꺼짐 · 켜기 전에 뜬 패널)
REMOTE = "remote"           # 원격 보기 — 로컬 패널 id 공간이 아니다
NO_PANE = "no_pane"
BUSY = "busy"               # 그 패널에 이미 걸린 일이 있다
BAD = "bad"                 # 모양이 틀린 요청
TIMEOUT = "timeout"         # 도우미가 기한 안에 안 왔다(Claude 가 Ctrl+G 를 안 받았다 등)
CHANGED = "changed"         # 쓰기 — 버퍼가 기대 글과 달라 덮지 않았다
FAILED = "failed"           # 도우미가 실패를 알렸다 · 파일을 못 읽었다
TOO_LARGE = "too_large"

_PROMPT_FILE = re.compile(r"^claude-prompt-[0-9A-Za-z-]{1,64}\.md$")


def is_claude_prompt_path(path) -> bool:
    """Claude 의 `Ctrl+G` 임시 파일인가 — 이름 `claude-prompt-<UUID>.md`(실측 §5).

    다른 호출자(Claude 의 Bash 도구가 돌린 `git commit` 등)가 같은 `VISUAL` 을 불러도 이
    이름이 아니면 걸린 일을 가져가지 않는다."""
    return isinstance(path, str) and bool(_PROMPT_FILE.match(os.path.basename(path)))


# ── 패널 환경 ────────────────────────────────────────────────────────────────

def _no_space(path):
    """공백 없는 같은 경로 — `VISUAL` 에 따옴표 없이 심는다. Claude 는 따옴표를 존중한다(실측
    2026-12-12 · Windows)지만 다른 플랫폼은 못 쟀고 원래 편집기 쪽(`exact_helper.real_argv`)만
    그것을 믿는다. Windows 는 8.3 짧은 이름을 시도한다. 못 만들면 None(무장하지 않는다)."""
    if not path:
        return None
    if not re.search(r"\s", path):
        return path
    if os.name == "nt":
        from .transcript import _win_path_form
        short = _win_path_form(path, long_form=False)
        if short and not re.search(r"\s", short):
            return short
    return None


def helper_path() -> str:
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "exact_helper.py")


def visual_command():
    """패널 `VISUAL` 에 심을 명령 — `<콘솔 파이썬> <도우미>`. 공백 없는 꼴을 못 만들면 None.

    파이썬은 콘솔판이다(`pythonw` 데몬이면 옆의 `python` — 원래 편집기로 떨어질 때 그
    편집기가 콘솔을 물려받아야 한다)."""
    from .issuehook import hook_python
    py, helper = _no_space(hook_python()), _no_space(helper_path())
    if not py or not helper:
        return None
    return py + " " + helper


def on(server) -> bool:
    return bool(getattr(server, "claude_edit_exact", False))


def _armed(server) -> set:
    s = getattr(server, "_exact_armed", None)
    if s is None:
        s = server._exact_armed = set()
    return s


def armed(server, pane) -> bool:
    """이 패널에 정확 채널이 서나 — 설정이 켜져 있고 그 셸에 도우미를 심었다(레이아웃
    `exact` 칸의 판정 · 코어는 `featurecalls_io.claude_exact_armed` 로 같은 것을 묻는다)."""
    key = getattr(pane, "pane_key", None)
    return on(server) and bool(key) and key in _armed(server)


def pane_env(server, env: dict, pane_key) -> None:
    """설정이 켜져 있으면 패널 셸 환경에 도우미를 심는다. 꺼져 있으면 **흔적 0**.

    도우미가 자기 패널을 찾으려면 `PYTMUX_PANE_REF`(설치 키가 있어야 선다 · `_panel_env`)가
    있어야 하므로 그것이 설 수 없는 서버에서는 심지 않는다."""
    if not on(server) or not pane_key or getattr(server, "issue_device_id", None) is None:
        return
    cmd = visual_command()
    if not cmd:
        if not getattr(server, "_exact_space_logged", False):
            server._exact_space_logged = True
            log = getattr(server, "_log_error", None)
            if log:
                log("claude_exact", "VISUAL 도우미 경로에 공백이 있어 심지 않았다", exc=False)
        return
    # 이 셸이 이미 (바깥 pytmux 의) 도우미를 들고 있으면 그 «원래 값» 을 물려받는다 —
    # 도우미가 도우미를 원래 편집기로 부르는 고리를 만들지 않는다.
    if env.get(ENV_HELPER):
        real = env.get(ENV_REAL, "")
    else:
        real = env.get(ENV_VISUAL, "")
    env[ENV_REAL] = real
    env[ENV_VISUAL] = cmd
    env[ENV_HELPER] = "1"
    _armed(server).add(pane_key)


# ── 일 ───────────────────────────────────────────────────────────────────────

class Job:
    __slots__ = ("token", "req", "client", "pane_id", "pane_key", "op", "text", "expect",
                 "claimed", "path", "timer", "started")

    def __init__(self, client, req, pane, op, text, expect):
        self.token = secrets.token_hex(16)
        self.req = req
        self.client = client
        self.pane_id = pane.id
        self.pane_key = pane.pane_key
        self.op = op
        self.text = text
        self.expect = expect
        self.claimed = False
        self.path = None
        self.timer = None
        self.started = time.monotonic()


def _jobs(server) -> dict:
    d = getattr(server, "_exact_jobs", None)
    if d is None:
        d = server._exact_jobs = {}
    return d


def _stale(server) -> dict:
    d = getattr(server, "_exact_stale", None)
    if d is None:
        d = server._exact_stale = {}
    return d


def reply_msg(req, op, pane_id, ok, reason, text=None) -> dict:
    return {"t": MSG, "req": req, "op": op, "pane": pane_id, "ok": bool(ok),
            "reason": reason, "text": text}


def _req(v):
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def _find_pane(sess, pid):
    for tab in getattr(sess, "tabs", ()) or ():
        for p in tab.window.panes():
            if p.id == pid:
                return p
    return None


async def start(server, client, sess, msg) -> None:
    """클라의 `claude_exact` — 일을 걸고 `Ctrl+G` 를 쓴다. 걸 수 없으면 곧바로 회신한다."""
    op, req = msg.get("op"), _req(msg.get("req"))
    pid = msg.get("pane")
    pid = pid if isinstance(pid, int) and not isinstance(pid, bool) else None

    async def refuse(reason):
        await server._send_to(client, reply_msg(req, op if op in OPS else None, pid,
                                                False, reason))

    if op not in OPS or pid is None:
        return await refuse(BAD)
    text = expect = None
    if op == "write":
        text, expect = msg.get("text"), msg.get("expect")
        if not isinstance(text, str) or (expect is not None and not isinstance(expect, str)):
            return await refuse(BAD)
        if len(text) > MAX_TEXT:
            return await refuse(TOO_LARGE)
    if getattr(client, "remote_view", None):
        return await refuse(REMOTE)
    pane = _find_pane(sess, pid)
    if pane is None or getattr(pane, "pty", None) is None:
        return await refuse(NO_PANE)
    key = getattr(pane, "pane_key", None)
    if not armed(server, pane):
        return await refuse(NOT_ARMED)
    jobs = _jobs(server)
    if key in jobs:
        return await refuse(BUSY)
    job = Job(client, req, pane, op, text, expect)
    jobs[key] = job
    _stale(server).pop(key, None)
    job.timer = asyncio.get_running_loop().call_later(
        CLAIM_TIMEOUT, _expire, server, key, job.token)
    try:
        pane.pty.write(CTRL_G)
    except OSError:
        _finish(server, key, job.token)
        return await refuse(NO_PANE)


def _finish(server, key, token):
    """일을 거둔다(토큰이 맞을 때만) — 거둔 일을 돌려준다."""
    jobs = _jobs(server)
    job = jobs.get(key)
    if job is None or job.token != token:
        return None
    jobs.pop(key, None)
    if job.timer is not None:
        job.timer.cancel()
        job.timer = None
    return job


def _send(server, job, ok, reason, text=None):
    server._spawn(server._send_to(job.client, reply_msg(
        job.req, job.op, job.pane_id, ok, reason, text)), "claude_exact_reply")


def _expire(server, key, token):
    job = _finish(server, key, token)
    if job is None:
        return
    # 늦게 뜬 도우미가 원래 편집기를 띄우거나 늦은 쓰기를 하지 않게 흔적을 남긴다.
    _stale(server)[key] = (token, time.monotonic() + STALE_KEEP)
    _send(server, job, False, TIMEOUT)


def _read_prompt_file(path):
    """claim 이 알린 임시 파일을 읽는다 → (글, 사유). 이름·종류·크기를 먼저 본다."""
    if not is_claude_prompt_path(path):
        return None, FAILED
    try:
        st = os.stat(path)
    except OSError:
        return None, FAILED
    import stat as _stat
    if not _stat.S_ISREG(st.st_mode):
        return None, FAILED
    if st.st_size > MAX_FILE:
        return None, TOO_LARGE
    try:
        with open(path, "rb") as fh:
            raw = fh.read(MAX_FILE + 1)
    except OSError:
        return None, FAILED
    if len(raw) > MAX_FILE:
        return None, TOO_LARGE
    if raw.startswith(b"\xef\xbb\xbf"):
        raw = raw[3:]
    return raw.decode("utf-8", "replace"), OK


def handle_request(server, ref, first) -> dict:
    """도우미의 한 방 요청(인증은 serverio 가 끝냈다) → 회신 본문.

    - `claim {path}` → `{"job": {...}}` · `{"job": {"op": "abort"}}` · `{"job": None}`
    - `done {job_token, result}` → `{"ok": bool}` (서버가 파일을 읽어 클라에 알린다)"""
    op = first.get("op")
    if op == "claim":
        path = first.get("path")
        if not is_claude_prompt_path(path):
            return {"job": None}
        job = _jobs(server).get(ref)
        if job is not None and not job.claimed:
            job.claimed = True
            job.path = path
            if job.timer is not None:
                job.timer.cancel()
            job.timer = asyncio.get_running_loop().call_later(
                DONE_TIMEOUT, _expire, server, ref, job.token)
            # ⚠ `token` 칸은 연결 인증 토큰의 자리다(serverio) — 일의 토큰은 `job_token`.
            out = {"op": job.op, "job_token": job.token}
            if job.op == "write":
                out["text"] = job.text
                out["expect"] = job.expect
            return {"job": out}
        stale = _stale(server).get(ref)
        if stale is not None:
            if stale[1] > time.monotonic():
                _stale(server).pop(ref, None)
                return {"job": {"op": "abort"}}
            _stale(server).pop(ref, None)
        return {"job": None}
    if op == "done":
        token = first.get("job_token")
        job = _jobs(server).get(ref)
        if job is None or not job.claimed or not isinstance(token, str) or job.token != token:
            return {"ok": False}
        _finish(server, ref, token)
        result = first.get("result")
        if result == OK:
            if job.op == "read":
                text, why = _read_prompt_file(job.path)
                if text is None:
                    _send(server, job, False, why)
                else:
                    _send(server, job, True, OK, text)
            else:
                # 회신 `text` = Claude 가 그 파일에서 **실제로 만든 버퍼**. 쓴 글이 줄바꿈 «하나»로
                # 끝나면 Claude 가 그것을 떼므로(파일로는 만들 수 없는 버퍼) 요청한 글과 다르다 —
                # 클라는 그 차이로 안다(`exact_helper.claude_reads` 실측 규칙).
                _send(server, job, True, OK, claude_reads(job.text))
        elif result == CHANGED and job.op == "write":
            text, why = _read_prompt_file(job.path)
            _send(server, job, False, CHANGED, text)
        else:
            _send(server, job, False, FAILED)
        return {"ok": True}
    return {"ok": False}


def user_input(server, pane, data) -> None:
    """사용자가 그 패널에 **직접** `Ctrl+G` 를 쳤다 → 기한이 지나 남긴 흔적을 걷는다.

    흔적(:data:`STALE_KEEP`)은 «우리 Ctrl+G 로 늦게 뜬 도우미» 가 원래 편집기를 띄우거나 늦은
    쓰기를 하지 않게 하려는 것이다. 그런데 실측(2026-12-12)에서 timeout 은 거의 Claude 가
    Ctrl+G 를 **아예 안 받은** 상태(Ctrl+R 기록 검색은 그것으로 검색을 닫고 · Ctrl+O 전체 보기는
    무시)에서 났고, 그때 늦은 도우미는 영영 안 온다 — 흔적은 그 다음 **사용자의** Ctrl+G 를
    abort 로 삼켜 원래 편집기가 안 떴다(결함 3). 사용자의 Ctrl+G 가 서버를 지나는 그 순간
    흔적을 걷으면, 그 뒤 claim 은 사용자의 것이라 원래 편집기로 간다.

    서버가 쓰는 Ctrl+G(:func:`start`)는 입력 길을 안 지나므로 여기 오지 않는다. OSC 응답의
    종결 BEL(`ESC ] … BEL`)은 키가 아니라 건드리지 않는다."""
    stale = getattr(server, "_exact_stale", None)
    if not stale or not isinstance(data, (bytes, bytearray)):
        return
    if CTRL_G in data and b"\x1b]" not in data:
        stale.pop(getattr(pane, "pane_key", None), None)


def forget_client(server, client) -> None:
    """끊긴 클라의 일을 거둔다 — 아무도 회신을 안 받는다. 늦은 도우미는 abort 로 끝난다."""
    jobs = _jobs(server)
    for key, job in list(jobs.items()):
        if job.client is client:
            if _finish(server, key, job.token) is not None:
                _stale(server)[key] = (job.token, time.monotonic() + STALE_KEEP)
