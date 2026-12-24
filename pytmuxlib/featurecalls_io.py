"""서버 입력·스캔·상태·명령 자리에서 코어가 기능을 **직접** 부르는 차례표 (pytmux-809 S10).

`featurecalls_life.py`(S09 · 수명·패널·옵션)의 짝이다. 종전에는 이 자리마다 `Registry` 훅
(`self.plugins.server_scan(...)`·`server_input_filter`·`server_command` …)이 실린 기능을 전부
훑어 `getattr` 으로 찾아 불렀다. 여기서는 **누가 불리는지를 적어 둔다**.

# 차례

함수마다 부르는 차례는 종전 레지스트리 순회 차례 = `features.FEATURE_PACKAGES` 차례 그대로다
(blocks → calendar → claude → exitbang → prompthistory → resume → clock →
ime → ncd → p4changes). 그 차례에 기대는 것이 있다:

- `server_input`·`server_paste` 는 claude → exitbang → prompthistory. exitbang 의 `server_input` 은
  `server_input_filter` 가 방금 바꾼 프레임(`_xb_own`)을 알아본다 — 거르기가 먼저, 부수효과가 다음.
- `server_status` 는 같은 msg dict 에 칸을 채운다(겹치는 칸 없음 · 차례는 종전 그대로).
- `pane_blocks` 는 **구체적인 것부터** — claude(턴 · 종전 `blocks_rank = 10`) 다음 blocks(셸 통합).
  첫 비-None 이 이긴다(pytmux-21). `pane_blocks_changed` 는 둘 다 묻고 둘 다 표식을 내린다.
- `server_control`·`plugin_command_action` 은 첫 비-None 채택.

차례를 재는 시험: `tests/test_featurecalls_io.py`.

# 명령

기능이 받는 서버 액션은 이제 `servercmd._CMD_TABLE` 의 정식 줄이다(응답 방식을 표가 선언한다).
여기 `*_command`·`*_request` 는 그 줄의 핸들러가 부르는 **주인 한 명**이다 — 종전 레지스트리처럼
기능 전부에 묻지 않는다(액션 이름은 기능 사이에 겹치지 않는다 · 표 등록이 중복을 막는다).

# 무게

⛔ textual·rich 를 모듈 머리에서 import 하지 않는다 — 서버 프로세스가 읽는다. 기능 모듈은
**함수 안에서** 지연 import 한다(`featurecalls_life` 와 같은 규율).
"""
from __future__ import annotations


# ---- 주기 스캔 · 상태 ----

def server_scan(server, sess, win) -> bool:
    """30Hz flush 의 스캔(claude 상태·사용량·자동개입 → exitbang 예약 발화).

    둘 다 부른다(앞이 True 여도 뒤를 건너뛰지 않는다). 하나라도 바뀌었으면 True.
    (셋째였던 디렉토리별 이름 동기화 스캔은 pytmux-1056 에서 그 기능과 함께 걷었다 — 규칙이
    저장돼 있어도 Claude 가 뜬 패널의 탭 이름·패널 제목·세션 이름을 건드리지 않는다.)"""
    from . import claude
    from .claude import exitbang
    changed = False
    if claude.server_scan(server, sess, win):
        changed = True
    if exitbang.server_scan(server, sess, win):
        changed = True
    return changed


def server_wants_tick(server, sess) -> bool:
    """기능이 이 세션에 30Hz 틱을 원하나(pytmux-901 · flush 루프 주차 판정). 원하는 기능이
    하나라도 있으면 True — 주차하지 않는다. 지금은 Claude(스캔 디바운스·트랜스크립트·예약
    타이머)뿐이다: exitbang 예약(`_xb_until`)·프롬프트 직접 선택(`_psel`)도 그 패널 상태라
    claude 쪽 판정이 함께 센다."""
    from . import claude
    return bool(claude.server_wants_tick(server, sess))


def server_status(server, sess, win, msg, full, client=None):
    """status 메시지에 기능 칸을 in-place 로 채운다. `client` 를 받는 것은 prompthistory 뿐이다
    (「이 클라에게 무엇을 보냈나」로 이력을 디바운스 · pytmux-692)."""
    from . import blocks, claude, ime
    from .claude import prompthistory
    blocks.server_status(server, sess, win, msg, full)
    claude.server_status(server, sess, win, msg, full)
    prompthistory.server_status(server, sess, win, msg, full, client=client)
    ime.server_status(server, sess, win, msg, full)


def server_pane_overview(server, pane, info):
    """트리/개요 패널 정보에 Claude 상태·사용량·토큰을 덧붙인다(in-place)."""
    from . import claude
    claude.server_pane_overview(server, pane, info)


# ---- 입력 ----

def server_input_filter(server, pane, data):
    """패널 입력 1건을 PTY 에 쓰기 **전에** 바꾼다(exitbang · pytmux-679). 바꾼 바이트(빈 바이트 =
    삼킴)를 돌려준다. 거르는 기능이 None 을 돌려주면 원본 그대로."""
    from .claude import exitbang
    out = exitbang.server_input_filter(server, pane, data)
    return data if out is None else out


