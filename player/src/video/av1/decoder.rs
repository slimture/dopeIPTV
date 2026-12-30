//! The decoder from the outside: data in, finished pictures out in display order.
use std::collections::VecDeque;
use std::io::Write;
use std::ops::Range;
use std::sync::Arc;
use std::sync::atomic::Ordering;

use super::consts::*;
use super::frame::{AnyDecoded, AnyPicture, Decoded, Depth, Pools};
use super::header::{FrameHeader, Metadata};
use super::job::{FrameJob, GrainJob, RecPool, Switches, bytes_needed};
use super::obu::{self, Obu, TileGroup};
use super::work::Engine;
use crate::video::budget::{self, Budget, TOO_MUCH};
use crate::video::{Samples, View};

/// The display that the picture was made for (SMPTE ST 2086), as stated in the stream.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct MasteringDisplay {
    /// Red, green and blue as (x, y), in 1/65536.
    pub primaries: [[u16; 2]; 3],
    pub white_point: [u16; 2],
    /// Candela per square meter, in 1/256.
    pub luminance_max: u32,
    /// Candela per square meter, in 1/16384.
    pub luminance_min: u32,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct ContentLight {
    pub max_cll: u16,
    pub max_fall: u16,
}

/// The colors as the stream describes them. The numbers are those in ITU-T H.273, where 2
/// means that nothing is stated.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Colour {
    pub primaries: u8,
    pub transfer: u8,
    pub matrix: u8,
    pub full_range: bool,
    /// chroma_sample_position: 0 unknown, 1 left, 2 top left.
    pub chroma_position: u8,
    pub mastering_display: Option<MasteringDisplay>,
    pub content_light: Option<ContentLight>,
    /// Metadata according to ITU-T T.35, for example HDR10+, as it was in the stream.
    pub t35: Vec<Arc<[u8]>>,
}

impl Default for Colour {
    fn default() -> Self {
        Self {
            primaries: 2,
            transfer: 2,
            matrix: 2,
            full_range: false,
            chroma_position: 0,
            mastering_display: None,
            content_light: None,
            t35: Vec::new(),
        }
    }
}

/// The display, if that is what is described.
pub(super) fn mastering(metadata: &Metadata) -> Option<MasteringDisplay> {
    let &Metadata::HdrMdcv { primary_chromaticity_x: x, primary_chromaticity_y: y, white_point_chromaticity_x, white_point_chromaticity_y, luminance_max, luminance_min } = metadata else {
        return None;
    };
    Some(MasteringDisplay {
        primaries: [[x[0], y[0]], [x[1], y[1]], [x[2], y[2]]],
        white_point: [white_point_chromaticity_x, white_point_chromaticity_y],
        luminance_max,
        luminance_min,
    })
}

/// A finished picture.
pub struct Frame {
    picture: AnyPicture,
    /// The size of the visible picture in luma pixels.
    pub width: usize,
    pub height: usize,
    /// The size the picture is meant to be shown in (render_size).
    pub render: (usize, usize),
    pub bit_depth: u8,
    /// How much the chroma planes are subsampled: (1, 1) is 4:2:0, (1, 0) is 4:2:2
    /// and (0, 0) is 4:4:4.
    pub subsampling: (u8, u8),
    /// Only luma: planes 1 and 2 are empty.
    pub monochrome: bool,
    pub colour: Colour,
    /// In 90 kHz, from the data the picture came in.
    pub pts: Option<u64>,
    /// Pictures per second as a fraction, when the stream says so (timing_info with
    /// equal_picture_interval).
    pub rate: Option<(u32, u32)>,
    /// The picture is a key frame: decoding can start here.
    pub key: bool,
    /// Something was missing in the picture or in one it builds on.
    pub damaged: bool,
    /// The layer the picture belongs to (temporal_id and spatial_id), zero without layers.
    pub temporal_id: u8,
    pub spatial_id: u8,
}

impl Frame {
    pub fn planes(&self) -> usize {
        if self.monochrome { 1 } else { 3 }
    }

