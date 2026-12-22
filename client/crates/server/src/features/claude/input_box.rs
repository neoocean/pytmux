//! 라이브 입력칸을 **글 + 셀 지도 + 커서**로 읽는다(정본 `claude.py` 의 `claude_input_map` 과 그 도우미).
//!
//! 프롬프트 선택·편집 엔진의 입구다. 폭 판정은 서버 격자와 같은 `proto::compose` 한 벌을 쓴다.
//! 접힘 판정(`fold_*`)의 근거(Claude Code 번들 판독 · 실측)는 정본 주석에 있다.

use std::collections::{BTreeMap, BTreeSet};

use proto::compose::{attaches, cluster_cells};

use super::marks::{is_box_rule, is_footer_hint, is_more_rule};
use super::pytext::{is_space, lstrip, strip};
use super::rx::rx;

rx!(input_placeholder, "^Press up to edit queued messages", "i");
rx!(paste_placeholder, r"\[(?:Pasted (?:text|image)|Image) #\d+", "i");

/// 화면 격자의 칸 하나. 폭 2 글자 뒤 연속 칸은 `data` 가 빈 글이다.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct InputCell<'a> {
    pub data: &'a str,
    pub reverse: bool,
}

/// 패널의 한 행. 칸 목록이 있으면 그것이 권위다(열을 다시 셈하지 않는다).
#[derive(Debug, Clone)]
pub enum InputRow<'a> {
    Text(&'a str),
    Cells(Vec<InputCell<'a>>),
}

impl InputRow<'_> {
    fn line(&self) -> String {
        match self {
            InputRow::Text(s) => (*s).to_owned(),
            InputRow::Cells(cs) => cs.iter().map(|c| c.data).collect(),
        }
    }
}

/// 지도를 믿고 편집하면 안 되는 사유. 글은 정본 `LOSSY_*` 와 같다.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
pub enum Lossy {
    /// 붙여넣기·그림 표지가 글 안에 있다.
    Placeholder,
    /// 입력이 화면보다 길다.
    Clipped,
    /// 위아래 경계가 없다.
    NoBox,
    /// 커서를 글의 자리에 대지 못했다.
    CursorOff,
    /// 글 안에 탭이 있다.
    Tab,
}

impl Lossy {
    pub fn as_str(self) -> &'static str {
        match self {
            Lossy::Placeholder => "placeholder",
            Lossy::Clipped => "clipped",
            Lossy::NoBox => "no_box",
            Lossy::CursorOff => "cursor_off",
            Lossy::Tab => "tab",
        }
    }
}

/// Claude 가 스스로 접은 행 경계가 무엇이었나.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Sep {
    /// 낱말 접힘 — 사이에 공백 하나.
    Space,
    /// 긴 낱말을 칸으로 자름 — 사이에 글자가 없다.
    Cut,
}

/// 기대 글 쪽의 접힘 표시([`fold_align`]).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ExpectedSep {
    Space,
    Cut,
    /// 자름으로 읽었지만 숨은 공백일 수도 있다(정본의 `"?"`).
    Unsure,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Fold {
    /// `Space` 면 접힌 공백 묶음, `Cut` 이면 아랫행 첫 묶음의 인덱스.
    pub index: usize,
    pub sep: Sep,
    /// 윗행.
    pub row: usize,
}

/// 묶음 하나가 놓인 칸.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct CellPos {
    pub row: usize,
    pub col: usize,
    pub width: usize,
}

/// [`input_map`] 의 결과. 칸마다의 뜻은 정본 `InputMap` 머리말과 같다.
#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct InputMap {
    /// 입력 글. 입력칸을 못 찾으면 `None`.
    pub text: Option<String>,
    /// `text` 를 자소 묶음으로 나눈 것(개행은 한 묶음).
    pub clusters: Vec<String>,
    pub cells: Vec<CellPos>,
    /// 하드웨어 커서의 묶음 인덱스(0…개수).
    pub cursor: Option<usize>,
    /// 비어 있어야 지도로 편집해도 된다.
    pub lossy: BTreeSet<Lossy>,
    pub folds: Vec<Fold>,
    /// 숨은 공백일 수도 있는 `Cut` 접힘의 인덱스.
    pub ambig: BTreeSet<usize>,
}

