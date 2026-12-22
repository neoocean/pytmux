"""블록 플러그인 — 셸 통합(OSC 133)으로 명령 경계를 알아내 클라에 알린다.

# 왜 플러그인인가

블록은 선택 기능이다. 셸 통합을 안 깐 사용자에게는 아무 일도 일어나지 않아야 한다.
코어가 건드리는 곳은 OSC 훅 하나뿐이다(`vtparse` → `Pane._on_osc` → 이 훅 —
`featurecalls_life.pane_osc` 가 꽂는다). (종전 «디렉토리를 지우면 조용히 사라진다» delete-to-disable 계약은 플러그인 개념과 함께 걷혔다 — pytmux-812).

# 능력을 광고하는 클라만 받는다

클라가 hello 에 `caps: ["blocks"]` 를 실어 보내야만 `blocks` 메시지를 보낸다.
★ **그 능력은 이 기능이 싣는다**(`client_caps` → `clientfeatures.caps()`) — 광고하지 않는
클라에게 서버는 프레임을 한 바이트도 안 보낸다. 기능과 그 대역폭이 한 자리에 붙어 있는
것이 이 계약의 값이다.

⚠ 2026-09-04(pytmux-469)까지는 정본 클라가 그 능력을 **아예 안 광고했다**. 그리지도
파싱하지도 않으면서 최대 500개 목록을 받는 것이 그때는 순 비용이었기 때문이다. 이제
그린다 — 고르기·강조·복사가 `clientside.py` 에 섰다.

# 서버가 권위다

블록은 서버가 만든다. 클라는 받아 그리기만 한다 — 두 클라(파이썬·네이티브)가 각자
경계를 추정하면 서로 다른 블록을 보게 된다.

# ⚠ 여기가 유일한 출처는 아니다 (pytmux-21)

**Claude 는 OSC 를 안 보낸다.** 그래서 Claude 패널의 경계는 화면 글의 프롬프트 마커에서
나오고, 그 판정은 `claude/promptblocks.py` 에 있다 — 같은 `blocks` 메시지로
가므로 **클라는 둘을 구별하지 않는다**(고르기·강조·복사가 한 벌). 한 패널에 둘 다 걸릴 수
있어서 누가 이기는지는 `featurecalls_io.pane_blocks` 의 차례(Claude 턴 먼저)가 정한다. 이 디렉토리를
지우면 셸 블록만 사라지고 Claude 턴은 남는다.
"""
from .segment import MAX_BLOCKS, Segmenter, row_span

#: 패널에 붙는 세그멘터를 담는 속성명. 플러그인 네임스페이스를 지켜 코어 필드와
#: 섞이지 않게 한다.
_ATTR = "_blocks_segmenter"


def _segmenter(pane):
    seg = getattr(pane, _ATTR, None)
    if seg is None:
        seg = Segmenter()
        setattr(pane, _ATTR, seg)
    return seg


def _absolute_row(pane):
    """커서가 있는 **절대** 스크롤백 행.

    뷰포트 기준 좌표를 쓰면 스크롤할 때 블록이 따라 움직인다. 스크롤백 길이 + 커서 행이
    스크롤과 무관한 좌표다.
    """
    screen = getattr(pane, "screen", None)
    if screen is None:
        return 0
    history = getattr(screen, "history", None)
    base = len(history.top) if history is not None else 0
    cursor = getattr(screen, "cursor", None)
    return base + (getattr(cursor, "y", 0) if cursor is not None else 0)


def pane_osc(pane, code, param):
    """코어가 넘겨 준 OSC 를 블록 경계로 해석한다.

    타이틀(0/1/2)은 코어가 이미 처리해 여기 오지 않는다. 우리가 보는 것은 133(경계)·
    7(cwd)·633(명령 텍스트) 뿐이고, 나머지는 세그멘터가 무시한다.
    """
    if code not in ("133", "7", "633"):
        return
    seg = _segmenter(pane)
    if seg.on_osc(code, param, row=_absolute_row(pane)):
        # 다음 flush 가 이 패널의 블록을 보내도록 표시한다.
        pane._blocks_dirty = True


def pane_erased(pane, history=False):
    """패널의 본 화면이 지워졌다(ED 2/3 · `history=True` 면 스크롤백까지 · pytmux-1015).

    지워진 행을 가리키던 블록을 버린다. 세그멘터가 없으면(셸 통합이 없는 패널) 아무 일도 없다.
    """
    seg = getattr(pane, _ATTR, None)
    if seg is None or not seg.blocks:
        return
    if seg.on_erase(len(pane._main.history.top), history=history):
        _mark_changed(pane, seg)


def pane_scrollback_dropped(pane, rows):
    """패널의 스크롤백 `rows` 줄이 사라졌다(화면은 그대로 · `clear-history`). 남은 블록의
    절대 행을 그만큼 당긴다 — 안 당기면 블록이 전부 `rows` 줄 아래를 가리킨다(pytmux-1015)."""
    seg = getattr(pane, _ATTR, None)
    if seg is not None and seg.on_scrollback_dropped(rows):
        _mark_changed(pane, seg)


def _mark_changed(pane, seg):
    pane._blocks_dirty = True
    if not seg.blocks:
        # 목록이 통째로 비었다 — 클라가 쥔 옛 목록을 비우려면 빈 목록이 «가야» 한다.
        pane._blocks_emptied = True


