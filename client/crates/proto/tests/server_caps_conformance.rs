//! 교차구현 적합성 — 서버 능력 광고(`server_caps` · pytmux-865)를 정본과 같게 읽는가.
//!
//! 픽스처는 정본 서버의 프레임 짓는 함수가 낸 **그대로**다: `python3 scripts/gen_server_caps.py`
//! (출처 = `pytmuxlib/serverio.py` 의 `server_caps_msg`). 우리가 흉내 낸 프레임이 아니라 서버가
//! 실제로 싣는 프레임을 읽어야 칸 이름 하나가 갈렸을 때 «언제나 옛 서버» 로 조용히 읽는 일이 운다.

use std::collections::{BTreeMap, BTreeSet};

use proto::message::ServerMessage;
use proto::{Command, SessionState};
use serde::Deserialize;

#[derive(Deserialize)]
struct Fixture {
    frame: serde_json::Value,
}

fn frame() -> serde_json::Value {
    let fx: Fixture = serde_json::from_str(include_str!("fixtures/server_caps.json"))
        .expect("server_caps 픽스처를 읽을 수 없다");
    fx.frame
}

fn canon_message() -> ServerMessage {
    serde_json::from_value(frame()).expect("정본 server_caps 프레임을 ServerMessage 로 못 읽었다")
}

/// 정본 서버의 광고를 먹인 새 상태(= 새 서버에 막 붙었다).
fn attached_to_new_server() -> SessionState {
    let mut state = SessionState::new();
    state.apply(canon_message());
    state
}

#[test]
fn the_canonical_frame_is_read_as_server_caps_not_unknown() {
    let msg = canon_message();
    assert_eq!(msg.kind(), "server_caps", "정본 프레임이 우리 변형으로 안 떨어진다: {msg:?}");
}

#[test]
fn every_action_the_server_advertises_is_known_after_the_advert() {
    let state = attached_to_new_server();
    let actions = frame()["actions"].as_array().expect("actions 칸이 목록이 아니다").clone();
    assert!(!actions.is_empty(), "픽스처의 actions 가 비었다 — 생성기가 고장났다");
    let unknown: Vec<&str> = actions
        .iter()
        .filter_map(|a| a.as_str())
        .filter(|a| !state.server_knows(a))
        .collect();
    assert!(unknown.is_empty(), "광고에 있는데 모른다고 답한다: {unknown:?}");
    // 능력 낱말(`caps` · pytmux-853 의 `prompt_edit`)도 같은 집합에 든다 — action 과 겹치지 않는다.
    let caps = frame()["caps"].as_array().map_or(0, Vec::len);
    assert_eq!(state.server_caps().map(|c| c.len()), Some(actions.len() + caps));
}

/// 광고의 action 목록은 명령표 픽스처(`commands.json` — 같은 표를 다른 생성기가 뽑는다)와
/// **같은 집합**이어야 한다. 갈리면 둘 중 하나가 표를 덜 읽고 있다.
#[test]
fn the_advertised_actions_match_the_command_table_fixture() {
    #[derive(Deserialize)]
    struct Commands {
        dispositions: BTreeMap<String, String>,
    }
    let commands: Commands = serde_json::from_str(include_str!("fixtures/commands.json"))
        .expect("commands 픽스처를 읽을 수 없다");
    let table: BTreeSet<String> = commands.dispositions.into_keys().collect();
    let advertised: BTreeSet<String> = frame()["actions"]
        .as_array()
        .unwrap()
        .iter()
        .filter_map(|a| a.as_str().map(str::to_owned))
        .collect();
    assert_eq!(
        advertised, table,
        "server_caps 의 actions 가 명령표 픽스처와 다르다 — 두 생성기를 다시 돌릴 것\n\
         (python3 scripts/check_fixtures.py --write)"
    );
}

/// 새 서버에서는 우리가 보내는 명령이 전부 «안다» 로 답해야 한다.
#[test]
fn every_command_we_send_is_known_by_the_new_server() {
    let state = attached_to_new_server();
    let missing: Vec<&str> = Command::all()
        .iter()
        .map(|cmd| cmd.action())
        .filter(|action| !state.server_knows(action))
        .collect();
    assert!(missing.is_empty(), "새 서버가 모른다고 답하는 우리 명령: {missing:?}");
}

/// 혼합 판 — 광고를 안 하는 옛 서버(첫 프레임이 곧장 layout)에서는 **아무것도** 모른다.
/// 우리가 늘 보내던 명령조차 `false` 다: 이 답은 «새 action 을 보내도 되나» 에만 쓰고,
/// 옛 명령 송신은 이 답과 무관하게 종전대로 간다.
#[test]
fn an_old_server_without_the_advert_knows_nothing() {
    let mut state = SessionState::new();
    assert!(!state.server_knows("split"), "아무것도 안 들었는데 안다고 답한다");
    let layout: ServerMessage =
        serde_json::from_value(serde_json::json!({"t": "layout", "cols": 80, "rows": 24}))
            .unwrap();
    state.apply(layout);
    assert!(state.server_caps().is_none());
    assert!(!state.server_knows("split"));
    assert!(!state.server_knows("ime-fix"));
}

