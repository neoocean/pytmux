"""scripts/srvperf.py — 서버 성능 하니스와 로컬 회귀 관문(pytmux-897) 자체를 잰다.

수치(상자 의존)는 보지 않는다. 보는 것:
  ① 워크로드가 결정적이다(같은 인자 = 같은 바이트) · 크기 · 각자의 신호(SGR 꼴)가 있다.
  ② 리포트 모양(칸 · 단위 · 방향 · 환경 · JSON 직렬화 · 사람용 요약).
  ③ 비교기 — 같음 pass · 문턱 안 pass · 문턱 밖 fail · 방향(작을수록 좋은 칸) · SKIP 사유.
  ④ **뮤테이션** — 실제 코드에 느려짐을 넣으면 관문이 붉어지고, 빼면(되돌리면) 초록이다.
  ⑤ CLI — 격리(PYTMUX_HOME 스크래치) · 기준값 없으면 rc 3 과 SKIP 사유 · 기준값 왕복.
"""
import asyncio
import importlib
import json
import os
import subprocess
import sys
import tempfile
import time

import harness

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (os.path.join(_ROOT, "scripts"), os.path.join(_ROOT, "scripts", "poc")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
srvperf = importlib.import_module("srvperf")
wl = importlib.import_module("perf_workloads")

_TINY = dict(mb=0.05, reps=1, echo=20, render_frames=2)


# ---------------------------------------------------------------- ① 워크로드
async def test_workloads_are_deterministic_and_sized():
    for name in wl.STREAMS:
        a = wl.generate(name, 30000)
        b = wl.generate(name, 30000)
        assert a == b, f"{name}: 같은 인자인데 바이트가 다르다"
        assert wl.digest(a) == wl.digest(b)
        assert len(a) >= 30000, (name, len(a))
        # 목표를 크게 넘지 않는다(한 줄/한 프레임 이내).
        assert len(a) < 30000 + 40000, (name, len(a))
    digests = {wl.digest(wl.generate(n, 30000)) for n in wl.STREAMS}
    assert len(digests) == len(wl.STREAMS), "서로 다른 워크로드가 같은 바이트다"


async def test_workloads_carry_their_signature():
    g = lambda n: wl.generate(n, 20000)   # noqa: E731
    assert b"\x1b[" not in g("plain"), "plain 에 이스케이프가 있다"
    assert b"\x1b[38;5;" in g("color-256") and b"\x1b[38;2;" not in g("color-256")
    assert b"\x1b[38;2;" in g("color-truecolor")
    assert b"\x1b[32m" in g("color-ansi16") and b"38;5;" not in g("color-ansi16")
    dense = g("color-dense")
    assert dense.count(b"\x1b[38;5;") >= dense.count(b"\r\n") * 100   # 글자마다 SGR
    busy = g("claude_busy")
    assert busy.startswith(b"\x1b[?1049h") and busy.endswith(b"\x1b[?1049l")
    for n in ("plain", "color-ansi16", "color-256", "color-truecolor", "color-dense", "wide"):
        assert g(n).endswith(b"\r\n"), f"{n}: 줄 경계에서 끊지 않았다"
    # wide(pytmux-925) — 넓은 글자(한글 음절)가 글의 대부분이다.
    wide = g("wide").decode()
    assert sum(1 for c in wide if "가" <= c <= "힣") * 2 > len(wide) // 2, "넓은 글자가 적다"
    # 워크로드 번호가 문서 §5.1 과 같다.
    assert {n: wl.STREAMS[n][0] for n in wl.STREAMS} == {
        "plain": "W1", "color-ansi16": "W2", "color-256": "W2", "color-truecolor": "W2",
        "color-dense": "W2", "wide": "W2", "claude_busy": "W3"}


# ---------------------------------------------------------------- ② 리포트 모양
async def test_report_shape():
    rep = srvperf.measure("quick", **_TINY)
    json.loads(json.dumps(rep, ensure_ascii=False))       # 직렬화 가능
    assert rep["schema"] == srvperf.SCHEMA and rep["mode"] == "quick"
    for k in ("box", "os", "python", "impl", "processor", "cpu_count", "calib_ms"):
        assert k in rep["env"], k
    assert rep["env"]["calib_ms"] > 0
    m = rep["metrics"]
    want = ({f"feed.{n}" for n in wl.STREAMS}
            | {f"render.{n}" for n in srvperf.RENDER_STREAMS} | {"echo.p50"})
    assert set(m) == want, set(m) ^ want
    for k, v in m.items():
        assert v["median"] > 0, k
        assert v["better"] == ("higher" if k.startswith("feed.") else "lower"), k
        assert v["min"] <= v["median"] <= v["max"], k
        assert v["noise"] >= 0 and v["n"] == 1, k
    for n, w in rep["workloads"].items():
        assert w["sha"] == wl.digest(wl.generate(n, int(_TINY["mb"] * 1e6))), n
    assert set(rep["info"]["fanout_frame_msg_ms"]) == {"1", "2", "4"}
    assert rep["info"]["echo"]["p99_us"] >= rep["info"]["echo"]["p50_us"] > 0
    assert "W4" in rep["unmeasured"], "못 잰 것이 리포트에서 사라졌다"
    s = srvperf.summarize(rep)
    for n in wl.STREAMS:
        assert f"feed.{n}" in s, n
    assert "못 잰 것" in s and "소음" in s and rep["env"]["python"] in s


# ---------------------------------------------------------------- ③ 비교기
async def test_compare_verdicts():
    base = srvperf._fake_report()
    assert srvperf.compare(base, srvperf._fake_report())["verdict"] == "pass"
    assert srvperf.compare(base, srvperf._fake_report(1.10))["verdict"] == "pass"
    v = srvperf.compare(base, srvperf._fake_report(1.5))
    assert v["verdict"] == "fail"
    # 두 방향 다 붉다 — 클수록 좋은 MB/s 도, 작을수록 좋은 ms 도.
    assert {r["metric"] for r in v["rows"] if not r["ok"]} == {"feed.plain", "render.plain"}
    # 빨라진 것은 붉지 않다.
    assert srvperf.compare(base, srvperf._fake_report(0.5))["verdict"] == "pass"
    # 문턱은 인자로 바뀐다.
    assert srvperf.compare(base, srvperf._fake_report(1.10), tolerance=0.05)["verdict"] == "fail"
    out = srvperf.format_verdict(v)
    assert "FAIL" in out and "RED" in out


async def test_compare_one_direction_only():
    base = srvperf._fake_report()
    cur = srvperf._fake_report()
    cur["metrics"]["render.plain"]["best"] = 3.0 * 1.5       # ms 만 느려짐
    v = srvperf.compare(base, cur)
    assert v["verdict"] == "fail"
    assert [r["metric"] for r in v["rows"] if not r["ok"]] == ["render.plain"]
    cur = srvperf._fake_report()
    del cur["metrics"]["feed.plain"]                          # 칸이 사라짐 = 붉음
    assert srvperf.compare(base, cur)["verdict"] == "fail"
    # 새 칸(기준값에 없음 · pytmux-925 feed.wide)은 붉히지 않되 요약에 «관문 밖» 으로 남는다
    cur = srvperf._fake_report()
    cur["metrics"]["feed.wide"] = dict(cur["metrics"]["feed.plain"])
    v = srvperf.compare(base, cur)
    assert v["verdict"] == "pass"
    new = [r for r in v["rows"] if r["metric"] == "feed.wide"]
    assert len(new) == 1 and new[0]["ratio"] is None and "관문 밖" in new[0]["note"]
    assert "관문 밖" in srvperf.format_verdict(v)


async def test_gate_uses_best_not_median():
    """관문은 최선값을 본다 — 중앙값만 느린(한두 반복이 방해받은) 측정은 붉지 않다."""
    base = srvperf._fake_report()
    cur = srvperf._fake_report()
    cur["metrics"]["feed.plain"]["median"] = 10.0 / 1.6       # 중앙값은 크게 느림
    assert srvperf.compare(base, cur)["verdict"] == "pass"
    cur["metrics"]["feed.plain"]["best"] = 10.0 / 1.6         # 최선값도 느리면 붉다
    assert srvperf.compare(base, cur)["verdict"] == "fail"


async def test_confirm_merge_clears_noise_but_keeps_regression():
    base = srvperf._fake_report()
    noisy = srvperf._fake_report(1.5)            # 첫 측정만 튐
    clean = srvperf._fake_report(1.02)
    assert srvperf.compare(base, noisy)["verdict"] == "fail"
    merged = srvperf.merge_confirm(noisy, clean)
    assert merged["confirmed"] is True
    assert srvperf.compare(base, merged)["verdict"] == "pass"
    # 진짜 회귀는 두 번 다 느리다 → 합쳐도 붉다.
    merged = srvperf.merge_confirm(srvperf._fake_report(1.5), srvperf._fake_report(1.45))
    assert srvperf.compare(base, merged)["verdict"] == "fail"
    # 방향: ms 칸은 작은 쪽을 고른다.
    assert merged["metrics"]["render.plain"]["best"] == 3.0 * 1.45


async def test_compare_skip_reasons():
    cur = srvperf._fake_report()
    cases = {
        "기준값 없음": None,
        "다른 상자": srvperf._fake_report(box="other"),
        "측정 인자": srvperf._fake_report(mode="full"),
    }
    for word, base in cases.items():
        v = srvperf.compare(base, cur)
        assert v["verdict"] == "skip" and word in v["reason"], (word, v)
        assert "SKIP" in srvperf.format_verdict(v)
    base = srvperf._fake_report()
    base["env"]["python"] = "3.12.1"
    assert "파이썬" in srvperf.compare(base, cur)["reason"]
    busy = srvperf._fake_report()
    busy["env"]["calib_ms"] = 5.0 * 2                          # 상자가 두 배 느리게 돈다
    assert "느리게" in srvperf.compare(srvperf._fake_report(), busy)["reason"]
    loaded = srvperf._fake_report()
    loaded["env"]["load1"] = 50.0
    assert "바쁘다" in srvperf.compare(srvperf._fake_report(), loaded)["reason"]
    base = srvperf._fake_report()
    base["schema"] = "old/0"
    assert "형식" in srvperf.compare(base, cur)["reason"]


async def test_judge_under_load_skips_only_the_load_reasons():
    """`judge_under_load` 는 부하 사유 둘만 건너뛴다 — 관문 기본값은 그대로 접고, 다른 사유
    (다른 상자 · 다른 모드)는 이 스위치로도 안 넘어간다(pytmux-1051~1054)."""
    base = srvperf._fake_report()
    for mark, key, val in (("바쁘다", "load1", 50.0), ("부하 의심", "calib_ms", 5.0 * 2)):
        cur = srvperf._fake_report(1.5)
        cur["env"][key] = val
        v = srvperf.compare(base, cur)
        assert v["verdict"] == "skip" and mark in v["reason"], v
        assert mark in srvperf.load_skip_reason(base, cur)
        assert srvperf.compare(base, cur, judge_under_load=True)["verdict"] == "fail"
        same = srvperf._fake_report()
        same["env"][key] = val
        assert srvperf.compare(base, same, judge_under_load=True)["verdict"] == "pass"
    assert srvperf.load_skip_reason(base, srvperf._fake_report()) is None
    other = srvperf._fake_report(box="other")
    other["env"]["load1"] = 50.0
    v = srvperf.compare(base, other, judge_under_load=True)
    assert v["verdict"] == "skip" and "다른 상자" in v["reason"], v
    assert srvperf.compare(base, srvperf._fake_report(mode="full"),
                           judge_under_load=True)["verdict"] == "skip"


async def test_injected_baseline_is_refused():
    rep = srvperf._fake_report()
    rep["injected_slowdown"] = 2.0
    with tempfile.TemporaryDirectory() as d:
        try:
            srvperf.write_baseline(rep, os.path.join(d, "b.json"))
        except ValueError:
            pass
        else:
            raise AssertionError("느려짐 주입 측정이 기준값으로 써졌다")


# ---------------------------------------------------------------- ④ 뮤테이션
async def test_gate_bites_on_injected_slowdown_and_restores():
    from pytmuxlib.model import Pane
    feed0, render0 = Pane.feed, Pane.render
    only = {"plain", "color-256"}
    base = srvperf.measure("quick", only=only, **_TINY)
    slow = srvperf.measure("quick", only=only, slowdown=3.0, **_TINY)
    assert slow["injected_slowdown"] == 3.0
    # 부하와 무관하게 잰다 — 바쁜 상자에서 관문은 판정을 접지만(SKIP) 여기서 묻는 것은
    # 「측정이 ×3 을 무는가」다. 기본값으로 부르면 그 SKIP 이 실패로 읽힌다(pytmux-1052).
    v = srvperf.compare(base, slow, judge_under_load=True)
    assert v["verdict"] == "fail", srvperf.format_verdict(v)
    assert Pane.feed is feed0 and Pane.render is render0, "주입이 되돌려지지 않았다"


async def test_gate_bites_on_slow_sgr_code():
    """실제 코드 한 곳(SGR 적용)에 느린 코드를 넣으면 색 워크로드가 붉고 plain 은 아니다 —
    관문이 «어디가» 느려졌는지 가린다. 블록이 끝나면 되돌아가 다시 초록이다."""
    from pytmuxlib import nativescreen
    cls = nativescreen._NativeBase
    orig = cls.select_graphic_rendition

    def slow_sgr(self, *attrs, **kw):
        srvperf._busy_wait(40e-6)
        return orig(self, *attrs, **kw)

    only = {"plain", "color-256"}
    kw = dict(only=only, mb=0.1, reps=3, echo=0, render_frames=2)
    base = srvperf.measure("quick", **kw)
    with harness.patched(cls, select_graphic_rendition=slow_sgr):
        slow = srvperf.measure("quick", **kw)
    after = srvperf.measure("quick", **kw)
    # 양성 단언(색 워크로드가 붉다)은 부하와 무관하게 잰다 — SGR 한 번에 40µs 는 소음보다 훨씬 크다.
    v = srvperf.compare(base, slow, judge_under_load=True)
    red = {r["metric"] for r in v["rows"] if not r["ok"]}
    assert "feed.color-256" in red, srvperf.format_verdict(v)
    assert cls.select_graphic_rendition is orig
    # 음성 단언 둘(plain 은 안 붉다 · 되돌린 뒤 다시 초록)은 소음에 약하다 — 상자가 바쁘면 관문과
    # 같은 까닭으로 접는다. 조용히 지나가지 않고 사유를 남긴다(pytmux-1053).
    busy = srvperf.load_skip_reason(base, slow) or srvperf.load_skip_reason(base, after)
    if busy:
        from run import skip
        skip(f"음성 단언(plain 은 안 붉다 · 되돌린 뒤 초록)은 못 쟀다 — {busy}")
    assert "feed.plain" not in red, srvperf.format_verdict(v)
    v2 = srvperf.compare(base, after, tolerance=0.5)   # 아주 작은 측정이라 문턱을 넉넉히
    assert "feed.color-256" not in {r["metric"] for r in v2["rows"] if not r["ok"]}, \
        srvperf.format_verdict(v2)


async def test_selftest_passes():
    assert srvperf.selftest() == []


# ---------------------------------------------------------------- ⑤ CLI · 격리
def _cli(*args, env_extra=None, timeout=120):
    env = dict(os.environ)
    env.pop("NO_COLOR", None)
    env.update(env_extra or {})
    return subprocess.run([sys.executable, os.path.join(_ROOT, "scripts", "srvperf.py"), *args],
                          capture_output=True, text=True, encoding="utf-8", env=env,
                          timeout=timeout)


async def test_isolated_home_points_state_into_scratch():
    before = os.environ.get("PYTMUX_HOME")
    from pytmuxlib import ipc
    with srvperf.isolated_home() as scratch:
        sd = os.path.realpath(ipc.default_state_dir())
        assert os.path.commonpath([sd, os.path.realpath(scratch)]) == os.path.realpath(scratch)
        assert os.path.getsize(os.environ["PYTMUX_CONFIG"]) == 0
    assert os.environ.get("PYTMUX_HOME") == before, "PYTMUX_HOME 을 되돌리지 않았다"
    assert not os.path.exists(scratch), "스크래치를 안 지웠다"


async def test_cli_check_without_baseline_is_skip_with_reason():
    with tempfile.TemporaryDirectory() as d:
        missing = os.path.join(d, "nope.json")
        r = _cli("check", "--quick", "--mb", "0.03", "--reps", "1", "--baseline", missing)
        assert r.returncode == 3, (r.returncode, r.stdout, r.stderr)
        assert "SKIP" in r.stdout and "기준값 없음" in r.stdout, r.stdout


async def test_cli_baseline_roundtrip_and_mutation():
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "base.json")
        common = ("--quick", "--mb", "0.05", "--reps", "1", "--baseline", path)
        r = _cli("baseline", *common)
        assert r.returncode == 0, r.stdout + r.stderr
        rep = srvperf.read_baseline(path)
        assert rep["schema"] == srvperf.SCHEMA and rep["metrics"]
        t0 = time.time()
        r = _cli("check", *common, "--inject-slowdown", "3")
        if r.returncode == 3 and ("부하 의심" in r.stdout or "상자가 바쁘다" in r.stdout):
            # 관문이 부하 때문에 판정을 접는 길은 **둘**이다 — 기준값을 잰 직후보다 느려졌거나
            # (부하 의심) 1분 부하가 문턱을 넘었거나(상자가 바쁘다). 어느 쪽이든 주입한 느려짐을
            # CLI 가 잡는지 잴 수 없다. 실패가 아니라 «못 쟀다» 다(pytmux-1022 — 처음 고칠 때
            # 앞엣것만 받아 부하가 늘 높은 맥에서 재발했다).
            from run import skip
            why = "부하 의심" if "부하 의심" in r.stdout else "상자가 바쁘다"
            skip(f"상자 부하로 srvperf 가 판정을 접었다(rc 3 · {why})")
        assert r.returncode == 1, (r.returncode, r.stdout, r.stderr)
        assert "FAIL" in r.stdout and "RED" in r.stdout, r.stdout
        assert "확인 재측정 뒤" in r.stdout, "붉은 판정이 확인 재측정을 안 거쳤다"
        assert time.time() - t0 < 120


