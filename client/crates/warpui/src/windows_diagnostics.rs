use std::ffi::OsString;
use std::fmt;
use std::fs::{self, File, OpenOptions};
use std::io::{self, Cursor, Write};
use std::os::windows::ffi::OsStrExt;
use std::os::windows::io::{AsRawHandle, FromRawHandle};
use std::path::{Component, Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use windows::Win32::Foundation::{GENERIC_WRITE, HANDLE, SYSTEMTIME};
use windows::Win32::Storage::FileSystem::{
    CREATE_NEW, CreateFileW, FILE_ATTRIBUTE_NORMAL, FILE_SHARE_MODE,
};
use windows::Win32::System::Diagnostics::Debug::{MiniDumpWithThreadInfo, MiniDumpWriteDump};
use windows::Win32::System::SystemInformation::GetSystemTime;
use windows::Win32::System::Threading::GetCurrentProcess;
use windows::Win32::System::WindowsProgramming::QueryUnbiasedInterruptTimePrecise;
use windows::core::PCWSTR;
use winit::event_loop::EventLoopProxy;

use crate::windowing::winit::app::CustomEvent;

const TICKS_PER_SECOND: u64 = 10_000_000;
const HANG_THRESHOLD: u64 = 10 * TICKS_PER_SECOND;
const RENDER_LOG_LIMIT: u64 = 1024 * 1024;
const DUMP_LIMIT: usize = 3;
static RENDER_LOG_LOCK: Mutex<()> = Mutex::new(());

#[derive(Default)]
struct Heartbeat {
    last: AtomicU64,
    pulse_pending: AtomicBool,
    stopped: AtomicBool,
}

pub(crate) struct Watchdog(Arc<Heartbeat>);

impl Watchdog {
    pub(crate) fn start(proxy: EventLoopProxy<CustomEvent>) -> Option<Self> {
        let watchdog = Self(Arc::new(Heartbeat::default()));
        watchdog.beat();
        let heartbeat = Arc::clone(&watchdog.0);
        match std::thread::Builder::new()
            .name("gui-hang-watchdog".into())
            .spawn(move || monitor(&heartbeat, proxy))
        {
            Ok(_) => Some(watchdog),
            Err(error) => {
                log_render_warning(format_args!("Could not start GUI hang watchdog: {error}"));
                None
            }
        }
    }

    pub(crate) fn beat(&self) {
        self.0.last.store(awake_ticks(), Ordering::Release);
    }

    pub(crate) fn acknowledge_pulse(&self) {
        self.0.pulse_pending.store(false, Ordering::Release);
    }
}

impl Drop for Watchdog {
    fn drop(&mut self) {
        self.0.stopped.store(true, Ordering::Release);
    }
}

fn awake_ticks() -> u64 {
    // SAFETY: This query takes no arguments. Its clock excludes sleep and hibernation.
    unsafe { QueryUnbiasedInterruptTimePrecise() }
}

fn should_dump(last: u64, now: u64, threshold: u64, reported_for: Option<u64>) -> bool {
    reported_for != Some(last) && now.saturating_sub(last) > threshold
}

fn monitor(heartbeat: &Heartbeat, proxy: EventLoopProxy<CustomEvent>) {
    let diagnostics = HangDiagnostics::prepare()
        .inspect_err(|error| log::warn!("Could not prepare GUI hang diagnostics: {error}"))
        .ok();
    let mut reported_for = None;
    loop {
        std::thread::sleep(Duration::from_secs(1));
        if heartbeat.stopped.load(Ordering::Acquire) {
            return;
        }

        let last = heartbeat.last.load(Ordering::Acquire);
        let now = awake_ticks();
        if should_dump(last, now, HANG_THRESHOLD, reported_for)
            && heartbeat.last.load(Ordering::Acquire) == last
        {
            reported_for = Some(last);
            if let Some(diagnostics) = &diagnostics {
                diagnostics.record_hang(now - last);
            }
        }

        // Keep at most one wakeup queued while the UI thread is blocked.
        if !heartbeat.pulse_pending.swap(true, Ordering::AcqRel)
            && proxy.send_event(CustomEvent::WatchdogPulse).is_err()
        {
            return;
        }
    }
}

fn state_directory() -> io::Result<PathBuf> {
    let cwd = std::env::current_dir().ok();
    let path = state_directory_from(cwd.as_deref(), |name| std::env::var_os(name));
    fs::create_dir_all(&path)?;
    Ok(path)
}

// Match the Windows state directory rules in proto/src/endpoint.rs.
fn state_directory_from(cwd: Option<&Path>, lookup: impl Fn(&str) -> Option<OsString>) -> PathBuf {
    let var = |name: &str| {
        lookup(name)
            .filter(|value| !value.is_empty())
            .map(PathBuf::from)
    };
    let home = var("HOME").or_else(|| var("USERPROFILE"));
    if let Some(path) =
        var("PYTMUX_HOME").and_then(|raw| normalize_pytmux_home(raw, home.as_deref(), cwd))
    {
        return path.join("state");
    }

    var("LOCALAPPDATA")
        .or(home)
        .unwrap_or_else(|| PathBuf::from("."))
        .join("pytmux")
}

fn normalize_pytmux_home(raw: PathBuf, home: Option<&Path>, cwd: Option<&Path>) -> Option<PathBuf> {
    let text = raw.to_string_lossy();
    let expanded = match (text.as_ref(), home) {
        ("~", Some(home)) => home.to_owned(),
        (text, Some(home)) if text.starts_with("~/") || text.starts_with("~\\") => {
            home.join(&text[2..])
        }
        (text, Some(home)) if text.starts_with('~') => {
            let tail = &text[1..];
            let end = tail.find(['/', '\\']).unwrap_or(tail.len());
            let (name, rest) = tail.split_at(end);
            let user_home = if home
                .file_name()
                .is_some_and(|part| part.to_string_lossy() == name)
            {
                Some(home.to_owned())
            } else {
                home.parent().map(|parent| parent.join(name))
            };
            match user_home {
                Some(dir) => dir.join(rest.trim_start_matches(['/', '\\'])),
                None => raw,
            }
        }
        _ => raw,
    };
    let absolute = if expanded.is_absolute() {
        expanded
    } else {
        cwd?.join(expanded)
    };
    let mut normalized = PathBuf::new();
    for component in absolute.components() {
        match component {
            Component::CurDir => {}
            Component::ParentDir => {
                normalized.pop();
            }
            other => normalized.push(other.as_os_str()),
        }
    }
    Some(normalized)
}

struct UtcTimestamp(SYSTEMTIME);

fn utc_timestamp() -> UtcTimestamp {
    // SAFETY: This query takes no arguments and returns the current UTC system time.
    UtcTimestamp(unsafe { GetSystemTime() })
}

impl fmt::Display for UtcTimestamp {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        let time = &self.0;
        write!(
            f,
            "{:04}-{:02}-{:02}T{:02}:{:02}:{:02}.{:03}Z",
            time.wYear,
            time.wMonth,
            time.wDay,
            time.wHour,
            time.wMinute,
            time.wSecond,
            time.wMilliseconds,
        )
    }
}

