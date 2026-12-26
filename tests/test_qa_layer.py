"""메타 QA — **QA 를 누가 검증하나**에 대한 답.

형제 프로젝트(STS)의 `qa/selftest/` 와 같은 자리다: 고의로 결함을 심어 **오라클이 무는지**
본다. 이 저장소가 이미 쓰는 변이 규율과 같은 것이라 손에 익다.

⛔ **여기 있는 것은 QA 층 자체의 시험이다** — 실 데몬을 띄우지 않는다(그건 `qa/run.py` 가
   한다). 이 파일이 지키는 것은 넷이다:

   ⑴ 오라클이 **정말로 문다**(뮤테이션 — 안 물면 그 오라클은 공허하다)
   ⑵ 지문이 **런에 따라 안 흔들린다**(흔들리면 매 런 새 이슈가 태어난다)
   ⑶ `findings.json` 이 **트래커 계약**을 지킨다(어긋나면 흡수가 통째로 거부된다)
   ⑷ 안전 규율 — QA 층 어디에도 **이름으로 죽이는 코드가 없다**
   ⑸ **커버리지 원장이 미커버를 정말로 신고한다**(`pytmux/pytmux-145`) — 이것도 뮤테이션
      이다: 명령 하나를 안 지난 척하면 원장이 그 이름을 대야 한다. 안 물면 원장은
      「100% 커버」라고 말하는 장식이 되고, 그건 오라클이 공허한 것보다 나쁘다
      (안 본 것을 봤다고 말하기 때문이다)
"""
from __future__ import annotations

import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from qa import inventory, oracles, scenarios, screens                # noqa: E402
from qa.env import HomeSlot, Refused, SLOT_BASE, new_run_id          # noqa: E402
from qa.findings import Finding, Run, Skipped, fingerprint, render_report, write_findings  # noqa: E402
from qa.ledger import LEDGER_SCENARIO, Ledger, render_ledger         # noqa: E402


class _FakeSession:
    """오라클에 먹일 최소한의 세션. 실 데몬 없이 **판정만** 재려는 것이다."""

    def __init__(self, blocks=()):
        self._blocks = list(blocks)

    def error_blocks(self):
        return list(self._blocks)


class _FakeCtx:
    def __init__(self, slot, session, scenario="T0-core-loop", current="probe"):
        self.slot = slot
        self.session = session
        self.scenario = scenario
        self.current = current
        self.run_dir = ""                        # 산출물 자리가 없으면 증거는 안 남는다
        self.kept = []

    def evidence(self, name, raw):
        """실 `Ctx.evidence` 와 **같은 계약**: 남길 것이 없으면 빈 문자열."""
        self.kept.append((name, raw))
        return f"\n증거(캡처 원시 바이트): {name}.ansi" if raw else ""


def _slot():
    return HomeSlot(new_run_id() + "-selftest")


# ── ⑴ 오라클이 무는가 (뮤테이션) ──────────────────────────────────────────────

def test_no_traceback_oracle_bites_only_when_there_is_one():
    ctx = _FakeCtx(_slot(), _FakeSession())
    assert oracles.no_traceback(ctx) == [], "깨끗한 로그에 결함을 내면 위양성이다"

    block = ('Traceback (most recent call last)\n'
             '  File "pytmuxlib/server.py", line 1, in x\n'
             'RuntimeError: 심은 결함\n')
    found = oracles.no_traceback(_FakeCtx(_slot(), _FakeSession([block])))
    assert len(found) == 1, "심은 트레이스백을 오라클이 못 물었다 — 공허한 오라클"
    f = found[0]
    assert f.severity == "S1"
    assert "RuntimeError: 심은 결함" in f.title, f.title


def test_no_traceback_fingerprint_ignores_paths_and_line_numbers():
    """같은 예외면 파일 경로·줄 번호가 달라도 **같은 지문**이어야 한다.

    안 그러면 코드가 한 줄만 움직여도 트래커가 새 이슈를 열고, 재발 판정이 통째로 죽는다.
    """
    def block(path, line):
        return (f'Traceback (most recent call last)\n  File "{path}", line {line}, in x\n'
                'RuntimeError: 같은 결함\n')

    a = oracles.no_traceback(_FakeCtx(_slot(), _FakeSession([block("a.py", 10)])))[0]
    b = oracles.no_traceback(_FakeCtx(_slot(), _FakeSession([block("b.py", 999)])))[0]
    assert a.fp == b.fp, f"같은 예외인데 지문이 갈렸다: {a.fp} != {b.fp}"


def test_fingerprint_survives_a_traceback_longer_than_the_display_cap():
    """긴 트레이스백에서도 지문의 재료는 **예외 타입 줄**이어야 한다(pytmux-474).

    ⛔ 이것이 실제로 무너진 적이 있다: 블록을 길이(1200자)로 자르던 시절, 프레임이
       여섯을 넘으면 컷이 예외 줄 **앞**에 떨어져 3.13 의 앵커 줄
       (`~~~~~~~~~~~~~~^^^^^^`)이 그대로 지문이자 이슈 제목이 됐다. 예외 타입이
       어디에도 안 남아, 그 이슈를 여는 사람은 **무슨 예외였는지를 알 수 없었다** —
       "경로·줄번호를 지문에서 뺀다"는 이 오라클의 설계 의도가 컷 하나로 무너진 것이다.
    """
    from qa import session as qa_session

    frames = "".join(
        '  File "/Users/x/p4/playground/scripts/pytmux/pytmuxlib/'
        'claude/usagedb.py", line %d, in some_function_name\n'
        '    up = client.push_limits()\n'
        '         ~~~~~~~~~~~~~~^^^^^^\n' % (800 + i) for i in range(12))
    rest = ":\n" + frames + "sqlite3.DatabaseError: database disk image is malformed\n"
    assert len(rest) > 1200, "시험 전제: 표시 상한을 넘는 트레이스백이어야 한다"

    block = "Traceback (most recent call last)" + qa_session._one_traceback(rest)
    found = oracles.no_traceback(_FakeCtx(_slot(), _FakeSession([block])))[0]
    assert "database disk image is malformed" in found.title, \
        "긴 트레이스백에서 예외 타입이 제목에서 사라졌다: %r" % found.title
    assert "^^^" not in found.title, "앵커 줄이 지문이 됐다: %r" % found.title


def test_a_traceback_block_stops_at_the_next_log_header():
    """블록은 **경계**로 자른다 — 다음 `==== ` 머리 뒤의 것을 삼키면 안 된다.

    error.log 는 append 라 트레이스백 뒤에 다음 항목의 머리와 진단 본문이 붙는다.
    그것까지 한 블록으로 보면 '마지막 줄'이 예외가 아니라 **남의 로그 본문**이 된다.
    """
    from qa import session as qa_session

    rest = (':\n  File "x.py", line 1, in x\n'
            'RuntimeError: 진짜 예외\n'
            '\n==== 2026-09-03 17:51:00 [claude_format_unrecognized] ====\n'
            '이건 예외가 아니라 진단 로그 본문이다\n')
    block = qa_session._one_traceback(rest)
    assert "진단 로그 본문" not in block, "다음 블록을 삼켰다: %r" % block
    assert block.strip().endswith("RuntimeError: 진짜 예외"), block


def test_the_slot_points_config_at_an_empty_file_inside_itself():
    """슬롯은 `PYTMUX_CONFIG` 를 **자기 안의 빈 파일**로 세운다(pytmux-474 덤).

    안 세우면 탐색 차례(`$PYTMUX_CONFIG` → `$PYTMUX_HOME/config` →
    `$XDG_CONFIG_HOME/pytmux/config`)의 두 번째 자리가 비어 **이 상자의 진짜 설정
    파일**로 떨어진다 — QA 판정이 사람의 설정을 타고(실측 선례: `set status-position
    top` 한 줄이 GUI 배지 자리 오라클을 떨궜다), 제품이 설정을 쓰면 그 파일에 쓴다.
    """
    saved = os.environ.get("PYTMUX_CONFIG")
    slot = _slot()
    try:
        with slot:
            cfg = os.environ.get("PYTMUX_CONFIG", "")
            assert cfg, "슬롯이 PYTMUX_CONFIG 를 안 세웠다 — 사람 설정으로 떨어진다"
            assert os.path.isfile(cfg), "가리키는 파일이 없다: %r" % cfg
            assert os.path.abspath(cfg).startswith(os.path.abspath(slot.home)), \
                "설정 파일이 슬롯 밖에 있다(정리도 격리도 안 된다): %r" % cfg
            body = open(cfg, encoding="utf-8").read()
            assert not [ln for ln in body.splitlines()
                        if ln.strip() and not ln.startswith("#")], \
                "빈 설정이어야 한다(값이 있으면 그것이 판정을 탄다): %r" % body
        assert os.environ.get("PYTMUX_CONFIG") == saved, "슬롯을 나가며 안 되돌렸다"
    finally:
        slot.cleanup() if hasattr(slot, "cleanup") else None
        if saved is None:
            os.environ.pop("PYTMUX_CONFIG", None)
        else:
            os.environ["PYTMUX_CONFIG"] = saved


def test_screen_judgement_bites_on_a_dead_or_empty_client():
    """실 클라 화면 판정이 **정말로 무는지**.

    ⚠ 이 오라클이 공허하면 T0 의 핵심(실 PTY·실 클라)이 통째로 장식이 된다 — 화면이
    비어도 초록이 나오기 때문이다. 그래서 세 부류를 심어 각각 무는지 본다.
    """
    from qa.scenarios.t0_core_loop import _judge_screen

    good = "┌──┐\n│ 1:zsh  2:zsh │\n└──┘"

    class _C(_FakeCtx):
        def __init__(self):
            super().__init__(_slot(), _FakeSession())
            self.findings = []

        def fail(self, *, oracle, key, severity, title, expected, actual, **kw):
            self.findings.append((oracle, severity))

    ok = _C()
    _judge_screen(ok, good, True, "probe")
    assert ok.findings == [], f"멀쩡한 화면에 결함을 냈다 — 위양성: {ok.findings}"

    dead = _C()
    _judge_screen(dead, good, False, "probe")
    assert dead.findings == [("client/alive", "S1")], dead.findings

    crashed = _C()
    _judge_screen(crashed, "Traceback (most recent call last)\n  …", True, "probe")
    assert crashed.findings == [("client/no_traceback", "S1")], crashed.findings

    blank = _C()
    _judge_screen(blank, "", True, "probe")
    assert blank.findings == [("client/paints_anything", "S2")], blank.findings

    # ★ **그 관문이 진짜 결함을 삼키면 안 된다**(pytmux-149). 149 의 모양은 빈 화면이
    #   아니라 **다 그려진 화면에서 `1:` 만 스크롤로 숨은** 것이다(실측 지문:
    #   화면 9683자 · 상태줄 `◀ 2:zsh`). 이것은 관문을 지나 renders_tree 에 닿아야 한다 —
    #   안 그러면 방금 갈라 낸 것이 149 의 오라클을 통째로 공허하게 만든 셈이 된다.
    scrolled = _C()
    _judge_screen(scrolled, "┌──┐\n│ ◀ 2:zsh   [+] │\n└──┘", True, "probe")
    assert scrolled.findings == [("client/renders_tree", "S2")], scrolled.findings


class _RecCtx:
    """결함·건너뜀만 받아 적는 ctx. 실 데몬 없이 **판정만** 재려는 것이다."""

    def __init__(self, session=None, scenario="T2-multi-client"):
        self.session = session
        self.scenario = scenario
        self.current = "probe"
        self.findings = []
        self.skips = []

    class _Step:
        def __init__(self, ctx, name):
            self.ctx, self.name = ctx, name

        def skip(self, reason):
            self.ctx.skips.append((self.name, reason))

        def __enter__(self):
            self.ctx.current = self.name
            return self

        def __exit__(self, *exc):
            return False

    def step(self, name):
        return _RecCtx._Step(self, name)

    def fail(self, *, oracle, key, severity, title, expected, actual, **kw):
        self.findings.append((oracle, severity, key, actual))

    run_dir = ""

    def evidence(self, name, raw):
        return f"\n증거(캡처 원시 바이트): {name}.ansi" if raw else ""


def test_multi_client_mirror_oracle_bites_when_the_broadcast_goes_one_way():
    """★ **이 이슈의 받아들임 기준**(pytmux-146): 브로드캐스트가 한 쪽에만 가면
    오라클이 물어야 한다.

    ⛔ 「하나라도 받았으면 통과」로 접으면 판정이 클라 하나일 때와 같은 모양이 되고,
       그러면 T2 전체가 초록을 파는 장식이 된다. 그래서 **못 받은 클라를 이름 대서**
       신고하는지까지 본다 — 이슈를 받은 사람이 어느 클라인지 알아야 고칠 수 있다.
    """
    from qa.scenarios.t2_multi_client import _judge_mirror

    def judge(labelled):
        ctx = _RecCtx()
        _judge_mirror(ctx, labelled, "MARK", oracle="multi/broadcast", key="k",
                      title="t", expected="e")
        return ctx.findings

    tabbar = " 1:zsh  2:MARK "
    assert judge([("클라 0", tabbar), ("클라 1", tabbar), ("클라 2", tabbar)]) == [], \
        "전원이 받았는데 결함을 냈다 — 위양성(원칙 ⓓ)"

    # 뮤테이션: 첫 클라에만 보냈다.
    one_way = judge([("클라 0", tabbar), ("클라 1", " 1:zsh "), ("클라 2", " 1:zsh ")])
    assert len(one_way) == 1, "브로드캐스트가 한 쪽에만 갔는데 안 물었다 — 공허한 오라클"
    oracle, severity, _key, actual = one_way[0]
    assert (oracle, severity) == ("multi/broadcast", "S1"), one_way[0]
    assert "클라 1" in actual and "클라 2" in actual, \
        f"못 받은 클라를 이름 대지 않았다: {actual}"
    assert "클라 0" in actual, f"받은 클라가 누구인지도 말해야 한다: {actual}"

    # 전원이 못 받은 것도 결함이다(그리고 그 사실을 그렇게 말한다).
    none = judge([("클라 0", " 1:zsh "), ("클라 1", " 1:zsh ")])
    assert len(none) == 1 and "전원 못 받음" in none[0][3], none


