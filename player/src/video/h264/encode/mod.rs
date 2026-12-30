//! An H.264 encoder in software, for transcoding what is being broadcast right now.
//! Written from ITU-T H.264 (08/2021).
//!
//! Pictures in, one access unit out for each. The measure is live streaming on a
//! computer without a GPU: four threads must keep up with 1080p50. Most things are therefore
//! chosen by SATD, what remains after the Hadamard transform, and nothing
//! is computed for real more than once.
//!
//! ```no_run
//! # use dopeplayer::video::{Picture, h264::encode::{Encoder, Rate, Settings}};
//! # fn send(_: Vec<u8>) {}
//! # fn all(pictures: Vec<Picture>) {
//! let rate = Rate::Target { average: 4_000_000, most: 5_000_000, buffer: 5_000_000 };
//! let mut encoder = Encoder::new(Settings { rate_control: rate, ..Settings::new(&pictures[0].format) });
//! for picture in &pictures {
//!     encoder.push(picture, false);
//!     while let Some(coded) = encoder.next_coded() {
//!         send(coded.annexb());
//!     }
//! }
//! # }
//! ```
mod bits;
mod code;
mod filter;
mod intra;
mod lanes;
mod mb;
mod motion;
mod planes;
mod rate;
mod rows;
mod sets;
mod source;
mod steps;

use self::bits::{Cabac, nal};
use self::code::{Coder, Job, RING};
use self::mb::{Kind, Mb, Mv, Rest, Scribe, Slice};
use self::planes::{Reference, Shared, Source};
use self::rate::{BARE, Control, Need};
use self::rows::{Board, Work};
use self::sets::Header;
use self::source::Input;
use super::Kind as PictureKind;
use crate::demux::Packet;
use crate::video::{Colour, Picture, VideoFormat};
use std::collections::VecDeque;
use std::sync::{Arc, Mutex};
use std::sync::atomic::{AtomicUsize, Ordering};

pub use self::rate::Rate;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Profile {
    /// Without 8x8 blocks. For receivers that cannot handle more.
    Main,
    High,
}

#[derive(Debug, Clone, PartialEq)]
pub struct Settings {
    pub width: usize,
    pub height: usize,
    /// Pictures per second, as a fraction.
    pub rate: (u32, u32),
    /// The shape of the picture on the screen. 0 means square pixels.
    pub aspect: (u32, u32),
    pub colour: Colour,
    pub profile: Profile,
    pub rate_control: Rate,
    /// The stream must be cuttable into segments this long, in 90 kHz: a picture that
    /// needs nothing before it comes first in each.
    pub segment: u64,
    pub threads: usize,
    /// Flat and textured areas get different QP, by how visible errors are there.
    /// 0 is off and 1 normal.
    pub adapt: f32,
    /// This many pictures in a row may be predicted from both the one before and the
    /// one after. It saves bits, but each picture must wait for the one after.
    pub b_pictures: usize,
}

impl Settings {
    /// The usual settings for pictures of a given format.
    pub fn new(format: &VideoFormat) -> Self {
        let threads = std::thread::available_parallelism().map_or(4, |n| n.get()).min(8);
        Self {
            width: format.width,
            height: format.height,
            rate: format.rate,
            aspect: format.aspect,
            colour: format.colours(),
            profile: Profile::High,
            rate_control: Rate::Quality(23.0),
            segment: 2 * 90_000,
            threads,
            adapt: 1.0,
            b_pictures: 0,
        }
    }

    fn references(&self) -> u32 {
        if self.b_pictures > 0 { 2 } else { 1 }
    }

    /// The highest bit rate, for the level.
    fn peak(&self) -> u32 {
        if let Rate::Target { most, .. } = self.rate_control { most } else { 0 }
    }

    /// This many pictures of each kind are in a segment: P, B and I.
    fn share(&self) -> [f64; 3] {
        let others = (self.segment as f64 / 90_000.0 * self.per_second() - 1.0).max(0.0);
        let runs = others / (self.b_pictures + 1) as f64;
        [runs, others - runs, 1.0]
    }

    fn per_second(&self) -> f64 {
        f64::from(self.rate.0.max(1)) / f64::from(self.rate.1.max(1))
    }
}

