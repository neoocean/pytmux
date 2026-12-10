"""claude-prompt-history 서버 측 — 프롬프트 추적·status 직렬화·스크롤백 점프.

textual 무관. 입력 바이트 스트림에서 (멀티라인) 프롬프트를 누적하고 Enter(\\r)에 제출로
확정해 패널별 `_ph_history` 에 쌓는다. 서버 판은 제출 번호로 현재 Claude 블록의 시작 행을
찾고, 번호 없는 옛 이력은 스크롤백에서 프롬프트 글자를 찾는다. 두 길 모두 그 줄을 기준으로
`pane.scroll` 오프셋을 맞춘다.

Claude 패널 판정은 claude-code 가 세우는 `pane._claude` 를 getattr 로 약하게 읽는다 —
claude-code 가 없으면 아무 프롬프트도 기록하지 않는다(하드 참조 금지)."""
from __future__ import annotations

import base64
import time

from pytmuxlib.model import line_text

_HIST_CAP = 200           # 패널당 보관 상한
_TAIL = 30                # status 에 싣고 팝업이 다루는 최근 슬라이스(번호↔인덱스 정렬)
_INBUF_CAP = 4000         # 멀티라인 프롬프트 누적 버퍼 상한

#: claude 가 「Esc 두 번 = 입력칸 비우기」로 읽는 간격(초) — pytmux-562.
#: 정본은 claude 2.1.300 이진의 더블프레스 도우미 `var a=800;function R4(e,o,r,t=a)` 다:
#: 두 번째 누름이 첫 번째로부터 **800ms 이하**면 비우고 대기를 푼다(셋째는 새 첫 번째).
#: 사이에 다른 키가 와도 대기를 안 푼다 — 도우미가 시각만 본다.
#: claude 는 정수 ms 로 잰다 — 초 단위 float 빼기(20.8-20.0=0.8000…07)로 경계를 놓치지 않게
#: 우리도 ms 로 비교한다.
_ESC_DOUBLE_MS = 800


def _is_claude(pane) -> bool:
    return bool(getattr(pane, "_claude", None))


def _esc_press(pane, now) -> bool:
    """맨몸 ESC 한 번. 직전 누름과 함께 claude 의 「두 번」이 되면 True(대기 해제)."""
    prev = getattr(pane, "_ph_esc_ts", None)
    if prev is not None and round((now - prev) * 1000, 3) <= _ESC_DOUBLE_MS:
        pane._ph_esc_ts = None
        return True
    pane._ph_esc_ts = now
    return False


def history_ids(pane):
    """구버전 저장에 번호가 없으면 오래된 항목부터 번호를 채운다."""
    history = getattr(pane, "_ph_history", ())
    ids = getattr(pane, "_ph_ids", None)
    if ids is None:
        ids = pane._ph_ids = []
    next_id = getattr(pane, "_ph_next_id", 0)
    if len(ids) < len(history):
        missing = len(history) - len(ids)
        ids.extend(range(next_id, next_id + missing))
        pane._ph_next_id = next_id + missing
        # 채운 번호는 직렬화·status 에 쓰되 옛 항목은 판에서 글자 검색을 유지한다.
        pane._ph_legacy_before = pane._ph_next_id
    return ids


