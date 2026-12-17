//! 창별 CPU 시간. 디스플레이에 픽셀이 나타난 시각은 알 수 없다.
use std::cell::RefCell;
use std::time::Duration;

pub use instant::Instant;

const CAPACITY: usize = 128;

/// 화면을 안 바꾼 키(Shift 등)는 프레임을 만들지 않는다. 한참 뒤의 무관한 프레임에 붙지 않게 버린다.
const STALE_KEY: Duration = Duration::from_secs(1);

#[derive(Clone, Copy, Debug, Default, PartialEq)]
pub struct Summary {
    pub count: usize,
    pub median_ms: f64,
    pub p95_ms: f64,
    pub max_ms: f64,
}

#[derive(Clone, Copy)]
struct Samples {
    values: [Duration; CAPACITY],
    next: usize,
    len: usize,
}

impl Default for Samples {
    fn default() -> Self {
        Self {
            values: [Duration::ZERO; CAPACITY],
            next: 0,
            len: 0,
        }
    }
}

impl Samples {
    fn push(&mut self, value: Duration) {
        self.values[self.next] = value;
        self.next = (self.next + 1) % CAPACITY;
        self.len = (self.len + 1).min(CAPACITY);
    }

    fn summary(&self) -> Summary {
        let mut values = self.values;
        let sorted = &mut values[..self.len];
        if sorted.is_empty() {
            return Summary::default();
        }
        sorted.sort_unstable();
        let ms = |i: usize| sorted[i].as_secs_f64() * 1000.;
        Summary {
            count: self.len,
            median_ms: (ms((self.len - 1) / 2) + ms(self.len / 2)) / 2.,
            p95_ms: ms((95 * self.len).div_ceil(100) - 1),
            max_ms: ms(self.len - 1),
        }
    }
}

pub struct GpuFrame {
    pub acquire: Duration,
    pub submit: Duration,
    pub present: Duration,
    pub end: Instant,
}

#[derive(Default)]
pub struct FrameTimings(RefCell<History>);

struct History {
    build: Duration,
    layout: Duration,
    stages: [Samples; 6],
    // 한 present 앞에 키가 여러 개일 수 있다. 최종 통계에 남을 최근 키만 보관한다.
    keys: [Option<Instant>; CAPACITY],
    next_key: usize,
    key_count: usize,
}

impl Default for History {
    fn default() -> Self {
        Self {
            build: Duration::ZERO,
            layout: Duration::ZERO,
            stages: Default::default(),
            keys: [None; CAPACITY],
            next_key: 0,
            key_count: 0,
        }
    }
}

impl FrameTimings {
    pub fn key_received(&self, at: Instant) {
        let mut h = self.0.borrow_mut();
        let slot = h.next_key;
        h.keys[slot] = Some(at);
        h.next_key = (slot + 1) % CAPACITY;
        h.key_count = (h.key_count + 1).min(CAPACITY);
    }

    pub(crate) fn built_scene(&self, build: Duration, layout: Duration) {
        let mut h = self.0.borrow_mut();
        h.build += build;
        h.layout += layout;
    }

    pub fn presented(&self, gpu: GpuFrame) {
        let mut h = self.0.borrow_mut();
        let build = std::mem::take(&mut h.build);
        let layout = std::mem::take(&mut h.layout);
        for (ring, value) in
            h.stages
                .iter_mut()
                .zip([build, layout, gpu.acquire, gpu.submit, gpu.present])
        {
            ring.push(value);
        }
        let first = (h.next_key + CAPACITY - h.key_count) % CAPACITY;
        for i in 0..h.key_count {
            if let Some(at) = h.keys[(first + i) % CAPACITY].take() {
                let waited = gpu.end.duration_since(at);
                if waited <= STALE_KEY {
                    h.stages[5].push(waited);
                }
            }
        }
        h.key_count = 0;
    }

    /// 뷰 생성, Scene 배치, 표면 획득, GPU 준비·제출, present, 키→present 순서.
    pub fn snapshot(&self) -> [Summary; 6] {
        self.0.borrow().stages.each_ref().map(Samples::summary)
    }

    pub fn clear(&self) {
        *self.0.borrow_mut() = History::default();
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn quantiles_use_only_retained_samples() {
        let mut samples = Samples::default();
        assert_eq!(samples.summary().count, 0);
        for i in (1..=148).rev() {
            samples.push(Duration::from_millis(i));
        }
        assert_eq!(
            samples.summary(),
            Summary {
                count: 128,
                median_ms: 64.5,
                p95_ms: 122.,
                max_ms: 128.,
            }
        );
        let mut odd = Samples::default();
        for i in [3, 1, 2] {
            odd.push(Duration::from_millis(i));
        }
        assert_eq!(odd.summary().median_ms, 2.);
    }

    #[test]
    fn completed_frames_pair_every_key_with_its_first_present() {
        let times = FrameTimings::default();
        let end = Instant::now();
        let ms = Duration::from_millis;
        times.built_scene(ms(1), ms(2));
        times.key_received(end - ms(1001));
        times.key_received(end - ms(7));
        times.key_received(end - ms(5));
        let present = || GpuFrame {
            acquire: ms(3),
            submit: ms(4),
            present: ms(5),
            end,
        };
        times.presented(present());
        assert_eq!(
            times.snapshot().map(|s| s.median_ms),
            [1., 2., 3., 4., 5., 6.]
        );
        times.presented(present());
        let samples = times.snapshot();
        assert_eq!(samples[0].median_ms, 0.5);
        assert_eq!(samples[5].count, 2);
        times.clear();
        assert_eq!(times.snapshot(), [Summary::default(); 6]);
    }
}
