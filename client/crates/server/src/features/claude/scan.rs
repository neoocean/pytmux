//! 화면 스캔 상태 기계(정본 `servermixin._scan_claude` 와 그 phase 들).
//!
//! 둘로 나눈다. 화면 글에서 값을 읽는 [`Facts::read`] 는 느린 쪽이라 스캔 스레드가 하고, 그 값으로
//! 상태를 옮기는 [`Track::step`] 은 코어가 한다. 시계는 밖에서 받는다 — 정본과 같은 초 단위 값이라
//! 프레임 수로 세는 문턱도 시각의 차로 셈한다.

use super::input_box::{box_holds_cursor, input_box};
use super::marks;
use super::panestate::{ClaudePane, ClearPhase};
use super::promptvim;
use super::pytext::{head, splitlines, strip};
use super::state::{self, State, fmt_unknown_update};
use super::usage::{self, Account};

/// 정본의 flush 박자. 문턱을 프레임 수로 센다.
const FLUSH_HZ: f64 = 30.0;
/// 안 보이는 탭을 다시 읽는 최소 간격(초).
const BACKGROUND_SCAN: f64 = 0.1;
/// 헤더 표식을 내리기까지 이어서 못 본 프레임.
const HDR_MISS: u32 = 30;
/// 모델이 바뀌었다고 보기까지 이어서 본 프레임.
const MODEL_DEBOUNCE: u32 = 3;
/// 미인식 패널의 전경을 다시 묻는 간격과, 경고를 세우기까지의 시간(초).
const FMT_CHECK: f64 = 5.0;
const FMT_UNKNOWN: f64 = 60.0;
pub const FMT_UNKNOWN_MSG: &str = "⚠ Claude 포맷 미인식 — 추적 중단(버전 업데이트?)";
const LOG_TAIL_LINES: usize = 6;
const LOG_TAIL_COLS: usize = 160;
/// 턴이 끝났다고 보기까지 이어진 idle 프레임.
const DONE_IDLE: u32 = 3;
/// 자동 다시 그리기 사이의 최소 간격(초).
const REDRAW_DEBOUNCE: f64 = 10.0;
/// 권한 모드를 돌려 보는 횟수의 상한.
const PERM_TRIES: u32 = 8;
/// 승격 대기 큐에서 화면 프롬프트와 견줄 마지막 몇 개.
const PENDING_LOOKBACK: usize = 5;

/// `since` 에 처음 본 것이 지금 몇 번째 프레임인가. 처음이 1 이다.
fn frames(since: f64, now: f64) -> u32 {
    // 음수(시계가 되감긴 시험)는 0 으로 접힌다.
    1 + ((now - since) * FLUSH_HZ + 1e-7) as u32
}

/// 라이브 화면 한 장. 줄은 오른쪽 빈 칸까지 든다.
#[derive(Debug, Clone, Default)]
pub struct Snap {
    pub lines: Vec<String>,
    /// 다음 줄로 접힌 줄의 번호.
    pub wrap: Vec<usize>,
    pub cursor_y: usize,
}

/// 화면 한 장에서 읽은 것 전부.
#[derive(Debug, Clone, Default, PartialEq)]
pub struct Facts {
    pub state: Option<State>,
    pub busy_signal: bool,
    pub select_panel: bool,
    /// 커서가 Claude 입력칸 안에 있다.
    pub box_cursor: bool,
    pub managed: bool,
    pub auto_yes_ready: bool,
    /// footer 자리에서만 본 권한 모드.
    pub perm: Option<&'static str>,
    pub usage: Option<String>,
    pub welcome: bool,
    pub interrupted: bool,
    pub account: Option<Account>,
    pub running: Option<i64>,
    pub model: Option<String>,
    pub prompt: Option<String>,
    pub corrupt: bool,
    /// 입력칸의 글. 입력칸을 못 찾으면 `None`.
    pub composer: Option<String>,
    /// vim 모드 표시가 보인다.
    pub vim: bool,
    /// 상태를 못 읽은 화면의 맨 아랫줄들(진단용). 읽었으면 비어 있다.
    pub tail: String,
}

