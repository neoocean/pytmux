"""Claude 세션 기록(JSONL)을 **턴**으로 묶는다 — 턴 목록 판의 재료(pytmux-700 · T1 pytmux-704).

# 왜 화면이 아니라 기록인가

fullscreen(대체 화면) Claude 는 pytmux 스크롤백을 쌓지 않는다. 화면 표식(`❯`)으로 만드는
프롬프트 블록은 **지금 화면에 보이는 턴**만 다룬다(P0 실측 · 트래커
`pytmux/client-reports-2026-12-01-prompt-block-boundaries`). 지난 턴을 다루는 길은 세션
기록뿐이다. 설계는 트래커 `pytmux/claude-turns-transcript-panel-design-2026-12-01` §3.

# 턴의 정의

- 시작 = 사용자가 친 프롬프트 한 줄(`type == "user"`, `isMeta`·`isSidechain` 아님, 내용이
  문자열이거나 `text` 블록). `tool_result` 만 든 user 줄은 시작이 아니다.
- 슬래시 명령(`<command-name>/clear</command-name>…`)은 **명령 턴**이다(kind="command" ·
  사용자 결정 Q3: 흐린 «명령 줄»로 목록에 남긴다). 그 출력(`<local-command-stdout>`)은
  그 명령 턴의 답이다.
- 중단 문구(`[Request interrupted …]`)는 턴이 아니라 **앞 턴의 표시**다.
- 몸 = 다음 시작 전까지의 assistant `text`(답) · `tool_use`(도구) · 짝 `tool_result`(상태).

# Rust 항목 파서와의 관계(«파서 두 벌» 경계)

GUI 의 `client/crates/claude/src/lib.rs` 는 같은 기록을 **항목**(Prompt·Answer·Tool·Plan)
목록으로 편다. 이 모듈은 그것을 **턴으로 묶는** 쪽이다. 거부 판정(`DENIAL_PREFIXES`)·결과
글 모으기·`isMeta` 제외는 그 파서와 같은 규칙이고, 같은 픽스처
(`client/crates/claude/tests/fixtures/session.jsonl`)로 대조한다
(`tests/test_claude_turns.py`).
"""
from __future__ import annotations

import json
import os
import re

#: 판에 싣는 턴 수 상한(최근 것). 상한 없는 목록은 이 저장소가 이미 물린 부류다.
MAX_TURNS = 200

#: 턴 하나의 프롬프트·답 글 상한(글자). 상세 판(200k자)보다 작게 둬 턴 200개가 메모리를
#: 잡아먹지 않게 한다. 넘으면 끝에 `…` 를 단다.
MAX_TEXT = 100_000

#: 도구 한 줄 요약 상한(글자).
MAX_SUMMARY = 160

#: 거부 결과의 머리말 — Rust `DENIAL_PREFIXES` 와 같다(lib.rs).
DENIAL_PREFIXES = (
    "Permission for this action was denied",
    "The user doesn't want to proceed",
)

#: 중단 문구 머리말(사용자가 Esc 로 끊은 턴).
INTERRUPT_PREFIX = "[Request interrupted"

_CMD_NAME_RE = re.compile(r"<command-name>\s*(.*?)\s*</command-name>", re.S)
_CMD_ARGS_RE = re.compile(r"<command-args>(.*?)</command-args>", re.S)
_LOCAL_OUT_RE = re.compile(r"<local-command-std(?:out|err)>(.*?)</local-command-std(?:out|err)>",
                           re.S)
_TAG_ONLY_RE = re.compile(r"^\s*<(local-command-caveat|system-reminder)>", re.S)
#: 하네스가 user 줄로 넣는 **알림**(백그라운드 작업 완료 등). 사람이 친 글은 아니지만 Claude
#: 가 거기에 답하므로 턴의 경계다 — 앞 턴에 그 답을 붙이면 앞 턴이 부풀어 오른다. 실측
#: (2026-12-01 · 최근 기록 8편): `<…>` 로 시작한 «프롬프트» 13건이 전부 이 태그였다.
_NOTICE_RE = re.compile(r"^\s*<task-notification>", re.S)
_SUMMARY_RE = re.compile(r"<summary>(.*?)</summary>", re.S)


def _clean(text: str) -> str:
    """그릴 글 — 제어문자(줄바꿈·탭 빼고)를 공백으로. 기록의 ANSI 가 판으로 새지 않게."""
    return "".join(c if c in "\n\t" or not (ord(c) < 0x20 or 0x7f <= ord(c) <= 0x9f) else " "
                   for c in text)


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit] + "…"


def _one_line(text: str, limit: int = MAX_SUMMARY) -> str:
    for line in (text or "").splitlines():
        line = _clean(line).strip()
        if line:
            return _clip(line, limit)
    return ""


