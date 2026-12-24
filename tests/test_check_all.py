"""합본 게이트(`scripts/check_all.py`)의 **판정 규칙**을 잰다.

# 왜 게이트를 또 재나

이 게이트가 틀리면 증상이 **초록불**이다 — 그리고 초록불은 아무도 안 들여다본다. 특히
두 규칙은 이 저장소가 실제로 물렸던 자리라 못박을 값이 있다:

1. **파이썬 스위트는 rc 를 믿지 않는다.** `tests/run.py` 는 실패해도 종료코드가 0 일 수
   있다(CLAUDE.md 경고). rc 로 판정하면 "N failed" 를 찍고도 통과가 된다.
2. **절단은 통과가 아니다.** 부하로 러너가 죽으면 요약줄 자체가 안 나오는데, 그때
   "실패 0건"으로 읽으면 아무것도 안 재고 초록을 준 것이다.

`check_all` 은 서브프로세스를 띄우는 도구라 여기서는 **순수 판정 함수만** 부른다
(스위트 안에서 전체 스위트를 다시 돌릴 수는 없다).
"""

import os
import sys

import harness  # noqa: F401  (경로 설정)

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "scripts"))
import check_all  # noqa: E402


async def test_python_verdict_reads_the_summary_not_the_return_code():
    # rc 0 인데 실패가 있다 — run.py 가 실제로 이렇게 끝날 수 있다.
    out = "…\n1663 passed, 4 failed, 8 skipped\n"
    assert check_all.python_suite_verdict(out, 0) == "4건 실패(통과 1663)"
    # rc 1 인데 요약은 깨끗하다(러너 뒷정리에서 난 rc) — 실패로 안 본다.
    assert check_all.python_suite_verdict("1663 passed, 0 failed\n", 1) is None
    # 시험이 띄운 자식 러너의 요약줄이 앞에 섞여도 마지막 줄(이 실행의 요약)로 판정한다.
    nested = "0 passed, 0 failed\n  PASS  x\n3543 passed, 4 failed\n"
    assert check_all.python_suite_verdict(nested, 0) == "4건 실패(통과 3543)"


async def test_python_verdict_treats_a_truncated_run_as_failure():
    """요약줄이 없으면 **아무것도 안 잰 것**이다 — 통과로 접으면 안 된다."""
    verdict = check_all.python_suite_verdict("모듈 test_server 시작…\n", 0)
    assert verdict and "요약줄" in verdict
    # 통과 0건도 같은 부류(모듈이 하나도 안 돌았다).
    assert check_all.python_suite_verdict("0 passed, 0 failed\n", 0)


async def test_cargo_verdict_fails_when_nothing_ran():
    """rc 0 + 테스트 0건은 통과가 아니라 고장이다(빈 결과 = 규칙이 안 걸렸다)."""
    ok = "test result: ok. 12 passed; 0 failed; 0 ignored; 0 measured\n"
    assert check_all.cargo_verdict(ok, 0) is None
    assert check_all.cargo_verdict("", 0)
    # 실패는 이름을 남긴다 — 요약만 주면 어느 테스트인지 다시 돌려야 안다.
    bad = "---- session_view::tests::foo stdout ----\npanicked at x\n"
    assert "foo" in check_all.cargo_verdict(bad, 101)


async def test_a_skip_we_could_not_measure_is_not_a_pass():
    """☠ 검수 2026-09-05 C-3 — **SKIP 은 rc 0 이 아니다.**

    종전에는 Git Bash 를 못 찾으면 셋이, cargo 를 못 찾으면 여섯이 조용히 빠지고도
    「✓ N단계 전부 통과」 + rc 0 이었다 — 스크립트로 이 게이트를 무는 자리는 그것을
    초록으로 읽는다. `qa/run.py` 는 같은 상황을 이미 rc 3 으로 가르고 있었고, 갈라져
    있던 것이 결함이다(한 저장소에 두 술어).

    정당한 SKIP 은 **잴 것이 애초에 없는** 자리 하나뿐이다 — p4 전용 워크스페이스의
    미러 드리프트. 그것까지 붉게 만들면 매번 상주하는 빨간 줄이 생기고, 상주하는
    빨간 줄은 곧 아무도 안 본다."""
    assert check_all.unmeasured_skips([]) == []
    assert check_all.unmeasured_skips(
        [("미러 드리프트", "git 클론이 아니다", True)]) == []
    got = check_all.unmeasured_skips([
        ("미러 드리프트", "git 클론이 아니다", True),
        ("계층 게이트", "쓸 만한 bash 가 없다", False),
        ("Rust 스위트", "cargo 를 못 찾았다", False),
    ])
    assert [n for n, _ in got] == ["계층 게이트", "Rust 스위트"], got

    # ★ 그리고 **면제는 하나뿐**이라야 한다 — 새 스텝이 조용히 면제를 달면 이 규칙이
    #   구멍만 남는다(면제를 늘리는 것은 값을 치르는 결정이라 여기서 보인다).
    # 둘째 면제(사람 결정 2026-12-10 · pytmux-897): 성능은 **기준 상자에서만** 판정한다 —
    # 다른 상자·기준값 없음·고부하는 잴 것이 없는 자리다.
    exempt = [s.name for s in check_all.steps() if s.skip_ok]
    assert exempt == ["성능 회귀", "미러 드리프트"], exempt