/// An encoded picture.
#[derive(Debug, Clone)]
pub struct Coded {
    /// The NAL units without start code or length, in order.
    pub nals: Vec<Vec<u8>>,
    /// When it is to be shown and decoded, in 90 kHz. `dts` is never later, and
    /// can be before zero at the start.
    pub pts: i64,
    pub dts: i64,
    pub duration: u64,
    /// The stream can be read starting here.
    pub keyframe: bool,
    pub kind: PictureKind,
    /// The mean of the blocks' QP.
    pub qp: f32,
}

impl Coded {
    /// As in transport streams, with start codes, delimiters and parameters.
    pub fn annexb(&self) -> Vec<u8> {
        self.join(|_| true, |_| [0, 0, 0, 1])
    }

    /// As in MP4: the length before each unit, and the parameters in `avcc`.
    pub fn avcc(&self) -> Vec<u8> {
        self.join(|kind| !matches!(kind, 7..=9), |length| (length as u32).to_be_bytes())
    }

    fn join(&self, wanted: impl Fn(u8) -> bool, before: impl Fn(usize) -> [u8; 4]) -> Vec<u8> {
        let mut out = Vec::with_capacity(self.nals.iter().map(|n| n.len() + 4).sum());
        for nal in self.nals.iter().filter(|n| wanted(n[0] & 31)) {
            out.extend(before(nal.len()));
            out.extend(nal);
        }
        out
    }

    /// Like the packets from the readers, with start codes.
    pub fn packet(&self, track: u32) -> Packet {
        Packet {
            track,
            pts: Some(self.pts.max(0) as u64),
            ahead: Some((self.pts - self.dts) as u64),
            duration: Some(self.duration),
            keyframe: self.keyframe,
            data: self.annexb(),
            ..Packet::default()
        }
    }
}

/// A picture with everything that encoding leaves behind.
struct Frame {
    reference: Reference,
    mbs: Shared<Mb>,
}

/// A picture that has been read in and given a look, but is not encoded.
struct Waiting {
    input: Arc<Input>,
    pts: i64,
    /// The time since the picture before, in seconds. Missing after a jump backwards.
    passed: Option<f64>,
    /// Number in the order they are shown, since the latest key frame.
    order: u32,
    key: bool,
    need: Need,
}

pub struct Encoder {
    settings: Settings,
    width: usize,
    height: usize,
    sps: Vec<u8>,
    pps: Vec<u8>,
    vertical: i32,
    control: Control,
    coders: Vec<Coder>,
    rests: Shared<Rest>,
    /// The previous picture as it came, to compare with.
    before: Option<Arc<Input>>,
    /// Waiting for a picture after them to be predicted from.
    held: Vec<Waiting>,
    /// The two latest pictures that others are predicted from, the newest last.
    past: [Option<Box<Frame>>; 2],
    hints: [Vec<Mv>; 2],
    /// The latest of them as it came.
    anchor: Option<Arc<Input>>,
    spare: Vec<Box<Frame>>,
    old: Vec<Arc<Input>>,
    /// When the latest segment began, and the time of the previous picture.
    segment: Option<i64>,
    last: Option<i64>,
    /// The times in order, and the latest that became `dts`.
    times: VecDeque<i64>,
    clock: Option<i64>,
    order: u32,
    keys: u32,
    references: u32,
    coded: VecDeque<Coded>,
    /// The pictures as the decoder is to see them, with their times.
    seen: VecDeque<(i64, [Vec<u8>; 3])>,
    keep: bool,
}

impl Encoder {
    pub fn new(settings: Settings) -> Self {
        let mut settings = settings;
        // 4:2:0 has one color sample per two, so the sides must be even.
        (settings.width, settings.height) = ((settings.width & !1).max(2), (settings.height & !1).max(2));
        settings.threads = settings.threads.clamp(1, 64);
        let (width, height) = (settings.width.div_ceil(16), settings.height.div_ceil(16));
        Self {
            width,
            height,
            sps: nal(sets::head(7, true), &sets::sps(&settings)),
            pps: nal(sets::head(8, true), &sets::pps(&settings)),
            vertical: sets::level(&settings).1.min(500),
            control: Control::new(settings.rate_control, width * height, settings.per_second(), settings.share()),
            coders: (0..settings.threads).map(|_| Coder::new(settings.profile == Profile::High)).collect(),
            rests: Shared::new(Rest::new(), RING * width),
            before: None,
            held: Vec::new(),
            past: [None, None],
            hints: [Vec::new(), Vec::new()],
            anchor: None,
            spare: Vec::new(),
            old: Vec::new(),
            segment: None,
            last: None,
            times: VecDeque::new(),
            clock: None,
            order: 0,
            keys: 0,
            references: 0,
            coded: VecDeque::new(),
            seen: VecDeque::new(),
            keep: false,
            settings,
        }
    }

