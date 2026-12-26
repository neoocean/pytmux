//! 클라 명령이 갈 곳 — 정본 `serverio._handle_cmd` 의 원격 갈래(명령표 앞).
//!
//! 규칙 하나가 전부를 정한다. 원격 탭에는 원격 패널만, 로컬 탭에는 로컬 패널만 있다. 원격 보기 중의
//! 명령을 보이지 않는 로컬 트리에 조용히 돌리지 않는다.

use serde_json::{Value, json};

use super::actions::{BLOCK, IME_CHECKS, IME_FIX, is_relayed, upstream_knows};
use super::federation::Federation;
use super::notice;
use super::text::{int_or_bool, truthy};
use super::transport::LinkSpec;

/// 전환 증거(`redraw`)를 쓰는 명령.
const WINDOW_SWITCH: [&str; 4] = ["select_window", "next_window", "prev_window", "last_window"];
/// 로컬 보기에서 원격 탭의 번호를 받으면 거부하는 명령.
const LOCAL_MOVES: [&str; 5] = [
    "join_pane",
    "move_pane_to_tab",
    "move_tab",
    "move_window",
    "swap_window",
];

/// 명령 하나를 보낼 곳.
#[derive(Debug, Clone, PartialEq)]
pub enum Route {
    /// 상류에 붙는다. 결과 알림의 이름은 [`LinkSpec::name`](없으면 `?`)이다.
    Attach(LinkSpec),
    /// 원격 탭 하나를 숨긴다.
    DetachTab(i64),
    /// 링크를 끊는다. `None` 이면 전부.
    Detach(Option<String>),
    /// 원격에 새 탭을 만든다. 안 붙어 있으면 먼저 붙고, 그 뒤 [`new_window_msg`] 를 보낸다.
    NewWindow(LinkSpec),
    /// 이 클라의 보기를 `host` 로 돌린 **뒤** 상류에 보낸다. 거꾸로 하면 상류의 화면이 도착했을 때 이
    /// 클라가 아직 로컬을 보고 있어 버려진다.
    View { host: String, msg: Value },
    /// 보고 있는 상류로 보낸다.
    Upstream(Value),
    /// 이 클라에게 알리고 끝낸다.
    Notice(Value),
    /// 상류가 한/영 교정을 못 한다. 실려 온 스페이스를 평소 입력으로 보내는 거절 경로로 간다. 사유는
    /// `"remote"` 다.
    RefuseImeFix(Value),
    /// 로컬 명령표로 간다.
    Local {
        msg: Value,
        /// 정본의 `window_switch` — 전환 증거를 믿고 화면을 덜 보내도 된다.
        window_switch: bool,
    },
    /// 아무 일도 하지 않는다.
    Drop,
}

/// [`route_command`] 의 답.
#[derive(Debug, Clone, PartialEq)]
pub struct Routed {
    pub route: Route,
    /// 먼저 이 클라의 원격 보기를 푼다.
    pub leave_view: bool,
}

/// 원격에 새 탭을 만드는 요청. 보기를 그 상류로 돌린 뒤 보낸다.
pub fn new_window_msg() -> Value {
    json!({"t": "cmd", "action": "new_window"})
}

