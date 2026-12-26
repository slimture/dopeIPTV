//! Avkodaren utifrån: data in, färdiga bilder ut i visningsordning.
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

/// Skärmen som bilden är gjord för (SMPTE ST 2086), som den står i strömmen.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct MasteringDisplay {
    /// Rött, grönt och blått som (x, y), i 1/65536.
    pub primaries: [[u16; 2]; 3],
    pub white_point: [u16; 2],
    /// Candela per kvadratmeter, i 1/256.
    pub luminance_max: u32,
    /// Candela per kvadratmeter, i 1/16384.
    pub luminance_min: u32,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct ContentLight {
    pub max_cll: u16,
    pub max_fall: u16,
}

/// Färgerna så som strömmen beskriver dem. Talen är de i ITU-T H.273, där 2
/// betyder att inget är sagt.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Colour {
    pub primaries: u8,
    pub transfer: u8,
    pub matrix: u8,
    pub full_range: bool,
    /// chroma_sample_position: 0 okänd, 1 till vänster, 2 uppe till vänster.
    pub chroma_position: u8,
    pub mastering_display: Option<MasteringDisplay>,
    pub content_light: Option<ContentLight>,
    /// Metadata enligt ITU-T T.35, till exempel HDR10+, så som den låg i strömmen.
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

/// Skärmen, om det är den som beskrivs.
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

/// En färdig bild.
pub struct Frame {
    picture: AnyPicture,
    /// Den synliga bildens storlek i lumapunkter.
    pub width: usize,
    pub height: usize,
    /// Storleken bilden är tänkt att visas i (render_size).
    pub render: (usize, usize),
    pub bit_depth: u8,
    /// Hur mycket färgplanen är förminskade: (1, 1) är 4:2:0, (1, 0) är 4:2:2
    /// och (0, 0) är 4:4:4.
    pub subsampling: (u8, u8),
    /// Bara luma: planen 1 och 2 är tomma.
    pub monochrome: bool,
    pub colour: Colour,
    /// I 90 kHz, från datat bilden kom i.
    pub pts: Option<u64>,
    /// Bilder per sekund som bråk, när strömmen säger det (timing_info med
    /// equal_picture_interval).
    pub rate: Option<(u32, u32)>,
    /// Bilden är en nyckelbild: härifrån går det att börja.
    pub key: bool,
    /// Något saknades i bilden eller i en bild den bygger på.
    pub damaged: bool,
    /// Lagret bilden hör till (temporal_id och spatial_id), noll utan lager.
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
        // SAFETY: bilden är färdig, och ingen skriver i en färdig bild.
        let (samples, stride) = unsafe {
            match &self.picture {
                AnyPicture::U8(picture) => (Samples::U8(picture.planes[index].as_slice()), picture.planes[index].stride),
                AnyPicture::U16(picture) => (Samples::U16(picture.planes[index].as_slice()), picture.planes[index].stride),
            }
        };
        View { samples, stride, width, height }
    }

    /// Den synliga bilden plan för plan, som FFmpegs rawvideo: en byte per
    /// punkt med åtta bitar, annars två med den lägsta först.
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
    /// Antal trådar. 0 betyder så många som datorn har kärnor.
    pub threads: usize,
    /// Lägg på filmkornet som strömmen beskriver.
    pub film_grain: bool,
    /// Större bilder än så här, i lumapunkter, avkodas inte.
    pub max_pixels: usize,
    /// Så många byte får bilderna och deras rutnät ta tillsammans:
    /// referenserna, de som avkodas och de som väntar på att hämtas. Från två
    /// tredjedelar av det avkodas färre bilder samtidigt, och en bild som ändå
    /// inte ryms avkodas inte.
    pub max_memory: usize,
    /// Vilken av strömmens driftpunkter som avkodas (operatingPoint).
    pub operating_point: usize,
    /// Visa alla rumsliga lager i stället för bara det högsta i varje
    /// tidpunkt. Spelar bara roll för strömmar med lager.
    pub all_layers: bool,
    /// Visa också bilderna som strömmen döljer. För proven.
    #[doc(hidden)]
    pub hidden: bool,
    /// Filtren efter återskapandet: kanterna mellan block, CDEF och loop
    /// restoration. Att stänga av dem ger fel bild, men visar vid felsökning
    /// i vilket steg ett fel uppstår (dav1d har samma växlar).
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

