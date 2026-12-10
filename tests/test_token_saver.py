"""Claude 토큰 추적/자동재개 보조 테스트.

- M8 골든 픽스처(tests/fixtures/claude/*.txt)로 claude.py 휴리스틱 회귀 고정.
- M9 claude_context_pct 잔량% 파서.
- 자동재개 예약 취소·카운트다운.
- 그림자 /usage 갱신(커밋 디바운스·한도 부근 단축).
- 설정 setter opts.json 영속.
"""
import json
import os

import harness  # noqa: F401  (경로 설정)
from harness import server_only, teardown
from pytmuxlib.claude.claude import (claude_context_pct, claude_feedback_prompt,
                              claude_model, claude_state, claude_usage)

FIXDIR = os.path.join(os.path.dirname(__file__), "fixtures", "claude")


def _fix(name):
    with open(os.path.join(FIXDIR, name), encoding="utf-8") as f:
        return f.read()


# ---- M9: claude_context_pct ----
async def test_claude_context_pct():
    f = claude_context_pct
    assert f("context left 12%") == 12
    assert f("8% until auto-compact") == 8
    assert f("auto-compact at 5%") == 5
    assert f("context remaining 0%") == 0
    # 신형 "N% context used" 는 사용량 → 잔량으로 뒤집어 반환(100-used).
    assert f("98% context used") == 2
    assert f("2% context used") == 98
    assert f("no context info here") is None
    assert f("45k tokens used") is None       # 토큰 누계는 잔량 아님
    assert f("context remaining 150%") is None  # 0~100 밖은 무시(오검출 방어)


# ---- M8: 골든 픽스처 회귀 고정 ----
async def test_golden_fixtures():
    """골든 픽스처가 기대 상태/사용량/잔량%/모델을 낸다(claude.py 회귀 고정).
    busy/idle/badge_1m/ctx_low 는 실 캡처 보강분(README), 나머지는 합성."""
    assert claude_state(_fix("limit.txt")) == "limit"
    # §3.2: 사용률 경고 화면(used 93% … limit)은 차단이 아니라 idle(footer 있음).
    assert claude_state(_fix("limit_warn.txt")) == "idle"
    assert claude_state(_fix("busy.txt")) == "busy"
    assert claude_state(_fix("idle.txt")) == "idle"
    assert claude_state(_fix("ctx_low.txt")) == "idle"
    assert claude_state(_fix("feedback.txt")) is None
    assert claude_feedback_prompt(_fix("feedback.txt")) is True
    assert claude_context_pct(_fix("ctx_low.txt")) == 8
    assert claude_context_pct(_fix("ctx_compact.txt")) == 12
    assert claude_context_pct(_fix("ctx_high.txt")) == 72
    # 신형 "98% context used" 푸터 = 사용량 98% → 잔량 2% + 표시 ctx:98%.
    assert claude_context_pct(_fix("ctx_used.txt")) == 2
    assert claude_usage(_fix("ctx_used.txt")) == "ctx:98%"
    assert claude_context_pct(_fix("idle.txt")) is None
    assert "1M" in (claude_usage(_fix("badge_1m.txt")) or "")
    # M14c: 실 모델 배지 'Opus 4.8 (1M context)' 에서 모델 계열·버전 추출.
    assert claude_model(_fix("badge_1m.txt")) == "opus-4.8"
    # 실 캡처(2026-06-16 코퍼스 감사, captures/playground.local): footer 인라인 한도
    # "You've used 93% of your session limit · resets 1:40pm…". 사용률 경고라 차단
    # (claude_limit)·전송에러(api_error)는 둘 다 False 여야 한다(#9 F1/F2 회귀 — 'limit'
    # 단어가 차단/에러로 오판되지 않음). (그 % 를 긁던 parse_inline_limit 는 pytmux-880 에서
    # 걷었다 — 한도 % 의 출처는 OAuth 사용량 API 하나다.)
    from pytmuxlib.claude.claude import claude_api_error
    assert claude_state(_fix("inline_limit.txt")) == "idle"   # footer 있음 = 차단 아님
    assert claude_api_error(_fix("inline_limit.txt")) is False


async def _claude_pane(srv):
    sess = srv.ensure_default_session(80, 24)
    win = sess.active_window
    p = win.active_pane
    return sess, win, p


# ---- 사용자 입력 선점 ----
class _FakePty:
    def __init__(self):
        self.writes = []

    def write(self, data):
        self.writes.append(data)


