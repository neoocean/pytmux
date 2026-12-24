//! 어떤 소켓 위에서 말하는가.
//!
//! 서버와의 대화 내용은 OS 와 무관하지만 **전송은 다르다** — Unix 는 AF_UNIX 소켓,
//! Windows 는 루프백 TCP 다(`endpoint` 모듈 표 참조). 그 차이를 여기서 한 번 흡수하면
//! 위 계층(`client`)은 `Read`/`Write` 만 알면 된다.
//!
//! # 왜 열거형인가
//!
//! `Box<dyn Read + Write>` 로 감싸면 **읽기/쓰기 절반을 나눠 쥐는** 지금 구조가 깨진다
//! (읽기는 스레드, 쓰기는 뷰가 담당한다 — 각자 복제본이 필요하다). 열거형이면 복제도
//! 타임아웃 설정도 각 타입의 것을 그대로 쓸 수 있다.

use std::io::{self, Read, Write};
use std::net::{SocketAddr, TcpStream};
use std::time::Duration;

use base::i18n::t;

/// 루프백 TCP connect 타임아웃 상한.
///
/// **Windows 에서 필요하다**: 리스너 없는 루프백 포트로의 connect 가 POSIX 처럼 즉시
/// 거절되지 않는다 — 방화벽 stealth 가 SYN 을 조용히 버려 **타임아웃까지 통째로
/// 매달린다**(서버 쪽에서 GHA windows-latest 로 실측된 함정, `ipc.py` 주석). 죽은 서버가
/// 남긴 stale 포트파일이 있으면 그 대기를 매번 문다. 살아 있는 서버라면 커널이
/// 핸드셰이크를 즉시 끝내므로 짧게 잡아도 오탐이 없다.
pub const LOOPBACK_CONNECT_TIMEOUT: Duration = Duration::from_millis(500);

/// [`settle_connect`] 가 다시 물어보는 횟수의 상한. 실측으로는 첫 번에 맞는다 — 남는 것은 붙자마자
/// 상대가 끊은 연결뿐이고, 그런 연결은 어차피 못 쓴다.
#[cfg(windows)]
const SETTLE_TRIES: usize = 10;

/// 시한을 건 connect 가 막 돌려준 소켓을 **복제해도 되는 상태**로 만든다(pytmux-1058).
///
/// `connect_timeout` 은 비차단 connect + select 다. Windows 에서는 select 가 «붙었다» 고 한 뒤에도
/// Winsock 이 이 소켓을 잠깐 «붙는 중» 으로 적어 두고 있다. 그 틈에 `try_clone`(WSADuplicateSocket)
/// 하면 복제본이 그 기록을 베껴 가 **끝까지 «연결 안 됨»** 이다 — 읽기·쓰기는 되는데 `shutdown` 과
/// `peer_addr` 만 WSAENOTCONN(10057)으로 실패한다. 그 복제본에 `setsockopt`(읽기 시한)를 걸면 낡은
/// 기록이 소켓의 공유 기록을 덮어 **그 뒤에 뜬 복제본까지** 같아진다.
///
/// 그러면 [`Stream::shutdown`] 이 조용히 실패한다. 상대는 EOF 를 못 보고, 같은 소켓을 읽는 스레드도
/// 안 깨어난다. 실제로 pty-host 는 끊고 떠난 서버를 30초 동안 주인으로 알았고, 그 사이의 출력을
/// 모아 두지 않고 죽은 연결로 보냈다(재시작 뒤 화면에서 그만큼이 빈다).
///
/// 원본에 `getpeername` 을 부르면 Winsock 이 그 기록을 «연결됨» 으로 맞춘다(실측: 직후 복제본이
/// 나쁜 비율 1~13% → 3400 번 가운데 0 · `setsockopt`·`getsockname`·양보로는 안 맞는다). 맞았는지는
/// 복제본을 하나 떠서 확인한다. 끝내 안 맞아도 연결은 돌려준다 — 읽기와 쓰기는 된다.
#[cfg(windows)]
fn settle_connect(stream: &TcpStream) {
    for _ in 0..SETTLE_TRIES {
        let settled = stream.peer_addr().is_ok()
            && stream.try_clone().is_ok_and(|probe| probe.peer_addr().is_ok());
        if settled {
            return;
        }
        std::thread::sleep(Duration::from_millis(1));
    }
}

