//! 콘텐츠 탭 kind 의 서버 쪽 — 정본 `pytmuxlib/content.py` 의 내장 kind 둘(pytmux-1065).
//!
//! kind 하나는 «제목 · 서버 자료(`request_content` 회신) · 폴백 글(콘텐츠 탭을 모르는 클라와
//! `capture-pane` 이 읽는 평문)» 셋을 준다. 정본은 provider 를 등록부에 거는데, 여기서는 내장
//! 둘뿐이라 이름으로 고른다. 종전에는 셋 다 비어 있어 `open_content` 가 「알 수 없는 콘텐츠
//! 종류」로 답했다(2026-12-25 동등성 대조 pytmux-1064·1067).
//!
//! 값의 출처는 정본과 같은 **저장소 파일**이다(`LICENSE` · `docs/landing/changes.html`) — 자리는
//! [`project_dir`] 가 찾는다.

pub mod about;
pub mod releasenotes;

use std::path::{Path, PathBuf};

use serde_json::{Map, Value};

use crate::features::blocks::launch::ENV_LIB_DIR;

/// 이 서버가 아는 kind 의 탭 이름. 모르면 `None`(정본 `content.get` 이 None).
pub fn title(kind: &str) -> Option<&'static str> {
    match kind {
        about::KIND => Some(about::KIND),
        releasenotes::KIND => Some(releasenotes::KIND),
        _ => None,
    }
}

/// 서버가 자기를 소개할 값(about 의 `server` 칸 · 폴백 글).
#[derive(Clone, Debug)]
pub struct ServerInfo {
    pub version: String,
    pub uptime: f64,
}

/// kind 의 서버 자료.
pub fn data(kind: &str, info: &ServerInfo) -> Option<Map<String, Value>> {
    let root = project_dir();
    let v = match kind {
        about::KIND => about::data(root.as_deref(), info),
        releasenotes::KIND => releasenotes::data(root.as_deref()),
        _ => return None,
    };
    v.as_object().cloned()
}

/// kind 의 폴백 글(제어문자를 걷고 `cols` 폭에 맞춘 줄들). 모르는 kind 는 빈 목록.
pub fn fallback_lines(kind: &str, info: &ServerInfo, cols: u16) -> Vec<String> {
    let root = project_dir();
    // 정본 `max(10, int(cols or 80))` — 0 은 «모른다» 라 80 이다.
    let cols = if cols == 0 { 80 } else { usize::from(cols.max(10)) };
    let lines = match kind {
        about::KIND => about::fallback_lines(root.as_deref(), info, cols),
        releasenotes::KIND => releasenotes::fallback_lines(root.as_deref(), cols),
        _ => Vec::new(),
    };
    let lines = if lines.is_empty() { title(kind).map(|t| vec![t.to_owned()]).unwrap_or_default() } else { lines };
    lines.into_iter().map(|ln| ln.chars().filter(|c| !is_c0_c1(*c)).collect()).collect()
}

/// 폴백 글을 패널 화면에 부을 바이트(정본 `_content_feed_fallback`): 화면을 지우고 줄마다 CRLF.
pub fn fallback_bytes(lines: &[String]) -> Vec<u8> {
    format!("\x1b[2J\x1b[H{}", lines.join("\r\n")).into_bytes()
}

fn is_c0_c1(c: char) -> bool {
    (c as u32) < 0x20 || (0x7f..=0x9f).contains(&(c as u32))
}

/// 저장소 뿌리 — 정본 `about.PROJECT_DIR`(= `pytmuxlib/` 의 부모). 런처가 실어 준
/// `PYTMUX_LIB_DIR` 의 부모 → 실행 파일의 조상 중 `pytmuxlib/` 를 가진 첫 자리.
pub fn project_dir() -> Option<PathBuf> {
    let lib = std::env::var_os(ENV_LIB_DIR).filter(|d| !d.is_empty()).map(PathBuf::from);
    let exe = std::env::current_exe().ok();
    locate(lib.as_deref(), exe.as_deref())
}

fn locate(lib: Option<&Path>, exe: Option<&Path>) -> Option<PathBuf> {
    let given = lib.and_then(Path::parent).filter(|d| d.join("pytmuxlib").is_dir()).map(Path::to_path_buf);
    given.or_else(|| {
        exe?.ancestors().skip(1).find(|a| a.join("pytmuxlib").is_dir()).map(Path::to_path_buf)
    })
}

/// 파이썬 `str.isspace()`.
pub(crate) fn py_isspace(c: char) -> bool {
    c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c)
}

/// 파이썬 `" ".join(s.split())`.
pub(crate) fn squash(s: &str) -> String {
    s.split(py_isspace).filter(|w| !w.is_empty()).collect::<Vec<_>>().join(" ")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_two_builtin_kinds_have_titles_and_nothing_else_does() {
        assert_eq!(title("about"), Some("about"));
        assert_eq!(title("release-note"), Some("release-note"));
        assert_eq!(title("settings"), None);
    }

    #[test]
    fn the_project_dir_is_found_from_the_lib_dir_or_the_executable() {
        let tmp = std::env::temp_dir().join(format!("pytmux-content-{}", std::process::id()));
        let lib = tmp.join("pytmuxlib");
        std::fs::create_dir_all(lib.join("x")).unwrap();
        assert_eq!(locate(Some(&lib), None).as_deref(), Some(tmp.as_path()));
        let exe = tmp.join("client").join("build").join("srv");
        assert_eq!(locate(None, Some(&exe)).as_deref(), Some(tmp.as_path()));
        assert_eq!(locate(Some(&tmp.join("nowhere").join("pytmuxlib")), None), None);
        let _ = std::fs::remove_dir_all(&tmp);
    }

    #[test]
    fn whitespace_squashes_like_python_split() {
        assert_eq!(squash("  a \n\tb\u{a0}c\u{1f}d  "), "a b c d");
        assert_eq!(squash(""), "");
    }
}
