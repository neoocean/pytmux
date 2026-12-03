"""Claude 패널의 **턴 경계** — 프롬프트 마커 줄 하나부터 다음 마커 직전까지.

# 왜 셸 블록과 따로인가 (제보 §10-21ⓤ2 / pytmux-21)

블록 선택(pytmux-18)은 「명령 하나 + 그 출력」을 한 덩이로 골라 복사한다. 그 경계는
셸이 **OSC 133** 으로 알려 주는데(`plugins/blocks`), **Claude 는 OSC 를 안 보낸다** —
그래서 Claude 패널에서는 그 기능이 통째로 죽어 있었다.

대신 흔적이 화면 글에 남는다: 제출된 프롬프트는 열 0 의 `> `/`❯ ` 로 시작한다. 그
판정은 이미 **한 곳**에 있고(`claude.claude_prompt_marks` — 프롬프트 점프 `esc ctrl+↑/↓`
가 쓴다) 여기서는 그것을 **범위**로 바꿔 같은 블록 와이어에 실을 뿐이다. 클라는 블록의
출처를 모른다 — 고르기·강조·복사가 **한 벌**로 남는다는 것이 이 설계의 전부다.

# ⛔ 셸 패널에는 걸지 않는다

`> ` 로 시작하는 **인용·diff 를 프롬프트로 오인**하기 때문이다(정본 `claude_jump_prompt`
가 같은 이유로 `_claude` 를 먼저 본다). 진입점(`wire`)이 그 게이트를 지킨다.

# 왜 전체 스크롤백을 매 프레임 다시 안 훑나

블록 프레임은 flush 마다 「바뀌었나」를 묻는다(30Hz). 그런데 스크롤백은 패널당
`HISTORY`=1만 행이고, 그것을 `line_text` 로 통째로 문자열화하면 **실측 0.45초**다
(200열 × 1만 행 = 200만 칸). 첫 칸만 보는 축소는 같은 조건에서 **4.4ms** 이고, 거기에
아래 두 가지를 더해 평상시 비용을 거의 0 으로 만든다:

- **히스토리는 뒤로만 자란다** — 이미 밀려난 줄은 안 바뀐다. 그래서 마커 목록을 들고
  있다가 **새로 들어온 줄만** 본다. 응답·중단·입력 박스 표식도 같이 기억한다.
  화면 몫(수십 행)만 매번 다시 본다.
- deque 가 가득 차면 앞에서 밀려나 **행 번호가 통째로 왼쪽으로 민다.** 몇 줄이
  밀렸는지는 지난번 마지막 줄 객체를 뒤에서 찾아 센다(`_SEARCH_BACK` 안에서). 못
  찾으면 통째로 다시 센다 — 느려도 **틀리지는 않는다**.

# 좌표계는 셸 블록과 같다

행 번호는 `히스토리 + 화면 버퍼` 를 이어 붙인 목록의 인덱스다. 서버가 `screen` 메시지에
싣는 `top`(`model.Pane.render` 의 `start`)과 `plugins/blocks` 의 `_absolute_row` 가 같은
좌표를 쓴다 — 셋이 갈리면 **강조한 자리와 복사되는 자리가 어긋난다.**
"""
from bisect import bisect_left
from collections import defaultdict
import re

from pytmuxlib.model import line_text

from .claude import PROMPT_MARK_FIRST, _is_box_rule, is_prompt_mark_line

#: 패널당 보관할 턴 수 상한. 셸 블록(`plugins/blocks.MAX_BLOCKS`)과 같은 값이고 같은
#: 이유다 — 상한 없는 목록은 이 저장소가 이미 클라 프리즈로 물린 부류다.
MAX_BLOCKS = 500

#: 프롬프트 글 상한(글자). 셸 블록의 명령 텍스트와 같은 규율이다. 이 문자열은 클라가
#: 요약 판에 그대로 그리므로 길이도 제어문자도 여기서 잘린다.
MAX_CMD_LEN = 1024

#: 스크롤백이 회전했을 때 「몇 줄이 밀렸나」를 되짚어 보는 최대 줄 수. 한 프레임에
#: 이보다 많이 밀렸으면(대량 출력 폭주) 전량 재훑기로 떨어진다 — 드물고, 그때도 답은
#: 맞다. 값이 크면 폭주 프레임이 비싸지고 작으면 전량 재훑기가 잦아진다.
_SEARCH_BACK = 4096

#: 패널에 붙는 캐시를 담는 속성명. 플러그인 네임스페이스를 지켜 코어 필드와 안 섞인다.
_ATTR = "_claude_prompt_blocks"
_BODY_HEAD = re.compile(r"^[⏺●]\s")
_INTERRUPTED = re.compile(r"\bInterrupted(?:\s+·|\s+by user\b)")


