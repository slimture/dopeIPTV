//! Avkodning med Apples VideoToolbox. Den tolkar strömmen själv och håller i
//! sina egna referenser, så den får bilderna så som de låg i strömmen. Allt
//! utom själva anropen till systemet ligger bakom `System`, och går att prova
//! på andra datorer.
mod card;
mod line;
mod surface;
#[cfg(target_vendor = "apple")]
pub mod system;
#[cfg(test)]
mod tests;
mod whole;

use crate::video::{Pixels, Raw, Sampling, h264, hevc};
use line::Line;
use std::collections::HashSet;
use std::sync::Arc;
pub use super::card::{Codec, Fault};
pub use card::Card;
#[cfg(target_vendor = "apple")]
pub use card::version;
pub use surface::{Buffer, Surface};

/// Bilden, och om den är hel. Kommer i den ordning bilderna lämnades in, från
/// vilken tråd som helst.
pub type Answer = Box<dyn FnOnce(Result<(Pixels, bool), Fault>) + Send>;

/// Bildens form, som den ska begäras av kretsen.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Shape {
    pub coded: (usize, usize),
    /// x, y, bredd och höjd.
    pub visible: (usize, usize, usize, usize),
    /// Bara 4:2:0 och 4:2:2.
    pub sampling: Sampling,
    pub depth: u8,
    pub full: bool,
}

/// Svaret på en bild, med numret den fick.
pub type Heard<B> = Arc<dyn Fn(usize, Result<B, i32>) + Send + Sync>;

/// Det som behövs av systemet. Felen är systemets egna nummer.
pub trait System: Send {
    type Buffer: Buffer;
    /// Vad strömmen innehåller, ur dess parametrar.
    type Description: Send;
    /// En igångsatt avkodare. När den är släppt har alla svar kommit.
    type Session: Send;
    /// I VP9 och AV1 är de innehållet i `vpcC` eller `av1C`, och storleken står i `shape`.
    fn describe(&self, codec: Codec, shape: &Shape, sets: &[&[u8]]) -> Result<Self::Description, i32>;
    /// `card`: bara en krets duger, inte systemets programvara.
    fn open(&self, description: &Self::Description, shape: &Shape, card: bool, heard: Heard<Self::Buffer>) -> Result<Self::Session, i32>;
    /// Kan den fortsätta med den nya beskrivningen?
    fn accepts(&self, session: &Self::Session, description: &Self::Description) -> bool;
    /// `sample` är bildens NAL-enheter, med fyra byte längd före varje, eller hela bilden i VP9
    /// och AV1. Efter ett fel här kommer inget svar.
    fn decode(&self, session: &Self::Session, description: &Self::Description, sample: &[u8], number: usize) -> Result<(), i32>;
}

/// Trasig bild eller saknad referens: strömmens fel, inte kretsens.
const BAD_DATA: i32 = -12909;
const NO_REFERENCE: i32 = -17694;
/// Vårt eget nummer för en bild som kretsen hoppade över.
pub const DROPPED: i32 = 1;

/// Vad ett fel betyder. Inget för fel som bara gäller en bild.
fn judge(code: i32) -> Option<Fault> {
    match code {
        BAD_DATA | NO_REFERENCE | DROPPED => None,
        // Ingen avkodare, fel format, får inte användas, går inte att byta till.
        -12906 | -12910 | -12210 | -12916 => Some(Fault::Never(format!("VideoToolbox klarar inte strömmen ({code})"))),
        // Till exempel -12903 när en app i iOS läggs undan.
        _ => Some(Fault::Gone(format!("VideoToolbox slutade fungera ({code})"))),
    }
}

/// Det en bild har med sig.
struct Job<'a> {
    shape: Shape,
    /// Parametrarna som bilden själv använder, och alla som kan komma sedan.
    used: Vec<&'a Raw>,
    known: Vec<&'a Raw>,
    sample: Vec<u8>,
    id: u32,
    /// Platsen i visningsordningen.
    poc: i32,
    /// Bilderna som ska finnas kvar i minnet.
    refs: Vec<Option<u32>>,
    start: Start,
    /// Strömmen får ha halvbilder.
    fields: bool,
    /// Bilden ska inte visas nu, bara andra bygga på den eller strömmen be om den senare.
    hidden: bool,
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Start {
    No,
    /// Bilden behöver själv inget före sig, men andra kan göra det.
    Open,
    /// Allt börjar om.
    Clean,
}

struct Current<S: System> {
    session: S::Session,
    description: S::Description,
    shape: Shape,
    listed: Vec<Raw>,
}

