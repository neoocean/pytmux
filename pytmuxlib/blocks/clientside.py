"""정본(파이썬 Textual) 클라의 **블록 고르기** — 명령 하나 + 그 출력을 골라 복사한다.

# 왜 이 자리인가 (pytmux-469 · 449 ⑴)

이 표면은 GUI 에 먼저 섰다(pytmux-18). [[pytmux-33]] ⓖ3 ⑷ 가 *"GUI 에 있는 것 중
정본에서도 구현 가능한 것은 정본에도"* 라고 정했고, 갈림 대장이 그 줄을 **할 일**로
들고 있었다 — 못 그릴 이유가 없었기 때문이다.

⛔ **코어가 아니라 플러그인에 있다.** 블록은 선택 기능이고 `blocks/` 를 지우면 조용히
사라져야 한다(delete-to-disable). 그래서 여기서 여는 것은 코어의 훅 셋뿐이다:

- `client_caps` — 「나는 블록을 그린다」를 hello 에 싣는다. 이 플러그인이 없으면 그
  능력이 안 실리고 서버는 블록 프레임을 **한 바이트도** 안 보낸다(§10-13 계약).
- `client_mode_key` — 코어가 모르는 모드(`block`)의 키는 그 모드를 세운 플러그인 것이다.
- `client_render` — 고른 블록을 캔버스 위에 반전으로 얹는다.

# 재료는 이미 다 있었다

경계는 서버가 절대 행으로 알려 주고(`segment.to_wire`), 범위를 글로 바꾸는 것은 드래그
복사가 쓰는 `copy_range` 한 명령이 이미 한다. 없던 것은 **캔버스 위의 상호작용**뿐이라,
새로 만든 것도 그것뿐이다(모드 · 커서와 앵커 · 강조).

# GUI 와 같게 군다

[[pytmux-185]] 의 최소 요건은 **키 반응 · 취소 조건 · 포커스 이동**이다. 그래서 입구
(`esc b` · 팔레트 `select-blocks`) · 키(↑↓ 이동 · Shift+↑↓ 범위 · y/Ctrl+C 전체 복사 ·
p 프롬프트 복사 · r 응답 복사 · z 접기/펼치기 · Z 모두 펼치기 · Esc/q/Enter 종료) ·
빈 패널 안내 · 첫 선택이 **마지막 블록**인 것까지 GUI(`session_view::enter_block_select`)를
그대로 따른다.
"""
from __future__ import annotations

from pytmuxlib import i18n
from pytmuxlib.client import display_row, is_summary_row, raw_rows_at
from pytmuxlib.serverremote import block_turn_fields

from . import _SELECT_BLOCKS_HELP
from .segment import row_span, sticky_at

_SELECT_BLOCKS_HELP_EN = ("Pick blocks (↑↓ move · Shift+↑↓ select range · y/Ctrl+C copy all · "
                          "p copy prompt · r copy response · z fold/unfold · Z unfold all)")
i18n.register({
    "ko": {
        "klist.e_b": _SELECT_BLOCKS_HELP,
        "cmd.select-blocks": _SELECT_BLOCKS_HELP,
        "blocks.no_body": "이 블록은 프롬프트와 응답의 경계를 모릅니다",
        "blocks.range_copy_all": "범위에서는 전체 복사만 됩니다",
        "blocks.fold_alt": "대체 화면에서는 블록을 접거나 펼칠 수 없습니다",
    },
    "en": {
        "klist.e_b": _SELECT_BLOCKS_HELP_EN,
        "cmd.select-blocks": _SELECT_BLOCKS_HELP_EN,
        "blocks.no_body": "The boundary between the prompt and response is unknown for this block",
        "blocks.range_copy_all": "Only whole-block copying is available for a block range",
        "blocks.fold_alt": "Blocks cannot be folded or unfolded in the alternate screen",
    },
})

#: `app` 에 붙는 필드 이름. 플러그인 네임스페이스를 지켜 코어 필드와 안 섞이게 한다.
_BLOCKS = "pane_blocks"
_PICK = "_block_pick"
_ANCHOR = "_block_anchor"

#: 코어가 모르는 이 모드의 이름. `app.mode` 가 이 값이면 키는 전부 우리 것이다.
MODE = "block"

#: 이번 프레임에 그린 **스티키 바**(pytmux-520) — `{패널 id: (행, x0, x1, 시작 행)}`.
#: 클릭 판정이 읽는다. 그리는 자리와 누르는 자리가 같은 값을 보게 하려는 것이다.
_STICKY = "_block_sticky"


