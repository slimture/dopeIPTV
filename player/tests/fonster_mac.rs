//! Measurement on a Mac: the video in a real window at 50 pictures per second, with OpenGL and with
//! Metal. Only run with `--ignored`, since it opens a window for just under two minutes. It does not
//! wake the screen and does not take focus, and says if the screen was asleep, locked or if the window
//! was hidden.
#[cfg(not(target_os = "macos"))]
fn main() {}

#[cfg(target_os = "macos")]
mod common;

#[cfg(target_os = "macos")]
fn main() {
    let has = |wanted: &[&str]| std::env::args().any(|a| wanted.contains(&a.as_str()));
    if has(&["--list"]) {
        return;
    }
    if has(&["--ignored", "--include-ignored"]) {
        mac::run();
    } else {
        println!("fonster_mac: mätning, körs bara med --ignored");
    }
}

#[cfg(target_os = "macos")]
mod mac {
    use super::common::{Temp, ffmpeg};
    use dopeplayer::show::{MARKS, Mark, SKIPPED, metal::{AHEAD, ANSWERS, Answer, SEEN, WORKS}};
    use std::collections::BTreeMap;
    use std::ffi::{CStr, CString, c_char, c_void};
    use std::ptr::{null, null_mut};
    use std::sync::Mutex;
    use std::sync::atomic::Ordering::Relaxed;
    use std::time::{Duration, Instant};

    type Raw = *mut c_void;
    #[repr(C)]
    #[derive(Clone, Copy)]
    struct Rect(f64, f64, f64, f64);
    #[repr(C)]
    #[derive(Clone, Copy)]
    struct Point(f64, f64);

    #[link(name = "objc", kind = "dylib")]
    unsafe extern "C" {
        fn objc_msgSend();
        fn objc_getClass(name: *const c_char) -> Raw;
        fn sel_registerName(name: *const c_char) -> Raw;
        fn objc_autoreleasePoolPush() -> Raw;
        fn objc_autoreleasePoolPop(pool: Raw);
    }
    #[link(name = "AppKit", kind = "framework")]
    unsafe extern "C" {}
    #[link(name = "OpenGL", kind = "framework")]
    unsafe extern "C" {}
    #[link(name = "QuartzCore", kind = "framework")]
    unsafe extern "C" {
        fn CACurrentMediaTime() -> f64;
    }
    #[link(name = "CoreFoundation", kind = "framework")]
    unsafe extern "C" {
        static kCFRunLoopDefaultMode: Raw;
    }
    #[link(name = "CoreGraphics", kind = "framework")]
    unsafe extern "C" {
        fn CGSessionCopyCurrentDictionary() -> Raw;
        fn CGMainDisplayID() -> u32;
        fn CGDisplayIsAsleep(display: u32) -> u32;
    }
    /// CVTimeStamp.
    #[repr(C)]
    struct Stamp { version: u32, scale: i32, video: i64, host: u64, rate: f64, period: i64, smpte: [u32; 6], flags: u64, reserved: u64 }
    type Tick = extern "C" fn(Raw, *const Stamp, *const Stamp, u64, *mut u64, Raw) -> i32;
    #[link(name = "CoreVideo", kind = "framework")]
    unsafe extern "C" {
        fn CVDisplayLinkCreateWithActiveCGDisplays(out: *mut Raw) -> i32;
        fn CVDisplayLinkSetOutputCallback(link: Raw, call: Tick, user: Raw) -> i32;
        fn CVDisplayLinkStart(link: Raw) -> i32;
        fn CVDisplayLinkStop(link: Raw) -> i32;
        fn CVDisplayLinkRelease(link: Raw);
        fn CVGetHostClockFrequency() -> f64;
    }
    #[repr(C)]
    #[derive(Default)]
    struct Numbers {
        shown: u64,
        drawn: u64,
        times: [f64; 7],
        running: i32,
        hdr: i32,
    }
    #[repr(C)]
    #[derive(Default)]
    struct State {
        times: [f64; 2],
        flags: [i32; 5],
        /// Shown, dropped, damaged, stalls and reconnects.
        counts: [u64; 5],
    }
    unsafe extern "C" {
        fn dope_new(device: *const c_char) -> Raw;
        fn dope_free(player: Raw);
        fn dope_volume(player: Raw, volume: f64);
        fn dope_set(player: Raw, name: *const c_char, value: *const c_char) -> i32;
        fn dope_open(player: Raw, address: *const c_char) -> i32;
        fn dope_get_state(player: Raw, out: *mut State);
        fn dope_show_mac(context: Raw, error: *mut c_char, size: usize) -> Raw;
        fn dope_show_metal(layer: Raw, error: *mut c_char, size: usize) -> Raw;
        fn dope_show_player(show: Raw, player: Raw);
        fn dope_show_size(show: Raw, framebuffer: u32, w: i32, h: i32, turned: i32);
        fn dope_show_free(show: Raw);
        fn dope_show_redraw(show: Raw);
        fn dope_show_hdr(show: Raw, on: i32);
        fn dope_show_window(show: Raw, window: u64, timeout: i32) -> i32;
        fn dope_show_get(show: Raw, out: *mut Numbers, size: usize);
    }
    macro_rules! send {
        ($object:expr, $name:literal $(, $value:expr => $type:ty)*) => { send!(Raw; $object, $name $(, $value => $type)*) };
        ($out:ty; $object:expr, $name:literal $(, $value:expr => $type:ty)*) => {
            std::mem::transmute::<unsafe extern "C" fn(), unsafe extern "C" fn(Raw, Raw $(, $type)*) -> $out>(objc_msgSend)($object, sel_registerName($name.as_ptr()) $(, $value)*)
        };
    }
    fn class(name: &CStr) -> Raw {
        // SAFETY: the name ends with a zero.
        unsafe { objc_getClass(name.as_ptr()) }
    }

    /// The refreshes of the screen, in ms on the computer's clock.
    static TICKS: Mutex<Vec<f64>> = Mutex::new(Vec::new());
    extern "C" fn tick(_: Raw, _: *const Stamp, out: *const Stamp, _: u64, _: *mut u64, _: Raw) -> i32 {
        // SAFETY: valid during the call.
        let at = unsafe { (*out).host as f64 / CVGetHostClockFrequency() * 1e3 };
        TICKS.lock().unwrap().push(at);
        0
    }

    /// The median, 95 % and worst.
    fn of(mut all: Vec<f64>) -> String {
        if all.is_empty() {
            return "inget".into();
        }
        all.sort_by(f64::total_cmp);
        let at = |part: f64| all[((all.len() - 1) as f64 * part) as usize];
        format!("{:.1}/{:.1}/{:.1}", at(0.5), at(0.95), at(1.0))
    }

