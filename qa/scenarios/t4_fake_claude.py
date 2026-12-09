"""T4 가짜 Claude 입력기 — 작성창 «통째 대체» 가 자식의 **진짜 버퍼**를 맞추나(pytmux-856).

실 Claude 패널은 자동 검증 밖이다. 그래서 Claude 입력칸을 흉내 내면서 **자기 진짜 버퍼를
털어놓는** 대역(`qa/fake_claude.py`)을 격리 슬롯의 실 PTY(Windows 는 ConPTY)에 띄우고,
정본 클라로 사람이 치는 그대로 친다(`qa/fake_claude_pilot.py`). 판정 재료는 화면이 아니라
**가짜가 쓴 state JSON** 이다 — 화면 긁기는 판정 대상이지 판정 재료가 아니다.

| 스텝 | 무엇을 | 오라클 |
| --- | --- | --- |
| `launch` | 새 탭에 가짜가 뜨고 준비 신호를 내나 | `fake/launch` · `fake/pilot` |
| `keys-reach-child` | 클라가 친 키가 **그대로** 자식에 닿나(오프라인 모형과 대조) | `fake/keys_reach_child` |
| `scrape-vs-truth` | 클라가 화면에서 긁은 글·커서가 진짜와 같나 | `fake/scrape_matches_truth` · `fake/hardware_cursor` |
| `compose-<사례>` | esc → Insert → 글 갈기 → Ctrl+S 뒤 진짜 버퍼 == 작성한 글 | `compose/replace_exact` |
| `submit` | Enter 가 닿아 그 글이 제출되나 | `fake/submit` |
| `kill-server` | 슬롯에 남는 것이 없나 | `lifecycle/clean_exit` |

★ **사례는 셋이다 — 대조군 하나와 실험군 둘.** `at-end`(커서가 글 끝)는 지금 코드가 맞춰야
하는 자리이고, `mid-line`(커서를 글 가운데로 옮긴 뒤)은 pytmux-854 가 «커서가 끝이라고
가정한다» 고 적어 둔 자리다. `upper-line`(두 줄 입력에서 커서를 **첫 줄** 가운데로 옮긴 뒤)은
실측(`pytmux/claude-prompt-edit-keys-measurement-2026-12-09` §2.1)이 드러낸 두 번째 모양이다 —
`Ctrl+E` 는 **현재 줄 끝**뿐이라 그것으로 «끝으로» 간 적용은 아래 줄을 남긴다. 대조군이
초록이고 실험군만 붉으면 그 결함의 모양 그대로다.
⛔ **실험군을 약하게 하지 않는다** — 854 가 고쳐지면 저절로 초록이 된다.

⚠ 미검증: 실 Claude Code 와의 충실도(상자 모양·키 동작은 버전마다 다르다 —
`qa/fake_claude.py` 머리말).
"""
from __future__ import annotations

import os
from dataclasses import dataclass

NAME = "T4-fake-claude-compose"
TIER = "T4"
TITLE = "가짜 Claude 입력기 — 작성창 통째 대체가 진짜 버퍼를 맞추나(실 PTY)"


@dataclass(frozen=True)
class Case:
    name: str
    typed: str
    moves: tuple
    composed: str
    #: 제목에 붙는 «어떤 순간» — 런마다 안 흔들리는 말만 쓴다.
    when: str


#: Textual 키 이름 → 패널이 받는 바이트(오프라인 모형용). 클라가 실제로 보내는 바이트와
#: 다르면 `keys-reach-child` 가 문다 — 그것이 이 표가 틀렸는지 길이 바꿨는지를 가른다.
MOVE_BYTES = {"left": "\x1b[D", "right": "\x1b[C", "up": "\x1b[A"}

CASES = (
    Case("at-end", "hello 세계", (), "REPLACED 텍스트",
         "커서가 글 끝에 있을 때"),
    Case("mid-line", "hello 세계", ("left", "left", "left"), "REPLACED 텍스트",
         "커서를 글 가운데로 옮긴 뒤"),
    # 줄바꿈은 정본이 Shift+Enter 로 보내는 LF(운전수 `_key_names`). ↑ 한 번 + ← 두 번 —
    # 방향키 묶음은 실 Claude 가 휠로 의심하므로(실측 §4) 짧게 둔다.
    Case("upper-line", "first line\nsecond 줄", ("up", "left", "left"), "REPLACED 텍스트",
         "두 줄 입력에서 커서를 첫 줄 가운데로 옮긴 뒤"),
)

STEPS = ("launch", "keys-reach-child", "scrape-vs-truth",
         *("compose-" + c.name for c in CASES), "submit", "kill-server")

