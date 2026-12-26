"""서버측 명령 핸들러 — `action` → 핸들러 디스패치 테이블(`_CMD_TABLE`).

`serverio._handle_cmd` 는 페더레이션/원격 보기 **라우팅**만 맡고, 개별 명령 수행은 이
모듈의 핸들러가 맡는다(클라측 `clientcmd.py` 와 대칭). 종전엔 한 함수 안 67 분기
if/elif 체인이었다(§10-4⑨ God-함수, 검수마다 유보).

## disposition 계약 (★이 모듈의 핵심)

체인 시절 각 분기의 응답 방식은 **암묵적 제어흐름**이었다 — 본문이 `return` 하면
"핸들러가 응답 완결", 그냥 끝나면 함수 끝의 `await self._send_full(client)` 로
**폴스루**. 한 verb 만 오분류해도 명령이 **조용히** 깨진다(트리는 바뀌는데 화면 미갱신,
또는 이중 방송). 그래서 여기서는 disposition 을 제어흐름이 아니라 **테이블의 데이터**로
선언한다 — 등록 시점에 눈에 보이고, 드라이브 없이 테스트가 전수 대조할 수 있다
(`test_command_table_disposition_golden`).

- `FULL`    — 핸들러 수행 후 **요청 클라에 full 프레임 재동기**(`_send_full`). 체인의
              폴스루와 동일. 트리/레이아웃을 바꾸는 대다수 구조 명령.
- `HANDLED` — 핸들러가 응답을 **완결**(직접 회신했거나, 트리 콜백 broadcast 에 의존해
              일부러 안 보냄). 체인의 `return` 과 동일.
- `DYNAMIC` — 실행 시점에 갈리는 소수 — 핸들러가 `FULL`/`HANDLED` 를 **반환**해 결정한다
              (`kill_pane`: 죽일 패널이 있으면 트리 콜백 broadcast 에 맡기고 HANDLED,
              없으면 no-op 이라 폴스루 FULL — 체인의 조건부 `return` 등가).

핸들러 시그니처는 `async def (self, client, sess, msg)` 로 통일한다(대다수가 client 를
안 쓰지만 균일해야 테이블 디스패치가 단순하다). `self` 는 합성된 `Server` 다.
"""

from __future__ import annotations

import asyncio
import os
import time

from . import closeask
from . import content as _content
from . import featurecalls_screens
from . import featurecalls_io as _fio
from . import foldview, issue_focus
from . import i18n
from .claude import sessionrestore
from .ime import fix as _imefix
from .model import compile_search

FULL = "full"
HANDLED = "handled"
DYNAMIC = "dynamic"

# action -> (핸들러 함수, disposition). 클래스 본문의 @_cmd 데코레이터가 채운다.
_CMD_TABLE: dict[str, tuple] = {}


def _cmd(action: str, disp: str):
    """핸들러를 `action` 으로 등록한다(disposition 은 위 계약 참조).

    같은 action 을 두 번 등록하면 즉시 예외 — 체인 시절 뒤쪽 `elif` 가 조용히 죽던
    중복(첫 분기가 항상 이김)을 import 시점 오류로 드러낸다.
    """
    def deco(fn):
        if action in _CMD_TABLE:
            raise RuntimeError(f"명령 중복 등록: {action}")
        if disp not in (FULL, HANDLED, DYNAMIC):
            raise RuntimeError(f"알 수 없는 disposition: {action}={disp}")
        _CMD_TABLE[action] = (fn, disp)
        return fn
    return deco


def _int(v, default=0) -> int:
    """와이어에서 온 값을 int 로(신뢰 불가 입력 — bool·문자열·None·거대값 방어).

    좌표류 필드에 쓴다. 클라가 보낸 값이 그대로 인덱스 연산에 들어가므로, 형변환
    실패를 예외로 흘리지 않고 default 로 떨어뜨린다(경계에서 정규화하는 저장소 관례).
    """
    if isinstance(v, bool) or not isinstance(v, (int, float, str)):
        return default
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


