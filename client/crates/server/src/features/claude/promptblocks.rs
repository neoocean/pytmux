//! Claude 패널의 턴 경계 — 프롬프트 줄 하나부터 다음 프롬프트 직전까지(정본 `promptblocks.py`).
//!
//! 행 번호는 스크롤백 + 화면을 이어 붙인 목록의 자리이고, 셸 블록과 같은 와이어를 낸다.
//! 여기 함수는 매번 전체 행을 본다. 새 줄만 보태는 캐시와 `/clear` 자리를 기억하는 일은
//! 화면 객체를 든 쪽 몫이다.

use std::collections::{BTreeSet, HashMap};

use serde_json::{Value, json};

use super::marks::{
    PROMPT_MARK_FIRST, SELECT_LOOKAHEAD, is_box_rule, is_prompt_mark_line, is_select_cursor_shape,
    is_selection_cursor,
};
use super::pytext::{head, is_ctrl, is_space, rstrip, squeeze, strip};
use super::rx::rx;
use super::state::State;

/// 패널마다 내는 턴 수의 상한.
pub const MAX_BLOCKS: usize = 500;
/// 프롬프트 글의 상한(글자).
pub const MAX_CMD_LEN: usize = 1024;
/// 이보다 짧은 글은 앞부분만 같다고 짝짓지 않는다.
const MIN_PREFIX: usize = 4;

rx!(body_head, r"^[⏺●]\s");
rx!(interrupted, r"\bInterrupted(?:\s+·|\s+by user\b)");

/// 격자 한 줄.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct Row {
    /// 줄 전체의 글(오른쪽 빈 칸까지 · 와이드 글자의 둘째 칸은 뺀다).
    pub text: String,
    /// 다음 줄로 자동으로 접혔나.
    pub wrapped: bool,
    /// 마지막 칸에 공백이 실제로 쓰였나(손 안 댄 칸이면 거짓).
    pub ends_with_space: bool,
}

impl Row {
    fn trimmed(&self) -> &str {
        rstrip(&self.text)
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Signal {
    /// 입력칸 윗줄의 구획선.
    InputBox,
    /// 응답의 머리.
    Body,
    Interrupted,
}

/// `rows[from..to]` 의 프롬프트 줄과 표식. 선택 안내는 `to` 앞까지만 찾는다.
pub fn scan(rows: &[Row], from: usize, to: usize) -> (Vec<usize>, Vec<(usize, Signal)>) {
    let (mut marks, mut signals) = (Vec::new(), Vec::new());
    let to = to.min(rows.len());
    for i in from..to {
        let row = &rows[i];
        if row.text.starts_with(PROMPT_MARK_FIRST) {
            let prev = i.checked_sub(1).map(|p| rows[p].trimmed());
            let after: Vec<&str> =
                rows[i + 1..to].iter().take(SELECT_LOOKAHEAD).map(|r| r.text.as_str()).collect();
            if is_prompt_mark_line(row.trimmed(), prev) && !is_selection_cursor(row.trimmed(), &after) {
                marks.push(i);
            } else if prev.is_some_and(is_box_rule) {
                signals.push((i - 1, Signal::InputBox));
            }
        }
        if body_head().is_match(&row.text) {
            signals.push((i, Signal::Body));
        }
        if interrupted().is_search(&row.text) {
            signals.push((i, Signal::Interrupted));
        }
    }
    (marks, signals)
}

/// 턴 하나에 붙는 것.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct TurnDetails {
    /// 응답 머리의 행.
    pub body: Option<usize>,
    /// `interrupted` · `done` · `responding`.
    pub state: Option<&'static str>,
}

/// `start..end` 턴의 응답 머리와 상태. `signals` 는 행 순서다.
pub fn turn_details(
    signals: &[(usize, Signal)],
    start: usize,
    end: usize,
    has_next: bool,
    claude: Option<State>,
) -> TurnDetails {
    let mut out = TurnDetails::default();
    for &(row, kind) in &signals[signals.partition_point(|(row, _)| *row <= start)..] {
        if row >= end || kind == Signal::InputBox {
            break;
        }
        match kind {
            Signal::Body => out.body = out.body.or(Some(row)),
            _ => out.state = Some("interrupted"),
        }
    }
    out.state = out.state.or(match claude {
        _ if has_next => Some("done"),
        Some(State::Busy) => Some("responding"),
        Some(State::Idle) => Some("done"),
        _ => None,
    });
    out
}

/// `/clear` 때 본 마지막 행(`after`)보다 뒤에 있는 첫 턴. 본 턴이 없었으면 `None` 을 준다.
pub fn clear_target(starts: &[usize], after: Option<usize>) -> Option<usize> {
    starts.iter().copied().find(|row| after.is_none_or(|a| *row > a))
}

/// 프롬프트 줄에서 사람이 친 글만. 제어문자는 공백으로 바꾼다 — 클라가 그대로 그린다.
pub fn prompt_body(line: &str) -> String {
    let typed: String =
        strip(after_mark(line)).chars().map(|c| if is_ctrl(c) { ' ' } else { c }).collect();
    head(&typed, MAX_CMD_LEN).to_owned()
}

fn after_mark(line: &str) -> &str {
    let mut it = line.chars();
    it.next();
    it.as_str()
}

/// 기록과 견줄 화면의 글. 접힌 줄과 들여쓴 다음 줄까지 이어 붙인 것이다.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct Candidate {
    pub text: String,
    /// 명시적 줄바꿈이 있던 자리(글자 수). 여기까지만 같아도 짝이 된다.
    pub hard_ends: BTreeSet<usize>,
    /// 마지막 행.
    pub end: usize,
}

