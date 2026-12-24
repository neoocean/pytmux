"""플러그인 제거의 자 — «기능 그대로» 를 재는 표면 골든 (pytmux-800 · S01 · M0).

# 왜 있나

플러그인 개념을 걷어내는 동안(시나리오 `pytmux/plugin_removal_scenario_2026-12-06`
R1·R11·R15) 기능이 하나도 빠지지 않았음을 **기계가** 재야 한다. 지금 «플러그인이 낸 것»
은 런타임에 레지스트리가 모아 준 결과로만 존재한다 — 레지스트리를 걷어내면 그 모집단을
다시 물을 곳이 없다. 그래서 걷어내기 **전에** 사진을 찍어 `fixtures/plugin_removal_surface.json`
에 얼려 둔다.

# 무엇을 어떻게 뽑나 — 레지스트리를 «묻지» 않고 «최종 표» 를 읽는다

수집기는 레지스트리에게 «네가 무엇을 기여했나» 를 묻지 않는다. 각 표면을 **소비자가 실제로
쓰는 최종 값**으로 읽는다 — 정본 클라가 표를 합치는 자리(`clientcmd` 의 `COMMANDS +
plugins.commands` 등)와 같은 식, 서버가 실제로 내보내는 `status` 프레임, 실제로 쓰인
`opts.json`, 실제 패널 직렬화(`export_state`). 그래서:

- 지금은 «코어 표 ∪ 레지스트리 기여» 가 최종 값이고,
- 레지스트리가 사라진 뒤에는 코어 표가 그 줄을 **직접** 들고 있어야 같은 값이 나온다.

레지스트리는 S13b(pytmux-812)에서 지워졌다 — 이제 최종 값은 코어 표와 기능 모듈 함수
(`featurecalls_*`·`clientfeatures`)가 **직접** 내는 것뿐이고, 골든 줄이 사라지면 그것이 곧
«옮기다 흘린 기능» 이다. ⚠ 이 수집기는 정본의 합치기 자리를 베낀 것이므로, 정본이 바뀌면
같은 CL 에서 같이 바뀐다.

# 판정

골든 ⊆ 지금 (허용 목록 `ALLOWED_REMOVALS` 만 예외). 늘어난 줄은 실패가 아니다 — 이 자는
«빠짐» 만 잰다. 그래서 골든은 다시 찍을 일이 없다(얼린다). `--write` 는 빠진 줄이 허용
목록 밖이면 **거절한다** — 줄을 지우고 사진을 새로 찍어 자를 속이는 길을 막는다.

명령줄:
    python3 tests/surface_golden.py           # 지금 표면과 골든 대조(rc 0 = 허용 밖 빠짐 0)
    python3 tests/surface_golden.py --dump    # 지금 표면을 줄로 찍는다
    python3 tests/surface_golden.py --write   # 골든을 새로 찍는다(허용 밖 빠짐이 있으면 거절)
"""
from __future__ import annotations

import asyncio
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
GOLDEN = os.path.join(HERE, "fixtures", "plugin_removal_surface.json")

# 허용 목록 — 골든에서 빠져도 되는 줄. 처음에는 비어 있다(pytmux-800 §하려는 것 3).
# S03(pytmux-802, 플러그인 관리 표면 걷기)만 아래 줄을 올린다:
#   command:plugins · command:plugin-manager · setting:plugins · status:disabled_plugins ·
#   status:plugins · opts:disabled_plugins (+ 그 명령의 completion:/noarg: 줄)
# 그 밖의 줄을 여기 올리는 것은 «기능을 뺀다» 는 결정이다 — 사람 결정 없이 올리지 않는다.
ALLOWED_REMOVALS: frozenset = frozenset({
    # S03(pytmux-802 · 2026-12-07) — 관리 표면 걷기. `status:disabled_plugins`·`status:plugins`
    # 는 빈 목록으로 남아(R8 · S19 에서 걷는다) 아직 빠지지 않는다. `plugin-manager` 는
    # 정본 표에 별칭 줄로만 있었어서 골든에 줄이 없다.
    "command:plugins", "command-cat:plugins=설정/기타", "completion:plugins",
    "setting:plugins", "opts:disabled_plugins",
})

# S03 이 올릴 수 있는 줄의 전부(시험이 `ALLOWED_REMOVALS ⊆ S03_PERMITTED` 를 잰다).
# `opts:plugin_opts`·`plugin-opts:*`·`plugin-state:*` 는 여기 **없다** — D1(와이어
# `plugin_*` 이름 유지)과 S09 의 호환 읽기가 그 키를 지킨다.
S03_PERMITTED: frozenset = frozenset({
    "command:plugins", "command-cat:plugins=설정/기타", "completion:plugins",
    "noarg:plugins", "command:plugin-manager", "completion:plugin-manager",
    "setting:plugins", "status:disabled_plugins", "status:plugins",
    "opts:disabled_plugins",
})


