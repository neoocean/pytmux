"""Claude 프롬프트 직접 선택 — M1(pytmux-853): 서버 PromptEdit 엔진 뼈대 · Shift 선택 · 전체 선택 ·
하이라이트 방송(`psel`) · 선택 복사. **편집 합성은 없다**(삭제·대체는 M2 = pytmux-855).

# 왜 서버에 있나 (검토 `pytmux/claude-prompt-inline-edit-feasibility-2026-12-09` §5.1)

로직이 한 벌이라 정본·GUI 가 갈릴 수 없고, 합성 키와 사용자 타이핑의 차례를 지킬 수 있는 곳이 서버뿐이며,
화면을 가장 먼저 보는 곳이라 정착 판정이 싸다. 두 클라가 맞출 것은 **키 → 걸음 이름**(스펙
`pytmuxlib/spec/claude_prompt_sel.json`)과 **칠하기**(layout 패널 칸 `psel`)뿐이다.

# 선택의 모형 (§5.3)

선택 = (앵커, 자식의 실커서). Shift+이동키를 받으면 서버는 **자식의 진짜 커서를 옮기고**(자식이 아는 키로)
앵커만 기억한다 — 선택의 머리는 언제나 자식의 하드웨어 커서다. 그래서 머리는 엔진이 **예측하지 않고**
매번 정착한 화면에서 **다시 읽는다**(`_on_screen` 의 재판독). 단어 경계도 Claude 가 정한다.

실측(`pytmux/claude-prompt-edit-keys-measurement-2026-12-09` · Claude v2.1.337)이 정한 것:
- Claude 에는 선택이 없다 — Shift+←/→/Home/End 는 그냥 커서를 옮긴다. 우리는 Shift 없는 키를 보낸다.
- ☠ **Shift+↑/↓ 는 effort 단계를 바꾼다.** 그래서 up/down 은 ↑↓ 를 **절대 안 보내고** 셀 지도로 환산한
  ←/→ k 회다(첫 줄의 ↑ = 처음 · 끝 줄의 ↓ = 끝). 선택 중에는 그 키가 어떤 길로도 패널에 새지 않는다 —
  못 읽는 틈에 온 것은 줄에 세워 두고(`queue`), 끝내 못 읽으면 버린다.
- Ctrl+A/E 는 **현재 논리 줄**의 처음/끝이다(Shift+Home/End 의 목적지).
- ←/→ 는 자소 묶음 하나씩이다(셀 지도의 묶음과 같은 단위).

# 좌표 — «확장 인덱스»(pytmux-878)

긁기(`claude_input_map`)는 **커서 줄만** 줄 끝 공백을 커서까지 되살리고 다른 줄의 줄 끝 공백은 잃는다.
그래서 커서가 줄을 옮기면 같은 글자의 묶음 인덱스가 밀린다. 853 은 앵커·머리를 줄마다 끝 공백을 뗀 글의
인덱스로 들었고, 그 대가로 앵커가 줄 끝 공백 안에 서면 당겨지고 복사 글에서 줄 끝 공백이 빠졌다. 878
(사용자 결정 2026-12-09 — 손실을 받아들이지 않는다)부터는 선택 수명 동안 **본 끝 공백을 줄마다 기억**하고
(`Sel.pads`) 좌표 = 줄마다 «글 + 아는 끝 공백» 이다(`_Norm` · `_sync`). 앵커를 놓는 순간 커서가 그 자리에
있으므로 앵커까지의 공백은 반드시 보였다 — 그래서 앵커가 안 당겨진다. 아직 못 본 공백(커서가 안 간 줄 끝)은
**복사 때 탐침**한다: 범위 안에 끝이 드는 줄마다 커서를 옮겨 `Ctrl+E`(현재 논리 줄 끝) → 정착한 커서로 그
줄을 확정(`Sel.exact`) → 머리로 되돌아와 복사(`_on_copy`). 보내는 바이트는 이동 키뿐이다. Ctrl+G 정확 채널
(pytmux-857)을 안 쓴 까닭: 기본 꺼짐 · 새 패널에만 무장 · 호출마다 패널이 빈 화면이 된다.
절대 목적지(처음·끝·전체·위아래)는 보이지 않는 공백 때문에 모자라게 갈 수 있으므로 정착 뒤 머리가 목적지가
아니면 남은 만큼 다시 보낸다(`RETRY_MAX` 번까지 — 폐루프).

# 엔진은 순수 함수다 — `step(state, event) -> (state, actions)`

사건: `("motion", 이름, View, now)` · `("screen", View, now)`(서버 flush 틱마다 — 화면 출력 사건이자 타이머) ·
`("input",)`(사용자가 그 패널에 직접 친 입력 — 선택을 지운다).
행동: `("send", bytes)` · `("psel", 셀 구간)` · `("pass",)`(클라가 실어 보낸 종전 바이트를 그대로 —
옛 동작) · `("notice", 사유)` · `("copy", 글)`.

# 켜지는 조건(§5.8) — 하나라도 거짓이면 **종전 통과**(`pass`)하고 상태줄에 사유를 한 번 말한다

클라가 거른다: ⑥ 서버가 `prompt_edit` 을 광고했다 · ⑦ normal 모드 · 설정 `claude-edit-select` 가 off 가 아님 ·
① Claude 패널 · ③ 입력박스를 찾았다(작성창 인계와 같은 판정 — `editkeys.pane_prompt_ready`).
서버가 다시 잰다(`View`): ① `_claude` 상태 · ② 선택 메뉴 없음 · ③ 박스 + 커서 · ④ lossy 없음 ·
⑤ vim 모드 아님 · 글이 비지 않음 · 입력 동기화 아님.
"""
from __future__ import annotations

import base64
import json
import os
import time
from dataclasses import dataclass, replace
from typing import Optional

_SPEC_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                          "spec", "claude_prompt_sel.json")
with open(_SPEC_PATH, encoding="utf-8") as _fp:
    SPEC = json.load(_fp)

#: 서버 능력 낱말(`server_caps` 의 caps · `pytmuxlib/spec/server_caps.json`). 클라는 이것을 물어
#: 없으면(옛 서버) 키를 종전대로 패널로 보낸다 — Shift+→ 가 «아무 일도 안 하는 키» 가 되지 않게.
CAP = SPEC["cap"]
#: 명령 이름(`servercmd._CMD_TABLE`).
ACTION = "prompt_sel"
SELECT_SETTING = SPEC["settings"]["select"]["name"]
SELECT_VALUES = tuple(SPEC["settings"]["select"]["values"])
SELECT_DEFAULT = SPEC["settings"]["select"]["default"]
CTRL_A_SETTING = SPEC["settings"]["ctrl_a"]["name"]
CTRL_A_VALUES = tuple(SPEC["settings"]["ctrl_a"]["values"])
CTRL_A_DEFAULT = SPEC["settings"]["ctrl_a"]["default"]

#: 키 이름(정본 표기) → 걸음.
KEY_MOTIONS = {r["key"]: r["motion"] for r in SPEC["keys"]}
#: 걸음 → 자식에 보내는 바이트(left/right 는 k 회 합성의 낱알이기도 하다).
MOTION_BYTES = {k: v.encode("latin-1") for k, v in SPEC["motion_bytes"].items()}
#: 클라가 보낼 수 있는 걸음 전부(서버가 모르는 이름은 버린다).
MOTIONS = frozenset(set(KEY_MOTIONS.values()) | {"select_all", "ctrl_a", "copy", "clear"})
#: 마우스 몸짓(pytmux-859 · M3) — 입력박스 안에서 시작한 누름만 클라가 보낸다(스펙 `mouse`).
GESTURES = frozenset(SPEC["mouse"]["gestures"])
CLICK = SPEC["mouse"]["click"]
DOUBLE_CLICK_S = float(SPEC["mouse"]["double_click_s"])
_RELATIVE = ("left", "right", "word_left", "word_right", "line_start", "line_end")
_ABSOLUTE = ("up", "down", "start", "end", "select_all")

SETTLE_MAX = 0.25     # 보낸 걸음이 화면에 안 나타나도 이만큼 뒤엔 정착으로 본다(가장자리 · 무반응)
LOST_MAX = 1.0        # 선택 중 화면을 이만큼 못 읽으면(대화상자·재그림이 길다) 선택을 푼다
QUEUE_MAX = 64        # 정착을 기다리는 동안 세워 둘 걸음 수
ARROW_BATCH = 400     # 한 번에 보낼 ←/→ 상한(나머지는 다음 바퀴)
RETRY_MAX = 8         # 절대 목적지를 못 맞췄을 때 다시 보내는 바퀴 수


def select_value(value) -> str:
    """`claude-edit-select` 정규화(기본 = 스펙의 `on` · 사용자 결정 2026-12-13 · pytmux-861 — `on` 은 지우기·바꾸기
    합성 pytmux-855 까지 켠다). 모르는 값은 **기본(on)** 이 아니라 `off` — 오타 하나로 키의 뜻이
    바뀌면 안 된다(`claude_edit_undo_value` 와 같은 규칙). bool 꼴(`on`/`off`)은 그대로 낱말이다."""
    v = str(value if value is not None else "").strip().lower()
    return v if v in SELECT_VALUES else "off"