/// Vad som har hänt hittills.
#[derive(Debug, Clone, Default)]
pub struct Stats {
    /// Bilder som avkodades, och hur många av dem som visades.
    pub decoded: u64,
    pub shown: u64,
    /// Bilder som hoppades över för att något de bygger på saknades.
    pub skipped: u64,
    /// Bilder där datat var trasigt.
    pub damaged: u64,
    /// Det senaste felet, om något.
    pub error: Option<&'static str>,
}

/// En bild som tas emot: huvudet har kommit, rutorna kommer.
struct Pending {
    hdr: Arc<FrameHeader>,
    data: Vec<u8>,
    /// Var varje ruta ligger i `data`. Tomt för dem som inte har kommit.
    tiles: Vec<Range<usize>>,
    pts: Option<u64>,
}

/// Filmkornet till en bild i kön, vilken sorts bildpunkter den än har.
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

/// En bild som ska visas, i kö tills den är färdig.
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

/// Det som får vänta tills en färdig bild har hämtats: den tar minnet.
enum Stalled {
    Decode(Pending),
    Show(AnyDecoded, Arc<FrameHeader>, Option<u64>),
}

/// Inmatning som kom medan något väntade.
enum Later {
    Units(Vec<u8>, Option<u64>),
    Unit(Vec<u8>, Option<u64>),
    End,
    Cut,
}

/// Så mycket inmatning får vänta. Den som aldrig hämtar bilderna ska inte fylla minnet.
const MOST_LATER: usize = 64 << 20;

impl Later {
    fn bytes(&self) -> usize {
        size_of::<Self>() + if let Self::Units(data, _) | Self::Unit(data, _) = self { data.capacity() } else { 0 }
    }
}

/// Avkodar AV1: data in med `push`, bilder ut i visningsordning med `poll`
/// eller `next`.
pub struct Decoder {
    settings: Settings,
    stats: Stats,
    parser: obu::Parser,
    engine: Engine,
    pools: Pools,
    pub(in crate::video) budget: Budget,
    recs: Arc<RecPool>,
    /// Bilderna på referensplatserna, i takt med tolkens `refs`.
    slots: [Option<AnyDecoded>; NUM_REF_FRAMES],
    pending: Option<Pending>,
    /// Finns bara när den främsta bilden i `queue` är färdig att hämta.
    stalled: Option<Stalled>,
    later: VecDeque<Later>,
    later_bytes: usize,
    queue: VecDeque<Out>,
    /// Med lager: den högsta bilden hittills i tidpunkten, och dess spatial_id.
    held: Option<(u8, Out)>,
    /// Den senaste bilden, att laga trasiga nyckelbilder ur.
    last: Option<AnyDecoded>,
    /// Sekvensens största bild och bitdjup: byts de töms förråden.
    format: (u32, u32, u8),
    mastering_display: Option<MasteringDisplay>,
    content_light: Option<ContentLight>,
    /// T.35-metadata till nästa bild som visas.
    t35: Vec<Arc<[u8]>>,
    /// Så många bilder får vara på gång samtidigt.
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

    /// Anropas från en annan tråd när en bild har blivit färdig.
    pub fn set_waker(&mut self, waker: Arc<dyn Fn() + Send + Sync>) {
        self.engine.set_waker(waker);
    }

    /// Spårets inställningar ur Matroska eller MP4 (av1C). Falskt om de inte
    /// går att använda.
    pub fn configure(&mut self, record: &[u8]) -> bool {
        let Ok(config) = obu::av1c(record) else { return false };
        self.units(config.config_obus, None);
        true
    }

    /// En temporal unit som en följd av OBU:er med längd i varje (low
    /// overhead bitstream format): ett block ur Matroska, ett prov ur MP4, en
    /// ram ur IVF eller ett PES-paket ur en transportström.
    pub fn push(&mut self, data: &[u8], pts: Option<u64>) {
        if self.overfull() {
            return;
        }
        self.units(data, pts);
        self.end_unit();
    }

    /// En temporal unit i formatet från standardens bilaga B, utan sin egen
    /// längd framför.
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