async def test_every_step_says_why_it_exists():
    """스텝마다 **왜 도는지**가 붙어 있어야 한다.

    이유 없는 스텝은 느려질 때 가장 먼저 지워지고, 그때 무엇을 잃는지 아무도 모른다.
    `--list` 가 사람에게 보여 주는 것이 이 문장이다.
    """
    steps = check_all.steps()
    assert steps, "스텝이 하나도 없다 — 통과가 아니라 고장이다"
    for step in steps:
        assert step.why.strip(), f"{step.name} 에 이유가 없다"
        assert step.argv, f"{step.name} 에 명령이 없다"


async def test_the_gate_covers_both_trees():
    """서버(파이썬)와 클라(Rust) **양쪽**을 도는가 — 그것이 이 파일의 존재 이유다."""
    cwds = {os.path.basename(s.cwd) for s in check_all.steps()}
    assert "client" in cwds, "Rust 클라를 안 돈다"
    assert "pytmux" in cwds, "정본(서버·파이썬)을 안 돈다"


async def test_every_step_has_a_deadline():
    """스텝마다 **시한**이 있어야 한다(pytmux-194).

    시한 없는 스텝의 침묵은 "아직 도는 중"과 구분이 안 된다 — 실제로 첫 스텝이 47분을
    매달렸고 화면은 0바이트였다. 사람은 기다리다 Ctrl-C 를 치고, 그 CL 은 관문을 안
    지나고 나간다.
    """
    for step in check_all.steps():
        secs = check_all.step_timeout(step)
        assert secs and secs > 0, f"{step.name} 에 시한이 없다"


async def test_a_hanging_step_is_killed_with_its_grandchildren():
    """매달린 스텝을 **손자까지** 걷고 FAIL 로 적는가.

    이 시험이 손자를 보는 이유가 사고의 모양 그대로다: 그날 매달린 것은 자식
    (`check_fixtures.py`)이 아니라 **손자**(`gen_client_cmds.py`)였다. 자식만
    죽이면 손자가 파이프의 쓰기 끝을 쥐고 있어 `communicate()` 가 여전히 안 돌아온다 —
    시한을 걸어 놓고도 매달리는, 가장 나쁜 모양이다.
    """
    import tempfile
    import time

    if os.name == "nt":
        return          # `start_new_session` 이 POSIX 전용이라 이 상자에선 못 잰다

    with tempfile.TemporaryDirectory() as tmp:
        pidfile = os.path.join(tmp, "grandchild.pid")
        child = (
            "import os, subprocess, sys, time\n"
            "subprocess.Popen([sys.executable, '-c',\n"
            "  \"import os,sys,time; open(sys.argv[1],'w').write(str(os.getpid()));\"\n"
            "  \"time.sleep(300)\", %r])\n"
            "sys.stdout.write('시작했다\\n'); sys.stdout.flush()\n"
            "time.sleep(300)\n" % pidfile
        )
        step = check_all.Step("매달림", [sys.executable, "-c", child],
                              os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                              "매달린 스텝을 걷는지 잰다")
        started = time.monotonic()
        out, verdict, _secs = check_all.run(step, dict(os.environ), timeout=2.0)
        elapsed = time.monotonic() - started

        assert elapsed < 30, f"시한이 안 먹었다 — {elapsed:.1f}초 매달렸다"
        assert verdict and "시한" in verdict, f"매달림을 FAIL 로 안 적었다: {verdict!r}"
        # 어디까지 갔나가 남아야 한다 — 그날 사람이 `ps` 로 트리를 떠야 알아낸 그것.
        assert "시작했다" in out, "죽이기 전 출력을 안 건졌다"

        for _ in range(100):                     # 손자가 죽었나 (최대 10초)
            if not os.path.exists(pidfile):
                time.sleep(0.1)
                continue
            pid = int(open(pidfile).read().strip() or 0)
            try:
                os.kill(pid, 0)
            except (ProcessLookupError, PermissionError):
                break
            time.sleep(0.1)
        else:
            raise AssertionError("손자가 살아남았다 — 프로세스 그룹째 안 걷었다")


