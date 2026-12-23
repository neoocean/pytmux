use base64::{Engine, engine::general_purpose::STANDARD};
use serde_json::{Value, json};
use server::features::claude::{
    input_box::{InputRow, input_map},
    promptedit::{self as pe, Act, PromptPane, ViewIn},
    promptsel as ps, promptvim,
};

fn fixture() -> Value {
    serde_json::from_str(include_str!("fixtures/claude/promptedit.json")).unwrap()
}
#[test]
fn vim_raw_copy_clear_and_replay() {
    let mut p = PromptPane::default();
    let ins = rows("abc", "-- INSERT --");
    let normal = rows("abc", "-- NORMAL --");
    let visual = rows("abc", "-- VISUAL --");
    key(&mut p, "left", &view(&ins, 3), 0.);
    p.tick(&view(&normal, 2), 1, 0.31);
    p.tick(&view(&visual, 2), 2, 0.33);
    assert!(p.hold_input(8, &json!({"data":"Aw=="}), 0.34));
    assert!(p.needs_tick(2));
    let a = p.tick(&view(&visual, 2), 2, 0.35);
    assert!(
        matches!(&a[..],[Act::Reply{client:8,msg}] if msg["t"]=="clipboard"&&msg["data"]=="Yw==")
    );
    let input = json!({"t":"input","data":"eA=="});
    assert!(p.hold_input(7, &input, 0.36));
    assert_eq!(writes(&p.tick(&view(&visual, 2), 2, 0.37)), [27]);
    assert_eq!(writes(&p.tick(&view(&normal, 2), 3, 0.68)), b"i");
    assert_eq!(
        p.tick(&view(&ins, 2), 4, 0.7),
        [
            Act::Cells,
            Act::ReplayInput {
                client: 7,
                msg: input
            }
        ]
    );
    assert!(!p.needs_tick(4));
}
#[test]
fn invalid_cells_and_refusal_groups() {
    let mut p = PromptPane::default();
    let l = rows("abc", "? for shortcuts");
    let mut v = view(&l, 3);
    for cell in [
        json!(null),
        json!(1),
        json!([1]),
        json!([true, 0]),
        json!([-1, 2]),
        json!([0, 10000]),
        json!([1.5, 2]),
        json!([1, 2, 3]),
    ] {
        assert!(
            p.motion(1, None, "drag", Some(&cell), None, &v, 0.)
                .is_empty()
        );
        assert!(
            p.motion(1, None, "drag", Some(&json!([1, 2])), Some(&cell), &v, 0.)
                .is_empty()
        );
    }
    v.sync = true;
    assert!(
        matches!(&key(&mut p,"left",&v,0.)[..],[Act::Pass,Act::Notice{key,..}] if key=="ccmsg.psel_sync")
    );
    assert_eq!(key(&mut p, "left", &v, 0.), [Act::Pass]);
    v.sync = false;
    v.imap = None;
    assert!(
        matches!(&key(&mut p,"left",&v,0.)[..],[Act::Pass,Act::Notice{key,..}] if key=="ccmsg.psel_lossy")
    );
    let menu = rows("1. Yes", "? for shortcuts");
    assert!(
        matches!(&key(&mut p,"left",&view(&menu,0),0.)[..],[Act::Pass,Act::Notice{key,..}] if key=="ccmsg.psel_not_prompt")
    );
    assert!(!p.needs_tick(0));
}
#[test]
fn pane_round_trip_with_fake_child() {
    let mut p = PromptPane::default();
    let mut buf = b"fix teh bug".to_vec();
    let mut pos = 7usize;
    let mut log = vec![];
    // 자식이 실제로 받은 바이트만 다음 화면에 반영한다.
    for i in 0..40 {
        let lines = rows(std::str::from_utf8(&buf).unwrap(), "? for shortcuts");
        let v = view(&lines, pos);
        let now = i as f64 * 0.07;
        let a = match i {
            0 | 2 | 4 => key(&mut p, "left", &v, now),
            6 => p.edit(4, Some(json!(42)), "cut", None, &v, now),
            _ => p.tick(&v, i, now),
        };
        for item in &a {
            if let Act::Write(data) = item {
                let mut b = data.as_slice();
                while !b.is_empty() {
                    if let Some(rest) = b.strip_prefix(b"\x1b[D") {
                        pos -= 1;
                        b = rest
                    } else if let Some(rest) = b.strip_prefix(b"\x1b[C") {
                        pos += 1;
                        b = rest
                    } else {
                        assert_eq!(b[0], 127);
                        pos -= 1;
                        buf.remove(pos);
                        b = &b[1..]
                    }
                }
            }
        }
        log.extend(a);
    }
    assert_eq!(buf, b"fix  bug");
    assert_eq!(pos, 4);
    assert!(p.undo_ready());
    assert!(log.contains(&Act::Copy {
        client: 4,
        token: Some(json!(42)),
        text: "teh".into()
    }));
    assert!(
        log.iter()
            .any(|a| matches!(a,Act::Reply{client:4,msg} if msg["result"]=="ok"))
    );
    let l = rows("changed", "? for shortcuts");
    assert_eq!(p.tick(&view(&l, 0), 41, 3.), [Act::Cells]);
    assert!(!p.undo_ready());
}
#[test]
fn spec() {
    let j: Value = serde_json::from_str(include_str!(
        "../../../../pytmuxlib/spec/claude_prompt_sel.json"
    ))
    .unwrap();
    assert_eq!(
        j["keys"],
        json!(ps::KEYS.map(|(key, motion)| json!({"key":key,"motion":motion})))
    );
    assert_eq!(j["mouse"]["gestures"], json!(ps::GESTURES));
    assert_eq!(j["cap"], ps::CAP);
    assert_eq!(
        j["settings"]["select"],
        json!({"name":ps::SELECT_SETTING,"values":ps::SELECT_VALUES,"default":ps::SELECT_DEFAULT})
    );
    assert_eq!(
        j["settings"]["ctrl_a"],
        json!({"name":ps::CTRL_A_SETTING,"values":ps::CTRL_A_VALUES,"default":ps::CTRL_A_DEFAULT})
    );
    assert_eq!(
        j["ctrl_a"],
        json!({"key":ps::CTRL_A_KEY,"line":null,"smart":"ctrl_a","select-all":"select_all"})
    );
    assert_eq!(j["copy"], json!({"key":ps::COPY_KEY,"motion":"copy"}));
    assert_eq!(j["mouse"]["click"], ps::CLICK);
    assert_eq!(j["mouse"]["double_click_s"], ps::DOUBLE_CLICK_S);
    assert_eq!(
        j["motion_bytes"].as_object().unwrap().len(),
        ps::MOTION_BYTES.len()
    );
    for (m, b) in ps::MOTION_BYTES {
        assert_eq!(j["motion_bytes"][m], std::str::from_utf8(b).unwrap())
    }
    let edit = &j["edit"];
    assert_eq!(
        edit["keys"],
        json!(pe::KEY_OPS.map(|(key, op)| json!({"key":key,"op":op})))
    );
    assert_eq!(edit["typing"], pe::TYPING);
    assert_eq!(edit["undo"], json!({"key":pe::UNDO_KEY,"op":"undo"}));
    assert_eq!(edit["ops"], json!(pe::OPS));
    assert_eq!(edit["action"], pe::ACTION);
    assert_eq!(edit["reply"], pe::REPLY);
    assert_eq!(edit["undo_field"], pe::UNDO_FIELD);
}
fn sel_action(a: ps::Action) -> Value {
    use ps::Action::*;
    match a {
        Send(b) => json!(["send", b]),
        Copy(s) => json!(["copy", s]),
        Pass => json!(["pass"]),
        Notice(s) => json!(["notice", s]),
        Psel(c) => json!(["psel", c]),
    }
}
fn edit_action(a: pe::Action) -> Value {
    use pe::Action::*;
    match a {
        Send(b) => json!(["send", b]),
        Copy(s) => json!(["copy", s]),
        Pass => json!(["pass"]),
        Notice(s) => json!(["notice", s]),
        Psel => json!(["psel", []]),
        Paste(s) => json!(["paste", s]),
        Drop => json!(["drop"]),
        Release => json!(["release"]),
        Draft(s, i, t) => json!(["draft", s, [i, t]]),
        Done(b, f, u) => json!(["done", b, f, u]),
    }
}
fn parse<T: serde::de::DeserializeOwned>(v: &Value) -> T {
    serde_json::from_value(v.clone()).unwrap()
}
fn replay(scene: &Value) {
    let mut s = ps::Sel::default();
    let mut e = pe::Ed::default();
    for (i, f) in scene["frames"].as_array().unwrap().iter().enumerate() {
        let rows: Vec<String> = parse(&f["rows"]);
        let xy = parse(&f["xy"]);
        let m = input_map(
            &rows.iter().map(|s| InputRow::Text(s)).collect::<Vec<_>>(),
            &[],
            Some(xy),
            false,
        );
        let why = f["blocked"].as_str().map(|why| {
            [
                "sync",
                "not_prompt",
                "vim",
                "off",
                "popup",
                "no_box",
                "cursor_off",
                "placeholder",
                "clipped",
                "tab",
                "empty",
            ]
            .into_iter()
            .find(|x| *x == why)
            .unwrap()
        });
        let v = ps::View {
            imap: Some(&m),
            xy: Some(xy),
            blocked: why,
            mouse: parse(&scene["mouse"]),
            ..Default::default()
        };
        let t = f["now"].as_f64().unwrap();
        let arg = &f["arg"];
        let kind = f["kind"].as_str().unwrap();
        let (state, acts): (Value, Vec<Value>) = if matches!(kind, "start" | "hold" | "edit") {
            let ev = match kind {
                "start" => pe::Event::Start {
                    op: arg.as_str().unwrap(),
                    sel: Some(&s),
                    view: v,
                    now: t,
                    text: scene["typed"].as_str().unwrap(),
                    undo: scene["undo"].as_str(),
                },
                "hold" => pe::Event::Hold(t),
                _ => pe::Event::Screen(v, t),
            };
            let (next, a) = pe::step(e, ev);
            e = next;
            (
                json!([
                    e.phase,
                    e.before,
                    e.expected,
                    e.lo,
                    e.hi,
                    e.sent,
                    e.branch,
                    e.failed,
                    e.held_since,
                    e.ambig
                ]),
                a.into_iter().map(edit_action).collect(),
            )
        } else {
            let ev = match kind {
                "motion" => ps::Event::Motion(arg.as_str().unwrap(), v, t),
                "input" => ps::Event::Input,
                "mouse" => ps::Event::Mouse(
                    arg[0].as_str().unwrap(),
                    parse(&arg[1]),
                    parse(&arg[2]),
                    v,
                    t,
                ),
                _ => ps::Event::Screen(v, t),
            };
            let (next, a) = ps::step(s, ev);
            s = next;
            (
                json!([
                    s.anchor,
                    s.head,
                    s.text,
                    s.psel,
                    s.waiting(),
                    s.queued(),
                    s.armed,
                    s.probe,
                    s.exact,
                    s.fhard,
                    s.fok,
                    s.lost
                ]),
                a.into_iter().map(sel_action).collect(),
            )
        };
        assert_eq!(json!(acts), f["actions"], "{} {i} {kind}", scene["name"]);
        assert_eq!(state, f["state"], "{} {i} {kind}", scene["name"]);
    }
}
#[test]
fn python_steps() {
    for scene in fixture()["scenes"].as_array().unwrap() {
        replay(scene)
    }
}

