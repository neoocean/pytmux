"""밑줄 종류(SGR 4:N·21)·밑줄 색(58/59)·흐림(2/22) — 파서 → 셀 → 와이어 → 재시작 스냅샷 →
Rich 스타일 (pytmux-784). 와이어 키: uk(2 이중·3 물결·4 점선·5 파선; 없으면 단일) · uc · di."""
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
