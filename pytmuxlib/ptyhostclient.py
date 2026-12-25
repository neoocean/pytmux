"""서버측 PTY host 클라이언트 + 원격 PtyProcess 프록시 — Windows 세션유지 재시작 옵션 C P3.

서버는 `PtyHostClient` 로 host(`ptyhost.PtyHost`)에 연결해 패널을 구동한다. 각 패널은
`_RemotePtyProcess`(= `pty_backend.PtyProcess` 표면 구현)로 표현되며, 모든 호출을 host RPC
로 포워딩한다. 서버는 패널을 **pane_id(서버 할당)**로 참조하므로, host 의 실제 자식 pid 와
무관하게 서버 재시작을 가로질러 안정적 식별이 가능하다(재연결 후 `list_panes` 로 재바인딩).

연결은 단일 멀티플렉싱 스트림이다: host→서버 출력('D' 프레임)을 `_read_loop` 가 디먹스해
패널별 on_data 콜백으로 dispatch 하고, 제어/이벤트('J' JSON)는 spawned/exit/list_reply/pong
으로 처리한다. 콜백은 **이벤트 루프 스레드**에서 호출된다(_read_loop 가 asyncio 태스크).
"""
from __future__ import annotations

import asyncio
import contextlib
import os
import socket
import time
import traceback

from . import ipc, pty_backend, ptyhostproto as proto

# M2 keepalive: host 가 half-open(데이터도 FIN 도 안 보내는 좀비/웨지) 상태면 read 가
# 영원히 await 해 연결 회수·재연결 감지가 막힌다. 주기적으로 ping 을 보내고(host 는
# pong 회신), 마지막 수신 후 _IDLE_TIMEOUT 동안 아무 프레임(데이터·pong 포함)도 없으면
# 연결을 끊긴 것으로 간주해 reader 를 깨운다.
# 미확인 tree 요청(pytmux-727): endpoint -> {pane_id: 보낸 시각}. 재연결 시 재전송한다.
_UNCONFIRMED_TREE: dict = {}
_TREE_RESEND_TTL = 300.0
_PING_INTERVAL = 10.0
_IDLE_TIMEOUT = 30.0


class PtyHostError(Exception):
    pass