def ctrl_a_value(value) -> str:
    """`claude-edit-ctrl-a` 정규화. 모르는 값은 `line`(= Ctrl+A 의 종전 뜻)."""
    v = str(value if value is not None else "").strip().lower()
    return v if v in CTRL_A_VALUES else "line"


# ───────────────────────────── 순수 엔진 ─────────────────────────────

@dataclass(frozen=True)
class View:
    """한 순간의 패널 — 긁기(`claude_input_map` 의 `InputMap` 또는 None) + 그 밖의 막힘 사유 +
    하드웨어 커서 셀(위아래 걸음의 열)."""
    imap: object = None
    blocked: Optional[str] = None
    cursor_xy: Optional[tuple] = None
    #: 자식의 마우스 추적 `(track, sgr)`(pytmux-859) — track ≥ 1 이면 셀 클릭을 합성해 커서를 옮긴다.
    mouse: Optional[tuple] = None
    vim_mode: str = "unknown"


@dataclass(frozen=True)
class Sel:
    """패널 하나의 선택 상태. 비어 있으면(`Sel()`) 아무 일도 없다."""
    anchor: Optional[int] = None      # 확장 인덱스(`_Norm` · None = 선택 없음)
    text: Optional[str] = None        # 앵커를 놓을 때의 정규 글 — 바뀌면 선택을 푼다
    head: Optional[int] = None        # 마지막으로 **다시 읽은** 머리(확장 인덱스)
    psel: tuple = ()                  # 지금 방송한 셀 구간 ((행, 열0, 열1), …)
    wait: Optional[tuple] = None      # (마감, 보내기 전 커서(원 인덱스), 기대 머리(확장)|None, 목표(확장)|None,
                                      #  바퀴, 줄 끝 탐침인가) — 탐침(^E)이 정착하면 그 줄의 끝 공백이 확정이다
    pads: tuple = ()                  # 논리 줄마다 아는 끝 공백 수(pytmux-878 · `_Norm`) — 선택 수명 동안 는다
    exact: frozenset = frozenset()    # 끝 공백 수가 **확정**된 줄(^E 가 정착한 줄)
    probe: Optional[int] = None       # 복사 탐침 중 — 되돌아갈 머리(확장). 그동안 머리·칠은 안 움직인다
    fhard: frozenset = frozenset()    # 접힘으로 읽었으나 `Ctrl+E` 탐침이 **진짜 줄바꿈**으로 확정한 자리(원 인덱스 ·
                                      #  `InputMap.folds` 의 i · pytmux-942)
    fok: frozenset = frozenset()      # 탐침이 **접힘**으로 확정한 자리(다시 안 잰다)
    queue: tuple = ()                 # 정착을 기다리는 동안 온 걸음
    armed: bool = False               # smart Ctrl+A: 직전 입력이 통과시킨 Ctrl+A 였다
    lost: Optional[float] = None      # 선택 중 화면을 못 읽기 시작한 시각

    @property
    def active(self) -> bool:
        return (self.anchor is not None or self.wait is not None or bool(self.queue)
                or self.armed or bool(self.psel))


class _Norm:
    """긁기 하나의 **확장 좌표**(pytmux-878) — 논리 줄마다 «글 + 그 줄의 아는 끝 공백» 을 이은 묶음 목록과
    원 ↔ 확장 인덱스 다리.

    화면은 줄 끝 공백과 빈 칸을 못 가른다 — 긁기는 **커서 줄만** 커서 열까지 끝 공백을 되살린다. 그래서
    엔진은 선택 수명 동안 논리 줄마다 «본 끝 공백 수»(`pads` — `Sel.pads`)를 기억해 둔다. 확장 좌표의
    줄 길이 = 글(끝 공백을 뗀 묶음 수) + max(pads, 이 화면에 보인 끝 공백). 보인 공백은 원 묶음 그대로
    두고, 아는데 안 보이는 공백은 **가상 묶음**(" " · 그 줄 끝 셀 오른쪽 칸)으로 채운다. 그러면 커서가
    다른 줄로 가도 한 번 본 공백은 좌표에서 안 사라진다 — 앵커가 끝 공백 안에 서도 안 당겨지고, 복사
    글에 그 공백이 남는다. 아직 못 본 공백은 복사 때 `Ctrl+E` 탐침으로 잰다(`_on_motion` 의 copy).

    `text` 는 종전 그대로 **정규 글**(줄마다 끝 공백을 뗀 것)이다 — «글이 바뀌었나» 는 커서 위치와
    무관하게 재야 한다."""

    def __init__(self, imap, pads=()):
        cl, ce = list(imap.clusters), list(imap.cells)
        self.raw_n = len(cl)
        spans, s = [], 0
        for i, c in enumerate(cl):
            if c == "\n":
                spans.append((s, i))
                s = i + 1
        spans.append((s, len(cl)))
        origin = ce[0][1] if ce else 0
        out_cl, out_ce, e2r = [], [], []
        r2e = [0] * (len(cl) + 1)
        content, learned, starts, plain = [], [], [], []
        for L, (a, b) in enumerate(spans):
            vis = 0
            while b - vis > a and cl[b - vis - 1] == " ":
                vis += 1
            content.append(b - a - vis)
            plain.append("".join(cl[a:b - vis]))
            pad = max(pads[L] if L < len(pads) else 0, vis)
            learned.append(pad)
            starts.append(len(out_cl))
            for i in range(a, b):
                r2e[i] = len(out_cl)
                out_cl.append(cl[i])
                out_ce.append(ce[i])
                e2r.append(i)
            r2e[b] = len(out_cl)                    # 원 위치 b(줄 끝) = 보이는 묶음 뒤 · 가상 공백 앞
            extra = pad - vis
            if extra:
                if b > a:
                    r, c, w = ce[b - 1]
                    row, col = r, c + w
                elif b < len(cl):
                    row, col = ce[b][0], ce[b][1]
                elif a > 0:
                    row, col = ce[a - 1][0] + 1, origin
                else:
                    row, col = 0, origin
                for j in range(extra):
                    out_cl.append(" ")
                    out_ce.append((row, col + j, 1))
                    e2r.append(b)                       # 가상 공백의 원 자리 = 그 줄 끝
            if b < len(cl):
                r, c, w = ce[b]
                out_cl.append("\n")
                out_ce.append((r, c + extra, w))
                e2r.append(b)
        self._r2e, self._e2r = r2e, e2r
        self.clusters, self.cells = out_cl, out_ce
        self.n = len(out_cl)
        self.content = tuple(content)
        self.pads = tuple(learned)
        self.starts = tuple(starts)
        self.text = "\n".join(plain)
        self._origin = origin

    def norm(self, raw):
        """원 인덱스 → 확장 인덱스(이름은 종전 «정규» 시절 그대로 — promptedit 가 같은 이름을 쓴다)."""
        if raw is None:
            return None
        return self._r2e[max(0, min(raw, self.raw_n))]

    def raw(self, n):
        """확장 → 원. 가상 공백은 그 줄 끝(개행 자리)이고, 끝(n == 길이)은 원 끝이다."""
        return self._e2r[n] if 0 <= n < self.n else self.raw_n

    def line_of(self, p) -> int:
        """확장 위치 p(0…n)가 든 논리 줄. 줄 끝(개행 앞)은 그 줄이다."""
        L = 0
        for i, s0 in enumerate(self.starts):
            if s0 <= p:
                L = i
            else:
                break
        return L

    def line_end(self, L) -> int:
        return self.starts[L] + self.content[L] + self.pads[L]

    def pos_cell(self, p):
        """확장 위치 p(0…n)의 (행, 열) — 위치 p 는 묶음 p 앞이다."""
        if p < self.n:
            r, c, _w = self.cells[p]
            return r, c
        if not self.n:
            return None
        r, c, w = self.cells[-1]
        if self.clusters[-1] == "\n":
            return r + 1, self._origin           # 빈 끝 줄 — 정렬 열(첫 묶음의 열)
        return r, c + w


def _hidden(nm, p) -> bool:
    """확장 위치 p 의 묶음이 **숨은 공백**인가(pytmux-948 · `claude.hidden_space` — 폭 0 공백)."""
    return p is not None and 0 <= p < nm.n and nm.clusters[p] == " " and nm.cells[p][2] == 0


def _reread(nm, cur, known=None):
    """긁은 커서(원 인덱스) → 머리(확장). 숨은 공백(pytmux-948)에 선 커서는 아랫행 첫 묶음 앞과 화면이 같아
    긁기가 한 칸 뒤로 읽는다 — 엔진이 아는 머리(`known` — 지난 머리 · 기대 머리)가 그 숨은 공백이고 긁은
    머리가 바로 뒤면 `known` 을 믿는다(화면으로는 둘을 못 가르고, 엔진은 거기로 보냈다)."""
    head = nm.norm(cur)
    if known is not None and head == known + 1 and _hidden(nm, known):
        return known
    return head


def _relocate(i, content, old, new):
    """확장 인덱스 i 를 끝 공백 표 `old` 에서 `new`(줄마다 ≥ old)로 옮긴다 — (줄, 열) 을 거친다."""
    if i is None:
        return None
    start = 0
    for L, c in enumerate(content):
        ln = c + (old[L] if L < len(old) else 0)
        if i <= start + ln or L == len(content) - 1:
            col = min(i - start, c + new[L])
            return sum(content[k] + new[k] + 1 for k in range(L)) + max(0, col)
        start += ln + 1
    return i