def _first_char(line):
    """줄의 **첫 칸** 글자. 못 읽으면 빈 문자열.

    와이드 글자의 stub(`data == ""`)도 빈 문자열이라 자연히 후보에서 빠진다 — 마커는
    폭 1 글자다.
    """
    try:
        return line[0].data or ""
    except (AttributeError, KeyError, IndexError, TypeError):
        return ""


def _text(line, columns):
    return line_text(line, 0, max(columns - 1, 0)).rstrip()


def _scan(lines, columns, base=0, prev=None):
    """줄 묶음에서 프롬프트 마커와 턴 안의 표식을 센다. 입력 박스 판정에는 윗줄도 쓴다."""
    marks, signals = [], []
    for row, line in enumerate(lines, base):
        text = line_text(line, 0, max(columns - 1, 0))
        if _first_char(line) in PROMPT_MARK_FIRST:
            prompt = text.rstrip()
            prev_text = _text(prev, columns) if prev is not None else None
            if is_prompt_mark_line(prompt, prev_text):
                marks.append((row, prompt))
            elif prev_text is not None and _is_box_rule(prev_text):
                signals.append((row - 1, "box"))
        if _BODY_HEAD.match(text):
            signals.append((row, "body"))
        if _INTERRUPTED.search(text):
            signals.append((row, "interrupted"))
        prev = line
    return marks, signals


def turn_details(signals, start, end, has_next, claude_state):
    """정렬된 화면 표식에서 턴 범위의 응답 머리와 상태를 고른다. end 는 배타다."""
    details = {}
    first = bisect_left(signals, (start + 1, ""))
    for i in range(first, len(signals)):
        row, kind = signals[i]
        if row >= end or kind == "box":
            break
        if kind == "body":
            details.setdefault("body", row)
        if kind == "interrupted":
            details["turn_state"] = "interrupted"
    if has_next:
        details.setdefault("turn_state", "done")
    elif claude_state == "busy":
        details.setdefault("turn_state", "responding")
    elif claude_state == "idle":
        details.setdefault("turn_state", "done")
    return details


def clear_target(starts, after):
    """래치를 세울 때 본 마지막 행보다 뒤에 있는 첫 블록의 시작 행."""
    return next((row for row in starts if row > after), None)


def _attach_history_ids(blocks, history, ids):
    """같은 글의 출현 횟수가 맞을 때만 최신부터 일대일로 짝짓는다."""
    if len(history) != len(ids):
        return
    recent = defaultdict(list)
    for text, hist_id in zip(reversed(history), reversed(ids)):
        recent[text.strip()].append(hist_id)
    visible = defaultdict(list)
    for block in reversed(blocks):
        text = block["cmd"].strip()
        if text in recent:
            visible[text].append(block)
    for text, matches in visible.items():
        if len(matches) == len(recent[text]):
            for block, hist_id in zip(matches, recent[text]):
                block["history_id"] = hist_id


class _HistoryMarks:
    """스크롤백 몫의 마커 목록 — **새로 들어온 줄만** 보태는 캐시.

    화면 몫은 여기 없다: 화면 버퍼는 제자리에서 고쳐 쓰이므로(같은 줄 객체의 칸이
    바뀐다) 캐시할 수 없고, 대신 수십 행뿐이라 매번 다시 봐도 싸다.
    """

    __slots__ = ("marks", "signals", "seen", "tail", "columns", "origin",
                 "clear_after", "clear_rows", "live_signals")

    def __init__(self):
        self.origin = 0       # deque 앞에서 밀려난 행 수
        self.clear_after = None
        self.clear_rows = set()
        self.live_signals = []
        self.reset()
        self.columns = None

    def reset(self):
        self.marks = []       # [(절대 행, 글자)] — 히스토리 몫만
        self.signals = []
        self.seen = 0         # 이미 셈한 히스토리 줄 수
        self.tail = None      # 그때의 마지막 줄 객체(회전량을 재는 앵커)

    def update(self, top, columns):
        """스크롤백 deque를 반영한다. 회전하면 표식과 /clear 좌표도 옮긴다."""
        hlen = len(top)
        resized = columns != self.columns
        if (not resized and hlen == self.seen
                and (self.tail is None or top[-1] is self.tail)):
            return
        lines = list(top)
        dropped = self._dropped(lines) if self.tail is not None else 0
        if hlen < self.seen or dropped is None:
            # 스크롤백이 끊겼으면 이전 좌표를 버린다. 대기 중인 /clear 는 다음 턴에 붙인다.
            self.origin = 0
            self.clear_rows.clear()
            if self.clear_after is not None:
                self.clear_after = -1
            self.reset()
            dropped = 0
        self.origin += dropped
        if resized:
            self.columns = columns
            self.reset()
            dropped = 0
        if dropped:
            self.marks = [(row - dropped, text)
                          for row, text in self.marks if row >= dropped]
            self.signals = [(row - dropped, kind)
                            for row, kind in self.signals if row >= dropped]
        first_new = self.seen - dropped
        marks, signals = _scan(lines[first_new:], columns, base=first_new,
                               prev=lines[first_new - 1] if first_new > 0 else None)
        self.marks.extend(marks)
        self.signals.extend(signals)
        # 묶음 첫 줄이 입력칸이면 윗줄의 구획선 표식이 맨 끝에 들어온다.
        del self.marks[:max(0, len(self.marks) - MAX_BLOCKS)]
        self.seen = hlen
        self.tail = lines[-1] if lines else None

    def _dropped(self, lines):
        """앞에서 밀려난 줄 수. 앵커를 못 찾으면 None(= 전량 재훑기)."""
        want = self.tail
        stop = max(-1, len(lines) - 1 - _SEARCH_BACK)
        for i in range(len(lines) - 1, stop, -1):
            if lines[i] is want:
                return max(0, (self.seen - 1) - i)
        return None


