//! Reads a file like the player does, but as fast as possible, and gives exactly what is to be heard.
use crate::common::{Temp, ffmpeg};
use dopeplayer::audio::decoder::Decoder;
use dopeplayer::demux::{Demuxer, Packet, Tags, Track, auto::Auto};
use dopeplayer::audio::{Sink, mp2::Format, silent::Silent};
use dopeplayer::player::{Player, Poll, Source};
use std::process::Command;
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

/// Music with tones that move, so that each place sounds different. 44.1 kHz stereo.
pub fn music(seconds: f64, rate: u32) -> Vec<u8> {
    let graph = format!(
        "aevalsrc=exprs='0.3*sin(2*PI*(200+40*t)*t)+0.1*sin(2*PI*3000*t)|0.25*sin(2*PI*(900-9*t)*t)+0.05*random(1)':s={rate}:d={seconds}"
    );
    ffmpeg(&["-f", "lavfi", "-i", &graph, "-c:a", "pcm_s16le", "-f", "wav"], &[])
}

/// A file that ffmpeg writes, with room to go back and fill in lengths.
pub fn file(name: &str, wav: &[u8], args: &[&str]) -> Vec<u8> {
    let (input, output) = (Temp::with(&format!("in-{name}.wav"), wav), Temp::new(name));
    let done = Command::new("ffmpeg").args(["-hide_banner", "-loglevel", "error", "-y", "-i", &input.0]).args(args).arg(&output.0).status().unwrap();
    assert!(done.success(), "{args:?}");
    output.read()
}

/// The same sound as ffmpeg decodes it, as floats.
pub fn reference(data: &[u8], name: &str) -> Vec<f32> {
    let input = Temp::with(&format!("ref-{name}"), data);
    ffmpeg(&["-i", &input.0, "-f", "f32le"], &[]).chunks_exact(4).map(|b| f32::from_le_bytes(b.try_into().unwrap())).collect()
}

#[derive(Default)]
pub struct Heard {
    pub tracks: Vec<Track>,
    pub tags: Option<Arc<Tags>>,
    pub duration: Option<f64>,
    pub container: Option<&'static str>,
    pub can_seek: bool,
    /// The time of the first packet, in seconds.
    pub first: Option<f64>,
    /// Largest distance between the time of a packet and the sound before it, in seconds.
    pub drift: f64,
    pub rate: u32,
    pub channels: usize,
    pub pcm: Vec<f32>,
    /// How many bytes were read, and how many times the reader seeked.
    pub read: usize,
    pub jumps: usize,
    pub error: Option<String>,
    pub packets: usize,
}

pub struct Reading<'a> {
    pub file: &'a [u8],
    pub at: usize,
    pub demuxer: Auto,
    pub step: usize,
    pub heard: Heard,
    decoder: Option<Decoder>,
    /// Times waiting for their sound, and from which byte they apply.
    times: Vec<(u64, f64)>,
    fed: u64,
    private: Vec<u8>,
    /// Samples left to discard, and to discard last.
    trim: f64,
    tail: f64,
}

impl<'a> Reading<'a> {
    /// `whole` is false for what only comes in sequence, as in radio.
    pub fn new(file: &'a [u8], whole: bool, step: usize) -> Self {
        let demuxer = Auto::new(whole.then_some(file.len() as u64), Default::default());
        Self { file, at: 0, demuxer, step, heard: Heard::default(), decoder: None, times: Vec::new(), fed: 0, private: Vec::new(), trim: 0.0, tail: 0.0 }
    }

    /// One more read. False when everything is read.
    pub fn read(&mut self) -> bool {
        if let Some(to) = self.demuxer.jump() {
            self.at = to as usize;
            self.heard.jumps += 1;
        }
        let part = &self.file[self.at.min(self.file.len())..];
        let part = &part[..part.len().min(self.step)];
        self.at += part.len();
        self.heard.read += part.len();
        let mut more = true;
        if part.is_empty() {
            self.demuxer.finish();
            more = match self.demuxer.jump() {
                Some(to) => {
                    self.at = to as usize;
                    self.heard.jumps += 1;
                    true
                }
                None => false,
            };
        } else {
            self.demuxer.push(part);
        }
        while let Some(packet) = self.demuxer.next_packet() {
            self.decode(packet);
        }
        more
    }

    fn decode(&mut self, packet: Packet) {
        let track = self.demuxer.tracks().first().unwrap().clone();
        if self.decoder.is_none() || self.private != track.private {
            self.end();
            self.private = track.private.clone();
            self.fed = 0;
            self.times.clear();
            self.decoder = Decoder::new(track.codec, &track.private).map_err(|e| self.heard.error = Some(e)).ok();
        }
        let Some(decoder) = &mut self.decoder else { return };
        let h = &mut self.heard;
        h.packets += 1;
        self.times.extend(packet.pts.map(|pts| (self.fed, pts as f64 / 90_000.0)));
        self.fed += packet.data.len() as u64;
        self.trim += packet.trim_start as f64;
        self.tail += packet.trim_end as f64;
        if packet.discontinuity {
            decoder.reset();
        }
        decoder.push(&packet.data);
        self.drain(false);
    }

