//! 명령줄. 정본 런처가 부르는 모양(`--socket X server [--resume F]`)만 받는다.

/// 하위명령.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Sub {
    /// 서버를 전경으로 돈다.
    Server { resume: Option<String> },
    /// pty-host 로 돈다(서버가 내려가도 셸을 쥐고 있는 프로세스).
    PtyHost,
}

/// 해석한 명령줄.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Args {
    /// `--socket` 값. 없으면 기본 엔드포인트를 쓴다.
    pub socket: Option<String>,
    pub sub: Sub,
}

/// `argv[1..]` 을 해석한다. 모르는 인자는 오류다 — 조용히 넘기면 런처와 어긋난 것을 못 본다.
pub fn parse<I, S>(argv: I) -> Result<Args, String>
where
    I: IntoIterator<Item = S>,
    S: Into<String>,
{
    let mut it = argv.into_iter().map(Into::into);
    let mut socket = None;
    let mut sub: Option<&'static str> = None;
    let mut resume = None;
    while let Some(a) = it.next() {
        match a.as_str() {
            "--socket" | "-S" => {
                socket = Some(it.next().ok_or("--socket 에 값이 없다")?);
            }
            "--resume" => {
                resume = Some(it.next().ok_or("--resume 에 값이 없다")?);
            }
            "server" if sub.is_none() => sub = Some("server"),
            "ptyhost" if sub.is_none() => sub = Some("ptyhost"),
            other => return Err(format!("모르는 인자: {other}")),
        }
    }
    let sub = match sub {
        Some("server") => Sub::Server { resume },
        Some("ptyhost") => {
            if resume.is_some() {
                return Err("--resume 은 server 에만 쓴다".into());
            }
            Sub::PtyHost
        }
        _ => return Err("하위명령이 없다 (server | ptyhost)".into()),
    };
    Ok(Args { socket, sub })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_launcher_shape_parses() {
        let a = parse(["--socket", "tcp:127.0.0.1:0", "server"]).unwrap();
        assert_eq!(a.socket.as_deref(), Some("tcp:127.0.0.1:0"));
        assert_eq!(a.sub, Sub::Server { resume: None });
    }

    #[test]
    fn resume_follows_the_subcommand() {
        let a = parse(["--socket", "/tmp/x.sock", "server", "--resume", "/tmp/r.json"]).unwrap();
        assert_eq!(
            a.sub,
            Sub::Server {
                resume: Some("/tmp/r.json".into())
            }
        );
    }

    #[test]
    fn an_unknown_argument_is_an_error_not_a_skip() {
        assert!(parse(["--socket", "x", "server", "--bogus"]).is_err());
        assert!(parse(["--socket", "x"]).is_err());
        assert!(parse(["ptyhost", "--resume", "f"]).is_err());
    }
}
