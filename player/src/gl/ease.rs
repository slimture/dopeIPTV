//! Decides when the GPU is too weak for the careful drawing. Two things must be true at the same time:
//! pictures are replaced by the next one before they have been drawn, and the GPU's own clock says that
//! the drawing takes a large part of the time for a picture. The first can be due to a busy CPU, and
//! the second to a GPU that rests at a low clock speed.
use std::ffi::{CStr, c_void};
use std::time::{Duration, Instant};

/// This many pictures must have been missed within this time.
const MISSED: u64 = 4;
const WITHIN: Duration = Duration::from_secs(2);
/// How large a part of the time for a picture the drawing must take. The screen and the program need
/// the rest.
const SHARE: f64 = 0.4;
/// How many measurements are needed, and the median one counts.
const TIMES: usize = 5;
/// How long until the next attempt with the careful drawing. Doubled every time it does not work.
const RETRY: Duration = Duration::from_secs(300);
const MOST_RETRY: Duration = Duration::from_secs(3600);

/// What decides how much there is to draw: the size of the picture and the surface, and what is to be
/// converted.
pub type Work = ([usize; 2], [i32; 2], u32);

#[derive(Debug)]
pub struct Ease {
    work: Work,
    /// Seconds on the GPU for the latest pictures.
    times: Vec<f64>,
    missed: Option<(Instant, u64)>,
    /// Draws more simply until then.
    until: Option<Instant>,
    retry: Duration,
}

impl Default for Ease {
    fn default() -> Self {
        Self { work: Work::default(), times: Vec::new(), missed: None, until: None, retry: RETRY }
    }
}

impl Ease {
    fn restart(&mut self) {
        self.times.clear();
        (self.missed, self.until) = (None, None);
    }

    /// Should this picture be drawn more simply?
    pub fn simple(&mut self, work: Work, now: Instant) -> bool {
        if work != self.work {
            *self = Self { work, ..Self::default() };
        } else if self.until.is_some_and(|until| now >= until) {
            self.restart();
        }
        self.until.is_some()
    }

    pub fn is_simple(&self) -> bool {
        self.until.is_some()
    }

    /// The GPU needed this many seconds for a picture.
    pub fn took(&mut self, seconds: f64) {
        if self.times.len() == TIMES {
            self.times.remove(0);
        }
        self.times.push(seconds);
    }

    /// This many pictures were not drawn in time, with this many seconds between the pictures.
    pub fn missed(&mut self, count: u64, apart: f64, now: Instant) {
        let (since, before) = self.missed.filter(|m| now.saturating_duration_since(m.0) < WITHIN).unwrap_or((now, 0));
        self.missed = Some((since, before + count));
        if self.until.is_some() || before + count < MISSED || self.times.len() < TIMES || apart <= 0.0 {
            return;
        }
        let mut times = self.times.clone();
        times.sort_by(f64::total_cmp);
        if times[TIMES / 2] >= SHARE * apart {
            self.until = Some(now + self.retry);
            self.retry = (self.retry * 2).min(MOST_RETRY);
        }
    }
}

macro_rules! functions {
    ($($name:ident = $gl:literal $ext:literal ($($arg:ty),*);)*) => {
        struct Functions { $($name: unsafe extern "system" fn($($arg),*),)* }

        impl Functions {
            fn load(get: &dyn Fn(&CStr) -> *const c_void, es: bool) -> Option<Self> {
                Some(Self { $($name: {
                    let pointer = get(if es { $ext } else { $gl });
                    if pointer.is_null() {
                        return None;
                    }
                    // SAFETY: OpenGL promises that the function with that name has this signature.
                    unsafe { std::mem::transmute::<*const c_void, unsafe extern "system" fn($($arg),*)>(pointer) }
                },)* })
            }
        }
    };
}

functions! {
    create = c"glGenQueries" c"glGenQueriesEXT" (i32, *mut u32);
    delete = c"glDeleteQueries" c"glDeleteQueriesEXT" (i32, *const u32);
    begin = c"glBeginQuery" c"glBeginQueryEXT" (u32, u32);
    end = c"glEndQuery" c"glEndQueryEXT" (u32);
    get = c"glGetQueryObjectuiv" c"glGetQueryObjectuivEXT" (u32, u32, *mut u32);
    get_long = c"glGetQueryObjectui64v" c"glGetQueryObjectui64vEXT" (u32, u32, *mut u64);
}

const ELAPSED: u32 = 0x88bf;
const RESULT: u32 = 0x8866;
const READY: u32 = 0x8867;
/// How many measurements can be on their way. If all are, a picture is skipped.
const WAITING: usize = 4;

