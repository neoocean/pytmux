"""스위트 위생: 런타임 상태 디렉터리를 **스크래치로 세운다**(pytmux/pytmux-830).

`ipc.default_state_dir()` 는 `PYTMUX_HOME` 이 없으면 Windows `%LOCALAPPDATA%\\pytmux`,
POSIX `$XDG_RUNTIME_DIR`(없으면 `/tmp/pytmux-<uid>`)로 간다. 러너가 `PYTMUX_HOME` 을
거두므로(run.py §위생) **그 자리가 곧 사용자의 라이브 서버 상태 디렉터리**다 — 이 상자에서
라이브 서버가 실제로 거기 `default.port`·`default.token` 을 게시해 두고 돈다. 종전에는
`harness.server_only()` 가 **부를 때마다** env 를 돌려 막았을 뿐이라, 그 전에 기본
엔드포인트를 푸는 시험(중첩 attach 가드 · `Server(ipc.default_endpoint())` · 토큰 DB 자리)은
라이브 자리를 보고 만들고 ACL 을 조였다.

처방은 `tests/hermetic.py::isolate_runtime_dir` — 러너·하니스가 **기동 때 한 번**
`LOCALAPPDATA`·`XDG_RUNTIME_DIR` 를 같은 스크래치로 세우고, 러너는 이어서
`assert_runtime_isolated` 로 «정말 스크래치 안으로 풀리는가» 를 **첫 시험 전에** 잰다
(어긋나면 RuntimeError 로 러너가 죽는다 — 조용히 라이브를 밟는 것보다 시끄러운 실패가 낫다).

되돌리면 실패해야 하는 것:
  · `run.py` 의 `isolate_runtime_dir()` 호출을 지우면 → test_a_fresh_runner_resolves_into_scratch
    (새 프로세스가 «사용자 자리» 로 풀린다) · test_runner_and_harness_install_the_runtime_guard
  · `run.py` 의 `assert_runtime_isolated(...)` 호출을 지우면 → test_runner_and_harness_install_the_runtime_guard
  · `harness.py` 의 호출을 지우면 → 같은 시험
  · `assert_runtime_isolated` 의 사전 점검(env 가 스크래치 안인가)을 지우면
    → test_the_guard_fails_loudly_before_touching_anything(가짜 사용자 자리에 `pytmux` 가 생긴다)
"""
import contextlib
import json
import os
import subprocess
import sys
import tempfile

import harness  # noqa: F401  (경로 설정 + 위생 설치)
import hermetic
import run

from pytmuxlib import ipc

_TESTS = os.path.dirname(os.path.abspath(__file__))


@contextlib.contextmanager
def _env(**kw):
    """os.environ 키들을 임시로 세우고(None=제거) 블록을 벗어나면 원복한다."""
    saved = {k: os.environ.get(k) for k in kw}
    try:
        for k, v in kw.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        yield
    finally:
        for k, old in saved.items():
            if old is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = old


def _inside(path, root):
    path, root = os.path.realpath(path), os.path.realpath(root)
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def _live_state_dir():
    """덮기 전 값으로 푼 «사용자의 진짜 상태 디렉터리»(만들지 않는다 — 경로만)."""
    real = hermetic.REAL_RUNTIME
    if ipc.IS_WINDOWS:
        base = real.get("LOCALAPPDATA") or os.path.expanduser("~")
        return os.path.join(base, "pytmux")
    return real.get("XDG_RUNTIME_DIR") or f"/tmp/pytmux-{os.getuid()}"


async def test_runner_and_harness_install_the_runtime_guard():
    """호출부 오라클 — 러너가 세우고 단언하고, 하니스도 같은 자리를 쓴다."""
    path = run.HERMETIC_RUNTIME
    assert path and os.path.isdir(path), path
    assert harness.HERMETIC_RUNTIME == path, (harness.HERMETIC_RUNTIME, path)
    for k in hermetic.RUNTIME_KEYS:
        assert os.environ.get(k) == path, (k, os.environ.get(k), path)
    assert hermetic.isolate_runtime_dir() == path, "다시 부르면 디렉터리가 또 생긴다"
    # 러너가 기동 때 잰 결과(단언 호출부 오라클)와 지금 풀리는 자리.
    assert _inside(run.HERMETIC_RUNTIME_STATE, path), run.HERMETIC_RUNTIME_STATE
    state = ipc.default_state_dir()
    assert _inside(state, path), state
    assert _inside(ipc.token_path(ipc.default_endpoint()), path), ipc.default_endpoint()
    # 하니스의 TCP 상태 디렉터리도 같은 한 벌이다 — 시험이 env 를 «원래 값» 으로 되돌려도
    # 같은 자리라 토큰·포트파일 조회가 엇갈리지 않는다(이슈 ⑶).
    assert harness._isolated_tcp_state_dir() == path
    # 사용자 자리와 겹치지 않는다(덮기 전 값을 기록해 둔 것으로 잰다).
    if hermetic.REAL_RUNTIME:
        live = _live_state_dir()
        assert not _inside(state, live), (state, live)


