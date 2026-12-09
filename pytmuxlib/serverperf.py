"""서버 단계별 시간과 이벤트 루프 지연 — `debug-stats` 서버 절반의 «어디에 시간을 쓰나»
(pytmux-898 · 시나리오 `pytmux/server-latency-throughput-scenario-2026-12-09` M0-b).

# 왜 있나

`serverdiag` 는 RSS·fd·태스크·gc 를 세지만 **시간**은 안 센다. feed 단독 처리량과 끝단
처리량의 차이가 어디서 나오는지(시나리오 §10), 라이브 서버가 지금 무엇에 코어를 쓰는지는
그래서 py-spy 를 깔아야만 보였다. 이 모듈은 그 칸을 **늘 켜 둔 채** 싸게 센다.

# 무엇을 세나(전부 서버 프로세스 안 · 기동 뒤 누적)

맨 위 세 칸은 **서로 겹치지 않는다** — 단일 스레드 루프에서 차례로 도는 구간이라 합을
프로세스 CPU 시간과 맞대 «얼마나 설명하나»를 낼 수 있다(그 비율은 클라가 계산한다).

- ``feed``      — ``_ingest_slice`` 의 ``pane.feed`` 한 번(VT 파서 + 화면 모델). 바이트도 센다.
- ``flush_tick``/``flush_kick`` — flush 본문 한 번(30Hz 틱 / 입력 빠른 길 킥). **송신 시간은
  뺀다** — 송신의 drain 은 루프에 양보하고, 그 사이 도는 feed 가 두 번 세지 않게.
- ``write``     — 클라 한 곳에 프레임 배치를 쓰고 drain 한 시간(``write_frames``).

flush 안쪽의 하위 칸(위 flush 에 이미 들어 있다 — 합에 다시 더하지 않는다):

- ``render``    — ``Pane.render`` 한 번.
- ``serialize`` — ``_screen_frame`` 한 번(델타 계산 + JSON).
- ``json``      — 그 안의 ``frame_msg``(``json.dumps`` + 길이 접두).
- ``scan``      — 기능 스캔(``featurecalls_io.server_scan`` · Claude 상태) 한 번.

그 밖에: PTY 읽기 횟수·바이트(평균 읽기 크기) · 이벤트 루프 지연(flush 틱이 기다린 시간이
예정보다 얼마나 늦게 깼나).

# 규율

- **싸야 한다.** 한 구간에 ``perf_counter`` 두 번 + 정수/실수 덧셈 몇 번 + ``deque.append``
  한 번이다. 이 비용은 `tests/test_server_perf.py` 가 잰다(마이크로벤치 · 상한 단언).
- ⛔ **숫자만 싣는다**(`serverdiag` 머리말과 같다). 칸 이름은 식별자이고 라벨은 클라가 짓는다.
- ⛔ **못 잰 것은 `None`** — 표본이 한 번도 없는 칸의 p50/p95 는 0 이 아니라 `None` 이다.
- 시계는 ``time.perf_counter`` 다 — 3.13 미만 Windows 의 ``time.monotonic``(= 이벤트 루프
  시계)은 눈금이 ~15.6ms 라 짧은 구간을 0 으로 접는다(pytmux-838). ⚠ 루프 지연 표본은 루프가
  그 시계로 타이머를 걸기 때문에 그 OS·판에서는 한 눈금만큼 흔들린다 — 이른 깸은 0 으로 접는다.
"""
from __future__ import annotations

import time
from collections import deque

from .protocol import frame_msg

#: 백분위를 내는 최근 표본 수(칸마다). 30Hz 틱이면 약 17초, 루프 지연도 같다.
RECENT = 512

#: 바깥 칸(서로 겹치지 않는다 — 합을 CPU 시간과 맞댄다).
TOP_PHASES = ("feed", "flush_tick", "flush_kick", "write")
#: flush 안쪽 칸(바깥 flush 에 이미 들어 있다).
SUB_PHASES = ("render", "serialize", "json", "scan")
PHASES = TOP_PHASES + SUB_PHASES

