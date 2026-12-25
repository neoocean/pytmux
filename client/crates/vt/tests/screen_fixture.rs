//! 정본 오라클 대조 — `client/scripts/gen_vt_fixture.py` 가 파이썬 `Pane` 에서 뜬 상태를 같은 단계로
//! 밟아 견준다.
//!
//! 큰 무작위 대조: `gen_vt_fixture.py --fuzz 3000 --out <파일>` 뒤 `VT_SCREEN_FIXTURE=<파일>`.

use base64::Engine as _;
use base64::engine::general_purpose::STANDARD as B64;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use vt::pane::{Alert, Pane, PaneEvent, PaneGfx, PaneOptions};
use vt::screen::attrs::{BLINK, BOLD, DIM, ITALIC, REVERSE, STRIKE, Style, UNDER};
use vt::screen::{CellText, Clock, ManualClock, RowRef};
use vt::wire::WireRow;

/// 그릴 클라가 있다고만 말하는 엔진 없는 자리.
struct NoGfx;
impl PaneGfx for NoGfx {}

fn style_key(row: RowRef<'_>, s: &Style) -> String {
    let flags: String = [
        (BOLD, 'b'),
        (ITALIC, 'i'),
        (UNDER, 'u'),
        (STRIKE, 's'),
        (REVERSE, 'r'),
        (BLINK, 'k'),
        (DIM, 'd'),
    ]
    .iter()
    .filter(|(f, _)| s.has(*f))
    .map(|(_, c)| c)
    .collect();
    let link = row.link(s).map_or("", |l| l);
    format!("{}|{}|{flags}|{}|{}|{link}", s.fg.canon(), s.bg.canon(), s.ul_kind, s.ul_color.canon())
}

fn mark(t: CellText<'_>) -> String {
    match t {
        CellText::Stub => "\0".into(),
        CellText::Char(c) => c.to_string(),
        CellText::Cluster(s) => format!("\u{1}{s}\u{1}"),
    }
}

/// 격자 행을 덤프의 꼴로. 스타일은 번호 대신 글로 든다.
fn encode(row: RowRef<'_>) -> Value {
    let mut out: Vec<(String, String)> = Vec::new();
    for (x, (t, s)) in row.cells().take(row.written()).enumerate() {
        let (t, s) = if row.is_written(x) { (mark(t), style_key(row, &s)) } else { ("\u{2}".into(), "-".into()) };
        match out.last_mut() {
            Some(last) if last.1 == s => last.0.push_str(&t),
            _ => out.push((t, s)),
        }
    }
    let mut v = vec![json!(row.wrapped() as u8)];
    v.extend(out.into_iter().map(|(t, s)| json!([t, s])));
    Value::Array(v)
}

/// 덤프 행의 스타일 번호를 표의 글로 바꾼다.
fn resolve(row: &Value, st: &Value) -> Value {
    let mut v = row.clone();
    for run in v.as_array_mut().unwrap().iter_mut().skip(1) {
        let i = run[1].as_i64().unwrap();
        run[1] = if i < 0 { json!("-") } else { st[i as usize].clone() };
    }
    v
}

fn history_sha(p: &Pane) -> String {
    let mut sha = Sha256::new();
    for row in p.main_screen().history().unwrap().iter() {
        let row = RowRef::Packed(row);
        let mut line = String::from(if row.wrapped() { "1" } else { "0" });
        for (t, s) in row.cells() {
            let bits: String = [BOLD, ITALIC, UNDER, STRIKE, REVERSE, BLINK, DIM]
                .iter()
                .map(|f| if s.has(*f) { '1' } else { '0' })
                .collect();
            line.push_str(&format!(
                "\u{1f}{}\u{1e}{}|{}|{bits}|{}|{}|{}",
                mark(t),
                s.fg.canon(),
                s.bg.canon(),
                s.ul_kind,
                s.ul_color.canon(),
                row.link(&s).map_or("", |l| l),
            ));
        }
        line.push('\n');
        sha.update(line.as_bytes());
    }
    sha.finalize().iter().map(|b| format!("{b:02x}")).collect()
}

fn wire_json<'a>(rows: impl IntoIterator<Item = &'a WireRow>) -> Value {
    rows.into_iter().map(|r| serde_json::from_str::<Value>(r.json()).unwrap()).collect()
}

struct Run {
    pane: Pane,
    clock: ManualClock,
    opts: PaneOptions,
    case: Value,
}

