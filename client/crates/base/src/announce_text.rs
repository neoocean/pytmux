//! 화면 낭독기용 **패널 본문** 통지 규칙(pytmux-795 S2) — 「활성 패널에 무엇이 새로
//! 나타났나」를 디바운스·상한을 지켜 짧은 문장으로.
//!
//! [`crate::announce`](S1)가 «UI 상태가 바뀌었다»(탭·패널·모드·알림)를 읽는다면, 이쪽은
//! 패널 **글**을 읽는다. 터미널은 초당 수십 프레임이 바뀌므로 매 프레임을 넘기면 낭독기가
//! 폭주한다(설계 §6 위험 ①). 그래서 규칙이 넷이다:
//!
//! 1. **증분** — 마지막으로 읽은 화면(`spoken`)과 지금 화면을 견줘 **새로 생긴 줄만**
//!    읽는다. 스크롤로 밀린 화면(`[a,b,c]` → `[c,d,e]`)은 밀린 만큼을 맞춰 `d,e` 만,
//!    프롬프트 줄이 늘어난 것(`$` → `$ ls`)은 늘어난 꼬리 `ls` 만, 제자리 갱신(가운데
//!    한 줄이 바뀐 전체 화면 앱)은 바뀐 줄만 읽는다. 둘 중 **적게 읽는 해석**을 고른다.
//! 2. **디바운스** — 화면이 [`TextLimits::debounce_ms`] 동안 조용해야 읽는다(뒤끝
//!    디바운스). 글자 단위 에코(`l`,`s`)도 한 번(`ls`)으로 뭉친다. 쉬지 않고 쏟아지는
//!    출력은 [`TextLimits::max_wait_ms`] 마다 한 번은 읽는다(영영 안 읽히지 않게).
//! 3. **상한** — 한 번에 [`TextLimits::max_lines`] 줄·[`TextLimits::max_chars`] 글자까지.
//!    줄이 넘치면 «출력 N줄 — 마지막 줄: …» **요약 한 문장**으로 바꾸고, 글자가 넘치면
//!    자르고 `…` 를 붙인다.
//! 4. **일시중지** — [`PaneTextReader::set_paused`]. 멈춘 동안 쌓인 것은 재개 때 **읽지
//!    않는다**(밀린 것을 한꺼번에 읽으면 그것이 곧 폭주다).
//!
//! 그리고 S1 과 같은 약속: **첫 스냅샷과 패널이 바뀐 직후는 무음**이다. 이미 있던 글을
//! 새 일처럼 읽으면 소음이고, 패널 이동은 S1 이 «패널 N» 으로 이미 말했다. 재접속 직후의
//! 전체 재동기는 뷰가 [`PaneTextReader::reset`] 으로 알린다.
//!
//! 순수하다 — UI 의존 없음(계층 게이트)·시계를 안 읽는다. 시각은 인자(`now_ms`, 단조
//! 밀리초)로 받으므로 시험이 결정적이다. OS 에 넘기는 일(상류 `emit_a11y_content`)과
//! 깨울 시각을 거는 일은 뷰의 몫이다([`PaneTextReader::next_deadline`]).
//!
//! 문구는 한국어 원문이 키다(`i18n::t`/`tf`) — 영어 짝은 `i18n/en_core.rs`.
//!
//! ⚠ 정본(파이썬 Textual 클라)에는 대응이 없다 — TUI 의 낭독은 그 밑의 **터미널
//! 에뮬레이터**가 책임진다(설계 §3, 갈림 ⓒ OS 창 통합). 이 모듈 자체는 표면을 더하지 않는다 —
//! 일시중지의 입구(`Action::ToggleScreenReaderPause` · 팔레트 `screen-reader-pause` · 메뉴
//! `screen_reader_pause`)가 갈림 대장의 팔레트·메뉴 줄에 실렸다.

use crate::i18n::{t, tf};

/// 낭독 상한·박자. 기본값은 설계 §2 층 2 의 제안(250ms · 몇 줄)이다.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct TextLimits {
    /// 마지막 변화 뒤 이만큼 조용해야 읽는다.
    pub debounce_ms: u64,
    /// 변화가 쉬지 않아도 첫 변화 뒤 이만큼 지나면 읽는다.
    pub max_wait_ms: u64,
    /// 한 번에 읽을 최대 줄 수 — 넘치면 요약 한 문장.
    pub max_lines: usize,
    /// 한 번에 읽을 최대 글자 수(유니코드 스칼라) — 넘치면 자른다.
    pub max_chars: usize,
}

