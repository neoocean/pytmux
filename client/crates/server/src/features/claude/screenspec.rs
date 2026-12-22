//! Claude 판의 선언형 스펙(정본 `screenspec.py`) — 클리어 큐 · 플랜/거부 · 권한 모드 · 원격 제어.
//!
//! 여기서는 자료만 짓는다. 어느 패널인지 찾고 [`Action`] 을 실행하는 것은 부르는 쪽 일이다.

use base::i18n::t;
use claude::{ItemKind, Transcript};
use serde_json::{Map, Value, json};

use super::pytext::{splitlines, strip};
use super::state::perm_modes;
use super::statusbadges::phrase;

/// 이 모듈이 여는 판.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Panel {
    ClearQueue,
    Detail,
    PermMode,
    RemoteControl,
}

impl Panel {
    /// 명령·클릭존 이름(별칭 포함) → 판. 모르는 이름은 `None`.
    pub fn by_name(name: &str) -> Option<Panel> {
        Some(match name {
            "prompt-clear-queue" | "pc-queue" => Panel::ClearQueue,
            "claude-detail" | "plan-detail" => Panel::Detail,
            "claude-perm-mode" => Panel::PermMode,
            "claude-remote-control" => Panel::RemoteControl,
            _ => return None,
        })
    }

    /// 와이어의 화면 `id`.
    pub fn id(self) -> &'static str {
        match self {
            Panel::ClearQueue => "pc-queue",
            Panel::Detail => "claude-detail",
            Panel::PermMode => "claude-perm-mode",
            Panel::RemoteControl => "claude-remote-control",
        }
    }
}

/// 판 안에서 누른 것이 뜻하는 일.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Action {
    /// 판만 닫는다.
    Close(Panel),
    /// 큐를 비우고 [`clear_queue`] 를 `row` 를 고른 채 다시 낸다.
    ClearQueue { row: usize },
    /// 권한 모드 목표를 세우고 판을 닫는다. 고른 것이 없으면(`None`) 닫기만 한다.
    /// `pane` 이 `None` 이면 활성 패널이다.
    SetPermMode { pane: Option<i64>, target: Option<String> },
    /// `/rc` 를 치고 판을 닫는다.
    ToggleRemote { pane: Option<i64> },
}

/// 와이어로 온 패널 id. 글자로도 온다 — 못 읽으면 `None`(활성 패널).
pub fn pane_id(v: Option<&Value>) -> Option<i64> {
    match v? {
        Value::String(s) => strip(s).parse().ok(),
        Value::Number(n) => n.as_i64().or_else(|| n.as_f64().map(|f| f as i64)),
        Value::Bool(b) => Some(i64::from(*b)),
        _ => None,
    }
}

fn spec(panel: Panel, kind: &str, title: &str, hint: &str) -> Value {
    json!({
        "t": "plugin_screen", "id": panel.id(), "kind": kind, "title": title, "hint": hint,
        "scroll_hint": "", "head": "", "tabs": [], "rows": [], "text": "", "note": "",
        "selected": 0, "keys": {}, "i18n": {},
    })
}

/// 판을 닫으라는 메시지.
pub fn close(panel: Panel) -> Value {
    json!({"t": "plugin_screen_close", "id": panel.id()})
}

/// 프롬프트 단위 클리어 큐.
pub fn clear_queue<S: AsRef<str>>(queue: &[S], selected: usize) -> Value {
    let rows: Vec<Value> = queue
        .iter()
        .enumerate()
        .map(|(i, cmd)| json!({"key": i.to_string(), "label": format!("{}. {}", i + 1, cmd.as_ref()), "cols": []}))
        .collect();
    let mut out = spec(Panel::ClearQueue, "list", t("프롬프트 단위 클리어 큐"), t("c 비우기 · Esc 닫기"));
    if rows.is_empty() {
        out["note"] = json!(t("(큐가 비어 있습니다 — `:prompt-clear-queue <명령>` 으로 쌓습니다)"));
    }
    out["rows"] = json!(rows);
    out["keys"] = json!({"c": "clear"});
    out["selected"] = json!(selected);
    out
}

/// 마지막 플랜 전문과 마지막 거부 사유. `transcript` 는 세션 기록의 꼬리(JSONL)다.
pub fn detail(transcript: &str) -> Value {
    let body = detail_lines(transcript).join("\n");
    let mut out = spec(Panel::Detail, "text", t("플랜 · 거부"), t("↑↓ 스크롤 · Esc 닫기"));
    if body.is_empty() {
        out["note"] = json!(t("보여 줄 플랜도 거부도 없다"));
    }
    out["text"] = json!(body);
    out
}

/// [`detail`] 의 본문 줄(정본 `detail.detail_lines` 의 글). 정본이 이 글은 언제나 한국어로 낸다.
pub fn detail_lines(transcript: &str) -> Vec<String> {
    base::i18n::with_locale("ko", || korean_detail_lines(transcript))
}