async def test_cli_selftest():
    r = _cli("selftest")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "srvperf selftest: PASS" in r.stdout, r.stdout


# ---------------------------------------------------------------- ⑥ 목표 · 기준 상자
async def test_targets_are_reported_not_gated():
    """목표 표(사람 결정 2026-12-10)는 리포트 칸이다 — 미달이어도 관문은 기준값 비교만 한다."""
    assert srvperf.TARGETS == {
        "feed.color-256": (">=", 3.0), "feed.color-truecolor": (">=", 2.1),
        "render.plain": ("<=", 2.0), "render.color-256": ("<=", 2.0),
        "render.claude_busy": ("<=", 2.0)}
    metrics = {"feed.color-256": {"unit": "MB/s", "better": "higher", "median": 2.0, "best": 2.4},
               "render.plain": {"unit": "ms/frame", "better": "lower", "median": 3.0, "best": 1.9}}
    rows = {r["metric"]: r for r in srvperf.target_rows(metrics)}
    assert set(rows) == {"feed.color-256", "render.plain"}      # 없는 칸은 건너뛴다
    assert rows["feed.color-256"]["met"] is False and rows["feed.color-256"]["value"] == 2.4
    assert rows["render.plain"]["met"] is True
    # 합성 리포트의 render.plain(3.0 ms)은 목표 미달이지만 같은 값끼리의 관문은 통과다.
    fake = srvperf._fake_report()
    assert not srvperf.target_rows(fake["metrics"])[0]["met"]
    assert srvperf.compare(srvperf._fake_report(), fake)["verdict"] == "pass", \
        "목표 미달이 관문을 붉혔다"
    rep = srvperf.measure("quick", only={"color-256"}, **_TINY)
    assert [t["metric"] for t in rep["targets"]] == ["feed.color-256", "render.color-256"]
    s = srvperf.summarize(rep)
    assert "목표(보고만 · 관문 아님)" in s and ("달성" in s or "미달" in s), s