impl Facts {
    pub fn read(snap: &Snap) -> Facts {
        let text = snap.lines.join("\n");
        let state = state::state(&text);
        let lines = &snap.lines;
        Facts {
            state,
            busy_signal: state::busy_signal(&text),
            select_panel: state.is_none() && marks::select_panel(&text),
            box_cursor: state.is_none() && box_holds_cursor(lines, Some(snap.cursor_y)),
            managed: state::managed_settings_yes(&text),
            auto_yes_ready: state::auto_yes_ready(&text),
            perm: state::perm_mode(&text, true),
            usage: usage::usage(&text),
            welcome: state::has_welcome(&text),
            interrupted: state::interrupted(&text),
            account: usage::account(&text),
            running: usage::running_tokens(&text),
            model: usage::model_badge(&text),
            prompt: marks::prompt(&text),
            corrupt: corrupt(&text),
            composer: input_box(lines, &snap.wrap, Some(snap.cursor_y)),
            vim: text.contains("-- ")
                && promptvim::screen_mode(lines, snap.cursor_y, false) != "unknown",
            tail: if state.is_none() { tail(&text) } else { String::new() },
        }
    }
}

/// 화면이 깨진 표시: 대체 글자, 또는 상자 모서리가 위아래 한쪽만 남았다.
fn corrupt(text: &str) -> bool {
    let has = |set: [char; 3]| text.contains(set);
    text.contains('\u{fffd}') || has(['╭', '┌', '┏']) != has(['╰', '└', '┗'])
}

fn tail(text: &str) -> String {
    let lines: Vec<&str> = splitlines(text).into_iter().filter(|l| !strip(l).is_empty()).collect();
    let rows: Vec<String> = lines[lines.len().saturating_sub(LOG_TAIL_LINES)..]
        .iter()
        .map(|l| format!("  {}", repr(head(l, LOG_TAIL_COLS))))
        .collect();
    rows.join("\n")
}

/// 파이썬 `repr(str)` 의 모양. 안 보이는 글자를 이스케이프로 드러낸다.
fn repr(s: &str) -> String {
    let quote = if s.contains('\'') && !s.contains('"') { '"' } else { '\'' };
    let mut out = String::from(quote);
    for c in s.chars() {
        match c {
            '\\' => out.push_str("\\\\"),
            '\t' => out.push_str("\\t"),
            '\r' => out.push_str("\\r"),
            '\n' => out.push_str("\\n"),
            c if c == quote => out.extend(['\\', c]),
            c if c.is_control() || (c != ' ' && c.is_whitespace()) || c == '\u{ad}' => match c as u32 {
                n @ 0..=0xff => out.push_str(&format!("\\x{n:02x}")),
                n => out.push_str(&format!("\\u{n:04x}")),
            },
            c => out.push(c),
        }
    }
    out.push(quote);
    out
}

/// 한 번의 판정에 드는 바깥 값.
#[derive(Debug, Clone, Copy)]
pub struct Env<'a> {
    pub now: f64,
    /// 누가 이 패널을 보고 있다(활성 탭이거나 미리보기).
    pub visible: bool,
    /// 뒷탭이고 완료 알림을 아직 안 세웠다.
    pub announce: bool,
    pub auto_yes: bool,
    /// `off` · `idle` · `corruption`.
    pub auto_redraw: &'a str,
    pub clear_message: &'a str,
    /// 사용량 API 가 알려 준 계정.
    pub usage_account: Option<&'a str>,
    /// 전경 명령이 claude 다.
    pub fg_claude: bool,
}

/// 코어가 할 일.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct Out {
    /// 차례대로 패널에 쓸 바이트.
    pub writes: Vec<Vec<u8>>,
    /// 상태줄을 다시 보낸다.
    pub changed: bool,
    /// 상태가 바뀌어 블록을 다시 보내야 한다.
    pub dirty: bool,
    /// 앱이 다시 그리게 흔든다.
    pub redraw: bool,
    /// 뒷탭의 턴이 끝났다.
    pub done: bool,
    pub log: Option<String>,
    /// Claude 가 새로 나타났다.
    pub started: bool,
    /// 사용자가 `/clear` 를 쳤다.
    pub cleared: bool,
    /// Claude 가 완전히 사라졌다. 기록 파일의 자리를 잊는다.
    pub gone: bool,
}