class ServerCmdMixin:
    """`_CMD_TABLE` 에 등록된 명령 핸들러 모음(`Server` 합성 믹스인)."""

    def _cmd_issue_focus_gui(self, client, msg):
        # The reserved GUI control message is handled before plugin/remote routing.
        issue_focus.gui_command(self, client, msg.get("args"))

    # ── 콘텐츠 탭(pytmux-742 · 시나리오 `pytmux/info-tab-scenario-2026-12-05`) ──
    async def _content_refuse(self, client, sess, *wins) -> bool:
        """활성 탭(과 `wins`)이 콘텐츠 탭이면 **키를 실은 알림**으로 거절하고 True 를 돌려준다
        (서버는 `t()` 를 못 부른다 — 클라가 `key`+`kw` 를 번역한다). 분할·join·break·swap·
        respawn·move_pane_to_tab 가 이 한 자리를 지난다. 닫기는 거절하지 않는다."""
        cur = sess.active_window
        if not any(w is not None and self._window_has_content(w)
                   for w in (cur, *wins)):
            return False
        await self._send_to(client, {
            "t": "notice", "sev": "warn",
            "key": "msg.content_tab_refused", "kw": {},
            "text": "콘텐츠 탭에서는 이 조작을 할 수 없습니다"})
        return True

    @_cmd("open_content", FULL)
    async def _cmd_open_content(self, client, sess, msg):
        # 콘텐츠 탭을 열거나(없으면) 이미 있는 같은 kind 의 탭으로 간다. 모르는 kind 는
        # 알림으로 거절한다(탭을 만들지 않는다).
        kind = msg.get("kind")
        if self.open_content_tab(sess, kind, msg.get("args")) is None:
            kind = kind if isinstance(kind, str) else ""
            await self._send_to(client, {
                "t": "notice", "sev": "warn",
                "key": "msg.content_kind_unknown", "kw": {"kind": kind[:32]},
                "text": f"알 수 없는 콘텐츠 종류입니다: {kind[:32]}"})

    @_cmd("request_content", HANDLED)
    async def _cmd_request_content(self, client, sess, msg):
        # 콘텐츠 패널의 서버 자료 회신 `{"t":"content","pane","kind","data"}`. 콘텐츠 패널이
        # 아니거나 자료를 못 만들면 data=null.
        pid = _int(msg.get("pane"), -1)
        pane = next((p for t in sess.tabs for p in t.window.panes() if p.id == pid), None)
        c = getattr(pane, "content", None)
        kind, data = None, None
        if isinstance(c, dict):
            kind = c.get("kind")
            prov = _content.get(kind)
            if prov is not None:
                try:
                    d = prov.data(self)
                    data = d if isinstance(d, dict) else None
                except Exception:                   # noqa: BLE001 — provider 결함은 null 로
                    self._log_error("request_content", f"kind={kind}")
        resp = {"t": "content", "pane": pid, "kind": kind, "data": data}
        if msg.get("_req_token") is not None:
            # 원격 릴레이(pytmux-747): 요청한 다운스트림 클라에게만 가도록 echo 한다.
            resp["_req_token"] = msg["_req_token"]
        await self._send_to(client, resp)

    # ── 한/영 자동 전환 교정(pytmux-867 · 계약 = `pytmuxlib/ime/fix.py` 머리말) ──
    @_cmd(_imefix.ACTION, HANDLED)
    async def _cmd_ime_fix(self, client, sess, msg):
        # 에코 대조 → (통과) BS×len(expect)+replace+then / (거절) then 만 — 어느 갈래든 `then` 은
        # 정확히 한 번 간다(I3). 회신은 요청 클라에게만 `{"t":"ime_fix",...}` 한 프레임이고 full
        # 재동기는 없다(화면 변화는 패널 출력으로 평소처럼 흐른다) — 그래서 HANDLED.
        # 에코를 기다리는 동안 읽기 루프가 이 await 에 서 있어 이 클라의 뒤 입력이 줄을 선다.
        # 칸을 여기서 **글자 그대로** 꺼낸다 — 이것이 와이어 칸 목록이다(GUI 픽스처 생성기
        # `gen_command_fixture._payload_keys` 가 이 소스를 긁는다). None = 안 실림.
        await _imefix.serve(self, client, sess, {
            "pane": msg.get("pane"), "expect": msg.get("expect"),
            "replace": msg.get("replace"), "then": msg.get("then"),
            "fallback": msg.get("fallback"), "wait_ms": msg.get("wait_ms"),
            "check_left": msg.get("check_left", False),
            "check_prompt": msg.get("check_prompt", False),
            "id": msg.get("id"),
            # 하류 서버가 원격 보기 클라 대신 중계한 요청의 표식(pytmux-961) — 회신에 되돌린다.
            "_req_token": msg.get("_req_token")})

    # ── 패널 ──────────────────────────────────────────────────────────────
    @_cmd("split", FULL)
    async def _cmd_split(self, client, sess, msg):
        if await self._content_refuse(client, sess):
            return
        self.split_pane(sess, msg.get("orient", "lr"), path=msg.get("path"))

    @_cmd("kill_pane", DYNAMIC)
    async def _cmd_kill_pane(self, client, sess, msg):
        pane = sess.active_window.active_pane if sess.active_window else None
        if pane and msg.get("ask") is True:
            # pytmux-1006: 명령으로 친 kill-pane — 앱이 돌고 있으면 닫지 않고 묻는다.
            tab = sess.active_tab
            procs = await self._close_busy_procs([pane])
            if not self._close_target_alive(sess, tab.wid if tab else None, pane):
                return FULL      # 기다리는 사이 사라졌다 — 닫을 것이 없다
            if procs:
                await self._ask_close(client, "kill_pane", procs,
                                      wid=tab.wid if tab else None, pane=pane.id,
                                      token=msg.get("_req_token"))
                return HANDLED
        if pane:
            self.kill_pane(sess, pane)
            return HANDLED   # kill 은 트리 콜백에서 broadcast
        return FULL          # 죽일 패널 없음 → no-op 이지만 재동기

    # ── 앱이 도는 패널·탭을 명령으로 닫을 때의 확인(pytmux-1006) ──
    #
    # 클라는 **사람이 친 명령**(esc : kill-pane · kill-tab · close-tab)에만 `ask: true` 를 싣는다.
    # 키·[x]·트리처럼 이미 확인을 거친 길은 안 싣는다(두 번 묻지 않는다). 옛 클라는 안 싣고
    # 옛 서버는 이 칸을 모르니 어느 쪽이든 종전대로 바로 닫는다.
    #
    # 묻는 판은 Tier C 화면 스펙(`plugin_screen` · kind `confirm`)이다 — 두 클라가 이미 그리는
    # 모양이라 판을 새로 만들지 않는다. 답은 `plugin_action{id: CLOSE_ASK_ID, do: "apply"}` 로
    # 돌아오고, 닫는 대상은 **판을 연 순간에 잡은 것**(패널 id · 탭 wid)이다 — 그 사이 활성
    # 탭이 바뀌어도 엉뚱한 것을 닫지 않는다. 대상은 그 클라의 화면 보관함에 두어(연결 수명)
    # 판을 내지 않은 서버·클라의 apply 는 아무것도 안 한다.
    # 판의 모양·글은 `closeask` 한 자리다(서버 글 게이트가 판 짓는 파일을 통째로 훑는다).
    CLOSE_ASK_ID = closeask.ID

    async def _close_busy_procs(self, panes) -> list:
        """`panes` 중 포그라운드가 **셸이 아닌** 것들의 명령 이름. 포그라운드를 새로 잰다
        (표시용 캐시는 1초 이내만 그대로 쓴다)."""
        shells = [p for p in panes if getattr(p, "content", None) is None]
        tasks = self._queue_fg(shells)
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        return closeask.busy_names(self._fg_command_cached(p) for p in shells)

    @staticmethod
    def _close_target_alive(sess, wid, pane=None) -> bool:
        tab = next((t for t in sess.tabs if t.wid == wid), None)
        if tab is None:
            return False
        return pane is None or any(p is pane for p in tab.window.panes())

    async def _ask_close(self, client, action, procs, *, wid, pane=None, token=None):
        """그 클라에게만 확인 판을 보낸다(남의 화면에 뜨면 안 된다). `token` 은 하류 서버가 중계한
        요청의 표식(`_req_token`)이다 — 되돌려 주면 하류가 명령을 친 클라에게만 전한다."""
        state = getattr(client, "plugin_state", None)
        if isinstance(state, dict):
            state[self.CLOSE_ASK_ID] = {"action": action, "wid": wid, "pane": pane}
        spec = closeask.spec(action, procs)
        if token is not None:
            spec["_req_token"] = token
        await self._send_to(client, spec)

    async def _close_ask_answered(self, client, sess, do) -> None:
        """확인 판의 답(`apply` = 닫기). 대기 중인 대상이 없거나 사라졌으면 아무것도 안 한다."""
        state = getattr(client, "plugin_state", None)
        want = state.pop(self.CLOSE_ASK_ID, None) if isinstance(state, dict) else None
        if do != "apply" or not isinstance(want, dict) or sess is None:
            return
        wid, pid, action = want.get("wid"), want.get("pane"), want.get("action")
        if action == "kill_pane":
            tab = next((t for t in sess.tabs if t.wid == wid), None)
            pane = next((p for p in tab.window.panes() if p.id == pid), None) if tab else None
            if pane is not None:
                self.kill_pane(sess, pane)      # 트리 콜백이 broadcast 한다
            else:
                await self._send_full(client)
            return
        idx = next((i for i, t in enumerate(sess.tabs) if t.wid == wid), None)
        if idx is None:
            await self._send_full(client)
            return
        self.select_window(sess, idx)
        if action == "close_window":
            await self._close_window_now(client, sess)
        else:
            self.kill_window(sess)
            await self._after_window_closed(client, sess)

    @_cmd("select_pane", FULL)
    async def _cmd_select_pane(self, client, sess, msg):
        self.select_pane_dir(sess, msg.get("dir"))

    @_cmd("select_pane_id", FULL)
    async def _cmd_select_pane_id(self, client, sess, msg):
        win = sess.active_window
        p = win.pane_by_id(msg.get("id")) if win else None
        if p:
            win.active_pane = p

    @_cmd("cycle_pane", FULL)
    async def _cmd_cycle_pane(self, client, sess, msg):
        self.select_pane_cycle(sess)

    @_cmd("last_pane", FULL)
    async def _cmd_last_pane(self, client, sess, msg):
        self.last_pane(sess)

    @_cmd("set_sync", FULL)
    async def _cmd_set_sync(self, client, sess, msg):
        self.set_sync(sess, msg.get("value"))

    @_cmd("set_pane_title", FULL)
    async def _cmd_set_pane_title(self, client, sess, msg):
        self.set_pane_title(sess, str(msg.get("title", "")))

    @_cmd("set_border_status", FULL)
    async def _cmd_set_border_status(self, client, sess, msg):
        self.set_border_status(sess, msg.get("value"))

    @_cmd("respawn_pane", FULL)
    async def _cmd_respawn_pane(self, client, sess, msg):
        if await self._content_refuse(client, sess):
            return
        self.respawn_pane(sess)

    @_cmd("search", FULL)
    async def _cmd_search(self, client, sess, msg):
        y0, y1 = msg.get("y0"), msg.get("y1")
        rows = (y0, y1) if type(y0) is int and type(y1) is int and y0 <= y1 else None
        if await self._refuse_bad_search(client, msg.get("query")):
            return
        for _ in self._pane_search_steps(sess, msg.get("query"), msg.get("direction", "up"),
                                         rows=rows, client=client):
            await asyncio.sleep(0)

    async def _refuse_bad_search(self, client, q) -> bool:
        """잘못된 정규식이면 죽지 않고 요청 클라에게 문구로 알리고 True(pytmux-789).

        패널 검색(`search`)과 전역 검색(`search_all`)이 **같은 규칙·같은 문구**를 쓴다 —
        한쪽만 정규식을 알면 같은 `re:…` 가 n/N 과 목록에서 다르게 읽힌다.
        `_notice_msg` 로 짓는 까닭: 네이티브 클라는 `key` 를 못 읽고 **`i18n` 재료**로
        자기 로케일 문구를 다시 짓는다(로케일 ⓑ) — 그 칸이 없으면 영어 GUI 에 한국어가 뜬다."""
        if not (isinstance(q, str) and q):
            return False
        err = compile_search(q)[1]
        if not err:
            return False
        await self._send_to(client, self._notice_msg(
            "msg.search_bad_regex", "잘못된 정규식입니다: {err}",
            severity="warn", err=err[:80]))
        return True

    @_cmd("search_all", HANDLED)
    async def _cmd_search_all(self, client, sess, msg):
        """전역 검색(pytmux-27 ①·②) — 회신이 **목록**이라 요청 클라에게만 보낸다.

        HANDLED 인 이유: 세션 상태를 하나도 안 바꾼다(읽기만 한다). 재동기할 캔버스가
        없고 다음 동작은 클라가 `search_goto` 로 되묻는다 — `request_buffers` 와 같은
        결이다. 회신을 브로드캐스트하지 않는 이유도 같다: 남의 화면에 남이 친 검색
        결과 판이 뜨면 안 된다.
        ⚠ HANDLED 는 원격 보기 중에도 **필수**다 — FULL 이면 검색 한 번이 보이지
        않는 로컬 화면을 그 클라에 덮어써 원격 뷰를 날린다.

        ②: 로컬을 훑은 뒤 **같은 검색을 전 상류에 중계해 합친다**
        (`remote_search_merge`). 이 핸들러는 다운스트림이 릴레이한 요청도 그대로
        받으므로(그때 `client` 는 그 페더레이션 링크다) 캐스케이드가 저절로 된다 —
        `hops` 가 고리에서 무한히 번지는 것을 막고, `_req_token` 은 물어본 쪽이
        자기 회신을 알아보는 표식이라 **그대로 돌려준다**(§4.1 릴레이 라우팅 규약.
        코어 줄의 테이블 디스패치에는 echo 가 없어 여기서 한다 — 회신형 기능 줄은 공용
        `_send_request_reply` 가 같은 일을 한다)."""
        token = msg.get("_req_token")
        if token is None:
            previous = getattr(client, "_search_task", None)
            if previous is not None:
                previous.cancel()
        q = str(msg.get("query", ""))
        # 잘못된 정규식은 훑지도 중계하지도 않는다 — 알림 한 줄로 끝(`search_all_panes`
        # 가 strip 한 것과 같은 글로 잰다). ⚠ 다운스트림이 **중계한** 요청(`_req_token`)
        # 은 예외다: 저쪽은 회신을 기다리고 있으니 알림 대신 빈 목록으로 답한다(새 버전
        # 다운스트림은 같은 판정으로 애초에 안 보낸다 — 구버전만 여기 닿는다).
        if msg.get("_req_token") is None and await self._refuse_bad_search(
                client, q.strip()):
            return
        limit = _int(msg.get("limit"), 0)

        async def reply(viewer):
            kwargs = {"limit": limit} if limit > 0 else {}
            res = await self.search_all_panes(sess, q, client=viewer, **kwargs)
            await self.remote_search_merge(sess, res, q, hops=_int(msg.get("hops"), 0))
            if viewer is not None and (viewer not in self.clients or viewer.session is not sess):
                return
            resp = dict(res, t="search_results", query=q)
            if token is not None:
                resp["_req_token"] = token
            await self._send_to(client, resp)

        if token is not None:
            await reply(None)
        else:
            # 같은 소켓에서 새 검색과 연결 종료를 스캔 도중에도 읽어야 한다.
            client._search_task = self._spawn(reply(client), "search_all")

    @_cmd("search_goto", FULL)
    async def _cmd_search_goto(self, client, sess, msg):
        """결과 한 줄이 가리키는 탭·패널·스크롤로 간다(**로컬 자리 전용**).

        FULL 인 이유: 탭 전환 + 패널 전환 + 스크롤을 한꺼번에 바꾸므로 요청 클라가
        그 자리를 곧바로 봐야 한다(`select_window` 와 같은 갈래).

        원격 자리(`route` 가 비어 있지 않은 결과 줄)는 여기까지 오지 않는다 —
        `serverio._handle_cmd` 가 앞에서 갈라 `remote_search_goto` 로 보낸다. 화면을
        상류 프레임이 그리므로 그쪽은 FULL 이면 안 되기 때문이다(pytmux-27 ②)."""
        self.search_goto(sess, wid=msg.get("wid"), win=_int(msg.get("win"), -1),
                         pane=_int(msg.get("pane"), -1),
                         line=_int(msg.get("line"), 0),
                         query=str(msg.get("query", "")), client=client)

    @_cmd("debug_stats", HANDLED)
    async def _cmd_debug_stats(self, client, sess, msg):
        """서버가 **제 프로세스를 잰** 한 장을 요청 클라에게만 돌려준다(pytmux-382).

        HANDLED 인 이유: 세션 상태를 하나도 안 바꾼다(읽기만 한다) — `search_all` 과
        같은 결이고, 회신을 브로드캐스트하지 않는 이유도 같다(남의 판에 남이 물은 표가
        뜨면 안 된다).

        ⛔ 값은 `serverdiag.collect_stats` 가 **숫자만** 만든다. 문장은 각 클라가 제
        로케일로 짓는다(정본 `clientdiag.render_server` · Rust `proto::diag`). 서버가
        지은 글은 서버 로케일로 굳어 영어 사용자에게 한국어로 뜬다(pytmux-419 부류)."""
        from . import serverdiag
        await self._send_to(client, {"t": "debug_stats",
                                     "stats": serverdiag.collect_stats(self)})

    # ── 버퍼 / 붙여넣기 / 캡처 ────────────────────────────────────────────
    @_cmd("set_buffer", HANDLED)
    async def _cmd_set_buffer(self, client, sess, msg):
        self.set_buffer(str(msg.get("text", "")))

    @_cmd("paste_buffer", HANDLED)
    async def _cmd_paste_buffer(self, client, sess, msg):
        index = int(msg.get("index", 0))
        win = sess.active_window
        if win and self.buffers:
            self._reset_fold_view(win.active_pane)
        self.paste_buffer(sess, index)

    @_cmd("paste", HANDLED)
    async def _cmd_paste(self, client, sess, msg):
        # `pane` 이 팝업 패널이면 그 PTY 로(키의 `input` 팝업 갈래와 같은 규칙 · pytmux-640).
        text, pane = str(msg.get("text", "")), msg.get("pane")
        win = sess.active_window
        if _fio.server_paste_held(self, client, sess, text, pane):
            return                        # 직접 편집 입력 게이트(pytmux-855) — 검증 뒤 차례대로 나간다
        if text and win and self._popup_pane_for(sess, pane) is None:
            self._reset_fold_view(win.active_pane)
        self.paste_text(sess, text, pane=pane)

    @_cmd("claude_exact", HANDLED)
    async def _cmd_claude_exact(self, client, sess, msg):
        # Claude 프롬프트 정확 채널(pytmux-857) — 그 패널에 일을 걸고 Ctrl+G 를 쓴다. 회신
        # (`{"t":"claude_exact",…}`)은 곧바로(걸 수 없을 때) 또는 도우미가 끝난 뒤 이 클라에게만.
        # 칸은 여기서 이름으로 읽는다 — 서버가 읽는 칸의 정본 목록(클라 적합성 픽스처가 긁는다).
        await _fio.claude_exact(self, client, sess, {
            "op": msg.get("op"), "pane": msg.get("pane"), "req": msg.get("req"),
            "text": msg.get("text"), "expect": msg.get("expect")})

    @_cmd("request_buffers", HANDLED)
    async def _cmd_request_buffers(self, client, sess, msg):
        resp = self._buffers_msg()
        # §4.1 원격 릴레이: 다운스트림이 요청 클라 식별자를 실어 왔으면 회신에 그대로
        # echo 한다 — _remote_reader 가 그 클라에게만 전달해, 같은 원격 호스트를 보는
        # 다른 뷰어에 버퍼 선택 팝업이 뜨지 않게(request_buffers·copy_range 와 같은 규칙).
        if msg.get("_req_token") is not None:
            resp = dict(resp, _req_token=msg["_req_token"])
        await self._send_to(client, resp)

    @_cmd("plugin_overlay", HANDLED)
    async def _cmd_plugin_overlay(self, client, sess, msg):
        """이 클라의 **패널 오버레이 상태**를 서버에 알린다(설계 Tier B · P3 · §4.4).

        시계·달력이 어느 패널에 떠 있는지는 오늘 **클라의 것**이다(정본 `app.clock_panes`).
        서버가 같은 그림을 그리려면 그 사실을 들어야 하는데, 그건 설계 §6 이 "비용"으로
        적어 둔 per-client UI 상태다 — 그래서 세션이 아니라 **연결**에 매단다
        (`ClientConn.plugin_state`, Tier C 가 이미 쓰는 그 자리). 두 사람이 같은 세션을
        봐도 서로의 시계를 켜지 않고, 연결이 끊기면 함께 사라진다.

        회신은 없다 — 다음 프레임의 `plugin_cells` 가 곧 답이다.
        """
        name = str(msg.get("name") or "")
        pane = msg.get("pane")
        if not name or pane is None:
            return
        overlays = client.plugin_state.setdefault("overlays", {})
        on = overlays.setdefault(name, {})
        if msg.get("on"):
            # 켤 때마다 **빈 상태로 시작한다**(달력이면 이번 달). 껐다 켠 사람은 자기가
            # 언제 지난달로 갔는지 기억하지 못한다 — 정본도 같은 규칙이다.
            on[pane] = {}
        else:
            on.pop(pane, None)
        if not on:
            overlays.pop(name, None)
        # 다음 틱을 기다리지 않고 **지금** 그린다(껐을 때도: 빈 런이 지우개다).
        client._cells_at = 0.0

    @_cmd("client_fact", HANDLED)
    async def _cmd_client_fact(self, client, sess, msg):
        """이 클라만 아는 **사실**을 서버에 알린다(설계 Tier D · §4.4 · P7).

        서버가 대신 알 수 없는 것이 있다 — 오늘 목록은 **입력기 한/영** 하나다. OS 가
        그 상태를 클라 창에만 알려 주기 때문이고, 그래서 `ime-indicator` 는 그 사실을
        클라에서 얻는다. 하지만 **그릴지·어디에·무슨 색으로는 플러그인이 정한다**
        (Tier B) — 그래야 규칙이 한 벌로 남는다.

        오버레이와 같은 자리(`ClientConn.plugin_state`)에 매단다: per-client 이고,
        연결이 끊기면 함께 사라진다. 값이 비면 **지운다** — 끄는 것도 사실이다.

        ⚠ **와이어 모양이 설계 스케치와 다르다.** 스케치는
        `{"t":"client_fact","ime":"ko"}` 였는데 그러면 **플러그인 이름이 프로토콜에
        박힌다** — P8 이 `overlay_style::{clock_digit,calendar}` 를 걷어낸 것과 같은
        빚(INV5)이다. 이미 자리잡은 `plugin_overlay{name,…}` 와 같은 결로
        `{"name","value"}` 를 쓴다.

        회신은 없다 — 다음 프레임의 `plugin_cells` 가 곧 답이다.
        """
        name = str(msg.get("name") or "")
        if not name:
            return
        facts = client.plugin_state.setdefault("facts", {})
        value = msg.get("value")
        if value in (None, ""):
            facts.pop(name, None)
        else:
            facts[name] = str(value)[:32]   # 비신뢰 문자열 — 길이를 자른다
        if not facts:
            client.plugin_state.pop("facts", None)
        # 다음 틱을 기다리지 않고 **지금** 그린다(지웠을 때도: 빈 런이 지우개다).
        client._cells_at = 0.0

    @_cmd("plugin_overlay_action", HANDLED)
    async def _cmd_plugin_overlay_action(self, client, sess, msg):
        """오버레이의 클릭존/키가 올려 보낸 **이름**을 그 플러그인에 넘긴다(Tier B).

        클라는 `‹` 가 무슨 뜻인지 모른다 — 서버가 준 `do` 를 그대로 되돌려 줄 뿐이고,
        그것이 달을 넘기는 일인지 해를 넘기는 일인지는 플러그인이 정한다(설계 §4.4).
        회신은 없다: 다음 프레임의 `plugin_cells` 가 곧 답이다.
        """
        name = str(msg.get("name") or "")
        pane = msg.get("pane")
        state = ((client.plugin_state.get("overlays") or {})
                 .get(name) or {}).get(pane)
        if state is None:
            return          # 안 켜진 오버레이 — 늦게 온 클릭이다(조용히 버린다)
        featurecalls_screens.plugin_overlay_action(
            self, sess, {"name": name, "pane": pane,
                         "do": msg.get("do"), "state": state})
        client._cells_at = 0.0

    @_cmd("plugin_cmd", DYNAMIC)
    async def _cmd_plugin_cmd(self, client, sess, msg):
        """플러그인 **명령 한 줄**을 실행한다 — 상태를 바꾸는 것이면 여기서 끝난다
        (pytmux-35).

        # 왜 `plugin_open` 으로는 안 됐나

        네이티브 클라는 플러그인 명령을 **전부** `plugin_open`("화면을 다오")으로 보냈다.
        화면을 여는 명령(`ncd`·`p4changes`)에는 맞지만 **상태를 바꾸는 명령**에는 통째로 틀린
        길이라, 서버가 *"이 플러그인은 화면 스펙을 제공하지 않습니다"* 로 거절하고
        사용자에게는 죽은 줄로 보였다. 리포트가 *"가장 옳은 길"* 로 적은 것이 이 명령이다.

        # 못 알아들으면 **화면 경로로 넘어간다**

        한 이름이 둘 중 어느 쪽인지는 **플러그인이 안다** — 클라가 알면 그 표가 서버와
        갈리고, 갈린 순간 명령은 조용히 죽는다(이 결함의 원인 그대로). 그래서 클라는
        고른 이름을 그냥 보내고, 서버가 순서대로 시도한다:

        1. `plugin_command_action` — 플러그인이 이름을 **액션과 인자로 옮긴다**.
        2. 그 액션을 평소 길로 디스패치한다: `_CMD_TABLE`. 기능이 받는 액션도 이제 이 표의
           줄이다(pytmux-809 S10 · 파일 끝 「기능 명령」) — 종전의 「표 → 플러그인
           `server_command`」 두 단계가 표 하나가 됐다.
        3. 그래도 아니면 `plugin_open` 과 **같은 길** — 화면 스펙을 묻는다(없으면
           그쪽이 알림으로 알린다. 조용한 누락은 상습 결함이다 · 설계 §8-5).

        ⚠ 2번의 **차례가 규칙이다**. 플러그인 훅에만 물으면 코어 표가 받는 액션이 죽는다 —
        은퇴한 `set_claude_account`(pytmux-885)의 주인이 `_CMD_TABLE` 이었고 플러그인
        `server_command` 에는 없었다(2026-08-03 에 그렇게 만들었다가 disposition 골든이 잡았다).
        """
        name = str(msg.get("name", ""))
        args = [a for a in (msg.get("args") or []) if a != ""]
        disp = await self._plugin_name_as_command(client, sess, name, args)
        if disp is not None:
            return disp
        await self._plugin_screen_reply(client, sess, {
            "do": "open", "name": name, "args": args,
        })
        return HANDLED

    async def _plugin_name_as_command(self, client, sess, name, args):
        """`plugin_cmd` 의 1·2단계 — 은퇴 안내 또는 액션. 처리했으면 그 disposition, 아니면 `None`.

        REC 은퇴 이름은 안내로 답하고, 등록된 명령은 코어 표로 보낸다.

        `plugin_open` 도 이 함수를 먼저 지난다(pytmux-884) — 아래 그 핸들러 주석."""
        retired = _fio.retired_command(name)
        if retired is not None:
            await self._send_to(client, {
                "t": "notice", "sev": "info", "key": retired, "kw": {},
                "text": i18n.t(retired),
            })
            return HANDLED
        got = _fio.plugin_command_action(name, args)
        if got is not None:
            action, kw = got
            entry = _CMD_TABLE.get(action)
            if entry is not None:
                handler, disp = entry
                r = await handler(self, client, sess, kw)
                return r if disp == DYNAMIC else disp
        return None

    @_cmd("plugin_open", HANDLED)
    async def _cmd_plugin_open(self, client, sess, msg):
        """플러그인 **화면**을 연다(설계 Tier C · P4).

        정본 클라는 플러그인이 준 Textual 화면을 자기 프로세스에서 띄운다. 네이티브
        클라는 파이썬을 못 읽으므로 **무엇을 그릴지**를 서버가 스펙으로 준다 —
        플러그인 코드는 한 벌로 남고, 클라는 목록/글 두 모양만 그릴 줄 알면 된다.

        회신이 없으면(그 이름을 아무 플러그인도 안 집으면) **조용히 끝내지 않는다**:
        알림 한 줄을 보낸다. 조용한 누락이 이 저장소의 상습 결함이다(설계 §8-5).

        # 화면이 아닌 이름도 온다 (pytmux-884)

        GUI 는 상태줄 표식을 누르면 표식이 실어 온 이름(`do`)을 **뜻을 모른 채** 이 프레임으로
        되돌려 보낸다. 사용량 배지의 이름은 이제 화면이 아니라 동작(`claude-usage` → OAuth 사용량
        API 를 지금 다시 부른다 · 시나리오 §13 Q2)이고, 옛 판 GUI 의 `:settings` 링크·사용자
        바인딩이 보내는 이름은 은퇴했을 수 있다. 그래서 `plugin_cmd` 의 1·2단계(은퇴 안내 ·
        액션)를 **먼저** 지난다 — 화면 이름은 그 표에 없어 종전 길 그대로다. 이 순서가 이미
        배포된 GUI 이진(이 프레임으로 보낸다)에도 같은 답을 준다.

        ⚠ 이 줄의 disposition 은 `HANDLED` 그대로다(표 골든 · 클라 픽스처가 잰다). 옮긴 액션이
        전체 재동기(`FULL`)를 원하면 여기서 직접 보낸다 — `plugin_cmd` 가 같은 액션을 받았을 때와
        같은 회신이다.
        """
        name = str(msg.get("name", ""))
        args = [a for a in (msg.get("args") or []) if a != ""]
        disp = await self._plugin_name_as_command(client, sess, name, args)
        if disp is not None:
            if disp == FULL:
                await self._send_full(client)
            return
        await self._plugin_screen_reply(client, sess, {
            "do": "open",
            "name": name,
            "args": list(msg.get("args") or []),
        })

    @_cmd("set_capture", FULL)
    async def _cmd_set_capture(self, client, sess, msg):
        """출력 캡처(REC) 토글 — **은퇴했다**(pytmux-930). 옛 클라가 보내면 안내로 답한다.

        옛 정본 클라의 `capture-output`·옛 GUI 정보 판 REC 탭의 `[c]` 가 이 액션을 보낸다. 표에서
        줄을 지우면 표에 없는 action 의 규약대로 **조용히** 무시되는데, 그러면 친 사람은 왜 안 먹는지
        모른다 — 그래서 줄을 남겨 새 판이 그 이름을 쳤을 때(`cmdmap.RETIRED_REC_COMMANDS`)와 **같은 글**로 답한다.
        캡처는 켜지 않는다(서버에는 켤 상태가 없다). disposition 은 종전 그대로 `FULL` 이다
        (클라 픽스처 · 명령 적합성 게이트가 재는 값 — 안내 다음에 오는 재동기는 무해하다)."""
        key = _fio.retired_command("capture-output")
        await self._send_to(client, {
            "t": "notice", "sev": "info", "key": key, "kw": {}, "text": i18n.t(key),
        })

    async def _retired_request(self, client, action):
        """은퇴한 기능의 옛 요청에 은퇴 안내로 답한다(pytmux-1057 — 파일 관리자 mdir ·
        pytmux-1056 — 이름 동기화 namesync).

        `set_capture`(REC · pytmux-930)와 같은 까닭이다: 표에서 줄을 지우면 표에 없는 action 의
        규약대로 **조용히** 무시되고, 옛 판 정본 클라에서 `:mdir` 를 친 사람은 왜 안 먹는지 모른다.
        그래서 줄을 남겨 새 판이 그 이름을 쳤을 때(`cmdmap.RETIRED_COMMANDS`)와 **같은 글**로 답한다.

        # 회신은 안내 하나뿐이다 — 옛 `mdir_*` 프레임으로 답하지 않는다

        옛 정본 클라는 이 요청에 **id 를 싣지 않고** 회신을 `t` 로만 받는다(`mdir/__init__.py`
        `handle_message` — 기다리는 future 가 없다). 그래서 안내만 보내도 그 클라는 멎지 않는다.
        거꾸로 옛 꼴로 답하면 은퇴한 판이 되살아난다: `mdir_list` 는 판이 없는 클라가 **빈 판을
        열고**(`_want_mdir`), `mdir_result` 는 그 클라가 곧바로 `request_mdir_list` 를 다시 보내
        안내가 두 번 뜬다.

        ⛔ 파일시스템을 읽지도 쓰지도 않는다 — `request_mdir_op` 가 실어 온 `src`·`dst` 는 버린다."""
        key = _fio.retired_request(action)
        await self._send_to(client, {
            "t": "notice", "sev": "info", "key": key, "kw": {}, "text": i18n.t(key),
        })

    @_cmd("request_mdir_list", HANDLED)
    async def _cmd_request_mdir_list(self, client, sess, msg):
        """디렉터리 나열 요청 — **은퇴했다**(pytmux-1057). 옛 정본 클라의 `:mdir`·`:m` 과 그 판 안의
        이동이 보낸다. 종전 회신 `mdir_list` 대신 안내가 간다(그 클라는 판을 열지 않는다)."""
        await self._retired_request(client, "request_mdir_list")

    @_cmd("request_mdir_op", HANDLED)
    async def _cmd_request_mdir_op(self, client, sess, msg):
        """파일 조작(복사·이동·삭제·이름 변경·새 디렉터리) 요청 — **은퇴했다**(pytmux-1057).
        아무것도 하지 않는다 — 실린 경로는 읽지 않는다."""
        await self._retired_request(client, "request_mdir_op")

    @_cmd("request_mdir_view", HANDLED)
    async def _cmd_request_mdir_view(self, client, sess, msg):
        """파일 앞부분 보기 요청 — **은퇴했다**(pytmux-1057). 그 파일을 열지 않는다."""
        await self._retired_request(client, "request_mdir_view")

    @_cmd("request_mdir_arc", HANDLED)
    async def _cmd_request_mdir_arc(self, client, sess, msg):
        """압축 파일 목록 요청 — **은퇴했다**(pytmux-1057). 그 파일을 열지 않는다."""
        await self._retired_request(client, "request_mdir_arc")

    @_cmd("plugin_action", HANDLED)
    async def _cmd_plugin_action(self, client, sess, msg):
        """플러그인 화면에서 **고른 줄과 누른 키**를 그대로 되돌려준다(설계 §4.3).

        행동은 서버(=플러그인)가 정한다 — 클라는 "몇 번째 줄에서 무슨 키"만 말한다.
        그래서 플러그인이 화면 흐름을 바꿔도 클라를 안 고친다.

        ⚠ 액션 이름의 칸은 `do` 다. `action` 은 **명령 디스패처의 것**이라(이 프레임의
        `action` 은 `plugin_action` 이다) 같은 이름을 쓰면 서로 덮는다.
        """
        if msg.get("id") == self.CLOSE_ASK_ID:
            # 코어가 낸 판(pytmux-1006 — 앱이 도는 패널·탭 닫기 확인)이라 기능 표로 안 간다.
            await self._close_ask_answered(client, sess, str(msg.get("do", "")))
            return
        retired = _fio.retired_screen(msg.get("id"))
        if retired is not None:
            # 은퇴한 기능의 판(pytmux-1057 — 파일 관리자 `mdir`·`mdir-arc`·`mdir-ow` · pytmux-1056 —
            # 이름 동기화 규칙 편집기 `namesync`·`namesync-form`)에서 온 키다:
            # 은퇴 전 판 클라가 그 판을 띄운 채 새 서버에 붙었다. 표 밖 id 의 규약(«화면 스펙 없음»
            # 경고)으로 두면 왜 안 먹는지 모른다 — 안내로 답하고 그 판을 걷는다(죽은 판이 남아
            # 키마다 같은 안내를 띄우지 않게). 실린 `do`·`input`(경로)은 읽지 않는다.
            await self._send_to(client, {
                "t": "notice", "sev": "info", "key": retired, "kw": {},
                "text": i18n.t(retired),
            })
            await self._send_to(client, {"t": "plugin_screen_close", "id": msg.get("id")})
            return
        await self._plugin_screen_reply(client, sess, {
            "id": str(msg.get("id", "")),
            "do": str(msg.get("do", "")),
            "row": msg.get("row"),
            "input": msg.get("input"),
        })

    async def _plugin_screen_reply(self, client, sess, req):
        """플러그인에 화면 요청을 넘기고 그 회신을 요청 클라에게만 보낸다.

        `req["state"]` 는 **이 클라의** 화면 상태 보관함이다(설계 Tier C · P5): `ncd` 의
        지금 디렉터리와 펼친 트리처럼 "그 사람이 보고 있는 판"의 것이 여기 산다.
        서버 전역에 두면 두 클라가 같은 화면을 열었을 때 서로의 커서를 옮기고, 연결이
        끊겨도 남는다 — `ClientConn` 에 매달아 **수명을 연결에 묶는다**.

        `handle_server_request` 와 같은 규약을 쓴다 — awaitable 을 돌려주면 그 결과를
        회신한다(플러그인의 p4/파일시스템 작업은 executor 로 나간다). 요청 클라에게만
        보내는 이유: 이 화면은 **그 클라의 것**이다(다른 뷰어에 남의 팝업이 뜨면 안 된다).

        ★ **그 결과를 수신 루프에서 기다리지 않는다**(pytmux-1068). 종전엔 여기서 await 해,
        p4 목록·ncd 트리가 오는 동안 그 클라의 키 입력·Esc 까지 멎었다. 대신 executor 일이
        걸려 있는 동안 온 **다음 화면 요청은 그 뒤로 줄을 세운다** — ncd 의 펴기·접기·찾기는
        executor 스레드에서 `req["state"]` 를 고치므로 둘이 겹쳐 돌면 안 된다(종전 차례 그대로).
        """
        req = dict(req, state=getattr(client, "plugin_state", None))
        if req["state"] is None:
            # 옛 판 클라 객체(테스트 스텁 등) — 상태 없는 화면은 그대로 돈다.
            req["state"] = {}
        order = self._copy_order(client)        # 복사 차례는 **받은** 순서로 매긴다
        self._hide_plugin_screens(client, req)  # Esc·새 화면은 받는 즉시 앞 화면을 거둔다
        busy = getattr(client, "_plugin_screen_busy", None)
        if busy is not None and not busy.done():
            async def queued():
                await asyncio.wait([busy])
                job = await self._plugin_screen_run(client, sess, req, order)
                if job is not None:
                    await asyncio.wait([job])   # 이 요청의 executor 일이 끝나야 다음 차례
            client._plugin_screen_busy = self._spawn(queued(), "plugin_screen_queue")
            return
        job = await self._plugin_screen_run(client, sess, req, order)
        if job is not None:
            client._plugin_screen_busy = job

    @staticmethod
    def _hide_plugin_screens(client, req):
        pending = getattr(client, "_plugin_screen_jobs", None)
        if pending and req["do"] in ("open", "close"):
            # 화면만 거둔다 — 그 전에 누른 복사의 클립보드 글과 알림은 마저 보낸다.
            for view in pending.values():
                view["shown"] = False
            pending.clear()

    async def _plugin_screen_run(self, client, sess, req, order):
        """화면 요청 하나를 기능에 넘기고 회신을 보낸다. executor 로 나간 일이 있으면 그
        회신을 보낼 job 을 돌려준다(없으면 None — 회신이 이미 나갔다)."""
        import inspect
        self._hide_plugin_screens(client, req)  # 줄을 섰다가 돌면 그 사이 생긴 판도 거둔다
        pending = getattr(client, "_plugin_screen_jobs", None)
        resp = featurecalls_screens.plugin_screen(self, sess, req)
        if inspect.isawaitable(resp):
            if pending is None:
                pending = client._plugin_screen_jobs = {}
            view = {"shown": True}
            awaited = resp

            async def deliver():
                frame = await awaited
                if not view["shown"]:
                    # 기다리는 사이 Esc·다른 화면이 왔다 — 판은 버리고 클립보드·알림만 보낸다.
                    frame = [f for f in (frame if isinstance(frame, list) else [frame])
                             if f and f.get("t") in ("clipboard", "notice")]
                    if not frame:
                        return
                await self._send_plugin_screen_response(client, sess, req, frame, order)

            job = self._spawn(deliver(), "plugin_screen")
            pending[job] = view
            job.add_done_callback(lambda task: pending.pop(task, None))
            return job
        if inspect.isasyncgen(resp):
            # 여러 번 갱신하는 화면은 수신 루프를 풀어 줘야 대기 중 Esc/연결 종료를 받는다.
            from contextlib import aclosing
            if pending is None:
                pending = client._plugin_screen_jobs = {}
            previous = next(reversed(pending), None)
            view = {"shown": True}

            async def publish():
                async with aclosing(resp):
                    if previous is not None:
                        await asyncio.wait([previous])  # 같은 화면에서 연속으로 누른 키의 순서
                    async for frame in resp:
                        if client not in self.clients or client.session is not sess or client.remote_view:
                            return
                        if not view["shown"]:
                            frame = [f for f in (frame if isinstance(frame, list) else [frame])
                                     if f and f.get("t") in ("clipboard", "notice")]
                            if not frame:
                                continue
                        await self._send_plugin_screen_response(client, sess, req, frame, order)

            job = self._spawn(publish(), "plugin_screen")
            pending[job] = view
            job.add_done_callback(lambda task: pending.pop(task, None))
            return None
        await self._send_plugin_screen_response(client, sess, req, resp, order)
        return None

    async def _send_plugin_screen_response(self, client, sess, req, resp, order):
        if not isinstance(resp, (dict, list)):
            # 아무도 안 집었다 — 사용자에게 "눌렀는데 아무 일도 안 남"으로 보인다.
            name = req.get("name") or req.get("id") or ""
            await self._send_to(client, {
                "t": "notice", "sev": "warn",
                "key": "msg.plugin_screen_missing", "kw": {"name": name},
                "text": f"{name}: 이 기능은 화면 스펙을 제공하지 않습니다",
            })
            return

        # (화면 하나가 **값을 남기고 닫혔으면** 그 사실을 기능들에게 흘리던 자리 — pytmux-207 의
        #  ncd→mdir 연동: mdir 의 F10 → ncd 트리 → Enter → mdir 이 그 자리로 옮겨간다 — 는
        #  pytmux-1057 에서 걷었다. 듣는 기능이 파일 관리자 하나였고 그 기능이 은퇴했다.)
        responses = resp if isinstance(resp, list) else [resp]

        # 응답을 각각 보낸다
        for r in responses:
            if r and r.get("t") == "clipboard":
                # 앞 프레임을 보내는 사이에도 새 복사가 올 수 있다.
                if not self._accept_copy(client, order):
                    continue
            await self._send_to(client, r)

    @staticmethod
    def _copy_order(client):
        """복사 **요청을 받은** 순번. 글이 늦게 나오는 복사(턴 원문·프롬프트 탐침·원격)가 그 뒤에
        요청한 복사를 덮지 않게, 보낼 때가 아니라 요청받을 때 매긴다."""
        if client is None:
            return 0
        client._plugin_screen_order = getattr(client, "_plugin_screen_order", 0) + 1
        return client._plugin_screen_order

    @staticmethod
    def _accept_copy(client, order):
        """더 나중에 요청한 복사가 이미 나갔으면 False."""
        if order < getattr(client, "_plugin_copied", 0):
            return False
        client._plugin_copied = order
        return True

    async def _send_user_copy(self, client, msg, order=None):
        """사용자가 시킨 복사 하나를 보낸다. `order` 를 안 주면 지금 받은 요청으로 친다."""
        if client is not None and (msg.get("text") or msg.get("data")):
            if not self._accept_copy(client, self._copy_order(client) if order is None else order):
                if msg.get("t") != "selection":
                    return
                # 클라는 물은 만큼 회신을 기다린다(`_expect_selection`) — 글만 비워 보낸다.
                msg = dict(msg, text="")
        await self._send_to(client, msg)

    @_cmd("fold", HANDLED)
    async def _cmd_fold(self, client, sess, msg):
        pane_id = msg.get("pane")
        if type(pane_id) is not int or client.remote_view:
            return
        pane = next((p for p in self._clipboard_panes(sess) if p.id == pane_id), None)
        if pane is None:
            return

        op = msg.get("op")
        screen = pane._main
        total = len(screen.history.top) + screen.lines
        folded = client.fold.copy()
        if op == "clear":
            folded.pop(pane_id, None)
        elif op == "set":
            start, enabled = msg.get("start"), msg.get("folded")
            if type(start) is not int or type(enabled) is not bool:
                return
            blocks = _fio.pane_blocks(pane) or []
            block = next((r for r in foldview.block_ranges(blocks, total)
                          if r[0] == start), None)
            if block is None:
                return
            ranges = [r for r in folded.get(pane_id, ()) if r[0] != start]
            if enabled:
                ranges.append(block)
            if ranges:
                folded[pane_id] = ranges
            else:
                folded.pop(pane_id, None)
        else:
            return
        if pane_id in folded:
            old_folds = client.fold.get(pane_id, ())
            old_scroll = client.fold_scroll.get(pane_id, 0) if old_folds else pane.scroll
            old_map = foldview.fold_map(total, old_folds)
            new_map = foldview.fold_map(total, folded[pane_id])
            client.fold_scroll[pane_id] = foldview.anchor_scroll(
                old_map, new_map, screen.lines, old_scroll)
        else:
            client.fold_scroll.pop(pane_id, None)
        # flush 가 명령 전 화면을 알아볼 수 있게 dict 를 교체한다.
        client.fold = folded
        await self._send_full(client, keep_dirty=True)

    @_cmd("clear_history", HANDLED)
    async def _cmd_clear_history(self, client, sess, msg):
        self.clear_history(sess)
        await self._send_full(client)

    @_cmd("capture_pane", HANDLED)
    async def _cmd_capture_pane(self, client, sess, msg):
        n = self.capture_pane(sess, bool(msg.get("full")))
        await self._send_to(client, {"t": "captured", "chars": n})

    # 마우스 드래그 선택 텍스트 요청 — 좌표는 **절대 행 인덱스**(screen 메시지의 top
    # 과 같은 좌표계). 클라는 뷰포트 셀만 갖고 있어 한 화면을 넘는 선택을 스스로 뽑을
    # 수 없으므로, 스크롤백을 가진 서버가 추출해 회신한다(요청 2026-07-25: 드래그 중
    # 휠로 스크롤해도 선택 유지·복사).
    _COPY_RANGE_MAX = 4_000_000     # 회신 상한(바이트급) — 프레임/클립보드 폭주 방지

    @_cmd("copy_range", HANDLED)
    async def _cmd_copy_range(self, client, sess, msg):
        win = sess.active_window if sess else None
        # 팝업 패널(트리 밖)을 **먼저** 본다 — 종전에는 `or win.active_pane` 이 먼저 서서 팝업 id 로
        # 물어도 활성 트리 패널의 스크롤백에서 뽑았다(조용한 오답 · pytmux-640).
        p = self._popup_pane_for(sess, msg.get("pane"))
        if p is None and win:
            p = win.pane_by_id(msg.get("pane")) or win.active_pane
        text = ""
        if p is not None:
            try:
                text = p.extract_range(_int(msg.get("y0")), _int(msg.get("x0")),
                                       _int(msg.get("y1")), _int(msg.get("x1")))
            except Exception:
                self._log_error("copy_range", f"pane={msg.get('pane')}")
                text = ""
        if len(text) > self._COPY_RANGE_MAX:
            text = text[:self._COPY_RANGE_MAX]
        resp = {"t": "selection", "text": text}
        # 릴레이된 요청이면 요청 클라 식별자를 돌려준다(검수 pytmux-34 #5) — 다운스트림이
        # 그 링크를 보는 **모든** 뷰어가 아니라 드래그한 클라에게만 회신을 보내게 한다
        # (남의 선택이 내 OS 클립보드를 덮던 것). 짝은 serverremote 의
        # `_REMOTE_REQ_TOKEN_ACTIONS` 에 "copy_range" 를 넣는 것이다.
        if msg.get("_req_token") is not None:
            resp["_req_token"] = msg["_req_token"]
        await self._send_user_copy(client, resp)

    # Claude 프롬프트 직접 선택(pytmux-853 · `claude/promptsel.py`) — 키 걸음 하나. 엔진이 자식에 이동
    # 키를 쓰고 layout `psel` 을 방송하거나(바뀌었을 때만 `_broadcast_session`), 거절이면 클라가 실어 온
    # 종전 바이트를 입력 길 그대로 보낸다. 복사는 요청 클라에만 `selection` 으로 회신한다.
    @_cmd("prompt_sel", HANDLED)
    async def _cmd_prompt_sel(self, client, sess, msg):
        await _fio.server_prompt_sel(self, client, sess, msg.get("motion"), msg.get("pane"),
                                     msg.get("fallback"), msg.get("_req_token"),
                                     msg.get("cell"), msg.get("from"))

    # Claude 프롬프트 직접 편집 M2(pytmux-855 · `claude/promptedit.py`) — 선택 지우기·잘라내기·대체·
    # 되돌리기. 이슈의 `prompt_edit {op,text}` 이다: action 이름을 `prompt_edit_op` 로 둔 것은 M1 의 능력
    # 낱말 `prompt_edit` 을 M1 서버도 광고해 클라가 둘을 못 가르기 때문이다(이 줄의 이름이 광고된다).
    # 검증·복구는 flush 틱이 몰고, 결과·초안은 요청 클라에게만 `{"t": "prompt_edit", …}` 로 간다.
    @_cmd("prompt_edit_op", HANDLED)
    async def _cmd_prompt_edit_op(self, client, sess, msg):
        await _fio.server_prompt_edit(self, client, sess, msg.get("op"), msg.get("pane"),
                                      msg.get("text"), msg.get("fallback"), msg.get("_req_token"))

    @_cmd("pipe_pane", HANDLED)
    async def _cmd_pipe_pane(self, client, sess, msg):
        self.pipe_pane(sess, str(msg.get("cmd", "")))

    # ── 팝업 / 레이아웃 영속 ─────────────────────────────────────────────
    @_cmd("popup_open", HANDLED)     # popup_open 이 broadcast
    async def _cmd_popup_open(self, client, sess, msg):
        self.popup_open(sess, str(msg.get("cmd", "")),
                        want_w=msg.get("w"), want_h=msg.get("h"),
                        title=msg.get("title"))

    @_cmd("popup_close", HANDLED)    # popup_close 가 broadcast
    async def _cmd_popup_close(self, client, sess, msg):
        self.popup_close(sess)

    @_cmd("save_layout", HANDLED)
    async def _cmd_save_layout(self, client, sess, msg):
        ok = self.save_layout()
        await self._send_to(client, {"t": "captured",
                                     "chars": 1 if ok else 0})

    @_cmd("restore_layout", HANDLED)
    async def _cmd_restore_layout(self, client, sess, msg):
        self.restore_layout()
        await self._send_full(client)

    @_cmd("list_layouts", HANDLED)
    async def _cmd_list_layouts(self, client, sess, msg):
        await self._send_to(client, {"t": "layouts",
                                     "names": self.list_tab_layouts()})

    @_cmd("save_tab_layout", HANDLED)
    async def _cmd_save_tab_layout(self, client, sess, msg):
        ok = self.save_tab_layout(sess, str(msg.get("name", "")).strip())
        await self._send_to(client, {"t": "captured",
                                     "chars": 1 if ok else 0})

    @_cmd("load_tab_layout", HANDLED)
    async def _cmd_load_tab_layout(self, client, sess, msg):
        if self.load_tab_layout(sess, str(msg.get("name", "")).strip(),
                                new_tab=bool(msg.get("new"))):
            for c in [x for x in self.clients if x.session is sess]:
                await self._send_full(c)

    # ── 조회 요청(회신 타입 고정) ────────────────────────────────────────
    @_cmd("tab_preview", HANDLED)
    async def _cmd_tab_preview(self, client, sess, msg):
        wid, on = msg.get("wid"), msg.get("on")
        if type(wid) is not int or type(on) is not bool:
            return
        if not on:
            if client.preview_wid == wid:
                client.preview_wid = None
            return
        tab = sess.tab_by_wid(wid)
        if tab is None or tab is sess.active_tab:
            return
        client.preview_wid = wid
        preview = self._tab_preview_msg(client, sess, tab, time.monotonic(), force=True)
        await self._send_to(client, preview)

    @_cmd("request_tree", HANDLED)
    async def _cmd_request_tree(self, client, sess, msg):
        await self._send_to(client, self._tree_msg())

    @_cmd("request_redraw", HANDLED)
    async def _cmd_request_redraw(self, client, sess, msg):
        # 화면 전체 강제 재그리기(§2.12, redraw/refresh 명령·prefix r). ① 각 패널
        # PTY 에 SIGWINCH 를 유발해 alt-screen 앱이 현재 화면을 전체 repaint 하게
        # 하고(스냅샷 갱신) ② 요청 클라에 layout+screen 전체 프레임을 다시 보낸다
        # (stale 스냅샷 교체). 원격 보기 중엔 _handle_cmd 의 릴레이 라우팅이 먼저
        # 잡아 업스트림으로 릴레이하므로 여기 로컬 경로엔 오지 않는다.
        # pytmux-710: `scope: "window"` 는 탭 전환이 저절로 보내는 요청이다 — 새로 보이는
        # 탭의 패널만 흔든다. 전 탭을 흔들면 안 보이는 탭의 앱까지 전부 다시 그려 서버
        # 루프와 pty-host 가 그 출력을 소화하느라 전환 화면이 늦게 정착했다. 사람이 친
        # `redraw` 는 종전대로 전부다.
        win = sess.active_window if (
            msg.get("scope") == "window" and sess is not None) else None
        if win is not None:
            self._nudge_window_for_switch(win)
        else:
            self._induce_redraw_all()
        await self._send_full(client)

    @_cmd("request_version", HANDLED)
    async def _cmd_request_version(self, client, sess, msg):
        # version 명령 팝업: 이 서버가 로드한 코드 버전(p4 CL)·업타임·pid 회신.
        # 클라가 자기 버전/업타임과 합쳐 팝업을 띄운다.
        await self._send_to(client, {
            "t": "version", "version": self._code_version,
            "uptime": time.time() - self._boot_time, "pid": os.getpid()})

    @_cmd("request_restart_check", HANDLED)
    async def _cmd_request_restart_check(self, client, sess, msg):
        # restart-check 드라이런: 작업 보존 재시작 안전성 점검 결과 회신(부작용 없음).
        rep = self.restart_check()
        rep["t"] = "restart_check"
        await self._send_to(client, rep)

    # (`set_claude_account` — 활성 패널 Claude 계정 수동 지정 — 은 pytmux-885 에서 걷었다. 옛
    #  클라가 보내면 표에 없는 action 의 규약대로 조용히 무시된다.)

    # ── 크기 / 탭 ────────────────────────────────────────────────────────
    @_cmd("resize", FULL)
    async def _cmd_resize(self, client, sess, msg):
        self.resize_split(sess, msg.get("split_id"), msg.get("ratio", 0.5))

    @_cmd("resize_dir", FULL)
    async def _cmd_resize_dir(self, client, sess, msg):
        self.resize_dir(sess, msg.get("dir"), msg.get("cells", 3))

    @_cmd("new_window", FULL)
    async def _cmd_new_window(self, client, sess, msg):
        # cmd 는 **그 탭에서 바로 실행할 명령**이다(없으면 종전대로 셸만 — pytmux-137).
        # 클라가 `esc c`(Claude Code 탭)로 보내는 칸이고, 값은 그쪽 설정
        # (`claude-command`)이 정한다. 서버가 실행 파일 이름을 아는 척하지 않는다.
        #
        # ⛔ **이 한 줄을 지우면 아무 소리가 안 난다.** 서버는 모르는 칸을 그냥 안
        # 읽으므로 `esc c` 는 그대로 「셸 탭이 열린다」로 보이고, 클라·와이어·
        # `servertree.new_window` 는 전부 멀쩡한 채다. 실제로 CL 71673 이 이 줄을
        # 곁다리로 되돌려(그 CL 의 관심사는 mdir·ncd 였다) 2026-08-11부터 기능이
        # 죽어 있었다 — 잡은 것은 `test_new_window_wire_carries_the_command` 다.
        self.new_window(sess, path=msg.get("path"), cmd=msg.get("cmd"))

    @_cmd("next_window", FULL)
    async def _cmd_next_window(self, client, sess, msg):
        previous = sess.active_tab
        self.select_window(sess, (sess.active_index + 1) % len(sess.tabs))
        return msg.get("redraw") is True and sess.active_tab is not previous

    @_cmd("prev_window", FULL)
    async def _cmd_prev_window(self, client, sess, msg):
        previous = sess.active_tab
        self.select_window(sess, (sess.active_index - 1) % len(sess.tabs))
        return msg.get("redraw") is True and sess.active_tab is not previous

    @_cmd("select_window", FULL)
    async def _cmd_select_window(self, client, sess, msg):
        # 원격(병합 전역) index 진입·로컬 복귀 라우팅은 _handle_cmd 프롤로그가 이미
        # 처리했다 — 여기 오는 건 로컬 탭 선택뿐.
        idx = msg.get("index", 0)
        # wid(Tab 의 안정 id)가 실려 있으면 그걸로 재확인한다: 클라가 번호→index 를
        # 계산한 시점과 이 커맨드가 여기서 처리되는 시점 사이 다른 클라이언트의 탭
        # 생성/삭제/이동으로 sess.tabs 가 _reindex 돼 있으면, 그 옛 index 는 이제
        # 다른 탭을 가리킬 수 있다(제보: ESC+6 눌렀는데 간헐적으로 7번 탭이 열림 —
        # index 는 위치값이라 _reindex 마다 재할당되는데, ESC+숫자 경로는 그 위치값을
        # 사람이 번호를 고르는 동안(레이스 구간) 그대로 들고 있었다). wid 로 같은 탭을
        # 다시 찾아 그 자리의 **현재** index 를 쓴다 — 그 사이 탭이 닫혔으면(못 찾으면)
        # 클라가 계산 당시 보냈던 index 로 폴백(구버전 클라 호환도 겸함).
        if wid := msg.get("wid"):
            for i, t in enumerate(sess.tabs):
                if getattr(t, "wid", None) == wid:
                    idx = i
                    break
        previous = sess.active_tab
        self.select_window(sess, idx)
        return msg.get("redraw") is True and sess.active_tab is not previous

    @_cmd("last_window", FULL)
    async def _cmd_last_window(self, client, sess, msg):
        previous = sess.active_tab
        self.last_window(sess)
        return msg.get("redraw") is True and sess.active_tab is not previous

    @_cmd("move_window", FULL)
    async def _cmd_move_window(self, client, sess, msg):
        self.move_window(sess, int(msg.get("index", 0)))

    @_cmd("swap_window", FULL)
    async def _cmd_swap_window(self, client, sess, msg):
        self.swap_window(sess, int(msg.get("index", 0)))

    @_cmd("move_tab", FULL)
    async def _cmd_move_tab(self, client, sess, msg):
        self.move_tab(sess, int(msg.get("index", 0)),
                      int(msg.get("to", 0)))

    @_cmd("move_current_tab", FULL)
    async def _cmd_move_current_tab(self, client, sess, msg):
        self.move_current_tab(sess, str(msg.get("where", "")))

    @_cmd("set_pinned", FULL)
    async def _cmd_set_pinned(self, client, sess, msg):
        # 항목7: 탭 고정/해제. index 없으면 활성 탭. value 미지정이면 토글.
        idx = msg.get("index")
        idx = sess.active_index if idx is None else int(idx)
        if idx >= len(sess.tabs):
            # §12 ①: 원격(병합) 탭 핀 — per-link 다운스트림 로컬 집합(업스트림
            # 비전파). 핀은 보는 쪽 탭바 레이아웃 문제라 로컬에서만 토글한다.
            self.set_remote_pinned(sess, idx, msg.get("value"))
        elif "value" in msg:
            self.set_pinned(sess, idx, bool(msg.get("value")))
        else:
            self.toggle_pin(sess, idx)

    # ── 배치(arrange) ────────────────────────────────────────────────────
    @_cmd("zoom", FULL)
    async def _cmd_zoom(self, client, sess, msg):
        self.toggle_zoom(sess)

    @_cmd("select_layout", FULL)
    async def _cmd_select_layout(self, client, sess, msg):
        self.select_layout(sess, msg.get("preset", "tiled"))

    @_cmd("cycle_layout", FULL)
    async def _cmd_cycle_layout(self, client, sess, msg):
        self.cycle_layout(sess)

    @_cmd("rotate", FULL)
    async def _cmd_rotate(self, client, sess, msg):
        self.rotate_panes(sess, bool(msg.get("forward", True)))

    @_cmd("swap_pane", FULL)
    async def _cmd_swap_pane(self, client, sess, msg):
        if await self._content_refuse(client, sess):
            return
        self.swap_pane(sess, bool(msg.get("forward", True)))

    @_cmd("swap_pane_to", FULL)
    async def _cmd_swap_pane_to(self, client, sess, msg):
        if await self._content_refuse(client, sess):
            return
        self.swap_pane_ids(sess, int(msg.get("id", -1)),
                           int(msg.get("to_id", -1)))

    @_cmd("break_pane", FULL)
    async def _cmd_break_pane(self, client, sess, msg):
        if await self._content_refuse(client, sess):
            return
        self.break_pane(sess)

    @_cmd("join_pane", FULL)
    async def _cmd_join_pane(self, client, sess, msg):
        # src(끌어온 탭 인덱스) 지정 가능(#19 탭→패널 드래그). 미지정이면 직전 탭.
        si = msg.get("src")
        si = _int(si, -1) if si is not None else (sess.active_index - 1) % max(1, len(sess.tabs))
        src_win = sess.tabs[si].window if 0 <= si < len(sess.tabs) else None
        if await self._content_refuse(client, sess, src_win):
            return
        self.join_pane(sess, src_index=msg.get("src"),
                       orient=msg.get("orient", "tb"))

    @_cmd("move_pane_to_tab", FULL)
    async def _cmd_move_pane_to_tab(self, client, sess, msg):
        # 헤더 드래그 pick-up → 다른 탭에 드롭(#1): id 패널을 to 탭으로 옮긴다.
        ti = _int(msg.get("to"), -1)
        dst_win = sess.tabs[ti].window if 0 <= ti < len(sess.tabs) else None
        if await self._content_refuse(client, sess, dst_win):
            return
        self.move_pane_to_tab(sess, int(msg.get("id", -1)),
                              int(msg.get("to", -1)))

    # ── 이름 / 모니터 / 옵션 ─────────────────────────────────────────────
    @_cmd("rename_window", FULL)
    async def _cmd_rename_window(self, client, sess, msg):
        self.rename_window(sess, str(msg.get("name", "")).strip())

    @_cmd("set_auto_rename", FULL)
    async def _cmd_set_auto_rename(self, client, sess, msg):
        self.set_auto_rename(sess, msg.get("value"))

    @_cmd("set_monitor", FULL)
    async def _cmd_set_monitor(self, client, sess, msg):
        self.set_monitor(sess, msg.get("which", "activity"), msg.get("value"))

    @_cmd("set_single_border", FULL)
    async def _cmd_set_single_border(self, client, sess, msg):
        self.set_single_border(msg.get("value"))

    @_cmd("set_window_size", FULL)
    async def _cmd_set_window_size(self, client, sess, msg):
        # 세션 공유 격자 크기 규칙(smallest|latest|largest, tmux window-size 동형).
        # value=None 이면 순환 토글. 공유 크기가 바뀌므로 같은 세션 전 클라를 새
        # 규칙으로 다시 미러링해 즉시 발효(작은 코-뷰어는 latest/largest 에서 crop).
        # 요청 클라는 이 루프 + 테이블 FULL 로 두 번 받지만(체인 시절과 동일) 무해.
        self.set_window_size(msg.get("value"))
        for c in [x for x in self.clients if x.session is sess]:
            try:
                await self._send_full(c)
            except Exception:
                self._log_error("send_full(set_window_size)")

    @_cmd("set_win_mouse_motion", FULL)
    async def _cmd_set_win_mouse_motion(self, client, sess, msg):
        # Windows any-motion 패스스루 토글(HANDOFF §10-H). 광고 mouse 레벨이
        # 바뀌므로 레이아웃을 다시 방송해 즉시 발효시킨다.
        self.set_win_mouse_motion(msg.get("value"))
        self._broadcast_session(sess)

    @_cmd("set_coalesce", FULL)
    async def _cmd_set_coalesce(self, client, sess, msg):
        self.set_coalesce_repaints(msg.get("value"))

    @_cmd("set_nest_auto_attach", FULL)
    async def _cmd_set_nest_auto_attach(self, client, sess, msg):
        # 원격 중첩 자동 승격 토글(NESTED_ATTACH ㉢) — 서버 내부 동작이라 클라
        # 렌더 변화 없음. value=None 이면 반전(클라 toggle).
        self.set_nest_auto_attach(msg.get("value"))

    @_cmd("set_exit_empty", FULL)
    async def _cmd_set_exit_empty(self, client, sess, msg):
        # tmux exit-empty 동형 토글(§10-10) — 서버 내부 동작이라 클라 렌더 변화
        # 없음. value=None 이면 반전(클라 toggle).
        self.set_exit_empty(msg.get("value"))

    @_cmd("set_exit_bang", FULL)
    async def _cmd_set_exit_bang(self, client, sess, msg):
        # Claude 입력칸 `exit!` 처리 토글(pytmux-801) — 서버 입력 경로의 동작이라 렌더
        # 변화 없음. FULL 재동기는 설정 화면 현재값(status.exit_bang)을 위해서다.
        self.set_exit_bang(msg.get("value"))

    @_cmd("set_prompt_history_bar", FULL)
    async def _cmd_set_prompt_history_bar(self, client, sess, msg):
        # Claude 패널 고정 프롬프트 바(pytmux-801) — 클라가 그리는 바라 FULL 재동기가 곧
        # 반영이다(status.prompt_history_bar).
        self.set_prompt_history_bar(msg.get("value"))

    # 디렉토리별 이름 동기화(namesync · pytmux-1056)의 옛 액션 셋 — 위 `_retired_request` 한 길로
    # 답한다(은퇴 표 `cmdmap.RETIRED_NAMESYNC_REQUESTS`). 표에서 줄을 지우면 표에 없는 action 의
    # 규약대로 **조용히** 무시되고, 옛 판 클라에서 `:namesync`·`namesync-auto` 를 친 사람은 왜 안
    # 먹는지 모른다. 규칙을 읽지도 쓰지도 않는다 — 저장된 `namesync_rules` 는 그대로다.

    @_cmd("set_namesync_auto", FULL)
    async def _cmd_set_namesync_auto(self, client, sess, msg):
        """이름 자동 통일 토글 — **은퇴했다**(pytmux-1056). 옛 클라(설정 판 줄 · `namesync-auto`)가
        보내면 안내로 답한다. disposition 은 종전 그대로 `FULL`(안내 다음의 재동기는 무해하다)."""
        await self._retired_request(client, "set_namesync_auto")

    @_cmd("namesync_get", HANDLED)
    async def _cmd_namesync_get(self, client, sess, msg):
        """규칙 편집기 열기 요청 — **은퇴했다**(pytmux-1056). 옛 정본 클라의 `:namesync` 가 보낸다.
        종전 회신 `namesync_config` 대신 안내가 간다(그 클라는 편집기를 열지 않는다)."""
        await self._retired_request(client, "namesync_get")

    @_cmd("namesync_set", HANDLED)
    async def _cmd_namesync_set(self, client, sess, msg):
        """규칙 저장 요청 — **은퇴했다**(pytmux-1056). 실린 `rules` 는 버린다(저장하지 않는다)."""
        await self._retired_request(client, "namesync_set")

    @_cmd("set_claude_restore", FULL)
    async def _cmd_set_claude_restore(self, client, sess, msg):
        # 재시작 뒤 Claude 세션 자동 리줌(pytmux-974) — 렌더 변화 없음. FULL 재동기는 설정 화면
        # 현재값(status.claude_restore)을 위해서다.
        self.set_claude_restore(msg.get("value"))

    @_cmd("set_history_limit", FULL)
    async def _cmd_set_history_limit(self, client, sess, msg):
        # tmux history-limit 동형(pytmux-789) — 새 패널부터 발효, 서버가 접어 영속한다.
        self.set_history_limit(msg.get("value"))

    @_cmd("set_vt_parser", FULL)
    async def _cmd_set_vt_parser(self, client, sess, msg):
        # VT 파서 백엔드("pyte"|"native") 선택. 재시작 시 발효(라이브 패널 즉시
        # 변화 없음) — 서버가 opts.json 영속. 클라가 발효 시점을 안내한다.
        self.set_vt_parser(msg.get("value"))

    # ── 윈도우 / 세션 종료 ───────────────────────────────────────────────
    async def _ask_close_tab(self, client, sess, msg, action) -> bool:
        """pytmux-1006: 명령으로 친 kill-tab·close-tab — 탭의 패널 중 앱이 도는 것이 있으면
        확인 판을 보내고 True(닫지 않는다). `ask` 가 없거나 셸뿐이면 False."""
        tab = sess.active_tab
        if msg.get("ask") is not True or tab is None:
            return False
        procs = await self._close_busy_procs(tab.window.panes())
        if not procs or not self._close_target_alive(sess, tab.wid):
            return False
        # 기다리는 사이 활성 탭이 바뀌었으면 «그 탭»을 묻는다 — 답에서도 wid 로 찾는다.
        await self._ask_close(client, action, procs, wid=tab.wid,
                              token=msg.get("_req_token"))
        return True

    @_cmd("kill_window", HANDLED)
    async def _cmd_kill_window(self, client, sess, msg):
        if await self._ask_close_tab(client, sess, msg, "kill_window"):
            return
        self.kill_window(sess)
        await self._after_window_closed(client, sess)

    @_cmd("close_window", HANDLED)
    async def _cmd_close_window(self, client, sess, msg):
        if await self._ask_close_tab(client, sess, msg, "close_window"):
            return
        await self._close_window_now(client, sess)

    async def _close_window_now(self, client, sess):
        # close-tab(pytmux-722): kill_window 와 같되 앱·셸·손자까지 끝낸다. 원격 탭을 보는
        # 클라의 것은 여기 오기 전에 상류로 중계된다(pytmux-1113) — 상류의 이 자리가 닫는다.
        shell_only = self.close_window(sess) or 0
        await self._after_window_closed(client, sess)
        if shell_only:
            # pytmux-727: 일부 패널은 셸만 끝냈다 — 앱·손자가 남았을 수 있음을 말한다.
            await self._send_to(client, {
                "t": "notice", "sev": "warn",
                "key": "msg.close_tab_shell_only", "kw": {"n": shell_only},
                "text": f"탭을 닫았지만 패널 {shell_only}개는 셸만 끝냈습니다 — "
                        "그 안의 앱·자식 프로세스가 남았을 수 있습니다",
            })

    async def _after_window_closed(self, client, sess):
        if sess.name not in self.sessions:
            # 세션의 마지막 윈도우였음 → 다른 세션으로 옮기거나 종료
            if self.sessions:
                client.session = next(iter(self.sessions.values()))
                await self._send_full(client)
            elif self.exit_empty:
                self._notify_no_sessions()
            # exit_empty=off: 서버 유지(§10-10). client.session 은 이미 _drop_session
            # 이 None 으로 재배정했다 — 다음 new_window 릴레이가 새 세션을 만든다
            # (serverio._handle_cmd).
            return
        await self._send_full(client)

    @_cmd("rename_session", FULL)
    async def _cmd_rename_session(self, client, sess, msg):
        self.rename_session(sess, str(msg.get("name", "")).strip())

    @_cmd("new_session", HANDLED)
    async def _cmd_new_session(self, client, sess, msg):
        new = self.new_session(client.cols, client.rows,
                               str(msg.get("name", "")).strip() or None)
        client.session = new
        await self._send_full(client)

    @_cmd("switch_session", HANDLED)
    async def _cmd_switch_session(self, client, sess, msg):
        self.switch_session(client, str(msg.get("name", "")).strip())
        await self._send_full(client)

    @_cmd("detach_others", HANDLED)
    async def _cmd_detach_others(self, client, sess, msg):
        for c in list(self.clients):
            if c is not client and c.session is sess:
                await self._send_to(c, {"t": "bye"})

    @_cmd("kill_session", HANDLED)
    async def _cmd_kill_session(self, client, sess, msg):
        name = str(msg.get("name") or sess.name)
        self.kill_session(name)
        if not self.sessions:
            if self.exit_empty:
                self._notify_no_sessions()
            # exit_empty=off: 서버 유지(§10-10) — 위 kill_session→_drop_session 이
            # 이미 관련 클라를 session=None 으로 재배정했다.
            return
        for c in self.clients:
            await self._send_full(c)

    @_cmd("kill_server", HANDLED)
    async def _cmd_kill_server(self, client, sess, msg):
        sessionrestore.stopping(self, "kill")
        self._notify_no_sessions()

    @_cmd("restart_server", HANDLED)
    async def _cmd_restart_server(self, client, sess, msg):
        # 작업 보존 재시작(re-exec). 셸/PTY 보존(docs/internal/RESTART_SCENARIO.md).
        self.restart_server()


