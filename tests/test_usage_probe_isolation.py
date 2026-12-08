"""pytmux-841 — 시험 서버가 **실 `claude` 사용량 프로브**를 띄우지 않는다.

관찰(2026-12-09 · 재현): 블랙박스 시험 서버가 기동 ~20초 뒤 숨은 실 `claude.EXE
--strict-mcp-config` 를 띄웠다(`refresh_usage → usageprobe`). 하니스는
`PYTMUX_CLAUDE_USAGE_API=0` 만 세웠는데 그것은 OAuth API 경로만 끄고, 그러면 서버는
숨은 프로브로 **폴백**한다 — 사용자가 이 상자에서 Claude 를 쓰는 중이면
`_usage_probe_allowed` 가 실 트랜스크립트 활동을 보고 문을 연다.

처방: 전용 스위치 `PYTMUX_CLAUDE_USAGE_PROBE=0`(usageprobe §끄는 스위치 — API 스위치의 뜻을
넓히지 않은 이유도 거기). 여기서 재는 것:
  ① 스위치가 서 있으면 `refresh_usage` 를 **끝까지** 지나도 실 세션 백엔드가 한 번도 안
     불린다(호출부 단언 — `_open_session` 의 가드 한 줄을 지우면 빨개진다).
  ② 대조군 — 스위치를 걷으면 같은 길이 백엔드에 닿는다(①이 공허하게 통과하지 않는다).
  ③ 서버를 띄우는 하니스가 전부 그 스위치를 세운다(러너 · 블랙박스 · 합본 게이트 자식 env ·
     그리고 API 스위치를 세우는 모든 하니스 파일).

⛔ 이 모듈은 실 프로세스를 하나도 만들지 않는다 — 백엔드 셋을 «불리면 적고 던지는» 가짜로
갈아 끼운다.
"""
import contextlib
import importlib
import os

import harness  # noqa: F401  (경로 설정)
from harness import patched

up = importlib.import_module("pytmuxlib.claude.usageprobe")
sm = importlib.import_module("pytmuxlib.claude.servermixin")
usageapi = importlib.import_module("pytmuxlib.claude.usageapi")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROBE = "PYTMUX_CLAUDE_USAGE_PROBE"
API = "PYTMUX_CLAUDE_USAGE_API"


@contextlib.contextmanager
def _env(**kv):
    """환경변수를 잠깐 세우거나(값) 걷는다(None) — 끝나면 되돌린다."""
    saved = {k: os.environ.get(k) for k in kv}
    try:
        for k, v in kv.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        yield
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


class _Spawned(Exception):
    """가짜 백엔드가 불렸다 — 실 프로세스 대신 던진다(query_usage 가 None 으로 흡수)."""


def _recording_backends(seen: list) -> dict:
    def make(name):
        def ctor(*a, **k):
            seen.append(name)
            raise _Spawned(name)
        return ctor
    return {"_PosixSession": make("posix"), "_WinSession": make("win"),
            "_WinHostSession": make("winhost")}


class _Srv(sm.ServerClaudeMixin):
    """refresh_usage 를 실제로 지나는 최소 서버 — 프로브 경로 밖의 것만 비운다."""
    _usage = None
    _usage_busy = False
    _usage_probe_err = False
    claude_statusline_bridge = False      # ccsl 다리 off — 프로브까지 내려가게
    sessions: dict = {}

    def __init__(self):
        self.errors = []

    def _probe_cwd(self):
        return None

    def _note_usage_probe(self, timings):
        pass

    def _log_error(self, where, detail="", exc=True):
        self.errors.append((where, detail))


async def _drive(seen):
    """사용자가 직접 부른 갱신(auto=False) — 물러섬·주기 게이트를 안 타는 가장 넓은 길."""
    with patched(up, **_recording_backends(seen)):
        s = _Srv()
        u = await s.refresh_usage()
        await harness.wait_for(lambda: not s._usage_busy, timeout=5.0)
    return s, u


async def test_switch_keeps_refresh_usage_from_spawning_the_real_cli():
    """① `PYTMUX_CLAUDE_USAGE_PROBE=0` 이면 refresh_usage → query_usage → _open_session 을 다
    지나도 실 세션 백엔드(= 실 `claude` spawn)가 **한 번도** 안 불린다."""
    seen: list = []
    with _env(**{PROBE: "0", API: "0"}):
        assert usageapi.disabled(), "API 경로가 열려 있으면 프로브까지 안 내려온다 — 전제가 깨졌다"
        s, u = await _drive(seen)
    assert seen == [], "스위치가 섰는데 숨은 실 claude 백엔드를 불렀다: %r" % seen
    assert u is None
    assert not s.errors, "꺼진 프로브가 예외/오류로 새었다: %r" % s.errors