# ---- 상태 ────────────────────────────────────────────────────────────────────
def attach_client(app):
    """클라 인스턴스에 블록 상태를 설치한다(clock 플러그인의 `clock_panes` 와 같은 자리).

    ⚠ **패널마다 따로**여야 한다. 활성 패널의 목록으로 남의 패널을 강조하면 밝은 데와
    복사되는 데가 어긋나고, 그건 조용하다.
    """
    setattr(app, _BLOCKS, {})
    #: (패널 id, 목록 안 자리) 또는 None. 모드가 풀리면 함께 버린다.
    setattr(app, _PICK, None)
    setattr(app, _ANCHOR, None)
    app._block_bands = {}
    app._block_pending = None


def blocks_of(app, pane_id):
    return getattr(app, _BLOCKS, {}).get(pane_id) or []


def normalize_block(block):
    """새 선택 칸을 검증하고 나머지 블록 정보는 그대로 둔다."""
    normalized = {key: value for key, value in block.items()
                  if key not in ("body", "turn_state", "clear_before", "history_id")}
    normalized.update(block_turn_fields(block, block.get("start", 0), block.get("end")))
    return normalized


def handle_message(app, msg):
    """서버의 `blocks` 프레임. 코어가 모르는 `t` 라 여기로 온다.

    ⛔ **목록을 통째로 갈아 끼운다**(증분이 아니다) — 서버가 그렇게 보낸다. 빈 목록이
    오면 그 패널의 블록이 사라진 것이고(스크롤백 회전), 그때 고른 자리도 함께 접힌다.
    """
    if msg.get("t") == "enter_block_mode":
        pane, start, hist_id = msg["pane"], msg["start"], msg["history_id"]
        for index, block in enumerate(blocks_of(app, pane)):
            if block.get("start") == start and block.get("history_id", hist_id) == hist_id:
                if _pane_rect(app, pane) is not None:
                    return _pick_after_focus(app, pane, index, reveal=True)
                break
        app.display_message(i18n.t("ph.block_missing"), severity="warn")
        return True
    if msg.get("t") != "blocks":
        return False
    pane = msg.get("pane")
    if pane is None:
        return True
    wire = msg.get("blocks")
    table = getattr(app, _BLOCKS, None)
    if table is None:
        return True
    # 신뢰 등급이 낮은 값이다 — 블록의 글자는 애초에 **패널 안 아무 프로그램**이 보낸
    # OSC 이고, 원격 링크 너머의 서버는 이 버전이 아닐 수 있다. 목록이 아니면 버린다.
    blocks = [normalize_block(b) for b in wire if isinstance(b, dict)] if isinstance(wire, list) else []
    if table.get(pane) != blocks:
        table[pane] = blocks
        if app._block_pending is not None and app._block_pending[0] == pane:
            app._block_pending = None
        for key in [key for key in app._block_bands if key[0] == pane]:
            del app._block_bands[key]
    _clamp_pick(app)
    return True


def forget_panes(app, live_ids):
    """레이아웃에 없는 패널의 블록을 버린다(`pane_content` 형제들과 같은 자리·같은 이유).

    ⛔ 안 버리면 캐시가 **무한히 는다** — 신뢰 못 할 상류가 패널 id 를 흘리면 그것만으로
    메모리가 자란다(이 저장소가 이미 물린 적 있는 부류다).
    """
    table = getattr(app, _BLOCKS, None)
    if table is None:
        return
    for pid in [k for k in table if k not in live_ids]:
        del table[pid]
    # 포커스가 바뀌면 옛 선택을 접기 전에 예약이 아직 맞는지 확인한다.
    pending = _pending_pick(app)
    app._block_pending = None
    _clamp_pick(app)
    if pending is not None:
        pane, index, _revision, reveal = pending
        _finish_pick(app, pane, index, reveal)