    /// Något saknas före nästa inmatning: inget visas förrän nästa nyckelbild.
    pub fn discontinuity(&mut self) {
        if self.stalled.is_some() {
            return self.postpone(Later::Cut);
        }
        self.pending = None;
        self.flush_held();
        self.lost();
    }

    /// Strömmen är slut: resten av bilderna går att hämta.
    pub fn finish(&mut self) {
        self.end_unit();
    }

    /// Finns en bild att hämta utan att vänta?
    pub fn ready(&self) -> bool {
        self.queue.front().is_some_and(Out::ready)
    }

    /// Nästa bild i visningsordning om den är färdig.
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

    /// Nästa bild i visningsordning. Väntar på bilder som är på gång, och ger
    /// `None` först när allt som matats in är avkodat och hämtat.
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

    /// Väntar det redan för mycket? Då går det här förlorat, och inget visas förrän
    /// nästa nyckelbild.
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

    /// Tar upp det som väntade på minne, nu när de färdiga bilderna är hämtade.
    /// Falskt när inget väntar.
    fn resume(&mut self) -> bool {
        match self.stalled.take() {
            None => return false,
            Some(Stalled::Decode(pending)) => self.decode(pending),
            Some(Stalled::Show(source, hdr, pts)) => self.show_again(source, hdr, pts),
        }
        // Det som kommer efter ett nytt stopp läggs sist i kön, så resten går runt den.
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

    /// Så många bilder väntar på att hämtas, färdiga eller inte.
    pub(crate) fn waiting(&self) -> usize {
        self.queue.len()
    }

    pub fn stats(&self) -> Stats {
        self.stats.clone()
    }

    /// OBU:erna i `data`, en i taget.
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
                    // Resten går inte att dela upp. Var det en bild som klipptes
                    // av vet ingen längre vad referensplatserna ska innehålla.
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

    /// Bilder har gått förlorade: inget går att bygga på förrän nästa nyckelbild.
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
                // Huvudet gick att läsa men inte rutorna: bilden lagas.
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

    /// Slutet på en temporal unit: en bild som inte blev hel lagas, och med
    /// lager visas den högsta som kom.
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

    /// Bilden som togs emot går till avkodning. `complete` är falskt när
    /// rutor saknas.
    fn submit(&mut self, complete: bool) {
        let Some(pending) = self.pending.take() else { return };
        if !complete {
            let hdr = &pending.hdr;
            self.stats.damaged += 1;
            if !self.parser.end_frame(hdr) {
                // Tolken räknar redan bilden som förlorad.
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

    /// Platserna som en bild skulle ha skrivit till har ingen bild längre.
    fn forget(&mut self, refresh_frame_flags: u8) {
        for (index, slot) in self.slots.iter_mut().enumerate() {
            if refresh_frame_flags >> index & 1 != 0 {
                *slot = None;
            }
        }
    }

    /// Ser till att `need` byte till ryms, om det så är genom att vänta in
    /// bilder som är på gång.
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
        // Finns det färdiga bilder att hämta försöker den igen efter det.
        self.budget.refused += u64::from(done.is_err() && !self.ready());
        done
    }

    fn start<P: Depth>(&mut self, pending: &mut Pending) -> Result<AnyDecoded, &'static str> {
        let hdr = &pending.hdr;
        let width = hdr.upscaled_width.max(hdr.frame_width);
        if hdr.frame_width == 0 || hdr.frame_height == 0 || width.saturating_mul(hdr.frame_height) > self.settings.max_pixels {
            return Err("bilden är större än avkodaren tar emot");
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

    /// 7.21 för bildpunkterna: bilden på en plats visas, och är den en
    /// nyckelbild börjar allt om från den.
    fn show_existing(&mut self, hdr: &Arc<FrameHeader>, pts: Option<u64>) {
        let Some(source) = self.slots.get(hdr.frame_to_show_map_idx).cloned().flatten() else {
            self.stats.error = Some("bilden som ska visas finns inte");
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
        // Några få byte räcker för att visa en bild en gång till, och kornet
        // tar varje gång en hel bild.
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

    /// 7.18: bilden ställs i kön av bilder att visa.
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
        // Med rumsliga lager visas bara det högsta i varje tidpunkt (7.18.1).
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