# 은퇴 허용 목록 — S03 과는 **다른 결정**이 올린 줄이다: Claude 토큰 추적 은퇴(시나리오
# `pytmux/claude_token_tracking_retirement_scenario_2026-12-09` · 사용자 결정 2026-12-09 §13).
# 묶음(B1~B6)마다 그 이슈가 걷는 줄만 여기 더한다 — 줄마다 이슈 번호를 단다.
# ⚠ `plugin-opts:*` 줄이 여기 오는 것은 D1(와이어 이름 `plugin_opts` 유지)과 어긋나지 않는다 —
#   네임스페이스는 그대로이고, 그 **안의 한 옵션**이 기능과 함께 은퇴한 것이다.
RETIRED_REMOVALS: frozenset = frozenset({
    # B1 (pytmux-880) — 숨은 /usage 프로브 주기 · statusline 다리 옵션(읽고 버린다).
    "opts:usage_refresh_sec",
    "plugin-opts:claude_statusline_bridge",
    # B2 (pytmux-881) — 리셋 카운트다운 화면 `usage-view`(별칭 token-viewer · usage-clock).
    #   광고(팔레트·목록·자동완성·무인자·패널 범위)에서 빠진다.
    #   명령 이름은 B2 시험의 미등록 이름 목록으로 확인한다.
    "command:usage-view",
    "command-cat:usage-view=Claude",
    "completion:usage-view",
    "noarg:usage-view",
    "noarg:token-viewer",
    "noarg:usage-clock",
    "pane-scoped:usage-view",
    # B3 (pytmux-882) — 전송 에러 자동 재시도(`auto-retry`) · 세션 종료 토큰 요약
    #   (`auto-token-on-exit`) · 토큰 절감 설정 팝업(`claude-settings`) · 장기 턴/반복 루프 경고.
    #   명령 셋은 미등록 이름이 되고, 그 팝업에서 남은 셋(`claude-auto-yes`·
    #   `claude-auto-redraw`·`prompt-clear`)은 제 명령과 `:settings` 의 줄로 간다(골든에 새 줄 —
    #   빠짐이 아니라 늚). 옵션 넷은 읽고 버리고, 그 상태 칸 다섯은 더 안 나간다.
    "command:auto-retry",
    "command-cat:auto-retry=Claude",
    "completion:auto-retry",
    "option:auto-retry",
    "option-choice:auto-retry=",
    "option-choice:auto-retry=on",
    "option-choice:auto-retry=off",
    "action:auto-retry->set_claude_auto_retry",
    "command:auto-token-on-exit",
    "command-cat:auto-token-on-exit=Claude",
    "completion:auto-token-on-exit",
    "action:auto-token-on-exit->set_auto_token_on_exit",
    "command:claude-settings",
    "command-cat:claude-settings=Claude",
    "completion:claude-settings",
    "noarg:claude-settings",
    "setting:claude-settings",
    "plugin-opts:claude_auto_retry",
    "plugin-opts:auto_token_on_exit",
    "plugin-opts:claude_long_turn_sec",
    "plugin-opts:claude_repeat_alert",
    "status:claude_auto_retry",
    "status:auto_token_on_exit",
    "status:claude_long_turn_sec",
    "status:claude_repeat_alert",
    "status:claude_retry",
    # B4 (pytmux-883) — 여러 머신 간 토큰 동기화(`claude-token-sync` · 하위 명령 + 인자). 명령은
    #   미등록 이름이 되고, 그 액션(`token_sync`)은 서버 표와 원격 중계 집합에서 함께
    #   빠진다(옛 클라가 보내면 표에 없는 action 의 규약대로 조용히 무시된다). 옵션 다섯은 읽고 버린다.
    "command:claude-token-sync",
    "command-cat:claude-token-sync=Claude",
    "completion:claude-token-sync",
    "action:claude-token-sync->token_sync",
    "relay:token_sync",
    "plugin-opts:token_sync",
    "plugin-opts:token_sync_url",
    "plugin-opts:token_sync_sec",
    "plugin-opts:token_sync_accounts",
    "plugin-opts:token_sync_encrypt",
    # B5 (pytmux-884) — 토큰 사용량 팝업(`claude-token-log` 와 그 탭을 따로 여는 기간·세션·머신·
    #   경고 이력 이름) · 한도 팝업(`usage-panel`) · 모델·컨텍스트 고르개(`model` · 시나리오 §13 Q3).
    #   명령은 미등록 이름이 되고,
    #   `:settings` 의 링크 줄 둘(`model`·`claude-token-log`)과 원격 토큰 팝업 조회 중계
    #   (`request_token_log`)는 그 화면과 함께 빠진다. 사용량 배지는 이제 `claude-usage` 를 돈다.
    "command:claude-token-log",
    "command-cat:claude-token-log=Claude",
    "completion:claude-token-log",
    "command:claude-token-machines",
    "command-cat:claude-token-machines=Claude",
    "completion:claude-token-machines",
    "command:claude-token-period",
    "command-cat:claude-token-period=Claude",
    "completion:claude-token-period",
    "command:claude-token-sessions",
    "command-cat:claude-token-sessions=Claude",
    "completion:claude-token-sessions",
    "command:claude-warn-history",
    "command-cat:claude-warn-history=Claude",
    "completion:claude-warn-history",
    "command:model",
    "command-cat:model=Claude",
    "completion:model",
    "command:usage-panel",
    "command-cat:usage-panel=Claude",
    "completion:usage-panel",
    "noarg:claude-token-log",
    "noarg:claude-token-machines",
    "noarg:claude-token-period",
    "noarg:claude-token-sessions",
    "noarg:claude-warn-history",
    "noarg:claude-warns",
    "noarg:limits",
    "noarg:token-machines",
    "noarg:token-period",
    "noarg:token-sessions",
    "noarg:usage-limits",
    "noarg:usage-panel",
    "noarg:warn-history",
    "relay:request_token_log",
    "setting:claude-token-log",
    "setting:model",
    # B6 (pytmux-885) — 토큰 회계와 토큰 DB. 계정 수동 지정(`claude-token-account` · 별칭
    #   token-account · 시나리오 §13 Q7 — 계정은 화면에서만 읽는다)과 토큰 진단 로그 토글
    #   (`claude-token-debug` · 별칭 token-debug)은 미등록 이름이 된다. 옵션
    #   `token_debug` 는 읽고 버리고, 누계 상태 칸 셋(`claude_tokens`·`xc_totals`·`token_debug`)과
    #   패널 개요의 `tokens`, 재시작 상태의 패널 누계 둘은 더 안 나간다(옛 판의 것은 읽고 버린다).
    "action:claude-token-account->set_claude_account",
    "command:claude-token-account",
    "command-cat:claude-token-account=Claude",
    "completion:claude-token-account",
    "command:claude-token-debug",
    "command-cat:claude-token-debug=Claude",
    "completion:claude-token-debug",
    "option:claude-token-debug",
    "option-choice:claude-token-debug=",
    "option-choice:claude-token-debug=on",
    "option-choice:claude-token-debug=off",
    "overview:tokens",
    "plugin-opts:token_debug",
    "plugin-state:_session_tokens",
    "plugin-state:_tok_state",
    "status:claude_tokens",
    "status:token_debug",
    "status:xc_totals",
    # pytmux-930 — 출력 캡처(REC)·replay 은퇴(토큰 묶음과는 별개의 결정이지만 같은 장치를 쓴다).
    #   `capture-output`·`capture-toggle` 은 `cmdmap.RETIRED_REC_COMMANDS` 가 안내(`ccmsg.retired_rec`)로 답하고,
    #   옵션 `capture` 는 읽고 버리며, 상태 칸 셋(`capture`·`capture_path`·`capture_size`)은 더 안
    #   나간다(옛 상류의 것은 serverremote 가 버린다: test_rec_retired).
    "action:capture-output->set_capture",
    "action:capture-toggle->set_capture",
    "command:capture-output",
    "command-cat:capture-output=모니터",
    "completion:capture-output",
    "noarg:capture-output",
    "option:capture-output",
    "option-choice:capture-output=",
    "option-choice:capture-output=on",
    "option-choice:capture-output=off",
    "command:capture-toggle",
    "command-cat:capture-toggle=모니터",
    "completion:capture-toggle",
    "noarg:capture-toggle",
    "plugin-opts:capture",
    "status:capture",
    "status:capture_path",
    "status:capture_size",
    # pytmux-1057 — Mdir III 풍 파일 관리자(`mdir` · 별칭 `m`) 은퇴(사용자 결정 2026-12-24).
    #   `mdir`·`m` 은 `cmdmap.RETIRED_MDIR_COMMANDS` 가 안내(`ccmsg.retired_mdir`)로 답하고, 옛 클라의
    #   요청 넷은 상류로 중계하지 않고 이 서버가 같은 안내로 답한다(test_mdir).
    "command:mdir",
    "command-cat:mdir=탐색",
    "completion:mdir",
    "noarg:m",
    "noarg:mdir",
    "relay:request_mdir_arc",
    "relay:request_mdir_list",
    "relay:request_mdir_op",
    "relay:request_mdir_view",
    # pytmux-1056 — 디렉토리별 이름 동기화(namesync) 은퇴. `namesync`·`nsync`(규칙 편집기)는
    #   `cmdmap.RETIRED_NAMESYNC_COMMANDS` 가 안내(`ccmsg.retired_namesync`)로 답한다. 옵션 `namesync_rules`
    #   는 직렬화가 더 내지 않지만 **지우지 않는다** — 코어의 `_plugin_opts_carry` 가 읽은 그대로 다시
    #   싣는다(`test_claude_name_sync.test_saved_rules_survive_a_server_start_and_every_save`).
    "command:namesync",
    "command-cat:namesync=Claude",
    "completion:namesync",
    "noarg:namesync",
    "noarg:nsync",
    "plugin-opts:namesync_rules",
})


