//! 이 머신의 Claude 세션 목록과 다시 잇기(정본 `resume`). 파일을 읽으므로 코어 밖에서 부른다.

use std::fs::File;
use std::io::{BufRead, BufReader};
use std::path::{Path, PathBuf};
use std::time::UNIX_EPOCH;

use base::i18n::t;
use chrono::{Local, TimeZone};
use serde_json::{Value, json};

use super::pytext::{head, squeeze, strip};

pub const NAMES: [&str; 3] = ["claude-resume", "claude-sessions", "cr"];
pub const SCREEN: &str = "claude-resume";
const LIMIT: usize = 300;
const TITLE: usize = 200;

fn mtime(p: &Path) -> Option<f64> {
    let at = std::fs::metadata(p).ok()?.modified().ok()?;
    at.duration_since(UNIX_EPOCH).ok().map(|d| d.as_secs_f64())
}

fn clean(s: &str) -> String {
    head(&squeeze(strip(s)), TITLE).to_owned()
}

fn user_text(ev: &Value) -> Option<String> {
    let c = ev.get("message")?.get("content")?;
    if let Some(s) = c.as_str() {
        return Some(s.to_owned());
    }
    let first = c.as_array()?.iter().find(|p| p["type"] == "text")?;
    first["text"].as_str().map(str::to_owned)
}

/// 표시 이름: 작업 폴더의 마지막 두 칸. 폴더를 모르면 기록 폴더의 이름이다.
fn project(cwd: Option<&str>, slug: &str) -> String {
    let parts: Vec<&str> = cwd
        .map(|c| strip(c).split(['/', '\\']).filter(|p| !p.is_empty() && *p != ".").collect())
        .unwrap_or_default();
    match parts.len() {
        0 => slug.to_owned(),
        n => parts[n.saturating_sub(2)..].join("/"),
    }
}

/// 기록 하나의 요약. 사람이 친 것이 없으면 이을 것도 없다.
fn session(path: &Path, slug: &str, at: f64) -> Option<Value> {
    let id = path.file_stem()?.to_string_lossy().into_owned();
    let said = |v: &Value| v.as_str().filter(|s| !s.is_empty()).map(str::to_owned);
    let (mut title, mut last, mut first, mut cwd) = (None, None, None, None::<String>);
    let mut users = 0;
    let mut reader = BufReader::new(File::open(path).ok()?);
    let mut raw = Vec::new();
    while reader.read_until(b'\n', &mut raw).ok()? > 0 {
        let ev = serde_json::from_slice::<Value>(raw.trim_ascii());
        raw.clear();
        let Ok(ev) = ev else { continue };
        cwd = cwd.or_else(|| said(&ev["cwd"]));
        match ev["type"].as_str() {
            Some("ai-title") => title = said(&ev["aiTitle"]).or(title),
            Some("last-prompt") => last = said(&ev["lastPrompt"]).or(last),
            Some("user") => {
                users += 1;
                first = first.or_else(|| user_text(&ev));
            }
            _ => {}
        }
    }
    if users == 0 {
        return None;
    }
    let shown = [&title, &last, &first].into_iter().flatten().find(|s| !s.is_empty()).unwrap_or(&id);
    Some(json!({
        "id": id, "cwd": cwd, "title": clean(shown), "mtime": at,
        "ai_title": title.as_deref().map(clean), "last_prompt": last.as_deref().map(clean),
        "project": project(cwd.as_deref(), slug),
    }))
}

/// 최근 것부터. 정렬은 수정 시각만 보고, 상한을 채우면 더 읽지 않는다.
pub fn list(root: &Path) -> Vec<Value> {
    let mut files: Vec<(f64, PathBuf, String)> = Vec::new();
    for dir in std::fs::read_dir(root).into_iter().flatten().flatten() {
        let slug = dir.file_name().to_string_lossy().into_owned();
        for f in std::fs::read_dir(dir.path()).into_iter().flatten().flatten() {
            let (path, name) = (f.path(), f.file_name());
            let name = name.to_string_lossy();
            if name.ends_with(".jsonl")
                && !name.starts_with('.')
                && let Some(at) = mtime(&path)
            {
                files.push((at, path, slug.clone()));
            }
        }
    }
    files.sort_by(|a, b| b.0.total_cmp(&a.0).then_with(|| b.1.cmp(&a.1)));
    files.iter().filter_map(|(at, p, slug)| session(p, slug, *at)).take(LIMIT).collect()
}

/// 믿을 수 있는 세션 id(또는 패널 키).
pub fn session_id(v: &Value) -> Option<String> {
    let id = strip(v.as_str()?);
    let ok = |b: u8| b.is_ascii_alphanumeric() || matches!(b, b'.' | b'_' | b'-');
    let good = id.starts_with(|c: char| c.is_ascii_alphanumeric()) && id.bytes().all(ok);
    good.then(|| id.to_owned())
}

