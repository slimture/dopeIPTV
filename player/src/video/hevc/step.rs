//! Which step the decoder is in right now, for measuring. Exists only with `--features steg`;
//! otherwise there is no code at all. Another thread reads `now` at regular intervals and
//! counts, see `tests/hevc_steg.rs`. It applies to one decoder at a time, with one thread.
#[cfg(feature = "steg")]
use std::sync::atomic::{AtomicU8, Ordering};

macro_rules! steps {
    ($($name:ident $text:literal,)*) => {
        #[derive(Clone, Copy)]
        #[allow(dead_code)]
        #[repr(u8)]
        pub(super) enum Step { $($name,)* }
        /// The names of the steps, in the same order as the numbers from `now`.
        #[cfg(feature = "steg")]
        pub const NAMES: &[&str] = &[$($text,)*];
    };
}

steps! {
    Outside "outside slice data",
    Reset "clearing the picture's tables",
    Unescape "removing emulation bytes",
    Syntax "parsing CTUs and blocks",
    Coefficients "coefficients",
    Vectors "motion vectors",
    Motion "motion: around the kernels",
    Copy "motion: whole pixels, one list",
    LumaWhole "luma filter: whole pixel",
    LumaAcross "luma filter: horizontal",
    LumaDown "luma filter: vertical",
    LumaBoth "luma filter: both",
    ChromaWhole "chroma filter: whole pixel",
    ChromaAcross "chroma filter: horizontal",
    ChromaDown "chroma filter: vertical",
    ChromaBoth "chroma filter: both",
    MixLuma "weighting luma",
    MixChroma "weighting chroma",
    Flat "residual: only DC, and without a transform",
    Transform4 "transform 4x4",
    Transform8 "transform 8x8",
    Transform16 "transform 16x16",
    Transform32 "transform 32x32",
    Add "the residual is added",
    Intra "intra",
    Rows "bookkeeping after each CTU",
    Strengths "deblocking: strengths",
    EdgeUpright "deblocking luma: vertical edges",
    EdgeLevel "deblocking luma: horizontal edges",
    EdgeChroma "deblocking chroma",
    SaoAround "SAO: around the kernel",
    SaoShift "SAO: the kernel",
}

#[cfg(feature = "steg")]
static NOW: AtomicU8 = AtomicU8::new(0);

/// The current step, as a position in `NAMES`.
#[cfg(feature = "steg")]
pub fn now() -> usize {
    usize::from(NOW.load(Ordering::Relaxed))
}

/// The step applies until this is dropped. Then the previous one applies again.
#[must_use]
pub(super) struct Inside(#[cfg(feature = "steg")] u8);

#[inline(always)]
pub(super) fn enter(_step: Step) -> Inside {
    Inside(
        #[cfg(feature = "steg")]
        {
            let before = NOW.load(Ordering::Relaxed);
            NOW.store(_step as u8, Ordering::Relaxed);
            before
        },
    )
}

#[cfg(feature = "steg")]
impl Drop for Inside {
    #[inline(always)]
    fn drop(&mut self) {
        NOW.store(self.0, Ordering::Relaxed);
    }
}
