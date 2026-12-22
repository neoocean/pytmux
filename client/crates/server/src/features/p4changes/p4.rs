//! `p4` 호출 — 명령을 만들고, 돌리고, 나온 바이트를 읽는다. 정본 `p4changes/server.py` 의 절반.
//!
//! P4PORT·P4CLIENT·P4USER 를 주지 않는다: 활성 패널의 디렉터리에서 돌려 그 자리의 설정
//! (`.p4config`·환경·`p4 set`)을 그대로 쓴다.

use std::collections::HashMap;
use std::io::Read;
use std::process::{Command, Stdio};
use std::sync::mpsc;
use std::time::{Duration, Instant};

use crate::features::ncd::pytext;

/// 목록은 짧게, 상세는 큰 CL 도 견디게.
const LIST_TIMEOUT: Duration = Duration::from_secs(8);
const DESCRIBE_TIMEOUT: Duration = Duration::from_secs(20);

/// 돌릴 `p4` 명령 하나(`args` 에 `p4` 자신은 없다).
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Call {
    pub args: Vec<String>,
    pub timeout: Duration,
}

/// 끝난 명령의 출력.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Output {
    pub stdout: Vec<u8>,
    pub stderr: Vec<u8>,
    pub ok: bool,
}

/// 명령을 돌리는 자리. 못 돌렸으면(없음·시한) 사람이 읽을 글을 준다. 시험은 녹화한 답을 준다.
pub type Runner<'a> = &'a dyn Fn(&Call) -> Result<Output, String>;

impl Call {
    fn new(args: &[&str], timeout: Duration) -> Self {
        Self { args: args.iter().map(|a| (*a).to_owned()).collect(), timeout }
    }

    /// 화면 제목에 쓸 서버 주소·유저·클라이언트.
    pub fn info() -> Self {
        Self::new(&["-G", "info"], LIST_TIMEOUT)
    }

    /// 제출된 CL 최신 `count` 건.
    pub fn changes(count: i64) -> Self {
        let count = count.to_string();
        Self::new(&["-G", "changes", "-m", &count, "-s", "submitted", "-l"], LIST_TIMEOUT)
    }

    /// CL 하나의 설명과 파일 목록(diff 없이).
    pub fn describe(change: &str) -> Self {
        Self::new(&["describe", "-s", change], DESCRIBE_TIMEOUT)
    }

    /// 시한을 넘겼을 때의 글(정본 `subprocess.TimeoutExpired`).
    pub fn timeout_text(&self) -> String {
        let argv: Vec<String> =
            std::iter::once("p4").chain(self.args.iter().map(String::as_str)).map(pytext::repr).collect();
        format!(
            "Command '[{}]' timed out after {:?} seconds",
            argv.join(", "),
            self.timeout.as_secs_f64()
        )
    }

    /// 진짜 `p4` 로 돌린다. 시한까지 **막힌다** — 서버 루프에서 부르지 않는다.
    pub fn run(&self, cwd: Option<&str>) -> Result<Output, String> {
        let mut cmd = Command::new("p4");
        cmd.args(&self.args);
        if let Some(dir) = cwd {
            cmd.current_dir(dir);
        }
        run_command(cmd, self.timeout)
            .map_err(|e| {
                let name = if cfg!(windows) { None } else { Some("p4") };
                pytext::os_error(&e, name)
            })?
            .ok_or_else(|| self.timeout_text())
    }
}

/// 명령을 돌려 출력을 모은다. 시한을 넘기면 그 자식을 죽이고 `Ok(None)`.
pub fn run_command(mut cmd: Command, timeout: Duration) -> std::io::Result<Option<Output>> {
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        cmd.creation_flags(CREATE_NO_WINDOW); // 콘솔 없는 서버가 띄워도 창이 안 번쩍이게
    }
    let mut child =
        cmd.stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::piped()).spawn()?;
    let out = drain(child.stdout.take());
    let err = drain(child.stderr.take());
    let deadline = Instant::now() + timeout;
    let left = || deadline.saturating_duration_since(Instant::now());
    // 파이프가 닫히는 것이 곧 끝난 것이다(폴링하지 않는다).
    let (Ok(stdout), Ok(stderr)) = (out.recv_timeout(left()), err.recv_timeout(left())) else {
        // 이미 끝났으면 죽일 것이 없다 — 어느 쪽이든 거둬들인다.
        let _ = child.kill();
        child.wait()?;
        return Ok(None);
    };
    Ok(Some(Output { stdout, stderr, ok: child.wait()?.success() }))
}

fn drain(pipe: Option<impl Read + Send + 'static>) -> mpsc::Receiver<Vec<u8>> {
    let (tx, rx) = mpsc::channel();
    std::thread::spawn(move || {
        let mut buf = Vec::new();
        if let Some(mut pipe) = pipe {
            // 도중에 끊긴 파이프는 거기까지의 글을 쓴다.
            let _ = pipe.read_to_end(&mut buf);
        }
        let _ = tx.send(buf); // 시한이 지나 받는 쪽이 없을 수 있다
    });
    rx
}

/// `p4 -G` 의 레코드 하나.
pub type Record = HashMap<String, String>;

/// `p4 -G` 의 출력(파이썬 marshal 사전의 연속). 깨진 자리부터는 버린다.
pub fn records(bytes: &[u8]) -> Vec<Record> {
    let mut m = Marshal { rest: bytes };
    std::iter::from_fn(|| m.record()).collect()
}

struct Marshal<'a> {
    rest: &'a [u8],
}

impl<'a> Marshal<'a> {
    fn take(&mut self, n: usize) -> Option<&'a [u8]> {
        let (head, tail) = self.rest.split_at_checked(n)?;
        self.rest = tail;
        Some(head)
    }

    fn code(&mut self) -> Option<u8> {
        // 맨 윗자리는 «참조로 다시 쓴다» 는 표식이라 뜻이 없다.
        Some(self.take(1)?.first()? & 0x7f)
    }

    fn int(&mut self) -> Option<i32> {
        Some(i32::from_le_bytes(self.take(4)?.try_into().ok()?))
    }

    fn record(&mut self) -> Option<Record> {
        if self.code()? != b'{' {
            return None;
        }
        let mut out = Record::new();
        loop {
            let kind = self.code()?;
            if kind == b'0' {
                return Some(out);
            }
            let key = self.value(kind)?;
            let kind = self.code()?;
            out.insert(key, self.value(kind)?);
        }
    }

    /// 사전이 담는 값. p4 가 내는 것은 바이트열(`s`)과 정수(`i`)뿐이고 나머지는 이웃 형이다.
    fn value(&mut self, kind: u8) -> Option<String> {
        let len = match kind {
            b'i' => return Some(self.int()?.to_string()),
            b'N' => return Some("None".into()),
            b'T' => return Some("True".into()),
            b'F' => return Some("False".into()),
            b's' | b't' | b'u' | b'a' | b'A' => usize::try_from(self.int()?).ok()?,
            b'z' | b'Z' => usize::from(*self.take(1)?.first()?),
            _ => return None,
        };
        self.take(len).map(pytext::decode_ignore)
    }
}