#[test]
fn python_vim_commands() {
    for frames in fixture()["vim"].as_array().unwrap() {
        let mut pane = PromptPane::default();
        let mut start = true;
        for (seq, frame) in frames.as_array().unwrap().iter().enumerate() {
            let command = frame[0].as_str().unwrap();
            let lines: Vec<String> = parse(&frame[1]);
            let (x, y) = parse(&frame[2]);
            let mut v = view(&lines, 0);
            v.cursor = (x, y);
            v.imap = Some(input_map(
                &lines.iter().map(|s| InputRow::Text(s)).collect::<Vec<_>>(),
                &[],
                Some((Some(x), y)),
                false,
            ));
            let t = frame[3].as_f64().unwrap() + 1e-8 * seq as f64;
            let actions = if !start {
                pane.tick(&v, seq as u64, t)
            } else if pe::OPS.contains(&command) {
                pane.edit(1, None, command, Some(&json!("X")), &v, t)
            } else {
                key(&mut pane, command, &v, t)
            };
            assert_eq!(json!(writes(&actions)), frame[4], "{seq} {command}");
            start = frame.get(5).is_some();
            if start {
                assert_eq!(json!(pane.cells()), frame[5], "{seq} {command}");
                assert!(!pane.needs_tick(seq as u64));
                if frame[6] != "" {
                    assert_eq!(
                        key(&mut pane, "copy", &v, t),
                        [Act::Copy {
                            client: 1,
                            token: Some(json!(37)),
                            text: parse(&frame[6])
                        }]
                    );
                }
            }
        }
    }
}