def test_multi_client_screen_judgement_bites_per_client():
    """⛔ **첫 클라에서 멈추지 않는다.** 「어느 하나가 깨졌다」로 접으면 지문이 하나라,
    두 번째 클라만 깨진 날 이슈가 엉뚱한 것을 가리킨다.

    ⚠ 판정 재료는 **탭바**다(테두리가 아니다). 실측(2026-08-09 뮤테이션): 서버 프레임을
    하나도 못 받은 클라도 자기 껍데기(테두리)는 그린다 — 「떴다」를 「붙었다」로 읽으면
    이 판정이 통째로 장식이 된다.
    """
    from qa.scenarios.t2_multi_client import _judge_screens

    good = "┌──┐\n│ 1:zsh  2:zsh │\n└──┘"
    shell_only = "┌────────┐\n│        │\n└────────┘"      # 테두리는 있고 탭바가 없다

    def judge(snapshot):
        ctx = _RecCtx()
        _judge_screens(ctx, snapshot, key_prefix="attach")
        return ctx.findings

    assert judge([("클라 0", True, good), ("클라 1", True, good)]) == [], "위양성"

    dead = judge([("클라 0", True, good), ("클라 1", False, good)])
    assert [(o, s) for o, s, _k, _a in dead] == [("client/alive", "S1")], dead
    assert dead[0][2].endswith("-1-died"), f"어느 클라인지가 지문에 없다: {dead[0][2]}"

    crashed = judge([("클라 0", True, "Traceback (most recent call last)\n  …"),
                     ("클라 1", True, good)])
    assert [(o, s) for o, s, _k, _a in crashed] == [("client/no_traceback", "S1")], crashed

    blank = judge([("클라 0", True, good), ("클라 1", True, shell_only)])
    assert [(o, s) for o, s, _k, _a in blank] == [("client/renders_tree", "S2")], blank
    assert "테두리는 있다" in blank[0][3], blank[0][3]

    # 여럿이 동시에 깨지면 **각각** 신고한다(클라마다 지문이 다르다).
    both = judge([("클라 0", False, good), ("클라 1", False, good)])
    assert len(both) == 2 and both[0][2] != both[1][2], both


def test_multi_client_reports_every_step_as_unverified_when_it_cannot_run():
    """⛔ 못 재는 상자(Windows — `ptyshot` 은 POSIX 전용)에서 **조용히 빠지지 않는다**.

    그 구멍은 `pytmux/pytmux-152` 가 이미 이름 대서 적어 둔 것이다. 조용히 빠지면 그
    상자에서 T2 는 「돌았고 결함 0」과 구별되지 않는다(원칙 ⓑ · rc 3 의 존재 이유).
    """
    from qa.scenarios import t2_multi_client as t2
    from qa.session import NotSupported

    class _Refuses:
        def clients(self, n=2):
            raise NotSupported("ptyshot 은 POSIX 전용(stdlib pty)")

    ctx = _RecCtx(session=_Refuses())
    t2.run(ctx)
    assert [name for name, _r in ctx.skips] == list(t2.STEPS), ctx.skips
    assert all(r.strip() for _n, r in ctx.skips), "사유 없는 SKIP 은 통과와 구분되지 않는다"
    assert ctx.findings == [], "못 잰 것을 결함으로 냈다 — 고칠 사람이 없는 이슈가 선다"


def test_multi_client_scenario_actually_asks_for_more_than_one_client():
    """⛔ 클라가 하나면 이 티어는 T0 의 사본이다. 세는 자리를 못으로 박는다."""
    from qa.scenarios import t2_multi_client as t2

    assert t2.CLIENTS >= 2, f"다중 클라가 {t2.CLIENTS} 개다"
    # 단계별 마커가 겹치면 앞 단계의 흔적이 뒤 단계를 통과시킨다(누적 버퍼).
    marks = [t2.MARK_BROADCAST, t2.MARK_SURVIVOR, t2.TYPED[1], t2.TYPED_LAST[1]]
    assert len(set(marks)) == len(marks), f"단계 마커가 겹친다: {marks}"
    for typed, marker in (t2.TYPED, t2.TYPED_LAST):
        assert marker not in typed, \
            f"치는 글자가 마커를 품는다 — tty 에코만으로 통과한다: {typed!r}"


def test_session_refuses_a_single_client_roster():
    """`Session.clients(1)` 은 다중 클라가 아니다 — 조용히 받아들이면 T2 가 T0 이 된다."""
    from qa.session import Session

    try:
        Session(_slot()).clients(1)
    except ValueError:
        return
    raise AssertionError("클라 1 개짜리 「다중 클라」를 받아들였다")


def test_home_isolation_oracle_bites_when_the_env_leaks():
    """⛔ 이 층에서 가장 비싼 결함 — 격리가 새면 우리는 **사용자의 라이브 데몬**을 운전한다.

    뮤테이션: 슬롯 안에서 `PYTMUX_HOME` 을 지운다(= 환경변수가 새 나간 상황을 흉내낸다).
    """
    slot = _slot()
    with slot:
        assert oracles.home_isolated(_FakeCtx(slot, _FakeSession())) == [], \
            "격리가 서 있는데 결함을 냈다 — 위양성"
        saved = os.environ.pop("PYTMUX_HOME")
        try:
            found = oracles.home_isolated(_FakeCtx(slot, _FakeSession()))
        finally:
            os.environ["PYTMUX_HOME"] = saved
    assert len(found) == 1, "격리가 샜는데 오라클이 안 물었다"
    assert found[0].severity == "S1"
    assert "격리가 새고" in found[0].title
    slot.wipe()


def test_slot_refuses_a_home_outside_the_scratch_base():
    """⛔ 스크래치 밖을 홈으로 삼으면 그다음 `kill-server` 가 남의 서버를 내린다."""
    bad = HomeSlot("qa-bad", base=os.path.expanduser("~"))
    try:
        bad.__enter__()
    except Refused:
        pass
    else:
        bad.__exit__()
        raise AssertionError("스크래치 밖 홈을 받아들였다 — 안전 관문이 죽었다")

    # 슬롯 이름 규약(qa-)도 관문이다 — 실수로 기존 디렉터리를 겨누는 것을 막는다.
    named = HomeSlot("live", base=SLOT_BASE)
    try:
        named.__enter__()
    except Refused:
        return
    named.__exit__()
    raise AssertionError("qa- 로 시작하지 않는 슬롯 이름을 받아들였다")


# ── ⑵ 지문 ────────────────────────────────────────────────────────────────────

def test_fingerprint_is_stable_and_distinct():
    same = fingerprint("T0-core-loop", "tree/split", "split-h")
    assert same == fingerprint("T0-core-loop", "tree/split", "split-h")
    assert same != fingerprint("T0-core-loop", "tree/split", "split-v")
    assert same != fingerprint("T0-core-loop", "tree/new_window", "split-h")
    assert same != fingerprint("T1-commands", "tree/split", "split-h")


# ── ⑶ 트래커 계약 ─────────────────────────────────────────────────────────────

#: `issue/src/intake.mjs` 의 `ingestFindings` 가 읽는 키. 하나라도 빠지면 흡수가 죽거나
#: 이슈가 빈 칸으로 태어난다. ⛔ 이 목록을 줄이려면 **저쪽 코드를 먼저 보고** 줄인다.
TRACKER_KEYS = {"fp", "title", "severity", "scenario", "oracle", "step",
                "expected", "actual", "env", "count", "flaky", "staged_only"}


def test_findings_json_matches_the_tracker_contract():
    f = Finding(scenario="T0-core-loop", oracle="tree/split", key="split-h",
                title="제목", severity="S2", expected="기대", actual="실제", step="split")
    run = Run(runId="qa-20260806-000000", build="p4-1", head=1, dirty=False,
              stamped=True, seed=7, scenarios=["T0-core-loop"])
    with tempfile.TemporaryDirectory() as d:
        path = write_findings(d, run, [f])
        doc = json.load(open(path, encoding="utf-8"))
    assert set(doc["run"]) == {"runId", "profile", "build", "head", "seed"}, doc["run"]
    assert doc["run"]["runId"] == "qa-20260806-000000", "runId 가 멱등 키다"
    got = doc["findings"][0]
    assert TRACKER_KEYS <= set(got), f"빠진 키: {TRACKER_KEYS - set(got)}"
    assert got["fp"] == f.fp and len(got["fp"]) == 16


def test_findings_json_carries_the_unverified_too():
    """☠ **미검증이 트래커까지 건너가야 rc 3 과 rc 0 이 저쪽에서도 갈린다**(pytmux-148).

    종전에는 `skipped` 가 계약에 없어서 미검증이 `REPORT.md` 에만 남았다 — 그 파일은
    `.p4ignore` 라 **돌린 머신에만** 있고, 트래커에 도착하는 것은 결함 0건뿐이었다.
    그러면 「돌았는데 절반을 건너뛰었다」가 「초록」과 같은 모양이 된다(원칙 ⓑ · §4).
    ⛔ 미검증은 이슈가 되지 않는다 — 지문이 없다. 담기는 자리는 트래커의 **런 한 행**이다.
    """
    run = Run(runId="qa-20260809-000000", build="p4-1", head=1, dirty=False,
              stamped=True, seed=7, scenarios=["T0-core-loop"])
    sk = Skipped("T0-core-loop", "client-render", "이 상자에는 실 PTY 가 없다")
    with tempfile.TemporaryDirectory() as d:
        doc = json.load(open(write_findings(d, run, [], [sk]), encoding="utf-8"))
    assert doc["skipped"] == [{"scenario": "T0-core-loop", "step": "client-render",
                               "reason": "이 상자에는 실 PTY 가 없다"}], doc

    # 건너뜀이 없으면 빈 배열이다 — 키 자체가 사라지면 저쪽이 「옛 러너」로 읽는다.
    with tempfile.TemporaryDirectory() as d:
        doc = json.load(open(write_findings(d, run, []), encoding="utf-8"))
    assert doc["skipped"] == []


def test_the_runner_actually_hands_the_skips_to_write_findings():
    """⛔ 계약을 지켜도 **부르는 쪽이 안 넘기면** 아무 소용이 없다.

    `write_findings` 의 `skipped` 기본값은 옛 호출자를 위한 것이지 생략해도 된다는 뜻이
    아니다. 여기서 소스를 직접 재는 이유가 그것이다 — 실제 런을 돌리지 않고도 「굽는
    자리가 미검증을 넘기는가」를 못으로 박을 수 있다.
    """
    with open(os.path.join(ROOT, "qa", "run.py"), encoding="utf-8") as fh:
        src = fh.read()
    assert "write_findings(run_dir, run, findings, skipped)" in src, \
        "qa/run.py 가 미검증을 안 넘긴다 — findings.json 의 skipped 가 늘 빈 배열이 된다"


def test_severity_outside_the_convention_is_refused():
    try:
        Finding(scenario="s", oracle="o", key="k", title="t", severity="S9",
                expected="e", actual="a")
    except ValueError:
        return
    raise AssertionError("규약 밖 심각도를 받아들였다 — 트래커가 그 행을 못 읽는다")


def test_skip_without_a_reason_is_refused():
    """⛔ 조용한 SKIP 금지 — 사유 없는 건너뜀은 회계에서 통과와 구분되지 않는다."""
    try:
        Skipped("T0-core-loop", "client-render", "   ")
    except ValueError:
        return
    raise AssertionError("사유 없는 SKIP 을 받아들였다")


def test_report_never_calls_a_run_with_skips_green():
    """⛔ 초록은 비싸다 — 미검증이 있으면 초록이 아니다(원칙 ⓑ)."""
    run = Run(runId="r", build="p4-1", head=1, dirty=False, stamped=True, seed=1,
              scenarios=["T0-core-loop"])
    txt = render_report(run, [], [Skipped("T0-core-loop", "client-render", "POSIX 전용")], [])
    assert "초록 아님" in txt, txt[:400]
    assert "POSIX 전용" in txt

    clean = render_report(run, [], [], [])
    assert "판정**: 초록" in clean, clean[:400]


def test_unstamped_report_says_it_is_not_a_submitted_build():
    """웹 공개에는 빌드 스탬프가 필수다 — 어느 개정인지 없으면 리포트가 뜻을 잃는다."""
    run = Run(runId="r", build="unstamped", head=None, dirty=False, stamped=False,
              seed=1, scenarios=["T0-core-loop"])
    assert "제출본 QA 아님" in render_report(run, [], [], [])
    dirty = Run(runId="r", build="p4-1", head=1, dirty=True, stamped=True, seed=1,
                scenarios=["T0-core-loop"])
    assert "미제출 편집" in render_report(dirty, [], [], [])


# ── ⑷ 안전 규율 · 등록소 ──────────────────────────────────────────────────────

#: ⛔ 이 문자열이 QA 층에 생기는 순간 사고가 되살아난다(같은 날 3회 재발한 그것).
FORBIDDEN = ("pkill", "killall", "taskkill", "Get-Process", "pgrep",
             "Stop-Process", "-9 $(")


def _qa_sources():
    for base, _dirs, names in os.walk(os.path.join(ROOT, "qa")):
        if "out" in base.split(os.sep) or "__pycache__" in base:
            continue
        for n in names:
            if n.endswith(".py"):
                yield os.path.join(base, n)


def _code_atoms(path):
    """**실행되는 것만** 뽑는다 — 문자열 리터럴·식별자·속성 이름.

    ⚠ 판정을 소스 문자열 검색으로 하면 **금지어를 설명한 주석·독스트링이 자기 게이트를
    깬다**(실측 — 이 시험을 그렇게 처음 썼다). 규율을 적어 둔 자리가 규율 위반으로
    읽히면 다음 사람은 설명을 지우게 된다. AST 로 보면 그 함정이 없다.
    """
    import ast
    tree = ast.parse(open(path, encoding="utf-8").read())
    docs = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef,
                             ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) \
                    and isinstance(first.value.value, str):
                docs.add(id(first.value))
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) \
                and id(node) not in docs:
            yield node.value
        elif isinstance(node, ast.Name):
            yield node.id
        elif isinstance(node, ast.Attribute):
            yield node.attr


def test_qa_layer_never_kills_by_name():
    """정리는 **pid 로만** 한다 — 이름 매칭은 사용자의 라이브 데몬을 함께 죽인다."""
    bad = []
    for path in _qa_sources():
        for atom in _code_atoms(path):
            for word in FORBIDDEN:
                if word in atom:
                    bad.append(f"{os.path.relpath(path, ROOT)}: {word}")
    assert not bad, "QA 층에 이름으로 죽이는 코드가 생겼다: " + ", ".join(bad)


def test_the_kill_by_name_gate_actually_bites():
    """⛔ 게이트 자체를 변이로 검증한다 — 안 무는 게이트는 초록을 파는 장식이다."""
    with tempfile.TemporaryDirectory() as d:
        planted = os.path.join(d, "mutant.py")
        with open(planted, "w", encoding="utf-8") as fh:
            fh.write('"""pkill 을 설명만 하는 독스트링."""\n'
                     'import subprocess\n'
                     'def clean():\n'
                     '    subprocess.run(["pkill", "-f", "python"])\n')
        atoms = list(_code_atoms(planted))
        assert any("pkill" in a for a in atoms), "심은 호출을 게이트가 못 봤다"
        assert sum("pkill" in a for a in atoms) == 1, \
            "독스트링까지 셌다 — 설명이 자기 게이트를 깨는 함정이 되살아났다"


def _fixed_wait_captures(path):
    """`capture_client(...)` 를 **`until` 없이** 부르는 자리들(줄 번호).

    ⚠ 소스 문자열 검색으로 하면 이 규율을 적어 둔 주석·독스트링이 자기 게이트를 깬다
    (`_code_atoms` 머리말과 같은 함정). AST 로 호출 노드만 본다.
    """
    import ast
    out = []
    for node in ast.walk(ast.parse(open(path, encoding="utf-8").read())):
        if not isinstance(node, ast.Call):
            continue
        f = node.func
        name = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", None)
        if name != "capture_client":
            continue
        if not any(kw.arg == "until" for kw in node.keywords):
            out.append(node.lineno)
    return out