    pub fn plane(&self, index: usize) -> View<'_> {
        let (width, height) = if index == 0 {
            (self.width, self.height)
        } else if index >= self.planes() {
            (0, 0)
        } else {
            let (sx, sy) = self.subsampling;
            ((self.width + usize::from(sx)) >> sx, (self.height + usize::from(sy)) >> sy)
        };
        // SAFETY: the picture is finished, and no one writes to a finished picture.
        let (samples, stride) = unsafe {
            match &self.picture {
                AnyPicture::U8(picture) => (Samples::U8(picture.planes[index].as_slice()), picture.planes[index].stride),
                AnyPicture::U16(picture) => (Samples::U16(picture.planes[index].as_slice()), picture.planes[index].stride),
            }
        };
        View { samples, stride, width, height }
    }

    /// The visible picture plane by plane, like FFmpeg's rawvideo: one byte per
    /// pixel with eight bits, otherwise two with the lowest first.
    pub fn write(&self, out: &mut impl Write) -> std::io::Result<()> {
        for index in 0..self.planes() {
            let plane = self.plane(index);
            for y in 0..plane.height {
                let at = y * plane.stride;
                match plane.samples {
                    Samples::U8(data) => out.write_all(&data[at..at + plane.width])?,
                    Samples::U16(data) => {
                        for value in &data[at..at + plane.width] {
                            out.write_all(&value.to_le_bytes())?;
                        }
                    }
                }
            }
        }
        Ok(())
    }
}

#[derive(Debug, Clone)]
pub struct Settings {
    /// Number of threads. 0 means as many as the computer has cores.
    pub threads: usize,
    /// Apply the film grain that the stream describes.
    pub film_grain: bool,
    /// Pictures larger than this, in luma pixels, are not decoded.
    pub max_pixels: usize,
    /// How many bytes the pictures and their grids may take together:
    /// the references, the ones being decoded and the ones waiting to be fetched. From two
    /// thirds of it fewer pictures are decoded at the same time, and a picture that still
    /// does not fit is not decoded.
    pub max_memory: usize,
    /// Which of the stream's operating points is decoded (operatingPoint).
    pub operating_point: usize,
    /// Show all spatial layers instead of only the highest in each
    /// time instant. Matters only for streams with layers.
    pub all_layers: bool,
    /// Also show the pictures the stream hides. For the tests.
    #[doc(hidden)]
    pub hidden: bool,
    /// The filters after reconstruction: the edges between blocks, CDEF and loop
    /// restoration. Turning them off gives a wrong picture, but shows when debugging
    /// in which step an error arises (dav1d has the same switches).
    pub deblock: bool,
    pub cdef: bool,
    pub restoration: bool,
}

impl Default for Settings {
    fn default() -> Self {
        Self {
            threads: 1,
            film_grain: true,
            max_pixels: budget::MAX_AREA,
            max_memory: budget::USUAL,
            operating_point: 0,
            all_layers: false,
            hidden: false,
            deblock: true,
            cdef: true,
            restoration: true,
        }
    }
}

/// What has happened so far.
#[derive(Debug, Clone, Default)]
pub struct Stats {
    /// Pictures that were decoded, and how many of them were shown.
    pub decoded: u64,
    pub shown: u64,
    /// Pictures skipped because something they build on was missing.
    pub skipped: u64,
    /// Pictures where the data was broken.
    pub damaged: u64,
    /// The latest error, if any.
    pub error: Option<&'static str>,
}

/// A picture being received: the header has come, the tiles are coming.
struct Pending {
    hdr: Arc<FrameHeader>,
    data: Vec<u8>,
    /// Where each tile is in `data`. Empty for those that have not come.
    tiles: Vec<Range<usize>>,
    pts: Option<u64>,
}

/// The film grain for a picture in the queue, whatever type of pixels it has.
trait Grained: Send + Sync {
    fn done(&self) -> bool;
    fn picture(&self) -> AnyPicture;
}

impl<P: Depth> Grained for GrainJob<P> {
    fn done(&self) -> bool {
        GrainJob::done(self)
    }

    fn picture(&self) -> AnyPicture {
        GrainJob::picture(self)
    }
}

/// A picture to be shown, in the queue until it is finished.
struct Out {
    source: AnyDecoded,
    grain: Option<Arc<dyn Grained>>,
    render: (usize, usize),
    colour: Colour,
    pts: Option<u64>,
    rate: Option<(u32, u32)>,
    key: bool,
    temporal_id: u8,
    spatial_id: u8,
}

