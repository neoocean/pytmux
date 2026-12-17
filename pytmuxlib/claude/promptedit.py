"""Claude 프롬프트 직접 편집 — M2(pytmux-855): 선택 **삭제 · 대체 · 잘라내기**를 «양끝 셀 검증» 폐루프로,
어긋나면 복구 사다리, 그래도 안 되면 작성창 초안 착지, 연속 실패면 그 패널의 선택 흉내를 스스로 끈다.

M1(`promptsel.py` · pytmux-853)이 고른 선택(앵커 + 자식의 실커서)을 받아 자식(Claude Code)의 입력칸에서
**실제로 지운다**. 근거 = 트래커 문서 `pytmux/claude-prompt-inline-edit-feasibility-2026-12-09` §4.2 ③ ·
§5.3 · §5.6 M2 · §5.7 (나)(다)(라), 실측 = `pytmux/claude-prompt-edit-keys-measurement-2026-12-09`.

# 왜 «개수» 가 아니라 «셀» 인가 (§4.2 ③)

2026-06-19 의 A안 비권장 근거는 «선택 범위를 정확히 N 자 지우기를 키 합성으로 재현하기 어렵다» 였다. 긁기는
다른 줄의 줄 끝 공백을 잃고(`claude_input_map` 머리말), 합성 Backspace 묶음을 자식이 어떻게 소화할지 모른다.
그래서 **N 을 믿지 않는다**: 선택의 왼쪽 끝 L 은 편집되지 않는 쪽이라 L 의 셀은 지우는 내내 안 움직인다.
종료 조건은 「Backspace 를 N 번 보냈다」가 아니라 **「하드웨어 커서가 L 의 셀에 닿았다」** 이고, 닿은 뒤
**다시 긁은 글**이 `before[:L] + before[R:]` 와 같은지 본다(줄 끝 공백 차이는 허용).

# 삭제 차례 (§5.3)

1. 선택의 L·R 을 원 인덱스와 **셀**로 확정한다(앵커·머리는 M1 의 확장 인덱스(pytmux-878) — `_Norm` 으로 다리 놓는다).
2. 실커서가 L 이면(왼쪽으로 고른 경우) `→` × (R−L) 로 R 에 세우고 **커서 셀 == R 셀** 을 확인한다(편집이
   아니라 R 의 셀도 그대로다). 못 맞추면 남은 만큼 다시(`RETRY_MAX` 바퀴) — 끝내 못 서면 **아무것도 안 지우고**
   멈춘다(실패로 센다).
3. `Backspace` × (추정 − `BULK_MARGIN`) 한 묶음 → 정착 → 남은 거리(지금 긁은 커서 인덱스 − L)를
   `SMALL_MAX` 이하 작은 묶음으로 커서 셀이 L 셀에 닿을 때까지. 커서가 L 을 **지나치면**(셀이 L 보다 앞)
   곧바로 검증으로 간다(어긋남).
4. 재긁기 글 == 기대 글 → 성공.

☠ 실측이 정한 금지(그대로 따른다): `Ctrl+E` 는 **현재 줄 끝**뿐이다 · `Shift+↑/↓` 는 effort 를 바꾼다 ·
↑↓ 는 안 보낸다 · 커서는 하드웨어 커서다(역상 셀 폴백 없음). 이 엔진이 자식에 쓰는 바이트는 `→`(`ESC[C`) ·
`←`(`ESC[D`) · `DEL`(0x7f) · bracketed paste · 통째 대체(`promptreplace.clear_bytes` = End·Ctrl+U·DEL)뿐이다.

# 검증이 어긋났을 때 — 복구 사다리

① 차이가 «커서 자리의 한 덩어리 결손» 이면 그 조각을 `paste` 로 되넣는다(`chunk`) — 「한 글자 더 지움」의 꼴.
② 아니면 **통째 대체**(pytmux-854 의 공용 연산 `promptreplace.clear_stages` + paste) 로 기대 글을 세우고
   `←` 로 커서를 L 에 되돌린다(`whole`) — 대체할 글이 L 에 들어가야 하므로. ★ 비우기는 **단계마다 정착을
   기다려** 보낸다(pytmux-861 결함 A · 실측: 비우기 + 붙여넣기를 한 쓰기로 보내면 66 바이트부터 실 Claude 가 앞
   3글자를 남겼다 — `fixfix teh bug in parser`). 상자가 비면(안내 글자 `Try "…"` 포함) 남은 단계를 건너뛰고
   붙인다 · 커서가 이미 버퍼 끝이면 End 단계를 건너뛴다 · 단계를 다 보냈는데 안 비었으면 남은 글로 한 바퀴 더.
   ★ 편집 전 긁기에 **모호한 자름**(`InputMap.ambig` — 숨은 공백일 수도 있는 자리 · pytmux-950)이 있으면 ②를
   건너뛰고 ③ 으로 간다: 기대 글은 긁기가 지은 글이라 그 자리의 공백 하나가 빠져 있을 수 있고, 통째 대체는 그
   읽기를 프롬프트에 굽는다(실측: 205자 낱말 + ` next` 편집 뒤 `…xxxnext` · 알림 없는 recovered). 그 대신 검증이
   그 자리만 너그럽다 — 편집 뒤 화면이 거기 공백을 보이면 원래 있던 숨은 공백이다(`fold_align` 의 `"?"`). 그런
   글은 되돌리기 기준으로도 안 잡는다(되돌리기도 통째 대체다).
③ 화면을 못 믿게 됐거나(lossy · 못 읽음이 `LOST_MAX` 넘게) ②도 기한 안에 안 맞으면 **멈춘다**: 기대 글을
   요청 클라의 작성창 초안에 넣고 「직접 편집이 어긋났습니다 — esc Ins 로 이어서 고치세요」(`draft`).
   ★ 게이트에 세운 입력은 **자식에 안 보내고 버린다**(pytmux-949) — ③ 은 커서가 L 에 있다는 보장이 없는
   상태라 방출하면 사용자의 글자가 엉뚱한 자리에 박혔다(실측: 통째 대체가 남긴 글 끝 `…veniamQQ `). 그
   타자는 대신 초안의 L 자리에 **전부** 든다: 초안 = 기대 글[:L] + 게이트의 글(대체를 연 글자부터 · 그 뒤
   친 글자 · 붙여넣기 — Backspace 는 앞 글자를 지우고 화살표·Enter 는 버린다 · :func:`held_text`) +
   기대 글[L:]. 되돌리기(`undo`)는 L 이 없어 종전대로 방출한다.
④ 한 패널에서 **연속 2회**(`FAILS_TO_DISABLE`) 어긋나면 그 패널의 선택 흉내를 끈다(알림 1회) — 키 번역
   (pytmux-851)은 그대로다. «어긋남» = 첫 검증이 기대와 달랐다(①로 고쳐졌어도 센다 — 실 Claude 의 버전 표류를
   알리는 신호다) · 시작을 못 했다 · ③. 성공 하나가 셈을 0 으로 되돌린다. 「작은 묶음을 더 보냈다」(`extra`
   — 한 글자 덜 지움의 꼴)는 폐루프가 제 일을 한 것이라 실패가 아니다.
   ★ 끈 것은 **영구가 아니다**(pytmux-861 결함 F · :func:`rearm_if_due`) — 회로 차단기다. ⓐ 그 패널의
   Claude 세션이 바뀌면(재시작 · `/clear` — `_claude_session_id`) 곧바로 다시 켠다: 어긋남의 원인(버전 표류 ·
   그 대화의 화면 꼴)이 걷혔을 수 있다. ⓑ 같은 세션이어도 `OFF_COOLDOWN` 이 지나면 **반쯤 켠다** — 셈을
   `FAILS_TO_DISABLE - 1` 로 두고 켜서, 한 번 더 어긋나면 곧바로 다시 끄고(알림 1회) 성공하면 셈이 0 이다.
   종전에는 패널이 사는 동안 영구라 일시적 어긋남 두 번(큰 붙여넣기 중 · 다른 결함)이 그 패널의 기능을
   끝까지 앗았다. 판정은 서버 한 자리(`promptsel.server_view` 가 차단 사유를 고르기 직전)라 두 클라가 같다.

# 대체 · 입력 게이트

대체(선택 중 글자 · 한글은 확정 글자만 오므로 «첫 확정 글자 = 대체 시작» )는 삭제를 먼저 하고, 그동안 그
패널로 가는 **모든 입력**(어느 클라든 · 키 · 붙여넣기)을 서버 **입력 게이트**에 세워 두었다가 검증이 끝나면
**온 차례 그대로** 방출한다(`serverio._handle_input` · `servercmd._cmd_paste` 의 훅). 대체를 연 글자 자체도
게이트의 첫 줄이다. 단 ③ 초안 착지로 끝나면 방출하지 않고 그 글을 초안에 넣는다(위 ③ ★ · pytmux-949).
첫 입력이 선 지 `GATE_CAP` 초가 지나도 R 에 못 서면 Backspace 를 보내지 않고 입력을 방출하며 «검증 못 함» 을
알린다. Backspace 를 보낸 뒤에는 이미 글이 바뀌었을 수 있으므로 `EDIT_DEADLINE` 까지 검증·복구하고 입력을
방출한다. 끝내 검증하지 못하면 ③ 으로 간다(pytmux-956).

⚠ 상한값: R 에 서는 데에도 flush 틱(약 33ms) 두셋과 자식의 그리기 지연이 들어가므로 `GATE_CAP` 은 0.4초로
둔다. 실 Claude 에서의 체감은 수동 매트릭스(pytmux-861) 몫이다.

# 되돌리기

Claude 의 실행 취소(`Ctrl+_`)는 합성 Backspace 묶음을 몇 단계로 쪼갤지 통제할 수 없다(실측 §2.3). 그래서
pytmux 가 «직전 직접 편집 되돌리기» 를 **편집 전 글로 통째 대체**해 준다(`undo`). 되돌릴 수 있는 동안(편집이
끝나 정착한 글 그대로일 때)만 layout 패널 칸 `pundo` 가 서고, 그때 `Ctrl+Z` 가 이 연산이다(칸이 없으면 Ctrl+Z
는 종전 길 — 바이트가 옛 동작과 같다). 글이 한 글자라도 바뀌면 기록은 사라진다(되돌리기가 그 뒤에 친 것을
말없이 지우지 않게).

# 정확 채널(pytmux-857)을 안 쓴 까닭

`claude-edit-exact on` 패널이면 Ctrl+G 도우미로 검증·복구를 할 수도 있다(선택 사항). 이 단계는 **쓰지 않는다**:
매 편집마다 빈 화면 한 번(실측 §5)이 끼고, 도우미 왕복(수십~수백 ms)이 입력 게이트를 붙잡으며, 기본 off 라
대부분의 패널에는 없다. 화면 긁기로 못 잴 사각(다른 줄 줄 끝 공백 하나 차이)은 남는다 — 그 자리는 작성창
(esc Ins)이 정확 채널로 메운다.

# 순수 엔진 — `step(state, event) -> (state, actions)`

사건: `("start", op, Sel, View, now, extra)` · `("screen", View, now)` · `("hold", now)`(게이트가 첫 입력을
세웠다). 행동: `("send", bytes)` · `("paste", 글)` · `("psel", ())` · `("copy", 글)` · `("release",)`(게이트
방출) · `("drop",)`(게이트를 보내지 않고 닫기 — ③) · `("draft", 글, (L 오프셋, 여는 글자))` · `("notice", 사유)` · `("done", 분기, 실패?)` · `("pass",)`(거절 — 클라가 실어 온 종전
바이트를 그대로). 분기 표식(`branch`): `bulk` · `extra` · `chunk` · `whole` · `draft` · `unverified` · `abort` ·
`undo`.

# 실측(pytmux-861 매트릭스 · 코멘트 251401)이 고친 판정

- 빈 결과(B): 지운 결과가 빈 프롬프트면 Claude 가 안내 글자 `Try "…"` 를 그리고 긁기는 그것을 글로 읽는다 —
  기대 글이 비고 커서가 0 이면 `promptreplace.is_empty_box` 로 «빈 칸» 을 본다(첫 검증 · 통째 대체 둘 다).
  종전에는 통째 대체에만 예외가 있어 결과가 맞는 «전체 선택 후 지우기» 가 늘 실패 1회로 셌다.
- 박스 이동(C): fullscreen 입력박스는 화면 아래에 붙어 있어 논리 줄이 줄면 박스가 그만큼 **아래로** 내려온다 —
  L 의 셀은 시작 때 잡은 셀이 아니라 «글 첫 셀의 행이 움직인 만큼» 옮긴 셀이다(`_lcell_now`). 종전에는 그
  셀 비교가 거짓이라 정확히 지운 여러 줄 삭제가 복구로 갔다.

⚠ 못 잰 것: 실 Claude 의 버전 표류(런타임 방어선은 ④ 자가 차단 · 확인은 수동 매트릭스 pytmux-861) · 다른 줄 줄 끝
공백 하나 차이(긁기의 사각) · 사용자가 정말 `Try "x"` 만 친 칸(빈 칸 안내 글자와 화면으로는 못 가른다 — 기대 글이 빌
때만 그렇게 읽는다).
"""
from __future__ import annotations

