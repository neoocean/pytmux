#!/usr/bin/env python3
"""매뉴얼용 실제 스크린샷 생성기 — docs/internal/SCREENSHOT_SCENARIO.md 방식 ①(Textual SVG).

진짜 서버(임시 소켓)를 띄우고 **실제 클라이언트 앱**(`build_client_app`)을 Textual
헤드리스(`run_test`)로 운전해, 각 장면을 클라가 실제로 그리는 그대로 **SVG** 로 떠
`docs/internal/image/` 에 저장한다. 위젯 상태 단언이 아니라 사용자가 보는 화면 그 자체다.

  python3 scripts/gen_screenshots.py            # 결정적 장면 전체 → docs/internal/image/*.svg
  python3 scripts/gen_screenshots.py 02-split   # 이름에 매칭되는 결정적 장면만
  python3 scripts/gen_screenshots.py claude-suite  # 라이브: 진짜 claude 실행해 §11 컷 5장

결정적 장면(API 불필요)과 라이브 Claude 컷(진짜 `claude` 한 세션 실행 — 11/12/13/20/22)
두 갈래다. 라이브 컷은 실제 API 호출이라 무인자 전체 생성에서 제외하고 claude-suite 로만
돈다. 저장 SVG 는 _redact_svg 가 후처리한다: 계정 PII(이메일·환영 배너 이름) 마스킹 +
한글 등 와이드 문자의 자간 보정(Rich textLength 버그 교정, _fix_cjk_textlength).

POSIX 전용(서버/PTY 가 stdlib pty 기반). 헤드리스라 디스플레이/실TTY 불필요.
시계·호스트명 등 환경값은 실제값이 박힌다(재생성 시 그 부분만 diff 날 수 있음).
"""
from __future__ import annotations

import asyncio
import getpass as _getpass
import os
import re
import socket as _socket
import sys
import tempfile

_HERE = os.path.dirname(os.path.abspath(__file__))
_UNIT = os.path.dirname(_HERE)
sys.path.insert(0, os.path.join(_UNIT, "tests"))
sys.path.insert(0, _UNIT)

import harness  # noqa: E402
from harness import make_app, server_only, teardown  # noqa: E402

# ── 공개 안전: 패널 셸 프롬프트를 합성값으로 고정 ──────────────────────────────
# gen_screenshots SVG 는 모든 글리프를 벡터 path 로 굽는다(폰트 비의존). 그래서 셸
# 프롬프트에 박힌 실제 사용자명/호스트명은 `<text>` 가 아니라 path 라 grep 게이트가
# 못 잡는다. _redact_svg 는 `<text>` 단계의 문자열 치환(실제 사용자명→user)이라 프롬프트가
# **온전히** 보일 때만 유효하고, 팝업이 프롬프트를 잘라 'neooce…' 처럼 부분만 남으면
# 그 부분 사용자명이 그대로 구워져 공개 이미지에 노출됐다(팝업/모달 컷 전반).
# 근본 차단: 스크린샷 전용 ZDOTDIR 에 합성 프롬프트 .zshrc 를 깔아, 실제 사용자명이
# 애초에 SVG 에 들어가지 않게 한다(잘려도 'user@host' 일 뿐). 테스트와 분리된 전용
# 디렉토리라 harness 의 히스토리 격리(별도 ZDOTDIR)와 무관하다.
_SHOT_ZDOTDIR = tempfile.mkdtemp(prefix="pytmux-shot-zdot-")
with open(os.path.join(_SHOT_ZDOTDIR, ".zshrc"), "w", encoding="utf-8") as _f:
    # %1~ = cwd 의 마지막 성분(기존 컷의 'pytmux' 와 동일). 사용자명/호스트명은 리터럴.
    _f.write("PROMPT='user@host %1~ %# '\nRPROMPT=''\n")
os.environ["ZDOTDIR"] = _SHOT_ZDOTDIR
# bash 폴백(SHELL=bash 환경)도 동일 프롬프트로.
os.environ["PS1"] = r"user@host \W \$ "
# ⛔ 촬영은 언제나 색이 있는 판이어야 한다(pytmux-266) — `NO_COLOR` 가 걸린 셸(에이전트
# 세션이 흔히 그렇다)에서 돌리면 Textual/Rich 가 그 값을 존중해 컷을 통째로 휘도
# 그레이스케일로 굽는다. 생성기는 rc=0 으로 끝나고 SVG 도 멀쩡히 나와 눈으로 색을
# 확인하지 않으면 못 잡는다 — 이 저장소를 고치는 손이 대개 에이전트 셸이라 "그림 다시
# 떠라"는 회차는 기본적으로 이 함정을 밟는다. 촬영 프로세스 한정으로 걷는다.
os.environ.pop("NO_COLOR", None)
# ⛔ 셸 통합 **자동 주입**(pytmux-791 · `blocks/launch.py`)을 촬영 서버에서 끈다
# (2026-12-08 playground 실측). 켜 두면 모든 장면의 패널 셸이 OSC 133/7 을 보내
# ① 15-scrollback 처럼 위로 굴린 장면에 스티키 프롬프트 바(`▲ for i in …`)가 서고
# ② 54-blocks-summary 가 셸을 갈아타는 `exec env ZDOTDIR=… zsh` 줄까지 블록으로 세며
#    그 블록의 cwd 로 **실행 머신의 실 경로**(`/Users/<user>/…` — 사용자명만 가려진 홈
#    구조·작업 디렉터리)를 공개 그림에 굽는다. 블록 장면은 제 셸의 .zshrc 에서 통합을
#    손으로 싣고(`_blocks_shell_zdot`) cwd 도 합성값으로 덮으므로 이 스위치와 무관하다.
os.environ["PYTMUX_SHELL_INTEGRATION"] = "0"

OUT_DIR = os.path.join(_UNIT, "docs", "internal", "image")
SIZE = (90, 26)

async def _settle(pilot, app, want_panes=None, tries=40):
    """레이아웃/화면 메시지가 흘러들어 합성될 때까지 잠깐 기다린다."""
    for _ in range(tries):
        await pilot.pause(0.05)
        panes = app.layout.get("panes", [])
        if want_panes is None or len(panes) >= want_panes:
            if app.view._cells:
                return
    await pilot.pause(0.1)


async def _wait_painted(pilot, app, tries=60):
    """모든 패널이 실제 화면 내용(pane_content)을 받을 때까지 대기.

    분할 직후엔 새 패널의 screen 메시지가 아직 안 와서 _composite 가 그 패널을
    건너뛰고, 잠깐 빈 프레임이 잡힌다(스크린샷 레이스). 모든 패널 id 가 콘텐츠를
    가질 때까지 기다려 빈 캡처를 막는다."""
    for _ in range(tries):
        panes = app.layout.get("panes", [])
        if panes and all(app.pane_content.get(p["id"]) for p in panes):
            return True
        await pilot.pause(0.05)
    return False


async def _type(pilot, text):
    for ch in text:
        await pilot.press("space" if ch == " " else ch)


_KEYNAME = {"-": "minus", " ": "space"}


async def _open_command_prompt(pilot, app, tries=100):
    """ESC → : 로 명령 프롬프트를 열고, 모달의 입력칸이 포커스를 잡을 때까지 기다린다.

    종전에는 고정 pause(0.2초)뿐이라, 부하(load≈10)에서 모달이 늦게 뜨면 첫 글자가 명령
    모드 키로 먹힐 수 있었다. 그 창을 닫는다. (2026-12-08 52 컷의 `: laude-token-sync …`
    는 처음에 이것으로 의심했으나 실제 원인은 입력칸 가로 스크롤이었다 — 입력값은 온전했다.
    그쪽은 `token_sync_enroll` 의 scroll_x 검사가 맡는다.)"""
    from pytmuxlib.clientscreens import PromptScreen
    await pilot.press("escape")        # 명령 모드(ESC)
    await pilot.pause(0.2)
    await pilot.press("colon")         # 명령 프롬프트 열기
    for _ in range(tries):
        scr = app.screen
        if isinstance(scr, PromptScreen):
            try:
                if scr.query_one("#pinput").has_focus:
                    return
            except Exception:  # noqa: BLE001  아직 compose 전
                pass
        await pilot.pause(0.05)
    raise RuntimeError("명령 프롬프트가 뜨지 않았다")


async def _type_command(pilot, app, text, tries=60):
    """열린 명령 프롬프트에 `text` 를 실제 키로 치고, 입력칸 값이 그대로인지 확인한다.

    어긋나면 예외 — `shoot` 이 그 장면을 다시 찍는다(잘린 명령이 조용히 구워지지 않게)."""
    for ch in text:
        await pilot.press(_KEYNAME.get(ch, ch))
    inp = app.screen.query_one("#pinput")
    for _ in range(tries):
        if inp.value == text:
            return
        await pilot.pause(0.05)
    raise RuntimeError(f"명령 입력이 어긋났다: {inp.value!r} ≠ {text!r}")


def _aid(app):
    return app.layout.get("active")


def _pane_text(app):
    c = app.pane_content.get(_aid(app))
    return "\n".join("".join(s[0] for s in row) for row in c[0]) if c else ""


# 라이브 컷의 Claude 모델을 **못박는다**(요청 2026-07-16). 안 박으면 `claude` 가 그
# 시점 **기본 모델**로 떠서 문서 컷의 모델이 촬영할 때마다 달라진다(2026-07-16 촬영은
# 기본값이 Fable 5 라 배너·배지가 'fable-5' 로 찍혔고, 직전 컷은 'opus-4.8' 이었다).
# 별칭('opus')이 아니라 **전체 ID** 로 박아 별칭이 다른 버전을 가리키게 돼도 안 흔들린다.
_SHOT_CLAUDE_MODEL = "claude-opus-4-8"


async def _launch_claude(pilot, app):
    """활성 패널에서 **진짜** `claude` 를 실행하고 TUI 가 뜰 때까지 대기."""
    app.send_cmd("rename_window", name="claude")
    await pilot.pause(0.3)
    await _type(pilot, f"claude --model {_SHOT_CLAUDE_MODEL}")
    await pilot.press("enter")
    for _ in range(250):                       # TUI 기동 대기(단축키 힌트/입력박스)
        await pilot.pause(0.1)
        # 바닥줄 힌트가 둘 중 하나다 — 기본 모드는 `? for shortcuts`, 권한 모드가
        # 켜진 채 뜨면(auto·accept edits…) 그 자리를 `⏵⏵ auto mode on (shift+tab to
        # cycle)` 가 차지해 `shortcuts` 가 아예 안 뜬다(2026-12-08 playground 실측 ·
        # Claude Code 2.1.339 — 그 판에서 이 대기가 25초를 다 쓰고 4회 모두 실패했다).
        t = _pane_text(app).lower()
        if "shortcuts" in t or "shift+tab to cycle" in t:
            return True
    raise RuntimeError("claude TUI 기동 실패")


async def _send_prompt(pilot, app, text):
    await _type(pilot, text)
    await pilot.pause(0.4)
    await pilot.press("enter")


def _check_api_error(app):
    t = _pane_text(app)
    if "Overloaded" in t or "API Error" in t:
        raise RuntimeError("claude API 오류(예: 529 Overloaded) — 재시도")


async def _wait_claude(pilot, app, target, tries=600):
    """target("busy"/"idle")까지 대기. idle 은 한 번 busy 를 거친 뒤의 idle(=응답완료)."""
    became_busy = False
    for _ in range(tries):
        await pilot.pause(0.1)
        _check_api_error(app)
        st = app.pane_claude.get(_aid(app), {}).get("claude")
        if st == "busy":
            became_busy = True
            if target == "busy":
                return
        if target == "idle" and became_busy and st == "idle":
            return
    raise RuntimeError(f"claude {target} 대기 시간 초과")


# ─────────────────────────── 장면 정의 ───────────────────────────
# 각 장면: (파일이름, 설명, async 운전함수(app, pilot)). 함수가 목표 상태를 만들면
# 호출부가 save_screenshot 한다.

async def first_run(app, pilot):
    await _type(pilot, "ls")
    await pilot.press("enter")
    await pilot.pause(0.6)


async def split_lr(app, pilot):
    app.send_cmd("split", orient="lr")
    await _settle(pilot, app, want_panes=2)
    await pilot.pause(0.4)


async def split_nested(app, pilot):
    app.send_cmd("split", orient="lr")
    await _settle(pilot, app, want_panes=2)
    app.send_cmd("split", orient="tb")
    await _settle(pilot, app, want_panes=3)
    await pilot.pause(0.4)


async def zoom(app, pilot):
    app.send_cmd("split", orient="lr")
    await _settle(pilot, app, want_panes=2)
    app.send_cmd("zoom")
    await pilot.pause(0.5)


async def menu(app, pilot):
    app.open_menu()
    await pilot.pause(0.4)


async def menu_submenu(app, pilot):
    # 맨 위 풀다운 막대에서 "panes" 목록을 펼친 모습(pytmux-715 이후 막대+풀다운).
    app.open_menu()
    await pilot.pause(0.3)
    app.screen_stack[-1]._show_group("pane", opened=True)
    await pilot.pause(0.4)


async def command_prompt(app, pilot):
    app.open_prompt("command", initial="split-window -h")
    await pilot.pause(0.4)


async def kill_pane_prompt(app, pilot):
    # ESC → : 로 명령 프롬프트를 열고 kill-pane 명령을 입력한 모습(실제 키 입력).
    app.send_cmd("split", orient="lr")
    await _settle(pilot, app, want_panes=2)
    await _wait_painted(pilot, app)
    await _open_command_prompt(pilot, app)
    await _type_command(pilot, app, "kill-pane")
    await pilot.pause(0.4)