    pub fn settings(&self) -> &Settings {
        &self.settings
    }

    pub fn sps(&self) -> &[u8] {
        &self.sps
    }

    pub fn pps(&self) -> &[u8] {
        &self.pps
    }

    /// AVCDecoderConfigurationRecord (ISO/IEC 14496-15), for `avcC` in MP4.
    pub fn avcc(&self) -> Vec<u8> {
        let mut out = vec![1, self.sps[1], self.sps[2], self.sps[3], 0xff, 0xe1];
        out.extend((self.sps.len() as u16).to_be_bytes());
        out.extend(&self.sps);
        out.push(1);
        out.extend((self.pps.len() as u16).to_be_bytes());
        out.extend(&self.pps);
        if self.settings.profile == Profile::High {
            out.extend([0xfd, 0xf8, 0xf8, 0]);
        }
        out
    }

    /// The codec the way HLS wants it in CODECS.
    pub fn codec(&self) -> String {
        format!("avc1.{:02X}{:02X}{:02X}", self.sps[1], self.sps[2], self.sps[3])
    }

    /// Adds a picture. It must have the size in the settings; if it is
    /// smaller the edge is repeated. With `key` a new segment of the stream begins here.
    pub fn push(&mut self, picture: &Picture, key: bool) {
        let plain;
        let picture = if picture.format.sampling == crate::video::Sampling::C420 && picture.format.depth == (8, 8) {
            picture
        } else {
            plain = Arc::new(picture.clone()).plain();
            &plain
        };
        let input = self.old.iter().position(|i| Arc::strong_count(i) == 1).map(|i| self.old.swap_remove(i));
        let input = input.unwrap_or_else(|| Arc::new(Input::new(self.width, self.height)));
        // SAFETY: nobody else has the picture, and each row has a single thread.
        self.share(|_, row| unsafe { input.fill(picture, row) });
        let before = self.before.take();
        self.share(|_, row| unsafe { input.look(before.as_deref(), row) });

        let pts = match picture.pts {
            Some(pts) => pts as i64,
            None => self.last.map_or(0, |last| last + self.duration() as i64),
        };
        let sum = |f: fn(&source::Glance) -> u32| input.glances().iter().map(|g| f64::from(f(g))).sum::<f64>();
        let (effort, alone) = (sum(|g| g.inter), sum(|g| g.intra));
        let cut = before.is_some() && effort > 0.75 * alone && alone > 20.0 * (self.width * self.height) as f64;
        // Time can jump backwards when the stream starts over.
        let jump = self.last.is_some_and(|last| pts <= last);
        let due = self.segment.is_none_or(|start| pts - start >= self.settings.segment as i64 || jump);
        let key = key || before.is_none() || due;
        if key {
            // The segments keep the pace even if a picture came a little late.
            let next = self.segment.map_or(pts, |start| start + self.settings.segment as i64);
            self.segment = Some(if due && !jump && pts - next < self.duration() as i64 { next } else { pts });
        }
        let passed = self.last.map(|last| (pts - last).min(90_000) as f64 / 90_000.0).filter(|_| !jump);
        self.last = Some(pts);
        let until = (self.segment.unwrap_or(pts) + self.settings.segment as i64 - pts) as f64 / self.duration() as f64;
        let slice = if key || cut { Slice::I } else { Slice::P };
        let effort = if slice == Slice::I { alone } else { effort };
        let need = Need { slice, effort, usual: effort, alone, until, cut };
        self.old.extend(before);
        self.before = Some(input.clone());
        self.order = if key { 0 } else { self.order + 1 };
        let waiting = Waiting { input, pts, passed, order: self.order, key, need };
        if slice == Slice::I {
            self.finish();
            self.times.push_back(pts);
            self.code(waiting);
        } else {
            self.times.push_back(pts);
            self.held.push(waiting);
            if self.held.len() > self.settings.b_pictures {
                self.finish();
            }
        }
    }