# ── 기능 명령(pytmux-809 S10) ─────────────────────────────────────────────────
#
# 종전에는 표에 없는 action 이 `serverio._dispatch_plugin_cmd` 로 떨어져 레지스트리 훅 둘
# (`server_command` → `handle_server_request`)을 탔고, 응답 방식은 훅이 돌려준 **지시 문자열**이
# 정했다 — 표가 데이터로 선언하는 코어 명령과 같은 일을 하는 길이 둘이었다. 이제 기능 액션도 이
# 표의 정식 줄이고 응답 방식을 **여기서 선언한다**(주인 함수는 `featurecalls_io`):
#
#   'handled'   → HANDLED
#   'send_full' → FULL
#   'broadcast' → FULL + 핸들러가 먼저 `_broadcast_session(sess)` (종전 `_dispatch_plugin_cmd`
#                 와 같은 차례 — 세션 전 클라에 새 권위값 status, 그다음 요청 클라 full)
#   DYNAMIC     → 기능이 실행 시점에 위 셋 중 하나를 정한다(`ph_scroll_to`: 점프 성공이면
#                 broadcast, 실패면 알림만 보내고 handled)
#
# 기능 쪽 `server_command` 는 여전히 지시를 돌려준다(그 모양은 S13 에서 걷는다). 핸들러는 그
# 지시가 표의 선언과 **같은지** 잰다 — 어긋나면 DYNAMIC 의 잘못된 반환과 같은 이유로 던진다
# (조용히 넘기면 "응답을 아예 안 보냄"이라는 새 침묵 경로가 된다 · handle_client 가 잡아
# error.log 에 남기고 세션은 유지된다).
#
# 회신형(종전 `handle_server_request`)은 HANDLED 이고 회신을 `_send_request_reply` 로 보낸다.
# 원격 보기에서 상류로 중계되는 기능 액션(8개)은 `serverremote._REMOTE_RELAY_ACTIONS` 에 적혀
# 있다 — 중계 판정은 표보다 **먼저**(serverio `_handle_cmd`) 일어난다.

