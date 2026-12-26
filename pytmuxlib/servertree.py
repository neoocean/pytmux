"""세션/윈도우/탭/패널 트리 조작 서버 로직 믹스인 — 분할·종료·이동·swap/rotate·
break/join·줌·이름변경·레이아웃 프리셋·popup·동기화·제목/border-status. `server.Server`
가 상속한다(§10 LLM 친화 리팩토링). 동작 불변 — self.* 상태와 Server 의 다른 메서드
(_send_full·_broadcast_session·save_layout 등)를 그대로 참조한다."""
from __future__ import annotations

import asyncio
import os
import subprocess
import time

from . import content as _content
from . import proc, pty_backend
from .claude import sessionrestore
from .model import ClientConn, Pane, Session, Split, Tab, Window
from .protocol import MIN_H, MIN_W, write_msg


def _pty_tree_capable(pty) -> bool:
    """close-tab(pytmux-727) — 이 pty 가 앱·셸·손자 전부를 끝낼 수 있나. 모르는 객체는
    False(«셸만 끝났다» 로 알린다 — 조용한 강등 0)."""
    fn = getattr(pty, "tree_capable", None)
    if not callable(fn):
        return False
    try:
        return bool(fn())
    except Exception:
        return False


class ServerTreeMixin:
    # ---- 트리 조작 ----
    def split_pane(self, sess: Session, orient: str, path: str | None = None):
        win = sess.active_window
        if not win:
            return
        if self._is_content_pane(win.active_pane):
            return                  # 콘텐츠 탭은 분할하지 않는다(pytmux-742 §3.3)
        win.zoomed = False
        target = win.active_pane
        # 시작 디렉토리: default-path 설정에 따름(기본 current=분할 대상 패널 cwd).
        cwd = self._resolve_start_cwd(sess, path)
        # ★ 새 패널은 **최종 크기로** 띄운다(pytmux-418). 종전엔 MIN_W×MIN_H(3×3)로 띄우고
        #   곧 재배치했는데, 셸이 그 사이에 배너·프롬프트를 찍으면 ConPTY 는 3칸 버퍼에서
        #   그것을 접었다가 리사이즈 때 reflow 해 다시 칠했다 — 실측: 그 출력이 통째로
        #   사라지거나(배너·저작권 줄 소실) 줄이 안 접힌 채 마지막 칸에 겹쳐 쓰였다.
        #   코드페이지 헬퍼(chcp)가 얹던 지연이 그 경합을 가려 왔다(PYTMUX_KEEP_CODEPAGE).
        new = self.spawn_pane(*self._split_spawn_size(sess, win, target, orient),
                              cwd=cwd)
        split = Split(orient, target, new, 0.5)
        parent = target.parent
        split.parent = parent
        target.parent = split
        new.parent = split
        if parent is None:
            win.root = split
        elif parent.a is target:
            parent.a = split
        else:
            parent.b = split
        win.active_pane = new
        win.invalidate_panes()  # §4.6: 리프 추가 → panes() 캐시 무효화

    def _split_spawn_size(self, sess: Session, win, target, orient: str):
        """분할로 생길 새 패널의 **내용 크기** `(cols, rows)` 를 분할 전에 잰다(pytmux-418).

        지금 트리를 세션 크기로 한 번 배치해 target 의 박스를 얻고(줌은 호출부가 이미
        풀었다), 같은 식(`Split.child_rects`)으로 그 박스를 나눈 b 쪽에서 테두리를 뺀다
        — 분할 뒤에는 패널이 둘 이상이라 늘 테두리가 있다. 못 재면 종전 임시 크기."""
        try:
            cols, rows = self._session_size(sess)
            win._layout(win.root, 0, 0, cols, rows, [], [])
            _ra, rb, _div = Split.child_rects(orient, 0.5, *target.rect)
            _cx, _cy, cw, ch, _box, _titled = self._content_rect(
                rb, True, win.border_status)
            return max(MIN_W, cw), max(MIN_H, ch)
        except Exception:                          # noqa: BLE001 — 예측 실패는 종전 동작으로
            return MIN_W, MIN_H

    def kill_pane(self, sess: Session, pane: Pane):
        sessionrestore.forget(self, (pane,))
        # 셸 자식 종료(graceful = SIGHUP). 나머지 정리는 _pane_eof.
        if self._close_local_pty(pane.pty, terminate=True):
            pane.pty = None
        elif pane.pty is not None:
            pane.pty.terminate()
        self._pane_eof(pane)

    def _remove_pane_from_tree(self, pane: Pane, *, spawn_failed: bool = False):
        # 어떤 세션/탭(윈도우)에 속하는지 탐색
        for sess in list(self.sessions.values()):
            for wi, tab in enumerate(list(sess.tabs)):
                win = tab.window
                if pane not in win.panes():
                    continue
                # (닫히는 Claude 패널의 확정 토큰을 같은 계정 생존 패널로 옮기던 기능 훅
                #  `pane_closing`(#20)은 pytmux-885 에서 토큰 회계와 함께 걷었다.)
                parent = pane.parent
                if parent is None:
                    # 윈도우의 마지막 패널 → 탭 제거
                    sess.tabs.pop(wi)
                    self._reindex(sess)
                    self._prune_content_only(sess)
                    if not sess.tabs:
                        # 클라 재배정과 한 몸(_drop_session docstring: SESSION-DEATH).
                        self._drop_session(sess)
                else:
                    sibling = parent.b if parent.a is pane else parent.a
                    gp = parent.parent
                    sibling.parent = gp
                    if gp is None:
                        win.root = sibling
                    elif gp.a is parent:
                        gp.a = sibling
                    else:
                        gp.b = sibling
                    if win.active_pane is pane:
                        win.active_pane = sibling.first_pane()
                win.invalidate_panes()  # §4.6: 리프 제거 → panes() 캐시 무효화
                self._broadcast_session(sess)
                # 첫 셸 생성이 실패해도 prewarm 이전처럼 다음 attach 에서 재시도할 수 있다.
                if (not self.sessions and self.exit_empty and not spawn_failed
                        and not sessionrestore.restore_emptied_server(self)):
                    self._notify_no_sessions()
                return

    def _reindex(self, sess: Session):
        for i, t in enumerate(sess.tabs):
            t.index = i

    # ---- 라이브 PTY 팝업(display-popup) ----
    def _popup_rect(self, cols: int, rows: int, want_w=None, want_h=None):
        """팝업 박스의 화면 geometry(x, y, w, h)를 세션 크기에 맞춰 중앙 정렬로 산출.

        want_w/want_h 미지정 시 화면의 약 80%(테두리 포함 외곽 크기). 최소 외곽
        크기는 가로 12·세로 5(테두리 2 + 내용 ≥3). 항상 화면 안에 들어오도록 클램프."""
        w = want_w or max(12, cols * 8 // 10)
        h = want_h or max(5, rows * 8 // 10)
        w = max(12, min(w, cols))
        h = max(5, min(h, rows))
        x = max(0, (cols - w) // 2)
        y = max(0, (rows - h) // 2)
        return x, y, w, h

    def popup_open(self, sess: Session, cmd: str, want_w=None, want_h=None,
                   title: str | None = None, cwd: str | None = None):
        """라이브 PTY 팝업을 연다. 트리에 속하지 않는 PTY 패널 1개를 띄우고
        `셸 -c <cmd>` 를 실행한다. 이미 열려 있으면 먼저 닫는다(한 번에 하나)."""
        cmd = (cmd or "").strip()
        if not cmd:
            return False
        if sess.popup:
            self.popup_close(sess)
        cols, rows = self._session_size(sess)
        x, y, w, h = self._popup_rect(cols, rows, want_w, want_h)
        cw, ch = max(MIN_W, w - 2), max(MIN_H, h - 2)
        if cwd is None:
            win = sess.active_window
            if win and win.active_pane:
                cwd = self._pane_cwd(win.active_pane)
        pane = self.spawn_pane(cw, ch, cwd=cwd, cmd=cmd)
        pane.title = (title or cmd)[:40]
        sess.popup = {"pane": pane, "title": pane.title,
                      "want_w": want_w, "want_h": want_h, "cmd": cmd}
        self._broadcast_session(sess)
        return True

    def popup_close(self, sess: Session):
        """팝업을 닫고 그 PTY 자식을 종료한다(명령이 안 끝났어도 강제 닫기)."""
        pu = sess.popup
        if not pu:
            return False
        sess.popup = None
        pane = pu.get("pane")
        if pane is not None:
            self._stop_pane_feed(pane)  # 진행 중 드레인 취소
        if pane is not None and pane.pty is not None:
            try:
                if self._close_local_pty(pane.pty, terminate=True):
                    pane.pty = None
                else:
                    pane.pty.stop_reader()
                    pane.pty.terminate()
                    pane.pty.close()
                    pane.pty.reap(block=False)
            except Exception:
                pass
        self._broadcast_session(sess)
        return True

    def _popup_layout(self, sess: Session, cols: int, rows: int):
        """팝업 박스 geometry 를 산출하고 팝업 패널 PTY 를 내용 크기로 리사이즈한 뒤
        레이아웃 메시지에 넣을 dict 를 반환. 팝업 없으면 None."""
        # getattr 폴백: Session.__new__(복원 경로)이 popup 세팅을 빠뜨려도 attach 가
        # 통째로 깨지지 않게 방어한다(§10 — 근본 원인은 복원 경로에서 popup=None 세팅).
        pu = getattr(sess, "popup", None)
        if not pu:
            return None
        pane = pu.get("pane")
        if pane is None:
            return None
        x, y, w, h = self._popup_rect(cols, rows, pu.get("want_w"),
                                      pu.get("want_h"))
        cw, ch = max(MIN_W, w - 2), max(MIN_H, h - 2)
        pane.resize(cw, ch)
        # 팝업 안 앱의 마우스 트래킹도 일반 패널과 같은 형태로 광고한다 — 이 두 칸이
        # 없으면 클라는 팝업 안 마우스 1급 앱(htop·Claude Code 등)에 패스스루를 못
        # 연다(네이티브 클라가 소비; 파이썬 클라는 아직 팝업 마우스가 없어 무시).
        mt = self._advertised_mouse_track(pane)
        pane._mouse_sent = (mt, pane.mouse_sgr)
        msg = {"id": pane.id, "x": x, "y": y, "w": w, "h": h,
               "cx": x + 1, "cy": y + 1, "cw": cw, "ch": ch,
               "title": pu.get("title") or "",
               "mouse": mt, "mouse_sgr": pane.mouse_sgr}
        self._put_kbd(msg, pane)     # 팝업 안 앱의 kitty 키보드 플래그도(pytmux-785)
        return msg

    def _pane_shell_pid(self, pane: Pane) -> int:
        """패널 셸 프로세스의 실제 pid(없으면 -1). 인프로세스 PTY 면 pane.child_pid,
        host 모드(Windows 기본·POSIX 옵션 C)면 셸이 pty-host 프로세스 안에서 돌아
        pane.child_pid 는 -1 이므로 원격 pty 프록시가 host 의 'spawned' 회신으로 아는
        실제 셸 pid(_RemotePtyProcess.pid)로 폴백한다. cwd 조회·fg 명령 추정(자동
        탭이름·ssh 감지·세션종료 토큰요약)이 host 모드에서도 올바른 pid 를 쓰게 하는
        공용 헬퍼 — 생성 중인 Windows 인프로세스 패널도 실제 pid 가 배정될 때까지
        -1 을 반환한다."""
        if pane is None:
            return -1
        pid = getattr(pane, "child_pid", -1)
        if (pid is None or pid < 0) and getattr(pane, "pty", None) is not None:
            pid = getattr(pane.pty, "pid", -1)
        return pid if isinstance(pid, int) and pid >= 0 else -1

    def _pane_cwd(self, pane: Pane) -> str | None:
        # 자식(셸) 프로세스의 cwd 를 추정한다. 실패 시 None. host 모드(child_pid=-1)
        # 에선 pty 프록시의 실제 셸 pid 로 폴백한다(_pane_shell_pid) — 안 그러면 ncd·
        # default-path=current 가 host 모드에서 현재 디렉토리를 못 찾는다.
        pid = self._pane_shell_pid(pane)
        if pid < 0:
            return None
        # Windows: /proc·lsof 가 없으므로 PEB 를 읽어 cwd 를 구한다(proc 헬퍼).
        # 이게 None 이면 ncd 가 현재 디렉토리를 강조하지 못한다.
        if proc.IS_WINDOWS:
            return proc.process_cwd(pid)
        # Linux 빠른 경로: /proc/<pid>/cwd 심볼릭 링크.
        try:
            return os.readlink(f"/proc/{pid}/cwd")
        except OSError:
            pass
        # macOS 빠른 경로: libproc proc_pidinfo(시스템콜 1회, ~1µs).
        # **이 경로가 없으면 아래 lsof 서브프로세스가 이벤트 루프를 중앙값 321ms 막는다**
        # — 이 함수의 호출부(split_pane/new_window/popup_open/respawn_pane)는 전부 sync
        # `def` 라 await 로 오프로드할 수 없고, 서버는 단일 스레드라 그동안 전 클라가
        # 얼어붙는다(코드검수 2026-07-17, blocking-on-loop 4회차). Linux(/proc)·
        # Windows(PEB)가 이미 그랬듯 macOS 도 "동기지만 무시할 만한" 경로로 맞춘다.
        cwd = proc.process_cwd(pid)
        if cwd:
            return cwd
        # macOS/BSD 최후 폴백: /proc 가 없고 libproc 도 실패하면 lsof 로 조회.
        # -Fn 은 'n<경로>' 한 줄로 출력하므로 파싱이 단순하다. (여기까지 오는 건 드물다 —
        # 오면 위 주석의 블로킹 비용을 낸다.)
        try:
            out = subprocess.run(
                ["lsof", "-a", "-p", str(pid), "-d", "cwd", "-Fn"],
                capture_output=True, text=True, timeout=2,
                **proc.no_window_kwargs())
            for line in out.stdout.splitlines():
                if line.startswith("n"):
                    return line[1:] or None
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
        return None

    def _resolve_start_cwd(self, sess: Session,
                           path: str | None = None) -> str | None:
        """새 탭/패널이 시작할 디렉토리를 default-path 설정에 따라 결정한다.

        current(기본) = 현재 활성 패널의 cwd, home = $HOME, 그 외 = 해당 경로.
        결정 불가 시 None 을 반환하면 셸은 서버 프로세스의 cwd 에서 시작한다."""
        val = (path or "current").strip()
        low = val.lower()
        if low in ("", "current", "pane_current_path"):
            win = sess.active_window
            pane = win.active_pane if win else None
            return self._pane_cwd(pane) if pane else None
        if low == "home":
            return os.path.expanduser("~")
        return os.path.expanduser(val)

    # ---- ncd (Norton Change Directory 풍 디렉토리 트리) ----
    # ncd 디렉토리 나열·조상 사슬·응답 메시지 로직은 모두 플러그인으로 옮겼다
    # (pytmuxlib/ncd/server.py). 서버는 알 수 없는 action(request_nc_list)을
    # plugins.handle_server_request 로 위임하고, 플러그인은 여기 남은 범용 헬퍼
    # (_resolve_start_cwd→_pane_cwd)만 빌린다. 플러그인 디렉토리를 지우면 이 기능은
    # 조용히 사라진다(서버는 그 action 에 회신하지 않는다).

    def new_window(self, sess: Session, path: str | None = None,
                   cmd: str | None = None):
        """새 탭(= 새 윈도우, 단일 패널)을 만들고 활성화한다.

        cmd 가 있으면 그 명령을 **먼저 실행하고 그 자리에 셸을 남긴다**
        (`_cmd_then_shell` — pytmux-137). 빈 문자열은 없는 것과 같다: 설정이
        비어 있을 때 `셸 -c ''` 로 **즉시 죽는 탭**이 뜨는 것을 막는다."""
        c = self.clients_of(sess)
        cols = c.cols if c else 80
        rows = c.rows if c else 24
        cwd = self._resolve_start_cwd(sess, path)
        cmd = (cmd or "").strip() or None
        # ⚠ Windows 는 셸을 **플래그로** 남긴다(`cmd.exe /k`) — 문자열을 이어붙이면
        #   따옴표가 cmd.exe 를 못 지난다(`_shell_argv_env` 주석의 실측).
        from pytmuxlib import pty_backend as _pb
        if cmd and _pb.IS_WINDOWS:
            root = self.spawn_pane(cols, rows, cwd=cwd, cmd=cmd, keep_shell=True)
        else:
            root = self.spawn_pane(cols, rows, cwd=cwd,
                                   cmd=self._cmd_then_shell(cmd) if cmd else None)
        # 새 탭은 비고정 구역의 끝(첫 고정 탭 앞)에 삽입한다 — 고정 구역을 침범하지
        # 않게(항목7). 고정 탭이 없으면 종전대로 맨 뒤(= append 와 동일).
        prev_active = sess.active_tab
        pos = self._first_pinned_pos(sess)
        sess.tabs.insert(pos, Tab(pos, "win", Window(root)))
        self._reindex(sess)
        sess.last_index = (sess.tabs.index(prev_active)
                           if prev_active in sess.tabs else pos)
        sess.active_index = pos

    # 탭 용어 별칭
    new_tab = new_window

    # ---- 콘텐츠 탭(pytmux-742 · 시나리오 `pytmux/info-tab-scenario-2026-12-05`) ----
    # 셸 PTY 없이 pytmux 가 내용을 그리는 탭. 패널 하나(`Pane.content`)를 가진 탭이고
    # pty·child_pid·master_fd 는 셸 패널과 달리 비어 있다(None/-1/-1).
    _CONTENT_ARGS_MAX = 4096        # args JSON 길이 상한(신뢰 불가 입력)

    @staticmethod
    def _is_content_pane(pane) -> bool:
        return pane is not None and getattr(pane, "content", None) is not None

    @classmethod
    def _tab_content_kind(cls, tab):
        """콘텐츠 탭이면 그 kind, 셸 탭이면 None(뿌리 패널로 판정 — 콘텐츠 탭은 분할 안 함)."""
        root = tab.window.root
        c = getattr(root, "content", None) if isinstance(root, Pane) else None
        return c.get("kind") if isinstance(c, dict) else None

    def _window_has_content(self, win) -> bool:
        return any(self._is_content_pane(p) for p in win.panes())

    def _prune_content_only(self, sess: Session) -> None:
        """셸 탭이 하나도 안 남았으면 콘텐츠 탭도 함께 닫는다(§3.3 세션 수명) — 콘텐츠 탭은
        세션을 붙들지 않는다. 호출 뒤 `not sess.tabs` 이면 호출부가 세션을 지운다."""
        if sess.tabs and all(self._tab_content_kind(t) for t in sess.tabs):
            sess.tabs.clear()
            sess.active_index = 0

    def _content_feed_fallback(self, pane: Pane) -> None:
        """폴백 글(평문 요약)을 패널 화면에 붓는다 — 콘텐츠 탭을 모르는 옛 클라·
        `capture-pane` 은 이것을 보통 패널로 읽는다. 크기가 바뀌면 다시 부른다."""
        c = pane.content or {}
        prov = _content.get(c.get("kind"))
        lines = []
        if prov is not None:
            try:
                lines = list(prov.fallback_lines(self, pane.cols))
            except Exception:                         # noqa: BLE001 — provider 결함이 서버를 못 건드린다
                self._log_error("content_fallback", f"kind={c.get('kind')}")
        if not lines:
            lines = [str(getattr(prov, "title", c.get("kind", "")))]
        # 제어문자(ESC 등)를 걷는다 — 글은 provider 가 주지만 화면에 그대로 붓는 길이다.
        clean = ["".join(ch for ch in str(ln) if ord(ch) >= 0x20 and not 0x7f <= ord(ch) <= 0x9f)
                 for ln in lines]
        pane.feed(("\x1b[2J\x1b[H" + "\r\n".join(clean)).encode("utf-8", "replace"))
        pane._content_fb_size = (pane.cols, pane.rows)
        pane.dirty = True

    def open_content_tab(self, sess: Session, kind, args=None):
        """콘텐츠 탭을 연다. 세션에 같은 kind 가 이미 있으면 새로 안 만들고 그 탭으로 간다.
        비고정 구역 끝에 서고 `auto_rename=False`, 이름은 provider.title. 모르는 kind(모양
        위반·미등록·내장 모듈 부재)는 만들지 않고 None 을 돌려준다."""
        prov = _content.get(kind)
        if prov is None:
            return None
        for i, t in enumerate(sess.tabs):
            if self._tab_content_kind(t) == kind:
                self.select_window(sess, i)
                return t
        if not isinstance(args, dict):
            args = {}
        else:
            try:
                import json as _json
                if len(_json.dumps(args)) > self._CONTENT_ARGS_MAX:
                    args = {}
            except (TypeError, ValueError):
                args = {}
        c = self.clients_of(sess)
        cols = c.cols if c else 80
        rows = c.rows if c else 24
        pane = Pane.content_pane(max(MIN_W, cols), max(MIN_H, rows), kind, args,
                                 vt_parser=getattr(self, "vt_parser", "native"))
        title = self._sanitize_tab_name(str(getattr(prov, "title", kind))) or kind
        pane.title = title
        win = Window(pane)
        win.auto_rename = False
        prev_active = sess.active_tab
        pos = self._first_pinned_pos(sess)
        sess.tabs.insert(pos, Tab(pos, title, win))
        self._reindex(sess)
        sess.last_index = (sess.tabs.index(prev_active)
                           if prev_active in sess.tabs else pos)
        sess.active_index = pos
        self._content_feed_fallback(pane)
        return sess.tabs[pos]

    def select_window(self, sess: Session, index: int):
        if 0 <= index < len(sess.tabs):
            if index != sess.active_index:
                sess.last_index = sess.active_index
            sess.active_index = index
            t = sess.tabs[index]
            # 보면 플래그 해제(활동·벨·Claude 완료 알림)
            t.has_activity = t.has_bell = t.has_claude_done = False

    def select_issue_pane(self, sess: Session, wid: int, pane: Pane) -> bool:
        """Select the exact live pane and tab together, without yielding."""
        for index, tab in enumerate(sess.tabs):
            if tab.wid == wid and any(p is pane for p in tab.window.panes()):
                self.select_window(sess, index)
                tab.window.active_pane = pane
                return True
        return False

    def set_monitor(self, sess: Session, which: str, value=None):
        tab = sess.active_tab
        if not tab:
            return
        attr = "monitor_activity" if which == "activity" else "monitor_bell"
        cur = getattr(tab, attr)
        setattr(tab, attr, (not cur) if value is None else bool(value))

    def last_window(self, sess: Session):
        li = getattr(sess, "last_index", 0)
        if 0 <= li < len(sess.tabs):
            self.select_window(sess, li)

    def move_window(self, sess: Session, new_index: int):
        n = len(sess.tabs)
        if n < 2:
            return
        # 활성 탭의 구역 안으로만 이동(핀 경계 안 넘김, 항목7).
        lo, hi = self._zone_bounds(sess, sess.active_index)
        new_index = max(lo, min(new_index, hi))
        tab = sess.tabs.pop(sess.active_index)
        sess.tabs.insert(new_index, tab)
        self._reindex(sess)
        sess.active_index = sess.tabs.index(tab)

    def swap_window(self, sess: Session, target_index: int):
        n = len(sess.tabs)
        if not (0 <= target_index < n) or target_index == sess.active_index:
            return
        # 다른 구역(비고정↔고정)과는 스왑 금지 — 불변식 보존(항목7).
        lo, hi = self._zone_bounds(sess, sess.active_index)
        if not (lo <= target_index <= hi):
            return
        i = sess.active_index
        sess.tabs[i], sess.tabs[target_index] = (
            sess.tabs[target_index], sess.tabs[i])
        self._reindex(sess)
        sess.active_index = target_index

    def move_tab(self, sess: Session, index: int, to_index: int):
        """index 위치의 탭을 to_index 로 재배치(활성 탭 추적 유지)."""
        n = len(sess.tabs)
        if n < 2 or not (0 <= index < n):
            return
        # 같은 구역 안으로만 재배치(핀 경계 안 넘김, 항목7) — 드래그 포함.
        lo, hi = self._zone_bounds(sess, index)
        to_index = max(lo, min(to_index, hi))
        if to_index == index:
            return
        active_tab = sess.active_tab
        tab = sess.tabs.pop(index)
        sess.tabs.insert(to_index, tab)
        self._reindex(sess)
        if active_tab in sess.tabs:
            sess.active_index = sess.tabs.index(active_tab)

    def move_current_tab(self, sess: Session, where: str):
        """현재(활성) 탭을 좌/우/맨앞/맨뒤로 이동(같은 구역 안으로 클램프 — move_tab)."""
        i, n = sess.active_index, len(sess.tabs)
        to = {"left": i - 1, "right": i + 1,
              "first": 0, "last": n - 1}.get(where)
        if to is not None:
            self.move_tab(sess, i, to)

    # ---- 탭 고정(핀, 항목7) ----
    # 불변식: Session.tabs 는 항상 *[비고정…][고정…]*. _normalize_pins 가 모든 변형
    # 끝에서 안정 분할로 강제한다(상대순서 보존). 탭 번호(index)·prefix-숫자·select_window
    # 가 물리 위치를 그대로 따르므로 "보이는 순서 = 번호 순서" 가 유지된다(설계 §4-A).

    def _first_pinned_pos(self, sess: Session) -> int:
        """첫 고정 탭의 인덱스 = 비고정 구역의 끝(다음 위치). 고정 탭이 없으면 len."""
        for i, t in enumerate(sess.tabs):
            if getattr(t, "pinned", False):
                return i
        return len(sess.tabs)

    def _zone_bounds(self, sess: Session, index: int):
        """index 가 속한 구역(비고정/고정)의 [lo, hi] 인덱스 범위(포함). 드래그/이동을
        이 범위로 클램프해 구역 경계를 넘지 못하게 한다."""
        fp = self._first_pinned_pos(sess)
        if index < fp:
            return 0, fp - 1                 # 비고정 구역
        return fp, len(sess.tabs) - 1        # 고정 구역

    def _normalize_pins(self, sess: Session):
        """tabs 를 안정 분할(비고정 먼저, 고정 나중)하고 _reindex. 활성·last 탭은
        객체 신원으로 추적해 위치만 갱신한다(번호가 바뀌어도 같은 탭을 가리킴)."""
        active = sess.active_tab
        last = (sess.tabs[sess.last_index]
                if 0 <= getattr(sess, "last_index", 0) < len(sess.tabs) else None)
        # Python list.sort 는 안정 정렬 → 같은 pinned 값끼리 상대순서 보존.
        sess.tabs.sort(key=lambda t: 1 if getattr(t, "pinned", False) else 0)
        self._reindex(sess)
        if active in sess.tabs:
            sess.active_index = sess.tabs.index(active)
        if last in sess.tabs:
            sess.last_index = sess.tabs.index(last)

    def set_pinned(self, sess: Session, index: int, value):
        """index 탭의 고정 여부를 설정하고 불변식을 정규화(핀=고정 구역 맨 앞으로,
        언핀=비고정 구역 맨 뒤로 이동하는 효과). 활성 탭 신원 유지."""
        if not (0 <= index < len(sess.tabs)):
            return
        sess.tabs[index].pinned = bool(value)
        self._normalize_pins(sess)

    def toggle_pin(self, sess: Session, index: int | None = None):
        """index(기본 활성) 탭의 고정 토글."""
        if index is None:
            index = sess.active_index
        if 0 <= index < len(sess.tabs):
            self.set_pinned(sess, index,
                            not getattr(sess.tabs[index], "pinned", False))

    LAYOUTS = ["even-horizontal", "even-vertical", "main-horizontal",
               "main-vertical", "tiled"]

    def select_layout(self, sess: Session, preset: str):
        win = sess.active_window
        if win:
            win.apply_preset(preset)

    def cycle_layout(self, sess: Session):
        win = sess.active_window
        if not win:
            return
        win.layout_idx = (win.layout_idx + 1) % len(self.LAYOUTS)
        win.apply_preset(self.LAYOUTS[win.layout_idx])

    def rotate_panes(self, sess: Session, forward: bool = True):
        win = sess.active_window
        if not win:
            return
        win.zoomed = False
        leaves = win.panes()
        n = len(leaves)
        if n < 2:
            return
        slots = [(p.parent, "a" if p.parent.a is p else "b") for p in leaves]
        shift = 1 if forward else -1
        new = [leaves[(i + shift) % n] for i in range(n)]
        for (par, attr), pane in zip(slots, new):
            setattr(par, attr, pane)
            pane.parent = par
        win.invalidate_panes()  # §4.6: 리프 순서 변동 → 캐시 무효화

    def swap_pane(self, sess: Session, forward: bool = True):
        win = sess.active_window
        if not win:
            return
        win.zoomed = False
        leaves = win.panes()
        n = len(leaves)
        if n < 2 or win.active_pane not in leaves:
            return
        i = leaves.index(win.active_pane)
        j = (i + 1) % n if forward else (i - 1) % n
        a, b = leaves[i], leaves[j]
        if self._is_content_pane(a) or self._is_content_pane(b):
            return
        pa, aattr = a.parent, ("a" if a.parent.a is a else "b")
        pb, battr = b.parent, ("a" if b.parent.a is b else "b")
        setattr(pa, aattr, b)
        b.parent = pa
        setattr(pb, battr, a)
        a.parent = pb
        win.invalidate_panes()  # §4.6: 리프 순서 변동 → 캐시 무효화
        # 활성 패널은 그대로 따라간다(같은 셸)

    def swap_pane_ids(self, sess: Session, id_a: int, id_b: int) -> bool:
        """활성 윈도우에서 id_a·id_b 두 리프 패널의 트리 위치를 맞바꾼다(드래그
        swap 용). swap_pane(인접 순환)과 달리 임의의 두 패널을 지정해 교환한다.
        활성 패널은 같은 셸을 그대로 따라간다(위치만 교환)."""
        win = sess.active_window
        if not win or id_a == id_b:
            return False
        leaves = {p.id: p for p in win.panes()}
        a, b = leaves.get(id_a), leaves.get(id_b)
        if a is None or b is None or a.parent is None or b.parent is None:
            return False
        if self._is_content_pane(a) or self._is_content_pane(b):
            return False
        win.zoomed = False
        pa, aattr = a.parent, ("a" if a.parent.a is a else "b")
        pb, battr = b.parent, ("a" if b.parent.a is b else "b")
        setattr(pa, aattr, b)
        b.parent = pa
        setattr(pb, battr, a)
        a.parent = pb
        win.invalidate_panes()  # §4.6: 리프 순서 변동 → 캐시 무효화
        return True

    def _detach_pane(self, win: Window, pane: Pane):
        """패널을 윈도우 트리에서 떼어낸다(트리 수축). 활성 패널은 형제로 이동."""
        parent = pane.parent
        if parent is None:
            return False  # 윈도우의 유일 패널 → 분리 불가
        sibling = parent.b if parent.a is pane else parent.a
        gp = parent.parent
        sibling.parent = gp
        if gp is None:
            win.root = sibling
        elif gp.a is parent:
            gp.a = sibling
        else:
            gp.b = sibling
        if win.active_pane is pane:
            win.active_pane = sibling.first_pane()
        pane.parent = None
        win.invalidate_panes()  # §4.6: 리프 제거(break/join/move 소스측)
        return True

    def break_pane(self, sess: Session):
        win = sess.active_window
        if not win:
            return
        pane = win.active_pane
        if self._is_content_pane(pane):
            return
        if not self._detach_pane(win, pane):
            return  # 단일 패널 윈도우는 분리 불가
        win.zoomed = False
        idx = len(sess.tabs)
        sess.tabs.append(Tab(idx, "win", Window(pane)))
        sess.active_index = idx

    def join_pane(self, sess: Session, src_index: int | None = None,
                  orient: str = "tb"):
        """다른 윈도우의 활성 패널을 현재 활성 패널과 분할로 합친다."""
        win = sess.active_window
        if not win or len(sess.tabs) < 2:
            return
        if src_index is None:
            src_index = (sess.active_index - 1) % len(sess.tabs)
        if not (0 <= src_index < len(sess.tabs)) or src_index == sess.active_index:
            return
        src_tab = sess.tabs[src_index]
        src = src_tab.window
        pane = src.active_pane
        if self._window_has_content(win) or self._is_content_pane(pane):
            return          # 콘텐츠 탭은 합치지도 합쳐지지도 않는다(pytmux-742)
        src_single = pane.parent is None
        if not src_single:
            self._detach_pane(src, pane)
        target = win.active_pane
        new = Split(orient, target, pane, 0.5)
        pp = target.parent
        new.parent = pp
        target.parent = new
        pane.parent = new
        if pp is None:
            win.root = new
        elif pp.a is target:
            pp.a = new
        else:
            pp.b = new
        win.active_pane = pane
        win.zoomed = False
        win.invalidate_panes()  # §4.6: 대상 창에 리프 추가(소스측은 _detach_pane)
        if src_single:
            sess.tabs.remove(src_tab)
            self._reindex(sess)
        cur_tab = next(t for t in sess.tabs if t.window is win)
        sess.active_index = sess.tabs.index(cur_tab)

    def move_pane_to_tab(self, sess: Session, pane_id: int,
                         target_index: int) -> bool:
        """활성 윈도우의 pane_id 패널을 target_index 탭(윈도우)으로 옮긴다(헤더 드래그
        pick-up → 다른 탭에 드롭, #1). join_pane 의 거울상 — 거기선 다른 탭의 패널을
        현재 탭으로 당기고, 여기선 현재 탭의 패널을 지정한 탭으로 민다. 대상 윈도우의
        활성 패널과 tb 분할로 합친다. 소스 패널이 윈도우의 유일 패널이면 소스 탭은
        사라진다(break 의 반대). 옮긴 패널·대상 탭을 활성으로 만든다. 성공 시 True.

        주의: select_pane_id 가 활성 윈도우 한정이라(serverio) 픽업 소스는 항상 현재
        탭에 있다 — 그래서 소스는 sess.active_window 에서 찾는다."""
        src_win = sess.active_window
        if not src_win or not (0 <= target_index < len(sess.tabs)):
            return False
        src_tab = next((t for t in sess.tabs if t.window is src_win), None)
        if src_tab is None or src_tab.index == target_index:
            return False                      # 같은 탭 → 무동작
        pane = src_win.pane_by_id(pane_id)
        if pane is None:
            return False
        target_win = sess.tabs[target_index].window
        if target_win is src_win:
            return False
        if self._is_content_pane(pane) or self._window_has_content(target_win):
            return False
        src_single = pane.parent is None
        if not src_single:
            self._detach_pane(src_win, pane)
        # 대상 윈도우 활성 패널과 tb 분할로 삽입(join_pane 과 동일 트리 수술).
        target = target_win.active_pane
        new = Split("tb", target, pane, 0.5)
        pp = target.parent
        new.parent = pp
        target.parent = new
        pane.parent = new
        if pp is None:
            target_win.root = new
        elif pp.a is target:
            pp.a = new
        else:
            pp.b = new
        target_win.active_pane = pane
        target_win.zoomed = False
        target_win.invalidate_panes()  # §4.6: 대상 창 리프 추가(소스측 _detach_pane)
        if src_single:                        # 소스가 비었으면 그 탭 제거 + 재인덱스
            sess.tabs.remove(src_tab)
            self._reindex(sess)
        # 이동한 패널을 따라 대상 탭을 활성으로(탭 제거로 인덱스가 밀렸을 수 있어 윈도우
        # 동일성으로 다시 찾는다).
        cur_tab = next(t for t in sess.tabs if t.window is target_win)
        sess.active_index = sess.tabs.index(cur_tab)
        return True

    def toggle_zoom(self, sess: Session):
        win = sess.active_window
        if not win:
            return
        # 패널이 하나뿐이면 줌은 의미 없음
        if len(win.panes()) <= 1:
            win.zoomed = False
            return
        win.zoomed = not win.zoomed

    # 탭 이름 길이 상한(제어문자 세정과 같은 자리에서 캡). 탭바 한 칸이고 status 로
    # 매 프레임 방송되므로, 거대한 이름은 표시 파괴이자 대역 낭비다.
    _TAB_NAME_MAX = 128

    @classmethod
    def _sanitize_tab_name(cls, name: str) -> str:
        """탭 이름에서 제어문자(C0/DEL/C1 — 특히 CR/LF/ESC)를 제거하고 길이를 캡한다.

        tab.name 은 탭바에 렌더되고, 단일 Claude 패널이면 `/rename <name>` 으로 패널
        입력에 주입되므로, 내장 CR/LF 가 탭바 손상이나 다중 줄 제출(프롬프트 주입)이
        되지 않게 한다(코드검수 2026-07-10 S-2 심층방어).

        **재조사 2026-07-25(검수 잔여 TAB-1)**: 이 세정이 `rename_window` 안에만
        있어서 **자동 이름(auto-rename)은 그대로 통과**했다 — fg 명령 이름은 프로세스가
        자기 argv[0] 로 정하므로 ESC 를 심은 이름으로 뜨는 프로세스를 띄우면 그 바이트가
        탭바로 흘러간다. 세정을 공용 지점으로 올려 두 경로가 같은 계약을 쓴다."""
        if not name:
            return ""
        out = "".join(c for c in name
                      if ord(c) >= 0x20 and not (0x7f <= ord(c) <= 0x9f))
        return out[:cls._TAB_NAME_MAX]

    def rename_window(self, sess: Session, name: str):
        tab = sess.active_tab
        # 전부 제어문자였으면 빈 문자열 → 아래 `and name` 가드로 리네임 무시(안전).
        name = self._sanitize_tab_name(name)
        if tab and name:
            tab.name = name
            tab.window.auto_rename = False  # 수동 이름 지정 시 자동 갱신 끔
            # 탭에 패널이 하나뿐이고 그게 Claude Code 패널이면, 같은 이름을 Claude
            # 세션에도 `/rename <이름>` 으로 반영한다(요청). 패널이 둘 이상이면 어느
            # 세션을 가리키는지 모호하므로 건너뛴다. _pc_inject 는 사용자 프롬프트와
            # 섞이지 않는 별도 입력 경로(자동재개·/compact 와 동일).
            # busy 일 때 즉시 주입하면 Claude Code 가 슬래시 명령으로 실행하지 않으므로
            # (compact/doc-clear 와 동일한 idle 게이트), idle 이면 지금 쏘고 아니면
            # _pending_rename 에 보류해 _scan_claude 의 busy→idle 경계에서 발동한다.
            panes = tab.window.panes()
            # _claude(상태)는 claude-code 플러그인 pane_init 소유(S4) — 부재 시 None
            # 으로 보고 Claude 리네임 동선을 건너뛴다(코어 리네임은 정상 동작).
            if len(panes) == 1 and getattr(panes[0], "_claude", None) is not None:
                if getattr(panes[0], "_claude", None) == "idle":
                    self._pc_inject(panes[0], "/rename " + name)
                else:
                    panes[0]._pending_rename = name

    rename_tab = rename_window

    def set_auto_rename(self, sess: Session, value=None):
        win = sess.active_window
        if win:
            win.auto_rename = (not win.auto_rename) if value is None else bool(value)

    def _fg_command(self, pane):
        """패널의 포그라운드 명령 이름(자동 탭이름·ssh/원격 감지용).

        POSIX: PTY master fd 의 포그라운드 프로세스 그룹을 `tcgetpgrp`+`ps` 로 구한다.
        Windows(ConPTY, #7): 포그라운드 pgrp 개념이 없어 셸 자손 프로세스 트리에서 가장
        깊은 자손을 추정한다(`proc.foreground_command(pane.child_pid)`) — idle 이면 셸
        이름, ssh/python 등을 띄우면 그 이름. 실패 시 None(고정 탭이름 폴백).

        과거엔 fd 만 받아 Windows 를 무조건 None 으로 폴백했으나, child_pid 기반으로
        Windows 자동 이름·원격 감지를 지원하도록 pane 을 받는다."""
        if pane is None or getattr(pane, "content", None) is not None:
            return None             # 콘텐츠 패널은 프로세스가 없다(pytmux-742)
        if pty_backend.IS_WINDOWS:
            # host 모드(Windows 기본)에선 child_pid=-1 이라 pty 프록시의 실제 셸 pid 로
            # 폴백한다(_pane_shell_pid) — 안 그러면 fg 명령을 못 구해 자동 탭이름·ssh
            # 감지·세션종료 토큰요약(_claude_really_exited)이 Windows host 에서 죽는다.
            return proc.foreground_command(self._pane_shell_pid(pane))
        fd = getattr(pane, "master_fd", -1)
        try:
            pgid = os.tcgetpgrp(fd)
        except OSError:
            return None
        try:
            out = subprocess.run(
                ["ps", "-o", "comm=", "-p", str(pgid)], capture_output=True,
                text=True, timeout=1, **proc.no_window_kwargs()).stdout.strip()
        except (subprocess.SubprocessError, OSError):
            # #28 좁힘: 프로세스 소멸·ps 부재·타임아웃 = 기대 가능한 실패(None
            # 폴백이 정답). 그 외 예외는 버그이므로 삼키지 않고 전파한다.
            return None
        if not out:
            return None
        name = os.path.basename(out.split()[0])
        return name[1:] if name.startswith("-") else name  # -zsh → zsh

    # fg 이름 캐시 수명. 사람이 명령을 바꾸는 주기보다 훨씬 짧고, 자동 탭이름 루프
    # (2초)보다는 짧아 그쪽이 캐시를 계속 덥혀 준다.
    _FG_TTL = 1.0

    def _fg_key(self, pane):
        return (self._pane_shell_pid(pane), pane.pty, pane.master_fd,
                getattr(pane, "_fg_generation", 0))

    def _fg_cache_entry(self, pane):
        key = getattr(pane, "_fg_cache_key", None)
        if key is not None and key != self._fg_key(pane):
            return 0.0, None
        return getattr(pane, "_fg_cache", (0.0, None))

    def _fg_command_cached(self, pane):
        return self._fg_cache_entry(pane)[1]

    def _fg_command_peek(self, pane):
        ts, val = self._fg_cache_entry(pane)
        if not ts or time.monotonic() - ts >= self._FG_TTL:
            self._queue_fg([pane])
        return val

    def _queue_fg(self, panes):
        """같은 루프 차례의 요청을 모으고 이미 조회 중인 패널은 그 작업을 기다린다."""
        tasks = set()
        now = time.monotonic()
        for pane in panes:
            ts, _ = self._fg_cache_entry(pane)
            if pane.content is not None or (ts and now - ts < self._FG_TTL):
                continue
            key = self._fg_key(pane)
            old_key, task = getattr(pane, "_fg_lookup", (None, None))
            if old_key != key or task is None or task.done():
                try:
                    asyncio.get_running_loop()
                except RuntimeError:
                    break
                batch = getattr(self, "_fg_batch", None)
                if batch is None:
                    targets = {}
                    task = self._spawn(self._fill_fg(targets), "foreground_names")
                    self._fg_batch = targets, task
                else:
                    targets, task = batch
                targets[pane] = key
                pane._fg_lookup = key, task
            tasks.add(task)
        return tasks

    async def _fill_fg(self, targets):
        self._fg_batch = None
        values = {}
        try:
            if pty_backend.IS_WINDOWS:
                names = await self._win_fg_names(key[0] for key in targets.values())
                values = {pane: names.get(key[0]) for pane, key in targets.items()}
            else:
                for pane in targets:
                    if not self.running:
                        break
                    values[pane] = await pty_backend.run_in_daemon(self._fg_command, pane)
        except Exception:
            self._log_error("foreground_names")
        finally:
            for pane, key in targets.items():
                # 못 구했어도 시각은 찍는다 — 안 찍으면 첫 이름을 기다리는 쪽(접속·트리)이
                # 끝없이 다시 묻는다. 이름은 셸에 붙은 값이라 패널이 탭을 옮겨도 그대로 쓴다.
                if key == self._fg_key(pane):
                    stale = self._fg_cache_entry(pane)[1]
                    pane._fg_cache = time.monotonic(), values.get(pane, stale)
                    pane._fg_cache_key = key
                if getattr(pane, "_fg_lookup", (None, None))[1] is asyncio.current_task():
                    del pane._fg_lookup

    async def _win_fg_names(self, pids):
        pids = {pid for pid in pids if pid > 0}
        if not pids:
            return {}
        # 겹쳐 들어온 표시 요청도 진행 중인 스냅샷을 함께 기다린다.
        snapshot = getattr(self, "_fg_snapshot", None)
        if snapshot is None or snapshot.done():
            snapshot = pty_backend.run_in_daemon(proc._win_proc_table)
            self._fg_snapshot = snapshot
        try:
            table = await asyncio.shield(snapshot)
        finally:
            if snapshot.done() and self._fg_snapshot is snapshot:
                self._fg_snapshot = None
        return await pty_backend.run_in_daemon(
            lambda: {pid: proc._win_foreground_command(pid, table) for pid in pids})

    async def _win_autorename(self):
        targets = [(sess, tab, pane, self._fg_key(pane))
                   for sess in self.sessions.values()
                   if any(c.session is sess for c in self.clients)
                   for tab in sess.tabs if tab.window.auto_rename
                   if (pane := tab.window.active_pane) is not None
                   and pane.content is None]
        names = await self._win_fg_names(key[0] for _, _, _, key in targets)
        changed = set()
        for sess, tab, pane, key in targets:
            if (not self.running or self.sessions.get(sess.name) is not sess or tab not in sess.tabs
                    or not tab.window.auto_rename or tab.window.active_pane is not pane
                    or self._fg_key(pane) != key
                    or not any(c.session is sess for c in self.clients)):
                continue
            cmd = names.get(key[0])
            pane._fg_cache = (time.monotonic(), cmd)
            pane._fg_cache_key = key
            if self._autorename_apply(sess, tab, pane, cmd):
                changed.add(sess)
        for sess in changed:
            self._broadcast_status(sess)

    async def _autorename_loop(self):
        while self.running:
            await asyncio.sleep(2.0)
            # 죽은 앱이 남긴 마우스 트래킹 회수(serverio._sweep_stale_mouse). 마우스
            # 이벤트를 기다리지 않고 걷어내야 그 패널의 휠 스크롤백도 곧 돌아온다.
            # 여기 편승 = 이미 도는 유일한 저빈도(2초) 패널 순회 루프이고, 검사는
            # 트래킹이 켜진 패널당 ioctl 1회라 `ps` 오프로드와 달리 루프를 안 막는다.
            self._sweep_stale_mouse()
            # 같은 규칙으로 죽은 앱이 남긴 kitty 키보드 플래그도(pytmux-785) — 안 걷으면 셸
            # 프롬프트에서 Ctrl+C 가 `CSI 99;5 u` 로 가 버린다. 플래그가 켜진 패널만 본다.
            self._sweep_stale_kbd()
            if pty_backend.IS_WINDOWS:
                await self._win_autorename()
                continue
            for sess in list(self.sessions.values()):
                clients = [c for c in self.clients if c.session is sess]
                if not clients:
                    continue
                changed = False
                for tab in list(sess.tabs):       # M-2: await 중 tabs 변경 대비 스냅샷
                    win = tab.window
                    ap = win.active_pane
                    if not getattr(win, "auto_rename", False) or not ap:
                        continue
                    # P8: _fg_command 는 동기 `ps`/tcgetpgrp(POSIX) 호출이라 이벤트
                    # 루프를 막는다(2초마다 auto_rename 탭마다). 읽기전용 OS 호출이라
                    # 스레드 안전 → executor 로 오프로드해 루프 응답성을 지킨다(_fg_command
                    # 자체는 동기 유지 — 다른 동기 호출부 영향 없음).
                    key = self._fg_key(ap)
                    cmd = await pty_backend.run_in_daemon(self._fg_command, ap)
                    if self._fg_key(ap) != key:
                        continue        # 기다리는 사이 셸이 다시 떴다 — 옛 셸의 이름이다
                    # 이미 executor 에서 정확한 값을 구했으니 표시용 캐시도 덥힌다 —
                    # 그만큼 _fg_command_cached 의 갱신 예약이 줄어든다(공짜).
                    ap._fg_cache = (time.monotonic(), cmd)
                    ap._fg_cache_key = key
                    if self._autorename_apply(sess, tab, ap, cmd):
                        changed = True
                if changed:
                    self._broadcast_status(sess)

    def _autorename_apply(self, sess, tab, ap, cmd) -> bool:
        """executor 로 얻은 fg 명령으로 탭 이름을 갱신할지 결정·적용(M-2). _fg_command
        executor await 가 read(active_pane)↔write(tab.name) 를 가르는 유일 지점이라,
        그 사이 kill_window/kill_pane 가 끼어들어 tab 이 세션에서 제거되거나 active_pane
        이 바뀌었으면 stale 이름을 쓰지 않는다. 변경했으면 True."""
        # TAB-1(재조사 2026-07-25): fg 이름은 **프로세스가 정하는 값**이라 신뢰할 수
        # 없다(argv[0] 에 ESC/CR 을 심을 수 있다) — 수동 리네임과 같은 세정을 태운다.
        cmd = self._sanitize_tab_name(cmd or "")
        if (cmd and cmd != tab.name and tab in sess.tabs and tab.window.auto_rename
                and tab.window.active_pane is ap):     # auto_rename: 그 사이 사람이 이름을 정했을 수 있다
            tab.name = cmd
            return True
        return False

    def _broadcast_status(self, sess: Session, *, full: bool = True):
        """세션의 모든 클라에 현재 status 를 방송한다. **반드시 per-client**
        (`_status_msg(sess, client=c)`)로 빌드해, 원격 탭을 보는 클라(remote_view)가
        `_remote_status_override`(원격 탭 active 보존·로컬 탭 비활성)를 받게 한다.
        client 없이 `_status_msg(sess)` 로 방송하면 로컬 active(=sess.active_index)가
        그대로 새어, 원격 탭을 보는 클라의 탭바가 로컬 탭으로 한 프레임 튀었다
        복귀한다(§10-F 원격 탭 활성 튐 — auto-rename 방송이 이 누락의 원인이었다)."""
        for c in self.clients:
            if c.session is sess:
                self._spawn(
                    self._send_to(c, self._status_msg(sess, full=full, client=c)),
                    "status_broadcast")

    def kill_window(self, sess: Session, *, tree: bool = False):
        """활성 탭을 닫는다. tree=True 는 close-tab(pytmux-722) — 셸 하나가 아니라 패널의
        앱·셸·손자 전부를 끝낸다(Windows = 패널 Job · POSIX = 셸 그룹 + 전경 작업 그룹).
        ⛔ ppid 트리 순회는 쓰지 않는다(PID 재사용 사고)."""
        win = sess.active_window
        if not win:
            return 0
        sessionrestore.forget(self, win.panes(), tabs=(sess.active_tab.wid,))
        shell_only = 0
        for p in win.panes():
            self._stop_pane_feed(p)     # 진행 중 드레인 취소
            if p.pty is not None:
                if tree and not _pty_tree_capable(p.pty):
                    # pytmux-727: 이 패널은 앱·손자까지 끝낼 길이 없다(옛 pty-host ·
                    # pywinpty · Job 배정 실패). 조용히 강등하지 않고 센다 → 알림.
                    shell_only += 1
                if self._close_local_pty(p.pty, terminate=True, tree=tree):
                    p.pty = None
                else:
                    if tree and hasattr(p.pty, "kill_tree"):
                        p.pty.kill_tree()   # host 프록시 = signal tree · POSIX = 그룹 둘 SIGHUP
                    p.pty.terminate()       # SIGHUP
                    p.pty.stop_reader()
                    p.pty.close()
                    p.pty.reap(block=False)
        tab = sess.active_tab
        if tab in sess.tabs:
            sess.tabs.remove(tab)
        self._reindex(sess)
        self._prune_content_only(sess)
        if not sess.tabs:
            # 클라 재배정과 한 몸(_drop_session docstring: SESSION-DEATH).
            self._drop_session(sess)
        return shell_only

    kill_tab = kill_window

    def _on_host_tree_closed(self, pane_id, ok):
        """pty-host 의 `tree_closed`(pytmux-727 갈래 4) — 탭은 이미 사라졌으므로 결과가
        «셸만 끝났다»(ok=False)일 때만 붙은 클라 모두에게 알린다. ok=None(확인할 길
        없음 · 패널이 이미 없음)은 알리지 않는다 — 앞선 tree_capable 판정이 몫을 졌다."""
        if ok is not False:
            return
        msg = {
            "t": "notice", "sev": "warn",
            "key": "msg.close_tab_shell_only", "kw": {"n": 1},
            "text": "탭을 닫았지만 패널 1개는 셸만 끝냈습니다 — "
                    "그 안의 앱·자식 프로세스가 남았을 수 있습니다",
        }
        for c in list(getattr(self, "clients", ())):
            self._spawn(self._send_to(c, msg), "tree_closed_notice")

    def close_window(self, sess: Session) -> int:
        """close-tab(pytmux-722) — 탭 안에서 앱이 돌고 있어도 그 앱·셸까지 끝내고 닫는다.
        돌려주는 값 = 셸만 끝낸 패널 수(pytmux-727 · tree 를 못 거는 패널)."""
        return self.kill_window(sess, tree=True)

    def rename_session(self, sess: Session, name: str):
        if not name or name == sess.name or name in self.sessions:
            return
        del self.sessions[sess.name]
        sess.name = name
        self.sessions[name] = sess

    def _destroy_pane_proc(self, pane: Pane):
        """패널의 PTY/자식 프로세스를 정리한다(트리 조작 없음)."""
        self._stop_pane_feed(pane)      # 진행 중 드레인 취소
        # (REC 캡처 파일 핸들을 닫던 `_close_capfile` 은 pytmux-930 에서 출력 캡처와 함께 걷었다.)
        if pane.pty is not None:
            if self._close_local_pty(pane.pty, terminate=True):
                pane.pty = None
            else:
                pane.pty.terminate()        # SIGHUP
                pane.pty.stop_reader()
                pane.pty.close()
                pane.pty.reap(block=False)

    def _drop_session(self, sess: Session) -> None:
        """세션을 레지스트리에서 지우고 **그 세션을 보던 클라를 전부 재배정**한다.

        재배정은 `del self.sessions[...]` 과 **한 몸**이어야 한다(검수 2026-07-17
        SESSION-DEATH). 종전엔 세션 삭제가 세 곳이었는데 재배정은 `kill_session`
        에만 있었다:
          · `_remove_pane_from_tree`(마지막 패널 exit → 탭 0개) — 재배정 0곳
          · `kill_window`(마지막 탭 kill) — 재배정 0곳
          · `_cmd_kill_window` — **요청 클라만** 구제(다른 뷰어는 방치)
        그래서 세션이 **2개 이상**일 때(=`_notify_no_sessions` 도 안 뜬다) 클라의
        `c.session` 이 삭제된 Session 객체를 가리킨 채 남았다. 그 세션은 이미
        `self.sessions` 에 없어 flush 루프가 순회하지 않고, `_send_full` 은
        `active_window is None`(tabs 빈) → `_layout_msg` None → **조용히 return**.
        결과: 클라가 `bye` 도 오류도 프레임도 없이 **영구 동결**, 프로세스 강제
        종료만이 탈출구였다. 재배정을 삭제 지점으로 끌어올려 구조적으로 막는다."""
        # 팝업은 트리 바깥에 있어 마지막 탭을 닫을 때의 PTY 정리 루프를 거치지 않는다.
        popup = getattr(sess, "popup", None)
        pane = popup.get("pane") if popup else None
        if pane is not None:
            if isinstance(pane.pty, pty_backend.PendingPty):
                sess.popup = None
                pane.pty.close()
            elif self._close_local_pty(pane.pty, terminate=True):
                sess.popup = None
                pane.pty = None
        self.sessions.pop(sess.name, None)
        for c in self.clients:
            if c.session is sess:
                c.session = next(iter(self.sessions.values()), None)

    def kill_session(self, name: str):
        s = self.sessions.get(name)
        if not s:
            return
        sessionrestore.forget(self, (p for tab in s.tabs for p in tab.window.panes()), session=name)
        for tab in s.tabs:
            for p in tab.window.panes():
                self._destroy_pane_proc(p)
        self._drop_session(s)

    def switch_session(self, client: "ClientConn", name: str) -> bool:
        target = self.sessions.get(name)
        if target:
            client.session = target
            return True
        return False

    def select_pane_dir(self, sess: Session, direction: str):
        win = sess.active_window
        if not win:
            return
        cur = win.active_pane
        cx = cur.rect[0] + cur.rect[2] / 2
        cy = cur.rect[1] + cur.rect[3] / 2
        best, best_d = None, None
        for p in win.panes():
            if p is cur:
                continue
            px = p.rect[0] + p.rect[2] / 2
            py = p.rect[1] + p.rect[3] / 2
            if direction == "left" and px >= cx:
                continue
            if direction == "right" and px <= cx:
                continue
            if direction == "up" and py >= cy:
                continue
            if direction == "down" and py <= cy:
                continue
            d = abs(px - cx) + abs(py - cy)
            if best_d is None or d < best_d:
                best, best_d = p, d
        if best:
            win.active_pane = best

    def last_pane(self, sess: Session):
        win = sess.active_window
        if win:
            win.toggle_last_pane()

    def set_sync(self, sess: Session, value=None):
        win = sess.active_window
        if not win:
            return
        win.sync = (not win.sync) if value is None else bool(value)

    def set_pane_title(self, sess: Session, title: str):
        win = sess.active_window
        if win and win.active_pane:
            win.active_pane.title = title

    def set_border_status(self, sess: Session, value=None):
        win = sess.active_window
        if not win:
            return
        win.border_status = (not win.border_status) if value is None else bool(value)
