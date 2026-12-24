//! 원격 페더레이션의 규칙을 정본에서 뽑은 대본과 대조한다. ssh 는 띄우지 않는다.
//!
//! 픽스처: `python3 client/scripts/gen_srv_remote_fixture.py`

use std::collections::{BTreeSet, HashMap, HashSet};
use std::time::Duration;

use serde_json::{Map, Value, json};
use server::remote::relay::Images;
use server::remote::search::{Answer, merge, plan};
use server::remote::transport::{Hello, read_token};
use server::remote::{
    Backoff, Federation, Intake, LinkSpec, NestEvent, NestPane, NestScanner, NestTarget, PushScope,
    PushStep, RemoteError, Route, StatusPush, TabDetach, Upstream, actions, intake, nest,
    nest_target, notice, route_command, sshwrap,
};
use sha2::{Digest, Sha256};

fn fixture() -> Value {
    serde_json::from_str(include_str!("fixtures/remote/remote.json")).unwrap()
}

fn rows<'a>(v: &'a Value, key: &str) -> &'a [Value] {
    let rows = v[key].as_array().unwrap();
    assert!(!rows.is_empty(), "{key} 가 비었다");
    rows
}

fn string(v: &Value) -> Option<String> {
    v.as_str().map(str::to_owned)
}

fn num(v: &Value) -> usize {
    usize::try_from(v.as_u64().unwrap()).unwrap()
}

/// `@rep:<횟수>:<조각>` 을 편다.
fn expand(v: &Value) -> Value {
    match v {
        Value::String(s) => match s.strip_prefix("@rep:").and_then(|r| r.split_once(':')) {
            Some((n, unit)) => unit.repeat(n.parse().unwrap()).into(),
            None => v.clone(),
        },
        Value::Array(a) => a.iter().map(expand).collect(),
        Value::Object(o) => o
            .iter()
            .map(|(k, x)| (k.clone(), expand(x)))
            .collect::<Map<_, _>>()
            .into(),
        _ => v.clone(),
    }
}

/// 긴 글을 지문으로 접는다.
fn fold(v: &Value) -> Value {
    match v {
        Value::String(s) if s.chars().count() > 200 => {
            let digest: String = Sha256::digest(s.as_bytes())[..8]
                .iter()
                .map(|b| format!("{b:02x}"))
                .collect();
            format!("@sha:{}:{digest}", s.chars().count()).into()
        }
        Value::Array(a) => a.iter().map(fold).collect(),
        Value::Object(o) => o
            .iter()
            .map(|(k, x)| (k.clone(), fold(x)))
            .collect::<Map<_, _>>()
            .into(),
        _ => v.clone(),
    }
}

struct Client {
    num: u64,
    view: Option<String>,
    caps: HashSet<String>,
    announced: HashSet<String>,
}

/// 상태를 바꾸는 프레임을 링크의 스레드가 가르는 대로 넘긴다.
fn absorb(fed: &mut Federation, host: &str, serial: u64, msg: Value) -> Upstream {
    match intake(msg) {
        Intake::State(v) => fed.on_frame(host, serial, v),
        other => panic!("{other:?}"),
    }
}

/// 무엇이 와도 받는다.
fn any(fed: &mut Federation, serial: u64, msg: Value) {
    if let Intake::State(v) = intake(msg) {
        fed.on_frame("h", serial, v);
    }
}

/// 대본 하나를 도는 무대.
struct Stage {
    fed: Federation,
    /// 링크마다 하나다. 값은 (연결 번호, 그림).
    images: HashMap<String, (u64, Images)>,
    clients: Vec<Client>,
}

impl Stage {
    fn attach(&mut self, spec: &Value) {
        self.fed.attach(LinkSpec::from_value(spec)).unwrap();
    }