/// 입력칸을 어떻게 찾았나.
#[derive(Debug, Clone, PartialEq, Eq)]
enum Found {
    /// 위아래 경계 행. 그 사이가 입력이다.
    Box(usize, usize),
    /// 경계 없이 마커로 찾은 블록의 첫·끝 행.
    Block(usize, usize),
    Clipped,
    Nothing,
}

/// 접힘 판정을 켜는 최소 글 폭.
pub const FOLD_MIN_WIDTH: usize = 20;

const PROMPT_MARK: [char; 2] = ['❯', '>'];
const NBSP: char = '\u{a0}';

fn is_top(c: char) -> bool {
    matches!(c, '╭' | '┌')
}
fn is_bottom(c: char) -> bool {
    matches!(c, '╰' | '└')
}
fn is_side(c: char) -> bool {
    matches!(c, '│' | '|')
}
fn is_pad(c: char) -> bool {
    c == NBSP || c == ' '
}
fn is_edge_rule(line: &str) -> bool {
    is_box_rule(line) || is_more_rule(line)
}
fn starts_with_mark(line: &str) -> bool {
    line.trim_start_matches(is_pad).starts_with(PROMPT_MARK)
}

/// 경계가 없을 때 커서를 품은 프롬프트 블록(마커 줄 + 이어지는 줄).
fn prompt_block(lines: &[String], anchor: usize) -> Option<(usize, usize)> {
    let mut start = None;
    for i in (0..=anchor).rev() {
        let s = strip(&lines[i]);
        if s.is_empty() {
            break;
        }
        if starts_with_mark(&lines[i]) {
            start = Some(i);
            break;
        }
        if is_edge_rule(s) || is_footer_hint(s) {
            break;
        }
    }
    let start = start?;
    let more = lines[start + 1..]
        .iter()
        .take_while(|ln| {
            let s = strip(ln);
            !s.is_empty() && !is_edge_rule(s) && !is_footer_hint(s) && !starts_with_mark(ln)
        })
        .count();
    Some((start, start + more))
}

fn scan(lines: &[String], cursor_y: Option<usize>) -> Found {
    let n = lines.len();
    let first = |i: usize| lstrip(&lines[i]).chars().next();
    let anchor = cursor_y.filter(|y| *y < n).or_else(|| {
        (0..n).rev().find(|&i| {
            let s = strip(&lines[i]);
            s.chars().next().is_some_and(|c| !is_top(c) && !is_bottom(c)) && !is_edge_rule(s) && !is_footer_hint(s)
        })
    });
    let Some(anchor) = anchor else {
        return Found::Nothing;
    };
    let mut top = None;
    for i in (0..=anchor).rev() {
        if (i != anchor && is_edge_rule(&lines[i])) || first(i).is_some_and(is_top) {
            top = Some(i);
            break;
        }
        if i != anchor && first(i).is_some_and(is_bottom) {
            break;
        }
    }
    let mut bottom = None;
    for i in anchor..n {
        if (i != anchor && is_edge_rule(&lines[i])) || first(i).is_some_and(is_bottom) {
            bottom = Some(i);
            break;
        }
        if i != anchor && first(i).is_some_and(is_top) {
            break;
        }
    }
    match (top, bottom) {
        // 박스 안 스크롤 — 보이는 것은 글의 조각이다.
        (Some(t), Some(b)) if t < b && (is_more_rule(&lines[t]) || is_more_rule(&lines[b])) => Found::Clipped,
        (Some(t), Some(b)) if t < b => Found::Box(t, b),
        // 위 경계가 화면 위로 밀렸다 — 커서도 글도 못 믿는다.
        (None, Some(_)) => Found::Clipped,
        _ => prompt_block(lines, anchor).map_or(Found::Nothing, |(a, b)| Found::Block(a, b)),
    }
}

fn owned<S: AsRef<str>>(lines: &[S]) -> Vec<String> {
    lines.iter().map(|s| s.as_ref().to_owned()).collect()
}