import base64
import re
import time
from dataclasses import dataclass, replace
from typing import Optional

from . import promptsel as ps
from .claude import fold_align, fold_ambig_offsets, fold_offsets, fold_rows_text, same_spot
from .. import promptreplace as pr

_EDIT = ps.SPEC["edit"]
#: 클라 → 서버 action(`servercmd._CMD_TABLE`). 능력 광고에 action 이름으로 실린다 — 클라는
#: `server_knows(ACTION)` 로 묻는다(M1 의 능력 낱말 `prompt_edit` 과 갈라 둔다: 그 낱말은 M1 서버도 광고한다).
ACTION = _EDIT["action"]
#: 서버 → 요청 클라 회신의 `t`(`{"t": REPLY, "pane", "op", "result", "branch", "text"?}`).
REPLY = _EDIT["reply"]
OPS = tuple(_EDIT["ops"])
#: layout 패널 칸 — «되돌릴 수 있다». 없으면 칸이 없다(옛 서버와 바이트 동일).
UNDO_FIELD = _EDIT["undo_field"]

BULK_MARGIN = 2        # 첫 묶음 = 추정 − 이만큼(넘쳐 지나치지 않게)
SMALL_MAX = 4          # 남은 거리를 보내는 작은 묶음 상한
STABLE = 0.05          # 커서·글이 이만큼 그대로면 정착
SETTLE_MAX = 0.5       # 보낸 뒤 화면이 이만큼 안 바뀌면 «반응 없음» 으로 보고 다음 판단
EDIT_DEADLINE = 3.0    # 한 편집의 상한 — 넘으면 ③
GATE_CAP = 0.4         # 첫 Backspace 전 게이트 상한(모듈 문서 ⚠)
LOST_MAX = 1.0         # 편집 중 화면을 이만큼 못 읽으면 ③
RETRY_MAX = 8          # R 세우기·L 되돌리기 재송신 바퀴
FAILS_TO_DISABLE = 2   # ④
OFF_COOLDOWN = 300.0   # ④ 반쯤 다시 켜기까지(초 · 결함 F)
UNDO_SETTLE = 0.3      # 편집이 끝난 뒤 이만큼 지나 정착한 글을 «되돌리기 기준» 으로 잡는다