    fn frame(&mut self, host: &str, msg: &Value) -> Value {
        let Some(serial) = self.fed.link(host).map(|l| l.serial) else {
            return Value::Null;
        };
        let mut events = Vec::new();
        let msg = match intake(expand(msg)) {
            Intake::Ignore => return json!({"events": events}),
            Intake::State(v) => v,
            Intake::Relay(d) => {
                let of = self.images.entry(host.to_owned()).or_default();
                if of.0 != serial {
                    *of = (serial, Images::default());
                }
                of.1.note(&d.msg);
                for c in &mut self.clients {
                    let sees = c.view.as_deref() == Some(host);
                    if !sees || !d.reaches(c.num, |cap| c.caps.contains(cap)) {
                        continue;
                    }
                    let frames = if d.is_image() {
                        of.1.frames(&d.msg, &mut c.announced)
                    } else {
                        vec![d.msg.clone()]
                    };
                    // 정본은 새로 알릴 것이 없는 `img-put` 을 보내지 않는다.
                    if !frames.is_empty() {
                        events.push(json!(["frames", c.num, frames]));
                    }
                }
                return json!({"events": events});
            }
        };
        match self.fed.on_frame(host, serial, msg) {
            Upstream::Ignore | Upstream::SearchReply(_) => {}
            Upstream::Status(change) => {
                events.push(json!(["push", change.tabs_changed]));
                assert!(!change.merged_late, "알린 적이 없다");
            }
            Upstream::End(end) => {
                self.fed.drop_link(host);
                return json!({"events": events, "end": end.reconnects()});
            }
        }
        json!({"events": events})
    }

    fn command(&self, a: &[Value]) -> Value {
        let view = a[0].as_str();
        let routed = route_command(
            &self.fed,
            view,
            a[1].as_u64().unwrap(),
            num(&a[2]),
            a[3].clone(),
        );
        let mut now = view.filter(|_| !routed.leave_view).map(str::to_owned);
        let events = match routed.route {
            Route::Attach(s) => json!([["attach", s.host, s.endpoint, s.via]]),
            Route::DetachTab(i) => json!([["detach_tab", i]]),
            Route::Detach(host) => json!([["detach", host]]),
            Route::NewWindow(s) => json!([["new_window", s.host, s.endpoint]]),
            Route::View { host, msg } => {
                now = Some(host.clone());
                json!([["write", host, msg]])
            }
            Route::Upstream(msg) => json!([["write", now, msg]]),
            Route::Notice(msg) => json!([["notice", msg]]),
            Route::RefuseImeFix(msg) => json!([["refuse", msg, "remote"]]),
            Route::Local { msg, window_switch } => json!([["local", msg, window_switch]]),
            Route::Drop => json!([]),
        };
        json!({"events": events, "view": now})
    }

    fn search(&self, a: &[Value]) -> Value {
        let mut out = a[1].as_object().unwrap().clone();
        let mut asked = Vec::new();
        if let Some(ask) = plan(&self.fed, &mut out, Some(&a[2])) {
            let mut answers = Vec::new();
            for link in self.fed.links() {
                asked.push(json!([link.host, "q", ask.hops, ask.limit]));
                let reply = &a[3][&link.host];
                let answer = match reply[0].as_str() {
                    Some("ok") => Answer::Got(expand(&reply[1])),
                    Some("down") => Answer::Down,
                    _ => Answer::TimedOut,
                };
                answers.push((link.host.clone(), answer));
            }
            merge(&self.fed, num(&a[0]), &mut out, &answers);
        }
        json!({"out": out, "asked": asked})
    }

    fn step(&mut self, op: &[Value]) -> Value {
        let a = &op[1..];
        match op[0].as_str().unwrap() {
            "attach" => self.attach(&a[0]),
            "frame" => return self.frame(a[0].as_str().unwrap(), &a[1]),
            "tabs" => return self.fed.tabs(num(&a[0]), a[1].as_str()).into(),
            "at" => {
                let hit = self.fed.tab_at(num(&a[0]), a[1].as_i64().unwrap());
                return hit.map_or(Value::Null, |(l, ri)| json!([l.host, ri]));
            }
            "pin" => {
                self.fed
                    .set_pinned(num(&a[0]), a[1].as_i64().unwrap(), a[2].as_bool());
            }
            "hide" => {
                let out = self.fed.detach_tab(num(&a[0]), a[1].as_i64().unwrap());
                return match out {
                    TabDetach::NotRemote => json!("no"),
                    TabDetach::Hidden { .. } => json!("hidden"),
                    TabDetach::LastTab { host } => {
                        self.fed.detach(Some(&host));
                        json!("last")
                    }
                };
            }
            "detach" => {
                self.fed.detach(a[0].as_str());
            }
            "saved" => return self.fed.to_saved().into(),
            "restore" => {
                for saved in a[0].as_array().unwrap() {
                    self.attach(saved);
                    self.fed.restore_sticky(saved);
                }
            }
            "view_status" => {
                let tabs: Vec<Value> = (0..2)
                    .map(|i| {
                        json!({"index": i, "name": format!("t{i}"), "active": true, "pinned": i == 0,
                               "bell": i == 1, "activity": false, "claude_done": false})
                    })
                    .collect();
                // 세션 이름과 테두리는 정본이 서버의 값으로 다시 덮는다.
                let mut local = a[1].clone();
                local["session"] = json!("main");
                local["single_border"] = json!(true);
                let got = self
                    .fed
                    .status_for_viewer(a[0].as_str().unwrap(), &local, &tabs);
                return got.unwrap_or(Value::Null);
            }
            "active" => {
                return json!(
                    self.fed
                        .active_tab_index(num(&a[0]), a[1].as_str().unwrap())
                );
            }
            "cmd" => return self.command(a),
            "search" => return self.search(a),
            other => panic!("모르는 걸음 {other}"),
        }
        Value::Null
    }
}