/// 입력 구획의 행 범위(양끝 포함). 상자면 경계 행 그 자체다.
pub fn input_region<S: AsRef<str>>(lines: &[S], cursor_y: Option<usize>) -> Option<(usize, usize)> {
    match scan(&owned(lines), cursor_y) {
        Found::Box(a, b) | Found::Block(a, b) => Some((a, b)),
        _ => None,
    }
}

/// 커서가 현행 입력 상자 안에 있나(위아래 구획선 사이이고 첫 줄이 `❯`).
pub fn box_holds_cursor<S: AsRef<str>>(lines: &[S], cursor_y: Option<usize>) -> bool {
    let Some(y) = cursor_y.filter(|y| *y < lines.len()) else {
        return false;
    };
    let lines = owned(lines);
    matches!(scan(&lines, Some(y)), Found::Box(t, b)
        if t < y && y < b && lstrip(&lines[t + 1]).starts_with('❯'))
}

/// 상자 한 줄의 안쪽 `[시작, 끝)` 과 오른쪽 테두리 자리(글자 오프셋).
fn inner_span(line: &[char]) -> (usize, usize, usize) {
    let trimmed = |s: usize, r: usize| {
        let cut = line.get(s..r).unwrap_or_default();
        s + cut.iter().rposition(|c| !is_space(*c)).map_or(0, |i| i + 1)
    };
    let Some(left) = line.iter().position(|c| is_side(*c)) else {
        return (0, trimmed(0, line.len()), line.len());
    };
    let right = (left + 1..line.len()).rev().find(|&i| is_side(line[i])).unwrap_or(line.len());
    let mut s = left + 1;
    if s < right && line[s] == ' ' {
        s += 1;
    }
    (s, trimmed(s, right), right)
}

/// 행 하나의 열 지도.
struct Grid {
    line: Vec<char>,
    /// 글자마다의 열. 마지막 하나는 총 열 수다.
    col_at: Vec<usize>,
    /// 묶음이 시작하는 글자 오프셋(오름차순).
    starts: Vec<usize>,
    reverse: Vec<usize>,
}

fn grid(row: &InputRow) -> Grid {
    let (datas, reverse): (Vec<String>, Vec<usize>) = match row {
        InputRow::Cells(cs) => (
            cs.iter().map(|c| c.data.to_owned()).collect(),
            cs.iter().enumerate().filter(|(_, c)| c.reverse).map(|(x, _)| x).collect(),
        ),
        InputRow::Text(s) => {
            let mut datas: Vec<String> = Vec::new();
            let mut last: Option<usize> = None;
            for ch in s.chars() {
                if let Some(l) = last.filter(|l| attaches(&datas[*l], ch)) {
                    datas[l].push(ch);
                    if cluster_cells(&datas[l]) == 2 && datas.len() == l + 1 {
                        datas.push(String::new()); // VS16 이 두 칸으로 넓혔다
                    }
                    continue;
                }
                last = Some(datas.len());
                datas.push(ch.to_string());
                if cluster_cells(&ch.to_string()) == 2 {
                    datas.push(String::new());
                }
            }
            (datas, Vec::new())
        }
    };
    let (mut line, mut col_at, mut starts) = (Vec::new(), Vec::new(), Vec::new());
    for (x, d) in datas.iter().enumerate() {
        if !d.is_empty() {
            starts.push(line.len());
        }
        for c in d.chars() {
            line.push(c);
            col_at.push(x);
        }
    }
    col_at.push(datas.len());
    Grid { line, col_at, starts, reverse }
}

/// 입력칸이 글을 접는 폭(칸). 0 이면 접힘을 안 본다.
pub fn fold_width(pane_cols: usize, origin: usize) -> usize {
    match pane_cols.checked_sub(origin + 2) {
        Some(w) if w >= FOLD_MIN_WIDTH => w,
        _ => 0,
    }
}

/// 두 행 사이를 가르는 재료(전부 칸 폭).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct FoldEdge {
    /// 윗행 글 폭(되살린 끝 공백과 머리의 숨은 공백 포함).
    pub upper: usize,
    /// 윗행 마지막 묶음 폭.
    pub upper_last: usize,
    /// 윗행 마지막 낱말 폭(앞 행에서 잘려 온 조각 포함).
    pub upper_word: usize,
    /// 아랫행 첫 낱말 폭(공백으로 시작하면 0).
    pub lower_word: usize,
    /// 아랫행 첫 묶음 폭.
    pub lower_first: usize,
    /// 접는 폭([`fold_width`]).
    pub width: usize,
}