    /// Encodes what is waiting for pictures that are not coming: the last from the picture
    /// before, and then those in between.
    pub fn finish(&mut self) {
        let Some(last) = self.held.pop() else { return };
        let mut between = std::mem::take(&mut self.held);
        between.iter_mut().for_each(|w| w.need.slice = Slice::B);
        // The motion is seen one picture at a time. Over several it is added up, and
        // corrected.
        let size = self.width * self.height;
        let sum = |inputs: &[&Waiting], sign: i16| -> Shared<Mv> {
            let one = |at: usize| inputs.iter().map(|w| w.input.glances()[at].mv).fold([0i16; 2], |a, b| [a[0].saturating_add(b[0]), a[1].saturating_add(b[1])]);
            (0..size).map(|at| one(at).map(|v| v.clamp(-1000, 1000) * sign)).collect()
        };
        let all: Vec<&Waiting> = between.iter().chain([&last]).collect();
        let mut hints = Vec::new();
        for n in 0..all.len() {
            let own = [sum(&all[..=n], 1), sum(&all[n + 1..], -1)];
            if let Some(anchor) = self.anchor.clone().filter(|_| all.len() > 1) {
                let width = self.width;
                self.share(|_, row| {
                    let part = row * width..(row + 1) * width;
                    // SAFETY: each row has a single thread.
                    let [before, after] = [0, 1].map(|list| unsafe { own[list].write(part.clone()) });
                    all[n].input.track(&anchor, row, before);
                    if n + 1 < all.len() {
                        all[n].input.track(&all[all.len() - 1].input, row, after);
                    }
                });
            }
            // SAFETY: the threads are done.
            hints.push(own.map(|mvs| unsafe { mvs.read(0..size) }.iter().map(|mv| mv.map(|v| 8 * v)).collect::<Vec<_>>()));
        }
        let others = between.iter().map(|w| w.need.effort).sum::<f64>();
        let usual = (last.need.effort + others) / (between.len() + 1) as f64;
        between.iter_mut().for_each(|w| w.need.usual = usual);
        let last = Waiting { need: Need { effort: last.need.effort + 0.5 * others, usual, ..last.need }, ..last };
        self.hints = hints.pop().expect("one for each picture");
        self.code(last);
        for (waiting, hints) in between.drain(..).zip(hints) {
            self.hints = hints;
            self.code(waiting);
        }
        self.held = between;
    }

    /// From this time the next picture becomes a key frame.
    pub fn due(&self) -> Option<i64> {
        self.segment.map(|start| start + self.settings.segment as i64)
    }

    /// The next encoded picture, in the order they are to be decoded.
    pub fn next_coded(&mut self) -> Option<Coded> {
        self.coded.pop_front()
    }

    /// For the tests: save each picture as the decoder is to see it.
    #[doc(hidden)]
    pub fn keep(&mut self) {
        self.keep = true;
    }

    #[doc(hidden)]
    pub fn seen(&mut self) -> Option<(i64, [Vec<u8>; 3])> {
        self.seen.pop_front()
    }

    fn duration(&self) -> u64 {
        (90_000 * u64::from(self.settings.rate.1.max(1)) / u64::from(self.settings.rate.0.max(1))).max(1)
    }

    /// Runs `f` for each row of macroblocks, on all threads.
    fn share(&mut self, f: impl Fn(&mut Coder, usize) + Sync) {
        let (next, rows) = (AtomicUsize::new(0), self.height);
        self.crew(|coder| {
            loop {
                let row = next.fetch_add(1, Ordering::Relaxed);
                if row >= rows {
                    break;
                }
                f(coder, row);
            }
        });
    }

    /// Runs `f` once on each thread.
    fn crew(&mut self, f: impl Fn(&mut Coder) + Sync) {
        let (first, others) = self.coders.split_first_mut().expect("at least one thread");
        std::thread::scope(|scope| {
            for coder in others {
                scope.spawn(|| f(coder));
            }
            f(first);
        });
    }