impl Out {
    fn line(&mut self, text: &str) {
        self.writes.push(format!("{text}\r").into_bytes());
    }
}

/// 패널 하나의 Claude 상태와, 저장하지 않는 시각·큐.
#[derive(Debug, Clone, Default)]
pub struct Track {
    pub s: ClaudePane,
    /// 받은 출력의 판. 출력이 올 때마다 오른다.
    pub feed_seq: u64,
    deferred_seq: Option<u64>,
    scan_after: f64,
    idle_since: f64,
    hdr_since: f64,
    exit_since: f64,
    model_since: f64,
    pub account: Option<String>,
    pub account_full: Option<String>,
    pub clear_queue: Vec<String>,
    /// 입력칸이 비면 칠 `/rename`.
    pub pending_rename: Option<String>,
    pub vim: bool,
    /// 이 패널이 쓰는 기록 파일의 이름. 모르면 `None`.
    pub transcript: Option<String>,
    transcript_seen: Option<String>,
}

/// 지금 읽어야 하나.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Due {
    No,
    /// 작업 신호가 이 값과 다를 때만 읽는다.
    Peek(bool),
    Scan,
}

impl Track {
    /// 출력이 멎어도 시간이 지나면 확정될 것이 남았다.
    pub fn pending(&self) -> bool {
        let s = &self.s;
        (s.was_busy && s.claude == Some(State::Idle) && s.idle_frames < DONE_IDLE)
            || (s.hdr_claude && s.claude.is_none())
            || s.busy_exit_miss > 0
            || s.fmt_unknown
            || s.model_cand.is_some()
    }

    pub fn due(&self, now: f64, visible: bool, auto_yes: bool) -> Due {
        let s = &self.s;
        let pending = self.pending();
        if s.scan_seq == Some(self.feed_seq) && !pending {
            return Due::No;
        }
        let acting = auto_yes
            || s.prompt_clear_mode
            || s.perm_target.is_some()
            || self.pending_rename.is_some()
            || !s.pending_prompts.is_empty();
        if visible || s.claude.is_none() || pending || s.scan_seq.is_none() || acting
            || now + 1e-9 >= self.scan_after
        {
            return Due::Scan;
        }
        if self.deferred_seq == Some(self.feed_seq) {
            return Due::No;
        }
        Due::Peek(s.claude == Some(State::Busy))
    }

    /// `seq` 판을 미리 보니 작업 신호가 그대로였다.
    pub fn defer(&mut self, seq: u64) {
        self.deferred_seq = Some(seq);
    }

    /// 출력이 안 와도 다음 차례에 읽는다.
    pub fn force(&mut self) {
        self.s.scan_seq = None;
    }

    /// 정본의 `reset_pane` — 새 셸이 떴다.
    pub fn reset(&mut self) {
        self.s.reset();
        self.clear_queue.clear();
        (self.account, self.account_full) = (None, None);
        (self.transcript, self.transcript_seen) = (None, None);
        self.vim = false;
    }

