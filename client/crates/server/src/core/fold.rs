//! 블록 접기 — 원본 행을 표시 행으로 바꾼다(정본 `foldview.py`). 상태 없는 함수만 있다.
//!
//! 원본 행은 스크롤백과 화면을 이은 절대 좌표다. 표시 행 하나는 그 좌표의 포함 범위 `(first, last)`
//! 이고, 스크롤은 라이브에서 위로 올라간 표시 행 수다.

use std::collections::BTreeSet;

use proto::compose::{attaches, cluster_cells, display_width};
use serde_json::Value;

/// 원본 행의 포함 범위.
pub type Span = (usize, usize);

/// 와이어 블록을 포함 범위로. 열린 블록은 다음 유효 블록 앞까지다.
pub fn block_ranges(blocks: &[Value], total: usize) -> Vec<Span> {
    let row = |v: &Value| v.as_u64().and_then(|n| usize::try_from(n).ok());
    let valid: Vec<(usize, usize, bool)> = blocks
        .iter()
        .filter_map(|b| {
            let start = row(b.get("start")?).filter(|s| *s < total)?;
            let end = b.get("end").map_or(Some(total), row).filter(|e| start < *e && *e <= total)?;
            Some((start, end, b.get("end").is_some()))
        })
        .collect();
    let next = valid.iter().skip(1).map(|v| Some(v.0)).chain([None]);
    valid
        .iter()
        .zip(next)
        .map(|(&(start, end, closed), next)| (start, next.filter(|_| !closed).unwrap_or(end)))
        .filter(|(start, end)| start < end)
        .map(|(start, end)| (start, end - 1))
        .collect()
}

/// 원본 행 전체의 표시 행. 겹친 접힘은 합치고 맞닿은 접힘은 따로 둔다.
pub fn fold_map(total: usize, folded: &[Span]) -> Vec<Span> {
    let mut sorted = folded.to_vec();
    sorted.sort_unstable();
    let mut ranges: Vec<Span> = Vec::new();
    for (start, last) in sorted {
        let last = last.min(total.saturating_sub(1));
        if start > last || total == 0 {
            continue;
        }
        match ranges.last_mut() {
            Some(prev) if start <= prev.1 => prev.1 = prev.1.max(last),
            _ => ranges.push((start, last)),
        }
    }
    let mut map = Vec::with_capacity(total);
    let mut row = 0;
    for (start, last) in ranges {
        map.extend((row..start).map(|r| (r, r)));
        map.push((start, last));
        row = last + 1;
    }
    map.extend((row..total).map(|r| (r, r)));
    map
}

/// 원본 행이 든 표시 행의 번호.
pub fn display_index(map: &[Span], row: usize) -> Option<usize> {
    let i = map.partition_point(|(_, last)| *last < row);
    map.get(i).filter(|(first, _)| *first <= row).map(|_| i)
}

/// `(첫 번호, 보이는 표시 행)`. 스크롤은 양끝에 맞춘다.
pub fn viewport(map: &[Span], height: usize, scroll: usize) -> (usize, &[Span]) {
    let most = map.len().saturating_sub(height);
    let top = most - scroll.min(most);
    (top, &map[top..(top + height).min(map.len())])
}

/// 접힘을 바꾼 뒤에도 첫 표시 행이 그 자리에 있게 하는 스크롤. 라이브는 그대로 바닥이다.
pub fn anchor_scroll(old: &[Span], new: &[Span], height: usize, scroll: usize) -> usize {
    if scroll == 0 {
        return 0;
    }
    let first = viewport(old, height, scroll).1.first();
    let anchor = first.and_then(|(row, _)| display_index(new, *row));
    anchor.map_or(0, |a| new.len().saturating_sub(height).saturating_sub(a))
}

/// 셀 폭 안에 드는 앞부분. 경계에 걸린 문자소 군집은 통째로 뺀다.
fn prefix_cells(text: &str, mut width: usize) -> String {
    let mut out = String::new();
    let mut cluster = String::new();
    for ch in text.chars() {
        if !cluster.is_empty() && !attaches(&cluster, ch) {
            let cells = cluster_cells(&cluster);
            if cells > width {
                return out;
            }
            out.push_str(&cluster);
            width -= cells;
            cluster.clear();
        }
        cluster.push(ch);
    }
    if cluster_cells(&cluster) <= width {
        out.push_str(&cluster);
    }
    out
}

/// 접힌 블록 한 줄: 명령의 첫 줄과 접힌 행 수. 폭이 모자라면 명령부터 줄인다.
pub fn summary_text(cmd: &str, hidden: usize, width: usize) -> String {
    if width == 0 {
        return String::new();
    }
    let prompt = crate::features::claude::pytext::splitlines(cmd).first().copied().unwrap_or("");
    let count = format!("{hidden}줄 접힘");
    let marker = format!("«… {count}»");
    if display_width(&marker) > width
        && let Some(short) =
            [count.as_str(), "접힘", "…", "."].into_iter().find(|s| display_width(s) <= width)
    {
        return short.to_owned();
    }
    let suffix = format!(" {marker}");
    let room = width.saturating_sub(display_width(&suffix));
    if prompt.is_empty() || room == 0 {
        return marker;
    }
    if display_width(prompt) <= room {
        return format!("{prompt}{suffix}");
    }
    match display_width("…") {
        mark if mark <= room => format!("{}…{suffix}", prefix_cells(prompt, room - mark)),
        _ => marker,
    }
}

/// 지금 블록과 양끝이 모두 같은 접힘만 남긴다.
pub fn invalidate(folded: &[Span], blocks: &[Value], total: usize) -> Vec<Span> {
    let now: BTreeSet<Span> = block_ranges(blocks, total).into_iter().collect();
    folded.iter().filter(|f| now.contains(f)).copied().collect()
}