def static_surface() -> set:
    """정본 클라·서버의 **최종 표**에서 뽑는 줄(서버 기동 없이)."""
    from pytmuxlib import clientutil as cu
    from pytmuxlib import clientfeatures, featurecalls_io, featurecalls_life, protocol, serverremote

    out = set()

    # 명령 — clientcmd 의 `all_commands = ALL_COMMANDS`(= COMMANDS + TOOL_COMMANDS · S08)와 같은 합치기.
    # (조각 표 둘을 여기서 잇는다 — `ALL_*` 의 정의 그대로. 조각을 따로 갈아끼우는 뮤테이션이
    #  코어 쪽·도구 쪽 어느 줄을 빼도 물게 하려고 파생본이 아니라 조각을 읽는다.)
    for name, _desc, cat in list(cu.COMMANDS) + list(cu.TOOL_COMMANDS):
        out.add(f"command:{name}")
        out.add(f"command-cat:{name}={cat}")
    # 무인자 — `ALL_COMMAND_NOARG`(= COMMAND_NOARG | TOOL_NOARG).
    for name in set(cu.COMMAND_NOARG) | set(cu.TOOL_NOARG):
        out.add(f"noarg:{name}")
    # 선택지 — `ALL_COMMAND_OPTIONS`(= {**COMMAND_OPTIONS, **TOOL_COMMAND_OPTIONS}).
    opts = {**cu.COMMAND_OPTIONS, **cu.TOOL_COMMAND_OPTIONS}
    for name, specs in opts.items():
        out.add(f"option:{name}")
        for spec in specs or ():
            for c in (spec.get("choices") or ()):
                val = c[1] if isinstance(c, (list, tuple)) and len(c) >= 2 else c
                out.add(f"option-choice:{name}={val}")
    # 자동완성 — clientcmd 의 `ALL_COMPLETIONS`(이력 제외).
    for c in list(cu.COMPLETIONS) + [n for n, *_r in cu.TOOL_COMMANDS]:
        out.add(f"completion:{c}")
    # 패널 범위 — `ALL_PANE_SCOPED_CMDS`(= PANE_SCOPED_CMDS ∪ TOOL_PANE_SCOPED).
    for name in set(cu.PANE_SCOPED_CMDS) | set(cu.TOOL_PANE_SCOPED):
        out.add(f"pane-scoped:{name}")
    # 메뉴 줄 — clientscreens 의 `MENU_ITEMS` + `TOOL_MENU_ITEMS`.
    for key, _label in list(cu.MENU_ITEMS) + list(cu.TOOL_MENU_ITEMS):
        out.add(f"menu:{key}")
    # 설정 줄 — clientcmd 의 `SETTINGS` + `TOOL_SETTINGS`(descs) · `TOOL_SETTINGS_CATS`(cats).
    descs, cats = cu.TOOL_SETTINGS, cu.TOOL_SETTINGS_CATS
    for d in list(cu.SETTINGS) + list(descs):
        out.add(f"setting:{d.get('key')}")
    for cat in list(cu.SETTINGS_CATS) + list(cats):
        out.add(f"setting-cat:{cat}")
    # 중계 액션 — serverio 의 `_REMOTE_RELAY_ACTIONS`(기능 액션 8개 포함 · pytmux-809 S10 에서
    # 레지스트리 `relay_actions()` 기여분을 정적 집합으로 옮겼다 — 레지스트리 밖).
    for a in serverremote._REMOTE_RELAY_ACTIONS:
        out.add(f"relay:{a}")
    # 능력 — clientconn hello 의 `CLIENT_CAPS ∪ clientfeatures.caps()`(pytmux-811 S12) ·
    # serverremote 링크 hello 의 `featurecalls_life.upstream_caps()`(pytmux-808 S09 · 레지스트리 밖).
    for c in set(protocol.CLIENT_CAPS) | set(clientfeatures.caps()):
        out.add(f"client-cap:{c}")
    for c in featurecalls_life.upstream_caps():
        out.add(f"upstream-cap:{c}")
    # 서버 액션 사상 — 팔레트 명령 이름이 서버의 어느 액션으로 가는가(pytmux-35) ·
    # `featurecalls_io.plugin_command_action`(pytmux-809 S10 · 레지스트리 밖).
    for name, _d, _c in list(cu.COMMANDS) + list(cu.TOOL_COMMANDS):
        r = featurecalls_io.plugin_command_action(name, [])
        if r is not None:
            out.add(f"action:{name}->{r[0]}")
    return out