impl Default for TextLimits {
    fn default() -> Self {
        TextLimits {
            debounce_ms: 250,
            max_wait_ms: 1500,
            max_lines: 5,
            max_chars: 300,
        }
    }
}

/// 활성 패널 하나의 본문 낭독 상태. 뷰가 하나 들고 매 pump 에
/// [`observe`](Self::observe) → [`poll`](Self::poll) 한다.
#[derive(Debug, Clone, Default)]
pub struct PaneTextReader {
    limits: TextLimits,
    paused: bool,
    /// 지금 보고 있는 패널. `None` 이면 다음 관찰이 «첫 스냅샷»(무음)이다.
    pane: Option<i64>,
    /// 마지막으로 읽은(또는 읽은 셈 친) 화면 — 증분의 기준.
    spoken: Vec<String>,
    /// 가장 최근에 관찰한 화면.
    latest: Vec<String>,
    /// `spoken` 이후 첫 변화 시각(읽을 것이 있으면 `Some`).
    dirty_since: Option<u64>,
    /// 가장 최근 변화 시각.
    last_change: u64,
}

impl PaneTextReader {
    pub fn new(limits: TextLimits) -> Self {
        PaneTextReader {
            limits,
            ..Default::default()
        }
    }

    pub fn limits(&self) -> TextLimits {
        self.limits
    }

    pub fn is_paused(&self) -> bool {
        self.paused
    }

    /// 다음 관찰을 «첫 스냅샷»으로 만든다 — 재접속 직후의 전체 재동기처럼 화면이 통째로
    /// 새로 오는 때. 쌓인 것도 버린다.
    pub fn reset(&mut self) {
        self.pane = None;
        self.spoken.clear();
        self.latest.clear();
        self.dirty_since = None;
    }

    /// 활성 패널 `pane` 의 화면 행(위→아래, 줄마다 글자만)을 시각 `now_ms` 에 관찰한다.
    /// 첫 관찰·패널이 바뀐 관찰은 기준만 세우고 아무것도 쌓지 않는다.
    pub fn observe(&mut self, pane: i64, rows: &[String], now_ms: u64) {
        let rows = normalize(rows);
        if self.pane != Some(pane) {
            self.pane = Some(pane);
            self.spoken = rows.clone();
            self.latest = rows;
            self.dirty_since = None;
            return;
        }
        if rows == self.latest {
            return;
        }
        self.latest = rows;
        self.last_change = now_ms;
        if self.dirty_since.is_none() {
            self.dirty_since = Some(now_ms);
        }
        if self.paused {
            // 멈춘 동안은 기준이 화면을 따라간다 — 재개 때 밀린 것을 안 읽는다.
            self.spoken = self.latest.clone();
            self.dirty_since = None;
        }
    }

    /// 지금(`now_ms`) 읽을 문장. 디바운스가 안 찼거나 새 글이 없으면 `None`.
    pub fn poll(&mut self, now_ms: u64) -> Option<String> {
        let since = self.dirty_since?;
        let quiet = now_ms.saturating_sub(self.last_change) >= self.limits.debounce_ms;
        let overdue = now_ms.saturating_sub(since) >= self.limits.max_wait_ms;
        if !(quiet || overdue) {
            return None;
        }
        let lines = new_lines(&self.spoken, &self.latest);
        self.spoken = self.latest.clone();
        self.dirty_since = None;
        if self.paused {
            return None;
        }
        compose(&lines, &self.limits)
    }

    /// 뷰가 깨워 줘야 할 시각 — 이때 [`poll`](Self::poll) 하면 읽을 것이 나온다.
    /// 읽을 것이 없거나 멈춰 있으면 `None`.
    pub fn next_deadline(&self) -> Option<u64> {
        if self.paused {
            return None;
        }
        let since = self.dirty_since?;
        Some(
            (self.last_change + self.limits.debounce_ms).min(since + self.limits.max_wait_ms),
        )
    }

