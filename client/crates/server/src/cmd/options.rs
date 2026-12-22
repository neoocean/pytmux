//! 서버 옵션. 정본 `Server.__init__`·`_save_opts`·`set_*` 와 기능들의 `server_opts_init`/`_serialize`.
//!
//! 파일은 `<state_base>.opts.json` 하나고, 코어 값은 최상위에, 기능 값은 `plugin_opts` 밑에 있다.
//! 파일을 읽고 쓰는 것은 부르는 쪽이다. 정본에는 값을 보여 주는 `show` 명령이 없다 — 클라는
//! `status` 메시지로 받는다. 그래서 여기도 [`Options::get`] 만 둔다.

use serde_json::{Map, Value, json};

use super::args::{int, int_text, is_space, py_str, strip, truthy};
use crate::tree::WindowSize;

pub const HISTORY: i64 = 10_000;
pub const HISTORY_MIN: i64 = 100;
pub const HISTORY_MAX: i64 = 100_000;
/// 프롬프트 이력 줄 수의 상한이자 기본값.
pub const PH_LINES: i64 = 3;
pub const VT_PARSERS: &[&str] = &["pyte", "native"];
/// [`WindowSize`] 의 이름들. 뒤집기는 이 차례로 돈다.
pub const WINDOW_SIZES: &[&str] = &["smallest", "latest", "largest", "focused"];
pub const REDRAW_MODES: &[&str] = &["off", "idle", "corruption"];
pub const AUTOSWITCH_MODES: &[&str] = &["off", "suggest", "on", "claude"];
pub const PROMPT_CLEAR_MESSAGE: &str =
    "이번 세션에서 얻은 정보·결정을 프로젝트 문서(CLAUDE.md/메모리)에 기록해줘.";

/// 플러그인 끄기를 개별 옵션으로 옮긴 이름들.
pub const MIGRATED_KEY: &str = "disabled_plugins_migrated";

/// 은퇴한 기능이 `plugin_opts` 에 남긴 칸. 읽고 버린다.
pub const RETIRED_KEYS: &[&str] = &[
    "capture",
    "claude_statusline_bridge",
    "claude_auto_retry",
    "auto_token_on_exit",
    "claude_long_turn_sec",
    "claude_repeat_alert",
    "token_sync",
    "token_sync_url",
    "token_sync_sec",
    "token_sync_accounts",
    "token_sync_encrypt",
    "token_debug",
];

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Kind {
    Bool,
    Choice(&'static [&'static str]),
    Int(i64, i64),
    Text,
    /// 글 목록(명령으로 못 바꾼다).
    Hosts,
    /// 디렉터리별 이름 규칙 목록.
    Rules,
}

/// 옵션 하나. 표는 문서이자 정본과의 전수 대조 대상이다.
#[derive(Clone, Copy, Debug)]
pub struct Spec {
    pub key: &'static str,
    /// `plugin_opts` 밑에 저장한다.
    pub nested: bool,
    pub kind: Kind,
    /// 값을 바꾸는 와이어 action.
    pub action: Option<&'static str>,
    /// `pytmux cmd` 이름과 별칭.
    pub controls: &'static [&'static str],
}

const fn top(
    key: &'static str,
    kind: Kind,
    action: Option<&'static str>,
    controls: &'static [&'static str],
) -> Spec {
    Spec { key, nested: false, kind, action, controls }
}

const fn nested(
    key: &'static str,
    kind: Kind,
    action: Option<&'static str>,
    controls: &'static [&'static str],
) -> Spec {
    Spec { key, nested: true, kind, action, controls }
}