#: 운전수 한 바퀴의 상한(초). 실측은 결과 절에 — 사례 하나 약 6초(정착 1초씩 여러 번).
PILOT_TIMEOUT = float(os.environ.get("PYTMUX_QA_PILOT_TIMEOUT") or 240.0)


def run(ctx) -> None:
    s = ctx.session
    state = os.path.join(ctx.slot.home, "fake-claude.state.json")
    out = os.path.join(ctx.slot.home, "fake-claude.pilot.json")
    with ctx.step("launch") as st:
        report = s.drive_fake_claude(state, out, timeout=PILOT_TIMEOUT)
        ready = judge_launch(ctx, report)
    if not ready:
        for name in STEPS[1:-1]:
            with ctx.step(name) as st:
                st.skip("가짜 입력기가 안 떴다 — launch 결함을 먼저 본다")
    else:
        judge(ctx, report)
    with ctx.step("kill-server"):
        s.stop()
        left = ctx.slot.residue()
        if left:
            ctx.fail(oracle="lifecycle/clean_exit", key="residue", severity="S3",
                     title="kill-server 뒤에도 슬롯에 살아 있는 것이 남는다",
                     expected="슬롯에 응답하는 서버도, 살아 있는 pty-host 도 없다",
                     actual="; ".join(left))


# ── 판정(메타 QA 가 실 데몬 없이 그대로 부른다) ───────────────────────────────

def judge_launch(ctx, report: dict) -> bool:
    if not report.get("ready"):
        ctx.fail(oracle="fake/launch", key="not-ready", severity="S2",
                 title="격리 슬롯의 새 탭에서 가짜 Claude 입력기가 안 뜬다",
                 expected="new_window(cmd=…) 로 띄운 가짜가 state.ready 를 낸다",
                 actual=_why(report))
        return False
    if not report.get("ok"):
        # 떴는데 운전 도중에 멈췄다 — 그때까지의 사례는 그대로 판정한다.
        ctx.fail(oracle="fake/pilot", key="crashed", severity="S2",
                 title="가짜 Claude 입력기 운전이 도중에 멈춘다",
                 expected="사례를 끝까지 치고 리포트를 낸다", actual=_why(report))
    return True


def judge(ctx, report: dict) -> None:
    cases = {c.get("name"): c for c in report.get("cases") or ()}

    with ctx.step("keys-reach-child") as st:
        if not cases:
            st.skip("친 사례가 없다 — 운전이 첫 사례 전에 멈췄다")
        for rec in cases.values():
            _judge_keys(ctx, rec)

    with ctx.step("scrape-vs-truth") as st:
        if not report.get("claude_seen"):
            # ⛔ 통과가 아니다 — 서버가 가짜를 Claude 로 못 알아보면 클라는 화면을 안 긁고
            #    키 추적치로 떨어진다. 그 길에서는 이 오라클이 잴 것이 없다.
            st.skip("서버가 가짜 패널을 Claude 로 알아보지 않았다(footer 앵커) — "
                    "화면 긁기는 미검증")
        else:
            for rec in cases.values():
                _judge_scrape(ctx, rec)

    for case in CASES:
        with ctx.step("compose-" + case.name) as st:
            rec = cases.get(case.name)
            if rec is None or "truth_after" not in rec:
                st.skip("그 사례를 끝까지 못 쳤다 — " + ((rec or {}).get("error")
                                                       or "리포트에 없다"))
                continue
            judge_compose(ctx, case, rec)

    with ctx.step("submit") as st:
        done = [r for r in cases.values() if "truth_submitted" in r]
        if not done:
            st.skip("제출까지 간 사례가 없다")
        for rec in done:
            _judge_submit(ctx, rec)


def judge_compose(ctx, case: Case, rec: dict) -> None:
    """★ 이 시나리오의 본론 — 작성창 적용 뒤 **가짜의 진짜 버퍼**가 작성한 글인가."""
    after = rec.get("truth_after") or {}
    got = after.get("expanded", after.get("buffer"))
    if got == case.composed:
        return
    moved = rec.get("truth_moved") or {}
    buf, cur = moved.get("buffer") or "", moved.get("cursor")
    hint = ""
    if isinstance(cur, int) and cur != len(buf):
        hint = (f"\n⚠ 적용 직전 커서가 글 끝이 아니었다({cur}/{len(buf)}) — "
                f"pytmux-854 «통째 대체가 커서를 끝이라고 가정한다» 와 같은 모양이다: "
                f"백스페이스 {len(rec.get('scraped') or buf)}번이 커서 **앞**만 지우고 "
                f"뒤 {len(buf) - cur}글자({buf[cur:]!r})가 남는다")
    ctx.fail(oracle="compose/replace_exact", key=case.name, severity="S2",
             title=f"작성창 적용(esc Ins → Ctrl+S)이 {case.when} 자식의 입력을 "
                   f"작성한 글로 못 바꾼다",
             expected=f"자식의 진짜 버퍼 = {case.composed!r}",
             actual=(f"자식의 진짜 버퍼 = {got!r} (커서 {after.get('cursor')})\n"
                     f"적용 전 진짜 버퍼 = {buf!r} (커서 {cur}) · "
                     f"작성창 시드 = {rec.get('seed')!r} · 클라가 긁은 글 = "
                     f"{rec.get('scraped')!r} · 클라 추적치 = {rec.get('tracked')!r}\n"
                     f"가짜가 받은 키(끝 20) = {(after.get('log') or [])[-20:]}"
                     f"{hint}"))


