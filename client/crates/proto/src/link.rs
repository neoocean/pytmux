//! 서버 연결을 별도 스레드로 돌리고 메시지를 채널로 넘긴다.
//!
//! # 왜 스레드인가
//!
//! TUI 런타임의 이벤트 루프는 크로스텀 입력을 250ms 타임아웃으로 폴링한다. 그 루프
//! 안에서 소켓을 블로킹 읽기 하면 입력이 그만큼 늦고, 반대로 소켓을 논블로킹으로 돌리면
//! 바쁜 대기가 된다. 읽기를 스레드로 빼면 둘 다 피할 수 있다 — 소켓은 마음껏 블로킹하고,
//! 루프는 채널을 즉시(`try_recv`) 훑는다.
//!
//! # 왜 명령은 같은 스레드에서 보내지 않나
//!
//! 명령 송신은 뷰가 하는 일이라 메인 쪽에 있어야 한다. 그래서 쓰기 절반만 메인이 들고
//! 있고(`CommandSink`), 읽기 절반은 스레드가 가져간다. `UnixStream` 은 복제가 되므로
//! 한 연결의 양쪽을 이렇게 나눠 쥘 수 있다.

use std::sync::mpsc::{Receiver, TryRecvError, channel};
use std::thread;

use base::i18n::t;

use crate::client::CommandSink;
use crate::command::Outgoing;
use crate::message::ServerMessage;
use crate::{AttachError, Connection};

/// 깨움 훅의 모양 — 읽기 스레드에서 불린다(그래서 `Send + Sync`).
pub type Wake = std::sync::Arc<dyn Fn() + Send + Sync>;

/// 읽기 스레드가 무언가를 채널에 넣은 **직후** 부르는 깨움(pytmux-782 S3).
///
/// GUI 는 33ms 타이머로만 채널을 훑었다 — 입력 직후 서버가 바로 밀어도(S2) 그 프레임은
/// 다음 타이머까지 앉아 있었다(평균 16ms · 최악 33ms). 이 훅으로 앱의 이벤트 루프를 깨운다.
///
/// 이것은 **프로세스 한 자리의 폴백**이다. 링크가 제 훅([`ServerLink::set_wake_hook`])을 가졌으면
/// 그쪽만 부르고 여기는 안 부른다 — 창이 여럿이면(pytmux-794 S3) 창마다 제 링크의 깨움을 받아야
/// 한다(한 자리를 나눠 쥐면 신호 하나가 **창 하나만** 깨우고 나머지는 33ms 타이머로 밀린다).
/// 제 훅이 없는 링크(퀵 창 · TUI · 시험)는 종전대로 이 자리를 본다.
/// 이미 세운 스레드도 다음 메시지부터 새 훅을 본다. `None` 이면 아무것도 안 부른다
/// (TUI·시험 — 타이머로 훑는 쪽은 그대로다).
///
/// ⛔ 훅은 **짧아야** 한다 — 읽기 스레드 위에서 메시지마다 불린다. 신호만 넣고(합치기는
/// 받는 쪽이 한다) 그리기를 여기서 하지 않는다.
pub fn set_wake(wake: Option<Wake>) {
    *WAKE.lock().unwrap_or_else(|e| e.into_inner()) = wake;
}

static WAKE: std::sync::Mutex<Option<Wake>> = std::sync::Mutex::new(None);

/// 링크 하나의 깨움 자리(pytmux-794 S3) — 읽기 스레드와 링크가 나눠 쥔다.
///
/// 링크 안에 두는 이유: 창이 여럿이면 **이 링크의 창**만 깨워야 한다. 재접속은 링크를 새로
/// 세우므로(`supervise` 의 `*link = fresh`) 감독자가 옛 링크의 훅을 새 링크로 옮긴다 —
/// 그래서 «재접속 뒤의 링크는 깨울 줄 모른다» 는 종전 걱정이 이 자리에서는 안 생긴다.
type WakeSlot = std::sync::Arc<std::sync::Mutex<Option<Wake>>>;