/// `row` 의 프롬프트 줄에서 [`Candidate`] 를 짓는다.
pub fn candidate(rows: &[Row], row: usize) -> Candidate {
    let Some(first) = rows.get(row) else {
        return Candidate { end: row, ..Candidate::default() };
    };
    let mut part = after_mark(first.trimmed()).to_owned();
    let mut groups = Vec::new();
    let mut end = row;
    while let Some(next) = rows.get(end + 1) {
        let line = &rows[end];
        let text = next.trimmed();
        if !line.wrapped && !next.text.starts_with(is_space) || text.is_empty() || is_box_rule(text) {
            break;
        }
        if line.wrapped {
            // 접힌 낱말은 그대로 잇되, 끝 칸에 실제로 쓰인 공백은 남긴다.
            if line.ends_with_space {
                part.push(' ');
            }
        } else {
            groups.push(squeeze(&part));
            part.clear();
        }
        part.push_str(text);
        end += 1;
    }
    groups.push(squeeze(&part));
    groups.retain(|g| !g.is_empty());
    let mut hard_ends = BTreeSet::new();
    let mut length = 0;
    for group in groups.iter().take(groups.len().saturating_sub(1)) {
        length += group.chars().count();
        hard_ends.insert(length);
        length += 1;
    }
    Candidate { text: groups.join(" "), hard_ends, end }
}

/// 앞에서부터 본 후보 · 기록의 각 범위에서 만들 수 있는 짝의 최대 수.
fn match_lengths<'a>(choices: impl Iterator<Item = &'a Vec<usize>>, turns: usize) -> Vec<Vec<usize>> {
    let mut lengths = vec![vec![0; turns + 1]];
    for options in choices {
        let prev = &lengths[lengths.len() - 1];
        let mut now = vec![0; turns + 1];
        for j in 0..turns {
            now[j + 1] = if options.contains(&j) { prev[j] + 1 } else { prev[j + 1].max(now[j]) };
        }
        lengths.push(now);
    }
    lengths
}