impl Out {
    fn ready(&self) -> bool {
        self.source.complete() && self.grain.as_ref().is_none_or(|grain| grain.done())
    }
}

/// What has to wait until a finished picture has been fetched: it takes up the memory.
enum Stalled {
    Decode(Pending),
    Show(AnyDecoded, Arc<FrameHeader>, Option<u64>),
}

/// Input that came while something was waiting.
enum Later {
    Units(Vec<u8>, Option<u64>),
    Unit(Vec<u8>, Option<u64>),
    End,
    Cut,
}

/// How much input may wait. Someone who never fetches the pictures must not fill the memory.
const MOST_LATER: usize = 64 << 20;

impl Later {
    fn bytes(&self) -> usize {
        size_of::<Self>() + if let Self::Units(data, _) | Self::Unit(data, _) = self { data.capacity() } else { 0 }
    }
}

/// Decodes AV1: data in with `push`, pictures out in display order with `poll`
/// or `next`.
pub struct Decoder {
    settings: Settings,
    stats: Stats,
    parser: obu::Parser,
    engine: Engine,
    pools: Pools,
    pub(in crate::video) budget: Budget,
    recs: Arc<RecPool>,
    /// The pictures in the reference slots, in step with the parser's `refs`.
    slots: [Option<AnyDecoded>; NUM_REF_FRAMES],
    pending: Option<Pending>,
    /// Exists only when the foremost picture in `queue` is ready to be fetched.
    stalled: Option<Stalled>,
    later: VecDeque<Later>,
    later_bytes: usize,
    queue: VecDeque<Out>,
    /// With layers: the highest picture so far in the time instant, and its spatial_id.
    held: Option<(u8, Out)>,
    /// The latest picture, to repair broken key frames from.
    last: Option<AnyDecoded>,
    /// The sequence's largest picture and bit depth: if they change, the pools are emptied.
    format: (u32, u32, u8),
    mastering_display: Option<MasteringDisplay>,
    content_light: Option<ContentLight>,
    /// T.35 metadata for the next picture shown.
    t35: Vec<Arc<[u8]>>,
    /// How many pictures may be in progress at the same time.
    limit: usize,
}

impl Default for Decoder {
    fn default() -> Self {
        Self::new(Settings::default())
    }
}

impl Decoder {
    pub fn new(settings: Settings) -> Self {
        let threads = match settings.threads {
            0 => std::thread::available_parallelism().map_or(1, |n| n.get()),
            n => n,
        };
        let engine = Engine::new(threads.min(64));
        let mut parser = obu::Parser::new();
        parser.set_operating_point(settings.operating_point);
        let limit = (engine.threads() + 1).min(9);
        let budget = Budget::new(settings.max_memory);
        Self {
            settings,
            stats: Stats::default(),
            parser,
            engine,
            pools: Pools::new(budget.lent.clone()),
            budget,
            recs: RecPool::new(),
            slots: Default::default(),
            pending: None,
            stalled: None,
            later: VecDeque::new(),
            later_bytes: 0,
            queue: VecDeque::new(),
            held: None,
            last: None,
            format: (0, 0, 0),
            mastering_display: None,
            content_light: None,
            t35: Vec::new(),
            limit,
        }
    }

    /// Called from another thread when a picture has been finished.
    pub fn set_waker(&mut self, waker: Arc<dyn Fn() + Send + Sync>) {
        self.engine.set_waker(waker);
    }

    /// The track's settings from Matroska or MP4 (av1C). False if they cannot
    /// be used.
    pub fn configure(&mut self, record: &[u8]) -> bool {
        let Ok(config) = obu::av1c(record) else { return false };
        self.units(config.config_obus, None);
        true
    }

    /// A temporal unit as a sequence of OBUs with a length in each (low
    /// overhead bitstream format): a block from Matroska, a sample from MP4, a
    /// frame from IVF or a PES packet from a transport stream.
    pub fn push(&mut self, data: &[u8], pts: Option<u64>) {
        if self.overfull() {
            return;
        }
        self.units(data, pts);
        self.end_unit();
    }

