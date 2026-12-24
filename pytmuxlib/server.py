"""셸 PTY 를 소유하는 백그라운드 서버(데몬)."""
from __future__ import annotations

import asyncio
import base64
import functools
import gc
import json
from itertools import chain, islice
import shlex
import subprocess
import threading
import time
import traceback
import uuid
import weakref

from . import featurecalls_io, featurecalls_life, features, ipc, proc, pty_backend, serverperf, sshwrap
from .claude import sessionrestore
from .model import (ClientConn, Pane, Session, Split, Tab, Window,
                    coalesce_alt_repaints, compile_search, line_text,
                    search_spans)
from .nativescreen import PackedRow
from .pipesink import PipeSink
from .protocol import (FEED_SLICE, FLUSH_HZ, MIN_H, MIN_W, clamp_history_limit,
                       read_msg, write_msg)
from .issue_focus_remote import receive_issue_focus
from .issue_registration import IssueRegistrations
from .servercmd import ServerCmdMixin
from .serverpersist import ServerPersistMixin
from .serverpty import ServerPtyMixin
from .serverio import ServerIOMixin
from .serverremote import ServerRemoteMixin
from .servertree import ServerTreeMixin

#: 은퇴한 기능이 `opts.json` 의 `plugin_opts` 밑에 남긴 칸 — 읽고 버린다(다음 저장에서 사라진다).
#: 코어는 읽어 온 `plugin_opts` 를 저장 때 통째로 이어 쓰므로(`_plugin_opts_carry` · pytmux-801)
#: 여기서 빼지 않으면 그 칸이 영영 남는다(claude 몫은 `claude._RETIRED_OPTS` 가 같은 일을 한다).
#: pytmux-930: 출력 캡처(REC)의 `capture` — 켜 둔 옛 설정이 있어도 아무것도 기록하지 않는다.
#: (옛 top-level `capture` 키는 `_save_opts` 가 원래 안 쓰므로 첫 저장에서 저절로 사라진다.)
#: pytmux-1056: 이름 동기화의 토글 `namesync_auto` — 기록이 아니라 설정값이라 `capture` 와 같은 길이다
#: (같은 기능의 **규칙** `namesync_rules` 는 아래 `_KEPT_RETIRED_PLUGIN_OPTS` — 지우지 않는다).
_RETIRED_PLUGIN_OPTS = ("capture", "namesync_auto")

#: 은퇴한 기능의 칸이지만 **사용자의 기록이라 지우지 않는** 것 — 읽어 동작에 쓰지 않고, 저장 때
#: `plugin_opts` 밑에 읽은 그대로 이어 쓴다(`_plugin_opts_carry`).
#: pytmux-1056: 디렉토리별 이름 동기화의 규칙 목록 `namesync_rules` — 사용자가 편집기로 적어 넣은
#: (머신·OS·경로 → 키워드) 표다. 서버는 그 규칙으로 탭·패널·세션 이름을 더는 바꾸지 않는다.
#: `plugin_opts` 밑의 값은 통째 이어 쓰기가 이미 지킨다 — 여기 적는 것은 아주 옛 판이 **최상위**에
#: 쓰던 같은 이름의 칸이다(`_save_opts` 는 아는 최상위 키만 쓰므로, 옮겨 두지 않으면 첫 저장에서
#: 사라진다). (같은 기능의 토글 `namesync_auto` 는 기록이 아니라 설정값이라 `capture` 처럼 첫
#: 저장에서 사라지게 둔다 — 최상위 것은 `_PERSISTED_OPT_KEYS` 에서 뺐고 `plugin_opts` 밑의 것은
#: 위 `_RETIRED_PLUGIN_OPTS` 가 읽고 버린다.)
_KEPT_RETIRED_PLUGIN_OPTS = ("namesync_rules",)

# 다중 클라 미러링 시 세션 공유 격자 크기 규칙(tmux window-size 와 동형, _session_size).
_WINDOW_SIZE_MODES = ("smallest", "latest", "largest", "focused")

# 전역 검색(pytmux-27 ①)의 상한. ⛔ **상한을 두는 것은 괜찮고 숨기는 것이 안 된다** —
# 걸리면 결과에 실어 보내고 판이 제목 줄에 그대로 적는다(루트 CLAUDE.md 의 no silent caps).
# 값의 근거: 패널당 스크롤백이 10,000행(protocol.HISTORY)이라 흔한 낱말 하나가 수천 건을
# 만든다. 목록으로 고르는 화면이므로 200건이면 이미 사람이 훑을 수 있는 한계를 넘고, 그
# 이상은 "검색어를 좁혀라"가 옳은 답이다. 패널당 상한은 시끄러운 패널 하나가 목록을
# 독차지해 **다른 탭의 히트를 밀어내는 것**을 막는다(전체 상한만으로는 못 막는다).
SEARCH_ALL_MAX_HITS = 200        # 결과 전체 상한
SEARCH_ALL_MAX_PER_PANE = 20     # 패널 하나가 목록을 독차지하지 않게
SEARCH_ALL_PREVIEW_CHARS = 200   # 목록 한 줄에 싣는 본문 미리보기 길이

# 출력이 밀리거나 패널이 사라질 수 있어 조각 경계에서 다시 확인한다.
_SEARCH_CHUNK = 256
_SEARCH_SLICE = 0.003


def _row_text(row, cols):
    if type(row) is PackedRow and row.text.isascii() and row.default.data == " ":
        return row.text[:cols].rstrip()
    return line_text(row, 0, cols - 1).rstrip()


def _screen_texts(screen):
    return (_row_text(screen.buffer[y], screen.columns) for y in range(screen.lines))


def _text_version(pane):
    screen = pane.screen
    hist = getattr(screen, "history", None)
    return (id(screen), getattr(pane, "_feed_seq", 0), screen.columns, screen.lines,
            len(hist.top) if hist is not None else 0)


def _matches(rx, text):
    hit = rx.search(text)
    if hit is None:
        return False
    if hit.end() > hit.start():
        return True
    return any(m.end() > m.start() for m in rx.finditer(text))


def _range_texts(screen, history, visible, rng):
    hlen = len(history)
    if rng.step < 0:
        ys = range(min(screen.lines - 1, rng.start - hlen), -1, -1)
        past = islice(reversed(history), max(0, hlen - 1 - rng.start), None)
    else:
        ys = range(max(0, rng.start - hlen), screen.lines)
        past = islice(history, min(hlen, rng.start), None)
    cols = screen.columns
    past = (_row_text(row, cols) for row in past)
    view = (visible[y] for y in ys) if visible is not None else (
        _row_text(screen.buffer[y], cols) for y in ys)
    return chain(view, past) if rng.step < 0 else chain(past, view)


class _PendingPipe:
    """출력 버퍼는 루프가 소유한다. 막 끝난 생성 결과는 잠금 아래 한 번만 넘긴다."""

    def __init__(self, cmd):
        self.cmd = cmd
        self.buffer = bytearray()
        self.overflowed = False
        self.closed = False         # 더 안 받는다
        self.cancelled = False      # 강제 취소 — 늦게 생긴 자식도 끝낸다
        self._lock = threading.Lock()
        self._sink = None

    def write(self, data):
        if self.closed:
            return False
        if len(self.buffer) + len(data) > PipeSink.MAX_PENDING:
            self.overflowed = True
            self.close(terminate=True)
            return False
        self.buffer.extend(data)
        return True

    def spawn(self):
        with self._lock:
            if self.cancelled:
                return
        child = subprocess.Popen(proc.shell_argv(self.cmd), stdin=subprocess.PIPE,
                                 **proc.no_window_kwargs())
        try:
            sink = PipeSink(child)
        except BaseException:
            child.kill()
            child.stdin.close()
            child.wait()
            raise
        with self._lock:
            if not self.closed:
                self._sink = sink
                return sink
            finishing = not self.cancelled
        if finishing:
            # 생성 중에 패널이 끝났다 — 루프는 손을 뗐으니 모아 둔 출력을 여기서 넘긴다.
            self._hand_over(sink)
            sink.close()
            return sink
        # 루프가 이미 끝났어도 생성 스레드가 늦게 받은 자식을 직접 정리한다.
        child.kill()
        sink.close()
        child.wait()

    def _hand_over(self, sink):
        if self.buffer:
            sink.write(bytes(self.buffer))
        self.buffer.clear()

    def take(self):
        with self._lock:
            sink, self._sink = self._sink, None
        if sink is not None:
            self._hand_over(sink)
        return sink

    def close(self, terminate=False):
        """`PipeSink.close` 와 같은 뜻: 기본은 받은 것까지 다 쓰고 stdin 을 닫는다(자식이 아직
        안 떴으면 `spawn` 이 마저 한다). `terminate` 면 버퍼를 버리고 자식을 끝낸다."""
        with self._lock:
            self.closed = True
            self.cancelled = self.cancelled or terminate
            sink, self._sink = self._sink, None
        if terminate:
            self.buffer.clear()
            if sink is not None:
                sink.proc.kill()
        elif sink is not None:
            self._hand_over(sink)
        if sink is not None:
            sink.close()


# bracketed paste 마커. **붙여넣는 글에 이것이 들어 있으면 지운다**(검수 2026-08-05).
#
# `_write_paste` 는 앱이 켰을 때 텍스트를 `ESC[200~ … ESC[201~` 로 감싼다. 그런데 감싸는
# 글 자체가 종료 마커를 품고 있으면 괄호가 **거기서** 닫히고, 그 뒤 바이트는 셸에
# "사람이 친 것" 으로 들어간다 — 뒤에 `\r` 을 붙여 두면 사용자가 Enter 를 누르기 전에
# 실행된다. 클립보드는 남이 심을 수 있는 자리라(웹페이지의 복사 버튼·악의적 README)
# 이것이 곧 원클릭 명령 실행이다. 실측 2026-08-05:
#   `echo benign` + ESC[201~ + `\r` + `curl …|sh\r` → 괄호 밖으로 `curl …|sh\r` 이 샜다.
# 정본 터미널들(xterm·alacritty·iTerm2)이 붙여넣기에서 이 마커를 지우는 것과 같은 처방.
_PASTE_MARKERS = (b"\x1b[200~", b"\x1b[201~")


def _strip_paste_markers(data: bytes) -> bytes:
    """붙여넣을 바이트에서 bracketed paste 마커를 지운다(위 상수 주석 참조).

    ⛔ **자르지 말고 지운다.** 자르면 남은 글이 조용히 사라져 "붙여넣기가 반만 됐다"가
    되고, 그건 사용자가 원인을 못 찾는 결함이다. 마커만 빼면 나머지는 **괄호 안에서**
    그대로 셸의 편집 버퍼로 들어간다(= 실행되지 않는다).

    앱이 bracketed 를 안 켰을 때도 지운다 — 그때 이 바이트는 어차피 앱이 이해 못 할
    잔해이고, 여기서만 지워야 두 자리가 갈라지지 않는다.
    """
    for marker in _PASTE_MARKERS:
        data = data.replace(marker, b"")
    return data