_DIRECTIVE_DISP = {"handled": HANDLED, "send_full": FULL, "broadcast": FULL}

#: (action, 선언한 지시 또는 DYNAMIC, 주인 함수 `featurecalls_io.*_command`)
_FEATURE_COMMANDS = (
    # claude — 권한모드 팝업·자동 개입 토글·프롬프트 점프·/clear 큐
    # (토큰 동기화 `token_sync` 는 pytmux-883 에서 걷었다 — 옛 클라가 보내면 표에 없는 action 의
    #  규약대로 조용히 무시된다.)
    ("set_claude_perm_mode", "handled", _fio.claude_command),
    ("set_claude_auto_redraw", "send_full", _fio.claude_command),
    ("set_claude_auto_yes", "send_full", _fio.claude_command),
    ("refresh_usage", "send_full", _fio.claude_command),
    # (`set_token_debug` 는 pytmux-885 에서 토큰 회계 진단 로그와 함께 걷었다 — 옛 클라가 보내면
    #  표에 없는 action 의 규약대로 조용히 무시된다.)
    ("jump_prompt", "send_full", _fio.claude_command),
    ("set_prompt_clear", "send_full", _fio.claude_command),
    ("set_prompt_clear_message", "handled", _fio.claude_command),
    ("pc_queue_add", "send_full", _fio.claude_command),
    ("pc_queue_clear", "send_full", _fio.claude_command),
    # prompthistory — 미리보기 줄 수 · 이력 점프
    ("set_ph_max_lines", "broadcast", _fio.prompthistory_command),
    ("ph_scroll_to", DYNAMIC, _fio.prompthistory_command),
    # ime — 한/영 배지 토글
    ("set_ime_indicator", "broadcast", _fio.ime_command),
    # ime — 한/영 자동 전환 모드(pytmux-868 · off/suggest/on)
    ("set_ime_autoswitch", "broadcast", _fio.ime_command),
    ("set_ime_autoswitch_mode", "broadcast", _fio.ime_command),
    # blocks — 셸 통합 자동 주입 끄기(pytmux-791)
    ("set_shell_integration", "broadcast", _fio.blocks_command),
    # (rec — PTY 출력 캡처 토글 `set_capture` — 은 pytmux-930 에서 REC 와 함께 은퇴했다. 그 줄은
    #  기능 명령이 아니라 코어 표의 은퇴 안내 핸들러 `_cmd_set_capture` 가 받는다.)
)