#[test]
fn every_script_plays_out_like_the_canon() {
    let f = fixture();
    let mut kinds = BTreeSet::new();
    for (i, play) in rows(&f, "plays").iter().enumerate() {
        let clients = play["clients"].as_array().unwrap().iter().map(|c| Client {
            num: c[0].as_u64().unwrap(),
            view: string(&c[1]),
            caps: serde_json::from_value(c[2].clone()).unwrap(),
            announced: HashSet::new(),
        });
        let mut stage = Stage {
            images: HashMap::new(),
            fed: Federation::default(),
            clients: clients.collect(),
        };
        let results = rows(play, "results");
        for (n, op) in rows(play, "ops").iter().enumerate() {
            let op_parts = op.as_array().unwrap();
            kinds.insert(op_parts[0].as_str().unwrap().to_owned());
            let got = fold(&stage.step(op_parts));
            assert_eq!(got, results[n], "대본 {i} 걸음 {n}: {op}");
        }
    }
    assert_eq!(kinds.len(), 13, "{kinds:?}");
}

#[test]
fn the_action_sets_are_the_canon_ones() {
    let f = &fixture()["actions"];
    let set = |names: &[&str]| json!(names.iter().collect::<BTreeSet<_>>());
    let relay = [actions::RELAY_BEFORE_CAPS, actions::RELAY_ADDED].concat();
    assert_eq!(set(actions::RELAY_BEFORE_CAPS), f["before"]);
    assert_eq!(set(&relay), f["relay"]);
    assert_eq!(set(actions::REQ_TOKEN), f["token"]);
    assert_eq!(set(actions::BLOCK), f["block"]);
}

#[test]
fn ssh_command_lines_and_refusals_match() {
    let f = &fixture()["transport"];
    for case in rows(f, "argv") {
        let allow: Vec<String> = serde_json::from_value(case["allow"].clone()).unwrap();
        let got = match LinkSpec::from_value(&case["spec"]).ssh_argv(&allow) {
            Ok(argv) => json!({"argv": argv}),
            Err(e) => json!({"error": e.to_value()}),
        };
        assert_eq!(got, case["out"], "{} allow {allow:?}", case["spec"]);
    }
}

#[test]
fn handshake_lines_and_failures_match() {
    let f = &fixture()["transport"];
    let own = f["own_token"].as_str().unwrap();
    for case in rows(f, "handshakes") {
        let (line, err) = (
            case["line"].as_str().unwrap(),
            case["stderr"].as_str().unwrap(),
        );
        let got = match read_token(line.as_bytes(), own) {
            Some(Ok(token)) => json!({"token": token}),
            Some(Err(e)) => json!({"error": e.to_value()}),
            None => {
                let output = if err.is_empty() { line } else { err };
                let spec = LinkSpec::from_value(&case["spec"]);
                json!({"error": spec.handshake_error(output.as_bytes()).to_value()})
            }
        };
        assert_eq!(got, case["out"], "{case}");
    }
    // 토큰을 아직 모르는 서버는 빈 토큰을 자기 것으로 보지 않는다.
    assert_eq!(read_token(b"TOKEN \n", ""), Some(Ok(String::new())));
    let garbled = LinkSpec::default().handshake_error(&[0xbd, 0xc7, 0xc7, 0xe0]);
    assert_eq!(garbled.key(), Some("rerr.handshake_fail"));
}

