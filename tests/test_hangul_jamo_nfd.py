"""조합형(NFD) 한글 자모가 **한 칸에 한 음절로** 선다 — pytmux-905 상시 오라클.

# 무엇을 재나

macOS 의 `ls`·Finder 는 파일명을 NFD 로 낸다 — `각` 이 `U+1100 U+1161 U+11A8`(초성·중성·
종성) 세 글자로 온다. 중성(U+1160–U+11A7)·종성(U+11A8–U+11FF)은 **폭 0 인데 범주가 `Lo`**
라 결합 문자 판정(`Mn`·`Me`·`Cf`)에 안 들었고, 그래서 격자에는 초성 `ᄀ` 만 남고 나머지가
**버려졌다**(pytmux-895 의 libghostty-vt 칸 대조에서 발견 · 888 이전 판도 같았다).

기대: 현대 한글은 NFC 음절 한 글자(`각`)가 2칸 셀 하나에 들고, NFC 로 안 합쳐지는 옛한글은
**자모째** 한 셀에 든다. 서버 격자 · 행 직렬화 · 정본 클라 합성을 다 문다 — 러스트 쪽은
`client/crates/proto/tests/cluster_conformance.rs` 가 `gen_clusters.py` 의 옛한글 표본으로 잰다.
"""
import unicodedata

import harness  # noqa: F401  (경로 설정)
from pytmuxlib import cellwidth
from pytmuxlib.model import Pane
from pytmuxlib.nativescreen import NativeScreen

GAK_NFD = "각"          # 각
NEO_NFD = "너"                # 너
HANGUL_NFD = unicodedata.normalize("NFD", "한글")
#: 옛한글 — 아래아(U+119E)는 NFC 로 음절이 안 된다.
OLD = "ᄀᆞᆨ"
#: 확장 B 자모(U+D7B0–U+D7FF) — 같은 부류(폭 0 · `Lo`)다.
OLD_EXT_B = "ᄀힰ"


def _cells(screen, y=0):
    cells = [screen.buffer[y][x].data for x in range(screen.columns)]
    while cells and cells[-1] == " ":
        cells.pop()
    return cells


def _grid(text, cols=16):
    screen = NativeScreen(cols, 3)
    screen.draw(text)
    return _cells(screen)


def _pane(chunks, cols=16, rows=3):
    """진짜 `Pane.feed`(토크나이저·UTF-8 증분 복호 포함)에 조각째 먹인다."""
    pane = Pane(0, -1, cols, rows)
    for c in chunks:
        pane.feed(c)
    return pane


async def test_nfd_syllables_become_one_nfc_cell():
    """초성+중성(+종성)이 NFC 음절 **한 셀**(뒤칸 하나)이 된다 — 닫는 `|` 가 대조군 자리."""
    assert _grid("|" + GAK_NFD + "|") == ["|", "각", "", "|"], _grid("|" + GAK_NFD + "|")
    assert _grid("|" + NEO_NFD + "|") == ["|", "너", "", "|"], _grid("|" + NEO_NFD + "|")
    assert _grid("|" + HANGUL_NFD + "|") == ["|", "한", "", "글", "", "|"], \
        _grid("|" + HANGUL_NFD + "|")
    # ⛔ 대조군 — 완성형은 종전 그대로다(이 수정이 완성형을 건드리면 안 된다).
    assert _grid("|각|너|한글|") == ["|", "각", "", "|", "너", "", "|",
                                     "한", "", "글", "", "|"]
    # 같은 화면 — NFD 와 완성형이 칸 하나까지 같다.
    assert _grid("|" + GAK_NFD + "|" + NEO_NFD + "|" + HANGUL_NFD + "|") \
        == _grid("|각|너|한글|")


async def test_old_hangul_keeps_the_whole_jamo_cluster_in_one_cell():
    """NFC 로 안 합쳐지는 옛한글은 **자모째** 한 셀에 든다 — 버리지도 칸을 더 쓰지도 않는다."""
    assert unicodedata.normalize("NFC", OLD) == OLD, "표본이 옛한글이 아니다"
    assert _grid("|" + OLD + "|") == ["|", OLD, "", "|"], _grid("|" + OLD + "|")
    assert _grid("|" + OLD_EXT_B + "|") == ["|", OLD_EXT_B, "", "|"], \
        _grid("|" + OLD_EXT_B + "|")
    # 줄의 시각 폭 — 군집 하나 = 2칸(클라가 같은 함수로 잰다).
    assert cellwidth.line_cells("|" + OLD + "|") == 4
    assert cellwidth.cluster_cells(OLD) == 2


