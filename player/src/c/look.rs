//! What a file contains, and a picture from it, without anything playing.
use super::{Handle, Inner, codec_name, fixed, local, string, with, write_png};
use crate::audio::decoder::can_play;
use crate::demux::{Codec, PageKind};
use crate::look::{Line, contents, picture};
use crate::record::Fail;
use crate::swedish::say;
use crate::text;
use std::ffi::c_char;
use std::panic::{AssertUnwindSafe, catch_unwind};

#[repr(C)]
#[derive(Default)]
pub struct Contents {
    seconds: f64,
    count: i32,
    reserved: i32,
    container: [u8; 20],
    error: Words,
    reason: i32,
    more: i32,
}

#[repr(C)]
pub struct Words([u8; 236]);

impl Default for Words {
    fn default() -> Self {
        Self([0; 236])
    }
}

#[repr(C)]
pub struct Content {
    kind: i32,
    default: i32,
    forced: i32,
    hearing_impaired: i32,
    described: i32,
    width: i32,
    height: i32,
    aspect: [i32; 2],
    turn: i32,
    hdr: i32,
    sample_rate: i32,
    channels: i32,
    text_number: i32,
    rate: f64,
    codec: [u8; 20],
    format: [u8; 40],
    language: [u8; 20],
    name: [u8; 128],
    layer: i32,
    audio_number: i32,
    atmos: i32,
    reserved: i32,
}

/// The subtitles in the same track become one row each.
fn rows(line: &Line, texts: &mut i32, sounds: &mut i32) -> Vec<Content> {
    let track = &line.track;
    let kind = match track.codec {
        c if c.is_video() => 0,
        Codec::Unknown(_) => return Vec::new(),
        c if text::can_decode(c) => 2,
        _ => 1,
    };
    let (video, audio) = (line.video, line.audio.filter(|_| kind == 1));
    // The number that "record-audio-track" wants.
    let mut sound = -1;
    if kind == 1 && can_play(track.codec) {
        sound = *sounds;
        *sounds += 1;
    }
    let row = |page: Option<&crate::demux::TextPage>, number: i32| Content {
        kind,
        default: track.default.into(),
        forced: track.forced.into(),
        hearing_impaired: page.is_some_and(|p| p.hearing_impaired).into(),
        described: track.described.into(),
        width: video.map_or(0, |v| v.width as i32),
        height: video.map_or(0, |v| v.height as i32),
        aspect: video.map_or([0; 2], |v| [v.display.0 as i32, v.display.1 as i32]),
        turn: i32::from(track.turn & 3) * 90,
        hdr: match line.colour.map_or(2, |c| c.transfer) {
            16 => 1,
            18 => 2,
            _ => 0,
        },
        sample_rate: audio.map_or(0, |a| a.rate as i32),
        channels: audio.map_or(0, |a| a.channels as i32),
        text_number: number,
        rate: line.rate,
        codec: fixed(&codec_name(track.codec, line.layer)),
        format: fixed(line.format.as_deref().unwrap_or("")),
        language: fixed(page.and_then(|p| p.language.as_deref()).or(track.language.as_deref()).unwrap_or("")),
        name: fixed(track.name.as_deref().unwrap_or("")),
        layer: line.layer.into(),
        audio_number: sound,
        atmos: line.atmos.into(),
        reserved: 0,
    };
    // The number that "record-text" wants. It exists only for what is text.
    let mut number = || {
        if matches!(track.codec, Codec::DvbSubtitle | Codec::Pgs | Codec::VobSub) {
            return -1;
        }
        *texts += 1;
        *texts - 1
    };
    if kind != 2 {
        return vec![row(None, -1)];
    }
    if track.pages.is_empty() {
        return if track.codec == Codec::Teletext { Vec::new() } else { vec![row(None, number())] };
    }
    let shown = track.pages.iter().filter(|p| !matches!(p.kind, PageKind::Teletext { subtitle: false, .. }));
    shown.map(|p| row(Some(p), number())).collect()
}

/// What is needed for reading, without the player being locked while it goes on.
///
/// # Safety
/// As `dope_set`.
unsafe fn open(handle: *mut Handle, address: *const c_char) -> Option<Result<(crate::player::Source, crate::demux::keys::Keys), Fail>> {
    // SAFETY: according to the header.
    unsafe {
        let address = string(address)?;
        let opened = local(&address);
        with(handle, None, |p: &mut Inner| Some(p.source(&address, opened).map(|s| (s, p.keys.clone())))).flatten()
    }
}

fn careful<T, E: From<&'static str>>(run: impl FnOnce() -> Result<T, E>) -> Result<T, E> {
    catch_unwind(AssertUnwindSafe(run)).unwrap_or(Err("internal error".into()))
}

/// # Safety
/// As `dope_new`. `out` holds `size` bytes, and `tracks` holds `count` tracks of `each` bytes.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_look(
    handle: *mut Handle, address: *const c_char, out: *mut Contents, size: usize, tracks: *mut Content, each: usize, count: i32,
) -> i32 {
    // SAFETY: according to the header.
    unsafe {
        let Some(input) = open(handle, address) else { return -1 };
        let found = input.and_then(|(input, keys)| careful(|| contents(input, &keys)));
        let mut answer = Contents::default();
        let result = match found {
            Ok(found) => {
                let (mut texts, mut sounds) = (0, 0);
                let all: Vec<Content> = found.lines.iter().flat_map(|l| rows(l, &mut texts, &mut sounds)).collect();
                (answer.seconds, answer.count, answer.container) = (found.seconds, all.len() as i32, fixed(found.container.unwrap_or("")));
                if !tracks.is_null() {
                    for (n, row) in all.iter().enumerate().take(count.max(0) as usize) {
                        let to = tracks.cast::<u8>().add(n * each);
                        to.write_bytes(0, each);
                        to.copy_from_nonoverlapping((&raw const *row).cast(), each.min(size_of::<Content>()));
                    }
                }
                0
            }
            Err(error) => {
                answer.error = Words(fixed(&say(&error.text)));
                answer.reason = error.cause as i32;
                -1
            }
        };
        if !out.is_null() {
            out.cast::<u8>().write_bytes(0, size);
            out.cast::<u8>().copy_from_nonoverlapping((&raw const answer).cast(), size.min(size_of::<Contents>()));
        }
        result
    }
}

/// # Safety
/// As `dope_new`. `size` can be written to.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_picture(handle: *mut Handle, address: *const c_char, seconds: f64, width: i32, size: *mut usize) -> *mut u8 {
    // SAFETY: according to the header.
    unsafe {
        if size.is_null() {
            return std::ptr::null_mut();
        }
        let input = open(handle, address).unwrap_or(Err("".into())).ok();
        let seconds = if seconds.is_finite() { seconds.max(0.0) } else { 0.0 };
        let png = input.and_then(|(input, keys)| careful(|| Ok::<_, String>(picture(input, &keys, seconds, width.max(0) as usize)?.png())).ok().flatten());
        write_png(png, size)
    }
}