#[test]
fn python_gate_release_and_draft() {
    let data = fixture();
    let gate = &data["gate"];
    for timeout in [false, true] {
        let mut p = PromptPane::default();
        let lines = rows("abc", "? for shortcuts");
        let v = view(&lines, 3);
        key(&mut p, "select_all", &v, 0.);
        p.tick(&v, 1, 0.01);
        p.tick(&v, 1, 0.3);
        p.edit(1, None, "delete", None, &v, 0.31);
        for item in gate["replay"].as_array().unwrap() {
            let client = parse(&item[1]);
            assert!(if item[0] == "input" {
                p.hold_input(client, &item[2], 0.32)
            } else {
                p.hold_paste(client, item[2].as_str().unwrap(), 0.32)
            });
        }
        if timeout {
            let a = p.tick(&v, 2, 4.);
            assert!(
                matches!(&a[..], [Act::Reply{msg,..}, Act::Notice{..}]
                if msg["text"] == gate["draft"]),
                "{a:?}"
            );
        } else {
            let empty = rows("", "? for shortcuts");
            let v = view(&empty, 0);
            p.tick(&v, 2, 0.4);
            let a = p.tick(&v, 2, 0.5);
            let replay: Vec<_> = a
                .iter()
                .filter_map(|a| match a {
                    Act::ReplayInput { client, msg } => Some(json!(["input", client, msg])),
                    Act::ReplayPaste { client, text } => Some(json!(["paste", client, text])),
                    _ => None,
                })
                .collect();
            assert_eq!(json!(replay), gate["replay"]);
        }
        assert!(!p.hold_paste(2, "released", 5.));
    }
}
#[test]
fn vim_screens() {
    for frame in fixture()["screens"].as_array().unwrap() {
        let lines: Vec<String> = parse(&frame[0]);
        assert_eq!(
            frame[2],
            promptvim::screen_mode(&lines, 1, parse(&frame[1]))
        );
        assert_eq!(frame[3], promptvim::uncertain_footer(&lines, 1))
    }
}