/// 읽기 스레드가 무언가를 넣은 뒤 부르는 것 — 링크의 훅이 있으면 그것만, 없으면 프로세스 폴백.
fn wake(slot: &WakeSlot) {
    let own = slot.lock().unwrap_or_else(|e| e.into_inner()).clone();
    let hook = own.or_else(|| WAKE.lock().unwrap_or_else(|e| e.into_inner()).clone());
    if let Some(hook) = hook {
        hook();
    }
}

/// 메시지 하나를 넣은 뒤 지금 깨우나 — 읽어 온 바이트가 더 없을 때만(pytmux-1025).
fn wake_after(more_buffered: bool) -> bool {
    !more_buffered
}

/// 읽기 스레드가 부르는 그 깨움을 **밖에서** 한 번 부르는 손잡이([`ServerLink::waker`]).
///
/// 소켓 없는 기록판(`detached`)에는 읽기 스레드가 없다 — 창 둘을 한 프로세스에 세운 시험이
/// «이 링크에 메시지가 왔다» 를 이 손잡이로 흉내 낸다. 같은 [`wake`] 를 지나므로 시험이 지나는
/// 길과 읽기 스레드가 지나는 길이 같다.
#[derive(Clone)]
pub struct Waker(WakeSlot);

impl Waker {
    /// 읽기 스레드가 메시지를 넣은 직후와 똑같이 깨운다.
    pub fn wake(&self) {
        wake(&self.0);
    }
}

/// 읽기 스레드가 보내는 것.
#[derive(Debug)]
pub enum LinkEvent {
    Message(Box<ServerMessage>),
    /// 연결이 끝났다. 사유를 함께 준다.
    Ended(String),
}

/// [`ServerLink::detached`] 가 보낸 것을 쌓아 두는 자리.
pub type Sent = std::sync::Arc<std::sync::Mutex<Vec<Outgoing>>>;

/// 서버와의 연결. 읽기는 스레드가, 쓰기는 이쪽이 담당한다.
pub struct ServerLink {
    events: Receiver<LinkEvent>,
    socket: String,
    /// 다시 붙을 때 쓸 이름(포트 미확정 — `Connection::origin`). `socket` 은 확정 포트가
    /// 박힌 진단용 이름이라 그걸로 다시 붙으면 새 포트를 못 따라간다(pytmux-585).
    origin: String,
    /// 소켓 대신 **기록**하는 자리([`ServerLink::detached`]). 평소에는 `None`.
    record: Option<Sent>,
    /// 명령을 보내는 쪽. 연결이 없는 테스트에서는 `None`.
    sink: Option<CommandSink>,
    /// **아직 안 보낸** hello 의 토큰(pytmux-639 G6 · [`ServerLink::connect_to`]). `Some` 이면
    /// 연결만 됐고 서버는 아직 이 클라를 모른다 — [`ServerLink::send_hello`] 가 비운다.
    hello: Option<Option<String>>,
    auth_token: Option<String>,
    /// 이 링크의 깨움(pytmux-794 S3) — 읽기 스레드와 나눠 쥔다. 비어 있으면 프로세스 폴백.
    wake: WakeSlot,
}

impl ServerLink {
    /// 서버를 찾아 **연결만** 한다 — hello 는 [`ServerLink::send_hello`] 로 나중에 보낸다.
    ///
    /// # 왜 미루나 (pytmux-639 G6)
    ///
    /// 정본은 앱이 선 뒤(`on_mount`) **실제 격자 크기**와 모호폭으로 hello 를 보낸다. GUI 는
    /// 창과 글꼴이 서야 격자를 안다. 그렇다고 연결까지 창 뒤로 미루면 기동 실패(서버 없음 ·
    /// 토큰 · 남의 소켓)가 콘솔이 아니라 창 안에서 나야 한다 — 그래서 **연결은 지금, hello 만
    /// 나중**이다. 서버는 hello 를 받기 전에는 이 연결에 아무것도 안 보내고 격자도 안 바꾼다.
    pub fn connect() -> Result<Self, AttachError> {
        Self::connect_endpoint(&Connection::find()?)
    }

    /// **지정된** 엔드포인트에 연결만 한다([`ServerLink::connect`] 와 같은 뜻).
    pub fn connect_to(spec: &str) -> Result<Self, AttachError> {
        Self::connect_endpoint(&crate::endpoint::parse(spec))
    }