async def test_a_fresh_runner_resolves_into_scratch():
    """관문: **새 프로세스**가 `run` 을 import 한 직후 기본 상태 디렉터리가 스크래치 안이다.

    셸에서 물려받은 모양(표식 없음 + 사용자 자리 값)으로 띄운다. 사용자 자리는 가짜(임시)라
    이 시험이 실패해도 진짜 라이브 디렉터리는 안 건드린다."""
    with tempfile.TemporaryDirectory() as fake:
        user_local = os.path.join(fake, "Local")
        user_xdg = os.path.join(fake, "run-user")
        os.makedirs(user_local)
        os.makedirs(user_xdg)
        env = dict(os.environ)
        for k in ("PYTMUX_TEST_RUNTIME_ISOLATED", "PYTMUX_HOME"):
            env.pop(k, None)
        env["LOCALAPPDATA"] = user_local
        env["XDG_RUNTIME_DIR"] = user_xdg
        code = ("import sys, json; sys.path.insert(0, sys.argv[1]); import run; "
                "import faulthandler; faulthandler.cancel_dump_traceback_later(); "
                "from pytmuxlib import ipc; "
                "print(json.dumps({'runtime': run.HERMETIC_RUNTIME, "
                "'state': ipc.default_state_dir(), "
                "'token': ipc.token_path(ipc.default_endpoint())}))")
        out = subprocess.run([sys.executable, "-c", code, _TESTS], env=env,
                             capture_output=True, text=True, encoding="utf-8",
                             timeout=120)
        assert out.returncode == 0, out.stderr[-2000:]
        got = json.loads(out.stdout.strip().splitlines()[-1])
        try:
            for key in ("state", "token"):
                assert not _inside(got[key], fake), ("사용자 자리로 풀렸다", got)
                assert got["runtime"] and _inside(got[key], got["runtime"]), got
            # 부작용도 없다 — 사용자 자리에 상태 디렉터리가 생기지 않았다.
            assert not os.path.exists(os.path.join(user_local, "pytmux")), os.listdir(user_local)
            assert os.listdir(user_xdg) == [], os.listdir(user_xdg)
        finally:
            import shutil
            if got.get("runtime"):
                shutil.rmtree(got["runtime"], ignore_errors=True)


async def test_the_guard_fails_loudly_before_touching_anything():
    """단언은 **부작용 전에** 시끄럽게 실패한다 — `default_state_dir()` 는 디렉터리를 만들고
    ACL 을 조이므로, env 가 스크래치 밖을 가리키면 그것을 부르기 전에 멈춰야 한다."""
    scratch = run.HERMETIC_RUNTIME
    with tempfile.TemporaryDirectory() as fake:
        with _env(LOCALAPPDATA=fake, XDG_RUNTIME_DIR=fake):
            try:
                hermetic.assert_runtime_isolated(scratch)
            except RuntimeError as e:
                assert "830" in str(e), e
            else:
                raise AssertionError("스크래치 밖을 가리키는데 단언이 통과했다")
        assert os.listdir(fake) == [], ("단언이 실패하기 전에 사용자 자리를 만졌다",
                                        os.listdir(fake))
        # PYTMUX_HOME 이 다시 서면(셸·시험의 누수) 위 두 변수는 아예 안 읽힌다(pytmux-508).
        with _env(PYTMUX_HOME=fake):
            try:
                hermetic.assert_runtime_isolated(scratch)
            except RuntimeError:
                pass
            else:
                raise AssertionError("PYTMUX_HOME 이 섰는데 단언이 통과했다")
        assert os.listdir(fake) == [], os.listdir(fake)
    # 대조군: 지금 env 그대로면 통과하고 스크래치 안을 돌려준다.
    assert _inside(hermetic.assert_runtime_isolated(scratch), scratch)


async def test_state_dir_never_falls_back_to_a_literal_tilde():
    """홈을 못 풀면 상태 디렉터리가 cwd 아래 리터럴 `~\pytmux` 로 떨어지지 않는다(pytmux-877).

    Windows `expanduser("~")` 는 USERPROFILE·HOMEDRIVE/HOMEPATH 가 없으면 `"~"` 를 그대로
    돌려준다. 종전 `default_state_dir()` 는 그것을 그대로 이어 붙여 **상대 경로**를 돌려주고
    만들었다 — 전체 스위트 뒤 저장소에 `~/pytmux/sshwrap.tok` 가 남은 까닭이다(env 를 비운
    `test_server.test_cmd_then_shell_branches_per_os` 가 패널 env 를 만들며 거기에 썼다).
    되돌리면(펼쳐지지 않은 `~` 검사 제거) 이 시험의 첫 블록이 운다 — 예외 없이 cwd 에 `~` 가 생긴다."""
    from unittest import mock

    cwd = os.getcwd()
    with tempfile.TemporaryDirectory() as box:
        os.chdir(box)
        try:
            with mock.patch.object(ipc, "IS_WINDOWS", True), \
                    mock.patch.object(ipc, "_harden_win_acl", lambda *a, **k: None), \
                    mock.patch.object(os.path, "expanduser", lambda p: p), \
                    mock.patch.dict("os.environ", {}, clear=True):
                try:
                    got = ipc.default_state_dir()
                except RuntimeError as e:
                    assert "PYTMUX_HOME" in str(e), e
                else:
                    raise AssertionError(f"홈을 못 푸는데 상대 경로를 돌려줬다: {got!r}")
            assert os.listdir(box) == [], ("cwd 에 상태 디렉터리를 만들었다", os.listdir(box))
            # 대조군: 홈이 절대 경로로 풀리면(LOCALAPPDATA 없음) 그 아래 `pytmux` 다.
            home = os.path.join(box, "home")
            with mock.patch.object(ipc, "IS_WINDOWS", True), \
                    mock.patch.object(ipc, "_harden_win_acl", lambda *a, **k: None), \
                    mock.patch.object(os.path, "expanduser",
                                      lambda p: home if p == "~" else p), \
                    mock.patch.dict("os.environ", {}, clear=True):
                assert ipc.default_state_dir() == os.path.join(home, "pytmux")
        finally:
            os.chdir(cwd)
