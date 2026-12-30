//! Randomness with a seed, and help to read what the decoders give.
use crate::common::{Temp, ffmpeg};
use dopeplayer::demux::{Demuxer, auto::Auto};
use dopeplayer::text::{Bitmap, Content, Cue, Decoder, Event, Text};
use std::alloc::{GlobalAlloc, Layout, System};
use std::cell::Cell;

pub struct Random(pub u32);

impl Random {
    pub fn next(&mut self) -> u32 {
        self.0 ^= self.0 << 13;
        self.0 ^= self.0 >> 17;
        self.0 ^= self.0 << 5;
        self.0
    }

    pub fn below(&mut self, limit: usize) -> usize {
        self.next() as usize % limit
    }

    pub fn flag(&mut self) -> bool {
        self.next() & 0x100 != 0
    }
}

pub fn text(cue: &Cue) -> &Text {
    match &cue.content {
        Content::Text(text) => text,
        Content::Bitmap(_) => panic!("en bild, inte text"),
    }
}

pub fn bitmap(cue: &Cue) -> &Bitmap {
    match &cue.content {
        Content::Bitmap(bitmap) => bitmap,
        Content::Text(_) => panic!("text, inte en bild"),
    }
}

/// The whole surface in RGBA, with the pictures in place.
pub fn canvas(event: &Event) -> Vec<u8> {
    let Event::Page(cue) = event else { return Vec::new() };
    let map = bitmap(cue);
    let (width, height) = (map.canvas.0 as usize, map.canvas.1 as usize);
    let mut out = vec![0; width * height * 4];
    for part in &map.parts {
        for (n, line) in part.rgba().chunks_exact(part.width as usize * 4).enumerate() {
            for (x, dot) in line.chunks_exact(4).enumerate() {
                let (x, y) = (x as i32 + part.x, n as i32 + part.y);
                if (0..width as i32).contains(&x) && (0..height as i32).contains(&y) {
                    let at = (y as usize * width + x as usize) * 4;
                    out[at..at + 4].copy_from_slice(dot);
                }
            }
        }
    }
    out
}

/// Each new picture that FFmpeg draws of the subtitle, in RGBA on a surface of the same size.
pub fn pictures(name: &str, data: &[u8], size: (u32, u32), before: &[&str]) -> Vec<Vec<u8>> {
    let file = Temp::with(name, data);
    let area = format!("{}x{}", size.0, size.1);
    let mut args = before.to_vec();
    args.extend(["-canvas_size", &area, "-i", &file.0, "-filter_complex", "[0:s]null[v]", "-map", "[v]"]);
    args.extend(["-fps_mode", "passthrough", "-f", "rawvideo", "-pix_fmt", "rgba"]);
    let raw = ffmpeg(&args, &[]);
    let one = size.0 as usize * size.1 as usize * 4;
    assert!(raw.len().is_multiple_of(one) && !raw.is_empty(), "{name}: {} bytes", raw.len());
    let mut frames: Vec<Vec<u8>> = raw.chunks_exact(one).map(<[u8]>::to_vec).collect();
    frames.dedup();
    frames
}

/// The largest difference, and how many pixels differ. The color of an entirely transparent pixel does
/// not matter.
pub fn difference(a: &[u8], b: &[u8]) -> (u8, usize) {
    assert_eq!(a.len(), b.len());
    let (mut worst, mut count) = (0, 0);
    for (a, b) in a.chunks_exact(4).zip(b.chunks_exact(4)) {
        if a[3] == 0 && b[3] == 0 {
            continue;
        }
        let most = (0..4).map(|n| a[n].abs_diff(b[n])).max().unwrap();
        worst = worst.max(most);
        count += usize::from(most > 0);
    }
    (worst, count)
}

/// The first text track in a file, all the way through the decoder.
pub fn decode(data: &[u8]) -> Vec<Event> {
    let mut demuxer = Auto::new(None, Default::default());
    demuxer.push(data);
    demuxer.finish();
    let mut packets = Vec::new();
    while let Some(packet) = demuxer.next_packet() {
        packets.push(packet);
    }
    let tracks = demuxer.tracks();
    let track = tracks.iter().find(|t| Decoder::new(t, 0).is_some()).expect("inget textspår");
    let mut decoder = Decoder::new(track, 0).unwrap();
    let mut out = Vec::new();
    for packet in packets.iter().filter(|p| p.track == track.id) {
        out.extend(decoder.decode(packet, packet.pts.map(|t| t as i64)));
    }
    out.extend(decoder.finish());
    out
}

/// Counts memory per thread, so that the tests do not disturb each other.
struct Counting;

thread_local! {
    static USED: Cell<isize> = const { Cell::new(0) };
    static PEAK: Cell<isize> = const { Cell::new(0) };
}

fn count(change: isize) {
    let used = USED.get() + change;
    USED.set(used);
    PEAK.set(PEAK.get().max(used));
}

unsafe impl GlobalAlloc for Counting {
    unsafe fn alloc(&self, layout: Layout) -> *mut u8 {
        count(layout.size() as isize);
        unsafe { System.alloc(layout) }
    }

    unsafe fn dealloc(&self, at: *mut u8, layout: Layout) {
        count(-(layout.size() as isize));
        unsafe { System.dealloc(at, layout) }
    }
}

#[global_allocator]
static ALLOCATOR: Counting = Counting;

/// How many MB more memory was used at the peak.
pub fn peak(work: impl FnOnce()) -> f64 {
    let before = USED.get();
    PEAK.set(before);
    work();
    (PEAK.get() - before) as f64 / f64::from(1 << 20)
}
