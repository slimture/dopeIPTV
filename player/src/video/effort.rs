//! Så mycket processortid avkodningen tar, oavsett hur många trådar den har och vad resten
//! av programmet gör. Varje tråd läser sin egen klocka efter varje arbete. Väntan räknas inte.
use std::cell::RefCell;
use std::sync::Arc;
use std::sync::atomic::{AtomicU64, Ordering};

/// Summan för en avkodare, i nanosekunder.
#[derive(Default)]
pub struct Effort(AtomicU64);

impl Effort {
    /// Det som har gått åt sedan förra frågan.
    pub fn take(&self) -> u64 {
        self.0.swap(0, Ordering::Relaxed)
    }
}

thread_local! {
    /// Vart trådens tid ska bokföras, och hur mycket den hade använt senast.
    static HERE: RefCell<Option<(Arc<Effort>, u64)>> = const { RefCell::new(None) };
}

/// Den här trådens tid bokförs från och med nu, om någon vill veta.
pub fn join(effort: Option<Arc<Effort>>) {
    HERE.set(effort.map(|effort| (effort, clock())));
}

/// Vart en ny tråd som avkodar åt den här ska bokföra sin tid.
pub fn here() -> Option<Arc<Effort>> {
    HERE.with_borrow(|here| here.as_ref().map(|here| here.0.clone()))
}

/// Tiden sedan sist var avkodning.
pub fn tick() {
    HERE.with_borrow_mut(|here| {
        if let Some((effort, last)) = here {
            let now = clock();
            effort.0.fetch_add(now.saturating_sub(std::mem::replace(last, now)), Ordering::Relaxed);
        }
    });
}

/// Tiden sedan sist var något annat.
pub fn skip() {
    HERE.with_borrow_mut(|here| here.iter_mut().for_each(|here| here.1 = clock()));
}

/// Processortiden som tråden har använt, i nanosekunder.
#[cfg(unix)]
fn clock() -> u64 {
    use std::ffi::{c_int, c_long};
    unsafe extern "C" {
        fn clock_gettime(clock: c_int, time: *mut [c_long; 2]) -> c_int;
    }
    /// CLOCK_THREAD_CPUTIME_ID.
    const THREAD: c_int = if cfg!(target_vendor = "apple") { 16 } else { 3 };
    let mut time = [0; 2];
    // SAFETY: `time` är en timespec: sekunder och nanosekunder.
    unsafe { clock_gettime(THREAD, &mut time) };
    time[0] as u64 * 1_000_000_000 + time[1] as u64
}

/// Windows egen tid för en tråd går i steg om upp till 16 ms, och avkodarens korta arbeten hamnar
/// mellan dem. Så här räknas processorns cykler i stället. Wine kan inte det, och får stegen.
#[cfg(windows)]
fn clock() -> u64 {
    static RATE: std::sync::OnceLock<Option<f64>> = std::sync::OnceLock::new();
    match RATE.get_or_init(|| cycles().and_then(|_| rate(|| cycles().unwrap_or(0)))) {
        Some(rate) => (cycles().unwrap_or(0) as f64 / rate) as u64,
        None => steps(),
    }
}

/// Så många gånger räknar `count` upp på en nanosekund, när tråden arbetar hela tiden. Det tar 2 ms.
/// Blir tråden avbruten räknar den för lite, så det högsta av några försök gäller.
#[cfg(any(windows, test))]
fn rate(count: impl Fn() -> u64) -> Option<f64> {
    let once = || {
        let (begun, first) = (std::time::Instant::now(), count());
        while begun.elapsed().as_micros() < 400 {
            std::hint::spin_loop();
        }
        count().saturating_sub(first) as f64 / begun.elapsed().as_nanos() as f64
    };
    Some((0..5).map(|_| once()).fold(0.0, f64::max)).filter(|&rate| rate > 0.0)
}

/// Processorns cykler i den här tråden, om systemet räknar dem.
#[cfg(windows)]
fn cycles() -> Option<u64> {
    use std::ffi::c_void;
    #[link(name = "kernel32", kind = "raw-dylib")]
    unsafe extern "system" {
        fn GetCurrentThread() -> *mut c_void;
        fn QueryThreadCycleTime(thread: *mut c_void, cycles: *mut u64) -> i32;
    }
    let mut cycles = 0;
    // SAFETY: ett tal att skriva till.
    (unsafe { QueryThreadCycleTime(GetCurrentThread(), &mut cycles) } != 0).then_some(cycles)
}

