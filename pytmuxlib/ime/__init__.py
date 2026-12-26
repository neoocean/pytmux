"""ime-indicator 플러그인 — 활성 패널의 커서 줄 오른쪽 끝에 현재 IME(한/영) 상태 배지(코드네임 ime-indicator).

기능 전체가 이 디렉토리 안에 있다. 디렉토리를 통째로 지우면 `ime-indicator` 명령은
검색·자동완성·디스패치 어디에도 잡히지 않고 배지도 사라진다 — 코어는 패널로 보낼 확정
입력 관찰을 `plugins.client_key` 훅으로, 배지 그리기를 `client_render` 훅으로만 닿고,
상태(app.ime_show/ime_state)는 init_client 가 설치하며 코어는 직접 읽지 않는다
(오직 이 플러그인의 훅이 getattr 로 읽음).

상태 원천 2계층(§10-B 2026-06-11, docs/internal/IME_INSTANT_STATE_SCENARIO.md):
① **OS 실측(macOS·Windows)** — 가능하면 이것이 권위값(_ime_os). 한/영 키로 모드만
   바꿔도 **입력 없이 즉시** 배지가 따라온다.
   - **Windows**: 포그라운드 창의 IME 변환모드를 `WM_IME_CONTROL` 로 인프로세스
     질의(IME_CMODE_NATIVE=한글), 0.05초 폴링(첫 client_tick 에서 지연 설치).
   - **macOS**: HIToolbox TIS 는 장수명 프로세스에서 freeze 되므로(asyncio 만 돌고
     CFRunLoop 미가동 → 변경 알림 미수신, 2026-06-17 확정) 인프로세스 폴링이 안 된다.
     대신 첫 client_tick 에서 **감시 헬퍼 자식 프로세스**(`oskbd.spawn_watcher`)를
     띄워, 그 헬퍼가 진짜 CFRunLoop 으로 입력소스 변경 알림을 받아 흘리는 줄을
     0.05초마다 비차단 드레인한다(client_unload 에서 거둠). 상세는 oskbd.py docstring.
② **에이전트 소켓(§9.1 전송로 ②, plain ssh 원격 정확도 상향)** — ssh 원격에서 클라가
   도는 원격 박스의 키보드는 사용자 로컬 한/영과 무관하다. 사용자 **로컬 머신**에서
   `imeagent.py` 를 띄워 로컬 한/영을 unix 소켓으로 게시하고 `ssh -R` 로 역포워드하면,
   원격 클라가 `PYTMUX_IME_SOCK`(=역포워드 끝점)에 붙어(_ime_sock) 그 상태를 권위값으로
   따라간다. 끊기면 ③ 휴리스틱으로 우아하게 폴백하고 client_tick 이 재연결을 시도한다.
③ **확정 입력 휴리스틱(보편 폴백, Layer A)** — 조합(preedit) 문자열은 앱이 아니라 OS 가
   하드웨어 커서 위치에 오버레이한다(docs/internal/IME_PREEDIT_CURSOR_SCENARIO.md). 앱에는
   확정된 글자만 도착하므로, OS 질의도 에이전트 소켓도 없는 환경(리눅스·질의 실패·
   에이전트 미가동)에선 확정 입력 문자의 스크립트로 추정한다: 한글이면 '한', ASCII
   글자면 'EN', 숫자·기호·공백·제어키 등 모드 중립 입력은 직전 상태 유지. 이 경로엔
   한글 모드에서 영문만 치면 'EN' 으로 보이는 휴리스틱 한계가 그대로 남는다.

무게: 이 __init__ 은 textual/rich 를 모듈 최상단에서 import 하지 않는다(서버 프로세스도
`features.import_all()` 로 같은 코드를 읽는다). 렌더 헬퍼/Style/테마는 client_render 에서 실제로
그릴 때 지연 import 한다. `has_hangul` 도 **지연 import** 다 — 사는 곳(`clientutil`)이 rich 를
끌어오므로, 최상단에서 읽으면 rich 없는 서버 인터프리터(배포 덩어리)에서 기동이 넘어진다."""
from __future__ import annotations

import os

from pytmuxlib import i18n

from . import oskbd

