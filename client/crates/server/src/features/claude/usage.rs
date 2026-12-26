//! 화면 글 → 컨텍스트 · 토큰 · 모델 · 계정 · 리셋 시각(정본 `claude.py` 의 같은 부분).

use std::sync::OnceLock;

use chrono::{Datelike, Duration, Local, LocalResult, NaiveDate, NaiveDateTime, TimeZone};

use super::rx::{chars, rx, Rx};

rx!(ctx_used, r"(\d{1,3})\s*%\s*context\s+used", "i");
rx!(ctx_left, r"context\s+(?:low|left|remaining)[^0-9%]*?(\d{1,3})\s*%", "i");
rx!(ctx_until, r"(\d{1,3})\s*%\s*(?:remaining|until\s+auto[- ]?compact)", "i");
rx!(ctx_auto, r"auto[- ]?compact[^0-9%]*?(\d{1,3})\s*%", "i");
rx!(ctx_badge, r"(\d{1,9}\s*[kKmM])\s*context\b", "i");
rx!(tok, r"([\d][\d.,]{0,19}\s?[kKmM]?)\s*tokens?\b", "i");
rx!(arrow_tok, r"[↑↓]\s*(\d[\d.,]{0,19})\s*([kKmM]?)\s*tokens?", "i");
rx!(category_after, r"\s{0,4}only\b", "i");
rx!(badge_after, r"[\s\S]{0,24}?(?:context\)|/model)", "i");
rx!(
    model_before,
    r"(?:(?:\(currently|currently using|set model to)[ \t]{0,20}|(?<![\w])model:[ \t]{2,20})(?:claude-)?$",
    "i"
);
rx!(
    banner_after,
    r"[ \t]{0,20}·[ \t]{0,4}Claude[ \t]{1,4}(?:Max|Pro|Team|Enterprise|Free)\b",
    "i"
);
rx!(
    acct_org,
    r"([A-Za-z0-9._%+\-]{1,64})@([A-Za-z0-9.\-]{1,255}\.[A-Za-z]{2,24})['’]s\s+Organization",
    "i"
);
rx!(
    acct_label,
    r"(?:account|logged\s+in(?:\s+as)?|signed\s+in(?:\s+as)?|login|e-?mail)\s*[:·\-]?\s+([A-Za-z0-9._%+\-]{1,64})@([A-Za-z0-9.\-]{1,255}\.[A-Za-z]{2,24})",
    "i"
);
rx!(
    reset_md,
    r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+(\d{1,2})(?:\s+at\s+(\d{1,2})(?::(\d{2}))?\s*([ap]m)?)?",
    "i"
);
rx!(reset_12, r"(\d{1,2})(?::(\d{2}))?\s*([ap]m)", "i");
rx!(reset_24, r"\b([01]?\d|2[0-3]):([0-5]\d)\b");

/// 맨 처음 맞는 잔량 패턴의 값(정본 `_CTX_PCT_RES` 순서).
fn left_pct(src: &[char]) -> Option<i64> {
    [ctx_left(), ctx_until(), ctx_auto()].iter().find_map(|rx| number(rx, src))
}

fn number(rx: &Rx, src: &[char]) -> Option<i64> {
    rx.search(src)?.text(1, src)?.parse().ok()
}

/// 표시용 사용량 글: `ctx:NN%[/1M]` · `NNk tok[ 1M]` · `1M ctx`. 못 찾으면 `None`.
///
/// 화살표가 붙은 `↑ 1.9k tokens` 는 이번 응답의 진행 수라 뺀다.
pub fn usage(text: &str) -> Option<String> {
    let src = chars(text);
    let badge = ctx_badge()
        .search(&src)
        .and_then(|m| m.text(1, &src))
        .map(|b| b.replace(' ', "").to_uppercase());
    let ctx = number(ctx_used(), &src).or_else(|| left_pct(&src).map(|left| 100 - left));
    if let Some(used) = ctx {
        let used = used.clamp(0, 100);
        return Some(match &badge {
            Some(b) => format!("ctx:{used}%/{b}"),
            None => format!("ctx:{used}%"),
        });
    }
    for m in tok().find_all(&src) {
        if src[m.start().saturating_sub(4)..m.start()].iter().any(|c| matches!(c, '↑' | '↓')) {
            continue;
        }
        let n = m.text(1, &src).unwrap_or_default().replace(' ', "");
        // 단위 없는 작은 수는 본문에 섞인 잡음이다.
        if !n.ends_with(['k', 'K', 'm', 'M', 'b', 'B']) {
            continue;
        }
        return Some(match &badge {
            Some(b) => format!("{n} tok {b}"),
            None => format!("{n} tok"),
        });
    }
    badge.map(|b| format!("{b} ctx"))
}

