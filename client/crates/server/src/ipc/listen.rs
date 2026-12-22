//! bind 와 accept — 정본 `ipc.start_server`.
//!
//! TCP 는 루프백에 붙어 실제 포트를 포트파일에 적는다. Unix 는 임시 이름에 bind 한 뒤 이름을 바꿔
//! 끼운다 — 「있나 보고 → 지우고 → bind」 사이에 남이 끼어들 틈이 없다.

use std::io;
use std::net::{SocketAddr, TcpListener, ToSocketAddrs};
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::Duration;

use proto::transport::Stream;

use super::endpoint::{EndpointKind, EndpointPaths};
use super::handshake::{Door, PreauthSlot, serve};
use super::publish;

/// 듣고 있지만 아직 받지 않는 소켓. 그 사이의 연결은 커널 줄에 선다.
pub(crate) struct Bound {
    sock: Socket,
    pub resolved: String,
    pub port: Option<u16>,
    pub sock_ino: Option<u64>,
}

enum Socket {
    Tcp(TcpListener),
    #[cfg(unix)]
    Unix(std::os::unix::net::UnixListener),
}

/// `replace_stale` 이 거짓이면(완전 재시작) 남의 Unix 소켓을 갈아 끼우지 않고 그 이름에 바로 bind 한다.
pub(crate) fn bind(paths: &EndpointPaths, replace_stale: bool) -> io::Result<Bound> {
    match paths.spec.kind() {
        EndpointKind::Tcp { host, port, .. } => {
            let sock = bind_tcp(host, *port)?;
            let actual = sock.local_addr()?.port();
            publish::write_port(paths, actual)?;
            Ok(Bound {
                sock: Socket::Tcp(sock),
                resolved: paths.spec.resolved(actual),
                port: Some(actual),
                sock_ino: None,
            })
        }
        EndpointKind::Unix(path) => {
            let sock = bind_unix(path, replace_stale)?;
            Ok(Bound {
                sock,
                resolved: paths.spec.as_str().to_owned(),
                port: None,
                sock_ino: publish::inode(path),
            })
        }
    }
}

/// 풀린 주소 가운데 처음 되는 하나에 붙는다. 정본(asyncio)은 `localhost` 의 두 주소에 모두 붙지만
/// 게시하는 포트는 첫째 것 하나다.
fn bind_tcp(host: &str, port: u16) -> io::Result<TcpListener> {
    let addrs: Vec<SocketAddr> = (host, port).to_socket_addrs()?.collect();
    TcpListener::bind(addrs.as_slice())
}

#[cfg(unix)]
fn bind_unix(path: &std::path::Path, replace_stale: bool) -> io::Result<Socket> {
    use std::os::unix::fs::PermissionsExt;
    use std::os::unix::net::UnixListener;
    let private = std::fs::Permissions::from_mode(0o600);
    if !replace_stale {
        let sock = UnixListener::bind(path)?;
        let ino = publish::inode(path);
        if let Err(e) = std::fs::set_permissions(path, private) {
            if publish::inode(path) == ino {
                let _ = std::fs::remove_file(path);
            }
            return Err(e);
        }
        return Ok(Socket::Unix(sock));
    }
    let tmp = super::endpoint::append(path, &format!(".{}.sock.tmp", std::process::id()));
    let _ = std::fs::remove_file(&tmp); // 내 pid 이름의 잔재
    let sock = UnixListener::bind(&tmp)?;
    let _ = std::fs::set_permissions(&tmp, private);
    if let Err(e) = std::fs::rename(&tmp, path) {
        let _ = std::fs::remove_file(&tmp);
        return Err(e);
    }
    Ok(Socket::Unix(sock))
}

#[cfg(not(unix))]
fn bind_unix(_path: &std::path::Path, _replace_stale: bool) -> io::Result<Socket> {
    Err(io::Error::new(
        io::ErrorKind::Unsupported,
        "이 OS 에는 Unix 소켓 경로가 없다 — tcp:127.0.0.1:0 을 쓴다",
    ))
}

/// 도는 accept 스레드.
pub(crate) struct Accepting {
    stop: Arc<AtomicBool>,
    waker: Waker,
    thread: Option<std::thread::JoinHandle<()>>,
}

impl Bound {
    pub fn accept_on(self, door: Arc<Door>) -> io::Result<Accepting> {
        let stop = Arc::new(AtomicBool::new(false));
        let (mut source, waker) = Source::new(self.sock)?;
        let stopping = stop.clone();
        let thread = std::thread::Builder::new()
            .name("ipc-accept".into())
            .spawn(move || {
                loop {
                    let got = source.accept();
                    if stopping.load(Ordering::SeqCst) {
                        return;
                    }
                    match got {
                        Ok(Some(stream)) => dispatch(&door, stream),
                        Ok(None) => {}
                        // fd 고갈 같은 것 — 바로 되풀이하면 CPU 만 태운다.
                        Err(_) => std::thread::sleep(Duration::from_millis(100)),
                    }
                }
            })?;
        Ok(Accepting {
            stop,
            waker,
            thread: Some(thread),
        })
    }
}