    /// 화면 한 장(`seq` 판)을 먹인다. `session` 은 서버 전체의 Claude 세션 번호다.
    pub fn step(&mut self, seq: u64, f: &Facts, env: &Env, session: &mut i64) -> Out {
        let mut out = Out::default();
        let now = env.now;
        self.scan_after = now + BACKGROUND_SCAN;
        self.s.scan_seq = Some(seq);
        let old = self.s.claude;
        let mut new = f.state;
        if new.is_none() && old == Some(State::Idle) && f.box_cursor {
            // 자동완성 목록이 footer 를 덮은 화면이다.
            new = Some(State::Idle);
        }
        if new.is_none() && self.s.turn_open && self.s.hdr_claude && f.select_panel {
            // 질문 화면이다. idle 로 두면 자동 입력이 질문에 답한다.
            new = Some(State::Busy);
        }
        let old_hdr = self.s.hdr_claude;
        if new.is_none() && !old_hdr {
            self.vim = false;
        } else if new.is_some() && f.vim {
            self.vim = true;
        }
        self.format(new.is_some(), f, env, &mut out);
        // 상자마다 한 번만 확정한다. 두 번째 Enter 는 빈 프롬프트를 낸다.
        if f.managed && !self.s.managed_ok_active {
            out.writes.push(b"\r".to_vec());
        }
        self.s.managed_ok_active = f.managed;
        self.auto_yes(f, env.auto_yes, &mut out);
        self.usage(new, f, &mut out);
        let interrupted = new == Some(State::Idle) && f.interrupted;
        out.changed |= std::mem::replace(&mut self.s.interrupted, interrupted) != interrupted;
        self.header(new.is_some(), now, &mut out);
        if new.is_some() && old.is_none() {
            self.started(old_hdr, session, &mut out);
        }
        if f.welcome && !self.s.welcome_seen && old.is_some() {
            out.cleared = true;
            self.new_session(session);
            out.changed = true;
        }
        self.s.welcome_seen = f.welcome;
        if new.is_some() {
            self.account(f, env.usage_account);
            out.changed |= self.model(f.model.as_deref(), now);
        }
        let swap = self.swapped(new, f.running);
        self.promote(old, new, swap, f, now, &mut out);
        self.settle(new, f, env, &mut out);
        self.idle(new, f, &mut out);
        if old == Some(State::Busy) && new == Some(State::Idle) && self.s.prompt_clear_mode {
            self.advance_clear(env.clear_message, session, &mut out);
        }
        let warn = self.s.fmt_unknown.then_some((FMT_UNKNOWN_MSG, "fmt_unknown"));
        if self.s.warn.as_deref() != warn.map(|w| w.0) {
            self.s.warn = warn.map(|w| w.0.into());
            self.s.warn_kind = warn.map(|w| w.1.into());
            self.s.warn_n = None;
            out.changed = true;
        }
        out
    }

    fn format(&mut self, recognized: bool, f: &Facts, env: &Env, out: &mut Out) {
        let s = &mut self.s;
        if recognized {
            s.fmt_check_mono = 0.0;
            if s.fmt_unknown || s.fmt_first_mono.is_some() {
                (s.fmt_first_mono, s.fmt_logged) = (None, false);
                out.changed |= std::mem::take(&mut s.fmt_unknown);
            }
            return;
        }
        if env.now < s.fmt_check_mono {
            return;
        }
        s.fmt_check_mono = env.now + FMT_CHECK;
        let (first, unknown) =
            fmt_unknown_update(s.fmt_first_mono, false, env.fg_claude, env.now, FMT_UNKNOWN);
        s.fmt_first_mono = first;
        if unknown && !s.fmt_logged {
            out.log = Some(format!(
                "screen tail (footer 형식 진단 — claude.py _IDLE_ANCHORS 갱신용):\n{}",
                f.tail
            ));
        }
        s.fmt_logged = unknown;
        out.changed |= std::mem::replace(&mut s.fmt_unknown, unknown) != unknown;
    }

    /// 자동 모드 패널의 권한 확인을 «예» 로 확정한다. 셀렉터가 이미 놓인 것만 누른다.
    fn auto_yes(&mut self, f: &Facts, on: bool, out: &mut Out) {
        let s = &mut self.s;
        if !on {
            s.auto_yes_active = false;
            return;
        }
        if let Some(p) = f.perm {
            // 확인 상자가 뜬 화면에는 footer 가 없어서, 보일 때 재 둔 값을 쓴다.
            s.perm_seen = Some(p.into());
        }
        let ready = s.hdr_claude && s.perm_seen.as_deref() == Some("auto") && f.auto_yes_ready;
        if ready && !s.auto_yes_active {
            out.writes.push(b"\r".to_vec());
        }
        s.auto_yes_active = ready;
    }

