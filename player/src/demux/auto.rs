//! Chooses a reader by what arrives, and merges several streams into one when audio or text comes
//! separately, as in HLS.
use super::keys::{Keys, Secret};
use super::music::{flac, flac::FlacDemuxer, ogg, ogg::OggDemuxer, pcm, pcm::PcmDemuxer};
use super::{Chapter, Codec, Demuxer, Packet, Tags, Track};
use super::{asf, asf::AsfDemuxer, avi, avi::AviDemuxer, bare, bare::BareDemuxer, flv, flv::FlvDemuxer, mkv::MkvDemuxer, mp4, mp4::Mp4Demuxer, ps, ps::PsDemuxer, ts::TsDemuxer, ts_file::TsFile, ttml, ttml::TtmlDemuxer, vtt, vtt::VttDemuxer};
use std::collections::BTreeMap;
use std::sync::Arc;

/// This many bytes are enough to see what it is.
const ENOUGH: usize = 16;
/// The tracks from a separate stream get numbers that do not collide with those of the picture: the
/// top bit, the number of the stream and then the position of the track in it.
const OTHER: u32 = 1 << 31;
const SHIFT: u32 = 16;
/// Audio from a separate address. It is a whole file or stream, and has nothing to do with the audio
/// of the playlist.
pub const PAIR: usize = 0x7000;

/// If less than this is missing at the end the file is complete enough, in 90 kHz. Many files are
/// slightly shorter than they say.
const SHORT: u64 = 2 * 90_000;

/// The number of the first track in a separate stream.
pub fn id_of(lane: usize) -> u32 {
    OTHER | (lane as u32 & 0x7fff) << SHIFT
}