async def token_sync_enroll(app, pilot):
    # ESC → : 로 명령 프롬프트를 열고 pytmux-sync 웹에서 복사해 온 페어링 코드를
    # 인자로 붙여넣는 모습(실제 키 입력). BLOG-2623 회고의 동기화 서버 문단 삽화용.
    #
    # 코드는 **반드시 합성값**이다. 페어링 코드는 브라우저가 마스터 키를 감쌀 때
    # 쓴 키의 전달 통로라(TOKEN_SYNC_MULTI_MACHINE_DESIGN §5.3a) 코드를 아는 쪽이
    # 그 키를 푼다. 형제 명령 `invite` 의 안내도 "이 값이 곧 키입니다 — 채팅·
    # 스크린샷 금지" 라고 못박고 있다(claude/__init__.py 의
    # tsync.invite). 실제 코드가 이 컷에 들어가면 그 자체가 키 유출이다. 그래서
    # 형식만 진짜와 같은 고정 더미를 쓰고 값은 한눈에 가짜인 것으로 둔다.
    #
    # 형식 근거: tools/synserver/db.py 의 new_pairing() — 128비트 난수를 대문자
    # hex 4자리씩 8묶음(총 39자)으로 이어 붙인다. 여기서는 **앞 한 묶음만** 넣는다.
    # 전부 넣으면 입력이 64자가 되는데 명령 프롬프트의 입력칸은 40%(90칸 중 약
    # 33칸)뿐이라(clientscreens.py: #pinput 1fr · #phint max-width 60%) 커서 쪽으로
    # 밀려 **명령 이름이 화면에서 사라진다**. 독자가 봐야 할 것은 어떤 명령에 코드를
    # 넣는가이므로 명령이 보이는 쪽을 택했다.
    CODE = "0000"

    await _wait_painted(pilot, app)
    await _open_command_prompt(pilot, app)
    # 실제 명령 이름은 `claude-token-sync` 이고 서브커맨드가 `enroll <코드>` 다
    # (claude/__init__.py 의 cmd.claude-token-sync 도움말).
    await _type_command(pilot, app, "claude-token-sync enroll " + CODE)
    # 명령 이름이 입력칸 왼쪽으로 밀려 잘리면(가로 스크롤) 이 컷의 요점이 사라진다 —
    # 조용히 굽지 말고 실패시킨다. 입력 줄 오른쪽 끝에 입력기 배지(pytmux-14)가 들어오며
    # 90칸에서는 입력칸이 29칸이 돼 `: laude-token-sync …` 로 구워졌다(2026-12-08 실측) —
    # 그래서 이 장면만 SCENES 에서 폭을 넓힌다.
    inp = app.screen.query_one("#pinput")
    if inp.scroll_x:
        raise RuntimeError(f"입력칸이 가로로 밀렸다(scroll_x={inp.scroll_x}) — 명령 이름이 잘린다")
    await pilot.pause(0.4)


async def tabs_multi(app, pilot):
    app.send_cmd("new_window")
    await pilot.pause(0.4)
    app.send_cmd("new_window")
    await pilot.pause(0.4)
    app.send_cmd("rename_window", name="build")
    await pilot.pause(0.5)


async def tab_switcher(app, pilot):
    # 탭 스위처(esc→Tab) 확장판(07-16) — 원격(분홍)·핀(경고색 *)·활성(굵게) 색
    # 구분과 패널 하위행(└ [local] …)을 한 컷에. 패널 하위행은 **실서버 tree
    # 회신**으로 끼어든다(탭 0 = 분할 2패널이라 그 밑에만 달림). 원격 탭은
    # remote_attach 와 같은 status.windows 주입 합성 — 스위처는 열릴 때
    # tabbar.tabs 를 스냅샷하므로 주입 직후 열면 목록이 고정되고, 배경 탭바는
    # 실 status flush 가 덮었을 수 있어 캡처 직전 재주입한다.
    app.send_cmd("split", orient="lr")
    await _settle(pilot, app, want_panes=2)
    await _wait_painted(pilot, app)
    app.send_cmd("new_window")
    await pilot.pause(0.4)
    app.send_cmd("rename_window", name="build")
    await pilot.pause(0.4)

    fake = [
        {"index": 0, "name": "main", "active": True, "remote": False,
         "bell": False, "activity": False, "claude_done": False},
        {"index": 1, "name": "build", "active": False, "remote": False,
         "bell": False, "activity": False, "claude_done": False,
         "pinned": True},
        {"index": 2, "name": "⇄remote:cmd", "active": False, "remote": True,
         "bell": False, "activity": False, "claude_done": False},
    ]
    # 실 status flush 가 배경 탭바를 로컬 2탭으로 되돌리지 않게 update_status 를
    # 감싸 매 갱신 뒤 합성 windows 를 다시 얹는다(1회 주입+재주입으로는 캡처
    # 직전 flush 레이스를 못 이김 — 첫 컷에서 팝업 3탭 vs 탭바 2탭 불일치 실측).
    st_update = app.status.update_status
    def sticky(msg):
        st_update(msg)
        app.status.windows = fake
    app.status.update_status = sticky
    app.status.windows = fake
    app._update_tabbar()
    app.open_tab_switcher()
    # tree 회신으로 패널 하위행이 끼어들 때까지 대기(로컬 소켓이라 수십 ms).
    for _ in range(40):
        ents = getattr(app.screen, "_entries", None)
        if ents and any(e.get("kind") == "pane" for e in ents):
            break
        await pilot.pause(0.1)
    app._update_tabbar()
    app._composite()
    await pilot.pause(0.3)


async def calendar(app, pilot):
    app.set_calendar(_aid(app), True)
    app._composite()
    await pilot.pause(0.4)


async def confirm_tab(app, pilot):
    # 탭이 하나뿐이면 "종료" 경고, 둘 이상이면 일반 확인 박스(ConfirmScreen).
    app.send_cmd("new_window")
    await pilot.pause(0.4)
    app.confirm_kill_tab()
    await pilot.pause(0.4)


async def info_popup(app, pilot):
    from pytmuxlib.clientscreens import InfoTabsScreen
    tabs = [
        ("캡처(REC)", ["녹화: off",
                       "경로: ~/.cache/pytmux/captures/default",
                       "capture-output on|off 로 토글"]),
        ("토큰", ["계정별 사용량 합계",
                  "  default   12.3k tok",
                  "  (세션 누적 · token-log 로 파일 기록)"]),
        ("서버", ["연결: 정상", "RTT: 3 ms", "소켓: /tmp/pytmux-…/default.sock"]),
    ]
    app.push_screen(InfoTabsScreen(tabs, title="정보"))
    await pilot.pause(0.4)


async def scrollback(app, pilot):
    for ch in "for i in $(seq 1 60); do echo \"line $i — 스크롤백 테스트\"; done":
        await pilot.press("space" if ch == " " else ch)
    await pilot.press("enter")
    await pilot.pause(0.7)
    app.mode = "scroll"                 # prefix [ = 스크롤백(복사) 모드
    app.send_scroll(_aid(app), delta=18)  # 위로 스크롤(지난 출력)
    await pilot.pause(0.5)


async def degraded(app, pilot):
    app.send_cmd("split", orient="lr")
    await _settle(pilot, app, want_panes=2)
    await _wait_painted(pilot, app)
    app._net_degraded = True           # §10: IPC 지연 → 패널 외곽선 빨강
    app._net_last_rtt = 1.8
    await pilot.pause(0.3)


async def command_popup(app, pilot):
    # 명령 프롬프트(prefix :)에서 ? / help / commands 로 여는 명령 목록 팝업.
    from pytmuxlib.clientscreens import CommandListScreen, COMMANDS
    app.push_screen(CommandListScreen(COMMANDS))
    await pilot.pause(0.5)


async def clock(app, pilot):
    # prefix t / 하단 바 시계 클릭 → 시계 모드(현재 패널을 큰 블록 시계로 덮음).
    app.set_clock(_aid(app), True)
    app._composite()
    await pilot.pause(0.4)


async def prompt_history(app, pilot):
    # 프롬프트 히스토리 팝업(`pytmuxlib/claude/prompthistory` · prompt-history). 공개 저장소에 실제 작업
    # 내용이 노출되지 않도록 **합성 프롬프트** 목록을 직접 PromptHistoryScreen 에 넣어
    # 띄운다(실서버 ph_list 응답 대신). 외형(시안 라운드 보더·시간순·미리보기 행수)은
    # 실제와 동일하다.
    from pytmuxlib.claude.prompthistory import screen
    hist = [
        "이 저장소 구조를 한눈에 설명해줘",
        "tests/run.py 가 왜 실패하는지 찾아서 고쳐줘",
        "방금 고친 부분에 회귀 테스트를 추가해줘",
        "변경사항을 한 줄 요약으로 커밋해줘",
    ]
    app.push_screen(screen.PromptHistoryScreen(_aid(app), hist, 2))
    await pilot.pause(0.5)


async def compose_prompt(app, pilot):
    # 프롬프트 작성창(ComposePromptScreen) — ESC→Insert 로 여는 블록 선택 멀티라인
    # 편집기(코어). 활성 패널 프롬프트 위에 떠 상단 힌트로 Enter 전송·Shift+Enter
    # 줄바꿈·Ctrl+A 전체 선택을 안내하고, 우상단에 IME(한/영) 배지를 띄운다. OS 실측
    # 폴링이 캡처 머신 입력기로 덮어쓰지 않게 _ime_os=False(폴백)로 두고 'EN' 을 박는다.
    # 실 작업 내용 노출 방지로 합성 프롬프트를 시드로 넣는다(외형은 실제와 동일).
    from pytmuxlib.clientscreens import ComposePromptScreen
    app._ime_os = False
    app.ime_show = True
    app.ime_state = "EN"
    seed = ("이 모듈의 공개 API 를 정리해서 사용 예시와\n"
            "함께 README 의 '빠른 시작' 절에 추가해줘")
    app.push_screen(ComposePromptScreen(seed))
    await pilot.pause(0.5)


async def notice_history(app, pilot):
    """지나간 알림 이력 팝업(상태줄 ≡N 배지 클릭 · ESC→↓→Enter).

    실제 이력에는 이 머신의 작업 문구가 담기므로 **합성 알림**을 직접 넣어 띄운다
    (외형은 실제와 동일). 네 등급 기호(✓ · · · ! · ✕)와 반복 접힘(×N), 그리고 한 줄로
    잘린 긴 오류(Enter 로 전문 펼침)를 한 화면에 담는다."""
    import time as _t
    from pytmuxlib import clientnotices
    from pytmuxlib.clientscreens import NoticeHistoryScreen
    h = clientnotices.NoticeHistory()
    base = _t.time() - 300
    h.add("명령 실행: claude-token-sync status", "info", "local", ts=base)
    h.add("토큰 동기화: 이 머신을 등록했습니다", "ok", "server", ts=base + 42)
    h.add("레이아웃 저장: work", "ok", "local", ts=base + 96)
    h.add("원격 서버 응답이 느립니다 — RTT 820ms", "warn", "office1", ts=base + 128)
    for i in range(3):                     # 같은 알림 반복 → ×3 으로 접힌다
        h.add("토큰 동기화: 올림 0 · 받음 0 · 거부 0", "warn", "local",
              ts=base + 150 + i)
    h.add("토큰 동기화 등록 실패 — <urlopen error [SSL: CERTIFICATE_VERIFY_FAILED] "
          "certificate verify failed: unable to get local issuer certificate "
          "(_ssl.c:1006)>", "error", "server", ts=base + 210)
    h.add("847 chars copied (clipboard)", "info", "local", ts=base + 246)
    app.push_screen(NoticeHistoryScreen(h.entries()))
    await pilot.pause(0.5)
    # 커서를 **오류 줄**에 올린 상태로 찍는다(2026-07-28): 커서 줄 배경이 그 줄의
    # 등급색(오류=빨강)으로 칠해지는 것이 이 팝업의 현재 동작인데, 기본 커서 위치
    # (맨 위 info)는 등급색이 파랑이라 예전의 '테마 고정 파랑'과 구별되지 않는다.
    from textual.widgets import ListView as _LV
    scr = app.screen_stack[-1]
    lv = scr.query_one(_LV)
    lv.index = 1                       # 0=info(맨 위), 1=긴 오류 줄
    scr.on_list_view_highlighted(None)
    await pilot.pause(0.4)


def _blocks_shell_zdot():
    """blocks 장면용 셸 — 셸 통합(OSC 133)을 건 zsh 와 합성 데모 디렉터리.

    블록은 셸이 보낸 신호로만 생기므로 장면마다 그 셸을 새로 띄운다(모듈 머리의
    `_SHOT_ZDOTDIR` 는 다른 장면과 공유라 거기에 통합을 걸면 15-scrollback 같은 장면에도
    바가 서 버린다). ⛔ **공개 안전**: 요약 판은 블록의 cwd 를 그대로 보이므로 OSC 7 이
    실 경로(스크래치 임시 경로 · 실 호스트 이름)를 싣지 않게 `__pytmux_report_cwd` 를
    합성 경로로 덮는다 — 프롬프트를 합성값으로 고정하는 머리말과 같은 처방이다.
    """
    import stat as _stat
    root = tempfile.mkdtemp(prefix="pytmux-shot-blocks-")
    demo = os.path.join(root, "webapp")
    os.makedirs(demo)
    scripts = {
        "build.sh": ("#!/bin/sh\n"
                     "for i in $(seq 1 18); do "
                     "printf '[%2d/18] compiling src/module_%02d.c\\n' $i $i; done\n"
                     "echo 'linking webapp ... ok'\n"),
        "test.sh": ("#!/bin/sh\n"
                    "echo 'running 42 tests'\n"
                    "echo 'test_login ............ ok'\n"
                    "echo 'test_logout ........... ok'\n"
                    "echo 'test_upload ........... FAILED'\n"
                    "echo '41 passed, 1 failed'\n"
                    "exit 1\n"),
    }
    for fname, body in scripts.items():
        p = os.path.join(demo, fname)
        with open(p, "w", encoding="utf-8") as f:
            f.write(body)
        os.chmod(p, os.stat(p).st_mode | _stat.S_IXUSR)
    zdot = os.path.join(root, "zdot")
    os.makedirs(zdot)
    integ = os.path.join(_UNIT, "pytmuxlib", "blocks", "shell-integration.sh")
    with open(os.path.join(zdot, ".zshrc"), "w", encoding="utf-8") as f:
        f.write("PROMPT='user@host %1~ %# '\nRPROMPT=''\nunset HISTFILE\n"
                f"source '{integ}'\n"
                "__pytmux_report_cwd() { "
                "__pytmux_osc '7;file://host/home/user/projects/webapp'; }\n"
                f"cd '{demo}'\nclear\nprintf '\\033[3J'\n")
    return zdot


