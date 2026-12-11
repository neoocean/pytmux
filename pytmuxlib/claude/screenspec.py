"""Tier C **선언형 화면 스펙** — claude-code 의 팝업을 자료로 준다(pytmux-35).

# 왜 이 파일인가

정본은 이 판들을 Textual 팝업으로 띄운다. 네이티브 클라는 파이썬을 못 읽어 그 화면을 못
띄우고, 그래서 팔레트에는 보이는데 눌러도 *"이 플러그인은 화면 스펙을 제공하지 않습니다"* 로
끝났다 — 죽은 줄이다. 그 판을 서버가 **자료로** 지어 두 클라가 한 벌을 그린다:

| 명령 | 정본 화면 | 여기서 |
|---|---|---|
| `prompt-clear-queue` | `InfoScreen` | `list` — 쌓인 명령(비우기는 `c`) |
| `claude-detail` | 같은 스펙(Tier C 렌더러) | `text` — 마지막 플랜·거부 |

여기에 **명령이 아닌 판 둘**이 붙어 있다 — `claude-perm-mode`·`claude-remote-control`.
팔레트에 없고 **Claude 패널 안 footer 를 눌러야** 열린다(pytmux-2 · 규칙은
[`footerzones`](footerzones)). 정본도 명령이 아니라 클릭으로만 여는 팝업이라 표면은
안 늘었고, 다만 여는 쪽이 **누른 패널 id** 를 실어 보낸다는 점이 다르다.

# 걷은 판

옛 `claude-settings`(토큰 절감 설정) 판은 pytmux-882(토큰 은퇴 B3)에서, 토큰 팝업의 GUI
대역 — 일별(`claude-token-log`)·기간·세션·머신·한도(`usage-panel`)·경고 이력 판과 탭 띠,
모델·컨텍스트 고르개(`model`) — 은 pytmux-884(토큰 은퇴 B5 · 시나리오
`pytmux/claude_token_tracking_retirement_scenario_2026-12-09` §13 Q3·Q4)에서 걷었다. 그 이름들은
이제 `cmdmap.RETIRED` 가 안내로 답한다(화면이 안 열린다).

# UI 무의존

`screens.py`(Textual)를 import 하지 않는다 — 서버 프로세스가 이 모듈을 읽는다.
"""
from __future__ import annotations

from pytmuxlib import i18n

# 화면 id = 명령 이름. 별칭은 여기 한 벌로 모은다(정본 `handle_command` 와 같은 표).
PC_QUEUE = ("prompt-clear-queue", "pc-queue")
# 플랜 전문·거부 사유(pytmux-468 · 449 ⑵). GUI 는 이 판을 `esc v` 로 먼저 갖고 있었고,
# 사람 결정(2026-09-04 ⓐ)으로 **서버가 그 글을 지어** 두 클라가 한 벌을 그린다.
DETAIL = ("claude-detail", "plan-detail")
# 이 둘은 팔레트 명령이 아니다 — **패널 안 footer 를 눌러야** 열린다(pytmux-2).
# 정본도 명령이 아니라 클릭으로만 여는 팝업이라 표면이 안 늘었다.
PERM = ("claude-perm-mode",)
RC = ("claude-remote-control",)

