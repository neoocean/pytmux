"""«질의를 넘기는 호스트»에서만 DA1·DSR·CPR 에 답한다 — pytmux/pytmux-919 의 순수 오라클(모든 OS).

번들 OpenConsole 1.24 는 시스템 conhost 와 달리 **자식의** DA1(`ESC[c`)·CPR(`ESC[6n`)·DSR
(`ESC[5n`)을 스스로 답하지 않고 우리에게 넘긴다(2026-12-10 실측). 그래서 Windows 에서도 그
pty 가 `forwards_queries is True` 라고 밝힌 패널에는 패널 파서가 그 셋만 답한다. 실 ConPTY
로 재는 것은 `tests/test_conpty_query_answers.py`(Windows 전용)이고, 여기는 판정의 모양을
OS 와 상관없이 못박는다:

  ① 표지가 있는 pty → 셋 다 답한다(`model.REPLY_TO_CHILD` 가 꺼진 Windows 모양에서도).
  ② 표지가 없거나 참이 아닌 pty(시스템 conhost · pywinpty · 시험 대역 · Mock) → 아무것도 안 답한다.
  ③ 표지가 있어도 셋 밖의 답(XTWINOPS)은 Windows 에서 그대로 막힌다(안 재 봤다).
  ⑦ 키보드 질의 둘(kitty `CSI ? u` · XTQMODKEYS `CSI ? 4 m`)은 **표지와 무관하게** Windows 에서도
     답한다(pytmux-893 3회차) — 두 호스트 다 그 둘을 스스로 답하지 않고 넘긴다(이중 답 0 실측).
  ④ DA2·DA3(`CSI > c`·`CSI = c`)은 DA1 이 아니다 — DA1 답(`?6c`)으로 오답하지 않는다.
  ⑤ 의사콘솔 층이 답한 시작 핸드셰이크 질의는 **스트림에서 걷어 낸다** — 남기면 파서가 두 번째로
     답한다. 시한 안에 못 본 늦은 질의도 `ESC[?9001h` 앞이면 걷는다(답은 안 한다).
  ⑥ pty-host 와이어: `spawned`·`list_reply` 의 `fwdq` 칸이 원격 패널의 표지가 된다. 옛 host(칸
     없음)는 False — 모르면 답하지 않는다.
"""
import asyncio
import json

import harness
from pytmuxlib import conpty, model, ptyhost, ptyhostproto as proto
from pytmuxlib.model import Pane
from pytmuxlib.ptyhostclient import PtyHostClient


class _Pty:
    def __init__(self, fwd=None):
        self.written = b""
        if fwd is not None:
            self.forwards_queries = fwd

    def write(self, data):
        self.written += data


def _pane(pty):
    p = Pane(-1, -1, 20, 6, vt_parser="native")
    p.pty = pty
    return p


async def test_forwarding_host_gets_da1_dsr_cpr_answers():
    """① Windows 모양(REPLY_TO_CHILD=False)에서도 표지가 있는 pty 에는 셋 다 답한다."""
    with harness.patched(model, REPLY_TO_CHILD=False):
        p = _pane(_Pty(fwd=True))
        p.feed(b"\x1b[3;5H\x1b[6n")
        assert p.pty.written == b"\x1b[3;5R", p.pty.written
        p.pty.written = b""
        p.feed(b"\x1b[c")
        assert p.pty.written == b"\x1b[?6c", p.pty.written
        p.pty.written = b""
        p.feed(b"\x1b[0c\x1b[5n")
        assert p.pty.written == b"\x1b[?6c\x1b[0n", p.pty.written
        # alt 화면도 같은 배선이다(화면 객체가 새로 생긴다).
        p.pty.written = b""
        p.feed(b"\x1b[?1049h\x1b[2;3H\x1b[6n")
        assert p.pty.written == b"\x1b[2;3R", p.pty.written