/// 자리가 없으면 읽지 않고 닫는다. 스레드를 못 만들어도 그 연결만 닫힌다.
fn dispatch(door: &Arc<Door>, stream: Stream) {
    let Some(slot) = PreauthSlot::take(door) else {
        return;
    };
    let door = door.clone();
    let _ = std::thread::Builder::new()
        .name("ipc-conn".into())
        .spawn(move || serve(&door, slot, stream));
}

impl Accepting {
    /// 더 받지 않는다. 듣는 소켓이 닫힌 뒤에 돌아온다.
    pub fn stop(&mut self) {
        let Some(thread) = self.thread.take() else {
            return;
        };
        self.stop.store(true, Ordering::SeqCst);
        // 못 깨웠으면 기다리지 않는다 — 스레드는 다음 연결이나 프로세스 종료 때 끝난다.
        if self.waker.wake() {
            let _ = thread.join();
        }
    }
}

fn tcp_stream(s: std::net::TcpStream) -> Stream {
    let _ = s.set_nodelay(true); // 키 하나짜리 프레임이 묶여 늦지 않게.
    Stream::Tcp(s)
}

#[cfg(not(unix))]
struct Source(TcpListener);
/// 제 포트로 한 번 붙어 accept 를 깨운다.
#[cfg(not(unix))]
struct Waker(SocketAddr);

#[cfg(not(unix))]
impl Source {
    fn new(sock: Socket) -> io::Result<(Self, Waker)> {
        let Socket::Tcp(l) = sock;
        let mut addr = l.local_addr()?;
        if addr.ip().is_unspecified() {
            addr.set_ip(match addr {
                SocketAddr::V4(_) => std::net::Ipv4Addr::LOCALHOST.into(),
                SocketAddr::V6(_) => std::net::Ipv6Addr::LOCALHOST.into(),
            });
        }
        Ok((Self(l), Waker(addr)))
    }

    fn accept(&mut self) -> io::Result<Option<Stream>> {
        self.0.accept().map(|(s, _)| Some(tcp_stream(s)))
    }
}

#[cfg(not(unix))]
impl Waker {
    fn wake(&self) -> bool {
        std::net::TcpStream::connect_timeout(&self.0, Duration::from_secs(1)).is_ok()
    }
}

/// Unix 는 소켓 이름을 뺏겼을 수 있어 붙어서 깨울 수 없다 — 깨우는 짝을 함께 기다린다.
#[cfg(unix)]
struct Source {
    sock: Socket,
    wake: std::os::unix::net::UnixStream,
}
#[cfg(unix)]
struct Waker(std::os::unix::net::UnixStream);

#[cfg(unix)]
impl Source {
    fn new(sock: Socket) -> io::Result<(Self, Waker)> {
        let (wake, waker) = std::os::unix::net::UnixStream::pair()?;
        // 기다림과 accept 사이에 상대가 끊으면 막히지 않고 돌아오게.
        match &sock {
            Socket::Tcp(l) => l.set_nonblocking(true)?,
            Socket::Unix(l) => l.set_nonblocking(true)?,
        }
        Ok((Self { sock, wake }, Waker(waker)))
    }

    fn accept(&mut self) -> io::Result<Option<Stream>> {
        use std::os::fd::AsRawFd;
        let fd = match &self.sock {
            Socket::Tcp(l) => l.as_raw_fd(),
            Socket::Unix(l) => l.as_raw_fd(),
        };
        let mut fds = [fd, self.wake.as_raw_fd()].map(|fd| libc::pollfd {
            fd,
            events: libc::POLLIN,
            revents: 0,
        });
        // SAFETY: 살아 있는 fd 둘과 길이가 맞는 배열이다. -1 은 시한 없음.
        if unsafe { libc::poll(fds.as_mut_ptr(), 2, -1) } < 0 {
            let e = io::Error::last_os_error();
            return if e.kind() == io::ErrorKind::Interrupted {
                Ok(None)
            } else {
                Err(e)
            };
        }
        if fds[1].revents != 0 {
            return Ok(None);
        }
        let got = match &self.sock {
            Socket::Tcp(l) => l.accept().map(|(s, _)| tcp_stream(s)),
            Socket::Unix(l) => l.accept().map(|(s, _)| Stream::Unix(s)),
        };
        match got {
            Ok(stream) => {
                // macOS 는 받은 소켓이 논블로킹을 물려받는다.
                match &stream {
                    Stream::Unix(s) => s.set_nonblocking(false)?,
                    Stream::Tcp(s) => s.set_nonblocking(false)?,
                }
                Ok(Some(stream))
            }
            Err(e) if e.kind() == io::ErrorKind::WouldBlock => Ok(None),
            Err(e) => Err(e),
        }
    }
}

#[cfg(unix)]
impl Waker {
    fn wake(&self) -> bool {
        self.0.shutdown(std::net::Shutdown::Both).is_ok()
    }
}