async def _blocks_session(app, pilot):
    """셸 통합 셸로 갈아타고 명령 셋(성공 · 실패 · ls)을 친다 — 블록 네 개(마지막은
    지금 프롬프트)가 생긴다. 갈아타는 줄은 새 셸의 `clear` + `ESC[3J` 로 사라진다."""
    await _type(pilot, f"exec env ZDOTDIR={_blocks_shell_zdot()} zsh")
    await pilot.press("enter")
    await pilot.pause(1.2)
    for cmd in ("./build.sh", "./test.sh", "ls"):
        await _type(pilot, cmd)
        await pilot.press("enter")
        await pilot.pause(0.8)


async def blocks_sticky(app, pilot):
    """블록 스티키 프롬프트 바(pytmux-520) — 위로 굴린 패널 첫 줄에 「지금 보는 출력의
    명령」 띠(`▲ ./build.sh`). 첫 줄이 곧 프롬프트 줄이면 바가 안 서므로 출력 **안**까지만
    굴린다(4줄 — 스크롤백 맨 위는 프롬프트 줄이다)."""
    await _blocks_session(app, pilot)
    app.send_scroll(_aid(app), delta=4)
    await pilot.pause(0.8)


async def blocks_summary(app, pilot):
    """블록 요약 판(`summary` · pytmux-538) — 활성 패널의 블록 목록(표식 · 명령 · cwd)."""
    from pytmuxlib.blocks import clientside
    await _blocks_session(app, pilot)
    clientside.open_summary(app)
    await pilot.pause(0.6)


async def compose_esc(app, pilot):
    # 작성창 ESC 모드(compose_prompt 에서 esc 한 번) — 좌상단 ESC 배지 + 로즈 테두리 +
    # 같은 색 힌트("`:` 명령 · Esc 취소 · 그 외 키 편집 복귀")로 모드 진입을 보여 준다.
    # 시드·IME 는 compose_prompt 와 같게 둬 **평소 상태(41)와 나란히 놓고 차이만** 읽히게
    # 한다. 키 주입(pilot.press) 대신 set_esc_mode 를 직접 부른다 — TextArea 포커스
    # 타이밍에 따라 esc 가 다른 위젯으로 새면 배지가 안 켜진 프레임이 잡힐 수 있다.
    from pytmuxlib.clientscreens import ComposePromptScreen
    app._ime_os = False
    app.ime_show = True
    app.ime_state = "EN"
    seed = ("이 모듈의 공개 API 를 정리해서 사용 예시와\n"
            "함께 README 의 '빠른 시작' 절에 추가해줘")
    app.push_screen(ComposePromptScreen(seed))
    await pilot.pause(0.5)
    app.screen_stack[-1].set_esc_mode(True)
    await pilot.pause(0.4)


async def claude_resume(app, pilot):
    # 리줌 피커(`pytmuxlib/claude/resume` · claude-resume). 실 머신의 세션 경로·제목이
    # 노출되지 않도록 **합성 세션 목록**을 직접 ClaudeResumeScreen 에 넣어 띄운다
    # (실서버 claude_list_sessions 응답 대신). 외형(시각·프로젝트·AI 제목 3열·시안
    # 라운드 보더·[x]·안내줄)은 실제와 동일. mtime 은 결정적 로컬시각으로 고정.
    import time
    from pytmuxlib.claude.resume import screen
    base = time.mktime((2026, 6, 20, 15, 40, 0, 0, 0, -1))
    sessions = [
        {"id": "a1b2c3", "cwd": "/work/web-dashboard", "project": "web-dashboard",
         "title": "리스트 가상 스크롤 성능 개선", "mtime": base - 300},
        {"id": "d4e5f6", "cwd": "/work/api-gateway", "project": "api-gateway",
         "title": "JWT 갱신 레이스 컨디션 수정", "mtime": base - 5400},
        {"id": "071829", "cwd": "/work/pytmux", "project": "pytmux",
         "title": "갤러리 스크린샷 자동 생성기 보강", "mtime": base - 23400},
        {"id": "3a4b5c", "cwd": "/work/notes-cli", "project": "notes-cli",
         "title": "마크다운 내보내기 옵션 추가", "mtime": base - 97200},
    ]
    app.push_screen(screen.ClaudeResumeScreen(sessions))
    await pilot.pause(0.5)


async def p4_changes(app, pilot):
    # 제출 변경목록 뷰(`pytmuxlib/p4changes`). 실 퍼포스 서버·계정·경로가
    # 노출되지 않도록 **합성 CL 목록**을 직접 ChangesScreen 에 넣어 띄운다(실서버
    # p4 changes 응답 대신). 외형(풀스크린·CL/시각/사용자/설명 열·시안 보더)은 동일.
    from pytmuxlib.p4changes import screen
    rows = [
        {"change": "58694", "when": "2026/06/13", "user": "dev",
         "desc": "docs: IMPROVEMENT stale 헤딩 5건 정정"},
        {"change": "58681", "when": "2026/06/13", "user": "dev",
         "desc": "패널 닫기 [x] 버튼 한 칸 위로"},
        {"change": "58672", "when": "2026/06/13", "user": "dev",
         "desc": "원격 중첩 자동 승격 구현 N1~N3"},
        {"change": "58660", "when": "2026/06/13", "user": "dev",
         "desc": "p4changes: 제출 변경목록 풀스크린 뷰"},
        {"change": "58648", "when": "2026/06/12", "user": "dev",
         "desc": "프롬프트 히스토리 재구현"},
    ]
    app.push_screen(screen.ChangesScreen(rows, info={"port": "perforce:1666"}))
    await pilot.pause(0.5)


async def p4_describe(app, pilot):
    # p4changes 목록에서 한 CL 에 Enter → `p4 describe` 상세 팝업(DescribeScreen).
    # 실 퍼포스 서버·계정·클라이언트 경로가 노출되지 않게 request_p4_describe(실서버
    # 호출) 대신 DescribeScreen 을 직접 띄워 **합성 describe 텍스트**(//depot 일반
    # 경로)로 채운다. 외형(목록 위 중앙 모달·이중 보더·@CL 제목·스크롤 본문)은 동일.
    from pytmuxlib.p4changes import screen
    rows = [
        {"change": "58694", "when": "2026/06/13", "user": "dev",
         "desc": "docs: IMPROVEMENT stale 헤딩 5건 정정"},
        {"change": "58681", "when": "2026/06/13", "user": "dev",
         "desc": "패널 닫기 [x] 버튼 한 칸 위로"},
        {"change": "58672", "when": "2026/06/13", "user": "dev",
         "desc": "원격 중첩 자동 승격 구현 N1~N3"},
        {"change": "58660", "when": "2026/06/13", "user": "dev",
         "desc": "p4changes: 제출 변경목록 풀스크린 뷰"},
        {"change": "58648", "when": "2026/06/12", "user": "dev",
         "desc": "프롬프트 히스토리 재구현"},
    ]
    app.push_screen(screen.ChangesScreen(rows, info={"port": "perforce:1666"}))
    await pilot.pause(0.3)
    desc = screen.DescribeScreen("58660")
    app.push_screen(desc)
    await pilot.pause(0.3)
    describe_text = (
        "Change 58660 by dev@dev-ws on 2026/06/13 14:22:07\n"
        "\n"
        "\tp4changes — submitted CL 목록 풀스크린 뷰\n"
        "\n"
        # 줄 길이: 상세 팝업은 탭을 8칸으로 편다(screen._untab · 35 의 ␉ 결함 수정).
        # 종전 줄들은 탭이 ␉ 한 칸이던 때의 길이라 펴면 오른쪽이 잘린다 — 8칸 들여쓰기
        # 뒤로 팝업 본문 폭(90칸 화면에서 73칸) 안에 들게 다시 접었다.
        "\t현재 패널 cwd 의 퍼포스 설정(P4PORT/P4CLIENT) 그대로\n"
        "\t`p4 changes -s submitted` 를 돌려 CL 목록을 풀스크린으로\n"
        "\t띄운다. ↑↓ 스크롤, Enter 로 `p4 describe` 상세, Esc 로 닫기.\n"
        "\t서버측은 cwd 환경에서 subprocess argv 로 실행(셸 미경유)하고\n"
        "\t출력 길이를 상한해 과대 응답을 막는다.\n"
        "\n"
        "Affected files ...\n"
        "\n"
        "... //depot/scripts/pytmux/pytmuxlib/p4changes/__init__.py#1 add\n"
        "... //depot/scripts/pytmux/pytmuxlib/p4changes/screen.py#1 add\n"
        "... //depot/scripts/pytmux/pytmuxlib/p4changes/server.py#1 add\n"
        "... //depot/scripts/pytmux/tests/test_p4_changes.py#1 add\n"
    )
    desc.fill(describe_text, None)
    await pilot.pause(0.5)


async def remote_attach(app, pilot):
    # 원격 pytmux 탭 어태치(remote-attach) — 보는 탭이 원격이면 탭바(활성=분홍 배경)
    # 와 패널 외곽선(분홍)이 로컬과 구분된다(§1.7-a). 실 ssh 페더레이션 없이, 보는
    # 탭이 원격(active+remote)임을 status.windows 에 박아 분홍 렌더를 합성한다 —
    # 외형(분홍 탭/외곽선·노트북 연결부)은 실제와 동일. 실서버 status flush 가
    # windows 를 로컬로 덮을 수 있어(레이스) 캡처 직전 재주입 후 재합성한다.
    app.send_cmd("split", orient="lr")
    await _settle(pilot, app, want_panes=2)
    await _wait_painted(pilot, app)

    def inject():
        app.status.windows = [
            {"index": 0, "name": "main", "active": False, "remote": False,
             "bell": False, "activity": False, "claude_done": False},
            {"index": 1, "name": "⇄remote:cmd", "active": True, "remote": True,
             "bell": False, "activity": False, "claude_done": False},
        ]
        app._update_tabbar()
        app._composite()
    inject()
    await pilot.pause(0.3)
    inject()
    await pilot.pause(0.2)


async def ime_badge(app, pilot):
    # IME 배지(`pytmuxlib/ime`) — 화면 우상단 IME(한/영) 상태 배지. OS 실측 폴링이
    # 캡처 머신의 현재 입력기(영문)로 덮어쓰지 않게 _ime_os=False(폴백 경로)로 두고
    # 한글 모드를 박아 '[한]' 배지를 합성한다. 배지는 client_render 훅이 매 합성 때
    # 우상단 첫 행에 그린다(작지만 확정 표식).
    app._ime_os = False
    app.ime_show = True
    app.ime_state = "한"
    app._composite()
    await pilot.pause(0.4)


async def calendar_big(app, pilot):
    # 큰 달력(숫자가 블록 문자) — 패널이 충분히 크면 자동으로 블록-숫자 달력이 된다.
    # 결정적 기준일을 2026-02-06 으로 고정한다(_calendar_now 훅). 2026-02 는 일요일
    # 시작·28일이라 정확히 4주 → 블록 달력이 표준 SIZE(90×26)에 그대로 들어가(다른 장면과
    # 동일 세로 길이), 6일(금)이 '오늘'로 강조된다. 훅이 없으면(production) 현재 달을 그린다.
    import datetime as _dt
    app._calendar_now = _dt.datetime(2026, 2, 6, 14, 0)
    app.set_calendar(_aid(app), True)
    app._composite()
    await pilot.pause(0.4)


async def confirm_tab_last(app, pilot):
    # 탭이 하나뿐일 때 탭을 닫으면 pytmux 종료 경고 팝업이 뜬다.
    app.confirm_kill_tab()
    await pilot.pause(0.4)


async def restart_check(app, pilot):
    # restart-all 드라이런(restart-check) — 실제로 안 하고 안전 점검 PASS/FAIL 팝업.
    app._show_restart_check_popup({
        "reexec_supported": True, "has_sessions": True, "serialize_ok": True,
        "panes": 3, "panes_with_fd": 3,
        "running_version": "p4:5281", "disk_version": "p4:5290",
    })
    await pilot.pause(0.4)


async def restart_confirm(app, pilot):
    # 드라이런 FAIL → "그래도 재시작?" 재확인 팝업(MANUAL §15.2). 위험 동작이라
    # danger=True(취소 붉은 강조, 기본 취소). 대표 FAIL 메시지로 직접 띄운다.
    msg = "\n".join([
        "드라이런 FAIL — 전체 재시작 안전 점검에서 문제가 있습니다:", "",
        "  [FAIL] 서버 re-exec 지원(POSIX·이벤트루프)",
        "  [FAIL] 패널 master fd 보유 (0/4)",
        "", "그래도 재시작할까요?"])
    app.confirm_popup(msg, action=lambda: None, title="재시작 확인",
                      yes_label="재시작", danger=True)
    await pilot.pause(0.4)


