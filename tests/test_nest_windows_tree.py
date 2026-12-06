"""원격 중첩 자동 승격 — Windows 에서 래퍼 없이 목적지를 얻는 길(pytmux-796).

Windows 에는 ssh 래퍼가 없어(BatBadBut · pytmux-34 #8) `pane._ssh_dest` 가 늘 비었다. 그래서
GUI 패널에서 `ssh <호스트>` 로 들어간 원격 pytmux 가 승격 요청을 보내도 서버가 ack 하지 않았고,
원격은 «호스트 단말이 pytmux 입니다 … 이중 실행을 막습니다» 로 떨어졌다(제보 2026-12-06 · alienware).
이제 서버는 그 패널 셸의 **자손 ssh.exe 명령줄**(OS 가 준 값)에서 목적지를 얻는다.

재는 것:
  ① `split_win_cmdline` — CommandLineToArgvW 규칙(순수 함수)
  ② `_nest_tree_dest` — 하나로 모일 때만 목적지 · `-W` 중계 도우미 제외 · 갈리면 포기
  ③ `proc.ssh_argvs_in_tree` — 자손 중 ssh 만 · POSIX 는 None(이 길을 안 쓴다)
  ④ 서버 경로 — `_ssh_dest` 가 비었을 때 자손 ssh 로 ack · 갈리거나 없으면 무 ack ·
     래퍼 기록이 있으면 그쪽이 이긴다
"""
import base64
import os
import tempfile

import harness  # noqa: F401 (sys.path 설정)
from harness import server_only, teardown, wait_for
from run import skip
from pytmuxlib import proc, sshwrap
from pytmuxlib.serverremote import _nest_tree_dest


def test_split_win_cmdline_rules():
    f = proc.split_win_cmdline
    assert f("ssh neoocean@playground-host") == ["ssh", "neoocean@playground-host"]
    # argv[0] 은 따옴표만 본다 — 역슬래시는 글자 그대로.
    assert f(r'"C:\Windows\System32\OpenSSH\ssh.exe" -J jb -p 2222 u@h') == [
        r"C:\Windows\System32\OpenSSH\ssh.exe", "-J", "jb", "-p", "2222", "u@h"]
    assert f(r"C:\p\ssh.exe  h") == [r"C:\p\ssh.exe", "h"]
    assert f('ssh.exe -o "ProxyCommand=a b" h') == ["ssh.exe", "-o", "ProxyCommand=a b", "h"]
    # 역슬래시 2n+1 + " → n 개 + 글자 " · 2n + " → n 개 + 토글 · " 앞 아닌 역슬래시는 그대로.
    assert f('x a\\"b') == ["x", 'a"b']
    assert f('x "a\\\\" b') == ["x", "a\\", "b"]
    assert f(r"x a\\b") == ["x", r"a\\b"]
    # 따옴표 안 "" → 글자 ".
    assert f('x "p""q"') == ["x", 'p"q']
    assert f("") == [] and f("   ") == []


def test_nest_tree_dest_pick():
    assert _nest_tree_dest(None) == ("", "")
    assert _nest_tree_dest([]) == ("", "")
    assert _nest_tree_dest([[r"C:\x\ssh.exe", "neoocean@playground-host"]]) == (
        "neoocean@playground-host", "")
    # -J 는 함께 온다 · ssh 가 스스로 띄우는 `-W` 중계 도우미는 후보가 아니다.
    assert _nest_tree_dest([["ssh.exe", "-J", "jb", "c"],
                            ["ssh.exe", "-W", "[c]:22", "jb"]]) == ("c", "jb")
    # 같은 목적지가 둘이면 하나로 모인다.
    assert _nest_tree_dest([["ssh.exe", "h"], ["ssh.exe", "-p", "22", "h"]]) == ("h", "")
    # 목적지가 갈리면 고르지 않는다(fail-closed).
    assert _nest_tree_dest([["ssh.exe", "a"], ["ssh.exe", "b"]]) == ("", "")
    # 목적지 없는 ssh(예: `ssh -V`)는 후보가 아니다.
    assert _nest_tree_dest([["ssh.exe", "-V"]]) == ("", "")


def test_ssh_argvs_in_tree_filters_and_posix():
    if not proc.IS_WINDOWS:
        assert proc.ssh_argvs_in_tree(os.getpid()) is None, "POSIX 는 래퍼가 맡는다 — None"
    real = (proc.IS_WINDOWS, proc._win_proc_table, proc._win_process_cmdline)
    try:
        proc.IS_WINDOWS = True
        # 10(cmd) → 11(ssh) → 12(ssh -W) · 10 → 13(git) · 99 는 남(자손 아님).
        proc._win_proc_table = lambda: (
            {10: "cmd.exe", 11: "ssh.exe", 12: "SSH.EXE", 13: "git.exe", 99: "ssh.exe"},
            {10: [11, 13], 11: [12], 1: [10, 99]})
        lines = {11: r'"C:\Windows\System32\OpenSSH\ssh.exe" u@h',
                 12: "ssh.exe -W [h]:22 jb", 99: "ssh.exe other"}
        proc._win_process_cmdline = lines.get
        got = proc.ssh_argvs_in_tree(10)
        assert sorted(got) == sorted([[r"C:\Windows\System32\OpenSSH\ssh.exe", "u@h"],
                                      ["ssh.exe", "-W", "[h]:22", "jb"]]), got
        assert proc.ssh_argvs_in_tree(12345) is None, "표에 없는 pid = 모름"
        proc._win_proc_table = lambda: None
        assert proc.ssh_argvs_in_tree(10) is None, "표를 못 만들면 모름"
    finally:
        proc.IS_WINDOWS, proc._win_proc_table, proc._win_process_cmdline = real


