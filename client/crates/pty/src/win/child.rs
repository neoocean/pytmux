//! 프로세스 만들기 — 의사 콘솔에 붙은 셸, 패널 Job, 분리된 데몬. 그리고 PATH 레지스트리.

use super::{wait_handle, wide};
use crate::ExitStatus;
use crate::env::Env;
use std::ffi::{OsStr, c_void};
use std::fs::{File, OpenOptions};
use std::io;
use std::os::windows::ffi::OsStrExt;
use std::os::windows::io::{AsRawHandle, FromRawHandle, OwnedHandle};
use std::path::{Path, PathBuf};
use std::time::Duration;
use windows_sys::Win32::Foundation::{
    HANDLE, HANDLE_FLAG_INHERIT, INVALID_HANDLE_VALUE, SetHandleInformation,
};
use windows_sys::Win32::System::Console::HPCON;
use windows_sys::Win32::System::Environment::ExpandEnvironmentStringsW;
use windows_sys::Win32::System::JobObjects::{
    AssignProcessToJobObject, CreateJobObjectW, JOB_OBJECT_LIMIT_BREAKAWAY_OK,
    JOBOBJECT_BASIC_ACCOUNTING_INFORMATION, JOBOBJECT_EXTENDED_LIMIT_INFORMATION,
    JobObjectBasicAccountingInformation, JobObjectExtendedLimitInformation,
    QueryInformationJobObject, SetInformationJobObject, TerminateJobObject,
};
use windows_sys::Win32::System::Registry::{
    HKEY, HKEY_CURRENT_USER, HKEY_LOCAL_MACHINE, RRF_NOEXPAND, RRF_RT_REG_EXPAND_SZ, RRF_RT_REG_SZ,
    RegGetValueW,
};
use windows_sys::Win32::System::Threading::{
    CREATE_NEW_PROCESS_GROUP, CREATE_NO_WINDOW, CREATE_SUSPENDED, CREATE_UNICODE_ENVIRONMENT,
    CreateProcessW, DETACHED_PROCESS, DeleteProcThreadAttributeList, EXTENDED_STARTUPINFO_PRESENT,
    GetExitCodeProcess, InitializeProcThreadAttributeList, LPPROC_THREAD_ATTRIBUTE_LIST,
    PROC_THREAD_ATTRIBUTE_HANDLE_LIST, PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE, PROCESS_INFORMATION,
    ResumeThread, STARTF_USESHOWWINDOW, STARTF_USESTDHANDLES, STARTUPINFOEXW, TerminateProcess,
    UpdateProcThreadAttribute,
};
use windows_sys::Win32::UI::WindowsAndMessaging::SW_HIDE;

/// 속성 하나짜리 목록. 값이 가리키는 것은 부르는 쪽이 CreateProcess 까지 살려 둔다.
struct Attribute {
    // 포인터 정렬을 지키려고 usize 로 잡는다.
    buf: Vec<usize>,
}

impl Attribute {
    /// # Safety
    /// `value` 는 그 속성이 요구하는 모양이고, 이 목록이 쓰이는 동안 살아 있어야 한다.
    unsafe fn new(kind: u32, value: *const c_void, size: usize) -> io::Result<Self> {
        let mut need = 0usize;
        // SAFETY: 필요한 크기만 묻는다(실패로 돌아오는 것이 정상이다).
        unsafe { InitializeProcThreadAttributeList(std::ptr::null_mut(), 1, 0, &mut need) };
        let mut buf = vec![0usize; need.div_ceil(size_of::<usize>()).max(1)];
        let list = buf.as_mut_ptr() as LPPROC_THREAD_ATTRIBUTE_LIST;
        // SAFETY: 물은 만큼 잡은 버퍼다.
        if unsafe { InitializeProcThreadAttributeList(list, 1, 0, &mut need) } == 0 {
            return Err(io::Error::last_os_error());
        }
        let me = Attribute { buf };
        // SAFETY: 초기화된 목록이고 값은 위 조건을 지킨다.
        let ok = unsafe {
            UpdateProcThreadAttribute(
                list,
                0,
                kind as usize,
                value,
                size,
                std::ptr::null_mut(),
                std::ptr::null(),
            )
        };
        if ok == 0 {
            return Err(io::Error::last_os_error());
        }
        Ok(me)
    }

