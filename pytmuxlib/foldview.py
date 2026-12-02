"""프롬프트 블록 접기 — 원본 행을 표시 행으로 바꾼다(pytmux-699).

원본 행은 스크롤백과 화면을 이은 절대 좌표다. 표시 행 하나는 그 좌표의
포함 범위 (first, last) 를 가리킨다. 뷰포트의 스크롤은 라이브에서 위로
이동한 표시 행 수로 센다.
"""
from bisect import bisect_left
from operator import itemgetter

from .cellwidth import attaches, cluster_cells, line_cells


def block_ranges(blocks, total):
    """와이어 블록을 포함 범위로 바꾼다. 열린 블록은 다음 유효 블록 앞까지다."""
    valid = []
    for block in blocks:
        if not isinstance(block, dict):
            continue
        start = block.get("start")
        if type(start) is not int or not 0 <= start < total:
            continue
        end = block.get("end", total)
        if type(end) is not int or not start < end <= total:
            continue
        valid.append((start, end, "end" in block))

    ranges = []
    for i, (start, end, closed) in enumerate(valid):
        if not closed and i + 1 < len(valid):
            end = valid[i + 1][0]
        if start < end:
            ranges.append((start, end - 1))
    return ranges


def fold_map(total, folded):
    """원본 행 전체를 표시 행으로 옮긴다. 겹친 접힘은 합치고 맞닿은 접힘은 유지한다."""
    ranges = []
    for start, last in sorted(folded):
        start, last = max(0, start), min(total - 1, last)
        if start > last:
            continue
        if ranges and start <= ranges[-1][1]:
            first, previous_last = ranges[-1]
            ranges[-1] = (first, max(previous_last, last))
        else:
            ranges.append((start, last))

    dmap = []
    row = 0
    for start, last in ranges:
        dmap.extend((r, r) for r in range(row, start))
        dmap.append((start, last))
        row = last + 1
    dmap.extend((r, r) for r in range(row, total))
    return dmap


def display_index(dmap, raw_row):
    """원본 행을 포함한 표시 행의 인덱스. 해당 행이 없으면 None."""
    index = bisect_left(dmap, raw_row, key=itemgetter(1))
    if index < len(dmap) and dmap[index][0] <= raw_row:
        return index
    return None


def viewport(dmap, height, scroll):
    """표시 행 기준으로 스크롤을 양끝에 맞추고 (첫 인덱스, 보이는 행) 을 돌려준다."""
    height = max(0, height)
    max_scroll = max(0, len(dmap) - height)
    top = max_scroll - min(max(0, scroll), max_scroll)
    return top, dmap[top:top + height]


def anchor_scroll(dmap_old, dmap_new, height, scroll_old):
    """첫 표시 행의 원본 시작 행을 앵커로 삼는다. 라이브는 계속 맨 아래를 본다."""
    if scroll_old <= 0:
        return 0

    _, rows = viewport(dmap_old, height, scroll_old)
    if not rows:
        return 0
    anchor = display_index(dmap_new, rows[0][0])
    if anchor is None:
        return 0
    return max(0, len(dmap_new) - height - anchor)


def _prefix_cells(text, width):
    """셀 폭 안에 드는 접두사. 경계에 걸린 문자소 군집은 통째로 뺀다."""
    out = []
    cluster = ""
    for ch in text:
        if cluster and not attaches(cluster, ch):
            cells = cluster_cells(cluster)
            if cells > width:
                return "".join(out)
            out.append(cluster)
            width -= cells
            cluster = ""
        cluster += ch
    if cluster and cluster_cells(cluster) <= width:
        out.append(cluster)
    return "".join(out)


def summary_text(cmd, hidden, width):
    """명령 첫 줄과 접힌 행 수를 한 줄로 그린다. 폭이 모자라면 명령부터 줄인다."""
    if width <= 0:
        return ""
    lines = cmd.splitlines()
    prompt = lines[0] if lines else ""
    count = f"{hidden}줄 접힘"
    marker = f"«… {count}»"
    if line_cells(marker) > width:
        # 괄호를 덜어 행 수를 살리고, 그마저 좁으면 접힘 표시만 남긴다.
        for short in (count, "접힘", "…", "."):
            if line_cells(short) <= width:
                return short

    suffix = " " + marker
    room = width - line_cells(suffix)
    if not prompt or room <= 0:
        return marker
    if line_cells(prompt) <= room:
        return prompt + suffix
    mark = "…"
    mark_width = line_cells(mark)
    if mark_width <= room:
        return _prefix_cells(prompt, room - mark_width) + mark + suffix
    return marker


def invalidate(folded, blocks, total):
    """현재 블록과 양끝이 모두 같은 접힘만 기존 순서로 남긴다."""
    current = set(block_ranges(blocks, total))
    return [(start, last) for start, last in folded if (start, last) in current]