async def test_gate_preflight_only_judges_on_the_reference_box():
    base = srvperf._fake_report(box="af586bd1dd")
    assert "af586bd1dd" in srvperf.REFERENCE_BOXES
    assert srvperf.gate_preflight(base, "af586bd1dd", gate=True) is None
    why = srvperf.gate_preflight(srvperf._fake_report(box="other"), "other", gate=True)
    assert why and "기준 상자가 아니다" in why, why
    # --gate 가 없으면 어느 상자든 제 기준값으로 판정한다.
    assert srvperf.gate_preflight(srvperf._fake_report(box="other"), "other", gate=False) is None
    assert "기준값 없음" in srvperf.gate_preflight(None, "af586bd1dd", gate=True)
    assert "다른 상자" in srvperf.gate_preflight(base, "zzz", gate=False)
    saved = os.environ.get("PYTMUX_PERF_GATE_ANY_BOX")
    os.environ["PYTMUX_PERF_GATE_ANY_BOX"] = "1"
    try:
        assert srvperf.gate_preflight(srvperf._fake_report(box="o"), "o", gate=True) is None
    finally:
        if saved is None:
            os.environ.pop("PYTMUX_PERF_GATE_ANY_BOX", None)
        else:
            os.environ["PYTMUX_PERF_GATE_ANY_BOX"] = saved