#[cfg(windows)]
fn steps() -> u64 {
    use std::ffi::c_void;
    #[link(name = "kernel32", kind = "raw-dylib")]
    unsafe extern "system" {
        fn GetCurrentThread() -> *mut c_void;
        fn GetThreadTimes(thread: *mut c_void, made: *mut [u32; 2], gone: *mut [u32; 2], kernel: *mut [u32; 2], user: *mut [u32; 2]) -> i32;
    }
    let mut times = [[0u32; 2]; 4];
    let [made, gone, kernel, user] = &mut times;
    // SAFETY: fyra FILETIME att skriva till.
    unsafe { GetThreadTimes(GetCurrentThread(), made, gone, kernel, user) };
    let whole = |[low, high]: [u32; 2]| u64::from(high) << 32 | u64::from(low);
    (whole(times[2]) + whole(times[3])) * 100
}

#[cfg(not(any(unix, windows)))]
fn clock() -> u64 {
    0
}

/// Låter allt annat gå före den här tråden. Trådarna som startas härifrån ärver det i Linux.
pub fn give_way() {
    #[cfg(any(target_os = "linux", target_os = "android"))]
    {
        unsafe extern "C" {
            fn setpriority(which: std::ffi::c_int, who: u32, value: std::ffi::c_int) -> std::ffi::c_int;
        }
        // SAFETY: noll är tråden själv. Går det inte är den redan så långt bak.
        unsafe { setpriority(0, 0, 10) };
    }
    #[cfg(target_vendor = "apple")]
    {
        unsafe extern "C" {
            fn pthread_set_qos_class_self_np(class: u32, relative: i32) -> i32;
        }
        // SAFETY: gäller bara tråden själv. 0x11 är QOS_CLASS_UTILITY.
        unsafe { pthread_set_qos_class_self_np(0x11, 0) };
    }
    #[cfg(windows)]
    {
        #[link(name = "kernel32", kind = "raw-dylib")]
        unsafe extern "system" {
            fn GetCurrentThread() -> *mut std::ffi::c_void;
            fn SetThreadPriority(thread: *mut std::ffi::c_void, level: i32) -> i32;
        }
        // SAFETY: gäller bara tråden själv. -2 är THREAD_PRIORITY_LOWEST.
        unsafe { SetThreadPriority(GetCurrentThread(), -2) };
    }
}

/// Gör arbetet i en egen tråd som låter allt annat gå före, och väntar på det. I Linux får en
/// tråd inte tillbaka sin plats, så den som senare ska mäta något får inte ha lämnat den.
pub fn behind<T: Send>(work: impl FnOnce() -> T + Send) -> T {
    std::thread::scope(|scope| {
        let work = scope.spawn(|| {
            give_way();
            work()
        });
        work.join().unwrap_or_else(|panic| std::panic::resume_unwind(panic))
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::{Duration, Instant};

    /// Arbetar så här länge, i trådens egen tid.
    fn work(ms: u64) {
        let start = clock();
        while clock() - start < ms * 1_000_000 {
            std::hint::spin_loop();
        }
    }

    #[test]
    fn raknar_arbete_i_alla_tradar_men_inte_vantan() {
        let effort = Arc::new(Effort::default());
        tick(); // Ingen vill veta än.
        join(Some(effort.clone()));
        work(20);
        skip();
        work(20);
        tick();
        let other = here();
        std::thread::spawn(move || {
            join(other);
            work(20);
            std::thread::sleep(Duration::from_millis(50));
            tick();
        })
        .join()
        .unwrap();
        join(None);
        let ms = effort.take() as f64 / 1e6;
        #[cfg(windows)]
        let coarse = cycles().is_none();
        #[cfg(not(windows))]
        let coarse = false;
        assert!((35.0..60.0).contains(&ms) || coarse, "{ms}");
        assert_eq!(effort.take(), 0);
        let begun = Instant::now();
        (0..100_000).for_each(|_| { clock(); });
        println!("MÄTT: en titt på trådens klocka tar {:.0} ns, grov: {coarse}", begun.elapsed().as_nanos() as f64 / 1e5);
    }

    /// Omräkningen för Windows, med en räknare som går 3,7 gånger så fort som trådens egen tid.
    #[test]
    #[cfg(unix)]
    fn cykler_blir_till_tid() {
        let found = rate(|| (clock() as f64 * 3.7) as u64).unwrap();
        assert!((3.5..3.75).contains(&found), "{found}");
        assert_eq!(rate(|| 7), None);
    }
}
