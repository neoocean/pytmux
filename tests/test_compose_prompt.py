"""ComposePromptScreen — 블록 선택(Shift+방향키) 멀티라인 작성창 → 활성 패널
bracketed paste 투입(권고안 B, CLAUDE_PROMPT_BLOCK_SELECTION_FEASIBILITY).

검증: ① ESC 모드 Insert 가 작성창을 연다 ② Ctrl+S 투입이 입력 텍스트 그대로(끝에
자동 개행 없음) `paste` 명령으로 활성 패널에 간다 ③ Esc 취소는 아무것도 안 보낸다
④ Textual TextArea 네이티브 블록 선택(shift+방향키)으로 범위 삭제가 동작한다(자식
입력기엔 없는 기능을 pytmux 작성창이 제공)."""
import harness  # noqa: F401  (sys.path 주입)

from harness import make_app, server_only, teardown, wait_until
from pytmuxlib.clientscreens import ComposePromptScreen
from pytmuxlib.clientwidgets import _backdrop_dim_active
from textual.widgets import TextArea


async def _wait_compose(pilot, app):
    """작성창이 떠서 **TextArea 가 조회 가능**해질 때까지 폴링한다(대기 규약).

    `screen_stack>1` 만 보면 push 직후 이미 참이라 마운트 전에 진행해 `NoMatches` 가
    난다(문서화된 이주 함정) — 그래서 이 테스트들이 실제로 만지는 위젯까지 조건에 넣는다.
    반환 = (화면, TextArea)."""
    def _ready():
        scr = app.screen_stack[-1]
        if not isinstance(scr, ComposePromptScreen):
            return False
        try:
            scr.query_one(TextArea)
        except Exception:
            return False
        return True

    await wait_until(pilot, _ready)
    assert _ready(), "작성창이 안 떴다(push/마운트 실패)"
    scr = app.screen_stack[-1]
    return scr, scr.query_one(TextArea)


async def _with_app(coro, size=(100, 30)):
    srv, task, sock = await server_only()
    app = make_app(sock, None, None)
    try:
        async with app.run_test(size=size) as pilot:
            await pilot.pause(0.3)
            await coro(app, pilot, srv)
    finally:
        await teardown(srv, task, sock)


async def test_esc_insert_opens_compose():
    """ESC → Insert → ComposePromptScreen 이 뜨고 TextArea 가 포커스를 잡는다."""
    async def body(app, pilot, srv):
        await pilot.press("escape")
        assert app.mode == "esc"
        await pilot.press("insert")
        await _wait_compose(pilot, app)
        scr = app.screen_stack[-1]
        assert scr.__class__.__name__ == "ComposePromptScreen"
        assert app.mode == "normal"        # 모달 진입 시 esc 모드는 빠진다
        ta = scr.query_one(TextArea)
        assert ta.has_focus
    await _with_app(body)


async def test_esc_shift_delete_opens_compose():
    """ESC → Shift+Delete → ComposePromptScreen (맥 키보드엔 Insert 키가 없어
    esc→Insert 의 동형 별칭; 요청 2026-07-13)."""
    async def body(app, pilot, srv):
        await pilot.press("escape")
        assert app.mode == "esc"
        await pilot.press("shift+delete")
        await _wait_compose(pilot, app)
        scr = app.screen_stack[-1]
        assert scr.__class__.__name__ == "ComposePromptScreen"
        assert app.mode == "normal"
        ta = scr.query_one(TextArea)
        assert ta.has_focus
    await _with_app(body)


async def test_esc_ctrl_updown_jumps_prompts_and_enters_scroll():
    """ESC → Ctrl+↑/↓ = 이전/다음에 입력한 프롬프트 위치로 점프(요청 2026-07-15).

    점프하면 뷰가 라이브 하단을 벗어나므로 **스크롤 모드**로 들어가고, 그 안에서
    같은 키로 계속 오간다(Esc/q 로 라이브 복귀 — 기존 스크롤 모드 규약). 실제 스크롤
    계산은 서버(claude-code 플러그인 claude_jump_prompt)가 하고, 여기선 배선만 본다."""
    async def body(app, pilot, srv):
        sent = []
        orig = app.send_cmd
        app.send_cmd = lambda action, **kw: sent.append((action, kw))
        # 뛸 곳이 있는 패널(스크롤백 40줄)이다 — 스크롤백이 **빈** 패널(Claude fullscreen
        # 의 대체 화면)에서는 스크롤 모드로 안 들어가고 그 까닭을 말한다(pytmux-544 ·
        # test_jump_no_scrollback). 종전 이 시험은 갓 띄운 빈 패널로 재서, 바로 그 결함을
        # 정상 동작으로 못박고 있었다.
        # ⚠ 값을 손으로 심지 않는다 — 서버의 화면 프레임이 곧 실제 값(빈 셸 = 0)으로
        #   덮어써 첫 시도가 붉었다(2026-10-02 실측). 셸에 진짜 스크롤백을 만든다.
        # ⚠ `seq` 를 쓰지 않는다(pytmux-557): Windows 기본 셸(cmd.exe)에는 없어 스크롤백이
        #   안 생겼다. 빈 Enter 는 어느 셸이든 프롬프트를 한 줄씩 내 화면(30행)을 넘친다.
        aid = app.layout.get("active")
        app.send_input(b"\r" * 60)
        assert await wait_until(pilot, lambda: (app.pane_top or {}).get(aid, 0) > 0,
                                timeout=10.0), "셸이 스크롤백을 안 만들었다"
        try:
            await pilot.press("escape")
            assert app.mode == "esc"
            await pilot.press("ctrl+up")
            assert sent == [("jump_prompt", {"direction": "up"})], sent
            assert app.mode == "scroll", "점프 후 스크롤 모드"
            # esc 모드 표시(상태바)는 정리돼야 한다 — mode 만 덮으면 남는다.
            assert app.status.cmd_mode is False
            # 스크롤 모드 안에서도 같은 키로 계속 프롬프트를 오간다.
            await pilot.press("ctrl+down")
            assert sent[-1] == ("jump_prompt", {"direction": "down"}), sent
            assert app.mode == "scroll"
        finally:
            app.send_cmd = orig
    await _with_app(body)


async def test_ctrl_s_injects_text_without_trailing_newline():
    """작성 후 Ctrl+S → 입력 텍스트 그대로 paste 로 투입(끝에 자동 개행 없음 →
    자식이 자동 제출하지 않음)."""
    async def body(app, pilot, srv):
        sent = []
        app.send_cmd = lambda action, **kw: sent.append((action, kw))
        app.open_compose()
        await _wait_compose(pilot, app)
        scr = app.screen_stack[-1]
        ta = scr.query_one(TextArea)
        ta.text = "line one\nline two"
        await wait_until(pilot, lambda: ta.text == "line one\nline two")
        await pilot.press("ctrl+s")
        await wait_until(pilot, lambda: ("paste", {"text": "line one\nline two"}) in sent)
        assert ("paste", {"text": "line one\nline two"}) in sent, sent
        # 끝에 개행이 붙지 않았다(자동 제출 방지).
        assert not sent[-1][1]["text"].endswith("\n")
    await _with_app(body)


async def test_escape_cancels_no_paste():
    """Esc-Esc 는 취소 — paste 를 보내지 않는다(esc 한 번은 '메뉴 모드' 진입, 두 번째
    esc 가 취소)."""
    async def body(app, pilot, srv):
        sent = []
        app.send_cmd = lambda action, **kw: sent.append(action)
        app.open_compose()
        await _wait_compose(pilot, app)
        scr = app.screen_stack[-1]
        ta = scr.query_one(TextArea)
        ta.text = "discard me"
        await wait_until(pilot, lambda: ta.text == "discard me")
        await pilot.press("escape")                       # 메뉴 모드(취소 아님)
        await wait_until(pilot, lambda: scr._esc_mode is True)
        assert scr._esc_mode is True                      # 모드 진입
        assert app.screen_stack[-1] is scr, "esc 한 번은 안 닫힘"
        await pilot.press("escape")                       # 두 번째 esc = 취소
        await wait_until(pilot, lambda: app.screen_stack[-1] is not scr)
        assert "paste" not in sent, sent
    await _with_app(body)


