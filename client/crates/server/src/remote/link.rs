//! 상류 연결 하나의 상태와, 거기서 온 프레임의 갈래 — 정본 `serverremote.RemoteLink`·`_remote_reader`.

use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet, VecDeque};
use std::time::Duration;

use proto::server_caps::{ServerCaps, VIEW_LACKS_FIELD, parse_view_lacks};
use serde_json::{Map, Value, json};

use super::actions::relay_lacks;
use super::sanitize::{
    relay_frame_ok, sanitize_blocks, sanitize_claude_tail, sanitize_content_reply, sanitize_cwd,
    sanitize_layout, sanitize_windows,
};
use super::text::{int, text, truthy};
use super::transport::{LinkEnd, LinkSpec};

/// 받는 칸 가운데 이름을 아는 것. 이 밖의 칸은 [`UNKNOWN_KEYS_MAX`] 개까지만 쌓는다.
const KNOWN_STATUS_KEYS: &[&str] = &[
    "t",
    "session",
    "windows",
    "active_pane",
    "zoomed",
    "sync",
    "pane_title",
    "single_border",
    "win_mouse_motion",
    "boot_id",
    "coalesce_repaints",
    "nest_auto_attach",
    "vt_parser",
    "window_size",
    "auto_rename",
    "border_status",
    "monitor_activity",
    "monitor_bell",
    "disabled_plugins",
    "panes_claude",
    "claude_active",
    "claude_usage",
    "claude_model",
    "claude_account",
    "claude_account_full",
    "claude_pending",
    "claude_auto_mode",
    "claude_auto_yes",
    "claude_auto_redraw",
    "claude_resume_verify",
    "claude_warn",
    "claude_warn_kind",
    "claude_warn_n",
    "autoresume",
    "usage_limits",
    "usage_age_sec",
    "tok5h_pct",
    "tok7d_pct",
    "week_sonnet_pct",
    "ph_panes",
    "ph_max_lines",
    "prompt_clear",
    "prompt_clear_queue",
];
const UNKNOWN_KEYS_MAX: usize = 16;
/// 은퇴한 칸. 옛 상류가 보내도 버린다.
const RETIRED_STATUS_KEYS: &[&str] = &[
    "claude_tokens",
    "xc_totals",
    "token_debug",
    "capture",
    "capture_path",
    "capture_size",
];
/// `plugin_badges` 가운데 은퇴한 기능의 것.
const RETIRED_BADGES: &[&str] = &["rec"];

/// 링크 하나가 하류용으로 발급하는 합성 탭 키의 상한.
const CASCADE_WIDS_MAX: usize = 512;
/// 쥐고 있는 그림 메타의 상한.
const IMG_META_MAX: usize = 1024;

/// 상류 status 하나가 하류에 일으킬 일의 최소 간격.
const STATUS_PUSH_MIN_GAP: Duration = Duration::from_millis(50);

/// 하류에만 있는 탭바 취향. 링크가 아니라 **호스트**의 것이라 다시 붙어도 남는다. 키는 상류의 안정
/// 창 번호([`win_key`])다.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct Sticky {
    pub pinned: BTreeSet<i64>,
    /// 이 뷰에서만 숨긴 탭.
    pub detached: BTreeSet<i64>,
}

/// 상류 창의 안정 키. 상류가 번호를 주면 그것이고, 옛 상류의 제 탭이면 자리 번호다.
///
/// 옛 상류의 **원격** 탭은 키가 없다. 자리 번호를 쓰면 같은 목록에 있는 상류 제 탭의 번호와 겹친다.
pub(super) fn win_key(window: &Value) -> Option<i64> {
    if let Some(wid) = int(window.get("wid")) {
        return Some(wid);
    }
    if truthy(window.get("remote")) {
        return None;
    }
    int(window.get("index"))
}