impl Run {
    fn new(case: &Value) -> Run {
        let o = &case["opts"];
        let flag = |k: &str| o[k].as_bool().unwrap_or(false);
        let (clock, hand) = Clock::manual();
        let opts = PaneOptions {
            history_limit: o["history"].as_i64(),
            ambiguous_wide: flag("wide"),
            prewrap_heuristic: flag("prewrap"),
            reply_to_child: !flag("windows"),
            clock,
        };
        let mut r = Run {
            pane: Pane::new(1, 1, opts.clone()),
            clock: hand,
            opts,
            case: case.clone(),
        };
        r.pane = r.fresh(usize_of(&case["cols"]), usize_of(&case["rows"]));
        r
    }

    fn fresh(&self, cols: usize, rows: usize) -> Pane {
        let o = &self.case["opts"];
        let mut p = Pane::new(cols, rows, self.opts.clone());
        p.set_host_forwards_queries(o["forwards"].as_bool().unwrap_or(false));
        p.set_host_reflows(o["reflows"].as_bool().unwrap_or(false));
        p.set_gfx(Some(Box::new(NoGfx)));
        p.set_gfx_display_ok(o["display"].as_bool().unwrap_or(false));
        p.set_cell_px(
            o["cell_px"].as_array().map(|v| (usize_of(&v[0]) as u32, usize_of(&v[1]) as u32)),
        );
        p
    }

    fn dump(&mut self, st: &Value, tail: usize) -> Value {
        let p = &mut self.pane;
        let s = p.screen();
        let dirty: Vec<usize> = (0..s.lines()).filter(|&y| s.is_dirty(y)).collect();
        let grid: Value = (0..s.lines()).map(|y| encode(s.row(y).unwrap())).collect();
        let c = s.cursor();
        let probe = s.row(0).unwrap();
        let scr = json!({
            "columns": s.columns(), "lines": s.lines(), "x": c.x, "y": c.y, "hidden": c.hidden,
            "pen": style_key(probe, &s.pen()),
            "margins": s.margins().map(|(a, b)| [a, b]),
            "modes": [s.newline_mode(), s.insert_mode(), s.origin_mode(), s.autowrap(),
                      s.screen_reversed(), s.sixel_display_mode()],
            "title": s.title(), "icon": s.icon_name(), "scrolled": s.scrolled(),
            "shift": s.dirty_shift(), "tabs": s.tabstops().collect::<Vec<_>>(),
        });
        let h = p.main_screen().history().unwrap();
        let tail: Value = h.iter().skip(h.len().saturating_sub(tail))
            .map(|r| encode(RowRef::Packed(r))).collect();
        let hist = json!({"len": h.len(), "dropped": h.dropped(), "sha": history_sha(p), "tail": tail});
        let frame = p.render(true);
        let wire = wire_json(frame.rows.iter().map(|r| &**r));
        let events: Vec<Value> = p.take_events().into_iter().map(|e| match e {
            PaneEvent::Erased { history } => json!(["erased", history]),
            PaneEvent::ScrollbackDropped { n } => json!(["dropped", n]),
            PaneEvent::Osc { code, param, history_len, cursor_x, cursor_y, alt } => {
                json!(["osc", code, param, history_len, cursor_x, cursor_y, alt])
            }
        }).collect();
        let alerts: Vec<Value> = p.take_alerts().into_iter().map(|a| match a {
            Alert::Bell => json!(["bell", "", ""]),
            Alert::Osc { title, body } => json!(["osc", title, body]),
        }).collect();
        let state = p.export_state();
        json!({
            "wire": wire,
            "cursor": frame.cursor.map(|(x, y)| [x, y]),
            "wrap": frame.wrap, "top": frame.top, "dirty": dirty, "grid": grid, "st": st,
            "scr": scr, "hist": hist,
            "pane": {
                "alt": p.alt_active(), "scroll": p.scroll(), "kbd_main": state["kbd_main"],
                "kbd_alt": state["kbd_alt"], "kbd_flags": p.kbd_flags(), "mok": p.mod_other_keys(),
                "mouse": p.mouse_track(), "mouse_sgr": p.mouse_sgr(), "focus": p.focus_track(),
                "bracketed": p.bracketed_paste(), "sync": p.sync_output(),
                "holding": p.sync_holding(p.now()), "match": p.match_row(),
            },
            "replies": B64.encode(p.take_replies()), "events": events,
            "clipboard": p.take_clipboard(), "alerts": alerts, "bell": p.take_bell(),
        })
    }