def test_real_client_capture_never_waits_a_fixed_time():
    """⛔ 실 클라 캡처는 **폴링**한다 — 고정 대기는 부하 회차를 결함으로 신고한다.

    pytmux-425·426·427 이 그것이다: `qa-20260831-040007`(시나리오 넷 동시)에서 폴링하는
    T2 는 통과했는데 고정 6초인 T0·T1 은 「화면 0자」 셋을 냈다 — 같은 기계·같은 시각이다.
    한가할 때 첫 그리기는 0.6~1.2초라 상한의 5분의 1이고, 그래서 평소엔 안 보인다.
    ⚠ **사람이 지키는 규약으로 두면 다음 시나리오가 그대로 다시 밟는다** — 여기서 센다.
    """
    bad = []
    for path in _qa_sources():
        for line in _fixed_wait_captures(path):
            bad.append(f"{os.path.relpath(path, ROOT)}:{line}")
    assert not bad, ("실 클라를 고정 대기로 잡는 자리가 생겼다 — until 을 준다: "
                     + ", ".join(bad))


def test_the_fixed_wait_gate_actually_bites():
    """⛔ 게이트 자체를 변이로 검증한다 — 안 무는 게이트는 초록을 파는 장식이다."""
    with tempfile.TemporaryDirectory() as d:
        planted = os.path.join(d, "mutant.py")
        with open(planted, "w", encoding="utf-8") as fh:
            fh.write('"""capture_client 를 설명만 하는 독스트링."""\n'
                     'def run(s):\n'
                     '    a = s.capture_client(seconds=6.0)\n'
                     '    b = s.capture_client(until=lambda t: True)\n'
                     '    return a, b\n')
        assert _fixed_wait_captures(planted) == [3], \
            "심은 고정 대기를 게이트가 못 봤거나, 폴링하는 자리까지 셌다"


def _text_mode_without_codec(path):
    """텍스트 모드(`text=`/`universal_newlines=`)로 부르면서 `encoding`·`errors` 를
    **둘 다** 주지 않은 호출(줄 번호) — pytmux-842.

    ⚠ `encoding` 이 없으면 로캘 코덱(Windows cp1252)으로 읽어 한국어 한 줄에 stdout 이
    통째로 None 이 된다(reader 스레드 안에서 예외가 죽는다). `errors` 가 없으면 UTF-8 이
    아닌 바이트 하나에 같은 일이 난다. 그래서 둘 다 센다. `**kw` 로 넘기면 무엇이
    들어가는지 못 보므로 그것도 센다 — 못 재는 것을 통과로 접지 않는다.
    호출 이름을 안 본다: `subprocess` 를 어떤 이름으로 들여오든 같은 함정이다.
    """
    import ast
    out = []
    for node in ast.walk(ast.parse(open(path, encoding="utf-8").read())):
        if not isinstance(node, ast.Call):
            continue
        kws = {kw.arg: kw.value for kw in node.keywords}
        text = [kws.get(k) for k in ("text", "universal_newlines") if k in kws]
        if not any(not (isinstance(v, ast.Constant) and not v.value) for v in text):
            continue                             # 텍스트 모드가 아니다(없음 · False)
        if None in kws or "encoding" not in kws or "errors" not in kws:
            out.append(node.lineno)
    return out


def test_qa_subprocess_text_mode_always_names_its_codec():
    """⛔ QA 층의 텍스트 모드 subprocess 는 **코덱을 이름으로 준다**(pytmux-842).

    실측 2026-12-09(alienware · cp1252): 한 바퀴에 reader 스레드 `UnicodeDecodeError` 가
    8회 — 전부 `Session.stop()` 의 `kill-server --yes`(`서버 종료됨`·`실행 중인 서버
    없음`)였고 그 반환값이 None 이 되었다. 판정이 안 읽는 자리라 이번엔 무사했지만
    `ls`·`cmd` 가 한국어를 내는 날 그 판정이 거짓이 된다.
    """
    bad = []
    for path in _qa_sources():
        for line in _text_mode_without_codec(path):
            bad.append(f"{os.path.relpath(path, ROOT)}:{line}")
    assert not bad, ("QA 층에 코덱 없는 텍스트 모드 subprocess 가 생겼다 — "
                     "encoding=\"utf-8\", errors=\"replace\" 를 준다: " + ", ".join(bad))


def test_the_codec_gate_actually_bites():
    """⛔ 게이트 자체를 변이로 검증한다 — 안 무는 게이트는 초록을 파는 장식이다."""
    with tempfile.TemporaryDirectory() as d:
        planted = os.path.join(d, "mutant.py")
        with open(planted, "w", encoding="utf-8") as fh:
            fh.write('"""subprocess.run(text=True) 를 설명만 하는 독스트링."""\n'
                     'import subprocess as sp\n'
                     'def go(kw):\n'
                     '    a = sp.run(["x"], capture_output=True, text=True)\n'
                     '    b = sp.Popen(["x"], universal_newlines=True, encoding="utf-8")\n'
                     '    c = sp.run(["x"], text=True, **kw)\n'
                     '    d = sp.run(["x"], text=True, encoding="utf-8", errors="replace")\n'
                     '    e = sp.run(["x"], capture_output=True)\n'
                     '    f = sp.run(["x"], text=False)\n'
                     '    return a, b, c, d, e, f\n')
        assert _text_mode_without_codec(planted) == [4, 5, 6], (
            "심은 코덱 누락(4: 없음 · 5: errors 없음 · 6: **kw)을 게이트가 못 봤거나, "
            "코덱을 준 자리·바이트 모드까지 셌다: %r" % _text_mode_without_codec(planted))


def test_korean_cli_output_survives_a_cp1252_locale():
    """한국어 CLI 출력이 **cp1252 로캘에서도** `Session._run` 을 온전히 지난다(pytmux-842).

    실 CLI(`pytmux ls` · 서버 없는 격리 슬롯 → `실행 중인 서버 없음`)를 실제로 띄운다.
    로캘은 `subprocess.run` 을 감싸 **코덱을 안 준 호출에만** cp1252 를 물리는 것으로
    흉내 낸다 — 그게 Windows(en-US)에서 `text=True` 단독이 하는 일 그대로다. 그래서
    `_run` 이 `encoding` 을 잃으면 어느 OS 에서든 여기서 붉어진다(POSIX 는 예외로,
    Windows 는 reader 스레드가 삼켜 None 으로).
    ★ 덤으로 자식 쪽 절반도 잰다: CLI 가 파이프에 UTF-8 로 쓰지 않으면(`launcher.py`
    머리의 reconfigure 가 빠지면) cp1252 상자에서는 자식이 죽어 `EnvBroken` 이 난다.
    """
    import subprocess
    from harness import patched
    from qa.session import Session

    real_run = subprocess.run
    seen = []

    def cp1252_locale_run(*a, **kw):
        seen.append(kw.get("encoding"))
        if kw.get("text") or kw.get("universal_newlines"):
            kw.setdefault("encoding", "cp1252")  # «로캘 코덱» — 이름을 안 주면 이것을 탄다
        return real_run(*a, **kw)

    slot = _slot()
    try:
        with slot, patched(subprocess, run=cp1252_locale_run):
            out = Session(slot)._run(["ls"])
        assert seen, "_run 이 subprocess.run 을 안 지났다 — 이 시험이 아무것도 안 쟀다"
        assert isinstance(out, str), (
            f"한국어 출력에 stdout 을 잃었다(={out!r}) — `_run` 이 코덱을 안 준다")
        assert "실행 중인 서버 없음" in out, f"한국어가 깨져서 왔다: {out!r}"
    finally:
        slot.wipe()


def test_capture_client_refuses_a_fixed_wait():
    """게이트를 지나쳐도 **런타임이 한 번 더 막는다** — 새 호출부가 잊는 자리다."""
    from qa.session import Session

    s = Session(HomeSlot(new_run_id() + "-selftest"))
    try:
        s.capture_client()
    except Refused:
        pass
    except Exception as e:                       # NotSupported(Windows) 는 여기 뜻이 아니다
        raise AssertionError(f"Refused 가 아니라 {type(e).__name__} 이 났다: {e}")
    else:
        raise AssertionError("until 없는 캡처가 그냥 통과했다 — 규율이 런타임에 없다")


def test_the_settle_predicate_is_the_same_question_as_the_verdict():
    """★ 기다림과 판정이 **한 술어**인가(`qa/screens.py` 머리말의 규율).

    ⛔ 기다림이 판정보다 **약하면** 덜 그린 화면을 통과시킨다(거짓 초록) — 그것이
    이 게이트의 값이다. 강하면 다 그린 회차까지 상한을 태운다(느려질 뿐이지만 그 또한
    「왜 느리지」로 사람을 태운다). 그래서 양쪽으로 잰다.
    """
    from qa.scenarios.t0_core_loop import _judge_screen, _settled

    class _C(_FakeCtx):
        def __init__(self):
            super().__init__(_slot(), _FakeSession())
            self.findings = []

        def fail(self, *, oracle, key, severity, title, expected, actual, **kw):
            self.findings.append(oracle)

    #: (화면, 다 그렸나) — 가운데 둘이 부하 회차의 실제 모양이다(테두리만·탭 하나만).
    for text, done in (
            ("", False),
            ("┌──┐\n└──┘", False),
            ("┌──┐\n│ 1:zsh │\n└──┘", False),
            ("┌──┐\n│ 1:zsh  2:zsh │\n└──┘", True),
            (screens.TRACEBACK + "\n  …", True),      # 더 기다려도 안 나아진다
    ):
        assert _settled(text) is done, f"기다림의 판정이 어긋났다: {text!r}"
        if done and not screens.has_traceback(text):
            c = _C()
            _judge_screen(c, text, True, "probe")
            assert c.findings == [], \
                f"기다림은 «다 됐다»는데 판정은 결함을 냈다 — 두 술어다: {c.findings}"


def test_a_blank_verdict_keeps_the_capture_as_evidence():
    """⛔ 붉을 때 **재료를 남긴다** — 안 남기면 다음 사람이 아무것도 못 한다.

    pytmux-425·426·427 의 본문이 그 증거다: 「하네스가 화면을 못 받았나 클라가 첫 프레임
    전에 멈춰 섰나」를 나란히 적어 두고 **고르지 못한 채** 이슈가 셋 열렸다. 그 회차가
    남긴 증거 자리는 `qa/out/<run>/—`(빈 자리)였다. 여기서 두 가지를 잰다 —
    ⑴ 파일이 실제로 써지고 ⑵ 그 경로가 **결함 본문에 실린다**(써 놓고 안 가리키면
    리포트만 보는 사람에게는 없는 것과 같다).
    """
    from qa.run import Ctx
    from qa.scenarios.t0_core_loop import _judge_screen

    with tempfile.TemporaryDirectory() as d:
        ctx = Ctx(_slot(), _FakeSession(), "T0-core-loop", 1, run_dir=d)
        _judge_screen(ctx, "", True, "first", raw=b"\x1b[2Jrubbish")
        assert len(ctx.findings) == 1, ctx.findings
        f = ctx.findings[0]
        assert f.oracle == "client/paints_anything", f.oracle
        kept = os.path.join(d, "captures", "T0-core-loop-first.ansi")
        assert os.path.exists(kept), f"증거를 안 남겼다: {os.listdir(d)}"
        assert open(kept, "rb").read() == b"\x1b[2Jrubbish", "남긴 것이 캡처가 아니다"
        assert kept in f.actual, f"남겼는데 본문이 안 가리킨다: {f.actual!r}"

    # ⚠ 산출물 자리가 없으면(부분 런·자기 시험) **조용히 넘어간다** — 여기서 터지면
    #    진짜 결함이 IO 예외에 묻힌다(`qa/screens.py` 머리말과 같은 규율).
    quiet = Ctx(_slot(), _FakeSession(), "T0-core-loop", 1, run_dir="")
    _judge_screen(quiet, "", True, "first", raw=b"x")
    assert "증거" not in quiet.findings[0].actual, quiet.findings[0].actual


def test_scenario_registry_is_the_ssot():
    """파일만 만들고 등록을 잊으면 그 시나리오는 **영영 안 돈다**(조용한 커버리지 구멍)."""
    d = os.path.join(ROOT, "qa", "scenarios")
    on_disk = {n[:-3] for n in os.listdir(d)
               if n.endswith(".py") and not n.startswith("__")}
    registered = {m.__name__.rsplit(".", 1)[-1] for m in scenarios.REGISTRY}
    assert on_disk == registered, (
        f"등록소와 디렉터리가 갈렸다 — 미등록 {on_disk - registered} · "
        f"유령 {registered - on_disk}")


def test_every_scenario_declares_the_contract():
    for mod in scenarios.REGISTRY:
        for attr in ("NAME", "TIER", "TITLE"):
            assert getattr(mod, attr, None), f"{mod.__name__} 에 {attr} 이 없다"
        assert callable(getattr(mod, "run", None)), f"{mod.__name__}.run 이 없다"
        # 트래커는 시나리오 이름 앞머리에서 `tier:` 라벨을 뽑는다(intake.mjs labelsFor).
        assert mod.NAME.startswith(mod.TIER), \
            f"{mod.NAME} 은 티어({mod.TIER})로 시작해야 트래커가 라벨을 뽑는다"
        assert scenarios.by_name(mod.NAME) == (mod,)
        assert mod in scenarios.by_tier(mod.TIER)


# ── ⑸ 커버리지 원장 (pytmux/pytmux-145) ───────────────────────────────────────

def _ledger(drop=(), extra=(), replies=None):
    """제어 라인 인벤토리를 **전부 지난 척** 한 원장. `drop` 이 뮤테이션이다."""
    led = Ledger()
    for name in inventory.control_spellings():
        if name in drop:
            continue
        led.record("control", name, (replies or {}).get(name, "ok"))
    for name in extra:
        led.record("control", name)
    return led


def _rows_by_key(rows):
    return {r.surface.key: r for r in rows}


def test_inventory_reads_every_surface_from_the_repo_text():
    """⛔ 인벤토리는 **손으로 적지 않는다** — 손목록은 새 명령이 생긴 날 조용히 낡는다."""
    seen = {}
    for surface in inventory.SURFACES:
        names = surface.extract()
        assert names and all(isinstance(n, str) and n for n in names), surface.key
        assert len(set(names)) == len(names), f"{surface.key} 에 중복이 있다"
        seen[surface.key] = set(names)
    # 표면마다 「이건 반드시 있다」를 하나씩 못 박는다 — 추출기가 조용히 좁아지면
    # 커버리지가 저절로 올라가 보이기 때문이다(0건보다 잡기 어려운 부류).
    assert {"split-window", "kill-server", "coalesce"} <= seen["control"]
    assert "kill_pane" in seen["cmd-table"]
    assert "split-window" in seen["client-commands"]
    assert "kill-pane" in seen["palette"]