async def test_perf_gate_verdict_maps_srvperf_exit_codes():
    """성능 회귀 스텝(pytmux-897) — rc 3 은 **사유가 붙은 SKIP**, rc 1 은 붉은 칸 이름을 단 실패,
    rc 0 은 PASS 줄이 있어야만 통과다(빈 출력 rc 0 = 아무것도 안 잰 것)."""
    v = check_all.srvperf_verdict(
        "기준값: x\nsrvperf check: SKIP — 기준 상자가 아니다(box abc)\n", 3)
    assert isinstance(v, check_all.Skipped) and "기준 상자가 아니다" in v, v
    ok = "…\nsrvperf check: PASS — 10칸 중 붉음 0 · 최저 속도비 0.95 · 문턱 0.80\n"
    assert check_all.srvperf_verdict(ok, 0) is None
    assert check_all.srvperf_verdict("", 0), "PASS 줄 없는 rc 0 이 통과로 접혔다"
    # 확인 재측정 전의 FAIL·RED 는 판정에 안 쓴다 — 재측정 뒤의 것만.
    out = ("  RED feed.plain  …\nsrvperf check: FAIL — 10칸 중 붉음 1\n"
           "붉은 칸이 있다 — 확인 재측정 1회(두 측정의 최선값으로 다시 판정)\n"
           "  ok  feed.plain …\n  RED render.plain …\n"
           "srvperf check: FAIL — 10칸 중 붉음 1 · 확인 재측정 뒤\n")
    v = check_all.srvperf_verdict(out, 1)
    assert not isinstance(v, check_all.Skipped)
    assert "확인 재측정 뒤" in v and "render.plain" in v and "feed.plain" not in v, v


async def test_perf_gate_runs_in_fast_and_only_judges_on_the_reference_box():
    """빠른 게이트에도 들어간다(수 초) · `--gate` 로 부른다(기준 상자 밖은 측정 없이 SKIP)."""
    step = next(s for s in check_all.steps() if s.name == "성능 회귀")
    assert not step.slow, "성능 회귀가 --fast 에서 빠졌다"
    assert step.argv[-3:] == ["check", "--quick", "--gate"], step.argv
    assert step.check is check_all.srvperf_verdict


# ── 블랙박스(Rust 서버) 스텝 — pytmux-1043 ─────────────────────────────────────
async def test_blackbox_rust_step_is_in_the_gate_and_is_not_exempt():
    """두 서버가 같은 시험을 받는 스텝이 목록에 있다 — 느린 쪽(파이썬 스위트와 같은 부류)이고,
    그 SKIP 은 「못 쟀다」라 면제가 없다(위 `exempt` 단언이 같은 것을 다른 쪽에서 잰다)."""
    step = next((s for s in check_all.steps() if s.name == "블랙박스(Rust 서버)"), None)
    assert step is not None, [s.name for s in check_all.steps()]
    assert step.argv[1:] == [os.path.join("scripts", "blackbox_servers.py"), "--server", "rust"], step.argv
    assert os.path.isfile(os.path.join(step.cwd, step.argv[1])), "스텝이 가리키는 스크립트가 없다"
    assert step.check is check_all.blackbox_rust_verdict
    assert step.slow and not step.skip_ok
    names = [s.name for s in check_all.steps()]
    assert names.index("블랙박스(Rust 서버)") > names.index("파이썬 스위트"), "넓은 것이 앞에 섰다"


async def test_blackbox_rust_verdict_needs_the_identity_line_and_the_summary():
    ok = ("서버 구현 확인(rust): rust · C:/x/pytmux-server.exe\n"
          "[rust] 53 passed, 0 failed, 0 skipped (199s)\n53 passed, 0 failed, 0 skipped\n")
    assert check_all.blackbox_rust_verdict(ok, 0) is None
    # ☠ 확인 줄이 없으면 통과가 아니다 — 스위치가 안 먹으면 파이썬 서버를 상대로 전부 통과한다.
    silent = "53 passed, 0 failed, 0 skipped\n"
    assert "확인 줄이 없다" in check_all.blackbox_rust_verdict(silent, 0)
    wrong = ("서버 구현 확인(rust): python · C:/py/pythonw.exe\n"
             "FAIL: rust 서버를 재려 했는데 답한 것은 'python' 다 — 스위치(PYTMUX_SERVER_BIN)가 안 먹었다\n"
             "0 passed, 1 failed, 0 skipped\n")
    assert "스위치" in check_all.blackbox_rust_verdict(wrong, 1)
    bad = ("서버 구현 확인(rust): rust · x\n   [rust] FAIL  test_blackbox_restart.test_x: 왜\n"
           "[rust] 50 passed, 3 failed, 0 skipped (210s)\n50 passed, 3 failed, 0 skipped\n")
    assert check_all.blackbox_rust_verdict(bad, 1) == "3건 실패(통과 50)"
    # 절단(요약줄 없음)과 통과 0건도 실패다.
    assert "요약줄" in check_all.blackbox_rust_verdict("서버 구현 확인(rust): rust · x\n", 0)
    v = check_all.blackbox_rust_verdict(
        "blackbox_servers: SKIP — cargo 를 못 찾았고 이미 구운 이진(--bin · PYTMUX_SERVER_BIN)도 없다\n", 3)
    assert isinstance(v, check_all.Skipped) and "cargo" in v, v