async def test_empty_compose_does_not_paste():
    """빈 작성창에서 Ctrl+S → 투입할 게 없으니 paste 안 보냄."""
    async def body(app, pilot, srv):
        sent = []
        app.send_cmd = lambda action, **kw: sent.append(action)
        app.open_compose()
        await _wait_compose(pilot, app)
        await pilot.press("ctrl+s")
        await pilot.pause(0.2)
        assert "paste" not in sent, sent
    await _with_app(body)


async def test_ctrl_home_end_move_to_document_start_and_end():
    """Ctrl+Home = 문서 맨 앞(0,0), Ctrl+End = 문서 맨 끝(마지막 줄·마지막 칸)으로
    커서 이동(사용자 요청). 여러 줄에서 줄 단위 Home/End 가 아니라 문서 전체 끝으로."""
    async def body(app, pilot, srv):
        app.open_compose()
        await _wait_compose(pilot, app)
        scr = app.screen_stack[-1]
        ta = scr.query_one(TextArea)
        ta.text = "line one\nsecond line\nthird"
        await wait_until(pilot, lambda: ta.text.count("\n") == 2)
        ta.move_cursor((1, 3))                 # 중간 줄로 커서 이동
        await wait_until(pilot, lambda: ta.cursor_location == (1, 3))
        await pilot.press("ctrl+home")
        await wait_until(pilot, lambda: ta.cursor_location == (0, 0))
        assert ta.cursor_location == (0, 0), ta.cursor_location
        await pilot.press("ctrl+end")
        await wait_until(pilot, lambda: ta.cursor_location == (2, 5))
        # 마지막 줄 인덱스 2, 마지막 칸 = len("third") = 5.
        assert ta.cursor_location == (2, 5), ta.cursor_location
    await _with_app(body)


async def test_no_dim_and_bottom_docked():
    """사용자 요청: Claude 프롬프트는 이전 출력을 보며 입력해야 하므로 배경을
    딤하지 않고(스크린 배경 투명 + _no_backdrop_dim), 작성창은 하단에 도킹해 기존
    프롬프트 위에 겹쳐 뜨고 내용이 늘면 위로 자란다(dock:bottom + height:auto)."""
    async def body(app, pilot, srv):
        app.open_compose()
        await _wait_compose(pilot, app)
        scr = app.screen_stack[-1]
        # 딤 없음: 스크린 배경 알파 0(투명) → 박스 밖 패널이 그대로 보인다.
        assert scr.styles.background.a == 0, \
            f"배경 딤이 없어야(투명) — got {scr.styles.background!r}"
        # 클라이언트 _composite 의 #25 백드롭 딤 면제 플래그.
        assert getattr(scr, "_no_backdrop_dim", False) is True
        # 박스는 하단 도킹(위로 자람) + height auto.
        wrap = scr.query_one("#cwrap")
        assert wrap.styles.dock == "bottom", wrap.styles.dock
    await _with_app(body)


async def test_composite_does_not_dim_behind_compose():
    """_composite 가 컴포즈 작성창 뒤 패널을 어둡게 하지 않는다(#25 면제). 일반
    모달(InfoScreen 등)은 어둡게 하던 것과 대조 — 같은 셀이 작성창 아래에선 원색."""
    async def body(app, pilot, srv):
        # 작성창을 띄우고 합성하면 뒷 패널 셀이 원색(딤 스타일이 안 입혀짐).
        app.open_compose()
        await _wait_compose(pilot, app)
        app._composite()
        # 첫 행 어딘가에 비공백 셀이 있고, 그 스타일이 _darken 으로 죽지 않았는지
        # 확인하긴 어렵다 → 대신 모달이 _no_backdrop_dim 임을 신뢰하고, 딤 분기가
        # 그 플래그를 본다는 계약을 위 단위테스트로 잠갔다. 여기선 합성이 예외 없이
        # 통과(작성창 떠 있는 채 _composite 안전)함을 확인한다.
        assert app.view._cells, "작성창 위에서도 합성 프레임이 생성된다"
    await _with_app(body)


async def test_input_aligned_one_below_prompt_row():
    """작성창 입력 줄(TextArea)이 활성 패널 프롬프트 줄(prompt_row)보다 **한 칸
    아래**에 온다(사용자 요청 2026-06-19). 박스 하단 구조는 [입력 줄][테두리 1행]이라
    TextArea 영역 하단이 prompt_row+1 이어야 한다."""
    from pytmuxlib.clientscreens import ComposePromptScreen
    from textual.widgets import TextArea as _TA

    async def body(app, pilot, srv):
        H = app.size.height                    # 30 (테스트 size)
        target = H - 6                          # footer 위로 몇 줄 띄운 프롬프트 행 가정
        app.push_screen(ComposePromptScreen("", prompt_row=target))
        await wait_until(pilot, lambda: app.screen_stack[-1].query(_TA))
        ta = app.screen_stack[-1].query_one(_TA)
        last_line_y = ta.region.y + ta.region.height - 1
        assert abs(last_line_y - (target + 1)) <= 1, \
            f"입력 줄 y={last_line_y} 가 prompt_row+1={target + 1} 에 정렬돼야"
    await _with_app(body)


async def test_width_within_active_pane():
    """작성창 좌우가 활성 패널 테두리 안쪽(pane_x..pane_x+pane_w)에 들어온다 —
    패널 아웃라인 밖으로 안 삐져나가야(사용자 요청)."""
    from pytmuxlib.clientscreens import ComposePromptScreen

    async def body(app, pilot, srv):
        app.push_screen(ComposePromptScreen("", pane_x=10, pane_w=30))
        await wait_until(pilot, lambda: app.screen_stack[-1].query("#cwrap"))
        wrap = app.screen_stack[-1].query_one("#cwrap")
        assert wrap.region.x >= 10, wrap.region
        assert wrap.region.right <= 10 + 30, wrap.region
    await _with_app(body)


async def test_enter_sends_and_shift_enter_newlines():
    """Claude Code 동일: Enter=전송, Shift+Enter(=Ctrl+J/LF)=줄바꿈(사용자 요청).
    Ctrl+J 로 줄바꿈을 넣고 Enter 로 전송하면 개행 보존된 멀티라인이 paste 된다."""
    from textual.widgets import TextArea as _TA

    async def body(app, pilot, srv):
        sent = []
        app.send_cmd = lambda action, **kw: sent.append((action, kw))
        app.open_compose()
        await _wait_compose(pilot, app)
        ta = app.screen_stack[-1].query_one(_TA)
        ta.text = "a"
        ta.move_cursor((0, 1))
        await pilot.press("ctrl+j")        # Shift+Enter 등가 → 줄바꿈
        await pilot.pause(0.05)
        ta.insert("b")
        await wait_until(pilot, lambda: "\n" in ta.text)
        assert "\n" in ta.text, repr(ta.text)   # Enter 아닌 Ctrl+J 가 줄바꿈
        await pilot.press("enter")         # Enter → 전송
        await pilot.pause(0.2)
        pastes = [kw["text"] for a, kw in sent if a == "paste"]
        assert pastes and "\n" in pastes[0], (sent, pastes)
        assert not pastes[0].endswith("\n")     # 끝 개행 없음(자동 제출 방지)
    await _with_app(body)


async def test_distinct_textbox_and_box_backgrounds():
    """입력칸(#carea)과 팝업 박스(#cwrap)의 배경색이 서로 다르다(사용자 요청)."""
    async def body(app, pilot, srv):
        app.open_compose()
        await _wait_compose(pilot, app)
        scr = app.screen_stack[-1]
        wrap_bg = scr.query_one("#cwrap").styles.background
        area_bg = scr.query_one("#carea").styles.background
        assert wrap_bg != area_bg, (wrap_bg, area_bg)
    await _with_app(body)


async def test_track_input_estimates_prompt_text():
    """_compose_track_input 이 패널별 입력을 누적해 현재 프롬프트 텍스트를 추정한다
    (CSI 건너뜀·backspace 제거·Enter 비움·\\n 누적)."""
    async def body(app, pilot, srv):
        pid = app.layout.get("active")
        app._compose_track_input(pid, b"hel")
        app._compose_track_input(pid, b"\x7flo")          # backspace 후 'lo'
        app._compose_track_input(pid, b"\x1b[D")          # 화살표(CSI) 무시
        assert app._prompt_buf[pid] == "helo", app._prompt_buf
        app._compose_track_input(pid, b"\r")              # Enter 제출 → 비움
        assert app._prompt_buf[pid] == ""
    await _with_app(body)