async def test_cli_gate_skips_without_measuring_when_no_baseline():
    with tempfile.TemporaryDirectory() as d:
        t0 = time.time()
        r = _cli("check", "--quick", "--gate", "--baseline", os.path.join(d, "none.json"))
        assert r.returncode == 3, (r.returncode, r.stdout, r.stderr)
        assert "srvperf check: SKIP — " in r.stdout, r.stdout
        assert "rep 1/" not in r.stdout, "SKIP 할 것을 먼저 쟀다"
        assert time.time() - t0 < 60


# ---------------------------------------------------------------- ⑦ 끝단 하니스의 부품
async def test_flood_child_writes_markers_and_result():
    flood = os.path.join(_ROOT, "scripts", "poc", "perf_flood.py")
    with tempfile.TemporaryDirectory() as d:
        res = os.path.join(d, "r.json")
        r = subprocess.run([sys.executable, flood, "color-256", "0.1", res, "T9"],
                           capture_output=True, timeout=60)
        assert r.returncode == 0, r.stderr
        out = r.stdout
        assert b"FLOODBEGINT9" in out and out.rstrip().endswith(b"FLOODENDT9"), out[-60:]
        assert b"\x1b[38;5;" in out
        with open(res, encoding="utf-8") as f:
            got = json.load(f)
        assert got["bytes"] >= 65536 and got["write_s"] >= 0 and got["wall0"] > 0