#: (action, 주인 함수 `featurecalls_io.*_request`) — 회신 dict · awaitable · None(회신 없음).
_FEATURE_REQUESTS = (
    # (namesync_get·namesync_set 은 pytmux-1056 에서 이름 동기화와 함께 은퇴했다. 그 줄은 기능
    #  요청이 아니라 코어 표의 은퇴 안내 핸들러 `_cmd_namesync_get`·`_cmd_namesync_set` 이 받는다.)
    ("claude_list_sessions", _fio.resume_request),
    ("claude_resume_session", _fio.resume_request),
    # (request_mdir_list·_op·_view·_arc 는 pytmux-1057 에서 파일 관리자와 함께 은퇴했다. 그 줄은
    #  기능 요청이 아니라 코어 표의 은퇴 안내 핸들러 `_cmd_request_mdir_*` 가 받는다.)
    ("request_nc_list", _fio.ncd_request),
    ("request_nc_find", _fio.ncd_request),
    ("request_p4_changes", _fio.p4changes_request),
    ("request_p4_describe", _fio.p4changes_request),
)


async def _send_request_reply(self, client, msg, resp):
    """회신형 기능 요청의 회신을 요청 클라에게 보낸다(종전 `_dispatch_plugin_cmd` 뒷절 그대로).

    - awaitable(코루틴/Future)이면 여기서 기다린다 — ncd·p4 는 파일시스템·서브프로세스를
      executor 로 넘겨 단일 asyncio 루프가 멎지 않게 한다.
    - None 이면 보내지 않는다(`claude_resume_session` 처럼 부수효과만 있는 요청).
    - 원격 페더레이션 §4.1: 릴레이된 요청이 `_req_token` 을 실어 왔으면 회신에 echo 한다 —
      다운스트림 `_remote_reader` 가 요청한 그 클라에만 전달한다."""
    import inspect
    if inspect.isawaitable(resp):
        resp = await resp
    if resp is None:
        return
    if isinstance(resp, dict) and msg.get("_req_token") is not None:
        resp["_req_token"] = msg["_req_token"]
    await self._send_to(client, resp)


