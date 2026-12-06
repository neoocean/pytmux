//! OS 알림 호출(pytmux-788). 판정은 `proto::notify` 가 하고 여기는 **띄우기만** 한다.
//!
//! macOS 는 `osascript -e 'display notification …'` 로 알림 센터에 보낸다(의존 크레이트 없음 ·
//! 알림 아이콘은 스크립트 편집기 것이다). Windows 토스트·리눅스 `notify-send` 는 다음 조각이라
//! 지금은 아무것도 하지 않는다.
//! ⚠ 실제 표시·권한 대화상자는 사람 눈으로만 확인된다(시험은 [`applescript`] 문자열만 잰다).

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

impl Notifier for OsNotifier {
    fn notify(&mut self, n: &Notification) {
        #[cfg(target_os = "macos")]
        {
            let script = applescript(n);
            if let Ok(mut child) = std::process::Command::new("/usr/bin/osascript")
                .arg("-e")
                .arg(script)
                .stdout(std::process::Stdio::null())
                .stderr(std::process::Stdio::null())
                .spawn()
            {
                // 좀비를 남기지 않게 기다리는 일은 별도 스레드가 한다.
                std::thread::spawn(move || {
                    let _ = child.wait();
                });
            }
        }
        #[cfg(not(target_os = "macos"))]
        let _ = n;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn script_escapes_quotes_and_backslashes() {
        let n = Notification { title: "a\"b".into(), body: "c\\d\ne".into() };
        assert_eq!(
            applescript(&n),
            "display notification \"c\\\\d e\" with title \"a\\\"b\""
        );
    }
}
