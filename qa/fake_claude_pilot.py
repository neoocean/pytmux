#!/usr/bin/env python3
"""qa/fake_claude_pilot.py — 정본 클라로 가짜 Claude 입력기를 운전한다(pytmux/pytmux-856).

`qa/session.py` `Session.drive_fake_claude` 가 **자식 프로세스로** 부른다. 하는 일은
셋이다: ⑴ 격리 슬롯의 서버에 정본 Textual 클라(`build_client_app`)를 붙이고 ⑵ 새 탭에
`qa/fake_claude.py` 를 띄워 ⑶ 시나리오의 각 사례를 **사람이 치는 키 그대로**(esc → Insert
→ 작성창 → Ctrl+S) 친 뒤, 매 단계의 관측(가짜의 진짜 버퍼 · 클라가 긁은 글 · 클라가 본
커서)을 JSON 리포트로 남긴다. **판정은 하지 않는다** — 오라클은 시나리오
(`qa/scenarios/t4_fake_claude.py`)에 있다.

⚠ **클라는 헤드리스(Textual `run_test`)다.** 실 단말 아래 클라를 운전하는 `ptyshot` 은
POSIX 전용이라 Windows 에서는 그 길이 통째로 SKIP 이다(`Session.capture_client`). 이
시나리오가 재려는 것은 «작성창 적용 경로가 자식의 진짜 버퍼를 맞추나» 이고 그 경로는
정본 클라의 **키 처리 · 작성창 · 서버 왕복 · 실 PTY/ConPTY · 자식** 을 그대로 지난다 —
빠지는 것은 호스트 단말의 키 해독 하나뿐이다. 그 대신 세 OS 에서 같은 코드로 돈다.

⛔ 이 프로세스는 슬롯의 `PYTMUX_HOME` 을 물려받아야 한다(부르는 쪽이 세운다). 엔드포인트는
   인자로 받는다 — 자동 발견에 맡기면 슬롯 밖 라이브 서버에 붙을 수 있다.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import sys
import time
import traceback

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from qa import fake_claude                                    # noqa: E402
from qa.scenarios import t4_fake_claude as plan               # noqa: E402
from qa.scenarios import t4_fake_claude_edit as edit_plan     # noqa: E402

#: 조건 하나를 기다리는 상한(초). 기다림이 아니라 상한이다(폴링).
WAIT = float(os.environ.get("PYTMUX_QA_PILOT_WAIT") or 20.0)
#: 적용 뒤 «가짜의 버퍼가 더 안 바뀐다» 로 볼 조용한 시간(초).
QUIET = 1.0
STEP = 0.05


def fake_command(state: str, extra=()) -> str:
    """새 탭에서 돌릴 명령 한 줄. 서버는 이것을 셸에 넘긴다(`new_window` 의 `cmd`)."""
    argv = [sys.executable, os.path.join(ROOT, "qa", "fake_claude.py"),
            "--state", state, *extra]
    if os.name == "nt":
        return subprocess.list2cmdline(argv)
    import shlex
    return " ".join(shlex.quote(a) for a in argv)


def _key_names(text: str) -> list[str]:
    """글을 Textual 키 이름으로 — 공백과 줄바꿈만 이름이 따로 있다. 줄바꿈은 사람이 Claude 입력칸에
    치는 Shift+Enter(정본이 LF 로 보낸다 — 제출하지 않고 줄을 바꾼다)."""
    names = {" ": "space", "\n": "shift+enter"}
    return [names.get(ch, ch) for ch in text]


#: 사람의 단말이 그 키로 보내는 바이트 — 정본 Pilot 이 **다른 글자**를 싣는 키만 적는다.
#: ⚠ Textual Pilot 의 `press("backspace")` 는 `events.Key("backspace", "\x08")` 을 싣는다(유니코드 이름
#: BACKSPACE = U+0008). 사람의 Backspace 는 Windows Terminal(VT 입력)·xterm·대부분 단말에서 DEL(0x7f)이고
#: Textual 의 해독기는 그것을 `Key("backspace", "\x7f")` 로 낸다 — 0x08 은 Ctrl+H 이자 레거시 단말의
#: Ctrl+Backspace 다. 정본은 그 둘을 글자 칸으로 가른다(`clientutil.key_to_bytes` → 0x08 · `editkeys.chord_of`
#: → `ctrl+h` → Alt+Backspace 번역). 그래서 Pilot 의 Backspace 는 Claude 패널에서 **앞 낱말을 지운다**.
#: 직접 편집이 연산을 거절해 fallback 바이트를 자식에 쓰는 길에서 QA 가 사람과 다른 키를 보내 왔다
#: (pytmux-952~956 의 «`world`» 꼴이 그 흔적이다 — 사람이었으면 한 글자만 지워졌다).
HUMAN_KEY_BYTES = {"backspace": "\x7f"}


def human_key_events(key: str) -> list:
    """사람의 단말이 `key` 로 보내는 바이트를 **Textual 의 진짜 해독기**에 흘린 키 이벤트들.
    `HUMAN_KEY_BYTES` 에 없는 키는 빈 목록(= 정본 Pilot 그대로 친다)."""
    seq = HUMAN_KEY_BYTES.get(key)
    if seq is None:
        return []
    from textual import events
    from textual._xterm_parser import XTermParser
    return [ev for ev in XTermParser().feed(seq) if isinstance(ev, events.Key)]


class Pilot:
    def __init__(self, app, pilot, state: str):
        self.app = app
        self.pilot = pilot
        self.state = state
        #: `press_human` 이 실제로 실어 보낸 Backspace 이벤트의 글자들 — 리포트 `backspace_chars` 로 간다.
        self.backspace_chars: list = []

    async def press_human(self, *keys: str) -> None:
        """사람이 치는 바이트 그대로 — `HUMAN_KEY_BYTES` 에 있는 키는 해독기가 낸 이벤트를 정본 Pilot 과
        같은 자리(드라이버 메시지)로 넣고, 나머지는 `pilot.press` 로 친다."""
        for key in keys:
            evs = human_key_events(key)
            if not evs:
                await self.pilot.press(key)
                continue
            driver = self.app._driver
            for ev in evs:
                if ev.key == "backspace":
                    self.backspace_chars.append(ev.character)
                ev.set_sender(self.app)
                driver.send_message(ev)
            await self.pilot.pause()

    async def until(self, cond, timeout=WAIT) -> bool:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            try:
                if cond():
                    return True
            except Exception:                               # noqa: BLE001
                pass
            await self.pilot.pause(STEP)
        try:
            return bool(cond())
        except Exception:                                   # noqa: BLE001
            return False

    def truth(self) -> dict:
        return fake_claude.read_state(self.state)

    async def settle(self, timeout=WAIT) -> dict:
        """가짜의 버퍼가 `QUIET` 초 동안 안 바뀔 때까지(상한 `timeout`)."""
        end = time.monotonic() + timeout
        last, since = None, time.monotonic()
        while time.monotonic() < end:
            st = self.truth()
            key = (st.get("seq"), st.get("rendered_seq"))
            if key != last:
                last, since = key, time.monotonic()
            elif time.monotonic() - since >= QUIET:
                return st
            await self.pilot.pause(STEP)
        return self.truth()

    @property
    def active(self):
        return self.app.layout.get("active")

    def claude_seen(self) -> bool:
        info = (getattr(self.app, "pane_claude", None) or {}).get(self.active) or {}
        return bool(info.get("claude"))

    def scraped(self):
        from pytmuxlib import clientfeatures
        return clientfeatures.prompt_text(self.app, self.active)

    def tracked(self):
        return (getattr(self.app, "_prompt_buf", None) or {}).get(self.active)

    def client_cursor(self):
        content = (getattr(self.app, "pane_content", None) or {}).get(self.active)
        if not content:
            return None
        cur = content[1]
        return list(cur) if cur else None

    def screen(self) -> list[str]:
        content = (getattr(self.app, "pane_content", None) or {}).get(self.active)
        if not content:
            return []
        return ["".join(seg[0] for seg in row).rstrip() for row in content[0]]

    def compose_screen(self):
        from pytmuxlib.clientscreens import ComposePromptScreen
        scr = self.app.screen_stack[-1]
        return scr if isinstance(scr, ComposePromptScreen) else None

    def compose_area(self):
        from textual.widgets import TextArea
        scr = self.compose_screen()
        return scr.query_one(TextArea) if scr is not None else None


async def run_case(p: Pilot, case) -> dict:
    """사례 하나 — 치고 · 옮기고 · 작성창으로 통째 대체하고 · 제출한다."""
    rec = {"name": case.name, "typed": case.typed, "moves": list(case.moves),
           "composed": case.composed}
    model = fake_claude.run_keys(case.typed)
    rec["model_typed"] = {"buffer": model.text, "cursor": model.cur}
    await p.pilot.press(*_key_names(case.typed))
    await p.until(lambda: p.truth().get("buffer") == model.text)
    rec["truth_typed"] = await p.settle()

    seq_bytes = case.typed + "".join(plan.MOVE_BYTES[m] for m in case.moves)
    model = fake_claude.run_keys(seq_bytes)
    rec["model_moved"] = {"buffer": model.text, "cursor": model.cur}
    if case.moves:
        await p.pilot.press(*case.moves)
        await p.until(lambda: p.truth().get("cursor") == model.cur)
    truth = rec["truth_moved"] = await p.settle()

    # 클라가 그 화면을 받았을 때까지 — 긁은 글이 진짜와 같아지거나 상한까지.
    await p.until(lambda: p.client_cursor() == truth.get("cursor_cell")[::-1]
                  if truth.get("cursor_cell") else False, timeout=5.0)
    await p.until(lambda: p.scraped() == truth.get("buffer"), timeout=5.0)
    rec["claude_seen"] = p.claude_seen()
    rec["scraped"] = p.scraped()
    rec["tracked"] = p.tracked()
    rec["client_cursor"] = p.client_cursor()
    rec["screen_before"] = p.screen()

    # ── 작성창(esc → Insert) → 글을 갈고 → Ctrl+S ─────────────────────────────
    await p.pilot.press("escape")
    await p.pilot.press("insert")
    opened = await p.until(lambda: p.compose_area() is not None)
    rec["compose_opened"] = opened
    if not opened:
        rec["error"] = "작성창이 안 떴다(esc → Insert)"
        return rec
    ta = p.compose_area()
    rec["seed"] = ta.text
    ta.text = case.composed
    await p.until(lambda: p.compose_area() is not None
                  and p.compose_area().text == case.composed)
    await p.pilot.press("ctrl+s")
    await p.until(lambda: p.compose_screen() is None)
    await p.until(lambda: p.truth().get("expanded") == case.composed, timeout=5.0)
    rec["truth_after"] = await p.settle()
    rec["screen_after"] = p.screen()

    # ── 제출 — 다음 사례를 빈 칸에서 시작하고, Enter 가 자식에 닿는지도 본다 ───
    before = len(rec["truth_after"].get("submitted") or [])
    await p.pilot.press("enter")
    await p.until(lambda: len(p.truth().get("submitted") or []) > before)
    rec["truth_submitted"] = await p.settle()
    return rec


async def drive(endpoint: str, state: str, cols: int, rows: int) -> dict:
    from pytmuxlib.client import build_client_app
    report: dict = {"ok": False, "endpoint": endpoint, "state": state, "cases": []}
    app = build_client_app(endpoint, {"lang": "ko"}, None)
    async with app.run_test(size=(cols, rows)) as pilot:
        p = Pilot(app, pilot, state)
        if not await p.until(lambda: p.active is not None):
            report["error"] = "클라가 서버 레이아웃을 못 받았다(활성 패널 없음)"
            return report
        cmd = fake_command(state)
        report["fake_command"] = cmd
        first = p.active
        app.send_cmd("new_window", cmd=cmd)
        await p.until(lambda: p.active is not None and p.active != first)
        report["ready"] = await p.until(lambda: p.truth().get("ready") is True)
        if not report["ready"]:
            report["error"] = "가짜 입력기가 준비 신호(state.ready)를 안 냈다"
            report["truth"] = p.truth()
            report["screen"] = p.screen()
            return report
        report["claude_seen"] = await p.until(p.claude_seen, timeout=10.0)
        for case in plan.CASES:
            report["cases"].append(await run_case(p, case))
        report["ok"] = True
        report["final_truth"] = p.truth()
    return report


async def run_edit_case(app, pilot, state: str, case) -> dict:
    """직접 편집 사례 하나(pytmux-855) — 새 탭에 새 가짜(결함 주입)를 띄우고, 치고, Shift+← 로 고르고,
    편집 키를 친 뒤 서버 회신(`prompt_edit`)과 가짜의 진짜 버퍼를 남긴다. 판정은 안 한다."""
    from pytmuxlib.claude import promptsel
    p = Pilot(app, pilot, state)
    rec = {"name": case.name, "fault": case.fault, "expected": case.expected}
    extra = ["--bs-fault", case.fault] if case.fault else []
    first = p.active
    app.send_cmd("new_window", cmd=fake_command(state, extra))
    await p.until(lambda: p.active is not None and p.active != first)
    rec["ready"] = await p.until(lambda: p.truth().get("ready") is True)
    if not rec["ready"]:
        rec["error"] = "가짜 입력기가 준비 신호(state.ready)를 안 냈다"
        rec["screen"] = p.screen()
        return rec
    rec["claude_seen"] = await p.until(p.claude_seen, timeout=10.0)
    await p.pilot.press(*_key_names(case.typed))
    await p.until(lambda: p.truth().get("buffer") == case.typed)
    rec["truth_typed"] = await p.settle()
    await p.until(lambda: p.scraped() == case.typed, timeout=5.0)
    # 고르기 — Shift+← 한 번마다 서버 엔진이 → 자식 커서를 옮기고 `psel` 을 방송한다.
    # 선택 없는 사례(`select == 0`)는 고르지 않는다 — 키가 편집 연산을 안 타고 평소 길로 자식에 간다.
    want_cur = len(case.typed) - case.select
    for _ in range(case.select):
        await p.pilot.press("shift+left")
    if case.select:
        rec["selected"] = await p.until(
            lambda: p.truth().get("cursor") == want_cur and promptsel.pane_selecting(app, p.active))
        rec["truth_selected"] = await p.settle()
        if not rec["selected"]:
            rec["error"] = "선택이 안 섰다(Shift+←)"
            rec["screen"] = p.screen()
            return rec
    else:
        # 평소 길의 번역(`editkeys` — Ctrl+H → Alt+Backspace)은 클라가 프롬프트 입력 상태를 봐야 선다.
        await p.until(lambda: p.client_cursor() == (p.truth().get("cursor_cell") or [])[::-1],
                      timeout=5.0)
    app._pedit_last = None
    # ★ 사람의 바이트로 친다(`HUMAN_KEY_BYTES` — Backspace 는 DEL). 정본 Pilot 의 Backspace 는 Ctrl+H 다.
    await p.press_human(*_key_names("".join(case.keys)) if all(len(k) == 1 for k in case.keys)
                        else case.keys)
    if case.select:
        rec["replied"] = await p.until(lambda: getattr(app, "_pedit_last", None) is not None)
    rec["reply"] = getattr(app, "_pedit_last", None)
    rec["backspace_chars"] = list(p.backspace_chars)
    await p.until(lambda: p.truth().get("buffer") == case.expected, timeout=5.0)
    rec["truth_after"] = await p.settle()
    rec["screen_after"] = p.screen()
    return rec


#: 직접 편집 운전의 클라 설정 — `claude-edit-select` 를 **기본값에 맡기지 않고 `on` 으로 못 박는다**
#: (pytmux-952~956). 이 시나리오가 재는 것은 편집 연산(`prompt_edit_op`)의 폐루프다. 기본값은 사용자 결정으로
#: 오르내린다 — 89299~89358 동안 `copy` 였고, 그때 Backspace·글자가 편집 연산을 안 타고 자식에 그대로 가서
#: (정본 Pilot 의 Backspace 는 글자 `\x08` = Ctrl+H → Alt+Backspace 번역) 다섯 사례가 전부
#: `pedit/closed_loop` 결함으로 잘못 신고됐다. 적용된 값은 리포트 `edit_select` 에 남겨 판정이 확인한다.
EDIT_CONFIG = {"lang": "ko", "claude_edit_select": "on"}


async def drive_edit(endpoint: str, state: str, cols: int, rows: int) -> dict:
    from pytmuxlib.client import build_client_app
    report: dict = {"ok": False, "endpoint": endpoint, "state": state, "mode": "edit", "cases": []}
    app = build_client_app(endpoint, dict(EDIT_CONFIG), None)
    report["edit_select"] = getattr(app, "claude_edit_select", None)
    async with app.run_test(size=(cols, rows)) as pilot:
        p = Pilot(app, pilot, state)
        if not await p.until(lambda: p.active is not None):
            report["error"] = "클라가 서버 레이아웃을 못 받았다(활성 패널 없음)"
            return report
        for case in edit_plan.CASES:
            path = "%s.%s.state.json" % (state, case.name)
            report["cases"].append(await run_edit_case(app, pilot, path, case))
        report["ok"] = True
    return report


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="가짜 Claude 입력기 운전수(QA)")
    ap.add_argument("--endpoint", required=True)
    ap.add_argument("--state", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--cols", type=int, default=100)
    ap.add_argument("--rows", type=int, default=30)
    ap.add_argument("--mode", choices=("compose", "edit"), default="compose",
                    help="compose = 작성창 통째 대체(pytmux-856) · edit = 직접 편집 폐루프(pytmux-855)")
    args = ap.parse_args(argv)
    run = drive_edit if args.mode == "edit" else drive
    try:
        report = asyncio.run(run(args.endpoint, args.state, args.cols, args.rows))
    except Exception as e:                                  # noqa: BLE001
        report = {"ok": False, "error": "%s: %s" % (type(e).__name__, e),
                  "traceback": traceback.format_exc()}
    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=1)
    return 0 if report.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
