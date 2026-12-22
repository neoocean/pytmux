//! OS 알림 호출(pytmux-788). 판정은 `proto::notify` 가 하고 여기는 **띄우기만** 한다.
//!
//! 셋 다 **바깥 프로그램을 띄우는** 길이다 — 새 크레이트가 없다:
//!
//! | OS | 길 | 알림 아이콘·출처 |
//! |---|---|---|
//! | macOS | `osascript -e 'display notification …'` → 알림 센터 | 스크립트 편집기 |
//! | Windows | `powershell -EncodedCommand` → WinRT `ToastNotificationManager` 토스트 | Windows PowerShell |
//! | 리눅스 | `notify-send <제목> <본문>` | 데스크톱 기본 |
//!
//! Windows 토스트를 직접 부르려면 WinRT 바인딩(`windows` 크레이트의 `UI_Notifications`·
//! `Data_Xml_Dom` 기능)이 필요하고, 패키지 안 된 실행 파일은 **시작 메뉴 바로가기에 등록된
//! AppUserModelID** 가 있어야 토스트가 실제로 뜬다(없으면 조용히 버려진다). 설치 단계가
//! 없는 이진이라 그 등록을 할 자리가 없어서, 등록된 PowerShell 의 AUMID 로 띄운다(BurntToast
//! 등이 쓰는 같은 길). 그래서 토스트의 출처가 «Windows PowerShell» 로 찍힌다 — 알려진 한계.
//!
//! ⚠ 실제 표시·권한 대화상자는 사람 눈으로만 확인된다(시험은 만든 문자열만 잰다).

use proto::notify::{Notification, Notifier};

/// 플랫폼 기본 알림기.
pub struct OsNotifier;

/// AppleScript 문자열 리터럴로 쓸 수 있게 `\` 와 `"` 를 이스케이프하고 개행을 공백으로 편다.
fn quote(s: &str) -> String {
    let mut out = String::from("\"");
    for c in s.chars() {
        match c {
            '\\' => out.push_str("\\\\"),
            '"' => out.push_str("\\\""),
            '\n' | '\r' => out.push(' '),
            c => out.push(c),
        }
    }
    out.push('"');
    out
}

/// 알림 한 건을 실행할 AppleScript 한 줄.
pub fn applescript(n: &Notification) -> String {
    format!("display notification {} with title {}", quote(&n.body), quote(&n.title))
}

/// 등록된 Windows PowerShell 의 AppUserModelID(모듈 머리말 — 왜 우리 것이 아닌가).
const POWERSHELL_AUMID: &str =
    r"{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe";

/// XML 텍스트로 — 그리고 PowerShell 작은따옴표 문자열 안에 들어가므로 `'` 도 엔티티로 편다
/// (작은따옴표 문자열은 `'` 말고는 아무것도 해석하지 않는다 — `$`·백틱이 안전하다).
fn xml_text(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    for c in s.chars() {
        match c {
            '&' => out.push_str("&amp;"),
            '<' => out.push_str("&lt;"),
            '>' => out.push_str("&gt;"),
            '"' => out.push_str("&quot;"),
            '\'' => out.push_str("&apos;"),
            c if c.is_control() => out.push(' '),
            c => out.push(c),
        }
    }
    out
}

/// 토스트 한 건을 띄우는 PowerShell 스크립트.
pub fn toast_script(n: &Notification) -> String {
    let xml = format!(
        "<toast><visual><binding template=\"ToastGeneric\"><text>{}</text><text>{}</text>\
         </binding></visual></toast>",
        xml_text(&n.title),
        xml_text(&n.body)
    );
    format!(
        "$ErrorActionPreference='Stop';\
         [Windows.UI.Notifications.ToastNotificationManager,Windows.UI.Notifications,ContentType=WindowsRuntime]|Out-Null;\
         [Windows.Data.Xml.Dom.XmlDocument,Windows.Data.Xml.Dom.XmlDocument,ContentType=WindowsRuntime]|Out-Null;\
         $x=New-Object Windows.Data.Xml.Dom.XmlDocument;$x.LoadXml('{xml}');\
         $t=New-Object Windows.UI.Notifications.ToastNotification $x;\
         [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('{POWERSHELL_AUMID}').Show($t)"
    )
}

/// `-EncodedCommand` 의 값 — 스크립트를 UTF-16LE 로 굳혀 base64 로. 명령줄 따옴표 규칙을
/// 아예 안 타므로 제목·본문에 무엇이 와도 명령줄이 깨지지 않는다.
pub fn encoded_command(script: &str) -> String {
    let bytes: Vec<u8> = script.encode_utf16().flat_map(u16::to_le_bytes).collect();
    base64(&bytes)
}

fn base64(bytes: &[u8]) -> String {
    const T: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let mut out = String::with_capacity(bytes.len().div_ceil(3) * 4);
    for chunk in bytes.chunks(3) {
        let b = [chunk[0], *chunk.get(1).unwrap_or(&0), *chunk.get(2).unwrap_or(&0)];
        let n = (u32::from(b[0]) << 16) | (u32::from(b[1]) << 8) | u32::from(b[2]);
        out.push(T[(n >> 18) as usize & 63] as char);
        out.push(T[(n >> 12) as usize & 63] as char);
        out.push(if chunk.len() > 1 { T[(n >> 6) as usize & 63] as char } else { '=' });
        out.push(if chunk.len() > 2 { T[n as usize & 63] as char } else { '=' });
    }
    out
}

