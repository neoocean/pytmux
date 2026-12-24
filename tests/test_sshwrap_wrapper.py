"""ssh 래퍼가 알린 목적지를 서버가 맞게 읽는가(pytmux-1045).

래퍼(`sshwrap._WRAPPER_SH`)는 인자만(`"$@"`) 실어 보냈고, 받는 쪽(`parse_dest_jump`)은 첫 칸을
프로그램 이름으로 보고 건너뛰었다. 그래서 인자가 한 칸씩 밀렸다 — `ssh myhost` 는 목적지가
없고 `ssh -p 22 myhost` 는 `22`, `ssh -J jump myhost` 는 `jump`(점프 호스트 유실)였다. 종전
시험은 기록을 손으로 지으며 `ssh\\n` 을 앞에 붙여 넣어, **래퍼가 실제로 보내는 것**을 한 번도
재지 않았다.

재는 것:
  ① `report_argv` — 지금 래퍼(첫 줄 = 프로그램 이름)와 옛 래퍼(인자만) 둘 다 같은 argv 로
  ② 서버가 받는 자리(`_nest_dcs_handle`) — 두 꼴의 기록이 같은 `_ssh_dest`·`_ssh_jump` 로
  ③ **실제 래퍼 스크립트**를 가짜 ssh 로 돌려 그 출력(DCS)을 서버에 먹인다(POSIX 전용).
     옛 래퍼 파일이 깔린 채 서버만 새 판인 혼합 상태도 같은 스크립트로 잰다.
"""
import base64
import os
import select
import shutil
import subprocess
import tempfile
import time

import harness  # noqa: F401 (sys.path 설정)
from harness import server_only, teardown
from run import skip
from pytmuxlib import ipc, sshwrap

# 이슈의 표 그대로: (사용자가 친 인자, 목적지, 점프 호스트).
_TYPED = (
    (["myhost"], "myhost", ""),
    (["-p", "22", "myhost"], "myhost", ""),
    (["-J", "jump", "myhost"], "myhost", "jump"),
    (["myhost", "ls"], "myhost", ""),
    (["-4", "myhost"], "myhost", ""),
)


def test_report_argv_reads_both_wrapper_generations():
    """첫 줄이 래퍼 이름이면 그대로, 아니면(옛 래퍼) `ssh` 를 앞에 세운다 — 어느 쪽이든
    `parse_dest_jump` 가 같은 목적지·점프 호스트를 읽는다."""
    ra, pj = sshwrap.report_argv, sshwrap.parse_dest_jump
    for args, dest, jump in _TYPED:
        for lines in (["ssh"] + args, ["autossh"] + args, args):
            assert pj(ra(lines)) == (dest, jump), (lines, ra(lines), pj(ra(lines)))
    assert ra(["ssh", "h"]) == ["ssh", "h"], "지금 래퍼의 기록은 그대로 argv 다"
    assert ra(["h"]) == ["ssh", "h"], "옛 래퍼의 기록에는 프로그램 이름을 세운다"
    assert ra(["", "ssh", "", "h"]) == ["ssh", "h"], "빈 줄은 argv 칸이 아니다"
    assert ra([]) == ["ssh"] and pj(ra([])) == ("", "")
    # 이름은 래퍼가 싣는 글자 그대로만 본다 — 경로·확장자가 붙은 것은 사용자가 친 인자다.
    assert pj(ra(["/usr/bin/ssh", "h"])) == ("/usr/bin/ssh", "")
    # autossh 의 `-M <포트>` 는 프로그램 이름이 실려야 값 옵션으로 읽힌다.
    assert pj(ra(["autossh", "-M", "0", "myhost"])) == ("myhost", "")
    # 지금 래퍼에서는 `ssh` 라는 이름의 호스트도 읽힌다(첫 줄만 프로그램 이름이다).
    assert pj(ra(["ssh", "ssh"])) == ("ssh", "")