fn rows(text: &str, footer: &str) -> Vec<String> {
    vec![
        "─".repeat(40),
        format!("❯ {text}"),
        "─".repeat(40),
        footer.into(),
    ]
}
fn view(lines: &[String], pos: usize) -> ViewIn<'_> {
    let cursor = (pos + 2, 1);
    let im = input_map(
        &lines.iter().map(|s| InputRow::Text(s)).collect::<Vec<_>>(),
        &[],
        Some((Some(cursor.0), 1)),
        false,
    );
    ViewIn {
        lines,
        cursor,
        cursor_hidden: false,
        claude: true,
        sync: false,
        mouse: (0, false),
        session_id: Some("A"),
        imap: Some(im),
    }
}
fn key(p: &mut PromptPane, m: &str, v: &ViewIn, t: f64) -> Vec<Act> {
    p.motion(1, Some(json!(37)), m, None, None, v, t)
}
fn writes(a: &[Act]) -> Vec<u8> {
    a.iter()
        .flat_map(|a| match a {
            Act::Write(b) => b.clone(),
            _ => vec![],
        })
        .collect()
}
#[test]
fn pane_gate_reply_and_undo() {
    let mut p = PromptPane::default();
    let l = rows("abc", "? for shortcuts");
    let v = view(&l, 3);
    assert_eq!(writes(&key(&mut p, "left", &v, 0.)), b"\x1b[D");
    assert!(
        p.edit(1, None, "replace", Some(&json!("x")), &v, 0.01)
            .is_empty()
    );
    assert!(p.hold_input(2, &json!({"data":"eQ=="}), 0.02));
    assert!(p.hold_paste(3, "z", 0.03));
    assert_eq!(writes(&p.tick(&view(&l, 2), 1, 0.04)), b"\x1b[C");
    p.tick(&v, 2, 0.06);
    assert_eq!(writes(&p.tick(&v, 2, 0.12)), [127]);
    let shorter = rows("ab", "? for shortcuts");
    let after = view(&shorter, 2);
    p.tick(&after, 3, 0.14);
    let a = p.tick(&after, 3, 0.21);
    assert!(
        matches!(&a[..],[Act::ReplayInput{client:1,msg},Act::ReplayInput{client:2,..},Act::ReplayPaste{client:3,..},Act::Reply{msg:r,..}] if msg["data"]==STANDARD.encode("x")&&r["result"]=="ok"),
        "{a:?}"
    );
    assert!(!p.hold_paste(3, "w", 0.22));
    let replaced = rows("abxyz", "? for shortcuts");
    let v = view(&replaced, 5);
    assert_eq!(p.tick(&v, 4, 0.55), [Act::Cells]);
    assert!(p.undo_ready());
    let a = p.edit(1, None, "undo", None, &v, 0.6);
    assert!(writes(&a).contains(&21));
    let empty = rows("", "? for shortcuts");
    let ev = view(&empty, 0);
    p.tick(&ev, 5, 0.61);
    assert_eq!(p.tick(&ev, 5, 0.68), [Act::Paste("abc".into())]);
    let original = view(&l, 3);
    p.tick(&original, 6, 0.7);
    let a = p.tick(&original, 6, 0.8);
    assert!(
        a.iter()
            .any(|a| matches!(a,Act::Reply{msg,..} if msg["result"]=="ok"&&msg["op"]=="undo"))
    );
    assert!(!p.undo_ready());
}
#[test]
fn hidden_cursor_and_vim_timeout() {
    let mut pane = PromptPane::default();
    let normal = rows("abc", "? for shortcuts");
    let mut v = view(&normal, 2);
    v.cursor_hidden = true;
    assert!(matches!(&key(&mut pane, "left", &v, 0.)[..],
        [Act::Pass, Act::Notice { key, .. }] if key == "ccmsg.psel_lossy"));
    let lines = rows("abc", "-- INSERT --");
    let mut v = view(&lines, 2);
    v.cursor_hidden = true;
    assert_eq!(key(&mut pane, "left", &v, 0.), [Act::Pass]);
    v.cursor_hidden = false;
    assert_eq!(writes(&key(&mut pane, "left", &v, 0.)), [27]);
    assert!(pane.hold_paste(42, "held", 0.1));
    assert!(pane.tick(&v, 0, 0.31).is_empty());
    assert!(pane.needs_tick(0));
    assert_eq!(
        pane.tick(&v, 0, 2.5),
        [Act::ReplayPaste {
            client: 42,
            text: "held".into()
        }]
    );
    assert!(!pane.needs_tick(0));
    assert!(!pane.hold_input(42, &Value::Null, 2.6));
}

