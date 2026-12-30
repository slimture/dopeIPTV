//! Tests whether the GPU can handle a stream that is already playing in software, without changing
//! anything.
//!
//! A few seconds of the stream are decoded on the GPU, at its own pace and with the fetching to
//! system memory included, and every picture is compared with the one from software. The GPU is
//! opened separately: it shares neither locks nor threads with what is playing. Only one test at a
//! time in the whole program.
//!
//! It lets everything else go first, and then the wait for a free core is measured too. If the speed
//! is enough anyway, that is fine. Otherwise it is measured once more on a few pictures, with threads
//! like those of playback.
use super::{Choice, Codec, Fault, Maker, SILENT, TIRED};
use crate::demux::{self, Packet};
use crate::video::{Decoder, Picture, Samples, effort};
use std::collections::HashMap;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::sync_channel;
use std::sync::{Arc, Condvar, Mutex, MutexGuard};
use std::time::{Duration, Instant};

/// How large a part of the frame rate the GPU may take. The rest must be enough for pictures that are
/// heavier than the tested ones, for the GPU also drawing, and for it slowing down when it is hot.
pub const ENOUGH: f64 = 0.6;
/// Fewer compared pictures than this say nothing.
pub const LEAST: usize = 16;
/// How many pictures may be measured without everything else going first.
const BRIEF: usize = 2 * LEAST + 1;
/// How long a driver may be silent. The one waiting for a picture gives up by itself before that.
const PATIENCE: Duration = Duration::from_secs(6);

/// How the test went.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Verdict {
    /// Every compared picture was exactly equal, and it was fast enough.
    Good,
    Slow,
    Wrong,
    /// The GPU exists, but cannot handle the format, the dimensions or the bits.
    Unsupported,
    NoCard,
    /// The test did not take place or did not finish. That says nothing about the GPU.
    NotNow,
    /// The driver never came back. No new path to the GPU is opened as long as that lasts.
    Silent,
}

/// The test and what was measured. The times are milliseconds per picture.
#[derive(Debug, Clone, PartialEq)]
pub struct Outcome {
    pub verdict: Verdict,
    /// Why, in plain text. Never anything about the address of the stream.
    pub why: String,
    pub compared: usize,
    pub time: f64,
    pub name: String,
    pub driver: String,
}

impl Outcome {
    pub fn new(verdict: Verdict, why: impl Into<String>) -> Self {
        Self { verdict, why: why.into(), compared: 0, time: 0.0, name: String::new(), driver: String::new() }
    }
}

fn lock<T>(mutex: &Mutex<T>) -> MutexGuard<'_, T> {
    mutex.lock().unwrap_or_else(|e| e.into_inner())
}

/// Signs of life from the testing thread, and the order to stop.
pub struct Watch {
    beat: Mutex<Instant>,
    stop: AtomicBool,
}

static RUNNING: Mutex<Option<Arc<Watch>>> = Mutex::new(None);
static OVER: Condvar = Condvar::new();

/// The testing thread holds this until it is completely done with the GPU.
pub struct Running(pub Arc<Watch>);

impl Drop for Running {
    fn drop(&mut self) {
        *lock(&RUNNING) = None;
        OVER.notify_all();
    }
}

impl Running {
    /// Or why it is not possible to start.
    pub fn new() -> Result<Self, Outcome> {
        let mut running = lock(&RUNNING);
        match &*running {
            Some(other) if other.is_silent() => Err(Outcome::new(Verdict::Silent, SILENT)),
            Some(_) => Err(Outcome::new(Verdict::NotNow, "another test is running")),
            None => {
                let watch = Arc::new(Watch::default());
                *running = Some(watch.clone());
                Ok(Self(watch))
            }
        }
    }
}

impl Default for Watch {
    fn default() -> Self {
        Self { beat: Mutex::new(Instant::now()), stop: AtomicBool::new(false) }
    }
}

impl Watch {
    pub fn beat(&self) {
        *lock(&self.beat) = Instant::now();
    }

    pub fn stop(&self) {
        self.stop.store(true, Ordering::Relaxed);
    }

    pub fn is_stopped(&self) -> bool {
        self.stop.load(Ordering::Relaxed)
    }

    pub fn is_silent(&self) -> bool {
        lock(&self.beat).elapsed() > PATIENCE
    }

    /// Waits until the thread is done, but at most this long.
    pub fn wait(self: &Arc<Self>, most: Duration) {
        let ours = |running: &mut Option<Arc<Watch>>| running.as_ref().is_some_and(|other| Arc::ptr_eq(other, self));
        drop(OVER.wait_timeout_while(lock(&RUNNING), most, ours));
    }
}