/// Claude 가 스스로 접은 자리인가. `None` 은 진짜 줄바꿈이다.
pub fn fold_join(e: FoldEdge) -> Option<Sep> {
    let w = e.width;
    if w == 0 || e.lower_first == 0 || e.lower_word == 0 || e.upper > w {
        return None;
    }
    if e.upper + 1 + e.lower_word <= w {
        return None; // 다음 낱말이 들어갈 자리가 있었다 — 접힘일 수 없다
    }
    if e.upper >= w {
        let hidden = e.upper_word + e.lower_word <= w || (e.lower_word + 1 == w && e.upper_word + 1 < e.upper);
        return Some(if hidden { Sep::Space } else { Sep::Cut });
    }
    if e.upper + 1 == w && e.upper_last == 2 && e.lower_first == 2 && e.upper_word + e.lower_word > w {
        return Some(Sep::Cut); // 넓은 글자를 자르다 한 칸이 남았다
    }
    Some(Sep::Space)
}

/// `Cut` 으로 읽은 자리가 숨은 공백일 수도 있나.
pub fn fold_ambiguous(e: FoldEdge) -> bool {
    fold_join(e) == Some(Sep::Cut) && e.lower_word < e.width
}

/// 윗행에서 넘겨받는 접힘 재료.
#[derive(Clone, Copy)]
struct Upper {
    width: usize,
    last: usize,
    word: usize,
    /// 커서가 되살린 끝 공백의 묶음 인덱스.
    restored: Option<usize>,
}

fn fold_edge(g: &Grid, p: usize, e: usize, upper: Option<Upper>, width: usize, origin: usize) -> Option<FoldEdge> {
    let u = upper?;
    // 접힌 행은 늘 글 시작 열에서 시작한다.
    if width == 0 || p >= e || g.col_at[p] != origin {
        return None;
    }
    let next = g.starts.iter().copied().find(|o| p < *o && *o <= e).unwrap_or(e);
    let space = (p..e).find(|&i| g.line[i] == ' ').unwrap_or(e);
    Some(FoldEdge {
        upper: u.width,
        upper_last: u.last,
        upper_word: u.word,
        lower_word: g.col_at[space] - g.col_at[p],
        lower_first: g.col_at[next] - g.col_at[p],
        width,
    })
}

/// 행에 그려진 폭(끝 공백을 뺀 마지막 글자 다음 열).
fn drawn_cols(row: &InputRow) -> usize {
    let g = grid(row);
    g.line.iter().rposition(|c| !is_space(*c)).map_or(0, |i| g.col_at[i + 1])
}

