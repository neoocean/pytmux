//! pytmux 가 더한 시험(pytmux-665 · `client/PROVENANCE.md` §1) — 상류에는 없는 파일이다.
//!
//! Windows 에서 GL(WGL) 백엔드를 켜 두면 wgpu-hal 의 «WGL Instance Thread» 가 메시지를
//! 안 퍼내는 숨은 최상위 창을 쥐고 잠들어, UI 스레드가 `WM_INPUTLANGCHANGEREQUEST` 를
//! 처리하다 영원히 멈춘다. 그래서 Windows 기본 집합에서 GL 을 뺐다 — 이 시험들은 그
//! 집합이 다시 GL 을 품는 순간(상류 재임포트 · 손 실수) 운다.

use super::*;

#[test]
fn windows_default_backends_exclude_gl() {
    let backends = select_backends(None, true);
    assert!(
        !backends.contains(wgpu::Backends::GL),
        "Windows 기본 집합에 GL 이 있으면 WGL 인스턴스 스레드가 서고 \
         입력 언어 전환에서 UI 가 멈춘다(pytmux-665): {backends:?}"
    );
    // 빼는 것은 GL 하나뿐이다 — DX12(WARP 소프트웨어 어댑터 포함)와 Vulkan 은 남는다.
    assert!(backends.contains(wgpu::Backends::DX12), "{backends:?}");
    assert!(backends.contains(wgpu::Backends::VULKAN), "{backends:?}");
    assert_eq!(backends | wgpu::Backends::GL, wgpu::Backends::all());
}

#[test]
fn non_windows_default_backends_are_unchanged_from_upstream() {
    assert_eq!(select_backends(None, false), wgpu::Backends::all());
}

#[test]
fn wgpu_backend_env_override_is_respected_on_every_platform() {
    for windows in [true, false] {
        // 사용자가 GL 을 고르면 GL 이다(그때는 665 의 멈춤도 함께 돌아온다 — 고른 사람의 몫).
        assert_eq!(
            select_backends(Some(wgpu::Backends::GL), windows),
            wgpu::Backends::GL
        );
        assert_eq!(
            select_backends(Some(wgpu::Backends::DX12 | wgpu::Backends::GL), windows),
            wgpu::Backends::DX12 | wgpu::Backends::GL
        );
        assert_eq!(
            select_backends(Some(wgpu::Backends::DX12), windows),
            wgpu::Backends::DX12
        );
    }
}

#[test]
fn only_windows_startup_without_an_override_probes_dx12() {
    assert!(probe_dx12(true, true, None));
    assert!(!probe_dx12(false, true, None));
    assert!(!probe_dx12(true, false, None));
    for mask in [
        wgpu::Backends::DX12,
        wgpu::Backends::GL,
        wgpu::Backends::VULKAN,
        default_backends(true),
        wgpu::Backends::empty(),
    ] {
        assert!(!probe_dx12(true, true, Some(mask)));
        assert_eq!(select_backends(Some(mask), true), mask);
    }
}

#[test]
fn this_platform_instance_backends_follow_the_platform_default() {
    let source = include_str!("mod.rs");
    assert!(source.contains("let env = wgpu::Backends::from_env();"));
    assert!(source.contains("probe_dx12(cfg!(windows), startup, env)"));
    assert!(source.contains("backends: select_backends(env, cfg!(windows))"));
    assert!(source.contains("init_instances(display_handle, false)"));
}

/// 재임포트 오라클: 백엔드 집합을 고르는 자리는 `default_backends` 하나여야 한다.
/// 상류 원형은 `is_low_power_gpu_available` 이 `enumerate_adapters(Backends::all())` 를
/// 따로 박고 있었다 — 그 자리가 되살아나면 GL 이 다시 섞인다(실행 시험으로는 GPU 가
/// 있는 상자에서만 닿는 길이라 원문으로 잰다).
#[test]
fn only_default_backends_spells_backends_all() {
    let source = include_str!("mod.rs");
    let code_lines: Vec<&str> = source
        .lines()
        .filter(|line| {
            let trimmed = line.trim_start();
            !trimmed.starts_with("//") && trimmed.contains("Backends::all()")
        })
        .collect();
    assert_eq!(
        code_lines.len(),
        2,
        "`Backends::all()` 는 `default_backends` 의 두 갈래에만 있어야 한다: {code_lines:#?}"
    );
}
