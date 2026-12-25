"""세션 / 윈도우 / 패널(분할 트리) 모델."""
from __future__ import annotations

import asyncio  # noqa: F401  (타입 주석용)
import os
import re
import time
from itertools import chain, islice
from collections import deque
from functools import lru_cache

from . import sshwrap, vtconst
# 스크롤백 행의 압축 꼴(pytmux-894 ①). 글자만 읽는 독자(`line_text`)와 행을 통째로 펴는 독자
# (`_serialize_cells`·`_serialize_line`)가 셀 dict 를 안 거치는 지름길을 탄다.
from .nativescreen import _SENT as _PACKED_STUB
from .nativescreen import PackedRow as _PackedRow
from .protocol import (HISTORY, MIN_H, MIN_W, SYNC_OUTPUT_MAX_DEFER,
                       SYNC_OUTPUT_MAX_HOLD, clamp_history_limit, conv_color,
                       set_winsize)

def _featurecalls():
    """패널 생성·리셋·직렬화·복원에서 기능을 직접 부르는 차례표(pytmux-808 S09).

    지연 import 다 — 기능 패키지(`claude` 등)가 이 모듈을 읽으므로 머리에서 읽으면 순환이 된다.
    종전 `plugins.get()` 싱글턴(레지스트리 훅 순회 · pytmux-812 에서 삭제)을 대신한다."""
    from . import featurecalls_life
    return featurecalls_life


# 단말 질의(CPR/DSR/DA) 응답을 자식 stdin 으로 되돌릴지 — **Windows(ConPTY)에서는 끈다**
# (Pane._reply_to_child 주석 참조). 모듈 상수라 테스트가 monkeypatch 로 양쪽을 다 돈다.
# 예외 하나(pytmux-919): 패널의 pty 가 «호스트가 질의를 넘긴다»(`forwards_queries is True` —
# 번들 OpenConsole 만)고 밝히면 DA1·DSR·CPR **셋만** 답한다(`Pane._reply_query`).
# 예외 둘(pytmux-893 3회차): kitty `CSI ? u` · XTQMODKEYS `CSI ? 4 m` 의 답은 호스트와 무관하게
# 간다(`_reply_to_child(kbd_query=True)`) — 두 호스트 다 그 둘을 스스로 답하지 않고 넘긴다.
REPLY_TO_CHILD = os.name != "nt"


@lru_cache(maxsize=8192)
def _style_key(fg, bg, bold, italics, underscore, reverse, strike,
               ul_kind=0, ul_color="default", dim=False, link=None):
    """Char 스타일 필드 → 직렬화 런 키(정렬된 튜플). render 핫루프가 셀마다
    dict 생성+sort 하던 것을 메모이즈한다(B3) — 대부분 셀이 같은 스타일이라 적중률
    높음. 키에서 `dict(key)` 로 스타일 dict 를 복원한다(클라 _darken_style lru_cache 선례)."""
    d = {}
    f = conv_color(fg)
    b = conv_color(bg)
    if f:
        d["f"] = f
    if b:
        d["b"] = b
    if bold:
        d["bo"] = 1
    if italics:
        d["it"] = 1
    if underscore:
        d["un"] = 1
        if ul_kind:
            d["uk"] = ul_kind        # 2=이중 3=물결 4=점선 5=파선 (없으면 단일)
        uc = conv_color(ul_color)
        if uc:
            d["uc"] = uc
    if dim:
        d["di"] = 1
    if reverse:
        d["rv"] = 1
    if strike:
        d["st"] = 1
    if link:
        # pytmux-783 OSC 8 — 링크는 런을 가르는 단위라 스타일과 같은 자리에 싣는다(새 메시지·
        # id 표 없음 → 델타·full·재접속·페더레이션 중계가 값 비교로 그대로 맞는다). 옛 클라는
        # 모르는 키라 무시한다. 여는 허용 목록은 클라 한 곳(`links.is_openable`)이 쥔다.
        d["ln"] = link
    return tuple(sorted(d.items()))


@lru_cache(maxsize=8192)
def _key_to_style(key):
    """정렬 튜플 스타일 키 → 스타일 dict. _serialize_row 가 런마다 `dict(key)` 를 새로
    할당(빈 스타일도 `dict(())` 빈 dict)하던 것을 메모(P2). 대부분 셀이 같은 스타일이라
    적중률 높음. 반환 dict 는 **공유**되므로 호출측은 읽기전용으로만 다룬다 — match
    하이라이트는 `{**st,'rv':1}` 로 복사하고, serverio 는 `==` 비교·JSON 인코딩만 한다."""
    return dict(key)


def _ph_blank_key(ch):
    """빈칸으로 보내는 플레이스홀더 칸(pytmux-793 후속)의 스타일 키 — **바탕만** 지킨다.

    전경색·밑줄색은 플레이스홀더에서 «그림 id·배치 id» 라는 부호일 뿐 칠할 색이 아니고, 밑줄·
    취소선은 빈칸 위에도 그려지므로 뺀다. 반전(``rv``)이면 보이는 바탕이 전경색이라 그때만
    전경색을 함께 남긴다. 링크는 칸의 성질이라 남긴다."""
    rev = bool(ch.reverse)
    return _style_key(ch.fg if rev else "default", ch.bg, False, False, False, rev, False,
                      0, "default", False, getattr(ch, "link", None))


def _cell_style_key(ch):
    """셀 → 직렬화 런 키. 셀의 **스타일 필드 전부**를 `_style_key` 에 넘긴다(글자 `data` 만 뺀다)."""
    return _style_key(ch.fg, ch.bg, ch.bold, ch.italics, ch.underscore, ch.reverse,
                      getattr(ch, "strikethrough", False),
                      getattr(ch, "ul_kind", 0),
                      getattr(ch, "ul_color", "default"),
                      getattr(ch, "dim", False),
                      getattr(ch, "link", None))


#: 셀(`Char` 값 그대로) → 런 키(pytmux-888). 셀은 불변 NamedTuple 이라 **셀 전체**를 키로 쓰면
#: 스타일 필드를 하나도 빠뜨릴 수 없다 — 필드를 골라 키를 짓는 지름길은 필드가 늘 때 조용히
#: 낡는다(``tests/test_serialize_fast.py`` 가 필드마다 그것을 잰다). 상한을 넘으면 통째로 비운다.
_CELL_KEY: dict = {}
_CELL_KEY_MAX = 8192


def _serialize_cells(line, cols):
    """`Pane._serialize_row` 의 빠른 길 — 플레이스홀더 칸이 없는 줄(거의 전부).

    결과는 셀마다 `_cell_style_key` 를 부르던 종전 루프와 **바이트 동일**하다. 다른 점은
    스타일 키를 얻는 길뿐이다: ① 앞 칸과 **같은 셀 객체**면(빈칸·같은 펜으로 찍은 같은 글자)
    앞 칸의 키를 그대로 쓰고 ② 아니면 셀 값으로 메모(`_CELL_KEY`)를 찾는다. 셀마다 속성 열한
    개를 읽어 `lru_cache` 키를 짓던 비용(200x50 풀 프레임 3~4 ms 의 대부분)이 사라진다."""
    if type(line) is _PackedRow:
        line = line.cells(cols)          # 스크롤백 행은 한 번에 편다(칸마다 `row[x]` 대신)
    segs = []
    cur_text = []
    append = cur_text.append
    cur_key = None
    prev = None
    key = None
    memo = _CELL_KEY
    for x in range(cols):
        ch = line[x]
        if ch is not prev:
            prev = ch
            try:
                key = memo.get(ch)
            except TypeError:                 # 해시 못 하는 셀(시험의 가짜 셀) — 메모 없이
                key = _cell_style_key(ch)
            else:
                if key is None:
                    key = _cell_style_key(ch)
                    if len(memo) >= _CELL_KEY_MAX:
                        memo.clear()
                    memo[ch] = key
        data = ch.data
        if data == "":
            # 와이드 문자(이모지·CJK)의 연속 셀: 보내지 않는다(클라이언트가
            # 문자 폭만큼 칸을 차지). 공백으로 바꾸면 한 칸씩 밀린다.
            continue
        if not data:
            data = " "
        if key is not cur_key and key != cur_key:
            if cur_text:
                segs.append(["".join(cur_text), _key_to_style(cur_key)])
            cur_text = [data]
            append = cur_text.append
            cur_key = key
        else:
            append(data)
    if cur_text:
        segs.append(["".join(cur_text), _key_to_style(cur_key)])
    return _boost_claude_prompt_bar(_fill_flanked_gaps(segs))


SEARCH_REGEX_PREFIX = "re:"       # 검색어가 이것으로 시작하면 나머지는 정규식(pytmux-789)
SEARCH_MAX_PATTERN = 200           # 서버 단일 루프 보호 — 너무 긴 식은 거절
SEARCH_HL_STYLE = {"b": "yellow", "f": "black"}   # 맞은 곳 전체 강조(두 클라가 그대로 그린다)

# OS 알림 재료(pytmux-788). 패널 안 앱이 보낸 글이라 길이·건수에 상한을 둔다 — 상한이
# 없으면 OSC 9 를 쏟는 프로그램 하나가 서버 메모리와 모든 클라의 알림 창을 채운다.
ALERT_TITLE_MAX = 128
ALERT_BODY_MAX = 512
ALERT_MAX_PENDING = 4
# ConEmu 는 OSC 9 를 하위 명령(`9;4;<st>;<pr>` 진행 표시 · `9;9;<cwd>` 등)으로도 쓴다.
# 숫자 하나 + `;`(또는 끝)으로 시작하면 알림이 아니라 그 하위 명령이다.
_CONEMU_OSC9_RE = re.compile(r"\d+(;|$)")
_ALERT_CTRL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def _alert_text(s: str, limit: int) -> str:
    """알림 글 다듬기 — 제어 문자(ESC·BEL·C1 포함)를 공백으로 펴고 앞뒤를 깎아 자른다.

    ⛔ 이 글은 클라가 바깥 단말에 OSC 로 **다시 쓸 수 있다**(정본 TUI 패스스루). 제어 문자가
    남으면 패널 앱이 바깥 단말에 임의 시퀀스를 밀어 넣는 통로가 된다."""
    return _ALERT_CTRL_RE.sub(" ", s).strip()[:limit]


def parse_osc_alert(code: str, param: str):
    """OSC 9 / OSC 777 본문 → ``(title, body)`` 또는 None(알림이 아님).

    - ``OSC 9 ; <body>`` — iTerm2 꼴. 제목은 없다(클라가 탭 이름으로 채운다).
      ConEmu 하위 명령(``9;4;…``)은 알림이 아니다.
    - ``OSC 777 ; notify ; <title> ; <body>`` — rxvt-unicode 꼴. 본문에는 ``;`` 가 들어올
      수 있어 셋째 칸부터 끝까지가 본문이다. ``notify`` 가 아닌 777(은퇴한 ``pytmux;cc-title``
      표식 등)은 알림이 아니다.
    """
    if code == "9":
        if _CONEMU_OSC9_RE.match(param):
            return None
        body = _alert_text(param, ALERT_BODY_MAX)
        return ("", body) if body else None
    if code == "777":
        head, _, rest = param.partition(";")
        if head != "notify":
            return None
        title, _, body = rest.partition(";")
        title = _alert_text(title, ALERT_TITLE_MAX)
        body = _alert_text(body, ALERT_BODY_MAX)
        return (title, body) if (title or body) else None
    return None


@lru_cache(maxsize=64)
def compile_search(query: str):
    """검색어 → `(컴파일된 정규식, 오류문구)`. 대소문자 무시.

    `re:` 접두는 정규식, 그 밖은 글자 그대로(`re.escape`)다. 잘못된 식은 예외 대신
    `(None, 사유)` 로 돌려준다(호출부가 알림으로 말한다)."""
    if query.startswith(SEARCH_REGEX_PREFIX):
        pat = query[len(SEARCH_REGEX_PREFIX):]
        if not pat:
            return None, "empty"
        if len(pat) > SEARCH_MAX_PATTERN:
            return None, "too long"
        try:
            return re.compile(pat, re.IGNORECASE), ""
        except re.error as e:
            return None, str(e)
        except RecursionError:
            return None, "too complex"
    return re.compile(re.escape(query), re.IGNORECASE), ""


def search_spans(rx, text: str):
    """text 안 맞은 곳 `(시작, 끝)` 목록. 빈 일치(`a*` 등)는 버린다."""
    return [(m.start(), m.end()) for m in rx.finditer(text) if m.end() > m.start()]


def highlight_segs(segs, rx):
    """직렬화된 행 런 `[[text, style], …]` 에서 rx 가 맞은 글자에 강조 스타일을 덧씌운다."""
    text = "".join(t for t, _ in segs)
    spans = search_spans(rx, text) if text else []
    if not spans:
        return segs
    out, pos, si = [], 0, 0
    for t, st in segs:
        a, b = pos, pos + len(t)
        pos = b
        cut = a
        while si < len(spans) and spans[si][1] <= a:
            si += 1
        j = si
        while j < len(spans) and spans[j][0] < b:
            s0, s1 = max(spans[j][0], a), min(spans[j][1], b)
            if s0 > cut:
                out.append([t[cut - a:s0 - a], st])
            out.append([t[s0 - a:s1 - a], {**st, **SEARCH_HL_STYLE}])
            cut = s1
            j += 1
        if cut < b:
            out.append([t[cut - a:], st])
    return out


def line_text(line, sx: int, ex: int) -> str:
    """화면 한 줄의 `[sx..ex]` 칸을 **표시되는 그대로** 문자열로 잇는다.

    핵심 규칙 = **와이드 문자(한글·CJK·이모지)의 두 번째 칸(stub)은 건너뛴다**. 폭 2
    글자는 첫 칸에 글자를, 다음 칸에 `data=""`(빈 문자열) stub 을 심는다(nativescreen
    `draw`). 종전 관용구 `line[x].data or " "` 는 그 빈 값을 **공백으로 접어** 글자마다
    공백을 하나씩 끼워 넣었다 — 제보 2026-07-29: 마우스로 긁어 복사하면
    `뜨면 알려` 가 `뜨 면  알 려` 로 붙여넣어졌고, 같은 이유로 한글 **검색어**도
    화면에 보이는데 안 잡혔다(검색 대상 문자열이 `뜨 면` 이었다).

    `None` 등 결측 data 만 공백으로 접는다(방어). 이 규칙은 나머지 세 추출 표면과
    같다 — 클라 화면-내 추출(`clientwidgets._extract_selection`: stub 은 `""` 라
    이어붙여도 무해)·`Screen.display`(stub skip)·`_serialize_row`(stub 미전송).
    """
    if type(line) is _PackedRow:
        return line.text_range(sx, ex)   # 스크롤백 행 — 글자열을 바로 자른다(같은 규칙)
    out = []
    for x in range(sx, ex + 1):
        d = line[x].data
        if d == "":
            continue                     # 와이드 글자의 stub — 글자는 앞 칸에 있다
        out.append(" " if d is None else d)
    return "".join(out)


# 배경 갭 메꿈(_fill_flanked_gaps) 대상 공백 런의 최대 길이. Claude Code 등이 탭
# 전개로 남기는 구멍은 탭스톱 간격(≤8)이라 넉넉하되, 패널 배치용 큰 기본-배경
# 여백(정당한 '빈 영역')까지 물들이지 않게 상한을 둔다.
_GAP_FILL_MAX = 16


def _fill_flanked_gaps(segs):
    """같은 **명시 배경**의 런 사이에 낀 짧은 기본-배경 공백 런을 그 배경으로 메꾼다.

    Claude Code 는 트랜스크립트 블록을 명시 배경(48;2;…)으로 칠하면서 **탭 전개
    공백만 기본 배경(SGR 49)** 으로 내보낸다(캡처 실측 2026-07-10:
    `…3.13)\\x1b[49m     \\x1b[48;2;70;70;70mHeadless…`). 기본-배경 셀은 클라이언트
    에서 터미널 기본색으로 패스스루되므로, 회색 블록 한가운데 검은(터미널 배경)
    직사각형 구멍들이 뚫려 보인다(실박스 스크린샷 보고). 실제 터미널에 native 로
    띄워도 같은 구멍이 생기는 앱 쪽 특성이지만, 표시 품질을 위해 양쪽이 **동일한**
    명시 배경으로 감싼 ≤ _GAP_FILL_MAX 칸의 순수 공백 런만 그 배경으로 채운다.

    보수 조건(오탐 시 native 와 달라지므로 좁게): ① 런 전체가 공백 ② 자체 배경·
    반전(rv) 없음(반전은 배경이 전경이 됨) ③ 좌우 이웃 런의 'b' 가 서로 같고 명시적.
    스타일 dict 는 _key_to_style 공유 객체라 복사해 덮는다."""
    for i in range(1, len(segs) - 1):
        text, st = segs[i]
        if len(text) > _GAP_FILL_MAX or "b" in st or "rv" in st:
            continue
        if text.strip(" "):
            continue                      # 순수 스페이스 런만 대상
        left_b = segs[i - 1][1].get("b")
        if left_b is None or segs[i + 1][1].get("b") != left_b:
            continue
        segs[i][1] = {**st, "b": left_b}
    return segs


# Claude Code 가 **자기 회색 배경 위에 자기 subtle 색**으로 그려 대비가 무너지는 표면 →
# 같은 테마의 본문색(`text`)으로 전경만 올린다. 키 = (전경, 배경) truecolor 쌍, 값 =
# 그 테마의 `text`. 값은 Claude Code 2.1.220 번들의 테마 토큰 실측:
#   dark  : subtle rgb(80,80,80)   / userMessageBackground rgb(55,55,55)
#                                    userMessageBackgroundHover rgb(70,70,70) → text 순백
#   light : subtle rgb(175,175,175)/ 220·232·240·252 계열 배경          → text 검정
# (ansi:* 로 정의된 저색상 테마 변형은 truecolor 가 아니라 여기 안 걸린다 — 그쪽은
#  팔레트 대비가 이미 확보돼 있어 손댈 이유도 없다.)
_CLAUDE_SUBTLE_ON_MSG_BG = {
    ("#505050", "#373737"): "#ffffff",
    ("#505050", "#464646"): "#ffffff",
    ("#afafaf", "#dcdcdc"): "#000000",
    ("#afafaf", "#e8e8e8"): "#000000",
    ("#afafaf", "#f0f0f0"): "#000000",
    ("#afafaf", "#fcfcfc"): "#000000",
}


def _boost_claude_prompt_bar(segs):
    """Claude Code 의 '지나간 프롬프트' 스티키 바를 읽히게 **전경만** 올린다.

    Claude Code 는 스크롤로 지나간 프롬프트를 창 맨 위에 `› <프롬프트>` 한 줄로 고정
    표시한다(클릭하면 그 프롬프트 위치로 점프). 이 바를 **subtle**(dark 테마 =
    rgb(80,80,80)) 전경 + **userMessageBackground**(rgb(55,55,55), 마우스가 올라가
    있으면 Hover rgb(70,70,70)) 배경으로 그리는데, 회색 위 회색이라 사실상 안 읽힌다
    (제보 + 실측: 이 두 색은 pytmux 가 손대지 않고 그대로 받은 앱 색이다). 같은
    프롬프트를 트랜스크립트 본문에서는 `text`(순백)로 그리므로, 이 바의 전경만 같은
    테마의 `text` 로 올려 본문과 같은 대비를 준다. 배경은 그대로 둬 '프롬프트 블록'
    이라는 정체성은 유지한다.

    보수 조건(오탐 시 native 와 달라지므로 좁게): ① (전경,배경)이 실측 테마 쌍과
    **정확히** 일치 ② 반전(rv) 없음(반전은 전경/배경이 뒤바뀐다) ③ 런에 보이는 글자가
    둘 이상 — 본문 user 메시지의 `›` 포인터도 subtle 이지만 그건 **혼자** 한 런이고
    (본문 글자는 별도 `text` 런) 이미 잘 읽히므로 여기서 걸러져 native 그대로 남는다.
    스타일 dict 는 _key_to_style 공유 객체라 복사해 덮는다."""
    for i in range(len(segs)):
        text, st = segs[i]
        if "rv" in st or len(text.strip()) < 2:
            continue
        boost = _CLAUDE_SUBTLE_ON_MSG_BG.get((st.get("f"), st.get("b")))
        if boost is None:
            continue
        segs[i][1] = {**st, "f": boost}
    return segs