def _rebase(st, content, old, new):
    """끝 공백 표가 늘었다 — 상태가 든 확장 인덱스를 전부 새 표로 옮긴다."""
    def mv(i):
        return _relocate(i, content, old, new)
    wait = st.wait
    if wait is not None:
        wait = (wait[0], wait[1], mv(wait[2]), mv(wait[3])) + tuple(wait[4:])
    return replace(st, anchor=mv(st.anchor), head=mv(st.head), wait=wait, probe=mv(st.probe))


def _sync(st, im):
    """이 화면으로 `_Norm` 을 짓고, 보인 끝 공백을 `st.pads` 에 배운다 → (새 상태, nm).
    글이 바뀌었으면(정규 글이 다르면) 아는 공백을 버린다 — 부르는 쪽이 선택을 푼다."""
    same = st.text is not None and st.text == normalized_text(im.text)
    pads = st.pads if same else ()
    nm = _Norm(im, pads)
    if not same:
        return st, nm
    old = tuple(pads) + (0,) * (len(nm.pads) - len(pads))
    if old != nm.pads:
        st = _rebase(st, nm.content, old, nm.pads)
    return replace(st, pads=nm.pads), nm


def _known(st, keep) -> dict:
    """선택을 새로 세울 때 «글이 같으면 이어받는» 확정 사실(끝 공백 · 접힘 탐침)."""
    if keep:
        return {"exact": st.exact, "fhard": st.fhard, "fok": st.fok}
    return {}


def normalized_text(text) -> str:
    """정규 글 — 줄마다 끝 공백을 뗀다(선택을 놓은 뒤 «글이 바뀌었나» 를 커서 위치와 무관하게 잰다)."""
    return "\n".join(ln.rstrip(" ") for ln in (text or "").split("\n"))


def autocomplete_open(im) -> bool:
    """자동완성 팝업이 떠 있을 꼴(pytmux-855) — 글이 `/` 로 시작(슬래시 명령) · 커서 토큰이 `@`(파일 멘션).
    그때 Claude 는 ←/→·Backspace 를 팝업과 나눠 쓸 수 있다 — 선택·선택 편집을 끈다(종전 통과)."""
    text = im.text or ""
    if text.startswith("/"):
        return True
    if im.cursor is None:
        return False
    head = "".join(im.clusters[:im.cursor])
    if not head or head[-1:].isspace():
        return False
    return head.split()[-1].startswith("@")


def refusal(view: View) -> Optional[str]:
    """선택 걸음을 받을 수 없는 사유(받을 수 있으면 None). 차례는 싼 것·큰 것부터."""
    if view.blocked:
        return view.blocked
    im = view.imap
    if im is None or im.text is None:
        return "no_box"
    if im.lossy:
        return sorted(im.lossy)[0]
    if im.text == "":
        return "empty"
    if im.cursor is None:
        return "cursor_off"
    if autocomplete_open(im):
        return "popup"
    return None


def psel_cells(nm: _Norm, lo: int, hi: int) -> tuple:
    """정규 구간 [lo, hi) → 칠할 셀 구간 `((행, 열0, 열1), …)`(열1 은 배타). 폭 0(개행)은 안 칠한다.
    같은 행에서 이어진 칸은 한 구간으로 합친다."""
    out = []
    for r, c, w in nm.cells[lo:hi]:
        if w <= 0:
            continue
        if out and out[-1][0] == r and out[-1][2] == c:
            out[-1] = (r, out[-1][1], c + w)
        else:
            out.append((r, c, c + w))
    return tuple(out)


def _vertical(nm: _Norm, head: int, cursor_xy, step: int) -> int:
    """위(-1)/아래(+1) 걸음의 목적지(정규 위치). 윗/아랫 시각 줄에서 같은 열(없으면 그 줄 끝 쪽)
    — 첫 줄에서 위 = 0, 끝 줄에서 아래 = 끝."""
    cell = nm.pos_cell(head)
    if cell is None:
        return head
    row, col = cell
    if cursor_xy is not None and cursor_xy[1] == row and cursor_xy[0] is not None:
        col = cursor_xy[0]
    rows = {}
    for p in range(nm.n + 1):
        pc = nm.pos_cell(p)
        if pc is not None:
            rows.setdefault(pc[0], []).append((pc[1], p))
    cand = sorted(r for r in rows if (r < row if step < 0 else r > row))
    if not cand:
        return 0 if step < 0 else nm.n
    target_row = cand[-1] if step < 0 else cand[0]
    spots = sorted(rows[target_row])
    left = [p for c, p in spots if c <= col]
    return left[-1] if left else spots[0][1]


def cell_hit(nm: _Norm, row: int, col: int):
    """패널 셀 `(행, 열)` → `(정규 위치, 글자 위인가)`(pytmux-859). 위치는 «그 셀의 글자 앞» 이다 — 그
    행에서 열이 셀 열 이하인 마지막 위치. 박스 위 행 = 처음(0) · 아래 행 = 끝(n) · 행 끝 너머 = 그 줄
    끝. 「글자 위」 는 그 셀이 폭 있는 묶음 위였나(끌기의 끝 글자를 넣을지 가른다)."""
    rows = {}
    for p in range(nm.n + 1):
        pc = nm.pos_cell(p)
        if pc is not None:
            rows.setdefault(pc[0], []).append((pc[1], p))
    if not rows:
        return 0, False
    order = sorted(rows)
    if row < order[0]:
        return 0, False
    if row > order[-1]:
        return nm.n, False
    if row not in rows:
        row = max(r for r in order if r < row)
        return max(p for _c, p in rows[row]), False
    spots = sorted(rows[row])
    left = [p for c, p in spots if c <= col]
    p = left[-1] if left else spots[0][1]
    on = False
    if p < nm.n:
        r, c, w = nm.cells[p]
        on = r == row and w > 0 and c <= col < c + w
    return p, on


def click_bytes(view: View, nm: _Norm, target: int) -> bytes:
    """마우스 추적을 켠 패널(Claude fullscreen)에 «그 위치 셀을 눌렀다 뗐다» 를 합성한 바이트 — 안 켰으면
    b""(그때는 ←/→ k 회). 인코딩은 클라 패스스루(`clientwidgets._encode_mouse`)와 같다: SGR(1006)이면
    `CSI < 0;열;행 M/m`, 아니면 X10. 좌표는 1 기준."""
    if not view.mouse or not view.mouse[0]:
        return b""
    cell = nm.pos_cell(target)
    if cell is None:
        return b""
    row, col = cell[0] + 1, cell[1] + 1
    if view.mouse[1]:
        return f"\x1b[<0;{col};{row}M\x1b[<0;{col};{row}m".encode()
    if row > 223 or col > 223:
        return b""
    return (b"\x1b[M" + bytes([32, 32 + col, 32 + row])
            + b"\x1b[M" + bytes([35, 32 + col, 32 + row]))


def _arrows(k: int) -> bytes:
    k = max(-ARROW_BATCH, min(ARROW_BATCH, k))
    return MOTION_BYTES["left"] * (-k) if k < 0 else MOTION_BYTES["right"] * k


def _clear(st: Sel):
    acts = [("psel", ())] if st.psel else []
    return Sel(), acts


def _readable(view: View) -> bool:
    """박스를 믿고 읽을 수 있나(글이 비었는지는 묻지 않는다 — 빈 글은 «글이 바뀌었다» 의 한 꼴이다)."""
    im = view.imap
    return (view.blocked is None and im is not None and im.text is not None
            and not im.lossy and im.cursor is not None)


def _eol_unknown(st: Sel, nm: _Norm, L: int) -> bool:
    """줄 L 의 끝 공백 수를 아직 확정하지 못했나(그 줄 끝 너머에 안 보이는 공백이 있을 수 있다)."""
    return L not in st.exact