    /// QP for each macroblock: lower where it is flat and errors show.
    fn spread(&self, input: &Input, qp: f64) -> Vec<u8> {
        let glances = input.glances();
        let size = |g: &source::Glance| (f64::from(g.energy) + 200.0).log2();
        let mean = glances.iter().map(size).sum::<f64>() / glances.len() as f64;
        let strength = f64::from(self.settings.adapt);
        let one = |g| (qp + strength * (size(g) - mean).clamp(-6.0, 4.0)).round().clamp(f64::from(steps::LOWEST), f64::from(steps::HIGHEST)) as u8;
        glances.iter().map(one).collect()
    }

    fn code(&mut self, waiting: Waiting) {
        let Waiting { input, pts, passed, order, key, mut need } = waiting;
        if key {
            self.references = 0;
        }
        self.control.pass(passed.unwrap_or(0.0));
        let new = || Box::new(Frame { reference: Reference::new(16 * self.width, 16 * self.height), mbs: Shared::new(Mb::new(Kind::Skip, 0), self.width * self.height) });
        let frame = self.spare.pop().unwrap_or_else(new);
        let past = std::mem::take(&mut self.past);
        let reference = need.slice != Slice::B;
        let mut qp = self.control.choose(&need);
        let (body, mean) = loop {
            let qps = self.spread(&input, qp);
            let mean = (qps.iter().map(|&q| u32::from(q)).sum::<u32>() as f32) / qps.len() as f32;
            let idr = key.then_some(self.keys % 2);
            let header = Header { slice: need.slice, idr, reference, frame_num: self.references, order, qp: mean.round() as u8 };
            let from = match need.slice {
                Slice::I => [None, None],
                Slice::P => [past[1].as_deref(), None],
                Slice::B => [past[0].as_deref(), past[1].as_deref()],
            };
            let body = self.picture(&input, &frame, from, &header, (&qps, qp >= BARE));
            match self.control.again(8.0 * body.len() as f64, qp) {
                Some(higher) => {
                    qp = higher;
                    // Better the previous picture once more than nothing at all.
                    if qp >= BARE && need.slice == Slice::I && !key {
                        need.slice = Slice::P;
                        self.hints = [vec![[0; 2]; self.width * self.height], Vec::new()];
                    }
                }
                None => break (body, mean),
            }
        };
        self.control.settle(&need, qp, 8.0 * body.len() as f64);
        if self.keep {
            self.seen.push_back((pts, self.visible(&frame.reference)));
        }
        let (kind, slices) = match need.slice {
            Slice::I => (PictureKind::I, 0x10),
            Slice::P => (PictureKind::P, 0x30),
            Slice::B => (PictureKind::B, 0x50),
        };
        let mut nals = vec![vec![9, slices]];
        if key {
            nals.extend([self.sps.clone(), self.pps.clone()]);
            self.keys += 1;
        }
        nals.push(nal(sets::head(if key { 5 } else { 1 }, reference), &body));
        let [older, newer] = past;
        if reference {
            self.references += 1;
            self.spare.extend(older);
            self.anchor = Some(input);
            self.past = [newer, Some(frame)];
        } else {
            self.spare.push(frame);
            self.past = [older, newer];
        }
        // With B pictures everything is decoded one picture before it is shown.
        let duration = self.duration();
        let time = self.times.pop_front().unwrap_or(pts);
        let dts = if self.settings.b_pictures == 0 { pts } else { self.clock.filter(|_| passed.is_some() || !key).unwrap_or(pts - duration as i64) };
        self.clock = Some(time);
        self.coded.push_back(Coded { nals, pts, dts, duration, keyframe: key, kind, qp: mean });
    }

    fn visible(&self, reference: &Reference) -> [Vec<u8>; 3] {
        let planes = [&reference.luma[0], &reference.chroma[0], &reference.chroma[1]];
        [0, 1, 2].map(|n| {
            let (w, h) = if n == 0 { (self.settings.width, self.settings.height) } else { (self.settings.width / 2, self.settings.height / 2) };
            // SAFETY: the picture is finished, and no thread is running.
            let data = unsafe { planes[n].whole() };
            (0..h).flat_map(|y| &data[planes[n].at(0, y as isize)..][..w]).copied().collect()
        })
    }