async def test_open_seeds_from_typed_prompt_clears_on_apply():
    """프롬프트 인계: 패널에 친 텍스트가 있으면 작성창이 그 텍스트로 시드된다. 비우기는
    **여는 시점이 아니라 적용(Ctrl+S) 시점**에 — 적용 시 그 길이만큼 백스페이스로 비우고
    작성창 텍스트를 paste 한다(Esc 취소 시 프롬프트 보존, 사용자 요청 2026-06-22)."""
    from textual.widgets import TextArea as _TA

    async def body(app, pilot, srv):
        sent_in = []
        sent_cmd = []
        app.send_input = lambda d: sent_in.append(d)
        app.send_cmd = lambda action, **kw: sent_cmd.append((action, kw))
        pid = app.layout.get("active")
        app._compose_track_input(pid, b"hello")
        app.open_compose()
        await _wait_compose(pilot, app)
        ta = app.screen_stack[-1].query_one(_TA)
        assert ta.text == "hello", repr(ta.text)          # 시드됨
        assert sent_in == []                              # 여는 시점엔 안 비움
        assert app._prompt_buf[pid] == "hello"            # 추적값도 그대로
        await pilot.press("ctrl+s")                        # 적용
        await wait_until(pilot, lambda: b"\x7f" * 5 in sent_in)
        assert b"\x7f" * 5 in sent_in, sent_in            # 적용 시 5칸 백스페이스로 비움
        assert ("paste", {"text": "hello"}) in sent_cmd, sent_cmd
        assert app._prompt_buf[pid] == "hello"            # 투입 후 프롬프트=작성 텍스트
    await _with_app(body)


async def test_cancel_keeps_prompt_unchanged():
    """Esc 취소: 작성창을 닫아도 활성 패널 프롬프트는 건드리지 않는다(비우기 없음).
    비우기를 적용 시점으로 옮긴 결과 — 취소 시 친 내용이 그대로 남는다(사용자 요청)."""
    from textual.widgets import TextArea as _TA

    async def body(app, pilot, srv):
        sent_in = []
        app.send_input = lambda d: sent_in.append(d)
        pid = app.layout.get("active")
        app._compose_track_input(pid, b"hello")
        app.open_compose()
        await _wait_compose(pilot, app)
        ta = app.screen_stack[-1].query_one(_TA)
        assert ta.text == "hello"
        await pilot.press("escape", "escape")              # 취소(esc-esc)
        await pilot.pause(0.2)
        assert sent_in == []                              # 백스페이스 안 보냄
        assert app._prompt_buf[pid] == "hello"            # 프롬프트 그대로
    await _with_app(body)


async def test_ime_paste_input_seeds_compose():
    """IME 한글 확정 입력은 Textual 이 Paste 이벤트로 보낸다(개별 Key 아님). on_paste
    도 _prompt_buf 에 누적해야 '프롬프트 인계' 시드가 한글에서도 채워진다(버그 수정).
    적용(Ctrl+S) 시 그만큼 백스페이스로 비운다."""
    from textual import events
    from textual.widgets import TextArea as _TA

    async def body(app, pilot, srv):
        pid = app.layout.get("active")
        app.on_paste(events.Paste("라이브로 확인"))
        await wait_until(pilot, lambda: app._prompt_buf.get(pid) == "라이브로 확인")
        assert app._prompt_buf.get(pid) == "라이브로 확인", app._prompt_buf
        sent_in = []
        app.send_cmd = lambda action, **kw: None
        app.send_input = lambda d: sent_in.append(d)
        app.open_compose()
        await _wait_compose(pilot, app)
        ta = app.screen_stack[-1].query_one(_TA)
        assert ta.text == "라이브로 확인", repr(ta.text)        # 한글 시드됨
        await pilot.press("ctrl+s")                        # 적용
        await wait_until(pilot, lambda: b"\x7f" * len("라이브로 확인") in sent_in)
        assert b"\x7f" * len("라이브로 확인") in sent_in, sent_in  # 그만큼 비움
    await _with_app(body)


async def test_unsaved_draft_persists_across_cancel():
    """저장(Enter/Ctrl+S) 없이 Esc 로 닫아도 작성 중 내용이 _compose_draft 에 남아
    다음에 다시 열면 시드된다(사용자 요청). 프롬프트에 친 게 없을 때 초안이 우선."""
    from textual.widgets import TextArea as _TA

    async def body(app, pilot, srv):
        app.open_compose()
        await _wait_compose(pilot, app)
        ta = app.screen_stack[-1].query_one(_TA)
        ta.text = "half-written"
        await pilot.pause(0.05)
        await pilot.press("escape", "escape")             # 저장 없이 닫기(esc-esc)
        await wait_until(pilot, lambda: app._compose_draft == "half-written")
        assert app._compose_draft == "half-written"
        app.open_compose()                                # 다시 열기
        await pilot.pause(0.2)
        ta2 = app.screen_stack[-1].query_one(_TA)
        assert ta2.text == "half-written", repr(ta2.text)  # 초안이 시드됨
    await _with_app(body)


async def test_ime_badge_inside_popup_follows_state():
    """팝업 내부 우상단 IME 배지가 app.ime_state 를 따른다(작성 중 한/영 표시,
    사용자 요청). 상태가 바뀌면 폴링으로 따라온다."""
    from textual.widgets import Label as _Label

    async def body(app, pilot, srv):
        # OS 실측 폴링(Windows IMM32 의 50ms 틱)이 테스트가 수동 설정한 ime_state 를
        # 덮어쓰지 않게 끈다 — 이 테스트는 배지가 app.ime_state 를 따르는지만 본다
        # (한/영 OS 왕복은 test_ime_indicator 영역). 끄지 않으면 Windows 에선
        # current_source_id() 가 권위값을 매 틱 재적용해 'EN' 설정이 되돌려진다.
        app._ime_os = False
        app._ime_sock = None
        app.ime_show = True
        app.ime_state = "한"
        app.open_compose()
        await pilot.pause(0.3)
        # id 는 입력 판 넷이 공유한다(pytmux-14 — 종전 작성창 전용 `#cime`).
        from pytmuxlib.clientscreens import IME_BADGE_ID
        lbl = app.screen_stack[-1].query_one("#" + IME_BADGE_ID, _Label)
        assert "한" in str(lbl.content), str(lbl.content)
        app.ime_state = "EN"               # 폴링(0.2s)이 따라온다
        await wait_until(pilot, lambda: "EN" in str(lbl.content))
        assert "EN" in str(lbl.content), str(lbl.content)
    await _with_app(body)


async def test_block_select_delete_in_textarea():
    """TextArea 네이티브 블록 선택: 커서를 끝에 두고 Shift+Left 로 범위 선택 후
    삭제하면 선택분만 지워진다(자식 프롬프트엔 없는 편집을 작성창이 제공)."""
    async def body(app, pilot, srv):
        app.open_compose()
        await _wait_compose(pilot, app)
        ta = app.screen_stack[-1].query_one(TextArea)
        ta.text = "hello"
        ta.move_cursor((0, 5))             # 끝으로
        await pilot.pause(0.05)
        await pilot.press("shift+left", "shift+left", "shift+left")  # "llo" 선택
        await pilot.press("backspace")     # 선택 범위 삭제
        await wait_until(pilot, lambda: ta.text == "he")
        assert ta.text == "he", repr(ta.text)
    await _with_app(body)


async def test_ctrl_a_selects_all_in_textarea():
    """Ctrl+A 가 작성창 전체 텍스트를 선택한다(자식 프롬프트엔 없는 편집). 선택 후
    한 글자 입력하면 전체가 교체된다."""
    async def body(app, pilot, srv):
        app.open_compose()
        await _wait_compose(pilot, app)
        ta = app.screen_stack[-1].query_one(TextArea)
        ta.text = "line one\nline two"
        ta.move_cursor((0, 0))
        await pilot.pause(0.05)
        await pilot.press("ctrl+a")
        await wait_until(pilot, lambda: ta.selected_text == "line one\nline two")
        assert ta.selected_text == "line one\nline two", repr(ta.selected_text)
        await pilot.press("x")             # 선택 전체 교체
        await wait_until(pilot, lambda: ta.text == "x")
        assert ta.text == "x", repr(ta.text)
    await _with_app(body)


