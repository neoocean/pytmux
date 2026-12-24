//! 셸을 살린 채 서버만 바꾼다. 정본 `restart_server`·`_restart_server_host`·`restore_resume_state`.
//!
//! | 모드 | 셸은 | 다음 서버는 |
//! |---|---|---|
//! | pty-host | 호스트가 쥐고 있다 | 따로 띄운다. 호스트에 다시 붙는다 |
//! | 제 프로세스(POSIX) | 물려준 PTY master 에 매달려 있다 | 같은 pid 로 `exec` 한다 |
//! | 제 프로세스(Windows) | 넘길 길이 없다 | 재시작을 거절한다 |
//!
//! 출력을 잃지 않는 차례: 읽기를 멈추고 → 이미 읽은 것을 화면에 다 넣고 → 화면을 적는다. 그 뒤의
//! 출력은 호스트나 커널이 쥐고 있다가 다음 서버에 준다. 정본은 화면을 적은 뒤에도 읽어서 그 사이의
//! 출력을 잃는다(의도한 차이).

use std::cell::RefCell;
use std::collections::HashMap;
use std::path::PathBuf;
use std::time::{Duration, Instant};

use pty::{CloseKind, Env};
use serde_json::{Value, json};

use super::hub::{Hub, PaneSlot, SPAWN_LIMIT, Timer, clamp};
use super::state::{CLOSE_LIMIT, Core};
use crate::cmd::{CloseScope, Host};
use crate::diag::restartdbg::{PaneSnapshot, RestorePhase, write_restore_manifest};
use crate::ipc::boot::CONSUMED_ENV;
use crate::persist;
use crate::persist::resume::{self, Identity, VERSION};
use crate::pipeline::pane::Shell;
use crate::ptyhost::PaneIo as _;
use crate::tree::{Leaf, PaneId, ResumeSource};

/// `restarting` 이 나갈 틈(초).
const EXEC_DELAY: f64 = 0.1;
const SUCCESSOR_DELAY: f64 = 0.2;
/// 이미 읽은 출력을 화면에 넣기까지 기다리는 상한.
const DRAIN_LIMIT: Duration = Duration::from_secs(5);
/// 되살린 뒤 앱이 다시 그린 화면을 적기까지(초).
const REPAINT_WAIT: f64 = 0.6;

/// 재시작의 진행.
#[derive(Debug, Default)]
pub enum Leaving {
    #[default]
    No,
    /// 명령이 청했다. 값은 클라도 새로 뜰지.
    Asked(bool),
    /// 다음 서버가 떴거나 뜨는 중이다.
    Successor,
    /// 이 프로세스를 이 명령줄로 바꾼다.
    Exec(Vec<String>),
}

impl Leaving {
    pub fn started(&self) -> bool {
        matches!(self, Self::Successor | Self::Exec(_))
    }
}

/// 코어가 끝난 뒤 게시 파일을 어떻게 할까.
#[derive(Debug, PartialEq, Eq)]
pub enum After {
    Stop,
    /// 다음 서버의 것이다. 남겨 둔다.
    Successor,
}

/// 다음 서버의 명령줄. `PYTMUX_SERVER_BIN` 이 가리키는 이진이 먼저다(정본 `proc.server_argv`).
fn successor_argv(endpoint: &str, resume: &str) -> std::io::Result<Vec<String>> {
    let given = std::env::var("PYTMUX_SERVER_BIN").unwrap_or_default();
    let exe = match given.trim() {
        "" => {
            let exe = std::env::current_exe()?.to_string_lossy().into_owned();
            // 도는 동안 이진을 갈아 끼우면 리눅스가 이렇게 알려 준다. 새 이진은 그 이름에 있다.
            exe.strip_suffix(" (deleted)").map_or(exe.clone(), str::to_owned)
        }
        s => s.to_owned(),
    };
    Ok([&exe, "--socket", endpoint, "server", "--resume", resume].map(str::to_owned).into())
}