#[test]
fn hello_frames_match() {
    for case in rows(&fixture(), "hellos") {
        let caps: Vec<&str> = case["caps"]
            .as_array()
            .unwrap()
            .iter()
            .filter_map(Value::as_str)
            .collect();
        let hello = Hello {
            cols: 100,
            rows: 30,
            ambiguous_wide: case["wide"] == true,
            caps: &caps,
            cell_px: serde_json::from_value(case["px"].clone()).unwrap(),
            token: case["token"].as_str().unwrap(),
        };
        assert_eq!(hello.to_value(), case["out"]);
    }
}

#[test]
fn notices_match() {
    let f = &fixture()["notices"];
    // 픽스처의 사유와 같은 꼴을 공개 API 로 짓는다. 글이 같으면 되므로 키만 갈아 끼워 견준다.
    let err = RemoteError::plain("사유 {n}");
    let made = |e: Option<&RemoteError>| {
        [
            ("attach_failed", notice::attach_failed("h", e)),
            ("new_tab_failed", notice::new_tab_failed("h", e)),
            ("reconnect_gave_up", notice::reconnect_gave_up("h", 8, e)),
            ("restore_failed", notice::restore_failed("h", e)),
            ("nest_failed", notice::nest_failed("h", e)),
        ]
    };
    let mut all: HashMap<String, Value> = HashMap::new();
    for (name, msg) in made(None) {
        all.insert(name.into(), msg);
    }
    for (name, mut msg) in made(Some(&err)) {
        assert_eq!(msg["detail"], err.to_value());
        msg["detail"] = f["err"].clone();
        all.insert(format!("{name}_why"), msg);
    }
    for (name, msg) in [
        ("attach_merged", notice::attach_merged("h")),
        ("attach_silent", notice::attach_silent("h")),
        ("attach_merged_late", notice::attach_merged_late("h")),
        ("reconnected", notice::reconnected("h", 3)),
        ("nest_merged", notice::nest_merged("h")),
        ("nest_blocked", notice::nest_blocked("tcp:far:1")),
    ] {
        all.insert(name.into(), msg);
    }
    let want = f["out"].as_object().unwrap();
    assert_eq!(want.len(), all.len());
    for (name, msg) in want {
        assert_eq!(&all[name], msg, "{name}");
    }
    assert_eq!(f["delays"], json!(Backoff::DELAYS));
}

#[test]
fn a_late_status_is_reported_once() {
    let mut fed = Federation::default();
    let link = fed
        .attach(LinkSpec::from_value(&json!({"host": "h"})))
        .unwrap();
    link.silent_notified = true;
    let serial = link.serial;
    let mut late = |windows: Value| {
        let msg = json!({"t": "status", "windows": windows});
        match absorb(&mut fed, "h", serial, msg) {
            Upstream::Status(c) => c.merged_late,
            other => panic!("{other:?}"),
        }
    };
    assert!(!late(json!([])));
    assert!(late(json!([{"name": "a"}])));
    assert!(!late(json!([{"name": "b"}])));
}

#[test]
fn status_pushes_coalesce_like_the_canon() {
    for steps in rows(&fixture(), "pushes") {
        let mut push = StatusPush::default();
        let names = |s: Option<PushScope>| match s {
            None => json!([]),
            Some(PushScope::Everyone) => json!(["all"]),
            Some(PushScope::Viewers) => json!(["viewers"]),
        };
        for step in steps.as_array().unwrap() {
            let now = Duration::from_millis(step[1].as_u64().unwrap());
            if step[0] == "fire" {
                assert_eq!(names(push.fire(now)), step[2], "{step}");
                continue;
            }
            let (sent, wait) = match push.request(now, step[2] == true) {
                PushStep::Now(scope) => (Some(scope), None),
                PushStep::After(d) => (None, Some(d.as_millis() as u64)),
                PushStep::Queued => (None, None),
            };
            assert_eq!(
                (names(sent), json!(wait)),
                (step[3].clone(), step[4].clone()),
                "{step}"
            );
        }
    }
}

#[test]
fn backoff_gives_up() {
    let mut b = Backoff::default();
    let mut total = 0;
    while let Some(d) = b.next_delay() {
        total += d.as_secs();
        assert!(b.attempt() <= 8);
    }
    assert_eq!((b.attempt(), total), (8, 121));
    assert_eq!(b.next_delay(), None);
}