    fn asleep() -> bool {
        // SAFETY: only asks.
        unsafe { CGDisplayIsAsleep(CGMainDisplayID()) != 0 }
    }

    /// Runs the window's events for this long. The system says through them whether the window is visible,
    /// so they must be fetched.
    fn pump(time: f64) {
        let end = Instant::now() + Duration::from_secs_f64(time);
        while Instant::now() < end {
            // SAFETY: the main thread, and the types are those of the methods.
            unsafe {
                let pool = objc_autoreleasePoolPush();
                let app = send!(class(c"NSApplication"), c"sharedApplication");
                let until = send!(class(c"NSDate"), c"dateWithTimeIntervalSinceNow:", 0.01 => f64);
                let event = send!(
                    app, c"nextEventMatchingMask:untilDate:inMode:dequeue:",
                    u64::MAX => u64, until => Raw, kCFRunLoopDefaultMode => Raw, 1 => i8
                );
                if !event.is_null() {
                    send!(app, c"sendEvent:", event => Raw);
                }
                objc_autoreleasePoolPop(pool);
            }
        }
    }

    /// Four per second.
    const CHECKS: usize = 16;

    /// What the system says about the session: locked, and on the screen. Nothing when it is not possible
    /// to know.
    fn session() -> Option<[bool; 2]> {
        // SAFETY: the dictionary is ours and is released, and the keys are texts with a terminating zero.
        unsafe {
            let pool = objc_autoreleasePoolPush();
            let all = CGSessionCopyCurrentDictionary();
            let out = (!all.is_null()).then(|| {
                [c"CGSSessionScreenIsLocked", c"kCGSSessionOnConsoleKey"].map(|name| {
                    let key = send!(class(c"NSString"), c"stringWithUTF8String:", name.as_ptr() => *const c_char);
                    let value = send!(all, c"objectForKey:", key => Raw);
                    !value.is_null() && send!(i8; value, c"boolValue") != 0
                })
            });
            if !all.is_null() {
                send!(all, c"release");
            }
            objc_autoreleasePoolPop(pool);
            out
        }
    }

    /// How things are with the window right now.
    struct Sight {
        asleep: bool,
        session: Option<[bool; 2]>,
        /// The whole `occlusionState`. The two means that some part is visible.
        state: usize,
        ordered: bool,
        here: bool,
        screen: bool,
    }

    impl Sight {
        fn of(window: Raw) -> Self {
            // SAFETY: the window is alive, and this is the main thread.
            unsafe {
                Self {
                    asleep: asleep(), session: session(), state: send!(usize; window, c"occlusionState"),
                    ordered: send!(i8; window, c"isVisible") != 0, here: send!(i8; window, c"isOnActiveSpace") != 0,
                    screen: !send!(window, c"screen").is_null(),
                }
            }
        }

