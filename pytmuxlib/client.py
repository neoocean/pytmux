"""화면을 그리는 Textual 클라이언트."""
from __future__ import annotations

import asyncio
import base64
import os
import shlex
import socket
import subprocess
import time
import traceback

# textual/rich 심볼(종전 build_client_app 안에서 지연 import 하던 것 — §5.4 de-nest).
# client.py 는 이미 모듈 최상위에서 clientwidgets/clientscreens 를 import 하고 그들이
# textual 을 끌어오므로, 이 import 를 최상위로 올려도 기동 비용은 동일하다(textual 은
# 이미 로드됨). 최상위에 둬야 PytmuxApp/믹스인이 팩토리 클로저 밖(모듈 레벨)에서도
# 이 심볼을 참조할 수 있다(CLI 경량 기동은 pytmux.py 의 _LAZY 가 client import 자체를
# 미뤄 달성 — 이 심볼 위치와 무관).
from rich.style import Style
from textual import events
from textual.app import App, ComposeResult
from textual.await_complete import AwaitComplete
from textual.binding import Binding
from textual.geometry import Offset
from textual.suggester import SuggestFromList

from . import (cellwidth, clientalert, clientclip, clientcontent, clientfeatures, clientgfx, clientnotices,
               clientrender, features, i18n, ipc, proc, version)
from .clientutil import (  # noqa: F401  (클로저에서 이름으로 사용)
    COMMAND_ARGHIST, COMMAND_NOARG, COMMAND_OPTIONS, COMMANDS, COMPLETIONS,
    ANSI_PALETTE_THEME, DEFAULT_STYLE, norm_sep,
    SETTINGS, SETTINGS_CATS,
    REMOTE_PINK, REMOTE_PINK_DIM,
    _BOX_BITS, _BOX_REV, _JAMO, _KEY_DIAG,
    _TB_ACTIVE_STYLE, _TB_BORDER_STYLE, _TB_INACTIVE_STYLE,
    _char_cells, _client_relaunch_ok, _darken_style, _dim_inactive_style,
    _first_int, _first_signed_int, _is_emoji, _opt_value, _restart_check_eval,
    _signed_int, _with_reverse,
    has_hangul, hangul_to_qwerty, harden_no_color_filters,
    install_alt_word_keys, install_control_char_filter,
    _normalize_key, _shell_argv, key_to_bytes, make_style, strip_box_drawing,
    theme_color, unwrap_copy_text)
from .clientscreens import (  # noqa: F401  (클로저에서 push_screen 으로 사용)
    ChooseBufferScreen, ChooseLayoutScreen, ChooseTreeScreen,
    CommandListScreen, CommandOptionsScreen, ComposePromptScreen, ConfirmScreen,
    InfoScreen, InfoTabsScreen, MenuScreen, MergeRemoteTabScreen,
    NoticeHistoryScreen,
    PromptScreen, SearchResultsScreen, SettingsScreen,
    TabSwitcherScreen)
from .clientwidgets import (  # noqa: F401  (PytmuxApp.compose·ghost suggester)
    MultiplexerView, SepInsensitiveSuggester, StatusBar, TabBar,
    _visual_tab_numbers, _visual_tab_order)
from .foldview import display_index
from .keymap import (_key_to_ctrl_bytes, _tmux_key_to_textual, claude_edit_undo_value,
                     claude_edit_ctrl_a_value, claude_edit_select_value,
                     config_path_for_write, drag_copy_policy, load_config,
                     normalize_binding_key, set_config_option,
                     textual_key_to_tmux)
from .protocol import (CLIENT_CAPS, MIN_H, MIN_W, PROTO_VERSION,
                       parse_server_caps, parse_view_lacks, read_msg, write_msg)
from .clientconn import (  # noqa: F401  (PytmuxApp 믹스인 — 4-1 파일 분할)
    _NetReconnectMixin, _RestartVersionMixin)
from .clientcmd import _CommandMixin  # noqa: F401
from .clientio import _InputMixin, _RenderMixin  # noqa: F401


# Tier C 글 판 크기 상한(검수 2026-09-04 S4).
# pytmux-710: 탭 전환 명령은 redraw 를 싣는다 — 픽스처 생성기(gen_command_line_fixture)도
# 이 이름을 읽어 스텁 send_cmd 가 같은 칸을 싣는다.
TAB_SWITCH_ACTIONS = frozenset({"select_window", "next_window", "prev_window", "last_window"})

_TIER_C_MAX_CHARS = 200_000
_TIER_C_MAX_LINES = 5_000

# 격자 한 변의 상한 — 실제 단말은 수백 칸이다. 상한 없이 받으면 `cols:100000,rows:100000`
# 한 통이 합성마다 10^10 칸을 짓는다(검수 2026-09-04 S2).
_LAYOUT_MAX_DIM = 4000


def _sane_view(view):
    """원본 행 매핑을 합성에서 쓰기 전에 확인한다."""
    if not isinstance(view, dict):
        return None
    mapping, folded = view.get("map"), view.get("folded")
    if not isinstance(mapping, (list, tuple)) or not 0 < len(mapping) <= _LAYOUT_MAX_DIM:
        return None
    if not isinstance(folded, (list, tuple)) or any(type(row) is not int for row in folded):
        return None
    prev = -1
    for pair in mapping:
        if not (isinstance(pair, (list, tuple)) and len(pair) == 2
                and all(type(row) is int for row in pair) and prev < pair[0] <= pair[1]):
            return None
        prev = pair[1]
    return view


def raw_rows_at(app, pane, y):
    """표시 행의 원본 절대 행 범위. 대응하는 행이 없으면 None."""
    view = getattr(app, "pane_view", {}).get(pane)
    if view is not None:
        mapping = view["map"]
        return tuple(mapping[y]) if 0 <= y < len(mapping) else None
    top = (getattr(app, "pane_top", None) or {}).get(pane)
    return (top + y, top + y) if top is not None else None


def display_row(app, pane, raw):
    """원본 절대 행이 가리키는 표시 행. 접힌 뷰 밖이면 None."""
    view = getattr(app, "pane_view", {}).get(pane)
    if view is not None:
        return display_index(view["map"], raw)
    top = (getattr(app, "pane_top", None) or {}).get(pane)
    return raw - top if top is not None else None


def is_summary_row(app, pane, rows):
    """원본 행 범위가 접힌 요약 줄인지 판정한다(한 줄짜리 블록도 접힌다)."""
    view = getattr(app, "pane_view", {}).get(pane)
    return view is not None and rows is not None and (
        rows[0] != rows[1] or rows[0] in view["folded"])


def _sane_layout(msg):
    """`layout` 프레임을 합성이 믿고 쓸 수 있는 모양으로 다듬는다(사본을 돌려준다).

    합성(`_composite`)은 `call_soon` 으로 돌아 **디스패치 가드 밖**이다 — 여기서 걸러
    두지 않으면 기하 한 칸이 매 합성마다 예외를 내 화면이 얼어붙는다(검수 2026-09-04 S2).
    - `cols`·`rows`: 1..상한의 정수가 아니면 빼 버린다(합성이 제 크기로 폴백한다).
    - 패널: `id`·`x`·`y`·`w`·`h` 가 정수(`w`·`h` 는 1..상한)가 아니면 그 패널을 뺀다.
      `box` 는 정수 넷이 아니면 뺀다.
    - 분할선: `x`·`y`·`w`·`h` 정수가 아니면 뺀다."""
    def _dim(v):
        return (isinstance(v, int) and not isinstance(v, bool)
                and 1 <= v <= _LAYOUT_MAX_DIM)

    def _coord(v):
        return (isinstance(v, int) and not isinstance(v, bool)
                and -_LAYOUT_MAX_DIM <= v <= _LAYOUT_MAX_DIM)

    # ⛔ id 는 좌표가 아니다(pytmux-732·733). 서버의 패널 id 는 프로세스 수명 동안 단조
    #    증가하는 카운터(model.pid_counter)라, 좌표 상한(4000)으로 거르면 패널을 4000개 넘게
    #    만든 서버에서 **정상 패널이 전부 버려져** 화면이 빈다(전체 스위트가 한 프로세스에서
    #    id 4036 에 닿아 실측). 원격 합성 키는 음수다. 정수인지와 64비트 범위만 본다.
    def _ident(v):
        return (isinstance(v, int) and not isinstance(v, bool)
                and -(1 << 63) <= v < (1 << 63))

    out = dict(msg)
    for k in ("cols", "rows"):
        if k in out and not _dim(out[k]):
            del out[k]
    panes = []
    for p in msg.get("panes") or []:
        if not (isinstance(p, dict) and _ident(p.get("id")) and _coord(p.get("x"))
                and _coord(p.get("y")) and _dim(p.get("w")) and _dim(p.get("h"))):
            continue
        box = p.get("box")
        if box is not None and not (isinstance(box, (list, tuple)) and len(box) == 4
                                    and all(_coord(v) for v in box)):
            p = {k: v for k, v in p.items() if k != "box"}
        if "title" in p and not isinstance(p.get("title"), (str, type(None))):
            p = {k: v for k, v in p.items() if k != "title"}   # 검수 pytmux-34 #3
        panes.append(p)
    out["panes"] = panes
    out["dividers"] = [d for d in (msg.get("dividers") or [])
                       if isinstance(d, dict)
                       and all(_coord(d.get(k)) for k in ("x", "y", "w", "h"))]
    # 패널 제목줄(pane-border-status) — 합성이 `tb['title']`·`tb["y"]`·`range(tb["w"])`
    # 를 그대로 쓴다(검수 pytmux-34 #3).
    tbs = msg.get("titlebars")
    if tbs is not None:
        out["titlebars"] = [
            tb for tb in (tbs if isinstance(tbs, list) else [])
            if isinstance(tb, dict) and isinstance(tb.get("title"), str)
            and _coord(tb.get("x")) and _coord(tb.get("y")) and _dim(tb.get("w"))]
    # 라이브 PTY 팝업(#10-1) — 종전에는 이 갈래가 없어 `y=-10**9, h=10**9+5` 한 통이
    # 합성마다 10^9 회 루프를 돌렸다(검수 pytmux-34 #2). 모양이 하나라도 틀리면 팝업을
    # 통째로 뺀다(반쪽 팝업은 그릴 수도 입력을 보낼 수도 없다).
    pu = msg.get("popup")
    if pu is not None:
        ok = (isinstance(pu, dict) and _ident(pu.get("id"))
              and all(_coord(pu.get(k)) for k in ("x", "y", "cx", "cy"))
              and all(_dim(pu.get(k)) for k in ("w", "h", "cw", "ch")))
        if not ok:
            out.pop("popup", None)
        elif not isinstance(pu.get("title"), (str, type(None))):
            out["popup"] = {k: v for k, v in pu.items() if k != "title"}
    return out


def _wire_int(v, default: int = 0) -> int:
    """프레임에서 온 정수 필드를 **절대 예외 없이** 읽는다(없거나 오타입이면 default).

    화면 프레임(`screen`/`screen-delta`)은 로컬 서버뿐 아니라 **페더레이션 상류**에서도
    릴레이돼 온다 — 상류는 다른 머신의 서버라 신뢰 등급이 낮고, 릴레이 검증은
    `pane`+`rows` 만 본다(serverremote). 종전 `int(msg.get("top") or 0)` 은 상류가
    `"top": "x"` 같은 값을 보내면 ValueError 로 **클라를 죽였다**(자동 재기동은 되지만
    화면이 날아간다). 숫자 아닌 값은 조용히 기본값으로 접는다."""
    try:
        return int(v or default)
    except (TypeError, ValueError):
        return default


# 셀 스타일 dict 값으로 받는 타입(검수 pytmux-34 #3) — 서버는 색 문자열·정수·참거짓만
# 싣는다. list/dict 값은 해시가 안 돼 make_style 캐시 키에서 터진다.
_STYLE_VAL_TYPES = (str, int, float, bool, type(None))


def _sane_row(row):
    """화면 한 행(세그먼트 목록)을 합성이 믿고 쓸 모양으로 다듬는다(검수 pytmux-34 #3).

    합성(`_composite`)은 `for text, style_d in row` → `make_style(style_d)` →
    `for chh in text` 를 디스패치 가드 밖에서 돈다. 상류가 보낸 세그먼트 하나가
    2-튜플이 아니거나(언팩 실패) 글이 str 이 아니거나 스타일 값이 해시 불가면 **매
    합성이** 예외로 끝나 화면이 언다. 모양이 틀린 세그먼트는 버리고, 스타일만 틀리면
    기본 스타일(`{}`)로 접는다. 정상 행은 사본 없이 그대로 돌려준다(핫패스)."""
    if not isinstance(row, (list, tuple)):
        return []
    out = None
    for i, seg in enumerate(row):
        ok = (isinstance(seg, (list, tuple)) and len(seg) == 2
              and isinstance(seg[0], str))
        fixed = None
        if ok:
            st = seg[1]
            if not (isinstance(st, dict)
                    and all(isinstance(v, _STYLE_VAL_TYPES) for v in st.values())):
                fixed = (seg[0], {})
        if ok and fixed is None:
            if out is not None:
                out.append(seg)
            continue
        if out is None:
            out = list(row[:i])
        if fixed is not None:
            out.append(fixed)
    return row if out is None else out


def _sane_rows(rows):
    """`screen` 의 rows 전체 — 리스트가 아니면 빈 화면, 행 수는 격자 상한까지."""
    if not isinstance(rows, list):
        return []
    return [_sane_row(r) for r in rows[:_LAYOUT_MAX_DIM]]


def _sane_cursor(cur):
    """커서는 정수 둘(`[x, y]`)만 받는다 — 아니면 None(커서 없음, 검수 pytmux-34 #3)."""
    if (isinstance(cur, (list, tuple)) and len(cur) == 2
            and all(isinstance(v, int) and not isinstance(v, bool)
                    and -_LAYOUT_MAX_DIM <= v <= _LAYOUT_MAX_DIM for v in cur)):
        return cur
    return None


# ── §5.4: PytmuxApp 책임별 믹스인(모듈 레벨) ─────────────────────────────────────
# 종전 build_client_app 팩토리 안 한 덩어리(거대 클래스)였던 PytmuxApp 의 응집된
# 메서드 군을 모듈 레벨 믹스인으로 분리한다. 믹스인은 client.py 의 모듈 전역(textual/
# rich 심볼·clientutil 헬퍼·ipc/i18n/plugins 등)을 그대로 공유하므로 이름 해석이
# 깨지지 않는다(팩토리 지역인 config/session_name 은 __init__ 에서만 쓰여 분리 대상
# 메서드와 무관). PytmuxApp 은 이 믹스인들을 상속하고, 렌더/입력 코어(_composite·
# on_key·_run_command 등 강결합 메서드)는 클래스 본문에 남긴다. self 경유 호출은 MRO
# 로 그대로 동작한다 — 거동 불변, 위치만 분리.
class _ClipboardMixin:
    """OS 클립보드/페이스트 버퍼 연동(copy/paste·이미지 경로 폴백·버퍼 선택)."""

    def copy_text(self, text):
        # 서버 페이스트 버퍼(빠름)는 즉시, OS 클립보드 복사는 워커로.
        self.send_cmd("set_buffer", text=text)
        # clientclip.copy 는 pbcopy/xclip/PowerShell 등 외부 도구라 수백 ms~수초
        # 걸린다(특히 Windows PowerShell cold start 0.5~2s, 상한 5s). 마우스 드래그
        # 복사(기본 on)는 드래그를 놓을 때마다 불려, 이벤트 루프에서 동기로 돌리면
        # 그때마다 UI 가 멈춘다. paste 와 같은 to_thread 패턴으로 오프로드하고 완료
        # 콜백에서 '복사됨' 메시지를 띄운다(검수 M-4).
        #
        # pytmux-667: 워커가 겹쳐 돌면(연달아 드래그) **늦게 끝난 앞의 복사가 새 내용을
        # 덮었다** — 세대 번호를 매겨 `_do_copy_text` 가 차례로 돌리고 낡은 것은 버린다.
        self._copy_gen = getattr(self, "_copy_gen", 0) + 1
        self.run_worker(self._do_copy_text(text, self._copy_gen),
                        exclusive=False)

    def copy_selection_text(self, text, cols=0, first_col=0):
        """**마우스 선택** 텍스트를 클립보드로 — copy_text 앞에 `copy-unwrap` 을 끼운다.

        선택 텍스트에는 앱(Claude Code 등)이 스스로 접은 줄바꿈과 그에 딸린 매달림
        들여쓰기가 섞여 있어 셸/입력창에 그대로 붙여넣을 수 없었다(제보 2026-07-30).
        켜져 있으면(기본 on) 여기서 펴서 넣는다. `cols` = 선택이 일어난 패널의 내용
        폭, `first_col` = 첫 줄의 시작 열(둘 다 접힘 판정 근거) — 폭을 모르면 판정
        불가로 원문 그대로 간다. 알림 로그 복사 등 마우스 밖 경로는 종전대로
        copy_text 를 직접 부른다(펴지 않는다)."""
        if text and getattr(self, "copy_unwrap", True):
            text = unwrap_copy_text(text, cols, first_col)
        if text:
            self.copy_text(text)

    # `copy_range` 를 보낸 뒤 회신(`selection`)을 기다리는 시간(초). 서버 추출은 ms 단위라
    # 넉넉하다 — 이보다 늦게 온 회신은 물은 것이 아니라고 보고 버린다.
    _SELECTION_WAIT = 30.0

    def _expect_selection(self):
        """`copy_range` 를 보냈다 — 다음 `selection` 회신 하나를 받아들인다(검수 pytmux-34 #5).

        종전에는 `selection` 을 **요청 여부와 상관없이** OS 클립보드·서버 버퍼에 넣었다.
        원격 탭에서는 그 회신이 그 링크를 보는 **모든 뷰어**에게 가서 남의 선택이 내
        클립보드를 덮었고, 악성 상류는 아무 때나 `selection` 을 보내 `set-clipboard off`
        까지 우회했다. 멱등이다(같은 요청에 두 자리가 세워도 회신 하나만 받는다)."""
        self._selection_wait_until = time.monotonic() + self._SELECTION_WAIT

    def _take_selection_reply(self) -> bool:
        """지금 온 `selection` 이 내가 물은 것인가 — 그렇다면 기다림을 내리고 True."""
        until = getattr(self, "_selection_wait_until", 0.0)
        self._selection_wait_until = 0.0
        return bool(until) and time.monotonic() <= until

    def _apply_remote_clipboard(self, data):
        """서버가 넘긴 OSC 52 본문(base64)을 이 기계의 OS 클립보드에 넣는다.

        ⛔ **`copy_text` 를 쓰지 않는다.** 그쪽은 서버 페이스트 버퍼에도 쓰고 「N자
        복사됨」을 띄우는데, 이것은 **사용자가 한 복사가 아니라 앱이 한 복사**다. 서버
        버퍼까지 덮으면 사용자가 방금 고른 것이 앱의 선택으로 조용히 바뀌고, 매번
        토스트가 뜨면 (auto-copy on select 처럼) 선택할 때마다 화면이 시끄럽다.

        못 푸는 값(잘린 base64·비-UTF8)은 **조용히 버린다** — 앱이 보낸 쓰레기 때문에
        클라가 죽거나 사용자의 클립보드가 깨지면 안 된다."""
        if not isinstance(data, str) or not data:
            return
        try:
            text = base64.b64decode(data, validate=True).decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            return
        if text:
            self._copy_to_os_clipboard(text)

    def _apply_user_clipboard(self, data):
        """서버가 넘긴 **사용자 복사**(base64)를 드래그 복사와 같은 길로 넣는다(pytmux-706).

        `_apply_remote_clipboard` 와 다른 점: 이것은 사용자가 누른 복사라 «N자 복사됨» 을
        띄우고 페이스트 버퍼도 채운다(`copy_text`). 못 푸는 값은 버린다(같은 규율)."""
        if not isinstance(data, str) or not data:
            return
        try:
            text = base64.b64decode(data, validate=True).decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            return
        if text:
            self.copy_text(text)

    def _copy_to_os_clipboard(self, text):
        """푼 글을 OS 클립보드에 넣는다(워커 — pbcopy/PowerShell 은 느리다).

        `_apply_remote_clipboard` 에서 **디코드와 갈라 둔** 이유는 시험이 「무엇을
        풀었나」를 볼 자리가 필요해서다. 코루틴을 닫아 버리면 「불렸다」만 보이고
        base64 를 거꾸로 풀어도 초록이 된다(공허 통과)."""
        self.run_worker(asyncio.to_thread(clientclip.copy, text),
                        exclusive=False)

    async def _do_copy_text(self, text, gen=None):
        # 한 번에 하나씩(pytmux-667). 차례를 기다리는 사이 더 새 복사가 들어왔으면 이
        # 복사는 하지 않는다 — 클립보드에는 언제나 **마지막에 고른 것**이 남는다.
        lock = getattr(self, "_copy_lock", None)
        if lock is None:
            lock = self._copy_lock = asyncio.Lock()
        async with lock:
            if gen is not None and gen != getattr(self, "_copy_gen", gen):
                return
            clip = await asyncio.to_thread(clientclip.copy, text)
        # 클립보드에 못 넣었으면 그렇다고 말한다. 종전에는 접미사만 빠진 「복사됨」이라
        # 실패가 성공처럼 보였다(붙여넣으면 옛 내용).
        self.display_message(
            i18n.t("msg.copied_chars", n=len(text))
            + i18n.t("msg.clipboard_suffix" if clip
                     else "msg.clipboard_failed_suffix"))

    def paste_os_clipboard(self):
        """OS 클립보드 내용을 활성 패널에 붙여넣는다(명령 `paste-clipboard`, Ctrl+V).

        - **텍스트**: 직접 읽어 bracketed 패스스루로 패널에 주입한다(우선).
        - **이미지**(§10-A #11): 클라이언트는 PTY 너머로 비트맵을 옮길 수 없으므로,
          클립보드 이미지를 **임시 PNG 파일로 저장**하고 그 **파일 경로 문자열**을
          패널에 붙여넣는다(결정 ① — Claude Code CLI 등은 경로를 첨부 이미지로 인식).
          파일은 클라이언트 머신에 생기므로 클라이언트=서버(로컬)일 때 유효하다.
          저장에 실패하면(도구 부재/원격 등) 내부 앱이 **공유 OS 클립보드**에서 직접
          읽도록 Alt+V(=ESC v) 키스트로크로 폴백한다."""
        # 클립보드 읽기/이미지 저장은 PowerShell 등 외부 도구라 수백 ms~수초
        # 걸린다. 이벤트 루프에서 동기로 돌리면 화면이 멈춘 듯 보이고, 그동안 친
        # 키가 붙여넣기 끝난 뒤 패널로 새어 들어간다(요청). 그래서 ① 즉시 안내
        # 메시지를 띄우고 ② 실제 IO 는 워커(thread)로 돌려 루프를 안 막으며 ③
        # 끝날 때까지 ESC 외 키를 무시한다(on_key 의 _pasting 가드). 진행 중 재호출 무시.
        if self._pasting:
            return
        self._pasting = True
        self.display_message(i18n.t("msg.paste_in_progress"))
        self.run_worker(self._do_paste_clipboard(), exclusive=False)

    def _active_compose_screen(self):
        """열려 있는 작성창(ComposePromptScreen)을 돌려준다(스택 어디든, 위에서부터).
        없으면 None. 붙여넣기(텍스트/이미지 경로)를 활성 패널이 아니라 **작성창으로**
        넣을지 판단하는 데 쓴다 — 작성창이 떠 있을 땐(esc→Insert) 프롬프트가 아니라
        작성 버퍼에 넣어야 붙여넣은 요소가 작성창에 그대로 유지된다(사용자 요청)."""
        from .clientscreens import ComposePromptScreen
        for scr in reversed(self.screen_stack):
            if isinstance(scr, ComposePromptScreen):
                return scr
        return None

    def _paste_image_path(self, path, compose, active):
        """이미지 파일 경로를 붙여넣는다.

        작성창이 열려 있으면 커서 위치에 **경로 텍스트**로 넣는다(pytmux 는 작성창
        TextArea 에 썸네일을 못 그리므로 이미지=경로 텍스트로 표현 — 사용자 확인).
        적용(Ctrl+S) 시 그 경로가 통째 붙여넣어져 Claude 가 다시 첨부 이미지로 인식한다.

        작성창이 없으면 활성 패널에 붙여넣고, **현재 프롬프트 추정(_prompt_buf)에도
        경로를 기록**한다. Claude 는 경로를 `[Image #N]` 첨부로 바꿔 화면에서 원본
        경로를 되돌릴 수 없으므로(사용자 확인), 클라가 붙여넣은 경로를 스스로 추적해야
        이후 esc→Insert 작성창 시드에 이미지가 '딸려온다'(붙여넣기는 on_paste/on_key
        패스스루를 안 거쳐 추적에서 누락되던 지점)."""
        if compose is not None:
            compose.paste_text(path)
            return
        self.send_cmd("paste", text=path)
        self._compose_track_input(active, path.encode("utf-8", "replace"))

    async def _do_paste_clipboard(self):
        try:
            # 작성창(esc→Insert)이 떠 있으면 프롬프트가 아니라 작성 버퍼로 라우팅한다
            # (요청: 팝업이 열린 상태에서 esc→:→paste-clipboard 로 이미지/텍스트를
            #  팝업에 넣고, 팝업으로 돌아가도 그대로 유지). active 는 작성창이 없을 때만 쓴다.
            compose = self._active_compose_screen()
            active = self.layout.get("active")
            txt = await asyncio.to_thread(clientclip.paste)
            if txt:
                # §2.13: OS 네이티브 선택은 복사 시점에 못 막으므로, 다시 들어오는
                # 이 명시적 클립보드 경로에서 패널 테두리(박스드로잉) 오염을 제거한다.
                # 터미널 bracketed paste(on_paste)는 의도적 표 붙여넣기 보존 위해 제외.
                if getattr(self, "strip_box_drawing", True):
                    txt = strip_box_drawing(txt)
                if compose is not None:
                    compose.paste_text(txt)   # 작성창 커서에 삽입(요청)
                else:
                    self.send_cmd("paste", text=txt)
                return
            if await asyncio.to_thread(clientclip.has_image):
                path = await asyncio.to_thread(clientclip.save_image)
                if path:
                    rhost = self._active_remote_host()
                    if rhost:
                        # 원격 탭: scp 로 원격 /tmp/ 에 복사 후 원격 경로를 붙여넣는다.
                        remote_path = "/tmp/" + os.path.basename(path)
                        ok = await asyncio.to_thread(
                            clientclip.scp_to_remote, rhost, path, remote_path)
                        if ok:
                            self._paste_image_path(remote_path, compose, active)
                            self.display_message(
                                i18n.t("msg.paste_image_remote", path=remote_path))
                        else:
                            # SCP 실패 시 로컬 경로 폴백 + 경고
                            self._paste_image_path(path, compose, active)
                            self.display_message(
                                i18n.t("msg.paste_image_remote_fail", path=path))
                    else:
                        # 로컬 탭: 경로를 붙여넣어 앱이 첨부 이미지로 인식하게 한다(결정 ①).
                        self._paste_image_path(path, compose, active)
                        self.display_message(
                            i18n.t("msg.paste_image_path", path=path))
                    return
                # 폴백: 내부 앱이 공유 클립보드에서 직접 읽도록 Alt+V. 단 작성창엔
                # 경로 없인 이미지를 넣을 수 없으니(Alt+V 는 앱 전용) 안내만 한다.
                if compose is not None:
                    self.display_message(i18n.t("msg.paste_image_compose_fail"))
                else:
                    self.send_input(b"\x1bv")   # ESC v = Alt+V
                    self.display_message(i18n.t("msg.paste_image_app"))
                return
            self.display_message(i18n.t("msg.clipboard_empty"))
        finally:
            self._pasting = False

    def choose_buffer(self):
        self._want_buffers = True
        self.send_cmd("request_buffers")

    def _open_choose_buffer(self, items):
        def handle(idx):
            if idx is not None:
                self.send_cmd("paste_buffer", index=idx)
        self.push_screen(ChooseBufferScreen(items), handle)


