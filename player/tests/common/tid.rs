//! Time limits in the tests. PROVA_LANGSAM says how many times longer everything may
//! take, for a computer that is emulated by another.
pub fn times() -> f64 {
    std::env::var("PROVA_LANGSAM").ok().and_then(|v| v.parse().ok()).unwrap_or(1.0)
}

#[allow(dead_code)]
pub fn seconds(count: f64) -> std::time::Duration {
    std::time::Duration::from_secs_f64(count * times())
}

/// How long this thread has been computing. Waiting for a busy computer is not included,
/// except where the system does not say: then it is ordinary time since the first query.
#[allow(dead_code)]
#[cfg(target_vendor = "apple")]
pub fn busy() -> std::time::Duration {
    unsafe extern "C" {
        fn clock_gettime_nsec_np(clock: u32) -> u64;
    }
    // SAFETY: 16 is CLOCK_THREAD_CPUTIME_ID, which always exists.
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
