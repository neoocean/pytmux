//! 정본(파이썬)에서 뽑은 답과의 대조. 픽스처는 `client/scripts/gen_pty_fixture.py` 가 만든다.

mod common;

use common::Json;
use pty::handshake::{self, LateStrip, Verdict};
use pty::proc::ProcessTable;
use pty::{Env, PaneIdentity, cmdline, env, shell};
use std::ffi::OsStr;
use std::path::PathBuf;

fn canon(table: &str) -> Vec<Json> {
    let text = include_str!("fixtures/pty_canon.json");
    let rows = Json::parse(text).get(table).list();
    assert!(!rows.is_empty(), "{table}: 빈 표는 통과가 아니라 고장이다");
    rows
}

fn strings(v: &Json) -> Vec<String> {
    v.list().iter().map(|s| s.str().to_string()).collect()
}

fn pairs(v: &Json) -> Env {
    v.object().iter().map(|(k, v)| (k, v.str())).collect()
}

#[test]
fn command_lines_join_and_split_like_the_canon() {
    for c in canon("join") {
        let argv = strings(c.get("argv"));
        assert_eq!(cmdline::join(&argv), c.get("line").str(), "{argv:?}");
    }
    for c in canon("split") {
        let line = c.get("line").str();
        assert_eq!(cmdline::split(line), strings(c.get("argv")), "{line:?}");
    }
}

#[test]
fn path_merge() {
    for c in canon("merge_path") {
        let (cur, extra) = (c.get("cur").str(), c.get("extra").str());
        assert_eq!(env::merge_path(cur, extra), c.get("out").str());
    }
}

#[test]
fn late_handshake_strip() {
    for run in canon("strip") {
        let mut strip = LateStrip::armed();
        for step in run.list() {
            let mut data = step.get("in").str().as_bytes().to_vec();
            if let Some((a, b)) = strip.cut(&data) {
                data.drain(a..b);
            }
            assert_eq!(data, step.get("out").str().as_bytes());
            assert_eq!(strip.is_active(), step.get("active").bool());
        }
    }
}

#[test]
fn handshake_is_answered_only_when_asked() {
    let real = b"\x1b[1t\x1b[c\x1b[?1004h\x1b[?9001h";
    let rest = b"\x1b[1t\x1b[?1004h\x1b[?9001h".to_vec();
    assert_eq!(handshake::judge(real), Verdict::Answer(rest));
    // 시스템 conhost 의 머리 — 묻지 않았으니 답하지 않는다.
    assert_eq!(
        handshake::judge(b"\x1b[?9001h\x1b[?1004h"),
        Verdict::NotAsked
    );
    assert_eq!(handshake::judge(b"\x1b[1t\x1b["), Verdict::More);
    assert_eq!(handshake::judge(b""), Verdict::More);
}

#[test]
fn process_tree_questions() {
    for c in canon("table") {
        let mut table = ProcessTable::default();
        for row in c.get("rows").list() {
            let row = row.list();
            table.insert(row[0].num(), row[1].num(), row[2].str().into());
        }
        let root = c.get("root").num();
        let deepest = c.get("deepest").opt().map(|v| v.str().to_string());
        assert_eq!(table.deepest_name(root), deepest, "{table:?}");
        let names = table.descendant_names(root).map(|mut n| {
            n.sort();
            n
        });
        assert_eq!(names, c.get("names").opt().map(strings), "{table:?}");
    }
}

#[test]
fn shell_names_and_quotes() {
    for c in canon("shell_name") {
        let name = c.get("in").str();
        assert_eq!(shell::is_shell_name(name), c.get("out").bool(), "{name:?}");
    }
    for c in canon("quote") {
        assert_eq!(shell::posix_quote(c.get("in").str()), c.get("out").str());
    }
}

#[test]
fn panel_environment() {
    for c in canon("panel_env") {
        let text = |k: &str| c.get(k).opt().map(|v| v.str().to_string());
        let (device, key, home) = (text("device"), text("key"), text("home"));
        let identity = device
            .as_ref()
            .zip(key.as_ref())
            .map(|(d, k)| PaneIdentity {
                device_id: d,
                pane_ref: k,
                home: home.as_deref().map(OsStr::new),
            });
        let got = pty::panel_env(
            pairs(c.get("env")),
            "tcp:127.0.0.1:4321",
            c.get("registry").str(),
            |e| {
                e.set("LC_PYTMUX", "1");
                e.set("ADDED", "yes");
            },
            identity,
        );
        let sorted = |e: &Env| {
            let mut v: Vec<_> = e
                .iter()
                .map(|(k, v)| (k.to_os_string(), v.to_os_string()))
                .collect();
            v.sort();
            v
        };
        assert_eq!(sorted(&got), sorted(&pairs(c.get("out"))));
    }
}

#[test]
fn shell_command_lines() {
    for c in canon("shell_argv") {
        let windows = c.get("windows").bool();
        let sh = shell::default_shell(&pairs(c.get("env")), windows);
        let cmd = c.get("cmd").opt().map(|v| v.str().to_string());
        let got = shell::pane_argv(&sh, cmd.as_deref(), c.get("keep").bool(), windows);
        assert_eq!(got, strings(c.get("argv")));
    }
}

#[test]
fn start_directory() {
    for c in canon("start_dir") {
        let setting = c.get("setting").opt().map(|v| v.str().to_string());
        let got = shell::start_dir(
            setting.as_deref(),
            || Some("<pane>".into()),
            Some("<home>".into()),
        );
        assert_eq!(got, Some(PathBuf::from(c.get("out").str())), "{setting:?}");
    }
}

#[test]
fn nudge_grows_on_windows_and_shrinks_on_posix() {
    assert_eq!(pty::nudge_rows(24, true), 25);
    assert_eq!(pty::nudge_rows(24, false), 23);
    assert_eq!(pty::nudge_rows(1, false), 1);
    assert_eq!(pty::nudge_rows(u16::MAX, true), u16::MAX);
}

#[test]
fn env_names_follow_the_os() {
    let mut e = Env::new();
    e.set("Path", "a");
    e.set("PATH", "b");
    assert_eq!(e.iter().count(), if cfg!(windows) { 1 } else { 2 });
    e.remove("path");
    assert_eq!(e.get("PATH").is_none(), cfg!(windows));
}
