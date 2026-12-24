//! 지난 턴을 보고 고르는 판(정본 `turnspanel`)과, 원격 클라에 보내는 세션 기록의 꼬리(`clienttail`).

use std::collections::HashMap;
use std::fs::File;
use std::io::{BufRead, BufReader, Read, Seek, SeekFrom};
use std::path::{Path, PathBuf};
use std::time::SystemTime;

use base::i18n::t;
use base64::Engine;
use chrono::{DateTime, Local};
use serde_json::{Map, Value, json};

use super::pytext::{clip, head, is_ctrl, splitlines, squeeze, strip};
use super::statusbadges::phrase;
use super::transcript::{cwd_variants, encode_project_name, find_transcript, newest_in_dir, project_dir_for};
use super::turns::{MAX_SUMMARY, Turn, TurnFile, TurnKind};

pub const NAMES: [&str; 2] = ["claude-turns", "turns"];
pub const LIST: &str = "claude-turns";
pub const DETAIL: &str = "claude-turn-detail";
/// 이보다 오래 걸리면 «읽는 중» 을 먼저 보인다(초).
pub const LOADING: f64 = 0.3;
/// 클립보드로 보내는 글자의 상한.
pub const CLIP_MAX: usize = 1_000_000;
/// 마지막에 친 글을 찾는 최근 턴의 수.
const RECENT: usize = 3;
const CANDIDATES: usize = 5;
/// 이보다 작은 기록은 막 연 빈 세션으로 보고 뒤로 미룬다.
const STUB: u64 = 4096;
const SAME_DIRS: usize = 20;
const TAIL_BYTES: u64 = 64 * 1024;
const TAIL_LINES: usize = 80;

/// 파일 끝의 **온전한** 줄들. 못 읽으면 `None`, 온전한 줄이 없으면 빈 글.
pub fn read_tail(path: &Path) -> Option<String> {
    let mut f = File::open(path).ok()?;
    let size = f.metadata().ok()?.len();
    let from = size.saturating_sub(TAIL_BYTES);
    f.seek(SeekFrom::Start(from)).ok()?;
    let mut raw = Vec::new();
    f.take(TAIL_BYTES).read_to_end(&mut raw).ok()?;
    let mut raw = &raw[..];
    if from > 0 {
        let cut = raw.iter().position(|b| *b == b'\n').map_or(raw.len(), |i| i + 1);
        raw = &raw[cut..];
    }
    let text = String::from_utf8_lossy(raw);
    let lines: Vec<&str> = text.split_inclusive('\n').collect();
    Some(lines[lines.len().saturating_sub(TAIL_LINES)..].concat())
}

/// 바뀌었는지 보는 표지.
pub fn signature(path: &Path) -> Option<(u64, SystemTime)> {
    let m = std::fs::metadata(path).ok()?;
    Some((m.len(), m.modified().ok()?))
}

// ── 기록 찾기 ────────────────────────────────────────────────────────────

/// 읽은 기록들. 이어 읽으려고 들고 있는다.
#[derive(Default)]
pub struct Files(HashMap<PathBuf, TurnFile>);

impl Files {
    fn read(&mut self, path: &Path) -> Vec<Turn> {
        if self.0.len() > CANDIDATES && !self.0.contains_key(path) {
            self.0.clear();
        }
        let f = self.0.entry(path.to_owned()).or_insert_with(|| TurnFile::new(path.to_owned()));
        f.refresh();
        f.turns().to_vec()
    }
}

/// 찾은 기록과 그 턴들.
#[derive(Debug, Clone, Default)]
pub struct Found {
    pub path: Option<PathBuf>,
    pub turns: Vec<Turn>,
    /// `sure` · `guess` · `unsure`.
    conf: &'static str,
    /// 비었을 때의 까닭.
    why: &'static str,
}

impl Found {
    pub fn nothing(why: &'static str) -> Found {
        Found { why, ..Found::default() }
    }
}

pub const NO_PANE: &str = "Claude 패널이 아니다 — Claude 가 도는 패널에서 연다";
pub const NO_FILE: &str = "이 패널의 Claude 세션 기록을 못 찾았다";
const EMPTY: &str = "이 세션에는 아직 턴이 없다";
const WAIT: &str = "불러오는 중…";

fn norm(s: &str) -> String {
    head(&squeeze(s), 200).to_owned()
}

fn matches(turns: &[Turn], typed: &str) -> bool {
    let said = turns.iter().rev().filter(|t| t.kind != TurnKind::Notice);
    said.take(RECENT).any(|t| norm(&t.prompt) == typed)
}