    fn connect_endpoint(endpoint: &crate::endpoint::Endpoint) -> Result<Self, AttachError> {
        let (conn, token) = Connection::connect_endpoint(endpoint)?;
        let mut link = Self::from_connection(conn);
        link.hello = Some(token);
        Ok(link)
    }

    /// 아직 hello 를 안 보냈나.
    pub fn hello_pending(&self) -> bool {
        self.hello.is_some()
    }

    /// 미룬 hello 를 보낸다(한 번만 — 이미 보냈으면 아무 일 없다).
    ///
    /// `cell` = 셀 하나의 장치 픽셀 크기(pytmux-793 S2) — 잰 적이 없으면 `None`(칸 없음).
    pub fn send_hello(
        &mut self,
        cols: u16,
        rows: u16,
        ambig_wide: bool,
        cell: Option<(u16, u16)>,
    ) -> Result<(), String> {
        let Some(token) = self.hello.take() else {
            return Ok(());
        };
        let hello = crate::message::Hello::new(cols, rows)
            .with_token(token)
            .with_ambig_wide(ambig_wide)
            .with_cell(cell);
        self.send(&Outgoing::Hello(hello))
    }

    /// 소켓 없는 기록판인데 **hello 를 미룬 것처럼** 선다(시험 — 뷰가 언제 무엇으로 hello 를
    /// 보내나를 기록판으로 본다).
    pub fn detached_awaiting_hello(socket: &str) -> (Self, std::sync::mpsc::Sender<LinkEvent>, Sent) {
        let (mut link, tx, sent) = Self::detached(socket);
        link.hello = Some(None);
        (link, tx, sent)
    }

    /// 서버를 찾아 붙고 읽기 스레드를 띄운다.
    pub fn attach(cols: u16, rows: u16) -> Result<Self, AttachError> {
        let conn = Connection::attach(cols, rows)?;
        Ok(Self::from_connection(conn))
    }

    /// **지정된** 엔드포인트에 붙는다. 경로면 unix 소켓, `tcp:host:port` 면 루프백 TCP.
    ///
    /// 런처(`pytmux --native`)가 이미 고른 서버를 그대로 넘길 때 쓴다 — 여기서 다시
    /// 찾으면 사용자가 지목한 것과 다른 서버에 붙을 수 있다.
    pub fn attach_to(spec: &str, cols: u16, rows: u16) -> Result<Self, AttachError> {
        let conn = Connection::attach_to(std::path::Path::new(spec), cols, rows)?;
        Ok(Self::from_connection(conn))
    }

    /// 이미 붙은 연결로 링크를 세운다(읽기 스레드를 띄운다). 시험의 접속자가 상태 디렉터리
    /// 밖의 엔드포인트로 붙을 때 쓴다(`tests/lifecycle_link.rs`).
    pub fn from_connection(mut conn: Connection) -> Self {
        let auth_token = conn.auth_token.take();
        let socket = conn.socket();
        let origin = conn.origin().to_owned();
        // 쓰기 절반을 먼저 떼어 낸다 — 아래에서 conn 을 스레드로 넘기기 때문이다.
        let sink = conn.split_sink().ok();
        let (tx, events) = channel();
        let wake_slot = WakeSlot::default();
        let slot = wake_slot.clone();
        thread::spawn(move || {
            // 넣었지만 아직 안 깨운 메시지가 있나(pytmux-1025).
            let mut unwoken = false;
            loop {
                match conn.next_message() {
                    // 타임아웃(= 아직 없다). 서버는 사용자가 가만히 있으면 조용하다.
                    Ok(None) => {
                        if std::mem::take(&mut unwoken) {
                            wake(&slot); // 묶음의 나머지가 안 왔다 — 넣은 것은 보이게 한다
                        }
                    }
                    Ok(Some(msg)) => {
                        if tx.send(LinkEvent::Message(Box::new(msg))).is_err() {
                            break; // 메인이 끝났다
                        }
                        // 넣은 **뒤에** 깨운다 — 깬 쪽이 훑으면 이미 있다. 그리고 **묶음의
                        // 끝에서만** 깨운다(pytmux-1025): 서버는 한 프레임의 메시지를 한 번에
                        // 쓰므로, 읽어 온 바이트가 남아 있으면 같은 프레임의 다음 메시지다.
                        // 메시지마다 깨우면 깬 쪽이 반쪽 프레임을 그리지 않으려고 기다려야
                        // 한다(종전 GUI 의 2 ms).
                        if wake_after(conn.has_buffered()) {
                            unwoken = false;
                            wake(&slot);
                        } else {
                            unwoken = true;
                        }
                    }
                    Err(e) => {
                        // ⚠ 로그는 **뷰가 남긴다**(pytmux-171 · `handle_ended`). 이
                        //   크레이트는 프로토콜이라 `log` 의존이 없고, 진단을 어디에
                        //   남길지는 앱의 정책이다.
                        let _ = tx.send(LinkEvent::Ended(e.to_string()));
                        wake(&slot); // 끊김도 곧장 보이게(감독자의 재접속이 한 박자 일찍 돈다)
                        break;
                    }
                }
            }
        });
        Self {
            events,
            socket,
            origin,
            sink,
            record: None,
            hello: None,
            auth_token,
            wake: wake_slot,
        }
    }

