"""한/영 자동 전환 M1 — 정본 클라 접착(pytmux-868).

설계 SSOT 는 트래커 문서(한/영 자동 전환 — 스페이스 시점 교정 시나리오) §8 · §9 · §10 이다. 판정과
상태는 순수 상태 기계 `autoswitch.Tracker` 의 것이고(GUI 와 답지로 묶인다), 여기는 **키를 사건으로
옮기고 나온 것을 보내는** 일만 한다:

- `key` — 평소 모드에서 패널로 갈 키 한 건(`clientio.on_key` 의 패스스루 자리 · 조합 키 번역 뒤).
  켜져 있으면 낱말 버퍼에 먹이고 **여기서 보낸다**(True). 꺼져 있으면 아무것도 안 하고 False —
  호출부가 종전 그대로 보낸다(I5 · 바이트가 같다).
- `paste` — 단말 붙여넣기(`on_paste`). 버퍼를 비운다(§8.3). 단 «IME 확정분 모양»(한글 낱자·음절만
  · 짧다)은 친 글로 본다 — Textual 이 한글 확정분을 Paste 로 주는 단말이 있다고 `on_paste` 주석이
  적었기 때문이다. ⚠ 잠정(시나리오 §13 Q6 · pytmux-863 결정 전 · 실측 없음).
- `reset` — 그 밖의 사건(모달 판 · 포커스 잃음 · 마우스 · 재접속).
- `reply` — 서버 회신 `ime_fix` → 배지 피드백 · 거절이면 되돌리기 창을 닫는다.

★ **놓친 키를 세는 법**: `on_key` 는 맨 위에서 `app._key_seq` 를 하나 올린다. 이 모듈이 본 마지막
키의 번호가 지금 키의 바로 앞이 아니면, 그 사이의 키는 모드·판·바인딩이 먹은 것이다 — 버퍼를
비운다(「의심스러우면 비운다」 · §8.3). 활성 패널이 바뀌었어도 비운다.

무게: textual/rich 를 import 하지 않는다(`ime/__init__.py` 머리말의 제약).
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path

from . import autoswitch as A, oskbd
from .keep import FILENAME

OS_SWITCH_SECONDS = 3.0


@dataclass
class ModeChange:
    id: int
    pane: int
    until: float
    writer: object | None
    socket: object | None
    target: str | None = None
    agent: object | None = None

#: 배지 피드백이 떠 있는 시간(초) — §9.3. `suggest` 는 다음 낱말 경계까지(시간 없음).
FEEDBACK_SECONDS = {"fix": 1.5, "undo": 1.0}
#: 붙여넣기를 «IME 확정분» 으로 볼 최대 글자 수(Q6 잠정).
IME_PASTE_MAX = 8


def tracker(app) -> A.Tracker:
    t = getattr(app, "_ime_tracker", None)
    if t is None:
        config_path = getattr(app, "_config_path", None)
        keep_path = Path(config_path).with_name(FILENAME) if config_path else None
        t = app._ime_tracker = A.Tracker(_resolved(app), keep_path=keep_path)
    return t


def set_mode(app, mode) -> None:
    """서버 status 의 `ime_autoswitch`(또는 명령의 낙관적 반영)를 흡수한다. `app.ime_autoswitch` 는
    **설정 값**(`claude` 포함)이고, 상태 기계에는 활성 패널로 푼 모드가 간다(`_resolved`)."""
    mode = mode if mode in A.SETTINGS else A.MODE_OFF
    app.ime_autoswitch = mode
    tracker(app).configure(mode=_resolved(app))
    if mode == A.MODE_OFF:
        app._ime_feedback = None
    invalidate_os_target(app)


def _is_claude(app, pane) -> bool:
    """이 패널이 Claude 패널인가 — 서버 status 의 `panes_claude[].claude` 가 참값(작성창 인계 ·
    `claude/editkeys` 와 같은 게이트 · GUI `Session::is_claude_pane` 과 같은 값). 모르면 False
    (`claude` 설정에서 «모르면 안 켠다»)."""
    ent = (getattr(app, "pane_claude", None) or {}).get(pane) if pane is not None else None
    return bool(isinstance(ent, dict) and ent.get("claude"))


def _resolved(app) -> str:
    """설정 값을 지금 활성 패널로 푼 모드(pytmux-962 — `claude` 는 Claude 패널에서만 `on`)."""
    return A.resolve_mode(getattr(app, "ime_autoswitch", A.MODE_OFF),
                          _is_claude(app, _active(app)))


def _sync(app, t: A.Tracker) -> None:
    """키마다 설정을 활성 패널로 다시 푼다 — 모드가 바뀌면 `configure` 가 버퍼를 비운다. 풀린 값이
    `off` 면(`claude` 설정의 셸 패널) 피드백도 걷는다(GUI `autoswitch_engaged` 와 같다)."""
    t.configure(mode=_resolved(app))
    if t.mode == A.MODE_OFF:
        app._ime_feedback = None


def _active(app):
    lay = getattr(app, "layout", None)
    return lay.get("active") if isinstance(lay, dict) else None


def _can_fix(app) -> bool:
    """지금 `ime-fix` 를 보낼 수 있나 — 서버가 알고(옛 서버는 모르는 action 을 버려 스페이스가
    사라진다) · 팝업이 없고(팝업 PTY 는 낱말 버퍼 대상이 아니다) · 활성 패널이 있다."""
    lay = getattr(app, "layout", None)
    if not isinstance(lay, dict) or lay.get("popup") or lay.get("active") is None:
        return False
    knows = getattr(app, "server_knows", None)
    return bool(knows and knows(A.ACTION_FIX))


def _gate(app, t: A.Tracker) -> None:
    """놓친 키가 있었거나 활성 패널이 바뀌었으면 버퍼를 비운다."""
    seq = getattr(app, "_key_seq", 0)
    seen = getattr(app, "_ime_seen", None)
    here = (seq, _active(app))
    if seen is None or seen[0] + 1 != seq or seen[1] != here[1]:
        t.reset()
    app._ime_seen = here


def key(app, event, data) -> bool:
    """평소 모드의 패널 패스스루 한 건. True = 여기서 보냈다(호출부는 보내지 않는다)."""
    t = tracker(app)
    _sync(app, t)
    if t.mode == A.MODE_OFF:
        return False                    # I5 — 꺼져 있으면(`claude` 의 셸 패널 포함) 한 바이트도 다르지 않다
    _gate(app, t)
    if getattr(app, "layout", {}).get("popup"):
        t.reset()
        return False
    kind, val = A.classify_key(getattr(event, "key", ""), getattr(event, "character", None), data)
    can = _can_fix(app)
    if kind == "text":
        acts = t.text(val, can_fix=can,
                      can_check_left=can and app.server_knows(A.CAP_CHECK_LEFT),
                      can_check_prompt=(can and app.server_knows(A.CAP_CHECK_PROMPT)
                                        and not _is_claude(app, _active(app))))
    elif kind == "bs":
        acts = t.backspace(val, can_fix=can)
        if t.check_left:
            _end_suggest(app)
    else:
        t.reset()
        _end_suggest(app)
        return False
    run(app, acts)
    return True


def paste(app, text) -> None:
    """단말 붙여넣기 한 건 — 상태만 고친다(보내는 것은 호출부의 종전 `paste` 명령 그대로)."""
    t = tracker(app)
    _sync(app, t)
    if t.mode == A.MODE_OFF:
        return
    _gate_paste(app, t)
    if text and len(text) <= IME_PASTE_MAX and all(
            A.is_syllable(c) or A.is_jamo(c) for c in text):
        t.text(text)                    # 스페이스·제어 문자가 없어 `send` 한 줄뿐 — 버린다
    else:
        t.reset()
        _end_suggest(app)


def _gate_paste(app, t) -> None:
    """붙여넣기는 `on_key` 를 안 지나므로 번호를 안 올린다 — 패널만 본다."""
    seq = getattr(app, "_key_seq", 0)
    seen = getattr(app, "_ime_seen", None)
    if seen is None or seen[0] != seq or seen[1] != _active(app):
        t.reset()
    app._ime_seen = (seq, _active(app))


def reset(app) -> None:
    """그 밖의 사건 — 버퍼와 되돌리기 창을 비운다."""
    t = getattr(app, "_ime_tracker", None)
    if t is not None:
        t.reset()
    app._ime_seen = None
    cancel_os_mode(app)


def reply(app, msg) -> None:
    """서버 회신 `{"t":"ime_fix","ok","why","pane",["id"]}`."""
    t = getattr(app, "_ime_tracker", None)
    if t is None:
        return
    request_id = msg.get("id")
    acts = t.result(request_id, bool(msg.get("ok")))
    change = getattr(app, "_ime_mode_change", None)
    if change is not None and request_id == change.id and change.target is None:
        target = next((a["to_mode"] for a in acts if a.get("what") == "fix"), None)
        if target in ("ko", "en") and msg.get("pane", change.pane) == change.pane \
                and _mode_change_valid(app, change):
            change.target = target
        else:
            cancel_os_mode(app)
    run(app, acts)


def run(app, acts) -> None:
    """상태 기계가 낸 일을 한다. `send` 는 평소 입력, `fix` 는 서버 명령, `note` 는 배지."""
    pane = _active(app)
    for a in acts:
        do = a["do"]
        if do == "send":
            if a["text"]:
                app.send_input(a["text"].encode("utf-8"))
            if any(A.is_boundary(c) for c in a["text"]):
                _end_suggest(app)           # 낱말 경계 — 앞 낱말의 제안 표시는 끝났다
        elif do == "fix":
            kw = {"pane": pane, "expect": a["expect"], "replace": a["replace"],
                  "then": a["then"], "wait_ms": A.FIX_WAIT_MS, "id": a["id"]}
            if a.get("check_left"):
                kw["check_left"] = True
            if a.get("check_prompt"):
                kw["check_prompt"] = True
            if a["fallback"] is not None:
                kw["fallback"] = a["fallback"]
            _end_suggest(app)
            if getattr(app, "ime_autoswitch_mode", "off") == "on":
                cancel_os_mode(app)
                app._ime_mode_change = ModeChange(
                    a["id"], pane, time.monotonic() + OS_SWITCH_SECONDS,
                    getattr(app, "writer", None), getattr(app, "_ime_sock", None),
                )
            app.send_cmd(A.ACTION_FIX, **kw)
        elif do == "note":
            show_feedback(app, a["what"], a["to_mode"])


def set_os_mode(app, value):
    app.ime_autoswitch_mode = "on" if value == "on" else "off"
    if app.ime_autoswitch_mode == "off":
        cancel_os_mode(app)
        app._ime_mode_failure = None
        if (getattr(app, "_ime_feedback", None) or (None, None))[1] == "os_failure":
            app._ime_feedback = None


def disconnect_agent(app):
    sock = getattr(app, "_ime_sock", None)
    if sock is not None:
        sock.close()
    app._ime_sock = None
    app._ime_agent_wire = None


def cancel_os_mode(app):
    change = getattr(app, "_ime_mode_change", None)
    if change is not None and change.agent is not None:
        peer = getattr(app, "_ime_agent_wire", None)
        if peer is change.agent and peer.outgoing:
            # Closing discards a partial command before its terminating newline.
            disconnect_agent(app)
        elif peer is change.agent:
            peer.waiting = None
            peer.result = None
    app._ime_mode_change = None


def invalidate_os_target(app):
    change = getattr(app, "_ime_mode_change", None)
    if change is not None and not _same_input_target(app, change):
        cancel_os_mode(app)


def _mode_change_valid(app, change):
    return _same_input_target(app, change) and time.monotonic() < change.until


def _same_input_target(app, change):
    return (getattr(app, "ime_autoswitch_mode", "off") == "on"
            and _resolved(app) == A.MODE_ON and _active(app) == change.pane
            and getattr(app, "writer", None) is change.writer
            and not (getattr(app, "layout", None) or {}).get("popup"))


def _finish_mode_change(app, change, result):
    cancel_os_mode(app)
    if result == "ok":
        app._ime_mode_failure = None
    elif getattr(app, "_ime_mode_failure", None) != change.target:
        from pytmuxlib.i18n import t

        app._ime_mode_failure = change.target
        show_feedback(app, "os_failure", change.target)
        notice = getattr(app, "display_message", None)
        if notice:
            notice(t("ime.autoswitch.os_unavailable"))


def tick_os_mode(app, *, remote):
    change = getattr(app, "_ime_mode_change", None)
    if change is None:
        return
    now = time.monotonic()
    if not _same_input_target(app, change):
        cancel_os_mode(app)
        return
    if now >= change.until:
        if change.agent is not None:
            _finish_mode_change(app, change, "unavailable")
        else:
            cancel_os_mode(app)
        return
    if change.target is None:
        return

    if remote:
        peer = getattr(app, "_ime_agent_wire", None)
        if (change.socket is not getattr(app, "_ime_sock", None) or peer is None
                or (change.agent is not None and peer is not change.agent)):
            _finish_mode_change(app, change, "unavailable")
        elif change.agent is not None:
            if peer.result is not None:
                _finish_mode_change(app, change, peer.result)
        elif peer.negotiated:
            peer.request(change.target)
            change.agent = peer
        elif peer.hello_until is not None and now >= peer.hello_until:
            _finish_mode_change(app, change, "unavailable")
        else:
            peer.negotiate(now)
        return

    try:
        composing = oskbd.composition_active()
        if composing is True:
            return
        result = oskbd.select_mode(change.target) if composing is False else "unavailable"
    except Exception:
        result = "unavailable"
    _finish_mode_change(app, change, result)


def show_feedback(app, what, to_mode) -> None:
    label = ("한!" if to_mode == "ko" else "EN!") if what == "os_failure" else A.feedback_label(what, to_mode)
    if label is None:
        return
    secs = 1.5 if what == "os_failure" else FEEDBACK_SECONDS.get(what)
    until = (time.monotonic() + secs) if secs else None
    app._ime_feedback = (label, what, until)
    comp = getattr(app, "_composite", None)
    if comp:
        comp()
    if secs:
        timer = getattr(app, "set_timer", None)
        if timer:
            timer(secs + 0.05, lambda: _expire(app))


def _expire(app) -> None:
    fb = getattr(app, "_ime_feedback", None)
    if fb is not None and fb[2] is not None and fb[2] <= time.monotonic():
        app._ime_feedback = None
        comp = getattr(app, "_composite", None)
        if comp:
            comp()


def _end_suggest(app) -> None:
    """`suggest` 피드백은 다음 낱말 경계까지 산다(§9.3)."""
    fb = getattr(app, "_ime_feedback", None)
    if fb is not None and fb[1] == "suggest":
        app._ime_feedback = None
        comp = getattr(app, "_composite", None)
        if comp:
            comp()


def current_feedback(app):
    """지금 배지 자리에 띄울 피드백 낱말 — 없거나 지났으면 None."""
    fb = getattr(app, "_ime_feedback", None)
    if fb is None:
        return None
    if fb[2] is not None and fb[2] <= time.monotonic():
        app._ime_feedback = None
        return None
    return fb[0]