/// 지금 응답의 진행 토큰 수(`↑/↓ N tokens` 의 합). 경계 판정에만 쓴다 — 세지 않는다.
pub fn running_tokens(text: &str) -> Option<i64> {
    let src = chars(text);
    let mut total: Option<i64> = None;
    for m in arrow_tok().find_all(&src) {
        let digits = m.text(1, &src).unwrap_or_default().replace(',', "");
        let Ok(v) = digits.parse::<f64>() else { continue };
        let mul = match m.text(2, &src).unwrap_or_default().to_lowercase().as_str() {
            "k" => 1_000.0,
            "m" => 1_000_000.0,
            _ => 1.0,
        };
        total = Some(total.unwrap_or(0).saturating_add((v * mul).round_ties_even() as i64));
    }
    total
}

/// 컨텍스트 **잔량** %(작을수록 꽉 참). 못 찾으면 `None` — 0 으로 읽지 않는다.
pub fn context_pct(text: &str) -> Option<i64> {
    let src = chars(text);
    let v = match number(ctx_used(), &src) {
        Some(used) => 100 - used,
        None => left_pct(&src)?,
    };
    (0..=100).contains(&v).then_some(v)
}

/// 모델 이름 정규식을 짓는다. `extra` 는 `PYTMUX_CLAUDE_MODEL_FAMILIES`(쉼표로 나눈 계열)다.
pub fn build_model_rx(extra: &str) -> Rx {
    let escape = |f: &str| {
        f.chars()
            .flat_map(|c| (c.is_ascii() && !super::rx::is_word(c)).then_some('\\').into_iter().chain([c]))
            .collect::<String>()
    };
    let families: Vec<String> = ["Opus", "Sonnet", "Haiku", "Fable"]
        .into_iter()
        .chain(extra.split(',').map(super::pytext::strip).filter(|f| !f.is_empty()))
        .map(escape)
        .collect();
    Rx::fixed(
        &format!(r"\b({})\b[\s-]*([0-9]{{1,2}}(?:[.\-][0-9]{{1,2}})*)?(?![0-9])", families.join("|")),
        "i",
    )
}

/// 정본은 모듈을 읽을 때 환경변수를 한 번 본다 — 여기서는 처음 쓸 때 한 번이다.
fn model_rx() -> &'static Rx {
    static CELL: OnceLock<Rx> = OnceLock::new();
    CELL.get_or_init(|| build_model_rx(&std::env::var("PYTMUX_CLAUDE_MODEL_FAMILIES").unwrap_or_default()))
}

fn model_with(rx: &Rx, text: &str, badge_only: bool) -> Option<String> {
    let src = chars(text);
    let hit = rx.find_all(&src).into_iter().rfind(|m| {
        // `… (Sonnet only)` 는 한도 분류 이름이지 지금 모델이 아니다.
        category_after().match_at(&src, m.end()).is_none()
            && (!badge_only
                || badge_after().match_at(&src, m.end()).is_some()
                || banner_after().match_at(&src, m.end()).is_some()
                || model_before().search(&src[m.start().saturating_sub(32)..m.start()]).is_some())
    })?;
    let family = hit.text(1, &src)?.to_lowercase();
    Some(match hit.text(2, &src) {
        Some(ver) => format!("{family}-{}", ver.replace('-', ".")),
        None => family,
    })
}

/// 화면에서 마지막으로 보이는 모델 이름(`opus-4.8`). 본문 언급도 잡는다.
pub fn model(text: &str) -> Option<String> {
    model_with(model_rx(), text, false)
}

/// 기록의 `message.model`(API 모델 id) → 상태줄 표기(정본 `claude_model_from_id` · pytmux-1107).
/// `claude-fable-5-2` → `fable-5.2`. 꼬리의 날짜(`-20250929`)와 표식(`[1m]`)은 이름이 아니라서 뗀다.
pub fn model_from_id(id: &str) -> Option<String> {
    if !id.starts_with("claude-") {
        return None;
    }
    let mut name: Vec<char> = id.chars().take(64).collect();
    loop {
        let n = name.len();
        let dated = n > 9 && name[n - 9] == '-' && name[n - 8..].iter().all(char::is_ascii_digit);
        let open = name.iter().rposition(|c| *c == '[');
        let tagged = name.last() == Some(&']')
            && open.is_some_and(|i| n - i - 2 <= 16 && !name[i + 1..n - 1].contains(&']'));
        match (dated, tagged, open) {
            (true, ..) => name.truncate(n - 9),
            (_, true, Some(i)) => name.truncate(i),
            _ => break,
        }
    }
    model(&name.into_iter().collect::<String>())
}

/// 컨텍스트에 실린 토큰 수 → `ctx:184k` · `ctx:1.2M`(정본 `ctx_tokens_text`). 0 이면 `None`.
/// 퍼센트가 아니다 — 창 크기는 기록에 없다.
pub fn ctx_tokens_text(tokens: u64) -> Option<String> {
    match tokens {
        0 => None,
        t if t >= 999_500 => {
            let tenths = (t + 50_000) / 100_000;
            Some(format!("ctx:{}.{}M", tenths / 10, tenths % 10))
        }
        t => Some(format!("ctx:{}k", ((t + 500) / 1000).max(1))),
    }
}