/// The GPU's own clock. It is not read until the answer is there, so no one has to wait.
pub struct Watch {
    f: Functions,
    queries: [u32; WAITING],
    asked: [bool; WAITING],
    next: usize,
    running: bool,
}

impl Watch {
    /// `there` when OpenGL promises that the clock exists.
    ///
    /// # Safety
    /// The context is current, here and in all other calls.
    pub unsafe fn new(get: &dyn Fn(&CStr) -> *const c_void, es: bool, there: bool) -> Option<Self> {
        let f = Functions::load(get, es).filter(|_| there)?;
        let mut queries = [0; WAITING];
        // SAFETY: as stated above.
        unsafe { (f.create)(WAITING as i32, queries.as_mut_ptr()) };
        Some(Self { f, queries, asked: [false; WAITING], next: 0, running: false })
    }

    /// # Safety
    /// As for `new`.
    pub unsafe fn begin(&mut self) {
        if !self.asked[self.next] {
            // SAFETY: as stated above.
            unsafe { (self.f.begin)(ELAPSED, self.queries[self.next]) };
            self.running = true;
        }
    }

    /// # Safety
    /// As for `new`.
    pub unsafe fn end(&mut self) {
        if std::mem::take(&mut self.running) {
            // SAFETY: as stated above.
            unsafe { (self.f.end)(ELAPSED) };
            self.asked[self.next] = true;
            self.next = (self.next + 1) % WAITING;
        }
    }

    /// The seconds for the pictures that have finished, the oldest first.
    ///
    /// # Safety
    /// As for `new`.
    pub unsafe fn done(&mut self, mut each: impl FnMut(f64)) {
        for n in (0..WAITING).map(|n| (self.next + n) % WAITING) {
            if !self.asked[n] {
                continue;
            }
            let (mut ready, mut time) = (0, 0);
            // SAFETY: as stated above.
            unsafe {
                (self.f.get)(self.queries[n], READY, &mut ready);
                if ready == 0 {
                    return;
                }
                (self.f.get_long)(self.queries[n], RESULT, &mut time);
            }
            self.asked[n] = false;
            each(time as f64 / 1e9);
        }
    }

    /// # Safety
    /// As for `new`.
    pub unsafe fn close(&self) {
        // SAFETY: as stated above.
        unsafe { (self.f.delete)(WAITING as i32, self.queries.as_ptr()) };
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const WORK: Work = ([1920, 1080], [3840, 2160], 0);

    /// This many pictures at 50 per second, where every fourth is missed if `late`.
    fn play(e: &mut Ease, start: Instant, from: u64, count: u64, time: f64, late: bool) -> bool {
        (from..from + count).fold(false, |_, n| {
            let now = start + Duration::from_millis(20 * n);
            let simple = e.simple(WORK, now);
            e.took(time);
            if late && n % 4 == 0 {
                e.missed(1, 0.02, now);
            }
            simple
        })
    }

    #[test]
    fn bara_ett_svagt_kort_far_det_enklare() {
        let start = Instant::now();
        let try_it = |time, late| play(&mut Ease::default(), start, 0, 100, time, late);
        assert!(try_it(0.015, true), "kortet hinner inte");
        assert!(!try_it(0.015, false), "allt ritas, även om kortet tar god tid på sig");
        assert!(!try_it(0.002, true), "kortet är snabbt, så felet är någon annans");
        // A single missed one now and then is not enough.
        let mut e = Ease::default();
        for n in 0..50 {
            let now = start + Duration::from_secs(n);
            e.simple(WORK, now);
            e.took(0.015);
            e.missed(1, 0.02, now);
        }
        assert!(!e.is_simple());
    }

    #[test]
    fn det_noga_provas_igen_men_allt_mer_sallan() {
        let (mut e, start) = (Ease::default(), Instant::now());
        assert!(play(&mut e, start, 0, 100, 0.015, true));
        // The simpler way is fast, and none are missed. That should not be enough to switch back.
        assert!(play(&mut e, start, 100, 14_000, 0.003, false));
        assert!(!play(&mut e, start, 15_100, 1, 0.015, false), "fem minuter senare");
        assert!(play(&mut e, start, 15_101, 100, 0.015, true));
        assert!(play(&mut e, start, 31_000, 1, 0.003, false), "nu dröjer det tio");
        assert!(!play(&mut e, start, 46_000, 1, 0.003, false));
        // Another size is a new attempt.
        assert!(play(&mut e, start, 46_001, 100, 0.015, true));
        assert!(!e.simple(([1280, 720], WORK.1, 0), start + Duration::from_secs(1000)));
    }
}
