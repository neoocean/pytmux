//! 그림이 든 패널 대조 — `client/scripts/gen_vt_paneimg_fixture.py` 가 정본 `Pane` 에서 뜬 와이어 행·
//! 커서·배치·응답을 같은 단계로 밟아 견준다.
//!
//! 큰 무작위 대조: `gen_vt_paneimg_fixture.py --fuzz 2000 --out <파일>` 뒤 `VT_PANEIMG_FIXTURE=<파일>`.

use std::sync::Arc;

use serde_json::{Map, Value, json};
use sha2::{Digest, Sha256};
use vt::gfx::{ByteBudget, MAX_TOTAL_BYTES, PERSIST_MAX_BYTES, img_data_msg, img_data_offsets, img_place_msg, img_put_msg};
use vt::pane::{Pane, PaneOptions};
use vt::screen::{Clock, ManualClock};

struct Rig {
    pane: Pane,
    clock: ManualClock,
    opts: PaneOptions,
    budget: Arc<ByteBudget>,
    display: bool,
    cell_px: Option<(u32, u32)>,
}

fn int(v: &Value) -> i64 {
    v.as_i64().unwrap()
}

impl Rig {
    fn new(case: &Value) -> Rig {
        let (clock, hand) = Clock::manual();
        let opts = PaneOptions {
            history_limit: case["history"].as_i64(),
            prewrap_heuristic: false,
            reply_to_child: true,
            clock,
            ..PaneOptions::default()
        };
        let budget = Arc::new(ByteBudget::new(MAX_TOTAL_BYTES));
        let mut r = Rig {
            pane: Pane::new(1, 1, opts.clone()),
            clock: hand,
            opts,
            budget,
            display: true,
            cell_px: None,
        };
        r.pane = r.fresh(int(&case["cols"]) as usize, int(&case["rows"]) as usize);
        r
    }

    fn fresh(&self, cols: usize, rows: usize) -> Pane {
        let mut p = Pane::with_graphics(cols, rows, self.opts.clone(), self.budget.clone());
        p.set_gfx_display_ok(self.display);
        p.set_cell_px(self.cell_px);
        p
    }

    fn dump(&mut self) -> Value {
        let p = &mut self.pane;
        let frame = p.render(true);
        let rows: Value = frame.rows.iter().map(|r| serde_json::from_str::<Value>(r.json()).unwrap()).collect();
        let place = p.gfx_wire();
        let mut images = Map::new();
        for pl in &place {
            let i = p.gfx_image(&pl.hash).expect("와이어에 실린 그림은 찾을 수 있다");
            images.insert(pl.hash.to_string(), json!([i.fmt, i.width, i.height, i.nbytes()]));
        }
        let state = p.export_state_with(&mut { PERSIST_MAX_BYTES })["gfx"].take();
        json!({
            "wire": rows,
            "cursor": frame.cursor.map(|(x, y)| [x, y]),
            "top": frame.top,
            "place": img_place_msg(1, p.alt_active(), &place)["placements"],
            "images": images,
            "replies": String::from_utf8(p.take_replies()).unwrap(),
            "scrolled": p.screen().scrolled(),
            // serde_json 의 객체는 열쇠 차례로 적힌다 — 생성기의 `sort_keys` 와 같은 글이다.
            "gfx": (!state.is_null()).then(|| {
                let sha = Sha256::digest(state.to_string().as_bytes());
                sha.iter().take(8).map(|b| format!("{b:02x}")).collect::<String>()
            }),
            "live": p.gfx_anim_live(),
        })
    }

    fn step(&mut self, step: &Value) -> Result<(), String> {
        match step[0].as_str().unwrap() {
            "feed" => self.pane.feed(step[1].as_str().unwrap().as_bytes()),
            "resize" => self.pane.resize(int(&step[1]) as usize, int(&step[2]) as usize),
            "scroll" => self.pane.scroll_by(int(&step[1])),
            "clock" => self.clock.advance(step[1].as_f64().unwrap()),
            "display" => {
                self.display = step[1] == 1;
                self.pane.set_gfx_display_ok(self.display);
            }
            "cell_px" => {
                self.cell_px = step[1].as_array().map(|v| (int(&v[0]) as u32, int(&v[1]) as u32));
                self.pane.set_cell_px(self.cell_px);
            }
            "anim" => {
                let mut left = int(&step[1]) as usize;
                let (changed, wait) = self.pane.gfx_anim_step(&mut left);
                let wait = wait.map(|w| (w * 1000.0).round() as i64);
                let got = json!([changed, wait, left, self.pane.take_gfx_anim_wake()]);
                if got != step[2] {
                    return Err(format!("anim\n    얻음 {got}\n    정본 {}", step[2]));
                }
            }
            "restart" => {
                let state = self.pane.export_state();
                let (cols, rows) = (self.pane.cols(), self.pane.rows());
                self.pane = Pane::new(1, 1, self.opts.clone());
                self.pane = self.fresh(cols, rows);
                self.pane.import_state(&state);
                self.pane.take_gfx_anim_wake();
            }
            "dump" => {
                let got = self.dump();
                for (k, want) in step[1].as_object().unwrap() {
                    if got[k] != *want {
                        return Err(format!("{k}\n    얻음 {}\n    정본 {want}", got[k]));
                    }
                }
            }
            other => panic!("모르는 단계 {other}"),
        }
        Ok(())
    }
}

