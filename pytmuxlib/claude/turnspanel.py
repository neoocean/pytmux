"""Claude **턴 목록 판** — Tier C 스펙(pytmux-705 · 설계 `pytmux/claude-turns-transcript-panel-design-2026-12-01` §4).

세션 기록(JSONL)을 `turns.TurnFile` 로 묶어 목록 판(`claude-turns` · list)을 내고, `Enter` 로
고른 턴의 상세 글 판(`claude-turn-detail` · text)을 낸다. 두 클라가 같은 스펙을 그린다 —
GUI 는 Tier C 렌더러, 정본은 `clientspec.PluginListScreen`/`_open_plugin_text`.

# 열기

- 명령 `turns`(별칭 `claude-turns`) — 활성 패널.
- 고정 프롬프트 바 클릭(사용자 결정 Q1) — 클라가 `pane=<id>` 를 싣는다.

# 무엇을 안 하나

- 화면 위치로 점프하지 않는다 — fullscreen 은 스크롤을 앱이 쥔다(pytmux-544).
- 원격 탭은 지원하지 않는다(사용자 결정 Q5) — 원격 보기 중 클라의 요청은 상류로 안 넘기고
  이 서버의 패널로 풀리지 않게 `notice` 를 낸다(부르는 쪽 `__init__.plugin_screen`).

UI 무의존 — 서버 프로세스가 읽는다.
"""
from __future__ import annotations

import asyncio
import os
from copy import deepcopy
from weakref import WeakValueDictionary

from pytmuxlib import i18n
from pytmuxlib.pty_backend import run_in_daemon

from . import turns as _turns

#: 여는 이름(명령 · 클릭). 판 id 는 첫 것이다.
NAMES = ("claude-turns", "turns")
LIST_ID = "claude-turns"
DETAIL_ID = "claude-turn-detail"
IDS = (LIST_ID, DETAIL_ID)

#: 패널에 붙는 이어 읽기 캐시 — `{경로: _FileRead}`(짝짓기 후보까지 · 상한 `_CANDIDATES`+1).
_ATTR = "_claude_turns_files"
#: 짝이 어긋날 때 같은 폴더에서 더 볼 최근 세션 파일 수(pytmux-707).
_CANDIDATES = 5
#: 사람이 친 마지막 글을 기록의 최근 몇 턴 안에서 찾나.
_RECENT = 3
_LOADING_DELAY = 0.3
#: 이보다 작은 세션 파일은 «빈 껍데기»로 보고 후보 차례에서 뒤로 민다(실측 1619B).
_STUB_BYTES = 4096
#: 이름 끝이 같은 기록 폴더를 몇 개까지 열어 보나(같은 폴더인지 잴 후보 상한).
_SUFFIX_DIRS = 20
#: 판 상태에 적는 패널 id(동작 프레임에는 패널 칸이 없다 — screenspec.open_spec 머리말).
_STATE_PANE = "claude_turns_pane"
_STATE_SEL = "claude_turns_sel"

#: 줄 앞머리 — 사람이 친 턴이 아닌 줄을 가른다(사용자 결정 Q3 «명령 줄»). 흐린 색은 Tier C 줄
#: 태그에 이름이 없어 후속이다(pytmux-705 코멘트).
_MARK = {"prompt": "", "command": "⌘ ", "notice": "↺ "}

