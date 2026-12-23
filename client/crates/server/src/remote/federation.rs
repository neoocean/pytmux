//! 붙어 있는 상류 전부와 병합 탭바 — 정본 `ServerRemoteMixin` 의 `_remotes`·`_remote_sticky`·
//! `_remote_tabs`·`_remote_status_override`·`remote_relay*`, 저장 칸 `remotes`.
//!
//! 병합 번호는 `로컬 탭 수 + 앞선 링크들의 보이는 탭 수 + 자리` 다. 링크의 차례는 붙은 차례다.

use std::collections::{BTreeMap, BTreeSet};

use proto::server_caps::VIEW_LACKS_FIELD;
use serde_json::{Value, json};

use super::actions::REQ_TOKEN;
use super::link::{Link, Sticky, Upstream, win_key};
use super::sanitize::hash_ok;
use super::text::{int_or_bool, truthy};
use super::transport::LinkSpec;

/// 원격 보기의 status 에서 **이 서버**가 정하는 칸. 상류 값이 새면 클라의 설정 화면이 상류의 설정을
/// 제 것으로 보인다.
const LOCAL_STATUS_KEYS: &[&str] = &[
    "coalesce_repaints",
    "nest_auto_attach",
    "vt_parser",
    "window_size",
    "auto_rename",
    "border_status",
    "monitor_activity",
    "monitor_bell",
    "disabled_plugins",
    "single_border",
    "win_mouse_motion",
    "boot_id",
    "ime_show",
    "ime_autoswitch",
    "ime_autoswitch_mode",
    "exit_empty",
    "exit_bang",
    "history_limit",
    "namesync_auto",
    "claude_restore",
    "shell_integration",
    "prompt_history_bar",
    "ph_max_lines",
];

/// [`Federation::detach_tab`] 의 결과.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum TabDetach {
    /// 원격 탭이 아니다.
    NotRemote,
    /// 숨겼다. 이 호스트를 보던 클라를 로컬 화면으로 돌리고 모두의 탭바를 고친다.
    Hidden { host: String },
    /// 마지막 탭이었다. 링크를 통째로 끊는다([`Federation::detach`]).
    LastTab { host: String },
}

/// 붙어 있는 상류들. 전송은 갖지 않는다.
#[derive(Debug, Clone, Default)]
pub struct Federation {
    links: Vec<Link>,
    sticky: BTreeMap<String, Sticky>,
    next_serial: u64,
    cascade_seq: i64,
}

impl Federation {
    pub fn links(&self) -> &[Link] {
        &self.links
    }

    pub fn link(&self, host: &str) -> Option<&Link> {
        self.links.iter().find(|l| l.host == host)
    }

    pub fn link_mut(&mut self, host: &str) -> Option<&mut Link> {
        self.links.iter_mut().find(|l| l.host == host)
    }

    /// 전송이 열리고 hello 가 나간 링크를 올린다. 같은 이름의 옛 링크는 밀어내지만 고정·숨김은
    /// 이어받는다. 이름을 못 지으면 `None`.
    pub fn attach(&mut self, spec: LinkSpec) -> Option<&mut Link> {
        let host = spec.name()?;
        self.drop_link(&host);
        self.sticky.entry(host.clone()).or_default();
        self.next_serial += 1;
        self.links.push(Link::new(host, spec, self.next_serial));
        self.links.last_mut()
    }

    /// 링크만 내린다(끊김·교체). 고정·숨김은 남는다.
    pub fn drop_link(&mut self, host: &str) -> Option<Link> {
        let i = self.links.iter().position(|l| l.host == host)?;
        Some(self.links.remove(i))
    }

    /// 사용자가 끊었다. 고정·숨김도 버린다. `None` 이면 전부다. 내린 링크들을 돌려준다. 보류 중인
    /// 재연결은 부르는 쪽이 함께 취소한다.
    pub fn detach(&mut self, host: Option<&str>) -> Vec<Link> {
        match host {
            Some(host) => {
                self.sticky.remove(host);
                self.drop_link(host).into_iter().collect()
            }
            None => {
                self.sticky.clear();
                std::mem::take(&mut self.links)
            }
        }
    }

    /// 링크의 상태를 바꾸는 상류 프레임([`super::Intake::State`]) 하나. `serial` 이 지금 링크의 것이 아니면(교체된 옛 연결의 지각 프레임) 삼킨다.
    pub fn on_frame(&mut self, host: &str, serial: u64, msg: Value) -> Upstream {
        let Some(link) = self
            .links
            .iter_mut()
            .find(|l| l.host == host && l.serial == serial)
        else {
            return Upstream::Ignore;
        };
        link.on_frame(self.sticky.entry(host.to_owned()).or_default(), msg)
    }