    fn ptr(&mut self) -> LPPROC_THREAD_ATTRIBUTE_LIST {
        self.buf.as_mut_ptr() as _
    }
}

impl Drop for Attribute {
    fn drop(&mut self) {
        // SAFETY: new 가 초기화에 성공한 목록만 이 값이 된다.
        unsafe { DeleteProcThreadAttributeList(self.ptr()) };
    }
}

struct Created {
    process: OwnedHandle,
    thread: OwnedHandle,
    pid: u32,
}

fn create(
    line: &str,
    cwd: Option<&Path>,
    env: Option<&Env>,
    flags: u32,
    inherit: bool,
    stdio: [HANDLE; 3],
    attribute: &mut Attribute,
) -> io::Result<Created> {
    let mut line = wide(line);
    let block = env.map(env_block);
    let cwd = cwd.map(wide);
    // SAFETY: 0 이 모든 칸의 올바른 초깃값인 C 구조체다.
    let mut si: STARTUPINFOEXW = unsafe { std::mem::zeroed() };
    si.StartupInfo.cb = size_of::<STARTUPINFOEXW>() as u32;
    si.StartupInfo.dwFlags = STARTF_USESTDHANDLES | STARTF_USESHOWWINDOW;
    // 데몬이 나중에 숨은 콘솔을 붙일 때 창이 처음부터 숨은 채로 뜬다. 의사 콘솔의 셸에는 창이 없다.
    si.StartupInfo.wShowWindow = SW_HIDE as u16;
    [
        si.StartupInfo.hStdInput,
        si.StartupInfo.hStdOutput,
        si.StartupInfo.hStdError,
    ] = stdio;
    si.lpAttributeList = attribute.ptr();
    // SAFETY: 위와 같다.
    let mut pi: PROCESS_INFORMATION = unsafe { std::mem::zeroed() };
    // SAFETY: 모든 포인터는 이 함수의 지역 버퍼이거나 부르는 쪽이 빌려준 것이다. 명령줄은
    // CreateProcessW 가 고쳐 쓸 수 있어 가변 버퍼로 준다.
    let ok = unsafe {
        CreateProcessW(
            std::ptr::null(),
            line.as_mut_ptr(),
            std::ptr::null(),
            std::ptr::null(),
            i32::from(inherit),
            flags | EXTENDED_STARTUPINFO_PRESENT | CREATE_UNICODE_ENVIRONMENT,
            block
                .as_ref()
                .map_or(std::ptr::null(), |b| b.as_ptr().cast()),
            cwd.as_ref().map_or(std::ptr::null(), |c| c.as_ptr()),
            &si.StartupInfo,
            &mut pi,
        )
    };
    if ok == 0 {
        return Err(io::Error::last_os_error());
    }
    // SAFETY: 성공했으면 두 핸들의 유일한 주인은 우리다.
    unsafe {
        Ok(Created {
            process: OwnedHandle::from_raw_handle(pi.hProcess),
            thread: OwnedHandle::from_raw_handle(pi.hThread),
            pid: pi.dwProcessId,
        })
    }
}

/// `K=V\0…\0\0`. 문서대로 이름순으로 세운다.
fn env_block(env: &Env) -> Vec<u16> {
    let mut vars: Vec<_> = env
        .iter()
        // NUL 이 든 값은 블록을 자르고, 빈 이름은 항목이 아니다.
        .filter(|(k, v)| {
            !k.is_empty() && k.encode_wide().all(|c| c != 0) && v.encode_wide().all(|c| c != 0)
        })
        .collect();
    vars.sort_by_key(|(k, _)| k.to_ascii_uppercase());
    let mut out = Vec::new();
    for (k, v) in vars {
        out.extend(k.encode_wide());
        out.push(u16::from(b'='));
        out.extend(v.encode_wide());
        out.push(0);
    }
    if out.is_empty() {
        out.push(0);
    }
    out.push(0);
    out
}