# IME 명령 설명과 한/영 자동 전환(pytmux-868) 알림. i18n 은 순수 모듈이라 서버가 읽어도 무겁지 않다.
i18n.register({
    "ko": {"cmd.ime-autoswitch": "한/영 자동 전환 — 스페이스 또는 . , ? ! 입력 시 잘못된 자판으로 친 낱말을 고친다 "
                                 "[on|suggest|claude|off] (claude = Claude Code 패널에서만 켜기 · 인자 없으면 켜기/끄기 토글, 기본 on)",
           "cmd.ime-autoswitch-mode": "낱말 교정 뒤 OS 입력 모드 전환 [on|off] (기본 on)",
           "cmd.ime-indicator": "활성 패널의 커서 줄 오른쪽 끝에 IME(한/영) 상태 배지 표시 토글",
           "ime.autoswitch.os_unavailable": "OS 입력 모드를 전환할 수 없습니다",
           "ime.autoswitch.now": "한/영 자동 전환: {mode}",
           # pytmux-962 — `claude` 는 패널마다 갈리므로 어디서 켜지는지 함께 말한다.
           "ime.autoswitch.now_claude": "한/영 자동 전환: claude (Claude Code 패널에서만 켜짐)"},
    "en": {"cmd.ime-autoswitch": "IME auto-switch — correct words typed with the wrong keyboard layout when you type a space or . , ? ! "
                                 "[on|suggest|claude|off] (claude = Claude Code panes only · toggle with no argument, default on)",
           "cmd.ime-autoswitch-mode": "Switch the OS input mode after a word correction [on|off] (default on)",
           "cmd.ime-indicator": "Toggle the IME status badge at the right end of the cursor row in the active pane",
           "ime.autoswitch.os_unavailable": "Could not switch the OS input mode",
           "ime.autoswitch.now": "IME auto-switch: {mode}",
           "ime.autoswitch.now_claude": "IME auto-switch: claude (on in Claude Code panes only)"},
})


def _is_ssh_remote() -> bool:
    """클라이언트(Textual 앱)가 plain ssh 원격 세션에서 도는지(SSH_CONNECTION/SSH_TTY,
    clientwidgets._is_remote 와 동일 신호). 이 경우 로컬 OS IME 질의(oskbd)는 클라가 도는
    **원격 박스**의 키보드를 보게 돼, 사용자가 실제 타이핑하는 **로컬 머신**의 한/영과
    무관하다(원격 macOS 면 TIS 가 있어 EN 등으로 굳음). 그래서 OS 실측을 끄고 확정 입력
    휴리스틱으로 폴백한다(§9.1). pytmux 네이티브 remote-attach(클라=로컬)는 클라 env 에
    SSH_CONNECTION 이 없어 영향받지 않는다(로컬 OS 실측 그대로)."""
    return bool(os.environ.get("SSH_CONNECTION") or os.environ.get("SSH_TTY"))


# 명령·무인자·선택지·메뉴 줄은 정적 표 `pytmuxlib/tooltable.py` 에 있다(pytmux-807 S08).