fn successor_env() -> Env {
    let mut env = Env::current();
    CONSUMED_ENV.iter().for_each(|k| env.remove(k));
    env
}

fn identity(p: &PaneSlot) -> Identity {
    match p.io.shell() {
        Some(Shell::Host(h)) => h.host_pane().map_or(Identity::None, |id| Identity::Host(id.into())),
        #[cfg(unix)]
        Some(Shell::Local(p)) => {
            // 물려주는 것은 `exec` 직전이다. 여기서는 번호만 묻는다.
            let fd = p.inherit_master(false);
            fd.map_or(Identity::None, |fd| Identity::Inherited { fd: fd.into(), pid: p.pid().into() })
        }
        _ => Identity::None,
    }
}

struct Source<'a> {
    panes: &'a mut HashMap<PaneId, PaneSlot>,
    keys: &'a HashMap<PaneId, String>,
    /// 서버 전체가 나눠 쓰는 그림 바이트.
    images: usize,
}

impl ResumeSource for Source<'_> {
    fn title(&self, pane: PaneId) -> String {
        self.panes.get(&pane).map_or_else(String::new, |p| p.title.clone())
    }

    fn size(&self, pane: PaneId) -> (i32, i32) {
        self.panes.get(&pane).map_or((80, 24), |p| {
            let s = p.io.screen();
            (s.pane.cols() as i32, s.pane.rows() as i32)
        })
    }

    fn resume_key(&self, pane: PaneId) -> i64 {
        self.panes.get(&pane).map_or(-1, |p| identity(p).key())
    }

    fn export(&mut self, pane: PaneId) -> Value {
        let Some(p) = self.panes.get_mut(&pane) else { return Value::Null };
        if let Some(k) = self.keys.get(&pane) {
            p.carry.insert("pane_key".into(), k.as_str().into());
        }
        let screen = p.io.screen().pane.export_state_with(&mut self.images);
        let mut state = resume::pane_state(screen, identity(p), &p.title, &p.carry);
        // 셸은 재시작을 넘어 산다 — 마우스 추적을 켠 앱의 그룹도 그대로 넘긴다(정본 `export_state`).
        state["mouse_owner_pgid"] = p.io.mouse_owner().into();
        state
    }
}

impl Hub {
    pub fn resume_file(&self) -> PathBuf {
        self.paths.with_suffix(".resume.json")
    }

    /// 재시작할 수 있으면 청해 두고 참. 일은 명령이 끝난 뒤 [`Core::begin_restart`] 가 한다.
    pub fn ask_restart(&mut self, relaunch: bool) -> bool {
        let able = cfg!(unix) || self.host.live().is_some();
        if !able || self.grid.0 == 0 || self.stop_at.is_some() {
            return false;
        }
        // 못 적으면 셸을 되찾을 길이 없다. 「한다」고 답하기 전에 자리를 본다.
        if let Err(e) = persist::save(&self.resume_file(), &json!({})) {
            self.core.log("restart_server", &format!("재개 상태를 적을 수 없다: {e}"));
            return false;
        }
        self.leaving = Leaving::Asked(relaunch);
        true
    }

    /// 다음 서버가 되찾을 수 있는 패널의 수.
    pub fn restorable(&self) -> usize {
        self.panes.values().filter(|p| !p.content && identity(p) != Identity::None).count()
    }

