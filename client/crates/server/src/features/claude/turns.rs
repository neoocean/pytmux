//! 세션 기록(JSONL)을 **턴**으로 묶는다(정본 `turns.py`) — 턴 목록 판과 프롬프트 앵커의 재료.
//!
//! 턴은 사용자가 친 프롬프트에서 시작해 다음 프롬프트 앞까지다. 슬래시 명령과 하네스 알림도
//! 경계다. 중단 문구는 턴이 아니라 앞 턴의 표시다.

use std::collections::HashMap;
use std::path::{Path, PathBuf};

use serde_json::{Value, json};

use super::pytext::{clip, is_ctrl, lstrip, splitlines, squeeze, strip};
use super::rx::{chars, rx};
use super::transcript::read_new_lines;

rx!(cmd_name, r"<command-name>\s*(.*?)\s*</command-name>", "s");
rx!(cmd_args, "<command-args>(.*?)</command-args>", "s");
rx!(local_out, "<local-command-std(?:out|err)>(.*?)</local-command-std(?:out|err)>", "s");
rx!(tag_only, r"^\s*<(local-command-caveat|system-reminder)>", "s");
rx!(notice, r"^\s*<task-notification>", "s");
rx!(summary, "<summary>(.*?)</summary>", "s");

/// 남기는 턴 수(최근 것).
pub const MAX_TURNS: usize = 200;
/// 프롬프트·답 글의 상한(글자).
pub const MAX_TEXT: usize = 100_000;
/// 도구 한 줄 요약의 상한(글자).
pub const MAX_SUMMARY: usize = 160;

const DENIAL_PREFIXES: [&str; 2] = ["Permission for this action was denied", "The user doesn't want to proceed"];
const INTERRUPT_PREFIX: &str = "[Request interrupted";

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum TurnKind {
    Prompt,
    Command,
    Notice,
}