# ---- 정본 클라 측(pytmux-811 S12) — `clientfeatures.init_state` 가 부른다 ----
def init_client(app):
    """app 인스턴스에 배지 상태를 설치한다(코어는 이 attr 들을 직접 읽지 않는다 —
    오직 이 플러그인의 client_render/client_key/client_tick 훅이 getattr 로
    읽는다). 기본 ON. §10-B: OS 입력소스 질의(macOS TIS)가 가능하면 그 실측이
    초기·이후 상태의 권위값(_ime_os=True, 폴링 타이머는 첫 client_tick 에서
    지연 설치 — 이 시점엔 앱이 아직 안 돌아 set_interval 불가). 불가하면 'EN'
    에서 시작해 확정 입력 휴리스틱으로 추정한다."""
    app.ime_show = True
    # 한/영 자동 전환(pytmux-868) — 서버 status 의 `ime_autoswitch` 가 권위값이다(서버 기본 on ·
    # 첫 status 전까지는 아무것도 안 고치는 off 로 기다린다).
    app.ime_autoswitch = "off"
    app.ime_autoswitch_mode = "off"
    app._ime_feedback = None
    # §9.1: plain ssh 원격이면 로컬 OS 질의는 원격 박스 키보드를 봐 틀리다. 전송로
    # ②(ssh -R 역포워드 unix 소켓, imeagent.py)가 깔려 있으면(PYTMUX_IME_SOCK) 그
    # 소켓으로 **로컬 머신**의 한/영을 받아 권위값으로 쓰고, 없으면 확정 입력
    # 휴리스틱으로 폴백한다(Layer A). 네이티브 remote-attach(클라=로컬)는 ssh 신호가
    # 없어 종전대로 로컬 OS 실측을 쓴다.
    remote = _is_ssh_remote()
    # 에이전트 소켓(연결 실패/미가동이면 None → 휴리스틱). 경로는 client_tick 이
    # 늦게 뜬 에이전트를 위해 보관해 두고 재연결한다.
    app._ime_agent_path = (os.environ.get("PYTMUX_IME_SOCK") or None) \
        if remote else None
    app._ime_sock = (oskbd.connect_agent(app._ime_agent_path)
                     if app._ime_agent_path else None)
    app._ime_agent_wire = None
    # 소켓이 권위면 OS 질의 경로는 끈다(소켓 끊기면 client_key 휴리스틱이 재개).
    sid = (None if (remote or app._ime_sock is not None)
           else oskbd.current_source_id())
    app._ime_os = sid is not None
    app._ime_os_timer = None
    # macOS 입력소스 변경 감시 헬퍼 자식 프로세스(첫 client_tick 에서 지연 기동)와
    # 그 stdout 누적 버퍼. macOS 는 장수명 프로세스에서 TIS 가 freeze 되므로
    # 인프로세스 폴링 대신 이 헬퍼가 흘리는 줄을 읽는다(oskbd 모듈 docstring).
    # Windows·폴백 경로에선 헬퍼가 없어(None) 종전 인프로세스 질의를 쓴다.
    app._ime_watch = None
    app._ime_buf = b""
    app.ime_state = ("한" if oskbd.is_korean(sid) else "EN") \
        if app._ime_os else "EN"
    # 배지가 첫 행에 차지한 칸 범위 (x0, x_end, y=0) 또는 None(미표시). 활성 패널
    # 테두리 강조 검사가 [x](_tab_close_zone)처럼 이 구간을 예외로 둔다 — 배지는
    # 의도된 상단 테두리 오버레이라 그 칸이 파랑이 아닌 게 정상이다.
    app._ime_zone = None


NAME = "ime-indicator"


# ---- 클라이언트 측 ----
# ---- 서버 측: 배지를 보일까 말까(옵션 · pytmux-35) ----
#
# 종전에는 이 값이 **정본 클라의 인스턴스 속성**뿐이었다. 네이티브 클라의 배지는
# 서버가 그리는데(`plugin_cells`) 서버엔 그 값이 없어, 그쪽에서는 끌 방법이 아예
# 없었다 — 명령은 팔레트에 보이는데 눌러도 아무 일이 없는 줄이었다. 사유와 설계는
# `cmdmap.py` 머리말.
def server_opts_init(server, opts):
    po = opts.get("plugin_opts")
    po = po if isinstance(po, dict) else {}
    server.ime_show = bool(po.get("ime_show", True))    # 기본 ON(종전 동작)
    # 한/영 자동 전환(pytmux-868 · 시나리오 §9.2) — 저장된 값이 없으면 `on`(pytmux-873 · 사용자 결정
    # 2026-12-22 — macOS 실기 매트릭스에서 오교정 없음 · 되돌린 낱말은 예외로 배운다). 모르는 값은 `off` 다(입력을
    # 고쳐 쓰는 기능은 「모르면 안 켠다」).
    from .cmdmap import AUTOSWITCH_MODES
    mode = po.get("ime_autoswitch", "on")
    server.ime_autoswitch = mode if mode in AUTOSWITCH_MODES else "off"
    # 교정 뒤 OS 입력 모드 전환 — 저장된 값이 없으면 `on`(pytmux-1110 · 사용자 결정 2026-12-26).
    # 저장된 `off` 는 그대로 따른다(위 `ime_autoswitch` 와 같은 규칙).
    server.ime_autoswitch_mode = "off" if po.get("ime_autoswitch_mode") == "off" else "on"


def server_opts_serialize(server):
    return {"ime_show": bool(getattr(server, "ime_show", True)),
            "ime_autoswitch": getattr(server, "ime_autoswitch", "on"),
            "ime_autoswitch_mode": getattr(server, "ime_autoswitch_mode", "on")}