class PtyHostClient:
    """host 와의 단일 연결을 관리한다. 패널 다수를 pane_id 로 멀티플렉싱."""

    def __init__(self, loop=None):
        self.loop = loop or asyncio.get_event_loop()
        self.reader: asyncio.StreamReader | None = None
        self.writer: asyncio.StreamWriter | None = None
        self.host_pid = -1
        self._cb: dict[int, tuple] = {}          # pane_id -> (on_data, on_eof)
        self._resize_ack: dict[int, object] = {}
        self._pid: dict[int, int] = {}
        self._exit: dict[int, object] = {}
        self._alive: set[int] = set()
        self._list_waiters: list[asyncio.Future] = []
        self._read_task: asyncio.Task | None = None
        self._ka_task: asyncio.Task | None = None  # M2 keepalive 워치독
        self._last_recv = 0.0                      # 마지막 프레임 수신 시각(monotonic)
        self._on_lost = None                     # 연결 끊김 콜백(P5/P6 재연결)
        self.host_caps: set[str] = set()         # host 가 알린 능력(pytmux-727)
        self._tree_pane: dict[int, bool] = {}    # pane -> host 가 알린 tree 지원
        # pane -> host 가 알린 «호스트가 단말 질의를 넘긴다»(pytmux-919 · 옛 host 는 안 싣는다 = False)
        self._fwdq_pane: dict[int, bool] = {}
        self._endpoint = None
        # 서버가 알림용으로 거는 콜백: on_tree_closed(pane_id, ok)  (ok: True/False/None)
        self.on_tree_closed = None
        # tree 를 요청한 패널 중 host 가 `exit` 를 먼저 보낸 것(pytmux-727 갈래 2). host 는 한
        # 패널에 대해 tree 닫기와 자연 종료 `exit` 중 **하나만** 낸다 — exit 가 보였다면 그
        # 패널은 tree 전에 스스로 끝났다. 옛(727 시기) host 는 그때 ok=None 으로 답하므로
        # 여기서 False(«셸만 끝났다»)로 읽어 알림을 낸다. 새 host 는 bool 로 답한다.
        self._exit_before_tree: set[int] = set()
        self.prev_owner_alive = None             # 직전 host 소유자 생존(list_reply, R5)

    async def connect(self, endpoint: str, token: str | None = None):
        kind = ipc.parse_endpoint(endpoint)
        self._endpoint = endpoint
        if kind[0] == "unix":
            # PTYH-2(검수 2026-07-17, 재평가 07-25): **토큰을 보내기 전에** 이 소켓이
            # 우리 것인지 확인한다 — 다른 사용자가 경로를 선점하면 auth 프레임을 그대로
            # 수확할 수 있다. fail-closed(예외 → 연결 안 함). Windows(TCP)에는 등가
            # 검사가 없어 상호인증 전까지 열려 있다(검수 문서 §10).
            _vs = getattr(ipc, "validate_local_socket", None)
            if _vs is not None:
                _vs(kind[1])
            r, w = await asyncio.open_unix_connection(kind[1])
        else:
            r, w = await asyncio.open_connection(kind[1], kind[2])
        self.reader, self.writer = r, w
        f = await proto.read_frame(r)
        if not f or f[0] != "json" or f[1].get("op") != "hello":
            raise PtyHostError(f"host hello 미수신: {f!r}")
        self.host_pid = f[1].get("pid", -1)
        # 인증 토큰을 **첫 프레임**으로 보낸다(M1) — host 가 채택·구동 전에 검증한다.
        if token is not None:
            ok = await proto.write_frame(
                w, proto.encode_json({"op": "auth", "token": token}))
            if not ok:
                raise PtyHostError("host 인증 프레임 전송 실패")
        # 소유자 통지(R1): host 의 고아 워치독이 "내 서버가 죽었는가"를 이 pid 로 판정한다.
        # 인증 **뒤에** 보낸다 — host 는 인증 전 프레임을 auth 로만 읽는다.
        await proto.write_frame(
            w, proto.encode_json({"op": "owner", "pid": os.getpid()}))
        self._last_recv = time.monotonic()
        # 단절 전에 보낸 미확인 tree 요청을 다시 보낸다(pytmux-727). 새 host 라 패널이
        # 없으면 host 가 tree_closed ok=null 로 답해 집합이 빈다.
        self.resend_unconfirmed_tree()
        self._read_task = self.loop.create_task(self._read_loop())
        self._ka_task = self.loop.create_task(self._keepalive_loop())

    async def _keepalive_loop(self):
        """M2: 주기적 ping + idle 워치독. host 가 half-open/웨지로 데이터도 FIN 도
        안 보내면 read 가 영원히 await 한다 — 이를 끊어 재연결/회수가 진행되게 한다.
        건강한 host 는 ping 에 pong 으로 답해 _last_recv 가 갱신되므로 끊기지 않는다."""
        try:
            while True:
                await asyncio.sleep(_PING_INTERVAL)
                if time.monotonic() - self._last_recv > _IDLE_TIMEOUT:
                    # 응답 없는 좀비 연결 → reader 를 깨워 _handle_lost 로 보낸다.
                    if self.reader is not None:
                        self.reader.feed_eof()
                    if self.writer is not None:
                        with contextlib.suppress(Exception):
                            self.writer.close()
                    return
                self._send(proto.encode_json({"op": "ping"}))
        except asyncio.CancelledError:
            raise
        except Exception:
            pass

    async def _read_loop(self):
        try:
            while True:
                f = await proto.read_frame(self.reader)
                if f is None:
                    break
                self._last_recv = time.monotonic()
                # H2: 프레임 처리(패널 콜백/JSON 디스패치) 예외를 **프레임 단위로**
                # 격리한다. 종전엔 한 패널의 콜백/렌더 버그가 이 루프를 끊어
                # _handle_lost → host 는 멀쩡한데 전 패널 연결이 죽은 것으로 오인
                # (+ 무로깅 pass 라 추적 불가)하던 증폭을 막는다. 진짜 단절 신호는
                # read_frame→None(아래 break) 와 read 자체의 예외(바깥 except)뿐이다.
                try:
                    if f[0] == "data":
                        cb = self._cb.get(f[1])
                        if cb and cb[0]:
                            cb[0](f[2])
                    else:
                        self._dispatch_json(f[1])
                except Exception:
                    traceback.print_exc()      # 콜백 버그 가시화(무음 pass 금지)
        except asyncio.CancelledError:
            raise
        except Exception:
            pass
        finally:
            self._handle_lost()

    def _dispatch_json(self, msg: dict):
        op = msg.get("op")
        if op == "caps":
            caps = msg.get("caps")
            self.host_caps = {c for c in caps if isinstance(c, str)} \
                if isinstance(caps, list) else set()
        elif op == "tree_closed":
            pane = int(msg["pane"])
            _UNCONFIRMED_TREE.get(self._endpoint, {}).pop(pane, None)
            ok = msg.get("ok")
            if pane in self._exit_before_tree:
                self._exit_before_tree.discard(pane)
                if ok is None:
                    ok = False
            cb = self.on_tree_closed
            if cb is not None:
                cb(pane, ok)
        elif op == "spawned":
            pane = int(msg["pane"])
            self._exit_before_tree.discard(pane)
            self._tree_pane[pane] = bool(msg.get("tree", False))
            self._fwdq_pane[pane] = msg.get("fwdq") is True
            self._pid[pane] = int(msg.get("pid", -1))
            self._alive.add(pane)
        elif op == "exit":
            pane = int(msg["pane"])
            if pane in _UNCONFIRMED_TREE.get(self._endpoint, {}):
                self._exit_before_tree.add(pane)     # tree 요청이 이 exit 와 엇갈렸다(727)
            self._exit[pane] = msg.get("status")
            self._alive.discard(pane)
            cb = self._cb.get(pane)
            if cb and cb[1]:
                cb[1]()
        elif op == "resize_ack":
            switch = msg.get("switch")
            cb = self._resize_ack.get(msg.get("pane"))
            if cb is not None and type(switch) is int:
                cb(switch)
        elif op == "list_reply":
            panes = msg.get("panes", [])
            # 직전 소유자 생존 여부(R5): 서버는 이게 명시적으로 False 일 때만 자기가
            # 모르는 host 패널을 prune 한다(살아있는 다른 서버의 셸을 죽이지 않게).
            self.prev_owner_alive = msg.get("prev_owner_alive")
            # reattach(서버 재시작) 후엔 기존 패널의 'spawned' 프레임이 다시 오지
            # 않으므로 list_reply 로 pid/alive 매핑을 재구성한다 — 안 그러면
            # pane.pty.pid=-1 이라 ncd·default-path=current 가 재시작 후 기존
            # 패널에서 현재 디렉토리(cwd)를 못 찾는다(_pane_cwd 가 셸 pid 를 못 얻음).
            for p in panes:
                pane = int(p.get("pane", -1))
                if pane >= 0:
                    self._pid[pane] = int(p.get("pid", -1))
                    self._tree_pane[pane] = bool(p.get("tree", False))
                    self._fwdq_pane[pane] = p.get("fwdq") is True
                    if p.get("alive"):
                        self._alive.add(pane)
            for fut in self._list_waiters:
                if not fut.done():
                    fut.set_result(panes)
            self._list_waiters.clear()

    def _handle_lost(self):
        if self._ka_task is not None:        # keepalive 워치독도 멈춘다(M2)
            self._ka_task.cancel()
        for fut in self._list_waiters:
            if not fut.done():
                fut.set_exception(PtyHostError("host 연결 끊김"))
        self._list_waiters.clear()
        if self._on_lost is not None:
            with contextlib.suppress(Exception):
                self._on_lost()

    # ---- 송신(전부 fire-and-forget; spawn 회신 pid 는 비동기로 도착) ----
    def _send(self, raw: bytes):
        if self.writer is not None:
            with contextlib.suppress(Exception):
                self.writer.write(raw)

    def spawn(self, pane_id, argv, cols, rows, cwd=None, env=None):
        self._send(proto.encode_json(
            {"op": "spawn", "pane": int(pane_id), "argv": list(argv),
             "cols": int(cols), "rows": int(rows), "cwd": cwd, "env": env}))

    def send_input(self, pane_id, data: bytes):
        self._send(proto.encode_data(int(pane_id), data))

    def resize(self, pane_id, cols, rows, *, switch=None, pixels=None):
        msg = {"op": "resize", "pane": int(pane_id),
               "cols": int(cols), "rows": int(rows)}
        if pixels:
            # 셀 픽셀 크기를 아는 클라가 있을 때만(pytmux-793 S2) — 옛 host 는 칸을 모르고 버린다.
            msg["px"] = [int(pixels[0]), int(pixels[1])]
        if switch is not None:
            msg["switch"] = switch
        self._send(proto.encode_json(msg))

    def pause(self, pane_id):
        self._send(proto.encode_json({"op": "pause", "pane": int(pane_id)}))

    def resume(self, pane_id):
        self._send(proto.encode_json({"op": "resume", "pane": int(pane_id)}))

    def tree_requested(self, pane_id) -> None:
        """tree 닫기 요청을 보내고 «미확인»에 둔다(pytmux-727). tree_closed 가 오면 지운다.

        미확인 집합은 **엔드포인트별 모듈 전역**이다 — host 링크가 끊기면 서버가 새
        PtyHostClient 를 만들므로 인스턴스에 두면 재연결에서 사라진다."""
        pane_id = int(pane_id)
        if pane_id in self._exit and pane_id not in self._alive:
            # exit 는 이미 받았는데 서버가 아직 그 패널을 은퇴시키기 전에 close-tab 이 왔다(727).
            self._exit_before_tree.add(pane_id)
        _UNCONFIRMED_TREE.setdefault(self._endpoint, {})[pane_id] = time.monotonic()
        self.signal(pane_id, "tree")

    def unconfirmed_tree(self) -> set[int]:
        return set(_UNCONFIRMED_TREE.get(self._endpoint, {}))

    def resend_unconfirmed_tree(self) -> None:
        pend = _UNCONFIRMED_TREE.get(self._endpoint)
        if not pend:
            return
        now = time.monotonic()
        for pane, ts in list(pend.items()):
            if now - ts > _TREE_RESEND_TTL:     # 너무 오래된 요청은 버린다(패널 id 재사용 방지)
                pend.pop(pane, None)
                continue
            self.signal(pane, "tree")

    def signal(self, pane_id, how: str):
        self._send(proto.encode_json(
            {"op": "signal", "pane": int(pane_id), "how": how}))

    def close_pane(self, pane_id):
        self._send(proto.encode_json({"op": "close", "pane": int(pane_id)}))

    def shutdown_host(self):
        """host 프로세스 자체를 내린다(모든 패널 종료). 서버의 '진짜' 종료에서만 —
        재시작 경로는 호출하지 않는다(연결만 끊어 host·세션 보존).

        ⚠ 이것만 부르고 곧바로 `close()` 하면 **프레임이 유실될 수 있다**(pytmux-134).
        보낸 뒤 `half_close()` 로 쓰기단만 닫는 것이 안전한 순서다 — 아래 참조."""
        self._send(proto.encode_json({"op": "shutdown"}))

    def half_close(self) -> bool:
        """쓰기단만 닫아 host 에 EOF 를 알리고 **읽기단은 열어 둔다**. 닫았으면 True.

        # 왜 필요한가 (pytmux-134)

        `shutdown` 을 보낸 직후 소켓을 **통째로** 닫으면 그 프레임이 사라질 수 있다.
        실측(2026-08-04): host 가 `spawn` 처리로 이벤트 루프를 ~1.5초 막고 있는 사이에
        클라가 `shutdown` 을 보내고 닫으면, host 는 spawn 을 마치며 `spawned` 응답을
        **이미 닫힌 피어**에 쓰고 → RST → **커널 수신 버퍼에 있던 `shutdown` 이 버려진다**.
        host 는 그 프레임 대신 EOF 를 보고 «재시작 경로»(세션 보존)로 읽어 **영원히 산다**
        — 고아 워치독도 소유자가 살아 있으면 안 죽이므로 아무도 회수하지 않는다.

        쓰기단만 닫으면 host 의 응답 쓰기가 여전히 유효해 RST 가 안 나고, 이미 보낸
        프레임이 순서대로 도착한다.

        ★ **이 저장소에 이미 같은 지혜가 있다** — `ptyhostmgr.shutdown_host_sync` 는
        처음부터 `s.shutdown(socket.SHUT_WR)` 을 한다. 두 경로 중 한쪽만 갖고 있었다."""
        writer = self.writer
        if writer is None:
            return False
        # asyncio 스트림에는 반쪽 닫기가 없다 — 바닥 소켓에 직접 건다.
        sock = None
        with contextlib.suppress(Exception):
            sock = writer.get_extra_info("socket")
        if sock is None:
            return False
        try:
            sock.shutdown(socket.SHUT_WR)
        except OSError:
            return False        # 이미 끊긴 연결 — 할 일이 없다
        return True

    async def shutdown_host_and_wait(self, timeout: float = 10.0) -> bool:
        """`shutdown` 을 보내고 **host 가 연결을 끊을 때까지 기다린 뒤** 닫는다.

        host 가 끊었으면(=프레임을 받아 질서있게 내려갔으면) True.

        # 왜 기다려야 하나 (pytmux-134)

        반쪽 닫기([`half_close`](#))만으로는 부족했다. 실측(2026-08-04): 반쪽으로 닫아도
        **곧바로 완전히 닫으면** host 가 `spawn` 을 마치며 쓰는 응답이 닫힌 소켓을 때려
        RST 가 돌아오고, 그 RST 가 **host 의 커널 수신 버퍼에 있던 `shutdown` 프레임을
        버린다**. host 는 그것 대신 EOF 를 보고 «연결만 끊김 = 재시작»으로 읽어 영원히
        산다 — 고아 워치독은 소유자가 살아 있으면 안 죽이므로 아무도 회수하지 않는다.

        그래서 순서가 계약이다: **보낸다 → 흘린다 → 쓰기단만 닫는다 → 저쪽이 끊기를
        기다린다 → 닫는다.** 기다리는 동안 읽기단이 열려 있어 host 의 응답 쓰기가
        유효하므로 RST 가 안 난다.

        기다림에는 상한이 있다(`timeout`). 넘으면 False 를 주고 닫는다 — 종료 경로가
        남의 상태 때문에 영원히 멈추면 안 된다.
        """
        self.shutdown_host()
        with contextlib.suppress(Exception):
            if self.writer is not None:
                await self.writer.drain()
        self.half_close()
        closed = False
        task = self._read_task
        if task is not None:
            # shield: 타임아웃이 나도 태스크를 여기서 죽이지 않는다(아래 close 가 정리).
            with contextlib.suppress(Exception):
                await asyncio.wait_for(asyncio.shield(task), timeout)
                closed = True
        await self.close()
        return closed

    # ---- 콜백 등록·조회 ----
    def register(self, pane_id, on_data, on_eof, *, on_resize_ack=None):
        pane_id = int(pane_id)
        self._cb[pane_id] = (on_data, on_eof)
        self._alive.add(pane_id)
        if on_resize_ack is not None:
            self._resize_ack[pane_id] = on_resize_ack

    def unregister(self, pane_id):
        self._cb.pop(int(pane_id), None)
        self._resize_ack.pop(int(pane_id), None)

    def pid(self, pane_id) -> int:
        return self._pid.get(int(pane_id), -1)

    def is_alive(self, pane_id) -> bool:
        return int(pane_id) in self._alive

    def exit_status(self, pane_id):
        return self._exit.get(int(pane_id))

    async def list_panes(self):
        if self.writer is None:
            raise PtyHostError("host 미연결")
        fut = self.loop.create_future()
        self._list_waiters.append(fut)
        self._send(proto.encode_json({"op": "list"}))
        return await asyncio.wait_for(fut, 3.0)

    async def close(self):
        if self._ka_task is not None:
            self._ka_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._ka_task
            self._ka_task = None
        if self._read_task is not None:
            self._read_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._read_task
        if self.writer is not None:
            with contextlib.suppress(Exception):
                self.writer.close()
        self.writer = self.reader = None

    def make_pane(self, pane_id, cols, rows) -> "_RemotePtyProcess":
        return _RemotePtyProcess(self, int(pane_id), cols, rows)