LEFT = ps.MOTION_BYTES["left"]
RIGHT = ps.MOTION_BYTES["right"]
BS = b"\x7f"


@dataclass(frozen=True)
class Ed:
    """패널 하나의 편집 상태. 비어 있으면(`Ed()`) 아무 일도 없다."""
    op: str = ""
    phase: str = ""              # to_r · bs · chunk · whole · to_l · "" (끝)
    before: str = ""             # 편집 전 글(원 인덱스 — 긁은 그대로)
    lo: int = 0                  # L(원 묶음 인덱스)
    hi: int = 0                  # R
    lcell: Optional[tuple] = None
    rcell: Optional[tuple] = None
    lo_off: int = 0              # L 의 글자 오프셋(기대 글 안)
    expected: str = ""
    target: int = 0              # 이 단계의 커서 목표(원 인덱스) — to_r·to_l
    sent: int = 0                # 보낸 Backspace 수
    rounds: int = 0
    branch: tuple = ()
    failed: bool = False
    t0: float = 0.0
    wait: Optional[tuple] = None  # (보낸 시각, 보내기 전 (커서, 글))
    seen: Optional[tuple] = None  # (커서, 글, 처음 본 시각)
    held_since: Optional[float] = None
    lost: Optional[float] = None
    text: str = ""               # 대체를 연 글자(초안에 넣는다)
    row0: Optional[int] = None    # 시작 때 글 첫 셀의 행(박스가 움직인 만큼 L 셀을 옮긴다 · 결함 C)
    stages: tuple = ()           # 통째 대체의 남은 비우기 단계(결함 A · `promptreplace.clear_stages`)
    pasted: bool = False         # 통째 대체가 붙여넣기까지 보냈다(그 뒤로는 검증만)
    xfolds: tuple = ()           # 편집 전 화면의 접힌 자리를 기대 글 좌표로 옮긴 `(오프셋, sep)`(pytmux-942 ·
    #                              모호한 자름은 sep `"?"` — pytmux-950)
    ambig: bool = False          # 편집 전 글에 숨은 공백일 수도 있는 자리가 있다 — 통째 대체 금지(pytmux-950)

    @property
    def busy(self) -> bool:
        return bool(self.phase)


def cluster_offset(clusters, i) -> int:
    return len("".join(clusters[:i]))


def pos_cell(im, p) -> Optional[tuple]:
    """원 위치 p(0…len)의 (행, 열) — 위치 p 는 묶음 p 앞이다(`_Norm.pos_cell` 의 원 인덱스판)."""
    cl, ce = im.clusters, im.cells
    if p < len(cl):
        r, c, _w = ce[p]
        return r, c
    if not cl:
        return None
    r, c, w = ce[-1]
    if cl[-1] == "\n":
        return r + 1, ce[0][1]
    return r, c + w


def same_text(a, b) -> bool:
    """줄 끝 공백 차이는 허용(긁기는 커서 줄 밖의 줄 끝 공백을 잃는다)."""
    return ps.normalized_text(a or "").rstrip("\n") == ps.normalized_text(b or "").rstrip("\n")


def matches(im, expected: str, xfolds=()) -> bool:
    """검증의 비교 — 긁은 글이 기대 글인가. 줄 끝 공백 차이는 **커서 줄 밖에서만** 허용한다: 긁기가 잃는 것은
    커서 줄 밖의 줄 끝 공백뿐이고(`claude_input_map` 머리말) 커서 줄은 되살린다. 커서 줄까지 너그러우면
    «한 칸 더 지움» 이 줄 끝 공백 한 칸일 때 검증을 통과한다(골든 `many_chunk_paste_back` 이 그 모양이다).

    접힌 자리(pytmux-942) — Claude 는 긴 줄을 스스로 접는다. 긁기는 접힘을 공백(또는 빈 이음)으로 읽지만 폭
    가까이 긴 줄 뒤의 진짜 줄바꿈도 같은 그림이라, 기대 글이 그 자리에 개행을 가지면 맞춘 글로 비교한다
    (`fold_align` — 너그러운 곳은 접힌 자리뿐이다)."""
    got = im.text or ""
    if got == expected:
        return True
    off = len("".join(im.clusters[:im.cursor or 0]))
    got, shift = fold_align(im, expected, xfolds)
    if got == expected:
        return True
    a, b = got.split("\n"), (expected or "").split("\n")
    if len(a) != len(b):
        return False
    row = (im.text or "")[:off].count("\n") + shift(off)
    for i, (x, y) in enumerate(zip(a, b)):
        if x != y and (i == row or x.rstrip(" ") != y.rstrip(" ")):
            return False
    return True


autocomplete_open = ps.autocomplete_open


def missing_chunk(cur_text: str, cursor: int, cur_clusters, expected: str) -> Optional[str]:
    """«커서 자리의 한 덩어리 결손» 이면 그 조각(아니면 None). 지금 글 = 기대 글에서 커서 자리의 조각 하나가
    빠진 꼴이어야 한다 — 「한 글자 더 지움」 이 정확히 이것이다."""
    if cursor is None:
        return None
    off = cluster_offset(cur_clusters, cursor)
    head, tail = cur_text[:off], cur_text[off:]
    k = len(expected) - len(cur_text)
    if k <= 0:
        return None
    if expected[:off] == head and expected[off + k:] == tail:
        return expected[off:off + k]
    return None


def fail_count(count: int, failed: bool, unverified: bool = False):
    """④ — (새 셈, 끄나). 성공이 셈을 0 으로 · 검증 못 함은 셈을 그대로 둔다."""
    if unverified:
        return count, False
    if not failed:
        return 0, False
    count += 1
    return count, count >= FAILS_TO_DISABLE


def rearm_if_due(p, now: float) -> bool:
    """④ 회로 차단기 — 끈 패널을 다시 켤 때인가 보고 켠다 → 켰나(pytmux-861 결함 F · 모듈 문서 ④ ★).

    ⓐ 끈 때의 Claude 세션(`_claude_session_id`)과 지금이 다르면 셈 0 으로 켠다.
    ⓑ `OFF_COOLDOWN` 이 지났으면 셈 `FAILS_TO_DISABLE - 1` 로 켠다(한 번 더 어긋나면 곧바로 다시 끈다).
    끈 때가 기록에 없으면(옛 상태) 지금을 끈 때로 적고 기다린다."""
    if not getattr(p, "_psel_off", False):
        return False
    sid = getattr(p, "_claude_session_id", None)
    at = getattr(p, "_psel_off_at", None)
    if at is None:
        p._psel_off_at = (sid, now)
        return False
    off_sid, off_t = at
    if sid != off_sid:
        fails = 0
    elif now - off_t >= OFF_COOLDOWN:
        fails = FAILS_TO_DISABLE - 1
    else:
        return False
    p._psel_off = False
    p._psel_off_at = None
    p._pedit_fails = fails
    noticed = getattr(p, "_psel_noticed", None)
    if isinstance(noticed, set):
        noticed.discard("off")           # 다시 끄면 다시 한 번 알린다
    return True


def draft_text(ed: Ed) -> str:
    return ed.expected[:ed.lo_off] + ed.text + ed.expected[ed.lo_off:]


