//! Windows 이진에 앱 아이콘을 리소스로 박는다 (pytmux-713).
//!
//! warpui 의 창 생성(`windowing/winit/window.rs`)이 `Icon::from_resource(IDI_ICON = 0x101)` 로
//! 창·작업표시줄 아이콘을 읽는데, 종전에는 그 리소스가 이진에 없어서 기본 아이콘이 떴다. 여기서
//! `assets/pytmux.ico` 를 같은 번호(257)의 ICON 리소스로 컴파일해 링커에 넘긴다 — 탐색기의
//! exe 아이콘도 같은 리소스(번호가 가장 작은 아이콘 그룹)에서 나온다.
//!
//! 새 크레이트를 들이지 않으려고(라이선스 경계·고지 게이트) Windows SDK 의 `rc.exe` 를 직접
//! 부른다. 못 찾으면 **경고만** 하고 아이콘 없이 빌드한다 — 아이콘 때문에 빌드가 막히면 안 된다.
//! 다른 OS 는 아무것도 안 한다(macOS `.icns` 는 번들을 만들 때 쓴다).
use std::env;
use std::path::{Path, PathBuf};
use std::process::Command;

fn main() {
    embed_runtime();
    let manifest = PathBuf::from(env::var("CARGO_MANIFEST_DIR").unwrap());
    let ico = manifest.join("assets").join("pytmux.ico");
    println!("cargo:rerun-if-changed=build.rs");
    println!("cargo:rerun-if-changed={}", ico.display());
    // 탐색이 한 번 실패해도 도구 자리가 바뀌면 다시 찾는다(안 그러면 낡은 «없음»을 재사용한다).
    for var in ["RC", "PATH", "ProgramFiles(x86)"] {
        println!("cargo:rerun-if-env-changed={var}");
    }
    if env::var("CARGO_CFG_TARGET_OS").as_deref() != Ok("windows")
        || env::var("CARGO_CFG_TARGET_ENV").as_deref() != Ok("msvc")
    {
        return;
    }
    let Some(rc) = find_rc() else {
        println!("cargo:warning=rc.exe 를 못 찾았다 — 앱 아이콘 없이 빌드한다(pytmux-713)");
        return;
    };
    let out = PathBuf::from(env::var("OUT_DIR").unwrap());
    let rc_file = out.join("app_icon.rc");
    let res_file = out.join("app_icon.res");
    // 0x101 = 257 = warpui `IDI_ICON`. rc.exe 는 .rc 를 ANSI 코드 페이지로 읽어 비 ASCII
    // 절대 경로를 못 연다 — ico 를 OUT_DIR 에 복사하고 그 자리에서 ASCII 이름으로 참조한다.
    if std::fs::copy(&ico, out.join("app_icon.ico")).is_err() {
        println!("cargo:warning=아이콘 복사 실패 — 앱 아이콘 없이 빌드한다(pytmux-713)");
        return;
    }
    std::fs::write(&rc_file, "257 ICON \"app_icon.ico\"\r\n").unwrap();
    let status = Command::new(&rc)
        .current_dir(&out)
        .args(["/nologo", "/fo"])
        .arg(&res_file)
        .arg(&rc_file)
        .status();
    match status {
        Ok(s) if s.success() => {
            println!("cargo:rustc-link-arg-bins={}", res_file.display());
        }
        other => {
            println!("cargo:warning=rc.exe 실패({other:?}) — 앱 아이콘 없이 빌드한다(pytmux-713)");
        }
    }
}

/// `RC` 환경변수 → PATH 의 rc.exe → Windows Kits 10 의 가장 새 SDK 순.
/// SDK 안에서는 **이 호스트가 돌릴 수 있는** 아키텍처 폴더를 차례로 본다
/// (ARM64 는 arm64 → x64 에뮬, x86 은 x86 만, 나머지는 x64).
fn find_rc() -> Option<PathBuf> {
    if let Ok(p) = env::var("RC") {
        let p = PathBuf::from(p);
        if p.is_file() {
            return Some(p);
        }
    }
    if let Ok(path) = env::var("PATH") {
        for dir in env::split_paths(&path) {
            let p = dir.join("rc.exe");
            if p.is_file() {
                return Some(p);
            }
        }
    }
    let root = env::var("ProgramFiles(x86)").unwrap_or_else(|_| r"C:\Program Files (x86)".into());
    let bin = Path::new(&root).join("Windows Kits").join("10").join("bin");
    // 빌드 스크립트는 호스트에서 돈다 — 호스트 아키텍처는 WOW64 를 감안해 W6432 를 먼저 본다.
    let host = env::var("PROCESSOR_ARCHITEW6432")
        .or_else(|_| env::var("PROCESSOR_ARCHITECTURE"))
        .unwrap_or_default()
        .to_ascii_uppercase();
    let archs: &[&str] = match host.as_str() {
        "ARM64" => &["arm64", "x64", "x86"],
        "X86" => &["x86"],
        _ => &["x64", "x86"],
    };
    let versions: Vec<PathBuf> = std::fs::read_dir(&bin).ok()?.flatten().map(|e| e.path()).collect();
    for arch in archs {
        let best = versions
            .iter()
            .map(|v| v.join(arch).join("rc.exe"))
            .filter(|c| c.is_file())
            .max();
        if best.is_some() {
            return best;
        }
    }
    None
}

/// 내장 서버 런타임(pytmux-739)을 `OUT_DIR/runtime.bin` 에 놓는다 — `main.rs` 가 그것을
/// `include_bytes!` 한다.
///
/// `PYTMUX_GUI_RUNTIME` 이 굽힌 덩어리(`client/scripts/build_runtime.py` 의 산출물)를 가리키면
/// 그것을, 아니면 **빈 파일**을 놓는다. 빈 파일 = 런타임 없는 이진(개발 빌드의 기본) —
/// `proto::bundle::register` 가 빈 조각을 무시한다. 개발 빌드마다 수십 MB 를 싣지 않으려고
/// 릴리스 스크립트만 이 변수를 세운다.
fn embed_runtime() {
    println!("cargo:rerun-if-env-changed=PYTMUX_GUI_RUNTIME");
    let out = PathBuf::from(env::var("OUT_DIR").unwrap()).join("runtime.bin");
    match env::var_os("PYTMUX_GUI_RUNTIME").filter(|v| !v.is_empty()) {
        Some(src) => {
            let src = PathBuf::from(src);
            println!("cargo:rerun-if-changed={}", src.display());
            // 지목했는데 없으면 **멈춘다** — 런타임 없는 이진이 릴리스로 조용히 나가면 그 이진은
            // pytmux 없는 상자에서 다시 막다른 길이 된다(pytmux-739 의 제보 그대로).
            std::fs::copy(&src, &out).unwrap_or_else(|e| {
                panic!("PYTMUX_GUI_RUNTIME={} 를 못 읽었다: {e}", src.display())
            });
        }
        None => {
            std::fs::write(&out, b"").unwrap();
        }
    }
}