def _judge_keys(ctx, rec: dict) -> None:
    for phase in ("typed", "moved"):
        model = rec.get("model_" + phase) or {}
        truth = rec.get("truth_" + phase) or {}
        got = {"buffer": truth.get("buffer"), "cursor": truth.get("cursor")}
        if model and got != model:
            ctx.fail(oracle="fake/keys_reach_child", key=f"{rec.get('name')}-{phase}",
                     severity="S2",
                     title="정본 클라로 친 키가 자식 입력기에 그대로 닿지 않는다",
                     expected=f"오프라인 모형과 같은 버퍼·커서 {model}",
                     actual=f"자식의 진짜 버퍼·커서 {got} · 받은 키(끝 20) = "
                            f"{(truth.get('log') or [])[-20:]}")


def _judge_scrape(ctx, rec: dict) -> None:
    truth = rec.get("truth_moved") or {}
    if rec.get("scraped") != truth.get("buffer"):
        ctx.fail(oracle="fake/scrape_matches_truth", key=rec.get("name"), severity="S3",
                 title="클라가 화면 입력칸에서 긁은 글이 자식의 진짜 버퍼와 다르다",
                 expected=f"긁은 글 = 진짜 버퍼 {truth.get('buffer')!r}",
                 actual=f"긁은 글 = {rec.get('scraped')!r}\n화면:\n"
                        + "\n".join(rec.get("screen_before") or ()))
    frame = [r.rstrip() for r in truth.get("frame") or ()]
    seen = [r.rstrip() for r in rec.get("screen_before") or ()]
    if frame and seen[:len(frame)] != frame:
        diff = [f"  {i}: 자식 {a!r}\n     클라 {b!r}"
                for i, (a, b) in enumerate(zip(frame, seen + [""] * len(frame))) if a != b]
        ctx.fail(oracle="fake/screen_matches_frame", key=rec.get("name"), severity="S3",
                 title="클라가 받은 패널 화면이 자식 입력기가 그린 판과 다르다",
                 expected="자식이 그린 행 그대로(오른쪽 공백만 무시)",
                 actual="다른 행:\n" + "\n".join(diff[:8]))
    cell = truth.get("cursor_cell")
    want = [cell[1], cell[0]] if cell else None
    if want is not None and rec.get("client_cursor") != want:
        ctx.fail(oracle="fake/hardware_cursor", key=rec.get("name"), severity="S3",
                 title="클라가 받은 패널 커서가 자식이 둔 하드웨어 커서 칸과 다르다",
                 expected=f"패널 커서 [x, y] = {want}",
                 actual=f"패널 커서 = {rec.get('client_cursor')}")


def _judge_submit(ctx, rec: dict) -> None:
    after = rec.get("truth_after") or {}
    sub = (rec.get("truth_submitted") or {}).get("submitted") or []
    want = after.get("expanded", after.get("buffer"))
    if not sub or sub[-1] != want:
        ctx.fail(oracle="fake/submit", key=rec.get("name"), severity="S3",
                 title="Enter 가 자식 입력기에 닿아 지금 버퍼를 제출하지 않는다",
                 expected=f"마지막 제출 = {want!r}",
                 actual=f"제출 목록(끝 3) = {sub[-3:]!r}")


def _why(report: dict) -> str:
    parts = [str(report.get("error") or "(사유 없음)")]
    for k in ("fake_command", "rc", "timed_out"):
        if k in report:
            parts.append(f"{k} = {report[k]}")
    if report.get("truth"):
        parts.append(f"state = {report['truth']}")
    if report.get("screen"):
        parts.append("화면:\n" + "\n".join(report["screen"]))
    for k in ("traceback", "stderr"):
        if report.get(k):
            parts.append(f"{k}:\n{str(report[k])[-1500:]}")
    return "\n".join(parts)