    fn usage(&mut self, new: Option<State>, f: &Facts, out: &mut Out) {
        let s = &mut self.s;
        let usage = match (new, &f.usage) {
            (None, _) => None,
            (_, Some(u)) => Some(u.clone()),
            // 환영 화면은 빈 컨텍스트다. 앞 세션의 값을 버린다.
            _ if f.welcome => None,
            _ => s.usage.clone(),
        };
        if new != s.claude {
            out.dirty = true;
        }
        if new != s.claude || usage != s.usage {
            (s.claude, s.usage, out.changed) = (new, usage, true);
        }
    }

    fn header(&mut self, seen: bool, now: f64, out: &mut Out) {
        let s = &mut self.s;
        if seen {
            (s.hdr_claude, s.hdr_claude_miss) = (true, 0);
        } else if s.hdr_claude {
            if s.hdr_claude_miss == 0 {
                self.hdr_since = now;
            }
            s.hdr_claude_miss = frames(self.hdr_since, now);
            if s.hdr_claude_miss >= HDR_MISS {
                s.hdr_claude = false;
                s.perm_seen = None;
                self.transcript = None;
                out.gone = true;
            }
        }
    }

    fn started(&mut self, old_hdr: bool, session: &mut i64, out: &mut Out) {
        if !old_hdr || self.looks_new() {
            self.s.swap_peak = 0;
            *session += 1;
            self.s.session_id = *session;
        }
        if !old_hdr {
            (self.s.model, self.s.model_cand, self.s.model_cand_n) = (None, None, 0);
        }
        (self.account, self.account_full) = (None, None);
        out.started = true;
    }

    /// 기록 파일이 바뀌었으면 새 프로세스다. 모르면 새것으로 본다.
    fn looks_new(&mut self) -> bool {
        let Some(cur) = self.transcript.clone() else { return true };
        self.transcript_seen.replace(cur.clone()).is_none_or(|seen| seen != cur)
    }

    fn new_session(&mut self, session: &mut i64) {
        self.s.swap_peak = 0;
        self.s.usage = None;
        *session += 1;
        self.s.session_id = *session;
    }

    fn account(&mut self, f: &Facts, api: Option<&str>) {
        if self.account.is_some() {
            return;
        }
        if let Some(a) = f.account.as_ref().filter(|a| !a.alias.is_empty()) {
            self.account = Some(a.alias.clone());
            self.account_full = Some(a.full.clone());
        } else if let Some(a) = api.filter(|a| !a.is_empty() && *a != "unknown") {
            self.account = Some(a.into());
        }
    }

    fn model(&mut self, seen: Option<&str>, now: f64) -> bool {
        let s = &mut self.s;
        let new = seen.filter(|m| !m.is_empty() && s.model.as_deref() != Some(m));
        let mut confirmed = false;
        if let (Some(m), Some(_)) = (new, &s.model) {
            if s.model_cand.as_deref() != Some(m) {
                s.model_cand = Some(m.into());
                self.model_since = now;
            }
            s.model_cand_n = frames(self.model_since, now);
            if s.model_cand_n < MODEL_DEBOUNCE {
                return false;
            }
        }
        if let Some(m) = new {
            s.model = Some(m.into());
            confirmed = true;
        }
        (s.model_cand, s.model_cand_n) = (None, 0);
        confirmed
    }

    /// busy 가 이어지는 동안 토큰 수가 크게 줄었으면 다음 응답이 시작된 것이다.
    fn swapped(&mut self, new: Option<State>, running: Option<i64>) -> bool {
        let peak = &mut self.s.swap_peak;
        if new != Some(State::Busy) {
            *peak = 0;
            return false;
        }
        let Some(n) = running else { return false };
        let swap = *peak > 0 && n < *peak - (*peak / 2).max(50);
        *peak = if swap { n.max(0) } else { n.max(*peak) };
        swap
    }