/// 화면이 **지금 모델이라고 밝힌** 자리의 이름만. 라이브 화면을 읽을 때 쓴다.
pub fn model_badge(text: &str) -> Option<String> {
    model_with(model_rx(), text, true)
}

/// 계열을 더한 판정(시험용 입구 — [`build_model_rx`]).
pub fn model_in(rx: &Rx, text: &str, badge_only: bool) -> Option<String> {
    model_with(rx, text, badge_only)
}

/// 화면에서 읽은 계정.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Account {
    /// 전체 이메일 — 상태줄 표시에만 쓴다.
    pub full: String,
    /// 로컬 앞 두 글자만 남긴 별칭 — 로그·훅에는 이것만 싣는다.
    pub alias: String,
}

/// 이메일 별칭: 로컬이 세 글자 이상이면 앞 두 글자 + `…`.
pub fn alias_email(local: &str, domain: &str) -> String {
    format!("{}@{domain}", super::pytext::clip(local, 2))
}

fn is_reserved_domain(domain: &str) -> bool {
    let d = domain.to_lowercase();
    matches!(d.as_str(), "example.com" | "example.net" | "example.org" | "example.edu")
        || matches!(d.rsplit('.').next(), Some("example" | "invalid" | "localhost" | "test"))
}

/// Claude 가 직접 그린 계정 표시에서만 읽는다. 본문의 아무 이메일은 계정이 아니다.
pub fn account(text: &str) -> Option<Account> {
    if !text.contains('@') {
        return None;
    }
    let src = chars(text);
    let make = |m: &super::rx::Caps| {
        let (local, domain) = (m.text(1, &src)?, m.text(2, &src)?);
        (!is_reserved_domain(&domain))
            .then(|| Account { alias: alias_email(&local, &domain), full: format!("{local}@{domain}") })
    };
    if let Some(found) = acct_org().search(&src).as_ref().and_then(make) {
        return Some(found);
    }
    acct_label()
        .find_all(&src)
        .iter()
        .filter(|m| src.get(m.end()) != Some(&':')) // git@host:path
        .find_map(make)
}

const MONTHS: [&str; 12] =
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"];

fn hour24(hour: u32, ap: &str) -> u32 {
    match ap.to_lowercase().as_str() {
        "pm" if hour != 12 => hour + 12,
        "am" if hour == 12 => 0,
        _ => hour,
    }
}

/// `/usage` 리셋 표기를 현지 시각으로 푼다. 시각만 있으면 `now` 다음의 그 시각이다.
pub fn parse_reset(reset: &str, now: NaiveDateTime) -> Option<NaiveDateTime> {
    let src = chars(reset);
    let num = |m: &super::rx::Caps, g: usize| m.text(g, &src).and_then(|s| s.parse::<u32>().ok());
    if let Some(m) = reset_md().search(&src) {
        let name = m.text(1, &src)?.to_lowercase();
        let month = MONTHS.iter().position(|n| *n == name)? as u32 + 1;
        let day = num(&m, 2)?;
        let (hour, minute) = match num(&m, 3) {
            Some(h) => (hour24(h, &m.text(5, &src).unwrap_or_default()), num(&m, 4).unwrap_or(0)),
            None => (0, 0),
        };
        let at = |year| NaiveDate::from_ymd_opt(year, month, day)?.and_hms_opt(hour, minute, 0);
        let target = at(now.year())?;
        // 한참 지난 월일은 내년 것이다(12월 말의 `Jan 2`).
        return if (now - target).num_days() > 200 { at(now.year() + 1) } else { Some(target) };
    }
    let (hour, minute) = if let Some(m) = reset_12().search(&src) {
        (hour24(num(&m, 1)?, &m.text(3, &src)?), num(&m, 2).unwrap_or(0))
    } else {
        let m = reset_24().search(&src)?;
        (num(&m, 1)?, num(&m, 2)?)
    };
    let target = now.date().and_hms_opt(hour, minute, 0)?;
    if target > now { Some(target) } else { target.checked_add_signed(Duration::days(1)) }
}

/// [`parse_reset`] 를 이 머신의 시간대로 epoch 초로 바꾼 것.
pub fn parse_reset_ts(reset: &str, now: NaiveDateTime) -> Option<f64> {
    let t = parse_reset(reset, now)?;
    let secs = match Local.from_local_datetime(&t) {
        LocalResult::Single(v) | LocalResult::Ambiguous(v, _) => v.timestamp(),
        // 서머타임으로 없는 시각 — 파이썬은 건너뛰기 전 시차로 센다.
        LocalResult::None => Local.from_local_datetime(&(t - Duration::hours(1))).earliest()?.timestamp() + 3600,
    };
    Some(secs as f64)
}