def _clamp_pick(app):
    """고른 자리를 지금 목록 안으로 접는다. 접을 데가 없으면 모드째 나간다.

    목록은 상한(500)에서 잘리고 스크롤백 회전으로도 줄어든다 — **읽을 때마다** 접지
    않으면 `↑`/`↓` 가 없는 자리를 가리키고 `Ctrl+C` 가 엉뚱한 글을 담는다.

    ★ **포커스가 다른 패널로 옮겨간 것도 «접을 데가 없는» 것으로 친다**(검수
    2026-09-05 T-1). 블록 목록은 패널마다 따로다 — 모드를 붙잡고 있으면 `↑`/`↓` 가
    **안 보이는 패널**의 자리를 옮기고 `Ctrl+C` 는 그 패널의 글을 담는데, 화면에는
    아무 반응이 없다(`client_render` 가 활성 아닌 패널은 그리기만 건너뛴다). GUI 는
    이 계약을 이미 갖고 있고(`session_view::drop_block_pick_unless_selecting`),
    [[pytmux-185]] 는 정본이 **같게 굴 것**을 요구한다.
    """
    pick = getattr(app, _PICK, None)
    if pick is None:
        return
    pane, index = pick
    if (getattr(app, "layout", None) or {}).get("active") != pane:
        _leave(app)
        return
    count = len(blocks_of(app, pane))
    if count == 0:
        _leave(app)
        return
    if index >= count:
        setattr(app, _PICK, (pane, count - 1))
    anchor = getattr(app, _ANCHOR)
    if anchor is not None and anchor >= count:
        setattr(app, _ANCHOR, count - 1)


def _leave(app):
    app._block_pending = None
    setattr(app, _PICK, None)
    setattr(app, _ANCHOR, None)
    if getattr(app, "mode", None) == MODE:
        app.mode = "normal"
        app.status.refresh()


# ---- 입구 ────────────────────────────────────────────────────────────────────
def enter(app, from_view_top=False):
    """블록 고르기 모드로. 고를 것이 없으면 **안 들어가고 그렇다고 말한다**.

    # 왜 빈 목록에서 안 들어가나

    블록 경계는 셸 통합(OSC 133)이 보내 주는 것이라, 그 스크립트를 안 읽은 셸에는
    블록이 **하나도 없다**. 그 패널에서 모드에 들여보내면 배지만 켜진 채 키가 통째로
    죽는다 — 사용자에게는 "이 기능이 고장났다"로 보이고 진짜 원인은 화면 어디에도 안
    적혀 있다.

    ⚠ **그 한 줄이 패널마다 달라야 한다**(pytmux-21). Claude 패널의 경계는 OSC 가
    아니라 화면 글의 프롬프트 마커에서 나오므로(`promptblocks.py`), 거기서 "셸 통합을
    켜라"고 말하면 **고칠 수 없는 것을 고치라는 안내**가 된다.

    첫 선택이 **마지막 블록**인 이유: 방금 친 명령의 출력을 집으려는 것이 이 기능의 첫
    쓰임이고 그것이 목록의 끝이다. 첫 블록에서 시작하면 `↑`을 수십 번 눌러야 한다.
    스크롤 모드에서 왔으면 뷰포트 첫 행을 포함한 블록을 고른다.
    """
    pane = app.layout.get("active")
    if pane is None:
        return False
    blocks = blocks_of(app, pane)
    if not blocks:
        why = "blocks.none_shell"
        if _is_claude(app, pane):
            why = "blocks.none_claude"
            if app.pane_top.get(pane) == 0 and app.pane_scroll.get(pane) == 0:
                why = "blocks.none_claude_no_scrollback"
        app.display_message(i18n.t(why), severity="warn")
        return False
    index = len(blocks) - 1
    if from_view_top:
        top = app.pane_top.get(pane)
        if top is None:
            return False
        bottom = _live_bottom(app, pane)
        for index in range(len(blocks) - 1, -1, -1):
            span = row_span(blocks, index, bottom)
            if span is not None and span[0] <= top <= span[1]:
                break
        else:
            return False
    return _select(app, pane, index)


def _select(app, pane, index):
    if app.layout.get("active") != pane or not 0 <= index < len(blocks_of(app, pane)):
        return False
    app._block_pending = None
    setattr(app, _PICK, (pane, index))
    setattr(app, _ANCHOR, None)
    app.mode = MODE
    app.status.refresh()
    app._composite()
    return True


def _is_claude(app, pane_id):
    """이 패널이 Claude 인가 — 안내 문구가 갈리는 유일한 자리.

    claude-code 플러그인이 없으면 항상 False 다(셸 문구). 그것이 맞다 — 그 플러그인이
    없으면 턴 경계도 안 생긴다.
    """
    fn = getattr(app, "is_claude_pane", None)
    try:
        return bool(fn(pane_id)) if fn is not None else False
    except Exception:
        return False


def handle_command(app, c, args):
    if c == "select-blocks":
        enter(app)
        return True
    if c == "summary":
        open_summary(app)
        return True
    return False


