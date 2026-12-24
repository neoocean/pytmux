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

# ★ 자리(`{n}` 등)가 있는 글은 **`i18n.phrase` 로 재료째** 싣는다(pytmux-1046). 완성된 글만 보내면
#   서버 로케일(ko)로 굳어 영어 클라에 한국어가 뜬다 — 원문이 키가 못 돼 클라가 못 옮긴다.
#   번역할 조각을 **인자로 넘기지 않는다**(`phrase` 머리말): 그래서 판 위 한 줄은 확신도마다
#   글 하나(`head_*`)이고, 빈 복사 알림은 갈래마다 자리 없는 글 하나다(`nothing_*`).
#
# ⛔ 이 판의 글(`turns.*`)은 **여기서 등록하지 않는다** — `pytmuxlib/claude/__init__.py` 에 있다.
#   이 모듈은 서버가 판을 열 때에야 import 되므로(`plugin_screen`), 등록이 여기 있으면 **클라
#   프로세스의 카탈로그에 그 글이 없다**. 클라는 서버가 지은 글을 제 카탈로그로 옮기므로
#   (알림 = 키 · 스펙 판 = 원문/재료 — `i18n.say`) 없는 글은 영어 클라에 한국어로 남는다.
#   같은 함정을 `cmd.turns`(2026-12-07) · `turns.nothing_*`(pytmux-1046) 가 한 번씩 밟았다.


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
    """줄의 글과 그 재료 `(글, 재료 | None)`.

    글은 프롬프트 첫 줄이라 **자료**다(클라가 번역하지 않는다 — `PluginRow::say_label`). 끊긴
    턴에만 «(중단됨)» 이라는 **말**이 붙으므로 그때만 재료를 싣는다."""
    first = _turns._one_line(turn.prompt) or "…"
    label = f"{_MARK.get(turn.kind, '')}{first}"
    if turn.interrupted:
        return i18n.phrase("turns.label_cut", label=label)
    return label, None


def _head(path, conf):
    """판 위 한 줄(세션 파일 · 짝 확신도)과 그 재료. 갈래마다 키를 **글자로** 적는다 —
    서버 글 생성기(`gen_server_strings.py`)가 `phrase("…")` 꼴만 읽어 재료 표에 싣는다."""
    name = os.path.basename(path)
    if conf == "sure":
        return i18n.phrase("turns.head_sure", file=name)
    if conf == "guess":
        return i18n.phrase("turns.head_guess", file=name)
    return i18n.phrase("turns.head_unsure", file=name)


def _list_spec(pane_id, selected, path, found, conf, why):
    carried = {}
    head = ""
    if path:
        head, carried["head"] = _head(path, conf)
    rows = []
    for i, t in enumerate(found or ()):
        label, label_spec = _label(t)
        meta, meta_spec = i18n.phrase("turns.meta", chars=len(t.answer), tools=len(t.tools))
        # 칸의 재료는 `col<차례>` 로 싣는다(`PluginRow::say_cols` · pytmux-618) — 셋째 칸이 말이다.
        row_carried = {"col2": meta_spec}
        if label_spec:
            row_carried["label"] = label_spec
        rows.append({
            "key": f"{pane_id}:{i}",
            "label": label,
            "more": [],
            "cols": [str(i + 1), _hhmm(t.at), meta],
            "i18n": row_carried,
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
        "i18n": carried,
    }


def _detail_body(turn):
    """상세 글 판의 본문과 **줄 재료** `(본문, {"line<줄 번호>": 재료})`.

    본문은 프롬프트 · 답 · 도구 목록이라 거의 다 **자료**다. 그 사이의 구분줄(«──── 답 ────» ·
    «──── 도구 N ────»)과 «(중단됨)» 만 **말**이라, 그 줄만 줄 번호(0 부터 · `\\n` 으로 센다)로
    재료를 싣는다 — 줄의 칸을 `col<차례>` 로 싣는 것과 같은 모양이다(`PluginScreen::say_text`).
    본문 통째의 재료(`i18n.text`)로는 못 싣는다: 자료(답 전문)까지 인자가 돼 글이 두 번 실리고,
    클라의 자리 채우기가 자료 안의 `{…}` 를 건드린다."""
    parts, carried = [], {}

    def say(pair):
        text, spec = pair
        carried["line%d" % sum(p.count("\n") + 1 for p in parts)] = spec
        parts.append(text)

    parts.append(turn.prompt)
    if turn.interrupted:
        say(i18n.phrase("turns.interrupted"))
    if turn.answer:
        parts.append("")
        say(i18n.phrase("turns.answer"))
        parts.append(turn.answer)
    if turn.tools:
        parts.append("")
        say(i18n.phrase("turns.tools", n=len(turn.tools)))
        for tool in turn.tools:
            line = f"[{tool.state}] {tool.name}"
            if tool.summary:
                line += f"  {tool.summary}"
            parts.append(line)
    return "\n".join(parts), carried


def detail_text(turn) -> str:
    """상세 글 판의 본문 — 프롬프트 전문 · 답 전문 · 도구 목록."""
    return _detail_body(turn)[0]


def _split_key(key):
    try:
        pane_s, idx_s = str(key).split(":", 1)
        return int(pane_s), int(idx_s)
    except (TypeError, ValueError):
        return None, -1


def _detail_spec(found, why, index):
    turn = found[index] if found and 0 <= index < len(found) else None
    title, title_spec = i18n.phrase("turns.detail_title", n=index + 1)
    text, carried = _detail_body(turn) if turn is not None else ("", {})
    carried["title"] = title_spec
    return {
        "t": "plugin_screen", "id": DETAIL_ID, "kind": "text",
        "title": title,
        "hint": i18n.t("turns.detail_hint"),
        "scroll_hint": "", "head": "", "tabs": [], "rows": [],
        "text": text,
        "note": "" if turn is not None else i18n.t(why or "turns.empty"),
        "selected": 0, "keys": {}, "i18n": carried,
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
        # 갈래마다 **자리 없는 글 하나**다(pytmux-1046). 종전에는 «빈 {what}» 의 `what` 에 이
        # 프로세스 로케일로 지은 낱말을 넣어 보내, 클라가 제 말로 다시 지어도 그 낱말만 서버
        # 말로 남았다. 자리가 없으면 원문이 곧 키라 재료 없이도 클라가 옮긴다(로케일 ⓐ).
        if what == "answer":
            key, said = "turns.nothing_answer", i18n.t("turns.nothing_answer")
        else:
            key, said = "turns.nothing_prompt", i18n.t("turns.nothing_prompt")
        return {"t": "notice", "sev": "warn", "key": key, "kw": {}, "text": said}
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
