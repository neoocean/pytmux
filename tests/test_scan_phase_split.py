"""`_scan_claude` phase 분할(로드맵 #1 마무리) — **phase 간 결합**을 못박는 회귀.

세션경계·응답교체·프롬프트승격 세 phase 는 앞서 뽑은 6개와 달리 루프 지역변수를
서로 주고받는다(`old_cl`·`swap`). 그래서 `_ScanFrame` 상태객체로 넘기는데,
**그 전달이 끊겨도 기존 골든(test_scan_claude_state_golden)은 통과한다**(실측:
종전 `fr.committed` 를 0 으로 고정하는 뮤테이션을 골든이 못 잡았다). 골든이 덮는 것은
시나리오 8종의 프레임 지문이고, '연속 busy 중 응답 교체' 경계는 그 안에 없다.
여기서 그 공백을 정면으로 덮는다.

(pytmux-885 — 토큰 은퇴 B6: 종전 «토큰 회계» phase 가 `tokens.step` 의 확정값 `committed` 로
이 경계를 내놨다. 회계를 걷고 경계 판정만 `_scan_response_swap` → `fr.swap` 으로 남겼다 —
세지도 쌓지도 않는다.)

되돌리면 실패해야 하는 오라클:
  · 교체 phase 가 fr.swap 을 안 세우면 → test_swap_phase_publishes_the_boundary 실패
  · 승격 phase 가 fr.swap 을 안 읽으면 → test_promotion_uses_swap_boundary 실패
  · 프레임 필드를 dict/자유속성으로 바꾸면 → test_frame_fields_are_fixed 실패
"""
import importlib

import harness  # noqa: F401

sm = importlib.import_module("pytmuxlib.claude.servermixin")


class _Pane:
    id = 1

    def __init__(self):
        self.pending_prompts = ["첫 프롬프트", "둘째 프롬프트"]
        self.last_prompt = ""
        self._busy_exit_miss = 0
        self._claude = "busy"
        self._perm_mode = None
        self._perm_target = None
        self._bypass_seen = False
        self._swap_peak = 0
        self._claude_account = None
        self._claude_account_full = None
        self._rules_pending = False


class _Srv:
    _scan_prompt_promotion = sm.ServerClaudeMixin._scan_prompt_promotion
    _scan_response_swap = sm.ServerClaudeMixin._scan_response_swap

    def __init__(self):
        self._usage = {}          # 사용량 스냅샷(계정 폴백이 읽는다)

    def _update_claude_model(self, p, txt):
        return False


def _frame(old_cl="busy", new_cl="busy", txt="화면"):
    return sm._ScanFrame(txt, old_cl, new_cl, True)


async def test_promotion_uses_swap_boundary():
    """**연속 busy 중** swap(= 다음 응답 시작)이면 큐의 다음 프롬프트를 승격한다.

    이 경계가 헤더의 "지금 처리 중인 프롬프트"를 갱신하는 유일한 경로다 — 끊기면
    긴 연속 작업에서 헤더가 첫 프롬프트에 얼어붙는다(골든은 이걸 못 잡는다)."""
    srv, p = _Srv(), _Pane()
    fr = _frame()
    fr.swap = True
    srv._scan_prompt_promotion(fr, p)
    assert p.last_prompt == "첫 프롬프트"
    assert p.pending_prompts == ["둘째 프롬프트"]
    assert fr.changed is True


async def test_promotion_without_swap_does_not_advance():
    """같은 상황에서 swap=False 면 승격하지 않는다(경계가 아니다)."""
    srv, p = _Srv(), _Pane()
    srv._scan_prompt_promotion(_frame(), p)          # swap 기본 False
    assert p.last_prompt == "" and len(p.pending_prompts) == 2


async def test_promotion_on_busy_to_idle_needs_two_frames():
    """busy→idle 첫 프레임은 깜빡임일 수 있어 승격하지 않고, 다음 idle 에 확정한다
    (§3.4 라치 — 분할하면서 이 상태가 패널에 남아야 한다)."""
    srv, p = _Srv(), _Pane()
    first = _frame(old_cl="busy", new_cl="idle")
    srv._scan_prompt_promotion(first, p)
    assert p.last_prompt == "" and p._busy_exit_miss == 1
    second = _frame(old_cl="idle", new_cl="idle")
    second.now = first.now + 1 / 30
    srv._scan_prompt_promotion(second, p)
    assert p.last_prompt == "첫 프롬프트" and p._busy_exit_miss == 0


async def test_swap_phase_publishes_the_boundary():
    """교체 phase 가 진행 수의 급감을 **프레임에 실어야** 뒤 phase 가 읽는다."""
    srv, p = _Srv(), _Pane()
    for txt, want in (("✽ Crunching… (3s · ↓ 0.5k tokens)", False),
                      ("✽ Crunching… (9s · ↓ 2.4k tokens)", False),     # 같은 응답이 자란다
                      ("✽ Crunching… (11s · ↓ 120 tokens)", True),      # 급감 = 다음 응답
                      ("✽ Crunching… (12s · ↓ 300 tokens)", False)):    # 새 응답이 자란다
        fr = _frame(txt=txt)
        srv._scan_response_swap(fr, p)
        assert fr.swap is want, (txt, fr.swap, p._swap_peak)
    assert p._swap_peak == 300
    # busy 가 아니면 기준을 비운다 — idle 사이를 넘어 교체를 짓지 않는다.
    fr = _frame(old_cl="busy", new_cl="idle", txt="? for shortcuts")
    srv._scan_response_swap(fr, p)
    assert fr.swap is False and p._swap_peak == 0
    # 진행 수가 없는 busy 프레임은 기준을 건드리지 않는다.
    p._swap_peak = 900
    fr = _frame(txt="✽ Crunching…")
    srv._scan_response_swap(fr, p)
    assert fr.swap is False and p._swap_peak == 900


async def test_swap_phase_does_not_count():
    """⛔ 세지 않는다 — 교체 phase 는 패널에 누계 칸을 만들지 않고, 서버에 기록 함수가 없다."""
    srv, p = _Srv(), _Pane()
    srv._scan_response_swap(_frame(txt="↓ 5k tokens"), p)
    assert not hasattr(p, "_session_tokens") and not hasattr(p, "_tok_state")
    for name in ("_log_tokens", "_scan_token_accounting", "_tokens_db_conn",
                 "_carry_tokens_on_close", "_xc_tail_pane"):
        assert not hasattr(sm.ServerClaudeMixin, name), name


async def test_frame_fields_are_fixed():
    """프레임은 __slots__ 고정 — 오타 필드가 조용히 생기면 phase 간 전달이 끊긴
    것을 아무도 모른다(이 코드의 실패 모드가 정확히 '조용한 무동작')."""
    fr = _frame()
    assert set(sm._ScanFrame.__slots__) == {
        "txt", "old_cl", "new_cl", "old_hdr", "swap", "changed", "now"}
    try:
        fr.swpa = True                      # 오타
        raise AssertionError("오타 필드가 생겼다")
    except AttributeError:
        pass


async def test_frame_starts_neutral():
    fr = _frame(old_cl=None, new_cl="idle", txt="t")
    assert (fr.swap, fr.changed) == (False, False)
    assert (fr.txt, fr.old_cl, fr.new_cl, fr.old_hdr) == ("t", None, "idle", True)