# Claude 서버 믹스인 — Server 의 **정적 베이스**다(pytmux-803 S04). 종전에는 레지스트리의
# `server_mixins()` 로 런타임에 합성해(delete-to-disable) jump-to-def 가 안 닿았다.
# Claude 는 S07(pytmux-806)에서 `pytmuxlib/claude/` 로 이사해 평범한 import 다. 차례(MRO)는
# Claude → 코어 믹스인. (REC 믹스인 `ServerRecMixin` 과 그 짝 `ServerCaptureIdMixin` 은
# pytmux-930 에서 패널 출력 캡처와 함께 은퇴했다.)
from .claude.servermixin import ServerClaudeMixin  # noqa: E402


# LLM/grep 도우미(4-2): Claude 계열 메서드(set_autoresume/_scan_claude/토큰 핸들러 등)는
# claude/servermixin.py(ServerClaudeMixin) 에 있다. server_scan 등 기능 호출 → featurecalls_life.py·featurecalls_io.py
class Server(ServerClaudeMixin, ServerCmdMixin, ServerPersistMixin, ServerPtyMixin,
             ServerIOMixin, ServerRemoteMixin, ServerTreeMixin):
    # 지연 생성(pytmux-751): 시험은 흔히 `Server.__new__(Server)` 로 `__init__` 을 건너뛰고
    # 필요한 칸만 세운다. 그런데 shutdown·kill_window·_destroy_pane_proc 가 이 칸을 읽어
    # 그 시험 열셋이 AttributeError 로 넘어졌다. `__init__` 이 부르면 거기서 만들어지고,
    # 안 부른 객체도 처음 읽을 때 같은 것을 얻는다.
    _issue_close_task = None

    @functools.cached_property
    def issue_registrations(self) -> IssueRegistrations:
        return IssueRegistrations(self)

    async def serve(self):
        receiver = self._spawn(receive_issue_focus(self), 'issue_focus_remote') if ipc.IS_WINDOWS else None
        try:
            await super().serve()
        finally:
            if receiver is not None:
                receiver.cancel()
                await asyncio.gather(receiver, return_exceptions=True)

    def _close_issue_registrations(self, finish, *args):
        leases = self.issue_registrations
        if self._issue_close_task is not None:
            return
        if self.loop and self.loop.is_running() and (leases.runs or leases.tasks):
            async def close():
                try:
                    await leases.close()
                finally:
                    self._issue_close_task = None
                    finish(*args)

            self._issue_close_task = self._spawn(close(), "issue_registration_close")
        else:
            leases.closing = True
            finish(*args)

    def _cancel_pending_pipes(self):
        # 이미 도는 대상은 그대로 둔다 — 서버가 끝나면 stdin 이 닫혀 제 손으로 마무리한다.
        # 생성 중에 패널이 먼저 끝난 것(`_finish_pipe`)도 같다: 마지막 패널이 닫혀 서버가 곧바로
        # 끝나는 흔한 차례에서, 자식은 남은 출력과 EOF 를 받고 끝난다.
        self._pipes_stopping = True
        for pane in self._all_panes():
            if isinstance(pane.pipe_proc, _PendingPipe):
                self._stop_pipe(pane)

    def shutdown(self):
        if getattr(self, "_pipe_shutdown", None) is not None:
            return
        self._cancel_pending_pipes()
        starts = [task for p, task in getattr(self, "_pipe_starts", {}).items() if not p.cancelled]
        if starts or any(s.closed and not s.drained.done() for s in getattr(self, "_pipe_sinks", ())):
            self.running = False
            self._pipe_shutdown = self._spawn(self._settle_pipes(starts), "settle_pipes")
            return
        self._close_issue_registrations(self._shutdown_with_claude_restore)

    async def _settle_pipes(self, starts):
        # 마지막 패널은 이미 트리에서 빠졌다. 생성과 stdin 닫기에 같은 시한을 쓴다.
        # 기다리다 무엇이 터져도 종료는 이어간다 — 여기서 끊기면 서버가 영영 안 내려간다.
        loop = asyncio.get_running_loop()
        until = loop.time() + 2
        try:
            if starts:
                await asyncio.wait(starts, timeout=2)
            drains = [asyncio.wrap_future(s.drained) for s in self._pipe_sinks if s.closed]
            if drains:
                await asyncio.wait(drains, timeout=max(0, until - loop.time()))
        except Exception:
            self._log_error("settle_pipes")
        self._close_issue_registrations(self._shutdown_with_claude_restore)

    def _shutdown_with_claude_restore(self):
        if getattr(self, "_claude_shutdown_task", None) is not None:
            return
        finish = super().shutdown
        restore = sessionrestore.controller(self)
        if restore is None or not restore.delete_on_shutdown():
            if restore is not None:
                restore.stop("preserve")
            finish()
            return
        self.running = False
        restore.stop("exit_empty")
        if self.loop is None or not self.loop.is_running():
            restore.ledger.clear()
            finish()
            return

        async def clear_then_finish():
            try:
                await restore.clear(shutdown=True)
            finally:
                finish()

        self._claude_shutdown_task = self._spawn(clear_then_finish(), "claude_restore_shutdown")

    def _do_execv(self, argv):
        self._close_issue_registrations(super()._do_execv, argv)

    def _host_restart_exit(self):
        self._cancel_pending_pipes()
        self._close_issue_registrations(super()._host_restart_exit)

    def kill_window(self, sess: Session, *, tree: bool = False):
        win = sess.active_window
        if win:
            for pane in win.panes():
                self._finish_pipe(pane)
                self.issue_registrations.pane_closed(pane.pane_key)
        return super().kill_window(sess, tree=tree)

    def _destroy_pane_proc(self, pane: Pane):
        self._finish_pipe(pane)
        self.issue_registrations.pane_closed(pane.pane_key)
        super()._destroy_pane_proc(pane)

    def __init__(self, sock_path: str, resume_path: str | None = None):
        self.sock_path = sock_path
        # 이 서버 **인스턴스**의 부팅 식별자(검수 F-1, 2026-07-17). status 에 실려
        # 나가고, 하류(다운스트림)는 이걸로 원격 sticky 키를 네임스페이싱한다.
        #
        # 왜 필요한가: 탭의 안정 id(`Tab.wid`)는 `model._win_seq` 전역 카운터에서 나오고
        # 그 카운터는 **영속되지 않는다**(serverpersist 는 wid 를 저장조차 안 한다).
        # 그래서 상류가 재시작/업그레이드되면 살아남은 탭들이 wid 를 **1..N 으로 재발급**
        # 받는다 — 하류에 남아 있던 옛 sticky 키(핀/분리)와 **최대로 충돌**한다.
        # serverpersist 의 "상류도 재시작하면 그 detach 는 잊혀 다시 나타난다(안전한
        # 저하)" 주석은 **사실과 정반대**였다: 실증 결과 잊히는 게 아니라 사용자가 핀한
        # T2 대신 **엉뚱한 T3 가 핀**됐다. boot_id 가 바뀌면 하류가 "상류가 재시작했다"를
        # 알아채고 sticky 를 **명시적으로 리셋**한다(조용한 오매칭 → 정직한 초기화).
        self.boot_id = uuid.uuid4().hex
        self.issue_registrations = IssueRegistrations(self)
        self._issue_close_task = None

        self.issue_device_id: str | None = None
        self._issue_context_key: bytes | None = None
        # 기능 패키지를 기동에서 전부 읽는다(pytmux-812 S13 · SC9) — 호출 자리는 기능을 필요할
        # 때 지연 import 하므로, 여기서 읽지 않으면 깨진 기능이 첫 호출까지 숨는다. ⛔ 실패를
        # 삼키지 않는다. 기능은 `featurecalls_*` 가 모듈 함수로 직접 부른다(종전 `self.plugins`
        # 레지스트리는 걷혔다).
        features.import_all()
        # 작업 보존 재시작(re-exec) 후 부트: 이 경로의 상태 파일로 상속된 PTY 를
        # 채택해 셸을 살린 채 복원한다(serve()). None 이면 평소 부트.
        self._resume_path = resume_path
        # 패널 셸 $PYTMUX 에 심을 엔드포인트. serve() 가 listen 을 시작하면 TCP
        # 에페메럴(포트 0)은 확정 포트로 갱신된다. 바인드 전(테스트 등)엔 입력값 그대로.
        self.resolved_endpoint = sock_path
        self.sessions: dict[str, Session] = {}
        self.clients: list[ClientConn] = []
        self.loop: asyncio.AbstractEventLoop | None = None
        self.running = True
        # 인증 전(핸드셰이크 중) 동시 연결수. handle_client 가 핸드셰이크 읽기 구간만
        # 증감해 slowloris(연결 개수 고갈)를 _MAX_PREAUTH_CONNS 로 캡한다(serverio S1).
        self._preauth_conns = 0
        # version 명령 팝업용: 이 프로세스가 **로드한 코드**의 버전(p4 CL)과 부팅
        # 시각. re-exec 후엔 새 프로세스라 둘 다 다시 캡처된다(= 데몬 업타임은 마지막
        # (re-)exec 기준). 버전 캡처는 `p4 changes` 네트워크 왕복이라 수백 ms~timeout
        # (1.5s)까지 걸린다(Windows Perforce 워크스페이스에서 측정 ~800ms). 여기(__init__)
        # 에서 동기로 부르면 serve()의 listen **이전**이라 클라가 붙기까지의 임계경로에
        # 올라타 콜드 기동이 그만큼 느려진다(제보: 수 초). 그래서 자리표시자만
        # 두고, serve()가 listen 을 띄운 **직후** 백그라운드로 채운다(_capture_version).
        # 클라이언트도 동일 패턴(client.py run_in_executor)을 쓴다. 팝업/re-exec 스냅샷은
        # 부팅 임계경로가 아니므로 약간 늦게 채워져도 무방.
        self._boot_time = time.time()
        self._code_version = "…"
        # 단계별 시간·루프 지연(pytmux-898 · `serverperf`) — `debug-stats` 서버 절반의 `perf` 칸.
        self._perf = serverperf.Perf()
        # 연결 인증 토큰(F1). serve() 가 listen 전에 무작위 토큰을 생성·게시(0600)하고
        # 채운다. None 인 동안(serve 미호출 단위 테스트)은 handle_client 가 검증을
        # 건너뛴다 — 실제 데몬은 항상 serve() 를 거치므로 토큰이 강제된다.
        self.auth_token: str | None = None
        # 대량 출력 드레인 중 순환 GC 일시정지 가드(§10 프로파일링): pyte feed 는 셀마다
        # `Char` 네임드튜플을 새로 할당해 버스트 한 번에 수백만 객체가 생긴다. 순환 GC 가
        # 이를 주기적으로 훑으면 단일 슬라이스가 30~85ms 멈춰(측정) 이벤트 루프가 끊기고
        # 입력이 뚝뚝 끊긴다. drain 이 도는 동안만 GC 를 끄고(_gc_drain_depth 0→1) 모든
        # drain 이 끝나면 다시 켠다(1→0 · collect 는 안 부른다 — pytmux-566). Char 는 불변값이라 순환이 없어
        # refcount 만으로 회수되므로 드레인 창 동안 누수 위험은 낮다.
        self._gc_drain_depth = 0
        self._gc_was_enabled = True
        self._session_seq = 0
        # Windows 세션유지 재시작 host 모드(옵션 C). serve() 가 host_enabled 면
        # PtyHostClient 를 연결해 채운다(실패 시 None → 인프로세스 백엔드 폴백).
        # _pane_seq 는 host 패널 id 할당기(재연결 시 list_panes 의 max 위로 올린다).
        self._pty_host = None
        self._pane_seq = 0
        # host 재연결 폭주 가드(serverio._reconnect_host). 두 서버가 같은 host 를 두고
        # 다툴 때 백오프 없는 즉시 재연결의 무한 ping-pong 를 막는다. burst=연속 급속
        # 끊김 횟수, last_connect_ts=마지막으로 host 에 붙은 loop 시각(안정 판정용).
        self._host_reconnect_burst = 0
        self._host_last_connect_ts = 0.0
        # host 모드 재시작 reattach: serve() 가 host 에 list_panes 로 미리 조회한, 살아
        # 있는 host_pane_id 집합. restore_resume_state(_build_resume_node)가 이 집합의
        # 패널만 재바인딩하고 갭 중 죽은 패널은 건너뛴다.
        self._host_resume_alive = set()
        # 미상 host 패널 prune 허용 여부(PTYHOST_ORPHAN_2026-07-24 R5). host 가
        # list_reply 로 "직전 소유자가 죽었다"고 보고했을 때만 True — 살아있는 다른
        # 서버와 host 를 공유하는 경쟁 상황에서 남의 셸을 죽이지 않기 위한 게이트.
        self._host_prune_ok = False
        # 내가 bind 한 AF_UNIX 소켓의 inode(serve 가 listen 직후 채운다). 종료 시
        # 소켓 파일이 여전히 내 것인지 판정해, 뒤에 뜬 서버의 소켓을 지우지 않는다.
        self._sock_ino = None
        # Claude 세션 일련번호(#7 토큰 로깅): 패널의 claude None→비None 전이마다 +1.
        self._claude_session_seq = 0
        self.buffers: list[str] = []   # 페이스트 버퍼(최신이 앞)
        # (패널 출력 캡처(REC)는 pytmux-930 에서 은퇴했다 — 캡처 상태도 `capture` 플래그도 없다.
        #  옛 opts.json 의 `capture` 칸은 아래 `_RETIRED_PLUGIN_OPTS` 가 읽고 버린다.)
        _opts = self._load_opts()
        # 플러그인 끄기 → 개별 옵션 이관(pytmux-801 S02). 아래 모든 옵션 읽기보다 **앞**이어야
        # 이관한 값이 그대로 설치된다. 바뀌었으면 훅 초기화 뒤에 한 번 저장한다.
        from .serverpersist import MIGRATED_KEY, migrate_disabled_plugins
        _migrated_now = migrate_disabled_plugins(_opts)
        self._migrated_disabled_plugins = list(_opts.get(MIGRATED_KEY) or ())
        # 읽어 온 plugin_opts 를 저장 때 이어받는다(pytmux-801): 꺼진 플러그인은
        # server_opts_serialize 를 안 내므로, 이것이 없으면 이관해 둔 그 기능의 값(ime_show
        # 등)이 첫 저장에서 사라진다 — 그러면 S03 이 플러그인을 다시 켤 때 기본값(on)으로 선다.
        _po = _opts.get("plugin_opts")
        self._plugin_opts_carry = dict(_po) if isinstance(_po, dict) else {}
        # 은퇴한 기능의 칸은 이어받지 않는다 — 이어받으면 opts.json 에 영영 남는다.
        for _k in _RETIRED_PLUGIN_OPTS:
            self._plugin_opts_carry.pop(_k, None)
        # 은퇴했어도 지우지 않는 기록(pytmux-1056 `namesync_rules`) — 옛 최상위 칸이면 옮겨 쥔다.
        for _k in _KEPT_RETIRED_PLUGIN_OPTS:
            if _k not in self._plugin_opts_carry and _k in _opts:
                self._plugin_opts_carry[_k] = _opts[_k]
        # (Claude 프롬프트 헤더 claude_header 옵션은 완전 제거됨 — 2026-06-13.
        #  프롬프트 UI 는 claude-prompt-history 플러그인의 transient 미리보기가 맡는다.
        #  구 opts.json 의 claude_header 키는 무시되고 다음 _save_opts 에서 사라진다.)
        # 패널이 하나뿐일 때 테두리(아웃라인)를 그릴지(기본 ON=항상 테두리).
        # off 면 단일 패널은 테두리 없이 화면 전체를 내용으로 쓴다. opts.json 영속.
        self.single_border = bool(_opts.get("single_border", True))
        # Windows 마우스 모션(any-motion, DECSET 1003) 패스스루 허용 여부(기본 OFF).
        # 근거(HANDOFF §10-H, 캡처 20260622_093650_0_1.win_p3.log): Windows ConPTY 는
        # 우리가 패널 입력으로 **주입**한 SGR any-motion 리포트(`ESC[<35;…M`)를 마우스
        # 이벤트로 소비하지 못하고 앱(Claude) 프롬프트에 **텍스트로 박는다** — 앱이
        # 1003h(모션 ON)를 계속 재emit 하는 동안에도 누출(= stale 플래그 가설 H2 반증,
        # 지속성 버그). 클릭/드래그(1000/1002)는 누출 증거 없음. 그래서 Windows 에서는
        # advertised mouse 를 drag(2)로 캡해 any-motion 만 안 흘린다(_layout_msg). 이
        # 옵션을 켜면 종전대로 모션도 광고한다(ConPTY 개선/진단용). opts.json 영속.
        #
        # ★★ **기본이 2026-09-02 에 ON 으로 뒤집혔다**(pytmux-423 · 아래 실측).
        # 껐던 근거는 위 누출이었고, 그 뒤 마우스 SGR 누출은 **셋이 각각 다른 원인으로**
        # 규명·수정됐다(결합 DECSET 미파싱 · ConPTY 주입 미소비 · restart-all 경로).
        # 그래서 「지금도 새는가」를 Windows 실기에서 다시 쟀다 — 1003 을 «원하는» 앱을
        # 패널에 띄우고(`client/scripts/mouse_echo.py --any-motion`) 창의 메시지 큐에
        # 이동 메시지를 넣어(`postmsg_mouse_on_window.ps1` — 커서·전경이 필요 없다) 원시
        # 화면을 찍었다:
        #
        # | 옵션 | 앱이 받은 이동 리포트 | 화면에 샌 SGR |
        # | --- | ---: | --- |
        # | off (종전 기본) | **0건** | 없다 |
        # | on | **12건** | **없다** |
        #
        # ⇒ 누출은 없고, 끈 값으로는 hover 계열이 **하나도** 안 산다(fullscreen claude 의
        # 「클릭해서 점프」 바 강조 · 에디터 hover). 그래서 기본을 정본(Unix)과 같게 켠다.
        # 되돌릴 자리는 그대로다 — `set win-mouse-motion off`.
        self.win_mouse_motion = bool(_opts.get("win_mouse_motion", True))
        # alt-screen 풀스크린 리페인트 코얼레싱(#§10 대응 ②). 켜면 Claude busy 스피너
        # 등 매 프레임 화면을 통째로 다시 그리는 대량 출력이 feed 보다 빠르게 쌓일 때
        # 무효화된 중간 프레임을 버려 feed 부하/지연을 줄인다(안전 조건은
        # coalesce_alt_repaints 참조 — alt-screen 한정·무손실). 기본 ON, opts.json 영속.
        self.coalesce_repaints = bool(_opts.get("coalesce_repaints", True))
        # 다중 클라이언트가 한 세션을 미러링할 때 공유 격자 크기를 정하는 규칙
        # (tmux window-size 와 동형, _session_size). opts.json 영속.
        #   smallest       = min(모든 클라) — 가장 작은 뷰어에 맞춰 아무도 안 잘림.
        #   latest(기본)   = 마지막으로 조작된(입력·마우스·스크롤·리사이즈) 클라 크기.
        #   largest        = max(모든 클라).
        # latest/largest 는 작은 코-뷰어가 공유 격자를 다 못 담아 우/하단이 **잘린다**
        # (레터박스 아님) — 단일 공유 native 격자의 물리적 한계, tmux 와 동일 트레이드오프.
        #
        # ★ **기본이 latest 인 것은 사람의 결정이다**(2026-08-17 · pytmux/pytmux-186 ·
        #   질문 pytmux/pytmux-272 ①의 ②안). 종전 기본은 `smallest` 였고 그것도 사람이
        #   고른 값이었는데(2026-07-13 · 기존 동작 불변 · opt-in), 그 값이 제보를 낳았다 —
        #   큰 클라가 **나중에** 붙으면 공유 격자가 먼저 붙어 있던 작은 클라에 묶여 큰 쪽이
        #   제 창을 영영 다 못 쓴다(pytmux-186 의 그림 둘이 그 상태다).
        # ⛔ **그렇다고 attach 를 「조작」으로 세지는 않는다** — 그것은 같은 질문의 ①안이고
        #   사람이 **안** 골랐다. 붙는 순간 격자를 뺏으면 먼저 보고 있던 작은 클라가 그
        #   순간 잘린다(crop · 레터박스 아님). 새 클라는 **키를 한 번 치면** 가져온다.
        #   세는 자리는 `serverio` 의 입력·스크롤·리사이즈 셋 그대로다(`model.ClientConn
        #   .last_active`) — 늘리려면 그 결정부터 다시 받아야 한다.
        #
        # ★ **2026-11-30 사람의 결정으로 기본이 `focused` 가 됐다**(pytmux/pytmux-671).
        #   제보: GUI 와 TUI 가 함께 붙은 채 GUI 창을 넓혀도 격자가 안 커진다. `focused` 는
        #   latest 의 «조작» 셋에 **포커스 획득**을 더한다 — 지금 보고 있는 창이 격자를
        #   쥔다. 포커스를 **잃는** 것은 세지 않는다(다른 앱으로 alt-tab 할 때마다 격자가
        #   출렁이지 않게). 포커스를 안 알리는 클라도 키를 치면 가져간다(latest 와 같다).
        #   attach 는 여전히 조작이 아니다(위 ⛔ 그대로).
        _ws = str(_opts.get("window_size", "focused")).strip().lower()
        self.window_size = _ws if _ws in _WINDOW_SIZE_MODES else "focused"
        # VT 파서 백엔드 opt(레거시): M4b(2026-07-18)에 pyte 완전 은퇴로 파서는 native
        # 단일화됐다. 이 opt 는 상위 배선 호환을 위해 보존하되 값과 무관하게 native
        # 토크나이저(vtparse.VTTokenizer)만 쓴다("pyte" 선택은 native 로 수렴).
        self.vt_parser = str(_opts.get("vt_parser", "native"))
        # 원격 중첩 자동 승격(docs/internal/NESTED_ATTACH_SCENARIO.md ㉢): 패널 안 ssh 원격에서
        # pytmux 를 치면 거부 대신 그 패널의 실제 ssh 목적지로 자동 remote-attach +
        # 원격 탭 전환. off=무 ack(원격은 현행 거부 폴백). 기본 ON, opts.json 영속.
        # 토글: 클라 명령/`pytmux cmd nest-auto-attach on|off`.
        self.nest_auto_attach = bool(_opts.get("nest_auto_attach", True))
        # tmux exit-empty 동형(REMOTE_SERVER_EXIT_EMPTY_2026-07-24, HANDOFF §10-10):
        # 세션이 0개가 돼도 서버를 죽일지. 기본 True=현행 동작(마지막 탭 exit 시
        # 서버 자멸) 그대로 보존 — 원격 박스에 서버를 상주시키고 싶은 사용자만
        # `:set exit-empty off` 로 opt-in. off 면 세션 소멸형 3곳(kill_window/
        # kill_session/마지막 pane exit)의 _notify_no_sessions 만 억제되고, 명시
        # kill-server·재시작 실패 폴백은 옵션 무관 항상 종료(server.py 의
        # `_ONOFF_CONTROLS`·servercmd.py `_CMD_TABLE` 참조).
        self.exit_empty = bool(_opts.get("exit_empty", True))
        # Claude 입력칸의 `exit!` 처리(pytmux-679 · claude-exit-bang). 기본 ON(종전 동작).
        # 플러그인 단위 끄기를 대신하는 개별 옵션이다(pytmux-801 S02 — 관리 팝업이 사라져도
        # 끌 길). `exit-bang on|off`, opts.json 영속.
        self.exit_bang = bool(_opts.get("exit_bang", True))
        # Claude 패널 첫 줄의 «가장 최근 프롬프트» 고정 바(pytmux-560 · claude-prompt-history).
        # 기본 ON(종전 동작)이고 플러그인 끄기를 대신하는 개별 옵션이다(pytmux-801 S02 슬라이스 2).
        # 고정 바는 클라가 그리므로 값은 status 로 실려 간다(`prompt_history_bar`).
        # (같은 슬라이스의 디렉터리별 이름 자동 통일 `namesync_auto` 는 pytmux-1056 에서 그 기능과
        #  함께 은퇴했다 — 옛 opts.json 의 그 칸은 안 읽고 다음 저장에서 사라진다.)
        self.prompt_history_bar = bool(_opts.get("prompt_history_bar", True))
        # 시스템 재시작 뒤 진행 중이던 Claude Code 세션 자동 리줌(pytmux-974). 기본 ON.
        self.claude_restore = bool(_opts.get("claude_restore", True))
        # tmux history-limit 동형(pytmux-789): **새로 만드는 패널부터** 이 스크롤백 한도를
        # 쓴다(이미 있는 패널은 제 값을 지킨다 — Pane.history_limit). [HISTORY_MIN,
        # HISTORY_MAX] 로 접는다(상한 = 메모리 안전선). opts.json 영속.
        self.history_limit = clamp_history_limit(_opts.get("history_limit"))
        # 연합 ssh egress 허용목록(S2 후속, 특권 설정). remote_attach/remote_new_window
        # 의 host 는 cmd 프레임을 보낼 수 있는 클라가 정하는 **비신뢰** 문자열이라(이미
        # 옵션 인젝션은 _remote_transport 에서 차단) 데몬의 ssh 목적지를 임의로 조종할
        # 수 있다. 이 목록이 **비어 있지 않으면**(opt-in) 정확히 일치하는 host 만
        # `ssh` 로 띄운다 — 연합 대상을 per-message 클라 입력이 아니라 관리자 특권
        # 설정으로 취급한다. 빈 목록(기본)은 현행대로 임의 host 허용(무변경). 클라
        # cmd 로는 못 바꾸고 opts.json(0600, 서버측)에서만 설정한다. endpoint(로컬 소켓
        # 직결)에는 적용 안 함 — ssh egress 가 아니다. 문자열/리스트 모두 수용.
        _allow = _opts.get("remote_allowed_hosts", [])
        if isinstance(_allow, str):
            _allow = [_allow]
        self.remote_allowed_hosts = [str(h) for h in _allow
                                     if isinstance(_allow, (list, tuple))]
        # Claude 전용 옵션(prompt_clear_message·claude_auto_yes 등)은 claude-code 플러그인이
        # 소유한다 — 아래 featurecalls_life.server_opts_init 이 plugin_opts 네임스페이스로 설치·영속
        # 한다(코어는 키 의미를 모름). 디렉토리 삭제 시 이 속성들이 안 생긴다(delete-to-disable).
        # Claude 사용량 한도(세션·주간 %·계정) — OAuth 사용량 API 결과(pytmux-799 · 880). dict|None.
        # (M18-B 의 5h 분모 학습 _learned_5h_cap 은 S6 T3 분모 근사 폐기로 제거 —
        #  5h% 는 실측만 따른다.)
        self._usage = None
        # (숨은 /usage 프로브의 주기 설정 `usage_refresh_sec` 는 pytmux-880 에서 프로브와 함께
        #  걷었다 — 옛 opts.json 의 그 키는 안 읽고, 다음 저장에서 사라진다.)
        # (인패널 /usage 자동 팝업 신호 _usage_shown_seq 는 2026-06-17 제거 — §3.9.
        #  사용자가 보고 있는 /usage 패널을 전용 모달로 덮는 게 불필요·방해라서.)
        # (플러그인 단위 끄기 `disabled_plugins` 는 pytmux-802 S03 에서 걷었다 — 플러그인은
        #  늘 전부 켜져 있다. 그 키는 위 `migrate_disabled_plugins` 가 개별 옵션으로 옮길
        #  때만 읽고 더는 쓰지 않는다.)
        # 기능 소유 설정 로드(S5 토큰 모듈화 T3 · 직접 호출 = pytmux-808 S09). claude-code 가 자기 설정
        # (claude_auto_yes 등)을 opts.json 의 plugin_opts 네임스페이스(+구 top-level
        # 키 하위호환 shim)에서 읽어 server 속성으로 설치한다 — 코어 __init__ 은 더는
        # 이 설정을 직접 읽지 않는다. 디렉토리 삭제 시 no-op(코어는 의미 모름).
        featurecalls_life.server_opts_init(self, _opts)
        # 기능 서버측 1회 초기화(직접 호출 = pytmux-808 S09). claude-code 가 자기 런타임 상태
        # (사용량 실측 시각 등)를 설치한다. (토큰 DB 연결 상태는 pytmux-885 에서 걷었다.)
        featurecalls_life.server_init(self)
        if _migrated_now:
            self._save_opts()

    # ---- 데몬 부트스트랩 세션 ----
    def ensure_default_session(self, cols: int, rows: int) -> Session:
        if self.sessions:
            return next(iter(self.sessions.values()))
        root = self.spawn_pane(cols, max(MIN_H, rows))
        name = str(self._session_seq)
        self._session_seq += 1
        sess = Session(name, root)
        self.sessions[name] = sess
        return sess

    def _unique_name(self, name: str | None) -> str:
        if not name:
            name = str(self._session_seq)
            self._session_seq += 1
            while name in self.sessions:
                name = str(self._session_seq)
                self._session_seq += 1
            return name
        if name not in self.sessions:
            return name
        i = 1
        while f"{name}-{i}" in self.sessions:
            i += 1
        return f"{name}-{i}"

    def new_session(self, cols: int, rows: int, name: str | None = None) -> Session:
        root = self.spawn_pane(cols, max(MIN_H, rows))
        uname = self._unique_name(name)
        sess = Session(uname, root)
        self.sessions[uname] = sess
        return sess

    def get_or_create_session(self, name: str | None, cols: int, rows: int) -> Session:
        """단일 세션 모델: 요청 이름과 무관하게 항상 하나의 기본 세션에 attach 한다.

        멀티 세션 개념을 사용자 표면에서 제거했으므로(최상위는 탭), 클라이언트의
        세션 이름 요청은 무시하고 단일 세션을 보장/반환한다."""
        return self.ensure_default_session(cols, rows)

    @staticmethod
    def _pane_text_lines(pane: Pane):
        screen = pane.screen
        h = getattr(screen, "history", None)
        ver = _text_version(pane)
        cache = getattr(pane, "_txt_cache", None)
        if cache is not None and cache[0] == ver:
            return cache[1]
        texts = [_row_text(row, screen.columns) for row in h.top] if h else []
        texts.extend(_screen_texts(screen))
        pane._txt_cache = (ver, texts)
        return texts

    def set_buffer(self, text: str):
        if not text:
            return
        self.buffers.insert(0, text)
        del self.buffers[50:]

    def _write_paste(self, pane: Pane, text: str):
        """텍스트를 패널에 입력. 내부 앱이 bracketed paste 를 켰으면 마커로 감싼다
        (멀티라인 붙여넣기가 줄마다 실행되지 않고 한 번의 붙여넣기로 처리됨)."""
        if getattr(pane, "content", None) is not None:
            return                  # 콘텐츠 패널은 입력을 받지 않는다(pytmux-742)
        data = _strip_paste_markers(text.encode("utf-8"))
        # 붙여넣기(모바일 받아쓰기·자동완성 포함)도 프롬프트 추적에 반영한다(Claude
        # 헤더용 — `featurecalls_io.server_paste` · claude → exitbang → prompthistory). 이게 없으면 붙여넣은 Claude
        # 프롬프트는 last_prompt 에 안 잡혀 헤더가 셸 실행 명령("claude")에 머문다.
        # 이후 사용자가 Enter(\r) 를 누르면 누적 본문이 last_prompt 로 확정된다.
        featurecalls_io.server_paste(self, pane, data)
        if pane.bracketed:
            data = b"\x1b[200~" + data + b"\x1b[201~"
        try:
            if pane.pty is not None:
                pane.pty.write(data)
        except OSError:
            pass

    def _reset_view(self, pane: Pane):
        if pane.scroll or pane._match_abs is not None:
            pane.scroll = 0
            pane._match_abs = None
            pane.dirty = True

    def _popup_pane_for(self, sess, pane_id):
        """`pane_id` 가 지금 떠 있는 라이브 팝업의 패널이면 그 패널, 아니면 None.

        팝업 패널은 트리 밖이라 `pane_by_id` 로 못 찾는다 — 키(`input`)·붙여넣기(`paste`)·선택
        복사(`copy_range`)가 같은 술어로 팝업을 가린다(pytmux-640)."""
        popup = getattr(sess, "popup", None) if sess is not None else None
        pp = popup.get("pane") if popup else None
        if pp is not None and pane_id is not None and pane_id == pp.id:
            return pp
        return None

    def paste_text(self, sess: Session, text: str, pane=None):
        """붙여넣기(과 Textual 이 Paste 로 주는 IME 확정분)를 쓴다. `pane` 이 떠 있는 팝업의 패널이면
        그 PTY 로 — 팝업은 «항상 포커스» 라 키와 같은 곳으로 가야 한다(pytmux-640)."""
        if not text:
            return
        pp = self._popup_pane_for(sess, pane)
        if pp is not None:
            self._write_paste(pp, text)
            return
        win = sess.active_window
        if not win:
            return
        self._reset_view(win.active_pane)
        self._write_paste(win.active_pane, text)

    def paste_buffer(self, sess: Session, index=0):
        win = sess.active_window
        if not win or not self.buffers:
            return
        if not (0 <= index < len(self.buffers)):
            index = 0
        self._reset_view(win.active_pane)
        self._write_paste(win.active_pane, self.buffers[index])


    # (활성 패널 Claude 계정 수동 지정 `set_claude_account` 는 pytmux-885 에서 걷었다 — 시나리오
    #  §13 Q7.)


    def set_single_border(self, value=None):
        """단일 패널 테두리 표시 토글. value 미지정 시 반전. opts.json 영속."""
        self.single_border = (not self.single_border) if value is None \
            else bool(value)
        self._save_opts()
        return self.single_border

    def set_window_size(self, value=None):
        """세션 공유 격자 크기 규칙 설정(smallest|latest|largest|focused). value 미지정 시
        smallest→latest→largest→focused→smallest 순환. 유효하지 않은 값은 무시(현행 유지).
        opts.json 영속. 즉시 발효 — 반환값을 받은 명령 핸들러가 세션 재-미러링을
        트리거해 새 규칙으로 다시 레이아웃한다(serverio _handle_cmd)."""
        modes = _WINDOW_SIZE_MODES
        if value is None:
            i = modes.index(self.window_size) if self.window_size in modes else 0
            self.window_size = modes[(i + 1) % len(modes)]
        else:
            v = str(value).strip().lower()
            if v in modes:
                self.window_size = v
        self._save_opts()
        return self.window_size

    def set_win_mouse_motion(self, value=None):
        """Windows 마우스 모션(any-motion) 패스스루 허용 토글(HANDOFF §10-H). value
        미지정 시 반전. **끄면** Windows ConPTY 패널에 any-motion 을 광고하지 않는다 —
        종전에는 그것이 기본이었고(주입 SGR 모션의 프롬프트 누출 방지), 그 누출이 셋 다
        규명된 뒤 실측으로 재확인해 **기본을 켜는 쪽으로 뒤집었다**(pytmux-423 · 근거
        표는 `Server.__init__` 의 그 자리). opts.json 영속. 즉시 발효(다음 레이아웃
        브로드캐스트부터)."""
        self.win_mouse_motion = (not self.win_mouse_motion) if value is None \
            else bool(value)
        self._save_opts()
        return self.win_mouse_motion

    def set_coalesce_repaints(self, value=None):
        """alt-screen 리페인트 코얼레싱 토글(§10 대응 ②). value 미지정 시 반전.
        opts.json 영속. 클라 렌더에는 영향 없는 서버 내부 동작이라 status 불필요."""
        self.coalesce_repaints = (not self.coalesce_repaints) if value is None \
            else bool(value)
        self._save_opts()
        return self.coalesce_repaints

    def set_nest_auto_attach(self, value=None):
        """원격 중첩 자동 승격 토글(NESTED_ATTACH). value 미지정 시 반전. opts.json
        영속. 끄면 승격 요청에 무 ack — 원격 pytmux 는 현행 거부 메시지로 폴백."""
        self.nest_auto_attach = (not self.nest_auto_attach) if value is None \
            else bool(value)
        self._save_opts()
        return self.nest_auto_attach

    def set_history_limit(self, value=None):
        """tmux history-limit 동형(pytmux-789). value 는 정수(문자열 가능) — [HISTORY_MIN,
        HISTORY_MAX] 로 접는다. 숫자가 아니거나 None 이면 현행 유지. **새 패널부터** 발효
        (이미 있는 패널은 그대로). opts.json 영속. 접힌 값을 돌려준다."""
        if value is not None and not isinstance(value, bool):
            try:
                int(str(value).strip())
            except (TypeError, ValueError):
                return self.history_limit
            self.history_limit = clamp_history_limit(value)
            self._save_opts()
        return self.history_limit

    def set_exit_empty(self, value=None):
        """tmux exit-empty 동형 토글. value 미지정 시 반전. opts.json 영속.
        off(False)=세션 0개여도 서버 상주(원격 federation 링크 보존용)."""
        self.exit_empty = (not self.exit_empty) if value is None else bool(value)
        self._save_opts()
        return self.exit_empty

    def set_exit_bang(self, value=None):
        """Claude 입력칸 `exit!` 처리 토글(pytmux-801). value 미지정 시 반전. opts.json 영속."""
        self.exit_bang = (not self.exit_bang) if value is None else bool(value)
        self._save_opts()
        return self.exit_bang

    def set_prompt_history_bar(self, value=None):
        """Claude 패널 고정 프롬프트 바 토글(pytmux-801). value 미지정 시 반전. opts.json 영속."""
        self.prompt_history_bar = (not self.prompt_history_bar) if value is None else bool(value)
        self._save_opts()
        return self.prompt_history_bar

    def set_claude_restore(self, value=None):
        """재시작 뒤 Claude 세션 자동 리줌 토글(pytmux-974). value 미지정 시 반전. opts.json 영속.
        끄면 어느 패널에서 어떤 세션이 돌았는지 기록하지 않고, 다음 기동에 리줌하지도 않는다."""
        self.claude_restore = (not self.claude_restore) if value is None else bool(value)
        self._save_opts()
        restore = sessionrestore.controller(self)
        if restore is not None:
            restore.option_changed()
        return self.claude_restore

    def set_vt_parser(self, value):
        """VT 파서 백엔드 선택("pyte"|"native"). 다른 값은 무시(현행 유지). opts.json
        영속. **재시작 시 발효** — 기존 패널은 startup/복원 때 패널별 토크나이저가
        만들어지므로(model.Pane), 다음 작업 보존 재시작이나 respawn 에서 새 백엔드를
        채택한다. 라이브 패널 거동은 즉시 바뀌지 않는다. docs/VT_PARSER_TRADEOFF §8."""
        if value not in ("pyte", "native"):
            return self.vt_parser
        self.vt_parser = value
        self._save_opts()
        return self.vt_parser

    def list_tab_layouts(self) -> list[str]:
        return sorted(self._load_slots().keys())

    def save_tab_layout(self, sess: Session, name: str) -> bool:
        """활성 탭의 윈도우+패널 레이아웃을 이름 슬롯으로 저장."""
        tab = sess.active_tab
        if not tab or not name:
            return False
        slots = self._load_slots()
        slots[name] = self._serialize_node(tab.window.root)
        self._save_slots(slots)
        return True

    def load_tab_layout(self, sess: Session, name: str,
                        new_tab: bool = False) -> bool:
        """저장된 레이아웃을 현재 탭에 덮어쓰거나(new_tab=False) 새 탭으로 연다."""
        spec = self._load_slots().get(name)
        if not spec:
            return False
        c = self.clients_of(sess)
        cols = c.cols if c else 80
        rows = c.rows if c else 24
        root = self._build_node(spec, cols, rows)
        win = Window(root)
        win._active = root if isinstance(root, Pane) else root.first_pane()
        win._fix_parents(root, None)
        if new_tab:
            idx = len(sess.tabs)
            sess.tabs.append(Tab(idx, name, win))
            sess.last_index = sess.active_index
            sess.active_index = idx
        else:
            old = sess.active_tab
            if old is None:
                return False
            sessionrestore.forget(self, old.window.panes(), tabs=(old.wid,))
            for p in old.window.panes():   # 기존 패널 정리 후 교체
                self._destroy_pane_proc(p)
            old.window = win
        return True

    @staticmethod
    def _arg_onoff(args):
        """control 토글 인자 파싱: 'on'→True, 'off'→False, 그 외→None(현재값 토글).
        single-border/coalesce 공용."""
        return True if "on" in args else (False if "off" in args else None)

    # `pytmux cmd <명령> [on|off]` 의 **즉시 "on"/"off" 반환** 토글 표(#5.9 — 종전
    # 6벌 복붙 elif 를 dict 조회 한 줄로 일원화). 값은 set_* setter 메서드 이름이며
    # bool(현재 상태)을 돌려준다. single-border 는 레이아웃(박스 유무)이 바뀌어
    # broadcast 가 필요하므로 이 표가 아니라 별도 분기로 둔다.
    _ONOFF_CONTROLS = {
        # (capture-output/capture-toggle 는 pytmux-930 에서 REC 와 함께 은퇴했다 —
        #  등록되지 않은 옛 이름은 아래의 일반 명령 처리에서 unknown으로 돌아간다.)
        # Claude 토글도 claude-code 플러그인 소유로 이전됐다 — 이제 코어 표엔
        # 없고, handle_control 이 아래 else 에서 `featurecalls_io.server_control` 로 넘긴다.
        # (종전엔 여기 엔트리가 플러그인 소유 setter 를 가리켜, 플러그인 부재 시
        #  getattr 무가드로 AttributeError 가 났다 — delete-to-disable 위반 수정.)
        "coalesce-repaints": "set_coalesce_repaints",
        "coalesce": "set_coalesce_repaints",
        "nest-auto-attach": "set_nest_auto_attach",
        "nest-attach": "set_nest_auto_attach",
        "exit-empty": "set_exit_empty",
        "exit-bang": "set_exit_bang",
        "prompt-history-bar": "set_prompt_history_bar",
        # (namesync-auto 는 pytmux-1056 에서 은퇴했다 — 아래 else 의 `featurecalls_io.server_control`
        #  이 은퇴 표로 안내를 돌려준다. REC 의 옛 이름과 같은 길이다.)
        "claude-restore": "set_claude_restore",
    }

    def handle_control(self, line: str):
        """외부 CLI(`pytmux cmd ...`)에서 보낸 명령을 서버 측에서 처리한다."""
        # 비-str line(악성·버그 인증 클라가 보낸 int/None/list 등)은 shlex.split 에서
        # AttributeError 로 새 handle_client 밖으로 전파된다(트레이스백 노이즈 + 연결
        # 비정상 드롭). R1(비-dict 첫 프레임) 가드와 같은 철학으로 깨끗이 거절한다.
        # 런타임 발견: redteam post-auth 퍼징(SECURITY_REVIEW §11 R3).
        if not isinstance(line, str):
            return "bad-line"
        try:
            parts = shlex.split(line)
        except ValueError:
            parts = line.split()
        if not parts:
            return "empty"
        c, args = parts[0], parts[1:]

        def opt(flag):
            return args[args.index(flag) + 1] if flag in args and \
                args.index(flag) + 1 < len(args) else None

        def first_int():
            for a in args:
                if a.lstrip("-").isdigit():
                    return int(a.lstrip("-"))
            return None
        tname = opt("-t")
        sess = self.sessions.get(tname) if tname else next(
            iter(self.sessions.values()), None)
        if c == "kill-server":
            sessionrestore.stopping(self, "kill")
            self._notify_no_sessions()
            return "ok"
        if c in ("new-session", "new"):
            self.new_session(80, 24, opt("-s"))
        elif sess is None:
            return "no session"
        elif c in self._ONOFF_CONTROLS:          # 즉시 on/off 반환 토글(#5.9 표)
            setter = getattr(self, self._ONOFF_CONTROLS[c])
            return "on" if setter(self._arg_onoff(args)) else "off"
        elif c == "vt-parser":
            # VT 파서 백엔드 선택(pyte|native) — on/off 가 아니라 문자열 인자.
            # 재시작 시 발효. 결과 백엔드명을 반환(잘못된 값이면 현행 유지).
            return self.set_vt_parser(args[0].lower() if args else "")
        elif c in ("new-window", "neww", "new-tab", "newt"):
            # -c <경로> 로 시작 디렉토리 지정(tmux 호환). 없으면 default-path 기본.
            self.new_window(sess, path=opt("-c"))
        elif c in ("kill-window", "killw", "kill-tab", "killt"):
            self.kill_window(sess)
        elif c == "close-tab":
            # pytmux-722 — 탭의 앱·셸·손자까지 끝낸다(cmd 경로 close_window 와 같은 메서드).
            self.close_window(sess)
        elif c in ("split-window", "splitw"):
            # tmux 규약: -h = 좌우(lr), -v/기본 = 상하(tb), -c <경로> = 시작 디렉토리.
            self.split_pane(sess, "lr" if "-h" in args else "tb", path=opt("-c"))
        elif c in ("select-window", "selectw", "select-tab", "selectt"):
            i = first_int()
            if i is not None:
                self.select_window(sess, i)
        elif c in ("rename-window", "renamew", "rename-tab", "renamet"):
            self.rename_window(sess, " ".join(a for a in args
                                              if not a.startswith("-")))
        elif c in ("move-tab-left", "move-tab-right",
                   "move-tab-first", "move-tab-last"):
            self.move_current_tab(sess, c[len("move-tab-"):])
        elif c in ("layout-save", "save-tab-layout"):
            self.save_tab_layout(sess, " ".join(a for a in args
                                                 if not a.startswith("-")))
        elif c in ("layout-load", "load-tab-layout"):
            nm = " ".join(a for a in args if not a.startswith("-"))
            self.load_tab_layout(sess, nm, new_tab=("-n" in args))
        elif c in ("kill-session", "kills"):
            self.kill_session(tname or sess.name)
        elif c in ("restart-server", "restart"):
            # 작업 보존 재시작(re-exec). 셸/PTY 보존(docs/internal/RESTART_SCENARIO.md).
            return "restarting" if self.restart_server() else "unsupported"
        elif c in ("restart-all", "full-restart", "restart-client-server"):
            # 전체 재시작(외부 CLI 트리거): 서버 work-preserving re-exec + 연결된
            # 클라가 새 코드로 relaunch 하도록 통지에 relaunch 플래그를 싣는다.
            # 클라-측 :restart-all(begin_restart("all"))과 동일 효과를 외부에서
            # 트리거 — `pytmux cmd restart-all`. 클라 relaunch 는 각 클라가 끊김
            # 처리에서 os.execv 로 수행(client.py). 클라 없으면 서버만 재시작.
            return ("restarting" if self.restart_server(relaunch_clients=True)
                    else "unsupported")
        elif c in ("send-keys", "send"):
            self._control_send_keys(sess, args)
        elif c in ("single-border", "pane-border"):
            # 레이아웃(박스 유무)이 바뀌므로 _ONOFF_CONTROLS 표(즉시 반환)가 아니라
            # 여기서 처리해 아래 broadcast 로 떨어지게 한다.
            self.set_single_border(self._arg_onoff(args))
        elif c == "win-mouse-motion":
            # 광고 mouse 레벨(any-motion 캡)이 바뀌므로 single-border 와 같이
            # broadcast 분기로 처리(HANDOFF §10-H). `pytmux cmd win-mouse-motion on`.
            self.set_win_mouse_motion(self._arg_onoff(args))
        elif c == "history-limit":
            # `pytmux cmd history-limit 20000` — 새 패널부터(tmux 동형). 인자 없으면 현재값만.
            self.set_history_limit(args[0] if args else None)
        elif c in ("window-size", "winsize"):
            # 세션 공유 격자 크기 규칙(smallest|latest|largest). 인자 없으면 순환 토글.
            # 공유 크기가 바뀌므로 아래 broadcast(_send_full)로 전 클라 재-미러링.
            # `pytmux cmd window-size latest`.
            self.set_window_size(args[0] if args else None)
        else:
            # 코어 표에 없는 명령 → 기능(blocks: shell-integration · claude: 토글·토큰 동기화)
            # 에 마지막 기회를 준다(`featurecalls_io.server_control` · pytmux-809 S10). 처리한
            # 기능이 결과 문자열(예: 'on'/'off')을 주면 그대로 회신하고, 아무도 아니면 'unknown'.
            r = featurecalls_io.server_control(self, sess, c, args)
            return r if r is not None else f"unknown: {c}"
        for cl in list(self.clients):
            self._spawn(self._send_full(cl), "control_broadcast")
        return "ok"

    @staticmethod
    def _control_send_keys(sess: Session, args):
        sp = {"Enter": b"\r", "Tab": b"\t", "Space": b" ", "Escape": b"\x1b",
              "BSpace": b"\x7f"}
        win = sess.active_window
        if not win:
            return
        out = b""
        for a in (x for x in args if not x.startswith("-")):
            if a in sp:
                out += sp[a]
            elif a.startswith("C-") and len(a) == 3 and a[2].isalpha():
                out += bytes([ord(a[2].lower()) - 96])
            else:
                out += a.encode("utf-8")
        if out:
            ap = win.active_pane
            try:
                if ap is not None and ap.pty is not None:
                    ap.pty.write(out)
            except OSError:
                pass

    @staticmethod
    def _stop_pipe(pane):
        sink = getattr(pane, "pipe_proc", None)
        if sink is not None:
            sink.close(terminate=True)
            pane.pipe_proc = None

    @staticmethod
    def _finish_pipe(pane):
        """패널이 사라질 때 — 밀린 것을 다 쓴 뒤 stdin 을 닫는다(`_pane_eof` 와 같은 끝맺음)."""
        sink = getattr(pane, "pipe_proc", None)
        if sink is not None:
            sink.close()
            pane.pipe_proc = None

    def pipe_pane(self, sess: Session, cmd: str):
        win = sess.active_window
        if not win or not win.active_pane or getattr(self, "_pipes_stopping", False):
            return
        pane = win.active_pane
        current = pane.pipe_proc
        if isinstance(current, _PendingPipe) and current.cmd == cmd:
            return
        self._stop_pipe(pane)
        if cmd:
            pending = _PendingPipe(cmd)
            pane.pipe_proc = pending
            if not hasattr(self, "_pipe_starts"):
                self._pipe_starts = {}
                self._pipe_sinks = weakref.WeakSet()
            self._pipe_starts[pending] = self._spawn(self._start_pipe(pane, pending), "pipe_pane_start")

    async def _start_pipe(self, pane, pending):
        try:
            # 연타해도 패널마다 Popen 하나만 실행하고, 밀린 옛 명령은 건너뛴다.
            lock = getattr(pane, "_pipe_start_lock", None)
            if lock is None:
                lock = pane._pipe_start_lock = asyncio.Lock()
            async with lock:
                if pending.cancelled:
                    return
                # 기본 실행기는 종료 시 막힌 생성까지 기다린다.
                sink = await pty_backend.run_in_daemon(pending.spawn)
                if sink is not None:
                    self._pipe_sinks.add(sink)
            if pane.pipe_proc is pending:
                pane.pipe_proc = pending.take()
        except (OSError, ValueError):
            self._log_error("pipe_pane_spawn")
        finally:
            self._pipe_starts.pop(pending, None)
            if pane.pipe_proc is pending:
                pane.pipe_proc = None
                pending.close(terminate=True)

    def capture_pane(self, sess: Session, full=False):
        win = sess.active_window
        if not win or not win.active_pane:
            return 0
        p = win.active_pane
        texts = self._pane_text_lines(p) if full else _screen_texts(p.screen)
        text = "\n".join(texts).rstrip("\n")
        self.set_buffer(text)
        return len(text)

    def clear_history(self, sess: Session):
        win = sess.active_window
        if not win or not win.active_pane:
            return
        p = win.active_pane
        try:  # 메인 스크롤백을 비운다(대체 화면 중이어도)
            # 절대 행의 원점이 내려온다 — 셸 블록의 행을 그만큼 당긴다(pytmux-1015).
            featurecalls_life.pane_scrollback_dropped(p, len(p._main.history.top))
            p._main.history.top.clear()
            p._main.history.bottom.clear()
        except AttributeError:   # pyte 내부 구조 방어(history 없는 화면 등)
            pass
        p.scroll = 0
        p._match_abs = None
        p.dirty = True

    def _buffers_msg(self):
        return {"t": "buffers", "items": [
            {"i": i, "preview": (b.splitlines()[0] if b.splitlines() else "")[:50]}
            for i, b in enumerate(self.buffers)]}

    def search_pane(self, sess: Session, query, direction="up", *, rows=None, client=None):
        for _ in self._pane_search_steps(sess, query, direction, rows=rows, client=client):
            pass

    def _pane_search_steps(self, sess, query, direction, *, rows, client):
        win = sess.active_window
        if not win or not win.active_pane:
            return
        p = win.active_pane
        if query:  # 새 검색어 → 현재 뷰부터 다시
            if compile_search(query)[0] is None:
                return   # 잘못된 식 — 호출부(_cmd_search)가 알림으로 말했다. 이전 검색 유지
            p.search_query = query
            p._match_abs = None
            # n/N 은 검색어 없이 온다 — 고른 블록 안 검색이 첫 이동에서 밖으로 새지 않게
            # 범위도 검색어와 함께 기억한다(pytmux-698).
            p._search_rows = rows
        rows = p._search_rows
        q = p.search_query
        if not q:
            return
        rx = compile_search(q)[0]
        if rx is None:
            return
        request = p._search_request = object()
        frozen = False
        while True:
            version = _text_version(p)
            total = version[3] + version[4]
            lines = p.screen.lines
            lo, hi = 0, total - 1
            if rows is not None:
                lo, hi = max(lo, rows[0]), min(hi, rows[1])
            if p._match_abs is not None:
                cur = p._match_abs
            elif rows is not None:
                # 고른 범위의 양끝도 찾도록 그 바로 바깥에서 시작한다.
                cur = hi + 1 if direction == "up" else lo - 1
            else:
                cur = (total - p.scroll) - 1  # 현재 뷰 하단
            rng = (range(min(cur - 1, hi), lo - 1, -1) if direction == "up"
                   else range(max(cur + 1, lo), hi + 1))
            if not rng:
                return
            screen = p.screen
            hist = getattr(screen, "history", None)
            history = hist.top if hist else ()
            hlen = len(history)
            scrolled = screen.scrolled
            cache = getattr(p, "_txt_cache", None)
            if cache is not None and cache[0] == version:
                texts = (cache[1][i] for i in rng)
                frozen = True
            else:
                visible = None
                if frozen:
                    history, visible = tuple(history), tuple(_screen_texts(screen))
                texts = _range_texts(screen, history, visible, rng)
            found = None
            deadline = time.perf_counter() + _SEARCH_SLICE
            for count, (i, text) in enumerate(zip(rng, texts), 1):
                if _matches(rx, text):
                    found = i
                    break
                if count % _SEARCH_CHUNK == 0 or time.perf_counter() >= deadline:
                    yield
                    if (sess.active_window is not win or win.active_pane is not p
                            or p._search_request is not request or p.screen is not screen):
                        return
                    if not frozen and version != _text_version(p):
                        # 새 좌표에서 다시 찾는다. 바뀐 deque의 반복자는 이어 쓸 수 없다.
                        break
                    deadline = time.perf_counter() + _SEARCH_SLICE
            if version == _text_version(p):
                break
            if frozen:
                if found is None or screen.columns != version[2]:
                    return
                # 스냅샷 뒤에도 출력이 흘렀다면 현재 좌표에서 같은 일치를 확인한다.
                now_hist = p._history_len()
                found += now_hist - hlen - (screen.scrolled - scrolled)
                if not 0 <= found < now_hist + screen.lines:
                    return
                if rows is not None and not rows[0] <= found <= rows[1]:
                    return
                row = screen.history.top[found] if found < now_hist else screen.buffer[found - now_hist]
                if not _matches(rx, _row_text(row, screen.columns)):
                    return
                break
            frozen = True
        if found is None:
            return
        p._match_abs = found
        if client is not None:
            self._fold_search_hit(client, p, found)
        hist = p._history_len()
        target_start = max(0, found - lines // 2)
        p.scroll = max(0, min(hist, hist - target_start))
        p.dirty = True

    # ---- 전역 검색(pytmux-27 ① — 로컬 탭 전수) ----
    def search_all_hit_line(self, texts, line: int, query: str) -> int:
        """결과 줄의 **지금** 위치. 어긋났으면 같은 검색어를 가장 가까운 곳에서 다시 찾는다.

        목록에 실린 절대 행 번호는 **검색한 그 순간의 스냅샷**이다. 그 뒤 그 패널이
        출력을 더 내면 스크롤백 상한(protocol.HISTORY)에서 옛 줄이 밀려 나가 번호가
        통째로 당겨진다 — 번호를 그대로 믿고 뛰면 엉뚱한 줄이 뷰 가운데 오고, 그건
        "점프가 가끔 빗나간다"로만 보인다. 못 찾으면(그 줄이 아예 밀려 나갔다)
        클램프한 번호로 간다 — 안 뛰는 것보다 그 근처가 낫다."""
        n = len(texts)
        if not n:
            return 0
        clamped = max(0, min(n - 1, line))
        # 패널 검색(n/N)과 **같은 규칙**으로 맞춘다(`re:` = 정규식 · pytmux-789) — 점프한
        # 뒤 그 검색어가 `search_query` 로 남아 n/N 이 이어 쓰므로, 여기서만 글자 그대로
        # 보면 목록이 가리킨 줄과 n/N 이 찾는 줄이 갈린다.
        rx = compile_search(query)[0] if query else None
        if rx is None:
            return clamped
        if 0 <= line < n and search_spans(rx, texts[line]):
            return line
        best = None
        for i, t in enumerate(texts):
            if search_spans(rx, t) and (best is None
                                        or abs(i - line) < abs(best - line)):
                best = i
        return clamped if best is None else best

    async def _search_scan_pane(self, sess, pane, rx, per_pane, room, client, retries):
        """(화면, 찾은 줄, 패널 상한에 걸렸나, 남은 몫에서 끊었나). 패널이 사라졌으면 None."""
        # 처음에는 deque를 그대로 순회한다. 양보 중 출력이 바뀐 경우에만
        # 불변 이력 행의 참조와 화면 글을 잡아 한 시점의 줄 번호로 다시 센다.
        frozen = not retries[pane]
        while True:
            version = _text_version(pane)
            screen = pane.screen
            hist = getattr(screen, "history", None)
            rows = hist.top if hist else ()
            visible = _screen_texts(screen)
            cache = getattr(pane, "_txt_cache", None)
            if cache is not None and cache[0] == version:
                texts = iter(cache[1])
                frozen = True
            else:
                if frozen:
                    rows, visible = tuple(rows), tuple(visible)
                cols = screen.columns
                texts = chain((_row_text(row, cols) for row in rows), visible)
            restart = capped = cut = False
            hits = []
            deadline = time.perf_counter() + _SEARCH_SLICE
            for i, text in enumerate(texts):
                if _matches(rx, text):
                    if len(hits) >= per_pane:
                        capped = True
                        break
                    hits.append((i, text.strip()[:SEARCH_ALL_PREVIEW_CHARS]))
                    if len(hits) >= room:
                        cut = True
                        break
                if (i + 1) % _SEARCH_CHUNK == 0 or time.perf_counter() >= deadline:
                    await asyncio.sleep(0)
                    if client is not None and (client not in self.clients or client.session is not sess):
                        raise asyncio.CancelledError
                    if not any(pane in tab.window.panes() for tab in sess.tabs):
                        return None
                    if pane.screen is not screen and retries[pane]:
                        # 마지막 시도는 화면이 또 바뀌어도 잡아 둔 줄을 끝까지 읽는다.
                        retries[pane] -= 1
                        restart = True
                        break
                    if not frozen and _text_version(pane) != version:
                        restart = True
                        break
                    deadline = time.perf_counter() + _SEARCH_SLICE
            if not restart:
                return screen, hits, capped, cut
            frozen = True

    async def search_all_panes(self, sess: Session, query,
                               limit: int = SEARCH_ALL_MAX_HITS,
                               per_pane: int = SEARCH_ALL_MAX_PER_PANE, *, client=None):
        """열린 **모든 로컬 탭·패널**의 스크롤백에서 query 를 찾아 결과 목록을 만든다.

        `search_pane` 과 갈리는 지점: 그쪽은 활성 패널 **하나 안에서** 다음 히트로
        옮겨 다니는 것(n/N)이고, 이쪽은 **목록**을 만든다 — 모양이 다르므로 명령도
        다르다(`search` vs `search_all`).

        ⛔ **여기서 훑는 것은 로컬 패널뿐이다.** 원격 탭의 스크롤백은 이 서버에 없다
        (상류가 갖고 있고 우리는 중계된 화면을 본다 — `serverremote`). 거기까지
        모으는 것은 **호출부**가 한다: `_cmd_search_all` 이 이 결과에
        `remote_search_merge` 로 상류 결과를 합쳐 한 벌로 내보낸다(pytmux-27 ②).
        경계를 여기에 그은 이유는 이 함수가 **순수하게 로컬**이어야 시험이 팬아웃
        없이 로컬 성질만 재고, 팬아웃 시험이 로컬 스캔에 안 얽히기 때문이다.

        `limit` 은 와이어에서 올 수 있다(다운스트림이 자기 남은 예산을 실어 보낸다) —
        상수를 넘지 못하게 **여기서** 조인다. 상한이 사는 자리가 곧 상한을 지키는
        자리다.

        팝업 패널(`display-popup`)은 트리 밖이라 `window.panes()` 에 안 잡힌다 —
        수명이 모달만큼 짧아 목록의 항목으로 삼을 값이 없다(일부러 제외).
        """
        q = (query or "").strip()
        # ⚠ `limit` 만 조인다 — `per_pane` 은 와이어에 없는 **호출부 손잡이**다
        # (시험이 상한 동작을 재려고 크게 준다). 신뢰불가 입력만 좁힌다.
        limit = max(1, min(SEARCH_ALL_MAX_HITS, int(limit)))
        blank = {"items": [], "panes": 0, "truncated": False, "capped_panes": 0,
                 "cap": limit, "per_pane": per_pane}
        found = {}

        def collect():
            """지금 탭 배치로 합친 결과 · 더 훑을 패널(없으면 None) · 그 패널의 남은 몫."""
            out = dict(blank, items=[])
            for win, tab in enumerate(sess.tabs):
                for pane in tab.window.panes():
                    if pane not in retries:
                        continue
                    room = limit - len(out["items"])
                    if pane not in found:
                        return out, pane, room
                    if found[pane] is None:
                        continue
                    screen, hits, capped, cut = found[pane]
                    if screen is not pane.screen and retries[pane]:
                        retries[pane] -= 1
                        return out, pane, room
                    if cut and len(hits) < room:    # 앞 패널이 닫혀 몫이 늘었다
                        return out, pane, room
                    out["panes"] += 1
                    out["items"].extend({"win": win, "wid": tab.wid, "tab": tab.name,
                                         "pane": pane.id, "title": pane.title, "line": i, "text": text}
                                        for i, text in hits[:room])
                    if len(hits) >= room:
                        out["truncated"] = True
                        return out, None, 0
                    out["capped_panes"] += capped
            return out, None, 0

        # 패널 검색과 같은 규칙(`re:` = 정규식, 그 밖은 글자 그대로 · 대소문자 무시 —
        # pytmux-789). 잘못된 식은 빈 결과다 — 사람에게 말하는 것은 호출부
        # (`_cmd_search_all`)가 한다.
        rx = compile_search(q)[0] if q else None
        if rx is None:
            return blank
        # 새 패널이 계속 생겨도 끝나도록 검색 대상과 화면 교체 횟수를 처음에 고정한다.
        retries = {p: 2 for tab in sess.tabs for p in tab.window.panes()}
        while True:
            out, pane, room = collect()
            if pane is None:
                return out
            await asyncio.sleep(0)
            if client is not None and (client not in self.clients or client.session is not sess):
                raise asyncio.CancelledError
            found[pane] = await self._search_scan_pane(sess, pane, rx, per_pane, room, client, retries)

    def search_goto(self, sess: Session, wid=None, win=None, pane=None,
                    line: int = 0, query: str = "", *, client=None) -> bool:
        """결과 한 줄이 가리키는 자리(탭 + 패널 + 스크롤)로 간다. 갔으면 True.

        탭은 **wid 로 먼저** 찾는다 — 목록을 보는 동안 탭이 닫히거나 자리를 옮기면
        index 는 다른 탭을 가리키기 때문이다(index 는 그다음 폴백).

        찾은 줄은 뷰 **가운데**에 둔다. `claude_jump_prompt` 이 상단에 놓는 것과
        갈리는데, 그쪽은 프롬프트가 **한 턴의 시작**이라 아래로 읽어 내려가는 것이고
        검색 히트는 앞뒤 맥락을 같이 봐야 하기 때문이다(= `search_pane` 과 같은 규칙).

        점프한 뒤 `search_query`/`_match_abs` 를 그 자리에 세워 둔다 — 목록을 닫고
        곧바로 n/N 으로 그 패널 안을 이어서 훑을 수 있다."""
        idx = None
        if wid is not None:
            idx = next((i for i, t in enumerate(sess.tabs) if t.wid == wid), None)
        if idx is None and isinstance(win, int) and 0 <= win < len(sess.tabs):
            idx = win
        if idx is None:
            return False
        w = sess.tabs[idx].window
        p = w.pane_by_id(pane)
        if p is None:
            return False
        self.select_window(sess, idx)
        w.active_pane = p
        found = self.search_all_hit_line(self._pane_text_lines(p), line, query)
        if query:
            p.search_query = query
        p._search_rows = None
        p._match_abs = found
        if client is not None:
            self._fold_search_hit(client, p, found)
        hist = p._history_len()
        target_start = max(0, found - p.screen.lines // 2)
        p.scroll = max(0, min(hist, hist - target_start))
        p.dirty = True
        return True

    def select_pane_cycle(self, sess: Session):
        win = sess.active_window
        if not win:
            return
        ps = win.panes()
        if win.active_pane in ps:
            i = ps.index(win.active_pane)
            win.active_pane = ps[(i + 1) % len(ps)]

    def resize_split(self, sess: Session, sid: int, ratio: float):
        win = sess.active_window
        if not win:
            return
        sp = win.split_by_id(sid)
        if sp:
            sp.ratio = max(0.05, min(0.95, ratio))

    def resize_dir(self, sess: Session, direction: str, cells: int = 3):
        win = sess.active_window
        if not win:
            return
        orient = "lr" if direction in ("left", "right") else "tb"
        node = win.active_pane
        while node.parent is not None:
            p = node.parent
            if p.orient == orient:
                avail = (p.rect[2] if orient == "lr" else p.rect[3]) - 1
                if avail > 0:
                    d = cells / avail
                    if direction in ("left", "up"):
                        p.ratio = max(0.05, min(0.95, p.ratio - d))
                    else:
                        p.ratio = max(0.05, min(0.95, p.ratio + d))
                return
            node = p

    # ---- 클라이언트 통신 ----
    def clients_of(self, sess: Session):
        for c in self.clients:
            if c.session is sess:
                return c
        return None

    def _session_of_pane(self, pane: Pane) -> Session | None:
        """패널이 속한 세션을 찾는다(어느 탭/윈도우든, **팝업 패널 포함**).

        팝업 패널은 트리 밖이라 window.panes() 로는 안 잡힌다 — 여기서 빠지면 팝업 안
        앱이 마우스 트래킹을 켜고 꺼도 레이아웃 재방송이 안 나가(serverpty 의
        update_mouse_modes 경로) 클라가 패스스루를 열고 닫을 수 없고, stale 회수
        (_reap_stale_mouse)도 팝업만 비켜 간다."""
        for sess in self.sessions.values():
            for t in sess.tabs:
                if pane in t.window.panes():
                    return sess
            pu = getattr(sess, "popup", None)
            if pu and pu.get("pane") is pane:
                return sess
        return None

    def _session_size(self, sess: Session):
        """세션 공유 격자 크기(미러링). window_size 규칙에 따라 결정한다(tmux 동형):
          smallest       = min(모든 클라) — 가장 작은 뷰어에 맞춰 아무도 안 잘림.
          largest        = max(모든 클라).
          latest(기본)   = 마지막으로 조작된(last_active 최대) 클라 크기. 아직 아무
                           조작도 없으면(모두 0) smallest 로 폴백 — **attach 는 조작이
                           아니다**(사람의 결정 · 위 `__init__` 의 window_size 주석).
          focused        = latest + 포커스 획득도 조작으로 센다(pytmux-671 · 기본).
        latest/largest 에선 작은 코-뷰어가 공유 격자를 다 못 담아 우/하단이 잘린다
        (클라측 _composite 은 vw<W 라 레터박스 없이 crop). MIN 클램프는 공통."""
        cs = [c for c in self.clients if c.session is sess]
        if not cs:
            return 80, 24
        mode = getattr(self, "window_size", "focused")
        if mode == "largest":
            cols = max(c.cols for c in cs)
            rows = max(c.rows for c in cs)
        elif mode in ("latest", "focused"):
            # focused(pytmux-671) = latest 의 조작 시각에 **포커스 획득 시각**을 더한다 —
            # 둘 중 늦은 것이 그 클라의 「마지막으로 격자를 청한 때」다.
            if mode == "focused":
                def claim(c):
                    return max(c.last_active, getattr(c, "focus_at", 0.0))
            else:
                def claim(c):
                    return c.last_active
            act = max(cs, key=claim)
            if claim(act) <= 0:                   # 아무도 조작 전 → smallest 폴백
                cols = min(c.cols for c in cs)
                rows = min(c.rows for c in cs)
            else:
                cols, rows = act.cols, act.rows
        else:                                     # smallest
            cols = min(c.cols for c in cs)
            rows = min(c.rows for c in cs)
        return (max(MIN_W, cols), max(MIN_H, rows))

def run_server(sock_path: str, resume_path: str | None = None):
    try:
        srv = Server(sock_path, resume_path)
    except BaseException:
        # 부팅 실패(예: `features.import_all()` 이 깨진 기능에서 터짐 — SC9)는 그대로 시끄럽게
        # 올려 보낸다(트레이스백 → boot.log). 다만 launcher 가 `Server()` **앞에서** 띄운
        # pty-host(레버 H prespawn)는 아무도 안 붙은 채 고아로 남으므로, 그것만 pid 로 거둔다
        # (pytmux-829). 이미 떠 있던 host(재시작 — 사용자의 셸)는 기록이 없어 손대지 않는다.
        try:
            from . import ptyhostmgr
            ptyhostmgr.reap_unused_prespawned_host(sock_path)
        except Exception:
            pass
        raise
    # 프로덕션 데몬에서만 외부 종료 시그널(SIGTERM/SIGHUP)을 핸들링한다(serve 가
    # 이 플래그를 보고 설치). 테스트 harness 는 serve() 를 직접 호출하므로 켜지지
    # 않아 시그널 핸들러의 프로세스 전역 자원이 루프 간 누수되지 않는다.
    srv._handle_signals = True
    # 프로덕션 데몬에서만 콜드 스타트 첫 패널 선(先)spawn 을 켠다(serve 가 이 플래그를
    # 보고 listen 직후 기본 세션을 미리 만든다). 테스트는 serve() 를 직접 불러 빈 세션
    # 상태를 기대하므로 끄여 둔다(_handle_signals 와 동일한 프로덕션-전용 패턴).
    srv._prewarm_session = True
    srv._claude_restore_active = True
    # 프로덕션 데몬에서만 「이 엔드포인트의 앞 주인을 거둔다」를 켠다(pytmux-435 ·
    # serve() 가 bind 앞에서 이 플래그를 본다). ⛔ 테스트에서 켜면 안 된다 —
    # harness 는 한 프로세스에서 serve() 를 여러 번 띄우고 상태 디렉터리를 공유할 수
    # 있어, 앞 회차가 게시한 pid(= **러너 자신**)를 앞 주인으로 지목한다.
    # `_handle_signals`·`_prewarm_session` 과 같은 프로덕션-전용 패턴이다.
    srv._evict_stale_owner = True
    try:
        asyncio.run(srv.serve())
    except (KeyboardInterrupt, RuntimeError):
        pass
    except Exception:
        # serve() 밖으로 샌 미처리 예외 = 서버 치명 종료(동시종료의 '서버 사망'
        # 변종). 데몬은 stderr 가 /dev/null 이라 평소엔 흔적 없이 사라지는데,
        # 트레이스백을 `<sock>.error.log` 에 남겨 다음 조사에서 원인을 잡게 한다
        # (docs/INVESTIGATION §3·§7.5). 로깅 후 재전파하지 않고 조용히 종료한다
        # — 프로세스는 어차피 끝나고, 정리는 OS 가 fd 를 닫으며 마무리한다.
        try:
            srv._log_error("run_server(fatal)")
        except Exception:
            pass
        # stderr 로도 낸다. ① 자동 기동 경로는 stderr 를 `<sock>.boot.log` 로 돌려
        # 두므로(proc.spawn_detached stderr_path) 런처가 실패 사유를 사용자에게
        # 그대로 전할 수 있고, ② error.log 자체를 못 쓰는 실패(소켓 디렉터리 부재
        # → bind FileNotFoundError → 로그 경로도 같은 없는 디렉터리)에선 이쪽이
        # **유일한 흔적**이다. 종전엔 그런 서버가 출력 한 줄 없이 rc=0 으로 사라져
        # 런처가 '서버 기동 실패' 만 찍었다(원인 0줄).
        try:
            import sys
            traceback.print_exc(file=sys.stderr)
            sys.stderr.flush()
        except Exception:
            pass
    finally:
        # 종료 시 풀에 남은 미사용 의사콘솔(OpenConsole 호스트)을 닫아 고아를 막는다.
        try:
            from . import conpty
            conpty._pool_drain()
        except Exception:
            pass
