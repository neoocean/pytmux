//! OS 의 `curl` 로 하는 HTTP 한 번. TLS 를 직접 하지 않는다.
//!
//! 셸 없이 띄우고, 주소·머리말·본문은 표준 입력의 설정으로만 넘긴다 — 인자에 실으면 비밀이 프로세스
//! 목록에 보인다. 다른 곳으로 옮겨 가라는 답은 따라가지 않는다.

use std::io::{Read, Write};
use std::path::PathBuf;
use std::process::{Command, Stdio};
use std::sync::OnceLock;
use std::sync::atomic::{AtomicBool, Ordering};

use crate::diag::ErrorLog;

/// 응답 본문의 상한.
const BODY_MAX: u64 = 1 << 20;

pub struct Call<'a> {
    pub url: &'a str,
    pub headers: &'a [(&'static str, String)],
    /// 있으면 POST 다.
    pub body: Option<&'a str>,
    /// 전체 시한(초).
    pub timeout: f64,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Fail {
    /// 이 상자에 curl 이 없다.
    Missing,
    /// 줄바꿈이 든 값. 다른 옵션을 심을 수 있어 안 보낸다.
    Value,
    /// 못 닿았거나 답이 안 왔다.
    Network(&'static str),
}

/// curl 이 있어야 하는 자리. PATH 를 안 믿는다 — 토큰을 받는 프로그램이다.
fn place() -> Option<PathBuf> {
    if cfg!(windows) {
        Some(PathBuf::from(std::env::var_os("SystemRoot")?).join("System32").join("curl.exe"))
    } else {
        Some(PathBuf::from("/usr/bin/curl"))
    }
}

pub fn program() -> Option<PathBuf> {
    place().filter(|p| p.is_file())
}

/// curl 이 없어 못 보낸 사유를 적을 곳. 서버가 사는 동안 한 번만 적는다 — 부르는 쪽은 몇 초마다 다시 부른다.
#[derive(Default)]
struct Absent {
    log: OnceLock<ErrorLog>,
    told: AtomicBool,
}

static ABSENT: Absent = Absent { log: OnceLock::new(), told: AtomicBool::new(false) };

/// curl 이 없으면 그 사유를 `log` 에 남기게 한다. 서버가 뜰 때 한 번 부른다.
pub fn report_to(log: ErrorLog) {
    let _ = ABSENT.log.set(log);
}

impl Absent {
    /// 오류가 아니라 진단으로 적는다 — 이 상자의 사정이지 서버의 결함이 아니다.
    fn note(&self) {
        let Some(log) = self.log.get() else { return };
        if !self.told.swap(true, Ordering::Relaxed) {
            let at = place().map_or("%SystemRoot% 가 없다".to_owned(), |p| p.display().to_string());
            log.note("curl", &format!("curl 이 없어 사용량 API 와 이슈 원격 지시를 못 부른다: {at}"));
        }
    }
}

/// curl 설정 파일의 따옴표 글.
fn quoted(s: &str) -> String {
    format!("\"{}\"", s.replace('\\', "\\\\").replace('"', "\\\""))
}

fn config(c: &Call<'_>) -> Option<String> {
    let mut rows = vec![format!("url = {}", quoted(c.url))];
    rows.extend(c.headers.iter().map(|(k, v)| format!("header = {}", quoted(&format!("{k}: {v}")))));
    rows.extend(c.body.map(|b| format!("data-raw = {}", quoted(b))));
    let clean = rows.iter().all(|r| !r.contains(['\n', '\r', '\0']));
    clean.then(|| rows.join("\n") + "\n")
}

/// `(상태 코드, 본문)` 을 받는다.
pub fn send(call: &Call<'_>) -> Result<(u16, Vec<u8>), Fail> {
    send_with(program(), call, &ABSENT)
}

fn send_with(exe: Option<PathBuf>, call: &Call<'_>, absent: &Absent) -> Result<(u16, Vec<u8>), Fail> {
    let Some(exe) = exe else {
        absent.note();
        return Err(Fail::Missing);
    };
    let conf = config(call).ok_or(Fail::Value)?;
    let mut c = Command::new(exe);
    c.args(["-q", "--silent", "--max-time", &call.timeout.to_string()])
        .args(["--write-out", "\n%{http_code}", "--config", "-"])
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null());
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        c.creation_flags(CREATE_NO_WINDOW);
    }
    let mut child = c.spawn().map_err(|_| Fail::Network("spawn"))?;
    let given = child.stdin.take().is_some_and(|mut to| to.write_all(conf.as_bytes()).is_ok());
    let mut out = Vec::new();
    let read = child.stdout.take().is_some_and(|o| o.take(BODY_MAX).read_to_end(&mut out).is_ok());
    if !given || !read || out.len() as u64 >= BODY_MAX {
        let _ = child.kill();
    }
    let status = child.wait().map_err(|_| Fail::Network("wait"))?;
    let at = out.iter().rposition(|b| *b == b'\n').ok_or(Fail::Network("no answer"))?;
    let code = std::str::from_utf8(&out[at + 1..]).ok().and_then(|s| s.trim().parse().ok());
    match code.filter(|c| *c != 0 && status.success()) {
        Some(code) => {
            out.truncate(at);
            Ok((code, out))
        }
        None => Err(Fail::Network("curl")),
    }
}