def server_status(server, sess, win, msg, full):
    """토글로만 바뀌는 정적 옵션이라 **full 일 때만** 싣는다(C4 규약 — 주기 status
    에서 빠져도 클라가 직전 값을 유지한다)."""
    if full:
        msg["ime_show"] = bool(getattr(server, "ime_show", True))
        msg["ime_autoswitch"] = getattr(server, "ime_autoswitch", "on")
        msg["ime_autoswitch_mode"] = getattr(server, "ime_autoswitch_mode", "on")


def next_autoswitch(cur, value):
    """`set_ime_autoswitch` 의 값 규칙 한 줄 — `None` 이면 토글(`off` ↔ `on` · `suggest` 와
    `claude` 는 `off` 로), 모르는 값이면 지금 값 그대로. 정본 클라의 낙관적 반영도 이 함수를
    쓴다(규칙이 두 벌이면 갈린다). GUI 는 낙관적 반영 없이 서버 broadcast 를 기다린다."""
    from .cmdmap import AUTOSWITCH_MODES
    if value is None:
        return "on" if cur == "off" else "off"
    return value if value in AUTOSWITCH_MODES else cur


def server_command(server, client, sess, action, msg):
    if action == "set_ime_indicator":
        value = msg.get("value")
        server.ime_show = (not getattr(server, "ime_show", True)) \
            if value is None else bool(value)
        try:
            server._save_opts()
        except Exception:
            pass        # 영속 실패로 토글 자체가 죽지 않게(값은 이미 섰다)
        return "broadcast"          # 붙어 있는 모든 클라가 같은 상태를 본다
    if action == "set_ime_autoswitch_mode":
        server.ime_autoswitch_mode = "on" if msg.get("value") is True else "off"
        try:
            server._save_opts()
        except Exception:
            pass
        return "broadcast"
    if action == "set_ime_autoswitch":
        server.ime_autoswitch = next_autoswitch(getattr(server, "ime_autoswitch", "off"),
                                                msg.get("value"))
        try:
            server._save_opts()
        except Exception:
            pass
        return "broadcast"
    return None


def plugin_command_action(name, args):
    """`ime-indicator` → `(set_ime_indicator, {value})` (pytmux-35). 옮기기만 한다."""
    from .cmdmap import to_action
    return to_action(name, args)


def client_status(app, msg):
    """서버가 정한 표시 여부를 흡수한다. 키가 안 왔으면(구버전 서버·델타 프레임)
    직전 값을 유지한다 — 없는 것을 '꺼짐'으로 읽으면 배지가 깜빡인다."""
    if "ime_show" in msg:
        app.ime_show = bool(msg["ime_show"])
    if "ime_autoswitch" in msg:
        from . import autoswitch_client
        autoswitch_client.set_mode(app, msg["ime_autoswitch"])
    if "ime_autoswitch_mode" in msg:
        from . import autoswitch_client
        autoswitch_client.set_os_mode(app, msg["ime_autoswitch_mode"])


def handle_command(app, c, args):
    # ★ 이름→액션은 `cmdmap` 한 벌이 정한다(pytmux-35) — 서버도 같은 표를 쓴다.
    from .cmdmap import to_action
    got = to_action(c, args)
    if got is None:
        return False
    action, kw = got
    if action == "set_ime_autoswitch_mode":
        app.send_cmd(action, **kw)
        return True
    if action == "set_ime_autoswitch":
        from . import autoswitch_client
        autoswitch_client.set_mode(app, next_autoswitch(
            getattr(app, "ime_autoswitch", "off"), kw.get("value")))
        app.send_cmd(action, **kw)
        fn = getattr(app, "display_message", None)
        if fn:
            from pytmuxlib.i18n import t
            fn(t("ime.autoswitch.now_claude") if app.ime_autoswitch == "claude"
               else t("ime.autoswitch.now", mode=app.ime_autoswitch))
        return True
    # 낙관적 즉시 반영(서버 broadcast 가 권위값으로 확정) — 정본 설정 팝업의
    # `saver_action` 과 같은 손버릇이다.
    app.ime_show = (not getattr(app, "ime_show", True)) \
        if kw.get("value") is None else bool(kw["value"])
    app.send_cmd(action, **kw)
    app._composite()
    fn = getattr(app, "display_message", None)
    if fn:
        fn("IME 인디케이터 " + ("ON" if app.ime_show else "OFF"))
    return True