/// 입력칸을 읽는다.
///
/// - `wrap`: 단말 자동 줄바꿈으로 **다음 행으로 넘어가는** 행 번호(서버 `screen` 프레임의 `wrap`).
/// - `cursor`: `(열, 행)`. 열을 모르면(숨긴 커서) `None` — 행만 닻으로 쓴다.
/// - `reverse_cursor`: 커서가 상자 밖일 때 유일한 역상 칸을 커서로 본다. 켤 근거가 없다(정본 실측).
pub fn input_map(
    rows: &[InputRow],
    wrap: &[usize],
    cursor: Option<(Option<usize>, usize)>,
    reverse_cursor: bool,
) -> InputMap {
    let lines: Vec<String> = rows.iter().map(InputRow::line).collect();
    let mut out = InputMap::default();
    let found = scan(&lines, cursor.map(|c| c.1));
    let (from, to, pane_cols) = match found {
        Found::Box(t, b) => (t + 1, b, drawn_cols(&rows[t])),
        Found::Block(a, b) => {
            out.lossy.insert(Lossy::NoBox);
            let cols = if let InputRow::Cells(cs) = &rows[a] { cs.len() } else { 0 };
            (a, b + 1, cols)
        }
        Found::Clipped | Found::Nothing => {
            out.lossy.insert(if found == Found::Clipped { Lossy::Clipped } else { Lossy::NoBox });
            out.lossy.insert(Lossy::CursorOff);
            return out;
        }
    };
    let in_box = from..to;
    let mut at: Option<(usize, usize)> =
        cursor.and_then(|(x, y)| Some((x?, y))).filter(|(_, y)| in_box.contains(y));
    if reverse_cursor && at.is_none() {
        let hits: Vec<(usize, usize)> =
            in_box.clone().flat_map(|y| grid(&rows[y]).reverse.into_iter().map(move |x| (x, y))).collect();
        if let [one] = hits[..] {
            at = Some(one);
        }
    }

    let mut cursor_span = (0, 0, 0); // 커서 행의 (첫 묶음, 끝 묶음, 글 끝 열)
    let mut upper: Option<Upper> = None;
    let mut indent = 2; // 이어지는 줄에서 뗄 정렬 들여쓰기(첫 줄에서 배운다)
    let mut origin = 0; // 첫 줄 글이 시작하는 열
    let mut prev = (0, 0); // (윗행, 그 행 글 끝 열)
    for y in in_box.clone() {
        let g = grid(&rows[y]);
        let (s, e, r) = inner_span(&g.line);
        let mut hidden = 0; // 이 행 머리의 숨은 공백(행 폭에 든다)
        let mut p;
        if y == from {
            let skip_mark = |end: usize| {
                let mut p = (s..end).find(|&i| !is_pad(g.line[i])).unwrap_or(end);
                let marked = p < end && PROMPT_MARK.contains(&g.line[p]);
                if marked {
                    p += 1;
                    if p < end && is_pad(g.line[p]) {
                        p += 1;
                    }
                }
                (p, marked)
            };
            p = skip_mark(e).0;
            indent = p - s;
            // 정렬 열은 끝 공백을 떼기 전의 줄에서 잰다(빈 입력이면 마커 뒤 공백까지 떨어진다).
            let (q, marked) = skip_mark(r);
            origin = g.col_at[if marked { q } else { p }];
        } else {
            p = s;
            while p - s < indent && p < e && g.line[p] == ' ' {
                p += 1;
            }
            if !wrap.contains(&(y - 1)) {
                let width = fold_width(pane_cols, origin);
                let edge = fold_edge(&g, p, e, upper, width, origin);
                let n = out.clusters.len();
                let mut fold = |index, sep| out.folds.push(Fold { index, sep, row: prev.0 });
                match edge.and_then(fold_join) {
                    None => {
                        out.clusters.push("\n".into());
                        out.cells.push(CellPos { row: prev.0, col: prev.1, width: 0 });
                    }
                    Some(Sep::Space) if edge.is_some_and(|e| e.upper >= width) => {
                        // 꽉 찬 윗행 뒤의 공백은 화면에 없다 — 아랫행 글 시작 칸에 폭 0 으로 둔다.
                        fold(n, Sep::Space);
                        out.clusters.push(" ".into());
                        out.cells.push(CellPos { row: y, col: origin, width: 0 });
                        hidden = 1;
                    }
                    Some(Sep::Space) => match upper.and_then(|u| u.restored) {
                        Some(i) => fold(i, Sep::Space),
                        None => {
                            fold(n, Sep::Space);
                            out.clusters.push(" ".into());
                            out.cells.push(CellPos { row: prev.0, col: prev.1, width: 1 });
                        }
                    },
                    Some(Sep::Cut) => {
                        fold(n, Sep::Cut);
                        if edge.is_some_and(fold_ambiguous) {
                            out.ambig.insert(n);
                        }
                    }
                }
            }
        }
        let first = out.clusters.len();
        let mut end_col = origin;
        if p < e {
            let mut bounds = vec![p];
            bounds.extend(g.starts.iter().copied().filter(|o| p < *o && *o < e));
            bounds.push(e);
            for w in bounds.windows(2) {
                out.clusters.push(g.line[w[0]..w[1]].iter().collect());
                out.cells.push(CellPos { row: y, col: g.col_at[w[0]], width: g.col_at[w[1]] - g.col_at[w[0]] });
            }
            end_col = g.col_at[e];
        }
        let mut restored = None;
        if let Some((cx, _)) = at.filter(|(cx, cy)| *cy == y && *cx > end_col) {
            // 커서 줄만은 끝 공백을 되살린다 — 커서가 글 끝보다 오른쪽이면 그 사이는 공백이다.
            for col in end_col..cx {
                out.clusters.push(" ".into());
                out.cells.push(CellPos { row: y, col, width: 1 });
            }
            end_col = cx;
            restored = Some(out.clusters.len() - 1);
        }
        if at.is_some_and(|(_, cy)| cy == y) {
            cursor_span = (first, out.clusters.len(), end_col);
        }
        prev = (y, end_col);
        upper = Some(Upper {
            width: end_col.saturating_sub(origin) + hidden,
            last: if out.cells.len() > first { out.cells[out.cells.len() - 1].width } else { 0 },
            word: out
                .clusters
                .iter()
                .zip(&out.cells)
                .rev()
                .take_while(|(c, _)| *c != " " && *c != "\n")
                .map(|(_, cell)| cell.width)
                .sum(),
            restored,
        });
    }
    let text = out.clusters.concat();
    if input_placeholder().is_match(strip(&text)) {
        // 큐 대기 안내 글이다 — 입력칸은 실제로 비어 있다.
        let cursor = at.map(|_| 0);
        let mut lossy = out.lossy;
        if cursor.is_none() {
            lossy.insert(Lossy::CursorOff);
        }
        return InputMap { text: Some(String::new()), cursor, lossy, ..InputMap::default() };
    }
    if let Some((cx, _)) = at {
        let (first, end, end_col) = cursor_span;
        out.cursor = (first..end)
            .find(|&i| (out.cells[i].col..out.cells[i].col + out.cells[i].width).contains(&cx))
            .or((cx == end_col).then_some(end));
    }
    if out.cursor.is_none() {
        out.lossy.insert(Lossy::CursorOff);
    }
    if paste_placeholder().is_search(&text) {
        out.lossy.insert(Lossy::Placeholder);
    }
    if text.contains('\t') {
        out.lossy.insert(Lossy::Tab);
    }
    out.text = Some(text);
    out
}