async def token_saver(app, pilot):
    # Claude 설정 팝업(token-saver) — 자동재개·세션종료 토큰화면·권한 오토모드·
    # 프롬프트 단위 클리어·장기 턴/반복 루프 경고 설정행.
    from pytmuxlib.claude import screens
    app.push_screen(screens.ClaudeSaverScreen())
    await pilot.pause(0.5)


async def settings(app, pilot):
    # 통합 설정 화면(:settings / config / preferences / 옵션) — 흩어진 pytmux 설정을 한 곳에.
    # 좌측 카테고리 세로 탭(표시·입력·동작·상태줄·Claude·고급·키) + 우측 전체 설정 목록.
    # 행에서 ←→(또는 클릭) = bool 토글·enum 순환·숫자 증감을 즉시 적용+영속, 문자열은
    # Enter 입력 모달, 링크 행(Claude·기능)은 Enter 로 전용 화면을 연다.
    from pytmuxlib.clientscreens import SettingsScreen
    app.push_screen(SettingsScreen(prefix_key="ctrl+b",
                                   user_bindings={"ctrl+g": "split-h",
                                                  "f5": "restart-check"}))
    await pilot.pause(0.6)


def _demo_now():
    """데모 데이터의 기준 시각 — **굽는 날의 현재 정시**.

    종전엔 2026-06-18 로 못박아 뒀는데, 토큰 팝업은 기간을 **지금 기준 상대**로 묶는다
    (월→주→일→시각). 그래서 데이터가 굳은 채 시간만 흐르면, 6월에 구울 땐 '이번 주
    (W25)' 가 최상위였던 화면이 7월엔 '지난 달(2026-06)' 행이 생긴 화면으로 바뀐다 —
    **UI 는 그대로인데 스크린샷만 낡는** 것이다(사용자 요청 2026-07-16). 굽는 날에
    붙여 두면 언제 다시 구워도 '최근 며칠' 로 나온다.

    정시로 절삭하므로 **같은 시간대에 다시 구우면 결과가 같다**. 날짜가 바뀌면 라벨이
    바뀌는데, 그건 이 데모의 목적(항상 최근)상 의도된 것이다([[스크린샷 stale 감사]]에서
    '데모데이터 노후화' 로 분류하던 잡음이 여기서 사라진다)."""
    import datetime as _dt
    return _dt.datetime.now().replace(minute=0, second=0, microsecond=0)


def _week_reset(base, label="3am"):
    """다음 주간 리셋(다음 월요일)을 /usage 표기로. 기준일과 함께 움직인다."""
    import datetime as _dt
    d = base.date() + _dt.timedelta(days=(7 - base.weekday()) or 7)
    return f"{d.strftime('%b')} {d.day} at {label} (Asia/Seoul)"


def _session_reset(base, hours=2):
    """세션(5h) 리셋 시각을 기준시각 +hours 로. `2pm` 처럼 **고정**해 두면 굽는 시각이
    거기 가까울 때 한도 탭 카운트다운이 `00:04:38` 같이 다 닳은 채 찍힌다(실측) —
    문서 그림으로는 남은 시간이 넉넉히 보여야 뜻이 통한다. 기준에 붙여 항상 ~2시간."""
    h = (base + __import__("datetime").timedelta(hours=hours)).hour
    return f"{h % 12 or 12}{'am' if h < 12 else 'pm'} (Asia/Seoul)"


def _tklog_data():
    """토큰 사용량 팝업용 합성 데이터(2026-06-12 재설계 반영). 공개 저장소에 실제
    사용량이 노출되지 않게 가상의 며칠치 레코드·계정·실측 한도를 만든다. 일별 뷰가
    여러 행으로 차고 요약줄(5h%·주%·~Σ)이 의미 있게 보이도록 구성한다."""
    import datetime as _dt
    # 기준일 = 굽는 날(_demo_now). 여러 날 × 여러 세션을 깔아 기간 트리(주→일)와
    # 세션 목록(탭:패널)이 둘 다 의미있게 차도록 한다.
    base = _demo_now()
    recs = []
    sid = 2100
    # (며칠 전, [(탭, 패널, 토큰), ...]) — 최근일수록 세션이 많다.
    plan = [
        (0,  [(1, 1, 36_100), (3, 4, 16_700), (2, 2, 13_200)]),
        (1,  [(1, 12, 31_900), (1, 12, 22_900), (3, 19, 9_600), (2, 22, 5_900)]),
        (2,  [(1, 12, 6_000), (2, 22, 3_500)]),
        (3,  [(1, 1, 7_200), (3, 4, 4_500)]),
        (6,  [(1, 1, 51_300), (2, 3, 27_800)]),
        (9,  [(1, 1, 64_900), (3, 2, 31_400)]),
        (12, [(1, 1, 58_700), (2, 1, 42_100)]),
        (15, [(1, 1, 33_200)]),
    ]
    for days_ago, sessions in plan:
        day = base - _dt.timedelta(days=days_ago)
        for j, (tab, pane, tok) in enumerate(sessions):
            sid += 1
            t = day - _dt.timedelta(hours=j)
            recs.append({"ts": t.timestamp(), "tab": tab, "pane": pane,
                         "session": sid, "account": "default", "tokens": tok})
    wk = _week_reset(base)
    usage = {"session": {"pct": 38, "reset": _session_reset(base)},
             "week_all": {"pct": 61, "reset": wk},
             "week_sonnet": {"pct": 12, "reset": wk},
             "account": "default"}
    return recs, usage


async def token_log(app, pilot):
    # 토큰 사용량 팝업(기간 뷰) — 노트북 탭(기간/세션/한도/경고/usage/시나리오)+요약줄
    # (5h%·주%·~Σ)+월/주 → 일 → 시각 계층 트리. 2026-06-12 재설계.
    # 가이드 §8.1 그림은 "트리를 펼친" 모습이라야 시간 흐름 계층이 보이므로, 최상위
    # 주 행을 펼치고(→) 그 첫 일 행으로 내려가 시각까지 펼친다(주→일→시각 한 갈래).
    from pytmuxlib.claude import screens
    recs, usage = _tklog_data()
    app.push_screen(screens.TokenLogScreen(recs, usage=usage))
    await pilot.pause(0.4)
    await pilot.press("right")   # 최상위(주) 펼침 → 일 행 노출
    await pilot.pause(0.2)
    await pilot.press("down")    # 첫 일 행으로 이동
    await pilot.press("right")   # 일 → 시각 펼침
    await pilot.pause(0.4)


async def token_log_hour(app, pilot):
    # 토큰 사용량 팝업(시간 뷰) — 재설계의 시그니처: 시각별 세션 5h 한도 누적%를
    # **계단식 가로 막대**(초록/노랑/빨강 임계)로, 옆에 주간(1w%) 숫자 열을 둔다.
    # 권위 /usage 실측을 시각 단위로 조인(hourly_pct/hourly_week_pct). initial_mode=hour.
    import datetime as _dt
    from pytmuxlib.claude import screens
    # 최근 7시간(현재 정시까지) — 기준을 굽는 날에 붙인다(_demo_now). 시각 라벨만
    # 따라 움직이고 아래 수치는 그대로다: 토큰은 **오프셋**으로 계산해(굽는 시각과
    # 무관) 같은 값이 나오게 한다 — 시계 hour 를 곱하면 구울 때마다 숫자가 흔들린다.
    now = _demo_now()
    base = now - _dt.timedelta(hours=6)
    recs, hourly_pct, hourly_week_pct = [], {}, {}
    # 5h 창이 한 번 차오르다 리셋되는 모습: 누적 5h% 가 오르다 6번째 시각에 0 으로 떨어진다.
    series = [(0, 18, 9), (1, 41, 11), (2, 63, 12), (3, 86, 13),
              (4, 97, 14), (5, 22, 15), (6, 49, 16)]
    for off, s5h, swk in series:
        t = base + _dt.timedelta(hours=off)
        key = t.strftime("%Y-%m-%d %H:00")
        recs.append({"ts": t.timestamp(), "tab": 0, "pane": 1, "session": 1,
                     "account": "default", "tokens": 6000 + (9 + off) * 700})
        hourly_pct[key] = s5h
        hourly_week_pct[key] = swk
    usage = {"session": {"pct": 49, "reset": _session_reset(now)},
             "week_all": {"pct": 16, "reset": _week_reset(now)},
             "account": "default"}
    app.push_screen(screens.TokenLogScreen(
        recs, usage=usage, hourly_pct=hourly_pct,
        hourly_week_pct=hourly_week_pct, initial_mode="hour"))
    await pilot.pause(0.5)


async def token_log_limit(app, pilot):
    # 토큰 사용량 팝업(한도 뷰) — /usage 실측 한도 상세(세션 5h·주 전체·주 Sonnet
    # 막대+% 사용+리셋), 현재 창 추정 Σ, 다음 리셋까지 블록-숫자 카운트다운을 한 탭으로
    # 통합(2026-06-17, 옛 별도 usage-view 팝업을 흡수). initial_mode=limit.
    from pytmuxlib.claude import screens
    recs, usage = _tklog_data()
    app.push_screen(screens.TokenLogScreen(
        recs, usage=usage, initial_mode="limit"))
    await pilot.pause(0.5)


async def token_log_session(app, pilot):
    # 토큰 사용량 팝업(세션 뷰) — [p] 로 기간→세션 전환. 행=Claude 세션별 합(대표
    # 탭:패널 라벨)+타임스탬프+토큰. 닫히고 재사용되는 패널 id 대신 안정적 세션 id 로
    # 묶는다(설계 §8). 활성 세션 행은 모델 팔레트 색으로 강조.
    from pytmuxlib.claude import screens
    recs, usage = _tklog_data()
    app.push_screen(screens.TokenLogScreen(recs, usage=usage))
    await pilot.pause(0.3)
    await pilot.press("p")          # 기간 → 세션 뷰
    await pilot.pause(0.5)


async def remote_control(app, pilot):
    # 원격 제어(Remote Control) 정보+토글 팝업 — [r] 로 /rc 주입해 켜고 끈다.
    app.open_remote_control(_aid(app))
    await pilot.pause(0.5)


async def ncd(app, pilot):
    # ncd(Norton Change Directory 풍 디렉토리 트리). 공개 저장소에 실제 파일시스템
    # 경로·디렉토리 이름이 노출되지 않도록, 실서버 nc_list 응답 대신 **합성 트리**
    # (가상의 /home/user/…)를 직접 NcdScreen 에 넣어 띄운다. 기능·외형(DOS 블루 패널·
    # 시안 선택 막대·루트→cwd 펼침·찾기 안내줄)은 실제와 동일하다.
    from pytmuxlib.ncd.screen import NcdScreen
    cwd = "/home/user/projects/webapp"
    chain = [
        ("/", ["/home", "/etc", "/opt", "/usr", "/var"]),
        ("/home", ["/home/user"]),
        ("/home/user", ["/home/user/documents", "/home/user/downloads",
                        "/home/user/projects"]),
        ("/home/user/projects", ["/home/user/projects/api",
                                 "/home/user/projects/cli",
                                 "/home/user/projects/webapp"]),
        ("/home/user/projects/webapp", ["/home/user/projects/webapp/docs",
                                        "/home/user/projects/webapp/src",
                                        "/home/user/projects/webapp/tests"]),
    ]
    app.push_screen(NcdScreen("/", chain=chain, cwd=cwd, dirs=None))
    await pilot.pause(0.6)


def _mdir_msg():
    # mdir(Mdir III 풍 파일 관리자) 합성 목록 — ncd 와 같은 이유로 실제 파일시스템
    # 대신 가상의 /home/user 프로젝트를 쓴다(공개 저장소 PII/경로 노출 방지).
    def e(n, d=False, s=0, m=1750000000, h=False, ro=False, x=False):
        return {"n": n, "d": d, "s": s, "m": m, "h": h, "ro": ro, "x": x}
    return {
        "t": "mdir_list", "path": "/home/user/projects/webapp",
        "entries": [
            e("src", d=True), e("tests", d=True), e("docs", d=True),
            e("assets", d=True), e(".git", d=True, h=True),
            e("app.py", s=48210), e("server.py", s=22045),
            e("README.md", s=3120), e("requirements.txt", s=64),
            e("install.sh", s=812, x=True), e("run.bat", s=120),
            e("tool.exe", s=220400), e("backup.zip", s=1048576),
            e("notes.txt", s=990), e("LICENSE", s=1067, ro=True),
            e(".env", s=33, h=True),
        ],
        "drives": [], "free": 182 * 2**30, "total": 494 * 2**30,
        "nt": False, "over": False, "err": None,
    }


def _mdir_screen():
    from pytmuxlib.mdir import screen
    return screen


async def _mdir_cursor_to(app, pilot, name: str):
    """커서를 이름으로 이동 — 고정 횟수 press 는 정렬이 바뀌면 조용히 딴 항목에
    선다(실제로 그렇게 드리프트했다). 목적 항목을 이름으로 못박는다."""
    v = app.screen._view
    for _ in range(len(v._items)):
        if v._item_name(v._items[v._idx]) == name:
            await pilot.pause(0.3)
            return
        await pilot.press("down")
    raise AssertionError(f"mdir 장면: {name!r} 항목 없음")


async def mdir_main(app, pilot):
    # mdir 메인 — 검정 바탕 다열 리스트·확장자색·상단 Path/Free·하단 집계+정보줄.
    scr = _mdir_screen()
    app.push_screen(scr.MdirScreen(_mdir_msg()))
    await pilot.pause(0.4)
    # 커서를 backup.zip 위로 — 선택막대가 항목색의 반전이라 여기선 자홍 막대다.
    await _mdir_cursor_to(app, pilot, "backup.zip")


async def mdir_delete(app, pilot):
    # mdir 태그 2개 + 삭제 확인 팝업(기본 선택=취소 — Enter 연타로 안 지워짐).
    scr = _mdir_screen()
    app.push_screen(scr.MdirScreen(_mdir_msg()))
    await pilot.pause(0.4)
    await _mdir_cursor_to(app, pilot, "app.py")
    await pilot.press("space", "space")     # app.py·backup.zip 태그(노랑 — 원조처럼 커서가 내려간다)
    await pilot.press("f8")
    await pilot.pause(0.4)


