use std::collections::HashMap;
use std::sync::atomic::{AtomicUsize, Ordering};

use anyhow::Result;
use ordered_float::OrderedFloat;
use pathfinder_geometry::rect::{RectF, RectI};
use pathfinder_geometry::vector::{Vector2F, Vector2I};

use crate::fonts::{RasterizedGlyph, SubpixelAlignment, canvas};
use crate::rendering;
use crate::rendering::atlas::{self, AllocatedRegion, TextureId};
use crate::scene::GlyphKey;

const ATLAS_SIZE: usize = 1024;

/// pytmux-1003: atlas pages kept across frames (1024² RGBA8 = 4 MiB each → 32 MiB).
///
/// Nothing ever evicted a glyph, so drawing ever-new glyphs grew the atlas without bound
/// (measured 1 → 24 pages · 96 MiB). Once a frame has pushed the page count past this cap,
/// the next frame starts from an empty atlas and re-rasterizes only what it draws. A single
/// frame may still exceed the cap — glyph locations handed out within a frame stay valid
/// until that frame is submitted, so the reset only ever happens at a frame boundary.
pub(crate) const MAX_RETAINED_ATLAS_PAGES: usize = 8;

/// Bumped by [`invalidate_glyph_atlases`]; each cache resets at its next frame boundary
/// when it sees a generation it has not seen (pytmux-1003 · reclaim glyphs of an old font
/// size after the GUI's font scale changes).
static GLYPH_ATLAS_GENERATION: AtomicUsize = AtomicUsize::new(0);

/// Asks every glyph cache to start its next frame from an empty atlas.
pub fn invalidate_glyph_atlases() {
    GLYPH_ATLAS_GENERATION.fetch_add(1, Ordering::Relaxed);
}

/// Callback to create a texture at a given size.
type CreateTextureCallback<'a, T> = dyn Fn(usize) -> T + 'a;

/// Callback to insert [`RasterizedGlyph`] at a region identified by [`AllocatedRegion`] into a
/// texture, `T`.
type InsertIntoTextureCallback<'a, T> = dyn Fn(AllocatedRegion, &RasterizedGlyph, &mut T) + 'a;

/// Callback to compute the bounds of a glyph when rasterized.
pub(crate) type GlyphRasterBoundsFn<'a> =
    dyn Fn(GlyphKey, Vector2F, &rendering::GlyphConfig) -> Result<RectI> + 'a;

/// Callback to rasterize a glyph.
pub(crate) type RasterizeGlyphFn<'a> = dyn Fn(
        GlyphKey,
        Vector2F,
        SubpixelAlignment,
        &rendering::GlyphConfig,
        canvas::RasterFormat,
    ) -> Result<RasterizedGlyph>
    + 'a;

/// A cache that caches glyphs in a texture atlas.  
pub struct GlyphCache<Texture> {
    textures: Vec<Texture>,
    cache: HashMap<GlyphCacheKey, GlyphTextureOffset>,
    glyph_config: rendering::GlyphConfig,
    atlas_manager: atlas::Manager,
    generation: usize,
}

#[derive(Hash, PartialEq, Eq)]
struct GlyphCacheKey {
    glyph_key: GlyphKey,
    scale_factor: OrderedFloat<f32>,
    subpixel_alignment: SubpixelAlignment,
}

impl GlyphCacheKey {
    fn new(glyph_key: GlyphKey, scale_factor: f32, subpixel_alignment: SubpixelAlignment) -> Self {
        GlyphCacheKey {
            glyph_key,
            scale_factor: scale_factor.into(),
            subpixel_alignment,
        }
    }
}

/// A glyph within a texture atlas.
#[derive(Copy, Debug, Clone)]
pub(crate) struct GlyphTextureOffset {
    pub texture_id: TextureId,
    pub allocated_region: AllocatedRegion,
    pub raster_bounds: RectF,
    pub is_emoji: bool,
}

impl<Texture> GlyphCache<Texture> {
    pub(crate) fn new(glyph_config: rendering::GlyphConfig) -> Self {
        GlyphCache {
            textures: Vec::new(),
            cache: HashMap::new(),
            glyph_config,
            atlas_manager: atlas::Manager::new(ATLAS_SIZE),
            generation: GLYPH_ATLAS_GENERATION.load(Ordering::Relaxed),
        }
    }

