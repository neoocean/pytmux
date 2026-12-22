//! `screen` / `screen-delta` 메시지. 정본 `serverio._screen_frame`(접힌 블록 갈래는 서버 몫이다).

use std::fmt::Write as _;
use std::sync::Arc;

use super::WireRow;

/// 바뀐 행이 이 비율을 넘으면 델타 대신 온 화면을 보낸다.
pub const DELTA_MAX_RATIO: f64 = 0.7;

/// 행 말고 프레임이 싣는 것.
#[derive(Clone, Copy, Default, Debug)]
pub struct FrameMeta<'a> {
    pub pane: i64,
    pub cursor: Option<(usize, usize)>,
    /// 다음 행과 이어진 행의 번호. 델타에도 전체를 싣는다.
    pub wrap: &'a [usize],
    /// 뷰포트 첫 행의 절대 번호.
    pub top: usize,
    /// 라이브에서 위로 올라간 행 수. 0 이면 칸을 안 싣는다.
    pub scroll: usize,
    pub alt: bool,
    /// 탭 전환 증거 — JSON 값 그대로의 글.
    pub switch: Option<&'a str>,
}

fn head(kind: &str, pane: i64, cap: usize) -> String {
    let mut out = String::with_capacity(cap + 128);
    let _ = write!(out, "{{\"t\":\"{kind}\",\"pane\":{pane},\"rows\":[");
    out
}

fn tail(mut out: String, m: &FrameMeta<'_>, alt: Option<bool>) -> String {
    match m.cursor {
        Some((x, y)) => {
            let _ = write!(out, "],\"cursor\":[{x},{y}],\"wrap\":[");
        }
        None => out.push_str("],\"cursor\":null,\"wrap\":["),
    }
    for (i, y) in m.wrap.iter().enumerate() {
        let _ = write!(out, "{}{y}", if i == 0 { "" } else { "," });
    }
    let _ = write!(out, "],\"top\":{}", m.top);
    if m.scroll != 0 {
        let _ = write!(out, ",\"scr\":{}", m.scroll);
    }
    if let Some(id) = m.switch {
        let _ = write!(out, ",\"switch\":{id}");
    }
    if let Some(alt) = alt {
        let _ = write!(out, ",\"alt\":{alt}");
    }
    out.push('}');
    out
}

/// 온 화면. `alt` 를 늘 싣는다.
pub fn full_frame(rows: &[Arc<WireRow>], m: &FrameMeta<'_>) -> String {
    let mut out = head("screen", m.pane, rows.iter().map(|r| r.json().len() + 1).sum());
    for (i, r) in rows.iter().enumerate() {
        if i > 0 {
            out.push(',');
        }
        out.push_str(r.json());
    }
    tail(out, m, Some(m.alt))
}

/// 바뀐 행만. `alt` 는 `with_alt` 일 때만 싣는다(칸이 없으면 클라가 직전 값을 지킨다).
pub fn delta_frame(
    rows: &[Arc<WireRow>],
    changed: &[usize],
    m: &FrameMeta<'_>,
    with_alt: bool,
) -> String {
    let picked = || changed.iter().filter_map(|&y| rows.get(y).map(|r| (y, r)));
    let mut out = head("screen-delta", m.pane, picked().map(|(_, r)| r.json().len() + 8).sum());
    for (i, (y, r)) in picked().enumerate() {
        let _ = write!(out, "{}[{y},", if i == 0 { "" } else { "," });
        out.push_str(r.json());
        out.push(']');
    }
    tail(out, m, with_alt.then_some(m.alt))
}

/// 클라 하나에 한 패널을 마지막으로 보낸 상태(델타의 기준).
#[derive(Clone, Default, Debug)]
pub struct SentRows {
    rows: Option<Vec<Arc<WireRow>>>,
    alt: Option<bool>,
}

impl SentRows {
    /// 다음 프레임은 온 화면으로 보낸다.
    pub fn forget(&mut self) {
        self.rows = None;
    }

    /// 온 화면을 따로 보낸 뒤 기준만 세운다.
    pub fn set(&mut self, rows: &[Arc<WireRow>], alt: bool) {
        self.rows = Some(rows.to_vec());
        self.alt = Some(alt);
    }

    /// 보낼 프레임을 짓고 기준을 옮긴다.
    pub fn next_frame(&mut self, rows: &[Arc<WireRow>], m: &FrameMeta<'_>) -> String {
        let alt_changed = self.alt != Some(m.alt);
        self.alt = Some(m.alt);
        let prev = self.rows.replace(rows.to_vec());
        if let Some(prev) = prev.filter(|p| p.len() == rows.len()) {
            let changed: Vec<usize> = prev
                .iter()
                .zip(rows)
                .enumerate()
                .filter(|(_, (a, b))| !Arc::ptr_eq(a, b) && a != b)
                .map(|(y, _)| y)
                .collect();
            if changed.len() as f64 <= rows.len() as f64 * DELTA_MAX_RATIO {
                return delta_frame(rows, &changed, m, alt_changed);
            }
        }
        full_frame(rows, m)
    }
}