    /// A temporal unit in the format of the standard's annex B, without its own
    /// length in front.
    pub fn push_annexb(&mut self, data: &[u8], pts: Option<u64>) {
        if self.overfull() {
            return;
        }
        for unit in obu::annexb_obus(data) {
            if self.stalled.is_some() {
                self.postpone(Later::Unit(unit.to_vec(), pts));
            } else {
                self.unit(unit, pts);
            }
        }
        self.end_unit();
    }

    /// Something is missing before the next input: nothing is shown until the next key frame.
    pub fn discontinuity(&mut self) {
        if self.stalled.is_some() {
            return self.postpone(Later::Cut);
        }
        self.pending = None;
        self.flush_held();
        self.lost();
    }

    /// The stream has ended: the rest of the pictures can be fetched.
    pub fn finish(&mut self) {
        self.end_unit();
    }

    /// Is there a picture to fetch without waiting?
    pub fn ready(&self) -> bool {
        self.queue.front().is_some_and(Out::ready)
    }

    /// The next picture in display order if it is finished.
    pub fn poll(&mut self) -> Option<Frame> {
        self.engine.drain();
        while !self.ready() {
            if !self.resume() {
                return None;
            }
        }
        let out = self.queue.pop_front()?;
        let layout = *out.source.layout();
        let damaged = out.source.is_damaged();
        let picture = match (&out.grain, &out.source) {
            (Some(grain), _) => grain.picture(),
            (None, AnyDecoded::U8(decoded)) => AnyPicture::U8(decoded.pic.clone()),
            (None, AnyDecoded::U16(decoded)) => AnyPicture::U16(decoded.pic.clone()),
        };
        self.stats.shown += 1;
        self.stats.damaged += u64::from(damaged);
        if let Some(why) = out.source.why() {
            self.stats.error = Some(why);
        }
        Some(Frame {
            picture,
            width: layout.upscaled_width,
            height: layout.frame_height,
            render: out.render,
            bit_depth: layout.bit_depth,
            subsampling: layout.sub,
            monochrome: layout.mono,
            colour: out.colour,
            pts: out.pts,
            rate: out.rate,
            key: out.key,
            damaged,
            temporal_id: out.temporal_id,
            spatial_id: out.spatial_id,
        })
    }

    /// The next picture in display order. Waits for pictures in progress, and gives
    /// `None` only when everything fed in is decoded and fetched.
    pub fn next(&mut self) -> Option<Frame> {
        loop {
            let queue = &self.queue;
            self.engine.wait(|| queue.front().is_none_or(Out::ready));
            if self.ready() || !self.resume() {
                return self.poll();
            }
        }
    }

    fn postpone(&mut self, later: Later) {
        self.later_bytes += later.bytes();
        self.later.push_back(later);
    }

    /// Is too much waiting already? Then this is lost, and nothing is shown until
    /// the next key frame.
    fn overfull(&mut self) -> bool {
        let over = self.stalled.is_some() && self.later_bytes > MOST_LATER.min(self.budget.most);
        if over {
            self.stats.error = Some(TOO_MUCH);
            self.stats.skipped += 1;
            self.budget.refused += 1;
            if !matches!(self.later.back(), Some(Later::Cut)) {
                self.postpone(Later::Cut);
            }
        }
        over
    }

    /// Picks up what was waiting for memory, now that the finished pictures are fetched.
    /// False when nothing is waiting.
    fn resume(&mut self) -> bool {
        match self.stalled.take() {
            None => return false,
            Some(Stalled::Decode(pending)) => self.decode(pending),
            Some(Stalled::Show(source, hdr, pts)) => self.show_again(source, hdr, pts),
        }
        // What comes after a new stall is put last in the queue, so the rest goes around it.
        self.later_bytes = 0;
        for later in std::mem::take(&mut self.later) {
            if self.stalled.is_some() {
                self.postpone(later);
                continue;
            }
            match later {
                Later::Units(data, pts) => self.units(&data, pts),
                Later::Unit(unit, pts) => self.unit(&unit, pts),
                Later::End => self.end_unit(),
                Later::Cut => self.discontinuity(),
            }
        }
        true
    }

    /// How many pictures are waiting to be fetched, finished or not.
    pub(crate) fn waiting(&self) -> usize {
        self.queue.len()
    }