async def test_non_forwarding_ptys_answer_nothing():
    """② 표지가 없거나 `True` 가 아닌 pty 는 종전대로 아무것도 안 답한다 — 스스로 답하는 호스트에
    또 답하면 그 두 번째 답이 자식의 키 입력이 된다."""
    from unittest import mock
    with harness.patched(model, REPLY_TO_CHILD=False):
        for pty in (_Pty(), _Pty(fwd=False), _Pty(fwd=1), _Pty(fwd="yes")):
            p = _pane(pty)
            p.feed(b"\x1b[c\x1b[6n\x1b[5n")
            assert pty.written == b"", (vars(pty), pty.written)
        m = mock.MagicMock()
        p = _pane(m)
        p.feed(b"\x1b[c\x1b[6n\x1b[5n")
        assert not m.write.called, m.write.call_args_list


async def test_forwarding_host_other_replies_stay_blocked():
    """③ 표지가 있어도 셋 밖의 답은 Windows 에서 막힌다(XTWINOPS — 키보드 질의 둘은 ⑦)."""
    with harness.patched(model, REPLY_TO_CHILD=False):
        p = _pane(_Pty(fwd=True))
        p.cell_px = (10, 20)             # XTWINOPS 가 답할 수 있게(크기를 안다)
        p.feed(b"\x1b[14t\x1b[16t")
        assert p.pty.written == b"", p.pty.written


async def test_da2_da3_are_not_answered_as_da1():
    """④ `CSI > c`(DA2)·`CSI = c`(DA3)에 DA1 답을 하지 않는다 — 번들은 그 둘도 넘긴다."""
    with harness.patched(model, REPLY_TO_CHILD=True):
        p = _pane(_Pty())
        p.feed(b"\x1b[>c\x1b[>0c\x1b[=c\x1b[=0c")
        assert p.pty.written == b"", p.pty.written
        p.feed(b"\x1b[c")                       # 대조군: DA1 은 그대로 답한다
        assert p.pty.written == b"\x1b[?6c", p.pty.written


def _fake_conpty(head: bytes, strip: bool):
    cp = object.__new__(conpty._ConPty)
    cp._head = head
    cp._hs_strip = strip
    cp._read = None                     # head 다음 read 는 EOF(b"")
    return cp


async def test_late_handshake_query_is_stripped_before_9001h_only():
    """⑤ 시한 뒤 온 핸드셰이크 질의는 `ESC[?9001h` 앞에서만 걷고, 그 뒤(자식의 것)는 남긴다."""
    hs = b"\x1b[1t\x1b[c\x1b[?1004h\x1b[?9001h"
    cp = _fake_conpty(hs + b"hi\x1b[c", strip=True)
    assert cp.read() == b"\x1b[1t\x1b[?1004h\x1b[?9001hhi\x1b[c"
    assert cp._hs_strip is False
    # 걷기가 꺼져 있으면(답한 경우 · 시스템 호스트) 바이트를 건드리지 않는다.
    cp = _fake_conpty(hs, strip=False)
    assert cp.read() == hs
    # 질의 없이 지나간 핸드셰이크 — 걷기를 끝내고 아무것도 안 뺀다.
    cp = _fake_conpty(b"\x1b[?9001hab\x1b[0c", strip=True)
    assert cp.read() == b"\x1b[?9001hab\x1b[0c" and cp._hs_strip is False
    # 앞머리만 온 read: 질의를 걷고 끝낸다(호스트는 한 번만 묻는다).
    cp = _fake_conpty(b"\x1b[1t\x1b[0c", strip=True)
    assert cp.read() == b"\x1b[1t" and cp._hs_strip is False


async def test_find_handshake_query_earliest():
    assert conpty._find_handshake_query(b"x\x1b[0cy\x1b[c") == (1, 5)
    assert conpty._find_handshake_query(b"\x1b[?6c") is None


