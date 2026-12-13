"""T4 가짜 Claude 입력기 — 프롬프트 **직접 편집**(선택 지우기·대체)이 폐루프로 진짜 버퍼를 맞추나(pytmux-855).

T4-fake-claude-compose 와 같은 대역(`qa/fake_claude.py`)·같은 운전수(`qa/fake_claude_pilot.py --mode edit`)를
쓴다. 사례마다 **새 탭에 새 가짜**를 띄운다 — 결함 주입(`--bs-fault`)이 사례마다 다르고, Backspace 셈이
앞 사례에 안 섞이게. 운전은 사람이 치는 그대로다: 글을 치고 → `Shift+←` × n 으로 고르고 → `Backspace`
(지우기) 또는 글자(대체)를 친다. 판정 재료는 화면이 아니라 **가짜가 털어놓은 진짜 버퍼**와 서버가 요청
클라에 보낸 회신(`prompt_edit` — 어느 복구 분기를 지났나)이다.

| 스텝 | 무엇을 | 오라클 |
| --- | --- | --- |
| `launch` | 사례마다 새 탭에 가짜가 뜨고 준비 신호를 내나 | `fake/launch` · `fake/pilot` |
| `edit-<사례>` | 편집 뒤 진짜 버퍼 == 기대 글 · 회신 분기에 그 사례의 표식이 있나 · 결함이 실제로 걸렸나 | `pedit/closed_loop` · `pedit/recovery_branch` |
| `kill-server` | 슬롯에 남는 것이 없나 | `lifecycle/clean_exit` |

★ 사례 = 대조군 셋(`delete` · `replace` — 결함 없음 · `plain-backspace` — 선택 없는 사람의 Backspace) + 실험군 셋. `few`(2 번째 Backspace 를 삼킨다 ·
«한 글자 덜 지움»)는 작은 묶음을 더 보내는 길(`extra`)을, `many`(5 번째 = 마지막 Backspace 가 두 글자를
지운다 · «한 글자 더 지움»)는 L 을 지나쳐 **조각 되넣기**(`chunk`)를 걷는다. `replace-many` 는 그 복구
동안 사용자가 친 글자가 입력 게이트에 섰다가 차례대로 나가는지까지 본다.
⛔ 결함이 실제로 안 걸렸으면(`bs_faulted == 0`) 그 사례는 **통과가 아니라 미검증**이다 — 복구 길을 안 걸었다.
⛔ 운전 클라의 `claude-edit-select` 가 `on` 이 아니면(리포트 `edit_select`) 편집 연산이 아예 안 탄다 — 그것은
`fake/pilot` 결함이고 사례는 미검증이다(pytmux-952~956: 기본값이 `copy` 였던 동안 다섯 사례가 거짓 pedit 결함으로 섰다).

⛔ 운전수는 Backspace 를 **사람 단말의 바이트(DEL 0x7f)**로 친다(`press_human`) — 정본 Pilot 의
`press("backspace")` 는 글자 0x08(Ctrl+H)이라 Claude 패널에서 Alt+Backspace(앞 낱말 삭제)로 번역된다. 리포트
`backspace_chars` 가 DEL 이 아니면 `fake/pilot`(backspace-not-human) 결함이고 `plain-backspace` 는 미검증이다.

⚠ 미검증: 실 Claude Code(버전마다 Backspace·붙여넣기 반응이 다를 수 있다 — 수동 매트릭스 pytmux-861).
"""
from __future__ import annotations

import os
from dataclasses import dataclass

NAME = "T4-fake-claude-direct-edit"
TIER = "T4"
TITLE = "가짜 Claude 입력기 — 직접 편집(선택 지우기·대체)이 폐루프로 진짜 버퍼를 맞추나(실 PTY)"


@dataclass(frozen=True)
class EditCase:
    name: str
    typed: str
    select: int            # 글 끝에서 Shift+← 몇 번
    keys: tuple            # 고른 뒤 칠 키(정본 Textual 키 이름)
    fault: str             # `--bs-fault` 값(없으면 "")
    expected: str          # 끝난 뒤 가짜의 진짜 버퍼
    branch: str            # 회신 `branch` 에 있어야 하는 표식(선택 없는 사례는 "" — 회신이 없다)
    when: str
    #: 버퍼가 어긋날 때의 오라클. 선택 없는 사례는 편집 연산이 아니라 평소 키 길을 잰다.
    oracle: str = "pedit/closed_loop"