i18n.register({
    "ko": {
        "turns.title": "Claude 턴",
        "turns.hint": "↑↓ 이동 · Enter 상세 · c 턴 복사 · p 프롬프트 · r 답 · Esc 닫기",
        "turns.nothing": "복사할 글이 없다(빈 {what})",
        "turns.conf_sure": "이 패널의 세션",
        "turns.conf_guess": "세션 추정(입력 이력 없음)",
        "turns.conf_unsure": "⚠ 다른 패널의 세션일 수 있음",
        "turns.what_prompt": "프롬프트",
        "turns.what_answer": "답",
        "turns.detail_hint": "↑↓ 스크롤 · Esc 목록으로",
        "turns.detail_title": "턴 #{n}",
        "turns.answer": "──── 답 ────",
        "turns.tools": "──── 도구 {n} ────",
        "turns.interrupted": "(중단됨)",
        "turns.empty": "이 세션에는 아직 턴이 없다",
        "turns.no_pane": "Claude 패널이 아니다 — Claude 가 도는 패널에서 연다",
        "turns.no_file": "이 패널의 Claude 세션 기록을 못 찾았다",
        "turns.meta": "답 {chars}자 · 도구 {tools}",
        "cmd.turns": "Claude 턴 목록 판 — 세션 기록에서 지난 턴을 보고 고른다(별칭 claude-turns)",
    },
    "en": {
        "turns.title": "Claude turns",
        "turns.hint": "↑↓ move · Enter detail · c copy turn · p prompt · r answer · Esc close",
        "turns.nothing": "Nothing to copy (empty {what})",
        "turns.conf_sure": "this pane's session",
        "turns.conf_guess": "session guessed (no input history)",
        "turns.conf_unsure": "⚠ may be another pane's session",
        "turns.what_prompt": "prompt",
        "turns.what_answer": "answer",
        "turns.detail_hint": "↑↓ scroll · Esc back to list",
        "turns.detail_title": "Turn #{n}",
        "turns.answer": "──── answer ────",
        "turns.tools": "──── tools {n} ────",
        "turns.interrupted": "(interrupted)",
        "turns.empty": "No turns in this session yet",
        "turns.no_pane": "Not a Claude pane — open this from a pane running Claude",
        "turns.no_file": "Couldn't find this pane's Claude session transcript",
        "turns.meta": "answer {chars} chars · tools {tools}",
        "cmd.turns": "Claude turn list — browse past turns from the session transcript (alias claude-turns)",
    },
})


def pane_arg(args):
    """`plugin_open` 의 인자에서 패널 id(`pane=<id>` 또는 숫자). 없으면 None(활성 패널)."""
    for a in args or ():
        s = str(a)
        if s.startswith("pane="):
            s = s[5:]
        try:
            return int(s)
        except ValueError:
            continue
    return None


def _pane(sess, pane_id):
    win = getattr(sess, "active_window", None) if sess is not None else None
    if win is None:
        return None
    if pane_id is not None:
        try:
            p = win.pane_by_id(int(pane_id))
        except (TypeError, ValueError):
            p = None
        if p is not None:
            return p
    return getattr(win, "active_pane", None)


class _FileRead:
    def __init__(self, path):
        self.file = _turns.TurnFile(path)
        self.snapshot = None
        self.pending = None

    def _refresh(self):
        # 파서와 이전 스냅샷은 작업 스레드 하나만 만진다. 루프에는 분리된 턴만 건넨다.
        if self.file.refresh() or self.snapshot is None:
            self.snapshot = tuple(deepcopy(self.file.turns))
        return self.snapshot

    async def read(self):
        if self.pending is None or self.pending.done():
            self.pending = run_in_daemon(self._refresh)
        return await asyncio.shield(self.pending)


async def _read_file(server, pane, path):
    # 사전은 루프 소유. 다른 패널도 같은 파일을 요청하면 읽기를 공유하고, 마지막 패널이
    # 닫히면 서버의 약한 참조만으로 파서를 계속 살려 두지 않는다.
    key = os.path.normcase(os.path.abspath(path))
    shared = getattr(server, _ATTR, None)
    if shared is None:
        shared = WeakValueDictionary()
        setattr(server, _ATTR, shared)
    cache = getattr(pane, _ATTR, None)
    if cache is None:
        cache = {}
        setattr(pane, _ATTR, cache)
    if key not in cache:
        if len(cache) >= _CANDIDATES + 1:
            cache.clear()
        reader = shared.get(key)
        if reader is None:
            reader = shared[key] = _FileRead(path)
        cache[key] = reader
    return await cache[key].read()


def _norm(text):
    return " ".join((text or "").split())[:200]


def _last_typed(pane):
    """패널의 입력 추적 이력 마지막 항목(`claude-prompt-history` 가 세운다 · 약하게 읽는다)."""
    hist = getattr(pane, "_ph_history", None)
    if isinstance(hist, list) and hist and isinstance(hist[-1], str):
        return _norm(hist[-1])
    return ""