class _StatusFocusMixin:
    """ESC 모드의 하단 상태바 버튼 포커스 동선(←→ 순환·Enter 실행·복귀). 상태바에
    실제 그려진 버튼만 대상으로 편입한다(usage/notices/host/clock/date/perm)."""

    def _status_buttons(self):
        """ESC 모드 하단 포커스에서 ←→ 로 순환할 대상 키 목록(현재 화면에 있는
        것만, 왼→오 시각 순서). 사용량은 Claude 활성 시(REC 정거장은 pytmux-930 에서
        출력 캡처와 함께 걷었다). host(ssh:서버명)·clock(시계)·date(달력)는 우측 상태에 그려질
        때, perm("auto mode on" footer)은 활성 Claude 패널에 권한모드 footer 가
        보일 때만 편입한다(요청)."""
        sb = self.status
        btns = []
        # 수동 닫기 메시지(remote-attach 핸드셰이크 실패 등)가 떠 있으면 줄 전체를
        # 덮으므로, 그때는 메시지 닫기('msg')만 포커스 대상으로 둔다(요청).
        # §10-8: 메시지가 줄을 덮는 동안에도 **이력으로 갈 수 있어야** 하므로
        # 배지가 그려져 있으면 'notices' 를 함께 준다(msg 의 Enter=닫기는 그대로).
        if sb.message is not None and getattr(self, "_msg_dismissable", False):
            return (["msg", "notices"] if getattr(sb, "_notices_zone", None)
                    else ["msg"])
        # (모델 배지 `model` 은 pytmux-884 에서 동선을 떠났다 — 열던 고르개가 없다 · §13 Q3.)
        if getattr(sb, "_usage_zone", None):
            btns.append("usage")
        # §10-8 알림 이력 배지 — 우측 배지열의 **왼쪽 끝**(시각 순서 = 순환 순서 규칙).
        if getattr(sb, "_notices_zone", None):
            btns.append("notices")
        if getattr(sb, "_host_zone", None):
            btns.append("host")
        if getattr(sb, "_clock_zone", None):
            btns.append("clock")
        if getattr(sb, "_date_zone", None):
            btns.append("date")
        # 활성 패널의 권한모드 footer("auto mode on")도 같은 동선에 편입(요청).
        # _perm_zone 은 Claude 렌더가 채운다(`claude.init_client` 가 세운 dict).
        act = self.layout.get("active")
        if act is not None and act in self._perm_zone:
            btns.append("perm")
        return btns

    def _enter_status_focus(self):
        """최하단 패널에서 ↓ → 상태바 버튼 포커스 진입(요청). 버튼이 없으면 무동작."""
        btns = self._status_buttons()
        if not btns:
            return False
        self._set_status_focus(btns[0])
        return True

    def _set_status_focus(self, key):
        """하단 포커스 대상을 key 로 바꾸고 다시 그린다. 상태바 버튼은
        focus_btn 으로 강조하고, perm("auto mode on" footer)은 패널 footer 줄에
        그려지므로 _composite 로 강조한다(둘 다 갱신)."""
        self._status_focus = key
        self.status.focus_btn = key
        self.status.refresh()
        self._composite()   # perm footer 포커스 강조(요청)

    def _exit_status_focus(self):
        self._status_focus = None
        self.status.focus_btn = None
        self.status.refresh()
        self._composite()

    def _handle_status_focus(self, event):
        """상태바 버튼 포커스 동선: ←→ 버튼 순환, Enter 실행, ↑/Esc/그 외 복귀."""
        k = event.key
        btns = self._status_buttons()
        if not btns:               # 버튼이 사라짐 → 포커스 해제
            self._exit_status_focus()
            return
        cur = self._status_focus if self._status_focus in btns else btns[0]
        if k in ("left", "right"):
            i = (btns.index(cur) + (1 if k == "right" else -1)) % len(btns)
            self._set_status_focus(btns[i])
        elif k == "enter":
            act = self.layout.get("active")
            self._exit_status_focus()
            self._exit_esc()
            if cur == "msg":
                self._dismiss_message()   # 메시지 위에서 Enter → 즉시 닫기(요청)
            elif cur == "notices":
                self.open_notice_history()   # §10-8 지나간 알림 다시 보기
            elif cur == "usage":
                # 마우스 클릭(clientwidgets _usage_zone)과 같다 — 사용량을 지금 다시 부른다
                # (pytmux-884 · 시나리오 §13 Q2 · 화면은 안 연다).
                self.refresh_claude_usage()
            elif cur == "host":
                self.show_status_tabs(initial=2)   # 서버 탭(#12, host 클릭과 동일)
            elif cur == "clock":
                self.toggle_clock(act)             # 시계 오버레이 토글
            elif cur == "date":
                self.toggle_calendar(act)          # 달력 오버레이 토글
            elif cur == "perm":
                self.open_perm_mode(act)           # 권한모드 선택 팝업
        elif k in ("up", "escape"):
            self._exit_status_focus()   # 패널로 복귀(esc 모드 유지)
            if k == "escape":
                self._exit_esc()
        else:
            self._exit_status_focus()


class _ChooseScreensMixin:
    """선택 팝업 열기 묶음 — 탭/패널 트리(전환·종료), 통합 상태 탭(서버),
    저장 레이아웃 목록. 서버에 목록을 요청하고 회신을 ChooseScreen 으로 띄운다."""

    def request_tree(self, purpose="choose"):
        self._want_tree = True
        self._tree_purpose = purpose   # "choose"(전환/종료) | "status_tabs"
        self.send_cmd("request_tree")

    def _open_status_tabs(self, tree):
        """서버 정보를 탭 팝업으로 연다(#10, §10-A #12).

        종전에는 기능이 기여한 탭(rec 의 '출력 캡처(REC)' 탭과 그 [c]/[o] 동작)이 앞에 섰다 —
        그 유일한 기여자가 pytmux-930 에서 출력 캡처와 함께 은퇴해 지금은 서버 탭 하나다.
        `_status_tab_initial` 은 범위 밖이면 끝 탭으로 클램프한다(host 클릭 initial=2 가
        서버 탭에 안착)."""
        server = self._server_info_lines()
        initial = getattr(self, "_status_tab_initial", 0)
        tabs = []
        actions = {}
        # 탭 이름도 카탈로그로(pytmux-654 — 종전 글자 그대로라 en 에서도 「서버」였다).
        tabs.append((i18n.t("dialog.status_tab_server"), server))
        initial = max(0, min(initial, len(tabs) - 1))
        self.push_screen(InfoTabsScreen(
            tabs, initial=initial, title=i18n.t("dialog.status_title"),
            actions=actions))

    def _open_choose_tree(self, tree):
        def handle(res):
            if not res:
                return
            act, e = res
            self.send_cmd("select_window", index=e["index"])
            if e["kind"] == "pane":
                self.send_cmd("select_pane_id", id=e["pid"])
            if act == "kill":
                if e["kind"] == "win":
                    self.confirm_kill_tab()
                else:
                    self.open_prompt("confirm", "kill-pane? (y/N)",
                                     action=lambda: self.send_cmd("kill_pane"))
        self.push_screen(ChooseTreeScreen(tree), handle)

    # ---- 전역 검색(esc f · 메뉴 search_all — pytmux-27 ①) ----
    def search_all(self):
        """열린 **모든 탭·패널**을 가로지르는 검색 — 먼저 검색어를 묻는다.

        스크롤백 검색(`/`)과 입구를 나눠 둔 이유: 그쪽은 "이 패널 안에서 다음 히트로"
        라 결과 화면이 없고, 이쪽은 "어느 탭 어느 패널이었더라"를 **고르는** 일이다.
        같은 프롬프트에 얹으면 Enter 한 번의 뜻이 두 개가 된다."""
        self.open_prompt("search_all", i18n.t("search.all_prompt"))

    def _open_plugin_list(self, msg):
        """서버가 지은 **목록 판**(Tier C `kind:"list"`)을 그린다(pytmux-705 · 턴 목록 판).

        같은 `id` 의 판이 이미 떠 있으면 제자리에서 바꾼다(서버가 동작 뒤 새 스펙을 준다).
        누른 키는 `plugin_action` 으로 서버에 묻는다 — 행동은 서버가 정한다."""
        from .clientspec import PluginListScreen
        sid = str(msg.get("id") or "")
        for scr in reversed(self.screen_stack):
            if isinstance(scr, PluginListScreen) and scr.sid == sid:
                scr.apply(msg)
                return

        def send(do, row, key):
            self.send_cmd("plugin_action", id=sid, do=do, row=row, input=key)
        self.push_screen(PluginListScreen(msg, send))

    def _open_plugin_confirm(self, msg):
        """서버가 낸 확인 판(`plugin_screen` kind `confirm`) — GUI 의 `SpecAsk` 확인과 같은 계약:
        「닫기」면 `keys.enter` 액션을 `input="y"` 로 돌려주고, 취소면 아무것도 안 보낸다.
        종전에는 이 모양을 글 판(`InfoScreen`)으로 떨어뜨려 물음에 답할 길이 없었다
        (pytmux-1006 — 앱이 도는 패널·탭을 명령으로 닫을 때의 확인이 첫 손님이다)."""
        from . import clientspec
        sid = str(msg.get("id") or "")
        keys = msg.get("keys") if isinstance(msg.get("keys"), dict) else {}
        act = keys.get("enter")
        # 글은 서버가 지었지만 **이 클라의 로케일로** 읽는다 — 정본의 다른 스펙 판(목록·글)과
        # 같은 한 길이다(`clientspec.say` · pytmux-1046 후속). 되돌릴 수 없는 것 앞의 물음이라
        # 무엇을 닫는지가 그 사람의 말로 보여야 한다.
        title = clientspec.say(msg, "title")
        note = clientspec.say(msg, "note")
        text = title + ("\n" + note if note else "")

        def yes():
            if act:
                self.send_cmd("plugin_action", id=sid, do=act, row=0, input="y")
        self.confirm_popup(text, action=yes, danger=True)

    def _close_plugin_list(self, sid):
        """서버가 판을 닫으라 했다 — 그 id 의 목록 판이 맨 위면 내린다."""
        from .clientspec import PluginListScreen
        top = self.screen
        if isinstance(top, PluginListScreen) and top.sid == sid:
            top.dismiss()

    def _open_plugin_text(self, msg):
        """서버가 지은 **글 판**(Tier C `kind:"text"`)을 정본에서 그린다(pytmux-468).

        # 왜 정본에 이 자리가 필요했나

        서버는 화면 스펙을 여럿 짓는데(`plugins/*/screenspec.py`) 그것을 그리는 것은
        **GUI 뿐**이었다. 그래서 「스펙 한 벌이면 두 클라가 같은 것을 그린다」는 절반만
        참이었고, 같은 판을 정본에도 내려면 매번 Textual 화면을 손으로 하나 더 써야 했다
        — 그 비용이 2026-07-28 결정(«파서는 클라 하나»)의 근거이기도 했다.

        # 무엇을 그리나

        `InfoScreen` 이 곧 이 판의 그림이다(제목 · 줄들 · 아무 키나 닫기 · ↑↓ 스크롤) —
        정본이 `show-options`·`version`·`restart-check` 에 이미 쓰는 그 판이다.

        ⛔ **모르는 `kind` 를 조용히 버리지 않는다** — 목록·표는 아직 각자 화면이라 여기서
        안 받고, 대신 그 사실을 알림 한 줄로 말한다. 조용한 누락이 이 저장소의 상습
        결함이다(설계 §8-5 · 서버 쪽 `plugin_open` 회신이 같은 규율을 지킨다).
        """
        from . import clientspec
        from .clientscreens import InfoScreen
        kind = str(msg.get("kind") or "")
        # 제목·본문·꼬리줄은 **이 클라의 로케일로** 읽는다(`clientspec.say*` · pytmux-1046 후속)
        # — 서버는 늘 ko 로 짓는다. ko 클라에서는 서버가 지은 글 그대로다.
        title = clientspec.say(msg, "title")
        if kind != "text":
            self.display_message(
                i18n.t("pscreen.kind_not_drawn",
                       "이 판은 아직 정본에서 못 그린다: {id} ({kind})")
                .replace("{id}", str(msg.get("id") or "?")).replace("{kind}", kind or "?"),
                severity="warn")
            return
        body = str(msg.get("text") or "")
        # 크기 상한(검수 2026-09-04 S4) — 수 MB 짜리 판 하나가 줄마다 래핑하는 동안 UI 가
        # 멎는다. 사람이 읽을 판에 그보다 긴 글은 없다.
        if len(body) > _TIER_C_MAX_CHARS:
            body = body[:_TIER_C_MAX_CHARS]
        # 자른 **뒤에** 옮긴다 — 앞에서부터 자르므로 줄 재료(`line<k>`)의 번호는 안 밀린다.
        body = clientspec.say_text(msg, body)
        lines = body.splitlines() or [clientspec.say(msg, "note")]
        if len(lines) > _TIER_C_MAX_LINES:
            lines = lines[:_TIER_C_MAX_LINES] + ["…"]
        # 힌트는 **마지막 줄**로 붙인다 — `InfoScreen` 에는 꼬리줄 칸이 따로 없고,
        # 그 판의 관례가 「아무 키나 닫기」라 안 붙이면 무엇을 누를지 화면이 안 말한다.
        hint = clientspec.say(msg, "hint")
        if hint:
            lines = list(lines) + ["", hint]
        # `scroll_hint` 는 **스크롤될 때만** 붙는 토막이다(pytmux-478 ⑵). 서버는 이 판이
        # 몇 줄로 그려지는지 모르므로 두 토막을 따로 싣고, 붙일지는 판이 제 뷰포트를 재서
        # 정한다 — 다 들어가는 판에서 「↑↓ 스크롤」은 **할 수 없는 조작을 광고하는 것**이다.
        scr = InfoScreen(lines, title=title,
                         scroll_hint=clientspec.say(msg, "scroll_hint"),
                         # 꼬리줄이 없으면 토막은 제 줄로(검수 T-4).
                         scroll_hint_own_line=not hint)
        scr._from_plugin_screen = True
        # ★ 판은 **한 장만** 쌓는다(검수 pytmux-34 #9). `plugin_screen` 은 요청 없이도
        #   올 수 있고(서버 쪽 훅·푸터 존 — 그래서 `_want_*` 같은 「내가 물었나」 표시를
        #   못 세운다) 릴레이 필터도 없어, 상류가 반복해 보내면 모달이 수천 겹 쌓였다.
        #   맨 위가 이미 플러그인 판이면 **바꿔 끼운다** — 사용자가 다른 판을 그 위에
        #   올린 경우만 새로 쌓이므로 개수는 사람의 조작 수로 묶인다.
        #   ⚠ 아직 마운트 전인 판은 pop 하지 않는다 — 떼어 낸 뒤에 on_mount 가 돌아
        #   `NoMatches(ListView)` 로 앱이 죽는다(같은 틱에 두 통이 오면 그렇다). compose
        #   전이므로 그 판의 재료만 새 것으로 갈아 끼우면 새 글로 그려진다.
        top = self.screen
        if getattr(top, "_from_plugin_screen", False):
            if not top.is_mounted:
                for k in ("_lines", "_title", "_scroll_hint", "_scroll_hint_own_line"):
                    setattr(top, k, getattr(scr, k))
                return
            self.pop_screen()
        self.push_screen(scr)

    def _open_search_results(self, msg):
        """결과 판을 열고, 고른 줄의 자리로 서버에 점프를 시킨다.

        점프하면 뷰가 라이브 하단을 벗어나므로 **스크롤 모드로 들어간다** — 거기서
        n/N 으로 그 패널 안을 계속 훑고 ↑↓/PgUp 로 주변을 읽다가 Esc/q/Enter 로
        하단에 복귀한다(esc ctrl+↑/↓ 프롬프트 점프와 같은 규약).

        `route`(pytmux-27 ②)는 그 줄이 사는 **원격 홉 사슬**이다 — 로컬 히트면 빈
        리스트이고, 원격이면 서버가 그 첫 홉으로 보기를 돌려 나머지를 릴레이한다.
        클라는 사슬을 해석하지 않고 **받은 것을 그대로 되돌려준다**: 좌표계를 아는
        것은 그것을 만든 서버들이지 화면이 아니다."""
        def handle(it):
            if not it:
                return
            self.send_cmd("search_goto", wid=it.get("wid"), win=it.get("win"),
                          pane=it.get("pane"), line=it.get("line"),
                          route=it.get("route") or [],
                          query=msg.get("query", ""))
            self.mode = "scroll"
            self.status.refresh()   # 모드가 바뀌었으니 상태줄을 다시 그린다
        self.push_screen(SearchResultsScreen(msg), handle)

    # ---- 탭 스위처(esc → Tab) ----
    def open_tab_switcher(self):
        """열려 있는 탭 목록을 띄워 Tab/Shift+Tab 으로 고르고 Enter 로 전환한다
        (사용자 요청 2026-07-15 — Alt+Tab 동선). 첫 화면부터 **다음 탭**이 선택돼
        있어 'esc Tab Enter' 가 곧 '다음 탭으로 전환'이다.

        표시 순서·번호는 탭바와 같은 **시각 순서**(비고정→고정, _visual_tab_order)를
        쓴다 — 목록의 3번이 탭바의 3번, esc+3 과도 같은 탭이다(07-14 규약).
        탭이 하나뿐이면 고를 게 없어 열지 않는다(활성 탭 깜빡임으로 안내).

        07-16 확장: 로컬/원격은 색으로(원격=분홍 — 탭바와 같은 REMOTE_PINK 규약),
        핀 글리프(*)는 경고색으로 구분한다(스타일은 TabSwitcherScreen._row_text).
        패널 하위행은 서버 tree 회신로 **뒤늦게** 채운다 — 팝업 열림은 즉시이고
        (esc Tab Enter 리듬 보존), 회신이 오면 패널 2개 이상인 로컬 탭 밑에
        끼어든다. 패널 행에서 Enter=그 탭+그 패널로 전환.
        """
        tabs = list(self.tabbar.tabs)
        if len(tabs) < 2:
            self.tabbar.blink_active()
            return
        by_index = {t["index"]: t for t in tabs}
        order = [i for i in _visual_tab_order(tabs) if i in by_index]
        # 번호는 탭바 라벨과 **같은 수**다 — 고정 구역은 1 부터 다시 센다(pytmux-678).
        nums = _visual_tab_numbers(tabs)
        entries, initial = [], 0
        for pos, idx in enumerate(order):
            t = by_index[idx]
            mark = "▸" if t.get("active") else " "
            pin = "* " if t.get("pinned") else ""     # 탭바와 같은 핀 글리프
            if t.get("kind") == "content":            # 콘텐츠 탭 표식(탭바와 같은 글리프)
                pin += clientcontent.CONTENT_GLYPH + " "
            # 원격(⇄) 탭은 이름에 이미 ⇄host: 접두사가 있고 분홍 글자로도 구분된다.
            entries.append({"kind": "tab", "index": idx,
                            "label": f"{mark} {pin}{nums.get(idx, pos + 1)}:{t.get('name', '')}",
                            "remote": bool(t.get("remote")),
                            "pinned": bool(t.get("pinned")),
                            "active": bool(t.get("active"))})
            if t.get("active"):
                initial = (pos + 1) % len(order)     # 시작 선택 = '다음 탭'
        def handle(entry):
            if entry is not None:
                self.send_cmd("select_window", index=entry["index"])
                if entry.get("kind") == "pane":
                    self.send_cmd("select_pane_id", id=entry["pid"])
        scr = TabSwitcherScreen(entries, initial=initial)
        self.push_screen(scr, handle)
        # 패널 하위행 채움: 회신(t=tree, purpose=tab_switcher)이 오면 add_panes.
        self._tabsw_screen = scr
        self.request_tree(purpose="tab_switcher")

    def _fill_tab_switcher_panes(self, tree):
        """tree 회신 → 열려 있는 탭 스위처에 패널 하위행 주입. 스위처가 이미 닫혔으면
        무시. tree 는 서버의 **전 세션**을 담으므로 내 세션(상태줄이 아는 이름)만
        골라 {탭 index: panes} 로 좁힌다 — 다른 세션의 같은 index 창이 패널을
        오염시키지 않게.

        원격(⇄) 탭 패널은 로컬 tree 에 없다(상류에 있음). 대신 상류 status 가 창마다
        실어 준 경량 요약(_switcher_panes→_remote_tabs→windows[].panes)이 탭바 탭
        dict 에 병합돼 있으므로, 그 병합 전역 index 로 함께 주입한다 — 로컬은 tree,
        원격은 status 라는 각자의 채널로 채워 한 번의 add_panes 에 합류시킨다."""
        scr = getattr(self, "_tabsw_screen", None)
        if scr is None or not scr.is_attached:
            return
        mine = self.status.session or self.session_name
        panes_by_index = {}
        for s in tree.get("sessions", []):
            if mine and s.get("name") != mine:
                continue
            for w in s.get("windows", []):
                panes_by_index.setdefault(w["index"], w.get("panes"))
        # 원격 탭 패널: 탭바 병합 status 에서 (전역 index → panes). tree 로컬 index 와
        # 겹치지 않는 병합 index 라 setdefault 로 로컬을 덮지 않는다.
        for t in self.tabbar.tabs:
            if t.get("remote") and isinstance(t.get("panes"), list):
                panes_by_index.setdefault(t["index"], t["panes"])
        self.call_later(scr.add_panes, panes_by_index)

    # ---- 레이아웃 저장/불러오기 ----
    def save_layout_prompt(self):
        self.open_prompt("save_layout", i18n.t("screen.save_layout_prompt"))

    def request_layouts(self, mode):
        """저장된 레이아웃 목록을 요청(mode: 'over'=현재 탭 덮어쓰기, 'new'=새 탭)."""
        self._want_layouts = mode
        self.send_cmd("list_layouts")

    def _open_choose_layout(self, names, mode):
        title = (i18n.t("screen.layout_to_new") if mode == "new"
                 else i18n.t("screen.layout_to_over"))

        def handle(name):
            if name:
                self.send_cmd("load_tab_layout", name=name,
                              new=(mode == "new"))
        self.push_screen(ChooseLayoutScreen(names, title), handle)

    # ---- 원격 탭 → 현재 원격 탭에 pane 으로 머지(피커) ----
    def merge_remote_tab_picker(self):
        """같은 원격 서버(호스트)의 **다른 원격 탭**을 지금 보는 원격 탭에 pane 으로
        머지한다 — 드래그 머지(TabBar.on_mouse_up)의 키보드/명령 대체 경로(§1.7-c
        예외). 지금 보는 탭이 원격이 아니면 안내만. 같은 호스트의 다른 원격 탭을
        피커로 띄우고, 고르면 그 탭의 활성 패널을 현재 활성 패널 옆에 분할로 붙인다:
        `select_pane_id`(대상=현재 활성 패널) + `join_pane(src=전역 index, orient)`.
        서버 remote_relay_join 이 전역 src→원격 로컬 index 변환·업스트림 릴레이하고
        원격 서버가 실제 트리를 합친다(원격끼리라 로컬 트리 불변)."""
        host = self._active_remote_host()
        if host is None:
            self.display_message(i18n.t("msg.merge_remote_not_remote"))
            return
        # 같은 호스트의 다른(=활성 아닌) 원격 탭만 후보. _tab_host 로 병합 탭바 이름
        # '⇄host:name' 에서 host 를 파싱(드래그 머지 _drag_merge_ok 와 동일 기준).
        items = [{"i": t["index"], "name": t.get("name", "")}
                 for t in self.tabbar.tabs
                 if t.get("remote") and not t.get("active")
                 and self.tabbar._tab_host(t["index"]) == host]
        if not items:
            self.display_message(i18n.t("msg.merge_remote_no_peers"))
            return
        dst = self.layout.get("active")   # 현재 활성 패널 = 머지 대상 패널

        def handle(res):
            if res is None:
                return
            src, orient = res
            if dst is not None:
                self.send_cmd("select_pane_id", id=dst)
            self.send_cmd("join_pane", src=src, orient=orient)
        self.push_screen(MergeRemoteTabScreen(items), handle)