def _start_motion(st: Sel, motion: str, view: View, now: float):
    """정착해 있고 읽을 수 있는 화면에서 걸음 하나를 시작한다."""
    im = view.imap
    st, nm = _sync(st, im)
    cur = im.cursor
    head = _reread(nm, cur, st.head if st.text == nm.text else None)
    acts = []
    if st.anchor is None or st.text != nm.text:
        anchor = 0 if motion == "select_all" else head
        keep = st.text == nm.text
        st = Sel(anchor=anchor, text=nm.text, head=head, psel=st.psel,
                 pads=nm.pads, **_known(st, keep))
    elif motion == "select_all":
        st = replace(st, anchor=0)
    st = replace(st, head=head, armed=False)
    data, expect, target, eol = b"", None, None, False
    line = nm.line_of(head)
    at_end = head >= nm.line_end(line)
    if motion in ("left", "right"):
        step = -1 if motion == "left" else 1
        if 0 <= head + step <= nm.n:
            data, expect = MOTION_BYTES[motion], head + step
            # 줄 끝을 건너는 한 걸음은 안 보이던 끝 공백에 설 수 있다 — 그때는 «움직였다» 로만 정착을 잰다.
            if motion == "right" and at_end and _eol_unknown(st, nm, line):
                expect = None
            if (motion == "left" and line > 0 and head == nm.starts[line]
                    and _eol_unknown(st, nm, line - 1)):
                expect = None
        elif motion == "right" and _eol_unknown(st, nm, line):
            data = MOTION_BYTES[motion]          # 끝 줄의 안 보이는 끝 공백으로 — 움직이면 배운다
    elif motion in ("word_left", "line_start"):
        if cur > 0:
            data = MOTION_BYTES[motion]
    elif motion in ("word_right", "line_end"):
        if head < nm.n or (motion == "line_end" and _eol_unknown(st, nm, line)):
            data = MOTION_BYTES[motion]
            eol = motion == "line_end"           # Ctrl+E 가 정착한 자리 = 그 줄의 참 끝
    else:
        if motion == "up":
            target = _vertical(nm, head, view.cursor_xy, -1)
        elif motion == "down":
            target = _vertical(nm, head, view.cursor_xy, +1)
        elif motion == "start":
            target = 0
        else:                                   # end · select_all
            target = nm.n
            if _eol_unknown(st, nm, len(nm.pads) - 1):
                # 끝 줄 너머의 안 보이는 끝 공백까지 — 닿은 뒤 Ctrl+E 한 번(pytmux-878).
                st = replace(st, queue=(("eol",),) + st.queue)
        k = target - head
        if k:
            data = _arrows(k)
            expect = head + max(-ARROW_BATCH, min(ARROW_BATCH, k))
    if data:
        acts.append(("send", data))
        st = replace(st, wait=(now + SETTLE_MAX, cur, expect, target, 0, eol))
    cells = psel_cells(nm, min(st.anchor, head), max(st.anchor, head))
    if cells != st.psel:
        st = replace(st, psel=cells)
        acts.append(("psel", cells))
    return st, acts


def im_len(im) -> int:
    return len(im.clusters)


def _goto(st: Sel, target: int, view: View, now: float, anchor=None, queue=()):
    """실커서를 확장 위치 `target` 으로 옮기기 시작한다(pytmux-859) — 선택은 `anchor` 로 새로 선다(None =
    선택 없음). 마우스 추적 패널은 셀 클릭 합성, 아니면 ←/→ k 회 — 어느 쪽이든 정착 뒤 재판독해 못
    맞췄으면 ←/→ 로 다시 보낸다(`_on_screen` 의 폐루프 · 합성 클릭을 안 받는 앱도 거기서 맞는다)."""
    im = view.imap
    st, nm = _sync(st, im)
    keep = st.text == nm.text
    cur = im.cursor
    head = _reread(nm, cur, st.head if keep else None)
    target = max(0, min(target, nm.n))
    st = Sel(anchor=anchor, text=nm.text, head=head, psel=st.psel, queue=tuple(queue),
             pads=nm.pads, **_known(st, keep))
    acts = []
    k = target - head
    if k:
        click = click_bytes(view, nm, target)
        if click:
            acts.append(("send", click))
            expect = target
        else:
            acts.append(("send", _arrows(k)))
            expect = head + max(-ARROW_BATCH, min(ARROW_BATCH, k))
        st = replace(st, wait=(now + SETTLE_MAX, cur, expect, target, 0, False))
    cells = psel_cells(nm, min(anchor, head), max(anchor, head)) if anchor is not None else ()
    if cells != st.psel:
        st = replace(st, psel=cells)
        acts.append(("psel", cells))
    return st, acts


def _tail_line(st: Sel, nm: _Norm, cell, include: bool):
    """끝점 셀이 끝 공백을 아직 확정 못 한 줄의 «아는 끝» 오른쪽(같은 행)에 떨어졌나 → 그 줄(아니면 None).

    pytmux-878 마우스: 화면은 커서가 안 간 줄의 끝 공백을 빈 칸과 못 가른다 — 그 칸을 누르면 `cell_hit` 은
    아는 끝(보인 글 끝)으로 접는다(앵커가 당겨지고 · 머리 쪽 공백이 빠졌다 — 실측 코멘트 251153). 끝점이 쓰는
    열 = 셀 열(그 셀 앞) · `include`(끌기의 «그 셀의 글자까지») 면 셀 열 + 1. 그 열이 아는 끝 열을 넘을
    때만 모른다 — 아는 끝 칸 바로 앞에 서는 클릭(글 끝 오른쪽 첫 칸)은 공백이 있든 없든 같은 자리다."""
    p, _on = cell_hit(nm, cell[0], cell[1])
    L = nm.line_of(p)
    if p != nm.line_end(L) or not _eol_unknown(st, nm, L):
        return None
    pc = nm.pos_cell(p)
    if pc is None or pc[0] != cell[0] or cell[1] + (1 if include else 0) <= pc[1]:
        return None
    return L


def _on_mouse(st: Sel, gesture: str, cell, frm, view: View, now: float, probed: bool = False):
    """마우스 몸짓 하나(pytmux-859) — point(클릭 = 커서만 · 선택 해제) · drag(앵커 = 누른 셀 · 머리 = 뗀 셀)
    · word(더블클릭 = Claude 의 Alt+B/F 경계로 낱말).

    끝점이 끝 공백을 모르는 줄의 아는 끝 너머에 떨어지면(`_tail_line`) 그 줄들을 먼저 **탐침**(아는 끝 →
    `Ctrl+E` · 복사 탐침과 같은 `_on_probe`)해 확정한 뒤 같은 몸짓을 다시 푼다(`probed` — 한 번만)."""
    if st.wait is not None:
        # 새 몸짓이 세워 둔 걸음을 대신한다(마우스는 마지막 뜻이 이긴다).
        return replace(st, queue=(("mouse", gesture, cell, frm),), probe=None), []
    why = refusal(view)
    if why is not None:
        st2, acts = _clear(st)
        return st2, acts + [("notice", why)]      # 마우스는 종전 바이트가 없다 — 패널로 안 간다
    st, nm = _sync(st, view.imap)
    if not probed and gesture in ("point", "drag"):
        if gesture == "drag" and frm is not None:
            fwd = tuple(cell) >= tuple(frm)       # 앞으로 끌면 뗀 셀 · 거꾸로면 누른 셀이 제 글자까지 든다
            ends = ((cell, fwd), (frm, not fwd))
        else:
            ends = ((cell, False),)
        lines = sorted({L for L in (_tail_line(st, nm, c, inc) for c, inc in ends) if L is not None})
        if lines:
            keep = st.text == nm.text
            acts = [("psel", ())] if st.psel else []
            rest = tuple(("probe", L) for L in lines[1:]) + (("mouse", gesture, cell, frm, True),)
            st = Sel(text=nm.text, pads=nm.pads, queue=rest, **_known(st, keep))
            st, more = _on_probe(st, lines[0], view, now)
            return st, acts + more
    p, on = cell_hit(nm, cell[0], cell[1])
    if gesture == "drag" and frm is not None:
        a, a_on = cell_hit(nm, frm[0], frm[1])
        if p >= a:
            p = p + 1 if on else p                  # 뗀 셀의 글자까지 넣는다
        else:
            a = a + 1 if a_on else a                # 거꾸로 끌면 누른 셀의 글자까지 넣는다
        if a != p:
            return _goto(st, p, view, now, anchor=a)
        return _goto(st, p, view, now)
    if gesture == "word":
        start = min(p + 1, nm.n) if on else p
        return _goto(st, start, view, now, queue=(("bare", "word_left"), "word_right"))
    return _goto(st, p, view, now)


def _on_bare(st: Sel, motion: str, view: View, now: float):
    """선택을 세우지 않는 이동 하나(word 의 첫 걸음 — 낱말 처음으로)."""
    if not _readable(view):
        return _clear(st)
    im = view.imap
    st, nm = _sync(st, im)
    cur = im.cursor
    if st.text is not None and nm.text != st.text:
        return _clear(st)
    st = replace(st, head=_reread(nm, cur, st.head), text=nm.text)
    edge = cur > 0 if motion in ("left", "word_left", "line_start") else cur < im_len(im)
    if not edge:
        return st, []
    return (replace(st, wait=(now + SETTLE_MAX, cur, None, None, 0, False)),
            [("send", MOTION_BYTES[motion])])


def _on_eol(st: Sel, view: View, now: float):
    """`Ctrl+E` 한 번 — 커서 줄의 참 끝으로(끝 공백 확정 · pytmux-878). 가장자리여도 보낸다: 화면만으로는
    커서 뒤에 안 보이는 공백이 있는지 모른다. 탐침 중(`probe`)이면 머리·칠을 안 건드린다."""
    if not _readable(view):
        return _clear(st)
    im = view.imap
    st, nm = _sync(st, im)
    if st.text is not None and nm.text != st.text:
        return _clear(st)
    if st.probe is None:
        st = replace(st, head=_reread(nm, im.cursor, st.head))
    return (replace(st, wait=(now + SETTLE_MAX, im.cursor, None, None, 0, True)),
            [("send", MOTION_BYTES["line_end"])])


