//! 상호작용 계약 — **«패널 입력 상태» 축**(pytmux-858). `interaction.rs` 가 `mod` 로 싣는다
//! (같은 게이트 스텝 「상호작용 계약」 이 돈다 · 파일을 나눈 것은 화면 축과 열쇠가 달라서다).
//!
//! # 왜 화면 축 밖에 또 하나인가
//!
//! 화면 축(`CONTRACTS`)의 열쇠는 `Screen` 변형이다 — 판이 떠 있을 때 제 것 아닌 키가 어떻게 되나.
//! 그런데 Claude 프롬프트 직접 선택(pytmux-853)은 **판이 아니라 패널의 입력 상태**다: 화면 스택은
//! 비어 있고, 패널에 하이라이트(layout `psel`)가 서 있다. 그 상태에서 `Esc`·방향키·`F10`/`F12`·
//! 프리픽스·`Alt+숫자`·글자·`Ctrl+C`/`Ctrl+X`·`Ctrl+V` 가 무엇을 하나는 어느 화면 줄에도 안 잡힌다.
//!
//! # 열쇠 · 칸
//!
//! 줄 하나 = 패널 입력 상태 하나(`claude-prompt/선택 있음` · `선택 없음` · `선택 흉내 꺼짐`). 칸은
//! 화면 축과 같은 성격 둘이다:
//!
//! - **측정** — 정본 답지(`fixtures/pane_input_state.json` · 생성기 `scripts/gen_pane_input_state.py`
//!   가 정본 `on_key` 를 실제로 불렀다)의 줄마다 그 결과가 이 표의 [`Rule`] 을 따르나를 **여기서**
//!   재고, GUI 가 그 답지와 한 낱말씩 같은가를 `gui` 의 `session_view_pane_input_state_tests` 가 잰다
//!   (세션 뷰는 `gui` 이진 안에 있어 이 크레이트에서 안 보인다 — 합본 게이트의 「상호작용 계약(패널
//!   입력)」 스텝이 그것을 돈다).
//! - **선언** — `canon`(정본과 같은가). 「같다」는 무엇이 쟀는지를, 결함은 이슈 번호를 댄다.
//!
//! ⛔ **「못 쟀다」로는 못 지나간다** — 상한이 0 이고(`PANE_INPUT_UNMEASURED_CEILING`), 이슈가 이름을
//! 댄 키가 답지에 한 상태라도 빠져 있으면 운다(`REQUIRED_KEYS`).

use base::keys::{Key, Mods};
use serde_json::Value;

/// 이 상태에서 선택 문법 **밖**의 키가 어떻게 되어야 하나.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Rule {
    /// 선택 해제(`clear`)가 **먼저** 나가고, 그 키는 평소 길로 간다.
    ClearThenNormal,
    /// 해제할 것이 없다 — 그 키는 평소 길 그대로(`clear` 가 나가면 군더더기다).
    Normal,
}

/// 서버 엔진이 선택 걸음(Shift+←)을 받나 — 상태 이름이 참인지의 대조(엔진은 서버에 한 벌).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Engine {
    /// 받는다(`select`) — 엔진이 자식에 이동 키를 보낸다.
    Accepts,
    /// 거절한다(`refused:<사유>`) — 클라가 실어 보낸 종전 바이트가 그대로 패널로 간다.
    Refuses,
    /// 이 상태에서는 안 잰다(선택이 선 상태 — 엔진이 앵커를 든다).
    NotAsked,
}