struct HangDiagnostics {
    dir: PathBuf,
    partial: PathBuf,
    partial_wide: Vec<u16>,
    log: Option<File>,
    pid: u32,
}

impl HangDiagnostics {
    fn prepare() -> io::Result<Self> {
        // MiniDumpWriteDump is a normal dbghelp.dll import, resolved by the process loader.
        // Canonicalize and encode the staging path while the GUI is still responsive.
        let dir = fs::canonicalize(state_directory()?)?;
        let pid = std::process::id();
        let started = utc_timestamp().to_string().replace(':', "");
        let partial = dir.join(format!("gui-hang-{pid}-{started}.partial"));
        let partial_wide = partial.as_os_str().encode_wide().chain(Some(0)).collect();
        let log = OpenOptions::new()
            .create(true)
            .append(true)
            .open(dir.join("gui-hang.log"))
            .inspect_err(|error| log::warn!("Could not open GUI hang log: {error}"))
            .ok();
        Ok(Self {
            dir,
            partial,
            partial_wide,
            log,
            pid,
        })
    }

    fn record_hang(&self, stalled_ticks: u64) {
        let detected = utc_timestamp();
        let pid = self.pid;
        let seconds = stalled_ticks as f64 / TICKS_PER_SECOND as f64;
        // Flush before entering DbgHelp so a blocked dump still leaves a record.
        self.log_line(format_args!(
            "{detected} GUI unresponsive for {seconds:.1}s (PID {pid}), writing minidump"
        ));

        let result = self.write_dump().and_then(|()| {
            let stamp = detected.to_string().replace(':', "");
            let name = format!("gui-hang-{pid}-{stamp}.dmp");
            if let Err(error) = fs::rename(&self.partial, self.dir.join(&name)) {
                let _ = fs::remove_file(&self.partial);
                return Err(error);
            }
            Ok(name)
        });
        match result {
            Ok(name) => {
                self.log_line(format_args!(
                    "{} Minidump written for PID {pid}: {name}",
                    utc_timestamp()
                ));
                if let Err(error) = retain_recent_dumps(&self.dir) {
                    log::warn!("Could not rotate GUI hang dumps: {error}");
                }
            }
            Err(error) => self.log_line(format_args!(
                "{} Minidump failed for PID {pid} (error 0x{:08X})",
                utc_timestamp(),
                error.raw_os_error().unwrap_or_default() as u32,
            )),
        }
    }