def _matches(turns, typed):
    """사람이 친 마지막 글이 이 기록의 **최근 몇 턴** 안에 있나.

    마지막 하나만 보지 않는 이유: 방금 친 프롬프트는 기록에 늦게 적힐 수 있다(쓰는 중)."""
    recent = [t for t in turns if t.kind in ("prompt", "command")][-_RECENT:]
    return any(_norm(t.prompt) == typed for t in recent)


def _recorded_cwd(path, max_lines=60):
    """세션 기록에 적힌 Claude 의 cwd(앞부분 줄의 `cwd` 칸 · 없으면 None)."""
    import json
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for i, line in enumerate(fh):
                if i >= max_lines:
                    break
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                if isinstance(ev, dict) and isinstance(ev.get("cwd"), str):
                    return ev["cwd"]
    except OSError:
        return None
    return None


def _same_folder_dirs(cwd):
    """cwd 와 **실제로 같은 폴더**를 다른 이름으로 인코딩한 기록 폴더들(pytmux-708 실측).

    같은 폴더가 칸마다 긴/짧은 이름이 섞인 표기(`C:\\Users\\WOOJIN~1\\…\\p0-work`)로 올 수
    있어 이름을 나열해서는 다 못 잡는다. 그래서 ⑴ 기록 폴더 이름이 cwd 의 마지막 칸으로
    끝나는 것만 보고 ⑵ 그 폴더 최신 기록에 적힌 `cwd` 가 `os.path.samefile` 로 같은 폴더일
    때만 넣는다 — 이름이 아니라 **같은 폴더인지**를 잰다."""
    from . import transcript as _tx
    base = os.path.basename(os.path.normpath(cwd or ""))
    if not base:
        return []
    tail = _tx.encode_project_name(base)
    out = []
    try:
        entries = [e for e in os.scandir(_tx.projects_dir())
                   if e.is_dir() and (e.name == tail or e.name.endswith("-" + tail))]
    except OSError:
        return []
    for e in entries[:_SUFFIX_DIRS]:
        newest = _tx.newest_in_dir(e.path)
        rec = _recorded_cwd(newest) if newest else None
        try:
            if rec and os.path.samefile(rec, cwd):
                out.append(e.path)
        except OSError:
            continue
    return out


def _initial_path(cwd):
    from . import transcript as _tx
    # 첫 비동기 경로 조회가 끝나기 전에는 cwd 폴더에서 먼저 찾는다.
    path = _tx.find_transcript(None, cwd)
    if not path:
        # 원래 이름 폴더에 기록이 없다 — 같은 폴더의 다른 표기 폴더에서 가장 최근 것.
        newest = [p for p in (_tx.newest_in_dir(d) for d in _same_folder_dirs(cwd)) if p]
        try:
            path = max(newest, key=os.path.getmtime) if newest else None
        except OSError:
            path = None
    return path


def _other_paths(path, cwd):
    import glob
    from . import transcript as _tx
    # 후보 폴더 = 찾은 파일의 폴더 + cwd 의 다른 이름(긴/짧은 경로 · 심링크) 폴더.
    dirs = [os.path.dirname(path)]
    for c in (_tx.cwd_variants(cwd) if cwd else ()):
        d = _tx.project_dir_for(c)
        if d not in dirs:
            dirs.append(d)
    for d in (_same_folder_dirs(cwd) if cwd else ()):
        if os.path.normcase(d) not in {os.path.normcase(x) for x in dirs}:
            dirs.append(d)

    def _rank(p):
        # 턴 없는 빈 세션 껍데기(실측 1.6KB · system/session-owner 줄뿐)가 상위를 채워
        # 진짜 세션을 밀어내지 않게, 크기가 있는 파일을 먼저 본다.
        return (os.path.getsize(p) > _STUB_BYTES, os.path.getmtime(p))
    try:
        others = sorted((p for d in dirs for p in glob.glob(os.path.join(d, "*.jsonl"))
                         if os.path.normcase(p) != os.path.normcase(path)),
                        key=_rank, reverse=True)[:_CANDIDATES]
    except OSError:
        others = []
    return others