/// Which separate stream a track comes from.
pub fn lane_of(id: u32) -> Option<usize> {
    (id & OTHER != 0).then_some((id >> SHIFT & 0x7fff) as usize)
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Format {
    Ts,
    Mkv,
    Mp4,
    Avi,
    Asf,
    Ps,
    Flv,
    Bare,
    Vtt,
    Ttml,
    Flac,
    Ogg,
    Wav,
    Aiff,
}

/// Can it be seen from the beginning that some reader can handle it?
pub fn knows(data: &[u8]) -> bool {
    data.len() >= ENOUGH && format(data).is_some_and(|f| !matches!(f, Format::Ts | Format::Bare | Format::Vtt | Format::Ttml))
}

/// Does it have the spacing of TS packets, although it starts in the middle of one? The audio in them
/// otherwise looks like a plain audio file.
fn is_inside_ts(data: &[u8]) -> bool {
    const PACKET: usize = 188;
    let beats = |at: usize| (at..data.len()).step_by(PACKET).take(5).all(|n| data[n] == 0x47);
    data.len() >= 3 * PACKET && (0..PACKET).any(beats)
}

fn format(data: &[u8]) -> Option<Format> {
    if data.starts_with(&[0x1a, 0x45, 0xdf, 0xa3]) {
        Some(Format::Mkv)
    } else if mp4::looks_like(data) {
        Some(Format::Mp4)
    } else if avi::looks_like(data) {
        Some(Format::Avi)
    } else if asf::looks_like(data) {
        Some(Format::Asf)
    } else if ps::looks_like(data) {
        Some(Format::Ps)
    } else if flv::looks_like(data) {
        Some(Format::Flv)
    } else if data.first() == Some(&0x47) {
        Some(Format::Ts)
    } else if vtt::looks_like(data) {
        Some(Format::Vtt)
    } else if ttml::looks_like(data) {
        Some(Format::Ttml)
    } else if flac::looks_like(data) {
        Some(Format::Flac)
    } else if ogg::looks_like(data) {
        Some(Format::Ogg)
    } else if pcm::is_aiff(data) {
        Some(Format::Aiff)
    } else if pcm::looks_like(data) {
        Some(Format::Wav)
    } else if bare::looks_like(data) && !is_inside_ts(data) {
        Some(Format::Bare)
    } else {
        None
    }
}

#[derive(Default)]
struct Lane {
    demuxer: Option<(Format, Box<dyn Demuxer>)>,
    /// The beginning, until it is clear what it is.
    head: Vec<u8>,
    /// Something of another kind may start here.
    look: bool,
    /// It belongs with the previous one, which has not been fetched yet when it is seen.
    joined: bool,
    /// Takes over when everything from the previous one has been fetched.
    next: Option<(Format, Box<dyn Demuxer>)>,
    /// Added to all times.
    shift: i64,
    given: Keys,
    listed: Option<Secret>,
    /// The length of the file in bytes, when it can be read anywhere.
    length: Option<u64>,
    /// The end may be read in advance, to know how long the file is.
    ends: bool,
    /// It has come this far, in 90 kHz.
    last: Option<i64>,
}

impl Lane {
    fn demuxer(&mut self) -> Option<&mut Box<dyn Demuxer>> {
        self.demuxer.as_mut().map(|d| &mut d.1)
    }

    fn push(&mut self, data: &[u8]) {
        self.change();
        if self.demuxer.is_some() && !self.look {
            return self.demuxer().unwrap().push(data);
        }
        self.head.extend_from_slice(data);
        // After a cover picture something other than MP3 can come.
        let tag = bare::tag(&self.head).filter(|size| self.length.is_some() && *size <= bare::MOST_TAG);
        if self.head.len() >= ENOUGH + tag.unwrap_or(0) && !ttml::is_unsure(&self.head) {
            self.begin();
        }
    }

    /// The previous one has been fetched, and the new one starts.
    fn change(&mut self) {
        if let Some(next) = self.next.take() {
            self.demuxer = Some(next);
            self.unlock();
            let head = std::mem::take(&mut self.head);
            self.demuxer().unwrap().push(&head);
        }
    }

    /// Now we know what it is, or may guess TS.
    fn begin(&mut self) {
        self.look = false;
        let joined = std::mem::take(&mut self.joined);
        // In the middle of a playlist only these two are swapped for each other. Anything else may be
        // something encrypted that happens to look like it.
        let found = format(&self.head).filter(|f| !joined || matches!(f, Format::Ts | Format::Mp4));
        if self.demuxer.is_none() || found.is_some_and(|f| self.demuxer.as_ref().is_some_and(|d| d.0 != f)) {
            let format = found.unwrap_or(Format::Ts);
            let demuxer: Box<dyn Demuxer> = match format {
                Format::Ts => match self.length {
                    Some(length) => Box::new(TsFile::new(length)),
                    None => Box::new(TsDemuxer::new()),
                },
                Format::Mkv => Box::new(MkvDemuxer::new()),
                Format::Mp4 => match self.length {
                    Some(length) if self.ends => Box::new(Mp4Demuxer::with_length(length)),
                    Some(_) => Box::new(Mp4Demuxer::new()),
                    None => Box::new(Mp4Demuxer::forward_only()),
                },
                Format::Avi if self.length.is_some() => Box::new(AviDemuxer::new()),
                Format::Avi => Box::new(AviDemuxer::forward_only()),
                Format::Asf => match self.length {
                    Some(length) => Box::new(TsFile::with(AsfDemuxer::new(), length)),
                    None => Box::new(AsfDemuxer::new()),
                },
                Format::Ps => match self.length {
                    Some(length) => Box::new(TsFile::with(PsDemuxer::new(), length)),
                    None => Box::new(PsDemuxer::new()),
                },
                Format::Flv => match self.length {
                    Some(length) => Box::new(TsFile::with(FlvDemuxer::new(), length)),
                    None => Box::new(FlvDemuxer::new()),
                },
                Format::Bare => Box::new(BareDemuxer::new(self.length)),
                Format::Vtt => Box::new(VttDemuxer::new()),
                Format::Ttml => Box::new(TtmlDemuxer::new()),
                Format::Flac => Box::new(FlacDemuxer::new(self.length)),
                Format::Ogg => Box::new(OggDemuxer::new(self.length)),
                Format::Wav | Format::Aiff => Box::new(PcmDemuxer::new(self.length)),
            };
            if joined && let Some((_, old)) = &mut self.demuxer {
                // The last of the previous one is fetched while its tracks are still valid.
                old.finish();
                self.next = Some((format, demuxer));
                return;
            }
            self.demuxer = Some((format, demuxer));
            self.unlock();
        }
        let head = std::mem::take(&mut self.head);
        self.demuxer().unwrap().push(&head);
    }

    fn unlock(&mut self) {
        if let Some((_, demuxer)) = &mut self.demuxer {
            demuxer.keys(&self.given, self.listed);
        }
    }

    fn flush(&mut self) {
        self.change();
        if !self.head.is_empty() {
            self.begin();
            self.change();
        }
    }

    fn restart(&mut self) {
        self.change();
        self.head.clear();
        (self.look, self.joined) = (self.length.is_none(), false);
        self.last = None;
        if let Some(demuxer) = self.demuxer() {
            demuxer.discontinuity();
        }
    }

    fn tracks(&self) -> &[Track] {
        self.demuxer.as_ref().map_or(&[], |d| d.1.tracks())
    }

    /// The counter in TS wraps around, and then the turn closest to zero applies.
    fn time(&self, pts: u64) -> u64 {
        const HALF: i64 = 1 << 32;
        let time = (pts as i64).saturating_add(self.shift);
        let ts = self.shift != 0 && self.demuxer.as_ref().is_some_and(|d| d.0 == Format::Ts);
        if ts { (time.saturating_add(HALF).rem_euclid(2 * HALF) - HALF) as u64 } else { time as u64 }
    }

    /// The position of the track when the first one we recognize counts as zero.
    fn rank(&self, id: u32) -> u32 {
        let known = |t: &Track| !matches!(t.codec, Codec::Unknown(_));
        let first = self.tracks().iter().position(known).unwrap_or(0);
        let at = self.tracks().iter().position(|t| t.id == id).unwrap_or(0);
        if at == first { 0 } else { (at + usize::from(at < first)) as u32 & 0xffff }
    }
}

pub struct Auto {
    /// The picture has number zero. The others exist as long as they are being fetched.
    lanes: BTreeMap<usize, Lane>,
    at: usize,
    /// What can be selected, with the number of the stream. Zero belongs to that of the picture.
    listed: Vec<(usize, Track)>,
    /// Everything that can be selected, when there is more than the stream of the picture.
    tracks: Vec<Track>,
    keys: Keys,
    /// The audio from a separate address must start here, or where the picture turns out to start.
    behind: Option<Behind>,
}

/// The audio after a seek, when everything from the key frame is to be included.
struct Behind {
    time: i64,
    /// The picture has arrived, so the time is the right one.
    settled: bool,
}

impl Auto {
    /// `length` is the length of the file in bytes, when it can be read anywhere.
    pub fn new(length: Option<u64>, keys: Keys) -> Self {
        let lane = Lane { given: keys.clone(), length, ends: true, ..Lane::default() };
        Self { lanes: BTreeMap::from([(0, lane)]), at: 0, listed: Vec::new(), tracks: Vec::new(), keys, behind: None }
    }

    /// Does not read the end in advance, for those who do not need to know the length.
    pub fn straight(mut self) -> Self {
        self.lanes.values_mut().for_each(|l| l.ends = false);
        self
    }

    fn main(&self) -> &Lane {
        &self.lanes[&0]
    }

    /// What there is to select without it being fetched yet. `Track::id` is decided here.
    pub fn list(&mut self, listed: Vec<(usize, Track)>) {
        self.listed = listed;
        self.merge();
    }

    /// What comes now belongs to the picture (0), or to separate audio or text.
    pub fn lane(&mut self, lane: usize) {
        self.at = lane;
        if !self.lanes.contains_key(&lane) {
            // When someone changes audio the previous one is gone, and starts over when it is selected again.
            let text = |n: usize| self.listed.iter().any(|l| l.0 == n && matches!(l.1.codec, Codec::WebVtt | Codec::Ttml));
            let new = text(lane);
            let gone: Vec<usize> = self.lanes.keys().copied().filter(|&n| n > 0 && n != PAIR && lane != PAIR && text(n) == new).collect();
            gone.iter().for_each(|n| drop(self.lanes.remove(n)));
            self.lanes.insert(lane, Lane { given: self.keys.clone(), ..Lane::default() });
        }
    }

    /// The key to what comes now, when it is stated in the playlist.
    pub fn unlock(&mut self, secret: Option<Secret>) {
        if let Some(lane) = self.lanes.get_mut(&self.at) {
            lane.listed = secret;
            lane.unlock();
        }
    }

    /// The times in the stream being read now are to be changed by this much, in 90 kHz.
    pub fn shift(&mut self, by: i64) {
        if let Some(lane) = self.lanes.get_mut(&self.at) {
            lane.shift = by;
        }
    }

    /// What it is packed in, when that can be seen.
    pub fn container(&self) -> Option<&'static str> {
        let (format, demuxer) = self.main().demuxer.as_ref()?;
        Some(match format {
            Format::Ts => "MPEG-TS",
            Format::Mkv => "Matroska",
            Format::Mp4 => "MP4",
            Format::Avi => "AVI",
            Format::Asf => "ASF",
            Format::Ps => "MPEG-PS",
            Format::Flv => "FLV",
            Format::Vtt => "WebVTT",
            Format::Ttml => "TTML",
            Format::Flac => "FLAC",
            Format::Ogg => "Ogg",
            Format::Wav => "WAV",
            Format::Aiff => "AIFF",
            // The audio with nothing around it.
            Format::Bare => match demuxer.tracks().first()?.codec {
                Codec::MpegAudio => "MPEG",
                Codec::Aac | Codec::AacLatm => "ADTS",
                Codec::Ac3 => "AC-3",
                Codec::Eac3 => "E-AC-3",
                Codec::Flac => "FLAC",
                _ => return None,
            },
        })
    }

    /// Has the audio arrived, but not the picture it belongs to?
    pub fn awaits_picture(&self) -> bool {
        let apart = self.at > 0 || self.lanes.iter().any(|(n, l)| *n > 0 && l.demuxer.is_some());
        apart && self.main().tracks().is_empty()
    }

    /// The length of the file with the audio, when that is the one being read now.
    pub fn sized(&mut self, length: Option<u64>) {
        if self.at == PAIR && let Some(lane) = self.lanes.get_mut(&PAIR) {
            lane.length = length;
        }
    }

    /// The next read must start at another position, in the file of the picture or that of the audio.
    pub fn next_jump(&mut self) -> Option<(usize, u64)> {
        [0, PAIR].into_iter().find_map(|n| Some((n, self.lanes.get_mut(&n)?.demuxer()?.jump()?)))
    }

    /// Are the times counted from the start of the file, also in what has no times of its own?
    pub fn is_measured(&self) -> bool {
        self.main().length.is_some()
    }

    /// Is it a format where the file can be played while it is being written?
    pub fn may_grow(&self) -> bool {
        self.main().length.is_some() && self.main().demuxer.as_ref().is_some_and(|d| d.0 == Format::Ts || d.1.may_grow())
    }

    /// Like `rests`, for those who have not asked for the length.
    pub fn goes_on(&mut self) -> bool {
        let Some(lane) = self.lanes.get_mut(&0) else { return false };
        let plain = lane.length.is_none();
        self.at == 0 && lane.demuxer.as_mut().is_some_and(|d| d.0 == Format::Ts && plain || d.1.rests())
    }

    /// The file of the picture is seekable. That of the audio has to follow as well as it can.
    pub fn can_seek_whole(&self) -> bool {
        self.main().demuxer.as_ref().is_some_and(|d| d.1.can_seek())
    }

    /// A packet from the file of the audio after `seek_whole`. What lies before the picture is discarded.
    fn catch_up(&mut self) -> Option<Packet> {
        let behind = self.behind.as_ref()?;
        let lane = self.lanes.get_mut(&PAIR)?;
        if behind.settled && lane.demuxer.as_ref().is_some_and(|d| d.1.can_seek()) {
            let (time, length) = (behind.time.max(0) as u64, lane.length);
            lane.last = None;
            lane.demuxer()?.seek(time, length);
            self.behind = None;
            return None;
        }
        loop {
            let packet = lane.demuxer()?.next_packet()?;
            let time = packet.pts.map(|pts| lane.time(pts) as i64);
            lane.last = time.max(lane.last);
            if behind.settled && time.is_some_and(|t| t >= behind.time) {
                self.behind = None;
                return Some(packet);
            }
        }
    }

    /// Whichever of the picture and the audio from a separate address is behind. The picture first,
    /// because it is the one that says what the clock is.
    pub fn turn(&self) -> usize {
        let sound = self.lanes.get(&PAIR).and_then(|l| l.last);
        if self.main().last.is_some_and(|picture| sound.is_none_or(|sound| sound <= picture)) { PAIR } else { 0 }
    }

    /// The stream being read now has ended, but not the others.
    pub fn finish_lane(&mut self) {
        if let Some(lane) = self.lanes.get_mut(&self.at) {
            lane.flush();
            if let Some(demuxer) = lane.demuxer() {
                demuxer.finish();
            }
        }
        self.merge();
    }

    /// Something else starts in all streams, perhaps in another format.
    pub fn restart(&mut self) {
        self.lanes.values_mut().for_each(Lane::restart);
    }

    /// Something else starts in the stream being read now, but not in the others.
    pub fn restart_lane(&mut self) {
        self.lanes.get_mut(&self.at).into_iter().for_each(Lane::restart);
    }

    /// Everything has been read. Did the file end long before what it says itself? Only applies to a
    /// whole file, because in a playlist the segments say nothing about the whole.
    pub fn is_cut_short(&self) -> bool {
        let lane = self.main();
        let Some((_, demuxer)) = &lane.demuxer else { return false };
        let last = lane.last.map_or(0, |last| last.saturating_sub(lane.shift).max(0) as u64);
        let found = demuxer.breaks_off(last).filter(|_| !demuxer.tracks().is_empty() && demuxer.error().is_none());
        found.is_some_and(|(at, whole)| whole.is_none_or(|whole| whole > at.saturating_add(SHORT)))
    }

    /// The stream being read now.
    pub fn at_lane(&self) -> usize {
        self.at
    }

    fn merge(&mut self) {
        self.tracks.clear();
        let apart = |(n, l): &(&usize, &Lane)| **n > 0 && l.demuxer.is_some();
        // We only know what audio there is once something has arrived.
        if self.listed.is_empty() && !self.lanes.iter().any(|l| apart(&l)) || self.lanes.values().all(|l| l.tracks().is_empty()) {
            return;
        }
        let mut sound_apart = false;
        for (&number, lane) in self.lanes.iter().filter(|(n, _)| **n > 0) {
            let known = self.listed.iter_mut().find(|l| l.0 == number);
            for own in lane.tracks() {
                let id = id_of(number) + lane.rank(own.id);
                let mut track = Track { id, default: true, ..own.clone() };
                sound_apart |= own.audio.is_some();
                if id == id_of(number) && let Some((_, known)) = &known {
                    track.language = known.language.clone().or(track.language);
                    track.name = known.name.clone().or(track.name);
                    (track.default, track.forced) = (known.default, known.forced);
                    track.atmos |= known.atmos;
                    (track.described, track.pages) = (known.described || track.described, known.pages.clone());
                }
                self.tracks.push(track);
            }
            // The next time someone asks we know what kind it is.
            if let (Some(known), Some(own)) = (known, self.tracks.iter().find(|t| t.id == id_of(number))) {
                (known.1.codec, known.1.private, known.1.audio) = (own.codec, own.private.clone(), own.audio);
            }
        }
        for (number, track) in self.listed.iter().filter(|l| l.0 > 0) {
            if !self.tracks.iter().any(|t| lane_of(t.id) == Some(*number)) {
                self.tracks.push(Track { id: id_of(*number), ..track.clone() });
            }
        }
        // In the order the list has them, so that nothing changes place when it is selected.
        self.tracks.sort_by_key(|t| t.id);
        let inside = self.listed.iter().find(|l| l.0 == 0).map(|l| &l.1);
        let own = self.lanes[&0].tracks().iter().cloned().map(|t| {
            // If the audio comes separately, that is the one that applies.
            let default = t.default && !(sound_apart && t.audio.is_some());
            let named = inside.filter(|_| crate::audio::decoder::can_play(t.codec));
            let language = t.language.clone().or(named.and_then(|n| n.language.clone()));
            let name = t.name.clone().or(named.and_then(|n| n.name.clone()));
            Track { default, language, name, ..t }
        });
        self.tracks.splice(0..0, own.collect::<Vec<_>>());
    }
}

