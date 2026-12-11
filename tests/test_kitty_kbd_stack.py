"""kitty 키보드 프로토콜 플래그 스택(pytmux-785 S1) — 서버측 패널 상태기계.

스펙(https://sw.kovidgoyal.net/kitty/keyboard-protocol/): push `CSI > f u` · pop
`CSI < n u` · set `CSI = f ; m u`(m 1/2/3) · query `CSI ? u` → `CSI ? flags u`,
메인/대체 화면은 각자 독립 스택, 가득 차면 가장 오래된 것을 밀어낸다.
지원 비트는 1(disambiguate)·4(대체 키 · pytmux-893) — 질의 응답은 지원 비트로 마스킹한다.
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
    """앱이 flag 31 을 청해도 응답은 우리가 지원하는 1|4 만 — 거짓 광고 금지(pytmux-893 에서 4 추가)."""
    with harness.patched(model, REPLY_TO_CHILD=True):
        p = _pane()
        p.feed(b"\x1b[>31u")
        assert _ask(p) == b"\x1b[?5u", _ask(p)
        assert p.kbd_flags == 5
        p.feed(b"\x1b[>30u")                    # 1 비트 없음 → 4 만(클라는 1 없이 4 면 레거시)
        assert _ask(p) == b"\x1b[?4u"
        p.feed(b"\x1b[>10u")                    # 2·8 — 아직 안 지원 → 0
        assert _ask(p) == b"\x1b[?0u"
        p.feed(b"\x1b[>5u")                     # Claude Code 가 실제로 청하는 값(pytmux-893 실측)
        assert _ask(p) == b"\x1b[?5u" and p.kbd_flags == 5


# ── xterm modifyOtherKeys(pytmux-893) — `CSI > 4 ; v m` · `CSI > 4 m` · `CSI ? 4 m` ──────────
def _ask_mok(p):
    p.pty.written = b""
    p.feed(b"\x1b[?4m")
    return p.pty.written


async def test_modify_other_keys_set_reset_query():
    with harness.patched(model, REPLY_TO_CHILD=True):
        p = _pane()
        assert p.mok == 0 and _ask_mok(p) == b"\x1b[>4;0m"
        p.feed(b"\x1b[>4;2m")
        assert p.mok == 2 and _ask_mok(p) == b"\x1b[>4;2m"
        p.feed(b"\x1b[>4m")                     # 값 생략 = 초기값(0)
        assert p.mok == 0
        p.feed(b"\x1b[>4;2m\x1b[>4;0m")         # Neovim 이 나갈 때 내는 꼴
        assert p.mok == 0
        p.feed(b"\x1b[>4;1m")                   # 레벨 1 은 인코딩하지 않는다 → 0 으로 접고 그렇게 답한다
        assert p.mok == 0 and _ask_mok(p) == b"\x1b[>4;0m"
        p.feed(b"\x1b[>4;3m")
        assert p.mok == 0
        p.feed(b"\x1b[>4;2m\x1b[>1;2m\x1b[>0m")  # 리소스 4 밖은 무시(값을 건드리지 않는다)
        assert p.mok == 2
        p.pty.written = b""
        p.feed(b"\x1b[?1m")                     # 리소스 4 밖의 질의엔 답하지 않는다
        assert p.pty.written == b""
        assert p.screen.display[0].strip() == "", "글자로 샜다"


async def test_modify_other_keys_is_not_per_screen_and_ris_respawn_clear_it():
    p = _pane()
    p.feed(b"\x1b[>4;2m\x1b[?1049h")
    assert p.mok == 2, "xterm 자원 하나 — alt 화면 진입이 지우지 않는다"
    p.feed(b"\x1b[?1049l")
    assert p.mok == 2
    p.feed(b"\x1bc")                            # RIS
    assert p.mok == 0
    p.feed(b"\x1b[>4;2m")
    p.reinit(-1, -1, 20, 6)                     # 새 셸
    assert p.mok == 0


async def test_modify_other_keys_snapshot_roundtrip_and_old_snapshot():
    p = _pane()
    p.feed(b"\x1b[>4;2m")
    d = p.export_state()
    assert d["mok"] == 2
    q = _pane()
    q.import_state(d)
    assert q.mok == 2
    d.pop("mok")                                # 옛 서버의 스냅샷 = 칸 없음 → 0
    r = _pane()
    r.import_state(d)
    assert r.mok == 0
    d["mok"] = 7                                # 우리가 안 내는 값 → 0
    r.import_state(d)
    assert r.mok == 0


async def test_kbd_queries_are_answered_on_conpty_but_other_replies_stay_blocked():
    """pytmux-893 3회차 ②: Windows(ConPTY) 모양에서도 키보드 질의 둘에는 답한다 — 두 호스트 다 그 둘을
    스스로 답하지 않고 넘기므로 이중 답이 없다. DA1 같은 나머지 답은 종전대로 막힌다(919 표지 없음)."""
    with harness.patched(model, REPLY_TO_CHILD=False):
        p = _pane()
        p.feed(b"\x1b[>5u\x1b[>4;2m")
        assert p.mok == 2 and _ask_mok(p) == b"\x1b[>4;2m"
        assert _ask(p) == b"\x1b[?5u"
        p.pty.written = b""
        p.feed(b"\x1b[c\x1b[6n")
        assert p.pty.written == b"", p.pty.written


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


async def test_query_reply_reaches_the_child_on_conpty_too():
    """종전(785)에는 Windows 에서 `?u` 에 답하지 않아 앱이 미지원으로 폴백했다 — Claude Code 는 그래서
    Windows 에서 kitty 를 영영 안 켰다. pytmux-893 3회차 ②에서 연다(근거 = `Pane._reply_to_child`)."""
    with harness.patched(model, REPLY_TO_CHILD=False):
        p = _pane()
        p.feed(b"\x1b[>1u")
        assert p.kbd_main == [1]
        assert _ask(p) == b"\x1b[?1u"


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


# ── 질의 모양은 엄격하다 — 답이 다시 질의가 되는 고리(pytmux-893 3회차) ─────────────────────────
# 실측(Windows · 번들 호스트 · 답을 연 사본): 앱이 `?u` 를 묻고 안 읽고 끝나 답 `ESC[?0u` 가 cmd 줄에
# 박히면, cmd 가 오류문에 그 원시 ESC 를 다시 찍고 → 파서가 그것을 질의로 읽어 또 답했다. 플랫폼과
# 무관한 성질이라 REPLY_TO_CHILD=True 로 잰다.
async def test_reply_shapes_are_not_queries_so_replies_do_not_loop():
    with harness.patched(model, REPLY_TO_CHILD=True):
        p = _pane()
        p.feed(b"\x1b[>5u\x1b[>4;2m")
        assert _ask(p) == b"\x1b[?5u" and _ask_mok(p) == b"\x1b[>4;2m"   # 정상 질의(대조군)
        for echoed in (b"\x1b[?0u", b"\x1b[?5u", b"\x1b[?1;2u", b"\x1b[?4;2m", b"\x1b[?4;0m"):
            p.pty.written = b""
            p.feed(echoed)
            assert p.pty.written == b"", (echoed, p.pty.written)
        # 고리 재현: 답을 그대로 다시 먹인다(cmd 오류문이 하는 일) — 두 번째 답이 없어야 한다.
        reply = _ask(p) + _ask_mok(p)
        p.pty.written = b""
        p.feed(b"'" + reply + b"echo' is not recognized\r\n")
        assert p.pty.written == b"", p.pty.written
        assert p.kbd_flags == 5 and p.mok == 2, "답 모양이 상태를 건드렸다"
        assert "?" not in "".join(p.screen.display), "답 모양이 글자로 샜다"