async def test_ptyhost_wire_carries_fwdq_per_pane():
    """⑥ host 가 `spawned`·`list_reply` 에 `fwdq` 를 싣고, 클라 프록시가 그것을 표지로 쓴다."""
    loop = asyncio.get_event_loop()
    host = ptyhost.PtyHost(loop)

    class _W:
        def __init__(self):
            self.buf = b""

        def write(self, b):
            self.buf += b

        async def drain(self):
            pass

    for fwd, want in ((True, True), (False, False), (None, False)):
        w = _W()
        host._writer = w
        host.panes[7] = ptyhost._PaneEntry(7, _Pty(fwd=fwd), 80, 24, 123)
        await host._reply_spawned(7)
        msg = json.loads(w.buf[proto._LEN.size + 1:].decode("utf-8"))
        assert msg["op"] == "spawned", msg
        assert ("fwdq" in msg) is want and msg.get("fwdq", False) is want, (fwd, msg)
    host.panes.clear()
    host._writer = None

    c = PtyHostClient(loop)
    c._dispatch_json({"op": "spawned", "pane": 1, "pid": 10, "fwdq": True})
    c._dispatch_json({"op": "spawned", "pane": 2, "pid": 11})              # 옛 host
    c._dispatch_json({"op": "spawned", "pane": 3, "pid": 12, "fwdq": "1"})  # 참이 아닌 값
    assert c.make_pane(1, 80, 24).forwards_queries is True
    assert c.make_pane(2, 80, 24).forwards_queries is False
    assert c.make_pane(3, 80, 24).forwards_queries is False
    assert c.make_pane(9, 80, 24).forwards_queries is False                # spawned 전
    # 재연결(서버 재시작)은 list_reply 로 다시 세운다.
    c2 = PtyHostClient(loop)
    c2._dispatch_json({"op": "list_reply", "panes": [
        {"pane": 1, "pid": 10, "alive": True, "fwdq": True},
        {"pane": 2, "pid": 11, "alive": True}]})
    assert c2.make_pane(1, 80, 24).forwards_queries is True
    assert c2.make_pane(2, 80, 24).forwards_queries is False
    # 원격 패널을 단 Pane 도 같은 판정을 탄다.
    with harness.patched(model, REPLY_TO_CHILD=False):
        sent = []
        rp = c.make_pane(1, 80, 24)
        rp.write = lambda d: sent.append(d)
        p = _pane(rp)
        p.feed(b"\x1b[6n")
        assert sent == [b"\x1b[1;1R"], sent


async def test_handshake_peek_skips_when_a_reader_is_already_blocked():
    """⑤' spawn 전에 다른 스레드가 블로킹 read 를 걸어 두었으면 엿보지 않는다 — 동기 핸들의 I/O 는
    직렬화돼 엿보기가 그 read 뒤에서 멈춘다(2026-12-10 실측 교착). 답하지 않고 질의만 걷는다."""
    cp = object.__new__(conpty._ConPty)
    cp._handshake_pending = True
    cp._read_busy = True
    cp._answer_handshake_da1(wait_s=5.0)       # 엿봤다면 POSIX 에서는 `_k32` 가 없어 터진다
    assert cp.handshake_da1 == "reader_busy" and cp._hs_strip is True
    assert cp._handshake_pending is False


async def test_kbd_queries_are_answered_on_windows_on_both_host_kinds():
    """⑦ Windows 모양에서 키보드 질의 둘은 시스템(표지 없음)·번들(표지) 두 판정 경로 다 **한 벌씩**
    답하고, 나머지 규칙(DA1·CPR·DSR 은 표지가 있을 때만 · XTWINOPS 는 막힘)은 그대로다."""
    with harness.patched(model, REPLY_TO_CHILD=False):
        for fwd in (None, True):
            pty = _Pty(fwd=fwd)
            p = _pane(pty)
            p.cell_px = (10, 20)
            p.feed(b"\x1b[>5u\x1b[>4;2m")
            assert pty.written == b"", pty.written           # 설정은 답이 없다
            p.feed(b"\x1b[?u\x1b[?4m")
            assert pty.written == b"\x1b[?5u\x1b[>4;2m", (fwd, pty.written)
            pty.written = b""
            p.feed(b"\x1b[3;5H\x1b[c\x1b[6n\x1b[5n\x1b[14t")
            want = b"\x1b[?6c\x1b[3;5R\x1b[0n" if fwd else b""
            assert pty.written == want, (fwd, pty.written)
            pty.written = b""
            p.feed(b"\x1b[?5u\x1b[?0u\x1b[?4;2m")                # 답 모양 — 질의가 아니다(3회차 ①)
            assert pty.written == b"", (fwd, pty.written)