# ---- 클라이언트 런타임 훅 ----
def client_tick(app):
    """코어 1초 틱: OS 입력소스 질의가 가능한 클라(macOS 로컬)면 첫 틱에서
    0.05초 전용 폴링 타이머를 지연 설치하고(init_client 시점엔 앱이 아직 안
    돌아 set_interval 불가), 틱 자체에서도 한 번 폴링한다(타이머 설치 실패
    환경에서도 1초 해상도는 보장). 50ms 폴링이라 한/영 전환이 체감 즉시(<50ms)
    배지에 반영되며, TIS 질의는 ~1µs/회(초당 ~27µs)라 비용은 사실상 무시 가능.
    상태 무변화 시 _poll 은 질의 1회만 하고 재합성하지 않는다. 재합성은 _poll 이
    상태 변화 시 직접 하므로 코어 일괄 재합성은 항상 불필요(False)."""
    # §9.1: 늦게 뜬 에이전트(ssh -R 소켓) 재연결 — 원격 클라가 PYTMUX_IME_SOCK 를
    # 가졌고 아직/다시 안 붙었으면 1초 틱마다 한 번 시도(연결되면 아래 타이머가
    # 50ms 드레인을 맡는다). 소켓이 살아나면 _ime_os 휴리스틱 경로는 꺼진 채 둔다.
    if (getattr(app, "_ime_agent_path", None)
            and getattr(app, "_ime_sock", None) is None):
        app._ime_sock = oskbd.connect_agent(app._ime_agent_path)
        if app._ime_sock is not None:
            app._ime_agent_wire = None
    if not (getattr(app, "_ime_os", False)
            or getattr(app, "_ime_sock", None) is not None
            or getattr(app, "ime_autoswitch_mode", "off") == "on"):
        return False
    if getattr(app, "_ime_os_timer", None) is None:
        # macOS: 변경 감시 헬퍼 1회 기동(비 macOS·실패·소켓 모드면 None → 소켓
        # 드레인/인프로세스 폴링). 소켓 모드에선 OS 헬퍼가 불필요하다.
        if getattr(app, "_ime_os", False):
            app._ime_watch = oskbd.spawn_watcher()
        si = getattr(app, "set_interval", None)
        app._ime_os_timer = (si(0.05, lambda: _poll(app))
                             if si else False)
    _poll(app)
    return False


def _apply_sid(app, sid):
    """소스 ID 로 한/영 배지 상태를 갱신한다(변경 시에만 재합성)."""
    new = "한" if oskbd.is_korean(sid) else "EN"
    if new != getattr(app, "ime_state", "EN"):
        app.ime_state = new
        if getattr(app, "ime_show", False):
            app._composite()


def _poll(app):
    """입력소스 상태를 갱신한다. ① §9.1 에이전트 소켓(ssh -R)이 붙어 있으면 그
    소켓에서 최신 줄을 드레인한다(끊기면 소켓을 비워 client_key 휴리스틱·재연결
    재개). ② macOS 감시 헬퍼(_ime_watch) 가동 시 헬퍼 stdout 드레인. ③ 그 외
    (Windows·폴백)는 인프로세스 TIS/IMM 1회 질의. 새 정보 없음/일시 실패는 직전
    상태 유지(깜빡임 방지)."""
    import time
    from . import autoswitch_client

    # ① ssh -R 에이전트 소켓이 권위(로컬 머신 한/영) — OS 질의보다 우선.
    sock = getattr(app, "_ime_sock", None)
    if sock is not None:
        from .agentwire import ClientPeer

        peer = getattr(app, "_ime_agent_wire", None)
        if peer is None:
            peer = app._ime_agent_wire = ClientPeer()
        try:
            sid = peer.read(sock, time.monotonic())
            if getattr(app, "ime_autoswitch_mode", "off") == "on":
                peer.negotiate(time.monotonic())
            autoswitch_client.tick_os_mode(app, remote=True)
            if getattr(app, "_ime_sock", None) is sock:
                peer.flush(sock)
            if sid is not None:
                _apply_sid(app, sid)
        except (EOFError, OSError, ValueError):
            autoswitch_client.disconnect_agent(app)
            autoswitch_client.tick_os_mode(app, remote=True)
        return
    autoswitch_client.tick_os_mode(
        app, remote=bool(getattr(app, "_ime_agent_path", None)) or _is_ssh_remote(),
    )
    if not getattr(app, "_ime_os", False):
        return
    watch = getattr(app, "_ime_watch", None)
    if watch is not None:
        if watch.poll() is not None:       # 헬퍼 종료 → 직전 상태 유지
            return
        sid, app._ime_buf = oskbd.read_latest(
            watch, getattr(app, "_ime_buf", b""))
        if sid is None:                    # 새 변경 줄 없음
            return
    else:
        sid = oskbd.current_source_id()
        if sid is None:
            return
    _apply_sid(app, sid)


