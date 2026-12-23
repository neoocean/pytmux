//! 폴더 규칙으로 탭·패널·Claude 세션의 이름을 맞춘다(정본 `namesync`)와 그 규칙 편집 판.
//!
//! 패널마다 한 번만 한다 — 그 뒤에 사람이 바꾼 이름은 다시 건드리지 않는다.

use std::path::Path;

use base::i18n::{t, tf};
use serde_json::{Value, json};

use super::pytext::strip;
use crate::cmd::options::NameRule;
use crate::features::ncd::pypath::{canon, expanduser, normcase};

pub const NAMES: [&str; 2] = ["namesync", "nsync"];
pub const SCREEN: &str = "namesync";
pub const FORM: &str = "namesync-form";
const NT: bool = cfg!(windows);

/// 셸 함수(`shellclaude`)가 제목을 붙여 띄웠다고 알리는 표지의 머리와 길이 상한.
pub const CC_TITLE: &str = "pytmux;cc-title;";
pub const CC_TITLE_MAX: usize = 4096;

/// 표지에서 제목을 꺼낸다. 이 패널의 키로 보낸 것만 믿는다(다른 화면을 그대로 흘려도 안 섞인다).
pub fn titled(param: &str, key: &str) -> Option<String> {
    use base64::Engine;
    let (at, data) = param.strip_prefix(CC_TITLE)?.split_once(';')?;
    if at != key {
        return None;
    }
    let raw = base64::engine::general_purpose::STANDARD.decode(data).ok()?;
    let text = String::from_utf8(raw).ok()?;
    let text: String = text.chars().filter(|&c| c >= ' ' && c != '\x7f').collect();
    Some(strip(&text).to_owned()).filter(|t| !t.is_empty())
}

/// 패널의 이름 맞추기 상태.
#[derive(Debug, Clone, Default)]
pub struct NameState {
    pub synced: bool,
    pub last: Option<String>,
    /// 맞출 때 읽어 둔 작업 폴더. 다시 물으면 느려서 편집 판이 이것을 쓴다.
    pub cwd: Option<String>,
}

impl NameState {
    /// 새 셸이 떴다. 처음부터 다시 맞춘다.
    pub fn reset(&mut self) {
        (self.synced, self.last) = (false, None);
    }

    /// 재시작 상태의 칸.
    pub fn to_saved(&self) -> Value {
        json!({"_ns_synced": self.synced, "_ns_last_kw": self.last})
    }

    pub fn restore(&mut self, saved: &Value) {
        self.synced = saved["_ns_synced"].as_bool().unwrap_or(self.synced);
        self.last = saved["_ns_last_kw"].as_str().map(str::to_owned).or(self.last.take());
    }
}

/// 짧은 호스트 이름.
pub fn host() -> String {
    raw_host().split('.').next().unwrap_or_default().to_owned()
}

#[cfg(windows)]
fn raw_host() -> String {
    use windows_sys::Win32::System::SystemInformation::{ComputerNamePhysicalDnsHostname, GetComputerNameExW};
    let mut buf = [0u16; 256];
    let mut n = buf.len() as u32;
    // SAFETY: 버퍼와 그 길이를 그대로 넘긴다. 돌아온 길이는 버퍼 안이다.
    let ok = unsafe { GetComputerNameExW(ComputerNamePhysicalDnsHostname, buf.as_mut_ptr(), &mut n) };
    if ok == 0 { String::new() } else { String::from_utf16_lossy(&buf[..(n as usize).min(256)]) }
}

#[cfg(not(windows))]
fn raw_host() -> String {
    let mut buf = [0u8; 256];
    // SAFETY: 마지막 칸을 남겨 언제나 NUL 로 끝난다.
    let ok = unsafe { libc::gethostname(buf.as_mut_ptr().cast(), buf.len() - 1) };
    let end = buf.iter().position(|b| *b == 0).unwrap_or(0);
    if ok != 0 { String::new() } else { String::from_utf8_lossy(&buf[..end]).into_owned() }
}

pub fn os() -> &'static str {
    match std::env::consts::OS {
        "macos" => "darwin",
        o => o,
    }
}