/// 저장하는 차례대로.
#[rustfmt::skip]
pub const SPECS: &[Spec] = &[
    top("single_border", Kind::Bool, Some("set_single_border"), &["single-border", "pane-border"]),
    top("win_mouse_motion", Kind::Bool, Some("set_win_mouse_motion"), &["win-mouse-motion"]),
    top("coalesce_repaints", Kind::Bool, Some("set_coalesce"), &["coalesce-repaints", "coalesce"]),
    top("nest_auto_attach", Kind::Bool, Some("set_nest_auto_attach"), &["nest-auto-attach", "nest-attach"]),
    top("vt_parser", Kind::Choice(VT_PARSERS), Some("set_vt_parser"), &["vt-parser"]),
    top("window_size", Kind::Choice(WINDOW_SIZES), Some("set_window_size"), &["window-size", "winsize"]),
    top("exit_empty", Kind::Bool, Some("set_exit_empty"), &["exit-empty"]),
    top("history_limit", Kind::Int(HISTORY_MIN, HISTORY_MAX), Some("set_history_limit"), &["history-limit"]),
    top("exit_bang", Kind::Bool, Some("set_exit_bang"), &["exit-bang"]),
    top("prompt_history_bar", Kind::Bool, Some("set_prompt_history_bar"), &["prompt-history-bar"]),
    top("namesync_auto", Kind::Bool, Some("set_namesync_auto"), &["namesync-auto"]),
    top("claude_restore", Kind::Bool, Some("set_claude_restore"), &["claude-restore"]),
    top("remote_allowed_hosts", Kind::Hosts, None, &[]),
    nested("shell_integration", Kind::Bool, Some("set_shell_integration"), &["shell-integration"]),
    nested("claude_auto_redraw", Kind::Choice(REDRAW_MODES), Some("set_claude_auto_redraw"), &["claude-auto-redraw", "auto-redraw"]),
    nested("prompt_clear_message", Kind::Text, Some("set_prompt_clear_message"), &[]),
    nested("claude_auto_yes", Kind::Bool, Some("set_claude_auto_yes"), &["claude-auto-yes", "auto-yes"]),
    nested("claude_edit_exact", Kind::Bool, None, &["claude-edit-exact"]),
    nested("namesync_rules", Kind::Rules, Some("namesync_set"), &[]),
    nested("ph_max_lines", Kind::Int(1, PH_LINES), Some("set_ph_max_lines"), &[]),
    nested("ime_show", Kind::Bool, Some("set_ime_indicator"), &[]),
    nested("ime_autoswitch", Kind::Choice(AUTOSWITCH_MODES), Some("set_ime_autoswitch"), &[]),
    nested("ime_autoswitch_mode", Kind::Choice(&["off", "on"]), Some("set_ime_autoswitch_mode"), &[]),
];

/// 디렉터리별 이름 규칙(정본 `namesync._sanitize_rules` 를 지난 것).
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct NameRule {
    pub host: String,
    pub os: String,
    pub path: String,
    pub keyword: String,
}

#[derive(Clone, Debug, PartialEq)]
pub struct Options {
    pub single_border: bool,
    pub win_mouse_motion: bool,
    pub coalesce_repaints: bool,
    pub nest_auto_attach: bool,
    /// 파일에 있던 글을 그대로 든다. 아는 이름인지는 파서를 고르는 쪽이 본다.
    pub vt_parser: String,
    pub window_size: WindowSize,
    pub exit_empty: bool,
    pub history_limit: i64,
    pub exit_bang: bool,
    pub prompt_history_bar: bool,
    pub namesync_auto: bool,
    pub claude_restore: bool,
    pub remote_allowed_hosts: Vec<String>,
    pub shell_integration: bool,
    pub claude_auto_redraw: &'static str,
    pub prompt_clear_message: String,
    pub claude_auto_yes: bool,
    pub claude_edit_exact: bool,
    pub namesync_rules: Vec<NameRule>,
    pub ph_max_lines: i64,
    pub ime_show: bool,
    pub ime_autoswitch: &'static str,
    pub ime_autoswitch_mode: &'static str,
    /// 이미 옮긴 플러그인 이름.
    migrated: Vec<String>,
    /// 모르는 `plugin_opts` 칸. 저장할 때 그대로 돌려준다.
    carry: Map<String, Value>,
}

/// 읽은 결과와, 읽은 직후 부르는 쪽이 할 일.
#[derive(Clone, Debug, PartialEq)]
pub struct Loaded {
    pub options: Options,
    /// 옛 플러그인 끄기를 옮겼다. 한 번 저장한다.
    pub save: bool,
    /// 은퇴한 `claude_rules` 글. `<state_base>.claude-rules.retired.txt` 가 **없을 때만** 이 글에
    /// 줄바꿈을 붙여 적는다. 다음 저장이 원본을 지우므로 저장보다 먼저 한다.
    pub retired_rules: Option<String>,
}

impl Default for Options {
    fn default() -> Self {
        Self::load(&Value::Null).options
    }
}