def test_inventory_refuses_to_return_an_empty_list(monkeypatch=None):
    """⛔ **0건은 「전부 커버」와 같은 모양이다** — 파서가 죽은 날 원장이 100% 로 뜬다.

    뮤테이션: 소스를 읽는 자리를 「그 표가 없는 파일」로 바꿔치기한다.
    """
    saved = inventory._read
    inventory._read = lambda rel: "def handle_control(self, line):\n    return 'ok'\n"
    try:
        for fn in (inventory.control_spellings, inventory.cmd_table_actions,
                   inventory.client_commands, inventory.palette_names):
            try:
                fn()
            except inventory.InventoryBroken:
                continue
            raise AssertionError(f"{fn.__name__} 이 빈 인벤토리를 조용히 돌려줬다")
    finally:
        inventory._read = saved


def test_the_ledger_bites_when_a_command_is_never_run():
    """★ **이 이슈의 받아들임 기준**(pytmux-145): 명령 하나를 안 지나면 원장이 그것을
    **미커버로 신고**해야 한다. 안 물면 원장은 100% 를 파는 장식이다."""
    rows, findings, _ = _ledger().audit({LEDGER_SCENARIO})
    control = _rows_by_key(rows)["control"]
    assert control.uncovered == (), f"전부 지났는데 미커버가 남았다: {control.uncovered}"
    assert [f for f in findings if f.oracle == "coverage/control"] == [], \
        "전부 지났는데 결함을 냈다 — 위양성"

    rows, findings, _ = _ledger(drop=("kill-server",)).audit({LEDGER_SCENARIO})
    control = _rows_by_key(rows)["control"]
    assert control.uncovered == ("kill-server",), control.uncovered
    hit = [f for f in findings if f.oracle == "coverage/control"]
    assert len(hit) == 1, "명령을 안 지났는데 원장이 안 물었다 — 공허한 원장"
    assert "kill-server" in hit[0].actual, hit[0].actual
    assert hit[0].severity == "S3"


def test_a_refused_command_does_not_count_as_covered():
    """⛔ 「보냈다」와 「먹었다」는 다른 사건이다 — `unknown:` 은 그 철자가 서버에서
    사라졌다는 뜻이고, 그걸 지남으로 세면 원장이 결함을 덮는다."""
    led = _ledger(replies={"kill-server": "unknown: kill-server",
                           "new-window": "no session"})
    rows, findings, _ = led.audit({LEDGER_SCENARIO})
    assert set(_rows_by_key(rows)["control"].uncovered) == {"kill-server", "new-window"}
    assert any(f.oracle == "coverage/control" for f in findings)


def test_the_ledger_flags_a_command_it_has_never_heard_of():
    """지난 이름이 인벤토리 밖이면 **추출기가 좁아졌거나 시나리오가 낡은 것**이다.
    둘 다 원장을 조용히 거짓말하게 만든다."""
    _, findings, _ = _ledger(extra=("no-such-command",)).audit({LEDGER_SCENARIO})
    stray = [f for f in findings if f.oracle == "coverage/stray"]
    assert len(stray) == 1 and "no-such-command" in stray[0].actual, findings


def test_unreachable_surfaces_are_unverified_not_defects():
    """⛔ 아무도 못 지나는 표면을 **결함**으로 내면 고칠 사람이 없는 이슈가 서고, 그런
    이슈가 QA 를 끈다(원칙 ⓓ). 그렇다고 통과도 아니다 — **미검증**이 그 자리다(원칙 ⓑ)."""
    rows, findings, skips = _ledger().audit({LEDGER_SCENARIO})
    unreachable = {s.key for s in inventory.SURFACES if s.reached_by is None}
    assert unreachable, "지날 수 없는 표면이 하나도 없다면 이 시험은 뜻이 없다"
    for key in unreachable:
        assert not _rows_by_key(rows)[key].measured
        assert any(s.step == f"coverage/{key}" for s in skips), key
        assert not [f for f in findings if f.oracle == f"coverage/{key}"], key
    for s in skips:
        assert s.reason.strip(), "사유 없는 미검증은 회계에서 통과와 구분되지 않는다"


def test_a_partial_run_does_not_report_the_others_as_uncovered():
    """`--scenario T0-core-loop` 만 돌린 런이 「T1 이 안 지났다」를 결함으로 내면 안 된다 —
    그건 제품의 결함이 아니라 **그 런의 범위**다."""
    _, findings, skips = _ledger(drop=("kill-server",)).audit({"T0-core-loop"})
    assert [f for f in findings if f.oracle == "coverage/control"] == []
    assert [s for s in skips if s.step == "coverage/control"] == []


def test_ledger_fingerprint_does_not_move_with_the_numbers():
    """표면 하나 = 이슈 하나. 커버리지 숫자가 바뀔 때마다 새 이슈가 태어나면
    「자동 QA 는 첫 주에 익사한다」(원칙 ⓔ)."""
    one = _ledger(drop=("kill-server",)).audit({LEDGER_SCENARIO})[1]
    two = _ledger(drop=("kill-server", "new-window")).audit({LEDGER_SCENARIO})[1]
    a = next(f for f in one if f.oracle == "coverage/control")
    b = next(f for f in two if f.oracle == "coverage/control")
    assert a.fp == b.fp, f"미커버 건수가 지문을 흔들었다: {a.fp} != {b.fp}"
    assert a.title == b.title, "제목에 휘발성 숫자가 들어갔다"


def test_the_report_shows_the_ledger_as_numbers():
    """★ 받아들임 기준의 나머지 절반 — **리포트에 숫자로 뜬다**."""
    rows = _ledger().audit({LEDGER_SCENARIO})[0]
    run = Run(runId="r", build="p4-1", head=1, dirty=False, stamped=True, seed=1,
              scenarios=[LEDGER_SCENARIO])
    txt = render_report(run, [], [], [], rows)
    assert "## 커버리지 원장" in txt
    for row in rows:
        assert f"| {row.total} |" in txt, f"{row.surface.key} 의 인벤토리 수가 안 보인다"
    # 원장이 없는 런은 **그렇다고 말한다** — 빈 절은 「0건 미커버」로 읽힌다.
    assert "부분 런" in "\n".join(render_ledger([]))


def test_the_runner_actually_threads_the_ledger_through_the_session():
    """⛔ 계약을 지켜도 **배선이 빠지면** 원장은 늘 0건을 세고 100% 미커버를 신고한다.

    소스를 직접 재는 이유는 `write_findings` 쪽 시험과 같다 — 실 데몬 없이도 「세는
    자리가 보내는 자리에 이어져 있는가」를 못으로 박을 수 있다.
    """
    with open(os.path.join(ROOT, "qa", "run.py"), encoding="utf-8") as fh:
        run_src = fh.read()
    assert "run_scenario(mod, slot, seed, ledger" in run_src, \
        "qa/run.py 가 시나리오에 원장을 안 넘긴다"
    assert "ledger.audit(ran)" in run_src, "qa/run.py 가 원장을 회계하지 않는다"
    # ★ 그림 증거의 자리도 같은 부류의 배선이다(T3) — 안 넘기면 시나리오가 슬롯에 남기고,
    #   슬롯은 런이 끝나면 지워지므로 결함이 가리키는 그림이 판정 직후 사라진다.
    assert "run_scenario(mod, slot, seed, ledger, run_dir)" in run_src, \
        "qa/run.py 가 시나리오에 런 산출물 자리를 안 넘긴다"
    with open(os.path.join(ROOT, "qa", "session.py"), encoding="utf-8") as fh:
        sess_src = fh.read()
    assert 'self.ledger.record("control", head, out)' in sess_src, \
        "Session.control 이 지난 명령을 원장에 안 적는다"


# ── ⑹ 실 GUI 창 (pytmux/pytmux-147) ───────────────────────────────────────────
#
# ⛔ **여기서도 실 창을 띄우지 않는다** — 이 파일의 계약은 「QA 층 자체」다(머리말). 실
#    창은 `qa/run.py --tier T3` 이 띄우고, 여기서는 **그 판정이 정말로 무는가**를 합성
#    프레임으로 잰다. 합성이라서 오히려 셀 수 있다: 배너를 몇 픽셀 그렸는지 우리가 안다.

def _paeth(a, b, c):
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    return a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)


def _encode_png(width, height, rows, filt=0, alpha=False):
    """스캔라인 필터를 **골라서** 굽는 최소 PNG 인코더(시험용).

    ⚠ 필터를 고를 수 있어야 하는 이유: `image` 크레이트는 adaptive 라 한 프레임 안에
    Sub·Up·Average·Paeth 가 섞여 나온다. 디코더가 그중 하나만 틀려도 그림이 조용히
    어긋나고, 그 위의 오라클은 자기가 무엇을 보는지 모른 채 판정한다.
    """
    import struct
    import zlib

    bpp = 4 if alpha else 3
    raw = bytearray()
    prev = bytes(width * bpp)
    for row in rows:
        line = bytes(row)
        assert len(line) == width * bpp
        raw.append(filt)
        if filt == 0:
            enc = line
        elif filt == 1:
            enc = bytes((line[i] - (line[i - bpp] if i >= bpp else 0)) & 0xFF
                        for i in range(len(line)))
        elif filt == 2:
            enc = bytes((line[i] - prev[i]) & 0xFF for i in range(len(line)))
        elif filt == 3:
            enc = bytes((line[i] - (((line[i - bpp] if i >= bpp else 0) + prev[i]) >> 1)) & 0xFF
                        for i in range(len(line)))
        elif filt == 4:
            enc = bytes((line[i] - _paeth(line[i - bpp] if i >= bpp else 0, prev[i],
                                          prev[i - bpp] if i >= bpp else 0)) & 0xFF
                        for i in range(len(line)))
        else:
            raise AssertionError(filt)
        raw += enc
        prev = line

    def chunk(kind, body):
        return (struct.pack(">I", len(body)) + kind + body
                + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF))

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6 if alpha else 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(bytes(raw))) + chunk(b"IEND", b""))


#: 합성 프레임 크기. T3 의 띠 상수(`TAB_BAND`·`NOTICE_BAND_H`)가 다 들어가야 뜻이 선다.
_W, _H = 200, 200
_BG = (26, 27, 38)
_INK = (120, 140, 220)
_RED = (240, 90, 120)


def _canvas(fill=_BG):
    return [[fill[0], fill[1], fill[2]] * _W for _ in range(_H)]


def _paint(rows, y0, y1, x0, x1, color):
    for y in range(y0, y1):
        for x in range(x0, x1):
            rows[y][x * 3:x * 3 + 3] = list(color)
    return rows


def _session_frame(tabs=1):
    """세션 화면 흉내 — 탭바 띠에 탭 수만큼 「알약」을 그린다."""
    from qa.scenarios.t3_gui_window import TAB_BAND

    rows = _canvas()
    _paint(rows, TAB_BAND[0] + 6, TAB_BAND[1] - 6, 5, 45, _INK)
    if tabs >= 2:
        _paint(rows, TAB_BAND[0] + 6, TAB_BAND[1] - 6, 55, 95, _INK)
    _paint(rows, 100, 104, 5, 90, _INK)                    # 셸 프롬프트 자리
    return rows


def _banner_frame(tabs=1):
    """아래 알림 띠에 오류 배너를 띄운 화면. 실제로 이 상자에서 본 그림이다."""
    from qa.scenarios.t3_gui_window import NOTICE_BAND_H

    rows = _session_frame(tabs)
    return _paint(rows, _H - NOTICE_BAND_H + 10, _H - NOTICE_BAND_H + 22, 5, 65, _RED)


def _palette_frame():
    """팔레트 오버레이 — 화면 전체를 어둡게 덮고 그 위에 목록을 그린다.

    ⚠ **「통짜 한 색」으로 만들지 않는다** — 그렇게 두면 `gui/draws_something` 이 물어서
    이 픽스처가 재려던 것(키 배선)이 아니라 엉뚱한 오라클을 재게 된다. 실물도 통짜가
    아니다(실측: 팔레트가 열린 화면의 최빈색 비율 0.53).
    """
    rows = _canvas((10, 10, 16))
    _paint(rows, 60, 140, 30, 170, (40, 42, 60))
    return _paint(rows, 66, 72, 36, 150, _INK)


def test_frames_decoder_reads_every_scanline_filter_back_exactly():
    """⛔ 필터 하나를 틀리면 그림이 **조용히** 어긋난다 — 다섯을 전부 왕복시킨다."""
    from qa.frames import read_png

    rows = _session_frame(tabs=2)
    with tempfile.TemporaryDirectory() as d:
        for filt in (0, 1, 2, 3, 4):
            p = os.path.join(d, f"f{filt}.png")
            with open(p, "wb") as fh:
                fh.write(_encode_png(_W, _H, rows, filt=filt))
            f = read_png(p)
            assert (f.width, f.height) == (_W, _H)
            assert f.rgb == b"".join(bytes(r) for r in rows), f"필터 {filt} 왕복이 깨졌다"

        # 알파가 붙은 판(색타입 6)도 같은 픽셀로 읽혀야 한다 — 실제 하네스가 내는 모양이다.
        rgba = [bytes(b for i in range(_W)
                      for b in (r[i * 3], r[i * 3 + 1], r[i * 3 + 2], 255)) for r in rows]
        p = os.path.join(d, "rgba.png")
        with open(p, "wb") as fh:
            fh.write(_encode_png(_W, _H, rgba, filt=4, alpha=True))
        assert read_png(p).rgb == b"".join(bytes(r) for r in rows)


def test_frames_decoder_refuses_shapes_it_cannot_read():
    """⛔ 못 읽은 것을 **빈 프레임으로 접지 않는다** — 접으면 디코더가 죽은 날 제품이
    「아무것도 안 그렸다」로 신고된다(파싱 실패를 초록으로 위장하는 것의 거울상)."""
    from qa.frames import NotAFrame, read_png

    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "nope.png")
        with open(p, "wb") as fh:
            fh.write(b"not a png at all")
        for path, blob in (
                (p, None),
                (os.path.join(d, "interlaced.png"),
                 bytearray(_encode_png(_W, _H, _session_frame()))),
        ):
            if blob is not None:
                blob[24] = 1                      # IHDR 의 인터레이스 칸을 켠다
                with open(path, "wb") as fh:
                    fh.write(bytes(blob))
            try:
                read_png(path)
            except NotAFrame:
                continue
            raise AssertionError(f"못 읽는 모양을 조용히 받아들였다: {path}")