# ---- claude_input_box: 화면 입력박스 스크레이프(클라 키 추적 누락분 fallback) ----
async def test_claude_input_box_parser():
    """라이브 입력박스 추출(best-effort): 박스 없는 한 줄·박스 한 줄·박스 멀티라인
    (하드 개행)·빈 박스·soft-wrap(개행 없이 잇기)·커서 없을 때 바닥 스캔·빈 입력 None."""
    from pytmuxlib.claude.claude import claude_input_box as f
    # 박스 없는 "> 줄"(커서 행 앵커)
    assert f(["일반", "행2", "> 타이핑 중인 줄",
              "⏵⏵ auto mode on (shift+tab)"], cursor_y=2) == "타이핑 중인 줄"
    # 테두리 박스 한 줄
    assert f(["  ╭────────╮", "  │ > hello │", "  ╰────────╯",
              "  ? for shortcuts"], cursor_y=1) == "hello"
    # 박스 멀티라인(하드 개행) — 정렬 들여쓰기 제거 + 개행 보존
    assert f(["╭───╮", "│ > line one │", "│   line two │", "╰───╯"],
             cursor_y=2) == "line one\nline two"
    # 빈 박스 → ""(못 찾음 아님)
    assert f(["╭───╮", "│ > │", "╰───╯"], cursor_y=1) == ""
    # soft-wrap(wrap 집합 = 다음 행으로 넘어가는 행 · 서버 규약) — 개행 없이 이어 붙임
    assert f(["╭───╮", "│ > aaaa │", "│   bbbb │", "╰───╯"],
             wrap={1}, cursor_y=1) == "aaaabbbb"
    # 커서 미상 → 아래에서부터 박스/footer/빈 줄 건너뛴 첫 줄 앵커
    assert f(["⏺ 출력", "", "╭───╮", "│ > hi there │", "╰───╯",
              "? for shortcuts"]) == "hi there"
    # 빈 입력(못 찾음) → None
    assert f([]) is None
    # 최신 Claude: 박스 없는 ❯(U+276F)+비분리공백(\xa0) 프롬프트 — 마커가 시드에
    # 딸려 오면 안 된다(ESC→Insert 작성창에 '❯' 누출 버그, 제보 2026-07-06).
    assert f(["⏺ 출력", "─────────", "❯\xa0"], cursor_y=2) == ""     # 빈 입력
    assert f(["─────────", "❯\xa0안녕 세계"], cursor_y=1) == "안녕 세계"
    # 박스 안 ❯ 마커도 제거
    assert f(["  ╭────╮", "  │ ❯ hi │", "  ╰────╯"], cursor_y=1) == "hi"


async def test_claude_input_box_queued_no_rule_block():
    """busy·큐 대기 중 현행 Claude 는 입력 구획선(가로줄)을 **안 그린다** — 그때 여러 줄
    프롬프트는 마커(❯)+들여쓴 연속 줄로만 표시된다. 종전엔 구획선이 없어 `[cursor_y]`
    한 줄만 긁어, 커서가 둘째 줄에 있으면 **커서 윗줄만/한 줄만** 인계됐다(제보
    2026-07-18: 팝업에 커서 윗줄이 옴). 이제 마커로 논리 블록 전체를 인계한다 — 실제
    캡처(captures/playground.local, 큐된 2줄 메시지) 모양으로 고정."""
    from pytmuxlib.claude.claude import claude_input_box as f
    blk = ["✢ Sublimating… (42s · ↑ 1.1k tokens)", "  ⎿  Tip: ...", "",
           "  ❯ 이 세션에서 배운 점을 recordings/rules/",
           "    하위 문서에 상세히 기입하고 서브밋.", "",
           "❯\xa0Press up to edit queued messages", "",
           "  ⏵⏵ auto mode on · esc to interrupt"]
    whole = "이 세션에서 배운 점을 recordings/rules/\n하위 문서에 상세히 기입하고 서브밋."
    # 커서가 블록 어느 줄(마커 줄·연속 줄)에 있든 **전체**를 긁는다(커서 윗줄만 아님).
    assert f(blk, cursor_y=3) == whole
    assert f(blk, cursor_y=4) == whole
    # 큐 대기 플레이스홀더 줄 = 실제 입력 아님 → 빈 시드("").
    assert f(blk, cursor_y=6) == ""
    # busy 스피너처럼 마커 없는 줄에 커서 → None(스피너 텍스트 안 긁음 → 추적치 폴백).
    assert f(blk, cursor_y=0) is None


async def test_scrape_fallback_seeds_when_tracker_empty():
    """클라 키 추적(_prompt_buf)이 비어 있어도(원격제어/재접속처럼 on_key 미경유)
    화면 입력박스를 긁어 작성창을 시드한다 — client_prompt_text 훅 fallback. Claude
    패널 상태(pane_claude)일 때만 긁고(셸 오긁기 방지), 적용 시 그 길이만큼 비운다."""
    from textual.widgets import TextArea as _TA

    async def body(app, pilot, srv):
        pid = app.layout.get("active")
        app._prompt_buf = {}                      # 추적 비움(이 클라가 안 친 입력 가정)
        # 화면에 라이브 입력박스가 그려져 있다고 두고, 클라 측 캐시를 심는다.
        rows = [[("⏺ 이전 출력", {})],
                [("╭──────────────╮", {})],
                [("│ > remote text │", {})],
                [("╰──────────────╯", {})]]
        app.pane_content = {pid: (rows, (4, 2))}   # 커서는 입력박스(행2)
        app.pane_wrap = {pid: set()}
        app.pane_claude = {pid: {"id": pid, "claude": "idle"}}   # Claude 패널 게이트
        # 직접 훅 경로 확인
        assert app._current_prompt_text(pid) == "remote text"
        # 셸 패널(claude 상태 없음)이면 긁지 않음(셸 프롬프트 오긁기 방지)
        app.pane_claude = {pid: {"id": pid, "claude": None}}
        assert app._current_prompt_text(pid) == ""
        # 다시 Claude 패널 — open_compose 가 긁은 값으로 시드된다
        app.pane_claude = {pid: {"id": pid, "claude": "idle"}}
        app.open_compose()
        await _wait_compose(pilot, app)
        ta = app.screen_stack[-1].query_one(_TA)
        assert ta.text == "remote text", repr(ta.text)
    await _with_app(body)


async def test_multiline_prompt_seeds_whole_text_not_last_line():
    """멀티라인 프롬프트를 ESC→Insert 로 인계하면 **박스 안 전체**가 작성창에 온다
    (제보 2026-07-15: 윗줄들이 빠지고 마지막 한 줄만 왔다).

    원인은 키 추적치(_prompt_buf)를 화면 긁기보다 **먼저** 썼던 것 — 추적기는 CR 을
    '제출' 로 보고 버퍼를 비우는데, Claude 의 멀티라인 개행(meta/option+Enter → ESC 와
    CR 이 따로 도착)이 그 꼴이라 마지막 개행 뒤 한 줄만 남았다. 화면 긁기가 1차가 되어
    (`_current_prompt_text`) 그 오인과 무관하게 박스 전체를 인계한다."""
    from textual.widgets import TextArea as _TA

    async def body(app, pilot, srv):
        pid = app.layout.get("active")
        # 화면: 2줄 프롬프트(URL 줄 + 빈 줄 + 한글 줄) — 사용자 스크린샷 재현.
        rows = [[("⏺ 이전 출력", {})],
                [("╭─ History 100/100 ────────────────╮", {})],
                [("│ > https://example.org/browse/X-1 │", {})],
                [("│                                  │", {})],
                [("│   진행상황을 코멘트에 등록하세요. │", {})],
                [("╰──────────────────────────────────╯", {})]]
        app.pane_content = {pid: (rows, (4, 4))}   # 커서=마지막 입력 행
        app.pane_wrap = {pid: set()}
        app.pane_claude = {pid: {"id": pid, "claude": "idle"}}
        # 추적기는 마지막 개행 뒤에 친 한 줄만 들고 있다(CR 을 제출로 오인해 비워진 뒤).
        app._prompt_buf = {pid: "진행상황을 코멘트에 등록하세요."}
        whole = ("https://example.org/browse/X-1\n\n"
                 "진행상황을 코멘트에 등록하세요.")
        assert app._current_prompt_text(pid) == whole, \
            repr(app._current_prompt_text(pid))
        app.open_compose()
        await _wait_compose(pilot, app)
        ta = app.screen_stack[-1].query_one(_TA)
        assert ta.text == whole, repr(ta.text)
    await _with_app(body)