async def test_jamo_split_across_feed_slices_still_join():
    """자모가 **다른 feed 조각**으로 와도 붙는다 — 코드포인트 경계 · UTF-8 바이트 한가운데."""
    whole = ("|" + GAK_NFD + "|" + HANGUL_NFD + "|").encode()
    want = _cells(_pane([whole]).screen)
    assert want == ["|", "각", "", "|", "한", "", "글", "", "|"], want
    # 코드포인트마다 한 조각.
    per_cp = [ch.encode() for ch in ("|" + GAK_NFD + "|" + HANGUL_NFD + "|")]
    assert _cells(_pane(per_cp).screen) == want
    # 바이트마다 한 조각(중성의 UTF-8 세 바이트가 갈린다).
    per_byte = [whole[i:i + 1] for i in range(len(whole))]
    assert _cells(_pane(per_byte).screen) == want


async def test_jamo_after_a_syllable_that_wrapped_attaches_on_the_next_line():
    """초성이 줄 끝에서 **다음 줄로 넘어가면** 중성·종성도 그 칸에 붙는다.

    ① 초성이 마지막 두 칸에 딱 맞으면 그 줄에 머물고 커서가 줄 끝(cols)에 있다 —
       중성은 연속 칸을 건너 그 초성에 붙어야 한다.
    ② 초성이 한 칸에 안 들어가면 다음 줄로 넘어간다 — 중성은 다음 줄의 그 칸에 붙는다.
    """
    p = _pane(["abc".encode(), GAK_NFD.encode(), b"Z"], cols=5)
    assert _cells(p.screen, 0) == ["a", "b", "c", "각", ""], _cells(p.screen, 0)
    assert _cells(p.screen, 1) == ["Z"], _cells(p.screen, 1)
    p = _pane(["abcd".encode(), GAK_NFD.encode(), b"Z"], cols=5)
    assert _cells(p.screen, 0) == ["a", "b", "c", "d"], _cells(p.screen, 0)
    assert _cells(p.screen, 1) == ["각", "", "Z"], _cells(p.screen, 1)
    # 초성이 넘어간 뒤 중성이 **다른 조각**으로 와도 같다.
    p = _pane(["abcdᄀ".encode(), "ᅡ".encode(), "ᆨZ".encode()], cols=5)
    assert _cells(p.screen, 1) == ["각", "", "Z"], _cells(p.screen, 1)


async def test_the_row_carries_the_nfc_syllable_to_both_clients():
    """행 직렬화(두 클라가 받는 것)가 NFC 음절을 싣고, 정본 클라 합성도 대조군과 같은 칸에
    닫는 `|` 를 세운다 — 옛한글 군집도 칸을 더 먹지 않는다."""
    pane = _pane([("|" + GAK_NFD + "|").encode(), b"\r\n", ("|" + OLD + "|").encode()])
    rows, _cur = pane.render(False)
    text0 = "".join(run[0] for run in rows[0])
    text1 = "".join(run[0] for run in rows[1])
    assert text0.startswith("|각|"), ascii(text0)
    assert text1.startswith("|" + OLD + "|"), ascii(text1)

    from test_client import _with_app

    async def body(app, pilot, srv):
        pid = 7
        cols = 12
        app.layout = {"panes": [{"id": pid, "x": 0, "y": 1, "w": cols, "h": 4,
                                 "mouse": 0, "active": True}],
                      "dividers": [], "active": pid,
                      "cols": cols, "rows": 6}
        app._dispatch({"t": "screen", "pane": pid,
                       "rows": [[["|한|", {}]], [[text0, {}]], [[text1, {}]]],
                       "cursor": None})
        app._composite()

        def closing(y):
            row = app.view._cells[1 + y][:cols]
            return [i for i, (ch, _st) in enumerate(row) if ch == "|"]

        assert closing(0) == [0, 3], f"대조군이 틀렸다 — 오라클이 공허하다: {closing(0)}"
        assert closing(1) == closing(0), f"NFC 음절 줄이 밀렸다: {closing(1)}"
        assert closing(2) == closing(0), f"옛한글 군집이 칸을 더 먹었다: {closing(2)}"
        grid2 = "".join(ch for ch, _st in app.view._cells[3][:cols])
        assert OLD in grid2, f"옛한글 자모가 클라 격자에서 사라졌다: {ascii(grid2)}"

    await _with_app(body, size=(20, 10))
