"""출력이 폭주하는 패널의 프레임 박자와 드레인 조각 크기(pytmux-899).

시나리오 `pytmux/server-latency-throughput-scenario-2026-12-09` M2·M3 · 사람 결정 §13-3:
**폭주하는 패널만** 박자를 낮추고(≈15Hz), **입력이 오면 곧바로 한 번** 그린다. 다른 패널은
30Hz 그대로다. 사람은 MB/s 로 흐르는 스크롤을 읽지 못한다 — 그 render·직렬화 시간을 파서에
돌려준다.

# 폭주 판정(`FloodMeter.note`)

패널에 먹인 바이트를 `FLOOD_WINDOW` 창마다 모아 속도를 잰다. 창 하나가 `FLOOD_RATE` 이상이면
폭주다. 창은 **다음 바이트가 올 때** 닫힌다 — 그래서 바이트가 끊기면 판정이 그대로 남는다.
그것을 박자 쪽이 «지난 결정 뒤로 새 바이트가 있었나»(`fresh`)로 보정한다: 새 바이트가 없으면
폭주 판정과 무관하게 곧바로 그린다. 그래서 폭주가 끝난 뒤 마지막 화면은 **한 틱 + 한 틱**
안에 나간다(마지막 바이트를 먹인 틱은 미룰 수 있고, 그다음 틱은 반드시 그린다).

# 박자(`FloodMeter.defer`)

flush 본문이 dirty 패널마다 묻는다. 미루는 것은 넷이 다 참일 때뿐이다:
폭주 판정 · 지난 결정 뒤 새 바이트 · 그 패널에 마지막 프레임 뒤로 입력이 없음 ·
마지막 프레임에서 `FLOOD_FRAME_GAP` 이 안 지났음. 미룬 패널은 dirty 를 그대로 둔다
(`sync_holding` 과 같은 길 — 다음 틱이 줍는다). ⛔ 화면 상태는 안 건드린다 — 박자는 «언제
보내나»만 바꾸고 «무엇을 보내나»는 안 바꾼다(최종 화면은 박자와 무관하게 같다).

# 드레인 조각(`next_slice`)

`_feed_drain` 은 종전에 8 KiB 고정 조각으로 먹였다 — 한 조각의 시간이 내용에 따라 달라(평문 ≈0.7ms ·
색 ≈3.4ms · 진한 트루컬러는 그 이상) 루프를 막는 상한이 없었다. 이제 직전 조각의 바이트당 시간으로
다음 조각을 `SLICE_BUDGET`(4ms ≈ 종전 색 조각 하나) 에 맞춘다 — 평문은 크게(양보 횟수가 준다), 무거운
출력은 작게(한 조각이 예산을 안 넘는다). ⚠ 예산을 늘 작게(2ms) 두면 양보가 2.7배로 늘어 폭주 처리량이
깎였다(실측 −8%: 루프 한 바퀴가 공짜가 아니다) — 그래서 평소 예산은 종전 조각 크기에 맞췄다.


시계는 부르는 쪽이 넘긴다(`now`) — 시험이 시간을 주입한다(`tests/test_flood_budget.py`).
"""
from __future__ import annotations

#: 속도를 다시 재는 창(초).
FLOOD_WINDOW = 0.1
#: 한 창이 이 속도(B/s) 이상이면 폭주다. 대화형 에코·`tail -f`·스피너는 KB/s 대라 한참 밑이다.
FLOOD_RATE = 256 * 1024
#: 폭주 패널의 프레임 간격 하한(초). 30Hz 틱 둘에 하나(≈15Hz). 1/15 가 아니라 0.06 인 것은
#: 틱이 시계 해상도만큼 일찍 깨도 둘째 틱에서 그리게 하려는 것이다(셋째로 밀리면 10Hz 밑).
FLOOD_FRAME_GAP = 0.06

#: 드레인 한 조각의 시간 예산(초)과 조각 크기의 하한·상한(바이트).
SLICE_BUDGET = 0.004
SLICE_MIN = 512
SLICE_MAX = 32 * 1024

_NEVER = float("-inf")


class FloodMeter:
    """패널 하나의 폭주 판정과 프레임 박자. 패널이 `_flood` 로 쥔다(`meter`)."""

    __slots__ = ("win_at", "win_bytes", "flooding", "fed", "seen", "frame_at")

    def __init__(self):
        self.win_at = None        # 지금 창이 열린 시각
        self.win_bytes = 0        # 지금 창에 먹인 바이트
        self.flooding = False     # 직전에 닫힌 창의 판정
        self.fed = 0              # 먹인 바이트 누계
        self.seen = 0             # 박자가 마지막으로 본 누계
        self.frame_at = _NEVER    # 마지막으로 그린 시각

    def note(self, nbytes: int, now: float) -> None:
        """먹인 바이트 한 조각(`_ingest_slice`)."""
        start = self.win_at
        if start is None:
            self.win_at = now
        elif now - start >= FLOOD_WINDOW:
            self.flooding = self.win_bytes >= FLOOD_RATE * (now - start)
            self.win_at = now
            self.win_bytes = 0
        self.win_bytes += nbytes
        self.fed += nbytes

    def defer(self, now: float, input_at: float) -> bool:
        """이 틱에 이 패널의 render 를 미루나(flush 본문 · dirty 패널마다 한 번)."""
        fresh = self.fed != self.seen
        self.seen = self.fed
        if not (self.flooding and fresh):
            return False                    # 폭주가 아니거나 잦아들었다 — 지금 그린다
        if input_at > self.frame_at:
            return False                    # 마지막 프레임 뒤에 입력이 왔다 — 곧바로 한 번
        return now - self.frame_at < FLOOD_FRAME_GAP

    def framed(self, now: float) -> None:
        """이 패널을 방금 그렸다."""
        self.frame_at = now


def meter(pane) -> FloodMeter:
    """패널의 `FloodMeter`(없으면 만든다 — `Pane.__init__` 를 안 거친 인형 패널도 받는다)."""
    m = getattr(pane, "_flood", None)
    if m is None:
        m = pane._flood = FloodMeter()
    return m


def next_slice(size: int, nbytes: int, elapsed: float) -> int:
    """직전 조각(`nbytes` 바이트를 `elapsed` 초에 먹였다)으로 다음 조각 크기를 고른다."""
    if nbytes <= 0:
        return size
    if elapsed <= 0:
        return SLICE_MAX
    want = int(SLICE_BUDGET * nbytes / elapsed)
    return SLICE_MIN if want < SLICE_MIN else SLICE_MAX if want > SLICE_MAX else want