#[test]
fn vim_round_trip() {
    for op in ["delete", "replace"] {
        let mut p = PromptPane::default();
        let ins = rows("abc", "-- INSERT --");
        let normal = rows("abc", "-- NORMAL --");
        let visual = rows("abc", "-- VISUAL --");
        assert_eq!(writes(&key(&mut p, "left", &view(&ins, 3), 0.)), [27]);
        assert!(p.tick(&view(&normal, 2), 1, 0.1).is_empty());
        assert_eq!(writes(&p.tick(&view(&normal, 2), 1, 0.31)), b"v");
        assert_eq!(p.tick(&view(&visual, 2), 2, 0.33), [Act::Cells]);
        assert_eq!(p.cells(), [(1, 4, 5)]);
        assert_eq!(
            key(&mut p, "copy", &view(&visual, 2), 0.34),
            [Act::Copy {
                client: 1,
                token: Some(json!(37)),
                text: "c".into()
            }]
        );
        let a = p.edit(1, None, op, Some(&json!("한")), &view(&visual, 2), 0.35);
        let end = rows("ab", "-- INSERT --");
        if op == "delete" {
            assert_eq!(writes(&a), b"d");
            let shorter = rows("ab", "-- NORMAL --");
            assert_eq!(writes(&p.tick(&view(&shorter, 1), 3, 0.4)), b"a");
            assert_eq!(p.tick(&view(&end, 2), 4, 0.5), [Act::Cells]);
        } else {
            assert_eq!(writes(&a), b"c");
            assert_eq!(writes(&p.tick(&view(&end, 2), 3, 0.4)), "한".as_bytes());
        }
        assert!(p.cells().is_empty());
        assert!(!p.needs_tick(5));
    }
}
fn fail(p: &mut PromptPane, v: &ViewIn, t: f64) -> Vec<Act> {
    key(p, "select_all", v, t);
    p.tick(v, 1, t + 0.01);
    p.tick(v, 1, t + 0.3);
    assert!(!writes(&p.edit(1, None, "replace", Some(&json!("a")), v, t + 0.31)).is_empty());
    assert!(p.hold_paste(2, "b\r\n", t + 0.32));
    assert!(p.hold_input(2, &json!({"data":STANDARD.encode(b"\x1b[Dq")}), t + 0.33));
    let a = p.tick(v, 2, t + 4.);
    assert!(
        a.iter().any(
            |a| matches!(a,Act::Reply{msg,..} if msg["text"]=="ab\nq"&&msg["result"]=="draft")
        ),
        "{a:?}"
    );
    a
}
#[test]
fn disable_and_rearm() {
    for case in fixture()["rearm"].as_array().unwrap() {
        let mut p = PromptPane::default();
        let l = rows("abc", "? for shortcuts");
        let mut v = view(&l, 3);
        fail(&mut p, &v, 0.);
        let a = fail(&mut p, &v, 5.);
        assert!(
            a.iter()
                .any(|a| matches!(a,Act::Notice{key,..} if key=="ccmsg.pedit_off"))
        );
        assert_eq!(key(&mut p, "left", &v, 9.), [Act::Pass]);
        v.session_id = case[0].as_str();
        let t = 9. + case[1].as_f64().unwrap();
        let a = key(&mut p, "left", &v, t);
        assert_eq!(!writes(&a).is_empty(), case[2]);
        if case[2] == true {
            p.user_input();
            let a = fail(&mut p, &v, t + 1.);
            assert_eq!(
                a.iter()
                    .any(|a| matches!(a,Act::Notice{key,..} if key=="ccmsg.pedit_off")),
                case[3] == 1
            );
        }
    }
}