def test_gui_frame_oracles_bite_and_stay_quiet_otherwise():
    """오라클 셋을 **합성 프레임**으로 잰다 — 배너 · 통짜 한 색 · 띠 안의 변화."""
    from qa.frames import read_png
    from qa.scenarios.t3_gui_window import (ALARM_PIXELS, BLANK_SHARE, NOTICE_BAND_H,
                                            TAB_BAND, TREE_DIFF_MIN)

    with tempfile.TemporaryDirectory() as d:
        def png(name, rows):
            p = os.path.join(d, name)
            with open(p, "wb") as fh:
                fh.write(_encode_png(_W, _H, rows, filt=4))
            return read_png(p)

        one, two = png("one.png", _session_frame(1)), png("two.png", _session_frame(2))
        bad = png("banner.png", _banner_frame(1))
        flat = png("flat.png", _canvas())

        band = (_H - NOTICE_BAND_H, _H)
        assert one.alarm(*band) == 0, "경보색이 없는데 물었다 — 위양성"
        assert bad.alarm(*band) >= ALARM_PIXELS, "배너를 그렸는데 오라클이 안 물었다"
        assert flat.dominant_share() > BLANK_SHARE, "통짜 한 색을 못 봤다"
        assert one.dominant_share() <= BLANK_SHARE, "그림이 있는데 「통짜」라고 했다"
        assert one.diff_ratio(one) == 0.0
        assert two.diff_ratio(one, *TAB_BAND) >= TREE_DIFF_MIN, \
            "탭이 늘었는데 탭바 띠가 안 바뀌었다고 읽었다"
        # ⛔ 띠 밖의 변화는 탭바 오라클을 통과시키면 안 된다(그러면 무엇을 재는지 모른다).
        elsewhere = png("elsewhere.png", _paint(_session_frame(1), 150, 160, 5, 90, _INK))
        assert elsewhere.diff_ratio(one, *TAB_BAND) == 0.0


class _GuiCtx(_RecCtx):
    """T3 를 돌리는 ctx — 슬롯·런 산출물 자리까지 흉내낸다."""

    def __init__(self, session, run_dir):
        super().__init__(session=session, scenario="T3-gui-window")
        self.run_dir = run_dir
        self.slot = self

    def residue(self):
        return []


class _FakeGui:
    """`gui_frame` 만 있는 가짜 세션. `plan` 이 프레임을 정하는 뮤테이션 손잡이다."""

    def __init__(self, plan, refuse=None, scale=1):
        self.plan = plan
        self.scale = scale
        self.refuse = refuse
        self.calls = []

    def gui_frame(self, path, keys=None, timeout=None):
        from qa.session import GuiShot, NotSupported

        if self.refuse:
            raise NotSupported(self.refuse)
        self.calls.append((os.path.basename(path), keys))
        rows = _blow_up(self.plan[len(self.calls) - 1], self.scale)
        w, h = _W * self.scale, _H * self.scale
        with open(path, "wb") as fh:
            fh.write(_encode_png(w, h, rows, filt=4))
        return GuiShot(binary="fake-gui", rc=0, stdout=f"frame-dump: {path} ({w}x{h})",
                       stderr="", path=path, said=(w, h))

    def control(self, line):
        return "ok"

    def tree(self):
        return 2, 3

    def stop(self):
        pass


def _run_t3(plan=None, refuse=None, scale=1, window=(_W, _H)):
    from harness import patched
    from qa.scenarios import t3_gui_window as t3

    # 합성 프레임은 작다 — 그 크기를 「배율 1 의 창」으로 삼는다.
    with tempfile.TemporaryDirectory() as d, patched(t3, WINDOW=window):
        ctx = _GuiCtx(_FakeGui(plan or [], refuse=refuse, scale=scale), d)
        t3.run(ctx)
        return ctx


def _blow_up(rows, scale):
    """같은 창을 배율 `scale` 모니터에서 뜬 것 — 논리 픽셀 하나가 scale×scale 이 된다."""
    out = []
    for row in rows:
        wide = [c for x in range(len(row) // 3) for c in row[x * 3:x * 3 + 3] * scale]
        out.extend([wide] * scale)
    return out


def test_t3_is_quiet_when_the_window_behaves():
    """⛔ 위양성이 최대의 적이다(원칙 ⓓ) — 멀쩡한 네 장에 결함을 내면 이 티어는 꺼진다."""
    ctx = _run_t3([_session_frame(1), _session_frame(1), _session_frame(2), _palette_frame()])
    assert ctx.findings == [], ctx.findings
    # 마우스만 미검증이다 — 그것은 이 상자에 하네스가 없다는 사실이고 통과가 아니다.
    assert [n for n, _r in ctx.skips] == ["mouse"], ctx.skips


def test_t3_bites_when_the_window_shows_an_error_banner():
    """★ **이 이슈가 첫 런에서 실제로 잡은 것**(pytmux/pytmux-147) — 트리를 바꾼 뒤 붙은
    창이 「Disconnected …」 배너를 띄운 채로 그려졌다. 사람 눈 대신 색이 그것을 본다."""
    ctx = _run_t3([_session_frame(1), _session_frame(1), _banner_frame(2), _palette_frame()])
    hit = [(o, s) for o, s, _k, _a in ctx.findings]
    assert hit == [("gui/no_alarm_banner", "S1")], ctx.findings


def test_t3_bites_when_the_tree_never_reaches_the_window():
    """`client/CLAUDE.md` 가 말한 「GUI 쪽 배선 누락」 — 서버는 탭 둘이라는데 창은 그대로."""
    ctx = _run_t3([_session_frame(1), _session_frame(1), _session_frame(1), _palette_frame()])
    hit = [(o, s) for o, s, _k, _a in ctx.findings]
    assert hit == [("gui/tree_reaches_window", "S1")], ctx.findings


def test_t3_measures_the_same_bands_on_a_hidpi_monitor():
    """★ pytmux-1092 — 배율 2 모니터에서 탭바 띠가 머리줄을 재 멀쩡한 창을 S1 로 신고했다.

    세 방향을 다 잰다: 멀쩡하면 조용하고 · 안 따라오면 물고 · 배너도 여전히 문다."""
    ok = [_session_frame(1), _session_frame(1), _session_frame(2), _palette_frame()]
    ctx = _run_t3(ok, scale=2)
    assert ctx.findings == [], ctx.findings
    assert [n for n, _r in ctx.skips] == ["mouse"], ctx.skips

    stuck = [_session_frame(1), _session_frame(1), _session_frame(1), _palette_frame()]
    hit = [(o, s) for o, s, _k, _a in _run_t3(stuck, scale=2).findings]
    assert hit == [("gui/tree_reaches_window", "S1")], hit

    banner = [_session_frame(1), _session_frame(1), _banner_frame(2), _palette_frame()]
    hit = [(o, s) for o, s, _k, _a in _run_t3(banner, scale=2).findings]
    assert hit == [("gui/no_alarm_banner", "S1")], hit


def test_t3_does_not_guess_the_scale_of_an_odd_sized_window():
    """창이 기본 크기의 배수가 아니면 띠를 어디서 잴지 모른다 — 결함도 통과도 아닌 미검증."""
    plan = [_session_frame(1), _session_frame(1), _session_frame(2), _palette_frame()]
    ctx = _run_t3(plan, window=(_W, _H - 40))
    assert ctx.findings == [], ctx.findings
    assert [n for n, _r in ctx.skips][:1] == ["first-attach"], ctx.skips
    assert "배율을 못 정한다" in dict(ctx.skips)["first-attach"], ctx.skips


def test_t3_bites_when_keys_never_reach_the_window():
    """키를 넣었는데 화면이 안 움직이면 팔레트가 안 열린 것이다."""
    ctx = _run_t3([_session_frame(1), _session_frame(1), _session_frame(2), _session_frame(2)])
    hit = [(o, s) for o, s, _k, _a in ctx.findings]
    assert hit == [("gui/keys_reach_window", "S1")], ctx.findings


def test_t3_bites_when_two_attaches_disagree():
    """같은 세션에 두 번 붙었는데 그림이 다르면 한쪽이 세션을 잘못 그린 것이다."""
    ctx = _run_t3([_banner_frame(1), _session_frame(1), _session_frame(2), _palette_frame()])
    hit = [(o, s) for o, s, _k, _a in ctx.findings]
    # 첫 장은 배너로 먼저 걸린다(판정은 말해 주는 것이 많은 쪽부터) — 그러면 대조군이
    # 없으므로 안정성은 **미검증**이지 통과가 아니다.
    assert hit == [("gui/no_alarm_banner", "S1")], ctx.findings
    assert "부착 안정성은 미검증" in dict(ctx.skips)["reattach"], ctx.skips


def test_t3_reports_every_step_as_unverified_when_the_box_cannot_run_a_window():
    """★★ **이 이슈의 받아들임 기준 둘째**(pytmux-147): GUI 를 못 띄우는 상자에서는
    **사유 붙은 SKIP** 으로 나오고 리포트가 「미검증」이라고 말한다.

    ⛔ 조용히 빠지면 그 상자에서 T3 은 「돌았고 결함 0」과 구별되지 않는다(원칙 ⓑ · rc 3
       의 존재 이유). 그리고 **결함으로 내서도 안 된다** — 고칠 사람이 없는 이슈가 선다.
    """
    ctx = _run_t3(refuse="실 GUI 이진이 없다 — cargo build -p gui --bin pytmux-gui")
    assert ctx.findings == [], "못 잰 것을 결함으로 냈다"
    steps = [n for n, _r in ctx.skips]
    assert steps == ["first-attach", "reattach", "layout-mirror", "key-wiring", "mouse"], steps
    assert all(r.strip() for _n, r in ctx.skips), "사유 없는 SKIP 은 통과와 구분되지 않는다"


def test_gui_binary_refuses_to_measure_a_binary_that_is_not_there():
    """⛔ 「없으면 통과」로 접지 않는다 — 사유를 들고 `NotSupported` 로 나온다."""
    from qa.session import NotSupported, gui_binary

    saved = os.environ.get("PYTMUX_GUI")
    os.environ["PYTMUX_GUI"] = os.path.join(tempfile.gettempdir(), "no-such-pytmux-gui")
    try:
        gui_binary()
    except NotSupported as e:
        assert "cargo build" in str(e), f"고치는 법을 안 알려 준다: {e}"
    else:
        raise AssertionError("없는 이진으로 재겠다고 답했다")
    finally:
        if saved is None:
            os.environ.pop("PYTMUX_GUI", None)
        else:
            os.environ["PYTMUX_GUI"] = saved


def test_the_gui_harness_attaches_to_the_slot_and_never_starts_its_own_server():
    """⛔ 인자 없이 띄우면 서버를 못 찾았을 때 **직접 띄운다**(`Plan::FindOrStart`) — 그
    순간 격리 밖의 데몬이 생기고, 그것이 이 층에서 가장 비싼 사고의 씨앗이다(§안전 규율).
    """
    with open(os.path.join(ROOT, "qa", "session.py"), encoding="utf-8") as fh:
        src = fh.read()
    assert '"--socket", endpoint' in src, "GUI 를 엔드포인트로 지목해 붙이지 않는다"
    assert "self.slot.spawned.append(p.pid)" in src, \
        "우리가 띄운 GUI 의 pid 를 안 쥔다 — 정리가 이름 매칭으로 번진다"


async def test_residue_counts_a_server_we_started_that_did_not_die():
    """★ 잔여 판정이 **「소켓이 대답하나」만 보면 눈이 먼다**(pytmux-435 ③).

    재기동은 소켓 이름을 가져간다 — 앞 주인은 도달 불가가 된 소켓을 쥔 채 그대로 살 수
    있고(거두기가 실패한 회차), 그때 `probe` 는 **새 주인**을 보고 「깨끗하다」고 답한다.
    그 눈먼 자리에서 시험 슬롯 하나에 서버 **13개**가 8월 2일부터 살아 있었다(playground
    실측 2026-09-02 · 각 누적 CPU 155분). 정리 코드는 **있었고** 결과를 아무도 안 쟀다.

    ⚠ **양쪽을 다 잰다** — 살아 있으면 세고, 죽은 뒤에는 조용해야 한다. 뒤엣것이 없으면
    이 오라클은 매 런 잔여를 신고하는 늑대소년이 된다(원칙 ⓓ).
    """
    import subprocess
    with _slot() as slot:
        # 진짜 서버는 필요 없다 — 재는 것은 「등록된 pid 가 살아 있으면 세는가」다.
        child = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        slot.spawned.append(child.pid)
        try:
            left = slot.residue(timeout=0.4, step=0.1)
            assert any(str(child.pid) in line for line in left), (child.pid, left)
        finally:
            child.kill()
            child.wait()
        assert slot.residue(timeout=0.4, step=0.1) == [], "죽은 뒤에도 잔여로 셌다"


async def test_residue_does_not_count_a_process_we_already_reaped():
    """⛔ **좀비를 잔여로 세지 않는다** — 이 오라클이 처음 돌던 날 그것으로 결함 4건을
    헛으로 냈다(2026-09-02 · pytmux-445..448 = 위양성).

    슬롯이 띄우는 서버는 `Popen(..., start_new_session=True)` 라 **이 프로세스의 직계
    자식**이다. SIGKILL 만 하고 `waitpid` 를 안 하면 좀비로 남고, `os.kill(pid, 0)` 은
    좀비에도 성공한다(실측 `ps -o stat` = `Z`). 그러면 정리는 완벽했는데 판정이 「남았다」
    가 된다 — 위양성은 QA 를 끈다(원칙 ⓓ). 이 저장소가 같은 교훈을 이미 적어 뒀다:
    「alive 는 짐작이 아니라 waitpid 다」(pytmux-425·426·427).

    ★ 재는 것은 **`reap()` 뒤에 조용한가**다 — 죽인 쪽이 거두기까지 해야 성립한다.
    """
    import subprocess
    with _slot() as slot:
        # ☠ **`start_new_session=True` 를 빼면 이 시험이 스위트를 통째로 끈다**
        #   (pytmux-451 · 2026-09-03). `slot.reap()` 은 `proc.terminate(pid, force=True)`
        #   이고 그것은 POSIX 에서 `os.killpg(os.getpgid(pid), SIGKILL)` 이다 — 대역이
        #   러너와 **같은 프로세스 그룹**에 있으면 그 한 줄이 **러너와 부모 셸을** 죽인다
        #   (실측: 출력도 트레이스백도 없이 사라진다). 이 저장소가 이미 한 번 밟은
        #   부류다(`pty_backend._UnixPty._signal_group` · p4 67413 · lessons_2026-07-26).
        #
        #   ★ 그리고 이것이 **재려는 상황에 맞는** 모양이기도 하다: 위 독스트링이 적듯
        #   슬롯이 띄우는 서버가 `Popen(..., start_new_session=True)` 다. 세션을 갈라도
        #   **직계 자식인 것은 그대로**라 좀비·`waitpid` 를 재려던 뜻은 안 상한다.
        # 신원 표지: 슬롯 홈 경로를 argv 에 싣는다 — reap() 은 명령줄이 **이 슬롯의
        # 것**일 때만 쏜다(pytmux-34 #7). 실 서버는 엔드포인트(홈 아래 소켓)가 그 표지다.
        child = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)", slot.home],
            start_new_session=True,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        slot.spawned.append(child.pid)
        try:
            assert slot.residue(timeout=0.4, step=0.1), "살아 있는데 안 셌다(대조군)"
            slot.reap()
            left = slot.residue(timeout=0.4, step=0.1)
            assert left == [], f"거둔 뒤에도 잔여로 셌다 — 좀비를 세고 있다: {left}"
        finally:
            try:
                child.kill()
            except OSError:
                pass
            try:
                child.wait(timeout=5)
            except Exception:
                pass


def test_wipe_reaps_before_it_deletes_the_pid_files():
    """⛔ **`wipe()` 는 지우기 전에 거둬야 한다**(pytmux-435 ⑤ · 2026-09-04).

    `qa/run.py` 의 `finally` 는 시나리오가 `Session.stop()`(정상 경로의 `reap()`)을 못
    부르고 죽었을 때도 `slot.wipe()` 만 부른다. 그때 `wipe()` 가 지우기만 하고 안
    거두면 `state/` 의 pid 파일이 먼저 사라진 뒤라 **다음 런도 이 런도** 그 서버를 다시
    못 찾는다 — 그 눈먼 자리에서 슬롯 하나에 서버 13개가 8월 2일부터 살아 있었다.

    재는 것은 **호출부**다 — `reap()` 을 손으로 안 불러도(시나리오가 죽었을 때처럼)
    `wipe()` 혼자 살아 있는 프로세스를 거두는가. 헬퍼(`reap()`)가 옳아도 호출부가 그것을
    빼먹으면 공허 통과다(이 저장소의 되풀이된 함정).
    """
    import subprocess
    with _slot() as slot:
        # ☠ start_new_session=True 를 빼면 이 시험이 스위트를 통째로 끈다 — 위
        #   test_residue_does_not_count_a_process_we_already_reaped 의 주석 그대로다.
        child = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)", slot.home],
            start_new_session=True,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        slot.spawned.append(child.pid)
        try:
            home = slot.home
            slot.wipe()                        # ⛔ reap() 을 여기서 손으로 안 부른다
            assert not os.path.exists(home), "슬롯 디렉터리가 안 지워졌다(대조군)"
            left = slot.residue(timeout=3.0, step=0.1)
            assert left == [], (
                f"wipe() 뒤에도 우리가 띄운 프로세스가 살아 있다 — 지우기 전에 안 거뒀다: {left}")
        finally:
            try:
                child.kill()
            except OSError:
                pass
            try:
                child.wait(timeout=5)
            except Exception:
                pass