# ───────────────────────────── 시작 ─────────────────────────────

def _refuse(why):
    return Ed(), [("pass",), ("notice", why)]


def start(op: str, sel, view, now: float, *, text: str = "", undo: Optional[str] = None):
    """연산 하나를 시작한다 → (Ed, 행동). 받을 수 없으면 `("pass",)`(클라의 종전 바이트를 그대로)."""
    im = view.imap
    if op not in OPS:
        return Ed(), []
    if op == "undo":
        if undo is None or not ps._readable(view):
            return Ed(), [("pass",)]
        cur_text = im.text or ""
        ed = Ed(op="undo", phase="whole", before=cur_text, expected=undo, t0=now,
                failed=False, branch=("undo",), stages=tuple(pr.clear_stages(fold_rows_text(im))))
        return _whole_next(ed, im, now, (im.cursor, im.text))
    why = ps.refusal(view)
    if why is not None:
        return _refuse(why)
    if sel is None or sel.anchor is None or sel.head is None:
        return Ed(), [("pass",)]
    sel, nm = ps._sync(sel, im)                  # 확장 좌표(pytmux-878) — 선택이 배운 끝 공백까지
    if nm.text != sel.text:
        return Ed(), [("pass",)]                 # 선택을 놓은 뒤 글이 바뀌었다 — 그 선택은 없다
    head = ps._reread(nm, im.cursor, sel.head)   # 숨은 공백에 선 머리(pytmux-948)
    cur = nm.raw(head)
    lo_n, hi_n = min(sel.anchor, head), max(sel.anchor, head)
    if lo_n == hi_n:
        return Ed(), [("pass",)]                 # 빈 선택 = 그냥 커서 — 키는 평소 뜻
    lo = cur if head == lo_n else nm.raw(lo_n)
    hi = cur if head == hi_n else nm.raw(hi_n)
    if not (0 <= lo < hi <= len(im.clusters)):
        return Ed(), [("pass",)]
    before = "".join(im.clusters)
    cl = list(im.clusters)
    expected = "".join(cl[:lo] + cl[hi:])
    lo_off, hi_off = cluster_offset(cl, lo), cluster_offset(cl, hi)
    amb = fold_ambig_offsets(im)
    xfolds = tuple((o, "?" if o in amb else s) if o < lo_off else (o - (hi_off - lo_off), "?" if o in amb else s)
                   for o, s in sorted(fold_offsets(im).items()) if o < lo_off or o >= hi_off)
    acts = [("psel", ())]
    if op == "cut":
        acts.append(("copy", ps.fold_text(sel, im, nm, lo_n, hi_n)))   # 복사와 같은 글(pytmux-942)
    ed = Ed(op=op, before=before, lo=lo, hi=hi, lcell=pos_cell(im, lo), rcell=pos_cell(im, hi),
            lo_off=lo_off, expected=expected, t0=now, text=text,
            branch=("bulk",), row0=_row0(im), xfolds=xfolds, ambig=bool(amb))
    if cur != hi:
        if cur > hi:
            return Ed(), [("pass",)]
        ed = replace(ed, phase="to_r", target=hi, wait=(now, (im.cursor, im.text)))
        return ed, acts + [("send", RIGHT * (hi - cur))]
    ed, more = _backspace(replace(ed, phase="bs"), hi - lo, now, (im.cursor, im.text), bulk=True)
    return ed, acts + more


def _backspace(ed: Ed, rem: int, now: float, obs, *, bulk=False):
    n = ed.hi - ed.lo
    if bulk:
        k = n - BULK_MARGIN if n > BULK_MARGIN else min(n, SMALL_MAX)
    else:
        k = min(rem, SMALL_MAX)
    k = max(1, k)
    sent = ed.sent + k
    branch = ed.branch
    if sent > n and "extra" not in branch:
        branch = branch + ("extra",)
    return replace(ed, sent=sent, branch=branch, wait=(now, obs), seen=None), [("send", BS * k)]


# ───────────────────────────── 화면 사건 ─────────────────────────────

def _settled(ed: Ed, obs, now: float):
    """보낸 뒤 화면이 «움직였고 `STABLE` 동안 그대로» 이거나 `SETTLE_MAX` 동안 아예 안 움직였나.
    → (정착?, 새 Ed)."""
    seen = ed.seen
    if seen is None or seen[:2] != obs:
        ed = replace(ed, seen=(obs[0], obs[1], now))
        seen = ed.seen
    sent_at, before = ed.wait if ed.wait else (ed.t0, None)
    if obs != before:
        return now - seen[2] >= STABLE, ed
    return now - sent_at >= SETTLE_MAX, ed


def _finish(ed: Ed, ok_branch=None, *, failed=None, unverified=False):
    branch = ed.branch + ((ok_branch,) if ok_branch and ok_branch not in ed.branch else ())
    f = ed.failed if failed is None else failed
    return Ed(), [("release",), ("done", branch, f, unverified)]


def _draft(ed: Ed):
    """③ 초안 착지. 게이트에 세운 입력은 **자식에 안 보내고 버린다**(`drop`) — 커서가 L 에 있다는 보장이
    없는 상태라(통째 대체 뒤 `←` 되돌리기가 기한 안에 안 맞은 갈래 등) 방출하면 사용자의 글자가 엉뚱한
    자리(실측: 글 끝 `…veniamQQ `)에 박힌다(pytmux-949). 대신 그 타자를 초안의 L 자리에 넣는다 —
    `("draft", 글, (L 오프셋, 대체를 연 글자))` 의 셋째 칸이 접착이 게이트의 글로 갈아 끼울 자리다
    (:func:`splice_held`). 되돌리기는 L 이 없어 종전대로 방출한다."""
    branch = ed.branch + ("draft",)
    acts = [("drop",), ("draft", draft_text(ed), (ed.lo_off, ed.text)), ("notice", "drift"),
            ("done", branch, True, False)]
    if ed.op == "undo":
        acts = [("release",), ("notice", "drift"), ("done", branch, True, False)]
    return Ed(), acts


def splice_held(text: str, splice, held: Optional[str]) -> str:
    """초안 글에서 대체를 연 글자 자리를 게이트에 선 타자 **전부**로 갈아 끼운다(pytmux-949).
    `splice` = `(L 오프셋, 대체를 연 글자)` · `held` = 게이트의 글(:func:`held_text`). 게이트가 비었으면(None·"")
    엔진이 아는 글자 그대로다."""
    if not splice or not held:
        return text
    at, opener = splice
    return text[:at] + held + text[at + len(opener or ""):]


def _cursor_cell(view):
    xy = view.cursor_xy
    if xy is None or xy[0] is None:
        return None
    return xy[1], xy[0]


def _recover(ed: Ed, im, now: float):
    """첫 검증이 어긋났다 — ① 조각 되넣기 → ② 통째 대체."""
    ed = replace(ed, failed=True)
    chunk = missing_chunk(im.text or "", im.cursor, im.clusters, ed.expected)
    if chunk is not None and "chunk" not in ed.branch:
        ed = replace(ed, phase="chunk", branch=ed.branch + ("chunk",), wait=(now, (im.cursor, im.text)),
                     seen=None, rounds=0)
        return ed, [("paste", chunk)]
    return _whole(ed, im, now)