fn recorded_cwd(path: &Path) -> Option<String> {
    let f = BufReader::new(File::open(path).ok()?);
    f.split(b'\n').take(60).flatten().find_map(|l| {
        let v: Value = serde_json::from_slice(&l).ok()?;
        v["cwd"].as_str().map(str::to_owned)
    })
}

/// 같은 폴더를 다른 표기로 적은 기록 폴더들. 이름이 아니라 기록에 적힌 폴더가 같은지로 가른다.
fn same_folder_dirs(cwd: &str, root: &Path) -> Vec<PathBuf> {
    let Some(base) = Path::new(cwd).file_name() else { return Vec::new() };
    let tail = encode_project_name(&base.to_string_lossy());
    let (Ok(here), Ok(dirs)) = (std::fs::canonicalize(cwd), std::fs::read_dir(root)) else {
        return Vec::new();
    };
    let named = |n: &str| n == tail || n.strip_suffix(&*tail).is_some_and(|r| r.ends_with('-'));
    dirs.flatten()
        .filter(|e| named(&e.file_name().to_string_lossy()))
        .take(SAME_DIRS)
        .map(|e| e.path())
        .filter(|d| {
            let rec = newest_in_dir(d).and_then(|p| recorded_cwd(&p));
            rec.and_then(|c| std::fs::canonicalize(c).ok()).is_some_and(|c| c == here)
        })
        .collect()
}

fn others(path: &Path, cwd: &str, root: &Path) -> Vec<PathBuf> {
    let mut dirs: Vec<PathBuf> = path.parent().map(Path::to_owned).into_iter().collect();
    if !cwd.is_empty() {
        let named = cwd_variants(cwd).into_iter().map(|c| project_dir_for(&c, root));
        for d in named.chain(same_folder_dirs(cwd, root)) {
            if !dirs.contains(&d) {
                dirs.push(d);
            }
        }
    }
    let files = dirs.iter().flat_map(|d| std::fs::read_dir(d).into_iter().flatten().flatten());
    let mut out: Vec<((bool, SystemTime), PathBuf)> = files
        .map(|e| e.path())
        .filter(|p| p.extension().is_some_and(|x| x == "jsonl") && p != path)
        .filter_map(|p| signature(&p).map(|(n, at)| ((n > STUB, at), p)))
        .collect();
    out.sort_by(|a, b| b.0.cmp(&a.0));
    out.into_iter().take(CANDIDATES).map(|(_, p)| p).collect()
}

/// 이 패널의 세션 기록. `typed` 는 이 패널에 마지막으로 친 프롬프트다 — 같은 폴더의 다른 세션과
/// 가르는 근거다.
pub fn resolve(files: &mut Files, path: Option<PathBuf>, cwd: &str, typed: &str, root: &Path) -> Found {
    let typed = norm(typed);
    let path = path.or_else(|| find_transcript(&[], cwd, root)).or_else(|| {
        let newest = same_folder_dirs(cwd, root).into_iter().filter_map(|d| newest_in_dir(&d));
        newest.max_by_key(|p| signature(p).map(|s| s.1))
    });
    let Some(path) = path else { return Found::nothing(NO_FILE) };
    let fits = |t: &[Turn]| if typed.is_empty() { !t.is_empty() } else { matches(t, &typed) };
    let conf = if typed.is_empty() { "guess" } else { "sure" };
    let turns = files.read(&path);
    if fits(&turns) {
        return Found { path: Some(path), turns, conf, why: "" };
    }
    for p in others(&path, cwd, root) {
        let turns = files.read(&p);
        if fits(&turns) {
            return Found { path: Some(p), turns, conf, why: "" };
        }
    }
    let conf = if typed.is_empty() { "guess" } else { "unsure" };
    Found { path: Some(path), turns, conf, why: "" }
}

// ── 판 ───────────────────────────────────────────────────────────────────

fn hhmm(at: &str) -> String {
    let d = DateTime::parse_from_rfc3339(at).ok();
    d.map_or_else(String::new, |d| d.with_timezone(&Local).format("%H:%M").to_string())
}

// ★ 자리(`{n}` 등)가 있는 글은 **재료째** 싣는다(pytmux-1046 · 정본 `i18n.phrase`). 완성된 글만
//   보내면 이 서버의 로케일로 굳어, 원문을 키로 번역하는 클라가 못 옮긴다(영어 GUI 에 한국어).
//   번역할 조각을 인자로 넘기지 않는다 — 그래서 판 위 한 줄은 확신도마다 글 하나이고, 빈 복사
//   알림은 갈래마다 자리 없는 글 하나다.