    /// 응답 경계에서 큐의 다음 프롬프트를 «지금 처리 중» 으로 올린다.
    fn promote(
        &mut self,
        old: Option<State>,
        new: Option<State>,
        swap: bool,
        f: &Facts,
        now: f64,
        out: &mut Out,
    ) {
        let s = &mut self.s;
        if new.is_none() {
            s.pending_prompts.clear();
            s.busy_exit_miss = 0;
            (s.perm_mode, s.perm_target) = (None, None);
            s.bypass_seen = false;
            return;
        }
        let exit = old == Some(State::Busy) && new != Some(State::Busy);
        let mut boundary = false;
        if exit && new == Some(State::Idle) {
            // 스피너가 한 프레임 사라진 것일 수 있다.
            s.busy_exit_miss = 1;
            self.exit_since = now;
        } else if s.busy_exit_miss > 0 && new == Some(State::Idle) {
            boundary = frames(self.exit_since, now) >= 2;
            if boundary {
                s.busy_exit_miss = 0;
            }
        } else {
            s.busy_exit_miss = 0;
            boundary = exit;
        }
        if (boundary || (swap && new == Some(State::Busy))) && !s.pending_prompts.is_empty() {
            s.last_prompt = s.pending_prompts.remove(0);
            out.changed = true;
        }
        // 우리를 안 거치고 들어간 프롬프트(원격 제어 등)는 화면에서 읽는다.
        if let Some(p) = &f.prompt {
            let recent = &s.pending_prompts[s.pending_prompts.len().saturating_sub(PENDING_LOOKBACK)..];
            if *p != s.last_prompt && !recent.contains(p) {
                s.last_prompt.clone_from(p);
                out.changed = true;
            }
        }
    }

    fn settle(&mut self, new: Option<State>, f: &Facts, env: &Env, out: &mut Out) {
        let s = &mut self.s;
        let was_stable = s.idle_frames >= DONE_IDLE;
        if new == Some(State::Idle) {
            if s.idle_frames == 0 {
                self.idle_since = env.now;
            }
            s.idle_frames = frames(self.idle_since, env.now);
            if s.idle_frames >= DONE_IDLE {
                s.turn_open = false;
            }
        } else {
            s.idle_frames = 0;
            if new == Some(State::Busy) {
                (s.turn_open, s.was_busy) = (true, true);
            }
        }
        let done = s.was_busy && new == Some(State::Idle) && s.idle_frames >= DONE_IDLE;
        if done
            && !was_stable
            && env.auto_redraw != "off"
            && env.now - s.auto_redraw_ts >= REDRAW_DEBOUNCE
            && (env.auto_redraw == "idle" || f.corrupt)
        {
            s.auto_redraw_ts = env.now;
            out.redraw = true;
        }
        if done && env.announce {
            s.was_busy = false;
            (out.done, out.changed) = (true, true);
        }
    }

    fn idle(&mut self, new: Option<State>, f: &Facts, out: &mut Out) {
        if new != Some(State::Idle) {
            return self.perm_reset();
        }
        // 치는 중인 글에 끼어들지 않는다. 화면은 키보다 늦으므로 친 글(`inbuf`)도 본다.
        if f.composer.as_deref().unwrap_or_default().is_empty()
            && self.s.inbuf.is_empty()
            && let Some(name) = self.pending_rename.take()
        {
            out.line(&format!("/rename {name}"));
        }
        let s = &mut self.s;
        if let Some(p) = f.perm {
            if s.perm_mode.as_deref() != Some(p) {
                s.perm_mode = Some(p.into());
                out.changed = true;
            }
            if p == "bypass" && !s.bypass_seen {
                s.bypass_seen = true;
                out.changed = true;
            }
        }
        if let Some(target) = self.s.perm_target.clone()
            && self.perm_step(f.perm, &target, out)
        {
            self.s.perm_target = None;
        }
    }

    pub fn perm_reset(&mut self) {
        self.s.cam_tries = 0;
        self.s.cam_last = None;
        self.s.cam_seen.clear();
    }

