"""PTY host 데몬 — ConPTY(세션) 소유를 서버 밖으로 분리하는 장수명 프로세스.

Windows 세션유지 재시작 옵션 C(`WINDOWS_RESTART_SCENARIO.md` §3). host 가 PTY(자식 셸)를
**소유**하고, 서버는 `ptyhostproto` 로 host 와 통신해 셸을 구동한다. **서버가 재시작해도
host 는 살아 있어** 새 서버가 재연결하면 세션이 그대로 이어진다 — POSIX 의 execv+fd 상속이
Windows 에서 불가한 근본 한계(HPCON 비이관)를 'HPCON 을 host 안에 상주'시켜 우회한다.

이 모듈은 **백엔드 중립**이다: `pty_backend.spawn` 을 그대로 쓰므로 Windows 에선 ConPTY
(`_OwnedConPty`), POSIX 에선 `_UnixPty` 를 소유한다. 덕분에 host↔서버 프로토콜·재연결
메커니즘 전체를 **POSIX 에서 테스트**할 수 있다(ConPTY primitive 자체는 이미 라이브 검증).

수명: serve(endpoint) → 서버 1개 연결 수락(새 연결이 옛 연결 대체) → spawn/data/제어 처리.
연결이 끊긴 동안(서버 재시작 ~1s) 자식 출력은 패널별 `pending` 링에 버퍼링했다가, 재연결
시 flush 해 **재시작 갭의 출력 손실을 막는다**(서버는 직전 스냅샷에서 이어 feed).

종료는 둘 중 하나다: ① 서버의 `shutdown` op(진짜 종료 — kill-server/SIGTERM), ② **고아
워치독**(`_orphan_watchdog`) — 소유 서버가 죽었는데 grace 안에 아무도 안 붙으면 스스로
패널을 닫고 내려간다(PTYHOST_ORPHAN_2026-07-24 R1). ②가 없던 시절엔 ①이 못 가는 모든
경로에서 host 가 자식 셸까지 안고 영구 잔존했다.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import functools
import hmac
import os
import secrets
import sys
import traceback

from . import ipc, proc, pty_backend, ptyhostproto as proto
from .protocol import HANDSHAKE_MAX_FRAME, HANDSHAKE_TIMEOUT

# 인증 전 동시 연결 상한(PTYH-1). 메인 서버 serverio._MAX_PREAUTH_CONNS 와 같은 값·
# 같은 취지 — 정상 피어는 서버 하나뿐이라 128 은 사실상 무제한이고, 무인가 폭주만 캡된다.
_MAX_PREAUTH_CONNS = 128

# 서버 재연결 갭 동안 패널별로 버퍼링하는 미전송 출력 상한(초과분은 머리부터 버림).
_PENDING_MAX = 1 * 1024 * 1024

# 고아 워치독(PTYHOST_ORPHAN_2026-07-24 R1). host 는 detached 라 서버보다 오래 살고,
# 종전엔 종료 트리거가 서버의 `shutdown` op **하나뿐**이었다 — 그 프레임이 못 가는 모든
# 경로(서버 SIGKILL·fatal·작업관리자 강제종료·폴백 모드 종료·중복 host 경합)에서 host 가
# 자식 셸까지 안은 채 영구 잔존했다. host 의 계약은 "서버 **재시작**(≈1초 갭)을 견딘다"이지
# "서버 없이 세션을 보관한다"가 아니므로, **소유자가 죽었고 grace 안에 새 서버가 안 붙으면**
# 스스로 패널을 닫고 내려간다. 소유자가 **살아 있으면** 절대 자살하지 않는다(재연결 백오프
# 중인 서버의 세션을 파괴하지 않기 위해 — 판정은 pid 생존 하나로 단순하게 유지).
_WATCH_INTERVAL = 5.0
_ORPHAN_GRACE_DEFAULT = 60.0

# 연결 직후 '단발 probe 선언'(R2)을 기다리는 시간. 정상 서버는 곧바로 `owner` 를 보내
# 이 대기가 사실상 0이다. 아무 프레임도 안 오면 probe 아님으로 보고 채택한다.
_PROBE_DECL_TIMEOUT = 0.2

# 종료 시 `serve_forever()` 태스크의 취소를 기다리는 상한(pytmux-134). 그 취소가
# `wait_closed` 를 타 **열린 연결을 기다리므로** 무한정 기다리면 host 가 안 죽는다.
_SERVING_CANCEL_TIMEOUT = 0.5

# 종료 시 '만들고 있는 패널'이 착지하기를 기다리는 상한(pytmux-136). 안 기다리면 그
# 자식이 정리 루프를 지나쳐 고아로 남는다. 넘으면 그냥 진행한다.
_SPAWN_SETTLE_TIMEOUT = 3.0


def orphan_grace() -> float:
    """소유자 사망 후 self-shutdown 까지의 유예(초). 0/음수면 워치독 비활성(탈출구).
    `PYTMUX_PTYHOST_GRACE` 로 조정한다(테스트는 짧게 준다)."""
    raw = (os.environ.get("PYTMUX_PTYHOST_GRACE") or "").strip()
    if not raw:
        return _ORPHAN_GRACE_DEFAULT
    try:
        return float(raw)
    except ValueError:
        return _ORPHAN_GRACE_DEFAULT


class _PaneEntry:
    __slots__ = ("pane_id", "pty", "cols", "rows", "pid",
                 "pending", "alive", "exit_status")

    def __init__(self, pane_id: int, pty, cols: int, rows: int, pid: int):
        self.pane_id = pane_id
        self.pty = pty
        self.cols = cols
        self.rows = rows
        self.pid = pid
        self.pending = bytearray()     # 서버 미연결 중 누적된 자식 출력
        self.alive = True
        self.exit_status = None


class PtyHost:
    """패널(PTY)들을 소유하고 단일 서버 연결을 상대하는 host. 한 endpoint 에 하나."""

    def __init__(self, loop=None):
        self.loop = loop or asyncio.get_event_loop()
        self.panes: dict[int, _PaneEntry] = {}
        self._writer: asyncio.StreamWriter | None = None   # 현재 연결된 서버
        self._server = None
        self._cold_shutdown = False
        self._stop: asyncio.Event | None = None            # shutdown op → serve 종료
        self._token: str | None = None                     # 연결 인증 토큰(M1)
        self._published_port: int | None = None            # portfile 에 게시한 포트
        self._preauth_conns = 0                            # 인증 중 연결 수(PTYH-1)
        # 지금 **만들고 있는** 패널 id(pytmux-136). `panes` 에는 아직 없지만 곧 생긴다 —
        # 중복 spawn 을 막고, 종료가 그 착지를 기다릴 수 있게 한다.
        self._spawning: set[int] = set()
        # 만드는 중인 패널에 먼저 도착한 프레임(pytmux-718). spawn 이 연결 리더를 붙잡지
        # 않으므로, 그 패널의 입력·resize·close 가 등록보다 먼저 올 수 있다 — 여기 순서대로
        # 쌓았다가 등록 직후 재생한다. 키가 있으면 「그 패널은 만드는 중」이다.
        self._spawn_queue: dict[int, list] = {}
        # 만드는 중인 패널의 크기 — `list` 가 그 패널도 «살아 있음»으로 실어야 해서 든다(718).
        self._spawn_dims: dict[int, tuple[int, int]] = {}
        # spawn 은 한 번에 하나만(종전 리더 직렬화와 같은 동시성). ConPTY 동시 생성은
        # 검증된 적이 없다 — 리더만 풀고 생성 순서는 그대로 둔다.
        self._spawn_lock = asyncio.Lock()
        self._spawn_tasks: set[asyncio.Task] = set()
        self._closes: set[asyncio.Future] = set()
        # 고아 워치독(R1) 상태. _owner_pid = 현재/마지막 소유 서버 pid('owner' op 로 통지),
        # _prev_owner_pid = 그 직전 소유자(list_reply 로 보고 → 새 서버의 미상 패널 prune
        # 안전 게이트), _idle_since = 서버 연결이 없어진 시각(loop.time; None=연결 중).
        self._owner_pid: int | None = None
        self._prev_owner_pid: int | None = None
        self._idle_since: float | None = None
        self._watchdog: asyncio.Task | None = None
        self._published_pid: int | None = None             # pidfile 에 게시한 pid
        self._sock_ino: int | None = None                  # 내가 바인드한 unix 소켓
        # 셸이 스스로 끝나 `exit` 를 보내고 거둔 패널(pytmux-727 갈래 2): pane -> (pty, 기한).
        # 서버가 그 exit 를 처리하기 **전에** close-tab 을 정했으면 `signal tree` 가 이미 없는
        # 패널로 온다 — 그때 «이미 없음(ok=None)» 으로 답하면 서버가 알림 없이 넘어가고
        # 분리된 손자가 남았다(Windows 실기 재현 2026-12-08). 유예 동안 pty 를 쥐어 그 요청을
        # 집행하거나(남겨 둔 Job) 못 하면 «셸만 끝났다(ok=False)» 로 답한다.
        self._reaped: dict[int, tuple] = {}

    # ---- 연결 처리 ----
    async def _authenticate(self, reader: asyncio.StreamReader,
                            writer: asyncio.StreamWriter) -> bool:
        """연결 피어를 인증한다(M1, docs/internal/SECURITY_REVIEW.md). 메인 채널과 동형:

        ① Unix 소켓이면 peer-UID == host UID 검증(심층 방어; TCP·미지원이면 None→통과).
        ② 토큰이 설정돼 있으면(프로덕션은 mgr 이 `--tokenfile` 로 항상 게시) 첫 프레임이
           유효 토큰을 실은 `auth` 여야 한다 — `hmac.compare_digest` 로 상수시간 비교.
        Windows 루프백 TCP 의 무인가 로컬 접속을 차단하는 핵심 게이트다(F1 회귀 봉쇄).

        ③ **인증 전 자원 상한**(PTYH-1, 보안검수 2026-07-17): 읽기에 타임아웃과 작은
           프레임 캡을 건다. 메인 서버는 이 둘 + 연결 캡을 2026-07-03(M2)·07-04(S1)에
           갖췄는데 pty-host 만 **셋 다 없이** 남아 있었다 — `read_frame` 이 16MiB 를
           하드코딩하고 타임아웃이 없어, 무인가 피어가 16MiB 를 광고한 뒤 아무것도 안
           보내면 그 연결이 **영원히** 버퍼를 문 채 산다. Windows 는 루프백 TCP 라
           같은 박스의 아무 로컬 사용자나 이걸 N개 열 수 있고, host 가 고갈되면 다음
           서버 재시작 때 재연결이 실패해 **세션 전체(살아있던 셸 전부)가 소멸**한다 —
           host 모드가 존재하는 이유 그 자체가 파괴된다.
        """
        sock = writer.get_extra_info("socket")
        puid = ipc.peer_uid(sock)
        if puid is not None and puid != os.getuid():
            return False
        if self._token is not None:
            try:
                f = await asyncio.wait_for(
                    proto.read_frame(reader, max_frame=HANDSHAKE_MAX_FRAME),
                    HANDSHAKE_TIMEOUT)
            except (asyncio.TimeoutError, OSError, ConnectionError):
                return False
            if not f or f[0] != "json" or f[1].get("op") != "auth":
                return False
            tok = f[1].get("token")
            if not isinstance(tok, str) or not hmac.compare_digest(tok, self._token):
                return False
        return True

    async def _handle_conn(self, reader: asyncio.StreamReader,
                           writer: asyncio.StreamWriter):
        # 인증 전 동시 연결 캡(PTYH-1) — 메인 서버 _MAX_PREAUTH_CONNS(S1)와 동형.
        # 각 미인증 연결이 최대 HANDSHAKE_TIMEOUT 동안 상주하므로, 캡이 없으면 무인가
        # 피어가 연결을 쌓아 accept 여력·핸들을 고갈시킨다(→ 서버 재시작 시 재연결
        # 실패 → 세션 전멸). 카운트는 **핸드셰이크 구간만** 감싼다(try/finally) —
        # 인증된 서버 연결의 수명은 세지 않는다.
        if self._preauth_conns >= _MAX_PREAUTH_CONNS:
            with contextlib.suppress(Exception):
                writer.close()
            return
        self._preauth_conns += 1
        try:
            # PTYH-3(검수 2026-07-17, 재평가 07-25): 이 배너는 **인증 전**에 나가야
            # 한다(구 client 는 hello 를 먼저 읽고 그 다음 auth 를 보낸다 — 순서를
            # 뒤집으면 신 host × 구 client 가 데드락하고, 그 조합이 정확히 세션유지
            # 재시작 경로다). 그래서 순서는 두고 **지문만 뺐다**: 종전엔 프로토콜
            # 버전과 host 실 PID 를 실어 스캐너에 그대로 줬는데, 전 저장소 grep 결과
            # 둘 다 소비자가 없다(`PtyHostClient.host_pid` 는 대입만 되고 아무도 읽지
            # 않는다). 구 client 는 `op` 만 검사하므로 빠진 `pid` 는 기본값 -1 이 되고
            # 동작은 불변이다. 버전 협상이 필요해지면 **auth 이후** 프레임으로 싣는다.
            await proto.write_frame(writer, proto.encode_json({"op": "hello"}))
            # 인증을 **연결 채택 전에** 한다 — 무인가 접속이 현재 서버 연결을 대체하거나
            # (DoS) pending 출력을 가로채지(정보 노출) 못하게.
            ok = await self._authenticate(reader, writer)
        finally:
            self._preauth_conns -= 1
        if not ok:
            with contextlib.suppress(Exception):
                writer.close()
            return
        # 첫 제어 프레임으로 **단발 probe** 여부를 가른다(R2). probe 연결은 현재 서버
        # 연결을 대체하지 않는다 — 그러지 않으면 "이 host 를 회수해도 되나" 조회 한 번이
        # 살아있는 서버를 host 에서 떼어내 재연결 churn 을 만든다. 대기는 **짧게** 준다:
        # 정상 서버는 connect 직후 `owner` 를 보내 사실상 0이고, 아무것도 안 보내는
        # 피어(raw 테스트 클라)여도 채택·pending flush 가 이만큼만 늦는다(무기한 보류
        # 금지 — 갭 출력 flush 는 재연결의 핵심 계약이다).
        first = None
        with contextlib.suppress(asyncio.TimeoutError, OSError, ConnectionError):
            first = await asyncio.wait_for(proto.read_frame(reader),
                                           _PROBE_DECL_TIMEOUT)
        if self._cold_shutdown:
            writer.close()
            return
        op = first[1].get("op") if first and first[0] == "json" else None
        if op == "shutdown-if-orphan":
            # A one-shot shutdown check must never adopt or replace an owner.
            try:
                await self._shutdown_if_orphan(first[1], writer)
            finally:
                writer.close()
            return
        probe = op == "probe"
        if not probe:
            # 새 서버 연결이 들어오면 이전 연결을 대체한다(서버 재시작 모델 = 1 서버).
            old = self._writer
            self._writer = writer
            self._idle_since = None            # 소유자 있음 — 워치독 정지(R1)
            if old is not None and old is not writer:
                with contextlib.suppress(Exception):
                    old.close()
            # 재연결: 미전송 버퍼를 패널별로 flush 해 갭 출력을 잇는다.
            # ★ 패널마다 await 하지 않는다 — 전부 transport 에 **먼저** 넣고 drain 은 한 번
            #   (pytmux-34 서버 검수 #4). 패널마다 drain 을 await 하면 그 틈에 아직 차례가
            #   안 온 패널의 새 출력이 `_on_output` 으로 곧장 나가 **옛 pending 보다 앞섰다**
            #   (순서 역전 → 세션 유지 재시작 뒤 화면 깨짐). 이 루프에는 await 이 없으므로
            #   그 사이 `_on_output` 이 끼어들 수 없다.
            wrote = False
            for pe in self.panes.values():
                if pe.pending:
                    with contextlib.suppress(Exception):
                        writer.write(proto.encode_data(pe.pane_id, bytes(pe.pending)))
                    pe.pending.clear()
                    wrote = True
            if wrote:
                with contextlib.suppress(Exception):
                    await writer.drain()
        try:
            frame, first = first, None         # 이미 읽은 첫 프레임부터 처리
            while True:
                if frame is None:
                    frame = await proto.read_frame(reader)
                if frame is None:
                    break
                if frame[0] == "data":
                    if not probe:              # probe 연결은 자식 입력을 받지 않는다
                        self._on_data_frame(frame[1], frame[2])
                else:
                    try:
                        if probe:
                            op = frame[1].get("op")
                            if op == "shutdown-if-orphan-supported":
                                await proto.write_frame(writer, proto.encode_json({
                                    "op": "shutdown_supported",
                                }))
                                break
                            if op == "shutdown-if-orphan":
                                await self._shutdown_if_orphan(frame[1], writer)
                                break
                        await self._on_control(frame[1], writer)
                    except (KeyError, ValueError, TypeError):
                        # 손상 control 프레임(누락 pane/cols·비정수)이 이 연결 루프를
                        # 끊지 않게 드롭한다 — 피어는 인증된 로컬 서버라 공격 미도달,
                        # 견고성 차원(보안검수 2026-07-03 INFO).
                        pass
                frame = None                   # 다음 프레임을 읽는다
        finally:
            if self._writer is writer:
                self._writer = None
                self._idle_since = self.loop.time()   # 워치독 기산점(R1)
            with contextlib.suppress(Exception):
                writer.close()

    def _on_data_frame(self, pane_id: int, data: bytes):
        """서버가 보낸 패널 입력. 만드는 중인 패널이면 등록 뒤 순서대로 재생한다(718)."""
        q = self._spawn_queue.get(pane_id)
        if q is not None:
            q.append(("data", data))
        else:
            self._on_input(pane_id, data)

    def _on_input(self, pane_id: int, data: bytes):
        pe = self.panes.get(pane_id)
        if pe is not None and pe.pty is not None:
            with contextlib.suppress(OSError):
                pe.pty.write(data)

    async def _on_control(self, msg: dict, writer: asyncio.StreamWriter):
        op = msg.get("op")
        if op == "spawn":
            # ★ 기다리지 않는다(pytmux-718). 종전에는 여기서 spawn(Windows ConPTY ~1.5초)이
            #   끝나기를 기다려, 그동안 **같은 연결의 다른 패널 입력·ping·resize 가 전부
            #   뒤에 섰다** — 새 패널 하나를 여는 값을 열린 패널 모두가 치렀다.
            self._start_spawn(msg)
        elif (op in ("resize", "pause", "resume", "signal", "close")
              and int(msg["pane"]) in self._spawn_queue):
            # 만드는 중인 패널 — 등록 뒤 입력과 같은 줄에서 순서대로 재생한다(718).
            self._spawn_queue[int(msg["pane"])].append(("ctl", (msg, writer)))
        elif op == "resize":
            pe = self.panes.get(int(msg["pane"]))
            if pe is not None and pe.pty is not None:
                pe.cols, pe.rows = int(msg["cols"]), int(msg["rows"])
                # 셀 픽셀(pytmux-793 S2): 서버가 셀 크기를 알 때만 `px` 가 온다. 모양이 틀리면 버린다.
                px = msg.get("px")
                pixels = None
                if (isinstance(px, list) and len(px) == 2
                        and all(type(v) is int and 0 <= v <= 0xFFFF for v in px)):
                    pixels = (px[0], px[1])
                with contextlib.suppress(OSError):
                    applied = (pe.pty.set_winsize(pe.rows, pe.cols, pixels) if pixels
                               else pe.pty.set_winsize(pe.rows, pe.cols))
                    switch = msg.get("switch")
                    if applied is not False and type(switch) is int and writer is self._writer:
                        self._send_resize_ack(writer, pe.pane_id, switch)
        elif op in ("pause", "resume"):
            pe = self.panes.get(int(msg["pane"]))
            if pe is not None and pe.pty is not None:
                with contextlib.suppress(OSError, AttributeError):
                    (pe.pty.pause_reader if op == "pause"
                     else pe.pty.resume_reader)()
        elif op == "signal":
            self._signal(int(msg["pane"]), msg.get("how", "terminate"))
        elif op == "close":
            # 서버가 패널을 은퇴시켰다 — 스스로 끝난 패널이면 남겨 둔 것도 놓는다(727).
            self._forget_reaped(int(msg["pane"]))
            self._close_pane(int(msg["pane"]))
        elif op == "owner":
            # 능력 목록(pytmux-727): 서버가 인증 뒤 곧바로 보내는 owner 에 답해 알린다.
            # (인증 직후 무조건 보내면 owner 를 안 보내는 날 클라의 첫 프레임 읽기가 깨진다.)
            # 옛 client 는 모르는 op 를 무시한다.
            with contextlib.suppress(Exception):
                writer.write(proto.encode_json({"op": "caps", "caps": ["tree"]}))
            # 소유 서버 pid 통지(R1). 인증 이후에만 도달하므로 무인가 위조는 불가.
            # 직전 소유자를 남겨 둔다 — 새 서버가 "내가 모르는 host 패널"을 prune 해도
            # 되는지(=직전 소유자가 죽었는지)를 list_reply 로 판정하게 한다(R5).
            pid = msg.get("pid")
            if isinstance(pid, int) and pid > 0:
                if self._owner_pid is not None and self._owner_pid != pid:
                    self._prev_owner_pid = self._owner_pid
                elif self._owner_pid is None:
                    self._prev_owner_pid = None
                self._owner_pid = pid
        elif op == "list":
            # prev_owner_alive: 직전 소유자 생존 여부(모르면 None). 새 서버는 이게
            # False 일 때만 미상 패널을 prune 한다(살아있는 다른 서버의 셸 파괴 금지).
            prev = self._prev_owner_pid
            # Windows 의 is_alive 는 tasklist 왕복(~100ms)이라 executor 로 뺀다 —
            # 재attach 임계경로에서 host 이벤트 루프(전 패널 I/O)를 막지 않게.
            prev_alive = None if prev is None else bool(
                await self.loop.run_in_executor(None, proc.is_alive, prev))
            await proto.write_frame(writer, proto.encode_json({
                "op": "list_reply",
                "prev_owner_pid": prev,
                "prev_owner_alive": prev_alive,
                "panes": [{"pane": pe.pane_id, "pid": pe.pid,
                           "cols": pe.cols, "rows": pe.rows, "alive": pe.alive,
                           "tree": self._pty_tree_capable(pe.pty),
                           "fwdq": self._pty_forwards_queries(pe.pty)}
                          for pe in self.panes.values()]
                # ★ 만드는 중인 패널도 싣는다(718 리뷰). 빠지면 재시작한 서버가 그 id 를
                #   다시 발급하고(host 는 중복 spawn 으로 버린다 → 새 패널이 옛 셸에 붙는다),
                #   prune 도 그 패널을 못 보고, `idle_only` probe 는 빈 목록을 보고 쓰이는
                #   host 를 내린다. pid 는 아직 모른다(-1).
                + [{"pane": pid, "pid": -1, "cols": c, "rows": r, "alive": True}
                   for pid, (c, r) in self._spawn_dims.items()
                   if pid not in self.panes]}))
        elif op == "ping":
            await proto.write_frame(writer, proto.encode_json({"op": "pong"}))
        elif op == "shutdown":
            # 서버의 '진짜' 종료(kill-server·SIGTERM — 재시작 아님): 모든 자식 셸을
            # 죽이고 host 도 내려간다(고아 OpenConsole/셸 방지). 재시작 경로는 이 op 를
            # 보내지 않으므로(연결만 끊음) host 가 살아 세션을 보존한다.
            # ⚠ **먼저 `_stop` 을 세운다**(pytmux-136): 그래야 만드는 중인 spawn 이
            #    착지하면서 "내려가는 중"을 보고 **등록하지 않고 스스로 닫는다**. 순서를
            #    뒤집으면 그 패널이 아래 정리 루프 뒤에 등록돼 자식이 고아로 남는다.
            if self._stop is not None:
                self._stop.set()
            await self._settle_spawns()
            for pid in list(self.panes):
                self._close_pane(pid)

    async def _shutdown_if_orphan(self, msg: dict, writer: asyncio.StreamWriter) -> None:
        stop = self._stop
        owner = self._owner_pid
        expected = msg.get("owner")
        orphan = self._token is not None and stop is not None and not stop.is_set() and self._writer is None and (
            (owner is None and not self.panes and not self._spawn_tasks)
            or (owner is not None and (expected is None or expected == owner)
                and proc.spawned_alive(owner) is False))
        if orphan:
            # Reserve shutdown before sending the reply or accepting another owner.
            self._cold_shutdown = True
            stop.set()
        with contextlib.suppress(ConnectionError, OSError):
            await proto.write_frame(writer, proto.encode_json({
                "op": "shutdown_reply", "ok": orphan,
            }))
        if orphan:
            await self._on_control({"op": "shutdown"}, writer)

    # ---- 패널 수명 ----
    def _start_spawn(self, msg: dict) -> None:
        """spawn op 을 받는다 — 리더를 붙잡지 않고 추적 태스크로 넘긴다(pytmux-718).

        ⛔ 대기열은 **여기서 동기로** 연다. 태스크 안에서 열면, 리더가 다음 프레임(그
        패널의 첫 입력)을 읽는 순간 대기열이 아직 없어 입력이 `_on_input` 에서 조용히
        버려진다(패널이 아직 `panes` 에 없으므로)."""
        pane_id = int(msg["pane"])
        # 같은 id 로 새 패널이 온다 = 서버가 옛 패널을 은퇴시켰다 — 남겨 둔 것을 놓는다(727).
        self._forget_reaped(pane_id)
        if pane_id in self.panes:
            self._track(self._reply_spawned(pane_id))   # 멱등 — 이미 있으면 다시 알린다
            return
        if pane_id in self._spawn_queue:
            return                                  # 만드는 중 — 그 작업이 회신한다
        self._spawn_queue[pane_id] = []
        self._spawn_dims[pane_id] = (int(msg.get("cols", 80)), int(msg.get("rows", 24)))
        self._track(self._spawn_and_reply(msg, pane_id))

    def _track(self, coro) -> None:
        """태스크를 붙잡아 둔다 — 안 붙잡으면 GC 가 도중에 거둔다(pytmux-410 과 같은 함정)."""
        task = self.loop.create_task(coro)
        self._spawn_tasks.add(task)
        task.add_done_callback(self._spawn_tasks.discard)

    @staticmethod
    def _send_resize_ack(writer, pane_id, switch):
        if writer is not None:
            with contextlib.suppress(OSError, RuntimeError):
                writer.write(proto.encode_json(
                    {"op": "resize_ack", "pane": pane_id, "switch": switch}))

    async def _reply_spawned(self, pane_id: int) -> None:
        pe = self.panes.get(pane_id)
        w = self._writer
        if w is None:
            return              # 연결이 없다 — 재연결한 서버는 list 로 pid 를 받는다
        with contextlib.suppress(Exception):
            msg = {"op": "spawned", "pane": pane_id, "pid": pe.pid if pe else -1}
            if pe is not None and self._pty_tree_capable(pe.pty):
                msg["tree"] = True          # 지원할 때만 싣는다(없으면 False — 옛 모양과 동일)
            if pe is not None and self._pty_forwards_queries(pe.pty):
                msg["fwdq"] = True          # 질의를 넘기는 호스트(919) — 없으면 서버는 안 답한다
            await proto.write_frame(w, proto.encode_json(msg))

    async def _spawn_and_reply(self, msg: dict, pane_id: int) -> None:
        """만들고 → 쌓인 프레임을 순서대로 재생하고 → `spawned` 를 알린다.

        만들다 **실패하면** `exit` 를 보내 서버가 그 패널만 걷게 한다. 종전에는 그
        예외가 연결 루프까지 올라가 **연결 전체가 끊겼다**(모든 패널이 재연결을 탔다)."""
        failed = False
        try:
            await self._spawn(msg)
        except Exception:
            failed = True
            with contextlib.suppress(Exception):
                traceback.print_exc(file=sys.stderr)
        queued = self._spawn_queue.pop(pane_id, [])
        self._spawn_dims.pop(pane_id, None)
        if pane_id in self.panes:
            for kind, item in queued:
                if kind == "data":
                    self._on_input(pane_id, item)
                else:
                    with contextlib.suppress(KeyError, ValueError, TypeError):
                        await self._on_control(*item)
        if failed:
            # 실패는 `exit` **하나**로만 알린다 — `spawned` 를 먼저 쓰면 그 drain 사이에
            # 연결이 바뀌어 «살아 있음»과 «끝남»이 서로 다른 서버로 갈라질 수 있다(718 리뷰).
            stopping = self._stop is not None and self._stop.is_set()
            if not stopping and self._writer is not None:
                with contextlib.suppress(Exception):
                    self._writer.write(proto.encode_json(
                        {"op": "exit", "pane": pane_id, "status": None}))
            return
        await self._reply_spawned(pane_id)

    async def _spawn(self, msg: dict):
        """패널 하나를 세운다. **만드는 일만 루프 밖에서** 한다(pytmux-136).

        # 왜 비동기인가

        `pty_backend.spawn` 은 동기이고, Windows 의 ConPTY 생성은 **~1.5초** 걸린다
        (실측 2026-08-04: `spawn` op 처리 0.138s→1.659s). 종전엔 그것이 이벤트 루프
        스레드에서 그대로 돌아, 그동안 host 가 **어떤 프레임도 안 읽고 안 썼다** — 새
        패널 하나를 여는 값을 **열려 있는 모든 패널이 함께** 치렀다(그 순간 전 세션의
        입출력이 멎는다). [[pytmux-134]] 의 경합도 이 창이 열어 준 것이었다.

        검증(argv 위생)은 **루프에서 그대로** 한다 — 값싸고, 밖으로 내보내면 손상
        프레임이 스레드를 하나 쓴다.

        # 만드는 동안 세상이 바뀐다 (이 함수가 조심하는 것)

        `await` 가 생긴 순간 그 사이에 다른 op 가 끼어들 수 있다. 셋을 막는다:
        ⑴ **같은 패널 중복 spawn** — `self.panes` 는 아직 비어 있으니 예약(`_spawning`)으로
           막는다. 안 막으면 PTY 두 개가 생기고 하나는 아무도 안 닫는다.
        ⑵ **만드는 중에 온 `shutdown`** — 다 만든 뒤 등록하면 그 자식은 고아가 된다.
           그래서 등록 전에 다시 보고, 내려가는 중이면 **방금 만든 것을 즉시 닫는다**.
        ⑶ 반대로 `shutdown` 쪽은 만들던 것이 **착지할 때까지 잠깐 기다린다**(`_settle_spawns`)
           — 안 기다리면 ⑵의 검사가 돌기도 전에 host 가 죽어 자식만 남는다.
        """
        pane_id = int(msg["pane"])
        if pane_id in self.panes or pane_id in self._spawning:
            return                       # 멱등(중복 spawn 무시 · 만드는 중도 포함)
        cols, rows = int(msg.get("cols", 80)), int(msg.get("rows", 24))
        # argv 는 **리스트/튜플의 str** 만 통과시킨다. 종전 `list(msg.get("argv") or [])`
        # 는 문자열을 받으면 `list("not-a-list")` = 글자별 리스트가 되어 **손상 프레임이
        # 실제 spawn 으로 이어졌다** — 문서화된 손상-프레임 드롭 계약(`except (KeyError,
        # ValueError, TypeError)`)이 `list(str)` 은 성공하므로 걸러 주지 못한다.
        # 레드팀 2026-07-31 실측: 인증 후 그 한 프레임이 Windows 에서 **host 를 응답
        # 정지**시켰다(프로세스는 생존 · ping 무응답). host 는 모든 패널의 셸 I/O 를
        # 들고 있어 그 정지는 곧 세션 전체 정지다(같은 사용자만 가능하므로 권한 상승은
        # 아니고 가용성 결함). 아래 spawn 이 **루프에서 동기로** 도는 구조는 그대로다
        # (_on_eof 의 reap 오프로드와 같은 축의 후속 과제 — 검수 문서 §5 관측 참조).
        raw = msg.get("argv")
        if not isinstance(raw, (list, tuple)):
            return
        argv = [a for a in raw if isinstance(a, str)]
        if not argv or len(argv) != len(raw):
            return
        # ── 여기부터가 느린 부분이다. 루프에서 내린다. ──────────────────────────
        self._spawning.add(pane_id)
        try:
            # 한 번에 하나씩(718 — 리더만 풀고 생성 순서는 종전 그대로). 차례를 기다리는
            # 동안 내려가기로 했으면 만들지 않는다.
            async with self._spawn_lock:
                if self._stop is not None and self._stop.is_set():
                    return
                pty = await self.loop.run_in_executor(
                    None,
                    functools.partial(pty_backend.spawn, argv, cols=cols, rows=rows,
                                      cwd=msg.get("cwd"), env=msg.get("env")))
        finally:
            self._spawning.discard(pane_id)
        # ⑵ 만드는 사이에 내려가기로 했으면 **등록하지 않고 바로 닫는다** — 등록하면
        #    이미 지나간 정리 루프가 이 패널을 못 봐서 자식이 고아로 남는다.
        if (self._stop is not None and self._stop.is_set()) or pane_id in self.panes:
            close = self._close_pty(pty, reaped=True)
            if close is not None:
                await asyncio.wait({close})
            return
        pe = _PaneEntry(pane_id, pty, cols, rows, getattr(pty, "pid", -1))
        self.panes[pane_id] = pe
        pty.start_reader(
            self.loop,
            lambda d, pid=pane_id: self._on_output(pid, d),
            lambda pid=pane_id: self._on_eof(pid))

    async def _settle_spawns(self, timeout: float = _SPAWN_SETTLE_TIMEOUT):
        """만들고 있는 패널이 **착지할 때까지** 잠깐 기다린다(pytmux-136 ⑶).

        종료 경로가 이걸 안 하면, 아직 `self.panes` 에 없는 패널의 자식이 정리 루프를
        그냥 지나쳐 **고아로 남는다**. 상한이 있다 — 종료가 남의 사정으로 영영 멈추면
        안 된다(넘으면 그냥 진행한다)."""
        deadline = self.loop.time() + timeout
        # 대기열도 본다(718) — spawn op 을 받았지만 태스크가 아직 `_spawning` 에 안 올라간
        # 찰나가 있다.
        while (self._spawning or self._spawn_queue) and self.loop.time() < deadline:
            await asyncio.sleep(0.02)

    def _on_output(self, pane_id: int, data: bytes):
        """자식 출력: 서버 연결돼 있으면 'D' 프레임 즉시 전송, 아니면 pending 에 버퍼링."""
        pe = self.panes.get(pane_id)
        if pe is None:
            return
        w = self._writer
        if w is not None:
            # 핫패스: drain 안 하고 transport 버퍼에 흘린다(백프레셔는 pause/resume).
            with contextlib.suppress(Exception):
                w.write(proto.encode_data(pane_id, data))
            return
        pe.pending += data
        if len(pe.pending) > _PENDING_MAX:
            del pe.pending[:len(pe.pending) - _PENDING_MAX]

    def _on_eof(self, pane_id: int):
        # M1: reap(block=True)를 이벤트 루프 스레드(여기 — backend 가
        # call_soon_threadsafe 로 부른다)에서 직접 호출하면, 자식이 EOF 직후 즉시
        # 안 끝날 때(conhost 정리 지연 등) 루프가 막혀 **전 패널 I/O 가 정지**한다.
        # 블로킹 reap 을 별도 코루틴+executor 로 오프로드해 루프를 비운다.
        if self.panes.get(pane_id) is not None:
            self.loop.create_task(self._finish_eof(pane_id))

    async def _finish_eof(self, pane_id: int):
        pe = self.panes.get(pane_id)
        if pe is None:
            return
        status = None
        if pe.pty is not None:
            try:
                status = await self.loop.run_in_executor(
                    None, lambda p=pe.pty: p.reap(block=True))
            except Exception:
                status = None
        if self.panes.get(pane_id) is not pe:
            return
        pe.alive = False
        pe.exit_status = status
        w = self._writer
        if w is not None:
            with contextlib.suppress(Exception):
                w.write(proto.encode_json(
                    {"op": "exit", "pane": pane_id, "status": status}))
        pty = pe.pty
        self._close_pane(pane_id, reaped=True)
        if pty is not None:
            self._remember_reaped(pane_id, pty)

    def _remember_reaped(self, pane_id: int, pty) -> None:
        """스스로 끝난 패널의 pty 를 유예 동안 쥔다(pytmux-727 갈래 2). 기한 지난 것은 버린다."""
        now = self.loop.time()
        for pid, (_p, until) in list(self._reaped.items()):
            if until <= now:
                self._reaped.pop(pid, None)
        self._reaped[pane_id] = (pty, now + pty_backend.REAPED_TREE_GRACE)

    def _forget_reaped(self, pane_id: int) -> None:
        ent = self._reaped.pop(pane_id, None)
        if ent is not None:
            rel = getattr(ent[0], "release_kept_job", None)
            if rel is not None:
                with contextlib.suppress(Exception):
                    rel()

    def _take_reaped(self, pane_id: int):
        # `__new__` 로 만든 대역(test_close_tab)에는 칸이 없다.
        ent = getattr(self, "_reaped", {}).pop(pane_id, None)
        if ent is None or ent[1] <= self.loop.time():
            return None
        return ent[0]

    def _tree_after_reap(self, pane_id: int, pty) -> None:
        """서버가 exit 를 보기 전에 정한 close-tab 이 스스로 끝난 패널로 왔다(pytmux-727 갈래 2).

        남겨 둔 Job 으로 손자까지 끝내고 그 결과를 답한다. 그럴 길이 없으면(POSIX · pywinpty ·
        Job 없음 · 유예 지남) **ok=False** — 셸은 스스로 끝났지만 tree 는 안 걸렸다. ⛔ None
        («이미 없음») 으로 답하지 않는다: 서버는 None 을 알림 없이 넘긴다.
        ⛔ POSIX 에서 거둔 pid 로 그룹 시그널을 쏘지 않는다(PID 재사용) — Job 핸들만 안전하다."""
        if not (pty_backend.IS_WINDOWS and self._pty_tree_capable(pty)):
            self._send_tree_closed(pane_id, False)
            return
        try:
            done = pty_backend.begin_pty_close(pty, reap=False, tree=True)
            fut = pty_backend.track_pty_close(self.loop, self._closes, done)
        except Exception:
            self._send_tree_closed(pane_id, False)
            return
        fut.add_done_callback(
            lambda f, p=pane_id, t=pty: self._send_tree_closed(
                p, self._tree_ok(f, t) is True))

    def _signal(self, pane_id: int, how: str):
        if how == "tree":
            # close-tab(pytmux-722): 앱·셸·손자 전부를 끝내고 패널을 닫는다. 끝내기는
            # 블로킹이라 닫기 작업 스레드에서 한다. 뒤따르는 close 는 없는 패널이라 무시된다.
            # 옛 host 는 이 how 를 모르고 terminate 로 떨어진다(아래 줄).
            had = pane_id in self.panes
            pe0 = self.panes.get(pane_id)
            pty0 = pe0.pty if pe0 is not None else None
            if not had:
                reaped = self._take_reaped(pane_id)
                if reaped is not None:
                    self._tree_after_reap(pane_id, reaped)   # 셸이 막 스스로 끝났다(727 갈래 2)
                else:
                    self._send_tree_closed(pane_id, None)   # 이미 없는 패널 — 미확인 집합을 비운다
                return
            res = self._close_pane(pane_id, tree=True)
            if res is not None and hasattr(res, "add_done_callback"):
                res.add_done_callback(
                    lambda f, p=pane_id, t=pty0: self._send_tree_closed(
                        p, self._tree_ok(f, t)))
            else:
                self._send_tree_closed(pane_id, res if isinstance(res, bool) else None)
            return
        pe = self.panes.get(pane_id)
        if pe is None or pe.pty is None:
            return
        with contextlib.suppress(OSError):
            (pe.pty.kill if how == "kill" else pe.pty.terminate)()

    @staticmethod
    def _pty_forwards_queries(pty) -> bool:
        """이 패널의 ConPTY 호스트가 자식의 단말 질의를 넘기나(pytmux-919 · 번들 OpenConsole).
        서버가 그 패널의 DA1·DSR·CPR 에 답할지를 이 값으로 정한다 — 모르면 False(= 안 답한다)."""
        return getattr(pty, "forwards_queries", False) is True

    @staticmethod
    def _pty_tree_capable(pty) -> bool:
        """이 패널의 pty 가 tree 닫기를 지원하나(pytmux-727). 메서드가 없으면 False."""
        fn = getattr(pty, "tree_capable", None)
        if fn is None:
            return False
        try:
            return bool(fn())
        except Exception:
            return False

    @staticmethod
    def _tree_ok(fut, pty=None):
        """닫기 Future 의 결과 → ok. Windows 닫기 작업은 값을 안 돌려주므로 패널 pty 가
        적어 둔 `tree_result`(Job 이 비었나)를 본다."""
        try:
            r = fut.result()
        except BaseException:
            return None
        if not isinstance(r, bool):
            r = getattr(pty, "tree_result", None)
        return r if isinstance(r, bool) else None

    def _send_tree_closed(self, pane_id: int, ok) -> None:
        """tree 요청 완료 회신(pytmux-727). ok=None 은 «확인 못 함/이미 없음»."""
        w = getattr(self, "_writer", None)
        if w is None:
            return
        with contextlib.suppress(Exception):
            w.write(proto.encode_json(
                {"op": "tree_closed", "pane": int(pane_id), "ok": ok}))

    def _close_pane(self, pane_id: int, *, reaped: bool = False, tree: bool = False):
        pe = self.panes.pop(pane_id, None)
        if pe is None or pe.pty is None:
            return None
        return self._close_pty(pe.pty, reaped=reaped, tree=tree)

    def _close_pty(self, pty, *, reaped, tree=False):
        if pty_backend.IS_WINDOWS:
            done = pty_backend.begin_pty_close(pty, reap=not reaped, tree=tree)
            return pty_backend.track_pty_close(self.loop, self._closes, done)
        ok = None
        if tree:
            with contextlib.suppress(Exception):
                r = pty.kill_tree()
                ok = r if isinstance(r, bool) else None
        with contextlib.suppress(Exception):
            pty.stop_reader()
        with contextlib.suppress(Exception):
            pty.close()
        if not reaped:
            with contextlib.suppress(Exception):
                pty.reap(block=False)
        return ok

    # ---- 고아 워치독(R1) ----
    async def _orphan_watchdog(self):
        """소유 서버가 죽었는데 grace 안에 새 서버가 안 붙으면 스스로 내려간다.

        판정은 **서버 연결이 없는 동안에만** 돈다(연결 중이면 즉시 리셋). 소유자가
        살아 있으면(재연결 백오프·일시 웨지) 절대 죽지 않는다 — 살아있는 세션을 host 가
        임의로 파괴하는 일이 없어야 한다. 소유자를 한 번도 못 받은 host(=서버가 연결
        전에 죽었거나 폴백으로 돌아선 경우)도 grace 후 회수한다(ensure_connected 의
        연결 예산이 6초라 grace 60초는 넉넉한 마진)."""
        grace = orphan_grace()
        if grace <= 0:
            return
        # 폴 간격은 grace 에 종속(짧은 grace = 테스트). 프로덕션 기본(60s)에선 5s.
        interval = min(_WATCH_INTERVAL, max(0.05, grace / 4.0))
        strikes = 0
        while True:
            await asyncio.sleep(interval)
            idle = self._idle_since
            if idle is None or self._writer is not None:
                strikes = 0
                continue                       # 서버가 붙어 있다 — 대상 아님
            if self.loop.time() - idle < grace:
                continue
            owner = self._owner_pid
            if owner is not None:
                alive = await self.loop.run_in_executor(
                    None, proc.is_alive, owner)
                if alive:
                    strikes = 0
                    continue                   # 소유자 생존 → 재연결을 기다린다
                # 사망 판정은 **연속 2회**여야 한다: Windows 의 is_alive 는 tasklist
                # 왕복이라 타임아웃/일시 실패가 곧 False 다(proc._win_is_alive). 한 번의
                # 오탐으로 **살아있는 세션의 셸을 전부 죽이는** 것은 이 워치독이 막으려는
                # 사고보다 훨씬 나쁘다 — 한 인터벌 늦더라도 두 번 확인한다.
                strikes += 1
                if strikes < 2:
                    continue
            # 고아 확정: 패널(자식 셸)까지 정리하고 serve 를 끝낸다.
            sys.stderr.write(
                f"pytmux ptyhost: 소유 서버(pid={owner}) 부재 {grace:.0f}s 초과 "
                f"— 패널 {len(self.panes)}개를 닫고 종료합니다\n")
            # shutdown op 와 **같은 순서**다(pytmux-136): `_stop` 을 먼저 세워 만드는
            # 중인 패널이 스스로 닫게 하고, 착지를 기다린 뒤 정리한다.
            if self._stop is not None:
                self._stop.set()
            await self._settle_spawns()
            for pid in list(self.panes):
                self._close_pane(pid)
            return

    # ---- 데몬 본체 ----
    async def serve(self, endpoint: str, portfile: str | None = None,
                    tokenfile: str | None = None, pidfile: str | None = None):
        self._stop = asyncio.Event()
        # 토큰을 **listen 전에** 0600 으로 게시한다(메인 서버와 동일 순서) — 서버가
        # 소켓/포트파일을 보고 연결할 즈음엔 토큰이 이미 존재한다(M1).
        if tokenfile:
            self._token = secrets.token_hex(32)
            with contextlib.suppress(Exception):
                with ipc.open_private(tokenfile) as f:
                    f.write(self._token)
        kind = ipc.parse_endpoint(endpoint)
        if kind[0] == "unix":
            with contextlib.suppress(FileNotFoundError):
                os.unlink(kind[1])
            self._server = await asyncio.start_unix_server(
                self._handle_conn, path=kind[1])
            with contextlib.suppress(OSError):   # 메인 서버와 동형: 소켓 0600 으로 좁힘
                os.chmod(kind[1], 0o600)
            with contextlib.suppress(OSError):
                self._sock_ino = os.stat(kind[1]).st_ino
        else:
            self._server = await asyncio.start_server(
                self._handle_conn, host=kind[1], port=kind[2])
            # 에페메럴 포트(0)면 실제 바인드 포트를 portfile 에 적어 서버가 연결하게 한다.
            if portfile:
                with contextlib.suppress(Exception):
                    port = self._server.sockets[0].getsockname()[1]
                    with ipc.open_private(portfile) as f:
                        f.write(str(port))
                    self._published_port = port
        # 내 pid 를 게시한다(R3): 다음 서버의 "host 가 이미 떠 있나" 판정을 **파일 존재**
        # (죽은 host 의 잔재도 있다고 오판 → prespawn 스킵)에서 **pid 생존**으로 올리고,
        # `pytmux kill-server` 가 서버 부재 시 잔존 host 를 겨냥할 수 있게 한다(R4).
        if pidfile:
            with contextlib.suppress(Exception):
                with ipc.open_private(pidfile) as f:
                    f.write(str(os.getpid()))
                self._published_pid = os.getpid()
        # 소유 서버가 아직 안 붙은 상태를 워치독 기산점으로 둔다 — 서버가 연결 전에
        # 죽거나 폴백으로 돌아서면(P3) 이 host 는 아무도 안 쓰므로 grace 후 회수된다.
        self._idle_since = self.loop.time()
        self._watchdog = self.loop.create_task(self._orphan_watchdog())
        # serve_forever 대신 stop 이벤트 대기 — shutdown op 로 질서있게 내려간다.
        # `async with server` 는 쓰지 않는다(__aexit__ 의 wait_closed 가 열린 연결을
        # 기다려 hang). stop 시 서버와 현재 연결을 명시적으로 닫는다.
        serving = asyncio.ensure_future(self._server.serve_forever())
        try:
            await self._stop.wait()
        finally:
            # ⛔ **`await serving` 을 무한정 기다리지 않는다**(pytmux-134). 바로 위 주석이
            #    `async with server` 를 피한 이유가 `wait_closed` 인데, **`serve_forever()`
            #    의 취소 경로도 같은 자리로 들어간다** — 실측(2026-08-04)에서 serve 는
            #    `await serving` 에, 그 serving 은 `serve_forever → wait_closed` 에 잠겨
            #    있었다. `wait_closed` 는 **열린 연결이 전부 끝나야** 풀리는데, 하필
            #    `shutdown` 을 물어다 준 그 연결이 열려 있다. 그래서 host 는 shutdown 을
            #    정상 처리하고도(패널 정리 4ms, `_stop` set 확인) 죽지 않고 ping 을 계속
            #    받았다 — **종료가 피어의 선의에 달려 있었다.**
            #    서버를 **먼저 닫아** 새 연결을 끊고, serving 은 짧게만 기다린다(취소가
            #    안 끝나도 아래 정리와 os._exit 로 결정적으로 내려간다).
            self._server.close()
            serving.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await asyncio.wait_for(serving, _SERVING_CANCEL_TIMEOUT)
            if self._watchdog is not None:
                self._watchdog.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await self._watchdog
                self._watchdog = None
            # ★ 만들던 패널이 착지할 때까지 기다린다(718 리뷰). spawn 이 리더를 안 붙잡으므로
            #   같은 연결에서 `spawn` 바로 뒤 `shutdown` 이 오면, 여기서 그냥 내려가 `main()`
            #   의 os._exit 가 «방금 만든 PTY 를 닫는 코드»보다 먼저 돌 수 있다(자식 고아).
            #   착지한 spawn 은 `_stop` 을 보고 스스로 닫는다 · 상한이 있다.
            await self._settle_spawns()
            if self._spawn_tasks:
                with contextlib.suppress(Exception):
                    await asyncio.wait(list(self._spawn_tasks),
                                       timeout=_SPAWN_SETTLE_TIMEOUT)
            for pid in list(self.panes):    # 착지가 정리 루프 뒤에 등록된 것까지
                self._close_pane(pid)
            await pty_backend.settle_pty_closes(self.loop, self._closes)
            self._server.close()
            if self._writer is not None:    # 연결된 서버에 EOF(크래시/종료 알림)
                with contextlib.suppress(Exception):
                    self._writer.close()
            # 질서 종료 시 내가 게시한 portfile/tokenfile 을 지운다(내용이 내 것일
            # 때만 — 이미 새 host 가 다시 게시했으면 건드리지 않는다). stale 포트
            # 파일이 남으면 다음 서버 기동의 prespawn_host 가 host 가 있는 줄 알고
            # 건너뛰고, ensure_connected 의 첫 재연결 시도가 죽은 루프백 포트
            # connect 타임아웃(Windows 는 즉답 거절이 없다 — ipc 주석)을 태워
            # 콜드 스타트를 늦춘다. best-effort(os._exit 크래시 종료는 못 지움 —
            # 그 경우는 ensure_connected 폴링이 흡수).
            self._cleanup_published(portfile, tokenfile, pidfile)
            # unix 소켓 파일도 내 것이면 지운다(pytmux-1093). asyncio 는 3.13 부터만 스스로
            # 지운다 — 3.12 이하에서는 남아서 콜드 재시작이 «아직 안 끝났다» 로 시간 초과했다.
            if kind[0] == "unix" and self._sock_ino is not None:
                with contextlib.suppress(OSError):
                    if os.stat(kind[1]).st_ino == self._sock_ino:
                        os.unlink(kind[1])

    def _cleanup_published(self, portfile: str | None,
                           tokenfile: str | None,
                           pidfile: str | None = None) -> None:
        for path, mine in ((portfile, self._published_port),
                           (tokenfile, self._token),
                           (pidfile, self._published_pid)):
            if not path or mine is None:
                continue
            try:
                with open(path, "r", encoding="utf-8") as f:
                    if f.read().strip() != str(mine):
                        continue           # 새 host 의 게시물 — 보존
                os.unlink(path)
            except OSError:
                pass


def main(argv=None) -> int:
    # 파이프/파일로 물린 stdio 가 로캘 코덱(cp1252 등)이면 한국어 --help·오류 메시지를 쓰다
    # UnicodeEncodeError 로 죽는다(pytmux-822). launcher 와 같은 처방 — 진짜 콘솔은 건드리지 않는다.
    for _stream in (sys.stdout, sys.stderr):
        try:
            if not _stream.isatty():
                _stream.reconfigure(encoding="utf-8", errors="backslashreplace")
        except (AttributeError, ValueError, OSError):
            pass
    ap = argparse.ArgumentParser(description="pytmux PTY host 데몬")
    ap.add_argument("--endpoint", required=True,
                    help="리슨 엔드포인트(unix 경로 또는 tcp:host:port)")
    ap.add_argument("--portfile", default=None,
                    help="tcp 에페메럴 포트일 때 실제 포트를 적을 파일")
    ap.add_argument("--tokenfile", default=None,
                    help="연결 인증 토큰을 게시할 0600 파일(M1)")
    ap.add_argument("--pidfile", default=None,
                    help="내 pid 를 게시할 파일(중복 host 방지·고아 회수, R3/R4)")
    args = ap.parse_args(argv)

    # Windows(host 모드 기본)에선 패널 spawn 이 이 프로세스에서 일어난다. ConPTY 워밍
    # 풀을 host 에서도 켜, 비-UTF-8 OEM(cp949/932) 시스템의 콘솔 CP UTF-8 강제(chcp
    # helper, force_utf8_codepage)를 **풀 채움 시점(백그라운드)**에 미리 치른다 —
    # 안 켜면 _spawn 이 매 패널마다 그 동기 helper(수십 ms~1.5s)를 host 이벤트 루프에서
    # 기다려 전 패널 출력이 멈춘다(코드검수 2026-07-10 M-2: run_server 만 enable_pool 을
    # 불러 host 프로세스엔 미적용이던 갭). 비-Win/미지원/pywinpty 강제 시 enable_pool 은
    # 스스로 no-op.
    with contextlib.suppress(Exception):
        from . import conpty
        conpty.enable_pool()

    async def _run():
        host = PtyHost()
        await host.serve(args.endpoint, portfile=args.portfile,
                         tokenfile=args.tokenfile, pidfile=args.pidfile)

    # `asyncio.run` 대신 **수동 루프**를 돌린다. asyncio.run 은 코루틴 완료 후 graceful
    # cleanup(_cancel_all_tasks + shutdown_asyncgens + **shutdown_default_executor**)을
    # 하는데, 그중 shutdown_default_executor 가 기본 ThreadPoolExecutor 스레드를 **join**
    # 한다. host 는 `_on_eof` 에서 `reap(block=True)` 를 기본 executor 로 오프로드하므로
    # (§ _reap_offload), 종료 시점에 그 블로킹 reap 이 in-flight 면 Windows 에서 느리게
    # 죽는 ConPTY 자식을 기다리는 스레드 join 이 20s+ 걸려, 아래 os._exit 도달이 지연되고
    # host 가 고아로 관측됐다(CI flaky test_real_host_shutdown_…, windows-3.12 단일셀).
    # serve() 코루틴이 반환하면 질서있는 정리(패널 stop_reader/close·서버/writer close)는
    # **이미 끝났으므로**, 그 graceful cleanup(executor join)을 건너뛰고 즉시 강제 종료해
    # 결정적으로 내린다. (main 은 오직 `python -m pytmuxlib.ptyhost` 분리 프로세스로만
    # 실행돼 in-process 호출이 없으므로 os._exit 가 안전하다 — 인프로세스 host 는 serve()
    # 를 직접 await 하고 이 main 을 안 탄다.)
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    code = 0
    try:
        loop.run_until_complete(_run())
    except KeyboardInterrupt:
        pass
    except Exception:
        traceback.print_exc()            # serve 중 오류는 남기되 종료는 아래에서 강제
        code = 1
    # 풀에 남은 미사용 의사콘솔(OpenConsole 호스트)을 닫아 고아를 막는다(run_server 대칭).
    with contextlib.suppress(Exception):
        from . import conpty
        conpty._pool_drain()
    with contextlib.suppress(Exception):
        sys.stdout.flush()
        sys.stderr.flush()
    os._exit(code)


if __name__ == "__main__":
    sys.exit(main())
