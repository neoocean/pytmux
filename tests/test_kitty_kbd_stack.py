"""kitty 키보드 프로토콜 플래그 스택(pytmux-785 S1) — 서버측 패널 상태기계.

스펙(https://sw.kovidgoyal.net/kitty/keyboard-protocol/): push `CSI > f u` · pop
`CSI < n u` · set `CSI = f ; m u`(m 1/2/3) · query `CSI ? u` → `CSI ? flags u`,
메인/대체 화면은 각자 독립 스택, 가득 차면 가장 오래된 것을 밀어낸다.
1단계는 flag 1(disambiguate)만 지원 — 질의 응답은 지원 비트로 마스킹한다.
"""
import harness  # noqa: F401
from pytmuxlib import model
from pytmuxlib.model import Pane


class _FakePty:
    def __init__(self):
        self.written = b""

    def write(self, data):
        self.written += data


def _pane():
    p = Pane(-1, -1, 20, 6, vt_parser="native")
    p.pty = _FakePty()
    return p


def _ask(p):
    p.pty.written = b""
    p.feed(b"\x1b[?u")
    return p.pty.written


async def test_push_pop_query_basics():
    with harness.patched(model, REPLY_TO_CHILD=True):
        p = _pane()
        assert _ask(p) == b"\x1b[?0u"
        p.feed(b"\x1b[>1u")
        assert p.kbd_flags == 1 and _ask(p) == b"\x1b[?1u"
        p.feed(b"\x1b[>u")                      # flags 생략 = 0 push
        assert p.kbd_main == [1, 0] and _ask(p) == b"\x1b[?0u"
        p.feed(b"\x1b[<u")                      # 기본 1개 pop
        assert p.kbd_main == [1]
        p.feed(b"\x1b[<5u")                     # 과다 pop = 비움, 0 아래로 안 간다
        assert p.kbd_main == [] and _ask(p) == b"\x1b[?0u"
        p.feed(b"\x1b[<u")                      # 빈 스택 pop 은 무시
        assert p.kbd_main == []
        # 글자로 새지 않는다
        p.feed(b"\x1b[>1u\x1b[<uZ")
        assert p.screen.display[0].startswith("Z")


async def test_query_reply_is_masked_to_supported_bits():
    """앱이 flag 31 을 청해도 응답은 우리가 지원하는 1 만 — 거짓 광고 금지."""
    with harness.patched(model, REPLY_TO_CHILD=True):
        p = _pane()
        p.feed(b"\x1b[>31u")
        assert _ask(p) == b"\x1b[?1u", _ask(p)
        p.feed(b"\x1b[>30u")                    # 1 비트 없음 → 0
        assert _ask(p) == b"\x1b[?0u"


async def test_set_modes():
    with harness.patched(model, REPLY_TO_CHILD=True):
        p = _pane()
        p.feed(b"\x1b[=1u")                     # 빈 스택에 set → 맨 위 생성
        assert p.kbd_main == [1]
        p.feed(b"\x1b[=4;2u")                   # OR
        assert p.kbd_main == [5]
        p.feed(b"\x1b[=1;3u")                   # AND-NOT
        assert p.kbd_main == [4]
        p.feed(b"\x1b[=2;1u")                   # 교체
        assert p.kbd_main == [2]
        p.feed(b"\x1b[=1;9u")                   # 모르는 mode 는 무시
        assert p.kbd_main == [2]


async def test_stack_overflow_evicts_oldest():
    p = _pane()
    for i in range(Pane.KBD_STACK_MAX + 5):
        p.feed(b"\x1b[>%du" % (i % 32))
    assert len(p.kbd_main) == Pane.KBD_STACK_MAX
    # 가장 오래된 5개(0..4)가 밀려났다 → 맨 앞은 5
    assert p.kbd_main[0] == 5 % 32 and p.kbd_main[-1] == (Pane.KBD_STACK_MAX + 4) % 32


async def test_main_and_alt_stacks_are_separate():
    with harness.patched(model, REPLY_TO_CHILD=True):
        p = _pane()
        p.feed(b"\x1b[>1u")
        p.feed(b"\x1b[?1049h")
        assert p.kbd_flags == 0 and _ask(p) == b"\x1b[?0u"   # alt 는 빈 스택에서 시작
        p.feed(b"\x1b[>1u\x1b[>1u")
        assert p.kbd_alt == [1, 1] and p.kbd_main == [1]
        p.feed(b"\x1b[?1049l")
        assert p.kbd_alt == [], "alt 를 떠나면 그 스택은 버린다"
        assert p.kbd_main == [1] and _ask(p) == b"\x1b[?1u"


async def test_ris_and_respawn_clear_stacks():
    p = _pane()
    p.feed(b"\x1b[>1u\x1b[?1049h\x1b[>1u")
    p.feed(b"\x1bc")
    assert p.kbd_main == [] and p.kbd_alt == []
    p.feed(b"\x1b[>1u")
    p.reinit(-1, -1, 20, 6)
    assert p.kbd_main == [] and p.kbd_alt == [] and p.kbd_flags == 0


async def test_split_across_feed_chunks():
    p = _pane()
    for chunk in (b"\x1b", b"[", b">1", b"u"):
        p.feed(chunk)
    assert p.kbd_main == [1]


async def test_query_reply_gated_off_on_conpty():
    with harness.patched(model, REPLY_TO_CHILD=False):
        p = _pane()
        p.feed(b"\x1b[>1u")
        assert p.kbd_main == [1]                # 상태는 추적하되
        assert _ask(p) == b""                   # 응답은 안 쓴다(앱은 미지원으로 폴백)


async def test_snapshot_roundtrip_and_alt_restore():
    p = _pane()
    p.feed(b"\x1b[>1u\x1b[?1049h\x1b[>1u\x1b[>0u")
    d = p.export_state()
    assert d["kbd_main"] == [1] and d["kbd_alt"] == [1, 0]
    q = _pane()
    q.import_state(d)
    assert q.kbd_main == [1] and q.alt_active and q.kbd_alt == [1, 0]
    # 구 이미지(키 없음)는 빈 스택
    d.pop("kbd_main"); d.pop("kbd_alt")
    r = _pane()
    r.import_state(d)
    assert r.kbd_main == [] and r.kbd_alt == []
    # 쓰레기 값은 걸러진다
    d["kbd_main"] = [1, "x", True, 99]
    s = _pane()
    s.import_state(d)
    assert s.kbd_main == [1, 99 & 31]
