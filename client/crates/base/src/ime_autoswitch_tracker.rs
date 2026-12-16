//! 한/영 자동 전환 M1·M2 — 낱말 버퍼 · 되돌리기 창의 **순수 상태 기계**(pytmux-868 · 869).
//!
//! 정본 `pytmuxlib/ime/autoswitch.py` 의 `Tracker` 와 **같은 사건 열에 같은 출력 열**을 낸다(답지 =
//! `scripts/gen_ime_autoswitch.py` 의 `tracker` 칸 → `proto/tests/fixtures/ime_autoswitch.json`,
//! 대조 = `proto/tests/ime_autoswitch_conformance.rs`). 시나리오 §8.1 · §8.3 · §10.1 · §10.3.
//!
//! 이 상태 기계는 소켓도 화면도 시계도 모른다 — 뷰(`gui/src/session_view.rs`)가 키를 사건으로 옮겨
//! 먹이고, 나온 [`Action`] 을 보내기만 한다. 그래서 «키 반응 · 취소 조건 · 결과 바이트» 가 두 클라에서
//! 같다(pytmux-185).
//!
//! - I5 — [`Mode::Off`] 면 상태를 하나도 안 갖고 받은 것을 그대로 [`Action::Send`] 한다.
//! - I3 — 교정의 사용자 경계 글자(스페이스 · `. , ? !` — [`is_boundary`])는 `then` 에, 되돌리기의 사용자 Backspace 는 `fallback` 에 실린다.
//! - 되돌리기 창은 교정을 **보낸 순간** 연다(회신을 안 기다린다 — 서버가 같은 클라의 입력을 줄
//!   세워 교정 뒤에 대조하므로, 교정이 거절됐으면 그 되돌리기의 에코 대조가 실패해 Backspace 하나가
//!   평소대로 간다). 회신이 거절이면 창을 닫는다.

use std::collections::{BTreeMap, HashSet, VecDeque};
use std::io;
use std::path::PathBuf;
use std::time::SystemTime;

use super::{END_PUNCT, Kind, LEAD_PUNCT, MAX_WORD, keep_file, why, word_parts};
use crate::keys::{Key, Mods};

/// 서버 명령 이름(정본 `autoswitch.ACTION_FIX` = `ime/fix.py` 의 `ACTION`).
pub const ACTION_FIX: &str = "ime-fix";
pub const CAP_CHECK_LEFT: &str = "ime-fix-check-left";
pub const CAP_CHECK_PROMPT: &str = "ime-fix-check-prompt";
/// 교정 뒤에 붙는 사용자의 키의 기본 — 스페이스 하나. 실제 `then` 은 교정을 건 경계 글자다.
pub const FIX_THEN: &str = " ";
/// 에코를 기다릴 상한(ms) — 서버 기본값과 같다.
pub const FIX_WAIT_MS: u32 = 150;
/// 회신을 기다리는 교정의 수 상한.
pub const PENDING_MAX: usize = 32;

/// `ime-autoswitch` 의 값(시나리오 §9.1). 기본 [`Mode::Off`].
///
/// [`Mode::Claude`](pytmux-962)는 상태 기계의 모드가 **아니라 설정**이다 — 뷰가 키마다 활성 패널이
/// Claude 패널인지 보고 [`Mode::resolve`] 로 `On`/`Off` 로 풀어 [`Tracker`] 에 먹인다. 상태 기계에 그대로
/// 오면 `Off` 다(정본 `Tracker` 가 모르는 값을 `off` 로 읽는 것과 같다).
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub enum Mode {
    #[default]
    Off,
    Suggest,
    On,
    /// Claude Code 패널에서만 `On`, 그 밖은 `Off` 와 같은 바이트(I5).
    Claude,
}

impl Mode {
    /// 상태 기계의 모드(정본 `autoswitch.MODES`).
    pub const ALL: [Mode; 3] = [Mode::Off, Mode::Suggest, Mode::On];
    /// 설정 값 전부(정본 `autoswitch.SETTINGS` · `cmdmap.AUTOSWITCH_MODES`).
    pub const SETTINGS: [Mode; 4] = [Mode::Off, Mode::Suggest, Mode::On, Mode::Claude];

