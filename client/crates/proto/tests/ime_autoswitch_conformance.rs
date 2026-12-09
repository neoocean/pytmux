//! 한/영 자동 전환 판정 적합성(pytmux-866 · M0) — 정본 `pytmuxlib/ime/autoswitch.py` 가 쓴 답지
//! (`scripts/gen_ime_autoswitch.py` → `fixtures/ime_autoswitch.json`)에 대고
//! `base::ime_autoswitch` 를 잰다.
//!
//! 두 클라가 같은 낱말을 다르게 판정하면 한쪽에서만 글이 바뀐다 — 그것도 **명령**이 바뀐다. 그래서
//! `kind`·`text` 만이 아니라 `why` 까지 맞댄다(같은 답을 다른 이유로 내는 드리프트를 잡는다).
//! 골든(시나리오 §12 + M0 보강)의 **기대값**이 정본과 같은지는 파이썬 `tests/test_ime_autoswitch.py`
//! 가 잰다 — 여기서는 정본이 낸 답과 Rust 가 같은지를 잰다.

use base::ime_autoswitch::{
    DUBEOLSIK, Kind, Lexicon, MAX_WORD, TRAIL_PUNCT, judge, restore_qwerty, to_hangul, to_qwerty, why,
};

#[derive(serde::Deserialize)]
struct Fixture {
    layout: Layout,
    limits: Limits,
    why_tokens: Vec<String>,
    common_syllables: String,
    golden: Vec<Row>,
    judge: Vec<Row>,
    to_hangul: Vec<Hangul>,
    to_qwerty: Vec<Qwerty>,
    restore: Vec<Restore>,
    plausibility: Vec<Plaus>,
}

#[derive(serde::Deserialize)]
struct Layout {
    name: String,
    keys: Vec<(char, char)>,
    vowel_pairs: Vec<(char, char, char)>,
    final_pairs: Vec<(char, char, char)>,
    no_final: String,
}

#[derive(serde::Deserialize)]
struct Limits {
    max_word: usize,
    trail_punct: String,
    theta: i64,
    unseen_max: u32,
}

#[derive(serde::Deserialize)]
struct Row {
    id: Option<String>,
    word: String,
    user_keep: Vec<String>,
    kind: String,
    text: String,
    to_mode: Option<String>,
    why: String,
}

#[derive(serde::Deserialize)]
struct Hangul {
    keys: String,
    out: String,
}

#[derive(serde::Deserialize)]
struct Qwerty {
    text: String,
    out: Option<String>,
}

#[derive(serde::Deserialize)]
struct Restore {
    text: String,
    out: String,
}

#[derive(serde::Deserialize)]
struct Plaus {
    word: String,
    sum: i64,
    unseen: u32,
    plausible: bool,
}

fn fixture() -> Fixture {
    serde_json::from_str(include_str!("fixtures/ime_autoswitch.json")).expect("ime_autoswitch.json")
}

fn check_rows(rows: &[Row]) -> Vec<String> {
    let mut bad = Vec::new();
    for r in rows {
        let keep: Vec<&str> = r.user_keep.iter().map(String::as_str).collect();
        let v = judge(&r.word, &keep);
        let got = (v.kind.as_str(), v.text.as_str(), v.to_mode, v.why);
        let want = (r.kind.as_str(), r.text.as_str(), r.to_mode.as_deref(), r.why.as_str());
        if got != want {
            bad.push(format!("{:?} {:?}: 정본 {want:?} · Rust {got:?}", r.id, r.word));
        }
    }
    bad
}

#[test]
fn golden_rows_judge_the_same_as_the_python_canonical() {
    let fx = fixture();
    assert!(fx.golden.len() >= 60, "골든이 §12 의 60줄보다 적다: {}", fx.golden.len());
    let bad = check_rows(&fx.golden);
    assert!(bad.is_empty(), "골든 {} 줄 중 {} 줄이 갈렸다:\n{}", fx.golden.len(), bad.len(), bad.join("\n"));
}

#[test]
fn sampled_words_judge_the_same_as_the_python_canonical() {
    let fx = fixture();
    // 표본이 판정의 뒷줄까지 닿는지 — 「keep 만 잰 공허한 대조」를 막는다.
    for k in [Kind::Fix, Kind::Suggest, Kind::Keep] {
        assert!(fx.judge.iter().any(|r| r.kind == k.as_str()), "표본에 {} 가 없다", k.as_str());
    }
    let bad = check_rows(&fx.judge);
    assert!(bad.is_empty(), "표본 {} 줄 중 {} 줄이 갈렸다:\n{}", fx.judge.len(), bad.len(), bad.join("\n"));
}

#[test]
fn layout_and_limits_match() {
    let fx = fixture();
    assert_eq!(fx.layout.name, DUBEOLSIK.name);
    assert_eq!(fx.layout.keys, DUBEOLSIK.keys.to_vec());
    assert_eq!(fx.layout.vowel_pairs, DUBEOLSIK.vowel_pairs.to_vec());
    assert_eq!(fx.layout.final_pairs, DUBEOLSIK.final_pairs.to_vec());
    assert_eq!(fx.layout.no_final.chars().collect::<Vec<_>>(), DUBEOLSIK.no_final.to_vec());
    assert_eq!(fx.limits.max_word, MAX_WORD);
    assert_eq!(fx.limits.trail_punct.chars().collect::<Vec<_>>(), TRAIL_PUNCT.to_vec());
    let lex = Lexicon::builtin();
    assert_eq!((fx.limits.theta, fx.limits.unseen_max), (lex.bigrams.theta, lex.bigrams.unseen_max));
    assert_eq!(fx.why_tokens, why::ALL.iter().map(|s| s.to_string()).collect::<Vec<_>>());
}

/// Rust 가 읽는 KS X 1001 사본(`ksx1001_hangul.txt`)이 정본의 **계산**과 같은가.
#[test]
fn common_syllables_equal_the_computed_set() {
    let fx = fixture();
    let want: std::collections::HashSet<char> = fx.common_syllables.chars().collect();
    assert_eq!(want.len(), 2350, "KS X 1001 완성형은 2,350자");
    assert_eq!(Lexicon::builtin().common_syllables(), &want);
}

#[test]
fn conversions_match() {
    let fx = fixture();
    for r in &fx.to_hangul {
        assert_eq!(to_hangul(&r.keys, &DUBEOLSIK), r.out, "to_hangul {:?}", r.keys);
    }
    for r in &fx.to_qwerty {
        assert_eq!(to_qwerty(&r.text, &DUBEOLSIK), r.out, "to_qwerty {:?}", r.text);
    }
    for r in &fx.restore {
        assert_eq!(restore_qwerty(&r.text, &DUBEOLSIK), r.out, "restore {:?}", r.text);
    }
}

#[test]
fn plausibility_scores_match() {
    let fx = fixture();
    let lex = Lexicon::builtin();
    assert!(fx.plausibility.iter().any(|p| p.plausible) && fx.plausibility.iter().any(|p| !p.plausible));
    for p in &fx.plausibility {
        assert_eq!(lex.bigram_score(&p.word), (p.sum, p.unseen), "점수 {:?}", p.word);
        assert_eq!(lex.e_plausible(&p.word), p.plausible, "그럴듯 {:?}", p.word);
    }
}