    /// shift+tab 을 한 번 눌러 `target` 으로 간다. 끝났으면(도달·포기) true.
    ///
    /// 순환 차례가 판마다 달라 매번 footer 를 다시 본다. `auto` 가 없는 계정이면 한 바퀴 돈 뒤
    /// `accept` 에 멈춘다.
    fn perm_step(&mut self, mode: Option<&'static str>, target: &str, out: &mut Out) -> bool {
        let Some(mode) = mode else { return false };
        let s = &mut self.s;
        let round = target == "auto" && s.cam_seen.contains(mode);
        let goal = if round && mode != "auto" { "accept" } else { target };
        if mode == goal || (mode == "bypass" && target != "bypass") {
            self.perm_reset();
            return true;
        }
        if s.cam_last.as_deref() == Some(mode) && s.cam_tries > 0 {
            return false;
        }
        if s.cam_tries >= PERM_TRIES {
            return true;
        }
        s.cam_tries += 1;
        s.cam_last = Some(mode.into());
        s.cam_seen.insert(mode.into());
        out.writes.push(b"\x1b[Z".to_vec());
        false
    }

    fn advance_clear(&mut self, message: &str, session: &mut i64, out: &mut Out) {
        match self.s.clear_phase {
            None => {
                out.line(message);
                self.s.clear_phase = Some(ClearPhase::Doc);
            }
            Some(ClearPhase::Doc) => {
                out.line("/clear");
                self.s.clear_phase = Some(ClearPhase::Clear);
                self.new_session(session);
            }
            Some(ClearPhase::Clear) => {
                self.s.clear_phase = None;
                out.writes.extend(self.drain_clear());
            }
        }
    }

    /// 큐의 다음 명령을 꺼내 칠 글로 준다.
    fn drain_clear(&mut self) -> Option<Vec<u8>> {
        if self.clear_queue.is_empty() {
            return None;
        }
        let next = self.clear_queue.remove(0);
        let keys = format!("{next}\r").into_bytes();
        self.s.last_prompt = next;
        self.s.clear_phase = None;
        Some(keys)
    }

    // ── 명령 ─────────────────────────────────────────────────────────────

    /// 프롬프트 단위 클리어를 켜고 끈다. 값이 없으면 뒤집는다.
    pub fn set_prompt_clear(&mut self, value: Option<bool>) -> bool {
        let on = value.unwrap_or(!self.s.prompt_clear_mode);
        self.s.prompt_clear_mode = on;
        if !on {
            self.s.clear_phase = None;
            self.clear_queue.clear();
        }
        on
    }

    /// 클리어 큐에 넣는다. 한가하면 바로 칠 글을 준다.
    pub fn queue_add(&mut self, cmd: &str) -> Option<Vec<u8>> {
        let cmd = strip(cmd);
        if cmd.is_empty() {
            return None;
        }
        self.clear_queue.push(cmd.into());
        self.s.prompt_clear_mode = true;
        if self.s.clear_phase.is_none() && self.s.claude == Some(State::Idle) {
            return self.drain_clear();
        }
        None
    }

    /// 자동 «예» 를 켜고 끌 때. 지금 떠 있는 상자에는 안 누른다.
    pub fn arm_auto_yes(&mut self, on: bool) {
        self.s.auto_yes_active = on;
        if on {
            self.force();
        } else {
            self.s.perm_seen = None;
        }
    }

    pub fn aim_perm_mode(&mut self, target: &str) {
        self.s.perm_target = Some(target.into());
        self.perm_reset();
        self.force();
    }

    /// 친 바이트에서 프롬프트를 모은다(정본 `_track_prompt`).
    pub fn typed(&mut self, data: &[u8]) {
        for k in super::keys::keys(data) {
            use super::keys::Key;
            match k {
                Key::Escape { .. } => {}
                Key::Newline => self.s.inbuf.push('\n'),
                Key::Enter => {
                    let line = strip(&self.s.inbuf).replace('\n', " ");
                    if line.is_empty() {
                    } else if self.s.claude == Some(State::Busy) {
                        self.s.pending_prompts.push(line);
                    } else {
                        self.s.last_prompt = line;
                    }
                    self.s.inbuf.clear();
                }
                Key::Back => {
                    self.s.inbuf.pop();
                }
                Key::Char(c) => self.s.inbuf.push(c),
                Key::Ctrl(_) => {}
            }
        }
        super::keys::keep_last(&mut self.s.inbuf, 500);
    }
}
