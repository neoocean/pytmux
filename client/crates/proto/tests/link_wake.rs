//! 읽기 스레드의 깨움(pytmux-782 S3) — **실 소켓**으로 가짜 서버가 한 줄을 보내면 깨움 훅이
//! 불리고, 그때 채널에는 이미 그 메시지가 있다(깬 쪽이 훑으면 빈손이 아니다).
//!
//! 훅은 프로세스에 한 자리라 이 파일은 따로 이진이다 — 다른 시험의 링크가 같은 훅을 부르면
//! 「누가 깨웠나」가 섞인다.

use std::io::{BufReader, BufWriter};
use std::net::TcpListener;
use std::path::PathBuf;
use std::sync::Arc;
use std::sync::mpsc::channel;
use std::time::{Duration, Instant};

use proto::endpoint::Endpoint;
use proto::framing::{read_frame, write_frame};
use proto::link::set_wake;
use proto::message::HANDSHAKE_MAX_FRAME;
use proto::{Connection, ServerLink};

struct Scratch(PathBuf);

impl Scratch {
    fn new(name: &str) -> Self {
        let dir = std::env::temp_dir().join(format!("pytmux-wake-{name}-{}", std::process::id()));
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

#[test]
fn a_message_from_the_server_wakes_the_pump_and_is_already_queued() {
    let scratch = Scratch::new("msg");
    let listener = scratch.listen();
    let link = ServerLink::from_connection(
        Connection::attach_to_endpoint(&scratch.endpoint(), 80, 24).unwrap(),
    );
    let (sock, _) = listener.accept().unwrap();
    let _hello = read_frame(&mut BufReader::new(sock.try_clone().unwrap()), HANDSHAKE_MAX_FRAME)
        .unwrap();

    let link = Arc::new(std::sync::Mutex::new(link));
    let (woke_tx, woke_rx) = channel::<usize>();
    let seen = link.clone();
    set_wake(Some(Arc::new(move || {
        // 깨는 순간 채널에 무엇이 있나를 잰다 — 넣기 **전에** 깨우면 0 이다.
        let n = seen.lock().unwrap().drain().len();
        let _ = woke_tx.send(n);
    })));

    write_frame(
        &mut BufWriter::new(sock.try_clone().unwrap()),
        &serde_json::json!({"t":"layout","cols":80,"rows":24,
            "panes":[{"id":7,"x":0,"y":0,"w":80,"h":24}],"active":7}),
    )
    .unwrap();

    let started = Instant::now();
    let queued = woke_rx
        .recv_timeout(Duration::from_secs(5))
        .expect("서버 메시지가 왔는데 깨움 훅이 안 불렸다 — GUI 는 다음 33ms 타이머까지 모른다");
    assert!(queued >= 1, "깨운 순간 채널이 비어 있었다 — 넣기 전에 깨웠다");
    assert!(started.elapsed() < Duration::from_secs(2));

    // 끊김도 깨운다(감독자의 재접속이 한 박자 일찍 돈다).
    drop(sock);
    drop(listener);
    let deadline = Instant::now() + Duration::from_secs(5);
    let mut ended = false;
    while Instant::now() < deadline && !ended {
        if woke_rx.recv_timeout(Duration::from_millis(500)).is_ok() {
            ended = true;
        }
    }
    set_wake(None);
    assert!(ended, "연결이 끊겼는데 깨움이 없었다");
}