    pub fn as_str(self) -> &'static str {
        match self {
            Mode::Off => "off",
            Mode::Suggest => "suggest",
            Mode::On => "on",
            Mode::Claude => "claude",
        }
    }

    /// 모르는 낱말은 [`Mode::Off`] 다(입력을 고쳐 쓰는 기능은 「모르면 안 켠다」 · 정본 `SETTINGS`).
    pub fn parse(s: &str) -> Mode {
        match s {
            "suggest" => Mode::Suggest,
            "on" => Mode::On,
            "claude" => Mode::Claude,
            _ => Mode::Off,
        }
    }

    /// 설정 값 → 이 패널에서 상태 기계가 쓸 모드(정본 `autoswitch.resolve_mode`). `Claude` 는 Claude
    /// 패널에서만 `On`, 그 밖은 `Off`.
    pub fn resolve(self, is_claude: bool) -> Mode {
        match self {
            Mode::Claude if is_claude => Mode::On,
            Mode::Claude => Mode::Off,
            m => m,
        }
    }
}

/// 서버 `ime-fix` 한 줄(계약 = `pytmuxlib/ime/fix.py` 머리말).
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Fix {
    pub id: u64,
    pub expect: String,
    pub replace: String,
    pub then: String,
    /// 거절이면 이것이 간다 — 되돌리기의 사용자 Backspace(교정이면 `None` = `then`).
    pub fallback: Option<String>,
    pub undo: bool,
    pub check_left: bool,
    pub check_prompt: bool,
    /// "ko" | "en" — 되돌리기는 `None`.
    pub to_mode: Option<&'static str>,
}

/// 상태 기계가 내는 일.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Action {
    /// 평소 입력으로 보낸다(이어진 것은 하나로 합친다).
    Send(String),
    /// 서버 `ime-fix` 를 보낸다.
    Fix(Fix),
    /// 배지 피드백만(`suggest` · 회신 뒤 `fix`/`undo`).
    Note { what: &'static str, to_mode: Option<&'static str> },
}

/// 배지 피드백 낱말(§9.3) — `(what, to_mode, 낱말)`. 정본 `FEEDBACK_LABELS` 와 같다(답지가 잰다).
pub const FEEDBACK_LABELS: &[(&str, Option<&str>, &str)] = &[
    ("fix", Some("ko"), "EN→한"),
    ("fix", Some("en"), "한→EN"),
    ("suggest", Some("ko"), "한?"),
    ("suggest", Some("en"), "EN?"),
    ("undo", None, "↶"),
];

/// 피드백 낱말 — 모르는 짝이면 `None`(안 그린다).
pub fn feedback_label(what: &str, to_mode: Option<&str>) -> Option<&'static str> {
    FEEDBACK_LABELS
        .iter()
        .find(|(w, m, _)| *w == what && (*m == to_mode || *w == "undo"))
        .map(|(_, _, label)| *label)
}

/// 낱말 경계 = 교정을 거는 사용자의 키 하나(pytmux-960 · 863 Q3 · 정본 `BOUNDARY`): 스페이스 +
/// 문장부호 `. , ? !`([`super::TRAIL_PUNCT`] — 두벌식 두 자판에서 같은 키). ⛔ Enter 는 안 건다(실행 직전에
/// 명령이 바뀐다 — 제어 문자라 버퍼를 비울 뿐이다).
pub fn is_boundary(c: char) -> bool {
    boundary_str(c).is_some()
}

/// 경계 글자 → `then` 에 실을 글(`&'static str` — [`Fix::then`]). 경계가 아니면 `None`. 이 표가 경계의
/// 한 벌이다 — 정본 `BOUNDARY` 와 같은지는 `ime_autoswitch_conformance` 가 글자마다 잰다.
fn boundary_str(c: char) -> Option<&'static str> {
    Some(match c {
        ' ' => " ",
        '.' => ".",
        ',' => ",",
        '?' => "?",
        '!' => "!",
        _ => return None,
    })
}

/// C0 · DEL · C1 제어 문자 — 낱말을 끊고 버퍼를 비운다(정본 `is_control`).
pub fn is_control(c: char) -> bool {
    let o = c as u32;
    o < 0x20 || o == 0x7F || (0x80..=0x9F).contains(&o)
}