    /// Called once at the start of every frame, before any glyph is looked up.
    pub(crate) fn update_config(&mut self, glyph_config: &rendering::GlyphConfig) {
        // If the glyph rendering configuration has changed, blow away the cache
        // and replace ourself with a new one. pytmux-1003: so do a page count over the
        // cap and an invalidation request (font scale change) — this is the frame
        // boundary, so no location handed out earlier is still in use.
        let generation = GLYPH_ATLAS_GENERATION.load(Ordering::Relaxed);
        if *glyph_config != self.glyph_config
            || self.textures.len() > MAX_RETAINED_ATLAS_PAGES
            || generation != self.generation
        {
            if self.textures.len() > MAX_RETAINED_ATLAS_PAGES {
                log::debug!(
                    target: "glyph_atlas",
                    "glyph atlas reset: {} pages > cap {MAX_RETAINED_ATLAS_PAGES}",
                    self.textures.len()
                );
            }
            *self = GlyphCache::new(*glyph_config);
        }
    }

    /// Number of atlas pages (textures) currently allocated.
    #[cfg(test)]
    pub(crate) fn page_count(&self) -> usize {
        self.textures.len()
    }

    /// Returns the texture identified by [`TextureId`].
    pub(crate) fn texture(&self, texture_id: &TextureId) -> Option<&Texture> {
        self.textures.get(texture_id.as_usize())
    }

    /// Returns a [`GlyphTextureOffset`] identified by [`GlyphKey`]. If the [`GlyphKey`] has not
    /// been previously cached, the glyph is rasterized and inserted into the texture via the
    /// `insert_into_texture` callback. If a new texture needs to be created (since a previous
    /// texture is now fill), the `create_texture` callback is called to construct a new texture
    /// atlas.
    #[allow(clippy::too_many_arguments)]
    pub(crate) fn get(
        &mut self,
        glyph_key: GlyphKey,
        scale_factor: f32,
        subpixel_alignment: SubpixelAlignment,
        create_texture: &CreateTextureCallback<'_, Texture>,
        insert_into_texture: &InsertIntoTextureCallback<'_, Texture>,
        raster_bounds_fn: &GlyphRasterBoundsFn<'_>,
        rasterize_glyph_fn: &RasterizeGlyphFn<'_>,
    ) -> Result<Option<GlyphTextureOffset>> {
        let cache_key = GlyphCacheKey::new(glyph_key, scale_factor, subpixel_alignment);

        match self.cache.get(&cache_key) {
            None => {
                let bounds =
                    raster_bounds_fn(glyph_key, Vector2F::splat(scale_factor), &self.glyph_config)?;

                if bounds.size() == Vector2I::zero() {
                    return Ok(None);
                }

                let rasterized_glyph = rasterize_glyph_fn(
                    glyph_key,
                    Vector2F::splat(scale_factor),
                    subpixel_alignment,
                    &self.glyph_config,
                    crate::fonts::canvas::RasterFormat::Rgba32,
                )?;

                let texture_offset = self.atlas_manager.insert(rasterized_glyph.canvas.size)?;
                let idx = texture_offset.texture_id.as_usize();
                if idx >= self.textures.len() {
                    self.textures
                        .resize_with(idx + 1, || create_texture(ATLAS_SIZE));
                }
                let texture = &mut self.textures[idx];
                insert_into_texture(texture_offset.allocated_region, &rasterized_glyph, texture);

                let glyph_texture_offset = GlyphTextureOffset {
                    texture_id: texture_offset.texture_id,
                    raster_bounds: bounds.to_f32(),
                    is_emoji: rasterized_glyph.is_emoji,
                    allocated_region: texture_offset.allocated_region,
                };

                self.cache.insert(cache_key, glyph_texture_offset);
                Ok(Some(glyph_texture_offset))
            }
            Some(gto) => Ok(Some(*gto)),
        }
    }
}

#[cfg(test)]
mod tests {
    //! pytmux-1003 — GPU 없이 캐시만 잰다(텍스처 자리에 `()`).
    use super::*;
    use crate::fonts::FontId;
    use std::cell::Cell;

    /// 세대 번호가 프로세스 전역이라 병렬로 돌면 무효화가 다른 시험의 캐시를 비운다 — 한 줄로 돈다.
    #[test]
    fn glyph_atlas_cap_and_invalidation() {
        the_atlas_stops_growing_past_the_cap_at_the_next_frame();
        many_distinct_glyphs_over_many_frames_stay_bounded();
        invalidating_reclaims_old_font_size_glyphs_at_the_next_frame();
    }

    /// 600×600 글리프는 1024² 장에 하나씩만 들어간다 — 글리프 수 = 장 수.
    const BIG: i32 = 600;

    fn key(id: u32, size: f32) -> GlyphKey {
        GlyphKey { glyph_id: id, font_id: FontId(0), font_size: size.into() }
    }