/// 줄의 글과 그 재료. 글은 프롬프트 첫 줄이라 **자료**다(클라가 번역하지 않는다) — 끊긴 턴에만
/// «(중단됨)» 이라는 **말**이 붙으므로 그때만 재료가 있다.
fn label(turn: &Turn) -> (String, Option<Value>) {
    let clean = |l: &str| l.chars().map(|c| if is_ctrl(c) { ' ' } else { c }).collect::<String>();
    let line = splitlines(&turn.prompt).into_iter().map(clean).find(|l| !strip(l).is_empty());
    let first = line.map_or_else(|| "…".to_owned(), |l| clip(strip(&l), MAX_SUMMARY));
    let mark = match turn.kind {
        TurnKind::Prompt => "",
        TurnKind::Command => "⌘ ",
        TurnKind::Notice => "↺ ",
    };
    let label = format!("{mark}{first}");
    if turn.interrupted {
        let (text, said) = phrase("{label}  (중단됨)", &[("label", &label)]);
        return (text, Some(said));
    }
    (label, None)
}

/// 판 위 한 줄(세션 파일 · 짝 확신도)과 그 재료.
fn head_line(file: &str, conf: &str) -> (String, Value) {
    let ko = match conf {
        "sure" => "{file} · 이 패널의 세션",
        "guess" => "{file} · 세션 추정(입력 이력 없음)",
        _ => "{file} · ⚠ 다른 패널의 세션일 수 있음",
    };
    phrase(ko, &[("file", file)])
}

fn spec(id: &str, kind: &str, title: &str, hint: &str) -> Value {
    json!({
        "t": "plugin_screen", "id": id, "kind": kind, "title": title, "hint": hint,
        "scroll_hint": "", "head": "", "tabs": [], "rows": [], "text": "", "note": "",
        "selected": 0, "keys": {}, "i18n": {},
    })
}

pub fn loading(pane: Option<i64>) -> Value {
    list(pane, &Found::nothing(WAIT), None)
}

pub fn list(pane: Option<i64>, found: &Found, selected: Option<usize>) -> Value {
    let id = pane.map_or_else(|| "None".to_owned(), |p| p.to_string());
    let rows: Vec<Value> = found
        .turns
        .iter()
        .enumerate()
        .map(|(i, turn)| {
            let (chars, tools) = (turn.answer().chars().count(), turn.tools.len());
            let (meta, meta_said) = phrase(
                "답 {chars}자 · 도구 {tools}",
                &[("chars", &chars.to_string()), ("tools", &tools.to_string())],
            );
            let (label, label_said) = label(turn);
            // 칸의 재료는 `col<차례>` 로 싣는다(클라 `PluginRow::say_cols`) — 셋째 칸이 말이다.
            let mut said = json!({"col2": meta_said});
            if let Some(l) = label_said {
                said["label"] = l;
            }
            json!({
                "key": format!("{id}:{i}"), "label": label, "more": [],
                "cols": [(i + 1).to_string(), hhmm(&turn.at), meta], "i18n": said,
            })
        })
        .collect();
    let hint = t("↑↓ 이동 · Enter 상세 · c 턴 복사 · p 프롬프트 · r 답 · Esc 닫기");
    let mut out = spec(LIST, "list", t("Claude 턴"), hint);
    if let Some(p) = &found.path {
        let name = p.file_name().unwrap_or_default().to_string_lossy();
        let (text, said) = head_line(&name, found.conf);
        out["head"] = text.into();
        out["i18n"] = json!({"head": said});
    }
    if rows.is_empty() {
        out["note"] = t(if found.why.is_empty() { EMPTY } else { found.why }).into();
    }
    let last = rows.len().saturating_sub(1);
    out["selected"] = selected.unwrap_or(last).min(last).into();
    out["rows"] = rows.into();
    out["keys"] = json!({"enter": "detail", "c": "copy", "p": "copy-prompt", "r": "copy-answer"});
    out
}