async def _resolve(server, pane, path, cwd, typed):
    if not path:
        return None, (), "", "turns.no_file"
    found = await _read_file(server, pane, path)
    if typed and _matches(found, typed):
        return path, found, "sure", ""
    if not typed and found:
        return path, found, "guess", ""
    for cand in await run_in_daemon(_other_paths, path, cwd):
        other = await _read_file(server, pane, cand)
        if typed and _matches(other, typed):
            return cand, other, "sure", ""
        if not typed and other:
            return cand, other, "guess", ""
    return path, found, ("unsure" if typed else "guess"), ""


def _hhmm(at):
    """ISO 시각 → 지역 `HH:MM`(못 읽으면 빈칸)."""
    if not at:
        return ""
    try:
        from datetime import datetime
        dt = datetime.fromisoformat(at.replace("Z", "+00:00"))
        return dt.astimezone().strftime("%H:%M")
    except (ValueError, OverflowError, OSError):
        return ""


def _label(turn):
    first = _turns._one_line(turn.prompt) or "…"
    mark = _MARK.get(turn.kind, "")
    tail = f"  {i18n.t('turns.interrupted')}" if turn.interrupted else ""
    return f"{mark}{first}{tail}"


def _list_spec(pane_id, selected, path, found, conf, why):
    head = f"{os.path.basename(path)} · {i18n.t('turns.conf_' + conf)}" if path else ""
    rows = []
    for i, t in enumerate(found or ()):
        rows.append({
            "key": f"{pane_id}:{i}",
            "label": _label(t),
            "more": [],
            "cols": [str(i + 1), _hhmm(t.at),
                     i18n.t("turns.meta", chars=len(t.answer), tools=len(t.tools))],
        })
    sel = len(rows) - 1 if selected is None else int(selected)
    note = "" if rows else i18n.t(why or "turns.empty")
    return {
        "t": "plugin_screen", "id": LIST_ID, "kind": "list",
        "title": i18n.t("turns.title"), "hint": i18n.t("turns.hint"),
        "scroll_hint": "", "head": head, "tabs": [],
        "rows": rows, "text": "", "note": note,
        "selected": max(0, min(sel, len(rows) - 1)),
        "keys": {"enter": "detail", "c": "copy", "p": "copy-prompt", "r": "copy-answer"},
        "i18n": {},
    }


def detail_text(turn) -> str:
    """상세 글 판의 본문 — 프롬프트 전문 · 답 전문 · 도구 목록."""
    parts = [turn.prompt]
    if turn.interrupted:
        parts.append(i18n.t("turns.interrupted"))
    if turn.answer:
        parts += ["", i18n.t("turns.answer"), turn.answer]
    if turn.tools:
        parts += ["", i18n.t("turns.tools", n=len(turn.tools))]
        for tool in turn.tools:
            line = f"[{tool.state}] {tool.name}"
            if tool.summary:
                line += f"  {tool.summary}"
            parts.append(line)
    return "\n".join(parts)


def _split_key(key):
    try:
        pane_s, idx_s = str(key).split(":", 1)
        return int(pane_s), int(idx_s)
    except (TypeError, ValueError):
        return None, -1


def _detail_spec(found, why, index):
    turn = found[index] if found and 0 <= index < len(found) else None
    return {
        "t": "plugin_screen", "id": DETAIL_ID, "kind": "text",
        "title": i18n.t("turns.detail_title", n=index + 1),
        "hint": i18n.t("turns.detail_hint"),
        "scroll_hint": "", "head": "", "tabs": [], "rows": [],
        "text": detail_text(turn) if turn is not None else "",
        "note": "" if turn is not None else i18n.t(why or "turns.empty"),
        "selected": 0, "keys": {}, "i18n": {},
    }


#: 복사 동작 → 무엇을 담나(pytmux-706). 턴 전체 = 상세 판에 보이는 글 그대로.
_COPY = {"copy": "turn", "copy-prompt": "prompt", "copy-answer": "answer"}

#: 클립보드 한 번의 상한(글자). 넘으면 자른다 — 붙여넣을 곳이 멎지 않게.
MAX_CLIP = 1_000_000


def copy_text(turn, what) -> str:
    if what == "prompt":
        return turn.prompt
    if what == "answer":
        return turn.answer
    return detail_text(turn)


