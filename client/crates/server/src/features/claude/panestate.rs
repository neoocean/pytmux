//! 패널마다 드는 Claude 상태와 그 직렬화(정본 `panestate.py`).
//!
//! 재시작(re-exec) 때 넘기는 것은 [`ClaudePane::to_saved`] 의 여섯 칸뿐이다 — 나머지는 화면을 다시
//! 보면 채워진다. 칸 이름은 파이썬 서버가 읽고 쓰는 저장 형식이라 그대로 둔다.

use std::collections::BTreeSet;

use serde_json::{Value, json};

use super::state::State;

/// 프롬프트 단위 클리어의 단계.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ClearPhase {
    Doc,
    Clear,
}

/// Claude 거동 필드. 칸의 뜻은 정본 `init_pane` 주석과 같다(이름은 앞의 `_` 만 뗐다).
#[derive(Debug, Clone, PartialEq)]
pub struct ClaudePane {
    pub claude: Option<State>,
    /// 마지막 턴이 esc 로 중단된 채인가(`claude` 는 그대로 idle 이다).
    pub interrupted: bool,
    pub usage: Option<String>,
    pub model: Option<String>,
    /// 새 모델 값이 이어서 보인 횟수 — 확정 전 후보.
    pub model_cand: Option<String>,
    pub model_cand_n: u32,
    pub session_id: i64,
    pub swap_peak: i64,
    /// 지금 치는 줄(프롬프트 추적).
    pub inbuf: String,
    pub last_prompt: String,
    /// 처리 중에 쳐서 큐에 든 프롬프트.
    pub pending_prompts: Vec<String>,
    pub prompt_clear_mode: bool,
    pub clear_phase: Option<ClearPhase>,
    pub cam_tries: u32,
    pub cam_last: Option<String>,
    pub cam_seen: BTreeSet<String>,
    pub perm_mode: Option<String>,
    pub perm_target: Option<String>,
    /// footer 자리에서 본 마지막 권한 모드 — 자동 «예» 의 관문이다.
    pub perm_seen: Option<String>,
    pub bypass_seen: bool,
    pub turn_open: bool,
    pub was_busy: bool,
    pub idle_frames: u32,
    pub auto_redraw_ts: f64,
    pub busy_exit_miss: u32,
    pub warn: Option<String>,
    pub warn_kind: Option<String>,
    pub warn_n: Option<i64>,
    pub fmt_unknown: bool,
    pub fmt_first_mono: Option<f64>,
    pub fmt_logged: bool,
    pub fmt_check_mono: f64,
    pub managed_ok_active: bool,
    pub auto_yes_active: bool,
    pub welcome_seen: bool,
    /// 한 프레임 깜빡임에 안 흔들리는 Claude 존재 신호.
    pub hdr_claude: bool,
    pub hdr_claude_miss: u32,
    /// 마지막으로 읽은 출력 판. 아직이면 `None`(정본의 -1).
    pub scan_seq: Option<u64>,
    pub cc_titled: Option<String>,
}

impl Default for ClaudePane {
    fn default() -> Self {
        ClaudePane {
            claude: None,
            interrupted: false,
            usage: None,
            model: None,
            model_cand: None,
            model_cand_n: 0,
            session_id: 0,
            swap_peak: 0,
            inbuf: String::new(),
            last_prompt: String::new(),
            pending_prompts: Vec::new(),
            prompt_clear_mode: false,
            clear_phase: None,
            cam_tries: 0,
            cam_last: None,
            cam_seen: BTreeSet::new(),
            perm_mode: None,
            perm_target: None,
            perm_seen: None,
            bypass_seen: false,
            turn_open: false,
            was_busy: false,
            idle_frames: 0,
            auto_redraw_ts: 0.0,
            busy_exit_miss: 0,
            warn: None,
            warn_kind: None,
            warn_n: None,
            fmt_unknown: false,
            fmt_first_mono: None,
            fmt_logged: false,
            fmt_check_mono: 0.0,
            managed_ok_active: false,
            auto_yes_active: false,
            welcome_seen: false,
            hdr_claude: false,
            hdr_claude_miss: 0,
            scan_seq: None,
            cc_titled: None,
        }
    }
}

impl ClaudePane {
    /// 새 셸이 떴다 — 정본 `reset_pane` 이 되돌리는 칸만 되돌린다(나머지는 남는다).
    pub fn reset(&mut self) {
        *self = ClaudePane {
            session_id: 0,
            swap_peak: 0,
            clear_phase: None,
            cam_tries: 0,
            cam_last: None,
            cam_seen: BTreeSet::new(),
            perm_mode: None,
            perm_seen: None,
            perm_target: None,
            turn_open: false,
            was_busy: false,
            idle_frames: 0,
            busy_exit_miss: 0,
            hdr_claude: false,
            hdr_claude_miss: 0,
            cc_titled: None,
            ..std::mem::take(self)
        };
    }

    /// 재시작 상태의 `plugin_state` 값.
    pub fn to_saved(&self) -> Value {
        json!({
            "_claude": self.claude.map(State::as_str),
            "_claude_usage": self.usage,
            "last_prompt": self.last_prompt,
            "_claude_session_id": self.session_id,
            "prompt_clear_mode": self.prompt_clear_mode,
            "pending_prompts": self.pending_prompts,
        })
    }

    /// 저장된 칸을 덮는다. 없는 칸 · 모르는 칸 · 형이 다른 칸은 그대로 둔다.
    pub fn restore(&mut self, saved: &Value) {
        let text = |v: &Value| v.as_str().map(str::to_owned);
        if let Some(v) = saved.get("_claude") {
            self.claude = v.as_str().and_then(State::parse);
        }
        if let Some(v) = saved.get("_claude_usage") {
            self.usage = text(v);
        }
        if let Some(v) = saved.get("last_prompt").and_then(text) {
            self.last_prompt = v;
        }
        if let Some(v) = saved.get("_claude_session_id").and_then(Value::as_i64) {
            self.session_id = v;
        }
        if let Some(v) = saved.get("prompt_clear_mode").and_then(Value::as_bool) {
            self.prompt_clear_mode = v;
        }
        if let Some(v) = saved.get("pending_prompts").and_then(Value::as_array) {
            self.pending_prompts = v.iter().filter_map(text).collect();
        }
    }
}