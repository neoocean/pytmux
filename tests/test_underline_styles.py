"""밑줄 종류(SGR 4:N·21)·밑줄 색(58/59)·흐림(2/22) — 파서 → 셀 → 와이어 → 재시작 스냅샷 →
Rich 스타일 (pytmux-784). 와이어 키: uk(2 이중·3 물결·4 점선·5 파선; 없으면 단일) · uc · di."""
import contextlib

import harness  # noqa: F401 (경로 설정)
from pytmuxlib.clientutil import make_style
from pytmuxlib.model import Pane


def _styles(seq: bytes):
    pane = Pane(-1, -1, 40, 2)
    pane.feed(seq)
    rows, _ = pane.render(True)
    return {t.strip(): st for t, st in rows[0] if t.strip()}


async def test_underline_kinds_reach_the_wire():
    got = _styles(b"\x1b[4:1ma\x1b[4:2mb\x1b[4:3mc\x1b[4:4md\x1b[4:5me\x1b[4:0mf\x1b[21mg")
    assert got["a"] == {"un": 1}
    assert got["b"] == {"un": 1, "uk": 2}
    assert got["c"] == {"un": 1, "uk": 3}
    assert got["d"] == {"un": 1, "uk": 4}
    assert got["e"] == {"un": 1, "uk": 5}
    assert got["f"] == {}
    assert got["g"] == {"un": 1, "uk": 2}, "SGR 21 = 이중 밑줄"


async def test_sgr_24_clears_kind_and_underline_color():
    st = _styles(b"\x1b[4:3;58;5;196mA\x1b[24mB")
    assert st["A"].get("uk") == 3 and st["A"].get("uc")
    assert st["B"] == {}


async def test_underline_color_all_forms_and_reset():
    st = _styles(b"\x1b[4;58;5;196mA\x1b[0m\x1b[4;58:2::1:2:3mB\x1b[0m"
                 b"\x1b[4;58;2;4;5;6mC\x1b[59mD\x1b[0m")
    assert st["A"]["uc"] == "#ff0000"
    assert st["B"]["uc"] == "#010203"
    assert st["C"]["uc"] == "#040506"
    assert st["D"] == {"un": 1}, "SGR 59 = 밑줄 색 기본"


async def test_dim_and_22_reset():
    st = _styles(b"\x1b[1;2mA\x1b[22mB\x1b[2mC\x1b[0mD")
    assert st["A"] == {"bo": 1, "di": 1}
    assert st["B"] == {}, "SGR 22 는 굵게와 흐림을 함께 푼다"
    assert st["C"] == {"di": 1}
    assert st["D"] == {}


async def test_restart_snapshot_round_trips_new_attributes():
    p = Pane(1234, -1, 40, 4)
    p.feed(b"\x1b[4:3;58;2;9;8;7mcurly\x1b[0m \x1b[2mdim\x1b[0m \x1b[4:5mdash\x1b[0m\r\n")
    q = Pane(1234, -1, 40, 4)
    q.import_state(p.export_state())
    row = q.render(True)[0][0]
    assert row == p.render(True)[0][0]
    assert any(s.get("uk") == 3 and s.get("uc") == "#090807" for _, s in row)
    assert any(s.get("di") for _, s in row)
    assert any(s.get("uk") == 5 for _, s in row)
    assert q._export_screen() == p._export_screen()


async def test_make_style_degrades_gracefully():
    assert make_style({"un": 1}).underline is True
    dbl = make_style({"un": 1, "uk": 2})
    assert dbl.underline2 is True and not dbl.underline
    for k in (3, 4, 5):                         # 물결·점·파선은 단일 밑줄로 접는다
        st = make_style({"un": 1, "uk": k, "uc": "#ff0000"})
        assert st.underline is True and not st.underline2
    assert make_style({"di": 1}).dim is True
    assert not make_style({"bo": 1}).dim


async def test_plain_attributes_keep_the_old_wire_shape():
    """새 키는 쓸 때만 실린다 — 평범한 밑줄·굵게는 예전 와이어와 바이트 동일."""
    assert _styles(b"\x1b[1;4mA")["A"] == {"bo": 1, "un": 1}