CASES = (
    EditCase("delete", "hello world", 5, ("backspace",), "", "hello ", "bulk",
             "선택을 Backspace 로 지울 때(결함 없음)"),
    EditCase("delete-few", "hello world", 5, ("backspace",), "few:2", "hello ", "extra",
             "자식이 Backspace 하나를 삼킬 때(한 글자 덜 지움)"),
    EditCase("delete-many", "hello world", 5, ("backspace",), "many:5", "hello ", "chunk",
             "자식의 마지막 Backspace 가 두 글자를 지울 때(한 글자 더 지움)"),
    EditCase("replace", "hello world", 5, tuple("there"), "", "hello there", "bulk",
             "선택 위에 글자를 칠 때(결함 없음)"),
    EditCase("replace-many", "hello world", 5, tuple("there"), "many:5", "hello there", "chunk",
             "선택 위에 글자를 치는데 마지막 Backspace 가 두 글자를 지울 때"),
    # 대조군 — 선택 없이 사람의 Backspace(DEL)는 **한 글자**다. 운전수가 정본 Pilot 의 Backspace(글자 0x08 =
    # Ctrl+H → Alt+Backspace 번역)를 쳤으면 `hello ` 로 앞 낱말이 지워져 이 사례가 운다 — 편집 연산이 거절돼
    # fallback 이 자식에 쓰이는 길과 같은 바이트를 잰다(pytmux-952~956 뒤 QA 의문).
    EditCase("plain-backspace", "hello world", 0, ("backspace",), "", "hello worl", "",
             "선택 없이 사람의 Backspace(DEL)를 칠 때", "fake/keys_reach_child"),
)

#: 사람의 단말이 Backspace 로 보내는 글자(운전수 `HUMAN_KEY_BYTES` 와 같아야 한다).
HUMAN_BACKSPACE = "\x7f"

STEPS = ("launch", *("edit-" + c.name for c in CASES), "kill-server")

PILOT_TIMEOUT = float(os.environ.get("PYTMUX_QA_PILOT_TIMEOUT") or 240.0)


def run(ctx) -> None:
    s = ctx.session
    state = os.path.join(ctx.slot.home, "fake-claude-edit")
    out = os.path.join(ctx.slot.home, "fake-claude-edit.pilot.json")
    with ctx.step("launch"):
        report = s.drive_fake_claude(state, out, timeout=PILOT_TIMEOUT, mode="edit")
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
    cases = report.get("cases") or ()
    if not any(c.get("ready") for c in cases):
        ctx.fail(oracle="fake/launch", key="not-ready", severity="S2",
                 title="격리 슬롯의 새 탭에서 가짜 Claude 입력기가 안 뜬다(직접 편집)",
                 expected="new_window(cmd=…) 로 띄운 가짜가 state.ready 를 낸다",
                 actual=_why(report))
        return False
    if not report.get("ok"):
        ctx.fail(oracle="fake/pilot", key="crashed-edit", severity="S2",
                 title="가짜 Claude 입력기 직접 편집 운전이 도중에 멈춘다",
                 expected="사례를 끝까지 치고 리포트를 낸다", actual=_why(report))
    return True