# restart-all 스냅샷(_export_screen)이 색/속성을 보존하도록 pyte 셀 속성 → SGR
# 이스케이프로 환원한다. pyte fg/bg 는 "default"·기본색명·"bright<name>"·6자리 hex.
_SGR_BASE = {"black": 30, "red": 31, "green": 32, "brown": 33, "yellow": 33,
             "blue": 34, "magenta": 35, "cyan": 36, "white": 37}


def _sgr_color(c, is_bg: bool):
    """pyte 색값 → SGR 코드 리스트(기본색이면 []). is_bg 면 배경 오프셋(+10)."""
    if not c or c == "default":
        return []
    off = 10 if is_bg else 0
    if len(c) == 6 and all(ch in "0123456789abcdefABCDEF" for ch in c):
        return [48 if is_bg else 38, 2,
                int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)]
    # 보존된 원 pyte 오타(aixterm 105 'bfightmagenta')를 먼저 정규화한다 — 안 하면
    # 아래 'bright' 접두 규칙에 안 걸려 _SGR_BASE 조회가 실패하고 **그 색이 통째로
    # 사라진다**. 재시작 스냅샷은 조용해서(글자는 그대로) 안 드러난다.
    name, bright = vtconst.PYTE_COLOR_TYPOS.get(c, c), False
    if name.startswith("bright"):
        bright, name = True, name[6:]
    base = _SGR_BASE.get(name)
    if base is None:
        return []
    return [base + off + (60 if bright else 0)]


@lru_cache(maxsize=8192)
def _cell_sgr(fg, bg, bold, italics, underscore, reverse, strike,
              ul_kind=0, ul_color="default", dim=False) -> str:
    """셀 속성 → SGR 이스케이프 문자열(기본 속성이면 빈 문자열). _export_screen 이
    런 경계마다 끼워 색/굵기/밑줄 등을 복원 feed 에 실어 보낸다. 캐시 적중률 높음."""
    codes = []
    if bold:
        codes.append(1)
    if dim:
        codes.append(2)
    if italics:
        codes.append(3)
    if underscore:
        codes.append(f"4:{ul_kind or 1}")   # 콜론 밑줄 종류(파서가 읽는다)
    if reverse:
        codes.append(7)
    if strike:
        codes.append(9)
    uc = _sgr_color(ul_color, False)
    if uc:
        codes += [58] + uc[1:]
    codes += _sgr_color(fg, False)
    codes += _sgr_color(bg, True)
    if not codes:
        return ""
    # 런 시작마다 reset(0) 후 속성을 다시 깔아 직전 런 잔여 속성이 안 새게 한다.
    return "\x1b[0;" + ";".join(str(c) for c in codes) + "m"


def _serialize_packed_line(row, columns: int) -> str:
    """`Pane._serialize_line` 의 스크롤백 행(`PackedRow` · 군집 칸 없음) 판 — 칸마다 셀을 되살리지
    않고 **런 단위로** 같은 글을 낸다(pytmux-925 · 세션 유지 export 가 SGR 촘촘한 이력에서 셀
    디코드에 시간을 다 썼다).

    같은 이유로 같다: 끝은 «마지막 비공백·비뒤칸 칸» 이고(글자열에서 공백과 뒤칸 표지를 오른쪽에서
    걷은 길이), 뒤칸은 건너뛰며(표지를 지운다), SGR·링크 전이는 **글자가 나가는 런**에서만 센다
    (뒤칸만 남은 런은 셀 길에서도 아무것도 안 낸다). 펜은 셀에서 글자만 뺀 값이라 `_cell_sgr_for`
    가 같은 값을 낸다. 같음은 `tests/test_packed_scrollback.py` 가 셀 길과 견준다."""
    text = row.text[:columns]
    end = len(text.rstrip(" " + _PACKED_STUB))
    if not end:
        return ""
    pens = row.pens
    if row.runs is None:
        starts, pens = (0, len(text)), (pens,)
    else:
        starts = [*map(ord, row.runs), len(row.text)]
    parts, cur_sgr, cur_link = [], "", None
    for i, pen in enumerate(pens):
        s = starts[i]
        if s >= end:
            break
        seg = text[s:min(starts[i + 1], end)]
        if _PACKED_STUB in seg:
            seg = seg.replace(_PACKED_STUB, "")
            if not seg:
                continue
        link = pen.link
        if link != cur_link:
            parts.append("\x1b]8;;%s\x1b\\" % (link or ""))
            cur_link = link
        sgr = _cell_sgr_for(pen)
        if sgr != cur_sgr:
            parts.append(sgr if sgr else "\x1b[0m")
            cur_sgr = sgr
        parts.append(seg)
    if cur_sgr:
        parts.append("\x1b[0m")
    if cur_link:
        parts.append("\x1b]8;;\x1b\\")
    return "".join(parts)


def _cell_sgr_for(ch) -> str:
    """pyte Char 셀에서 _cell_sgr 캐시 키를 뽑아 SGR 문자열을 얻는다."""
    return _cell_sgr(ch.fg, ch.bg, ch.bold, ch.italics, ch.underscore,
                     ch.reverse, ch.strikethrough,
                     getattr(ch, "ul_kind", 0), getattr(ch, "ul_color", "default"),
                     getattr(ch, "dim", False))


# 대체 화면 버퍼(alternate screen) 전환 시퀀스. pyte 가 직접 지원하지 않아
# pytmux 가 직접 처리한다(vim/less/htop/Claude Code 등 풀스크린 TUI 용).
_ALT_RE = re.compile(rb"\x1b\[\?(1049|1047|47)(h|l)")

# 내부 앱의 마우스 트래킹 DECSET. 1000=press/release, 1002=+drag, 1003=any-motion,
# 1006=SGR 확장 좌표 인코딩. 클라이언트의 마우스 패스스루 판단에 쓰인다.
# DECSET private 모드는 파라미터를 ';' 로 묶어 한 시퀀스로 보낼 수 있다(예: 결합형
# 해제 `\x1b[?1000;1002;1003;1006l` — tcell/tview 등이 teardown 에 쓴다). 파라미터
# 하나만 매칭하던 옛 정규식은 이런 결합 해제를 놓쳐 마우스 트래킹이 켜진 채로 남았고,
# 앱 종료 후에도 클라가 any-motion 리포트를 셸로 흘려 프롬프트에 텍스트로 박혔다.
# → 전체 파라미터 목록을 잡은 뒤 관심 모드만 추린다.
_MOUSE_DECSET_RE = re.compile(rb"\x1b\[\?([0-9;]+)(h|l)")
_MOUSE_TRACK_MODES = frozenset((1000, 1002, 1003))
# 포커스 이벤트 리포트(DECSET 1004 · pytmux-421). 켜 둔 앱은 단말이 포커스를 얻고 잃을
# 때 `ESC[I`·`ESC[O` 를 받길 기대하고, 그것으로 깜빡임·폴링·자동 새로고침을 멈춘다.
# ★ **마우스와 같은 스캔에 얹는다.** 두 번 훑으면 뜨거운 경로 비용이 두 배이고, 무엇보다
#   carry(경계 이월)를 각자 들면 조각 경계에서 두 스캔의 판정이 **갈릴 수 있다** —
#   같은 바이트를 보고 한쪽만 해제를 놓치는 부류의 결함이 실제로 있었다(위 결합 DECSET).
_FOCUS_MODE = 1004
# DECSET 이 PTY read/FEED_SLICE(8KiB) 경계에 걸쳐 쪼개져도 놓치지 않게 보관하는 직전
# 데이터 꼬리 길이. 스캔이 stateless 라 `\x1b[?1000;1002;1003;1006l` 한 개가 두 조각으로
# 갈리면 **해제를 통째로 놓쳐** 트래킹이 켜진 채 남는다(= 앱 종료 후 셸 프롬프트에 SGR
# 리포트가 텍스트로 박히는 증상). 관심 시퀀스 최장(결합형 8모드 해제)보다 넉넉히 잡는다.
# carry 를 앞에 붙여 다시 스캔하므로 같은 시퀀스가 두 번 적용될 수 있으나, 모드 집합
# add/discard 는 멱등이고 순서도 그대로라 결과는 같다.
_MOUSE_CARRY = 64

# 풀스크린 클리어(erase-in-display all): CSI 2J / CSI 3J. alt-screen 에서 이 시퀀스
# 이전에 그려진 내용은 전부 지워지므로(스크롤백 없음) 그 앞 바이트는 화면에 안 보인다.
_FULL_CLEAR_RE = re.compile(rb"\x1b\[[23]J")


def coalesce_alt_repaints(buf: bytes, alt_active: bool) -> bytes:
    """alt-screen 풀스크린 리페인트 버스트에서 무효화된 중간 프레임 바이트를 버려
    pyte feed 부하를 줄인다(docs/internal/HANDOFF.md §10 대응 ②, "같은 프레임 다중 리페인트
    합치기"). Claude busy 스피너처럼 매 프레임 화면을 통째로 다시 그리는 출력이
    feed 속도보다 빠르게 쌓일 때, 마지막 한 프레임만 보이므로 그 앞을 드롭한다.

    안전 조건(하나라도 어긋나면 buf 를 **그대로 반환** — 손실 없음):
      - ``alt_active`` 여야 한다. main-screen 은 위로 밀린 줄이 스크롤백에 쌓이므로
        바이트를 버리면 스크롤백을 잃는다(절대 드롭 금지).
      - buf 안에 alt-screen 전환(``_ALT_RE``: ?1049/?1047/?47 h|l)이 없어야 한다.
        있으면 버퍼가 화면 경계를 가로질러 단순 드롭이 안전하지 않다.
      - 풀클리어(CSI 2J/3J)가 **2개 이상**이어야 한다 — 즉 이미 여러 프레임이 밀려
        '뒤처진' 상태일 때만 합친다(중간 프레임들은 각자 상태를 세팅·리셋하는 완결된
        리페인트라, 마지막 클리어 이후 프레임이 자기 상태를 다시 세운다).

    드롭 지점은 **마지막 풀클리어의 시작 위치 이전 전부**다. 클리어 자체와 그 뒤
    리페인트는 온전히 남으므로 "화면을 비우고 새 프레임을 그린다"는 결과가 보존된다.
    """
    if not alt_active:
        return buf
    if _ALT_RE.search(buf):
        return buf
    last = -1
    count = 0
    for m in _FULL_CLEAR_RE.finditer(buf):
        last = m.start()
        count += 1
    if count < 2 or last <= 0:
        return buf
    return buf[last:]