_PytmuxAppMixins = (_ClipboardMixin, _NetReconnectMixin, _RestartVersionMixin,
                    _StatusFocusMixin, _ChooseScreensMixin, _CommandMixin, _InputMixin, _RenderMixin,
                    clientfeatures.FeatureAppMixin)


def build_client_app(sock_path: str, config: dict | None = None,
                     session_name: str | None = None):
    config = config or {}
    # textual/rich 심볼은 모듈 최상위로 올렸다(§5.4 — 위 import 블록 주석 참조). 종전
    # 여기 지연 import 는 clientwidgets/clientscreens 가 이미 textual 을 끌어와 기동
    # 비용 절감 효과가 없었고, 모듈 레벨 믹스인이 이 심볼을 참조하려면 최상위라야 한다.

    class PytmuxApp(*_PytmuxAppMixins, App):
        ENABLE_COMMAND_PALETTE = False
        # Textual 기본 App 은 ctrl+q 를 priority quit 으로 바인딩한다 — 이걸 덮어
        # 종료가 아니라 활성 패널로 전달한다(앱 종료는 detach 명령으로만). #25
        BINDINGS = [Binding("ctrl+q", "ctrl_q", show=False, priority=True)]
        CSS = """
        Screen { layout: vertical; }
        #tabbar { width: 100%; height: 1; }
        #view { width: 100%; height: 1fr; }
        #status { width: 100%; height: 1; }
        """

        def __init__(self, sock_path: str):
            super().__init__()
            # ★ **ANSI 색을 옮겨 적을 팔레트는 «표준»이다**(pytmux-205 · clientutil).
            # Textual 기본값은 `ansi_theme_dark = MONOKAI` 라, 앱이 낸 ANSI 색이 그
            # 테마의 hex 로 바뀌어 나간다 — 실측(2026-08-22): 패널의 `ESC[31m` 이
            # `38;2;244;0;95`(#f4005f 자홍) · `ESC[90m` 이 `38;2;98;94;76`(#625e4c
            # 올리브). 제보 화면의 그 두 색이 **정확히 이것**이다.
            # ⛔ `ansi_color=True`(필터 끄기)로는 못 고친다 — 실측하면 색이 팔레트로
            # 나가는 게 아니라 **통째로 빠진다**(`39;49`). 그래서 끄지 않고 **바꾼다**.
            self.ansi_theme_dark = ANSI_PALETTE_THEME
            self.ansi_theme_light = ANSI_PALETTE_THEME
            # §10-14: `NO_COLOR` 가 켜진 상자에서 Textual 의 Monochrome 필터가 렌더
            # 중 죽는다(상류 결함, upstream 미수정 — clientutil 참조). App.__init__ 이
            # 필터 목록을 만든 **직후** 안전판으로 갈아 끼운다. 그 변수가 없으면 무동작.
            harden_no_color_filters(self)
            # 검수 2026-09-04 S1 — 서버가 지은 글의 ESC·C1 이 단말에 닿기 전 한 자리에서
            # 막는다(모든 위젯의 렌더된 줄이 이 필터를 지난다 · clientutil 머리말).
            install_control_char_filter(self)
            # pytmux-608: 호스트 단말의 `ESC b`/`ESC f`(Alt+b·f · 맥 Option+←/→ 기본값)를
            # Textual 이 Ctrl+←/→ 로 접지 않게 하고, 우리 입력칸의 단어 이동은 alt+b/f 로 잇는다.
            install_alt_word_keys()
            self.sock_path = sock_path
            self.session_name = session_name
            self.reader = None
            self.writer = None
            # 기능 패키지(blocks·시계·달력·Claude·ncd …)의 클라 상태를 세운다. 진입점
            # (`toggle_clock`·`request_nc_list` …)은 앱 클래스의 메서드다
            # (`clientfeatures.FeatureAppMixin` · pytmux-811 S12 — 종전 `attach_client`).
            # 그 전에 기능 패키지를 전부 읽는다(pytmux-812 S13 · SC9) — 깨진 기능은 여기서
            # 크게 넘어진다(⛔ 삼키지 않는다 · 서버 `Server.__init__` 과 같은 자리).
            features.import_all()
            clientfeatures.init_state(self)
            # version 명령 팝업용(이 클라가 로드한 코드 버전·런치 시각). 버전 캡처는
            # ~수십 ms p4 호출이라 startup(첫 페인트) 핫패스를 막지 않게 on_mount 에서
            # executor 로 비동기 계산해 채운다(그 전까진 "…"). 업타임은 런치 시각 기준.
            self._boot_time = time.time()
            self._code_version = "…"
            # 작업 보존 재시작(re-exec): 서버가 {"t":"restarting"} 을 보내면 다음
            # 연결 끊김을 종료가 아닌 재접속으로 다룬다(docs/internal/RESTART_SCENARIO.md ⓔ).
            self._reconnecting = False
            # 전체 재시작(restart-all): 서버 re-exec 시 in-place 재접속 대신 **클라
            # 자신도 relaunch**(새 클라 코드로 재attach)하려는 요청. 끊김 처리에서
            # _relaunch 를 세우고 종료하면 run_client 가 os.execv 로 새 클라를 띄운다.
            self._relaunch_on_restart = False
            self._relaunch = False
            self._restart_cold_done = None
            self._restart_cold_succeeded = False
            self._restart_cold_bye = False
            self._restart_cold_disconnected = False
            self._restart_cold_error = None
            self._connected_server_token = None
            # Windows: restart-all 을 execv 대신 제자리 재접속으로 처리했음을 재접속
            # 완료 메시지에서 한 번 안내하기 위한 1회성 플래그(clientconn 참조).
            self._win_restart_note = False
            # restart-server/restart-all 은 실행 전 드라이런(request_restart_check)을
            # 먼저 돌린다. 회신(restart_check)이 올 때 어떤 재시작을 대기 중인지
            # ("server"|"all") 기억해 두고, 안전하면 곧장 실행, FAIL 이면 재확인 팝업.
            self._pending_restart = None
            # IPC 강제 재접속(§10 degraded 회복): 정체된 소켓을 버리고 새로 세울 때
            # 옛 reader 태스크가 EOF 로 깨어나 self.exit() 하지 않게 세대 번호로 구분
            # 한다. _start_reader 가 띄우는 각 reader 태스크는 자기 (reader, gen) 을
            # 들고 돌고, EOF 시 gen != _conn_gen 이면 이미 새 연결로 교체된 것이므로
            # 조용히 종료한다. _force_reconnecting = 재접속 진행 중(중복 트리거 방지).
            self._conn_gen = 0
            self._force_reconnecting = False
            # bye·핸드셰이크 거절로 이미 끝내는 중 — 뒤따르는 EOF 를 드롭으로 읽지 않는다.
            self._ending = False
            self.layout = {"panes": [], "dividers": [], "active": None,
                           "cols": 80, "rows": 24}
            self.pane_content = {}   # id -> (rows, cursor)
            self.pane_wrap = {}      # id -> set(soft-wrap 연속원 행 인덱스, 프레임 상대)
            # id -> 그 패널 뷰포트 **첫 행의 절대 인덱스**(서버 screen 메시지의 "top").
            # 마우스 드래그 선택을 절대 좌표로 들고 있게 해, 드래그 중 스크롤해도 선택이
            # 같은 텍스트를 계속 가리키게 한다(요청 2026-07-25). 구 서버는 이 필드를
            # 안 보내므로 키가 없으면 종전(화면 내) 선택으로 폴백한다.
            self.pane_top = {}
            # 호스트 단말의 kitty 그래픽으로 그림을 통과시킨다(pytmux-892 · `clientgfx`). 호스트가
            # 모르면 None — hello `caps` 에 `img` 가 안 실리고 출력 바이트도 지금과 같다.
            self.host_gfx = clientgfx.make(self)
            # id -> 대체 화면 여부. None 은 그 칸을 안 보내는 서버다.
            self.pane_alt = {}
            self.pane_view = {}
            # id -> 그 패널이 라이브에서 **위로 올라간 행수**(서버 프레임의 "scr",
            # 라이브면 필드 부재 = 0). `pane_top` 과 짝을 이뤄 "위로 갈 수 있는
            # 최대치 = top + scr" 를 준다.
            # ⚠ **이 클라는 지금 이 값을 그리는 데 안 쓴다**(pytmux-377 로 탭 스크롤
            # UI 를 걷었다). 남긴 이유는 둘이다 — ⑴ `scr` 는 살아 있는 서버 필드이고
            # Rust GUI 의 **표시용** 스크롤바(pytmux-25)가 그것을 읽는다 ⑵ 서버가
            # "올라가 있을 때만 싣는다"는 계약을 종단으로 재는 오라클이 이 캐시를
            # 지나간다(tests/test_scroll_wire.py). 지우려거든 그 둘을 함께 본다.
            self.pane_scroll = {}
            # id -> 그 패널 셸의 작업 디렉터리(서버 `cwd` 프레임. 셸 통합이 없으면 없다).
            # 패널 글 안의 **상대경로를 푸는 기준**이다(§10-21ⓧ2 / pytmux-24) — 없으면
            # 그 패널에서는 절대경로만 눌린다(못 풀면 존을 안 만든다).
            # ⚠ **패널별**이라야 한다: 활성 패널의 cwd 로 남의 패널 글을 풀면 밑줄은
            # 그어지고 복사한 값만 틀린다(조용해서 더 나쁘다).
            self.pane_cwds = {}
            # §1.7 페더레이션 회복: baseline(직전 full) 없이 screen-delta 만 온 패널.
            # redraw 를 1회 요청해 full 을 끌어오고, full 수신 시 비운다(중복 요청 디바운스).
            self._delta_no_base = set()
            #   copy-mode 선택 추출에서 자동 줄바꿈 줄을 한 줄로 잇는 데 쓴다(매 screen/
            #   screen-delta 메시지가 전체 리스트를 실어 보내므로 통째로 교체).
            self.mode = "normal"     # normal | prefix | scroll | prompt | display
            self._want_tree = False  # choose-tree 응답 대기
            self._tree_purpose = "choose"  # tree 응답 용도(choose|usage)
            self._want_buffers = False  # choose-buffer 응답 대기
            self._want_search_all = False  # 전역 검색 결과 응답 대기(pytmux-27 ①)
            self._debug_server_stats = None  # `debug_stats` 회신(pytmux-382) — 판이 읽는다
            self._want_layouts = None  # 레이아웃 목록 응답 대기(모드: "new"/"over")
            self._menu_pane = None  # 컨텍스트 메뉴가 열린 대상 패널 id(배경 강조용)
            self._menu_open = False  # 컨텍스트 메뉴 표시 중(배경 dim 합성용)
            self.single_border_on = True  # 단일 패널 테두리 표시(single-border on|off)
            # 서버 권위 옵션 현재값(:settings 화면 표시용). status 메시지가 채운다 —
            # coalesce_repaints·nest_auto_attach·vt_parser(전역) + auto_rename·
            # border_status·monitor_activity·monitor_bell(활성 윈도우/탭).
            self.server_opts = {}
            # 서버가 아는 action·능력(pytmux-865 `server_caps` · protocol.py «서버 능력 광고»).
            # None = 이 연결에서 광고를 못 들었다 = 옛 서버 — `server_knows` 가 전부 False 다.
            # `_caps_first` = 다음에 오는 프레임이 이 연결의 첫 프레임인가(광고는 그때만 믿는다).
            # 둘 다 hello 를 보낼 때마다 `_hello_msg` 가 다시 세운다.
            self.server_caps = None
            self._caps_first = False
            # 지금 보기(원격 탭)에서 서버가 중계하지 않을 action(pytmux-875 · status `view_lacks`).
            # 탭 목록이 실린 status 마다 통째로 갈아 끼운다 — `server_knows` 가 이것을 뺀다.
            self.view_lacks = frozenset()
            # Claude Code 클릭존 상태(pane_claude·_perm_zone·_remote_zone)는
            # `claude.init_client` 가 위 `init_state` 에서 세운다.
            self._close_focus = False   # ESC 모드 닫기 [x] 버튼 포커스(#31 동선)
            # ESC 모드에서 최하단 패널 ↓ → 하단 상태바 버튼 포커스(요청). 값은 현재
            # 포커스된 버튼 키(None=비활성). ←→ 로 버튼 순환, Enter 로 실행, ↑/Esc 복귀.
            self._status_focus = None
            # display-message 임시 메시지의 타이머(교체/수동 닫기 시 취소용)와
            # 수동 닫기 허용 플래그(요청: remote-attach 핸드셰이크 실패처럼 놓치면
            # 안 되는 알림은 3초 유지 + 클릭/Enter 로 즉시 닫기).
            self._msg_timer = None
            self._msg_dismissable = False
            # §10-8 알림 이력(클라 메모리 링버퍼, 비영속). 표시된 알림은 사라져도
            # 여기 남아 상태줄 배지(미확인 수·최고 등급 색)와 이력 팝업이 읽는다.
            self._notices = clientnotices.NoticeHistory()
            self._tab_close_zone = None  # 현재 탭 닫기 [x] 영역 (x0, x1, y)
            self._drag_split = None      # 탭→패널 드래그 미리보기 (pane_id, orient)(#19)
            self._undim_rows = set()     # 팝업 dim 에서 제외할 콘텐츠 행(클릭 원천, #29)
            self._last_esc_ts = 0.0      # ESC 오토리핏 디바운스용 직전 도착 시각(#32)
            self._ESC_DEBOUNCE = 0.06    # 이 초 안의 연속 ESC 만 오토리핏으로 무시(#36)
            # ESC 모드 방향키로 패널을 옮기면 새로 활성화된 패널 테두리를 잠깐 깜빡여
            # (warning↔active 교차) 어느 패널이 선택됐는지 또렷이 보이게 한다(요청).
            # 클립보드 붙여넣기 진행 중 플래그(요청): 클립보드 읽기·이미지 저장이
            # 외부 도구라 느려, 끝날 때까지 ESC 외 키 입력을 무시해 스트레이 키가
            # 붙여넣기 후 패널로 새는 것을 막는다. 워커가 끝나면 해제.
            self._pasting = False
            # 패널에 적용되는 명령(rename-pane 등)을 명령 프롬프트에서 작성 중일 때,
            # 그 명령이 적용될 패널(보통 활성 패널) 테두리를 밝게 표시해 어느 패널에
            # 적용될지 보이게 한다(요청). PromptScreen 이 _set_cmd_target 로 세운다.
            self._cmd_target_pane = None
            self._flash_pending = False  # 다음 active 변경 시 깜빡일지(방향키가 세움)
            self._pane_flash_id = None   # 깜빡이는 중인 패널 id
            self._pane_flash_on = False  # 깜빡임 위상(True=warning 강조)
            self._pane_flash_left = 0    # 남은 on/off 토글 횟수
            self._pane_flash_timer = None
            # 네트워크 응답성(§10): 클라↔서버 ping/pong 왕복지연(RTT)을 주기 측정하고
            # 히스테리시스로 degraded 판정 — degraded 면 패널 외곽선을 빨강으로(회복 시
            # 원복). _net_ping_ts=미응답 ping 의 송신 monotonic 시각(None=응답됨).
            self._net_ping_ts = None
            self._net_degraded = False
            self._net_bad = 0      # 연속 느림 표본 수
            self._net_good = 0     # 연속 양호 표본 수
            self.net_rtt_threshold = config.get("net_rtt_threshold", 0.4)  # 초
            self.net_ping_interval = config.get("net_ping_interval", 0.5)  # 초
            self.net_bad_n = config.get("net_bad_n", 3)    # ON 전이 지속 표본
            self.net_good_n = config.get("net_good_n", 3)  # OFF 전이 지속 표본
            # 자동 회복(§10): degraded 가 net_recover_n 회 연속(=표시 임계보다 훨씬
            # 길게) 지속되면 IPC 를 강제 재접속한다(서버 PTY/세션은 보존). 기본 20
            # 표본 ≈ 10초(net_ping_interval 0.5초 기준). off 면 수동 `reconnect` 만.
            self.net_auto_reconnect = config.get("net_auto_reconnect", True)
            self.net_recover_n = config.get("net_recover_n", 20)
            self._net_last_rtt = None   # 마지막 측정 RTT(초) — 서버정보 팝업·진단용
            # 최근 60분 RTT 표본 이력(서버 정보 팝업의 그래프용). (monotonic_ts, rtt초)
            # 튜플을 append, _net_sample 에서 창(_RTT_WINDOW) 밖 앞쪽을 잘라낸다.
            self._net_rtt_hist = []
            # 60분 RTT 그래프를 서버/클라 재시작에도 유지한다(요청): 표본을 벽시계
            # 타임스탬프로 디스크에 영속하고 기동 때 창 안 표본만 복원한다. 서버가
            # 꺼져 있던 구간은 표본이 없어 그래프에서 자연히 공백으로 남는다(건너뜀).
            self.net_rtt_persist = config.get("net_rtt_persist", True)
            self._rtt_save_n = 0   # 마지막 저장 이후 누적 표본 수(디바운스용)
            self._load_rtt_hist()
            # 명령 인자 이력(remote-attach 호스트 등) 복원 — 프롬프트 추천·자동완성용.
            self._load_arghist()
            # 로컬(AF_UNIX·루프백 TCP) 연결이면 클라↔서버가 같은 머신이라
            # 네트워크 열화 개념이 없다 → degraded(빨강 외곽선)·자동 재접속을
            # 억제한다(§10-F Windows degraded 오탐). 진짜 원격 호스트 연결에서만
            # 히스테리시스/자동회복 유지. RTT 측정/로깅 자체는 계속한다(진단용).
            self._net_local = ipc.is_local_endpoint(self.sock_path)
            # ---- 설정(config) 적용 ----
            self.prefix_key = config.get("prefix", "ctrl+b")
            self.prefix_bytes = _key_to_ctrl_bytes(self.prefix_key)
            self.prefix_enabled = True  # 중첩 시 F12 로 outer prefix 일시 해제
            self.bindings = config.get("bindings", {})
            # root table(`bind -n`, §2.5): prefix 없이 노멀 모드에서 바로 발동하는
            # 바인딩. 내장 크롬 키(ESC/`/F12/prefix/Ctrl+V)·오버레이 키가 우선이고,
            # 매칭되면 그 키는 패널로 전달하지 않는다.
            self.root_bindings = config.get("root_bindings", {})
            # 설정 로드 중 모은 경고(잘못된 키 표기 등) — startup 에서 한 번 표시.
            self._config_warnings = list(config.get("warnings", []))
            self.mouse_enabled = config.get("mouse", True)
            # §2.4 마우스 드래그 복사(기본 on): normal 모드 좌드래그를 pytmux 패널-클램프
            # 선택→OS 클립보드 자동복사로 잡는다(클릭은 앱에 전달). 호스트 터미널이 Shift
            # 선택을 가로채 pane 외곽선까지 긁히던 불편을 없앤다(사용자 요청 2026-07-11).
            # off 면 종전대로 좌드래그를 마우스 앱에 패스스루한다(선택은 Shift·copy-mode).
            # shift 면 그 둘을 맞바꾼다 — 값 셋의 뜻은 keymap.drag_copy_policy 한 곳이 쥔다.
            self.mouse_drag_copy = drag_copy_policy(
                config.get("mouse_drag_copy"))
            # 드래그로 인정할 최소 이동 거리(칸, 기본 3). 종전엔 **1칸만 움직여도**
            # 드래그 확정이라, 창을 포그라운드로 올리려는 짧은 클릭에도 손이 미세하게
            # 밀리면 선택→클립보드가 덮어써졌다(제보 2026-07-28). 임계 이상 움직여야
            # 드래그로 보고, 미만이면 클릭(앱 전달/포커스)으로 처리한다. 1 이면 종전
            # 감도. `set mouse-drag-threshold <칸>` 로 조절.
            try:
                self.mouse_drag_threshold = max(1, min(
                    20, int(config.get("mouse_drag_threshold", 3))))
            except (TypeError, ValueError):
                self.mouse_drag_threshold = 3
            # 마우스 선택 복사에서 **앱이 접은** 줄바꿈·매달림 들여쓰기를 펴 붙여넣기
            # 가능한 한 줄로 만든다(기본 on). Claude Code 의 `! …` 명령을 긁어 복사하면
            # 접힌 자리마다 개행+들여쓰기가 섞여 그대로 못 붙여넣던 문제(제보
            # 2026-07-30). 판정은 휴리스틱이라(앱 접힘엔 신호가 없다) 오탐이 거슬리면
            # `set copy-unwrap off` — clientutil.unwrap_copy_text 주석에 게이트 설명.
            self.copy_unwrap = bool(config.get("copy_unwrap", True))
            # 패널 안 앱의 OSC 52(「이 글을 클립보드에 넣어라」)를 이 클라의 OS
            # 클립보드에 반영할지. tmux 의 `set-clipboard` 와 같은 자리이고 기본은
            # tmux 와 같이 **켜짐**이다 — 끄면 ssh 너머에서 도는 앱(예: fullscreen
            # claude 의 auto-copy on select)의 복사가 조용히 안 먹는다(pytmux-420 ①).
            self.set_clipboard = bool(config.get("set_clipboard", True))
            # Claude 프롬프트 편집 키 번역(pytmux-851 · `claude/editkeys.py`). 첫째는 기본 on,
            # 둘째(Ctrl+Z → Ctrl+_)는 Unix 의 일시정지를 덮으므로 옵트인(기본 off).
            self.claude_edit_keys = bool(config.get("claude_edit_keys", True))
            self.claude_edit_undo_key = claude_edit_undo_value(
                config.get("claude_edit_undo_key", "off"))
            # Claude 프롬프트 직접 선택(pytmux-853 · `claude/promptsel.py`) — 기본 on(사용자 결정
            # 2026-12-13 · pytmux-861: 12-12 에 copy 로 내렸다가 결함 942~950 수정·재측정 뒤 다시 올렸다) · Ctrl+A 는
            # select-all(한 번 = 프롬프트 전체 선택 · 줄 처음은 Home). 기본값의 정본은 스펙 한 곳이다.
            from .claude.promptsel import CTRL_A_DEFAULT, SELECT_DEFAULT
            self.claude_edit_select = claude_edit_select_value(
                config.get("claude_edit_select", SELECT_DEFAULT))
            self.claude_edit_ctrl_a = claude_edit_ctrl_a_value(
                config.get("claude_edit_ctrl_a", CTRL_A_DEFAULT))
            # copy_range 회신(selection)에 쓸 (선택 패널 폭, 첫 줄 시작 열).
            self._copy_unwrap_geom = (0, 0)
            # 마우스 이벤트 진단 로그(원격 SSH 휠 스크롤 미동작 등 환경 의존 문제용).
            # `set mouse-debug on` 으로 켜면 클라이언트가 받은 마우스/휠 이벤트와
            # **내비게이션 키**(↑/↓/페이지/홈/엔드 — `_KEY_DIAG` 화이트리스트)를
            # <sock>.mouse.log 로 남긴다 → 휠이 (a)Textual 까지 도달하는지, 아니면
            # (b)상위 터미널이 1007 변환으로 화살표 키로 바꿔 보내는지를 切り分け 한다
            # (문자/단축키는 입력 유출 방지로 기록하지 않음).
            self.mouse_debug = config.get("mouse_debug", False)
            self._mouse_log_path = (ipc.state_base(sock_path) if sock_path
                                    else "pytmux") + ".mouse.log"
            # 대체 스크롤 모드(DECSET 1007) 비활성 여부. 켜져 있으면 일부 터미널이
            # 휠을 화살표 키로 바꿔 보내 pytmux 스크롤백이 안 열린다 → 기본으로 끈다.
            # `set alt-scroll on` 으로 다시 켜면(=1007 비활성화 해제) 터미널 기본 동작.
            self.disable_alt_scroll = config.get("disable_alt_scroll", True)
            # 시작 시 CPR 모호폭 감지값(run 진입부가 config 에 캐시) — `:set
            # ambiguous-width auto` 가 Textual 점유 중 CPR 재프로브 없이 이 값으로 복귀.
            self._ambig_auto_wide = config.get("_ambig_auto_wide", False)
            self.mode_keys = config.get("mode_keys", "vi")
            self.status_position = config.get("status_position", "bottom")
            # §10-21ⓓ2 원격 탭 제목을 **표시할 때** 접는 형식(full·host·name).
            # 값(이름)은 서버 계약이라 안 건드린다 — 접는 것은 그리는 순간뿐이다.
            self.remote_title = config.get("remote_title", "full")
            self.status_interval = config.get("status_interval", 15)
            self._status_timer = None
            self.set_titles = config.get("set_titles", False)
            # pytmux-788: GUI 가 창이 뒤일 때 OS 알림을 보낸다. TUI 는 바깥 단말이 벨을
            # 알림으로 바꾸므로 값만 들고 있다(설정 파일·:settings 이름을 맞추려는 것).
            self.desktop_notify = config.get("desktop_notify", False)
            self.title_fmt = config.get("title_fmt", "#S:#I:#W")
            # 비활성 패널 dim(§2.9, 요청): 한 탭에 패널이 둘 이상일 때 비활성 패널을
            # 활성 대비 한 톤 옅게 그려 외곽선 없이도 활성 패널을 구분한다. config 로
            # on/off·세기(0~0.8) 조정, 런타임 `inactive-dim` 명령으로 세션 토글(영속=config).
            self.inactive_dim = bool(config.get("inactive_dim", True))
            try:
                self.inactive_dim_ratio = max(0.0, min(0.8,
                    float(config.get("inactive_dim_ratio", 0.18))))
            except (TypeError, ValueError):
                self.inactive_dim_ratio = 0.18
            # §2.13 OS 네이티브 선택으로 복사된 텍스트를 paste-clipboard(Ctrl+V)로 다시
            # 넣을 때 패널 테두리(박스드로잉) 오염을 제거(기본 on). 런타임 토글(영속=config).
            self.strip_box_drawing = bool(config.get("strip_box_drawing", True))
            self.aliases = config.get("aliases", {})
            self.hooks = config.get("hooks", {})
            # 새 탭/패널 시작 디렉토리(current/home/<경로>). :settings 에서 변경 가능.
            self.default_path = config.get("default_path", "current")
            # `esc c`(Claude Code 탭)가 새 탭에서 실행할 명령(pytmux-137). 경로·플래그가
            # 사람마다 다르므로 하드코딩하지 않는다 — 비우면 그냥 셸 탭이 열린다.
            self.claude_command = config.get("claude_command", "claude")
            # :settings 가 config-scoped 설정을 되쓸 대상 파일(load_config 와 같은
            # 탐색 순서; 없으면 ~/.config/pytmux/config 를 생성 경로로).
            self._config_path = config_path_for_write()
            # 로케일(§6 i18n): 우선순위 = 영속된 `lang` 명령 선택 > config `lang` >
            # 환경 LANG. 클라이언트-로컬(표현 계층, per-user)이라 서버 왕복 없음.
            self.lang = (i18n.load_persisted(sock_path)
                         or i18n.resolve(config.get("lang"), os.environ))
            i18n.set_locale(self.lang)
            self._attached = False
            self._composite_pending = False  # B9: 합성 코얼레싱 예약 플래그
            self._prev_winc = 0
            self._prev_bell = False
            # pytmux-674: 직전 status 의 활성 탭 열쇠 — 바뀌면 redraw 를 돌린다.
            self._prev_active_tab = None
            self._prompt_purpose = None
            self._prompt_action = None
            self.tab_bar_always = config.get("tab_bar_always", True)
            self.view = MultiplexerView()
            self.tabbar = TabBar()
            self.status = StatusBar(
                bg=config.get("status_bg"),       # None = 테마(textual-dark) 사용
                fg=config.get("status_fg"),
                left=config.get("status_left", " "),
                right=config.get("status_right",
                                 " #{pane_title}#h %H:%M %Y-%m-%d "))
            # Claude 상태 속성(claude_active 등)은 기능이 위젯에 세운다
            # (`clientfeatures.statusbar_init`).
            clientfeatures.statusbar_init(self, self.status)

        def compose(self) -> ComposeResult:
            yield self.tabbar
            yield self.view
            yield self.status

        def _term_write(self, seq):
            """터미널에 raw 이스케이프 시퀀스를 직접 쓴다(Textual 드라이버 경유).
            드라이버가 아직 없거나(테스트 run_test) write 실패는 조용히 무시한다."""
            drv = getattr(self, "_driver", None)
            if drv is None:
                return
            try:
                drv.write(seq)
                drv.flush()
            except OSError:
                pass

        def _install_alt_passthru(self):
            """pytmux-688 — 바깥 단말의 대체 화면을 **드라이버의 시작·멈춤에 묶는다**.

            지금 `?47h` 를 쓰고, 드라이버의 `stop_application_mode` 가 `?1049l` 을 쓰기
            **전에** `?47l` 을, 다시 시작하면(suspend 뒤) `?47h` 를 쓴다. `on_unmount` 에서
            쓰면 늦다 — Textual 8 의 `run_async` 는 드라이버를 먼저 멈추고(`?1049l`) 그 뒤에
            `Unmount` 를 보내서, conhost 가 다시 그리는 본 화면이 바깥의 대체 화면에 앉는다."""
            from .clientutil import ALT_SCREEN_PASSTHRU_OFF, ALT_SCREEN_PASSTHRU_ON
            drv = getattr(self, "_driver", None)
            if drv is None:
                return
            self._term_write(ALT_SCREEN_PASSTHRU_ON)
            orig_start = drv.start_application_mode
            orig_stop = drv.stop_application_mode

            def start_application_mode():
                orig_start()
                self._term_write(ALT_SCREEN_PASSTHRU_ON)
                # 드라이버가 다시 시작하면 커서를 또 숨긴다(`?25l`) — 다음 합성이 다시 맞추게
                # 기억을 지운다(pytmux-734).
                self._hw_cursor_shown = None

            def stop_application_mode():
                self._term_write(ALT_SCREEN_PASSTHRU_OFF)
                orig_stop()

            drv.start_application_mode = start_application_mode
            drv.stop_application_mode = stop_application_mode

        def _install_shift_escape(self):
            """pytmux-972 — 호스트 단말에 Shift+마우스를 달라고 하고(`CSI > 1 s`), 드라이버가
            멈출 때(종료·detach·suspend) 돌려준다(`CSI > 0 s`). 다시 시작하면 지금 설정대로
            다시 요청한다. 멈춤 쪽은 `_install_alt_passthru` 와 같은 까닭으로 드라이버의
            `stop_application_mode` **앞**에서 쓴다(on_unmount 는 드라이버가 멈춘 뒤다)."""
            drv = getattr(self, "_driver", None)
            if drv is None:
                return
            self._shift_esc_live = True
            self._sync_shift_escape()
            orig_start = drv.start_application_mode
            orig_stop = drv.stop_application_mode

            def start_application_mode():
                orig_start()
                self._shift_esc_live = True
                self._sync_shift_escape()

            def stop_application_mode():
                self._shift_esc_live = False
                self._sync_shift_escape()
                orig_stop()

            drv.start_application_mode = start_application_mode
            drv.stop_application_mode = stop_application_mode

        def _sync_shift_escape(self):
            """XTSHIFTESCAPE 요청을 지금 설정(`mouse` · `mouse-drag-copy`)에 맞춘다. 같은
            값이면 다시 안 쓴다 — 옵션을 고칠 때마다 불러도 된다."""
            from .clientutil import SHIFT_ESCAPE_OFF, SHIFT_ESCAPE_ON, shift_escape_wanted
            want = bool(getattr(self, "_shift_esc_live", False)) and shift_escape_wanted(
                getattr(self, "mouse_enabled", True),
                drag_copy_policy(getattr(self, "mouse_drag_copy", "on")))
            if want == getattr(self, "_shift_esc_sent", False):
                return
            self._term_write(SHIFT_ESCAPE_ON if want else SHIFT_ESCAPE_OFF)
            self._shift_esc_sent = want

        def _sync_hw_cursor(self, want):
            """pytmux-734 — Windows+ssh(ConPTY) 에서 하드웨어 커서의 **보임**을 패널 커서에 맞춘다.

            ConPTY 는 숨긴 커서(`?25l` — Textual 은 늘 숨긴다)의 이동을 바깥으로 **안 보낸다**
            (2026-12-04 office1 실측). 그래서 Textual 이 프레임 끝에 쓰는 `move_to(cursor_position)`
            이 버려지고, 바깥 커서는 ConPTY 가 마지막으로 쓴 칸 뒤 — 흔히 **줄 끝 · 줄바꿈 대기**
            — 에 남는다. 맥 Terminal.app 은 IME 조합 글자를 거기 그리다 줄을 넘기며 크래시했다.
            커서를 보이게 두면 ConPTY 가 이동을 넘겨 조합 글자가 패널 커서 칸에 앉는다.
            패널이 커서를 숨기면 다시 숨긴다(tmux 와 같은 규칙). 같은 값이면 다시 안 쓴다."""
            want = bool(want)
            if getattr(self, "_hw_cursor_shown", None) is want:
                return
            self._hw_cursor_shown = want
            self._term_write("\x1b[?25h" if want else "\x1b[?25l")

        _TERM_TITLE_MAX = 200

        def _apply_term_title(self, title):
            """`set-titles on` — 바깥 단말 제목(OSC 2)을 실제로 쓴다(검수 pytmux-34 #12).

            종전에는 `App.title` 만 바꿨는데 Textual 8 은 그것을 단말 제목으로 내보내지
            않고(OSC 0/2 를 쓰는 코드가 없다) pytmux 는 Header 도 안 그려, 설정 화면이
            광고하는 동작이 아무 데서도 일어나지 않았다.
            ⛔ `#W`·`#T` 는 **패널 앱이 정한 값**이다 — C0·DEL·C1(BEL·ESC·ST 포함)을 걷고
            길이를 자르지 않으면 이 줄이 단말 제어 주입 통로가 된다. 같은 값이면 다시 안
            쓴다(status 는 초마다 온다)."""
            title = "".join(ch for ch in str(title or "")
                            if not (ord(ch) < 0x20 or 0x7F <= ord(ch) <= 0x9F))
            title = title[:self._TERM_TITLE_MAX]
            self.title = title
            if title == getattr(self, "_last_term_title", None):
                return
            self._last_term_title = title
            self._term_write("\x1b]2;" + title + "\x07")

        async def on_mount(self):
            # pytmux-688: Windows+ssh(ConPTY) 는 `?1049h` 를 삼킨다 — 첫 프레임 전에 바깥
            # 단말에 대체 화면을 따로 알린다(안 그러면 Warp 가 탭바 줄을 가린다).
            from .clientutil import alt_screen_passthrough
            self._alt_passthru = alt_screen_passthrough()
            if self._alt_passthru:
                self._install_alt_passthru()
            self._install_shift_escape()            # pytmux-972
            # pytmux-973: 확장 밑줄을 받는 호스트 단말이면 물결·점·파선과 밑줄 색을 그대로 낸다.
            # 첫 프레임 전에 켜야 그 프레임의 스타일 캐시가 맞는다(켜면 캐시를 비운다).
            # 헤드리스(run_test)에서는 안 켠다 — 시험 상자의 TERM 이 Ghostty 여도 바이트 골든이 갈리지 않게.
            if not self.is_headless:
                from .clientutil import install_extended_underline
                install_extended_underline()
            self.tabbar.display = self.tab_bar_always
            self.view.focus()
            # 클라 코드 버전을 백그라운드(executor)로 계산해 채운다 — startup 핫패스
            # (첫 페인트)를 ~수십 ms p4 호출로 막지 않는다. version 명령 전에 끝난다.
            async def _load_version():
                try:
                    loop = asyncio.get_running_loop()
                    self._code_version = await loop.run_in_executor(
                        None, version.code_version)
                except (OSError, RuntimeError):
                    self._code_version = "unknown"
            asyncio.create_task(_load_version())
            self._apply_status_position()
            self._restart_status_timer()
            self.set_interval(1.0, self._clock_tick)  # clock-mode 초 단위 갱신
            self.set_interval(self.net_ping_interval, self._net_ping)  # RTT 측정(§10)
            # 대체 스크롤 모드(DECSET 1007) 끄기 — 일부 터미널(iTerm2, 일부 SSH
            # 클라이언트)은 기본적으로 alt-screen 에서 마우스 휠을 ↑/↓ 화살표 키로
            # 변환해 보낸다(§10 "원격 SSH 휠 스크롤백 미동작"). 그러면 pytmux 는
            # 진짜 휠 이벤트(on_mouse_scroll_up)를 못 받고 화살표만 활성 패널로 새어
            # 스크롤백이 안 열린다. 1007 을 끄면 터미널이 SGR(1006) 휠 이벤트를 그대로
            # 넘겨 pytmux 자체 스크롤백 처리가 동작한다. 종료 시 on_unmount 가 복원.
            if self.disable_alt_scroll:
                self._term_write("\x1b[?1007l")
            try:
                # OS 별 전송 분기(Unix=AF_UNIX, Windows=TCP 루프백)는 ipc 가 담당.
                self.reader, self.writer = await ipc.open_connection(self.sock_path)
            except (ConnectionError, FileNotFoundError, OSError):
                self.exit(message=i18n.t("msg.connect_failed"))
                return
            # hello 조립은 재접속과 한 벌이다(`_hello_msg` · 검수 pytmux-34 #6).
            await write_msg(self.writer, self._hello_msg())
            self._start_reader()
            # 설정 파일의 키 바인딩 경고가 있으면 startup 직후 한 번 보여준다
            # (과거엔 잘못된 키가 조용히 묻혀 사용자가 원인을 몰랐다).
            if self._config_warnings:
                msg = " / ".join(self._config_warnings[:3])
                if len(self._config_warnings) > 3:
                    msg += i18n.t("msg.config_warn_more",
                                  n=len(self._config_warnings) - 3)
                self.set_timer(0.5, lambda: self.display_message(msg, secs=5.0))

        def on_unmount(self):
            # 마운트 시 끈 대체 스크롤 모드(1007)를 복원해 터미널을 원상태로 둔다.
            if getattr(self, "disable_alt_scroll", False):
                self._term_write("\x1b[?1007h")
            # 종료 시점의 60분 RTT 이력을 확정 저장(재시작 후 그래프 유지). 디바운스
            # 미저장분(_RTT_SAVE_EVERY 미만)까지 마지막으로 디스크에 남긴다.
            self._save_rtt_hist()
            # init_state 의 짝 — 기능이 띄운 인스턴스 자원(예: IME 입력소스 감시 헬퍼
            # 프로세스)을 종료 시 정리한다.
            clientfeatures.unload(self)
            gfx = getattr(self, "host_gfx", None)
            if gfx is not None:
                gfx.close()     # 호스트에 보낸 그림을 지운다(pytmux-892 · 최선)

        def _tabdrop_at(self, cx, cy):
            """탭을 끌어 내린 콘텐츠 좌표(cx,cy)의 패널과, 커서가 그 패널의 어느 쪽에
            있느냐로 정해지는 분할 방향을 (pane_id, orient) 로 돌려준다(#19). 좌우
            가장자리에 가까우면 'lr'(좌/우 분할), 위아래면 'tb'(상/하). 없으면 None."""
            for p in self.layout.get("panes", []):
                px, py, pw, ph = p["x"], p["y"], p["w"], p["h"]
                if px <= cx < px + pw and py <= cy < py + ph and pw > 1 and ph > 1:
                    dx = (cx - px) / pw - 0.5
                    dy = (cy - py) / ph - 0.5
                    return p["id"], ("lr" if abs(dx) >= abs(dy) else "tb")
            return None

        def _tabbar_visible(self):
            return self.tab_bar_always or len(self.status.windows) >= 2

        def _apply_status_position(self):
            """상태줄 자리(`status-position`)를 **쌓는 차례**로 반영한다(pytmux-637).

            종전에는 `styles.dock = "top"` 이었다 — 그러면 탭바(`dock: top`)와 상태줄이 같은
            변에 도킹되고, Textual 은 같은 변의 도킹을 **같은 자리에 겹쳐** 놓는다
            (`_arrange_dock_widgets` 의 `top = max(...)`). 상태줄이 탭바를 덮고 뷰는
            `_content_size` 가 서버에 보고한 행보다 한 줄 컸다.
            이제 셋은 도킹 없이 Screen 의 세로 흐름에 쌓인다 — 차례는 GUI 와 같다
            (`clientutil.chrome_bands`): top 이면 상태줄 → 탭바 → 뷰, bottom 이면 탭바 →
            뷰 → 상태줄. 탭바가 뷰 바로 위라야 노트북 연결부(뷰 0행을 탭 색으로 잇는
            `_composite` 의 `▀`)가 성립한다 — 그래서 상태줄이 탭바 **위**다.
            ⚠ `self.screen` 이 아니라 부모를 쓴다 — 모달이 떠 있으면 `self.screen` 은 그 모달이다."""
            parent = self.status.parent
            if parent is None:
                return
            if self.status_position == "top":
                parent.move_child(self.status, before=self.tabbar)
            else:
                parent.move_child(self.status, after=self.view)

        def set_tab_bar_always(self, flag):
            """상단 탭바 항상 표시 옵션을 런타임에 바꾼다(표시/뷰 크기 동기화)."""
            flag = bool(flag)
            if flag == self.tab_bar_always:
                return
            self.tab_bar_always = flag
            self._update_tabbar()

        def set_status_lines(self, n):
            """상태표시줄 줄 수(0~5)를 런타임에 바꾼다. 위젯 높이·뷰 크기를 동기화하고
            서버에 새 크기를 알린다(레이아웃 재계산)."""
            n = max(0, min(5, int(n)))
            if n == self.status.lines:
                return
            self.status.lines = n
            self.status.styles.height = n
            self.status.display = n > 0
            self.status.refresh()
            # 콘텐츠 영역(패널)이 줄어/늘어나므로 서버에 새 크기 통지.
            if self.writer:
                cols, rows = self._content_size()
                self.run_worker(write_msg(
                    self.writer, {"t": "resize", "cols": cols, "rows": rows}))

        def _content_size(self):
            size = self.size
            # 띠 배치 한 벌(pytmux-637) — 쌓는 차례(`_apply_status_position`)와 같은 표다.
            from .clientutil import chrome_bands
            bands = chrome_bands(size.height, self._tabbar_visible(),
                                 self.status_position, self.status.lines)
            return (max(MIN_W, size.width), max(MIN_H, bands["report_rows"]))

        def _active_tab_index(self):
            for t in self.status.windows:
                if t.get("active"):
                    return t["index"]
            return 0

        def _viewing_remote(self) -> bool:
            """§1.7-a: 지금 보는(활성) 탭이 remote-attach 병합 원격 탭인가 —
            탭바·외곽선 분홍 구분과 드래그 가드의 클라측 판정 기준."""
            return any(t.get("active") and t.get("remote")
                       for t in self.status.windows)

        def _active_remote_host(self):
            """활성 탭이 remote-attach 병합 원격 탭이면 그 호스트, 아니면 None.
            탭 이름은 서버 _remote_tabs 가 만든 `⇄{host}:{name}` 형식 — ⇄ 와 첫
            ':' 사이가 host(=link.host)다. 닫기[x]/esc x 를 kill_window 대신
            remote_detach 로 라우팅하는 데 쓴다(원격 탭은 로컬 셸이 아니라 서버가
            kill_window 를 §1.7-c 로 거부한다)."""
            for t in self.status.windows:
                if t.get("active") and t.get("remote"):
                    name = t.get("name", "")
                    if name.startswith("⇄"):
                        return name[1:].split(":", 1)[0]
            return None

        def _update_tabbar(self):
            """상태 갱신 시 탭바 데이터/표시 여부를 동기화. 표시가 바뀌면 뷰 크기가
            달라지므로 서버에 새 크기를 통지한다."""
            visible = self._tabbar_visible()
            new_active = self._active_tab_index()
            prev_active = next((t["index"] for t in self.tabbar.tabs
                                if t.get("active")), None)
            if prev_active != new_active:
                self._log_tab_debug(prev_active, new_active)
            # 활성 탭 이름 길이가 바뀌면 탭 폭(=연결부 x 범위)도 바뀌므로 재합성
            # 트리거에 포함한다(예전엔 활성 index 변화만 봐, 이름만 길어지면 탭은
            # 늘어나도 노트북 연결부는 옛 폭에 머물렀다 — 제보).
            prev_xr = self.tabbar.active_tab_xrange() if self.tabbar.display else None
            self.tabbar.set_tabs(self.status.windows, new_active)
            # 상단 탭바가 보이면 하단 상태줄의 탭 목록은 생략(중복 방지)
            if self.status.hide_tabs != visible:
                self.status.hide_tabs = visible
                self.status.refresh()
            if self.tabbar.display != visible:
                self.tabbar.display = visible
                self._send_resize()
            # 활성 탭이 바뀌면 콘텐츠 상단 연결부(노트북 탭, #23)가 따라오도록 즉시
            # 재합성한다. 연결부는 _composite 에서 그리는데 평소엔 layout/screen
            # 메시지에만 돌아, status 메시지로 활성 탭만 바뀌면 다음 합성까지 연결부가
            # 옛 탭 위치에 남았다(active_tab_xrange 는 이제 _entries 로 현재 탭에서
            # 직접 계산하므로 여기서 합성만 다시 돌리면 정확한 위치로 그려진다).
            new_xr = self.tabbar.active_tab_xrange() if self.tabbar.display else None
            if self.tabbar.display and (prev_active != new_active
                                        or prev_xr != new_xr):
                self._composite()

        def _log_tab_debug(self, prev_active, new_active):
            """env-gated(PYTMUX_TAB_DEBUG) 탭바 active 전이 진단을 `<state>.tabdbg.jsonl`
            에 한 줄씩 append. §10-F(원격 탭 보는 중 탭바가 로컬 탭으로 한 프레임 튐)
            라이브 판정용 — 매 active 변경의 이전/새 index·새 탭이 원격(⇄)인지·지금
            원격 탭을 보는 중인지를 남겨 'viewing_remote 인데 active 가 비원격(로컬)
            탭으로 바뀐' 의심 프레임(suspect=True)을 바로 잡아낸다. 수정(CL #3:
            auto-rename 방송 per-client 화) 후엔 suspect 줄이 안 나와야 한다. 기본
            OFF·best-effort(로깅이 표시 흐름을 절대 막지 않음)."""
            if not os.environ.get("PYTMUX_TAB_DEBUG"):
                return
            try:
                import json
                wins = self.status.windows
                new_t = next((t for t in wins
                              if t.get("index") == new_active), None)
                new_remote = bool(new_t and new_t.get("remote"))
                viewing_remote = self._viewing_remote()
                rec = {
                    "ts": round(time.time(), 3),
                    "prev": prev_active, "new": new_active,
                    "new_remote": new_remote,
                    "viewing_remote": viewing_remote,
                    "suspect": viewing_remote and not new_remote,
                }
                path = ipc.state_base(self.sock_path) + ".tabdbg.jsonl"
                with open(path, "a", encoding="utf-8") as f:
                    f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            except Exception:
                pass

        def _send_resize(self):
            if self.writer:
                cols, rows = self._content_size()
                import asyncio as _a
                _a.create_task(write_msg(
                    self.writer, {"t": "resize", "cols": cols, "rows": rows}))

        def confirm_popup(self, message, action, title=None,
                          yes_label=None, danger=False):
            """중앙 확인 팝업을 띄우고, '예'면 action 실행. title/yes_label 미지정 시
            ConfirmScreen 이 로케일 기본(확인/닫기)을 채운다(§6 i18n)."""
            def done(ok):
                if ok and action:
                    action()
            self.push_screen(
                ConfirmScreen(message, yes_label=yes_label, title=title,
                              danger=danger), done)

        def confirm_kill_tab(self):
            # 원격 탭(remote-attach 병합)은 로컬 셸이 아니다 — 닫기[x]/esc x 로
            # kill_window 를 보내면 서버가 §1.7-c 로 거부해 "원격 탭에서는 사용할 수
            # 없는 명령입니다" 만 떴다(제보 2026-06-20). 원격 탭을 닫는 정문은
            # 그 링크를 분리(remote-detach)하는 것이므로 그렇게 라우팅한다.
            rhost = self._active_remote_host()
            if rhost is not None:
                # 지금 보는(활성) 원격 탭의 병합 전역 index 를 함께 보내 그 **탭
                # 하나만** 분리한다(서버 remote_detach_tab) — 같은 호스트의 다른
                # 원격 탭은 유지된다. index 를 안 실으면 호스트 전체가 끊긴다.
                gi = self._active_tab_index()
                self.confirm_popup(
                    i18n.t("dialog.detach_remote_msg", host=rhost),
                    action=lambda: self.send_cmd("remote_detach", host=rhost,
                                                 index=gi),
                    title=i18n.t("dialog.detach_remote_title"))
                return
            # 이 탭을 닫으면 pytmux 가 끝나는가 = 로컬 탭이 이것 하나뿐인가.
            # 원격(remote-attach ⇄) 탭은 서버 세션의 로컬 창이 아니라 페더레이션
            # 뷰다 — 마지막 로컬 창을 죽이면 서버 세션이 비어 앱 전체가 분리(종료)
            # 된다. 그래서 전체 탭 수가 아니라 **로컬 탭 수**로 판정한다(원격 탭이
            # 함께 열려 있으면 total>1 이라 예전엔 last=False 로 경고가 빠져,
            # 마지막 로컬 탭을 실수로 닫으면 확인 없이 앱이 통째로 디태치됐다).
            local_tabs = sum(1 for t in self.tabbar.tabs if not t.get("remote"))
            has_remote = any(t.get("remote") for t in self.tabbar.tabs)
            last = local_tabs <= 1
            pinned = (not last and any(t.get("active") and t.get("pinned")
                                       for t in self.tabbar.tabs))
            if last and has_remote:
                # 원격 탭이 함께 열려 있는데 마지막 로컬 탭을 닫는 경우 — 앱 전체가
                # 종료되며 원격 탭 보기도 함께 끊긴다는 점을 명시해 실수를 막는다.
                msg = i18n.t("dialog.kill_pytmux_remote_msg")
                title = i18n.t("dialog.kill_pytmux_title")
            elif last:
                msg = i18n.t("dialog.kill_pytmux_msg")
                title = i18n.t("dialog.kill_pytmux_title")
            elif pinned:
                # 항목7: 고정 탭은 "상시 유지" 의도라 실수 닫기를 한 단계 더 막는다.
                name = self._active_window_name() or ""
                msg = i18n.t("dialog.kill_pinned_msg", name=name)
                title = i18n.t("dialog.kill_pinned_title")
            elif any(t.get("active") and t.get("kind") == "content"
                     for t in self.tabbar.tabs):
                # 콘텐츠 탭(about 등)은 셸이 없다 — 「탭의 셸이 끝납니다」 를 물을 것이
                # 없어 바로 닫는다(시나리오 §3.6 · pytmux-750 S5). 마지막·고정이면 위 갈래.
                self.send_cmd("kill_window")
                return
            else:
                msg = i18n.t("dialog.kill_tab_msg")
                title = i18n.t("dialog.kill_tab_title")
            self.confirm_popup(
                msg, action=lambda: self.send_cmd("kill_window"),
                title=title, yes_label=None, danger=(last or pinned))

        def confirm_kill_server(self):
            # kill-server 는 서버와 **모든** 탭·셸을 내려 이 pytmux 세션 전체를
            # 끝낸다(자기 호스트 자살). 패널 안에서 벤치마크/스크립트로 무심코
            # 호출돼 세션이 통째로 날아간 사례가 있어, 위험 확인 팝업으로 한 번
            # 막는다(in-app 명령/메뉴 공통). CLI 경로는 launcher 가 따로 가드한다.
            self.confirm_popup(
                i18n.t("dialog.kill_server_msg"),
                action=lambda: self.send_cmd("kill_server"),
                title=i18n.t("dialog.kill_server_title"),
                yes_label=i18n.t("dialog.kill_server_yes"), danger=True)

        def confirm_restart_cold(self):
            from .launcher import _cold_restart_local

            if self._restart_cold_done is not None:
                return
            if self._active_remote_host() is not None or not _cold_restart_local(self.sock_path):
                self.display_message(i18n.t("restart_cold.remote"), severity="error")
                return

            token = self._connected_server_token
            if not token:
                self.display_message(i18n.t("restart_cold.no_pid", endpoint=self.sock_path),
                                     severity="error")
                return

            def confirmed():
                if (self._active_remote_host() is not None
                        or self._connected_server_token != token):
                    self.display_message(i18n.t("restart_cold.stop_failed",
                                               endpoint=self.sock_path), severity="error")
                    return
                self._restart_cold_done = asyncio.Event()
                self._restart_cold_bye = False
                self._restart_cold_disconnected = False
                self._restart_cold_error = None
                self.display_message(i18n.t("msg.server_restarting"))
                self.run_worker(self._run_restart_cold(token), exclusive=False)

            # Only the modal callback can start the cold restart.
            self.confirm_popup(i18n.t("dialog.restart_cold_msg"), confirmed,
                               title=i18n.t("dialog.restart_confirm_title"),
                               yes_label=i18n.t("dialog.restart_yes"), danger=True)

        async def _run_restart_cold(self, token):
            from .launcher import restart_cold

            try:
                ok, message = await asyncio.to_thread(
                    restart_cold, self.sock_path, expected_token=token)
            except Exception as exc:
                ok, message = False, i18n.t("restart_cold.failed", error=exc)
            self._restart_cold_succeeded = ok
            if ok:
                self.exit()
            else:
                self._restart_cold_error = message
                self.display_message(message, severity="error")
                if self._restart_cold_disconnected:
                    # Let the failure render before the normal disconnect exit.
                    await asyncio.sleep(1)
            done, self._restart_cold_done = self._restart_cold_done, None
            done.set()
            if not ok and self._restart_cold_bye:
                self._ending = True
                self.exit(message=f"{message}\n{i18n.t('msg.server_terminated')}")

        def _set_cmd_target(self, on):
            """패널 대상 명령을 프롬프트에서 작성 중일 때 대상 패널(활성)을 밝게
            표시할지 토글한다(요청). 값이 바뀔 때만 재합성한다. 프롬프트가 닫히거나
            대상 외 명령으로 바뀌면 off 로 해제한다."""
            new = self.layout.get("active") if on else None
            if new != self._cmd_target_pane:
                self._cmd_target_pane = new
                self._composite()

        def _flash_pane(self, pid):
            """패널 pid 의 테두리를 잠깐 깜빡인다(warning↔active 교차, ~0.4초). ESC
            모드 방향키로 막 활성화된 패널을 또렷이 보이게 한다(요청). 타이머가 위상을
            토글하며 _composite 를 다시 돌려 테두리 색만 바꾼다(레이아웃 영향 없음)."""
            self._pane_flash_id = pid
            self._pane_flash_on = True
            self._pane_flash_left = 4          # on/off 4회 = 2번 깜빡임
            if self._pane_flash_timer is not None:
                self._pane_flash_timer.stop()
            self._pane_flash_timer = self.set_interval(0.1, self._pane_flash_step)
            self._composite()

        def _pane_flash_step(self):
            self._pane_flash_left -= 1
            if self._pane_flash_left <= 0:
                self._pane_flash_on = False
                self._pane_flash_id = None
                if self._pane_flash_timer is not None:
                    self._pane_flash_timer.stop()
                    self._pane_flash_timer = None
            else:
                self._pane_flash_on = not self._pane_flash_on
            self._composite()

        def _pane_above(self):
            """활성 패널 위쪽(같은 열 범위)에 다른 패널이 있는지."""
            act = self.layout.get("active")
            panes = self.layout.get("panes", [])
            ap = next((p for p in panes if p["id"] == act), None)
            if not ap:
                return False
            ax, ay = ap["x"], ap["y"]
            aw = ap["w"]
            for p in panes:
                if p["id"] == act:
                    continue
                if p["y"] + p["h"] <= ay and not (
                        p["x"] + p["w"] <= ax or p["x"] >= ax + aw):
                    return True
            return False

        def _pane_below(self):
            """활성 패널 아래쪽(같은 열 범위)에 다른 패널이 있는지(상태바 포커스 진입 판정)."""
            act = self.layout.get("active")
            panes = self.layout.get("panes", [])
            ap = next((p for p in panes if p["id"] == act), None)
            if not ap:
                return False
            ax, aw, abot = ap["x"], ap["w"], ap["y"] + ap["h"]
            for p in panes:
                if p["id"] == act:
                    continue
                if p["y"] >= abot and not (
                        p["x"] + p["w"] <= ax or p["x"] >= ax + aw):
                    return True
            return False

        # ---- ESC 모드 상태바 버튼 포커스(_status_buttons·_enter_status_focus·
        # _set_status_focus·_exit_status_focus·_handle_status_focus)는
        # _StatusFocusMixin(모듈 레벨, §5.4)으로 분리. ----

        # ---- IPC reader·재접속(_start_reader·_reader_task·_connect_and_hello·
        # _reconnect·_force_reconnect·reconnect_now)은 _NetReconnectMixin
        # (모듈 레벨, §5.4)으로 분리. ----

        def _on_active_tab_switched(self, wins, switch_redraw):
            """pytmux-674: 활성 탭이 바뀌면 `redraw` 를 돌린다(사람이 친 것과 같은 길).

            열쇠는 안정 id(wid) — 없으면(구버전 상류) index. 원격 탭 wid 는 서버가 따로
            짓는 값이라 `remote` 로 가른다. 첫 status(앞 탭 모름)는 전환이 아니고, 같은
            탭의 status 는 안 센다 — redraw 의 응답이 다시 redraw 를 부르지 않는다.
            GUI 는 같은 규칙을 `proto::session` 의 `tab_switch_key` 로 쥔다."""
            act = next((w for w in wins if w.get("active")), None)
            key = None if act is None else (
                bool(act.get("remote")),
                act.get("wid") if act.get("wid") is not None else act.get("index"))
            prev, self._prev_active_tab = self._prev_active_tab, key
            if prev is not None and key is not None and key != prev:
                # ⛔ `_run_command("redraw")` 로 부르지 않는다 — 그 길은 사용자 별칭을 탄다
                #   (`alias redraw next-tab` 이면 status 마다 다음 탭 → 무한 전환). 명령
                #   `redraw` 의 몸통(clientcmd)과 같은 세 줄을 직접 돈다. GUI 도 별칭 없이
                #   `request_redraw` 를 바로 보낸다.
                # pytmux-710: 전환이 청하는 다시 그리기는 **새 탭만**(`scope=window`) —
                #   안 보이는 탭까지 흔들면 그 출력이 전환 화면의 정착을 늦춘다.
                server_redrew = (
                    not key[0] and act.get("wid") is not None
                    and isinstance(switch_redraw, dict)
                    and switch_redraw.get("wid") == act["wid"])
                if not server_redrew:
                    self.send_cmd("request_redraw", scope="window")
                self._composite()
                self.refresh()

        def _fire_hook(self, event, env=None):
            cmd = self.hooks.get(event)
            if not cmd:
                return
            if not env:
                self._run_command(cmd)
                return
            # M16: 훅 명령(run-shell 래핑 시 subprocess 가 os.environ 상속)이 참조할
            # PYTMUX_* 컨텍스트를 잠깐 심고 복원한다(§8).
            saved = {k: os.environ.get(k) for k in env}
            try:
                for k, v in env.items():
                    os.environ[k] = str(v)
                self._run_command(cmd)
            finally:
                for k, old in saved.items():
                    if old is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = old

        @property
        def mode(self):
            return self._mode

        @mode.setter
        def mode(self, value):
            # 포커스 회신을 기다리는 동안 다른 모드를 거쳐 돌아온 것도 전이다.
            if getattr(self, "_mode", None) != value:
                self._mode = value
                self._mode_revision = getattr(self, "_mode_revision", 0) + 1

        def _dispatch(self, msg):
            t = msg.get("t")
            # 서버 능력 광고(pytmux-865)는 **연결의 첫 프레임일 때만** 받는다 — 그 자리여야 hello 를
            # 받은 그 서버의 것이다(옛 중간 서버가 흘린 상류의 광고를 우리 서버 것으로 안 읽게 ·
            # protocol.py «서버 능력 광고»). 첫 프레임이 아니면 그냥 버린다.
            first, self._caps_first = getattr(self, "_caps_first", False), False
            if t == "server_caps":
                if first:
                    self.server_caps = parse_server_caps(msg)
                    # 새 연결(재접속) — 한/영 자동 전환의 낱말 버퍼를 비운다(pytmux-868 · §8.3).
                    clientfeatures.autoswitch_reset(self)
                return
            if t == "ime_fix":
                # 한/영 교정 회신(pytmux-867 계약 · 요청한 클라에게만) → 배지 피드백(pytmux-868).
                clientfeatures.autoswitch_reply(self, msg)
                return
            if t == "layout":
                prev_active = self.layout.get("active")
                msg = _sane_layout(msg)       # 검수 2026-09-04 S2 — 기하를 믿기 전에
                self.layout = msg
                clientfeatures.autoswitch_target_changed(self)
                new_active = msg.get("active")
                # 레이아웃에 선언된 패널만 캐시로 유지한다(F-D 계열 F-F, 검수 2026-07-17).
                # `screen`/`screen-delta` 는 msg["pane"] 를 무검증으로 pane_content 키에
                # 넣는데, 신뢰불가 상류(원격 뷰)가 pane id 를 1..10^7 로 흘리면 클라
                # 메모리가 무한 증가했다 — layout 은 pane_content 를 declared pane 로
                # 정리한 적이 없었다. 매 layout 마다 선언되지 않은 패널의 캐시를 버린다.
                _declared = {p.get("id") for p in msg.get("panes", [])
                             if isinstance(p, dict)}
                if _declared:                     # 빈 layout 은 정리 보류(중간 상태 방지)
                    # `_prompt_buf`(패널별 입력 추적, 최대 4000자)도 같이 — 종전에는 빠져
                    # 죽은 패널 id 마다 남았다(검수 pytmux-34 #10).
                    for _cache in (self.pane_content, self.pane_wrap,
                                   self.pane_top, self.pane_scroll, self.pane_alt,
                                   self.pane_cwds, self.pane_view,
                                   getattr(self, "_prompt_buf", None) or {}):
                        for _pid in [k for k in _cache if k not in _declared]:
                            del _cache[_pid]
                    self._delta_no_base &= _declared
                    # 패널별 캐시를 든 기능도 같은 걸음에 정리한다(blocks 의
                    # 블록 목록 — 같은 무한 증가를 그쪽에서 다시 만들지 않게).
                    clientfeatures.panes_changed(self, _declared)
                # ESC 모드 방향키로 패널 전환을 요청했고(active 가 실제로 바뀜) 깜빡임이
                # 예약돼 있으면 새 활성 패널을 깜빡인다(요청 — 선택 패널 가시화).
                if (self._flash_pending and new_active is not None
                        and new_active != prev_active):
                    self._flash_pending = False
                    self._flash_pane(new_active)
                self._request_composite()
                if not self._attached:
                    self._attached = True
                    self._fire_hook("client-attached")
            elif t == "cwd":
                # 패널 셸의 작업 디렉터리(§10-21ⓧ2). 서버는 이 클라가 `cwd` 를 광고했을
                # 때만 보낸다. **없어졌다는 소식도 온다**(cwd=null) — 셸 통합이 꺼졌는데
                # 옛 기준으로 계속 풀면 조용히 틀린 경로를 복사한다.
                _pid = msg.get("pane")
                _cwd = msg.get("cwd")
                if _pid is not None:
                    if isinstance(_cwd, str) and _cwd:
                        self.pane_cwds[_pid] = _cwd
                    else:
                        self.pane_cwds.pop(_pid, None)
            elif t == "alert":
                # 알릴 일(pytmux-788) — `desktop-notify on` 이면 바깥 단말에 BEL·OSC 9/777 로
                # 되쓴다(패스스루). OS 알림으로 바꾸는 것은 바깥 단말의 몫이다.
                clientalert.on_alert(self, msg)
            elif t == "clipboard":
                # 패널 안 앱이 OSC 52 로 「이 글을 클립보드에 넣어라」 했다
                # (pytmux-420 ①). 서버는 base64 를 안 풀고 넘긴다 — OS 클립보드를
                # 가진 쪽이 여기다. `set set-clipboard off` 면 아무 일도 안 한다.
                # pytmux-706: `src:"user"` 는 **사용자가 판에서 직접 누른 복사**(턴 목록 판
                # c·p·r)다 — 드래그 복사와 같은 길(`copy_text`: 버퍼 + 클립보드 + «복사됨»)을
                # 타고 `set-clipboard` 에 안 막힌다(사용자 결정 Q2). 줄 펴기도 안 한다.
                if msg.get("src") == "user":
                    self._apply_user_clipboard(msg.get("data"))
                elif self.set_clipboard:
                    self._apply_remote_clipboard(msg.get("data"))
            elif t in ("img-put", "img-place", "img-data"):
                # 서버가 쥔 kitty 그림(pytmux-892) — `img` 를 광고했을 때(호스트가 그림을 알 때)만 온다.
                gfx = getattr(self, "host_gfx", None)
                if gfx is not None and gfx.on_msg(msg):
                    self._request_composite()
            elif t == "screen":
                # 행·세그먼트·커서 모양은 여기서 다듬는다 — 합성은 가드 밖이다(검수
                # pytmux-34 #3 · `_sane_rows`/`_sane_cursor`).
                self.pane_content[msg["pane"]] = (_sane_rows(msg["rows"]),
                                                  _sane_cursor(msg.get("cursor")))
                self.pane_wrap[msg["pane"]] = set(msg.get("wrap") or ())
                self.pane_alt[msg["pane"]] = msg.get("alt")
                self.pane_view[msg["pane"]] = _sane_view(msg.get("view"))
                if "top" in msg:
                    self.pane_top[msg["pane"]] = _wire_int(msg.get("top"))
                    # scr 부재 = 라이브(0). 매 프레임 덮어써야 "맨 아래로 돌아온"
                    # 전이를 놓치지 않는다(서버는 0 일 때 필드를 안 싣는다).
                    self.pane_scroll[msg["pane"]] = _wire_int(msg.get("scr"))
                self._delta_no_base.discard(msg["pane"])  # full 수신 → baseline 회복
                self._request_composite()
            elif t == "screen-delta":
                # B2: 바뀐 행만 받아 캐시된 rows 에 행 단위로 적용. base 가 없는
                # per-client 모델이라 직전 full/델타가 만든 캐시에 그대로 덮어쓴다.
                pid = msg["pane"]
                self.pane_view[pid] = None   # 접힌 뷰는 늘 full 이다.
                if "alt" in msg:
                    self.pane_alt[pid] = msg.get("alt")
                prev = self.pane_content.get(pid)
                if prev is None:
                    # §1.7 회복: baseline(직전 full) 없이 델타만 오면 바뀐 행을 둘
                    # 기준 캐시가 없어 행이 유실된다 — 원격 attach 시 업스트림의 초기
                    # full 이 '보는 클라 없음'으로 드롭되면 발생(원격 패널 영구 공백).
                    # 드롭 대신 redraw 를 1회 요청해 full 을 끌어온다(원격 패널이면
                    # request_redraw 가 업스트림으로 릴레이돼 그 원격 서버의 _send_full
                    # 을 받아온다). full 수신 전까지 중복 요청은 _delta_no_base 로 디바운스.
                    if pid not in self._delta_no_base:
                        self._delta_no_base.add(pid)
                        self.send_cmd("request_redraw")
                else:
                    rows = list(prev[0])
                    for item in (msg["rows"] if isinstance(msg["rows"], list) else ()):
                        if not (isinstance(item, (list, tuple)) and len(item) == 2
                                and isinstance(item[0], int)):
                            continue
                        y, segs = item
                        if 0 <= y < len(rows):
                            rows[y] = _sane_row(segs)
                        elif y == len(rows) and y < _LAYOUT_MAX_DIM:
                            # 행 수 상한(검수 pytmux-34 #11): 종전에는 `[N],[N+1],…` 를
                            # 이어 보내면 패널 높이와 상관없이 몇 줄이든 붙었다.
                            rows.append(_sane_row(segs))
                    self.pane_content[pid] = (rows, _sane_cursor(msg.get("cursor")))
                    self.pane_wrap[pid] = set(msg.get("wrap") or ())
                    if "top" in msg:
                        self.pane_top[pid] = _wire_int(msg.get("top"))
                        self.pane_scroll[pid] = _wire_int(msg.get("scr"))
                    self._request_composite()
            elif t == "status":
                # (`disabled_plugins` 칸은 읽지 않는다 — 플러그인 단위 끄기는 pytmux-802
                #  S03 에서 걷었다. 구판 서버가 비어 있지 않은 목록을 보내도 무시한다.)
                self.status.update_status(msg)
                # 원격 보기의 실효 능력(pytmux-875) — 탭 목록이 실린(온전한) status 만 판정한다.
                # 칸이 없으면 비운다(로컬 탭 · 옛 서버). 조각 status(GUI 포커스 등)는 안 건드린다.
                if "windows" in msg:
                    self.view_lacks = parse_view_lacks(msg)
                # Claude 상태(pane_claude 갱신 등)·프롬프트 히스토리·IME 표시 여부는
                # 기능이 흡수한다(`clientfeatures.status`). 코어는 호출만 한다.
                clientfeatures.status(self, msg)
                # single-border 전역 상태도 서버 권위값으로 반영(opts.json 영속)
                if "single_border" in msg:
                    self.single_border_on = bool(msg["single_border"])
                # 나머지 서버 옵션 현재값(:settings 표시용)도 권위값으로 갱신.
                for _k in ("coalesce_repaints", "nest_auto_attach", "vt_parser",
                           "window_size", "exit_empty", "exit_bang", "shell_integration",
                           "prompt_history_bar",
                           "claude_restore", "history_limit", "auto_rename",
                           "border_status", "monitor_activity", "monitor_bell"):
                    if _k in msg:
                        self.server_opts[_k] = msg[_k]
                # 컨텍스트 메뉴가 열려 있으면 토글 라벨(on/off)을 실제 상태로 갱신
                ms = getattr(self, "_menu_screen", None)
                if ms is not None:
                    ms.refresh_labels()
                self._update_tabbar()
                if self.set_titles:
                    self._apply_term_title(self.status._expand(self.title_fmt))
                wins = msg.get("windows", [])
                n = len(wins)
                if self._prev_winc and n > self._prev_winc:
                    self._fire_hook("after-new-window")
                self._prev_winc = n
                self._on_active_tab_switched(wins, msg.get("switch_redraw"))
                anybell = any(w.get("bell") for w in wins)
                if anybell and not self._prev_bell:
                    self._fire_hook("alert-bell")
                self._prev_bell = anybell
                # M16 절감 신호 에스컬레이션 훅(claude-limit/budget 등)은 claude-code
                # 플러그인의 client_status 훅(plugins.client_status, 위 766줄)으로 이전했다
                # (S5a) — 코어가 더는 claude.py(saver_hook_events)를 import 하지 않는다.
            elif t == "tree":
                if self._want_tree:
                    self._want_tree = False
                    purpose = getattr(self, "_tree_purpose", "choose")
                    if purpose == "status_tabs":
                        self._open_status_tabs(msg)
                    elif purpose == "tab_switcher":
                        # 탭 스위처 패널 하위행(팝업은 이미 떠 있음 — 지연 주입).
                        self._fill_tab_switcher_panes(msg)
                    else:
                        # (purpose=="usage" 트리 팝업은 token-usage→token-log 통합
                        #  (2026-06-12)으로 제거 — 요청자가 더 없다.)
                        self._open_choose_tree(msg)
                # 늦게 채운 앱 이름(서버가 시한을 넘겨 빈 이름으로 먼저 답한 뒤) — 열린 목록만 바꾼다.
                elif isinstance(self.screen, ChooseTreeScreen):
                    self.screen.update_names(msg)
                else:
                    self._fill_tab_switcher_panes(msg)
            elif t == "content":
                # 콘텐츠 탭 서버 자료 회신(pytmux-745) — 패널 id 로 짝지어 상태에 싣는다.
                clientcontent.on_content(self, msg)
            elif t == "version":
                if getattr(self, "_want_version", False):
                    self._want_version = False
                    self._show_version_popup(msg)
            elif t == "restart_check":
                if getattr(self, "_want_restart_check", False):
                    self._want_restart_check = False
                    self._show_restart_check_popup(msg)
                elif getattr(self, "_pending_restart", None):
                    # restart-server/restart-all 의 선행 드라이런 회신 — 안전성으로
                    # 실제 재시작을 게이트한다(FAIL 이면 재확인).
                    self._gate_restart_on_check(msg)
            elif t == "layouts":
                if self._want_layouts:
                    mode = self._want_layouts
                    self._want_layouts = None
                    self._open_choose_layout(msg.get("names", []), mode)
            elif t == "buffers":
                if self._want_buffers:
                    self._want_buffers = False
                    self._open_choose_buffer(msg.get("items", []))
            elif t == "claude_exact":
                # 정확 채널 회신(pytmux-857 · `promptreplace.EXACT_MSG`) — 기다리던 요청일 때만 쓴다.
                self._exact_reply(msg)
            elif t == "prompt_edit":
                # 직접 편집 회신(pytmux-855 · `claude/promptedit.py` REPLY) — 어긋나 멈췄으면 기대 글을
                # 그 패널의 작성창 초안으로(다음 esc Ins 의 시드). 알림은 서버가 따로 보낸다.
                from .clientfeatures import prompt_edit_reply
                prompt_edit_reply(self, msg)
            elif t == "search_results":
                if self._want_search_all:
                    self._want_search_all = False
                    self._open_search_results(msg)
            elif t == "debug_stats":
                # `debug-stats` 판의 서버 절반(pytmux-382) — 판이 `tick_cb` 로 읽어 붙인다.
                self._debug_server_stats = msg.get("stats") if isinstance(msg.get("stats"), dict) else None
            elif t == "plugin_screen":
                # ★ **정본의 Tier C(글 판) 렌더러**(pytmux-468 걸음 2 · 449 ⑵).
                #
                # 종전에 이 갈래가 **없었다**: 서버는 화면 스펙을 여섯이나 짓는데
                # (`claude-code/screenspec.py`) 그것을 그리는 것은 GUI 뿐이었고, 정본은
                # 화면마다 손으로 쓴 Textual 스크린을 갖고 있었다. 그래서 *"Tier C 스펙
                # 한 벌이면 두 클라가 같은 것을 그린다"* 는 **정본 쪽 절반이 비어 있었다.**
                #
                # 지금은 `kind:"text"` 한 모양을 받는다 — 그 판의 글을 **서버가 짓고**
                # (파서·문구가 한 벌) 정본은 `InfoScreen` 으로 읽는다. 목록·표는 아직
                # 각자 화면이라 여기서 안 받는다(⛔ 조용히 버리지 않는다 — 아래).
                # pytmux-705: `kind:"list"` 도 받는다(`clientspec.PluginListScreen`).
                if msg.get("kind") == "list":
                    self._open_plugin_list(msg)
                elif msg.get("kind") == "confirm":
                    self._open_plugin_confirm(msg)
                else:
                    self._open_plugin_text(msg)
            elif t == "enter_block_mode":
                pane, start, hist_id = (msg.get(k) for k in ("pane", "start", "history_id"))
                if (type(pane) is int and type(start) is int and start >= 0
                        and type(hist_id) is int and hist_id >= 0):
                    top = self.screen
                    if getattr(top, "pending_block_key", None) == f"{pane}:h{hist_id}":
                        top.pending_block_key = None
                        top.dismiss()
                        if not clientfeatures.handle_message(self, msg):
                            self.display_message(i18n.t("ph.block_missing"), severity="warn")
            elif t == "plugin_screen_close":
                self._close_plugin_list(str(msg.get("id") or ""))
            elif t == "pong":
                self._on_pong()   # 네트워크 RTT 표본(§10)
            elif t == "notice":
                # 서버발 일반 알림(§1.7 remote-attach 결과 등) — 상태줄 메시지로.
                # secs/dismissable 를 실으면 유지 시간·수동 닫기 가능 여부를 따른다
                # (실패 알림은 3초 유지 + 클릭/Enter 닫기, 아래 serverio).
                # 서버는 로케일을 모르므로(per-user 클라-로컬) key(rnotice.*)+kw 를
                # 실어 보낸다 — 여기서 자기 로케일로 번역한다. text 는 한국어 폴백.
                # §10-8: 서버가 실은 등급(sev)이 색·기호를 정한다. 모르는 값이면
                # clientnotices.normalize 가 info 로 낮춘다(구/신 버전 혼재 안전).
                # secs/dismissable 는 서버가 실은 값이 우선, 없으면 등급 기본값.
                _sev = msg.get("sev")
                # pytmux-1004: 붙기에 실패한 **새** 호스트는 인자 이력에서 되무른다.
                if msg.get("key") == "rnotice.attach_fail":
                    _kw = msg.get("kw") if isinstance(msg.get("kw"), dict) else {}
                    if isinstance(_kw.get("target"), str):
                        self._arghist_attach_failed(_kw["target"])
                # 유지 시간은 0.5~60초로 자른다 — NaN·inf·음수·문자열은 등급 기본값으로
                # (검수 pytmux-34 #4 덧붙임: 상류가 `secs: 1e9` 로 알림을 못 박지 않게).
                try:
                    _secs = float(msg["secs"]) if msg.get("secs") is not None else None
                except (TypeError, ValueError):
                    _secs = None
                if _secs is not None:
                    _secs = (None if _secs != _secs or _secs in (float("inf"), float("-inf"))
                             else min(60.0, max(0.5, _secs)))
                self.display_message(
                    self._notice_text(msg),
                    secs=_secs,
                    dismissable=(bool(msg["dismissable"])
                                 if msg.get("dismissable") is not None else None),
                    severity=_sev, source="server")
            elif t == "selection":
                # 마우스 드래그 선택(한 화면 초과 가능) 텍스트를 서버가 스크롤백에서
                # 뽑아 회신한 것 — 그대로 OS 클립보드에 넣는다. 빈 문자열이면 조용히
                # 무시(선택이 공백뿐인 경우 종전 동작과 동일).
                # ★ 묻지 않은 회신은 버린다(검수 pytmux-34 #5 · `_expect_selection`).
                _txt = msg.get("text") or ""
                if not self._take_selection_reply():
                    _txt = ""
                if _txt and isinstance(_txt, str):
                    _w, _fc = getattr(self, "_copy_unwrap_geom", (0, 0))
                    self.copy_selection_text(_txt, _w, _fc)
            elif t == "captured":
                self.display_message(i18n.t("msg.captured_chars",
                                            n=msg.get('chars', 0)))
            elif t == "restarting":
                # 작업 보존 재시작 통지(ⓔ): 곧 끊길 연결을 재접속으로 다룬다.
                self._reconnecting = True
                # 서버가 relaunch 를 실으면(외부 CLI restart-all) in-place 재접속
                # 대신 클라를 relaunch 한다 — 끊김 처리(_start_reader)에서 _relaunch
                # 를 세워 os.execv(새 클라 코드). 클라-측 begin_restart("all")이
                # 로컬로 세우던 플래그를, 외부 트리거에서는 서버 통지로 세운다.
                if msg.get("relaunch"):
                    self._relaunch_on_restart = True
                self.display_message(i18n.t("msg.server_restarting"))
            elif t == "bye":
                if self._restart_cold_done is not None:
                    self._restart_cold_bye = True
                    self._restart_cold_disconnected = True
                    return
                # 뒤따르는 EOF 를 드롭으로 읽어 다시 붙지 않게 한다(_reader_task 의 _ending 가드).
                self._ending = True
                message = i18n.t("msg.server_terminated")
                if self._restart_cold_error:
                    message = f"{self._restart_cold_error}\n{message}"
                self.exit(message=message)
            elif t == "error" and msg.get("error") in ("proto_mismatch", "auth_failed"):
                # 핸드셰이크 거절(pytmux-586 G5). 종전엔 이 프레임이 플러그인으로 넘어가 버려지고,
                # 이어지는 EOF 가 드롭 재접속을 6번 부른 뒤 `msg.server_lost`(«외부에서 강제
                # 종료됐는지 확인») 로 끝나 엉뚱한 곳을 의심하게 했다. 다시 붙어도 같은 답이라
                # 재접속하지 않고 까닭을 말하고 끝낸다(GUI 도 같은 글 — base::lifecycle).
                self._ending = True
                if msg.get("error") == "proto_mismatch":
                    sp = msg.get("server_proto")
                    text = i18n.t("msg.proto_mismatch",
                                  server=sp if isinstance(sp, int) else "?",
                                  client=PROTO_VERSION)
                else:
                    text = i18n.t("msg.auth_failed")
                self.exit(message=text)
            else:
                # 코어가 모르는 메시지(t)는 기능에 위임한다(ncd 의 nc_list 등).
                clientfeatures.handle_message(self, msg)

        # Claude Code 상태 메서드(_update_claude)는 `clientfeatures.FeatureAppMixin` 의
        # 메서드다(pytmux-811 S12).
        def show_status_tabs(self, initial=0):
            # 통합 상태 팝업(서버 탭)을 연다.
            self._status_tab_initial = initial
            self.request_tree(purpose="status_tabs")

        # 원격제어 토글/팝업(_toggle_remote_control·open_remote_control)과 시계·달력
        # 토글(toggle_clock/set_clock/toggle_calendar/set_calendar)은
        # `clientfeatures.FeatureAppMixin` 의 메서드다. 1초 틱·오버레이 닫기는
        # `clientfeatures.tick`·`close_overlay` 가 기능을 차례로 부른다.
        def _close_overlay(self, pane_id):
            """해당 패널의 오버레이(시계/달력/한도 화면)를 닫는다(패널 클릭/Shift+ESC
            공용 경로 — clientwidgets 의 패널 클릭이 모든 클릭마다 이걸 부른다). 닫은
            것이 있으면 재합성하고 True(코어가 입력을 소비), 없으면 False(코어가
            기본 동작 수행)."""
            if clientfeatures.close_overlay(self, pane_id):
                self._composite()
                return True
            return False

        def _close_active_overlay(self):
            """활성 패널의 오버레이를 닫는다(Shift+ESC). 닫았으면 True."""
            return self._close_overlay(self.layout.get("active"))

        def _clock_tick(self):
            # 1초마다: 시간 갱신이 필요한 오버레이(시계/달력 등)를 띄운 플러그인이
            # 있으면 재합성한다(없으면 idle — 아무 일도 안 함). 시계는 초, 달력은
            # 자정 넘김 '오늘' 강조 이동을 위해 갱신된다.
            # 콘텐츠 탭이 떠 있으면 업타임 줄이 늘도록 초마다 다시 그린다(pytmux-745).
            if clientfeatures.tick(self) or clientcontent.tick(self):
                self._composite()

        # ---- 네트워크 응답성 측정(§10): ping/pong RTT + 히스테리시스 ----
        # ---- RTT 핑/히스테리시스(_net_ping·_on_pong·_net_sample)는
        # _NetReconnectMixin(모듈 레벨, §5.4)으로 분리. ----

        # ---- 화면 합성(_composite·_request_composite·_do_pending_composite·
        # push_screen·pop_screen·_draw_tab_close)은 _RenderMixin(모듈 레벨, §5.4)으로
        # 분리. ----
        def send_cmd(self, action, **kw):
            if self.writer:
                kw["t"] = "cmd"
                kw["action"] = action
                if action in TAB_SWITCH_ACTIONS:
                    # pytmux-710: 서버가 전환·넛지·full 을 한 벌로 끝내고 status 에
                    # switch_redraw 를 붙인다(옛 서버는 이 칸을 무시한다).
                    kw["redraw"] = True
                # 새 탭/패널은 설정된 시작 디렉토리(default-path)를 함께 보낸다.
                # 서버가 current/home/<경로> 를 해석한다. 호출부에서 명시하면 우선.
                if action in ("split", "new_window") and "path" not in kw:
                    kw["path"] = getattr(self, "default_path", "current")
                if action == "copy_range":
                    # 플러그인(blocks)도 이 길로 묻는다 — 회신을 받을 표시는 여기서도
                    # 세운다(검수 pytmux-34 #5).
                    self._expect_selection()
                asyncio.create_task(write_msg(self.writer, kw))

        def send_input(self, data: bytes):
            if self.writer and data:
                # 라이브 PTY 팝업(#10-1)이 열려 있으면 입력을 **팝업 패널**로 보낸다
                # (팝업은 항상 포커스 — 트리 활성 패널 대신). 팝업 패널은 트리 밖이라
                # 서버는 pane_by_id 로 못 찾고 popup 직송 분기(serverio)로 그 PTY 에
                # 쓴다. 팝업이 없으면 평소대로 활성 패널로.
                pu = self.layout.get("popup")
                target = pu["id"] if pu else self.layout.get("active")
                asyncio.create_task(write_msg(self.writer, {
                    "t": "input", "pane": target,
                    "data": base64.b64encode(data).decode("ascii")}))

        def send_input_pane(self, pane_id, data: bytes):
            """send_input 의 명시-패널 버전 — 활성 패널을 바꾸지 않고 특정 패널 PTY 로
            입력 바이트를 보낸다(서버는 pane_by_id 로 라우팅). Claude footer 의
            'esc to interrupt' 클릭 → 그 패널에 ESC 주입 등에 쓴다."""
            if self.writer and data and pane_id is not None:
                asyncio.create_task(write_msg(self.writer, {
                    "t": "input", "pane": pane_id,
                    "data": base64.b64encode(data).decode("ascii")}))

        def action_ctrl_q(self):
            # Ctrl+Q 는 앱 종료가 아니라(종료는 detach 명령) 활성 패널로 전달(#25).
            # normal 모드에서만 패스스루 — 다른 모드는 그 모드 키 해석을 위해 무시.
            # (참고: 터미널 흐름제어 IXON 이 Ctrl+Q(XON)를 먹으면 앱까지 안 올 수
            #  있다 — 그건 터미널 설정 영역. 여기선 Textual quit 가로채기만 해제.)
            if self.mode == "normal":
                self.send_input(b"\x11")

        def send_mouse(self, pane_id, data: bytes):
            """마우스 패스스루: 특정 패널 PTY 로만 raw 마우스 시퀀스를 보낸다
            (입력 동기화/프롬프트 추적 제외 — 서버가 mouse 플래그로 구분)."""
            if self.writer and data:
                # 진단(mouse-debug): 클라가 "이 패널은 마우스 추적 ON"이라 믿고
                # 실제로 SGR/X10 바이트를 PTY 로 흘리는 순간을 그 믿음(mouse/sgr)과
                # 함께 남긴다. restart-all 후 SGR 시퀀스가 프롬프트에 텍스트로 박히는
                # Windows 버그(HANDOFF §10-H) 진단의 결정 신호 — 여기 찍히면 클라는
                # mouse>=1 로 믿고 보냈는데 앱은 추적 OFF 라 텍스트로 받은 것이다.
                if self.mouse_debug:
                    pl = next((q for q in self.layout.get("panes", [])
                               if q.get("id") == pane_id), None)
                    mt = pl.get("mouse") if pl else "?"
                    sgr = pl.get("mouse_sgr") if pl else "?"
                    self._log_mouse("pass", 0, 0,
                                    note=f"pane={pane_id} mouse={mt} sgr={sgr} "
                                         f"bytes={data!r}")
                asyncio.create_task(write_msg(self.writer, {
                    "t": "input", "pane": pane_id, "mouse": True,
                    "data": base64.b64encode(data).decode("ascii")}))

        def _log_mouse(self, kind, x, y, button=0, note=""):
            """마우스 진단 로그 한 줄(켜졌을 때만). 원격에서 휠 이벤트가 클라이언트
            (Textual)까지 도달하는지 확인하는 용도. 도달하면 여기 찍히고, 그래도
            스크롤이 안 되면 서버 scroll 처리/터미널 재그리기 쪽을 본다."""
            if not self.mouse_debug:
                return
            try:
                with open(self._mouse_log_path, "a") as f:
                    f.write(f"{time.strftime('%H:%M:%S')} {kind} "
                            f"x={x} y={y} b={button} mode={self.mode} {note}\n")
            except OSError:
                pass

        def _log_key(self, key):
            """진단: mouse-debug 가 켜졌을 때 '내비게이션 키'만 mouse.log 에 남긴다.
            휠 이벤트(scroll_up/down)가 한 줄도 안 찍히는데 휠을 굴릴 때마다 여기에
            `key up`/`key down` 이 쏟아지면, 상위 터미널이 휠을 화살표로 변환(1007
            미지원)해 보내는 것 — 1007 끄기(alt-scroll on)가 안 듣는 터미널이다.
            반대로 둘 다 안 찍히면 터미널이 휠을 아예 안 넘긴다(터미널 자체 스크롤백
            가로채기 등). **문자/단축키는 기록하지 않는다**(`_KEY_DIAG` 화이트리스트
            만) — 패널 입력 유출 방지."""
            if not self.mouse_debug:
                return
            if _normalize_key(key) not in _KEY_DIAG:
                return
            try:
                with open(self._mouse_log_path, "a") as f:
                    f.write(f"{time.strftime('%H:%M:%S')} key "
                            f"{_normalize_key(key)} mode={self.mode}\n")
            except OSError:
                pass

        def send_scroll(self, pane_id, delta=0, bottom=False, top=False):
            if self.writer:
                m = {"t": "scroll", "pane": pane_id}
                if bottom:
                    m["bottom"] = True
                elif top:
                    m["top"] = True
                else:
                    m["delta"] = delta
                asyncio.create_task(write_msg(self.writer, m))

        def _apply_ambiguous_wide(self, wide: bool):
            """모호폭 wide 모드를 런타임 전환한다(:set ambiguous-width). 클라 폭 모델
            (char_cells·Rich/Textual 측정)을 바꾸고, 서버에 통지(set_ambig)해 서버 pyte
            격자도 같은 폭으로 맞춘 뒤 앱을 SIGWINCH repaint 시킨다.

            ☠☠ **서버 통지는 «언제나» 한다 — 클라 값이 이미 같아도**(pytmux-507).
            폭 모델은 **클라 프로세스 전역**과 **서버 프로세스 전역** 두 벌이고 둘은 서로를
            모른다. 종전에는 클라 값이 같으면 첫 줄에서 돌아가 서버에 **아무것도 안
            알렸다** — 그래서 서버가 wide 인데 클라가 narrow 인 상태에 빠지면
            `:set ambiguous-width narrow` 가 **아무 일도 안 하는 명령**이 됐다. 사용자에게는
            「바꿨는데 화면이 그대로다」로만 보인다(실측 2026-09-15). 게다가 읽기
            (`set` 의 현재값 표시)는 **클라 값**이라 그 어긋남이 화면에 안 드러난다.
            ⇒ 이 명령은 「내 값을 바꾼다」가 아니라 **「둘을 이 값으로 맞춘다」**이다.

            ⚠ 로컬 재계산(탭바·상태줄·합성)은 **바뀐 때만** 한다 — 안 바뀌었으면 다시
            그릴 것이 없고, 서버가 보내올 full 프레임이 화면을 새로 채운다."""
            from . import cellwidth
            changed = cellwidth.ambiguous_wide() != wide
            if changed:
                cellwidth.set_ambiguous_wide(wide)    # 클라측 Textual/char_cells 폭
            if self.writer:                            # 서버 pyte 격자 + 앱 repaint
                asyncio.create_task(write_msg(
                    self.writer, {"t": "set_ambig", "wide": wide}))
            if changed:
                self._update_tabbar()                  # 탭바 라벨 폭 재계산
                self.status.refresh()
                self._composite()                      # 패널 합성 새 폭으로

        # ---- 복사/버퍼 ----
        # OS 클립보드 입출력은 앱 상태 비의존이라 clientclip.py 모듈 자유함수로
        # 분리했다(#12). 클로저는 거기에 위임만 한다.
        # ---- 클립보드/페이스트 버퍼: copy_text·paste_os_clipboard·
        # _do_paste_clipboard·choose_buffer·_open_choose_buffer 는 _ClipboardMixin
        # (모듈 레벨, §5.4)으로 분리. ----

        # ---- choose-tree ----
        # 코어 _open_status_tabs 는 서버 탭 하나를 연다(구 '토큰 사용량' 탭은 2026-06-12
        # token-log 팝업으로 통합·제거, REC 탭은 pytmux-930 에서 은퇴). (인패널 /usage 자동 팝업은 2026-06-17 제거 —
        # §3.9. 수동 usage-panel 명령도 pytmux-884 에서 은퇴했다.)
        # ---- 선택 팝업(request_tree·_open_status_tabs·_open_choose_tree·
        # save_layout_prompt·request_layouts·_open_choose_layout)은
        # _ChooseScreensMixin(모듈 레벨, §5.4)으로 분리. 버전/재시작/서버정보는
        # _RestartVersionMixin 으로 분리(둘 다 §5.4). ----

        # ---- 메뉴 ----
        def open_menu(self, pane_id=None):
            # 메뉴 대상 패널(주어진 패널, 없으면 활성). 배경 강조(#18)·동작 대상.
            self._menu_pane = pane_id or self.layout.get("active")
            self._menu_open = True
            self._composite()        # 대상 외 패널을 흐리게(메뉴 모달 아래로 보임)
            def handle(result):
                self._menu_open = False
                self._composite()    # dim 해제
                if result:
                    self._run_menu_action(result)
            self.push_screen(MenuScreen(), handle)

        def _run_menu_action(self, key):
            if key == "split_lr":
                self.send_cmd("split", orient="lr")
            elif key == "split_tb":
                self.send_cmd("split", orient="tb")
            elif key == "zoom":
                self.send_cmd("zoom")
            elif key == "kill_pane":
                self.send_cmd("kill_pane")
            elif key == "rotate":
                self.send_cmd("rotate", forward=True)
            elif key == "swap_pane":
                self.send_cmd("swap_pane", forward=True)
            elif key == "break_pane":
                self.send_cmd("break_pane")
            elif key == "join_pane":
                # join-pane 은 대상 탭 인자가 필요 — 명령 프롬프트에 미리 채워 준다
                # (rename-pane 메뉴와 동일 패턴, §2.7).
                self.open_prompt("command", "", initial="join-pane ")
            elif key == "merge_remote_tab":
                self.merge_remote_tab_picker()
            elif key == "rename_pane":
                self.open_prompt("command", "", initial="rename-pane ")
            elif key == "next_layout":
                self.send_cmd("cycle_layout")
            elif key == "select_layout":
                # 레이아웃 프리셋 선택기(명령 옵션 모달 재사용 — 키보드만으로 선택).
                opts = COMMAND_OPTIONS.get("select-layout")
                if opts:
                    def _run(line):
                        if line:
                            self._run_command(line)
                    self.push_screen(CommandOptionsScreen(
                        "select-layout", i18n.t("screen.layout_preset"), opts),
                        _run)
            elif key == "search":
                self.open_prompt("search", i18n.t("search.scrollback"))
            elif key == "search_all":
                self.search_all()
            elif key == "sync":
                self.send_cmd("set_sync")
            elif key == "autoresume":
                self.send_cmd("set_autoresume")
            elif key == "prompt_clear":
                self.send_cmd("set_prompt_clear")
            elif key == "choose_tree":
                self.request_tree()
            elif key == "new_window":
                self.send_cmd("new_window")
            elif key == "new_claude_window":
                self._run_command("new-claude-tab")
            elif key == "rename_window":
                cur = self._active_window_name()
                self.open_prompt("rename_window", cur or "rename-tab",
                                 suggest=cur)   # 현재 이름=ghost(타이핑=덮어쓰기)
            elif key == "kill_window":
                self.confirm_kill_tab()
            elif key == "toggle_pin":
                # 항목7: 활성 탭 고정 토글(원격 탭 거부 가드 포함 — clientcmd 경유).
                self._run_command("pin-toggle")
            elif key == "next_window":
                self.send_cmd("next_window")
            elif key == "prev_window":
                self.send_cmd("prev_window")
            elif key == "layout_save":
                self.save_layout_prompt()
            elif key == "layout_load_over":
                self.request_layouts("over")
            elif key == "layout_load_new":
                self.request_layouts("new")
            elif key == "command":
                self.open_prompt("command", "")
            elif key == "mouse_help":
                self._run_command("mouse-help")   # list-keys "키 · 마우스" 팝업(§2.2)
            elif key == "detach":
                self.exit(message="detached")
            elif key == "kill_server":
                self.confirm_kill_server()
            else:
                # 플러그인 메뉴 항목(§2.7): key = 그 플러그인의 명령 이름 —
                # 명령 디스패치로 폴백(미지 키는 _run_command 가 조용히 무시).
                self._run_command(key)

        # ---- 프롬프트 / 명령 ----
        def _notice_text(self, msg):
            """서버발 notice 를 현재 로케일 문자열로. 서버는 로케일을 모르므로(per-user
            클라-로컬) key(rnotice.*)+kw 를 싣고, 실패 원인은 detail(키 포함)로 싣는다.
            여기서 detail 을 먼저 자기 로케일로 합성해 {why} 에 채운 뒤 본문 키를 번역한다.
            key 가 없으면(구서버/플러그인) text 를 그대로 — 한국어 폴백."""
            kw = msg.get("kw")
            kw = dict(kw) if isinstance(kw, dict) else {}
            detail = msg.get("detail")
            if isinstance(detail, dict) and detail:
                dkey = detail.get("key")
                dkw = detail.get("kw")
                dkw = dkw if isinstance(dkw, dict) else {}
                dtext = str(detail.get("text", ""))
                # ★ 본문과 같은 규칙(검수 pytmux-34 #4 — 09-04 S4 가 빠뜨린 갈래): 카탈로그
                #   에 없는 키면 서버가 보낸 `detail.text` 가 **형식 문자열**이 됐다
                #   (`{a:>999999999}` 한 통이 GB 단위 할당). 그때는 `{이름}` 자리만 채운다.
                if isinstance(dkey, str) and dkey and i18n.has(dkey):
                    kw["why"] = i18n.t(dkey, **dkw)
                elif dkey:
                    kw["why"] = i18n.safe_format(dtext, dkw)
                else:
                    kw["why"] = dtext
            key = msg.get("key")
            if not isinstance(key, str):
                key = None
            # ★ 카탈로그에 없는 키면 **서버가 보낸 글이 형식 문자열**이 된다 — 그때는
            #   `{이름}` 자리만 채운다(검수 2026-09-04 S4: `{why.__class__}`·`{why:>10000000}`).
            if key and i18n.has(key):
                text = i18n.t(key, **kw)
            elif key:
                text = i18n.safe_format(str(msg.get("text", "")), kw)
            else:
                text = str(msg.get("text", ""))
            # 상태줄 한 줄이다 — 서버 값 하나로 수 MB 가 되지 않게 자른다.
            return text if len(text) <= 2000 else text[:2000] + "…"

        def display_message(self, text, secs=None, dismissable=None,
                            severity=clientnotices.DEFAULT_SEVERITY,
                            source="local"):
            """상태줄 한 줄 알림(§10-8). `severity` 가 색·기호·기본 유지시간·수동
            닫기 여부를 정한다 — 호출부가 매번 정하지 않게 등급 기본값을 쓰고,
            `secs`/`dismissable` 를 명시하면 그쪽이 이긴다(기존 호출부 동작 보존:
            등급 미지정 = info = 종전과 같은 2초·자동 닫힘).

            표시와 **동시에 이력에 적는다** — 2초 뒤 사라져도 배지·이력 팝업으로
            되짚을 수 있어야 한다는 것이 이 기능의 요구다."""
            sev = clientnotices.normalize(severity)
            if secs is None:
                secs = clientnotices.default_secs(sev)
            if dismissable is None:
                dismissable = clientnotices.default_dismissable(sev)
            # 이력은 **번역이 끝난 최종 문구**로 남긴다(키+kw 로 저장하면 로케일을
            # 바꿨을 때 이력이 뒤섞인다 — 설계 §4).
            self._notices.add(text, sev, source)
            self.status.message = text
            self.status.message_sev = sev
            self._msg_dismissable = dismissable
            self._refresh_notice_badge()
            self.status.refresh()
            # 이전 메시지 타이머가 살아 있으면 멈춘다 — 새 메시지를 옛 타이머가
            # 조기에 지우지 않도록(수동 닫기 dismissable 메시지에서 특히 중요).
            if self._msg_timer is not None:
                self._msg_timer.stop()
            self._msg_timer = self.set_timer(secs, self._clear_message)

        def _clear_message(self):
            self.status.message = None
            self.status.message_sev = clientnotices.DEFAULT_SEVERITY
            self._msg_dismissable = False
            self._msg_timer = None
            # 메시지가 ESC 모드 하단 포커스 대상이었으면 포커스도 해제(잔상 방지).
            if self.status.focus_btn == "msg":
                self.status.focus_btn = None
                self._status_focus = None
            self.status.refresh()

        def _dismiss_message(self):
            """수동 닫기(클릭/터치·ESC 모드 Enter): 타이머를 멈추고 즉시 지운다."""
            if self._msg_timer is not None:
                self._msg_timer.stop()
            self._clear_message()

        # ---- §10-8 알림 이력(배지·팝업) ----
        def _refresh_notice_badge(self):
            """상태줄 미확인 배지 상태(수·최고 등급 색)를 이력에서 다시 계산한다.
            이력이 비었거나 전부 확인됐으면 배지는 그려지지 않는다(빈 배지는 소음)."""
            sb = self.status
            sb.notices_n = self._notices.unseen()
            sb.notices_sev = self._notices.unseen_severity()
            sb.notices_total = len(self._notices)

        def open_notice_history(self):
            """지나간 알림 이력 팝업(상태줄 배지 클릭·ESC 모드 `notices` Enter).
            여는 순간 전부 '확인'으로 돌려 배지 색이 평시로 돌아간다."""
            entries = self._notices.entries()
            self._notices.mark_seen()
            self._refresh_notice_badge()
            self.status.refresh()
            self.push_screen(NoticeHistoryScreen(entries))

        def _restart_status_timer(self):
            if self._status_timer is not None:
                self._status_timer.stop()
            self._status_timer = self.set_interval(
                self.status_interval, self.status.refresh)

        def apply_option(self, name, val):
            """클라이언트 측 옵션을 런타임에 적용."""
            if name == "prefix":
                self.prefix_key = _tmux_key_to_textual(val)
                self.prefix_bytes = _key_to_ctrl_bytes(self.prefix_key)
            elif name == "mouse":
                self.mouse_enabled = val.lower() in ("on", "true", "1", "yes")
                self._sync_shift_escape()       # pytmux-972
            elif name in ("mouse-drag-copy", "mouse_drag_copy"):
                self.mouse_drag_copy = drag_copy_policy(val)
                self._sync_shift_escape()       # pytmux-972
            elif name in ("set-clipboard", "set_clipboard"):
                # 패널 안 앱이 OSC 52 로 넣으라 한 글을 **이 클라의** OS 클립보드에
                # 쓸지. 클라마다 따로 정한다 — 한 세션에 여러 사람이 붙어 있을 때
                # 남의 복사가 내 클립보드를 덮는 것을 각자 끌 수 있어야 한다.
                self.set_clipboard = val.lower() in ("on", "true", "1", "yes")
            elif name in ("claude-edit-keys", "claude_edit_keys"):
                self.claude_edit_keys = val.lower() in ("on", "true", "1", "yes")
            elif name in ("claude-edit-undo-key", "claude_edit_undo_key"):
                self.claude_edit_undo_key = claude_edit_undo_value(val)
            elif name in ("claude-edit-select", "claude_edit_select"):
                self.claude_edit_select = claude_edit_select_value(val)
            elif name in ("claude-edit-ctrl-a", "claude_edit_ctrl_a"):
                self.claude_edit_ctrl_a = claude_edit_ctrl_a_value(val)
            elif name in ("mouse-drag-threshold", "mouse_drag_threshold"):
                # 드래그 확정 최소 이동(칸). 범위 밖/비숫자는 무시하고 알린다.
                try:
                    self.mouse_drag_threshold = max(1, min(20, int(val.strip())))
                except (AttributeError, ValueError):
                    self.display_message(i18n.t("msg.mouse_drag_threshold_bad"),
                                         severity="error")
                else:
                    self.display_message(i18n.t("msg.mouse_drag_threshold",
                                                n=self.mouse_drag_threshold))
            elif name in ("copy-unwrap", "copy_unwrap"):
                self.copy_unwrap = val.lower() in ("on", "true", "1", "yes")
                self.display_message(i18n.t(
                    "msg.copy_unwrap",
                    state=("ON" if self.copy_unwrap else "OFF")))
            elif name in ("mouse-debug", "mouse-log"):
                self.mouse_debug = val.lower() in ("on", "true", "1", "yes")
                if self.mouse_debug:
                    self.display_message(
                        i18n.t("msg.mouse_log", path=self._mouse_log_path))
            elif name == "alt-scroll":
                # on = 대체 스크롤 모드(1007) 비활성(휠을 실제 마우스 이벤트로) — 기본.
                # off = 터미널 기본 동작에 맡김(휠이 화살표로 갈 수 있음).
                self.disable_alt_scroll = val.lower() in ("on", "true", "1", "yes")
                self._term_write(
                    "\x1b[?1007l" if self.disable_alt_scroll else "\x1b[?1007h")
                self.display_message(i18n.t(   # 검수 pytmux-34 #15 — 카탈로그로
                    "msg.alt_scroll_on" if self.disable_alt_scroll
                    else "msg.alt_scroll_off"))
            elif name in ("ambiguous-width", "ambiguous_width"):
                # 모호폭(East Asian Ambiguous: → · — 등) 폭 모드 런타임 전환:
                # narrow(1칸)|wide(2칸)|auto. 단말과 앱(Claude Code 등)의 모호폭 셈법이
                # 다를 때(예: 단말 2칸 + Claude 1칸 → 스크롤 부분갱신 글자 겹침) 사용자가
                # 직접 맞춘다. 클라 폭 모델 + 서버 pyte 격자를 함께 전환하고 화면을
                # 새 폭으로 다시 그린다(set_ambiguous_wide).
                v = val.strip().lower()
                if v == "auto":
                    wide = bool(getattr(self, "_ambig_auto_wide", False))
                elif v in ("wide", "2", "double", "full"):
                    wide = True
                else:                              # narrow|1|single|half|off
                    wide = False
                self._apply_ambiguous_wide(wide)
                self.display_message(
                    "모호폭: " + ("wide(2칸)" if wide else "narrow(1칸)")
                    + (" · auto" if v == "auto" else ""))
            elif name == "status-bg":
                self.status.bg = val
                self.status.refresh()
            elif name == "status-fg":
                self.status.fg = val
                self.status.refresh()
            elif name == "mode-keys":
                self.mode_keys = "emacs" if val == "emacs" else "vi"
            elif name == "status-left":
                self.status.left_fmt = val
                self.status.refresh()
            elif name == "status-right":
                self.status.right_fmt = val
                self.status.refresh()
            elif name == "status":
                # status N — 상태표시줄 줄 수(0~5). on/off 는 1/0 으로.
                v = val.strip().lower()
                if v in ("on", "true", "yes"):
                    self.set_status_lines(1)
                elif v in ("off", "false", "no"):
                    self.set_status_lines(0)
                else:
                    try:
                        self.set_status_lines(int(v))
                    except ValueError:
                        pass
            elif name == "status-format":
                # status-format <line> <fmt...> — 보조 줄(line>=1) 포맷 지정.
                parts = val.split(None, 1)
                if parts:
                    try:
                        idx = int(parts[0])
                    except ValueError:
                        idx = -1
                    if idx >= 1:
                        self.status.extra[idx] = parts[1] if len(parts) > 1 else ""
                        self.status.refresh()
            elif name == "status-position":
                self.status_position = "top" if val == "top" else "bottom"
                self._apply_status_position()
            elif name == "remote-title":
                from .clientutil import REMOTE_TITLE_CHOICES
                self.remote_title = (val if val in REMOTE_TITLE_CHOICES
                                     else "full")
                # 탭바는 이름·폭 시그니처로 캐시한다 — 형식이 바뀌면 그 시그니처도
                # 바뀌지만, 새로 그리라고 여기서 한 번 깨워 준다(다음 status 를 기다리면
                # 방금 바꾼 것이 안 먹은 것처럼 보인다).
                self.tabbar.refresh()
            elif name == "status-interval":
                try:
                    self.status_interval = max(1, int(val))
                    self._restart_status_timer()
                except ValueError:
                    pass
            elif name == "set-titles":
                self.set_titles = val.lower() in ("on", "true", "1", "yes")
            elif name == "desktop-notify":
                self.desktop_notify = val.lower() in ("on", "true", "1", "yes")
            elif name == "set-titles-string":
                self.title_fmt = val
            elif name in ("tab-bar", "tabbar"):
                self.set_tab_bar_always(
                    val.lower() in ("always", "on", "true", "1", "yes"))
            elif name in ("default-path", "default_path"):
                # 새 탭/패널 시작 디렉토리(current/home/<경로>). 기존엔 config 로딩
                # 전용이라 런타임 set 이 무시됐다 — :settings 에서 바꿀 수 있게 보강.
                self.default_path = val.strip()
            elif name in ("claude-command", "claude_command"):
                # `esc c` 가 새 탭에서 실행할 명령(pytmux-137).
                self.claude_command = val.strip()
            elif name in ("strip-box-drawing", "strip_box_drawing"):
                # 설정 파일 줄·런타임 명령은 됐는데 `:set strip-box-drawing` 만 조용히
                # 무시됐다(pytmux-537 ①). 값 해석·알림은 런타임 명령 한 곳이 쥔다.
                on = val.strip().lower() in ("on", "true", "1", "yes")
                self._run_command("strip-box-drawing " + ("on" if on else "off"))

        def apply_setting(self, desc, value):
            """:settings 화면의 한 설정을 런타임 적용 + 영속한다(흩어진 적용 로직을
            재구현하지 않고 기존 명령 경로를 그대로 호출). value 는 정규형 문자열.

            적용: f"{desc['cmd']} {value}" 를 _run_command — config 옵션은 `set …`
            경로(apply_option), inactive-dim·서버 토글·lang 은 각자의 기존 분기로 간다.
            영속: backend=='config' 면 config 파일에 set 줄 기록(없으면 추가), 서버·
            lang 은 그 명령이 이미 opts.json/.lang 에 영속하므로 추가 작업 없음."""
            cmd = desc.get("cmd")
            if not cmd:
                return
            self._run_command(f"{cmd} {value}".strip())
            if desc.get("backend") == "config":
                try:
                    set_config_option(desc["key"], value, self._config_path)
                except OSError as e:
                    # 설정이 **디스크에 안 남은** 실패 — 조용히 지나가면 다음 기동에
                    # 값이 사라진 이유를 알 수 없다(§10-8 N4: 등급 error).
                    self.display_message(i18n.t("msg.setting_save_failed",
                                                err=str(e)), severity="error")

        def setting_current(self, key):
            """:settings 행에 표시할 현재 값(정규형 문자열). 클라가 추적하지 않는
            서버 토글(coalesce/nest-auto-attach/vt-parser/monitor-*/automatic-rename/
            pane-border-status)은 None — 화면이 '현재값 미상(서버)'으로 표시한다."""
            st = self.status
            if key == "inactive-dim":
                return "on" if self.inactive_dim else "off"
            if key == "inactive-dim-ratio":
                return f"{self.inactive_dim_ratio:.2f}"
            if key == "strip-box-drawing":
                return "on" if self.strip_box_drawing else "off"
            if key in ("tab-bar", "tabbar"):
                return "always" if self.tab_bar_always else "auto"
            if key == "status-position":
                return self.status_position
            if key == "remote-title":
                return self.remote_title
            if key == "single-border":
                return "on" if self.single_border_on else "off"
            if key == "language":
                return self.lang
            if key == "mouse":
                return "on" if self.mouse_enabled else "off"
            if key in ("mouse-drag-copy", "mouse_drag_copy"):
                return drag_copy_policy(self.mouse_drag_copy)
            if key in ("set-clipboard", "set_clipboard"):
                return "on" if self.set_clipboard else "off"
            if key in ("claude-edit-keys", "claude_edit_keys"):
                return "on" if self.claude_edit_keys else "off"
            if key in ("claude-edit-undo-key", "claude_edit_undo_key"):
                return self.claude_edit_undo_key
            if key in ("claude-edit-select", "claude_edit_select"):
                return self.claude_edit_select
            if key in ("claude-edit-ctrl-a", "claude_edit_ctrl_a"):
                return self.claude_edit_ctrl_a
            if key in ("mouse-drag-threshold", "mouse_drag_threshold"):
                return str(self.mouse_drag_threshold)
            if key in ("copy-unwrap", "copy_unwrap"):
                return "on" if self.copy_unwrap else "off"
            if key == "mode-keys":
                return self.mode_keys
            if key == "alt-scroll":
                return "on" if self.disable_alt_scroll else "off"
            if key in ("ambiguous-width", "ambiguous_width"):
                from . import cellwidth
                return "wide" if cellwidth.ambiguous_wide() else "narrow"
            if key == "prefix":
                return textual_key_to_tmux(self.prefix_key) or self.prefix_key
            if key == "default-path":
                return getattr(self, "default_path", "current")
            if key in ("claude-command", "claude_command"):
                return getattr(self, "claude_command", "claude")
            if key == "set-titles":
                return "on" if self.set_titles else "off"
            if key == "desktop-notify":
                return "on" if self.desktop_notify else "off"
            if key == "status-interval":
                return str(self.status_interval)
            if key == "status-left":
                return self.status.left_fmt or ""
            if key == "status-right":
                return self.status.right_fmt or ""
            if key == "status-bg":
                return self.status.bg or ""
            if key == "status-fg":
                return self.status.fg or ""
            if key == "synchronize-panes":
                return "on" if getattr(st, "sync", False) else "off"
            # Claude 줄(도구 표 `TOOL_SETTINGS` · pytmux-882 — 옛 claude-settings 팝업에서 옮겼다).
            # 값은 서버 status 가 싣는 칸을 상태줄 위젯이 흡수해 둔 것이다(`clientstatus.absorb`).
            if key == "claude-auto-yes":
                return "on" if getattr(st, "claude_auto_yes", False) else "off"
            if key == "claude-auto-redraw":
                from .claude import norm_redraw_mode
                return norm_redraw_mode(getattr(st, "claude_auto_redraw", "off"))
            if key == "prompt-clear":
                return "on" if getattr(st, "prompt_clear", False) else "off"
            # 서버 권위 옵션(status 가 self.server_opts 에 채움). 미수신이면 None.
            _srv = {"coalesce-repaints": "coalesce_repaints",
                    "win-mouse-motion": "win_mouse_motion",
                    "nest-auto-attach": "nest_auto_attach",
                    "vt-parser": "vt_parser",
                    "window-size": "window_size",
                    "exit-empty": "exit_empty",
                    "exit-bang": "exit_bang",
                    "shell-integration": "shell_integration",
                    "prompt-history-bar": "prompt_history_bar",
                    "claude-restore": "claude_restore",
                    "history-limit": "history_limit",
                    "automatic-rename": "auto_rename",
                    "pane-border-status": "border_status",
                    "monitor-activity": "monitor_activity",
                    "monitor-bell": "monitor_bell"}
            if key in _srv:
                v = self.server_opts.get(_srv[key])
                if v is None:
                    return None
                if key in ("vt-parser", "window-size"):  # enum: 값 그대로
                    return v
                if key == "history-limit":   # 숫자: 문자열로
                    return str(v)
                return "on" if v else "off"
            return None   # 링크 등


        def show_options(self):
            lines = [
                f"prefix      {self.prefix_key}",
                f"mouse       {'on' if self.mouse_enabled else 'off'}",
                f"mouse-drag-copy {drag_copy_policy(self.mouse_drag_copy)}",
                f"mouse-drag-threshold {self.mouse_drag_threshold}",
                f"copy-unwrap {'on' if self.copy_unwrap else 'off'}",
                f"set-clipboard {'on' if self.set_clipboard else 'off'}",
                f"mouse-debug {'on' if self.mouse_debug else 'off'}",
                f"alt-scroll  {'on' if self.disable_alt_scroll else 'off'}",
                f"status-bg   {self.status.bg}",
                f"status-fg   {self.status.fg}",
                f"mode-keys   {self.mode_keys}",
            ]
            self.push_screen(InfoScreen(lines, title="options"))

        def reload_config(self, path=None):
            cfg = load_config(path)
            self.prefix_key = cfg["prefix"]
            self.prefix_bytes = _key_to_ctrl_bytes(self.prefix_key)
            self.bindings = cfg["bindings"]
            self.root_bindings = cfg.get("root_bindings", {})
            self.aliases = cfg.get("aliases", {})
            self.hooks = cfg.get("hooks", {})
            self.mouse_enabled = cfg["mouse"]
            self.mouse_drag_copy = drag_copy_policy(cfg.get("mouse_drag_copy"))
            self._sync_shift_escape()           # pytmux-972
            self.mode_keys = cfg["mode_keys"]
            self.status.bg = cfg["status_bg"]
            self.status.fg = cfg["status_fg"]
            if "status_left" in cfg:
                self.status.left_fmt = cfg["status_left"]
            if "status_right" in cfg:
                self.status.right_fmt = cfg["status_right"]
            self.set_tab_bar_always(cfg.get("tab_bar_always", True))
            self.default_path = cfg.get("default_path", "current")
            self.claude_command = cfg.get("claude_command", "claude")
            self.status.refresh()

        def _active_window_name(self):
            for w in self.status.windows:
                if w.get("active"):
                    return w.get("name", "")
            return ""

        def _active_pane_title(self):
            act = self.layout.get("active")
            for p in self.layout.get("panes", []):
                if p["id"] == act:
                    return (p.get("title") or "").strip()
            return ""

    return PytmuxApp(sock_path)