def test_reap_does_not_shoot_a_pid_that_is_no_longer_ours():
    """⛔ **pid 파일의 번호가 재사용됐으면 쏘지 않는다**(pytmux-34 #7).

    pty-host 는 QA 의 자식이 아니라 먼저 죽을 수 있고 그 번호는 재사용된다. `reap()` 은
    `proc.terminate(force=True)`(POSIX 프로세스 그룹 · Windows 트리 전체)로 쏘므로, 신원을
    안 보면 그 번호를 받은 **사용자의 라이브 서버·셸 트리**가 날아간다. 대역으로 슬롯과
    무관한 프로세스를 띄워 그 pid 를 pid 파일에 적고, reap() 뒤에도 살아 있어야 한다.
    대조군: 슬롯 표지가 있는 프로세스는 같은 경로로 죽는다."""
    import subprocess
    import time
    with _slot() as slot:
        os.makedirs(slot.state_dir, exist_ok=True)
        stranger = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(60)"],
            start_new_session=True,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        ours = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(60)",
             "--pidfile", os.path.join(slot.state_dir, "x.ptyhost.pid")],
            start_new_session=True,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            for name, p in (("a", stranger), ("b", ours)):
                with open(os.path.join(slot.state_dir, name + ".ptyhost.pid"), "w",
                          encoding="utf-8") as fh:
                    fh.write(str(p.pid))
            slot.reap()
            ours_dead = False
            for _ in range(50):
                if ours.poll() is not None:
                    ours_dead = True
                    break
                time.sleep(0.1)
            assert stranger.poll() is None, \
                "슬롯과 무관한 프로세스를 pid 파일 번호만 믿고 죽였다"
            assert ours_dead, "슬롯 표지가 있는 pty-host 를 못 죽였다(대조군 — 공허 통과)"
        finally:
            for p in (stranger, ours):
                try:
                    p.kill()
                except OSError:
                    pass
                try:
                    p.wait(timeout=5)
                except Exception:
                    pass
    # 호출부: reap 경로가 신원 판정을 실제로 거친다(헬퍼만 있고 안 부르면 공허 통과).
    import inspect
    from qa import env as qa_env
    src = inspect.getsource(qa_env.HomeSlot.reap)
    assert "_still_ours(" in src
    assert "command_line(" in inspect.getsource(qa_env.HomeSlot._still_ours)


def test_slot_keeps_the_real_token_db_out():
    """pytmux-34 #9: 슬롯 서버가 사용자의 실 토큰 DB(72MB)를 슬롯으로 복사해 오면 안 된다.
    종전에는 슬롯이 스위치(`PYTMUX_NO_DB_MIGRATE`)를 세워 막았다 — 그 복사 자체를 토큰 DB 와 함께
    pytmux-885 에서 걷었으니 스위치도 걷었다(서버는 그 변수를 안 읽는다). 슬롯이 스위치를 다시
    세우거나 그 변수를 흐트러뜨리지 않는지만 잰다. (실 동기화 서버를 막던 스위치는 pytmux-883 에서
    걷었다.)"""
    before = os.environ.get("PYTMUX_NO_DB_MIGRATE")
    with _slot() as slot:
        assert os.environ.get("PYTMUX_NO_DB_MIGRATE") == before
        assert slot.home
    assert os.environ.get("PYTMUX_NO_DB_MIGRATE") == before


def test_slot_turns_the_real_usage_api_off_and_restores_it():
    """슬롯 서버는 사용자의 실 계정으로 사용량 API 를 부르지 않는다(pytmux-1019). 스위트가 이미 그
    변수를 "0" 으로 세워 두므로, 값을 «켜» 놓고 들어가야 슬롯이 끈 것인지 알 수 있다."""
    from pytmuxlib.claude import usageapi
    saved = os.environ.get(usageapi.ENV_DISABLE)
    try:
        os.environ[usageapi.ENV_DISABLE] = "1"
        assert not usageapi.disabled(), "대조군이 안 선다"
        with _slot():
            assert usageapi.disabled(), "슬롯 안의 서버가 실 사용량 API 를 부른다"
        assert os.environ[usageapi.ENV_DISABLE] == "1", "슬롯을 나가며 안 되돌렸다"
    finally:
        if saved is None:
            os.environ.pop(usageapi.ENV_DISABLE, None)
        else:
            os.environ[usageapi.ENV_DISABLE] = saved


def test_the_ledger_is_not_reported_for_a_scenario_that_died_halfway():
    """⛔ **없는 커버리지 구멍을 신고하면 원장이 아니다**(pytmux-482 · 2026-09-04).

    2026-09-03 회차는 `selectt` 에서 시한을 넘겨 시나리오가 중단됐는데, 원장은 그때까지
    적힌 것만 보고 «control 14/49 · 미커버 35» 를 신고했다 — 그 35 는 결함이 아니라
    **안 돈 것**이다(한가한 상자에서 같은 시나리오는 **49/49** 를 낸다).

    `qa/run.py` 에는 *"원장을 소유한 시나리오가 안 돈 런에서는 원장을 내지 않는다"* 는
    가드가 이미 있었는데, 그것이 막는 것은 「**안 돈**」이고 그 사이로 「**돌다 죽은**」이
    샜다. 이 시험은 그 갈래가 다시 열리지 않게 소스로 못박는다 — 실제로 죽는 런을
    만들려면 부하가 필요해 값으로 재기 어렵고, 그때 조용히 되돌아오는 것이 이 부류다.
    """
    import ast
    import os
    src_path = os.path.join(os.path.dirname(__file__), "..", "qa", "run.py")
    with open(src_path, encoding="utf-8") as fh:
        src = fh.read()
    tree = ast.parse(src, filename=src_path)

    # ⓐ 중단된 이름을 모으는 자리가 있다.
    assert "aborted" in src, "중단된 시나리오를 모으는 자리가 사라졌다"
    # ⓑ 원장이 보는 집합에서 그것을 **뺀다**. 문자열이 아니라 **식**으로 확인한다 —
    #    주석에 그렇게 적어 두고 코드가 안 그러는 것이 이 부류의 실패다.
    subtracted = any(
        isinstance(n, ast.BinOp) and isinstance(n.op, ast.Sub)
        and isinstance(n.right, ast.Name) and n.right.id == "aborted"
        for n in ast.walk(tree))
    assert subtracted, (
        "원장이 보는 `ran` 에서 중단된 시나리오를 안 뺀다 — 그러면 거기까지만 돈 런이 "
        "«미커버»를 신고한다(pytmux-482)")
    # ⓒ 중단되는 갈래 **둘 다**(환경 실패·예외) 그 집합에 넣는다. 하나만 넣으면 나머지
    #    하나로 죽은 런이 여전히 거짓 구멍을 신고한다.
    assert src.count("aborted.add(") >= 2, (
        "중단 갈래 둘(환경 실패·시나리오 예외) 중 하나만 세고 있다")


def test_every_qa_budget_is_load_tolerant_and_overridable():
    """⛔ **예산을 하나만 고치면 그 뿌리의 다음 그림자가 그대로 온다**(pytmux-479).

    2026-09-03 회차는 부하 하나로 넷을 냈다(480·481 = 제어 라인 시한 · 482 = 그 크래시가
    남긴 거짓 커버리지 구멍 · 479 = **데몬 기동 시한**). 앞 CL 이 제어 라인만 올리고 이
    자리를 빠뜨렸다 — 같은 실수가 다음에 또 나지 않게 **예산 전수**를 여기서 센다.

    재는 것 셋: ⓐ 부하를 견딜 만큼 크다 ⓑ 무거운 상자에서 **올릴 길**이 있다
    ⓒ 그 값을 **재서 남긴다**(예산만 올리고 계측을 안 달면 다음 회차가 처음부터 다시 잰다)."""
    import importlib
    sess = importlib.import_module("qa.session")
    budgets = (
        ("CLI_TIMEOUT", 60.0, "PYTMUX_QA_CLI_TIMEOUT", "slowest_cli"),
        ("START_TIMEOUT", 30.0, "PYTMUX_QA_START_TIMEOUT", "start_secs"),
    )
    src = open(sess.__file__, encoding="utf-8").read()
    for name, floor, env, measured in budgets:
        value = getattr(sess, name, None)
        assert isinstance(value, float), f"{name} 이 없다 — 예산이 코드에 박혀 있다"
        assert value >= floor, (
            f"{name} 이 부하를 못 견딘다: {value}초 (2026-09-03 에 실제로 깨진 값들: "
            "제어 라인 20초 · 데몬 기동 12초)")
        assert env in src, f"{name} 을 무거운 상자에서 올릴 길이 없다"
        assert measured in src, f"{name} 을 올리면서 «얼마나 걸렸나»를 안 남긴다"


def test_a_slow_control_line_is_named_not_just_timed_out():
    """예산을 올리면서 **계측을 함께 단다**(pytmux-480·481 · pytmux-382 가 간 길).

    예산만 올리면 다음에 또 걸렸을 때 「부하였나 진짜였나」를 처음부터 다시 재야 한다.
    그래서 세션이 **가장 오래 걸린 제어 라인**을 들고 있고, 시한 메시지가 그 값을 말한다.
    """
    import importlib
    sess = importlib.import_module("qa.session")
    assert sess.CLI_TIMEOUT >= 60.0, (
        f"제어 라인 예산이 부하를 못 견딘다: {sess.CLI_TIMEOUT}초 "
        "(20초는 2026-09-03 에 실제로 깨졌다)")
    src = open(sess.__file__, encoding="utf-8").read()
    assert "slowest_cli" in src, "가장 느렸던 제어 라인을 안 들고 있다"
    assert "PYTMUX_QA_CLI_TIMEOUT" in src, "무거운 상자에서 올릴 길이 없다"
    # 시한 초과가 **환경 실패**로 적혀야 한다 — `scenario_crashed`(S2)로 새면 그 회차의
    # 원장이 거짓 구멍을 신고한다(위 시험과 같은 뿌리).
    assert "EnvBroken(" in src.split("except subprocess.TimeoutExpired:")[1][:600], \
        "시한 초과가 환경 실패로 안 적힌다"


# ── ⑹ 가짜 Claude 입력기 (pytmux/pytmux-856) ──────────────────────────────────
#
# 대역이 거짓말을 하면 그 위의 오라클은 전부 공허하다. 그래서 둘을 잰다 — ⑴ 대역 자신이
# readline 표를 지키고, 그 표가 **고장을 실제로 잡는다**(Ctrl+U 를 부러뜨리면 붉다) ⑵
# 시나리오의 판정이 **854 의 모양**(커서가 가운데인데 백스페이스 N 번)을 실제로 문다.
# 리포트는 실 데몬 없이 대역의 오프라인 모형으로 짓는다 — 실 런이 짓는 것과 같은 모양이다.

def _fake():
    from qa import fake_claude
    return fake_claude


def test_fake_claude_keeps_its_readline_table():
    """대역의 키 동작이 적합성 표와 같다. ⛔ 여기가 붉으면 T4 의 판정은 뜻이 없다."""
    assert _fake().conformance() == [], _fake().conformance()


def test_fake_claude_table_bites_when_ctrl_u_breaks():
    """⛔ 표 자체를 변이로 검증한다 — 대역의 Ctrl+U 를 부러뜨리면 표가 그 이름을 대야 한다.

    두 길로 부러뜨린다: 고장 주입(`--ignore-key ctrl-u`)과 처리기 바꿔치기. 앞엣것만 재면
    「고장 주입 손잡이가 표를 깬다」는 것만 확인되고, 처리기가 틀렸을 때 표가 무는지는
    모른다."""
    f = _fake()
    bad = f.conformance(f.Faults(ignore=("ctrl-u",)))
    assert [b.split(":")[0] for b in bad] == ["ctrl-u", "ctrl-u-multiline"], bad
    saved = f._KEYS["ctrl-u"]
    f._KEYS["ctrl-u"] = f.Editor.k_ctrl_k                 # 엉뚱한 방향으로 지운다
    try:
        mutated = f.conformance()
    finally:
        f._KEYS["ctrl-u"] = saved
    assert any(b.startswith("ctrl-u") for b in mutated), mutated
    assert f.conformance() == []


def test_fake_claude_fault_knobs_do_what_they_say():
    f = _fake()
    ed = f.run_keys("abcdef", f.Faults(drop_every=2))
    assert (ed.text, ed.dropped, ed.keys) == ("ace", 3, 6)
    ed = f.run_keys("x\x1b[200~a\nb\nc\x1b[201~", f.Faults(paste_collapse=2))
    assert ed.text == "x[Pasted text #1 +2 lines]", ed.text
    assert ed.expanded() == "xa\nb\nc", "자리표시자가 진짜 내용을 잃었다"
    ed.handle(("key", "backspace"))
    assert ed.text == "x", "자리표시자는 한 덩어리로 지워진다"
    ed = f.run_keys("abc", f.Faults(ignore=("ctrl-a",)))
    f.run_keys("\x01Z", editor=ed)
    assert (ed.text, ed.ignored) == ("abcZ", 1)
    # 소프트 커서 — 하드웨어 커서를 숨기고 그 칸을 반전으로 그린다.
    frame = f.render(f.run_keys("hi"), 40, 10)
    soft, hard = f.paint(frame, True, 40), f.paint(frame, False, 40)
    assert "\x1b[7m" in soft and "\x1b[?25h" not in soft
    assert "\x1b[7m" not in hard and hard.endswith("\x1b[?25h")
    assert f.FOOTER not in "\n".join(f.render(f.run_keys(""), 40, 10, footer=False).lines)
    assert f._norm_key("Ctrl+U") == f._norm_key("C-u") == "ctrl-u"