pub struct Engine<S: System> {
    system: S,
    codec: Codec,
    card: bool,
    current: Option<Current<S>>,
    line: Arc<Line>,
    /// Bilder som avkodaren har fått och kan ha kvar.
    given: HashSet<u32>,
    /// Avkodaren har missat något sedan sin senaste start.
    hurt: bool,
    /// Startbilden för den senaste avkodaren som började mitt i. Bilder som
    /// visas före den saknar det de pekar på, men ingen senare pekar på dem.
    since: Option<i32>,
    /// Samma startbilds nummer. H.264 har kvar äldre bilder i sitt minne, men
    /// ingen bild efter starten behöver dem.
    begun: u32,
    /// Sekvenshuvudet i AV1, så som det låg i strömmen.
    sequence: Option<Vec<u8>>,
}

impl<S: System> Engine<S> {
    pub fn new(system: S, codec: Codec, card: bool) -> Self {
        Self { system, codec, card, current: None, line: Arc::default(), given: HashSet::new(), hurt: false, since: None, begun: 0, sequence: None }
    }

    /// Bilderna från och med nu får ritas utan att gå genom datorns minne.
    fn set_direct(&self, on: bool) {
        self.line.set_direct(on);
    }

    /// En helbild, eller båda fälten i en bild. Efter ett fel kommer inget svar.
    pub fn h264(&mut self, fields: &[&h264::Picture], answer: Answer) -> Result<(), Fault> {
        let first = fields[0];
        let sps = &first.sps;
        let full = sps.vui.as_ref().is_some_and(|v| v.video_signal_type_present && v.full_range);
        let shape = shape(sps.coded_size(), sps.visible(), sps.chroma_array_type(), (sps.bit_depth_luma, sps.bit_depth_chroma), full)?;
        if first.pps.slice_groups.is_some() {
            return Err(Fault::Never("skivgrupper avkodas i programvaran".into()));
        }
        let start = match first {
            p if p.idr => Start::Clean,
            p if p.recovery_point.is_some() || p.kind == h264::Kind::I => Start::Open,
            _ => Start::No,
        };
        self.hurt |= fields.iter().any(|f| f.gap > 0) && !sps.gaps_in_frame_num_value_allowed;
        let own = |f: &h264::Picture| match f.structure {
            h264::Structure::Top => f.poc[0],
            h264::Structure::Bottom => f.poc[1],
            h264::Structure::Frame => f.poc[0].min(f.poc[1]),
        };
        let poc = fields.iter().copied().map(own).min().unwrap_or(0);
        // Det andra fältet kan peka på det första.
        let refs = fields.iter().flat_map(|f| &f.refs).filter(|r| !r.non_existing && r.id != first.id).map(|r| Some(r.id)).collect();
        let mut used = vec![&sps.raw];
        used.extend(fields.iter().map(|f| &f.pps.raw));
        let known = std::iter::once(&sps.raw).chain(first.known.iter()).collect();
        let nals = fields.iter().flat_map(|f| f.slices.iter().map(|s| &f.data[s.nal.clone()]));
        self.submit(Job { shape, used, known, sample: sample(nals), id: first.id, poc, refs, start, fields: !sps.frame_mbs_only, hidden: false }, answer)
    }

    pub fn hevc(&mut self, picture: &hevc::Picture, answer: Answer) -> Result<(), Fault> {
        let sps = &picture.sps;
        let full = sps.vui.as_ref().is_some_and(|v| v.video_signal_type_present && v.full_range);
        let shape = shape((sps.width, sps.height), sps.visible(), sps.chroma_array_type(), (sps.bit_depth_luma, sps.bit_depth_chroma), full)?;
        let Some(vps) = &picture.vps else { return Err(Fault::Gone("strömmen har ingen VPS än".into())) };
        let start = match picture {
            p if p.idr => Start::Clean,
            p if p.irap || p.recovery_point.is_some() => Start::Open,
            _ => Start::No,
        };
        // En CRA-bild som börjar en ny sekvens, vilket inte syns på den.
        self.hurt |= picture.no_rasl_output && !picture.idr;
        let refs = picture.refs.iter().map(|r| r.id).collect();
        let used = vec![&vps.raw, &sps.raw, &picture.pps.raw];
        let known = [&vps.raw, &sps.raw].into_iter().chain(picture.known.iter()).collect();
        let nals = picture.slices.iter().map(|s| &picture.data[s.nal.clone()]);
        self.submit(Job { shape, used, known, sample: sample(nals), id: picture.id, poc: picture.poc, refs, start, fields: false, hidden: false }, answer)
    }