async def test_user_input_cancels_armed_retry():
    """사용자가 패널에 입력하면 무장된 전송 에러 재시도 예약이 취소된다(§5.3 선점 —
    '계속' 중복 주입 방지). _handle_input → server_input 훅 경로를 재는 호출부 단언.
    (종전에는 같은 경로의 **자동재개** 취소를 쟀다 — pytmux-526 에서 자동재개를 걷어,
    그 훅이 하는 일 중 남은 재시도 취소로 같은 배선을 잰다.)"""
    import base64
    from pytmuxlib.model import ClientConn
    srv, task, sock = await server_only()
    try:
        sess, win, p = await _claude_pane(srv)
        p._retry_handle = srv.loop.call_later(100, lambda: None)
        p._retry_pending = True
        p._retry_attempts = 3
        client = ClientConn(None)
        client.session = sess
        srv._handle_input(client, {"pane": p.id,
                                   "data": base64.b64encode(b"x").decode()})
        assert p._retry_handle is None and p._retry_pending is False
        assert p._retry_attempts == 0
        assert not hasattr(srv, "_cancel_resume"), "걷은 자동재개 경로가 되살아났다"
    finally:
        try:
            os.unlink(srv.opts_path)
        except OSError:
            pass
        await teardown(srv, task, sock)


# ---- 설정 setter opts.json 영속 ----
async def test_setters_persist_to_opts():
    srv, task, sock = await server_only()
    try:
        sess, win, p = await _claude_pane(srv)
        assert srv.set_claude_turn_warn(long_sec=900, repeat=0) == (900, 0)
        saved = json.load(open(srv.opts_path))
        # claude_long_turn_sec·claude_repeat_alert 도 plugin_opts 로 이전됨(완전분리,
        # 2026-07-07) — 코어 top-level 이 아니라 claude-code plugin_opts 에 저장된다.
        assert saved["plugin_opts"]["claude_long_turn_sec"] == 900
        assert saved["plugin_opts"]["claude_repeat_alert"] == 0
        assert "claude_long_turn_sec" not in saved   # 코어 top-level 엔 없다
        # S5 토큰 모듈화 T3: 플러그인 소유 설정은 plugin_opts 네임스페이스에 저장된다
        # (claude-code server_opts_serialize). §7-4: deprecate 된 절대 예산
        # token_budget_* 는 더 이상 저장되지 않는다(구 키는 다음 저장에서 자연 소멸).
        po = saved["plugin_opts"]
        assert "token_budget_day" not in po
        assert "token_budget_resume_gate" not in po
        # 코어 top-level 에는 token_budget_* 가 없다.
        assert "token_budget_day" not in saved
    finally:
        try:
            os.unlink(srv.opts_path)
        except OSError:
            pass
        await teardown(srv, task, sock)


# ---- §3.5 세션/계정 귀속 정확성 ----
async def test_session_seq_seeds_from_db_after_restart():
    """§3.5②: 첫 세션 부여 직전 DB max(session) 으로 시드 → 재시작 후 새 세션 id 가
    영속된 옛 세션 id 와 충돌하지 않는다(_claude_session_seq 는 부팅마다 0)."""
    from pytmuxlib import usagedb, usagelog
    srv, task, sock = await server_only()
    try:
        sess, win, p = await _claude_pane(srv)
        conn = srv._tokens_db_conn()
        # 이전 부팅이 남긴 이력: 세션 id 42 까지 썼다.
        usagedb.insert(conn, usagelog.make_record(
            1_700_000_000.0, 0, p.id, 42, "a@x.org", 100))
        assert srv._claude_session_seq == 0, "부팅 직후(코어)는 0"
        assert srv._session_seq_seeded is False
        # 첫 세션 부여 → max(42) 시드 후 +1
        srv._next_claude_session_id(p)
        assert p._claude_session_id == 43, p._claude_session_id
        assert srv._session_seq_seeded is True
        # 이후 부여는 DB 재조회 없이 메모리 카운터만 단조 증가
        srv._next_claude_session_id(p)
        assert p._claude_session_id == 44
    finally:
        await teardown(srv, task, sock)


async def test_session_seq_empty_db_starts_at_one():
    """빈 DB(또는 연결 실패)면 시드=0 → 첫 세션 id 1(기존 동작 보존)."""
    srv, task, sock = await server_only()
    try:
        sess, win, p = await _claude_pane(srv)
        srv._next_claude_session_id(p)
        assert p._claude_session_id == 1, p._claude_session_id
    finally:
        await teardown(srv, task, sock)