    fn log_line(&self, line: fmt::Arguments<'_>) {
        if let Some(mut log) = self.log.as_ref() {
            // Format one bounded ASCII line on the stack and append it in one write.
            let mut bytes = [0; 256];
            let mut buffer = Cursor::new(bytes.as_mut_slice());
            if writeln!(buffer, "{line}").is_ok() {
                let len = buffer.position() as usize;
                let _ = log.write_all(&bytes[..len]).and_then(|()| log.sync_data());
            }
        }
    }

    fn write_dump(&self) -> io::Result<()> {
        // SAFETY: partial_wide is a NUL-terminated absolute path built in prepare().
        // The new file handle is transferred to File for ownership.
        let file = unsafe {
            let handle = CreateFileW(
                PCWSTR(self.partial_wide.as_ptr()),
                GENERIC_WRITE.0,
                FILE_SHARE_MODE(0),
                None,
                CREATE_NEW,
                FILE_ATTRIBUTE_NORMAL,
                None,
            )
            .map_err(|error| io::Error::from_raw_os_error(error.code().0))?;
            File::from_raw_handle(handle.0)
        };
        // SAFETY: The handle and PID refer to this process, and the file stays open
        // until DbgHelp returns. Only the watchdog thread calls DbgHelp.
        let result = unsafe {
            MiniDumpWriteDump(
                GetCurrentProcess(),
                self.pid,
                HANDLE(file.as_raw_handle()),
                MiniDumpWithThreadInfo,
                None,
                None,
                None,
            )
        };
        drop(file);
        if let Err(error) = result {
            let _ = fs::remove_file(&self.partial);
            return Err(io::Error::from_raw_os_error(error.code().0));
        }
        Ok(())
    }
}

fn retain_recent_dumps(dir: &Path) -> io::Result<()> {
    let mut dumps: Vec<_> = fs::read_dir(dir)?
        .filter_map(|entry| {
            let entry = entry.ok()?;
            let name = entry.file_name().into_string().ok()?;
            let (pid, time) = name
                .strip_prefix("gui-hang-")?
                .strip_suffix(".dmp")?
                .split_once('-')?;
            pid.parse::<u32>().ok()?;
            Some((time.to_owned(), entry.path()))
        })
        .collect();
    dumps.sort_unstable();
    let excess = dumps.len().saturating_sub(DUMP_LIMIT);
    for (_, path) in dumps.into_iter().take(excess) {
        match fs::remove_file(path) {
            Err(error) if error.kind() != io::ErrorKind::NotFound => return Err(error),
            _ => {}
        }
    }
    Ok(())
}