/// Is a test stuck in the driver? Then the next one to open the GPU would get stuck too.
pub(super) fn is_stuck() -> bool {
    lock(&RUNNING).as_ref().is_some_and(|watch| watch.is_silent())
}

/// What is to be tested, from a picture that it is possible to start at.
pub struct Sample {
    pub codec: demux::Codec,
    pub private: Arc<[u8]>,
    pub packets: Vec<Packet>,
    /// The pictures from software, by time. Not all of them have to be there.
    pub right: HashMap<u64, u64>,
    /// The time between two pictures, in milliseconds.
    pub interval: f64,
}

/// The format, if any GPU can have a decoder for it.
pub fn codec(codec: demux::Codec) -> Option<Codec> {
    match codec {
        demux::Codec::H264 => Some(Codec::H264),
        demux::Codec::Hevc => Some(Codec::Hevc),
        demux::Codec::Vp9 => Some(Codec::Vp9),
        demux::Codec::Av1 => Some(Codec::Av1),
        _ => None,
    }
}

/// A sum of every pixel in the picture, and of its dimensions. If one pixel differs it becomes another sum.
pub fn sum(picture: &Picture) -> u64 {
    let format = &picture.format;
    let mut mix = Mix([format.width as u64, format.height as u64, format.depth.0.into(), format.depth.1.into()]);
    for plane in 0..3 {
        let view = picture.plane(plane);
        for y in 0..view.height {
            let row = y * view.stride..y * view.stride + view.width;
            match view.samples {
                Samples::U8(s) => mix.row(&s[row], |c| u64::from_le_bytes(std::array::from_fn(|n| c[n]))),
                Samples::U16(s) => mix.row(&s[row], |c| c.iter().rev().fold(0, |all, &v| all << 16 | u64::from(v))),
            }
        }
    }
    mix.0.into_iter().fold(0, Mix::add)
}

struct Mix([u64; 4]);

impl Mix {
    /// Can be computed backwards, so two different `word` always give different answers.
    fn add(sum: u64, word: u64) -> u64 {
        let sum = (sum ^ word).wrapping_mul(0x9e37_79b9_7f4a_7c15);
        sum ^ sum >> 32
    }

    fn row<T: Copy + Default>(&mut self, row: &[T], word: impl Fn(&[T]) -> u64) {
        let each = 8 / size_of::<T>();
        let mut four = |part: &[T]| {
            for (n, sum) in self.0.iter_mut().enumerate() {
                *sum = Self::add(*sum, word(&part[n * each..][..each]));
            }
        };
        let parts = row.chunks_exact(4 * each);
        let rest = parts.remainder();
        parts.for_each(&mut four);
        if !rest.is_empty() {
            let mut last = [T::default(); 32];
            last[..rest.len()].copy_from_slice(rest);
            four(&last);
        }
    }
}

/// A picture from the test: the time, the sum and whether it is damaged.
type Seen = (u64, u64, bool);

/// Feeds the decoder, and gives the pictures to `take` until it says false.
fn feed(sample: &Sample, decoder: &mut Decoder, watch: &Watch, mut take: impl FnMut(Arc<Picture>) -> bool) {
    let mut packets = sample.packets.iter();
    loop {
        let packet = packets.next();
        match packet {
            Some(packet) => decoder.push(packet),
            None => decoder.finish(),
        }
        watch.beat();
        while let Some(picture) = decoder.next_picture(packet.is_none()) {
            let more = take(picture);
            watch.beat();
            if watch.is_stopped() || !more {
                return;
            }
        }
        if packet.is_none() || watch.is_stopped() || decoder.lost().is_some() {
            return;
        }
    }
}

/// Fetches the picture from the GPU, unless that is already done.
fn fetch(picture: &Picture) {
    (0..3).for_each(|plane| _ = picture.plane(plane));
}

/// Milliseconds per picture, when the first and the last of `count` came at those times.
fn each(first: Option<Instant>, last: Instant, count: usize) -> f64 {
    first.map_or(0.0, |first| (last - first).as_secs_f64() * 1000.0 / count.saturating_sub(1).max(1) as f64)
}