/// 명령의 갈 곳. `view` 는 이 클라가 보는 상류, `client` 는 이 클라의 번호, `local_tabs` 는 세션의
/// 로컬 탭 수다. 세션이 없는 클라는 부르는 쪽이 먼저 거른다.
pub fn route_command(
    fed: &Federation,
    view: Option<&str>,
    client: u64,
    local_tabs: usize,
    mut msg: Value,
) -> Routed {
    let stay = |route| Routed {
        route,
        leave_view: false,
    };
    let leave = |route| Routed {
        route,
        leave_view: true,
    };
    let action = msg["action"].as_str().unwrap_or("").to_owned();
    let action = action.as_str();
    match action {
        "remote_attach" => {
            let mut spec = LinkSpec::from_value(&msg);
            // `-J` 는 자동 승격이 ssh 명령줄에서 읽은 것만 쓴다. 명령으로는 못 준다.
            spec.jump = None;
            return stay(Route::Attach(spec));
        }
        "remote_detach" => {
            return stay(match msg.get("index").filter(|i| !i.is_null()) {
                Some(i) => int_or_bool(Some(i)).map_or(Route::Drop, Route::DetachTab),
                None => Route::Detach(LinkSpec::from_value(&msg).host),
            });
        }
        "remote_new_window" => {
            let spec = LinkSpec::from_value(&msg);
            return stay(Route::NewWindow(LinkSpec {
                via: None,
                jump: None,
                ..spec
            }));
        }
        "search_goto" if truthy(msg.get("route")) => {
            return stay(search_goto(fed, &msg));
        }
        _ => {}
    }

    let switching = WINDOW_SWITCH.contains(&action);
    let mut window_switch = switching && msg["redraw"] == true;
    if switching
        && view.is_some()
        && let Some(fields) = msg.as_object_mut()
    {
        fields.remove("redraw");
        window_switch = false;
    }
    let local = |msg, window_switch| Route::Local { msg, window_switch };

    if action == "select_window" {
        let Some(index) = to_int(msg.get("index")) else {
            return stay(Route::Drop);
        };
        if index < local_tabs as i64 {
            return Routed {
                route: local(msg, window_switch),
                leave_view: view.is_some(),
            };
        }
        return stay(match fed.tab_at(local_tabs, index) {
            Some((link, ri)) => Route::View {
                host: link.host.clone(),
                msg: json!({"t": "cmd", "action": "select_window", "index": ri}),
            },
            None => local(msg, false),
        });
    }

    let Some(view) = view else {
        let crosses = |key| int_or_bool(msg.get(key)).is_some_and(|i| i >= local_tabs as i64);
        if LOCAL_MOVES.contains(&action) && ["src", "to", "index"].into_iter().any(crosses) {
            return stay(Route::Notice(notice::mix_block_move()));
        }
        return stay(local(msg, window_switch));
    };
    let link = fed.link(view);
    if action == IME_FIX {
        let caps = link.and_then(|l| l.server_caps());
        let checks = IME_CHECKS.iter().all(|(field, cap)| {
            !truthy(msg.get(*field))
                || (upstream_knows(caps, cap) && link.is_some_and(|l| !l.upstream_lacks(cap)))
        });
        return match link {
            Some(_) if checks && upstream_knows(caps, action) => {
                stay(Route::Upstream(Federation::tag_for_upstream(msg, client)))
            }
            None if checks => leave(Route::RefuseImeFix(msg)),
            _ => stay(Route::RefuseImeFix(msg)),
        };
    }
    // 닫기 확인 판의 답. 원격 보기 중의 판은 상류가 냈고 닫을 대상도 상류가 쥐고 있다(pytmux-1113).
    // 링크가 죽었으면 로컬로 가도 대기 중인 판이 없어 아무 일도 안 한다.
    if action == "plugin_action" && msg["id"] == crate::cmd::CLOSE_ASK_ID {
        return match link {
            Some(_) => stay(Route::Upstream(msg)),
            None => leave(local(msg, window_switch)),
        };
    }
    if is_relayed(action) {
        return match link {
            // 옛 상류는 모르는 명령을 조용히 버린다. 보내지 않고 알린다.
            Some(link) if !upstream_knows(link.server_caps(), action) => {
                stay(Route::Notice(notice::relay_unknown(&link.host, action)))
            }
            Some(_) => stay(Route::Upstream(Federation::tag_for_upstream(msg, client))),
            // 링크가 방금 죽었다. `fold` 는 원격 패널의 번호를 싣고 있어 로컬에 돌리지 않는다.
            None if action == "fold" => leave(Route::Drop),
            None => leave(local(msg, window_switch)),
        };
    }
    if BLOCK.contains(&action) {
        let join = (action == "join_pane" && link.is_some())
            .then(|| fed.join_for_upstream(view, local_tabs, &msg))
            .flatten();
        return stay(match join {
            Some(msg) => Route::Upstream(msg),
            None => Route::Notice(notice::mix_block_cmd()),
        });
    }
    // 새 탭은 로컬 탭이다. 보기를 풀어 사용자가 그 탭을 보면서 받게 한다.
    let leave_view = matches!(action, "open_content" | "new_window");
    Routed {
        route: local(msg, window_switch),
        leave_view,
    }
}

/// 원격 검색 결과로 간다. 첫 홉이 우리 링크이고 나머지를 실어 넘긴다.
fn search_goto(fed: &Federation, msg: &Value) -> Route {
    let hops = msg["route"].as_array().map_or(&[][..], Vec::as_slice);
    let link = hops
        .first()
        .and_then(Value::as_str)
        .and_then(|h| fed.link(h));
    let Some(link) = link else {
        return Route::Notice(notice::search_goto_gone());
    };
    let rest: Vec<&str> = hops[1..].iter().filter_map(Value::as_str).collect();
    let query = match msg.get("query") {
        None => String::new(),
        Some(Value::String(q)) => q.clone(),
        Some(other) => other.to_string(),
    };
    Route::View {
        host: link.host.clone(),
        msg: json!({
            "t": "cmd", "action": "search_goto", "route": rest,
            "wid": msg["wid"], "win": msg["win"], "pane": msg["pane"], "line": msg["line"],
            "query": query,
        }),
    }
}

/// 파이썬 `int(x)`. 없으면 0 이고, 못 읽으면 `None`(정본은 예외로 명령을 버린다).
fn to_int(v: Option<&Value>) -> Option<i64> {
    match v {
        None => Some(0),
        Some(Value::String(s)) => super::text::strip(s).parse().ok(),
        Some(Value::Number(n)) => n.as_i64().or_else(|| n.as_f64().map(|f| f as i64)),
        v => int_or_bool(v),
    }
}