def server_input(server, pane, data):
    """패널 입력 1건의 부수효과 — 프롬프트 추적·재시도 해제(claude) → exit! 예약 해제(exitbang) →
    프롬프트 이력(prompthistory)."""
    from . import claude
    from .claude import exitbang, prompthistory
    claude.server_input(server, pane, data)
    exitbang.server_input(server, pane, data)
    prompthistory.server_input(server, pane, data)


def server_paste(server, pane, data):
    """붙여넣기 입력의 부수효과 — `server_input` 과 같은 셋, 같은 차례."""
    from . import claude
    from .claude import exitbang, prompthistory
    claude.server_paste(server, pane, data)
    exitbang.server_paste(server, pane, data)
    prompthistory.server_paste(server, pane, data)


async def server_prompt_sel(server, client, sess, motion, pane_id, fallback, req_token=None,
                            cell=None, frm=None):
    """`prompt_sel` 명령 — Claude 프롬프트 직접 선택의 걸음 하나(pytmux-853 · `claude/promptsel.py`)."""
    from .claude import promptsel
    await promptsel.server_prompt_sel(server, client, sess, motion, pane_id, fallback, req_token,
                                      cell, frm)


async def server_prompt_edit(server, client, sess, op, pane_id, text, fallback, req_token=None):
    """`prompt_edit_op` 명령 — Claude 프롬프트 직접 편집 M2(pytmux-855 · `claude/promptedit.py`)."""
    from .claude import promptedit
    await promptedit.server_prompt_edit(server, client, sess, op, pane_id, text, fallback, req_token)


def server_input_held(server, client, pane, msg) -> bool:
    """직접 편집의 **입력 게이트**(pytmux-855) — 그 패널에 편집이 도는 중이면 입력 프레임을 세우고 True
    (검증이 끝나면 온 차례 그대로 평소 길로 방출한다). 게이트가 없으면 False — 종전 그대로."""
    if getattr(pane, "_pedit_gate", None) is not None:
        from .claude import promptedit
        return promptedit.server_hold_input(server, client, pane, msg)
    if getattr(pane, "_vim_selection", None) is not None:
        from .claude import promptvim
        return promptvim.hold_raw(server, client, pane, msg)
    return False


def server_paste_held(server, client, sess, text, pane_id) -> bool:
    """붙여넣기 판 입력 게이트(pytmux-855) — `server_input_held` 와 같은 규칙."""
    from .claude import promptedit
    return promptedit.server_hold_paste(server, client, sess, text, pane_id)


def server_layout_pane(server, msg, pane):
    """layout 의 패널 항목에 기능 칸을 얹는다 — Claude 프롬프트 직접 선택의 하이라이트 `psel`
    (pytmux-853 · 비어 있으면 칸이 없다 = 옛 서버와 바이트 동일)."""
    from .claude import promptsel
    promptsel.put_psel(msg, pane)
    from .claude import promptedit
    promptedit.put_undo(msg, pane)          # 직접 편집 «되돌릴 수 있다» `pundo`(pytmux-855)


# (패널 PTY 출력 1조각 훅 `server_pty_output` — REC 캡처가 유일한 주인이었다 — 은 pytmux-930 에서
#  출력 캡처와 함께 걷었다. 30Hz 드레인 핫패스에서 기능 호출 하나가 빠졌다.)


# ---- 블록 · Claude 꼬리(flush 가 클라에 나르는 것) ----

def pane_blocks(pane):
    """패널의 **현재** 블록 목록(와이어 형태). 없으면 None.

    구체적인 출처가 먼저다: Claude 패널의 턴(claude) → 셸 통합 OSC 133(blocks). 첫 비-None."""
    from . import blocks, claude
    payload = claude.blocks_wire(pane)
    if payload is not None:
        return payload
    return blocks.blocks_wire(pane)


def pane_blocks_changed(pane) -> bool:
    """마지막으로 물어본 뒤 블록이 바뀌었나. 물어보면 표식이 내려간다(blocks → claude 둘 다)."""
    from . import blocks, claude
    changed = False
    if blocks.blocks_dirty(pane):
        changed = True
        blocks.clear_blocks_dirty(pane)
    if claude.blocks_dirty(pane):
        changed = True
        claude.clear_blocks_dirty(pane)
    return changed


def pane_claude_tail(server, pane, force=False):
    """이 패널의 Claude 트랜스크립트 꼬리 원문. 보낼 것이 없으면 None."""
    from . import claude
    return claude.claude_tail(server, pane, force=force)


# ---- 외부 CLI · 명령 이름 ----

def server_control(server, sess, c, args):
    """`pytmux cmd <c>` 중 기능 소유 명령(blocks: shell-integration · claude: 토글 · 은퇴 안내).
    처리한 쪽의 결과 문자열, 아무도 아니면 None(코어가 `unknown`)."""
    from . import blocks, claude
    r = blocks.server_control(server, sess, c, args)
    if r is not None:
        return r
    return claude.server_control(server, sess, c, args)