/// Decodes everything, or until `most` has passed since the first picture. Gives the pictures, and how
/// many milliseconds each took at most: a slow sum also holds things up.
fn decode(sample: &Sample, decoder: &mut Decoder, watch: &Watch, most: Duration) -> (Vec<Seen>, f64) {
    std::thread::scope(|scope| {
        let (sender, pictures) = sync_channel::<Arc<Picture>>(1);
        let sums = scope.spawn(move || {
            effort::give_way();
            pictures.iter().filter_map(|p| Some((p.pts?, sum(&p), p.damaged))).collect()
        });
        let mut count = 0;
        let (mut first, mut last) = (None, Instant::now());
        feed(sample, decoder, watch, |picture| {
            fetch(&picture);
            let _ = sender.send(picture);
            count += 1;
            last = Instant::now();
            last - *first.get_or_insert(last) <= most || count <= LEAST
        });
        drop(sender);
        (sums.join().unwrap_or_default(), each(first, last, count))
    })
}

/// Milliseconds per picture the way playback gets them: the GPU in one thread, the fetching in
/// another, and nothing more. The slowest of them decides. `None` when the pictures were too few.
fn pace(sample: &Sample, decoder: &mut Decoder, watch: &Watch, most: Duration) -> Option<f64> {
    std::thread::scope(|scope| {
        let (sender, pictures) = sync_channel::<Arc<Picture>>(2);
        let fetched = scope.spawn(move || {
            let (mut count, mut first, mut last) = (0, None, Instant::now());
            for picture in pictures {
                fetch(&picture);
                count += 1;
                last = Instant::now();
                first.get_or_insert(last);
            }
            (count > LEAST).then(|| each(first, last, count))
        });
        let (mut count, begun) = (0, Instant::now());
        feed(sample, decoder, watch, |picture| {
            count += 1;
            sender.send(picture).is_ok() && count < BRIEF && (begun.elapsed() <= most || count <= LEAST)
        });
        drop(sender);
        fetched.join().ok().flatten()
    })
}

/// How many pictures are compared, and is any of them wrong? Times that exist twice do not count.
fn compare(seen: &[Seen], right: &HashMap<u64, u64>) -> (usize, bool) {
    let mut times: HashMap<u64, u32> = HashMap::new();
    seen.iter().for_each(|s| *times.entry(s.0).or_default() += 1);
    let both = seen.iter().filter(|s| times[&s.0] == 1).filter_map(|s| Some((s, right.get(&s.0)?)));
    both.fold((0, false), |(count, wrong), (s, right)| (count + 1, wrong | s.2 | (s.1 != *right)))
}

/// Tests the GPU that `maker` opens.
pub fn run(sample: &Sample, maker: &Maker, watch: &Watch) -> Outcome {
    let known = Arc::new(Mutex::new((String::new(), String::new())));
    let (inner, note) = (maker.clone(), known.clone());
    let opens: Maker = Arc::new(move |codec| {
        let engine = inner(codec)?;
        *lock(&note) = (engine.name(), engine.driver());
        Ok(engine)
    });
    let mut outcome = judge(sample, opens, watch);
    (outcome.name, outcome.driver) = lock(&known).clone();
    outcome
}