def track_input(pane, data: bytes, now=None):
    r"""입력 바이트에서 현재 (멀티라인) 프롬프트를 누적하고 제출(Enter=\r)에 한 항목으로
    확정한다. CSI/ESC 시퀀스(화살표 등)는 건너뛰고, \n(Shift+Enter)은 줄바꿈으로 누적만
    한다(멀티라인=한 항목). Claude 패널만 기록한다.

    claude 가 입력칸을 비우는 키 둘은 누적분도 버린다(안 버리면 다음 제출 앞에 붙는다):
    Ctrl+C(pytmux-561)와 **Esc 두 번**(pytmux-562 · `_ESC_DOUBLE_MS`). 패널로 가는 ESC
    (`Shift+ESC`·`esc e`·`send-escape`)는 `\x1b` 한 바이트짜리 입력으로 오므로, 뒤에 아무것도
    없는 ESC(또는 ESC 바로 뒤 ESC)를 키 한 번으로 센다 — ESC+글자(Alt)·CSI 는 누름이 아니다.
    `now` 는 시험용 시각 주입구다(기본 `time.monotonic()`)."""
    if not _is_claude(pane):
        return
    if now is None:
        now = time.monotonic()
    text = data.decode("utf-8", "ignore")
    buf = getattr(pane, "_ph_inbuf", "")
    hist = getattr(pane, "_ph_history", None)
    if hist is None:
        hist = pane._ph_history = []
    ids = history_ids(pane)
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch == "\x1b":                 # ESC: 제어 시퀀스 건너뜀
            if text[i + 1:i + 2] in ("", "\x1b"):    # 맨몸 ESC = 키 한 번(pytmux-562)
                if _esc_press(pane, now):
                    buf = ""
                i += 1
                continue
            i += 1
            if i < n and text[i] == "[":
                i += 1
                while i < n and not (0x40 <= ord(text[i]) <= 0x7e):
                    i += 1
                i += 1
            else:
                i += 1
            continue
        if ch == "\n":                   # Shift+Enter/Ctrl+J: 프롬프트 안 줄바꿈(누적)
            buf += "\n"
        elif ch == "\r":                 # Enter: 제출 경계 → 누적분을 한 항목으로 확정
            line = buf.strip()
            if line:
                hist_id = getattr(pane, "_ph_next_id", 0)
                pane._ph_next_id = hist_id + 1
                if hist and hist[-1] == line:
                    ids[-1] = hist_id   # 연속 중복은 한 항목으로 유지하고 최신 번호를 쓴다
                else:
                    hist.append(line)
                    ids.append(hist_id)
                    if len(hist) > _HIST_CAP:
                        del hist[:-_HIST_CAP]
                        del ids[:-_HIST_CAP]
            buf = ""
        elif ch == "\x03":               # Ctrl+C: claude 가 입력칸을 비운다 → 누적분 버림
            buf = ""                     # (안 버리면 다음 제출에 붙는다 — pytmux-561)
        elif ord(ch) in (8, 127):        # backspace
            buf = buf[:-1]
        elif ord(ch) >= 32:
            buf += ch
        i += 1
    pane._ph_inbuf = buf[-_INBUF_CAP:]


def status_fields(server, win, msg, full, client=None):
    """status 메시지에 미리보기 행수와 패널별 프롬프트 히스토리(tail)를 싣는다. 히스토리는
    드물게 바뀌므로 **변할 때만**(또는 full resync) 실어 ssh 트래픽을 아낀다(디바운스).

    ★ 「무엇을 이미 보냈나」는 **이 status 를 받을 클라**의 것이다(pytmux-692 ·
    `client._ph_sent` = {패널 id: 보낸 (글, 번호) tail}). 클라는 `ph_panes` 에 없는 패널의 이력을
    버리고 `h` 가 빠진 항목은 직전 값을 물리므로, 기록이 클라와 어긋나면 클라는 **빈
    이력**을 들고 고정 바(pytmux-560)를 못 세운다. 종전에는 기록이 패널 하나에 있어
    ① 패널이 목록에서 한 번 빠졌다 돌아오면(Claude 판정 깜빡임 · 다른 탭이 활성) 다시
    안 실렸고 ② 클라가 둘이면 먼저 받은 쪽만 새 이력을 받았다. 그래서 이번 목록에 없는
    패널의 기록은 지운다 — 다시 실릴 때 `h` 가 반드시 따라간다.

    `client` 를 모르면(구 호출부) 종전처럼 패널에 기록한다. full 은 그 공유 기록을 건드리지
    않는다(주기 flush 의 디바운스 비오염) — 클라별 기록은 그 클라가 받았으므로 갱신한다."""
    msg["ph_max_lines"] = getattr(server, "_ph_max_lines", 3)
    sent = None
    if client is not None:
        sent = getattr(client, "_ph_sent", None)
        if sent is None:
            sent = client._ph_sent = {}
    entries, listed = [], set()
    for p in (win.panes() if win else ()):
        if not _is_claude(p):
            if sent is None:
                p._ph_sent = None       # 빠졌다 돌아오면 다시 싣는다(①)
            continue
        listed.add(p.id)
        texts = list(getattr(p, "_ph_history", []))[-_TAIL:]
        ids = history_ids(p)[-_TAIL:]
        tail = (texts, ids)
        e = {"id": p.id}
        prev = sent.get(p.id) if sent is not None else getattr(p, "_ph_sent", None)
        if full or tail != prev:
            e["h"], e["ids"] = tail
            if sent is not None:
                sent[p.id] = tail
            elif not full:
                p._ph_sent = tail
        entries.append(e)
    if sent is not None:
        for pid in [k for k in sent if k not in listed]:
            del sent[pid]               # 클라가 버린 패널 — 다시 실릴 때 h 를 싣는다
    msg["ph_panes"] = entries


