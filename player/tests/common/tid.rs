//! Tidsgränser i testerna. PROVA_LANGSAM säger hur många gånger längre allt får
//! ta, för en dator som härmas av en annan.
pub fn times() -> f64 {
    std::env::var("PROVA_LANGSAM").ok().and_then(|v| v.parse().ok()).unwrap_or(1.0)
}

#[allow(dead_code)]
pub fn seconds(count: f64) -> std::time::Duration {
    std::time::Duration::from_secs_f64(count * times())
}

/// Hur länge den här tråden har räknat. Väntan på en upptagen dator är inte med,
/// utom där systemet inte säger det: då är det vanlig tid sedan den första frågan.
#[allow(dead_code)]
#[cfg(target_vendor = "apple")]
pub fn busy() -> std::time::Duration {
    unsafe extern "C" {
        fn clock_gettime_nsec_np(clock: u32) -> u64;
    }
    // SAFETY: 16 är CLOCK_THREAD_CPUTIME_ID, som alltid finns.
    std::time::Duration::from_nanos(unsafe { clock_gettime_nsec_np(16) })
}

#[allow(dead_code)]
#[cfg(not(target_vendor = "apple"))]
pub fn busy() -> std::time::Duration {
    static START: std::sync::OnceLock<std::time::Instant> = std::sync::OnceLock::new();
    let told = std::fs::read_to_string("/proc/thread-self/schedstat").ok();
    let spent = told.and_then(|t| t.split(' ').next()?.parse().ok()).map(std::time::Duration::from_nanos);
    spent.unwrap_or_else(|| START.get_or_init(std::time::Instant::now).elapsed())
}