/// 토큰은 순번이라 짐작된다. 물은 연결에서 온 회신만 받아야 한다.
#[test]
fn a_search_reply_from_another_link_is_not_accepted() {
    let mut fed = Federation::default();
    for host in ["b", "c"] {
        fed.attach(LinkSpec::from_value(&json!({"host": host})))
            .unwrap();
    }
    let (b, c) = (fed.links()[0].serial, fed.links()[1].serial);
    let mut out = json!({"items": [], "cap": 9}).as_object().unwrap().clone();
    let ask = plan(&fed, &mut out, None).unwrap();
    let mut waiters = server::remote::search::Waiters::default();
    let (token, msg) = waiters.ask(b, "찾기", ask);
    assert_eq!(
        msg,
        json!({"t": "cmd", "action": "search_all", "query": "찾기", "hops": 1, "limit": 9,
               "_req_token": "sa:1"})
    );
    let reply = json!({"t": "search_results", "_req_token": token, "items": []});
    assert!(matches!(
        absorb(&mut fed, "c", c, reply.clone()),
        Upstream::SearchReply(_)
    ));
    assert_eq!(waiters.accept(c, &reply), None);
    assert_eq!(
        waiters.accept(b, &reply),
        Some(token),
        "위조가 기다림을 지웠다"
    );
    assert_eq!(waiters.accept(b, &reply), None);
}

/// 같은 호스트에 다시 붙은 뒤 옛 연결의 프레임이 늦게 와도 새 링크를 건드리지 않는다.
#[test]
fn frames_from_a_replaced_connection_are_ignored() {
    let spec = LinkSpec::from_value(&json!({"host": "h"}));
    let mut fed = Federation::default();
    let old = fed.attach(spec.clone()).unwrap().serial;
    let new = fed.attach(spec).unwrap().serial;
    let msg = json!({"t": "status", "windows": [{"name": "a"}]});
    assert_eq!(absorb(&mut fed, "h", old, msg.clone()), Upstream::Ignore);
    assert!(!fed.link("h").unwrap().is_merged());
    assert!(matches!(absorb(&mut fed, "h", new, msg), Upstream::Status(_)));
    assert!(fed.link("h").unwrap().is_merged());
}

#[test]
fn copy_replies_and_image_requests() {
    let hash = "a".repeat(32);
    assert_eq!(
        Federation::image_request(&json!({"hash": hash}), 4),
        Some(json!({"t": "img-get", "hash": hash, "_req_token": 4}))
    );
    assert_eq!(Federation::image_request(&json!({"hash": "../x"}), 4), None);
    for (msg, copy) in [
        (
            json!({"t": "selection", "text": "a", "_req_token": 4}),
            true,
        ),
        (
            json!({"t": "selection", "text": "", "_req_token": 4}),
            false,
        ),
        (json!({"t": "selection", "text": "a"}), false),
    ] {
        match intake(msg) {
            Intake::Relay(d) => assert_eq!(d.is_copy_reply(), copy),
            other => panic!("{other:?}"),
        }
    }
}

#[test]
fn ssh_arguments_and_hosts_match() {
    let f = &fixture()["nest"];
    let dest = |d: Option<nest::SshDest>| {
        let d = d.unwrap_or_default();
        json!([d.dest, d.jump.unwrap_or_default()])
    };
    for case in rows(f, "parse") {
        let argv: Vec<String> = serde_json::from_value(case["argv"].clone()).unwrap();
        assert_eq!(
            dest(Some(sshwrap::parse_dest_jump(&argv))),
            case["out"],
            "{argv:?}"
        );
    }
    // 래퍼의 기록은 첫 줄이 프로그램 이름이다. 옛 래퍼는 인자만 실었다 — 둘 다 같은 목적지로 읽는다.
    for case in rows(f, "report") {
        let lines: Vec<String> = serde_json::from_value(case["lines"].clone()).unwrap();
        let argv = sshwrap::report_argv(lines.iter().map(String::as_str));
        assert_eq!(json!(argv), case["argv"], "{lines:?}");
        assert_eq!(
            dest(Some(sshwrap::parse_dest_jump(&argv))),
            case["out"],
            "{lines:?}"
        );
    }
    for case in rows(f, "tree") {
        let argvs: Vec<Vec<String>> = serde_json::from_value(case["argvs"].clone()).unwrap();
        assert_eq!(dest(nest::tree_dest(&argvs)), case["out"], "{argvs:?}");
    }
    for case in rows(f, "match") {
        let (a, b) = (case[0].as_str().unwrap(), case[1].as_str().unwrap());
        assert_eq!(nest::host_match(a, b), case[2] == true, "{a:?} ~ {b:?}");
    }
    for case in rows(f, "local") {
        let name = case[0].as_str().unwrap();
        let ssh = nest::SshDest {
            dest: name.to_owned(),
            jump: Some("J".into()),
        };
        let is_endpoint = name.starts_with('/') || name.starts_with("tcp:");
        match nest_target(&Federation::default(), ssh) {
            NestTarget::Attach(s) if case[1] == true => {
                assert_eq!((s.endpoint.as_deref(), s.jump), (Some(name), None));
            }
            NestTarget::Attach(s) => {
                assert!(!is_endpoint, "{name}: 다른 기계로 직결한다");
                assert_eq!(
                    (s.host.as_deref(), s.jump.as_deref()),
                    (Some(name), Some("J"))
                );
            }
            NestTarget::Blocked => assert!(is_endpoint && case[1] == false, "{name}"),
            NestTarget::Merged => panic!("{name}"),
        }
    }
}