/// 상세 글 판의 본문과 **줄 재료**(`line<줄 번호>` → 재료).
///
/// 본문은 프롬프트 · 답 · 도구 목록이라 거의 다 **자료**다. 그 사이의 구분줄(«──── 답 ────» ·
/// «──── 도구 N ────»)과 «(중단됨)» 만 **말**이라, 그 줄만 줄 번호(0 부터 · `\n` 으로 센다)로
/// 재료를 싣는다 — 줄의 칸을 `col<차례>` 로 싣는 것과 같은 모양이다(클라 `PluginScreen::say_text`).
/// 본문 통째의 재료(`i18n.text`)로는 못 싣는다: 답 전문까지 인자가 돼 글이 두 번 실리고, 클라의
/// 자리 채우기가 자료 안의 `{…}` 를 건드린다.
fn detail_body(turn: &Turn) -> (String, Map<String, Value>) {
    fn say(parts: &mut Vec<String>, lines: &mut Map<String, Value>, (text, said): (String, Value)) {
        let at: usize = parts.iter().map(|p| p.matches('\n').count() + 1).sum();
        lines.insert(format!("line{at}"), said);
        parts.push(text);
    }
    let (mut parts, mut lines) = (vec![turn.prompt.clone()], Map::new());
    if turn.interrupted {
        say(&mut parts, &mut lines, phrase("(중단됨)", &[]));
    }
    let answer = turn.answer();
    if !answer.is_empty() {
        parts.push(String::new());
        say(&mut parts, &mut lines, phrase("──── 답 ────", &[]));
        parts.push(answer);
    }
    if !turn.tools.is_empty() {
        parts.push(String::new());
        say(&mut parts, &mut lines, phrase("──── 도구 {n} ────", &[("n", &turn.tools.len().to_string())]));
        for tool in &turn.tools {
            let mut line = format!("[{}] {}", tool.state, tool.name);
            if !tool.summary.is_empty() {
                line += &format!("  {}", tool.summary);
            }
            parts.push(line);
        }
    }
    (parts.join("\n"), lines)
}

/// 상세 판의 본문 — 복사하는 글이기도 하다(판에 보이는 글 그대로).
fn detail_text(turn: &Turn) -> String {
    detail_body(turn).0
}

pub fn detail(found: &Found, index: usize) -> Value {
    let (title, title_said) = phrase("턴 #{n}", &[("n", &(index + 1).to_string())]);
    let mut out = spec(DETAIL, "text", &title, t("↑↓ 스크롤 · Esc 목록으로"));
    let mut said = Map::new();
    match found.turns.get(index) {
        Some(turn) => {
            let (text, lines) = detail_body(turn);
            out["text"] = text.into();
            said = lines;
        }
        None => out["note"] = t(if found.why.is_empty() { EMPTY } else { found.why }).into(),
    }
    said.insert("title".to_owned(), title_said);
    out["i18n"] = said.into();
    out
}

/// 사용자가 누른 복사. 클라는 드래그 복사와 같은 길로 받는다.
pub fn clipboard(pane: i64, text: &str) -> Value {
    let data = base64::engine::general_purpose::STANDARD.encode(head(text, CLIP_MAX));
    json!({"t": "clipboard", "pane": pane, "src": "user", "data": data})
}

/// `what` 은 `copy` · `copy-prompt` · `copy-answer`.
pub fn copy(found: &Found, pane: i64, index: usize, what: &str) -> Option<Value> {
    let turn = found.turns.get(index)?;
    // 빈 글의 알림은 갈래마다 **자리 없는 글 하나**다(pytmux-1046). 종전 «빈 {what}» 은 `what` 에
    // 이 서버의 로케일로 지은 낱말을 넣어 보내, 클라가 제 말로 다시 지어도 그 낱말만 서버 말로
    // 남았다. 자리가 없으면 원문이 곧 키라 재료 없이도 클라가 옮긴다.
    const NO_PROMPT: (&str, &str) = ("turns.nothing_prompt", "복사할 글이 없다(빈 프롬프트)");
    const NO_ANSWER: (&str, &str) = ("turns.nothing_answer", "복사할 글이 없다(빈 답)");
    let (text, (key, empty)) = match what {
        "copy" => (detail_text(turn), NO_PROMPT),
        "copy-prompt" => (turn.prompt.clone(), NO_PROMPT),
        "copy-answer" => (turn.answer(), NO_ANSWER),
        _ => return None,
    };
    if strip(&text).is_empty() {
        return Some(json!({"t": "notice", "sev": "warn", "key": key, "kw": {}, "text": t(empty)}));
    }
    Some(clipboard(pane, &text))
}

/// 줄의 열쇠 `패널:차례`.
pub fn split_key(key: &str) -> Option<(i64, usize)> {
    let (pane, i) = key.split_once(':')?;
    Some((pane.trim().parse().ok()?, i.trim().parse().ok()?))
}