impl Demuxer for Auto {
    fn push(&mut self, data: &[u8]) {
        if let Some(lane) = self.lanes.get_mut(&self.at) {
            lane.push(data);
        }
        self.merge();
    }

    fn finish(&mut self) {
        for lane in self.lanes.values_mut() {
            lane.flush();
            if let Some(demuxer) = lane.demuxer() {
                demuxer.finish();
            }
        }
        self.merge();
    }

    fn next_packet(&mut self) -> Option<Packet> {
        let caught = self.catch_up();
        let waits = self.behind.is_some() || caught.is_some();
        if let Some(packet) = caught {
            let lane = &self.lanes[&PAIR];
            return Some(Packet { track: id_of(PAIR) + lane.rank(packet.track), pts: packet.pts.map(|pts| lane.time(pts)), ..packet });
        }
        for (&number, lane) in self.lanes.iter_mut().filter(|l| *l.0 != PAIR || !waits) {
            let Some(packet) = lane.demuxer().and_then(|d| d.next_packet()) else { continue };
            if let (0, Some(behind), Some(pts)) = (number, &mut self.behind, packet.pts) && !behind.settled {
                let video = |t: &Track| t.codec.is_video();
                if lane.tracks().iter().find(|t| t.id == packet.track).is_some_and(video) || !lane.tracks().iter().any(video) {
                    (behind.time, behind.settled) = (behind.time.min(lane.time(pts) as i64), true);
                }
            }
            let track = if number == 0 { packet.track } else { id_of(number) + lane.rank(packet.track) };
            let pts = packet.pts.map(|pts| lane.time(pts));
            lane.last = pts.map(|t| t as i64).max(lane.last);
            return Some(Packet { track, pts, ..packet });
        }
        None
    }