    /// 단계를 전부 밟는다. 처음 갈린 자리를 글로 돌려준다.
    fn run(&mut self) -> Result<usize, String> {
        let steps = self.case["steps"].as_array().unwrap().clone();
        let mut dumps = 0;
        for (i, step) in steps.iter().enumerate() {
            let int = |k: usize| step[k].as_i64().unwrap();
            let same = |what: &str, got: &Value, want: &Value| {
                (got == want)
                    .then_some(())
                    .ok_or_else(|| format!("단계 {i} {what}\n    얻음 {got}\n    정본 {want}"))
            };
            match step[0].as_str().unwrap() {
                "feed" => {
                    let data = B64.decode(step[1].as_str().unwrap()).unwrap();
                    self.pane.ingest(&data);
                }
                "resize" => self.pane.resize(int(1) as usize, int(2) as usize),
                "clock" => self.clock.advance(step[1].as_f64().unwrap()),
                "scroll" => self.pane.scroll_by(int(1)),
                "scroll_to" if step[1] == "top" => self.pane.scroll_to_top(),
                "scroll_to" => self.pane.scroll_to_live(),
                "render" => {
                    self.pane.render(true);
                }
                "search" => {
                    let rows = step[3].as_array().map(|v| (usize_of(&v[0]), usize_of(&v[1])));
                    self.pane.search(step[1].as_str().unwrap(), step[2] == "up", rows).unwrap();
                }
                "extract" => {
                    let got = self.pane.extract_range(int(1), int(2), int(3), int(4));
                    same("extract", &json!(got), &step[5])?;
                }
                "preview" => {
                    let got = self.pane.preview_rows(int(1) as usize, int(2) as usize);
                    same("preview", &wire_json(&got), &step[3])?;
                }
                "export" => same("export", &self.pane.export_state(), &step[1])?,
                "import" => {
                    let state = steps[i - 1][1].clone();
                    self.pane = self.fresh(usize_of(&state["cols"]), usize_of(&state["rows"]));
                    self.pane.import_state(&state);
                }
                "dump" => {
                    dumps += 1;
                    let mut want = step[1].clone();
                    let st = want["st"].clone();
                    for part in [&["grid"][..], &["hist", "tail"][..]] {
                        let at = part.iter().fold(&mut want, |v, k| &mut v[*k]);
                        *at = at.as_array().unwrap().iter().map(|r| resolve(r, &st)).collect();
                    }
                    let pen = want["scr"]["pen"].as_u64().unwrap() as usize;
                    want["scr"]["pen"] = st[pen].clone();
                    let tail = want["hist"]["tail"].as_array().unwrap().len();
                    let got = self.dump(&st, tail);
                    for (k, w) in want.as_object().unwrap() {
                        match (got[k].as_object(), w.as_object()) {
                            (Some(g), Some(w)) => {
                                for (kk, w) in w.iter().rev() {
                                    same(&format!("{k}.{kk}"), &g[kk], w)?;
                                }
                            }
                            _ => same(k, &got[k], w)?,
                        }
                    }
                }
                other => panic!("모르는 단계 {other}"),
            }
        }
        Ok(dumps)
    }
}

fn usize_of(v: &Value) -> usize {
    v.as_u64().unwrap() as usize
}

#[test]
fn matches_the_python_pane() {
    let path = std::env::var("VT_SCREEN_FIXTURE").unwrap_or_else(|_| {
        concat!(env!("CARGO_MANIFEST_DIR"), "/tests/fixtures/vt_screen.json").into()
    });
    let doc: Value = serde_json::from_slice(&std::fs::read(path).unwrap()).unwrap();
    let cases = doc["cases"].as_array().unwrap();
    assert!(cases.len() > 100, "픽스처가 비었다");
    let (mut dumps, mut bad) = (0, Vec::new());
    for case in cases {
        match Run::new(case).run() {
            Ok(n) => dumps += n,
            Err(e) => bad.push(format!("{}: {e}", case["name"])),
        }
    }
    println!("표본 {} · 덤프 {dumps} · 갈림 {}", cases.len(), bad.len());
    assert!(bad.is_empty(), "{} / {} 표본이 갈렸다\n{}", bad.len(), cases.len(),
            bad.iter().take(12).cloned().collect::<Vec<_>>().join("\n"));
}