async def test_account_first_seen_latched_not_overwritten():
    """§3.5③: 세션에서 **처음** 검출된 계정만 래치하고, 이후 프레임에 뜬 다른(또는
    오검출) 계정 라벨로 덮지 않는다(매 프레임 last-seen → first-seen). 한 Claude
    프로세스=한 계정이므로 이미 확정된 토큰의 재귀속을 막는다."""
    srv, task, sock = await server_only()
    try:
        sess, win, p = await _claude_pane(srv)

        def scan(text):
            # 실 PTY 는 줄 끝을 CR+LF 로 낸다(onlcr). 맨 LF 는 열을 안 되돌려서
            # (pytmux-511 이 LNM 을 끈 뒤) 줄이 계단처럼 밀려 배지가 잘렸다(pytmux-513).
            p.feed(b"\x1b[2J\x1b[H" + text.replace("\n", "\r\n").encode())
            srv._scan_claude(sess, win)

        # 새 세션 진입(None→idle) + 첫 계정 라벨
        scan("first@woojinkim.org's Organization\r\n? for shortcuts")
        assert p._claude_account == "fi…@woojinkim.org", p._claude_account
        # 같은 세션에서 다른 계정 라벨이 떠도 first-seen 유지
        scan("second@other.org's Organization\r\n? for shortcuts")
        assert p._claude_account == "fi…@woojinkim.org", "first-seen 유지"
        # 세션 종료 후 새 세션이 뜨면 다시 새 계정으로 래치
        scan("nonclaude shell output\r\n$ ")           # claude None → 세션 끝
        scan("third@woojinkim.org's Organization\r\n? for shortcuts")
        assert p._claude_account == "th…@woojinkim.org", "새 세션은 재래치"
    finally:
        await teardown(srv, task, sock)


# ---- §3.7 포맷 미인식 가시화(silent failure) ----
async def test_fmt_unknown_warning_surfaces_and_clears():
    """Claude 가 실행 중(fg 명령에 'claude')인데 화면 파서가 상태를 못 읽는 상태가
    지속되면 상태줄에 '포맷 미인식' ⚠ 경고를 세우고(추적 중단 가시화), 파서가 다시
    인식하거나 Claude 가 아니면 즉시 해제한다(§3.7). throttle/임계 상수는 0 으로 패치."""
    import sys as _sys
    srv, task, sock = await server_only()
    sm = _sys.modules[srv._update_fmt_unknown.__module__]
    orig_iv, orig_sec = sm._FMT_CHECK_INTERVAL, sm._FMT_UNKNOWN_SEC
    try:
        sess, win, p = await _claude_pane(srv)
        sm._FMT_CHECK_INTERVAL = 0.0
        sm._FMT_UNKNOWN_SEC = 0.0                 # 첫 검사에서 즉시 unknown
        srv._fg_is_claude = lambda pane: True     # ground-truth: Claude 실행 중

        def scan(text):
            # 실 PTY 는 줄 끝을 CR+LF 로 낸다(onlcr). 맨 LF 는 열을 안 되돌려서
            # (pytmux-511 이 LNM 을 끈 뒤) 줄이 계단처럼 밀려 배지가 잘렸다(pytmux-513).
            p.feed(b"\x1b[2J\x1b[H" + text.replace("\n", "\r\n").encode())
            srv._scan_claude(sess, win)

        # 파서가 못 읽는 화면(claude_state None) + Claude fg → 포맷 미인식
        scan("garbled unrecognized footer xyz")
        assert p._claude is None, "파서가 상태를 못 읽음"
        assert p._fmt_unknown is True
        assert p._claude_warn and "포맷 미인식" in p._claude_warn
        # 와이어(활성 패널 경고)에도 실린다 — 클라 상태줄 ⚠ 세그먼트가 이걸 그린다.
        assert "포맷 미인식" in (srv._status_msg(sess).get("claude_warn") or "")
        # Claude 가 다시 인식되면 즉시 해제(throttle 무시)
        srv._fg_is_claude = lambda pane: True
        scan("? for shortcuts")                   # idle 로 인식
        assert p._claude == "idle"
        assert p._fmt_unknown is False
        assert p._claude_warn is None
        # 미인식 재발 후, Claude 아님(fg False)이면 해제(셸로 빠진 정상 None)
        srv._fg_is_claude = lambda pane: True
        scan("garbled again zzz")
        assert p._fmt_unknown is True
        srv._fg_is_claude = lambda pane: False
        scan("plain shell output\r\n$ ")
        assert p._fmt_unknown is False and p._claude_warn is None
    finally:
        sm._FMT_CHECK_INTERVAL, sm._FMT_UNKNOWN_SEC = orig_iv, orig_sec
        await teardown(srv, task, sock)