def plugin_command_action(name, args):
    """기능 **명령 이름 + 인자** → `(서버 액션, 인자 dict)`. 내 것이 아니면 None.

    옮기기만 한다 — 그 액션을 받는 것은 `_CMD_TABLE` 이다(pytmux-35 · `servercmd._cmd_plugin_cmd`).
    차례: claude → prompthistory → ime, 첫 비-None."""
    from . import claude, ime
    from .claude import prompthistory
    for feature in (claude, prompthistory, ime):
        r = feature.plugin_command_action(name, args)
        if r is not None:
            return r
    return None


def retired_command(name):
    """은퇴한 이름(REC · 파일 관리자 mdir · 이름 동기화)의 안내 열쇠를 돌려준다. 아니면 `None`."""
    from .claude import cmdmap
    return cmdmap.retired(name)


def retired_screen(screen_id):
    """은퇴한 기능의 화면 id(pytmux-1057 — 파일 관리자 판 `mdir`·`mdir-arc`·`mdir-ow` · pytmux-1056 —
    이름 동기화 규칙 편집기 `namesync`·`namesync-form`)에 해당하는 안내 열쇠. 아니면 `None`.
    옛 판 클라가 그 판에서 보내는 `plugin_action` 이 이 길로 답을 받는다."""
    from .claude import cmdmap
    return cmdmap.retired_screen(screen_id)


def retired_request(action):
    """은퇴한 기능의 요청 액션(pytmux-1057 — 파일 관리자 `request_mdir_list`·`_op`·`_view`·`_arc` ·
    pytmux-1056 — 이름 동기화 `namesync_get`·`namesync_set`·`set_namesync_auto`)에 해당하는 안내 열쇠.
    아니면 `None`."""
    from .claude import cmdmap
    return cmdmap.retired_request(action)


# ---- 서버 명령의 주인(`servercmd` 의 기능 줄이 부른다) ----
#
# `*_command` 는 지시 문자열('handled'·'send_full'·'broadcast')을, `*_request` 는 회신(dict ·
# awaitable · None)을 돌려준다 — 기능 쪽 모양은 종전 그대로다.

def blocks_command(server, client, sess, action, msg):
    from . import blocks
    return blocks.server_command(server, client, sess, action, msg)


def claude_command(server, client, sess, action, msg):
    from . import claude
    return claude.server_command(server, client, sess, action, msg)


def prompthistory_command(server, client, sess, action, msg):
    from .claude import prompthistory
    return prompthistory.server_command(server, client, sess, action, msg)


def ime_command(server, client, sess, action, msg):
    from . import ime
    return ime.server_command(server, client, sess, action, msg)


# (`namesync_request` — `:namesync` 편집기의 열기·저장 요청 — 은 pytmux-1056 에서 그 기능과 함께
#  걷었다. 옛 클라가 보내는 그 액션은 코어 표의 은퇴 안내 핸들러가 받는다: `servercmd`.)


def resume_request(server, sess, action, msg):
    from .claude import resume
    return resume.handle_server_request(server, sess, action, msg)


# (`mdir_request` — 파일 관리자의 나열·조작·보기·압축 목록 요청 `request_mdir_*` — 은 pytmux-1057 에서
#  그 기능과 함께 걷었다. 옛 클라가 보내는 그 액션은 코어 표의 은퇴 안내 핸들러가 받는다: `servercmd`.)


def ncd_request(server, sess, action, msg):
    from . import ncd
    return ncd.handle_server_request(server, sess, action, msg)


def p4changes_request(server, sess, action, msg):
    from . import p4changes
    return p4changes.handle_server_request(server, sess, action, msg)


# ── Claude 프롬프트 정확 채널(pytmux-857 · `claude/exactedit.py`) ──
#: 도우미(Claude 의 `VISUAL`)가 서버에 거는 한 방 요청의 `t`. serverio 가 인증 전 갈래에서
#: 이 이름을 봐야 하므로 기능 모듈을 import 하지 않고 여기 적는다(같은 글자인지는 시험이 잰다).
CLAUDE_EXACT_REQUEST = "claude-exact-edit"


def claude_exact(server, client, sess, msg):
    """클라 action `claude_exact` — 일을 걸고 Ctrl+G 를 쓴다(회신은 나중에 그 클라에게)."""
    from .claude import exactedit
    return exactedit.start(server, client, sess, msg)


def claude_exact_armed(server, pane) -> bool:
    """이 패널에 정확 채널이 서나(레이아웃 `exact` 칸). 설정이 꺼져 있으면 언제나 False."""
    if not getattr(server, "claude_edit_exact", False):
        return False          # 기본 off — 레이아웃 한 장마다 기능 모듈을 타지 않는다
    from .claude import exactedit
    return exactedit.armed(server, pane)


def claude_exact_request(server, ref, first):
    """도우미의 claim/done (인증 뒤) → 회신 본문."""
    from .claude import exactedit
    return exactedit.handle_request(server, ref, first)


def claude_exact_forget(server, client):
    """끊긴 클라의 걸린 일을 거둔다. ⛔ 실패가 연결 정리를 막지 않는다."""
    try:
        from .claude import exactedit
        exactedit.forget_client(server, client)
    except Exception:
        log = getattr(server, "_log_error", None)
        if callable(log):
            log("claude_exact_forget")