async def test_e2e_parts():
    e2e = importlib.import_module("srvperf_e2e")
    assert e2e.cpu_seconds(os.getpid()) > 0
    m = {"t": "screen-delta", "pane": 3, "rows": [[0, [["xxx", {}]]]]}
    assert "xxx" in e2e.frame_text(m) and "xxx" in e2e.frame_text(m, 3)
    assert e2e.frame_text(m, 4) == "" and e2e.frame_text({"t": "layout"}) == ""
    assert e2e._lat([3.0, 1.0, 2.0])["p50"] == 2.0 and e2e._lat([]) == {"n": 0}
    rep = {"env": {"os": "X", "os_release": "1", "processor": "p", "python": "3"},
           "isolation": {"state_dir_inside_home": True, "pty_host": "제품 기본"},
           "results": {"W5_idle_e1_ms": {"n": 2, "p50": 1.0, "p95": 1.2, "p99": 1.3},
                       "W1_plain": [{"mb_s": 6.0}], "W2_color256": [{"mb_s": 2.0}],
                       "W7_color256_by_clients": {"1": {"mb_s": 2.0}},
                       "W6b_flood_e1_ms": {"n": 5, "p50": 9.0, "p95": 20.0, "p99": 30.0,
                                           "flood_still_running_at_end": True},
                       "W4_idle_20panes": {"panes_created": 20, "cpu_pct": {"spawned:1": 1.0},
                                           "frames_per_s": 0.0}},
           "cleanup_left_pids": [], "leftover_endpoints": [],
           "unmeasured": {"W6a": "같은 패널 — 사유", "loop_p95": "루프 — 사유"}}
    s = e2e.summarize_e2e(rep)
    for word in ("W5", "W1", "W2", "W7", "W6b", "W4", "남은 pid []", "못 잰 것"):
        assert word in s, (word, s)