#[test]
fn nest_marks_are_found_across_read_boundaries() {
    let f = &fixture()["nest"];
    assert_eq!(nest::ACK, f["ack"].as_str().unwrap().as_bytes());
    let own = f["token"].as_str().unwrap();
    let long = |i: &Value| {
        let text = f["long"][i.to_string()].as_str().unwrap();
        text.replace("{A8192}", &"A".repeat(8192))
    };
    for case in rows(f, "scans") {
        let text = string(&case["text"]).unwrap_or_else(|| long(&case["stream"]));
        let mut rest = text.as_bytes();
        let mut scanner = NestScanner::default();
        let (mut pane, mut asked) = (NestPane::default(), Vec::new());
        for n in case["cuts"].as_array().unwrap() {
            let (now, later) = rest.split_at(num(n).min(rest.len()));
            rest = later;
            for event in scanner.feed(now) {
                match event {
                    NestEvent::Dest(report) => pane.record(&report, own),
                    NestEvent::Request(who) => asked.push(who.trim().to_owned()),
                }
            }
        }
        assert_eq!(json!(asked), case["asked"], "{case}");
        // 기록된 목적지는 승격으로만 드러난다. 같은 이름을 대면 받아들인다.
        let want = case["dest"].as_str().unwrap();
        let got = pane
            .request(Duration::ZERO, want, Vec::new)
            .unwrap_or_default();
        assert_eq!(got.dest, want, "{case}");
        assert_eq!(got.jump.unwrap_or_default(), case["jump"].as_str().unwrap());
    }
}

#[test]
fn a_nest_request_needs_a_trusted_destination() {
    let argv = |a: &[&str]| vec![a.iter().map(|s| (*s).to_owned()).collect::<Vec<_>>()];
    let at = Duration::from_secs;
    let mut pane = NestPane::default();
    pane.record("wrong\nssh\nevil", "right");
    pane.record("\nssh\nevil", "");
    assert_eq!(
        pane.request(at(0), "u@evil", Vec::new),
        None,
        "지어낸 기록을 믿었다"
    );
    assert_eq!(
        pane.request(at(0), "u@other", || argv(&["ssh", "box"])),
        None
    );
    let got = pane.request(at(1), "u@box", || argv(&["ssh", "-J", "b", "box"]));
    assert_eq!(got.unwrap().jump.as_deref(), Some("b"));
    assert_eq!(
        pane.request(at(5), "box", || panic!("프로세스를 훑었다")),
        None
    );
    pane.record("right\nssh\nbox", "right");
    let got = pane.request(at(6), "box", || panic!("래퍼의 기록이 이긴다"));
    assert_eq!(got.unwrap().dest, "box");
}

