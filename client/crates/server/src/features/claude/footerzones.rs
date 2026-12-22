//! Claude 패널 footer 에서 누르는 자리(정본 `footerzones.py`).
//!
//! 문구를 못 찾으면 자리를 만들지 않는다 — 엉뚱한 자리를 누르게 하는 것이 더 나쁘다.

use proto::compose::char_cells;

use super::pytext::is_space;
use super::rx::{chars, rx};

rx!(
    perm_label,
    r"(?:(?:⏵⏵|⏸)\s*)?(?:auto-accept\s+edits|accept\s+edits|auto\s+mode|plan\s+mode|bypass\s+permissions)(?:\s+(?:is\s+)?on\b)?",
    "i"
);

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ZoneKind {
    Interrupt,
    Perm,
    Remote,
}

/// 누르면 일어나는 일.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ZoneEffect {
    /// 이 이름의 화면을 연다.
    Open(&'static str),
    /// 그 패널에 이 글자를 친다.
    Send(&'static str),
}

impl ZoneKind {
    /// 겹칠 때 먼저 집는 순서. `Perm` 은 줄 전체로 넓어질 수 있어 `Interrupt` 가 앞이다.
    pub const PRIORITY: [ZoneKind; 3] = [ZoneKind::Interrupt, ZoneKind::Perm, ZoneKind::Remote];

    pub fn as_str(self) -> &'static str {
        match self {
            ZoneKind::Interrupt => "interrupt",
            ZoneKind::Perm => "perm",
            ZoneKind::Remote => "remote",
        }
    }

    pub fn effect(self) -> ZoneEffect {
        match self {
            ZoneKind::Interrupt => ZoneEffect::Send("\x1b"),
            ZoneKind::Perm => ZoneEffect::Open("claude-perm-mode"),
            ZoneKind::Remote => ZoneEffect::Open("claude-remote-control"),
        }
    }
}

/// 누르는 자리. `x0..x1` 은 창 좌표다.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Zone {
    pub kind: ZoneKind,
    pub x0: i64,
    pub x1: i64,
    pub y: i64,
}

fn find(hay: &[char], needle: &str) -> Option<usize> {
    let n = chars(needle);
    hay.windows(n.len()).position(|w| w == n)
}

/// 보이는 줄에서 자리를 찾는다. `(px, py, pw, ph)` 는 패널 내용 영역(창 좌표)이다.
/// 결과는 [`ZoneKind::PRIORITY`] 순서이고, 같은 종류가 여럿이면 맨 아래 것이다.
pub fn scan_pane<S: AsRef<str>>(lines: &[S], (px, py, pw, ph): (i64, i64, i64, i64)) -> Vec<Zone> {
    let mut found: [Option<Zone>; 3] = [None; 3];
    for (ry, text) in (0..ph).zip(lines) {
        let text = text.as_ref();
        let src = chars(text);
        let Some(lead) = src.iter().position(|c| !is_space(*c)) else {
            continue;
        };
        let last = src.iter().rposition(|c| !is_space(*c)).map_or(lead, |i| i + 1);
        let cells = |a: usize, b: usize| -> i64 {
            src.iter().take(b).skip(a).map(|c| char_cells(*c) as i64).sum()
        };
        let zone = |kind, a: usize, b: usize| {
            let x0 = px + cells(0, a);
            Some(Zone { kind, x0, x1: (px + pw).min(x0 + cells(a, b)), y: py + ry })
        };
        let low = text.to_lowercase();
        if low.contains("shift+tab to")
            || low.contains("mode on (shift")
            || text.contains("⏵⏵")
            || low.contains("auto-accept")
        {
            // 모드 문구만 덮는다. 폭이 잘려 문구가 안 보이면 줄 전체다.
            let (a, b) = perm_label().search(&src).map_or((lead, last), |m| (m.start(), m.end()));
            found[1] = zone(ZoneKind::Perm, a, b);
        }
        if low.contains("remote control") {
            found[2] = zone(ZoneKind::Remote, lead, last);
        }
        let mark = "esc to interrupt";
        if let Some(a) = find(&chars(&low), mark) {
            found[0] = zone(ZoneKind::Interrupt, a, a + mark.len());
        }
    }
    found.into_iter().flatten().collect()
}