//! 정본에 물을 수 없는 것: 아무 조작·아무 값에도 패닉이 없고 트리의 약속이 지켜지나.

use serde_json::{Value, json};
use server::tree::*;

/// 씨앗을 고정한 난수(xorshift64*).
struct Rng(u64);

impl Rng {
    fn next(&mut self) -> u64 {
        self.0 ^= self.0 >> 12;
        self.0 ^= self.0 << 25;
        self.0 ^= self.0 >> 27;
        self.0.wrapping_mul(0x2545_F491_4F6C_DD1D)
    }
    fn below(&mut self, n: usize) -> usize {
        (self.next() % n.max(1) as u64) as usize
    }
    fn pick<T: Copy>(&mut self, xs: &[T]) -> T {
        xs[self.below(xs.len())]
    }
    fn coin(&mut self) -> bool {
        self.below(2) == 0
    }
}

const DIRS: [&str; 6] = ["left", "right", "up", "down", "", "옆"];
const PLACES: [&str; 5] = ["left", "right", "first", "last", "?"];

fn invariants(t: &Tree) {
    for s in t.sessions() {
        assert!(!s.tabs().is_empty(), "빈 세션이 남았다");
        assert!(s.active_index() < s.tabs().len(), "활성 위치가 범위 밖이다");
        for tab in s.tabs() {
            tab.window.check().unwrap();
        }
    }
}

#[test]
fn any_operation_keeps_the_tree_sound() {
    let mut r = Rng(0x9E37_79B9_7F4A_7C15);
    let mut dropped = 0;
    for round in 0..60 {
        let mut t = Tree::new();
        let mut next: PaneId = 0;
        let mut fresh = |r: &mut Rng| {
            next += 1;
            if r.below(12) == 0 {
                let c = Content { kind: "info".into(), args: Default::default() };
                Leaf::content(next, 80, 24, c)
            } else {
                Leaf::shell(next, 80, 24)
            }
        };
        for _ in 0..400 {
            if t.is_empty() || r.below(60) == 0 {
                let name = r.pick(&[None, Some(""), Some("가"), Some("0")]);
                t.new_session(name, Leaf::shell(1_000_000 + r.next() as i32 as i64, 80, 24));
                continue;
            }
            let ids: Vec<SessionId> = t.sessions().iter().map(Session::id).collect();
            let id = r.pick(&ids);
            let every = t.all_panes();
            let pane = if r.below(10) == 0 { -7 } else { r.pick(&every) };
            let at = r.pick(&[i64::MIN, -1, 0, 1, 2, 3, 5, i64::MAX]);
            let size = (r.pick(&[-5, 0, 1, 2, 3, 7, 80, i32::MAX]), r.pick(&[-1, 0, 2, 5, 24, 999]));
            let orient = r.pick(&[Orient::Lr, Orient::Tb]);
            let removed = match r.below(36) {
                0..=5 => {
                    let asked = t.split_spawn_size(id, orient, size);
                    let leaf = Leaf::shell(fresh(&mut r).pane, 80, 24);
                    let did = t.split(id, orient, leaf);
                    assert_eq!(did, asked.is_some(), "크기를 준 분할만 된다");
                    if let Some((c, h)) = asked {
                        assert!(c >= MIN_W && h >= MIN_H);
                    }
                    None
                }
                6 | 7 => {
                    let leaf = fresh(&mut r);
                    t.new_tab(id, leaf);
                    None
                }
                8..=10 => t.remove_pane(pane),
                11 => t.kill_active_tab(id),
                12 if r.below(4) == 0 => t.kill_session(id),
                13 => {
                    t.break_pane(id);
                    None
                }
                14 | 15 => {
                    t.join_pane(id, if r.coin() { Some(at) } else { None }, orient);
                    None
                }
                16 | 17 => {
                    t.move_pane_to_tab(id, pane, at);
                    None
                }
                18 => {
                    t.select_layout(id, r.pick(&["tiled", "main-vertical", "even-h", "", "x"]));
                    None
                }
                19 => {
                    t.cycle_layout(id);
                    None
                }
                20 => {
                    t.rename_session(id, r.pick(&["", "가", "나"]));
                    None
                }
                n => {
                    let s = t.session_mut(id).unwrap();
                    match n {
                        21 => s.select(at),
                        22 => s.move_active(at),
                        23 => s.swap_active(at),
                        24 => s.move_tab(at, at.wrapping_mul(3)),
                        25 => s.move_current(r.pick(&PLACES)),
                        26 => s.toggle_pin(if r.coin() { Some(at) } else { None }),
                        27 => s.select_wid_or(Some(at), at),
                        28 => s.select_last(),
                        _ => {
                            let w = s.active_window_mut().unwrap();
                            match n {
                                29 => w.toggle_zoom(),
                                30 => w.swap_active(r.coin()),
                                31 => {
                                    w.swap_ids(pane, r.pick(&every));
                                }
                                32 => w.rotate(r.coin()),
                                33 => w.select_dir(r.pick(&DIRS)),
                                34 => w.resize_dir(
                                    r.pick(&DIRS),
                                    r.pick(&[0.0, 3.0, -1e300, f64::NAN, f64::INFINITY]),
                                ),
                                _ => {
                                    let ratio = r.pick(&[0.3, -1.0, f64::NAN, f64::INFINITY]);
                                    for split in 0..40 {
                                        w.resize_split(split, ratio);
                                        if let Some(v) = w.split_ratio(split) {
                                            assert!((0.05..=0.95).contains(&v), "비율 {v}");
                                        }
                                    }
                                }
                            }
                        }
                    }
                    None
                }
            };
            if let Some(gone) = removed {
                for p in &gone.panes {
                    assert_eq!(t.locate(*p), None, "뺀 패널이 남아 있다");
                }
                if let Some(d) = gone.dropped {
                    dropped += 1;
                    assert!(t.session(d.session).is_none());
                    assert_eq!(d.fallback, t.first());
                }
            }
            invariants(&t);
            if r.coin()
                && let Some(g) = t.layout(id, size.0, size.1, r.coin())
            {
                let win = t.session(id).unwrap().active_window().unwrap();
                assert_eq!(g.panes.len() + g.hidden.len(), win.pane_count(), "회차 {round}");
                assert_eq!(g.panes.iter().filter(|p| p.active).count(), 1);
            }
        }
    }
    assert!(dropped > 20, "세션이 사라지는 길을 덜 밟았다: {dropped}");
}

