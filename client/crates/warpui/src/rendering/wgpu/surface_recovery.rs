#[cfg(winit)]
use std::cell::Cell;

#[cfg(winit)]
use instant::{Duration, Instant};
use wgpu::SurfaceConfiguration;

use super::renderer::{Error, GetSurfaceTextureError, SurfaceConfigureError};

#[derive(Default)]
pub(super) struct SurfaceRecovery {
    #[cfg(winit)]
    needs_configure: Cell<bool>,
}

impl SurfaceRecovery {
    pub(super) fn resize(
        &self,
        config: &mut SurfaceConfiguration,
        size: (u32, u32),
        configure: impl FnOnce(&SurfaceConfiguration) -> Result<(), SurfaceConfigureError>,
    ) -> Result<(), SurfaceConfigureError> {
        if size.0 == 0 || size.1 == 0 || size == (config.width, config.height) {
            return Ok(());
        }

        let mut next = config.clone();
        (next.width, next.height) = size;
        configure(&next)?;
        *config = next;
        #[cfg(winit)]
        self.needs_configure.set(false);
        Ok(())
    }

    #[cfg(winit)]
    pub(super) fn acquire<T>(
        &self,
        configure: impl FnOnce() -> Result<(), SurfaceConfigureError>,
        acquire: impl FnOnce() -> Result<T, GetSurfaceTextureError>,
    ) -> Result<T, Error> {
        if self.needs_configure.get() {
            configure()?;
            self.needs_configure.set(false);
        }

        let result = acquire();
        if matches!(
            result,
            Err(GetSurfaceTextureError::Lost | GetSurfaceTextureError::Outdated)
        ) {
            self.needs_configure.set(true);
        }
        result.map_err(Error::from)
    }

    #[cfg(macos)]
    pub(super) fn acquire<T>(
        &self,
        configure: impl FnOnce() -> Result<(), SurfaceConfigureError>,
        mut acquire: impl FnMut() -> Result<T, GetSurfaceTextureError>,
    ) -> Result<T, Error> {
        // AppKit does not schedule a retry after a failed render.
        match acquire() {
            Err(GetSurfaceTextureError::Outdated) => {
                configure()?;
                acquire().map_err(Error::from)
            }
            result => result.map_err(Error::from),
        }
    }
}

/// Per-window deadline shared by surface retries and renderer recreation.
#[cfg(winit)]
#[derive(Default)]
pub(crate) struct RenderBackoff {
    pub(crate) retry_at: Option<Instant>,
    delay: Duration,
}

#[cfg(winit)]
impl RenderBackoff {
    pub(crate) fn ready(&self, now: Instant) -> bool {
        self.retry_at.is_none_or(|deadline| now >= deadline)
    }

    pub(crate) fn defer(&mut self, now: Instant) -> Instant {
        self.delay = (self.delay * 2).clamp(Duration::from_millis(16), Duration::from_secs(1));
        let deadline = now + self.delay;
        self.retry_at = Some(deadline);
        deadline
    }
}

#[cfg(all(test, winit))]
mod tests {
    use super::*;

    fn config() -> SurfaceConfiguration {
        SurfaceConfiguration {
            usage: wgpu::TextureUsages::RENDER_ATTACHMENT,
            format: wgpu::TextureFormat::Bgra8Unorm,
            color_space: wgpu::SurfaceColorSpace::Auto,
            width: 800,
            height: 600,
            present_mode: wgpu::PresentMode::Fifo,
            desired_maximum_frame_latency: 2,
            alpha_mode: wgpu::CompositeAlphaMode::Opaque,
            view_formats: vec![],
        }
    }

    #[test]
    fn pytmux_967_outdated_configures_on_next_frame_only() {
        let surface = SurfaceRecovery::default();
        let attempts = Cell::new(0);
        let result = surface.acquire(
            || panic!("configured on the failed frame"),
            || {
                attempts.set(attempts.get() + 1);
                Err::<(), _>(GetSurfaceTextureError::Outdated)
            },
        );
        assert!(matches!(
            result,
            Err(Error::SurfaceError(GetSurfaceTextureError::Outdated))
        ));
        assert_eq!(attempts.get(), 1);

        let configured = Cell::new(0);
        surface
            .acquire(
                || {
                    configured.set(configured.get() + 1);
                    Ok(())
                },
                || {
                    assert_eq!(configured.get(), 1);
                    Ok(())
                },
            )
            .unwrap();
        surface
            .acquire(|| panic!("configured twice"), || Ok(()))
            .unwrap();
    }

    #[test]
    fn pytmux_967_lost_increases_backoff_without_reacquiring() {
        let surface = SurfaceRecovery::default();
        let mut retry = RenderBackoff::default();
        let mut now = Instant::now();
        let mut configurations = 0;
        let mut acquisitions = 0;
        for (frame, delay_ms) in [16, 32, 64, 128, 256, 512, 1000, 1000]
            .into_iter()
            .enumerate()
        {
            assert!(retry.ready(now));
            let result = surface.acquire(
                || {
                    configurations += 1;
                    Ok(())
                },
                || {
                    acquisitions += 1;
                    Err::<(), _>(GetSurfaceTextureError::Lost)
                },
            );
            assert!(matches!(
                result,
                Err(Error::SurfaceError(GetSurfaceTextureError::Lost))
            ));
            assert_eq!(acquisitions, frame + 1);
            assert_eq!(configurations, frame);
            let deadline = retry.defer(now);
            assert_eq!(deadline - now, Duration::from_millis(delay_ms));
            assert!(!retry.ready(deadline - Duration::from_millis(1)));
            now = deadline;
        }
    }

    #[test]
    fn pytmux_967_duplicate_or_zero_size_never_configures() {
        let surface = SurfaceRecovery::default();
        let mut config = config();
        for size in [(800, 600), (0, 600), (800, 0), (800, 600)] {
            surface
                .resize(&mut config, size, |_| panic!("unnecessary configure"))
                .unwrap();
        }
        assert_eq!((config.width, config.height), (800, 600));
    }

    #[test]
    fn pytmux_967_failed_reconfigure_is_a_surface_configuration_error() {
        let surface = SurfaceRecovery::default();
        let _ = surface.acquire(
            || unreachable!(),
            || Err::<(), _>(GetSurfaceTextureError::Lost),
        );
        let result = surface.acquire(
            || {
                Err(SurfaceConfigureError::Error {
                    source: wgpu::Error::Validation {
                        source: Box::new(std::io::Error::other("injected error")),
                        description: "injected error".into(),
                    },
                    config: config(),
                })
            },
            || -> Result<(), _> { panic!("acquired after failed configure") },
        );
        assert!(matches!(result, Err(Error::SurfaceConfigureError(_))));
    }
}
