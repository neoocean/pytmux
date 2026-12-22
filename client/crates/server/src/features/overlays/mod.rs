//! 시계·달력. 정본 `pytmuxlib/overlays`.
//!
//! 어느 패널에 무엇이 떠 있고 달력을 몇 달 넘겨 보나는 **연결의 상태**다([`Overlays`]) — 옆 사람이
//! 지난달을 봐도 내 화면은 이번 달이고, 연결이 끊기면 함께 사라진다.
//!
//! 프레임에 실리는 것은 넷이다: 런([`Overlays::cells`]) · 흐리게 할 패널([`Overlays::dim`]) ·
//! 클릭존과 키([`Overlays::triggers`]) · 스스로 그리는 클라에 줄 상태([`Overlays::native`]).
//! 여럿이 섞일 때 달력이 먼저, 시계가 다음이다(정본 `featurecalls_screens` 의 차례).

pub mod blockfont;
pub mod cells;

use std::collections::{BTreeMap, BTreeSet};

use chrono::NaiveDateTime;
use serde_json::{Map, Value, json};

pub const CLOCK: &str = "clock";
pub const CALENDAR: &str = "calendar";

/// 달력이 떠 있는 패널에서 클라가 가로챌 키 → 동작 이름.
pub const CALENDAR_KEYS: [(&str, &str); 10] = [
    ("left", "prev"),
    ("pageup", "prev"),
    ("[", "prev"),
    ("right", "next"),
    ("pagedown", "next"),
    ("]", "next"),
    ("up", "prev-year"),
    ("down", "next-year"),
    ("home", "today"),
    (".", "today"),
];

/// 패널의 **내용 영역**(테두리 안 · 창 절대 좌표).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct PaneRect {
    pub id: i64,
    pub x: i64,
    pub y: i64,
    pub w: i64,
    pub h: i64,
}

/// 연결 하나의 오버레이 상태.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Overlays {
    clock: BTreeSet<i64>,
    /// 패널 → 넘겨 본 달 수.
    calendar: BTreeMap<i64, i64>,
}

impl Overlays {
    /// 클라 명령 `plugin_overlay{name, pane, on}`. 켤 때마다 이번 달부터다. 모르는 이름이면 거짓.
    ///
    /// 한 패널에 하나만 띄우는 일은 클라의 몫이다(정본도 서버는 막지 않는다).
    pub fn set(&mut self, name: &str, pane: i64, on: bool) -> bool {
        match (name, on) {
            (CLOCK, true) => drop(self.clock.insert(pane)),
            (CLOCK, false) => drop(self.clock.remove(&pane)),
            (CALENDAR, true) => drop(self.calendar.insert(pane, 0)),
            (CALENDAR, false) => drop(self.calendar.remove(&pane)),
            _ => return false,
        }
        true
    }

    pub fn is_empty(&self) -> bool {
        self.clock.is_empty() && self.calendar.is_empty()
    }

    /// 클라가 돌려보낸 동작 이름(`plugin_overlay_action{name, pane, do}`). 안 켜진 패널이면 거짓
    /// (늦게 온 클릭이다). 모르는 `do` 는 자리를 안 바꾼다.
    pub fn action(&mut self, name: &str, pane: i64, action: &str) -> bool {
        let Some(offset) = self.calendar.get_mut(&pane).filter(|_| name == CALENDAR) else {
            return false;
        };
        let delta = match action {
            "prev" => -1,
            "next" => 1,
            "prev-year" => -12,
            "next-year" => 12,
            "today" => -*offset,
            _ => 0,
        };
        *offset = offset.saturating_add(delta);
        true
    }

    fn clocks<'a>(&self, panes: &'a [PaneRect]) -> Vec<&'a PaneRect> {
        panes.iter().filter(|p| self.clock.contains(&p.id)).collect()
    }

    fn calendars<'a>(&self, panes: &'a [PaneRect]) -> Vec<(&'a PaneRect, i64)> {
        panes.iter().filter_map(|p| Some((p, *self.calendar.get(&p.id)?))).collect()
    }

    /// 셀 런. ⛔ `native_overlay` 를 광고한 클라에는 부르지 않는다 — 그림이 두 벌 뜬다.
    pub fn cells(&self, panes: &[PaneRect], now: NaiveDateTime) -> Vec<Value> {
        let mut runs = cells::calendar_cells(&self.calendars(panes), now).0;
        runs.extend(cells::clock_cells(&self.clocks(panes), now));
        runs
    }

    /// 뒤를 흐리게 할 패널들(두 클라 갈래 모두).
    pub fn dim(&self) -> Vec<i64> {
        self.calendar.keys().chain(&self.clock).copied().collect()
    }

    /// 클릭존과 키 `(zones, keys)`. 스스로 그리는 클라에는 키만 준다(존은 격자 글자의 자리다).
    pub fn triggers(
        &self,
        panes: &[PaneRect],
        now: NaiveDateTime,
        native: bool,
    ) -> (Vec<Value>, Vec<Value>) {
        let on = self.calendars(panes);
        let keys = on
            .iter()
            .flat_map(|(p, _)| {
                CALENDAR_KEYS.map(|(key, action)| {
                    json!({"key": key, "pane": p.id, "do": action, "name": CALENDAR})
                })
            })
            .collect();
        let mut zones = if native { Vec::new() } else { cells::calendar_cells(&on, now).1 };
        for zone in &mut zones {
            zone["name"] = CALENDAR.into();
        }
        (zones, keys)
    }

    /// 스스로 그리는 클라에 줄 상태 `{기능: {패널 id: 상태}}`. 빈 기능은 안 싣고, 다 비면 빈
    /// 사전이다(그때 프레임에는 `native` 칸을 **안 붙인다**).
    pub fn native(&self, panes: &[PaneRect], now: NaiveDateTime) -> Map<String, Value> {
        let mut out = Map::new();
        let months: Map<String, Value> = self
            .calendars(panes)
            .into_iter()
            .map(|(p, offset)| {
                let m = cells::Month::at(now, offset);
                let state = json!({
                    "offset": offset, "title": m.title(), "heads": cells::WEEKDAYS,
                    "weeks": m.weeks, "today": m.today,
                });
                (p.id.to_string(), state)
            })
            .collect();
        let time = cells::clock_time(now);
        let clocks: Map<String, Value> = self
            .clocks(panes)
            .into_iter()
            .map(|p| (p.id.to_string(), json!({"time": time})))
            .collect();
        for (name, states) in [(CALENDAR, months), (CLOCK, clocks)] {
            if !states.is_empty() {
                out.insert(name.into(), Value::Object(states));
            }
        }
        out
    }
}