fn pick(list: &'static [&'static str], s: &str) -> Option<&'static str> {
    list.iter().copied().find(|m| *m == s)
}

/// 정본 `clamp_history_limit`. 실수는 글로 바꾸면 정수로 안 읽혀 기본값이 된다.
fn history(v: &Value) -> Option<i64> {
    match v {
        Value::Null | Value::Bool(_) => None,
        v => int_text(&py_str(v)).map(|n| n.clamp(HISTORY_MIN, HISTORY_MAX)),
    }
}

fn redraw_mode(v: &Value) -> &'static str {
    match v {
        Value::String(s) => pick(REDRAW_MODES, &s.to_lowercase()).unwrap_or("off"),
        Value::Bool(true) => "idle",
        _ => "off",
    }
}

fn ph_lines(v: &Value) -> i64 {
    int(v).map_or(PH_LINES, |n| n.clamp(1, PH_LINES))
}

/// 이름 규칙을 거른다. 경로나 이름이 빈 규칙은 버린다.
pub fn sanitize_rules(v: Option<&Value>) -> Vec<NameRule> {
    let list = v.and_then(Value::as_array).map_or(&[][..], Vec::as_slice);
    list.iter()
        .filter_map(Value::as_object)
        .filter_map(|r| {
            let get = |k: &str| r.get(k).filter(|v| truthy(v)).map_or_else(String::new, py_str);
            let keyword: String =
                get("keyword").chars().filter(|c| *c > '\u{1f}' && *c != '\u{7f}').collect();
            let rule = NameRule {
                host: strip(&get("host")).into(),
                os: strip(&get("os")).into(),
                path: strip(&get("path")).into(),
                keyword: strip(&keyword).into(),
            };
            (!rule.path.is_empty() && !rule.keyword.is_empty()).then_some(rule)
        })
        .collect()
}

/// `disabled_plugins` 를 개별 옵션으로 한 번 옮긴다(정본 `migrate_disabled_plugins`).
fn migrate(opts: &mut Map<String, Value>) -> bool {
    let Some(disabled) = opts.get("disabled_plugins").and_then(Value::as_array) else {
        return false;
    };
    let mut names: Vec<String> = disabled.iter().map(py_str).collect();
    names.sort();
    names.dedup();
    let mut done: Vec<String> = match opts.get(MIGRATED_KEY).and_then(Value::as_array) {
        Some(a) => a.iter().map(py_str).collect(),
        None => Vec::new(),
    };
    let mut changed = false;
    for name in names {
        if done.contains(&name) {
            continue;
        }
        let (deep, values) = match name.as_str() {
            "claude-exit-bang" => (false, json!({"exit_bang": false})),
            "claude-prompt-history" => (false, json!({"prompt_history_bar": false})),
            "claude-name-sync" => (false, json!({"namesync_auto": false})),
            "ime-indicator" => (true, json!({"ime_show": false})),
            "blocks" => (true, json!({"shell_integration": false})),
            "claude-code" => {
                (true, json!({"claude_auto_yes": false, "claude_auto_redraw": "off"}))
            }
            _ => continue,
        };
        let target = if deep {
            let po = opts.entry("plugin_opts").or_insert_with(|| json!({}));
            if !po.is_object() {
                *po = json!({});
            }
            po.as_object_mut()
        } else {
            Some(&mut *opts)
        };
        if let (Some(target), Value::Object(values)) = (target, values) {
            target.extend(values);
        }
        done.push(name);
        changed = true;
    }
    if changed {
        done.sort();
        opts.insert(MIGRATED_KEY.into(), json!(done));
    }
    changed
}

