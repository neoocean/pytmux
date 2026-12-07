"""알릴 일을 클라에게 넘긴다(pytmux-788) — `t:"alert"` 프레임, cap `alert`.

재료는 패널이 모아 둔 것이다(`Pane.take_alerts` — 실행된 BEL · OSC 9 · OSC 777 notify).
여기는 **세션의 전 패널에서 걷어** 광고한 클라에게 보내기만 한다(serverio flush 가 부른다).

- **벨은 보고 있는 창의 것만** 보낸다. 뒷탭의 벨은 이미 status 의 ``windows[].bell`` 칸이
  나르고(`monitor-bell` 을 따른다), 클라가 그 가장자리로 알린다 — 둘 다 보내면 같은 벨이
  두 번 뜬다. 보고 있는 탭의 벨은 그 칸이 안 켜지는(사용자가 이미 보고 있다는 뜻) 자리라
  창 자체가 뒤에 있을 때 알릴 길이 이것뿐이다. 그래도 그 탭의 `monitor-bell off` 는 따른다.
- **OSC 알림은 탭과 무관하게** 보낸다 — 앱이 명시적으로 요청한 것이다.
- 아무도 광고하지 않았어도 **걷는다**. 쌓아 두면 탭을 바꾸는 순간 옛 알림이 쏟아진다.
- 창이 앞에 있으면 띄우지 않는 것·설정으로 끄는 것은 **클라 몫**이다(서버는 창을 모른다).
"""
from __future__ import annotations

CAP = "alert"


def _session_panes(sess):
    """``(tab, pane)`` — 세션의 전 탭 + 라이브 팝업(탭 없음)."""
    for tab in list(getattr(sess, "tabs", ())):
        win = getattr(tab, "window", None)
        if win is None:
            continue
        for p in win.panes():
            yield tab, p
    pu = getattr(sess, "popup", None)
    if pu and pu.get("pane") is not None:
        yield None, pu["pane"]


def collect(sess) -> list:
    """세션에서 걷은 알림 — 와이어 모양 dict 목록(``t`` 포함)."""
    active = getattr(sess, "active_window", None)
    out = []
    for tab, pane in _session_panes(sess):
        take = getattr(pane, "take_alerts", None)
        if take is None:
            continue
        for kind, title, body in take():
            if kind == "bell":
                if tab is not None and (tab.window is not active
                                        or not getattr(tab, "monitor_bell", True)):
                    continue
            out.append({"t": "alert", "pane": pane.id, "kind": kind,
                        "wid": getattr(tab, "wid", None) if tab is not None else None,
                        "tab": tab.name if tab is not None else "",
                        "title": title, "body": body})
    return out


def append_frames(frames_by_client, clients, sess, frame_msg) -> None:
    """걷은 알림을 cap ``alert`` 를 광고한 클라에게 싣는다. 원격 보기 클라도 받는다 —
    알림은 그 사람의 기계에 뜨는 것이 맞다(클립보드와 같은 판단)."""
    items = collect(sess)
    if not items:
        return
    wanted = [c for c in clients if CAP in getattr(c, "caps", ())]
    for msg in items:
        frame = frame_msg(msg)
        for c in wanted:
            frames_by_client[c].append(frame)