def _on_probe(st: Sel, line: int, view: View, now: float):
    """복사 탐침 한 줄(pytmux-878) — 커서를 그 줄 끝(아는 만큼)으로 옮긴 뒤 `Ctrl+E` 로 참 끝을 잰다."""
    if not _readable(view):
        return _clear(st)
    im = view.imap
    st, nm = _sync(st, im)
    if nm.text != st.text:
        return _clear(st)
    if line in st.exact or line >= len(nm.pads):
        return st, []
    head = nm.norm(im.cursor)
    st = replace(st, queue=(("eol",),) + st.queue)
    target = nm.line_end(line)
    k = target - head
    if not k:
        return st, []
    return (replace(st, wait=(now + SETTLE_MAX, im.cursor, head + max(-ARROW_BATCH, min(ARROW_BATCH, k)),
                              target, 0, False)),
            [("send", _arrows(k))])


def _on_return(st: Sel, view: View, now: float):
    """탐침을 마치고 머리(`probe`)로 되돌아간다 — 정착 뒤 머리가 목적지가 아니면 폐루프가 다시 보낸다."""
    if not _readable(view):
        return _clear(st)
    im = view.imap
    st, nm = _sync(st, im)
    if nm.text != st.text or st.probe is None:
        return _clear(st)
    head = nm.norm(im.cursor)
    k = st.probe - head
    if not k:
        return st, []
    return (replace(st, wait=(now + SETTLE_MAX, im.cursor, head + max(-ARROW_BATCH, min(ARROW_BATCH, k)),
                              st.probe, 0, False)),
            [("send", _arrows(k))])


def fold_text(st: Sel, im, nm: _Norm, lo: int, hi: int) -> str:
    """확장 구간 `[lo, hi)` 의 글 — 탐침이 진짜 줄바꿈으로 확정한 접힘 자리(`st.fhard`)는 `"\\n"` 으로 되돌린다
    (pytmux-942). 복사(`_copy_text`)와 선택 편집의 잘라내기(`promptedit.start`)가 같은 이 함수를 쓴다."""
    cl = list(nm.clusters[lo:hi])
    for i, sep, _row in sorted(getattr(im, "folds", ()) or (), reverse=True):
        if i not in st.fhard:
            continue
        k = nm.norm(i) - lo
        if sep == " " and 0 <= k < len(cl) and cl[k] == " ":
            cl[k] = "\n"
        elif sep == "" and 0 < k < len(cl):
            cl.insert(k, "\n")
    return "".join(cl)


def _copy_text(st: Sel, nm: _Norm, im=None) -> str:
    lo, hi = min(st.anchor, st.head), max(st.anchor, st.head)
    if im is None:
        return "".join(nm.clusters[lo:hi])
    return fold_text(st, im, nm, lo, hi)


def _fold_need(st: Sel, im, nm: _Norm, lo: int, hi: int) -> list:
    """확장 구간 `[lo, hi)` 안의 접힘 중 아직 탐침 안 한 것 — `(원 인덱스, 윗행)`(pytmux-942)."""
    out = []
    for i, sep, row in getattr(im, "folds", ()) or ():
        if i in st.fhard or i in st.fok:
            continue
        k = nm.norm(i)
        if (lo <= k < hi) if sep == " " else (lo < k < hi):
            out.append((i, row))
    return out


def _on_fprobe(st: Sel, i: int, view: View, now: float):
    """접힘 탐침 하나(pytmux-942) — 커서를 접힌 자리의 윗행 끝(공백 접힘이면 그 공백 · 빈 이음이면 윗행 마지막
    묶음)에 세우고 `Ctrl+E`(**논리 줄** 끝 — Claude 번들 판독)를 보낸다. 커서가 윗행에 머물면 그 자리가 곧
    논리 줄 끝이다 = 진짜 줄바꿈. 아래 행으로 가면 접힘이 맞고, 지나간 행들의 접힘도 함께 확정된다."""
    if not _readable(view):
        return _clear(st)
    im = view.imap
    st, nm = _sync(st, im)
    if nm.text != st.text:
        return _clear(st)
    hit = [(sep, row) for j, sep, row in (im.folds or ()) if j == i]
    if not hit or i in st.fhard or i in st.fok:
        return st, []
    sep, row = hit[0]
    st = replace(st, queue=(("feol", i, row),) + st.queue)
    # 숨은 공백(pytmux-948)은 아랫행 처음에 그려져 윗행에 선 것으로 못 읽는다 — 윗행 마지막 묶음에 세운다.
    target = nm.norm(i if sep == " " and not _hidden(nm, nm.norm(i)) else i - 1)
    head = nm.norm(im.cursor)
    k = target - head
    if not k:
        return st, []
    return (replace(st, wait=(now + SETTLE_MAX, im.cursor, head + max(-ARROW_BATCH, min(ARROW_BATCH, k)),
                              target, 0, False)),
            [("send", _arrows(k))])


def _on_feol(st: Sel, i: int, row: int, view: View, now: float):
    """접힘 탐침의 `Ctrl+E` — 정착하면 `_on_screen` 이 커서 행으로 판정한다(`wait` 의 eol 칸 = `("fold", i, row)`)."""
    if not _readable(view):
        return _clear(st)
    im = view.imap
    st, nm = _sync(st, im)
    if nm.text != st.text:
        return _clear(st)
    return (replace(st, wait=(now + SETTLE_MAX, im.cursor, None, None, 0, ("fold", i, row))),
            [("send", MOTION_BYTES["line_end"])])


def _on_copy(st: Sel, view: View, now: float):
    """선택 복사. 범위 안에 끝이 드는 줄 중 끝 공백이 확정 안 된 줄이 있으면 먼저 **탐침**한다
    (pytmux-878): 그 줄마다 `Ctrl+E` 로 참 끝을 재고 → 머리로 돌아와 → 복사. 양끝(앵커·머리)은 늘
    커서가 서 본 자리라 탐침이 필요 없다. 탐침이 끝난 뒤의 복사(`probe` 가 서 있다)는 다시 탐침하지
    않는다 — 정착 못 한 줄은 본 만큼만 담는다."""
    if st.anchor is None or st.head is None:
        return st, []                      # 선택이 없으면 아무것도 안 한다(^C 를 대신 보내지 않는다)
    if st.probe is not None:
        st = replace(st, head=st.probe, probe=None)
        if _readable(view):
            st, nm = _sync(st, view.imap)
            if nm.text == st.text:
                return st, [("copy", _copy_text(st, nm, view.imap))]
        return st, []
    if view.imap is None or view.imap.text is None:
        return st, []
    st, nm = _sync(st, view.imap)
    if nm.text != st.text:
        return st, []
    lo, hi = min(st.anchor, st.head), max(st.anchor, st.head)
    need = [L for L in range(nm.line_of(lo), nm.line_of(hi)) if _eol_unknown(st, nm, L)]
    fneed = _fold_need(st, view.imap, nm, lo, hi)
    if not (need or fneed) or not _readable(view):
        return st, [("copy", _copy_text(st, nm, view.imap))]
    items = (tuple(("probe", L) for L in need) + tuple(("fprobe", i) for i, _row in fneed)
             + (("ret",), "copy"))
    if st.wait is None:
        return replace(st, probe=st.head, queue=items + st.queue), []
    return replace(st, queue=st.queue + (("probe_from_head",),) + items), []


def _on_motion(st: Sel, motion, view: View, now: float):
    if isinstance(motion, tuple):
        kind = motion[0]
        if kind == "mouse":
            return _on_mouse(st, motion[1], motion[2], motion[3], view, now,
                             probed=len(motion) > 4 and bool(motion[4]))
        if kind == "eol":
            return _on_eol(st, view, now)
        if kind == "probe":
            return _on_probe(st, motion[1], view, now)
        if kind == "fprobe":
            return _on_fprobe(st, motion[1], view, now)
        if kind == "feol":
            return _on_feol(st, motion[1], motion[2], view, now)
        if kind == "probe_from_head":
            return replace(st, probe=st.head), []
        if kind == "ret":
            return _on_return(st, view, now)
        return _on_bare(st, motion[1], view, now)
    if motion == "clear":
        return _clear(st)
    if motion == "copy":
        return _on_copy(st, view, now)
    selecting = st.anchor is not None
    if motion == "ctrl_a":
        if not (selecting or st.armed):
            # smart 의 첫 Ctrl+A = Claude 본래 뜻(줄 처음) 그대로. 연달아 두 번째가 전체 선택이다.
            return Sel(armed=refusal(view) is None), [("pass",)]
        motion = "select_all"
    if st.wait is not None or st.probe is not None or (selecting and not _readable(view)):
        # 정착을 기다리는 중 · 복사 탐침 중 · 선택 중인데 화면을 잠깐 못 읽음 — 세워 둔다. ⛔ 여기서
        # `pass` 하지 않는다: 선택 중에 Shift+↑/↓ 가 패널로 새면 effort 가 바뀐다.
        if len(st.queue) < QUEUE_MAX:
            st = replace(st, queue=st.queue + (motion,))
        return st, []
    why = refusal(view)
    if why is not None:
        st2, acts = _clear(st)
        if selecting:
            # 선택이 서 있던 키(글이 비었다 = 제출됨 등) — 선택을 풀 뿐 키는 패널로 안 보낸다.
            # 선택을 늘리려던 Shift+↓ 가 effort 를 바꾸면 안 된다.
            return st2, acts + [("notice", why)]
        return st2, acts + [("pass",), ("notice", why)]
    return _start_motion(st, motion, view, now)