def _plain_line(line, cols) -> str:
    """pyte 줄을 평문 문자열로(와이드 문자 연속 빈 셀 건너뜀, 뒤 공백 제거).

    `model.line_text` 와 같은 규칙이라 그것을 부른다 — 스크롤백 행(`PackedRow` · pytmux-894 ①)은
    칸마다 셀을 짓지 않고 글자열을 바로 자른다(옛 프롬프트를 아래에서 위로 찾는 길)."""
    return line_text(line, 0, cols - 1).rstrip()


def _target_pane(sess, pane_id=None):
    """점프할 패널 — `pane_id` 가 활성 탭 안에 있으면 그 패널, 없으면(구버전 클라 · 없는 id)
    활성 패널(pytmux-587: 고정 바는 비활성 패널에도 서고 그 바로 연 판은 **그 패널**의 이력이다)."""
    win = sess.active_window if sess else None
    if not win:
        return None
    if pane_id is not None:
        try:
            want = int(pane_id)
        except (TypeError, ValueError):
            want = None
        for p in win.panes():
            if p.id == want:
                return p
    return win.active_pane


def scroll_to_prompt(server, sess, index: int, pane_id=None) -> bool:
    """활성 패널을 팝업의 `index`(0 기반 = tail 슬라이스 인덱스) 프롬프트가 입력된 스크롤백
    위치로 점프한다. 앵커 없이 **스크롤백 텍스트 검색**으로: 프롬프트 첫 줄을 포함하는 줄을
    아래(최근)에서부터 찾아, 그 줄이 뷰포트 맨 위에 오도록 pane.scroll 을 맞춘다.

    뷰포트 수학(model.render): full = hist+buffer, top 줄 = full[total - scroll - lines].
    따라서 full[idx] 를 맨 위로 → scroll = total - lines - idx, [0, len(hist)] 로 클램프.
    못 찾으면(회전/재시작) False. `pane_id` 를 주면 그 패널(`_target_pane`)."""
    p = _target_pane(sess, pane_id)
    if p is None:
        return False
    tail = list(getattr(p, "_ph_history", []))[-_TAIL:]
    if not (0 <= index < len(tail)):
        return False
    prompt = tail[index]
    first = next((ln.strip() for ln in prompt.splitlines() if ln.strip()), "")
    if not first:
        return False
    screen = getattr(p, "screen", None)
    if screen is None:
        return False
    h = getattr(screen, "history", None)
    hist = list(h.top) if h is not None else []
    full = hist + [screen.buffer[y] for y in range(screen.lines)]
    for j in range(len(full) - 1, -1, -1):   # 아래(최근)에서 위로 — 가장 최근 등장
        if first in _plain_line(full[j], screen.columns):
            scroll_to_row(p, j)
            return True
    return False


def scroll_to_row(pane, row):
    """절대 행을 뷰포트 위로 올린다. 라이브 화면 안의 행이면 바닥까지 간다."""
    pane.scroll_by(pane._history_len() - row - pane.scroll)


def copy_block_reply(pane, blocks, index):
    """copy_range 와 같은 행 추출, 턴 목록 판과 같은 사용자 복사 회신."""
    block = blocks[index]
    start = block["start"]
    end = block.get("end")                 # 와이어의 끝은 배타다
    if end is None:
        end = (blocks[index + 1]["start"] if index + 1 < len(blocks)
               else pane._history_len() + pane.screen.lines)
    text = pane.extract_range(start, 0, max(start, end - 1), pane.screen.columns - 1)
    return {"t": "clipboard", "pane": pane.id, "src": "user",
            "data": base64.b64encode(text[:1_000_000].encode("utf-8")).decode("ascii")}