#[cfg(test)]
pub mod tests {
    use super::*;
    use std::net::TcpListener;

    /// 준 답을 차례로 한 번씩 하는 가짜 서버. 받은 요청들을 돌려준다.
    pub fn serve(answers: Vec<String>) -> (String, std::thread::JoinHandle<Vec<String>>) {
        let l = TcpListener::bind("127.0.0.1:0").unwrap();
        let url = format!("http://{}", l.local_addr().unwrap());
        let one = move |answer: String| {
            let (mut s, _) = l.accept().unwrap();
            let mut got = Vec::new();
            let mut b = [0u8; 1024];
            loop {
                let n = s.read(&mut b).unwrap();
                got.extend_from_slice(&b[..n]);
                let text = String::from_utf8_lossy(&got).into_owned();
                let Some((head, body)) = text.split_once("\r\n\r\n") else { continue };
                let size = head.lines().find_map(|l| l.strip_prefix("Content-Length: "));
                if body.len() >= size.map_or(0, |s| s.trim().parse().unwrap()) {
                    s.write_all(answer.as_bytes()).unwrap();
                    return text;
                }
            }
        };
        (url, std::thread::spawn(move || answers.into_iter().map(one).collect()))
    }

    pub fn reply(status: &str, body: &str) -> String {
        format!("HTTP/1.1 {status}\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}", body.len())
    }

    #[test]
    fn a_post_carries_its_body_and_headers_out_of_sight() {
        if program().is_none() {
            eprintln!("건너뜀: 이 상자에 curl 이 없다");
            return;
        }
        let (url, t) = serve(vec![reply("200 OK", "{}"), reply("302 Found\r\nLocation: http://127.0.0.1:1/", "")]);
        let headers = [("Authorization", "Bearer a\"\\b".to_owned())];
        let call = Call { url: &url, headers: &headers, body: Some(r#"{"k":"@a\\b \"c\""}"#), timeout: 10.0 };
        assert_eq!(send(&call), Ok((200, b"{}".to_vec())));
        assert_eq!(send(&call).unwrap().0, 302, "비밀을 다른 곳으로 옮겨 싣지 않는다");
        let sent = t.join().unwrap();
        assert!(sent[0].starts_with("POST ") && sent[0].contains("Authorization: Bearer a\"\\b\r\n"), "{}", sent[0]);
        assert!(sent[0].ends_with(r#"{"k":"@a\\b \"c\""}"#), "{}", sent[0]);
    }

    #[test]
    fn a_missing_curl_is_noted_once_and_not_as_an_error() {
        let file = std::env::temp_dir().join(format!("pytmux-curl-absent-{}.log", std::process::id()));
        let _ = std::fs::remove_file(&file);
        let call = Call { url: "http://127.0.0.1:1/", headers: &[], body: None, timeout: 1.0 };
        let absent = Absent::default();
        assert_eq!(send_with(None, &call, &absent), Err(Fail::Missing));
        assert!(!file.exists() && !absent.told.load(Ordering::Relaxed), "적을 곳이 없을 때 쓴 것은 세지 않는다");
        absent.log.set(ErrorLog::new(file.clone())).unwrap();
        for _ in 0..3 {
            assert_eq!(send_with(None, &call, &absent), Err(Fail::Missing));
        }
        let said = std::fs::read_to_string(&file).unwrap();
        let _ = std::fs::remove_file(&file);
        assert_eq!(said.matches("\n==== ").count(), 1, "{said}");
        assert!(said.contains(" [curl] ====\ncurl 이 없어 ") && said.contains("curl"), "{said}");
        // 시험의 오류 판정이 세는 꼴이 아니다.
        assert!(!said.contains(crate::diag::errlog::TRACEBACK_HEAD) && said.lines().count() == 3, "{said}");
    }

    #[test]
    fn a_value_with_a_line_break_cannot_add_an_option() {
        let bad = [("A", "x\noutput = \"evil\"".to_owned())];
        assert_eq!(config(&Call { url: "http://h/", headers: &bad, body: None, timeout: 1.0 }), None);
        assert_eq!(config(&Call { url: "http://h/", headers: &[], body: Some("a\nb"), timeout: 1.0 }), None);
    }
}