def _whole(ed: Ed, im, now: float):
    if "whole" in ed.branch or ed.ambig:
        # ★ 모호한 자름(pytmux-950): 기대 글은 «공백 없음» 으로 지은 것이라 통째 대체가 그 읽기를 프롬프트에
        # 굽는다(실측: 사용자 글의 공백이 말없이 사라졌다 · recovered). 프롬프트를 덮지 않고 초안으로 간다.
        return _draft(ed)
    ed = replace(ed, phase="whole", branch=ed.branch + ("whole",), seen=None, rounds=0, pasted=False,
                 stages=tuple(pr.clear_stages(fold_rows_text(im))))   # 접힌 행도 한 줄로 센다(pytmux-942)
    return _whole_next(ed, im, now, (im.cursor, im.text))


def _cleared(im) -> bool:
    """입력칸이 비었나 — 빈 글, 또는 커서가 0 인 안내 글자 `Try "…"`(결함 B · `promptreplace.is_empty_box`)."""
    text = im.text or ""
    return text == "" or (im.cursor == 0 and pr.is_empty_box(text))


def _whole_next(ed: Ed, im, now: float, obs):
    """통째 대체의 다음 한 걸음(결함 A) — 비우기 단계 하나를 쓰고 정착을 기다린다. 비었으면 남은 단계를
    건너뛰고 붙인다(기대 글이 비면 곧바로 끝 판정). 커서가 이미 버퍼 끝이면 End 단계는 무반응이라 건너뛴다
    (보내면 `SETTLE_MAX` 를 통째로 기다린다)."""
    stages = () if _cleared(im) else ed.stages
    while stages and pr.is_end_stage(stages[0]) and im.cursor is not None \
            and im.cursor >= len(im.clusters):
        stages = stages[1:]
    if stages:
        return replace(ed, stages=stages[1:], wait=(now, obs), seen=None), [("send", stages[0])]
    ed = replace(ed, stages=(), pasted=True, wait=(now, obs), seen=None)
    if ed.expected:
        return ed, [("paste", ed.expected)]
    if _cleared(im):
        return _whole_done(ed, im, now, obs)
    return ed, []


def _whole_done(ed: Ed, im, now: float, obs):
    if ed.op == "undo":
        return _finish(ed, failed=False)
    return _to_l(ed, im, now, obs)


def _row0(im) -> Optional[int]:
    return im.cells[0][0] if im is not None and im.cells else None


def _lcell_now(ed: Ed, im) -> Optional[tuple]:
    """L 의 셀 — 지금 화면 기준(결함 C). L 은 편집되지 않는 쪽이라 **박스 안에서의** 자리는 그대로지만,
    fullscreen 입력박스는 화면 아래에 붙어 있어 논리 줄이 줄면 박스가 통째로 내려온다. 글 첫 셀의 행이
    움직인 만큼 L 의 행을 옮긴다. 글이 비어 첫 셀이 없으면 셀로는 못 잰다(None — 인덱스만 본다)."""
    if ed.lcell is None or ed.row0 is None:
        return ed.lcell
    r0 = _row0(im)
    if r0 is None:
        return None
    return ed.lcell[0] + (r0 - ed.row0), ed.lcell[1]


def _at_l(ed: Ed, im, view) -> bool:
    """커서가 L 에 섰나 — 셀로(하드웨어 커서 == L 의 셀) 그리고 앞 글이 그대로."""
    if not same_spot(im, im.cursor, ed.lo):
        return False
    cell = _cursor_cell(view)
    lcell = _lcell_now(ed, im)
    if lcell is not None and cell is not None and cell != lcell:
        return False
    head = "".join(im.clusters[:ed.lo])
    return head == ed.before[:ed.lo_off] or same_text(head, ed.before[:ed.lo_off])


def _passed_l(ed: Ed, im, view) -> bool:
    """커서가 L 을 지나쳤나(셀이 L 보다 앞 · 또는 앞 글이 바뀌었다)."""
    cell = _cursor_cell(view)
    lcell = _lcell_now(ed, im)
    if lcell is not None and cell is not None and cell < lcell:
        return True
    if im.cursor is not None and im.cursor < ed.lo:
        return True
    head = "".join(im.clusters[:min(ed.lo, len(im.clusters))])
    return not same_text(head, ed.before[:ed.lo_off]) and len(im.clusters) >= ed.lo


def _jumped_past_r(ed: Ed, im) -> bool:
    """지우기 도중 커서가 R 을 넘어 섰나 — Backspace 는 커서를 R 에서 왼쪽으로만 옮기므로 그 너머는 누가
    커서를 옮긴 것이다(pytmux-951). 숨은 공백 위 R(pytmux-948)은 `same_spot` 으로 R 과 같은 자리로 본다."""
    return im.cursor is not None and im.cursor > ed.hi and not same_spot(im, im.cursor, ed.hi)


def on_screen(ed: Ed, view, now: float):
    if not ed.busy:
        return ed, []
    im = view.imap
    if now - ed.t0 > EDIT_DEADLINE:
        if ed.phase == "to_r" and ed.sent == 0:
            return _finish(ed, "abort", failed=True)
        return _draft(ed)
    if ed.phase == "to_r" and ed.held_since is not None and now - ed.held_since > GATE_CAP:
        # 첫 Backspace 전까지만 방출할 수 있다. 보낸 뒤에는 검증·복구하거나 타자를 초안에 담는다.
        return Ed(), [("release",), ("notice", "unverified"),
                      ("done", ed.branch + ("unverified",), False, True)]
    if not ps._readable(view):
        lost = ed.lost if ed.lost is not None else now
        if now - lost > LOST_MAX:
            if ed.phase == "to_r" and ed.sent == 0:
                return _finish(ed, "abort", failed=True)
            return _draft(ed)
        return replace(ed, lost=lost), []
    ed = replace(ed, lost=None)
    obs = (im.cursor, im.text)
    ok, ed = _settled(ed, obs, now)
    if not ok:
        return ed, []
    if ed.phase == "to_r":
        cell = _cursor_cell(view)
        if same_spot(im, im.cursor, ed.hi) and (ed.rcell is None or cell is None or cell == ed.rcell) \
                and same_text(im.text, ed.before):
            return _backspace(replace(ed, phase="bs", rounds=0), ed.hi - ed.lo, now, obs, bulk=True)
        if not same_text(im.text, ed.before) or ed.rounds >= RETRY_MAX or im.cursor is None \
                or im.cursor > ed.hi:
            return _finish(ed, "abort", failed=True)        # 아무것도 안 지웠다 — 멈춘다
        return replace(ed, rounds=ed.rounds + 1, wait=(now, obs), seen=None), \
            [("send", RIGHT * (ed.hi - im.cursor))]
    if ed.phase == "bs":
        if _at_l(ed, im, view) or _passed_l(ed, im, view):
            return verify(ed, im, now)                       # ★ 양끝 셀 검증 — L 에 닿았다 · 지나쳤다
        if _jumped_past_r(ed, im):
            # 게이트 밖 쓰기(control send-keys · 다른 도구 · Claude 자신)가 커서를 R 너머로 옮겼다(pytmux-951).
            # 거기서 Backspace 를 더 보내면 L 이 아닌 곳의 글을 지운다 — 프롬프트를 덮지 않고 초안으로.
            return _draft(ed)
        rem = (im.cursor or 0) - ed.lo
        if rem <= 0 or ed.sent >= 2 * (ed.hi - ed.lo) + SMALL_MAX:
            return _recover(ed, im, now)
        return _backspace(ed, rem, now, obs)
    if ed.phase == "chunk":
        if matches(im, ed.expected, ed.xfolds) and same_spot(im, im.cursor, ed.lo):
            return _finish(ed)
        return _whole(ed, im, now)
    if ed.phase == "whole":
        if not ed.pasted:
            # 비우기 단계 하나가 정착했다(결함 A). 단계를 다 보냈는데 안 비었으면 남은 글로 한 바퀴 더.
            if not ed.stages and not _cleared(im):
                if ed.rounds >= 1:
                    return _draft(ed)
                ed = replace(ed, rounds=ed.rounds + 1, stages=tuple(pr.clear_stages(fold_rows_text(im))))
            return _whole_next(ed, im, now, obs)
        if matches(im, ed.expected, ed.xfolds) or (ed.expected == "" and (_cleared(im) or im.cursor == 0)):
            return _whole_done(ed, im, now, obs)
        if now - ed.wait[0] < SETTLE_MAX * 2:
            return ed, []                                    # 큰 붙여넣기는 그리기가 늦다
        return _draft(ed)
    if ed.phase == "to_l":
        if same_spot(im, im.cursor, ed.lo):
            return _finish(ed)
        if ed.rounds >= RETRY_MAX or im.cursor is None:
            return _draft(ed)
        return replace(ed, rounds=ed.rounds + 1, wait=(now, obs), seen=None), [("send", _arrows(ed.lo - im.cursor))]
    return ed, []


