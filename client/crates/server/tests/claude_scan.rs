//! 스캔 상태 기계를 정본과 대조한다. 화면·명령·시각의 차례와 그때마다의 상태·자동 입력은
//! `scripts/gen_srv_claude_scan_fixture.py` 가 정본 `_scan_claude` 를 돌려 쓴 것이다.

use serde_json::{Value, json};
use server::features::claude::panestate::ClearPhase;
use server::features::claude::scan::{Due, Env, Facts, Snap, Track};
use server::features::claude::state::{State, busy_signal};
use vt::pane::{Pane, PaneOptions};

fn snap(p: &Pane) -> Snap {
    let (s, last) = (p.screen(), p.cols() - 1);
    let mut out = Snap { cursor_y: s.cursor().y, ..Snap::default() };
    for y in 0..s.lines() {
        let r = s.row(y).unwrap();
        out.lines.push(r.text(0, last));
        if y + 1 < s.lines() && r.wrapped() && !r.cell(last).0.is_blank() {
            out.wrap.push(y);
        }
    }
    out
}

fn text(b: &[u8]) -> String {
    String::from_utf8(b.to_vec()).unwrap()
}

/// 정본 픽스처의 `state` 와 같은 차례.
fn state(t: &Track) -> Value {
    let s = &t.s;
    let state = s.claude.map(|c| match c {
        State::Busy => "busy",
        State::Idle => "idle",
        State::Limit => "limit",
    });
    let phase = s.clear_phase.map(|p| match p {
        ClearPhase::Doc => "doc",
        ClearPhase::Clear => "clear",
    });
    json!([
        state, s.interrupted, s.usage, s.model, s.last_prompt, s.pending_prompts, s.inbuf, s.perm_mode,
        s.bypass_seen, s.hdr_claude, s.fmt_unknown, s.warn, phase, s.prompt_clear_mode, t.clear_queue,
        t.account, t.account_full, t.vim, s.session_id, s.turn_open, s.was_busy, s.idle_frames, s.perm_target
    ])
}

#[test]
fn every_scene_goes_as_in_the_canon() {
    let path = concat!(env!("CARGO_MANIFEST_DIR"), "/tests/fixtures/claude/scan.json");
    let fx: Value = serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap();
    let size = |k: &str| fx[k].as_u64().unwrap() as usize;
    let (mut steps, mut wrote, mut done_seen, mut redrawn) = (0, 0, 0, 0);
    for scene in fx["scenes"].as_array().unwrap() {
        let front = scene["front"].as_bool().unwrap();
        let mut pane = Pane::new(size("cols"), size("rows"), PaneOptions::default());
        let mut t = Track::default();
        let (mut session, mut auto_yes, mut done, mut fg) = (0, false, false, false);
        for (i, step) in scene["steps"].as_array().unwrap().iter().enumerate() {
            let (kind, arg) = (step["kind"].as_str().unwrap(), &step["arg"]);
            let (mut writes, mut changed, mut redraw) = (Vec::new(), false, 0);
            match kind {
                "screen" => {
                    if let Some(s) = arg.as_str() {
                        pane.feed(s.as_bytes());
                        t.feed_seq += 1;
                    }
                }
                "typed" => t.typed(arg.as_str().unwrap().as_bytes()),
                "perm" => t.aim_perm_mode(arg.as_str().unwrap()),
                "clear" => {
                    t.set_prompt_clear(arg.as_bool());
                }
                "queue" => writes.extend(t.queue_add(arg.as_str().unwrap()).map(|b| text(&b))),
                "auto_yes" => {
                    auto_yes = arg.as_bool().unwrap();
                    t.arm_auto_yes(auto_yes);
                }
                "rename" => t.pending_rename = arg.as_str().map(Into::into),
                "seen" => done = false,
                "fg" => fg = arg.as_bool().unwrap(),
                other => panic!("모르는 걸음 {other}"),
            }
            let now = step["at"].as_f64().unwrap();
            for _ in 0..2 {
                let shot = snap(&pane);
                match t.due(now, front, auto_yes) {
                    Due::No => continue,
                    Due::Peek(busy) if busy_signal(&shot.lines.join("\n")) == busy => {
                        t.defer(t.feed_seq);
                        continue;
                    }
                    _ => {}
                }
                let env = Env {
                    now,
                    visible: front,
                    announce: !front && !done,
                    auto_yes,
                    auto_redraw: scene["redraw"].as_str().unwrap(),
                    clear_message: fx["message"].as_str().unwrap(),
                    usage_account: None,
                    fg_claude: fg,
                };
                let out = t.step(t.feed_seq, &Facts::read(&shot), &env, &mut session);
                writes.extend(out.writes.iter().map(|b| text(b)));
                changed |= out.changed;
                done |= out.done;
                redraw += out.redraw as u32;
            }
            let at = format!("{} #{i} ({kind})", scene["name"]);
            assert_eq!(state(&t), step["state"], "{at}: 상태");
            assert_eq!(json!([writes, changed, done, redraw]),
                json!([step["writes"], step["changed"], step["done"], step["redraw"]]), "{at}: 한 일");
            steps += 1;
            wrote += writes.len();
            done_seen += done as usize;
            redrawn += redraw;
        }
    }
    // 대조가 빈 화면끼리의 것이 아니다.
    assert!(steps > 1000 && wrote > 50 && done_seen > 20 && redrawn > 5, "{steps} {wrote} {done_seen} {redrawn}");
}