async def mdir_archive(app, pilot):
    # mdir 압축 내부 보기 — Path 줄이 Archive 로 바뀌고 내부 계층(디렉토리 재현).
    scr = _mdir_screen()
    screen = scr.MdirScreen(_mdir_msg())
    app.push_screen(screen)
    await pilot.pause(0.4)
    screen.apply_arc({"t": "mdir_arc",
                      "path": "/home/user/projects/webapp/backup.zip",
                      "err": None,
                      "entries": [
                          {"n": "src/main.py", "d": False, "s": 4210},
                          {"n": "src/util.py", "d": False, "s": 980},
                          {"n": "docs/guide.md", "d": False, "s": 15300},
                          {"n": "README.md", "d": False, "s": 2100}]})
    await pilot.pause(0.4)


async def mdir_tree(app, pilot):
    # mdir F10 → ncd 트리 연동 — 트리에서 고른 디렉토리로 mdir 이 이동한다.
    from pytmuxlib.ncd.screen import NcdScreen
    scr = _mdir_screen()
    app.push_screen(scr.MdirScreen(_mdir_msg()))
    await pilot.pause(0.3)
    cwd = "/home/user/projects/webapp"
    chain = [
        ("/", ["/home", "/etc", "/opt", "/usr"]),
        ("/home", ["/home/user"]),
        ("/home/user", ["/home/user/documents", "/home/user/projects"]),
        ("/home/user/projects", ["/home/user/projects/api",
                                 "/home/user/projects/webapp"]),
    ]
    app.push_screen(NcdScreen("/", chain=chain, cwd=cwd, dirs=None))
    await pilot.pause(0.5)


async def namesync(app, pilot):
    # 이름 동기화 규칙 목록(:namesync) — 합성 규칙 2개로 띄운다.
    from pytmuxlib.claude.namesync import screen as scr
    rules = [
        {"path": "/home/user/projects/webapp", "keyword": "웹앱",
         "host": "host", "os": "posix"},
        {"path": "/home/user/projects/api", "keyword": "API서버",
         "host": "host", "os": "posix"},
    ]
    app.push_screen(scr.NameSyncScreen(rules, host="host", osname="posix",
                                       cwd="/home/user/projects/webapp"))
    await pilot.pause(0.5)


async def usage_panel(app, pilot):
    # 사용량 한도 조회(/usage) — 그림자 세션이 가져온 세션 5h·주 전체·주 Sonnet 한도를
    # 막대 그래프 전용 화면(open_usage_panel)으로 띄운다. 예시 한도 값을 주입.
    _wk = _week_reset(_demo_now())      # 리셋 날짜도 굽는 날 기준(고정일이면 같이 낡는다)
    app.status.usage_limits = {
        "session": {"pct": 38, "reset": _session_reset(_demo_now())},
        "week_all": {"pct": 61, "reset": _wk},
        "week_sonnet": {"pct": 12, "reset": _wk},
        "account": "default",
    }
    app.open_usage_panel()
    await pilot.pause(0.5)


async def usage_view(app, pilot):
    # 사용 한도 팝업(`pytmuxlib/claude/usageview` · usage-view) — 한도 막대(% 우측정렬)+다음
    # 리셋 블록 카운트다운. 예시 한도를 주입한다. 실서버 status flush 가 usage_limits 를
    # None 으로 덮어 1초 틱이 '데이터 없음'으로 재렌더할 수 있으므로(레이스), 캡처 직전
    # 데이터를 다시 박고 화면을 재렌더해 안정적으로 찍는다(usage_panel 의 스냅샷 대응).
    import datetime as _dt
    # 주간 리셋 날짜는 굽는 날 기준(고정일이면 스크린샷만 낡는다). 표기는 이 화면 고유
    # 형식(`%b %d, 12:59pm`)이라 _week_reset 을 안 쓰고 여기서 만든다.
    _b = _demo_now()
    _d = _b.date() + _dt.timedelta(days=(7 - _b.weekday()) or 7)
    _wk = f"{_d.strftime('%b')} {_d.day}, 12:59pm (Asia/Seoul)"
    data = {
        "session": {"pct": 18, "reset": "5:59pm (Asia/Seoul)"},
        "week_all": {"pct": 3, "reset": _wk},
        "week_sonnet": {"pct": 0, "reset": _wk},
        "account": "default",
    }
    app.status.usage_limits = data
    app.status.usage_age_sec = 5
    # popup 모드는 이제 token-log '한도' 탭으로 통합돼(2026-06-17) UsageScreen 을 안
    # 띄운다(그 화면은 38-token-log-limit 에서 다룬다). 이 컷은 그 기능 고유 화면인
    # UsageScreen 자체를 보여주려는 것이므로 직접 띄운다.
    from pytmuxlib.claude.usageview import screen as uvscreen
    app.push_screen(uvscreen.UsageScreen(full=False))
    await pilot.pause(0.4)
    app.status.usage_limits = data
    app.screen_stack[-1]._redraw()
    await pilot.pause(0.2)


# 진짜 Claude Code 한 세션에서 캡처하는 §11 컷 묶음(라이브 — 실제 API 호출).
CLAUDE_OUTPUTS = ["11-claude", "13-perm-mode", "22-claude-real"]


async def _claude_suite_once():
    """진짜 `claude` 한 세션을 운전해 §11 세부 컷 3장을 모두 캡처한다.

    프롬프트 1회로 idle(응답완료)·권한모드 팝업을 찍고, 프롬프트
    2회째의 busy 상태로 처리중(◐) 컷을 찍는다(환영 배너가 위로 밀려 계정
    이름이 안 보이는 상태). 저장 시 _redact_svg 가 이메일 등 PII 를 마스킹한다."""
    srv, task, sock = await server_only()
    app = make_app(sock, {}, "main")

    async def shot(pilot, name):
        app._composite()
        app.refresh()
        await pilot.pause(0.4)
        os.makedirs(OUT_DIR, exist_ok=True)
        p = os.path.join(OUT_DIR, name + ".svg")
        app.save_screenshot(p)
        _redact_svg(p)
        print(f"  ✓ {name}.svg")

    try:
        async with app.run_test(size=(100, 30)) as pilot:
            await _settle(pilot, app, want_panes=1)
            await _wait_painted(pilot, app)
            await _launch_claude(pilot, app)
            aid = _aid(app)
            # ── 프롬프트 1 → 응답완료(idle)
            await _send_prompt(pilot, app, "pytmux 가 무엇인지 두 문장으로 설명해줘")
            await _wait_claude(pilot, app, "idle")
            await pilot.pause(0.6)
            await shot(pilot, "22-claude-real")            # 실제 실행(응답완료)
            # ── 권한모드 선택 팝업(footer 클릭 상당)
            app.open_perm_mode(aid)
            await pilot.pause(0.5)
            await shot(pilot, "13-perm-mode")
            await pilot.press("escape")
            await pilot.pause(0.3)
            # ── 프롬프트 2 → 처리중(busy) 컷(◐ + 스티키 헤더 + 토큰)
            await _send_prompt(pilot, app, "스크롤백은 어떻게 보나요?")
            await _wait_claude(pilot, app, "busy")
            await pilot.pause(1.0)
            await shot(pilot, "11-claude")
    finally:
        await teardown(srv, task, sock)


async def claude_suite(retries=4):
    """라이브 Claude 컷 묶음 생성(실제 API 호출). 일시 오류(529 등)엔 재시도."""
    import shutil
    if not shutil.which("claude"):
        print("  ✗ claude CLI 가 PATH 에 없음 — 실제 Claude Code 가 필요합니다")
        return 1
    print(f"실제 Claude Code 캡처(라이브) → {OUT_DIR}")
    for attempt in range(1, retries + 1):
        try:
            await _claude_suite_once()
            return 0
        except Exception as e:  # noqa: BLE001  일시 오류는 통째로 재시도
            print(f"  … claude-suite 오류({type(e).__name__}: {e}), "
                  f"재시도 {attempt}/{retries}")
    print("  ✗ claude-suite 실패")
    return 1


# 장면: (이름, 설명, 운전함수[, 크기]). 크기 생략 시 SIZE(90×26).
# 큰 달력(블록-숫자)도 표준 SIZE(90×26)에서 그대로 렌더된다: 블록 달력은 패널 높이
# ph≥22 면 뜨는데(render.py nl_big), 26행 터미널의 단일 패널이 이미 그 높이를 준다.
# 따라서 다른 장면과 동일한 세로 길이로 갤러리에 들어간다. 단 2026-02 는 4주(28일)라
# 4주치 높이 기준이며, 5주 달로 기준일을 바꾸면 한 줄 더 필요하니 재확인할 것.
SCENES = [
    ("01-first-run", "첫 실행 — 단일 패널 + 탭바 + 상태줄", first_run),
    ("02-split-lr", "좌우 분할 — 활성 패널 파란 테두리", split_lr),
    ("03-split-nested", "중첩 분할 — ┬┴├┤ 경계", split_nested),
    ("04-zoom", "줌 — 상태줄 Z 표시", zoom),
    ("05-menu", "메뉴(prefix Enter) — 맨 위 풀다운 막대(닫힌 채)", menu),
    ("36-menu-submenu", "메뉴 풀다운 — 'panes' 목록 펼침", menu_submenu),
    ("06-command-prompt", "명령 프롬프트(prefix :) + 고스트 자동완성", command_prompt),
    ("07-kill-pane-prompt", "패널 닫기 — ESC : 명령 프롬프트에 kill-pane 입력", kill_pane_prompt),
    ("52-token-sync-enroll",
     "토큰 동기화 기기 등록 — ESC : 에 claude-token-sync enroll <코드>(합성값)",
     token_sync_enroll, (96, 26)),  # 90칸이면 입력칸이 29칸이라 명령 이름 첫 글자가 밀린다
    ("08-tabs-multi", "탭 여러 개 + 이름변경", tabs_multi),
    ("49-tab-switcher", "탭 스위처(esc Tab) — 원격 분홍·핀 경고색·패널 하위행·항해 키",
     tab_switcher),
    ("09-calendar", "큰 달력 오버레이(cal) — 블록-숫자", calendar_big),
    ("10-confirm-tab", "탭 닫기 확인 박스(탭 2개 이상)", confirm_tab),
    ("14-info-popup", "통합 정보 팝업(캡처·토큰·서버)", info_popup),
    ("15-scrollback", "스크롤백(복사) 모드 — 지난 출력", scrollback),
    ("16-degraded", "네트워크 degraded — 패널 외곽선 빨강", degraded),
    ("17-command-popup", "명령 목록 팝업(? / help) — 카테고리 탭·검색·스크롤", command_popup),
    ("18-clock", "시계 모드 — 큰 블록 시계", clock),
    ("19-confirm-tab-last", "마지막 탭 닫기 — pytmux 종료 경고 팝업", confirm_tab_last),
    ("21-restart-check", "restart-check 드라이런 — 작업보존 재시작 안전점검", restart_check),
    ("26-restart-confirm", "재시작 확인 — 드라이런 FAIL 시 '그래도 재시작?'(기본 취소)", restart_confirm),
    ("23-token-saver", "Claude 설정 팝업(claude-settings) — 세션종료 토큰화면·깨짐완화·자동 «예»·클리어·경고", token_saver),
    ("24-token-log", "토큰 사용량 팝업(일별) — 노트북 탭+요약줄+기간:토큰 표", token_log),
    ("42-token-log-session", "토큰 팝업(세션) — Claude 세션별 합·탭:패널·타임스탬프", token_log_session),
    ("37-token-log-hour", "토큰 팝업(시간) — 시각별 5h 한도 계단식 막대 + 1w% 열", token_log_hour),
    ("38-token-log-limit", "토큰 팝업(한도) — /usage 막대·창Σ·리셋 카운트다운 통합 탭",
     token_log_limit, (90, 34)),    # 모델/컨텍스트+막대+창Σ 아래 블록 카운트다운 시계까지 다 보이게 높게
    ("25-remote-control", "원격 제어 팝업 — [r] 로 /rc 토글", remote_control),
    ("27-ncd", "디렉토리 트리(ncd) — 루트→cwd 펼침·시안 선택 막대·찾기 안내줄", ncd),
    ("43-mdir", "mdir 파일 관리자 — 검정 바탕 다열 리스트·확장자색·집계/정보줄", mdir_main),
    ("44-mdir-delete", "mdir 태그+삭제 확인 팝업 — 대상 목록·기본 선택=취소", mdir_delete),
    ("45-mdir-archive", "mdir 압축 내부 보기 — Archive 경로줄·계층 탐색(읽기전용)", mdir_archive),
    ("46-mdir-tree", "mdir F10=ncd 트리 연동 — 선택 디렉토리로 mdir 이동", mdir_tree),
    ("47-namesync", "이름 동기화 규칙(:namesync) — 디렉토리→이름 규칙 목록", namesync),
    ("29-usage-panel", "사용 한도(/usage) — 세션 5h·주 전체·주 Sonnet 막대 그래프", usage_panel),
    ("30-usage-view", "usage-view 팝업 — 한도 막대(% 우측정렬)+다음 리셋 블록 카운트다운", usage_view),
    ("31-prompt-history", "프롬프트 히스토리 팝업(prompt-history) — 시간순·미리보기 행수", prompt_history),
    ("39-claude-resume", "Claude 세션 리줌 피커(claude-resume) — 시각·프로젝트·AI 제목 3열", claude_resume),
    ("32-p4changes", "submitted CL 목록(p4changes) — 풀스크린·CL/시각/사용자/설명", p4_changes),
    ("35-p4-describe", "p4changes 상세 — CL 에 Enter → p4 describe 팝업(이중 보더·@CL·변경파일)", p4_describe),
    ("33-ime", "IME 한/영 배지(ime-indicator) — 우상단 상태 배지", ime_badge),
    ("34-remote-attach", "원격 pytmux 탭 어태치 — 분홍 탭바·분홍 패널 외곽선", remote_attach),
    ("40-settings", "통합 설정 화면(:settings) — 좌측 카테고리 탭+우측 전체 설정 목록·←→ 값 변경·링크 행", settings),
    ("41-compose-prompt", "프롬프트 작성창(ESC→Insert) — 블록 선택 멀티라인·Enter 전송·Ctrl+A 전체선택", compose_prompt),
    ("48-compose-esc", "작성창 ESC 모드(작성창에서 Esc 한 번) — ESC 배지·로즈 테두리·: 명령/Esc 취소 안내", compose_esc),
    ("50-notice-history", "지나간 알림 이력 팝업(≡N 배지) — 등급 기호·반복 접힘·전문 펼침", notice_history),
    ("53-blocks-sticky", "블록 스티키 프롬프트 바 — 위로 굴린 패널 첫 줄에 ▲ 명령(누르면 그 프롬프트로)", blocks_sticky),
    ("54-blocks-summary", "블록 요약 판(summary) — 블록마다 표식(ok·err)·명령·cwd", blocks_summary),
]
# Claude 컷(11·12·13·20·22)은 결정적 장면이 아니라 진짜 `claude` 한 세션에서 캡처한다
# (claude_suite). 실제 API 호출이라 무인자 전체 생성에선 제외하고, `claude-suite` 또는
# 해당 이름을 지정했을 때만 돈다.
ALL_SCENES = SCENES


