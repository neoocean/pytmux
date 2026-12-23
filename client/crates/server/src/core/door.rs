//! 연결 쪽: `ipc` 가 넘긴 연결을 받아 코어의 메시지로 바꾼다. 연결마다 제 스레드에서 돈다.

use std::sync::Arc;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::mpsc::{Receiver, SyncSender, sync_channel};
use std::time::Duration;

use serde_json::{Map, Value, json};

use super::special;
use super::state::{CoreHandle, Event, server_caps};
use crate::cmd::{ClientId, Stop};
use crate::ipc::handshake::cold_ready_reply;
use crate::ipc::{ClientReader, FirstFrame, HelloInfo, Incoming, PendingConn, Published, Secured, ServerCore};
use crate::pipeline::Lane;

/// 코어의 답을 기다리는 상한. 코어가 멎었을 때 연결 스레드가 쌓이지 않게 한다.
const REPLY_WAIT: Duration = Duration::from_secs(20);

pub struct Door {
    core: CoreHandle,
    next: AtomicU64,
}

impl Door {
    pub fn new(core: CoreHandle) -> Self {
        Self { core, next: AtomicU64::new(1) }
    }

    /// 코어에 묻고 그 답을 보낸 뒤 닫는다.
    fn ask(&self, conn: PendingConn, make: impl FnOnce(SyncSender<Value>) -> Event) {
        let (tx, rx): (_, Receiver<Value>) = sync_channel(1);
        self.core.send(make(tx));
        if let Ok(v) = rx.recv_timeout(REPLY_WAIT) {
            conn.reply_and_close(&v);
        }
    }

    fn attach(&self, info: HelloInfo, conn: PendingConn) {
        let local = conn.peer.local;
        let Ok((writer, reader)) = conn.admit(&server_caps()) else { return };
        let id = ClientId(self.next.fetch_add(1, Ordering::Relaxed));
        let lane = Arc::new(Lane::default());
        lane.enqueue();
        self.core.send(Event::Hello { id, info: Box::new(info), writer, lane: lane.clone() });
        self.read(id, reader, &lane, local);
        self.core.send(Event::Gone(id));
    }

    fn read(&self, id: ClientId, mut reader: ClientReader, lane: &Lane, local: bool) {
        while let Some(msg) = reader.next() {
            if !local && special::is_gui_command(&msg) {
                continue;
            }
            if msg.get("t").and_then(Value::as_str) == Some("input")
                && let Some(typed) = lane.try_input(&msg, self.core.now())
            {
                self.core.send(Event::Typed(id, typed));
                continue;
            }
            lane.enqueue();
            self.core.send(Event::Msg(id, msg));
        }
    }
}

impl ServerCore for Door {
    fn connect_host(&self, p: &Published) {
        super::hostmode::connect(&self.core, p);
    }

    fn on_secured(&self, s: &Secured) {
        if s.private_state {
            self.core.load_issue();
        }
    }

    fn restore(&self, p: &Published) {
        let (tx, rx) = sync_channel(1);
        self.core.send(Event::Start { published: Box::new(p.clone()), done: tx });
        let _ = rx.recv_timeout(REPLY_WAIT);
    }

    fn handle(&self, incoming: Incoming) {
        let Incoming { first, conn } = incoming;
        match first {
            FirstFrame::Hello(info) => self.attach(*info, conn),
            FirstFrame::List => self.ask(conn, Event::List),
            FirstFrame::Control { line } => {
                self.ask(conn, |reply| Event::Control { line, reply });
            }
            f @ (FirstFrame::KillServer { .. } | FirstFrame::ColdRestartStop) => {
                conn.reply_and_close(&json!({"t": "ok"}));
                let kill = matches!(f, FirstFrame::KillServer { evicting: false });
                self.core.send(Event::Stop(if kill { Stop::Kill } else { Stop::Preserve }));
            }
            FirstFrame::ColdRestartReady => {
                conn.reply_and_close(&cold_ready_reply());
            }
            // 모르는 요청이면 답 없이 닫는다.
            FirstFrame::Other { t, msg } => {
                if let Some(v) = special::answer(&self.core, &t, &msg, conn.peer) {
                    conn.reply_and_close(&v);
                }
            }
        }
    }

    fn reject_before_gate(
        &self,
        t: &str,
        msg: &Map<String, Value>,
        peer: crate::ipc::PeerInfo,
    ) -> Option<Value> {
        special::reject(&self.core, t, msg, peer)
    }

    fn log(&self, place: &str, detail: &str) {
        self.core.log(place, detail);
    }
}