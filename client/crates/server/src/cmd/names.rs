//! 기능 명령의 이름 → action 과 인자.
//! 정본 `claude/cmdmap.py`·`claude/prompthistory/cmdmap.py`·`ime/cmdmap.py`.

use serde_json::{Map, Value, json};

use super::args::{int_text, onoff, strip};
use super::options::AUTOSWITCH_MODES;

/// 은퇴한 REC 명령에 답하는 안내의 열쇠.
pub const RETIRED_KEY: &str = "ccmsg.retired_rec";
pub const RETIRED_EN: &str = "Output capture (REC) and replay have been retired. \
                              Pane output is no longer recorded to files.";

pub fn is_retired(name: &str) -> bool {
    let name = strip(name).to_lowercase();
    base::cmdline::RETIRED_REC_COMMANDS.contains(&name.as_str())
}

/// `claude-auto-redraw` 의 세 갈래. None 이면 다음 값으로 돈다.
pub fn redraw_arg(args: &[String]) -> Option<&'static str> {
    let words: Vec<&str> = args.iter().map(String::as_str).filter(|a| !a.is_empty()).collect();
    let s = words.join(" ").to_lowercase();
    if ["corrupt", "감지", "깨짐"].iter().any(|k| s.contains(k)) {
        return Some("corruption");
    }
    if s.contains("idle") || s.contains("완료") {
        return Some("idle");
    }
    onoff(args).map(|on| if on { "idle" } else { "off" })
}

/// 줄 수 인자. 부호를 뺀 나머지가 숫자인 첫 낱말이다.
fn lines_arg(args: &[String]) -> Option<i64> {
    let s = args.iter().map(|a| strip(a)).find(|s| {
        let d = s.trim_start_matches('-');
        !d.is_empty() && d.bytes().all(|b| b.is_ascii_digit())
    })?;
    int_text(s)
}

/// action 과 그 action 이 읽는 칸. None 이면 화면을 여는 이름이다.
pub fn to_action(name: &str, args: &[String]) -> Option<(&'static str, Map<String, Value>)> {
    let joined = || strip(&args.join(" ")).to_string();
    let (action, kw) = match name {
        "claude-usage" | "usage" | "refresh-usage" => ("refresh_usage", json!({})),
        "prompt-clear" | "prompt-clear-mode" => ("set_prompt_clear", json!({"value": onoff(args)})),
        "claude-auto-redraw" | "auto-redraw" => {
            ("set_claude_auto_redraw", json!({"value": redraw_arg(args)}))
        }
        "claude-auto-yes" | "auto-yes" => ("set_claude_auto_yes", json!({"value": onoff(args)})),
        "prompt-clear-message" => ("set_prompt_clear_message", json!({"msg": joined()})),
        "prompt-clear-queue" | "pc-queue" => {
            let first = args.first()?.to_lowercase();
            if matches!(first.as_str(), "-c" | "clear" | "--clear") {
                ("pc_queue_clear", json!({}))
            } else {
                ("pc_queue_add", json!({"cmd": joined()}))
            }
        }
        "prompt-history-lines" | "ph-lines" => ("set_ph_max_lines", json!({"n": lines_arg(args)})),
        "ime-indicator" | "ime" => ("set_ime_indicator", json!({"value": onoff(args)})),
        "ime-autoswitch-mode" => ("set_ime_autoswitch_mode", json!({"value": onoff(args)})),
        "ime-autoswitch" => {
            let mode = args
                .iter()
                .map(|a| strip(a).to_lowercase())
                .find(|w| AUTOSWITCH_MODES.contains(&w.as_str()));
            ("set_ime_autoswitch", json!({"value": mode}))
        }
        _ => return None,
    };
    match kw {
        Value::Object(kw) => Some((action, kw)),
        _ => None,
    }
}