/// 정본과의 갈림 판정 — 화면 축의 `Verdict` 와 같은 넷(`Allowed` 는 근거 부류 이름만 든다).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
#[allow(dead_code)]
pub enum Canon {
    Same(&'static str),
    Allowed(&'static str),
    Defect(&'static str),
    Unmeasured,
}

pub struct PaneInputContract {
    /// 답지의 상태 열쇠(`selecting` · `idle` · `lossy` · `vim`).
    pub state: &'static str,
    /// 계약 표의 이름 — 답지의 `label` 과 같아야 한다.
    pub label: &'static str,
    pub stray: Rule,
    pub engine: Engine,
    pub canon: Canon,
    pub note: &'static str,
}

const GUI_HALF: &str = "session_view_pane_input_state_tests — 답지의 줄 전부를 창 이벤트(`keydown_action`)로 \
                        눌러 나간 것을 한 낱말씩 대조";

pub static PANE_INPUT_CONTRACTS: &[PaneInputContract] = &[
    PaneInputContract {
        state: "selecting",
        label: "claude-prompt/선택 있음",
        stray: Rule::ClearThenNormal,
        engine: Engine::NotAsked,
        canon: Canon::Same(GUI_HALF),
        note: "선택 문법(Shift+이동 · Ctrl+A · Ctrl+C=복사)은 걸음 하나로 가고 패널로는 아무것도 안 간다. \
               직접 편집(pytmux-855)의 키 — Backspace·Delete(선택 삭제) · Ctrl+X(잘라내기) · 인쇄 가능한 \
               글자(x · 한 — 대체) — 도 연산 하나(`edit:`)로 가고 `clear` 가 안 붙는다. \
               그 밖의 키는 전부 `clear` 가 먼저 나가고 평소 길이다 — Esc·` 는 esc 모드, F10 메뉴, F12 \
               명령 프롬프트, 프리픽스, Alt+숫자 탭 전환(없는 번호는 깜빡임), Enter·Tab 은 패널, \
               Ctrl+V 는 붙여넣기. ★ 첫 측정에서 Ctrl+V 하나가 갈려 있었다(GUI 는 붙여넣기 조합을 \
               창 계층에서 가로채 `clear` 없이 붙였다 — 서버가 붙여넣기 입력으로 선택을 풀긴 하지만 \
               클립보드가 비면 선택이 남았다). 같은 CL 에서 `paste_request` 가 정본 차례로 먼저 푼다",
    },
    PaneInputContract {
        state: "idle",
        label: "claude-prompt/선택 없음",
        stray: Rule::Normal,
        engine: Engine::Accepts,
        canon: Canon::Same(GUI_HALF),
        note: "선택 걸음은 `prompt_sel` 로 가고(fallback = 그 키의 종전 바이트) 엔진이 받는다. Ctrl+C 는 \
               선택이 없으니 ^C 그대로. 그 밖의 키에 `clear` 가 붙으면 군더더기다(옛 서버와 바이트가 \
               갈린다)",
    },
    PaneInputContract {
        state: "lossy",
        label: "claude-prompt/선택 흉내 꺼짐(lossy)",
        stray: Rule::Normal,
        engine: Engine::Refuses,
        canon: Canon::Same(GUI_HALF),
        note: "붙여넣기 자리표시자가 박스에 있다. 클라의 싼 판정(`prompt_ready`)은 lossy 를 모르므로 두 \
               클라 다 걸음을 보내고, 서버 엔진이 거절해 fallback(종전 바이트)을 패널에 쓴다 — 그래서 \
               두 클라의 몫은 `선택 없음` 과 같은 바이트이고, 「흉내 꺼짐」 은 `engine` 칸이 잰다",
    },
    PaneInputContract {
        state: "vim",
        label: "claude-prompt/선택 흉내 꺼짐(vim)",
        stray: Rule::Normal,
        engine: Engine::Refuses,
        canon: Canon::Same(GUI_HALF),
        note: "화면 아래에 `-- INSERT --`(Claude vim 모드). lossy 와 같은 구조 — 엔진이 `vim` 으로 \
               거절하고 종전 바이트가 패널로 간다(M4 = pytmux-860 이 Claude 의 VISUAL 로 번역할 때까지)",
    },
    PaneInputContract {
        state: "edited",
        label: "claude-prompt/되돌릴 수 있음",
        stray: Rule::Normal,
        engine: Engine::Accepts,
        canon: Canon::Same(GUI_HALF),
        note: "직접 편집(pytmux-855)이 끝나 정착한 글 그대로라 layout `pundo` 가 섰다(선택은 없다). Ctrl+Z \
               하나가 연산(`edit:undo` — 서버가 편집 전 글로 통째 대체)이고 그 밖의 키는 평소 길이다. \
               `pundo` 가 없으면 Ctrl+Z 는 종전 바이트다(`idle` 줄이 잰다)",
    },
];

/// `(같다, 허용, 결함, 못 쟀다)` — 양방향 래칫(움직였으면 같은 CL 에서 고친다).
pub static PANE_INPUT_SCORE: (usize, usize, usize, usize) = (5, 0, 0, 0);

/// ⛔ 올리지 않는다(화면 축의 규칙 4 와 같다).
pub const PANE_INPUT_UNMEASURED_CEILING: usize = 0;

/// 이슈(pytmux-858)가 이름을 댄 키 — 답지의 **모든 상태**에 줄이 있어야 한다.
pub const REQUIRED_KEYS: &[&str] = &[
    "escape", "left", "right", "up", "down", "f10", "f12", "ctrl+b", "alt+1", "x", "ctrl+c", "ctrl+x",
    "ctrl+v",
    // pytmux-855 — 선택이 있을 때의 Backspace·Delete·글자(한글 포함) · Ctrl+X(있을 때·없을 때) · 되돌리기.
    "backspace", "delete", "한", "ctrl+z",
];

pub fn sheet() -> Value {
    serde_json::from_str(include_str!("../fixtures/pane_input_state.json"))
        .expect("pane_input_state.json 을 못 읽는다 — python3 scripts/gen_pane_input_state.py")
}

/// 정본 키 이름 → 우리 키(선택 표의 다리 `proto::prompt_sel::key_of_name` 을 그대로 쓴다).
fn key_of(name: &str) -> Option<(Key, Mods)> {
    proto::prompt_sel::key_of_name(name)
}

/// 정본 답지 한 줄의 관측값을 셋으로 가른다.
#[derive(Debug, PartialEq, Eq)]
enum Seen {
    /// 걸음 하나뿐(`sel:…`) 또는 직접 편집 연산 하나뿐(`edit:…` · pytmux-855) — 선택 연산.
    Op,
    /// `clear` 가 맨 앞이고 그 뒤에 평소 결과가 있다.
    ClearThenNormal,
    /// `clear` 도 걸음도 없다.
    Normal,
    /// 그 밖(빈 목록 · `clear` 가 뒤에 · 걸음과 평소 길이 섞임) — 어느 규칙도 아니다.
    Odd,
}

fn seen(effects: &[String]) -> Seen {
    let sel = effects.iter().filter(|e| e.starts_with("sel:") || e.starts_with("edit:")).count();
    let clears = effects.iter().filter(|e| *e == "clear").count();
    match (effects.len(), sel, clears) {
        (1, 1, 0) => Seen::Op,
        (n, 0, 1) if n >= 2 && effects[0] == "clear" => Seen::ClearThenNormal,
        (n, 0, 0) if n >= 1 => Seen::Normal,
        _ => Seen::Odd,
    }
}

#[test]
fn pane_input_state_every_state_declares_its_contract() {
    let sheet = sheet();
    let states = sheet["states"].as_object().expect("states");
    let declared: Vec<&str> = PANE_INPUT_CONTRACTS.iter().map(|c| c.state).collect();
    let mut sheet_states: Vec<&str> = states.keys().map(String::as_str).collect();
    sheet_states.sort();
    let mut d = declared.clone();
    d.sort();
    assert_eq!(d, sheet_states, "표의 상태와 답지의 상태가 다르다 — 새 상태면 줄을 적을 것(pytmux-185)");
    for c in PANE_INPUT_CONTRACTS {
        assert_eq!(
            states[c.state]["label"].as_str(),
            Some(c.label),
            "{}: 표의 이름과 답지의 이름이 갈렸다",
            c.state
        );
        assert!(!c.note.is_empty(), "{}: 무엇을 하는 상태인지 적혀 있지 않다", c.state);
    }
    // 이슈가 이름을 댄 세 상태(«흉내 꺼짐» 은 lossy·vim 둘로 잰다)가 다 있다.
    for want in ["선택 있음", "선택 없음", "선택 흉내 꺼짐(lossy)", "선택 흉내 꺼짐(vim)"] {
        assert!(
            PANE_INPUT_CONTRACTS.iter().any(|c| c.label.ends_with(want)),
            "{want}: 계약 표에 그 상태가 없다"
        );
    }
}

#[test]
fn pane_input_state_the_sheet_covers_every_required_key_in_every_state() {
    // «못 쟀다» 로는 못 지나간다 — 이슈가 이름을 댄 키 중 하나라도 어느 상태에서 빠지면 운다.
    let sheet = sheet();
    let rows = sheet["rows"].as_array().expect("rows");
    let mut missing = Vec::new();
    for c in PANE_INPUT_CONTRACTS {
        for k in REQUIRED_KEYS {
            if !rows.iter().any(|r| r["state"] == c.state && r["key"] == *k) {
                missing.push(format!("{} × {k}", c.state));
            }
        }
    }
    assert!(missing.is_empty(), "답지에 못 잰 칸이 있다(생성기 KEYS 에 넣을 것): {missing:?}");
    // 선택 문법 쪽도 적어도 하나는 잰다(공허 통과 방지).
    let ops = rows
        .iter()
        .filter(|r| key_of(r["key"].as_str().unwrap()).is_some_and(|(k, m)| {
            proto::prompt_sel::motion_for(k, m, "select-all", true).is_some()
        }))
        .count();
    assert!(ops >= PANE_INPUT_CONTRACTS.len() * 3, "선택 문법 키를 거의 안 쟀다({ops})");
}

#[test]
fn pane_input_state_the_canonical_sheet_follows_the_declared_rule() {
    // 측정 — 정본이 실제로 낸 것(답지)이 표의 규칙을 따르나. 키가 선택 문법이면 «선택 연산»,
    // 아니면 상태의 `stray` 규칙. 선택 문법인가는 GUI 가 쓰는 표(스펙 사본)로 판정한다.
    let sheet = sheet();
    let ctrl_a = sheet["settings"]["ctrl_a"].as_str().unwrap().to_owned();
    let mut wrong = Vec::new();
    for row in sheet["rows"].as_array().unwrap() {
        let state = row["state"].as_str().unwrap();
        let name = row["key"].as_str().unwrap();
        let c = PANE_INPUT_CONTRACTS.iter().find(|c| c.state == state).expect("표에 없는 상태");
        let effects: Vec<String> = serde_json::from_value(row["effects"].clone()).unwrap();
        let selecting = c.stray == Rule::ClearThenNormal;
        let undo_ready = sheet["states"][state]["pundo"].as_bool().unwrap_or(false);
        let op = key_of(name).is_some_and(|(k, m)| {
            proto::prompt_sel::motion_for(k, m, &ctrl_a, selecting).is_some()
                || proto::prompt_sel::edit_op_for(k, m, selecting, undo_ready).is_some()
        });
        let want = if op {
            Seen::Op
        } else {
            match c.stray {
                Rule::ClearThenNormal => Seen::ClearThenNormal,
                Rule::Normal => Seen::Normal,
            }
        };
        let got = seen(&effects);
        if got != want {
            wrong.push(format!("{state} × {name}: 표는 {want:?} · 정본은 {got:?} {effects:?}"));
        }
    }
    assert!(
        wrong.is_empty(),
        "정본의 실제 반응이 계약 표와 다르다 — 정본이 옳다면 표를, 아니면 정본을 고칠 것(판단은 사람):\n  {}",
        wrong.join("\n  ")
    );
}

#[test]
fn pane_input_state_the_engine_column_is_what_the_server_does() {
    // 「선택 흉내 꺼짐」 이 이름뿐이 아니다 — 그 화면에서 서버 엔진이 정말 거절한다.
    let sheet = sheet();
    for c in PANE_INPUT_CONTRACTS {
        let engine = sheet["states"][c.state]["engine"].as_str();
        let ok = match c.engine {
            Engine::Accepts => engine == Some("select"),
            Engine::Refuses => engine.is_some_and(|e| e.starts_with("refused:")),
            Engine::NotAsked => engine.is_none(),
        };
        assert!(ok, "{}: 표는 엔진이 {:?} 라는데 답지는 {engine:?}", c.state, c.engine);
    }
}

#[test]
fn pane_input_state_a_verdict_names_its_ground_and_the_gui_half_exists() {
    for c in PANE_INPUT_CONTRACTS {
        match c.canon {
            Canon::Same(e) | Canon::Allowed(e) => assert!(!e.is_empty(), "{}: 근거가 없다", c.state),
            Canon::Defect(issue) => assert!(
                issue.starts_with("pytmux-") && issue["pytmux-".len()..].parse::<u32>().is_ok(),
                "{}: 결함인데 이슈 번호가 아니다({issue:?})",
                c.state
            ),
            Canon::Unmeasured => {}
        }
    }
    // 「같다」의 근거가 가리키는 GUI 절반이 실제로 있고 이 답지를 읽는다 — 그 시험을 지우거나 다른
    // 답지로 돌리면 여기가 운다(GUI 시험은 `gui` 이진 안이라 이 크레이트에서 직접 못 부른다).
    let gui = include_str!("../../../gui/src/session_view_pane_input_state_tests.rs");
    assert!(gui.contains("fixtures/pane_input_state.json"), "GUI 절반이 이 답지를 안 읽는다");
    assert!(
        gui.contains("fn pane_input_state_every_row_matches_the_canonical_answer_sheet"),
        "GUI 절반의 대조 시험이 없다"
    );
    assert!(
        gui.contains("fn pane_input_state_every_mouse_row_matches_the_canonical_answer_sheet"),
        "GUI 절반의 마우스 대조 시험이 없다(pytmux-859)"
    );
}

#[test]
fn pane_input_state_the_score_moves_only_on_purpose_and_unmeasured_is_a_debt() {
    let mut score = (0, 0, 0, 0);
    for c in PANE_INPUT_CONTRACTS {
        match c.canon {
            Canon::Same(_) => score.0 += 1,
            Canon::Allowed(_) => score.1 += 1,
            Canon::Defect(_) => score.2 += 1,
            Canon::Unmeasured => score.3 += 1,
        }
    }
    assert_eq!(score, PANE_INPUT_SCORE, "패널 입력 상태 점수가 달라졌다 — 같은 CL 에서 고칠 것");
    assert!(
        score.3 <= PANE_INPUT_UNMEASURED_CEILING,
        "못 잰 상태가 {} 로 늘었다(한도 {PANE_INPUT_UNMEASURED_CEILING}) — ⛔ 새 상태는 재고 들어온다",
        score.3
    );
}

/// 입력박스 안 마우스(pytmux-859)가 잡아야 하는 몸짓 — 답지의 **모든 상태**에 줄이 있어야 한다.
pub const REQUIRED_MOUSE: &[&str] = &[
    "click_in_box", "drag_in_box", "double_click_in_box", "small_move_is_a_click", "click_above_box",
    "drag_above_box", "right_click_in_box", "shift_click_in_box",
];

/// 몸짓이 입력 구획(박스 구획선 두 줄 사이 · 양끝 포함) 안에서 시작한 수식키 없는 왼쪽 누름인가(= 선택
/// 엔진이 잡는 몸짓). 구획은 답지 화면의 구획선(`─`) 행에서 읽는다 — 이름으로 가르지 않는다.
fn mouse_taken(g: &Value, region: (u64, u64)) -> bool {
    let first = &g["events"][0];
    let m = &first[4];
    let y = first[2].as_u64().unwrap_or(u64::MAX);
    first[0] == "down"
        && first[3] == 1
        && !m["shift"].as_bool().unwrap_or(true)
        && !m["ctrl"].as_bool().unwrap_or(true)
        && !m["alt"].as_bool().unwrap_or(true)
        && (region.0..=region.1).contains(&y)
}

#[test]
fn pane_input_state_the_mouse_rows_follow_the_release_rule() {
    // 마우스 해제 조건 — 잡지 않는 누름(박스 밖 · 다른 버튼 · 수식키)은 선택이 서 있으면 `clear` **하나**,
    // 없으면 아무것도 안 간다. 잡는 누름은 `clear` 없이 몸짓(`sel:<몸짓>@…`)만 — 몸짓이 선택을 다시 정한다.
    let sheet = sheet();
    let gestures = sheet["mouse"]["gestures"].as_array().expect("mouse.gestures");
    let rows = sheet["mouse"]["rows"].as_array().expect("mouse.rows");
    let mut missing = Vec::new();
    for c in PANE_INPUT_CONTRACTS {
        for g in REQUIRED_MOUSE {
            if !rows.iter().any(|r| r["state"] == c.state && r["gesture"] == *g) {
                missing.push(format!("{} × {g}", c.state));
            }
        }
    }
    assert!(missing.is_empty(), "마우스 답지에 못 잰 칸이 있다(생성기 MOUSE 에 넣을 것): {missing:?}");
    let rules: Vec<u64> = sheet["states"]["idle"]["lines"]
        .as_array()
        .unwrap()
        .iter()
        .enumerate()
        .filter(|(_, l)| l.as_str().is_some_and(|l| l.starts_with('─')))
        .map(|(i, _)| i as u64)
        .collect();
    let region = (*rules.first().expect("구획선"), *rules.last().expect("구획선"));
    let mut wrong = Vec::new();
    let mut taken_seen = 0;
    for row in rows {
        let state = row["state"].as_str().unwrap();
        let name = row["gesture"].as_str().unwrap();
        let g = gestures.iter().find(|g| g["gesture"] == name).expect("목록에 없는 몸짓");
        let c = PANE_INPUT_CONTRACTS.iter().find(|c| c.state == state).expect("표에 없는 상태");
        let effects: Vec<String> = serde_json::from_value(row["effects"].clone()).unwrap();
        let ok = if mouse_taken(g, region) {
            taken_seen += 1;
            !effects.is_empty()
                && effects.iter().all(|e| {
                    e.starts_with("sel:point@") || e.starts_with("sel:drag@") || e.starts_with("sel:word@")
                })
        } else {
            match c.stray {
                Rule::ClearThenNormal => effects == ["clear"],
                Rule::Normal => effects.is_empty(),
            }
        };
        if !ok {
            wrong.push(format!("{state} × {name}: {effects:?}"));
        }
    }
    assert!(taken_seen >= PANE_INPUT_CONTRACTS.len() * 4, "잡는 몸짓을 거의 안 쟀다({taken_seen})");
    assert!(wrong.is_empty(), "정본의 마우스 반응이 해제 규칙과 다르다:
  {}", wrong.join("
  "));
}