class Pane:
    """잎 노드. 셸 PTY + pyte 화면 버퍼 + 스크롤백 뷰포트."""

    #: 타이틀 밖의 OSC 관찰자 ``fn(pane, code, param)``. 서버가 패널 생성 시 꽂는다.
    #: 안 꽂히면(테스트·클라·플러그인 부재) OSC 훅이 아무 일도 하지 않는다.
    osc_handler = None

    #: 스크롤백 한도 기본(`__init__` 이 만든 시점 값으로 덮는다 — `__new__` 복원 경로 대비).
    history_limit = HISTORY

    #: OSC 52 로 앱이 «클립보드에 이것을 넣어라» 한 base64 본문. 서버가 다음 flush 에
    #: 걷어(`take_clipboard`) 광고한 클라에게 넘기고 None 으로 돌린다. 여러 번 와도
    #: **마지막 것만** 남긴다 — 클립보드는 하나뿐이라 중간 값은 어차피 덮인다.
    #: ⛔ 코어가 base64 를 풀지 않는다. 푸는 자리는 OS 클립보드를 가진 **클라**다.
    _clipboard_pending = None

    #: OS 알림 재료(pytmux-788) — ``[(kind, title, body)]``. ``kind`` 는 ``"bell"``(실제로
    #: **실행된** BEL — OSC 종결자 BEL 은 아니다) 또는 ``"osc"``(OSC 9 / OSC 777 notify).
    #: 서버가 다음 flush 에 걷어(`take_alerts`) cap ``alert`` 를 광고한 클라에게 넘긴다.
    #: 클래스 기본값이 None 이라 옛 직렬화·`__new__` 복원 경로도 빈 목록으로 읽힌다.
    _alerts = None

    #: 콘텐츠 패널 표식(pytmux-742 · 콘텐츠 탭). ``{"kind": str, "args": dict}`` 이면
    #: 셸이 아니라 pytmux 가 스스로 내용을 그리는 패널이다 — ``pty=None``·``child_pid=-1``·
    #: ``master_fd=-1``. None 이면 셸 패널(종전과 같다). 클래스 속성 기본값이라 옛
    #: 직렬화·`__new__` 복원 경로가 이 칸을 몰라도 셸 패널로 읽힌다.
    content = None

    @classmethod
    def content_pane(cls, cols: int, rows: int, kind: str, args=None,
                     vt_parser: str = "native") -> "Pane":
        """PTY 없는 콘텐츠 패널을 만드는 **한 자리**. 패널을 없애지 않고 PTY 만 없앤다 —
        `win.active_pane` 은 늘 있다는 서버 불변식이 그대로 선다."""
        pane = cls(-1, -1, cols, rows, vt_parser=vt_parser)
        pane.content = {"kind": str(kind),
                        "args": dict(args) if isinstance(args, dict) else {}}
        return pane

    def __init__(self, pid: int, fd: int, cols: int, rows: int,
                 vt_parser: str = "native", screen_impl: str | None = None,
                 history_limit: int | None = None):
        self.id = pid_counter()
        # 이 패널의 스크롤백 한도(tmux history-limit — **만든 시점에** 고정, pytmux-789).
        # 옵션을 바꿔도 이미 있는 패널은 제 값을 지킨다(tmux 동형). None=기본 HISTORY.
        self.history_limit = clamp_history_limit(history_limit)
        self.master_fd = fd
        self.child_pid = pid
        self.cols = cols
        self.rows = rows
        # 화면 백엔드는 자작 nativescreen 단일(M4b, 2026-07-18: pyte 완전 은퇴). vt_parser·
        # screen_impl 파라미터는 상위 opts 배선 호환을 위해 받되, 값과 무관하게 native
        # 파서(vtparse.VTTokenizer)+native 화면만 쓴다("pyte" 선택은 native 로 수렴).
        # 메인 화면(스크롤백 보관) + 대체 화면(풀스크린 TUI 용, 스크롤백 없음)
        self._main = self._make_main_screen(cols, rows)
        # ⛔ LNM(DEC 모드 20 · LF→CR+LF)을 **미리 켜 두지 않는다**(pytmux-511). 맨
        # `\n` 의 뜻은 IND(한 줄 아래 · 열은 그대로)다. Unix 는 pty 회선규율의 ONLCR
        # 이 커널에서 `\r\n` 으로 바꿔 줘서 맨 `\n` 이 애초에 안 오지만, ConPTY 는
        # 회선규율이 없고 그 델타 렌더러가 「한 줄 아래 같은 열」을 맨 `\n` 한
        # 바이트로 쓴다 — LNM 이 켜져 있으면 그 줄이 통째로 두 칸 왼쪽에 그려지고,
        # ConPTY 의 CUF 건너뛰기가 그것을 영구화한다(pytmux-483·pytmux-510 의
        # Windows 전용 화면 깨짐). 실기 단말의 기본값은 **reset** 이고, 앱이
        # `CSI 20 h` 로 직접 청하면 set_mode 일반 경로가 그대로 따른다.
        self._alt = None
        self.alt_active = False
        self.screen = self._main      # 현재 활성 화면(렌더 대상)
        # 이 패널의 **자식이 한 바이트라도 보냈나**(pytmux-418). 폭 축소 autowrap
        # 가드(§resize)를 걸지 말지를 가르는 값이다 — 아직 아무것도 안 보낸 화면에는
        # 「옛 폭으로 그려진 것」이 없으므로 가드가 지킬 것도 없고, 그 자리에서 버린
        # 오버플로는 다시 그려 줄 앱이 없어 **영구 손실**이 된다.
        self._child_wrote = False
        # 자작 증분 토크나이저(vtparse.VTTokenizer)를 패널에 상주시켜 native 화면에 직접
        # 디스패치한다(콜론SGR·XTMODKEYS·kitty·alt·partial-CSI 를 1급 처리 — feed 전
        # 정규식 우회 불필요). alt 전환은 _on_alt_transition 콜백으로 라우팅한다.
        self.kbd_main = []   # kitty 키보드 프로토콜 플래그 스택(메인 화면) — pytmux-785
        self.kbd_alt = []    # 대체 화면 스택(스펙: 두 화면은 각자 독립 스택)
        self.mok = 0         # xterm modifyOtherKeys 유효 레벨(0|1|2) — pytmux-893 · `_on_kbd`
        self._tok = self._make_tokenizer()
        # §1.7 중첩 능동 감지: XTVERSION 질의(ESC[>0q)가 read 경계에 걸쳐 쪼개져도
        # 놓치지 않게 직전 청크 꼬리(질의 길이-1 바이트)를 보관(serverpty 스캔용).
        self._nestq_carry = b""
        # 동기화 출력(DEC 2026) 지원 질의(ESC[?2026$p)가 read 경계에 걸쳐 쪼개져도
        # 놓치지 않게 직전 청크 꼬리를 보관(serverpty 광고 스캔용). 배칭 자체는
        # sync_output/_flush_loop 가 이미 담당한다(여긴 광고 질의용 carry 뿐).
        self._syncq_carry = b""
        # 원격 중첩 자동 승격(NESTED_ATTACH_SCENARIO): 가변 길이 NEST DCS(목적지
        # 기록/승격 요청)의 read 경계 보전 carry + ssh 래퍼가 기록한 이 패널의
        # 마지막 ssh 목적지(사용자가 친 문자열 그대로 — 자동 remote-attach 인자의
        # 유일한 출처, 패널 출력 self-report 는 쓰지 않는다) + 승격 요청 디바운스.
        # 전부 휘발성(재시작 비영속 — dest 는 다음 ssh 때 다시 기록된다).
        self._nestd_carry = b""
        self._ssh_dest = ""
        self._ssh_dest_ts = 0.0
        self._nest_req_ts = 0.0
        # 대량 출력 청크 드레인(server._feed_drain): PTY 에서 읽었으나 아직 pyte 에
        # 안 먹인 바이트와, 진행 중인 비동기 드레인 태스크(서버가 생성/취소 관리).
        self._feedbuf = b""
        self._feed_task = None
        self._rx_bytes = self._fed_bytes = self._coalesced_bytes = 0
        self._switch_wait = self._switch_arm = None
        # 버스트 감지(server._on_pane_data): 짧은 간격으로 연달아 도착하는 소형 청크의
        # 연속 횟수와 마지막 도착 시각(monotonic). Windows owned-ConPTY 처럼 read 가
        # FEED_SLICE 로 캡돼 모든 청크가 인라인 한계 이하여도, 고빈도 버스트를 감지해
        # 드레인 경로(pause 백프레셔·repaint coalesce·슬라이스 양보)로 돌리는 데 쓴다.
        self._burst_run = 0
        self._burst_ts = 0.0
        # 입력 빠른 길(pytmux-782 S2): 마지막으로 키(마우스 아님)를 이 패널 PTY 에 쓴
        # 시각(monotonic). ECHO_WINDOW 안의 출력이면 서버가 flush 를 당긴다.
        self._input_at = -1.0
        # 그 키를 쓴 클라(`id(ClientConn)` · None = 아직 없음). 한/영 교정 `ime-fix` 가 「다른 클라가
        # 방금 이 패널에 쳤나」(G9)를 본다(pytmux-867 · `pytmuxlib/ime/fix.py`).
        self._input_by = None
        self.scroll = 0          # 0 = live(맨 아래), 양수 = 위로 N 행
        self.dirty = True
        # 행 단위 재직렬화 캐시(#8): 직전 render 의 행 직렬화 결과(라이브 뷰 한정).
        # 다음 render 는 pyte screen.dirty 가 표시한 행만 다시 만들고 나머지는 이
        # 캐시를 재사용한다. _row_cache_key=(cols,lines,id(screen))로 크기·alt 전환을
        # 감지해 무효화한다. render 가 패널당 flush당 1회라 클라 델타와 충돌 없음.
        self._row_cache = None
        self._row_cache_key = None
        self._row_cache_shift = 0    # 캐시를 만들 때의 `screen.dirty_shift`(pytmux-899)
        self._last_wrap = []     # 직전 render 의 soft-wrap 연속원 행(프레임 상대 인덱스)
        # 직전 render 뷰포트의 **첫 행 절대 인덱스**(스크롤백 top 기준 — `_match_abs` 와
        # 같은 좌표계). 서버가 screen 메시지에 실어 보내면 클라가 화면 행 ↔ 절대 행을
        # 환산할 수 있고, 그래서 마우스 선택이 **스크롤을 넘어** 유지된다(선택을 화면
        # 좌표로 들고 있으면 스크롤 순간 다른 텍스트를 가리킨다).
        self._last_top = 0
        # ConPTY(Windows)는 conhost 가 자기 버퍼에서 줄을 미리 접어 하드 개행으로
        # 재방출하므로 DECAWM 오토랩이 발생하지 않아 wrapped 태그가 영원히 비었다
        # (실캡처 검증: 꽉 찬 줄 36개, 태그 0 — 멀티라인 명령 복사가 줄마다 개행,
        # 사용자 07-15). 이 플래그가 켜진 패널은 render 가 보수적 휴리스틱으로
        # wrap 을 보강한다(꽉 찬 줄 + 경계 양쪽이 박스문자 아님 → 연속원).
        self._prewrap_heuristic = os.name == "nt"
        # 진짜 접힘 표식(`wrapped`)을 한 번이라도 본 패널 — 그 호스트는 표식을 주므로 위 어림을 끈다
        # (pytmux-1073 · 2026-12-25 alienware 실측: 번들 OpenConsole·시스템 conhost 둘 다 표식을 주고,
        # 그때 어림이 더하는 것은 «폭을 꽉 채운 하드 줄 + 다음 줄» 의 틀린 잇기뿐이었다). 표식을 안 주는
        # 옛 conhost 는 이 걸쇠가 안 걸려 어림이 그대로 남는다. `_prewrap_heuristic` 자체는 안 바꾼다 —
        # IME 고침(`ime/fix.py`)이 그 값을 따로 읽는다. 짝 = Rust `PaneCore.real_wrap_seen`.
        self._real_wrap_seen = False
        self.rect = (0, 0, cols, rows)
        self.parent: Split | None = None
        self.title = "shell"
        # Claude 거동 필드 전반은 claude-code 플러그인이 pane_init 으로 설치한다(S4).
        # (토큰 리밋 자동재개 토글 `autoresume` 은 pytmux-526 에서 걷었다 — CLI 가 한도
        #  리셋 뒤 스스로 이어 간다. 옛 재시작 스냅샷의 그 칸은 읽고 버린다.)
        self._activity = False   # 마지막 검사 이후 출력 있었음
        self._bell = False       # 마지막 검사 이후 BEL 수신
        # Claude 스캔 dirty 게이팅(B1): feed 마다 _feed_seq 증가(코어). _scan_claude
        # (플러그인)가 마지막 스캔 때 본 seq(_scan_seq, 플러그인 소유)와 같으면 화면
        # 텍스트가 그대로 → 스캔 생략. 비교 대상 _feed_seq 만 코어가 증가시킨다.
        self._feed_seq = 0
        # 탭 리네임을 Claude 세션에 `/rename` 으로 반영(servertree.rename_window) 시
        # busy 면 보류했다가 다음 busy→idle 경계에서 발동한다. 코어 servertree 가 직접
        # 쓰므로(플러그인은 발동만) 코어 Pane 에 남긴다.
        self._pending_rename = None
        # 마지막으로 감지한 Claude 계정(별칭) — 훅 `claude-limit` 의 `PYTMUX_ACCOUNT` 가 status
        # `claude_account` 로 읽는다. (수동 지정 `_claude_account_manual` 과 토큰 회계는
        # pytmux-885 에서 걷었다. 세션 id 는 claude-code 플러그인 pane_init 소유.)
        self._claude_account = None
        # footer 표시용 비별칭(전체) 계정 — 폭이 충분하면 전체 이메일을 보인다(요청
        # 2026-06-12). 로그·이벤트는 별칭(_claude_account)을 그대로 쓰고, 이 값은 상태
        # 메시지로만 클라에 전달된다. 별칭과 같은 스크랩 판정으로 함께 갱신된다.
        self._claude_account_full = None
        # 프롬프트 단위 클리어 큐(#4): 사용자가 미리 쌓아 둔 명령들. respawn 시 코어가
        # 직접 비우므로(reinit) 코어 Pane 에 남긴다(모드/상태기계는 플러그인 소유).
        self.prompt_clear_queue = []
        self.search_query = ""   # 스크롤백 검색어
        self._search_rows = None # 그 검색의 절대 행 범위(양끝 포함 · None=전체)
        self._match_abs = None   # 현재 매치된 절대 라인 인덱스
        self.bracketed = False   # 내부 앱이 bracketed paste 모드를 켰는지
        # 동기화 출력(DEC private 2026, BSU/ESU): 내부 앱이 한 프레임을 ?2026h…?2026l
        # 로 감싸 '원자적으로' 그려지길 기대하는 동안 True. 서버 flush 가 그 중간을
        # 보내지 않게 하는 게이트(update_sync_output 참조).
        self.sync_output = False
        self._sync_since = 0.0   # sync_output 가 켜진 시각(time.monotonic) — 타임아웃용
        self._sync_begin = 0.0   # 이 프레임의 BSU(꺼짐→켜짐) 시각 — 총 보류 상한용
        self._sync_tail = b""    # 슬라이스 경계에 걸친 ?2026 마커를 잇는 꼬리(≤7B)
        # 내부 앱의 마우스 트래킹 모드(DECSET). 클라이언트가 이 패널로 마우스를
        # 패스스루할지/어떻게 인코딩할지 판단하는 데 쓴다(서버가 추적해 전달).
        self._mouse_modes = set()   # 켜진 {1000,1002,1003}
        self.mouse_track = 0        # 0=off 1=press/release 2=+drag 3=any-motion
        self.mouse_sgr = False      # 1006 SGR 확장 좌표 인코딩 사용 여부
        self._mouse_sent = (0, False)  # 클라이언트로 마지막 전달한 (track, sgr)
        self._mouse_carry = b""     # DECSET 이 read 경계에 걸릴 때의 직전 꼬리
        self._mouse_on_seen = False  # 직전 슬라이스에 트래킹 **켜기**가 있었는지
        # 트래킹을 켠 앱의 포그라운드 프로세스 그룹(서버가 tcgetpgrp 로 기록, 0=모름).
        # 그 그룹이 사라졌는데 트래킹이 남아 있으면 = 앱이 teardown 없이 죽은 stale
        # 상태다(serverio._mouse_tracking_stale).
        self._mouse_owner_pgid = 0
        # 앱이 포커스 리포트(1004)를 켰는가. 켜 둔 패널에만 `ESC[I`/`ESC[O` 를 쓴다 —
        # 안 켠 앱에 쓰면 그 두 바이트가 **글자로** 화면에 박힌다.
        self.focus_track = False
        # 이번 슬라이스에서 **켜졌다**. 서버가 그때 지금 상태를 한 번 알려 준다 —
        # 안 알리면 앱은 켠 직후부터 다음 전이까지 「모르는 채」이고 그 사이 그림이 틀린다.
        self._focus_armed = False
        # 서버가 이 패널에 마지막으로 알려 준 포커스(None=아직 안 알렸다).
        self._focus_sent = None
        self.pipe_proc = None    # pipe-pane 대상 프로세스
        # PTY 백엔드 핸들(pty_backend.PtyProcess). 서버가 spawn 직후 주입한다.
        # 렌더 전용(`panetext.render_bytes`/진단) 패널은 None — master_fd/child_pid 만 -1 로 둔다.
        self.pty = None
        # Windows 세션유지 재시작 host 모드(옵션 C): host 프로세스가 소유한 원격 PTY 의
        # 식별자(서버 할당). None 이면 인프로세스 PTY(POSIX/비host). child_pid/master_fd 가
        # -1 이어도 이 id 로 재시작을 가로질러 패널을 재바인딩한다.
        self.host_pane_id = None
        # 패널 키(pytmux-527 §D2 — tmux 의 TMUX_PANE 자리): 서버가 spawn 마다 짓는
        # 무작위 16hex(serverpty._new_pane_key). 플러그인이 패널 셸 env 에 실어 그 셸에서
        # 뜬 프로그램(claude statusline 래퍼 등)이 자기 패널을 밝히게 한다. 렌더 전용
        # 패널은 None. 재시작 직렬화로 넘긴다 — 살아남은 셸의 env 와 계속 맞아야 한다.
        self.pane_key = None
        # 플러그인 공용 패널 네임스페이스(S4). claude-code 가 pane_init 훅으로 Claude
        # 거동 필드(~40개: 상태/사용량/자동개입 타이머/권한모드/프롬프트 추적 등)를
        # 패널에 설치한다. 디렉토리 삭제 시 훅이 없어 그 필드가 안 생기고, 코어의 소수
        # 읽기 지점(serverpty 자동재개·servertree 리네임·
        # _log_tokens)은 getattr(…, 기본값)으로 안전하게 동작한다(delete-to-disable).
        self.plugin_state = {}
        _featurecalls().pane_init(self)

    def reinit(self, pid: int, fd: int, cols: int, rows: int) -> None:
        """respawn: 새 PTY/셸로 화면 버퍼를 초기화한다."""
        self.master_fd = fd
        self.child_pid = pid
        self._fg_generation = getattr(self, "_fg_generation", 0) + 1
        self.pty = None          # 서버가 reinit 직후 새 PtyProcess 를 주입
        self.host_pane_id = None  # respawn: host 모드면 서버가 새 id 를 다시 설정
        self.cols, self.rows = cols, rows
        self._main = self._make_main_screen(cols, rows)   # LNM 은 안 켠다(§__init__)
        self._alt = None
        self.alt_active = False
        self.screen = self._main
        self._child_wrote = False     # 새 셸 = 새로 빈 화면(pytmux-418)
        # 새 셸용으로 토크나이저 재생성(증분 상태/디코더 초기화).
        self.kbd_main, self.kbd_alt = [], []   # 새 셸 = 키보드 모드 없음(pytmux-785)
        self.mok = 0                            # modifyOtherKeys 도(pytmux-893)
        if self.gfx is not None:
            self.gfx.close()      # 새 셸 = 그림 없음(pytmux-793)
            self.gfx = None
        self._tok = self._make_tokenizer()
        # NESTED_ATTACH: 새 셸이므로 NEST carry/ssh 목적지 기록도 무효(이전 셸의
        # 목적지로 자동 승격하지 않게 — 다음 ssh 가 다시 기록한다).
        self._nestd_carry = b""
        self._ssh_dest = ""
        self._ssh_dest_ts = 0.0
        self._feedbuf = b""
        self._feed_task = None
        self._rx_bytes = self._fed_bytes = self._coalesced_bytes = 0
        self._switch_wait = self._switch_arm = None
        self.scroll = 0
        self.dirty = True
        self._row_cache = None       # 행 재직렬화 캐시 리셋(#8; 새 화면 객체)
        self._row_cache_key = None
        # 계정 리셋 — 새 셸이므로 미감지에서 시작.
        self._claude_account = None
        self._claude_account_full = None
        self.prompt_clear_queue = []  # 새 셸이므로 쌓인 명령 큐도 버린다(#4)
        # Claude 거동 필드(스캔버퍼·자동재개·자동정리·세션id·권한모드·done 디바운스·
        # 헤더 디바운스 등)의 새 셸 리셋은 claude-code 플러그인이 pane_reset 으로 한다(S4).
        _featurecalls().pane_reset(self)
        self.search_query = ""
        self._search_rows = None
        self._match_abs = None
        self.bracketed = False
        self.sync_output = False
        self._sync_since = 0.0
        self._sync_begin = 0.0
        self._sync_tail = b""
        self.reset_mouse_modes()
        self._mouse_sent = (0, False)

    # 작업 보존 재시작(re-exec)용 직렬화 — docs/internal/RESTART_SCENARIO.md ⓑ/ⓓ.
    # setattr 로 그대로 복원 가능한 JSON 가능 스칼라/딕트 필드 목록. PTY 식별자
    # (child_pid·master_fd)와 크기·화면 스냅샷은 export_state 가 별도로 다룬다.
    # Claude 거동 필드(_claude·_claude_usage·
    # last_prompt·_claude_session_id·prompt_clear_mode·
    # pending_prompts)의 직렬화는 claude-code
    # 플러그인이 pane_serialize/pane_restore 훅으로 담당한다(S4/S5 — export_state 가
    # 'plugin_state' 키로 불투명하게 담는다). 여기 남는 건 코어가 직접 쓰는 계정/리네임/
    # 토글 필드뿐이다.
    _RESUME_FIELDS = (
        "title", "_claude_account", "_claude_account_full",
        # (`_claude_account_manual` 은 pytmux-885 에서 수동 계정 지정과 함께 걷었다 — 옛 판이 남긴
        #  재시작 상태의 그 칸은 이 목록에 없으니 `import_state` 가 안 읽는다.)
        "_pending_rename",   # 재시작 중 보류된 탭→세션 리네임도 idle 경계에서 발동
        "bracketed",
        "pane_key",          # pytmux-527 §D2 — 살아남은 셸 env 의 PYTMUX_PANE_KEY 와 맞춘다
    )

    def _serialize_line(self, line, columns: int) -> str:
        """한 줄(pyte 버퍼 행)을 SGR(색/속성) 포함 문자열로. 마지막 비공백 셀까지만
        내보내고(뒤 공백 절약), 속성 없는 줄은 이스케이프 0(평문 그대로 — 회귀 없음).
        와이드 문자 연속 셀(data=="")은 건너뛴다(import feed 가 다시 만든다)."""
        if type(line) is _PackedRow:
            if line.ext is None:
                return _serialize_packed_line(line, columns)
            line = line.cells(columns)   # 군집 칸이 든 스크롤백 행 — 한 번에 펴서 아래 길로
        last = -1
        for x in range(columns):
            d = line[x].data
            if d != "" and d != " ":
                last = x
        if last < 0:
            return ""
        # cur_sgr="" = 기본(reset) 상태 기준. 색→기본 전이는 명시적 reset 으로 닫는다.
        # pytmux-783: OSC 8 링크도 같은 식으로 전이마다 열고 닫는다(SGR 0 은 링크를 안 끊으므로
        # 둘은 따로 센다). 줄 끝에서 닫아 다음 줄로 번지지 않게 한다.
        parts, cur_sgr, cur_link = [], "", None
        for x in range(last + 1):
            ch = line[x]
            if ch.data == "":
                continue
            link = getattr(ch, "link", None)
            if link != cur_link:
                parts.append("\x1b]8;;%s\x1b\\" % (link or ""))
                cur_link = link
            sgr = _cell_sgr_for(ch)
            if sgr != cur_sgr:
                parts.append(sgr if sgr else "\x1b[0m")
                cur_sgr = sgr
            parts.append(ch.data)
        if cur_sgr:
            parts.append("\x1b[0m")
        if cur_link:
            parts.append("\x1b]8;;\x1b\\")
        return "".join(parts)

    def _export_screen(self) -> list[str]:
        """메인 화면(스크롤백+현재 버퍼) 전체를 SGR 포함 줄 목록으로(뒤 빈 줄 제거).
        내용 비교(시험 오라클)용. 상태 파일에는 더 싣지 않는다(pytmux-922 — 스크롤백 이중
        기록). 정확 복원은 _export_history/_export_viewport 사용."""
        scr = self._main
        h = getattr(scr, "history", None)
        hist = list(h.top) if h is not None else []
        lines = hist + [scr.buffer[y] for y in range(scr.lines)]
        out = [self._serialize_line(line, scr.columns) for line in lines]
        while out and not out[-1]:
            out.pop()
        return out[-self.history_limit:]

    def _export_history(self) -> list[str]:
        """스크롤백(화면 밖으로 밀린 줄)만 SGR 포함으로. 뒤 빈 줄 제거·HISTORY 캡."""
        scr = self._main
        h = getattr(scr, "history", None)
        hist = list(h.top) if h is not None else []
        out = [self._serialize_line(line, scr.columns) for line in hist]
        while out and not out[-1]:
            out.pop()
        return out[-self.history_limit:]

    def _export_viewport(self) -> list[str]:
        """현재 화면(보이는 scr.lines 행)을 **빈 줄 트림 없이 그대로** SGR 포함으로.
        행 수·위치가 앱의 화면 모델과 정확히 일치해야 execv 후 부분 repaint(메인 화면
        TUI 의 SIGWINCH 갱신)가 어긋나지 않는다(restart-all 커서·줄 정합, B/D)."""
        scr = self._main
        return [self._serialize_line(scr.buffer[y], scr.columns)
                for y in range(scr.lines)]

    def export_state(self, gfx_budget: list | None = None) -> dict:
        """재시작 시 보존할 패널 상태를 JSON 가능 dict 로 직렬화한다.

        PTY 식별자(child_pid·master_fd 번호)·크기·마우스 모드·프롬프트 큐·화면
        스냅샷을 포함한다. 새 서버 이미지가 import_state 로 같은 Pane 상태를 복원하고,
        master_fd 번호로 상속된 PTY 를 다시 채택한다. docs/internal/RESTART_SCENARIO.md ⓑ."""
        d = {
            "child_pid": self.child_pid,
            "master_fd": self.master_fd,
            # host 모드(옵션 C): 새 서버가 재시작 후 host 에 이 id 로 재바인딩한다.
            "host_pane_id": self.host_pane_id,
            "cols": self.cols,
            "rows": self.rows,
            "mouse_modes": sorted(self._mouse_modes),
            "mouse_sgr": self.mouse_sgr,
            # kitty 키보드 프로토콜 스택(pytmux-785) — 안 넘기면 재시작 뒤 앱은 켠 줄
            # 아는데 서버는 0 이라 키가 레거시로 간다(마우스 모드를 넘기는 것과 같은 이유).
            "kbd_main": list(self.kbd_main),
            "kbd_alt": list(self.kbd_alt),
            "mok": self.mok,                    # modifyOtherKeys(pytmux-893) — 같은 이유
            # 트래킹 소유 프로세스 그룹도 넘긴다 — PTY/셸은 재시작을 가로질러 살아
            # 있으므로 pgid 도 그대로 유효하고, 안 넘기면 복원된 플래그의 stale 여부를
            # 새 이미지가 영영 판정 못 한다(앱이 다음 켜기를 낼 때까지).
            "mouse_owner_pgid": self._mouse_owner_pgid,
            "prompt_clear_queue": list(self.prompt_clear_queue),
            # Claude 보존 필드(프롬프트 대기큐·상태/세션 등)는 플러그인이
            # 직렬화한다(S4). 코어는 내용을 해석하지 않고 불투명 dict 로 담는다 —
            # 플러그인 부재 시 {} 라 복원도 no-op(delete-to-disable).
            "plugin_state": _featurecalls().pane_serialize(self),
            # 스크롤백 + 정확 뷰포트/커서(메인 화면 TUI 정합, B/C/D).
            # ⛔ 스크롤백은 **한 번만** 싣는다(pytmux-922): 종전에는 `"screen"`(이력+화면 ·
            # viewport 이전 이미지용 하위호환 키)에도 같은 이력을 실어 JSON 이 정확히 2배였고
            # export 시간(10만 행 4~7 s · 단일 스레드 루프가 멈춘다)의 절반이 그 덤이었다.
            # import_state 는 viewport 가 있으면 그 키를 읽지도 않았다. 옛 판이 쓴 파일
            # (`screen` 이 함께 있거나 `screen` 만 있는 것)은 import_state 가 그대로 읽는다.
            "history": self._export_history(),         # 스크롤백만
            "viewport": self._export_viewport(),       # 현재 화면(트림 없음)
            "cursor": {"x": self._main.cursor.x, "y": self._main.cursor.y,
                       "hidden": bool(self._main.cursor.hidden)},
        }
        # 대체 화면(alt-screen) 보존(2026-06-19): export 가 _main 만 담으면, **alt 에
        # 그리는 풀스크린 TUI**(갓 띄운/idle Claude·vim·htop)는 재시작 후 _main(셸
        # `% claude`)만 복원돼 **빈 패널**이 된다(restart-all idle Claude 탭 빔 = 시나리오
        # B, RESTART_SCENARIO.md §주의①). 사용자가 실제로 보는 화면이 _alt 이므로 alt
        # 활성 패널은 _alt 의 뷰포트·커서도 담아 import 가 alt 를 그대로 되살린다.
        if self.alt_active and self._alt is not None:
            d["alt_active"] = True
            d["alt_viewport"] = [
                self._serialize_line(self._alt.buffer[y], self._alt.columns)
                for y in range(self._alt.lines)]
            ac = self._alt.cursor
            d["alt_cursor"] = {"x": ac.x, "y": ac.y, "hidden": bool(ac.hidden)}
        for f in self._RESUME_FIELDS:
            d[f] = getattr(self, f)
        # kitty 그림(pytmux-793 S3): 그림이 있을 때만 키를 싣는다 — 그림 없는 패널(거의 전부)의
        # 상태는 한 바이트도 안 달라진다. ``gfx_budget`` = 서버 전체가 나눠 쓰는 ``[남은 바이트]``
        # (``serverpersist._resume_payload``) — 안 주면 이 패널 혼자 ``PERSIST_MAX_BYTES`` 를 쓴다.
        if self.gfx is not None:
            if gfx_budget is None:
                from .kittygfx import PERSIST_MAX_BYTES
                gfx_budget = [PERSIST_MAX_BYTES]
            g = self.gfx_export(gfx_budget)
            if g:
                d["gfx"] = g
        return d

    def _restore_history(self, hist, view) -> None:
        """새 화면에서만, 뒤에 한 화면이 더 있어 반드시 밀려나는 줄을 바로 포장한다."""
        scr = self._main
        if (not hist or self._child_wrote or self.screen is not scr or self.scroll
                or self.gfx is not None or scr.buffer or scr.history_skip
                or len(scr.dirty) != scr.lines or not view):
            self.feed("\r\n".join([*hist, *view]).encode("utf-8", "ignore"))
            return

        from .nativescreen import _ASCII_RUN, _WIDE_CLASS
        from .vtparse import _sgr_params_cached

        default = scr.default_char
        cols = scr.columns
        simple = re.compile("[ -~" + _WIDE_CLASS + "]+")
        wide = re.compile("[" + _WIDE_CLASS + "]")
        sgr = re.compile(r"\x1b\[(0(?:;[0-9:;]{1,96})?)m")
        # 이 밖의 제어열은 커서 이동·모드 변경·미완 시퀀스일 수 있어 이후도 파서에 맡긴다.
        safe = re.compile(r"\x1b\[[0-9:;]*m|\x1b\]8;;[ -~]*\x1b\\")
        control = re.compile(r"[\x00-\x1f\x7f-\x9f]")

        @lru_cache(maxsize=256)
        def pen_for(raw):
            params = _sgr_params_cached(raw)
            if params is None:
                return None
            pen = scr._sgr_apply(default, params)
            return pen if _cell_sgr_for(pen) == "\x1b[" + raw + "m" else None

        def packed(line):
            if not line:
                return _PackedRow("", None, None, None, default)
            if _ASCII_RUN.fullmatch(line):
                return _PackedRow(line, None, None, default, default) if len(line) <= cols else None
            # _serialize_line 은 런마다 0 으로 시작하고 색이 남으면 끝에서 닫는다.
            # OSC 8·결합 군집·폭이 불확실한 글자는 기존 토크나이저가 처리한다.
            pieces = sgr.split(line)
            text, pens, starts = [], [], []
            width = 0
            for i in range(0, len(pieces), 2):
                part = pieces[i]
                raw = pieces[i - 1] if i else "0"
                if not part:
                    if i and (i != len(pieces) - 1 or raw != "0"):
                        return None
                    continue
                if not _ASCII_RUN.fullmatch(part):
                    if not simple.fullmatch(part):
                        return None
                    part = wide.sub(r"\g<0>" + _PACKED_STUB, part)
                pen = default if raw == "0" else pen_for(raw)
                if pen is None or (pens and pens[-1] == pen):
                    return None
                starts.append(chr(width))
                text.append(part)
                pens.append(pen)
                width += len(part)
                if width > cols:
                    return None
            if not text or (pieces[-1] and pens[-1] != default):
                return None
            return _PackedRow("".join(text), None, "".join(starts) if len(pens) > 1 else None,
                              tuple(pens) if len(pens) > 1 else pens[0], default)

        # 앞줄 끝을 고치는 결합 문자나 임의의 제어열 앞에는 화면 높이-1 만큼 원문을
        # 남긴다. 이 꼬리와 불확실한 행은 실제 화면에 그려 다음 행의 펜·커서를 잇는다.
        pending = deque()
        batch = []
        start = 0
        for i, line in enumerate(hist):
            row = packed(line) if scr.cursor.attrs == default else None
            if row is not None:
                pending.append(row)
                if len(pending) >= scr.lines:
                    batch.append(pending.popleft())
                    start += 1
                    if len(batch) == 1024:
                        scr.append_restored_history(batch)
                        batch.clear()
                continue
            if control.search(safe.sub("", line)):
                break
            if batch:
                scr.append_restored_history(batch)
                batch.clear()
            pending.clear()
            self._tok.feed(("\r\n".join(hist[start:i + 1]) + "\r\n").encode("utf-8", "ignore"))
            start = i + 1
        if batch:
            scr.append_restored_history(batch)
        self.feed("\r\n".join([*hist[start:], *view]).encode("utf-8", "ignore"))

    def import_state(self, d: dict) -> None:
        """export_state 가 만든 dict 로 패널 상태를 복원한다(child_pid·master_fd 는
        생성자에서 이미 설정됐으므로 여기서 건드리지 않는다)."""
        for f in self._RESUME_FIELDS:
            if f in d:
                setattr(self, f, d[f])
        # host 모드(옵션 C) 재바인딩 식별자 — 생성자에서 못 받았으면 여기서 복원.
        if d.get("host_pane_id") is not None:
            self.host_pane_id = d["host_pane_id"]
        self._mouse_modes = set(d.get("mouse_modes", []))
        self.mouse_sgr = bool(d.get("mouse_sgr", False))
        self.mouse_track = (3 if 1003 in self._mouse_modes
                            else 2 if 1002 in self._mouse_modes
                            else 1 if 1000 in self._mouse_modes else 0)
        try:
            self._mouse_owner_pgid = int(d.get("mouse_owner_pgid", 0) or 0)
        except (TypeError, ValueError):
            self._mouse_owner_pgid = 0
        self.prompt_clear_queue = list(d.get("prompt_clear_queue", []))
        # Claude 보존 필드 복원은 플러그인이(S4). 구 이미지 하위호환: 예전 export 는
        # pending_prompts 를 최상위 키로 담았으므로, plugin_state 가 없고 그 키가
        # 있으면 함께 넘겨 준다.
        ps = d.get("plugin_state")
        if ps is None and "pending_prompts" in d:
            ps = {"pending_prompts": d.get("pending_prompts", [])}
        _featurecalls().pane_restore(self, ps or {})
        view = d.get("viewport")
        if view is not None:
            # 정확 복원(B/C/D): 스크롤백 뒤에 현재 화면(트림 없음)을 이어 그리되
            # 끝에 개행을 붙이지 않아(마지막 줄이 한 칸 스크롤돼 커서가 밀리던 D 원인)
            # 마지막 scr.lines 줄이 화면을 정확히 채우게 한다. 이어서 커서를 앱이 두고
            # 간 좌표로 절대 이동(CUP)해, execv 후 메인 화면 TUI 의 부분 repaint 가
            # 어긋나지 않게 한다. 살아 있는 앱의 다음 출력/SIGWINCH repaint 가 이어 그린다.
            hist = d.get("history") or []
            self._restore_history(hist, view)
            cur = d.get("cursor") or {}
            try:
                cy = int(cur.get("y", 0)) + 1
                cx = int(cur.get("x", 0)) + 1
            except (TypeError, ValueError):
                cy = cx = 1
            self.feed(f"\x1b[{cy};{cx}H".encode("ascii"))
            if cur.get("hidden"):
                self.feed(b"\x1b[?25l")   # 앱이 커서를 숨긴 상태였으면 복원
        elif d.get("screen"):
            # 하위호환(구 이미지가 쓴 스냅샷 — viewport/cursor 없음): 기존 평문 경로.
            # ⚠ 지금 판은 이 키를 쓰지 않는다(pytmux-922) — 옛 파일을 읽는 길로만 남긴다.
            self.feed(("\r\n".join(d["screen"]) + "\r\n").encode("utf-8", "ignore"))
        # 대체 화면 복원(export 의 alt_active): 메인 복원 뒤 alt-screen 에 진입(?1049h →
        # _enter_alt)해 alt 뷰포트·커서를 재생한다. 이렇게 하면 살아 있는 앱이 idle 라
        # SIGWINCH 에 repaint 하지 않아도(2026-06-19 시나리오 B) 사용자가 보던 풀스크린
        # 화면이 스냅샷에서 즉시 복원된다. 구 이미지(alt_* 키 없음)는 no-op(하위호환).
        if d.get("alt_active"):
            self.feed(b"\x1b[?1049h")
            alt_vp = d.get("alt_viewport") or []
            if alt_vp:
                self.feed("\r\n".join(alt_vp).encode("utf-8", "ignore"))
            ac = d.get("alt_cursor") or {}
            try:
                acy = int(ac.get("y", 0)) + 1
                acx = int(ac.get("x", 0)) + 1
            except (TypeError, ValueError):
                acy = acx = 1
            self.feed(f"\x1b[{acy};{acx}H".encode("ascii"))
            if ac.get("hidden"):
                self.feed(b"\x1b[?25l")
        # 키보드 스택 복원 — alt 재진입(?1049h)이 kbd_alt 를 비우므로 **맨 끝**에서 한다.
        self.kbd_main = self._kbd_list(d.get("kbd_main"))
        self.kbd_alt = self._kbd_list(d.get("kbd_alt")) if self.alt_active else []
        # 옛 스냅샷엔 칸이 없다(= 0). 우리가 내는 값(0·2) 밖은 0 으로 접는다.
        self.mok = int(d["mok"]) if d.get("mok") in (1, 2) else 0
        # kitty 그림(pytmux-793 S3) — 글을 다 피드한 **뒤**(alt 재진입이 alt 층을 비운다).
        if d.get("gfx") is not None:
            self.gfx_restore(d.get("gfx"))

    @classmethod
    def _kbd_list(cls, v) -> list:
        if not isinstance(v, list):
            return []
        out = [x & cls._KBD_ALL_BITS for x in v if isinstance(x, int)
               and not isinstance(x, bool)]
        return out[-cls.KBD_STACK_MAX:]

    def reset_mouse_modes(self) -> None:
        """마우스 트래킹 상태를 전부 끈다(새 셸 respawn·stale 회수 공용).
        `_mouse_owner_pgid` 도 지워 다음 앱이 자기 그룹을 새로 등록하게 한다."""
        self._mouse_modes = set()
        self.mouse_track = 0
        self.mouse_sgr = False
        self._mouse_carry = b""
        self._mouse_on_seen = False
        self._mouse_owner_pgid = 0
        # 포커스 리포트도 앱의 것이다 — 셸이 새로 뜨면 아무도 안 켠 상태로 돌아간다.
        self.focus_track = False
        self._focus_armed = False
        self._focus_sent = None

    def update_mouse_modes(self, data: bytes) -> bool:
        """피드 데이터에서 앱이 켠 DECSET 을 추적한다 — 마우스(1000/1002/1003/1006)와
        **포커스 리포트(1004)**.
        bracketed paste(2004) 추적과 같은 위치에서 호출. 상태가 바뀌면 True 를
        반환해 서버가 클라이언트에 레이아웃을 다시 보내게 한다.

        데이터는 PTY read/FEED_SLICE 단위로 잘려 오므로 시퀀스가 경계에 걸칠 수 있다
        → 직전 꼬리(_MOUSE_CARRY)를 앞에 붙여 스캔한다(NEST/SYNC 질의 스캔과 같은
        기법). 이 슬라이스에서 트래킹을 **켠** 시퀀스를 봤으면 `_mouse_on_seen` 을
        세워, 서버가 그 시점의 포그라운드 프로세스 그룹을 소유자로 기록하게 한다."""
        prev = self._mouse_carry
        self._mouse_carry = (data[-_MOUSE_CARRY:] if len(data) >= _MOUSE_CARRY
                             else (prev + data)[-_MOUSE_CARRY:])
        self._mouse_on_seen = False
        # 빠른 탈출: 이 조각에도, 이어붙일 꼬리에도 DECSET 이 될 씨앗이 없다.
        if b"\x1b[?" not in data and b"\x1b" not in prev:
            return False
        before = (self.mouse_track, self.mouse_sgr)
        for mo in _MOUSE_DECSET_RE.finditer(prev + data):
            on = mo.group(2) == b"h"
            # carry 안에서 **끝난** 시퀀스는 이전 호출에서 이미 본 것이다(멱등 재적용).
            # 그걸 '지금 켰다'로 세면 소유자 pgid 가 그 시퀀스를 낸 앱이 아니라 지금
            # 전경에 있는 프로세스(대개 앱이 죽은 뒤의 셸)로 잘못 기록돼, stale 판정이
            # 통째로 무력화된다(실측: 실 PTY 종단 테스트가 이 구멍으로 실패했다).
            fresh = mo.end() > len(prev)
            for tok in mo.group(1).split(b";"):
                if not tok.isdigit():
                    continue
                mode = int(tok)
                if mode == 1006:
                    self.mouse_sgr = on
                elif mode == _FOCUS_MODE:
                    if on and not self.focus_track:
                        self._focus_armed = True
                    self.focus_track = on
                elif mode in _MOUSE_TRACK_MODES:
                    if on:
                        self._mouse_modes.add(mode)
                        if fresh:
                            self._mouse_on_seen = True
                    else:
                        self._mouse_modes.discard(mode)
        self.mouse_track = (3 if 1003 in self._mouse_modes
                            else 2 if 1002 in self._mouse_modes
                            else 1 if 1000 in self._mouse_modes else 0)
        return (self.mouse_track, self.mouse_sgr) != before

    def update_sync_output(self, data: bytes) -> bool:
        """피드 데이터에서 동기화 출력 모드(DEC private 2026, BSU/ESU)를 추적한다.
        ?2026h=프레임 시작, ?2026l=프레임 끝. Claude Code 등 현대 TUI 는 한 프레임을
        이 안에 감싸 원자적으로 그려지길 기대하는데, 서버 flush 가 그 중간 상태를
        클라에 보내면 글자 겹침/반쪽 프레임이 보였다 다음 프레임에 낫는 '무작위
        깨짐'이 난다(tmux 는 2026 을 구현해 안 깨짐). _flush_loop 가 이 플래그를 보고
        프레임 도중엔 송신을 미룬다(SYNC_OUTPUT_MAX_DEFER 타임아웃 안전망 포함).
        bracketed/mouse 추적과 같은 자리(_ingest_slice)에서 원시 바이트로 호출한다.
        한 슬라이스에 h·l 이 함께 오면 **마지막 토글**(rfind)이 최종 상태다. 상태가
        바뀌면 True 반환(켜짐 전이 때 _sync_since 에 시각 기록)."""
        # 마커(8바이트)가 슬라이스 경계에 걸치면 종전에는 **통째로 놓쳤다**(pytmux-668):
        # ESU 를 놓치면 동기화가 켜진 채 남는다. 직전 슬라이스의 꼬리(≤7B)를 이어 본다.
        # 꼬리는 마커보다 짧아, 이미 센 완결 마커를 다시 세는 일은 없다.
        if self._sync_tail:
            data = self._sync_tail + data
        tail = data[-7:]
        esc = tail.rfind(b"\x1b")
        self._sync_tail = tail[esc:] if esc >= 0 else b""
        i_on = data.rfind(b"\x1b[?2026h")
        i_off = data.rfind(b"\x1b[?2026l")
        if i_on < 0 and i_off < 0:
            # 토글 없는 '프레임 중간' 슬라이스. 큰 프레임은 FEED_SLICE(8KB) 여러 조각에
            # 걸쳐 들어오는데(serverpty._feed_drain), 동기화 중이면 이건 아직 그 프레임을
            # 그리는 중이란 뜻이다. _sync_since 를 갱신해 디퍼 타임아웃이 '프레임 총
            # 소요'가 아니라 '마지막 바이트 이후 침묵'을 재게 한다 — 안 그러면 무거운
            # 스크롤(대형 프레임)이 SYNC_OUTPUT_MAX_DEFER 를 넘겨 _flush_loop 가 반쪽
            # 프레임을 송신(글자 겹침)한다. 먹통 앱은 바이트가 끊겨 갱신이 멈추므로
            # 타임아웃 안전망은 그대로 동작한다.
            if self.sync_output:
                self._sync_since = time.monotonic()
            return False
        on = i_on > i_off
        if on == self.sync_output:
            if on:   # 동기화 유지 슬라이스(추가 BSU/바이트) — 위와 같은 이유로 리셋
                self._sync_since = time.monotonic()
                # 이 슬라이스 안에서 프레임이 **닫혔다가 다시 열렸으면**(…l…h) 새 프레임이다
                # — 총 보류 시계를 다시 잰다. BSU 만 거듭 오는 것은 같은 프레임으로 센다.
                if i_off >= 0:
                    self._sync_begin = self._sync_since
            return False
        self.sync_output = on
        if on:
            self._sync_since = self._sync_begin = time.monotonic()
        return True

    def sync_holding(self, now: float) -> bool:
        """동기화 프레임 도중이라 **지금은 화면 송신을 미뤄야 하는가**(_flush_loop 가 묻는다).

        미루는 조건 = 동기화 중이고, 마지막 바이트 이후 침묵이 SYNC_OUTPUT_MAX_DEFER
        안쪽이며, **이 프레임을 묶은 총 시간이 SYNC_OUTPUT_MAX_HOLD 안쪽**이다. 셋째가
        없던 때는 ESU 없이 바이트가 흐르는 동안 끝없이 미뤘다(pytmux-668)."""
        return (self.sync_output
                and now - self._sync_since < SYNC_OUTPUT_MAX_DEFER
                and now - self._sync_begin < SYNC_OUTPUT_MAX_HOLD)

    # 레이아웃 계산용
    def first_pane(self) -> "Pane":
        return self

    def _make_main_screen(self, cols: int, rows: int):
        """메인(스크롤백) 화면 = 자작 nativescreen.NativeScrollbackScreen."""
        from .nativescreen import NativeScrollbackScreen
        screen = NativeScrollbackScreen(cols, rows, history=self.history_limit, ratio=0.5)
        screen.write_process_input = self._reply_query      # DA1·DSR·CPR 만 지난다(919)
        screen.da1_reply = self._da1
        screen.on_history_cleared = self._on_history_cleared
        screen.on_erase_display = self._on_erase_display
        screen.on_scroll_down = self._on_scroll_down
        screen.on_scroll_up_region = self._on_scroll_up_region
        screen.on_region_scroll_up = self._on_region_scroll_up
        screen.bell = self._on_bell
        self._dropped_seen = 0      # 새 스크롤백의 `dropped` 는 0 부터다
        return screen

    def _sync_dropped_rows(self) -> None:
        """스크롤백이 한도에 닿아 맨 위에서 버린 행 수를 셸 블록에 알린다(pytmux-1021).

        블록의 행은 「스크롤백 맨 위 = 0」 인 절대 행이라 그만큼 당겨져야 한다. 행마다가 아니라
        **모아서** 부른다 — 피드(와 리사이즈) 끝에 한 번. ⛔ 다만 블록이 지금의 원점으로 행을 새로
        적거나 견주는 자리(OSC · 화면 지움) **직전에도** 부른다: 그 뒤로 미루면 피드 도중에 생긴
        블록까지 이미 내려온 원점에서 또 당겨진다."""
        dropped = self._main.history.top.dropped
        n = dropped - self._dropped_seen
        if n:
            self._dropped_seen = dropped
            if self._match_abs is not None:
                # 검색 매치도 같은 절대 행이다 — 버려진 줄의 매치는 잊는다(pytmux-1023).
                self._match_abs = self._match_abs - n if self._match_abs >= n else None
            _featurecalls().pane_scrollback_dropped(self, n)

    def _make_alt_screen(self, cols: int, rows: int):
        """대체(alt) 화면 = 자작 nativescreen.NativeScreen(스크롤백 없음)."""
        from .nativescreen import NativeScreen
        screen = NativeScreen(cols, rows)
        screen.write_process_input = self._reply_query
        screen.da1_reply = self._da1
        screen.on_erase_display = self._on_erase_display
        screen.on_scroll_down = self._on_scroll_down
        screen.on_scroll_up_region = self._on_scroll_up_region
        screen.on_region_scroll_up = self._on_region_scroll_up
        screen.bell = self._on_bell
        return screen

    def _on_history_cleared(self) -> None:
        """앱이 ED 3(`ESC[3J`)으로 **스크롤백을 지웠다** — 그 좌표계를 쓰는 것을 함께
        되돌린다(pytmux-510).

        `scroll`(위로 올라간 행수)과 `_match_abs`(검색 매치의 **절대** 행 인덱스)는
        둘 다 `len(history.top)` 을 원점으로 센다. 그 원점이 사라졌는데 값만 남으면
        render 가 엉뚱한 창을 잘라 낸다(클램프는 되지만 가리키는 곳이 다르다).
        `Server.clear_history` 가 사람이 부른 갈래에서 하는 뒷정리와 **같은 것**이다 —
        같은 일을 두 곳에서 다르게 하지 않는다.
        """
        self.scroll = 0
        self._match_abs = None
        self.dirty = True
        self._sync_dropped_rows()
        _featurecalls().pane_erased(self, history=True)

    def _host_reflows(self) -> bool:
        """이 패널의 호스트가 크기를 바꾸면 **제 버퍼를 다시 접나**(ConPTY · pytmux-1075).

        그런 호스트에는 우리도 같게 접고(`_reflow`) 줄인 뒤 줄바꿈 가드를 걸지 않는다. 두 갈래가 있다:
        번들 OpenConsole(질의를 넘기는 호스트 · 0 바이트만 보낸다 · 1069)과 시스템 conhost. 시스템
        conhost 는 크기마다 보이는 행을 **논리 줄 전체 + `ESC[K` + CRLF** 로 다시 칠하고 새 폭의 접기를
        우리 autowrap 에 맡긴다(2026-12-25 alienware 캡처). 가드가 그 넘침을 잘라 접힌 줄을 잃었다.
        pty 가 스스로 밝힌 값만 믿는다(`reflows_on_resize is True` — Unix pty·시험 대역은 «아니다»)."""
        pty = self.pty
        return self._host_forwards_queries() or (
            pty is not None and getattr(pty, "reflows_on_resize", False) is True)

    def _host_forwards_queries(self) -> bool:
        """이 패널의 ConPTY 호스트가 자식의 단말 질의를 **스스로 답하지 않고 넘기나**(919).

        pty 가 스스로 밝힌 값만 믿는다 — `is True` 로 본다(표지가 없는 pty·시험 대역·Mock 은
        전부 «아니다» = 종전 동작). 밝히는 자리: `pty_backend._OwnedConPty`(번들 호스트일 때) ·
        pty-host 원격 패널(`spawned`/`list_reply` 의 `fwdq` 칸 · 옛 host 는 안 싣는다)."""
        pty = self.pty
        return pty is not None and getattr(pty, "forwards_queries", False) is True

    def _reply_query(self, data: str) -> None:
        """화면 모델의 DA1·DSR·CPR 답(`write_process_input`) — 질의를 넘기는 호스트에서도 지난다."""
        self._reply_to_child(data, host_query=True)

    def _reply_to_child(self, data: str, host_query: bool = False,
                        kbd_query: bool = False) -> None:
        """단말 **질의 응답**(CPR/DSR/DA)을 이 패널의 pty stdin 으로 되돌려준다.

        nativescreen 의 `report_device_status`(DSR/CPR `ESC[6n`)·
        `report_device_attributes`(DA `ESC[c`)는 응답 문자열을 만들어
        `write_process_input` 으로 넘기는데, 그 훅이 스텁(pass)이라 **지금까지 모든
        단말 질의가 삼켜졌다** — pytmux 안의 앱은 커서 위치도, 단말 정체도 물어볼 수
        없었다(무응답 = 타임아웃 후 폴백). 그래서 CPR 로 단말 특성을 재는 앱은
        pytmux 안에서만 감지에 실패했다: 실제 사례가 blog-editor 의 East Asian
        Ambiguous 폭 감지(`·` 를 1칸으로 그리는지 2칸으로 그리는지 CPR 로 전진 칸수를
        잰다) — pytmux 격자는 그 답을 알고 있는데 물어볼 길이 없었다.

        응답 바이트는 **우리가 만든 고정 형식**(`ESC[y;xR`·`ESC[?6c`·`ESC[0n`)뿐이라
        패널 출력이 stdin 으로 임의 바이트를 밀어 넣는 통로가 되지 않는다(개행 없음 →
        셸 명령 주입 불가). 같은 진입점 성격의 선례가 이미 있다 — serverpty 가
        XTVERSION·DEC 2026 질의에 `pane.pty.write` 로 답한다. 이쪽은 **격자 상태**
        (커서 좌표)가 필요해 파서가 그 시퀀스를 처리하는 지점에서 답해야 한다.

        pty 가 없는 패널(재시작 복원·리플레이 전용)은 조용히 무시한다.

        ⚠️ **Windows(ConPTY)에서는 답하지 않는다**(REPLY_TO_CHILD, 제보 2026-07-27):
        ConPTY 패널에서 자식의 단말은 conhost/OpenConsole 자신이라 CPR/DA 를 **제 화면
        버퍼에서** 직접 답한다. 그래서 우리 파서까지 올라오는 `ESC[c` 는 자식의 질의가
        아니라 **번들 OpenConsole 이 부팅할 때 호스트에게 던지는 핸드셰이크 질의**다
        (conpty.py 모듈 docstring "호스트 패리티": OpenConsole 출력이 `\\x1b[c`·
        `\\x1b[?9001h` 로 시작). 여기에 답하면 응답은 이미 지나간 핸드셰이크 창 대신
        ConPTY **입력** 파이프에 타이핑으로 들어가고, 자식 화면에 `^[[?6c` 캐럿표기로
        에코돼 그 자리 글자를 덮어쓴다 — 실측 피해: Claude 관리설정 승인 메뉴의 첫 줄
        `❯ 1. Yes, I trust these settings` 앞부분이 뭉개져 자동 승인
        (claude.claude_managed_settings_yes 의 ❯ 셀렉터 게이트)이 영영 안 걸렸다.
        그 핸드셰이크 질의에는 이제 **의사콘솔 층이** 제때 한 번 답한다(pytmux-908 ·
        `conpty._ConPty._answer_handshake_da1` — 번들 호스트가 물었을 때 · 기다리는 동안만).
        여기서 또 답하면 그것은 **두 번째 답**이라 자식에게 키 입력 `ESC[?6c` 로 간다(2026-12-10
        실측) — 그래서 그 층은 답한 질의를 스트림에서 걷어 이 파서에 올리지 않는다(919 ·
        `tests/test_conpty_handshake_da1.py`·`test_conpty_query_answers.py` 가 운다).

        ★ **예외 — 질의를 넘기는 호스트**(pytmux-919 · `host_query=True` 는 `_reply_query` 만
        싣는다): 번들 OpenConsole 1.24 는 시스템 conhost 와 달리 **자식의** DA1·DSR·CPR 을
        스스로 답하지 않고 우리에게 넘긴다(2026-12-10 실측 — 안 답하면 앱이 시한까지 기다린다).
        그 패널(pty 가 `forwards_queries is True` 라고 밝힌 것)에서는 그 셋만 답한다. 안전한
        까닭: ① 호스트의 시작 핸드셰이크 질의는 의사콘솔 층이 답하고 **스트림에서 걷어 낸다**
        (`conpty._ConPty._answer_handshake_da1`) — 파서에 올라오는 질의는 전부 자식의 것이다.
        ② 시스템 conhost·pywinpty·원격(옛 pty-host) 패널은 그 표지가 없어 종전처럼 막힌다 —
        스스로 답하는 호스트에 또 답하면 이중 답이 키 입력으로 샌다. ③ 그 밖의 답(그림·
        XTWINOPS)은 재지 않았으니 Windows 에서는 그대로 막는다.

        ★ **예외 둘 — 키보드 질의**(pytmux-893 3회차 · `kbd_query=True` 는 `_on_kbd` 만 싣는다):
        kitty `CSI ? u` 와 XTQMODKEYS `CSI ? 4 m` 에는 **호스트와 무관하게** 답한다. 이것이 없으면
        Claude Code 처럼 `?u` 의 답을 보고서야 `CSI > 5 u`·`CSI > 4 ; 2 m` 를 내는 앱이 Windows
        에서 영영 그 단계를 켜지 않는다. 안전한 까닭(2026-12-11 실측 · 번들 1.24 · 시스템 conhost
        10.0.26100 · 격리 서버): ① 두 호스트 다 그 둘을 **스스로 답하지 않고 넘긴다** — 이중 답 0.
        ② 호스트가 스스로 그 둘을 묻는 일은 관측되지 않았다 — 07-27 사고(핸드셰이크에 답함)의
        모양이 없다. ③ 답 모양 `CSI ? N u` 는 파서가 질의로 읽지 않는다(`vtparse` · 3회차 ①) —
        셸 오류문이 답을 되찍어도 또 답하지 않는다. VT 입력 모드 앱은 원문 그대로 ~1~3ms 에
        받는다(번들은 보통 모드 앱에도 글자로 넘기고 시스템은 삼킨다 — 그래서 Claude Code 는
        번들에서만 켜진다).
        ⚠ **남는 위험**: 묻고 **안 읽은 채 끝난** 앱의 답은 번들 호스트에서 셸 줄에 글자로 한 번
        박혀 다음 명령을 깨뜨린다(cmd `^[[?0u^[[>4;0m` · PowerShell `[>4;0m`) — 지금 DA1 답(919)과
        같은 부류·같은 크기다(시스템 호스트는 삼킨다). 시한을 넘긴 늦은 답은 앱의 키 입력이 된다
        (Unix · 919 와 같다)."""
        if not (REPLY_TO_CHILD or kbd_query
                or (host_query and self._host_forwards_queries())):
            return
        pty = self.pty
        if pty is None or not data:
            return
        try:
            pty.write(data.encode("ascii", "ignore"))
        except (OSError, ValueError):
            pass          # 자식이 이미 죽었거나 fd 가 닫힘 — 응답은 버려도 무해

    def _make_tokenizer(self):
        """native VT 토크나이저 생성(현재 _main 을 가리키게)."""
        from .vtparse import VTTokenizer
        return VTTokenizer(self._main, alt_hook=self._on_alt_transition,
                           osc_hook=self._on_osc, kbd_hook=self._on_kbd,
                           apc_hook=self._on_apc, winop_hook=self._on_winop,
                           dcs_hook=self._on_dcs)

    # ── kitty 그래픽(pytmux-793 S1 · 서버만 · 와이어 0) ─────────────────────
    # 엔진은 **처음 APC G 가 올 때** 만든다 — 그림을 안 쓰는 패널(거의 전부)은 비용 0.
    gfx = None
    # S2: «지금 그림을 그릴 클라가 있나» — 서버가 패널을 만들 때 꽂는다(``Server._gfx_display_ok``).
    # 안 꽂힌 패널(서버 밖·시험)은 늘 «없다» 다 — 질의에 정직하게 ENOTSUP(kittygfx §질의 정직).
    gfx_display_ok = None
    # 자동 재생(pytmux-793 후속 6회차): 그 패널을 서버 시계(``kittygfx.AnimTimer``)에 올린다 — 서버가 꽂는다
    # (``Server._gfx_anim_wake``). 안 꽂힌 패널(서버 밖·시험)은 앱의 ``a=a,c=`` 로만 프레임이 넘어간다.
    gfx_anim_wake = None

    def _gfx_can_display(self) -> bool:
        fn = self.gfx_display_ok
        return bool(fn()) if fn is not None else False

    # ── 셀 픽셀 크기(pytmux-793 S2 나머지) ──────────────────────────────────
    # GUI 클라가 hello/resize 의 ``cw``·``ch`` 로 알린 **장치 픽셀** 셀 크기. 서버가 세션의
    # «기준 클라»(그 값을 알린 클라 중 가장 최근에 조작한 것) 값을 꽂는다(``set_cell_px`` ←
    # ``serverio._apply_cell_px``). ``None`` = 아무도 안 알렸다(단말 클라는 셀 픽셀을 모른다):
    #   · kitty 배치 산수는 ``kittygfx.DEFAULT_CELL_PX``(10×20)로 센다(종전 그대로)
    #   · ``TIOCSWINSZ`` 의 픽셀 칸은 0(POSIX 의 «모른다») · ``CSI 14t/16t`` 에는 답하지 않는다
    #     — 모르는 값을 지어내 답하면 앱이 그 값으로 그림 크기를 잡는다.
    cell_px = None

    def set_cell_px(self, px) -> None:
        """셀 픽셀 크기를 바꾼다. 바뀌었으면 pty 크기를 다시 알린다(앱이 SIGWINCH 로 다시 잰다)."""
        if px is not None:
            px = (int(px[0]), int(px[1]))
        if px == self.cell_px:
            return
        self.cell_px = px
        self._notify_winsize(self.cols, self.rows)

    def winsize_pixels(self, cols: int, rows: int):
        """``TIOCSWINSZ`` 의 (xpixel, ypixel) — 셀 크기를 모르면 None(픽셀 칸 0)."""
        px = self.cell_px
        if px is None:
            return None
        return (max(0, cols) * px[0], max(0, rows) * px[1])

    def _gfx_cell_px(self) -> tuple:
        from .kittygfx import DEFAULT_CELL_PX
        return self.cell_px or DEFAULT_CELL_PX

    def _on_winop(self, params: list) -> None:
        """XTWINOPS 크기 질의 — ``CSI 14 t`` → ``CSI 4;높이;폭 t``(글자 영역 픽셀) ·
        ``CSI 16 t`` → ``CSI 6;높이;폭 t``(셀 픽셀). 셀 크기를 모르면 답하지 않는다(위 주석).
        응답은 숫자뿐인 고정 형식이고 ``_reply_to_child`` 를 지난다(Windows 는 거기서 막힌다)."""
        px = self.cell_px
        if px is None or not params:
            return
        cw, ch = px
        if params[0] == 14:
            self._reply_to_child("\x1b[4;%d;%dt" % (self.rows * ch, self.cols * cw))
        elif params[0] == 16:
            self._reply_to_child("\x1b[6;%d;%dt" % (ch, cw))

    def _gfx_engine(self):
        from .kittygfx import ImageEngine
        eng = self.gfx
        if eng is None:
            eng = self.gfx = ImageEngine(reply=self._reply_to_child,
                                         display_ok=self._gfx_can_display,
                                         cell_px=self._gfx_cell_px)
        return eng

    def _gfx_scrolled(self) -> dict:
        """그림 층별 지금 스크롤 카운터 — alt 층은 alt 에 있을 때만(떠나 있으면 그 층은 비었다)."""
        out = {"main": getattr(self._main, "scrolled", 0)}
        if self.alt_active and self._alt is not None:
            out["alt"] = getattr(self._alt, "scrolled", 0)
        return out

    def gfx_export(self, budget: list):
        """세션유지 재시작에 실을 그림 상태(pytmux-793 S3 · ``kittygfx`` §재시작 영속). 없으면 None."""
        eng = self.gfx
        if eng is None or eng.empty:
            return None
        return eng.export_state(self._gfx_scrolled(), budget)

    def gfx_restore(self, d) -> None:
        """``gfx_export`` 값을 되살린다 — 글(스크롤백·화면·alt)을 다 피드한 **뒤**에 부른다
        (alt 재진입 ``?1049h`` 가 alt 층을 비우므로)."""
        if not isinstance(d, dict):
            return
        eng = self._gfx_engine()
        if eng.restore_state(d, self._gfx_scrolled()):
            self._gfx_prune()
            self._gfx_arm_overwrite()
            self.dirty = True

    def _on_apc(self, body: str, cut: bool) -> None:
        from .kittygfx import Ctx
        eng = self._gfx_engine()
        scr = self.screen
        mv = eng.handle(body, Ctx(alt=self.alt_active, x=scr.cursor.x, y=scr.cursor.y,
                                  scrolled=scr.scrolled, lines=scr.lines,
                                  columns=scr.columns), cut)
        if eng.has_anim and self.gfx_anim_wake is not None:
            self.gfx_anim_wake(self)    # 프레임·상태·배치가 바뀌었을 수 있다 — 시계가 다시 잰다(싸다)
        if mv is not None:
            # kitty: 놓은 뒤 커서는 그림 오른쪽 · 마지막 줄로(``C=1`` 이면 안 옮긴다 — 엔진이 None).
            # 아래로는 index 로 내려가 바닥이면 스크롤한다(그림도 카운터로 함께 밀린다).
            for _ in range(mv.rows - 1):
                scr.index()
            scr.cursor.x = min(scr.cursor.x + mv.cols, scr.columns - 1)
            scr.dirty.add(scr.cursor.y)

    # ── sixel(pytmux-793 S4 · ``sixelgfx`` → 같은 엔진·같은 와이어) ──────────────
    # DA1 이 ``;4``(sixel)를 광고하는 것은 **그림을 그릴 클라가 붙어 있을 때만**이다 — kitty ``a=q`` 의
    # 정직 규칙(``gfx_display_ok``)과 같은 판정이다. 안 그러면 앱이 sixel 을 보내고 아무도 안 그린다.
    # 광고할 때는 VT220 등급(``62``)으로 답한다 — 기능 번호는 6x 등급의 DA1 에만 붙는다.
    DA1_PLAIN = "[?6c"
    DA1_SIXEL = "[?62;4c"

    def _da1(self) -> str:
        return self.DA1_SIXEL if self._gfx_can_display() else self.DA1_PLAIN

    def _on_dcs(self, params: list):
        """vtparse 가 DCS ``q`` 머리를 봤다 — 본문을 받을 sixel 디코더를 돌려준다."""
        from .sixelgfx import SixelDecoder
        return SixelDecoder(params, done=self._on_sixel)

    def _on_sixel(self, dec) -> None:
        """sixel 본문이 끝났다(ST) — 풀린 그림을 커서 자리에 놓고 커서를 옮긴다.

        커서 규칙(tmux ``screen_write_sixelimage`` — 아래 주석): 스크롤 모드(DECSDM ``?80`` 꺼짐 ·
        기본)면 그림 왼쪽 위 = 커서, 끝나면 커서는 **그림 아래 줄 · 0열**로 간다(바닥이면 스크롤 —
        그림도 카운터로 함께 밀린다). DECSDM 이 켜져 있으면 화면 왼쪽 위(0,0)에 놓고 화면 높이에서 자르며
        커서는 안 움직인다. 실패(상한)한 그림·칠한 것 없는 본문은 조용히 버린다(응답 통로가 없다)."""
        from .kittygfx import Ctx, GfxError
        try:
            res = dec.result()
        except GfxError:
            return
        if res is None:
            return
        w, h, data = res
        scr = self.screen
        noscroll = (80 << 5) in scr.mode
        ctx = Ctx(alt=self.alt_active, x=0 if noscroll else scr.cursor.x,
                  y=0 if noscroll else scr.cursor.y, scrolled=scr.scrolled,
                  lines=scr.lines, columns=scr.columns)
        try:
            _cols, rows = self._gfx_engine().put_sixel(
                w, h, data, ctx, clip_rows=scr.lines if noscroll else 0)
        except GfxError:
            return
        scr.on_overwrite = self._gfx_overwrite     # 이제 이 화면의 글·지우기가 sixel 을 지운다
        if noscroll:
            return
        # tmux(``screen_write_sixelimage``)와 같다: 커서는 그림 **아래 줄 · 0열**. 그림의 마지막 줄에
        # 세우면(VT340 규칙) 다음 글(프롬프트)이 그 칸을 덮어 그림을 지운다(``_gfx_overwrite``).
        for _ in range(rows):
            scr.index()
        scr.carriage_return()
        scr.dirty.add(scr.cursor.y)

    def _gfx_overwrite(self, r0: int, r1: int, c0: int, c1: int) -> None:
        """화면 훅 ``on_overwrite`` — 글·지우기가 덮은 칸의 sixel 배치를 지운다(tmux
        ``image_check_area`` · kitty 배치는 그대로). 그 화면에 sixel 이 안 남으면 훅을 거둔다
        (``draw`` 의 뜨거운 길을 원래대로 — nativescreen ``on_overwrite`` 주석)."""
        eng = self.gfx
        scr = self.screen
        if eng is None or not eng.clear_sixel_area(self.alt_active, r0, r1, c0, c1):
            scr.on_overwrite = None

    def _gfx_arm_overwrite(self) -> None:
        """sixel 배치가 있는 화면에 ``on_overwrite`` 를 꽂는다(재시작 복원 뒤)."""
        eng = self.gfx
        if eng is None:
            return
        if eng.has_sixel(False):
            self._main.on_overwrite = self._gfx_overwrite
        if self.alt_active and self._alt is not None and eng.has_sixel(True):
            self._alt.on_overwrite = self._gfx_overwrite

    def _on_scroll_down(self, top: int, bottom: int, n: int) -> None:
        """화면 훅 ``on_scroll_down`` — 역스크롤(RI·SD)에 배치를 함께 내린다(``kittygfx.scroll_down``)."""
        eng = self.gfx
        if eng is None:
            return
        eng.scroll_down(self.alt_active, self.screen.scrolled, top, bottom, n)

    def _on_scroll_up_region(self, top: int, bottom: int, n: int) -> None:
        """화면 훅 ``on_scroll_up_region`` — DL 에 배치를 함께 올린다(``kittygfx.scroll_up_region``)."""
        eng = self.gfx
        if eng is None:
            return
        eng.scroll_up_region(self.alt_active, self.screen.scrolled, top, bottom, n)

    def _on_region_scroll_up(self, top: int, bottom: int, n: int) -> None:
        """화면 훅 ``on_region_scroll_up`` — 화면 전체가 아닌 영역의 LF·SU 에 영역 밖 배치를 제자리에
        둔다(``kittygfx.region_scroll_up``)."""
        eng = self.gfx
        if eng is None or eng.empty:
            return
        eng.region_scroll_up(self.alt_active, self.screen.scrolled, top, bottom, n)

    def gfx_wire(self) -> list:
        """S2 ``img-place`` 의 배치 목록 — 지금 보이는 화면(main/alt) 층만, ``top`` 과 같은
        좌표계(``viewport_window`` 의 start 계열 · 마지막 ``render`` 의 ``_last_top`` 기준)."""
        eng = self.gfx
        if eng is None:
            return []
        scr = self.screen
        h = getattr(scr, "history", None)
        hist = len(h.top) if h is not None else 0
        out = eng.wire_placements(self.alt_active, scr.scrolled, hist,
                                  self._last_top, scr.lines)
        if eng.has_virtual(self.alt_active):
            lines = scr.lines
            out = out + self.gfx_placeholder_wire(self._last_top - lines,
                                                  self._last_top + 2 * lines)
        return out

    _ph_cache = None

    def gfx_placeholder_wire(self, lo: int, hi: int) -> list:
        """유니코드 플레이스홀더 셀(``U+10EEEE``)이 있는 행 ``[lo, hi)``(스크롤백+화면 절대 인덱스 ·
        ``wire_placements`` 의 ``row`` 와 같은 좌표계)을 읽어 보통 배치로 바꾼 목록(``kittygfx``
        ``wire_placeholders`` · 해석 = ``kittyplaceholder``). 와이어는 그대로라 GUI·원격·접힘이 그대로
        탄다. 서버는 패널이 dirty 하지 않아도 프레임마다 이것을 물으므로 결과를 **출력 차례**
        (``_feed_seq``)·창·크기로 기억해 같은 화면을 두 번 훑지 않는다."""
        eng = self.gfx
        if eng is None or not eng.has_virtual(self.alt_active):
            return []
        scr = self.screen
        h = getattr(scr, "history", None)
        hist = h.top if h is not None else ()
        live = len(hist)
        lo, hi = max(lo, 0), min(hi, live + scr.lines)
        key = (self._feed_seq, self.alt_active, lo, hi, live, scr.scrolled, scr.columns,
               scr.lines, eng.cell_px(), id(scr), id(eng))
        cached = self._ph_cache
        if cached is not None and cached[0] == key:
            return cached[1]

        def rows():
            if lo < live:
                import itertools
                for i, line in enumerate(itertools.islice(hist, lo, min(hi, live)), lo):
                    yield i, line
            for i in range(max(lo, live), hi):
                line = scr.buffer.get(i - live)
                if line is not None:
                    yield i, line

        out = eng.wire_placeholders(self.alt_active, rows(), scr.columns)
        self._ph_cache = (key, out)
        return out

    def _gfx_prune(self) -> None:
        eng = self.gfx
        if eng is None or eng.empty:
            return
        main = self._main
        eng.prune(False, main.scrolled, len(main.history.top))
        if self.alt_active and self._alt is not None:
            eng.prune(True, self._alt.scrolled, 0)

    def _on_erase_display(self, how: int) -> None:
        if not self.alt_active:
            # 본 화면이 지워졌다 — 그 행을 가리키던 셸 블록도 함께 버린다(pytmux-1015).
            self._sync_dropped_rows()
            _featurecalls().pane_erased(self)
        if how == 0:
            return      # 홈에서의 ED 0 — 그림은 `_report_erased` 가 이미 치웠다
        eng = self.gfx
        if eng is None:
            return
        scr = self.screen
        eng.clear_display(self.alt_active, scr.scrolled, scr.lines, history=(how == 3))

    # ── kitty 키보드 프로토콜 플래그 스택(pytmux-785 S1) ─────────────────────
    # 스펙: https://sw.kovidgoyal.net/kitty/keyboard-protocol/ — push `CSI > f u`(f 생략=0,
    # 가득 차면 가장 오래된 것을 밀어낸다) · pop `CSI < n u`(n 생략=1, 비우면 플래그 전부
    # 리셋) · set `CSI = f ; m u`(m 1=교체 2=OR 3=AND-NOT, 생략=1) · query `CSI ? u` →
    # `CSI ? flags u`. 메인/대체 화면은 각자 독립 스택이다.
    # ⚠ 스펙이 말하지 않는 것(대체 화면 이탈·RIS 때 스택)은 우리가 정한다: 대체 화면
    # 스택은 이탈 시 비우고, RIS 는 둘 다 비운다(앱이 pop 없이 죽어도 셸에 kbd 가 안 남게).
    KBD_STACK_MAX = 100
    # CSI ? u is also a support probe. Shared panes cannot promise key releases.
    KBD_EVENT_TYPES = 2
    KBD_SUPPORTED = 0b11101
    KBD_LEGACY_BITS = 0b00101
    _KBD_ALL_BITS = 0b11111

    @property
    def kbd_stack(self) -> list:
        return self.kbd_alt if self.alt_active else self.kbd_main

    @property
    def kbd_flags(self) -> int:
        """현재 화면에서 클라에 보낼 키보드 플래그."""
        st = self.kbd_stack
        return (st[-1] & (self.KBD_SUPPORTED | self.KBD_EVENT_TYPES)) if st else 0

    def _on_kbd(self, op: str, args: list) -> None:
        if op == "modkeys":
            if args and args[0] == 4:
                self.mok = args[1] if len(args) > 1 and args[1] in (1, 2) else 0
            return
        if op == "modkeys_query":
            if args and args[0] == 4:
                self._reply_to_child("\x1b[>4;%dm" % self.mok, kbd_query=True)
            return
        if op == "ris":
            self.kbd_main, self.kbd_alt = [], []
            self.mok = 0
            if self.gfx is not None:
                self.gfx.reset()          # RIS 는 그림도 전부 버린다(kitty) — pytmux-793
            return
        st = self.kbd_stack
        if op == "push":
            f = (args[0] if args else 0) & self._KBD_ALL_BITS
            st.append(f)
            if len(st) > self.KBD_STACK_MAX:
                del st[0]                      # 가장 오래된 것을 밀어낸다
        elif op == "pop":
            n = args[0] if args and args[0] > 0 else 1
            del st[max(0, len(st) - n):]       # 빈 스택이면 무시 · 비우면 플래그 0
        elif op == "set":
            f = (args[0] if args else 0) & self._KBD_ALL_BITS
            mode = args[1] if len(args) > 1 else 1
            if mode == 0:
                mode = 1
            if mode not in (1, 2, 3):
                return
            if not st:
                st.append(0)
            cur = st[-1]
            st[-1] = (f if mode == 1 else cur | f if mode == 2 else cur & ~f)
        elif op == "query":
            self._reply_to_child("\x1b[?%du" % (self.kbd_flags & self.KBD_SUPPORTED), kbd_query=True)

    def _on_osc(self, code: str, param: str) -> None:
        """타이틀 밖의 OSC 를 관찰자에게 넘긴다(셸 통합 = OSC 133/7).

        코어는 **해석하지 않는다** — 무엇을 할지는 기능(blocks·claude)이 정한다. 관찰자를
        아무도 안 꽂으면(서버 밖에서 지은 `Pane`) 조용히 버린다.

        관찰자를 **여기서 찾지 않고 꽂아 두는** 이유: 이 경로는 feed 안이라 뜨겁다. 훅 안에서
        기능을 찾거나 싣는 일(종전에는 호출마다 디렉토리를 스캔하던 `plugins.load()` — 레지스트리는
        pytmux-812 에서 지워졌다)을 하면 OSC 를 반복 방출하는 프로그램이 그 일을 유발해 그 자체가
        자원 공격이 된다(보안검수 계열 N1/F2 와 같은 부류). 서버가 패널을 만들 때
        `featurecalls_life.pane_osc` 를 한 번 꽂는다.

        ⛔ **딱 하나 예외가 52(클립보드)다.** 그것은 기능의 관심사가 아니라 단말이 원래 하는
        일이고(tmux 의 `set-clipboard`), 관찰자가 없다고 복사가 죽으면 안 된다. 그래서 코어가
        **모아만 두고**(해석·디코드는 안 한다) 훅에도 그대로 넘긴다 — 보고 싶은 기능은 계속
        볼 수 있다."""
        if code == "52":
            self._on_clipboard(param)
        elif code in ("9", "777"):
            # 알림(pytmux-788)도 52 와 같은 부류다 — 단말이 원래 하는 일(iTerm2·WezTerm·
            # Ghostty 의 OSC 9 / rxvt·foot 의 OSC 777 notify)이라 관찰자 유무와 무관하게
            # 코어가 모아 둔다. 훅에도 그대로 넘긴다.
            alert = parse_osc_alert(code, param)
            if alert is not None:
                self._push_alert("osc", *alert)
        handler = self.osc_handler
        if handler is not None:
            self._sync_dropped_rows()
            handler(self, code, param)

    def _on_clipboard(self, param: str) -> None:
        """OSC 52 본문(`<selection>;<base64>`)을 다음 flush 를 위해 세워 둔다.

        ⛔ **읽기 요청(`<sel>;?`)에는 답하지 않는다.** 그것은 앱이 「클립보드 내용을
        돌려달라」는 것인데, 답하면 패널 안의 아무 프로그램이나(`cat` 한 파일 포함)
        사용자의 클립보드를 훔쳐 갈 수 있다. xterm 의 `allowWindowOps`·tmux 가 기본으로
        막는 자리와 같다 — 우리도 **쓰기만** 받는다.

        선택 대상(`c`=클립보드 · `p`=primary · 여럿이면 `pc` 처럼 붙어 온다)은 지금
        구분하지 않는다. 우리가 닿는 것은 OS 클립보드 하나뿐이고, 없는 구분을 있는 척
        실어 보내면 클라가 그것으로 뭘 해야 하는지 몰라 조용히 버린다."""
        _sel, _, data = param.partition(";")
        if not data or data == "?":
            return
        self._clipboard_pending = data

    def take_clipboard(self):
        """세워 둔 OSC 52 본문을 **걷어** 돌려준다(없으면 None). 두 번 부르면 두 번째는
        None — 같은 복사가 클라 수만큼 반복되지 않게 서버가 한 번만 걷는다."""
        data, self._clipboard_pending = self._clipboard_pending, None
        return data

    def _on_bell(self, *_args) -> None:
        """파서가 BEL 을 **실행했다**(pytmux-788). 화면 모델의 `bell` 자리에 꽂힌다.

        serverpty 의 `_bell` 도 이제 여기서만 선다(pytmux-833) — 종전에는 바이트에 BEL 이
        있는지만 보고 세워 OSC 를 BEL 로 끝맺는 제목 설정(셸이 프롬프트마다 내는
        `ESC]0;…BEL`)에도 켜졌다. 이제 알림과 뒷탭 표식 모두 파서가 실제로 실행한 BEL 만 센다.
        걷기 전에 또 울리면 하나로 친다(알림 한 건이면 충분하다)."""
        self._bell = True        # 뒷탭 status 벨 표식(pytmux-833)
        pending = self._alerts
        if pending and any(a[0] == "bell" for a in pending):
            return
        self._push_alert("bell", "", "")

    def _push_alert(self, kind: str, title: str, body: str) -> None:
        pending = self._alerts
        if pending is None:
            pending = self._alerts = []
        pending.append((kind, title, body))
        # 앱이 알림을 쏟아도 걷기 사이에 쌓이는 것은 최근 몇 건뿐이다(자원 상한).
        if len(pending) > ALERT_MAX_PENDING:
            del pending[:-ALERT_MAX_PENDING]

    def take_alerts(self) -> list:
        """세워 둔 알림 재료를 **걷어** 돌려준다(없으면 빈 목록) — `take_clipboard` 와 같은 꼴."""
        pending, self._alerts = self._alerts, None
        return pending or []

    def _on_alt_transition(self, enter: bool) -> None:
        """토크나이저가 ?1049/1047/47 h|l 을 감지했을 때의 alt 라우팅
        (_enter_alt/_leave_alt 로 위임)."""
        if enter:
            self._enter_alt()
        else:
            self._leave_alt()

    def feed(self, data: bytes) -> None:
        """증분 토크나이저가 우회 없이 화면에 직접 디스패치한다(alt 라우팅은
        _on_alt_transition 콜백, partial 시퀀스는 토크나이저 상태로 흡수 — feed 전
        정규식 우회 불필요). 스크롤백 뷰포트 고정(R6)은 feed 전체 단위로 적용한다 —
        alt 전환이 끼면 _enter/_leave_alt 가 scroll 을 0 으로 리셋하므로 메인 잔류
        시에만 보정하면 등가다."""
        if data:
            self._child_wrote = True          # pytmux-418 (가드 판정용)
        main = self._main
        track = self.screen is main and self.scroll > 0
        top = main.history.top
        before = len(top) + top.dropped if track else 0
        self._tok.feed(data)
        self._sync_dropped_rows()
        if self.gfx is not None:
            self._gfx_prune()             # 스크롤백 밖으로 밀려난 배치 해제(pytmux-793)
        if track and self.screen is main and main.history.top is top:
            # 밀려 올라온 행 수 = 길이가 는 만큼 + 상한에서 맨 위로 버린 만큼. 상한에 닿으면 길이는
            # 그대로라 길이만 보면 올려 둔 보기가 출력만큼 아래로 밀린다(pytmux-1023).
            after = len(top)
            pushed = after + top.dropped - before
            if pushed > 0:
                self.scroll = min(self.scroll + pushed, after)
        self.dirty = True
        self._feed_seq += 1   # B1: Claude 스캔 게이팅용 — 출력 있을 때만 재스캔

    def _enter_alt(self) -> None:
        if self.alt_active:
            return
        self._alt = self._make_alt_screen(self.cols, self.rows)   # LNM 은 안 켠다(§__init__)
        self.kbd_alt = []      # 새 대체 화면 = 빈 키보드 스택(pytmux-785)
        if self.gfx is not None:
            self.gfx.drop_alt()   # 새 대체 화면 = 빈 그림 층(pytmux-793)
        # 토크나이저를 alt 화면으로 재지정한다(FSM 상태는 보존).
        self._tok.set_screen(self._alt)
        self.screen = self._alt
        self.alt_active = True
        self.scroll = 0
        self._match_abs = None

    def _leave_alt(self) -> None:
        if not self.alt_active:
            return
        self._alt = None
        self.kbd_alt = []      # 대체 화면을 떠나면 그 스택은 버린다(pytmux-785)
        if self.gfx is not None:
            self.gfx.drop_alt()   # 대체 화면의 그림도 버린다(pytmux-793)
        self.screen = self._main
        self._tok.set_screen(self._main)
        self.alt_active = False
        self.scroll = 0
        self._match_abs = None

    def _notify_winsize(self, cols: int, rows: int) -> None:
        # PTY 크기 통지는 백엔드 핸들을 통해(크로스플랫폼). 렌더 전용 패널(pty=None)은
        # 옛 fd 기반 set_winsize 로 폴백(fd=-1 이면 무해하게 실패).
        # 셀 픽셀 크기를 알면(pytmux-793 S2) 픽셀 칸도 채운다. 모르면 종전 두 인자 호출 그대로다
        # — 백엔드는 그때 픽셀 칸을 0 으로 둔다(시험의 가짜 pty 도 두 인자만 받는다).
        pix = self.winsize_pixels(cols, rows)
        if self.pty is not None:
            try:
                if pix:
                    self.pty.set_winsize(rows, cols, pix)
                else:
                    self.pty.set_winsize(rows, cols)
            except OSError:
                pass
        elif isinstance(self.master_fd, int) and self.master_fd >= 0:
            # 렌더 전용 패널(pty=None)인데 유효한 master_fd 가 있으면 fd 기반 폴백.
            # fd=-1(pty 없음/죽음·테스트 스텁)이면 POSIX 에서 fcntl 이 OSError 가
            # 아니라 ValueError 를 던지므로(Python 3.13) 호출 자체를 건너뛴다.
            # Windows 는 set_winsize 가 fcntl/termios 를 지연 import 해 ImportError
            # 가능 — 폭만 못 알릴 뿐 무해하므로 삼킨다.
            try:
                if pix:
                    set_winsize(self.master_fd, rows, cols, *pix)
                else:
                    set_winsize(self.master_fd, rows, cols)
            except (OSError, ImportError, ValueError):
                pass

    def resize(self, cols: int, rows: int) -> None:
        cols = max(1, cols)
        rows = max(1, rows)
        if cols == self.cols and rows == self.rows:
            return
        # 폭 축소(shrink) 시엔 ConPTY/Claude 에 좁은 폭을 **먼저** 통지해, pyte 가
        # 좁아지기 전에 SIGWINCH 로 좁은-폭 리페인트가 시작되게 한다(폭-불일치 윈도우
        # 최소화 — Windows ConPTY set_winsize 지연 대비). 넓힐 때는 pyte 를 먼저 키워도
        # wrap 이 안 생기므로 기존 순서(화면 먼저)를 유지한다. 어느 쪽이든 _BCEMixin 의
        # autowrap 가드가 남은 전환 윈도우의 cascade 를 truncate 로 흡수한다.
        shrink_w = cols < self.cols
        self.cols, self.rows = cols, rows
        if shrink_w:
            self._notify_winsize(cols, rows)
        # ★ 자식이 아직 한 바이트도 안 보냈으면 가드를 걸지 않는다(pytmux-418).
        #   split_pane 이 만드는 것이 정확히 그 자리다 — 셸을 띄우자마자 80→39 로
        #   좁히면, 0.4초 안에 도착한 **첫 배너**가 가드에 걸려 마지막 칸에 겹쳐
        #   쓰였다(실측: 43자 배너가 `…10.0.26200.]` 로 남고 `9168]` 이 사라진다).
        #   셸은 리페인트를 안 하므로 그 글자는 영영 안 돌아온다.
        # 다시 칠하지 않는 호스트(번들 ConPTY)는 제 버퍼를 다시 접고 아무것도 안 보낸다 — 우리도
        # 같게 접어야 그 뒤 호스트가 쓰는 자리가 맞는다(pytmux-1069 · `_reflow`). 그 호스트에는
        # 가드도 안 건다: 호스트는 줄인 직후 쿡드 리드 줄을 **새 폭에서 줄바꿈에 기대어** 다시
        # 그린다(실측 `CSI 16;15H ESC[J CSI 16;15H echo BBBBBBBBBBX` · 28열) — 가드가 그 줄바꿈을
        # 끝 칸 덮어쓰기로 바꿔 글자를 잃게 했다. 호스트 버퍼와 같게 줄바꿈하는 것이 맞다.
        # 시스템 conhost 도 제 버퍼를 다시 접는 호스트다(pytmux-1075 · `_host_reflows`).
        reflow = self._host_reflows()
        guard = self._child_wrote and not reflow
        self._main.resize(rows, cols, wrap_guard=guard, reflow=reflow)
        self._sync_dropped_rows()        # 높이가 줄면 윗줄이 스크롤백으로 넘어간다
        if self._alt is not None:
            self._alt.resize(rows, cols, wrap_guard=guard)
        if not shrink_w:
            self._notify_winsize(cols, rows)
        self.dirty = True

    def _history_len(self) -> int:
        h = getattr(self.screen, "history", None)
        return len(h.top) if h is not None else 0

    def scroll_by(self, delta: int) -> None:
        self.scroll = max(0, min(self.scroll + delta, self._history_len()))
        self.dirty = True

    def scroll_to(self, where: str) -> None:
        self.scroll = self._history_len() if where == "top" else 0
        self.dirty = True

    def extract_range(self, y0: int, x0: int, y1: int, x1: int) -> str:
        """**절대 행 인덱스** 범위의 텍스트를 뽑는다(스크롤백 + 현재 화면).

        마우스 선택이 한 화면을 넘을 수 있게 하려면 추출을 서버가 해야 한다 — 클라는
        현재 뷰포트 셀만 갖고 있어서 화면 밖 줄을 만들 수 없다. 좌표계는 `_last_top`
        (=render 가 클라에 실어 보낸 뷰포트 첫 행)과 같은 절대 인덱스이고, 범위는
        (y0,x0)..(y1,x1) 포함이다(뒤바뀌어 오면 정렬한다).

        규칙은 클라의 화면 내 추출(`MultiplexerView._extract_selection`)과 같게 맞춘다:
        중간 줄은 폭 전체, 각 줄은 rstrip, 단 **soft-wrap 연속원**(다음 줄과 이어진
        줄)은 rstrip·개행 없이 다음 줄에 붙인다. wrap 판정도 render 와 같은 신호를
        쓴다(줄의 `wrapped` 태그 + 마지막 칸이 아직 꽉 참 — 지워져서 더는 wrap 이
        아닌 stale 태그를 배제). 칸→문자 변환도 클라와 같은 `line_text` 규칙이다
        (와이드 글자 stub 은 건너뛴다 — 공백으로 접으면 한글마다 공백이 낀다).

        범위를 벗어난 인덱스는 조용히 클램프한다(스크롤백이 밀려 y0 가 사라졌을 수
        있다 — 선택 중 출력이 계속되면 정상적으로 일어나는 일이다).
        """
        screen = self.screen
        cols = screen.columns
        h = getattr(screen, "history", None)
        top = h.top if h is not None else ()
        hl = len(top)
        total = hl + screen.lines
        if not total:
            return ""
        if (y0, x0) > (y1, x1):
            y0, x0, y1, x1 = y1, x1, y0, x0
        y0 = max(0, min(total - 1, y0))
        y1 = max(0, min(total - 1, y1))
        stop = min(y1 + 1, hl)
        # 짧은 범위는 deque 양 끝에서 바로 집고 긴 선택은 한 번만 순회한다.
        if stop - y0 <= 48:
            history_rows = (top[i] for i in range(y0, stop))
        else:
            history_rows = islice(top, y0, stop)
        visible = (screen.buffer[i - hl] for i in range(max(hl, y0), y1 + 1))
        cl = cols - 1
        parts = []
        for y, line in enumerate(chain(history_rows, visible), y0):
            sx = x0 if y == y0 else 0
            ex = x1 if y == y1 else cl
            sx = max(0, min(cl, sx))
            ex = max(0, min(cl, ex))
            text = line_text(line, sx, ex)
            wrapped = (y < y1 and getattr(line, "wrapped", False)
                       and line[cl].data != " ")
            if wrapped:
                parts.append(text)          # 다음 줄과 한 줄로(개행·rstrip 없음)
            else:
                parts.append(text.rstrip())
                if y < y1:
                    parts.append("\n")
        return "".join(parts)

    def search_rx(self):
        """강조에 쓸 현재 검색어의 정규식 — **검색 위치가 살아 있을 때만**(없거나 잘못된 식이면 None).

        ⛔ `search_query` 는 셸이 새로 뜰 때까지 안 지워진다. 그것만 보면 검색을 끝내고 라이브로
        돌아온 뒤에도 노란 강조가 화면에 남는다. 라이브 복귀(`Server._reset_view`)·대체 화면
        전환·스크롤백 비우기는 `_match_abs` 를 지우므로 그것을 «검색 중» 의 신호로 쓴다."""
        q = self.search_query
        if not q or self._match_abs is None:
            return None
        return compile_search(q)[0]

    def _serialize_row(self, line, cols):
        """한 줄(line)을 [text, style] 런(run) 목록으로 직렬화한다(매치 하이라이트
        제외). render 의 빠른 경로/전체 경로가 공유한다(#8).

        kitty 유니코드 플레이스홀더(pytmux-793 후속): 살아 있는 가상 배치로 풀리는 칸은
        **빈칸**으로 보낸다 — 그 자리는 그림이 서므로(``gfx_wire``) 사설 영역 글리프가 투명 그림·
        ``z<0`` 그림 아래로 비치면 안 된다. 바탕은 지킨다(``_ph_blank_key``)."""
        eng = self.gfx
        blanks = (eng.placeholder_blanks(self.alt_active, line, cols)
                  if eng is not None else None)
        if not blanks:
            return _serialize_cells(line, cols)
        segs = []
        cur_text = []
        cur_key = None
        for x in range(cols):
            ch = line[x]
            data = ch.data
            if data == "":
                # 와이드 문자(이모지·CJK)의 연속 셀: 보내지 않는다(클라이언트가
                # 문자 폭만큼 칸을 차지). 공백으로 바꾸면 한 칸씩 밀린다.
                continue
            if not data:
                data = " "
            if x in blanks:
                data = " "
                key = _ph_blank_key(ch)
            else:
                key = _cell_style_key(ch)
            if key != cur_key:
                if cur_text:
                    segs.append(["".join(cur_text), _key_to_style(cur_key)])
                cur_text = [data]
                cur_key = key
            else:
                cur_text.append(data)
        if cur_text:
            segs.append(["".join(cur_text), _key_to_style(cur_key)])
        return _boost_claude_prompt_bar(_fill_flanked_gaps(segs))

    def preview_rows(self, width, height):
        """라이브 화면의 왼쪽 위를 행 런으로 읽는다(최대 160열 × 48행)."""
        screen = self.screen
        cols = min(width, screen.columns, 160)
        lines = min(height, screen.lines, 48)
        blank = [screen.default_char] * cols
        rows = []
        for y in range(lines):
            line = screen.buffer.get(y)
            # 없는 행을 조회해도 버퍼에 행이 생기지 않는다.
            if line is None:
                line = blank
            elif 0 < cols < screen.columns and line[cols].data == "":
                # 오른쪽 끝에서 와이드 문자가 잘리면 첫 셀도 뺀다.
                rows.append(self._serialize_row(line, cols - 1))
                continue
            rows.append(self._serialize_row(line, cols))
        return rows

    def viewport_window(self):
        """지금 **보이는 행**(스크롤 반영)과 그 첫 행의 절대 인덱스 — `(window, start)`.

        ⛔ 상태를 안 바꾼다(`_last_top`·행 캐시·`screen.dirty` 를 안 건드린다). `render` 가
        이것을 부르고, 서버의 Claude footer 클릭존(pytmux-603)도 이것으로 «보이는 행»을
        잰다 — 정본 클라가 받는 행과 같은 창이어야 두 클라의 누르는 자리가 같다."""
        screen = self.screen
        lines = screen.lines
        h = getattr(screen, "history", None)
        if self.scroll == 0:
            # 라이브 뷰(P3): 스크롤백 deque 전체 복사+concat 을 하지 않는다 —
            # 뷰포트 = 화면 버퍼 행 그대로. start(절대 인덱스 기준)는 스크롤백 길이로,
            # len(h.top) 은 O(1) 이라 복사 없이 구한다(검색 매치 절대인덱스 보존).
            return ([screen.buffer[y] for y in range(lines)],
                    len(h.top) if h is not None else 0)
        # 창에 드는 행만 집는다(pytmux-894 ① — 종전엔 스크롤백 전체를 목록으로 복사해 이었다).
        top = h.top if h is not None else ()  # 대체 화면은 스크롤백 없음
        hl = len(top)
        total = hl + lines
        end = total - self.scroll
        start = end - lines
        if start < 0:
            start, end = 0, lines
        window = [top[i] if i < hl else screen.buffer[i - hl] for i in range(start, end)]
        return window, start

    def render(self, with_cursor: bool):
        """현재 뷰포트를 [rows, cursor] 로 직렬화. rows = 행마다 [text, style] 런 목록.

        #8 행 단위 재직렬화: 라이브 뷰(scroll 0)·검색 비활성·캐시 유효(같은 화면
        객체·크기)면 pyte `screen.dirty` 가 표시한 행만 다시 만들고 나머지는 직전
        캐시를 재사용한다(alt 풀리페인트에서 1줄만 바뀌어도 24행 전부 재직렬화하던
        낭비 제거). 스크롤/검색/리사이즈/alt전환/콜드캐시는 전체 경로로 폴백한다."""
        screen = self.screen
        cols, lines = screen.columns, screen.lines
        window, start = self.viewport_window()

        # 자동 줄바꿈(soft-wrap) 연속원 행을 프레임 상대 인덱스로 모은다(복사 시 한 줄
        # 잇기, serverio 가 screen 메시지 "wrap" 으로 클라에 그대로 전달). draw 가
        # 태그한 wrapped 줄 중, **현재 마지막 칸이 비어 있지 않은**(=여전히 꽉 찬) 줄만
        # 내보내 — 줄 끝이 지워지거나 당겨져 더는 wrap 이 아닌 stale 태그를 싸게
        # 무효화한다(빈 칸 default Char.data == " "; 와이드문자 stub 은 "" 라 꽉 참).
        self._last_top = start      # 뷰포트 첫 행의 절대 인덱스(클라 선택 좌표 환산용)
        cl = cols - 1
        self._last_wrap = [i for i, ln in enumerate(window)
                           if getattr(ln, "wrapped", False) and ln[cl].data != " "]
        # ConPTY 보강(휴리스틱): conhost 가 미리 접은 줄엔 wrapped 태그가 없다(위
        # _prewrap_heuristic 주석). 마지막 칸까지 꽉 찬 줄이고, 접힌 경계 양쪽 글자가
        # 둘 다 공백/박스문자(U+2500–259F: Claude 구분선 ─·테두리 │ 등)가 아니면
        # 연속원으로 추가한다 — 정확 신호가 원천 불가한 환경의 근사라 '정확히 폭에
        # 맞는 하드 줄 + 다음 줄이 글자로 시작'이면 드물게 오결합할 수 있다(수용).
        if self._last_wrap:
            self._real_wrap_seen = True
        if self._prewrap_heuristic and not self._real_wrap_seen:
            exact = set(self._last_wrap)
            for i in range(len(window) - 1):
                if i in exact:
                    continue
                ln = window[i]
                last = ln[cl].data
                if last == "":               # 와이드 글자 stub — 실 글자는 앞 칸
                    last = ln[cl - 1].data
                nxt = window[i + 1][0].data
                if (last and last != " " and nxt and nxt != " "
                        and not (0x2500 <= ord(last[0]) < 0x25A0)
                        and not (0x2500 <= ord(nxt[0]) < 0x25A0)):
                    self._last_wrap.append(i)
            if len(self._last_wrap) > len(exact):
                self._last_wrap.sort()

        cursor = None
        if with_cursor and self.scroll == 0 and not screen.cursor.hidden:
            cursor = [screen.cursor.x, screen.cursor.y]

        sdirty = getattr(screen, "dirty", None)
        live = (self.scroll == 0 and self._match_abs is None
                and not self.search_query and len(window) == lines)
        # 플레이스홀더 글리프 숨김(``_serialize_row``)은 셀 밖 상태(가상 배치)에 기댄다 — 그
        # 지문이 바뀌면(``a=d``·그림 해제) 셀이 그대로여도 행을 다시 만든다.
        eng = self.gfx
        cache_key = (cols, lines, id(screen),
                     eng.placeholder_sig(self.alt_active) if eng is not None else ())
        # 화면 전체 스크롤로 «민» 횟수(pytmux-899 · `nativescreen.index`) — 직전 render 이후
        # k 줄 밀렸으면 dirty 아닌 행 y 는 캐시의 y+k 행과 같다.
        shift_now = getattr(screen, "dirty_shift", 0)
        # 빠른 경로: dirty 행만 재직렬화하고 나머지는 캐시 재사용.
        if (live and sdirty is not None and self._row_cache is not None
                and self._row_cache_key == cache_key):
            cache = self._row_cache
            shift = shift_now - getattr(self, "_row_cache_shift", shift_now)
            if not shift:
                rows = list(cache)
                for ry in list(sdirty):
                    if 0 <= ry < lines:
                        rows[ry] = self._serialize_row(window[ry], cols)
            else:
                ser = self._serialize_row
                rows = [ser(window[ry], cols) if (ry in sdirty or ry + shift >= lines)
                        else cache[ry + shift] for ry in range(lines)]
            sdirty.clear()
            self._row_cache = rows
            self._row_cache_shift = shift_now
            return rows, cursor

        # 전체 경로(스크롤/검색/alt전환/리사이즈/콜드캐시).
        rows = []
        search_rx = self.search_rx()
        for ry, line in enumerate(window):
            segs = self._serialize_row(line, cols)
            # 검색 매치 라인 전체 하이라이트
            if self._match_abs is not None and (start + ry) == self._match_abs:
                segs = [[t, {**st, "rv": 1}] for t, st in segs]
            if search_rx is not None and (
                    self._search_rows is None
                    or self._search_rows[0] <= start + ry <= self._search_rows[1]):
                segs = highlight_segs(segs, search_rx)   # 보이는 맞은 곳 전부(pytmux-789)
            rows.append(segs)
        # 뷰포트가 화면보다 짧으면(스크롤 초기) 빈 줄로 채움
        while len(rows) < lines:
            rows.append([[" " * cols, {}]])
        # 다음 빠른 경로용 캐시는 라이브 뷰일 때만 둔다(그 외엔 무효화).
        if live:
            self._row_cache = list(rows)
            self._row_cache_key = cache_key
            self._row_cache_shift = shift_now
        else:
            self._row_cache = None
            self._row_cache_key = None
        if sdirty is not None:
            sdirty.clear()
        return rows, cursor