    fn submit(&mut self, job: Job, answer: Answer) -> Result<(), Fault> {
        if let Some(fault) = self.line.fault() {
            return Err(fault);
        }
        let lost = job.refs.iter().any(|id| id.is_none_or(|id| id >= self.begun && !self.given.contains(&id)));
        let leading = job.start == Start::No && self.since.is_some_and(|start| job.poc < start);
        // En sådan bild får kretsen inte ens se: efter felet nekar den allt fram
        // till nästa startpunkt (sett på en M1 Pro). I HEVC syns det om bilden
        // klarar sig utan det som fattas.
        let skip = leading && (self.codec == Codec::H264 || job.refs.iter().any(|id| id.is_none_or(|id| !self.given.contains(&id))));
        self.hurt |= self.line.take_hurt() || (lost && !leading);
        self.hurt &= job.start != Start::Clean;
        // Efter en skada börjar en ny avkodare, för den gamla vet inte att det
        // som fattas inte behövs längre.
        let fresh = self.hurt && job.start == Start::Open;
        let begins = fresh || self.current.is_none();
        self.prepare(&job, fresh)?;
        self.hurt &= !fresh;
        if job.start != Start::No {
            self.since = (begins && job.start == Start::Open).then_some(job.poc);
        }
        if begins {
            // Den gamla avkodarens sista svar kom när den stängdes.
            self.line.take_hurt();
            self.begun = job.id;
        }
        self.given.retain(|&id| !fresh && job.refs.contains(&Some(id)));
        self.given.insert(job.id);
        let Some(current) = &self.current else { return Err(Fault::Gone("ingen avkodare".into())) };
        let number = self.line.push(answer, job.shape, job.start != Start::No, leading, job.hidden);
        if skip {
            self.line.heard::<S::Buffer>(number, Err(DROPPED));
        } else if let Err(code) = self.system.decode(&current.session, &current.description, &job.sample, number) {
            self.line.heard::<S::Buffer>(number, Err(code));
        }
        Ok(())
    }

    /// Ser till att avkodaren kan ta emot bilden.
    fn prepare(&mut self, job: &Job, fresh: bool) -> Result<(), Fault> {
        let current = self.current.as_ref().filter(|c| c.shape == job.shape && !fresh);
        let has = |set: &&Raw| current.is_some_and(|c| c.listed.iter().any(|l| l.0 == set.0));
        // Parametrar som bilden inte använder får vänta till en ren start.
        if job.used.iter().all(has) && (job.start != Start::Clean || job.known.iter().all(has)) {
            return Ok(());
        }
        let (description, listed) = self.describe(job)?;
        if let Some(current) = &mut self.current
            && !fresh
        {
            if current.shape == job.shape && self.system.accepts(&current.session, &description) {
                (current.description, current.listed) = (description, listed);
                return Ok(());
            }
            if job.start == Start::No {
                // En ny avkodare skulle sakna alla referenser.
                return Err(Fault::Gone("VideoToolbox kan inte byta parametrar mitt i".into()));
            }
        }
        // Den gamla ska ha svarat på allt innan den nya öppnas.
        self.current = None;
        let line = self.line.clone();
        let heard: Heard<S::Buffer> = Arc::new(move |number, result| line.heard(number, result));
        let session = self
            .system
            .open(&description, &job.shape, self.card, heard)
            .map_err(|code| match judge(code) {
                // En M1 Pro svarar -12911, som annars betyder att den kraschat.
                _ if job.fields => Fault::Never(format!("kretsen tar inte halvbilder ({code})")),
                fault => fault.unwrap_or_else(|| Fault::Gone(format!("VideoToolbox startar inte ({code})"))),
            })?;
        self.current = Some(Current { session, description, shape: job.shape, listed });
        Ok(())
    }

    /// Med alla kända parametrar, eller bara de som bilden använder om någon av
    /// de andra är trasig.
    fn describe(&self, job: &Job) -> Result<(S::Description, Vec<Raw>), Fault> {
        let mut code = 0;
        for sets in [&job.known, &job.used] {
            let mut listed: Vec<Raw> = Vec::new();
            for &set in sets.iter().chain(&job.used) {
                if !listed.iter().any(|l| l.0 == set.0) {
                    listed.push(set.clone());
                }
            }
            match self.system.describe(self.codec, &job.shape, &listed.iter().map(|l| &l.0[..]).collect::<Vec<_>>()) {
                Ok(description) => return Ok((description, listed)),
                Err(error) => code = error,
            }
        }
        Err(Fault::Never(format!("VideoToolbox förstår inte strömmens parametrar ({code})")))
    }
}

fn shape(coded: (u32, u32), visible: (u32, u32, u32, u32), sampling: u8, depth: (u8, u8), full: bool) -> Result<Shape, Fault> {
    let sampling = match sampling {
        1 => Sampling::C420,
        2 => Sampling::C422,
        _ => return Err(Fault::Never("färgformatet avkodas i programvaran".into())),
    };
    if depth.0 != depth.1 || !matches!(depth.0, 8 | 10) {
        return Err(Fault::Never("antalet bitar avkodas i programvaran".into()));
    }
    let [x, y, width, height] = [visible.0, visible.1, visible.2, visible.3].map(|v| v as usize);
    Ok(Shape { coded: (coded.0 as usize, coded.1 as usize), visible: (x, y, width, height), sampling, depth: depth.0, full })
}

/// NAL-enheterna så som de ligger i en MP4-fil.
fn sample<'a>(nals: impl Iterator<Item = &'a [u8]>) -> Vec<u8> {
    let mut out = Vec::new();
    for nal in nals {
        out.extend((nal.len() as u32).to_be_bytes());
        out.extend(nal);
    }
    out
}
