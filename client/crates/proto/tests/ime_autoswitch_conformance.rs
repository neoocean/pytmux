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

// ---------------------------------------------------------------------------
// M1·M2 — 낱말 버퍼 · 되돌리기 상태 기계(pytmux-868 · 869) — 사건 열 → 출력 열
// ---------------------------------------------------------------------------
// 정본 `autoswitch.Tracker` 를 **실제로 돌려** 뽑은 답지(`tracker` 칸)를 `base::ime_autoswitch::Tracker`
// 에 같은 차례로 먹여, 사건마다 나온 일이 **한 칸도 빠짐없이** 같은지 잰다. 두 클라의 「키 반응 · 취소
// 조건 · 결과 바이트」(시나리오 §10.3 · pytmux-185)가 이 표 하나로 묶인다.

use base::ime_autoswitch::{Action, FEEDBACK_LABELS, Mode, Tracker, feedback_label};

#[derive(serde::Deserialize)]
struct TrackerFixture {
    tracker: Vec<TrackerCase>,
    tracker_consts: TrackerConsts,
    feedback_labels: Vec<(String, Option<String>, String)>,
}

#[derive(serde::Deserialize)]
struct TrackerConsts {
    modes: Vec<String>,
    then: String,
    boundary: String,
    wait_ms: u32,
    pending_max: usize,
    action: String,
    /// 설정 값 전부(pytmux-962 · `claude` 포함).
    settings: Vec<String>,
    /// `[설정, Claude 패널인가, 풀린 모드]`.
    resolve: Vec<(String, bool, String)>,
}

#[derive(serde::Deserialize)]
struct TrackerCase {
    id: String,
    mode: String,
    undo: bool,
    user_keep: Vec<String>,
    steps: Vec<serde_json::Value>,
    why_counts: serde_json::Value,
}

fn tracker_fixture() -> TrackerFixture {
    serde_json::from_str(include_str!("fixtures/ime_autoswitch.json")).expect("답지를 읽을 수 없다")
}

/// 출력 한 줄을 정본 dict 모양(JSON)으로 — 대조는 JSON 값끼리 한다(칸 이름까지 맞댄다).
fn action_json(a: &Action) -> serde_json::Value {
    match a {
        Action::Send(text) => serde_json::json!({"do": "send", "text": text}),
        Action::Fix(f) => {
            let mut value = serde_json::json!({
                "do": "fix", "id": f.id, "expect": f.expect, "replace": f.replace, "then": f.then,
                "fallback": f.fallback, "undo": f.undo, "to_mode": f.to_mode,
            });
            if f.check_left {
                value["check_left"] = true.into();
            }
            if f.check_prompt {
                value["check_prompt"] = true.into();
            }
            value
        }
        Action::Note { what, to_mode } => serde_json::json!({"do": "note", "what": what, "to_mode": to_mode}),
    }
}

#[test]
fn tracker_event_sequences_match_the_python_canonical() {
    let fx = tracker_fixture();
    assert!(fx.tracker.len() >= 25, "답지의 사건 열이 너무 적다 — 생성기가 비었나");
    let mut bad = Vec::new();
    let mut fixes = 0;
    for case in &fx.tracker {
        let keep: Vec<&str> = case.user_keep.iter().map(String::as_str).collect();
        let mut t = Tracker::with_keep_path(Mode::parse(&case.mode), case.undo, &keep, None);
        for (i, step) in case.steps.iter().enumerate() {
            let got: Vec<Action> = match step["ev"].as_str().unwrap() {
                "text" => t.text_with_prompt(
                    step["s"].as_str().unwrap(),
                    step["preedit"].as_bool().unwrap(),
                    step["can_fix"].as_bool().unwrap(),
                    step["can_check_left"].as_bool().unwrap_or(false),
                    step["can_check_prompt"].as_bool().unwrap_or(false),
                ),
                "bs" => t.backspace(step["bs"].as_str().unwrap(), step["can_fix"].as_bool().unwrap()),
                "other" => t.other(),
                "result" => t.result(step["id"].as_u64(), step["ok"].as_bool().unwrap()),
                "configure" => {
                    t.configure(step["mode"].as_str().map(Mode::parse), step["undo"].as_bool());
                    Vec::new()
                }
                ev => panic!("모르는 사건 {ev}"),
            };
            fixes += got.iter().filter(|a| matches!(a, Action::Fix(_))).count();
            let got = serde_json::Value::Array(got.iter().map(action_json).collect());
            if got != step["out"] {
                bad.push(format!("{} #{i} {}: 정본 {} · Rust {}", case.id, step["ev"], step["out"], got));
            }
        }
        assert_eq!(serde_json::json!(t.why_counts()), case.why_counts, "{} why", case.id);
    }
    assert!(fixes >= 10, "답지에 교정 줄이 너무 적다({fixes}) — 공허한 대조다");
    assert!(bad.is_empty(), "상태 기계가 정본과 갈렸다 {}건:\n{}", bad.len(), bad.join("\n"));
}