# ---- 요약 판(pytmux-538) ─────────────────────────────────────────────────────
#: 블록의 **부류 표식** — 네이티브 클라의 `proto::blocks::Tone`/`badge()` 와 같은 표다.
#: 두 클라의 요약 판에 같은 블록이 다른 글자로 서면 그것이 갈림이다.
def _badge(block):
    state = str(block.get("state") or "")
    exit_code = block.get("exit")
    if state == "turn":
        return "❯"
    if state == "running":
        return "···"
    if state == "done":
        if exit_code is None:
            return "??"
        return "ok" if exit_code == 0 else "err"
    return "…"


def summary_lines(app, pane):
    """요약 판의 줄들 — 머리줄 한 줄 + 블록마다 한 줄(오래된 것이 위 · 최근이 아래).

    네이티브 클라의 `render_summary` 와 같은 재료다(`footer::head` 의 머리줄 ·
    `render_block` 의 표식 + 명령 + cwd). 저쪽은 꼬리 다섯만 그리지만 이 판은 굴릴 수
    있어 **전부** 싣는다 — 잘라 내면 「블록이 안 생긴다」와 구분이 안 되는 그 증상이다."""
    blocks = blocks_of(app, pane)
    lines = [i18n.t("blocks.summary_head", n=len(blocks))]
    for b in blocks:
        cmd = str(b.get("cmd") or "") or i18n.t("blocks.summary_no_cmd")
        cwd = str(b.get("cwd") or "")
        line = f"{_badge(b):<3} {cmd}"
        if cwd:
            line += f"   {cwd}"
        lines.append(line)
    return lines


def open_summary(app):
    """`summary` — 활성 패널의 블록 목록을 읽는 판(범용 `InfoScreen`)으로 띄운다.

    고르는 판이 아니라 **훑는 판**이다(네이티브 클라의 `Screen::Summary` 가 그렇다 —
    아무 키나 닫고 ↑↓ 가 굴린다). 블록이 없으면 판 대신 한 줄로 말한다(`enter` 와 같은
    처방 — 빈 판은 「고장났다」로 읽힌다)."""
    pane = app.layout.get("active")
    if pane is None:
        return False
    if not blocks_of(app, pane):
        app.display_message(i18n.t("blocks.none_claude" if _is_claude(app, pane)
                                   else "blocks.none_shell"), severity="warn")
        return False
    from pytmuxlib.clientscreens import InfoScreen
    app.push_screen(InfoScreen(summary_lines(app, pane), title=i18n.t("blocks.summary_title")))
    return True


# ---- 모드 안의 키 ────────────────────────────────────────────────────────────
def client_mode_key(app, event):
    """블록 모드의 키와 스크롤 모드의 `b`. 소비했으면 True.

    ⛔ **나머지는 버린다 — 패널로 흘리지 않는다.** 흘리면 블록을 고르는 동안 친 글자가
    셸에 찍힌다(정본 esc·스크롤 모드와 같은 규율이고 GUI 도 같다).
    """
    mode = getattr(app, "mode", None)
    if mode == "scroll" and event.key == "b":
        return enter(app, from_view_top=True)
    if mode != MODE:
        return False
    _clamp_pick(app)
    pick = getattr(app, _PICK, None)
    if pick is None:                      # 목록이 비어 모드가 이미 풀렸다
        return True
    key = event.key
    # ★ 나가는 키는 셋 다 같은 뜻이다 — 스크롤 모드의 `q`·`Esc`·`Enter` 와 같은 배정이라
    #   고르기를 끝냈다는 말을 세 손버릇 어느 쪽으로도 할 수 있다.
    if key in ("escape", "enter") or event.character == "q":
        _leave(app)
        app._composite()
        return True
    if key in ("up", "down", "shift+up", "shift+down"):
        _move(app, -1 if key.endswith("up") else 1, extend=key.startswith("shift+"))
    elif key in ("ctrl+c", "y", "p", "r"):
        copy_selected(app, key)
    elif key in ("z", "Z", "shift+z") or event.character == "Z":
        _fold(app, *pick, clear=key in ("Z", "shift+z") or event.character == "Z")
    elif key == "slash" or event.character == "/":
        pane, index = pick
        span = _pick_span(app, pane, *_pick_bounds(app, index))
        if span is not None:
            _open_search(app, *span)
    return True


def _fold(app, pane, index, *, clear):
    if app.pane_alt.get(pane) is True:
        app.display_message(i18n.t("blocks.fold_alt"), severity="warn")
        return
    if clear:
        app.send_cmd("fold", pane=pane, op="clear")
        return
    start = blocks_of(app, pane)[index].get("start")
    if type(start) is int:
        view = getattr(app, "pane_view", {}).get(pane)
        app.send_cmd("fold", pane=pane, op="set", start=start,
                     folded=view is None or start not in view["folded"])


