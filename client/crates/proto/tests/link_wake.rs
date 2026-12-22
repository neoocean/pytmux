//! 읽기 스레드의 깨움(pytmux-782 S3) — **실 소켓**으로 가짜 서버가 한 줄을 보내면 깨움 훅이
//! 불리고, 그때 채널에는 이미 그 메시지가 있다(깬 쪽이 훑으면 빈손이 아니다).
//!
//! 훅은 프로세스에 한 자리라 이 파일은 따로 이진이다 — 다른 시험의 링크가 같은 훅을 부르면
//! 「누가 깨웠나」가 섞인다.
//!
//! 창이 여럿이면(pytmux-794 S3) 링크마다 **제 훅**을 건다 — 그 훅이 있는 링크는 프로세스 폴백을
//! 안 부르고 제 창만 깨운다(아래 `each_link_wakes_only_its_own_window`).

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

/// 서버가 한 프레임(메시지 셋)을 **한 번에** 쓰면 깨움은 한 번이고, 그때 채널에는 셋이 다 있다
/// (pytmux-1025). 메시지마다 깨우면 깬 쪽이 첫 메시지만 보고 반쪽 프레임을 그린다 — GUI 가
/// 그것을 피하려고 깨움마다 2 ms 를 기다렸다.
#[test]
fn one_write_of_several_messages_wakes_once_with_all_of_them_queued() {
    use std::io::Write;
    let scratch = Scratch::new("batch");
    let listener = scratch.listen();
    let link = ServerLink::from_connection(
        Connection::attach_to_endpoint(&scratch.endpoint(), 80, 24).unwrap(),
    );
    let (mut sock, _) = listener.accept().unwrap();
    let _hello = read_frame(&mut BufReader::new(sock.try_clone().unwrap()), HANDSHAKE_MAX_FRAME)
        .unwrap();
    let (woke_tx, woke_rx) = channel::<()>();
    link.set_wake_hook(Some(Arc::new(move || {
        let _ = woke_tx.send(());
    })));

    let layout = serde_json::json!({"t":"layout","cols":80,"rows":24,
        "panes":[{"id":7,"x":0,"y":0,"w":80,"h":24}],"active":7});
    let mut wire = Vec::new();
    for _ in 0..3 {
        write_frame(&mut wire, &layout).unwrap();
    }
    sock.write_all(&wire).unwrap(); // 정본 `write_frames` 처럼 이어 붙여 한 번에 쓴다
    sock.flush().unwrap();

    woke_rx
        .recv_timeout(Duration::from_secs(5))
        .expect("서버 메시지가 왔는데 깨움이 없었다");
    assert_eq!(link.drain().len(), 3, "깨운 순간 묶음이 다 안 와 있었다 — 반쪽 프레임을 그린다");
    assert!(
        woke_rx.recv_timeout(Duration::from_millis(300)).is_err(),
        "한 묶음에 깨움이 여러 번이다 — 메시지마다 깨웠다"
    );
}

/// 실 소켓 둘 — 창 둘이 각자 제 링크에 제 깨움을 걸었다. 서버가 **A 에만** 보내면 A 만 깨고
/// B 는 조용하다(그 반대도). 종전처럼 프로세스 한 자리를 나눠 쥐면 신호 하나가 어느 창을 깨울지
/// 모른다 — 용량 1 채널을 둘이 쥐면 하나만 깨고 다른 창은 33ms 타이머로 밀린다.
#[test]
fn each_link_wakes_only_its_own_window() {
    let scratch = Scratch::new("two");
    let listener = scratch.listen();
    let connect = || {
        let link = ServerLink::from_connection(
            Connection::attach_to_endpoint(&scratch.endpoint(), 80, 24).unwrap(),
        );
        let (sock, _) = listener.accept().unwrap();
        let _hello =
            read_frame(&mut BufReader::new(sock.try_clone().unwrap()), HANDSHAKE_MAX_FRAME).unwrap();
        (link, sock)
    };
    let (link_a, sock_a) = connect();
    let (link_b, sock_b) = connect();
    let (woke_tx, woke_rx) = channel::<char>();
    for (link, name) in [(&link_a, 'A'), (&link_b, 'B')] {
        let tx = woke_tx.clone();
        link.set_wake_hook(Some(Arc::new(move || {
            let _ = tx.send(name);
        })));
    }
    let layout = serde_json::json!({"t":"layout","cols":80,"rows":24,
        "panes":[{"id":7,"x":0,"y":0,"w":80,"h":24}],"active":7});

    write_frame(&mut BufWriter::new(sock_a.try_clone().unwrap()), &layout).unwrap();
    assert_eq!(woke_rx.recv_timeout(Duration::from_secs(5)), Ok('A'), "A 의 메시지가 A 를 안 깨웠다");
    assert!(link_a.drain().len() >= 1);
    write_frame(&mut BufWriter::new(sock_b.try_clone().unwrap()), &layout).unwrap();
    assert_eq!(woke_rx.recv_timeout(Duration::from_secs(5)), Ok('B'), "B 의 메시지가 B 를 안 깨웠다");
    assert!(link_b.drain().len() >= 1);
    // 각 메시지는 **제 창 하나만** 깨웠다 — 남의 창을 깨운 신호가 줄에 남아 있으면 안 된다.
    assert!(
        woke_rx.recv_timeout(Duration::from_millis(300)).is_err(),
        "한 링크의 메시지가 남의 창까지 깨웠다"
    );
    // 훅을 비우지 않는다 — 비우면 링크가 닫히며 내는 `Ended` 깨움이 프로세스 폴백으로 새어 옆
    // 시험(`set_wake` 를 쓰는)의 「누가 깨웠나」 를 흐린다.
}