def _scene_size(scene):
    return scene[3] if len(scene) > 3 else SIZE


def _is_blank(svg_path):
    """패널 콘텐츠 없이 크롬(탭바·상태줄)만 그려진 빈 프레임인지 판정.

    스크린샷 레이스로 패널이 페인트되기 전 프레임이 잡히면 본문 텍스트가 거의 없어
    SVG 크기가 빈 프레임(크롬만, ~11.4KB)에 수렴한다. 콘텐츠가 있는 프레임은 모두
    14KB 이상이라 크기로 안전하게 가려낸다(장면마다 글리프가 달라 마커 검사보다 견고)."""
    try:
        return os.path.getsize(svg_path) < 13000
    except OSError:
        return True


_HEX_COLOR_RE_FOR_GRAY_CHECK = re.compile(r"#([0-9a-fA-F]{6})\b")

# Rich 가 **모든** 터미널 SVG 껍데기에 항상 박는 macOS 신호등 원 셋(창 장식 — 콘텐츠가
# 아니다). ⛔ 이 셋을 빼지 않으면 `_is_colorless` 가 무의미해진다 — 진짜 NO_COLOR 로
# 무너진 컷도 이 셋만은 그대로 컬러라서(2026-08-17 실측), 빼지 않은 술어는 "컬러 있음"을
# 오판해 매번 통과시킨다(거짓 초록의 원인 그 자체).
_SVG_CHROME_COLORS = {"ff5f57", "febc2e", "28c840"}


def _is_colorless(svg_path):
    """컷이 통째로 무채색(회색조)으로 구워졌는지(pytmux-266).

    `NO_COLOR` 가 걸린 셸에서 돌리면 Textual/Rich 가 색을 버려 rc=0·SVG 도 멀쩡히
    나오는 채로 그림만 흑백이 된다 — `_is_blank` 처럼 크기로는 못 잡는다(빈 프레임이
    아니다). **창 장식 셋을 뺀 뒤** SVG 안의 6자리 hex 색 중 R=G=B 가 아닌 것이 하나라도
    있으면 컬러다. 진짜 무채색 컷은 본문 색이 전부 명도값(`#656565` 류)으로 무너져
    창 장식 셋 말고는 이 술어가 하나도 안 걸린다."""
    try:
        with open(svg_path, encoding="utf-8") as f:
            svg = f.read()
    except OSError:
        return True
    for hexcode in _HEX_COLOR_RE_FOR_GRAY_CHECK.findall(svg):
        if hexcode.lower() in _SVG_CHROME_COLORS:
            continue
        r, g, b = hexcode[0:2], hexcode[2:4], hexcode[4:6]
        if r != g or g != b:
            return False
    return True


import html as _html
import re as _re

from rich.cells import cell_len as _cell_len

_EMAIL_RE = _re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")


_WELCOME_RE = _re.compile(r">Welcome(?:&#160;|\s)back[^<]*</text>")

# 라이브 Claude 컷 전용 — **실제 세션 ID 마스킹**(2026-07-16 발견).
# `/remote-control` 이 켜지면 Claude 가 화면에 계정의 실 세션 링크를 띄운다:
#   `/remote-control is active · Continue here, on your phone, or at`
#   `https://claude.ai/code/session_01AceZ51rJmRUujVpXz5zS8n`
# 이 ID 가 그대로 구워져 **공개 사이트·위키에 이미 올라가 있었다**(11-claude, CL 61678).
# grep 게이트가 못 잡은 이유: 굽기(_bake_glyphs) 후엔 글자가 path 라 텍스트 검색이
# 무력하다 — 그래서 굽기 **이전**인 여기서 잡아야 한다. 도메인(claude.ai/code)은 제품
# 공개 URL 이라 남기고 **ID 만** 같은 길이의 자리표시자로 바꾼다(폭·줄바꿈 보존).
_SESSION_ID_RE = _re.compile(r"(session_)([A-Za-z0-9_-]{8,})")
_SESSION_ID_FILL = "01ExampleSessionIdXXXXXXXXXXXXXXXXXXXXXXXX"


def _mask_session_id(m):
    real = m.group(2)
    return m.group(1) + (_SESSION_ID_FILL * 2)[:len(real)]

# 실제 로그인 사용자명·호스트명(셸 프롬프트 `user@host`·상태줄 `ssh:host`·`/Users/<user>`
# 경로)이 공개 이미지에 베이킹돼 내부 환경이 노출되지 않도록 마스킹한다. 현재 실행 환경에서
# 동적으로 읽어 스크립트에 PII 를 하드코딩하지 않는다(다른 머신에서 돌리면 그 머신 값으로
# 자동 적용). textLength 가 폭을 유지하므로 길이 차이는 자간으로 흡수된다.
_REAL_USER = _getpass.getuser()
_REAL_HOST = _socket.gethostname()
_REAL_HOST_SHORT = _REAL_HOST.split(".")[0]
# Perforce depot 클라이언트 루트(공개 SVG 안전망 M3). 사용자명으로 구성되므로 동적 산출.
_DEPOT_ROOT = f"//{_REAL_USER}/"

# 상태줄 host 런(우측 `ssh:host`)은 host/clock/date 가 한 블록으로 **우측 정렬**되므로,
# 실 호스트명이 짧으면 host 가 시계 바로 왼쪽에 붙는다. 그런데 _redact_svg 의 사후
# 문자열치환(긴 실호스트명→"host")은 host 런만 줄이고 뒤따르는 시계/날짜 런의 절대 x 는
# 그대로 둬서(host 와 clock 은 색이 달라 별개 <text>·별개 베이킹 런) 둘 사이에 가짜 간격이
# 생긴다 — 실제 앱에선 없는 거리다. 해결: 렌더 시점부터 마스킹된 짧은 이름("host")을 쓰도록
# socket.gethostname 을 패치해 레이아웃이 처음부터 짧은 host 를 시계 옆에 우측정렬하게 한다
# (셸 프롬프트 `user@host`·홈경로 등 **패널 내용**은 실셸 출력이라 _REAL_* 사후치환 유지 —
# 이쪽은 같은 색 연속 런이라 reflow 돼 간격이 안 생긴다). _REAL_* 캡처 이후에 패치한다.
_socket.gethostname = lambda: "host"


# Rich 의 export_svg 는 <text> 의 textLength 를 cell_len 이 아닌 len(글자수) 로 계산하는
# 버그가 있어(rich/console.py: `textLength=char_width * len(text)`), 한글 등 와이드(2칸)
# 문자가 절반 폭으로 압축돼 자간이 좁아지고 글자가 겹쳐 보인다. textLength 만 cell_len 기준
# 으로 늘려도 폭은 맞지만, SVG 기본 lengthAdjust="spacing" 은 그 늘림량을 글리프 사이마다
# 균등 분배한다 — 임베드 폰트의 CJK 글리프 advance 가 ASCII 의 정확히 2배가 아니라서, 한
# <text> 가 좁은(ASCII)·넓은(CJK) 문자를 섞고 있으면 CJK 가 많은 줄일수록 앞쪽 ASCII 구간
# 이 옆으로 밀려 열 정렬이 흐트러진다(명령목록 "이름  설명" 표의 설명 열이 행마다 어긋남).
#
# 해결: 폭이 같은 문자끼리의 최대 런(narrow|wide)으로 <text> 를 쪼개고, 각 런을 자신의 셀
# x 위치에 textLength=런셀수×셀폭 으로 다시 배치한다. 런 내부는 글리프 폭이 균일해 spacing
# 분배가 고르고, 각 런의 시작 x 가 셀 그리드에 고정돼 열이 정확히 맞는다.
# 한글 폴백 폰트: 임베드된 Fira Code 에는 한글 글리프가 없어, 뷰어가 generic
# `monospace` 의 시스템 CJK 폴백(보통 좌우로 널찍한 fullwidth 고딕)으로 한글을 그린다.
# 체인에 macOS·iOS 기본 한글 폰트(Apple SD Gothic Neo)를 끼워넣으면 그 기기에서
# 익숙한 모양으로 렌더된다(타 OS 는 그대로 monospace 폴백). 폭은 textLength 가
# 강제하므로 어떤 폰트로 떨어지든 셀 정렬은 유지된다.
_FONT_FAMILY_RE = _re.compile(r'font-family:\s*Fira Code,\s*monospace')
_FONT_FAMILY_NEW = 'font-family: Fira Code, "Apple SD Gothic Neo", monospace'

_TEXT_RE = _re.compile(r'<text\b([^>]*)>([^<]*)</text>')
_X_RE = _re.compile(r'\bx="([0-9.]+)"')
_TL_RE = _re.compile(r'\btextLength="([0-9.]+)"')


def _svg_escape(s):
    return (s.replace("&", "&amp;").replace("<", "&lt;")
             .replace(">", "&gt;").replace("\xa0", "&#160;"))


def _fix_cjk_textlength(svg):
    """와이드 문자가 섞인 <text> 를 폭-동질 런으로 쪼개 셀 그리드에 다시 정렬한다.

    멱등: 이미 처리된 와이드 런(lengthAdjust="spacingAndGlyphs" 보유)은 건너뛴다.
    다시 돌리면 cell_w 를 textLength/n 으로 오산해 textLength 가 배로 부푼다."""

    def repl(m):
        attrs, content = m.group(1), m.group(2)
        if "spacingAndGlyphs" in attrs:
            return m.group(0)            # 이미 처리된 와이드 런 → 그대로(멱등)
        xm = _X_RE.search(attrs)
        tlm = _TL_RE.search(attrs)
        if not xm or not tlm:
            return m.group(0)            # x/textLength 없음 → 그대로
        text = _html.unescape(content)
        n = len(text)
        cells = _cell_len(text)
        if n == 0 or cells == 0 or cells == n:
            return m.group(0)            # 와이드 문자 없음 → 그대로
        line_x = float(xm.group(1))
        cell_w = float(tlm.group(1)) / n  # 셀당 px (Rich 의 모노스페이스 char_width)
        # 폭(1|2)이 같은 문자끼리 최대 런으로 묶는다(0폭 결합문자는 narrow 로 흡수).
        runs, cur, cur_wide = [], [], None
        for ch in text:
            wide = _cell_len(ch) >= 2
            if cur and wide != cur_wide:
                runs.append((cur_wide, "".join(cur)))
                cur = []
            cur.append(ch)
            cur_wide = wide
        if cur:
            runs.append((cur_wide, "".join(cur)))
        out, col = [], 0
        for wide, seg in runs:
            seg_cells = _cell_len(seg)
            seg_x = line_x + col * cell_w
            seg_attrs = _TL_RE.sub(f'textLength="{seg_cells * cell_w:g}"',
                                   _X_RE.sub(f'x="{seg_x:g}"', attrs))
            # 와이드 런은 글리프 advance 가 2셀보다 좁다 — spacing 으로 늘리면 글자
            # 사이가 벌어지므로 spacingAndGlyphs 로 글리프 자체를 셀에 맞춰 늘인다
            # (ASCII narrow 런은 이미 모노스페이스라 기본 spacing 으로 충분).
            if wide:
                seg_attrs += ' lengthAdjust="spacingAndGlyphs"'
            out.append(f"<text{seg_attrs}>{_svg_escape(seg)}</text>")
            col += seg_cells
        return "".join(out)

    return _TEXT_RE.sub(repl, svg)