class _FakeBB:
    """`BlackboxServer` 자리의 가짜 — 서버를 띄우지 않고 `run_e2e` 의 배선만 잰다(pytmux-1043)."""
    seen = {"impl": "rust", "expected": "rust", "pid": 1, "image": "x/pytmux-server"}
    started = 0

    def __init__(self):
        self.home = tempfile.mkdtemp(prefix="pbb-fake-")
        self.state_dir = os.path.join(self.home, "state")
        os.makedirs(self.state_dir)
        self.env = {"PYTMUX_HOME": self.home, "PYTMUX_SERVER_BIN": type(self).bin_path,
                    "PYTMUX_CONPTY_DIR": "C:/bundle", "PYTMUX_PTY_HOST": "0"}
        self.endpoint = None

    def _with_env(self, fn):
        return self.state_dir

    async def start(self):
        type(self).started += 1

    def server_identity(self):
        return dict(type(self).seen)

    def start_failure_context(self):
        return ""

    def error_log_tracebacks(self):
        return []

    def stop(self):
        return []

    def cleanup(self):
        import shutil
        shutil.rmtree(self.home, ignore_errors=True)


async def test_e2e_report_names_the_server_under_test():
    """끝단 리포트의 `env.server` — 구현(`python`|`rust`)과 이진 식별값(pytmux-1043).

    수치만 남고 «어느 이진을 쟀나» 가 없으면 두 서버의 표를 나란히 놓을 수 없다. 그리고 스위치가
    안 먹어 다른 구현이 떴으면 **재지 않는다** — 그 수치를 이 구현의 이름으로 싣지 않는다."""
    import blackbox
    e2e = importlib.import_module("srvperf_e2e")
    assert blackbox.describe_server({}) == {"impl": "python", "bin": blackbox.PYTMUX_PY}
    with tempfile.TemporaryDirectory() as d:
        binp = os.path.join(d, "pytmux-server.exe")
        with open(binp, "wb") as f:
            f.write(b"not a real server" * 7)
        got = blackbox.describe_server({"PYTMUX_SERVER_BIN": binp})
        assert got["impl"] == "rust" and got["bin"] == os.path.abspath(binp), got
        assert got["bin_size"] == 17 * 7 and len(got["bin_sha256"]) == 16, got
        assert got["bin_mtime"].endswith("Z"), got
        # 없는 파일은 «rust» 라고만 하고 식별값 대신 까닭을 싣는다(조용히 비우지 않는다).
        missing = blackbox.describe_server({"PYTMUX_SERVER_BIN": binp + ".nope"})
        assert missing["impl"] == "rust" and "bin_error" in missing and "bin_sha256" not in missing

        # 실제로 뜬 것을 가르는 술어 — 스위치로 준 이진과 같은 파일이면 rust.
        assert blackbox.impl_of_image(binp, binp) == "rust"
        assert blackbox.impl_of_image(r"C:\Program Files\x\pytmux-server.exe") == "rust"
        assert blackbox.impl_of_image("/opt/x/pytmux-server --socket /tmp/a.sock server") == "rust"
        assert blackbox.impl_of_image(r"C:\Py 313\pythonw.exe", binp) == "python"
        assert blackbox.impl_of_image("/usr/bin/python3.13 /r/pytmux.py --socket /tmp/a server") == "python"
        assert blackbox.impl_of_image(None) == "unknown" and blackbox.impl_of_image("cmd.exe") == "unknown"

        # 배선: run_e2e 가 그 값을 리포트 env 에 싣고, 뜬 것이 다르면 재지 않는다.
        _FakeBB.bin_path = binp
        measured = []

        async def fake_measure(bb, p, log):
            measured.append(1)
            return {}

        with harness.patched(blackbox, BlackboxServer=_FakeBB), \
                harness.patched(e2e, _measure=fake_measure):
            _FakeBB.seen = {"impl": "rust", "expected": "rust", "pid": 1, "image": binp}
            # `run_e2e` 는 제 손으로 이벤트 루프를 돈다(`asyncio.run`) — 이 시험의 루프 밖 스레드에서 부른다.
            run = lambda: asyncio.to_thread(e2e.run_e2e, {"echo": 1}, lambda s: None)  # noqa: E731
            rep = await run()
            assert rep["env"]["server"]["impl"] == "rust", rep["env"]
            assert rep["env"]["server"]["bin_sha256"] == got["bin_sha256"], rep["env"]
            assert rep["server_observed"]["impl"] == "rust" and measured == [1], rep
            assert "error" not in rep, rep.get("error")
            line = e2e.summarize_e2e(rep).splitlines()[1]
            assert line.startswith("서버: rust") and got["bin_sha256"] in line, line

            _FakeBB.seen = {"impl": "python", "expected": "rust", "pid": 1, "image": "pythonw.exe"}
            rep = await run()
            assert "서버 구현 불일치" in rep.get("error", ""), rep.get("error")
            assert measured == [1] and "results" not in rep, "다른 구현이 떴는데 쟀다"
    # 옛 리포트(칸 없음)와 파이썬 서버는 같은 줄이다.
    assert e2e.server_line({"env": {}}) == "서버: python(정본)"