def test_wrapper_body_sends_the_program_name_first():
    """래퍼 본문이 토큰 줄 뒤에 프로그램 이름(`$cmd`)을 argv 첫 칸으로 싣는다. 실제 스크립트를
    돌리는 시험은 POSIX 에서만 돈다 — 이 줄은 Windows 게이트에서도 되돌림을 잡는다."""
    body = sshwrap._WRAPPER_SH % {"marker": sshwrap.NEST_MARKER,
                                  "tokenv": sshwrap.NEST_TOKEN_ENV}
    want = f'"${sshwrap.NEST_TOKEN_ENV}" "$cmd" "$@" | base64'
    assert want in body, "래퍼가 인자만 보낸다 — 받는 쪽이 첫 인자를 프로그램 이름으로 읽는다"
    assert 'cmd=$(basename "$0")' in body


def _dest_dcs(lines, token) -> bytes:
    payload = "\n".join([token] + list(lines))
    return (sshwrap.NEST_DEST_PRE + base64.b64encode(payload.encode())
            + sshwrap.DCS_ST)


async def test_server_records_typed_destination_from_both_wrapper_generations():
    """받는 자리(`serverpty._nest_dcs_handle`)까지: 지금 래퍼의 기록과 옛 래퍼의 기록이
    같은 `_ssh_dest`·`_ssh_jump` 로 남는다. `report_argv` 호출을 지우면 옛 꼴이 떨어진다."""
    srv, task, sock = await server_only()
    try:
        sess = srv.ensure_default_session(80, 24)
        p = sess.active_window.active_pane
        tok = sshwrap.load_or_create_token(ipc.default_state_dir())
        for args, dest, jump in _TYPED:
            for name, lines in (("지금 래퍼", ["ssh"] + args), ("옛 래퍼", args)):
                p._ssh_dest, p._ssh_jump = "", "stale"
                srv._on_pane_data(p, _dest_dcs(lines, tok))
                got = (p._ssh_dest, p._ssh_jump)
                assert got == (dest, jump), (name, lines, got)
    finally:
        await teardown(srv, task, sock)


# ---- 실제 래퍼 스크립트 ------------------------------------------------------

# 가짜 ssh: 받은 인자를 한 줄씩 적고 끝난다. 밖으로는 나가지 않는다.
_FAKE_SSH = """#!/bin/sh
printf '%s\\n' "$@" > "$(dirname -- "$0")/$(basename -- "$0").argv"
"""


def _run_under_tty(argv, env, timeout=20.0) -> bytes:
    """`argv` 를 **제어 단말이 있는** 자식으로 돌리고 그 단말에 쓰인 바이트를 돌려준다.

    래퍼는 목적지를 `/dev/tty` 로만 쓴다(stdout 파이프를 안 더럽히려고) — 그래서 pty 를
    자식의 제어 단말로 세워야 그 기록이 보인다. 자식은 새 세션의 지도자라 우리 프로세스
    그룹과 섞이지 않는다."""
    import fcntl
    import termios

    master, slave = os.openpty()

    def _ctty():
        fcntl.ioctl(0, termios.TIOCSCTTY, 0)

    try:
        child = subprocess.Popen(argv, env=env, stdin=slave, stdout=slave,
                                 stderr=slave, start_new_session=True,
                                 preexec_fn=_ctty, close_fds=True)
    finally:
        os.close(slave)
    out, end = b"", time.monotonic() + timeout
    try:
        while time.monotonic() < end:
            ready, _, _ = select.select([master], [], [], 0.05)
            if ready:
                try:
                    chunk = os.read(master, 65536)
                except OSError:           # Linux: 자식이 닫으면 EIO
                    break
                if not chunk:
                    break
                out += chunk
            elif child.poll() is not None:
                break
        if child.poll() is None:
            child.kill()                  # 우리가 띄운 것만, pid 로
            child.wait()
            raise AssertionError(f"래퍼가 {timeout}초 안에 안 끝났다: {argv} · {out!r}")
        child.wait()
    finally:
        os.close(master)
    return out