# ---------- <text> → 폰트 비의존 벡터/도형 굽기 ----------
# README 스크린샷 SVG 는 GitHub 에서 <img> 로 삽입돼 "이미지 보안 모드"로 렌더된다. 이
# 모드는 @font-face(CDN url() 이든 base64 임베드든)를 적용하지 않아, 무엇을 해도 글자가
# 뷰어의 generic monospace 로 폴백한다 → 박스선 끊김·블록문자 행간 갭·자간 왜곡·한글 두부.
# 폰트 임베드로는 못 고친다. 견고한 해법은 글자를 폰트 비의존 벡터로 굽는 것이다
# ([[svg-text-cjk-breaks-bake-paths]] 의 한글 path 굽기를 전 글자로 확장):
#   ① 박스드로잉·블록·음영(U+2500–259F) → 셀 격자에서 계산한 도형(line/rect). 폰트
#      글리프는 em(=font-size 20px) 높이라 row pitch 24.4px 를 못 채워 세로 갭이 남는다
#      → 도형만이 셀을 정확히 채우고(블록) 선을 셀 경계까지 이어붙인다(박스선).
#   ② ASCII·숫자·기호 등 narrow 글자 → Fira Code 글리프 path. Fira advance(≈0.615em)가
#      셀폭(12.2px)과 거의 같아 셀 원점 좌측정렬만으로 모노스페이스 격자가 보존된다.
#   ③ CJK(2칸) → Apple SD Gothic Neo 글리프 path. 단 2 셀(24.4px)에 억지로 늘리지 않고
#      (옛 가로 stretch ×1.41 제거) 자연 폭 그대로 2셀 박스 가운데 배치한다.
# 폰트에 없는 글리프(이모지 ✅ 등)나 fontTools/폰트 부재(비 macOS) 시엔 굽지 않고 <text>
# 로 남겨 font-family 폴백에 맡긴다. macOS 로컬 생성이 권위.
_CJK_TTC = "/System/Library/Fonts/AppleSDGothicNeo.ttc"
_CJK_FACE = {"regular": 0, "bold": 6}
_CJK_FILL = 0.90        # CJK 글리프가 2셀 박스에서 채우는 폭 비율(균등 확대·뚱뚱X·갭X)
_SYM_TTF = "/System/Library/Fonts/Apple Symbols.ttf"  # Fira 에 없는 기호(▸ ⚙ 등) 폴백
_MENLO_TTC = "/System/Library/Fonts/Menlo.ttc"        # ❯ ✻ ✕ 등 추가 폴백
_MENLO_FACE = {"regular": 0, "bold": 1}
_FIRA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fonts")
_FIRA_TTF = {"regular": os.path.join(_FIRA_DIR, "FiraCode-Regular.ttf"),
             "bold": os.path.join(_FIRA_DIR, "FiraCode-Bold.ttf")}
_CLASS_CSS_RE = _re.compile(r"\.(terminal-\d+-r\d+)\s*\{([^}]*)\}")
_MATRIX_FS_RE = _re.compile(r"-matrix\s*\{[^}]*?font-size:\s*([\d.]+)")
_CSS_FILL_RE = _re.compile(r"fill:\s*([^;]+)")
_CLASS_RE = _re.compile(r'\bclass="([^"]*)"')
_Y_RE = _re.compile(r'\by="([0-9.]+)"')
_CLIP_RE = _re.compile(r'\bclip-path="([^"]*)"')
_CLIPDEF_RE = _re.compile(
    r'<clipPath id="([^"]*-line-\d+)">\s*<rect x="0" y="([0-9.]+)"'
    r' width="\d+" height="([0-9.]+)"')
_bake_font_cache = {}


def _bake_font(kind, weight):
    """('fira'|'cjk', 'regular'|'bold') 의 폰트 정보 dict 또는 None(부재/미설치)."""
    key = (kind, weight)
    if key in _bake_font_cache:
        return _bake_font_cache[key]
    info = None
    try:
        from fontTools.ttLib import TTFont, TTCollection
        from fontTools.pens.svgPathPen import SVGPathPen
        if kind == "cjk":
            f = TTCollection(_CJK_TTC).fonts[_CJK_FACE[weight]]
        elif kind == "sym":
            f = TTFont(_SYM_TTF)                       # Apple Symbols(weight 무관)
        elif kind == "menlo":
            f = TTCollection(_MENLO_TTC).fonts[_MENLO_FACE[weight]]
        else:
            f = TTFont(_FIRA_TTF[weight])
        info = {
            "cmap": f.getBestCmap(),
            "glyphset": f.getGlyphSet(),
            "hmtx": f["hmtx"].metrics,
            "upm": f["head"].unitsPerEm,
            "pen": SVGPathPen,
        }
    except Exception:                                 # noqa: BLE001 (폰트/툴 부재)
        info = None
    _bake_font_cache[key] = info
    return info


def _glyph_path(kind, ch, weight, x, y, fsize, fill, *,
                center_in=None, cell_top=None, pitch=None):
    """글리프 외곽선을 <path> 로. 폰트/글리프 부재 시 None, 빈 글리프(공백) 시 ''.

    center_in 이 주어지면(=박스폭 px, CJK 2칸) 글리프를 가로 stretch(=뚱뚱) 없이 균등
    확대해 박스 폭의 _CJK_FILL 만큼을 채우고(advance 기준 → 음절 간격 균일) 가로 가운데
    배치한다. cell_top·pitch 도 주면 ink bbox(ymin..ymax)를 셀에 세로 가운데 정렬한다
    (ASCII 베이스라인에 앵커하면 균등 확대된 한글 윗부분이 셀 top 을 넘어 잘림). 아니면
    셀 원점 좌측정렬·ASCII 베이스라인(narrow)."""
    info = _bake_font(kind, weight)
    if info is None:
        return None
    gn = info["cmap"].get(ord(ch))
    if gn is None:
        return None
    s = fsize / info["upm"]
    pen = info["pen"](info["glyphset"])
    info["glyphset"][gn].draw(pen)
    d = pen.getCommands()
    if not d:
        return ""                                     # 공백 등 빈 path
    adv0 = info["hmtx"][gn][0] * s
    if center_in is not None and adv0 > 0:
        s *= _CJK_FILL * center_in / adv0             # 균등 확대(가로·세로 동일)
        x += max(0.0, (center_in - info["hmtx"][gn][0] * s) / 2.0)
        if cell_top is not None and pitch is not None:
            from fontTools.pens.boundsPen import BoundsPen
            bp = BoundsPen(info["glyphset"])
            info["glyphset"][gn].draw(bp)
            if bp.bounds:
                _, ymn, _, ymx = bp.bounds
                y = cell_top + (pitch - (ymx - ymn) * s) / 2.0 + ymx * s
    fa = f' fill="{fill}"' if fill else ""
    return (f'<path{fa} transform="translate({x:g} {y:g}) '
            f'scale({s:g} {-s:g})" d="{d}"/>')


# 박스드로잉·블록·음영 도형. 셀=(x0,top)~(x0+w, top+h). 박스선은 셀 경계까지 그어 인접
# 셀과 이어지게(butt cap), 블록은 인접 셀로 EPS 만큼 겹쳐 안티에일리어싱 실선 틈을 없앤다.
_LT = 1.8       # light 선 두께
_DOFF = 1.7     # double 선 중심 간 ±오프셋
_BLK_EPS = 0.8  # 블록 채움 겹침(인접 셀로 번져 AA 이음선 제거)


def _box_block(o, x0, top, w, h, fill):
    """U+2500–259F 한 글자를 도형 SVG 로(미지원 시 None → 폰트 path 폴백)."""
    c = fill or "#000000"
    r, b = x0 + w, top + h                            # right, bottom
    cx, cy = x0 + w / 2, top + h / 2
    E = _BLK_EPS

    def ln(d):                                        # 선(박스드로잉)
        return f'<path d="{d}" stroke="{c}" stroke-width="{_LT:g}" fill="none"/>'

    def rc(x, yy, ww, hh, op=None):                   # 채움(블록/음영)
        o2 = f' fill-opacity="{op}"' if op is not None else ""
        return f'<rect x="{x:g}" y="{yy:g}" width="{ww:g}" height="{hh:g}" fill="{c}"{o2}/>'

    # ----- 박스드로잉(light) -----
    if o == 0x2500:  # ─
        return ln(f"M{x0:g},{cy:g} H{r:g}")
    if o == 0x2502:  # │
        return ln(f"M{cx:g},{top:g} V{b:g}")
    if o == 0x250C:  # ┌
        return ln(f"M{cx:g},{b:g} L{cx:g},{cy:g} L{r:g},{cy:g}")
    if o == 0x2510:  # ┐
        return ln(f"M{cx:g},{b:g} L{cx:g},{cy:g} L{x0:g},{cy:g}")
    if o == 0x2514:  # └
        return ln(f"M{cx:g},{top:g} L{cx:g},{cy:g} L{r:g},{cy:g}")
    if o == 0x2518:  # ┘
        return ln(f"M{cx:g},{top:g} L{cx:g},{cy:g} L{x0:g},{cy:g}")
    if o == 0x251C:  # ├
        return ln(f"M{cx:g},{top:g} V{b:g} M{cx:g},{cy:g} H{r:g}")
    if o == 0x2524:  # ┤
        return ln(f"M{cx:g},{top:g} V{b:g} M{x0:g},{cy:g} H{cx:g}")
    if o == 0x252C:  # ┬
        return ln(f"M{x0:g},{cy:g} H{r:g} M{cx:g},{cy:g} V{b:g}")
    if o == 0x2534:  # ┴
        return ln(f"M{x0:g},{cy:g} H{r:g} M{cx:g},{top:g} V{cy:g}")
    if o == 0x253C:  # ┼
        return ln(f"M{x0:g},{cy:g} H{r:g} M{cx:g},{top:g} V{b:g}")
    # 둥근 모서리(arc). 반지름 rr.
    rr = min(w, h) * 0.45
    if o == 0x256D:  # ╭ down+right
        return ln(f"M{cx:g},{b:g} L{cx:g},{cy + rr:g} Q{cx:g},{cy:g} "
                  f"{cx + rr:g},{cy:g} L{r:g},{cy:g}")
    if o == 0x256E:  # ╮ down+left
        return ln(f"M{cx:g},{b:g} L{cx:g},{cy + rr:g} Q{cx:g},{cy:g} "
                  f"{cx - rr:g},{cy:g} L{x0:g},{cy:g}")
    if o == 0x2570:  # ╰ up+right
        return ln(f"M{cx:g},{top:g} L{cx:g},{cy - rr:g} Q{cx:g},{cy:g} "
                  f"{cx + rr:g},{cy:g} L{r:g},{cy:g}")
    if o == 0x256F:  # ╯ up+left
        return ln(f"M{cx:g},{top:g} L{cx:g},{cy - rr:g} Q{cx:g},{cy:g} "
                  f"{cx - rr:g},{cy:g} L{x0:g},{cy:g}")
    # ----- 박스드로잉(double) -----
    d = _DOFF
    if o == 0x2550:  # ═
        return (ln(f"M{x0:g},{cy - d:g} H{r:g}") + ln(f"M{x0:g},{cy + d:g} H{r:g}"))
    if o == 0x2551:  # ║
        return (ln(f"M{cx - d:g},{top:g} V{b:g}") + ln(f"M{cx + d:g},{top:g} V{b:g}"))
    if o == 0x2554:  # ╔ down+right
        return (ln(f"M{cx - d:g},{b:g} L{cx - d:g},{cy - d:g} L{r:g},{cy - d:g}")
                + ln(f"M{cx + d:g},{b:g} L{cx + d:g},{cy + d:g} L{r:g},{cy + d:g}"))
    if o == 0x2557:  # ╗ down+left
        return (ln(f"M{cx + d:g},{b:g} L{cx + d:g},{cy - d:g} L{x0:g},{cy - d:g}")
                + ln(f"M{cx - d:g},{b:g} L{cx - d:g},{cy + d:g} L{x0:g},{cy + d:g}"))
    if o == 0x255A:  # ╚ up+right
        return (ln(f"M{cx - d:g},{top:g} L{cx - d:g},{cy + d:g} L{r:g},{cy + d:g}")
                + ln(f"M{cx + d:g},{top:g} L{cx + d:g},{cy - d:g} L{r:g},{cy - d:g}"))
    if o == 0x255D:  # ╝ up+left
        return (ln(f"M{cx + d:g},{top:g} L{cx + d:g},{cy + d:g} L{x0:g},{cy + d:g}")
                + ln(f"M{cx - d:g},{top:g} L{cx - d:g},{cy - d:g} L{x0:g},{cy - d:g}"))
    # ----- 블록(채움) -----
    if o == 0x2588:  # █ full
        return rc(x0, top, w + E, h + E)
    if o == 0x2580:  # ▀ upper half
        return rc(x0, top, w + E, h / 2 + E)
    if o == 0x2584:  # ▄ lower half
        return rc(x0, cy, w + E, h / 2 + E)
    if o == 0x2590:  # ▐ right half
        return rc(cx, top, w / 2 + E, h + E)
    # 좌측 8분할(▏▎▍▌▋▊▉ = 1/8..7/8)
    _LEFT = {0x258F: 1, 0x258E: 2, 0x258D: 3, 0x258C: 4,
             0x258B: 5, 0x258A: 6, 0x2589: 7}
    if o in _LEFT:
        return rc(x0, top, w * _LEFT[o] / 8 + E, h + E)
    # 하단 8분할(▁▂▃▄▅▆▇ = 1/8..7/8, 셀 아래쪽 정렬)
    _LOW = {0x2581: 1, 0x2582: 2, 0x2583: 3, 0x2584: 4,
            0x2585: 5, 0x2586: 6, 0x2587: 7}
    if o in _LOW:
        fr = _LOW[o] / 8
        return rc(x0, b - h * fr, w + E, h * fr + E)
    # 상단 8분할(▔ = 1/8, 셀 위쪽 정렬)
    if o == 0x2594:  # ▔ upper 1/8
        return rc(x0, top, w + E, h / 8 + E)
    if o == 0x2595:  # ▕ right 1/8
        return rc(r - w / 8, top, w / 8 + E, h + E)
    # 음영(░▒▓ = 25%/50%/75% 불투명 채움 근사)
    _SHADE = {0x2591: 0.25, 0x2592: 0.5, 0x2593: 0.75}
    if o in _SHADE:
        return rc(x0, top, w + E, h + E, op=_SHADE[o])
    # 사분면
    if o == 0x2598:  # ▘ UL
        return rc(x0, top, w / 2 + E, h / 2 + E)
    if o == 0x259D:  # ▝ UR
        return rc(cx, top, w / 2 + E, h / 2 + E)
    if o == 0x2596:  # ▖ LL
        return rc(x0, cy, w / 2 + E, h / 2 + E)
    if o == 0x2597:  # ▗ LR
        return rc(cx, cy, w / 2 + E, h / 2 + E)
    if o == 0x259B:  # ▛ UL+UR+LL
        return rc(x0, top, w + E, h / 2 + E) + rc(x0, cy, w / 2 + E, h / 2 + E)
    if o == 0x259C:  # ▜ UL+UR+LR
        return rc(x0, top, w + E, h / 2 + E) + rc(cx, cy, w / 2 + E, h / 2 + E)
    if o == 0x2599:  # ▙ UL+LL+LR
        return rc(x0, top, w / 2 + E, h + E) + rc(cx, cy, w / 2 + E, h / 2 + E)
    if o == 0x259F:  # ▟ UR+LL+LR
        return rc(cx, top, w / 2 + E, h + E) + rc(x0, cy, w / 2 + E, h / 2 + E)
    return None