async def test_cli_e2e_only_skips_the_in_process_measure():
    """`run --e2e-only` — 끝단만 잰다(pytmux-1043). 프로세스 안 측정은 파이썬 서버의 핫패스라
    서버 구현을 바꿔도 같은 값이다. 상자의 «지금 속도»(보정 루프·부하)는 앞뒤로 싣는다."""
    from unittest.mock import patch
    e2e = importlib.import_module("srvperf_e2e")
    calls = []

    def fake_run(params=None, log=print):
        calls.append(params)
        return {"env": {"os": "X", "os_release": "1", "processor": "p", "python": "3",
                        "server": {"impl": "python"}},
                "isolation": {"state_dir_inside_home": True, "pty_host": "제품 기본"},
                "results": {}, "cleanup_left_pids": [], "leftover_endpoints": [],
                "unmeasured": {"W6a": "같은 패널 — 사유"}}

    def boom(*a, **k):
        raise AssertionError("--e2e-only 인데 프로세스 안 측정을 돌았다")

    with tempfile.TemporaryDirectory() as d, patch.object(srvperf, "measure", boom), \
            patch.object(e2e, "run_e2e", fake_run):
        out = os.path.join(d, "r.json")
        assert srvperf.main(["run", "--e2e-only", "--e2e-small", "--json", out]) == 0
        with open(out, encoding="utf-8") as f:
            rep = json.load(f)
        assert rep["mode"] == "e2e-only" and "metrics" not in rep, sorted(rep)
        assert rep["e2e"]["env"]["server"]["impl"] == "python"
        assert rep["env"]["calib_ms"] > 0 and rep["env_after"]["calib_ms"] > 0
        assert calls == [srvperf.E2E_SMALL], calls
        calls.clear()
        assert srvperf.main(["run", "--e2e-only", "--json", out]) == 0
        assert calls == [None], "작게(--e2e-small)가 아닌데 인자를 줄였다"
        # `--e2e-set` 은 그 키만 덮는다(작은 값 위에도) — 빠른 서버에서 폭주를 길게 잡는 손잡이다.
        calls.clear()
        assert srvperf.main(["run", "--e2e-only", "--e2e-set", "w6_mb=400", "--e2e-set", "reps=5",
                             "--json", out]) == 0
        assert calls == [{"w6_mb": 400.0, "reps": 5}], calls
        calls.clear()
        assert srvperf.main(["run", "--e2e-only", "--e2e-small", "--e2e-set", "w6_mb=400",
                             "--json", out]) == 0
        assert calls == [{**srvperf.E2E_SMALL, "w6_mb": 400.0}], calls
        # 모르는 키·모양이 틀린 값은 재지 않고 사용 오류다(오타가 기본값으로 재지 않게).
        calls.clear()
        assert srvperf.main(["run", "--e2e-only", "--e2e-set", "w6mb=400", "--json", out]) == 2
        assert srvperf.main(["run", "--e2e-only", "--e2e-set", "w6_mb", "--json", out]) == 2
        assert calls == [], "사용 오류인데 쟀다"
        # 끝단이 실패(오류 · 남은 pid)면 rc 1 이다.
        with patch.object(e2e, "run_e2e", lambda params=None, log=print: {
                **fake_run(), "error": "x"}):
            assert srvperf.main(["run", "--e2e-only", "--json", out]) == 1