fn judge(sample: &Sample, maker: Maker, watch: &Watch) -> Outcome {
    let stopped = || Outcome::new(Verdict::NotNow, "the test was cancelled");
    let made = |threads| Decoder::with_threads(sample.codec, &sample.private, threads);
    let film = Duration::from_secs_f64(sample.interval * sample.packets.len() as f64 / 1000.0);
    let choice = Choice::Only(maker);
    let on_card = || {
        let mut decoder = made(1)?;
        decoder.use_card(&choice);
        watch.beat();
        let (seen, time) = decode(sample, &mut decoder, watch, film * 3 / 2);
        let lost = decoder.lost();
        drop(decoder);
        watch.beat();
        Some((seen, time, lost))
    };
    let Some((mut seen, mut time, lost)) = effort::behind(on_card) else { return Outcome::new(Verdict::Unsupported, "the format is never decoded on the GPU") };
    if watch.is_stopped() {
        return stopped();
    }
    match lost {
        None => {}
        // May be the fault of the stream. Software gets to decide that below.
        Some(Fault::Gone(why)) if why == TIRED => {}
        Some(Fault::Gone(why)) if why == SILENT => return Outcome::new(Verdict::Silent, why),
        Some(Fault::Gone(why)) => return Outcome::new(Verdict::NotNow, why),
        Some(Fault::Never(why)) => return Outcome::new(Verdict::Unsupported, why),
        Some(Fault::Missing(why)) => return Outcome::new(Verdict::NoCard, why),
    }
    let (mut compared, mut wrong) = compare(&seen, &sample.right);
    if wrong || compared < LEAST {
        // The pictures that were shown were decoded from an earlier point, and the stream may have promised
        // too much about where it is possible to start. So before the GPU gets the blame the same bits are
        // decoded once more in software, from the same place.
        let software = || Some(decode(sample, &mut made(2)?, watch, film * 5).0);
        let Some(right) = effort::behind(software) else { return stopped() };
        if watch.is_stopped() {
            return stopped();
        }
        seen.truncate(right.len());
        // A damaged picture must be damaged in both, but then the pixels are free.
        let same = |(a, b): (&Seen, &Seen)| a.0 == b.0 && a.2 == b.2 && (a.2 || a.1 == b.1);
        wrong = !seen.iter().zip(&right).all(same) || seen.len() < right.len().min(LEAST);
        compared = seen.iter().filter(|s| !s.2).count();
    }
    let most = sample.interval * ENOUGH;
    if !wrong && compared >= LEAST && time > most {
        // It may be our own thread that had to wait, or the sums. How fast playback gets
        // the pictures only shows when the threads are like there.
        let Some(mut decoder) = made(1) else { return stopped() };
        decoder.use_card(&choice);
        watch.beat();
        let again = pace(sample, &mut decoder, watch, film);
        time = again.filter(|_| decoder.lost().is_none()).map_or(time, |again| again.min(time));
        drop(decoder);
        watch.beat();
        if watch.is_stopped() {
            return stopped();
        }
    }
    let done = |verdict, why: String| Outcome { compared, time, ..Outcome::new(verdict, why) };
    if wrong {
        done(Verdict::Wrong, "the picture was not the same as in software".into())
    } else if compared < LEAST {
        done(Verdict::NotNow, "too few whole pictures to compare".into())
    } else if time > most {
        done(Verdict::Slow, format!("{time:.1} ms for one picture, and {:.1} ms between them", sample.interval))
    } else {
        done(Verdict::Good, String::new())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::video::{Kind, Plane, VideoFormat};

    fn picture(width: usize, height: usize, stride: usize, deep: bool) -> [Vec<u16>; 3] {
        let _ = (width, deep);
        [stride * height, stride * height / 4, stride * height / 4].map(|n| (0..n).map(|v| (v * 7 % 256) as u16).collect())
    }

    fn made(planes: &[Vec<u16>; 3], (width, height, stride): (usize, usize, usize), deep: bool) -> Picture {
        let sizes = [stride, stride / 2, stride / 2];
        let pixels = if deep {
            std::array::from_fn(|n| Plane { data: planes[n].clone(), stride: sizes[n] }).into()
        } else {
            std::array::from_fn(|n| Plane { data: planes[n].iter().map(|&v| v as u8).collect(), stride: sizes[n] }).into()
        };
        let depth = if deep { (10, 10) } else { (8, 8) };
        let format = VideoFormat { width, height, depth, ..VideoFormat::default() };
        Picture { format, kind: Kind::I, pixels, pts: None, progressive: true, top_first: true, repeat_first: false, damaged: false, dolby: None }
    }

    #[test]
    fn varje_punkt_raknas_men_inte_det_utanfor() {
        for deep in [false, true] {
            let size = (74, 6, 80);
            let planes = picture(size.0, size.1, size.2, deep);
            let right = sum(&made(&planes, size, deep));
            for plane in 0..3 {
                let (stride, width) = if plane == 0 { (80, 74) } else { (40, 37) };
                for at in 0..planes[plane].len() {
                    let mut other = planes.clone();
                    other[plane][at] ^= 1;
                    assert_eq!(sum(&made(&other, size, deep)) == right, at % stride >= width, "plan {plane}, punkt {at}");
                }
            }
        }
    }

    #[test]
    fn ett_prov_i_taget_och_en_drivrutin_som_ar_tyst_marks() {
        let first = Running::new().ok().unwrap();
        assert_eq!(Running::new().err().map(|o| o.verdict), Some(Verdict::NotNow));
        assert!(!is_stuck());
        *lock(&first.0.beat) = Instant::now().checked_sub(PATIENCE * 2).unwrap();
        assert!(is_stuck() && Running::new().err().is_some_and(|o| o.verdict == Verdict::Silent));
        let watch = first.0.clone();
        let begun = Instant::now();
        watch.wait(Duration::from_millis(30));
        assert!(begun.elapsed() >= Duration::from_millis(30));
        drop(first);
        watch.wait(Duration::from_secs(5));
        assert!(!is_stuck() && begun.elapsed() < Duration::from_secs(4));
        assert!(Running::new().is_ok());
    }
}