/// 입력칸의 글만. 빈 칸이면 `""`, 못 찾으면 `None`.
pub fn input_box<S: AsRef<str>>(lines: &[S], wrap: &[usize], cursor_y: Option<usize>) -> Option<String> {
    let rows: Vec<InputRow> = lines.iter().map(|s| InputRow::Text(s.as_ref())).collect();
    input_map(&rows, wrap, cursor_y.map(|y| (None, y)), false).text
}

/// 묶음 `i` 가 글에는 있고 화면에는 없는 공백인가.
pub fn hidden_space(clusters: &[String], cells: &[CellPos], i: usize) -> bool {
    clusters.get(i).is_some_and(|c| c == " ") && cells.get(i).is_some_and(|c| c.width == 0)
}

/// 읽은 커서가 `want` 자리인가 — 숨은 공백 앞뒤는 화면이 같아 같은 자리로 본다.
pub fn same_spot(im: &InputMap, cur: Option<usize>, want: Option<usize>) -> bool {
    let (Some(cur), Some(want)) = (cur, want) else {
        return false;
    };
    cur == want || (cur == want + 1 && hidden_space(&im.clusters, &im.cells, want))
}

/// 접힌 자리마다 행을 나눈 글(화면 행 수만큼 줄이 있다) — 통째로 지울 때 줄 수를 세는 데 쓴다.
pub fn fold_rows_text(im: &InputMap) -> String {
    let mut clusters: Vec<&str> = im.clusters.iter().map(String::as_str).collect();
    let mut folds = im.folds.clone();
    folds.sort_by_key(|f| f.index);
    for f in folds.iter().rev() {
        match f.sep {
            Sep::Space => {
                if let Some(c) = clusters.get_mut(f.index) {
                    *c = "\n";
                }
            }
            Sep::Cut => clusters.insert(f.index.min(clusters.len()), "\n"),
        }
    }
    if im.folds.is_empty() { im.text.clone().unwrap_or_default() } else { clusters.concat() }
}

fn char_offset(im: &InputMap, i: usize) -> usize {
    im.clusters.iter().take(i).map(|c| c.chars().count()).sum()
}

