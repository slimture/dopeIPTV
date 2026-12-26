//! Vad processorn klarar. Det läses av en gång, och de tunga stegen väljer
//! väg efter det. Vägarna ger exakt samma tal; den enkla är förlagan.
use std::sync::atomic::{AtomicU8, Ordering};

#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub enum Level {
    /// Det som alla processorer av sorten har, och inget skrivet för hand.
    Plain = 1,
    /// NEON, som alla processorer med aarch64 har.
    Neon = 2,
    /// SSSE3 och SSE4.1 på x86-64: processorer utan AVX2 från 2008 och framåt.
    /// Samma kärnor som för AVX2, byggda för register om 128 bitar (build.rs).
    Sse41 = 3,
    /// AVX2 på x86-64, och med det BMI1, BMI2 och LZCNT: de kom samtidigt,
    /// och den som saknar något av dem får gå vägen under.
    Avx2 = 4,
}

/// 0 betyder att ingen har frågat än.
static LEVEL: AtomicU8 = AtomicU8::new(0);

fn of(value: u8) -> Level {
    match value {
        2 => Level::Neon,
        3 => Level::Sse41,
        4 => Level::Avx2,
        _ => Level::Plain,
    }
}

/// Om den här processorn klarar vägen.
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

/// Alla vägar som processorn klarar, den enkla först och den bästa sist.
pub fn all() -> impl Iterator<Item = Level> {
    [Level::Plain, Level::Neon, Level::Sse41, Level::Avx2].into_iter().filter(|&level| has(level))
}

/// Det bästa som den här processorn klarar. I proven kan AV1_VAG=sse41
/// hålla det till SSE4.1, så att också den vägen prövas av allt.
pub fn best() -> Level {
    #[cfg(test)]
    if std::env::var_os("AV1_VAG").is_some_and(|way| way == "sse41") && has(Level::Sse41) {
        return Level::Sse41;
    }
    all().last().unwrap_or(Level::Plain)
}

/// Vägen som gäller nu.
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

/// Väljer väg för hela programmet: `None` är den bästa, och det som
/// processorn inte klarar blir den enkla. För prov och felsökning.
pub fn set(level: Option<Level>) {
    let level = match level {
        Some(level) if has(level) => level,
        Some(_) => Level::Plain,
        None => best(),
    };
    LEVEL.store(level as u8, Ordering::Relaxed);
}

/// Kör `body` med `k` som modulen med kärnor för vägen: `x86` för AVX2 och
/// `sse` för SSE4.1, som har samma funktioner. På andra vägar händer inget.
///
/// `level` ska komma ur `level()`, `best()` eller `all()`. Då har processorn
/// det som kärnorna kräver, och det är vad ett `unsafe` i `body` lutar sig mot.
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