impl TurnKind {
    pub fn as_str(self) -> &'static str {
        match self {
            TurnKind::Prompt => "prompt",
            TurnKind::Command => "command",
            TurnKind::Notice => "notice",
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Tool {
    pub name: String,
    pub summary: String,
    /// `running` · `ok` · `failed` · `denied`.
    pub state: &'static str,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Turn {
    pub kind: TurnKind,
    pub prompt: String,
    /// ISO 시각(없으면 빈 글).
    pub at: String,
    pub answers: Vec<String>,
    pub tools: Vec<Tool>,
    pub interrupted: bool,
}

impl Turn {
    fn new(kind: TurnKind, prompt: String, at: &str) -> Turn {
        Turn { kind, prompt, at: at.to_owned(), answers: Vec::new(), tools: Vec::new(), interrupted: false }
    }

    pub fn answer(&self) -> String {
        clip(&self.answers.join("\n\n"), MAX_TEXT)
    }

    pub fn to_json(&self) -> Value {
        let tools: Vec<Value> =
            self.tools.iter().map(|t| json!({"name": t.name, "summary": t.summary, "state": t.state})).collect();
        json!({
            "kind": self.kind.as_str(), "prompt": self.prompt, "at": self.at,
            "answer": self.answer(), "tools": tools, "interrupted": self.interrupted,
        })
    }
}

/// 제어문자(줄바꿈·탭 빼고)를 공백으로 — 기록의 ANSI 가 화면으로 새지 않게.
fn clean(text: &str) -> String {
    text.chars().map(|c| if is_ctrl(c) && c != '\n' && c != '\t' { ' ' } else { c }).collect()
}

fn one_line(text: &str) -> String {
    splitlines(text)
        .into_iter()
        .map(clean)
        .find(|ln| !strip(ln).is_empty())
        .map_or_else(String::new, |ln| clip(strip(&ln), MAX_SUMMARY))
}

fn group(rx: &super::rx::Rx, src: &[char]) -> Option<String> {
    rx.search(src)?.text(1, src)
}

fn text_of(v: Option<&Value>) -> Option<&str> {
    v.and_then(Value::as_str)
}

fn result_text(content: Option<&Value>) -> String {
    match content {
        Some(Value::String(s)) => s.clone(),
        Some(Value::Array(parts)) => {
            parts.iter().filter_map(|p| text_of(p.get("text"))).collect::<Vec<_>>().join(" ")
        }
        _ => String::new(),
    }
}

/// 도구 호출을 설명하는 한 줄(명령줄 · 경로 · 패턴 …).
pub fn summarize_tool(input: Option<&Value>) -> String {
    const KEYS: [&str; 9] =
        ["command", "file_path", "notebook_path", "pattern", "url", "query", "description", "prompt", "plan"];
    KEYS.iter()
        .filter_map(|k| text_of(input?.get(k)))
        .find(|v| !strip(v).is_empty())
        .map_or_else(String::new, one_line)
}

/// 기록을 줄 단위로 받아 턴 목록을 짓는다. 이어 읽기를 위해 상태를 든다.
#[derive(Debug, Default)]
pub struct TurnParser {
    turns: Vec<Turn>,
    /// 앞에서 버린 턴 수.
    dropped: usize,
    /// 결과를 기다리는 도구: id → (버린 것까지 센 턴 번호, 도구 번호).
    pending: HashMap<String, (usize, usize)>,
    /// 마지막 응답이 말한 `(모델 id, 그 호출의 입력 토큰)`. 상태줄이 화면에서 못 읽을 때 쓴다.
    meta: Option<(String, u64)>,
}

impl TurnParser {
    pub fn turns(&self) -> &[Turn] {
        &self.turns
    }

    pub fn meta(&self) -> Option<&(String, u64)> {
        self.meta.as_ref()
    }

    /// 이 응답의 모델과 입력 토큰(새 입력 + 캐시 쓰기 + 캐시 읽기). 마지막 것만 남는다.
    fn note_usage(&mut self, message: &Value) {
        let (Some(model), Some(usage)) = (text_of(message.get("model")), message.get("usage")) else {
            return;
        };
        let keys = ["input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"];
        let used: u64 = keys.iter().filter_map(|k| usage.get(*k)?.as_u64()).sum();
        // `<synthetic>` 응답은 0 이다 — 직전 값을 지킨다.
        if used > 0 {
            self.meta = Some((model.to_owned(), used));
        }
    }

    /// 완성된 JSONL 줄들. 턴 목록이 바뀌었으면 참. 깨진 줄은 그 줄만 건너뛴다.
    pub fn feed(&mut self, text: &str) -> bool {
        let mut changed = false;
        for line in splitlines(text) {
            if let Ok(ev) = serde_json::from_str::<Value>(strip(line)) {
                changed |= self.push_event(&ev);
            }
        }
        let extra = self.turns.len().saturating_sub(MAX_TURNS);
        if extra > 0 {
            self.turns.drain(..extra);
            self.dropped += extra;
            let first = self.dropped;
            self.pending.retain(|_, (turn, _)| *turn >= first);
        }
        changed
    }

    /// 사건 하나. 서브에이전트 대화는 뺀다.
    pub fn push_event(&mut self, ev: &Value) -> bool {
        if ev.get("isSidechain") == Some(&Value::Bool(true)) {
            return false;
        }
        let Some(message) = ev.get("message").filter(|m| m.is_object()) else {
            return false;
        };
        let content = message.get("content");
        match text_of(ev.get("type")) {
            Some("user") => self.user(ev, content),
            Some("assistant") => {
                self.note_usage(message);
                self.assistant(content)
            }
            _ => false,
        }
    }

    fn user(&mut self, ev: &Value, content: Option<&Value>) -> bool {
        if ev.get("isMeta") == Some(&Value::Bool(true)) {
            return false;
        }
        let at = text_of(ev.get("timestamp")).unwrap_or_default();
        let blocks = match content {
            Some(Value::String(s)) => return self.user_text(s, at),
            Some(Value::Array(blocks)) => blocks,
            _ => return false,
        };
        let mut changed = false;
        let mut texts = Vec::new();
        for block in blocks {
            match text_of(block.get("type")) {
                Some("text") => texts.extend(text_of(block.get("text"))),
                Some("image") => texts.push("[이미지]"),
                Some("tool_result") => changed |= self.resolve(block),
                _ => {}
            }
        }
        if !texts.is_empty() {
            changed |= self.user_text(&texts.join("\n"), at);
        }
        changed
    }

    fn user_text(&mut self, text: &str, at: &str) -> bool {
        let body = strip(text);
        if body.is_empty() {
            return false;
        }
        if body.starts_with(INTERRUPT_PREFIX) {
            let Some(turn) = self.turns.last_mut() else {
                return false;
            };
            turn.interrupted = true;
            return true;
        }
        let src = chars(body);
        if let Some(out) = group(local_out(), &src).filter(|_| !body.contains("<command-name>")) {
            // 슬래시 명령의 출력 — 그 명령 턴의 답이다.
            let piece = clean(&out);
            let piece = strip(&piece);
            return match self.turns.last_mut() {
                Some(turn) if turn.kind == TurnKind::Command && !piece.is_empty() => {
                    turn.answers.push(clip(piece, MAX_TEXT));
                    true
                }
                _ => false,
            };
        }
        if tag_only().match_at(&src, 0).is_some() {
            return false; // 하네스가 넣은 안내 줄
        }
        let turn = if notice().match_at(&src, 0).is_some() {
            let title = group(summary(), &src).map_or_else(|| "task-notification".to_owned(), |s| one_line(&s));
            Turn::new(TurnKind::Notice, title, at)
        } else if let Some(name) = group(cmd_name(), &src) {
            let mut cmd = strip(&name).to_owned();
            if let Some(args) = group(cmd_args(), &src).filter(|a| !strip(a).is_empty()) {
                cmd = format!("{cmd} {}", strip(&args));
            }
            Turn::new(TurnKind::Command, clip(&clean(&cmd), MAX_TEXT), at)
        } else {
            Turn::new(TurnKind::Prompt, clip(&clean(body), MAX_TEXT), at)
        };
        self.turns.push(turn);
        true
    }

    fn assistant(&mut self, content: Option<&Value>) -> bool {
        let number = self.dropped + self.turns.len();
        // 시작 없는 답(이어받은 세션의 앞부분)은 버린다.
        let (Some(Value::Array(blocks)), Some(turn)) = (content, self.turns.last_mut()) else {
            return false;
        };
        let mut changed = false;
        for block in blocks {
            match text_of(block.get("type")) {
                Some("text") => {
                    let text = clean(text_of(block.get("text")).unwrap_or_default());
                    if !strip(&text).is_empty() {
                        turn.answers.push(clip(strip(&text), MAX_TEXT));
                        changed = true;
                    }
                }
                Some("tool_use") => {
                    if let Some(id) = text_of(block.get("id")) {
                        self.pending.insert(id.to_owned(), (number - 1, turn.tools.len()));
                    }
                    turn.tools.push(Tool {
                        name: clip(&clean(text_of(block.get("name")).unwrap_or("tool")), 60),
                        summary: summarize_tool(block.get("input")),
                        state: "running",
                    });
                    changed = true;
                }
                _ => {}
            }
        }
        changed
    }

    fn resolve(&mut self, block: &Value) -> bool {
        // 짝 없는 결과는 버린다.
        let Some((turn, tool)) = text_of(block.get("tool_use_id")).and_then(|id| self.pending.remove(id)) else {
            return false;
        };
        let slot = turn.checked_sub(self.dropped).and_then(|i| self.turns.get_mut(i)?.tools.get_mut(tool));
        let Some(slot) = slot else {
            return false;
        };
        let text = result_text(block.get("content"));
        slot.state = if DENIAL_PREFIXES.iter().any(|p| lstrip(&text).starts_with(p)) {
            "denied"
        } else if block.get("is_error") == Some(&Value::Bool(true)) {
            "failed"
        } else {
            "ok"
        };
        true
    }
}

/// 기록 파일 하나를 이어 읽으며 턴을 묶는다.
#[derive(Debug)]
pub struct TurnFile {
    path: PathBuf,
    offset: u64,
    parser: TurnParser,
    ready: bool,
}

impl TurnFile {
    pub fn new(path: impl Into<PathBuf>) -> TurnFile {
        TurnFile { path: path.into(), offset: 0, parser: TurnParser::default(), ready: false }
    }

    pub fn path(&self) -> &Path {
        &self.path
    }

    pub fn turns(&self) -> &[Turn] {
        self.parser.turns()
    }

    pub fn meta(&self) -> Option<&(String, u64)> {
        self.parser.meta()
    }

    /// 새로 적힌 것을 읽는다(블로킹). 턴 목록이 바뀌었으면 참. 파일이 줄었으면 처음부터 다시 묶는다.
    pub fn refresh(&mut self) -> bool {
        let size = std::fs::metadata(&self.path).map(|m| m.len());
        if self.ready && size.as_ref().is_ok_and(|s| *s == self.offset) {
            return false;
        }
        let shrunk = size.as_ref().is_ok_and(|s| *s < self.offset);
        let from = if shrunk { 0 } else { self.offset };
        let Ok((text, offset)) = size.and_then(|_| read_new_lines(&self.path, from)) else {
            self.ready = false;
            return false;
        };
        self.ready = true;
        let mut changed = false;
        if shrunk {
            changed = !self.turns().is_empty();
            self.parser = TurnParser::default();
        }
        self.offset = offset;
        changed | self.parser.feed(&text)
    }

    /// 이어 읽고, 화면 앵커에 쓸 프롬프트·명령 글을 준다. 바뀐 것이 없거나 못 읽었으면 `previous`.
    pub fn refresh_prompts(&mut self, previous: Option<Vec<String>>) -> Option<Vec<String>> {
        let changed = self.refresh();
        if !self.ready || (!changed && previous.is_some()) {
            return previous;
        }
        let typed = self.turns().iter().filter(|t| t.kind != TurnKind::Notice);
        Some(typed.map(|t| squeeze(&t.prompt)).collect())
    }
}