/// 패널로 가는 키 한 건이 상태 기계에 무엇인가(정본 `classify_key` — 키 이름 표기만 다르다).
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum KeyEvent {
    /// 글자 한 개 — 보낼 바이트가 그 글자의 UTF-8 그대로일 때만.
    Text(char),
    /// 수식 없는 Backspace — 보낼 바이트(latin-1 로 편 글).
    Backspace(String),
    /// 그 밖 전부 — 버퍼를 비운다.
    Other,
}

/// 키 + 보낼 바이트 → [`KeyEvent`]. kitty 패널이 CSI u 로 바꾼 키 · 편집 키 번역이 바꾼 키는
/// 바이트가 글자와 달라 [`KeyEvent::Other`] 다.
pub fn classify_key(key: Key, mods: Mods, bytes: &[u8]) -> KeyEvent {
    if bytes.is_empty() {
        return KeyEvent::Other;
    }
    match key {
        Key::Backspace if mods == Mods::NONE => {
            KeyEvent::Backspace(bytes.iter().map(|&b| char::from(b)).collect())
        }
        Key::Char(c) if mods == Mods::NONE && !is_control(c) => {
            let mut buf = [0u8; 4];
            if c.encode_utf8(&mut buf).as_bytes() == bytes {
                KeyEvent::Text(c)
            } else {
                KeyEvent::Other
            }
        }
        _ => KeyEvent::Other,
    }
}

#[derive(Clone, Debug)]
struct UndoWindow {
    id: u64,
    original: String,
    fixed: String,
    then: String,
    learnable: bool,
}

#[derive(Clone, Debug)]
struct Pending {
    id: u64,
    what: &'static str,
    to_mode: Option<&'static str>,
    /// Original correction id and normalized word. Present only for learnable undos.
    learning: Option<(u64, String)>,
}

/// 낱말 버퍼 + 되돌리기 창(§8.3 · §10.1). 클라 하나에 하나 — 패널이 바뀌면 뷰가 [`Tracker::reset`].
#[derive(Clone, Debug, Default)]
pub struct Tracker {
    mode: Mode,
    undo: bool,
    user_keep: HashSet<String>,
    keep_path: Option<PathBuf>,
    keep_stamp: Option<(SystemTime, u64)>,
    file_keep: HashSet<String>,
    undone_once: HashSet<String>,
    why_counts: BTreeMap<&'static str, u64>,
    buf: String,
    buf_len: usize,
    overflow: bool,
    // 빈 버퍼에서 지웠으면 화면에서 다음 낱말의 앞 경계를 확인해야 한다.
    check_left: bool,
    first_word: bool,
    window: Option<UndoWindow>,
    next_id: u64,
    /// 회신을 기다리는 교정 — reset 과 무관하다.
    pending: VecDeque<Pending>,
}

impl Tracker {
    pub fn new(mode: Mode, undo: bool, user_keep: &[&str]) -> Self {
        let path = crate::config::ConfigEnv::for_ime_keep().write_path().with_file_name(keep_file::FILENAME);
        Self::with_keep_path(mode, undo, user_keep, Some(path))
    }

    /// Explicit dictionary path. With None, learning stays in this tracker.
    pub fn with_keep_path(mode: Mode, undo: bool, user_keep: &[&str], keep_path: Option<PathBuf>) -> Self {
        Tracker {
            mode: mode.resolve(false),
            undo,
            user_keep: user_keep.iter().map(|s| s.to_lowercase()).collect(),
            keep_path,
            next_id: 1,
            first_word: true,
            ..Tracker::default()
        }
    }

