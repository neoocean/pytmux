//! 패널 안에서 Claude 가 띄우는 짧은 하위명령들. 서버가 아니라 그 서버에 한 번 묻고 끝나는 클라다.
//!
//! | 하위명령 | 띄우는 이 |
//! |---|---|
//! | `exact-edit <파일>` | 패널의 `VISUAL`(Claude 의 `Ctrl+G` · 정본 `exact_helper`) |
//! | `issue-hook session-end` | Claude 의 SessionEnd 훅(정본 `issuehook`) |
//!
//! `VISUAL` 은 `git commit` 도 부른다. 맡은 일이 없으면 언제나 원래 편집기를 연다.

use std::ffi::OsString;
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::process::{Command, ExitCode};
use std::time::{Duration, Instant};

use proto::endpoint::read_port;
use proto::message::MAX_FRAME;
use proto::transport::Stream;
use serde_json::{Value, json};

use crate::features::claude::exactedit::{ENV_REAL, HELPER, REQUEST, claude_reads, is_prompt_file, real_editor};
use crate::features::claude::issuehook::{HOOK, SESSION_END, really_ended};
use crate::features::issue::key::Key;
use crate::features::issue::{LIFECYCLE, is_pane_ref};
use crate::ipc::publish::read_token;
use crate::ipc::wire::{encode_frame, read_frame_by};
use crate::ipc::{EndpointKind, EndpointPaths, EndpointSpec, StateEnv};

const LIMIT: Duration = Duration::from_secs(5);
/// 훅이 stdin 으로 받는 사건의 상한.
const EVENT_MAX: u64 = 1 << 20;

/// 도우미로 불렸으면 하고 종료 코드를 준다. 서버의 하위명령이면 `None`.
pub fn run(args: impl IntoIterator<Item = OsString>) -> Option<ExitCode> {
    let mut args = args.into_iter();
    match args.next()?.to_str()? {
        HELPER => Some(ExitCode::from(edit(&args.collect::<Vec<_>>()))),
        HOOK => {
            hook(args.next());
            Some(ExitCode::SUCCESS)
        }
        _ => None,
    }
}

/// 훅의 실패는 Claude 에 안 알린다. 서버는 그 프로세스가 끝난 것을 스스로도 본다.
fn hook(event: Option<OsString>) {
    let mut raw = Vec::new();
    let _ = std::io::stdin().lock().take(EVENT_MAX).read_to_end(&mut raw);
    if event.is_some_and(|e| e == SESSION_END) && really_ended(&raw) {
        ask(json!({"t": LIFECYCLE, "operation": SESSION_END, "caller_pid": std::process::id()}));
    }
}

/// 이 패널의 서버에 한 번 묻는다. 못 닿으면 `None`.
fn ask(mut msg: Value) -> Option<Value> {
    let pane = std::env::var("PYTMUX_PANE_REF").ok().filter(|p| is_pane_ref(p))?;
    let env = StateEnv::from_process_env();
    let spec = EndpointSpec::parse(&std::env::var("PYTMUX").ok()?).ok()?;
    let paths = EndpointPaths::new(spec, &env).ok()?;
    let end = Instant::now() + LIMIT;
    let mut io = match paths.spec.kind() {
        EndpointKind::Unix(path) => Stream::connect_unix(path).ok()?,
        EndpointKind::Tcp { host, .. } => {
            let loopback = |h: &str| h.parse::<std::net::IpAddr>().is_ok_and(|a| a.to_canonical().is_loopback());
            if !host.eq_ignore_ascii_case("localhost") && !loopback(host) {
                return None;
            }
            // 서버가 재시작하면 포트가 바뀐다. 환경의 포트 대신 게시한 것을 읽는다.
            Stream::connect_tcp(host, read_port(&paths.portfile())?).ok()?
        }
    };
    let token = read_token(&paths)?;
    msg["local_proof"] = Key::load(&env).ok()?.local_proof(&token, &pane).into();
    msg["token"] = token.into();
    let want = msg["t"].clone();
    msg["pane_ref"] = pane.into();
    io.set_write_timeout(Some(LIMIT)).ok()?;
    io.write_all(&encode_frame(&msg).ok()?).ok()?;
    read_frame_by(&mut io, MAX_FRAME, end).filter(|r| r["t"] == want)
}