def _copy_reply(found, pane_id, index, do):
    """복사 — 판은 그대로 두고 **그 클라에게만** 클립보드 글을 보낸다.

    `clipboard` 메시지에 `src:"user"` 를 싣는다: 두 클라는 그것을 드래그 복사와 같은 길
    (페이스트 버퍼 + OS 클립보드 + «N자 복사됨»)로 받고 `set-clipboard off` 에 막지 않는다
    (사용자 결정 Q2). 원문이라 줄 펴기(copy-unwrap)를 안 탄다."""
    import base64
    if not found or not (0 <= index < len(found)):
        return None
    what = _COPY[do]
    text = copy_text(found[index], what)[:MAX_CLIP]
    if not text.strip():
        label = i18n.t("turns.what_answer" if what == "answer" else "turns.what_prompt")
        return {"t": "notice", "sev": "warn", "key": "turns.nothing", "kw": {"what": label},
                "text": i18n.t("turns.nothing", what=label)}
    return [{"t": "clipboard", "pane": int(pane_id or 0), "src": "user",
             "data": base64.b64encode(text.encode("utf-8")).decode("ascii")}]


def screen(server, sess, req):
    do, sid = req.get("do"), req.get("id")
    state = req.get("state")
    if sid == LIST_ID and do == "close":
        return {"t": "plugin_screen_close", "id": LIST_ID}
    pane_id, index = _split_key(req.get("input"))
    if do == "open":
        pane_id = pane_arg(req.get("args"))
    elif pane_id is None and isinstance(state, dict):
        pane_id = state.get(_STATE_PANE)
    listing = do == "open" or (sid == DETAIL_ID and do == "close")
    if not listing and not (sid == LIST_ID and index >= 0 and (do == "detail" or do in _COPY)):
        return None

    win = getattr(sess, "active_window", None)
    pane = _pane(sess, pane_id)
    pane_id = pane.id if pane is not None else pane_id
    selected = state.get(_STATE_SEL) if do == "close" and isinstance(state, dict) else None
    if isinstance(state, dict):
        if listing and pane is not None:
            state[_STATE_PANE] = pane_id
        if do == "detail":
            # 누른 차례로 적는다 — 읽기가 끝난 차례로 적으면 닫은 판의 늦은 응답이 새 판의 자리를 바꾼다.
            state[_STATE_SEL] = index

    def _reply(path, found, conf, why):
        if listing:
            return _list_spec(pane_id, selected, path, found, conf, why)
        if do == "detail":
            return _detail_spec(found, why, index)
        return _copy_reply(found, pane_id, index, do)

    if pane is None or not getattr(pane, "_claude", None):
        return _reply(None, (), "", "turns.no_pane")

    try:
        path = server._xc_resolve_path(pane)
    except Exception:
        path = None
    path = path if isinstance(path, str) and path else None
    try:
        cwd = server._pane_cwd(pane)
    except Exception:
        cwd = None
    cwd = cwd if isinstance(cwd, str) else None
    typed = _last_typed(pane)
    session_id = getattr(pane, "_claude_session_id", None)
    epoch = getattr(pane, "_xc_resolve_epoch", 0)

    primary = path

    async def read():
        nonlocal primary
        if not primary and cwd:
            primary = await run_in_daemon(_initial_path, cwd)
        return await _resolve(server, pane, primary, cwd, typed)

    def current(resolved=None):
        current_path = getattr(pane, "_xc_path", path)
        return (sess.active_window is win and win.pane_by_id(pane_id) is pane
                and bool(getattr(pane, "_claude", None))
                and getattr(pane, "_claude_session_id", None) == session_id
                and getattr(pane, "_xc_resolve_epoch", 0) == epoch
                and (current_path == path or (path is None and current_path in (primary, resolved))))

    async def frames():
        job = asyncio.create_task(read())
        loading = False
        try:
            if do == "open":
                done, _ = await asyncio.wait([job], timeout=_LOADING_DELAY)
                if not done and current():
                    loading = True
                    yield _list_spec(pane_id, None, None, (), "", "content.loading")
            resolved, found, conf, why = await job
            if current(resolved):
                yield _reply(resolved, found, conf, why)
            elif loading:
                yield {"t": "plugin_screen_close", "id": LIST_ID}
        finally:
            job.cancel()

    return frames()