    /// 재시작 복원 진단 한 줄.
    pub fn manifest(&self, phase: RestorePhase) {
        let row = |(id, p): (&PaneId, &PaneSlot)| {
            let s = p.io.screen();
            let main = s.pane.main_screen();
            let c = main.cursor();
            let top = main.history_len();
            let width = s.pane.cols() - 1;
            let text = |y| main.abs_row(top + y).map_or_else(String::new, |r| r.text(0, width));
            PaneSnapshot {
                pane: *id,
                alt: s.pane.alt_active(),
                rows: s.pane.rows() as u16,
                cols: s.pane.cols() as u16,
                cursor: Some((c.x as u16, c.y as u16, c.hidden)),
                mouse: s.pane.mouse_track().into(),
                mouse_sgr: s.pane.mouse_sgr(),
                display: (0..s.pane.rows()).map(text).collect(),
            }
        };
        let mut rows: Vec<_> = self.panes.iter().map(row).collect();
        rows.sort_by_key(|r| r.pane);
        write_restore_manifest(&self.paths, phase, &rows);
    }

    /// 저장된 패널 하나를 살아 있는 셸에 잇는다. `Ok(None)` 은 되찾을 셸이 없다.
    ///
    /// 정본은 물려받은 fd 가 못 쓸 것이면 탭 전체를 버리며 살아 있는 형제까지 닫는다. 여기서는 그
    /// 잎만 접는다(의도한 차이).
    fn revive(&mut self, state: &Value) -> Result<Option<(PaneId, i64)>, ()> {
        let ps = state.as_object().ok_or(())?;
        let side = |k: &str| ps.get(k).and_then(Value::as_i64).ok_or(());
        let int = |v: i64| i32::try_from(v).unwrap_or(i32::MAX);
        let size = clamp(int(side("cols")?), int(side("rows")?));
        let who = resume::identity(ps);
        let (id, shell) = match who {
            Identity::Host(h) => {
                let link = self.host.live().cloned();
                let found = u32::try_from(h).ok().and_then(|h| link?.adopt(h));
                let Some(p) = found else {
                    let what = format!("host pane {h} not in the live host pane list");
                    self.core.log("resume_pane_unavailable", &what);
                    return Ok(None);
                };
                (h, Shell::Host(p))
            }
            Identity::Inherited { fd, pid } => match self.inherit(fd, pid, size) {
                Ok(p) => (self.next_id(), p),
                Err(e) => {
                    let what = format!("inherited fd {fd} pid {pid}: {e}");
                    self.core.log("resume_pane_unavailable", &what);
                    return Ok(None);
                }
            },
            Identity::None => return Ok(None),
        };
        self.adopt(id, size, shell, state, resume::carried(ps)).map_err(|e| {
            self.core.log("resume", &e);
        })?;
        Ok(Some((id, who.key())))
    }

    #[cfg(unix)]
    fn inherit(&mut self, fd: i64, pid: i64, (cols, rows): (u16, u16)) -> std::io::Result<Shell> {
        use std::io::ErrorKind::InvalidInput;
        let fd = i32::try_from(fd).ok().filter(|fd| *fd > 2).ok_or(InvalidInput)?;
        let pid = u32::try_from(pid).map_err(|_| InvalidInput)?;
        // 상태 파일이 손을 탔으면 남의 fd 를 가리킬 수 있다. 문자 장치이고 이미 쓰는 것이 아니어야 한다.
        let mut st = std::mem::MaybeUninit::<libc::stat>::uninit();
        // SAFETY: 받는 자리는 지역 변수이고, 성공했을 때만 읽는다.
        let tty = unsafe {
            libc::fstat(fd, st.as_mut_ptr()) == 0
                && st.assume_init().st_mode & libc::S_IFMT == libc::S_IFCHR
        };
        let key = Identity::Inherited { fd: fd.into(), pid: 0 };
        let used = self.panes.values().any(|p| match (identity(p), key) {
            (Identity::Inherited { fd: a, .. }, Identity::Inherited { fd: b, .. }) => a == b,
            _ => false,
        });
        if !tty || used {
            return Err(InvalidInput.into());
        }
        // SAFETY: 열린 문자 장치이고, 이 프로세스에서 그것을 쥔 것이 없음을 위에서 봤다.
        unsafe { pty::Pty::adopt(fd, pid, cols, rows) }.map(Shell::Local)
    }