def test_fake_claude_never_erases_its_own_right_border():
    """폭을 꽉 채운 줄 뒤에 EL 을 내면 «줄바꿈 대기» 자리의 마지막 글자가 지워진다
    (실측 2026-12-09 첫 런: `╮`·`│` 가 사라졌다). 그린 판이 화면과 같아야 대조가 선다."""
    f = _fake()
    frame = f.render(f.run_keys("hello"), 30, 10)
    out = f.paint(frame, False, 30)
    full = [ln for ln in frame.lines if f.text_width(ln) >= 30]
    assert full, "꽉 찬 줄(상자 테두리)이 없다 — 이 시험이 재는 것이 사라졌다"
    for line in full:
        assert line + "\x1b[K" not in out, "꽉 찬 줄 뒤에 EL 을 냈다: " + line
    assert "\x1b[K" in out, "짧은 줄의 꼬리는 여전히 지워야 한다"


def test_fake_claude_wraps_by_cells_and_keeps_the_cursor_on_the_edit_point():
    f = _fake()
    rows, pos = f.layout("ab한글", 3, 4)        # 'ab' + '한'(2칸) 이 4칸을 채운다
    assert rows == ["ab한", "글"] and pos == (1, 0), (rows, pos)
    rows, pos = f.layout("abcd", 4, 4)          # 꽉 찬 행의 끝 → 다음 행의 처음
    assert rows == ["abcd", ""] and pos == (1, 0), (rows, pos)
    rows, pos = f.layout("ab\ncd", 4, 10)
    assert rows == ["ab", "cd"] and pos == (1, 1)
    frame = f.render(f.run_keys("hello 세계\x1b[D"), 40, 10)
    assert frame.cursor == (frame.box_top + 1, 4 + f.text_width("hello 세")), frame.cursor


def test_pytmux_scraper_reads_the_fake_box():
    """대역의 그림이 pytmux 의 입력칸 긁기가 받는 모양이다 — 아니면 T4 의 긁기 오라클은
    대역의 그림을 재는 것이 된다. 여러 줄(하드 개행)까지 읽혀야 한다."""
    from pytmuxlib.claude.claude import claude_input_box
    f = _fake()
    for typed, want in (("hello 세계", "hello 세계"), ("one\x1b\rtwo", "one\ntwo"),
                        ("", "")):
        frame = f.render(f.run_keys(typed), 60, 20)
        got = claude_input_box(frame.lines, (), frame.cursor[0])
        assert got == want, (typed, got, frame.lines)


def test_942_fake_claude_word_wrap_is_claudes_and_the_scraper_reads_it_back():
    """pytmux-942: `--word-wrap` 대역은 실 Claude 처럼 낱말로 접는다(접힌 공백은 윗행 끝 · 꽉 찬 행 뒤 공백은
    아랫행 머리 · 긴 낱말은 칸으로). ⑴ 독립 구현 둘(대역 `layout_words` · 시험 대역 `_fake_prompt.claude_wrap`)이
    같은 행을 낸다 ⑵ pytmux 의 긁기가 그 그림에서 **원 버퍼 그대로**를 읽고 커서도 맞다 ⑶ 짧은 줄 뒤 진짜
    줄바꿈은 개행 그대로(대조군) ⑷ 손잡이가 인자·환경변수로 켜진다."""
    import random
    from _fake_prompt import ambiguous_hidden, claude_wrap
    from pytmuxlib.claude.claude import claude_input_map, fold_align, same_spot
    f = _fake()
    rnd = random.Random(942)
    vocab = ["a", "to", "the", "fold", "ipsum", "consectetur", "가나", "한국어로", "x" * 50, "y" * 90]
    seen_hidden = seen_drop = 0
    for cols in (40, 80, 108):
        for _ in range(40):
            text = " ".join(rnd.choice(vocab) for _ in range(rnd.randint(1, 30)))
            if rnd.random() < 0.3:
                text += "\n" + " ".join(rnd.choice(vocab) for _ in range(rnd.randint(1, 3)))
            cur = rnd.randint(0, len(text))
            rows, pos = f.layout_words(text, cur, cols - 6)
            want = []
            for ln in text.split("\n"):
                # 접힌 행(논리 줄 첫 행이 아닌 행)은 머리 공백을 안 그린다(pytmux-948 · trimStart).
                want += [ln[a:b] if k == 0 else ln[a:b].lstrip(" ")
                         for k, (a, b) in enumerate(claude_wrap(ln, cols - 6))]
            assert rows == want, (cols, text, rows, want)
            ed = f.run_keys(text)
            ed.cur = cur
            fr = f.render(ed, cols, 40, word_wrap=True)
            m = claude_input_map(fr.lines, (), (fr.cursor[1], fr.cursor[0]))
            drop = ambiguous_hidden(text, cols - 6)
            seen_hidden += sum(1 for a, _b in claude_wrap(text, cols - 6)[1:] if a < len(text)
                               and text[a] == " ") if "\n" not in text else 0
            seen_drop += bool(drop)
            if drop:
                # 못 가르는 꼴 — 글자(공백 말고)는 그대로여야 한다. 공백 수만 다를 수 있다.
                assert m.text.replace(" ", "").replace("\n", "") == text.replace(" ", "").replace("\n", ""), \
                    (cols, text, m.text)
            elif "\n" in text:
                # 폭 가까이 긴 줄(또는 안 들어가는 긴 낱말) 앞의 진짜 줄바꿈은 화면이 접힘과 같다 — 다른 곳은
                # 접힌 자리뿐이어야 한다(`fold_align`). 그 자리는 복사 탐침·검증이 따로 다룬다.
                assert fold_align(m, text)[0] == text, (cols, text, m.text)
            else:
                assert m.text == text, (cols, text, m.text)
                # 숨은 공백 위 커서는 아랫행 첫 묶음 앞과 같은 칸이다 — 화면으로 못 가른다(`same_spot`).
                assert same_spot(m, m.cursor, cur), (cols, text, m.cursor, cur)
    # 표본이 숨은 공백을 실제로 지났나(공허 통과 막이) — 그리고 못 가르는 꼴은 소수여야 한다(이 표본은 긴 낱말
    # 50·90 칸이 잦아 실제 글보다 훨씬 자주 만난다).
    assert seen_hidden >= 10 and seen_drop * 3 < seen_hidden, (seen_hidden, seen_drop)
    fr = f.render(f.run_keys("short\x1b\rnext line"), 80, 20, word_wrap=True)
    assert claude_input_map(fr.lines).text == "short\nnext line"
    assert f.faults_from(f.parse_args(["--word-wrap"])).word_wrap
    assert not f.faults_from(f.parse_args([])).word_wrap or os.environ.get(
        f.ENV_PREFIX + "WORD_WRAP", "") not in ("", "0")
    assert not f.Faults(word_wrap=True).active()       # 고장이 아니라 충실도 손잡이


def _t4():
    from qa.scenarios import t4_fake_claude
    return t4_fake_claude


def _apply_today(scraped, composed):
    """정본 `open_compose` 의 적용(`clientcmd.py` done): 긁은 길이만큼 DEL → bracketed paste."""
    f = _fake()
    return "\x7f" * len(scraped) + f.PASTE_START + composed + f.PASTE_END


def _apply_ctrl_e(scraped, composed):
    """pytmux-854 첫 고침(p4 88769)의 차례 — `Ctrl+E` 한 번으로 «끝» 에 간 뒤 지운다. 실측으로
    `Ctrl+E` 는 현재 줄 끝뿐이라 **위쪽 줄 커서**에서 아래 줄이 남는다(`upper-line` 만 문다)."""
    f = _fake()
    n = scraped.count("\n") + 1
    return ("\x05" + "\x15" * (2 * n + 1) + "\x7f" * len(scraped)
            + f.PASTE_START + composed + f.PASTE_END)


def _apply_at_end(scraped, composed):
    """커서 위치에 무관해야 하는 적용 — 실측 키 뜻으로 버퍼 끝까지 간 뒤(`End` 를 줄 수만큼 ·
    줄 끝에서 한 번 더 누르면 아랫줄 끝) `Ctrl+U` 를 2N−1 번. 제품 코드(`promptreplace`)를
    쓰지 않는다 — 메타 QA 가 재는 것은 오라클이지 제품이 아니다."""
    f = _fake()
    n = scraped.count("\n") + 1
    return "\x1b[F" * n + "\x15" * (2 * n - 1) + f.PASTE_START + composed + f.PASTE_END


def _snap(ed, cols=60, rows=20):
    f = _fake()
    frame = f.render(ed, cols, rows)
    frame.seq = ed.seq
    return f.snapshot(ed, frame, (cols, rows))


def _simulated_report(apply=_apply_today, faults=None, claude_seen=True, mangle=None):
    """T4 운전수가 내는 리포트를 **대역의 오프라인 모형**으로 짓는다(실 데몬 없음).

    `mangle(name, rec)` 이 뮤테이션 손잡이다 — 긁은 글·화면·커서를 비튼다."""
    f, t4 = _fake(), _t4()
    cases = []
    ed = f.Editor(faults=faults or f.Faults())
    for case in t4.CASES:
        rec = {"name": case.name, "typed": case.typed, "moves": list(case.moves),
               "composed": case.composed}
        m = f.run_keys(case.typed)
        rec["model_typed"] = {"buffer": m.text, "cursor": m.cur}
        f.run_keys(case.typed, editor=ed)
        rec["truth_typed"] = _snap(ed)
        moves = "".join(t4.MOVE_BYTES[k] for k in case.moves)
        m = f.run_keys(case.typed + moves)
        rec["model_moved"] = {"buffer": m.text, "cursor": m.cur}
        f.run_keys(moves, editor=ed)
        truth = rec["truth_moved"] = _snap(ed)
        rec["claude_seen"] = claude_seen
        rec["scraped"] = truth["buffer"]
        rec["tracked"] = truth["buffer"]
        rec["client_cursor"] = truth["cursor_cell"][::-1]
        rec["screen_before"] = list(truth["frame"])
        rec["seed"] = rec["scraped"]
        f.run_keys(apply(rec["scraped"], case.composed), editor=ed)
        rec["truth_after"] = _snap(ed)
        f.run_keys("\r", editor=ed)
        rec["truth_submitted"] = _snap(ed)
        if mangle:
            mangle(case.name, rec)
        cases.append(rec)
    return {"ok": True, "ready": True, "claude_seen": claude_seen, "cases": cases}


def _judge_t4(report):
    ctx = _RecCtx(scenario=_t4().NAME)
    if _t4().judge_launch(ctx, report):
        _t4().judge(ctx, report)
    return ctx


def test_t4_is_quiet_when_the_apply_does_not_care_where_the_cursor_is():
    """⛔ 위양성이 최대의 적이다 — 커서 위치에 무관한 적용이면 두 사례 다 조용해야 한다."""
    ctx = _judge_t4(_simulated_report(_apply_at_end))
    assert ctx.findings == [] and ctx.skips == [], (ctx.findings, ctx.skips)


def test_t4_compose_oracle_bites_on_the_854_shape():
    """★ 받아들임 기준 — 정본의 지금 적용(백스페이스 N 번)은 **커서가 가운데일 때만** 틀린다.

    대조군(`at-end`)이 조용하고 실험군(`mid-line`)만 물어야 한다 — 둘 다 물면 오라클이
    적용과 무관한 것을 재는 것이고, 둘 다 조용하면 공허하다."""
    ctx = _judge_t4(_simulated_report(_apply_today))
    got = [(o, s, k) for o, s, k, _a in ctx.findings]
    assert got == [("compose/replace_exact", "S2", "mid-line"),
                   ("compose/replace_exact", "S2", "upper-line")], ctx.findings
    actual = ctx.findings[0][3]
    assert "pytmux-854" in actual and "' 세계'" in actual, actual


def test_t4_compose_oracle_bites_on_the_ctrl_e_recipe_only_above_the_last_line():
    """★ 실측이 드러낸 두 번째 모양(pytmux-854 2차): `Ctrl+E` 한 번으로 «끝» 에 가는 차례는
    한 줄 사례 둘은 맞추고 **두 줄 입력의 첫 줄 커서**만 틀린다 — 그 하나만 물어야 한다."""
    ctx = _judge_t4(_simulated_report(_apply_ctrl_e))
    got = [(o, k) for o, _s, k, _a in ctx.findings]
    assert got == [("compose/replace_exact", "upper-line")], ctx.findings
    assert "second 줄" in ctx.findings[0][3], ctx.findings[0][3]


def test_t4_compose_oracle_reads_the_fakes_truth_not_the_apply():
    """⛔ 판정이 **대역의 진짜 버퍼**에 걸려 있다 — 대역의 Ctrl+U 가 부러지면 커서에 무관한
    적용도 붉어야 한다(오라클이 적용 바이트를 보고 «맞았겠지» 하지 않는다는 증거)."""
    f = _fake()
    ctx = _judge_t4(_simulated_report(_apply_at_end, faults=f.Faults(ignore=("ctrl-u",))))
    keys = sorted(k for o, _s, k, _a in ctx.findings if o == "compose/replace_exact")
    assert keys == ["at-end", "mid-line", "upper-line"], ctx.findings


def test_t4_scrape_and_screen_oracles_bite():
    def mangle(name, rec):
        if name == "at-end":
            rec["scraped"] = rec["scraped"][:-1]                     # 한 글자 덜 긁었다
            rec["screen_before"] = [r[:-1] for r in rec["screen_before"]]  # 오른쪽 끝 칸 유실
            rec["client_cursor"] = [0, 0]

    ctx = _judge_t4(_simulated_report(_apply_at_end, mangle=mangle))
    got = sorted((o, k) for o, _s, k, _a in ctx.findings)
    assert got == [("fake/hardware_cursor", "at-end"), ("fake/scrape_matches_truth", "at-end"),
                   ("fake/screen_matches_frame", "at-end")], ctx.findings


def test_t4_keys_oracle_bites_when_the_path_eats_a_key():
    """길이 키 하나를 먹으면(대역에 drop 고장을 걸어 흉내) 모형과 진짜가 갈려야 한다."""
    f = _fake()
    ctx = _judge_t4(_simulated_report(_apply_at_end, faults=f.Faults(drop_every=5)))
    assert any(o == "fake/keys_reach_child" for o, _s, _k, _a in ctx.findings), ctx.findings


def test_t4_reports_the_scrape_as_unverified_when_the_pane_is_not_claude():
    ctx = _judge_t4(_simulated_report(_apply_at_end, claude_seen=False))
    assert ctx.findings == [] and [n for n, _r in ctx.skips] == ["scrape-vs-truth"], \
        (ctx.findings, ctx.skips)


