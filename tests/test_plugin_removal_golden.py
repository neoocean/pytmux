"""플러그인 제거 S01 — 표면 골든이 «빠짐» 을 무는지 (pytmux-800).

수집기·판정은 `surface_golden.py` 한 벌이다. 여기서는 ① 지금 트리가 골든을 지나가는지
② 골든이 플러그인 기여를 실제로 담았는지(공허한 골든이 아닌지) ③ 줄 하나를 빼는 진짜
변경에 판정이 우는지(뮤테이션) ④ 허용 목록이 S03 몫을 넘지 않는지를 잰다.
"""

import harness  # noqa: F401  (경로 설정)
import surface_golden as sg


async def test_current_tree_passes_the_golden():
    now = await sg.current_surface()
    gone = sg.missing(sg.load_golden()["lines"], now)
    assert not gone, (
        "플러그인 제거 골든에서 줄이 빠졌다(허용 목록 밖) — 기능을 옮기다 흘렸거나 지웠다.\n"
        "  정말 빼려는 것이면 사람 결정 뒤 surface_golden.ALLOWED_REMOVALS 에 올린다.\n"
        + "\n".join("  - " + x for x in gone))


async def test_golden_holds_plugin_contributions_not_just_core():
    lines = set(sg.load_golden()["lines"])
    # 플러그인마다 하나씩 — 레지스트리를 거쳐서만 나오는 줄들(공허 통과 방지).
    must = {
        "command:clock-mode", "menu:clock-mode", "menu:calendar-mode",
        "command:capture-output", "command:mdir", "command:ncd",
        "client-cap:blocks", "upstream-cap:blocks", "upstream-cap:claude",
        "relay:set_prompt_clear", "action:prompt-clear->set_prompt_clear",
        "plugin-opts:capture", "plugin-opts:ph_max_lines",
        "plugin-state:pending_prompts", "status:claude_usage", "overview:tokens",
        "setting-cat:Claude",
    }
    assert must <= lines, f"골든에 플러그인 기여가 빠졌다: {sorted(must - lines)}"
    assert len(lines) >= 900, len(lines)


async def test_baseline_counts_are_recorded():
    base = sg.load_golden().get("baseline") or {}
    for k in ("python_passed", "rust_passed"):
        assert isinstance(base.get(k), int) and base[k] > 0, (k, base)


async def test_dropping_a_plugin_bites():
    """뮤테이션: 도구 표에서 clock 줄들을 빼고 다시 뽑으면 판정이 그 줄들을 이름으로 짚는다.

    (pytmux-807 S08 — 명령·메뉴 줄의 출처가 레지스트리에서 정적 표 `TOOL_*` 로 옮겼다. 종전에는
    레지스트리에서 clock 플러그인을 빼는 것이 같은 뮤테이션이었다.)"""
    from pytmuxlib import clientutil as cu
    clock = {"clock-mode", "open-clock", "close-clock"}
    cmds = [c for c in cu.TOOL_COMMANDS if c[0] not in clock]
    menu = [m for m in cu.TOOL_MENU_ITEMS if m[0] not in clock]
    assert len(cmds) == len(cu.TOOL_COMMANDS) - 3 and len(menu) == len(cu.TOOL_MENU_ITEMS) - 1
    with harness.patched(cu, TOOL_COMMANDS=cmds, TOOL_MENU_ITEMS=menu):
        now = sg.static_surface()
    golden = [x for x in sg.load_golden()["lines"]
              if not x.startswith(("status", "opts", "plugin-", "overview"))]
    gone = sg.missing(golden, now)
    assert "command:clock-mode" in gone and "menu:clock-mode" in gone, gone
    # 허용 목록에 올리면 지나간다 — 판정이 허용 목록을 실제로 읽는다.
    # (은퇴 허용 목록도 함께 넘긴다 — `allowed` 를 손으로 주면 기본값의 은퇴 몫이 빠진다 · pytmux-881.)
    assert not sg.missing(golden, now,
                          allowed=frozenset(gone) | sg.ALLOWED_REMOVALS | sg.RETIRED_REMOVALS)


async def test_dropping_a_core_line_bites():
    """뮤테이션: 코어 표에서 명령 하나를 지우는 변경도 운다(플러그인만 재는 자가 아니다)."""
    from pytmuxlib import clientutil as cu
    victim = "settings"   # (종전 `plugins` 는 S03 이 걷었다)
    cmds = [c for c in cu.COMMANDS if c[0] != victim]
    assert len(cmds) == len(cu.COMMANDS) - 1
    with harness.patched(cu, COMMANDS=cmds):
        now = sg.static_surface()
    assert f"command:{victim}" in sg.missing(sg.load_golden()["lines"], now)