async def test_real_wrapper_script_reports_the_typed_destination():
    """정본 래퍼 파일을 가짜 ssh 앞에서 실제로 돌리고, 그 단말 출력을 서버에 먹인다.

    이슈의 다섯 입력 + autossh 를 **지금 래퍼**와 **옛 래퍼 파일**(인자만 싣던 것 — 서버만 새
    판인 혼합 상태) 둘 다로 잰다. 진짜 ssh 로 넘어가는 인자(`-o SendEnv=…` + 친 그대로)도
    함께 본다."""
    if os.name == "nt":
        skip("POSIX 전용 — Windows 에는 ssh 래퍼가 없다(pytmux-34 #8 · 목적지는 자식 "
             "ssh.exe 명령줄에서 얻는다 · tests/test_nest_windows_tree.py)")
    srv, task, sock = await server_only()
    root = tempfile.mkdtemp(prefix="pytmux-1045-")
    try:
        sess = srv.ensure_default_session(80, 24)
        p = sess.active_window.active_pane
        tok = sshwrap.load_or_create_token(ipc.default_state_dir())
        wd = sshwrap.ensure_wrapper_dir(root)
        assert wd, "래퍼 디렉터리를 못 만들었다"
        fake = os.path.join(root, "bin")
        os.makedirs(fake)
        for name in ("ssh", "autossh"):
            path = os.path.join(fake, name)
            with open(path, "w", encoding="utf-8", newline="\n") as f:
                f.write(_FAKE_SSH)
            os.chmod(path, 0o755)
        # 패널 셸이 받는 것과 같은 모양: 래퍼 디렉터리가 PATH 앞단 + provenance 토큰.
        env = {"PATH": os.pathsep.join((wd, fake, "/usr/bin", "/bin")),
               sshwrap.NEST_TOKEN_ENV: tok, "HOME": root, "LC_ALL": "C"}

        def typed(name, args, dest, jump, why):
            argv_file = os.path.join(fake, name + ".argv")
            if os.path.exists(argv_file):
                os.unlink(argv_file)
            out = _run_under_tty([os.path.join(wd, name)] + args, env)
            assert sshwrap.NEST_DEST_PRE in out, (why, name, args, out)
            p._ssh_dest, p._ssh_jump = "", "stale"
            srv._on_pane_data(p, out)
            got = (p._ssh_dest, p._ssh_jump)
            assert got == (dest, jump), (why, name, args, got)
            with open(argv_file, encoding="utf-8") as f:
                passed = f.read().split("\n")[:-1]
            want = ["-o", "SendEnv=" + sshwrap.NEST_MARKER] + args
            assert passed == want, (why, "진짜 ssh 로 간 인자", passed)

        for args, dest, jump in _TYPED:
            typed("ssh", args, dest, jump, "지금 래퍼")
        typed("autossh", ["-M", "0", "myhost"], "myhost", "", "지금 래퍼")

        # 옛 래퍼 파일: 프로그램 이름을 안 싣던 본문. 지금 본문에서 그 한 칸만 뺀다 —
        # 그 칸이 본문에 없으면(래퍼가 다시 인자만 보내면) 여기서 먼저 운다.
        with open(os.path.join(wd, "ssh"), encoding="utf-8") as f:
            body = f.read()
        old = body.replace('"$cmd" "$@" | base64', '"$@" | base64')
        assert old != body, "래퍼가 프로그램 이름($cmd)을 argv 첫 칸으로 싣지 않는다"
        with open(os.path.join(wd, "ssh"), "w", encoding="utf-8", newline="\n") as f:
            f.write(old)
        for args, dest, jump in _TYPED:
            typed("ssh", args, dest, jump, "옛 래퍼 파일 + 새 서버")

        # 패널을 새로 띄우면(`panel_env` → `ensure_wrapper_dir`) 옛 파일은 지금 본문으로 갈린다.
        assert sshwrap.ensure_wrapper_dir(root) == wd
        with open(os.path.join(wd, "ssh"), encoding="utf-8") as f:
            assert f.read() == body, "옛 래퍼 파일이 다시 쓰이지 않았다"
    finally:
        shutil.rmtree(root, ignore_errors=True)
        await teardown(srv, task, sock)
