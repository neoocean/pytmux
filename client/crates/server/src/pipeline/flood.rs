//! 폭주하는 패널의 프레임을 솎는다. 정본 `serverflood.FloodMeter`.
//!
//! 드레인 조각의 시간 예산(`slice_budget`)은 옮기지 않았다(의도한 차이) — 정본은 파서가 이벤트
//! 루프를 막아서 필요했고, 여기서는 패널마다 제 스레드가 먹인다.

/// 속도를 다시 재는 창(초).
pub const FLOOD_WINDOW: f64 = 0.1;
/// 한 창이 이 속도(B/s) 이상이면 폭주다.
pub const FLOOD_RATE: f64 = 256.0 * 1024.0;
/// 폭주 패널의 프레임 간격 하한(초). 30Hz 틱 둘에 하나다.
pub const FLOOD_FRAME_GAP: f64 = 0.06;

#[derive(Debug)]
pub struct FloodMeter {
    win_at: Option<f64>,
    win_bytes: u64,
    flooding: bool,
    fed: u64,
    seen: u64,
    frame_at: f64,
}

impl Default for FloodMeter {
    fn default() -> Self {
        Self {
            win_at: None,
            win_bytes: 0,
            flooding: false,
            fed: 0,
            seen: 0,
            frame_at: f64::NEG_INFINITY,
        }
    }
}

impl FloodMeter {
    /// 먹인 바이트 한 조각.
    pub fn note(&mut self, bytes: usize, now: f64) {
        match self.win_at {
            None => self.win_at = Some(now),
            Some(at) if now - at >= FLOOD_WINDOW => {
                self.flooding = self.win_bytes as f64 >= FLOOD_RATE * (now - at);
                self.win_at = Some(now);
                self.win_bytes = 0;
            }
            Some(_) => {}
        }
        self.win_bytes += bytes as u64;
        self.fed += bytes as u64;
    }

    /// 이 틱에 그리기를 미루나. 마지막 프레임 뒤에 입력이 왔으면 안 미룬다.
    pub fn defer(&mut self, now: f64, input_at: f64) -> bool {
        let fresh = self.fed != self.seen;
        self.seen = self.fed;
        self.flooding && fresh && input_at <= self.frame_at && now - self.frame_at < FLOOD_FRAME_GAP
    }

    pub fn framed(&mut self, now: f64) {
        self.frame_at = now;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn flooding() -> FloodMeter {
        let mut m = FloodMeter::default();
        m.note(100_000, 0.0);
        m.note(100_000, 0.1);
        m
    }

    #[test]
    fn a_flooding_pane_draws_every_other_tick_but_input_goes_first() {
        let mut m = flooding();
        assert!(!m.defer(0.1, -1.0), "첫 프레임은 바로 그린다");
        m.framed(0.1);
        m.note(50_000, 0.12);
        assert!(m.defer(0.13, -1.0));
        m.note(50_000, 0.14);
        assert!(!m.defer(0.14, 0.135), "그 사이 키를 쳤다");
        m.note(10, 0.15);
        assert!(!m.defer(0.17, -1.0));
    }

    #[test]
    fn it_draws_at_once_when_the_flood_stops() {
        let mut m = flooding();
        m.framed(0.1);
        assert!(m.defer(0.11, -1.0));
        assert!(!m.defer(0.12, -1.0), "새로 먹은 것이 없다");
    }
}