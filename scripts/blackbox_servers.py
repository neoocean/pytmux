#!/usr/bin/env python3
"""블랙박스 시험을 **서버 구현별로** 돈다 — 파이썬 정본 서버와 Rust 서버(`pytmux-server`)가
같은 시험을 받는다(pytmux-1043 · Rust 서버 R18).

    python scripts/blackbox_servers.py                    # Rust 서버(굽고 돈다) — 합본 게이트 스텝
    python scripts/blackbox_servers.py --server python    # 파이썬 서버
    python scripts/blackbox_servers.py --server both      # 둘 다 돌고 모듈별 표를 낸다
    python scripts/blackbox_servers.py --release          # 릴리스 이진으로(기본은 dev — 게이트의 다른 cargo 스텝과 의존을 나눠 쓴다)
    python scripts/blackbox_servers.py --bin <경로>       # 이미 구운 이진(굽지 않는다)
    python scripts/blackbox_servers.py --list             # 무엇을 돌지만 본다(모듈 · 이진 · ConPTY)
    python scripts/blackbox_servers.py test_blackbox_restart   # 모듈을 골라서

# 무엇을 도나

`scripts/classify_tests.py` 가 **(가) 소켓만** 으로 가른 시험 모듈 전부다(손 목록이 아니다 — 블랙박스
모듈을 더하면 저절로 든다). 그 모듈들은 서버를 별 프로세스로 띄우고 와이어와 CLI 로만 말하므로
서버 구현이 무엇이든 그대로 돈다.

# 서버를 어떻게 바꾸나

스위치는 하나다 — `PYTMUX_SERVER_BIN`(정본 `proc.server_argv` 가 읽는다 · pytmux-1026). 하니스는
CLI(`pytmux.py start-server`)로 서버를 띄우고 그 CLI 가 이 변수를 보고 이진을 고른다. Windows 의
Rust 서버는 번들 ConPTY(`conpty.dll`·`OpenConsole.exe`)가 있어야 제 동작이 난다(시스템 conhost 는
`?1049h` 를 삼킨다) — `PYTMUX_CONPTY_DIR` 로 폴더를 준다. 폴더를 찾는 규칙은 정본과 같다
(pywinpty 패키지 폴더 · `pytmuxlib/conpty.py` `_load_bundled_conpty_dll`).

# 판정

- 요약줄(`N passed, M failed`)로 판정한다(`tests/run.py` 의 rc 는 믿지 않는다 · 루트 CLAUDE.md).
- ⛔ **어느 구현이 답했는지를 먼저 확인한다.** 스위치가 안 먹으면(런처가 변수를 안 읽게 되면) 시험은
  파이썬 서버를 상대로 전부 통과하고, 그 초록은 Rust 서버에 대해 아무 말도 안 한 것이다. 그래서
  돌기 전에 서버를 한 번 띄워 **게시된 pid 의 실행 파일**이 고른 이진인지 본다(`probe_identity`).
- 못 재는 자리는 rc 3 과 `blackbox_servers: SKIP — <사유>` 한 줄이다(cargo 도 이진도 없다 ·
  Windows 인데 번들 ConPTY 가 없다). 합본 게이트는 그 줄을 `건너뜀` 에 사유와 함께 싣는다.

# 격리 (루트 CLAUDE.md ⛔)

서버를 띄우고 내리는 일은 전부 `tests/blackbox*.py` 하니스가 한다(스크래치 `PYTMUX_HOME` ·
띄우기 전 `_assert_isolated` · 정리는 그 홈의 pid 로만). 이 스크립트는 프로세스를 이름으로 찾지도
죽이지도 않는다.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CLIENT = os.path.join(ROOT, "client")
IS_WINDOWS = os.name == "nt"
BIN_NAME = "pytmux-server" + (".exe" if IS_WINDOWS else "")
#: 서버 기동 스위치(정본 `proc.server_argv`).
SERVER_BIN_ENV = "PYTMUX_SERVER_BIN"
CONPTY_DIR_ENV = "PYTMUX_CONPTY_DIR"
SKIP_RC = 3

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="backslashreplace")
    except (AttributeError, ValueError):
        pass


def modules(root: str = ROOT) -> list:
    """(가) 소켓만 시험 모듈 이름들(`test_…` · 확장자 없음). 분류기는 AST 만 읽는다(import 안 함)."""
    path = os.path.join(root, "scripts", "classify_tests.py")
    spec = importlib.util.spec_from_file_location("classify_tests_1043", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return sorted(n[:-3] for n, v in mod.classify(root).items() if v["cls"] == "ga")


def built_bin(profile: str = "debug", client: str = CLIENT) -> str:
    """cargo 가 그 프로필로 굽는 서버 이진의 자리(`CARGO_TARGET_DIR` 을 따른다)."""
    target = os.environ.get("CARGO_TARGET_DIR") or os.path.join(client, "target")
    return os.path.join(target, profile, BIN_NAME)


def bundled_conpty_dir():
    """번들 ConPTY 폴더(`conpty.dll` + `OpenConsole.exe`). 못 찾으면 None.

    `PYTMUX_CONPTY_DIR` 이 서 있으면 그 값 그대로다(틀린 경로면 서버가 시끄럽게 떨어지는 편이
    조용히 다른 폴더를 쓰는 것보다 낫다). 아니면 정본이 번들을 찾는 그 자리 — pywinpty 패키지
    폴더다. ⚠ `winpty` 를 import 하지 않는다(`find_spec` 으로 자리만 묻는다)."""
    given = (os.environ.get(CONPTY_DIR_ENV) or "").strip()
    if given:
        return given
    try:
        spec = importlib.util.find_spec("winpty")
    except (ImportError, ValueError):
        spec = None
    if not spec or not spec.origin:
        return None
    pkg = os.path.dirname(spec.origin)
    if all(os.path.isfile(os.path.join(pkg, n)) for n in ("conpty.dll", "OpenConsole.exe")):
        return pkg
    return None


def skip_reason(server: str, *, have_cargo: bool, bin_given, conpty_dir,
                windows: bool = IS_WINDOWS):
    """이 구현을 **못 재는** 까닭(없으면 None). 순수 함수 — 스위트 안에서 잰다.

    파이썬 서버는 늘 잴 수 있다. Rust 서버는 ⓐ 굽을 cargo 도 이미 구운 이진도 없거나 ⓑ Windows 인데
    번들 ConPTY 가 없으면 못 잰다(시스템 conhost 아래의 빨강은 서버의 결함이 아니다)."""
    if server != "rust":
        return None
    if not have_cargo and not bin_given:
        return "cargo 를 못 찾았고 이미 구운 이진(--bin · PYTMUX_SERVER_BIN)도 없다"
    if windows and not conpty_dir:
        return ("번들 ConPTY(conpty.dll · OpenConsole.exe)를 못 찾았다 — pywinpty 를 깔거나 "
                "PYTMUX_CONPTY_DIR 로 폴더를 준다")
    return None


def server_env(server: str, base: dict, *, bin_path=None, conpty_dir=None, report=None) -> dict:
    """자식(`tests/run.py`)이 물려받을 환경. **여기 한 곳**이 «어느 서버인가» 를 정한다.

    - rust: `PYTMUX_SERVER_BIN`(절대경로)과, 있으면 `PYTMUX_CONPTY_DIR`.
    - python: `PYTMUX_SERVER_BIN` 을 **지운다** — 부모 셸에 그 값이 서 있어도 파이썬 서버를 잰다.
    - 둘 다 `PYTMUX_TEST_REPORT` 를 따로 준다. 안 주면 러너가 `reports/testrun.jsonl` 을 새로 써서,
      방금 돈 전체 파이썬 스위트의 리포트(트래커로 흘릴 그것)를 블랙박스 수십 건으로 덮는다."""
    env = dict(base)
    env.pop("NO_COLOR", None)
    env["PYTMUX_CLAUDE_USAGE_API"] = "0"
    if server == "rust":
        if not bin_path:
            raise ValueError("rust 서버에는 이진 경로가 있어야 한다")
        env[SERVER_BIN_ENV] = os.path.abspath(bin_path)
        if conpty_dir:
            env[CONPTY_DIR_ENV] = conpty_dir
    else:
        env.pop(SERVER_BIN_ENV, None)
    if report:
        env["PYTMUX_TEST_REPORT"] = report
    return env


def summary(out: str):
    """마지막 요약줄의 `(통과, 실패, 건너뜀)`. 요약줄이 없으면 None(절단 — 통과가 아니다)."""
    found = list(re.finditer(r"(\d+)\s+passed[^\n]*?(\d+)\s+failed(?:[^\n]*?(\d+)\s+skipped)?", out or ""))
    if not found:
        return None
    m = found[-1]
    return int(m.group(1)), int(m.group(2)), int(m.group(3) or 0)


def per_module(report_path: str) -> dict:
    """러너 리포트(JSONL)에서 `{모듈: {"pass","fail","skip","failed":[이름…]}}`."""
    out: dict = {}
    try:
        with open(report_path, encoding="utf-8") as f:
            lines = f.readlines()
    except OSError:
        return out
    for line in lines:
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if rec.get("kind") != "result":
            continue
        label = rec.get("label") or ""
        mod, _, name = label.partition(".")
        mod = mod.split(" ")[0]
        row = out.setdefault(mod, {"pass": 0, "fail": 0, "skip": 0, "flaky": 0, "failed": []})
        status = rec.get("status")
        # 러너의 상태는 pass · flaky(재시도 뒤 통과) · skip · fail · timeout 다섯이다.
        if status in ("pass", "flaky"):
            row["pass"] += 1
            row["flaky"] += status == "flaky"
        elif status == "skip":
            row["skip"] += 1
        else:                                   # fail · timeout · 모르는 상태는 통과가 아니다
            row["fail"] += 1
            row["failed"].append((name or label) + (" (시한)" if status == "timeout" else ""))
    return out


def table(results: dict, mods: list) -> str:
    """모듈 × 서버 표(마크다운). `results = {서버: per_module(...)}`."""
    servers = list(results)
    lines = ["| 모듈 | " + " | ".join(servers) + " |", "|---|" + "---|" * len(servers)]
    for m in mods:
        cells = []
        for s in servers:
            row = results[s].get(m)
            if row is None:
                cells.append("안 돌았다")
            elif row["fail"]:
                cells.append(f"✗ {row['pass']}/{row['pass'] + row['fail']} — " + ", ".join(row["failed"]))
            else:
                notes = [f"건너뜀 {row['skip']}"] * bool(row["skip"]) \
                    + [f"재시도 뒤 통과 {row['flaky']}"] * bool(row.get("flaky"))
                cells.append(f"✓ {row['pass']}" + (f" ({' · '.join(notes)})" if notes else ""))
        lines.append(f"| {m[5:] if m.startswith('test_') else m} | " + " | ".join(cells) + " |")
    return "\n".join(lines)


def build(profile: str, env: dict, log=print):
    """`cargo build -p server` — 성공하면 None, 아니면 실패 사유 한 줄."""
    argv = ["cargo", "build", "-p", "server"] + (["--release"] if profile == "release" else [])
    log(f"  … {' '.join(argv)}  ({CLIENT})")
    try:
        r = subprocess.run(argv, cwd=CLIENT, env=env, capture_output=True)
    except OSError as e:
        return f"cargo 를 실행할 수 없다: {e}"
    if r.returncode != 0:
        tail = (r.stderr or b"").decode("utf-8", "replace").strip().splitlines()[-12:]
        return "cargo build -p server 실패 rc=%s\n%s" % (r.returncode, "\n".join(tail))
    return None


def probe_identity(env: dict, timeout: float = 240.0) -> dict:
    """서버를 한 번 띄워 **어느 구현이 답하는지** 본다(자식 프로세스에서 — 하니스가 격리·정리한다).

    돌려주는 것은 `tests/blackbox.BlackboxServer.server_identity()` 의 dict 다(`impl`·`image`·`pid`)."""
    code = ("import asyncio, json, sys\n"
            "sys.path.insert(0, sys.argv[1])\n"
            "import blackbox\n"
            "print('IDENTITY ' + json.dumps(asyncio.run(blackbox.probe_server_identity())))\n")
    r = subprocess.run([sys.executable, "-c", code, os.path.join(ROOT, "tests")], env=env,
                       capture_output=True, timeout=timeout, cwd=ROOT)
    out = (r.stdout or b"").decode("utf-8", "replace")
    for line in out.splitlines():
        if line.startswith("IDENTITY "):
            return json.loads(line[len("IDENTITY "):])
    err = (r.stderr or b"").decode("utf-8", "replace").strip().splitlines()[-6:]
    return {"impl": None, "error": "신원 확인이 답을 못 냈다 rc=%s: %s" % (r.returncode, " / ".join(err))}


def run_one(server: str, mods: list, env: dict, log=print):
    """그 서버로 모듈들을 돈다. `(요약 또는 None, 출력, 초)`."""
    t0 = time.monotonic()
    r = subprocess.run([sys.executable, os.path.join("tests", "run.py"), *mods], cwd=ROOT, env=env,
                       capture_output=True)
    out = (r.stdout or b"").decode("utf-8", "replace") + (r.stderr or b"").decode("utf-8", "replace")
    return summary(out), out, time.monotonic() - t0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="블랙박스 시험을 서버 구현별로 돈다")
    ap.add_argument("modules", nargs="*", help="돌 모듈(기본: (가) 소켓만 전부)")
    ap.add_argument("--server", choices=("rust", "python", "both"), default="rust")
    ap.add_argument("--release", action="store_true", help="릴리스 이진으로 굽고 돈다")
    ap.add_argument("--bin", help="이미 구운 pytmux-server(굽지 않는다 · 기본은 PYTMUX_SERVER_BIN)")
    ap.add_argument("--no-build", action="store_true", help="굽지 않고 target 의 이진을 그대로 쓴다")
    ap.add_argument("--list", action="store_true", help="무엇을 돌지만 본다")
    ap.add_argument("--report-dir", default=os.path.join(ROOT, "reports"),
                    help="러너 리포트(JSONL)를 둘 곳")
    args = ap.parse_args(argv)

    mods = args.modules or modules()
    if not mods:
        print("FAIL: 블랙박스 모듈이 하나도 없다 — 통과가 아니라 고장이다")
        return 1
    servers = ["python", "rust"] if args.server == "both" else [args.server]
    profile = "release" if args.release else "debug"
    have_cargo = shutil.which("cargo") is not None
    bin_given = args.bin or (os.environ.get(SERVER_BIN_ENV) or "").strip() or None
    conpty = bundled_conpty_dir() if IS_WINDOWS else None
    bin_path = bin_given or built_bin(profile)

    if args.list:
        print(f"모듈 {len(mods)}: " + " ".join(mods))
        for s in servers:
            why = skip_reason(s, have_cargo=have_cargo, bin_given=bin_given, conpty_dir=conpty)
            print(f"서버 {s}: " + (f"SKIP — {why}" if why else
                                  ("파이썬 정본" if s == "python" else
                                   f"{bin_path}" + (f" · ConPTY {conpty}" if conpty else ""))))
        return 0

    results, verdicts = {}, {}
    for s in servers:
        why = skip_reason(s, have_cargo=have_cargo, bin_given=bin_given, conpty_dir=conpty)
        if why:
            print(f"blackbox_servers: SKIP — {why}")
            verdicts[s] = ("skip", why)
            continue
        if s == "rust" and not bin_given and not args.no_build:
            err = build(profile, dict(os.environ))
            if err:
                print(f"FAIL: {err}")
                verdicts[s] = ("fail", "빌드 실패")
                continue
        if s == "rust" and not os.path.isfile(bin_path):
            print(f"FAIL: 서버 이진이 없다: {bin_path}")
            verdicts[s] = ("fail", "이진 없음")
            continue
        report = os.path.join(args.report_dir, f"testrun-blackbox-{s}.jsonl")
        env = server_env(s, os.environ, bin_path=bin_path if s == "rust" else None,
                         conpty_dir=conpty if s == "rust" else None, report=report)
        ident = probe_identity(env)
        print(f"서버 구현 확인({s}): {ident.get('impl')} · {ident.get('image')}"
              + (f" · {ident.get('error')}" if ident.get("error") else ""), flush=True)
        if ident.get("impl") != s:
            print(f"FAIL: {s} 서버를 재려 했는데 답한 것은 {ident.get('impl')!r} 다 — "
                  "스위치(PYTMUX_SERVER_BIN)가 안 먹었다. 시험을 돌지 않았다")
            verdicts[s] = ("fail", "구현 불일치")
            continue
        got, out, secs = run_one(s, mods, env)
        results[s] = per_module(report)
        if got is None:
            print(out[-3000:])
            print(f"FAIL: [{s}] 요약줄이 없다 — 절단됐거나 러너가 죽었다 ({secs:.0f}s)")
            verdicts[s] = ("fail", "요약줄 없음")
            continue
        passed, failed, skipped = got
        for line in out.splitlines():
            if line.lstrip().startswith(("FAIL", "TIMEOUT", "ERROR")):
                print(f"   [{s}] {line.strip()}")
        print(f"[{s}] {passed} passed, {failed} failed, {skipped} skipped ({secs:.0f}s · 리포트 {report})",
              flush=True)
        verdicts[s] = ("fail", f"{failed}건 실패") if failed or not passed else ("pass", "")

    if len(results) > 1 or args.server == "both":
        print()
        print(table(results, mods))
    # 게이트가 읽는 마지막 요약줄 — 돈 서버들의 합이다(통과 0 은 고장으로 읽힌다).
    tot = [0, 0, 0]
    for s, rows in results.items():
        for row in rows.values():
            tot[0] += row["pass"]
            tot[1] += row["fail"]
            tot[2] += row["skip"]
    kinds = {v[0] for v in verdicts.values()}
    if "fail" in kinds:
        print(f"{tot[0]} passed, {max(tot[1], 1)} failed, {tot[2]} skipped")
        return 1
    if kinds == {"skip"} or (not results):
        return SKIP_RC
    print(f"{tot[0]} passed, {tot[1]} failed, {tot[2]} skipped")
    return SKIP_RC if "skip" in kinds else 0


if __name__ == "__main__":
    sys.exit(main())
