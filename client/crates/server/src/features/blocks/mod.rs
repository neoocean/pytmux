//! 명령 블록(OSC 133·633·7)과 셸 통합. 정본 `pytmuxlib/blocks`.
//!
//! 블록은 서버가 만든다 — 두 클라가 각자 경계를 추정하면 서로 다른 블록을 본다. `caps` 에
//! `blocks` 를 광고한 클라만 `blocks` 메시지를 받는다. Claude 패널의 턴 블록은 여기가 아니라
//! `claude` 가 내고, 둘 다 걸리면 그쪽이 이긴다(정본 `featurecalls_io.pane_blocks` 의 차례).

pub mod launch;
pub mod segment;

use serde_json::{Value, json};

use super::ncd::pytext::truthy;
use segment::Segmenter;

/// 이 서버가 업스트림(페더레이션)에 붙을 때 광고할 능력.
pub const UPSTREAM_CAPS: [&str; 2] = ["blocks", "cwd"];

/// 블록이 패널 화면에서 읽는 것 전부.
pub trait Rows {
    /// **지금 보이는** 화면(대체 화면이면 그것)의 스크롤백 길이. 대체 화면은 0 이다.
    fn history_len(&self) -> i64;
    /// 그 화면의 커서 행(0 부터).
    fn cursor_y(&self) -> i64;
    /// **본** 화면의 스크롤백 길이(대체 화면 중에도).
    fn main_history_len(&self) -> i64;
}

/// 패널 하나의 블록 상태. 셸 통합이 없는 패널은 끝까지 비어 있다.
#[derive(Clone, Debug, Default)]
pub struct PaneBlocks {
    seg: Option<Segmenter>,
    dirty: bool,
    emptied: bool,
}

impl PaneBlocks {
    /// 코어가 처리하지 않은 OSC(타이틀 밖). 133·7·633 만 본다.
    pub fn osc(&mut self, code: &str, param: &str, screen: &dyn Rows) {
        if !matches!(code, "133" | "7" | "633") {
            return;
        }
        let row = screen.history_len() + screen.cursor_y();
        if self.seg.get_or_insert_with(Segmenter::default).on_osc(code, param, row) {
            self.dirty = true;
        }
    }

    /// 본 화면이 지워졌다(ED 2/3 · `history` = 스크롤백까지).
    ///
    /// ⚠ 부르기 전에 밀린 [`scrollback_dropped`](Self::scrollback_dropped) 를 먼저 흘린다(정본
    /// `Pane._sync_dropped_rows`) — [`osc`](Self::osc) 도 같다. 행의 원점이 그 사이에 내려왔다.
    pub fn erased(&mut self, screen: &dyn Rows, history: bool) {
        let top = screen.main_history_len();
        let changed = self
            .seg
            .as_mut()
            .is_some_and(|s| !s.blocks.is_empty() && s.on_erase(top, history));
        self.mark(changed);
    }

    /// 스크롤백 맨 위 `rows` 줄이 사라졌다(`clear-history` · 한도 회전).
    pub fn scrollback_dropped(&mut self, rows: i64) {
        let changed = self.seg.as_mut().is_some_and(|s| s.on_scrollback_dropped(rows));
        self.mark(changed);
    }

    fn mark(&mut self, changed: bool) {
        if changed {
            self.dirty = true;
            // 목록이 통째로 비었으면 빈 목록이 «가야» 클라가 옛 것을 비운다.
            self.emptied |= self.seg.as_ref().is_some_and(|s| s.blocks.is_empty());
        }
    }

    /// 와이어의 `blocks` 칸. 보낼 것이 없으면 `None`, 있던 목록이 빈 패널은 `[]`.
    pub fn wire(&self) -> Option<Value> {
        let seg = self.seg.as_ref()?;
        if seg.blocks.is_empty() {
            return self.emptied.then(|| json!([]));
        }
        Some(seg.to_wire())
    }

    /// 셸이 OSC 7 로 알려 준 작업 디렉터리(프로브 0).
    pub fn cwd(&self) -> Option<&str> {
        self.seg.as_ref()?.cwd.as_deref()
    }

    pub fn dirty(&self) -> bool {
        self.dirty
    }

    /// 표식을 읽고 내린다(정본 `pane_blocks_changed` 의 이쪽 절반).
    pub fn take_dirty(&mut self) -> bool {
        std::mem::take(&mut self.dirty)
    }
}

/// 서버 옵션 `shell_integration`(기본 켬 · `opts.json` 의 `plugin_opts` 밑).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Options {
    pub shell_integration: bool,
}

impl Options {
    /// `opts` = `opts.json` 전체.
    pub fn from_opts(opts: &Value) -> Self {
        Self { shell_integration: opts["plugin_opts"].get("shell_integration").is_none_or(truthy) }
    }

    /// `plugin_opts` 에 합칠 조각.
    pub fn serialize(self) -> Value {
        json!({"shell_integration": self.shell_integration})
    }

    /// status 에 합칠 조각 — **full 일 때만** 싣는다(없으면 클라가 직전 값을 지킨다).
    pub fn status(self, full: bool) -> Option<(&'static str, Value)> {
        full.then(|| ("shell_integration", self.shell_integration.into()))
    }

    /// CLI `shell-integration [on|off]`. 처리했으면 회신 글(부른 쪽이 옵션을 저장한다).
    pub fn control(&mut self, cmd: &str, args: &[String]) -> Option<&'static str> {
        if cmd != "shell-integration" {
            return None;
        }
        let has = |w: &str| args.iter().any(|a| a == w);
        self.shell_integration = has("on") || (!has("off") && !self.shell_integration);
        Some(if self.shell_integration { "on" } else { "off" })
    }

    /// 클라 명령 `set_shell_integration{value}`. 값이 없으면 반전. 참이면 옵션을 저장하고
    /// status 를 **모든 클라에** 낸다(정본의 `"broadcast"`).
    pub fn command(&mut self, action: &str, msg: &Value) -> bool {
        if action != "set_shell_integration" {
            return false;
        }
        self.shell_integration = match &msg["value"] {
            Value::Null => !self.shell_integration,
            v => truthy(v),
        };
        true
    }
}