def _feature_command(action, declared, call):
    disp = DYNAMIC if declared == DYNAMIC else _DIRECTIVE_DISP[declared]

    async def handler(self, client, sess, msg):
        directive = call(self, client, sess, action, msg)
        if directive not in _DIRECTIVE_DISP or (declared != DYNAMIC and directive != declared):
            raise RuntimeError(
                f"기능 명령 {action} 이 표의 선언 {declared!r} 와 다른 지시 {directive!r} 반환")
        if directive == "broadcast":
            self._broadcast_session(sess)   # 세션 전 클라에 새 권위값 status
        return _DIRECTIVE_DISP[directive]   # DYNAMIC 일 때만 디스패처가 읽는다

    handler.__name__ = handler.__qualname__ = f"_cmd_{action}"
    _cmd(action, disp)(handler)


def _feature_request(action, call):
    async def handler(self, client, sess, msg):
        import inspect
        resp = call(self, sess, action, msg)    # 세션 읽기는 여기(루프)에서 끝낸다
        if not inspect.isawaitable(resp):
            await _send_request_reply(self, client, msg, resp)
            return
        # executor 로 나간 일(ncd·p4)의 회신은 **수신 루프 밖에서** 기다린다(pytmux-1068).
        # 종전엔 여기서 await 해 그 클라의 수신 루프가 회신이 올 때까지 다음 프레임 —
        # 키 입력까지 — 을 안 읽었다(ncd 찾기 0.4~1초 · 느린 P4PORT 면 수 초~20초).
        # 회신끼리의 차례는 지금과 같게 둔다: 같은 클라의 앞 회신이 나간 뒤에 보낸다
        # (타이핑 찾기의 옛 질의 회신이 새 질의 회신 뒤에 오면 안 된다).
        previous = getattr(client, "_feature_reply_job", None)

        async def reply():
            if previous is not None and not previous.done():
                await asyncio.wait([previous])
            await _send_request_reply(self, client, msg, resp)   # 떠난 클라면 write_msg 가 False

        client._feature_reply_job = self._spawn(reply(), f"feature_reply:{action}")

    handler.__name__ = handler.__qualname__ = f"_cmd_{action}"
    _cmd(action, HANDLED)(handler)


for _action, _declared, _call in _FEATURE_COMMANDS:
    _feature_command(_action, _declared, _call)
for _action, _call in _FEATURE_REQUESTS:
    _feature_request(_action, _call)
del _action, _declared, _call