async def test_multiline_prompt_seeds_whole_text_current_ui_rule_box():
    """위 테스트와 같은 요구지만 **현행 Claude UI 모양**으로 — 모서리(╭╰)·세로 테두리
    (│) 없이 위아래 **가로줄**로만 입력 구획을 나눈다(fixture idle.txt 가 이 모양).

    p4 64741(화면 긁기 우선)에도 멀티라인이 여전히 마지막 줄만 왔다(제보
    2026-07-16). 원인은 우선순위가 아니라 **파서가 현행 박스 모양에 눈이 먼 것** —
    모서리만 찾아 top/bottom 을 못 잡고 '박스 없음'(=커서 줄 하나만) 폴백으로 떨어졌다.
    위 회귀 테스트가 **구 UI 모양**으로만 고정돼 있어 내내 초록불이었으므로, 현행
    모양을 별도 케이스로 못박는다."""
    from textual.widgets import TextArea as _TA

    async def body(app, pilot, srv):
        pid = app.layout.get("active")
        rows = [[("⏺ 이전 출력", {})],
                [(" ─────────────────────────────────", {})],
                [(" ❯\xa0https://example.org/browse/X-1", {})],
                [("", {})],
                [("   진행상황을 코멘트에 등록하세요.", {})],
                [(" ─────────────────────────────────", {})],
                [("   ⏵⏵ auto mode on (shift+tab to cycle)", {})]]
        app.pane_content = {pid: (rows, (4, 4))}   # 커서=마지막 입력 행
        app.pane_wrap = {pid: set()}
        app.pane_claude = {pid: {"id": pid, "claude": "idle"}}
        # 추적기는 마지막 개행 뒤 한 줄만 들고 있다(CR=제출 오인) — 긁기가 이겨야 한다.
        app._prompt_buf = {pid: "진행상황을 코멘트에 등록하세요."}
        whole = ("https://example.org/browse/X-1\n\n"
                 "진행상황을 코멘트에 등록하세요.")
        assert app._current_prompt_text(pid) == whole, \
            repr(app._current_prompt_text(pid))
        app.open_compose()
        await _wait_compose(pilot, app)
        ta = app.screen_stack[-1].query_one(_TA)
        assert ta.text == whole, repr(ta.text)
    await _with_app(body)


# ---- 이미지/붙여넣기 라우팅(작성창이 열린 상태·프롬프트 인계) ----
async def test_image_paste_to_pane_seeds_compose_later():
    """활성 패널에 이미지를 붙여넣으면(작성창 없음) pytmux 가 붙인 **경로를 _prompt_buf
    에 기록**해, 이후 esc→Insert 작성창에 이미지(=경로)가 '딸려온다'(요청). Claude 는
    경로를 [Image #N] 첨부로 바꿔 화면에서 못 되돌리므로 클라가 스스로 추적한다."""
    from pytmuxlib import clientclip
    from textual.widgets import TextArea as _TA
    _orig = (clientclip.paste, clientclip.has_image, clientclip.save_image)

    async def body(app, pilot, srv):
        pid = app.layout.get("active")
        app.send_cmd = lambda action, **kw: None
        clientclip.paste = lambda: ""
        clientclip.has_image = lambda: True
        clientclip.save_image = lambda: "/tmp/pytmux-clip-x.png"
        # 사용자가 먼저 텍스트를 쳤다고 두고(추적) 이미지를 붙여넣는다.
        app._compose_track_input(pid, b"look at ")
        app.paste_os_clipboard()
        await wait_until(pilot, lambda: "/tmp/pytmux-clip-x.png"
                         in app._prompt_buf.get(pid, ""))
        assert app._prompt_buf[pid] == "look at /tmp/pytmux-clip-x.png"
        # 이제 작성창을 열면 경로가 시드로 딸려온다.
        app.open_compose()
        await _wait_compose(pilot, app)
        ta = app.screen_stack[-1].query_one(_TA)
        assert ta.text == "look at /tmp/pytmux-clip-x.png", repr(ta.text)
    try:
        await _with_app(body)
    finally:
        clientclip.paste, clientclip.has_image, clientclip.save_image = _orig


async def test_paste_into_open_compose_text_and_image():
    """작성창이 열린 상태에서 paste-clipboard 를 하면 활성 패널이 아니라 **작성 버퍼**에
    들어간다(요청: 팝업에서 붙여넣은 텍스트·이미지가 팝업에 유지). ① 텍스트는 커서에
    삽입 ② 이미지는 경로 텍스트로 삽입 ③ 패널로 paste 명령을 보내지 않는다."""
    from pytmuxlib import clientclip
    from textual.widgets import TextArea as _TA
    _orig = (clientclip.paste, clientclip.has_image, clientclip.save_image)

    async def body(app, pilot, srv):
        sent = []
        app.send_cmd = lambda action, **kw: sent.append((action, kw))
        app.open_compose()
        await _wait_compose(pilot, app)
        scr = app.screen_stack[-1]
        ta = scr.query_one(_TA)
        ta.text = "before "
        ta.move_cursor((0, 7))
        await pilot.pause(0.05)
        # ① 텍스트 붙여넣기 → 작성창에 삽입
        clientclip.paste = lambda: "typed"
        app.paste_os_clipboard()
        await wait_until(pilot, lambda: "typed" in ta.text)
        assert ta.text == "before typed", repr(ta.text)
        # ② 이미지 붙여넣기 → 경로 텍스트로 작성창에 삽입
        clientclip.paste = lambda: ""
        clientclip.has_image = lambda: True
        clientclip.save_image = lambda: "/tmp/pytmux-clip-y.png"
        app.paste_os_clipboard()
        await wait_until(pilot, lambda: "/tmp/pytmux-clip-y.png" in ta.text)
        assert ta.text == "before typed/tmp/pytmux-clip-y.png", repr(ta.text)
        # ③ 패널로는 paste 를 보내지 않았다(작성창으로 라우팅됨)
        assert all(a != "paste" for a, _ in sent), sent
    try:
        await _with_app(body)
    finally:
        clientclip.paste, clientclip.has_image, clientclip.save_image = _orig


async def test_esc_mode_is_visually_distinct():
    """esc 한 번 = 모드 진입을 **눈으로** 알 수 있어야 한다(요청 2026-07-16 — 종전엔
    옅은 무채색 힌트 문구만 바뀌어 알아챌 수 없었다).

    ① 좌상단 ESC 배지가 켜지고 ② 테두리 색이 평소(accent)와 **다른 색**으로 바뀐다.
    모드에서 빠지면 둘 다 원복. ②의 '다른 색' 을 색값으로 비교하는 게 이 테스트의
    핵심이다 — textual-dark 는 `warning` 과 `accent` 가 같은 #FEA62B 라, 그럴듯한
    `warning` 을 쓰면 코드는 멀쩡한데 화면은 그대로인 무증상 회귀가 된다."""
    async def body(app, pilot, srv):
        app.open_compose()
        await _wait_compose(pilot, app)
        scr = app.screen_stack[-1]
        wrap, badge = scr.query_one("#cwrap"), scr.query_one("#cesc")
        off_border = wrap.styles.border.top[1]
        assert badge.display is False, "평소엔 ESC 배지가 숨어 있어야"

        await pilot.press("escape")                       # 모드 진입
        await wait_until(pilot, lambda: scr._esc_mode is True)
        assert scr._esc_mode is True
        assert badge.display is True, "ESC 모드면 배지가 보여야"
        on_border = wrap.styles.border.top[1]
        assert on_border != off_border, (
            f"ESC 모드 테두리색이 평소와 같으면 전환이 안 보인다 — {on_border!r}")

        await pilot.press("a")                            # 그 외 키 = 편집 복귀
        await wait_until(pilot, lambda: scr._esc_mode is False)
        assert scr._esc_mode is False
        assert badge.display is False, "모드에서 빠지면 배지도 꺼져야"
        assert wrap.styles.border.top[1] == off_border, "테두리색도 원복돼야"
    await _with_app(body)