    fn drain(&mut self, end: bool) {
        let h = &mut self.heard;
        while let Some(sound) = self.decoder.as_mut().and_then(|d| d.next_frame(end)) {
            let Ok(sound) = sound else { continue };
            (h.rate, h.channels) = (sound.format.rate, sound.format.channels);
            let mut time = None;
            while self.times.first().is_some_and(|t| t.0 <= sound.position) {
                time = Some(self.times.remove(0).1);
            }
            if let Some(time) = time {
                let first = *h.first.get_or_insert(time);
                h.drift = h.drift.max((first + (h.pcm.len() / h.channels) as f64 / f64::from(h.rate) - time).abs());
            }
            let skip = ((self.trim * f64::from(h.rate) / 1e9).round() as usize).min(sound.pcm.len() / h.channels);
            self.trim = (self.trim - skip as f64 * 1e9 / f64::from(h.rate)).max(0.0);
            h.pcm.extend_from_slice(&sound.pcm[skip * h.channels..]);
        }
    }

    /// The last out of the decoder, without what the encoder added.
    fn end(&mut self) {
        self.drain(true);
        let h = &mut self.heard;
        let cut = (std::mem::take(&mut self.tail) * f64::from(h.rate) / 1e9).round() as usize * h.channels;
        h.pcm.truncate(h.pcm.len().saturating_sub(cut));
    }

    pub fn finish(mut self) -> Heard {
        while self.read() {}
        self.end();
        let mut h = self.heard;
        h.tracks = self.demuxer.tracks().to_vec();
        h.tags = self.demuxer.tags().cloned();
        h.duration = self.demuxer.duration().map(|d| d as f64 / 90_000.0);
        h.container = self.demuxer.container();
        h.can_seek = self.demuxer.can_seek();
        h.error = h.error.or(self.demuxer.error().map(Into::into));
        h
    }
}

pub fn hear(file: &[u8]) -> Heard {
    Reading::new(file, true, 10_007).finish()
}

/// Seeks when the file is open, and returns what then comes.
pub fn seek(file: &[u8], time: f64) -> Heard {
    let mut reading = Reading::new(file, true, 10_007);
    while reading.heard.packets == 0 && reading.read() {}
    assert!(reading.demuxer.can_seek());
    let packets = std::mem::take(&mut reading.heard).packets;
    assert!(packets > 0);
    (reading.decoder, reading.trim, reading.tail) = (None, 0.0, 0.0);
    reading.demuxer.seek((time * 90_000.0) as u64, Some(file.len() as u64));
    reading.finish()
}

/// The largest difference, and at which sample.
pub fn worst(a: &[f32], b: &[f32]) -> (f32, usize) {
    a.iter().zip(b).enumerate().map(|(n, (a, b))| ((a - b).abs(), n)).fold((0.0, 0), |m, v| if v.0 > m.0 { v } else { m })
}

/// Everything that reached the audio device, after flushes and all.
#[derive(Default, Clone)]
pub struct Tape {
    pub format: Option<Format>,
    pub pcm: Vec<f32>,
    pub flushes: usize,
    pub configures: usize,
}

struct Recorder {
    inner: Silent,
    tape: Arc<Mutex<Tape>>,
}

impl Sink for Recorder {
    fn configure(&mut self, format: Format) -> Result<(), String> {
        let mut tape = self.tape.lock().unwrap();
        (tape.format, tape.configures) = (Some(format), tape.configures + 1);
        drop(tape);
        self.inner.configure(format)
    }
    fn write(&mut self, samples: &[f32]) -> Result<(), String> {
        self.tape.lock().unwrap().pcm.extend_from_slice(samples);
        self.inner.write(samples)
    }
    fn delay(&mut self) -> f64 {
        self.inner.delay()
    }
    fn pause(&mut self, paused: bool) {
        self.inner.pause(paused);
    }
    fn flush(&mut self) {
        self.tape.lock().unwrap().flushes += 1;
        self.inner.flush();
    }
}

/// A whole player with a pretend audio device that saves everything.
pub struct Playing {
    pub player: Player,
    pub tape: Arc<Mutex<Tape>>,
}

impl Playing {
    pub fn new() -> Self {
        let tape = Arc::new(Mutex::new(Tape::default()));
        let ours = tape.clone();
        Self { player: Player::new(Box::new(move || Box::new(Recorder { inner: Silent::new(1.0), tape: ours }))), tape }
    }

    /// To the end, or until `each` says false. Never longer than a minute.
    pub fn until(&self, mut each: impl FnMut(&Player) -> bool) {
        let begun = Instant::now();
        while begun.elapsed() < Duration::from_secs(60) {
            if matches!(self.player.poll(Instant::now()), Poll::Ended) || !each(&self.player) {
                return;
            }
            std::thread::sleep(Duration::from_millis(3));
        }
        panic!("tog aldrig slut: {:?} {:?}", self.player.position(), self.player.error());
    }

    pub fn pcm(&self) -> Vec<f32> {
        self.tape.lock().unwrap().pcm.clone()
    }
}

#[allow(dead_code)]
pub fn source(data: &[u8]) -> Source {
    Source::File(Box::new(std::io::Cursor::new(data.to_vec())))
}