/// 순서를 지키는 최대 일대일 대응 **모두**에 들어 있는 후보의 번호.
pub fn unique_matches(candidates: &[Candidate], prompts: &[String]) -> Vec<usize> {
    let sizes: Vec<usize> = prompts.iter().map(|p| p.chars().count()).collect();
    let (mut indices, mut choices) = (Vec::new(), Vec::new());
    for (i, c) in candidates.iter().enumerate().filter(|(_, c)| !c.text.is_empty()) {
        let long = c.text.chars().count() >= MIN_PREFIX;
        let options: Vec<usize> = (0..prompts.len())
            .filter(|&j| {
                let p = &prompts[j];
                *p == c.text
                    || long && p.starts_with(&c.text)
                    || c.hard_ends.contains(&sizes[j]) && c.text.starts_with(p.as_str())
            })
            .collect();
        if !options.is_empty() {
            indices.push(i);
            choices.push(options);
        }
    }
    // 보통은 후보마다 기록 한 줄에 차례로 대응한다.
    if choices.iter().all(|o| o.len() == 1) && choices.windows(2).all(|w| w[0][0] < w[1][0]) {
        return indices;
    }
    let (n, turns) = (choices.len(), prompts.len());
    let before = match_lengths(choices.iter(), turns);
    let flipped: Vec<Vec<usize>> =
        choices.iter().rev().map(|o| o.iter().map(|j| turns - 1 - j).collect()).collect();
    let after = match_lengths(flipped.iter(), turns);
    let size = before[n][turns];
    // 짝의 순번마다 가능한 후보. 둘 이상이면 어느 쪽도 확정할 수 없다.
    let mut forced: HashMap<usize, Option<usize>> = HashMap::new();
    for (i, options) in choices.iter().enumerate() {
        for &j in options {
            let level = before[i][j];
            if level + 1 + after[n - i - 1][turns - j - 1] == size {
                forced.entry(level).and_modify(|v| *v = None).or_insert(Some(indices[i]));
            }
        }
    }
    (0..size).filter_map(|level| forced.get(&level).copied().flatten()).collect()
}

/// [`wire`] 의 입력.
#[derive(Debug, Clone, Copy)]
pub struct Input<'a> {
    /// 스크롤백 + 화면.
    pub rows: &'a [Row],
    /// 화면이 시작하는 행(= 스크롤백 줄 수).
    pub base: usize,
    /// 커서가 있는 행. 숨었으면 `None`.
    pub cursor_row: Option<usize>,
    /// Claude 가 아닌 패널이면 `None`.
    pub claude: Option<State>,
    /// 기록에서 읽은 프롬프트. `None` 은 아직 못 읽은 것이고, 빈 목록은 확인된 빈 기록이다.
    pub prompts: Option<&'a [String]>,
    /// `/clear` 바로 뒤 턴들의 시작 행.
    pub clear_rows: &'a BTreeSet<usize>,
    /// 프롬프트 기록의 `(글, 번호)`, 오래된 것부터.
    pub history: &'a [(String, i64)],
}

fn anchored(input: &Input<'_>, marks: Vec<usize>, prompts: &[String]) -> Vec<usize> {
    let rows = input.rows;
    let (mut found, mut texts) = (Vec::new(), Vec::new());
    for row in marks {
        // 접힌 줄은 열 0 이 마커처럼 보여도 윗줄의 연속이다.
        if row > 0 && rows[row - 1].wrapped {
            continue;
        }
        let first = rows[row].trimmed();
        if row < input.base && is_select_cursor_shape(first) {
            // 묶음 바깥(화면)에 있는 선택 안내도 본다.
            let after: Vec<&str> = rows[row + 1..].iter().take(SELECT_LOOKAHEAD).map(Row::trimmed).collect();
            if is_selection_cursor(first, &after) {
                continue;
            }
        }
        let c = candidate(rows, row);
        // 커서가 든 줄은 아직 치는 중이다.
        if !c.text.is_empty() && !input.cursor_row.is_some_and(|y| (row..=c.end).contains(&y)) {
            found.push(row);
            texts.push(c);
        }
    }
    unique_matches(&texts, prompts).into_iter().map(|i| found[i]).collect()
}

fn last_n<T>(items: &mut Vec<T>, n: usize) {
    items.drain(..items.len().saturating_sub(n));
}

type Found = (Vec<usize>, Vec<(usize, Signal)>, Option<usize>);