def _open_search(app, y0, y1):
    from pytmuxlib.clientscreens import PromptScreen

    def done(value):
        app.mode = "scroll"
        query = (value or "").strip()
        if query:
            app.send_cmd("search", query=query, direction="up", y0=y0, y1=y1)

    _leave(app)
    app.push_screen(PromptScreen("search", i18n.t("search.prompt_up"), "", None), done)


def _move(app, step, *, extend):
    pane, index = getattr(app, _PICK)
    count = len(blocks_of(app, pane))
    # 목록은 오래된 것 → 최근 순이라 ↓ 가 더 최근이다. 끝에서는 제자리에 선다.
    nxt = max(0, min(index + step, count - 1))
    anchor = getattr(app, _ANCHOR)
    if extend:
        if nxt != index and anchor is None:
            setattr(app, _ANCHOR, index)
    else:
        setattr(app, _ANCHOR, None)
    if nxt == index:
        if not extend and anchor is not None:
            app._composite()
        return
    setattr(app, _PICK, (pane, nxt))
    app._composite()
    # 접힌 뷰에서 스크롤하면 펼쳐진 화면이 오므로 고른 자리만 옮긴다.
    if getattr(app, "pane_view", {}).get(pane) is not None:
        return
    span = _span(app, pane, nxt)
    rect = _pane_rect(app, pane)
    if span is not None and rect is not None:
        row = display_row(app, pane, span[0])
        if row is not None and not 0 <= row < rect[3]:
            app.send_scroll(pane, delta=-row)


def _pick_bounds(app, index):
    anchor = getattr(app, _ANCHOR)
    if anchor is None:
        return index, index
    return min(anchor, index), max(anchor, index)


def _pick_span(app, pane, first, last):
    start = _span(app, pane, first)
    end = start if first == last else _span(app, pane, last)
    if start is None or end is None or start[0] > end[1]:
        return None
    return start[0], end[1]


def copy_selected(app, key="y"):
    """고른 블록 범위 전체나 한 블록의 프롬프트·응답을 복사한다.

    **드래그 복사와 같은 길**이다 — 같은 `copy_range` 를 보내고, 회신(`selection`)이
    오면 접힘 되돌리기·클립보드·"N자 복사됨" 한 줄까지 그 경로가 그대로 한다. 여기서
    따로 클립보드를 건드리면 두 복사가 서로 다른 규칙(`copy-unwrap` 등)을 타기 시작한다.

    열 범위가 `0..w-1` 인 이유: 블록은 **줄 단위**다. 서버의 추출
    (`model.Pane.extract_range`)은 첫 줄을 `x0` 부터 끝 줄을 `x1` 까지 뽑으므로 줄
    전체를 원하면 패널 폭 끝을 준다(넘겨도 서버가 클램프한다).
    """
    pick = getattr(app, _PICK, None)
    if pick is None:
        return False
    pane, index = pick
    first, last = _pick_bounds(app, index)
    partial = key in ("p", "r")
    if partial and first != last:
        app.display_message(i18n.t("blocks.range_copy_all"), severity="warn")
        return False
    span = _pick_span(app, pane, first, last)
    rect = _pane_rect(app, pane)
    if span is None or rect is None:
        return False
    y0, y1 = span
    if partial:
        body = blocks_of(app, pane)[index].get("body")
        if body is None or not y0 < body <= y1:
            app.display_message(i18n.t("blocks.no_body"), severity="warn")
            return False
        if key == "p":
            y1 = body - 1
        else:
            y0 = body
    w = rect[2]
    # 접힘을 되돌릴 기하 — 드래그 복사가 재는 것과 같은 값이다(폭, 첫 열).
    app._copy_unwrap_geom = (w, 0)
    app.send_cmd("copy_range", pane=pane, y0=y0, x0=0, y1=y1, x1=max(0, w - 1))
    return True


# ---- 그림 ────────────────────────────────────────────────────────────────────
def client_render(app, cells, W, H):
    """스티키 바와 블록 시작 띠, 고른 블록의 강조를 얹는다."""
    _render_sticky(app, cells, W, H)
    _render_bands(app, cells, W, H)
    _render_pick(app, cells, W, H)


def _bands_visible(app):
    return app.mode in ("normal", "scroll", MODE) and len(app.screen_stack) <= 1


def _band_pane_visible(app, pane, rect):
    if app.pane_alt.get(pane) is not False or app.plugins.client_overlay_covers(app, pane):
        return False
    popup = app.layout.get("popup")
    if popup:
        x, y, w, h = rect
        px, py, pw, ph = (popup[k] for k in ("x", "y", "w", "h"))
        if pw > 0 and ph > 0 and x < px + pw and px < x + w and y < py + ph and py < y + h:
            return False
    return True