async def test_e2e_never_kills_by_name():
    """끝단 하니스는 이름으로 프로세스를 죽이지 않는다(root CLAUDE.md ⛔) — 정리는 blackbox 의
    `stop()`(kill-server --yes + 홈의 pid 파일) 한 길이다."""
    with open(os.path.join(_ROOT, "scripts", "srvperf_e2e.py"), encoding="utf-8") as f:
        src = f.read()
    for bad in ("taskkill", "pkill", "killall", "Stop-Process", "os.kill(", "/IM "):
        assert bad not in src, bad
    assert "bb.stop()" in src and "BlackboxServer" in src


async def test_opt_in_cases_list_and_smoke():
    from contextlib import redirect_stdout
    from io import StringIO
    from unittest.mock import patch

    from pytmuxlib import proc
    from pytmuxlib.model import Pane
    from pytmuxlib.server import Server
    from perf_report import compare_reports
    from srvperf_cases import measure_cases

    names = ("parser-box", "parser-korean", "parser-mixed", "parser-claude",
             "flush-claude-front", "flush-claude-back", "autorename", "search-100k",
             "state-10k", "state-100k")
    listed = StringIO()
    with redirect_stdout(listed):
        assert srvperf.main(["cases", "--list"]) == 0
    assert [line.split()[0] for line in listed.getvalue().splitlines()] == list(names)

    with srvperf.isolated_home():
        rep = await measure_cases(names, reps=1, small=True)
        assert set(rep["workloads"]) == set(names)
        assert set(rep["unmeasured"]) == (set() if proc.IS_WINDOWS else {"autorename"})
        m = rep["metrics"]
        assert all(metric["n"] == 1 for metric in m.values())
        assert all(m[f"{name}.throughput"]["median"] > 0 for name in names[:4])
        assert m["flush-claude-front.panes_flushed"]["median"] == 2
        assert m["flush-claude-back.panes_flushed"]["median"] == 0
        assert m["flush-claude-front.panes_scanned"]["median"] == 2
        assert m["flush-claude-back.panes_scanned"]["median"] == 2
        assert m["search-100k.loop_gap_max_ms"]["n"] == 1
        for name in names[-2:]:
            assert m[f"{name}.export.wall_ms"]["n"] == m[f"{name}.import.wall_ms"]["n"] == 1
        if proc.IS_WINDOWS:
            assert m["autorename.proc_reads"]["median"] > 0

        export_state = Pane.export_state

        async def async_export(pane):
            return export_state(pane)

        with patch.object(Pane, "export_state", async_export), patch.object(Server, "_flush_ticks", None):
            mixed = await measure_cases(("flush-claude-front", "state-10k"), reps=1, small=True)
        assert set(mixed["unmeasured"]) == {"flush-claude-front"}
        assert "state-10k.import.wall_ms" in mixed["metrics"]

    with tempfile.TemporaryDirectory() as tmp:
        before, after = [os.path.join(tmp, f"{name}.json") for name in ("before", "after")]
        with open(before, "w", encoding="utf-8") as f:
            json.dump(rep, f)
        metric = rep["metrics"]["parser-box.throughput"]
        metric["median"] *= 2
        metric["best"] *= 2
        with open(after, "w", encoding="utf-8") as f:
            json.dump(rep, f)
        compared = StringIO()
        with redirect_stdout(compared):
            compare_reports(before, after)
        row = next(line for line in compared.getvalue().splitlines()
                   if line.startswith("parser-box.throughput"))
        assert row.split()[-2:] == ["2.0000", "2.0000"]
