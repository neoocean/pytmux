"""레이아웃/재개상태/슬롯/옵션 영속(직렬화·저장·복원)과 서버 재시작(execv) 서버
로직 믹스인. `server.Server` 가 상속한다(§10 LLM 친화 리팩토링). 동작 불변 — self.*
상태와 Server 의 다른 메서드(spawn_pane·_unique_name·_all_panes 등)를 그대로 참조."""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import time

from . import content as _content
from .claude import sessionrestore
from . import featurecalls_life, ipc, proc, ptyhostmgr, pty_backend, version
from .model import Pane, Session, Split, Tab, Window
from .protocol import MIN_H, MIN_W, write_msg
from .ptyhostclient import _RemotePtyProcess

# Windows 리드로우 넛지에서 늘린 크기를 유지하는 시간(초).
_WIN_NUDGE_GAP = 0.15
# pytmux-552: 즉시 원복은 쓰레기 5행이 남고 20~500ms 뒤 원복은 0행이었다.
# 탭 전환은 실측 범위 안의 50ms를 써서 +1행이 유지되는 시간을 줄인다.
_WIN_SWITCH_NUDGE_GAP = 0.05


#: 앞 주인에게 「물러나라」고 부탁할 때의 recv 시한(초).
#: 이 자리는 bind **앞**이라 시한이 없으면 답 못 하는 상대에게 영원히 매달린다
#: (검수 2026-09-05 S-1). 왕복 실측은 0.00~0.02s 이고 attach 예산은 4.0s 다.
_EVICT_ASK_TIMEOUT = 2.0

#: 게시 파일 지키기(pytmux-543)의 주기(초). macOS `tmp_cleaner` 는 접근·수정·변경
#: 시각이 **모두** 3일(하루 단위 내림이라 실제로는 4일째 0시) 넘은 `/tmp` 의 일반 파일을
#: 지우고, Linux `systemd-tmpfiles` 는 기본 10일이다. 30분이면 어느 쪽에도 한참 못 미친다.
_ENDPOINT_KEEP_INTERVAL = 30 * 60
#: 인증 실패가 부르는 자가 점검의 최소 간격(초) — 같은 순간의 재시도 폭주가 점검을
#: 겹쳐 띄우지 않게. attach 의 자가 복구 대기 예산(`launcher._HEAL_WAIT_POLLS`)보다 짧다.
_ENDPOINT_HEAL_MIN_GAP = 1.0
#: 토큰이 어긋나 보일 때 다시 보기 전의 숨 고르기(초). 새 주인은 `write_token` → bind →
#: `os.replace` 차례로 엔드포인트를 가져가므로, 그 사이에 본 «어긋남»은 내 것이 아니다.
_ENDPOINT_RECHECK_DELAY = 0.3

# ── 플러그인 끄기 → 개별 옵션 이관 (pytmux-801 · 플러그인 제거 S02 · 요구 R5·R4) ──
#
# 플러그인 관리 팝업으로 끄던 «부르지 않아도 도는 동작» 을, 팝업이 사라진 뒤(S03)에도
# 끈 채로 두기 위해 그 기능의 **개별 옵션**을 한 번 꺼 둔다. 결정 D2: 상시 동작만 이관하고,
# Claude 연동 통째 끄기 옵션은 두지 않는다 — claude-code 는 패널에 무언가를 **써 넣는**
# 개입 넷만 끈다(스캔·상태줄은 남는다). 불러야 뜨는 기능(ncd·clock …)은 이관할 것이
# 없다 — S03 뒤로 명령이 다시 보이는 것은 릴리스 노트(S20) 몫이다.
#
# 값의 자리: 코어 키는 opts 최상위, 플러그인 소유 키는 `plugin_opts` 밑(그 플러그인의
# server_opts_init 이 거기를 먼저 읽는다).
#
# 표에 없는 이름은 이관하지 않고 «이관함» 목록에도 안 올린다 — 표에 한 줄을 더하면 그
# 이름은 다음 기동에 그때 이관된다(목록이 이름별이라서). 슬라이스 2 가 claude-prompt-history
# (고정 바 `prompt_history_bar`)를 더했다 — 그래서 슬라이스 1 판으로 이미 한 번 기동한 사용자도
# 이 이름은 다음 기동에 이관된다.
DISABLED_PLUGIN_MIGRATION = {
    "claude-exit-bang": {"exit_bang": False},
    "claude-prompt-history": {"prompt_history_bar": False},
    # ("claude-name-sync" — 자동 통일 `namesync_auto` 끄기 — 은 pytmux-1056 에서 이름 동기화와
    #  함께 걷었다. 기능이 없으니 끌 것도 없다 · 그 이름은 이제 이관하지 않고 «이관함» 목록에도
    #  안 오른다.)
    "ime-indicator": {"plugin_opts": {"ime_show": False}},
    "blocks": {"plugin_opts": {"shell_integration": False}},
    # ("rec" — 출력 캡처 `capture` 끄기 — 은 pytmux-930 에서 REC 와 함께 걷었다. 캡처가 없으니
    #  이관할 값도 없다 · 그 이름은 이제 이관하지 않고 «이관함» 목록에도 안 오른다.)
    # (claude_auto_retry·auto_token_on_exit 는 pytmux-882 에서 그 기능과 함께 걷었다 — 이관할
    #  자리가 없다.)
    "claude-code": {"plugin_opts": {"claude_auto_yes": False,
                                    "claude_auto_redraw": "off"}},
}

#: opts.json 에서 «이미 이관한 플러그인 이름» 을 적는 키.
MIGRATED_KEY = "disabled_plugins_migrated"


def _pixels(p, cols: int, rows: int) -> tuple:
    """넛지·복원 ``set_winsize`` 에 덧붙일 픽셀 인자 — 셀 크기를 아는 패널만 ``(pixels,)``.

    ⛔ 빼먹으면 넛지 한 번에 ``TIOCSWINSZ`` 의 픽셀 칸이 0 으로 돌아간다(pytmux-793 S2) —
    hello 직후의 `_induce_redraw_all` 이 바로 그 자리라 GUI 가 붙자마자 지워진다. 모르면 빈
    튜플이라 종전 두 인자 호출 그대로다(가짜 pty 도 두 인자만 받는다)."""
    fn = getattr(p, "winsize_pixels", None)
    pix = fn(cols, rows) if fn is not None else None
    return (pix,) if pix else ()


def migrate_disabled_plugins(opts: dict) -> bool:
    """`opts`(읽어 온 opts.json dict)를 제자리에서 이관한다. 바뀐 것이 있으면 True.

    **멱등**: 이관한 이름은 `MIGRATED_KEY` 에 남고 다시는 손대지 않는다 — 사용자가 그 뒤
    개별 옵션으로 다시 켠 값을 두 번째 기동이 덮지 않는다. `disabled_plugins` 는 읽기만
    한다 — 이 함수가 그 키의 유일한 독자다(S03 부터 저장은 그 키를 떨군다)."""
    disabled = opts.get("disabled_plugins")
    if not isinstance(disabled, (list, tuple)):
        return False
    done = opts.get(MIGRATED_KEY)
    done = [str(x) for x in done] if isinstance(done, (list, tuple)) else []
    changed = False
    for name in sorted({str(x) for x in disabled}):
        spec = DISABLED_PLUGIN_MIGRATION.get(name)
        if spec is None or name in done:
            continue
        for k, v in spec.items():
            if k == "plugin_opts":
                po = opts.get("plugin_opts")
                if not isinstance(po, dict):
                    po = opts["plugin_opts"] = {}
                po.update(v)
            else:
                opts[k] = v
        done.append(name)
        changed = True
    if changed:
        opts[MIGRATED_KEY] = sorted(done)
    return changed


