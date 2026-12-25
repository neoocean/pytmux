"""PTY/패널 생성·자식 셸 fork·출력 feed(폭주 드레인·슬라이스 ingest)·EOF 처리
서버 로직 믹스인. `server.Server` 가 상속한다(§10 LLM 친화 리팩토링). 동작 불변 —
self.* 상태와 Server 의 다른 메서드(_remove_pane_from_tree 등)를 참조."""
from __future__ import annotations

import asyncio
import base64
import contextlib
import functools
import gc
import hmac
import importlib
import ntpath
import os
import secrets
import shlex
import time

from . import (featurecalls_life, ipc, proc, pty_backend, serverflood, serverperf,
               sshwrap)
from .claude import sessionrestore
from .issue_pane_context import ENV_DEVICE_ID, ENV_PANE_REF
from .model import Pane, Session, coalesce_alt_repaints
from .protocol import ECHO_WINDOW, FEED_SLICE, MIN_H, MIN_W
from .ptyhostclient import _RemotePtyProcess


# §1.7 중첩 능동 감지(in-band): 패널 안 프로그램이 XTVERSION(ESC[>0q)으로 "호스트
# 단말이 누구냐"를 질의하면 실제 터미널처럼 단말명으로 응답한다. env 마커(LC_PYTMUX)가
# 전파되지 않는 경로(ssh 래퍼 우회·sshd AcceptEnv 부재)에서도 원격 pytmux 가 자신이
# pytmux 패널 안임을 알아채 중첩 TUI(→ crash-relaunch/재접속 루프)를 띄우지 않게 한다.
# 부수효과로 패널 안 일반 프로그램(neovim 등)의 XTVERSION 질의에도 올바로 응답.
NEST_QUERY = b"\x1b[>0q"            # XTVERSION 질의
NEST_REPLY = b"\x1bP>|pytmux\x1b\\"  # DCS > | <name> ST

# 동기화 출력(DEC 2026) 지원 광고. 배칭 자체(update_sync_output·_flush_loop 지연)는
# 이미 있으나, 그 배칭은 자식이 ?2026h/?2026l 를 **보낼 때만** 작동한다. Textual 앱
# (예: tx)은 터미널이 지원을 광고해야만 프레임을 감싸므로, 자식의 DECRQM 질의
# (?2026$p)에 "인식함(2=reset)"으로 답해 감싸기를 켠다. Ps=2 는 Textual 이
# setting_parameter>0 을 지원으로 해석하는 값(_re_terminal_mode_response). Claude Code
# 처럼 무조건 감싸는 앱은 이 광고와 무관하게 이미 배칭 혜택을 받는다. perf-pytmux.md L1.
SYNC_QUERY = b"\x1b[?2026$p"
SYNC_REPLY = b"\x1b[?2026;2$y"


# 패널에서 «떼어낸» PTY 자식을 거두는 두 걸음의 예산(§ServerPtyMixin._retire_pty).
# 실측(pytmux-415 · 2026-09-03 · macOS)으로 정한 값이다 — SIGHUP 을 받은 Claude Code
# 가 자기 기록을 지우는 데 0.07초, 프로세스가 실제로 사라지는 데 0.54초였다.
_RETIRE_GRACE = 2.0                 # 초 — 이 안에 안 죽으면 그때 SIGKILL
_RETIRE_POLL = 0.05                 # 초 — 죽었나 되묻는 간격


def merge_path(cur: str, extra: str, sep: str = ";") -> str:
    """`cur` 뒤에 `extra` 의 항목 중 `cur` 에 없는 것(대소문자 무시)만 순서대로 붙인다.

    pytmux-964: 서버는 «띄운 쪽의 환경» 을 상속하므로 사용자 PATH 가 빠진 환경에서 한 번
    뜨면 모든 패널이 그 PATH 로 산다(`claude` 를 못 찾음). 있는 항목의 순서는 안 건드린다."""
    have = [p for p in cur.split(sep) if p]
    seen = {p.rstrip("\\/").lower() for p in have}
    for p in extra.split(sep):
        k = p.rstrip("\\/").lower()
        if p and k not in seen:
            seen.add(k)
            have.append(p)
    return sep.join(have)