    /// **소켓 없이** 만든 링크 — 보낸 것을 기록만 하고, 받을 것은 테스트가 밀어 넣는다.
    ///
    /// # 왜 프로덕션 코드에 있나
    ///
    /// 뷰를 통째로 세워 키를 먹이는 오라클을 위해서다. 그런 오라클이 없으면 **뷰 배선이
    /// 통째로 빠져도 아무 테스트가 안 운다** — 이 저장소가 실제로 그 자리에 두 번 섰다
    /// (GUI `pump()` 누락, 2026-07-29 G8p). 링크를 흉내 내는 대신 **진짜 링크를 소켓 없이**
    /// 만들면 `send`·`drain` 이 평소 경로 그대로 돌아, 테스트가 지나는 길과 사용자가
    /// 지나는 길이 같아진다.
    ///
    /// 돌려주는 셋: 링크 · 받을 것을 밀어 넣는 쪽 · 보낸 것이 쌓이는 자리.
    pub fn detached(socket: &str) -> (Self, std::sync::mpsc::Sender<LinkEvent>, Sent) {
        let (tx, events) = channel();
        let record: Sent = Default::default();
        (
            Self {
                events,
                socket: socket.to_owned(),
                origin: socket.to_owned(),
                sink: None,
                record: Some(record.clone()),
                hello: None,
                auth_token: None,
                wake: WakeSlot::default(),
            },
            tx,
            record,
        )
    }

    /// 서버로 하나를 보낸다. 실패하면 사유를 돌려준다(연결이 끊긴 경우 등).
    ///
    /// 종류(명령·입력·스크롤)는 [`Outgoing`] 이 안다. 여기서 갈라 부르면 이벤트 루프가
    /// 종류별로 큐를 비우게 되고, 그 순간 사용자가 한 순서가 뒤집힌다.
    ///
    /// 보낸 뒤 화면을 직접 고치지 않는다 — 서버가 갱신을 보내 준다.
    pub fn send(&mut self, item: &Outgoing) -> Result<(), String> {
        // 기록판(`detached`)은 **성공한다** — 실패로 두면 뷰가 `ended` 를 세워, 오라클이
        // 보려던 배선이 첫 항목에서 끊긴다.
        if let Some(record) = self.record.as_ref() {
            record.lock().map_err(|_| t("기록판이 망가졌습니다").to_owned())?.push(item.clone());
            return Ok(());
        }
        match self.sink.as_mut() {
            Some(sink) => sink.send_outgoing(item).map_err(|e| e.to_string()),
            None => Err(t("보낼 연결이 없습니다").into()),
        }
    }

    pub fn restart_cold_token(&self) -> Option<&str> {
        self.auth_token.as_deref()
    }

    /// Model an authenticated connection in a socket-free GUI test.
    #[doc(hidden)]
    pub fn detached_authenticated(
        socket: &str,
        token: &str,
    ) -> (Self, std::sync::mpsc::Sender<LinkEvent>, Sent) {
        let (mut link, tx, sent) = Self::detached(socket);
        link.auth_token = Some(token.to_owned());
        (link, tx, sent)
    }

    pub fn socket(&self) -> &str {
        &self.socket
    }

