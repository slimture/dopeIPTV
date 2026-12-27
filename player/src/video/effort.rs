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

/// Windows räknar i steg om upp till 16 ms, men det jämnar ut sig på några sekunder.
#[cfg(windows)]
fn clock() -> u64 {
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
        assert!((35.0..60.0).contains(&ms) || cfg!(windows), "{ms}");
        assert_eq!(effort.take(), 0);
        let begun = Instant::now();
        (0..100_000).for_each(|_| { clock(); });
        println!("MÄTT: en titt på trådens klocka tar {:.0} ns", begun.elapsed().as_nanos() as f64 / 1e5);
    }
}
