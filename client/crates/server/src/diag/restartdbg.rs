//! `<base>.restartdbg.jsonl` — 재시작 복원 진단. 정본 `serverpersist._write_restore_manifest`.
//!
//! 복원 직후와 다시 그린 뒤(0.6초)에 한 줄씩 남긴다. 두 줄의 비공백 행 수가 줄었으면 그 패널은
//! 복원한 화면이 다시 그리기에 지워진 것이다.

use serde_json::{Value, json};

use crate::ipc::EndpointPaths;

/// 남기는 줄 수.
pub const KEEP: usize = 80;
const SNIPPET: usize = 60;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum RestorePhase {
    Restored,
    PostRepaint,
}

impl RestorePhase {
    fn as_str(self) -> &'static str {
        match self {
            RestorePhase::Restored => "restored",
            RestorePhase::PostRepaint => "post_repaint",
        }
    }
}

/// 패널 하나의 지금 모습. 화면은 **주 화면**(alt 가 아닌 쪽)이다.
#[derive(Debug, Clone, Default)]
pub struct PaneSnapshot {
    pub pane: i64,
    pub alt: bool,
    pub rows: u16,
    pub cols: u16,
    /// `(x, y, 숨김)`.
    pub cursor: Option<(u16, u16, bool)>,
    /// 앱이 켠 마우스 추적 모드(0 이면 꺼짐).
    pub mouse: u16,
    pub mouse_sgr: bool,
    /// 화면 행의 글.
    pub display: Vec<String>,
}

impl PaneSnapshot {
    fn to_value(&self) -> Value {
        let nonblank = |r: &String| !r.trim().is_empty();
        let last = self.display.iter().rposition(nonblank);
        let count = self.display.iter().filter(|r| nonblank(r)).count();
        let snippet = |i: usize| -> String {
            let row = self.display.get(i).map_or("", String::as_str);
            row.chars().take(SNIPPET).collect()
        };
        json!({
            "pane": self.pane,
            "alt": self.alt,
            "rows": self.rows,
            "cols": self.cols,
            "cursor": self.cursor.map(|(x, y, hidden)| json!({"x": x, "y": y, "hidden": hidden})),
            "nonblank_rows": count,
            "last_nonblank": last.map_or(-1, |i| i as i64),
            "mouse": self.mouse,
            "mouse_sgr": self.mouse_sgr,
            "top": snippet(0),
            "bottom": last.map_or_else(String::new, snippet),
        })
    }
}

/// 한 줄의 값. `ts` 는 epoch 초다.
pub fn manifest_line(ts: f64, phase: RestorePhase, panes: &[PaneSnapshot]) -> Value {
    let rows: Vec<Value> = panes.iter().map(PaneSnapshot::to_value).collect();
    json!({"ts": ts, "phase": phase.as_str(), "panes": rows})
}

/// 옛 내용 뒤에 한 줄을 붙이고 마지막 [`KEEP`] 줄만 남긴다.
///
/// 정본은 `splitlines()` 로 갈라 글 속의 U+2028·U+0085 에서도 줄이 끊겨 그 줄의 JSON 이 깨진다. 여기는
/// 개행에서만 가른다(의도한 차이).
pub fn append_line(old: &str, line: &str) -> String {
    let mut lines: Vec<&str> = old.lines().collect();
    lines.push(line);
    let from = lines.len().saturating_sub(KEEP);
    let mut out = lines[from..].join("\n");
    out.push('\n');
    out
}

/// 한 줄을 적는다. 실패해도 복원을 막지 않는다.
pub fn write_restore_manifest(paths: &EndpointPaths, phase: RestorePhase, panes: &[PaneSnapshot]) {
    let path = paths.with_suffix(".restartdbg.jsonl");
    let ts = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map_or(0.0, |d| d.as_secs_f64());
    let old = std::fs::read(&path).unwrap_or_default();
    let line = manifest_line(ts, phase, panes).to_string();
    let body = append_line(&String::from_utf8_lossy(&old), &line);
    let _ = crate::ipc::publish::write_private_atomic(&path, body.as_bytes());
}