class _FakeDriver:
    """`drive_fake_claude` 만 있는 가짜 세션 — T4 의 `run` 배선을 실 데몬 없이 잰다."""

    def __init__(self, report):
        self.report = report
        self.calls = []

    def drive_fake_claude(self, state, out, timeout=None):
        self.calls.append((os.path.basename(state), os.path.basename(out)))
        return self.report

    def stop(self):
        self.calls.append("stop")


def _run_t4(report):
    with tempfile.TemporaryDirectory() as d:
        ctx = _GuiCtx(_FakeDriver(report), d)
        ctx.scenario = _t4().NAME
        ctx.home = d
        _t4().run(ctx)
        return ctx


def test_t4_run_wires_every_step_and_the_compose_oracle():
    """호출부까지 단언한다(루트 CLAUDE.md «표시 기능은 호출부까지») — 판정 함수가 물어도
    `run` 이 그것을 안 부르면 실 런은 조용하다."""
    ctx = _run_t4(_simulated_report(_apply_today))
    assert ctx.session.calls[0] == ("fake-claude.state.json", "fake-claude.pilot.json")
    assert ctx.session.calls[-1] == "stop"
    assert [(o, k) for o, _s, k, _a in ctx.findings] == [("compose/replace_exact", "mid-line"),
                                                         ("compose/replace_exact", "upper-line")]


def test_t4_launch_failure_is_a_defect_and_the_rest_is_unverified():
    ctx = _run_t4({"ok": False, "ready": False, "error": "준비 신호 없음"})
    assert [(o, s) for o, s, _k, _a in ctx.findings] == [("fake/launch", "S2")]
    assert [n for n, _r in ctx.skips] == list(_t4().STEPS[1:-1]), ctx.skips


def test_t4_pilot_launches_the_fake_with_its_state_file():
    from qa import fake_claude_pilot as pilot
    cmd = pilot.fake_command(os.path.join(tempfile.gettempdir(), "s.json"))
    assert "fake_claude.py" in cmd and "--state" in cmd and "s.json" in cmd, cmd
    t4 = _t4()
    for case in t4.CASES:
        assert all(m in t4.MOVE_BYTES for m in case.moves), case
    names = [c.name for c in t4.CASES]
    assert "at-end" in names and "mid-line" in names, "대조군과 실험군이 둘 다 있어야 한다"
    assert "upper-line" in names, "두 줄 입력의 첫 줄 커서(실측 §2.1 의 모양)가 있어야 한다"
    assert pilot._key_names("a\nb ") == ["a", "shift+enter", "b", "space"]


# ── T4 직접 편집(pytmux-855) ──────────────────────────────────────────────────
def _t4e():
    from qa.scenarios import t4_fake_claude_edit
    return t4_fake_claude_edit


def test_fake_claude_backspace_fault_knob():
    """`--bs-fault` — few 는 K 번째 Backspace 를 삼키고 many 는 두 글자를 지운다(복구 길의 재료)."""
    f = _fake()
    ed = f.run_keys("hello world" + "\x7f" * 5, f.Faults(bs_fault=("many", 5)))
    assert (ed.text, ed.bs_faulted) == ("hello", 1), ed.text
    ed = f.run_keys("hello world" + "\x7f" * 5, f.Faults(bs_fault=("few", 2)))
    assert (ed.text, ed.bs_faulted) == ("hello w", 1), ed.text
    assert f.parse_bs_fault("many:5") == ("many", 5) and f.parse_bs_fault("") == ()
    for bad in ("lots:1", "few:0", "few"):
        try:
            f.parse_bs_fault(bad)
        except ValueError:
            continue
        raise AssertionError(f"모양이 틀린 결함 {bad!r} 를 조용히 받았다")


def test_fake_claude_burst_and_empty_hint_knobs():
    """pytmux-861 — 실 Claude 매트릭스의 꼴 둘. `--burst-limit`: 지우기 키가 든 덩어리가 문턱을 넘으면 Ctrl+U 를
    흘리고 앞 3글자를 못 지운다(비우기+붙여넣기 66B → `fixfix …`) · 같은 바이트를 단계로 나눠 보내면 깨끗하다.
    `--empty-hint`: 빈 칸에 `Try "…"` 를 그리고 커서는 0 자리다."""
    from pytmuxlib import promptreplace as pr
    f = _fake()
    old, new = "fix teh bug in parser", "fix the bug in parser"
    paste = f.PASTE_START + new + f.PASTE_END
    at_once = pr.clear_bytes(old).decode() + paste
    assert len(at_once.encode()) == 66
    ed = f.run_keys(old, f.Faults())
    ed = f.run_keys(at_once, editor=ed)
    assert ed.text == new, "끈 고장은 종전 그대로여야 한다"
    faults = f.Faults(burst_limit=64)
    ed = f.run_keys(at_once, editor=f.run_keys(old, faults))
    assert ed.text == "fix" + new and ed.burst_dropped, ed.text
    ed = f.run_keys(old, faults)
    for stage in pr.clear_stages(old) + [paste.encode()]:
        ed = f.run_keys(stage, editor=ed)
    assert ed.text == new and not ed.burst_dropped, ed.text
    hint = f.Editor(faults=f.Faults(empty_hint=True))
    fr = f.render(hint, 40, 10)
    row = fr.lines[fr.box_top + 1]
    assert f.EMPTY_HINT[:10] in row and fr.cursor == (fr.box_top + 1, 4), (row, fr.cursor)
    hint.handle(("text", "x"))
    assert f.EMPTY_HINT[:10] not in f.render(hint, 40, 10).lines[fr.box_top + 1]


def _edit_report(mangle=None):
    """판정이 받는 리포트 — 사례마다 «잘 된» 기록. `mangle(case, rec)` 이 결함을 심는다."""
    recs = []
    for c in _t4e().CASES:
        branch = ["bulk"] + ([c.branch] if c.branch != "bulk" else [])
        rec = {"name": c.name, "ready": True,
               "reply": {"result": "ok", "branch": branch} if c.select else None,
               "backspace_chars": ["\x7f"] * c.keys.count("backspace"),
               "truth_after": {"buffer": c.expected, "cursor": len(c.expected),
                               "bs_faulted": 1 if c.fault else 0, "bs_seen": 5, "log": []}}
        if mangle:
            mangle(c, rec)
        recs.append(rec)
    return {"ok": True, "edit_select": "on", "cases": recs}


def _judge_t4e(report):
    ctx = _RecCtx(scenario=_t4e().NAME)
    if _t4e().judge_launch(ctx, report):
        _t4e().judge(ctx, report)
    return ctx


def test_t4_edit_is_quiet_when_every_case_lands():
    ctx = _judge_t4e(_edit_report())
    assert ctx.findings == [] and ctx.skips == [], (ctx.findings, ctx.skips)


def test_t4_edit_closed_loop_oracle_bites_on_one_char_too_many():
    """«검증 호출을 빼면» 의 모양 — 마지막 Backspace 가 두 글자를 지웠는데 아무도 되넣지 않았다."""
    def mangle(c, rec):
        if c.name == "delete-many":
            rec["truth_after"]["buffer"] = "hello"
            rec["reply"]["branch"] = ["bulk"]
    ctx = _judge_t4e(_edit_report(mangle))
    assert [(o, k) for o, _s, k, _a in ctx.findings] == [("pedit/closed_loop", "delete-many")], \
        ctx.findings


def test_t4_edit_branch_oracle_bites_when_recovery_was_not_walked():
    def mangle(c, rec):
        if c.name == "delete-few":
            rec["reply"]["branch"] = ["bulk"]
    ctx = _judge_t4e(_edit_report(mangle))
    assert [(o, k) for o, _s, k, _a in ctx.findings] == [("pedit/recovery_branch", "delete-few")]


def test_t4_edit_pilot_pins_edit_select_on():
    """pytmux-952~956 — 운전 클라는 `claude-edit-select` 를 기본값에 맡기지 않는다. 기본값이 `copy` 였던
    89299~89358 동안 편집 키가 자식에 그대로 가 다섯 사례가 거짓 `pedit/closed_loop` 결함으로 섰다."""
    from qa import fake_claude_pilot as pilot
    from pytmuxlib.claude import promptsel
    assert pilot.EDIT_CONFIG.get("claude_edit_select") == "on", pilot.EDIT_CONFIG
    assert promptsel.select_value(pilot.EDIT_CONFIG["claude_edit_select"]) == "on"


def test_t4_edit_select_off_is_a_pilot_defect_not_a_pedit_one():
    """편집 연산이 꺼진 리포트(실측 qa-20261213-040043 의 꼴) — pedit 오라클은 조용하고 `fake/pilot` 하나 +
    사례 다섯은 미검증이다. 버퍼가 어긋난 채로 와도 pedit 결함으로 세지 않는다."""
    def mangle(c, rec):
        rec["truth_after"]["buffer"] = "world"
        rec["reply"] = None
    for applied in ("copy", "off", None):
        report = _edit_report(mangle)
        report["edit_select"] = applied
        if applied is None:
            del report["edit_select"]
        ctx = _judge_t4e(report)
        assert [(o, k) for o, _s, k, _a in ctx.findings] == [("fake/pilot", "edit-select-off")], \
            (applied, ctx.findings)
        assert [n for n, _r in ctx.skips] == ["edit-" + c.name for c in _t4e().CASES], ctx.skips


def test_t4_edit_a_fault_that_did_not_fire_is_unverified_not_green():
    def mangle(c, rec):
        if c.name == "replace-many":
            rec["truth_after"]["bs_faulted"] = 0
    ctx = _judge_t4e(_edit_report(mangle))
    assert ctx.findings == [] and [n for n, _r in ctx.skips] == ["edit-replace-many"], ctx.skips


def test_t4_edit_run_wires_the_edit_mode_and_every_step():
    calls = []

    class Drv(_FakeDriver):
        def drive_fake_claude(self, state, out, timeout=None, mode="compose"):
            calls.append((os.path.basename(state), mode))
            return self.report

    with tempfile.TemporaryDirectory() as d:
        ctx = _GuiCtx(Drv(_edit_report(lambda c, r: r["truth_after"].update(buffer="x"))), d)
        ctx.scenario = _t4e().NAME
        ctx.home = d
        _t4e().run(ctx)
    assert calls == [("fake-claude-edit", "edit")], calls
    assert len(ctx.findings) == len(_t4e().CASES), ctx.findings
    names = [c.name for c in _t4e().CASES]
    assert {"delete", "delete-few", "delete-many", "replace", "replace-many"} <= set(names)
    assert {c.fault.split(":")[0] for c in _t4e().CASES if c.fault} == {"few", "many"}


# ── T4 직접 편집 — 운전수의 Backspace 는 사람 단말의 바이트다(pytmux-952~956 뒤 QA 의문) ──────────
def test_t4_edit_pilot_backspace_is_the_human_byte_not_pilot_ctrl_h():
    """사람의 Backspace = DEL(0x7f) → Textual 해독기 `Key("backspace", "\x7f")` → 정본이 DEL 을 보낸다.
    정본 Pilot 의 `press("backspace")` = `Key("backspace", "\x08")` → 정본은 그것을 Ctrl+H 로 읽는다(0x08 ·
    Claude 패널에서는 Alt+Backspace 번역). 운전수가 앞의 것을 싣는지 — 뒤의 것이면 QA 가 사람과 다른 길을 잰다."""
    from textual import events
    from qa import fake_claude_pilot as pilot
    from pytmuxlib.clientutil import key_to_bytes
    from pytmuxlib.claude.editkeys import chord_of
    evs = pilot.human_key_events("backspace")
    assert [(e.key, e.character) for e in evs] == [("backspace", "\x7f")], evs
    assert key_to_bytes(evs[0]) == b"\x7f" and chord_of(evs[0].key, evs[0].character) == "backspace"
    assert pilot.HUMAN_KEY_BYTES["backspace"] == _t4e().HUMAN_BACKSPACE
    # 대조군 — 정본 Pilot 이 싣는 이벤트(이 차이가 사각지대였다는 근거).
    pilot_ev = events.Key("backspace", "\x08")
    assert key_to_bytes(pilot_ev) == b"\x08" and chord_of("backspace", "\x08") == "ctrl+h"
    assert pilot.human_key_events("a") == [], "표에 없는 키는 정본 Pilot 그대로 친다"


def test_t4_edit_press_human_routes_backspace_through_the_driver():
    """`press_human` — Backspace 는 해독기가 낸 이벤트를 드라이버로 넣고(글자 기록), 나머지는 `pilot.press`."""
    from qa import fake_claude_pilot as pilot

    sent, pressed = [], []

    class Drv:
        def send_message(self, ev):
            sent.append((ev.key, ev.character))

    class App:
        _driver = Drv()

    class Pil:
        async def press(self, *keys):
            pressed.extend(keys)

        async def pause(self, delay=None):
            pass

    p = pilot.Pilot(App(), Pil(), "state")
    coro = p.press_human("a", "backspace", "space")
    try:                                    # 러너가 이미 이벤트 루프 안이다 — 가짜는 안 멈추니 손으로 한 바퀴 돌린다
        coro.send(None)
        raise AssertionError("press_human 이 가짜 위에서 멈췄다")
    except StopIteration:
        pass
    assert sent == [("backspace", "\x7f")] and pressed == ["a", "space"], (sent, pressed)
    assert p.backspace_chars == ["\x7f"]


def test_t4_edit_plain_backspace_case_measures_one_char():
    """선택 없는 Backspace 대조군 — 사람의 DEL 은 한 글자를 지운다. 버퍼가 앞 낱말까지 날아갔으면 평소 키 길의
    결함(`fake/keys_reach_child`)이고 pedit 오라클은 조용하다."""
    plain = [c for c in _t4e().CASES if not c.select and "backspace" in c.keys]
    assert len(plain) == 1 and plain[0].expected == plain[0].typed[:-1], plain
    assert plain[0].oracle == "fake/keys_reach_child"

    def mangle(c, rec):
        if c is plain[0]:
            rec["truth_after"]["buffer"] = "hello "
    ctx = _judge_t4e(_edit_report(mangle))
    assert [(o, k) for o, _s, k, _a in ctx.findings] == [("fake/keys_reach_child", plain[0].name)], \
        ctx.findings


def test_t4_edit_non_human_backspace_is_a_pilot_defect():
    """운전수가 정본 Pilot 의 Backspace(글자 0x08)를 쳤거나 `press_human` 을 안 거쳤으면(기록 없음) — `fake/pilot`
    하나 + 선택 없는 사례는 미검증. 그때 그 사례의 버퍼 어긋남(`hello `)을 평소 키 길 결함으로 세지 않는다."""
    for chars in (["\x08"], []):
        def mangle(c, rec, chars=chars):
            if "backspace" in c.keys:
                rec["backspace_chars"] = list(chars)
            if not c.select:
                rec["truth_after"]["buffer"] = "hello "
        ctx = _judge_t4e(_edit_report(mangle))
        assert [(o, k) for o, _s, k, _a in ctx.findings] == [("fake/pilot", "backspace-not-human")], \
            (chars, ctx.findings)
        assert [n for n, _r in ctx.skips] == ["edit-plain-backspace"], ctx.skips