def _on_screen(st: Sel, view: View, now: float):
    if not st.active or (st.anchor is None and st.wait is None and not st.queue):
        return st, []
    if not _readable(view):
        lost = st.lost if st.lost is not None else now
        if now - lost > LOST_MAX:
            return _clear(st)
        return replace(st, lost=lost), []
    st = replace(st, lost=None)
    im = view.imap
    st, nm = _sync(st, im)
    if st.text is not None and nm.text != st.text:
        return _clear(st)                       # 제출됨 · 다른 클라가 침 · 히스토리 — 글이 바뀌었다
    acts = []
    cur = im.cursor
    # ★ 재판독 — 머리는 언제나 지금 화면의 커서다(숨은 공백만 기대 머리·지난 머리로 가른다 · pytmux-948)
    head = _reread(nm, cur, st.wait[2] if st.wait is not None and st.wait[2] is not None else st.head)
    if st.wait is not None:
        deadline, before, expect, target, rounds, eol = st.wait
        settled = (head == expect) if expect is not None else (cur != before)
        if not settled and now < deadline:
            return st, []
        st = replace(st, wait=None)
        if isinstance(eol, tuple):
            # 접힘 탐침(pytmux-942) — Ctrl+E 가 선 행이 윗행이면 진짜 줄바꿈 · 아래면 그 사이 접힘이 전부 맞다.
            _f, fi, frow = eol
            land = view.cursor_xy[1] if view.cursor_xy is not None else None
            if land is None:
                pass
            elif land <= frow:
                st = replace(st, fhard=st.fhard | {fi})
            else:
                st = replace(st, fok=st.fok | {j for j, _s, r in (im.folds or ()) if frow <= r < land})
        elif eol:
            st = replace(st, exact=st.exact | {nm.line_of(head)})
        if target is not None and head != target and rounds < RETRY_MAX:
            k = target - head
            if k:
                acts.append(("send", _arrows(k)))
                st = replace(st, wait=(now + SETTLE_MAX, cur,
                                       head + max(-ARROW_BATCH, min(ARROW_BATCH, k)),
                                       target, rounds + 1, False))
    if st.probe is None:
        st = replace(st, head=head)
        if st.anchor is not None:
            cells = psel_cells(nm, min(st.anchor, head), max(st.anchor, head))
            if cells != st.psel:
                st = replace(st, psel=cells)
                acts.append(("psel", cells))
    if st.wait is None and st.queue:
        nxt, rest = st.queue[0], st.queue[1:]
        st, more = _on_motion(replace(st, queue=()), nxt, view, now)
        st = replace(st, queue=st.queue + rest)
        acts.extend(more)
    return st, acts


def _valid_cell(c) -> bool:
    return (isinstance(c, (list, tuple)) and len(c) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) and 0 <= v < 10000 for v in c))


def step(state: Sel, event):
    """엔진 걸음 하나 — 순수 함수. `(새 상태, 행동 목록)` 을 돌려준다(모듈 문서)."""
    kind = event[0]
    if kind == "motion":
        _k, motion, view, now = event
        if motion not in MOTIONS:
            return state, []
        return _on_motion(state, motion, view, now)
    if kind == "screen":
        _k, view, now = event
        return _on_screen(state, view, now)
    if kind == "mouse":
        _k, gesture, cell, frm, view, now = event
        if gesture not in GESTURES or not _valid_cell(cell) or (frm is not None and not _valid_cell(frm)):
            return state, []
        return _on_mouse(state, gesture, tuple(cell), tuple(frm) if frm is not None else None, view, now)
    if kind == "input":
        if not state.active:
            return state, []
        return _clear(state)
    return state, []


# ───────────────────────────── 서버 접착 ─────────────────────────────

#: 거절 사유 → 알림 키(정본 i18n `ccmsg.psel_*` · GUI 는 한국어 원문이 키다 — `en_server.rs`).
NOTICE_KEYS = {
    "placeholder": "lossy", "clipped": "lossy", "no_box": "lossy", "cursor_off": "lossy",
    "tab": "lossy", "empty": "empty", "vim": "vim", "not_prompt": "not_prompt", "sync": "sync",
    "popup": "popup", "off": "off",
}
NOTICE_KO = {
    "lossy": "입력박스를 정확히 읽을 수 없어(붙여넣기 자리표시자·넘친 입력·커서 밖 등) 직접 선택을 "
             "쓸 수 없습니다 — esc Ins 작성창에서 고치세요",
    "empty": "프롬프트가 비어 있어 고를 글이 없습니다",
    "vim": "vim 모드에서는 직접 선택을 쓰지 않습니다 — Claude 의 v 선택을 쓰세요",
    "not_prompt": "Claude 가 프롬프트 입력 상태가 아니라(대화상자·메뉴) 직접 선택을 쓸 수 없습니다",
    "sync": "입력 동기화 중에는 직접 선택을 쓸 수 없습니다",
    "popup": "자동완성 목록(/ 명령 · @ 파일)이 떠 있어 직접 선택을 쓰지 않습니다",
    "off": "이 패널은 직접 편집이 연달아 어긋나 직접 선택을 껐습니다 — esc Ins 작성창을 쓰세요",
}


def server_view(server, p, win=None) -> View:
    """서버 패널 하나의 `View` — 판정 재료를 전부 서버 격자에서 읽는다."""
    from .editkeys import menu_near_box
    from .servermixin import screen_text
    blocked = None
    if win is not None and getattr(win, "sync", False):
        blocked = "sync"
    elif not getattr(p, "_claude", None):
        blocked = "not_prompt"
    try:
        lines = screen_text(p.screen).split("\n")
    except Exception:
        return View(None, blocked or "not_prompt")
    if blocked is None:
        # 클라의 싼 판정(`pane_prompt_ready` → `editkeys.prompt_ready`)과 같은 규칙 — 선택 메뉴는
        # 입력 구획 곁에 있을 때만 막는다(pytmux-851 후속). 구획을 못 찾으면 화면 어디든 메뉴가
        # 보이면 막는다(보수 쪽 — 종전 `menu_on_screen` 과 같다).
        from .claude import _CHOICE_RE, claude_input_region
        region = claude_input_region(lines, p.screen.cursor.y)
        if (menu_near_box(lines, region) if region is not None
                else any(_CHOICE_RE.search(ln) for ln in lines)):
            blocked = "not_prompt"
    from . import promptvim
    known_vim = getattr(p, "_psel_vim", False)
    vim_mode = promptvim.screen_mode(lines, p.screen.cursor.y, known_vim)
    if blocked is None and vim_mode != promptvim.UNKNOWN:
        p._psel_vim = known_vim = True
    if getattr(p, "_psel_off", False):
        # 끈 것은 회로 차단기다(pytmux-861 결함 F) — 세션이 바뀌었거나 쉬는 시간이 지났으면 다시 켠다.
        from . import promptedit as _pe
        _pe.rearm_if_due(p, time.monotonic())
    if blocked is None and getattr(p, "_psel_off", False):
        blocked = "off"                 # 직접 편집이 연달아 어긋났다(pytmux-855 ④) — 이 패널은 끈다
    if blocked is None and (known_vim or (
            any("-- " in line for line in lines)
            and promptvim.uncertain_footer(lines, p.screen.cursor.y))):
        blocked = "vim"
    imap = server._claude_composer_map(p)
    cur = p.screen.cursor
    xy = (None if getattr(cur, "hidden", False) else cur.x, cur.y)
    mouse = (int(getattr(p, "mouse_track", 0) or 0), bool(getattr(p, "mouse_sgr", False)))
    return View(imap, blocked, xy, mouse, vim_mode)


def put_psel(msg: dict, pane) -> None:
    """layout 의 패널 항목에 `psel` 칸을 싣는다 — **비어 있으면 칸이 없다**(옛 서버와 바이트 동일 ·
    옛 클라는 모르는 칸을 무시). 값 = `[[행, 열0, 열1], …]`(패널 내용 좌표 · 열1 배타)."""
    cells = getattr(pane, "_psel_cells", ())
    if cells:
        msg["psel"] = [list(c) for c in cells]


def _write(server, p, data: bytes) -> None:
    """합성 걸음을 자식에 쓴다 — 사용자 입력 길(`_handle_input`)을 **안** 지난다(그 길의 훅이 선택을
    지운다). 스크롤백 보기 복귀와 에코 빠른 길 창은 사용자 입력과 같이 한다."""
    try:
        server._reset_view(p)
    except Exception:
        pass
    try:
        if p.pty is not None:
            p.pty.write(data)
            p._input_at = time.monotonic()
    except OSError:
        pass


def _set_cells(server, p, cells) -> bool:
    if tuple(getattr(p, "_psel_cells", ())) == tuple(cells):
        return False
    p._psel_cells = tuple(cells)
    return True


def _broadcast(server, p) -> None:
    sess = server._session_of_pane(p)
    if sess is not None:
        server._broadcast_session(sess)


async def _passthrough(server, client, pid, fallback) -> None:
    """거절 — 클라가 실어 보낸 **종전 바이트**를 사용자 입력 길 그대로 보낸다(`serverio` 의 `input`
    갈래와 같은 차례: 원격 보기면 상류로, 아니면 `_handle_input`). 그래서 옛 동작과 한 바이트도
    다르지 않다(입력 동기화·exit! 필터·프롬프트 추적까지)."""
    if not isinstance(fallback, str) or not fallback:
        return
    inp = {"t": "input", "data": fallback, "pane": pid}
    if getattr(client, "remote_view", None) and server.remote_relay(client, inp):
        return
    client.last_active = time.monotonic()
    server._handle_input(client, inp)
    try:
        await server._remirror_if_size_changed(client.session)
    except Exception:
        server._log_error("prompt_sel(remirror)")