def _fold_ctrl(text):
    """C0/DEL/C1 을 공백으로 접는다 — 클라가 이 글자를 그대로 그린다.

    지우지 않고 공백으로 바꾸는 것은 `plugins/blocks.segment._sanitize_cmd` 와 같은
    규율이다(글자가 서로 붙지 않게).
    """
    return "".join(
        " " if (ord(c) < 0x20 or 0x7f <= ord(c) <= 0x9f) else c
        for c in text
    )


def _prompt_body(text):
    """마커 줄에서 **사용자가 친 글**만. 마커와 뒤따르는 공백을 뗀다."""
    return _fold_ctrl(text[1:].strip())[:MAX_CMD_LEN]


def marks(pane):
    """이 패널의 프롬프트 마커 `(절대 행, 글자)` 목록. Claude 패널이 아니면 [].

    ⛔ 셸 패널을 거르는 것은 **여기 한 곳**이다(모듈 머리말 ⛔ 항목).
    """
    if not getattr(pane, "_claude", None):
        return []
    screen = getattr(pane, "screen", None)
    if screen is None:
        return []
    history = getattr(screen, "history", None)
    if history is None:
        return []                       # 대체 화면(alt) — 스크롤백이 없다
    columns = screen.columns
    state = getattr(pane, _ATTR, None)
    if state is None:
        state = _HistoryMarks()
        setattr(pane, _ATTR, state)
    state.update(history.top, columns)
    base = len(history.top)
    live, state.live_signals = _scan(
        (screen.buffer[y] for y in range(screen.lines)), columns, base=base,
        prev=history.top[-1] if base else None)
    out = state.marks + live
    return out[-MAX_BLOCKS:]


def latch_clear(pane):
    """환영 배너가 새로 뜬 시점의 마지막 턴을 기억한다."""
    found = marks(pane)
    state = getattr(pane, _ATTR, None)
    if state is None:
        state = _HistoryMarks()
        setattr(pane, _ATTR, state)
    state.clear_after = state.origin + found[-1][0] if found else state.origin - 1
    setattr(pane, _ATTR + "_wire", None)


def _turn_end(pane, start, box_top):
    """마지막 턴의 `end`(배타 · 다음 줄) — 입력 박스 위 구획선에서 빈 줄을 거슬러 오른 자리.

    라이브 화면 안에서만 거슬러 오른다(스크롤백 줄은 안 만든다). 턴 시작보다 앞으로는 안
    간다 — 범위가 뒤집히면 엉뚱한 데를 복사한다(`segment.row_span` 머리말)."""
    screen = pane.screen
    base = len(screen.history.top)
    row = box_top - 1
    while row > start and row >= base and not _text(screen.buffer[row - base],
                                                      screen.columns).strip():
        row -= 1
    return max(row, start) + 1