fn korean_detail_lines(transcript: &str) -> Vec<String> {
    let items = Transcript::parse(transcript);
    let mut out = Vec::new();
    if let Some(plan) = items.last_plan() {
        out.push(base::i18n::tf("플랜 [{state}]", &[("state", plan.badge())]));
        match &plan.detail {
            Some(body) => out.extend(splitlines(body).iter().map(|ln| format!("  {ln}"))),
            None => out.push(format!("  {}", plan.title)),
        }
    }
    if let Some(denied) = items.last_denied() {
        if !out.is_empty() {
            out.push(String::new());
        }
        out.push(t("막힌 호출").to_owned());
        let name = if matches!(denied.kind, ItemKind::Plan { .. }) { "" } else { denied.name().unwrap_or("") };
        out.push(format!("  {} {name} {}", denied.badge(), denied.title));
        if let Some(why) = denied.detail.as_deref().filter(|d| !d.is_empty()) {
            out.push(format!("  {}", base::i18n::tf("사유: {reason}", &[("reason", why)])));
        }
    }
    out
}

fn perm_label(key: &str) -> &'static str {
    match key {
        "pscreen.perm_auto" => "auto — 모든 동작 자동 수락, 안전검사 (⏵⏵ auto mode)",
        "pscreen.perm_accept" => "accept — 편집·기본 FS 만 자동 수락 (⏵⏵ accept edits)",
        "pscreen.perm_default" => "default — 매번 확인 (일반 모드)",
        "pscreen.perm_plan" => "plan — 플랜 모드 (계획만, 실행 안 함)",
        _ => "bypass — 권한 우회, 확인 없음 ⚠️ (Bypass Permission Mode)",
    }
}

/// 권한 모드 고르기. `bypass_available` 이 아니면 `bypass` 줄은 안 보인다.
pub fn perm_mode(current: Option<&str>, bypass_available: bool) -> Value {
    let rows: Vec<Value> = perm_modes(current, bypass_available)
        .into_iter()
        .map(|(key, label)| {
            // 줄의 글도 «말» 이라 번역 재료를 함께 싣는다.
            let (text, carried) = phrase(perm_label(label), &[]);
            let cols: Vec<&str> = if current == Some(key) { vec![t("  ◀ 현재")] } else { vec![] };
            json!({"key": key, "label": text, "i18n": {"label": carried}, "cols": cols})
        })
        .collect();
    let now = current.filter(|c| !c.is_empty()).unwrap_or("?");
    let (title, carried) = phrase("권한모드 선택 (현재: {current})", &[("current", now)]);
    let mut out = spec(Panel::PermMode, "list", &title, t("↑↓ 이동 · Enter 적용 · Esc 닫기"));
    out["rows"] = json!(rows);
    out["keys"] = json!({"enter": "apply"});
    out["i18n"] = json!({"title": carried});
    out
}

const RC_BODY: &str = "이 패널의 Claude Code 가 데스크탑 앱 '원격 제어'로 연결돼 있습니다.\n\
(패널 화면의 'Remote Control active' 표시)\n\n\
• 원격 제어는 Claude Code CLI 의 '/rc' 명령으로 켜고 끕니다.\n\
\u{20} → 이 화면에서 [r] 키로 바로 토글합니다(해당 패널에 /rc 주입).\n\
• 원격 제어로 입력된 프롬프트도 상단 프롬프트 헤더에 반영됩니다.\n\n\
[r] 원격 제어 토글(/rc)   ·   닫기: Esc 또는 바깥 클릭.";

/// 원격 제어 설명과 토글.
pub fn remote_control() -> Value {
    let mut out = spec(
        Panel::RemoteControl,
        "text",
        t("원격 제어(Remote Control)"),
        t("r 원격 제어 토글(/rc) · Esc 닫기"),
    );
    out["text"] = json!(t(RC_BODY));
    out["keys"] = json!({"r": "toggle"});
    out["scroll_hint"] = json!(t("↑↓ 스크롤"));
    out
}

/// 판 안에서 누른 것(`plugin_action`)을 푼다. 내 판이 아니거나 모르는 동작이면 `None`.
///
/// `state` 는 판을 열 때 적어 둔 것이다(`claude_perm_pane` · `claude_rc_pane`) — 동작 메시지에는
/// 패널 칸이 없어, 이것이 없으면 활성 패널로 간다.
pub fn action(req: &Value, state: &Map<String, Value>) -> Option<Action> {
    let panel = Panel::by_name(req.get("id")?.as_str()?).filter(|p| *p != Panel::Detail && req["id"] == p.id())?;
    let doing = req.get("do").and_then(Value::as_str).unwrap_or_default();
    match (panel, doing) {
        (_, "close") => Some(Action::Close(panel)),
        (Panel::ClearQueue, "clear") => {
            let row = req.get("row").and_then(Value::as_i64).unwrap_or(0);
            Some(Action::ClearQueue { row: usize::try_from(row).unwrap_or(0) })
        }
        (Panel::PermMode, "apply") => {
            let target = strip(req.get("input").and_then(Value::as_str).unwrap_or_default());
            Some(Action::SetPermMode {
                pane: pane_id(state.get("claude_perm_pane")),
                target: (!target.is_empty()).then(|| target.to_owned()),
            })
        }
        (Panel::RemoteControl, "toggle") => {
            Some(Action::ToggleRemote { pane: pane_id(state.get("claude_rc_pane")) })
        }
        _ => None,
    }
}