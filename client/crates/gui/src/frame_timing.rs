use std::path::Path;
use warpui::frame_timing::{FrameTimings, Summary};

/// 덤프용 GPU readback이 측정에 끼기 전에 호출한다.
pub(super) fn save(path: &Path, timing: Option<&FrameTimings>) -> std::io::Result<()> {
    let samples = timing
        .ok_or_else(|| std::io::Error::other("window has no frame timings"))?
        .snapshot();
    let names = [
        "build",
        "layout",
        "acquire",
        "submit",
        "present",
        "input_to_present",
    ];
    let stages: serde_json::Map<_, _> = names
        .into_iter()
        .zip(samples)
        .map(|(name, sample)| {
            let Summary {
                count,
                median_ms,
                p95_ms,
                max_ms,
            } = sample;
            (
                name.to_owned(),
                serde_json::json!({
                    "count": count, "median_ms": median_ms, "p95_ms": p95_ms, "max_ms": max_ms,
                }),
            )
        })
        .collect();
    std::fs::write(path, serde_json::to_vec_pretty(&stages)?)
}

#[cfg(test)]
mod tests {
    fn in_order(mut source: &str, markers: &[&str]) {
        for marker in markers {
            source = source
                .split_once(marker)
                .unwrap_or_else(|| panic!("missing or out of order: {marker}"))
                .1;
        }
    }

    #[test]
    fn stage_boundaries_surround_the_real_frame_operations() {
        in_order(
            include_str!("../../warpui_core/src/core/app.rs"),
            &[
                "let build_start =",
                "presenter.invalidate(invalidation, self);",
                "let build =",
                "let layout_start =",
                "scene = presenter.build_scene(",
                "timings.built_scene(",
            ],
        );
        in_order(
            include_str!("../../warpui_core/src/presenter.rs"),
            &[
                "match app.render_view(",
                "self.layout(",
                "self.after_layout(",
                "self.paint(",
            ],
        );
        in_order(
            include_str!("../../warpui/src/rendering/wgpu/renderer.rs"),
            &[
                "let prepare_start =",
                "Frame::new(",
                "let acquire_start =",
                "resources.get_surface_texture()?",
                "let encode_start =",
                "frame.draw(",
                "queue.submit(",
                "let submit =",
                "let start = Instant::now()",
                "queue.present(surface_texture);",
                "let end = Instant::now()",
            ],
        );
        in_order(
            include_str!("../../warpui/src/windowing/winit/window.rs"),
            &[
                "let presented = renderer.render_timed(",
                "if let Some(frame) = presented",
                "self.timings.presented(frame)",
            ],
        );
    }
}