class Split:
    """내부 노드. 방향(lr/tb)과 비율로 두 자식을 분할."""

    def __init__(self, orient: str, a, b, ratio: float = 0.5):
        self.id = split_counter()
        self.orient = orient   # 'lr' = 좌우, 'tb' = 상하
        self.a = a
        self.b = b
        self.ratio = ratio
        self.rect = (0, 0, 0, 0)
        self.parent: Split | None = None

    def first_pane(self) -> Pane:
        return self.a.first_pane()

    @staticmethod
    def child_rects(orient: str, ratio: float, x, y, w, h):
        """박스 (x,y,w,h) 를 나눈 `(rect_a, rect_b, divider_rect)`.

        자식은 경계 셀을 공유(겹침)한다 — 각 패널이 자기 테두리 박스를 그리므로 경계
        열/행을 양쪽 테두리가 같은 셀로 쓴다(한 변당 최소 MIN). `Window._layout` 과
        **분할 전 새 패널 크기 예측**(servertree.split_pane · pytmux-418)이 이 한 벌을 쓴다
        — 식이 두 벌이면 예측이 어긋나 새 패널이 띄우자마자 또 리사이즈된다."""
        if orient == "lr":
            if w >= MIN_W * 2:
                bx = max(MIN_W, min(w - MIN_W, round((w - 1) * ratio)))
            else:
                bx = max(1, min(w - 1, (w - 1) // 2))
            return ((x, y, bx + 1, h), (x + bx, y, w - bx, h), (x + bx, y, 1, h))
        if h >= MIN_H * 2:
            by = max(MIN_H, min(h - MIN_H, round((h - 1) * ratio)))
        else:
            by = max(1, min(h - 1, (h - 1) // 2))
        return ((x, y, w, by + 1), (x, y + by, w, h - by), (x, y + by, w, 1))


_pid_seq = [0]
_split_seq = [0]
_win_seq = [0]


def pid_counter() -> int:
    _pid_seq[0] += 1
    return _pid_seq[0]


def split_counter() -> int:
    _split_seq[0] += 1
    return _split_seq[0]


def window_counter() -> int:
    """탭(Tab)에 부여할 안정 window id(단조 증가). 위치값 index 와 달리 재할당되지
    않아 원격 detached_windows 키잉 등 '이 탭'을 계속 가리켜야 할 때 쓴다(M-1)."""
    _win_seq[0] += 1
    return _win_seq[0]


class Window:
    """탭에 종속된 단일 윈도우: 패널 집합(분할 트리)을 보유하는 렌더 영역.

    상위 컨테이너는 :class:`Tab` 이며(탭 1개 = 윈도우 1개), 탭이 이름/인덱스 등
    전환 단위 정보를 갖는다. 윈도우는 패널 트리와 줌/동기화/모니터 상태를 갖는다.
    """

    def __init__(self, root: Pane):
        self.root = root
        self._active = root    # 활성 패널(프로퍼티로 last-pane 추적)
        self._last = None      # 직전 활성 패널(prefix ;)
        self.zoomed = False    # 활성 패널 전체화면(prefix z)
        self.layout_idx = 0    # 레이아웃 프리셋 순환 인덱스
        self.sync = False      # 입력 동기화(synchronize-panes)
        self.border_status = False  # 패널 제목 경계선 표시(pane-border-status)
        self.auto_rename = True  # 활성 패널 명령으로 탭 이름 자동 갱신
        # 활동/벨 모니터 플래그(monitor_*/has_*)는 상위 Tab 이 보유한다.
        self._panes_cache = None  # panes() 캐시(§4.6 — 트리 변경 시 invalidate_panes)

    @property
    def active_pane(self):
        return self._active

    @active_pane.setter
    def active_pane(self, pane):
        if pane is not self._active:
            self._last = self._active
        self._active = pane

    def toggle_last_pane(self):
        if self._last is not None and self._last in self.panes():
            self.active_pane = self._last

    def invalidate_panes(self):
        """트리 구조 변경(분할/종료/이동/swap/rotate/프리셋) 직후 호출 — 다음
        panes() 가 재-DFS 하도록 캐시를 버린다(§4.6). 리프 집합 **또는 순서**가
        바뀔 수 있는 모든 트리 수술 뒤에 둬야 한다(swap/rotate 는 집합은 같아도
        순서가 바뀌고, swap_pane 등이 panes() 순서로 이웃을 계산하므로 중요)."""
        self._panes_cache = None

    def panes(self):
        # §4.6: 리프 패널 리스트를 캐시한다(트리는 split/kill/break/join/swap/rotate/
        # preset 때만 바뀌고 그때 invalidate_panes 로 무효화). flush 루프가 프레임마다
        # 여러 번(활성 창 + 전 창) 호출하던 트리 DFS 를 트리 변경 시로 줄인다. 반환
        # 리스트는 read-only 로 다뤄야 한다(호출부는 순회/index 만 — append/remove 금지).
        if self._panes_cache is None:
            out = []
            stack = [self.root]
            while stack:
                n = stack.pop()
                if isinstance(n, Pane):
                    out.append(n)
                else:
                    stack.append(n.a)
                    stack.append(n.b)
            self._panes_cache = out
        return self._panes_cache

    def pane_by_id(self, pid: int):
        for p in self.panes():
            if p.id == pid:
                return p
        return None

    # --- 레이아웃 ---
    def compute_layout(self, x, y, w, h):
        panes, divs = [], []
        if self.zoomed and isinstance(self.active_pane, Pane):
            # 줌: 활성 패널만 전체 영역을 차지하고 분할선/타 패널은 숨김
            self.active_pane.rect = (x, y, w, h)
            panes.append(self.active_pane)
            return panes, divs
        self._layout(self.root, x, y, w, h, panes, divs)
        return panes, divs

    def _layout(self, node, x, y, w, h, panes, divs):
        node.rect = (x, y, w, h)
        if isinstance(node, Pane):
            panes.append(node)
            return
        # 자식은 경계 셀을 공유(겹침)한다 — 식은 Split.child_rects 한 벌(분할 전 예측과 공유).
        ra, rb, (dx, dy, dw, dh) = Split.child_rects(node.orient, node.ratio,
                                                     x, y, w, h)
        divs.append({"split_id": node.id,
                     "orient": "lr" if node.orient == "lr" else "tb",
                     "x": dx, "y": dy, "w": dw, "h": dh,
                     "rect": [x, y, w, h]})
        self._layout(node.a, *ra, panes, divs)
        self._layout(node.b, *rb, panes, divs)

    def split_by_id(self, sid: int):
        stack = [self.root]
        while stack:
            n = stack.pop()
            if isinstance(n, Split):
                if n.id == sid:
                    return n
                stack += [n.a, n.b]
        return None

    # --- 레이아웃 프리셋(select-layout) ---
    @staticmethod
    def _chain(nodes, orient):
        """노드들을 동일 비율의 orient 분할 사슬로 묶는다."""
        node = nodes[-1]
        for i in range(len(nodes) - 2, -1, -1):
            count = len(nodes) - i  # 이 서브트리의 잎/노드 수
            node = Split(orient, nodes[i], node, 1.0 / count)
        return node

    def _fix_parents(self, node, parent):
        node.parent = parent
        if isinstance(node, Split):
            self._fix_parents(node.a, node)
            self._fix_parents(node.b, node)

    def apply_preset(self, preset: str):
        leaves = self.panes()
        if not leaves:
            return
        self.zoomed = False
        self.invalidate_panes()  # 아래에서 self.root 재구성 → panes() 순서 변동
        if preset in ("even-horizontal", "even-h"):
            self.root = self._chain(leaves, "lr")
        elif preset in ("even-vertical", "even-v"):
            self.root = self._chain(leaves, "tb")
        elif preset == "main-vertical":
            main, rest = leaves[0], leaves[1:]
            self.root = (Split("lr", main, self._chain(rest, "tb"), 0.5)
                         if rest else main)
        elif preset == "main-horizontal":
            main, rest = leaves[0], leaves[1:]
            self.root = (Split("tb", main, self._chain(rest, "lr"), 0.5)
                         if rest else main)
        elif preset == "tiled":
            n = len(leaves)
            cols = int(n ** 0.5)
            if cols * cols < n:
                cols += 1
            rows = [leaves[i:i + cols] for i in range(0, n, cols)]
            row_nodes = [self._chain(r, "lr") for r in rows]
            self.root = self._chain(row_nodes, "tb")
        else:
            return
        self._fix_parents(self.root, None)


class Tab:
    """최상위 전환 단위. 정확히 하나의 :class:`Window` 를 종속으로 가진다.

    이름/인덱스(상태표시줄 탭)와 출력 활동/벨 표시를 보유한다. 새 탭을 만들면
    새 윈도우(단일 패널)가 생기고 이를 패널로 분할한다.
    """

    def __init__(self, index: int, name: str, window: "Window"):
        self.index = index
        # 안정 window id(단조 증가, 생성 시 1회 부여·이후 불변). `index` 는 _reindex 가
        # 탭 kill/move 마다 위치로 재할당하는 **위치값**이라 안정 식별자로 못 쓴다
        # (serverpersist 복원 주석도 명시). 원격 페더레이션의 단일-탭 분리
        # (serverremote.detached_windows)가 상류 탭 close/reorder 로도 안 어긋나게
        # 이 wid 로 키잉한다(코드검수 2026-07-10 M-1). 프로세스 수명 내 재사용 없음.
        self.wid = window_counter()
        self.name = name
        self.window = window
        self.has_activity = False
        self.has_bell = False
        self.has_claude_done = False   # 비활성 탭 Claude 작업 완료(busy→idle) 알림
        self.monitor_activity = False
        self.monitor_bell = True
        self.monitor_claude = True
        # 탭 고정(핀, 항목7): True 면 탭바 오른쪽 구역(항상 보임)에 모이고 실수 닫기에
        # 확인 한 단계가 붙는다. Session.tabs 불변식 "비고정 먼저, 고정 나중"을
        # servertree._normalize_pins 가 강제한다. 영속(재시작·세션유지) 양 경로 직렬화.
        self.pinned = False


class Session:
    def __init__(self, name: str, root: Pane):
        self.name = name
        self.created_at = time.time()
        self.tabs = [Tab(0, "win", Window(root))]
        self.active_index = 0
        self.last_index = 0    # 직전 활성 탭(prefix l)
        # 라이브 PTY 팝업(display-popup): 트리에 속하지 않는 떠 있는 PTY 패널 1개.
        # None 이면 닫힌 상태. 열리면 {"pane", "title", "want_w", "want_h"} 를 담고,
        # 표시 geometry 는 매 레이아웃 계산 때 세션 크기에 맞춰 중앙 정렬로 산출한다.
        self.popup = None

    @classmethod
    def restored(cls, name: str, tabs: list, active_index: int = 0,
                 last_index: int = 0) -> "Session":
        """직렬화 복원용 생성자(__init__ 우회). 복원 경로(restore_layout·
        restore_resume_state)는 tabs 를 따로 만들어 넘기므로 __init__ 의 시그니처
        (root 1개)와 안 맞아 `__new__` 로 만든다 — 그때 __init__ 이 세팅하는 **휘발성
        속성을 빠짐없이 채워** 복원 세션이 새 세션과 동일한 속성 집합을 갖게 한다.
        과거 popup 누락이 모든 attach 를 깨뜨렸다(§10): _popup_layout 의 sess.popup
        에서 AttributeError → _send_full 실패 → 화면 일부만 그려진 채 끊김/브릭. 앞으로
        Session 에 휘발성 속성을 추가하면 **여기도 함께** 갱신할 것."""
        self = cls.__new__(cls)
        self.name = name
        self.created_at = time.time()
        self.tabs = tabs
        self.active_index = active_index
        self.last_index = last_index
        self.popup = None
        return self

    def tab_by_wid(self, wid: int) -> Tab | None:
        return next((tab for tab in self.tabs if tab.wid == wid), None)

    @property
    def active_tab(self) -> Tab | None:
        if not self.tabs:
            return None
        self.active_index = max(0, min(self.active_index, len(self.tabs) - 1))
        return self.tabs[self.active_index]

    @property
    def active_window(self) -> Window | None:
        t = self.active_tab
        return t.window if t else None


class ClientConn:
    def __init__(self, writer: asyncio.StreamWriter):
        self.writer = writer
        self.session: Session | None = None
        self.cols = 80
        self.rows = 24
        # H-1: 이 클라 writer 로의 다중-프레임 송신(_send_full·flush write_frames)을
        # 직렬화해, 두 송신의 await(drain) 사이로 다른 송신 프레임이 끼어들어 stale
        # full 스냅샷이 newer delta 를 덮는 프레임 순서 역전을 막는다.
        self.write_lock = asyncio.Lock()
        # §1.7 페더레이션: 이 클라가 보는 원격 링크 이름(None=로컬). 설정 중엔 화면/
        # 레이아웃이 업스트림에서 전달되고 입력/스크롤/리사이즈가 릴레이된다(serverremote).
        self.remote_view: str | None = None
        # 탭 호버 미리보기는 연결마다 하나만 구독한다.
        self.preview_wid: int | None = None
        self._preview_last_at = 0.0
        self._preview_last_sig = None
        # 클라가 hello 로 광고한 능력 집합(§10-11 P4). 광고한 것만 보낸다 — 이걸 안
        # 보내는 기존 클라에는 새 메시지가 한 바이트도 가지 않는다.
        self.caps: set = set()
        # 패널별 접힌 블록의 원본 행 범위(양끝 포함). 연결이 끊기면 함께 사라진다.
        self.fold: dict[int, list[tuple[int, int]]] = {}
        self.fold_scroll: dict[int, int] = {}  # 라이브에서 위로 이동한 표시 행 수
        # B2 행 단위 델타: 이 클라에 마지막으로 보낸 패널별 rows 스냅샷
        # {pane_id -> rows}. 다음 프레임에 바뀐 행만 screen-delta 로 보낸다(클라마다
        # 자기 상태 기준이라 다중 클라·신규 attach 도 정합 — seq/resync 불필요).
        self._sent_rows: dict[int, list] = {}
        # kitty 그래픽 와이어(pytmux-793 S2 · caps `img` 클라만): 패널별로 마지막에 보낸 배치
        # 목록(바뀌었을 때만 `img-place`)과 이미 메타를 알린 그림 해시(`img-put` 한 번).
        self._img_place: dict[int, list] = {}
        self._img_announced: set = set()
        # 이 클라가 hello/resize 의 ``cw``·``ch`` 로 알린 셀 픽셀 크기(장치 픽셀 · pytmux-793 S2).
        # None = 안 알렸다(정본 TUI). 세션의 기준 값은 ``serverio._session_cell_px`` 가 고른다.
        self.cell_px: tuple | None = None
        # 死-클라 회수(_liveness_loop)용. last_seen = 이 클라에서 마지막 메시지를
        # 받은 monotonic 시각(매 수신마다 갱신; 0=아직 없음). ever_pinged = ping 을
        # 한 번이라도 보낸 적 있나(=ping 켜진 클라) — ping 끈 클라는 무응답이어도
        # 회수 대상에서 제외해 오탐을 막는다.
        self.last_seen: float = 0.0
        self.ever_pinged: bool = False
        # 플러그인 **화면 상태**(설계 Tier C · P5). `{플러그인 화면 id -> dict}`.
        #
        # 왜 클라마다인가: `ncd` 의 지금 디렉터리와 펼친 트리 같은 것은 그 사람이
        # 보고 있는 판의 상태다. 서버 전역에 두면 두 클라가 같은 화면을 열었을 때 서로의
        # 커서를 옮긴다. 수명도 여기 매달아야 맞다 — **연결이 끊기면 함께 사라진다**
        # (서버가 떠난 클라의 판 상태를 영영 들고 있을 이유가 없다).
        # P3 이 같은 자리에 `"overlays"` 를 얹는다: `{플러그인 이름 -> {패널 id}}`.
        # 시계가 어느 패널에 떠 있는지도 "그 사람이 보고 있는 판"의 것이라 수명이 같다.
        self.plugin_state: dict = {}
        # 마지막으로 이 클라에 셀 기여(`plugin_cells`)를 보낸 monotonic 시각.
        # 0 = "다음 프레임에 무조건 보낸다"(오버레이를 켜거나 끈 직후 · 첫 프레임).
        self._cells_at: float = 0.0
        # 직전에 보낸 셀 기여 프레임의 내용 — **같으면 다시 안 보낸다**. 시계는 1초에
        # 한 번만 달라지는데 레이아웃이 바뀔 때마다 다시 만들므로, 이 비교가 없으면
        # 같은 그림이 30Hz 로 흘러간다.
        self._cells_last: tuple = ()
        # 직전에 만든 오버레이 기여(런·딤). **클릭존만 움직인 프레임**에도 프레임 하나는
        # 온전해야 해서 들고 있는다 — 클릭존은 패널 내용에서 나와 1초 주기를 못 기다리는데
        # (그 사이 누른 자리가 낡는다) 런까지 매 틱 다시 만들면 시계를 30Hz 로 다시
        # 그리게 된다. 그래서 런은 종전 주기로 만들고 여기서 꺼내 쓴다.
        self._cells_runs: list = []
        self._cells_dim: list = []
        # 같은 주기로 만든 **네이티브 상태**(Tier D 탈출구 · pytmux-458).
        # 「이 오버레이는 내가 그린다」고 광고한 클라에만 채워진다 — 광고 안 한 클라는
        # 늘 비어 있고, 그래서 그 클라의 프레임에는 `native` 칸이 아예 안 붙는다.
        self._cells_native: dict = {}
        # 그 런·딤을 만들 때의 **기하**(패널 사각형·활성 패널·격자 크기 —
        # `_cells_shape_key`). 지금 기하가 이것과 다르면 1초 주기를 안 기다리고 다시
        # 만든다: 런의 자리가 여기서 나오므로, 안 그러면 창을 키운 뒤 최대 1초 동안
        # 새 격자 위에 **옛 폭으로 잰 배지**가 얹힌다(pytmux-164).
        self._cells_shape: tuple | None = None
        # window-size=latest 용: 이 클라에서 마지막 **사용자 조작**(키 입력·붙여넣기·
        # 마우스·스크롤·리사이즈)이 온 monotonic 시각(0=아직 없음). _session_size 가
        # latest 모드에서 이 값이 가장 큰(가장 최근 조작된) 클라의 크기를 세션 공유
        # 크기로 쓴다. last_seen(ping 포함 아무 메시지나) 과 달리 사용자 조작만 센다 —
        # keepalive ping 만 오는 유휴 클라가 '최근 조작'으로 오인돼 크기를 뺏지 않게.
        self.last_active: float = 0.0
        # 이 클라(창·단말)가 지금 포커스를 갖고 있나(pytmux-421). 클라가 `focus` 프레임으로
        # 알린다. **기본이 True** 인 이유: 안 알리는 구클라를 「영원히 포커스 없음」으로
        # 두면, 그 클라만 붙어 있는 패널의 앱이 계속 blur 상태로 굴러 그림이 틀린다 —
        # 모르면 종전과 같이 구는 편이 안전하다.
        self.has_focus: bool = True
        # window-size=focused 용(pytmux-671): 이 클라가 마지막으로 포커스를 **얻은**
        # monotonic 시각(0=아직 없음). 잃은 것은 안 센다 — `_session_size` 가 last_active 와
        # 둘 중 늦은 쪽을 그 클라의 「격자를 청한 때」로 쓴다.
        self.focus_at: float = 0.0