/// 서버와의 바이트 통로.
#[derive(Debug)]
pub enum Stream {
    #[cfg(unix)]
    Unix(std::os::unix::net::UnixStream),
    Tcp(TcpStream),
}

impl Stream {
    /// 루프백 TCP 로 붙는다.
    pub fn connect_tcp(host: &str, port: u16) -> io::Result<Self> {
        let addrs: Vec<SocketAddr> = std::net::ToSocketAddrs::to_socket_addrs(&(host, port))?
            .collect();
        let mut last = io::Error::new(io::ErrorKind::AddrNotAvailable, t("주소를 못 찾았습니다"));
        for addr in addrs {
            match TcpStream::connect_timeout(&addr, LOOPBACK_CONNECT_TIMEOUT) {
                Ok(stream) => {
                    // Nagle 을 끄지 않으면 작은 프레임(키 입력 하나)이 묶여 지연된다.
                    let _ = stream.set_nodelay(true);
                    #[cfg(windows)]
                    settle_connect(&stream);
                    return Ok(Stream::Tcp(stream));
                }
                Err(e) => last = e,
            }
        }
        Err(last)
    }

    /// AF_UNIX 소켓으로 붙는다. Windows 에는 이 경로가 없다.
    #[cfg(unix)]
    pub fn connect_unix(path: &std::path::Path) -> io::Result<Self> {
        std::os::unix::net::UnixStream::connect(path).map(Stream::Unix)
    }

    #[cfg(not(unix))]
    pub fn connect_unix(_path: &std::path::Path) -> io::Result<Self> {
        Err(io::Error::new(
            io::ErrorKind::Unsupported,
            t("이 OS 에는 AF_UNIX 경로가 없습니다 — 서버는 루프백 TCP 로 듣습니다"),
        ))
    }

    pub fn try_clone(&self) -> io::Result<Self> {
        match self {
            #[cfg(unix)]
            Stream::Unix(s) => s.try_clone().map(Stream::Unix),
            Stream::Tcp(s) => s.try_clone().map(Stream::Tcp),
        }
    }

    /// 읽기 타임아웃. 서버가 조용한 것은 정상이므로 위 계층은 이걸 "아직 없다"로 읽는다.
    pub fn set_read_timeout(&self, timeout: Option<Duration>) -> io::Result<()> {
        match self {
            #[cfg(unix)]
            Stream::Unix(s) => s.set_read_timeout(timeout),
            Stream::Tcp(s) => s.set_read_timeout(timeout),
        }
    }

    /// 쓰기 타임아웃(검수 pytmux-34 #6). 읽기와 달리 이것은 **끊김**이다 — 반쯤 쓴 프레임
    /// 뒤로는 스트림이 어긋나므로 위 계층은 연결을 접는다([`Self::shutdown`]).
    pub fn set_write_timeout(&self, timeout: Option<Duration>) -> io::Result<()> {
        match self {
            #[cfg(unix)]
            Stream::Unix(s) => s.set_write_timeout(timeout),
            Stream::Tcp(s) => s.set_write_timeout(timeout),
        }
    }

    pub fn write_timeout(&self) -> io::Result<Option<Duration>> {
        match self {
            #[cfg(unix)]
            Stream::Unix(s) => s.write_timeout(),
            Stream::Tcp(s) => s.write_timeout(),
        }
    }

    /// 양쪽을 닫는다 — 같은 소켓을 쥔 **읽기 스레드도** 깨어나 끝난다(복제본도 같은 소켓).
    pub fn shutdown(&self) -> io::Result<()> {
        match self {
            #[cfg(unix)]
            Stream::Unix(s) => s.shutdown(std::net::Shutdown::Both),
            Stream::Tcp(s) => s.shutdown(std::net::Shutdown::Both),
        }
    }
}