    fn tracks(&self) -> &[Track] {
        if self.tracks.is_empty() { self.main().tracks() } else { &self.tracks }
    }

    fn discontinuity(&mut self) {
        let Some(lane) = self.lanes.get_mut(&self.at) else { return };
        lane.flush();
        if let Some(demuxer) = lane.demuxer() {
            demuxer.discontinuity();
        }
    }

    fn boundary(&mut self) {
        let Some(lane) = self.lanes.get_mut(&self.at) else { return };
        lane.flush();
        if let Some(demuxer) = lane.demuxer() {
            demuxer.boundary();
            // A playlist can go from TS to MP4 without saying so.
            (lane.look, lane.joined) = (lane.length.is_none(), true);
        }
    }

    fn duration(&self) -> Option<u64> {
        self.main().demuxer.as_ref()?.1.duration()
    }

    fn chapters(&self) -> &[Chapter] {
        self.main().demuxer.as_ref().map_or(&[], |d| d.1.chapters())
    }

    fn tags(&self) -> Option<&Arc<Tags>> {
        self.main().demuxer.as_ref()?.1.tags()
    }

    fn error(&self) -> Option<&str> {
        self.lanes.values().find_map(|l| l.demuxer.as_ref()?.1.error())
    }

    fn shut_out(&self) -> Option<&str> {
        self.lanes.values().find_map(|l| l.demuxer.as_ref()?.1.shut_out())
    }