/// 첫 프레임이 아닌 광고는 버린다 — 옛 중간 서버(페더레이션)가 상류의 광고를 흘려도 우리
/// 서버의 능력으로 읽지 않는다.
#[test]
fn an_advert_that_is_not_the_first_frame_is_ignored() {
    let mut state = SessionState::new();
    let layout: ServerMessage =
        serde_json::from_value(serde_json::json!({"t": "layout", "cols": 80, "rows": 24}))
            .unwrap();
    state.apply(layout);
    state.apply(canon_message());
    assert!(state.server_caps().is_none(), "늦게 온 광고를 받아들였다");
    assert!(!state.server_knows("split"));
}

/// 재접속은 들은 것을 버리고 다시 듣는다 — 새 서버 → 옛 서버로 재시작해도 «안다» 가 남지 않는다.
#[test]
fn a_reconnect_forgets_and_relistens() {
    let mut state = attached_to_new_server();
    assert!(state.server_knows("split"));
    state.forget_server_caps();
    assert!(!state.server_knows("split"), "재접속 뒤에도 옛 연결의 광고가 남았다");
    // 재접속한 서버도 새 판이면 다시 안다.
    state.apply(canon_message());
    assert!(state.server_knows("split"));
}

/// 뷰가 apply 앞에서 가로채는 메시지도 «첫 프레임» 창을 닫는다(`observe_frame`).
#[test]
fn an_intercepted_first_frame_still_closes_the_window() {
    let mut state = SessionState::new();
    let pong: ServerMessage = serde_json::from_value(serde_json::json!({"t": "pong"})).unwrap();
    assert!(!state.observe_frame(&pong));
    assert!(!state.observe_frame(&canon_message()));
    assert!(state.server_caps().is_none());
}

// ── 원격 보기의 실효 능력(`view_lacks` · pytmux-875) ──────────────────────────────

fn status(value: serde_json::Value) -> ServerMessage {
    serde_json::from_value(value).expect("status 를 못 읽었다")
}

/// 칸 이름은 정본과 같다 — 픽스처(스펙 `view_lacks_field`)와 우리 상수가 갈리면 원격 보기의
/// 실효 능력을 조용히 못 읽는다(늘 «다 안다» 로 답한다).
#[test]
fn the_view_lacks_field_name_matches_the_canon() {
    let fx: serde_json::Value =
        serde_json::from_str(include_str!("fixtures/server_caps.json")).unwrap();
    assert_eq!(fx["view_lacks_field"].as_str(), Some(proto::server_caps::VIEW_LACKS_FIELD));
}

/// 원격 보기 중 서버가 «상류가 모른다» 고 알린 action 은 광고에 있어도 모른다고 답한다 —
/// 탭 목록이 실린 status 가 갈아 끼우고, 칸이 빠진 온전한 status(로컬 탭 복귀)가 비운다.
#[test]
fn server_knows_answers_for_the_viewed_remote_tab() {
    let mut state = attached_to_new_server();
    let field = proto::server_caps::VIEW_LACKS_FIELD;
    assert!(state.server_knows("split"));
    // 원격 탭으로 — 상류가 split 을 모른다.
    state.apply(status(serde_json::json!({"t": "status", "windows": [], field: ["split"]})));
    assert!(!state.server_knows("split"), "원격 보기에서 빠진 action 을 안다고 답한다");
    assert!(state.server_knows("kill_pane"), "빠지지 않은 action 까지 모른다고 답한다");
    // 조각 status(탭 목록 없음)는 판정을 안 건드린다.
    state.apply(status(serde_json::json!({"t": "status", "gui_focus": {}})));
    assert!(!state.server_knows("split"), "조각 status 가 실효 능력을 지웠다");
    // 로컬 탭 복귀 — 칸이 없는 온전한 status 가 비운다.
    state.apply(status(serde_json::json!({"t": "status", "windows": []})));
    assert!(state.server_knows("split"), "로컬 탭으로 돌아왔는데 여전히 모른다고 답한다");
    // 재접속은 함께 잊는다.
    state.apply(status(serde_json::json!({"t": "status", "windows": [], field: ["split"]})));
    state.forget_server_caps();
    state.apply(canon_message());
    assert!(state.server_knows("split"), "재접속 뒤에도 옛 보기의 실효 능력이 남았다");
}