impl Read for Stream {
    fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        match self {
            #[cfg(unix)]
            Stream::Unix(s) => s.read(buf),
            Stream::Tcp(s) => s.read(buf),
        }
    }
}

impl Write for Stream {
    fn write(&mut self, buf: &[u8]) -> io::Result<usize> {
        match self {
            #[cfg(unix)]
            Stream::Unix(s) => s.write(buf),
            Stream::Tcp(s) => s.write(buf),
        }
    }

    fn flush(&mut self) -> io::Result<()> {
        match self {
            #[cfg(unix)]
            Stream::Unix(s) => s.flush(),
            Stream::Tcp(s) => s.flush(),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::net::TcpListener;

    #[test]
    fn tcp_round_trip_and_split() {
        // 읽기/쓰기 절반을 나눠 쥐는 구조가 TCP 에서도 성립하는지 — Windows 경로의
        // 핵심 가정이다.
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let port = listener.local_addr().unwrap().port();
        let server = std::thread::spawn(move || {
            let (mut sock, _) = listener.accept().unwrap();
            let mut buf = [0u8; 5];
            sock.read_exact(&mut buf).unwrap();
            sock.write_all(b"world").unwrap();
            buf
        });

        let mut client = Stream::connect_tcp("127.0.0.1", port).unwrap();
        let mut reader = client.try_clone().unwrap();
        client.write_all(b"hello").unwrap();
        client.flush().unwrap();
        let mut back = [0u8; 5];
        reader.read_exact(&mut back).unwrap();
        assert_eq!(&back, b"world");
        assert_eq!(&server.join().unwrap(), b"hello");
    }

    /// ☠ pytmux-1058: 붙자마자 뜬 복제본으로도 연결을 닫을 수 있어야 한다.
    ///
    /// Windows 에서 `connect_tcp` 직후의 복제본은 가끔(이 시험 한 바퀴에 여러 번) «연결 안 됨» 으로
    /// 굳고, 그 복제본에 읽기 시한을 걸면 그 뒤의 복제본도 같아진다. 그러면 `shutdown` 이 10057 로
    /// 실패하고 상대는 끊긴 것을 못 본다. 읽기 절반·쓰기 절반을 뜨는 순서는 `client::attach` 와
    /// pty-host 의 `manager::connect` 그대로다.
    #[test]
    fn a_clone_taken_right_after_connect_can_still_close_the_connection() {
        // 그 틈은 연결마다 1~13% 로 열린다(실측) — 이만큼 돌리면 고침이 빠졌을 때 안 걸릴 수가 없다.
        const ROUNDS: usize = 1000;
        const LIMIT: Duration = Duration::from_secs(20);
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let port = listener.local_addr().unwrap().port();
        // 상대: 받은 연결마다 EOF 까지 읽고, 봤는지를 알린다.
        let (seen_tx, seen_rx) = std::sync::mpsc::channel();
        std::thread::spawn(move || {
            for _ in 0..ROUNDS {
                let Ok((mut sock, _)) = listener.accept() else {
                    return;
                };
                let _ = sock.set_read_timeout(Some(LIMIT));
                let mut buf = [0u8; 16];
                let eof = loop {
                    match sock.read(&mut buf) {
                        Ok(0) => break true,
                        Ok(_) => {}
                        Err(_) => break false,
                    }
                };
                if seen_tx.send(eof).is_err() {
                    return;
                }
            }
        });
        // 복제본이 스스로를 «붙어 있다» 고 아는가. 모르는 복제본의 `shutdown` 이 실패한다.
        let connected = |half: &Stream| match half {
            Stream::Tcp(s) => s.peer_addr().is_ok(),
            #[cfg(unix)]
            Stream::Unix(_) => true,
        };
        for round in 0..ROUNDS {
            let stream = Stream::connect_tcp("127.0.0.1", port).unwrap();
            let reader = stream.try_clone().unwrap(); // 붙자마자 — 읽기 절반
            reader.set_read_timeout(Some(LIMIT)).unwrap();
            let writer = stream.try_clone().unwrap(); // 그 뒤 — 쓰기 절반
            assert!(connected(&reader), "{round}번째 연결: 읽기 절반이 «연결 안 됨» 이다");
            assert!(connected(&writer), "{round}번째 연결: 쓰기 절반이 «연결 안 됨» 이다");
            let closer = if round % 2 == 0 { &reader } else { &writer };
            if let Err(e) = closer.shutdown() {
                panic!("{round}번째 연결: 복제본으로 못 닫았다 — {e}");
            }
            assert_eq!(
                seen_rx.recv_timeout(LIMIT),
                Ok(true),
                "{round}번째 연결: 닫았는데 상대가 끊긴 것을 못 봤다"
            );
        }
    }

    #[test]
    fn connecting_to_a_dead_port_fails_fast() {
        // 상한이 없으면 Windows 에서 여기서 매달린다. 시간까지 단언해 상한이 실제로
        // 걸리는지 본다(POSIX 에서는 즉시 거절이라 넉넉히 잡아도 무해하다).
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let port = listener.local_addr().unwrap().port();
        drop(listener); // 아무도 안 듣는 포트

        let start = std::time::Instant::now();
        let result = Stream::connect_tcp("127.0.0.1", port);
        assert!(result.is_err(), "죽은 포트에 붙었다고 한다");
        assert!(
            start.elapsed() < LOOPBACK_CONNECT_TIMEOUT * 3,
            "상한보다 오래 매달렸다: {:?}",
            start.elapsed()
        );
    }

    #[test]
    fn a_write_to_a_peer_that_never_reads_gives_up_instead_of_hanging() {
        // ☠ 검수 pytmux-34 #6: 쓰기 타임아웃이 없으면 서버 루프가 멈춘 동안의 큰 붙여넣기가
        //   송신 버퍼를 채우고 `write_all` 이 **UI 스레드를 무기한** 막는다. 읽지 않는
        //   상대에게 수 MiB 를 밀어 넣어 상한 안에 `Err` 로 돌아오는지 본다.
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let port = listener.local_addr().unwrap().port();
        let (park_tx, park_rx) = std::sync::mpsc::channel::<()>();
        let peer = std::thread::spawn(move || {
            // 받기만 하고 안 읽는다 — 시험이 끝날 때까지 소켓을 쥐고 있는다.
            let held = listener.accept().ok();
            let _ = park_rx.recv();
            drop(held);
        });
        let mut stream = Stream::connect_tcp("127.0.0.1", port).unwrap();
        stream.set_write_timeout(Some(Duration::from_millis(300))).unwrap();
        // 쓰기는 따로 돌린다 — 상한이 빠지면 시험이 **매달리지 않고 떨어지게**.
        let (done_tx, done_rx) = std::sync::mpsc::channel();
        std::thread::spawn(move || {
            let chunk = vec![b'x'; 1 << 20];
            // 커널 버퍼(수 MiB 까지 자동 조정될 수 있다)가 차기 전에는 쓰기가 성공한다 —
            // 그래서 넉넉히 민다.
            let mut result = Ok(());
            for _ in 0..256 {
                result = stream.write_all(&chunk);
                if result.is_err() {
                    break;
                }
            }
            let _ = done_tx.send(result.is_err());
        });
        let verdict = done_rx.recv_timeout(Duration::from_secs(20));
        let _ = park_tx.send(());
        let _ = peer.join();
        match verdict {
            Ok(errored) => assert!(errored, "읽지 않는 상대에게 256 MiB 를 다 썼다고 한다"),
            Err(_) => panic!("읽지 않는 상대에게 쓰다가 20초 넘게 매달렸다 — 쓰기 상한이 없다"),
        }
    }

    #[test]
    fn read_timeout_is_settable_on_both_transports() {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let port = listener.local_addr().unwrap().port();
        let _keep = std::thread::spawn(move || listener.accept().ok());
        let stream = Stream::connect_tcp("127.0.0.1", port).unwrap();
        assert!(stream.set_read_timeout(Some(Duration::from_millis(50))).is_ok());
    }
}