def _arrows(k: int) -> bytes:
    k = max(-ps.ARROW_BATCH, min(ps.ARROW_BATCH, k))
    return LEFT * (-k) if k < 0 else RIGHT * k


def verify(ed: Ed, im, now: float):
    """★ 검증 — 커서가 L 의 셀에 닿은(또는 지나친) 뒤 **다시 긁은 글**이 `before[:L] + before[R:]` 인가.
    맞으면 끝, 아니면 복구 사다리(①②③). 이 호출을 빼면(«셀에 닿았으니 됐다») 골든의 결함 주입 줄이 운다.
    기대 글이 비면 안내 글자 `Try "…"` 도 «빈 칸» 이다(결함 B — 종전엔 통째 대체에만 그 예외가 있었다)."""
    ok = matches(im, ed.expected, ed.xfolds) or (ed.expected == "" and _cleared(im))
    if ok and same_spot(im, im.cursor, ed.lo):
        return _finish(ed)
    return _recover(ed, im, now)


def _to_l(ed: Ed, im, now, obs):
    """기대 글이 섰다 — 커서를 L 에(대체할 글이 L 에 들어가야 한다)."""
    if same_spot(im, im.cursor, ed.lo):
        return _finish(ed)
    if im.cursor is None:
        return _draft(ed)
    ed = replace(ed, phase="to_l", rounds=0, wait=(now, obs), seen=None)
    return ed, [("send", _arrows(ed.lo - im.cursor))]


def step(ed: Ed, event):
    """엔진 걸음 하나 — 순수 함수(모듈 문서)."""
    kind = event[0]
    if kind == "start":
        _k, op, sel, view, now, extra = event
        return start(op, sel, view, now, **(extra or {}))
    if kind == "screen":
        _k, view, now = event
        return on_screen(ed, view, now)
    if kind == "hold":
        if ed.busy and ed.held_since is None:
            return replace(ed, held_since=event[1]), []
        return ed, []
    return ed, []


# ───────────────────────────── 서버 접착 ─────────────────────────────

NOTICE_KO = {
    "drift": "직접 편집이 어긋났습니다 — esc Ins 로 이어서 고치세요",
    "unverified": "직접 편집을 검증하지 못했습니다(화면이 늦게 따라옴) — 프롬프트를 확인하세요",
    "off": "이 패널에서 직접 편집이 연달아 어긋나 직접 선택을 껐습니다(키 번역은 그대로) — esc Ins 작성창을 쓰세요",
}


def _gate(p):
    g = getattr(p, "_pedit_gate", None)
    return g if isinstance(g, list) else None


def server_hold_input(server, client, p, msg) -> bool:
    """`serverio._handle_input` 의 훅 — 그 패널에 게이트가 서 있으면 입력 프레임을 세우고 True."""
    g = _gate(p)
    if g is None:
        return False
    g.append(("input", client, dict(msg)))
    _note_hold(p)
    return True


def server_hold_paste(server, client, sess, text, pane) -> bool:
    """`servercmd._cmd_paste` 의 훅 — 붙여넣기가 갈 패널(팝업이 아닌 활성 패널)에 게이트가 서 있으면 세운다."""
    if not text or server._popup_pane_for(sess, pane) is not None:
        return False
    win = sess.active_window if sess else None
    p = win.active_pane if win else None
    g = _gate(p) if p is not None else None
    if g is None:
        return False
    g.append(("paste", client, sess, text, pane))
    _note_hold(p)
    return True


def _note_hold(p):
    ed = getattr(p, "_pedit", None)
    if isinstance(ed, Ed) and ed.busy:
        p._pedit, _ = step(ed, ("hold", time.monotonic()))
    elif getattr(p, "_pedit_pending", None) is not None and getattr(p, "_pedit_held_at", None) is None:
        p._pedit_held_at = time.monotonic()


_ESC_SEQ = re.compile(r"\x1b(?:\[[0-9;?<=>]*[ -/]*[@-~]|O.|.)?", re.S)
_PASTE_MARKS = ("\x1b[200~", "\x1b[201~")


def held_text(held, opener: str = "") -> str:
    """게이트에 선 입력을 **사용자가 친 글** 로 읽는다(초안에 넣을 몫 · pytmux-949). 입력 프레임은 바이트를
    풀어 이스케이프 열(화살표 등)·마우스·제어 글자를 버리고 Backspace 는 앞 글자를 지운다(Enter 도 버린다
    — 초안을 제출하지 않는다). 붙여넣기는 글 그대로. 대체를 연 글자가 게이트에 없었으면(종전 바이트 없이 온
    대체) `opener` 를 맨 앞에 둔다."""
    out: list = []
    has_opener = False
    for item in held or ():
        if item[0] == "input":
            msg = item[2]
            has_opener |= item[3:4] == ("opener",)
            if msg.get("mouse"):
                continue
            try:
                s = base64.b64decode(msg.get("data", "")).decode("utf-8", "ignore")
            except (ValueError, TypeError):
                continue
            for m in _PASTE_MARKS:
                s = s.replace(m, "")
            for ch in _ESC_SEQ.sub("", s):
                if ch in ("\x7f", "\x08"):
                    if out:
                        out.pop()
                elif ch == "\n" or ch.isprintable():
                    out.append(ch)
        elif item[0] == "paste":
            out.extend(str(item[3]).replace("\r\n", "\n").replace("\r", "\n"))
    text = "".join(out)
    return text if has_opener else (opener or "") + text


def _drop(p) -> list:
    """게이트를 닫고 세워 둔 입력을 **보내지 않고** 돌려준다(③ 초안 착지 · pytmux-949)."""
    held = _gate(p) or []
    p._pedit_gate = None
    p._pedit_held_at = None
    return held


def _release(server, p) -> None:
    """게이트를 닫고 세워 둔 입력을 **온 차례 그대로** 평소 길로 보낸다."""
    held = _gate(p) or []
    p._pedit_gate = None
    p._pedit_held_at = None
    for item in held:
        try:
            if item[0] == "input":
                server._handle_input(item[1], item[2])
            elif item[0] == "paste":
                _c, _client, sess, text, pane = item
                server.paste_text(sess, text, pane=pane)
        except Exception:
            server._log_error("prompt_edit(release)")


async def _reply(server, client, p, op, result, branch=(), text=None):
    msg = {"t": REPLY, "pane": p.id, "op": op, "result": result, "branch": list(branch)}
    if text is not None:
        msg["text"] = text
    try:
        await server._send_to(client, msg)
    except Exception:
        pass