async def server_prompt_sel(server, client, sess, motion, pid, fallback, req_token=None,
                            cell=None, frm=None) -> None:
    """`prompt_sel {motion, pane, fallback}` — `servercmd._CMD_TABLE` 의 줄(HANDLED ·
    `featurecalls_io.server_prompt_sel` 을 지나 온다). 마우스 몸짓(pytmux-859)은
    `{motion: point|drag|word, pane, cell, from?}` 이다."""
    if motion in GESTURES:
        await _server_gesture(server, client, sess, motion, pid, cell, frm)
        return
    if motion not in MOTIONS:
        return
    order = server._copy_order(client) if motion == "copy" else None
    win = sess.active_window if sess else None
    p = None
    if not getattr(client, "remote_view", None) and win is not None \
            and server._popup_pane_for(sess, pid) is None:
        p = win.pane_by_id(pid)
    if p is None or getattr(p, "content", None) is not None:
        # 원격 보기 · 팝업 · 없는 패널 — 엔진은 로컬 트리 패널만 다룬다. 걸음이 아닌 것(clear·copy)은
        # 할 일이 없고, 키 걸음은 종전 바이트로.
        if motion not in ("clear", "copy"):
            await _passthrough(server, client, pid, fallback)
        return
    st = getattr(p, "_psel", None) or Sel()
    native = getattr(p, "_vim_selection", None)
    view = server_view(server, p, win) if motion != "clear" or native else View()
    if view.blocked == "vim" or native:
        from . import promptvim
        if not await promptvim.select(server, client, p, win, view, motion, req_token):
            if motion not in ("clear", "copy"):
                await _passthrough(server, client, pid, fallback)
        return
    st, acts = step(st, ("motion", motion, view, time.monotonic()))
    # `pass` 를 **먼저** 한다 — 그 길의 입력 훅(`server_input`)이 패널 상태를 지우므로, 새 상태(예:
    # smart Ctrl+A 의 armed)는 그 뒤에 얹는다.
    if any(a[0] == "pass" for a in acts):
        await _passthrough(server, client, pid, fallback)
    p._psel = st
    changed = False
    for a in acts:
        kind = a[0]
        if kind == "send":
            _write(server, p, a[1])
        elif kind == "psel":
            changed |= _set_cells(server, p, a[1])
        elif kind == "notice":
            await _notice_once(server, client, p, a[1])
        elif kind == "copy":
            await server._send_user_copy(client, _selection_msg(a[1], req_token), order)
    if motion == "copy" and not any(a[0] == "copy" for a in acts) and "copy" in st.queue:
        # 끝 공백 탐침이 먼저 돈다(pytmux-878) — 복사 회신은 탐침이 끝난 틱에서 이 클라에게 간다.
        p._psel_copy_to = (client, req_token, order)
    if st.anchor is not None:
        p._psel_noticed = set()          # 선택이 섰다 — 다음 거절은 다시 한 번 말한다
    if changed:
        server._broadcast_session(sess)


def _selection_msg(text, req_token=None) -> dict:
    resp = {"t": "selection", "text": text}
    if req_token is not None:
        resp["_req_token"] = req_token
    return resp


async def _server_gesture(server, client, sess, gesture, pid, cell, frm) -> None:
    """마우스 몸짓 하나(pytmux-859). 원격 보기·팝업·없는 패널·스크롤백을 보는 패널(클라의 행이 라이브
    화면의 행이 아니다)이면 아무것도 안 한다 — 몸짓에는 종전 바이트가 없다."""
    if not _valid_cell(cell) or (frm is not None and not _valid_cell(frm)):
        return
    win = sess.active_window if sess else None
    if getattr(client, "remote_view", None) or win is None or server._popup_pane_for(sess, pid) is not None:
        return
    p = win.pane_by_id(pid)
    if p is None or getattr(p, "content", None) is not None or getattr(p, "scroll", 0):
        return
    st = getattr(p, "_psel", None) or Sel()
    st, acts = step(st, ("mouse", gesture, cell, frm, server_view(server, p, win), time.monotonic()))
    p._psel = st
    changed = False
    for a in acts:
        if a[0] == "send":
            _write(server, p, a[1])
        elif a[0] == "psel":
            changed |= _set_cells(server, p, a[1])
        elif a[0] == "notice":
            await _notice_once(server, client, p, a[1])
    if st.anchor is not None:
        p._psel_noticed = set()
    if changed:
        server._broadcast_session(sess)


async def _notice_once(server, client, p, why) -> None:
    group = NOTICE_KEYS.get(why, "lossy")
    said = getattr(p, "_psel_noticed", None)
    if said is None:
        said = p._psel_noticed = set()
    if group in said:
        return
    said.add(group)
    note = server._notice_msg(f"ccmsg.psel_{group}", NOTICE_KO[group], severity="info")
    await server._send_to(client, note)


def server_tick(server, sess) -> None:
    """flush 틱마다(`claude.server_scan`) — 선택 상태가 있는 패널만 화면을 다시 읽어 엔진에 먹인다.
    정착 판정·재판독·마감(타이머)이 전부 이 한 사건이다."""
    now = time.monotonic()
    for t in sess.tabs:
        w = t.window
        for p in w.panes():
            st = getattr(p, "_psel", None)
            if st is None or not (st.anchor is not None or st.wait is not None or st.queue):
                continue
            seq = getattr(p, "_feed_seq", None)
            if (seq == getattr(p, "_psel_seq", object()) and st.wait is None
                    and st.lost is None and not st.queue):
                continue                    # 화면이 그대로고 기다릴 것도 없다
            p._psel_seq = seq
            st2, acts = step(st, ("screen", server_view(server, p, w), now))
            p._psel = st2
            changed = False
            for a in acts:
                if a[0] == "send":
                    _write(server, p, a[1])
                elif a[0] == "psel":
                    changed |= _set_cells(server, p, a[1])
                elif a[0] == "copy":
                    # 탐침 뒤로 미룬 복사(pytmux-878) — 물은 클라에게만.
                    to = getattr(p, "_psel_copy_to", None)
                    p._psel_copy_to = None
                    if to is not None:
                        server._spawn(server._send_user_copy(
                            to[0], _selection_msg(a[1], to[1]), to[2]), "prompt_sel_copy")
            if changed:
                server._broadcast_session(sess)
    # 직접 편집(M2 · pytmux-855)의 정착·검증·복구·입력 게이트 상한 — 같은 틱 사건이다.
    from . import promptedit
    promptedit.server_tick(server, sess)


def server_input(server, pane) -> None:
    """사용자가 그 패널에 직접 친 입력·붙여넣기 — 선택을 지운다(§5.3 «선택 해제»: 다른 클라가 쳐도)."""
    st = getattr(pane, "_psel", None)
    if st is None or not st.active:
        return
    pane._psel, _acts = step(st, ("input",))
    pane._psel_copy_to = None            # 탐침 중이던 복사(pytmux-878)는 선택과 함께 없어진다
    if _set_cells(server, pane, ()):
        _broadcast(server, pane)


# ───────────────────────────── 클라 접착(정본) ─────────────────────────────

def motion_for(key: str, ctrl_a_mode: str, selecting: bool) -> Optional[str]:
    """정본 키 이름 → 걸음(아니면 None). Ctrl+C 는 선택이 있을 때만 걸음이다."""
    m = KEY_MOTIONS.get(key)
    if m is not None:
        return m
    if key == SPEC["ctrl_a"]["key"]:
        return SPEC["ctrl_a"].get(ctrl_a_mode)
    if key == SPEC["copy"]["key"] and selecting:
        return SPEC["copy"]["motion"]
    return None


def valid_psel(raw, w=None, h=None) -> tuple:
    """layout 의 `psel` 칸을 믿을 수 있는 모양으로 — 정수 셋 `[행, 열0, 열1]`(열0 < 열1)만, 패널 크기가
    주어지면 그 안으로 자른다. 모양이 틀린 줄은 버린다(합성이 매 프레임 예외를 내면 화면이 언다)."""
    out = []
    if not isinstance(raw, list):
        return ()
    for item in raw[:4096]:
        if not (isinstance(item, (list, tuple)) and len(item) == 3
                and all(isinstance(v, int) and not isinstance(v, bool) for v in item)):
            continue
        r, a, b = item
        if w is not None:
            a, b = max(0, a), min(b, w)
        if h is not None and not (0 <= r < h):
            continue
        if r < 0 or a >= b:
            continue
        out.append((r, a, b))
    return tuple(out)


def _layout_pane(app, pid):
    for p in (getattr(app, "layout", None) or {}).get("panes", []) or []:
        if p.get("id") == pid:
            return p
    return None


def pane_selecting(app, pid) -> bool:
    p = _layout_pane(app, pid)
    return bool(p and valid_psel(p.get("psel")))