    /// 다시 붙을 때 쓸 이름(포트 미확정). [`ServerLink`] 의 `origin` 칸 문서.
    pub fn origin(&self) -> &str {
        &self.origin
    }

    /// 이 링크만의 깨움을 건다(pytmux-794 S3) — 읽기 스레드가 메시지를 넣을 때마다 부른다.
    ///
    /// 걸면 프로세스 폴백([`set_wake`])은 이 링크에서 안 불린다. 창마다 제 링크에 제 채널을
    /// 걸어야 신호가 **그 창**에 간다. `None` 이면 다시 폴백을 본다.
    pub fn set_wake_hook(&self, hook: Option<Wake>) {
        *self.wake.lock().unwrap_or_else(|e| e.into_inner()) = hook;
    }

    /// 지금 걸린 이 링크만의 깨움 — 재접속이 새 링크로 옮길 때 쓴다(`supervise`).
    pub fn wake_hook(&self) -> Option<Wake> {
        self.wake.lock().unwrap_or_else(|e| e.into_inner()).clone()
    }

    /// 읽기 스레드와 **같은 깨움**을 밖에서 부르는 손잡이([`Waker`] 문서 — 시험용 손잡이다).
    pub fn waker(&self) -> Waker {
        Waker(self.wake.clone())
    }

    /// 소켓 없이 만든 기록판인가([`ServerLink::detached`]).
    pub fn is_detached(&self) -> bool {
        self.record.is_some()
    }

    /// 연결을 닫는다 — 읽기 스레드가 깨어나 `Ended` 를 보낸다. 기록판이면 아무 일 없다.
    pub fn close(&mut self) {
        if let Some(sink) = self.sink.as_mut() {
            sink.shutdown();
        }
    }

    /// 지금까지 도착한 것을 전부 꺼낸다. **기다리지 않는다**.
    ///
    /// 한 번에 몰아 꺼내는 이유: 서버가 한 프레임에 layout + 패널별 screen + status 를
    /// 연달아 보내므로, 하나씩 처리하고 매번 다시 그리면 **반쯤 그려진 화면**이 보인다.
    pub fn drain(&self) -> Vec<LinkEvent> {
        let mut out = Vec::new();
        loop {
            match self.events.try_recv() {
                Ok(event) => out.push(event),
                Err(TryRecvError::Empty) => break,
                Err(TryRecvError::Disconnected) => {
                    // 스레드가 Ended 를 못 보내고 죽은 경우(패닉 등)의 백스톱.
                    if !out
                        .iter()
                        .any(|e| matches!(e, LinkEvent::Ended(_)))
                    {
                        out.push(LinkEvent::Ended(t("읽기 스레드가 끝났습니다").into()));
                    }
                    break;
                }
            }
        }
        out
    }
}