async def test_blackbox_rust_step_sets_the_server_switch_environment():
    """그 스텝의 스크립트가 자식에게 세우는 환경 — 스위치(`PYTMUX_SERVER_BIN`)와 번들 ConPTY,
    그리고 러너 리포트를 따로 두는 것(전체 스위트의 `reports/testrun.jsonl` 을 덮지 않는다)."""
    import blackbox_servers as bs
    base = {"PATH": "x", "NO_COLOR": "1", "PYTMUX_SERVER_BIN": "stale"}
    env = bs.server_env("rust", base, bin_path=os.path.join("client", "target", "debug", bs.BIN_NAME),
                        conpty_dir="C:/bundle", report="r.jsonl")
    assert os.path.isabs(env["PYTMUX_SERVER_BIN"]) and env["PYTMUX_SERVER_BIN"].endswith(bs.BIN_NAME)
    assert env["PYTMUX_CONPTY_DIR"] == "C:/bundle" and env["PYTMUX_TEST_REPORT"] == "r.jsonl"
    assert "NO_COLOR" not in env and env["PYTMUX_CLAUDE_USAGE_API"] == "0"
    assert base["PYTMUX_SERVER_BIN"] == "stale", "부모 환경을 고쳤다"
    # 파이썬 서버를 잴 때는 부모 셸의 스위치를 **지운다**.
    assert "PYTMUX_SERVER_BIN" not in bs.server_env("python", base)
    try:
        bs.server_env("rust", base)
    except ValueError:
        pass
    else:
        raise AssertionError("이진 없이 rust 환경을 만들었다")

    # 못 재는 자리는 사유가 있다 — 그리고 파이썬 서버는 늘 잴 수 있다.
    why = bs.skip_reason
    assert why("python", have_cargo=False, bin_given=None, conpty_dir=None, windows=True) is None
    assert "cargo" in why("rust", have_cargo=False, bin_given=None, conpty_dir="d", windows=True)
    assert why("rust", have_cargo=False, bin_given="x", conpty_dir="d", windows=True) is None
    assert "ConPTY" in why("rust", have_cargo=True, bin_given=None, conpty_dir=None, windows=True)
    assert why("rust", have_cargo=True, bin_given=None, conpty_dir=None, windows=False) is None

    # 도는 것은 (가) 소켓만 모듈 전부다(손 목록이 아니다) — 래칫과 같은 수를 본다.
    mods = bs.modules()
    assert len(mods) >= 14 and all(m.startswith("test_blackbox_") for m in mods), mods
    assert "test_blackbox_ratchet" not in mods, "서버를 안 띄우는 메타 시험이 섞였다"

    # 표와 요약 — 러너의 다섯 상태(pass·flaky·skip·fail·timeout)를 통과/실패로 가른다.
    import json
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "r.jsonl")
        rows = [("test_a.t1", "pass"), ("test_a.t2", "flaky"), ("test_b.t1", "fail"),
                ("test_b.t2", "timeout"), ("test_b.t3", "skip")]
        with open(path, "w", encoding="utf-8") as f:
            f.write(json.dumps({"kind": "start"}) + "\n")
            for label, status in rows:
                f.write(json.dumps({"kind": "result", "label": label, "status": status}) + "\n")
        got = bs.per_module(path)
        assert got["test_a"]["pass"] == 2 and got["test_a"]["flaky"] == 1 and not got["test_a"]["fail"]
        assert got["test_b"]["fail"] == 2 and got["test_b"]["skip"] == 1, got["test_b"]
        text = bs.table({"python": got, "rust": {}}, ["test_a", "test_b"])
        assert "| a | ✓ 2 (재시도 뒤 통과 1) | 안 돌았다 |" in text, text
        assert "✗ 0/2 — t1, t2 (시한)" in text, text
    assert bs.summary("x\n0 passed, 0 failed\n…\n53 passed, 2 failed, 1 skipped (1 flaky)\n") == (53, 2, 1)
    assert bs.summary("모듈 시작…\n") is None