def _render_bands(app, cells, W, H):
    from rich.style import Style
    from pytmuxlib.clientutil import theme_color

    bands = app._block_bands = {}
    app._block_pending = _pending_pick(app)
    if not _bands_visible(app):
        return
    sticky = getattr(app, _STICKY)
    pinned = _pinned_bars(app)
    for pane in app.layout.get("panes", ()):
        pid = pane["id"]
        blocks = blocks_of(app, pid)
        if not blocks:
            continue
        px, py, pw, ph = (pane[k] for k in ("x", "y", "w", "h"))
        x0, x1 = max(0, px), min(px + pw, W)
        if x0 >= x1 or not _band_pane_visible(app, pid, (px, py, pw, ph)):
            continue
        bar = sticky.get(pid)
        fixed = pinned.get(pid)
        for index, block in enumerate(blocks):
            start = block.get("start")
            row = display_row(app, pid, start) if type(start) is int else None
            if row is None or not 0 <= row < ph:
                continue
            y = py + row
            if (not 0 <= y < H or (bar and y == bar[0])
                    or (fixed and fixed[0] <= y < fixed[1])):
                continue
            # 같은 시작 줄이면 뒤 블록의 자리가 이긴다.
            bands[pid, y] = (x0, x1, index)
    if bands:
        tint = Style(bgcolor=theme_color(app, "primary-darken-3"))
        for (_, y), (x0, x1, _) in bands.items():
            for x in range(x0, x1):
                ch, style = cells[y][x]
                cells[y][x] = (ch, style + tint)


def _pinned_bars(app):
    # 플러그인이 꺼졌으면 직전 프레임의 고정 바 표도 효력이 없다.
    if any(p.name == "claude-prompt-history" for p in app.plugins.plugins):
        return getattr(app, "_ph_pinned", {})
    return {}


def _pending_pick(app):
    pending = app._block_pending
    if pending is not None:
        pane, _, revision, reveal = pending
        rect = _pane_rect(app, pane)
        if (revision == app._mode_revision and rect is not None
                and (reveal or (_bands_visible(app) and _band_pane_visible(app, pane, rect)))):
            return pending
    return None


def _render_sticky(app, cells, W, H):
    """위로 굴린 패널마다 뷰포트 첫 줄이 **안에 있는 블록**의 명령(프롬프트)을 그 패널
    첫 줄에 띠로 얹는다(pytmux-520 · 사용자 제보 2026-09-26: *"위로 스크롤하면 이전
    프롬프트가 보이고 클릭하면 그 자리까지 스크롤"*).

    # 규칙은 `segment.sticky_at` 한 자리다

    라이브면 없다(바가 라이브 글을 가리면 안 된다) · 첫 줄이 곧 프롬프트 줄이면 없다
    (두 번 보이지 않게). GUI 는 같은 함수의 짝(`proto::blocks::sticky_at`)으로 같은 답을
    낸다 — 픽스처가 둘을 맞댄다.

    # 모드와 무관하다

    고른 블록의 강조(`_render_pick`)는 블록 모드에서만이지만 이 띠는 **굴린 상태**의
    표식이라 모드를 안 본다 — 휠로 올린 사람이 그 모드에 있을 리 없다.

    띠의 모양은 프롬프트 이력 미리보기 바(`claude-prompt-history/render.py`)와 같다 —
    순백 볼드 / `primary-darken-2`. 같은 뜻(「이 프롬프트」)의 띠가 두 모양이면 어느
    쪽이 무엇인지 사람이 가려야 한다.
    """
    bars = {}
    setattr(app, _STICKY, bars)
    table = getattr(app, _BLOCKS, None)
    if not table:
        return
    layout = getattr(app, "layout", None) or {}
    if not layout.get("panes"):
        return
    style = None
    for pane_id, wire in table.items():
        if not wire:
            continue
        scroll = (getattr(app, "pane_scroll", None) or {}).get(pane_id) or 0
        rows = raw_rows_at(app, pane_id, 0)
        if not scroll or rows is None or is_summary_row(app, pane_id, rows):
            continue
        top = rows[0]
        rect = _pane_rect(app, pane_id)
        if rect is None:
            continue
        px, py, pw, ph = rect
        if pw < 4 or ph < 1 or not (0 <= py < H):
            continue
        bottom = _live_bottom(app, pane_id)
        index = sticky_at(wire, top, scroll, bottom)
        if index is None:
            continue
        span = row_span(wire, index, bottom)
        if span is None or display_row(app, pane_id, span[0]) == 0:
            continue
        cmd = str(wire[index].get("cmd") or "")
        if style is None:
            from rich.style import Style
            from pytmuxlib.clientutil import theme_color
            style = Style(color="#FFFFFF", bold=True,
                          bgcolor=theme_color(app, "primary-darken-2"))
        from pytmuxlib.clientutil import _char_cells
        x1 = min(px + pw, W)
        for gx in range(max(0, px), x1):
            cells[py][gx] = (" ", style)
        # `▲` = 「이 프롬프트는 위에 있다 · 누르면 거기로」. 좌우 한 칸 여백.
        gx = px + 1
        used = 0
        budget = max(0, pw - 2)
        for ch in "▲ " + cmd:
            wch = _char_cells(ch)
            if used + wch > budget:
                break
            if 0 <= gx < W:
                cells[py][gx] = (ch, style)
                if wch == 2 and 0 <= gx + 1 < W:
                    cells[py][gx + 1] = ("", style)
            gx += wch
            used += wch
        bars[pane_id] = (py, max(0, px), x1, span[0])