    #[cfg(not(unix))]
    fn inherit(&mut self, _fd: i64, _pid: i64, _size: (u16, u16)) -> std::io::Result<Shell> {
        Err(std::io::ErrorKind::Unsupported.into())
    }
}

impl Core {
    fn save_resume(&mut self) -> std::io::Result<()> {
        for (id, p) in &mut self.hub.panes {
            self.hub.claude.save_into(*id, &mut p.carry);
        }
        let (panes, keys) = (&mut self.hub.panes, &self.hub.keys);
        let mut src = Source { panes, keys, images: vt::gfx::PERSIST_MAX_BYTES };
        let sessions = self.tree.export_resume_sessions(&mut src);
        let v = json!({"version": VERSION, "sessions": sessions, "remotes": self.hub.resume_remotes});
        persist::save(&self.hub.resume_file(), &v)
    }

    /// 명령이 청한 재시작을 시작한다.
    pub(super) fn begin_restart(&mut self) {
        let Leaving::Asked(relaunch) = self.hub.leaving else { return };
        self.hub.leaving = Leaving::No;
        // 뜨는 중인 셸은 되찾을 번호가 아직 없다.
        let end = Instant::now() + SPAWN_LIMIT;
        self.hub.panes.values().for_each(|p| p.io.wait_spawned(end));
        self.hub.resume_remotes = self.remotes.to_saved().into();
        let file = self.hub.resume_file();
        let argv = successor_argv(self.hub.paths.spec.as_str(), &file.to_string_lossy());
        let ready = argv.and_then(|a| self.save_resume().map(|()| a));
        let argv = match ready {
            Ok(a) => a,
            Err(e) => return self.hub.core.error_log().failure("restart_server", "", &e.to_string()),
        };
        self.hub.save_options(&self.options.to_json());
        let mut note = json!({"t": "restarting"});
        if relaunch {
            note["relaunch"] = true.into();
        }
        // `restarting` 을 받은 클라에 원격 화면이 더 가지 않게 한다.
        self.remotes.hush();
        for c in &self.hub.conns {
            let _ = c.writer.send(&note);
        }
        let now = self.hub.core.now();
        let Some(link) = self.hub.host.live().cloned() else {
            self.hub.stop_at = Some(now + EXEC_DELAY);
            self.hub.leaving = Leaving::Exec(argv);
            return;
        };
        link.detach();
        self.drain();
        if let Err(e) = self.save_resume() {
            // 앞에서 적은 것이 그대로 있다. 그 사이의 출력만 잃는다.
            self.hub.core.log("restart_server", &format!("마지막 화면을 못 적었다: {e}"));
        }
        if let Err(e) = pty::proc::spawn_detached(&argv, None, Some(&successor_env()), None) {
            self.hub.core.error_log().failure("restart_server", "다음 서버", &e.to_string());
        }
        self.hub.stop_at = Some(self.hub.core.now() + SUCCESSOR_DELAY);
        self.hub.leaving = Leaving::Successor;
    }

    /// 읽기를 멈춘 패널들이 이미 읽은 것을 화면에 다 넣기를 기다린다.
    fn drain(&self) {
        let end = Instant::now() + DRAIN_LIMIT;
        for (id, p) in &self.hub.panes {
            // 이 프로세스의 셸(Windows)은 되찾을 수 없어 읽기를 멈출 까닭도 없다.
            if identity(p) != Identity::None && !p.io.wait_drained(end) {
                self.hub.core.log("restart_server", &format!("pane {id}: 읽던 출력이 남았다"));
            }
        }
    }