async def test_fmt_unknown_clears_on_static_shell_after_exit():
    """§3.7 (제보 2026-07-18 Windows): '포맷 미인식' ⚠ 가 뜬 뒤 Claude 가 종료돼
    셸이 **정적**(새 출력 없음)이면, 종전엔 dirty 게이트로 스캔이 통째로 건너뛰어져
    _update_fmt_unknown 이 다시 안 돌아 경고가 상태줄에 눌러앉았다. 이제 경고가 떠 있는
    동안 _scan_claude 의 pending 게이트가 그 패널을 계속 스캔 대상으로 잡아, **화면 재-feed
    없이** 스캔만 다시 돌려도 fg≠claude 를 관측해 해제한다."""
    import sys as _sys
    srv, task, sock = await server_only()
    sm = _sys.modules[srv._update_fmt_unknown.__module__]
    orig_iv, orig_sec = sm._FMT_CHECK_INTERVAL, sm._FMT_UNKNOWN_SEC
    try:
        sess, win, p = await _claude_pane(srv)
        sm._FMT_CHECK_INTERVAL = 0.0
        sm._FMT_UNKNOWN_SEC = 0.0
        # 미인식 화면 + Claude fg → 경고 세움(dirty feed 1회).
        srv._fg_is_claude = lambda pane: True
        p.feed(b"\x1b[2J\x1b[Hgarbled unrecognized footer")
        srv._scan_claude(sess, win)
        assert p._fmt_unknown is True and p._claude_warn
        # Claude 종료: fg 가 더는 claude 아님. **화면은 그대로 두고**(재-feed 안 함)
        # 다른 pending 항은 모두 끈다 — 스캔이 계속 도는 유일한 이유가 _fmt_unknown
        # (이번 수정)임을 격리한다. 종전 코드라면 여기서 스캔이 skip 돼 경고가 남는다.
        srv._fg_is_claude = lambda pane: False
        p._hdr_claude = False
        p._busy_exit_miss = 0
        p._exit_token_pending = 0
        p._was_busy = False
        assert p._feed_seq == p._scan_seq, "새 출력 없음(정적) 전제"
        srv._scan_claude(sess, win)                  # 재-feed 없이 스캔만
        assert p._fmt_unknown is False, "정적 셸에서도 해제돼야(pending=_fmt_unknown)"
        assert p._claude_warn is None
    finally:
        sm._FMT_CHECK_INTERVAL, sm._FMT_UNKNOWN_SEC = orig_iv, orig_sec
        await teardown(srv, task, sock)


async def test_fmt_unknown_throttles_fg_check():
    """fg 검사(ps)는 비싸므로 인식 실패 패널에 한해 _FMT_CHECK_INTERVAL 간격으로만
    호출한다(throttle). 인식 성공 프레임은 즉시 해제하며 fg 검사를 부르지 않는다."""
    import sys as _sys
    srv, task, sock = await server_only()
    sm = _sys.modules[srv._update_fmt_unknown.__module__]
    orig_iv = sm._FMT_CHECK_INTERVAL
    try:
        sess, win, p = await _claude_pane(srv)
        sm._FMT_CHECK_INTERVAL = 9999.0           # 사실상 1회만 통과
        calls = []
        srv._fg_is_claude = lambda pane: (calls.append(1), True)[1]

        def scan(text):
            # 실 PTY 는 줄 끝을 CR+LF 로 낸다(onlcr). 맨 LF 는 열을 안 되돌려서
            # (pytmux-511 이 LNM 을 끈 뒤) 줄이 계단처럼 밀려 배지가 잘렸다(pytmux-513).
            p.feed(b"\x1b[2J\x1b[H" + text.replace("\n", "\r\n").encode())
            srv._scan_claude(sess, win)

        scan("garbled a")       # 첫 미인식 → fg 검사 1회
        scan("garbled b")       # throttle 창 → fg 검사 생략
        scan("garbled c")
        assert calls == [1], calls
        # 인식 프레임은 fg 검사 없이 즉시 해제
        scan("? for shortcuts")
        assert calls == [1], "인식 프레임은 fg 검사 안 함"
        assert p._fmt_unknown is False
    finally:
        sm._FMT_CHECK_INTERVAL = orig_iv
        await teardown(srv, task, sock)