/// 화면이 넉넉하면 패널들이 화면을 빈틈없이 덮고, 겹치는 것은 경계 셀뿐이다.
#[test]
fn panes_cover_the_screen() {
    let mut r = Rng(42);
    for _ in 0..50 {
        let (cols, rows) = (150 + r.below(60) as i32, 80 + r.below(40) as i32);
        let mut t = Tree::new();
        let id = t.new_session(None, Leaf::shell(1, 80, 24));
        for p in 2..=(2 + r.below(6) as i64) {
            t.split(id, r.pick(&[Orient::Lr, Orient::Tb]), Leaf::shell(p, 80, 24));
            let s = t.session_mut(id).unwrap();
            s.active_window_mut().unwrap().set_active(1 + r.below(p as usize) as i64);
        }
        let g = t.layout(id, cols, rows, true).unwrap();
        let mut hits = vec![0u8; (cols * rows) as usize];
        for p in &g.panes {
            let b = p.boxed.expect("넉넉한 화면에서는 전부 테두리가 있다");
            for y in b.y..b.y + b.h {
                for x in b.x..b.x + b.w {
                    let edge = x == b.x || y == b.y || x == b.x + b.w - 1 || y == b.y + b.h - 1;
                    let h = &mut hits[(y * cols + x) as usize];
                    assert!(*h != 9 && (*h == 0 || edge), "패널 안쪽이 겹친다 ({x},{y})");
                    *h = if edge { 1 } else { 9 };
                }
            }
        }
        assert!(hits.iter().all(|h| *h != 0), "빈 칸이 있다");
    }
}

