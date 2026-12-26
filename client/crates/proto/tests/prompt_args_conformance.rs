//! 적합성 — 팔레트의 **인자 자리 후보**가 정본 `PromptScreen._arg_candidates` 와 같은가
//! (pytmux-621).
//!
//! 픽스처는 정본을 직접 불러 뽑았다(`scripts/gen_prompt_args.py`). 표 셋(`COMMAND_ARGHIST`·
//! `SET_OPTION_NAMES`·`SET_OPTION_CHOICES`)은 **글자까지**, 줄마다의 답(인자 자리인가 · 명령 토큰 · 후보 · 부류)은
//! 차례까지 같아야 한다.

use std::collections::BTreeMap;

use base::promptargs::{
    ArgKind, COMMAND_ARGHIST, GUI_SET_OPTIONS, SET_OPTION_CHOICES, SET_OPTION_NAMES, arg_candidates,
};

#[derive(serde::Deserialize)]
struct Case {
    raw: String,
    arg_spot: bool,
    cmd: Option<String>,
    items: Vec<String>,
    kinds: Vec<String>,
    descs: Vec<String>,
}

#[derive(serde::Deserialize)]
struct Fx {
    command_arghist: BTreeMap<String, String>,
    set_option_names: Vec<String>,
    set_option_choices: BTreeMap<String, Vec<String>>,
    history: BTreeMap<String, Vec<String>>,
    cases: Vec<Case>,
}

fn fixture() -> Fx {
    serde_json::from_str(include_str!("fixtures/prompt_args.json"))
        .expect("prompt_args.json 을 못 읽는다 — scripts/gen_prompt_args.py 로 다시 뽑을 것")
}

#[test]
fn the_three_tables_are_canon() {
    let fx = fixture();
    assert_eq!(SET_OPTION_NAMES, fx.set_option_names, "SET_OPTION_NAMES 가 정본과 다르다");
    let ours: BTreeMap<String, String> =
        COMMAND_ARGHIST.iter().map(|(k, v)| (k.to_string(), v.to_string())).collect();
    assert_eq!(ours, fx.command_arghist, "COMMAND_ARGHIST 가 정본과 다르다");
    let ours: BTreeMap<String, Vec<String>> = SET_OPTION_CHOICES
        .iter()
        .map(|(k, v)| (k.to_string(), v.iter().map(|s| s.to_string()).collect()))
        .collect();
    assert_eq!(ours, fx.set_option_choices, "SET_OPTION_CHOICES 가 정본과 다르다");
}

#[test]
fn every_line_gets_the_canon_candidates() {
    let fx = fixture();
    let hist = |bucket: &str| fx.history.get(bucket).cloned().unwrap_or_default();
    let mut wrong = Vec::new();
    for case in &fx.cases {
        let mut got = arg_candidates(&case.raw, hist);
        // GUI 만의 옵션(글꼴·색·커서)은 정본에 없다 — 빼고 맞댄다. 그 줄들은 아래 시험이 잰다.
        if let Some(c) = &mut got {
            c.items.retain(|(s, _)| !GUI_SET_OPTIONS.contains(&s.as_str()));
        }
        let descs: Vec<&str> = got.iter().flat_map(|c| &c.items).map(|(_, k)| k.label()).collect();
        let (spot, cmd, items, kinds) = match &got {
            Some(c) => (
                true,
                Some(c.cmd.clone()),
                c.items.iter().map(|(s, _)| s.clone()).collect::<Vec<_>>(),
                c.items
                    .iter()
                    .map(|(_, k)| {
                        match k {
                            ArgKind::Recent => "recent",
                            ArgKind::Choice => "choice",
                            ArgKind::Option(_) => "option",
                        }
                        .to_owned()
                    })
                    .collect::<Vec<_>>(),
            ),
            None => (false, None, Vec::new(), Vec::new()),
        };
        if spot != case.arg_spot
            || cmd != case.cmd
            || items != case.items
            || kinds != case.kinds
            || descs != case.descs
        {
            wrong.push(format!(
                "{:?}: 우리 {got:?} · 정본 자리 {} {:?} {:?}",
                case.raw, case.arg_spot, case.cmd, case.items
            ));
        }
    }
    assert!(wrong.is_empty(), "정본과 다른 인자 후보:\n  {}", wrong.join("\n  "));
}

/// GUI 만의 `set` 옵션 — 정본 표와 안 겹치고, 설정 줄이 있고(설명·값 선택지의 출처), 설정 파서가
/// 실제로 받는다. 값 선택지가 있는 것은 이름을 다 치면 바로 그 값이 선다.
#[test]
fn gui_only_options_are_real_and_offered_after_canon() {
    let none = |_: &str| Vec::new();
    let all: Vec<String> =
        arg_candidates("set ", none).unwrap().items.into_iter().map(|(s, _)| s).collect();
    let want: Vec<&str> = SET_OPTION_NAMES.iter().chain(GUI_SET_OPTIONS).copied().collect();
    assert_eq!(all, want);
    for name in GUI_SET_OPTIONS {
        assert!(!SET_OPTION_NAMES.contains(name), "{name}: 정본에 있다");
        assert!(base::config::SETTINGS.iter().any(|s| s.key == *name), "{name}: 설정 줄이 없다");
        assert_ne!(ArgKind::Option(name).label(), *name, "{name}: 설명이 없다");
    }
    let values = |line: &str| -> Vec<String> {
        arg_candidates(line, none).unwrap().items.into_iter().map(|(s, _)| s).collect()
    };
    assert_eq!(values("set cursor-blink "), ["on", "off"]);
    assert!(values("set theme ").contains(&"dracula".to_owned()));
    let mut config = base::Config::default();
    config.apply_text("set theme dracula");
    assert_eq!(config.theme, "dracula");
}