    fn lacks_key(&self) -> bool {
        let mut open = self.lanes.values().filter_map(|l| l.demuxer.as_ref());
        open.clone().find(|d| d.1.error().is_some()).or_else(|| open.find(|d| d.1.shut_out().is_some())).is_some_and(|d| d.1.lacks_key())
    }

    fn is_scrambled(&self) -> bool {
        let mut open = self.lanes.values().filter_map(|l| l.demuxer.as_ref()).peekable();
        open.peek().is_some() && open.all(|d| d.1.is_scrambled())
    }

    fn key(&self, video: bool) -> Option<[u8; 16]> {
        self.lanes.values().find_map(|l| l.demuxer.as_ref()?.1.key(video))
    }

    fn can_seek(&self) -> bool {
        let can = |lane: &Lane| lane.demuxer.as_ref().is_some_and(|d| d.1.can_seek());
        can(self.main()) && self.lanes.get(&PAIR).is_none_or(can)
    }

    fn seek_whole(&mut self, time: u64, length: Option<u64>) {
        let lane = self.lanes.get_mut(&0);
        if let Some(demuxer) = lane.and_then(|l| {
            l.last = None;
            l.demuxer()
        }) {
            demuxer.seek_whole(time, length);
        }
        self.behind = Some(Behind { time: i64::try_from(time).unwrap_or(i64::MAX), settled: false });
    }