/// 턴의 시작 행들 · 표식 · 화면에 있는 마지막 입력칸 구획선.
fn find(input: &Input<'_>) -> Found {
    if input.claude.is_none() {
        return (Vec::new(), Vec::new(), None);
    }
    let base = input.base.min(input.rows.len());
    let (mut marks, mut signals) = scan(input.rows, 0, base);
    let (live, live_signals) = scan(input.rows, base, input.rows.len());
    last_n(&mut marks, MAX_BLOCKS);
    marks.extend(live);
    if let Some(prompts) = input.prompts {
        marks = if prompts.is_empty() { Vec::new() } else { anchored(input, marks, prompts) };
    }
    last_n(&mut marks, MAX_BLOCKS);
    let input_box =
        live_signals.iter().rev().find(|(row, kind)| *kind == Signal::InputBox && *row >= base).map(|s| s.0);
    signals.extend(live_signals);
    (marks, signals, input_box)
}

/// 제출된 프롬프트 줄의 행 번호(위 → 아래).
pub fn starts(input: &Input<'_>) -> Vec<usize> {
    find(input).0
}

/// 입력칸 위 빈 줄을 거슬러 오른, 마지막 턴의 끝(배타). 스크롤백 안으로는 안 올라간다.
fn turn_end(rows: &[Row], base: usize, start: usize, input_box: usize) -> usize {
    let mut row = input_box.saturating_sub(1);
    while row > start && row >= base && rows[row].trimmed().is_empty() {
        row -= 1;
    }
    row.max(start) + 1
}

/// 같은 글이 나온 횟수가 맞을 때만 최신부터 짝짓는다.
fn attach_history_ids(blocks: &mut [Value], history: &[(String, i64)]) {
    let mut recent: HashMap<&str, Vec<i64>> = HashMap::new();
    for (text, id) in history.iter().rev() {
        recent.entry(strip(text)).or_default().push(*id);
    }
    let mut visible: HashMap<String, Vec<usize>> = HashMap::new();
    for (i, block) in blocks.iter().enumerate().rev() {
        let text = strip(block["cmd"].as_str().unwrap_or_default());
        if recent.contains_key(text) {
            visible.entry(text.to_owned()).or_default().push(i);
        }
    }
    for (text, at) in visible {
        let ids = &recent[text.as_str()];
        if ids.len() == at.len() {
            for (i, id) in at.into_iter().zip(ids) {
                blocks[i]["history_id"] = json!(id);
            }
        }
    }
}

/// 패널의 턴을 블록 와이어로. 턴이 없으면 `None` 인데, 기록까지 읽은 Claude 패널이면 빈 목록이다.
///
/// 끝(`end`)은 마지막 턴에만, 화면에 입력칸이 있을 때 싣는다 — 나머지는 다음 턴의 시작이 끝이다.
pub fn wire(input: &Input<'_>) -> Option<Vec<Value>> {
    let rows = input.rows;
    let (starts, signals, input_box) = find(input);
    if starts.is_empty() {
        return (input.claude.is_some() && input.prompts.is_some()).then(Vec::new);
    }
    let mut out = Vec::with_capacity(starts.len());
    for (i, &start) in starts.iter().enumerate() {
        let next = starts.get(i + 1).copied();
        let mut block = json!({"cmd": prompt_body(rows[start].trimmed()), "state": "turn", "start": start});
        let mut end = next.unwrap_or(rows.len());
        if let Some(top) = input_box.filter(|top| next.is_none() && start < *top) {
            end = turn_end(rows, input.base, start, top);
            block["end"] = json!(end);
        }
        let details = turn_details(&signals, start, end, next.is_some(), input.claude);
        if let Some(body) = details.body {
            block["body"] = json!(body);
        }
        if let Some(state) = details.state {
            block["turn_state"] = json!(state);
        }
        if input.clear_rows.contains(&start) {
            block["clear_before"] = json!(true);
        }
        out.push(block);
    }
    attach_history_ids(&mut out, input.history);
    Some(out)
}