def _bake_glyphs(svg):
    """모든 <text> 를 폰트 비의존 벡터/도형으로 굽는다(불가 글자는 <text> 유지).

    ① U+2500–259F → 도형  ② narrow → Fira Code path  ③ CJK(2칸) → ASDGN path(가운데).
    멱등: 이미 <path>/<rect> 로 구워진 SVG 엔 남은 <text> 만 다시 처리된다."""
    fsm = _MATRIX_FS_RE.search(svg)
    if not fsm:
        return svg
    fsize = float(fsm.group(1))
    weight_of, fill_of = {}, {}
    for cls, css in _CLASS_CSS_RE.findall(svg):
        weight_of[cls] = ("bold" if ("bold" in css or "font-weight: 7" in css)
                          else "regular")
        fm = _CSS_FILL_RE.search(css)
        if fm:
            fill_of[cls] = fm.group(1).strip()
    # clip id → (셀 top, 셀 높이). row pitch 는 연속 라인 top 차로 구한다.
    clip_top = {}
    rects = []
    for cid, ry, rh in _CLIPDEF_RE.findall(svg):
        clip_top[cid] = float(ry)
        rects.append(float(ry))
    rects.sort()
    pitch = (rects[1] - rects[0]) if len(rects) >= 2 else fsize * 1.22
    # 셀폭: textLength/cell_len 의 최빈값(보통 12.2 = 0.61em).
    cw_votes = {}
    for am, content in ((m.group(1), m.group(2)) for m in _TEXT_RE.finditer(svg)):
        tlm = _TL_RE.search(am)
        if not tlm:
            continue
        n = _cell_len(_html.unescape(content))
        if n:
            cw = round(float(tlm.group(1)) / n, 3)
            cw_votes[cw] = cw_votes.get(cw, 0) + 1
    cell_w = max(cw_votes, key=cw_votes.get) if cw_votes else fsize * 0.61
    ascent = fsize * 0.925                             # baseline - 셀top(폰트20→18.5)

    def repl(m):
        attrs, content = m.group(1), m.group(2)
        text = _html.unescape(content)
        xm = _X_RE.search(attrs)
        ym = _Y_RE.search(attrs)
        clsm = _CLASS_RE.search(attrs)
        if not (xm and ym and clsm) or not text:
            return m.group(0)
        x, y, cls = float(xm.group(1)), float(ym.group(1)), clsm.group(1)
        weight = weight_of.get(cls, "regular")
        fill = fill_of.get(cls)
        clipm = _CLIP_RE.search(attrs)
        clip = clipm.group(1) if clipm else None
        top = None
        if clip:
            cid = clip[clip.find("#") + 1:].rstrip(")")
            top = clip_top.get(cid)
        if top is None:
            top = y - ascent
        out, col = [], 0
        for ch in text:
            cells = _cell_len(ch)
            if cells <= 0:
                continue                              # 0폭 결합문자 → 건너뜀
            cx0 = x + col * cell_w
            col += cells
            o = ord(ch)
            frag = None
            if ch == " ":
                frag = ""
            elif cells >= 2:                          # ③ CJK
                frag = _glyph_path("cjk", ch, weight, cx0, y, fsize, fill,
                                   center_in=cells * cell_w,
                                   cell_top=top, pitch=pitch)
            elif 0x2500 <= o <= 0x259F:               # ① 도형
                frag = _box_block(o, cx0, top, cell_w, pitch, fill)
            if frag is None and cells < 2:            # ② narrow → Fira → 기호 폴백
                for _k in ("fira", "sym", "menlo"):   # Fira 에 없는 기호(▸ ⚙ ❯ 등)
                    frag = _glyph_path(_k, ch, weight, cx0, y, fsize, fill)
                    if frag is not None:
                        break
            if frag is None:                          # 못 구움 → <text> 유지(폴백)
                frag = (f'<text class="{cls}" x="{cx0:g}" y="{y:g}" '
                        f'textLength="{cells * cell_w:g}" '
                        f'lengthAdjust="spacingAndGlyphs">'
                        f'{_svg_escape(ch)}</text>')
            out.append(frag)
        # per-line clip 은 붙이지 않는다: 굽힌 글리프·도형은 셀 크기로 그려져 행을 넘지
        # 않고, 블록은 인접 셀로 EPS 만큼 일부러 번지게 해 AA 이음선을 없앤다(per-line
        # clip 은 그 번짐을 0.25px 로 잘라 세로 이음선을 남긴다). 바깥 경계는 상위
        # clip-terminal <g> 가 처리하므로 넘침 위험 없다.
        return "".join(out)

    return _TEXT_RE.sub(repl, svg)


def _postprocess_cjk(svg):
    """한글 렌더 후처리(멱등): font-family 폴백 → 자간 보정 → path 굽기.

    Rich/Textual SVG 면 어떤 생성 경로(매뉴얼 컷·기능 패키지 옆 screenshot.svg)든 동일하게
    적용 가능하다. 이미 처리된 SVG 에 다시 돌려도 결과가 같다."""
    svg = _FONT_FAMILY_RE.sub(_FONT_FAMILY_NEW, svg)
    svg = _fix_cjk_textlength(svg)
    svg = _bake_glyphs(svg)
    return svg


def _redact_svg(path):
    """저장한 SVG 의 PII 마스킹 + 한글 자간(textLength) 보정.

    PII: 실제 `claude` 실행 화면에는 로그인 계정 이메일이 환영 배너·상태줄에, 사용자 이름이
    "Welcome back <이름>!" 배너에 뜬다. 공개 저장소에 커밋되는 이미지라 이메일은
    user@example.com 으로, 환영 이름은 "Welcome back!" 으로 마스킹한다(다른 텍스트는
    그대로). textLength 속성이 있어 폭은 유지된다.

    자간: Rich 의 와이드 문자 textLength 버그를 _fix_cjk_textlength 로 교정한다.

    한글 폰트: ① font-family 체인에 Apple SD Gothic Neo 를 끼우고(_FONT_FAMILY_RE),
    ② CJK <text> 는 _bake_cjk_paths 가 글리프 외곽선 path 로 구워 뷰어 폰트 의존을
    없앤다(폰트에 없는 ✅ 등·비 macOS 환경에선 굽지 않고 ①폴백에 맡긴다)."""
    try:
        with open(path, encoding="utf-8") as f:
            svg = f.read()
    except OSError:
        return
    new = _EMAIL_RE.sub("user@example.com", svg)
    new = _WELCOME_RE.sub(">Welcome&#160;back!</text>", new)
    new = _SESSION_ID_RE.sub(_mask_session_id, new)   # /remote-control 실 세션 링크
    # 실제 사용자명/호스트명 마스킹(셸 프롬프트·상태줄·홈경로). full 호스트→short 순서로
    # 치환해 잔여 `.local` 이 남지 않게 한다.
    for _real, _repl in ((_REAL_HOST, "host"), (_REAL_HOST_SHORT, "host"),
                         (_REAL_USER, "user")):
        if _real and _real not in ("host", "user"):
            new = new.replace(_real, _repl)
    # 안전망(보안검수 2026-07-03 M3): 고정 PII 외 내부 인프라 문자열도 마스킹한다.
    # 리댁션은 _bake_glyphs 로 벡터 path(=grep 불가)로 굳기 **이전**의 <text> 단계이므로,
    # 실데이터 장면이 이 토큰들을 실으면 여기서만 잡을 수 있다. 현 장면은 합성 픽스처라
    # 실효과 0(토큰 부재→파일 무변경) 이지만 미래 재생성·실데이터 유입 대비 심층방어다.
    # ⚠️ 그래도 근본 방어는 아니다: baked SVG 는 텍스트 검색이 무력하므로, p4/원격/경로가
    # 보이는 공개 장면은 **배포 전 실제 렌더 육안 확인**이 필수다(합성 데이터 전용 권장).
    for _real, _repl in ((_DEPOT_ROOT, "//depot/"), ("office1", "host"),
                         ("surface-office", "host"), ("playground", "workspace")):
        new = new.replace(_real, _repl)
    new = _postprocess_cjk(new)
    if new != svg:
        with open(path, "w", encoding="utf-8") as f:
            f.write(new)


async def _one_shot(name, desc, drive, path, size=SIZE):
    srv, task, sock = await server_only()
    app = make_app(sock, {}, "main")
    try:
        async with app.run_test(size=size) as pilot:
            await _settle(pilot, app, want_panes=1)
            await _wait_painted(pilot, app)      # 초기 패널 페인트까지 대기
            await pilot.pause(0.3)
            await drive(app, pilot)
            # 모든 패널이 화면 내용을 받을 때까지 대기(분할 직후 빈 프레임 레이스 방지).
            # pane_content/layout 은 모달 유무와 무관한 베이스 상태라 항상 안전하다.
            await _wait_painted(pilot, app)
            # 마지막 서버 메시지 반영 후 최신 프레임을 강제 합성(빈 프레임 캡처 방지).
            app._composite()
            app.refresh()
            await pilot.pause(0.4)
            os.makedirs(OUT_DIR, exist_ok=True)
            app.save_screenshot(path)
            _redact_svg(path)          # 이메일 등 PII 마스킹(라이브 Claude 장면 등)
    finally:
        await teardown(srv, task, sock)


async def shoot(name, desc, drive, retries=4, size=SIZE):
    path = os.path.join(OUT_DIR, name + ".svg")
    for attempt in range(1, retries + 1):
        try:
            await _one_shot(name, desc, drive, path, size)
            blank = _is_blank(path)
            colorless = not blank and _is_colorless(path)
        except Exception as e:  # noqa: BLE001  라이브 장면의 일시 오류(예: 529)도 재시도
            print(f"  … {name} 오류({type(e).__name__}: {e}), 재시도 {attempt}/{retries}")
            continue
        if not blank and not colorless:
            print(f"  ✓ {name}.svg  — {desc}")
            return path
        if colorless:
            # 재시도해도 안 낫는다(NO_COLOR 는 프로세스 전체 상태다) — 그래도 같은
            # 자리에서 같은 판정으로 여러 번 실패를 찍어 「거짓 초록」을 막는다
            # (pytmux-266, `_is_blank` 와 같은 급의 사고).
            print(f"  … {name} 무채색(NO_COLOR?), 재시도 {attempt}/{retries}")
            continue
        print(f"  … {name} 빈 프레임, 재시도 {attempt}/{retries}")
    reason = "무채색" if _is_colorless(path) and not _is_blank(path) else "빈 프레임"
    print(f"  ✗ {name}.svg  — {retries}회 실패({reason})")
    return path


async def _worker(filt):
    """워커 모드: filt 에 매칭되는 장면을 **이 프로세스에서** 생성한다."""
    todo = [s for s in ALL_SCENES if filt in s[0]]
    if not todo:
        print(f"매칭 장면 없음: {filt!r}\n사용 가능: " +
              ", ".join(s[0] for s in ALL_SCENES))
        return 1
    print(f"스크린샷 생성 → {OUT_DIR}")
    for scene in todo:
        name, desc, drive = scene[0], scene[1], scene[2]
        try:
            await shoot(name, desc, drive, size=_scene_size(scene))
        except Exception as e:  # noqa: BLE001  한 장 실패가 전체를 막지 않게
            print(f"  ✗ {name}: {type(e).__name__}: {e}")
    return 0


def _orchestrate():
    """전체 생성: 각 장면을 **별도 서브프로세스**로 돌린다.

    한 프로세스에서 서버·PTY 를 10개+ 연속 띄우면 정리(teardown)가 다음 장면에
    새어 빈 프레임 레이스가 잦다. 장면마다 새 인터프리터로 격리하면 결정적이다.
    """
    import subprocess
    print(f"스크린샷 생성(장면별 격리) → {OUT_DIR}")
    rc = 0
    for scene in SCENES:
        r = subprocess.run([sys.executable, os.path.abspath(__file__), scene[0]])
        rc = rc or r.returncode
    return rc


if __name__ == "__main__":
    if os.name == "nt":
        print("이 생성기는 POSIX 전용입니다(서버 PTY 가 stdlib pty 기반).")
        sys.exit(2)
    if len(sys.argv) > 1:
        arg = sys.argv[1]
        # 라이브 Claude 컷 묶음(실제 `claude` 실행 — 11/12/13/20/22).
        if arg in ("claude-suite", "claude") or arg in CLAUDE_OUTPUTS:
            sys.exit(asyncio.run(claude_suite()))
        # 워커 모드(결정적 장면 이름 지정) — 이 프로세스에서 생성.
        sys.exit(asyncio.run(_worker(arg)))
    # 인자 없음 — 장면별 서브프로세스로 결정적 장면 전체 생성(Claude 컷 제외).
    sys.exit(_orchestrate())