    // ---- 병합 탭바 ----

    fn sticky_of(&self, host: &str) -> &Sticky {
        static NONE: Sticky = Sticky {
            pinned: BTreeSet::new(),
            detached: BTreeSet::new(),
        };
        self.sticky.get(host).unwrap_or(&NONE)
    }

    /// 한 링크의 보이는 탭 `(상류 자리, 창)`.
    pub(super) fn visible<'a>(
        &'a self,
        link: &'a Link,
    ) -> impl Iterator<Item = (usize, &'a Value)> {
        link.visible(self.sticky_of(&link.host))
    }

    /// 병합 번호 → `(링크, 상류 자리)`. 로컬 탭이면 `None`.
    pub fn tab_at(&self, local_tabs: usize, index: i64) -> Option<(&Link, usize)> {
        let n = usize::try_from(index).ok()?.checked_sub(local_tabs)?;
        self.links
            .iter()
            .flat_map(|l| self.visible(l).map(move |(ri, _)| (l, ri)))
            .nth(n)
    }

    /// 병합 탭 목록에 붙일 원격 탭들. `view` 는 이 클라가 보는 호스트이고, 그 링크의 탭만 활성 표시를
    /// 지닌다.
    pub fn tabs(&mut self, local_tabs: usize, view: Option<&str>) -> Vec<Value> {
        let mut out = Vec::new();
        for link in &mut self.links {
            let sticky = self.sticky.entry(link.host.clone()).or_default();
            let viewing = view == Some(link.host.as_str());
            let seen: Vec<Value> = link.visible(sticky).map(|(_, w)| w.clone()).collect();
            for w in seen {
                let key = win_key(&w);
                let flag = |name: &str| w.get(name).cloned().unwrap_or(json!(false));
                let mut tab = json!({
                    "index": local_tabs + out.len(),
                    "name": link.tab_name(&w),
                    "active": viewing && truthy(w.get("active")),
                    "remote": true,
                    "wid": link.cascade_wid(key, &mut self.cascade_seq),
                    "pinned": key.is_some_and(|k| sticky.pinned.contains(&k)),
                    "bell": flag("bell"),
                    "activity": flag("activity"),
                    "claude_done": flag("claude_done"),
                    "panes": w["panes"],
                });
                if w["kind"] == "content" {
                    tab["kind"] = json!("content");
                    tab["content"] = w["content"].clone();
                }
                out.push(tab);
            }
        }
        out
    }

    /// 원격 탭의 고정을 바꾼다(`None` 이면 뒤집는다). 상류에는 알리지 않는다. 바뀌었으면 `true` 이고
    /// 모두의 탭바를 고친다.
    pub fn set_pinned(&mut self, local_tabs: usize, index: i64, value: Option<bool>) -> bool {
        let Some((host, Some(key))) = self.key_at(local_tabs, index) else {
            return false;
        };
        let pinned = &mut self.sticky.entry(host).or_default().pinned;
        if value.unwrap_or(!pinned.contains(&key)) {
            pinned.insert(key);
        } else {
            pinned.remove(&key);
        }
        true
    }

    /// 원격 탭 하나를 이 뷰에서만 숨긴다.
    pub fn detach_tab(&mut self, local_tabs: usize, index: i64) -> TabDetach {
        let Some((host, key)) = self.key_at(local_tabs, index) else {
            return TabDetach::NotRemote;
        };
        if let Some(key) = key {
            let sticky = self.sticky.entry(host.clone()).or_default();
            sticky.detached.insert(key);
        }
        let empty = self
            .link(&host)
            .is_none_or(|l| self.visible(l).next().is_none());
        if empty {
            TabDetach::LastTab { host }
        } else {
            TabDetach::Hidden { host }
        }
    }

    fn key_at(&self, local_tabs: usize, index: i64) -> Option<(String, Option<i64>)> {
        let (link, ri) = self.tab_at(local_tabs, index)?;
        Some((link.host.clone(), win_key(&link.windows()[ri])))
    }

    // ---- 원격 보기의 status ----

    /// 보는 클라의 status. 상류가 쌓아 준 것을 바탕으로, 이 서버가 정하는 칸만 `local`(온전한 로컬
    /// status)의 값으로 덮는다. 상류 status 가 아직 없으면 `None` 이고 로컬 것을 보낸다.
    ///
    /// `local_tabs` 는 로컬 탭들의 `{index, name, pinned, bell, activity, claude_done}` 다. 활성 표시는
    /// 여기서 끈다.
    pub fn status_for_viewer(
        &mut self,
        view: &str,
        local: &Value,
        local_tabs: &[Value],
    ) -> Option<Value> {
        let link = self.link(view).filter(|l| !l.last_status().is_empty())?;
        let lacks = link.relay_lacks();
        let mut msg = link.last_status().clone();
        for key in LOCAL_STATUS_KEYS {
            match local.get(*key) {
                Some(v) => msg.insert((*key).to_owned(), v.clone()),
                None => msg.remove(*key),
            };
        }
        let mut windows = local_tabs.to_vec();
        for t in windows.iter_mut().filter_map(Value::as_object_mut) {
            t.insert("active".into(), json!(false));
        }
        windows.extend(self.tabs(local_tabs.len(), Some(view)));
        msg.insert("t".into(), json!("status"));
        msg.insert("session".into(), local["session"].clone());
        msg.insert("windows".into(), windows.into());
        msg.remove(VIEW_LACKS_FIELD);
        if !lacks.is_empty() {
            msg.insert(VIEW_LACKS_FIELD.into(), json!(lacks));
        }
        Some(msg.into())
    }

    // ---- 상류로 ----

    /// 하류 클라의 메시지를 상류로 보낼 꼴로 바꾼다. 요청한 이에게만 회신이 가야 하는 것은 그 클라의
    /// 번호를 싣고, 상류는 회신에 그대로 되돌려 준다.
    pub fn tag_for_upstream(mut msg: Value, client: u64) -> Value {
        let tagged = msg["action"]
            .as_str()
            .is_some_and(|a| REQ_TOKEN.contains(&a));
        if tagged {
            msg["_req_token"] = json!(client);
        }
        msg
    }

    /// 보는 클라의 `img-get`. 해시의 꼴이 아니면 `None` 이고 아무 데도 안 보낸다.
    pub fn image_request(msg: &Value, client: u64) -> Option<Value> {
        let hash = msg.get("hash").filter(|h| hash_ok(h))?;
        Some(json!({"t": "img-get", "hash": hash, "_req_token": client}))
    }

    /// 같은 상류의 두 탭을 합치는 `join_pane`. `src` 를 상류의 자리로 바꾼다. 로컬 탭이거나 다른
    /// 상류면 `None`(거부).
    pub(super) fn join_for_upstream(
        &self,
        view: &str,
        local_tabs: usize,
        msg: &Value,
    ) -> Option<Value> {
        let (link, ri) = self.tab_at(local_tabs, int_or_bool(msg.get("src"))?)?;
        if link.host != view {
            return None;
        }
        let mut out = msg.clone();
        out["src"] = json!(ri);
        Some(out)
    }

    /// 중첩 자동 승격 뒤에 갈 병합 번호 — 그 상류의 활성 탭. 탭이 없으면 `None`.
    pub fn active_tab_index(&self, local_tabs: usize, host: &str) -> Option<usize> {
        let mut base = local_tabs;
        for link in &self.links {
            let mut tabs = self.visible(link);
            if link.host == host {
                let active = tabs.position(|(_, w)| truthy(w.get("active"))).unwrap_or(0);
                return link.is_merged().then_some(base + active);
            }
            base += tabs.count();
        }
        None
    }

    // ---- 저장 ----

    /// 저장본의 `remotes` 칸.
    pub fn to_saved(&self) -> Vec<Value> {
        let one = |link: &Link| {
            let mut v = link.spec.to_value();
            if let Some(boot) = link.boot_id() {
                v["boot_id"] = json!(boot);
            }
            let sticky = self.sticky_of(&link.host);
            for (key, set) in [
                ("pinned_windows", &sticky.pinned),
                ("detached_windows", &sticky.detached),
            ] {
                if !set.is_empty() {
                    v[key] = json!(set);
                }
            }
            v
        };
        self.links.iter().map(one).collect()
    }

    /// 저장본 한 줄의 고정·숨김을, 그 줄의 [`LinkSpec`] 으로 다시 붙은 링크에 되살린다. 상류의
    /// `boot_id` 도 함께 되살려야 그 사이 상류가 다시 뜬 것을 알아챈다.
    pub fn restore_sticky(&mut self, saved: &Value) {
        let Some(host) = LinkSpec::from_value(saved).name() else {
            return;
        };
        let Some(link) = self.links.iter_mut().find(|l| l.host == host) else {
            return;
        };
        if let Some(boot) = super::text::text(saved, "boot_id") {
            link.latch_boot_id(boot);
        }
        let keys = |key: &str| {
            let items = saved[key].as_array().cloned().unwrap_or_default();
            items.into_iter().filter_map(|v| v.as_i64())
        };
        let sticky = self.sticky.entry(host).or_default();
        sticky.pinned.extend(keys("pinned_windows"));
        sticky.detached.extend(keys("detached_windows"));
    }
}