class _RemotePtyProcess(pty_backend.PtyProcess):
    """host 가 소유한 원격 PTY 의 서버측 프록시. PtyProcess 표면을 host RPC 로 포워딩."""

    def __init__(self, client: PtyHostClient, pane_id: int, cols: int, rows: int):
        self.client = client
        self.pane_id = pane_id
        self.cols = cols
        self.rows = rows

    @property
    def pid(self) -> int:               # host 가 'spawned' 로 보고한 실제 자식 pid(없으면 -1)
        return self.client.pid(self.pane_id)

    def start_reader(self, loop, on_data, on_eof, *, on_resize_ack=None) -> None:
        self.client.register(self.pane_id, on_data, on_eof, on_resize_ack=on_resize_ack)

    def stop_reader(self) -> None:
        self.client.unregister(self.pane_id)

    def pause_reader(self) -> None:
        self.client.pause(self.pane_id)

    def resume_reader(self) -> None:
        self.client.resume(self.pane_id)

    def write(self, data: bytes) -> int:
        self.client.send_input(self.pane_id, data)
        return len(data)

    def set_winsize(self, rows: int, cols: int, pixels=None, *, switch=None) -> None:
        self.cols, self.rows = cols, rows
        self.client.resize(self.pane_id, cols, rows, switch=switch, pixels=pixels)

    def terminate(self) -> None:
        self.client.signal(self.pane_id, "terminate")

    def kill(self) -> None:
        self.client.signal(self.pane_id, "kill")

    def kill_tree(self):
        # close-tab(pytmux-722): host 가 패널 Job 으로 앱·셸·손자를 끝내고 패널을 닫는다.
        # 응답을 기다리지 않는다(종전 signal 과 같은 모양) — 확인은 host 쪽 몫이라 None.
        self.client.tree_requested(self.pane_id)
        return None

    def tree_capable(self) -> bool:
        """host 가 tree 능력을 알렸고 이 패널도 tree 를 지원할 때만 True(옛 host = False)."""
        c = self.client
        return "tree" in c.host_caps and bool(c._tree_pane.get(self.pane_id, False))

    @property
    def reflows_on_resize(self) -> bool:
        """pty-host 는 같은 상자의 프로세스라, Windows 면 그 패널은 ConPTY 다(pytmux-1075)."""
        return os.name == "nt"

    @property
    def forwards_queries(self) -> bool:
        """host 가 이 패널을 «질의를 넘기는 호스트»(번들 OpenConsole)로 알렸나(pytmux-919).
        `spawned` 전·옛 host 는 False — 모르면 답하지 않는다(종전 동작)."""
        return self.client._fwdq_pane.get(self.pane_id) is True

    def reap(self, *, block: bool = False):
        # host 가 exit 프레임으로 푸시한 종료상태. 폴링/블로킹 불필요(없으면 None).
        return self.client.exit_status(self.pane_id)

    def close(self) -> None:
        self.client.close_pane(self.pane_id)
