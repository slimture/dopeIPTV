//! Vilket steg avkodaren är i just nu, för mätning. Finns bara med
//! `--features steg`; annars blir det ingen kod alls. En annan tråd läser av
//! `now` med jämna mellanrum och räknar, se `tests/hevc_steg.rs`. Det gäller
//! en avkodare i taget, med en tråd.
#[cfg(feature = "steg")]
use std::sync::atomic::{AtomicU8, Ordering};

macro_rules! steps {
    ($($name:ident $text:literal,)*) => {
        #[derive(Clone, Copy)]
        #[allow(dead_code)]
        #[repr(u8)]
        pub(super) enum Step { $($name,)* }
        /// Stegens namn, i samma ordning som talen från `now`.
        #[cfg(feature = "steg")]
        pub const NAMES: &[&str] = &[$($text,)*];
    };
}

steps! {
    Outside "utanför skivdata",
    Reset "nollställning av bildens tabeller",
    Unescape "bort med skyddsbyte",
    Syntax "tolkning av träd och block",
    Coefficients "koefficienter",
    Vectors "rörelsevektorer",
    Motion "rörelse: runt kärnorna",
    Copy "rörelse: hela punkter, en lista",
    LumaWhole "filter ljus: hel punkt",
    LumaAcross "filter ljus: vågrätt",
    LumaDown "filter ljus: lodrätt",
    LumaBoth "filter ljus: båda",
    ChromaWhole "filter färg: hel punkt",
    ChromaAcross "filter färg: vågrätt",
    ChromaDown "filter färg: lodrätt",
    ChromaBoth "filter färg: båda",
    MixLuma "sammanvägning ljus",
    MixChroma "sammanvägning färg",
    Flat "rest: bara likström, och utan transform",
    Transform4 "omvandling 4x4",
    Transform8 "omvandling 8x8",
    Transform16 "omvandling 16x16",
    Transform32 "omvandling 32x32",
    Add "resten läggs på",
    Intra "inom bilden",
    Rows "bokföring efter varje träd",
    Strengths "kantfilter: styrkor",
    EdgeUpright "kantfilter ljus: lodräta kanter",
    EdgeLevel "kantfilter ljus: vågräta kanter",
    EdgeChroma "kantfilter färg",
    SaoAround "SAO: runt kärnan",
    SaoShift "SAO: kärnan",
}

#[cfg(feature = "steg")]
static NOW: AtomicU8 = AtomicU8::new(0);

/// Steget just nu, som plats i `NAMES`.
#[cfg(feature = "steg")]
pub fn now() -> usize {
    usize::from(NOW.load(Ordering::Relaxed))
}

/// Steget gäller tills det här släpps. Sedan gäller det förra igen.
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