    pub fn stats(&self) -> Stats {
        self.stats.clone()
    }

    /// The OBUs in `data`, one at a time.
    fn units(&mut self, data: &[u8], pts: Option<u64>) {
        let mut rest = data;
        while !rest.is_empty() {
            if self.stalled.is_some() {
                return self.postpone(Later::Units(rest.to_vec(), pts));
            }
            match obu::obu_length(rest) {
                Ok(len) => {
                    let (unit, tail) = rest.split_at(len.min(rest.len()));
                    rest = tail;
                    self.unit(unit, pts);
                }
                Err(error) => {
                    // The rest cannot be split. If it was a picture that was cut
                    // off, no one knows any more what the reference slots should contain.
                    self.stats.error = Some(error.as_str());
                    let kind = (rest[0] >> 3) & 15;
                    if error == obu::Error::Truncated && (kind == OBU_FRAME_HEADER || i16::from(kind) == i16::from(OBU_FRAME)) {
                        self.pending = None;
                        self.stats.damaged += 1;
                        self.lost();
                    }
                    break;
                }
            }
        }
    }

    /// Pictures have been lost: there is nothing to build on until the next key frame.
    fn lost(&mut self) {
        self.parser.reset();
        self.slots = Default::default();
        self.t35.clear();
    }

    fn unit(&mut self, unit: &[u8], pts: Option<u64>) {
        if self.pending.is_some() && self.parser.interrupts(unit) {
            self.submit(false);
            if self.stalled.is_some() {
                return self.postpone(Later::Unit(unit.to_vec(), pts));
            }
        }
        match self.parser.obu_whole(unit) {
            Ok(Obu::TemporalDelimiter) => self.flush_held(),
            Ok(Obu::SequenceHeader(seq, changed)) => {
                if changed {
                    self.mastering_display = None;
                    self.content_light = None;
                }
                let format = (seq.max_frame_width_minus_1, seq.max_frame_height_minus_1, seq.bit_depth);
                if format != self.format {
                    self.format = format;
                    self.pools.clear();
                }
            }
            Ok(Obu::FrameHeader(hdr)) => {
                if hdr.show_existing_frame {
                    self.show_existing(&hdr, pts);
                } else {
                    self.begin(hdr, pts);
                }
            }
            Ok(Obu::Frame(hdr, group)) => {
                self.begin(hdr, pts);
                self.tiles(&group);
            }
            Ok(Obu::TileGroup(group)) => self.tiles(&group),
            Ok(Obu::Metadata(metadata)) => self.metadata(metadata),
            Ok(Obu::Ignored) => {}
            Err(error) => {
                self.stats.error = Some(error.as_str());
                let kind = unit.first().map_or(0, |byte| (byte >> 3) & 15);
                let frame = kind == OBU_FRAME_HEADER || i16::from(kind) == i16::from(OBU_FRAME);
                match error {
                    obu::Error::MissingReference(_) | obu::Error::ReferenceFormat(_) | obu::Error::ReferenceScale(_) | obu::Error::NoSequenceHeader => {
                        self.stats.skipped += u64::from(frame);
                    }
                    _ => self.stats.damaged += u64::from(frame),
                }
                // The header could be read but not the tiles: the picture is repaired.
                if self.pending.is_none()
                    && let Some(hdr) = self.parser.frame_header().cloned()
                {
                    self.begin(hdr, pts);
                }
            }
        }
    }

    fn begin(&mut self, hdr: Arc<FrameHeader>, pts: Option<u64>) {
        let tiles = vec![0..0; hdr.num_tiles()];
        self.pending = Some(Pending { hdr, data: Vec::new(), tiles, pts });
    }

    fn tiles(&mut self, group: &TileGroup<'_>) {
        let Some(pending) = &mut self.pending else { return };
        for (offset, tile) in group.tiles.iter().enumerate() {
            let start = pending.data.len();
            pending.data.extend_from_slice(tile);
            if let Some(range) = pending.tiles.get_mut(group.tg_start + offset) {
                *range = start..pending.data.len();
            }
        }
        if group.last {
            self.submit(true);
        }
    }