_now = time.perf_counter


class Phase:
    """한 구간의 누적 — 횟수 · 합(초) · 바이트 · 최근 표본(초)."""
    __slots__ = ("n", "total", "nbytes", "recent")

    def __init__(self):
        self.n = 0
        self.total = 0.0
        self.nbytes = 0
        self.recent = deque(maxlen=RECENT)

    def add(self, dt: float, nbytes: int = 0) -> None:
        self.n += 1
        self.total += dt
        self.nbytes += nbytes
        self.recent.append(dt)


def _pct(sorted_vals, q: float):
    """최근 표본의 백분위(ms). 표본이 없으면 `None`(0 이 아니다)."""
    if not sorted_vals:
        return None
    i = min(len(sorted_vals) - 1, int(q * (len(sorted_vals) - 1) + 0.5))
    return round(sorted_vals[i] * 1000.0, 3)


class Perf:
    """서버 하나의 단계별 계측. 서버가 `self._perf` 로 쥔다(`Server.__init__`)."""

    def __init__(self):
        self.phases = {name: Phase() for name in PHASES}
        # 뜨거운 길에서 사전 조회를 안 하려고 칸을 속성으로도 쥔다.
        p = self.phases
        self.feed, self.render, self.serialize = p["feed"], p["render"], p["serialize"]
        self.json, self.scan, self.write = p["json"], p["scan"], p["write"]
        self.flush_tick, self.flush_kick = p["flush_tick"], p["flush_kick"]
        self.reads = 0
        self.read_bytes = 0
        self.lag = deque(maxlen=RECENT)
        self.lag_n = 0
        self.lag_max = 0.0
        self.started_wall = _now()
        self.started_cpu = time.process_time()

    # ── 뜨거운 길 ──────────────────────────────────────────────────────────────
    def read(self, nbytes: int) -> None:
        self.reads += 1
        self.read_bytes += nbytes

    def frame(self, obj) -> bytes:
        """`frame_msg` 를 재며 부른다(``json`` 칸)."""
        t0 = _now()
        out = frame_msg(obj)
        self.json.add(_now() - t0)
        return out

    def loop_lag(self, late: float) -> None:
        """예정보다 늦게 깬 만큼(초). 이른 깸(시계 눈금)은 0 으로 접는다."""
        if late < 0.0:
            late = 0.0
        self.lag.append(late)
        self.lag_n += 1
        if late > self.lag_max:
            self.lag_max = late

    # ── 한 장 ─────────────────────────────────────────────────────────────────
    def snapshot(self) -> dict:
        """`debug_stats` 회신의 `perf` 칸 — 숫자만."""
        phases = {}
        for name in PHASES:
            ph = self.phases[name]
            vals = sorted(ph.recent)
            phases[name] = {"n": ph.n, "total_s": round(ph.total, 6),
                            "bytes": ph.nbytes,
                            "p50_ms": _pct(vals, 0.50), "p95_ms": _pct(vals, 0.95)}
        lag = sorted(self.lag)
        return {
            "wall_s": round(_now() - self.started_wall, 3),
            "cpu_s": round(time.process_time() - self.started_cpu, 3),
            "reads": self.reads,
            "read_bytes": self.read_bytes,
            "phases": phases,
            "loop_lag": {"n": self.lag_n,
                         "p50_ms": _pct(lag, 0.50), "p95_ms": _pct(lag, 0.95),
                         "max_ms": round(self.lag_max * 1000.0, 3) if self.lag_n else None},
        }


#: 클래스 속성 기본값 — `Server.__init__` 를 안 거친 인형 서버(시험 스텁)도 계측 줄에서
#: 넘어지지 않게 한다. 실제 서버는 제 것을 쥔다.
FALLBACK = Perf()