        /// Why the measurement is not valid, or nothing.
        fn wrong(&self) -> Option<&'static str> {
            match self {
                Self { asleep: true, .. } => Some("skärmen sov"),
                Self { session: Some([true, _]), .. } => Some("sessionen var låst"),
                Self { session: Some([_, false]), .. } => Some("en annan användare hade skärmen"),
                Self { screen: false, .. } => Some("fönstret låg utanför skärmen"),
                Self { here: false, .. } => Some("fönstret låg på ett annat skrivbord"),
                Self { state, .. } if state & 2 == 0 => Some("systemet sa att fönstret var helt dolt"),
                _ => None,
            }
        }
    }

    impl std::fmt::Display for Sight {
        fn fmt(&self, f: &mut std::fmt::Formatter) -> std::fmt::Result {
            let session = self.session.map_or("okänd".into(), |[locked, console]| format!("låst {locked}, på skärmen {console}"));
            write!(f, "occlusionState {:#x}, framme {}, aktivt skrivbord {}, har skärm {}, skärmen sover {}, sessionen: {session}", self.state, self.ordered, self.here, self.screen, self.asleep)
        }
    }

    /// Measures for this long, and checks all the time whether the window is visible. Returns what was
    /// wrong, and how often.
    fn watched(window: Raw, checks: usize, mut each: impl FnMut()) -> BTreeMap<&'static str, usize> {
        let mut wrong = BTreeMap::new();
        for _ in 0..checks {
            pump(0.25);
            each();
            if let Some(what) = Sight::of(window).wrong() {
                *wrong.entry(what).or_insert(0) += 1;
            }
        }
        wrong
    }

    /// For how many screen refreshes each picture was visible, and how many are not one of the two right
    /// ones.
    fn steps(times: &[f64], period: f64, length: f64) -> (BTreeMap<i64, usize>, usize) {
        let mut all = BTreeMap::new();
        times.windows(2).for_each(|w| *all.entry(((w[1] - w[0]) / period).round() as i64).or_insert(0) += 1);
        let right = length / period;
        let near = (right + 0.01).floor() as i64..=(right - 0.01).ceil() as i64;
        let wrong = all.iter().filter(|(step, _)| !near.contains(step)).map(|(_, n)| n).sum();
        (all, wrong)
    }

    fn told(ahead: Option<u32>, length: f64, marks: &[Mark], works: &[[Instant; 3]], ticks: &[f64]) {
        let (now, clock) = (Instant::now(), unsafe { CACurrentMediaTime() } * 1e3);
        let at = |time: Instant| clock - now.saturating_duration_since(time).as_secs_f64() * 1e3 + time.saturating_duration_since(now).as_secs_f64() * 1e3;
        let ms = |time: Duration| time.as_secs_f64() * 1e3;
        let part = |get: fn(&Mark) -> Duration| of(marks.iter().map(|m| ms(get(m))).collect());
        println!("MÄTT   ms (mitten/95 %/sämst): sen väckning {} lås {} rita {} (varav upp {}) byte {}", part(|m| m.late), part(|m| m.lock), part(|m| m.draw), part(|m| m.upload), part(|m| m.swap));
        let gaps = |times: &[f64]| of(times.windows(2).map(|w| w[1] - w[0]).collect());
        let handed: Vec<f64> = marks.iter().map(|m| at(m.handed)).collect();
        let wanted: Vec<f64> = marks.iter().map(|m| at(m.wanted)).collect();
        println!("MÄTT   mellan bilder: ska visas {} lämnade {}", gaps(&wanted), gaps(&handed));
        let mut between: Vec<f64> = ticks.windows(2).map(|w| w[1] - w[0]).collect();
        between.sort_by(f64::total_cmp);
        let Some(&period) = between.get(between.len() / 2) else { return println!("MÄTT   skärmens klocka gav inget") };
        println!("MÄTT   skärmens byten: {} st, {}", ticks.len(), gaps(ticks));
        // In OpenGL we do not know when in the screen refresh the picture is taken, so every position is tried.
        let wrong: Vec<usize> = (0..10).map(|place| {
            let slot = |time: f64| ticks.partition_point(|&t| t + period / 10.0 * f64::from(place) < time);
            let right = length / period;
            handed.windows(2).filter(|w| {
                let step = (slot(w[1]) - slot(w[0])) as f64;
                step < (right + 0.01).floor() || step > (right - 0.01).ceil()
            }).count()
        }).collect();
        println!("MÄTT   lämnade i fel skärmbyte, för tio ställen: {wrong:?}");
        let Some(ahead) = ahead else { return };
        let ahead = f64::from(ahead);
        let seen: Vec<&Mark> = marks.iter().filter(|m| m.seen.is_some()).collect();
        let times: Vec<f64> = seen.iter().map(|m| at(m.seen.unwrap())).collect();
        let (all, wrong) = steps(&times, period, length);
        println!("MÄTT   SYNTES: {} av {}, mellan bilder {}, byten per bild {all:?}, fel {wrong}", seen.len(), marks.len(), gaps(&times));
        // Everything is counted from when the picture was to be shown: requested time, handed over, done on
        // the GPU, visible.
        let rows: Vec<[f64; 4]> = seen.iter().map(|m| {
            let zero = at(m.wanted);
            let done = works.iter().find(|w| w[0] == m.handed).map_or(f64::NAN, |w| at(w[2]) - zero);
            [ahead, at(m.handed) - zero, done, at(m.seen.unwrap()) - zero]
        }).collect();
        let column = |get: &dyn Fn(&[f64; 4]) -> f64| of(rows.iter().map(get).filter(|v| !v.is_nan()).collect());
        println!("MÄTT   från sin tid till synlig: {}, från begärd tid till synlig: {}", column(&|r| r[3]), column(&|r| r[3] - r[0]));
        println!("MÄTT   från sin tid till lämnad: {}, från lämnad till klar på kortet: {}, från klar till synlig: {}", column(&|r| r[1]), column(&|r| r[2] - r[1]), column(&|r| r[3] - r[2]));
        // Where in the screen refresh the picture was done, in fractions of a refresh: that decides which
        // refresh it gets.
        let near = (length / period + 0.01).floor() as i64..=(length / period - 0.01).ceil() as i64;
        let odd = (1..times.len()).filter(|&n| !near.contains(&(((times[n] - times[n - 1]) / period).round() as i64)));
        // Where in the screen refresh the requested time was, in tenths. If the errors are near an edge, that
        // is the cause.
        let tenth = |n: usize| {
            let time = at(seen[n].wanted) + ahead;
            ticks.partition_point(|&t| t <= time).checked_sub(1).map(|i| (((time - ticks[i]) / period * 10.0) as usize).min(9))
        };
        let count = |all: &mut dyn Iterator<Item = usize>| {
            let mut out = [0; 10];
            all.filter_map(tenth).for_each(|t| out[t] += 1);
            out
        };
        let odd: Vec<usize> = odd.collect();
        println!("MÄTT   begärd tid i skärmens byte, i tiondelar: alla {:?}, de i fel byte {:?}", count(&mut (0..times.len())), count(&mut odd.iter().copied()));
        for n in odd.into_iter().take(5) {
            let one = |n: usize| {
                let [_, handed, done, shown] = rows[n];
                let ready = at(seen[n].wanted) + done;
                let place = ticks.partition_point(|&t| t <= ready).checked_sub(1).map_or(f64::NAN, |i| (ready - ticks[i]) / period);
                format!("lämnad {handed:.1} klar {done:.1} (plats {place:.2}) synlig {shown:.1}")
            };
            let step = (times[n] - times[n - 1]) / period;
            println!("MÄTT   {step:.0} byten: förra {} | den här {}", one(n - 1), one(n));
        }
    }

    /// This is the size of the film in the grid.
    const SMALL: &str = "640x360";

    /// Nine views in one window, as in the app's grid. Whether the measurement is valid, and the lines
    /// about it.
    fn nine(address: &CStr, fps: u32) -> (bool, String) {
        // SAFETY: the main thread, and the types are those of the methods.
        unsafe {
            let pool = objc_autoreleasePoolPush();
            let window = send!(
                send!(class(c"NSWindow"), c"alloc"), c"initWithContentRect:styleMask:backing:defer:",
                Rect(80.0, 80.0, 960.0, 540.0) => Rect, 1 => usize, 2 => usize, 0 => i8
            );
            send!(window, c"setReleasedWhenClosed:", 0 => i8);
            let view = send!(window, c"contentView");
            send!(view, c"setWantsLayer:", 1 => i8);
            let scale = send!(f64; window, c"backingScaleFactor");
            let all: Vec<_> = (0..9).map(|n| {
                let layer = send!(send!(class(c"CAMetalLayer"), c"alloc"), c"init");
                send!(layer, c"setContentsScale:", scale => f64);
                send!(layer, c"setFrame:", Rect(f64::from(n % 3) * 320.0, f64::from(n / 3) * 180.0, 320.0, 180.0) => Rect);
                send!(send!(view, c"layer"), c"addSublayer:", layer => Raw);
                let mut error = [0 as c_char; 300];
                let show = dope_show_metal(layer, error.as_mut_ptr(), error.len());
                assert!(!show.is_null(), "{}", CStr::from_ptr(error.as_ptr()).to_string_lossy());
                dope_show_size(show, 0, (320.0 * scale) as i32, (180.0 * scale) as i32, 0);
                let player = dope_new(null());
                dope_volume(player, 0.0);
                dope_show_player(show, player);
                assert_eq!(dope_open(player, address.as_ptr()), 0);
                (layer, show, player)
            }).collect();
            send!(window, c"orderFrontRegardless");
            pump(1.5);
            let get = || all.iter().map(|a| {
                let mut out = Numbers::default();
                dope_show_get(a.1, &mut out, size_of::<Numbers>());
                out
            }).collect::<Vec<_>>();
            let (before, begun) = (get(), Instant::now());
            let wrong = watched(window, CHECKS, || ());
            let (after, time) = (get(), begun.elapsed().as_secs_f64());
            let rates: Vec<String> = before.iter().zip(&after).map(|(a, b)| format!("{:.1}", (b.shown - a.shown) as f64 / time)).collect();
            let longest: Vec<String> = after.iter().map(|n| format!("{:.0}", n.times[1])).collect();
            let mut told = format!("MÄTT {}NIO, {fps} bilder/s, 25 ms i förväg: synliga i sekunden {rates:?}, längst mellan två i ms {longest:?}", if wrong.is_empty() { "" } else { "OGILTIG: " });
            if !wrong.is_empty() {
                told += &format!("\nMÄTT   därför, av {CHECKS} kontroller: {wrong:?}");
            }
            println!("{told}");
            for (layer, show, player) in all {
                dope_show_free(show);
                dope_free(player);
                send!(layer, c"release");
            }
            send!(window, c"close");
            send!(window, c"release");
            objc_autoreleasePoolPop(pool);
            (wrong.is_empty(), told)
        }
    }

    /// What the program does with the layer while another window is on top.
    #[derive(Clone, Copy, Debug, PartialEq)]
    enum Kept {
        /// The layer stays, and the program says nothing.
        Whole,
        /// The layer stays, and the program asks for a picture when the window is visible again.
        Asked,
        /// Released after 1.5 s and given back when the window is visible again.
        Same,
        /// A new layer takes over when the window is visible again.
        New,
    }

    /// A window is covered by another for this long, and is then visible again: when does the picture come?
    /// With `edge` only the picture is covered, and an edge of the window is visible all the time.
    fn covered(address: &CStr, kept: Kept, edge: bool, time: f64) -> String {
        // SAFETY: the main thread, and the types are those of the methods.
        unsafe {
            let pool = objc_autoreleasePoolPush();
            let made = |at: Rect| {
                let window = send!(send!(class(c"NSWindow"), c"alloc"), c"initWithContentRect:styleMask:backing:defer:", at => Rect, 1 => usize, 2 => usize, 0 => i8);
                send!(window, c"setReleasedWhenClosed:", 0 => i8);
                window
            };
            let (window, over) = (made(Rect(80.0, 80.0, 700.0, 420.0)), made(if edge { Rect(100.0, 100.0, 660.0, 380.0) } else { Rect(40.0, 40.0, 780.0, 500.0) }));
            // The picture has a view of its own with a border around it, as in the app.
            let view = send!(send!(class(c"NSView"), c"alloc"), c"initWithFrame:", Rect(30.0, 30.0, 640.0, 360.0) => Rect);
            send!(send!(window, c"contentView"), c"addSubview:", view => Raw);
            let scale = send!(f64; window, c"backingScaleFactor");
            let layer = || {
                let layer = send!(send!(class(c"CAMetalLayer"), c"alloc"), c"init");
                send!(layer, c"setContentsScale:", scale => f64);
                send!(view, c"setLayer:", layer => Raw);
                send!(view, c"setWantsLayer:", 1 => i8);
                layer
            };
            let mut layers = vec![layer()];
            let mut error = [0 as c_char; 300];
            let show = dope_show_metal(layers[0], error.as_mut_ptr(), error.len());
            assert!(!show.is_null(), "{}", CStr::from_ptr(error.as_ptr()).to_string_lossy());
            dope_show_size(show, 0, (640.0 * scale) as i32, (360.0 * scale) as i32, 0);
            send!(window, c"orderFrontRegardless");
            let player = dope_new(null());
            dope_volume(player, 0.0);
            dope_show_player(show, player);
            assert_eq!(dope_open(player, address.as_ptr()), 0);
            pump(2.0);
            let hidden = || send!(usize; window, c"occlusionState") & 2 == 0;
            let get = || {
                let mut out = Numbers::default();
                dope_show_get(show, &mut out, size_of::<Numbers>());
                out
            };
            let before = hidden();
            send!(over, c"orderFrontRegardless");
            pump(1.5);
            if kept == Kept::Same {
                dope_show_window(show, 0, 1000);
            }
            let from = get();
            pump(time - 1.5);
            let (after, dark) = (send!(usize; window, c"occlusionState"), get());
            let rate = (dark.shown - from.shown) as f64 / (time - 1.5);
            *MARKS.lock().unwrap() = Some(Vec::new());
            SEEN.lock().unwrap().clear();
            let begun = Instant::now();
            send!(over, c"orderOut:", null_mut() => Raw);
            while hidden() && begun.elapsed() < Duration::from_secs(3) {
                pump(0.01);
            }
            let told = begun.elapsed();
            if kept == Kept::New {
                layers.push(layer());
            }
            if matches!(kept, Kept::Same | Kept::New) {
                dope_show_window(show, layers[layers.len() - 1] as u64, 1000);
            }
            if kept != Kept::Whole {
                dope_show_redraw(show);
            }
            pump(6.5);
            let marks = MARKS.lock().unwrap().take().unwrap_or_default();
            let mut seen: Vec<f64> = marks.iter().filter_map(|m| m.seen).map(|t| t.saturating_duration_since(begun).as_secs_f64() * 1e3).filter(|&t| t > 0.0).collect();
            seen.sort_by(f64::total_cmp);
            let left = std::mem::take(&mut *SEEN.lock().unwrap());
            let never = left.iter().filter(|s| s.1.is_none()).count();
            let one = |n: usize| seen.get(n).map_or("aldrig".into(), |t| format!("{t:.0} ms"));
            // Steady pace: from that picture on comes half a second without any pause.
            let even = seen.windows(26).position(|w| w.windows(2).all(|p| p[1] - p[0] < 45.0));
            let sight = Sight::of(window);
            let bad = before || sight.asleep || matches!(sight.session, Some([true, _]) | Some([_, false]));
            let told = format!(
                "MÄTT {}TÄCKT {}{time:.0} s, {kept:?}: occlusionState {after:#x}, {rate:.1} bilder/s medan det var täckt. Synligt enligt systemet efter {:.0} ms, första bilden {}, femte {}, jämn takt från {}, lämnade {} varav aldrig synliga {never}",
                if bad { "OGILTIG: " } else { "" }, if edge { "med synlig kant " } else { "helt " }, told.as_secs_f64() * 1e3, one(0), one(4), even.map_or("aldrig".into(), one), left.len()
            );
            println!("{told}");
            dope_show_free(show);
            dope_free(player);
            for window in [over, window] {
                send!(window, c"close");
                send!(window, c"release");
            }
            layers.into_iter().chain([view]).for_each(|object| _ = send!(object, c"release"));
            objc_autoreleasePoolPop(pool);
            told
        }
    }

    /// What is on top of the window in a part of `hidden`, and for how long.
    #[derive(Clone, Copy, Debug, PartialEq)]
    enum Over {
        Nothing,
        /// Another window covers half the picture.
        Half,
        /// Another window covers everything, with a good margin.
        All,
        /// The window itself is removed from the screen.
        Gone,
        /// The window is outside the screen.
        Outside,
    }

    /// This is the limit in `src/show/sight.rs`, in ms.
    const GAP: f64 = 250.0;

    /// Are pictures counted as dropped in a hidden window, and only then not? Each part is measured by
    /// itself, and the system's answer about each surface is printed. The lines that decide start with
    /// `GÖMT`.
    fn hidden(address: &CStr) -> Vec<String> {
        // SAFETY: the main thread, and the types are those of the methods.
        unsafe {
            let pool = objc_autoreleasePoolPush();
            let made = |at: Rect| {
                let window = send!(send!(class(c"NSWindow"), c"alloc"), c"initWithContentRect:styleMask:backing:defer:", at => Rect, 1 => usize, 2 => usize, 0 => i8);
                send!(window, c"setReleasedWhenClosed:", 0 => i8);
                window
            };
            let [window, half, all] = [Rect(80.0, 80.0, 640.0, 360.0), Rect(40.0, 40.0, 360.0, 440.0), Rect(40.0, 40.0, 720.0, 440.0)].map(made);
            let view = send!(window, c"contentView");
            let scale = send!(f64; window, c"backingScaleFactor");
            let layer = send!(send!(class(c"CAMetalLayer"), c"alloc"), c"init");
            send!(layer, c"setContentsScale:", scale => f64);
            send!(view, c"setLayer:", layer => Raw);
            send!(view, c"setWantsLayer:", 1 => i8);
            let mut error = [0 as c_char; 300];
            let show = dope_show_metal(layer, error.as_mut_ptr(), error.len());
            assert!(!show.is_null(), "{}", CStr::from_ptr(error.as_ptr()).to_string_lossy());
            dope_show_size(show, 0, (640.0 * scale) as i32, (360.0 * scale) as i32, 0);
            send!(window, c"orderFrontRegardless");
            let player = dope_new(null());
            dope_volume(player, 0.0);
            dope_show_player(show, player);
            assert_eq!(dope_open(player, address.as_ptr()), 0);
            pump(2.0);
            let dropped = || {
                let mut out = State::default();
                dope_get_state(player, &mut out);
                out.counts[1]
            };
            let mut lines = Vec::new();
            // With 150 ms ahead three surfaces are only enough for about 20 pictures per second, so then pictures
            // really are dropped although the window is visible. They must be counted.
            let parts = [
                (Over::Nothing, 25, 4.0), (Over::All, 25, 20.0), (Over::Nothing, 25, 4.0), (Over::Half, 25, 6.0), (Over::All, 25, 10.0), (Over::Nothing, 25, 4.0),
                (Over::Gone, 25, 8.0), (Over::Nothing, 25, 4.0), (Over::Outside, 25, 8.0), (Over::Nothing, 25, 4.0),
                (Over::Nothing, 150, 4.0), (Over::Half, 150, 4.0),
            ];
            for (over, ahead, time) in parts {
                AHEAD.store(ahead, Relaxed);
                let corner = if over == Over::Outside { Point(-9000.0, -9000.0) } else { Point(80.0, 80.0) };
                send!(window, c"setFrameOrigin:", corner => Point);
                if over == Over::Gone {
                    send!(window, c"orderOut:", null_mut() => Raw);
                } else {
                    send!(window, c"orderFrontRegardless");
                }
                for (cover, on) in [(half, over == Over::Half), (all, over == Over::All)] {
                    if on {
                        send!(cover, c"orderFrontRegardless");
                    } else {
                        send!(cover, c"orderOut:", null_mut() => Raw);
                    }
                }
                // The switch itself does not belong to any part, and what is waiting for an answer gets it.
                pump(1.5);
                *MARKS.lock().unwrap() = Some(Vec::new());
                ANSWERS.lock().unwrap().clear();
                let (from, skipped, mut out) = (dropped(), SKIPPED.load(Relaxed), Numbers::default());
                dope_show_get(show, &mut out, size_of::<Numbers>());
                let (mut longest, mut state, begun) = (0f64, [0usize; 2], Instant::now());
                let before = [out.shown, out.drawn];
                // Every other second, as the app does for its playback log.
                while begun.elapsed().as_secs_f64() < time {
                    pump(2.0);
                    dope_show_get(show, &mut out, size_of::<Numbers>());
                    longest = longest.max(out.times[1]);
                    let sight = Sight::of(window);
                    state[usize::from(sight.state & 2 != 0)] += 1;
                    if sight.asleep || matches!(sight.session, Some([true, _]) | Some([_, false])) {
                        lines.push(format!("GÖMT OGILTIG: skärmen sov eller var låst. {sight}"));
                    }
                }
                let (lost, spared) = (dropped() - from, SKIPPED.load(Relaxed) - skipped);
                let marks = MARKS.lock().unwrap().take().unwrap_or_default();
                let answers: Vec<Answer> = ANSWERS.lock().unwrap().values().copied().collect();
                let ms = |to: Instant, from: Instant| to.saturating_duration_since(from).as_secs_f64() * 1e3 - from.saturating_duration_since(to).as_secs_f64() * 1e3;
                let seen: Vec<(&Answer, Instant)> = answers.iter().filter_map(|a| Some((a, a.told?.1?))).collect();
                let never = answers.iter().filter(|a| matches!(a.told, Some((_, None)))).count();
                let silent = answers.iter().filter(|a| a.told.is_none()).count();
                let ready = |a: &Answer| a.drawn.map(|at| at.max(a.due.unwrap_or(at)));
                let took = seen.iter().filter_map(|(a, at)| Some(ms(*at, ready(a)?))).collect::<Vec<_>>();
                let mut times: Vec<Instant> = seen.iter().map(|s| s.1).collect();
                times.sort();
                let gaps: Vec<f64> = times.windows(2).map(|w| ms(w[1], w[0])).collect();
                let long = gaps.iter().filter(|&&gap| gap >= GAP).count();
                let worst = took.iter().copied().fold(0.0, f64::max);
                println!("MÄTT {over:?}, {ahead} ms i förväg, {time:.0} s: occlusionState sa gömt {} gånger och synligt {}", state[0], state[1]);
                println!("MÄTT   ytor: {} lämnade, {} syntes, {never} aldrig, {silent} utan besked. Nya bilder {}, ritade {}", answers.len(), seen.len(), out.shown - before[0], out.drawn - before[1]);
                println!("MÄTT   ms (mitten/95 %/sämst): lämnad till klar på kortet {}, redo till synlig {}, beskedet efter det {}", of(answers.iter().filter_map(|a| Some(ms(a.drawn?, a.handed))).collect()), of(took), of(seen.iter().filter_map(|(a, at)| Some(ms(a.told?.0, *at))).collect()));
                println!("MÄTT   mellan två som syntes {}, varav {long} på minst {GAP:.0} ms. Väntan på skärmen {}", of(gaps), of(marks.iter().map(|m| m.swap.as_secs_f64() * 1e3).collect()));
                // The surfaces around each long pause, with all times counted from when they were handed over.
                let odd: Vec<&Answer> = answers.iter().filter(|a| a.told.is_none_or(|t| t.1.is_none()) || ready(a).zip(a.told.and_then(|t| t.1)).is_some_and(|(r, s)| ms(s, r) >= GAP)).collect();
                for a in odd.iter().take(8) {
                    let after = |at: Option<Instant>| at.map_or("-".into(), |at| format!("{:.0}", ms(at, a.handed)));
                    println!("MÄTT   yta lämnad {:.0} ms in: begärd {}, klar {}, syntes {}, besked {}", ms(a.handed, begun), after(a.due), after(a.drawn), after(a.told.and_then(|t| t.1)), after(a.told.map(|t| t.0)));
                }
                // The last ones are on their way when the measurement ends, and say nothing about the window.
                let end = Instant::now();
                let unheard = answers.iter().filter(|a| a.told.is_none() && ms(end, a.handed) > 150.0).count();
                let covered = matches!(over, Over::All | Over::Gone | Over::Outside);
                let good = match (over, ahead) {
                    _ if covered && long == 0 && never + unheard == 0 && lost <= 5 => "OAVGJORT, systemet visade allt fast fönstret var gömt",
                    _ if covered && lost <= 5 => "RÄTT",
                    (_, 150) if lost < 20 => "OAVGJORT, inget tappades på riktigt",
                    (Over::Nothing | Over::Half, 150) if spared == 0 => "RÄTT",
                    (Over::Nothing | Over::Half, 25) if spared == 0 && worst < GAP => "RÄTT",
                    _ => "FEL",
                };
                let line = format!("GÖMT {good}: {over:?}, {ahead} ms i förväg: {lost} räknades som tappade, {spared} räknades inte för att fönstret var gömt, längsta glapp som appen får {longest:.0} ms, redo till synlig som mest {worst:.0} ms");
                println!("{line}");
                lines.push(line);
            }
            AHEAD.store(25, Relaxed);
            dope_show_free(show);
            dope_free(player);
            for window in [half, all, window] {
                send!(window, c"close");
                send!(window, c"release");
            }
            send!(layer, c"release");
            objc_autoreleasePoolPop(pool);
            lines
        }
    }

    /// An ordinary film, HDR, ordinary again, and HDR on a screen said to be ordinary, in the same window.
    /// Is the layer switched, and does the system turn on the brighter mode? Returns false when something
    /// is wrong.
    fn bright(films: [&CStr; 2]) -> bool {
        // SAFETY: the main thread, and the types are those of the methods.
        unsafe {
            let pool = objc_autoreleasePoolPush();
            let window = send!(send!(class(c"NSWindow"), c"alloc"), c"initWithContentRect:styleMask:backing:defer:", Rect(80.0, 80.0, 640.0, 360.0) => Rect, 1 => usize, 2 => usize, 0 => i8);
            send!(window, c"setReleasedWhenClosed:", 0 => i8);
            let view = send!(window, c"contentView");
            let scale = send!(f64; window, c"backingScaleFactor");
            let layer = send!(send!(class(c"CAMetalLayer"), c"alloc"), c"init");
            send!(layer, c"setContentsScale:", scale => f64);
            send!(view, c"setLayer:", layer => Raw);
            send!(view, c"setWantsLayer:", 1 => i8);
            let mut error = [0 as c_char; 300];
            let show = dope_show_metal(layer, error.as_mut_ptr(), error.len());
            assert!(!show.is_null(), "{}", CStr::from_ptr(error.as_ptr()).to_string_lossy());
            dope_show_size(show, 0, (640.0 * scale) as i32, (360.0 * scale) as i32, 0);
            send!(window, c"orderFrontRegardless");
            pump(0.3);
            let light = |most: bool| {
                let screen = send!(window, c"screen");
                match most {
                    _ if screen.is_null() => 0.0,
                    true => send!(f64; screen, c"maximumPotentialExtendedDynamicRangeColorComponentValue"),
                    false => send!(f64; screen, c"maximumExtendedDynamicRangeColorComponentValue"),
                }
            };
            println!("MÄTT HDR: skärmen klarar {:.2} gånger vitt", light(true));
            let (mut good, mut old) = (true, null_mut());
            for (name, film, on, wide) in [("vanlig", 0, 1, false), ("HDR", 1, 1, true), ("HDR igen", 1, 1, true), ("vanlig efter HDR", 0, 1, false), ("HDR på vanlig skärm", 1, 0, false)] {
                dope_show_hdr(show, on);
                let player = dope_new(null());
                dope_volume(player, 0.0);
                (*MARKS.lock().unwrap() = Some(Vec::new()), SEEN.lock().unwrap().clear());
                assert_eq!(dope_open(player, films[film].as_ptr()), 0);
                let begun = Instant::now();
                dope_show_player(show, player);
                dope_free(std::mem::replace(&mut old, player));
                let is = || send!(usize; layer, c"pixelFormat") == 94;
                let mut turned = (is() == wide).then_some(0.0);
                while begun.elapsed() < Duration::from_secs(3) {
                    pump(0.01);
                    if turned.is_none() && is() == wide {
                        turned = Some(begun.elapsed().as_secs_f64() * 1e3);
                    }
                }
                let marks = MARKS.lock().unwrap().take().unwrap_or_default();
                let mut seen: Vec<Instant> = marks.iter().filter_map(|m| m.seen).collect();
                seen.sort();
                let longest = seen.windows(2).map(|w| (w[1] - w[0]).as_secs_f64() * 1e3).fold(0.0, f64::max);
                let first = seen.first().map_or(-1.0, |t| t.saturating_duration_since(begun).as_secs_f64() * 1e3);
                let wants = send!(i8; layer, c"wantsExtendedDynamicRangeContent") != 0;
                let mut told = Numbers::default();
                dope_show_get(show, &mut told, size_of::<Numbers>());
                let fine = is() == wide && wants == wide && (told.hdr != 0) == wide && seen.len() > 100;
                good &= fine;
                println!(
                    "MÄTT HDR {}{name}: lagret {}, omställt efter {}, {} bilder syntes, första efter {first:.0} ms, längsta uppehåll {longest:.0} ms, skärmen visar nu {:.2} gånger vitt",
                    if fine { "" } else { "FEL: " }, if is() { "HDR" } else { "vanligt" }, turned.map_or("aldrig".into(), |t| format!("{t:.0} ms")), seen.len(),
                    light(false)
                );
                println!("MÄTT   {}", Sight::of(window));
            }
            dope_show_free(show);
            dope_free(old);
            send!(window, c"close");
            send!(window, c"release");
            send!(layer, c"release");
            objc_autoreleasePoolPop(pool);
            good
        }
    }

    pub fn run() {
        if asleep() {
            println!("MÄTT OGILTIGT: skärmen sover, så inget mäts. Den väcks inte härifrån.");
            return;
        }
        if let Some([true, _]) = session() {
            println!("MÄTT OGILTIGT: sessionen är låst, så inget mäts.");
            return;
        }
        let made = |fps: u32, size: &str| {
            let source = format!("testsrc2=s={size}:r={fps},format=yuv420p");
            let film = Temp::with(&format!("fonster-{size}-{fps}.ts"), &ffmpeg(&["-f", "lavfi", "-i", &source, "-t", "7", "-c:v", "libx264", "-preset", "ultrafast", "-b:v", if size == SMALL { "3M" } else { "12M" }, "-f", "mpegts"], &[]));
            let address = CString::new(film.0.clone()).unwrap();
            (film, address)
        };
        let mut bad = 0;
        // SAFETY: the types are those of the methods, and this is the main thread.
        unsafe {
            let outer = objc_autoreleasePoolPush();
            let app = send!(class(c"NSApplication"), c"sharedApplication");
            send!(i8; app, c"setActivationPolicy:", 1 => isize); // No icon, and does not take focus.
            send!(app, c"finishLaunching");
            let mut link = null_mut();
            CVDisplayLinkCreateWithActiveCGDisplays(&mut link);
            CVDisplayLinkSetOutputCallback(link, tick, null_mut());
            println!("MÄTT skärmens klocka startade: {}", CVDisplayLinkStart(link));
            println!("MÄTT före: skärmen sover {}, sessionen [låst, på skärmen] {:?}", asleep(), session());
            // With `tackt` as filter only how fast the picture comes when a covered window is visible again is
            // measured.
            if std::env::args().any(|a| a == "tackt") {
                AHEAD.store(25, Relaxed);
                let source = format!("testsrc2=s={SMALL}:r=50,format=yuv420p");
                let film = Temp::with("fonster-tackt.ts", &ffmpeg(&["-f", "lavfi", "-i", &source, "-t", "90", "-c:v", "libx264", "-preset", "ultrafast", "-b:v", "2M", "-f", "mpegts"], &[]));
                let address = CString::new(film.0.clone()).unwrap();
                let turns = [
                    (Kept::Whole, true, 6.0), (Kept::Asked, true, 6.0), (Kept::New, true, 6.0), (Kept::Whole, false, 6.0), (Kept::Asked, false, 6.0), (Kept::Same, false, 6.0),
                    (Kept::Whole, true, 20.0), (Kept::New, true, 20.0),
                ];
                let all = turns.map(|(kept, edge, time)| covered(&address, kept, edge, time));
                CVDisplayLinkStop(link);
                CVDisplayLinkRelease(link);
                objc_autoreleasePoolPop(outer);
                all.iter().for_each(|told| println!("{told}"));
                return println!("MÄTT klart.");
            }
            // With `gomt` as filter only what is counted while the window is hidden is measured.
            if std::env::args().any(|a| a == "gomt") {
                let source = format!("testsrc2=s={SMALL}:r=50,format=yuv420p");
                let film = Temp::with("fonster-gomt.ts", &ffmpeg(&["-f", "lavfi", "-i", &source, "-t", "150", "-c:v", "libx264", "-preset", "ultrafast", "-b:v", "2M", "-f", "mpegts"], &[]));
                let address = CString::new(film.0.clone()).unwrap();
                AHEAD.store(25, Relaxed);
                let all = hidden(&address);
                CVDisplayLinkStop(link);
                CVDisplayLinkRelease(link);
                objc_autoreleasePoolPop(outer);
                all.iter().for_each(|told| println!("{told}"));
                assert!(!all.iter().any(|told| told.starts_with("GÖMT FEL")), "se raderna som börjar med GÖMT FEL");
                return println!("MÄTT klart.");
            }
            // With `hdr` as filter only the switch between ordinary picture and HDR is measured.
            if std::env::args().any(|a| a == "hdr") {
                let source = "testsrc2=s=1280x720:r=50,format=yuv420p10le";
                let hevc = ["-c:v", "libx265", "-preset", "ultrafast", "-x265-params", "log-level=error:colorprim=bt2020:transfer=smpte2084:colormatrix=bt2020nc:max-cll=1000,400"];
                let args = [&["-f", "lavfi", "-i", source, "-t", "7"], &hevc[..], &["-f", "mpegts"]].concat();
                let film = Temp::with("fonster-hdr.ts", &ffmpeg(&args, &[]));
                let address = CString::new(film.0.clone()).unwrap();
                let usual = made(50, "1280x720");
                AHEAD.store(25, Relaxed);
                let good = bright([&usual.1, &address]);
                CVDisplayLinkStop(link);
                CVDisplayLinkRelease(link);
                objc_autoreleasePoolPop(outer);
                assert!(good, "lagret ställdes inte om rätt");
                return println!("MÄTT klart.");
            }
            // The nine first, before anyone has had time to put another window on top.
            AHEAD.store(25, Relaxed);
            let small = [50, 60].map(|fps| (fps, made(fps, SMALL)));
            // With `nio` as filter only those are measured, three times over.
            let only = std::env::args().any(|a| a == "nio");
            let mut nines = Vec::new();
            for (fps, film) in small.iter().cycle().take(small.len() * if only { 3 } else { 1 }) {
                let (good, told) = nine(&film.1, *fps);
                bad += usize::from(!good);
                nines.push(told);
            }
            if only {
                CVDisplayLinkStop(link);
                CVDisplayLinkRelease(link);
                objc_autoreleasePoolPop(outer);
                return println!("MÄTT klart. OGILTIGA omgångar: {bad}");
            }
            let films: BTreeMap<u32, (Temp, CString)> = [25, 30, 50, 60, 100].map(|fps| (fps, made(fps, if fps == 50 { "1920x1080" } else { "1280x720" }))).into();
            // Metal or OpenGL, pictures per second, ms ahead, and whether it is redrawn all the time.
            // 100 pictures in 120 Hz is the same for the surfaces as 50 in 60 Hz, which this screen does not have.
            // 60 pictures divide evenly into 120 Hz. Then the requested time is at the same place in the screen
            // refresh all the time, and 2 ms at a time tests four places.
            let twice = [(true, 50, 25, false), (true, 50, 25, true), (true, 60, 25, false), (true, 60, 27, false), (true, 60, 29, false), (true, 60, 31, false)];
            let once = [(true, 25, 25, false), (true, 30, 25, false), (true, 100, 10, false), (false, 50, 0, false)];
            for (metal, fps, ahead, busy) in [&twice[..], &once, &twice].concat() {
                let address = &films[&fps].1;
                let pool = objc_autoreleasePoolPush();
                let window = send!(
                    send!(class(c"NSWindow"), c"alloc"), c"initWithContentRect:styleMask:backing:defer:",
                    Rect(80.0, 80.0, 960.0, 540.0) => Rect, 1 => usize, 2 => usize, 0 => i8
                );
                send!(window, c"setReleasedWhenClosed:", 0 => i8);
                let view = send!(window, c"contentView");
                let scale = send!(f64; window, c"backingScaleFactor");
                let (mut layer, mut context) = (null_mut(), null_mut());
                let mut error = [0 as c_char; 300];
                let show = if metal {
                    layer = send!(send!(class(c"CAMetalLayer"), c"alloc"), c"init");
                    send!(layer, c"setContentsScale:", scale => f64);
                    send!(view, c"setLayer:", layer => Raw);
                    send!(view, c"setWantsLayer:", 1 => i8);
                    dope_show_metal(layer, error.as_mut_ptr(), error.len())
                } else {
                    send!(view, c"setWantsBestResolutionOpenGLSurface:", 1 => i8);
                    let wanted = [5u32, 8, 24, 99, 0x4100, 0];
                    let format = send!(send!(class(c"NSOpenGLPixelFormat"), c"alloc"), c"initWithAttributes:", wanted.as_ptr() => *const u32);
                    context = send!(send!(class(c"NSOpenGLContext"), c"alloc"), c"initWithFormat:shareContext:", format => Raw, null_mut() => Raw);
                    send!(format, c"release");
                    send!(window, c"orderFrontRegardless");
                    send!(context, c"setView:", view => Raw);
                    send!(context, c"update");
                    send!(class(c"NSOpenGLContext"), c"clearCurrentContext");
                    dope_show_mac(context, error.as_mut_ptr(), error.len())
                };
                assert!(!show.is_null(), "{}", CStr::from_ptr(error.as_ptr()).to_string_lossy());
                send!(window, c"orderFrontRegardless");
                dope_show_size(show, 0, (960.0 * scale) as i32, (540.0 * scale) as i32, 1);
                let player = dope_new(null());
                dope_volume(player, 0.0);
                dope_show_player(show, player);
                AHEAD.store(ahead, Relaxed);
                dope_set(player, c"hwdec".as_ptr(), c"no".as_ptr());
                assert_eq!(dope_open(player, address.as_ptr()), 0);
                pump(1.0);
                let first = Sight::of(window);
                *MARKS.lock().unwrap() = Some(Vec::new());
                (TICKS.lock().unwrap().clear(), WORKS.lock().unwrap().clear(), SEEN.lock().unwrap().clear());
                let wrong = watched(window, CHECKS, || if busy { dope_show_redraw(show) });
                let marks = MARKS.lock().unwrap().take().unwrap_or_default();
                let ticks = std::mem::take(&mut *TICKS.lock().unwrap());
                let works = std::mem::take(&mut *WORKS.lock().unwrap());
                let screen = send!(window, c"screen");
                let most = if screen.is_null() { 0 } else { send!(isize; screen, c"maximumFramesPerSecond") };
                let way = if metal { format!("METAL, {ahead} ms i förväg{}", if busy { ", ritas om" } else { "" }) } else { "OPENGL".into() };
                let mut all = std::mem::take(&mut *SEEN.lock().unwrap());
                all.sort_by_key(|s| s.0);
                let known: Vec<Instant> = all.iter().filter_map(|s| s.1).collect();
                let last = Sight::of(window);
                let mut why: Vec<String> = wrong.iter().map(|(what, n)| format!("{what} ({n} av {CHECKS} kontroller)")).collect();
                why.extend([&first, &last].iter().filter_map(|s| s.wrong()).map(String::from));
                if metal && known.len() * 10 < all.len().max(1) * 9 {
                    why.push(format!("bara {} av {} lämnade ytor syntes", known.len(), all.len()));
                }
                let valid = why.is_empty();
                println!("MÄTT {}{way}, {fps} bilder/s: {} bilder av ungefär {}, skala {scale}, högst {most} Hz", if valid { "" } else { "OGILTIG: " }, marks.len(), fps as usize * CHECKS / 4);
                println!("MÄTT   innan: {first}");
                println!("MÄTT   efter: {last}");
                if valid {
                    told(metal.then_some(ahead), 1e3 / f64::from(fps), &marks, &works, &ticks);
                } else {
                    bad += 1;
                    println!("MÄTT   därför: {why:?}. Resten av omgången skrivs inte ut");
                }
                if metal {
                    let before = known.windows(2).filter(|w| w[1] < w[0]).count();
                    println!("MÄTT   lämnade ytor: {}, som aldrig syntes {}, som syntes före den förra {before}", all.len(), all.len() - known.len());
                }
                let begun = Instant::now();
                dope_show_free(show);
                println!("MÄTT   stängd på {:.1} ms", begun.elapsed().as_secs_f64() * 1e3);
                dope_free(player);
                send!(window, c"close");
                for object in [layer, context, window] {
                    send!(object, c"release");
                }
                objc_autoreleasePoolPop(pool);
                pump(0.1);
            }
            CVDisplayLinkStop(link);
            CVDisplayLinkRelease(link);
            objc_autoreleasePoolPop(outer);
            // Once more: only the end of the log is saved from the Mac.
            nines.iter().for_each(|told| println!("{told}"));
        }
        println!("MÄTT klart. {}", if bad > 0 { format!("OGILTIGA omgångar: {bad}") } else { "Fönstret syntes hela tiden".into() });
    }
}