def judge(ctx, report: dict) -> None:
    recs = {c.get("name"): c for c in report.get("cases") or ()}
    applied = report.get("edit_select")
    if applied != "on":
        # pytmux-952~956: 편집 연산이 꺼진 클라는 키를 자식에 그대로 보낸다 — 그때의 버퍼 어긋남은 직접
        # 편집의 결함이 아니라 운전 환경의 결함이다. pedit 오라클로 신고하지 않고 사례는 미검증으로 둔다.
        ctx.fail(oracle="fake/pilot", key="edit-select-off", severity="S2",
                 title="직접 편집 운전수의 클라가 편집 연산을 켜지 않았다(claude-edit-select ≠ on)",
                 expected="운전 클라의 claude-edit-select = 'on'(qa/fake_claude_pilot.EDIT_CONFIG)",
                 actual=f"리포트 edit_select = {applied!r}")
        for case in CASES:
            with ctx.step("edit-" + case.name) as st:
                st.skip(f"운전 클라의 claude-edit-select = {applied!r} — 편집 연산이 안 탔으니 미검증")
        return
    bad_bs = _non_human_backspace(recs)
    if bad_bs:
        # 운전수가 Backspace 를 사람의 바이트로 안 쳤다 — QA 가 사람과 다른 키 길을 잰다(fallback 이 낱말 삭제).
        ctx.fail(oracle="fake/pilot", key="backspace-not-human", severity="S2",
                 title="직접 편집 운전수의 Backspace 가 사람 단말의 바이트(DEL)가 아니다",
                 expected=f"Backspace 키 이벤트의 글자 = {HUMAN_BACKSPACE!r}"
                          "(qa/fake_claude_pilot.press_human · HUMAN_KEY_BYTES)",
                 actual="; ".join(f"{n}: {chars!r}" for n, chars in bad_bs))
    for case in CASES:
        with ctx.step("edit-" + case.name) as st:
            rec = recs.get(case.name)
            if rec is None or "truth_after" not in rec:
                st.skip("그 사례를 끝까지 못 쳤다 — " + ((rec or {}).get("error") or "리포트에 없다"))
                continue
            if not case.select and any(n == case.name for n, _c in bad_bs):
                st.skip("운전수의 Backspace 가 사람의 바이트가 아니었다 — 평소 키 길을 안 쟀으니 미검증")
                continue
            judge_case(ctx, st, case, rec)


def _non_human_backspace(recs: dict) -> list:
    """Backspace 를 치는 사례 가운데 운전수가 실어 보낸 글자가 사람의 것(DEL)이 아닌 것 — `(이름, 글자들)`.
    기록이 비었으면(= `press_human` 을 안 거쳤다) 그것도 사람의 것이 아니다."""
    bad = []
    for case in CASES:
        rec = recs.get(case.name)
        if "backspace" not in case.keys or rec is None or "truth_after" not in rec:
            continue
        chars = list(rec.get("backspace_chars") or ())
        if not chars or any(ch != HUMAN_BACKSPACE for ch in chars):
            bad.append((case.name, chars))
    return bad


def judge_case(ctx, st, case: EditCase, rec: dict) -> None:
    after = rec.get("truth_after") or {}
    reply = rec.get("reply") or {}
    branch = list(reply.get("branch") or ())
    got = after.get("buffer")
    if got != case.expected:
        who = "직접 편집이" if case.select else "Claude 패널의 평소 키 길이"
        ctx.fail(oracle=case.oracle, key=case.name, severity="S2",
                 title=f"{who} {case.when} 자식의 입력을 기대 글로 못 맞춘다",
                 expected=f"자식의 진짜 버퍼 = {case.expected!r}",
                 actual=(f"자식의 진짜 버퍼 = {got!r} (커서 {after.get('cursor')})\n"
                         f"서버 회신 = {reply}\n"
                         f"가짜가 받은 키(끝 30) = {(after.get('log') or [])[-30:]}"))
        return
    if case.fault and not after.get("bs_faulted"):
        st.skip(f"결함 `{case.fault}` 이 실제로 안 걸렸다(Backspace {after.get('bs_seen')}번) — "
                f"복구 길을 안 걸었으니 미검증")
        return
    if case.branch and case.branch not in branch:
        ctx.fail(oracle="pedit/recovery_branch", key=case.name, severity="S3",
                 title=f"직접 편집이 {case.when} 기대한 복구 분기를 안 지난다",
                 expected=f"회신 branch 에 {case.branch!r}",
                 actual=f"회신 = {reply}")


def _why(report: dict) -> str:
    parts = [str(report.get("error") or "(사유 없음)")]
    for k in ("rc", "timed_out"):
        if k in report:
            parts.append(f"{k} = {report[k]}")
    for c in report.get("cases") or ():
        if c.get("error"):
            parts.append(f"{c.get('name')}: {c['error']}")
    for k in ("traceback", "stderr"):
        if report.get(k):
            parts.append(f"{k}:\n{str(report[k])[-1500:]}")
    return "\n".join(parts)