impl Options {
    /// `opts.json` 의 내용. 사전이 아니면 전부 기본값이다. 값 하나가 틀리면 그 값만 기본값이다.
    ///
    /// 의도한 차이: 정본은 `plugin_opts` 가 비지 않은 사전 아닌 값이거나 `remote_allowed_hosts`
    /// 가 수이면 기동하다 죽는다. 여기서는 없는 것으로 읽는다.
    pub fn load(data: &Value) -> Loaded {
        let mut opts = data.as_object().cloned().unwrap_or_default();
        let save = migrate(&mut opts);
        let mut po = opts.get("plugin_opts").and_then(Value::as_object).cloned().unwrap_or_default();

        let flag = |k: &str| opts.get(k).is_none_or(truthy);
        // 옛 판은 기능 값을 최상위에 적었다.
        let feature = |k: &str| po.get(k).or_else(|| opts.get(k));

        let window_size = opts
            .get("window_size")
            .and_then(|v| WindowSize::parse(&strip(&py_str(v)).to_lowercase()))
            .unwrap_or_default();
        let retired_rules = feature("claude_rules")
            .and_then(Value::as_str)
            .map(strip)
            .filter(|s| !s.is_empty())
            .map(str::to_string);
        let options = Self {
            single_border: flag("single_border"),
            win_mouse_motion: flag("win_mouse_motion"),
            coalesce_repaints: flag("coalesce_repaints"),
            nest_auto_attach: flag("nest_auto_attach"),
            vt_parser: opts.get("vt_parser").map_or_else(|| "native".into(), py_str),
            window_size,
            exit_empty: flag("exit_empty"),
            history_limit: opts.get("history_limit").and_then(history).unwrap_or(HISTORY),
            exit_bang: flag("exit_bang"),
            prompt_history_bar: flag("prompt_history_bar"),
            namesync_auto: flag("namesync_auto"),
            claude_restore: flag("claude_restore"),
            remote_allowed_hosts: match opts.get("remote_allowed_hosts") {
                Some(Value::String(s)) => vec![s.clone()],
                Some(Value::Array(a)) => a.iter().map(py_str).collect(),
                _ => Vec::new(),
            },
            shell_integration: po.get("shell_integration").is_none_or(truthy),
            claude_auto_redraw: feature("claude_auto_redraw").map_or("off", redraw_mode),
            prompt_clear_message: feature("prompt_clear_message")
                .map_or_else(|| PROMPT_CLEAR_MESSAGE.into(), py_str),
            claude_auto_yes: feature("claude_auto_yes").is_some_and(truthy),
            claude_edit_exact: feature("claude_edit_exact").is_some_and(truthy),
            namesync_rules: sanitize_rules(feature("namesync_rules")),
            ph_max_lines: feature("ph_max_lines").map_or(PH_LINES, ph_lines),
            ime_show: po.get("ime_show").is_none_or(truthy),
            ime_autoswitch: match po.get("ime_autoswitch") {
                None => "on",
                Some(v) => v.as_str().and_then(|s| pick(AUTOSWITCH_MODES, s)).unwrap_or("off"),
            },
            ime_autoswitch_mode: match po.get("ime_autoswitch_mode").and_then(Value::as_str) {
                Some("on") => "on",
                _ => "off",
            },
            migrated: match opts.get(MIGRATED_KEY) {
                Some(Value::Array(a)) => a.iter().map(py_str).collect(),
                _ => Vec::new(),
            },
            carry: Map::new(),
        };
        for k in RETIRED_KEYS {
            po.remove(*k);
        }
        Loaded { options: Self { carry: po, ..options }, save, retired_rules }
    }

    /// 저장할 값 하나.
    pub fn get(&self, key: &str) -> Option<Value> {
        Some(match key {
            "single_border" => self.single_border.into(),
            "win_mouse_motion" => self.win_mouse_motion.into(),
            "coalesce_repaints" => self.coalesce_repaints.into(),
            "nest_auto_attach" => self.nest_auto_attach.into(),
            "vt_parser" => self.vt_parser.clone().into(),
            "window_size" => self.window_size.as_str().into(),
            "exit_empty" => self.exit_empty.into(),
            "history_limit" => self.history_limit.into(),
            "exit_bang" => self.exit_bang.into(),
            "prompt_history_bar" => self.prompt_history_bar.into(),
            "namesync_auto" => self.namesync_auto.into(),
            "claude_restore" => self.claude_restore.into(),
            "remote_allowed_hosts" => json!(self.remote_allowed_hosts),
            "shell_integration" => self.shell_integration.into(),
            "claude_auto_redraw" => self.claude_auto_redraw.into(),
            "prompt_clear_message" => self.prompt_clear_message.clone().into(),
            "claude_auto_yes" => self.claude_auto_yes.into(),
            "claude_edit_exact" => self.claude_edit_exact.into(),
            "namesync_rules" => self
                .namesync_rules
                .iter()
                .map(|r| {
                    json!({"host": r.host, "os": r.os, "path": r.path, "keyword": r.keyword})
                })
                .collect(),
            "ph_max_lines" => self.ph_max_lines.into(),
            "ime_show" => self.ime_show.into(),
            "ime_autoswitch" => self.ime_autoswitch.into(),
            "ime_autoswitch_mode" => self.ime_autoswitch_mode.into(),
            _ => return None,
        })
    }