def _nest_req(selfreport: str) -> bytes:
    b64 = base64.b64encode(selfreport.encode()).decode().encode()
    return sshwrap.NEST_REQ_PRE + b64 + sshwrap.DCS_ST


class _AckSpy:
    def __init__(self):
        self.writes = []

    def write(self, b):
        self.writes.append(b)

    def set_winsize(self, rows, cols):
        pass

    def pause_reader(self): pass
    def resume_reader(self): pass

    def acks(self):
        return sum(1 for w in self.writes if sshwrap.NEST_ACK in w)


async def test_nest_request_uses_tree_dest_when_wrapper_absent():
    """래퍼 기록이 없을 때(Windows) 패널 자손 ssh 의 목적지로 ack 한다 · 갈리거나 없으면 무 ack."""
    if os.name == "nt":
        skip("POSIX 에서 서버 경로만 잰다(자손 표는 갈아 끼운다)")
    srv, task, sock = await server_only()
    try:
        sess = srv.ensure_default_session(80, 24)
        p = sess.active_window.active_pane
        missing = os.path.join(tempfile.mkdtemp(prefix="pytmux-796-"), "no.sock")
        real_pty, spy = p.pty, _AckSpy()
        argvs = {"v": None}
        srv._nest_tree_argvs = lambda pane: argvs["v"]
        try:
            p.pty = spy
            assert p._ssh_dest == ""
            srv._on_pane_data(p, _nest_req("tester@" + missing))      # 자손 조회 불가
            assert spy.acks() == 0, "목적지를 못 얻으면 무 ack"
            argvs["v"] = [["ssh.exe", "a-host"], ["ssh.exe", "b-host"]]
            srv._on_pane_data(p, _nest_req("tester@a-host"))          # 갈린다
            assert spy.acks() == 0, "목적지가 갈리면 무 ack"
            argvs["v"] = [["ssh.exe", missing]]
            srv._on_pane_data(p, _nest_req("tester@elsewhere"))       # 호스트 불일치
            assert spy.acks() == 0, "self-report 와 안 맞으면 무 ack(2단 ssh 의심)"
            srv._on_pane_data(p, _nest_req("tester@" + missing))      # 통과
            assert spy.acks() == 1, ("자손 ssh 목적지로 ack", spy.writes)
            assert p._ssh_dest == "", "자손 조회는 _ssh_dest 를 덮어쓰지 않는다"
            await wait_for(lambda: missing not in srv._remotes_dict(), timeout=3.0, step=0.02)
        finally:
            p.pty = real_pty
    finally:
        await teardown(srv, task, sock, allow_errors=("remote_attach",))


async def test_wrapper_dest_wins_over_tree():
    """래퍼가 기록한 `_ssh_dest` 가 있으면 자손 조회를 하지 않는다."""
    if os.name == "nt":
        skip("POSIX 에서 서버 경로만 잰다")
    srv, task, sock = await server_only()
    try:
        sess = srv.ensure_default_session(80, 24)
        p = sess.active_window.active_pane
        missing = os.path.join(tempfile.mkdtemp(prefix="pytmux-796-"), "no.sock")
        real_pty, spy = p.pty, _AckSpy()
        called = []
        srv._nest_tree_argvs = lambda pane: called.append(1) or [["ssh.exe", "other"]]
        try:
            p.pty = spy
            p._ssh_dest = missing
            srv._on_pane_data(p, _nest_req("tester@" + missing))
            assert spy.acks() == 1, "래퍼 목적지로 ack"
            assert called == [], "래퍼 기록이 있으면 자손을 안 훑는다"
            await wait_for(lambda: missing not in srv._remotes_dict(), timeout=3.0, step=0.02)
        finally:
            p.pty = real_pty
    finally:
        await teardown(srv, task, sock, allow_errors=("remote_attach",))


def test_nest_host_match_label_boundary():
    """pytmux-796 실측(2026-12-06 · alienware → playground): 목적지 `playground-host` 와 원격
    self-report `playground.local` 이 접두로 안 맞아 승격이 안 됐다. 첫 마디 + `-`/`_` 경계로 맞춘다."""
    from pytmuxlib.serverremote import _nest_host_match as m
    assert m("neoocean@playground-host", "neoocean@playground.local"), "실측 조합"
    assert m("office1", "u@OFFICE1.local") and m("user@office1.example.com", "u@office1"), "종전 접두 규칙 유지"
    assert m("box_dev", "u@box.lan") and m("box.lan", "u@box-dev")
    assert not m("playground-host", "u@play.local"), "경계가 아닌 접두는 안 맞는다"
    assert not m("office1", "u@office2")
    assert not m("10.0.0.5", "u@10-box.local"), "숫자 마디(IP)는 이 규칙 밖"
    assert not m("office1", "") and not m("", "u@h")