/// 상류에서 온 프레임 하나가 뜻하는 일.
#[derive(Debug, Clone, PartialEq)]
pub enum Upstream {
    /// 삼킨다.
    Ignore,
    /// status 를 흡수했다.
    Status(StatusChange),
    /// 링크를 닫는다. 재연결 여부는 [`LinkEnd::reconnects`].
    End(LinkEnd),
    /// 우리가 물은 전역 검색의 회신. [`super::search::Waiters::accept`] 로 넘긴다.
    SearchReply(Value),
    /// 이 링크를 보는 클라들에게 넘긴다.
    Relay(Delivery),
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct StatusChange {
    /// 탭 목록이 달라졌다. 모든 클라의 탭바를 고친다. 아니면 보는 클라만 고친다.
    pub tabs_changed: bool,
    /// 「응답 없음」이라고 알린 뒤에 탭이 왔다. `notice::attach_merged_late` 를 보낸다.
    pub merged_late: bool,
}

/// 하류로 넘길 프레임과 받을 이.
#[derive(Debug, Clone, PartialEq)]
pub struct Delivery {
    pub msg: Value,
    /// 있으면 이 클라에게만 간다(상류가 되돌려 준 `_req_token`).
    token: Option<Value>,
}

impl Delivery {
    /// 이 링크를 보고 있는 클라가 받는가. `client` 는 [`super::Federation::tag_for_upstream`] 에
    /// 넘긴 번호다.
    pub fn reaches(&self, client: u64, has_cap: impl Fn(&str) -> bool) -> bool {
        if self.token.as_ref().is_some_and(|t| *t != json!(client)) {
            return false;
        }
        // 광고하지 않은 클라는 이 프레임들을 한 바이트도 받지 않는다.
        match self.kind() {
            t @ ("blocks" | "claude" | "cwd") => has_cap(t),
            "img-put" | "img-place" | "img-data" => has_cap("img"),
            _ => true,
        }
    }

    /// 요청한 이에게만 가는 복사 회신인가. 보내기 전에 부르는 쪽이 복사 순번을 확인하고, 더 나중의
    /// 복사가 이미 나갔으면 `text` 를 비운다.
    pub fn is_copy_reply(&self) -> bool {
        self.token.is_some() && self.kind() == "selection" && truthy(self.msg.get("text"))
    }

    pub fn is_image(&self) -> bool {
        self.kind().starts_with("img-")
    }

    fn kind(&self) -> &str {
        self.msg["t"].as_str().unwrap_or("")
    }
}

/// 상류 연결 하나.
#[derive(Debug, Clone)]
pub struct Link {
    /// 링크의 이름([`LinkSpec::name`]).
    pub host: String,
    pub spec: LinkSpec,
    /// 연결마다 다른 번호. 같은 호스트에 다시 붙으면 새 번호다.
    pub serial: u64,
    /// 「연결됐지만 응답 없음」을 알렸다.
    pub silent_notified: bool,
    pub push: StatusPush,
    windows: Vec<Value>,
    boot_id: Option<String>,
    server_caps: Option<ServerCaps>,
    upstream_lacks: BTreeSet<String>,
    last_status: Map<String, Value>,
    cascade: BTreeMap<i64, i64>,
    img_meta: ImgMeta,
}

impl Link {
    pub(super) fn new(host: String, spec: LinkSpec, serial: u64) -> Self {
        Self {
            host,
            spec,
            serial,
            silent_notified: false,
            push: StatusPush::default(),
            windows: Vec::new(),
            boot_id: None,
            server_caps: None,
            upstream_lacks: BTreeSet::new(),
            last_status: Map::new(),
            cascade: BTreeMap::new(),
            img_meta: ImgMeta::default(),
        }
    }

    /// 첫 status 가 와서 탭이 병합됐는가.
    pub fn is_merged(&self) -> bool {
        !self.windows.is_empty()
    }

    pub fn windows(&self) -> &[Value] {
        &self.windows
    }

    pub fn server_caps(&self) -> Option<&ServerCaps> {
        self.server_caps.as_ref()
    }

    /// 상류가 제 위로 못 보낸다고 알린 action 인가.
    pub(super) fn upstream_lacks(&self, name: &str) -> bool {
        self.upstream_lacks.contains(name)
    }

    pub(super) fn boot_id(&self) -> Option<&str> {
        self.boot_id.as_deref()
    }

    pub(super) fn latch_boot_id(&mut self, boot: &str) {
        self.boot_id = Some(boot.to_owned());
    }

    pub(super) fn last_status(&self) -> &Map<String, Value> {
        &self.last_status
    }

    pub fn relay_lacks(&self) -> BTreeSet<String> {
        relay_lacks(self.server_caps.as_ref(), &self.upstream_lacks)
    }

    /// 병합 탭바에 보이는 `(상류 자리, 창)`.
    pub(super) fn visible<'a>(
        &'a self,
        sticky: &'a Sticky,
    ) -> impl Iterator<Item = (usize, &'a Value)> {
        self.windows
            .iter()
            .enumerate()
            .filter(|(_, w)| win_key(w).is_none_or(|k| !sticky.detached.contains(&k)))
    }

    /// 탭바에 적을 이름 `⇄호스트:이름`. 상류의 원격 탭은 이미 `⇄` 로 시작하니 표식을 한 번만 남긴다.
    pub(super) fn tab_name(&self, window: &Value) -> String {
        let name = window["name"].as_str().unwrap_or("");
        let name = match name.strip_prefix('⇄') {
            Some(rest) if truthy(window.get("remote")) => rest,
            _ => name,
        };
        format!("⇄{}:{name}", self.host)
    }

