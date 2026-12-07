"""claude-exit-bang 플러그인 — Claude 패널에서 `exit!` 로 Claude 와 셸을 한 번에 끝낸다.

요청(사용자 2026-11-30 · pytmux-679): 「pytmux 안에서 실행된 claude code cli에서 exit! 라고
입력하면 exit 한 다음 셸로 돌아가서 exit를 한번 더 해 탭을 닫아주세요.」

동작:
  1. 패널이 Claude 화면(claude-code 가 세우는 `pane._claude`)이고 사용자가 그 입력칸에
     정확히 `exit!` 를 친 뒤 Enter 를 누르면, 그 Enter 를 **삼키고** 그 자리에 백스페이스를
     보내 입력칸을 비운다(`server_input_filter` — 서버의 입력 경로라 파이썬 클라·Rust GUI
     둘 다 덮는다). 잠시 뒤(`_STEP_DELAY`) `/exit` + Enter 를 주입해 Claude 를 끝낸다.
  2. 그 패널에 일회성 «셸 exit» 예약을 건다. 스캔 루프(`server_scan`)에서 claude-code 의
     종료 디바운스(`_hdr_claude`)가 내려가고 `_claude_really_exited`(fg=셸 · 트리에 claude
     없음)가 참이 되는 순간 셸에 `exit\\r` 를 **1회** 쓴다 → 셸이 끝나 패널(마지막 패널이면
     탭)이 닫힌다.
  3. 예약은 `_ARM_SECS` 가 지나거나 사용자가 그 패널에 다른 입력을 하면 거둔다 — 사용자가
     셸에서 치던 명령 뒤에 `exit` 가 붙어 제출되는 일이 없게.

동작하지 않는 경우(의도): 문장 중간의 `exit!`(`please exit!`) · 여러 줄 입력 · Claude 화면이
아닌 패널(셸 프롬프트·다른 프로그램) · 입력 동기화(sync) 창(코어가 이 훅을 안 부른다) ·
화면의 Claude 입력칸이 `exit!` 와 다른 글을 보일 때(누적 버퍼가 낡은 경우의 거부권).

delete-to-disable: 이 디렉토리를 지우면 기능만 조용히 사라진다. claude-code 가 없으면
(`pane._claude`·`server._claude_really_exited` 부재) 아무것도 하지 않는다(약한 참조).
"""
from __future__ import annotations

import time

_BANG = "exit!"
_ARM_SECS = 60.0          # 셸 exit 예약의 수명(초) — Claude 종료가 이보다 늦으면 포기
_STEP_DELAY = 0.15        # 입력칸 비우기 → `/exit` 주입 사이 간격(초)
_CHECK_GAP = 0.25         # 예약 중 fg 판정(프로세스 조회) 최소 간격(초)


def _line_after(pane, text: str) -> str:
    """claude-code `_track_prompt` 와 같은 규칙으로 `pane._inbuf` 에 text 를 먹인 결과.
    (그 함수는 버퍼를 제자리에서 고치므로 사본으로 흉내낸다 — 확정은 하지 않는다.)"""
    buf = getattr(pane, "_inbuf", "") or ""
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch == "\x1b":
            i += 1
            if i < n and text[i] == "[":
                i += 1
                while i < n and not (0x40 <= ord(text[i]) <= 0x7e):
                    i += 1
                i += 1
            else:
                i += 1
            continue
        if ord(ch) in (8, 127):
            buf = buf[:-1]
        elif ord(ch) >= 32:
            buf += ch
        i += 1
    return buf


def _write(pane, data: bytes) -> None:
    pty = getattr(pane, "pty", None)
    if pty is None:
        return
    try:
        pty.write(data)
    except OSError:
        pass


def _ambiguous(data: bytes) -> bool:
    """누적 버퍼(`_inbuf`)가 못 따라가는 편집 키가 섞였나 — 화살표·Home/End(ESC 시퀀스),
    Ctrl+U·Ctrl+W·Ctrl+A·Tab 같은 제어 바이트. 그런 줄은 입력칸의 실제 글을 버퍼로 알 수
    없어 `exit!` 판정을 하지 않는다(백스페이스 \\x08·\\x7f 와 Enter \\r 는 버퍼가 따라간다)."""
    return any(b < 0x20 and b not in (0x08, 0x0d) for b in data)


def _cancel_send(pane) -> None:
    h = getattr(pane, "_xb_handle", None)
    if h is not None:
        try:
            h.cancel()
        except Exception:
            pass
    pane._xb_handle = None


def _disarm(pane) -> None:
    _cancel_send(pane)
    pane._xb_until = 0.0


def _send_exit(pane) -> None:
    """Claude 에 `/exit` + Enter. 그새 예약이 거둬졌거나(사용자 입력·리셋) 패널이 더는
    Claude 화면이 아니면 쓰지 않는다 — 셸이나 다른 명령에 `/exit` 가 박히지 않게."""
    pane._xb_handle = None
    if not getattr(pane, "_xb_until", 0.0) or not getattr(pane, "_claude", None):
        pane._xb_until = 0.0
        return
    _write(pane, b"/exit\r")