/// argv → 명령줄. 실행 파일은 PATH·PATHEXT 로 먼저 푼다(정본 `shutil.which`).
pub(super) fn command_line(argv: &[String], env: Option<&Env>) -> io::Result<String> {
    let Some(first) = argv.first().filter(|a| !a.is_empty()) else {
        return Err(io::Error::new(io::ErrorKind::InvalidInput, "빈 argv"));
    };
    if argv.iter().any(|a| a.contains('\0')) {
        return Err(io::Error::new(io::ErrorKind::InvalidInput, "argv 에 NUL"));
    }
    let mut full = argv.to_vec();
    if let Some(found) = which(first, env) {
        full[0] = found.to_string_lossy().into_owned();
    }
    Ok(crate::cmdline::join(&full))
}

/// 이름을 실행 파일 경로로. 못 찾으면 `None`(그대로 CreateProcess 에 맡긴다).
///
/// 의도한 차이: 정본은 서버의 현재 디렉터리를 PATH 보다 먼저 본다. 여기서는 안 본다 — 서버가 서
/// 있는 자리의 `claude.exe` 가 진짜를 이기면 안 된다.
fn which(name: &str, env: Option<&Env>) -> Option<PathBuf> {
    let var = |n: &str| match env {
        Some(e) => e.get(n).map(OsStr::to_os_string),
        None => std::env::var_os(n),
    };
    let exts = var("PATHEXT")
        .map(|v| v.to_string_lossy().into_owned())
        .filter(|v| !v.is_empty())
        .unwrap_or_else(|| ".COM;.EXE;.BAT;.CMD".into());
    let exts: Vec<&str> = exts.split(';').filter(|e| !e.is_empty()).collect();
    let lower = name.to_lowercase();
    let exact = exts.iter().any(|e| lower.ends_with(&e.to_lowercase()));
    let probe = |base: PathBuf| -> Option<PathBuf> {
        let with = |ext: &str| {
            let mut s = base.clone().into_os_string();
            s.push(ext);
            PathBuf::from(s)
        };
        (exact.then(|| base.clone()).into_iter())
            .chain(exts.iter().map(|e| with(e)))
            .find(|p| p.is_file())
    };
    if name.contains(['\\', '/', ':']) {
        return probe(PathBuf::from(name));
    }
    std::env::split_paths(&var("PATH")?)
        .filter(|d| !d.as_os_str().is_empty())
        .find_map(|d| probe(d.join(name)))
}

/// 패널 Job. KILL_ON_JOB_CLOSE 가 없어 핸들을 놓아도 아무것도 안 죽는다.
pub(super) struct Job(OwnedHandle);

impl Job {
    pub(super) fn new() -> Option<Job> {
        // SAFETY: 이름 없는 Job 하나.
        let h = unsafe { CreateJobObjectW(std::ptr::null(), std::ptr::null()) };
        if h.is_null() {
            return None;
        }
        // SAFETY: 방금 받은 유효 핸들의 유일한 주인이 된다.
        let job = Job(unsafe { OwnedHandle::from_raw_handle(h) });
        // 명시적으로 떠나겠다는 자식(CREATE_BREAKAWAY_FROM_JOB)만 놓아 준다. 이 한도가 없으면 그런
        // 자식의 CreateProcess 가 ACCESS_DENIED 로 깨진다. 조용한 이탈은 허용하지 않는다.
        // SAFETY: 0 이 올바른 초깃값인 C 구조체이고 크기를 함께 준다.
        unsafe {
            let mut info: JOBOBJECT_EXTENDED_LIMIT_INFORMATION = std::mem::zeroed();
            info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_BREAKAWAY_OK;
            SetInformationJobObject(
                job.0.as_raw_handle(),
                JobObjectExtendedLimitInformation,
                (&raw const info).cast(),
                size_of_val(&info) as u32,
            );
        }
        Some(job)
    }