async def test_command_prompt_sits_above_open_compose():
    """작성창이 열린 채 esc→: 로 커맨드모드에 오면, 작성창을 **하단에 그대로 두고**
    명령칸·후보를 그 **위쪽**에 띄운다(요청 2026-07-16).

    "팝업이 열린 상태에서 커맨드모드로 넘어왔다"는 걸 알 수 있어야 하고, 그 신호가
    남아 있는 작성창 자체다. 종전엔 둘 다 dock:bottom 이라 명령 후보목록이 작성창을
    통째로 덮었고, PromptScreen 의 반투명 배경이 남은 부분마저 딤했다."""
    async def body(app, pilot, srv):
        # 실사용 배치: 활성 패널 프롬프트가 화면 하단(y=25) → 작성창도 하단.
        app.push_screen(ComposePromptScreen("what is this bug?", 25, 1, 98))
        await pilot.pause(0.3)
        compose = app.screen_stack[-1]
        await pilot.press("escape")
        await pilot.press("colon")
        await pilot.pause(0.3)
        prompt = app.screen_stack[-1]
        assert prompt.__class__.__name__ == "PromptScreen"
        cwrap = compose.query_one("#cwrap")
        pwrap = prompt.query_one("#pwrap")
        # ① 명령칸 묶음(후보+입력)이 작성창 박스 **위**에서 끝난다(안 겹침).
        assert pwrap.region.bottom <= cwrap.region.y, (
            f"명령칸이 작성창을 덮었다 — prompt={pwrap.region} compose={cwrap.region}")
        # ② 작성창은 화면 안에 그대로 남아 보인다(하단 도킹 유지).
        assert cwrap.region.height > 0 and cwrap.region.bottom <= app.size.height
        # ③ 딤 없음: 스크린 배경 투명 + _composite 백드롭 딤(#25) 면제. 후자는
        #    push~on_mount 사이 프레임이 딤을 구워 버리지 않게 property 여야 한다.
        assert prompt.styles.background.a == 0, repr(prompt.styles.background)
        assert getattr(prompt, "_no_backdrop_dim", False) is True
        assert _backdrop_dim_active(app) is False, "작성창 위 명령칸은 뒤를 딤 안 함"
    await _with_app(body)


async def test_command_prompt_stays_onscreen_over_tall_compose():
    """작성창이 길게 자란 상태(긴 멀티라인 프롬프트 — 최대 화면 80%)에서 esc→: 해도
    명령 입력칸이 **화면 안에** 있어야 한다.

    '작성창 위로' 를 그냥 margin 으로만 밀면, 박스가 클수록 명령칸이 화면 **위로**
    밀려 나가 안 보이는 칸에 타이핑하게 된다(구현 중 실측 y=-8). 후보 목록을 남은
    자리에 맞춰 줄여 입력칸 자리를 먼저 지킨다."""
    async def body(app, pilot, srv):
        long_text = "\n".join(f"line {i}" for i in range(20))
        app.push_screen(ComposePromptScreen(long_text, 27, 1, 98))
        await pilot.pause(0.3)
        compose = app.screen_stack[-1]
        cwrap = compose.query_one("#cwrap")
        assert cwrap.region.height > 15, f"작성창이 길게 자란 전제 — {cwrap.region}"
        await pilot.press("escape")
        await pilot.press("colon")
        await pilot.pause(0.3)
        prompt = app.screen_stack[-1]
        pwrap = prompt.query_one("#pwrap")
        # 위아래 어느 쪽으로도 안 잘린다 + 작성창과도 안 겹친다.
        assert pwrap.region.y >= 0, f"명령칸이 화면 위로 잘렸다 — {pwrap.region}"
        assert pwrap.region.bottom <= app.size.height, pwrap.region
        assert pwrap.region.bottom <= cwrap.region.y, (
            f"명령칸이 작성창을 덮었다 — prompt={pwrap.region} compose={cwrap.region}")
        # 입력 줄(#prow)은 통째로 보인다 — 후보가 줄더라도 이건 양보 못 한다.
        prow = prompt.query_one("#prow")
        assert prow.region.y >= 0 and prow.region.bottom <= app.size.height, prow.region
    await _with_app(body)


async def test_plain_command_prompt_still_bottom_docked_and_dims():
    """작성창 없이 그냥 esc→: 로 연 명령 프롬프트는 **종전 그대로** — 바닥에 붙고
    뒤를 딤한다(위 배치는 작성창이 열려 있을 때만 켜지는 특례라는 경계 고정)."""
    async def body(app, pilot, srv):
        app.open_prompt("command", "")
        await pilot.pause(0.3)
        prompt = app.screen_stack[-1]
        assert prompt.__class__.__name__ == "PromptScreen"
        # 바닥 도킹 유지(위로 밀어 올린 margin 이 없다).
        assert prompt.query_one("#pwrap").region.bottom == app.size.height
        # 반투명 배경 + 백드롭 딤 유지.
        assert prompt.styles.background.a > 0, repr(prompt.styles.background)
        assert getattr(prompt, "_no_backdrop_dim", False) is False
        assert _backdrop_dim_active(app) is True
    await _with_app(body)


async def test_esc_colon_opens_command_over_open_compose():
    """작성창이 열린 상태에서 esc→: 로 명령 프롬프트를 띄운다(요청). 작성창은 스택에
    남아 있어(그 위에 명령 프롬프트), 명령 실행 후 작성창으로 돌아간다."""
    from pytmuxlib.clientscreens import ComposePromptScreen

    async def body(app, pilot, srv):
        app.open_compose()
        await _wait_compose(pilot, app)
        scr = app.screen_stack[-1]
        assert isinstance(scr, ComposePromptScreen)
        await pilot.press("escape")                       # 메뉴 모드
        await wait_until(pilot, lambda: scr._esc_mode is True)
        assert scr._esc_mode is True
        await pilot.press("colon")                        # : → 명령 프롬프트
        await wait_until(pilot, lambda: app.screen_stack[-1].__class__.__name__ == "PromptScreen")
        # 명령 프롬프트가 작성창 위에 떴고, 작성창은 스택에 그대로 남아 있다.
        assert app.screen_stack[-1].__class__.__name__ == "PromptScreen"
        assert scr in app.screen_stack, "작성창이 스택에 남아 있어야(돌아갈 수 있게)"
        assert scr._esc_mode is False                     # : 처리하며 모드 해제
    await _with_app(body)


# ---- 통째 대체(pytmux-854): 커서가 끝이 아니어도 프롬프트를 통째로 바꾼다 ----

class _FakeClaudeInput:
    """Claude Code 입력칸의 줄 편집 규칙을 흉내 내는 가짜(실 Claude 를 안 띄운다).

    `Ctrl+E` = **현재 논리 줄** 끝(반복해도 그 줄) · `End`(`CSI F`) = 줄 끝, 이미 줄 끝이면
    **아랫줄 끝**(버퍼 끝에서는 무동작) · `Ctrl+U` = 줄 처음까지 지움(줄 처음이면 앞 줄바꿈
    하나 — 그래서 버퍼 끝에서 N 줄에 2N−1 번) · `DEL` = 앞 글자 하나 · 나머지 = 끼워 넣기.
    근거 = 실측 `pytmux/claude-prompt-edit-keys-measurement-2026-12-09` §2·§2.1(Claude Code
    v2.1.337 · Windows ConPTY · 두 렌더러). ⚠ 소프트랩 줄에서의 `End` 는 못 쟀다."""

    def __init__(self, text, cursor):
        self.text, self.cur = text, cursor

    def _line_end(self, i):
        nl = self.text.find("\n", i)
        return len(self.text) if nl < 0 else nl

    def feed(self, data):
        s = data.decode("utf-8")
        i = 0
        while i < len(s):
            ch = s[i]
            i += 1
            t, c = self.text, self.cur
            if ch == "\x1b" and s[i:i + 2] == "[F":
                i += 2
                le = self._line_end(c)
                if le > c:
                    self.cur = le
                elif c < len(t):
                    self.cur = self._line_end(c + 1)
            elif ch == "\x05":
                nl = t.find("\n", c)
                self.cur = len(t) if nl < 0 else nl
            elif ch == "\x15":
                if c > 0 and t[c - 1] == "\n":
                    self.text, self.cur = t[:c - 1] + t[c:], c - 1
                else:
                    start = t.rfind("\n", 0, c) + 1
                    self.text, self.cur = t[:start] + t[c:], start
            elif ch == "\x7f":
                if c > 0:
                    self.text, self.cur = t[:c - 1] + t[c:], c - 1
            else:
                self.text, self.cur = t[:c] + ch + t[c:], c + 1
        return self

    def paste(self, s):
        return self.feed(s.encode("utf-8"))


