//! Recording through the interface: of what is playing, or with a connection of its own.
use super::{Handle, Inner, between, local, string, with, write_message};
use crate::player::Source;
use crate::video::card::Choice;
use crate::record::{Fail, Format, Goal, Options, Phase, Recording, Sound, Status, Way, start_with};
use std::ffi::{CString, c_char, c_void};
use std::io::ErrorKind;
use std::time::{Duration, Instant};

/// How long we wait for the disk before the one who asked gets an answer.
const PATIENCE: Duration = Duration::from_secs(1);

#[derive(Default)]
pub(super) struct Record {
    /// With a connection of its own, or from a player that is gone.
    own: Option<Recording>,
    /// Why the latest one did not start.
    refused: Option<Fail>,
    /// How the next one should be.
    options: Options,
}

impl Record {
    /// An option that starts with "record-".
    pub fn set(&mut self, name: &str, value: &str) -> Result<(), ()> {
        let (usual, options) = (Options::default(), &mut self.options);
        let whole = |most: usize| value.parse::<usize>().ok().filter(|n| *n <= most).ok_or(());
        let pictures = &mut options.pictures;
        match name {
            _ if value.is_empty() => match name {
                "format" => options.format = None,
                "audio" => options.sound = None,
                "audio-track" => options.sounds = Vec::new(),
                "audio-bitrate" => options.bitrate = usual.bitrate,
                "segment" => options.segment = usual.segment,
                "segment-most" => options.most = usual.most,
                "window" => options.window = usual.window,
                "text" => options.text = usual.text,
                "video" => pictures.way = None,
                "video-bitrate" => pictures.bitrate = None,
                "video-height" => pictures.height = None,
                "video-rate" => pictures.rate = None,
                "video-threads" => pictures.threads = None,
                "video-hwdec" => pictures.card = Choice::No,
                "burn-text" => pictures.burn = None,
                "live" => pictures.live = None,
                _ => return Err(()),
            },
            "format" => options.format = Some(Format::named(value).ok_or(())?),
            "audio" => {
                options.sound = Some(match value {
                    "copy" => Sound::Same,
                    "fit" => Sound::Fit,
                    "aac" => Sound::Aac,
                    "ac3" => Sound::Ac3,
                    "eac3" => Sound::Eac3,
                    _ => return Err(()),
                });
            }
            "audio-track" => {
                let all = value.split(',').map(|n| n.trim().parse().ok().filter(|n| *n < 1000)).collect::<Option<Vec<usize>>>();
                options.sounds = all.filter(|a| a.len() <= 100).ok_or(())?;
            }
            "audio-bitrate" => options.bitrate = Some(between(value, 32e3, 1024e3)? as u32),
            "segment" => options.segment = between(value, 0.5, 60.0)?,
            "segment-most" => options.most = Some(between(value, 0.0, 60.0)?).filter(|&most| most > 0.0).map(|most| most.max(0.5)),
            "window" => options.window = whole(10_000).and_then(|n| if n == 0 || n >= 3 { Ok(n) } else { Err(()) })?,
            "text" => options.text = whole(1000)?,
            "video" => {
                pictures.way = Some(match value {
                    "copy" => Way::Same,
                    "fit" => Way::Fit,
                    "h264" => Way::H264,
                    _ => return Err(()),
                });
            }
            "video-bitrate" => pictures.bitrate = Some(between(value, 100e3, 100e6)? as u32),
            "video-height" => pictures.height = Some(between(value, 64.0, 2304.0)? as usize),
            "video-rate" => pictures.rate = Some(between(value, 1.0, 240.0)?.ceil() as u32),
            "video-threads" => pictures.threads = Some(between(value, 1.0, 64.0)? as usize),
            // The picture goes to the encoder, so "direct" does not exist here.
            "video-hwdec" => pictures.card = Choice::parse(value).filter(|c| *c != Choice::Direct).ok_or(())?,
            "burn-text" => pictures.burn = Some(whole(1000)?),
            "live" => {
                pictures.live = Some(match value {
                    "yes" => true,
                    "no" => false,
                    _ => return Err(()),
                });
            }
            _ => return Err(()),
        }
        Ok(())
    }
}

type Read = Option<unsafe extern "C" fn(*mut c_void, *mut u8, usize) -> i64>;
type Write = Option<unsafe extern "C" fn(*mut c_void, *const c_char, *const u8, usize) -> i32>;

#[repr(C)]
#[derive(Clone, Copy)]
pub struct Job {
    addresses: *const *const c_char,
    count: i32,
    start: f64,
    read: Read,
    path: *const c_char,
    write: Write,
    user: *mut c_void,
}