    fn seek(&mut self, time: u64, length: Option<u64>) {
        self.behind = None;
        for lane in [0, PAIR] {
            let Some(lane) = self.lanes.get_mut(&lane) else { continue };
            lane.last = None;
            let length = lane.length.or(length);
            if let Some(demuxer) = lane.demuxer() {
                demuxer.seek(time, length);
            }
        }
    }

    fn rests(&mut self) -> bool {
        self.may_grow() && self.lanes.get_mut(&0).and_then(Lane::demuxer).is_some_and(|d| d.rests())
    }

    fn look_around(&mut self) -> bool {
        self.lanes.get_mut(&0).and_then(Lane::demuxer).is_some_and(|d| d.look_around())
    }

    fn grown(&mut self, length: u64, tail: &[u8]) -> bool {
        if !self.may_grow() || self.main().length >= Some(length) {
            return false;
        }
        let Some(lane) = self.lanes.get_mut(&0) else { return false };
        let known = lane.demuxer().is_some_and(|d| d.grown(length, tail));
        if known || tail.is_empty() {
            lane.length = Some(length);
        }
        known
    }

    fn jump(&mut self) -> Option<u64> {
        self.lanes.get_mut(&0)?.demuxer()?.jump()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ts_som_borjar_mitt_i_ett_ljudpaket_ar_ts() {
        // The start of the frame in MP2, anywhere in the packets.
        let frame = [0xff, 0xfd, 0x84, 0x04];
        let packet: Vec<u8> = [0x47, 0x01, 0x01, 0x10].into_iter().chain(frame.into_iter().cycle().take(184)).collect();
        let data = packet.repeat(6);
        assert_eq!(format(&frame.repeat(200)), Some(Format::Bare));
        assert_eq!(format(&data), Some(Format::Ts));
        for from in (4..188).step_by(4) {
            assert_eq!(format(&data[from..]), None, "{from}"); // Then TS is guessed.
        }
    }
}