    /// 하류(2단)가 쓸 안정 키. **음수**라 로컬 탭 번호와 겹치지 않는다. `seq` 는 서버에 하나다.
    pub(super) fn cascade_wid(&mut self, key: Option<i64>, seq: &mut i64) -> Option<i64> {
        let key = key?;
        if let Some(got) = self.cascade.get(&key) {
            return Some(*got);
        }
        if self.cascade.len() >= CASCADE_WIDS_MAX {
            return None;
        }
        *seq -= 1;
        self.cascade.insert(key, *seq);
        Some(*seq)
    }

    /// 상류 프레임 하나를 흡수하거나 하류로 넘길 꼴로 바꾼다.
    pub(super) fn on_frame(&mut self, sticky: &mut Sticky, msg: Value) -> Upstream {
        let Value::Object(mut fields) = msg else {
            return Upstream::Ignore;
        };
        let kind = fields
            .get("t")
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_owned();
        match kind.as_str() {
            // 상류의 능력은 링크의 것이다. 흘리면 하류 클라가 우리 능력으로 읽는다.
            "server_caps" => {
                self.server_caps = Some(ServerCaps::from_value(&Value::Object(fields)));
                return Upstream::Ignore;
            }
            "pong" => return Upstream::Ignore,
            "status" => return Upstream::Status(self.absorb_status(sticky, fields)),
            "bye" => return Upstream::End(LinkEnd::Bye),
            "restarting" => return Upstream::End(LinkEnd::Restarting),
            // 토큰이 글이면 우리가 물은 것이다. 클라가 물은 것은 숫자다.
            "search_results" if fields.get("_req_token").is_some_and(Value::is_string) => {
                return Upstream::SearchReply(Value::Object(fields));
            }
            _ => {}
        }
        let token = fields.remove("_req_token").filter(|t| !t.is_null());
        let mut msg = Value::Object(fields);
        if !relay_frame_ok(&msg) {
            return Upstream::Ignore;
        }
        match kind.as_str() {
            "blocks" => {
                let blocks = msg["blocks"].as_array().map_or(&[][..], Vec::as_slice);
                msg["blocks"] = sanitize_blocks(blocks).into();
            }
            "claude" => {
                msg["tail"] = sanitize_claude_tail(msg["tail"].as_str().unwrap_or("")).into();
            }
            "content" => msg = sanitize_content_reply(msg),
            "layout" => msg = sanitize_layout(msg),
            "cwd" => msg["cwd"] = json!(sanitize_cwd(msg["cwd"].as_str())),
            "img-put" => self.img_meta.put(&msg),
            _ => {}
        }
        Upstream::Relay(Delivery { msg, token })
    }

    fn absorb_status(&mut self, sticky: &mut Sticky, mut msg: Map<String, Value>) -> StatusChange {
        let lacks = parse_view_lacks(&msg);
        msg.remove(VIEW_LACKS_FIELD);
        if msg.contains_key("windows") {
            self.upstream_lacks = lacks;
        }
        let boot = msg
            .get("boot_id")
            .and_then(Value::as_str)
            .map(str::to_owned);
        let windows = sanitize_windows(msg.get("windows"));
        self.merge_status(msg);
        // 탭 목록을 반영하기 **전에** 본다. 아니면 옛 키가 새 탭에 한 프레임이라도 붙는다.
        self.check_boot(sticky, boot.as_deref());
        let tabs_changed = windows != self.windows;
        if tabs_changed {
            self.windows = windows;
        }
        let merged_late = tabs_changed && self.silent_notified && self.is_merged();
        if merged_late {
            self.silent_notified = false;
        }
        StatusChange {
            tabs_changed,
            merged_late,
        }
    }

    /// 상류 status 를 쌓는다. 가벼운 status 가 온전한 status 의 칸을 지우지 않게 합치고, 모르는 칸은
    /// 상한까지만 받는다.
    fn merge_status(&mut self, msg: Map<String, Value>) {
        let known = |k: &str| KNOWN_STATUS_KEYS.contains(&k);
        let mut unknown = self.last_status.keys().filter(|k| !known(k)).count();
        for (k, mut v) in msg {
            if RETIRED_STATUS_KEYS.contains(&k.as_str()) {
                continue;
            }
            if k == "plugin_badges"
                && let Some(badges) = v.as_array_mut()
            {
                let retired = |v: &Value| v.as_str().is_some_and(|s| RETIRED_BADGES.contains(&s));
                badges.retain(|b| !retired(&b["kind"]) && !retired(&b["name"]));
            }
            if !known(&k) && !self.last_status.contains_key(&k) {
                if unknown >= UNKNOWN_KEYS_MAX {
                    continue;
                }
                unknown += 1;
            }
            self.last_status.insert(k, v);
        }
    }

