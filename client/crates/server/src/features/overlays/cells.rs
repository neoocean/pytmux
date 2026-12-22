//! 시계·달력의 **런 생성기**. 정본 `overlays/clock/cells.py`·`overlays/calendar/cells.py`.
//!
//! 자리는 창 절대 좌표이고 색은 의미 이름(`success`·`foreground`)만 싣는다 — 실제 색은 클라가
//! 제 테마에서 푼다. 현재 시각은 늘 인자다.

use chrono::{Datelike, NaiveDateTime};
use serde_json::{Value, json};

use super::PaneRect;
use super::blockfont::{BIG, Font, SMALL, font_for, segments};

/// 일요일부터.
pub const WEEKDAYS: [&str; 7] = ["Su", "Mo", "Tu", "We", "Th", "Fr", "Sa"];

/// 큰 달력의 날짜 칸 사이.
const DAY_GAP: i64 = 3;

/// 글자 자리의 모양.
#[derive(Clone, Copy)]
enum Look {
    /// 시계 숫자 · 달력 제목 · 큰 달력의 오늘.
    Accent,
    Day,
    /// 강조색 바탕에 검은 글자.
    Today,
}

fn run(x: i64, y: i64, text: &str, look: Look) -> Value {
    let (style, theme) = match look {
        Look::Accent => (json!({"bo": 1}), json!({"f": "success"})),
        Look::Day => (json!({}), json!({"f": "foreground"})),
        Look::Today => (json!({"f": "black", "bo": 1}), json!({"b": "success"})),
    };
    json!({"x": x, "y": y, "text": text, "style": style, "theme": theme})
}

fn centered(px: i64, pw: i64, len: usize) -> i64 {
    px + ((pw - len as i64) / 2).max(0)
}

/// 시계가 말하는 글자 `HH:MM:SS`. 격자 런과 네이티브 상태가 같은 함수를 지난다.
pub fn clock_time(now: NaiveDateTime) -> String {
    now.format("%H:%M:%S").to_string()
}

/// 시계가 켜진 패널들의 런.
pub fn clock_cells(panes: &[&PaneRect], now: NaiveDateTime) -> Vec<Value> {
    let text = clock_time(now);
    let mut runs = Vec::new();
    for p in panes {
        let font = font_for(p.w, p.h, text.len());
        let (w, h) = (font.width(text.len()), font.rows as i64);
        if p.w < w || p.h < h {
            runs.push(run(centered(p.x, p.w, text.len()), p.y + p.h / 2, &text, Look::Accent));
            continue;
        }
        let (ox, oy) = (p.x + (p.w - w) / 2, p.y + (p.h - h) / 2);
        for row in 0..font.rows {
            for (dx, seg) in segments(&font.line(&text, row)) {
                runs.push(run(ox + dx, oy + row as i64, &seg, Look::Accent));
            }
        }
    }
    runs
}

/// 넘겨 본 달 하나.
pub struct Month {
    pub year: i64,
    pub month: i64,
    /// 강조할 날. 이번 달이 아니면 0 이다.
    pub today: i64,
    /// 일요일부터 7칸씩. 0 = 그 칸은 이 달이 아니다.
    pub weeks: Vec<[i64; 7]>,
}

impl Month {
    pub fn at(now: NaiveDateTime, offset: i64) -> Self {
        let first = i64::from(now.year()) * 12 + i64::from(now.month0());
        let months = first.saturating_add(offset);
        let (year, month) = (months.div_euclid(12), months.rem_euclid(12) + 1);
        let today = if offset == 0 { i64::from(now.day()) } else { 0 };
        Self { year, month, today, weeks: weeks_of(year, month) }
    }

    /// `YYYY-MM`.
    pub fn title(&self) -> String {
        format!("{}-{:02}", self.year, self.month)
    }
}

fn weeks_of(year: i64, month: i64) -> Vec<[i64; 7]> {
    let leap = year % 4 == 0 && (year % 100 != 0 || year % 400 == 0);
    let days = match month {
        2 => 28 + i64::from(leap),
        4 | 6 | 9 | 11 => 30,
        _ => 31,
    };
    // 그 달 1일의 요일(0 = 일요일 · Sakamoto). 400년이 요일의 한 바퀴라 먼저 접는다.
    const SHIFT: [i64; 12] = [0, 3, 2, 5, 0, 3, 5, 1, 4, 6, 2, 4];
    let y = year.rem_euclid(400) + 400 - i64::from(month < 3);
    let shift = SHIFT.get((month - 1) as usize).copied().unwrap_or(0);
    let mut col = ((y + y / 4 - y / 100 + y / 400 + shift + 1) % 7) as usize;
    let mut weeks = vec![[0; 7]];
    for day in 1..=days {
        if col == 7 {
            weeks.push([0; 7]);
            col = 0;
        }
        if let Some(cell) = weeks.last_mut().and_then(|w| w.get_mut(col)) {
            *cell = day;
        }
        col += 1;
    }
    weeks
}