def filter_input(server, pane, data: bytes) -> bytes:
    """`exit!`+Enter 면 입력칸을 지우는 백스페이스로 바꾸고 종료를 예약한다. 아니면 그대로."""
    if server is None or pane is None or not data or not data.endswith(b"\r"):
        return data
    if not getattr(server, "exit_bang", True):
        return data                      # 개별 옵션으로 꺼 두었다(`exit-bang off` · pytmux-801)
    if data.count(b"\r") != 1 or b"\n" in data:
        return data                      # 여러 줄·여러 제출이 한 프레임에 — 건드리지 않음
    if not getattr(pane, "_claude", None):
        return data                      # Claude 화면이 아니다(셸·다른 프로그램)
    if not callable(getattr(server, "_claude_really_exited", None)):
        return data                      # claude-code 부재 — 셸 복귀를 판정할 길이 없다
    loop = getattr(server, "loop", None)
    if loop is None:
        return data                      # 루프 밖(도구) — `/exit` 를 백스페이스 뒤에 보낼 길이 없다
    pre = data[:-1]
    if getattr(pane, "_xb_dirty", False) or _ambiguous(pre):
        return data                      # 이 줄에 버퍼가 못 따라간 편집이 있었다
    buf = _line_after(pane, pre.decode("utf-8", "ignore"))
    if buf.strip() != _BANG:
        return data
    # 거부권: 화면의 Claude 입력칸이 보이는데 `exit!` 와 다른 글이면(누적 버퍼가 낡았다 —
    # 화살표·Ctrl+U 편집은 버퍼가 못 따라간다) 손대지 않는다. 마지막 글자가 아직 화면에
    # 안 그려졌을 수 있어 `exit!` 의 접두이면 받아들인다. 입력칸을 못 찾으면(None) 버퍼를 믿는다.
    composer = None
    fn = getattr(server, "_claude_composer_text", None)
    if callable(fn):
        try:
            composer = fn(pane)
        except Exception:
            composer = None
    if composer is not None:
        shown = composer.strip()
        if shown and not _BANG.startswith(shown):
            return data
    # Enter 를 삼키고 그 자리에 입력칸을 비우는 백스페이스(코어가 이 바이트를 server_input
    # 으로도 넘기므로 claude-code·prompt-history 의 누적 버퍼도 같이 비워진다).
    out = pre + b"\x7f" * len(buf)
    pane._xb_until = time.monotonic() + _ARM_SECS
    pane._xb_next_check = 0.0
    pane._xb_own = out                   # 이 프레임은 사용자 입력이 아니다(예약 해제 금지)
    # `/exit` 는 백스페이스가 PTY 에 먼저 들어간 **뒤에** — 같은 쓰기에 묶으면 Claude 가
    # 한 덩어리 입력(붙여넣기)으로 읽어 Enter 가 줄바꿈이 될 수 있다.
    _cancel_send(pane)
    pane._xb_handle = loop.call_later(_STEP_DELAY, _send_exit, pane)
    return out


def scan(server, sess) -> None:
    """예약된 패널이 셸로 돌아왔으면 `exit\\r` 를 1회 쓴다."""
    if server is None or sess is None:
        return
    now = time.monotonic()
    for tab in getattr(sess, "tabs", ()):
        win = getattr(tab, "window", None)
        if win is None:
            continue
        for p in win.panes():
            until = getattr(p, "_xb_until", 0.0)
            if not until:
                continue
            if now > until:
                p._xb_until = 0.0        # 시간 초과 — Claude 가 안 끝났다. 조용히 포기
                continue
            if getattr(p, "_hdr_claude", False):
                continue                 # claude-code 가 아직 종료를 확정하지 않았다
            if now < getattr(p, "_xb_next_check", 0.0):
                continue
            p._xb_next_check = now + _CHECK_GAP
            try:
                exited = server._claude_really_exited(p)
            except Exception:
                exited = False
            if exited:
                p._xb_until = 0.0
                _write(p, b"exit\r")


class _ExitBangPlugin:
    name = "claude-exit-bang"
    description = "Claude 패널에서 exit! — Claude 를 끝내고 셸까지 exit 해 패널(탭)을 닫는다"
    category = "Claude"
    commands = []
    noarg = set()
    completions = []
    command_options = {}

    def pane_init(self, pane):
        pane._xb_until = 0.0
        pane._xb_next_check = 0.0
        pane._xb_own = None
        pane._xb_handle = None
        pane._xb_dirty = False

    def pane_reset(self, pane):
        _disarm(pane)
        pane._xb_own = None
        pane._xb_dirty = False

    def server_input_filter(self, server, pane, data):
        try:
            return filter_input(server, pane, data)
        except Exception:
            return data                  # 이 기능의 결함이 입력 경로를 막지 않는다

    def server_input(self, server, pane, data):
        if pane is None:
            return
        if getattr(pane, "_xb_own", None) is not None and data is pane._xb_own:
            pane._xb_own = None          # 방금 우리가 바꾼 프레임 — 사용자 입력 아님
            return
        pane._xb_own = None
        if getattr(pane, "_xb_until", 0.0):
            _disarm(pane)                # 사용자가 손을 댔다 — `/exit`·셸 exit 예약을 거둔다
        # 줄 단위 «버퍼가 못 따라간 편집» 표시: Enter 가 줄을 끝내면 지우고, 편집 키가
        # 섞이면 그 줄 끝까지 세운다.
        if b"\r" in data:
            pane._xb_dirty = _ambiguous(data[data.rindex(b"\r") + 1:])
        elif _ambiguous(data):
            pane._xb_dirty = True

    def server_paste(self, server, pane, data):
        if pane is None:
            return
        if getattr(pane, "_xb_until", 0.0):
            _disarm(pane)
        pane._xb_dirty = True            # 붙여넣기는 Claude 가 접어 보일 수 있다 — 판정 안 함

    def server_scan(self, server, sess, win):
        scan(server, sess)
        return False


PLUGIN = _ExitBangPlugin()