    /// 글리프 하나를 캐시에서 얻고, 래스터가 돌았으면 `rasters` 를 센다.
    fn get(cache: &mut GlyphCache<()>, k: GlyphKey, rasters: &Cell<usize>) -> GlyphTextureOffset {
        let bounds = |_: GlyphKey, _: Vector2F, _: &rendering::GlyphConfig| {
            Ok(RectI::new(Vector2I::zero(), Vector2I::splat(BIG)))
        };
        let raster = |_: GlyphKey, _: Vector2F, _: SubpixelAlignment, _: &rendering::GlyphConfig,
                      _: canvas::RasterFormat| {
            rasters.set(rasters.get() + 1);
            Ok(RasterizedGlyph {
                canvas: canvas::Canvas {
                    pixels: Vec::new(),
                    size: Vector2I::splat(BIG),
                    row_stride: 0,
                    format: canvas::RasterFormat::Rgba32,
                },
                is_emoji: false,
            })
        };
        cache
            .get(k, 1.0, SubpixelAlignment::new(Vector2F::zero()), &|_| (), &|_, _, _| {},
                 &bounds, &raster)
            .unwrap()
            .expect("크기가 있는 글리프")
    }

    fn the_atlas_stops_growing_past_the_cap_at_the_next_frame() {
        let cfg = rendering::GlyphConfig::default();
        let mut cache = GlyphCache::<()>::new(cfg);
        let rasters = Cell::new(0);
        // 상한까지는 프레임을 넘겨도 그대로 남는다 — 다시 그려도 래스터가 안 돈다.
        cache.update_config(&cfg);
        for i in 0..MAX_RETAINED_ATLAS_PAGES as u32 {
            get(&mut cache, key(i, 12.0), &rasters);
        }
        assert_eq!(cache.page_count(), MAX_RETAINED_ATLAS_PAGES);
        cache.update_config(&cfg);
        assert_eq!(cache.page_count(), MAX_RETAINED_ATLAS_PAGES, "상한 안에서 비웠다");
        let before = rasters.get();
        get(&mut cache, key(0, 12.0), &rasters);
        assert_eq!(rasters.get(), before, "상한 안의 글리프를 다시 래스터했다");
        // 한 프레임 안에서는 상한을 넘을 수 있고, 앞서 준 자리는 그 프레임 동안 유효하다.
        let first = get(&mut cache, key(0, 12.0), &rasters);
        let over = get(&mut cache, key(999, 12.0), &rasters);
        assert_eq!(cache.page_count(), MAX_RETAINED_ATLAS_PAGES + 1);
        assert_eq!(get(&mut cache, key(0, 12.0), &rasters).texture_id.as_usize(),
                   first.texture_id.as_usize(), "프레임 중간에 자리가 바뀌었다");
        assert!(over.texture_id.as_usize() >= MAX_RETAINED_ATLAS_PAGES);
        // 다음 프레임 경계에서 비운다 — 다시 그리는 글리프는 새로 래스터되고 0 장부터다.
        cache.update_config(&cfg);
        assert_eq!(cache.page_count(), 0, "상한을 넘긴 아틀라스를 안 비웠다");
        let again = get(&mut cache, key(999, 12.0), &rasters);
        assert_eq!(again.texture_id.as_usize(), 0);
        assert_eq!(cache.page_count(), 1);
    }

    fn many_distinct_glyphs_over_many_frames_stay_bounded() {
        // 서로 다른 글자를 계속 그리는 조건(실측 1 → 24장)을 줄인 것: 프레임마다 3자씩 200 프레임.
        let cfg = rendering::GlyphConfig::default();
        let mut cache = GlyphCache::<()>::new(cfg);
        let rasters = Cell::new(0);
        let mut peak = 0;
        for frame in 0..200u32 {
            cache.update_config(&cfg);
            for j in 0..3 {
                get(&mut cache, key(frame * 3 + j, 12.0), &rasters);
            }
            peak = peak.max(cache.page_count());
        }
        assert!(peak <= MAX_RETAINED_ATLAS_PAGES + 3, "장 수가 상한을 벗어났다: {peak}");
    }

    fn invalidating_reclaims_old_font_size_glyphs_at_the_next_frame() {
        let cfg = rendering::GlyphConfig::default();
        let mut cache = GlyphCache::<()>::new(cfg);
        let rasters = Cell::new(0);
        cache.update_config(&cfg);
        get(&mut cache, key(1, 12.0), &rasters);
        assert_eq!(cache.page_count(), 1);
        invalidate_glyph_atlases();
        cache.update_config(&cfg);
        assert_eq!(cache.page_count(), 0, "글자 크기를 바꾼 뒤 옛 글리프가 남았다");
        // 요청은 한 번만 소비된다 — 다음 프레임에는 다시 비우지 않는다.
        get(&mut cache, key(1, 14.0), &rasters);
        cache.update_config(&cfg);
        assert_eq!(cache.page_count(), 1);
    }
}