class ServerPersistMixin:
    # ---- 레이아웃 영속(저장/복원) ----
    @property
    def layout_path(self):
        return os.path.join(os.path.dirname(ipc.state_base(self.sock_path)) or "/tmp",
                            "layout.json")

    def _serialize_node(self, node):
        if isinstance(node, Split):
            return {"type": "split", "orient": node.orient, "ratio": node.ratio,
                    "a": self._serialize_node(node.a),
                    "b": self._serialize_node(node.b)}
        d = {"type": "pane", "title": node.title}
        if getattr(node, "content", None) is not None:
            d["content"] = self._content_spec(node)
        return d

    # ---- 콘텐츠 패널 영속(pytmux-747 · 시나리오 `pytmux/info-tab-scenario-2026-12-05` §S9) ----
    # 콘텐츠 패널은 셸이 아니라 `{kind, args}` 만 적는다. 복원은 **spawn 없이** 같은 모형으로
    # 다시 세운다(폴백 글을 다시 붓는다). 모르는 kind(그 기능이 사라진 판으로 재시작)는 None —
    # 호출부가 그 탭만 조용히 버린다.
    @staticmethod
    def _content_spec(pane) -> dict:
        c = pane.content or {}
        args = c.get("args")
        return {"kind": c.get("kind"), "args": dict(args) if isinstance(args, dict) else {}}

    def _build_content_pane(self, content, cols, rows, title=None):
        """저장된 `{kind, args}` 로 콘텐츠 패널을 세운다. 모양 위반·모르는 kind 면 None.
        파일은 신뢰 경계다(변조·구판) — kind 는 `content.get` 이 모양 규칙까지 본다."""
        if not isinstance(content, dict):
            return None
        kind = content.get("kind")
        prov = _content.get(kind)
        if prov is None:
            return None
        args = content.get("args")
        if isinstance(args, dict):
            try:
                if len(json.dumps(args)) > self._CONTENT_ARGS_MAX:
                    args = {}
            except (TypeError, ValueError):
                args = {}
        else:
            args = {}
        pane = Pane.content_pane(max(MIN_W, cols), max(MIN_H, rows), kind, args,
                                 vt_parser=getattr(self, "vt_parser", "native"))
        pane.title = (title if isinstance(title, str) and title
                      else str(getattr(prov, "title", kind)))
        self._content_feed_fallback(pane)
        return pane

    def _build_node(self, spec, cols, rows):
        if spec.get("type") == "split":
            a = self._build_node(spec["a"], cols, rows)
            b = self._build_node(spec["b"], cols, rows)
            if a is None:                    # 모르는 kind 의 콘텐츠 리프 — 접는다
                return b
            if b is None:
                return a
            return Split(spec.get("orient", "lr"), a, b, spec.get("ratio", 0.5))
        if "content" in spec:
            return self._build_content_pane(spec["content"], cols, rows,
                                            spec.get("title"))
        p = self.spawn_pane(cols, rows)
        p.title = spec.get("title", "shell")
        return p

    def save_layout(self, path=None):
        path = path or self.layout_path
        data = {"sessions": [
            {"name": s.name, "windows": [
                {"name": t.name, "root": self._serialize_node(t.window.root),
                 "pinned": getattr(t, "pinned", False)}
                for t in s.tabs]}
            for s in self.sessions.values()]}
        try:
            with ipc.private_atomic(path) as f:  # 0600(F5) + 원자적 교체(M5)
                json.dump(data, f)
            return True
        except OSError:
            return False

    def restore_layout(self, path=None):
        path = path or self.layout_path
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return False
        for ss in data.get("sessions", []):
            tabs = []
            for wspec in ss.get("windows", []):
                root = self._build_node(wspec["root"], 80, 24)
                if root is None:             # 모르는 콘텐츠 kind — 그 탭만 버린다
                    continue
                w = Window(root)
                w._active = root if isinstance(root, Pane) else root.first_pane()
                w._fix_parents(root, None)
                if self._window_has_content(w):
                    w.auto_rename = False    # 이름은 kind 가 정한다
                # index 는 위치값 — 버린 탭이 있어도 0,1,2… 연속(restore_resume_state 와 같다)
                tab = Tab(len(tabs), wspec.get("name", "win"), w)
                tab.pinned = bool(wspec.get("pinned", False))   # 항목7
                tabs.append(tab)
            if not tabs or all(self._tab_content_kind(t) for t in tabs):
                continue                     # 콘텐츠 탭만 남은 세션은 세우지 않는다(§3.3 수명)
            # Session.restored 가 popup 등 휘발성 속성을 빠짐없이 채운다(§10 — 과거
            # popup 누락으로 복원 세션 attach 가 전부 깨졌다).
            sess = Session.restored(self._unique_name(ss.get("name")), tabs)
            self._normalize_pins(sess)        # 핀 불변식 강제(구버전=전부 비고정)
            self.sessions[sess.name] = sess
        return True

    # ---- 작업 보존 재시작(re-exec) 상태 직렬화/복원 — docs/internal/RESTART_SCENARIO.md ----
    @property
    def resume_state_path(self) -> str:
        """재시작 보존 상태 파일. save_layout(구조만)과 달리 살아 있는 셸의 PTY
        식별자(child_pid·master_fd 번호)·패널 상태·화면 스냅샷까지 담는다."""
        return ipc.state_base(self.sock_path) + ".resume.json"

    def _all_panes(self):
        for sess in self.sessions.values():
            for tab in sess.tabs:
                for p in tab.window.panes():
                    yield p

    def _serialize_resume_node(self, node, gfx_budget=None):
        if isinstance(node, Split):
            return {"type": "split", "orient": node.orient, "ratio": node.ratio,
                    "a": self._serialize_resume_node(node.a, gfx_budget),
                    "b": self._serialize_resume_node(node.b, gfx_budget)}
        if getattr(node, "content", None) is not None:
            # 콘텐츠 패널: fd·pid 가 없다 — export_state 대신 `{kind,args}` 만(복원은 spawn 없이).
            return {"type": "pane", "content": self._content_spec(node),
                    "title": node.title, "cols": node.cols, "rows": node.rows}
        return {"type": "pane", "pane": node.export_state(gfx_budget=gfx_budget)}

    def _serialize_resume_window(self, w: Window, gfx_budget=None) -> dict:
        # 활성 패널 식별: host 모드면 host_pane_id(child_pid 는 -1), 아니면 child_pid.
        ap = w.active_pane
        active_pid = (ap.host_pane_id if (ap and ap.host_pane_id is not None)
                      else (ap.child_pid if ap else None))
        return {"root": self._serialize_resume_node(w.root, gfx_budget),
                "active_pid": active_pid,
                "zoomed": w.zoomed, "border_status": w.border_status,
                "sync": w.sync, "auto_rename": w.auto_rename,
                "layout_idx": w.layout_idx}

    def _resume_payload(self) -> dict:
        """re-exec 복원용 상태 페이로드(트리·패널·창 메타)를 만든다. save_resume_state
        와 restart_check(드라이런)이 공유한다.

        kitty 그림(pytmux-793 S3)은 **서버 전체가 한 예산**(``kittygfx.PERSIST_MAX_BYTES``)을
        나눠 쓴다 — 패널 차례(세션·탭·트리 순)로 채우고 넘치는 그림은 싣지 않는다(재시작 뒤
        사라진다 · 결정 근거 = ``kittygfx`` 머리말 §재시작 영속). 그림 없는 패널은 키가 없다."""
        from .kittygfx import PERSIST_MAX_BYTES
        gfx_budget = [PERSIST_MAX_BYTES]
        return {"version": 1, "sessions": [
            {"name": s.name, "active_index": s.active_index,
             "last_index": s.last_index,
             "tabs": [{"index": t.index, "name": t.name,
                       "window": self._serialize_resume_window(t.window, gfx_budget),
                       "monitor_activity": t.monitor_activity,
                       "monitor_bell": t.monitor_bell,
                       "monitor_claude": t.monitor_claude,
                       "pinned": getattr(t, "pinned", False)}
                      for t in s.tabs]}
            for s in self.sessions.values()],
            # §1.7 Stage 3: 원격 링크 spec — 새 이미지가 remote_restore_links 로
            # 재연결한다(ssh 파이프는 CLOEXEC 라 execv 를 살아남지 못함). §12 ① 원격
            # 탭 핀(pinned_windows)·단일-탭 분리(detached_windows)는 런타임 set 이라
            # 재연결만으론 유실 → spec 에 실어 remote_restore_links 가 새 링크에
            # 복원한다(값이 있을 때만 키 추가). detached_windows 는 상류 안정 window
            # id(wid, 구버전 상류는 index 폴백)로 키잉해 우리 서버 재시작(업스트림 불변)을
            # 그대로 살아남는다.
            #
            # **상류가 그 사이 재시작하면** 그 키들은 무의미해진다 — wid 가 1..N 으로
            # 재발급되기 때문이다(model._win_seq 는 영속되지 않는다). 종전 주석은 그때
            # "잊혀 다시 나타난다(안전한 저하)"라고 적었는데 **거짓이었다**: 새 wid 가
            # 하필 옛 키와 최대로 겹쳐, 실증 결과 사용자가 핀한 T2 대신 **T3 가 핀**됐다
            # (검수 2026-07-17 F-1). 그래서 상류 인스턴스의 `boot_id` 를 **함께 저장**해
            # 복원 시 링크에 latch 한다 — 부팅 후 첫 status 의 boot_id 가 다르면
            # "상류가 재시작했다"를 알아채고 sticky 를 명시적으로 리셋한다.
            "remotes": [({**link.spec,
                          **({"boot_id": link.boot_id}
                             if getattr(link, "boot_id", None) else {}),
                          **({"pinned_windows": sorted(link.pinned_windows)}
                             if getattr(link, "pinned_windows", None) else {}),
                          **({"detached_windows": sorted(link.detached_windows)}
                             if getattr(link, "detached_windows", None) else {})})
                        for link in getattr(self, "_remotes", {}).values()
                        if getattr(link, "spec", None)]}

    def save_resume_state(self, path: str | None = None) -> bool:
        """현재 트리·패널 상태(살아 있는 셸 PTY 포함)를 상태 파일에 직렬화한다.
        re-exec 직전에 호출되며, 새 이미지가 restore_resume_state 로 복원한다."""
        path = path or self.resume_state_path
        data = self._resume_payload()
        try:
            with ipc.private_atomic(path) as f:  # 0600(F5) + 원자적 교체(M5)
                json.dump(data, f)
            return True
        except OSError:
            return False

    def _release_master_cloexec(self):
        """re-exec 직전(ⓐ): 넘길 모든 패널 master fd 의 CLOEXEC 를 해제해 execv 가
        fd 를 닫아 셸을 죽이지 않게 한다. 새 이미지가 채택 직후 다시 건다(ⓓ/adopt).
        평상시엔 절대 풀지 않는다(§6 불변식)."""
        try:
            import fcntl
        except ImportError:
            return
        for p in self._all_panes():
            if p.master_fd is not None and p.master_fd >= 0:
                try:
                    flags = fcntl.fcntl(p.master_fd, fcntl.F_GETFD)
                    fcntl.fcntl(p.master_fd, fcntl.F_SETFD,
                                flags & ~fcntl.FD_CLOEXEC)
                except OSError:
                    pass

    def _rearm_master_cloexec(self):
        """execv 실패 폴백(ⓐ 되돌리기): _release_master_cloexec 로 풀었던 master fd
        의 CLOEXEC 를 다시 건다. 안 걸면, 종료 직전(shutdown 의 0.2s 창)에 떠 있는
        subprocess(예: p4 버전 프로브)가 이 fd 를 상속해 PTY master 를 계속 붙들어,
        서버가 죽어도 셸이 SIGHUP 을 못 받고 고아가 되며 fd 가 샌다(§5.6).
        평상시 불변식(master fd 는 CLOEXEC) 복귀."""
        try:
            import fcntl
        except ImportError:
            return
        for p in self._all_panes():
            if p.master_fd is not None and p.master_fd >= 0:
                try:
                    flags = fcntl.fcntl(p.master_fd, fcntl.F_GETFD)
                    fcntl.fcntl(p.master_fd, fcntl.F_SETFD,
                                flags | fcntl.FD_CLOEXEC)
                except OSError:
                    pass

    # ---- 엔드포인트 주인 한 명 지키기(pytmux/pytmux-435) --------------------
    #
    # 한 엔드포인트에는 서버가 **하나**다. 그런데 종전에는 그 불변식을 **아무도 지키지
    # 않았다**: 새 서버는 소켓 이름을 `os.replace` 로(TCP 면 포트파일을 덮어써서)
    # 가져가고, 앞 주인에게는 알리지 않았다. 앞엣것은 도달 불가가 된 소켓을 쥔 채
    # liveness·프레임·그림자 `/usage` 프로브 루프를 **계속 돌았다**.
    #
    # 그 값은 실측으로 나왔다(2026-09-02 · 이슈 본문): 한 엔드포인트에 서버 넷
    # (36일·17일·5.8일·13분), RSS 172MB/누적 CPU 622분짜리 하나, 토큰 DB 에 오프셋이
    # 다른 600초 프로브 계열이 겹쳐 찍힘, 그리고 옛 코드를 쥔 프로세스라 그 사이에 나간
    # 고침(pytmux-414)이 **한 번도 적용되지 않음**.
    #
    # ⛔ 이름으로 죽이지 않는다(루트 CLAUDE.md 의 그 규율). 겨냥은 **이 엔드포인트의
    #    pid 파일이 지목한 pid 하나**뿐이고, 그마저도 먼저 «말로» 부탁한다.

    def _publish_server_pid(self) -> None:
        """listen 이 선 뒤 내 pid 를 엔드포인트에 게시한다(다음 주인이 나를 찾는 주소).

        ⚠ **bind 뒤에** 부른다 — 앞서 쓰면 bind 가 실패한 프로세스의 pid 가 남아,
        다음 주인이 «엉뚱한 살아 있는 프로세스»를 앞 주인으로 지목한다.
        """
        try:
            with ipc.private_atomic(ipc.server_pidfile(self.sock_path)) as f:
                f.write(f"{os.getpid()}\n")
        except OSError:
            self._log_error("publish_server_pid")

    # ---- 게시 파일 지키기(pytmux/pytmux-543) --------------------------------
    #
    # 서버는 토큰·pid 파일을 **기동 때 한 번** 쓰고 다시 보지 않았다. 그런데 그 파일들은
    # `/tmp/pytmux-<uid>/` 의 **일반 파일**이라 OS 정리 작업의 대상이다 — macOS 15 의
    # `com.apple.tmp_cleaner`(매일 0시)가 `find /tmp -type f -atime +3 -mtime +3 -ctime +3
    # -delete` 를 돈다. 소켓은 `-type f` 가 아니라 살아남는다. 그래서 며칠 붙어 쓰던
    # 서버는 **소켓은 살아 있는데 토큰이 없는** 상태가 된다.
    #
    # 실측(2026-10-02 · playground): 09-27 09:25 에 뜬 서버의 토큰·pid 파일이 10-02 0시에
    # 지워졌고(같은 디렉터리의 `sshwrap.tok`·`autossh` 가 같은 규칙으로 지워졌다가 00:36
    # 에 다시 생긴 것이 증거), 08:08 ssh attach 가 `auth_failed` 를 받아 「좀비」로 보고
    # **새 서버로 교체**했다. 옛 서버는 경로 없는 소켓을 쥔 채 탭의 앱들을 계속 돌렸고,
    # pid 파일도 없어 새 주인의 거두기(pytmux-435)조차 닿지 않았다.
    #
    # ⇒ 엔드포인트를 **아직 쥐고 있는** 서버가 자기 게시 파일을 지킨다: 시각을 새로
    #   고치고(정리 작업의 나이 조건을 끊는다), 없거나 다르면 메모리의 값으로 다시 쓴다.
    # ⛔ 엔드포인트를 뺏긴 서버는 **아무것도 안 쓴다** — 새 주인의 토큰을 덮으면 그
    #   주인에게 붙던 모든 클라가 `auth_failed` 로 끊긴다.

    def _endpoint_still_mine(self) -> bool:
        """지금 이 엔드포인트에 답하는 것이 나인가(unix=소켓 inode · TCP=포트파일)."""
        if ipc.is_tcp(self.sock_path):
            try:
                kind = ipc.parse_endpoint(self.resolved_endpoint)
            except (TypeError, ValueError):
                return False
            if kind[0] != "tcp":
                return False
            return ipc._read_portfile(ipc.portfile_for(self.sock_path)) == kind[2]
        if self._sock_ino is None:
            return False
        try:
            return os.stat(self.sock_path).st_ino == self._sock_ino
        except OSError:
            return False

    def _endpoint_touch_paths(self) -> list:
        """시각을 새로 고칠 게시 파일들 — 토큰 · pid · 소켓(TCP 면 포트파일) · ssh 래퍼."""
        paths = [ipc.token_path(self.sock_path), ipc.server_pidfile(self.sock_path)]
        paths.append(ipc.portfile_for(self.sock_path) if ipc.is_tcp(self.sock_path)
                     else self.sock_path)
        state_dir = ipc.default_state_dir()
        paths.append(os.path.join(state_dir, "sshwrap.tok"))
        wd = os.path.join(state_dir, "sshwrap")
        with contextlib.suppress(OSError):
            paths.extend(os.path.join(wd, n) for n in sorted(os.listdir(wd)))
        return paths

    def _keep_sshwrap_token(self) -> bool:
        """`sshwrap.tok` 이 지워졌으면 **패널들이 이미 가진 값**으로 되살린다(돌려준 값 =
        다시 썼나).

        지워진 뒤 다음 패널 기동이 `sshwrap.load_or_create_token` 으로 **새 값**을 만들면,
        그 뒤 패널과 서버 캐시(`_sshwrap_tok`)가 어긋나 ssh 중첩 자동 승격의 출처 검증이
        조용히 실패한다(같은 실측에서 00:36 에 새 값이 생겼다). 캐시가 아직 없으면 지금
        파일에서 채운다 — 파일이 있는 동안 채워 두어야 지워졌을 때 되살릴 값이 있다."""
        from . import sshwrap
        tok = getattr(self, "_sshwrap_tok", None)
        path = os.path.join(ipc.default_state_dir(), "sshwrap.tok")
        if tok is None:
            if os.path.exists(path):
                self._sshwrap_token()          # 캐시를 파일 값으로 채운다
            return False
        if not tok or os.path.exists(path):
            return False
        with ipc.private_atomic(path) as f:
            f.write(tok)
        sshwrap.ensure_wrapper_dir(ipc.default_state_dir())
        return True

    async def _keep_endpoint_files(self, why: str = "periodic") -> str:
        """게시 파일을 지킨다(위 절). 진단용 낱말을 돌려준다 — `"no-token"`(인증을 안
        쓰는 서버) · `"not-mine"`(엔드포인트를 뺏겼다 — 아무것도 안 썼다) · `"kept"`
        (시각만 새로 고쳤다) · `"republished:<무엇>"`(다시 썼다)."""
        if getattr(self, "auth_token", None) is None:
            return "no-token"
        if not self._endpoint_still_mine():
            return "not-mine"
        fixed = []
        if ipc.read_token(self.sock_path) != self.auth_token:
            await asyncio.sleep(_ENDPOINT_RECHECK_DELAY)
            if not self._endpoint_still_mine():
                return "not-mine"
            if ipc.read_token(self.sock_path) != self.auth_token:
                try:
                    # Windows 는 디렉터리가 검증되지 않았으면 icacls 를 다시 띄운다
                    # (pytmux-719) — 루프를 막지 않게 작업 스레드에서 쓴다.
                    if ipc.IS_WINDOWS:
                        await asyncio.to_thread(
                            ipc.write_token, self.sock_path, self.auth_token)
                    else:
                        ipc.write_token(self.sock_path, self.auth_token)
                    fixed.append("token")
                except OSError:
                    self._log_error("endpoint_keeper_token")
        if ipc.read_server_pid(self.sock_path) != os.getpid():
            self._publish_server_pid()
            fixed.append("pid")
        try:
            if self._keep_sshwrap_token():
                fixed.append("sshwrap.tok")
        except OSError:
            self._log_error("endpoint_keeper_sshwrap")
        for path in self._endpoint_touch_paths():
            with contextlib.suppress(OSError):
                os.utime(path)                 # atime·mtime = 지금 (ctime 은 덤으로)
        if fixed:
            self._log_error(
                "endpoint_keeper",
                f"{why}: 사라졌거나 달라진 게시 파일을 다시 썼다 — {', '.join(fixed)}")
            return "republished:" + ",".join(fixed)
        return "kept"

    async def _endpoint_keeper_loop(self):
        """[`_keep_endpoint_files`] 를 주기적으로 돈다(serve 가 띄운다)."""
        while self.running:
            await asyncio.sleep(_ENDPOINT_KEEP_INTERVAL)
            try:
                await self._keep_endpoint_files("periodic")
            except Exception:
                self._log_error("endpoint_keeper")

    def _heal_endpoint_soon(self, why: str) -> None:
        """인증 실패가 부르는 자가 점검(빈도 제한). 토큰 파일이 정리 작업에 지워졌을
        뿐인 서버라면 이 한 번으로 같은 토큰이 다시 게시되고, 재시도하는 클라가 붙는다
        — attach 는 그 사이를 기다린다(`launcher.existing_server_usable`)."""
        now = time.monotonic()
        if now - getattr(self, "_endpoint_heal_ts", float("-inf")) \
                < _ENDPOINT_HEAL_MIN_GAP:
            return
        self._endpoint_heal_ts = now
        self._spawn(self._keep_endpoint_files(why), "endpoint_heal")

    # 거두기는 **두 걸음**이고, 그 사이에 bind 가 들어간다. 왜 가르나 —
    #
    # ⑴ **부탁은 bind 앞이어야** 한다. `kill-server` 제어 요청은 «지금 그 엔드포인트에
    #    답하는 자»에게 간다. 내가 먼저 bind 하면 그 요청은 **나 자신**에게 가고 앞
    #    주인은 도달 불가인 채 영생한다(이 이슈의 그 상태다).
    # ⑵ **기다리기는 bind 뒤여야** 한다. 실측(2026-09-02 · 이 Windows 상자 3회)으로
    #    질서 있는 종료는 **2.33s · 3.72s · 2.86s** 가 걸린다(pty-host·ConPTY 정리).
    #    그런데 attach 쪽 기동 예산은 `launcher.wait_server_authed` 의
    #    `polls=200 · interval=0.02` = **4.0초**다. bind 앞에서 그만큼 기다리면 첫
    #    attach 가 「서버 기동 실패」로 오판된다 — 이 저장소가 이미 그 부류로 한 번
    #    물렸다(부팅 8s vs 예산 4s). ⇒ 앞걸음은 **부탁만**(왕복 실측 0.00~0.02s)
    #    하고, 죽는 것을 지켜보는 일은 listen 이 선 뒤 백그라운드로 넘긴다.

    def _evict_previous_owner(self) -> str:
        """[bind **앞**] 앞 주인에게 물러나라고 **부탁만** 한다(≈20ms).

        돌려주는 값은 진단용 낱말이다 — `"none"`(아무도 없었다) · `"self"`(execv
        재시작이라 그 pid 가 나다) · `"stale"`(pid 파일만 남았다) · `"asked"`(살아
        있는 앞 주인에게 부탁했다). 마지막 경우에만 `self._evict_pid` 가 선다 —
        [`_finish_eviction`] 이 그것을 받아 끝을 본다.

        ⛔ **먼저 «말로»** 한다. 그 길만이 앞 주인이 질서 있게 내려가는 길이다(패널
        셸에 SIGHUP · pty-host 회수 · 캡처 파일 닫기 — `shutdown()` 이 하는 것들).
        pid 로 먼저 쏘면 그 정리가 통째로 안 돌아 고아 셸과 고아 host 가 남는다 —
        이 이슈가 잰 서버 셋이 7~8월의 고아 `/bin/zsh` 를 물고 있던 그 모양이다.
        """
        self._evict_pid = None
        pid = ipc.read_server_pid(self.sock_path)
        if pid is None:
            return "none"
        if pid == os.getpid():
            # execv 재시작(§5.6)은 pid 를 유지한다 — 앞 주인이 곧 나다.
            return "self"
        if not proc.is_alive(pid):
            return "stale"
        if proc.IS_WINDOWS:
            self._evict_identity = proc.win_process_identity(pid)
        # ⚠ `launcher` 는 **함수 안에서** 문다 — 모듈 머리에서 물면 서버 쪽 모듈이
        # CLI 진입 모듈을 거쳐 가는 고리가 생긴다(그 모듈은 반대로 서버를 지연
        # import 하는 쪽이다).
        # ⛔ **시한을 준다**(검수 2026-09-05 S-1). 이 자리는 bind **앞**이라, 답이 없는
        # 상대에게 무한정 매달리면 새 서버가 listen 도 못 선다 — 그리고 답을 못 하는
        # 상대야말로 이 거두기가 겨눈 부류다(pytmux-435 의 「RSS 172MB·무응답」).
        # 값 2.0s 는 주석의 왕복 실측(0.00~0.02s)의 100배이자, attach 예산 4.0초의
        # 절반이다 — 정상 응답자를 시한으로 놓칠 여지가 없고, 무응답자에게 예산을
        # 통째로 내주지도 않는다.
        asked = False
        with contextlib.suppress(Exception):
            from .launcher import control_request
            asked = bool(control_request(
                self.sock_path, {"t": "kill-server", "reason": "evict-previous-owner"},
                timeout=_EVICT_ASK_TIMEOUT))
        self._evict_pid = pid
        self._evict_asked = asked
        self._log_error(
            "evict_previous_owner",
            f"앞 서버 pid={pid} 에게 물러나라고 부탁했다(응답={asked}) — "
            f"listen 뒤에 실제로 죽는지 지켜본다")
        return "asked"

    async def _finish_eviction(self, *, grace: float = 8.0) -> str:
        """[listen **뒤**] 부탁받은 앞 주인이 정말 죽었나 보고, 안 죽으면 pid 로 쏜다.

        `"gone"`(물러났다) · `"killed"`(확인 사살했다) · `"alive"`(그래도 살아 있다 —
        권한 없음 등) · `"nobody"`(부탁한 상대가 없었다) · `"unverified"`(안 물러났지만
        **우리 것임을 확인 못 해** 쏘지 않았다)를 돌려준다.

        예산 8초는 위 실측(2.33~3.72s)의 두 배쯤이다. ⑶ 이 필요한 이유는 이 이슈가
        잡은 서버가 **응답을 안 하는** 부류였다는 것이다 — RSS 172MB·누적 CPU 622분
        으로 도는 중이었고, 그런 상대에게는 부탁이 닿아도 소화되지 않는다.

        ⛔ `proc.terminate` 를 **안 쓴다**: 그것은 POSIX 에서 `killpg(getpgid(pid))`,
          곧 **프로세스 그룹**을 쏜다. pid 파일이 낡아 pid 가 재사용됐거나 데몬화되지
          않은 서버(테스트·전경 실행)를 가리키면 그 그룹에 **부르는 쪽이 들어 있을 수
          있다** — 2026-07-26 에 그 부류로 러너와 부모 셸까지 죽인 사고가 있었다
          (`pty_backend._signal_group`). 여기서는 언제나 **pid 하나**만 겨냥한다.
        """
        pid = getattr(self, "_evict_pid", None)
        if not pid:
            return "nobody"
        self._evict_pid = None
        deadline = time.monotonic() + max(0.0, grace)
        while time.monotonic() < deadline:
            alive = (await asyncio.to_thread(proc.is_alive, pid) if proc.IS_WINDOWS
                     else proc.is_alive(pid))
            if not alive:
                self._log_error("evict_previous_owner",
                                f"앞 서버 pid={pid} 가 질서 있게 물러났다")
                return "gone"
            # ⚠ `time.sleep` 이 아니다 — 이 자리는 **이벤트 루프 안**이고, 서버는
            #   단일 스레드다. 동기 대기를 걸면 그 8초 동안 클라 프레임이 멎는다.
            await asyncio.sleep(0.1)
        # ⛔ **쏘기 전에 정체를 본다**(검수 2026-09-05 S-2). 여태 가드는
        # `pid == os.getpid()` 하나뿐이었다 — pid 파일이 크래시·SIGKILL·재부팅으로
        # 안 지워진 뒤 그 번호가 재사용되면(`proc.is_alive` 는 EPERM 도 True 다) 8초
        # 뒤에 **같은 사용자의 무관한 프로세스**를 죽인다. 「이름으로 안 죽인다」는
        # 지켰지만 「pid 만으로 죽인다」의 전제(= pid 파일은 살아 있는 pytmux 다)를
        # 아무도 안 봤다.
        #
        # 근거는 둘 중 하나면 된다:
        #   ⓐ 그 상대가 **우리 프로토콜로 답했다**(`asked`) — 이 엔드포인트에
        #      `kill-server` 를 소화한 자는 pytmux 서버뿐이다.
        #   ⓑ 명령줄에 `pytmux` 가 있다.
        # 둘 다 아니면(모르면 포함) **안 쏜다** — 앞 서버 하나가 더 사는 것보다 남의
        # 프로세스를 죽이는 쪽이 훨씬 비싸다. 그 상태는 로그에 남고, pytmux-435 의
        # 「쌓인다」는 다음 기동의 `stale` 갈래가 결국 거둔다.
        ours = True if getattr(self, "_evict_asked", False) \
            else await self._evict_target_is_ours(pid)
        if ours is not True:
            self._log_error(
                "evict_previous_owner",
                f"앞 서버 pid={pid} 가 안 물러났지만 «우리 것»임을 확인 못 했다"
                f"(확인={ours!r}) — 쏘지 않는다(pid 재사용일 수 있다)")
            return "unverified"
        if proc.IS_WINDOWS:
            identity = getattr(self, "_evict_identity", None)
            if not proc.win_terminate_matching(pid, identity):
                if not proc.is_alive(pid):
                    return "gone"
                current = proc.win_process_identity(pid)
                return "unverified" if current != identity else "alive"
        else:
            self._kill_pid_only(pid)
        gone = not proc.is_alive(pid)
        self._log_error(
            "evict_previous_owner",
            f"앞 서버 pid={pid} 가 부탁에 안 물러나 pid 로 내렸다(죽었나={gone})")
        return "killed" if gone else "alive"

    async def _evict_target_is_ours(self, pid: int):
        """그 pid 가 **pytmux 프로세스**인가 — `True`/`False`/`None`(모른다).

        `proc.command_line` 이 명령줄을 못 읽으면 `None` 이고, 부르는 쪽은 그것을
        「확인 못 했다」로 받아 안 쏜다. exe 이름이 아니라 **명령줄**을 보는 이유는
        Windows 서버가 `pythonw.exe` 로 뜨기 때문이다 — 우리 것이라는 표시는 인자에
        있다(`… pytmux.py server …`).

        조회는 executor 로 돌린다 — POSIX 는 `ps` 한 번(10ms 안)이지만 Windows 는
        CIM 조회라 수백 ms 고, 이 자리는 **이벤트 루프 안**이다."""
        try:
            loop = asyncio.get_running_loop()
            cmd = await loop.run_in_executor(None, proc.command_line, pid)
        except Exception:
            return None
        if not cmd:
            return None
        return "pytmux" in cmd.lower()

    @staticmethod
    def _kill_pid_only(pid: int) -> None:
        """그 **pid 하나**를 강제 종료한다(그룹·자식 트리 금지 — 위 ⛔ 참조)."""
        if pid <= 0:
            return
        if pty_backend.IS_WINDOWS:
            # `/T`(자식 트리)를 안 붙인다 — 위 ⑶ 의 사유.
            with contextlib.suppress(Exception):
                import subprocess
                subprocess.run(["taskkill", "/PID", str(pid), "/F"],
                               capture_output=True, timeout=10.0,
                               **proc.no_window_kwargs())
            return
        import signal as _signal
        with contextlib.suppress(OSError, ProcessLookupError):
            os.kill(pid, _signal.SIGKILL)

    def _cleanup_endpoint_files(self, *, owned_only: bool = False):
        """listen 엔드포인트의 영속 파일(unix 소켓·포트파일·토큰)을 정리한다.

        호출처 ①(execv 실패 폴백, owned_only=False): _notify_no_sessions 가 거는
        0.2s 지연 shutdown 만 믿으면, 그 창에 새 서버 기동이 아직 살아 있는(=곧
        죽을) 소켓에 probe 성공해 좀비로 붙는다(§5.6 stale-소켓 차단). ②(진짜 종료
        shutdown, owned_only=True): TCP(Windows) stale 포트파일이 남으면 다음 기동의
        probe/인증 폴이 **죽은 루프백 포트 connect 로 폴마다 타임아웃**을 태워(RST
        즉답 없음 — ipc._LOOPBACK_CONNECT_TIMEOUT 주석) 첫 attach 가 "서버 기동
        실패"로 오판된다(완전 재시작 후 한 번 실패, 2026-07-10). best-effort — 새
        서버가 어차피 다시 게시한다.

        owned_only=True 는 포트파일/토큰이 **내 것일 때만**(내 확정 포트·내 토큰과
        내용 일치, 또는 파싱 불가 쓰레기) 지운다 — 좀비 교체 후 낡은 서버의 지연
        shutdown 이 새 서버가 방금 게시한 파일을 지워 다음 attach 를 중복 spawn 으로
        내몰지 않게(reconnect-storm stepdown 등)."""
        my_port = None
        try:
            kind = ipc.parse_endpoint(self.resolved_endpoint)
            if kind[0] == "tcp":
                my_port = kind[2]
        except ValueError:
            pass

        def _readable(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    return f.read().strip()
            except OSError:
                return None

        paths = []
        pf = ipc.portfile_for(self.sock_path)
        if not owned_only or not ipc.is_tcp(self.sock_path):
            paths.append(pf)               # unix 모드 포트파일은 흔적일 뿐 — 무조건
        else:
            body = _readable(pf)
            if body is not None:
                try:
                    owned = (int(body) == my_port)
                except ValueError:
                    owned = True           # 쓰레기 내용 = 어차피 유해한 stale
                if owned:
                    paths.append(pf)
        # 내 pid 파일(pytmux-435). owned_only 면 **내 pid 일 때만** 지운다 — 좀비의
        # 지연 shutdown 이 새 주인이 방금 게시한 pid 를 지우면, 그 다음 주인은 앞
        # 주인을 못 찾아 이 이슈가 통째로 되돌아온다.
        pidf = ipc.server_pidfile(self.sock_path)
        if not owned_only or ipc.read_server_pid(self.sock_path) == os.getpid():
            paths.append(pidf)
        tp = ipc.token_path(self.sock_path)
        if not owned_only:
            paths.append(tp)
        else:
            body = _readable(tp)
            if body is not None and self.auth_token is not None \
                    and body == self.auth_token:
                paths.append(tp)
        sock_deferred = False
        if not ipc.is_tcp(self.sock_path):
            # AF_UNIX 소켓 파일. owned_only 면 **내가 bind 한 그 소켓일 때만** 지운다
            # (_unlink_sock_if_mine). 종전엔 무조건 unlink 라, 경쟁에서 물러나는
            # 서버(reconnect storm stepdown)가 **살아있는 승자의 소켓을 지워** 승자를
            # 도달 불가로 만들었다(PTYHOST_ORPHAN_2026-07-24 §3 E3-3 실측).
            if owned_only:
                sock_deferred = True
            else:
                paths.append(self.sock_path)
        for path in paths:
            try:
                if path and os.path.exists(path):
                    os.unlink(path)
            except OSError:
                pass
        if sock_deferred:
            self._unlink_sock_if_mine()

    def _close_resume_subtree(self, node) -> None:
        """복원 중 부분 생성된 서브트리의 패널 pty/리더를 닫는다(M4: 형제 노드 빌드
        실패로 이 노드가 통째 스킵될 때 이미 채택된 master fd/리더가 누수되는 것 방지)."""
        stack = [node]
        while stack:
            n = stack.pop()
            if isinstance(n, Split):
                stack.append(n.a)
                stack.append(n.b)
            elif isinstance(n, Pane) and n.pty is not None:
                with contextlib.suppress(Exception):
                    n.pty.stop_reader()
                with contextlib.suppress(Exception):
                    n.pty.close()

    def _build_resume_node(self, spec):
        if spec.get("type") == "split":
            a = self._build_resume_node(spec["a"])
            try:
                b = self._build_resume_node(spec["b"])
            except BaseException:
                # M4: a 는 이미 master fd 채택/리더 부착 완료 — b 빌드 실패 시 상위
                # except 가 이 노드를 통째 스킵하므로 여기서 a 의 자원을 회수하고 재전파.
                self._close_resume_subtree(a)
                raise
            # pytmux-663: 살릴 수 없는 리프(None)는 접고 살아 있는 형제를 남긴다.
            # 종전에는 리프 하나의 실패가 예외로 올라가 **탭 전체**를 버렸고, 이미
            # 채택한 형제의 close() 가 host 의 실제 패널까지 닫았다.
            if a is None:
                return b
            if b is None:
                return a
            return Split(spec.get("orient", "lr"), a, b, spec.get("ratio", 0.5))
        if "content" in spec and "pane" not in spec:
            # 콘텐츠 패널(pytmux-747): spawn·fd 채택 없이 다시 세운다. 모르는 kind 는 None 으로
            # 접는다(pytmux-663 의 «살릴 수 없는 리프» 경로 — 그 탭만 조용히 빠진다).
            cols, rows = spec.get("cols"), spec.get("rows")
            cols = cols if isinstance(cols, int) and not isinstance(cols, bool) else 80
            rows = rows if isinstance(rows, int) and not isinstance(rows, bool) else 24
            return self._build_content_pane(spec["content"], cols, rows,
                                            spec.get("title"))
        ps = spec["pane"]
        cols, rows = max(MIN_W, ps["cols"]), max(MIN_H, ps["rows"])
        # host 모드(옵션 C) reattach: execv/fd 채택 대신, host 가 재시작을 살아남겨 살려 둔
        # 원격 PTY 에 host_pane_id 로 재바인딩한다. serve() 가 미리 조회한 생존 패널 집합
        # (_host_resume_alive)에 있을 때만 — 갭 중 죽은 패널은 None(=접힘)으로 돌려준다.
        hpid = ps.get("host_pane_id")
        if hpid is not None:
            if (self._pty_host is None
                    or hpid not in getattr(self, "_host_resume_alive", set())):
                self._log_error(
                    "resume_pane_unavailable",
                    f"host pane {hpid} not in the live host pane list", exc=False)
                return None
            proc = self._pty_host.make_pane(hpid, cols, rows)
            pane = Pane(-1, -1, cols, rows,
                        vt_parser=getattr(self, "vt_parser", "native"),
                        history_limit=getattr(self, "history_limit", None))
            # 셸 통합(OSC 133/7) 관찰자. 플러그인이 없으면 훅이 무동작이다.
            pane.osc_handler = featurecalls_life.pane_osc
            pane.host_pane_id = hpid
            pane.pty = proc
            pane.import_state(ps)
            self._attach_reader(pane)              # client.register → host 라이브 재개
            self._pane_seq = max(self._pane_seq, hpid)  # 이후 새 spawn id 충돌 방지
            return pane
        # S4: 상태파일이 변조됐을 때 임의 fd/pid 로 ioctl·killpg 하는 confused-deputy 를
        # 막는 의미검증(파일은 0600 이지만 심층방어). master_fd 는 실제 상속된 **열린
        # PTY master(char device)** 여야 하고 child_pid 는 양의 정수여야 한다. 위배 시
        # ValueError → 상위 except 가 이 노드를 건너뛴다(레거시 -1 sentinel 도 여기서 탈락).
        mfd, cpid = ps.get("master_fd"), ps.get("child_pid")
        if (isinstance(mfd, bool) or not isinstance(mfd, int) or mfd < 0
                or isinstance(cpid, bool) or not isinstance(cpid, int) or cpid <= 0):
            raise ValueError(f"resume 노드 fd/pid 형식 오류: fd={mfd!r} pid={cpid!r}")
        try:
            import stat as _stat
            if not _stat.S_ISCHR(os.fstat(mfd).st_mode):
                raise ValueError(f"resume master_fd={mfd} 가 PTY(char device) 아님")
        except OSError:
            raise ValueError(f"resume master_fd={mfd} 가 열린 fd 아님")
        # 상속된 master fd 를 fork 없이 다시 채택한다(PID 그대로 → reap/killpg 유효).
        proc = pty_backend.adopt(mfd, cpid, cols=cols, rows=rows)
        try:
            fd = proc.fileno() if hasattr(proc, "fileno") else ps["master_fd"]
            # 작업 보존 재시작으로 복원되는 패널도 현재 opts 의 VT 파서 백엔드를 따른다
            # (spawn_pane 과 동일 — 그러지 않으면 재시작 후 기존 패널만 pyte 로 남는다).
            pane = Pane(ps["child_pid"], fd, cols, rows,
                        vt_parser=getattr(self, "vt_parser", "native"),
                        history_limit=getattr(self, "history_limit", None))
            # 셸 통합(OSC 133/7) 관찰자. 플러그인이 없으면 훅이 무동작이다.
            pane.osc_handler = featurecalls_life.pane_osc
            pane.pty = proc
            pane.import_state(ps)
            self._attach_reader(pane)
            return pane
        except BaseException:
            # M4: 채택 후 패널 구성/리더 부착이 실패하면 채택한 master fd 를 닫는다.
            with contextlib.suppress(Exception):
                proc.close()
            raise

    def restore_resume_state(self, path: str | None = None) -> bool:
        """save_resume_state 가 만든 상태 파일에서 세션·탭·트리를 복원하고, 상속된
        PTY master fd 를 채택해 살아 있는 셸에 다시 연결한다. re-exec 후 새 서버
        이미지의 부트 경로에서 호출. docs/internal/RESTART_SCENARIO.md ⓓ."""
        path = path or self.resume_state_path
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return False
        if data.get("version") != 1:
            return False
        # §1.7 Stage 3: 원격 링크 spec 보관 — serve() 가 루프 가동 후
        # remote_restore_links 로 재연결한다(여기선 루프가 아직 없을 수 있음).
        self._remote_resume = data.get("remotes", [])
        for ss in data.get("sessions", []):
            tabs = []
            kept = {}              # 저장 시 탭 위치 → 복원된 위치(버린 탭 때문에 밀린다)
            for orig_i, wt in enumerate(ss.get("tabs", [])):
                wspec = wt["window"]
                try:
                    root = self._build_resume_node(wspec["root"])
                except (KeyError, OSError, ValueError, TypeError):
                    # S4: 변조/구버전 상태 노드 스킵. TypeError 추가(M4) — 타입 오류
                    # (예: cols 가 문자열)가 복원 전체를 크래시→세션 전손시키던 것 차단.
                    continue
                if root is None:            # pytmux-663: 살아 있는 리프가 하나도 없는 탭
                    continue
                w = Window(root)
                w._fix_parents(root, None)
                apid = wspec.get("active_pid")
                ap = next((p for p in w.panes()
                           if (p.host_pane_id if p.host_pane_id is not None
                               else p.child_pid) == apid), None)
                w._active = ap or (root if isinstance(root, Pane)
                                   else root.first_pane())
                w.zoomed = wspec.get("zoomed", False)
                w.border_status = wspec.get("border_status", False)
                w.sync = wspec.get("sync", False)
                w.auto_rename = wspec.get("auto_rename", True)
                w.layout_idx = wspec.get("layout_idx", 0)
                # index 는 안정 ID 가 아니라 위치값(클라/명령은 "index==연속 위치"를
                # 전제). 저장된 wt["index"] 를 그대로 쓰면, 위 build 실패로 일부 탭이
                # skip 됐을 때 불연속/구멍이 남고(예: [0,1] 중 0 실패→[1]만 복원),
                # 이후 new_window 의 idx=len(tabs) 가 기존 index 와 충돌해 중복 탭
                # ("2:win" 둘, 1번 접근 불가)이 생긴다. restore_snapshot 처럼 위치값
                # (len(tabs))으로 재부여해 항상 0,1,2… 연속을 보장한다.
                t = Tab(len(tabs), wt.get("name", "win"), w)
                t.monitor_activity = wt.get("monitor_activity", False)
                t.monitor_bell = wt.get("monitor_bell", True)
                t.monitor_claude = wt.get("monitor_claude", True)
                t.pinned = bool(wt.get("pinned", False))        # 항목7
                kept[orig_i] = len(tabs)
                tabs.append(t)
            if not tabs or all(self._tab_content_kind(t) for t in tabs):
                continue           # 콘텐츠 탭만 남은 세션은 세우지 않는다(§3.3 수명)
            # 활성·직전 탭은 저장 시 위치라, 앞선 탭이 버려졌으면 밀린 위치로 옮긴다
            # (버려진 탭 자신이면 범위 안으로 조인다).
            def _remap(v, kept=kept, n=len(tabs)):
                if isinstance(v, int) and not isinstance(v, bool) and v in kept:
                    return kept[v]
                return max(0, min(v if isinstance(v, int)
                                  and not isinstance(v, bool) else 0, n - 1))
            sess = Session.restored(
                self._unique_name(ss.get("name")), tabs,
                active_index=_remap(ss.get("active_index", 0)),
                last_index=_remap(ss.get("last_index", 0)))
            self._normalize_pins(sess)        # 핀 불변식 강제(구버전=전부 비고정)
            self.sessions[sess.name] = sess
        if self.sessions:
            # 재시작 복원 진단(RESTART_SCENARIO.md §주의①): SIGWINCH **직전**(복원된
            # 스냅샷) 프레임을 찍고, 0.6초 뒤(앱의 SIGWINCH repaint 가 가라앉은 뒤) 다시
            # 찍는다. 둘의 차이 = 그 repaint 가 한 일 — idle 메인화면 패널이 "내용
            # 있음→빔"이면 부분 repaint 가 복원 스냅샷을 지운 것(clobber, 시나리오 A),
            # 복원 시점부터 비어 있으면 스냅샷 자체가 빈 것(시나리오 B). 무게 무시(재시작
            # 시에만, 짧은 메타+스니펫 — resume.json 은 이미 전체 화면을 영속).
            self._write_restore_manifest("restored")
            self._induce_redraw_all()
            if self.loop is not None:
                self.loop.call_later(
                    0.6, lambda: self._write_restore_manifest("post_repaint"))
        return bool(self.sessions)

    def _write_restore_manifest(self, phase: str) -> None:
        """재시작 복원 진단 매니페스트 한 줄(phase=restored|post_repaint)을 패널별로
        `<state>.restartdbg.jsonl` 에 append 한다(best-effort, 절대 복원을 깨지 않음).
        각 패널: id·탭·alt·커서·치수·**비공백 행 수**·마지막 비공백 행 인덱스·상/하단
        텍스트 스니펫. 두 phase 의 비공백 행 수가 줄면(예 restored 18→post 1) 그 패널이
        repaint 에 지워진 것(재시작 후 빈 패널 증상). 파일은 마지막 ~80줄로 캡한다."""
        try:
            import json as _json
            import time as _time
            path = ipc.state_base(self.sock_path) + ".restartdbg.jsonl"
            rows = []
            for p in self._all_panes():
                scr = getattr(p, "_main", None)
                disp = list(getattr(scr, "display", []) or [])
                nonblank = [i for i, r in enumerate(disp) if r.strip()]
                cur = getattr(scr, "cursor", None)
                rows.append({
                    "pane": getattr(p, "id", None),
                    "alt": bool(getattr(p, "alt_active", False)),
                    "rows": getattr(p, "rows", None),
                    "cols": getattr(p, "cols", None),
                    "cursor": ({"x": cur.x, "y": cur.y,
                                "hidden": bool(cur.hidden)} if cur else None),
                    "nonblank_rows": len(nonblank),
                    "last_nonblank": (nonblank[-1] if nonblank else -1),
                    # 마우스 추적 모드 진단(restart-all 후 SGR 시퀀스가 프롬프트에
                    # 새어 텍스트로 입력되는 Windows 버그, HANDOFF §10-H). restored
                    # 와 post_repaint 의 mouse 값을 대조하면, 복원된 플래그가 앱의
                    # 실제 모드(재그리기 후 DECSET 재협상 결과)와 어긋나는지 보인다.
                    "mouse": getattr(p, "mouse_track", None),
                    "mouse_sgr": bool(getattr(p, "mouse_sgr", False)),
                    "top": (disp[0][:60] if disp else ""),
                    "bottom": (disp[nonblank[-1]][:60] if nonblank else ""),
                })
            line = _json.dumps({"ts": _time.time(), "phase": phase,
                                "panes": rows}, ensure_ascii=False)
            # 마지막 ~80줄만 보존(여러 번 재시작해도 무한 성장 방지).
            old = []
            try:
                with open(path, encoding="utf-8") as f:
                    old = f.read().splitlines()[-79:]
            except OSError:
                pass
            with ipc.private_atomic(path) as f:  # 0600(F5) + 원자교체 — 종전 open()
                f.write("\n".join(old + [line]) + "\n")   # 은 0644·비원자였다(L4)
        except Exception:
            pass

    def _induce_redraw_all(self):
        """재시작 복원 후 alt-screen TUI(vim/claude/htop 등)가 다시 그리도록 각 패널
        PTY 에 SIGWINCH 를 한 번 유발한다(docs/internal/RESTART_SCENARIO.md 주의 ① 대안 B).

        새 이미지의 pyte 는 메인 화면(직렬화한 스냅샷)에서 시작하지만, 살아 있는
        앱은 alt 화면 상태 그대로다. 재접속 크기가 이전과 같으면 resize 가 SIGWINCH
        를 안 보내 앱이 영영 다시 안 그린다. 그래서 크기를 한 칸 줄였다 되돌려
        커널이 SIGWINCH 를 보내게 강제한다(앱이 현재 화면을 전체 repaint → 스냅샷을
        덮어쓴다). winsize 만 건드리고 pyte/Pane 치수는 그대로 둔다."""
        for p in self._all_panes():
            self._nudge_winsize(p)

    def _switch_nudge_idle(self, p) -> bool:
        """탭 전환 넛지를 걸어도 **다시 그릴 것이 없는** 패널인가(pytmux-939).

        셸 프롬프트에 앉은 패널(cmd.exe·bash …)은 winsize 를 흔들어도 출력이 안 온다 — 실측
        (pytmux-710 코멘트 251353): pty-host · cmd.exe 40/40 회 넛지 뒤 0 바이트. 그러면 전환
        증거(`switch`)가 영영 안 와 GUI 는 120ms 폴백까지 붙잡는다. 그런 패널은 흔들지 않고
        `switch_redraw.idle` 로 밝혀, 기다릴 것이 없다는 것을 클라가 바로 알게 한다.

        ⛔ 깜빡임(pytmux-682)을 되살리지 않는 쪽으로만 기운다: 흔들지 않은 패널은 지우고-다시-
        그리기가 없으니 보일 중간 프레임이 없다. 판정이 틀려(셸로 읽었는데 앱이 돌았다) 잃는
        것은 그 탭 한 번의 674 정리뿐이다. 그래도 아래 셋은 셸 이름과 무관하게 흔든다 —
        alt-screen(앱이 화면을 쥐었다) · Claude 패널(스캔이 안다 · Windows 는 Claude 의 Bash
        도구가 띄운 bash 가 «최심 자손» 으로 잡힌다) · 이름을 아직 모르는 패널(캐시 없음).
        콘텐츠 패널(pytmux-742)은 프로세스가 없으니 그릴 것이 없다."""
        if getattr(p, "content", None) is not None:
            return True
        if getattr(p, "alt_active", False) or getattr(p, "_claude", None) is not None:
            return False
        return proc.is_shell_name(self._fg_command_peek(p))

    def _nudge_window_for_switch(self, win, switch_id=None, client=None):
        """전환할 탭의 패널을 흔든다 → **흔든** 패널 id 목록.

        전환 증거를 기다리는 판(`switch_id`)에서는 다시 그릴 것이 없는 패널을 건너뛴다
        (`_switch_nudge_idle` · pytmux-939) — 건너뛴 패널은 목록에 없고, 호출부가 그 차를
        `switch_redraw.idle` 로 싣는다. ⛔ 건너뛴 패널의 `_switch_wait` 는 건드리지 않는다 —
        앞 전환의 원복 타이머가 그 값으로 자기가 낡았는지 보므로, 지우면 원복이 안 돌아
        패널이 한 줄 큰 채로 남는다."""
        wait = (switch_id, client) if switch_id is not None else None
        nudged = []
        for p in win.panes():
            if wait is not None and self._switch_nudge_idle(p):
                continue
            if wait is not None:
                p._switch_wait = wait
                p._switch_arm = None
            self._nudge_winsize(p, win_gap=_WIN_SWITCH_NUDGE_GAP, switch_wait=wait)
            nudged.append(p.id)
        return nudged

    def _nudge_winsize(self, p, *, win_gap=_WIN_NUDGE_GAP, switch_wait=None) -> None:
        """패널 PTY 의 winsize 를 한 줄 줄였다 되돌려 앱이 화면 전체를 다시 그리게 한다.

        리드로우 유발(`_induce_redraw_all`·Claude 자동 완화 `_auto_redraw_pane`)의
        **한 자리**다. POSIX 는 종전대로 즉시 되돌린다(커널이 SIGWINCH 를 보낸다).

        ⛔ **Windows(ConPTY)는 즉시 되돌리면 무동작이다**(pytmux-552 실측): 앱(Claude
        Code)은 크기 변경 이벤트를 받은 뒤 콘솔 크기를 다시 읽는데, 그때는 이미 원래
        크기라 «안 바뀌었다»로 보고 다시 그리지 않는다. conhost 버퍼에 쓰레기 5행을 써
        넣고 재 보면 즉시 토글은 5행 그대로, 20~500ms 간격 토글은 0행(`ESC[2J` + 전체
        재그리기)이었다. 그래서 Windows 는 바꾼 뒤 `win_gap` 초 뒤에 되돌린다 —
        `call_later` 라 이벤트 루프를 막지 않는다. 되돌릴 때 치수는 **그 시점의**
        `p.rows`/`p.cols` 를 읽는다(그 사이 레이아웃이 바뀌었으면 새 크기로 맞는다).

        ☠ **Windows 는 «늘렸다» 되돌린다 — 줄이면 안 된다**(pytmux-553 · 2026-10-15 실측).
        conhost 는 높이를 줄일 때 커서를 뷰포트 안에 두려고 **맨 윗줄을 버리고**, 되돌려
        늘릴 때는 맨 아래에 빈 줄을 더한다 — 버퍼가 한 행 위로 밀린다. 앱이 그 사이에 다시
        그리면 덮이지만 안 그리면(리사이즈에 반응하지 않는 자식으로 재현) **밀린 채 남고**,
        앱의 차분 렌더는 묵은 칸을 건너뛰어 «한 줄씩 어긋남»이 된다 — `claude_auto_redraw
        = idle` 이면 턴마다 한 번 당기는 방아쇠였다. 늘리면 아래에 빈 줄이 붙고 되돌릴 때
        그 빈 줄만 빠져 **밀림이 없다**(같은 실측 · 간격 0 / 0.15초 둘 다). 늘린 동안의
        H+1 행 재도색이 H 행 모델의 맨 윗줄을 스크롤백으로 밀어 넣는 것은
        `history_hold_until` 로 막는다(넛지마다 중복 1줄이 쌓였다)."""
        pty = getattr(p, "pty", None)
        if pty is None:
            return
        loop = getattr(self, "loop", None)
        windows = pty_backend.IS_WINDOWS and loop is not None
        if windows:
            scr = getattr(p, "_main", None) or getattr(p, "screen", None)
            if scr is not None and hasattr(scr, "history_skip"):
                # 늘린 행 수(1)만큼만 버린다 — 시한은 재도색이 늦게 닿는 몫을 덮는 안전장치.
                scr.history_skip = 1
                scr.history_hold_until = time.monotonic() + win_gap + 1.0
        try:
            rows = p.rows + 1 if windows else max(1, p.rows - 1)
            pty.set_winsize(rows, p.cols, *_pixels(p, p.cols, rows))
        except OSError:
            return
        key = getattr(p, "pane_key", None)
        if windows:
            loop.call_later(win_gap, self._nudge_restore, p, pty, key, switch_wait)
        else:
            self._nudge_restore(p, pty, key, switch_wait)

    @staticmethod
    def _nudge_restore(p, original, key, wait) -> None:
        """Restore current dimensions, ignoring timers for replaced PTYs or switches."""
        pty = getattr(p, "pty", None)
        if pty is None:
            return
        if pty is not original:
            # A pending local PTY can finish opening during the nudge.
            if (not isinstance(original, pty_backend.PendingPty)
                    or key is None or getattr(p, "pane_key", None) != key):
                return
        if wait is not None and getattr(p, "_switch_wait", None) is not wait:
            return
        try:
            pix = _pixels(p, p.cols, p.rows)
            if wait is not None and isinstance(pty, _RemotePtyProcess):
                pty.set_winsize(p.rows, p.cols, *pix, switch=wait[0])
            elif pty.set_winsize(p.rows, p.cols, *pix) is not False and wait is not None:
                p._switch_arm = (*wait, p._rx_bytes)
        except OSError:
            pass

    def restart_server(self, relaunch_clients: bool = False) -> bool:
        """작업 보존 재시작(방식① 제자리 re-exec) — 셸/PTY 를 살린 채 서버 코드만
        새 이미지로 교체한다. docs/internal/RESTART_SCENARIO.md §3. POSIX 전용.

        ⓑ 상태 직렬화 → ⓔ 클라이언트 재접속 통지 → (call_later) ⓐ master fd
        CLOEXEC 해제 → ⓒ os.execv. PID 가 그대로라 자식 셸이 계속 자식으로 남고,
        상속된 master fd 가 PTY 를 살린다. 새 이미지는 --resume 로 채택 복원한다(ⓓ).

        relaunch_clients=True 면 재접속 통지에 relaunch 플래그를 실어, 연결된
        클라가 in-place 재접속 대신 **자신을 relaunch**(새 클라 코드로 재attach)
        하게 한다 — 외부 CLI `restart-all` 이 클라-측 :restart-all 과 같은 효과를
        내도록(클라가 로컬로 _relaunch_on_restart 를 세울 수 없는 외부 트리거 경로).

        host 모드(옵션 C·Windows 세션유지)면 execv 대신 _restart_server_host 로 분기한다
        (HPCON 비이관이라 제자리 교체 불가 → 후속 서버 프로세스 + host 재연결)."""
        if self._pty_host is not None and self.loop is not None:
            return self._restart_server_host(relaunch_clients)
        if pty_backend.IS_WINDOWS or self.loop is None:
            return False
        if not self.sessions:
            return False
        # 폭주 드레인 중이면 아직 pyte 에 안 먹인 _feedbuf 가 남아 있을 수 있다.
        # execv 로 프로세스 이미지가 바뀌면 그 바이트(파이썬 메모리)는 사라지므로,
        # 직렬화 전에 진행 중 드레인을 멈추고 남은 바이트를 동기로 마저 먹여 화면
        # 스냅샷(_export_screen)에 반영한다.
        for p in self._all_panes():
            buf = p._feedbuf
            self._stop_pane_feed(p)   # 태스크 취소 + _feedbuf 비움
            if buf:
                self._ingest_slice(p, buf)
        if not self.save_resume_state():
            return False
        self._save_opts()
        # ⓔ 재시작 통지: 클라이언트가 끊김을 종료가 아닌 재접속으로 다루게 한다.
        # relaunch_clients 면 클라가 in-place 재접속 대신 relaunch 하도록 플래그를 싣는다.
        note = {"t": "restarting"}
        if relaunch_clients:
            note["relaunch"] = True
        for c in list(self.clients):
            self._spawn(self._send_to(c, dict(note)), "persist_notice")
        # (비-PTY fd 정리 — REC 캡처 파일 닫기 — 는 pytmux-930 에서 출력 캡처와 함께 걷었다.
        #  master fd 는 보존.)
        argv = proc.server_argv(self.sock_path) + ["--resume",
                                                   self.resume_state_path]
        # write_msg 가 flush 될 짧은 틈을 준 뒤 execv(같은 이벤트 루프 틱이 아님).
        self.loop.call_later(0.1, self._do_execv, argv)
        return True

    def _restart_server_host(self, relaunch_clients: bool) -> bool:
        """host 모드 작업보존 재시작(옵션 C·Windows). execv 불가하므로:
        ⓑ resume 직렬화(host_pane_id 포함) → ⓔ 클라 재접속 통지 → 후속 서버 프로세스를
        detached 로 띄움(--resume) → 이 서버는 패널을 **terminate 하지 않고**(셸은 host
        소유·생존) 종료. 후속 서버가 같은 host 에 재연결해 host_pane_id 로 reattach 한다(P5a).

        후속 서버는 ephemeral 포트로 새로 listen 하고 portfile 을 덮으며, host(세션)는 별도
        프로세스라 이 서버의 종료에 영향받지 않는다. 끊긴 동안의 자식 출력은 host 가
        버퍼링했다가 후속 서버 재연결 시 flush 한다(갭 무손실)."""
        if not self.sessions:
            return False
        # 진행 중 드레인 마무리 — 직렬화 스냅샷 정합(POSIX 경로와 동일).
        for p in self._all_panes():
            buf = p._feedbuf
            self._stop_pane_feed(p)
            if buf:
                self._ingest_slice(p, buf)
        if not self.save_resume_state():
            return False
        self._save_opts()
        note = {"t": "restarting"}
        if relaunch_clients:
            note["relaunch"] = True
        for c in list(self.clients):
            self._spawn(self._send_to(c, dict(note)), "persist_notice")
        argv = proc.server_argv(self.sock_path) + ["--resume",
                                                   self.resume_state_path]
        proc.spawn_detached(argv)
        # write_msg flush 틈을 준 뒤 '패널 보존' 종료(terminate 금지!).
        self.loop.call_later(0.2, self._host_restart_exit)
        return True

    def _host_restart_exit(self) -> None:
        """host 모드 재시작 종료: 패널을 terminate 하지 않고(=host 소유 셸 보존) listen 만
        닫고 루프를 멈춘다. 일반 shutdown() 은 p.pty.terminate()로 자식을 죽여 host 세션을
        잃으므로 이 경로에선 절대 쓰면 안 된다. 원격 프록시 reader 만 떼고 host 연결을
        끊는다(host 는 미전송 출력을 버퍼링→후속 서버가 flush)."""
        sessionrestore.stopping(self, "preserve")
        self.running = False
        self.remote_shutdown()
        for p in self._all_panes():
            if p.pty is not None:
                try:
                    p.pty.stop_reader()           # 콜백만 해제(원격 = client.unregister)
                except Exception:
                    pass
        if self._pty_host is not None:
            # 연결만 닫는다(close_pane 아님!) — 패널은 host 가 계속 소유한다.
            self._spawn(self._pty_host.close(), "ptyhost_close")
        self._unlink_sock_if_mine()
        if self.loop:
            self.loop.stop()

    def _unlink_sock_if_mine(self) -> bool:
        """AF_UNIX 소켓 파일을 **아직 내 소켓일 때만** 지운다(지웠으면 True).

        후속/새 서버는 이 함수가 불리기 전에 이미 떠 있을 수 있고(`ipc.start_server` 가
        임시 경로에 bind 후 `os.replace` 로 같은 이름을 자기 소켓으로 교체), 그때 무조건
        unlink 하면 **살아있는 서버를 이름 없는 소켓으로 만들어 아무도 접속할 수 없게**
        만든다 — 실측(2026-07-24, host 모드 `restart-all` 직후): `pytmux ls` 가 "실행 중인
        서버 없음"이고 후속 서버는 `t.sock.<pid>.sock.tmp` 로만 열려 있었다. inode 로
        소유를 확인한다(_sock_ino 는 serve() 가 listen 직후 기록)."""
        if ipc.is_tcp(self.sock_path):
            return False
        try:
            if not os.path.exists(self.sock_path):
                return False
            if self._sock_ino is not None and \
                    os.stat(self.sock_path).st_ino != self._sock_ino:
                return False                   # 뒤에 뜬 서버의 소켓 — 보존
            os.unlink(self.sock_path)
            return True
        except OSError:
            return False

    def restart_check(self) -> dict:
        """restart-all **드라이런**: 실제 재시작 없이 작업 보존 재시작이 안전한지
        점검한 결과를 dict 로 돌려준다(restart-check 명령이 팝업으로 표시). 부작용
        없음 — 상태를 임시로 직렬화/역파싱만 하고 파일/프로세스는 안 건드린다.

        점검: ① re-exec 지원(POSIX·이벤트루프) ② 복원할 세션 존재 ③ 상태 직렬화
        round-trip(json dump→load→구조 검증) ④ 모든 패널이 살아있는 master fd 보유
        (상속해야 셸이 산다) ⑤ 실행 코드 버전(running) vs 디스크 버전(재시작이
        로드할 코드 — 다르면 '갱신됨'이지 위험은 아님)."""
        all_panes = list(self._all_panes())
        # 콘텐츠 패널(pytmux-747)은 셸이 아니라 «fd 없는 패널 = 실패» 로 세지 않는다 —
        # 살릴 PTY 가 없고 복원은 `{kind,args}` 로 다시 세운다.
        panes = [p for p in all_panes if getattr(p, "content", None) is None]
        n = len(panes)
        host_mode = self._pty_host is not None
        # 복원 가능한 패널: POSIX=살아있는 master fd, host 모드=host_pane_id 보유(원격 PTY).
        with_fd = sum(1 for p in panes
                      if (p.master_fd is not None and p.master_fd >= 0)
                      or (host_mode and p.host_pane_id is not None))
        serialize_ok, serialize_err = False, ""
        try:
            back = json.loads(json.dumps(self._resume_payload()))
            serialize_ok = (back.get("version") == 1
                            and isinstance(back.get("sessions"), list)
                            and len(back["sessions"]) == len(self.sessions))
        except (TypeError, ValueError) as e:
            serialize_err = str(e)
        return {
            # host 모드면 execv 없이 후속 서버 + host 재연결로 재시작 가능(옵션 C).
            "reexec_supported": (host_mode or
                                 (not pty_backend.IS_WINDOWS
                                  and self.loop is not None)),
            # §10-21ⓔ3: **이 서버가 어느 OS 인가**. 첫 점검 줄은 OS 마다 재는 것이
            # 다른데(POSIX=execv · Windows=pty-host 인수인계) 라벨이 늘 POSIX 를 적어,
            # Windows 사용자가 "못 하는 것이 정상인 조건"을 실패로 읽었다. 서버는
            # 원격일 수 있어 **클라의 OS 로 대신 못 판단한다** — 그래서 서버가 적는다.
            "server_os": "windows" if pty_backend.IS_WINDOWS else "posix",
            "host_mode": host_mode,
            # 재기동을 못 하는 Windows 서버라면 **왜** pty-host 를 못 쥐었나(pytmux-514).
            # 두 클라가 이 값을 그대로 보여 준다 — 기술 진단이라 번역하지 않는다.
            "host_fail": ((ptyhostmgr.last_failure(self.sock_path) or "")
                          if (pty_backend.IS_WINDOWS and not host_mode) else ""),
            "has_sessions": bool(self.sessions),
            "panes": n, "panes_with_fd": with_fd,
            "content_panes": len(all_panes) - n,
            "serialize_ok": serialize_ok, "serialize_err": serialize_err,
            "running_version": self._code_version,
            "disk_version": version.code_version(),
        }

    def _do_execv(self, argv):
        # ⓐ 넘길 master fd 의 CLOEXEC 를 execv 직전에만 해제(평상시 불변식 유지).
        self._release_master_cloexec()
        sessionrestore.stopping(self, "preserve")
        self.running = False
        try:
            os.execv(argv[0], argv)
        except OSError:
            # execv 실패(드묾): 채택 인수인계가 무산됐다. 깨끗한 종료로 폴백하되,
            # ① ⓐ 에서 푼 CLOEXEC 를 즉시 되걸어(평상시 불변식 복귀) 종료 직전 떠
            #    있는 subprocess 가 master fd 를 상속해 셸을 고아로 만들지 않게 하고,
            # ② listen 엔드포인트 파일(소켓·포트파일·토큰)을 즉시 정리해 새 서버
            #    기동이 stale 소켓에 붙는 좀비를 막는다(§5.6).
            self._log_error("execv")   # #28: 드문 실패의 진단 단서
            self._rearm_master_cloexec()
            self._cleanup_endpoint_files()
            # 셸은 SIGHUP 으로 정리된다(_notify_no_sessions → shutdown).
            self._notify_no_sessions()

    # ---- 탭(윈도우+패널) 레이아웃 슬롯: 이름으로 저장/불러오기 ----
    @property
    def slots_path(self):
        # 상태파일 접두 기준(unix=소켓 경로 그대로, tcp=상태 디렉터리/default)
        return ipc.state_base(self.sock_path) + ".slots.json"

    def _load_slots(self) -> dict:
        try:
            with open(self.slots_path, encoding="utf-8") as f:
                d = json.load(f)
                return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save_slots(self, slots: dict):
        try:
            with ipc.private_atomic(self.slots_path) as f:  # 0600(F5) + 원자교체(M5)
                json.dump(slots, f)
        except OSError:
            pass

    # ---- 서버 옵션 영속(opts.json) ----
    @property
    def opts_path(self) -> str:
        return ipc.state_base(self.sock_path) + ".opts.json"

    def _load_opts(self) -> dict:
        try:
            with open(self.opts_path, encoding="utf-8") as f:
                d = json.load(f)
                return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    # 영속되는 코어 옵션 속성 이름의 **단일 소스**(1-4). 종전엔 _save_opts 가 이 키들을
    # 손으로 다시 나열해 __init__ 로드와 이중관리였고, 한쪽만 빠뜨리면 사용자가 바꾼 값이
    # 저장 안 돼 다음 기동에 기본값으로 리셋되는 드리프트 버그가 났다(1-3 usage_refresh_sec).
    # 이제 save 는 이 튜플만 순회한다 — 여기에 추가하는 것이 곧 영속이다(load↔save 대칭은
    # test_server 의 라운드트립 테스트가 전 키에 대해 강제). 특수 처리가 필요한 키
    # (remote_allowed_hosts·plugin_opts)는 아래에서 명시적으로 다룬다.
    # Claude 전용 옵션(prompt_clear_message·claude_auto_yes 등)은 코어에서 제거됐다 —
    # claude-code 플러그인이 server_opts_serialize 로 plugin_opts 밑에 영속한다(아래
    # data["plugin_opts"]). 코어는 그 키들의 의미를 모른다(delete-to-disable).
    _PERSISTED_OPT_KEYS = (
        "single_border", "win_mouse_motion", "coalesce_repaints",
        "nest_auto_attach", "vt_parser",
        "window_size", "exit_empty", "history_limit", "exit_bang",
        "prompt_history_bar", "claude_restore",
    )

    def _save_opts(self):
        try:
            with ipc.private_atomic(self.opts_path) as f:   # 0600(F5) + 원자교체(M5)
                # `disabled_plugins` 는 더 쓰지 않는다(pytmux-802 S03 — 플러그인 단위 끄기
                # 제거). 옛 파일에 있던 값은 기동 때 개별 옵션으로 이관됐고 여기서 떨어진다.
                data = {}
                # S02 이관 기록(pytmux-801) — 한 번 이관한 이름을 다시 이관하지 않게.
                migrated = getattr(self, "_migrated_disabled_plugins", None)
                if migrated:
                    data[MIGRATED_KEY] = list(migrated)
                for k in self._PERSISTED_OPT_KEYS:      # 단일 소스에서 자동 미러
                    data[k] = getattr(self, k)
                # 리스트 값은 방어적 복사(외부에서 opts dict 를 재사용해도 안전).
                data["remote_allowed_hosts"] = list(
                    getattr(self, "remote_allowed_hosts", []))
                # 플러그인 소유 설정(S5 토큰 모듈화 T3): claude-code 가 돌려준 설정
                # (claude_auto_yes 등)을 plugin_opts 네임스페이스에 불투명하게 저장한다
                # (코어는 키 의미 모름). 디렉토리 삭제 시 {} → 설정이 사라진다.
                data["plugin_opts"] = {
                    **(getattr(self, "_plugin_opts_carry", None) or {}),
                    **featurecalls_life.server_opts_serialize(self)}
                json.dump(data, f)
        except OSError:
            pass