pub(crate) fn log_render_warning(message: fmt::Arguments<'_>) {
    let result = (|| -> io::Result<()> {
        let _guard = RENDER_LOG_LOCK
            .lock()
            .unwrap_or_else(|error| error.into_inner());
        let path = state_directory()?.join("gui-render.log");
        let line = format!(
            "{} PID {} {}\n",
            utc_timestamp(),
            std::process::id(),
            message.to_string().replace(['\r', '\n'], " ")
        );
        if line.len() as u64 > RENDER_LOG_LIMIT {
            return Ok(());
        }
        match fs::metadata(&path) {
            Ok(meta) if meta.len() + line.len() as u64 > RENDER_LOG_LIMIT => {
                fs::rename(&path, path.with_extension("log.1"))?;
            }
            Err(error) if error.kind() != io::ErrorKind::NotFound => return Err(error),
            _ => {}
        }
        append(&path, &line)
    })();
    if let Err(error) = result {
        log::debug!("Could not write GUI render log: {error}");
    }
}

fn append(path: &Path, line: &str) -> io::Result<()> {
    OpenOptions::new()
        .create(true)
        .append(true)
        .open(path)?
        .write_all(line.as_bytes())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn pytmux_967_gui_hang_heartbeat_threshold_and_rearm() {
        assert!(!should_dump(100, 99, 10, None));
        assert!(!should_dump(100, 110, 10, None));
        assert!(should_dump(100, 111, 10, None));
        assert!(!should_dump(100, 150, 10, Some(100)));
        assert!(!should_dump(151, 152, 10, Some(100)));
        assert!(should_dump(151, 162, 10, Some(100)));
    }

    fn state_path(vars: &[(&str, &str)], cwd: Option<&str>) -> PathBuf {
        state_directory_from(cwd.map(Path::new), |name| {
            vars.iter()
                .find(|(key, _)| *key == name)
                .map(|(_, value)| value.into())
        })
    }

    #[test]
    fn explicit_state_directory_expands_and_normalizes_home() {
        let vars = [
            ("HOME", r"C:\Users\alice"),
            ("USERPROFILE", r"C:\Ignored"),
            ("LOCALAPPDATA", r"D:\Local"),
        ];
        for (raw, expected) in [
            ("~", r"C:\Users\alice\state"),
            (r"~\work\..\custom", r"C:\Users\alice\custom\state"),
            (r"~/custom", r"C:\Users\alice\custom\state"),
            (r"~bob/custom", r"C:\Users\bob\custom\state"),
            (r".\work\..\custom", r"D:\project\custom\state"),
            (r"E:\custom", r"E:\custom\state"),
        ] {
            let mut env = vars.to_vec();
            env.push(("PYTMUX_HOME", raw));
            assert_eq!(
                state_path(&env, Some(r"D:\project")),
                Path::new(expected),
                "{raw}"
            );
        }
    }

    #[test]
    fn state_directory_falls_back_like_endpoint_rules() {
        for (vars, expected) in [
            (
                &[
                    ("PYTMUX_HOME", ""),
                    ("LOCALAPPDATA", r"D:\Local"),
                    ("HOME", r"C:\Users\alice"),
                ][..],
                r"D:\Local\pytmux",
            ),
            (
                &[("PYTMUX_HOME", "relative"), ("HOME", r"C:\Users\alice")][..],
                r"C:\Users\alice\pytmux",
            ),
            (
                &[
                    ("LOCALAPPDATA", ""),
                    ("HOME", ""),
                    ("USERPROFILE", r"C:\Users\bob"),
                ][..],
                r"C:\Users\bob\pytmux",
            ),
            (&[][..], r".\pytmux"),
        ] {
            assert_eq!(state_path(vars, None), Path::new(expected));
        }
        assert_eq!(
            state_path(&[("PYTMUX_HOME", "~/custom")], Some(r"D:\project")),
            Path::new(r"D:\project\~\custom\state"),
        );
    }
}