/// The program's own pointer. It promises that the functions may be called from our threads.
struct User(*mut c_void);
// SAFETY: according to the header.
unsafe impl Send for User {}

/// What the program itself reads.
struct Given(unsafe extern "C" fn(*mut c_void, *mut u8, usize) -> i64, User);

impl std::io::Read for Given {
    fn read(&mut self, out: &mut [u8]) -> std::io::Result<usize> {
        // SAFETY: according to the header.
        let count = unsafe { (self.0)(self.1.0, out.as_mut_ptr(), out.len()) };
        let count = usize::try_from(count).ok().filter(|&c| c <= out.len());
        count.ok_or_else(|| std::io::Error::new(ErrorKind::Other, "the program could not read any more"))
    }
}

/// Hands over what is finished to the program.
fn handed(write: unsafe extern "C" fn(*mut c_void, *const c_char, *const u8, usize) -> i32, user: User) -> Goal {
    Goal::Flow(Box::new(move |name, data| {
        let user = &user;
        let name = name.and_then(|n| CString::new(n).ok());
        let (at, size) = data.map_or((std::ptr::null(), 0), |d| (d.as_ptr(), d.len()));
        // SAFETY: according to the header.
        unsafe { write(user.0, name.as_ref().map_or(std::ptr::null(), |n| n.as_ptr()), at, size) == 0 }
    }))
}

#[repr(C)]
#[derive(Default)]
pub struct Progress {
    state: i32,
    omitted: i32,
    seconds: f64,
    bytes: i64,
    reconnects: i64,
    joined: i64,
    skipped: i64,
    dropped: i64,
    started: f64,
    missing: i64,
    reason: i32,
    reserved: i32,
}

fn is_over(status: &Status) -> bool {
    matches!(status.phase, Phase::Done | Phase::Failed)
}

impl Inner {
    pub(super) fn recording(&self) -> Option<Status> {
        let own = self.record.own.as_ref().map(Recording::status);
        own.or_else(|| self.player.as_ref()?.recording())
    }

    fn record_options(&self) -> Options {
        Options { languages: self.wishes.audio.clone(), ..self.record.options.clone() }
    }

    /// Starts a new one, if none is in progress.
    fn begin(&mut self, new: impl FnOnce(&mut Self) -> Result<Option<Recording>, Fail>) -> i32 {
        let result = if self.recording().is_some_and(|r| !is_over(&r)) { Err("a recording is already in progress".into()) } else { new(self) };
        match result {
            Ok(own) => {
                (self.record.own, self.record.refused) = (own, None);
                0
            }
            Err(error) => {
                self.record.refused = Some(error);
                -1
            }
        }
    }

    fn settle(&self, now: impl Fn(&Self) -> bool) {
        let begun = Instant::now();
        while !now(self) && begun.elapsed() < PATIENCE {
            std::thread::sleep(Duration::from_millis(2));
        }
    }

    /// Stops, and waits a while for the file to be finished.
    fn end_recording(&mut self) {
        self.record.own.iter().for_each(Recording::stop);
        self.player.iter().for_each(|p| p.stop_recording());
        self.settle(|s| s.recording().is_none_or(|r| is_over(&r)));
    }

    /// The player is going away, and with it what was being recorded from it.
    pub(super) fn keep_recording(&mut self) {
        if self.record.own.is_none() && let Some(player) = &self.player {
            player.stop_recording();
            self.settle(|s| s.recording().is_none_or(|r| is_over(&r)));
            // A slow disk can need more time. It can still be followed then.
            self.record.own = player.take_recording();
        }
    }
}

/// # Safety
/// As `dope_new`. `path` is null or ends with a zero.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_record(handle: *mut Handle, path: *const c_char) -> i32 {
    // SAFETY: according to the header.
    unsafe {
        if path.is_null() {
            return with(handle, -1, |p| {
                p.end_recording();
                0
            })
            .unwrap_or(-1);
        }
        record(handle, path, None)
    }
}

/// # Safety
/// As `dope_record`.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_record_from(handle: *mut Handle, path: *const c_char, from: f64) -> i32 {
    // SAFETY: according to the header.
    unsafe { if from.is_finite() { record(handle, path, Some(from)) } else { -1 } }
}

/// # Safety
/// As `dope_record`.
unsafe fn record(handle: *mut Handle, path: *const c_char, from: Option<f64>) -> i32 {
    // SAFETY: according to the header.
    unsafe {
        let Some(path) = string(path) else { return -1 };
        let record = |p: &mut Inner| p.begin(|p| {
            let options = p.record_options();
            p.player.as_ref().ok_or("there is nothing to record")?.record_as(Goal::File(path), options, from).map(|()| None)
        });
        with(handle, -1, record).unwrap_or(-1)
    }
}