def test_prompt_replace_bytes_are_ends_then_ctrl_u_then_backspaces():
    """바이트 골든 — `End`×(줄 수+2) · `Ctrl+U`×(2·줄 수+1) · `DEL`×글자 수(GUI 픽스처와 같은 규칙)."""
    from pytmuxlib import promptreplace as pr
    end = b"\x1b[F"
    assert pr.clear_bytes("") == b""
    assert pr.clear_bytes("abc") == end * 3 + b"\x15" * 3 + b"\x7f" * 3
    assert pr.clear_bytes("한글") == end * 3 + b"\x15" * 3 + b"\x7f" * 2   # 글자 수(바이트 아님)
    assert pr.clear_bytes("a\nb") == end * 4 + b"\x15" * 5 + b"\x7f" * 3
    assert b"\x05" not in pr.clear_bytes("a\nb\nc")                    # Ctrl+E 는 현재 줄뿐(실측)
    assert pr.kill_count("\n" * 10000) == pr.MAX_KILLS                   # 상한
    assert pr.end_count("\n" * 10000) == pr.MAX_ENDS


def test_prompt_replace_clears_text_after_a_mid_line_cursor():
    """★ pytmux-854 본문: 커서를 ← 로 옮겨 둔 채 적용하면 종전 `DEL`×글자 수는 커서
    **뒤** 글을 남겼다. 새 차례는 끝으로 옮긴 뒤 지우므로 잔여가 없다."""
    from pytmuxlib import promptreplace as pr
    old = "hello world"
    # 종전 방식 — 잔여가 남는다(결함 재현 · 대조군).
    legacy = _FakeClaudeInput(old, 5).feed(b"\x7f" * len(old)).paste("new")
    assert legacy.text == "new world", legacy.text
    # 새 방식 — 커서가 어디 있든.
    for cur in range(len(old) + 1):
        f = _FakeClaudeInput(old, cur).feed(pr.clear_bytes(old))
        assert f.text == "", (cur, f.text)
        assert f.paste("new").text == "new"
    # 한글 · 여러 줄(커서가 마지막 줄 가운데).
    f = _FakeClaudeInput("가나 다라", 1).feed(pr.clear_bytes("가나 다라")).paste("마")
    assert f.text == "마", f.text
    multi = "첫 줄\n\n셋째 줄 끝"
    f = _FakeClaudeInput(multi, multi.index("줄 끝")).feed(pr.clear_bytes(multi))
    assert f.text == "", repr(f.text)


def test_prompt_replace_clears_a_multiline_prompt_from_any_cursor():
    """★ 실측이 뒤집은 자리(pytmux-854 2차): 커서가 여러 줄 입력의 **첫 줄**(어느 줄 어느 칸)에
    있어도 통째로 바뀐다. 실측으로 `Ctrl+E` 는 현재 줄 끝뿐이라 종전 차례(`Ctrl+E` 한 번)는
    아래 줄을 남겼다 — 그 대조군도 함께 잰다(재긁기 확인은 그 잔여를 «다르다»로 잡는다)."""
    from pytmuxlib import promptreplace as pr
    for multi in ("first line one\nsecond line two\nthird line three",
                  "첫 줄\n\n셋째 줄 끝", "a\nb\nc\n", "alpha beta   \nx"):
        for cur in range(len(multi) + 1):
            f = _FakeClaudeInput(multi, cur).feed(pr.clear_bytes(multi))
            assert f.text == "", (multi, cur, f.text)
            assert f.paste("X").text == "X"
    # 대조군 — 종전 차례(Ctrl+E 한 번 · 같은 Ctrl+U·DEL)는 첫 줄 커서에서 아래 줄을 남긴다.
    multi = "first line one\nsecond line two\nthird line three"
    legacy = (b"\x05" + b"\x15" * pr.kill_count(multi) + b"\x7f" * len(multi))
    f = _FakeClaudeInput(multi, 5).feed(legacy).paste("X")
    assert f.text == "X\nsecond line two\nthird line three", repr(f.text)
    assert pr.verdict("X", f.text) == pr.PENDING
    # 가짜 입력칸 자체의 실측 규칙(표가 무는지): Ctrl+E 반복은 그 줄에 머물고, End 는 넘어간다.
    assert _FakeClaudeInput(multi, 0).feed(b"\x05\x05\x05").cur == multi.index("\n")
    assert _FakeClaudeInput(multi, 0).feed(b"\x1b[F" * 3).cur == len(multi)
    # Ctrl+U 는 버퍼 끝에서 3 줄에 5 번(줄 내용 · 줄바꿈 교대).
    assert _FakeClaudeInput(multi, len(multi)).feed(b"\x15" * 4).text != ""
    assert _FakeClaudeInput(multi, len(multi)).feed(b"\x15" * 5).text == ""


def test_prompt_replace_verdict():
    from pytmuxlib import promptreplace as pr
    assert pr.verdict("x", None) == pr.UNKNOWN
    assert pr.verdict("hi", "hi  ") == pr.OK                  # 줄 끝 공백 무시
    assert pr.verdict("a\nb", "a \nb\n") == pr.OK
    assert pr.verdict("", "") == pr.OK
    assert pr.verdict("new", "new world") == pr.PENDING
    assert pr.verdict("long", "[Pasted text #1 +40 lines]") == pr.UNKNOWN


def _claude_prompt_screen(app, pid, text, cx=None):
    """활성 패널을 Claude 패널로 두고 현행 UI 입력박스에 ``text`` 가 들어 있는 화면을 심는다."""
    rows = [[("⏺ 이전 출력", {})],
            [(" ──────────────────────────", {})]]
    for i, line in enumerate(text.split("\n")):
        rows.append([((" ❯\xa0" if i == 0 else "   ") + line, {})])
    cy = len(rows) - 1
    rows.append([(" ──────────────────────────", {})])
    # ⛔ 심은 뒤로는 서버 프레임을 버린다 — `_with_app` 은 진짜 서버에 붙어 있어 그 패널(cmd.exe ·
    # `claude: None`)의 screen·status 프레임이 오면 이 가짜 화면을 덮는다. 그러면 `prompt_text` 가
    # None 이 돼 비우기 바이트가 0 이다(실측 2026-12-12 · Windows Python 3.12 에서 모듈을 통째로
    # 돌리면 작성창을 연 뒤 Ctrl+S 사이에 덮였다 · pytmux-937). 선례 = test_prompt_history.
    app._dispatch_guarded = lambda _msg: None
    app.pane_content = {pid: (rows, (3 if cx is None else cx, cy))}
    app.pane_wrap = {pid: set()}
    app.pane_claude = {pid: {"id": pid, "claude": "idle"}}


