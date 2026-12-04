//! The running session window answers the server's private focus handshake.

use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use proto::command::{Command, Outgoing};
use proto::endpoint::{Endpoint, parse};
use proto::{SessionState, Status};
use serde_json::Value;
use warpui::WindowId;
use warpui_core::windowing::state::WindowManager;

const GUI_COMMAND: &str = "__pytmux_issue_focus_v1";
const GUI_FIELD: &str = "_issue_focus_v1";
const FOREGROUND_WAIT: Duration = Duration::from_millis(450);

pub(crate) fn local_endpoint(spec: &str) -> bool {
    match parse(spec) {
        Endpoint::Unix { .. } => true,
        Endpoint::Tcp { host, .. } => {
            host.eq_ignore_ascii_case("localhost")
                || host
                    .parse::<std::net::IpAddr>()
                    .is_ok_and(|ip| ip.to_canonical().is_loopback())
        }
    }
}

#[derive(Debug)]
struct Selection {
    boot: String,
    session: String,
    wid: i64,
    pane: i64,
}

impl Selection {
    fn matches(&self, state: &SessionState) -> bool {
        let tabs = state.tabs();
        tabs.boot_id.as_deref() == Some(self.boot.as_str())
            && tabs.session == self.session
            && tabs.active_pane == Some(self.pane)
            && tabs
                .active()
                .is_some_and(|tab| !tab.remote && tab.wid == Some(self.wid))
            && state.layout().is_some_and(|layout| {
                layout.active == self.pane
                    && layout.popup.is_none()
                    && layout.panes.iter().any(|pane| pane.id == self.pane)
            })
    }
}

#[derive(Debug)]
struct Message {
    id: String,
    deadline: u64,
    selection: Option<Selection>,
}

impl Message {
    fn parse(value: &Value) -> Option<Self> {
        let id = value.get("id")?.as_str()?;
        if id.len() != 32 || !id.bytes().all(|byte| byte.is_ascii_hexdigit()) {
            return None;
        }
        let selection = match value.get("phase")?.as_str()? {
            "offer" => None,
            "activate" => Some(Selection {
                boot: value.get("boot")?.as_str()?.to_owned(),
                session: value.get("session")?.as_str()?.to_owned(),
                wid: value.get("wid")?.as_i64()?,
                pane: value.get("pane")?.as_i64()?,
            }),
            _ => return None,
        };
        Some(Self {
            id: id.to_owned(),
            deadline: value.get("deadline")?.as_u64()?,
            selection,
        })
    }

    fn expired(&self) -> bool {
        SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map_or(true, |now| now.as_millis() >= u128::from(self.deadline))
    }
}

fn command(args: Vec<String>) -> Outgoing {
    Outgoing::Command(Command::PluginCmd {
        name: GUI_COMMAND.into(),
        args,
    })
}

#[derive(Default)]
pub(crate) struct GuiFocus {
    registered: bool,
    ready: Option<(String, u64)>,
    incoming: Option<Message>,
    activating: Option<(Message, Instant)>,
}

impl GuiFocus {
    /// Returns true for private frames that must stay out of the session model.
    pub(crate) fn observe(&mut self, status: &Status, pending: &mut Vec<Outgoing>) -> bool {
        // A federated status is merged into a normal session snapshot. Only
        // standalone control frames belong to this connection's handshake.
        if status.fields.len() == 1
            && let Some(value) = status.fields.get(GUI_FIELD)
        {
            if self.registered {
                self.incoming = Message::parse(value);
            }
            return true;
        }
        if !self.registered && status.fields.get(GUI_COMMAND).and_then(Value::as_bool) == Some(true)
        {
            pending.push(command(vec!["register".into()]));
            self.registered = true;
        }
        false
    }

    pub(crate) fn tick(
        &mut self,
        state: &SessionState,
        windows: &WindowManager,
        window: WindowId,
        pending: &mut Vec<Outgoing>,
    ) {
        self.advance(
            state,
            pending,
            || windows.platform_window(window).is_some(),
            || raise(windows, window),
            || foreground(windows, window),
        );
    }

    pub(crate) fn advance(
        &mut self,
        state: &SessionState,
        pending: &mut Vec<Outgoing>,
        window_exists: impl FnOnce() -> bool,
        raise: impl FnOnce(),
        foreground: impl FnOnce() -> bool,
    ) {
        if let Some(message) = self.incoming.take().filter(|message| !message.expired()) {
            if let Some(selection) = message.selection.as_ref() {
                let matches_offer = self.ready.as_ref().is_some_and(|(id, deadline)| {
                    *id == message.id && *deadline == message.deadline
                });
                if matches_offer {
                    self.ready = None;
                    if selection.matches(state) && window_exists() {
                        raise();
                        self.activating = Some((message, Instant::now() + FOREGROUND_WAIT));
                    } else {
                        pending.push(command(vec![message.id, "ended".into()]));
                    }
                }
            } else if self.activating.is_none() && window_exists() {
                self.ready = Some((message.id.clone(), message.deadline));
                pending.push(command(vec![message.id, "ready".into()]));
            } else {
                pending.push(command(vec![message.id, "busy".into()]));
            }
        }
        if let Some((message, until)) = self.activating.take() {
            let matches = message
                .selection
                .as_ref()
                .is_some_and(|selection| selection.matches(state));
            let result = if !matches {
                "ended"
            } else if foreground() {
                "focused"
            } else if Instant::now() >= until || message.expired() {
                "foreground_denied"
            } else {
                self.activating = Some((message, until));
                return;
            };
            pending.push(command(vec![message.id, result.into()]));
        }
    }
}

#[cfg(windows)]
fn hwnd(windows: &WindowManager, window: WindowId) -> Option<windows::Win32::Foundation::HWND> {
    let window = windows.platform_window(window)?;
    let raw = warpui::windowing::winit::windows::native_hwnd(&*window)?;
    Some(windows::Win32::Foundation::HWND(
        raw as *mut core::ffi::c_void,
    ))
}

#[cfg(windows)]
fn raise(windows: &WindowManager, window: WindowId) {
    use windows::Win32::UI::WindowsAndMessaging::{
        IsIconic, SW_RESTORE, SetForegroundWindow, ShowWindow,
    };
    if let Some(hwnd) = hwnd(windows, window) {
        // SAFETY: This is the named window's HWND, looked up on the UI thread.
        unsafe {
            if IsIconic(hwnd).as_bool() {
                let _ = ShowWindow(hwnd, SW_RESTORE);
            }
            let _ = SetForegroundWindow(hwnd);
        }
    }
}

#[cfg(windows)]
fn foreground(windows: &WindowManager, window: WindowId) -> bool {
    use windows::Win32::UI::WindowsAndMessaging::{GetForegroundWindow, IsIconic};
    hwnd(windows, window).is_some_and(|hwnd| {
        // SAFETY: Query the OS for the actual foreground and minimized state.
        unsafe { GetForegroundWindow() == hwnd && !IsIconic(hwnd).as_bool() }
    })
}

#[cfg(not(windows))]
fn raise(windows: &WindowManager, window: WindowId) {
    windows.show_window_and_focus_app(window);
}

#[cfg(not(windows))]
fn foreground(windows: &WindowManager, window: WindowId) -> bool {
    windows.app_is_active() && windows.active_window() == Some(window)
}