def client_unload(app):
    """클라이언트 종료 시 감시 헬퍼 자식 프로세스와 §9.1 에이전트 소켓을 정리한다
    (init_client 의 짝). 헬퍼는 stdin EOF 로도 자가 종료하지만 정상 종료 경로에선
    즉시 거둔다."""
    sock = getattr(app, "_ime_sock", None)
    if sock is not None:
        app._ime_sock = None
        try:
            sock.close()
        except Exception:
            pass
    watch = getattr(app, "_ime_watch", None)
    if watch is None:
        return
    app._ime_watch = None
    try:
        watch.terminate()
    except Exception:
        pass


def client_key(app, event):
    """normal 모드에서 패널로 보낼 확정 키 입력 1건을 관찰해 한/영 상태를 추정한다
    (**폴백 경로** — OS 실측(_ime_os)이 가능하면 그쪽이 권위값이라 여기선 아무
    것도 안 한다: 한글 모드에서 영문을 치는 순간 'EN' 으로 오판하던 휴리스틱
    한계가 실측에 역류하지 않게). 한글이면 '한', ASCII 글자(a-z/A-Z)면 'EN';
    숫자·기호·공백·제어키(문자 없음/비인쇄)는 한·영 공통이라 **모드 중립**으로
    두어 직전 상태를 유지한다(예: 한글 모드에서 숫자만 쳐도 '한' 이 깜빡여
    'EN' 으로 바뀌지 않는다). 상태가 바뀌고 배지가 켜져 있으면 재합성한다.

    OS 실측(_ime_os)이나 §9.1 에이전트 소켓(_ime_sock)이 권위를 쥐고 있으면 여긴
    아무것도 안 한다(휴리스틱 한계가 실측/로컬-한영에 역류하지 않게). 소켓이
    끊기면 _ime_sock 이 None 으로 비워져 휴리스틱이 자동 재개된다."""
    if getattr(app, "_ime_os", False) or getattr(app, "_ime_sock", None) is not None:
        return
    ch = getattr(event, "character", None)
    if not ch or not ch.isprintable():
        return
    from pytmuxlib.clientutil import has_hangul      # 지연 — clientutil 은 rich 를 끌어온다
    if has_hangul(ch):
        new = "한"
    elif ch.isascii() and any(c.isalpha() for c in ch):
        new = "EN"
    else:
        return                       # 모드 중립 — 상태 유지
    if new != getattr(app, "ime_state", "EN"):
        app.ime_state = new
        if getattr(app, "ime_show", False):
            app._composite()


