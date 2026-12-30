//! How much CPU time the decoding takes, no matter how many threads it has and what the rest
//! of the program does. Every thread reads its own clock after every piece of work. Waiting does not count.
use std::cell::RefCell;
use std::sync::Arc;
use std::sync::atomic::{AtomicU64, Ordering};

/// The sum for a decoder, in nanoseconds.
#[derive(Default)]
pub struct Effort(AtomicU64);

impl Effort {
    /// What has been spent since the previous call.
    pub fn take(&self) -> u64 {
        self.0.swap(0, Ordering::Relaxed)
    }
}

thread_local! {
    /// Where the thread's time is to be recorded, and how much it had used last time.
    static HERE: RefCell<Option<(Arc<Effort>, u64)>> = const { RefCell::new(None) };
}

/// The time of this thread is recorded from now on, if anybody wants to know.
pub fn join(effort: Option<Arc<Effort>>) {
    HERE.set(effort.map(|effort| (effort, clock())));
}

/// Where a new thread that decodes for this one is to record its time.
pub fn here() -> Option<Arc<Effort>> {
    HERE.with_borrow(|here| here.as_ref().map(|here| here.0.clone()))
}

/// The time since the last call was decoding.
pub fn tick() {
    HERE.with_borrow_mut(|here| {
        if let Some((effort, last)) = here {
            let now = clock();
            effort.0.fetch_add(now.saturating_sub(std::mem::replace(last, now)), Ordering::Relaxed);
        }
    });
}

/// The time since the last call was something else.
pub fn skip() {
    HERE.with_borrow_mut(|here| here.iter_mut().for_each(|here| here.1 = clock()));
}

/// The CPU time that the thread has used, in nanoseconds.
#[cfg(unix)]
fn clock() -> u64 {
    use std::ffi::{c_int, c_long};
    unsafe extern "C" {
        fn clock_gettime(clock: c_int, time: *mut [c_long; 2]) -> c_int;
    }
    /// CLOCK_THREAD_CPUTIME_ID.
    const THREAD: c_int = if cfg!(target_vendor = "apple") { 16 } else { 3 };
    let mut time = [0; 2];
    // SAFETY: `time` is a timespec: seconds and nanoseconds.
    unsafe { clock_gettime(THREAD, &mut time) };
    time[0] as u64 * 1_000_000_000 + time[1] as u64
}

/// Windows' own time for a thread goes in steps of up to 16 ms, and the decoder's short pieces of work
/// fall between them. This counts the processor's cycles instead. Wine cannot do that, and gets the steps.
#[cfg(windows)]
fn clock() -> u64 {
    static RATE: std::sync::OnceLock<Option<f64>> = std::sync::OnceLock::new();
    match RATE.get_or_init(|| cycles().and_then(|_| rate(|| cycles().unwrap_or(0)))) {
        Some(rate) => (cycles().unwrap_or(0) as f64 / rate) as u64,
        None => steps(),
    }
}

/// How many times `count` counts up in a nanosecond, when the thread works all the time. It takes 2 ms.
/// If the thread is interrupted it counts too few, so the highest of a few attempts applies.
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

/// The processor's cycles in this thread, if the system counts them.
#[cfg(windows)]
fn cycles() -> Option<u64> {
    use std::ffi::c_void;
    #[link(name = "kernel32", kind = "raw-dylib")]
    unsafe extern "system" {
        fn GetCurrentThread() -> *mut c_void;
        fn QueryThreadCycleTime(thread: *mut c_void, cycles: *mut u64) -> i32;
    }
    let mut cycles = 0;
    // SAFETY: a number to write to.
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
    // SAFETY: four FILETIME to write to.
    unsafe { GetThreadTimes(GetCurrentThread(), made, gone, kernel, user) };
    let whole = |[low, high]: [u32; 2]| u64::from(high) << 32 | u64::from(low);
    (whole(times[2]) + whole(times[3])) * 100
}

#[cfg(not(any(unix, windows)))]
fn clock() -> u64 {
    0
}

/// Lets everything else go before this thread. The threads started from here inherit it in Linux.
pub fn give_way() {
    #[cfg(any(target_os = "linux", target_os = "android"))]
    {
        unsafe extern "C" {
            fn setpriority(which: std::ffi::c_int, who: u32, value: std::ffi::c_int) -> std::ffi::c_int;
        }
        // SAFETY: zero is the thread itself. If it does not work it is already that far back.
        unsafe { setpriority(0, 0, 10) };
    }
    #[cfg(target_vendor = "apple")]
    {
        unsafe extern "C" {
            fn pthread_set_qos_class_self_np(class: u32, relative: i32) -> i32;
        }
        // SAFETY: applies only to the thread itself. 0x11 is QOS_CLASS_UTILITY.
        unsafe { pthread_set_qos_class_self_np(0x11, 0) };
    }
    #[cfg(windows)]
    {
        #[link(name = "kernel32", kind = "raw-dylib")]
        unsafe extern "system" {
            fn GetCurrentThread() -> *mut std::ffi::c_void;
            fn SetThreadPriority(thread: *mut std::ffi::c_void, level: i32) -> i32;
        }
        // SAFETY: applies only to the thread itself. -2 is THREAD_PRIORITY_LOWEST.
        unsafe { SetThreadPriority(GetCurrentThread(), -2) };
    }
}

/// Does the work in a thread of its own that lets everything else go first, and waits for it. In Linux a
/// thread does not get its place back, so one that is to measure something later must not have given it up.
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

    /// Works for this long, in the thread's own time.
    fn work(ms: u64) {
        let start = clock();
        while clock() - start < ms * 1_000_000 {
            std::hint::spin_loop();
        }
    }

    #[test]
    fn raknar_arbete_i_alla_tradar_men_inte_vantan() {
        let effort = Arc::new(Effort::default());
        tick(); // Nobody wants to know yet.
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

    /// The conversion for Windows, with a counter that goes 3.7 times as fast as the thread's own time.
    #[test]
    #[cfg(unix)]
    fn cykler_blir_till_tid() {
        let found = rate(|| (clock() as f64 * 3.7) as u64).unwrap();
        assert!((3.5..3.75).contains(&found), "{found}");
        assert_eq!(rate(|| 7), None);
    }
}