/// 링크를 놓으면 **연결도 닫는다**(pytmux-794 S2 · 다중 창).
///
/// # 왜 필요한가 — 창 하나를 닫으면 그 접속이 유령으로 남았다
///
/// 읽기 스레드는 같은 소켓의 **복제본**을 쥐고 `read` 에 걸려 있다. 링크(쓰기 절반)만 드롭하면
/// 소켓은 그 복제본 때문에 열린 채로 남고, 스레드는 서버가 무언가를 보내 `send` 가 실패할 때까지
/// 안 끝난다. 서버는 그동안 이 연결을 **붙어 있는 클라**로 센다 — 닫힌 창의 격자 크기가
/// `window-size` 투표(공유 격자)에 계속 남는다.
///
/// 창이 프로세스에 하나이던 동안은 그 끝이 곧 `process::exit` 라 드러나지 않았다. 창을 여럿
/// 띄우면 창 하나를 닫는 것이 곧 그 창의 `SessionView`(그리고 이 링크)를 놓는 것이라, 여기서
/// 닫지 않으면 «창은 닫혔는데 서버에는 클라가 남는다» 가 된다(시험 `tests/link_drop.rs`).
///
/// 재접속이 새 링크로 갈아 끼울 때(`supervise` 의 `*link = fresh`)도 옛 링크가 여기를 지난다 —
/// 그 소켓은 이미 끊긴 것이라 한 번 더 닫아도 아무 일 없다. 기록판(`detached`)은 소켓이 없다.
impl Drop for ServerLink {
    fn drop(&mut self) {
        self.close();
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::mpsc::channel;

    /// `drain` 의 계약만 따로 본다(실 소켓 없이).
    fn link_with(events: Vec<LinkEvent>) -> ServerLink {
        let (tx, rx) = channel();
        for e in events {
            tx.send(e).unwrap();
        }
        drop(tx); // 송신측 종료 = 스레드가 끝난 상태
        ServerLink {
            events: rx,
            socket: "test".into(),
            origin: "test".into(),
            sink: None,
            record: None,
            hello: None,
            auth_token: None,
            wake: WakeSlot::default(),
        }
    }

    #[test]
    fn a_deferred_hello_goes_out_once_with_the_size_it_was_given() {
        let (mut link, _tx, sent) = ServerLink::detached_awaiting_hello("test");
        assert!(link.hello_pending());
        link.send_hello(132, 41, true, Some((15, 30))).unwrap();
        link.send_hello(80, 24, false, None).unwrap(); // 두 번째는 아무 일 없다
        assert!(!link.hello_pending());
        let sent = sent.lock().unwrap();
        assert_eq!(sent.len(), 1, "{sent:?}");
        let Outgoing::Hello(hello) = &sent[0] else { panic!("{sent:?}") };
        assert_eq!((hello.cols, hello.rows, hello.ambig), (132, 41, Some("wide")));
        // 셀 픽셀 크기도 그 hello 에 실린다(pytmux-793 S2) — 서버가 첫 배치부터 그 값으로 셈한다.
        assert_eq!((hello.cw, hello.ch), (Some(15), Some(30)));
    }

    #[test]
    fn sending_without_a_connection_reports_instead_of_panicking() {
        let mut link = link_with(Vec::new());
        let item = Outgoing::Command(crate::command::Command::NextWindow);
        assert!(link.send(&item).is_err());
    }

    #[test]
    fn drain_takes_everything_that_arrived_at_once() {
        // 한 프레임의 여러 메시지를 몰아 꺼내야 반쯤 그려진 화면을 피한다.
        let link = link_with(vec![
            LinkEvent::Message(Box::new(ServerMessage::Pong { ts: None })),
            LinkEvent::Message(Box::new(ServerMessage::Pong { ts: None })),
        ]);
        let drained = link.drain();
        // 송신측이 닫혔으므로 끝 신호가 하나 더 붙는다.
        assert!(drained.len() >= 2);
    }

    #[test]
    fn a_dead_reader_thread_is_reported_even_without_an_end_message() {
        // 스레드가 패닉으로 죽으면 Ended 를 못 보낸다. 그때도 화면이 조용히 멈추면 안 된다.
        let link = link_with(Vec::new());
        let drained = link.drain();
        assert!(
            drained
                .iter()
                .any(|e| matches!(e, LinkEvent::Ended(_))),
            "끊김이 보고되지 않았다"
        );
    }

    #[test]
    fn a_detached_link_records_instead_of_sending() {
        // 뷰 오라클이 딛는 바닥이다 — 여기서 `send` 가 실패하면 뷰가 `ended` 를 세워
        // 오라클이 보려던 배선이 첫 항목에서 끊긴다.
        let (mut link, tx, sent) = ServerLink::detached("test");
        let item = Outgoing::Command(crate::command::Command::NextWindow);
        assert!(link.send(&item).is_ok(), "기록판이 보내기를 거절했다");
        assert_eq!(sent.lock().unwrap().as_slice(), &[item]);
        // 받는 쪽도 평소 경로 그대로다.
        tx.send(LinkEvent::Message(Box::new(ServerMessage::Pong { ts: None }))).unwrap();
        assert_eq!(link.drain().len(), 1);
    }

    #[test]
    fn end_is_not_duplicated_when_the_thread_reported_it() {
        let link = link_with(vec![LinkEvent::Ended("서버가 닫았다".into())]);
        let ended = link
            .drain()
            .into_iter()
            .filter(|e| matches!(e, LinkEvent::Ended(_)))
            .count();
        assert_eq!(ended, 1, "끊김 보고가 중복됐다");
    }
}