def registry_path() -> str:
    """Windows 레지스트리의 현재 머신+사용자 PATH(확장함). 못 읽으면 빈 문자열."""
    if os.name != "nt":
        return ""
    try:
        import winreg
        parts = []
        for root, sub in ((winreg.HKEY_LOCAL_MACHINE,
                           r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
                          (winreg.HKEY_CURRENT_USER, "Environment")):
            try:
                with winreg.OpenKey(root, sub) as k:
                    parts.append(os.path.expandvars(winreg.QueryValueEx(k, "Path")[0]))
            except OSError:
                pass
        return ";".join(parts)
    except Exception:
        return ""


def _new_pane_key() -> str:
    """패널 키(pytmux-527 §D2 — tmux 의 `TMUX_PANE` 자리). spawn 마다 무작위 16hex.

    pane id 가 아닌 이유: `_panel_env` 는 Pane 이 생기기 **전에** 불린다. 그래서 키를
    먼저 짓고 env(플러그인이 실을 때)와 Pane(`pane.pane_key`)에 같은 값을 준다. 재시작
    직렬화(`Pane._RESUME_FIELDS`)로 넘어가 살아남은 셸의 env 와 계속 맞는다."""
    return secrets.token_hex(8)


def _has_query(data: bytes, carry: bytes, query: bytes) -> bool:
    """*data*(또는 직전 청크 꼬리 *carry* 와 걸친 경계)에 *query* 가 있는가."""
    return query in data or query in (carry + data[: len(query) - 1])

# 원격 중첩 자동 승격(NESTED_ATTACH_SCENARIO §4)의 가변 길이 NEST DCS 스캔. 와이어
# 상수/정규식은 sshwrap(leaf — 래퍼/launcher/model 과 공유): 공통 머리로 빠른 부재
# 판정, 페이로드는 b64 클래스만 허용(임의 출력 오인 충돌 차단 + 선형 매칭 보장).
_NEST_PRE = sshwrap.NEST_PRE
_NEST_DCS_RE = sshwrap.NEST_DCS_RE
# 미완(ST 미도착) NEST DCS 후보 보관 상한 — 우리 페이로드(argv b64)는 수 KB 면 충분,
# 이를 넘는 후보는 위조/우연이므로 버린다(무한 누적 방지).
NEST_CARRY_MAX = 8 * 1024

# 버스트 감지(_on_pane_data) 임계. Windows owned-ConPTY 는 read 를 FEED_SLICE 로 캡해
# 모든 청크가 인라인 한계 이하 → 대량 출력도 버스트 드레인을 못 타고 인라인으로 연속
# 처리돼 이벤트 루프가 포화·입력이 굶었다(Claude Code 등 끊임없는 alt-screen 리페인트).
# 짧은 간격(BURST_GAP)으로 BURST_RUN 회 연달아 오면 버스트로 보고 드레인 경로로 돌린다.
# 분명한 유휴(BURST_IDLE)가 오면 해제 — 그 사이(드레인 직후 resume 등)는 상태를 유지해
# 드레인↔인라인 flap 을 막는다. 단발 대화형 에코는 간격이 커 인라인 즉시 처리로 남는다.
BURST_GAP = 0.02     # 이 간격(초) 이하로 연속 도착하면 버스트 누적
BURST_IDLE = 0.10    # 이 간격 이상 비면 버스트 상태 해제
BURST_RUN = 3        # 연속 누적이 이 횟수 이상이면 버스트로 판정


class ServerPtyMixin:
    #: 단계별 계측(pytmux-898) — 실제 서버는 `Server.__init__` 가 제 것을 쥔다. 이 기본값은
    #: `__init__` 를 안 거친 인형 서버가 계측 줄에서 넘어지지 않게 하는 것뿐이다.
    _perf = serverperf.FALLBACK
    #: 마지막으로 어느 클라든 `input` 을 보낸 시각(monotonic · pytmux-900). 드레인이 조각 예산을
    #: 고를 때 본다(`serverflood.slice_budget`). `_handle_input` 이 찍는다.
    _last_input_at = float("-inf")

    # ---- PTY/패널 생성 ----
    def _fork_shell(self, cols: int, rows: int, cwd: str | None = None,
                    cmd: str | None = None, keep_shell: bool = False,
                    pane_key: str | None = None):
        """셸을 PTY 백엔드(pty_backend)에 띄우고 PtyProcess 핸들을 반환.

        OS 별 PTY/프로세스 분기는 전부 pty_backend 가 담당한다(Unix=pty.fork,
        Windows=ConPTY). CLOEXEC·winsize·논블로킹 설정도 백엔드 spawn 안에서 처리.

        cmd 가 주어지면 인터랙티브 셸 대신 `셸 -c <cmd>` 로 그 명령만 실행한다
        (display-popup 라이브 PTY 용). 명령이 끝나면 셸이 종료→PTY EOF→팝업 자동 닫힘.
        """
        cols = max(MIN_W, cols)
        rows = max(MIN_H, rows)
        argv, env = self._shell_argv_env(cmd, keep_shell=keep_shell,
                                         pane_key=pane_key)
        return pty_backend.spawn(argv, cols=cols, rows=rows, cwd=cwd, env=env)

    def _shell_argv_env(self, cmd: str | None = None, keep_shell: bool = False,
                        pane_key: str | None = None):
        """셸 실행 argv + 환경을 만든다(인프로세스 spawn 과 host 모드 spawn 공용).

        cmd 가 주어지면 인터랙티브 셸 대신 `셸 -c <cmd>`(display-popup 라이브 PTY).
        OS 별 셸/플래그 분기는 여기 한 곳. host 모드(옵션 C)는 이 argv/env 를 host 로
        넘겨 host 가 같은 셸을 띄운다. `pane_key` 는 그 패널의 키(`_new_pane_key`) —
        플러그인 `pane_env` 훅이 env 에 실을지 정한다."""
        env = self._panel_env(pane_key)
        if pty_backend.IS_WINDOWS:
            shell = env.get("PYTMUX_SHELL") or env.get("COMSPEC") or "cmd.exe"
            # ★ `keep_shell` 은 **플래그로** 낸다(`/k`), 문자열 이어붙이기가 아니다.
            #   종전에는 `_cmd_then_shell` 이 `<명령> & "<셸>"` 한 줄을 만들어 `/c` 에
            #   실었는데, 그 인자가 CreateProcess 로 가며 `subprocess.list2cmdline` 을
            #   지나면 안쪽 따옴표가 `\"` 로 이스케이프된다 — 그건 C 런타임 규약이라
            #   **cmd.exe 는 못 읽는다**. 실측(2026-08-25)으로 탭이 열리자마자
            #   `'"C:\WINDOWS\system32\cmd.exe"' is not recognized` 를 찍고 셸이 안
            #   남았다(= `esc c` 로 연 Claude Code 탭이 Windows 에서 즉시 죽는다.
            #   test_server.test_new_window_runs_a_command_and_leaves_a_shell 가 그 자리).
            #   `/k` 는 「명령을 돌리고 그 셸에 머문다」라 pytmux-137 의 요구와 정확히
            #   같고, 셸 경로에 공백이 있어도 인자가 하나라 따옴표가 아예 안 생긴다.
            if (cmd == "claude" and ntpath.basename(shell).lower() == "cmd.exe"
                    and env.get(ENV_PANE_REF)):
                issuehook = importlib.import_module(".claude.issuehook", __package__)
                cmd = issuehook.windows_issue_command(issuehook.cc_dir(self), env)
            flag = "/k" if keep_shell else "/c"
            if cmd and ntpath.basename(shell).lower() == "cmd.exe":
                # ★ pytmux-1077: 명령 안쪽 따옴표가 `list2cmdline` 에서 `\"` 가 돼 cmd.exe 가 못 읽었다
                #   (`"C:\…\python.exe" -c …` 로 시작하는 명령이 «not recognized»). 그래서 줄은
                #   `"<셸>" /s /k "<명령>"`(`/c` 도 같다)로 날것이다 — `/s` 가 바깥 따옴표 한 쌍만 떼고
                #   나머지를 친 그대로 돌린다. 이 꼴을 날것으로 잇는 자리는 `proc.win_cmdline`
                #   (conpty·pty_backend 가 부른다), Rust 짝은 `pty::shell::pane_argv` + `cmdline::join`.
                #   ⚠ cmd.exe 가 아닌 셸(pwsh 등)·대화형 셸·POSIX 는 종전 그대로다.
                argv = [shell, "/s", flag, f'"{cmd}"']
            else:
                argv = [shell, flag, cmd] if cmd else [shell]
            if not cmd:
                # 셸 통합 자동 주입(pytmux-791) — PowerShell·Git Bash 대화형 셸만(cmd.exe 는 그대로).
                argv = featurecalls_life.shell_launch(self, argv, env)
        else:
            shell = env.get("SHELL", "/bin/sh")
            argv = [shell, "-c", cmd] if cmd else [shell]
            if not cmd:
                # 셸 통합(OSC 133/7) 자동 주입(pytmux-791) — 대화형 셸만(blocks · 직접 호출 S09).
                argv = featurecalls_life.shell_launch(self, argv, env)
        return argv, env

    def _cmd_then_shell(self, cmd: str) -> str:
        """명령을 실행하고 **그 자리에 셸을 남기는** 한 줄로 감싼다(pytmux-137).

        왜 감싸나: `셸 -c <cmd>` 만 쓰면 명령이 끝나는 순간 셸도 끝나고 PTY EOF 로
        탭이 닫힌다. 팝업(`display-popup`)에서는 그것이 맞지만 **탭**에서는 아니다 —
        ⛔ 특히 실행 파일을 못 찾을 때, 셸이 `command not found` 를 찍자마자 탭이
        사라져 사용자에게는 "키가 안 먹었다"로 보인다. 남는 셸이 그 줄을 화면에
        붙들어 두고, 그대로 평소의 셸 탭이 된다(= 새 탭을 연 것과 같은 자리).

        ⚠ **여기는 POSIX 만 다룬다.** Windows 는 문자열을 안 만들고 `cmd.exe /k` 로
        간다(`_shell_argv_env(keep_shell=True)`) — 종전의 `<명령> & "<셸>"` 한 줄은
        `list2cmdline` 이 안쪽 따옴표를 `\"` 로 바꿔 cmd.exe 가 못 읽었다(그 자리의
        실측은 `_shell_argv_env` 주석). 그래서 Windows 에서는 이 함수를 **부르지
        않는다**; 실수로 불리면 명령을 그대로 돌려주어 최소한 명령은 돈다.
        """
        env = self._panel_env()
        if pty_backend.IS_WINDOWS:
            return cmd
        shell = env.get("SHELL", "/bin/sh")
        return f"{cmd}; exec {shlex.quote(shell)}"

    def _next_pane_id(self) -> int:
        """host 모드 패널 id 할당(서버 전역 단조 증가). 재연결 후엔 list_panes 의
        최대 id 위로 올려 충돌을 피한다(P5 reattach 에서 _pane_seq 보정)."""
        self._pane_seq += 1
        return self._pane_seq

    def _spawn_pane_host(self, cols: int, rows: int, cwd, cmd,
                         keep_shell: bool = False) -> Pane:
        """host 모드: 셸을 host 프로세스에 띄우고 _RemotePtyProcess 로 감싼 Pane 반환.
        패널은 host_pane_id 로 식별한다(child_pid/master_fd 는 -1). 출력 누락이 없도록
        reader 등록(start_reader)을 host spawn **이전**에 한다."""
        cols, rows = max(MIN_W, cols), max(MIN_H, rows)
        key = _new_pane_key()
        argv, env = self._shell_argv_env(cmd, keep_shell=keep_shell, pane_key=key)
        pane_id = self._next_pane_id()
        proc = self._pty_host.make_pane(pane_id, cols, rows)
        pane = Pane(-1, -1, cols, rows,
                    vt_parser=getattr(self, "vt_parser", "native"),
                    history_limit=getattr(self, "history_limit", None))
        pane.pane_key = key
        # 셸 통합(OSC 133/7) 관찰자(blocks → claude · 직접 호출 pytmux-808 S09).
        pane.osc_handler = featurecalls_life.pane_osc
        pane.host_pane_id = pane_id
        pane.pty = proc
        self._attach_reader(pane)                  # client.register(pane_id, …) 선행
        self._pty_host.spawn(pane_id, argv, cols, rows, cwd=cwd, env=env)
        return pane

    def _adopt_host_panes(self, panes) -> None:
        """host 재연결 직후, host 가 보고한 패널 목록(list_reply)을 서버 상태에 반영한다.

        ① 생존 집합(`_host_resume_alive`) — restore_resume_state 가 재바인딩에 쓴다.
        ② **pane id 할당기를 host 의 최대 id 위로 올린다**. 종전엔 이 보정이
           restore_resume_state 안에만 있어서, **크래시로 resume 파일이 없는 채**
           살아남은 host 에 새 서버가 붙으면 `_pane_seq=0` 에서 1을 다시 발급 → host 의
           멱등 `_spawn` 이 그 id 를 조용히 무시 → 새 패널이 **죽은 세션의 옛 셸에
           연결**됐다(PTYHOST_ORPHAN_2026-07-24 §5-2 실측).
        ③ prune 게이트 — 직전 소유자가 확실히 죽었을 때만 미상 패널 회수를 허용."""
        self._host_resume_alive = {p["pane"] for p in panes if p.get("alive")}
        for p in panes:
            with contextlib.suppress(TypeError, ValueError):
                self._pane_seq = max(self._pane_seq, int(p.get("pane", 0)))
        self._host_prune_ok = (
            self._pty_host is not None
            and getattr(self._pty_host, "prev_owner_alive", None) is False)

    def _prune_unknown_host_panes(self) -> None:
        """host 에만 남고 이 서버가 참조하지 않는 패널을 닫는다(고아 셸 회수, R5).

        크래시로 죽은 서버의 셸이 host 안에 그대로 남아 있는 상황이 대상이다. **직전
        소유자가 확실히 죽었을 때만**(`_host_prune_ok`) 실행한다 — 살아있는 다른 서버가
        같은 host 를 쓰는 경쟁 상황(reconnect storm)에서 남의 셸을 죽이면 안 된다."""
        if self._pty_host is None or not getattr(self, "_host_prune_ok", False):
            return
        known = {p.host_pane_id for p in self._all_panes()
                 if p.host_pane_id is not None}
        stale = [pid for pid in getattr(self, "_host_resume_alive", set())
                 if pid not in known]
        for pid in stale:
            with contextlib.suppress(Exception):
                self._pty_host.close_pane(pid)
        if stale:
            self._log_error(f"ptyhost_pruned_orphan_panes={len(stale)}")

    def _panel_env(self, pane_key: str | None = None) -> dict:
        """패널 셸에 줄 환경을 만든다(os.environ 기반 + pytmux 표식·색·중첩 거부 래퍼).
        spawn 에서 분리해 테스트가 PTY 없이 검증한다(특히 COLORTERM 일관성).

        The core publishes the issue pane reference for a keyed spawn."""
        env = dict(os.environ)
        env["TERM"] = "xterm-256color"
        # COLORTERM=truecolor 를 명시 설정한다(요청 2026-06-16): pytmux 렌더 파이프라인은
        # 끝까지 24비트(256색도 RGB 로 변환해 emit)이므로 셸 프로그램이 항상 truecolor 를
        # 내게 해 색을 일관·풍부하게 한다. **특히 원격(ssh stdio-proxy)** 셸은 COLORTERM 이
        # 상속되지 않아(ssh SendEnv 기본=LANG/LC_*, COLORTERM 미포함) 로컬은 truecolor·원격은
        # 256색 폴백 → pyte 256→RGB 테이블로 변환돼 같은 프로그램 색이 미묘하게 달랐다.
        env["COLORTERM"] = "truecolor"
        env["PYTMUX"] = self.resolved_endpoint
        env.pop("LINES", None)
        env.pop("COLUMNS", None)
        # pytmux-964: 서버가 사용자 PATH 없는 환경에서 떴어도 새 패널은 레지스트리의 현재
        # PATH 를 보탠다(기존 항목·순서는 그대로, 빠진 것만 뒤에 붙인다).
        reg = registry_path()
        if reg:
            env["PATH"] = merge_path(env.get("PATH", ""), reg)
        # 원격(ssh) 중첩 거부: 표식(LC_PYTMUX) + ssh 래퍼를 패널 셸에 주입해 ssh 로
        # 들어간 원격에서도 pytmux 중첩이 막히게 한다(docs/internal/HANDOFF.md §10). 로컬
        # 중첩은 위 $PYTMUX 가 담당한다.
        sshwrap.panel_env(env, ipc.default_state_dir())
        # 기능 PATH/env 기여(pytmux-527 §D1) — sshwrap 과 같은 자리(claude · 직접 호출 S09 ·
        # 실패는 삼키고 로그 `pane_env`).
        featurecalls_life.pane_env(self, env, pane_key)
        # The issue reference is core-owned and independent of statusline hooks.
        env.pop(ENV_DEVICE_ID, None)
        env.pop(ENV_PANE_REF, None)
        device_id = getattr(self, "issue_device_id", None)
        if pane_key is not None and device_id is not None:
            env[ENV_DEVICE_ID] = device_id
            env[ENV_PANE_REF] = pane_key
            home = ipc.pytmux_home()
            if home is not None:
                env["PYTMUX_HOME"] = home
        return env

    def _attach_reader(self, pane: Pane) -> None:
        """패널 PTY 의 읽기를 시작한다(on_data/on_eof 는 이벤트 루프 스레드에서 호출)."""
        self._stop_pane_feed(pane)   # 재attach 시 이전 드레인 잔여 상태 초기화
        # kitty 그래픽 질의 정직(pytmux-793 S2): «그릴 클라가 있나»를 서버가 답한다. 출력을
        # 읽는 패널은 전부 여기를 지나므로(spawn·host·재시작 복원·respawn) 한 자리에 꽂는다.
        pane.gfx_display_ok = self._gfx_display_ok
        # 자동 재생 시계(pytmux-793 후속 6회차) — 같은 이유로 여기 한 자리. 재시작 복원으로 이미
        # 애니메이션을 쥔 패널은 곧바로 올린다(복원 뒤엔 APC 가 안 와 깨울 자리가 없다).
        pane.gfx_anim_wake = self._gfx_anim_wake
        if pane.gfx is not None and pane.gfx.has_anim:
            self._gfx_anim_wake(pane)
        pty = pane.pty
        options = {}
        if isinstance(pty, _RemotePtyProcess):
            options["on_resize_ack"] = (
                lambda switch: self._on_pane_resize_ack(pane, pty, switch))
        pty.start_reader(
            self.loop,
            lambda d: self._on_pane_data(pane, d),
            lambda: self._pane_eof(pane), **options)

    def _on_pane_resize_ack(self, pane, pty, switch):
        wait = getattr(pane, "_switch_wait", None)
        if (pane.pty is pty and self._pty_host is pty.client
                and wait is not None and wait[0] == switch
                and pane._switch_arm is None):
            pane._switch_arm = (*wait, pane._rx_bytes)

    def spawn_pane(self, cols: int, rows: int, cwd: str | None = None,
                   cmd: str | None = None, keep_shell: bool = False) -> Pane:
        if self._pty_host is not None:        # host 모드(옵션 C, Windows 세션유지)
            return self._spawn_pane_host(cols, rows, cwd, cmd, keep_shell)
        key = _new_pane_key()
        cols, rows = max(MIN_W, cols), max(MIN_H, rows)
        if pty_backend.IS_WINDOWS:
            pane = Pane(-1, -1, cols, rows,
                        vt_parser=getattr(self, "vt_parser", "native"),
                        history_limit=getattr(self, "history_limit", None))
            pane.osc_handler = featurecalls_life.pane_osc
            self._start_local_spawn(pane, key, cwd, cmd, keep_shell)
            return pane
        proc = self._fork_shell(cols, rows, cwd, cmd, keep_shell, pane_key=key)
        fd = proc.fileno() if hasattr(proc, "fileno") else -1
        pane = Pane(proc.pid, fd, cols, rows,
                    vt_parser=getattr(self, "vt_parser", "native"),
                    history_limit=getattr(self, "history_limit", None))
        pane.pane_key = key
        # 셸 통합(OSC 133/7) 관찰자(blocks → claude · 직접 호출 pytmux-808 S09).
        pane.osc_handler = featurecalls_life.pane_osc
        pane.pty = proc
        self._attach_reader(pane)
        return pane

    def _start_local_spawn(self, pane: Pane, key: str, cwd, cmd=None,
                           keep_shell: bool = False) -> None:
        argv, env = self._shell_argv_env(cmd, keep_shell=keep_shell, pane_key=key)
        if getattr(self, "_local_spawn_lock", None) is None:
            self._local_spawn_lock = asyncio.Lock()
            self._local_spawns = set()
        pending = pty_backend.PendingPty(lambda: self._log_error(
            "spawn_pane", f"pane {pane.id}: pending PTY queue overflow", exc=False))
        pane.pane_key = key
        pane.pty = pending
        self._attach_reader(pane)
        self._local_spawns.add(pending)
        spawn = functools.partial(pending.spawn, argv, cols=max(MIN_W, pane.cols),
                                  rows=max(MIN_H, pane.rows), cwd=cwd, env=env)
        self._spawn(self._complete_local_spawn(pane, pending, spawn), "local_pty_spawn")

    async def _complete_local_spawn(self, pane: Pane, pending, spawn) -> None:
        pty = None
        try:
            async with self._local_spawn_lock:
                if pending.closed or not self.running or pane.pty is not pending:
                    return
                await self.loop.run_in_executor(None, spawn)
            if pending.closed or not self.running or pane.pty is not pending:
                return
            pty = pending.take_result()
            pane.pty = pty
            pane.child_pid = pty.pid
            pane.master_fd = pty.fileno() if hasattr(pty, "fileno") else -1
            pending.activate(pty)
        except Exception:
            if (not pending.closed and self.running
                    and (pane.pty is pending or pane.pty is pty)):
                self._log_error("spawn_pane", f"pane {pane.id}")
                self._pane_eof(pane, spawn_failed=True, terminate=pty is not None)
        finally:
            pending.close()
            self._local_spawns.discard(pending)

    def shutdown(self):
        # 팝업과 트리에 아직 들어가지 않은 패널도 루프가 멎기 전에 생성 취소.
        for pending in getattr(self, "_local_spawns", ()):
            pending.close()
        if getattr(self, "_shutdown_after_close", None) is not None:
            return
        if pty_backend.IS_WINDOWS:
            self.running = False
            for sess in self.sessions.values():
                panes = [pane for tab in sess.tabs for pane in tab.window.panes()]
                popup = getattr(sess, "popup", None)
                if popup and popup.get("pane") is not None:
                    panes.append(popup["pane"])
                for pane in panes:
                    if self._close_local_pty(pane.pty, terminate=True):
                        pane.pty = None
            if getattr(self, "_pty_closes", None):
                self._shutdown_after_close = self._spawn(self._settle_closes(), "settle_pty_closes")
                return
        super().shutdown()

    async def _settle_closes(self):
        try:
            await pty_backend.settle_pty_closes(self.loop, self._pty_closes)
        finally:
            super().shutdown()

    def _close_local_pty(self, pty, *, terminate=False, tree=False):
        """Queue native Windows teardown. Proxies and Unix PTYs use their loop paths.

        tree=True(close-tab · pytmux-722): 셸만이 아니라 패널 Job 의 앱·손자까지 끝낸다 —
        블로킹 확인 대기라 닫기 작업 스레드에서 한다."""
        if (not pty_backend.IS_WINDOWS or pty is None
                or isinstance(pty, (pty_backend.PendingPty, _RemotePtyProcess))):
            return False
        if not hasattr(self, "_pty_closes"):
            self._pty_closes = set()
        done = pty_backend.begin_pty_close(pty, terminate=terminate, tree=tree)
        pty_backend.track_pty_close(self.loop, self._pty_closes, done)
        return True

    def _retire_pty(self, pty_proc) -> None:
        """패널에서 떼어낸 PTY 자식을 «종료 훅이 돌 틈을 주고» 거둔다.

        ⛔ **SIGKILL 로 시작하지 않는다.** 그것은 자식의 종료 훅을 통째로 건너뛴다.
        실측(pytmux-415 · 2026-09-03 · macOS · 격리 CLAUDE_CONFIG_DIR · 대조군 4종):
        Claude Code 는 fullscreen 으로 뜰 때 ~/.claude.json 의
        fullscreenBootPending[pid] 에 자기를 적고 **종료 훅에서** 그것을 지운다.

        | 어떻게 죽였나 | 그 기록이 고아로 남나 |
        | --- | --- |
        | SIGHUP · SIGTERM · 정상 종료 | **아니오**(0.07초에 스스로 지운다) |
        | **SIGKILL** | **예** |

        고아 기록이 **둘**이면 claude 가 그 머신의 fullscreen 을 통째로 끈다(임계
        yh=2 · 이진에서 읽음). 곧 SIGKILL 한 번이 사용자 패널의 렌더러를 절반
        망가뜨리는 표를 던진다 — 그래서 이 자리는 «부탁»부터 한다.

        ⛔ **그렇다고 여기서 기다리지 않는다.** 이 자리는 단일 스레드 asyncio 루프
        안이라 동기 대기를 걸면 그 시간 동안 **모든 클라가 멎는다**(pytmux-435 가
        같은 함정을 「부탁 · 확인 사살」 두 걸음으로 갈랐다). 부탁은 지금 하고,
        확인 사살은 백그라운드 태스크가 유예 뒤에 한다.

        ⚠ Windows 에서는 terminate 도 kill 도 TerminateProcess 라 이 걸음이 훅을
        살리지 못한다 — POSIX 전용 이득이다(그래도 해롭지 않다).
        """
        if isinstance(pty_proc, pty_backend.PendingPty):
            pty_proc.close()
            return
        if self._close_local_pty(pty_proc, terminate=True):
            return
        with contextlib.suppress(Exception):
            pty_proc.stop_reader()
        with contextlib.suppress(Exception):
            pty_proc.terminate()            # SIGHUP — 훅이 돌 틈
        with contextlib.suppress(Exception):
            pty_proc.close()
        # ⛔ 맨 create_task 금지(pytmux-410) — 안 들면 GC 가 거둬 SIGKILL 폴백이 영영 안
        #    나가고 고아 셸이 남는다(검수 2026-09-05 S-4 · 게이트 밖이던 자리).
        self._spawn(self._finish_retire(pty_proc), "retire_pty")

    async def _finish_retire(self, pty_proc) -> None:
        """`_retire_pty` 의 뒷걸음 — 유예 안에 안 죽으면 그때 SIGKILL 하고 거둔다."""
        end = self.loop.time() + _RETIRE_GRACE
        while self.loop.time() < end:
            await asyncio.sleep(_RETIRE_POLL)
            with contextlib.suppress(Exception):
                if pty_proc.reap(block=False) is not None:
                    return                  # 질서 있게 물러났다
        with contextlib.suppress(Exception):
            pty_proc.kill()
        with contextlib.suppress(Exception):
            pty_proc.reap(block=False)

    def respawn_pane(self, sess: Session):
        """활성 패널의 셸을 종료하고 같은 슬롯에서 새 셸을 띄운다."""
        win = sess.active_window
        if not win or not win.active_pane:
            return
        pane = win.active_pane
        if self._is_content_pane(pane):
            return                  # 콘텐츠 패널엔 되살릴 셸이 없다(pytmux-742)
        sessionrestore.forget(self, (pane,))
        self.issue_registrations.pane_closed(pane.pane_key)
        cwd = self._pane_cwd(pane)
        self._stop_pane_feed(pane)          # 진행 중 드레인 취소(새 셸로 교체 전)
        if pane.pty is not None:
            self._retire_pty(pane.pty)      # SIGHUP → (백그라운드) 확인 사살
        key = _new_pane_key()               # 새 셸 = 새 키(지난 셸의 관측과 안 섞인다)
        if self._pty_host is not None:      # host 모드: 새 원격 PTY 로 교체
            argv, env = self._shell_argv_env(None, pane_key=key)
            pane_id = self._next_pane_id()
            proc = self._pty_host.make_pane(pane_id, pane.cols, pane.rows)
            pane.reinit(-1, -1, pane.cols, pane.rows)
            pane.pane_key = key
            pane.host_pane_id = pane_id
            pane.pty = proc
            self._attach_reader(pane)
            self._pty_host.spawn(pane_id, argv, pane.cols, pane.rows,
                                 cwd=cwd, env=env)
            return
        if pty_backend.IS_WINDOWS:
            pane.reinit(-1, -1, pane.cols, pane.rows)
            self._start_local_spawn(pane, key, cwd)
            return
        proc = self._fork_shell(pane.cols, pane.rows, cwd, pane_key=key)
        fd = proc.fileno() if hasattr(proc, "fileno") else -1
        pane.reinit(proc.pid, fd, pane.cols, pane.rows)
        pane.pane_key = key
        pane.pty = proc
        self._attach_reader(pane)

    def _on_pane_data(self, pane: Pane, data: bytes):
        pane._rx_bytes += len(data)
        self._perf.read(len(data))      # PTY 읽기 횟수·바이트(pytmux-898)
        # PTY 읽기/EOF/EIO 처리는 pty_backend 가 담당하고, 여기엔 수신 바이트 처리만
        # 남는다(backend 가 on_data 를 이벤트 루프 스레드에서 부른다).
        #
        # §1.7 XTVERSION 질의 스캔(전 청크가 이 진입점을 지나므로 여기 한 곳에서):
        # 전체 복사 없이 data 본문 + (carry+머리 4바이트)만 검사한다. 질의를 보면
        # 단말명 응답을 그 패널 stdin 으로 써 준다(실제 터미널과 동일 의미론 —
        # cat 된 파일 속 질의에도 응답하는 것까지 같다).
        if NEST_QUERY in data or NEST_QUERY in (
                pane._nestq_carry + data[:len(NEST_QUERY) - 1]):
            if pane.pty is not None:
                try:
                    pane.pty.write(NEST_REPLY)
                except OSError:
                    pass
        tail = len(NEST_QUERY) - 1
        pane._nestq_carry = (data[-tail:] if len(data) >= tail
                             else (pane._nestq_carry + data)[-tail:])
        # 동기화 출력(DEC 2026) 지원 질의(?2026$p)에도 같은 진입점에서 응답한다 —
        # 자식(tx)이 지원을 알아야 프레임을 ?2026h/l 로 감싸고, 그때 기존 배칭
        # (update_sync_output·_flush_loop)이 반쪽 프레임 송신을 막는다(L1).
        if _has_query(data, pane._syncq_carry, SYNC_QUERY) and pane.pty is not None:
            try:
                pane.pty.write(SYNC_REPLY)
            except OSError:
                pass
        stail = len(SYNC_QUERY) - 1
        pane._syncq_carry = (data[-stail:] if len(data) >= stail
                             else (pane._syncq_carry + data)[-stail:])
        # NESTED_ATTACH §4: 같은 진입점에서 NEST DCS(ssh 목적지 기록·승격 요청)도
        # 스캔한다 — 평시 비용은 공통 머리 부재 확인(in) 1회.
        self._nest_dcs_scan(pane, data)
        #
        # 대량 출력 비차단 처리: pyte feed 는 순수 파이썬이라 64KB 한 읽기를 통째로
        # 먹이면 ~50ms 동안 이벤트 루프가 막혀 입력·flush 가 지연된다. 그래서 버스트는
        # reader 를 잠깐 떼고(커널 PTY 백프레셔 유지 → 데이터 손실/메모리 폭증 없음)
        # FEED_SLICE 단위로 쪼개 먹이며 슬라이스마다 루프에 양보한다(_feed_drain).
        # 소량(대화형 에코 등)은 인라인 즉시 처리해 기존 경로와 동일하게 둔다.
        # 버스트 감지: 짧은 간격으로 연달아 오는 청크의 연속 횟수를 센다. owned-ConPTY
        # 처럼 read 가 FEED_SLICE 로 캡돼 청크가 항상 인라인 한계 이하인 백엔드에서도,
        # 고빈도 버스트를 드레인 경로(pause 백프레셔·repaint coalesce·슬라이스 양보)로
        # 돌려 이벤트 루프 포화·입력 굶주림을 막기 위함이다(§10 / Windows Claude 패널).
        now = time.monotonic()
        gap = now - pane._burst_ts
        pane._burst_ts = now
        if gap <= BURST_GAP:
            pane._burst_run = min(pane._burst_run + 1, BURST_RUN)
        elif gap >= BURST_IDLE:
            pane._burst_run = 0      # 분명한 유휴 → 해제(단발 에코는 여기서 리셋)
        # 그 사이 간격(BURST_GAP~BURST_IDLE)은 상태 유지 → 드레인 직후 resume 의 flap 방지.
        bursting = pane._burst_run >= BURST_RUN
        if pane._feed_task is not None:
            # 이미 드레인 중 → 큐에 이어 붙이면 실행 중 태스크가 소비한다(POSIX 는
            # reader 가 멈춰 여기 거의 안 옴; pause 가 no-op 인 백엔드의 버스트 대비).
            pane._feedbuf += data
            self._coalesce_feed(pane)
            return
        if len(data) <= FEED_SLICE and not bursting:
            self._ingest_slice(pane, data)
            return
        pane._feedbuf += data
        self._coalesce_feed(pane)
        if pane.pty is not None:
            pane.pty.pause_reader()
        pane._feed_task = self.loop.create_task(self._feed_drain(pane))

    # ---- 원격 중첩 자동 승격 NEST DCS 스캔(NESTED_ATTACH_SCENARIO §4) ----
    def _nest_dcs_scan(self, pane: Pane, data: bytes) -> None:
        """패널 출력에서 NEST_DEST(래퍼의 ssh 목적지 기록)·NEST_ATTACH_REQ(원격
        pytmux 의 승격 요청) DCS 를 찾는다. read 경계 분할은 `pane._nestd_carry` 로
        보전하되, 큰 carry 는 '미완 DCS 후보가 실제로 있을 때만' 유지한다 — 평시엔
        공통 머리(`_NEST_PRE`) 부재 확인과 꼬리 ESC 검사(≤머리 길이)만 돈다."""
        buf = pane._nestd_carry + data if pane._nestd_carry else data
        if _NEST_PRE not in buf:
            self._nest_tail_carry(pane, buf)
            return
        pos = 0
        for m in _NEST_DCS_RE.finditer(buf):
            self._nest_dcs_handle(pane, m.group(1), m.group(2))
            pos = m.end()
        rest = buf[pos:]
        idx = rest.rfind(_NEST_PRE)
        if (idx != -1 and sshwrap.DCS_ST not in rest[idx:]
                and len(rest) - idx <= NEST_CARRY_MAX):
            pane._nestd_carry = rest[idx:]   # ST 미도착 후보 — 다음 청크와 이어 스캔
        else:
            # 완결됐는데 미매치(비 b64 위조)거나 과대 후보 → 버리고 꼬리만 보전.
            self._nest_tail_carry(pane, rest)

    @staticmethod
    def _nest_tail_carry(pane: Pane, rest: bytes) -> None:
        """경계 분할 대비: 꼬리가 `_NEST_PRE` 의 접두(부분 머리)로 끝날 때만 보관."""
        tail = rest[-(len(_NEST_PRE) - 1):]
        i = tail.rfind(b"\x1b")
        pane._nestd_carry = (tail[i:] if i != -1 and _NEST_PRE.startswith(tail[i:])
                             else b"")

    def _nest_dcs_handle(self, pane: Pane, kind: bytes, payload: bytes) -> None:
        """완결 NEST DCS 1건 처리. b64 해독 실패는 조용히 무시(패널 출력은 신뢰
        경계 밖 — 시나리오 §7). ssh=목적지 기록(소비자는 승격 요청), nest=승격
        요청(serverremote._nest_attach_request 가 가드/ack/attach 담당)."""
        try:
            text = base64.b64decode(payload).decode("utf-8", "replace")
        except ValueError:
            return
        if kind == b"ssh":
            # provenance 검증(NEW-1): 머리줄 토큰이 서버 것과 일치할 때만 목적지를
            # 기록한다. 일치하지 않으면(빈 토큰 = 패널 env 를 못 읽은 `cat`/스크롤백/
            # 원격 출력의 위조 DCS) 조용히 무시 — 위조된 _ssh_dest 로 임의 호스트에
            # 자동 attach 하던 경로를 차단한다(NESTED_ATTACH_SCENARIO §7).
            lines = text.split("\n")
            tok = lines[0] if lines else ""
            expected = self._sshwrap_token()
            if not expected or not hmac.compare_digest(tok, expected):
                return
            # 래퍼의 줄들을 argv(첫 칸 = 프로그램 이름)로 세운 뒤 읽는다 — 옛 래퍼는
            # 인자만 실어 그대로 주면 한 칸씩 밀렸다(pytmux-1045 · `report_argv`).
            dest, jump = sshwrap.parse_dest_jump(sshwrap.report_argv(lines[1:]))
            if dest:
                pane._ssh_dest = dest
                # §10-15 P3: `ssh -J B C` 의 `-J` 도 함께 기록해 자동승격이 우리 ssh
                # argv 로 **전파**한다(종전엔 조용히 떨어뜨려 A→C 직결로 실패했다).
                # 목적지가 바뀔 때마다 같이 갈아 준다(옛 홉이 새 목적지에 붙지 않게).
                pane._ssh_jump = jump
                pane._ssh_dest_ts = time.monotonic()
            return
        self._nest_attach_request(pane, text.strip())

    def _sshwrap_token(self) -> str:
        """이 서버의 ssh 래퍼 provenance 토큰(NEST_TOKEN_ENV). 디스크 읽기를 피하려
        한 번 읽고 캐시한다 — panel_env 가 패널 셸에 심는 값과 같다."""
        tok = getattr(self, "_sshwrap_tok", None)
        if tok is None:
            tok = self._sshwrap_tok = sshwrap.load_or_create_token(
                ipc.default_state_dir())
        return tok

    def _coalesce_feed(self, pane: Pane) -> None:
        """대기 중인 feedbuf 에서 무효화된 alt-screen 리페인트 프레임을 합쳐 pyte feed
        부하를 줄인다(§10 대응 ②). 옵션이 꺼져 있거나 안전 조건이 안 맞으면 no-op."""
        if not self.coalesce_repaints or not pane._feedbuf:
            return
        # Keep post-boundary bytes in feed order until one reaches the model.
        # Bytes already coalesced at that point belong to the pre-boundary stream.
        arm = pane._switch_arm
        if arm is not None and pane._fed_bytes + pane._coalesced_bytes <= arm[2]:
            return
        before = len(pane._feedbuf)
        pane._feedbuf = coalesce_alt_repaints(pane._feedbuf, pane.alt_active)
        pane._coalesced_bytes += before - len(pane._feedbuf)

    def _gc_drain_enter(self) -> None:
        """드레인 진입: 첫 드레인이면 순환 GC 를 끈다(중첩은 깊이만 +1)."""
        if self._gc_drain_depth == 0:
            self._gc_was_enabled = gc.isenabled()
            if self._gc_was_enabled:
                gc.disable()
        self._gc_drain_depth += 1

    def _gc_drain_exit(self) -> None:
        """드레인 종료: 마지막 드레인이면 GC 를 (원래 켜져 있었으면) 다시 켠다.

        ⛔ 여기서 `gc.collect()` 를 부르지 않는다(pytmux-566). 인자 없는 collect 는 gen2
        전체 수거라 산 객체 전부를 훑는데, busy Claude 패널은 드레인이 초당 여러 번 끝나
        서버 CPU 의 62% 가 이 한 줄이었다(py-spy 실측). 미룬 회수는 다시 켠 자동 수거가
        임계값대로 이어받는다."""
        if self._gc_drain_depth > 0:
            self._gc_drain_depth -= 1
        if self._gc_drain_depth == 0 and self._gc_was_enabled:
            gc.enable()

    async def _feed_drain(self, pane: Pane):
        """버스트 바이트를 조각으로 먹이며 조각마다 이벤트 루프에 양보.
        모두 비우면 reader 를 재개해 다음 배치를 읽는다(취소 시엔 재개 안 함).

        조각은 **바이트가 아니라 시간으로** 자른다(pytmux-899 · `serverflood.next_slice`):
        첫 조각은 FEED_SLICE 이고, 다음 조각은 직전 조각의 바이트당 시간으로 `SLICE_BUDGET`
        (4ms)에 맞춘다. 종전 8 KiB 고정 조각은 내용에 따라 한 조각의 시간이 들쭉날쭉해 루프를
        막는 상한이 없었다. 평문은 조각이 커져 양보 횟수가 준다.

        드레인이 도는 동안은 순환 GC 를 꺼 둔다(_gc_drain_enter/exit, §10) — 슬라이스
        중간 GC 일시정지로 인한 입력 끊김을 없앤다."""
        cancelled = False
        self._gc_drain_enter()
        size = FEED_SLICE
        now = serverperf._now
        next_slice = serverflood.next_slice
        slice_budget = serverflood.slice_budget
        try:
            while pane._feedbuf:
                # 현재 버퍼를 통째로 떼어내(스냅샷) 오프셋으로 슬라이스한다. 과거엔
                # `_feedbuf = _feedbuf[n:]` 로 매 슬라이스 잔여 **전체를 재복사**해
                # backlog 가 수 MB 로 쌓이면 슬라이싱만 O(n²)(4MB≈50ms)로 루프를 막았다.
                # 스냅샷을 비워 두므로 드레인 중 도착분(append)·coalesce 는 새 _feedbuf
                # 에 쌓이고 다음 바깥 루프에서 처리된다(동시성·시각 결과 불변).
                buf = pane._feedbuf
                pane._feedbuf = b""
                off, total = 0, len(buf)
                while off < total:
                    n = min(size, total - off)
                    t0 = now()
                    self._ingest_slice(pane, buf[off:off + n])
                    # 사용자가 치는 동안은 조각을 더 작게(입력 우선 · pytmux-900).
                    size = next_slice(size, n, now() - t0,
                                      slice_budget(time.monotonic(), self._last_input_at))
                    off += n
                    await asyncio.sleep(0)   # 양보: 입력/flush/render 가 끼어든다
        except asyncio.CancelledError:
            cancelled = True
            raise
        finally:
            pane._feed_task = None
            self._gc_drain_exit()
            if not cancelled and pane.pty is not None:
                try:
                    pane.pty.resume_reader()
                except OSError:
                    pass

    def _stop_pane_feed(self, pane: Pane):
        """진행 중인 드레인 태스크를 취소하고 대기 버퍼를 비운다(패널 teardown/재attach)."""
        t = pane._feed_task
        if t is not None and not t.done():
            t.cancel()
        pane._feed_task = None
        pane._feedbuf = b""
        pane._rx_bytes = pane._fed_bytes = pane._coalesced_bytes = 0
        pane._switch_wait = pane._switch_arm = None

    # ── kitty 키보드 플래그 → 클라(pytmux-785 S2) ──────────────────────────────────────
    def _kbd_changed(self, pane: Pane) -> bool:
        """패널의 유효 kitty 플래그가 클라에 마지막으로 알린 값과 다르면 layout 을 다시 보낸다.

        0 → 켜짐으로 바뀌는 슬라이스에서는 그때의 전경 프로세스 그룹을 **소유자**로 적는다 —
        앱이 pop 없이 죽으면 셸 프롬프트에서 Ctrl+C 가 `CSI 99;5 u` 로 가 버리므로(스펙이 Enter·
        Tab·Backspace 만 레거시로 남겨 두는 까닭) 마우스 트래킹과 같은 규칙으로 걷어낸다
        (`_reap_stale_kbd`).

        xterm modifyOtherKeys(pytmux-893 · layout 칸 `mok`)도 같은 길이다 — 둘 중 하나라도 바뀌면 다시
        보내고, 둘 다 꺼져 있다가 하나가 켜지는 슬라이스에서 소유자를 적는다."""
        flags = getattr(pane, "kbd_flags", 0)
        mok = getattr(pane, "mok", 0)
        sent = getattr(pane, "_kbd_sent", 0)
        mok_sent = getattr(pane, "_mok_sent", 0)
        if flags == sent and mok == mok_sent:
            return False
        if (flags or mok) and not (sent or mok_sent):
            pgid = self._pane_fg_pgid(pane)
            if pgid and not (pgid == getattr(pane, "child_pid", -1)
                             and getattr(pane, "_kbd_owner_pgid", 0) > 1):
                pane._kbd_owner_pgid = pgid
        pane._kbd_sent = flags       # 같은 값으로 거듭 방송하지 않게(_layout_msg 도 적는다)
        pane._mok_sent = mok
        sess = self._session_of_pane(pane)
        if sess:
            self._broadcast_session(sess)
        return True

    def _kbd_stale(self, pane: Pane) -> bool:
        """켠 앱이 더는 터미널을 안 읽는가 — `_mouse_tracking_stale` 과 같은 두 판정(셸 프롬프트
        복귀 · 소유 그룹 소멸). 모르면(소유자 미기록·Windows·EPERM) False."""
        owner = getattr(pane, "_kbd_owner_pgid", 0)
        if pty_backend.IS_WINDOWS or not isinstance(owner, int) or owner <= 1:
            return False
        fg = self._pane_fg_pgid(pane)
        if fg and fg == owner:
            return False
        shell = getattr(pane, "child_pid", -1)
        if fg and isinstance(shell, int) and shell > 1 and fg == shell and owner != shell:
            return True
        try:
            os.killpg(owner, 0)      # 시그널 0 = 존재 확인만
        except ProcessLookupError:
            return True
        except OSError:
            return False
        return False

    @staticmethod
    def _put_kbd(msg: dict, pane: Pane) -> None:
        """layout 의 패널(또는 팝업) 항목에 `kbd` 칸을 싣는다 — **0 이면 칸 자체가 없다**(옛 서버와
        바이트 동일 · 옛 클라는 모르는 칸을 무시). 보낸 값을 `_kbd_sent` 에 적어 `_kbd_changed` 가
        같은 값으로 거듭 방송하지 않게 한다.

        `mok` 칸(pytmux-893)도 같은 규칙이다 — xterm modifyOtherKeys 유효 레벨이고 0 이면
        칸이 없다. 옛 클라는 그 칸을 몰라 레거시 바이트를 보낸다(앱은 modifyOtherKeys 를 켰다고 알지만
        레거시 바이트도 그대로 읽는다 — 키가 덜 구별될 뿐 깨지지 않는다)."""
        flags = getattr(pane, "kbd_flags", 0)
        mok = getattr(pane, "mok", 0)
        pane._kbd_sent = flags
        pane._mok_sent = mok
        if flags & Pane.KBD_LEGACY_BITS:
            msg["kbd"] = flags & Pane.KBD_LEGACY_BITS
        if flags & ~Pane.KBD_LEGACY_BITS:
            msg["kbd_ext"] = flags & ~Pane.KBD_LEGACY_BITS
        if mok:
            msg["mok"] = mok

    def _sweep_stale_kbd(self) -> None:
        """2초 주기 루프(`_autorename_loop`)가 부른다 — 플래그가 켜진 패널(팝업 포함)만 본다."""
        for pane in self._all_panes():
            if getattr(pane, "kbd_flags", 0) or getattr(pane, "mok", 0):
                self._reap_stale_kbd(pane)
        for sess in self.sessions.values():
            popup = getattr(sess, "popup", None)
            pane = popup.get("pane") if popup else None
            if pane is not None and (getattr(pane, "kbd_flags", 0) or getattr(pane, "mok", 0)):
                self._reap_stale_kbd(pane)

    def _reap_stale_kbd(self, pane: Pane) -> bool:
        """stale 이면 두 스택과 modifyOtherKeys 를 비우고 layout 을 다시 보낸다(다음 키부터 레거시).
        회수했으면 True."""
        if pane is None or not (getattr(pane, "kbd_flags", 0) or getattr(pane, "mok", 0)) \
                or not self._kbd_stale(pane):
            return False
        pane.kbd_main, pane.kbd_alt = [], []
        pane.mok = 0
        pane._kbd_owner_pgid = 0
        self._kbd_changed(pane)
        return True

    def _ingest_slice(self, pane: Pane, data: bytes):
        """수신 바이트 한 조각을 실제로 처리한다(feed + 활동/모드 스캔). _on_pane_data
        (소량 인라인)와 _feed_drain(버스트 슬라이스) 양쪽에서 호출된다."""
        # (이 자리에서 바이트를 REC 캡처 파일에 쓰던 `featurecalls_io.server_pty_output` 은
        #  pytmux-930 에서 출력 캡처와 함께 걷었다 — 패널 출력은 어떤 파일에도 기록되지 않는다.)
        t0 = serverperf._now()
        pane.feed(data)
        self._perf.feed.add(serverperf._now() - t0, len(data))    # pytmux-898
        # 폭주 판정(pytmux-899) — flush 본문이 이 패널의 프레임 박자를 고를 때 본다.
        serverflood.meter(pane).note(len(data), time.monotonic())
        pane._fed_bytes += len(data)
        pane._activity = True
        self._poke_flush()     # 주차한 flush 루프를 깨운다(pytmux-901 · 박자는 그대로)
        # bracketed paste 모드 추적(내부 앱의 DECSET 2004)
        if b"\x1b[?2004h" in data:
            pane.bracketed = True
        if b"\x1b[?2004l" in data:
            pane.bracketed = False
        # 동기화 출력(DEC 2026, BSU/ESU) 추적: 프레임 도중 flush 가 반쪽 화면을
        # 보내 무작위 깨짐이 나지 않게 _flush_loop 가 이 플래그로 송신을 미룬다.
        pane.update_sync_output(data)
        # 입력 빠른 길(pytmux-782 S2): 방금 키를 받은 패널의 출력(=에코)이면 다음 30Hz
        # 틱을 기다리지 않고 flush 를 당긴다. ⛔ 동기화 프레임 도중에는 안 당긴다 —
        # DEC 2026 프레임은 ESU 가 온 그 슬라이스에서야 당겨진다(반쪽 화면 없음). 드레인·
        # 버스트 중이면 슬라이스마다가 아니라 입력 하나에 한 번이다(아래 ★) — `cat 큰파일`
        # 중 키를 눌러도 빈도는 키 수만큼만 오른다.
        # (flush 본문도 같은 sync_holding 을 다시 본다 — 여기 조건은 헛깨움을 막는 것이고
        #  반쪽 화면을 막는 권위는 본문이다. 뮤테이션으로 이 줄만 지우면 시험이 안 운다.)
        # ★ 드레인·버스트 중인 패널은 **입력 하나에 킥 한 번**이다(pytmux-900 · 시나리오 후보 E-3):
        # 종전에는 아예 안 당겨서, 폭주하는 그 패널에 친 키는 다음 30Hz 틱(최대 33ms)을 —
        # 폭주 박자(pytmux-899)가 들어선 뒤로는 그 박자를 — 기다렸다. 킥 flush 는 «마지막
        # 프레임 뒤의 입력» 을 보고 그 패널의 박자를 건너뛴다(`serverflood.FloodMeter.defer`).
        # 슬라이스마다 당기지는 않는다 — 빈도는 키 수를 못 넘는다(`_input_kicked` 가 이미 당긴
        # 입력의 시각이다). 최소 간격(FAST_MIN_GAP)은 `_kick_flush` 가 그대로 지킨다.
        if pane._input_at >= 0:
            now = time.monotonic()
            if (now - pane._input_at <= ECHO_WINDOW
                    and not pane.sync_holding(now)):
                if pane._feed_task is None and pane._burst_run < BURST_RUN:
                    self._kick_flush()
                elif getattr(pane, "_input_kicked", None) != pane._input_at:
                    pane._input_kicked = pane._input_at
                    self._kick_flush()
        # 마우스 트래킹 모드 추적(DECSET 1000/1002/1003/1006). 바뀌면 클라이언트가
        # 패스스루 여부를 알도록 레이아웃(패널별 mouse 플래그 포함)을 다시 보낸다.
        if pane.update_mouse_modes(data):
            sess = self._session_of_pane(pane)
            if sess:
                self._broadcast_session(sess)
        # kitty 키보드 플래그(pytmux-785 S2): 앱이 `CSI > 1 u` 로 켜고 끈 것(또는 alt 화면 전환·
        # RIS 로 바뀐 것)을 클라가 알아야 키를 CSI u 로 인코딩한다 — 마우스와 같은 길(layout
        # 의 패널 칸 `kbd`)로 «바뀔 때만» 다시 보낸다. 기록은 `_layout_msg` 가 `_kbd_sent` 에 한다.
        self._kbd_changed(pane)
        # 포커스 리포트(1004)를 **방금 켠** 앱에는 지금 상태를 한 번 알린다(pytmux-421).
        # 이 자리에 없으면 앱은 켠 직후부터 다음 포커스 전이까지 「모르는 채」다.
        if pane._focus_armed:
            self.sync_pane_focus(self._session_of_pane(pane))
        # 트래킹을 켠 앱의 프로세스 그룹을 기록한다(켜기를 본 슬라이스에서만). 그
        # 그룹이 사라졌는데 플래그가 남아 있으면 = 앱이 teardown 없이 죽은 stale
        # 상태이고, 그걸 마우스 경로에서 걷어낸다(serverio._reap_stale_mouse).
        if pane._mouse_on_seen and pane.mouse_track:
            self._note_mouse_owner(pane)
        # pipe-pane: 패널 출력을 외부 명령으로 복제 — 큐에 넣기만 한다(루프를 안 막는다 ·
        # pipesink 머리말). 대상이 1MiB 넘게 밀렸거나 파이프가 깨졌으면 끊고 사유를 남긴다.
        sink = pane.pipe_proc
        if sink is not None and not sink.write(data):
            if sink.overflowed:
                self._log_error("pipe_pane",
                                "대상 명령이 출력을 안 읽어 1MiB 넘게 밀렸다 — pipe-pane 을 끊었다",
                                exc=False)
            sink.close(terminate=True)
            pane.pipe_proc = None


    def _pane_eof(self, pane: Pane, *, spawn_failed: bool = False, terminate=False):
        self.issue_registrations.pane_closed(pane.pane_key)
        sessionrestore.pane_eof(self, pane)
        self._stop_pane_feed(pane)   # 진행 중 드레인 취소(정상 EOF 면 이미 빈 상태)
        if pane.pipe_proc:
            pane.pipe_proc.close()          # 밀린 것을 다 쓴 뒤 stdin 을 닫는다(스레드)
            pane.pipe_proc = None
        if pane.pty is not None:
            if self._close_local_pty(pane.pty, terminate=terminate):
                pane.pty = None
            else:
                pane.pty.stop_reader()
                pane.pty.close()
                pane.pty.reap(block=False)
        # 라이브 PTY 팝업 패널은 트리에 없으므로(_remove_pane_from_tree 가 못 찾음)
        # 팝업으로 닫는다 — 명령이 끝나면 PTY EOF 로 여기 들어와 자동으로 사라진다.
        for sess in list(self.sessions.values()):
            if sess.popup and sess.popup.get("pane") is pane:
                sess.popup = None
                self._broadcast_session(sess)
                return
        self._remove_pane_from_tree(pane, spawn_failed=spawn_failed)