#[test]
fn images_follow_the_python_pane() {
    let path = std::env::var("VT_PANEIMG_FIXTURE").unwrap_or_else(|_| {
        concat!(env!("CARGO_MANIFEST_DIR"), "/tests/fixtures/vt_paneimg.json").into()
    });
    let doc: Value = serde_json::from_slice(&std::fs::read(path).unwrap()).unwrap();
    let cases = doc["cases"].as_array().unwrap();
    let (mut dumps, mut placed, mut bad) = (0, 0, Vec::new());
    for case in cases {
        let mut rig = Rig::new(case);
        for (i, step) in case["steps"].as_array().unwrap().iter().enumerate() {
            if let Err(e) = rig.step(step) {
                bad.push(format!("{} 단계 {i} {e}", case["name"]));
                break;
            }
            if step[0] == "dump" {
                dumps += 1;
                placed += step[1]["place"].as_array().unwrap().len();
            }
        }
        // 패널이 사라지면 서버 전체 예산도 비어야 한다.
        rig.pane = Pane::new(1, 1, PaneOptions::default());
        assert_eq!(rig.budget.used(), 0, "{}", case["name"]);
    }
    println!("표본 {} · 덤프 {dumps} · 배치 {placed} · 갈림 {}", cases.len(), bad.len());
    assert!(bad.is_empty(), "{} / {}\n{}", bad.len(), cases.len(),
            bad.iter().take(12).cloned().collect::<Vec<_>>().join("\n"));
    assert!(dumps > 300 && placed > 300, "{dumps} {placed}");
}

/// 서버가 하듯 패널에서 읽어 메시지 셋을 짓고, 조각을 이으면 원래 그림이다.
#[test]
fn a_client_can_fetch_what_the_pane_places() {
    use base64::Engine as _;
    use base64::engine::general_purpose::STANDARD as B64;
    let budget = Arc::new(ByteBudget::new(MAX_TOTAL_BYTES));
    let mut p = Pane::with_graphics(40, 10, PaneOptions::default(), budget.clone());
    p.set_gfx_display_ok(true);
    p.feed(b"\x1bPq\"1;1;200;120#1;2;100;0;0!200~-!200~\x1b\\");
    p.render(true);
    let place = p.gfx_wire();
    assert_eq!(place.len(), 1);
    let img = p.gfx_image(&place[0].hash).unwrap();
    let head = img_put_msg(3, &img);
    assert_eq!((head["w"].as_u64(), head["size"].as_u64()), (Some(200), Some(img.nbytes() as u64)));
    let mut bytes = Vec::new();
    for off in img_data_offsets(&img) {
        bytes.extend(B64.decode(img_data_msg(&img, off, None)["data"].as_str().unwrap()).unwrap());
    }
    assert!(bytes.len() > 64 * 1024 && bytes[..] == img.data[..]);
    assert!(p.gfx_image("nope").is_none());

    // 같은 예산을 나눠 쓰는 둘째 패널은 자리가 없으면 거절당한다.
    let tight = Arc::new(ByteBudget::new(5));
    let mut q = Pane::with_graphics(10, 5, PaneOptions { reply_to_child: true, ..Default::default() }, tight);
    q.set_gfx_display_ok(true);
    q.feed(b"\x1b_Ga=t,i=1,f=32,s=1,v=1;AAAAAA==\x1b\\\x1b_Ga=t,i=2,f=32,s=1,v=1;AAAAAA==\x1b\\");
    let said = String::from_utf8(q.take_replies()).unwrap();
    assert!(said.contains("i=1;OK") && said.contains("i=2;E"), "{said:?}");

    // 새 셸은 그림 없이 시작하고 엔진은 남는다.
    p.reinit(40, 10);
    assert!(p.gfx_wire().is_empty() && budget.used() == 0);
    p.feed(b"\x1bPq#1~\x1b\\");
    p.render(true);
    assert_eq!(p.gfx_wire().len(), 1);
}

