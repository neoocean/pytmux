//! 전역 검색을 상류들에 묻고 합친다 — 정본 `serverremote.remote_search_merge`.
//!
//! 순서: [`plan`] 이 물을지 정하고, 물으면 링크마다 [`Waiters::ask`] 로 요청을 지어 보낸다. 회신은
//! `Upstream::SearchReply` 로 오고 [`Waiters::accept`] 가 주인을 가린다. 다 오거나 [`TIMEOUT`] 이 지나면
//! [`merge`] 를 부른다. 빠진 상류는 `hosts` 칸에 사유와 함께 남는다.

use std::collections::HashMap;
use std::time::Duration;

use serde_json::{Map, Value, json};

use super::federation::Federation;
use super::text::{head, int, strip_ctrl, truthy};

/// 상류의 회신을 기다리는 시한. 옛 상류는 이 명령을 몰라 답이 아예 없다.
pub const TIMEOUT: Duration = Duration::from_secs(2);
const ITEMS_MAX: usize = 200;
const TEXT_MAX: usize = 400;
/// 홉 상한. 서로를 보는 두 서버(A→B, B→A) 사이에서 검색이 끝없이 번지지 않게 한다.
const MAX_HOPS: usize = 4;

/// 회신을 기다리는 물음들.
///
/// 토큰은 순번이라 짐작할 수 있다. 그래서 **어느 연결에 물었는지**를 함께 쥐고, 그 연결에서 온 것만
/// 받는다. 토큰만 보면 침해된 상류가 다른 상류의 답을 지어낼 수 있다.
#[derive(Debug, Clone, Default)]
pub struct Waiters {
    seq: u64,
    asked: HashMap<String, u64>,
}

impl Waiters {
    /// 상류 하나에 보낼 요청과 그 토큰. `serial` 은 [`super::Link::serial`] 이다.
    pub fn ask(&mut self, serial: u64, query: &str, plan: Ask) -> (String, Value) {
        self.seq += 1;
        let token = format!("sa:{}", self.seq);
        self.asked.insert(token.clone(), serial);
        let msg = json!({
            "t": "cmd",
            "action": "search_all",
            "query": query,
            "hops": plan.hops,
            "limit": plan.limit,
            "_req_token": token,
        });
        (token, msg)
    }

    /// 회신의 주인. 묻지 않았거나 다른 연결에서 온 것이면 `None` 이고, 그때 기다림은 그대로 남는다.
    pub fn accept(&mut self, serial: u64, msg: &Value) -> Option<String> {
        let token = msg["_req_token"].as_str()?;
        if self.asked.get(token) != Some(&serial) {
            return None;
        }
        self.asked.remove(token);
        Some(token.to_owned())
    }

    /// 시한이 지났거나 못 보냈다. 늦게 온 회신은 버린다.
    pub fn cancel(&mut self, token: &str) {
        self.asked.remove(token);
    }
}

/// 상류마다 같은 물음의 조건.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Ask {
    pub hops: usize,
    pub limit: usize,
}

/// 상류 하나의 결과.
#[derive(Debug, Clone, PartialEq)]
pub enum Answer {
    Got(Value),
    TimedOut,
    /// 보내지 못했다.
    Down,
}

/// 상류에 물을지 정한다. `out` 은 로컬 결과(`items`·`cap`·`panes`·`capped_panes`)다. 묻지 않으면
/// 그 사유를 `out` 에 적고 `None` 을 돌려준다.
pub fn plan(fed: &Federation, out: &mut Map<String, Value>, hops: Option<&Value>) -> Option<Ask> {
    if fed.links().is_empty() {
        return None;
    }
    // 음수를 먼저 접는다. 큰 음수가 오면 상한이 없는 것과 같다.
    let hops = usize::try_from(int(hops).unwrap_or(0)).unwrap_or(0);
    let limit = cap(out).saturating_sub(items(out).len());
    let state = if hops >= MAX_HOPS {
        out.insert("hops_capped".into(), json!(true));
        "hops"
    } else if limit == 0 {
        "skipped"
    } else {
        out.entry("hosts").or_insert_with(|| json!([]));
        return Some(Ask {
            hops: hops + 1,
            limit,
        });
    };
    for link in fed.links() {
        push(
            out,
            "hosts",
            json!({"host": link.host, "state": state, "n": 0}),
        );
    }
    None
}