/// `plugin_open` 의 인자에서 패널 번호(`pane=3` 또는 `3`).
pub fn pane_arg(args: &Value) -> Option<i64> {
    let args = args.as_array().into_iter().flatten();
    args.map(crate::cmd::args::py_str)
        .find_map(|a| strip(a.strip_prefix("pane=").unwrap_or(&a)).parse().ok())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn write(dir: &Path, name: &str, prompt: &str) -> PathBuf {
        let p = dir.join(name);
        let line = |v: Value| format!("{v}\n");
        let text = line(json!({"type": "user", "timestamp": "2026-01-01T00:00:00Z", "message": {"content": prompt}}))
            + &line(json!({"type": "assistant", "message": {"content": [{"type": "text", "text": "답글"}]}}));
        std::fs::write(&p, text).unwrap();
        p
    }

    #[test]
    fn the_record_with_the_last_typed_prompt_is_this_panes() {
        let root = std::env::temp_dir().join(format!("pytmux-turns-{}", std::process::id()));
        let dir = root.join("p");
        std::fs::create_dir_all(&dir).unwrap();
        let (a, b) = (write(&dir, "a.jsonl", "하나"), write(&dir, "b.jsonl", "둘"));
        let mut files = Files::default();
        let f = resolve(&mut files, Some(a.clone()), "", "둘", &root);
        assert_eq!((f.path.as_ref(), f.conf), (Some(&b), "sure"));
        let f = resolve(&mut files, Some(a.clone()), "", "셋", &root);
        assert_eq!((f.path.as_ref(), f.conf), (Some(&a), "unsure"));
        let s = list(Some(4), &f, None);
        assert_eq!((&s["rows"][0]["key"], &s["rows"][0]["label"]), (&json!("4:0"), &json!("하나")));
        assert_eq!(s["rows"][0]["cols"][2], "답 2자 · 도구 0");
        assert_eq!(detail(&f, 0)["text"], "하나\n\n──── 답 ────\n답글");
        assert_eq!(copy(&f, 4, 0, "copy-answer").unwrap()["data"], "64u16riA");
        assert_eq!(resolve(&mut files, None, "", "x", &root).why, NO_FILE);
        std::fs::remove_dir_all(&root).unwrap();
    }

    /// 실려 온 재료로 **클라가 짓는 영어** — 클라 `i18n_say` 가 부르는 것과 같은 `base::i18n::tf` 다.
    fn english(said: &Value) -> String {
        let args: Vec<(&str, &str)> = said["args"]
            .as_object()
            .expect("재료가 없다 — 완성된 글만 실렸다")
            .iter()
            .map(|(k, v)| (k.as_str(), v.as_str().expect("재료의 인자는 글이어야 한다")))
            .collect();
        base::i18n::with_locale("en", || base::i18n::tf(said["fmt"].as_str().unwrap(), &args))
    }

    /// pytmux-1046: 자리(`{n}`)가 있는 글을 완성된 글로만 보내면 영어 GUI 가 원문을 못 찾아 한국어가
    /// 그대로 뜬다. 재는 것은 **스펙에 실린 재료로 지은 영어**다(재료를 만드는 함수가 아니라).
    #[test]
    fn strings_with_slots_carry_the_ingredients_to_rebuild_them_in_english() {
        use crate::features::claude::turns::Tool;
        let cut = Turn {
            kind: TurnKind::Prompt,
            prompt: "한 줄\n두 줄".into(),
            at: String::new(),
            answers: vec!["답 하나".into()],
            tools: vec![Tool { name: "Bash".into(), summary: "ls".into(), state: "ok" }],
            interrupted: true,
        };
        let plain = Turn { prompt: "둘째".into(), answers: Vec::new(), tools: Vec::new(), interrupted: false, ..cut.clone() };
        let found = Found { path: Some(PathBuf::from("x").join("s.jsonl")), turns: vec![cut, plain], conf: "sure", why: "" };

        let s = list(Some(1), &found, None);
        // 판 위 한 줄 — 확신도마다 글 하나(조각을 인자로 넘기면 그 조각만 서버 말로 남는다).
        assert_eq!(s["head"], "s.jsonl · 이 패널의 세션");
        assert_eq!(english(&s["i18n"]["head"]), "s.jsonl · this pane's session");
        for (conf, said) in [("guess", "session guessed (no input history)"), ("unsure", "⚠ may be another pane's session")] {
            let other = list(Some(1), &Found { conf, ..found.clone() }, None);
            assert_eq!(english(&other["i18n"]["head"]), format!("s.jsonl · {said}"));
        }
        // ① 목록 줄의 셋째 칸(`turns.meta`) — 줄의 `i18n.col2`.
        let row = &s["rows"][0];
        assert_eq!(row["cols"][2], "답 4자 · 도구 1");
        assert_eq!(english(&row["i18n"]["col2"]), "answer 4 chars · tools 1");
        // 끊긴 턴의 줄만 말이 붙는다 — 안 끊긴 줄의 글은 자료라 재료가 없어야 한다.
        assert_eq!(row["label"], "한 줄  (중단됨)");
        assert_eq!(english(&row["i18n"]["label"]), "한 줄  (interrupted)");
        assert_eq!(s["rows"][1]["i18n"], json!({"col2": {"fmt": "답 {chars}자 · 도구 {tools}", "args": {"chars": "0", "tools": "0"}}}));
        // 기록을 못 찾은 판에는 머리줄도 그 재료도 없다.
        assert_eq!(list(Some(1), &Found::nothing(NO_FILE), None)["i18n"], json!({}));

        // ② 상세 판 제목(`turns.detail_title`) · ③ 본문의 구분줄(`turns.tools`) — 줄 번호로 실린다.
        let d = detail(&found, 0);
        assert_eq!(d["title"], "턴 #1");
        assert_eq!(english(&d["i18n"]["title"]), "Turn #1");
        let text = d["text"].as_str().unwrap();
        assert_eq!(text, "한 줄\n두 줄\n(중단됨)\n\n──── 답 ────\n답 하나\n\n──── 도구 1 ────\n[ok] Bash  ls");
        let said = d["i18n"].as_object().unwrap();
        let mut keys: Vec<&str> = said.keys().map(String::as_str).collect();
        keys.sort_unstable();
        assert_eq!(keys, ["line2", "line4", "line7", "title"]);
        let shown: Vec<String> = text
            .split('\n')
            .enumerate()
            .map(|(i, line)| said.get(&format!("line{i}")).map_or_else(|| line.to_owned(), english))
            .collect();
        assert_eq!(
            shown.join("\n"),
            "한 줄\n두 줄\n(interrupted)\n\n──── answer ────\n답 하나\n\n──── tools 1 ────\n[ok] Bash  ls"
        );
        assert_eq!(copy(&found, 1, 0, "copy").unwrap(), clipboard(1, text), "복사하는 글 = 판에 보이는 글");

        // ④ 빈 글의 알림(`turns.nothing`) — 갈래마다 자리 없는 글 하나. 서버 말 낱말을 `kw` 로 안 싣는다.
        let none = copy(&found, 1, 1, "copy-answer").unwrap();
        assert_eq!(none, json!({"t": "notice", "sev": "warn", "key": "turns.nothing_answer", "kw": {}, "text": "복사할 글이 없다(빈 답)"}));
        let blank = Found { turns: vec![Turn { prompt: "  ".into(), ..found.turns[1].clone() }], ..found.clone() };
        for what in ["copy", "copy-prompt"] {
            let none = copy(&blank, 1, 0, what).unwrap();
            assert_eq!((&none["key"], &none["text"]), (&json!("turns.nothing_prompt"), &json!("복사할 글이 없다(빈 프롬프트)")));
        }
        for ko in ["복사할 글이 없다(빈 답)", "복사할 글이 없다(빈 프롬프트)"] {
            assert_ne!(base::i18n::with_locale("en", || t(ko).to_owned()), ko, "영어 표에 없다 — 클라가 못 옮긴다");
        }
    }

    #[test]
    fn a_long_tail_starts_at_a_whole_line() {
        let p = std::env::temp_dir().join(format!("pytmux-tail-{}.jsonl", std::process::id()));
        std::fs::write(&p, format!("{}\nlast\n", "x".repeat(70_000))).unwrap();
        assert_eq!(read_tail(&p).unwrap(), "last\n");
        std::fs::write(&p, "a\n".repeat(100)).unwrap();
        assert_eq!(read_tail(&p).unwrap().lines().count(), TAIL_LINES);
        std::fs::write(&p, "x".repeat(70_000)).unwrap();
        assert_eq!(read_tail(&p).unwrap(), "");
        std::fs::remove_file(&p).unwrap();
        assert_eq!(read_tail(&p), None);
    }
}