async def dynamic_surface() -> set:
    """서버를 실제로 띄워 읽는 줄 — status 프레임 칸 · opts.json 키 · 패널 직렬화 키.

    격리는 `harness.server_only` 가 한다(PYTMUX_HOME 제거 · 임시 상태 디렉터리)."""
    import harness

    out = set()
    async with harness.running_server() as (srv, _task, _sock):
        sess = srv.ensure_default_session(80, 24)
        st = srv._status_msg(sess)
        for k in st:
            out.add(f"status:{k}")
        for w in st.get("windows") or ():
            for k in w:
                out.add(f"status-window:{k}")
        pane = sess.tabs[0].window.root
        for k in srv._pane_overview(pane):
            out.add(f"overview:{k}")
        srv._save_opts()
        with open(srv.opts_path, encoding="utf-8") as f:
            data = json.load(f)
        for k, v in data.items():
            out.add(f"opts:{k}")
            if k == "plugin_opts" and isinstance(v, dict):
                for pk in v:
                    out.add(f"plugin-opts:{pk}")
        state = pane.export_state()
        for k in state.get("plugin_state") or {}:
            out.add(f"plugin-state:{k}")
    return out


async def current_surface() -> list:
    return sorted(static_surface() | await dynamic_surface())


def load_golden() -> dict:
    with open(GOLDEN, encoding="utf-8") as f:
        return json.load(f)


