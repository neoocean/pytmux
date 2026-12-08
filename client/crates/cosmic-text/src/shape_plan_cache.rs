#[cfg(not(feature = "std"))]
use hashbrown::hash_map::Entry;
#[cfg(feature = "std")]
use std::collections::hash_map::Entry;

use crate::{Font, FontFeature, HashMap};
#[cfg(not(feature = "std"))]
use alloc::vec::Vec;

/// Key for caching shape plans.
#[derive(Debug, Hash, PartialEq, Eq)]
struct ShapePlanKey {
    font_id: fontdb::ID,
    direction: rustybuzz::Direction,
    script: rustybuzz::Script,
    language: Option<rustybuzz::Language>,
    features: Vec<FontFeature>,
}

/// A helper structure for caching rustybuzz shape plans.
#[derive(Default)]
pub struct ShapePlanCache(HashMap<ShapePlanKey, rustybuzz::ShapePlan>);

impl ShapePlanCache {
    pub fn get(
        &mut self,
        font: &Font,
        buffer: &rustybuzz::UnicodeBuffer,
        features: &[FontFeature],
    ) -> &rustybuzz::ShapePlan {
        let key = ShapePlanKey {
            font_id: font.id(),
            direction: buffer.direction(),
            script: buffer.script(),
            language: buffer.language(),
            features: features.to_vec(),
        };
        match self.0.entry(key) {
            Entry::Occupied(occ) => occ.into_mut(),
            Entry::Vacant(vac) => {
                let ShapePlanKey {
                    direction,
                    script,
                    language,
                    features,
                    ..
                } = vac.key();
                let features: Vec<rustybuzz::Feature> = features
                    .iter()
                    .map(|f| {
                        rustybuzz::Feature::new(
                            rustybuzz::ttf_parser::Tag::from_bytes(&f.tag),
                            f.value,
                            ..,
                        )
                    })
                    .collect();
                let plan = rustybuzz::ShapePlan::new(
                    font.rustybuzz(),
                    *direction,
                    Some(*script),
                    language.as_ref(),
                    &features,
                );
                vac.insert(plan)
            }
        }
    }
}

impl core::fmt::Debug for ShapePlanCache {
    fn fmt(&self, f: &mut core::fmt::Formatter<'_>) -> core::fmt::Result {
        f.debug_tuple("ShapePlanCache").finish()
    }
}