/// 달력이 켜진 패널들의 `(런, 클릭존)`. `panes` 의 둘째 칸이 넘겨 본 달 수다.
///
/// 아주 크면 블록 폰트 두 단 → 그리드 → 날짜 글자만, 들어가는 첫 단을 쓴다.
pub fn calendar_cells(panes: &[(&PaneRect, i64)], now: NaiveDateTime) -> (Vec<Value>, Vec<Value>) {
    let (mut runs, mut zones) = (Vec::new(), Vec::new());
    for &(p, offset) in panes {
        let m = Month::at(now, offset);
        let title = format!("‹ {} ›", m.title());
        let len = title.chars().count() as i64;
        let mut put_title = |runs: &mut Vec<Value>, x: i64, y: i64| {
            runs.push(run(x, y, &title, Look::Accent));
            // 화살표마다 두 칸 — 가운데 숫자와 안 겹친다.
            for (zx, action) in [(x, "prev"), (x + len - 2, "next")] {
                zones.push(json!({"x": zx, "y": y, "w": 2, "h": 1, "pane": p.id, "do": action}));
            }
        };
        let nweeks = m.weeks.len() as i64;

        if let Some(big) = Big::fit(p, nweeks) {
            let (ox, oy) = (p.x + (p.w - big.w) / 2, p.y + (p.h - big.h) / 2);
            put_title(&mut runs, ox + (big.w - len) / 2, oy);
            for (col, wd) in (0..).zip(WEEKDAYS) {
                let x = ox + col * (big.cell + DAY_GAP) + (big.cell - 2) / 2;
                runs.push(run(x, oy + 2, wd, Look::Day));
            }
            for (wi, week) in (0..).zip(&m.weeks) {
                for (col, &day) in (0..).zip(week).filter(|(_, d)| **d != 0) {
                    let look = if day == m.today { Look::Accent } else { Look::Day };
                    let s = day.to_string();
                    let gw = big.font.width(s.len());
                    let x = ox + col * (big.cell + DAY_GAP) + (big.cell - gw) / 2;
                    for r in 0..big.font.rows {
                        for (dx, seg) in segments(&big.font.line(&s, r)) {
                            runs.push(run(x + dx, oy + 4 + wi * big.row + r as i64, &seg, look));
                        }
                    }
                }
            }
            continue;
        }

        // 칸 폭과 주 간격을 자리에 맞춰 키운다(외곽 여유 2칸).
        let (mut colw, mut rowh) = (4, 1);
        while colw < 8 && p.w >= 6 * (colw + 1) + 4 {
            colw += 1;
        }
        while rowh < 3 && p.h >= (nweeks - 1) * (rowh + 1) + 6 {
            rowh += 1;
        }
        let (gw, gh) = (6 * colw + 2, 4 + (nweeks - 1) * rowh + 1);
        if p.w < gw || p.h < gh {
            let s = if offset == 0 {
                format!("{}-{:02}", m.title(), m.today)
            } else {
                m.title()
            };
            runs.push(run(centered(p.x, p.w, s.len()), p.y + p.h / 2, &s, Look::Accent));
            continue;
        }
        let (ox, oy) = (p.x + (p.w - gw) / 2, p.y + (p.h - gh) / 2);
        put_title(&mut runs, ox + (gw - len).div_euclid(2), oy);
        for (col, wd) in (0..).zip(WEEKDAYS) {
            runs.push(run(ox + col * colw, oy + 2, wd, Look::Day));
        }
        for (wi, week) in (0..).zip(&m.weeks) {
            for (col, &day) in (0..).zip(week).filter(|(_, d)| **d != 0) {
                let look = if day == m.today { Look::Today } else { Look::Day };
                // 한 자리 날짜의 앞 공백도 싣는다 — 오늘 강조는 배경색 두 칸이 곧 모양이다.
                runs.push(run(ox + col * colw, oy + 4 + wi * rowh, &format!("{day:2}"), look));
            }
        }
    }
    (runs, zones)
}

/// 블록 폰트 달력의 칸 셈.
struct Big {
    font: &'static Font,
    /// 날짜 칸 폭(두 자리 + 자리 사이 + 여유 1).
    cell: i64,
    /// 주 한 줄의 높이(폰트 + 빈 줄).
    row: i64,
    w: i64,
    h: i64,
}

impl Big {
    fn fit(p: &PaneRect, weeks: i64) -> Option<Self> {
        [&BIG, &SMALL].into_iter().find_map(|font| {
            let cell = font.width(2) + 1;
            let row = font.rows as i64 + 1;
            let (w, h) = (7 * cell + 6 * DAY_GAP, 4 + weeks * row);
            (p.w >= w + 2 && p.h >= h + 2).then_some(Self { font, cell, row, w, h })
        })
    }
}