/// 접힌 자리의 글자 오프셋 → 무엇이었나.
pub fn fold_offsets(im: &InputMap) -> BTreeMap<usize, Sep> {
    im.folds.iter().map(|f| (char_offset(im, f.index), f.sep)).collect()
}

/// 모호한 자름의 글자 오프셋.
pub fn fold_ambig_offsets(im: &InputMap) -> BTreeSet<usize> {
    im.ambig.iter().map(|&i| char_offset(im, i)).collect()
}

/// [`fold_align`] 의 결과.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Aligned {
    pub text: String,
    /// (읽은 글의 오프셋, 개행 증감, 그 자리를 포함하나).
    shifts: Vec<(usize, i64, bool)>,
}

impl Aligned {
    /// 읽은 글의 오프셋 `o` 앞에서 늘거나 준 개행 수.
    pub fn shift(&self, o: usize) -> i64 {
        self.shifts.iter().filter(|(at, _, incl)| *at < o || (*incl && *at == o)).map(|s| s.1).sum()
    }
}

/// 읽은 글을 기대 글 쪽으로 **접힌 자리에서만** 맞춘다. 그 밖의 글자는 안 바꾼다.
///
/// `expected_folds` 는 편집 전 화면의 접힘을 기대 글의 글자 오프셋으로 옮긴 것이다.
pub fn fold_align(im: &InputMap, expected: &str, expected_folds: &[(usize, ExpectedSep)]) -> Aligned {
    let got: Vec<char> = im.text.as_deref().unwrap_or_default().chars().collect();
    let exp: Vec<char> = expected.chars().collect();
    let folds = fold_offsets(im);
    let mut xf: BTreeMap<usize, ExpectedSep> = expected_folds.iter().copied().collect();
    if folds.is_empty() && xf.is_empty() {
        return Aligned { text: got.iter().collect(), shifts: Vec::new() };
    }
    let (mut out, mut shifts) = (String::new(), Vec::new());
    let (mut i, mut j) = (0, 0);
    let spaces = |src: &[char], from: usize| src[from..].iter().take_while(|c| **c == ' ').count();
    while i < got.len() {
        let (g, sep) = (got[i], folds.get(&i).copied());
        let want = exp.get(j).copied();
        let x = xf.get(&j).copied();
        if want == Some('\n') && sep == Some(Sep::Space) && g == ' ' {
            out.push('\n');
            shifts.push((i, 1, false));
            i += 1;
            j += 1;
        } else if want == Some('\n') && sep == Some(Sep::Cut) && g != '\n' {
            out.push('\n');
            shifts.push((i, 1, true));
            j += 1;
        } else if g == '\n' && x == Some(ExpectedSep::Space) && want == Some(' ') {
            out.push(' ');
            shifts.push((i, -1, false));
            i += 1;
            j += 1;
        } else if g == '\n' && matches!(x, Some(ExpectedSep::Cut | ExpectedSep::Unsure)) && want != Some('\n') {
            shifts.push((i, -1, false));
            i += 1;
            xf.remove(&j);
        } else if g == ' ' && x == Some(ExpectedSep::Unsure) && want != Some(' ') {
            // 원래 있던 숨은 공백이 리플로로 드러났다 — 기대 글 쪽이 틀렸다.
            i += 1;
            xf.remove(&j);
        } else if Some(g) == want {
            out.push(g);
            i += 1;
            j += 1;
        } else {
            // 줄 끝 공백은 한쪽에만 있을 수 있다 — 개행·글 끝 앞까지만 건너뛴다.
            if want == Some(' ') {
                let k = j + spaces(&exp, j);
                if k == exp.len() || exp[k] == '\n' {
                    j = k;
                    continue;
                }
            }
            if g == ' ' {
                let k = (i..i + spaces(&got, i)).find(|k| folds.contains_key(k)).unwrap_or(i + spaces(&got, i));
                if k > i && (k == got.len() || got[k] == '\n') {
                    out.extend(&got[i..k]);
                    i = k;
                    continue;
                }
            }
            out.extend(&got[i..]);
            break;
        }
    }
    Aligned { text: out, shifts }
}