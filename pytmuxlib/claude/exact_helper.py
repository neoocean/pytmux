"""`VISUAL` 도우미 — Claude Code 의 `Ctrl+G` 가 부르는 «편집기» 자리(pytmux-857).

`python exact_helper.py [원래 편집기가 받을 인자…] <파일>` 꼴로 불린다(Claude 는 `VISUAL` 을
**따옴표를 존중해** 나눈 토큰 뒤에 임시 파일 경로를 붙인다 — 실측 2026-12-12). 하는 일:

1. 마지막 인자가 Claude 의 임시 파일(`claude-prompt-<UUID>.md`)이고 패널 환경(`PYTMUX` ·
   `PYTMUX_PANE_REF`)이 있으면 서버에 **이 패널에 걸린 일**을 묻는다(claim).
   - `read`  — 아무것도 안 고치고 done 을 알린다(서버가 파일을 읽는다). Claude 가 그 파일을
     **같은 버퍼로** 되읽을 수 있으면 0, 없으면(버퍼가 줄바꿈 «하나»로 끝난다) 1 로 끝내
     Claude 가 적용하지 않게 한다 — :func:`claude_reads`.
   - `write` — 파일이 기대 글과 **바이트로** 같으면 새 글을 **그대로** 덮고 done(ok) · 0.
     다르면 안 덮고 done(changed) — 끝내는 코드는 `read` 와 같은 규칙이다(안 덮은 파일도
     Claude 가 되읽는다). 새 글이 줄바꿈 «하나»로 끝나면 Claude 는 그 줄바꿈을 떼어 읽는다 —
     파일로는 그 버퍼를 만들 수 없고, 가장 가까운 것이 그것이다(서버 회신의 `text` 가 실제
     버퍼를 싣는다 · `exactedit.handle_request`).
   - `abort` — 기한이 지나 거둔 일. 아무것도 안 고친다(끝내는 코드는 `read` 와 같은 규칙).
2. 걸린 일이 없거나 · 서버를 못 찾거나 · Claude 의 파일이 아니면 **원래 편집기**
   (`PYTMUX_REAL_VISUAL` → `EDITOR` → 플랫폼 기본)를 **같은 인자로** 돌리고 그 종료 코드를
   돌려준다 — 사용자가 직접 누른 `Ctrl+G` 와 다른 호출자를 해치지 않는다.

⛔ 표준 라이브러리 + `pytmuxlib` 의 IPC 몇 줄만 쓴다(기동 지연이 곧 빈 화면의 길이다).
"""
from __future__ import annotations

import os
import sys

import re

ENV_REAL = "PYTMUX_REAL_VISUAL"

# 서버 쪽 `exactedit` 와 **같은 글자**다(시험이 대조한다). 그 모듈을 import 하지 않는 까닭은
# `pytmuxlib.claude` 패키지 전체가 따라 실리기 때문이다 — 기동 지연이 곧 빈 화면의 길이다.
REQUEST_TYPE = "claude-exact-edit"
OK, CHANGED, FAILED = "ok", "changed", "failed"
_PROMPT_FILE = re.compile(r"^claude-prompt-[0-9A-Za-z-]{1,64}\.md$")


def is_claude_prompt_path(path) -> bool:
    return isinstance(path, str) and bool(_PROMPT_FILE.match(os.path.basename(path)))


def _root():
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def claude_reads(text: str) -> str:
    """Claude Code 가 편집기가 끝난 뒤 임시 파일 ``text`` 를 다시 읽어 **버퍼로 삼는 글**.

    실측(pytmux-857 · v2.1.337 · Windows ConPTY · 2026-12-12 — 기록기 편집기로 파일을 직접
    덮어 쟀다): 파일이 줄바꿈 **정확히 하나**로 끝날 때만 그것을 뗀다 —
    ``Q⏎``→``Q`` · ``Q⏎⏎``→``Q⏎⏎`` · ``Q⏎⏎⏎``→``Q⏎⏎⏎`` · ``A⏎B⏎``→``A⏎B`` ·
    ``A⏎B⏎⏎``→``A⏎B⏎⏎`` · ``A␣␣⏎``→``A␣␣`` · ``Q␍⏎``→``Q``(CRLF 도 줄바꿈 하나다).
    안 고친 파일에도 같은 규칙이 든다 — 버퍼 ``ab⏎cd⏎`` 를 그대로 돌려주면 버퍼가 ``ab⏎cd`` 로
    바뀌고 커서가 끝으로 간다(실측). 그리고 되읽은 글이 지금 버퍼와 같으면 버퍼·커서 무변.

    ⇒ 이 함수의 **치역에는 줄바꿈 하나로 끝나는 글이 없다**(뗀 뒤 끝이 줄바꿈이면 애초에 둘
    이상이었다). 그런 버퍼는 파일로 만들 수도, 파일로 지킬 수도 없다 — :func:`file_holds`."""
    if text.endswith("\r\n"):
        body = text[:-2]
    elif text.endswith("\n"):
        body = text[:-1]
    else:
        return text
    return text if body.endswith("\n") else body