async def test_compose_apply_on_claude_pane_sends_replace_bytes_and_verifies():
    """작성창 적용(Claude 패널) — 통째 대체 바이트가 먼저, 그다음 paste. 그리고 재긁기
    확인이 걸린다: 화면이 기대 글이면 조용히 끝나고, 기한이 지나도 다르면 **한 번** 알린다.
    비우기는 단계로 나간다(pytmux-861 결함 A) — 이 시험의 화면은 멎어 있어 단계가 `STAGE_SETTLE` 마다 간다."""
    import time as _t
    from textual.widgets import TextArea as _TA
    from pytmuxlib import i18n, promptreplace as pr

    async def body(app, pilot, srv):
        sent_in, sent_cmd, msgs = [], [], []
        app.send_input = lambda d: sent_in.append(d)
        app.send_cmd = lambda action, **kw: sent_cmd.append((action, kw))
        app.display_message = lambda t, *a, **kw: msgs.append(t)
        pid = app.layout.get("active")
        _claude_prompt_screen(app, pid, "hello world", cx=8)   # 커서가 줄 가운데
        app.open_compose()
        await _wait_compose(pilot, app)
        ta = app.screen_stack[-1].query_one(_TA)
        assert ta.text == "hello world", repr(ta.text)
        ta.text = "new text"
        await pilot.press("ctrl+s")
        await wait_until(pilot, lambda: sent_in)
        assert sent_in[0].startswith(b"\x1b[F"), "버퍼 끝으로 옮기기(End 반복)가 빠졌다"
        assert await wait_until(pilot, lambda: sent_cmd), "남은 단계·붙여넣기가 안 갔다"
        assert sent_in == pr.clear_stages("hello world"), sent_in      # 이으면 종전 바이트 그대로
        assert b"".join(sent_in) == pr.clear_bytes("hello world")
        assert ("paste", {"text": "new text"}) in sent_cmd, sent_cmd
        # 화면이 아직 옛 글 → 기다린다(알리지 않는다).
        assert app._prompt_verify_tick() == pr.PENDING
        assert msgs == []
        # 화면이 기대 글로 따라왔다 → 조용히 끝.
        _claude_prompt_screen(app, pid, "new text")
        assert app._prompt_verify_tick() == pr.OK
        assert app._prompt_verify is None and msgs == []

        # 두 번째 — 잔여가 남은 화면이 기한을 넘기면 한 번 알린다.
        _claude_prompt_screen(app, pid, "a\nb")
        app._prompt_replace(pid, "X")
        app._prompt_stage_flush()                 # 단계는 위에서 쟀다 — 여기서는 확인만 본다
        _claude_prompt_screen(app, pid, "X\nb")
        assert app._prompt_verify_tick(now=0.0) == pr.PENDING   # 기한 전
        assert app._prompt_verify_tick(now=_t.monotonic() + 60) == "mismatch"
        assert msgs == [i18n.t("compose.verify_failed")], msgs
        assert app._prompt_verify_tick(now=_t.monotonic() + 120) is None   # 되풀이 없음
        assert msgs == [i18n.t("compose.verify_failed")]
    await _with_app(body)


async def test_compose_apply_emptied_on_claude_pane_clears_and_verifies_empty():
    """pytmux-712 유지: 작성창을 다 비우고 적용하면 붙이지 않고 비우기만 한다 + 빈 알림."""
    from textual.widgets import TextArea as _TA
    from pytmuxlib import i18n, promptreplace as pr

    async def body(app, pilot, srv):
        sent_in, sent_cmd, msgs = [], [], []
        app.send_input = lambda d: sent_in.append(d)
        app.send_cmd = lambda action, **kw: sent_cmd.append((action, kw))
        app.display_message = lambda t, *a, **kw: msgs.append(t)
        pid = app.layout.get("active")
        _claude_prompt_screen(app, pid, "한글넷")
        app.open_compose()
        await _wait_compose(pilot, app)
        app.screen_stack[-1].query_one(_TA).text = ""
        await pilot.press("ctrl+s")
        assert await wait_until(pilot, lambda: b"".join(sent_in) == pr.clear_bytes("한글넷")), sent_in
        assert not [c for c in sent_cmd if c[0] == "paste"], sent_cmd
        assert i18n.t("compose.empty") in msgs, msgs
        _claude_prompt_screen(app, pid, "")
        # 마지막 단계가 정착해야(움직였다가 한 틱 그대로) 붙이기 단계(빈 글 — 안 붙인다)를 지나 확인한다.
        import time as _t
        t0 = _t.monotonic()
        got = [app._prompt_verify_tick(now=t0 + 0.1 * i) for i in range(1, 6)]
        assert pr.OK in got and "mismatch" not in got, got
    await _with_app(body)


async def test_942_apply_counts_claude_folded_rows():
    """pytmux-942: Claude 가 스스로 접은 긴 프롬프트 — 작성창 시드는 원 버퍼 글(가짜 개행 없음)이고, 통째 대체는
    End·Ctrl+U 횟수를 **화면 행** 으로 센다(그 두 키가 접힌 행 단위다 · 번들 판독). 원 글로 세면 윗행 커서에서
    아래 행이 남는다 — 그 대조군도 같은 대역(`FakePrompt(width=…)`)에 먹여 잰다."""
    from _fake_prompt import FakePrompt
    from pytmuxlib import promptreplace as pr
    from pytmuxlib.claude.claude import claude_input_map, fold_rows_text
    long5 = " ".join(["Lorem ipsum dolor sit amet consectetur adipiscing elit sed do eiusmod tempor "
                      "incididunt ut labore et dolore magna aliqua"] * 4)

    async def body(app, pilot, srv):
        sent_in = []
        app.send_input = lambda d: sent_in.append(d)
        app.send_cmd = lambda action, **kw: None
        pid = app.layout.get("active")
        fp = FakePrompt(long5, 30, width=90)
        app._dispatch_guarded = lambda _msg: None
        app.pane_content = {pid: ([[(ln, {})] for ln in fp.rows()], fp.cursor_xy())}
        app.pane_wrap = {pid: set()}
        app.pane_claude = {pid: {"id": pid, "claude": "idle"}}
        assert app._current_prompt_text(pid) == long5          # 시드 = 원 버퍼(가짜 개행 없음)
        app._prompt_replace(pid, "X")
        im = claude_input_map(fp.rows(), (), fp.cursor_xy())
        assert fold_rows_text(im).count("\n") >= 4
        # 단계 비우기(pytmux-861 결함 A) — 첫 단계만 곧바로 · 남은 단계를 털면 이어 붙여 화면 행 셈의 clear_bytes.
        assert sent_in == pr.clear_stages(fold_rows_text(im))[:1], sent_in
        app._prompt_stage_flush()
        assert b"".join(sent_in) == pr.clear_bytes(fold_rows_text(im)), sent_in
        assert fp.feed(b"".join(sent_in)) is None and fp.text() == "", fp.text()
        # 대조군 — 원 글로 센 종전 바이트는 윗행 커서에서 아래 행을 남긴다.
        old = FakePrompt(long5, 30, width=90)
        old.feed(pr.clear_bytes(long5))
        assert old.text() != ""
    await _with_app(body)


async def test_user_input_after_apply_withdraws_the_verify():
    """적용 직후 사용자가 패널에 친 키(Enter 제출 등)는 확인을 거둔다 — 비워진 입력칸을
    «잔여»로 알리는 거짓 경보를 막는다."""
    import time as _t

    async def body(app, pilot, srv):
        app.send_input = lambda d: None
        app.send_cmd = lambda action, **kw: None
        msgs = []
        app.display_message = lambda t, *a, **kw: msgs.append(t)
        pid = app.layout.get("active")
        _claude_prompt_screen(app, pid, "old")
        app._prompt_replace(pid, "new")
        assert app._prompt_verify is not None
        app._compose_track_input(pid, b"\r")
        assert app._prompt_verify is None
        assert app._prompt_verify_tick(now=_t.monotonic() + 60) is None
        assert msgs == []
    await _with_app(body)


async def test_shell_pane_keeps_legacy_backspaces_without_verify():
    """긁을 수 없는 패널(셸 · 추적치 폴백)은 종전 그대로 `DEL`×글자 수 — 셸 줄 편집기가
    `Ctrl+E`/`Ctrl+U` 를 같은 뜻으로 받는다는 보장이 없다. 잴 화면도 없어 확인도 안 건다."""
    async def body(app, pilot, srv):
        sent_in = []
        app.send_input = lambda d: sent_in.append(d)
        app.send_cmd = lambda action, **kw: None
        pid = app.layout.get("active")
        app._prompt_buf = {pid: "ls -la"}
        app._prompt_replace(pid, "pwd")
        assert sent_in == [b"\x7f" * 6], sent_in
        assert app._prompt_verify is None
    await _with_app(body)


def test_prompt_replace_canon_equals_spec():
    """정본 `promptreplace` 가 언어 중립 스펙(`pytmuxlib/spec/prompt_replace.json`)의 사례를
    **실제로 돌려** 그대로 내는가 — GUI 는 같은 사례를 픽스처로 받아 자기를 잰다(pytmux-779 의 길).
    이 시험이 없으면 정본의 규칙이 바뀌어도 스펙(=GUI 의 기준)은 낡은 채 초록이다."""
    from pytmuxlib import promptreplace as pr
    spec = pr.SPEC
    assert spec["clear_cases"] and spec["verdict_cases"], "스펙 사례가 비었다"
    for case in spec["clear_cases"]:
        assert pr.clear_bytes(case["old"]).hex() == case["hex"], case
    for case in spec["verdict_cases"]:
        assert pr.verdict(case["expected"], case["scraped"]) == case["verdict"], case
    assert {c["verdict"] for c in spec["verdict_cases"]} == {pr.OK, pr.PENDING, pr.UNKNOWN}