def _notice(server, client, key):
    return server._notice_msg(f"ccmsg.pedit_{key}", NOTICE_KO[key], severity="warn")


def _apply(server, sess, p, acts, now) -> None:
    """엔진 행동을 패널에 옮긴다(동기). 클라에게 갈 것은 `p._pedit_out` 에 모아 `_flush_out` 이 보낸다."""
    out = p.__dict__.setdefault("_pedit_out", [])
    client = getattr(p, "_pedit_client", None)
    changed = False
    dropped = None
    for a in acts:
        kind = a[0]
        if kind == "send":
            ps._write(server, p, a[1])
        elif kind == "paste":
            server._write_paste(p, a[1])
            p._input_at = time.monotonic()
        elif kind == "psel":
            p._psel = ps.Sel()
            changed |= ps._set_cells(server, p, ())
        elif kind == "copy":
            out.append(("selection", a[1]))
        elif kind == "release":
            _release(server, p)
        elif kind == "drop":
            dropped = _drop(p)
        elif kind == "draft":
            splice = a[2] if len(a) > 2 else None
            held = held_text(dropped, splice[1] if splice else "") if dropped is not None else None
            out.append(("draft", splice_held(a[1], splice, held)))
        elif kind == "notice":
            out.append(("notice", a[1]))
        elif kind == "done":
            _branch, failed, unverified = a[1], a[2], a[3]
            p._pedit_branch = tuple(_branch)
            out.append(("done", tuple(_branch), failed, unverified))
            count, disable = fail_count(getattr(p, "_pedit_fails", 0), failed, unverified)
            p._pedit_fails = count
            if disable and not getattr(p, "_psel_off", False):
                p._psel_off = True
                p._psel_off_at = (getattr(p, "_claude_session_id", None), now)   # 결함 F — 다시 켤 기준
                out.append(("notice", "off"))
                # 끈 것은 지금 알렸다 — 뒤이은 Shift+← 거절이 같은 말(`psel_off`)을 또 하지 않게(pytmux-959)
                noticed = getattr(p, "_psel_noticed", None)
                if not isinstance(noticed, set):
                    noticed = p._psel_noticed = set()
                noticed.add("off")
            ed_op = getattr(p, "_pedit_op", "")
            if ed_op == "undo":
                changed |= _set_undo(p, None)
            elif not failed and not unverified and getattr(p, "_pedit_before", "") is not None:
                p._pedit_undo_pending = (getattr(p, "_pedit_before", ""), now)
            else:
                changed |= _set_undo(p, None)
    if changed:
        server._broadcast_session(sess)
    if out and client is not None:
        _schedule(server, client, p)


def _schedule(server, client, p) -> None:
    import asyncio
    try:
        asyncio.get_running_loop().create_task(_flush_out(server, client, p))
    except RuntimeError:
        pass


async def _flush_out(server, client, p) -> None:
    out, p._pedit_out = getattr(p, "_pedit_out", []), []
    op = getattr(p, "_pedit_op", "")
    for item in out:
        if item[0] == "selection":
            resp = {"t": "selection", "text": item[1]}
            tok = getattr(p, "_pedit_token", None)
            if tok is not None:
                resp["_req_token"] = tok
            await server._send_user_copy(client, resp, getattr(p, "_pedit_order", None))
        elif item[0] == "draft":
            await _reply(server, client, p, op, "draft", getattr(p, "_pedit_branch", ()), item[1])
        elif item[0] == "notice":
            await server._send_to(client, _notice(server, client, item[1]))
        elif item[0] == "done":
            _b, failed, unverified = item[1], item[2], item[3]
            if "draft" in _b:
                continue                                   # 초안 회신이 결과다
            result = "unverified" if unverified else ("recovered" if failed else "ok")
            if "abort" in _b:
                result = "abort"
            await _reply(server, client, p, op, result, _b)


def _set_undo(p, rec) -> bool:
    had = getattr(p, "_pedit_undo", None) is not None and p._pedit_undo.get("after") is not None
    p._pedit_undo = rec
    if rec is None:
        p._pedit_undo_pending = None
    has = rec is not None and rec.get("after") is not None
    return had != has


def put_undo(msg: dict, pane) -> None:
    """layout 패널 칸 `pundo` — 되돌릴 수 있을 때만(아니면 칸이 없다 = 옛 서버와 바이트 동일)."""
    rec = getattr(pane, "_pedit_undo", None)
    if rec is not None and rec.get("after") is not None:
        msg[UNDO_FIELD] = True


async def server_prompt_edit(server, client, sess, op, pid, text, fallback, req_token=None) -> None:
    """`prompt_edit_op {op, pane, text?, fallback?}` — `servercmd._CMD_TABLE` 의 줄(HANDLED)."""
    if op not in OPS:
        return
    win = sess.active_window if sess else None
    p = None
    if not getattr(client, "remote_view", None) and win is not None \
            and server._popup_pane_for(sess, pid) is None:
        p = win.pane_by_id(pid)
    fb = fallback if isinstance(fallback, str) else ""
    if p is None or getattr(p, "content", None) is not None:
        if op != "cut":
            await ps._passthrough(server, client, pid, fb)
        return
    ed = getattr(p, "_pedit", None)
    if (isinstance(ed, Ed) and ed.busy) or getattr(p, "_pedit_pending", None) is not None:
        # 편집이 도는 중 — 그 키는 편집이 끝난 **뒤의** 평소 키다(Backspace 두 번 = 선택 지우고 한 글자).
        if fb and op != "cut":
            server_hold_input(server, client, p, {"t": "input", "data": fb, "pane": pid})
        return
    if getattr(p, "_vim_selection", None):
        from . import promptvim
        view = ps.server_view(server, p, win)
        if not await promptvim.edit(server, client, p, win, view, op, text):
            await promptvim.select(server, client, p, win, view, "clear", req_token)
            if op != "cut":
                await ps._passthrough(server, client, pid, fb)
        return
    p._pedit_gate = []                           # ★ 지금부터 이 패널로 가는 입력은 선다
    p._pedit_pending = (op, client, str(text or ""), fb, req_token,
                        server._copy_order(client) if op == "cut" else None)
    if op == "replace" and fb:
        # 대체를 연 글자 — 초안 착지면 `held_text` 가 이 표식으로 «여는 글자가 게이트에 있다» 를 안다.
        p._pedit_gate.append(("input", client, {"t": "input", "data": fb, "pane": pid}, "opener"))
        p._pedit_held_at = time.monotonic()
    _try_start(server, sess, p, win, time.monotonic())