def _retired_command_of(line):
    """은퇴 허용 줄이 **명령 줄**이면 그 명령 이름, 아니면 None.
    (`command-cat:usage-view=Claude` → `usage-view` — 꼬리의 분류는 뗀다.)

    pytmux-882(B3)부터는 명령에 딸린 줄 셋도 그 명령의 이름으로 읽는다 — 선택지
    (`option:auto-retry` · `option-choice:auto-retry=on`) · 설정 줄(`setting:claude-settings` —
    그 키가 곧 명령 이름이다) · 액션 줄(`action:auto-retry->set_claude_auto_retry` — 화살표
    앞이 명령 이름). 셋 다 그 이름이 은퇴 표에 있어야만 통과한다(안내 없는 삭제는 여전히 운다)."""
    kind, _, rest = line.partition(":")
    if kind == "action":
        return rest.split("->", 1)[0]
    if kind not in ("command", "command-cat", "completion", "noarg", "pane-scoped",
                    "option", "option-choice", "setting"):
        return None
    return rest.split("=", 1)[0]


async def test_retired_allowlist_names_only_retired_option_lines():
    """은퇴 허용 목록(pytmux-880~)은 옵션·상태 칸 줄이거나 **은퇴 표에 있는 명령**의 줄만 — 명령·
    메뉴 줄을 거기 숨겨 조용히 빼지 못하게 한다. 광고에서 빠진 은퇴 명령은 친 사람에게 안내로
    답한다(`cmdmap.RETIRED` · pytmux-881). 메뉴 줄은 어느 경우에도 여기 못 오고, 액션 줄은
    그 이름이 은퇴 표에 있을 때만 온다(pytmux-882 — 은퇴한 토글의 이름→액션 매핑).
    뮤테이션: 은퇴 표에서 `usage-view` 를 빼면 그 명령 줄이 «안내 없는 삭제» 로 운다.

    pytmux-883(B4)부터 원격 중계 줄(`relay:token_sync`)도 온다 — 그 액션으로 가던 **은퇴 명령의
    액션 줄**(`action:claude-token-sync->token_sync`)이 같은 목록에 있을 때만이다(중계 액션만 조용히
    빼지 못하게). 뮤테이션: 은퇴 표에서 `claude-token-sync` 를 빼면 액션 줄과 중계 줄이 함께 운다.

    pytmux-884(B5)부터는 **은퇴한 화면의 조회 요청** 중계 줄(`relay:request_token_log`)도 온다 —
    그 요청을 내던 화면의 명령(`claude-token-log`)이 은퇴 표에 있을 때만이다(액션 줄이 없는 까닭:
    그 요청은 명령이 아니라 열린 팝업이 직접 보냈다). 뮤테이션: 은퇴 표에서 `claude-token-log` 를
    빼면 중계 줄이 운다.

    pytmux-885(B6)부터는 **데이터 칸** 줄 둘 — 패널 개요의 칸(`overview:tokens`)과 재시작 상태의
    패널 칸(`plugin-state:_session_tokens` 등) — 도 옵션·상태 칸과 같은 자격으로 온다(명령·메뉴가
    아니라 와이어·디스크의 칸이고, 옛 판의 것은 읽고 버린다: test_token_retire_b6)."""
    from pytmuxlib.claude import cmdmap
    assert sg.RETIRED_REMOVALS, "비었으면 이 시험이 공허하다"
    retired_actions = {x.split("->", 1)[1] for x in sg.RETIRED_REMOVALS
                       if x.startswith("action:")
                       and cmdmap.retired(_retired_command_of(x)) is not None}
    # 은퇴한 화면이 직접 내던 조회 요청 → 그 화면의 명령(pytmux-884).
    screen_requests = {"request_token_log": "claude-token-log"}
    retired_actions |= {a for a, cmd in screen_requests.items()
                        if cmdmap.retired(cmd) is not None}
    bad = sorted(x for x in sg.RETIRED_REMOVALS
                 if not x.startswith(("opts:", "plugin-opts:", "status:", "overview:",
                                     "plugin-state:"))
                 and not (x.startswith("relay:") and x[len("relay:"):] in retired_actions)
                 and cmdmap.retired(_retired_command_of(x)) is None)
    assert not bad, ("은퇴 허용 목록에 옵션도 은퇴 명령도 아닌 줄이 있다", bad)
    assert not (sg.RETIRED_REMOVALS & sg.S03_PERMITTED)
    # 판정이 그 목록을 실제로 읽는다 — 빼면 그 줄이 «빠짐» 으로 돌아온다.
    now = set(sg.load_golden()["lines"]) - set(sg.RETIRED_REMOVALS)
    assert not sg.missing(sg.load_golden()["lines"], now)
    assert sorted(sg.RETIRED_REMOVALS) == sg.missing(
        sg.load_golden()["lines"], now, allowed=sg.ALLOWED_REMOVALS)


async def test_allowlist_is_only_s03s_lines():
    assert sg.ALLOWED_REMOVALS <= sg.S03_PERMITTED, sorted(
        sg.ALLOWED_REMOVALS - sg.S03_PERMITTED)
    # 와이어 이름(D1)은 허용 후보조차 아니다.
    assert not any(x.startswith(("plugin-opts:", "plugin-state:", "opts:plugin_opts"))
                   for x in sg.S03_PERMITTED)
