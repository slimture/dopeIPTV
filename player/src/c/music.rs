//! What only music has, through the interface.
use super::{Handle, Inner, Player, Url, alter, between, is_address, local, source, string, with, write_text};
use crate::audio::{effects::Bands, scope::FLOOR};
use crate::player::{Even, MOST_BAND, Opener};
use crate::demux::Tags;
use std::ffi::c_char;
use std::sync::Arc;

/// What the listener has chosen, until there is a player and for the next one.
#[derive(Default)]
pub struct Settings {
    bands: Bands,
    night: bool,
    even: Option<Even>,
    /// Only the audio, from the next opening.
    blind: bool,
}

impl Settings {
    pub fn apply(&self, player: &Player) {
        player.set_equalizer(self.bands);
        player.set_night_mode(self.night);
        player.set_replaygain(self.even);
        player.show_video(!self.blind);
    }

    pub fn set(&mut self, name: &str, value: &str) -> Result<(), ()> {
        match name {
            "equalizer" => {
                let most = f64::from(MOST_BAND);
                let bands = value.split(',').filter(|_| !value.is_empty()).map(|v| between(v, -most, most).map(|v| v as f32));
                let bands = bands.collect::<Result<Vec<_>, _>>()?;
                self.bands = if bands.is_empty() { Bands::default() } else { bands.try_into().map_err(drop)? };
            }
            "video" => self.blind = !yes(if value.is_empty() { "yes" } else { value })?,
            "night-mode" => self.night = yes(value)?,
            "replaygain" => {
                self.even = match value {
                    "" | "no" => None,
                    "track" => Some(Even::Track),
                    "album" => Some(Even::Album),
                    _ => return Err(()),
                }
            }
            _ => return Err(()),
        }
        Ok(())
    }
}

/// Off when nothing is said.
fn yes(value: &str) -> Result<bool, ()> {
    match value {
        "yes" => Ok(true),
        "no" | "" => Ok(false),
        _ => Err(()),
    }
}

impl Inner {
    fn tags(&self) -> Option<Arc<Tags>> {
        self.player.as_ref().and_then(Player::tags)
    }
}

/// # Safety
/// As `dope_new`. `name` ends with a zero and `out` holds `size` bytes, or is null.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_tag(handle: *mut Handle, name: *const c_char, out: *mut c_char, size: usize) -> usize {
    // SAFETY: according to the header.
    unsafe {
        let name = string(name).unwrap_or_default();
        let value = with(handle, None, |p| {
            let tags = p.tags()?;
            match &*name {
                "cover" => tags.cover.as_ref().map(|c| c.mime.clone()),
                name => tags.get(name).map(Into::into),
            }
        });
        write_text(&value.flatten().unwrap_or_default(), out, size)
    }
}

/// # Safety
/// As `dope_new`. `size` can be written to.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_cover(handle: *mut Handle, size: *mut usize) -> *mut u8 {
    // SAFETY: according to the header.
    unsafe {
        if size.is_null() {
            return std::ptr::null_mut();
        }
        let cover = with(handle, None, |p| p.tags()?.cover.clone()).flatten();
        size.write(cover.as_ref().map_or(0, |c| c.data.len()));
        cover.map_or(std::ptr::null_mut(), |c| Box::into_raw(c.data.clone().into_boxed_slice()).cast())
    }
}

/// # Safety
/// As `dope_new`. `address` is null or ends with a zero.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_next(handle: *mut Handle, address: *const c_char) -> i32 {
    // SAFETY: according to the header.
    unsafe {
        let next = match string(address) {
            Some(address) if is_address(&address) && Url::parse(&address).is_err() => return -1,
            None if !address.is_null() => return -1,
            next => next,
        };
        let queue = |p: &mut Inner| {
            let options = p.options.clone();
            let opener = next.map(|address| -> Opener { Arc::new(move || source(&address, local(&address), &options).map_err(|e| e.text)) });
            p.player.as_ref().map_or(-1, |player| {
                player.queue(opener);
                0
            })
        };
        alter(handle, -1, queue).unwrap_or(-1)
    }
}

/// # Safety
/// As `dope_new`.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_passed(handle: *mut Handle) -> i64 {
    // SAFETY: according to the header.
    unsafe { with(handle, 0, |p| p.player.as_ref().map_or(0, |p| p.passed() as i64)) }.unwrap_or(0)
}

/// # Safety
/// As `dope_new`. `bands` holds `band_count` numbers and `wave` twice `wave_count`, or are null.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_scope(handle: *mut Handle, bands: *mut f32, band_count: i32, wave: *mut f32, wave_count: i32) -> i32 {
    const MOST: i32 = 1 << 16;
    // SAFETY: according to the header.
    unsafe {
        let count = |to: *mut f32, count: i32| if to.is_null() { 0 } else { count.clamp(0, MOST) as usize };
        let (mut levels, mut samples) = (vec![FLOOR; count(bands, band_count)], vec![[0.0; 2]; count(wave, wave_count)]);
        let rate = with(handle, 0, |p| p.player.as_ref().map_or(0, |p| p.scope(&mut levels, &mut samples))).unwrap_or(0);
        if !bands.is_null() {
            bands.copy_from_nonoverlapping(levels.as_ptr(), levels.len());
        }
        if !wave.is_null() {
            wave.copy_from_nonoverlapping(samples.as_ptr().cast(), 2 * samples.len());
        }
        rate as i32
    }
}