def _try_start(server, sess, p, win, now) -> None:
    pend = getattr(p, "_pedit_pending", None)
    if pend is None:
        return
    sel = getattr(p, "_psel", None)
    if isinstance(sel, ps.Sel) and (sel.wait is not None or sel.queue):
        # 선택 걸음이 아직 정착하지 않았다 — 정착한 뒤에 시작한다(그동안 입력은 게이트에 선다).
        # 끝내 정착하지 않으면(`LOST_MAX`) 아래 `start` 가 거절로 떨어진다.
        at = getattr(p, "_pedit_pend_at", None)
        if at is None:
            p._pedit_pend_at = now
            return
        if now - at <= ps.LOST_MAX:
            return
    p._pedit_pend_at = None
    op, client, text, fb, tok, order = pend
    p._pedit_pending = None
    p._pedit_client, p._pedit_op, p._pedit_token, p._pedit_order = client, op, tok, order
    view = ps.server_view(server, p, win)
    undo = None
    if op == "undo":
        rec = getattr(p, "_pedit_undo", None)
        im = view.imap
        if rec is not None and rec.get("after") is not None and im is not None \
                and same_text(im.text, rec["after"]):
            undo = rec["before"]
    ed, acts = start(op, sel, view, now, text=text, undo=undo)
    if any(a[0] == "pass" for a in acts):
        # 거절 — 종전 바이트(대체면 이미 게이트 첫 줄에 있다)를 평소 길로, 그 뒤 세운 입력도.
        if op not in ("replace", "cut") and fb:
            p._pedit_gate.insert(0, ("input", client, {"t": "input", "data": fb, "pane": p.id}))
        _release(server, p)
        for a in acts:
            if a[0] == "notice":
                p.__dict__.setdefault("_pedit_out", []).append(("psel_notice", a[1]))
        _schedule_psel_notice(server, client, p)
        return
    # 되돌리기는 이 글로 통째 대체한다 — 숨은 공백일 수도 있는 자리가 든 긁기면 기록하지 않는다(pytmux-950).
    p._pedit_before = None if ed.ambig else (view.imap.text if view.imap is not None else "")
    held_at = getattr(p, "_pedit_held_at", None)
    if held_at is not None:
        ed = replace(ed, held_since=held_at)
    p._pedit = ed
    _apply(server, sess, p, acts, now)


def _schedule_psel_notice(server, client, p) -> None:
    import asyncio
    out = [i for i in getattr(p, "_pedit_out", []) if i[0] == "psel_notice"]
    p._pedit_out = [i for i in getattr(p, "_pedit_out", []) if i[0] != "psel_notice"]
    if not out:
        return

    async def go():
        for _k, why in out:
            await ps._notice_once(server, client, p, why)
    try:
        asyncio.get_running_loop().create_task(go())
    except RuntimeError:
        pass


def server_tick(server, sess) -> None:
    """flush 틱마다(`promptsel.server_tick` 이 부른다) — 편집 중인 패널의 정착·검증·복구·게이트 상한."""
    now = time.monotonic()
    for t in sess.tabs:
        w = t.window
        for p in w.panes():
            if getattr(p, "_pedit_pending", None) is not None:
                _try_start(server, sess, p, w, now)
            ed = getattr(p, "_pedit", None)
            if isinstance(ed, Ed) and ed.busy:
                ed2, acts = on_screen(ed, ps.server_view(server, p, w), now)
                p._pedit = ed2
                if acts:
                    _apply(server, sess, p, acts, now)
                continue
            _undo_tick(server, sess, p, w, now)


def _undo_tick(server, sess, p, w, now) -> None:
    pend = getattr(p, "_pedit_undo_pending", None)
    rec = getattr(p, "_pedit_undo", None)
    if pend is None and rec is None:
        return
    view = None
    if pend is not None:
        before, at = pend
        if now - at < UNDO_SETTLE:
            return
        view = ps.server_view(server, p, w)
        if not ps._readable(view):
            return
        p._pedit_undo_pending = None
        if _set_undo(p, {"before": before, "after": view.imap.text}):
            server._broadcast_session(sess)
        return
    if rec is not None and rec.get("after") is not None:
        seq = getattr(p, "_feed_seq", None)
        if seq == getattr(p, "_pedit_undo_seq", object()):
            return
        p._pedit_undo_seq = seq
        view = ps.server_view(server, p, w)
        if not ps._readable(view) or not same_text(view.imap.text, rec["after"]):
            if _set_undo(p, None):
                server._broadcast_session(sess)


# ───────────────────────────── 클라 접착(정본) ─────────────────────────────

#: 선택이 있을 때 편집 연산이 되는 키(정본 표기) → 연산. 글자(인쇄 가능한 확정 글자)는 `replace`.
KEY_OPS = {r["key"]: r["op"] for r in _EDIT["keys"]}
UNDO_KEY = _EDIT["undo"]["key"]


def typed_text(key: str, character) -> Optional[str]:
    """선택을 대체할 글자인가 — 인쇄 가능한 확정 글자(수식키 없음). Enter·Tab·제어 글자는 아니다."""
    if not character or not isinstance(character, str):
        return None
    if key.startswith(("ctrl+", "alt+", "super+", "meta+")):
        return None
    if not character.isprintable():
        return None
    return character


def op_for(key: str, character, selecting: bool, undo_ready: bool) -> Optional[str]:
    """정본 키 → 편집 연산(아니면 None). 선택이 있을 때만 delete·cut·replace, 되돌리기는 `pundo` 가 설 때만."""
    if selecting:
        op = KEY_OPS.get(key)
        if op is not None:
            return op
        if typed_text(key, character) is not None:
            return "replace"
    if key == UNDO_KEY and undo_ready:
        return "undo"
    return None


def edit_enabled(app) -> bool:
    """설정 `claude-edit-select on`(copy 는 고르고 복사만) + 서버가 이 action 을 안다."""
    if ps.select_value(getattr(app, "claude_edit_select", ps.SELECT_DEFAULT)) != "on":
        return False
    knows = getattr(app, "server_knows", None)
    return bool(callable(knows) and knows(ACTION))


def pane_undo_ready(app, pid) -> bool:
    p = ps._layout_pane(app, pid)
    return bool(p and p.get(UNDO_FIELD))


def client_key(app, event, fallback: bytes) -> bool:
    """패널로 보내기 직전의 키 — 편집 연산이면 `prompt_edit_op` 를 보내고 True(키를 먹었다)."""
    pid = ps._target(app)
    if pid is None or not edit_enabled(app):
        return False
    selecting = ps.pane_selecting(app, pid)
    op = op_for(event.key, getattr(event, "character", None), selecting, pane_undo_ready(app, pid))
    if op is None:
        return False
    fields = {"op": op, "pane": pid}
    if op == "replace":
        fields["text"] = typed_text(event.key, event.character)
    if op == "cut":
        app._copy_unwrap_geom = (0, 0)
        app._expect_selection()
    else:
        fields["fallback"] = base64.b64encode(fallback or b"").decode("ascii")
    app.send_cmd(ACTION, **fields)
    return True


def client_is_edit_key(app, event) -> bool:
    """`promptsel.client_release` 가 묻는다 — 선택 중 이 키가 편집 연산이면 선택을 풀지 않는다.

    ⚠ `client_release` 는 `on_key` 맨 앞이라 그 뒤에 크롬이 가로채는 키는 편집 연산까지 못 간다. 인쇄
    가능한 글자 가운데 그런 것은 esc 모드의 다른 입구 백틱(`` ` ``) 하나다 — 그것은 편집 키로 안 친다(선택을
    풀고 esc 모드로 · 상호작용 계약 «패널 입력 상태» 의 `selecting × grave_accent` 줄이 잰다). 사용자의
    `bind -n` 에 맨 글자를 묶은 경우는 여기서 안 다룬다(선택이 남지만 서버의 입력 훅이 다음 입력에 푼다)."""
    if not edit_enabled(app):
        return False
    if event.key == "grave_accent" or getattr(event, "character", None) == "`":
        return False
    return op_for(event.key, getattr(event, "character", None), True, False) is not None


def client_reply(app, msg) -> None:
    """서버 회신 `{"t": REPLY, …}` — 초안 착지면 그 패널의 작성창 초안으로 넣는다(다음 esc Ins 의 시드)."""
    app._pedit_last = dict(msg)
    if msg.get("result") == "draft" and isinstance(msg.get("text"), str):
        app._compose_draft = msg["text"]
        app._compose_draft_force = (msg.get("pane"), msg["text"])