    /// 상류가 다시 떴으면 창 번호가 1부터 다시 매겨진다. 옛 키는 엉뚱한 탭에 맞으므로 비운다.
    fn check_boot(&mut self, sticky: &mut Sticky, boot: Option<&str>) {
        let Some(boot) = boot.filter(|b| !b.is_empty()) else {
            return;
        };
        if self.boot_id.as_deref() == Some(boot) {
            return;
        }
        if self.boot_id.is_some() {
            *sticky = Sticky::default();
            self.cascade.clear();
        }
        self.latch_boot_id(boot);
    }

    /// 그림 프레임을 클라 하나에게 보낼 묶음으로 바꾼다. 상류는 메타를 링크에 한 번만 주므로, 이
    /// 클라가 아직 모르는 그림의 메타를 배치 앞에 붙인다. `announced` 는 그 클라의 것이다.
    pub fn image_frames(&self, msg: &Value, announced: &mut HashSet<String>) -> Vec<Value> {
        let mut out = Vec::new();
        match msg["t"].as_str() {
            Some("img-put") => {
                if let Some(h) = text(msg, "hash")
                    && announced.insert(h.to_owned())
                {
                    out.push(msg.clone());
                }
                return out;
            }
            Some("img-place") => {
                let placed = msg["placements"].as_array().into_iter().flatten();
                for h in placed.filter_map(|p| text(p, "hash")) {
                    if !announced.contains(h)
                        && let Some(meta) = self.img_meta.by_hash.get(h)
                    {
                        announced.insert(h.to_owned());
                        out.push(meta.clone());
                    }
                }
            }
            _ => {}
        }
        out.push(msg.clone());
        out
    }
}

/// 상류가 보낸 `img-put` 들. 오래된 것부터 버린다.
#[derive(Debug, Clone, Default)]
struct ImgMeta {
    by_hash: HashMap<String, Value>,
    order: VecDeque<String>,
}

impl ImgMeta {
    fn put(&mut self, msg: &Value) {
        let Some(h) = text(msg, "hash") else { return };
        if self.by_hash.insert(h.to_owned(), msg.clone()).is_some() {
            self.order.retain(|x| x != h);
        }
        self.order.push_back(h.to_owned());
        while self.order.len() > IMG_META_MAX {
            if let Some(old) = self.order.pop_front() {
                self.by_hash.remove(&old);
            }
        }
    }
}

/// 누구의 status 를 다시 보내나.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
pub enum PushScope {
    /// 이 링크를 보는 클라.
    Viewers,
    /// 모든 클라(탭 목록이 달라졌다).
    Everyone,
}

/// 상류 status 로 생기는 재전송을 합친다. 버리지 않고 빈도만 줄인다. 마지막 상태는 반드시 나간다.
///
/// 시각은 아무 단조 시계의 값이면 된다.
#[derive(Debug, Clone, Default)]
pub struct StatusPush {
    last: Option<Duration>,
    pending: Option<PushScope>,
    scheduled: bool,
}

/// [`StatusPush::request`] 의 답.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum PushStep {
    /// 지금 보낸다.
    Now(PushScope),
    /// 이만큼 뒤에 [`StatusPush::fire`] 를 부른다.
    After(Duration),
    /// 이미 예약돼 있다.
    Queued,
}

impl StatusPush {
    pub fn request(&mut self, now: Duration, tabs_changed: bool) -> PushStep {
        let scope = if tabs_changed {
            PushScope::Everyone
        } else {
            PushScope::Viewers
        };
        // 기다리는 사이 탭 목록이 한 번이라도 바뀌었으면 모두에게 보낸다.
        let scope = self.pending.map_or(scope, |p| p.max(scope));
        let wait = self
            .last
            .and_then(|last| (last + STATUS_PUSH_MIN_GAP).checked_sub(now))
            .filter(|w| !w.is_zero());
        match wait {
            None => {
                self.pending = None;
                self.scheduled = false;
                self.last = Some(now);
                PushStep::Now(scope)
            }
            Some(wait) => {
                self.pending = Some(scope);
                if std::mem::replace(&mut self.scheduled, true) {
                    PushStep::Queued
                } else {
                    PushStep::After(wait)
                }
            }
        }
    }

    /// 예약한 때가 됐다. 그 사이 즉시 나갔으면 할 일이 없다. 링크가 죽었으면 부르지 않는다.
    pub fn fire(&mut self, now: Duration) -> Option<PushScope> {
        self.scheduled = false;
        self.last = Some(now);
        self.pending.take()
    }
}