#[test]
fn the_panel_environment_and_token_file() {
    let f = &fixture()["nest"];
    assert_eq!(json!([sshwrap::MARKER_ENV, sshwrap::TOKEN_ENV]), f["env"]);
    assert_eq!(f["wrapper"], sshwrap::WRAPPER_SH);
    let root = std::path::Path::new(env!("CARGO_TARGET_TMPDIR"))
        .join(format!("sshwrap-{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&root);
    let dir = root.join("state");
    let token = sshwrap::load_or_create_token(&dir);
    assert!(
        token.len() == 32 && token.bytes().all(|b| b.is_ascii_hexdigit()),
        "{token}"
    );
    assert_eq!(sshwrap::load_or_create_token(&dir), token);
    assert_eq!(
        std::fs::read_to_string(dir.join("sshwrap.tok")).unwrap(),
        token
    );

    let old = dir.join("sshwrap").join("ssh.cmd");
    std::fs::create_dir_all(old.parent().unwrap()).unwrap();
    std::fs::write(&old, "옛 래퍼").unwrap();
    let env: HashMap<_, _> = sshwrap::panel_env(&dir, Some("/bin".as_ref()))
        .into_iter()
        .collect();
    assert_eq!(env["LC_PYTMUX"], "1");
    assert_eq!(env["PYTMUX_SSHWRAP_TOK"], token.as_str());
    if cfg!(windows) {
        assert!(!env.contains_key("PATH") && !old.exists());
    } else {
        let path = env["PATH"].to_str().unwrap();
        assert_eq!(path, format!("{}:/bin", dir.join("sshwrap").display()));
        for name in ["ssh", "autossh"] {
            let body = std::fs::read_to_string(dir.join("sshwrap").join(name)).unwrap();
            assert_eq!(body, f["wrapper"].as_str().unwrap());
        }
    }

    // 상태 디렉터리 자리에 파일이 있으면 토큰을 못 만든다. 그래도 표식은 심는다.
    let blocked = root.join("file");
    std::fs::write(&blocked, "").unwrap();
    assert_eq!(sshwrap::load_or_create_token(&blocked), "");
    assert_eq!(sshwrap::panel_env(&blocked, None).len(), 1);
}

/// 상류는 아무 값이나 보낼 수 있다. 어느 칸에 무엇이 와도 패닉하지 않는다.
#[test]
fn hostile_values_never_panic() {
    let junk = [
        json!(null),
        json!(true),
        json!(-1),
        json!(i64::MIN),
        json!(u64::MAX),
        json!(1e300),
        json!("⇄\u{0}"),
        json!([]),
        json!([[], {}, "x", 1]),
        json!({}),
        json!({"id": 1, "kind": "a", "hash": "h"}),
    ];
    let kinds = [
        "status",
        "blocks",
        "claude",
        "cwd",
        "content",
        "layout",
        "screen",
        "img-put",
        "img-place",
        "img-data",
        "ime_fix",
        "server_caps",
        "search_results",
        "selection",
    ];
    let keys = [
        "windows",
        "panes",
        "blocks",
        "tail",
        "cwd",
        "kind",
        "data",
        "rows",
        "placements",
        "hash",
        "boot_id",
        "plugin_badges",
        "view_lacks",
        "actions",
        "_req_token",
        "pane",
    ];
    let mut fed = Federation::default();
    let serial = fed
        .attach(LinkSpec::from_value(&json!({"host": "h"})))
        .unwrap()
        .serial;
    let mut out = json!({"cap": 10, "items": [], "panes": i64::MAX})
        .as_object()
        .unwrap()
        .clone();
    for v in &junk {
        any(&mut fed, serial, v.clone());
        for kind in kinds {
            for key in keys {
                let msg = json!({"t": kind, "pane": 1, key: v});
                any(&mut fed, serial, msg);
            }
        }
        for inner in [
            "wid", "index", "name", "remote", "panes", "kind", "content", "active",
        ] {
            let msg = json!({"t": "status", "windows": [{inner: v}, {"wid": 3, inner: v}]});
            any(&mut fed, serial, msg);
            fed.tabs(1, Some("h"));
            fed.to_saved();
        }
        for action in [
            "select_window",
            "search_goto",
            "remote_detach",
            "join_pane",
            "ime-fix",
            "split",
        ] {
            for key in ["index", "route", "src", "action", "check_left"] {
                let msg = json!({"action": action, key: v});
                route_command(&fed, Some("h"), 1, 1, msg.clone());
                route_command(&fed, None, 1, 1, msg);
            }
        }
        route_command(&fed, Some("h"), 1, 1, v.clone());
        let reply =
            json!({"panes": v, "items": [{"win": v, "pane": v, "line": v, "gwin": v, "route": v}]});
        merge(&fed, 1, &mut out, &[("h".into(), Answer::Got(reply))]);
        fed.restore_sticky(&json!({"host": "h", "boot_id": v, "pinned_windows": v}));
    }
    assert!(fed.link("h").is_some());
}
