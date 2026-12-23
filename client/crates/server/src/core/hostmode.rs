//! pty-host 모드: 셸을 서버보다 오래 사는 프로세스에 띄운다. 정본 `serverio.serve` 의 host 연결과
//! `_on_host_lost`.
//!
//! 못 붙었거나 끊긴 동안에는 새 셸을 이 프로세스에 띄운다 — 그 셸은 재시작을 못 견딘다.

use std::sync::Arc;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::time::Duration;

use super::hub::Hub;
use super::state::{Core, CoreHandle, Event};
use crate::cmd::{Host, Stop};
use crate::ipc::{EndpointPaths, Published};
use crate::pipeline::SpawnSpec;
use crate::pipeline::pane::{Shell, Spawner};
use crate::ptyhost::client::next_pane_id;
use crate::ptyhost::proto::{Listing, PaneId as HostPaneId, SpawnSpec as HostSpec};
use crate::ptyhost::{HostEvents, HostLink, HostPaths, manager};
use crate::tree::PaneId;

/// 호스트가 셸을 다 끝내고 내려가기를 기다리는 상한.
const STOP_LIMIT: Duration = Duration::from_secs(6);

/// 호스트를 쓰는 설정인가.
pub fn enabled() -> bool {
    manager::host_enabled(std::env::var("PYTMUX_PTY_HOST").ok().as_deref(), cfg!(windows))
}

pub enum HostEvent {
    Up { link: HostLink, listing: Listing, clients: Arc<AtomicUsize> },
    /// 못 붙었거나 다시 못 붙었다. 더 시도하지 않는다.
    Down(String),
    Lost,
    StepDown,
    ResizeAck { pane: HostPaneId, switch: i64, at: u64 },
}

/// 코어가 쥔 호스트 쪽 상태.
#[derive(Default)]
pub struct HostSide {
    pub link: Option<HostLink>,
    /// 마지막으로 못 붙은 까닭.
    pub fail: String,
    clients: Arc<AtomicUsize>,
}

impl HostSide {
    /// 지금 붙어 있는 연결.
    pub fn live(&self) -> Option<&HostLink> {
        self.link.as_ref().filter(|l| l.connected())
    }

    pub fn note_clients(&self, n: usize) {
        self.clients.store(n, Ordering::Relaxed);
    }

    /// 호스트에 `pane` 번호로 띄우는 함수. 붙어 있지 않으면 `local` 이다.
    pub fn spawner(&self, pane: PaneId, local: &Arc<Spawner>) -> Arc<Spawner> {
        let (Some(link), Ok(id)) = (self.live().cloned(), HostPaneId::try_from(pane)) else {
            return local.clone();
        };
        let local = local.clone();
        Arc::new(move |s: &SpawnSpec, cols, rows, hand: &mut dyn FnMut(Shell)| {
            let text = |v: &std::ffi::OsStr| v.to_str().map(str::to_owned);
            let spec = HostSpec {
                argv: s.argv.clone(),
                // 사라진 디렉터리에서 시작하라고 해도 셸은 떠야 한다.
                cwd: s.cwd.clone().filter(|d| d.is_dir()),
                env: Some(s.env.iter().filter_map(|(k, v)| Some((text(k)?, text(v)?))).collect()),
            };
            match link.spawn(id, spec, cols, rows) {
                Ok(p) => {
                    hand(Shell::Host(p));
                    Ok(())
                }
                Err(_) => local(s, cols, rows, hand), // 그 사이 끊겼다
            }
        })
    }

    /// 셸까지 다 끝내고 호스트를 내린다.
    pub fn shut_down(&mut self, core: &CoreHandle, paths: &EndpointPaths) {
        match self.link.take() {
            Some(l) if l.connected() => {
                if !l.shutdown_host(STOP_LIMIT) {
                    core.log("ptyhost", "호스트가 제때 내려가지 않았다");
                }
            }
            other => {
                // 다시 붙으려던 것이 호스트를 새로 띄우지 않게 먼저 그만두게 한다.
                if let Some(l) = other {
                    l.detach();
                }
                // 못 붙은 사이 뒤늦게 뜬 호스트가 주인 없이 남는다. 패널이 있으면 남의 것이라 안 건드린다.
                if enabled() {
                    manager::shutdown_host_sync(&HostPaths::new(paths), true);
                }
            }
        }
    }
}

struct Events {
    core: CoreHandle,
    clients: Arc<AtomicUsize>,
}

impl Events {
    fn send(&self, e: HostEvent) {
        self.core.send(Event::Host(e));
    }
}

impl HostEvents for Events {
    fn has_clients(&self) -> bool {
        self.clients.load(Ordering::Relaxed) > 0
    }
    fn lost(&self) {
        self.send(HostEvent::Lost);
    }
    fn gave_up(&self, why: &str) {
        self.send(HostEvent::Down(why.into()));
    }
    fn step_down(&self) {
        self.send(HostEvent::StepDown);
    }
    fn resize_ack(&self, pane: HostPaneId, switch: i64, at: u64) {
        self.send(HostEvent::ResizeAck { pane, switch, at });
    }
    fn log(&self, tag: &str, detail: &str) {
        self.core.log(tag, detail);
    }
}

/// 호스트에 붙는다(없으면 띄운다). 기동 스레드에서 돈다 — 몇 초가 걸릴 수 있다.
pub fn connect(core: &CoreHandle, p: &Published) {
    if !enabled() {
        return;
    }
    let clients = Arc::<AtomicUsize>::default();
    let events = Arc::new(Events { core: core.clone(), clients: clients.clone() });
    let budget = manager::connect_budget(std::env::var("PYTMUX_PTY_HOST_BUDGET").ok().as_deref());
    let made = std::env::current_exe().map_err(|e| e.to_string()).and_then(|exe| {
        let launch = manager::launch_argv(&exe, p.paths.spec.as_str());
        HostLink::open(HostPaths::new(&p.paths), launch, budget, events)
    });
    core.send(Event::Host(match made {
        Ok((link, listing)) => HostEvent::Up { link, listing, clients },
        Err(why) => {
            core.log("ptyhost_connect", &why);
            HostEvent::Down(why)
        }
    }));
}

impl Core {
    pub(super) fn on_host(&mut self, e: HostEvent) {
        let hub = &mut self.hub;
        match e {
            HostEvent::Up { link, listing, clients } => {
                hub.reserve_ids(PaneId::from(next_pane_id(&listing)) - 1);
                hub.host = HostSide { link: Some(link), fail: String::new(), clients };
            }
            HostEvent::Down(why) => {
                hub.host.link = None;
                hub.host.fail = why;
            }
            // 기다리던 답은 안 온다.
            HostEvent::Lost => {
                hub.restore_host_lost();
                hub.panes.values_mut().for_each(|p| p.switch = None);
            }
            HostEvent::StepDown => hub.stop(Stop::Preserve),
            HostEvent::ResizeAck { pane, switch, at } => hub.on_resize_ack(pane, switch, at),
        }
    }
}

impl Hub {
    /// 크기를 되돌린 자리를 호스트가 출력 흐름에서 짚어 줬다. 그 뒤의 출력이 새 크기로 그린 것이다.
    fn on_resize_ack(&mut self, pane: HostPaneId, switch: i64, at: u64) {
        for p in self.panes.values_mut() {
            if let Some(s) = p.switch.as_mut().filter(|s| i64::try_from(s.id) == Ok(switch))
                && p.io.shell().and_then(|s| s.host_pane()) == Some(pane)
            {
                s.armed = Some(at);
            }
        }
    }
}