/// 상류들의 답을 로컬 결과에 합친다. `answers` 는 물은 링크의 이름과 답이고 링크 차례다.
///
/// 자리를 둘로 싣는다. `gwin` 은 우리 병합 번호(표시), `win`·`wid`·`route` 는 마지막 서버의 자리와
/// 거기까지의 홉(이동)이다.
pub fn merge(
    fed: &Federation,
    local_tabs: usize,
    out: &mut Map<String, Value>,
    answers: &[(String, Answer)],
) {
    let cap = cap(out);
    let mut base = local_tabs;
    for (host, answer) in answers {
        let link = fed.link(host);
        let shown: HashMap<i64, (usize, String)> = link
            .into_iter()
            .flat_map(|l| fed.visible(l).map(move |(ri, w)| (ri, l.tab_name(w))))
            .enumerate()
            .map(|(k, (ri, name))| (ri as i64, (base + k, name)))
            .collect();
        base += shown.len();
        let state = match answer {
            Answer::Got(_) => "ok",
            Answer::TimedOut => "timeout",
            Answer::Down => "down",
        };
        let (mut n, mut hidden, mut dropped) = (0, 0, 0);
        let mut info = json!({"host": host, "state": state});
        if let Answer::Got(reply) = answer {
            for key in ["panes", "capped_panes"] {
                let sum = int(out.get(key))
                    .unwrap_or(0)
                    .saturating_add(int(reply.get(key)).unwrap_or(0));
                out.insert(key.into(), json!(sum));
            }
            if truthy(reply.get("truncated")) {
                info["truncated"] = json!(true);
                out.insert("truncated".into(), json!(true));
            }
            for hit in sanitize_items(&reply["items"]) {
                let Some((gwin, tab)) = shown.get(&hit.gwin) else {
                    // 이 뷰에서 숨긴 탭의 결과다. 갈 곳이 없어 세기만 한다.
                    hidden += 1;
                    continue;
                };
                if items(out).len() >= cap {
                    // 멈추지 않는다. 멈추면 뒤 상류들이 `hosts` 에서 사라진다.
                    out.insert("truncated".into(), json!(true));
                    dropped += 1;
                    continue;
                }
                let route: Vec<&str> = std::iter::once(host.as_str())
                    .chain(hit.route.iter().copied())
                    .collect();
                let item = json!({
                    "gwin": gwin, "tab": tab, "title": hit.title, "text": hit.text,
                    "route": route, "win": hit.win, "wid": hit.wid,
                    "pane": hit.pane, "line": hit.line, "remote": true,
                });
                push(out, "items", item);
                n += 1;
            }
        }
        info["n"] = json!(n);
        if hidden > 0 {
            info["hidden"] = json!(hidden);
        }
        if dropped > 0 {
            info["dropped"] = json!(dropped);
        }
        push(out, "hosts", info);
    }
}

fn cap(out: &Map<String, Value>) -> usize {
    usize::try_from(int(out.get("cap")).unwrap_or(0)).unwrap_or(0)
}

fn items(out: &Map<String, Value>) -> &[Value] {
    out.get("items")
        .and_then(Value::as_array)
        .map_or(&[], Vec::as_slice)
}

fn push(out: &mut Map<String, Value>, key: &str, v: Value) {
    if let Value::Array(a) = out.entry(key).or_insert_with(|| json!([])) {
        a.push(v);
    }
}

struct Hit<'a> {
    win: i64,
    wid: Option<i64>,
    /// 그 상류의 병합 자리(`Link::windows` 안의 자리).
    gwin: i64,
    pane: i64,
    line: i64,
    route: Vec<&'a str>,
    title: String,
    text: String,
}

/// 상류의 결과 목록. 갈 자리가 온전하지 않은 줄은 버린다.
fn sanitize_items(items: &Value) -> impl Iterator<Item = Hit<'_>> {
    let show = |v: &Value| strip_ctrl(head(v.as_str().unwrap_or(""), TEXT_MAX));
    let list = items.as_array().map_or(&[][..], Vec::as_slice);
    list.iter().take(ITEMS_MAX).filter_map(move |u| {
        let win = int(u.get("win"))?;
        let route = u["route"].as_array().map_or(&[][..], Vec::as_slice);
        Some(Hit {
            win,
            wid: int(u.get("wid")),
            gwin: int(u.get("gwin")).unwrap_or(win),
            pane: int(u.get("pane"))?,
            line: int(u.get("line")).filter(|l| *l >= 0)?,
            route: route
                .iter()
                .take(MAX_HOPS)
                .filter_map(Value::as_str)
                .collect(),
            title: show(&u["title"]),
            text: show(&u["text"]),
        })
    })
}
