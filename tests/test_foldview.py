"""프롬프트 블록 접기 — 행 좌표·스크롤 앵커·요약 줄의 계약을 잰다."""
import harness  # noqa: F401 (경로 설정)
from pytmuxlib import foldview
from pytmuxlib.cellwidth import line_cells


def test_block_ranges_convert_exclusive_end():
    blocks = [
        {"start": 1, "end": 4, "cmd": "a"},
        {"start": 4, "cmd": "b"},
        {"start": 9, "cmd": "c"},
    ]
    assert foldview.block_ranges(blocks, 12) == [(1, 3), (4, 8), (9, 11)]


def test_block_ranges_skip_invalid_rows():
    blocks = [
        None,
        {"start": -1, "cmd": "a"},
        {"start": False, "cmd": "b"},
        {"start": 2, "cmd": "c"},
        {"start": 3, "end": 3, "cmd": "d"},
        {"start": 4, "end": "5", "cmd": "e"},
        {"start": 5, "end": 99, "cmd": "f"},
        {"start": 6, "end": 8, "cmd": "g"},
        {"start": 12, "cmd": "h"},
    ]
    assert foldview.block_ranges(blocks, 12) == [(2, 5), (6, 7)]
    assert foldview.block_ranges(blocks, 0) == []


def test_fold_map_and_display_index():
    dmap = foldview.fold_map(20, [(11, 14)])
    assert len(dmap) == 17
    assert dmap[10:13] == [(10, 10), (11, 14), (15, 15)]
    assert [foldview.display_index(dmap, r) for r in range(10, 16)] == [
        10, 11, 11, 11, 11, 12,
    ]
    assert foldview.display_index(dmap, -1) is None
    assert foldview.display_index(dmap, 20) is None


def test_fold_map_keeps_adjacent_blocks_separate():
    dmap = foldview.fold_map(8, [(5, 7), (1, 4)])
    assert dmap == [(0, 0), (1, 4), (5, 7)]


def test_fold_map_normalizes_overlaps_and_panel_edges():
    folded = [(6, 12), (1, 3), (-3, 1), (4, 2), (-7, -5), (10, 15)]
    assert foldview.fold_map(9, folded) == [(0, 3), (4, 4), (5, 5), (6, 8)]
    assert foldview.fold_map(0, folded) == []
    assert foldview.display_index([], 0) is None


def test_viewport_uses_display_rows_for_tall_block():
    dmap = foldview.fold_map(100, [(1, 98)])
    assert foldview.viewport(dmap, 5, 9) == (0, [(0, 0), (1, 98), (99, 99)])
    assert foldview.viewport([], 5, 0) == (0, [])
    assert foldview.viewport(dmap, 0, 0) == (3, [])


def test_viewport_live_middle_and_top_clamp():
    dmap = foldview.fold_map(20, [(11, 14)])
    assert foldview.viewport(dmap, 4, 0) == (13, dmap[-4:])
    assert foldview.viewport(dmap, 4, -5) == (13, dmap[-4:])
    assert foldview.viewport(dmap, 4, 3) == (10, dmap[10:14])
    assert foldview.viewport(dmap, 4, 99) == (0, dmap[:4])


def test_anchor_scroll_preserves_first_raw_row():
    unfolded = foldview.fold_map(20, [])
    folded = foldview.fold_map(20, [(2, 5), (11, 14)])
    scroll = foldview.anchor_scroll(unfolded, folded, 4, 6)
    assert scroll == 3
    assert foldview.viewport(folded, 4, scroll)[1][0] == (10, 10)
    assert foldview.anchor_scroll(folded, unfolded, 4, scroll) == 6


def test_anchor_scroll_uses_summary_and_clamps_near_live():
    unfolded = foldview.fold_map(20, [])
    folded = foldview.fold_map(20, [(11, 14)])
    scroll = foldview.anchor_scroll(unfolded, folded, 4, 4)
    assert foldview.viewport(folded, 4, scroll)[1][0] == (11, 14)
    folded_tail = foldview.fold_map(20, [(16, 19)])
    assert foldview.anchor_scroll(unfolded, folded_tail, 4, 1) == 0
    assert foldview.anchor_scroll(folded, unfolded, 4, 0) == 0
    assert foldview.anchor_scroll([], folded, 4, 3) == 0


def test_summary_text_trims_first_line_by_cell_width():
    suffix = " «… 12줄 접힘»"
    cmd = "가나다라\r\n둘째 줄"
    assert foldview.summary_text(cmd, 12, 80) == "가나다라" + suffix
    width = line_cells(suffix) + line_cells("가…")
    summary = foldview.summary_text(cmd, 12, width)
    assert summary == "가…" + suffix
    assert line_cells(summary) == width


def test_summary_text_preserves_clusters_and_prioritizes_marker():
    suffix = " «… 12줄 접힘»"
    width = line_cells(suffix) + line_cells("é…")
    assert foldview.summary_text("é가나다", 12, width) == "é…" + suffix
    marker = suffix[1:]
    assert foldview.summary_text("가나다", 12, line_cells(marker)) == marker
    assert foldview.summary_text("가나다", 12, line_cells("12줄 접힘")) == "12줄 접힘"
    assert foldview.summary_text("가나다", 12, 4) == "접힘"
    assert foldview.summary_text("가나다", 12, 1) in ("…", ".")
    assert foldview.summary_text("가나다", 12, 0) == ""


def test_invalidate_drops_changed_block_ranges():
    folded = [(11, 14), (2, 5), (0, 1), (16, 19)]
    blocks = [
        {"start": 0, "end": 2, "cmd": "a"},
        {"start": 2, "end": 7, "cmd": "b"},
        {"start": 11, "end": 15, "cmd": "c"},
        {"start": 16, "cmd": "d"},
    ]
    assert foldview.invalidate(folded, blocks, 21) == [(11, 14), (0, 1)]
