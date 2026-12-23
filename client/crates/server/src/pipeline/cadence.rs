//! 언제 flush 하나. 정본 `_flush_ticks`·`_kick_flush`·`_flush_idle` 의 시간 셈만 떼어 냈다.
//!
//! 할 일이 있으면 30Hz 로 돌고, 없으면 멈춰 선다. 방금 키를 받은 패널의 출력은 틱을 기다리지
//! 않고 당긴다(직전 flush 에서 8ms 는 띄운다).

/// 화면 송신 주기(초).
pub const INTERVAL: f64 = 1.0 / 30.0;
/// 당긴 flush 사이의 최소 간격(초).
pub const FAST_MIN_GAP: f64 = 0.008;
/// 입력 뒤 이 시간 안의 출력은 에코로 본다(초).
pub const ECHO_WINDOW: f64 = 0.15;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Due {
    Tick,
    Kick,
}

/// 시각은 부르는 쪽이 넘긴다.
#[derive(Debug)]
pub struct Cadence {
    last: f64,
    tick_at: Option<f64>,
    kick_at: Option<f64>,
}

impl Default for Cadence {
    fn default() -> Self {
        Self { last: f64::NEG_INFINITY, tick_at: None, kick_at: None }
    }
}

impl Cadence {
    /// 할 일이 생겼다. 멈춰 있었으면 한 주기 뒤에 돈다.
    pub fn poke(&mut self, now: f64) {
        self.tick_at.get_or_insert(now + INTERVAL);
    }

    /// 다음 틱을 기다리지 않는다. 이미 당겨 둔 것이 있으면 그대로 둔다(묶는다).
    pub fn kick(&mut self, now: f64) {
        self.kick_at.get_or_insert(now.max(self.last + FAST_MIN_GAP));
    }

    pub fn deadline(&self) -> Option<f64> {
        match (self.tick_at, self.kick_at) {
            (Some(a), Some(b)) => Some(a.min(b)),
            (a, b) => a.or(b),
        }
    }

    pub fn due(&self, now: f64) -> Option<Due> {
        let hit = |at: Option<f64>| at.is_some_and(|t| t <= now);
        if hit(self.tick_at) {
            Some(Due::Tick)
        } else if hit(self.kick_at) {
            Some(Due::Kick)
        } else {
            None
        }
    }

    /// 방금 flush 했다. `sent` = 실제로 보낸 것이 있다. 빈 flush 는 간격을 안 만든다 — 에코 앞에
    /// 커서 숨김만 먼저 오면 글자가 8ms 를 더 기다린다(의도한 차이). `busy` = 남은 일이 있다(미룬
    /// 패널 · 미리보기 구독).
    pub fn flushed(&mut self, now: f64, sent: bool, busy: bool) {
        if sent {
            self.last = now;
        }
        self.kick_at = None;
        self.tick_at = busy.then_some(now + INTERVAL);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_kick_right_after_a_flush_waits_the_minimum_gap() {
        let mut c = Cadence::default();
        c.kick(1.0);
        assert_eq!(c.due(1.0), Some(Due::Kick));
        c.flushed(1.0, true, false);
        c.kick(1.001);
        assert_eq!(c.due(1.007), None);
        assert_eq!(c.due(1.0 + FAST_MIN_GAP), Some(Due::Kick));
        c.flushed(1.1, false, false);
        c.kick(1.101);
        assert_eq!(c.due(1.101), Some(Due::Kick), "빈 flush 가 간격을 만들었다");
    }

    #[test]
    fn it_parks_when_nothing_is_left_and_wakes_after_one_interval() {
        let mut c = Cadence::default();
        assert_eq!(c.deadline(), None);
        c.poke(2.0);
        c.poke(2.01);
        assert_eq!(c.deadline(), Some(2.0 + INTERVAL));
        c.flushed(2.0 + INTERVAL, true, false);
        assert_eq!(c.deadline(), None);
        c.flushed(3.0, true, true);
        assert_eq!(c.deadline(), Some(3.0 + INTERVAL));
    }
}