/// 분할이 아주 깊어도(재귀라면 스택이 넘칠 만큼) 셈이 된다.
#[test]
fn deep_trees_do_not_overflow_the_stack() {
    let run = || {
        let mut t = Tree::new();
        let id = t.new_session(None, Leaf::shell(0, 80, 24));
        for p in 1..3000 {
            t.split(id, Orient::Lr, Leaf::shell(p, 80, 24));
        }
        let g = t.layout(id, 80, 24, true).unwrap();
        assert_eq!(g.panes.len(), 3000);
        t.select_layout(id, "even-horizontal");
        t.layout(id, 80, 24, true).unwrap();
        t.session_mut(id).unwrap().active_window_mut().unwrap().rotate(true);
        assert_eq!(t.remove_pane(1500).unwrap().panes, vec![1500]);
        invariants(&t);
    };
    std::thread::Builder::new().stack_size(128 * 1024).spawn(run).unwrap().join().unwrap();
}

/// 손댄 파일: 틀린 탭만 버리고, 만든 패널은 하나도 안 샌다.
#[test]
fn broken_files_lose_only_the_broken_tabs() {
    let pane = json!({"type": "pane", "title": "t"});
    let junk = [
        Value::Null,
        json!(3),
        json!([]),
        json!({"type": "split", "a": pane}),
        json!({"type": "split", "a": pane, "b": 7}),
        json!({"type": "split", "a": pane, "b": {"type": "split", "a": pane}}),
    ];
    for (i, bad) in junk.iter().enumerate() {
        let data = json!({"sessions": [
            {"name": "s", "windows": [{"root": bad}, {"name": "산 탭", "root": pane, "pinned": 1}]},
            {"windows": 5}, 8, null,
            {"name": "s", "windows": [{"root": {"type": "split", "orient": 3, "ratio": "x",
                                               "a": pane, "b": pane}}]},
        ]});
        for root in [&data, bad, &json!({"sessions": bad})] {
            let mut made = Vec::new();
            let mut t = Tree::new();
            let rep = t.restore_layout(root, &mut |_| {
                made.push(made.len() as i64);
                Ok(Some(Leaf::shell(made.len() as i64 - 1, 80, 24)))
            });
            let mut all = t.all_panes();
            all.extend(&rep.discarded);
            all.sort_unstable();
            assert_eq!(all, made, "쓰레기 {i}: 샌 패널");
            invariants(&t);
            if std::ptr::eq(root, &data) {
                let names: Vec<&str> = t.sessions().iter().map(Session::name).collect();
                assert_eq!(names, ["s", "s-1"]);
                let tabs = t.sessions()[0].tabs();
                assert_eq!((tabs.len(), tabs[0].name.as_str(), tabs[0].pinned()), (1, "산 탭", true));
            }
            t.restore_resume(root, &mut |_| Err(()), &|_| 0);
        }
    }
}

/// 레이아웃 메시지를 클라 쪽 타입이 읽는다.
#[test]
fn layout_message_is_readable_by_the_client() {
    let mut t = Tree::new();
    let id = t.new_session(None, Leaf::shell(1, 80, 24));
    t.split(id, Orient::Lr, Leaf::shell(2, 40, 24));
    let popup = Popup { pane: 3, title: "p".into(), cmd: "x".into(), want_w: None, want_h: None };
    t.session_mut(id).unwrap().popup = Some(popup);
    let msg = t.layout(id, 80, 24, true).unwrap().to_msg(&mut |p, m| {
        m.entry("title").and_modify(|t| {
            if t == "" {
                *t = format!("패널 {p}").into();
            }
        });
        m.insert("mouse".into(), 0.into());
        m.insert("mouse_sgr".into(), false.into());
    });
    assert_eq!(msg["panes"][1]["title"], "패널 2");
    assert_eq!(msg["popup"]["title"], "p");
    let bytes = serde_json::to_vec(&msg).unwrap();
    let read: proto::message::ServerMessage = serde_json::from_slice(&bytes).unwrap();
    let text = format!("{read:?}");
    assert!(text.starts_with("Layout") && text.contains("split_id: 1"), "{text}");
}
