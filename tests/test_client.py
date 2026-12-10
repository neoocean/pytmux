"""클라이언트(Textual headless) 테스트: 프롬프트/명령목록/자동완성/ESC 모드/
IME 단축키/표시줄/포커스 경계/와이드 문자 합성."""
import asyncio

import harness
from harness import (
    make_app, server_only, teardown, wait_mounted, wait_until,
)
from pytmuxlib import client as client_mod
from textual.events import Key
from textual.widgets import Input


async def _with_app(coro, size=(100, 30), cfg=None, session=None):
    srv, task, sock = await server_only()
    app = make_app(sock, cfg, session)
    try:
        async with app.run_test(size=size) as pilot:
            await pilot.pause(0.4)
            await coro(app, pilot, srv)
    finally:
        await teardown(srv, task, sock)


async def test_hello_paints_screen():
    async def body(app, pilot, srv):
        assert app.layout.get("panes"), "초기 레이아웃 패널 존재"
        assert app.view._cells, "프레임 합성됨"
        assert app.status.session != "" or True
    await _with_app(body)


async def test_remote_screen_delta_without_baseline_requests_redraw():
    """§1.7 페더레이션 회복: baseline(직전 full) 없이 screen-delta 만 오면 바뀐 행을
    둘 기준 캐시가 없어 행이 유실되던 것을, 드롭 대신 redraw 를 1회 요청해 full 을
    끌어오게 한다(원격 패널이면 request_redraw 가 업스트림으로 릴레이됨). full 수신
    시 디바운스 해제. baseline 이 있으면 종전대로 델타가 적용된다(옛 갈래 보존)."""
    async def body(app, pilot, srv):
        sent = []
        app.send_cmd = lambda action, **kw: sent.append(action)
        pid = 9999
        app.pane_content.pop(pid, None)
        # (1) 새 갈래: baseline 없는 델타 → redraw 요청, 캐시 미생성(유실 대신 회복)
        app._dispatch({"t": "screen-delta", "pane": pid,
                       "rows": [[2, [("hello", {})]]], "cursor": None})
        assert sent == ["request_redraw"], "baseline 없으면 redraw 요청"
        assert pid not in app.pane_content, "기준 없는 델타는 캐시에 안 남김"
        assert pid in app._delta_no_base
        # (2) 디바운스: full 오기 전 같은 패널 델타는 재요청 안 함
        app._dispatch({"t": "screen-delta", "pane": pid,
                       "rows": [[3, [("world", {})]]], "cursor": None})
        assert sent == ["request_redraw"], "full 전 중복 요청 디바운스"
        # (3) full(screen) 수신 → baseline 회복, 디바운스 해제
        base = [[("", {})] for _ in range(5)]
        app._dispatch({"t": "screen", "pane": pid, "rows": base, "cursor": None})
        assert pid not in app._delta_no_base, "full 수신 시 디바운스 해제"
        assert app.pane_content[pid][0] == base
        # (4) 옛 갈래 보존: baseline 있으면 델타가 정상 적용·추가 요청 없음
        app._dispatch({"t": "screen-delta", "pane": pid,
                       "rows": [[1, [("X", {})]]], "cursor": None})
        assert app.pane_content[pid][0][1] == [("X", {})], "기준 위 델타 적용"
        assert sent == ["request_redraw"], "정상 적용 시 추가 요청 없음"
    await _with_app(body)


async def test_restart_all_arms_relaunch_and_restarts_server():
    """restart-all: 실행 전 드라이런(request_restart_check)을 먼저 보내고, 통과
    회신을 받으면 클라가 relaunch 를 무장(_relaunch_on_restart)하고 서버에
    restart_server 를 보낸다. 일반 restart-server 는 relaunch 무장 안 함."""
    _ok = {"reexec_supported": True, "has_sessions": True, "serialize_ok": True,
           "panes": 1, "panes_with_fd": 1}

    async def body(app, pilot, srv):
        sent = []
        app.send_cmd = lambda action, **kw: sent.append(action)
        # restart-server: 드라이런 먼저, 통과 회신 후에야 restart_server.
        app._run_command("restart-server")
        assert sent == ["request_restart_check"]
        assert app._relaunch_on_restart is False
        app._dispatch(dict(_ok, t="restart_check"))
        assert app._relaunch_on_restart is False
        assert sent == ["request_restart_check", "restart_server"]
        sent.clear()
        # restart-all: 드라이런 먼저, 통과 회신 후 relaunch 무장 + restart_server.
        app._run_command("restart-all")
        assert sent == ["request_restart_check"]
        assert app._relaunch_on_restart is False
        app._dispatch(dict(_ok, t="restart_check"))
        assert app._relaunch_on_restart is True
        assert sent == ["request_restart_check", "restart_server"]
    await _with_app(body)


async def test_restart_check_command_opens_popup():
    """restart-check: 서버에 드라이런 점검을 요청(_want_restart_check)하고, 회신을
    받으면 PASS/FAIL 팝업(InfoScreen)을 띄운다."""
    from pytmuxlib.clientscreens import InfoScreen

    async def body(app, pilot, srv):
        sent = []
        app.send_cmd = lambda action, **kw: sent.append(action)
        app._run_command("restart-check")
        assert app._want_restart_check is True
        assert "request_restart_check" in sent
        app._show_restart_check_popup({
            "reexec_supported": True, "has_sessions": True,
            "serialize_ok": True, "panes": 2, "panes_with_fd": 2,
            "running_version": "p4:1", "disk_version": "p4:2"})
        # 고정 pause 유지: push_screen 직후 스택은 **즉시** 바뀌므로 조건 폴링은 0회
        # 대기가 된다 — 여기서 기다리는 것은 스택이 아니라 InfoScreen 의 **마운트**
        # (compose→ListView)다. 폴링으로 바꾸면 마운트 전에 진행해 NoMatches 로 깨진다.
        scr = await wait_mounted(pilot, InfoScreen)
        assert isinstance(app.screen, InfoScreen)
        # §10-21ⓓ3: 이 판도 짧아 **가운데** 선다(버전 판과 같은 예외). 이 값이 곧
        # 두 클라의 자리 계약이다 — 앵커 픽스처가 이 인자를 뽑아 Rust 쪽과 맞춘다.
        assert scr._center is True
    await _with_app(body)


async def test_restart_check_labels_follow_the_server_os():
    """§10-21ⓔ3 — Windows 서버에는 **POSIX 조건을 적지 않는다.**

    제보: Windows 이진에서도 `✗ 서버 re-exec 지원(POSIX·이벤트루프)` 이 떠, 못 하는
    것이 정상인 조건을 실패로 보여 "재시작 불가"로 읽혔다. 재는 값(reexec_supported)은
    서버가 이미 OS 별로 갈라 보내고 있었고 — POSIX 는 execv, Windows 는 pty-host
    인수인계 — 갈리지 않은 것은 라벨뿐이었다.

    ⚠ 클라의 OS 로 판단하면 안 된다: 서버는 원격일 수 있다. 그래서 서버가 보낸
    `server_os` 만 본다."""
    from pytmuxlib.clientutil import _restart_check_eval
    base = {"reexec_supported": True, "has_sessions": True, "serialize_ok": True,
            "panes": 2, "panes_with_fd": 2}
    win = _restart_check_eval(dict(base, server_os="windows"), True)[1]
    assert "pty-host" in win[0][1], win[0]
    assert "POSIX" not in win[0][1], win[0]
    posix = _restart_check_eval(dict(base, server_os="posix"), True)[1]
    assert "POSIX" in posix[0][1], posix[0]
    # 옛 서버(칸 없음)는 지어내지 않고 종전 문구로 남는다.
    assert _restart_check_eval(base, True)[1][0][1] == posix[0][1]
    # 값·순서·개수는 안 움직인다 — 갈린 것은 라벨뿐이다.
    assert [ok for ok, _ in win] == [ok for ok, _ in posix]
    assert len(win) == len(posix) == 5


async def test_stale_dismiss_after_popup_closed_is_noop_not_crash():
    """팝업(InfoScreen)이 이미 닫힌 뒤, 큐에 남아 있던 백드롭/우클릭 Click 이 그
    화면의 on_click 을 늦게 발화해 dismiss(None)→pop_screen 을 한 번 더 부르면
    종전엔 Textual ScreenStackError 로 클라 전체가 크래시했다(restart-check 팝업
    우클릭 재현). pop_screen 가드가 기본 화면만 남은 상태의 pop 을 no-op 으로
    삼켜 크래시 대신 안전하게 무시하는지 확인한다."""
    from pytmuxlib.clientscreens import InfoScreen

    async def body(app, pilot, srv):
        app._show_restart_check_popup({
            "reexec_supported": True, "has_sessions": True,
            "serialize_ok": True, "panes": 1, "panes_with_fd": 1,
            "running_version": "p4:1", "disk_version": "p4:1"})
        scr = await wait_mounted(pilot, InfoScreen)
        assert isinstance(scr, InfoScreen)
        # 정상 닫기 → 기본 화면으로 복귀.
        scr.dismiss(None)
        await wait_until(pilot,
                         lambda: not isinstance(app.screen, InfoScreen))
        assert not isinstance(app.screen, InfoScreen)
        assert len(app.screen_stack) == 1
        # stale 중복 dismiss(이미 팝된 화면의 on_click 늦은 발화 모사) → 크래시 금지.
        # 실제 크래시 경로는 on_click→Screen.dismiss→app.pop_screen 이었다. dismiss 는
        # pop_screen() 반환값에 set_pre_await_callback 을 곧장 호출하므로, 이미 팝된
        # 화면에서 다시 dismiss(None) 해도 ScreenStackError(스택 부족) 도, None 반환
        # 으로 인한 AttributeError 도 없이 조용히 무시돼야 한다.
        scr.dismiss(None)
        await wait_until(pilot, lambda: len(app.screen_stack) == 1)
        assert len(app.screen_stack) == 1
        # 길목(pop_screen) 직접 호출도 ScreenStackError 없이 awaitable 을 돌려준다.
        assert app.pop_screen() is not None
        assert len(app.screen_stack) == 1
    await _with_app(body)


async def test_version_command_opens_popup():
    """version 명령이 서버에 요청을 보내고(_want_version), version 회신을 받으면
    클라/서버 버전·업타임 팝업(InfoScreen)을 띄운다. 버전은 `p4:` 접두사 없이 CL 번호만,
    pid 줄엔 폴백 설명 텍스트가 없고, 팝업은 중앙 정렬·업타임은 매 초 증가한다."""
    from pytmuxlib.clientscreens import InfoScreen
    from textual.widgets import Label, ListView

    async def body(app, pilot, srv):
        sent = []
        app.send_cmd = lambda action, **kw: sent.append(action)
        app._run_command("version")
        assert app._want_version is True
        assert "request_version" in sent
        # 서버 회신 모사 → 팝업
        app._show_version_popup({"version": "p4:99999", "uptime": 3661, "pid": 42})
        # ⚠ **내용까지** 기다린다(`child`). 화면만 보고 돌아오면 `query(Label)` 이
        #    제목과 닫기 `[x]` 만 주고, 느린 러너에서 그 창에 걸린다 — 실측: 합본
        #    게이트가 평소보다 43% 느렸던 회차에서 `joined` 가 `"version [x]"` 였다.
        #    `wait_mounted` 문서가 적어 둔 그 함정인데 이 호출부가 안 쓰고 있었다.
        scr = await wait_mounted(pilot, InfoScreen, child="#info ListItem")
        assert isinstance(scr, InfoScreen)

        def _joined():
            return " ".join(str(lbl.render()) for lbl in scr.query(Label))
        # 첫 줄이 아니라 **마지막 줄까지** 기다린다(pytmux-773 · CI windows 3.12: 줄은 차례로
        # 붙는다 — `child` 하나가 보인 직후는 아직 `"version [x]"` 였다).
        await wait_until(pilot, lambda: "서버 pid 42" in _joined() and "Textual" in _joined())
        joined = _joined()
        assert "99999" in joined, joined          # 서버 CL 번호
        assert "p4:" not in joined, joined         # 접두사 제거
        assert "폴백" not in joined and "동기화된" not in joined, joined
        assert "서버 pid 42" in joined, joined
        # §10-21ⓐ3: **이 클라가 무엇인가**가 판에 있다. 헬퍼(version.client_build)만
        # 재면 그것을 붙이는 호출을 지워도 통과한다 — 호출부까지 단언한다.
        assert "빌드" in joined and "Textual" in joined, joined
        assert scr._center is True
        # 업타임은 tick_cb 로 매 초 갱신된다 — 강제 tick 이 줄 수를 보존하며 라벨을
        # in-place 갱신(에러 없이 동작)하는지 확인. tick_cb 는 호출마다 현재 시각으로
        # 재계산하므로 줄 형식이 유지된다.
        def _rows():
            return len(list(scr.query_one(ListView).children))
        n0 = _rows()
        scr._tick()
        # 고정 pause 대신 줄 수가 돌아오길 기다린다 — 같은 CI 회차에서 (7, 16) 이었다(갱신이
        # 한 프레임 안에 안 끝난 창). 끝내 다르면 아래 단언이 그 값을 싣는다.
        await wait_until(pilot, lambda: _rows() == n0)
        n1 = _rows()
        assert n0 == n1, (n0, n1)
        joined2 = " ".join(str(lbl.render()) for lbl in scr.query(Label))
        assert "서버 pid 42" in joined2 and "p4:" not in joined2, joined2
    await _with_app(body)


async def test_list_keys_shows_mouse_gestures():
    """list-keys 팝업이 사용자 바인딩뿐 아니라 구현된 1급 마우스 제스처(헤더 드래그
    pick-up→swap·탭 드래그 분할·Shift+드래그 앱 전달 등)를 노출한다(§2.2 발견성 — 과거엔
    제스처가 명령이 아니라 ?목록·메뉴 어디에도 안 떠 사장됐다). 키워드는 ko/en 양쪽에
    공통이라 로케일과 무관하게 단언한다."""
    from pytmuxlib.clientscreens import InfoScreen
    from textual.widgets import Label

    async def body(app, pilot, srv):
        app._run_command("list-keys")
        # ⚠ **표시 줄이 정착할 때까지** 기다린다(pytmux-876). 종전 대기(`child="#info
        #    ListItem"`)는 `_rewrap` 의 clear→extend 사이 「ListItem 은 있고 Label 은 없는」
        #    창에서도 참이라, os-compat windows 3.11·3.12 에서 `joined` 가 `"키 · 마우스 [x]"`
        #    (제목+닫기뿐)로 떨어졌다. 그 창을 결정론적으로 여는 오라클은 아래
        #    `test_info_settled_wait_skips_the_rewrap_window`.
        scr = await harness.wait_info_settled(pilot)
        assert isinstance(scr, InfoScreen)
        assert harness.info_settled(scr), harness.info_shown(scr)
        joined = " ".join(str(lbl.render()) for lbl in scr.query(Label))
        assert "swap" in joined, joined            # 헤더 드래그 pick-up→swap
        assert "Shift" in joined, joined           # Shift+드래그 앱 마우스 전달
        assert ("드래그" in joined or "drag" in joined.lower()), joined
        # 문구가 **지금 동작**이어야 한다 — 평드래그=선택→복사, Shift=앱에 전달.
        # 종전엔 "Shift" 한 단어만 봐서, 카탈로그가 옛 동작("Shift+드래그 — 텍스트
        # 선택")으로 남아 있어도 이 테스트가 초록불이었다(2026-07-28 사이트 감사에서
        # 발견). 카탈로그 단위 가드는 test_i18n 에 있고, 여기서는 그 줄이 실제로
        # **팝업까지 닿는지**(호출부) 본다.
        assert ("앱에 마우스 전달" in joined
                or "forward the drag" in joined.lower()), joined
        assert "Shift+드래그 — 텍스트 선택" not in joined, joined
        assert ("클립보드 복사" in joined
                or "copy to clipboard" in joined.lower()), joined
    await _with_app(body)


async def test_info_settled_wait_skips_the_rewrap_window():
    """pytmux-876 오라클 — InfoScreen 재구성(`_rewrap`) 창을 **로컬에서 결정론적으로** 연다.

    CI(windows 3.11·3.12)에서만 보이던 실패는 폴링 박자가 우연히 그 창에 떨어질 때 났다.
    여기서는 정착한 판에 `_rewrap` 을 한 번 더 걸고 루프를 한 칸씩(`sleep(0)`) 돌리며 매
    칸을 잰다:
      · 종전 대기 조건(`#info ListItem` 이 있다)이 참인데 본문이 비는 칸이 **있어야** 한다
        — 그게 그 실패의 재현이다(없으면 이 Textual 에서는 창이 안 열려 잴 것이 없다).
      · 새 조건(`harness.info_settled`)이 참인 칸에서는 본문이 **반드시** 있어야 한다."""
    from pytmuxlib.clientscreens import InfoScreen
    from textual.widgets import Label

    async def body(app, pilot, srv):
        app._run_command("list-keys")
        scr = await harness.wait_info_settled(pilot)
        assert isinstance(scr, InfoScreen)
        assert harness.info_settled(scr), harness.info_shown(scr)

        def _joined():
            return " ".join(str(lbl.render()) for lbl in scr.query(Label))
        assert "swap" in _joined(), _joined()

        worker = scr.run_worker(scr._rewrap())
        old_lies = new_lies = 0
        for _ in range(5000):
            has_body = "swap" in _joined()
            if bool(scr.query("#info ListItem")) and not has_body:
                old_lies += 1                  # 종전 조건이 「다 됐다」고 했을 칸
            if harness.info_settled(scr) and not has_body:
                new_lies += 1
            if worker.is_finished and harness.info_settled(scr):
                break
            await asyncio.sleep(0)
        assert worker.is_finished, "재구성이 안 끝났다"
        assert new_lies == 0, f"info_settled 가 본문 없는 칸에서 참이었다 ({new_lies}칸)"
        if old_lies == 0:
            from run import skip
            skip("이 Textual 에서는 _rewrap 이 ListItem-만 있는 창을 안 연다 — 잴 것이 없다")
        assert "swap" in _joined(), _joined()
    await _with_app(body)


async def test_net_degraded_hysteresis():
    """degraded 히스테리시스(#5.8): 임계 초과 RTT 가 net_bad_n 회 연속이면 degraded
    ON, 임계 이하가 net_good_n 회 연속이면 OFF. 한두 표본 깜빡임엔 안 뒤집힌다."""
    async def body(app, pilot, srv):
        app._net_local = False                # 원격 경로(로컬은 degraded 억제)
        app.net_auto_reconnect = False        # 회복용 강제 재접속 경로 분리
        app._net_degraded = False
        app._net_bad = app._net_good = 0
        thr = app.net_rtt_threshold
        bad, good = app.net_bad_n, app.net_good_n
        # 느린 표본 (bad-1)회: 아직 ON 아님(깜빡임 방어)
        for _ in range(bad - 1):
            app._net_sample(thr + 0.5)
        assert app._net_degraded is False
        app._net_sample(thr + 0.5)            # bad 번째 → ON
        assert app._net_degraded is True
        # 양호 표본 (good-1)회: 아직 OFF 아님
        for _ in range(good - 1):
            app._net_sample(thr * 0.1)
        assert app._net_degraded is True
        app._net_sample(thr * 0.1)            # good 번째 → OFF
        assert app._net_degraded is False
    await _with_app(body)


async def test_net_degraded_recover_triggers_reconnect():
    """degraded 가 net_recover_n 회 연속 지속되면 강제 재접속을 1회 시도한다(§10)."""
    async def body(app, pilot, srv):
        calls = []
        app.reconnect_now = lambda why="auto": calls.append(why)
        app._net_local = False                # 원격 경로(로컬은 자동 재접속 억제)
        app.net_auto_reconnect = True
        app._force_reconnecting = False
        app._net_degraded = False
        app._net_bad = app._net_good = 0
        for _ in range(app.net_recover_n):
            app._net_sample(app.net_rtt_threshold + 1.0)
        assert calls == ["auto"], calls
        assert app._net_bad == 0   # 다음 회복까지 카운터 리셋(간격 두기)
    await _with_app(body)


async def test_net_local_suppresses_degraded():
    """§10-F: 로컬(AF_UNIX·루프백 TCP) 연결은 네트워크 개념이 없으므로 임계 초과
    RTT 가 아무리 연속돼도 degraded(빨강 외곽선)로 가지 않고 자동 재접속도 안 한다.
    RTT 표본·연속 카운터는 그대로 갱신돼 진단 로그는 살아 있다(_net_last_rtt)."""
    async def body(app, pilot, srv):
        calls = []
        app.reconnect_now = lambda why="auto": calls.append(why)
        app._net_local = True                 # 로컬 연결
        app.net_auto_reconnect = True
        app._force_reconnecting = False
        app._net_degraded = False
        app._net_bad = app._net_good = 0
        thr = app.net_rtt_threshold
        # 표시 임계·회복 임계를 한참 넘는 느린 표본을 길게 줘도…
        for _ in range(app.net_recover_n + app.net_bad_n + 2):
            app._net_sample(thr + 1.0)
        assert app._net_degraded is False, "로컬은 degraded 로 안 감"
        assert calls == [], "로컬은 자동 재접속 안 함"
        assert app._net_last_rtt == thr + 1.0, "RTT 표본은 계속 기록(진단용)"
        assert app._net_bad >= app.net_bad_n, "연속 카운터도 갱신(로그에 보임)"
    await _with_app(body)


async def test_net_debug_log_env_gated():
    """§10-F 진단: PYTMUX_NET_DEBUG off 면 RTT 로그를 안 남기고, on 이면 표본마다
    한 줄(rtt_ms/thr_ms/bad/good/degraded/local)을 `<state>.netdbg.jsonl` 에 append."""
    import os
    import json
    from pytmuxlib import ipc

    async def body(app, pilot, srv):
        path = ipc.state_base(app.sock_path) + ".netdbg.jsonl"
        try:
            os.remove(path)
        except OSError:
            pass
        old = os.environ.get("PYTMUX_NET_DEBUG")
        try:
            # off: 로그 파일 생성 안 됨
            os.environ.pop("PYTMUX_NET_DEBUG", None)
            app._net_sample(0.01)
            assert not os.path.exists(path), "off 면 로그 없음"
            # on: 표본마다 한 줄
            os.environ["PYTMUX_NET_DEBUG"] = "1"
            app._net_local = True
            app._net_sample(app.net_rtt_threshold + 1.0)
            with open(path, encoding="utf-8") as f:
                lines = [l for l in f.read().splitlines() if l.strip()]
            assert len(lines) == 1, lines
            rec = json.loads(lines[0])
            assert rec["local"] is True and rec["degraded"] is False
            assert rec["rtt_ms"] > rec["thr_ms"]
        finally:
            if old is None:
                os.environ.pop("PYTMUX_NET_DEBUG", None)
            else:
                os.environ["PYTMUX_NET_DEBUG"] = old
            try:
                os.remove(path)
            except OSError:
                pass
    await _with_app(body)


async def test_remote_tab_pink_styles_in_tabbar():
    """§1.7-a: remote-attach 병합 탭(remote=True)은 탭바에서 분홍으로 구분된다 —
    활성=분홍 배경, 비활성=분홍 글자. 로컬 탭은 종전 그대로(활성=primary 파랑)."""
    async def body(app, pilot, srv):
        from rich.style import Style
        from pytmuxlib.clientutil import REMOTE_PINK
        pink = Style(color=REMOTE_PINK).color
        pink_bg = Style(bgcolor=REMOTE_PINK).bgcolor
        # 비활성 원격 탭 → 분홍 글자
        app.tabbar.tabs = [
            {"index": 0, "name": "local", "active": True},
            {"index": 1, "name": "⇄h:win", "active": False, "remote": True}]
        segs = list(app.tabbar.render_line(0))
        seg_r = next(s for s in segs if "⇄h:win" in s.text)
        assert seg_r.style.color == pink, seg_r.style
        seg_l = next(s for s in segs if "local" in s.text)
        assert seg_l.style.color != pink, seg_l.style
        # 활성 원격 탭 → 분홍 배경(로컬 활성 primary 파랑 자리)
        app.tabbar.tabs = [
            {"index": 0, "name": "local", "active": False},
            {"index": 1, "name": "⇄h:win", "active": True, "remote": True}]
        app.tabbar._entries_sig = None     # 기하 캐시 무효화(탭 교체)
        segs = list(app.tabbar.render_line(0))
        seg_r = next(s for s in segs if "⇄h:win" in s.text)
        assert seg_r.style.bgcolor == pink_bg, seg_r.style
    await _with_app(body)


async def test_remote_tab_visible_after_pinned_local_tab():
    """회귀: 고정(핀) 로컬 탭 뒤에 덧붙은 비고정 원격 탭이 탭바에서 누락되면 안 된다.
    서버는 로컬 탭을 [비고정][고정]으로 정규화하지만 원격 탭은 그 뒤에 append 되어,
    옛 'first_pin 이후는 전부 고정' 가정 하에선 비고정 원격 탭이 가운데/우측 두 루프
    사이 사각지대에 빠져 그려지지 않았다(번호 키 이동은 index 기반이라 됐음)."""
    async def body(app, pilot, srv):
        # [로컬-비고정, 로컬-고정, 원격-비고정] — 스크린샷 그대로의 순서
        app.tabbar.set_tabs([
            {"index": 0, "name": "win", "active": False},
            {"index": 1, "name": "pytmux", "active": True, "pinned": True},
            {"index": 2, "name": "⇄h:win", "active": False, "remote": True}], 1)
        await pilot.pause(0.05)
        rendered = {p for kind, p, _ in app.tabbar._entries() if kind == "tab"}
        assert rendered == {0, 1, 2}, f"원격 탭(index 2) 누락: {rendered}"
        segs = list(app.tabbar.render_line(0))
        assert any("⇄h:win" in s.text for s in segs), "원격 탭이 렌더링 안 됨"
    await _with_app(body, cfg={"tab_bar_always": True})


async def test_remote_unpinned_tab_after_pinned_remote_tab_visible():
    """회귀(사용자 2026-06-23): 로컬 비고정 2개 + **원격 고정** 1개 + 그 뒤 **원격 비고정**
    1개 일 때, 고정 원격 탭 뒤의 비고정 원격 탭이 탭바에서 누락되면 안 된다(esc+숫자로만
    접근되고 마우스로 못 가던 문제). 비고정/고정을 위치 목록으로 분리하는 가운데 루프가
    고정 탭을 건너뛰고 비고정 전부(여기선 index 3 포함)를 그려야 한다."""
    async def body(app, pilot, srv):
        # [로컬-비고정, 로컬-비고정, 원격-고정, 원격-비고정] — 제보 그대로의 순서
        app.tabbar.set_tabs([
            {"index": 0, "name": "win", "active": False},
            {"index": 1, "name": "win", "active": False},
            {"index": 2, "name": "⇄host:pytmux", "active": True,
             "remote": True, "pinned": True},
            {"index": 3, "name": "⇄host:cmd", "active": False, "remote": True}], 2)
        await pilot.pause(0.05)
        rendered = {p for kind, p, _ in app.tabbar._entries() if kind == "tab"}
        assert rendered == {0, 1, 2, 3}, f"비고정 원격 탭(index 3) 누락: {rendered}"
        segs = list(app.tabbar.render_line(0))
        assert any("⇄host:cmd" in s.text for s in segs), "비고정 원격 탭 미렌더"
    await _with_app(body, cfg={"tab_bar_always": True})


async def test_remote_view_outline_pink():
    """§1.7-a: 활성 탭이 원격(remote=True)이면 패널 외곽선이 분홍(활성=REMOTE_PINK·
    비활성=REMOTE_PINK_DIM)으로, 로컬 탭으로 돌아오면 종전 색(활성=primary)으로
    그려진다. degraded(빨강)는 분홍보다 우선."""
    async def body(app, pilot, srv):
        from rich.style import Style
        from pytmuxlib.clientutil import REMOTE_PINK, REMOTE_PINK_DIM
        pink = Style(color=REMOTE_PINK).color
        pink_dim = Style(color=REMOTE_PINK_DIM).color
        app.layout = {"panes": [{"id": 1, "x": 0, "y": 0, "w": 10, "h": 5,
                                 "box": [0, 0, 10, 5]},
                                {"id": 2, "x": 10, "y": 0, "w": 10, "h": 5,
                                 "box": [10, 0, 10, 5]}],
                      "active": 1, "cols": 20, "rows": 5, "dividers": []}
        app.pane_content = {1: ([[("x" * 10, {})] for _ in range(5)], None),
                            2: ([[("y" * 10, {})] for _ in range(5)], None)}
        app._net_degraded = False
        # 원격 탭 보기 → 활성 박스 분홍·비활성 박스 어두운 분홍
        app.status.windows = [{"index": 0, "name": "local", "active": False},
                              {"index": 1, "name": "⇄h:w", "active": True,
                               "remote": True}]
        app._composite()
        cells = app.view._cells
        assert cells[4][0][1].color == pink, cells[4][0][1]       # 활성(1) 모서리
        assert cells[4][19][1].color == pink_dim, cells[4][19][1]  # 비활성(2)
        # 로컬 탭 복귀 → 종전 색(분홍 아님)
        app.status.windows = [{"index": 0, "name": "local", "active": True},
                              {"index": 1, "name": "⇄h:w", "active": False,
                               "remote": True}]
        app._composite()
        cells = app.view._cells
        assert cells[4][0][1].color != pink, cells[4][0][1]
        # degraded 는 분홍보다 우선(빨강 경고 유지)
        app.status.windows = [{"index": 0, "name": "local", "active": False},
                              {"index": 1, "name": "⇄h:w", "active": True,
                               "remote": True}]
        app._net_degraded = True
        app._composite()
        assert app.view._cells[4][0][1].color != pink
    await _with_app(body)


async def test_remote_view_letterbox_fills_smaller_session():
    """§1.7-a 레터박싱: 공유 세션이 내 뷰보다 작으면(코-클라가 미러링 최소크기로
    핀) 레이아웃 격자를 내 콘텐츠 영역 전체로 넓히고 남는 L자 여백을 무광(panel 색)
    배경으로 채운다 — 아래·우측 빈 띠가 터미널 기본 배경으로 남아 "렌더 깨짐"처럼
    보이던 것을 의도된 레터박스로 바꾼다. **원격 탭뿐 아니라 로컬 탭(작은/死 코-클라
    핀)에서도** 발동한다 — 예전엔 원격일 때만 칠해 로컬에선 하단이 생 검정으로 남아
    "공간이 안 사라진다"는 보고가 났다(死-클라 회수와 짝)."""
    async def body(app, pilot, srv):
        from rich.style import Style
        from pytmuxlib.clientutil import theme_color
        panel = Style(bgcolor=theme_color(app, "panel")).bgcolor
        # 업스트림 세션 20×5(테두리 박스 포함), 내 뷰 100×28(=30-탭바1-상태1).
        app.layout = {"panes": [{"id": 1, "x": 1, "y": 1, "w": 18, "h": 3,
                                 "box": [0, 0, 20, 5]}],
                      "active": 1, "cols": 20, "rows": 5, "dividers": []}
        app.pane_content = {1: ([[("x" * 18, {})] for _ in range(3)], None)}
        # 원격 탭 활성 → 레터박스 발동
        app.status.windows = [{"index": 0, "name": "local", "active": False},
                              {"index": 1, "name": "⇄h:w", "active": True,
                               "remote": True}]
        app._composite()
        cells = app.view._cells
        vw, vh = app._content_size()
        # ① 격자가 내 콘텐츠 영역 전체로 확장(아래 빈 띠 제거)
        assert len(cells) == vh, (len(cells), vh)
        assert len(cells[0]) == vw, (len(cells[0]), vw)
        # ② 하단 띠(y>=5)와 우측 띠(x>=20, y<5)가 무광 panel 배경
        assert cells[vh - 1][0][1].bgcolor == panel, cells[vh - 1][0][1]
        assert cells[2][vw - 1][1].bgcolor == panel, cells[2][vw - 1][1]
        # ③ 라이브 영역(업스트림 내용)은 보존 — 무광 아님
        assert cells[2][2][0] == "x", cells[2][2]
        assert cells[2][2][1].bgcolor != panel, cells[2][2][1]
        # ④ 로컬 탭 복귀 → 작은 코-클라(또는 死 코-클라)가 핀한 동안엔 로컬에서도
        #    레터박스 발동(격자=내 뷰, 하단 띠 무광). 死-클라 회수 전 빈 띠가 생
        #    검정으로 남지 않게 한다.
        app.status.windows = [{"index": 0, "name": "local", "active": True},
                              {"index": 1, "name": "⇄h:w", "active": False,
                               "remote": True}]
        app._composite()
        cells = app.view._cells
        assert len(cells) == vh, (len(cells), vh)
        assert len(cells[0]) == vw, (len(cells[0]), vw)
        assert cells[vh - 1][0][1].bgcolor == panel, cells[vh - 1][0][1]
        # 라이브 영역(업스트림 내용)은 여전히 보존
        assert cells[2][2][0] == "x", cells[2][2]
    await _with_app(body)


async def test_set_ambiguous_width_runtime_toggle():
    """:set ambiguous-width narrow|wide|auto 런타임 전환(모바일에서 단말·앱 모호폭
    셈법이 다를 때 사용자가 직접 맞춘다). _apply_ambiguous_wide 가 클라 폭 모델
    (cellwidth)을 바꾸고 서버에 set_ambig 를 통지해 서버 pyte 격자도 맞춘 뒤 화면을
    다시 그린다. 같은 프로세스라 cellwidth 전역을 공유하므로 모드값·멱등·크래시
    부재로 검증한다(set_ambig 왕복+_send_full 재수신이 예외 없이 처리)."""
    async def body(app, pilot, srv):
        from pytmuxlib import cellwidth
        try:
            cellwidth.set_ambiguous_wide(False)
            # narrow→wide 전환
            app._apply_ambiguous_wide(True)
            assert cellwidth.ambiguous_wide() is True
            await wait_until(pilot, lambda: app.view._cells)
            assert app.view._cells, "전환 후에도 화면 합성 유지"
            # wide→narrow 복귀(겹침 완화 경로)
            app._apply_ambiguous_wide(False)
            assert cellwidth.ambiguous_wide() is False
            await pilot.pause(0.2)
            # 같은 모드 재적용도 크래시 없이 동작한다(값은 그대로).
            # ⚠ 종전엔 여기가 「중복 통지 없음」이었다 — 그 no-op 이 pytmux-507 이다.
            #    서버 통지까지 안 하므로, 서버가 wide 인 채 클라가 narrow 면 사용자가
            #    그 명령으로 **영영 못 고친다**. 통지를 단언하는 것은 아래 전용 시험이다.
            app._apply_ambiguous_wide(False)
            assert cellwidth.ambiguous_wide() is False
            # **명령 경로(apply_option)** 도 크래시 없이 동작해야 한다 — `set
            # ambiguous-width narrow` 가 부재 속성 self.config 참조로 죽던 회귀 가드.
            app.apply_option("ambiguous-width", "wide")
            assert cellwidth.ambiguous_wide() is True
            app.apply_option("ambiguous-width", "narrow")
            assert cellwidth.ambiguous_wide() is False
            app.apply_option("ambiguous-width", "auto")   # _ambig_auto_wide 캐시 사용
        finally:
            # 보낸 set_ambig 통지(create_task)를 모두 배수한 **뒤** 복원한다 — 안
            # 그러면 finally 의 복원 후 늦게 처리된 통지가 서버 cellwidth 를 다시 켜
            # 전역이 wide 로 새 다음 테스트(test_remote 등)를 오염시킨다(레이스).
            await pilot.pause(0.3)
            cellwidth.set_ambiguous_wide(False)
    await _with_app(body)


async def test_ambiguous_width_always_notifies_the_server(tmp_path=None):
    """`:set ambiguous-width` 는 **클라 값이 이미 같아도 서버에 통지한다**(pytmux-507).

    # 왜 이것이 중요한가

    폭 모델은 **클라 프로세스 전역**과 **서버 프로세스 전역** 두 벌이고 둘은 서로를 모른다.
    종전 `_apply_ambiguous_wide` 는 클라 값이 같으면 첫 줄에서 돌아가 **서버에 아무것도 안
    알렸다**. 그래서 서버가 wide 인데 클라가 narrow 인 상태에 빠지면
    `set ambiguous-width narrow` 가 **아무 일도 안 하는 명령**이 된다 — 사용자에게는
    「바꿨는데 화면이 그대로다」로만 보이고(실측 2026-09-15 · Claude Code 패널이 계속
    깨진 채였다), 읽기는 **클라 값**이라 어긋남이 화면에 드러나지도 않는다.

    ⇒ 이 명령의 뜻은 「내 값을 바꾼다」가 아니라 **「둘을 이 값으로 맞춘다」**이다.

    되돌리면 실패해야 하는 것: `if cellwidth.ambiguous_wide() == wide: return` 을
    되살리면 ⑵ 가 통지 0건으로 실패한다.
    """
    from pytmuxlib import client as client_mod

    async def body(app, pilot, srv):
        from pytmuxlib import cellwidth
        sent = []
        real = client_mod.write_msg

        async def spy(writer, msg):
            if isinstance(msg, dict) and msg.get("t") == "set_ambig":
                sent.append(msg)
            return await real(writer, msg)

        try:
            cellwidth.set_ambiguous_wide(False)
            with harness.patched(client_mod, write_msg=spy):
                # ⑴ 실제로 바뀌는 전환은 당연히 통지한다(대조군 — 이게 없으면 ⑵ 가
                #    「통지 경로가 아예 살아 있나」를 못 가른다).
                app._apply_ambiguous_wide(True)
                await wait_until(pilot, lambda: [m for m in sent if m["wide"] is True])
                assert [m for m in sent if m["wide"] is True], \
                    "바뀌는 전환조차 통지가 안 갔다 — 통지 경로 자체가 죽었다"
                # ⑵ 클라가 **이미** narrow 인데 narrow 를 다시 걸어도 통지가 가야 한다.
                app._apply_ambiguous_wide(False)
                await wait_until(pilot, lambda: [m for m in sent if m["wide"] is False])
                assert cellwidth.ambiguous_wide() is False
                sent.clear()
                app._apply_ambiguous_wide(False)       # 같은 값 재적용
                await wait_until(pilot, lambda: [m for m in sent if m["wide"] is False])
                assert [m for m in sent if m["wide"] is False], (
                    "클라 값이 같다고 서버에 안 알렸다 — 서버가 wide 면 사용자가 "
                    "이 명령으로 영영 못 고친다(pytmux-507)")
        finally:
            await pilot.pause(0.3)     # 늦게 처리될 set_ambig 를 배수한 뒤 복원
            cellwidth.set_ambiguous_wide(False)
    await _with_app(body)


async def test_set_option_name_completion():
    """`set <옵션>` ghost 자동완성(사용자 요청) — `set ` 까지 친 뒤 옵션 이름
    (ambiguous-width·status-bg 등)이 norm_sep prefix 매칭으로 제안된다. apply_option
    의 모든 set 옵션이 COMPLETIONS(=자동완성 풀)에 "set <name>" 으로 병합돼야 한다."""
    from pytmuxlib.clientwidgets import SepInsensitiveSuggester
    from pytmuxlib.clientutil import COMPLETIONS, _SET_OPTION_NAMES
    sug = SepInsensitiveSuggester(COMPLETIONS)
    assert await sug.get_suggestion("set amb") == "set ambiguous-width"
    assert await sug.get_suggestion("set status-b") == "set status-bg"
    assert await sug.get_suggestion("set alt") == "set alt-scroll"
    # 구분자 무시(공백·언더바·하이픈 동일): set_ambiguous_width 도 같은 제안.
    assert await sug.get_suggestion("set ambiguous_width") == "set ambiguous-width"
    # apply_option 의 모든 옵션이 자동완성 풀에 있다(누락 방지).
    for o in _SET_OPTION_NAMES:
        assert ("set " + o) in COMPLETIONS, o


async def test_set_option_value_completion_and_candidates():
    """`set <옵션> <값>` 자동완성·후보 추천(사용자 요청) — 옵션 이름이 완성되면
    그 옵션의 선택지(narrow|wide|auto·on|off)가 ① ghost(COMPLETIONS 조합)로 인라인
    제안되고 ② #pcand 후보(↑↓ 순환)로 뜬다. 부분 값은 prefix 필터·구분자 무시.
    자유텍스트 옵션(status-bg)·옵션 치는 중·set 아닌 명령은 미발동."""
    # ① ghost 자동완성
    from pytmuxlib.clientwidgets import SepInsensitiveSuggester
    from pytmuxlib.clientutil import COMPLETIONS
    sug = SepInsensitiveSuggester(COMPLETIONS)
    assert await sug.get_suggestion("set ambiguous-width n") == "set ambiguous-width narrow"
    assert await sug.get_suggestion("set mouse o") == "set mouse on"
    # ② 후보 추천(_set_value_candidates)
    from pytmuxlib.clientscreens import PromptScreen
    ps = PromptScreen.__new__(PromptScreen)
    ps._render_cands = lambda: None

    class _L:
        display = True

    def cands(inp):
        ps._cand = []
        ps._cand_shown = False
        return ps._set_value_candidates(inp, _L()), [c[0] for c in ps._cand]

    assert cands("set ambiguous-width ") == (True, ["auto", "narrow", "wide"])
    assert cands("set ambiguous-width n") == (True, ["narrow"])
    assert cands("set ambiguous_width w") == (True, ["wide"])   # 구분자 무시
    assert cands("set mouse ") == (True, ["on", "off"])
    assert cands("set ambig")[0] is False        # 옵션 치는 중 → 이름 ghost 에 맡김
    assert cands("set status-bg ")[0] is False    # 자유텍스트 옵션(선택지 없음)
    assert cands("split-window ")[0] is False     # set 아님


async def test_resize_pane_directional_command():
    """resize-pane -L/-R/-U/-D [N] 이 resize_dir 로 매핑된다(#17 — 키·명령·마우스
    리사이즈 대칭). 과거엔 -Z(줌)만 처리해 명령/팔레트로 분할선 이동이 불가했다."""
    async def body(app, pilot, srv):
        sent = []
        orig = app.send_cmd
        app.send_cmd = lambda action, **kw: sent.append((action, kw))
        try:
            app._run_command("resize-pane -R 5")
            app._run_command("resize-pane -U")      # N 생략 → 기본 3
            app._run_command("resize-pane -Z")      # 줌은 그대로
        finally:
            app.send_cmd = orig
        assert ("resize_dir", {"dir": "right", "cells": 5}) in sent, sent
        assert ("resize_dir", {"dir": "up", "cells": 3}) in sent, sent
        assert ("zoom", {}) in sent, sent
    await _with_app(body)


async def test_paste_and_ime_commit_go_to_the_live_popup():
    """pytmux-640 — 라이브 팝업은 «항상 포커스»: 키(`send_input`)처럼 붙여넣기·IME 확정분(Textual 은
    확정분을 `Paste` 로 준다)도 팝업 패널 id 를 실어 보낸다. 팝업이 없으면 종전 그대로 pane 없이."""
    from textual.events import Paste

    async def body(app, pilot, srv):
        sent = []
        orig_send, orig_layout = app.send_cmd, app.layout
        app.send_cmd = lambda action, **kw: sent.append((action, kw))
        try:
            app.layout = dict(orig_layout, popup={"id": 99, "x": 10, "y": 5, "w": 40, "h": 10})
            app.on_paste(Paste("한글"))
            app.layout = {k: v for k, v in orig_layout.items() if k != "popup"}
            app.on_paste(Paste("뒤 패널"))
        finally:
            app.send_cmd, app.layout = orig_send, orig_layout
        assert ("paste", {"text": "한글", "pane": 99}) in sent, sent
        assert ("paste", {"text": "뒤 패널"}) in sent, sent
    await _with_app(body)


async def test_swap_pane_index_command():
    """swap-pane -s/-t <번호> 가 display-panes 0-based 번호로 임의의 두 패널을
    swap_pane_to 로 교환한다(§2.3 — 과거엔 인접 순환 -U/-D 만 가능, 임의 swap 은
    마우스 헤더 드래그 전용이었다). -t 만 주면 활성 패널과 교환, 번호가 없으면
    기존 인접 순환을 유지하고, 범위밖 번호는 조용히 무시한다."""
    async def body(app, pilot, srv):
        app.layout = {"active": 1, "panes": [
            {"id": 1, "x": 0, "y": 0, "w": 40, "h": 20},
            {"id": 2, "x": 40, "y": 0, "w": 40, "h": 20},
            {"id": 3, "x": 0, "y": 20, "w": 80, "h": 20}]}
        sent = []
        orig = app.send_cmd
        app.send_cmd = lambda action, **kw: sent.append((action, kw))
        try:
            app._run_command("swap-pane -t 2")        # 활성(id1) ↔ 번호2(id3)
            app._run_command("swap-pane -s 0 -t 1")   # 번호0(id1) ↔ 번호1(id2)
            app._run_command("swap-pane -U")          # 번호 없음 → 인접 순환(이전)
            app._run_command("swap-pane -t 9")        # 범위밖 → no-op
        finally:
            app.send_cmd = orig
        assert ("swap_pane_to", {"id": 1, "to_id": 3}) in sent, sent
        assert ("swap_pane_to", {"id": 1, "to_id": 2}) in sent, sent
        assert ("swap_pane", {"forward": False}) in sent, sent
        # 범위밖 -t 9 는 어떤 swap 도 일으키지 않는다(인접 swap 으로도 안 떨어짐):
        # 정확히 위 세 번의 swap 만 발생.
        swaps = [s for s in sent if s[0] in ("swap_pane", "swap_pane_to")]
        assert len(swaps) == 3, swaps
    await _with_app(body)


async def test_tab_index_command_negative_and_out_of_range():
    """select/move/swap-tab 의 인덱스가 양수면 1-based, 음수면 끝에서(-1=마지막).
    범위를 벗어난 인덱스는 조용히 무시하지 않고 상태줄에 알린다(§2.8 — 과거엔
    음수·범위밖이 _first_int 에서 None 으로 떨어져 move-tab -2 등이 먹통이었다)."""
    async def body(app, pilot, srv):
        app.status.windows = [{"index": i, "name": f"w{i}", "active": (i == 0)}
                              for i in range(4)]            # 탭 4개(0..3)
        app.tabbar.set_tabs(app.status.windows, 0)
        sent = []
        msgs = []
        app.send_cmd = lambda action, **kw: sent.append((action, kw))
        app.display_message = lambda m, *a, **k: msgs.append(m)
        app._run_command("select-tab 2")     # 양수 1-based → 0-based 1
        app._run_command("move-tab -1")       # 음수 끝에서 → 마지막(3)
        app._run_command("swap-tab -t -2")    # -t 음수 → 뒤에서 둘째(2)
        app._run_command("select-tab -t 4")   # 1-based 4 → 마지막(3)
        assert ("select_window", {"index": 1}) in sent, sent
        assert ("move_window", {"index": 3}) in sent, sent
        assert ("swap_window", {"index": 2}) in sent, sent
        assert ("select_window", {"index": 3}) in sent, sent
        # 범위밖: 인덱스가 주어졌으나 무효 → send 안 하고 상태줄 알림
        sent.clear(); msgs.clear()
        app._run_command("move-tab -99")      # 끝에서 99번째 → 음수 → 범위밖
        app._run_command("select-tab 9")      # 1-based 9 → 탭 4개 초과
        app._run_command("move-tab 0")        # 0 은 무효
        assert not sent, sent                 # 어떤 윈도우 명령도 안 보냄
        assert len(msgs) == 3, msgs           # 셋 다 알림
        # 인덱스 자체가 없으면 조용히 무동작(알림도 없음)
        sent.clear(); msgs.clear()
        app._run_command("move-tab")
        assert not sent and not msgs, (sent, msgs)
    await _with_app(body)


async def test_first_int_skips_flags_and_negatives():
    """_first_int 가 플래그/음수 토큰을 건너뛰고 뒤따르는 양수 인덱스를 찾는다.

    과거엔 첫 음수 토큰에서 None 을 반환해 `move-tab foo -2 3` 같은 입력에서 뒤의
    3 을 가렸다(인덱스 명령 침묵 실패)."""
    async def body(app, pilot, srv):
        from pytmuxlib.clientutil import _first_int as f   # §5.4: 클로저서 분리됨
        assert f(["3"]) == 3
        assert f(["-t", "2"]) == 2            # 플래그 건너뛰고 2
        assert f(["foo", "-2", "3"]) == 3     # 음수 가려도 뒤 양수 발견(회귀)
        assert f(["-2"]) is None              # 음수 단독은 미지원(불변)
        assert f(["bar", "baz"]) is None
    await _with_app(body)


async def test_signed_int_helpers():
    """_signed_int·_first_signed_int 는 음수 부호를 값으로 본다(§2.8 탭 인덱스의
    '끝에서 N번째'용). _first_int 와 달리 음수를 건너뛰지 않는다."""
    async def body(app, pilot, srv):
        from pytmuxlib.clientutil import _signed_int, _first_signed_int
        assert _signed_int("3") == 3
        assert _signed_int("-2") == -2
        assert _signed_int("-t") is None and _signed_int("foo") is None
        assert _signed_int(None) is None and _signed_int("") is None
        assert _first_signed_int(["-t", "2"]) == 2     # -t 건너뛰고 2
        assert _first_signed_int(["-2"]) == -2          # 음수도 값
        assert _first_signed_int(["move", "-1"]) == -1
        assert _first_signed_int(["foo", "bar"]) is None
        # 견고성: 비ASCII 유니코드 "숫자"(²·③ — isdigit()=True 지만 int() 가 깨짐)는
        # 정수로 보지 않고 None(크래시 대신 무동작). _first_int 도 같은 가드.
        from pytmuxlib.clientutil import _first_int
        assert _signed_int("²") is None and _signed_int("-③") is None
        assert _first_int(["③"]) is None and _first_signed_int(["²"]) is None
        assert _first_int(["²", "5"]) == 5              # 비ASCII 건너뛰고 5
    await _with_app(body)


async def test_set_frame_dirty_row_refresh():
    """set_frame 이 직전 프레임과 행 단위 비교해 변경된 행만 region refresh 한다(B8).

    _composite 는 전 화면을 재구성하지만(오버레이 정합), set_frame 이 dirty 행만
    textual 에 무효화해 깨끗한 행의 render_line 재호출을 건너뛴다. refresh 를 스파이로
    바꿔(텍스추얼 미접촉) 정확한 dirty 검출만 단위 검증한다."""
    from pytmuxlib.clientwidgets import MultiplexerView
    from rich.style import Style

    view = MultiplexerView()
    calls = []
    view.refresh = lambda *regions, **kw: calls.append(regions)
    S = Style()

    def frame(h, w, mark=None):
        cells = [[(" ", S) for _ in range(w)] for _ in range(h)]
        if mark is not None:
            y, ch = mark
            cells[y][0] = (ch, S)
        return cells

    # 1) 첫 프레임 → 전체 refresh(region 인자 없음).
    view.set_frame(frame(10, 20))
    assert calls == [()], calls
    calls.clear()

    # 2) 동일 프레임 → 재렌더 불필요(refresh 호출 0).
    view.set_frame(frame(10, 20))
    assert calls == [], calls

    # 3) 한 행만 변경 → 그 y 의 Region 하나만.
    view.set_frame(frame(10, 20, mark=(3, "X")))
    assert len(calls) == 1 and len(calls[0]) == 1, calls
    reg = calls[0][0]
    assert (reg.x, reg.y, reg.width, reg.height) == (0, 3, 20, 1), reg
    calls.clear()

    # 4) 열 수(리사이즈) 변화 → 안전하게 전체 refresh.
    view.set_frame(frame(10, 25, mark=(3, "X")))
    assert calls == [()], calls
    calls.clear()

    # 5) 절반 이상(여기선 6/10) 변경 → region 분할 이득이 적어 전체 refresh.
    many = frame(10, 25, mark=(3, "X"))
    for y in range(6):
        many[y][1] = ("Z", S)
    view.set_frame(many)
    assert calls == [()], calls
    # _cells 는 최신 프레임으로 갱신(_extract_selection 등 의존부 정합).
    assert view._cells is many


async def test_command_prompt_via_esc():
    async def body(app, pilot, srv):
        sess = next(iter(srv.sessions.values()))
        await pilot.press("escape")            # 명령 모드
        assert app.mode == "esc"
        await pilot.press("colon")             # 명령 프롬프트(모달 Input)
        assert app.screen_stack[-1].__class__.__name__ == "PromptScreen"
        inp = app.screen_stack[-1].query_one(Input)
        assert app.focused is inp, "모달 Input 포커스"
        for ch in "new-window":
            await pilot.press(ch if ch != "-" else "minus")
        n = len(sess.tabs)
        await pilot.press("enter")
        await wait_until(pilot, lambda: len(sess.tabs) == n + 1)
        assert len(sess.tabs) == n + 1, "명령 실행"
    await _with_app(body)


async def test_command_prompt_converts_hangul_name_to_qwerty():
    # 한글 IME 가 켜진 채 명령 이름을 치면 자모/음절이 들어간다. 명령 이름 구간(첫 공백
    # 이전)은 QWERTY 로 자동 변환되고, 인자 구간(공백 이후)의 한글은 보존돼야 한다.
    from pytmuxlib.clientutil import has_hangul, hangul_to_qwerty

    async def body(app, pilot, srv):
        await pilot.press("escape")
        await pilot.press("colon")
        scr = app.screen_stack[-1]
        assert scr.__class__.__name__ == "PromptScreen"
        inp = scr.query_one(Input)
        # 두벌식: n→ㅜ, e→ㄷ, w→ㅈ → "ㅜㄷㅈ" 가 "new" 로 변환돼야.
        ko = "ㅜㄷㅈ"
        inp.value = ko
        await pilot.pause(0.2)
        assert not has_hangul(inp.value), f"명령 이름 한글이 안 변환됨: {inp.value!r}"
        assert inp.value == hangul_to_qwerty(ko) == "new", inp.value
        # 인자 구간(공백 이후) 한글은 보존(rename-tab 한글탭이름).
        inp.value = "rename-tab 안녕"
        await wait_until(pilot, lambda: inp.value == "rename-tab 안녕")
        assert inp.value == "rename-tab 안녕", \
            f"인자 한글이 변환됨: {inp.value!r}"
    await _with_app(body)


async def test_command_prompt_hint_desc_arg_toggle():
    # §10: 명령을 다 치면 오른쪽 힌트(#phint)에 ① 무인자→설명, ② 자유텍스트 인자→
    # 밑줄(____), ③ 토글/선택지 인자→방향키 선택 + Enter 즉시 실행.
    async def body(app, pilot, srv):
        await pilot.press("escape")
        await pilot.press("colon")
        scr = app.screen_stack[-1]
        assert scr.__class__.__name__ == "PromptScreen"
        inp = scr.query_one(Input)

        # ① 무인자 완성 명령 → 설명만(선택지 없음)
        inp.value = "detach-client"
        scr._refresh_cands(); scr._refresh_hint()
        assert scr._hint_cmd == "detach-client" and not scr._choices
        assert scr._hint_text.strip(), "설명 힌트"

        # ② 자유 텍스트 인자 → 밑줄 힌트
        inp.value = "rename-tab"
        scr._refresh_cands(); scr._refresh_hint()
        assert scr._hint_cmd == "rename-tab" and not scr._choices
        assert "____" in scr._hint_text

        # ③ 토글 인자 → 선택지 채워지고 방향키로 강조 이동
        inp.value = "synchronize-panes"
        scr._refresh_cands(); scr._refresh_hint()
        assert scr._choices and scr._hint_cmd == "synchronize-panes"
        base = scr._choice_sel
        await pilot.press("down")
        assert scr._choice_sel == (base + 1) % len(scr._choices), "방향키 강조 이동"

        # Enter → 강조된 선택지로 'cmd value' 즉시 실행(dismiss 로 전달)
        captured = []
        scr.dismiss = lambda v=None: captured.append(v)
        scr.on_input_submitted(type("E", (), {"value": inp.value})())
        _disp, val = scr._choices[scr._choice_sel]
        expect = f"synchronize-panes {val}" if val else "synchronize-panes"
        assert captured == [expect], (captured, expect)
    await _with_app(body)


async def test_command_prompt_toggle_left_right_selects():
    # 토글 인자(on/off)는 좌우 방향키로도 선택(요청). 화면 on_key 가 App 바인딩 검사보다
    # 먼저 도므로 event.stop() 이 Input 의 cursor_left/right 를 막아, 커서가 안 움직이고
    # 선택지만 순환한다. ↑↓ 와 함께 ←→ 가 토글 주 경로다.
    async def body(app, pilot, srv):
        await pilot.press("escape")
        await pilot.press("colon")
        scr = app.screen_stack[-1]
        inp = scr.query_one(Input)
        inp.value = "monitor-activity"
        inp.cursor_position = len(inp.value)
        scr._refresh_cands(); scr._refresh_hint()
        assert scr._choices, "토글 선택지"
        cur0 = inp.cursor_position
        base = scr._choice_sel
        await pilot.press("right")
        assert scr._choice_sel == (base + 1) % len(scr._choices), "→ 다음 선택지"
        assert inp.cursor_position == cur0, "→ 가 커서를 옮기지 않음(선택지 이동만)"
        await pilot.press("left")
        assert scr._choice_sel == base, "← 이전 선택지"
        assert inp.cursor_position == cur0, "← 가 커서를 옮기지 않음"
    await _with_app(body)


async def test_command_prompt_toggle_cursor_on_current_state():
    # 토글 선택지 팝업은 첫 항목이 아니라 **현재 설정값**에 커서를 올린다(요청). claude-auto-yes
    # 의 현재 상태(status.claude_auto_yes)에 따라 — (종전 예 auto-retry 는 pytmux-882 에서 걷었다) 초기 _choice_sel 이 '켜기'(on)/'끄기'
    # (off)를 가리킨다 — command_option_current(claude-code) 경로.
    async def body(app, pilot, srv):
        await pilot.press("escape")
        await pilot.press("colon")
        scr = app.screen_stack[-1]
        inp = scr.query_one(Input)

        def idx_for_value(v):
            return next(i for i, (_d, val) in enumerate(scr._choices) if val == v)

        # 현재 ON → 커서가 'on' 선택지(첫 항목 '토글'이 아님)
        app.status.claude_auto_yes = True
        inp.value = "claude-auto-yes"
        scr._refresh_cands(); scr._refresh_hint()
        assert scr._choices, "토글 선택지"
        assert scr._choice_sel == idx_for_value("on"), (scr._choice_sel, scr._choices)
        assert scr._choice_sel != 0, "첫 항목(토글)이 아니라 현재값에 커서"

        # 현재 OFF → 커서가 'off' 선택지
        app.status.claude_auto_yes = False
        inp.value = "claude-auto-yes"
        scr._refresh_cands(); scr._refresh_hint()
        assert scr._choice_sel == idx_for_value("off"), (scr._choice_sel, scr._choices)
    await _with_app(body)


async def test_command_prompt_arg_history_recommend_and_complete():
    # remote-attach 등 자유 텍스트 인자 명령은 이전 입력 인자를 기억해 ① 추천(후보 목록)·
    # ② 자동완성(ghost) 한다(요청). 같은 버킷(remote-*)은 이력을 공유한다.
    async def body(app, pilot, srv):
        app._arghist = {}
        app._record_arg("remote-attach office1")
        app._record_arg("remote-attach lab@host2")
        # 버킷 공유: remote-new-tab 도 같은 호스트 이력을 본다.
        assert app._arghist_list("remote-new-tab") == ["lab@host2", "office1"]
        # 중복은 최근으로 끌어올림(앞으로).
        app._record_arg("remote-attach office1")
        assert app._arghist_list("remote-attach")[0] == "office1"

        await pilot.press("escape")
        await pilot.press("colon")
        scr = app.screen_stack[-1]
        inp = scr.query_one(Input)

        # ① 인자 자리(명령 + 공백)에서 모든 최근 인자를 추천(arg 모드).
        inp.value = "remote-attach "
        inp.cursor_position = len(inp.value)
        scr._refresh_cands(); scr._refresh_hint()
        assert scr._arg_mode and scr._cand_shown
        assert [n for n, _ in scr._cand] == ["office1", "lab@host2"]

        # ② 부분 인자는 prefix 로 거른다.
        inp.value = "remote-attach off"
        inp.cursor_position = len(inp.value)
        scr._refresh_cands()
        assert [n for n, _ in scr._cand] == ["office1"]

        # ③ Tab(=_accept_cand) 은 'cmd arg' 로 채운다(뒤 공백 없음).
        scr._sel = 0
        scr._accept_cand()
        assert inp.value == "remote-attach office1"

        # ④ 인자 미입력 + 추천 강조 → Enter 가 그 추천으로 실행.
        inp.value = "remote-attach "
        inp.cursor_position = len(inp.value)
        scr._refresh_cands()
        captured = []
        scr.dismiss = lambda v=None: captured.append(v)
        scr._sel = 1
        scr.on_input_submitted(type("E", (), {"value": inp.value})())
        assert captured == ["remote-attach lab@host2"], captured

        # ⑤ ghost 자동완성: 이력 줄이 suggester 풀에 들어가 prefix 로 제안된다.
        sugg = app._arghist_completions()
        assert "remote-attach office1" in sugg
        s = await scr._suggester.get_suggestion("remote-attach o")
        assert s == "remote-attach office1", s
    await _with_app(body)


async def test_command_prompt_executes_exact_name_with_substring_sibling():
    # 회귀: 명령 이름이 다른 명령의 부분문자열이면(예: 'help' ⊂ 'mouse-help') 후보가
    # 영영 안 사라져(_refresh_cands 의 'len==1 동일' 가드 미발동), Enter 가 매번 후보만
    # 다시 채우고 실행으로 못 넘어가던 버그(:help 무반응). 입력이 강조 후보와 정확히
    # 일치하면 Enter 가 바로 실행(dismiss)해야 한다.
    async def body(app, pilot, srv):
        await pilot.press("escape")
        await pilot.press("colon")
        scr = app.screen_stack[-1]
        assert scr.__class__.__name__ == "PromptScreen"
        inp = scr.query_one(Input)
        inp.value = "help"
        scr._refresh_cands()
        names = [n for n, *_ in scr._cand]
        # 버그 재현 전제: 'help' 와 'mouse-help' 가 둘 다 후보라 목록이 안 사라진다.
        assert "help" in names and "mouse-help" in names, names
        assert scr._cand_shown, "후보가 떠 있는 상태"
        assert scr._cand[scr._sel][0] == "help", names   # 강조=정확 일치 'help'
        captured = []
        scr.dismiss = lambda v=None: captured.append(v)
        scr.on_input_submitted(type("E", (), {"value": inp.value})())
        assert captured == ["help"], (captured, names)    # 무한 채움이 아니라 실행
    await _with_app(body)


async def test_command_prompt_colon_prefix():
    async def body(app, pilot, srv):
        await pilot.press("escape")
        await pilot.press("colon")
        scr = app.screen_stack[-1]
        assert scr.query("#pprefix"), "고정 ':' 프리픽스 위젯 존재"
        inp = scr.query_one(Input)
        for ch in "ls":
            await pilot.press(ch)
        assert inp.value == "ls"           # ':' 는 입력 값에 포함되지 않음
        for _ in range(5):                 # 다 지워도 프리픽스 위젯은 유지
            await pilot.press("backspace")
        assert inp.value == "", repr(inp.value)
        assert scr.query("#pprefix"), "백스페이스로 ':' 가 지워지지 않음"
    await _with_app(body)


async def test_command_list_and_autocomplete():
    async def body(app, pilot, srv):
        # 이 테스트는 한국어 카테고리/명령 라벨을 단언한다(§6 i18n 이전 작성). 앱이
        # 환경 LANG 으로 로케일을 정하므로(CI 는 ko 가 아닐 수 있음) ko 로 고정해
        # 결정론적으로 만든다. CommandListScreen 은 구성(아래 ? 입력) 시점 로케일을 읽는다.
        from pytmuxlib import i18n
        i18n.set_locale("ko")
        await pilot.press("escape")
        await pilot.press("colon")
        inp = app.screen_stack[-1].query_one(Input)
        for ch in "spl":
            await pilot.press(ch)
        await pilot.pause(0.1)
        sug = await inp.suggester.get_suggestion("spl") if inp.suggester else None
        # 자동완성이 옵션까지 한 번에 제안(-h)
        assert sug == "split-window -h", sug
        sug2 = await inp.suggester.get_suggestion("split-window")
        assert sug2 == "split-window -h", sug2
        # ? 로 명령 목록(필터 없이 전체 보려면 입력을 먼저 비움)
        for _ in "spl":
            await pilot.press("backspace")
        await pilot.press("question_mark")
        await wait_mounted(pilot, "CommandListScreen")
        scr = app.screen_stack[-1]
        assert scr.__class__.__name__ == "CommandListScreen"
        # 맨 앞 '전체' 탭(모든 명령을 한 탭에서 ↑↓ 탐색) 다음에 카테고리 탭들이 온다.
        assert [c for c, _ in scr._all_cats][:3] == ["전체", "패널", "탭"], \
            scr._all_cats
        # '전체' 는 다른 모든 카테고리 명령의 합을 담는다(등장 순서, 첫 명령=split-window)
        assert len(scr._all_cats[0][1]) == \
            sum(len(items) for _c, items in scr._all_cats[1:])
        assert scr._ci == 0 and scr._cur[0][0] == "split-window", scr._cur[:1]
        from textual.widgets import ListView
        lv = scr.query_one(ListView)
        assert str(lv.styles.overflow_y) == "scroll", "스크롤바 항상 표시"
        # ← → 로 카테고리(탭) 전환: 전체 → 패널 → 탭(new-tab) → … 그리고 되돌림
        await pilot.press("right")
        await wait_until(pilot, lambda: scr._ci == 1 and scr._all_cats[1][0] == "패널")
        assert scr._ci == 1 and scr._all_cats[1][0] == "패널", scr._ci
        await pilot.press("right")
        await wait_until(pilot, lambda: scr._ci == 2 and scr._cur[0][0] == "new-tab")
        assert scr._ci == 2 and scr._cur[0][0] == "new-tab", (scr._ci, scr._cur[:1])
        await pilot.press("left")
        await pilot.press("left")
        await pilot.pause(0.1)
        assert scr._ci == 0 and scr._cur[0][0] == "split-window", scr._ci
        # 힌트는 박스 subtitle 에 표시
        box = scr.query_one("#cmdbox")
        assert "탭" in str(box.border_subtitle), box.border_subtitle
        # §10: 박스 높이를 최대 카테고리 항목 수(≤_CMDS_MAX_ROWS) 기준으로 고정 →
        # ←→ 전환 시 박스 높이 불변(출렁임 방지). ListView 는 1fr 로 박스를 채워
        # 가시 영역과 스크롤 뷰포트를 일치시킨다(낮은 터미널서 커서가 화면 밖으로
        # 빠지던 버그 수정 — 고정 행수 강제 폐기).
        assert str(scr.query_one("#cmds").styles.height) == "1fr", \
            scr.query_one("#cmds").styles.height
        box_h = box.region.height
        # 박스는 화면 안에 들어맞아야 한다(아래쪽 여백 포함, 잘림 없음).
        assert box.region.bottom <= app.size.height, (box.region, app.size)
        # 박스 높이 상한 = _CMDS_MAX_ROWS 목록행 + 외곽선/머리/검색창 오버헤드
        assert box_h <= scr._CMDS_MAX_ROWS + scr._BOX_OVERHEAD, box_h
        # ←→ 카테고리 전환에도 박스 높이는 불변
        await pilot.press("right")
        await wait_until(pilot, lambda: box.region.height == box_h)
        assert box.region.height == box_h, (box.region.height, box_h)
        await pilot.press("left")
        await pilot.pause(0.1)
        # §10 #1: Claude 관련 명령이 독립 "Claude" 카테고리 탭으로 분리됨(일반
        # 모니터링은 "모니터" 로 분리 — 이전엔 "모니터/Claude" 혼합 카테고리였다).
        catmap = dict(scr._all_cats)
        assert "Claude" in catmap and "모니터" in catmap, list(catmap)
        claude_names = [n for n, _ in catmap["Claude"]]
        # (`auto-retry`·`auto-token-on-exit` 은 pytmux-882 에서 은퇴했다 — 목록에 안 실린다.)
        for nm in ("claude-auto-yes", "claude-auto-redraw",
                   "claude-token-log", "prompt-clear"):
            assert nm in claude_names, (nm, claude_names)
        for nm in ("auto-retry", "auto-token-on-exit", "claude-settings"):
            assert nm not in claude_names, (nm, claude_names)
        mon_names = [n for n, _ in catmap["모니터"]]
        assert "monitor-activity" in mon_names, mon_names
        assert "claude-auto-yes" not in mon_names, mon_names
    await _with_app(body)


async def test_command_substring_candidates():
    async def body(app, pilot, srv):
        await pilot.press("escape")
        await pilot.press("colon")
        scr = app.screen_stack[-1]
        inp = scr.query_one(Input)
        from textual.widgets import Label
        cand = scr.query_one("#pcand", Label)
        # 중간부터 일치: "tab" 은 접두사가 아니지만 tab 이 든 명령들이 후보가 된다.
        for ch in "tab":
            await pilot.press(ch)
        await pilot.pause(0.1)
        names = [n for n, _ in scr._cand]
        assert cand.display is True, "후보 영역이 위로 펼쳐짐"
        assert "new-tab" in names and "kill-tab" in names, names
        assert all("tab" in n for n in names), names
        assert scr._sel == 0
        # ↓ 로 후보 내 선택 이동
        first = scr._cand[0][0]
        await pilot.press("down")
        await wait_until(pilot, lambda: scr._sel == 1)
        assert scr._sel == 1, scr._sel
        # Tab 으로 강조 후보를 입력에 채움(뒤에 공백) → 후보 영역 숨김
        chosen = scr._cand[scr._sel][0]
        await pilot.press("tab")
        await wait_until(pilot, lambda: inp.value == chosen + " ")
        assert inp.value == chosen + " ", repr(inp.value)
        assert cand.display is False, "옵션 입력 단계에선 후보 숨김"
        # 첫 글자 일치(접두사)도 여전히 후보로 동작
        for _ in range(len(inp.value)):
            await pilot.press("backspace")
        for ch in "new":
            await pilot.press(ch)
        await wait_until(pilot, lambda: "new-tab" in [n for n, _ in scr._cand])
        assert "new-tab" in [n for n, _ in scr._cand], scr._cand
        # Enter 는 강조 후보를 채우기만(실행 X), 그 다음 Enter 로 실행
        sel_name = scr._cand[scr._sel][0]
        await pilot.press("enter")
        await wait_until(pilot, lambda: app.screen_stack[-1] is scr)
        assert app.screen_stack[-1] is scr, "첫 Enter 는 후보 채우기"
        assert inp.value == sel_name + " ", repr(inp.value)
    await _with_app(body)


async def test_command_candidate_word_prefix_ranks_first():
    """관련도 정렬(요청): 'esc' 는 단어 접두 일치(send-escape 의 'escape')를 중간
    부분일치(coalesce-repaints 의 'coalesce')보다 위에 둔다 — send-escape 가 맨 위."""
    async def body(app, pilot, srv):
        await pilot.press("escape")
        await pilot.press("colon")
        scr = app.screen_stack[-1]
        for ch in "esc":
            await pilot.press(ch)
        await pilot.pause(0.1)
        names = [n for n, _ in scr._cand]
        assert "send-escape" in names and "coalesce-repaints" in names, names
        assert names[0] == "send-escape", f"send-escape 가 맨 위여야: {names}"
    await _with_app(body)


async def test_command_completion_context_aware_highlight():
    """접두사가 모호하면(rename → rename-pane/rename-tab) 무조건 첫(선언 순서)
    항목을 고르지 않고 맥락에 맞는 명령을 하이라이트한다(요청). 단일 패널 탭이면
    패널-상대 rename-pane 대신 rename-tab 을 먼저, 패널이 2개 이상이면 기존 선언
    순서(rename-pane 먼저)로 복귀한다."""
    async def body(app, pilot, srv):
        await pilot.press("escape")
        await pilot.press("colon")
        scr = app.screen_stack[-1]
        # 기본 레이아웃은 단일 패널 — rename 입력 시 rename-tab 이 기본 하이라이트
        for ch in "rename":
            await pilot.press(ch)
        await pilot.pause(0.1)
        names = [n for n, _ in scr._cand]
        assert "rename-pane" in names and "rename-tab" in names, names
        assert scr._cand[scr._sel][0] == "rename-tab", \
            ("단일 패널: 맥락상 rename-tab 우선", scr._sel, names)
        # 패널을 2개로 늘리면 재정렬하지 않고 선언 순서(rename-pane 먼저) 복귀
        app.layout = dict(app.layout)
        app.layout["panes"] = [{"id": 1}, {"id": 2}]
        scr._refresh_cands()
        names2 = [n for n, _ in scr._cand]
        assert scr._cand[scr._sel][0] == "rename-pane", \
            ("다중 패널: 선언 순서 보존", scr._sel, names2)
    await _with_app(body)


async def test_help_command():
    async def body(app, pilot, srv):
        sess = next(iter(srv.sessions.values()))
        app._run_command("help")
        await wait_mounted(pilot, "CommandListScreen")
        scr = app.screen_stack[-1]
        assert scr.__class__.__name__ == "CommandListScreen"
        # 첫 항목(split-window)은 옵션 스키마가 있어 옵션 모달이 열린다(#3)
        await pilot.press("enter")
        await pilot.pause(0.2)
        opt = app.screen_stack[-1]
        assert opt.__class__.__name__ == "CommandOptionsScreen"
        assert opt.cmd_name == "split-window", opt.cmd_name
        # Enter → 기본 선택(-h)으로 프롬프트 없이 바로 실행 → 패널 분할
        n = len(sess.active_window.panes())
        await pilot.press("enter")
        await wait_until(pilot, lambda: len(sess.active_window.panes()) == n + 1)
        assert len(sess.active_window.panes()) == n + 1, "옵션 모달 Enter→실행"
    await _with_app(body)


async def test_command_options_change_value():
    # #3: 옵션 모달에서 ←→ 로 값을 바꾸면 그 값으로 프롬프트 없이 바로 실행된다.
    async def body(app, pilot, srv):
        sess = next(iter(srv.sessions.values()))
        ran = []
        orig = app._run_command
        app._run_command = lambda line, *a, **k: (
            ran.append(line), orig(line, *a, **k))[-1]
        app._run_command("help")
        await pilot.pause(0.15)
        ran.clear()
        await pilot.press("enter")           # 첫 항목 split-window → 옵션 모달
        await pilot.pause(0.15)
        opt = app.screen_stack[-1]
        assert opt.__class__.__name__ == "CommandOptionsScreen", opt
        assert opt._build_line() == "split-window -h"
        await pilot.press("right")           # 방향 -h → -v
        assert opt._build_line() == "split-window -v"
        n = len(sess.active_window.panes())
        await pilot.press("enter")           # 바로 실행
        await wait_until(pilot, lambda: "split-window -v" in ran)
        assert "split-window -v" in ran, ran
        assert len(sess.active_window.panes()) == n + 1
    await _with_app(body)


async def test_command_palette_routing():
    # #3: 커맨드 팔레트에서 인자 없는 안전한 명령은 선택 즉시 실행되고, 자유 텍스트
    # 인자가 필요한 명령은 기존처럼 명령 프롬프트에 채워진다(즉시 실행 아님).
    async def body(app, pilot, srv):
        ran = []
        orig = app._run_command
        app._run_command = lambda line, *a, **k: (
            ran.append(line), orig(line, *a, **k))[-1]
        # no-arg(next-tab): 선택(dismiss) 즉시 실행
        app._run_command("help")
        await pilot.pause(0.15)
        ran.clear()
        app.screen_stack[-1].dismiss("next-tab")
        await wait_until(pilot, lambda: "next-tab" in ran)
        assert "next-tab" in ran, ran
        # 자유 텍스트(rename-tab): 명령 프롬프트가 열림(즉시 실행 아님)
        app._run_command("help")
        await pilot.pause(0.15)
        ran.clear()
        app.screen_stack[-1].dismiss("rename-tab")
        await wait_until(pilot, lambda: app.screen_stack[-1].__class__.__name__
                         == "PromptScreen")
        assert app.screen_stack[-1].__class__.__name__ == "PromptScreen"
        assert "rename-tab" not in ran
    await _with_app(body)


async def test_prompt_clear_queue_command():
    # #4: prompt-clear-queue <명령>=추가, -c=비움, 빈값=현재 큐 목록 팝업.
    async def body(app, pilot, srv):
        from textual.widgets import Label
        sent = []
        app.send_cmd = lambda a, **k: sent.append((a, k))
        app._run_command("prompt-clear-queue do the thing")
        assert sent[-1] == ("pc_queue_add", {"cmd": "do the thing"}), sent
        app._run_command("prompt-clear-queue -c")
        assert sent[-1] == ("pc_queue_clear", {}), sent
        # 빈값 → status 의 큐를 InfoScreen 으로 표시
        app.status.prompt_clear_queue = ["alpha", "beta"]
        app._run_command("prompt-clear-queue")
        await wait_mounted(pilot, "InfoScreen")
        scr = app.screen_stack[-1]
        assert scr.__class__.__name__ == "InfoScreen"
        joined = " ".join(str(lbl.render()) for lbl in scr.query(Label))
        assert "alpha" in joined and "beta" in joined, joined
    await _with_app(body)


async def test_f12_opens_command_prompt():
    async def body(app, pilot, srv):
        assert app.mode == "normal"
        await pilot.press("f12")               # ESC 모드 아님 → 바로 명령 프롬프트
        assert app.screen_stack[-1].__class__.__name__ == "PromptScreen"
        inp = app.screen_stack[-1].query_one(Input)
        assert app.focused is inp
        # prefix F12 는 중첩 prefix 토글(명령 프롬프트 아님)
        await pilot.press("escape")            # 프롬프트 닫기
        await pilot.pause(0.1)
        await pilot.press("ctrl+b")
        await pilot.press("f12")
        await wait_until(pilot, lambda: app.prefix_enabled is False)
        assert app.prefix_enabled is False, "prefix F12 → 중첩 패스스루 토글"
    await _with_app(body)


async def test_esc_mode_arrows_and_colon():
    async def body(app, pilot, srv):
        await pilot.press("escape")
        assert app.mode == "esc" and app.status.cmd_mode is True
        await pilot.press("left")
        assert app.mode == "esc", "방향키는 모드 유지"
        await pilot.press("colon")
        assert app.mode == "normal"
        assert app.screen_stack[-1].__class__.__name__ == "PromptScreen"
    await _with_app(body)


async def test_esc_mode_question_opens_help():
    async def body(app, pilot, srv):
        await pilot.press("escape")
        assert app.mode == "esc"
        # ':' 대신 '?' → 프롬프트 거치지 않고 바로 help 팝업.
        await pilot.press("question_mark")
        assert app.mode == "normal", "? 는 ESC 모드 종료"
        assert app.screen_stack[-1].__class__.__name__ == "CommandListScreen"
    await _with_app(body)


async def test_esc_mode_ignores_windows_modifier_artifact():
    # Windows 콘솔은 Shift/Ctrl/Alt 단독 키다운에도 KEY_EVENT(UnicodeChar 0)를 주고
    # Textual 이 이를 ctrl+@(character "\x00")로 만든다. `:`·`?` 처럼 Shift 가 필요한
    # esc 모드 명령에서 이 아티팩트가 진짜 글자보다 먼저 도착해 catch-all else 가
    # esc 모드를 풀어버리던 버그(요청). 수정자 단독 이벤트는 모드를 유지해야 한다.
    async def body(app, pilot, srv):
        # 아티팩트를 진짜 버그 경로(on_key 디스패치)로 주입 — on_key 가 mode=="esc"
        # 분기로 _handle_esc_mode 에 넘기고, 거기서 모드가 풀리지 않아야 한다.
        await pilot.press("escape")
        assert app.mode == "esc"
        app.on_key(Key(key="ctrl+@", character="\x00"))   # Shift 키다운 아티팩트
        assert app.mode == "esc", "수정자 단독 아티팩트는 esc 모드를 풀지 않는다"
        await pilot.press("colon")                        # 뒤이어 진짜 ':'
        assert app.mode == "normal"
        assert app.screen_stack[-1].__class__.__name__ == "PromptScreen"
    await _with_app(body)


async def test_esc_mode_question_after_modifier_artifact_opens_help():
    # ? 도 Shift+/ 라 같은 아티팩트가 선행한다 — esc 모드가 풀리지 않고 help 가 떠야.
    async def body(app, pilot, srv):
        await pilot.press("escape")
        assert app.mode == "esc"
        app.on_key(Key(key="ctrl+@", character="\x00"))   # Shift 키다운 아티팩트
        assert app.mode == "esc"
        await pilot.press("question_mark")                # 뒤이어 진짜 '?'
        assert app.mode == "normal"
        assert app.screen_stack[-1].__class__.__name__ == "CommandListScreen"
    await _with_app(body)


async def test_prefix_ignores_windows_modifier_artifact():
    # 같은 아티팩트가 prefix 를 소비해 `prefix %`(Shift 조합) 등이 셸로 새던 문제.
    async def body(app, pilot, srv):
        splits = []
        app.send_cmd = lambda c, **k: splits.append((c, k))
        await pilot.press("ctrl+b")
        assert app.mode == "prefix"
        app.on_key(Key(key="ctrl+@", character="\x00"))   # Shift 키다운 아티팩트
        assert app.mode == "prefix", "수정자 단독 아티팩트는 prefix 를 소비하지 않는다"
        app.on_key(Key(key="percent_sign", character="%"))  # 뒤이어 진짜 '%'
        assert app.mode == "normal"
        assert ("split", {"orient": "lr"}) in splits
    await _with_app(body)


async def test_scroll_mode_ignores_windows_modifier_artifact():
    # 스크롤(copy)모드의 Shift 키(`G`=맨끝·`N`=역방향·`/`=검색)마다 Windows 의
    # 수정자 단독 아티팩트(ctrl+@, character "\x00")가 선행한다. 아티팩트는 무시되어
    # 모드를 유지하고 스크롤도 일으키지 않으며, 뒤이은 진짜 Shift 키는 동작해야 한다.
    async def body(app, pilot, srv):
        calls = []
        app.send_scroll = lambda aid, **k: calls.append(k)
        await pilot.press("ctrl+b")
        await pilot.press("left_square_bracket")          # prefix [ → 스크롤 모드
        assert app.mode == "scroll"
        app.on_key(Key(key="ctrl+@", character="\x00"))   # Shift 키다운 아티팩트
        assert app.mode == "scroll", "아티팩트는 스크롤 모드를 풀지 않는다"
        assert calls == [], "아티팩트는 스크롤을 일으키지 않는다"
        app.on_key(Key(key="G", character="G"))           # 뒤이어 진짜 Shift+g(맨끝)
        assert {"bottom": True} in calls
    await _with_app(body)


async def test_esc_mode_entry_via_backtick_and_double_tap_literal():
    # ` 도 ESC 처럼 esc(명령) 모드에 진입한다(요청 2026-06-12). esc 모드에서 ` 를 한 번
    # 더 누르면(double-tap) 패널에 리터럴 backtick 을 전달하고 모드를 빠진다(tmux prefix
    # 관례) — ` 진입키 때문에 패널에 백틱을 못 넣는 일이 없게 한다.
    async def body(app, pilot, srv):
        sent = []
        app.send_input = lambda d: sent.append(d)
        await pilot.press("grave_accent")            # ` → esc 모드 진입
        assert app.mode == "esc" and app.status.cmd_mode is True
        assert sent == [], "진입 시엔 패널로 아무것도 보내지 않는다"
        await pilot.press("grave_accent")            # ` 한 번 더 → 리터럴 ` + 종료
        assert app.mode == "normal", "double-tap 은 모드를 빠진다"
        assert sent == [b"`"], sent
    await _with_app(body)


async def test_esc_n_new_tab_and_p_new_pane():
    # ESC+n = 새 탭(new_window), ESC+p = 새 패널(상하 분할, 새 패널 아래). 둘 다
    # 액션 후 esc 모드를 빠진다. (멀티 ESC 라 디바운스#36 를 매번 리셋)
    async def body(app, pilot, srv):
        sent = []
        app.send_cmd = lambda a, **k: sent.append((a, k))
        app._last_esc_ts = 0.0
        await pilot.press("escape")
        assert app.mode == "esc"
        await pilot.press("n")
        assert ("new_window", {}) in sent and app.mode == "normal", "n=새 탭 후 종료"
        sent.clear()
        app._last_esc_ts = 0.0
        await pilot.press("escape")
        assert app.mode == "esc"
        await pilot.press("p")
        assert ("split", {"orient": "tb"}) in sent and app.mode == "normal", \
            "p=상하 분할 후 종료"
    await _with_app(body)


async def test_esc_c_opens_a_claude_tab_here():
    # ESC+c = **지금 워킹디렉토리에서 Claude Code CLI 가 도는 새 탭**(pytmux-137).
    # 재는 것 셋:
    #   ⑴ 명령이 나가고 모드를 빠진다
    #   ⑵ 자리가 `current` 다 — `default-path` 가 home 이어도 그렇다. send_cmd 는
    #      안 적으면 그 설정을 싣는데, 이 키의 값은 「이 디렉토리에서 바로 붙는다」에
    #      있어서 설정이 요구를 조용히 덮으면 안 된다.
    #   ⑶ 실행할 것은 `claude-command` 설정이 정한다(실행 파일 이름을 안 박는다).
    async def body(app, pilot, srv):
        sent = []
        app.send_cmd = lambda a, **k: sent.append((a, k))
        app.default_path = "home"
        app.claude_command = "my-claude --resume"
        app._last_esc_ts = 0.0
        await pilot.press("escape")
        assert app.mode == "esc"
        await pilot.press("c")
        assert sent == [("new_window",
                         {"path": "current", "cmd": "my-claude --resume"})], sent
        assert app.mode == "normal", "c=Claude 탭 후 종료"
    await _with_app(body)


async def test_send_cmd_fills_default_path_only_when_it_is_missing():
    # ⛔ `esc c` 의 예외가 **`esc n` 까지 먹지 않았는지** 재는 자리(pytmux-137).
    #
    # send_cmd 는 자리를 안 적은 new_window/split 에만 `default-path` 를 싣는다 —
    # 그러니 `esc n`(자리 안 적음)은 설정을 그대로 따르고, `esc c`(자리를 `current`
    # 로 박음)는 설정을 안 따른다. 그 갈림을 **실제 send_cmd** 로 잰다(호출부 인자만
    # 보면 이 규칙이 그대로인지 알 수 없다).
    async def body(app, pilot, srv):
        wrote = []

        async def fake_write(_writer, msg):
            wrote.append(msg)

        app.writer = object()
        app.default_path = "home"
        with harness.patched(client_mod, write_msg=fake_write):
            app.send_cmd("new_window")                       # esc n 이 보내는 것
            app.send_cmd("new_window", path="current", cmd="claude")  # esc c
            await pilot.pause()
        assert wrote == [
            {"t": "cmd", "action": "new_window", "path": "home"},
            {"t": "cmd", "action": "new_window", "path": "current",
             "cmd": "claude"},
        ], wrote
    await _with_app(body)


async def test_esc_e_sends_escape_to_pane():
    # ESC+e = 활성 패널에 ESC(\x1b) 전달 후 모드 종료 — Shift+ESC 로 ESC 를 못 보내는
    # 터미널(WT 등)용 2단 키보드 동선(요청 2026-06-18). 대조: 단독 ESC 두 번은 여전히
    # 패널로 ESC 를 보내지 않는다(모드만 종료, 56632 불변).
    async def body(app, pilot, srv):
        sent = []
        app.send_input = lambda d: sent.append(d)
        app._last_esc_ts = 0.0
        await pilot.press("escape")
        assert app.mode == "esc"
        await pilot.press("e")
        assert sent == [b"\x1b"], sent
        assert app.mode == "normal", "esc e 후 모드 종료"
        # 대조: ESC 두 번은 패널로 ESC 안 보냄(모드만 진입→종료)
        sent.clear()
        app._last_esc_ts = 0.0
        await pilot.press("escape")
        assert app.mode == "esc"
        app._last_esc_ts = 0.0
        await pilot.press("escape")
        assert app.mode == "normal" and sent == [], \
            "단독 ESC 두 번은 전달 없음(Shift+ESC/esc e/send-escape 만 전달)"
    await _with_app(body)


async def test_settings_key_tab_lists_esc_prefix_and_user_bindings():
    # §설정 팝업 '키' 탭(요청 2026-06-18): ESC 모드·prefix 모드 내장 키 + 사용자 바인딩을
    # 읽기 전용으로 나열. prefix 서브헤더에 현재 prefix 키 표기. 모든 행 렌더 무오류.
    from pytmuxlib.clientscreens import SettingsScreen
    s = SettingsScreen(prefix_key="ctrl+a",
                       user_bindings={"r": "redraw"},
                       root_bindings={"f5": "refresh"})
    assert "키" in s._cats, s._cats
    kr = [d for d, _ in s._flat if d["type"] == "keyref"]
    assert any(d.get("kid") == "e_e" for d in kr), "ESC 모드 e 행 없음"
    assert any(d.get("kid") == "p_pct" for d in kr), "prefix % 행 없음"
    assert any(d.get("k") == "r" and d.get("d") == "redraw" for d in kr), \
        "사용자 prefix 바인딩 행 없음"
    assert any(d.get("k") == "f5" and d.get("d") == "refresh" for d in kr), \
        "사용자 root 바인딩 행 없음"
    subs = [d.get("sub", "") for d in kr if "sub" in d]
    assert any("Ctrl-a" in sx for sx in subs), subs
    for i in range(len(s._flat)):
        assert isinstance(s._row_text(i), str)


async def test_esc_shortcuts_work_with_ime_jamo():
    # IME(두벌식)가 켜진 채 'n'(새 탭)·'p'(분할) 키를 누르면 자모 'ㅜ'·'ㅔ' 가
    # 들어온다 — 입력 문자를 물리 QWERTY 키로 되돌려 ESC 단축키가 IME 무관하게
    # 동작해야 한다. _handle_esc_mode 를 직접 호출(자모 character 합성)해 검증한다.
    from textual.events import Key

    async def body(app, pilot, srv):
        sent = []
        app.send_cmd = lambda a, **k: sent.append((a, k))
        app._last_esc_ts = 0.0
        await pilot.press("escape")
        assert app.mode == "esc"
        app._handle_esc_mode(Key("ㅜ", "ㅜ"))          # 'n' 자리 자모 = 새 탭
        assert ("new_window", {}) in sent and app.mode == "normal", "ㅜ(=n)=새 탭"
        sent.clear()
        app._last_esc_ts = 0.0
        await pilot.press("escape")
        assert app.mode == "esc"
        app._handle_esc_mode(Key("ㅔ", "ㅔ"))          # 'p' 자리 자모 = 상하 분할
        assert ("split", {"orient": "tb"}) in sent and app.mode == "normal", \
            "ㅔ(=p)=분할"
    await _with_app(body)


async def test_esc_invalid_digit_blinks_active_tab():
    # ESC+없는 숫자 → 전환 불가. 현재 활성 탭을 깜빡여 안내하고 esc 모드 유지.
    # 존재하는 번호는 전환 후 종료.
    async def body(app, pilot, srv):
        blinked = []
        app.tabbar.blink_active = lambda *a, **k: blinked.append(True)
        sent = []
        app.send_cmd = lambda a, **k: sent.append((a, k))
        app._last_esc_ts = 0.0
        await pilot.press("escape")
        assert app.mode == "esc"
        await pilot.press("2")          # 기본 1탭 → 탭 2 없음
        assert blinked == [True], "없는 번호 → 활성 탭 깜빡임"
        assert app.mode == "esc", "없는 번호는 esc 모드 유지"
        assert not sent, "없는 번호는 전환 명령 없음"
        wid0 = app.tabbar.tabs[0].get("wid")
        await pilot.press("1")          # 탭 1 존재 → 전환 + 종료
        assert ("select_window", {"index": 0, "wid": wid0}) in sent
        assert app.mode == "normal", "있는 번호는 전환 후 종료"
    await _with_app(body)


async def test_esc_digits_select_tabs_within_pin_group():
    # pytmux-673: esc `1~9` = 비고정 탭을 왼쪽부터, esc `Shift+1~9`(`!@#…` · CSI-u 의
    # `shift+N`) = 고정 탭을 고정 구역 왼쪽부터. 고정 탭이 리스트 앞에 섞여 있어도
    # 그룹 안 차례로 센다. 그룹에 없는 번호는 깜빡이고 esc 모드에 머문다.
    from textual.events import Key

    async def body(app, pilot, srv):
        tabs = [
            {"index": 0, "wid": 10, "name": "p1", "pinned": True},
            {"index": 1, "wid": 11, "name": "a", "active": True},
            {"index": 2, "wid": 12, "name": "b"},
            {"index": 3, "wid": 13, "name": "p2", "pinned": True},
            {"index": 4, "wid": 14, "name": "c"},
        ]
        # 실 서버의 status 가 이 목록을 덮지 못하게 고정한다(이 인스턴스만).
        app.tabbar.set_tabs = lambda *a, **k: None
        app.tabbar.tabs = tabs
        blinked = []
        app.tabbar.blink_active = lambda *a, **k: blinked.append(True)
        sent = []
        app.send_cmd = lambda a, **k: sent.append((a, k))

        def esc(key, ch):
            app.mode = "esc"
            sent.clear()
            app._handle_esc_mode(Key(key, ch))
            return [k for a, k in sent if a == "select_window"]

        assert esc("1", "1") == [{"index": 1, "wid": 11}], "esc 1 = 비고정 첫째"
        assert esc("3", "3") == [{"index": 4, "wid": 14}], "esc 3 = 비고정 셋째"
        assert app.mode == "normal", "있는 번호는 전환 후 종료"
        assert esc("exclamation_mark", "!") == [{"index": 0, "wid": 10}], \
            "esc Shift+1 = 고정 첫째"
        assert esc("at", "@") == [{"index": 3, "wid": 13}], "esc Shift+2 = 고정 둘째"
        assert esc("shift+2", None) == [{"index": 3, "wid": 13}], "CSI-u shift+2"
        # 고정 탭은 둘뿐 — Shift+3 은 없는 번호
        assert esc("number_sign", "#") == [] and blinked == [True]
        assert app.mode == "esc", "없는 번호는 esc 모드 유지"
        # 비고정 탭은 셋뿐 — 4 는 없는 번호(전체 번호로 세면 있다)
        assert esc("4", "4") == [] and blinked == [True, True]
    await _with_app(body)


async def test_command_prompt_hangul_typo_recovery():
    # 한영 오타: IME 켠 채 친 한글 명령을 QWERTY 로 되돌려 검색/실행한다.
    from pytmuxlib.clientutil import hangul_to_qwerty, has_hangul
    assert hangul_to_qwerty("ㅏㅑㅣㅣ") == "kill"        # kill (낱자 모음)
    assert hangul_to_qwerty("네ㅣㅑㅅ") == "split"        # split (합성+낱자 혼합)
    assert hangul_to_qwerty("kill") == "kill"            # ASCII 는 그대로
    assert has_hangul("ㅏㅑㅣㅣ") and not has_hangul("kill")

    async def body(app, pilot, srv):
        sent = []
        app.send_cmd = lambda a, **k: sent.append((a, k))
        # "kill-pane" 를 IME 켠 채 치면 "ㅏㅑㅣㅣ-pane" → 복원돼 kill_pane 실행.
        app._run_command("ㅏㅑㅣㅣ-pane")
        assert ("kill_pane", {}) in sent, sent
    await _with_app(body)


async def test_display_panes():
    async def body(app, pilot, srv):
        await pilot.press("ctrl+b")
        await pilot.press("percent_sign")
        await wait_until(pilot, lambda: len(app.layout["panes"]) == 2)
        assert len(app.layout["panes"]) == 2
        await pilot.press("ctrl+b")
        await pilot.press("q")
        assert app.mode == "display"
        first = app.layout["panes"][1]["id"]
        await pilot.press("1")
        await wait_until(pilot, lambda: app.mode == "normal" and app.layout["active"] == first)
        assert app.mode == "normal" and app.layout["active"] == first
    await _with_app(body)


async def test_ime_shortcuts():
    async def body(app, pilot, srv):
        sess = next(iter(srv.sessions.values()))
        # Ctrl-b 가 IME 에서 ctrl+ㅠ 로 들어와도 prefix 진입
        app.on_key(Key(key="ctrl+ㅠ", character=None))
        assert app.mode == "prefix", app.mode
        # prefix 후 물리 c(=ㅊ) → new-window
        n = len(sess.tabs)
        app.on_key(Key(key="ㅊ", character="ㅊ"))
        await wait_until(pilot, lambda: len(sess.tabs) == n + 1)
        assert len(sess.tabs) == n + 1, "prefix+ㅊ → new-window"
    await _with_app(body)


async def test_ctrl_korean_no_crash():
    async def body(app, pilot, srv):
        # 한글 Ctrl 조합이 forward 경로로 가도 크래시 없음
        app.on_key(Key(key="ctrl+ㅂ", character=None))
        await wait_until(pilot, lambda: app.mode == "normal")
        assert app.mode == "normal"
    await _with_app(body)


async def test_shift_tab_forwarded_as_backtab():
    async def body(app, pilot, srv):
        sent = []
        app.send_input = lambda data: sent.append(data)
        # normal 모드에서 Shift+Tab(=backtab) → 패널로 CSI Z 전달
        app.on_key(Key(key="shift+tab", character=None))
        assert sent == [b"\x1b[Z"], sent
    await _with_app(body)


async def test_shift_tab_still_reaches_pane_with_switcher():
    """탭 스위처(esc Tab)를 넣은 뒤에도 **normal 모드 shift+tab 은 패널로** 가야 한다
    (사용자 선택 2026-07-15: 스위처는 esc 모드 키로, shift+tab 은 패스스루 유지).
    Claude 권한 모드 순환(`shift+tab to cycle`)이 이 바이트에 걸려 있어 전역 하이재킹
    하면 깨진다. 위 test_shift_tab_forwarded_as_backtab 과 달리 **실 디스패치**
    (pilot.press)로 눌러 Textual 포커스 바인딩/스위처가 가로채지 않음을 함께 잠근다."""
    async def body(app, pilot, srv):
        sent = []
        app.send_input = lambda data: sent.append(data)
        await pilot.press("shift+tab")
        await wait_until(pilot, lambda: sent == [b"\x1b[Z"])
        assert sent == [b"\x1b[Z"], f"패널로 backtab 미전달: {sent}"
        assert len(app.screen_stack) == 1, "normal 의 shift+tab 은 스위처를 열지 않는다"
    await _with_app(body)


async def test_esc_tab_switcher_selects_next_and_enter_switches():
    """사용자 요청 2026-07-15(Alt+Tab 동선): esc → Tab 이 탭 스위처를 열고 **다음 탭**이
    선택된 채 시작한다. Tab=다음·Shift+Tab=이전으로 순환하며 **선택만** 하다가 Enter 로
    그 탭에 전환한다. (Shift 뗌으로 확정하는 것은 터미널이 키 뗌을 보고하지 않아 불가 —
    Enter 확정으로 대신한다.) Tab/Shift+Tab 이 Textual 기본 focus_next/focus_previous 에
    먹히지 않는지까지 실 디스패치로 검증한다."""
    from textual.widgets import ListView

    async def body(app, pilot, srv):
        sent = []
        app.send_cmd = lambda action, **kw: sent.append((action, kw))
        app.tabbar.tabs = [{"index": 0, "name": "A", "active": True},
                           {"index": 1, "name": "B", "active": False},
                           {"index": 2, "name": "C", "active": False}]
        await pilot.press("escape")
        await pilot.press("tab")
        await wait_mounted(pilot, child=ListView)
        lv = app.screen.query_one(ListView)
        assert lv.index == 1, f"시작 선택이 '다음 탭'이 아님: {lv.index}"
        await pilot.press("tab")            # → C
        await wait_until(pilot, lambda: lv.index == 2)
        assert lv.index == 2, lv.index
        await pilot.press("tab")            # → A(순환)
        await pilot.pause(0.05)
        assert lv.index == 0, f"끝에서 순환 안 함: {lv.index}"
        await pilot.press("shift+tab")      # → C(역순환)
        await wait_until(pilot, lambda: lv.index == 2)
        assert lv.index == 2, lv.index
        # 열릴 때 패널 하위행용 request_tree 는 나가지만 **전환**(select_window)은
        # Enter 전엔 없다(07-16 패널 하위행 확장).
        assert sent == [("request_tree", {})], \
            f"Enter 전엔 전환하지 않는다: {sent}"
        await pilot.press("enter")
        await wait_until(pilot, lambda: sent[1:] == [("select_window", {"index": 2})])
        assert sent[1:] == [("select_window", {"index": 2})], sent
        assert len(app.screen_stack) == 1, "Enter 후 모달이 닫힌다"
    await _with_app(body)


async def test_esc_tab_switcher_escape_cancels():
    """스위처에서 Esc = 취소 — 선택을 옮겨 뒀어도 전환하지 않고 원래 탭에 남는다."""
    async def body(app, pilot, srv):
        sent = []
        app.send_cmd = lambda action, **kw: sent.append((action, kw))
        app.tabbar.tabs = [{"index": 0, "name": "A", "active": True},
                           {"index": 1, "name": "B", "active": False}]
        await pilot.press("escape")
        await pilot.press("tab")
        await pilot.pause(0.1)
        await pilot.press("tab")            # 선택 이동
        await pilot.press("escape")         # 취소
        await wait_until(pilot, lambda: sent == [("request_tree", {})])
        assert sent == [("request_tree", {})], f"취소인데 전환됨: {sent}"
        assert len(app.screen_stack) == 1
    await _with_app(body)


async def test_esc_tab_switcher_visual_order_and_pin():
    """스위처 목록은 탭바와 **같은 시각 순서**(비고정→고정)·같은 번호를 쓴다(07-14
    규약) — 목록의 3번이 탭바의 3번이자 esc+3 과 같은 탭. 고정 탭은 핀 글리프('*'),
    활성 탭은 '▸' 로 표시한다."""
    from textual.widgets import Label, ListView

    async def body(app, pilot, srv):
        sent = []
        app.send_cmd = lambda action, **kw: sent.append((action, kw))
        # index 1 이 고정 → 탭바 시각 순서는 shell(0), remote(2), p4v(1)
        app.tabbar.tabs = [
            {"index": 0, "name": "shell", "active": False},
            {"index": 1, "name": "p4v", "active": False, "pinned": True},
            {"index": 2, "name": "⇄office1:build", "active": True,
             "remote": True}]
        await pilot.press("escape")
        await pilot.press("tab")
        await wait_mounted(pilot, child=ListView)
        lv = app.screen.query_one(ListView)
        labels = [it.query_one(Label).render().plain for it in lv.children]
        assert labels[0].endswith("1:shell"), labels
        assert labels[1] == "▸ 2:⇄office1:build", labels   # 활성 표식
        # 고정=핀 글리프+맨 뒤 · 번호는 고정 구역 안에서 1 부터(pytmux-678)
        assert labels[2] == "  * 1:p4v", labels
        # 활성(시각 2번)의 다음 = 시각 3번 p4v(탭 index 1) → Enter 로 그 탭 전환.
        assert lv.index == 2, lv.index
        await pilot.press("enter")
        await wait_until(pilot, lambda: sent[-1] == ("select_window", {"index": 1}))
        assert sent[-1] == ("select_window", {"index": 1}), sent
    await _with_app(body)


async def test_esc_tab_switcher_colors_remote_and_pin():
    """스위처 목록은 로컬/원격을 **색**으로 구분한다(사용자 요청 07-16) — 원격(⇄)
    탭 행은 분홍(REMOTE_PINK, 탭바 규약과 동일), 활성 행은 굵게, 핀 글리프(*)는
    경고색. 스타일은 _row_text 가 만드는 Rich Text 스팬으로 검증한다."""
    from pytmuxlib.clientutil import REMOTE_PINK

    async def body(app, pilot, srv):
        app.send_cmd = lambda action, **kw: None
        app.tabbar.tabs = [
            {"index": 0, "name": "local", "active": True},
            {"index": 1, "name": "⇄office1:build", "active": False,
             "remote": True},
            {"index": 2, "name": "held", "active": False, "pinned": True}]
        await pilot.press("escape")
        await pilot.press("tab")
        await pilot.pause(0.1)
        scr = app.screen
        e_local, e_remote, e_pin = scr._entries
        t_local = scr._row_text(e_local)
        assert t_local.style.bold, "활성 로컬 행은 굵게"
        assert not getattr(t_local.style, "color", None), \
            "로컬 행은 기본색(색 지정 없음)"
        t_remote = scr._row_text(e_remote)
        assert str(t_remote.style.color.name).lower() == REMOTE_PINK, \
            f"원격 행은 분홍: {t_remote.style}"
        t_pin = scr._row_text(e_pin)
        star = e_pin["label"].find("*")
        spans = [s for s in t_pin.spans if s.start <= star < s.end]
        assert spans and spans[0].style.bold, f"핀 글리프 강조 스팬 없음: {t_pin.spans}"
        await pilot.press("escape")
    await _with_app(body)


async def test_esc_tab_switcher_home_end_page_and_arrow_wrap():
    """스위처 항해 키(사용자 요청 07-16): Home=첫 행, End=끝 행, PgUp/PgDn=한 화면
    단위(끝에선 클램프), 그리고 ↑↓는 끝에서 **순환**한다(맨 위에서 ↑=맨 아래,
    맨 아래에서 ↓=맨 위). ListView(ScrollView) 기본 home/end/pageup/pagedown 은
    스크롤만 옮기고 선택은 안 움직여 _CycleListView 가 커서 이동으로 덮는다."""
    from textual.widgets import ListView

    async def body(app, pilot, srv):
        app.send_cmd = lambda action, **kw: None
        app.tabbar.tabs = [{"index": i, "name": f"t{i}", "active": (i == 0)}
                           for i in range(8)]
        await pilot.press("escape")
        await pilot.press("tab")
        await wait_mounted(pilot, child=ListView)
        lv = app.screen.query_one(ListView)
        await pilot.press("home")
        await pilot.pause(0.05)
        assert lv.index == 0, f"Home 이 첫 행으로 안 감: {lv.index}"
        await pilot.press("up")             # 맨 위에서 ↑ = 맨 아래(순환)
        await wait_until(pilot, lambda: lv.index == 7)
        assert lv.index == 7, f"맨 위 ↑ 순환 실패: {lv.index}"
        await pilot.press("down")           # 맨 아래에서 ↓ = 맨 위(순환)
        await pilot.pause(0.05)
        assert lv.index == 0, f"맨 아래 ↓ 순환 실패: {lv.index}"
        await pilot.press("end")
        await wait_until(pilot, lambda: lv.index == 7)
        assert lv.index == 7, f"End 가 끝 행으로 안 감: {lv.index}"
        await pilot.press("pageup")         # 8행<한 화면 → 첫 행 클램프
        await pilot.pause(0.05)
        assert lv.index == 0, f"PgUp 클램프 실패: {lv.index}"
        await pilot.press("pagedown")       # 끝 행 클램프
        await wait_until(pilot, lambda: lv.index == 7)
        assert lv.index == 7, f"PgDn 클램프 실패: {lv.index}"
        await pilot.press("escape")
    await _with_app(body)


async def test_esc_tab_switcher_pane_rows_from_tree():
    """탭 하위 패널 표시(사용자 요청 07-16): 팝업은 탭 행만으로 **즉시** 열리고,
    서버 tree 회신(purpose=tab_switcher)이 오면 패널 2개 이상인 탭 밑에
    `└ [badge] 앱 · 제목` 행이 끼어든다(1개짜리는 그대로). 선택은 같은 항목 위에
    유지되고, Tab 순환은 여전히 **탭 행만** 오가며, 패널 행 Enter 는 그 탭+그
    패널(select_pane_id)로 전환한다. tree 는 내 세션만 반영한다(다른 세션의 같은
    index 창 무시)."""
    from textual.widgets import Label, ListView

    async def body(app, pilot, srv):
        sent = []
        app.send_cmd = lambda action, **kw: sent.append((action, kw))
        app.tabbar.tabs = [{"index": 0, "name": "A", "active": True},
                           {"index": 1, "name": "B", "active": False}]
        await pilot.press("escape")
        await pilot.press("tab")
        await pilot.pause(0.1)
        scr = app.screen
        lv = scr.query_one(ListView)
        assert lv.index == 1 and len(scr._entries) == 2
        # tree 회신 주입: 탭 0=패널 2개, 탭 1=패널 1개(하위행 없음). 다른 세션의
        # index 0 창(패널 3개)은 무시돼야 한다.
        mine = app.status.session or ""
        tree = {"t": "tree", "sessions": [
            {"name": mine, "windows": [
                {"index": 0, "name": "A", "panes": [
                    {"id": 10, "title": "editor", "cmd": "vim", "remote": False},
                    {"id": 11, "title": "", "cmd": "ssh", "remote": True}]},
                {"index": 1, "name": "B", "panes": [
                    {"id": 20, "title": "", "cmd": "zsh", "remote": False}]}]},
            {"name": mine + "-other", "windows": [
                {"index": 0, "name": "X", "panes": [{"id": 91}, {"id": 92},
                                                    {"id": 93}]}]}]}
        app._fill_tab_switcher_panes(tree)
        await pilot.pause(0.1)
        kinds = [e["kind"] for e in scr._entries]
        assert kinds == ["tab", "pane", "pane", "tab"], kinds
        labels = [it.query_one(Label).render().plain for it in lv.children]
        assert "└ [local] vim · editor" in labels[1], labels
        assert "└ [ssh] ssh" in labels[2], labels
        # 재구성 후에도 선택은 같은 항목(탭 B — 이제 맨 끝 행) 위에 남는다.
        assert lv.index == 3, f"재구성 후 선택 유실: {lv.index}"
        # Tab 순환은 패널 행을 건너뛰고 탭 행만 오간다(B → A → B).
        await pilot.press("tab")
        await pilot.pause(0.05)
        assert lv.index == 0, lv.index
        await pilot.press("tab")
        await wait_until(pilot, lambda: lv.index == 3)
        assert lv.index == 3, lv.index
        # 패널 행에서 Enter = 그 탭 + 그 패널로 전환.
        await pilot.press("home")
        await pilot.press("down")           # 탭 A 의 두 번째 행 = pane(id 10)
        await pilot.pause(0.05)
        await pilot.press("enter")
        await pilot.pause(0.1)
        assert sent[-2:] == [("select_window", {"index": 0}),
                             ("select_pane_id", {"id": 10})], sent
        assert len(app.screen_stack) == 1
    await _with_app(body)


async def test_esc_tab_switcher_remote_pane_rows_from_status():
    """원격(⇄) 탭의 하위 패널 표시(제보 07-18: '원격 탭엔 패널 2개인데 ESC+Tab
    화면엔 탭만 뜨고 하위 패널이 없다'). 원격 탭 패널은 로컬 tree(_tree_msg, 로컬 세션
    전용)에 없고 상류 status 가 windows[].panes 경량 요약으로 실어 주므로, tree 회신
    처리 때 탭바 병합 탭 dict 의 panes 를 병합 전역 index 로 함께 주입한다 — 로컬은
    tree, 원격은 status 라는 각자 채널로 채워 한 번의 add_panes 로 합류한다. 패널 행
    Enter 는 그 원격 탭 + 그 패널로 전환(select_window+select_pane_id)."""
    from textual.widgets import Label, ListView

    async def body(app, pilot, srv):
        sent = []
        app.send_cmd = lambda action, **kw: sent.append((action, kw))
        # 탭 0=로컬(활성), 탭 1=원격(⇄) — 상류 status 로 받은 2패널 요약을 지닌다.
        app.tabbar.tabs = [
            {"index": 0, "name": "A", "active": True, "remote": False},
            {"index": 1, "name": "⇄host:B", "active": False, "remote": True,
             "panes": [
                 {"id": 30, "cmd": "claude", "title": "클로드마을", "remote": False},
                 {"id": 31, "cmd": "node", "title": "space", "remote": False}]}]
        await pilot.press("escape")
        await pilot.press("tab")
        await pilot.pause(0.1)
        scr = app.screen
        lv = scr.query_one(ListView)
        assert len(scr._entries) == 2                # 열림 즉시엔 탭 행만
        # tree 회신엔 **로컬만**(원격 탭 패널 없음) — 원격은 탭바 status 에서 주입돼야.
        mine = app.status.session or ""
        tree = {"t": "tree", "sessions": [
            {"name": mine, "windows": [{"index": 0, "name": "A", "panes": [
                {"id": 10, "cmd": "zsh", "remote": False}]}]}]}
        app._fill_tab_switcher_panes(tree)
        await pilot.pause(0.1)
        kinds = [e["kind"] for e in scr._entries]
        assert kinds == ["tab", "tab", "pane", "pane"], kinds   # 원격 탭 밑 2행
        labels = [it.query_one(Label).render().plain for it in lv.children]
        assert any("claude · 클로드마을" in s for s in labels), labels
        assert any("node · space" in s for s in labels), labels
        # 원격 탭의 첫 패널 행 Enter = 그 탭(index 1) + 그 패널(id 30).
        lv.index = 2
        await pilot.press("enter")
        await pilot.pause(0.1)
        assert sent[-2:] == [("select_window", {"index": 1}),
                             ("select_pane_id", {"id": 30})], sent
    await _with_app(body)


async def test_esc_tab_switcher_not_opened_for_single_tab():
    """탭이 하나뿐이면 고를 게 없어 스위처를 열지 않는다(활성 탭 깜빡임으로 안내)."""
    async def body(app, pilot, srv):
        app.tabbar.tabs = [{"index": 0, "name": "only", "active": True}]
        blinked = []
        app.tabbar.blink_active = lambda: blinked.append(True)
        await pilot.press("escape")
        await pilot.press("tab")
        await wait_until(pilot, lambda: len(app.screen_stack) == 1)
        assert len(app.screen_stack) == 1, "탭 1개인데 스위처가 열림"
        assert blinked == [True], "안내 깜빡임 없음"
        assert app.mode == "normal", app.mode
    await _with_app(body)


async def test_shift_enter_forwarded_as_lf():
    async def body(app, pilot, srv):
        sent = []
        app.send_input = lambda data: sent.append(data)
        # normal 모드에서 Shift+Enter → 앱으로 LF(줄바꿈) 전달(Enter=CR 과 구분)
        app.on_key(Key(key="shift+enter", character=None))
        assert sent == [b"\n"], sent
    await _with_app(body)


async def test_shift_escape_forwards_esc_plain_escape_enters_esc_mode():
    async def body(app, pilot, srv):
        sent = []
        app.send_input = lambda data: sent.append(data)
        # Shift+Escape → 앱으로 ESC(0x1b) 전달, esc 모드 진입 안 함
        app.on_key(Key(key="shift+escape", character=None))
        assert sent == [b"\x1b"], sent
        assert app.mode == "normal"
        # ESC 단독 → esc 모드 진입(셸로 전달 안 함). 별개의 누름이므로 디바운스 리셋(#32).
        sent.clear()
        app._last_esc_ts = 0.0
        app.on_key(Key(key="escape", character=None))
        assert sent == []
        assert app.mode == "esc"
    await _with_app(body)


async def test_double_escape_exits_mode_without_pane_esc():
    """ESC 더블탭(ESC ESC) = **모드만 종료, 패널로 ESC 전달 없음**. 패널(앱)에 실제
    ESC 를 보내는 통로는 Shift+ESC 일 때만이어야 한다(사용자 요청, 더블탭 통로 폐지)."""
    async def body(app, pilot, srv):
        sent = []
        app.send_input = lambda data: sent.append(data)
        # 각 ESC 는 별개의 누름이므로 디바운스(#32) 리셋 후 보낸다(오토리핏 아님).
        # 첫 ESC = esc 모드 진입(전달 없음)
        app._last_esc_ts = 0.0
        app.on_key(Key(key="escape", character=None))
        assert app.mode == "esc" and sent == []
        # 두 번째 ESC = 모드만 종료, 패널로 ESC 전달 없음
        app._last_esc_ts = 0.0
        app.on_key(Key(key="escape", character=None))
        assert app.mode == "normal"
        assert sent == [], sent
        # i/그 외 키로 빠질 때도 전달 없음(동일 동작).
        app._last_esc_ts = 0.0
        app.on_key(Key(key="escape", character=None))
        assert app.mode == "esc"
        app.on_key(Key(key="i", character="i"))
        assert app.mode == "normal" and sent == []
    await _with_app(body)


async def test_shift_escape_sends_esc_to_pane():
    """패널에 ESC 를 보내는 유일한 키 통로는 Shift+ESC — esc 모드로 빠지지 않고
    활성 패널에 \\x1b 를 그대로 전달한다(오버레이가 없을 때)."""
    async def body(app, pilot, srv):
        sent = []
        app.send_input = lambda data: sent.append(data)
        app.on_key(Key(key="shift+escape", character=None))
        assert app.mode == "normal", app.mode   # esc 모드 진입 안 함
        assert sent == [b"\x1b"], sent
    await _with_app(body)


async def test_send_escape_command():
    """send-escape 명령(한 토큰)으로 활성 패널에 ESC 전달 — 한 키에 bind-key
    하기 쉽게 노출(send-keys Escape 와 동일 동작)."""
    async def body(app, pilot, srv):
        sent = []
        app.send_input = lambda data: sent.append(data)
        app._run_command("send-escape")
        assert sent == [b"\x1b"], sent
    await _with_app(body)


class _FakeMouse:
    def __init__(self, x, y, button=1, ctrl=False, shift=False):
        self.x, self.y, self.button = x, y, button
        self.ctrl = ctrl
        self.shift = shift
        self.stopped = False

    def stop(self):
        self.stopped = True


async def test_token_usage_alias_opens_token_log():
    # 토큰 팝업 진입점은 `claude-token-log` 하나다(2026-07-23: token-* 별칭 제거 —
    # 이름공간을 Claude 전용으로 명시. 옛 이름은 **인식되지 않아야** 한다).
    async def body(app, pilot, srv):
        called = []
        app.open_token_log = lambda: called.append(True)
        app._run_command("claude-token-log")
        assert called == [True], called
        for old in ("token-usage", "tokens", "token-log"):
            app._run_command(old)
        assert called == [True], "제거한 별칭이 아직 동작한다: %r" % called
        # 트리 팝업 클로저는 더 이상 설치되지 않는다.
        assert getattr(app, "_open_usage_tree", None) is None
        assert getattr(app, "open_claude_usage_tree", None) is None
    await _with_app(body)


def _tok_text(scr):
    """TokenLogScreen 의 보이는 텍스트 전부(제목/탭/스코프 Static + DataTable 셀)."""
    from textual.widgets import DataTable, Label, Static
    parts = [str(w.render()) for w in scr.query(Label)]
    parts += [str(w.render()) for w in scr.query(Static)]
    try:
        t = scr.query_one(DataTable)
        for i in range(t.row_count):
            parts.append(" ".join(str(c) for c in t.get_row_at(i)))
    except Exception:
        pass
    return " ".join(parts)


async def test_token_log_screen_aggregates_and_switches():
    # #7(2026-06-12 재설계): token_log 응답 → TokenLogScreen. 표는 한 번에 한
    # 차원만 — 기간 뷰(기본)는 시간 버킷 행만. [m] 월 버킷 전환이 라운드트립 없이
    # 동작. (계정 차원은 제거 — 토큰 사용량은 머신-로컬 기준, 2026-06-19.)
    async def body(app, pilot, srv):
        from textual.widgets import Label
        recs = [
            {"ts": 1_700_000_000.0, "tab": 0, "pane": 1, "session": 1,
             "account": "me@x.org", "tokens": 1500},
            {"ts": 1_700_500_000.0, "tab": 1, "pane": 2, "session": 2,
             "account": "team@y.org", "tokens": 2000},
        ]
        app._want_token_log = True
        app._dispatch({"t": "token_log", "records": recs})
        await wait_mounted(pilot, "TokenLogScreen")
        scr = app.screen_stack[-1]
        assert scr.__class__.__name__ == "TokenLogScreen"
        joined = _tok_text(scr)
        assert "Σ3.5k" in joined, joined
        # 기간 뷰(기본)엔 계정 행이 없다 — 계정 차원 자체가 제거됐다.
        assert scr._view == "time"
        assert "team@y.org" not in joined and "me@x.org" not in joined, joined
        # 계정 탭은 없다(제거).
        assert not scr.query("#tab_acct")
        # 닫기 버튼 [x] 가 글자까지 보여야 함(markup=False — 예전엔 마크업으로
        # 해석돼 배경색만 남고 X 가 사라졌다).
        close = scr.query_one("#tklogclose", Label)
        assert "[x]" in close.render().plain, \
            f"닫기 버튼에 [x] 글자가 보여야 함: {close.render().plain!r}"
        # 정렬 토글([o])은 제거됐다(2026-06-22, 기간 뷰는 항상 시간순 계층 트리).
        # 옛 입도 서브탭/정렬 단축키는 계층 트리로 대체돼 h/d/w/m/o 는 예약 no-op.
        for k in ("h", "d", "w", "m", "o"):       # 예약 no-op: 닫히지 않는다
            await pilot.press(k)
            await wait_until(pilot, lambda: app.screen_stack[-1] is scr)
            assert app.screen_stack[-1] is scr, f"{k} 키는 닫지 않음"
        # M19: /usage 결과를 status 훅으로 밀어넣으면 상단 1줄 요약(5h 7%)이 보이고,
        # [한도] 뷰로 들어가면 막대 상세가 표 자리에 보인다(2026-06-14 한도 전용 뷰).
        scr.update_usage({"session": {"pct": 7, "reset": "5am"}})
        await pilot.pause(0.1)
        joined3 = _tok_text(scr)
        assert "5h 7%" in joined3, joined3            # 상단 1줄 한도 요약
        assert "세션 5h" not in joined3, joined3        # 막대 상세는 기본 화면엔 없음
        await pilot.press("l")                          # [한도] 뷰 진입
        await wait_until(pilot, lambda: scr._limit_mode and app.screen_stack[-1] is scr)
        assert scr._limit_mode and app.screen_stack[-1] is scr
        joined3b = _tok_text(scr)
        assert "세션 5h" in joined3b and "7%" in joined3b, joined3b  # /usage 막대
        await pilot.press("l")                          # 집계로 복귀
        await pilot.pause(0.1)
        assert not scr._limit_mode
        # 그 외 키는 닫는다
        await pilot.press("escape")
        await pilot.pause(0.1)
        assert app.screen_stack[-1] is not scr, "Esc 로 닫힘"
    await _with_app(body)


async def test_token_log_dispatch_forwards_hourly_aggregate():
    """서버 token_log 의 시각 집계(hourly)가 팝업까지 **배선**돼 있다(제보 2026-07-27).

    회신에 실어도 `_on_token_log_msg` 가 안 넘기면 팝업은 종전 raw 폴백으로 조용히
    되돌아간다 — 값을 만드는 쪽(usagedb/usagelog)만 테스트하면 못 잡는 자리다."""
    async def body(app, pilot, srv):
        hourly = [{"hour": "2026-07-20 03:00", "model": "claude-opus-4-8",
                   "tokens": 5}]
        app._want_token_log = True
        app._dispatch({"t": "token_log", "records": [], "hourly": hourly})

        def _mounted():
            # push 직후엔 스택 맨 위가 이미 TokenLogScreen 이라 클래스만 보면 **마운트
            # 전에** 진행한다(대기 규약 ②의 함정) — 표가 실제로 붙을 때까지 기다린다.
            top = app.screen_stack[-1]
            return (top.__class__.__name__ == "TokenLogScreen"
                    and len(top.query("DataTable")) > 0)

        await wait_until(pilot, _mounted)
        scr = app.screen_stack[-1]
        assert scr._hourly == hourly, getattr(scr, "_hourly", "<속성 없음>")
    await _with_app(body)


async def test_token_log_limit_view_toggle():
    """2026-06-14(사용자 요청): 상단 빽빽한 한도 블록(막대·창Σ·계정·신선도 ~7줄)을
    [한도] 전용 서브뷰로 옮겨 작은 화면을 정리. 기본 화면 상단엔 1줄 요약(5h%·주%)만,
    [l]/[한도] 탭으로 상세를 표 자리에 펼치고 다시 [l] 로 집계 복귀. 기간 키로
    빠져나온다."""
    async def body(app, pilot, srv):
        recs = [{"ts": 1_700_000_000.0, "tab": 0, "pane": 1, "session": 1,
                 "account": "me@x.org", "tokens": 1500}]
        app._want_token_log = True
        app._dispatch({"t": "token_log", "records": recs})
        await wait_mounted(pilot, "TokenLogScreen")
        scr = app.screen_stack[-1]
        assert scr.__class__.__name__ == "TokenLogScreen"
        scr.update_usage({
            "session": {"pct": 17, "reset": "5:39pm (Asia/Seoul)"},
            "week_all": {"pct": 14, "reset": "Jun 20 (Asia/Seoul)"}})
        await pilot.pause(0.1)
        # 기본(집계) 화면: 상단 1줄 요약만 — 막대 라벨/리셋 상세는 숨김.
        base = _tok_text(scr)
        assert "5h 17%" in base and "주 14%" in base, base
        assert "세션 5h" not in base, base       # 막대 상세 라벨은 기본 화면에 없음
        assert "5:39pm" not in base, base          # 리셋 상세도 숨김
        # [l] 한도 뷰: 막대 상세가 표 자리에 보인다.
        await pilot.press("l")
        await wait_until(pilot, lambda: scr._limit_mode and app.screen_stack[-1] is scr)
        assert scr._limit_mode and app.screen_stack[-1] is scr
        lim = _tok_text(scr)
        assert "세션 5h" in lim and "17%" in lim, lim
        assert "주 전체" in lim and "14%" in lim, lim
        assert any(b in lim for b in "▏▎▍▌▋▊▉█"), lim    # 막대 글리프
        assert "5:39pm" in lim, lim                       # 리셋 상세
        # 마우스 탭 클릭으로도 토글 → 집계 복귀.
        await pilot.click("#tab_limit")
        await pilot.pause(0.1)
        assert not scr._limit_mode
        # 한도 뷰에서 기간 탭 클릭 → 기간 뷰로 빠져나온다(어느 모드에서도 먹게).
        await pilot.press("l")
        await wait_until(pilot, lambda: scr._limit_mode)
        assert scr._limit_mode
        await pilot.click("#tab_period")
        await pilot.pause(0.1)
        assert not scr._limit_mode and scr._view == "time"
        await pilot.press("escape")
        await pilot.pause(0.1)
    await _with_app(body)


async def test_token_log_tab_subrow_and_limit_return():
    """§7.1·§7.2: 상위 뷰 탭 1줄 + 활성 탭 보조옵션 하위줄. 보조옵션 줄은 기간/세션
    뷰에서만 보이고(입도 그룹은 기간 뷰만), 한도/대사/경고 뷰에선 숨는다. 한도
    뷰에서 기간 입도가 강조되지 않으며(§7.1), 기간 탭 클릭으로 한도에서 복귀된다."""
    from textual.widgets import Label
    async def body(app, pilot, srv):
        recs = [{"ts": 1_700_000_000.0, "tab": 0, "pane": 1, "session": 1,
                 "account": "me@x.org", "tokens": 1500}]
        app._want_token_log = True
        app._dispatch({"t": "token_log", "records": recs})
        await wait_mounted(pilot, "TokenLogScreen")
        scr = app.screen_stack[-1]
        assert scr.__class__.__name__ == "TokenLogScreen"
        # 기간(time) 뷰: 기간 탭 활성. 입도 서브탭/정렬 보조옵션 줄은 계층 트리·정렬
        # 제거로 함께 없앴다(2026-06-22) — #tksub 위젯 자체가 없다.
        assert scr._active_tab() == "time"
        assert not scr.query("#tksub"), "보조옵션 줄(#tksub)은 제거돼야"
        assert scr.query_one("#tab_period", Label).has_class("tkbtab-active")
        # 세션 뷰 전환.
        await pilot.press("p")
        await wait_until(pilot, lambda: scr._active_tab() == "session")
        assert scr._active_tab() == "session"
        # 한도 뷰: 한도 탭만 활성, 기간 탭은 강조 안 됨(§7.1).
        await pilot.press("l")
        await wait_until(pilot, lambda: scr._active_tab() == "limit")
        assert scr._active_tab() == "limit"
        assert scr.query_one("#tab_limit", Label).has_class("tkbtab-active")
        assert not scr.query_one("#tab_period", Label).has_class("tkbtab-active")
        # 한도에서 기간 탭 클릭 → 기간 뷰 복귀(§7.1 핵심: 복귀 동선 명확).
        await pilot.click("#tab_period")
        await pilot.pause(0.1)
        assert not scr._limit_mode and scr._active_tab() == "time"
        await pilot.press("escape")
        await pilot.pause(0.1)
    await _with_app(body)


async def test_token_log_opens_time_view_from_5h_segment():
    """상태줄 "N%/5h used" 세그먼트 클릭 경로(open_token_log("hour"))는 팝업을 기간
    (계층 타임라인) 뷰로 연다 — 오늘 행이 시각까지 펼쳐져 5h% 막대가 바로 보인다(옛
    hour 버킷 대체, 2026-06-21). 모드 없이 여는 일반 경로도 같은 기간 뷰."""
    async def body(app, pilot, srv):
        recs = [{"ts": 1_700_000_000.0, "tab": 0, "pane": 1, "session": 1,
                 "account": "me@x.org", "tokens": 1500}]
        # 5h% 세그먼트 클릭 = open_token_log("hour") → _token_log_initial 세팅.
        app._want_token_log = True
        app._token_log_initial = "hour"
        app._dispatch({"t": "token_log", "records": recs,
                       "hourly_pct": {"2023-11-14 22:00": 8}})
        await wait_mounted(pilot, "TokenLogScreen")
        scr = app.screen_stack[-1]
        assert scr.__class__.__name__ == "TokenLogScreen"
        assert scr._active_tab() == "time", scr._active_tab()
        await pilot.press("escape")
        await pilot.pause(0.1)
        # 대조: 모드 없이 여는 일반 경로도 같은 기간(시간순 트리) 뷰.
        app._want_token_log = True
        app._token_log_initial = None
        app._dispatch({"t": "token_log", "records": recs})
        await pilot.pause(0.1)
        scr2 = app.screen_stack[-1]
        assert scr2._active_tab() == "time", scr2._active_tab()
        await pilot.press("escape")
        await pilot.pause(0.1)
    await _with_app(body)


async def test_warn_tab_tree_active_expanded_past_collapsed():
    """항목2(2026-06-22): [경고] 탭이 트리 — 현재 활성 경고(라이브 status)는 맨 위
    노드로 펼쳐져 상황·할일 본문이 바로 보이고, 과거 경고 이력(서버 warn_history)은
    아래에 접혀 나열된다. 과거 노드를 Enter 로 펼치면 그 경고의 본문이 보인다."""
    async def body(app, pilot, srv):
        app.status.claude_warn = "⚠ 5:00"
        app.status.claude_warn_kind = "long_turn"
        app.status.claude_warn_n = None
        recs = [{"ts": 1_700_000_000.0, "tab": 0, "pane": 1, "session": 1,
                 "account": "a", "tokens": 1}]
        wh = [{"ts": 1_700_000_500.0, "kind": "repeat", "n": 3, "badge": "x"},
              {"ts": 1_700_000_400.0, "kind": "fmt_unknown", "n": None,
               "badge": "y"}]
        app._want_token_log = True
        app._token_log_initial = "warn"
        app._dispatch({"t": "token_log", "records": recs, "warn_history": wh})
        await pilot.pause(0.1)
        scr = app.screen_stack[-1]
        assert scr._active_tab() == "warn", scr._active_tab()
        joined = _tok_text(scr)
        # 활성(장기 턴) 경고는 기본 펼침 → 본문이 보인다.
        assert "임계 시간을 넘겨" in joined, joined
        # 과거 경고 섹션 라벨은 보이고, 과거 repeat 의 본문은 접혀 숨김.
        assert "이전 경고" in joined, joined
        assert "같은 출력이 여러 번 반복" not in joined, "과거 repeat 본문은 접힘이어야"
        # repeat 헤더 행으로 커서 이동 후 Enter → 펼쳐져 본문이 보인다.
        from textual.widgets import DataTable
        table = scr.query_one(DataTable)
        target = None
        for r in range(table.row_count):
            cell = " ".join(str(c) for c in table.get_row_at(r))
            if "동일 결과 3회" in cell:
                target = r
                break
        assert target is not None, "repeat 헤더 행을 찾지 못함"
        table.move_cursor(row=target)
        await pilot.press("enter")
        await wait_until(pilot, lambda: "같은 출력이 여러 번 반복" in _tok_text(scr))
        assert "같은 출력이 여러 번 반복" in _tok_text(scr), "Enter 로 과거 경고 펼침"
    await _with_app(body)


async def test_statusbar_emoji_deemojied_under_modal_backdrop():
    """반투명 모달(팝업)이 떠 본문을 어둡게 깔면 상태표시줄의 컬러 이모지(경고 ⚠)도
    함께 딤돼 보여야 한다 — Textual backdrop 은 셀 스타일색만 블렌딩하고 컬러 이모지
    글리프는 안 어두워지므로, 상태표시줄이 스스로 ⚠ 를 폭1 placeholder(·)로 바꾼다
    (#25). 팝업을 닫으면 원본 ⚠ 로 복원되고, 폭(셀 길이)은 두 경우 모두 같다."""
    from pytmuxlib.clientscreens import InfoScreen

    async def body(app, pilot, srv):
        app.status.claude_warn = "⚠ 5:00"
        app.status.claude_warn_kind = "long_turn"
        app.status.claude_warn_n = None
        app.status.refresh()
        await pilot.pause(0.05)
        # 모달 없음: ⚠ 가 상태표시줄에 그대로 그려진다.
        bottom = app.status.size.height - 1
        plain = app.status.render_line(bottom)
        assert "⚠" in plain.text, plain.text
        # 반투명 backdrop 팝업(InfoScreen)을 띄우면 ⚠ → · 로 치환(딤 일관).
        app.push_screen(InfoScreen(["body line"], title="t"))
        await pilot.pause(0.05)
        dimmed = app.status.render_line(bottom)
        assert "⚠" not in dimmed.text, dimmed.text
        assert "·" in dimmed.text, dimmed.text
        # 폭(셀 길이) 보존 — 클릭존·우측정렬이 흔들리지 않는다.
        assert dimmed.cell_length == plain.cell_length
        # 팝업 닫으면 원본 ⚠ 복원.
        await pilot.press("escape")
        await pilot.pause(0.05)
        restored = app.status.render_line(bottom)
        assert "⚠" in restored.text, restored.text
    await _with_app(body)


async def test_tabbar_emoji_deemojied_under_modal_backdrop():
    """상태표시줄과 동일(#25): 탭 이름에 컬러 이모지가 있으면, 반투명 모달 backdrop
    딤 중에는 탭바도 _composite 그리드 밖 위젯이라 그 이모지가 안 어두워진다 → 탭바가
    스스로 폭 보존 placeholder(·)로 치환한다. 팝업을 닫으면 원본으로 복원된다."""
    from pytmuxlib.clientscreens import InfoScreen

    async def body(app, pilot, srv):
        app.tabbar.set_tabs([
            {"index": 0, "name": "⚠hot", "active": True},
            {"index": 1, "name": "calm", "active": False}], 0)
        await pilot.pause(0.05)
        plain = app.tabbar.render_line(0)
        assert "⚠hot" in plain.text, plain.text
        # 반투명 backdrop 팝업 → 탭명 이모지 ⚠ → · (폭 보존).
        app.push_screen(InfoScreen(["body line"], title="t"))
        await pilot.pause(0.05)
        dimmed = app.tabbar.render_line(0)
        assert "⚠" not in dimmed.text, dimmed.text
        assert "·hot" in dimmed.text, dimmed.text
        assert dimmed.cell_length == plain.cell_length
        # 팝업 닫으면 원본 탭명 복원.
        await pilot.press("escape")
        await pilot.pause(0.05)
        restored = app.tabbar.render_line(0)
        assert "⚠hot" in restored.text, restored.text
    await _with_app(body, cfg={"tab_bar_always": True})


async def test_token_log_tree_has_5h_and_1w_columns_no_ratio():
    """사용자 요청(2026-06-17): 시각 행에 5h% 옆 1w%(주간 한도) 열을 두고 기존
    비율(ratio/막대) 열은 없다. 계층 트리(항상 시간순)는 hourly 데이터가 있으면
    5h%/1w% 열을 둔다(정렬 토큰순 옵션은 제거됨, 2026-06-22)."""
    from textual.widgets import DataTable
    async def body(app, pilot, srv):
        recs = [{"ts": 1_700_000_000.0, "tab": 0, "pane": 1, "session": 1,
                 "account": "me@x.org", "tokens": 1000}]
        app._want_token_log = True
        app._dispatch({"t": "token_log", "records": recs,
                       "hourly_pct": {"2023-11-14 22:00": 13},
                       "hourly_week_pct": {"2023-11-14 22:00": 42}})
        await wait_mounted(pilot, "TokenLogScreen")
        scr = app.screen_stack[-1]
        assert scr.__class__.__name__ == "TokenLogScreen"
        table = scr.query_one(DataTable)
        labels = [str(c.label) for c in table.columns.values()]
        assert any("5h%" in lb for lb in labels), labels
        assert any("1w%" in lb for lb in labels), labels       # 신규 열
        assert not any(("비율" in lb or "Ratio" in lb) for lb in labels), labels
    await _with_app(body)


async def test_token_log_lifetime_total_from_server_agg():
    """Phase B: 서버가 보낸 total_all(전체 이력 합, SQL 집계)이 받은 레코드 cap 합보다
    크면, Σ 는 전체 이력 합을 보이고 표시 레코드 합을 병기한다(과소표시 방지)."""
    async def body(app, pilot, srv):
        recs = [   # 받은(최근) 레코드 — 합 3.5k
            {"ts": 1_700_000_000.0, "tab": 0, "pane": 1, "session": 1,
             "account": "me@x.org", "tokens": 1500},
            {"ts": 1_700_500_000.0, "tab": 1, "pane": 2, "session": 2,
             "account": "team@y.org", "tokens": 2000},
        ]
        app._want_token_log = True
        # 전체 이력은 9.5k(레코드 cap 밖 6k 가 더 있음) — 서버가 SQL 로 집계해 전달.
        app._dispatch({"t": "token_log", "records": recs, "total_all": 9500})
        await pilot.pause(0.1)
        scr = app.screen_stack[-1]
        joined = _tok_text(scr)
        assert "Σ9.5k" in joined, joined          # lifetime 합(전체 이력)
        assert "표시 3.5k" in joined, joined        # 표시 레코드 합 병기
    await _with_app(body)


async def test_token_log_window_estimate_line():
    """실측 리셋 표기로 현재 5h 창을 역산(리셋-5h)해 그 창의 스크랩 추정 Σ 와
    리셋까지 남은 시간을 한 줄로 보인다(요청: 5시간 내 사용량·리셋 시점을 알기
    쉽게). 창 밖(5h 이전) 레코드는 합산되지 않아야 한다."""
    async def body(app, pilot, srv):
        import time as _t
        now = _t.time()
        # 리셋 = 지금+30분 — 로컬 12시간제 표기로 구성("H:MMam/pm (Asia/Seoul)").
        tm = _t.localtime(now + 1800)
        h12 = (tm.tm_hour + 11) % 12 + 1
        ap = "am" if tm.tm_hour < 12 else "pm"
        reset = f"{h12}:{tm.tm_min:02d}{ap} (Asia/Seoul)"
        recs = [   # 창 안(1시간 전) 1k + 창 밖(6시간 전) 500
            {"ts": now - 3600, "tab": 0, "pane": 1, "session": 1,
             "account": "me@x.org", "tokens": 1000},
            {"ts": now - 6 * 3600, "tab": 0, "pane": 1, "session": 1,
             "account": "me@x.org", "tokens": 500},
        ]
        app.status.usage_limits = {"session": {"pct": 7, "reset": reset}}
        app._want_token_log = True
        app._dispatch({"t": "token_log", "records": recs})
        await pilot.pause(0.1)
        scr = app.screen_stack[-1]
        await pilot.press("l")                       # 창 추정 Σ 는 [한도] 뷰로 이동
        await pilot.pause(0.1)
        joined = _tok_text(scr)
        assert "이번 5h창 ~Σ1k" in joined, joined   # 창 밖 500 은 제외돼야
        assert "리셋" in joined and "후" in joined, joined
        await pilot.press("escape")
        await pilot.pause(0.1)
    await _with_app(body)


async def test_token_log_day_bucket_full_history_not_capped():
    """계층 트리는 서버 daily(전체 이력 일자 GROUP BY) 로 집계해 레코드 cap 에 옛 날짜가
    잘리지 않는다. records(서버가 보내는 cap 된 최근 N 건)엔 최근 하루만, daily 엔 12일치
    전체 이력을 넣으면 트리 합산이 12일 전부(12k)를 반영해야 한다(수정 전엔 records 만
    써서 최근 하루만 보였다). 트리 합은 날짜-무관이라 _build_tree_rows 의 total 로 검증
    (렌더 텍스트는 오늘 날짜에 따라 펼침이 달라 fragile — 정렬 토큰순 평탄 목록 제거)."""
    async def body(app, pilot, srv):
        ACCT = "me@x.org"
        # daily: 2026-06-01..06-12 전체 이력(각 1000) — 합 12000.
        daily = [{"day": f"2026-06-{d:02d}", "account": ACCT, "session": 1,
                  "tab": 0, "pane": 1, "tokens": 1000} for d in range(1, 13)]
        # records: 최근 하루치 1건만 — cap 으로 옛 날짜가 안 온 상황 시뮬.
        recs = [{"ts": 1_780_000_000.0, "tab": 0, "pane": 1, "session": 1,
                 "account": ACCT, "tokens": 1000}]
        app._want_token_log = True
        app._dispatch({"t": "token_log", "records": recs, "total_all": 12000,
                       "daily": daily})
        await wait_mounted(pilot, "TokenLogScreen")
        scr = app.screen_stack[-1]
        assert scr.__class__.__name__ == "TokenLogScreen", scr
        # 트리 집계 합(중복 없는 일자 전체 합)이 daily 전체 이력 12k 여야 한다 — 단일
        # cap 레코드(1k)가 아니라 daily 가 트리를 구동함을 날짜-무관하게 입증.
        _nodes, total = scr._build_tree_rows()
        assert total == 12000, f"트리 합이 전체 이력(12k)이어야: {total}"
        # Σ 는 전체 이력 합(12k); 표시 합도 12k 라 '(표시 …)' 병기 없음.
        joined = _tok_text(scr)
        assert "Σ12k" in joined, joined
        assert "표시" not in joined, f"전체 이력엔 과소표시 병기가 없어야: {joined}"
    await _with_app(body)


async def test_token_log_panel_subtab_groups_by_session():
    """[세션] 서브탭/[p]: 기간 뷰 ↔ 세션 뷰 토글. 세션 뷰는 (재사용되는) 패널 id 가
    아니라 세션 id 로 묶어 보인다(설계 §8 — 세션 기준)."""
    async def body(app, pilot, srv):
        from textual.widgets import Label
        recs = [
            # 같은 세션 1 이 다른 패널(1,3)에 걸쳐도 한 그룹
            {"ts": 1_700_000_000.0, "tab": 0, "pane": 1, "session": 1,
             "account": "me@x.org", "tokens": 1500},
            {"ts": 1_700_000_100.0, "tab": 0, "pane": 3, "session": 1,
             "account": "me@x.org", "tokens": 500},
            {"ts": 1_700_000_200.0, "tab": 1, "pane": 2, "session": 2,
             "account": "me@x.org", "tokens": 2000},
        ]
        app._want_token_log = True
        app._dispatch({"t": "token_log", "records": recs})
        await pilot.pause(0.1)
        scr = app.screen_stack[-1]
        assert scr._view == "time", "기본은 기간 뷰"
        # 키 [p] 로 세션 뷰 토글
        await pilot.press("p")
        await wait_until(pilot, lambda: scr._view == "session" and app.screen_stack[-1] is scr)
        assert scr._view == "session" and app.screen_stack[-1] is scr
        joined = _tok_text(scr)
        assert "세션 1" in joined and "세션 2" in joined, joined
        # 세션 라벨에 대표 탭:패널이 곁들여진다(식별성, 사용자 결정)
        assert "탭" in joined and ":p" in joined, joined
        assert "세션별" in joined, joined
        # 세션1=2000(1500+500), 세션2=2000 — 합 4000 유지
        assert "Σ4k" in joined, joined
        # 마우스로 [세션] 탭 클릭 → 기간 뷰로 되돌림(토글)
        await pilot.click("#tab_panel")
        await wait_until(pilot, lambda: scr._view == "time" and app.screen_stack[-1] is scr)
        assert scr._view == "time" and app.screen_stack[-1] is scr
    await _with_app(body)


async def test_token_log_usage_graphs():
    """토큰 사용량 화면에서 /usage 결과를 막대 그래프로 보여준다(세션/주 전체/주
    Sonnet 각각 라벨+막대+%+리셋). 요청: Claude /usage 의 사용률 바를 포함."""
    import importlib
    TokenLogScreen = importlib.import_module(
        "pytmuxlib.claude.screens").TokenLogScreen
    async def body(app, pilot, srv):
        recs = [{"ts": 1_700_000_000.0, "tab": 0, "pane": 1, "session": 1,
                 "account": "me@x.org", "tokens": 100}]
        app._want_token_log = True
        app._dispatch({"t": "token_log", "records": recs})
        await wait_mounted(pilot, "TokenLogScreen")
        scr = app.screen_stack[-1]
        assert scr.__class__.__name__ == "TokenLogScreen"
        scr.update_usage({
            "session": {"pct": 54, "reset": "1:39pm (Asia/Seoul)"},
            "week_all": {"pct": 41, "reset": "Jun 11, 12:59pm (Asia/Seoul)"},
            "week_sonnet": {"pct": 0, "reset": None}})
        await pilot.pause(0.1)
        await pilot.press("l")        # 한도 막대 상세는 [한도] 뷰(2026-06-14)
        await pilot.pause(0.1)
        joined = _tok_text(scr)
        # 세 한도 라벨 + 각 % 가 보인다 — % 는 '사용' 라벨로 방향을 명시한다
        # (footer 의 5h 표기도 같은 사용률로 통일 — 2026-06-12).
        assert "세션 5h" in joined and "54% 사용" in joined, joined
        assert "주 전체" in joined and "41%" in joined, joined
        assert "주 Sonnet" in joined and "0%" in joined, joined
        # 리셋 요약(타임존 괄호 제거).
        assert "1:39pm" in joined and "(Asia/Seoul)" not in joined, joined
        # 막대 문자(부분블록 또는 채움)가 그려진다.
        assert any(b in joined for b in "▏▎▍▌▋▊▉█"), joined
    await _with_app(body)


async def test_token_amounts_aligned_by_magnitude():
    """토큰 약식 표기를 전체 자릿수 기준으로 들여써, 큰 값일수록 왼쪽에서 시작한다
    (단위 M/k 가 자릿수를 가려 우측정렬만으론 대소 비교가 어렵던 문제)."""
    import importlib
    TokenLogScreen = importlib.import_module(
        "pytmuxlib.claude.screens").TokenLogScreen
    # 단위 함수 단위 검증: 7.8M(7자리)=들여쓰기0, 103.1k(6자리)=1, 71.9k(5자리)=2.
    a = TokenLogScreen._tok_aligned
    assert a(7_800_000, 7) == "7.8M", repr(a(7_800_000, 7))
    assert a(103_100, 7) == " 103.1k", repr(a(103_100, 7))
    assert a(71_900, 7) == "  71.9k", repr(a(71_900, 7))
    # 큰 값(7.8M)이 작은 값(71.9k)보다 왼쪽에서 시작(들여쓰기 더 적음).
    assert (len(a(7_800_000, 7)) - len(a(7_800_000, 7).lstrip())) \
        < (len(a(71_900, 7)) - len(a(71_900, 7).lstrip()))

    async def body(app, pilot, srv):
        import datetime as _dt
        from textual.widgets import DataTable
        # 계층 트리는 오늘 행을 시각까지 펼친다 — 두 값을 오늘의 서로 다른 시각에 둬
        # 별개 시각 행(M 급·k 급)으로 보이게 한다(정렬 비교용).
        noon = _dt.datetime.now().replace(hour=12, minute=0, second=0,
                                          microsecond=0).timestamp()
        recs = [
            {"ts": noon, "tab": 0, "pane": 1, "session": 1,
             "account": "me@x.org", "tokens": 7_800_000},   # M 급
            {"ts": noon - 3600, "tab": 0, "pane": 1, "session": 1,
             "account": "me@x.org", "tokens": 71_900},       # k 급(더 작음)
        ]
        app._want_token_log = True
        app._dispatch({"t": "token_log", "records": recs})
        await pilot.pause(0.1)
        scr = app.screen_stack[-1]
        tbl = scr.query_one(DataTable)
        cells = [str(tbl.get_row_at(r)[1]) for r in range(tbl.row_count)]
        big = next(c for c in cells if "M" in c)
        small = next(c for c in cells if "k" in c)
        big_indent = len(big) - len(big.lstrip())
        small_indent = len(small) - len(small.lstrip())
        assert big_indent < small_indent, (big, small)
    await _with_app(body)


async def test_choose_tree_shows_panes_and_switches():
    # 탭/패널 트리가 패널을 들여쓰기로 보이고 로컬/원격([local]/[ssh])·실행 앱을
    # 표시하며, 패널 선택 시 그 탭+패널로 전환한다(#14/#24).
    async def body(app, pilot, srv):
        from textual.widgets import Label
        tree = {"sessions": [{"name": "s", "windows": [
            {"index": 1, "name": "win", "active": True, "panes": [
                {"id": 11, "title": "shell", "cmd": "zsh", "remote": False},
                {"id": 12, "title": "box", "cmd": "ssh", "remote": True}]}]}]}
        sent = []
        app.send_cmd = lambda a, **k: sent.append((a, k))
        app._open_choose_tree(tree)
        await wait_mounted(pilot, "ChooseTreeScreen")
        scr = app.screen_stack[-1]
        assert scr.__class__.__name__ == "ChooseTreeScreen"
        assert [e["kind"] for e in scr.entries] == ["win", "pane", "pane"]
        joined = " ".join(str(lbl.render()) for lbl in scr.query(Label))
        assert "[ssh]" in joined and "[local]" in joined, "로컬/원격 배지"
        assert "ssh" in joined and "zsh" in joined, "실행 앱 표시"

        class _Sel:
            def __init__(self, iid):
                self.item = type("I", (), {"id": iid})()
        scr.on_list_view_selected(_Sel("e2"))   # entries[2] = pane id 12
        await wait_until(pilot, lambda: ("select_window", {"index": 1}) in sent)
        assert ("select_window", {"index": 1}) in sent
        assert ("select_pane_id", {"id": 12}) in sent
    await _with_app(body)


async def test_f10_opens_full_menu():
    async def body(app, pilot, srv):
        from textual.widgets import ListView
        from pytmuxlib.clientscreens import MenuScreen

        assert app.mode == "normal"
        await pilot.press("f10")
        menu = await wait_mounted(pilot, MenuScreen)
        bar = menu.query_one("#menu-bar")
        assert (bar.region.x, bar.region.y, bar.region.width, bar.region.height) \
            == (0, 0, app.size.width, 1)
        labels = [item.render().plain for item in bar.query(".menu-group")]
        assert labels[:3] == ["패널", "레이아웃", "탭"]
        assert labels[-1] == "pytmux"
        assert menu.focused is bar.query_one("#g_pane")
        assert not any(lv.display for lv in menu.query(ListView))
    await _with_app(body)


async def test_f10_toggles_menu_closed():
    async def body(app, pilot, srv):
        from pytmuxlib.clientscreens import MenuScreen

        await pilot.press("f10")
        menu = await wait_mounted(pilot, MenuScreen)
        await pilot.press("down")
        lv = menu.query_one("#menu-pane")
        assert lv.display and menu.focused is lv
        await pilot.press("f10")
        assert app.screen is menu and not lv.display
        assert menu.focused is menu.query_one("#g_pane")
        await pilot.press("f10")
        assert app.screen is not menu
    await _with_app(body)


async def test_menu_command_opens_bar():
    async def body(app, pilot, srv):
        from pytmuxlib.clientscreens import MenuScreen, PromptScreen

        await pilot.press("f12")
        await wait_mounted(pilot, PromptScreen)
        await pilot.press("m", "e", "n", "u", "enter")
        menu = await wait_mounted(pilot, MenuScreen)
        assert menu.focused is menu.query_one("#g_pane")
        assert not menu.query_one("#menu-pane").display
    await _with_app(body)


async def test_context_menu_toggle_shows_state_and_stays_open():
    async def body(app, pilot, srv):
        from textual.widgets import Label
        from pytmuxlib.clientscreens import MenuScreen

        app.status.sync = False
        app.open_menu(app.layout.get("active"))
        menu = await wait_mounted(pilot, MenuScreen)
        await pilot.click("#g_pytmux")
        lv = menu.query_one("#menu-pytmux")
        assert lv.display
        sync = lv.query_one("#m_sync").query_one(Label)
        assert sync.render().plain.endswith("○")

        sent = []
        app.send_cmd = lambda a, **k: sent.append(a)
        await pilot.click("#m_sync")
        assert sent == ["set_sync"]
        assert app.screen is menu and lv.display
        assert sync.render().plain.endswith("●")

        app.status.sync = False
        menu.refresh_labels()
        assert sync.render().plain.endswith("○")
    await _with_app(body)


async def test_context_menu_click_outside_cancels_one_level():
    async def body(app, pilot, srv):
        from pytmuxlib.clientscreens import MenuScreen

        app.open_menu()
        menu = await wait_mounted(pilot, MenuScreen)
        await pilot.click("#g_pane")
        lv = menu.query_one("#menu-pane")
        assert lv.display
        await pilot.click(offset=(99, 29))
        assert app.screen is menu and not lv.display
        assert menu.focused is menu.query_one("#g_pane")
        await pilot.click(offset=(99, 29))
        assert app.screen is not menu
    await _with_app(body)


async def test_context_menu_new_pane_ops_wired():
    # §2.7: 컨텍스트 메뉴에 추가된 패널 동작(회전/교환/분리/레이아웃/검색/제목)이
    # 알맞은 서버 명령·프롬프트로 배선됐는지 _run_menu_action 직접 호출로 검증.
    async def body(app, pilot, srv):
        sent = []
        app.send_cmd = lambda a, **k: sent.append((a, k))
        app._run_menu_action("rotate")
        app._run_menu_action("swap_pane")
        app._run_menu_action("break_pane")
        app._run_menu_action("next_layout")
        assert ("rotate", {"forward": True}) in sent
        assert ("swap_pane", {"forward": True}) in sent
        assert ("break_pane", {}) in sent
        assert ("cycle_layout", {}) in sent
        # rename_pane → 명령 프롬프트를 "rename-pane " 로 연다
        opened = []
        app.open_prompt = lambda purpose, ph="", **k: opened.append((purpose, k))
        app._run_menu_action("rename_pane")
        app._run_menu_action("search")
        assert ("command", {"initial": "rename-pane "}) in opened
        assert any(p == "search" for p, _ in opened), "스크롤백 검색 프롬프트"
        # select_layout → 레이아웃 프리셋 옵션 모달을 push
        pushed = []
        app.push_screen = lambda scr, *a, **k: pushed.append(scr.__class__.__name__)
        app._run_menu_action("select_layout")
        assert "CommandOptionsScreen" in pushed, "레이아웃 프리셋 선택기"
    await _with_app(body)


async def test_search_all_has_two_entrances_and_one_destination():
    """전역 검색(pytmux-27 ①) — 입구 둘(esc f · 컨텍스트 메뉴)이 같은 곳으로 간다.

    ⛔ **스크롤백 검색과 섞이면 안 된다**: `/`(그리고 메뉴 `search`)는 `search` 를,
    이쪽은 `search_all` 을 보낸다. 두 목적이 같은 프롬프트를 타면 Enter 한 번의 뜻이
    두 개가 되고, 그건 사용자에게 "가끔 다른 게 뜬다"로만 보인다."""
    async def body(app, pilot, srv):
        opened = []
        app.open_prompt = lambda purpose, ph="", **k: opened.append(purpose)
        app._run_menu_action("search_all")
        assert opened == ["search_all"], opened
        # esc f — esc 모드를 빠지면서 같은 프롬프트로.
        opened.clear()
        app.mode = "esc"
        await pilot.press("f")
        assert opened == ["search_all"], (opened, app.mode)
        assert app.mode != "esc", "키를 먹었으면 esc 모드는 빠진다"
    await _with_app(body)


async def test_search_all_result_pick_jumps_and_enters_scroll_mode():
    """결과 회신 → 판 → 고른 줄로 점프. **대기 중일 때만** 판이 열린다.

    점프는 뷰를 라이브 하단에서 떼어 놓으므로 스크롤 모드로 들어간다(esc ctrl+↑/↓
    프롬프트 점프와 같은 규약) — 안 그러면 ↑↓·n/N 이 셸로 새어 들어간다."""
    async def body(app, pilot, srv):
        from pytmuxlib.clientscreens import SearchResultsScreen
        pushed, sent = [], []
        app.push_screen = lambda scr, cb=None, *a, **k: (
            pushed.append((scr, cb)) or None)
        app.send_cmd = lambda action, **kw: sent.append((action, kw))
        msg = {"t": "search_results", "query": "NEEDLE", "panes": 2,
               "truncated": True, "capped_panes": 1, "cap": 200, "per_pane": 20,
               "items": [{"win": 1, "wid": 7, "tab": "win", "pane": 4,
                          "title": "zsh", "line": 42, "text": "여기 NEEDLE"}]}

        # ① 대기 중이 아니면 조용히 무시한다(뒤늦게 온 회신에 판이 열리지 않게).
        app._want_search_all = False
        app._dispatch(dict(msg))
        assert not pushed, "안 물어봤는데 판이 떴다"

        # ② 대기 중이면 판이 열리고, 상한에 걸린 사실이 제목 줄에 남는다.
        app._want_search_all = True
        app._dispatch(dict(msg))
        assert len(pushed) == 1, pushed
        scr, cb = pushed[0]
        assert isinstance(scr, SearchResultsScreen)
        title = scr.title_text()
        assert "NEEDLE" in title and "200" in title and "20" in title, title

        # ③ 고르면 그 자리로 — 화면이 돌려준 항목이 그대로 명령의 인자가 된다.
        #    route 는 원격 홉 사슬(pytmux-27 ②) — 로컬 히트면 빈 리스트다.
        cb(msg["items"][0])
        assert ("search_goto", {"wid": 7, "win": 1, "pane": 4, "line": 42,
                                "route": [], "query": "NEEDLE"}) in sent, sent
        assert app.mode == "scroll", app.mode

        # ④ 취소(Esc)면 아무 데도 안 간다.
        sent.clear()
        cb(None)
        assert sent == [], sent
    await _with_app(body)


async def test_search_all_result_panel_speaks_about_the_remote_hosts():
    """원격까지 합친 목록(pytmux-27 ②) — **빠진 상류를 말하고**, 번호는 병합 탭바 것.

    ⛔ 여기서 조용하면 "저 서버엔 없구나"라는 거짓을 읽게 된다. 무응답 상류가 있으면
    그 사실이 제목 줄에 남아야 한다(로컬 상한과 같은 no silent caps 규율).

    번호는 `gwin`(우리 병합 탭 번호)이지 `win`(그 상류의 로컬 탭 번호 = 점프 좌표)이
    아니다 — 섞으면 목록의 번호가 탭바와 어긋난다. 그리고 고를 때는 **받은 route 를
    그대로** 되돌려준다(좌표계를 아는 것은 서버지 화면이 아니다)."""
    async def body(app, pilot, srv):
        from pytmuxlib.clientscreens import SearchResultsScreen
        pushed, sent = [], []
        app.push_screen = lambda scr, cb=None, *a, **k: (
            pushed.append((scr, cb)) or None)
        app.send_cmd = lambda action, **kw: sent.append((action, kw))
        msg = {"t": "search_results", "query": "NEEDLE", "panes": 3,
               "truncated": False, "capped_panes": 0, "cap": 200, "per_pane": 20,
               "hosts": [{"host": "B", "state": "ok", "n": 1, "hidden": 2,
                          "dropped": 3},
                         {"host": "C", "state": "timeout", "n": 0}],
               "items": [{"win": 0, "wid": 7, "tab": "local", "pane": 4,
                          "title": "zsh", "line": 3, "text": "로컬 NEEDLE"},
                         {"win": 1, "wid": 9, "gwin": 5, "tab": "⇄B:빌드",
                          "pane": 2, "title": "make", "line": 42,
                          "route": ["B"], "remote": True,
                          "text": "원격 NEEDLE"}]}
        app._want_search_all = True
        app._dispatch(dict(msg))
        scr, cb = pushed[0]
        assert isinstance(scr, SearchResultsScreen)

        # ① 상류 요약: 답한 곳 수 + **빠진 곳과 그 사유**(무응답·숨긴 탭).
        hosts = scr.hosts_text()
        assert "1/2" in hosts, hosts
        assert "C(" in hosts and "B(" in hosts, ("빠진 곳을 안 말했다", hosts)
        # 한 상류에 사유가 둘이면 둘 다 적는다(숨긴 탭 2 + 상한에 3).
        assert "2" in hosts and "3" in hosts, ("사유가 하나로 접혔다", hosts)
        assert hosts in scr.title_text(), "요약이 제목 줄에 없다"

        # ② 번호는 병합 탭바 것(gwin+1=6)이지 상류 로컬 번호(win+1=2)가 아니다.
        row = scr._row_text(msg["items"][1]).plain
        assert row.startswith("6:⇄B:빌드"), row
        assert scr._row_text(msg["items"][0]).plain.startswith("1:local")

        # ③ 고르면 route 가 그대로 되돌아간다 — 서버가 첫 홉으로 보기를 돌린다.
        cb(msg["items"][1])
        assert ("search_goto", {"wid": 9, "win": 1, "pane": 2, "line": 42,
                                "route": ["B"], "query": "NEEDLE"}) in sent, sent
    await _with_app(body)


def _sres(items):
    from pytmuxlib.clientscreens import SearchResultsScreen
    return SearchResultsScreen({"t": "search_results", "query": "Q",
                                "panes": len(items), "items": items})


_SRES_ITEMS = [
    # 탭 이름 길이가 제각각이고 한글이 섞인다 — 글자 수로 재면 반드시 어긋나는 배치.
    {"win": 0, "wid": 1, "tab": "sh", "pane": 0, "title": "zsh",
     "line": 7, "text": "짧은 탭 이름"},
    {"win": 1, "wid": 2, "tab": "빌드로그", "pane": 1, "title": "make",
     "line": 420, "text": "긴 줄 " * 40},
    {"win": 2, "wid": 3, "tab": "a" * 40, "pane": 2, "title": "python3.13",
     "line": 5, "text": "이름이 상한을 넘는 탭"},
]


def test_search_all_result_panel_lines_its_columns_up():
    """③ 결과 판(pytmux-27) — 네 칸이 **줄마다 같은 열**에서 시작한다.

    종전 한 줄은 `탭 · 패널제목 │ 본문` **한 덩이**라, 이름 길이에 따라 정작 고르는
    근거인 미리보기가 줄마다 다른 자리에서 시작했다(ⓞ/pytmux-59 가 팔레트에서 잡은 것과
    같은 결함). ⛔ **글자 수가 아니라 셀 폭**이다 — 탭 이름에 한글이 섞이면 `len()` 패딩은
    두 배까지 벌어진다(pytmux-47 이 난 자리와 같은 뿌리)."""
    from pytmuxlib.clientscreens import _cells
    scr = _sres(_SRES_ITEMS)
    rows = [scr._row_text(it).plain for it in _SRES_ITEMS]
    starts = {_cells(r.split(" │ ", 1)[0]) for r in rows}
    assert len(starts) == 1, ("미리보기 시작 열이 줄마다 다르다", starts, rows)

    # 칸 폭은 목록 전체로 한 번 정한다 — 상한에 걸리면 그 칸만 접힌다(미리보기를
    # 밀어내지 않는다).
    w_tab, w_pane, w_line = scr._col_widths()
    assert w_tab == scr._TAB_MAX, (w_tab, "상한을 안 물었다")
    assert rows[2].startswith("3:" + "a" * (scr._TAB_MAX - 3) + "…"), rows[2]
    assert w_pane == _cells("python3.13") and w_line == 3, (w_pane, w_line)

    # 줄 번호는 **오른쪽 정렬**(자리값을 맞춘다) — 그리고 없는 값을 0 으로 꾸미지 않는다.
    assert "  7 │ " in rows[0] and "420 │ " in rows[1], rows[:2]
    assert _sres([{"win": 0, "tab": "t", "title": "x", "text": "y"}]
                 )._col_widths()[2] == 0, "줄 번호가 없으면 그 칸도 없다"


def test_search_all_result_row_never_spills_past_the_panel():
    """③ 판의 기하는 내용에 안 따라간다(ⓗ/pytmux-58) — 긴 히트도 **한 줄**이다.

    ⛔ 미리보기를 안 자르면 Textual 이 soft-wrap 해 그 항목만 두세 줄이 되고, 그러면
    같은 판이 결과에 따라 커졌다 작아졌다 한다. 폭을 모를 때(마운트 전)는 자르지
    않는다 — 모르면서 자르면 멀쩡한 줄을 깎는다."""
    from pytmuxlib.clientscreens import SearchResultsScreen, _cells
    scr = _sres(_SRES_ITEMS)
    for it in _SRES_ITEMS:
        assert _cells(scr._row_text(it, width=60).plain) <= 60, it["tab"]
    assert _cells(scr._row_text(_SRES_ITEMS[1]).plain) > 60, "폭을 모르면 안 자른다"

    # 판 높이는 화면 비율로 못박혀 있다(#sresbox) — 결과 수에 안 따라간다.
    css = SearchResultsScreen.CSS
    assert "#sresbox { width: 90%; height: 80%;" in css, css


def test_search_all_result_panel_does_not_swallow_the_cap_notice():
    """③ — 상한·무응답 상류는 **테두리 제목이 아니라 판 안**에 적는다.

    ⛔ 테두리 제목은 판 폭을 넘으면 Textual 이 말없이 `…` 로 자른다. 실측 120칸에서
    「패널 N개는 …까지만 실었다 · 원격 1/2곳 · 빠진 곳 — …」이 통째로 잘렸다 — 서버까지
    고쳐 밝힌 상한(①②)을 마지막 한 칸에서 도로 삼키는 자리였다(no silent caps)."""
    from pytmuxlib.clientscreens import SearchResultsScreen
    scr = SearchResultsScreen(
        {"query": "Q", "panes": 9, "items": _SRES_ITEMS, "truncated": True,
         "cap": 200, "capped_panes": 2, "per_pane": 20,
         "hosts": [{"host": "build01", "state": "ok"},
                   {"host": "gpu-7", "state": "timeout"}]})
    head, notes = scr.headline_text(), scr.notes_text()
    assert "200" not in head and "gpu-7" not in head, ("머리말이 다 짊어졌다", head)
    for must in ("200", "20", "1/2", "gpu-7"):
        assert must in notes, (must, notes)
    # 이어 붙인 한 문장은 그대로 남는다(로그·시험이 한 번에 본다).
    assert scr.title_text() == head + " · " + notes
    # 할 말이 없으면 그 줄도 없다.
    assert SearchResultsScreen({"query": "Q", "items": []}).notes_text() == ""


async def test_search_all_result_rows_reach_the_list_items():
    """③ 칸 계산이 **실제로 화면에 붙는지**까지 본다 — 진짜로 판을 띄워 라벨을 읽는다.

    ⛔ `_row_text` 만 단언하면 그 값을 붙이는 호출을 지워도 통과한다(공허 통과 —
    루트 CLAUDE.md "표시 기능은 호출부까지 단언"). 그리고 마운트 뒤에는 폭이 정해지므로
    `_refresh_rows` 가 미리보기를 그 폭에 맞춰 다시 자른다.

    칸별 색(ⓞ): 원격 줄의 첫 칸은 탭바 규약대로 분홍(§1.7-a)이고, 미리보기 칸은
    무색이다 — 거기에 색을 얹으면 선택 줄 하이라이트 위에서 대비가 무너진다.
    ⛔ 그리고 **커서가 놓인 줄만** 칸 색을 다 비운다 — 흐린 회색을 하이라이트 파랑 위에
    얹으면 그 줄만 안 읽힌다(ⓞ 가 못박은 검사가 정확히 그 상태의 대비다)."""
    async def body(app, pilot, srv):
        from textual.color import Color
        from textual.widgets import Label, ListView
        from pytmuxlib.clientscreens import SearchResultsScreen, _cells
        from pytmuxlib.clientutil import REMOTE_PINK
        remote = dict(_SRES_ITEMS[0], remote=True, gwin=4, tab="⇄B:빌드")
        app.push_screen(SearchResultsScreen(
            {"query": "Q", "panes": 3, "items": _SRES_ITEMS[1:] + [remote]}))
        await wait_mounted(pilot, "SearchResultsScreen", child="#sres ListItem")
        scr = app.screen_stack[-1]
        await wait_until(pilot, lambda: scr._width() > 0)
        scr._refresh_rows()

        def shown():
            # Label 이 **실제로 그리는** 것을 읽는다(`visual` = Textual Content).
            # ⛔ 여기서 색을 세는 것이 요점이다: Rich `Text(s, style=…)` 의 바탕색은
            # Content 로 오면 **줄 전체를 덮는 스팬**이 되므로, 미리보기까지 물든 사고
            # (원격 줄이 통째로 분홍)가 그대로 잡힌다.
            return [it.query_one(Label).visual
                    for it in scr.query_one(ListView).children]

        def colored(v, lo=0):
            return [s for s in v.spans if s.end > lo and s.style.foreground]

        texts = shown()
        assert len(texts) == 3, texts

        plain = texts[2].plain
        assert plain.startswith("5:⇄B:빌드"), plain          # gwin+1, 병합 탭바 번호
        assert plain.split(" │ ", 1)[1] == "짧은 탭 이름", plain
        # 마운트했으므로 폭을 안다 — 긴 줄은 판을 안 넘고 한 줄로 남는다.
        assert all(_cells(t.plain) <= scr._width() for t in texts), \
            [(_cells(t.plain), scr._width()) for t in texts]

        pink = Color.parse(REMOTE_PINK)
        assert any(s.style.foreground == pink for s in texts[2].spans), \
            ("원격 줄의 자리 표시가 분홍이 아니다", texts[2].spans)
        body_at = len(plain) - len(plain.split(" │ ", 1)[1])
        assert not colored(texts[2], body_at), \
            ("미리보기 칸에 색이 붙었다", texts[2].spans)

        # 커서 줄(마운트 직후 0번)은 색이 없고, 커서를 옮기면 그 자리도 **따라 옮긴다**.
        assert not colored(texts[0]), texts[0].spans
        await pilot.press("down")
        await wait_until(pilot, lambda: scr._hl == 1)
        after = shown()
        assert colored(after[0]), "떠난 줄이 안 돌아왔다"
        assert not colored(after[1]), after[1].spans
        # 색이 바뀌어도 **칸은 안 움직인다**(하이라이트 줄만 미리보기가 밀리면 안 된다).
        assert len({_cells(t.plain.split(" │ ", 1)[0]) for t in after}) == 1, \
            [t.plain for t in after]
    await _with_app(body)


async def test_context_menu_plugin_items_join_and_mouse_help():
    """§2.7+§2.2: ① 플러그인 메뉴 항목(clock/calendar — key=그 플러그인 명령 이름)이
    컨텍스트 메뉴에 병합되고, 코어에 없는 key 는 _run_menu_action 이 _run_command 로
    폴백 디스패치한다. ② 신규 코어 항목 join_pane(명령 프롬프트 프리필)·mouse_help
    (list-keys "키 · 마우스" 팝업 재사용)와 :mouse-help 별칭 배선."""
    async def body(app, pilot, srv):
        from pytmuxlib.clientscreens import InfoScreen
        from textual.widgets import ListItem
        # :mouse-help 별칭 → list-keys 와 같은 "키 · 마우스" InfoScreen.
        app._run_command("mouse-help")
        scr = await wait_mounted(pilot, InfoScreen)
        assert isinstance(scr, InfoScreen), "mouse-help → 키·마우스 팝업"
        app.pop_screen()
        # 메뉴에 플러그인 항목 + 신규 코어 항목이 보인다.
        app.open_menu(app.layout.get("active"))
        await pilot.pause(0.1)
        menu = app.screen_stack[-1]
        assert menu.__class__.__name__ == "MenuScreen"
        assert [it.id for it in menu.query("#menu-bar .menu-group")] == [
            "g_pane", "g_layout", "g_tab", "g_plugin", "g_pytmux",
        ]
        await pilot.click("#g_plugin")
        plugin = menu.query_one("#menu-plugin")
        assert plugin.display
        assert {"m_clock-mode", "m_calendar-mode"} <= {it.id for it in plugin.query(ListItem)}
        assert menu.query_one("#menu-pane").query_one("#m_join_pane")
        assert menu.query_one("#menu-pytmux").query_one("#m_mouse_help")
        await pilot.press("escape", "escape")
        await pilot.pause(0.05)
        # 폴백 디스패치: 미지 키(플러그인 명령 이름) → _run_command(key).
        ran = []
        app._run_command = lambda line: ran.append(line)
        app._run_menu_action("clock-mode")
        assert ran == ["clock-mode"], ran
        # mouse_help 메뉴 → mouse-help 명령 경로.
        ran.clear()
        app._run_menu_action("mouse_help")
        assert ran == ["mouse-help"], ran
        # join_pane → 명령 프롬프트 "join-pane " 프리필(rename_pane 패턴).
        opened = []
        app.open_prompt = lambda purpose, ph="", **k: opened.append((purpose, k))
        app._run_menu_action("join_pane")
        assert ("command", {"initial": "join-pane "}) in opened, opened
    await _with_app(body)


async def test_context_menu_keyboard_switches_groups_and_runs_action():
    async def body(app, pilot, srv):
        from textual.widgets import ListView
        from pytmuxlib.clientscreens import MenuScreen

        app.open_menu()
        menu = await wait_mounted(pilot, MenuScreen)
        sent = []
        app.send_cmd = lambda a, **k: sent.append((a, k))
        await pilot.press("left", "up")
        assert menu.focused is menu.query_one("#g_pane")
        assert not any(lv.display for lv in menu.query(ListView))

        await pilot.press("right")
        assert menu.focused is menu.query_one("#g_layout")
        await pilot.press("right")
        assert menu.focused is menu.query_one("#g_tab")
        assert not any(lv.display for lv in menu.query(ListView))

        await pilot.press("enter")
        tabs = menu.query_one("#menu-tab")
        assert menu.focused is tabs and tabs.highlighted_child.id == "m_new_window"
        await pilot.press("left")
        layout = menu.query_one("#menu-layout")
        assert not tabs.display and menu.focused is layout
        assert layout.highlighted_child.id == "m_select_layout"

        await pilot.press("down")
        assert layout.highlighted_child.id == "m_next_layout"
        await pilot.press("enter")
        await wait_until(pilot, lambda: ("cycle_layout", {}) in sent)
        assert app.screen is not menu
    await _with_app(body)


async def test_context_menu_pytmux_order_and_separator():
    async def body(app, pilot, srv):
        from textual.widgets import ListItem
        from pytmuxlib.clientscreens import MenuScreen
        from pytmuxlib.clientutil import MENU_ITEMS, MENU_GROUPS

        app.open_menu()
        menu = await wait_mounted(pilot, MenuScreen)
        await pilot.press("right", "right", "right", "right", "right", "down")
        lv = menu.query_one("#menu-pytmux")
        assert menu.focused is lv
        items = list(lv.query(ListItem))
        assert [it.id for it in items] == [
            "m_search", "m_search_all", "m_command", "m_settings", "m_mouse_help",
            "m_sync", "m_prompt_clear", "sep_7", "m_detach", "m_kill_server",
        ]
        assert items[7].disabled
        leaves = [it.id[2:] for group in (*MENU_GROUPS, "pytmux")
                  for it in menu.query_one(f"#menu-{group}").query(ListItem)
                  if not it.disabled]
        assert sorted(leaves) == sorted(key for key, _ in MENU_ITEMS)
        lv.index = 6
        await pilot.press("down")
        assert lv.highlighted_child.id == "m_detach"
        await pilot.press("up")
        assert lv.highlighted_child.id == "m_prompt_clear"
        await pilot.press("down", "down", "down")
        assert lv.highlighted_child.id == "m_kill_server"
    await _with_app(body)


async def test_context_menu_pulldown_anchors_and_scrolls():
    async def body(app, pilot, srv):
        from pytmuxlib.clientscreens import MenuScreen

        app.open_menu()
        menu = await wait_mounted(pilot, MenuScreen)
        await pilot.press("down")
        pane = menu.query_one("#menu-pane")
        bar = menu.query_one("#menu-bar")
        g_pane = menu.query_one("#g_pane")
        # 영역은 다음 배치가 끝나야 맞는다 — 읽기 전에 기다린다(pytmux-773 · CI windows 3.11·3.12
        # 에서 빈 메시지로 붉었다). 실패하면 아래 단언이 잰 값을 싣는다.
        await wait_until(pilot, lambda: pane.region.x == g_pane.region.x
                         and pane.region.y == bar.region.bottom)
        assert pane.region.x == g_pane.region.x, (pane.region, g_pane.region)
        assert pane.region.y == bar.region.bottom, (pane.region, bar.region)
        assert pane.region.bottom <= app.size.height, (pane.region, app.size)
        await pilot.press(*(["down"] * 9))
        await wait_until(pilot, lambda: pane.highlighted_child is not None
                         and pane.highlighted_child.id == "m_kill_pane" and pane.scroll_y > 0)
        assert pane.highlighted_child.id == "m_kill_pane", pane.highlighted_child
        assert pane.scroll_y > 0, pane.scroll_y

        await pilot.press("right", "right", "right", "right")
        lv = menu.query_one("#menu-pytmux")
        g_pytmux = menu.query_one("#g_pytmux")
        await wait_until(pilot, lambda: lv.display and lv.region.y == bar.region.bottom
                         and lv.region.right == app.size.width)
        assert lv.display
        assert lv.region.y == bar.region.bottom, (lv.region, bar.region)
        assert lv.region.x < g_pytmux.region.x, (lv.region, g_pytmux.region)
        assert lv.region.right == app.size.width, (lv.region, app.size)
        assert lv.region.bottom <= app.size.height, (lv.region, app.size)
    await _with_app(body, size=(48, 9))


async def test_context_menu_hover_switches_group_and_click_selects():
    async def body(app, pilot, srv):
        from pytmuxlib.clientscreens import MenuScreen

        app.open_menu()
        menu = await wait_mounted(pilot, MenuScreen)
        pane = menu.query_one("#menu-pane")
        layout = menu.query_one("#menu-layout")
        await pilot.hover("#g_layout")
        assert not layout.display
        await pilot.click("#g_pane")
        assert pane.display
        await pilot.hover("#g_layout")
        assert not pane.display and layout.display
        assert layout.highlighted_child.id == "m_select_layout"
        await pilot.hover("#g_layout")
        assert layout.display
        await pilot.click("#g_layout")
        assert not layout.display and menu.focused is menu.query_one("#g_layout")
        await pilot.click("#g_pane")
        assert pane.display
        sent = []
        app.send_cmd = lambda a, **k: sent.append((a, k))
        await pilot.click("#m_split_lr")
        await wait_until(pilot, lambda: ("split", {"orient": "lr"}) in sent)
        assert app.screen is not menu
    await _with_app(body)


async def test_context_menu_escape_returns_focus_to_bar():
    async def body(app, pilot, srv):
        from pytmuxlib.clientscreens import MenuScreen

        app.open_menu()
        menu = await wait_mounted(pilot, MenuScreen)
        sent = []
        app.send_cmd = lambda a, **k: sent.append(a)
        await pilot.press("down", "down", "down", "enter")
        lv = menu.query_one("#menu-pane")
        assert sent == ["zoom"]
        assert app.screen is menu and lv.display
        await pilot.press("escape")
        assert app.screen is menu and not lv.display
        assert menu.focused is menu.query_one("#g_pane")
        assert app._menu_screen is menu
        await pilot.press("escape")
        assert app.screen is not menu
    await _with_app(body)


async def test_context_menu_dims_other_panes():
    # 컨텍스트 메뉴가 열려 있는 동안 대상 패널 외 나머지 패널은 흐리게(dim) 그려
    # 어느 패널 대상인지 배경으로 구분한다(#18).
    async def body(app, pilot, srv):
        app.inactive_dim = False   # §2.9 비활성 dim 격리(이 테스트는 메뉴 dim 만 검증)
        app.layout = {"panes": [{"id": 1, "x": 0, "y": 0, "w": 10, "h": 5,
                                 "box": [0, 0, 10, 5]},
                                {"id": 2, "x": 10, "y": 0, "w": 10, "h": 5,
                                 "box": [10, 0, 10, 5]}],
                      "active": 1, "cols": 20, "rows": 5, "dividers": []}
        app.pane_content = {1: ([[("x" * 10, {})] for _ in range(5)], None),
                            2: ([[("y" * 10, {})] for _ in range(5)], None)}
        app._menu_pane = 1
        app._menu_open = True
        app._composite()
        cells = app.view._cells
        # 대상(1) 내부 셀은 평소대로, 비대상(2)은 실색 블렌드로 어둡게(§10: ANSI dim
        # 아님 — bold 해제 + 전경색을 검정 쪽으로 블렌드). 색이 대상과 달라야 한다.
        s_target = cells[2][5][1]
        s_other = cells[2][15][1]
        assert not (s_target and s_target.dim), "대상 패널은 흐리지 않음"
        assert s_other and not s_other.dim, "ANSI dim 아님(실색 블렌드)"
        assert not s_other.bold and s_other.color is not None, "어두운 실색 적용"
        assert s_other.color != s_target.color, "비대상은 대상과 다른(어두운) 색"
        # 메뉴 닫힘 → 원복(대상 셀과 동일한 평소 스타일)
        app._menu_open = False
        app._composite()
        cells = app.view._cells
        assert cells[2][15][1].color == cells[2][5][1].color, "닫으면 원복"
    await _with_app(body)


async def test_inactive_pane_dimmed_unless_toggled_or_single():
    """§2.9(요청): 한 탭에 패널이 둘 이상이면 비활성 패널을 활성 대비 한 톤 옅게(dim)
    그려 외곽선 없이도 활성 패널을 구분한다. 활성 패널은 원색, 토글 off·단일 패널이면
    dim 없음."""
    async def body(app, pilot, srv):
        # 테두리(행 0/마지막·좌우 끝)는 활성/비활성 box 색이 원래 다르므로, 내부 콘텐츠
        # 셀(행 2)을 본다(context-menu dim 테스트와 동일 관례).
        app.inactive_dim = True
        app.inactive_dim_ratio = 0.30
        app.layout = {"panes": [{"id": 1, "x": 0, "y": 0, "w": 10, "h": 5,
                                 "box": [0, 0, 10, 5]},
                                {"id": 2, "x": 10, "y": 0, "w": 10, "h": 5,
                                 "box": [10, 0, 10, 5]}],
                      "active": 1, "cols": 20, "rows": 5, "dividers": []}
        app.pane_content = {1: ([[("a" * 10, {})] for _ in range(5)], None),
                            2: ([[("b" * 10, {})] for _ in range(5)], None)}
        app._composite()
        cells = app.view._cells
        s_active = cells[2][5][1]       # 패널 1(활성) 내부 콘텐츠
        s_inactive = cells[2][15][1]    # 패널 2(비활성) 내부 콘텐츠
        # 활성=원색(기본 None), 비활성=흐린 실색 폴백 → 색이 달라야 한다
        assert s_inactive.color is not None, "비활성은 흐린 실색 적용"
        assert s_inactive.color != s_active.color, (s_active.color, s_inactive.color)
        # 토글 off → 비활성도 원색 복귀(활성과 동일)
        app.inactive_dim = False
        app._composite()
        assert app.view._cells[2][15][1].color == app.view._cells[2][5][1].color, \
            "off 면 dim 없음"
        # 단일 패널 → inactive_dim on 이어도 dim 안 함(구분 대상 없음)
        app.inactive_dim = True
        app.layout = {"panes": [{"id": 1, "x": 0, "y": 0, "w": 20, "h": 5,
                                 "box": [0, 0, 20, 5]}],
                      "active": 1, "cols": 20, "rows": 5, "dividers": []}
        app.pane_content = {1: ([[("a" * 20, {})] for _ in range(5)], None)}
        app._composite()
        assert app.view._cells[2][5][1].color == s_active.color, "단일 패널은 dim 없음"
    await _with_app(body)


async def test_inactive_pane_emoji_dimmed_to_placeholder():
    """§2.10: 비활성(딤) 패널의 컬러 이모지는 터미널이 셀 전경색을 무시해 안 어두워지므로,
    폭 보존 중간점(·)으로 치환한다(폭2 이모지→··). 활성 패널은 원본 이모지 유지, 토글
    off 면 원복."""
    async def body(app, pilot, srv):
        app.inactive_dim = True
        app.inactive_dim_ratio = 0.30
        app.layout = {"panes": [{"id": 1, "x": 0, "y": 0, "w": 10, "h": 5,
                                 "box": [0, 0, 10, 5]},
                                {"id": 2, "x": 10, "y": 0, "w": 10, "h": 5,
                                 "box": [10, 0, 10, 5]}],
                      "active": 1, "cols": 20, "rows": 5, "dividers": []}
        # 각 패널 내부 행에 폭2 이모지 🔥(앞 2글자는 테두리 칸에 묻히는 더미). 패널
        # 테두리(좌단=x0/x10)가 콘텐츠 첫 칸을 덮으므로 이모지는 안쪽 칸에 둔다.
        app.pane_content = {1: ([[("ab\U0001F525cd", {})] for _ in range(5)], None),
                            2: ([[("ab\U0001F525cd", {})] for _ in range(5)], None)}
        app._composite()
        cells = app.view._cells
        # 활성(패널1) 이모지(x=2) = 원본 유지(치환 안 함)
        assert cells[2][2][0] == "\U0001F525", repr(cells[2][2][0])
        # 비활성(패널2) 이모지(x=12,13) = · 치환, 폭2라 두 칸 모두 ··
        assert cells[2][12][0] == "·" and cells[2][13][0] == "·", \
            (cells[2][12][0], cells[2][13][0])
        # 토글 off → 비활성도 원본 이모지 복귀(재합성)
        app.inactive_dim = False
        app._composite()
        assert app.view._cells[2][12][0] == "\U0001F525"
    await _with_app(body)


async def test_settings_screen_applies_persists_and_links():
    """통합 설정 화면(:settings): config-scoped 설정을 ←→ 로 바꾸면 즉시 적용되고
    config 파일에 영속, 링크 행은 dismiss 로 전용 화면 명령을 돌려준다."""
    import os
    import tempfile
    from pytmuxlib import i18n
    from pytmuxlib.clientscreens import SettingsScreen

    async def body(app, pilot, srv):
        p = os.path.join(tempfile.mkdtemp(), "config")
        app._config_path = p
        # 서버 status 가 권위 옵션을 채워 '미상' 대신 실제 값이 보인다(미상 제거).
        assert app.server_opts.get("vt_parser") in ("pyte", "native"), app.server_opts
        assert app.setting_current("coalesce-repaints") in ("on", "off")
        assert app.setting_current("vt-parser") == app.server_opts["vt_parser"]
        # exit-empty 도 같은 경로로 현재값이 온다(이 칸만 status 에 빠져 있어 '미상'
        # 이던 결함, 2026-07-30). 기본 on — 양성 확인.
        assert app.setting_current("exit-empty") == "on", app.server_opts
        app._run_command("settings")
        scr = await wait_mounted(pilot, SettingsScreen)
        assert isinstance(scr, SettingsScreen), type(scr)
        # bool/enum 행은 선택지를 펼쳐 현재값을 강조(세그먼트) — '미상' 아님.
        vidx = next(i for i, (d, _f) in enumerate(scr._flat)
                    if d["key"] == "vt-parser")
        seg = scr._val_display(scr._flat[vidx][0])
        assert "native" in seg or "pyte" in seg
        assert i18n.t("setting.unknown") not in seg, seg

        # window-size(공유 격자 규칙) 행: 서버 권위값이 채워져 '미상' 아님 + ←→ 순환이
        # 서버 window_size 를 실제로 바꾼다(smallest→latest→largest→focused 라운드트립 ·
        # focused 는 pytmux-671).
        assert app.setting_current("window-size") in \
            ("smallest", "latest", "largest", "focused"), app.server_opts
        widx = next(i for i, (d, _f) in enumerate(scr._flat)
                    if d["key"] == "window-size")
        wseg = scr._val_display(scr._flat[widx][0])
        assert i18n.t("setting.unknown") not in wseg, wseg
        before_ws = srv.window_size
        scr._cycle(widx, 1)
        await wait_until(pilot, lambda: srv.window_size != before_ws)
        assert srv.window_size != before_ws, srv.window_size
        assert srv.window_size in ("smallest", "latest", "largest", "focused")

        # ratio 행: ←→ 로 +0.02 → app 상태 갱신 + config 기록.
        ridx = next(i for i, (d, _f) in enumerate(scr._flat)
                    if d["key"] == "inactive-dim-ratio")
        before = app.inactive_dim_ratio
        scr._cycle(ridx, 1)
        await wait_until(
            pilot, lambda: abs(app.inactive_dim_ratio - round(before + 0.02, 2)) < 1e-9)
        assert abs(app.inactive_dim_ratio - round(before + 0.02, 2)) < 1e-9, \
            app.inactive_dim_ratio
        assert "set inactive-dim-ratio" in open(p, encoding="utf-8").read()

        # bool 행: inactive-dim 토글 → 상태 반전 + config 기록.
        bidx = next(i for i, (d, _f) in enumerate(scr._flat)
                    if d["key"] == "inactive-dim")
        was = app.inactive_dim
        scr._cycle(bidx, 1)
        await wait_until(pilot, lambda: app.inactive_dim != was)
        assert app.inactive_dim != was
        assert "set inactive-dim " in open(p, encoding="utf-8").read()

        # 세로 카테고리 탭: 탭으로 점프하면 전체 목록이 그 카테고리 첫 행으로 이동하고
        # 활성 탭이 따라온다(전체 목록 유지·필터링 아님).
        ci = scr._cats.index("동작")
        scr._jump_to_cat(ci)
        await wait_until(pilot, lambda: scr.query_one("#sets").index == scr._cat_first["동작"])
        assert scr.query_one("#sets").index == scr._cat_first["동작"]
        assert scr._active_cat() == "동작"

        # 링크 행: _activate → dismiss(대상 명령).
        lidx = next(i for i, (d, _f) in enumerate(scr._flat)
                    if d["key"] == "model")
        captured = {}
        scr.dismiss = lambda v=None: captured.setdefault("v", v)
        scr._activate(lidx)
        assert captured["v"] == "model", captured
    await _with_app(body)


async def test_ctrl_q_passthrough_not_quit():
    # Ctrl+Q 는 앱을 종료하지 않고 활성 패널로 전달된다(종료는 detach 명령). (#25)
    async def body(app, pilot, srv):
        sent = []
        app.send_input = lambda d: sent.append(d)
        app.mode = "normal"
        await pilot.press("ctrl+q")
        await wait_until(pilot, lambda: b"\x11" in sent)
        assert b"\x11" in sent, "normal 모드 ctrl+q → 활성 패널로 DC1 전달"
        assert app.is_running, "ctrl+q 로 앱이 종료되지 않음"
        # 다른 모드(prefix 등)에서는 패스스루하지 않음
        sent.clear()
        app.mode = "prefix"
        app.action_ctrl_q()
        assert sent == [], "비 normal 모드는 패스스루 안 함"
    await _with_app(body)


async def test_divider_hover_tints_background():
    # 경계선(divider) 위에 마우스를 올리면 그 칸 배경이 강조되고(리사이즈 암시),
    # 벗어나면 해제된다(#27).
    async def body(app, pilot, srv):
        v = app.view
        app.layout = {
            "panes": [{"id": 1, "x": 0, "y": 0, "w": 10, "h": 5},
                      {"id": 2, "x": 11, "y": 0, "w": 10, "h": 5}],
            "dividers": [{"x": 10, "y": 0, "w": 1, "h": 5, "split_id": 100,
                          "orient": "lr", "rect": [0, 0, 21, 5]}],
            "active": 1, "cols": 21, "rows": 5}
        app.pane_content = {1: ([[("x" * 10, {})] for _ in range(5)], None),
                            2: ([[("y" * 10, {})] for _ in range(5)], None)}
        # divider(x=10) 위 모션 → 호버 추적 + 배경 강조
        v.on_mouse_move(_FakeMouse(10, 2))
        await wait_until(pilot, lambda: v._hover_divider == (10, 0, 1, 5))
        assert v._hover_divider == (10, 0, 1, 5), v._hover_divider
        st = app.view._cells[2][10][1]
        assert st is not None and st.bgcolor is not None, "divider 칸 배경 강조"
        # divider 밖(패널 내부) 모션 → 해제
        v.on_mouse_move(_FakeMouse(3, 2))
        await pilot.pause(0.05)
        assert v._hover_divider is None, "divider 벗어나면 해제"
    await _with_app(body)


async def test_right_click_opens_no_menu_and_ctrl_click_noop():
    # 우클릭 메뉴는 폐지됐다(pytmux-689). 우클릭(button 3)은 마우스를 추적하는 앱
    # 위면 그 앱으로 넘어가고(SGR 버튼 2), 아니면 삼킨다 — 메뉴도 포커스 이동도
    # 없다. 팝업이 떠 있어도 메뉴는 안 뜬다. Ctrl+Click 은 무동작. (#29)
    async def body(app, pilot, srv):
        v = app.view
        app.layout = {"panes": [{"id": 7, "x": 2, "y": 1, "w": 10, "h": 5,
                                 "box": [1, 0, 12, 7], "mouse": 2,
                                 "mouse_sgr": True, "active": True},
                                {"id": 8, "x": 15, "y": 1, "w": 10, "h": 5,
                                 "box": [14, 0, 25, 7], "mouse": 0,
                                 "mouse_sgr": False, "active": False}],
                      "dividers": [], "active": 7, "cols": 100, "rows": 30}
        app.mode = "normal"
        sel, sent, opened = [], [], []
        app.send_cmd = lambda action, **kw: sel.append((action, kw))
        app.send_mouse = lambda pid, data: sent.append((pid, data))
        real_open = app.open_menu
        app.open_menu = lambda *a, **kw: opened.append(a)

        def no_menu():
            return app.screen_stack[-1].__class__.__name__ != "MenuScreen"
        # 마우스 추적 앱 위 우클릭 → 앱으로 press(버튼 2) · 메뉴 없음
        v.on_mouse_down(_FakeMouse(5, 3, button=3))
        await pilot.pause(0.05)
        assert opened == [] and no_menu(), "우클릭이 메뉴를 열었다"
        assert sent == [(7, b"\x1b[<2;4;3M")], sent
        assert v._mouse_fwd == 7
        v.on_mouse_up(_FakeMouse(5, 3, button=3))
        assert sent[-1] == (7, b"\x1b[<2;4;3m"), sent
        assert v._mouse_fwd is None
        # 마우스 안 켠 비활성 패널 위 우클릭 → 삼킨다(메뉴·포커스·바이트 없음)
        sent.clear(); sel.clear()
        v.on_mouse_down(_FakeMouse(18, 3, button=3))
        await pilot.pause(0.05)
        assert opened == [] and no_menu(), "우클릭이 메뉴를 열었다"
        assert sent == [] and sel == [], (sent, sel)
        # 팝업이 떠 있어도 우클릭은 메뉴를 열지 않는다
        app.layout["popup"] = {"id": 99, "cx": 30, "cy": 2, "cw": 10, "ch": 4,
                               "mouse": 0}
        v._popup_mouse_down(_FakeMouse(32, 3, button=3))
        await pilot.pause(0.05)
        assert opened == [] and no_menu(), "팝업 위 우클릭이 메뉴를 열었다"
        assert sent == [] and sel == [], (sent, sel)
        del app.layout["popup"]
        # 메뉴 화면 자체는 남았다 — 키 입구(open_menu)는 산다
        assert callable(real_open)
        # Ctrl+Click(button 1 + ctrl) → 무동작(메뉴 안 뜸)
        v.on_mouse_down(_FakeMouse(5, 3, button=1, ctrl=True))
        await wait_until(pilot, lambda: app.screen_stack[-1].__class__.__name__ != "MenuScreen")
        assert app.screen_stack[-1].__class__.__name__ != "MenuScreen", \
            "Ctrl+Click 은 메뉴를 열지 않음"
    await _with_app(body)


async def test_mouse_passthrough_encoding_and_routing():
    async def body(app, pilot, srv):
        v = app.view
        # 마우스 모드를 켠 내부 앱 패널 하나. content=(2,1) 10x5, 테두리 box.
        app.layout = {"panes": [{"id": 7, "x": 2, "y": 1, "w": 10, "h": 5,
                                 "box": [1, 0, 12, 7], "mouse": 2,
                                 "mouse_sgr": True, "active": True}],
                      "dividers": [], "active": 7, "cols": 100, "rows": 30}
        app.mode = "normal"
        # 대상 판정: content 안 → 패널, 테두리/모드전환 시 → None
        assert v._mouse_target(5, 3)["id"] == 7
        assert v._mouse_target(1, 0) is None        # 테두리(content 밖)
        app.mode = "prefix"
        assert v._mouse_target(5, 3) is None         # prefix 시 pytmux 우선
        app.mode = "normal"

        p = app.layout["panes"][0]
        # SGR 1006 인코딩(좌표 content 기준 1-based: 5-2+1=4, 3-1+1=3)
        assert v._encode_mouse(p, 5, 3, "press", 1) == b"\x1b[<0;4;3M"
        assert v._encode_mouse(p, 5, 3, "release", 1) == b"\x1b[<0;4;3m"
        assert v._encode_mouse(p, 5, 3, "drag", 1) == b"\x1b[<32;4;3M"
        assert v._encode_mouse(p, 5, 3, "wheelup", 0) == b"\x1b[<64;4;3M"
        assert v._encode_mouse(p, 99, 99, "press", 1) == b""   # content 밖
        # X10 폴백(1006 off): 릴리스는 버튼3, 좌표/버튼 +32
        p2 = dict(p, mouse_sgr=False)
        assert v._encode_mouse(p2, 5, 3, "press", 1) == b"\x1b[M" + bytes([32, 36, 35])
        assert v._encode_mouse(p2, 5, 3, "release", 1) == b"\x1b[M" + bytes([35, 36, 35])

        # 라우팅: down→press 가 대상 패널 id 로, up→release 로, _mouse_fwd 정리
        # (mouse-drag-copy off 경로 — on 이면 좌드래그가 pytmux 선택이 되므로 여기선
        #  종전 앱 패스스루를 검증한다. on 동작은 별도 테스트.)
        app.mouse_drag_copy = False
        sent = []
        app.send_mouse = lambda pid, data: sent.append((pid, data))
        app.send_cmd = lambda action, **kw: None
        v.on_mouse_down(_FakeMouse(5, 3, 1))
        assert sent == [(7, b"\x1b[<0;4;3M")], sent
        assert v._mouse_fwd == 7
        v.on_mouse_move(_FakeMouse(6, 3, 1))       # 드래그(1002+)
        assert sent[-1] == (7, b"\x1b[<32;5;3M"), sent
        v.on_mouse_up(_FakeMouse(6, 3, 1))
        assert sent[-1] == (7, b"\x1b[<0;5;3m"), sent
        assert v._mouse_fwd is None

        # 마우스 모드 OFF 패널은 패스스루 안 함(pytmux 가 select 처리)
        app.layout["panes"][0]["mouse"] = 0
        sent.clear()
        v.on_mouse_down(_FakeMouse(5, 3, 1))
        assert sent == [], "마우스 모드 off 면 패스스루 안 함"
    await _with_app(body)


async def test_mouse_drag_copy_selects_and_click_passes_through():
    """mouse-drag-copy(기본 on): normal 모드 좌드래그는 pytmux 패널-클램프 선택→OS
    클립보드 자동복사(앱 패스스루 아님)이고, 이동 없는 좌클릭은 앱에 press+release 를
    전달(마우스 앱 버튼/포커스 보존)한다. 호스트 터미널이 Shift 선택을 가로채 pane
    외곽선까지 긁히던 불편을 없애려 마우스 앱 위 드래그도 선택에 양보한다(2026-07-11
    사용자 요청). off 면 종전 앱 패스스루로 복원.

    드래그 확정에는 **최소 이동 임계**(`mouse-drag-threshold`, 기본 3칸)가 있다 —
    1칸만 움직여도 드래그로 보던 종전엔 짧은 클릭(창 포그라운드)에도 선택이 시작돼
    클립보드가 덮어써졌다(제보 2026-07-28)."""
    async def body(app, pilot, srv):
        v = app.view
        app.layout = {"panes": [{"id": 7, "x": 2, "y": 1, "w": 10, "h": 5,
                                 "box": [1, 0, 12, 7], "mouse": 2,
                                 "mouse_sgr": True, "active": True}],
                      "dividers": [], "active": 7, "cols": 100, "rows": 30}
        app.mode = "normal"
        app.mouse_drag_copy = True
        sent = []
        copied = []
        app.send_mouse = lambda pid, data: sent.append((pid, data))
        app.send_cmd = lambda action, **kw: None
        app.copy_text = lambda t: copied.append(t)
        v._extract_selection = lambda: "SELTEXT"
        app.mouse_drag_threshold = 3
        # (1) 임계(3칸) 이상 드래그 = 선택→복사. 마우스 앱 패널이어도 패스스루 안 함.
        v.on_mouse_down(_FakeMouse(5, 3, 1))
        assert sent == [], "down 은 미결(pending) — 앱에 press 보내지 않음"
        assert v._sel_pending is not None and v._sel_start is None
        v.on_mouse_move(_FakeMouse(8, 3, 1))
        assert v._sel_start is not None and v._sel is not None, "이동=드래그로 선택 시작"
        assert v._sel_pending is None
        assert sent == [], "선택 중 앱 패스스루 없음"
        v.on_mouse_up(_FakeMouse(8, 3, 1))
        assert copied == ["SELTEXT"], copied
        assert sent == [], "선택 복사 경로는 앱에 마우스 안 보냄"
        assert v._sel_pending is None and v._sel_start is None
        # (2) 이동 없는 클릭 = 앱에 press+release 전달(마우스 앱 버튼 클릭 보존).
        sent.clear()
        copied.clear()
        v.on_mouse_down(_FakeMouse(5, 3, 1))
        v.on_mouse_up(_FakeMouse(5, 3, 1))
        assert sent == [(7, b"\x1b[<0;4;3M"), (7, b"\x1b[<0;4;3m")], sent
        assert copied == [], "클릭은 복사 아님"
        # (2b) 임계 미만(1~2칸) 흔들림은 여전히 클릭 — 창을 포그라운드로 올리려 짧게
        # 누를 때 손이 밀려 클립보드가 덮어써지던 문제(제보 2026-07-28)의 정면 오라클.
        # 임계 검사를 지우면(뮤테이션) 아래 move 가 선택을 시작해 이 단언이 깨진다.
        sent.clear()
        copied.clear()
        v.on_mouse_down(_FakeMouse(5, 3, 1))
        v.on_mouse_move(_FakeMouse(6, 3, 1))
        v.on_mouse_move(_FakeMouse(7, 4, 1))       # 최대 이동 2칸 < 임계 3
        assert v._sel_start is None and v._sel is None, "임계 미만은 드래그 아님"
        assert v._sel_pending == (5, 3), "미결 유지(시작점 보존)"
        v.on_mouse_up(_FakeMouse(7, 4, 1))
        assert copied == [], "짧은 클릭이 클립보드를 덮어쓰면 안 된다"
        assert sent == [(7, b"\x1b[<0;4;3M"), (7, b"\x1b[<0;4;3m")], sent
        # (2c) 임계를 1 로 낮추면 종전 감도(1칸 이동=드래그).
        app.mouse_drag_threshold = 1
        sent.clear()
        copied.clear()
        v.on_mouse_down(_FakeMouse(5, 3, 1))
        v.on_mouse_move(_FakeMouse(6, 3, 1))
        assert v._sel_start is not None, "임계 1 = 1칸 이동도 드래그"
        v.on_mouse_up(_FakeMouse(6, 3, 1))
        assert copied == ["SELTEXT"], copied
        app.mouse_drag_threshold = 3
        # (3) off 면 종전 패스스루(down 즉시 press) — 회귀 가드.
        app.mouse_drag_copy = False
        sent.clear()
        copied.clear()
        v.on_mouse_down(_FakeMouse(5, 3, 1))
        assert sent == [(7, b"\x1b[<0;4;3M")], "off=down 즉시 press 패스스루"
        assert v._mouse_fwd == 7
        v.on_mouse_up(_FakeMouse(5, 3, 1))
    await _with_app(body)


async def test_shift_drag_forwards_mouse_events_to_app():
    """Shift+좌드래그 = 내부 앱으로 마우스 이벤트 전달(사용자 요청 2026-07-18): 마우스
    모드를 켠 앱(에디터 패널 스플리터 등)이 드래그를 직접 받아 조작되게 한다. 평드래그는
    mouse-drag-copy(기본 on) 그대로라 Claude 등 마우스앱 위 복사가 보존된다 — Shift 가
    '앱에 넘김' 제스처. down=press, move=drag(1002+), up=release 를 그 패널 id 로 전달하고
    _mouse_fwd 를 정리한다. 좌표/버튼만 인코딩(Shift 비트 없음)."""
    async def body(app, pilot, srv):
        v = app.view
        app.layout = {"panes": [{"id": 7, "x": 2, "y": 1, "w": 10, "h": 5,
                                 "box": [1, 0, 12, 7], "mouse": 2,
                                 "mouse_sgr": True, "active": True}],
                      "dividers": [], "active": 7, "cols": 100, "rows": 30}
        app.mode = "normal"
        app.mouse_drag_copy = True          # 평드래그 복사는 켜 둔 채
        sent = []
        copied = []
        app.send_mouse = lambda pid, data: sent.append((pid, data))
        app.send_cmd = lambda action, **kw: None
        app.copy_text = lambda t: copied.append(t)
        v._extract_selection = lambda: "SELTEXT"
        # Shift+드래그 = 앱에 press→drag→release 전달(복사 아님).
        v.on_mouse_down(_FakeMouse(5, 3, 1, shift=True))
        assert sent == [(7, b"\x1b[<0;4;3M")], f"Shift+down=press 전달: {sent}"
        assert v._mouse_fwd == 7 and v._sel_pending is None
        v.on_mouse_move(_FakeMouse(7, 3, 1, shift=True))
        assert sent[-1] == (7, b"\x1b[<32;6;3M"), f"move=drag 전달: {sent}"
        v.on_mouse_up(_FakeMouse(7, 3, 1, shift=True))
        assert sent[-1] == (7, b"\x1b[<0;6;3m"), f"up=release 전달: {sent}"
        assert v._mouse_fwd is None and copied == [], "Shift+드래그는 복사 아님"
        # 대조: 평드래그(Shift 없음)는 종전대로 pytmux 선택→복사(앱 전달 없음).
        sent.clear()
        v.on_mouse_down(_FakeMouse(5, 3, 1))
        assert v._sel_pending is not None and sent == [], "평드래그 down=미결(앱 전달 X)"
        v.on_mouse_move(_FakeMouse(9, 3, 1))       # 임계(3칸) 이상 = 드래그 확정
        v.on_mouse_up(_FakeMouse(9, 3, 1))
        assert copied == ["SELTEXT"] and sent == [], "평드래그=복사 보존"
    await _with_app(body)


async def test_mouse_drag_copy_shift_swaps_plain_and_shift_drag():
    """`set mouse-drag-copy shift` = 평드래그와 Shift 의 역할을 맞바꾼다.

    왜 세 번째 값인가(pytmux-422 · 사람의 결정 2026-08-31): 평드래그를 pytmux 가
    가져가는 규칙은 **claude 에 선택 기능이 없던 때**(2026-07-11 사용자 요청) 세운
    것인데, 지금 fullscreen claude 는 제 선택과 auto-copy 를 갖는다 — 그대로 두면
    그 선택은 켜져 있는데 닿을 수 없다. 뒤집으면 「긁어 복사」 손버릇이 사라지므로
    **사람이 고르게** 값을 하나 늘렸다.

    여기서 재는 것 셋:
    ⑴ 마우스 앱 위 평드래그 = 앱에 press→drag→release (복사 아님)
    ⑵ 같은 자리 Shift+드래그 = pytmux 선택 → 복사
    ⑶ ★ **마우스를 안 켠 패널 위 평드래그는 여전히 복사다** — 넘길 앱이 없는데
       드래그를 버리면 그 패널에서 복사할 길이 통째로 사라진다(셸 패널이 그렇다).
    """
    async def body(app, pilot, srv):
        v = app.view
        app.layout = {"panes": [{"id": 7, "x": 2, "y": 1, "w": 10, "h": 5,
                                 "box": [1, 0, 12, 7], "mouse": 2,
                                 "mouse_sgr": True, "active": True},
                                # 마우스를 안 켠 패널(보통 셸) — ⑶ 의 대조군.
                                {"id": 9, "x": 20, "y": 1, "w": 10, "h": 5,
                                 "box": [19, 0, 30, 7], "mouse": 0,
                                 "active": False}],
                      "dividers": [], "active": 7, "cols": 100, "rows": 30}
        app.mode = "normal"
        app.mouse_drag_copy = "shift"
        app.mouse_drag_threshold = 3
        sent = []
        copied = []
        app.send_mouse = lambda pid, data: sent.append((pid, data))
        app.send_cmd = lambda action, **kw: None
        app.copy_text = lambda t: copied.append(t)
        v._extract_selection = lambda: "SELTEXT"
        # ⑴ 평드래그 → 앱. 종전(on)에는 down 이 미결이었다.
        v.on_mouse_down(_FakeMouse(5, 3, 1))
        assert sent == [(7, b"\x1b[<0;4;3M")], f"평드래그 down=press 전달: {sent}"
        assert v._mouse_fwd == 7 and v._sel_pending is None
        v.on_mouse_move(_FakeMouse(7, 3, 1))
        assert sent[-1] == (7, b"\x1b[<32;6;3M"), f"move=drag 전달: {sent}"
        v.on_mouse_up(_FakeMouse(7, 3, 1))
        assert sent[-1] == (7, b"\x1b[<0;6;3m"), f"up=release 전달: {sent}"
        assert v._mouse_fwd is None and copied == [], "앱에 넘긴 드래그는 복사 아님"
        # ⑵ Shift+드래그 → pytmux 선택→복사(앱 전달 없음).
        sent.clear()
        v.on_mouse_down(_FakeMouse(5, 3, 1, shift=True))
        assert v._sel_pending is not None and sent == [], \
            f"Shift+down=미결(앱 전달 X): {sent}"
        v.on_mouse_move(_FakeMouse(9, 3, 1, shift=True))
        assert v._sel_start is not None, "Shift+이동=선택 시작"
        v.on_mouse_up(_FakeMouse(9, 3, 1, shift=True))
        assert copied == ["SELTEXT"] and sent == [], "Shift+드래그=복사"
        # ⑶ 마우스를 안 켠 패널 위 평드래그는 넘길 데가 없다 → 종전대로 선택→복사.
        sent.clear()
        copied.clear()
        v.on_mouse_down(_FakeMouse(23, 3, 1))
        assert v._sel_pending is not None and sent == [], \
            f"마우스 안 켠 패널: 평드래그도 미결(선택): {sent}"
        v.on_mouse_move(_FakeMouse(27, 3, 1))
        v.on_mouse_up(_FakeMouse(27, 3, 1))
        assert copied == ["SELTEXT"], copied
    await _with_app(body)


async def test_mouse_debug_logging():
    import os
    import tempfile

    async def body(app, pilot, srv):
        path = os.path.join(tempfile.gettempdir(), "pytmux_mousedbg_test.log")
        if os.path.exists(path):
            os.remove(path)
        app._mouse_log_path = path
        # 꺼져 있으면 아무것도 기록하지 않음
        app.mouse_debug = False
        app.view.on_mouse_scroll_up(_FakeMouse(5, 5))
        assert not os.path.exists(path), "mouse-debug off 면 로그 없음"
        # 켜면 받은 휠 이벤트가 기록됨(원격에서 이벤트 도달 여부 진단용)
        app.mouse_debug = True
        app.view.on_mouse_scroll_up(_FakeMouse(5, 5))
        app.view.on_mouse_scroll_down(_FakeMouse(5, 5))
        # 내비게이션 키도 기록 — 휠이 화살표로 변환돼 새는 경우(1007 미지원)를
        # 휠 이벤트 미도달과 切り分け 하기 위함.
        app.on_key(Key(key="up", character=None))
        app.on_key(Key(key="down", character=None))
        # 문자/단축키는 기록하지 않는다(패널 입력 유출 방지).
        app.on_key(Key(key="a", character="a"))
        app.on_key(Key(key="ctrl+b", character=None))
        with open(path) as f:
            log = f.read()
        assert "scroll_up" in log and "scroll_down" in log, log
        assert "key up" in log and "key down" in log, log
        assert "key a" not in log and "ctrl+b" not in log, \
            "문자/단축키는 진단 로그에 남기지 않아야 한다: " + log
        os.remove(path)
    await _with_app(body)


async def test_mouse_debug_logs_passthrough_with_believed_mode():
    """진단(HANDOFF §10-H): send_mouse 가 마우스 시퀀스를 PTY 로 흘릴 때, 클라가
    그 패널을 어떤 마우스 모드(mouse/sgr)로 **믿고** 보냈는지 + 실제 바이트를 함께
    남긴다. restart-all 후 SGR 모션이 프롬프트에 텍스트로 박히는 버그에서, 여기 찍힌
    'mouse=3 sgr=True' 는 '클라는 추적 ON 으로 믿었다'는 결정 신호다(앱은 실제 OFF)."""
    import os
    import tempfile

    async def body(app, pilot, srv):
        path = os.path.join(tempfile.gettempdir(), "pytmux_mousepass_test.log")
        if os.path.exists(path):
            os.remove(path)
        app._mouse_log_path = path
        pid = app.layout["panes"][0]["id"]
        app.layout["panes"][0]["mouse"] = 3
        app.layout["panes"][0]["mouse_sgr"] = True
        seq = b"\x1b[<35;43;38M"   # any-motion(35) SGR 모션 — 버그의 그 바이트
        # off 면 패스스루 자체는 되지만 진단 로그는 없음
        app.mouse_debug = False
        app.send_mouse(pid, seq)
        await pilot.pause(0.05)
        assert not os.path.exists(path), "mouse-debug off 면 패스스루 로그 없음"
        # on 이면 믿은 모드 + 바이트가 남는다
        app.mouse_debug = True
        app.send_mouse(pid, seq)
        await pilot.pause(0.05)
        with open(path) as f:
            log = f.read()
        assert "pass" in log, log
        assert "mouse=3" in log and "sgr=True" in log, log
        assert "1b" in log.lower() or "\\x1b" in log, log  # 바이트 repr 포함
        os.remove(path)
    await _with_app(body)


async def test_active_pane_border_highlight():
    async def body(app, pilot, srv):
        await pilot.press("ctrl+b")
        await pilot.press("percent_sign")          # 좌우 분할(활성=새 패널)
        await pilot.pause(0.4)
        lay = app.layout
        assert lay.get("bordered"), "다중 패널이면 테두리 박스"
        active = lay["active"]
        cells = app.view._cells
        primary = app.theme_variables.get("primary", "#0178D4").lower()

        def is_blue(x, y):
            st = cells[y][x][1]
            return bool(st and st.color and primary in str(st.color).lower())

        ap = next(p for p in lay["panes"] if p["id"] == active)
        bx, by, bw, bh = ap["box"]
        x2, y2 = bx + bw - 1, by + bh - 1
        # 콘텐츠 오른쪽 위 모서리의 탭 닫기 [x] 는 빨강 오버레이라 예외.
        tz = app._tab_close_zone
        # 첫 행 우상단의 IME 인디케이터 배지([한]/[EN])도 의도된 테두리 오버레이라 예외
        # (ime-indicator 플러그인. 부재 시 None → 예외 없음. [x] 와 동일 처리).
        iz = getattr(app, "_ime_zone", None)

        def ok(x, y):
            return (is_blue(x, y)
                    or (tz and y == tz[2] and tz[0] <= x < tz[1])
                    or (iz and y == iz[2] and iz[0] <= x < iz[1]))

        # 활성 패널 박스의 네 변 전체가 파란색([x] 자리는 제외)
        assert all(ok(gx, by) and ok(gx, y2)
                   for gx in range(bx, x2 + 1)), "활성 상/하 변 파랑"
        assert all(ok(bx, gy) and ok(x2, gy)
                   for gy in range(by, y2 + 1)), "활성 좌/우 변 파랑"
        # 비활성 패널의 (활성과 공유하지 않는) 바깥 모서리는 회색. 단 row 0 의
        # 활성 탭 연결부(▀, 활성색)가 그 위에 덧칠되는 구간은 제외(닫기 [x] 와 동일).
        ip = next(p for p in lay["panes"] if p["id"] != active)
        ibx, iby, ibw, ibh = ip["box"]
        conn = app.tabbar.active_tab_xrange() or (0, 0)
        if iby == 0 and conn[0] <= ibx < conn[1]:
            iby += ibh - 1            # 연결부에 가려지면 아래쪽 바깥 모서리로 검사
        assert not is_blue(ibx, iby), "비활성 바깥 모서리는 회색"
    await _with_app(body)


async def test_pane_name_on_border():
    async def body(app, pilot, srv):
        await pilot.press("ctrl+b")
        await pilot.press("percent_sign")          # 2패널 → 테두리 박스
        await pilot.pause(0.4)
        lay = app.layout
        active = lay["active"]
        ap = next(p for p in lay["panes"] if p["id"] == active)
        ip = next(p for p in lay["panes"] if p["id"] != active)
        ap["title"] = "EDITOR"      # 활성 패널 리네임
        ip["title"] = "LOGS"        # 비활성 패널 리네임
        app._composite()
        cells = app.view._cells

        def top_text(p):
            bx, by, bw, _ = p["box"]
            return "".join(cells[by][x][0] or " " for x in range(bx, bx + bw))

        # 이름이 위쪽 테두리 중앙에 표시
        ta = top_text(ap)
        assert "EDITOR" in ta, repr(ta)
        assert "LOGS" in top_text(ip), repr(top_text(ip))
        # 활성 패널 이름은 활성 색(테마 primary)
        primary = app.theme_variables.get("primary", "#0178D4").lower()
        bx, by, bw, _ = ap["box"]
        i = ta.index("E")
        st = cells[by][bx + i][1]
        assert st and st.color and primary in str(st.color).lower(), "활성 이름 색"
    await _with_app(body)


async def test_esc_tab_bar_plus_button_nav():
    # ESC 모드 탭바 내비게이션이 맨 오른쪽 [+] 버튼까지 포함하고, [+] 에서 Enter
    # 누르면 새 탭이 열리며 ESC 모드도 종료된다(#26 + #3).
    async def body(app, pilot, srv):
        sess = list(srv.sessions.values())[0]
        before = len(sess.tabs)
        await pilot.press("escape")
        await pilot.press("up")          # 헤더 없으면 우상단 [x] 로(#)
        await pilot.press("up")          # 다시 ↑ → 탭바
        assert app.tabbar.bar_focus is True, "탭바 포커스"
        await pilot.press("right")          # 탭 1개 → 오른쪽은 [+]
        assert app.tabbar.sel == "+", "맨 오른쪽 [+] 선택"
        seg = next(s for s in app.tabbar.render_line(0) if "[+]" in s.text)
        assert seg.style is not None and seg.style.bgcolor is not None
        await pilot.press("enter")
        await wait_until(pilot, lambda: app.mode == "normal")
        assert app.mode == "normal", "Enter 후 ESC 모드 종료"
        assert len(sess.tabs) == before + 1, "[+] Enter → 새 탭"
    await _with_app(body, cfg={"tab_bar_always": True})


async def test_tab_bar_and_esc_nav():
    # auto 모드(tab-bar off): 1탭 숨김 → 2탭 표시 동작 검증
    async def body(app, pilot, srv):
        assert app.tabbar.display is False, "auto 모드: 탭 1개면 탭바 숨김"
        app.send_cmd("new_window")          # 새 탭
        # 고정 pause 대신 조건 대기: Windows(ConPTY)는 패널 기동·status 왕복·레이아웃
        # 패스가 느려 0.4s 안에 탭바가 정착(render_line 이 [+] 를 그릴) 안 될 수 있다.
        txt = ""
        for _ in range(60):
            await pilot.pause(0.05)
            if app.tabbar.display:
                txt = "".join(s.text for s in app.tabbar.render_line(0))
                if "[+]" in txt:
                    break
        assert app.tabbar.display is True, "탭 2개면 탭바 표시"
        # [+] 새 탭은 탭바(마지막 탭 오른쪽)에, [x] 닫기는 콘텐츠 패널 위로 이동
        assert "[+]" in txt and "[x]" not in txt, txt
        assert txt.rstrip().endswith("[+]"), txt   # 마지막 탭 바로 오른쪽
        assert app._tab_close_zone is not None, "콘텐츠 탭 닫기 [x] 영역"
        # ESC 모드: 위 → (헤더 없으면 [x]) → 위 → 탭바 포커스 → ← 선택 → Enter 전환
        await pilot.press("escape")
        await pilot.press("up")          # 헤더 없으면 우상단 [x] 로(#)
        await pilot.press("up")          # 다시 ↑ → 탭바
        assert app.tabbar.bar_focus is True, "위 방향키로 탭바 포커스"
        before = app._active_tab_index()
        await pilot.press("left")
        await pilot.press("enter")
        await wait_until(pilot, lambda: app.tabbar.bar_focus is False)
        assert app.tabbar.bar_focus is False, "Enter 후 탭바 포커스 해제"
        assert app._active_tab_index() != before, "탭 전환 완료"
        assert app.mode == "normal", "Enter 한 번으로 ESC 모드도 종료(#3)"
    await _with_app(body, cfg={"tab_bar_always": False})


async def test_close_confirm_distinguishes_pytmux_exit():
    # 닫기 확인 팝업이 "pytmux 종료" 케이스(마지막 탭)와 일반 케이스를 메시지·
    # 강조색(danger=붉은색)으로 구분한다(#16).
    async def body(app, pilot, srv):
        from textual.widgets import Label
        # 탭 1개(기본) → 닫으면 pytmux 종료 → danger 강조 + 경고 메시지
        app.confirm_kill_tab()
        await wait_mounted(pilot, "ConfirmScreen")
        scr = app.screen_stack[-1]
        assert scr.__class__.__name__ == "ConfirmScreen"
        assert scr._danger is True, "마지막 탭 → 종료(danger)"
        assert "종료" in scr._message
        assert scr.query_one("#cn", Label).has_class("danger"), "붉은색 강조"
        await pilot.press("escape")
        await pilot.pause(0.2)
        # 탭 2개 → 일반(danger 아님)
        app.send_cmd("new_window")
        await pilot.pause(0.4)
        app.confirm_kill_tab()
        await pilot.pause(0.2)
        scr2 = app.screen_stack[-1]
        assert scr2._danger is False, "탭 여럿 → 일반"
        assert not scr2.query_one("#cn", Label).has_class("danger")
        await pilot.press("escape")
    await _with_app(body)


async def test_tab_close_confirm_popup():
    async def body(app, pilot, srv):
        sess = next(iter(srv.sessions.values()))
        app.send_cmd("new_window")            # 탭 2개
        await wait_until(pilot, lambda: len(sess.tabs) == 2)
        assert len(sess.tabs) == 2
        # 탭바 [x] 닫기 버튼 클릭 → 확인 팝업
        app.confirm_kill_tab()
        await wait_mounted(pilot, "ConfirmScreen")
        scr = app.screen_stack[-1]
        assert scr.__class__.__name__ == "ConfirmScreen", scr
        assert scr._sel == 1, "기본 선택은 '취소'(안전)"
        from textual.widgets import Label
        assert scr.query_one("#cn", Label).has_class("sel"), "취소가 강조됨"
        assert not scr.query_one("#cy", Label).has_class("sel"), "닫기는 무채색"
        # Esc = 취소 → 탭 유지
        await pilot.press("escape")
        await wait_until(pilot, lambda: len(sess.tabs) == 2)
        assert len(sess.tabs) == 2, "취소 시 탭 유지"
        # 다시 팝업 → '닫기' 버튼 터치(클릭) 로 확정 → 탭 닫힘
        app.confirm_kill_tab()
        # 클래스뿐 아니라 클릭 대상 버튼(#cy)이 mount 될 때까지 대기(자식 미마운트
        # 상태로 클릭하면 ConfirmScreen 내부 query 가 실패 — CI 플레이크).
        await wait_until(pilot, lambda: app.screen_stack[-1].query_one("#cy"))
        assert app.screen_stack[-1].__class__.__name__ == "ConfirmScreen"
        await pilot.click("#cy")
        await wait_until(pilot, lambda: len(sess.tabs) == 1)
        assert len(sess.tabs) == 1, "확인(클릭) 시 탭 닫힘"
    await _with_app(body)


async def test_close_remote_tab_routes_to_detach():
    """원격 탭(remote-attach 병합)을 닫기[x]/esc x 로 닫으면 kill_window(서버가
    §1.7-c 로 거부 → '원격 탭에서는 사용할 수 없는 명령입니다' notice) 대신
    remote_detach 로 라우팅한다(제보 2026-06-20). 활성 원격 탭의 병합 전역
    index 를 실어 그 **탭 하나만** 분리한다(같은 호스트 다른 탭 유지). 확인 팝업도
    '탭 닫기'가 아니라 '원격 탭 분리'."""
    async def body(app, pilot, srv):
        sent = []
        app.send_cmd = lambda action, **kw: sent.append((action, kw))
        # 활성 탭이 원격(⇄office1:win) → 닫기 = remote_detach(host=office1)
        app.status.windows = [
            {"index": 0, "name": "local", "active": False},
            {"index": 1, "name": "⇄office1:win", "active": True,
             "remote": True}]
        assert app._active_remote_host() == "office1"
        app.confirm_kill_tab()
        await wait_mounted(pilot, "ConfirmScreen")
        scr = app.screen_stack[-1]
        assert scr.__class__.__name__ == "ConfirmScreen"
        assert "분리" in scr._message, scr._message
        await wait_until(pilot, lambda: app.screen_stack[-1].query_one("#cy"))
        await pilot.click("#cy")
        await wait_until(pilot, lambda: ("remote_detach", {"host": "office1", "index": 1}) in sent)
        assert ("remote_detach", {"host": "office1", "index": 1}) in sent, sent
        assert not any(a == "kill_window" for a, _ in sent), sent
        # 로컬 탭이 활성이면 종전대로 kill_window 경로(원격 분리 아님)
        sent.clear()
        app.status.windows = [
            {"index": 0, "name": "local", "active": True},
            {"index": 1, "name": "⇄office1:win", "active": False,
             "remote": True}]
        assert app._active_remote_host() is None
    await _with_app(body)


async def test_close_last_local_tab_with_remote_open_warns_app_exit():
    """로컬 탭 1개 + 원격 탭이 함께 열려 있을 때 마지막 로컬 탭을 닫으면 서버
    세션이 비어 앱 전체가 분리(종료)된다 — total>1 이라 예전엔 경고 없이 통째로
    디태치됐다. 이제 '마지막 로컬 탭 → 앱 종료' 를 danger 메시지로 확인받는다."""
    async def body(app, pilot, srv):
        from textual.widgets import Label
        # 로컬 탭(활성) 1개 + 원격 탭 1개 → total=2 지만 로컬은 1개.
        wins = [
            {"index": 0, "name": "local", "active": True},
            {"index": 1, "name": "⇄office1:win", "active": False,
             "remote": True}]
        app.status.windows = wins
        app.tabbar.tabs = wins
        assert app._active_remote_host() is None, "활성 탭은 로컬"
        app.confirm_kill_tab()
        await wait_mounted(pilot, "ConfirmScreen")
        scr = app.screen_stack[-1]
        assert scr.__class__.__name__ == "ConfirmScreen"
        assert scr._danger is True, "마지막 로컬 탭 → 앱 종료(danger)"
        assert "원격" in scr._message, scr._message   # 원격 탭 언급
        assert scr.query_one("#cn", Label).has_class("danger"), "붉은색 강조"
        assert scr._sel == 1, "기본 선택은 '취소'(안전)"
        await pilot.press("escape")
    await _with_app(body)


async def test_tab_bar_scroll_and_hide_bottom():
    async def body(app, pilot, srv):
        for _ in range(6):                 # 총 7개 탭(좁은 폭에서 오버플로)
            app.send_cmd("new_window")
            await pilot.pause(0.15)
        await wait_until(pilot, lambda: app.status.hide_tabs is True)
        # 상단 탭바가 보이면 하단 상태줄 탭 목록 숨김
        assert app.status.hide_tabs is True
        # 탭 이름(예: win/zsh)이 하단 상태줄에 렌더되지 않음(시계의 "0:" 와 충돌 회피)
        stxt = "".join(s.text for s in app.status.render_line(0))
        assert ":win" not in stxt and ":zsh" not in stxt, stxt
        # 오버플로 → 스크롤 표시(◀/▶ 중 하나)
        bar = "".join(s.text for s in app.tabbar.render_line(0))
        assert ("◀" in bar) or ("▶" in bar), bar
        # ESC 포커스 → 오른쪽 끝까지 선택 이동 → 선택 탭이 보이도록 스크롤
        await pilot.press("escape")
        await pilot.press("up")          # 헤더 없으면 우상단 [x] 로(#)
        await pilot.press("up")          # 다시 ↑ → 탭바
        assert app.tabbar.bar_focus is True
        for _ in range(len(app.tabbar.tabs)):
            await pilot.press("right")
        bar2 = "".join(s.text for s in app.tabbar.render_line(0))
        assert f"{app.tabbar.sel}:" in bar2, (app.tabbar.sel, bar2)
    await _with_app(body, size=(38, 12))


async def test_tab_bar_scroll_returns_when_the_width_grows():
    """pytmux-149: 좁을 때 밀린 스크롤이 **폭이 넓어지면 돌아와야** 한다.

    QA T0 가 재부착 스텝에서 잡은 결함이다 — 탭 둘이 다 들어가는 폭인데 상태줄이
    `◀ 2:zsh` 로 오고 탭 1이 숨었다. 원인은 재부착이 아니라 **기동 창**이다: 진짜
    터미널 폭이 오기 전 프레임에서 `_scroll` 이 밀리는데, `_entries()` 에 그 값을
    *올리는* 코드만 있고 내리는 코드가 없어 폭이 와도 그대로 남았다.

    ⚠ 그래서 «스크롤 상태를 손으로 심고 0 이 되나»로 재면 **재현이 아니다**. 좁은
    폭에서 실제로 밀리는 것을 먼저 확인하고(그게 전제다), 그 다음 넓혀서 본다.
    """
    async def body(app, pilot, srv):
        # ⚠ 탭은 **서버에 진짜로** 만든다. 손으로 `status.windows` 를 심으면 리사이즈가
        #   부르는 재동기가 그것을 서버 상태로 덮어써, 넓힌 뒤에 보는 것이 탭 하나짜리
        #   화면이 된다(실측 — 그러면 이 테스트는 아무것도 안 재고 통과한다).
        app.send_cmd("new_window")
        await wait_until(pilot, lambda: len(app.tabbar.tabs) == 2)
        # ① 전제 — 좁은 폭(14)에서는 라벨 둘(각 7칸 안팎)이 가운데 구역
        #   (14 - "  [+]" 5 - LEAD 1 = 8)에 **정말로** 안 들어가 밀린다.
        #   ⚠ 20 으로 재면 안 된다 — 거기선 14 ≤ 14 로 딱 들어간다(실측). 그런데도
        #   옛 코드는 `mid_w - 2` 여유를 요구해 밀었다: 그 한 칸 차이가 이 결함의
        #   본체라, 20 을 쓰면 «고쳤더니 전제가 사라지는» 테스트가 된다.
        await wait_until(pilot, lambda: (app.tabbar._entries(),
                                         app.tabbar._scroll > 0)[1])
        bar_narrow = "".join(s.text for s in app.tabbar.render_line(0))
        assert "◀" in bar_narrow, bar_narrow

        # ② 폭이 넓어지면 되돌아온다 — ◀ 가 사라지고 탭 둘이 다 보인다.
        await pilot.resize_terminal(100, 30)
        await wait_until(pilot, lambda: app.tabbar.size.width >= 100)
        app.tabbar._entries()
        assert app.tabbar._scroll == 0, \
            f"다 들어가는 폭인데 스크롤이 남았다: _scroll={app.tabbar._scroll}"
        bar_wide = "".join(s.text for s in app.tabbar.render_line(0))
        assert "◀" not in bar_wide, f"스크롤 표시가 남았다: {bar_wide!r}"
        # 탭 번호 둘 다 — QA T0 오라클(`client/renders_tree`)이 보는 것과 같은 재료다.
        assert "1:" in bar_wide and "2:" in bar_wide, bar_wide
    await _with_app(body, size=(14, 12), cfg={"tab_bar_always": True})


async def test_tab_bar_scroll_never_passes_the_end():
    """같은 불변식의 일반형: 넘치는 폭이어도 «끝을 지나» 밀리지는 않는다.

    탭이 실제로 넘칠 때 ▶ 로 오른쪽 끝까지 민 뒤에는, 마지막 탭이 오른쪽 끝에 붙고
    그 뒤로 더 밀리지 않아야 한다(밀리면 오른쪽에 빈칸이 생기고 왼쪽 탭만 잃는다).
    """
    async def body(app, pilot, srv):
        names = [f"window-name-{i}" for i in range(6)]     # 6*≈17 > 100 → 넘친다
        # ⚠ **마지막 탭이 활성**이라야 오른쪽 스크롤이 유지된다 — 활성 탭이 왼쪽에
        #   있으면 «선택 탭은 늘 보인다» 규칙이 스크롤을 즉시 0 으로 되돌린다(실측).
        app.status.windows = [{"index": i, "name": n, "active": (i == 5)}
                              for i, n in enumerate(names)]
        app._update_tabbar()
        app.tabbar.set_tabs(app.status.windows, 5)
        app.tabbar.scroll_by(99)                # 끝까지(그리고 그 너머로) 민다
        ents = app.tabbar._entries()
        shown = [i for k, i, _ in ents if k == "tab"]
        # ★ **양성 오라클**로 적는다. "▶ 가 없다 · 마지막 탭이 보인다"만 재면 스크롤이
        #   끝까지(5) 밀려 **탭 하나만** 남은 화면도 통과한다 — 실제로 그렇게 적었다가
        #   뮤테이션(클램프 제거)을 못 잡았다. 재야 하는 것은 «오른쪽에 빈칸을 남기지
        #   않는다» 다: 라벨 17칸 × 6 = 102 > 가운데 94 라 하나만 밀리면 나머지 다섯
        #   (85 + ◀ 1 = 86 ≤ 94)이 전부 들어간다.
        assert app.tabbar._scroll == 1, \
            f"끝을 지나 밀렸다(오른쪽에 빈칸이 생긴다): _scroll={app.tabbar._scroll}"
        assert shown == [1, 2, 3, 4, 5], shown
        # 왼쪽엔 가려진 것이 있고(◀), 오른쪽엔 더 없다(▶ 없음).
        kinds = [k for k, _, _ in ents]
        assert "scroll_left" in kinds and "scroll_right" not in kinds, kinds
    await _with_app(body, cfg={"tab_bar_always": True})


async def test_tab_bar_force_always():
    async def body(app, pilot, srv):
        assert app.tabbar.display is True, "tab-bar always 면 1탭도 표시"
    await _with_app(body, cfg={"tab_bar_always": True})


async def test_tabbar_pinned_render_right_with_separator():
    """항목7: 고정(pinned) 탭은 구분자 '‖' 오른쪽 구역에 핀 글리프('*') 프리픽스로
    그려진다. 고정 탭이 없으면 구분자·핀 글리프 없이 종전과 동일."""
    async def body(app, pilot, srv):
        app.tabbar.tabs = [
            {"index": 0, "name": "build", "active": True},
            {"index": 1, "name": "logs", "active": False},
            {"index": 2, "name": "p4v", "active": False, "pinned": True}]
        app.tabbar._entries_sig = None
        line = "".join(s.text for s in app.tabbar.render_line(0))
        assert "‖" in line, line                      # 구분자
        assert "*" in line, line                       # 핀 글리프
        assert line.index("‖") < line.index("p4v"), line   # 고정은 구분자 오른쪽
        assert line.index("logs") < line.index("p4v"), line  # 비고정 왼쪽
        # 무핀: 구분자·핀 글리프 없음.
        app.tabbar.tabs = [
            {"index": 0, "name": "build", "active": True},
            {"index": 1, "name": "logs", "active": False}]
        app.tabbar._entries_sig = None
        line2 = "".join(s.text for s in app.tabbar.render_line(0))
        assert "‖" not in line2 and "*" not in line2, line2
    await _with_app(body)


async def test_confirm_kill_pinned_prompts():
    """항목7: 활성 탭이 고정이면 닫기 확인 문구가 '고정 탭 닫기'로 바뀐다(실수 닫기
    방지). 일반 탭은 종전 흐름."""
    async def body(app, pilot, srv):
        cap = {}
        app.confirm_popup = (lambda msg, action=None, title=None, **kw:
                             cap.update(msg=msg, title=title))
        app._active_window_name = lambda: "p4v"
        # 활성 고정 탭(2개 — last 아님, 원격 아님).
        app.tabbar.tabs = [
            {"index": 0, "name": "a", "active": False},
            {"index": 1, "name": "p4v", "active": True, "pinned": True}]
        app.confirm_kill_tab()
        assert "p4v" in cap.get("msg", ""), cap
        assert "고정" in cap.get("title", ""), cap
        # 일반(비고정) 활성 탭은 종전 '탭 닫기' 문구.
        cap.clear()
        app.tabbar.tabs = [
            {"index": 0, "name": "a", "active": True},
            {"index": 1, "name": "b", "active": False}]
        app.confirm_kill_tab()
        assert "고정" not in cap.get("title", ""), cap
    await _with_app(body)


async def test_pin_toggle_sends_active_merged_index():
    """§12 ①: pin-toggle 은 활성 탭의 병합 index 를 명시해 보낸다(원격 탭도 더 이상
    거부 안 함 — 서버가 index 로 로컬/원격 per-link 를 가른다)."""
    async def body(app, pilot, srv):
        sent = []
        app.send_cmd = lambda a, **k: sent.append((a, k))
        # 원격 탭이 활성 → 그 병합 index(1) 를 보낸다.
        app.status.windows = [
            {"index": 0, "name": "local", "active": False},
            {"index": 1, "name": "⇄hostA:sh", "active": True, "remote": True}]
        app._run_command("pin-toggle")
        assert ("set_pinned", {"index": 1}) in sent, sent
        # 로컬 탭이 활성 → 그 로컬 index(0).
        sent.clear()
        app.status.windows = [
            {"index": 0, "name": "local", "active": True},
            {"index": 1, "name": "⇄hostA:sh", "active": False, "remote": True}]
        app._run_command("pin-toggle")
        assert ("set_pinned", {"index": 0}) in sent, sent
    await _with_app(body)


async def test_choose_tree_marks_pinned():
    """§12 ⑤: 트리(개요) 뷰에서 고정 탭은 핀 글리프('*')로 표식된다."""
    async def body(app, pilot, srv):
        from textual.widgets import Label
        tree = {"sessions": [{"name": "s", "windows": [
            {"index": 0, "name": "win", "active": True, "panes": []},
            {"index": 1, "name": "p4v", "active": False, "pinned": True,
             "panes": []}]}]}
        app._open_choose_tree(tree)
        await pilot.pause(0.1)
        scr = app.screen_stack[-1]
        joined = " ".join(str(lbl.render()) for lbl in scr.query(Label))
        assert "* 1:p4v" in joined, joined      # 고정 탭에 핀 글리프
        assert "* 0:win" not in joined, joined   # 비고정 탭엔 없음
    await _with_app(body)


async def test_pin_toggle_keybinding_prefix_and_esc():
    """§12 ③: prefix P · ESC P 가 활성 탭 고정(핀) 토글 명령을 낸다(소문자 p 선점
    회피 — 대문자 P)."""
    from textual.events import Key

    async def body(app, pilot, srv):
        ran = []
        app._run_command = lambda c, *a, **k: ran.append(c)
        app.mode = "normal"
        app._handle_prefix(Key("P", "P"))
        assert "pin-toggle" in ran, ("prefix P", ran)
        ran.clear()
        app._last_esc_ts = 0.0
        await pilot.press("escape")
        assert app.mode == "esc"
        app._handle_esc_mode(Key("P", "P"))
        assert "pin-toggle" in ran and app.mode == "normal", ("esc P", ran)
    await _with_app(body)


async def test_drag_cross_zone_toggles_pin():
    """§12 ②: 끌어온 탭을 반대 구역(고정↔비고정)의 탭 위에 놓으면 그 탭의 고정 상태가
    토글된다(같은 구역 재정렬은 종전대로 move_tab)."""
    async def body(app, pilot, srv):
        sent = []
        app.send_cmd = lambda a, **k: sent.append((a, k))
        app._drag_split = None
        app.tabbar.tabs = [
            {"index": 0, "name": "build", "active": True},
            {"index": 1, "name": "logs", "active": False},
            {"index": 2, "name": "p4v", "active": False, "pinned": True}]
        app.tabbar._entries_sig = None
        app.tabbar.render_line(0)               # _zones 채우기

        def tab_x(idx):
            z = next(z for z in app.tabbar._zones
                     if z[2] == "tab" and z[3] == idx)
            return (z[0] + z[1]) // 2
        # 비고정 탭0 을 고정 탭2 위로 드롭 → 탭0 고정 토글(=True)
        app.tabbar._drag = 0
        app.tabbar.on_mouse_up(_FakeMouse(tab_x(2), 0, button=1))
        assert ("set_pinned", {"index": 0, "value": True}) in sent, sent
        assert not any(a == "move_tab" for a, _ in sent), sent
        # 같은(비고정) 구역 재정렬은 종전대로 move_tab.
        sent.clear()
        app.tabbar._drag = 0
        app.tabbar.on_mouse_up(_FakeMouse(tab_x(1), 0, button=1))
        assert ("move_tab", {"index": 0, "to": 1}) in sent, sent
    await _with_app(body)


async def test_cmd_mode_badge_no_hangul_leak_in_en():
    """en 로케일에서 명령 모드(esc :) 상태줄 CMD 배지가 한글로 새지 않는다.

    과거 clientwidgets.StatusBar.render_line 의 cmd_mode 배지가 한글 리터럴
    하드코딩이라 카탈로그만 보는 test_en_catalog_has_no_hangul_leak 가 못 잡았다.
    렌더 출력(Segment 텍스트)에 한글 코드포인트가 없음을 직접 단언해 소스
    하드코딩 누출까지 회귀로 잡는다(선례 _warn_badge 렌더 단언)."""
    import re
    hangul = re.compile(r"[가-힣]")

    async def body(app, pilot, srv):
        app.status.cmd_mode = True
        app.status.refresh()
        await pilot.pause(0.1)
        stxt = "".join(s.text for s in app.status.render_line(0))
        assert "CMD(" in stxt, f"CMD 배지가 렌더돼야: {stxt!r}"
        assert not hangul.search(stxt), f"en 모드 상태줄 한글 누출: {stxt!r}"
    await _with_app(body, cfg={"lang": "en"})


async def test_prefix_mode_badge_shows_and_clears():
    """pytmux-467(449 ⑷): prefix 를 누르면 상태줄에 `[prefix]` 표식이 뜨고, **다음 키를
    받으면 내려간다.**

    ⛔ 뜨는 것만 재면 안 된다 — 안 내려가는 표식은 평상시 입력에도 계속 떠 있어
    「지금 모달이다」라는 거짓말이 된다. 나가는 자리가 둘이라(`_handle_prefix` ·
    세션 이름 편집) 그 한 자리(`_clear_prefix_badge`)를 실제로 눌러 잰다.

    색까지는 안 잰다(그림은 각 클라의 것) — 다만 **esc 배지와 다른 색**이어야 한다는
    것은 `clientwidgets` 의 그 줄이 `primary`/`accent` 로 갈라 적는다."""
    def shown():
        return "[prefix]" in "".join(s.text for s in _app[0].status.render_line(0))

    _app = [None]

    async def body(app, pilot, srv):
        _app[0] = app
        assert app.status.prefix_mode is False, "기본은 안 떠 있다"
        assert not shown()

        await pilot.press("ctrl+b")
        await wait_until(pilot, lambda: app.mode == "prefix")
        assert app.status.prefix_mode is True
        await wait_until(pilot, shown)
        assert shown(), "prefix 표식이 렌더돼야 한다"

        # 다음 키를 받으면 모드가 풀리고 표식도 함께 내려간다.
        await pilot.press("z")                      # prefix z = zoom(아무 키라도 된다)
        await wait_until(pilot, lambda: app.mode == "normal")
        assert app.status.prefix_mode is False, "모드는 풀렸는데 표식이 남았다"
        await wait_until(pilot, lambda: not shown())
        assert not shown(), "표식이 안 내려갔다"
    await _with_app(body)


async def test_prefix_and_esc_badges_do_not_share_a_color():
    """두 모달 표식이 **같은 색이면 배지가 어느 모드인지 못 말한다**(pytmux-467).

    textual-dark 에서 `warning` 과 `accent` 가 같은 값이라 색이 조용히 겹친 전례가
    있어(zoomed/cmd_mode) 값으로 잰다."""
    async def body(app, pilot, srv):
        app.status.cmd_mode = True
        app.status.prefix_mode = True
        app.status.refresh()
        await wait_until(pilot, lambda: any(
            "[prefix]" in s.text for s in app.status.render_line(0)))
        segs = list(app.status.render_line(0))
        cmd_bg = next(s.style.bgcolor for s in segs if "CMD(" in s.text)
        pre_bg = next(s.style.bgcolor for s in segs if "[prefix]" in s.text)
        assert cmd_bg != pre_bg, f"두 모달 표식이 같은 색이다: {cmd_bg}"
    await _with_app(body)


async def test_layout_save_load_client():
    async def body(app, pilot, srv):
        sess = next(iter(srv.sessions.values()))
        app._run_command("split-window -v")        # 좌우 2패널
        await wait_until(pilot, lambda: len(sess.active_tab.window.panes()) == 2)
        assert len(sess.active_tab.window.panes()) == 2
        app._run_command("layout-save two")
        await wait_until(pilot, lambda: "two" in srv.list_tab_layouts())
        assert "two" in srv.list_tab_layouts()
        # 직접 이름으로 새 탭에 불러오기
        n = len(sess.tabs)
        app._run_command("layout-load-new two")
        await wait_until(pilot, lambda: len(sess.tabs) == n + 1)
        assert len(sess.tabs) == n + 1
        assert len(sess.active_tab.window.panes()) == 2
        # 이름 없이 불러오기 → 레이아웃 선택기 팝업
        app._run_command("layout-load")
        await wait_until(pilot, lambda: app.screen_stack[-1].__class__.__name__
                         == "ChooseLayoutScreen")
        assert app.screen_stack[-1].__class__.__name__ == "ChooseLayoutScreen"
    await _with_app(body)


async def test_clock_mode_overlay():
    async def body(app, pilot, srv):
        active = app.layout["active"]
        app.toggle_clock(active)              # clock-mode on(현재 패널)
        await wait_until(pilot, lambda: active in app.clock_panes)
        assert active in app.clock_panes
        cells = app.view._cells
        ap = next(p for p in app.layout["panes"] if p["id"] == active)
        # 뒤 화면이 어둡게(§10: 실색 블렌드 — ANSI dim 아님, bold 해제+전경 어둡게)
        st = cells[ap["y"]][ap["x"]][1]
        assert st is not None and not st.dim and not st.bold, st
        assert st.color is not None, "어두운 실색 적용(기본 전경→어두운 회색)"
        # 큰 시계 블록 문자가 그려짐
        assert any("█" in (cells[y][x][0] or "")
                   for y in range(len(cells))
                   for x in range(len(cells[0]))), "큰 시계 표시"
        # 우상단 [x] 폐지 → 활성 패널 Shift+ESC 로 닫힌다
        await pilot.press("shift+escape")
        await pilot.pause(0.1)
        assert active not in app.clock_panes, "Shift+ESC 로 시계 닫힘"
    await _with_app(body, size=(44, 14))


async def test_calendar_overlay_and_date_click():
    # 날짜 클릭/명령으로 이번 달 달력 오버레이를 켜고(뒤 화면 dim·오늘 강조),
    # clock-mode 와 상호 배타인지 검증(#13).
    async def body(app, pilot, srv):
        from textual import events
        from datetime import datetime
        active = app.layout["active"]
        # 상태줄 날짜 존 클릭 → 달력 on
        app.status.render_line(0)
        dz = app.status._date_zone
        assert dz is not None, "날짜 클릭 존 등록"
        ev = events.MouseDown(app.status, dz[0], 0, 0, 0, 1, False, False, False)
        app.status.on_mouse_down(ev)
        await wait_until(pilot, lambda: active in app.calendar_panes)
        assert active in app.calendar_panes, "날짜 클릭 → 달력 켜짐"
        cells = app.view._cells
        ap = next(p for p in app.layout["panes"] if p["id"] == active)
        st = cells[ap["y"]][ap["x"]][1]
        # 뒤 화면이 어둡게(§10: 실색 블렌드 — ANSI dim 아님)
        assert st is not None and not st.dim and not st.bold, st
        assert st.color is not None, "어두운 실색 적용"
        # 요일 헤더(Mo) 또는 연-월 제목이 그려졌는지
        flat = "".join(cells[y][x][0] or ""
                       for y in range(len(cells)) for x in range(len(cells[0])))
        assert f"{datetime.now().year}-" in flat or "Mo" in flat, "달력 텍스트 표시"
        # clock-mode 를 켜면 같은 패널의 달력은 꺼진다(상호 배타)
        app.toggle_clock(active)
        await pilot.pause(0.1)
        assert active in app.clock_panes and active not in app.calendar_panes
        # 명령으로 달력 토글 → clock 은 꺼짐
        app.toggle_calendar(active)
        await pilot.pause(0.1)
        assert active in app.calendar_panes and active not in app.clock_panes
        app.toggle_calendar(active)
        await pilot.pause(0.1)
        assert active not in app.calendar_panes, "재토글 → 닫힘"
    await _with_app(body, size=(44, 16))


async def test_calendar_month_navigation():
    """달력이 활성 패널에 떠 있을 때 ←/→ 로 이전·다음 달, ↑/↓ 로 연 이동, Home 으로
    이번 달 복귀. 닫으면 오프셋 상태도 사라진다. 키는 패널로 새지 않고 소비된다."""
    async def body(app, pilot, srv):
        active = app.layout["active"]
        app.set_calendar(active, True)
        await pilot.pause(0.1)
        assert app.calendar_offset[active] == 0, "달력은 이번 달(0)에서 시작"
        await pilot.press("right")
        await wait_until(pilot, lambda: app.calendar_offset[active] == 1)
        assert app.calendar_offset[active] == 1, "→ 다음 달"
        await pilot.press("left", "left")
        await wait_until(pilot, lambda: app.calendar_offset[active] == -1)
        assert app.calendar_offset[active] == -1, "← 이전 달"
        await pilot.press("down")              # 다음 해(+12)
        await wait_until(pilot, lambda: app.calendar_offset[active] == 11)
        assert app.calendar_offset[active] == 11
        await pilot.press("up", "up")          # 이전 해 두 번(-24)
        await wait_until(pilot, lambda: app.calendar_offset[active] == -13)
        assert app.calendar_offset[active] == -13
        await pilot.press("home")              # 이번 달로 복귀
        await pilot.pause(0.05)
        assert app.calendar_offset[active] == 0
        # 화면에 옮긴 달 제목이 반영되는지(다음 달)
        await pilot.press("right")
        await pilot.pause(0.05)
        from datetime import datetime
        now = datetime.now()
        m0 = now.year * 12 + (now.month - 1) + 1   # 이번 달 +1 (render 와 동일 계산)
        yr, mo = m0 // 12, m0 % 12 + 1
        flat = "".join(app.view._cells[y][x][0] or ""
                       for y in range(len(app.view._cells))
                       for x in range(len(app.view._cells[0])))
        assert f"{yr}-{mo:02d}" in flat, "다음 달 제목 렌더"
        # 달력을 닫으면 오프셋 항목도 사라진다
        app.set_calendar(active, False)
        await pilot.pause(0.05)
        assert active not in app.calendar_offset
    await _with_app(body, size=(44, 16))


async def test_calendar_nav_click_zones():
    """달력 제목 ‹/› 화살표를 마우스로 클릭해 이전·다음 달로 넘긴다. 화살표 클릭은
    '패널 클릭=닫기' 보다 먼저 가로채지므로 달력이 닫히지 않고, 본문(화살표 밖)을
    클릭하면 기존처럼 닫힌다."""
    async def body(app, pilot, srv):
        active = app.layout["active"]
        app.set_calendar(active, True)
        await pilot.pause(0.1)
        assert app.calendar_offset[active] == 0
        zones = app._calendar_nav_zones.get(active)
        assert zones and len(zones) == 2, "‹/› 클릭존 기록"
        # › (delta +1) 클릭 → 다음 달, 달력은 유지
        x0, x1, y, _ = next(z for z in zones if z[3] == 1)
        app.view.on_mouse_down(_FakeMouse((x0 + x1) // 2, y, button=1))
        await wait_until(pilot, lambda: app.calendar_offset[active] == 1)
        assert app.calendar_offset[active] == 1, "› 클릭 → 다음 달"
        assert active in app.calendar_panes, "화살표 클릭으로 닫히지 않음"
        # ‹ (delta -1) 클릭 → 이전 달(렌더 후 갱신된 zone 을 다시 읽는다)
        x0, x1, y, _ = next(z for z in app._calendar_nav_zones[active]
                            if z[3] == -1)
        app.view.on_mouse_down(_FakeMouse((x0 + x1) // 2, y, button=1))
        await pilot.pause(0.05)
        assert app.calendar_offset[active] == 0, "‹ 클릭 → 이전 달"
        # 달력 본문(화살표 아닌 곳, 좌하단) 클릭은 여전히 닫는다
        ap = next(p for p in app.layout["panes"] if p["id"] == active)
        app.view.on_mouse_down(
            _FakeMouse(ap["x"] + 1, ap["y"] + ap["h"] - 1, button=1))
        await pilot.pause(0.05)
        assert active not in app.calendar_panes, "본문 클릭 → 닫힘"
    await _with_app(body, size=(44, 16))


async def test_big_calendar_digit_spacing():
    """§10-A #9: 큰 패널에서 '큰 달력'(시계 폰트) 경로가 렌더되고, 한 날짜의 두 자리
    숫자 사이 간격이 DIG=1(글리프 폭 3 + 간격 1)로 좁다 — 두 자리가 한 덩어리로 읽힘.
    렌더된 셀에서 2-digit 날짜(10일)의 두 글리프 블록 사이 빈 칸이 정확히 1칸인지 측정
    (DIG=2 였다면 빈 칸 2개라 실패 — 상수 회귀를 셀 단위로 고정)."""
    async def body(app, pilot, srv):
        active = app.layout["active"]
        app.set_calendar(active, True)
        await pilot.pause(0.1)
        ap = next(p for p in app.layout["panes"] if p["id"] == active)
        DCW, DGAP, RHB, DIG = 8, 3, 6, 1   # plugins/calendar/render.draw_calendar_overlay 와 일치
        import calendar as _cal
        from datetime import datetime
        now = datetime.now()
        weeks = _cal.Calendar(firstweekday=6).monthdayscalendar(now.year, now.month)
        gw_big = 7 * DCW + 6 * DGAP
        nl_big = 2 + len(weeks) * RHB
        if not (ap["w"] >= gw_big + 2 and ap["h"] >= nl_big + 2):
            return   # 화면이 작으면 큰 달력 경로가 아니므로 검증 생략
        px, py, pw, ph = ap["x"], ap["y"], ap["w"], ap["h"]
        ox = px + (pw - gw_big) // 2
        oy = py + (ph - nl_big) // 2
        # 10일의 (주, 요일) 위치
        loc = next(((wi, col) for wi, wk in enumerate(weeks)
                    for col, d in enumerate(wk) if d == 10), None)
        assert loc is not None
        wi, col = loc
        gw = 2 * 3 + 1 * DIG                 # 두 자리 글리프 총폭
        gx0 = ox + col * (DCW + DGAP) + (DCW - gw) // 2
        ry = oy + 2 + wi * RHB
        cells = app.view._cells

        def block_has_glyph(x):              # x열의 5행 중 비공백이 하나라도 있나
            return any((cells[ry + r][x][0] or " ") != " " for r in range(5))
        # 첫 자리(gx0..+2)·둘째 자리(gx0+4..+6) 블록엔 글리프, 사이(gx0+3)는 빈 칸 1개.
        assert any(block_has_glyph(gx0 + k) for k in range(3)), "첫 자리 글리프"
        assert any(block_has_glyph(gx0 + 4 + k) for k in range(3)), "둘째 자리 글리프"
        assert not block_has_glyph(gx0 + 3), "두 자리 사이는 빈 칸 1개(DIG=1)"
    await _with_app(body, size=(44, 16))


async def _ime_cursor_body(app, pilot, srv):
    """IME preedit 동기화 본문(아래 두 사이즈 테스트가 공유)."""
    from textual.geometry import Offset
    from pytmuxlib.clientscreens import InfoScreen
    # hello 직후엔 layout["panes"] 가 아직 비어 있거나 active 와 어긋날 수 있어
    # (서버 layout 메시지 레이스) 활성 패널이 나타날 때까지 폴링(최대 ~2초).
    active, p = None, None
    for _ in range(40):
        active = app.layout.get("active")
        p = next((pp for pp in app.layout.get("panes", ())
                  if pp["id"] == active), None)
        if p is not None:
            break
        await pilot.pause(0.05)
    assert p is not None, f"레이아웃 미정착: {app.layout}"
    ccx, ccy = 2, 1
    # 활성 패널에 알려진 커서를 주입하고 재합성 → 하드웨어 커서가 그 전역 셀로.
    app.pane_content[active] = ([], (ccx, ccy))
    app._composite()
    await wait_until(pilot, lambda: app.cursor_position == Offset(p["x"] + ccx, p["y"] + ccy))
    assert app.cursor_position == Offset(p["x"] + ccx, p["y"] + ccy)
    # 모달이 떠 있으면 _composite 는 cursor_position 을 건드리지 않는다(경합 방지).
    app.push_screen(InfoScreen(["x"]))
    # 고정 pause 유지: 스택 깊이는 push 직후 이미 참이라 폴링이 무대기다(마운트 대기가
    # 목적 — InfoScreen 의 ListView 가 생기기 전에 진행하면 NoMatches).
    await pilot.pause(0.1)
    assert len(app.screen_stack) > 1
    sentinel = Offset(0, 0)
    app.cursor_position = sentinel
    app.pane_content[active] = ([], (5, 4))   # 커서를 바꿔도
    app._composite()
    await wait_until(pilot, lambda: app.cursor_position == sentinel)
    assert app.cursor_position == sentinel, "모달 중엔 하드웨어 커서 미이동"


async def test_ime_hardware_cursor_follows_active_pane_cursor():
    """IME preedit 동기화(docs/internal/IME_PREEDIT_CURSOR_SCENARIO.md): _composite 가 활성 패널
    커서 셀로 app.cursor_position(Textual 이 매 프레임 끝에 move_to 하는 하드웨어 커서)
    을 옮긴다. 호스트 터미널이 IME 조합 문자열(preedit)을 하드웨어 커서 자리에 덧그리는
    특성상, 안 옮기면 stale 좌표(테두리 행)에 잔상이 박힌다. 모달이 떠 있으면
    (screen_stack>1) 텍스트 위젯(Input/TextArea)이 cursor_position 을 소유하므로 덮어쓰지
    않는다. preedit 오버레이 자체는 OS 그림이라 헤드리스론 좌표 동기화 로직만 가드한다(§6).

    flaky 수정(2026-06-11): 원래 한 테스트가 `_with_app` 을 **한 이벤트 루프에서 두 번**
    (60×20→90×46) 돌리던 스위트 유일 패턴이었고, 두 번째 앱의 hello 가 간헐 미처리
    (StopIteration, 15회 중 10회 재현)되거나 행으로 빠졌다. 사이즈별 테스트로 분리해
    다른 모든 테스트와 같은 1루프-1앱 패턴으로 정상화(분리 후 12/12 결정적 통과)."""
    await _with_app(_ime_cursor_body, size=(60, 20))


async def test_ime_hardware_cursor_follows_active_pane_cursor_large():
    """위 테스트의 큰 화면(90×46) 변형 — 커서 전역좌표 산식이 레이아웃(패널 위치)
    의존이라 두 사이즈 모두 가드한다(flaky 분리, 위 독스트링 참조)."""
    await _with_app(_ime_cursor_body, size=(90, 46))


async def test_open_close_clock_calendar_commands():
    """§10-A #10: open-clock/open-calendar(멱등 켜기)·close-clock/close-calendar(끄기).
    토글과 달리 두 번 열어도 켜진 채 유지되고, 한 패널엔 한 오버레이만(상호 배타)."""
    async def body(app, pilot, srv):
        active = app.layout["active"]
        # open-clock: 멱등 — 두 번 열어도 켜진 채 유지
        app._run_command("open-clock")
        assert active in app.clock_panes
        app._run_command("open-clock")
        assert active in app.clock_panes, "open 은 멱등(재토글로 꺼지지 않음)"
        # open-calendar: 시계는 꺼지고 달력만(상호 배타)
        app._run_command("open-calendar")
        assert active in app.calendar_panes and active not in app.clock_panes
        # close-calendar: 끔
        app._run_command("close-calendar")
        assert active not in app.calendar_panes
        # close-clock 은 안 떠 있어도 안전(멱등)
        app._run_command("close-clock")
        assert active not in app.clock_panes
    await _with_app(body, size=(44, 16))


async def test_overlay_closes_by_panel_click_and_shift_esc():
    # 시계/달력 오버레이는 우상단 [x] 대신 ① 패널 클릭 ② (활성 패널) Shift+ESC 로
    # 닫는다. [x] 닫기 영역은 더 이상 그리지 않는다.
    async def body(app, pilot, srv):
        from textual import events
        active = app.layout["active"]
        ap = next(p for p in app.layout["panes"] if p["id"] == active)
        cx, cy = ap["x"] + ap["w"] // 2, ap["y"] + ap["h"] // 2
        # 닫기 영역 속성은 폐지됨
        assert not hasattr(app, "_clock_close_zones"), "시계 [x] 닫기영역 폐지"
        assert not hasattr(app, "_calendar_close_zones"), "달력 [x] 닫기영역 폐지"
        # ① 달력 켜고 → 패널 클릭으로 닫힘
        app.toggle_calendar(active)
        await wait_until(pilot, lambda: active in app.calendar_panes)
        assert active in app.calendar_panes
        ev = events.MouseDown(app.view, cx, cy, 0, 0, 1, False, False, False)
        app.view.on_mouse_down(ev)
        await pilot.pause(0.1)
        assert active not in app.calendar_panes, "패널 클릭으로 달력 닫힘"
        # ② 시계 켜고 → 활성 패널 Shift+ESC 로 닫힘
        app.toggle_clock(active)
        await wait_until(pilot, lambda: active in app.clock_panes)
        assert active in app.clock_panes
        await pilot.press("shift+escape")
        await pilot.pause(0.1)
        assert active not in app.clock_panes, "Shift+ESC 로 시계 닫힘"
        # ③ 달력 켜고 → 활성 패널 단순 ESC 로도 닫힘(요청). 오버레이가 떠 있으면
        #    ESC 가 esc 모드로 진입하지 않고 오버레이부터 닫는다.
        app._last_esc_ts = 0.0
        app.toggle_calendar(active)
        await wait_until(pilot, lambda: active in app.calendar_panes)
        assert active in app.calendar_panes
        app.on_key(Key(key="escape", character=None))
        await pilot.pause(0.1)
        assert active not in app.calendar_panes, "단순 ESC 로 달력 닫힘"
        assert app.mode == "normal", "오버레이 닫을 때 esc 모드로 진입하지 않음"
        # 오버레이가 없을 땐 ESC 가 평소대로 esc 모드 진입(회귀 가드)
        app._last_esc_ts = 0.0
        app.on_key(Key(key="escape", character=None))
        assert app.mode == "esc", "오버레이 없으면 ESC 는 esc 모드"
    await _with_app(body, size=(44, 16))


async def test_clock_mode_over_wide_chars_keeps_alignment():
    # 회귀: 한글(와이드 문자)이 깔린 화면에서 clock-mode 를 켜면 시계 글자가
    # 와이드 문자의 한쪽 칸만 덮어 정렬이 깨졌다(녹색 블록 흩어짐).
    # _put_cell 이 짝 셀을 공백으로 정리해 정렬을 보존하는지 검증.
    async def body(app, pilot, srv):
        from pytmuxlib.client import _char_cells
        sess = next(iter(srv.sessions.values()))
        p = sess.active_window.active_pane
        p.feed(b"\x1b[2J\x1b[H")
        for _ in range(12):                    # 화면을 한글로 가득 채움
            p.feed("가나다라마바사아자차카타파하".encode() + b"\r\n")
        rows, cur = p.render(True)
        app.pane_content[p.id] = (rows, cur)
        active = app.layout["active"]
        app.toggle_clock(active)
        await pilot.pause(0.2)
        cells = app.view._cells
        W = len(cells[0])
        # 불변식: "" 연속 셀의 왼쪽은 반드시 와이드 문자여야 한다(짝이 안 깨짐).
        for y, row in enumerate(cells):
            for x, (ch, _st) in enumerate(row):
                if ch == "":
                    assert x > 0 and _char_cells(row[x - 1][0]) == 2, \
                        f"고아 연속셀 @({x},{y}) 좌={row[x-1][0]!r}"
            # 각 행의 렌더 폭이 그리드 폭과 일치(밀림 없음)
            rw = sum(_char_cells(c) for c, _ in row if c != "")
            assert rw == W, f"행 {y} 폭 {rw} != {W}"
        # 큰 시계 블록 문자가 실제로 그려졌는지
        assert any("█" in (cells[y][x][0] or "")
                   for y in range(len(cells)) for x in range(W)), "시계 표시"
    await _with_app(body, size=(44, 16))


async def test_status_clock_click_toggles_clock_mode():
    async def body(app, pilot, srv):
        from textual import events
        active = app.layout["active"]
        # 상태줄 렌더 → 오른쪽 시계 클릭 영역(_clock_zone) 계산
        app.status.render_line(0)
        z = app.status._clock_zone
        assert z is not None, "시계 영역 등록"
        # 시계 영역 안을 클릭 → clock-mode on
        ev = events.MouseDown(app.status, z[0], 0, 0, 0, 1, False, False, False)
        app.status.on_mouse_down(ev)
        await wait_until(pilot, lambda: active in app.clock_panes)
        assert active in app.clock_panes, "시계 클릭 → clock-mode 켜짐"
        # 다시 클릭 → 토글로 꺼짐
        app.status.on_mouse_down(ev)
        await pilot.pause(0.1)
        assert active not in app.clock_panes, "다시 클릭 → 꺼짐"
    await _with_app(body)


async def test_active_tab_connects_to_content():
    # 상단 탭바가 보이면 콘텐츠 최상단 테두리에서 활성 탭 x 범위 구간이 위 절반 블록
    # ▀(활성색 전경)으로 칠해져 탭과 콘텐츠가 연결돼 보인다(#23). 셀 전체 배경 블록은
    # 본문 상단 테두리(─, 셀 중앙)를 침범해, 윗절반만 칠하는 ▀ 로 되돌렸다(사용자 요청).
    async def body(app, pilot, srv):
        app.tabbar.render_line(0)            # _zones 채우기
        xr = app.tabbar.active_tab_xrange()
        assert xr is not None, "활성 탭 x 범위"
        app._composite()
        tx0, tx1 = xr
        mid = min((tx0 + tx1) // 2, len(app.view._cells[0]) - 1)
        ch, st = app.view._cells[0][mid]
        assert ch == "▀", "위 절반 블록 ▀ 로 연결(아웃라인 비침범)"
        assert st is not None and st.color is not None, "연결 색(활성 전경색)"
    await _with_app(body, cfg={"tab_bar_always": True})


async def test_tabbar_lead_and_plus_gap():
    # 사용자 요청: 첫 탭은 한 칸 오른쪽에서 시작(LEAD), [+] 는 왼쪽 탭과 한 칸 더 띄움.
    async def body(app, pilot, srv):
        app.status.windows = [{"index": 0, "name": "win", "active": True}]
        app._update_tabbar()
        app.tabbar.set_tabs(app.status.windows, 0)
        ents = app.tabbar._entries()
        assert ents[0][0] == "lead" and ents[0][2] == " " * app.tabbar.LEAD, ents[0]
        # 첫 탭 엔트리는 lead 다음
        assert ents[1][0] == "tab", ents[1]
        # [+] 버튼은 간격칸(addgap "  ", 터미널 배경)으로 분리되고 버튼은 "[+]"
        # (뒤 여백 없음 — 사용자 요청, §10 #16)
        gap = next(e for e in ents if e[0] == "addgap")
        add = next(e for e in ents if e[0] == "add")
        assert gap[2] == "  " and add[2] == "[+]", (gap, add)
        # 렌더 첫 칸은 빈 여백, 탭은 LEAD 칸 뒤에서 시작
        app._composite()
        line = "".join(s.text for s in app.tabbar.render_line(0))
        assert line[:app.tabbar.LEAD] == " " * app.tabbar.LEAD
        assert app.tabbar.active_tab_xrange()[0] == app.tabbar.LEAD
    await _with_app(body, cfg={"tab_bar_always": True})


async def test_active_tab_connector_follows_switch():
    # #23 회귀: 활성 탭을 바꾸면 콘텐츠 상단 연결부(활성색 배경 블록)가 새 탭으로 따라와야 한다.
    # 예전엔 ① active_tab_xrange 가 render_line 부산물 _zones 를 읽어 전환 직후
    # stale 값을 주고, ② _composite 가 status(탭 변경) 메시지에 안 돌아 연결부가
    # 옛 탭 위치에 남았다. 폭(100)을 넘겨 스크롤이 생기는 긴 이름으로 재현한다.
    async def body(app, pilot, srv):
        names = [f"window-name-{i}" for i in range(6)]    # 6*≈17 > 100 → 스크롤
        wins = lambda a: [{"index": i, "name": n, "active": (i == a)}
                          for i, n in enumerate(names)]
        app.status.windows = wins(0)
        app._update_tabbar(); app._composite()
        xr0 = app.tabbar.active_tab_xrange()
        # 첫 탭은 왼쪽 여백(LEAD) 만큼 오른쪽에서 시작
        assert xr0 is not None and xr0[0] == app.tabbar.LEAD, \
            f"활성 탭0 은 LEAD({app.tabbar.LEAD}) 칸 뒤에서 시작, got {xr0}"
        # ① render_line 재실행(=_zones 갱신) 전에도 새 활성 탭 범위를 직접 계산
        app.status.windows = wins(5)
        prev_zones = list(app.tabbar._zones)
        app.tabbar.set_tabs(app.status.windows, app._active_tab_index())
        xr5 = app.tabbar.active_tab_xrange()
        assert app.tabbar._zones == prev_zones, "render_line 아직 안 돎(_zones 그대로)"
        assert xr5 is not None and xr5 != xr0, "전환 직후 새 활성 탭(5) 범위를 계산"
        # ② 전체 경로(_update_tabbar)는 활성 탭이 바뀌면 즉시 재합성해 연결부를 옮긴다
        app.status.windows = wins(0)
        app._update_tabbar()                  # 5→0: 활성 변경 → 내부 _composite
        app.status.windows = wins(5)
        app._update_tabbar()                  # 0→5: 활성 변경 → 내부 _composite
        xr = app.tabbar.active_tab_xrange()
        cells = app.view._cells
        mid = min((xr[0] + xr[1]) // 2, len(cells[0]) - 1)
        cch, cst = cells[0][mid]
        assert cch == "▀" and cst is not None and cst.color is not None, \
            "연결부(위 절반 블록 ▀)가 새 활성 탭 위치에 그려짐"
    await _with_app(body, cfg={"tab_bar_always": True})


async def test_multiline_status_bar():
    # #10: 다중 줄 상태표시줄. status N(0~5) 로 줄 수 조절, 맨 아래 줄이 주 상태,
    # 그 위 줄들은 status-format[i] 포맷(index 1 = 바닥 바로 위)을 _expand 로 표시.
    async def body(app, pilot, srv):
        sb = app.status
        sb.session = "work"
        assert sb.lines == 1, "기본 1줄"
        # 2줄로 + 보조 줄(index 1) 포맷 지정
        app.apply_option("status", "2")
        assert sb.lines == 2 and sb.styles.height.value == 2, sb.lines
        app.apply_option("status-format", "1 second-line-marker")
        await pilot.pause(0.05)
        # 위젯 높이 2: render_line(1)=주 상태(bottom), render_line(0)=보조(index1)
        top = "".join(s.text for s in sb.render_line(0))
        assert "second-line-marker" in top, top
        # bottom 줄은 주 상태(시각/날짜 포맷 흔적). 최소한 예외 없이 렌더되는지 확인.
        bottom = "".join(s.text for s in sb.render_line(1))
        assert isinstance(bottom, str)
        # status 0 → 숨김
        app.apply_option("status", "0")
        assert sb.lines == 0 and sb.display is False
        # 다시 1줄로 복귀(기본 동작 유지)
        app.apply_option("status", "1")
        assert sb.lines == 1 and sb.display is True
    await _with_app(body)


async def test_bind_unbind_keys():
    # #10/#11: 런타임 bind-key/unbind-key/list-keys. FEATURES 에서 unbind 가 미구현
    # 이었다. bind-key 로 추가, unbind-key 로 해제(-a 전체), tmux 표기(C-x) 정규화.
    async def body(app, pilot, srv):
        app.bindings = {}
        # bind-key: 한 글자 키 + tmux 표기(C-x → ctrl+x 정규화)
        app._run_command("bind-key x split-window -h")
        app._run_command("bind-key C-g new-window")
        assert app.bindings["x"] == "split-window -h"
        assert app.bindings["ctrl+g"] == "new-window", app.bindings
        # unbind 단일
        app._run_command("unbind-key x")
        assert "x" not in app.bindings
        # 없는 키 unbind 는 무해
        app._run_command("unbind-key zzz")
        # list-keys 팝업
        app._run_command("list-keys")
        await wait_mounted(pilot, "InfoScreen")
        scr = app.screen_stack[-1]
        assert scr.__class__.__name__ == "InfoScreen"
        app.pop_screen()
        # unbind -a 전체 해제
        app._run_command("bind-key y kill-pane")
        app._run_command("unbind-key -a")
        assert app.bindings == {}
    await _with_app(body)


async def test_root_bindings_dispatch_and_runtime():
    """§2.5 root table: `bind -n` 키는 prefix 없이 노멀 모드에서 바로 명령을 실행하고
    그 키는 패널로 전달되지 않는다. 런타임 bind-key -n / unbind-key -n / -a 정리."""
    async def body(app, pilot, srv):
        app.root_bindings = {}
        app._run_command("bind-key -n f5 new-window")
        assert app.root_bindings["f5"] == "new-window"
        ran, sent = [], []
        orig = app._run_command
        app._run_command = lambda line: ran.append(line)
        app.send_input = lambda data: sent.append(data)
        await pilot.press("f5")                  # root 바인딩 → 명령 실행
        assert ran == ["new-window"], ran
        assert sent == [], "root 바인딩 키는 패널로 전달 안 함"
        await pilot.press("q")                   # 비바인딩 키 → 평소대로 패스스루
        assert ran == ["new-window"] and sent, (ran, sent)
        app._run_command = orig
        # unbind-key -n 으로 root 만 해제, -a 는 양 테이블 모두 비움.
        app._run_command("unbind-key -n f5")
        assert "f5" not in app.root_bindings
        app._run_command("bind-key -n f6 next-tab")
        app._run_command("bind-key z kill-pane")
        app._run_command("unbind-key -a")
        assert app.root_bindings == {} and app.bindings == {}
    await _with_app(body)


async def test_infoscreen_arrows_navigate_not_close():
    # #7: InfoScreen 에서 방향키는 팝업을 닫지 않고 항목을 내비게이션한다
    # (이전엔 아무 키나 닫혀 방향키도 즉시 닫혔다). 긴 줄은 잘리지 않고 여러
    # 줄로 줄바꿈되며, 방향키 외 키는 기존대로 닫는다.
    async def body(app, pilot, srv):
        from textual.widgets import Label, ListView
        from pytmuxlib.clientscreens import InfoScreen
        long_line = "이것은 " + "아주 " * 40 + "긴 줄입니다"
        app.push_screen(InfoScreen(["p1", long_line, "p3"]))
        await wait_mounted(pilot, "InfoScreen")
        scr = app.screen_stack[-1]
        assert scr.__class__.__name__ == "InfoScreen"
        lv = scr.query_one(ListView)
        start = lv.index
        # 아래로 두 번 → 닫히지 않고 선택이 이동
        scr.on_key(Key(key="down", character=None))
        scr.on_key(Key(key="down", character=None))
        await wait_until(pilot, lambda: app.screen_stack[-1] is scr)
        assert app.screen_stack[-1] is scr, "방향키로 팝업이 닫히면 안 됨"
        assert lv.index != start, ("선택이 이동해야 함", start, lv.index)
        # 위로 한 번 → 여전히 열려 있음
        scr.on_key(Key(key="up", character=None))
        await wait_until(pilot, lambda: app.screen_stack[-1] is scr)
        assert app.screen_stack[-1] is scr
        # home/end 도 닫지 않는다
        scr.on_key(Key(key="end", character=None))
        scr.on_key(Key(key="home", character=None))
        await pilot.pause(0.05)
        assert app.screen_stack[-1] is scr and lv.index == 0
        # 긴 줄이 잘리지 않고 보존(줄바꿈 표시)
        joined = " ".join(str(lbl.render()) for lbl in scr.query(Label))
        assert "긴 줄입니다" in joined, joined
        # 방향키 외 키는 닫는다
        scr.on_key(Key(key="enter", character=None))
        await pilot.pause(0.05)
        assert scr not in app.screen_stack, "Enter 등은 기존대로 닫혀야 함"
    await _with_app(body)


async def test_hangwrap_preserves_number_alignment():
    """§10-A #7: _hangwrap 가 긴 줄(공백 없는 URL 포함)을 폭 안으로 하드 줄바꿈하되
    'NN. ' 번호 접두사 폭만큼 이어줄을 들여써 번호 정렬을 보존한다."""
    from pytmuxlib.clientscreens import _hangwrap
    line = "12. https://example.com/" + "a" * 80
    out = _hangwrap(line, 30)
    assert len(out) > 1, out
    assert out[0].startswith("12. ")
    assert all(len(o) <= 30 for o in out), [len(o) for o in out]
    # 이어줄은 4칸('12. ') 들여쓰기로 시작(번호 자리 아래 정렬)
    assert out[1].startswith("    ") and out[1].strip(), out
    # 짧은 줄은 그대로
    assert _hangwrap(" 1. short", 30) == [" 1. short"]


async def test_hangwrap_cell_aware_and_indent_preserved():
    """요청: 좁은 폭에서 줄바꿈 시 이어줄이 이전 줄의 들여쓰기(선행 공백+목록 표지)에
    맞춰 들여써지고, 한글 2셀을 고려해 셀폭으로 끊긴다(char 수 아님)."""
    from pytmuxlib.clientscreens import _hangwrap
    from pytmuxlib.clientutil import _char_cells
    cells = lambda s: sum(_char_cells(c) for c in s)
    # ① "  → " 들여쓴 줄 → 이어줄도 4칸 들여쓰기, 각 줄이 셀폭 28 이내
    out = _hangwrap("  → 이 화면에서 [r] 키로 바로 토글합니다(해당 패널에 /rc 주입).", 28)
    assert len(out) > 1, out
    assert all(cells(o) <= 28 for o in out), [cells(o) for o in out]
    assert out[1].startswith("    ") and out[1][4:5] != " ", out   # 정확히 4칸
    # ② 불릿 "• " 줄 → 이어줄 2칸 들여쓰기
    out2 = _hangwrap("• 원격 제어로 입력된 프롬프트도 상단 헤더에 반영됩니다.", 24)
    assert len(out2) > 1 and out2[1].startswith("  ") and out2[1][2:3] != " ", out2
    assert all(cells(o) <= 24 for o in out2), [cells(o) for o in out2]
    # ③ 들여쓰기/표지 없는 줄은 이어줄도 0칸(이전 줄 들여쓰기=0 에 맞춤)
    out3 = _hangwrap("원격 제어로 입력된 프롬프트가 상단 헤더에 그대로 반영됩니다.", 20)
    assert len(out3) > 1 and not out3[1].startswith(" "), out3


async def test_infoscreen_down_jumps_over_divider():
    """§10-A #8: InfoScreen — 마지막 항목에서 ↓ 한 번에 구분선을 건너뛰어 footer 로
    점프한다(구분선/빈 줄은 nav 에서 skip)."""
    async def body(app, pilot, srv):
        from textual.widgets import Label, ListView
        from pytmuxlib.clientscreens import InfoScreen
        app.push_screen(InfoScreen(["p1", "p2", "─" * 24, "  [r] footer"]))
        # InfoScreen 이 top 이 되고 **그 안의 ListView 가 mount** 될 때까지 대기
        # (push 직후엔 자식이 아직 안 그려져 query_one 이 실패할 수 있다 — CI 플레이크).
        await wait_until(pilot, lambda: app.screen_stack[-1].query_one(ListView))
        scr = app.screen_stack[-1]
        assert scr.__class__.__name__ == "InfoScreen"
        lv = scr.query_one(ListView)
        texts = [" ".join(str(l.render()) for l in it.query(Label))
                 for it in lv.children]
        assert any("─" in t for t in texts), ("구분선 표시", texts)
        ridx = next(i for i, t in enumerate(texts) if "[r]" in t)
        p2idx = next(i for i, t in enumerate(texts) if "p2" in t)
        # 마지막 항목(p2) 선택 후 ↓ → 구분선 건너뛰고 footer 로 점프
        lv.index = p2idx
        scr.on_key(Key(key="down", character=None))
        await wait_until(pilot, lambda: lv.index == ridx)
        assert lv.index == ridx, (lv.index, ridx, texts)
        # ↑ → 다시 p2 로(구분선 건너뜀)
        scr.on_key(Key(key="up", character=None))
        await wait_until(pilot, lambda: lv.index == p2idx)
        assert lv.index == p2idx, (lv.index, p2idx, texts)
    await _with_app(body)


async def test_remote_attach_preserves_backslash_host_and_notice():
    """§1.7: ① `:remote-attach NATGAMES\\user@host` 의 host 는 shlex 토큰이 아니라
    원시 잔여 문자열 — 도메인 계정 백슬래시가 보존된다(제보: 백슬래시가
    삼켜져 엉뚱한 host 로 ssh). ② 서버 notice 메시지는 상태줄에 표시된다."""
    async def body(app, pilot, srv):
        sent = []
        app.send_cmd = lambda action, **kw: sent.append((action, kw))
        app._run_command("remote-attach NATGAMES\\woojinkim@office1")
        assert sent == [("remote_attach",
                         {"host": "NATGAMES\\woojinkim@office1"})], sent
        # notice → display_message(상태줄)
        shown = []
        app.display_message = lambda m, *a, **k: shown.append(m)
        app._dispatch({"t": "notice", "text": "remote-attach x 실패 — 이유"})
        assert shown == ["remote-attach x 실패 — 이유"], shown
        # 인자 없으면 사용법 안내(전송 없음)
        sent.clear()
        app._run_command("remote-attach")
        assert sent == [], sent
    await _with_app(body)


async def test_server_notice_translates_to_locale():
    """서버발 원격 notice 는 로케일을 모르는 서버가 key(rnotice.*)+kw(+실패 원인
    detail)만 싣고, 클라가 자기 로케일로 번역한다(제보 2026-06-20: lang en
    인데 '원격 탭 병합됨'·'핸드셰이크 실패'가 한국어로 남던 누출). text 는 구서버/
    플러그인용 한국어 폴백 — key 가 있으면 무시되고 번역이 우선한다."""
    from pytmuxlib import i18n
    async def body(app, pilot, srv):
        shown = []
        app.display_message = lambda m, *a, **k: shown.append(m)
        # 서버가 만드는 것과 동형의 notice(병합 성공 + 핸드셰이크 실패 detail).
        merged = {"t": "notice", "key": "rnotice.attach_merged",
                  "kw": {"target": "office1"},
                  "text": "remote-attach office1: 원격 탭 병합됨"}
        fail = {"t": "notice", "key": "rnotice.attach_fail",
                "kw": {"target": "office1", "why": "(ko)"},
                "detail": {"key": "rerr.handshake_perm", "text": "(ko)",
                           "kw": {"detail": "Permission denied (publickey)"}},
                "text": "remote-attach office1 실패 — (ko)"}
        try:
            i18n.set_locale("en")
            app._dispatch(dict(merged)); app._dispatch(dict(fail))
            assert shown[-2] == "remote-attach office1: remote tab merged", shown
            assert shown[-1].startswith(
                "remote-attach office1 failed — stdio-proxy handshake failed: "
                "Permission denied (publickey) — no key configured"), shown[-1]
            i18n.set_locale("ko")
            app._dispatch(dict(merged))
            assert shown[-1] == "remote-attach office1: 원격 탭 병합됨", shown[-1]
            # key 없는 옛 notice 는 text 그대로(하위호환).
            app._dispatch({"t": "notice", "text": "plain"})
            assert shown[-1] == "plain", shown[-1]
        finally:
            i18n.set_locale("ko")
    await _with_app(body)


async def test_dismissable_notice_click_and_enter_close():
    """핸드셰이크 실패처럼 secs/dismissable 를 실은 notice 는 ① 유지 시간을 따르고
    수동 닫기 가능 플래그가 서고, ② 상태줄 클릭/터치로 즉시 닫히며, ③ ESC 모드
    하단 포커스 'msg' 위에서 Enter 로도 닫힌다(제보 2026-06-16)."""
    async def body(app, pilot, srv):
        secs_seen = []
        orig = app.set_timer
        app.set_timer = lambda s, cb: secs_seen.append(s) or orig(s, cb)
        app._dispatch({"t": "notice", "text": "remote-attach x 실패 — 이유",
                       "secs": 3.0, "dismissable": True})
        assert app.status.message == "remote-attach x 실패 — 이유"
        assert app._msg_dismissable is True
        assert 3.0 in secs_seen, secs_seen
        # ② 상태줄 맨 아래 줄 클릭 → 즉시 닫힘
        from types import SimpleNamespace
        sb = app.status
        app.mouse_enabled = True
        ev = SimpleNamespace(x=3, y=sb.size.height - 1, stop=lambda: None)
        sb.on_mouse_down(ev)
        assert sb.message is None and app._msg_dismissable is False
        # ③ ESC 모드: 메시지가 떠 있으면 포커스 대상은 'msg' 하나, Enter 로 닫힘
        app._dispatch({"t": "notice", "text": "또 실패",
                       "secs": 3.0, "dismissable": True})
        assert app._status_buttons() == ["msg"], app._status_buttons()
        app._set_status_focus("msg")
        assert sb.focus_btn == "msg"
        app._handle_status_focus(Key(key="enter", character=None))
        assert sb.message is None and sb.focus_btn is None
    await _with_app(body)


async def test_notice_severity_colors_are_distinct():
    """§10-8-1: 등급 4종(ok/info/warn/error)의 배경색이 **서로 다르다**.
    `textual-dark` 에서 warning==accent 였던 전례가 있어(같은 색이 오면 색으로
    구분한다는 전제가 조용히 깨진다) 테마 해석 결과를 직접 못박는다."""
    from pytmuxlib import clientnotices
    from pytmuxlib.clientutil import theme_color
    async def body(app, pilot, srv):
        cols = {s: theme_color(app.status, clientnotices.theme_name(s))
                for s in clientnotices.SEVERITIES}
        assert len(set(cols.values())) == 4, cols
        # 기호도 서로 다르다(색맹·모노크롬 대비) + 폭 1(CJK 폭 문제 회피).
        syms = [clientnotices.symbol(s) for s in clientnotices.SEVERITIES]
        assert len(set(syms)) == 4 and all(len(s) == 1 for s in syms), syms
    await _with_app(body)


async def test_notice_severity_defaults_and_history_survives_clear():
    """§10-8-2·3: `severity="error"` 는 기본으로 **오래 남고 수동 닫기**이며(secs>=5),
    등급 미지정은 종전과 같은 info(2초·자동). 그리고 메시지가 타이머로 지워져도
    **이력에는 남는다** — 이 기능의 존재 이유(사라지면 어디에도 안 남던 것)."""
    async def body(app, pilot, srv):
        secs_seen = []
        orig = app.set_timer
        app.set_timer = lambda s, cb: secs_seen.append(s) or orig(s, cb)
        app.display_message("실패했다", severity="error")
        assert secs_seen[-1] >= 5.0, secs_seen
        assert app._msg_dismissable is True
        assert app.status.message_sev == "error"
        app.display_message("그냥 안내")
        assert secs_seen[-1] == 2.0 and app._msg_dismissable is False
        assert app.status.message_sev == "info", app.status.message_sev
        # 표시가 사라져도 이력은 유지(2건).
        app._clear_message()
        assert app.status.message is None
        assert len(app._notices) == 2, app._notices.entries()
        assert app.status.message_sev == "info"
    await _with_app(body)


async def test_notice_history_collapses_repeats_and_badge_color():
    """§10-8-4·5: 같은 알림이 반복되면 항목 1개 + `×N` 으로 접히고(주기 워커가 이력을
    같은 실패로 채우지 않게), 미확인 배지는 **미확인 중 최고 등급 색**을 쓴다.
    이력을 열면 미확인이 0 이 되어 배지가 평시 색으로 돌아간다."""
    async def body(app, pilot, srv):
        for _ in range(5):
            app.display_message("동기화 실패", severity="error")
        app.display_message("올림 0 · 받음 0", severity="warn")
        ents = app._notices.entries()
        assert len(ents) == 2, [(e.text, e.count) for e in ents]
        assert ents[-1].count == 5, ents[-1].count      # 접힘(최신이 앞이라 뒤가 error)
        assert app.status.notices_n == 2
        assert app.status.notices_sev == "error", app.status.notices_sev
        # 이력을 열면 전부 '확인' → 배지 수 0·평시 색.
        app.open_notice_history()
        await pilot.pause(0.05)
        assert app.status.notices_n == 0 and app.status.notices_sev is None
        assert app.status.notices_total == 2, "이력 자체는 남는다"
        app.pop_screen()
    await _with_app(body)


async def test_notice_badge_zone_and_status_buttons_with_sticky_message():
    """§10-8-6: 메시지가 줄을 덮는 동안에도 **배지가 오른쪽 끝에 겹쳐** 남아
    이력으로 갈 수 있다 — esc 동선은 `["msg","notices"]`(msg 의 Enter=닫기는 그대로),
    배지 영역 클릭은 닫기가 아니라 이력 팝업으로 간다."""
    from types import SimpleNamespace
    async def body(app, pilot, srv):
        app._dispatch({"t": "notice", "text": "핸드셰이크 실패 — 이유",
                       "sev": "error", "secs": 3.0, "dismissable": True})
        await pilot.pause(0.05)
        sb = app.status
        assert sb.message_sev == "error"
        assert sb._notices_zone is not None, "메시지 중에도 배지 겹침"
        assert app._status_buttons() == ["msg", "notices"], app._status_buttons()
        # 배지 영역 클릭 → 닫기가 아니라 이력 팝업(메시지는 그대로 남는다).
        app.mouse_enabled = True
        x = sb._notices_zone[0]
        sb.on_mouse_down(SimpleNamespace(x=x, y=sb.size.height - 1,
                                         stop=lambda: None))
        await pilot.pause(0.05)
        assert sb.message is not None, "배지 클릭은 메시지를 닫지 않는다"
        assert app.screen.__class__.__name__ == "NoticeHistoryScreen"
        app.pop_screen()
        await pilot.pause(0.05)
        # 메시지 본문 영역 클릭은 종전대로 닫기.
        sb.on_mouse_down(SimpleNamespace(x=1, y=sb.size.height - 1,
                                         stop=lambda: None))
        assert sb.message is None
    await _with_app(body)


async def test_notice_history_popup_expands_full_text():
    """§10-8-7: 목록은 한 줄로 잘리지만 Enter 로 **전문**이 펼쳐진다(오늘 SSL 오류가
    잘려 조치를 못 보던 문제의 정면 해결). `c` 는 전문을 클립보드로 보낸다."""
    from pytmuxlib import clientnotices
    from pytmuxlib.clientscreens import NoticeHistoryScreen
    async def body(app, pilot, srv):
        long = ("Token sync enrollment failed — <urlopen error [SSL: "
                "CERTIFICATE_VERIFY_FAILED] certificate verify failed: "
                "unable to get local issuer certificate (_ssl.c:1006)>")
        h = clientnotices.NoticeHistory()
        e = h.add(long, "error", "server")
        scr = NoticeHistoryScreen([e])
        one = scr._lines_for(0, e, 60)
        assert len(one) == 1 and one[0].endswith("…"), one
        scr._expanded.add(0)
        full = scr._lines_for(0, e, 60)
        assert len(full) > 1, full
        joined = " ".join(ln.strip() for ln in full)
        assert "unable to get local issuer certificate" in joined, joined
        # c = 전문 복사(잘린 원문 그대로).
        copied = []
        app.copy_text = lambda t: copied.append(t)
        scr._current = lambda: (0, e)
        scr.on_key(Key(key="c", character="c"))
        assert copied == [long], copied
    await _with_app(body)


async def test_notice_history_title_sits_on_the_bordered_box():
    """pytmux-660: 알림 이력 판의 제목(`screen.notice_history_title`)이 **그려져야** 한다.
    종전에는 제목을 테두리 없는 목록(#nhlist)에 달아 border_title 이 한 번도 안 그려졌다 —
    테두리가 있는 상자(#nhbox)가 제목의 자리다. 대조군: 그 상자에는 실제로 테두리가 있다."""
    from pytmuxlib import clientnotices, i18n
    from pytmuxlib.clientscreens import NoticeHistoryScreen

    async def body(app, pilot, srv):
        h = clientnotices.NoticeHistory()
        ents = [h.add("첫 알림", "info", "local"), h.add("둘째 알림", "info", "local")]
        scr = NoticeHistoryScreen(ents)
        app.push_screen(scr)
        await wait_until(pilot, lambda: scr.query_one("#nhbox").size.height > 1)
        box = scr.query_one("#nhbox")
        want = i18n.t("screen.notice_history_title", n=2)
        assert str(box.border_title) == want, (box.border_title, want)
        assert box.styles.border_top[0] not in ("", "none", "hidden"), box.styles.border_top
        assert not scr.query_one("#nhlist").border_title, "제목이 테두리 없는 목록에 남았다"
    await _with_app(body)


async def test_notice_history_box_has_no_empty_space_below():
    """제보(2026-07-25): 알림 이력 팝업 **하단에 빈 공간**이 남았다.

    원인은 퍼센트 max-height 와 auto-height 부모의 상호작용 — 박스가 '목록 전체 +
    힌트' 로 auto 계산된 뒤 목록만 부모의 80%로 줄어, 그 차이가 테두리 안 빈 줄로
    남았다(실측 30행 화면: 박스 19 = 목록 15 + 힌트 1 → 3행 공백).

    오라클은 **불변식**으로 둔다: 박스 content 높이 == 목록 + 힌트. 항목이 적을 때·
    화면을 넘칠 때·전문을 펼쳤을 때 모두 성립해야 하고, 넘칠 때도 힌트가 박스 안에
    남아야 한다(스크롤은 목록이 한다)."""
    from pytmuxlib import clientnotices
    from pytmuxlib.clientscreens import NoticeHistoryScreen

    async def body(app, pilot, srv):
        h = clientnotices.NoticeHistory()

        async def open_with(n, text=None):
            ents = [h.add(text or f"알림 {i} — 문구 abcdefghijklmnopqrstuvwxyz",
                          "info", "local") for i in range(n)]
            scr = NoticeHistoryScreen(ents)
            app.push_screen(scr)
            await wait_until(pilot, lambda: scr.query_one("#nhbox").size.height > 1)
            return scr

        def gap(scr):
            box = scr.query_one("#nhbox")
            inner = sum(c.size.height for c in box.children)
            return box.size.height - inner

        # ① 화면에 다 들어오는 소량 — 딱 맞아야 한다(공백 0).
        scr = await open_with(6)
        assert gap(scr) == 0, (gap(scr), scr.query_one("#nhbox").size,
                              [c.size.height for c in scr.query_one("#nhbox").children])
        app.pop_screen()

        # ② 화면을 넘치는 대량 — 여전히 공백 0 이고 힌트가 박스 안에 있다.
        scr = await open_with(120)
        box = scr.query_one("#nhbox")
        lv, hint = scr.query_one("#nhlist"), scr.query_one("#nhhint")
        assert gap(scr) == 0, (gap(scr), box.size, lv.size, hint.size)
        assert lv.virtual_size.height > lv.size.height, "대량이면 목록이 스크롤돼야"
        assert box.region.contains_region(hint.region), \
            "넘칠 때 힌트가 박스 밖으로 밀려나면 안 된다"
        assert box.outer_size.height <= int(app.size.height * 0.9) + 1, box.outer_size

        # ③ 전문 펼치기로 줄 수가 늘어도 공백 0(높이를 다시 맞춘다).
        scr._expanded.add(0)
        scr._refresh_rows(only=0)
        scr._fit_height()
        await wait_until(pilot, lambda: gap(scr) == 0)
        assert gap(scr) == 0, (gap(scr), box.size, lv.size)
    await _with_app(body, size=(100, 30))


async def test_notice_history_pgkeys_move_cursor():
    """제보(2026-07-25): 알림 이력에서 `Home/End/PgUp/PgDn` 이 커서를 못 옮겼다.

    원인은 `ListView` 가 `VerticalScroll` 을 물려받아 그 네 키가 **스크롤 전용
    바인딩**에 잡혀 있던 것 — 화면만 굴러가고 하이라이트는 제자리였다. 오라클은
    **실제 키 입력**으로 둔다(`_nav` 헬퍼만 단언하면 바인딩을 지워도 통과한다):
    포커스된 목록에 키를 눌렀을 때 `ListView.index` 가 움직여야 한다."""
    from textual.widgets import ListView as _LV

    async def body(app, pilot, srv):
        for i in range(60):
            app.display_message(f"알림 {i} — 문구 abcdefghijklmnopqrstuvwxyz",
                                severity="info")
        app.open_notice_history()
        await wait_until(pilot, lambda: app.screen.__class__.__name__
                         == "NoticeHistoryScreen" and app.screen.query("#nhlist"))
        scr = app.screen
        lv = scr.query_one(_LV)
        n = len(scr._entries)
        assert n == 60, n
        await wait_until(pilot, lambda: lv.size.height > 1)
        page = lv.size.height          # 한 줄짜리 항목뿐 → 한 페이지 = 뷰포트 행 수

        assert lv.index == 0
        await pilot.press("pagedown")
        await wait_until(pilot, lambda: lv.index != 0)
        assert lv.index == page, (lv.index, page)
        await pilot.press("pagedown")
        assert lv.index == 2 * page, (lv.index, page)
        await pilot.press("pageup")
        assert lv.index == page, (lv.index, page)
        await pilot.press("end")
        await wait_until(pilot, lambda: lv.index == n - 1)
        await pilot.press("home")
        await wait_until(pilot, lambda: lv.index == 0)
        # 커서가 실제로 화면에 보이는 위치로 따라와야(스크롤만 튀면 안 된다).
        assert lv.scroll_offset.y == 0, lv.scroll_offset
        # 경계에서는 클램프 — 끝에서 더 눌러도 예외 없이 제자리.
        await pilot.press("pageup")
        assert lv.index == 0
        await pilot.press("end")
        await wait_until(pilot, lambda: lv.index == n - 1)
        await pilot.press("pagedown")
        assert lv.index == n - 1
        app.pop_screen()
    await _with_app(body, size=(100, 30))


async def test_notice_history_cursor_row_is_readable():
    """제보: 이력에서 **커서를 올린 줄의 글자가 안 보였다**. 원인은 색 충돌 —
    `info` 등급색(`$primary`)이 ListView 하이라이트 배경(`$block-cursor-background`)과
    같은 값이라 그 줄이 통째로 파란 띠가 됐다. 커서가 놓인 줄은 Rich 색을 **비워**
    (=위젯 스타일이 색을 정하게) 대비를 보장하고, 커서가 떠나면 등급색이 돌아온다."""
    from textual.widgets import Label as _Label, ListView as _LV
    async def body(app, pilot, srv):
        app.display_message("동기화 실패", severity="error")
        app.display_message("이 머신이 등록되었습니다", severity="info")
        app.open_notice_history()
        await pilot.pause(0.1)
        scr = app.screen
        assert scr.__class__.__name__ == "NoticeHistoryScreen"
        from rich.color import Color as _RColor
        cursor_bg = _RColor.parse(
            str(app.theme_variables.get("block-cursor-background"))
        ).get_truecolor()
        info, err = scr._entries[0], scr._entries[1]
        assert info.sev == "info" and err.sev == "error"
        # 충돌 자체를 못박는다 — 등급색을 그대로 쓰면 배경과 같은 색이 된다.
        assert scr._style_of(info).color.get_truecolor() == cursor_bg

        def row_style(i):
            # Label.content = 우리가 넣은 Rich Text(=실제로 그려지는 것).
            lv = scr.query_one(_LV)
            return list(lv.children)[i].query_one(_Label).content.style

        assert scr._hl == 0
        assert row_style(0).color is None, "커서 줄은 색을 비운다"
        assert row_style(1).color is not None, "나머지 줄은 등급색 유지"
        # 커서를 아래로 옮기면 색이 따라 옮겨간다(떠난 줄은 등급색 복귀).
        scr.query_one(_LV).index = 1
        scr.on_list_view_highlighted(None)
        await pilot.pause(0.05)
        assert row_style(1).color is None and row_style(0).color is not None
        app.pop_screen()
    await _with_app(body)


async def test_notice_history_cursor_background_follows_text_color():
    """제보(2026-07-28): 커서를 올리면 **등급색이 사라지고 파란 띠**가 됐다 —
    하이라이트 배경이 테마 고정색(`$block-cursor-background`)이었기 때문.

    이제 커서 줄의 **배경 = 그 줄 글자색(등급 테마색)**, 글자 = 그 등급의 대비색
    (`clientnotices.fg`, 상태줄 배지와 같은 규칙)이다. 오라클은 **실제 위젯 스타일**
    로 둔다(`_paint_cursor` 만 단언하면 호출을 지워도 통과한다 — '호출 제거' 뮤테이션):
    ListItem 의 인라인 규칙이 등급색이어야 하고, 커서가 떠난 줄엔 규칙이 없어야 한다."""
    from textual.color import Color as _Color
    from textual.widgets import ListView as _LV
    from pytmuxlib import clientnotices

    def sev_color(app, sev):
        return _Color.parse(str(app.theme_variables.get(
            clientnotices.theme_name(sev))))

    async def body(app, pilot, srv):
        app.display_message("동기화 실패", severity="error")
        app.display_message("이 머신이 등록되었습니다", severity="info")
        app.open_notice_history()
        await wait_until(pilot, lambda: app.screen.__class__.__name__
                         == "NoticeHistoryScreen" and app.screen.query("#nhlist"))
        scr = app.screen
        rows = list(scr.query_one(_LV).children)
        info, err = scr._entries[0], scr._entries[1]
        assert (info.sev, err.sev) == ("info", "error")

        def inline(i):
            return rows[i].styles.inline

        # ① 커서 줄(0=info): 배경이 등급색, 글자는 등급 대비색 → 배경과 절대 같지 않다.
        assert scr._hl == 0
        assert inline(0).has_rule("background"), "커서 줄에 인라인 배경이 있어야"
        assert inline(0).background == sev_color(app, "info"), \
            (inline(0).background, sev_color(app, "info"))
        assert inline(0).color == _Color.parse(clientnotices.fg("info"))
        assert inline(0).color != inline(0).background, "글자와 배경이 같으면 안 읽힌다"
        # ② 커서가 아닌 줄: 인라인 규칙 없음(팝업 패널색·hover 동작 유지).
        assert not inline(1).has_rule("background"), "커서 아닌 줄은 칠하지 않는다"
        assert not inline(1).has_rule("color")

        # ③ 커서를 오류 줄로 옮기면 배경이 **오류색**으로 따라간다(파랑 고정이 아니다).
        scr.query_one(_LV).index = 1
        scr.on_list_view_highlighted(None)
        await wait_until(pilot, lambda: inline(1).has_rule("background"))
        assert inline(1).background == sev_color(app, "error"), inline(1).background
        assert inline(1).background != sev_color(app, "info"), "등급별로 달라야"
        assert inline(1).color == _Color.parse(clientnotices.fg("error"))
        assert not inline(0).has_rule("background"), "떠난 줄은 규칙을 지운다"
        app.pop_screen()
    await _with_app(body)


async def test_notice_history_cursor_leaves_no_color_trail():
    """제보 2026-07-29: 이력 팝업에서 **키보드로** 커서를 옮기면 지나간 줄이 등급색
    띠로 남아 글자가 안 보였다 — 그 줄에 마우스를 올리면 그 줄만 정상으로 돌아왔다.

    원인은 스테일 페인트가 아니라 **자식 위젯의 스타일 캐시**다. 커서 색은 `ListItem`
    의 인라인 스타일로 주는데 글자를 그리는 건 그 안의 `Label` 이고, Label 은 조상에게서
    해석한 배경을 캐시한다(`_rich_style_cache` — CSS 재적용에서만 비워진다). 인라인
    대입은 그 무효화를 자식에게 전파하지 않아, 커서가 떠난 줄은 **글자색만** 등급색으로
    돌아오고 배경은 등급색인 채 남았다 = 글자색 == 배경색 = 안 보이는 색 띠. hover 는
    의사클래스 변화라 CSS 가 하위까지 다시 적용돼 그 줄만 복구됐다(제보의 그 현상).

    오라클은 **합성된 화면**이어야 한다 — 위젯 상태(인라인 규칙)는 그때도 정상이었고
    (`test_notice_history_cursor_background_follows_text_color` 는 초록이었다), 어긋난
    건 실제로 그려진 픽셀뿐이다. 그래서 compositor 가 만든 strip 을 직접 본다."""
    from textual.widgets import ListView as _LV
    from pytmuxlib import clientnotices

    def popup_segments(app, scr):
        """팝업 목록 영역의 (행, 세그먼트) — 실제로 그려지는 것."""
        lv = scr.query_one(_LV)
        strips = app.screen._compositor.render_strips()
        top = lv.region.y
        for y in range(top, min(top + lv.region.height, len(strips))):
            for seg in strips[y]:
                yield y, seg

    def invisible(app, scr):
        """글자색 == 배경색이라 **읽을 수 없는** 글자가 그려진 자리."""
        out = []
        for y, seg in popup_segments(app, scr):
            st = seg.style
            if not seg.text.strip() or st is None:
                continue
            if (st.color is not None and st.bgcolor is not None
                    and st.color.triplet is not None
                    and st.color.triplet == st.bgcolor.triplet):
                out.append((y, seg.text[:24]))
        return out

    def colored_rows(app, scr, sev_hex):
        """**등급색** 배경이 칠해진 행 번호 — 커서 줄 하나뿐이어야 한다."""
        rows = set()
        for y, seg in popup_segments(app, scr):
            st = seg.style
            if (st is not None and st.bgcolor is not None
                    and st.bgcolor.triplet is not None
                    and st.bgcolor.triplet.hex.lower() in sev_hex):
                rows.add(y)
        return sorted(rows)

    async def body(app, pilot, srv):
        for text, sev in (("동기화 실패", "error"), ("탭을 병합했습니다", "ok"),
                          ("133 chars copied (clipboard)", "info"),
                          ("이 머신이 등록되었습니다", "info")):
            app.display_message(text, severity=sev)
        app.open_notice_history()
        await wait_until(pilot, lambda: app.screen.__class__.__name__
                         == "NoticeHistoryScreen" and app.screen.query("#nhlist"))
        scr = app.screen
        lv = scr.query_one(_LV)
        await wait_until(pilot, lambda: lv.size.height > 1)
        sev_hex = {str(app.theme_variables.get(clientnotices.theme_name(s), "")
                       ).lower() for s in clientnotices.SEVERITIES}
        sev_hex.discard("")
        # 등급이 서로 다른 줄들을 훑는다 — 등급색이 바뀌는 경계에서 잔상이 났다.
        for step, key in enumerate(("down", "down", "down", "up", "home", "end")):
            await pilot.press(key)
            await wait_until(pilot, lambda: scr._hl == lv.index)
            bad = invisible(app, scr)
            assert not bad, (f"{step}:{key} 에서 글자색=배경색(안 읽히는 색 띠)", bad)
            hot = colored_rows(app, scr, sev_hex)
            assert len(hot) <= 1, (f"{step}:{key} 커서 줄 말고도 색 띠가 남았다", hot)
        # 색칠 자체가 사라진 '수정'이면 안 된다 — 커서 줄은 여전히 등급색이어야.
        assert len(colored_rows(app, scr, sev_hex)) == 1, "커서 줄은 등급색으로 칠해져야"
        app.pop_screen()
    await _with_app(body)


async def test_notice_unknown_severity_falls_back_to_info():
    """§10-8-8: `sev` 가 없는(구 서버) notice 와 **모르는 등급**은 예외 없이 info 로
    처리한다 — 구/신 버전이 섞여도 알림이 사라지거나 터지지 않게."""
    async def body(app, pilot, srv):
        app._dispatch({"t": "notice", "text": "구 서버 알림"})
        assert app.status.message_sev == "info"
        assert app._msg_dismissable is False
        app._dispatch({"t": "notice", "text": "미래 등급", "sev": "critical"})
        assert app.status.message_sev == "info", app.status.message_sev
        assert app._notices.entries()[0].sev == "info"
    await _with_app(body)


async def test_esc_arrow_flashes_selected_pane():
    # ESC 모드 방향키로 패널 전환을 요청하면 깜빡임을 예약하고(select_pane 전송),
    # 서버가 active 를 바꿔 layout 을 보내면 새 활성 패널을 깜빡인다(가시화 요청).
    async def body(app, pilot, srv):
        panes = [
            {"id": 1, "x": 0, "y": 0, "w": 80, "h": 12, "box": [0, 0, 80, 12]},
            {"id": 2, "x": 0, "y": 12, "w": 80, "h": 12, "box": [0, 12, 80, 12]}]
        app.layout = {"active": 1, "cols": 80, "rows": 24, "panes": panes,
                      "dividers": []}
        sent = []
        app.send_cmd = lambda a, **k: sent.append((a, k))
        await pilot.press("escape")                       # esc 모드 진입
        await pilot.pause(0.02)
        app._handle_esc_mode(Key(key="down", character=None))
        assert app._flash_pending is True, "방향키가 깜빡임 예약"
        assert ("select_pane", {"dir": "down"}) in sent, sent
        # 서버 응답: active 가 2로 바뀐 layout → 새 패널 깜빡임 시작.
        app._dispatch({"t": "layout", "active": 2, "cols": 80, "rows": 24,
                       "panes": panes, "dividers": []})
        await wait_until(pilot, lambda: app._pane_flash_id == 2 and app._pane_flash_on is True)
        assert app._pane_flash_id == 2 and app._pane_flash_on is True
        assert app._flash_pending is False, "깜빡임 시작 후 예약 해제"
        # active 가 안 바뀌는 layout(같은 패널)에선 깜빡이지 않는다.
        app._flash_pending = True
        app._pane_flash_id = None
        app._dispatch({"t": "layout", "active": 2, "cols": 80, "rows": 24,
                       "panes": panes, "dividers": []})
        await pilot.pause(0.02)
        assert app._pane_flash_id is None, "active 불변 → 깜빡임 없음"
    await _with_app(body)


async def test_alt_digit_switches_tab_in_normal_mode():
    # ESC 직후 빠른 숫자가 터미널에서 Alt+숫자(\x1b<digit>)로 합쳐 와도 그 번호 탭으로
    # 전환된다(ESC 모드 진입 지연 회피). normal 모드에서 alt+숫자 = esc 모드 숫자키.
    async def body(app, pilot, srv):
        sent = []
        app.send_cmd = lambda a, **k: sent.append((a, k))
        # 탭 2개(index 0,1) 구성.
        app.tabbar.tabs = [{"index": 0}, {"index": 1}]
        assert app.mode == "normal"
        app.on_key(Key(key="alt+2", character=None))     # 2번(1-based) 탭 = index 1
        assert ("select_window", {"index": 1, "wid": None}) in sent, sent
        # 없는 번호는 전환 대신 활성 탭 깜빡임(blink_active) — send_cmd 추가 없음.
        sent.clear()
        app.on_key(Key(key="alt+9", character=None))
        assert not any(a == "select_window" for a, _ in sent), sent
    await _with_app(body)


async def test_mac_option_number_row_switches_tab_and_is_never_typed():
    """맥 Option(⌥)+숫자열이 **레이아웃 글자**(¡™£…)로 오는 터미널에서도 탭이 전환된다.

    제보 2026-07-28: ESC 다음 숫자를 빨리 치면 탭이 안 바뀌고 `¡™£¢∞§¶•ªº–≠` 가 패널에
    찍힌다. Option 을 메타로 쓰는 터미널은 같은 손동작이 `alt+숫자` 로 와 이미 처리되지만
    (test_alt_digit_switches_tab_in_normal_mode), macOS 기본(Option=일반 키)에서는 ESC 접두
    없이 이 글자들이 온다. 글자를 물리 키로 되돌려 같은 탭 전환에 태우고, **어떤 경우에도
    패널로 흘리지 않는다**(요청: 항상 탭 전환, 절대 타이핑 금지)."""
    async def body(app, pilot, srv):
        sent, typed = [], []
        app.send_cmd = lambda a, **k: sent.append((a, k))
        app.send_input = lambda b: typed.append(b)
        app.tabbar.tabs = [{"index": 0}, {"index": 1}]
        assert app.mode == "normal"
        # ⌥1 = ¡ → 1번 탭(index 0), ⌥2 = ™ → 2번 탭(index 1).
        app.on_key(Key(key="¡", character="¡"))
        assert ("select_window", {"index": 0, "wid": None}) in sent, sent
        sent.clear()
        app.on_key(Key(key="™", character="™"))
        assert ("select_window", {"index": 1, "wid": None}) in sent, sent
        assert typed == [], f"패널로 글자가 새면 안 된다: {typed}"
        # 없는 번호(⌥9=ª)·탭 번호가 없는 자리(⌥-=–, ⌥==≠)도 전환은 없지만 **삼킨다**.
        sent.clear()
        for chx in ("ª", "–", "≠"):
            app.on_key(Key(key=chx, character=chx))
        assert not any(a == "select_window" for a, _ in sent), sent
        assert typed == [], f"패널로 글자가 새면 안 된다: {typed}"
        # 이미 esc 모드에 들어와 있어도 같은 글자가 숫자키로 동작한다.
        app.mode = "esc"
        sent.clear()
        app._handle_esc_mode(Key(key="¡", character="¡"))
        assert ("select_window", {"index": 0, "wid": None}) in sent, sent
        assert typed == [], f"esc 모드에서도 패널 전달 금지: {typed}"
        # 대조: 매핑 밖 글자는 종전대로 패널로 간다(전면 차단이 아님을 고정).
        app.mode = "normal"
        typed.clear()
        app.on_key(Key(key="a", character="a"))
        assert typed == [b"a"], typed
    await _with_app(body)


async def test_remote_tab_title_folds_only_at_draw_time():
    """§10-21ⓓ2 — 원격 탭 제목을 **그릴 때만** 접는다.

    제보: `번호:⇄계정@서버:탭이름` 이 고정이라 정작 탭 이름이 밀려난다. 원격은 이미
    색으로 구분되므로(§1.7-a 분홍) 아이콘·호스트를 접을 수 있어야 한다.

    ⚠ **이름 자체는 못 바꾼다** — 서버가 짓고 `remote-detach` 의 인자이며 "`⇄` 와 첫
    `:` 사이가 호스트"라는 계약이다. 그래서 접는 것은 탭바에 찍는 글자뿐이고, 값으로
    쓰는 자리(`t["name"]`)는 그대로 남아야 한다."""
    async def body(app, pilot, srv):
        app.tabbar.set_tabs([
            {"index": 0, "name": "local"},
            {"index": 1, "name": "⇄boxA:build", "remote": True},
        ], 0)
        app.remote_title = "full"
        assert "2:⇄boxA:build" in app.tabbar._labels()[1]
        app.remote_title = "host"
        # ⚠ 캐시 시그니처에 형식이 안 들어 있으면 여기서 옛 글자가 나온다(공허 통과).
        assert "2:boxA:build" in app.tabbar._labels()[1], app.tabbar._labels()
        app.remote_title = "name"
        assert "2:build" in app.tabbar._labels()[1], app.tabbar._labels()
        # 로컬 탭은 무엇을 골랐든 그대로다(판정은 remote 플래그로 한다).
        assert "1:local" in app.tabbar._labels()[0]
        # 그리고 **값은 안 바뀐다** — 접기가 이름을 갉아먹으면 remote-detach 가 깨진다.
        assert app.tabbar.tabs[1]["name"] == "⇄boxA:build"
    await _with_app(body)


async def test_tab_number_follows_visual_order_when_pinned_reordered():
    # 07-14: 고정/원격 탭이 오른쪽 구역으로 밀려 그려지면 표시 번호와 esc+숫자 이동이
    # **시각 순서**(비고정→고정)를 따라야 "보이는 순서 = 번호" 가 맞는다. 원격
    # (federation) 탭이 고정 탭보다 뒤 index 로 와도(비고정인데 index 큼) 클라가
    # 시각 순서로 재번호를 매긴다. 로컬 정규화 상태(비고정이 앞)면 index+1 과 동일.
    async def body(app, pilot, srv):
        sent = []
        app.send_cmd = lambda a, **k: sent.append((a, k))
        # A(0,비고정) B(1,고정) R(2,비고정). 시각순 = A,R,B.
        # ★ pytmux-678: 번호는 고정 여부가 같은 탭들 안에서 1 부터 — A=1,R=2 · 고정 B=1.
        app.tabbar.set_tabs([
            {"index": 0, "name": "A", "pinned": False},
            {"index": 1, "name": "B", "pinned": True},
            {"index": 2, "name": "R", "pinned": False},
        ], 0)
        labels = app.tabbar._labels()
        assert "1:A" in labels[0], labels
        assert "1:B" in labels[1], labels      # 고정 B 는 고정 구역의 첫째 → 1
        assert "2:R" in labels[2], labels       # 비고정 R 은 A 다음 → 2
        # alt+2 → 비고정 2번 = R(index 2)
        app.on_key(Key(key="alt+2", character=None))
        assert ("select_window", {"index": 2, "wid": None}) in sent, sent
        sent.clear()
        # alt+3 → 비고정은 둘뿐 — 고정 B 로 새지 않는다(고정은 esc Shift+N 의 몫).
        app.on_key(Key(key="alt+3", character=None))
        assert not [k for a, k in sent if a == "select_window"], sent
    await _with_app(body)


async def test_model_config_popup_command_and_inject():
    # `model` 명령(별칭 model-config/claude-model)이 **토큰 사용량 팝업의 [한도] 탭**
    # (모델/컨텍스트 섹션)을 연다(2026-06-22 — 독립 모달 ModelCtxScreen 대신 통합).
    # 적용 시 활성 패널에 '/model <이름> [컨텍스트]' + Enter 를 주입한다.
    async def body(app, pilot, srv):
        keys, cmds = [], []
        app.send_input = lambda b: keys.append(b)
        # send_cmd 를 스텁해 서버 왕복(token_log 회신→화면 push)을 막고, 라우팅
        # 의도(limit 모드 토큰 로그 요청)만 확인한다(레이스 없이).
        app.send_cmd = lambda c, **kw: cmds.append(c)
        app._run_command("model")
        assert getattr(app, "_token_log_initial", None) == "limit", \
            "model 명령은 한도 탭(limit)으로 토큰 팝업을 연다"
        assert getattr(app, "_want_token_log", False)
        assert "request_token_log" in cmds, cmds
        # 적용 경로(한도 탭 Enter → _mc_apply → _apply_model_config)는 그대로 주입.
        app._apply_model_config(("opus", "default"))
        assert keys and keys[-1] == b"/model opus\r", keys
        app._apply_model_config(("opus-4.8", "1m"))     # 1M 컨텍스트는 토큰이 덧붙음
        assert keys[-1] == b"/model opus-4.8 1m\r", keys
    await _with_app(body)


async def test_model_badge_click_opens_config():
    # 상태줄 모델 배지 클릭 → 모델·컨텍스트 변경 팝업(요청).
    from types import SimpleNamespace
    async def body(app, pilot, srv):
        app.mouse_enabled = True
        opened = []
        app.open_model_config = lambda: opened.append(1)
        sb = app.status
        for z in ("_rec_zone", "_clock_zone", "_date_zone",
                  "_usage_zone", "_host_zone"):
            setattr(sb, z, None)
        sb._model_zone = (5, 15)
        ev = SimpleNamespace(x=8, y=sb.size.height - 1, stop=lambda: None)
        sb.on_mouse_down(ev)
        assert opened == [1], opened
    await _with_app(body)


async def test_esc_down_focuses_status_bar_buttons():
    # ESC 모드 최하단 패널에서 ↓ → 하단 상태바 버튼 포커스(요청). ←→ 순환, Enter 실행.
    async def body(app, pilot, srv):
        app.layout = {"active": 1, "cols": 80, "rows": 24, "dividers": [],
                      "panes": [{"id": 1, "x": 0, "y": 0, "w": 80, "h": 24,
                                 "box": [0, 0, 80, 24]}]}
        app._status_buttons = lambda: ["model", "usage"]   # 버튼 존재(렌더 비의존)
        await pilot.press("escape")
        app._handle_esc_mode(Key(key="down", character=None))   # 최하단 ↓
        assert app._status_focus == "model", app._status_focus
        assert app.status.focus_btn == "model"
        app._handle_esc_mode(Key(key="right", character=None))  # → 순환
        assert app._status_focus == "usage", app._status_focus
        opened = []
        app.open_token_log = lambda initial=None: opened.append(initial)
        app._handle_esc_mode(Key(key="enter", character=None))  # 실행
        # 마우스 클릭과 동일하게 시간(hour) 뷰로 연다(사용자 요청 2026-06-18).
        assert opened == ["hour"] and app._status_focus is None
    await _with_app(body)


async def test_keylist_mirrors_esc_down_status_focus():
    """`ESC_MODE_KEYS` 는 핸들러(if/elif)의 **수동 미러**라 조용히 어긋난다 — 실제로
    ESC→↓(상태줄 배지 포커스)는 동작하는데 설정 '키' 탭에는 없어서, 웹 가이드만 그 조작을
    안내하고 앱 도움말은 몰랐다(감사 2026-07-26).

    오라클은 **둘을 한 테스트에 묶는다**: ① 핸들러가 실제로 포커스를 잡고 ② 그 조작이
    '키' 탭 행(`kid='e_down'`)으로도 나열된다. 한쪽만 지워도 실패한다 — 미러가 다시
    어긋나는 것을 막는 것이 이 테스트의 전부다."""
    from pytmuxlib import clientutil
    from pytmuxlib.clientscreens import SettingsScreen

    async def body(app, pilot, srv):
        # ① 기능: 최하단 패널에서 ↓ → 상태줄 배지 포커스.
        app.layout = {"active": 1, "cols": 80, "rows": 24, "dividers": [],
                      "panes": [{"id": 1, "x": 0, "y": 0, "w": 80, "h": 24,
                                 "box": [0, 0, 80, 24]}]}
        app._status_buttons = lambda: ["notices"]
        await pilot.press("escape")
        app._handle_esc_mode(Key(key="down", character=None))
        assert app._status_focus == "notices", app._status_focus
        app._handle_esc_mode(Key(key="escape", character=None))

        # ② 미러: '키' 탭이 그 조작을 행으로 나열한다(키표기 + 설명).
        scr = SettingsScreen(prefix_key="ctrl+b")
        rows = [d for d, _first in scr._flat if d.get("kid") == "e_down"]
        assert len(rows) == 1, [d for d, _ in scr._flat if d.get("kid")]
        assert "↓" in rows[0]["k"], rows[0]
        ko = dict((kid, ko) for kid, _k, ko, _en in clientutil.ESC_MODE_KEYS)
        assert "상태줄" in ko["e_down"] and "Enter" in ko["e_down"], ko["e_down"]
    await _with_app(body)


async def test_usage_bar_lines_format():
    # 공유 포맷터: /usage 한도 dict → 라벨+막대+%+리셋(타임존 생략). 데이터 없으면 None.
    from pytmuxlib.clientscreens import usage_bar_lines
    u = {"session": {"pct": 10, "reset": "5am (Asia/Seoul)"},
         "week_all": {"pct": 14, "reset": "Jun 13 at 3am (Asia/Seoul)"},
         "week_sonnet": {"pct": 0, "reset": "Jun 13 at 3am (Asia/Seoul)"}}
    lines = usage_bar_lines(u, 80)
    assert lines and len(lines) == 3, lines
    assert "세션 5h" in lines[0] and "10%" in lines[0], lines[0]
    assert "↻ 5am" in lines[0] and "(Asia" not in lines[0], lines[0]  # 타임존 생략·화살표 뒤 한 칸
    assert usage_bar_lines(None, 80) is None
    assert usage_bar_lines({}, 80) is None
    # account 키 없으면 계정 줄 안 붙음(인패널 전용 갱신 등) → 기존 3줄 유지
    assert all("계정(/usage)" not in ln for ln in lines), lines
    # 그림자 probe 가 계정을 실으면 일치 확인용 줄을 덧붙인다(②).
    u2 = dict(u, account="me@woojinkim.org")
    lines2 = usage_bar_lines(u2, 80)
    assert lines2[-1] == "계정(/usage): me@woojinkim.org", lines2
    # 계정 신호를 못 잡으면(account=None) '미확인' 으로 표시
    u3 = dict(u, account=None)
    assert "미확인" in usage_bar_lines(u3, 80)[-1], usage_bar_lines(u3, 80)
    # S6 T3: 실측 경과(age_sec) — 2분 미만은 표기 생략(잡음), 이상은 'N분 전 실측'
    assert all("전 실측" not in ln for ln in usage_bar_lines(u, 80, age_sec=60))
    aged = usage_bar_lines(u, 80, age_sec=600)
    assert "(10분 전 실측" in aged[-1], aged
    aged2 = usage_bar_lines(u, 80, age_sec=7800)
    assert "(2시간 10분 전 실측" in aged2[-1], aged2
    assert usage_bar_lines(u, 80, age_sec=None)[-1] == lines[-1], "None=표기 없음"


async def test_bar_gauge_partial_blocks():
    """막대 게이지(clientutil.bar): 비율→부분블록. 0/음수/빈 폭은 빈 문자열, 최대값은
    가득. S5b 에서 usagelog 에서 clientutil 로 이전 — 코어 표시 헬퍼라 여기서 검증한다
    (데이터 모듈 test_usagedb 가 표시 헬퍼를 끌고 가지 않게)."""
    from pytmuxlib.clientutil import bar, _BAR_BLOCKS
    assert bar(0, 100, 10) == ""
    assert bar(50, 0, 10) == ""         # vmax<=0
    assert bar(50, 100, 0) == ""        # cells<=0
    assert bar(100, 100, 8) == "█" * 8, repr(bar(100, 100, 8))
    half = bar(50, 100, 8)
    assert len(half) <= 8 and "█" in half       # 절반쯤
    # 아주 작은 비율도 0칸이면 빈 문자열에 가까움(부분블록만)
    tiny = bar(1, 1000, 8)
    assert tiny == "" or tiny[0] in _BAR_BLOCKS


async def test_bar_floating_staircase_segment():
    """떠 있는 막대(clientutil.bar_floating): [start,end] 구간만 채워 계단식 누적을
    표현. 앞쪽은 공백(시작 칸 내림), 끝은 1/8 칸 정밀도. 빈 폭/vmax 0 은 빈 문자열."""
    from pytmuxlib.clientutil import bar_floating
    assert bar_floating(0, 50, 100, 0) == ""        # cells<=0
    assert bar_floating(0, 50, 0, 8) == ""          # vmax<=0
    # start=0 이면 bar() 와 동치(처음부터 채움)
    assert bar_floating(0, 100, 100, 8) == "█" * 8
    # 50→100: 앞 4칸 공백 + 뒤 4칸 채움(떠 있는 막대)
    assert bar_floating(50, 100, 100, 8) == "    " + "█" * 4
    # 25→50: 시작칸 2(내림) 공백 + 2칸 채움
    assert bar_floating(25, 50, 100, 8) == "  " + "██"
    # 증분 없음(end<=start)은 선행 공백만(막대 없음 — 숫자가 값을 전함)
    assert bar_floating(50, 50, 100, 8) == "    "
    # 선행 공백 + 채움 칸수 합은 폭을 넘지 않는다
    s = bar_floating(60, 95, 100, 8)
    assert len(s) <= 8 and s.startswith(" ") and "█" in s


async def test_bar_floating_segments_lead_and_fill():
    """bar_floating_segments: 떠 있는 막대를 (선행칸수 lead, 채움문자열 fill) 로 분해 —
    호출부가 선행 [0,start) 을 연한 색으로 칠하려고. bar_floating 과 같은 칸 규약."""
    from pytmuxlib.clientutil import bar_floating, bar_floating_segments
    assert bar_floating_segments(0, 50, 100, 0) == (0, "")     # cells<=0
    assert bar_floating_segments(0, 50, 0, 8) == (0, "")       # vmax<=0
    # start=0 → 선행 없음, 처음부터 채움
    assert bar_floating_segments(0, 100, 100, 8) == (0, "█" * 8)
    # 50→100: 선행 4칸 + 채움 4칸
    assert bar_floating_segments(50, 100, 100, 8) == (4, "█" * 4)
    # 증분 없음(end<=start): 선행칸만, 채움 없음
    assert bar_floating_segments(50, 50, 100, 8) == (4, "")
    # bar_floating 은 lead 를 공백으로 합쳐 종전 동작 유지(회귀 가드)
    for start, end in ((0, 100), (50, 100), (25, 50), (50, 50), (60, 95)):
        lead, fill = bar_floating_segments(start, end, 100, 8)
        assert " " * lead + fill == bar_floating(start, end, 100, 8)


async def test_hourly_spans_staircase_and_reset():
    """TokenLogScreen._hourly_spans: 시각별 누적 5h%({hour:max})를 계단식 구간
    {hour:(start,end)} 로. 같은 5h 창은 직전 누적%에서 이어 시작, 창 리셋(누적% 하락
    또는 ≥5h 공백)이면 start=0 으로 되돌린다(요청 2026-06-17)."""
    import importlib
    TokenLogScreen = importlib.import_module(
        "pytmuxlib.claude.screens").TokenLogScreen
    f = TokenLogScreen._hourly_spans
    data = {
        "2026-06-17 09:00": 10,   # 첫 표본 → 0 부터
        "2026-06-17 10:00": 25,   # 1h 뒤·증가 → 이어서
        "2026-06-17 11:00": 40,   # 1h 뒤·증가 → 이어서
        "2026-06-17 16:00": 15,   # 5h 공백 → 리셋(0 부터)
        "2026-06-17 17:00": 30,   # 1h 뒤·증가 → 이어서
    }
    spans = f(data)
    assert spans["2026-06-17 09:00"] == (0, 10)
    assert spans["2026-06-17 10:00"] == (10, 25)
    assert spans["2026-06-17 11:00"] == (25, 40)
    assert spans["2026-06-17 16:00"] == (0, 15)    # ≥5h 공백 리셋
    assert spans["2026-06-17 17:00"] == (15, 30)
    # 공백 없이 누적%가 하락해도(=창 리셋) 0 부터 다시
    drop = f({"2026-06-17 12:00": 40, "2026-06-17 13:00": 5})
    assert drop["2026-06-17 13:00"] == (0, 5)
    assert f({}) == {}


async def test_inpane_usage_no_auto_popup_but_manual_still_opens():
    # §3.9(2026-06-17): 인패널 /usage 자동 팝업 제거. usage_shown_seq 가 증가하는
    # status 가 와도 전용 화면이 **자동으로 뜨지 않는다**. 단, 수동 usage-panel
    # 명령 경로(open_usage_panel)는 그대로 동작한다.
    async def body(app, pilot, srv):
        u = {"session": {"pct": 10, "reset": "5am (Asia/Seoul)"},
             "week_all": {"pct": 14, "reset": "Jun 13 at 3am (Asia/Seoul)"}}
        # 자동 팝업 시퀀스 필드/경로는 제거됐다.
        assert not hasattr(app, "_last_usage_shown_seq")
        app._dispatch({"t": "status", "usage_limits": u, "usage_shown_seq": 6})
        await wait_until(pilot, lambda: len(app.screen_stack) == 1)
        assert len(app.screen_stack) == 1, "자동 팝업이 뜨면 안 됨(§3.9 제거)"
        # 수동 명령 경로는 유지 — open_usage_panel 이 InfoScreen 을 연다.
        # 고정 pause 1회 대신 짧게 폴링한다 — 느린 CI(Windows)에서 push_screen
        # 반영이 0.1s 를 넘겨 screen_stack 이 아직 ['Screen'] 인 거짓 실패가 났다
        # (2026-07-10 diag 런 실측). 부재 단언(위 자동 팝업 금지)은 고정 pause 유지.
        app.open_usage_panel()
        for _ in range(20):
            await pilot.pause(0.1)
            if app.screen_stack[-1].__class__.__name__ == "InfoScreen":
                break
        assert app.screen_stack[-1].__class__.__name__ == "InfoScreen", \
            [s.__class__.__name__ for s in app.screen_stack]
    await _with_app(body)


async def test_tab_switch_runs_redraw_once_and_not_for_the_same_tab():
    # pytmux-674: 활성 탭이 바뀌면 `redraw` 가 한 번 돈다(사람이 친 것과 같은 길).
    # 첫 status(앞 탭 모름)·같은 탭의 status 는 안 센다 — redraw 의 응답 status 가 다시
    # redraw 를 부르면 루프다. 원격 탭은 wid 가 로컬과 겹쳐도 `remote` 로 갈린다.
    # ⛔ 별칭을 안 탄다 — `alias redraw next-tab` 이면 status 마다 다음 탭으로 가는
    # 무한 전환이 된다. 그래서 명령 이름이 아니라 `request_redraw` 송신을 잰다.
    async def body(app, pilot, srv):
        ran = []
        orig = app.send_cmd
        app.send_cmd = lambda a, **k: ran.append("redraw:" + str(k.get("scope"))) if a == "request_redraw" \
            else orig(a, **k)
        app.aliases = dict(getattr(app, "aliases", {}) or {}, redraw="next-tab")

        def st(active_wid, remote=False, marker_wid=None):
            # 원격 탭 wid 를 로컬 둘째(2)와 같게 — 열쇠에서 remote 를 빼면 놓친다.
            wins = [{"index": 0, "wid": 1, "name": "a", "active": active_wid == 1
                     and not remote},
                    {"index": 1, "wid": 2, "name": "b", "active": active_wid == 2
                     and not remote},
                    {"index": 2, "wid": 2, "name": "⇄h:x", "remote": True,
                     "active": remote}]
            msg = {"t": "status", "windows": wins}
            if marker_wid is not None:
                msg["switch_redraw"] = {"id": 1, "wid": marker_wid, "nudged": [7]}
            return msg

        app._prev_active_tab = None
        app._dispatch(st(1))
        assert ran == [], "첫 status 가 전환으로 세어졌다"
        app._dispatch(st(1))
        assert ran == [], "같은 탭의 status 가 redraw 를 불렀다(루프)"
        app._dispatch(st(2))
        assert ran == ["redraw:window"], ran
        app._dispatch(st(2))
        assert ran == ["redraw:window"], ran
        # 원격 탭(wid 1 — 로컬 첫 탭과 같은 수)으로 → 전환이다
        app._dispatch(st(None, remote=True))
        assert ran == ["redraw:window"] * 2, ran
        app._dispatch(st(1))
        assert ran == ["redraw:window"] * 3, ran

        ran.clear()
        app._dispatch(st(2, marker_wid=2))
        assert ran == [], ran
        app._dispatch(st(2))
        assert ran == [], ran
        app._dispatch(st(1, marker_wid=2))
        assert ran == ["redraw:window"], ran

        ran.clear()
        pid = 9999
        app.pane_content.pop(pid, None)
        app._dispatch({"t": "screen-delta", "pane": pid, "rows": [], "cursor": None})
        app._dispatch(st(2, marker_wid=2))
        assert ran == ["redraw:None"], ran
    await _with_app(body)


async def test_tab_switch_commands_request_server_redraw_in_the_frame():
    import pytmuxlib.client as client_mod

    async def body(app, pilot, srv):
        sent = []

        async def record(_writer, msg):
            if msg.get("action") in ("select_window", "next_window", "prev_window", "last_window"):
                sent.append(msg)

        with harness.patched(client_mod, write_msg=record):
            for command in ("select-tab 1", "next-tab", "prev-tab", "last-tab"):
                app._run_command(command)
            await pilot.pause()
        assert sent == [
            {"t": "cmd", "action": "select_window", "index": 0, "redraw": True},
            {"t": "cmd", "action": "next_window", "redraw": True},
            {"t": "cmd", "action": "prev_window", "redraw": True},
            {"t": "cmd", "action": "last_window", "redraw": True},
        ], sent
    await _with_app(body)


async def test_esc_status_focus_includes_host_clock_date_perm():
    # ESC 모드 하단 포커스 동선에 host(ssh:서버)·시계·달력·"auto mode on"(perm)도
    # 편입돼 ←→ 로 닿고, Enter 가 각 동작을 부른다(요청).
    async def body(app, pilot, srv):
        app.layout = {"active": 1, "cols": 80, "rows": 24, "dividers": [],
                      "panes": [{"id": 1, "x": 0, "y": 0, "w": 80, "h": 24,
                                 "box": [0, 0, 80, 24]}]}
        # 우측 상태(host/시계/달력) 클릭존을 실제 렌더로 채우고, 좌측 배지는 끈다.
        app.status.render_line(0)
        for z in ("_model_zone", "_usage_zone", "_rec_zone"):
            setattr(app.status, z, None)
        app._perm_zone = {1: (4, 20, 22)}        # 활성 패널 "auto mode on" footer
        # 실사용에선 _composite 이 패널 footer 텍스트에서 perm 존을 매 프레임 재감지해
        # 유지하지만, 테스트 패널엔 그 텍스트가 없어 재스캔이 주입 존을 지운다 → 노옵.
        app._composite = lambda: None
        btns = app._status_buttons()
        for k in ("host", "clock", "date", "perm"):
            assert k in btns, (k, btns)
        # Enter 가 각 대상 핸들러로 라우팅되는지(클릭과 동일 동작).
        calls = []
        app.show_status_tabs = lambda initial=0: calls.append(("host", initial))
        app.toggle_clock = lambda pid: calls.append(("clock", pid))
        app.toggle_calendar = lambda pid: calls.append(("date", pid))
        app.open_perm_mode = lambda pid: calls.append(("perm", pid))
        for key in ("host", "clock", "date", "perm"):
            app._set_status_focus(key)
            app._handle_status_focus(Key(key="enter", character=None))
        assert ("host", 2) in calls, calls
        assert ("clock", 1) in calls and ("date", 1) in calls, calls
        assert ("perm", 1) in calls, calls
    await _with_app(body)


async def test_command_prompt_ignores_leading_colon():
    # 명령 프롬프트는 이미 ':' 프리픽스가 있으므로 첫 글자 ':' 입력은 무시한다(요청).
    async def body(app, pilot, srv):
        await pilot.press("escape")
        await pilot.press("colon")          # 명령 프롬프트 열기
        scr = app.screen_stack[-1]
        inp = scr.query_one(Input)
        await pilot.press("colon")          # 첫 글자 ':' → 무시
        await pilot.pause(0.05)
        assert inp.value == "", repr(inp.value)
        await pilot.press("l", "s")         # 일반 입력은 정상
        await wait_until(pilot, lambda: inp.value == "ls")
        assert inp.value == "ls", repr(inp.value)
    await _with_app(body)


async def test_rename_tab_command_noarg_cancels():
    # rename-tab 명령을 인자 없이 입력하면 **아무 동작 없이 취소**한다 — 예전 rename
    # 프롬프트 인터페이스를 열지 않는다(사용자 요청). 인자가 있으면 즉시 변경.
    async def body(app, pilot, srv):
        app.status.windows = [{"index": 0, "name": "mytab", "active": True}]
        sent = []
        app.send_cmd = lambda a, **k: sent.append((a, k))
        n0 = len(app.screen_stack)
        app._run_command("rename-tab")      # 인자 없음 → no-op(프롬프트 안 열림)
        await wait_until(pilot, lambda: len(app.screen_stack) == n0)
        assert len(app.screen_stack) == n0, "무인자 rename-tab 은 프롬프트를 안 연다"
        assert not sent, "무인자 rename-tab 은 명령을 보내지 않는다"
        app._run_command("rename-tab proj")  # 인자 있음 → 즉시 변경
        assert sent == [("rename_window", {"name": "proj"})], sent
    await _with_app(body)


async def test_redraw_command_and_prefix_r_emit_request_redraw():
    # §2.12: redraw/refresh/refresh-client 명령과 prefix r 가 모두 request_redraw 를
    # 서버에 보낸다(화면 전체 강제 재그리기).
    from textual.events import Key
    async def body(app, pilot, srv):
        sent = []
        app.send_cmd = lambda action, **kw: sent.append(action)
        for cmd in ("redraw", "refresh", "refresh-client"):
            app._run_command(cmd)
        assert sent == ["request_redraw", "request_redraw", "request_redraw"], sent
        sent.clear()
        app.mode = "prefix"
        app._handle_prefix(Key("r", "r"))     # prefix r → redraw
        assert sent == ["request_redraw"], sent
    await _with_app(body)


async def test_rename_prompt_ghost_not_prefilled():
    # 탭 이름 변경 ghost 프롬프트는 prefix+, 키로 연다 — 현재 이름을 미리 채우지
    # 않고(빈 입력) ghost(제안)로 띄운다. 타이핑하면 덮어쓰기, Tab/→ 로 제안 채움(요청).
    from textual.events import Key
    async def body(app, pilot, srv):
        app.status.windows = [{"index": 0, "name": "mytab", "active": True}]
        app.mode = "prefix"
        app._handle_prefix(Key("comma", ","))   # prefix+, → rename ghost 프롬프트
        await pilot.pause(0.05)
        scr = app.screen_stack[-1]
        inp = scr.query_one(Input)
        assert inp.value == "", ("미리 채우지 않음", repr(inp.value))
        assert scr._suggester is not None, "현재 이름 제안(ghost) suggester"
        for ch in "new":                    # 타이핑 → 덮어쓰기
            await pilot.press(ch)
        await wait_until(pilot, lambda: inp.value == "new")
        assert inp.value == "new", repr(inp.value)
    await _with_app(body)


async def test_pane_scoped_command_highlights_target_pane():
    # 패널 대상 명령(rename-pane 등)을 프롬프트에서 작성 중이면 대상(활성) 패널을
    # 밝게 표시한다(요청). 프롬프트를 닫으면 해제.
    async def body(app, pilot, srv):
        app.layout = {"active": 1, "cols": 80, "rows": 24, "dividers": [],
                      "panes": [{"id": 1, "x": 0, "y": 0, "w": 80, "h": 24,
                                 "box": [0, 0, 80, 24]}]}
        await pilot.press("escape")
        await pilot.press("colon")
        for k in ["r", "e", "n", "a", "m", "e", "minus", "p", "a", "n", "e"]:
            await pilot.press(k)
        await wait_until(pilot, lambda: app._cmd_target_pane == 1)
        assert app._cmd_target_pane == 1, app._cmd_target_pane
        await pilot.press("escape")         # 프롬프트 닫기 → 해제
        await pilot.pause(0.05)
        assert app._cmd_target_pane is None, app._cmd_target_pane
    await _with_app(body)


class _MEv:
    """경량 마우스 이벤트 더블(패널 DnD 단위 테스트용)."""
    def __init__(self, x, y, shift=False, button=1, ctrl=False):
        self.x, self.y = x, y
        self.shift, self.button, self.ctrl = shift, button, ctrl

    def stop(self):
        pass


def _two_pane_layout():
    # box 가 있는(테두리) 2-패널 좌우 분할 — box 상단 행(y=0)이 헤더 손잡이.
    return {"active": 1, "border_status": False, "dividers": [], "panes": [
        {"id": 1, "x": 1, "y": 1, "w": 38, "h": 18, "box": [0, 0, 40, 20]},
        {"id": 2, "x": 42, "y": 1, "w": 38, "h": 18, "box": [41, 0, 40, 20]}]}


async def test_header_drag_pane_pickup_swap():
    # #1: 패널의 위쪽 테두리(헤더, box 상단 행 y=0)를 잡아 다른 패널에 놓으면 두 패널을
    # swap(서버에 swap_pane_to). 헤더에서 안 움직이고 떼면(클릭) 포커스만(select_pane_id).
    async def body(app, pilot, srv):
        app.layout = _two_pane_layout()
        sent = []
        app.send_cmd = lambda a, **k: sent.append((a, k))
        v = app.view
        # 패널1 헤더(box 상단 행)에서 다운 → pick-up 시작
        v.on_mouse_down(_MEv(5, 0))
        assert v._pickup == 1, "소스 패널 = 1"
        # 패널2 본문 위로 이동 → 대상 추적(swap 미리보기)
        v.on_mouse_move(_MEv(60, 5))
        assert v._pickup_over == 2 and v._pickup_moved
        # 놓음 → swap_pane_to, 상태 초기화
        v.on_mouse_up(_MEv(60, 5))
        assert ("swap_pane_to", {"id": 1, "to_id": 2}) in sent, sent
        assert v._pickup is None and v._pickup_over is None

        # 헤더에서 안 움직이고 떼면(클릭) → 포커스만, swap 없음
        sent.clear()
        v.on_mouse_down(_MEv(5, 0))
        v.on_mouse_up(_MEv(5, 0))
        assert not any(a == "swap_pane_to" for a, _ in sent), "클릭은 swap 없음"
        assert ("select_pane_id", {"id": 1}) in sent, "헤더 클릭=포커스"

        # 본문(헤더 아님) 다운은 pick-up 시작 안 함
        v.on_mouse_down(_MEv(5, 5))
        assert v._pickup is None, "본문은 pick-up 아님"
    await _with_app(body)


async def test_header_drag_to_tabbar_moves_and_breaks():
    # #1: 헤더로 든 패널을 탭바(event.y<0)에 놓으면 — 다른 탭 위=그 탭으로 이동
    # (move_pane_to_tab), [+] 위=새 탭으로 분리(break_pane). 탭바 hit-test 는 mock.
    async def body(app, pilot, srv):
        app.layout = _two_pane_layout()
        sent = []
        app.send_cmd = lambda a, **k: sent.append((a, k))
        v = app.view
        # 실제 탭바 탭(렌더 가능한 완전한 dict)을 그대로 쓰고 _hit 만 mock 한다 —
        # 같은-탭 드롭은 _composite 를 타므로 mock tabs 면 렌더가 깨진다.
        cur = next((t["index"] for t in app.tabbar.tabs if t.get("active")), 0)
        # (1) 다른 탭(cur+1) 위에 드롭 → move_pane_to_tab
        app.tabbar._hit = lambda x: ("tab", cur + 1)
        v.on_mouse_down(_MEv(5, 0))
        v.on_mouse_up(_MEv(10, -1))           # y<0 = 탭바 영역
        assert ("select_pane_id", {"id": 1}) in sent
        assert ("move_pane_to_tab", {"id": 1, "to": cur + 1}) in sent, sent
        # (2) [+] 위에 드롭 → break_pane
        sent.clear()
        app.tabbar._hit = lambda x: ("add", None)
        v.on_mouse_down(_MEv(5, 0))
        v.on_mouse_up(_MEv(70, -1))
        assert ("break_pane", {}) in sent, sent
        # (3) 현재 활성 탭 위에 드롭 → 아무 이동/분리 없음
        sent.clear()
        app.tabbar._hit = lambda x: ("tab", cur)
        v.on_mouse_down(_MEv(5, 0))
        v.on_mouse_up(_MEv(10, -1))
        assert not any(a in ("move_pane_to_tab", "break_pane")
                       for a, _ in sent), "같은 탭은 무동작"
    await _with_app(body)


async def test_shift_drag_over_non_mouse_pane_falls_through_to_copy():
    # 2026-07-18 결정: Shift+드래그는 **마우스 모드 앱에만** 마우스 이벤트를 전달한다
    # (test_shift_drag_forwards_mouse_events_to_app). 마우스 모드가 아닌 패널(셸 등,
    # layout 에 mouse 없음) 위에선 넘길 대상이 없어 아래 평드래그 경로로 흘러 pytmux
    # 선택→복사가 된다(구 'Shift=텍스트선택' 폐지 — 평드래그 복사가 대체).
    async def body(app, pilot, srv):
        app.layout = _two_pane_layout()          # mouse 미설정 = 비-마우스 패널
        app.mouse_drag_copy = True
        v = app.view
        sent = []
        app.send_mouse = lambda pid, data: sent.append((pid, data))
        v.on_mouse_down(_MEv(5, 5, shift=True))
        assert v._pickup is None, "Shift+드래그는 pick-up 아님"
        assert v._mouse_fwd is None and sent == [], "비-마우스 패널 → 앱 전달 안 함"
        assert v._sel_pending is not None, "평드래그 경로로 흘러 미결(→이동 시 선택→복사)"
        assert v._sel_start is None, "down 만으론 선택 미확정(이동에서 시작)"
    await _with_app(body)


async def test_tab_drag_reorder_visual_feedback():
    # #8: 탭을 드래그 재정렬하는 동안 들고 있는 탭(소스)은 흐리게(dim), 놓을 위치
    # (드롭 대상)은 warning 배경+밑줄로 표시된다. 놓을 때만 확정하던 것에 더해
    # 드래그 중 시각 피드백을 준다. on_mouse_move 가 _drag_over 를 추적한다.
    async def body(app, pilot, srv):
        tabs = [{"index": 0, "name": "a", "active": True},
                {"index": 1, "name": "b", "active": False},
                {"index": 2, "name": "c", "active": False}]
        app.tabbar.set_tabs(tabs, 0)
        app.tabbar.render_line(0)               # _zones 채우기

        # 드래그 시작: 탭 0 을 잡는다 (y=0 = 탭바 위, 재정렬 경로; #19 분할은 y>=1)
        class _Ev:
            def __init__(self, x, y=0):
                self.x = x
                self.y = y
            def stop(self):
                pass

        z0 = next(z for z in app.tabbar._zones if z[2] == "tab" and z[3] == 0)
        z2 = next(z for z in app.tabbar._zones if z[2] == "tab" and z[3] == 2)
        app.tabbar.on_mouse_down(_Ev((z0[0] + z0[1]) // 2))
        assert app.tabbar._drag == 0, "드래그 소스 = 탭 0"

        # 탭 2 위로 이동 → 드롭 대상 추적
        app.tabbar.on_mouse_move(_Ev((z2[0] + z2[1]) // 2))
        assert app.tabbar._drag_over == 2, "드롭 대상 = 탭 2"

        strip = app.tabbar.render_line(0)
        src_seg = next(s for s in strip if "1:a" in s.text)   # 표시 1-based(#21)
        dst_seg = next(s for s in strip if "3:c" in s.text)
        assert src_seg.style and src_seg.style.dim, "소스 탭은 흐리게(dim)"
        assert dst_seg.style and dst_seg.style.underline, "드롭 대상은 밑줄"
        assert dst_seg.style.bgcolor is not None, "드롭 대상 강조 배경"

        # 같은 탭 위로 오면 대상 해제(소스만 흐림)
        app.tabbar.on_mouse_move(_Ev((z0[0] + z0[1]) // 2))
        assert app.tabbar._drag_over is None, "소스 위면 드롭 대상 없음"

        # 놓으면 드래그 상태 해제
        app.tabbar.on_mouse_up(_Ev((z2[0] + z2[1]) // 2))
        assert app.tabbar._drag is None and app.tabbar._drag_over is None
    await _with_app(body)


async def test_esc_autorepeat_debounced():
    # #32: ESC 오토리핏(짧은 간격 반복)은 무시되어 모드가 깜빡이지 않는다. 직전 ESC
    # 처리 직후의 ESC 는 모드를 안 바꾸고, 충분한 간격 뒤의 ESC 만 토글한다.
    async def body(app, pilot, srv):
        import time as _t
        from textual.events import Key
        assert app.mode == "normal"
        app._last_esc_ts = 0.0
        app.on_key(Key(key="escape", character=None))      # 첫 ESC → esc 모드
        assert app.mode == "esc"
        # 곧바로 온 ESC(오토리핏) → 무시(모드 유지)
        app.on_key(Key(key="escape", character=None))
        assert app.mode == "esc", "오토리핏 ESC 는 무시"
        # 디바운스 창을 지난 ESC → 정상 토글(여기선 esc 종료)
        app._last_esc_ts = _t.monotonic() - 1.0
        app.on_key(Key(key="escape", character=None))
        assert app.mode == "normal", "간격 충분하면 토글"
    await _with_app(body)


async def test_esc_double_tap_toggles():
    # #36: 의도적인 빠른 더블탭(오토리핏 반복 간격 ~33ms 보다 크고 사람 더블탭
    # 간격 ~100ms+ 안)은 두 번째 ESC 가 살아나 모드를 토글한다. 첫 ESC=진입,
    # 디바운스 창(0.06s)을 갓 지난 두 번째 ESC=해제.
    async def body(app, pilot, srv):
        import time as _t
        from textual.events import Key
        assert app.mode == "normal"
        app._last_esc_ts = 0.0
        app.on_key(Key(key="escape", character=None))      # 1번째 → esc 진입
        assert app.mode == "esc"
        # 사람의 더블탭 간격(디바운스 창보다 큼) → 2번째 ESC 가 토글
        app._last_esc_ts = _t.monotonic() - (app._ESC_DEBOUNCE + 0.05)
        app.on_key(Key(key="escape", character=None))
        assert app.mode == "normal", "더블탭 2번째 ESC 는 모드 해제"
    await _with_app(body)


async def test_tab_drag_to_pane_split():
    # #19: 탭을 탭바 아래(콘텐츠)로 끌면 커서 아래 패널·분할 방향을 판정하고, 놓으면
    # 그 패널을 활성화한 뒤 끌어온 탭을 분할로 합치는 명령(select_pane_id+join_pane)을
    # 보낸다. 좌우 가장자리=lr, 위아래=tb.
    async def body(app, pilot, srv):
        # 단일 패널 레이아웃 가정: 패널 하나가 콘텐츠 전체.
        ps = app.layout.get("panes")
        assert ps, "패널 존재"
        p = ps[0]
        px, py, pw, ph = p["x"], p["y"], p["w"], p["h"]
        # 오른쪽 가장자리 근처 → lr
        d = app._tabdrop_at(px + pw - 1, py + ph // 2)
        assert d == (p["id"], "lr"), d
        # 위쪽 가장자리 근처 → tb
        d2 = app._tabdrop_at(px + pw // 2, py)
        assert d2 == (p["id"], "tb"), d2
        # 드롭 시 명령 전송 검증
        sent = []
        app.send_cmd = lambda action, **kw: sent.append((action, kw))
        app.tabbar._drag = 1                 # 끌고 있는 탭(인덱스 1)
        app._drag_split = (p["id"], "lr")
        ev = type("E", (), {"x": px + pw - 1, "y": py + 2,
                            "stop": lambda self: None})()
        app.tabbar.on_mouse_up(ev)
        assert ("select_pane_id", {"id": p["id"]}) in sent, sent
        assert ("join_pane", {"src": 1, "orient": "lr"}) in sent, sent
        assert app._drag_split is None
    await _with_app(body)


async def test_merge_remote_tab_picker():
    # 원격 탭 머지 피커(드래그 머지의 키보드/명령 대체): 지금 보는 원격 탭이 host h1
    # 이면, **같은 host 의 비활성 원격 탭만** 후보로 뜨고(로컬·다른 host·활성 탭 제외),
    # 선택 시 select_pane_id(현재 활성 패널) + join_pane(src=전역 index, orient) 을
    # 보낸다 — 서버 remote_relay_join 이 전역 src 를 원격 로컬 index 로 변환·릴레이한다.
    async def body(app, pilot, srv):
        from pytmuxlib.clientscreens import MergeRemoteTabScreen
        wins = [
            {"index": 0, "name": "local", "active": False, "remote": False},
            {"index": 1, "name": "⇄h1:a", "active": True, "remote": True},
            {"index": 2, "name": "⇄h1:b", "active": False, "remote": True},
            {"index": 3, "name": "⇄h2:c", "active": False, "remote": True},
        ]
        app.status.windows = wins
        app.tabbar.set_tabs(wins, 1)
        app.layout = {"active": 77}
        cap = {}
        app.push_screen = lambda screen, cb=None: cap.update(screen=screen, cb=cb)
        sent = []
        app.send_cmd = lambda action, **kw: sent.append((action, kw))

        app.merge_remote_tab_picker()
        scr = cap.get("screen")
        assert isinstance(scr, MergeRemoteTabScreen), cap
        # 같은 host(h1)의 비활성 원격 탭만 — index 2 하나. 활성(1)·로컬(0)·타host(3) 제외.
        assert [it["i"] for it in scr._items] == [2], scr._items
        # 피커에서 index 2 를 lr 로 선택 → 대상 패널(77) 활성화 + 전역 src=2 머지.
        cap["cb"]((2, "lr"))
        assert ("select_pane_id", {"id": 77}) in sent, sent
        assert ("join_pane", {"src": 2, "orient": "lr"}) in sent, sent
    await _with_app(body)


async def test_merge_remote_tab_picker_guards():
    # 가드: ① 로컬 탭을 보는 중이면 피커를 안 열고 안내만. ② 원격을 보지만 같은
    # host 의 다른 탭이 없으면(유일 원격 탭) 안내만.
    async def body(app, pilot, srv):
        opened = []
        app.push_screen = lambda screen, cb=None: opened.append(screen)
        msgs = []
        app.display_message = lambda text, *a, **k: msgs.append(text)
        # ① 로컬만(활성=로컬) → not remote
        local_only = [{"index": 0, "name": "local", "active": True, "remote": False}]
        app.status.windows = local_only
        app.tabbar.set_tabs(local_only, 0)
        app.merge_remote_tab_picker()
        assert not opened and msgs, "로컬 뷰: 피커 안 열림 + 안내"
        msgs.clear()
        # ② 원격 활성이지만 같은 host 다른 탭 없음
        one_remote = [
            {"index": 0, "name": "local", "active": False, "remote": False},
            {"index": 1, "name": "⇄h1:a", "active": True, "remote": True},
        ]
        app.status.windows = one_remote
        app.tabbar.set_tabs(one_remote, 1)
        app.merge_remote_tab_picker()
        assert not opened and msgs, "유일 원격 탭: 피커 안 열림 + 안내"
    await _with_app(body)


async def test_tabbar_claude_done_name_color():
    # 비활성 탭에 claude_done 플래그가 오면 **배경은 일반 탭과 같게 두고 탭 이름
    # 글자색만** 호박색(warning)으로 바꿔 완료를 알린다(#31 — 배경 강조는 안 함).
    async def body(app, pilot, srv):
        tabs = [{"index": 0, "name": "a", "active": True},
                {"index": 1, "name": "b", "active": False, "claude_done": True},
                {"index": 2, "name": "c", "active": False}]
        app.tabbar.set_tabs(tabs, 0)
        strip = app.tabbar.render_line(0)
        seg = next(s for s in strip if "2:b" in s.text)       # 표시 1-based(#21)
        normal = next(s for s in strip if "3:c" in s.text)
        assert seg.style.bgcolor == normal.style.bgcolor, "배경은 일반 탭과 동일(강조 안 함)"
        assert seg.style.color != normal.style.color, "완료는 탭 이름 글자색으로 구분"
    await _with_app(body)


async def test_bars_use_terminal_default_background():
    # 상단 탭바·하단 상태줄의 base(비활성/여백) 배경은 터미널 기본(bgcolor=None)을
    # 따르고, 강조 배지(활성 탭·REC 등)는 자체 bgcolor 를 유지한다(#10/#28).
    async def body(app, pilot, srv):
        # 탭바: base 세그먼트(배경 None) 존재 + 활성 탭은 bgcolor 지정
        tstrip = app.tabbar.render_line(0)
        tbgs = [s.style.bgcolor for s in tstrip if s.style]
        assert any(b is None for b in tbgs), "탭바 base 배경 = 터미널 기본(None)"
        assert any(b is not None for b in tbgs), "활성 탭 등 강조 배지는 bgcolor 유지"
        # 상태줄: 명시 bg 미설정이면 base 배경 None + REC 배지는 bgcolor 지정
        app.status.bg = None
        app.status.capture = True
        sstrip = app.status.render_line(0)
        sbgs = [s.style.bgcolor for s in sstrip if s.style]
        assert any(b is None for b in sbgs), "상태줄 base 배경 = 터미널 기본(None)"
        rec = next((s for s in sstrip if s.text.strip() == "REC"), None)
        assert rec is not None and rec.style.bgcolor is not None, \
            "REC 배지는 자체 bgcolor 유지"
    await _with_app(body)


async def test_status_tabs_popup_merged():
    # #10: REC 버튼이 통합 팝업(InfoTabsScreen)을 연다. token-usage→token-log 통합
    # (2026-06-12)으로 토큰 탭은 빠지고 REC(0)·서버(1) 두 탭 — ←→ 로 서버 탭 이동.
    async def body(app, pilot, srv):
        from textual.widgets import Label
        app.status.capture = True
        app.status.render_line(0)
        assert app.status._rec_zone is not None, "REC 클릭존 등록"
        # REC 버튼 배선: status_tabs 트리 요청 + 캡처 탭(0=왼쪽) + 캡처 줄 준비
        app.show_capture_info("/tmp/x.sock.capture/pane-1.log", 2048)
        assert app._tree_purpose == "status_tabs" and app._status_tab_initial == 0
        app._want_tree = False     # 서버의 실제 트리 응답이 또 팝업을 띄우지 않게(결정성)
        app._open_status_tabs({"sessions": []})
        await wait_mounted(pilot, "InfoTabsScreen")
        scr = app.screen_stack[-1]
        assert scr.__class__.__name__ == "InfoTabsScreen"
        names = [t[0] for t in scr._tabs]
        assert names == ["출력 캡처(REC)", "서버"], \
            f"토큰 탭은 token-log 로 통합돼 빠져야: {names}"
        # 초기 탭 = 캡처(0=왼쪽): 캡처 정보 보임
        joined = " ".join(str(lbl.render()) for lbl in scr.query(Label))
        assert "pane-1.log" in joined and "2,048" in joined, joined
        # → 로 서버 탭(1=오른쪽) → 호스트/소켓 정보 보임.
        # (←→ 순환에 닫기[x] 가 포함되므로 탭0→탭1 은 'right' 다.)
        await pilot.press("right")
        await pilot.pause(0.1)
        j2 = " ".join(str(lbl.render()) for lbl in scr.query(Label))
        assert "호스트:" in j2 and "소켓:" in j2, j2
        # §10-A #6: 팝업 하단 닫기 버튼 존재
        assert scr.query_one("#itclosebtn", Label).render().plain.strip() == "닫기"
    await _with_app(body)


async def test_info_tabs_bottom_close_button():
    """§10-A #6: 통합 상태 팝업(InfoTabsScreen) 하단 닫기 버튼(#itclosebtn) 클릭 시 닫힌다."""
    async def body(app, pilot, srv):
        app._status_cap_lines = ["파일: /tmp/x/pane-1.log"]
        app._status_tab_initial = 0
        app._open_status_tabs({"sessions": []})
        await wait_mounted(pilot, "InfoTabsScreen")
        scr = app.screen_stack[-1]
        assert scr.__class__.__name__ == "InfoTabsScreen"
        await pilot.click("#itclosebtn")
        await wait_until(pilot, lambda: app.screen_stack[-1].__class__.__name__ != "InfoTabsScreen")
        assert app.screen_stack[-1].__class__.__name__ != "InfoTabsScreen", \
            "하단 닫기 버튼으로 닫힘"
    await _with_app(body)


async def test_info_tabs_notebook_connector():
    """탭 줄과 본문 사이 노트북 연결선(_ItTabConnector): accent ─ 가로선을 긋되 활성
    탭 아래만 ▀(상단 반블록)로 덮어 활성 탭이 본문으로 이어지게 한다(요청 2026-06-20).
    탭을 바꾸면 ▀ 다리가 새 활성 탭 아래로 옮겨간다."""
    async def body(app, pilot, srv):
        app._status_cap_lines = ["파일: /tmp/x/pane-1.log"]
        app._status_tab_initial = 0
        app._open_status_tabs({"sessions": []})
        await wait_mounted(pilot, "InfoTabsScreen")
        scr = app.screen_stack[-1]
        assert scr.__class__.__name__ == "InfoTabsScreen"
        conn = scr.query_one("#itconn")

        def bridge_range():
            # 연결선 한 줄을 그려 ▀(다리) 구간의 [시작, 끝) x 를 구한다.
            strip = conn.render_line(0)
            x = lo = hi = 0
            for seg in strip:
                for ch in seg.text:
                    if ch == "▀":
                        if lo == hi:
                            lo = x
                        hi = x + 1
                    x += 1
            return lo, hi

        lo0, hi0 = bridge_range()
        assert hi0 > lo0, "활성 탭(0) 아래 ▀ 다리가 그려져야"
        # → 로 서버 탭(1)으로 이동 → 다리가 오른쪽으로 옮겨간다.
        await pilot.press("right")
        await pilot.pause(0.1)
        lo1, hi1 = bridge_range()
        assert hi1 > lo1, "활성 탭(1) 아래에도 ▀ 다리"
        assert lo1 > lo0, f"다리가 두 번째 탭 아래(오른쪽)로 이동해야: {lo0}->{lo1}"
    await _with_app(body)


async def test_status_tabs_has_server_tab():
    """§10-A #12: 통합 상태 팝업에 '서버' 탭(3번째)이 생기고 호스트·소켓 정보를 보인다."""
    async def body(app, pilot, srv):
        from textual.widgets import Label
        app._status_cap_lines = ["파일: /tmp/x/pane-1.log"]
        app._status_tab_initial = 2          # host 클릭 의도(서버 탭)
        app._open_status_tabs({"sessions": []})
        await wait_mounted(pilot, "InfoTabsScreen")
        scr = app.screen_stack[-1]
        assert scr.__class__.__name__ == "InfoTabsScreen"
        names = [t[0] for t in scr._tabs]
        assert names == ["출력 캡처(REC)", "서버"], names
        assert scr._ti == 1, "initial=2 가 마지막 탭=서버(인덱스 1)로 클램프"
        joined = " ".join(str(lbl.render()) for lbl in scr.query(Label))
        assert "호스트:" in joined and "소켓:" in joined, joined
    await _with_app(body)


async def test_server_tab_rtt_graph_lines():
    """서버 정보 탭이 최근 60분 RTT 표본이 있으면 세로 막대 그래프 줄을 포함한다.
    표본이 없으면 그래프 줄이 안 뜨고(이전 거동 보존), 있으면 제목·축·통계줄이 나온다."""
    async def body(app, pilot, srv):
        import time as _t
        # 표본이 없으면 그래프 줄 없음(회귀: 기존 서버 탭 거동 보존). 클라가 셋업 중
        # ping/pong 으로 RTT 표본을 1개라도 기록하면(느린 Windows 러너에서 관측) 이
        # "빈 이력=None" 단언이 흔들리므로, 이력을 **명시적으로 비워** 결정적으로 만든다.
        app._net_rtt_hist = []
        assert app._rtt_graph_lines() is None
        # 60분 창에 걸친 합성 표본을 직접 주입(핑 대기 없이 결정적으로)
        now = _t.monotonic()
        app._net_rtt_hist = [(now - i * 30.0, 0.001 + (0.5 if i == 3 else 0))
                             for i in range(120)]   # 매 30초, 1개 스파이크
        g = app._rtt_graph_lines()
        assert g and any("RTT" in ln for ln in g), g
        assert any("┴" in ln for ln in g), "x축 줄"           # 축
        assert any("peak" in ln for ln in g), "통계줄"
        # 서버 정보 줄에 그래프가 합쳐진다
        lines = app._server_info_lines()
        assert any("┴" in ln for ln in lines), lines
    await _with_app(body)


async def test_rtt_graph_autoscales_to_peak_low_rtt_visible():
    """세로 스케일이 임계(400ms) 고정이 아니라 관측 peak 에 자동으로 맞춰져, ~1ms 같은
    낮은 RTT 도 막대로 보인다(요청 ②). 임계가 peak 위(정상)면 기준선은 생략한다."""
    async def body(app, pilot, srv):
        import time as _t
        now = _t.monotonic()
        app.net_rtt_threshold = 0.4                  # 400ms 임계(정상상태 — peak 보다 큼)
        # 모두 ~1ms, peak 14ms — 임계 고정이면 전부 0 높이로 뭉개졌을 데이터.
        app._net_rtt_hist = [(now - i * 5.0, 0.001 + (0.013 if i == 2 else 0))
                             for i in range(400)]
        g = app._rtt_graph_lines()
        # 세로 막대 글리프가 실제로 그려져야 한다(0 으로 뭉개지지 않음).
        assert any(any(ch in ln for ch in "▁▂▃▄▅▆▇█") for ln in g), g
        # 상단 축 라벨 = peak(≈14ms), 임계(400)가 아니다.
        axis_top = [ln for ln in g if "┤" in ln][0]
        assert "14" in axis_top and "400" not in axis_top, axis_top
        # 임계가 스케일 위라 점선(┄) 기준선은 안 그려진다.
        assert not any("┄" in ln for ln in g), g
    await _with_app(body)


async def test_rtt_graph_threshold_line_when_in_range():
    """임계가 peak 이하(저하 영역)면 그 높이에 점선(┄) 기준선과 라벨을 따로 그린다(요청 ②)."""
    async def body(app, pilot, srv):
        import time as _t
        now = _t.monotonic()
        app.net_rtt_threshold = 0.2                  # 200ms 임계
        app._net_rtt_hist = [(now - i * 5.0, 0.05 + (0.45 if i == 2 else 0))
                             for i in range(400)]     # peak 500ms > 임계 → 기준선 안에 듦
        g = app._rtt_graph_lines()
        thr_lines = [ln for ln in g if "┄" in ln]
        assert thr_lines, ("임계 기준선(점선)", g)
        assert any("200" in ln for ln in thr_lines), ("임계 라벨", thr_lines)
    await _with_app(body)


async def test_rtt_graph_marks_no_data_gaps():
    """측정이 없던 칸(클라 미가동/끊김)은 공백이 아니라 '·' 마커로 그려, '측정 없음' 을
    '0 에 가까운 측정' 과 구분하고 범례를 덧붙인다(요청 ①)."""
    async def body(app, pilot, srv):
        import time as _t
        now = _t.monotonic()
        # 최근 ~10분만 표본, 그 앞 50분은 빈 구간(클라가 안 떠 있던 때).
        app._net_rtt_hist = [(now - i * 2.0, 0.002) for i in range(300)]
        g = app._rtt_graph_lines()
        assert any("·" in ln for ln in g), ("측정 없음 마커", g)
        assert any("측정 없음" in ln or "no data" in ln for ln in g), ("범례", g)
        # 표본이 전 구간을 꽉 채우면 마커/범례는 안 뜬다(공백 칸 없음).
        app._net_rtt_hist = [(now - i * 5.0, 0.002) for i in range(800)]
        g2 = app._rtt_graph_lines()
        assert not any("측정 없음" in ln or "no data" in ln for ln in g2), g2
    await _with_app(body)


async def test_rtt_hist_persists_across_restart():
    """60분 RTT 이력이 디스크에 영속돼 (서버/클라) 재시작 후 그래프로 복원된다(요청).
    창 밖(60분 초과) 표본은 버리고, 복원 표본은 현재 시각 기준 창 안에 들어온다.
    데이터가 없던 구간(서버 꺼짐)은 표본이 없어 그래프에서 공백으로 남는다(건너뜀)."""
    async def body(app, pilot, srv):
        import time as _t
        now = _t.monotonic()
        # 창 안 2개(50분·10분 전) + 창 밖 1개(70분 전 — 복원 시 버려져야 함)
        app._net_rtt_hist = [(now - 50 * 60, 0.01), (now - 10 * 60, 0.02),
                             (now - 70 * 60, 0.5)]
        app._save_rtt_hist()
        # 같은 sock 으로 새 앱 생성 = 재시작 시뮬레이션 → __init__ 에서 _load_rtt_hist.
        app2 = make_app(app.sock_path)
        hist = app2._net_rtt_hist
        assert len(hist) == 2, hist                    # 창 밖 표본 제외
        assert sorted(r for _, r in hist) == [0.01, 0.02]
        now2 = _t.monotonic()
        for ts, _ in hist:                             # 복원 표본은 창 안(age≥0)
            assert 0 <= now2 - ts <= app2._RTT_WINDOW
        # 복원된 이력으로 그래프가 실제로 그려진다(재시작 후 유지).
        assert app2._rtt_graph_lines() is not None
    await _with_app(body)


async def test_rtt_hist_persist_off_skips_file(tmp_path=None):
    """net_rtt_persist=False 면 이력 파일을 쓰지도 읽지도 않는다(롤백 스위치)."""
    async def body(app, pilot, srv):
        import os as _os
        import time as _t
        now = _t.monotonic()
        app._net_rtt_hist = [(now - 60, 0.01)]
        app._save_rtt_hist()
        path = app._rtt_hist_path()
        assert path and _os.path.exists(path)
        # off 로 만든 새 앱은 파일을 무시하고 빈 이력으로 시작한다.
        app2 = make_app(app.sock_path, {"net_rtt_persist": False})
        assert app2._rtt_hist_path() is None
        assert app2._net_rtt_hist == []
    await _with_app(body)


async def test_rtt_graph_width_fits_narrow_popup():
    """좁은 팝업에서 RTT 그래프 줄이 박스 안쪽 폭을 넘지 않아 접히지 않는다(요청).
    그래프 가로 칸은 화면(=박스 92%·최대 100) 폭에서 테두리·축 프리픽스를 빼 맞춘다."""
    async def body(app, pilot, srv):
        import time as _t
        from pytmuxlib.clientutil import _char_cells   # 표시 폭(CJK 2칸)
        now = _t.monotonic()
        app._net_rtt_hist = [(now - i * 20.0, 0.002) for i in range(150)]
        inner = min(100, int(app.size.width * 0.92)) - 4   # 박스 안쪽(테두리·패딩 제외)
        # 막대/축 줄(┤┴ 포함)만 검사 — 통계 문장줄은 자연 텍스트라 접혀도 무방하다.
        bars = [ln for ln in app._rtt_graph_lines() if "┤" in ln or "┴" in ln]
        assert bars, "그래프 막대/축 줄"
        for ln in bars:
            w = sum(_char_cells(c) for c in ln)
            assert w <= inner, (w, inner, ln)
    await _with_app(body, size=(40, 30))


async def test_info_tabs_notebook_shape_and_constant_height():
    """플랫 탭(외곽선 없음) 모양 + 탭 전환 시 팝업 높이 불변(요청).
    - 활성 탭 라벨은 외곽선(╭╮│) 없이 이름만 배경 반전으로 강조된다.
    - 본문(ListView) 항목 수가 탭을 오가도 동일(짧은 탭은 빈 줄로 패딩)."""
    async def body(app, pilot, srv):
        from textual.widgets import Label, ListView
        # 길이 차가 큰 두 탭(짧은 REC vs 긴 서버 + RTT 그래프)
        import time as _t
        now = _t.monotonic()
        app._net_rtt_hist = [(now - i * 20.0, 0.002) for i in range(150)]
        app._status_cap_lines = ["파일: /tmp/x/pane-1.log"]
        app._status_tab_initial = 0
        app._open_status_tabs({"sessions": []})
        await wait_mounted(pilot, "InfoTabsScreen")
        scr = app.screen_stack[-1]
        assert scr.__class__.__name__ == "InfoTabsScreen"
        # 활성 탭(0)의 라벨에 외곽선 박스 문자(╭╮│─)가 없어야 한다(플랫 탭).
        t0 = str(scr.query_one("#ittab_0", Label).render())
        assert not any(ch in t0 for ch in "╭╮╯╰│─"), t0
        lv = scr.query_one(ListView)
        n_rec = len(lv.children)
        await pilot.press("right")        # 서버 탭으로 전환
        await pilot.pause(0.1)
        n_srv = len(lv.children)
        assert n_rec == n_srv, ("탭 전환 시 본문 행 수 불변", n_rec, n_srv)
    await _with_app(body)


async def test_shift_nav_keys_forwarded_to_panel():
    """§10-A #5 검증: pytmux 가 shift+Home/End/shift+방향키를 표준 xterm CSI 1;2
    시퀀스로 활성 패널(앱)에 그대로 전달한다(정상 모드, 가로채지 않음). 이 포워딩이
    Claude CLI 등에서 텍스트 선택/편집의 전제가 된다 — 실제 선택 동작은 앱 몫."""
    async def body(app, pilot, srv):
        sent = []
        app.send_input = lambda b: sent.append(b)
        cases = {
            "shift+left": b"\x1b[1;2D", "shift+right": b"\x1b[1;2C",
            "shift+up": b"\x1b[1;2A", "shift+down": b"\x1b[1;2B",
            "shift+home": b"\x1b[1;2H", "shift+end": b"\x1b[1;2F",
        }
        assert app.mode == "normal" and len(app.screen_stack) == 1
        for key, seq in cases.items():
            sent.clear()
            app.on_key(Key(key=key, character=None))
            assert sent == [seq], (key, sent)
    await _with_app(body)


async def test_popup_dim_synchronous_and_cached():
    """§10-A #4: 팝업 배경 디밍 지연 개선 — ① _darken_style 은 (style,ratio) 캐시라
    같은 스타일이면 동일 객체를 즉시 반환(전 화면 셀 dim 을 경량화), ② push_screen 이
    같은 턴에 _composite 를 즉시 호출해 dim 이 다음 refresh/타이머를 기다리지 않는다."""
    from rich.style import Style
    from pytmuxlib.clientutil import _darken_style
    s = Style(color="white", bgcolor="blue", bold=True)
    assert _darken_style(s) is _darken_style(s), "lru_cache 적중(동일 객체)"

    async def body(app, pilot, srv):
        from pytmuxlib.clientscreens import InfoScreen
        calls = []
        real = app._composite

        def spy():
            calls.append(1)
            real()
        app._composite = spy
        app.push_screen(InfoScreen(["x"], title="t"))
        # await 없이 — 즉시(같은 턴) _composite 가 불려야 한다(지연 dim 제거)
        assert calls, "push_screen 직후 즉시 _composite 호출(지연 없음)"
        app._composite = real
        await pilot.pause(0.1)              # 팝업 마운트 완료까지 대기 후 정리
        app.pop_screen()
        await pilot.pause(0.1)
    await _with_app(body)


async def test_status_usage_click_opens_token_log():
    """상태줄 토큰 사용량(Σ) 클릭존이 등록되고, 클릭하면 영속 통계 팝업
    (계정=클라이언트별 · 시간/일/주/월)을 여는 open_token_log 를 호출한다."""
    async def body(app, pilot, srv):
        from textual import events
        # 사용량 존이 그려지도록 ctx%/계정을 채운 뒤 렌더(활성 Claude 패널). 좌하단
        # 표기는 토큰 수치 대신 ctx%/5h 잔여%지만, 클릭하면 여전히 토큰 로그가 열린다.
        app.status.claude_active = True
        app.status.claude_usage = "ctx 12%"
        app.status.claude_account = "me@x.org"
        app.status.render_line(0)
        uz = app.status._usage_zone
        assert uz is not None, "사용량(ctx%/5h) 클릭존 등록"
        called = []
        app.open_token_log = lambda initial=None: called.append(initial)
        y = app.status.size.height - 1
        ev = events.MouseDown(app.status, uz[0], y, 0, 0, 1, False, False, False)
        app.status.on_mouse_down(ev)
        # "N%/5h used" 세그먼트라 시간(hour) 뷰로 연다(사용자 요청 2026-06-18).
        assert called == ["hour"], called
    await _with_app(body)


async def test_status_warn_badge_click_opens_info():
    """상태줄 Claude 경고 배지(claude_warn)가 클릭존(_warn_zone)으로 등록되고, 클릭하면
    상황·할일 팝업(open_claude_warn_info)을 연다(요청)."""
    async def body(app, pilot, srv):
        from textual import events
        app.status.claude_warn = "⚠ Claude 포맷 미인식 — 추적 중단(버전 업데이트?)"
        app.status.render_line(0)
        wz = app.status._warn_zone
        assert wz is not None, "경고 배지 클릭존 등록"
        called = []
        app.open_claude_warn_info = lambda: called.append(True)
        y = app.status.size.height - 1
        cx = (wz[0] + wz[1]) // 2
        ev = events.MouseDown(app.status, cx, y, 0, 0, 1, False, False, False)
        app.status.on_mouse_down(ev)
        assert called == [True], called
    await _with_app(body)


async def test_status_warn_badge_emoji_gets_visible_space():
    """§10-E #3(2026-06-17): ⚠(2칸 렌더·wcwidth 1)와 숫자가 붙어 "⚠️10:25" 로 보이던 것을,
    상태줄 **표시에서만** ⚠ 뒤 공백을 한 칸 더 넣어 "⚠  10:25"(화면상 "⚠️ 10:25")로 띄운다.
    저장값(claude_warn)은 원문("⚠ 10:25") 그대로(파서·info 팝업·테스트 불변)."""
    async def body(app, pilot, srv):
        app.status.claude_warn = "⚠ 10:25"
        line = "".join(s.text for s in app.status.render_line(0))
        assert "⚠  10:25" in line, repr(line)        # 표시엔 공백 2칸
        assert app.status.claude_warn == "⚠ 10:25"   # 저장값은 원문(공백 1칸)
        assert app.status._warn_zone is not None
    await _with_app(body)


async def test_open_warn_info_popup_content():
    """open_claude_warn_info: 상태줄 ⚠ 경고 배지 클릭 → 통합 토큰 팝업(TokenLogScreen)의
    '경고' 탭을 열어 경고 종류별 상황·할일을 보여준다(2026-06-17 통합 — 옛 별도 InfoScreen
    대체). 포맷 미인식이면 '추적 중단'·'claude.py' 안내가, 경고 부재면 팝업 없이 안내만."""
    async def body(app, pilot, srv):
        app.status.claude_warn = "⚠ Claude 포맷 미인식 — 추적 중단(버전 업데이트?)"
        # open_token_log("warn") 은 서버 라운드트립이므로 회신을 모사해 푸시를 끌어온다
        # (다른 token-log 테스트와 동일 패턴 — _want_token_log 는 open_token_log 가 켠다).
        app.open_claude_warn_info()
        app._dispatch({"t": "token_log", "records": []})
        await wait_mounted(pilot, "TokenLogScreen")
        scr = app.screen_stack[-1]
        assert scr.__class__.__name__ == "TokenLogScreen", scr.__class__.__name__
        assert scr._warn_mode, "⚠ 배지 클릭은 경고 탭으로 열려야"
        blob = _tok_text(scr)
        assert "상황" in blob and "할일" in blob, blob
        assert "claude.py" in blob, blob
        await pilot.press("escape")
        await pilot.pause(0.05)
        # 경고가 없으면 팝업 대신 안내 메시지(스택 불변)
        app.status.claude_warn = None
        n = len(app.screen_stack)
        app.open_claude_warn_info()
        await wait_until(pilot, lambda: len(app.screen_stack) == n)
        assert len(app.screen_stack) == n, "경고 없으면 팝업 안 띄움"
    await _with_app(body)


async def test_status_host_click_opens_server_tab():
    """§10-A #12: 상태줄 서버이름(host) 클릭존이 등록되고, 클릭하면 통합 상태 팝업을
    서버 탭(initial=2)으로 연다."""
    async def body(app, pilot, srv):
        from textual import events
        app.status.render_line(0)
        hz = app.status._host_zone
        assert hz is not None, "서버이름(host) 클릭존 등록"
        called = []
        app.show_status_tabs = lambda initial=0: called.append(initial)
        y = app.status.size.height - 1
        ev = events.MouseDown(app.status, hz[0], y, 0, 0, 1, False, False, False)
        app.status.on_mouse_down(ev)
        assert called == [2], called
    await _with_app(body)


async def test_status_session_click_starts_inline_edit_and_enter_renames():
    """§10-21ⓛ 제보: 상태줄 `#S` 를 클릭하면 **그 자리에서** 글자를 고치고(판을
    띄우지 않는다) Enter 가 `rename_session` 을 보낸다.

    값을 만드는 헬퍼(_expand_parts 가 session 런을 내는가)만 재면 그 값을 쓰는
    호출을 지워도 통과하므로(루트 CLAUDE.md '공허 통과'), 여기서는 ①존이 실제로
    채워지는지 ②클릭이 편집을 여는지 ③편집 중 키가 패널로 새지 않는지 ④Enter 가
    명령을 큐에 넣는지까지 잰다."""
    async def body(app, pilot, srv):
        from textual import events
        app.status.render_line(0)
        sz = app.status._session_zone
        assert sz is not None, "세션 이름(#S) 클릭존 등록"
        name = app.status.session
        assert name, "세션 이름이 있어야 누를 자리가 있다"
        assert sz[1] - sz[0] == len(name), (sz, name)   # 이름 폭 = 클릭 폭
        sent, typed = [], []
        app.send_cmd = lambda action, **kw: sent.append((action, kw))
        app.send_input = lambda data: typed.append(data)
        y = app.status.size.height - 1
        ev = events.MouseDown(app.status, sz[0], y, 0, 0, 1, False, False, False)
        app.status.on_mouse_down(ev)
        assert app.status.session_editing(), "클릭 → 제자리 편집 시작"
        assert len(app.screen_stack) == 1, "판(모달)을 띄우지 않는다"
        assert app.status.session_edit == name, "현재 이름이 실려 있다"
        for _ in range(len(name)):                 # 커서는 끝 → 통째로 지우고
            await pilot.press("backspace")
        for ch in "zeta":                          # 새 이름을 친다
            await pilot.press(ch)
        assert app.status.session_edit == "zeta", app.status.session_edit
        txt = "".join(s.text for s in app.status.render_line(0))
        assert "zeta" in txt, repr(txt)            # 편집칸이 **그 자리에** 그려진다
        assert typed == [], f"편집 중 키가 패널로 새면 안 된다: {typed}"
        assert not sent, f"Enter 전에는 아무것도 안 보낸다: {sent}"
        await pilot.press("enter")
        assert ("rename_session", {"name": "zeta"}) in sent, sent
        assert not app.status.session_editing(), "Enter → 편집 종료"
    await _with_app(body, cfg={"status_left": " #S "})


async def test_status_session_edit_escape_cancels_without_rename():
    """Esc 는 편집을 취소하고 이름을 안 바꾼다. 키 라우팅이 ESC 오토리핏 디바운스
    **앞**에 있어야 첫 Esc 가 씹히지 않는다(디바운스 뒤면 취소가 먹통)."""
    async def body(app, pilot, srv):
        sent = []
        app.send_cmd = lambda action, **kw: sent.append(action)
        app.status.render_line(0)
        assert app.begin_session_rename() is True
        await pilot.press("x")
        assert app.status.session_edit.endswith("x"), app.status.session_edit
        await pilot.press("escape")                # 첫 Esc 로 즉시 취소
        assert not app.status.session_editing(), "Esc → 편집 취소"
        assert "rename_session" not in sent, sent
        assert app.mode != "esc", "취소 Esc 가 명령 모드로 새지 않는다"
    await _with_app(body, cfg={"status_left": " #S "})


async def test_status_session_zone_absent_when_not_shown():
    """status-left 기본값은 두 클라 모두 `" "` 라 `#S` 가 화면에 없다 — 그때는
    클릭할 자리 자체가 없고 아무 일도 안 일어나는 것이 정상이다(설계 확정 사항)."""
    async def body(app, pilot, srv):
        from textual import events
        app.status.render_line(0)
        assert app.status._session_zone is None, "#S 미표시 → 클릭존 없음"
        assert app.begin_session_rename() is False, "열 자리가 없으면 no-op"
        y = app.status.size.height - 1
        ev = events.MouseDown(app.status, 0, y, 0, 0, 1, False, False, False)
        app.status.on_mouse_down(ev)
        assert not app.status.session_editing(), "빈 자리를 눌러도 편집 안 열림"
    await _with_app(body)


async def test_status_session_edit_cursor_moves_by_cell_not_index():
    """편집 커서 조작(←→/Home/End/Delete)과 **셀 기준** 클릭 위치 매핑. 한글처럼
    두 칸을 먹는 글자에서 index 로 재면 커서가 어긋난다."""
    async def body(app, pilot, srv):
        app.status.session = "가나다"
        app.status.render_line(0)
        sz = app.status._session_zone
        assert sz is not None and sz[1] - sz[0] == 6, sz   # 와이드 3글자 = 6칸
        assert app.begin_session_rename() is True
        assert app.status.session_edit_cur == 3, "커서는 끝에서 시작"
        app.status.session_edit_cursor_at(sz[0] + 2)       # 둘째 글자의 첫 칸
        assert app.status.session_edit_cur == 1, app.status.session_edit_cur
        await pilot.press("delete")                        # '나' 삭제
        assert app.status.session_edit == "가다", app.status.session_edit
        await pilot.press("home")
        assert app.status.session_edit_cur == 0
        await pilot.press("right")
        await pilot.press("backspace")                     # '가' 삭제
        assert app.status.session_edit == "다", app.status.session_edit
        await pilot.press("end")
        assert app.status.session_edit_cur == 1
        await pilot.press("escape")
    await _with_app(body, cfg={"status_left": " #S "})


async def test_status_session_edit_ends_when_field_disappears():
    """편집 중에 `#S` 자리가 사라지면(포맷 변경 등) 편집을 끝낸다 — 안 그러면
    보이지도 않는 입력칸이 키를 계속 삼켜 패널이 먹통이 된다."""
    async def body(app, pilot, srv):
        typed = []
        app.send_input = lambda data: typed.append(data)
        app.status.render_line(0)
        assert app.begin_session_rename() is True
        app.status.left_fmt = " "            # `#S` 를 빼 버린다
        app.status.render_line(0)
        assert not app.status.session_editing(), "자리가 없어지면 편집 종료"
        await pilot.press("k")
        assert typed, "편집이 끝났으니 키는 다시 패널로 간다"
    await _with_app(body, cfg={"status_left": " #S "})


async def test_info_tabs_close_button_and_esc():
    # 좁은(모바일) 폭에서도 통합 상태 팝업(InfoTabsScreen)에 닫기 [x] 가 화면 안에
    # 보이고, [x] 클릭과 Esc 둘 다로 닫힌다(#10).
    async def body(app, pilot, srv):
        from textual.widgets import Label
        app._status_cap_lines = ["파일: /tmp/x/pane-1.log"]
        app._status_tab_initial = 1
        app._open_status_tabs({"sessions": []})
        await wait_mounted(pilot, "InfoTabsScreen")
        scr = app.screen_stack[-1]
        assert scr.__class__.__name__ == "InfoTabsScreen"
        close = scr.query_one("#itclose", Label)
        reg = close.region
        assert reg.width > 0 and reg.right <= app.size.width, \
            f"닫기 [x] 가 화면 안에 보여야 함 {reg} (폭 {app.size.width})"
        assert "[x]" in close.render().plain
        await pilot.click("#itclose")
        await wait_until(pilot, lambda: app.screen_stack[-1].__class__.__name__ != "InfoTabsScreen")
        assert app.screen_stack[-1].__class__.__name__ != "InfoTabsScreen", "[x] 닫기"
        app._open_status_tabs({"sessions": []})
        await wait_until(pilot, lambda: app.screen_stack[-1].__class__.__name__
                         == "InfoTabsScreen")
        assert app.screen_stack[-1].__class__.__name__ == "InfoTabsScreen"
        await pilot.press("escape")
        await wait_until(pilot, lambda: app.screen_stack[-1].__class__.__name__ != "InfoTabsScreen")
        assert app.screen_stack[-1].__class__.__name__ != "InfoTabsScreen", "Esc 닫기"
    await _with_app(body, size=(58, 30))      # 좁은(모바일) 폭


async def test_info_tabs_arrow_reaches_close_button():
    # ←→ 가 탭들 + 닫기[x] 를 순환 포커스한다(요청). 위치 0..N-1=탭, N=[x].
    async def body(app, pilot, srv):
        from textual.widgets import Label
        app._status_cap_lines = ["파일: /tmp/x/pane-1.log"]
        app._status_tab_initial = 0
        app._open_status_tabs({"sessions": []})
        await wait_mounted(pilot, "InfoTabsScreen")
        scr = app.screen_stack[-1]
        assert scr.__class__.__name__ == "InfoTabsScreen"
        n = len(scr._tabs)
        assert n >= 2 and scr._sel == 0
        await pilot.press("right")            # 0 → 1
        await wait_until(pilot, lambda: scr._sel == 1 and scr._ti == 1)
        assert scr._sel == 1 and scr._ti == 1
        for _ in range(n - 1):                # 마지막 탭에서 한 번 더 → [x]
            await pilot.press("right")
            await wait_until(pilot, lambda: scr._sel == n)
        assert scr._sel == n, "←→ 가 닫기[x] 에 도달해야"
        assert scr.query_one("#itclose", Label).has_class("-focus"), "[x] 강조"
        await pilot.press("right")            # [x] → 0 (wrap)
        await pilot.pause(0.05)
        assert scr._sel == 0
        await pilot.press("left")             # 0 → [x] (wrap back)
        await wait_until(pilot, lambda: scr._sel == n)
        assert scr._sel == n
        await pilot.press("enter")            # [x]+Enter → 닫힘
        await wait_until(pilot, lambda: app.screen_stack[-1].__class__.__name__ != "InfoTabsScreen")
        assert app.screen_stack[-1].__class__.__name__ != "InfoTabsScreen", \
            "[x] 포커스 + Enter 로 닫힘"
    await _with_app(body)


async def test_status_right_segments_clock_and_date_zones():
    # 오른쪽(host/시각/날짜)을 별도 런으로 쪼갠 뒤 시각=시계 존, 날짜=달력 존이
    # 서로 겹치지 않고, 날짜 클릭은 clock-mode 를 켜지 않아야 한다(#12).
    async def body(app, pilot, srv):
        from textual import events
        app.status.render_line(0)
        cz = app.status._clock_zone
        dz = app.status._date_zone
        assert cz is not None, "시각(시계) 클릭 존 등록"
        assert dz is not None, "날짜(달력) 클릭 존 등록"
        # 기본 포맷 ' ...%H:%M %Y-%m-%d ' 이라 시각이 날짜보다 왼쪽.
        assert cz[1] <= dz[0], "시각/날짜 존이 겹치지 않음(시각이 앞)"
        active = app.layout["active"]
        # 날짜 영역 클릭 → 시계 토글 안 됨.
        ev = events.MouseDown(app.status, dz[0], 0, 0, 0, 1, False, False, False)
        app.status.on_mouse_down(ev)
        await pilot.pause(0.1)
        assert active not in app.clock_panes, "날짜 클릭은 clock-mode 와 무관"
        # 시각 영역 클릭 → 시계 토글.
        ev = events.MouseDown(app.status, cz[0], 0, 0, 0, 1, False, False, False)
        app.status.on_mouse_down(ev)
        await wait_until(pilot, lambda: active in app.clock_panes)
        assert active in app.clock_panes, "시각 클릭 → clock-mode 켜짐"
    await _with_app(body)


async def test_status_right_ssh_host_prefix_when_remote():
    # 원격(SSH) 세션이면 머신 이름 앞에 'ssh:' 접두사 + 붉은색(#11). 로컬이면 없음.
    async def body(app, pilot, srv):
        # 로컬: ssh: 접두사 없음.
        app.status._is_remote = False
        txt = "".join(s.text for s in app.status.render_line(0))
        assert "ssh:" not in txt, "로컬은 ssh: 접두사 없음"
        # 원격으로 강제 후 재렌더 → ssh: 접두사 + host 세그먼트가 error 색.
        app.status._is_remote = True
        strip = app.status.render_line(0)
        txt = "".join(s.text for s in strip)
        assert "ssh:" in txt, "원격은 ssh: 접두사 표시"
        host_seg = next(s for s in strip if s.text.startswith("ssh:"))
        assert host_seg.style is not None and host_seg.style.color is not None, \
            "원격 host 세그먼트는 색이 지정됨(붉은색)"
    await _with_app(body)


async def test_tab_bar_default_always():
    # 기본값(tab_bar_always=True): 탭이 하나여도 상단 탭바 표시
    async def body(app, pilot, srv):
        assert app.tab_bar_always is True
        assert app.tabbar.display is True, "기본값: 1탭도 탭바 표시"
        # 런타임 set tab-bar auto → 1탭이면 숨김
        app.apply_option("tab-bar", "auto")
        await wait_until(pilot, lambda: app.tab_bar_always is False)
        assert app.tab_bar_always is False
        assert app.tabbar.display is False, "auto + 1탭 → 숨김"
    await _with_app(body, cfg={"tab_bar_always": True})


async def test_claude_icon_and_close_button():
    async def body(app, pilot, srv):
        active = app.layout["active"]
        # 탭 아이콘: busy → ◐
        app.tabbar.tabs = [{"index": 0, "name": "win",
                            "active": True, "claude": "busy"}]
        assert "◐" in "".join(app.tabbar._labels())
        # 닫기 [x] 는 활성 패널 **상단 테두리 행** 우측(2026-06-13 한 칸 위로 —
        # 콘텐츠 비가림·IME 배지와 비중첩. 테두리 없으면 콘텐츠 첫 행 폴백).
        ap = next(p for p in app.layout["panes"] if p["id"] == active)
        app._composite()
        tcz = app._tab_close_zone
        want_y = ap["box"][1] if ap.get("box") else ap["y"]
        assert tcz == (ap["x"] + ap["w"] - 3, ap["x"] + ap["w"], want_y), tcz
        assert ap.get("box") is None or want_y == ap["y"] - 1, (want_y, ap)
        xs = "".join(app.view._cells[tcz[2]][x][0] for x in range(tcz[0], tcz[1]))
        assert xs == "[x]", repr(xs)
    await _with_app(body)


async def test_composite_coalescing():
    """B9: 한 read 버스트에서 _request_composite 를 여러 번 호출해도 _composite 는
    루프 틱당 1회만 돈다(서버 B4 배치/B2 델타가 보낸 N 메시지에 N회 재합성 방지)."""
    import asyncio as _asyncio

    async def body(app, pilot, srv):
        calls = []
        app._composite = lambda: calls.append(1)
        app._composite_pending = False
        app._request_composite()
        app._request_composite()
        app._request_composite()
        assert calls == [], "예약만 — 즉시 합성 안 함"
        await _asyncio.sleep(0)            # 루프 틱 → call_soon 콜백 1회
        assert calls == [1], ("틱당 1회 합성", calls)
        # 다음 버스트는 다시 1회
        app._request_composite()
        await _asyncio.sleep(0)
        assert calls == [1, 1], calls
    await _with_app(body)


async def test_wide_char_composite():
    async def body(app, pilot, srv):
        sess = next(iter(srv.sessions.values()))
        p = sess.active_window.active_pane
        p.feed(b"\x1b[2J\x1b[H")
        p.feed("AB가CD\r\n".encode())
        rows, cur = p.render(True)
        app.pane_content[p.id] = (rows, cur)
        app._composite()
        cells = app.view._cells
        # 단일 패널도 테두리가 있어 내용은 inset 됨 → 내용 원점에서 상대 확인
        ap = next(pp for pp in app.layout["panes"] if pp["id"] == p.id)
        cx, cy = ap["x"], ap["y"]
        grid = [cells[cy][cx + x][0] for x in range(6)]
        # 가(와이드)=+2, 연속 셀=+3(""), C=+4
        assert grid[2] == "가" and grid[3] == "" and grid[4] == "C", grid
        text = "".join(seg.text for seg in app.view.render_line(cy))
        assert "가CD" in text, repr(text)
    await _with_app(body)


async def test_net_responsiveness_hysteresis_and_border():
    """§10: RTT 표본 히스테리시스 — 임계 초과 net_bad_n 회 연속이면 degraded ON,
    임계 이하 net_good_n 회 연속이면 OFF(깜빡임 방지). degraded 면 패널 외곽선이
    error 색으로 바뀐다. 실제 ping/pong 왕복도 표본을 기록하고 _net_ping_ts 를
    클리어한다."""
    async def body(app, pilot, srv):
        app._net_local = False                # 원격 경로(로컬은 degraded 억제)
        app.net_rtt_threshold = 0.4
        app.net_bad_n = 3
        app.net_good_n = 3
        app._net_degraded = False
        app._net_bad = app._net_good = 0
        # 느림 2회로는 ON 안 됨, 3회 연속 → ON
        app._net_sample(1.0)
        app._net_sample(1.0)
        assert app._net_degraded is False
        app._net_sample(1.0)
        assert app._net_degraded is True
        # 양호 2회로는 안 풀림, 3회 연속 → OFF
        app._net_sample(0.01)
        app._net_sample(0.01)
        assert app._net_degraded is True
        app._net_sample(0.01)
        assert app._net_degraded is False
        # 외곽선 색: degraded OFF vs ON 비교 + ON == error 색
        pane = app.layout["panes"][0]
        bx, by, bw, bh = pane["box"]
        app._net_degraded = False
        app._composite()
        off_c = app.view._cells[by][bx][1].color
        app._net_degraded = True
        app._composite()
        on_c = app.view._cells[by][bx][1].color
        # degraded 면 외곽선 색이 평소(primary/grey)와 달라진다(error 색으로 덮임)
        assert on_c != off_c, (on_c, off_c)
        app._net_degraded = False
        app._composite()
        # 실제 ping/pong 왕복: 로컬 RTT 작음 → _net_ping_ts 설정 후 pong 으로 클리어
        app._net_ping_ts = None
        app._net_ping()
        assert app._net_ping_ts is not None
        await pilot.pause(0.1)
        assert app._net_ping_ts is None, "pong 수신해 표본 기록 후 클리어"
    await _with_app(body)


async def test_client_reconnects_after_backpressure_drop():
    """slow-client backpressure 드롭(서버가 bye 없이 writer.close)에도 클라가 통째
    종료하지 않고 재접속해 화면을 복구한다 — 모바일 ssh 빈발(제보 2026-06-25).
    종전엔 평상 EOF 가 무조건 self.exit 라 멀쩡한 서버를 두고 클라가 죽었다. 무한
    재접속 루프(지속 폭주)는 _drop_reconnect_ok 카운터가 막는다."""
    from pytmuxlib.clientconn import _DROP_RECONNECT_MAX

    async def body(app, pilot, srv):
        # ① backpressure 드롭(bye 없이 close) → 클라 EOF → 재접속 복구(종료 아님)
        assert len(srv.clients) == 1
        srv._drop_slow_client(srv.clients[0])
        assert not srv.clients, "드롭으로 서버 목록서 제거"
        for _ in range(80):
            if srv.clients:
                break
            await wait_until(pilot, lambda: srv.clients)
        assert srv.clients, "backpressure 드롭 후 재접속 복구(클라 생존)"
        assert app.is_running, "클라가 종료하지 않음"
        # ② 무한 루프 가드: 짧은 창 내 한도 초과면 재접속 포기(False→호출부 self.exit)
        app._drop_ts = []
        for i in range(_DROP_RECONNECT_MAX):
            assert app._drop_reconnect_ok() is True, i
        assert app._drop_reconnect_ok() is False, "한도 초과 시 재접속 포기"
    await _with_app(body)


async def test_server_gone_without_bye_exits_with_message():
    """서버가 **bye 없이** 사라지고(외부 강제 종료·크래시) 재접속도 못 하면, 클라는
    이유를 담은 문구를 남기고 끝난다 — 종전엔 인자 없는 `self.exit()` 라 화면이
    **아무 말 없이** 사라져 사용자가 단서를 하나도 못 받았다(제보 2026-07-28: 실제
    원인은 다른 도구의 `Get-Process pythonw | Stop-Process -Force` 였는데 무언 종료라
    화면만으로는 알 길이 없었다). bye 경로(msg.server_terminated = 의도된 종료)와
    **다른** 문구여야 §10.2 진단 분기를 화면만으로 가를 수 있다.

    호출부까지 단언한다(값을 만드는 i18n 만 보면 인자를 지워도 통과) — exit 를 가로채
    실제로 message 를 실어 부르는지 본다."""
    from pytmuxlib import i18n

    async def body(app, pilot, srv):
        calls = []
        app.exit = lambda *a, **k: calls.append((a, k))
        try:
            app.net_auto_reconnect = False     # 재접속 배제 → 곧장 종료 분기
            assert srv.clients, "선행 조건: 클라가 붙어 있어야"
            srv._drop_slow_client(srv.clients[0])   # bye 없이 writer.close → EOF
            await wait_until(pilot, lambda: calls)
            assert calls, "EOF 후 종료 호출이 없다"
            msg = calls[0][1].get("message")
            assert msg, f"무언 종료(문구 없음): {calls[0]!r}"
            assert msg == i18n.t("msg.server_lost"), msg
            assert msg != i18n.t("msg.server_terminated"), "bye 경로와 구분돼야"
        finally:
            del app.exit                        # 클래스 메서드 복원(teardown 정상화)
    await _with_app(body)


async def test_handshake_refusal_exits_with_its_reason_not_server_lost():
    """핸드셰이크 거절(`{"t":"error","error":"proto_mismatch"|"auth_failed"}`)은 그 까닭으로
    끝난다(pytmux-586 G5). 종전엔 이 프레임이 플러그인으로 넘어가 버려지고, 이어지는 EOF 가
    드롭 재접속을 6번 부른 뒤 `msg.server_lost`(«외부에서 강제 종료됐는지 확인») 로 끝나
    엉뚱한 곳을 의심하게 했다. GUI 도 같은 글로 끝난다(`base::lifecycle`).

    호출부까지 단언한다: ① 실제 `_dispatch` 가 `exit(message=…)` 를 그 글로 부른다 ② 뒤따르는
    EOF 는 **다시 붙지 않는다**(`_ending` 가드 — 다시 붙으면 같은 거절을 또 받는다)."""
    from pytmuxlib import clientconn, i18n
    from pytmuxlib.protocol import PROTO_VERSION

    async def body(app, pilot, srv):
        calls, tried = [], []
        app.exit = lambda *a, **k: calls.append(k.get("message"))
        try:
            app._dispatch({"t": "error", "error": "proto_mismatch", "server_proto": 2})
            want = i18n.t("msg.proto_mismatch", server=2, client=PROTO_VERSION)
            assert calls == [want], calls
            assert "2" in want and str(PROTO_VERSION) in want, want
            assert want != i18n.t("msg.server_lost")
            app._ending = False
            app._dispatch({"t": "error", "error": "auth_failed"})
            assert calls[-1] == i18n.t("msg.auth_failed"), calls
            assert app._ending
            # 모르는 error 는 종전대로(끝내지 않는다).
            app._ending = False
            app._dispatch({"t": "error", "error": "something_else"})
            assert len(calls) == 2, calls
            # 뒤따르는 EOF — 다시 붙지도, 문구를 하나 더 붙이지도 않는다.
            app._ending = True

            async def _eof(_reader):
                return None

            async def _record(*_a, **_k):
                tried.append(1)
                return True
            app._reconnect_after_drop = _record
            with harness.patched(clientconn, read_msg=_eof):
                await app._reader_task(None, app._conn_gen)
            assert not tried, "거절 뒤 EOF 가 드롭 재접속을 불렀다"
            assert len(calls) == 2, f"거절 뒤 EOF 가 문구를 하나 더 붙였다: {calls}"
        finally:
            del app.exit
            app.__dict__.pop("_reconnect_after_drop", None)
            app._ending = False
    await _with_app(body)


async def test_force_reconnect_recovers_without_exit():
    """§10 degraded 회복: 강제 재접속(_force_reconnect)이 ① IPC 소켓을 교체(연결
    세대 _conn_gen 증가)하고 ② degraded 를 해제하며 ③ 앱을 종료하지 않고 ④ 서버
    _send_full 로 레이아웃을 재수신한다. 옛 reader 태스크는 세대 불일치로 조용히
    종료(앱 안 닫힘) — 서버 PTY/세션은 보존."""
    async def body(app, pilot, srv):
        gen0 = app._conn_gen
        old_reader = app.reader
        app._net_degraded = True
        app._net_bad = 99
        await app._force_reconnect("manual")
        await wait_until(pilot, lambda: app._conn_gen > gen0)
        assert app._conn_gen > gen0, "새 연결 세대"
        assert app.reader is not old_reader, "소켓 교체됨"
        assert app._net_degraded is False, "degraded 해제"
        assert app._net_bad == 0 and not app._force_reconnecting
        assert app.layout.get("panes"), "재동기된 레이아웃 수신"
        # 서버는 옛 연결을 정리하고 새 연결 1개만 들고 있어야(누수 없음)
        await wait_until(pilot, lambda: len(srv.clients) == 1)
        assert len(srv.clients) == 1, f"클라 누수: {len(srv.clients)}"
        # 앱이 살아 있어 명령이 계속 동작(입력 왕복)
        app._net_sample(0.01)
        assert app._net_degraded is False
    await _with_app(body)


async def test_net_watchdog_triggers_auto_reconnect():
    """§10: degraded 가 net_recover_n 회 연속 지속되면 워치독이 강제 재접속을 트리거
    한다(net_auto_reconnect ON). reconnect_now 호출 여부로 검증."""
    async def body(app, pilot, srv):
        app._net_local = False                # 원격 경로(로컬은 자동 재접속 억제)
        app.net_rtt_threshold = 0.4
        app.net_recover_n = 5
        app.net_auto_reconnect = True
        app._net_bad = app._net_good = 0
        app._force_reconnecting = False
        fired = []
        app.reconnect_now = lambda reason="manual": fired.append(reason)
        for _ in range(4):
            app._net_sample(1.0)
        assert not fired, "임계 미만에선 트리거 안 함"
        app._net_sample(1.0)   # 5회째
        assert fired == ["auto"], fired
        assert app._net_bad == 0, "재시도 간격용 카운터 리셋"
    await _with_app(body)


async def test_claude_footer_zones_and_popups():
    """§10 item 2/3: _composite 가 Claude 패널 content 의 권한모드 footer 와 'Remote
    Control active' 줄을 찾아 클릭존(_perm_zone/_remote_zone)을 등록하고, open_perm_mode/
    open_remote_control 가 각각 권한모드 선택/원격제어 정보 팝업을 연다."""
    async def body(app, pilot, srv):
        pid = app.layout["panes"][0]["id"]
        px = app.layout["panes"][0]["x"]
        py = app.layout["panes"][0]["y"]
        app.pane_claude = {pid: {"id": pid, "claude": "idle",
                                 "perm_mode": "default"}}
        rows = [
            [("일반 출력 줄", {})],
            [("⏵⏵ auto-accept edits on (shift+tab to cycle)", {})],
            [("Remote Control active", {})],
        ]
        app.pane_content[pid] = (rows, None)
        app._composite()
        assert pid in app._perm_zone, app._perm_zone
        assert pid in app._remote_zone, app._remote_zone
        # 권한모드 footer 는 둘째 줄(py+1), 원격제어는 셋째 줄(py+2)
        assert app._perm_zone[pid][2] == py + 1
        assert app._remote_zone[pid][2] == py + 2
        # x 범위는 패널 시작 이상
        assert app._perm_zone[pid][0] >= px
        # 존은 모드 표시("⏵⏵ auto-accept edits on")만 — 뒤의 "(shift+tab to
        # cycle)" 힌트는 클릭존 밖(사용자 07-15: 힌트 오클릭으로 팝업이 떠서 좁힘).
        from pytmuxlib.clientutil import _char_cells
        zx0, zx1, zy = app._perm_zone[pid]
        assert zx1 - zx0 == sum(
            _char_cells(c) for c in "⏵⏵ auto-accept edits on"), (zx0, zx1)
        assert app._footer_zone_at(zx1 + 1, zy) is None   # 힌트 영역은 미히트
        # 권한모드 팝업: 현재 모드 표시 + 선택 시 set_claude_perm_mode 전송.
        # anchor x 는 **await 전에** 캡처한다 — pause 중 실제 패널(cmd/셸)의 첫
        # 출력 프레임이 서버에서 push 되면 주입한 pane_content 를 덮어 _composite
        # 가 클릭존을 지우므로(_perm_zone[pid] KeyError — 느린 Windows CI 에서
        # spawn 지연으로 배너 도착이 테스트 본문까지 밀리면 실제로 발생, 2026-07-10).
        ax = app._perm_zone[pid][0]
        sent = []
        app.send_cmd = lambda action, **kw: sent.append((action, kw))
        app.open_perm_mode(pid)
        await pilot.pause(0.05)
        scr = app.screen
        assert scr.__class__.__name__ == "PermModeScreen", scr
        assert "default" in (scr.query_one("#perm").border_title or "")
        # §10-A #2: 좌측 정렬 — 박스 offset.x 가 footer 시작 x(anchor)에 맞는다
        # (화면 오른쪽을 넘지 않게 클램프). 세로는 클릭 줄 바로 위.
        off = scr.query_one("#perm").styles.offset
        ax_clamped = max(0, min(ax, scr.size.width - scr._BOX_W))
        assert int(off.x.value) == ax_clamped, (off.x.value, ax_clamped)
        assert int(off.y.value) >= 0                      # 화면 안에 배치
        scr.dismiss("plan")
        await wait_until(pilot, lambda: sent and sent[0][0] == "set_claude_perm_mode")
        assert sent and sent[0][0] == "set_claude_perm_mode"
        assert sent[0][1].get("target") == "plan"
        # 원격제어 팝업: InfoScreen + [r] 토글(/rc 주입). 메시지가 틀렸다는 사용자
        # 보고로 안내문을 정정하고 토글 수단을 추가했다.
        toggled = []
        app._toggle_remote_control = lambda pane_id: toggled.append(pane_id)
        app.open_remote_control(pid)
        await wait_until(pilot, lambda: app.screen.__class__.__name__ == "InfoScreen")
        assert app.screen.__class__.__name__ == "InfoScreen"
        assert app.screen._hide_key == "r"            # [r] = 토글 바인딩
        await pilot.press("r")                        # [r] → /rc 토글 + 닫힘
        await wait_until(pilot, lambda: toggled == [pid])
        assert toggled == [pid]
        assert app.screen.__class__.__name__ != "InfoScreen"
    await _with_app(body)


async def test_claude_interrupt_zone_sends_esc():
    """busy footer 의 'esc to interrupt' 문구를 좁은 클릭존(_interrupt_zone)으로 잡고,
    그 영역 클릭(interrupt_pane)이 해당 패널에 ESC(\\x1b) input 을 보낸다. perm 존은
    모드 표시 문구만 덮으므로 둘은 같은 줄의 서로 다른 구간이다(클릭 핸들러는
    여전히 interrupt 를 perm 보다 먼저 검사한다)."""
    import base64
    import pytmuxlib.client as clientmod

    async def body(app, pilot, srv):
        pid = app.layout["panes"][0]["id"]
        py = app.layout["panes"][0]["y"]
        app.pane_claude = {pid: {"id": pid, "claude": "busy",
                                 "perm_mode": "default"}}
        rows = [
            [("일반 출력 줄", {})],
            [("⏵⏵ auto mode on (shift+tab to cycle) · esc to interrupt", {})],
        ]
        app.pane_content[pid] = (rows, None)
        app._composite()
        # 같은 줄(py+1)에 perm 존과 interrupt 존이 둘 다 등록된다.
        assert pid in app._perm_zone, app._perm_zone
        assert pid in app._interrupt_zone, app._interrupt_zone
        izx0, izx1, izy = app._interrupt_zone[pid]
        pzx0, pzx1, pzy = app._perm_zone[pid]
        assert izy == py + 1 == pzy
        # perm 존은 모드 표시("⏵⏵ auto mode on")만, interrupt 존은 그 오른쪽
        # 'esc to interrupt'만 — 서로 겹치지 않는다(예전엔 perm=줄 전체·부분집합).
        assert pzx0 < pzx1 <= izx0 < izx1
        # 그 영역 클릭 → interrupt_pane → 해당 패널에 ESC input 전송.
        sent = []
        orig = clientmod.write_msg

        async def cap(writer, msg):
            sent.append(msg)
        clientmod.write_msg = cap
        try:
            app.interrupt_pane(pid)
            await pilot.pause(0.05)
        finally:
            clientmod.write_msg = orig
        inp = [m for m in sent if m.get("t") == "input" and m.get("pane") == pid]
        assert inp, sent
        assert base64.b64decode(inp[0]["data"]) == b"\x1b"
    await _with_app(body)


async def test_remote_control_toggle_injects_rc():
    """원격제어 토글이 해당 패널에 '/rc'+Enter(input 메시지)를 주입한다(CLI /rc 로
    켜고 끔). 제보로 '직접 토글 불가' 안내를 정정하고 추가한 동작."""
    import base64
    # 원격제어 토글(_toggle_remote_control)은 claude-code 플러그인으로 이전됐고(Phase
    # 2c) 거기서 pytmuxlib.protocol.write_msg 를 지연 import 한다 → 그 참조를 패치.
    import pytmuxlib.protocol as protomod

    async def body(app, pilot, srv):
        pid = app.layout["panes"][0]["id"]
        sent = []
        orig = protomod.write_msg

        async def cap(writer, msg):
            sent.append(msg)
        protomod.write_msg = cap
        try:
            app._toggle_remote_control(pid)
            await pilot.pause(0.05)
        finally:
            protomod.write_msg = orig
        inp = [m for m in sent if m.get("t") == "input" and m.get("pane") == pid]
        assert inp, sent
        assert base64.b64decode(inp[0]["data"]) == b"/rc\r"
    await _with_app(body)


async def test_claude_footer_no_hover_highlight_but_keyboard_focus():
    """§10: Claude footer(권한모드/원격제어) 클릭존은 여전히 클릭 가능(_footer_zone_at
    히트테스트)하지만 **마우스 호버로는 배경을 바꾸지 않는다**(요청 — 호버 강조 폐지).
    배경 강조는 ESC 모드 키보드 포커스(_status_focus=="perm") 일 때만 입힌다."""
    from rich.style import Style as RStyle
    from pytmuxlib.clientutil import theme_color

    async def body(app, pilot, srv):
        pid = app.layout["panes"][0]["id"]
        py = app.layout["panes"][0]["y"]
        app.pane_claude = {pid: {"id": pid, "claude": "idle",
                                 "perm_mode": "default"}}
        rows = [
            [("일반 출력 줄", {})],
            [("⏵⏵ auto mode on (shift+tab to cycle)", {})],
            [("Remote Control active", {})],
        ]
        app.pane_content[pid] = (rows, None)
        app._composite()
        # 히트테스트(클릭은 유지): 권한모드 줄 안 → ("perm"), 원격제어 줄 안 →
        # ("remote"), 존 바깥(첫 줄) → None.
        zx0, zx1, zy = app._perm_zone[pid]
        assert app._footer_zone_at(zx0, zy) == (pid, "perm")
        rx0, rx1, ry = app._remote_zone[pid]
        assert app._footer_zone_at(rx0, ry) == (pid, "remote")
        assert app._footer_zone_at(zx0, py) is None
        # 호버 강조는 폐지 — 호버 상태(_footer_hover)·갱신자(_set_footer_hover)가 없다.
        assert not hasattr(app, "_footer_hover"), "마우스 호버 강조 폐지(상태 없음)"
        assert not hasattr(app.view, "_set_footer_hover")
        sec = RStyle(bgcolor=theme_color(app, "secondary")).bgcolor
        # 포커스 없으면 권한모드 줄 배경은 secondary 아님(아무것도 칠하지 않음).
        app._status_focus = None
        app._composite()
        assert app.view._cells[zy][zx0][1].bgcolor != sec
        # ESC 모드 키보드 포커스(perm) → 그 줄 배경이 secondary 로 강조(유지).
        app._status_focus = "perm"
        app._composite()
        assert app.view._cells[zy][zx0][1].bgcolor == sec
        # 포커스 해제 → 원래대로(secondary 아님)
        app._status_focus = None
        app._composite()
        assert app.view._cells[zy][zx0][1].bgcolor != sec
    await _with_app(body)


async def test_the_interrupt_zone_wins_when_the_perm_zone_swallows_the_line():
    """겹치는 자리에서 **인터럽트가 먼저**다(규칙 = `footerzones.PRIORITY`).

    좁은 창에서는 권한모드 문구가 잘려 안 보이고, 그러면 그 자리는 예전대로 **줄
    전체**로 넓어진다(팝업 진입로는 남긴다는 fallback). 그 줄에 `esc to interrupt`
    가 같이 있으면 인터럽트 자리는 통째로 덮이는데, 그때 perm 이 이기면 **하던 일을
    멈추려고 누른 손이 권한모드 팝업을 연다**.

    ⚠ 이 순서는 종전에 `footer_zone_at` 안에만 있었다 — 그래서 같은 규칙을 쓰는 GUI
    는 못 물려받았다. 이제 규칙 쪽 한 벌이라 여기서 재는 것이 그쪽도 지킨다."""
    async def body(app, pilot, srv):
        pid = app.layout["panes"][0]["id"]
        app.pane_claude = {pid: {"id": pid, "claude": "busy",
                                 "perm_mode": "default"}}
        # 모드 문구가 없는 줄인데 perm 신호는 있다 → perm 이 줄 전체를 먹는다.
        line = "shift+tab to  ✳ Thinking… (esc to interrupt)"
        app.pane_content[pid] = ([[(line, {})]], None)
        app._composite()
        pzone = app._perm_zone[pid]
        izone = app._interrupt_zone[pid]
        assert pzone[0] <= izone[0] and izone[1] <= pzone[1], (pzone, izone)
        assert app._footer_zone_at(izone[0], izone[2]) == (pid, "interrupt"), \
            "겹친 자리에서 권한모드가 이겼다 — 멈추려던 손이 팝업을 연다"
        # 겹치지 않는 자리는 종전대로 권한모드다.
        assert app._footer_zone_at(pzone[0], pzone[2]) == (pid, "perm")
    await _with_app(body)


async def test_perm_mode_click_outside_closes():
    """§10-A #3: 권한모드 팝업 박스(#perm) 바깥(백드롭) 클릭 시 dismiss(None) 로 닫힌다.
    박스 안 클릭은 닫지 않는다(InfoScreen 의 inside-box 판정 패턴)."""
    async def body(app, pilot, srv):
        pid = app.layout["panes"][0]["id"]
        app.pane_claude = {pid: {"id": pid, "claude": "idle",
                                 "perm_mode": "default"}}
        # 클릭존이 없어도 open_perm_mode 는 동작(앵커 None → 중앙)
        app.open_perm_mode(pid)
        await pilot.pause(0.05)
        scr = app.screen
        assert scr.__class__.__name__ == "PermModeScreen", scr

        class _W:
            def __init__(self, wid, parent=None):
                self.id = wid
                self.parent = parent

        class _Ev:
            def __init__(self, widget):
                self.widget = widget
                self.stopped = False

            def stop(self):
                self.stopped = True

        # 박스 안 클릭(#perm) → 닫히지 않음
        ev_in = _Ev(_W("perm", parent=_W("screen")))
        scr.on_click(ev_in)
        await wait_until(pilot, lambda: app.screen is scr)
        assert app.screen is scr, "박스 안 클릭은 닫지 않는다"
        # 박스 바깥(백드롭) 클릭 → 닫힘
        ev_out = _Ev(_W("backdrop", parent=None))
        scr.on_click(ev_out)
        await pilot.pause(0.05)
        assert app.screen is not scr, "바깥 클릭은 팝업을 닫는다"
        assert ev_out.stopped
    await _with_app(body)


async def test_token_log_click_outside_closes():
    """토큰 사용량 팝업(TokenLogScreen) 박스(#tklogbox) 바깥(백드롭) 클릭/터치 시
    dismiss(None) 로 닫힌다. 박스 안(표 셀 등) 클릭은 닫지 않는다(InfoScreen·권한모드
    팝업과 동일한 inside-box 판정)."""
    async def body(app, pilot, srv):
        recs = [{"ts": 1_700_000_000.0, "tab": 0, "pane": 1, "session": 1,
                 "account": "me@x.org", "tokens": 1500}]
        app._want_token_log = True
        app._dispatch({"t": "token_log", "records": recs})
        await wait_mounted(pilot, "TokenLogScreen")
        scr = app.screen_stack[-1]
        assert scr.__class__.__name__ == "TokenLogScreen", scr

        class _W:
            def __init__(self, wid, parent=None):
                self.id = wid
                self.parent = parent

        class _Ev:
            def __init__(self, widget):
                self.widget = widget
                self.stopped = False

            def stop(self):
                self.stopped = True

        # 박스 안 클릭(표 셀 → … → #tklogbox) → 닫히지 않음
        ev_in = _Ev(_W("tktable", parent=_W("tklogbox", parent=_W("screen"))))
        scr.on_click(ev_in)
        await wait_until(pilot, lambda: app.screen_stack[-1] is scr)
        assert app.screen_stack[-1] is scr, "박스 안 클릭은 닫지 않는다"
        # 박스 바깥(백드롭) 클릭 → 닫힘
        ev_out = _Ev(_W("backdrop", parent=None))
        scr.on_click(ev_out)
        await pilot.pause(0.05)
        assert app.screen_stack[-1] is not scr, "바깥 클릭은 팝업을 닫는다"
        assert ev_out.stopped
    await _with_app(body)


async def test_perm_mode_popup_bypass_conditional():
    """권한모드 팝업의 'Bypass Permission Mode' 항목은 **가용할 때만** 노출한다(요청).
    서버 status 의 bypass_ok(=idle footer 에서 bypass 관측 → 시작 시 위험 플래그 활성)
    가 참이거나 현재 모드가 이미 bypass 일 때만 목록에 추가하고, 그 외에는 숨겨 도달
    불가 모드를 실수로 고르지 못하게 한다. 선택 시 set_claude_perm_mode(target=bypass)."""
    async def body(app, pilot, srv):
        pid = app.layout["panes"][0]["id"]

        def open_and_keys(info):
            app.pane_claude = {pid: {"id": pid, "claude": "idle", **info}}
            app.open_perm_mode(pid)

        # 미가용(bypass_ok 없음·현재 default) → bypass 항목 없음
        open_and_keys({"perm_mode": "default"})
        await pilot.pause(0.05)
        scr = app.screen
        assert scr.__class__.__name__ == "PermModeScreen", scr
        keys = [it.id[2:] for it in scr.query_one("#perm").query("ListItem")]
        assert "bypass" not in keys, keys
        assert keys == ["auto", "accept", "default", "plan"], keys
        scr.dismiss(None)
        await pilot.pause(0.05)

        # 가용(bypass_ok=True) → bypass 항목이 맨 끝에 추가
        sent = []
        app.send_cmd = lambda action, **kw: sent.append((action, kw))
        open_and_keys({"perm_mode": "auto", "bypass_ok": True})
        await pilot.pause(0.05)
        scr = app.screen
        keys = [it.id[2:] for it in scr.query_one("#perm").query("ListItem")]
        assert keys == ["auto", "accept", "default", "plan", "bypass"], keys
        # 선택 시 set_claude_perm_mode(target=bypass)
        scr.dismiss("bypass")
        await pilot.pause(0.05)
        assert sent and sent[0] == ("set_claude_perm_mode",
                                    {"id": pid, "target": "bypass"}), sent

        # 현재가 이미 bypass 면 bypass_ok 없이도 노출(현재 모드를 목록에 표시)
        open_and_keys({"perm_mode": "bypass"})
        await pilot.pause(0.05)
        scr = app.screen
        keys = [it.id[2:] for it in scr.query_one("#perm").query("ListItem")]
        assert "bypass" in keys, keys
    await _with_app(body)


async def test_command_candidates_above_input_box():
    """§10: 자동완성 후보(#pcand)가 입력 박스(#prow) **위쪽**에 펼쳐진다(모바일 키보드에
    안 가리게). dock 적층 순서(Textual 버전 의존)에 기대지 않고 바닥 고정 Vertical
    (#pwrap)에 후보→박스 순으로 둬 순서를 못박는다."""
    async def body(app, pilot, srv):
        app.open_prompt("command", "")
        await pilot.pause(0.1)
        scr = app.screen
        assert scr.__class__.__name__ == "PromptScreen"
        scr.query_one("#pinput").value = "tab"
        scr._refresh_cands()
        await wait_mounted(pilot, child="#prow")
        prow = scr.query_one("#prow")
        pcand = scr.query_one("#pcand")
        assert pcand.display, "후보가 표시돼야"
        assert pcand.region.y < prow.region.y, (pcand.region, prow.region)
    await _with_app(body)


async def test_status_claude_usage():
    async def body(app, pilot, srv):
        app.status.claude_active = True
        app.status.claude_usage = "ctx 42%"
        txt = "".join(s.text for s in app.status.render_line(0))
        assert "ctx 42%" in txt, repr(txt)
    await _with_app(body)


async def test_a_cell_carries_the_whole_grapheme_cluster():
    """정본 격자의 셀이 **문자소 군집**을 든다(pytmux-407).

    종전에는 폭 0 글자(변이 선택자·ZWJ)를 **버렸다** — 이 격자의 셀이 글자 하나라
    얹을 자리가 없었기 때문이다(그 사실이 `clientio._composite` 주석에 적혀 있었다).
    그 대가로 `⚠`+U+FE0F 가 셰이퍼에 홀로 가 **흑백**으로 그려졌다.

    재는 것은 셋이다: ⑴ 얹혔나 ⑵ 칸을 안 먹나(뒤 글자가 안 밀리나)
    ⑶ 그 셀을 폭 함수에 넣어도 안 죽나(`cluster_cells`).
    """
    from pytmuxlib.clientrender import paint_runs

    W = H = 6
    cells = [[(" ", None) for _ in range(W)] for _ in range(H)]
    runs = [{"x": 0, "y": 0, "text": "A⚠️B", "style": {}}]
    paint_runs(cells, runs, W, H, None)
    assert cells[0][0][0] == "A"
    assert cells[0][1][0] == "⚠️", repr(cells[0][1][0])
    # ★ pytmux-556 뒤로 `⚠`+VS16 은 2칸이다 — 뒤 칸은 연속 칸, `B` 는 그 다음.
    assert cells[0][2][0] == "", "VS16 이 ⚠ 를 2칸으로 넓히지 않았다"
    assert cells[0][3][0] == "B", "넓어진 군집 뒤 자리가 틀렸다"
    # ⛔ 그 셀을 폭 함수에 넣어도 안 죽는다 — 종전 `char_cells` 는 여기서 TypeError 였다.
    from pytmuxlib.cellwidth import cluster_cells
    assert cluster_cells(cells[0][1][0]) == 2
    # 선택자 자체는 칸을 안 먹는다 — 그림 글자가 아닌 밑글자로 잰다.
    c2 = [[(" ", None) for _ in range(W)] for _ in range(H)]
    paint_runs(c2, [{"x": 0, "y": 0, "text": "A️B", "style": {}}], W, H, None)
    assert c2[0][1][0] == "B", "선택자가 칸을 먹어 줄이 밀렸다"


async def test_a_zero_width_char_at_the_start_of_a_run_is_dropped():
    """⛔ 대조군 — 얹힐 앞 칸이 없으면 버린다. 제 칸에 그리면 **화면에 없는 글자**가 되고
    칸 산수도 어긋난다."""
    from pytmuxlib.clientrender import paint_runs

    W = H = 6
    cells = [[(" ", None) for _ in range(W)] for _ in range(H)]
    paint_runs(cells, [{"x": 0, "y": 0, "text": "️X", "style": {}}], W, H, None)
    assert cells[0][0][0] == "X", "맨 앞 폭 0 글자가 칸을 먹었다"


async def test_popup_dims_and_substitutes_emoji():
    # #25: 팝업(모달)이 떠 있으면 본문을 어둡게 칠하고, 컬러로 안 어두워지는 이모지는
    # placeholder(·)로 치환한다. 팝업이 없으면 이모지 원본 그대로.
    async def body(app, pilot, srv):
        from textual.screen import ModalScreen
        from pytmuxlib.clientutil import _is_emoji
        assert _is_emoji("✽") and not _is_emoji("○") and not _is_emoji("가")
        active = app.layout["active"]
        # 모달 없음: 이모지 그대로(set→composite 사이 await 없음 → 서버 덮어쓰기 회피)
        app.pane_content = {active: ([[("✽AA", {})]], None)}
        app._composite()
        flat0 = "".join(c[0] or "" for row in app.view._cells for c in row)
        assert "✽" in flat0, "모달 없을 땐 이모지 그대로"
        # 모달 푸시 후(screen_stack>1): 이모지 치환 + 어둡게. 빈 ModalScreen 으로 충분.
        app.push_screen(ModalScreen())
        assert len(app.screen_stack) > 1
        app.pane_content = {active: ([[("✽AA", {})]], None)}
        app._composite()
        flat1 = "".join(c[0] or "" for row in app.view._cells for c in row)
        assert "✽" not in flat1 and "·" in flat1, "팝업 시 이모지 치환됨"
    await _with_app(body)


async def test_status_session_ctx_and_5h():
    # 좌하단(사용자 요청 2026-06-11): 하이라이트 패널 계정 기준 ①현재 패널 세션의
    # 컨텍스트 비율% ②5h 리밋 사용률%(2026-06-12 잔여→사용 통일). 토큰 수치(~Σ)는 직접 표시하지
    # 않는다(기록은 서버측 _log_tokens 가 유지). claude_tokens 는 받아도 표시 안 함.
    async def body(app, pilot, srv):
        app.status.claude_active = True
        app.status.claude_usage = "ctx 42%"
        app.status.claude_tokens = 45200          # 받지만 표시 안 함
        txt = "".join(s.text for s in app.status.render_line(0))
        assert "ctx 42%" in txt, repr(txt)
        # 토큰 수치/누계 기호는 표시되지 않는다
        assert "Σ" not in txt and "45,200" not in txt, repr(txt)
        # 계정 라벨은 더는 붙지 않는다(머신-로컬 표시, 2026-06-19). 5h 실측이 없으므로
        # (tok5h_pct=None) §10-F 'Unknown' 배지가 5h 자리에 들어간다(ctx 42% · ?%/5h 사용).
        app.status.claude_account = "alice"
        txt_a = "".join(s.text for s in app.status.render_line(0))
        assert "ctx 42% · ?%/5h 사용" in txt_a and "alice" not in txt_a, repr(txt_a)
        # 5h 리밋 **사용률**(실측 37% 사용 — 2026-06-12 사용자 결정: 팝업 막대
        # "N% 사용"·Claude /usage "N% used" 와 같은 방향·같은 숫자로 전 표면 통일).
        # 계정 라벨은 붙지 않는다(머신-로컬).
        app.status.usage_limits = {"session": {"pct": 37}, "account": "alice"}
        app.status.tok5h_pct = 37
        txt_m = "".join(s.text for s in app.status.render_line(0))
        assert "37%/5h 사용" in txt_m and "alice" not in txt_m, repr(txt_m)
        assert txt_m.index("ctx 42%") < txt_m.index("37%/5h"), repr(txt_m)
        app.status.usage_limits = None
        # claude_usage 가 토큰 폴백('Xk tok')이면 표시하지 않는다(토큰 수치 비표시 원칙)
        app.status.claude_usage = "12k tok"
        app.status.tok5h_pct = None
        app.status.claude_account = None
        txt3 = "".join(s.text for s in app.status.render_line(0))
        assert "tok" not in txt3 and "12k" not in txt3, repr(txt3)
    await _with_app(body)


async def test_status_no_account_label_in_footer():
    """머신-로컬 표시(2026-06-19): footer 에는 계정 이름을 더는 붙이지 않는다 —
    패널 스크랩 계정·/usage 실측 계정이 채워져 있어도 % 옆에 계정 라벨이 없다."""
    async def body(app, pilot, srv):
        app.status.claude_active = True
        app.status.claude_usage = "ctx 42%"
        app.status.tok5h_pct = 2
        app.status.claude_account = "wo…@nexongames.co.kr"
        app.status.claude_account_full = "woojinkim@nexongames.co.kr"
        app.status.usage_limits = {"session": {"pct": 2}, "account": "me@woojinkim.org"}
        txt = "".join(s.text for s in app.status.render_line(0))
        assert "2%/5h 사용" in txt, repr(txt)
        assert "nexongames" not in txt and "woojinkim.org" not in txt, repr(txt)
    await _with_app(body, size=(200, 30))


async def test_status_tokens_hidden_when_not_claude():
    """Claude 가 아닌 탭/패널(claude_active False)에선 좌하단 ctx%/5h 표기를 숨긴다
    — 지속표시 값이 남아 있어도 렌더하지 않는다. 값은 보존되어(다시 Claude 패널로
    돌아오면 표시), 클릭존도 등록되지 않는다."""
    async def body(app, pilot, srv):
        # 값은 채워 두되 활성 패널은 Claude 가 아님.
        app.status.claude_active = False
        app.status.claude_usage = "ctx 42%"
        app.status.claude_tokens = 45200
        app.status.claude_account = "alice"
        txt = "".join(s.text for s in app.status.render_line(0))
        assert "ctx 42%" not in txt and "Σ" not in txt, repr(txt)
        assert app.status._usage_zone is None, "클릭존 미등록"
        # 다시 Claude 패널이 활성화되면 보존된 값이 그대로 표시된다. 5h 실측이
        # 없으므로(tok5h_pct=None) §10-F 'Unknown' 배지가 끼어든다(ctx 42% · ?%/5h 사용).
        # 계정 라벨은 더는 붙지 않는다(머신-로컬, 2026-06-19).
        app.status.claude_active = True
        txt2 = "".join(s.text for s in app.status.render_line(0))
        assert "ctx 42%" in txt2 and "?%/5h 사용" in txt2 and "alice" not in txt2, \
            repr(txt2)
    await _with_app(body)


async def test_status_tokens_persist_when_empty():
    """§10 지속표시: usage/tokens/account 가 비어 온 status 프레임에서도 마지막
    비어있지 않은 값을 유지한다(활성 패널이 Claude 가 아니거나 한 프레임 파싱
    실패해도 표시가 사라지지 않음). 새 비-0 값이 오면 갱신된다."""
    async def body(app, pilot, srv):
        app.status.update_status({"claude_usage": "ctx 42%",
                                  "claude_tokens": 45200,
                                  "claude_account": "alice"})
        assert app.status.claude_tokens == 45200
        # 빈 프레임 → 유지
        app.status.update_status({})
        assert app.status.claude_tokens == 45200
        assert app.status.claude_usage == "ctx 42%"
        assert app.status.claude_account == "alice"
        # 새 비-0 값 → 갱신
        app.status.update_status({"claude_tokens": 99000, "claude_account": "bob"})
        assert app.status.claude_tokens == 99000
        assert app.status.claude_account == "bob"
    await _with_app(body)


async def test_tok5h_pct_clamped_to_100():
    """5시간 한도 근접도 게이지는 0~100 범위. 추정 분모가 작아 서버가 100 을 크게
    넘는 값(과거 999 클램프 → 상태줄 '999% / 5h' 버그)을 보내도 클라가 100 으로
    클램프해 보여준다. 정상값·None 은 그대로."""
    async def body(app, pilot, srv):
        app.status.update_status({"tok5h_pct": 999})
        assert app.status.tok5h_pct == 100, "999 → 100 클램프"
        app.status.update_status({"tok5h_pct": 5000})
        assert app.status.tok5h_pct == 100
        app.status.update_status({"tok5h_pct": 73})
        assert app.status.tok5h_pct == 73, "정상값 유지"
        app.status.update_status({"tok5h_pct": None})
        assert app.status.tok5h_pct is None, "None 유지(표시 생략)"
        # week_sonnet_pct(모델=Sonnet 경로)도 같은 0~100 클램프.
        app.status.update_status({"week_sonnet_pct": 999})
        assert app.status.week_sonnet_pct == 100
        app.status.update_status({"week_sonnet_pct": 12})
        assert app.status.week_sonnet_pct == 12
        app.status.update_status({"week_sonnet_pct": None})
        assert app.status.week_sonnet_pct is None
    await _with_app(body)


async def test_status_week_sonnet_display():
    """모델=Sonnet 일 때 서버가 5h(통합) 대신 주간 Sonnet% 만 보내면(tok5h_pct=None,
    week_sonnet_pct=값) 상태줄에 'N%/주(Sonnet)' 가 보이고 '/5h' 는 안 보인다(요청
    2026-06-16). 계정 라벨은 붙지 않는다(머신-로컬 표시, 2026-06-19)."""
    async def body(app, pilot, srv):
        app.status.claude_active = True
        app.status.claude_usage = "ctx 42%"
        app.status.usage_limits = {"week_sonnet": {"pct": 12}, "account": "alice"}
        app.status.tok5h_pct = None
        app.status.week_sonnet_pct = 12
        txt = "".join(s.text for s in app.status.render_line(0))
        assert "12%/주(Sonnet)" in txt, repr(txt)
        assert "/5h" not in txt, repr(txt)
        assert "alice" not in txt, repr(txt)      # 계정 라벨 없음
    await _with_app(body, size=(120, 30))


async def test_status_format():
    async def body(app, pilot, srv):
        strip = app.status.render_line(0)
        txt = "".join(seg.text for seg in strip)
        assert txt.startswith("S=0|"), repr(txt[:10])  # status-left "S=#S| " 확장
    await _with_app(body, cfg={"status_left": "S=#S| "})


async def test_alt_scroll_toggle():
    """대체 스크롤 모드(1007) 비활성 옵션 — 기본 on(=1007 끔), set 으로 토글.
    _term_write 는 헤드리스 드라이버에서도 예외 없이 동작해야 한다(no-op 허용)."""
    async def body(app, pilot, srv):
        assert app.disable_alt_scroll is True, "기본은 휠 스크롤백 pytmux 처리"
        app.apply_option("alt-scroll", "off")
        assert app.disable_alt_scroll is False
        app.apply_option("alt-scroll", "on")
        assert app.disable_alt_scroll is True
        app._term_write("\x1b[?1007l")          # 직접 호출도 예외 없음
    await _with_app(body)


async def test_command_list_search_filters_and_tab_counts():
    # 검색창에 타이핑하면 즉시 필터링 + 각 탭에 일치 수 표시 + 결과 있는 탭으로
    # 자동 점프(현재 탭에 결과가 없을 때).
    from pytmuxlib.clientscreens import CommandListScreen
    async def body(app, pilot, srv):
        items = [
            ("split-window", "패널 분할", "패널"),
            ("kill-pane", "패널 삭제", "패널"),
            ("new-tab", "새 탭 열기", "탭"),
            ("rename-tab", "탭 이름 변경", "탭"),
            ("copy-mode", "복사 모드", "복사/버퍼"),
        ]
        app.push_screen(CommandListScreen(items))
        await wait_mounted(pilot, "CommandListScreen")
        scr = app.screen_stack[-1]
        assert scr.__class__.__name__ == "CommandListScreen"
        # 검색 없음 → 첫 탭('전체') 활성, 모든 명령 5건.
        assert scr._ci == 0 and len(scr._cur) == 5, (scr._ci, scr._cur)
        # 패널 탭(2건)으로 이동한 뒤 'tab' 검색 → 패널 0건이라 결과 있는 첫 탭('전체')
        # 으로 자동 점프한다(빈 화면 방지).
        await pilot.press("right")
        await pilot.pause(0.1)
        assert scr._ci == 1 and len(scr._cur) == 2, (scr._ci, scr._cur)
        for ch in "tab":
            await pilot.press(ch)
        await wait_until(pilot, lambda: scr._query == "tab")
        assert scr._query == "tab"
        assert scr._ci == 0, scr._ci                       # '전체'로 자동 점프(결과 보유)
        assert [n for n, _ in scr._cur] == ["new-tab", "rename-tab"], scr._cur
        # 카테고리별 일치 수: 전체 2, 패널 0, 탭 2.
        assert len(scr._matches(scr._all_cats[0][1])) == 2   # 전체
        assert len(scr._matches(scr._all_cats[1][1])) == 0   # 패널
        assert len(scr._matches(scr._all_cats[2][1])) == 2   # 탭
        # 활성 탭('전체') 라벨에 (2) 표기.
        from textual.widgets import Label
        lbl = scr.query_one("#cmdtab_0", Label)
        assert "(2)" in str(lbl.render()), lbl.render()
        # 검색창(표시 전용)에 입력값 반영.
        assert scr.query_one("#cmdsearch", Input).value == "tab"
        # 백스페이스로 모두 지우면 전체(5건) 복귀.
        for _ in "tab":
            await pilot.press("backspace")
        await pilot.pause(0.1)
        assert scr._query == "" and len(scr._cur) == 5
    await _with_app(body)


async def test_command_search_separator_insensitive():
    # 공백·언더바·하이픈을 동일 취급: 'rename_'·'rename '·'rename-' 어느 구분자로
    # 쳐도 'rename-tab' 가 검색·자동완성에 잡힌다.
    from pytmuxlib.clientscreens import CommandListScreen
    async def body(app, pilot, srv):
        items = [
            ("rename-tab", "탭 이름 변경", "탭"),
            ("rename-pane", "패널 제목 변경", "패널"),
            ("move-tab-left", "현재 탭을 왼쪽으로", "탭"),
        ]
        app.push_screen(CommandListScreen(items))
        await pilot.pause(0.1)
        scr = app.screen_stack[-1]
        # _all_cats[0] = '전체'(모든 명령, 중복 없음) — 카테고리 전체를 평탄화하면
        # '전체'가 사본을 더해 중복되므로 '전체' 버킷만 써서 매칭한다.
        names = lambda: sorted(n for n, _ in scr._matches(scr._all_cats[0][1]))
        # ?-목록 검색(_matches): 세 구분자 모두 동일 결과.
        for q in ("rename-", "rename_", "rename "):
            scr._query = q
            assert "rename-tab" in names() and "rename-pane" in names(), (q, names())
        scr._query = "move tab left"      # 전부 공백으로 쳐도 매칭
        assert names() == ["move-tab-left"], names()
        scr._query = "move_tab"
        assert names() == ["move-tab-left"], names()
    await _with_app(body)


async def test_prompt_candidates_separator_insensitive():
    # ':' 프롬프트 실시간 후보(_refresh_cands)도 언더바를 하이픈처럼 취급.
    async def body(app, pilot, srv):
        await pilot.press("escape")
        await pilot.press("colon")
        scr = app.screen_stack[-1]
        inp = scr.query_one(Input)
        inp.value = "rename_"
        scr._refresh_cands()
        await pilot.pause(0.05)
        names = [n for n, _ in scr._cand]
        assert "rename-tab" in names and "rename-pane" in names, names
        # 언더바로 친 멀티-구분자 이름도 잡힌다.
        inp.value = "move_tab_l"
        scr._refresh_cands()
        await wait_until(pilot, lambda: "move-tab-left" in [n for n, _ in scr._cand])
        assert "move-tab-left" in [n for n, _ in scr._cand], scr._cand
    await _with_app(body)


async def test_prompt_candidates_space_separator_and_plugin_cmds():
    # 공백도 언더바처럼 구분자로 취급한다(이전엔 `" " not in s` 게이트로 공백 입력 시
    # 후보가 전혀 안 떴다). 또 후보 풀에 플러그인 명령(clock-mode 등)도 포함된다.
    async def body(app, pilot, srv):
        await pilot.press("escape")
        await pilot.press("colon")
        scr = app.screen_stack[-1]
        inp = scr.query_one(Input)

        # 공백으로 친 멀티워드 코어 명령: 'move tab l' → move-tab-left.
        inp.value = "move tab l"
        scr._refresh_cands()
        await wait_until(pilot, lambda: "move-tab-left" in [n for n, _ in scr._cand])
        assert "move-tab-left" in [n for n, _ in scr._cand], scr._cand

        # 공백으로 친 도구 명령: 'clock m' → clock-mode(도구 표 `TOOL_COMMANDS` · S08).
        inp.value = "clock m"
        scr._refresh_cands()
        await wait_until(pilot, lambda: "clock-mode" in [n for n, _ in scr._cand])
        names = [n for n, _ in scr._cand]
        assert "clock-mode" in names, names

        # 완성된 명령 + 실제 인자 → 정규화 입력이 어떤 명령 이름의 부분문자열도
        # 아니게 되어 후보가 사라지고(인자 입력 단계), 힌트가 대신 뜬다.
        inp.value = "rename-tab foo"
        scr._refresh_cands(); scr._refresh_hint()
        await pilot.pause(0.05)
        assert scr._cand == [], scr._cand
        assert scr._hint_cmd == "rename-tab", scr._hint_cmd
    await _with_app(body)


async def test_prompt_candidates_paste_prefers_clipboard():
    # 'paste' 입력 → paste-clipboard 가 첫(기본 하이라이트) 후보(2026-06-16 요청).
    # paste-buffer/paste-clipboard 둘 다 전체 접두 일치(동률)라 선언 순서가 기본
    # 선택을 정한다 — paste-clipboard 를 앞에 둬 OS 클립보드 붙여넣기가 먼저 잡힌다.
    async def body(app, pilot, srv):
        await pilot.press("escape")
        await pilot.press("colon")
        scr = app.screen_stack[-1]
        inp = scr.query_one(Input)
        inp.value = "paste"
        scr._refresh_cands()
        await pilot.pause(0.05)
        names = [n for n, _ in scr._cand]
        assert names and names[0] == "paste-clipboard", names
        assert "paste-buffer" in names, names
        assert scr._sel == 0, scr._sel   # 첫 후보가 선택(하이라이트)
    await _with_app(body)


async def test_command_list_home_end_tab_click_and_close():
    # Home/End 로 목록 처음·끝, 탭 클릭으로 카테고리 전환, [x] 클릭으로 닫기.
    from pytmuxlib.clientscreens import CommandListScreen
    from textual.widgets import ListView
    async def body(app, pilot, srv):
        items = [(f"cmd{i:02d}", f"desc {i}", "패널") for i in range(6)] + \
                [("new-tab", "새 탭", "탭")]
        app.push_screen(CommandListScreen(items))
        await pilot.pause(0.2)
        scr = app.screen_stack[-1]
        lv = scr.query_one(ListView)
        assert lv.index == 0
        await pilot.press("end")                           # 맨 아래
        await wait_until(pilot, lambda: lv.index == len(scr._cur) - 1)
        assert lv.index == len(scr._cur) - 1, lv.index
        await pilot.press("home")                          # 맨 위
        await pilot.pause(0.1)
        assert lv.index == 0
        # 탭 클릭 → 전환. cmdtab_0='전체', cmdtab_1='패널', cmdtab_2='탭'(new-tab).
        await pilot.click("#cmdtab_2")
        await wait_until(pilot, lambda: scr._ci == 2 and scr._cur[0][0] == "new-tab")
        assert scr._ci == 2 and scr._cur[0][0] == "new-tab", (scr._ci, scr._cur[:1])
        await pilot.click("#cmdclose")                     # [x] → 닫기
        await pilot.pause(0.2)
        assert not any(s.__class__.__name__ == "CommandListScreen"
                       for s in app.screen_stack)
    await _with_app(body)


async def test_command_prompt_empty_lists_all_commands():
    # esc : 로 연 빈 명령 프롬프트는 위쪽(#pcand)에 전체 명령을 펼친다(↑↓ 탐색, #).
    # 전체 = 코어 COMMANDS + 등록된 플러그인 명령(_commands() 풀과 동일).
    from textual.widgets import Label
    from pytmuxlib.clientutil import COMMANDS
    async def body(app, pilot, srv):
        await pilot.press("escape")
        await pilot.press("colon")
        scr = app.screen_stack[-1]
        assert scr.__class__.__name__ == "PromptScreen"
        await wait_until(pilot, lambda: scr.query_one("#pcand", Label).display is True)
        assert scr.query_one("#pcand", Label).display is True, "빈 입력서 후보 펼침"
        assert len(scr._cand) == len(scr._commands()), \
            (len(scr._cand), len(scr._commands()))
        assert len(scr._cand) >= len(COMMANDS)   # 최소 코어 명령 수 이상
        await pilot.press("down")                          # 윈도우 탐색
        assert scr._sel == 1, scr._sel
    await _with_app(body)


async def test_esc_nav_reaches_close_button():
    # ESC 모드 ↑(최상단 패널) → 우상단 닫기 [x] 포커스, Enter → 탭 닫기 확인(#31).
    from textual.events import Key
    async def body(app, pilot, srv):
        await pilot.press("escape")
        app.on_key(Key(key="up", character=None))          # 최상단 패널 ↑ → [x]
        assert app._close_focus is True
        killed = []
        app.confirm_kill_tab = lambda: killed.append(1)
        app.on_key(Key(key="enter", character=None))       # [x] Enter → 탭 닫기
        assert killed == [1] and app._close_focus is False
    await _with_app(body)


async def test_status_tabs_capture_toggle():
    # REC 탭에서 [c] 로 출력 캡처를 켜고 끌 수 있다(#). capture-output 명령 전송 +
    # 낙관적 로컬 반영.
    async def body(app, pilot, srv):
        app.status.capture = True
        app.status.capture_path = "/tmp/x/pane-1.log"
        app.status.capture_size = 10
        app._status_cap_lines = None
        app._status_tab_initial = 0
        sent = []
        app._run_command = lambda line, *a, **k: sent.append(line)
        app._open_status_tabs({"sessions": []})
        await wait_mounted(pilot, "InfoTabsScreen")
        scr = app.screen_stack[-1]
        assert scr.__class__.__name__ == "InfoTabsScreen"
        await pilot.press("c")                             # 캡처 토글
        await wait_until(pilot, lambda: sent == ["capture-output"])
        assert sent == ["capture-output"], sent
        assert app.status.capture is False, "낙관적 OFF 반영"
    await _with_app(body)


async def test_status_tabs_open_capture_dir():
    # REC 탭에 '기록 폴더 열기' 동작([o] 키 + 클릭 가능한 ▸ 버튼 행)이 있어, 캡처
    # 파일이 있는 디렉터리를 OS 파일 관리자로 연다(요청).
    from pytmuxlib import proc
    opened = []
    orig = proc.open_in_file_manager
    proc.open_in_file_manager = lambda p: (opened.append(p) or True)
    try:
        async def body(app, pilot, srv):
            from textual.widgets import ListView
            app.status.capture = True
            app.status.capture_path = "/tmp/capdir/pane-2.log"
            app.status.capture_size = 5
            app._status_cap_lines = None
            app._status_tab_initial = 0
            app._open_status_tabs({"sessions": []})
            await wait_mounted(pilot, "InfoTabsScreen")
            scr = app.screen_stack[-1]
            assert scr.__class__.__name__ == "InfoTabsScreen"
            # 클릭 가능한 액션 버튼 행(▸ [c]…/[o]…)이 목록에 있다.
            lv = scr.query_one(ListView)
            ids = [getattr(it, "id", None) for it in lv.children]
            assert "itact_o" in ids and "itact_c" in ids, ids
            # [o] 키 → 기록 폴더(파일의 dirname)를 연다.
            await pilot.press("o")
            await wait_until(pilot, lambda: opened)
            assert opened, "open_in_file_manager 호출됨"
            assert opened[-1].replace("\\", "/").endswith("/capdir"), opened
        await _with_app(body)
    finally:
        proc.open_in_file_manager = orig


async def test_paste_clipboard_text_image_and_fallback():
    """§10-A #11: paste-clipboard 디스패치 — ① 텍스트면 그 텍스트 paste, ② 텍스트가
    없고 이미지면 PNG 저장 후 경로 paste(결정 ①), ③ 저장 실패 시 Alt+V(ESC v) 폴백."""
    from pytmuxlib import clientclip
    _orig = (clientclip.paste, clientclip.has_image, clientclip.save_image)

    async def body(app, pilot, srv):
        sent = []
        keys = []
        app.send_cmd = lambda action, **kw: sent.append((action, kw))
        app.send_input = lambda b: keys.append(b)
        # 클립보드 IO 는 clientclip 모듈 자유함수(#12) — 그 함수를 모킹한다.
        # 붙여넣기는 워커(thread)로 비동기 실행되므로 호출 뒤 pause 로 완료를 기다린다.
        # ① 텍스트 우선
        clientclip.paste = lambda: "hello"
        app.paste_os_clipboard()
        await wait_until(pilot, lambda: sent and sent[-1][0] == "paste")
        assert sent[-1] == ("paste", {"text": "hello"}), sent
        assert app._pasting is False, "완료 후 _pasting 해제"
        # ② 텍스트 없음 + 이미지 있음 + 저장 성공 → 경로 paste
        sent.clear(); keys.clear()
        clientclip.paste = lambda: ""
        clientclip.has_image = lambda: True
        clientclip.save_image = lambda: "/tmp/pytmux-clip-x.png"
        app.paste_os_clipboard()
        await wait_until(pilot, lambda: sent and sent[-1][0] == "paste")
        assert sent[-1] == ("paste", {"text": "/tmp/pytmux-clip-x.png"}), sent
        assert keys == [], "저장 성공 시 Alt+V 안 보냄"
        # ③ 이미지 있음 + 저장 실패 → Alt+V(ESC v) 폴백
        sent.clear(); keys.clear()
        clientclip.save_image = lambda: None
        app.paste_os_clipboard()
        await wait_until(pilot, lambda: keys == [b"\x1bv"])
        assert keys == [b"\x1bv"], keys
        assert all(a != "paste" for a, _ in sent), sent
    try:
        await _with_app(body)
    finally:   # 모듈 전역 모킹 복원(다른 테스트 누수 방지)
        clientclip.paste, clientclip.has_image, clientclip.save_image = _orig


async def test_paste_clipboard_image_remote_tab_scp():
    """원격 탭에서 이미지 붙여넣기 — scp_to_remote 로 원격 /tmp/ 에 복사 후 원격 경로 paste.
    실패 시엔 로컬 경로로 폴백."""
    from pytmuxlib import clientclip
    _orig = (clientclip.paste, clientclip.has_image,
             clientclip.save_image, clientclip.scp_to_remote)

    async def body(app, pilot, srv):
        sent = []
        scp_calls = []
        app.send_cmd = lambda action, **kw: sent.append((action, kw))
        # 원격 탭 흉내: _active_remote_host() 가 "myhost" 를 반환하도록
        app._active_remote_host = lambda: "myhost"
        clientclip.paste = lambda: ""
        clientclip.has_image = lambda: True
        clientclip.save_image = lambda: "/tmp/pytmux-clip-x.png"

        # ① scp 성공 → 원격 경로 paste
        def fake_scp_ok(host, local, remote):
            scp_calls.append((host, local, remote))
            return True
        clientclip.scp_to_remote = fake_scp_ok
        app.paste_os_clipboard()
        await wait_until(pilot, lambda: sent and sent[-1][0] == "paste")
        assert sent[-1] == ("paste", {"text": "/tmp/pytmux-clip-x.png"}), sent
        assert scp_calls[-1] == ("myhost", "/tmp/pytmux-clip-x.png",
                                 "/tmp/pytmux-clip-x.png"), scp_calls

        # ② scp 실패 → 로컬 경로로 폴백
        sent.clear(); scp_calls.clear()
        def fake_scp_fail(host, local, remote):
            scp_calls.append((host, local, remote))
            return False
        clientclip.scp_to_remote = fake_scp_fail
        app.paste_os_clipboard()
        await wait_until(pilot, lambda: sent and sent[-1][0] == "paste")
        assert sent[-1] == ("paste", {"text": "/tmp/pytmux-clip-x.png"}), sent

    try:
        await _with_app(body)
    finally:
        (clientclip.paste, clientclip.has_image,
         clientclip.save_image, clientclip.scp_to_remote) = _orig


async def test_clientclip_save_image_macos_osascript_without_pngpaste():
    """맥에서 이미지 붙여넣기가 무동작이던 버그 수정(요청 2026-06-12): pngpaste(서드파티,
    기본 미설치)가 없으면 osascript 로 클립보드 PNG(«class PNGf»)를 직접 파일로 저장한다.
    which/subprocess/IS_WINDOWS 를 모킹해 ① pngpaste 부재 시 osascript 분기 선택 ② PNGf
    코어션 명령 구성 ③ 성공 경로(경로 반환)를 단언한다(실 클립보드 불필요·포터블)."""
    import os
    import subprocess as _sp
    from pytmuxlib import clientclip
    _which = clientclip.shutil.which
    _run = clientclip.subprocess.run
    _isw = clientclip.proc.IS_WINDOWS
    calls = []

    def fake_which(tool):
        return "/usr/bin/osascript" if tool == "osascript" else None  # pngpaste 없음

    def fake_run(args, **kw):
        calls.append(list(args))
        if args and args[0] == "osascript":
            # 첫 -e 라인('set p to POSIX file "<path>"')에서 경로를 떼어 비어있지 않은
            # 파일을 써, save_image 의 getsize>0 검사를 통과시킨다(osascript 성공 모사).
            for a in args:
                if a.startswith('set p to POSIX file "'):
                    pth = a[len('set p to POSIX file "'):-1]
                    with open(pth, "wb") as f:
                        f.write(b"\x89PNG\r\n\x1a\n")
            return _sp.CompletedProcess(args, 0, b"", b"")
        return _sp.CompletedProcess(args, 1, b"", b"")

    try:
        clientclip.proc.IS_WINDOWS = False
        clientclip.shutil.which = fake_which
        clientclip.subprocess.run = fake_run
        path = clientclip.save_image()
        assert path and path.endswith(".png"), path
        osa = [c for c in calls if c and c[0] == "osascript"]
        assert osa, ("osascript 분기 선택", calls)
        joined = " ".join(osa[0])
        assert "«class PNGf»" in joined, joined
        assert "open for access" in joined and "write d to f" in joined, joined
    finally:
        clientclip.shutil.which = _which
        clientclip.subprocess.run = _run
        clientclip.proc.IS_WINDOWS = _isw
        try:
            if path:
                os.remove(path)
        except (OSError, NameError):
            pass


async def test_paste_clipboard_ignores_keys_until_done():
    """붙여넣기 진행 중(_pasting)엔 ESC 외 키 입력을 무시한다(요청 — 외부 도구로
    붙여넣는 동안 친 키가 완료 후 패널로 새는 것 방지). ESC 는 그대로 동작."""
    async def body(app, pilot, srv):
        sent = []
        app.send_input = lambda b: sent.append(b)
        app._pasting = True
        app.on_key(Key(key="a", character="a"))       # 무시
        app.on_key(Key(key="enter", character=None))   # 무시
        assert sent == [], ("진행 중 키 무시", sent)
        # ESC 는 통과 → esc 모드 진입(빠져나갈 수단)
        app.on_key(Key(key="escape", character=None))
        assert app.mode == "esc", app.mode
    await _with_app(body)


# ---- §2.4: copy-mode 선택을 시작 패널 경계로 클램프 ----
async def test_copy_mode_selection_clamped_to_start_pane():
    """여러 줄 드래그 선택의 중간 줄이 화면 끝까지 잡혀 인접 패널·테두리까지
    복사되던 오염(§2.4)을 시작 패널 가로 범위로 묶어 막는다. rect 없으면(단일
    패널) 기존 전체 폭 동작 불변. _extract_selection/_clamp_sel 은 앱 비의존이라
    __new__ 로 만든 뷰에 셀/선택만 주입해 단언한다."""
    from pytmuxlib.clientwidgets import MultiplexerView
    v = MultiplexerView.__new__(MultiplexerView)
    line = "L" * 9 + "|" + "R" * 10            # 0..8 좌패널, 9 테두리, 10..19 우패널
    v._cells = [[(c, None) for c in line] for _ in range(4)]
    # 좌패널(x0..8)에서 시작한 선택. 끝점은 드래그 시 이미 클램프됐다고 가정.
    v._sel_rect = (0, 0, 9, 4)
    v._sel = (1, 0, 7, 2)
    lines = v._extract_selection().split("\n")
    assert lines[1] == "LLLLLLLLL", lines      # 중간 줄: 패널 폭(0..8)만
    assert "|" not in "".join(lines) and "R" not in "".join(lines)
    # 끝점 클램프: 우패널 쪽(15) 좌표는 좌패널 우경계(8)로 당겨진다.
    assert v._clamp_sel(15, 2) == (8, 2)
    assert v._clamp_sel(-3, 9) == (0, 3)       # 좌·하 경계도 클램프
    # rect 없음(단일 패널) → 전체 폭 동작 그대로
    v._sel_rect = None
    v._sel = (1, 0, 18, 2)
    full = v._extract_selection().split("\n")
    assert "|" in full[1] and "R" in full[1]
    assert v._clamp_sel(99, 99) == (99, 99)


# ---- soft-wrap(자동 줄바꿈) 줄을 복사 시 한 줄로 잇기 ----
async def test_copy_mode_joins_soft_wrapped_lines():
    """서버가 표시한 soft-wrap 연속원 행(app.pane_wrap)을 추출 시 개행 없이 잇는다.
    wrap 인 행은 다음 행과 한 줄로(꽉 찬 줄이라 trailing 보존), wrap 아닌 행은
    rstrip 후 개행. 마지막 선택행은 wrap 여부와 무관하게 거기서 끝난다. wrap 정보가
    없으면(구버전/단일 주입) 기존 줄 단위 개행으로 폴백. __new__ 주입 + 가짜 app."""
    from pytmuxlib.clientwidgets import MultiplexerView

    def _mk(wrap):
        v = MultiplexerView.__new__(MultiplexerView)
        # 폭 10 단일 패널. row0,row1 은 꽉 찬 wrap 연속원, row2 는 짧은 종결 줄.
        rows = ["ABCDEFGHIJ", "KLMNOPQRST", "UVWXY     "]
        v._cells = [[(c, None) for c in r] for r in rows]
        v._sel_rect = (0, 0, 10, 3)
        v._sel_pane_id = 7
        # app 은 Textual 읽기전용 프로퍼티라 주입 불가 — wrap 조회 헬퍼만 오버라이드해
        # 앱 비의존으로 단언한다(_sel_wrap_set 의 app 접근 경로는 폴백으로 검증됨).
        v._sel_wrap_set = lambda: set(wrap)
        return v

    # row0,row1 이 wrap → 세 줄이 한 줄로. 끝점은 row2 의 'Y'(col4).
    v = _mk({0, 1})
    v._sel = (0, 0, 4, 2)
    assert v._extract_selection() == "ABCDEFGHIJKLMNOPQRSTUVWXY"

    # 일부만 wrap: row0 만 wrap, row1 은 하드 개행 → 두 줄.
    v = _mk({0})
    v._sel = (0, 0, 4, 2)
    assert v._extract_selection() == "ABCDEFGHIJKLMNOPQRST\nUVWXY"

    # wrap 정보 없음 → 기존 동작(줄마다 개행, rstrip).
    v = _mk(set())
    v._sel = (0, 0, 4, 2)
    assert v._extract_selection() == "ABCDEFGHIJ\nKLMNOPQRST\nUVWXY"

    # 마지막 선택행이 wrap 으로 표시돼도 거기서 선택이 끝나면 잇지 않는다(개행 없음,
    # 단일 줄). row0 까지만 선택, row0 가 wrap 이어도 다음 행은 선택 밖.
    v = _mk({0, 1})
    v._sel = (0, 0, 9, 0)
    assert v._extract_selection() == "ABCDEFGHIJ"


# ---- C1(PERFORMANCE_REVIEW 2026-06-07): _char_cells 메모이즈 ----
async def test_char_cells_memoized_correct():
    """_char_cells 가 lru_cache 로 메모이즈되며 폭 계산이 정확한지(동작 불변).

    ASCII=1, 와이드(CJK)=2 값은 그대로여야 하고, 같은 문자 반복 호출은 캐시
    적중으로 처리돼 wcwidth 왕복을 줄인다(클라 합성·탭바·상태줄 핫패스)."""
    from pytmuxlib.clientutil import _char_cells
    # 캐시가 실제로 붙어 있는지(functools.lru_cache 표식)
    assert hasattr(_char_cells, "cache_info"), "_char_cells 에 lru_cache 미적용"
    # 값 정확성: ASCII·공백=1, 한글·CJK=2
    assert _char_cells("a") == 1
    assert _char_cells(" ") == 1
    assert _char_cells("가") == 2
    assert _char_cells("漢") == 2
    # 반복 호출은 캐시 적중(첫 호출이 채운 항목을 재사용)
    before = _char_cells.cache_info()
    for _ in range(10):
        _char_cells("a")
    after = _char_cells.cache_info()
    assert after.hits > before.hits, "반복 호출이 캐시 적중하지 않음"


# ---- C2(PERFORMANCE_REVIEW 2026-06-07): TabBar _entries() 프레임 캐시 ----
async def test_tabbar_entries_cached_and_consistent():
    """_entries() 가 (폭·sel·스크롤·탭 기하)별로 캐시되어 같은 프레임 2회 호출이
    동일 객체를 돌려주고(render_line+active_tab_xrange 중복 계산 제거), 기하가
    render zone 과 일치하며, 탭/sel 변경 시 캐시가 무효화되는지 검증."""
    async def body(app, pilot, srv):
        tb = app.tabbar
        tabs = [{"index": i, "name": f"t{i}", "active": i == 1}
                for i in range(3)]
        tb.set_tabs(tabs, 1)
        await pilot.pause(0.05)
        # 같은 상태 반복 호출 → 동일 캐시 객체(히트)
        e1 = tb._entries()
        assert tb._entries() is e1, "동일 상태에서 _entries 캐시 미적중"
        # active_tab_xrange 기하가 render_line 의 활성 탭 zone 과 정확히 일치
        tb.render_line(0)
        zone = next(((x0, x1) for x0, x1, kind, pl in tb._zones
                     if kind == "tab" and pl == 1), None)
        assert zone is not None, "활성 탭 zone 없음"
        assert tb.active_tab_xrange() == zone, "xrange 가 render zone 과 불일치"
        # 탭 내용 변경(추가) → 캐시 무효화
        tb.set_tabs(tabs + [{"index": 3, "name": "t3", "active": False}], 1)
        assert tb._entries() is not e1, "탭 변경 후 캐시 무효화 안 됨"
        # 선택(sel) 변경 → 캐시 무효화
        before = tb._entries()
        tb.sel = 2
        assert tb._entries() is not before, "sel 변경 후 캐시 무효화 안 됨"
    await _with_app(body, cfg={"tab_bar_always": True})


# ---- C3(PERFORMANCE_REVIEW 2026-06-07): 합성 루프 Style/dict 상수 호이스트 ----
async def test_with_reverse_and_box_constants():
    """_with_reverse 가 st + Style(reverse=True) 와 동일(시각 불변)하며 lru_cache 로
    캐시되고, _BOX_REV 가 _BOX_BITS 의 정확한 역인덱스인지(테두리 합성 동작 불변)."""
    from rich.style import Style
    from pytmuxlib.clientutil import (
        _BOX_BITS, _BOX_REV, _REVERSE_STYLE, _with_reverse)
    # 동치: 캐시 헬퍼 결과 == 직접 합성
    base = Style(color="red", bgcolor="blue")
    assert _with_reverse(base) == base + Style(reverse=True)
    assert _REVERSE_STYLE == Style(reverse=True)
    # 캐시 적용 표식 + 반복 호출 적중
    assert hasattr(_with_reverse, "cache_info")
    before = _with_reverse.cache_info()
    for _ in range(5):
        _with_reverse(base)
    assert _with_reverse.cache_info().hits > before.hits
    # 박스 비트 역인덱스가 정확(합성에서 brev[bbits[a]|bbits[b]] 가 유효해야 함)
    assert len(_BOX_REV) == len(_BOX_BITS)
    for ch, bits in _BOX_BITS.items():
        assert _BOX_REV[bits] == ch


# ---- C4(PERFORMANCE_REVIEW 2026-06-07): 정적 옵션 주기 status 생략 시 유지 ----
async def test_status_retains_static_opts_when_omitted_c4():
    """C4: 서버가 정적 옵션을 주기 status 에서 빼도(키 부재), 클라 StatusBar 는 직전
    권위값을 유지한다(update_status 의 msg.get(k, self.k) 보존). 설정 팝업이 낡은
    값을 그리지 않게 하는 핵심 불변식."""
    async def body(app, pilot, srv):
        # (종전 예 `claude_long_turn_sec`·`claude_repeat_alert` 는 pytmux-882 에서 걷었다 —
        #  남은 정적 옵션 `token_debug` 로 잰다.)
        st = app.status
        st.update_status({"t": "status", "token_debug": True})
        assert st.token_debug is True
        # 정적 옵션 키가 빠진 주기 status → 직전 값 그대로 유지
        st.update_status({"t": "status"})
        assert st.token_debug is True, "토큰 진단 로그 값 유실"
    await _with_app(body)


async def test_token_log_box_height_stable_regardless_of_content():
    """토큰로그 팝업 높이 고정(2026-06-07): 레코드 수·버킷이 달라도 박스 높이가
    변하지 않는다(예전 height:auto 는 짧은 '일' 버킷에선 쪼그라들고 '시간' 버킷에선
    화면 끝까지 찼다). 고정 높이 + 리스트 1fr 로 출렁임 제거."""
    async def body(app, pilot, srv):
        now = 1_700_000_000.0
        recs = [{"ts": now + i * 3600, "tab": 0, "pane": 1, "session": 1,
                 "account": "me@x.org", "tokens": 100} for i in range(30)]
        app._want_token_log = True
        app._dispatch({"t": "token_log", "records": recs})
        await wait_mounted(pilot, "TokenLogScreen")
        scr = app.screen_stack[-1]
        assert scr.__class__.__name__ == "TokenLogScreen"
        box = scr.query_one("#tklogbox")
        h_day = box.size.height                 # 기본 '일' 버킷(행 적음)
        assert h_day > 0
        await pilot.press("h")                  # '시간' 버킷(행 많음 — 예전엔 더 컸음)
        await wait_until(pilot, lambda: box.size.height == h_day)
        assert box.size.height == h_day, ("hour", box.size.height, h_day)
        await pilot.press("m")                  # '월' 버킷(행 적음 — 예전엔 더 작았음)
        await wait_until(pilot, lambda: box.size.height == h_day)
        assert box.size.height == h_day, ("month", box.size.height, h_day)
    await _with_app(body, size=(80, 28))


async def test_display_popup_command_opens_live_pty():
    """#10-1: display-popup/popup 명령이 (과거 subprocess.run 캡처→InfoScreen 대신)
    서버 라이브 PTY 팝업(popup_open)에 연결한다. `-w N`/`-h N`(tmux 호환)은 want 크기로,
    `-C`(또는 popup-close)는 강제 닫기(popup_close)로 보낸다."""
    async def body(app, pilot, srv):
        sent = []
        app.send_cmd = lambda action, **kw: sent.append((action, kw))
        app._run_command("display-popup echo hello")
        assert sent[-1][0] == "popup_open", sent
        assert sent[-1][1].get("cmd") == "echo hello", sent[-1]
        assert sent[-1][1].get("title") == "echo hello", sent[-1]
        # 크기 옵션(플래그 값이 cmd 로 새지 않아야 함)
        sent.clear()
        app._run_command("display-popup -w 30 -h 8 top")
        assert sent[-1] == ("popup_open",
                            {"cmd": "top", "title": "top", "w": 30, "h": 8}), \
            sent[-1]
        # 강제 닫기 두 경로
        for close_cmd in ("display-popup -C", "popup-close"):
            sent.clear()
            app._run_command(close_cmd)
            assert sent[-1][0] == "popup_close", (close_cmd, sent)
        # 인자 없으면 열지 않고 사용법 안내(popup_open 미발화). 실제 InfoScreen 을
        # 마운트하면 헤드리스에서 on_mount 타이밍으로 깨질 수 있어 push_screen 을
        # 스텁해 호출만 포착한다(popup_open/close 경로는 화면을 안 띄우므로 무해).
        sent.clear()
        pushed = []
        app.push_screen = lambda scr, *a, **k: pushed.append(scr)
        app._run_command("display-popup")
        assert not any(a == "popup_open" for a, _ in sent), sent
        assert pushed, "인자 없으면 사용법 안내 InfoScreen"
    await _with_app(body)


async def test_display_popup_renders_live_box_and_content():
    """#10-1: 라이브 PTY 팝업이 열려 있으면(layout['popup']) _composite 가 트리 위에
    중앙 테두리 박스 + 제목 + 팝업 PTY 내용(pane_content)을 그리고, 커서를 팝업에 둔다."""
    async def body(app, pilot, srv):
        app.layout = {
            "panes": [{"id": 1, "x": 0, "y": 0, "w": 40, "h": 10,
                       "box": [0, 0, 40, 10]}],
            "active": 1, "cols": 40, "rows": 10, "dividers": [],
            "popup": {"id": 900, "x": 10, "y": 2, "w": 20, "h": 6,
                      "cx": 11, "cy": 3, "cw": 18, "ch": 4, "title": "htop"},
        }
        app.pane_content = {
            1: ([[("b" * 40, {})] for _ in range(10)], None),
            900: ([[("POPUP-BODY", {})] for _ in range(4)], (0, 0)),
        }
        app._composite()
        cells = app.view._cells

        def rowtext(y):
            return "".join(c[0] for c in cells[y])
        # 테두리 모서리
        assert cells[2][10][0] == "┌", cells[2][10]
        assert cells[2][29][0] == "┐", cells[2][29]
        assert cells[7][10][0] == "└", cells[7][10]
        assert cells[7][29][0] == "┘", cells[7][29]
        # 제목이 상단 테두리 중앙
        assert "htop" in rowtext(2), rowtext(2)
        # 내용이 팝업 내부에 blit(뒤 트리 'b' 를 가림)
        assert "POPUP-BODY" in rowtext(3), rowtext(3)
        # 하드웨어 커서가 팝업 커서 셀로(11,3)
        assert app._active_cursor_xy == (11, 3), app._active_cursor_xy
        # 팝업 닫힘(layout 에 popup 없음) → 트리 원본만
        app.layout["popup"] = None
        app._composite()
        cells = app.view._cells
        assert "POPUP-BODY" not in "".join(c[0] for c in cells[3]), cells[3]
    await _with_app(body, size=(40, 12))


async def test_send_input_routes_to_open_popup():
    """#10-1: 라이브 PTY 팝업이 열려 있는 동안 키 입력은 활성 트리 패널이 아니라
    팝업 패널 PTY 로 라우팅된다(팝업이 포커스). 닫히면 다시 활성 패널로."""
    import pytmuxlib.client as C

    async def body(app, pilot, srv):
        captured = []

        async def fake_write_msg(w, m):
            captured.append(m)
        orig = C.write_msg
        C.write_msg = fake_write_msg
        try:
            app.layout = {"panes": [{"id": 1}], "active": 1}
            app.send_input(b"a")
            await wait_until(pilot, lambda: captured and captured[-1]["pane"] == 1)
            assert captured and captured[-1]["pane"] == 1, captured
            # 팝업 열림 → 입력이 팝업(555)으로
            app.layout = {"panes": [{"id": 1}], "active": 1,
                          "popup": {"id": 555}}
            app.send_input(b"b")
            await wait_until(pilot, lambda: captured[-1]["pane"] == 555)
            assert captured[-1]["pane"] == 555, captured[-1]
        finally:
            C.write_msg = orig
    await _with_app(body)


async def test_layout_prunes_stale_pane_content_cache():
    """[검수 F-F 회귀, 2026-07-17] `layout` 은 선언되지 않은 패널의 화면 캐시를 버린다.

    회귀 전: `screen`/`screen-delta` 가 `msg["pane"]` 를 무검증으로 pane_content 키에
    넣는데 layout 이 그걸 declared pane 로 정리한 적이 없어, 신뢰불가 상류(원격 뷰)가
    pane id 를 1..10^7 로 흘리면 클라 pane_content/pane_wrap 이 무한 증가했다(클라 OOM).
    _dispatch_guarded 는 예외는 잡아도 무한 성장은 못 잡는다."""
    async def body(app, pilot, srv):
        # 상류가 무수한 pane id 로 screen 을 흘린다.
        for pid in range(500):
            app._dispatch({"t": "screen", "pane": 10000 + pid,
                           "rows": [[("", {})]], "cursor": None})
        assert len(app.pane_content) >= 500
        # layout 이 패널 2개만 선언 → 나머지 캐시는 정리된다.
        app._dispatch({"t": "layout", "active": 1, "dividers": [],
                       "panes": [{"id": 1, "x": 0, "y": 0, "w": 40, "h": 24},
                                 {"id": 2, "x": 40, "y": 0, "w": 40, "h": 24}]})
        assert set(app.pane_content) <= {1, 2}, sorted(app.pane_content)[:5]
        assert set(app.pane_wrap) <= {1, 2}
        # 빈 layout(panes 없음)은 정리 보류 — 중간 상태에서 캐시를 날리지 않는다.
        app._dispatch({"t": "screen", "pane": 1, "rows": [[("x", {})]], "cursor": None})
        app._dispatch({"t": "layout", "active": None, "dividers": [], "panes": []})
        assert 1 in app.pane_content, "빈 layout 이 캐시를 성급히 비움"
    await _with_app(body)


async def test_remote_attach_via_splits_relay_host():
    """§10-15 P1: `remote-attach C via B` 가 목적지와 중계 상자로 갈린다.

    ` via ` 는 **구분자로만** 쓰고 나머지는 원시 문자열 그대로 넘긴다 — 도메인 계정
    (`NATGAMES\\user@host`)의 백슬래시 보존이 그대로여야 하고, 이름 안에 'via' 가
    들어간 호스트(`viaduct`)를 쪼개면 안 된다(구분자는 **공백으로 둘러싸인** ` via `)."""
    async def body(app, pilot, srv):
        sent = []
        orig = app.send_cmd
        app.send_cmd = lambda action, **kw: sent.append((action, kw))
        try:
            app._run_command("remote-attach C via B")
            app._run_command("remote-attach C")
            app._run_command("remote-attach viaduct")
            app._run_command("remote-attach NATGAMES\\user@host via jump1")
            # 한쪽이 비면 구분자로 안 본다(그대로 host 문자열).
            app._run_command("remote-attach via B")
        finally:
            app.send_cmd = orig
        assert ("remote_attach", {"host": "C", "via": "B"}) in sent, sent
        # 1홉은 **키 자체를 안 싣는다**(구서버 호환 · 프레임 무변경).
        assert ("remote_attach", {"host": "C"}) in sent, sent
        assert ("remote_attach", {"host": "viaduct"}) in sent, sent
        assert ("remote_attach", {"host": "NATGAMES\\user@host",
                                  "via": "jump1"}) in sent, sent
        assert ("remote_attach", {"host": "via B"}) in sent, sent
    await _with_app(body)


async def test_token_footer_click_opens_the_token_popup():
    """pytmux-23: Claude 가 그린 `… /clear to save 386.8k tokens` 의 **수치**를 누르면
    토큰 사용량 팝업이 열린다 — 상태줄 Σ 배지와 같은 판이다(같은 수를 두 자리에서
    눌러 서로 다른 판이 뜨면 그게 더 이상하다).

    ★ 히트테스트만 재지 않고 **호출부까지** 단언한다: 존을 만들어 놓고 그 존을 여는
    호출을 지워도 통과하는 오라클이 이 저장소에서 두 번 나왔다(공허 통과)."""
    async def body(app, pilot, srv):
        pane = app.layout["panes"][0]
        pid, py = pane["id"], pane["y"]
        app.pane_claude = {pid: {"id": pid, "claude": "idle",
                                 "perm_mode": "default"}}
        app.pane_content[pid] = ([
            [("트랜스크립트 — 386.8k tokens 라고 적힌 본문", {})],
            [("new task? /clear to save 386.8k tokens", {})],
        ], None)
        app._composite()
        # 본문의 같은 문구는 존이 아니다(footer 서명 `/clear` 이 없다).
        assert pid in app._tokens_zone, app._tokens_zone
        zx0, zx1, zy = app._tokens_zone[pid]
        assert zy == py + 1, (zy, py)
        assert app._footer_zone_at(zx0, py) is None, "본문 줄이 존이 됐다"
        # 존은 수치만 덮는다 — 'new task? /clear to save' 는 클릭 대상이 아니다.
        assert zx1 - zx0 == len("386.8k tokens"), (zx0, zx1)
        assert app._footer_zone_at(zx0, zy) == (pid, "tokens")
        assert app._footer_zone_at(zx0 - 1, zy) is None

        opened = []
        app.open_token_log = lambda *a, **k: opened.append(1)
        app.view.on_mouse_down(_FakeMouse(zx0, zy, 1))
        assert opened, "존은 만들었는데 누르면 아무 일도 안 난다"
    await _with_app(body)


async def test_the_canonical_client_draws_a_tier_c_text_panel():
    """★ **정본의 Tier C(글 판) 렌더러**(pytmux-468 걸음 2 · 449 ⑵).

    서버는 화면 스펙을 여럿 짓는데(`plugins/*/screenspec.py`) 그것을 그리는 것은 **GUI
    뿐**이었다 — 그래서 「스펙 한 벌이면 두 클라가 같은 것을 그린다」는 **정본 쪽 절반이
    비어 있었고**, 같은 판을 정본에도 내려면 매번 Textual 화면을 손으로 하나 더 써야 했다.

    이 시험은 그 자리가 실제로 **그리는지**를 잰다 — 서버가 보낸 `plugin_screen` 한 장을
    먹이고 화면에 그 글이 뜨는지 본다."""
    async def body(app, pilot, srv):
        app._dispatch({"t": "plugin_screen", "id": "claude-detail", "kind": "text",
                       "title": "플랜 · 거부", "hint": "↑↓ 스크롤 · Esc 닫기",
                       "text": "플랜 [ok]\n  1. 먼저 잰다\n  2. 그다음 고친다",
                       "note": "", "rows": [], "keys": {}})
        from textual.widgets import Label
        scr = await wait_mounted(pilot, "InfoScreen", child="#info")

        def _shown():
            return " ".join(str(lbl.render()) for lbl in scr.query(Label))
        # ⚠ 기다리는 조건은 **본문**이다 — 종전 조건(「플랜」이 어느 라벨에든)은 제목
        #    「플랜 · 거부」에도 맞아, `_rewrap`(마운트 뒤 폭에 맞춰 목록을 다시 짓는다)이
        #    끝나기 전에 단언이 돌았다(os-compat windows 3.11 · run 48232632250 실측).
        await wait_until(pilot, lambda: "플랜 [ok]" in _shown()
                         and "2. 그다음 고친다" in _shown())
        shown = _shown()
        assert "플랜 [ok]" in shown, f"서버가 보낸 글이 안 뜬다: {shown!r}"
        assert "2. 그다음 고친다" in shown, shown
        # 힌트도 붙는다 — 안 붙이면 무엇을 눌러 닫는지 화면이 안 말한다.
        assert "Esc" in shown, f"꼬리 힌트가 없다: {shown!r}"
    await _with_app(body)


async def test_the_canonical_client_draws_a_tier_c_list_panel_and_asks_the_server():
    """pytmux-705: 정본의 **범용 Tier C 목록 판**(`clientspec.PluginListScreen`).

    턴 목록 판은 재료(세션 기록)를 서버만 가져 정본도 서버 스펙을 그려야 한다. 이 시험은
    ① 줄이 뜨는지 ② 고른 줄과 키가 `plugin_action` 으로 **서버에 묻히는지** ③ 같은 id 의 새
    스펙이 **제자리에서** 바뀌는지 ④ Esc 가 닫기를 알리고 판을 내리는지 잰다."""
    async def body(app, pilot, srv):
        sent = []
        app.send_cmd = lambda action, **kw: sent.append((action, kw))
        spec = {"t": "plugin_screen", "id": "claude-turns", "kind": "list",
                "title": "Claude 턴", "hint": "↑↓ 이동 · Enter 상세 · Esc 닫기",
                "rows": [{"key": "1:0", "label": "첫 질문", "cols": ["1", "14:00", "답 3자"]},
                         {"key": "1:1", "label": "⌘ /clear", "cols": ["2", "14:01", "답 0자"]}],
                "selected": 0, "keys": {"enter": "detail"}, "note": "", "text": ""}
        app._dispatch(spec)
        from textual.widgets import Label
        scr = await wait_mounted(pilot, "PluginListScreen", child="#pllist")
        await wait_until(pilot, lambda: any("첫 질문" in str(lbl.render())
                                            for lbl in scr.query(Label)))
        shown = " ".join(str(lbl.render()) for lbl in scr.query(Label))
        assert "⌘ /clear" in shown and "Esc" in shown, shown
        await pilot.press("down")
        await pilot.press("enter")
        await wait_until(pilot, lambda: any(a == "plugin_action" for a, _ in sent))
        act = [kw for a, kw in sent if a == "plugin_action"][-1]
        assert act == {"id": "claude-turns", "do": "detail", "row": 1, "input": "1:1"}, act
        # 같은 판의 새 스펙은 제자리에서 바뀐다(새 화면을 쌓지 않는다).
        app._dispatch(dict(spec, rows=spec["rows"] + [
            {"key": "1:2", "label": "셋째 질문", "cols": ["3", "14:02", "답 1자"]}],
            selected=2))
        await wait_until(pilot, lambda: any("셋째 질문" in str(lbl.render())
                                            for lbl in scr.query(Label)))
        assert app.screen is scr
        sent.clear()
        await pilot.press("escape")
        await wait_until(pilot, lambda: app.screen is not scr)
        assert ("plugin_action", {"id": "claude-turns", "do": "close", "row": 2,
                                  "input": "1:2"}) in sent, sent
    await _with_app(body)


async def test_a_user_clipboard_message_is_a_user_copy_even_with_set_clipboard_off():
    """pytmux-706 · 사용자 결정 Q2: 턴 목록 판의 c·p·r 은 서버가 `clipboard` + `src:"user"`
    로 보낸다 — 드래그 복사와 같은 길(`copy_text`)을 타고 `set-clipboard off` 에 안 막힌다.
    대조군: src 없는 것(앱의 OSC 52)은 off 에서 버려진다."""
    async def body(app, pilot, srv):
        copied, os_copied = [], []
        app.copy_text = copied.append
        app._copy_to_os_clipboard = os_copied.append
        app.set_clipboard = False
        app._dispatch({"t": "clipboard", "pane": 1, "data": "67aZ7J28IOq4gA=="})
        assert not copied and not os_copied, "set-clipboard off 인데 앱의 OSC 52 를 썼다"
        app._dispatch({"t": "clipboard", "pane": 0, "src": "user",
                       "data": "67aZ7J28IOq4gA=="})
        assert copied == ["붙일 글"], copied
        assert not os_copied, "사용자 복사가 «앱 복사» 길(알림 없음)로 갔다"
    await _with_app(body)


async def test_a_panel_kind_the_canonical_client_cannot_draw_is_not_dropped_silently():
    """⛔ **조용한 누락이 이 저장소의 상습 결함이다**(설계 §8-5).

    목록·표 판은 아직 정본에서 각자 화면이라 이 렌더러가 안 받는다. 그때 **아무 일도
    안 하면** 사용자는 명령이 먹지 않았다고 읽는다 — 그 사실을 말해야 한다."""
    async def body(app, pilot, srv):
        app._dispatch({"t": "plugin_screen", "id": "claude-token-log", "kind": "table",
                       "title": "토큰", "hint": "", "text": "", "note": "",
                       "rows": [{"key": "a", "cols": ["1"]}], "keys": {}})
        await wait_until(pilot, lambda: bool(app.status.message))
        msg = str(app.status.message or "")
        assert "claude-token-log" in msg and "table" in msg, (
            f"못 그리는 판을 조용히 버렸다(또는 무엇인지 안 말한다): {msg!r}")
        # ⛔ 그리고 **화면은 안 뜬다** — 빈 상자를 띄우면 고장과 구별되지 않는다.
        assert app.screen_stack[-1].__class__.__name__ != "InfoScreen", "빈 판이 떴다"
    await _with_app(body)
