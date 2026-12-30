//! What the processor supports. It is read once, and the heavy steps choose
//! a path from it. The paths give exactly the same numbers; the plain one is the reference.
use std::sync::atomic::{AtomicU8, Ordering};

#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub enum Level {
    /// What all processors of the kind have, and nothing written by hand.
    Plain = 1,
    /// NEON, which all aarch64 processors have.
    Neon = 2,
    /// SSSE3 and SSE4.1 on x86-64: processors without AVX2 from 2008 onward.
    /// The same kernels as for AVX2, built for 128-bit registers (build.rs).
    Sse41 = 3,
    /// AVX2 on x86-64, and with it BMI1, BMI2 and LZCNT: they came at the same time,
    /// and one that lacks any of them takes the path below.
    Avx2 = 4,
}

/// 0 means that no one has asked yet.
static LEVEL: AtomicU8 = AtomicU8::new(0);

fn of(value: u8) -> Level {
    match value {
        2 => Level::Neon,
        3 => Level::Sse41,
        4 => Level::Avx2,
        _ => Level::Plain,
    }
}

/// Whether this processor supports the path.
pub fn has(level: Level) -> bool {
    #[cfg(target_arch = "x86_64")]
    {
        use std::arch::is_x86_feature_detected as has;
        let sse = has!("ssse3") && has!("sse4.1");
        match level {
            Level::Sse41 => return sse,
            Level::Avx2 => return sse && has!("avx2") && has!("bmi1") && has!("bmi2") && has!("lzcnt"),
            _ => {}
        }
    }
    level == Level::Plain || (level == Level::Neon && cfg!(target_arch = "aarch64"))
}

/// All paths that the processor supports, the plain one first and the best last.
pub fn all() -> impl Iterator<Item = Level> {
    [Level::Plain, Level::Neon, Level::Sse41, Level::Avx2].into_iter().filter(|&level| has(level))
}

/// The best that this processor supports. In the tests AV1_VAG=sse41 can
/// hold it to SSE4.1, so that everything tests that path too.
pub fn best() -> Level {
    #[cfg(test)]
    if std::env::var_os("AV1_VAG").is_some_and(|way| way == "sse41") && has(Level::Sse41) {
        return Level::Sse41;
    }
    all().last().unwrap_or(Level::Plain)
}

/// The path that applies now.
#[inline]
pub fn level() -> Level {
    match LEVEL.load(Ordering::Relaxed) {
        0 => {
            let level = best();
            LEVEL.store(level as u8, Ordering::Relaxed);
            level
        }
        value => of(value),
    }
}

/// Chooses the path for the whole program: `None` is the best, and what
/// the processor does not support becomes the plain one. For tests and debugging.
pub fn set(level: Option<Level>) {
    let level = match level {
        Some(level) if has(level) => level,
        Some(_) => Level::Plain,
        None => best(),
    };
    LEVEL.store(level as u8, Ordering::Relaxed);
}

/// Runs `body` with `k` as the module with kernels for the path: `x86` for AVX2 and
/// `sse` for SSE4.1, which has the same functions. On other paths nothing happens.
///
/// `level` must come from `level()`, `best()` or `all()`. Then the processor has
/// what the kernels require, and that is what an `unsafe` in `body` relies on.
#[cfg(target_arch = "x86_64")]
macro_rules! on_x86 {
    ($level:expr, $k:ident => $body:expr) => {
        match $level {
            $crate::video::av1::cpu::Level::Avx2 => {
                use x86 as $k;
                $body
            }
            $crate::video::av1::cpu::Level::Sse41 => {
                use sse as $k;
                $body
            }
            _ => {}
        }
    };
}
#[cfg(target_arch = "x86_64")]
pub(super) use on_x86;

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn valet_är_något_processorn_klarar() {
        let best = best();
        assert!(all().any(|one| one == level()));
        #[cfg(target_arch = "x86_64")]
        assert_ne!(best, Level::Neon);
        #[cfg(target_arch = "aarch64")]
        assert_eq!(best, Level::Neon);
    }
}