    /// Encodes a picture: the slice with its header.
    fn picture(&mut self, input: &Input, frame: &Frame, from: [Option<&Frame>; 2], header: &Header, (qps, bare): (&[u8], bool)) -> Vec<u8> {
        let (width, height, vertical) = (self.width, self.height, self.vertical);
        let rests = std::mem::replace(&mut self.rests, Shared::new(Rest::new(), 0));
        let hints = std::mem::take(&mut self.hints);
        let job = Job {
            width,
            height,
            slice: header.slice,
            input,
            // SAFETY: the pictures are finished and are not written any more.
            from: from.map(|frame| frame.map(|f| unsafe { Source::new(&f.reference) })),
            out: &frame.reference,
            mbs: &frame.mbs,
            rests: &rests,
            qps,
            bare,
            // SAFETY: as above.
            later: from[1].map(|f| unsafe { f.mbs.read(0..width * height) }),
            hints: &hints,
            vertical,
        };
        // What nothing is predicted from is only filtered if someone wants to see it.
        let whole = header.reference || self.keep;
        let table = usize::from(header.slice != Slice::I);
        let cabac = Cabac::new(sets::slice(header, &self.settings), table, header.qp);
        let scribe = Mutex::new(Scribe::new(cabac, header.slice, width, header.qp, self.settings.profile == Profile::High));
        // The QP that applies to the deblocking filter, from the writing.
        let real = Shared::new(0u8, width * height);
        let board = Board::new(height, whole);
        self.crew(|coder| {
            while let Some(work) = board.next() {
                // SAFETY: `Board` hands out each row once for each kind of
                // work, and only when the rows that are read are done.
                unsafe {
                    match work {
                        Work::Choose(y) => {
                            for x in 0..width {
                                if y > 0 {
                                    board.wait(y - 1, (x + 2).min(width));
                                }
                                coder.code(&job, x, y);
                                board.advance(y, x + 1);
                            }
                        }
                        Work::Write(y) => write(&job, &mut scribe.lock().unwrap_or_else(|e| e.into_inner()), real.write(y * width..(y + 1) * width), y),
                        Work::Smooth(y) => {
                            let row = |y: usize| (job.mbs.read(y * width..(y + 1) * width), real.read(y * width..(y + 1) * width));
                            let (mbs, qps) = row(y);
                            filter::row(job.out, y, mbs, qps, (y > 0).then(|| row(y - 1)));
                            extend(job.out, y, height);
                        }
                        Work::Between(y) => {
                            let last = y + 1 == height;
                            let up = if y == 0 { -40 } else { 16 * y as isize - 7 };
                            let down = if last { 16 * height as isize + 40 } else { 16 * y as isize + 9 };
                            job.out.between(up..down, &mut coder.line);
                        }
                    }
                }
                board.done(work);
            }
        });
        drop(job);
        (self.rests, self.hints) = (rests, hints);
        scribe.into_inner().unwrap_or_else(|e| e.into_inner()).cabac.finish()
    }
}

/// Writes a row of macroblocks.
///
/// # Safety
/// The row must be chosen, and nobody else may touch it.
unsafe fn write(job: &Job, scribe: &mut Scribe, real: &mut [u8], y: usize) {
    let row = |y: usize| unsafe { job.mbs.read(y * job.width..(y + 1) * job.width) };
    let (own, above) = (row(y), (y > 0).then(|| row(y - 1)));
    let from = y % RING * job.width;
    let rests = unsafe { job.rests.read(from..from + job.width) };
    for x in 0..job.width {
        real[x] = scribe.write(x, &own[x], &rests[x], x.checked_sub(1).map(|x| &own[x]), above.map(|a| &a[x]));
        scribe.end(y + 1 == job.height && x + 1 == job.width);
    }
}

/// The rows that the filter is done with get their margins. The last three change
/// when the row below is filtered.
///
/// # Safety
/// The row must be filtered, and nobody else may touch it.
unsafe fn extend(out: &Reference, y: usize, height: usize) {
    for (plane, size, late) in [(&out.luma[0], 16, 4), (&out.chroma[0], 8, 2), (&out.chroma[1], 8, 2)] {
        let from = if y == 0 { 0 } else { size * y - late };
        let to = if y + 1 == height { size * height } else { size * (y + 1) - late };
        unsafe { plane.extend(from..to) };
    }
}
