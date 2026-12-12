//! 교차구현 적합성 — 프롬프트 «통째 대체»(pytmux-854)가 **파이썬 정본과 바이트 하나까지 같은가**.
//!
//! 원천은 언어 중립 스펙 `pytmuxlib/spec/prompt_replace.json` 이다. 정본 `promptreplace.py` 는
//! 상수를 그 파일에서 읽고, 그 사례를 그대로 내는지는 정본 쪽 시험
//! (`tests/test_compose_prompt.py::test_prompt_replace_canon_equals_spec`)이 잰다. 이쪽은
//! `scripts/gen_prompt_replace_fixture.py` 가 옮긴 픽스처로 **우리**를 잰다 — 두 자가 같은
//! 사례를 물므로 정본 == 스펙 == 우리.
//!
//! 두 클라가 같은 프롬프트에 다른 바이트를 보내면 GUI 에서만 잔여가 남거나(줄 수 규칙이
//! 갈렸다) 거짓 경보가 뜬다(공백 무시 집합이 갈렸다) — 둘 다 라이브 전까지 안 보인다.

use std::time::Duration;

use proto::prompt_replace as pr;
use serde::Deserialize;

#[derive(Deserialize)]
struct Fixture {
    end: Vec<u8>,
    ctrl_u: u8,
    del: u8,
    ends_extra: usize,
    max_ends: usize,
    kills_per_line: usize,
    kills_extra: usize,
    max_kills: usize,
    verify_deadline_ms: u64,
    paste_placeholder: String,
    ws: String,
    clear_cases: Vec<ClearCase>,
    verdict_cases: Vec<VerdictCase>,
    exact: Exact,
    stage: Stage,
    empty_hint: Hint,
    stage_cases: Vec<StageCase>,
}

/// 단계 비우기(pytmux-861 결함 A).
#[derive(Deserialize)]
struct Stage {
    max_bytes: usize,
    settle_ms: u64,
}

/// 빈 칸 안내 글자(pytmux-861 결함 B).
#[derive(Deserialize)]
struct Hint {
    prefix: String,
    suffix: String,
}

#[derive(Deserialize)]
struct StageCase {
    old: String,
    stages_hex: Vec<String>,
}

/// 정확 채널(pytmux-857)의 와이어 낱말.
#[derive(Deserialize)]
struct Exact {
    action: String,
    msg: String,
    ops: Vec<String>,
    ok: String,
    changed: String,
    reasons: Vec<String>,
    guard_ms: u64,
}

#[derive(Deserialize)]
struct ClearCase {
    old: String,
    hex: String,
}

#[derive(Deserialize)]
struct VerdictCase {
    expected: String,
    scraped: Option<String>,
    verdict: String,
}

fn fixture() -> Fixture {
    serde_json::from_str(include_str!("fixtures/prompt_replace.json"))
        .expect("픽스처를 읽을 수 없다 — scripts/gen_prompt_replace_fixture.py 로 다시 뽑을 것")
}

fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

#[test]
fn the_constants_match_the_spec() {
    let f = fixture();
    assert_eq!((pr::END, pr::CTRL_U, pr::DEL), (f.end.as_slice(), f.ctrl_u, f.del));
    assert_eq!((pr::ENDS_EXTRA, pr::MAX_ENDS), (f.ends_extra, f.max_ends));
    assert_eq!((pr::KILLS_PER_LINE, pr::KILLS_EXTRA), (f.kills_per_line, f.kills_extra));
    assert_eq!(pr::MAX_KILLS, f.max_kills);
    assert_eq!(pr::VERIFY_DEADLINE, Duration::from_millis(f.verify_deadline_ms));
    assert_eq!(pr::PASTE_PLACEHOLDER, f.paste_placeholder);
    assert_eq!(pr::WS.iter().collect::<String>(), f.ws);
}