def _target(app):
    """선택 키가 갈 패널 — 팝업이 떠 있으면 None(엔진은 트리 패널만 다룬다 · 키는 종전대로 팝업으로)."""
    layout = getattr(app, "layout", None) or {}
    if layout.get("popup"):
        return None
    return layout.get("active")


def _enabled(app) -> bool:
    if select_value(getattr(app, "claude_edit_select", SELECT_DEFAULT)) == "off":
        return False
    knows = getattr(app, "server_knows", None)
    return bool(callable(knows) and knows(CAP))


def client_release(app, event) -> None:
    """normal 모드의 키 **맨 앞** — 선택이 서 있는데 선택 문법 밖의 키가 오면 선택을 지우라고 알린다.
    키는 그대로 평소 길로 간다(Esc 는 esc 모드로, F12 는 프롬프트로, 글자는 패널로 · §5.3)."""
    if getattr(event, "character", None) == "\x00":
        return                       # Windows 콘솔의 수식키 단독 아티팩트 — 키가 아니다
    pid = _target(app)
    if pid is None or not pane_selecting(app, pid):
        return
    mode = ctrl_a_value(getattr(app, "claude_edit_ctrl_a", CTRL_A_DEFAULT))
    if _enabled(app) and motion_for(event.key, mode, True) is not None:
        return
    from .promptedit import client_is_edit_key
    if client_is_edit_key(app, event):
        return                       # 선택 편집 키(지우기·잘라내기·대체 글자 — pytmux-855)는 선택을 쓴다
    app.send_cmd(ACTION, motion="clear", pane=pid)


def client_key(app, event, fallback: bytes) -> bool:
    """패널로 보내기 직전의 키 — 선택 걸음이면 `prompt_sel` 을 보내고 True(키를 먹었다).

    `fallback` = 이 키가 종전 길로 보냈을 바이트(편집 키 번역 · kitty 플래그까지 반영된 것). 서버가
    거절하면 그것을 그대로 패널에 쓴다 — 거절된 키의 바이트는 옛 동작과 같다."""
    pid = _target(app)
    if pid is None or not _enabled(app):
        return False
    selecting = pane_selecting(app, pid)
    mode = ctrl_a_value(getattr(app, "claude_edit_ctrl_a", CTRL_A_DEFAULT))
    motion = motion_for(event.key, mode, selecting)
    if motion is None:
        return False
    if motion == "copy":
        app._copy_unwrap_geom = (0, 0)          # 프롬프트 글은 앱이 접은 줄바꿈이 없다 — 펴지 않는다
        app._expect_selection()
        app.send_cmd(ACTION, motion="copy", pane=pid)
        return True
    if not selecting:
        from .editkeys import pane_prompt_ready
        if not pane_prompt_ready(app, pid):
            return False                         # 싼 판정에서 이미 아니다 — 서버를 안 거친다
    app.send_cmd(ACTION, motion=motion, pane=pid,
                 fallback=base64.b64encode(fallback or b"").decode("ascii"))
    return True


# ─────────────── 클라 접착(정본) — 입력박스 안 마우스(pytmux-859 · M3) ───────────────
#
# 차례(두 클라 같다 — GUI `SessionView::prompt_mouse_*`):
# 1. 캔버스 누름(normal 모드 · 팝업 없음)마다 `client_mouse_down` 이 **먼저** 본다. 수식키 없는 왼쪽
#    누름이 Claude 패널의 입력 구획 안이고 그 패널이 프롬프트 입력 상태면 그 누름을 잡는다(True).
# 2. 그 밖의 누름은 잡지 않고(False · 평소 길 그대로), 선택이 서 있으면 `clear` 를 먼저 보낸다
#    (마우스 해제 조건 — 키의 `client_release` 와 같은 자리).
# 3. 잡은 누름의 끌기는 `client_mouse_move` 가 먹고, 뗌에서 `client_mouse_up` 이 몸짓 하나를 보낸다.

def _pane_rect(app, pid):
    p = _layout_pane(app, pid)
    if p is None:
        return None
    return p.get("x", 0), p.get("y", 0), p.get("w", 0), p.get("h", 0)


def prompt_box_rows(app, pid):
    """그 패널의 입력 구획 행 `(위, 아래)`(양끝 포함) — 프롬프트 입력 상태가 아니면 None. 판정은 편집 키
    번역·선택 걸음과 같은 `pane_prompt_ready` 이고, 구획은 같은 파서(`claude_input_region`)다."""
    from .editkeys import pane_prompt_ready
    if not pane_prompt_ready(app, pid):
        return None
    content = (getattr(app, "pane_content", None) or {}).get(pid)
    if not content:
        return None
    rows, cursor = content
    lines = ["".join(seg[0] for seg in row) for row in rows]
    from .claude import claude_input_region
    return claude_input_region(lines, cursor[1] if cursor else None)


def mouse_box_cell(app, x, y):
    """캔버스 칸 `(x, y)` 가 어느 패널의 입력 구획 안이면 `(패널, (행, 열))`(패널 내용 좌표), 아니면 None."""
    layout = getattr(app, "layout", None) or {}
    if layout.get("popup"):
        return None
    for p in layout.get("panes", []) or []:
        px, py, pw, ph = p.get("x", 0), p.get("y", 0), p.get("w", 0), p.get("h", 0)
        if px <= x < px + pw and py <= y < py + ph:
            region = prompt_box_rows(app, p["id"])
            row, col = y - py, x - px
            if region is not None and region[0] <= row <= region[1]:
                return p["id"], (row, col)
            return None
    return None


def _mouse_release(app) -> None:
    pid = _target(app)
    if pid is not None and pane_selecting(app, pid):
        app.send_cmd(ACTION, motion="clear", pane=pid)


def client_mouse_down(app, x, y, button=1, mods=()) -> bool:
    """캔버스 누름 맨 앞(차례 1·2). 잡았으면 True — 부른 쪽은 마우스를 붙잡고 평소 갈래를 건너뛴다."""
    app._psel_mouse = None
    if getattr(app, "mode", "normal") != "normal":
        return False
    hit = None
    if button == 1 and not any(mods) and _enabled(app):
        hit = mouse_box_cell(app, x, y)
    if hit is None:
        _mouse_release(app)
        return False
    pid, cell = hit
    app._psel_mouse = {"pane": pid, "from": cell, "press": (x, y), "moved": False}
    return True


def client_mouse_move(app, x, y) -> bool:
    """잡은 누름의 끌기 — 임계(`mouse-drag-threshold`) 이상 움직이면 drag 로 확정한다."""
    g = getattr(app, "_psel_mouse", None)
    if g is None:
        return False
    thr = max(1, int(getattr(app, "mouse_drag_threshold", 3) or 1))
    px, py = g["press"]
    if max(abs(x - px), abs(y - py)) >= thr:
        g["moved"] = True
    return True


def gesture_for(press_pane, from_cell, moved, cell, last_click, now):
    """뗌 → 몸짓 이름(순수 · GUI `proto::prompt_sel::gesture_for` 와 같은 규칙). `last_click` =
    `(패널, 셀, 시각)` 또는 None."""
    if moved:
        return "drag"
    if (last_click is not None and last_click[0] == press_pane and tuple(last_click[1]) == tuple(from_cell)
            and 0 <= now - last_click[2] <= DOUBLE_CLICK_S):
        return "word"
    return CLICK


def client_mouse_up(app, x, y, now=None) -> bool:
    """잡은 누름을 놓는다 — 몸짓 하나를 보낸다(차례 3). 잡은 것이 없으면 False."""
    g = getattr(app, "_psel_mouse", None)
    if g is None:
        return False
    app._psel_mouse = None
    now = time.monotonic() if now is None else now
    pid = g["pane"]
    rect = _pane_rect(app, pid)
    if rect is None:
        return True
    px, py, pw, ph = rect
    cell = (max(0, min(ph - 1, y - py)), max(0, min(pw - 1, x - px)))
    last = getattr(app, "_psel_last_click", None)
    gesture = gesture_for(pid, g["from"], g["moved"], cell, last, now)
    if pid != (getattr(app, "layout", None) or {}).get("active"):
        app.send_cmd("select_pane_id", id=pid)
    if gesture == "drag":
        app._psel_last_click = None
        app.send_cmd(ACTION, motion="drag", pane=pid, cell=list(cell), **{"from": list(g["from"])})
    else:
        # word 뒤의 세 번째 클릭은 다시 click 이다(줄 선택은 없다).
        app._psel_last_click = None if gesture == "word" else (pid, g["from"], now)
        app.send_cmd(ACTION, motion=gesture, pane=pid, cell=list(g["from"]))
    return True


def paint(app, cells, W, H) -> None:
    """layout 의 `psel` 을 합성 캔버스에 **반전**으로 칠한다(정본 = 셀 반전 · GUI = 제 선택 색)."""
    from ..clientutil import _with_reverse
    for p in (getattr(app, "layout", None) or {}).get("panes", []) or []:
        sel = valid_psel(p.get("psel"), p.get("w"), p.get("h"))
        if not sel:
            continue
        px, py = p.get("x", 0), p.get("y", 0)
        for r, a, b in sel:
            gy = py + r
            if not (0 <= gy < H):
                continue
            row = cells[gy]
            for gx in range(max(0, px + a), min(W, px + b)):
                ch, st = row[gx]
                row[gx] = (ch, _with_reverse(st))
