//! How close to the limit the decoding is, and the test of the GPU, through the interface.
use super::{Handle, fixed, with};
use crate::player::Trial;
use crate::swedish::say;
use crate::video::card::trial::Verdict;

/// New fields are added last in both, and the caller says how much of it it knows.
#[repr(C)]
#[derive(Clone, Copy, Default)]
pub struct Load {
    load: f64,
    picture_ms: f64,
    interval_ms: f64,
    skipped: u64,
    skipped_lately: i32,
    strain: i32,
    cores: i32,
    on_card: i32,
    coarse: u64,
    coarse_lately: i32,
    reserved: i32,
}

#[repr(C)]
#[derive(Clone, Copy)]
pub struct Try {
    state: i32,
    compared: i32,
    card_ms: f64,
    software_ms: f64,
    interval_ms: f64,
    card: [u8; 128],
    driver: [u8; 128],
    why: [u8; 256],
}

/// # Safety
/// `out` holds `size` bytes, or is null. `value` is one of the structs above.
unsafe fn give<T: Copy>(value: &T, out: *mut T, size: usize) {
    if !out.is_null() {
        // SAFETY: as above, and never more than `value` has.
        unsafe {
            out.cast::<u8>().write_bytes(0, size);
            out.cast::<u8>().copy_from_nonoverlapping((&raw const *value).cast(), size.min(size_of::<T>()));
        }
    }
}

/// # Safety
/// As `dope_new`. `out` holds `size` bytes, or is null.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_get_load(handle: *mut Handle, out: *mut Load, size: usize) {
    // SAFETY: according to the header.
    unsafe {
        let load = with(handle, None, |p| Some(p.player.as_ref()?.load())).flatten();
        let load = load.map_or(Load::default(), |l| Load {
            load: l.share.unwrap_or(0.0),
            picture_ms: l.picture,
            interval_ms: l.interval,
            skipped: l.skipped,
            skipped_lately: l.lately.min(i32::MAX as u64) as i32,
            strain: l.strain() as i32,
            cores: l.cores as i32,
            on_card: l.on_card.into(),
            coarse: l.coarse,
            coarse_lately: l.coarse_lately.min(i32::MAX as u64) as i32,
            reserved: 0,
        });
        give(&load, out, size);
    }
}

/// # Safety
/// As `dope_new`.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_try_card(handle: *mut Handle) -> i32 {
    // SAFETY: according to the header.
    let begun = unsafe { with(handle, false, |p| p.player.as_ref().is_some_and(|player| player.try_card())) };
    if begun == Some(true) { 0 } else { -1 }
}

/// # Safety
/// As `dope_new`. `out` holds `size` bytes, or is null.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_get_try(handle: *mut Handle, out: *mut Try, size: usize) {
    // SAFETY: according to the header.
    unsafe {
        let trial = with(handle, Trial::None, |p| p.player.as_ref().map_or(Trial::None, |player| player.trial()));
        give(&told(trial.unwrap_or_default()), out, size);
    }
}

fn told(trial: Trial) -> Try {
    let empty = Try { state: 0, compared: 0, card_ms: 0.0, software_ms: 0.0, interval_ms: 0.0, card: [0; 128], driver: [0; 128], why: [0; 256] };
    match trial {
        Trial::None => empty,
        Trial::Working => Try { state: 1, ..empty },
        Trial::Done { outcome, software, interval } => Try {
            state: match outcome.verdict {
                Verdict::Good => 2,
                Verdict::Slow => 3,
                Verdict::Wrong => 4,
                Verdict::Unsupported => 5,
                Verdict::NoCard => 6,
                Verdict::NotNow => 7,
                Verdict::Silent => 8,
            },
            compared: outcome.compared as i32,
            card_ms: outcome.time,
            software_ms: software,
            interval_ms: interval,
            card: fixed(&outcome.name),
            driver: fixed(&outcome.driver),
            why: fixed(&say(&outcome.why)),
        },
    }
}