async def test_without_switch_the_same_path_reaches_the_backend():
    """② 대조군 — 스위치를 걷으면 같은 길이 백엔드에 닿는다. 이것이 없으면 ①은 «원래 안
    닿는 길»을 재고 초록이 될 수 있다."""
    seen: list = []
    with _env(**{PROBE: None, API: "0"}):
        await _drive(seen)
    assert len(seen) == 1, "대조군이 백엔드에 안 닿았다 — ①의 길이 프로브까지 안 간다: %r" % seen


async def test_query_usage_honours_the_switch_without_touching_a_backend():
    """스위치는 «프로세스를 만드는 유일한 자리»(`_open_session`)에 있다 — 호출부가 무엇이든
    (`query_usage` 를 바로 부르는 새 길이 생겨도) 새지 않는다."""
    seen: list = []
    with _env(**{PROBE: "0"}), patched(up, **_recording_backends(seen)):
        assert up.disabled()
        assert up.query_usage(boot_timeout=0.1, panel_timeout=0.1) is None
    assert seen == []


async def test_suite_runner_sets_the_switch():
    """③-a 러너(`tests/run.py`)가 이 프로세스에 스위치를 세웠다 — 인프로세스 시험 서버 전부의 우산."""
    assert os.environ.get(PROBE) == "0", (
        "tests/run.py 가 %s=0 을 안 세웠다 — 시험 서버가 실 claude 를 띄운다(pytmux-841)" % PROBE)


async def test_blackbox_server_env_sets_the_switch_on_its_own():
    """③-b 별 프로세스 시험 서버(블랙박스)의 env 가 **스스로** 스위치를 싣는다.

    ⛔ 러너가 이미 `os.environ` 에 세웠으므로 그대로 재면 공허하게 통과한다 — 걷고 잰다."""
    import blackbox
    with _env(**{PROBE: None, API: None}):
        bb = blackbox.BlackboxServer()
    try:
        assert bb.env.get(PROBE) == "0", "BlackboxServer 가 %s=0 을 안 싣는다" % PROBE
        assert bb.env.get(API) == "0", "BlackboxServer 가 %s=0 을 안 싣는다" % API
    finally:
        bb.cleanup()


async def test_combined_gate_children_get_the_switch():
    """③-c 합본 게이트의 자식 env(cargo 스텝이 띄우는 파이썬 서버까지) — 맨 셸 모양으로 잰다."""
    import sys
    sys.path.insert(0, os.path.join(ROOT, "scripts"))
    check_all = importlib.import_module("check_all")
    with _env(**{PROBE: None, API: None}):
        env = check_all.child_env()
    assert env.get(PROBE) == "0", "check_all.child_env 가 %s=0 을 안 준다" % PROBE


async def test_every_harness_that_turns_off_the_api_also_turns_off_the_probe():
    """③-d 원장 — API 스위치(`PYTMUX_CLAUDE_USAGE_API`)를 세우는 하니스 파일은 프로브
    스위치도 세운다. 그 한 줄만 베껴 가는 새 하니스가 이 결함을 다시 들이지 않게.

    시험 모듈(`test_*.py`)은 스위치를 **재려고** 만지므로 대상 밖이다."""
    roots = [os.path.join(ROOT, d) for d in ("tests", "qa", "scripts",
                                             os.path.join(".claude", "skills"))]
    offenders, seen_files = [], []
    for r in roots:
        for dp, dns, fns in os.walk(r):
            dns[:] = [d for d in dns if d not in ("__pycache__", "out", "fixtures")]
            for fn in fns:
                if not fn.endswith(".py") or fn.startswith("test_"):
                    continue
                p = os.path.join(dp, fn)
                try:
                    with open(p, encoding="utf-8") as f:
                        src = f.read()
                except (OSError, UnicodeDecodeError):
                    continue
                if API in src:
                    seen_files.append(os.path.relpath(p, ROOT))
                    if PROBE not in src:
                        offenders.append(os.path.relpath(p, ROOT))
    # 대조군 — 원장이 실제로 하니스들을 보고 있다(경로가 바뀌어 0 개를 훑으면 공허 통과).
    for must in (os.path.join("tests", "run.py"), os.path.join("qa", "env.py"),
                 os.path.join("scripts", "check_all.py")):
        assert must in seen_files, "원장이 %s 를 못 봤다: %r" % (must, seen_files)
    assert not offenders, "API 스위치만 끄고 프로브는 안 끄는 하니스: %r" % offenders
