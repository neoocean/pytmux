//! 기능 명령의 이름 → action 과 인자.
//! 정본 `claude/cmdmap.py`·`claude/prompthistory/cmdmap.py`·`ime/cmdmap.py`.

use serde_json::{Map, Value, json};

use super::args::{int_text, onoff, strip};
use super::options::AUTOSWITCH_MODES;

/// 은퇴한 기능이 답하는 안내 하나 — i18n 열쇠와 두 언어의 글. 정본 `claude/cmdmap.py` 의 은퇴 표.
#[derive(Debug, PartialEq, Eq)]
pub struct Retired {
    pub key: &'static str,
    pub ko: &'static str,
    pub en: &'static str,
}

/// 출력 캡처(REC)·replay(pytmux-930).
pub const RETIRED_REC: Retired = Retired {
    key: "ccmsg.retired_rec",
    ko: base::cmdline::RETIRED_REC_NOTICE,
    en: "Output capture (REC) and replay have been retired. \
         Pane output is no longer recorded to files.",
};

/// Mdir III 풍 파일 관리자 `mdir`(pytmux-1057).
pub const RETIRED_MDIR: Retired = Retired {
    key: "ccmsg.retired_mdir",
    ko: base::cmdline::RETIRED_MDIR_NOTICE,
    en: "The file manager (mdir) has been retired. Open the directory tree with ncd.",
};

/// 디렉토리별 이름 동기화 `namesync`(pytmux-1056).
pub const RETIRED_NAMESYNC: Retired = Retired {
    key: "ccmsg.retired_namesync",
    ko: base::cmdline::RETIRED_NAMESYNC_NOTICE,
    en: "Per-directory name sync (namesync) has been retired. Tab, pane and Claude session names \
         are no longer changed automatically (your saved rules were not deleted).",
};

/// 은퇴한 파일 관리자의 화면 id(판 · 압축 보기 · 덮어쓰기 물음). 정본 `cmdmap.RETIRED_MDIR_SCREENS`.
pub const RETIRED_MDIR_SCREENS: [&str; 3] = ["mdir", "mdir-arc", "mdir-ow"];

/// 은퇴한 파일 관리자의 요청 action(옛 정본 클라가 보낸다). 정본 `cmdmap.RETIRED_MDIR_REQUESTS`.
pub const RETIRED_MDIR_REQUESTS: [&str; 4] =
    ["request_mdir_list", "request_mdir_op", "request_mdir_view", "request_mdir_arc"];

/// 은퇴한 규칙 편집기의 화면 id(규칙 표 · 규칙 하나의 폼/물음). 정본 `cmdmap.RETIRED_NAMESYNC_SCREENS`.
pub const RETIRED_NAMESYNC_SCREENS: [&str; 2] = ["namesync", "namesync-form"];

/// 은퇴한 이름 동기화의 요청 action(옛 클라의 편집기 · 설정 판 토글). 정본
/// `cmdmap.RETIRED_NAMESYNC_REQUESTS`. 실려 온 규칙·값은 읽지 않는다.
pub const RETIRED_NAMESYNC_REQUESTS: [&str; 3] = ["namesync_get", "namesync_set", "set_namesync_auto"];

/// 은퇴한 명령 이름이면 그 이름이 답할 안내. 정본 `cmdmap.retired`.
pub fn retired(name: &str) -> Option<&'static Retired> {
    let name = strip(name).to_lowercase();
    if base::cmdline::RETIRED_REC_COMMANDS.contains(&name.as_str()) {
        Some(&RETIRED_REC)
    } else if base::cmdline::RETIRED_MDIR_COMMANDS.contains(&name.as_str()) {
        Some(&RETIRED_MDIR)
    } else if base::cmdline::RETIRED_NAMESYNC_COMMANDS.contains(&name.as_str()) {
        Some(&RETIRED_NAMESYNC)
    } else {
        None
    }
}

pub fn is_retired(name: &str) -> bool {
    retired(name).is_some()
}

/// 은퇴한 기능의 화면 id 면 그 안내. 정본 `cmdmap.retired_screen` — 와이어 값이라 글자 그대로 본다.
pub fn retired_screen(id: &str) -> Option<&'static Retired> {
    if RETIRED_MDIR_SCREENS.contains(&id) {
        Some(&RETIRED_MDIR)
    } else {
        RETIRED_NAMESYNC_SCREENS.contains(&id).then_some(&RETIRED_NAMESYNC)
    }
}

/// 은퇴한 기능의 요청 action 이면 그 안내. 정본 `cmdmap.retired_request`.
pub fn retired_request(action: &str) -> Option<&'static Retired> {
    if RETIRED_MDIR_REQUESTS.contains(&action) {
        Some(&RETIRED_MDIR)
    } else {
        RETIRED_NAMESYNC_REQUESTS.contains(&action).then_some(&RETIRED_NAMESYNC)
    }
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