def client_render(app, cells, W, H):
    """배지가 켜져 있으면 **커서가 있는 줄에서 활성 패널의 오른쪽 끝**에
    `[한]`/`[EN]` 을 그린다(2026-06-11 커서 줄로 변경 → 2026-06-16 활성 패널
    우측 끝으로 변경: 좌우 분할에서 활성 패널이 화면 왼쪽 절반인데 배지가 화면
    오른쪽(비활성 패널 위)에 떠 헷갈리던 문제 해결). 커서 좌표는 코어 _composite
    가 이 훅 **앞**에서 채우는 `_active_cursor_xy`(IME preedit 하드웨어 커서 동기화와
    같은 원천)를, 활성 패널 우측 경계는 `_active_pane_right`(같은 _composite 가
    채움)를 읽는다. 둘 다 없으면(활성 패널 미상) 종전처럼 커서 행 없으면 y=0,
    경계 없으면 화면 폭 W 로 폴백. 탭 닫기 [x] 와 같은 행이면 우측 4칸을 비운다
    ([x] 는 활성 패널 우상단이라 같은 우측 경계를 공유). '한'=success 색,
    'EN'=primary 색 배경의 검은 글자(테마 해석은 호출 시점)."""
    # 한/영 자동 전환의 피드백(pytmux-868 · §9.3)은 배지가 꺼져 있어도 **그 순간** 뜬다 — 입력이
    # 고쳐 쓰였다는 사실은 숨길 수 없다. 자리·모양은 평소 배지와 같고 낱말만 바뀐다.
    from .autoswitch_client import current_feedback
    feedback = current_feedback(app)
    if not getattr(app, "ime_show", False) and feedback is None:
        app._ime_zone = None
        return
    from pytmuxlib.clientrender import paint_runs
    from pytmuxlib.clientutil import theme_color
    from .cells import RESERVE_FOR_TAB_CLOSE, badge_row, ime_cells
    state = feedback or getattr(app, "ime_state", "EN")
    # ── 이 클라만 아는 것(Tier D 의 ⑤): 한/영 · 커서 자리 · 탭 닫기 [x] 행 ──
    cxy = getattr(app, "_active_cursor_xy", None)
    lay = getattr(app, "layout", None)
    active = lay.get("active") if isinstance(lay, dict) else None
    last = getattr(app, "_ime_last_cursor", None)   # (active_pane_id, (x, y))
    if cxy is not None:
        app._ime_last_cursor = (active, cxy)
    last_row = (last[1][1] if last is not None and last[0] == active
                and last[1] is not None else None)
    # ── 자리 규칙은 **한 벌**(cells.py) — 네이티브 클라도 같은 것을 쓴다 ──
    box = getattr(app, "_active_pane_box", None)
    scr = (getattr(app, "pane_scroll", None) or {}).get(active) or 0
    y = badge_row(cxy, last_row, box, scr)
    if y is None:
        # 올려 본 화면에서 커서 줄이 패널 밖이다(pytmux-1017) — 안 그린다. 자동 전환 피드백은
        # 숨길 수 없으므로 그때는 패널 마지막 줄에 남긴다(GUI `ime_overlay` 와 같은 규칙).
        if feedback is None:
            app._ime_zone = None
            return
        y = box[1] + box[3] - 1
    # 활성 패널 오른쪽 경계(exclusive). 미상이면 화면 폭 W(=종전 전체폭 동작).
    x_right = getattr(app, "_active_pane_right", None)
    # 탭 닫기 [x] 와 같은 행이면 우측 4칸 회피(이 훅 뒤에 그려져 배지를 덮는다).
    # [x] 행은 콘텐츠 우상단이라 테두리 유무에 따라 변한다 — 전 프레임의
    # _tab_close_zone 행으로 판정(프레임 간 안정, 첫 프레임 미상이면 0행 가정).
    tz = getattr(app, "_tab_close_zone", None)
    runs, span = ime_cells(
        state, y, W if x_right is None else x_right,
        reserve_right=(RESERVE_FOR_TAB_CLOSE
                       if y == (tz[2] if tz else 0) else 0))
    paint_runs(cells, runs, W, H, lambda name: theme_color(app, name))
    # 그린 칸 범위를 노출(테두리 강조 테스트의 [x] 동급 예외). 폭 부족 시 None.
    app._ime_zone = (span[0], span[1], y) if span else None


def client_input_badge(app):
    """글자를 받는 판의 입력줄에 붙일 `(문구, 의미색)` — 배지가 꺼져 있으면 None.

    캔버스 쪽(`client_render`)과 **같은 어휘·같은 문구**다. 다른 것은 자리를 정하는
    주체뿐이다: 캔버스는 이 플러그인이 커서 줄을 골라 셀에 그리고, 판은 판이 자기
    입력줄 오른쪽 끝을 내준다(판의 자리를 아는 것은 판뿐이다 — pytmux-14).
    """
    if not getattr(app, "ime_show", False):
        return None
    from .cells import badge_text, badge_theme
    state = getattr(app, "ime_state", "EN")
    return (badge_text(state), badge_theme(state))