    fn metadata(&mut self, metadata: Metadata) {
        match metadata {
            Metadata::HdrCll { max_cll, max_fall } => self.content_light = Some(ContentLight { max_cll, max_fall }),
            Metadata::HdrMdcv { .. } => self.mastering_display = mastering(&metadata),
            Metadata::ItutT35(data) => {
                if self.t35.len() < 16 {
                    self.t35.push(data);
                }
            }
            _ => {}
        }
    }

    /// The end of a temporal unit: a picture that was not completed is repaired, and with
    /// layers the highest one that came is shown.
    fn end_unit(&mut self) {
        if self.stalled.is_none() && self.pending.is_some() {
            self.submit(false);
        }
        if self.stalled.is_some() {
            return self.postpone(Later::End);
        }
        self.flush_held();
        self.engine.throttle(self.limit);
    }

    fn flush_held(&mut self) {
        if let Some((_, out)) = self.held.take() {
            self.queue.push_back(out);
        }
    }

    /// The received picture goes to decoding. `complete` is false when
    /// tiles are missing.
    fn submit(&mut self, complete: bool) {
        let Some(pending) = self.pending.take() else { return };
        if !complete {
            let hdr = &pending.hdr;
            self.stats.damaged += 1;
            if !self.parser.end_frame(hdr) {
                // The parser already counts the picture as lost.
                self.forget(hdr.refresh_frame_flags);
                return;
            }
        }
        self.decode(pending);
    }

    fn decode(&mut self, mut pending: Pending) {
        let hdr = pending.hdr.clone();
        let started = if hdr.seq.bit_depth == 8 { self.start::<u8>(&mut pending) } else { self.start::<u16>(&mut pending) };
        match started {
            Ok(decoded) => {
                for (index, slot) in self.slots.iter_mut().enumerate() {
                    if hdr.refresh_frame_flags >> index & 1 != 0 {
                        *slot = Some(decoded.clone());
                    }
                }
                self.last = Some(decoded.clone());
                self.stats.decoded += 1;
                if hdr.show_frame || self.settings.hidden {
                    self.show(decoded, &hdr, pending.pts);
                }
                self.engine.throttle(self.limit);
            }
            Err(TOO_MUCH) if self.ready() => self.stalled = Some(Stalled::Decode(pending)),
            Err(why) => {
                self.stats.error = Some(why);
                self.stats.skipped += 1;
                self.forget(hdr.refresh_frame_flags);
            }
        }
    }

    /// The slots a picture would have written to no longer have a picture.
    fn forget(&mut self, refresh_frame_flags: u8) {
        for (index, slot) in self.slots.iter_mut().enumerate() {
            if refresh_frame_flags >> index & 1 != 0 {
                *slot = None;
            }
        }
    }