i18n.register({
    "ko": {
        # pytmux-468: 플랜 전문·거부 사유 판.
        "pscreen.spec_detail_title": "플랜 · 거부",
        "pscreen.spec_detail_hint": "↑↓ 스크롤 · Esc 닫기",
        "pscreen.spec_detail_empty": "보여 줄 플랜도 거부도 없다",
        "pscreen.spec_pcq_title": "프롬프트 단위 클리어 큐",
        "pscreen.spec_pcq_hint": "c 비우기 · Esc 닫기",
        "pscreen.spec_pcq_empty": "(큐가 비어 있습니다 — `:prompt-clear-queue <명령>` 으로 쌓습니다)",
        "pscreen.rc_hint": "r 원격 제어 토글(/rc) · Esc 닫기",
        "pscreen.rc_scroll_hint": "↑↓ 스크롤",
    },
    "en": {
        "pscreen.spec_detail_title": "Plan · denied",
        "pscreen.spec_detail_hint": "↑↓ scroll · Esc close",
        "pscreen.spec_detail_empty": "No plan or denial to show",
        "pscreen.spec_pcq_title": "Per-prompt clear queue",
        "pscreen.spec_pcq_hint": "c clear · Esc close",
        "pscreen.spec_pcq_empty": "(the queue is empty — add with `:prompt-clear-queue <command>`)",
        "pscreen.rc_hint": "r toggle remote control (/rc) · Esc close",
        "pscreen.rc_scroll_hint": "↑↓ scroll",
    },
})


def _spec(sid, kind, title, hint, rows=(), text="", note="", keys=None, selected=0,
          carried=None, head="", scroll_hint=""):
    """스펙 한 판 — 칸을 빠뜨리지 않게 한 곳에서 짓는다.

    `rows`·`text` 를 늘 싣는 이유: 클라 파서가 `default` 로 채우긴 하지만, 빠진 칸은
    "안 온 것"과 "빈 것"의 구분을 사람이 못 하게 만든다.

    `head` 는 판 **위** 한 줄이다(`PluginScreen::head` — `mdir` 의 볼륨 줄이 그 자리다).
    ⛔ `note` 와 다른 것이다: 저것은 실패·빈 목록이라 평상시엔 비고, 이것은 평상시에 늘
    있는 자료다(그 구분은 `proto::session` 의 `head`/`note` 주석이 못박아 뒀다).

    `scroll_hint` 는 꼬리줄 중 **스크롤될 때만 붙는 토막**이다(pytmux-478 ⑵).

    # 왜 서버가 이걸 못 정하나

    스크롤이 필요한지는 **뷰포트**가 정하고, 뷰포트를 아는 것은 각 클라뿐이다 — 서버는
    이 판이 누구 화면에서 몇 줄로 그려지는지 모른다. 그래서 서버는 두 토막을 **따로
    싣기만** 하고 붙일지는 클라가 정한다(`set_plugin_grid`·`settle_plugin_scroll` 이
    이미 세운 「자리는 뷰가 재고 뜻은 core 가 든다」와 같은 규약).

    ⚠ **뒤에 붙인다.** 그래야 토막이 나타나고 사라져도 꼬리줄의 나머지가 **자리를 안
    옮긴다** — 가운데에 끼우면 판을 볼 때마다 `Esc 닫기` 가 좌우로 움직인다.

    빈 문자열이면 종전과 같다(칸을 모르는 판은 힌트를 통째로 늘 붙인다 — 점진 채택).

    `tabs` 칸(탭 띠)은 늘 빈 목록이다 — 그 띠를 내던 토큰 팝업 판들은 pytmux-884 에서
    걷었다. 칸은 와이어 모양을 지키려 남긴다(클라 파서가 이 칸을 안다)."""
    return {
        "t": "plugin_screen", "id": sid, "kind": kind,
        "title": title, "hint": hint, "scroll_hint": scroll_hint, "head": head,
        "tabs": [],
        "rows": list(rows), "text": text, "note": note,
        "selected": max(0, int(selected)),
        "keys": dict(keys or {}),
        "i18n": dict(carried or {}),
    }


def _close(sid):
    return {"t": "plugin_screen_close", "id": sid}


def _active_pane(sess):
    win = getattr(sess, "active_window", None) if sess is not None else None
    return getattr(win, "active_pane", None) if win is not None else None