def blocks_wire(pane):
    """이 패널의 블록을 와이어 형태로. 블록이 없으면 None(= 보낼 것 없음).

    ⚠ 화면 지움으로 «있던 목록이 빈» 패널은 None 이 아니라 `[]` 다 — None 이면 flush 가 프레임을
    안 보내 클라에 옛 블록이 남는다."""
    seg = getattr(pane, _ATTR, None)
    if seg is None:
        return None
    if not seg.blocks:
        return [] if getattr(pane, "_blocks_emptied", False) else None
    return seg.to_wire()


def pane_cwd(pane):
    """이 패널 셸의 작업 디렉터리. 모르면 None.

    출처는 **셸이 OSC 7 로 알려 준 값**이라 프로브가 0 이다 — 서버의
    `_pane_cwd(pane)`(pid → /proc·PEB·lsof)와 달리 아무것도 물어보지 않는다. 그래서
    패널 글의 상대경로를 푸는 기준으로 이걸 쓴다(§10-21ⓧ2 / pytmux-24).

    블록 목록과 **따로** 내주는 이유: 값은 문자열 하나인데 블록은 최대 500개다. 경로만
    풀면 되는 클라에게 그 목록을 통째로 보내는 건 caps 게이트가 막으려던 바로 그 비용이다.
    """
    seg = getattr(pane, _ATTR, None)
    return getattr(seg, "cwd", None) if seg is not None else None


def blocks_dirty(pane):
    return bool(getattr(pane, "_blocks_dirty", False))


def clear_blocks_dirty(pane):
    pane._blocks_dirty = False


#: 팔레트 줄(`select-blocks`·`summary`)은 정적 표 `pytmuxlib/tooltable.py` 에 있다(pytmux-807
#: S08). 네이티브 클라의 같은 줄(`base::PALETTE`)과 **같은 이름·같은 분류**라야 한다 — 갈림
#: 대장이 그 자리를 실제로 찾아본다. 설명 문구는 블록 고르기 도움말(`clientside`)과 한 벌이다.
from pytmuxlib.tooltable import SELECT_BLOCKS_HELP as _SELECT_BLOCKS_HELP  # noqa: E402
from pytmuxlib.tooltable import SELECT_BLOCKS_HELP_EN as _SELECT_BLOCKS_HELP_EN  # noqa: E402


def init_client(app):
    """정본 클라 인스턴스마다 1회 — 블록 상태를 세운다(pytmux-811 S12 ·
    `clientfeatures.init_state`). ⛔ `clientside` 는 rich/Textual 을 건드려 지연 import 다."""
    from .clientside import init_client as _init
    _init(app)


#: 기능 이름(옛 `PLUGIN.name` — 글자 그대로).
NAME = "blocks"

#: 페더레이션: 이 서버가 업스트림에 붙을 때 광고할 능력. 이게 있어야 업스트림이
#: 블록을 내려보내고, 원격 탭을 보는 클라도 블록을 받는다. `cwd` 도 여기서 나온다 —
#: 안 광고하면 원격 탭에서만 조용히 경로가 안 풀린다.
upstream_caps = ("blocks", "cwd")

# 코어가 부르는 것: OSC(`pane_osc`) · flush 의 보낼 것 묻기(`blocks_dirty`·`blocks_wire`·
# `clear_blocks_dirty`) · 패널 cwd(`pane_cwd`) — 위 모듈 함수 그대로다(`featurecalls_*`).
# 정본 클라 쪽은 `clientside` 모듈 함수를 `clientfeatures` 가 지연 import 해 직접 부른다
# (hello 능력 `blocks` 도 `clientfeatures.CAPS` 에 있다).

# ---- 셸 통합 자동 주입(pytmux-791) ----


def shell_launch(server, argv, env):
    from .launch import shell_launch
    return shell_launch(server, argv, env)


def server_opts_init(server, opts):
    v = (opts.get("plugin_opts") or {}).get("shell_integration", True)
    server.shell_integration = bool(v)


def server_opts_serialize(server):
    return {"shell_integration": bool(getattr(server, "shell_integration", True))}


def server_control(server, sess, c, args):
    if c != "shell-integration":
        return None
    cur = bool(getattr(server, "shell_integration", True))
    server.shell_integration = (True if "on" in args else
                                False if "off" in args else not cur)
    server._save_opts()
    return "on" if server.shell_integration else "off"


def server_status(server, sess, win, msg, full):
    """설정 화면 현재값(두 클라 · pytmux-791). 토글로만 바뀌는 정적 옵션이라 **full 일 때만**
    싣는다(ime_show 와 같은 C4 규약 — 키가 없으면 클라가 직전 값을 지킨다)."""
    if full:
        msg["shell_integration"] = bool(getattr(server, "shell_integration", True))


def server_command(server, client, sess, action, msg):
    """클라 명령 `shell-integration [on|off|toggle]` → `set_shell_integration{value}`.
    value=None 이면 반전. 영속은 `plugin_opts.shell_integration`(종전 `pytmux cmd` 와 같은 자리)."""
    # 갈래는 `if action == "…":` 모양으로 둔다 — 클라 픽스처 생성기(gen_command_fixture
    # `_action_branches`)가 이 모양만 긁어 지시를 대조한다.
    if action == "set_shell_integration":
        value = msg.get("value")
        server.shell_integration = (not getattr(server, "shell_integration", True)) \
            if value is None else bool(value)
        try:
            server._save_opts()
        except Exception:
            pass        # 영속 실패로 토글 자체가 죽지 않게(값은 이미 섰다)
        return "broadcast"      # 붙어 있는 모든 클라의 설정 화면이 같은 값을 본다
    return None


__all__ = [
    "MAX_BLOCKS",
    "NAME",
    "blocks_dirty",
    "blocks_wire",
    "clear_blocks_dirty",
    "pane_cwd",
    "pane_osc",
    "row_span",
]