/// 다시 물려줄 옵션만 남긴다. 프롬프트와 모르는 옵션은 버린다.
pub fn keep_args(v: &Value) -> Vec<String> {
    let args = v.as_array().map(Vec::as_slice).unwrap_or_default();
    let mut out = Vec::new();
    let mut i = 0;
    while let Some(arg) = args.get(i) {
        i += 1;
        let Some(arg) = arg.as_str() else { continue };
        if arg == "--" {
            break;
        }
        let (flag, given) = arg.split_once('=').map_or((arg, None), |(f, v)| (f, Some(v)));
        match flag {
            "--dangerously-skip-permissions" | "--allow-dangerously-skip-permissions" if given.is_none() => {
                out.push(flag.to_owned());
            }
            "--permission-mode" | "--model" | "--effort" => {
                let value = given.or_else(|| {
                    let v = args.get(i)?.as_str().filter(|v| !v.starts_with("--"))?;
                    i += 1;
                    Some(v)
                });
                let ok = |b: u8| b.is_ascii_alphanumeric() || b"._:[]-".contains(&b);
                let good = |v: &&str| v.starts_with(|c: char| c.is_ascii_alphanumeric()) && v.bytes().all(ok);
                if let Some(v) = value.filter(good) {
                    out.extend([flag.to_owned(), v.to_owned()]);
                }
            }
            _ => {}
        }
    }
    out
}

/// 옵션까지 물려주는 [`command`]. zsh 가 `[` 를 글롭으로 읽어서 그런 값은 따옴표로 싼다.
pub fn command_with(id: &str, args: &[String]) -> Option<String> {
    let mut out = format!("claude --resume {}", session_id(&id.into())?);
    for a in keep_args(&args.into()) {
        out.push_str(&if a.contains(['[', ']']) { format!(" \"{a}\"") } else { format!(" {a}") });
    }
    Some(out + "\r")
}

/// 새 탭의 셸에 칠 명령. id 가 이상하면 `None` — 셸에 그대로 들어가는 글이다.
pub fn command(id: &Value) -> Option<String> {
    command_with(id.as_str()?, &[])
}

fn when(at: &Value) -> String {
    let at = at.as_f64().unwrap_or(0.0) as i64;
    Local.timestamp_opt(at, 0).single().map_or_else(String::new, |d| d.format("%m-%d %H:%M").to_string())
}

pub fn screen(found: &[Value]) -> Value {
    let rows: Vec<Value> = found
        .iter()
        .map(|s| json!({"key": s["id"], "label": when(&s["mtime"]), "cols": [s["project"], s["title"]]}))
        .collect();
    let note = if rows.is_empty() { t("(이 머신에 리줌할 세션이 없습니다)") } else { "" };
    json!({
        "t": "plugin_screen", "id": SCREEN, "kind": "list", "title": t("Claude 세션 리줌"),
        "hint": t("↑↓ 이동 · Enter 새 탭에서 리줌 · Esc 닫기"), "rows": rows, "selected": 0,
        "keys": {"enter": "resume"}, "note": note,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sessions_come_newest_first_with_the_best_title() {
        let root = std::env::temp_dir().join(format!("pytmux-resume-{}", std::process::id()));
        let dir = root.join("-w-app");
        std::fs::create_dir_all(&dir).unwrap();
        let user = r#"{"type":"user","cwd":"C:\\w\\office\\app","message":{"content":[{"type":"text","text":"안녕\n  하세요"}]}}"#;
        std::fs::write(dir.join("a.jsonl"), format!("{user}\nbroken\n")).unwrap();
        std::fs::write(dir.join("empty.jsonl"), "{\"type\":\"summary\"}\n").unwrap();
        let titled = format!("{user}\n{{\"type\":\"ai-title\",\"aiTitle\":\"제목\"}}\n");
        std::fs::write(dir.join("b.jsonl"), titled).unwrap();
        let old = std::time::SystemTime::now() - std::time::Duration::from_secs(60);
        File::options().write(true).open(dir.join("a.jsonl")).unwrap().set_modified(old).unwrap();
        let got = list(&root);
        std::fs::remove_dir_all(&root).unwrap();
        let ids: Vec<_> = got.iter().map(|s| s["id"].as_str().unwrap()).collect();
        assert_eq!(ids, ["b", "a"]);
        assert_eq!((&got[0]["title"], &got[1]["title"]), (&json!("제목"), &json!("안녕 하세요")));
        assert_eq!(got[1]["project"], "office/app");
    }

    #[test]
    fn only_a_plain_id_reaches_the_shell() {
        assert_eq!(command(&json!("ab-1.x")).unwrap(), "claude --resume ab-1.x\r");
        for bad in [json!("a;rm"), json!("-x"), json!(""), json!("a\rb"), json!(1), Value::Null] {
            assert_eq!(command(&bad), None, "{bad}");
        }
    }
}