#[test]
fn tracker_constants_and_feedback_words_match() {
    let fx = tracker_fixture();
    assert_eq!(fx.tracker_consts.modes, Mode::ALL.iter().map(|m| m.as_str().to_string()).collect::<Vec<_>>());
    assert_eq!(fx.tracker_consts.then, base::ime_autoswitch::FIX_THEN);
    // 낱말 경계(pytmux-960) — 정본 `BOUNDARY` 와 글자 하나하나가 같다(ASCII 전부 + 한글 둘을 양방향으로).
    // ⛔ Enter(`\r`)는 경계가 아니다(863 Q3).
    assert!(fx.tracker_consts.boundary.contains('.') && !fx.tracker_consts.boundary.contains('\r'));
    for c in (0u8..128).map(char::from).chain(['가', 'ㄱ']) {
        assert_eq!(
            base::ime_autoswitch::is_boundary(c),
            fx.tracker_consts.boundary.contains(c),
            "{c:?} 의 경계 판정이 정본과 갈렸다"
        );
    }
    assert_eq!(fx.tracker_consts.wait_ms, base::ime_autoswitch::FIX_WAIT_MS);
    assert_eq!(fx.tracker_consts.pending_max, base::ime_autoswitch::PENDING_MAX);
    assert_eq!(fx.tracker_consts.action, base::ime_autoswitch::ACTION_FIX);
    // pytmux-962 — `claude` 설정은 Claude 패널에서만 `on`, 그 밖은 `off`(I5). 정본 `resolve_mode` 와 같다.
    assert_eq!(fx.tracker_consts.settings, Mode::SETTINGS.iter().map(|m| m.as_str().to_string()).collect::<Vec<_>>());
    assert!(!fx.tracker_consts.resolve.is_empty());
    for (setting, claude, want) in &fx.tracker_consts.resolve {
        assert_eq!(Mode::parse(setting).resolve(*claude).as_str(), want, "{setting} · claude={claude}");
    }
    let ours: Vec<(String, Option<String>, String)> = FEEDBACK_LABELS
        .iter()
        .map(|(w, m, l)| (w.to_string(), m.map(str::to_string), l.to_string()))
        .collect();
    assert_eq!(fx.feedback_labels, ours, "배지 피드백 낱말이 정본과 다르다(§9.3)");
    for (w, m, l) in &fx.feedback_labels {
        assert_eq!(feedback_label(w, m.as_deref()), Some(l.as_str()));
    }
}

#[test]
fn default_tracker_learns_beside_the_gate_config() {
    use std::{env, fs, path::PathBuf, process::Command};

    const CHILD_PATH: &str = "PYTMUX_IME_TEST_EXPECTED_KEEP";
    if let Some(expected) = env::var_os(CHILD_PATH).map(PathBuf::from) {
        let mut tracker = Tracker::new(Mode::On, true, &[]);
        for count in 1..=2 {
            let fix = tracker.text("dkssud ", false, true, false);
            let Some(Action::Fix(fix)) = fix.last() else { panic!("expected a correction") };
            tracker.result(Some(fix.id), true);
            let undo = tracker.backspace("\x7f", true);
            let [Action::Fix(undo)] = undo.as_slice() else { panic!("expected an undo") };
            tracker.result(Some(undo.id), true);
            if count == 1 {
                assert!(!expected.exists());
            }
        }
        assert_eq!(fs::read_to_string(expected).unwrap().lines().collect::<Vec<_>>(), ["dkssud"]);
        return;
    }

    let scratch = base::atomicfile::temp_path(&env::temp_dir().join(format!("pytmux-ime-conformance-{}", std::process::id())));
    let gate = scratch.join("gate");
    let home = scratch.join("home");
    let profile = scratch.join("profile");
    fs::create_dir_all(&gate).unwrap();
    fs::create_dir(&home).unwrap();
    fs::create_dir(&profile).unwrap();
    let config = gate.join("empty.config");
    fs::File::create_new(&config).unwrap();
    fs::File::create_new(home.join("config")).unwrap();
    let executable = env::current_exe().unwrap();
    let child = || {
        let mut cmd = Command::new(&executable);
        cmd.args(["--exact", "default_tracker_learns_beside_the_gate_config"])
            .env("HOME", &home)
            .env("USERPROFILE", &profile)
            .env_remove("XDG_CONFIG_HOME");
        cmd
    };
    let output = child()
        .env("PYTMUX_CONFIG", &config)
        .env("PYTMUX_HOME", &home)
        .env(CHILD_PATH, gate.join("ime-keep.txt"))
        .output()
        .unwrap();
    assert!(output.status.success(), "{}", String::from_utf8_lossy(&output.stdout));
    assert!(!home.join("ime-keep.txt").exists());

    if cfg!(windows) {
        let output = child()
            .env_remove("PYTMUX_CONFIG")
            .env_remove("PYTMUX_HOME")
            .env(CHILD_PATH, profile.join(".config").join("pytmux").join("ime-keep.txt"))
            .output()
            .unwrap();
        assert!(output.status.success(), "{}", String::from_utf8_lossy(&output.stdout));
        assert!(!home.join(".config").exists());
    }
    fs::remove_dir_all(scratch).unwrap();
}