# ── 옛 클라 호환(관문) ───────────────────────────────────────────────────────
# 아래는 pytmux-784 **직전** 정본 클라의 `make_style`(depot clientutil.py#124)을 얼린 사본이다
# — 그 클라가 새 서버의 와이어를 받으면 무엇을 그리는지를 재려면 그 코드가 있어야 한다.
# 캐시는 뺐다(동작에 영향 없음). 이 사본은 **고치지 않는다** — 옛 클라는 이미 배포돼 있다.

def _old_make_style(d):
    from rich.style import Style
    from pytmuxlib.clientutil import DEFAULT_STYLE, _rich_color
    if not d or not isinstance(d, dict):
        return DEFAULT_STYLE
    try:
        tuple(sorted(d.items()))
    except TypeError:
        return DEFAULT_STYLE
    attrs = dict(bold=bool(d.get("bo")), italic=bool(d.get("it")),
                 underline=bool(d.get("un")), reverse=bool(d.get("rv")),
                 strike=bool(d.get("st")))
    try:
        return Style(color=_rich_color(d.get("f")), bgcolor=_rich_color(d.get("b")), **attrs)
    except Exception:
        return Style(**attrs)


_GATE = b"\x1b[4:3mcurly\x1b[0m \x1b[58;5;196;4mred\x1b[0m \x1b[2mdim\x1b[0m"


async def test_old_client_reads_the_gate_printf_as_plain_underline_and_plain_text():
    """새 서버 + 옛 클라: 모르는 칸(uk·uc·di)은 무시되고 아는 칸은 그대로 산다 —
    물결·빨간 밑줄은 평범한 밑줄로, 흐림은 보통 글자로 접힌다(죽지도, 스타일을 잃지도 않는다)."""
    st = _styles(_GATE)
    assert st["curly"].get("uk") == 3 and st["red"].get("uc") and st["dim"].get("di"), st
    old = {k: _old_make_style(v) for k, v in st.items()}
    assert old["curly"].underline is True and old["red"].underline is True
    assert old["dim"].underline is not True and old["dim"].bold is not True
    # 옛 클라가 본 것 = 새 칸을 떼어 낸 와이어를 본 것과 같다(무시 = 없는 셈).
    # (빈 dict 는 DEFAULT_STYLE — 속성이 None 인 Style 이라 == 대신 보이는 속성으로 잰다.)
    def seen(s):
        return (bool(s.bold), bool(s.italic), bool(s.underline), bool(s.reverse),
                bool(s.strike), s.color, s.bgcolor)
    new_keys = {"uk", "uc", "di"}
    for k, v in st.items():
        stripped = {a: b for a, b in v.items() if a not in new_keys}
        assert seen(_old_make_style(v)) == seen(_old_make_style(stripped)), k


async def test_current_client_ignores_keys_it_does_not_know_yet():
    """같은 약속을 앞으로도 — 지금 클라도 다음 서버가 더할 칸을 무시한다."""
    base = {"un": 1, "uk": 3, "uc": "#ff0000", "di": 1, "f": "red"}
    assert make_style({**base, "zz": 7}) == make_style(base)
    odd = make_style({"un": 1, "uk": "wavy", "bo": 1})
    assert odd.underline is True and odd.bold is True


# ── pytmux-973: 받는 호스트 단말에는 확장 밑줄을 그대로 내보낸다 ─────────────────────

def _rendered(d):
    """셀 스타일 하나를 Textual 이 호스트 단말에 쓰는 바이트로."""
    from rich.segment import Segment
    from textual.strip import Strip
    from rich.console import Console
    return Strip([Segment("ab", make_style(d))]).render(Console(color_system="truecolor"))