/// 엔진이 없는 패널은 그림을 삼키고 모든 읽기가 비어 있다.
#[test]
fn a_pane_without_an_engine_swallows_images() {
    let mut p = Pane::new(20, 5, PaneOptions::default());
    p.feed(b"a\x1b_Ga=T,i=1,f=24,s=1,v=1;AAAA\x1b\\b\x1bPq#1~~\x1b\\c");
    p.render(true);
    assert_eq!(p.row_text(0).unwrap(), "abc");
    assert!(p.gfx_wire().is_empty() && p.gfx_image("").is_none() && !p.take_gfx_anim_wake());
    assert_eq!(p.gfx_anim_step(&mut 9), (false, None));
}

/// 조각을 아무렇게나 섞고 잘라 먹여도 패닉이 없고, 배치는 늘 찾을 수 있는 그림을 가리킨다.
#[test]
fn random_streams_never_panic() {
    const BITS: [&str; 40] = [
        "\x1b_Ga=T,i=1,f=24,s=1,v=1;AAAA\x1b\\", "\x1b_Ga=T,i=2,f=24,s=1,v=1,c=900,r=900;AAAA\x1b\\",
        "\x1b_Ga=T,i=3,f=24,s=1,v=1,U=1,c=4,r=2;AAAA\x1b\\", "\x1b_Ga=p,i=1,p=2,P=2,H=-99999,V=99999\x1b\\",
        "\x1b_Ga=p,i=3,P=3\x1b\\", "\x1b_Ga=f,i=1,f=24,s=1,v=1,z=9;AAAA\x1b\\", "\x1b_Ga=a,i=1,s=3\x1b\\",
        "\x1b_Ga=d,d=A\x1b\\", "\x1b_Ga=t,i=4,m=1;", "\x1b_G", "\x1b\\", "\x1bPq", "#1!40~-", "!9~$", "\"1;1;300;300", "\x1bP0;1q",
        "\x1b[38;2;0;0;3m\u{10EEEE}\u{305}\u{305}\u{10EEEE}\u{10EEEE}", "\u{10EEEE}\u{30D}", "\x1b[2J", "\x1b[3J", "\x1bc", "\x1b[?1049h",
        "\x1b[?1049l", "\x1b[?80h", "\x1b[2;3r", "\x1b[r", "\x1b[9S", "\x1b[9T", "\x1b[9L", "\x1b[9M", "\x1bM", "\n\n\n\n", "text 가나",
        "\x1b[H", "\x1b[99;99H", "\x1b[K", "\x18", "\u{9c}", ";", "\x1b[9999X",
    ];
    let mut seed = 0x2545_f491_4f6c_dd1du64;
    let mut roll = move |n: usize| {
        seed ^= seed << 13;
        seed ^= seed >> 7;
        seed ^= seed << 17;
        (seed % n as u64) as usize
    };
    let budget = Arc::new(ByteBudget::new(1 << 20));
    let mut seen = 0;
    for _ in 0..400 {
        let mut p = Pane::with_graphics(1 + roll(30), 1 + roll(9), PaneOptions::default(), budget.clone());
        p.set_gfx_display_ok(roll(8) > 0);
        p.set_cell_px([None, Some((0, 0)), Some((1, 1)), Some((9, 18)), Some((u32::MAX, u32::MAX))][roll(5)]);
        for _ in 0..40 {
            let mut bytes: Vec<u8> = (0..roll(5)).flat_map(|_| BITS[roll(BITS.len())].bytes()).collect();
            if roll(6) == 0 && !bytes.is_empty() {
                bytes.truncate(roll(bytes.len()));
            }
            p.ingest(&bytes);
            match roll(14) {
                0 => p.resize(1 + roll(40), 1 + roll(12)),
                1 => p.scroll_by(roll(20) as i64 - 6),
                2 => {
                    let state = p.export_state();
                    let (cols, rows) = (p.cols(), p.rows());
                    p = Pane::with_graphics(cols, rows, PaneOptions::default(), budget.clone());
                    p.set_gfx_display_ok(true);
                    p.import_state(&state);
                }
                3 => {
                    p.gfx_anim_step(&mut roll(3));
                }
                _ => {}
            }
            p.render(true);
            for pl in p.gfx_wire() {
                seen += 1;
                assert!(p.gfx_image(&pl.hash).is_some() && pl.col >= 0 && pl.cols > 0 && pl.rows > 0, "{pl:?}");
            }
            p.gfx_placements(i64::MIN / 4, 9);
            p.gfx_placeholders(i64::MIN, i64::MAX);
        }
    }
    assert_eq!(budget.used(), 0);
    assert!(seen > 2_000, "{seen}");
}