fn read(path: &Path) -> Option<String> {
    let s = std::fs::read_to_string(path).ok()?;
    Some(s.strip_prefix('\u{feff}').map(str::to_owned).unwrap_or(s))
}

/// 안 고친 파일을 돌려줄 때의 종료 코드. Claude 가 다른 버퍼로 되읽을 글이면 1 로 적용을 막는다.
fn keep(now: Option<&str>) -> u8 {
    u8::from(now.is_some_and(|t| claude_reads(t) != t))
}

fn edit(args: &[OsString]) -> u8 {
    let path = args.last().map(PathBuf::from).filter(|p| p.to_str().is_some_and(is_prompt_file) && p.is_file());
    let claim = |p: &PathBuf| {
        let full = std::path::absolute(p).ok()?;
        let r = ask(json!({"t": REQUEST, "op": "claim", "path": full.to_str()?}))?;
        r.get("job").filter(|j| j.is_object()).cloned()
    };
    let Some((path, job)) = path.and_then(|p| claim(&p).map(|j| (p, j))) else { return editor(args) };
    let done = |result: &str| ask(json!({"t": REQUEST, "op": "done", "job_token": job["job_token"], "result": result}));
    let now = read(&path);
    match job["op"].as_str() {
        Some("abort") => keep(now.as_deref()),
        Some("read") => {
            // 서버는 이 부름 안에서 파일을 읽는다.
            done("ok");
            keep(now.as_deref())
        }
        Some("write") => {
            let (Some(now), Some(text)) = (now, job["text"].as_str()) else {
                done("failed");
                return 1;
            };
            if job["expect"].as_str().is_some_and(|e| e != now) {
                done("changed");
                return keep(Some(&now));
            }
            let ok = std::fs::write(&path, text).is_ok();
            done(if ok { "ok" } else { "failed" });
            u8::from(!ok)
        }
        _ => editor(args),
    }
}

/// 사용자의 편집기를 이 콘솔에서 돌리고 그 종료 코드를 물려준다.
fn editor(args: &[OsString]) -> u8 {
    let var = |n: &str| std::env::var(n).ok();
    let argv = real_editor(var(ENV_REAL).as_deref(), var("EDITOR").as_deref(), cfg!(windows));
    let status = Command::new(find(&argv[0])).args(&argv[1..]).args(args).status();
    match status {
        Ok(s) => s.code().map_or(1, |c| u8::try_from(c).unwrap_or(1)),
        Err(e) => {
            eprintln!("pytmux: 편집기를 실행할 수 없다: {} ({e})", argv[0]);
            1
        }
    }
}

/// Windows 의 편집기는 흔히 `.cmd` 다. 그것은 이름만으로는 안 뜬다.
fn find(name: &str) -> PathBuf {
    let exts = std::env::var("PATHEXT").unwrap_or_else(|_| ".COM;.EXE;.BAT;.CMD".into());
    if !cfg!(windows) || Path::new(name).is_file() && Path::new(name).extension().is_some() {
        return name.into();
    }
    let dirs: Vec<PathBuf> = match std::env::var_os("PATH") {
        Some(p) if !name.contains(['/', '\\', ':']) => std::env::split_paths(&p).collect(),
        _ => vec![PathBuf::new()],
    };
    let tries = dirs.iter().flat_map(|d| {
        std::iter::once("").filter(|_| Path::new(name).extension().is_some()).chain(exts.split(';')).map(move |e| d.join(format!("{name}{e}")))
    });
    let hit = tries.into_iter().find(|p| p.is_file());
    hit.unwrap_or_else(|| name.into())
}