def _relaunch_self():
    """현재 클라이언트를 os.execv 로 같은 인자로 교체 재실행한다(restart-all·크래시
    자동복구 공용). `python pytmux.py …`(스크립트)면 인터프리터로, 설치된 콘솔
    스크립트(실행권한 있는 비-.py)면 그 실행파일로 원 동작(attach)을 재현한다.
    execv 실패 시 분리 프로세스로라도 새 클라를 띄운다. 정상 경로면 돌아오지 않는다."""
    import sys
    argv0 = sys.argv[0]
    if argv0.endswith(".py") or not os.access(argv0, os.X_OK):
        cmd = [sys.executable] + sys.argv
    else:
        cmd = list(sys.argv)
    try:
        os.execv(cmd[0], cmd)
    except OSError:
        try:
            proc.spawn_detached(cmd)
        except OSError:
            pass


def _log_client_crash(sock_path: str, tb: str):
    """클라이언트 미처리 예외 트레이스백을 `<sock>.client.crash.log` 에 append 한다.
    클라는 Terminal 안에서 도는데 크래시하면 트레이스백이 터미널 스크롤백(휘발)으로만
    가 사후분석이 불가능했다(docs/INVESTIGATION §7.2-A). 디스크에 남겨 다음 재발 시
    원인을 즉시 잡게 한다. 로깅 자체는 절대 실패를 전파하지 않는다(best-effort)."""
    try:
        path = ipc.state_base(sock_path) + ".client.crash.log"
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"\n==== {stamp} pid={os.getpid()} "
                    f"ver={version.code_version()} ====\n")
            f.write(tb)
    except Exception:
        pass


