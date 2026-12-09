"""`VISUAL` 도우미 — Claude Code 의 `Ctrl+G` 가 부르는 «편집기» 자리(pytmux-857).

`python exact_helper.py [원래 편집기가 받을 인자…] <파일>` 꼴로 불린다(Claude 는 `VISUAL` 을
공백으로 나눈 토큰 뒤에 임시 파일 경로를 붙인다 — 실측). 하는 일:

1. 마지막 인자가 Claude 의 임시 파일(`claude-prompt-<UUID>.md`)이고 패널 환경(`PYTMUX` ·
   `PYTMUX_PANE_REF`)이 있으면 서버에 **이 패널에 걸린 일**을 묻는다(claim).
   - `read`  — 아무것도 안 고치고 done 을 알린 뒤 0 으로 끝난다(서버가 파일을 읽는다).
   - `write` — 파일이 기대 글과 같으면 새 글로 덮고 done(ok), 다르면 안 덮고 done(changed).
     어느 쪽이든 0 으로 끝난다 — 안 덮은 파일을 Claude 는 «안 바뀜» 으로 읽어 아무것도 안 한다.
   - `abort` — 기한이 지나 거둔 일. 아무것도 안 하고 0.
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


def real_argv(env, args):
    """원래 편집기 명령 — Claude 와 같이 **공백으로** 나눈 토큰 + 받은 인자 그대로."""
    real = (env.get(ENV_REAL) or "").strip() or (env.get("EDITOR") or "").strip()
    if not real:
        real = "notepad" if os.name == "nt" else "vi"
    return real.split() + list(args)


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
    """기대 글과 파일이 같은가 — Claude 는 끝 줄바꿈을 안 붙이지만 하나쯤은 봐준다."""
    return a == b or a.rstrip("\n") == b.rstrip("\n") and abs(len(a) - len(b)) <= 1


def _write(path, text: str) -> None:
    # Claude 는 고쳐 쓴 파일의 끝 줄바꿈 **하나**를 뗀다(실측) — 글이 줄바꿈으로 끝나면 하나를
    # 더 붙여 그대로 남게 한다. newline="" — Windows 에서도 LF 그대로(CRLF 로 바꾸지 않는다).
    with open(path, "w", encoding="utf-8", newline="") as fh:
        fh.write(text + ("\n" if text.endswith("\n") else ""))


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
                return 0
            token = job.get("job_token")
            if op == "read":
                _request(env, {"op": "done", "job_token": token, "result": OK})
                return 0
            if op == "write":
                text, expect = job.get("text"), job.get("expect")
                try:
                    cur = _read(path)
                    if not isinstance(text, str):
                        raise ValueError("text")
                    if isinstance(expect, str) and not _same(cur, expect):
                        _request(env, {"op": "done", "job_token": token,
                                       "result": CHANGED})
                        return 0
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
