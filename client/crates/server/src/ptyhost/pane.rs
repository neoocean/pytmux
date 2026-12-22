//! 패널이 PTY 에 하는 일. PTY 가 이 프로세스에 있든([`pty::Pty`]) 호스트에 있든
//! ([`super::HostPane`]) 코어는 이것만 본다.

use std::io::{self, Read};
use std::time::Duration;

use pty::{CloseKind, ExitStatus, Nudge, Pixels, Pty};

pub trait PaneIo: Send + Sync {
    /// 셸의 pid. 호스트가 아직 안 알려 줬으면 `None`.
    fn pid(&self) -> Option<u32>;
    /// 읽기 반쪽. 스레드 하나가 가져가 읽는다. 한 번에 하나만 있다. 0 이면 셸이 끝났거나 닫았다.
    ///
    /// 읽기를 멈추면 백프레셔가 된다. 호스트가 사라졌으면 `ConnectionReset` 오류다.
    fn take_reader(&self) -> Option<Box<dyn Read + Send>>;
    fn write(&self, data: &[u8]) -> io::Result<()>;
    /// 적용했으면(호스트면 보냈으면) `true`.
    fn set_winsize(&self, rows: u16, cols: u16, pixels: Option<Pixels>) -> bool;
    /// 크기를 바꾸고, 바꾼 자리를 출력 흐름에서 짚어 달라고 한다. `true` 면 나중에
    /// [`super::HostEvents::resize_ack`] 가 온다. `false` 면 답 없이 크기만 바꿨다.
    fn resize_for_switch(
        &self,
        rows: u16,
        cols: u16,
        pixels: Option<Pixels>,
        _switch: i64,
    ) -> bool {
        self.set_winsize(rows, cols, pixels);
        false
    }
    fn nudge(&self, rows: u16, cols: u16, pixels: Option<Pixels>) -> Nudge;
    fn terminate(&self);
    fn kill(&self);
    /// 셸과 자손을 끝낸다. `None` = 아직 모른다 — 호스트 패널의 결과는
    /// [`super::HostEvents::tree_closed`] 로 온다. 제 프로세스의 PTY 면 Windows 에서 2초까지 막힌다.
    fn kill_tree(&self) -> Option<bool>;
    fn tree_capable(&self) -> bool;
    /// `true` 면 자식의 단말 질의에 패널 파서가 답해야 한다.
    fn forwards_queries(&self) -> bool;
    /// 끝났고 종료값을 알면. 기다리지 않는다.
    fn exit_status(&self) -> Option<ExitStatus>;
    /// 닫기를 시작하고 곧바로 돌아온다.
    fn close(&self);
    /// 떼어낸 셸을 뒤에서 거둔다. `grace` 는 POSIX 의 SIGHUP → SIGKILL 유예다.
    fn retire(&self, grace: Duration);
    /// 전경 명령 이름. OS 에 묻는다(느릴 수 있다).
    fn foreground_command(&self) -> Option<String>;
    /// 호스트에 있으면 그 번호. 재시작을 견디는 패널인지도 이것으로 안다.
    fn host_pane(&self) -> Option<super::proto::PaneId> {
        None
    }
}

impl PaneIo for Pty {
    fn pid(&self) -> Option<u32> {
        Some(Pty::pid(self))
    }
    fn take_reader(&self) -> Option<Box<dyn Read + Send>> {
        Pty::take_reader(self).map(|r| Box::new(r) as _)
    }
    fn write(&self, data: &[u8]) -> io::Result<()> {
        Pty::write(self, data)
    }
    fn set_winsize(&self, rows: u16, cols: u16, pixels: Option<Pixels>) -> bool {
        Pty::set_winsize(self, rows, cols, pixels)
    }
    fn nudge(&self, rows: u16, cols: u16, pixels: Option<Pixels>) -> Nudge {
        Pty::nudge(self, rows, cols, pixels)
    }
    fn terminate(&self) {
        Pty::terminate(self);
    }
    fn kill(&self) {
        Pty::kill(self);
    }
    fn kill_tree(&self) -> Option<bool> {
        Pty::kill_tree(self)
    }
    fn tree_capable(&self) -> bool {
        Pty::tree_capable(self)
    }
    fn forwards_queries(&self) -> bool {
        Pty::forwards_queries(self)
    }
    fn exit_status(&self) -> Option<ExitStatus> {
        self.reap()
    }
    fn close(&self) {
        self.begin_close(CloseKind::Hangup);
    }
    fn retire(&self, grace: Duration) {
        self.clone().retire(grace);
    }
    fn foreground_command(&self) -> Option<String> {
        Pty::foreground_command(self)
    }
}