# 크래시 자동복구 상한: 같은 클라가 연쇄 크래시(뜨자마자 또 죽음)하면 무한 execv
# 루프가 되므로 막는다. execv 는 프로세스 메모리를 갈아끼우니 카운터는 환경변수로
# 대를 넘긴다. 빠른 재크래시만 누적하고(아래 _CRASH_LOOP_WINDOW), 이 횟수를 넘으면
# 자동복구를 멈춘 채 사용자에게 알리고 종료한다.
_CLIENT_CRASH_RELAUNCH_MAX = 5
# 이 시간(초) 안에 다시 크래시하면 '연쇄 크래시 루프'로 보고 카운트한다. 오래
# 정상 동작하다 죽은 건 새 카운트(1)로 리셋 — 정상 사용 중 어쩌다 난 크래시가
# 복구 예산을 소진하지 않게 한다.
_CRASH_LOOP_WINDOW = 30.0


def _crash_relaunch_count() -> int:
    try:
        return int(os.environ.get("PYTMUX_CLIENT_CRASH_N", "0"))
    except ValueError:
        return 0


def run_client(sock_path: str, session: str | None = None):
    while _run_client_once(sock_path, session):
        session = None


def _run_client_once(sock_path: str, session: str | None) -> bool:
    """Run one TUI and return True if its cold restart succeeded."""
    import sys
    config = load_config()
    # East Asian Ambiguous 폭 자동감지(cellwidth): Textual 이 단말을 점유하기 전,
    # 여기서 CPR 로 단말이 모호폭을 2칸으로 그리는지 측정해 폭 모델(클라 합성·Rich/
    # Textual 측정·서버 pyte)을 일관 전환한다. 기본 narrow 면 패치 미설치라 무영향.
    try:
        from . import cellwidth
        from .launcher import detect_ambiguous_width
        mode = detect_ambiguous_width(config.get("ambiguous_width", "auto"))
        cellwidth.set_ambiguous_wide(mode == "wide")
        # 런타임 `:set ambiguous-width auto` 전환이 CPR 을 재프로브하지 않도록(Textual
        # 이 단말을 점유한 뒤라 위험) 시작 시 감지값을 캐시한다.
        config["_ambig_auto_wide"] = (mode == "wide")
    except Exception:
        pass
    app = build_client_app(sock_path, config, session)
    crashed = None
    start = time.monotonic()
    try:
        app.run()
    except Exception:    # Textual 밖으로 샌 미처리 예외 = 클라이언트 크래시
        crashed = traceback.format_exc()
    elapsed = time.monotonic() - start
    if crashed is not None:
        # 크래시: 트레이스백을 영속화하고(사후분석), 한도 내에서 새 클라로 자가
        # 재기동해 화면을 회복한다. 데몬(서버)이 셸/PTY/세션을 들고 있어 멀쩡하므로
        # 새 클라가 재attach 하면 작업이 그대로 이어진다(tmux 모델).
        _log_client_crash(sock_path, crashed)
        n = (_crash_relaunch_count() + 1) if elapsed < _CRASH_LOOP_WINDOW else 1
        if n <= _CLIENT_CRASH_RELAUNCH_MAX:
            os.environ["PYTMUX_CLIENT_CRASH_N"] = str(n)
            _relaunch_self()       # 새 클라로 재기동(서버 생존 → 보통 즉시 재attach)
            return False
        # 상한 초과(연쇄 크래시): 자동복구 중단 — 무한 루프 방지, 사용자에게 알림.
        sys.stderr.write(
            "pytmux: 클라이언트가 반복 크래시해 자동복구를 멈춥니다.\n"
            f"  트레이스백: {ipc.state_base(sock_path)}.client.crash.log\n")
        sys.exit(1)
    # 정상 종료: 크래시가 아니므로 복구 카운터를 비운다(다음 세션은 깨끗이 시작).
    os.environ.pop("PYTMUX_CLIENT_CRASH_N", None)
    if getattr(app, "_restart_cold_succeeded", False):
        return True
    # 전체 재시작(restart-all): app 이 _relaunch 를 세우고 종료했으면, textual 이
    # 터미널을 정상복구한 지금(run 반환 후) 자신을 os.execv 로 교체해 새 클라 코드로
    # 다시 attach 한다(이미 re-exec 된 서버에 재접속해 셸/세션 보존).
    if getattr(app, "_relaunch", False):
        _relaunch_self()
    return False