def client_click(app, x, y, button=1):
    """캔버스 왼쪽 클릭 — 스티키 바 위면 그 프롬프트 줄이 첫 줄에 오게 굴린다
    (pytmux-520). 소비했으면 True.

    Δ 는 `top − 시작 행`(과거 방향이 +, `send_scroll` 의 부호) — 바가 가리키는 블록의
    시작 줄이 뷰포트 첫 줄이 된다. 자리는 **이번 프레임에 그린 그 값**(`_STICKY`)이라
    그린 곳과 누르는 곳이 어긋날 수 없다.
    """
    if button != 1:
        return False
    hit = _bar_at(app, x, y)
    if hit is not None:
        pane_id, start = hit
        top = (getattr(app, "pane_top", None) or {}).get(pane_id)
        send = getattr(app, "send_scroll", None)
        if top is None or send is None:
            return False
        send(pane_id, delta=top - start)
        return True
    return False


def _bar_at(app, x, y):
    """(x, y) 가 이번 프레임에 그린 스티키 바 위면 `(pane_id, 시작 행)`, 아니면 None.

    누르는 자리(`client_click`)와 밑줄을 빼는 자리(`client_hit`)가 **같은 표**를 읽게
    하는 한 곳이다 — 둘이 따로 자리를 재면 언젠가 어긋난다."""
    bars = getattr(app, _STICKY, None) or {}
    for pane_id, (row, x0, x1, start) in bars.items():
        if y == row and x0 <= x < x1:
            return pane_id, start
    return None


def _band_at(app, x, y):
    if _bands_visible(app):
        for (pane, row), (x0, x1, index) in app._block_bands.items():
            if y == row and x0 <= x < x1:
                rect = _pane_rect(app, pane)
                if rect is not None and _band_pane_visible(app, pane, rect):
                    return pane, index
    return None


def client_band_click(app, x, y, button):
    """시작 띠를 누르면 그 블록을 고른다. 다른 패널이면 포커스 회신 뒤에 고른다."""
    if button != 1:
        return False
    hit = _band_at(app, x, y)
    if hit is None:
        return False
    return _pick_after_focus(app, *hit)


def _pick_after_focus(app, pane, index, *, reveal=False):
    if pane == app.layout.get("active"):
        return _finish_pick(app, pane, index, reveal)
    pending = (pane, index, app._mode_revision, reveal)
    if app._block_pending != pending:
        app._block_pending = pending
        app.send_cmd("select_pane_id", id=pane)
    return True


def _finish_pick(app, pane, index, reveal):
    if not _select(app, pane, index):
        return False
    if reveal:
        start = blocks_of(app, pane)[index]["start"]
        rect = _pane_rect(app, pane)
        row = display_row(app, pane, start)
        if rect is not None and (row is None or not 0 <= row < rect[3]):
            top = app.pane_top.get(pane)
            if app.pane_view.get(pane) is not None:
                top = max(0, _live_bottom(app, pane) - max(0, rect[3] - 1))
            if top is not None and top != start:
                app.send_scroll(pane, delta=top - start)
    return True


def client_hit(app, x, y):
    """스티키 바와 시작 띠는 경로 밑줄 후보에서 뺀다(pytmux-541)."""
    return _bar_at(app, x, y) is not None or _band_at(app, x, y) is not None


