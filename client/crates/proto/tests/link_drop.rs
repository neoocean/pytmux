//! 링크를 놓으면 연결도 닫힌다(pytmux-794 S2 · 다중 창) — **실 소켓**으로 가짜 서버 쪽에서
//! EOF 가 오는지를 잰다.
//!
//! 창을 여럿 띄우면 창 하나를 닫는 것이 곧 그 창의 링크를 놓는 것이다. 읽기 스레드가 같은
//! 소켓의 복제본을 쥐고 있어서, 링크가 놓일 때 스스로 닫지 않으면 서버는 닫힌 창을 **붙어 있는
//! 클라**로 계속 센다(`proto::link` 의 `impl Drop for ServerLink` 문서).

use std::io::{BufReader, Read};
use std::net::TcpListener;
use std::path::PathBuf;
use std::time::{Duration, Instant};

use proto::endpoint::Endpoint;
use proto::framing::read_frame;
use proto::message::HANDSHAKE_MAX_FRAME;
use proto::{Connection, ServerLink};

struct Scratch(PathBuf);

impl Scratch {
    fn new(name: &str) -> Self {
        let dir = std::env::temp_dir().join(format!("pytmux-linkdrop-{name}-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        std::fs::write(dir.join("default.token"), "s3cr3t\n").unwrap();
        Self(dir)
    }
    fn endpoint(&self) -> Endpoint {
        Endpoint::Tcp {
            host: "127.0.0.1".into(),
            port: 0,
            portfile: self.0.join("default.port"),
            token: self.0.join("default.token"),
        }
    }
    fn listen(&self) -> TcpListener {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let port = listener.local_addr().unwrap().port();
        std::fs::write(self.0.join("default.port"), format!("{port}\n")).unwrap();
        listener
    }
}

impl Drop for Scratch {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.0);
    }
}

/// 서버 쪽 소켓에서 `limit` 안에 EOF(0 바이트 읽힘)가 오나. 다른 바이트가 오면 버리고 계속 본다.
fn server_sees_eof(sock: &std::net::TcpStream, limit: Duration) -> bool {
    sock.set_read_timeout(Some(Duration::from_millis(200))).unwrap();
    let mut sock = sock.try_clone().unwrap();
    let deadline = Instant::now() + limit;
    let mut buf = [0u8; 256];
    while Instant::now() < deadline {
        match sock.read(&mut buf) {
            Ok(0) => return true,
            Ok(_) => continue,
            Err(e)
                if matches!(
                    e.kind(),
                    std::io::ErrorKind::WouldBlock | std::io::ErrorKind::TimedOut
                ) =>
            {
                continue;
            }
            // 끊김(RST)도 «연결이 닫혔다» 다.
            Err(_) => return true,
        }
    }
    false
}

/// 붙은 링크와 그 서버 쪽 소켓(hello 는 읽어 치웠다).
fn attached(scratch: &Scratch) -> (ServerLink, std::net::TcpStream, TcpListener) {
    let listener = scratch.listen();
    let link = ServerLink::from_connection(
        Connection::attach_to_endpoint(&scratch.endpoint(), 80, 24).unwrap(),
    );
    let (sock, _) = listener.accept().unwrap();
    let _hello = read_frame(&mut BufReader::new(sock.try_clone().unwrap()), HANDSHAKE_MAX_FRAME)
        .unwrap();
    (link, sock, listener)
}

#[test]
fn dropping_the_link_closes_the_connection_for_the_server() {
    let scratch = Scratch::new("drop");
    let (link, sock, _listener) = attached(&scratch);
    // 대조군: 링크가 살아 있는 동안에는 서버가 EOF 를 못 본다(시험이 아무 일 없이도 초록이 되는
    // 것을 막는다 — 서버가 조용하면 읽기는 시간만 넘긴다).
    assert!(
        !server_sees_eof(&sock, Duration::from_millis(600)),
        "링크가 살아 있는데 서버가 EOF 를 봤다 — 이 시험의 전제가 틀렸다"
    );
    drop(link);
    assert!(
        server_sees_eof(&sock, Duration::from_secs(5)),
        "링크를 놓았는데 서버는 이 연결을 여전히 붙어 있는 클라로 본다 — 닫힌 창이 유령 클라로 남는다"
    );
}

#[test]
fn closing_explicitly_and_then_dropping_is_harmless() {
    // 재접속이 옛 링크를 갈아 끼울 때 그 소켓은 이미 끊겨 있다 — 두 번 닫아도 패닉 없이 지나야
    // 한다(`supervise` 의 `*link = fresh`).
    let scratch = Scratch::new("twice");
    let (mut link, sock, _listener) = attached(&scratch);
    link.close();
    assert!(server_sees_eof(&sock, Duration::from_secs(5)));
    drop(link);
}

#[test]
fn a_detached_record_link_drops_without_a_socket() {
    // 기록판(시험용 · 소켓 없음)은 놓아도 아무 일 없다 — 뷰 오라클 수천 건이 이 길을 지난다.
    let (link, _tx, sent) = ServerLink::detached("rec");
    drop(link);
    assert!(sent.lock().unwrap().is_empty());
}