    /// Makes sure that `need` more bytes fit, even if that means waiting for
    /// pictures in progress.
    fn make_room(&mut self, need: usize) -> Result<(), &'static str> {
        self.engine.drain();
        let fewer = |least: usize| {
            let running = self.engine.tasks();
            running > least && {
                self.engine.throttle(running - 1);
                true
            }
        };
        let done = self.budget.make_room(need, fewer, |most| self.pools.shrink(most));
        // If there are finished pictures to fetch it tries again after that.
        self.budget.refused += u64::from(done.is_err() && !self.ready());
        done
    }

    fn start<P: Depth>(&mut self, pending: &mut Pending) -> Result<AnyDecoded, &'static str> {
        let hdr = &pending.hdr;
        let width = hdr.upscaled_width.max(hdr.frame_width);
        if hdr.frame_width == 0 || hdr.frame_height == 0 || width.saturating_mul(hdr.frame_height) > self.settings.max_pixels {
            return Err("the picture is larger than the decoder accepts");
        }
        let switches = Switches { deblock: self.settings.deblock, cdef: self.settings.cdef, restoration: self.settings.restoration };
        let grain = self.settings.film_grain && hdr.film_grain_params.apply_grain;
        self.make_room(bytes_needed(hdr, &switches, grain, pending.data.capacity()))?;
        let (data, tiles) = (std::mem::take(&mut pending.data), std::mem::take(&mut pending.tiles));
        let mut refs: [Option<Arc<Decoded<P>>>; REFS_PER_FRAME] = Default::default();
        let mut missing = false;
        if !hdr.frame_is_intra {
            for (reference, &slot) in refs.iter_mut().zip(&hdr.ref_frame_idx) {
                *reference = self.slots.get(slot).and_then(|slot| slot.as_ref()).and_then(P::of).cloned();
                missing |= reference.is_none();
            }
        }
        let last = || self.last.as_ref().and_then(P::of).cloned();
        let patch = if hdr.frame_is_intra { last() } else { refs.iter().flatten().next().cloned().or_else(last) };
        let (job, decoded) = FrameJob::<P>::new(hdr.clone(), data, tiles, refs, patch, &self.pools, &self.recs, &switches);
        if missing {
            decoded.damaged.store(true, Ordering::Relaxed);
        }
        self.engine.submit(job);
        Ok(P::any(decoded))
    }

    /// 7.21 for the pixels: the picture in a slot is shown, and if it is a
    /// key frame everything starts over from it.
    fn show_existing(&mut self, hdr: &Arc<FrameHeader>, pts: Option<u64>) {
        let Some(source) = self.slots.get(hdr.frame_to_show_map_idx).cloned().flatten() else {
            self.stats.error = Some("the picture to show does not exist");
            self.stats.skipped += 1;
            self.forget(hdr.refresh_frame_flags);
            return;
        };
        for (index, slot) in self.slots.iter_mut().enumerate() {
            if hdr.refresh_frame_flags >> index & 1 != 0 {
                *slot = Some(source.clone());
            }
        }
        self.show_again(source, hdr.clone(), pts);
    }

    fn show_again(&mut self, source: AnyDecoded, hdr: Arc<FrameHeader>, pts: Option<u64>) {
        // A few bytes are enough to show a picture once more, and the grain
        // takes a whole picture each time.
        if self.settings.film_grain && hdr.film_grain_params.apply_grain {
            let layout = *source.layout();
            if let Err(why) = self.make_room(layout.picture_bytes(layout.final_size())) {
                if self.ready() {
                    self.stalled = Some(Stalled::Show(source, hdr, pts));
                    return;
                }
                self.stats.error = Some(why);
                self.stats.skipped += 1;
                return;
            }
        }
        self.show(source, &hdr, pts);
    }

    /// 7.18: the picture is put in the queue of pictures to show.
    fn show(&mut self, source: AnyDecoded, hdr: &FrameHeader, pts: Option<u64>) {
        let seq = &hdr.seq;
        let grain = (self.settings.film_grain && hdr.film_grain_params.apply_grain).then(|| -> Arc<dyn Grained> {
            let params = hdr.film_grain_params.clone();
            match &source {
                AnyDecoded::U8(decoded) => {
                    let job = GrainJob::new(decoded.clone(), params, seq.matrix_coefficients, &self.pools);
                    self.engine.submit(job.clone());
                    job
                }
                AnyDecoded::U16(decoded) => {
                    let job = GrainJob::new(decoded.clone(), params, seq.matrix_coefficients, &self.pools);
                    self.engine.submit(job.clone());
                    job
                }
            }
        });
        let out = Out {
            source,
            grain,
            render: (hdr.render_width, hdr.render_height),
            colour: Colour {
                primaries: seq.color_primaries,
                transfer: seq.transfer_characteristics,
                matrix: seq.matrix_coefficients,
                full_range: seq.color_range,
                chroma_position: seq.chroma_sample_position,
                mastering_display: self.mastering_display,
                content_light: self.content_light,
                t35: std::mem::take(&mut self.t35),
            },
            pts,
            rate: seq.rate(),
            key: hdr.frame_type == KEY_FRAME,
            temporal_id: hdr.temporal_id,
            spatial_id: hdr.spatial_id,
        };
        // With spatial layers only the highest in each time instant is shown (7.18.1).
        let layers = (seq.operating_point_idc_selected >> 8) as u8;
        if self.settings.all_layers || layers == 0 {
            self.queue.push_back(out);
            return;
        }
        let top = 7 - layers.leading_zeros() as u8;
        if hdr.spatial_id >= top {
            self.held = None;
            self.queue.push_back(out);
        } else if self.held.as_ref().is_none_or(|(held, _)| *held <= hdr.spatial_id) {
            self.held = Some((hdr.spatial_id, out));
        }
    }
}