def missing(golden_lines, now_lines, allowed=ALLOWED_REMOVALS | RETIRED_REMOVALS) -> list:
    """골든에 있는데 지금 없는 줄 중 허용 목록 밖의 것."""
    now = set(now_lines)
    return sorted(x for x in golden_lines if x not in now and x not in allowed)


def _hygiene():
    """시험 러너와 같은 위생 — 실 설정·실 토큰·실 상태를 안 밟는다."""
    sys.path.insert(0, HERE)
    sys.path.insert(0, ROOT)
    os.environ.pop("NO_COLOR", None)
    os.environ.setdefault("PYTMUX_CLAUDE_USAGE_API", "0")
    if not os.environ.get("PYTMUX_CONFIG"):
        import tempfile
        fd, path = tempfile.mkstemp(prefix="pytmux-golden-cfg-")
        os.close(fd)
        os.environ["PYTMUX_CONFIG"] = path


def main(argv) -> int:
    _hygiene()
    now = asyncio.run(current_surface())
    if "--dump" in argv:
        print("\n".join(now))
        return 0
    if "--write" in argv:
        if os.path.exists(GOLDEN):
            gone = missing(load_golden()["lines"], now)
            if gone:
                print("거절: 허용 목록 밖의 줄이 빠졌다 — 사진을 새로 찍어 자를 속일 수 없다.")
                print("\n".join("  - " + x for x in gone))
                return 1
        doc = {"_": "pytmux-800 · 플러그인 제거 S01 표면 골든 — 얼린 사진. "
                    "tests/surface_golden.py 가 대조한다. 손으로 고치지 말 것.",
               "lines": now}
        if os.path.exists(GOLDEN):
            old = load_golden()
            for k in ("baseline",):
                if k in old:
                    doc[k] = old[k]
        with open(GOLDEN, "w", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False, indent=1)
            f.write("\n")
        print(f"썼다: {GOLDEN} ({len(now)}줄)")
        return 0
    gone = missing(load_golden()["lines"], now)
    if gone:
        print(f"허용 목록 밖 빠짐 {len(gone)}줄:")
        print("\n".join("  - " + x for x in gone))
        return 1
    print(f"OK: 골든 {len(load_golden()['lines'])}줄 · 허용 밖 빠짐 0")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