/// # Safety
/// As `dope_new`. The texts are null or end with a zero.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_record_open(handle: *mut Handle, address: *const c_char, path: *const c_char) -> i32 {
    // SAFETY: according to the header.
    unsafe {
        let (Some(address), Some(path)) = (string(address), string(path)) else { return -1 };
        let opened = local(&address);
        let record = |p: &mut Inner| p.begin(|p| {
            let done = p.player.as_ref().map(|p| p.told());
            let options = p.record_options();
            start_with(vec![p.source(&address, opened)?], Goal::File(path), p.keys.clone(), options, None, done).map(Some)
        });
        with(handle, -1, record).unwrap_or(-1)
    }
}

/// # Safety
/// As `dope_new`. `job` is described in the header and holds `size` bytes.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_record_job(handle: *mut Handle, job: *const Job, size: usize) -> i32 {
    // SAFETY: according to the header.
    unsafe {
        if job.is_null() || size < size_of::<Job>() {
            return -1;
        }
        let job = *job;
        let count = if job.addresses.is_null() { 0 } else { usize::try_from(job.count).unwrap_or(0) };
        let Some(addresses) = (0..count).map(|n| string(*job.addresses.add(n))).collect::<Option<Vec<String>>>() else { return -1 };
        let goal = match (string(job.path), job.write) {
            (Some(path), None) => Goal::File(path),
            (None, Some(write)) => handed(write, User(job.user)),
            _ => return -1,
        };
        if !job.start.is_finite() || job.read.is_some() && count > 0 {
            return -1;
        }
        let user = User(job.user);
        let opened: Vec<_> = addresses.iter().map(|a| local(a)).collect();
        let record = |p: &mut Inner| p.begin(|p| {
            let options = Options { start: job.start.max(0.0), ..p.record_options() };
            if count == 0 && job.read.is_none() {
                let from = Some(job.start).filter(|&s| s > 0.0);
                let player = p.player.as_ref().ok_or("there is nothing to record")?;
                return player.record_as(goal, options, from).map(|()| None);
            }
            let inputs = match job.read {
                Some(read) => vec![Source::Stream(Box::new(Given(read, user)))],
                None => addresses.iter().zip(opened).map(|(a, opened)| p.source(a, opened)).collect::<Result<_, _>>()?,
            };
            let done = p.player.as_ref().map(|p| p.told());
            start_with(inputs, goal, p.keys.clone(), options, None, done).map(Some)
        });
        with(handle, -1, record).unwrap_or(-1)
    }
}

/// # Safety
/// As `dope_new`.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_recorded(handle: *mut Handle) -> i64 {
    // SAFETY: according to the header.
    let status = unsafe { with(handle, None, |p| p.recording()) }.flatten();
    status.filter(|s| !is_over(s)).map_or(-1, |s| s.bytes as i64)
}

/// # Safety
/// As `dope_new`. `out` is null or holds `size` bytes.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_get_recording(handle: *mut Handle, out: *mut Progress, size: usize) {
    // SAFETY: according to the header.
    unsafe {
        let both = with(handle, (None, None), |p| (p.recording(), p.record.refused.as_ref().map(|e| e.cause as i32)));
        let (status, refused) = both.unwrap_or_default();
        let mut progress = status.map_or(Progress { started: -1.0, ..Progress::default() }, |s| Progress {
            state: match s.phase {
                Phase::Waiting => 1,
                Phase::Recording => 2,
                Phase::Done => 3,
                Phase::Failed => 4,
            },
            omitted: (s.omitted.len() + s.lacks.len()) as i32,
            seconds: s.seconds,
            bytes: s.bytes as i64,
            reconnects: s.reconnects as i64,
            joined: s.joined as i64,
            skipped: s.skipped as i64,
            dropped: s.dropped as i64,
            started: s.started.unwrap_or(-1.0),
            missing: s.missing as i64,
            reason: s.told().map_or(0, |e| e.cause as i32),
            reserved: 0,
        });
        progress.reason = refused.unwrap_or(progress.reason);
        if !out.is_null() {
            let known = size.min(size_of::<Progress>());
            out.cast::<u8>().write_bytes(0, size);
            out.cast::<u8>().copy_from_nonoverlapping((&raw const progress).cast(), known);
        }
    }
}

/// # Safety
/// As `dope_error`.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_record_error(handle: *mut Handle, out: *mut c_char, size: usize) -> usize {
    // SAFETY: according to the header.
    unsafe {
        let error = |p: &mut Inner| {
            let status = p.recording().unwrap_or_default();
            p.record.refused.clone().or(status.told()).map(|e| e.text)
        };
        write_message(&with(handle, None, error).flatten().unwrap_or_default(), out, size)
    }
}