    /// Counts by fixed reason token. No input text is returned.
    pub fn why_counts(&self) -> &BTreeMap<&'static str, u64> {
        &self.why_counts
    }

    pub fn mode(&self) -> Mode {
        self.mode
    }

    pub fn needs_left_check(&self) -> bool {
        self.check_left
    }

    /// 되돌리기 창이 열려 있나(진단·시험).
    pub fn undo_window_open(&self) -> bool {
        self.window.is_some()
    }

    /// 지금 버퍼(진단·시험 — ⛔ 로그에 남기지 않는다: 사용자의 글이다).
    pub fn word(&self) -> &str {
        &self.buf
    }

    pub fn configure(&mut self, mode: Option<Mode>, undo: Option<bool>) {
        if let Some(mode) = mode.map(|m| m.resolve(false))
            && mode != self.mode
        {
            self.mode = mode;
            self.reset();
        }
        if let Some(undo) = undo {
            self.undo = undo;
            if !undo {
                self.window = None;
            }
        }
    }

    /// 버퍼 · 넘침 · 되돌리기 창을 비운다(§8.3).
    pub fn reset(&mut self) {
        self.buf.clear();
        self.buf_len = 0;
        self.overflow = false;
        self.check_left = false;
        self.first_word = true;
        self.window = None;
    }

    /// 확정 글자열(키 한 개의 글자 또는 IME 확정 덩어리).
    pub fn text(&mut self, s: &str, preedit: bool, can_fix: bool, can_check_left: bool) -> Vec<Action> {
        self.text_with_prompt(s, preedit, can_fix, can_check_left, false)
    }

    pub fn text_with_prompt(&mut self, s: &str, preedit: bool, can_fix: bool, can_check_left: bool,
                            can_check_prompt: bool) -> Vec<Action> {
        if self.mode == Mode::Off {
            return if s.is_empty() { Vec::new() } else { vec![Action::Send(s.to_string())] };
        }
        let mut out = Vec::new();
        for c in s.chars() {
            // Keep a leading dot in the buffer as part of a filename or path.
            if let Some(window) = &mut self.window
                && !preedit
                && !window.then.ends_with(' ')
                && window.then.chars().count() < MAX_WORD
                && (END_PUNCT.contains(c) || c == ' ')
            {
                window.then.push(c);
                push_send(&mut out, c);
                continue;
            }
            let leading = super::TRAIL_PUNCT.contains(&c)
                && !self.overflow
                && (c == '.' || self.window.is_none())
                && self.buf.chars().all(|p| p == '.' || LEAD_PUNCT.contains(p));
            if let Some(b) = boundary_str(c).filter(|_| !leading) {
                self.boundary(b, &mut out, preedit, can_fix, can_check_left, can_check_prompt);
            } else if is_control(c) {
                self.reset();
                push_send(&mut out, c);
            } else {
                self.window = None;
                if self.overflow || self.buf_len >= MAX_WORD {
                    self.overflow = true;
                } else {
                    self.buf.push(c);
                    self.buf_len += 1;
                }
                push_send(&mut out, c);
            }
        }
        out
    }

    /// 수식 없는 Backspace. `bs` = 평소 경로가 보낼 바이트(글).
    pub fn backspace(&mut self, bs: &str, can_fix: bool) -> Vec<Action> {
        if self.mode == Mode::Off {
            return vec![Action::Send(bs.to_string())];
        }
        let win = self.window.take();
        if let Some(win) = win
            && self.undo
            && can_fix
            && self.mode == Mode::On
        {
            self.reset();
            let expect = format!("{}{then}", win.fixed, then = win.then);
            let learning = win.learnable.then(|| (win.id, word_parts(&win.original).1.to_lowercase()));
            return vec![self.fix(
                expect, win.original, Some(bs.to_string()), true, None, "undo", win.then, learning, false, false,
            )];
        }
        if self.buf.pop().is_some() {
            self.buf_len -= 1;
        } else {
            self.check_left = true;
        }
        vec![Action::Send(bs.to_string())]
    }

    /// 그 밖의 키 — 버퍼를 비운다(키 자체는 뷰가 평소대로 보낸다).
    pub fn other(&mut self) -> Vec<Action> {
        self.reset();
        Vec::new()
    }

    /// `ime_fix` 회신. 통과면 피드백 한 줄, 거절이면 그 교정의 되돌리기 창을 닫는다.
    pub fn result(&mut self, id: Option<u64>, ok: bool) -> Vec<Action> {
        let Some(id) = id else { return Vec::new() };
        let Some(pos) = self.pending.iter().position(|p| p.id == id) else {
            return Vec::new();
        };
        let Pending { what, to_mode, learning, .. } = self.pending.remove(pos).expect("위치를 방금 찾았다");
        if !ok {
            if self.window.as_ref().is_some_and(|w| w.id == id) {
                self.window = None;
            }
            for pending in &mut self.pending {
                if pending.learning.as_ref().is_some_and(|(fix_id, _)| *fix_id == id) {
                    pending.learning = None;
                }
            }
            return Vec::new();
        }
        if let Some((_, word)) = learning {
            self.learn(word);
        }
        vec![Action::Note { what, to_mode }]
    }

    fn learn(&mut self, word: String) {
        if self.user_keep.contains(&word)
            || self.file_keep.contains(&word)
            || self.undone_once.insert(word.clone())
        {
            return;
        }
        if let Some(path) = &self.keep_path {
            match keep_file::add(path, &word) {
                Ok(words) => {
                    self.file_keep = words;
                    self.keep_stamp = None;
                }
                Err(err) => {
                    eprintln!("IME dictionary save failed ({}): {err}", path.display());
                    return; // Retry on the next successful undo.
                }
            }
        } else {
            self.user_keep.insert(word.clone());
        }
        self.undone_once.remove(&word);
    }

    /// 경계 글자 `b` — 앞 낱말을 판정한다. `b` 는 어느 갈래에서든 한 번 간다(I3).
    fn boundary(&mut self, b: &'static str, out: &mut Vec<Action>, preedit: bool, can_fix: bool, can_check_left: bool, can_check_prompt: bool) {
        let word = std::mem::take(&mut self.buf);
        let (overflow, check_left, first_word) = (self.overflow, self.check_left, self.first_word);
        self.reset();
        self.first_word = first_word && word.is_empty() && !overflow && b == " ";
        if preedit || overflow || word.is_empty() {
            push_send_str(out, b);
            return;
        }
        self.reload_keep();
        let keep: Vec<&str> = self.user_keep.union(&self.file_keep).map(String::as_str).collect();
        let at_prompt = first_word && b == " " && can_check_prompt && can_fix && self.mode == Mode::On;
        let v = super::judge_in_context(&word, &keep, super::Lexicon::builtin(), &super::DUBEOLSIK, at_prompt);
        let check_prompt = v.why == why::SHELL_COMMAND;
        *self.why_counts.entry(v.why).or_default() += 1;
        if v.kind == Kind::Fix && self.mode == Mode::On && can_fix && (!check_left || can_check_left || check_prompt) {
            let fix = self.fix(word.clone(), v.text.clone(), None, false, v.to_mode, "fix", b.to_owned(), None, check_left && !check_prompt, check_prompt);
            if self.undo
                && let Action::Fix(f) = &fix
            {
                self.window = Some(UndoWindow {
                    id: f.id,
                    original: word,
                    fixed: v.text,
                    then: b.to_owned(),
                    learnable: v.why != why::E_CERTAIN,
                });
            }
            out.push(fix);
            return;
        }
        push_send_str(out, b);
        if v.kind != Kind::Keep && !check_left {
            out.push(Action::Note { what: "suggest", to_mode: v.to_mode });
        }
    }

    fn reload_keep(&mut self) {
        let Some(path) = &self.keep_path else { return };
        let stamp = std::fs::metadata(path).and_then(|m| Ok((m.modified()?, m.len())));
        let observed = stamp.as_ref().ok().copied();
        let words = match stamp {
            Ok(stamp) if self.keep_stamp == Some(stamp) => return,
            Ok(_) => keep_file::load(path),
            Err(err) => Err(err),
        };
        match words {
            Ok(words) => {
                self.file_keep = words;
                self.keep_stamp = observed;
            }
            Err(err) if err.kind() == io::ErrorKind::NotFound => {
                self.file_keep.clear();
                self.keep_stamp = None;
            }
            Err(_) => {} // Keep the previous entries and retry at the next word boundary.
        }
    }

    #[allow(clippy::too_many_arguments)]
    fn fix(
        &mut self,
        expect: String,
        replace: String,
        fallback: Option<String>,
        undo: bool,
        to_mode: Option<&'static str>,
        what: &'static str,
        then: String,
        learning: Option<(u64, String)>,
        check_left: bool,
        check_prompt: bool,
    ) -> Action {
        let id = self.next_id;
        self.next_id += 1;
        self.pending.push_back(Pending { id, what, to_mode, learning });
        while self.pending.len() > PENDING_MAX {
            self.pending.pop_front();
        }
        Action::Fix(Fix { id, expect, replace, then, fallback, undo, to_mode, check_left, check_prompt })
    }
}

fn push_send_str(out: &mut Vec<Action>, s: &str) {
    if let Some(Action::Send(t)) = out.last_mut() {
        t.push_str(s);
    } else {
        out.push(Action::Send(s.to_string()));
    }
}

fn push_send(out: &mut Vec<Action>, c: char) {
    if let Some(Action::Send(s)) = out.last_mut() {
        s.push(c);
    } else {
        out.push(Action::Send(c.to_string()));
    }
}