/// 그 OS 에서 알림 한 건을 띄우는 명령(프로그램 · 인자). 시험이 이 모양을 잰다.
pub fn command_for(n: &Notification) -> (&'static str, Vec<String>) {
    if cfg!(target_os = "macos") {
        ("/usr/bin/osascript", vec!["-e".into(), applescript(n)])
    } else if cfg!(windows) {
        (
            "powershell.exe",
            vec![
                "-NoProfile".into(),
                "-NonInteractive".into(),
                "-WindowStyle".into(),
                "Hidden".into(),
                "-EncodedCommand".into(),
                encoded_command(&toast_script(n)),
            ],
        )
    } else {
        // `--` 뒤라 `-` 로 시작하는 제목이 옵션으로 읽히지 않는다.
        ("notify-send", vec!["--".into(), n.title.clone(), n.body.clone()])
    }
}

impl Notifier for OsNotifier {
    fn notify(&mut self, n: &Notification) {
        let (program, args) = command_for(n);
        // Windows 에서 `powershell.exe` 를 이름으로 띄우면 실행 파일 옆 폴더(예: Downloads)가
        // System32 보다 먼저 탐색된다 — `clip::system_tool` 로 절대경로를 짓고, 못 찾으면
        // 띄우지 않는다(fail-closed · 검수 2026-08-09 B-3 · system_tool_gate).
        let Some(program) = clip::system_tool(program) else { return };
        let mut cmd = std::process::Command::new(program);
        cmd.args(args)
            .stdin(std::process::Stdio::null())
            .stdout(std::process::Stdio::null())
            .stderr(std::process::Stdio::null());
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            // CREATE_NO_WINDOW — 안 주면 GUI 이진에서 PowerShell 콘솔 창이 번쩍인다(clip 과 같다).
            cmd.creation_flags(0x0800_0000);
        }
        launch_off_ui_thread(move || {
            // 못 띄우면(도구가 없는 리눅스 등) 조용히 넘긴다 — 알림은 덤이다.
            if let Ok(mut child) = cmd.spawn() {
                // 좀비를 남기지 않게 끝까지 기다린다.
                let _ = child.wait();
            }
        });
    }
}

/// 프로세스 기동을 **부른 스레드 밖에서** 한다(pytmux-1014).
///
/// `notify` 는 UI 스레드에서 불린다(벨 · OSC 9/777 · Claude 완료 알림). 종전에는 `spawn()` 을
/// 그 자리에서 하고 `wait()` 만 스레드로 보냈다 — 프로세스 기동이 4~28초 걸리는 상자에서는
/// 알림 한 건이 창을 그만큼 멈춘다. 기동과 기다림을 함께 보낸다.
fn launch_off_ui_thread(launch: impl FnOnce() + Send + 'static) {
    let _ = std::thread::Builder::new().name("os-notify".to_owned()).spawn(launch);
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_slow_launch_does_not_hold_the_caller() {
        // pytmux-1014 — 기동은 «부른 쪽이 돌아온 뒤에야 오는 신호»를 기다린다. 같은
        // 스레드에서 돌리면 그 신호가 못 와서 시한으로 끝난다.
        use std::sync::mpsc;
        use std::time::Duration;
        let (returned_tx, returned_rx) = mpsc::channel::<()>();
        let (saw_tx, saw_rx) = mpsc::channel::<bool>();
        launch_off_ui_thread(move || {
            let saw = returned_rx.recv_timeout(Duration::from_secs(3)).is_ok();
            let _ = saw_tx.send(saw);
        });
        let _ = returned_tx.send(());
        assert_eq!(
            saw_rx.recv_timeout(Duration::from_secs(10)),
            Ok(true),
            "기동이 부른 스레드를 붙잡았다"
        );
    }

    #[test]
    fn script_escapes_quotes_and_backslashes() {
        let n = Notification { title: "a\"b".into(), body: "c\\d\ne".into() };
        assert_eq!(
            applescript(&n),
            "display notification \"c\\\\d e\" with title \"a\\\"b\""
        );
    }

    #[test]
    fn toast_xml_cannot_break_out_of_the_string_or_the_xml() {
        let n = Notification { title: "it's <b>&".into(), body: "x'); Remove-Item C:\\ #".into() };
        let s = toast_script(&n);
        // 사용자 글에서 온 `'` 는 하나도 남지 않는다 — 남으면 PowerShell 문자열이 끊긴다.
        let start = s.find("LoadXml('").unwrap() + "LoadXml('".len();
        let end = s[start..].find("')").unwrap() + start;
        let xml = &s[start..end];
        assert!(!xml.contains('\''), "{xml}");
        assert!(xml.contains("it&apos;s &lt;b&gt;&amp;"), "{xml}");
        assert!(xml.contains("x&apos;); Remove-Item C:\\ #"), "{xml}");
        assert!(s.contains(POWERSHELL_AUMID));
    }

    #[test]
    fn encoded_command_is_utf16le_base64() {
        // PowerShell 문서의 예: "dir" → UTF-16LE 64 00 69 00 72 00.
        assert_eq!(encoded_command("dir"), "ZABpAHIA");
        assert_eq!(base64(b"Ma"), "TWE=");
        assert_eq!(base64(b"M"), "TQ==");
        assert_eq!(base64(b"Man"), "TWFu");
    }

    #[test]
    fn the_command_matches_the_platform() {
        let n = Notification { title: "-t".into(), body: "b".into() };
        let (program, args) = command_for(&n);
        if cfg!(target_os = "macos") {
            assert_eq!(program, "/usr/bin/osascript");
        } else if cfg!(windows) {
            assert_eq!(program, "powershell.exe");
            assert_eq!(args[args.len() - 2], "-EncodedCommand");
            assert_eq!(args.last().unwrap(), &encoded_command(&toast_script(&n)));
        } else {
            assert_eq!(args, vec!["--", "-t", "b"]);
        }
    }
}