#[test]
fn every_clear_case_matches_the_spec() {
    let cases = fixture().clear_cases;
    assert!(!cases.is_empty(), "픽스처가 비었다 — 빈 결과는 통과가 아니다");
    let wrong: Vec<String> = cases
        .iter()
        .filter_map(|c| {
            let got = hex(&pr::clear_bytes(&c.old));
            (got != c.hex).then(|| format!("{:?}\n     정본: {}\n     우리: {got}", c.old, c.hex))
        })
        .collect();
    assert!(wrong.is_empty(), "정본과 다른 바이트 {}개:\n  - {}", wrong.len(), wrong.join("\n  - "));
}

#[test]
fn every_verdict_case_matches_the_spec() {
    let cases = fixture().verdict_cases;
    assert!(!cases.is_empty(), "픽스처가 비었다 — 빈 결과는 통과가 아니다");
    // 세 판정이 다 표본에 있어야 한다 — 한쪽만 있으면 그 갈래는 안 잰 것이다.
    for name in ["ok", "pending", "unknown"] {
        assert!(cases.iter().any(|c| c.verdict == name), "표본에 `{name}` 이 없다");
    }
    let wrong: Vec<String> = cases
        .iter()
        .filter_map(|c| {
            let got = pr::verdict(&c.expected, c.scraped.as_deref()).name();
            (got != c.verdict).then(|| {
                format!("{:?} / {:?}\n     정본: {}\n     우리: {got}", c.expected, c.scraped, c.verdict)
            })
        })
        .collect();
    assert!(wrong.is_empty(), "정본과 다른 판정 {}개:\n  - {}", wrong.len(), wrong.join("\n  - "));
}

#[test]
fn every_stage_case_matches_the_spec() {
    // pytmux-861 결함 A — 두 클라가 같은 단계로 자르고, 단계를 이어 붙이면 clear_bytes 그대로다.
    let f = fixture();
    assert_eq!(pr::STAGE_MAX_BYTES, f.stage.max_bytes);
    assert_eq!(pr::STAGE_SETTLE, Duration::from_millis(f.stage.settle_ms));
    assert_eq!((pr::HINT_PREFIX, pr::HINT_SUFFIX), (f.empty_hint.prefix.as_str(), f.empty_hint.suffix.as_str()));
    assert!(f.stage_cases.len() > 1, "픽스처가 비었다 — 빈 결과는 통과가 아니다");
    let wrong: Vec<String> = f
        .stage_cases
        .iter()
        .filter_map(|c| {
            let stages = pr::clear_stages(&c.old);
            let got: Vec<String> = stages.iter().map(|s| hex(s)).collect();
            assert_eq!(stages.concat(), pr::clear_bytes(&c.old), "단계를 이으면 clear_bytes 여야 한다");
            assert!(stages.iter().all(|s| s.len() <= pr::STAGE_MAX_BYTES), "한 단계가 상한을 넘었다");
            (got != c.stages_hex).then(|| format!("{:?}\n     정본: {:?}\n     우리: {got:?}", c.old, c.stages_hex))
        })
        .collect();
    assert!(wrong.is_empty(), "정본과 다른 단계 {}개:\n  - {}", wrong.len(), wrong.join("\n  - "));
}

#[test]
fn the_exact_channel_words_match_the_spec() {
    // pytmux-857 — 두 클라가 같은 action·사유 낱말로 같은 서버에 묻는다.
    let e = fixture().exact;
    assert_eq!((pr::EXACT_ACTION, pr::EXACT_MSG), (e.action.as_str(), e.msg.as_str()));
    assert_eq!(vec![pr::EXACT_READ, pr::EXACT_WRITE], e.ops);
    assert_eq!((pr::EXACT_OK, pr::EXACT_CHANGED), (e.ok.as_str(), e.changed.as_str()));
    assert_eq!(pr::EXACT_REASONS.to_vec(), e.reasons);
    assert_eq!(pr::EXACT_GUARD, Duration::from_millis(e.guard_ms));
}