    /// 낭독 일시중지/재개. 상태가 실제로 바뀌면 그 사실을 알리는 문장을 돌려준다
    /// (멈춤을 알리는 문장은 멈춤의 예외다 — 말 없이 멈추면 고장으로 들린다).
    pub fn set_paused(&mut self, paused: bool) -> Option<String> {
        if self.paused == paused {
            return None;
        }
        self.paused = paused;
        // 어느 쪽으로 바뀌든 쌓인 것은 버린다: 멈출 때는 멈추라는 뜻이고, 재개할 때
        // 밀린 것을 읽으면 그것이 폭주다.
        self.spoken = self.latest.clone();
        self.dirty_since = None;
        Some(if paused {
            t("패널 낭독 일시중지").to_owned()
        } else {
            t("패널 낭독 재개").to_owned()
        })
    }
}

/// 줄마다 오른쪽 공백을 걷고 바닥의 빈 줄을 버린다(빈 칸 채움이 «변화»로 읽히지 않게).
fn normalize(rows: &[String]) -> Vec<String> {
    let mut out: Vec<String> = rows.iter().map(|r| r.trim_end().to_owned()).collect();
    while out.last().is_some_and(|r| r.is_empty()) {
        out.pop();
    }
    out
}

fn non_blank(rows: &[String]) -> impl Iterator<Item = String> + '_ {
    rows.iter().map(|r| r.trim().to_owned()).filter(|r| !r.is_empty())
}

/// `old` → `new` 에서 새로 나타난 줄(정규화된 행을 받는다). 두 해석 중 적게 읽는 쪽:
///
/// - **스크롤**: `old` 를 위에서 `s` 줄 밀면 `new` 의 머리와 맞는 가장 작은 `s`. 맞춘
///   구간의 마지막 줄(=`old` 의 마지막 줄)은 `new` 쪽이 그 줄로 **시작**하기만 하면 된다
///   — 커서 줄이 늘어난 것이고, 늘어난 꼬리만 읽는다. 맞는 `s` 가 없으면(`s = old.len()`)
///   `new` 전부가 새것이다.
/// - **제자리**: 같은 자리의 줄이 달라진 것만.
///
/// 같은 수면 스크롤(꼬리만 읽는다)을 고른다.
pub fn new_lines(old: &[String], new: &[String]) -> Vec<String> {
    let scroll = scroll_diff(old, new);
    let in_place: Vec<String> = new
        .iter()
        .enumerate()
        .filter(|(i, r)| old.get(*i) != Some(*r))
        .map(|(_, r)| r.trim().to_owned())
        .filter(|r| !r.is_empty())
        .collect();
    if scroll.len() <= in_place.len() {
        scroll
    } else {
        in_place
    }
}

fn scroll_diff(old: &[String], new: &[String]) -> Vec<String> {
    for s in 0..old.len() {
        let tail = &old[s..];
        let m = tail.len();
        if m > new.len() {
            continue;
        }
        let (last_old, last_new) = (&tail[m - 1], &new[m - 1]);
        if tail[..m - 1] == new[..m - 1] && last_new.starts_with(last_old.as_str()) {
            let mut out = Vec::new();
            let ext = last_new[last_old.len()..].trim();
            if !ext.is_empty() {
                out.push(ext.to_owned());
            }
            out.extend(non_blank(&new[m..]));
            return out;
        }
    }
    non_blank(new).collect()
}

/// 새 줄들을 낭독 한 문장으로. 줄이 상한을 넘으면 요약, 글자가 넘으면 자른다.
pub fn compose(lines: &[String], limits: &TextLimits) -> Option<String> {
    let last = lines.last()?;
    if lines.len() > limits.max_lines {
        let n = lines.len().to_string();
        let last = clip(last, limits.max_chars);
        // `last` 를 **마지막에** 끼운다 — 패널 글에 `{n}` 이 있어도 다시 치환되지 않게.
        return Some(tf(
            "출력 {n}줄 — 마지막 줄: {last}",
            &[("n", &n), ("last", &last)],
        ));
    }
    Some(clip(&lines.join("\n"), limits.max_chars))
}

/// 글자(스칼라) `max` 개까지. 넘치면 잘라 `…` 를 붙인다.
fn clip(s: &str, max: usize) -> String {
    if s.chars().count() <= max {
        return s.to_owned();
    }
    let mut out: String = s.chars().take(max).collect();
    out.push('…');
    out
}

#[cfg(test)]
#[path = "announce_text_tests.rs"]
mod tests;