# ---- 서버 측: 셀 기여(Tier B) + 클라 사실(Tier D) ----
#
# 정본과 **같은 런**이다 — 자리 규칙이 `cells.py` 한 벌이라서다. 다른 것은 그 규칙에
# 넣는 재료의 출처뿐이다: 정본은 합성 중의 좌표를, 서버는 자기 화면 모델의 커서를
# 읽는다. **한/영은 서버가 모른다** — 그건 OS 가 클라 창에만 알려 주는 사실이라
# 클라가 `client_fact` 로 올려 준 것을 그대로 쓴다(설계 §4.4 Tier D).
def plugin_cells(server, sess, req):
    from .cells import ime_cells
    if not getattr(server, "ime_show", True):
        return []                      # 꺼 뒀다(`ime-indicator off`) — 안 그린다
    facts = req.get("facts") or {}
    label = (facts.get("ime") or "").strip()
    if not label:
        return []                      # 안 올라왔으면 안 그린다(끄는 것도 프레임)
    # ★ **자기가 그리는 클라에게는 런을 안 보낸다**(pytmux-392). GUI 는 격자가 아니라
    #   캔버스 위에 떠서 그릴 수 있어 「글자를 안 가리는 배지」를 가질 수 있는데
    #   (pytmux-185 가 허용하는 갈림 ⓑ 픽셀 그림), 우리가 같은 자리에 글자 런을 보내면
    #   그 그림과 **겹친다**. 그래서 그 클라는 사실을 하나 더 올린다.
    #   ⛔ 런을 문구로 알아보고 지우는 길(클라에서 `text == "[한]"` 매칭)은 안 쓴다 —
    #      규칙이 두 벌이 되고 문구가 바뀌면 조용히 깨진다. 판정은 여기 한 곳이다.
    #   ⚠ 정본 TUI 는 이 사실을 안 올리므로 종전과 똑같이 받는다(격자에서는 그것이 옳다).
    if (facts.get("ime_render") or "").strip() == "client":
        return []
    panes = req.get("panes") or []
    active = req.get("active")
    box = next((p for p in panes if p["id"] == active), None)
    if box is None:
        return []
    # 커서 행: 서버는 자기 화면 모델에서 읽는다(숨김이면 패널 마지막 내용 행).
    row = _cursor_row(sess, box)
    if row is None:
        return []                      # 올려 본 화면에서 커서 줄이 패널 밖이다(pytmux-1017)
    # ⚠ `layer` 를 **안 싣는다**. 이 배지는 설계 분류로는 ②(내용 장식)지만,
    # 네이티브 클라의 `PluginCells::layer` 는 **파싱만 되고 아무도 안 읽는다**
    # (실측 2026-08-02i — 선재 구멍). 안 읽는 칸을 채우면 "재고 있다"로 읽히는
    # 칸이 하나 더 는다(08-02b 의 그 부류). 소비자가 생기면 그때 싣는다.
    # 그리는 순서는 지금도 맞다: 네이티브는 테두리(`draw_frames`)를 **먼저** 그리고
    # 런을 그 위에 얹으므로, 정본이 "테두리 위에 덮는 의도된 오버레이"라고 적어 둔
    # 그 거동과 같다.
    runs, _ = ime_cells(label, row, box["x"] + box["w"])
    return runs


def _cursor_row(sess, box):
    """활성 패널의 커서 **창 절대 행**. 숨김·미상이면 패널 마지막 내용 행.

    ★ 판정은 `Pane.render()` 가 커서를 실을 때와 **같은 조건**이라야 한다
    (`scroll == 0` 이고 `cursor.hidden` 이 아닐 때만) — 다르게 재면 스크롤백을
    보는 중에 배지만 엉뚱한 줄에 붙는다. 공개 접근자가 없어 화면 모델을 직접
    읽지만, 없거나 모양이 바뀌면 **조용히 폴백**한다(배지 하나 때문에 프레임이
    죽으면 안 된다)."""
    from .cells import badge_row
    rect = (box["x"], box["y"], box["w"], box["h"])
    try:
        win = sess.active_window
        pane = win.active_pane if win else None
        screen = pane._main if pane is not None else None
        if screen is None:
            return badge_row(None, None, rect)
        scroll = getattr(pane, "scroll", 0)
        if scroll != 0:
            # 올려 본 화면: 커서 줄은 그만큼 아래에 있다 — 패널 밖이면 None(pytmux-1017).
            live = None if screen.cursor.hidden else box["y"] + screen.cursor.y
            return badge_row(None, live, rect, scroll)
        if screen.cursor.hidden:
            return badge_row(None, None, rect)
        return badge_row((screen.cursor.x, box["y"] + screen.cursor.y),
                         None, rect)
    except Exception:
        return badge_row(None, None, rect)
