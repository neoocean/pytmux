"""패널 화면 → **텍스트 줄** — 살아 있는 클라와 같은 폭 규칙으로 합성한다.

- `render_pane_lines(pane)`: 패널의 현재 화면을 텍스트 줄 목록으로.
- `render_bytes(data, cols, rows)`: 원시 바이트를 cols x rows 패널에 먹여 그 화면을 텍스트로.

화면 없이 VT 출력의 합성 결과를 재는 시험(골든 해시 · 폭 · 대체 화면)과 진단 스크립트가 쓴다.
와이드 문자(이모지/CJK)는 2칸을 차지하고, pyte 연속 셀은 건너뛴다.

# 내력 (pytmux-930)

이 두 함수는 종전 `pytmuxlib/replay.py` 에 살았다. 그 모듈의 본업 — 출력 캡처(REC) 파일을
읽어 재생하는 `replay` CLI 와 PTY 녹화 `record` — 는 REC 와 함께 은퇴했고, 다른 시험·도구가
쓰는 그리기 도우미만 여기로 옮겨 남겼다(`replay()` 는 이름만 `render_bytes()` 로 바뀌었다).
캡처 파일을 읽는 길(`read_capture` · gzip 해제)은 남기지 않는다.
"""
from __future__ import annotations

from .cellwidth import attaches as _attaches, char_advance as _char_advance
from .cellwidth import widens as _widens
from .clientutil import _char_cells   # 1-9: 로컬 비메모이즈 복사본 대신 정식 lru_cache 판
from .model import Pane


def render_pane_lines(pane: Pane) -> list[str]:
    """패널의 현재 화면을 클라이언트와 동일한 방식으로 합성해 텍스트 줄 목록 반환.

    와이드 문자는 2칸을 차지하고(다음 칸은 연속 셀), 렌더 시 연속 셀은 건너뛴다.
    줄의 시각적 폭은 pane.cols 와 일치한다.
    """
    rows, _ = pane.render(True)
    W = pane.cols
    lines = []
    for row in rows:
        cells = [" "] * W
        cx = 0
        base = None      # 마지막으로 연 **밑글자** 칸 — 얹히는 글자가 갈 자리다
        for text, _style in row:
            for ch in text:
                # ★ **얹히는 글자는 칸을 안 쓴다**(pytmux-407 ⓐ) — 폭 0 이거나 앞 칸의
                #   문자소 군집에 이어지는 것. 낱개로 앉히면 `👨‍👩‍👧` 가 여섯 칸이 되어
                #   서버 격자(같은 규칙으로 센다)와 어긋난다.
                if base is not None and _attaches(cells[base], ch):
                    # VS16 이 1칸 그림 글자를 2칸으로 넓힌다(pytmux-556) — 자리가 없으면 버린다.
                    if _widens(cells[base], ch):
                        if base + 1 == cx and cx < W:
                            cells[base] += ch
                            cells[cx] = ""
                            cx += 1
                        continue
                    cells[base] += ch
                    continue
                if _char_advance(ch) == 0:
                    continue   # 얹을 데가 없는 폭 0 — 버린다(놓을 칸이 없다)
                if cx >= W:
                    break
                cells[cx] = ch
                base = cx
                if _char_cells(ch) == 2 and cx + 1 < W:
                    cells[cx + 1] = ""   # 연속 셀(렌더 시 제거)
                    cx += 2
                else:
                    cx += 1
        lines.append("".join(c for c in cells if c != ""))
    return lines


def render_bytes(data: bytes, cols: int, rows: int) -> list[str]:
    """원시 바이트를 폭 cols x rows 패널에 먹이고 합성된 텍스트 줄을 반환(종전 `replay.replay`)."""
    pane = Pane(-1, -1, cols, rows)   # PTY 불필요(피드만 함)
    pane.feed(data)
    return render_pane_lines(pane)