    /// `opts.json` 에 적을 내용.
    pub fn to_json(&self) -> Value {
        let mut out = Map::new();
        if !self.migrated.is_empty() {
            out.insert(MIGRATED_KEY.into(), json!(self.migrated));
        }
        let mut po = self.carry.clone();
        for s in SPECS {
            if let Some(v) = self.get(s.key) {
                let place = if s.nested { &mut po } else { &mut out };
                place.insert(s.key.into(), v);
            }
        }
        out.insert("plugin_opts".into(), Value::Object(po));
        Value::Object(out)
    }

    // ── 고치기. true 면 저장한다 ─────────────────────────────────────────

    /// 참·거짓 옵션을 정하거나(None 이면) 뒤집고 새 값을 돌려준다. 그런 옵션이 없으면 None.
    pub fn set_flag(&mut self, key: &str, value: Option<bool>) -> Option<bool> {
        let slot = match key {
            "single_border" => &mut self.single_border,
            "win_mouse_motion" => &mut self.win_mouse_motion,
            "coalesce_repaints" => &mut self.coalesce_repaints,
            "nest_auto_attach" => &mut self.nest_auto_attach,
            "exit_empty" => &mut self.exit_empty,
            "exit_bang" => &mut self.exit_bang,
            "prompt_history_bar" => &mut self.prompt_history_bar,
            "namesync_auto" => &mut self.namesync_auto,
            "claude_restore" => &mut self.claude_restore,
            "shell_integration" => &mut self.shell_integration,
            "claude_auto_yes" => &mut self.claude_auto_yes,
            "claude_edit_exact" => &mut self.claude_edit_exact,
            "ime_show" => &mut self.ime_show,
            _ => return None,
        };
        *slot = value.unwrap_or(!*slot);
        Some(*slot)
    }

    /// null 이면 다음 규칙으로 돈다. 모르는 이름은 무시하지만 정본은 그때도 저장한다.
    pub fn set_window_size(&mut self, v: &Value) {
        if v.is_null() {
            self.window_size = self.window_size.next();
        } else if let Some(m) = WindowSize::parse(&strip(&py_str(v)).to_lowercase()) {
            self.window_size = m;
        }
    }

    pub fn set_vt_parser(&mut self, v: &Value) -> bool {
        let hit = v.as_str().and_then(|s| pick(VT_PARSERS, s));
        if let Some(name) = hit {
            self.vt_parser = name.into();
        }
        hit.is_some()
    }

    pub fn set_history_limit(&mut self, v: &Value) -> bool {
        let hit = history(v);
        self.history_limit = hit.unwrap_or(self.history_limit);
        hit.is_some()
    }

    /// null 이나 빈 글이면 다음 값으로 돈다.
    pub fn set_auto_redraw(&mut self, v: &Value) {
        self.claude_auto_redraw = if v.is_null() || v == "" {
            let at = REDRAW_MODES.iter().position(|m| *m == self.claude_auto_redraw).unwrap_or(0);
            REDRAW_MODES[(at + 1) % REDRAW_MODES.len()]
        } else {
            redraw_mode(v)
        };
    }

    pub fn set_prompt_clear_message(&mut self, msg: &str) -> bool {
        let msg = msg.trim_matches(is_space);
        if msg.is_empty() {
            return false;
        }
        self.prompt_clear_message = msg.into();
        true
    }

    /// null 이면 다음 줄 수로 돈다.
    pub fn set_ph_lines(&mut self, v: &Value) {
        self.ph_max_lines = if v.is_null() { self.ph_max_lines % PH_LINES + 1 } else { ph_lines(v) };
    }

    /// null 이면 끔과 켬을 오간다. 모르는 이름은 무시한다.
    pub fn set_autoswitch(&mut self, v: &Value) {
        self.ime_autoswitch = match v {
            Value::Null if self.ime_autoswitch == "off" => "on",
            Value::Null => "off",
            v => v.as_str().and_then(|s| pick(AUTOSWITCH_MODES, s)).unwrap_or(self.ime_autoswitch),
        };
    }
}