    pub(super) fn terminate(&self) -> bool {
        // SAFETY: 살아 있는 Job 핸들.
        unsafe { TerminateJobObject(self.0.as_raw_handle(), 1) != 0 }
    }

    /// 살아 있는 프로세스 수. 못 물으면 `None`.
    pub(super) fn active(&self) -> Option<u32> {
        // SAFETY: 받는 구조체와 그 크기를 함께 준다.
        unsafe {
            let mut acct: JOBOBJECT_BASIC_ACCOUNTING_INFORMATION = std::mem::zeroed();
            (QueryInformationJobObject(
                self.0.as_raw_handle(),
                JobObjectBasicAccountingInformation,
                (&raw mut acct).cast(),
                size_of_val(&acct) as u32,
                std::ptr::null_mut(),
            ) != 0)
                .then_some(acct.ActiveProcesses)
        }
    }
}

/// 의사 콘솔에 붙은 자식. 핸들을 쥐고 있는 동안 pid 는 재사용되지 않는다.
pub(super) struct Child {
    process: OwnedHandle,
    pub(super) pid: u32,
    pub(super) in_job: bool,
}

impl Child {
    pub(super) fn attach(
        hpc: HPCON,
        line: &str,
        cwd: Option<&Path>,
        env: Option<&Env>,
        job: Option<&Job>,
    ) -> io::Result<Child> {
        // SAFETY: 이 속성만은 값의 주소가 아니라 HPCON 자체를 넘긴다(문서의 꼴).
        let mut attribute = unsafe {
            Attribute::new(
                PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE,
                hpc as *const c_void,
                size_of::<HPCON>(),
            )
        }?;
        // bInheritHandles=FALSE + 무효 표준 핸들: 자식의 표준 핸들은 의사 콘솔이 이어 준다.
        let made = create(
            line,
            cwd,
            env,
            CREATE_SUSPENDED,
            false,
            [INVALID_HANDLE_VALUE; 3],
            &mut attribute,
        )?;
        // 첫 명령을 실행하기 전에 Job 에 넣는다 — 셸이 띄우는 자손이 전부 따라 들어온다.
        // SAFETY: 셋 다 우리가 쥔 핸들이다.
        let (in_job, resumed) = unsafe {
            let in_job = job.is_some_and(|j| {
                AssignProcessToJobObject(j.0.as_raw_handle(), made.process.as_raw_handle()) != 0
            });
            // 어떤 경우에도 재개는 한다.
            (in_job, ResumeThread(made.thread.as_raw_handle()))
        };
        let child = Child {
            process: made.process,
            pid: made.pid,
            in_job,
        };
        if resumed == u32::MAX {
            let err = io::Error::last_os_error();
            child.terminate(); // 영영 안 뜨는 셸을 내보내지 않는다
            return Err(err);
        }
        Ok(child)
    }

    pub(super) fn raw(&self) -> HANDLE {
        self.process.as_raw_handle()
    }

    pub(super) fn wait_exit(&self, timeout: Duration) -> bool {
        wait_handle(self.raw(), timeout)
    }

    /// 끝난 것을 확인한 뒤에만 뜻이 있다.
    pub(super) fn exit_status(&self) -> ExitStatus {
        let mut code = 0u32;
        // SAFETY: 우리가 쥔 핸들과 지역 변수.
        unsafe { GetExitCodeProcess(self.raw(), &mut code) };
        ExitStatus {
            code: code as i32,
            signal: None,
        }
    }

    pub(super) fn terminate(&self) {
        // SAFETY: 우리가 만든 그 프로세스의 핸들이다. 이미 끝났으면 실패할 뿐이다.
        unsafe { TerminateProcess(self.raw(), 1) };
    }
}