def file_holds(buffer: str) -> bool:
    """버퍼 ``buffer`` 를 담은 파일을 Claude 가 **같은 버퍼로** 되읽나 — 줄바꿈 «하나»로 끝나면
    아니다(그때 도우미는 안 고친 파일을 돌려주지 않고 0 이 아닌 코드로 끝내 적용을 막는다 —
    실측: 종료 코드 ≠ 0 이면 Claude 는 버퍼·커서를 그대로 두고 상태줄에 «… quit unexpectedly
    (exit code N)» 를 띄운다)."""
    return claude_reads(buffer) == buffer


#: 안 고친 파일을 Claude 가 다른 버퍼로 되읽을 때 끝내는 코드 — 적용 막기(실측한 값 1).
KEEP_RC = 1


def _split_windows(s: str) -> list:
    """Windows 명령줄을 `CommandLineToArgvW`/MS C 런타임 규칙으로 나눈다 —
    :func:`subprocess.list2cmdline` 의 역. 따옴표는 **벗기고**, 따옴표 안의 공백은 지키며,
    따옴표 앞 백슬래시 2n 개는 n 개 + 따옴표 토글 · 2n+1 개는 n 개 + 글자 따옴표, 그 밖의
    백슬래시는 글자 그대로(`C:\\dir\\x.exe`), 따옴표 안의 `""` 는 글자 따옴표 하나다.
    (`shlex.split(posix=False)` 는 따옴표를 토큰에 남기고 백슬래시 규칙도 다르다.)"""
    out, cur, have, quoted, i, n = [], [], False, False, 0, len(s)
    while i < n:
        c = s[i]
        if c == "\\":
            j = i
            while j < n and s[j] == "\\":
                j += 1
            k = j - i
            if j < n and s[j] == '"':
                cur.append("\\" * (k // 2))
                if k % 2:
                    cur.append('"')
                    j += 1
            else:
                cur.append("\\" * k)
            have, i = True, j
            continue
        if c == '"':
            if quoted and i + 1 < n and s[i + 1] == '"':
                cur.append('"')
                i += 2
                continue
            quoted, have, i = not quoted, True, i + 1
            continue
        if c in " \t" and not quoted:
            if have:
                out.append("".join(cur))
                cur, have = [], False
            i += 1
            continue
        cur.append(c)
        have, i = True, i + 1
    if have:
        out.append("".join(cur))
    return out


def split_command(s: str, nt=None) -> list:
    """`VISUAL`/`EDITOR` 값을 argv 로 — **따옴표를 존중한다**(Claude 가 그렇다 · 실측
    2026-12-12: `"…\\sp ace\\rec.cmd" --x` 를 그대로 실행). Windows 는 :func:`_split_windows`,
    POSIX 는 `shlex.split`(짝이 안 맞는 따옴표면 공백 나눔으로 물러선다)."""
    if nt is None:
        nt = os.name == "nt"
    if nt:
        return _split_windows(s)
    import shlex
    try:
        return shlex.split(s)
    except ValueError:
        return s.split()


def real_argv(env, args):
    """원래 편집기 명령 — Claude 와 같이 **따옴표를 존중해** 나눈 토큰 + 받은 인자 그대로.

    종전에는 `str.split()` 이라 `"C:\\Program Files\\…\\Code.exe" --wait` 같은 따옴표 든 경로를
    쪼개 편집기를 못 띄웠다(exit 1 — pytmux-857 실측 결함 4)."""
    real = (env.get(ENV_REAL) or "").strip() or (env.get("EDITOR") or "").strip()
    if not real:
        real = "notepad" if os.name == "nt" else "vi"
    return (split_command(real) or [real]) + list(args)


def run_real(env, args) -> int:
    import shutil
    import subprocess
    argv = real_argv(env, args)
    exe = shutil.which(argv[0]) or argv[0]
    try:
        return subprocess.call([exe] + argv[1:], env=None if env is os.environ else dict(env))
    except OSError as e:
        sys.stderr.write("pytmux: 편집기를 실행할 수 없다: %s (%s)\n" % (argv[0], e))
        return 1


def _request(env, fields, timeout=5.0):
    """서버에 한 방 요청(설치 키 증명 · `issue_pane_context` 와 같은 인증). 실패 = None."""
    root = _root()
    if root not in sys.path:
        sys.path.insert(0, root)
    import asyncio
    from pytmuxlib import ipc
    from pytmuxlib import issue_pane_context as context

    endpoint, ref = env.get("PYTMUX"), env.get(context.ENV_PANE_REF)
    if not endpoint or not isinstance(ref, str) or not context._REF.fullmatch(ref):
        return None

    async def go():
        ep = endpoint
        kind = ipc.parse_endpoint(ep)
        if kind[0] == "tcp":
            host = kind[1]
            if host.lower() != "localhost" and not context._loopback(host):
                return None
            ep = ipc.tcp_endpoint(ipc.endpoint_name(ep), host)
        key = context.load_install_key()
        token = ipc.read_token(ep)
        if not token:
            return None
        reply = await asyncio.wait_for(context._exchange(ep, {
            **fields, "t": REQUEST_TYPE, "token": token, "pane_ref": ref,
            "local_proof": context.local_proof(key, token, ref)}), timeout)
        if isinstance(reply, dict) and reply.get("t") == REQUEST_TYPE:
            return reply
        return None

    try:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(go())
        # 이미 도는 루프 안(시험이 main 을 직접 부른다) — 새 루프를 다른 스레드에 세운다.
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(1) as pool:
            return pool.submit(lambda: asyncio.run(go())).result()
    except Exception:                                    # noqa: BLE001 — 못 닿음 = 원래 편집기
        return None


def _read(path) -> str:
    with open(path, encoding="utf-8", newline="") as fh:
        s = fh.read()
    return s[1:] if s.startswith("﻿") else s


def _same(a: str, b: str) -> bool:
    """기대 글과 파일이 같은가 — **바이트로**. Claude 는 파일에 정확한 버퍼를 쓰고(끝 줄바꿈을
    안 붙인다) 읽기도 버퍼를 안 바꾸므로(:func:`file_holds`) 봐줄 차이가 없다. 종전의 «끝
    줄바꿈 하나쯤» 허용은 읽기가 그 줄바꿈을 떼던 결함을 덮어 표류를 만들었다(버퍼 `X⏎` →
    읽기 → `X` → 같은 글 적용이 허용으로 통과 → `X⏎⏎`)."""
    return a == b


def _write(path, text: str) -> None:
    # 글을 **그대로** 쓴다. Claude 는 파일이 줄바꿈 «정확히 하나»로 끝날 때만 그것을 뗀다
    # (:func:`claude_reads` 실측) — 그래서 끝 줄바꿈이 0개·2개 이상인 글은 그대로 버퍼가 되고,
    # 하나인 글은 어떤 파일로도 못 만든다(가장 가까운 것 = 그 줄바꿈을 뗀 글 = 이 글을 그대로
    # 쓴 결과). 종전에는 줄바꿈으로 끝나는 글에 하나를 더 붙여 `끝줄⏎` 가 `끝줄⏎⏎` 가 됐다.
    # newline="" — Windows 에서도 LF 그대로(CRLF 로 바꾸지 않는다).
    with open(path, "w", encoding="utf-8", newline="") as fh:
        fh.write(text)


def _keep_rc(cur) -> int:
    """안 고친 파일을 돌려줄 때의 종료 코드 — Claude 가 같은 버퍼로 되읽으면 0, 아니면
    :data:`KEEP_RC`(적용 막기 · :func:`file_holds`)."""
    return 0 if not isinstance(cur, str) or file_holds(cur) else KEEP_RC


def main(argv=None, env=None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    env = os.environ if env is None else env
    path = args[-1] if args else None
    if path and is_claude_prompt_path(path) and os.path.isfile(path):
        reply = _request(env, {"op": "claim", "path": os.path.abspath(path)})
        job = reply.get("job") if isinstance(reply, dict) else None
        if isinstance(job, dict):
            op = job.get("op")
            if op == "abort":
                try:
                    return _keep_rc(_read(path))     # 안 고친 파일 — read 와 같은 규칙
                except (OSError, UnicodeError):
                    return 0
            token = job.get("job_token")
            if op == "read":
                try:
                    cur = _read(path)
                except (OSError, UnicodeError):
                    cur = None
                _request(env, {"op": "done", "job_token": token, "result": OK})
                # 서버는 done 때 파일을 읽었다 — 이제 Claude 가 그 파일을 되읽어도 버퍼가 그대로인지.
                return _keep_rc(cur)
            if op == "write":
                text, expect = job.get("text"), job.get("expect")
                try:
                    cur = _read(path)
                    if not isinstance(text, str):
                        raise ValueError("text")
                    if isinstance(expect, str) and not _same(cur, expect):
                        _request(env, {"op": "done", "job_token": token,
                                       "result": CHANGED})
                        return _keep_rc(cur)
                    _write(path, text)
                except (OSError, ValueError, UnicodeError):
                    _request(env, {"op": "done", "job_token": token, "result": FAILED})
                    return 1
                _request(env, {"op": "done", "job_token": token, "result": OK})
                return 0
    return run_real(env, args)


if __name__ == "__main__":
    # 단독 실행이면 sys.path[0] 이 이 디렉터리다 — 그 안의 모듈 이름이 표준 라이브러리를
    # 가리지 않게 뺀다(ccbridge 와 같은 처방).
    _here = os.path.dirname(os.path.abspath(__file__))
    if sys.path and os.path.abspath(sys.path[0] or ".") == _here:
        sys.path.pop(0)
    sys.exit(main())