def _as_pane_id(value):
    """와이어로 온 패널 id → `int`(못 고치면 `None` = 활성 패널).

    ⚠ **여기서 안 고치면 조용히 활성 패널이 된다.** 클릭존이 여는 화면은 패널 id 를
    `plugin_open` 의 `args` 로 받는데 그 칸은 **문자열**이고(GUI 는 `pane.to_string()`),
    `Window.pane_by_id` 는 `p.id == pid` 로 비교한다 — `3 == "3"` 은 거짓이라 못 찾고,
    부르는 쪽은 죄다 `... or win.active_pane` 으로 우아하게 내려간다. 그래서 비활성
    Claude 패널의 footer 를 눌러도 **활성 패널**의 모드가 바뀌었다(그 사고를 막으려고
    id 를 실어 보낸 것인데 그 id 가 도착해서 버려졌다). 들어오는 자리에서 한 번 고친다."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _pane(sess, pane_id):
    """`pane_id` 가 가리키는 패널(없거나 못 찾으면 활성 패널).

    클릭존은 **누른 그 패널**을 가리킨다 — 비활성 Claude 패널의 footer 를 눌러도
    활성 패널의 모드를 바꾸면 안 된다(정본 `_open_perm_mode` 도 pane_id 를 받는다)."""
    win = getattr(sess, "active_window", None) if sess is not None else None
    if win is not None and pane_id is not None:
        try:
            p = win.pane_by_id(int(pane_id))
        except (TypeError, ValueError):
            p = None
        if p is not None:
            return p
    return _active_pane(sess)


# ── prompt-clear-queue — 쌓인 명령 목록 ─────────────────────────────────────
def _pc_queue_spec(server, sess, selected=0):
    pane = _active_pane(sess)
    q = list(getattr(pane, "prompt_clear_queue", ()) or ()) if pane else []
    rows = [{"key": str(i), "label": f"{i + 1}. {cmd}", "cols": []}
            for i, cmd in enumerate(q)]
    return _spec("pc-queue", "list",
                 i18n.t("pscreen.spec_pcq_title"),
                 i18n.t("pscreen.spec_pcq_hint"),
                 rows=rows,
                 note="" if rows else i18n.t("pscreen.spec_pcq_empty"),
                 keys={"c": "clear"}, selected=selected)


# ── claude-detail — 플랜 전문·거부 사유(pytmux-468 · 449 ⑵) ────────────────
def _detail_spec(server, sess):
    """`text` 판. 지금 패널의 트랜스크립트에서 **마지막 플랜과 마지막 거부**를 낸다.

    # 왜 서버가 짓나

    2026-07-28 결정은 *"원문을 보내고 클라가 판다"* 였고 근거가 「파서가 둘이면 같은
    대화가 탭마다 달라 보인다」였다. 2026-09-04 사람 결정이 그것을 ⓐ 로 바꿨다 — 이
    판이 쓰는 것은 **항목 전부가 아니라 둘**이라 슬라이스 파서로 족하고, 갈림은
    `tests/test_claude_detail.py` 가 러스트와 **같은 픽스처**로 못박는다.

    ⚠ 파일을 통째로 읽지 않는다 — 이 판이 보는 것은 **마지막** 플랜·거부라 꼬리면 된다
    (`clienttail.read_tail` 이 상한을 아는 그 자리를 쓴다).
    """
    from . import clienttail, detail as _detail
    pane = _active_pane(sess)
    text = ""
    if pane is not None:
        # ⛔ **경로가 진짜 문자열일 때만 읽는다.** 이 함수는 표시용이라 어떤 입력에도
        #    죽으면 안 되고, 실제로 픽스처 생성기가 **MagicMock 서버**로 화면을 전수로
        #    훑는다(`gen_client_cmds.py`) — 그때 `_xc_resolve_path` 는 Mock 을
        #    돌려주고, 그것을 `open()` 에 넘기면 생성기가 통째로 깨진다(실측).
        try:
            path = server._xc_resolve_path(pane)
            text = clienttail.read_tail(path) or "" if isinstance(path, str) else ""
        except Exception:                       # noqa: BLE001
            text = ""                            # best-effort — 표시가 본 흐름을 안 막는다
    lines = _detail.detail_lines(text) if text else []
    body = "\n".join(t for t, _kind in lines)
    return _spec("claude-detail", "text",
                 i18n.t("pscreen.spec_detail_title"),
                 i18n.t("pscreen.spec_detail_hint"),
                 text=body,
                 note="" if body else i18n.t("pscreen.spec_detail_empty"))


# ── claude-perm-mode — footer 를 눌러 여는 권한모드 선택 ────────────────────
def _perm_spec(server, sess, pane_id, selected=0):
    """정본 `PermModeScreen` 과 **같은 목록**을 자료로(pytmux-2).

    목록도 bypass 노출 규칙도 `perm_modes()` 한 벌에서 온다 — 여기서 다시 고르면
    한쪽만 위험 모드를 숨기는 갈림이 생긴다. 라벨은 `pscreen.*` 키라 GUI 가 자기
    로케일로 다시 읽는다."""
    from . import perm_modes
    p = _pane(sess, pane_id)
    current = getattr(p, "_perm_mode", None) if p is not None else None
    bypass_ok = bool(getattr(p, "_bypass_seen", False)) if p is not None else False
    rows = []
    for key, label in perm_modes(current, bypass_ok):
        # ⚠ 줄의 글까지 **재료로** 싣는다(로케일 ⓑ). 목록 줄의 `label` 은 보통 자료라
        #    클라가 번역하지 않는다 — 그래야 `복사` 라는 이름의 파일이 `Copy` 로 안
        #    보인다(`PluginRow::say_cols` 의 그 갈림). 그런데 이 화면의 그 자리는
        #    **말**이다. 그래서 "이건 말이다"를 재료로 알린다.
        text, spec = i18n.phrase(label)
        rows.append({"key": key, "label": text, "i18n": {"label": spec},
                     "cols": [i18n.t("pscreen.perm_now")] if key == current else []})
    title, title_spec = i18n.phrase("pscreen.perm_title", current=current or "?")
    return _spec("claude-perm-mode", "list", title,
                 i18n.t("pscreen.perm_hint"),
                 rows=rows, keys={"enter": "apply"}, selected=selected,
                 carried={"title": title_spec})


def _perm_apply(server, sess, pane_id, target):
    """정본이 하던 것과 **같은 서버 호출** — 목표 모드를 세우면 `_scan_claude` 가
    idle 에서 shift+tab 폐루프로 거기까지 순환 주입한다(우리가 키를 세지 않는다)."""
    target = (target or "").strip()
    if not target:
        return False
    server.set_claude_perm_mode(sess, target, pane_id)
    return True


# ── claude-remote-control — footer 의 'Remote Control active' 를 눌러 여는 판 ──
def _rc_spec(server, sess, pane_id):
    """정본 `_open_remote_control` 의 InfoScreen 과 **같은 글·같은 손**(pytmux-2 잔여).

    footer 의 그 자리는 곧바로 토글이 아니다 — 원격 제어가 무엇이고 어떻게 끄는지 적은
    판을 먼저 열고, `[r]` 로 토글한다. 글은 `ccmsg.rc_*` 한 벌에서 오므로 정본과 글자까지
    같다(여기서 다시 적으면 두 클라의 설명이 갈린다).

    `pane_id` 는 스펙에 안 실린다 — `[r]` 로 돌아오는 프레임에는 패널 칸이 없어
    (`plugin_action` 의 계약이 `id`·`do`·`row`·`input` 넷이다) 여는 쪽이 `state` 에
    적어 둔다. 안 적으면 비활성 Claude 패널의 표시를 눌러 놓고 **활성 패널의 원격
    제어**를 토글한다 — 권한모드 화면이 먼저 밟은 자리 그대로다."""
    return _spec("claude-remote-control", "text",
                 i18n.t("ccmsg.rc_title"), i18n.t("pscreen.rc_hint"),
                 text=i18n.t("ccmsg.rc_body"), keys={"r": "toggle"},
                 scroll_hint=i18n.t("pscreen.rc_scroll_hint"))


# ── 진입점 ────────────────────────────────────────────────────────────────
def open_spec(server, sess, name, args=(), state=None):
    """명령 이름 → 첫 화면. **내 이름이 아니면 `None`**(다른 플러그인·다른 경로로).

    `args` 는 여는 쪽이 실어 보낸 것이다 — 오늘은 **패널 id** 하나뿐이고(footer 를 누른
    그 패널 · 권한모드와 원격 제어 둘이 쓴다), 나머지 화면은 활성 패널로 충분하다. 그 id 는 `state` 에
    적어 둔다: 화면 안에서 Enter 를 눌러 올 때 `plugin_action` 프레임에는 패널 칸이
    없어(계약이 `id`·`do`·`row`·`input` 넷이다), 안 적어 두면 **활성 패널의 모드를
    바꾼다** — 비활성 Claude 패널의 footer 를 눌렀을 때 딱 그 사고가 난다."""
    if name in PC_QUEUE:
        return _pc_queue_spec(server, sess)
    if name in DETAIL:
        return _detail_spec(server, sess)
    if name in PERM:
        pane_id = _as_pane_id(args[0] if args else None)
        if isinstance(state, dict):
            state["claude_perm_pane"] = pane_id
        return _perm_spec(server, sess, pane_id)
    if name in RC:
        pane_id = _as_pane_id(args[0] if args else None)
        if isinstance(state, dict):
            state["claude_rc_pane"] = pane_id
        return _rc_spec(server, sess, pane_id)
    return None


#: 이 모듈이 여는 화면 id 들 — `plugin_screen` 이 "내 화면인가"를 이것으로 가른다.
IDS = ("pc-queue", "claude-perm-mode", "claude-remote-control")


def action(server, sess, req):
    """화면 안에서 누른 것 → 다음 스펙이거나 닫기. 내 화면이 아니면 `None`.

    ⚠ 옛 판(토큰 팝업의 GUI 대역 · pytmux-884 에서 걷었다)의 id 로 늦게 온 동작은 내 화면이
    아니라 `None` 이다 — 부르는 쪽이 「그 화면 없음」 알림으로 답한다(조용히 삼키지 않는다)."""
    sid = req.get("id")
    if sid not in IDS:
        return None
    do = str(req.get("do") or "")
    row = int(req.get("row") or 0)
    picked = req.get("input")
    if do == "close":
        return _close(sid)
    if sid == "pc-queue":
        if do == "clear":
            server.pc_queue_clear(sess)
            return _pc_queue_spec(server, sess, row)
        return None
    if sid == "claude-perm-mode":
        if do == "apply":
            state = req.get("state")
            pane_id = (state or {}).get("claude_perm_pane") \
                if isinstance(state, dict) else None
            _perm_apply(server, sess, pane_id, str(picked or ""))
            # 닫는다 — 모드는 **바로 안 바뀐다**(서버가 idle 을 기다려 shift+tab 을
            # 순환 주입한다). 판을 열어 둔 채 다시 그리면 고른 줄에 아직 '현재' 가
            # 안 붙어 "안 먹었다"로 보인다. 정본도 고르는 즉시 닫는다.
            return _close(sid)
        return None
    if sid == "claude-remote-control":
        if do == "toggle":
            state = req.get("state")
            pane_id = (state or {}).get("claude_rc_pane") \
                if isinstance(state, dict) else None
            server.toggle_claude_remote(sess, pane_id)
            # 정본도 `[r]` 을 누르면 토글하고 **바로 닫는다**(`InfoScreen` 의
            # hide_key → hide_cb → dismiss). 판을 열어 둬 봐야 그 글은 안 바뀐다.
            return _close(sid)
        return None
    return None