/// 부모와 수명을 나누지 않는 프로세스(정본 `proc.spawn_detached`).
///
/// 핸들 목록을 명시해 NUL·stderr 셋만 물려준다 — 안 그러면 데몬이 우리를 띄운 쪽의 파이프를 쥐고
/// 있어 그쪽이 끝없이 기다린다(정본 `close_fds`).
pub(crate) fn spawn_detached(
    argv: &[String],
    cwd: Option<&Path>,
    env: Option<&Env>,
    stderr: Option<&Path>,
) -> io::Result<u32> {
    let nul = OpenOptions::new().read(true).write(true).open("NUL")?;
    // 진단 파일을 못 여는 것이 기동을 막으면 안 된다.
    let log = stderr.and_then(|p| File::create(p).ok());
    let mut inherit = vec![nul.as_raw_handle()];
    inherit.extend(log.as_ref().map(|f| f.as_raw_handle()));
    for h in &inherit {
        // SAFETY: 방금 연 우리 핸들이다.
        if unsafe { SetHandleInformation(*h, HANDLE_FLAG_INHERIT, HANDLE_FLAG_INHERIT) } == 0 {
            return Err(io::Error::last_os_error());
        }
    }
    // SAFETY: 목록은 create 가 끝날 때까지 살아 있다.
    let mut attribute = unsafe {
        Attribute::new(
            PROC_THREAD_ATTRIBUTE_HANDLE_LIST,
            inherit.as_ptr().cast(),
            size_of_val(inherit.as_slice()),
        )
    }?;
    let made = create(
        &command_line(argv, env)?,
        cwd,
        env,
        DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW,
        true,
        [
            inherit[0],
            inherit[0],
            *inherit.last().unwrap_or(&inherit[0]),
        ],
        &mut attribute,
    )?;
    Ok(made.pid)
}

pub(crate) fn registry_path() -> String {
    let machine = r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment";
    [
        (HKEY_LOCAL_MACHINE, machine),
        (HKEY_CURRENT_USER, "Environment"),
    ]
    .into_iter()
    .filter_map(|(root, key)| read_registry_string(root, key, "Path"))
    .map(|v| expand(&v))
    .collect::<Vec<_>>()
    .join(";")
}

fn read_registry_string(root: HKEY, key: &str, value: &str) -> Option<String> {
    let (key, value) = (wide(key), wide(value));
    let flags = RRF_RT_REG_SZ | RRF_RT_REG_EXPAND_SZ | RRF_NOEXPAND;
    let mut buf: Vec<u16> = Vec::new();
    // 묻는 사이 값이 자랄 수 있어 몇 번만 다시 한다.
    for _ in 0..4 {
        let mut bytes = (buf.len() * 2) as u32;
        let ptr = if buf.is_empty() {
            std::ptr::null_mut()
        } else {
            buf.as_mut_ptr().cast()
        };
        // SAFETY: 버퍼와 그 바이트 수를 함께 준다. 널이면 크기만 돌려준다.
        let rc = unsafe {
            RegGetValueW(
                root,
                key.as_ptr(),
                value.as_ptr(),
                flags,
                std::ptr::null_mut(),
                ptr,
                &mut bytes,
            )
        };
        const MORE_DATA: u32 = 234;
        match rc {
            0 if !buf.is_empty() => return Some(from_wide(&buf)),
            0 | MORE_DATA => buf.resize((bytes as usize).div_ceil(2) + 1, 0),
            _ => return None,
        }
    }
    None
}

fn expand(s: &str) -> String {
    let src = wide(s);
    // SAFETY: 크기를 먼저 묻고 그만큼 잡아 다시 부른다.
    unsafe {
        let need = ExpandEnvironmentStringsW(src.as_ptr(), std::ptr::null_mut(), 0);
        let mut buf = vec![0u16; need as usize + 1];
        let n = ExpandEnvironmentStringsW(src.as_ptr(), buf.as_mut_ptr(), buf.len() as u32);
        if n == 0 || n as usize > buf.len() {
            s.into()
        } else {
            from_wide(&buf)
        }
    }
}

/// 첫 NUL 까지.
pub(super) fn from_wide(buf: &[u16]) -> String {
    let end = buf.iter().position(|&c| c == 0).unwrap_or(buf.len());
    String::from_utf16_lossy(&buf[..end])
}