def _build_wire(pane):
    """이 패널의 턴을 블록 와이어 형태로. 턴이 없으면 None(= 보낼 것 없음).

    # `end` 를 안 싣는 이유

    클라는 끝을 셋에서 고른다: `end` → **다음 블록의 시작** → 라이브 하단
    (`proto::blocks::row_span`). 마커 목록에서 다음 블록의 시작이 곧 이 턴의 끝 다음
    줄이라, `end` 를 실으면 같은 값을 두 번 적는 셈이다. 마지막 턴은 아직 자라는
    중이므로 끝이 없는 것이 맞다.

    # 상태를 `turn` 으로 두는 이유

    턴에는 종료코드가 없다. `done` + `exit` 없음을 클라는 **"끝났는데 종료코드를
    모른다"**(`Tone::Unknown` · 노랑)로 읽는데, 그건 초록(성공)도 빨강(실패)도 아닌
    자리라 거짓말은 아니지만 **턴은 애초에 성패를 갖지 않는다** — 요약 판에 노란 `??`
    가 줄줄이 뜨면 사용자는 뭔가 잘못됐다고 읽는다. 그래서 `turn` 을 보낸다.
    이 값을 모르는 **옛 클라**는 「아직 진행 중」으로 우아하게 떨어진다
    (`BlockState::parse` 의 기본값 — 모르는 상태를 '끝났다'로 넘겨짚지 않는다).
    """
    found = marks(pane)
    if not found:
        return None
    out = [{"cmd": _prompt_body(text), "state": "turn", "start": row}
           for row, text in found]
    # ★ 예외 하나(pytmux-703): 라이브 화면에 입력 박스가 있으면 마지막 턴은 그 위에서
    #   끝난다. 끝이 없으면 클라는 「라이브 하단」까지 잡아, 블록 복사에 입력 박스 ·
    #   꼬리줄 · 빈 줄이 딸려 왔다(P0 실측 · fullscreen 295자 · classic 372자).
    #   턴이 자라는 동안에도 Claude 는 입력 박스를 맨 아래에 두므로 이 끝은 자라며 따라간다.
    state = getattr(pane, _ATTR)
    screen = pane.screen
    base = len(screen.history.top)
    bottom = base + screen.lines
    box_top = next((row for row, kind in reversed(state.live_signals)
                    if kind == "box" and row >= base), None)
    if box_top is not None and out[-1]["start"] < box_top:
        out[-1]["end"] = _turn_end(pane, out[-1]["start"], box_top)

    signals = state.signals + state.live_signals
    starts = [block["start"] for block in out]
    if state.clear_after is not None:
        target = clear_target(starts, state.clear_after - state.origin)
        if target is not None:
            state.clear_rows.add(state.origin + target)
            state.clear_after = None
    state.clear_rows.intersection_update(state.origin + row for row in starts)

    for i, block in enumerate(out):
        has_next = i + 1 < len(out)
        end = starts[i + 1] if has_next else block.get("end", bottom)
        start = block["start"]
        block.update(turn_details(signals, start, end, has_next, pane._claude))
        if state.origin + start in state.clear_rows:
            block["clear_before"] = True
    _attach_history_ids(out, getattr(pane, "_ph_history", ()), getattr(pane, "_ph_ids", ()))
    return out


def wire(pane):
    """이 패널의 턴 목록(와이어). **한 프레임 안에서는 한 번만 짓는다.**

    flush 한 번이 이 값을 **세 번** 묻는다(`blocks_dirty` → `clear_blocks_dirty` →
    `blocks_wire`). 셋이 각자 지으면 턴 수백 개짜리 dict 목록을 프레임마다 세 벌 만드는
    셈이라, 출력 판이 바뀔 때(`Pane._feed_seq`)만 다시 짓는다. 기하가 바뀌면 잘리는
    자리가 달라지므로 그것도 토큰에 넣는다.
    """
    screen = getattr(pane, "screen", None)
    history = getattr(screen, "history", None)
    token = (getattr(pane, "_feed_seq", 0), id(screen),
             getattr(screen, "columns", 0), getattr(screen, "lines", 0),
             len(history.top) if history is not None else 0,
             getattr(pane, "_claude", None),
             getattr(pane, "_ph_next_id", 0))
    cached = getattr(pane, _ATTR + "_wire", None)
    if cached is not None and cached[0] == token:
        return cached[1]
    payload = _build_wire(pane)
    setattr(pane, _ATTR + "_wire", (token, payload))
    return payload


def dirty(pane):
    """마지막으로 보낸 뒤 턴 목록이 바뀌었나.

    ★ **여기가 매 프레임 도는 자리**다(flush 는 dirty 한 패널마다 이것을 묻는다).
    Claude 패널이 아니면 첫 줄에서 끝나고, 맞으면 증분 스캔(모듈 머리말)이 답한다.
    """
    return wire(pane) != getattr(pane, _ATTR + "_sent", None)


def clear_dirty(pane):
    """방금 보낸 목록을 기억한다 — 같은 목록을 매 프레임 다시 보내지 않게."""
    setattr(pane, _ATTR + "_sent", wire(pane))