def _result_text(content) -> str:
    """tool_result 의 글 — Rust `result_text` 와 같다(배열이면 text 조각을 공백으로 잇는다)."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(p.get("text") for p in content
                        if isinstance(p, dict) and isinstance(p.get("text"), str))
    return ""


def summarize_tool(name: str, inp) -> str:
    """도구 호출 한 줄 — 무엇이 그 호출을 설명하나(명령줄 · 경로 · 패턴)."""
    inp = inp if isinstance(inp, dict) else {}
    for key in ("command", "file_path", "notebook_path", "pattern", "url", "query",
                "description", "prompt", "plan"):
        val = inp.get(key)
        if isinstance(val, str) and val.strip():
            return _one_line(val)
    return ""


class Tool:
    __slots__ = ("name", "summary", "state")

    def __init__(self, name, summary):
        self.name = name
        self.summary = summary
        self.state = "running"          # running | ok | failed | denied

    def as_dict(self):
        return {"name": self.name, "summary": self.summary, "state": self.state}


class Turn:
    __slots__ = ("kind", "prompt", "at", "answers", "tools", "interrupted")

    def __init__(self, kind, prompt, at):
        self.kind = kind                # "prompt" | "command" | "notice"
        self.prompt = prompt
        self.at = at                    # ISO 시각 문자열(없으면 "")
        self.answers = []
        self.tools = []
        self.interrupted = False

    @property
    def answer(self) -> str:
        return _clip("\n\n".join(self.answers), MAX_TEXT)

    def as_dict(self):
        return {"kind": self.kind, "prompt": self.prompt, "at": self.at,
                "answer": self.answer, "tools": [t.as_dict() for t in self.tools],
                "interrupted": self.interrupted}


class TurnParser:
    """세션 기록을 줄 단위로 받아 턴 목록을 짓는다. 이어 읽기를 위해 상태를 들고 있다."""

    def __init__(self):
        self.turns: list[Turn] = []
        self._pending: dict[str, Tool] = {}
        # 마지막 응답이 말한 `(모델 id, 그 호출의 입력 토큰)` — 상태줄이 화면에서 못 읽을 때 쓴다
        # (pytmux-1107). 서브에이전트 대화는 이 패널의 컨텍스트가 아니라서 안 본다.
        self.meta = None

    # ---- 입력 ----
    def feed_lines(self, lines) -> bool:
        """완성된 JSONL 줄들. 턴 목록이 바뀌었으면 True."""
        changed = False
        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except ValueError:
                continue                 # 깨진 줄은 건너뛴다(기록은 남의 것이다)
            if isinstance(ev, dict):
                changed |= self.push_event(ev)
        if len(self.turns) > MAX_TURNS:
            self._drop(len(self.turns) - MAX_TURNS)
        return changed

    def _drop(self, n):
        gone = self.turns[:n]
        del self.turns[:n]
        dead = {id(t) for turn in gone for t in turn.tools}
        self._pending = {k: v for k, v in self._pending.items() if id(v) not in dead}

    # ---- 사건 ----
    def push_event(self, ev: dict) -> bool:
        if ev.get("isSidechain") is True:
            return False                 # 서브에이전트 대화는 뺀다(설계 Q6 기본값)
        message = ev.get("message")
        if not isinstance(message, dict):
            return False
        kind = ev.get("type")
        content = message.get("content")
        if kind == "user":
            return self._user(ev, content)
        if kind == "assistant":
            self._note_usage(message)
            return self._assistant(content)
        return False

    def _note_usage(self, message):
        """이 응답의 모델과 입력 토큰(새 입력 + 캐시 쓰기 + 캐시 읽기)을 적어 둔다. 마지막 것만 남는다."""
        model, usage = message.get("model"), message.get("usage")
        if not isinstance(model, str) or not isinstance(usage, dict):
            return
        used = 0
        for key in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"):
            v = usage.get(key)
            if isinstance(v, int) and not isinstance(v, bool) and v > 0:
                used += v
        if used > 0:                     # `<synthetic>` 응답은 0 이다 — 직전 값을 지킨다
            self.meta = (model, used)

    def _user(self, ev, content) -> bool:
        if ev.get("isMeta") is True:
            return False
        at = ev.get("timestamp") if isinstance(ev.get("timestamp"), str) else ""
        if isinstance(content, str):
            return self._user_text(content, at)
        if not isinstance(content, list):
            return False
        changed = False
        texts = []
        for block in content:
            if not isinstance(block, dict):
                continue
            btype = block.get("type")
            if btype == "text" and isinstance(block.get("text"), str):
                texts.append(block["text"])
            elif btype == "image":
                texts.append("[이미지]")
            elif btype == "tool_result":
                changed |= self._resolve(block)
        if texts:
            changed |= self._user_text("\n".join(texts), at)
        return changed

    def _user_text(self, text: str, at: str) -> bool:
        body = text.strip()
        if not body:
            return False
        if body.startswith(INTERRUPT_PREFIX):
            if self.turns:
                self.turns[-1].interrupted = True
                return True
            return False
        out = _LOCAL_OUT_RE.search(body)
        if out and "<command-name>" not in body:
            # 슬래시 명령의 출력 — 그 명령 턴의 답이다.
            if self.turns and self.turns[-1].kind == "command":
                piece = _clean(out.group(1)).strip()
                if piece:
                    self.turns[-1].answers.append(_clip(piece, MAX_TEXT))
                    return True
            return False
        if _TAG_ONLY_RE.match(body):
            return False                 # 하네스가 넣은 안내 줄(사람이 친 것이 아니다)
        if _NOTICE_RE.match(body):
            summary = _SUMMARY_RE.search(body)
            title = _one_line(summary.group(1)) if summary else "task-notification"
            self.turns.append(Turn("notice", title, at))
            return True
        name = _CMD_NAME_RE.search(body)
        if name:
            args = _CMD_ARGS_RE.search(body)
            cmd = name.group(1).strip()
            if args and args.group(1).strip():
                cmd += " " + args.group(1).strip()
            self.turns.append(Turn("command", _clip(_clean(cmd), MAX_TEXT), at))
            return True
        self.turns.append(Turn("prompt", _clip(_clean(body), MAX_TEXT), at))
        return True

    def _assistant(self, content) -> bool:
        if not isinstance(content, list) or not self.turns:
            return False                 # 시작 없는 답(이어받은 세션의 앞부분)은 버린다
        turn = self.turns[-1]
        changed = False
        for block in content:
            if not isinstance(block, dict):
                continue
            btype = block.get("type")
            if btype == "text" and isinstance(block.get("text"), str):
                text = _clean(block["text"]).strip()
                if text:
                    turn.answers.append(_clip(text, MAX_TEXT))
                    changed = True
            elif btype == "tool_use":
                name = block.get("name") if isinstance(block.get("name"), str) else "tool"
                tool = Tool(_clip(_clean(name), 60), summarize_tool(name, block.get("input")))
                turn.tools.append(tool)
                if isinstance(block.get("id"), str):
                    self._pending[block["id"]] = tool
                changed = True
        return changed

    def _resolve(self, block) -> bool:
        tool_id = block.get("tool_use_id")
        if not isinstance(tool_id, str):
            return False
        tool = self._pending.pop(tool_id, None)
        if tool is None:
            return False                 # 짝 없는 결과는 버린다(Rust 와 같다)
        text = _result_text(block.get("content")).lstrip()
        if any(text.startswith(p) for p in DENIAL_PREFIXES):
            tool.state = "denied"
        elif block.get("is_error") is True:
            tool.state = "failed"
        else:
            tool.state = "ok"
        return True


class TurnFile:
    """세션 파일 하나를 **이어 읽으며** 턴을 묶는다(판을 연 동안만 쓴다).

    반쪽 줄(쓰는 중)은 보류한다 — `transcript.tail_file` 과 같은 규칙. 파일이 줄었으면
    (회전·절단) 처음부터 다시 묶는다.
    """

    def __init__(self, path: str):
        self.path = path
        self.offset = 0
        self.parser = TurnParser()
        self.ready = False

    def refresh(self) -> bool:
        try:
            size = os.path.getsize(self.path)
            if self.ready and size == self.offset:
                return False
            offset = self.offset if size >= self.offset else 0
            with open(self.path, "rb") as fh:
                fh.seek(offset)
                data = fh.read()
        except OSError:
            self.ready = False
            return False
        self.ready = True
        changed = False
        if offset != self.offset:
            changed = bool(self.parser.turns)
            self.offset = offset
            self.parser = TurnParser()
        nl = data.rfind(b"\n")
        if nl != -1:
            done = data[:nl + 1]
            self.offset += len(done)
            changed |= self.parser.feed_lines(done.decode("utf-8", "replace").splitlines())
        return changed

    def refresh_prompts(self, previous):
        """이어 읽고, 화면 앵커에 쓰는 프롬프트·명령의 정규화 스냅샷을 돌려준다."""
        changed = self.refresh()
        if not self.ready or (not changed and previous is not None):
            return previous
        return tuple(" ".join(turn.prompt.split()) for turn in self.turns
                     if turn.kind in ("prompt", "command"))

    @property
    def turns(self):
        return self.parser.turns
