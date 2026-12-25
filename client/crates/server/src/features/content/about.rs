//! `about` 콘텐츠 탭의 서버 자료 — 정본 `pytmuxlib/about.py` `server_data` · `fallback_lines`.
//!
//! 상수는 정본과 같은 값이다(정본 시험 `tests/test_about.py` 가 출처 파일과 맞대고, 여기 시험이
//! 정본 상수와 맞댄다 — `tests/fixtures`가 아니라 정본 소스를 읽는다).
//!
//! 정본과 **일부러 다른 칸 둘**(이 서버는 파이썬이 아니다):
//! · `server.python` — 정본은 서버 파이썬 판. 여기는 `diag/stats.rs` 와 같은 `- (rust 판)` 이다.
//! · `deps` — 정본은 그 파이썬 프로세스에 깔린 패키지(textual·wcwidth·pywinpty)의 판·라이선스다.
//!   이 서버 프로세스는 그 어느 것도 싣지 않으므로 **빈 목록**이다(「안 깔렸다」로 적으면 거짓이다).

use std::path::Path;

use serde_json::{Value, json};

use super::ServerInfo;

pub const KIND: &str = "about";

pub const APP_NAME: &str = "pytmux";
pub const AUTHOR: &str = "Woojin Kim";
pub const EMAIL: &str = "me@woojinkim.org";
pub const WEBSITE: &str = "https://pytmux.woojinkim.org/";
pub const SOURCE: &str = "https://github.com/neoocean/pytmux";
pub const SPDX: &str = "MIT";
pub const COPYRIGHT: &str = "Copyright (c) 2026 Woojin Kim";

const MAX_LICENSE_CHARS: usize = 20000;

/// 저장소 `LICENSE` 전문(앞 2만 자). 못 읽거나 비었으면 SPDX 이름.
pub fn license_text(root: Option<&Path>) -> String {
    let Some(txt) = root.and_then(|r| std::fs::read_to_string(r.join("LICENSE")).ok()) else {
        return SPDX.into();
    };
    let txt: String = txt.chars().take(MAX_LICENSE_CHARS).collect();
    if txt.trim_matches(super::py_isspace).is_empty() { SPDX.into() } else { txt }
}

/// 파이썬 `f"{platform.system()}-{platform.machine()}"` 과 같은 모양.
pub fn platform() -> String {
    let os = match std::env::consts::OS {
        "macos" => "Darwin",
        "windows" => "Windows",
        "linux" => "Linux",
        other => other,
    };
    let arch = match (std::env::consts::OS, std::env::consts::ARCH) {
        ("windows", "x86_64") => "AMD64",
        ("windows", "aarch64") => "ARM64",
        ("macos", "aarch64") => "arm64",
        (_, a) => a,
    };
    format!("{os}-{arch}")
}

pub fn data(root: Option<&Path>, info: &ServerInfo) -> Value {
    json!({
        "app": {
            "name": APP_NAME, "author": AUTHOR, "email": EMAIL, "website": WEBSITE,
            "source": SOURCE, "license": SPDX, "copyright": COPYRIGHT,
            "license_text": license_text(root),
        },
        "server": {
            "version": info.version, "uptime": info.uptime.max(0.0), "pid": std::process::id(),
            "python": concat!("- (rust ", env!("CARGO_PKG_VERSION"), ")"),
            "platform": platform(),
        },
        "deps": [],
    })
}

/// 콘텐츠 탭을 모르는 클라가 보통 패널로 읽는 평문(정본 `fallback_lines`).
pub fn fallback_lines(_root: Option<&Path>, info: &ServerInfo, cols: usize) -> Vec<String> {
    let lines = [
        format!("{APP_NAME} {}", info.version),
        WEBSITE.to_owned(),
        SOURCE.to_owned(),
        format!("{AUTHOR} <{EMAIL}>"),
        format!("License: {SPDX} — {COPYRIGHT}"),
        String::new(),
    ];
    lines
        .into_iter()
        .map(|ln| {
            if ln.chars().count() <= cols {
                ln
            } else {
                let mut s: String = ln.chars().take(cols - 1).collect();
                s.push('…');
                s
            }
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn canon(name: &str) -> String {
        let src = include_str!("../../../../../../pytmuxlib/about.py");
        let line = src.lines().find(|l| l.starts_with(&format!("{name} = "))).expect(name);
        line.split_once(" = ").unwrap().1.trim_matches('"').to_owned()
    }

    #[test]
    fn the_constants_are_the_canons() {
        for (name, ours) in [
            ("APP_NAME", APP_NAME),
            ("AUTHOR", AUTHOR),
            ("EMAIL", EMAIL),
            ("WEBSITE", WEBSITE),
            ("SOURCE", SOURCE),
            ("SPDX", SPDX),
            ("COPYRIGHT", COPYRIGHT),
        ] {
            assert_eq!(canon(name), ours, "{name}");
        }
    }

    #[test]
    fn the_data_carries_the_license_text_from_the_repo() {
        let root = Path::new(env!("CARGO_MANIFEST_DIR")).ancestors().nth(3).unwrap();
        let info = ServerInfo { version: "v1".into(), uptime: 3.0 };
        let d = data(Some(root), &info);
        assert!(d["app"]["license_text"].as_str().unwrap().contains("MIT License"));
        assert_eq!(d["server"]["version"], "v1");
        assert_eq!(d["deps"], json!([]));
        assert_eq!(data(None, &info)["app"]["license_text"], "MIT");
    }

    #[test]
    fn the_fallback_fits_the_pane() {
        let info = ServerInfo { version: "v1".into(), uptime: 0.0 };
        let lines = fallback_lines(None, &info, 12);
        assert_eq!(lines[0], "pytmux v1");
        assert!(lines.iter().all(|l| l.chars().count() <= 12), "{lines:?}");
        assert!(lines[1].ends_with('…'));
    }
}