@contextlib.contextmanager
def _strip_restored():
    """`Strip` 의 render_style 설치를 이 블록 동안만 — `__dict__` 항목을 그대로 되돌린다
    (`harness.patched` 는 getattr 로 저장해 classmethod 대신 묶인 메서드를 되돌려 놓는다)."""
    from textual.strip import Strip
    keys = ("render_style", "_pytmux_ext_underline")
    saved = {k: Strip.__dict__[k] for k in keys if k in Strip.__dict__}
    if "_pytmux_ext_underline" in saved:
        del Strip._pytmux_ext_underline      # 앞서 설치된 적이 있어도 이 블록은 새로 설치한다
    try:
        yield
    finally:
        for k in keys:
            if k in saved:
                setattr(Strip, k, saved[k])
            elif k in Strip.__dict__:
                delattr(Strip, k)


def test_client_mount_installs_it():
    """호출부 오라클 — 판정·렌더만 재면 마운트의 설치 한 줄을 지워도 초록이다. 헤드리스에서는
    설치를 건너뛰므로(시험 상자의 TERM 이 갈라도 골든이 안 갈리게) 소스로 잰다."""
    import inspect
    from pytmuxlib import client
    src = inspect.getsource(client)
    mount = src[src.index("async def on_mount(self):"):]
    mount = mount[:mount.index("\n        async def ", 10) if "\n        async def " in mount[10:] else None]
    assert "install_extended_underline()" in mount, "on_mount 가 확장 밑줄을 안 켠다"


def test_extended_underline_host_detection():
    from pytmuxlib.clientutil import extended_underline_host as host
    assert host({"TERM_PROGRAM": "ghostty"}) and host({"TERM": "xterm-ghostty"})
    assert host({"TERM": "xterm-kitty"}) and host({"TERM_PROGRAM": "WezTerm"})
    # 대조군 — 모르는 단말·Windows Terminal·Apple Terminal 은 종전대로 접는다
    for env in ({}, {"TERM": "xterm-256color"}, {"WT_SESSION": "x"},
                {"TERM_PROGRAM": "Apple_Terminal"}):
        assert not host(env), env
    assert host({"PYTMUX_EXT_UNDERLINE": "1"}) and not host(
        {"TERM_PROGRAM": "ghostty", "PYTMUX_EXT_UNDERLINE": "0"})


def test_unknown_host_output_is_byte_identical():
    """알려지지 않은 단말에서는 설치가 아무것도 안 하고, 출력이 종전 그대로다."""
    from textual.strip import Strip
    from pytmuxlib import clientutil
    cells = [{"un": 1, "uk": k, "uc": "#ff0000"} for k in (1, 2, 3, 4, 5)]
    before = [_rendered(d) for d in cells]
    with harness.patched(clientutil, _ext_underline=False), _strip_restored():
        assert clientutil.install_extended_underline({"TERM": "xterm-256color"}) is False
        assert [_rendered(d) for d in cells] == before
    assert all("4:" not in b and "58:" not in b for b in before), before


def test_known_host_emits_kind_and_color_and_resets():
    from textual.strip import Strip
    from pytmuxlib import clientutil
    with harness.patched(clientutil, _ext_underline=False), _strip_restored():
        clientutil._style_cache.clear()
        try:
            assert clientutil.install_extended_underline({"TERM_PROGRAM": "ghostty"}) is True
            curly = _rendered({"un": 1, "uk": 3, "uc": "#090807"})
            assert "\x1b[4:3m\x1b[58:2::9:8:7mab\x1b[0m" in curly, repr(curly)
            assert "\x1b[4:4mab" in _rendered({"un": 1, "uk": 4})
            assert "\x1b[4:5mab" in _rendered({"un": 1, "uk": 5})
            # 단일·이중 밑줄은 종류 SGR 없이 색만
            single = _rendered({"un": 1, "uc": "#ff0000"})
            assert "4:" not in single and "\x1b[58:2::255:0:0mab" in single, repr(single)
            # 밑줄이 아니면 uc 가 있어도 아무것도 안 붙는다 · 잘못된 색은 버린다
            assert "58:" not in _rendered({"uc": "#ff0000"})
            assert "58:" not in _rendered({"un": 1, "uc": "red;1m"})
            # 끝의 SGR 0 이 58 까지 풀므로 옆 칸으로 색이 새지 않는다
            assert curly.endswith("\x1b[0m")
        finally:
            clientutil._style_cache.clear()