/// 같은 폴더의 두 표기: 글로 접은 것과 심링크를 푼 것.
fn forms(path: &str) -> [String; 2] {
    if path.is_empty() {
        return Default::default();
    }
    let full = expanduser(path);
    let norm = canon(&full, NT);
    let real = std::fs::canonicalize(Path::new(&full)).ok().map(|p| {
        let p = p.to_string_lossy().into_owned();
        let p = p.strip_prefix(r"\\?\UNC\").map(|r| format!(r"\\{r}")).unwrap_or(p);
        normcase(p.strip_prefix(r"\\?\").unwrap_or(&p), NT)
    });
    [norm.clone(), real.unwrap_or(norm)]
}

fn same(a: &[String; 2], b: &str) -> bool {
    let b = forms(b);
    a[0] == b[0] || a[1] == b[1]
}

/// 이 폴더에 맞는 첫 규칙의 이름. 하위 폴더는 안 맞는다.
pub fn keyword(rules: &[NameRule], cwd: &str, host: &str, os: &str) -> Option<String> {
    if cwd.is_empty() {
        return None;
    }
    let here = forms(cwd);
    let any = |want: &str, have: &str| want.is_empty() || want == have;
    rules
        .iter()
        .filter(|r| any(strip(&r.host), host) && any(strip(&r.os), os) && same(&here, &r.path))
        .map(|r| strip(&r.keyword))
        .find(|k| !k.is_empty())
        .map(str::to_owned)
}

/// 이 폴더에서 도는 Claude 세션 가운데 사람이 이름을 정한 것이 있나.
///
/// 근거가 없으면 false 다. 죽은 프로세스가 남긴 파일은 안 센다.
pub fn named(cwd: &str, sessions: &Path, alive: impl Fn(u32) -> bool) -> bool {
    let here = forms(cwd);
    let files = std::fs::read_dir(sessions).into_iter().flatten().flatten();
    files.filter(|f| f.file_name().to_string_lossy().ends_with(".json")).any(|f| {
        let Ok(raw) = std::fs::read(f.path()) else { return false };
        let Ok(v) = serde_json::from_slice::<Value>(&raw) else { return false };
        let text = |k: &str| v[k].as_str().unwrap_or_default();
        let name: String = text("name").chars().filter(|c| *c > '\u{1f}' && *c != '\u{7f}').collect();
        let auto = ["derived", "auto"].contains(&strip(text("nameSource")).to_lowercase().as_str());
        let pid = v["pid"].as_u64().and_then(|p| u32::try_from(p).ok());
        !strip(&name).is_empty() && !auto && same(&here, text("cwd")) && pid.is_some_and(&alive)
    })
}

// ── 규칙 편집 판 ─────────────────────────────────────────────────────────

const LABELS: [(&str, &str); 4] = [
    ("keyword", "키워드(탭·패널·Claude 세션 이름)"),
    ("path", "경로(정확히 이 디렉토리에서 실행 시)"),
    ("host", "호스트(비우면 모든 머신)"),
    ("os", "OS: darwin/linux/windows(비우면 모든 OS)"),
];

/// 한 클라가 열어 둔 편집 판. 닫을 때 한 번 저장한다.
#[derive(Debug, Default)]
pub struct Editor {
    draft: Option<Vec<NameRule>>,
    form: Option<Form>,
}

#[derive(Debug)]
struct Form {
    /// 고치는 규칙. 새 규칙이면 없다.
    index: Option<usize>,
    /// `LABELS` 차례의 값.
    values: [String; 4],
    ask: Option<usize>,
}

/// 판 안의 동작이 낳은 것.
#[derive(Debug, Default)]
pub struct Done {
    pub replies: Vec<Value>,
    /// 저장할 규칙. 저장한 뒤 [`saved`] 를 보낸다.
    pub save: Option<Vec<NameRule>>,
}

impl From<Value> for Done {
    fn from(v: Value) -> Done {
        Done { replies: vec![v], save: None }
    }
}

fn close(id: &str) -> Value {
    json!({"t": "plugin_screen_close", "id": id})
}

/// 저장한 뒤의 회신. `n` 은 걸러진 규칙의 수다.
pub fn saved(n: usize) -> Vec<Value> {
    let text = tf("namesync: 규칙 {n}개 저장됨", &[("n", &n.to_string())]);
    vec![
        close(SCREEN),
        json!({"t": "notice", "sev": "info", "key": "nsmsg.saved", "kw": {"n": n}, "text": text}),
    ]
}

fn list(rules: &[NameRule], selected: usize) -> Value {
    let or_any = |s: &str| if strip(s).is_empty() { "(any)".to_owned() } else { strip(s).to_owned() };
    let rows: Vec<Value> = rules
        .iter()
        .enumerate()
        .map(|(i, r)| {
            json!({
                "key": i.to_string(), "label": format!("{}/{}", or_any(&r.host), or_any(&r.os)),
                "cols": [r.path, format!("→ {}", r.keyword)],
            })
        })
        .collect();
    let note = if rows.is_empty() {
        t("규칙이 없습니다. [a] 또는 [Enter](현재 cwd)로 추가하세요.")
    } else {
        ""
    };
    json!({
        "t": "plugin_screen", "id": SCREEN, "kind": "table",
        "title": t("namesync — 이름 동기화 규칙"),
        "hint": t("↑↓ 이동 · [a]추가 [e]수정 [d]삭제 · [Enter] 현재 cwd 로 추가 · [Esc] 저장·닫기"),
        "rows": rows, "text": "", "note": note, "selected": selected.min(rules.len().saturating_sub(1)),
        "keys": {"enter": "addcwd", "a": "add", "e": "edit", "d": "del", "j": "@down", "k": "@up"},
        "on_close": "save", "i18n": {},
    })
}

impl Form {
    fn show(&self, selected: usize, note: &str) -> Value {
        let mut rows: Vec<Value> = LABELS
            .iter()
            .zip(&self.values)
            .map(|((key, label), v)| json!({"key": key, "label": t(label), "cols": [v]}))
            .collect();
        rows.push(json!({"key": "@save", "label": t("저장"), "cols": [""]}));
        rows.push(json!({"key": "@cancel", "label": t("취소"), "cols": [""]}));
        let title = match self.index {
            Some(_) => t("규칙 수정 — Ctrl+S 저장 · Esc 취소"),
            None => t("규칙 추가 — Ctrl+S 저장 · Esc 취소"),
        };
        let last = rows.len() - 1;
        json!({
            "t": "plugin_screen", "id": FORM, "kind": "form", "title": title,
            "hint": t("Enter 그 칸 고치기 · Ctrl+S 저장 · Esc 취소"), "rows": rows, "text": "",
            "note": note, "selected": selected.min(last),
            "keys": {"enter": "field", "ctrl-s": "save"}, "i18n": {},
        })
    }

    fn ask(&mut self, at: usize) -> Value {
        self.ask = Some(at);
        json!({
            "t": "plugin_screen", "id": FORM, "kind": "prompt", "title": t(LABELS[at].1), "hint": "",
            "rows": [], "text": self.values[at], "note": "", "selected": 0,
            "keys": {"enter": "apply"}, "i18n": {},
        })
    }
}

impl Editor {
    pub fn open(&mut self, rules: &[NameRule]) -> Value {
        *self = Editor { draft: Some(rules.to_vec()), form: None };
        list(rules, 0)
    }

    /// 판 안에서 누른 것. 모르는 동작이면 `None`. `rules` 는 서버의 규칙, `cwd` 는 활성 패널의 것이다.
    pub fn action(&mut self, req: &Value, rules: &[NameRule], cwd: &str) -> Option<Done> {
        let act = req["do"].as_str().unwrap_or_default();
        let row = req["row"].as_i64().and_then(|r| usize::try_from(r).ok()).unwrap_or(0);
        let input = req["input"].as_str().unwrap_or_default();
        let draft = self.draft.get_or_insert_with(|| rules.to_vec());
        if req["id"] == FORM {
            return self.form_action(act, row, input);
        }
        // 판이 낡았으면 줄 번호가 초안 밖일 수 있다.
        let picked = [input.parse().ok(), Some(row)].into_iter().flatten().find(|i| *i < draft.len());
        Some(match act {
            "close" => close(SCREEN).into(),
            "save" => Done { replies: Vec::new(), save: self.draft.take() },
            "add" | "addcwd" => {
                let path = if act == "addcwd" { cwd.to_owned() } else { String::new() };
                let values = [String::new(), path, host(), os().to_owned()];
                self.form(None, values)
            }
            "edit" => match picked {
                Some(i) => {
                    let r = draft[i].clone();
                    self.form(Some(i), [r.keyword, r.path, r.host, r.os])
                }
                None => list(draft, row).into(),
            },
            "del" => match picked {
                Some(i) => {
                    draft.remove(i);
                    list(draft, i).into()
                }
                None => list(draft, row).into(),
            },
            _ => return None,
        })
    }

    fn form(&mut self, index: Option<usize>, values: [String; 4]) -> Done {
        self.form.insert(Form { index, values, ask: None }).show(0, "").into()
    }

    fn form_action(&mut self, act: &str, row: usize, input: &str) -> Option<Done> {
        let Some(form) = &mut self.form else { return Some(close(FORM).into()) };
        let field = LABELS.iter().position(|(k, _)| *k == input);
        match (act, input) {
            ("field", "@cancel") => {
                self.form = None;
                Some(close(FORM).into())
            }
            ("field", "@save") | ("save", _) => Some(self.form_save(row)),
            ("field", _) => Some(match field {
                Some(at) => form.ask(at).into(),
                None => form.show(row, "").into(),
            }),
            ("apply", _) => Some(match form.ask.take() {
                Some(at) => {
                    form.values[at] = strip(input).to_owned();
                    form.show(at, "").into()
                }
                None => form.show(row, "").into(),
            }),
            _ => None,
        }
    }

    fn form_save(&mut self, row: usize) -> Done {
        let (Some(form), Some(draft)) = (&self.form, &mut self.draft) else { return close(FORM).into() };
        let [keyword, path, host, os] = form.values.clone().map(|v| strip(&v).to_owned());
        if keyword.is_empty() || path.is_empty() {
            return form.show(row, t("경로와 키워드는 필수입니다.")).into();
        }
        let rule = NameRule { host, os, path, keyword };
        let at = match form.index.filter(|i| *i < draft.len()) {
            Some(i) => {
                draft[i] = rule;
                i
            }
            None => {
                draft.push(rule);
                draft.len() - 1
            }
        };
        let list = list(draft, at);
        self.form = None;
        Done { replies: vec![close(FORM), list], save: None }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn rule(host: &str, path: &str, keyword: &str) -> NameRule {
        NameRule { host: host.into(), os: String::new(), path: path.into(), keyword: keyword.into() }
    }

    #[test]
    fn the_first_rule_for_exactly_this_folder_wins() {
        let here = std::env::temp_dir().to_string_lossy().into_owned();
        let below = std::env::temp_dir().join("no-such-dir").to_string_lossy().into_owned();
        let rules = [rule("other", &here, "x"), rule("", &here, "one"), rule("", &here, "two")];
        assert_eq!(keyword(&rules, &here, "me", "linux").as_deref(), Some("one"));
        assert_eq!(keyword(&rules, &here, "other", "linux").as_deref(), Some("x"));
        assert_eq!(keyword(&rules, &below, "me", "linux"), None);
        assert!(!host().is_empty());
    }

    #[test]
    fn a_name_someone_chose_is_respected_only_while_it_runs() {
        let dir = std::env::temp_dir().join(format!("pytmux-ns-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let cwd = dir.to_string_lossy().into_owned();
        let put = |v: Value| std::fs::write(dir.join("1.json"), v.to_string()).unwrap();
        put(json!({"name": "n", "cwd": cwd, "pid": 5, "nameSource": "derived"}));
        assert!(!named(&cwd, &dir, |_| true));
        put(json!({"name": "n", "cwd": cwd, "pid": 5}));
        assert!(named(&cwd, &dir, |p| p == 5));
        assert!(!named(&cwd, &dir, |_| false));
        std::fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn the_editor_works_on_a_draft_and_saves_once() {
        let mut e = Editor::default();
        assert_eq!(e.open(&[rule("", "/a", "a")])["rows"][0]["label"], "(any)/(any)");
        let act = |id: &str, what: &str, input: &str| json!({"id": id, "do": what, "input": input});
        let mut go = |r: Value| e.action(&r, &[], "/cwd").unwrap();
        assert_eq!(go(act(SCREEN, "addcwd", "")).replies[0]["rows"][1]["cols"][0], "/cwd");
        let bad = go(act(FORM, "save", ""));
        assert_ne!(bad.replies[0]["note"], "");
        assert_eq!(go(act(FORM, "field", "keyword")).replies[0]["kind"], "prompt");
        assert_eq!(go(act(FORM, "apply", " new ")).replies[0]["rows"][0]["cols"][0], "new");
        let both = go(act(FORM, "field", "@save"));
        assert_eq!((both.replies.len(), &both.replies[1]["selected"]), (2, &json!(1)));
        go(act(SCREEN, "del", "0"));
        let save = go(act(SCREEN, "save", "")).save.unwrap();
        assert_eq!(save.iter().map(|r| r.keyword.as_str()).collect::<Vec<_>>(), ["new"]);
    }
}