async def test_model_latch_kept_on_transient_flap_reset_on_real_restart():
    """모델 래치 해제 게이트(제보 2026-07-18: /model 로 확인한 opus 가 잠시 뒤
    프로브 기본값 sonnet-5 로 복귀). 긴 busy 출력이 footer 를 화면 밖으로 밀어
    claude_state 가 한두 프레임 None 이 됐다 돌아오는 **transient flap** 은 old_cl=None→
    new_cl 로 새 세션 리셋 블록에 오지만, _hdr_claude 가 아직 True(30 미스 전)라 **모델
    래치를 풀지 않아** 라이브로 잡은 opus 가 유지돼야 한다. 반대로 **확정 종료**
    (_hdr_claude 가 False 까지 감)를 지나온 진짜 재기동은 종전대로 풀려 새 세션 모델
    (프로브 sonnet-5)로 재감지된다."""
    import sys as _sys
    srv, task, sock = await server_only()
    sm = _sys.modules[srv._update_claude_model.__module__]
    orig_miss = sm._HDR_CLAUDE_MISS
    try:
        sess, win, p = await _claude_pane(srv)
        srv._fg_is_claude = lambda pane: True
        srv._usage = {"model": "sonnet-5"}         # 프로브 기본값(별도 세션)

        def scan(text):
            # 실 PTY 는 줄 끝을 CR+LF 로 낸다(onlcr). 맨 LF 는 열을 안 되돌려서
            # (pytmux-511 이 LNM 을 끈 뒤) 줄이 계단처럼 밀려 배지가 잘렸다(pytmux-513).
            p.feed(b"\x1b[2J\x1b[H" + text.replace("\n", "\r\n").encode())
            srv._scan_claude(sess, win)

        idle_badge = ("output line\n⏵⏵ auto mode on (shift+tab to cycle)\n"
                      "/model  Set the AI model (currently Opus 4.8)")
        idle_plain = "⏵⏵ auto mode on (shift+tab to cycle)"
        gone = "plain shell output with no claude footer anchor xyz"

        # /model 메뉴로 라이브 opus 확정(strong) → 배지가 프로브 sonnet 을 덮는다.
        scan(idle_badge)
        assert p._claude == "idle" and p._claude_model == "opus-4.8"

        # transient flap: 한 프레임 None(footer 밀림) → 즉시 idle 복귀(배지 없음).
        sm._HDR_CLAUDE_MISS = 30                    # 미스 임계 크게 → flap 은 미도달
        scan(gone)                                  # new_cl=None, _hdr_claude 유지 True
        assert p._hdr_claude is True
        scan(idle_plain)                            # 복귀: old_cl=None→idle = 리셋 블록
        assert p._claude_model == "opus-4.8", "flap 에선 래치 유지(프로브로 안 되돌아감)"

        # 진짜 재기동: _hdr_claude 가 False 까지 간 뒤 복귀 → 래치 해제 → 프로브 재감지.
        sm._HDR_CLAUDE_MISS = 2
        scan(gone); scan(gone)                      # 미스 2회 → _hdr_claude False
        assert p._hdr_claude is False
        scan(idle_plain)                            # 확정 종료 후 새 세션 → 리셋 발동
        # 래치가 풀린 새 세션은 화면이 모델을 밝힐 때까지 «모름» — 프로브 기본값(sonnet-5)을
        # 패널에 붙이지 않는다(pytmux-910: 그 값은 남의 탭에서 마지막으로 고른 모델이다).
        assert p._claude_model is None, "확정 재기동은 래치를 푼다(모름)"
    finally:
        sm._HDR_CLAUDE_MISS = orig_miss
        await teardown(srv, task, sock)


async def test_model_families_externalized():
    """4-B: 모델 패밀리 화이트리스트를 환경변수(PYTMUX_CLAUDE_MODEL_FAMILIES)로 코드
    수정 없이 확장한다 — Anthropic 이 신규 계열을 내도 코드 변경 없이 대응. 기본
    화이트리스트는 Opus|Sonnet|Haiku|Fable(요청 2026-06-21, Fable 기본 인식)."""
    from pytmuxlib.claude.claude import _build_model_re
    assert _build_model_re().search("Opus 4.8").group(1).lower() == "opus"
    # Fable 은 이제 기본 등록 — 'Fable 5' → 'fable' 로 파싱된다.
    fab = _build_model_re().search("running Fable 5")
    assert fab and fab.group(1).lower() == "fable", "Fable 기본 인식"
    assert _build_model_re().search("running Quill 1") is None   # 미등록 계열
    os.environ["PYTMUX_CLAUDE_MODEL_FAMILIES"] = "Quill"
    try:
        m = _build_model_re().search("running Quill 1 now")
        assert m and m.group(1).lower() == "quill", "env 로 신규 패밀리 인식"
    finally:
        del os.environ["PYTMUX_CLAUDE_MODEL_FAMILIES"]
    assert _build_model_re().search("Opus 4.8").group(1).lower() == "opus"