    /// 코어 루프가 끝났다.
    pub(super) fn leave(mut self) -> After {
        match std::mem::take(&mut self.hub.leaving) {
            Leaving::Successor => {
                // 호스트의 셸은 두고, 되찾을 수 없는 것만 끝낸다.
                let locals = self.hub.panes.values().filter(|p| identity(p) == Identity::None);
                let tickets: Vec<_> =
                    locals.filter_map(|p| p.io.begin_close(CloseKind::Terminate)).collect();
                tickets.iter().for_each(|t| {
                    t.wait(Some(CLOSE_LIMIT));
                });
                return After::Successor;
            }
            Leaving::Exec(argv) => {
                // 돌아왔으면 실패다.
                let why = self.exec(&argv);
                self.hub.core.error_log().failure("execv", "", &why);
                self.say_bye();
            }
            Leaving::No | Leaving::Asked(_) => {}
        }
        self.hub.close_all(CLOSE_LIMIT);
        After::Stop
    }

    #[cfg(unix)]
    fn exec(&mut self, argv: &[String]) -> String {
        use std::os::unix::process::CommandExt;
        let locals = |hub: &Hub| -> Vec<pty::Pty> {
            let shells = hub.panes.values().filter_map(|p| p.io.shell());
            shells.filter_map(|s| if let Shell::Local(p) = s { Some(p) } else { None }).collect()
        };
        let shells = locals(&self.hub);
        shells.iter().for_each(pty::Pty::halt_reader);
        self.drain();
        if let Err(e) = self.save_resume() {
            self.hub.core.log("restart_server", &format!("마지막 화면을 못 적었다: {e}"));
        }
        for p in &shells {
            let _ = p.inherit_master(true);
        }
        let mut c = std::process::Command::new(&argv[0]);
        c.args(&argv[1..]);
        CONSUMED_ENV.iter().for_each(|k| {
            c.env_remove(k);
        });
        let e = c.exec();
        // 종료 직전에 뜬 자식이 master 를 물려받으면 셸이 고아로 남는다.
        for p in &shells {
            let _ = p.inherit_master(false);
        }
        e.to_string()
    }

    #[cfg(not(unix))]
    fn exec(&mut self, _argv: &[String]) -> String {
        "이 OS 는 제자리 재시작을 못 한다".into()
    }

    /// `--resume` 파일이 있으면 되살린다. 한 번 읽고 지운다 — 다음 기동이 낡은 상태를 줍지 않게.
    pub(super) fn resume(&mut self) {
        let Some(path) = self.hub.resume.take().filter(|p| p.exists()) else { return };
        let data = persist::load(&path);
        let _ = std::fs::remove_file(&path);
        let Some(data) = data.filter(|d| d["version"].as_i64() == Some(VERSION)) else {
            return self.hub.core.log("resume", "재개 상태를 읽을 수 없어 되살리지 않았다");
        };
        let keys = RefCell::new(HashMap::new());
        let hub = &mut self.hub;
        let r = self.tree.restore_resume(
            &data,
            &mut |m| {
                let Some(ps) = m.get("pane") else {
                    // 콘텐츠 종류를 아는 기능이 아직 없다 — 그 잎만 접는다.
                    return if m.contains_key("content") { Ok(None) } else { Err(()) };
                };
                let Some((pane, key)) = hub.revive(ps)? else { return Ok(None) };
                keys.borrow_mut().insert(pane, key);
                let io = &hub.panes.get(&pane).ok_or(())?.io;
                let s = io.screen();
                Ok(Some(Leaf::shell(pane, s.pane.cols() as i32, s.pane.rows() as i32)))
            },
            &|p| keys.borrow().get(&p).copied().unwrap_or(-1),
        );
        self.hub.close_panes(&r.discarded, CloseScope::Discarded);
        if self.tree.is_empty() {
            return;
        }
        self.remote_restore(&data["remotes"]);
        self.hub.manifest(RestorePhase::Restored);
        // 이어 붙은 화면은 적어 둔 그림이다. 앱이 지금 것을 다시 그리게 한다.
        self.hub.nudge_all();
        let at = self.hub.core.now() + REPAINT_WAIT;
        self.hub.timers.push((at, Timer::Manifest));
    }
}