def _render_pick(app, cells, W, H):
    """고른 블록 범위를 **뷰포트에 걸친 부분만** 반전으로 얹는다.

    드래그 선택 강조와 같은 모양(같은 `_with_reverse`)이라 두 강조가 한 화면에서
    이질적으로 보이지 않는다.

    # 왜 잘라 내나

    블록은 스크롤백 좌표라 화면보다 길 수 있다(수백 줄짜리 빌드 로그가 흔하다). 안
    자르면 강조가 패널 밖으로 새어 이웃 패널·크롬 위에 그려진다. 통째로 화면 밖이면
    아무것도 안 그린다 — 그릴 것이 없다는 뜻이지 선택이 풀린 것은 아니다.
    """
    from pytmuxlib.clientutil import _with_reverse
    if getattr(app, "mode", None) != MODE:
        return
    pick = getattr(app, _PICK, None)
    if pick is None:
        return
    pane, index = pick
    # 포커스가 옮겨갔으면 안 그린다. 모드를 푸는 것은 다음 키가 하고, 여기는 그림만
    # 즉시 사실과 맞춘다(GUI `block_mark` 와 같은 규칙).
    if app.layout.get("active") != pane:
        return
    span = _pick_span(app, pane, *_pick_bounds(app, index))
    rect = _pane_rect(app, pane)
    if span is None or rect is None:
        return
    px, py, pw, ph = rect
    first = raw_rows_at(app, pane, 0)
    view = getattr(app, "pane_view", {}).get(pane)
    height = min(ph, len(view["map"])) if view is not None else ph
    last = raw_rows_at(app, pane, height - 1)
    if first is None or last is None:
        return
    y0 = display_row(app, pane, max(span[0], first[0]))
    y1 = display_row(app, pane, min(span[1], last[1]))
    if y0 is None or y1 is None:
        return
    fixed = _pinned_bars(app).get(pane)
    for y in range(max(0, y0), min(height - 1, y1) + 1):
        gy = py + y
        if not (0 <= gy < H) or (fixed and fixed[0] <= gy < fixed[1]):
            continue
        for gx in range(max(0, px), min(px + pw, W)):
            ch, st = cells[gy][gx]
            cells[gy][gx] = (ch, _with_reverse(st))


def client_statusbar_badges(app, status, segs, w, w0=None):
    """`[block]` 배지 — 지금 이 모드라는 것을 화면이 말한다.

    ⛔ 배지가 없으면 **모드가 서 있는지 사용자가 알 길이 없다**(pytmux-467 이 `[prefix]`
    에서 세운 것과 같은 근거). 색은 esc(`accent`)·prefix(`primary`) 어느 쪽과도 달라야
    한다 — 세 배지가 같은 색이면 배지가 어느 모드인지 못 말한다.
    """
    if w0 is None or getattr(app, "mode", None) != MODE:
        return w0
    from rich.segment import Segment
    from rich.style import Style
    from pytmuxlib.clientutil import theme_color
    text = i18n.t("ui.block_mode_badge")
    segs.append(Segment(text, Style(color="black",
                                    bgcolor=theme_color(status, "success"),
                                    bold=True)))
    # ASCII 한 토막이라 폭 = 글자 수다(`[prefix]` 배지와 같다).
    return w0 + len(text)


# ---- 좌표 ────────────────────────────────────────────────────────────────────
def _span(app, pane, index):
    """이 블록의 절대 행 범위. 판정은 `segment.row_span` 한 자리가 한다."""
    return row_span(blocks_of(app, pane), index, _live_bottom(app, pane))


def _live_bottom(app, pane):
    """이 패널에서 **지금 살아 있는 마지막 줄**의 절대 행.

    뷰포트 첫 줄(`top`)은 스크롤한 만큼 위로 가 있으므로 라이브 하단은
    `top + scr + h - 1` 이다. 아직 안 끝난 블록의 끝을 여기서 얻는다 — 그 블록은 지금도
    자라는 중이라 서버가 끝을 안 알려 주고, 물어볼 수 있는 것은 "지금까지 어디까지
    찼나"뿐이다.
    """
    view = getattr(app, "pane_view", {}).get(pane)
    if view is not None:
        return view["map"][-1][1]
    top = getattr(app, "pane_top", {}).get(pane) or 0
    scr = getattr(app, "pane_scroll", {}).get(pane) or 0
    rect = _pane_rect(app, pane)
    h = rect[3] if rect else 0
    return top + scr + max(0, h - 1)


def _pane_rect(app, pane):
    for p in app.layout.get("panes", []):
        if p.get("id") == pane:
            return (p.get("x", 0), p.get("y", 0), p.get("w", 0), p.get("h", 0))
    return None
