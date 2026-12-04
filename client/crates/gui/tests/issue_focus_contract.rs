#[path = "../src/issue_focus.rs"]
#[allow(dead_code)] // The contract tests drive the GUI state machine with fake OS focus.
mod issue_focus;

use std::cell::Cell;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use issue_focus::GuiFocus;
use proto::command::Outgoing;
use proto::{ServerMessage, SessionState, Status};
use serde_json::{Value, json};

const ID: &str = "0123456789abcdef0123456789abcdef";
const OTHER_ID: &str = "ffffffffffffffffffffffffffffffff";

#[test]
fn registration_is_enabled_only_for_local_endpoints() {
    assert!(issue_focus::local_endpoint("tcp:127.0.0.1:0"));
    assert!(issue_focus::local_endpoint("tcp:localhost:0"));
    assert!(!issue_focus::local_endpoint("tcp:192.0.2.5:4567"));
    assert!(!issue_focus::local_endpoint("tcp:127.example:4567"));
}

fn deadline() -> u64 {
    (SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap()
        .as_millis()
        + 5_000) as u64
}

fn status(mut fields: Value) -> Status {
    fields["t"] = json!("status");
    let ServerMessage::Status(status) = serde_json::from_value(fields).unwrap() else {
        panic!("expected a status frame");
    };
    status
}

fn result(pending: &mut Vec<Outgoing>, args: &[&str]) {
    let [frame] = pending.as_slice() else {
        panic!("expected one GUI control frame")
    };
    assert_eq!(
        frame.to_frame(),
        json!({
            "t": "cmd", "action": "plugin_cmd", "name": "__pytmux_issue_focus_v1", "args": args
        })
    );
    pending.clear();
}

fn register(gui: &mut GuiFocus, pending: &mut Vec<Outgoing>) {
    let supported = status(json!({"__pytmux_issue_focus_v1": true}));
    assert!(!gui.observe(&supported, pending));
    result(pending, &["register"]);
    assert!(!gui.observe(&supported, pending));
    assert!(pending.is_empty());
}

fn offer(gui: &mut GuiFocus, until: u64, pending: &mut Vec<Outgoing>) {
    assert!(gui.observe(
        &status(json!({"_issue_focus_v1": {
            "id": ID, "phase": "offer", "deadline": until
        }})),
        pending
    ));
    gui.advance(
        &SessionState::new(),
        pending,
        || true,
        || panic!("offer raised a window"),
        || false,
    );
    result(pending, &[ID, "ready"]);
}

fn activation(id: &str, until: u64) -> Status {
    status(
        json!({"_issue_focus_v1": {"id": id, "phase": "activate", "deadline": until,
                                    "boot": "boot", "session": "registered", "wid": 17, "pane": 8}}),
    )
}

fn selected(boot: &str, session: &str, wid: Option<i64>, pane: i64, remote: bool) -> SessionState {
    let mut state = SessionState::new();
    for frame in [
        json!({"t": "status", "session": session, "boot_id": boot, "active_pane": 8,
               "windows": [{"index": 0, "wid": wid, "name": "same", "active": true, "remote": remote}]}),
        json!({"t": "layout", "cols": 80, "rows": 24, "active": pane,
               "panes": [{"id": pane, "x": 0, "y": 0, "w": 80, "h": 24}]}),
    ] {
        state.apply(serde_json::from_value::<ServerMessage>(frame).unwrap());
    }
    state
}

#[test]
fn activation_requires_an_outstanding_offer_and_exact_live_layout() {
    let mut gui = GuiFocus::default();
    let mut pending = Vec::new();
    let exact = selected("boot", "registered", Some(17), 8, false);
    let until = deadline();
    register(&mut gui, &mut pending);
    offer(&mut gui, until, &mut pending);
    let mut merged = activation(ID, until);
    merged.fields.insert("session".into(), json!("registered"));
    assert!(!gui.observe(&merged, &mut pending));
    gui.advance(
        &exact,
        &mut pending,
        || true,
        || panic!("merged status raised a window"),
        || false,
    );
    assert!(pending.is_empty());
    gui = GuiFocus::default();
    register(&mut gui, &mut pending);
    for id in [ID, OTHER_ID] {
        if id == OTHER_ID {
            offer(&mut gui, until, &mut pending);
        }
        assert!(gui.observe(&activation(id, until), &mut pending));
        gui.advance(
            &exact,
            &mut pending,
            || true,
            || panic!("unmatched offer"),
            || false,
        );
        assert!(pending.is_empty());
    }
    for state in [
        selected("old", "registered", Some(17), 8, false),
        selected("boot", "elsewhere", Some(17), 8, false),
        selected("boot", "registered", Some(18), 8, false),
        selected("boot", "registered", None, 8, false),
        selected("boot", "registered", Some(17), 9, false),
        selected("boot", "registered", Some(17), 8, true),
    ] {
        offer(&mut gui, until, &mut pending);
        gui.observe(&activation(ID, until), &mut pending);
        gui.advance(
            &state,
            &mut pending,
            || true,
            || panic!("wrong selection"),
            || false,
        );
        result(&mut pending, &[ID, "ended"]);
    }
    gui.observe(&activation(ID, 0), &mut pending);
    gui.advance(
        &exact,
        &mut pending,
        || true,
        || panic!("expired handshake"),
        || false,
    );
    assert!(pending.is_empty());
}

#[test]
fn focus_result_uses_observed_foreground_and_raises_at_most_once() {
    let mut gui = GuiFocus::default();
    let mut pending = Vec::new();
    let state = selected("boot", "registered", Some(17), 8, false);
    let raises = Cell::new(0);
    register(&mut gui, &mut pending);
    for focused in [true, false] {
        let until = deadline();
        offer(&mut gui, until, &mut pending);
        gui.observe(&activation(ID, until), &mut pending);
        gui.advance(
            &state,
            &mut pending,
            || true,
            || raises.set(raises.get() + 1),
            || false,
        );
        assert!(pending.is_empty());
        if !focused {
            std::thread::sleep(Duration::from_millis(475));
        }
        gui.advance(
            &state,
            &mut pending,
            || true,
            || panic!("second raise"),
            || focused,
        );
        result(
            &mut pending,
            &[
                ID,
                if focused {
                    "focused"
                } else {
                    "foreground_denied"
                },
            ],
        );
    }
    assert_eq!(raises.get(), 2);
}
