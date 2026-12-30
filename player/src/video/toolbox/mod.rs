//! Decoding with Apple's VideoToolbox. It parses the stream itself and keeps
//! its own references, so it gets the pictures as they were in the stream. Everything
//! except the system calls themselves is behind `System`, and can be tested
//! on other computers.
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

/// The picture, and whether it is whole. Comes in the order the pictures were submitted, from
/// any thread.
pub type Answer = Box<dyn FnOnce(Result<(Pixels, bool), Fault>) + Send>;

/// The picture's shape, as it is to be requested from the hardware.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Shape {
    pub coded: (usize, usize),
    /// x, y, width and height.
    pub visible: (usize, usize, usize, usize),
    /// Only 4:2:0 and 4:2:2.
    pub sampling: Sampling,
    pub depth: u8,
    pub full: bool,
}

/// The answer for a picture, with the number it was given.
pub type Heard<B> = Arc<dyn Fn(usize, Result<B, i32>) + Send + Sync>;

/// What is needed from the system. The errors are the system's own numbers.
pub trait System: Send {
    type Buffer: Buffer;
    /// What the stream contains, from its parameters.
    type Description: Send;
    /// A running decoder. Once it is dropped, all answers have arrived.
    type Session: Send;
    /// In VP9 and AV1 they are the contents of `vpcC` or `av1C`, and the size is in `shape`.
    fn describe(&self, codec: Codec, shape: &Shape, sets: &[&[u8]]) -> Result<Self::Description, i32>;
    /// `card`: only hardware will do, not the system's software.
    fn open(&self, description: &Self::Description, shape: &Shape, card: bool, heard: Heard<Self::Buffer>) -> Result<Self::Session, i32>;
    /// Can it continue with the new description?
    fn accepts(&self, session: &Self::Session, description: &Self::Description) -> bool;
    /// `sample` is the picture's NAL units, each preceded by a four-byte length, or the whole picture
    /// in VP9 and AV1. After an error here no answer comes.
    fn decode(&self, session: &Self::Session, description: &Self::Description, sample: &[u8], number: usize) -> Result<(), i32>;
}

/// Broken picture or missing reference: the stream's fault, not the hardware's.
const BAD_DATA: i32 = -12909;
const NO_REFERENCE: i32 = -17694;
/// Our own number for a picture the hardware skipped.
pub const DROPPED: i32 = 1;

/// What an error means. None for errors that concern only one picture.
fn judge(code: i32) -> Option<Fault> {
    match code {
        BAD_DATA | NO_REFERENCE | DROPPED => None,
        // No decoder, wrong format, not allowed, cannot be switched to.
        -12906 | -12910 | -12210 | -12916 => Some(Fault::Never(format!("VideoToolbox can't handle the stream ({code})"))),
        // For example -12903 when an app on iOS is put in the background.
        _ => Some(Fault::Gone(format!("VideoToolbox stopped working ({code})"))),
    }
}

/// What a picture brings with it.
struct Job<'a> {
    shape: Shape,
    /// The parameters the picture itself uses, and all that may come later.
    used: Vec<&'a Raw>,
    known: Vec<&'a Raw>,
    sample: Vec<u8>,
    id: u32,
    /// The place in the display order.
    poc: i32,
    /// The pictures that must remain in memory.
    refs: Vec<Option<u32>>,
    start: Start,
    /// The stream may have fields.
    fields: bool,
    /// The picture is not to be shown now, only referenced by others or requested by the stream later.
    hidden: bool,
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Start {
    No,
    /// The picture itself needs nothing before it, but others may.
    Open,
    /// Everything starts over.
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
    /// Pictures the decoder has been given and may still have.
    given: HashSet<u32>,
    /// The decoder has missed something since its last start.
    hurt: bool,
    /// The starting picture of the latest decoder that began midway. Pictures
    /// shown before it lack what they refer to, but no later one refers to them.
    since: Option<i32>,
    /// The number of the same starting picture. H.264 keeps older pictures in its memory, but
    /// no picture after the start needs them.
    begun: u32,
    /// The sequence header in AV1, as it was in the stream.
    sequence: Option<Vec<u8>>,
}

impl<S: System> Engine<S> {
    pub fn new(system: S, codec: Codec, card: bool) -> Self {
        Self { system, codec, card, current: None, line: Arc::default(), given: HashSet::new(), hurt: false, since: None, begun: 0, sequence: None }
    }

    /// The pictures from now on may be drawn without passing through the computer's memory.
    fn set_direct(&self, on: bool) {
        self.line.set_direct(on);
    }

    /// A frame, or both fields of a picture. After an error no answer comes.
    pub fn h264(&mut self, fields: &[&h264::Picture], answer: Answer) -> Result<(), Fault> {
        let first = fields[0];
        let sps = &first.sps;
        let full = sps.vui.as_ref().is_some_and(|v| v.video_signal_type_present && v.full_range);
        let shape = shape(sps.coded_size(), sps.visible(), sps.chroma_array_type(), (sps.bit_depth_luma, sps.bit_depth_chroma), full)?;
        if first.pps.slice_groups.is_some() {
            return Err(Fault::Never("slice groups are decoded in software".into()));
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
        // The second field can refer to the first.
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
        let Some(vps) = &picture.vps else { return Err(Fault::Gone("the stream has no VPS yet".into())) };
        let start = match picture {
            p if p.idr => Start::Clean,
            p if p.irap || p.recovery_point.is_some() => Start::Open,
            _ => Start::No,
        };
        // A CRA picture that begins a new sequence, which does not show on it.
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
        // The hardware must not even see such a picture: after the error it refuses everything up
        // to the next starting point (seen on an M1 Pro). In HEVC it shows whether the picture
        // can do without what is missing.
        let skip = leading && (self.codec == Codec::H264 || job.refs.iter().any(|id| id.is_none_or(|id| !self.given.contains(&id))));
        self.hurt |= self.line.take_hurt() || (lost && !leading);
        self.hurt &= job.start != Start::Clean;
        // After damage a new decoder is started, because the old one does not know that
        // what is missing is no longer needed.
        let fresh = self.hurt && job.start == Start::Open;
        let begins = fresh || self.current.is_none();
        self.prepare(&job, fresh)?;
        self.hurt &= !fresh;
        if job.start != Start::No {
            self.since = (begins && job.start == Start::Open).then_some(job.poc);
        }
        if begins {
            // The old decoder's last answers came when it was closed.
            self.line.take_hurt();
            self.begun = job.id;
        }
        self.given.retain(|&id| !fresh && job.refs.contains(&Some(id)));
        self.given.insert(job.id);
        let Some(current) = &self.current else { return Err(Fault::Gone("no decoder".into())) };
        let number = self.line.push(answer, job.shape, job.start != Start::No, leading, job.hidden);
        if skip {
            self.line.heard::<S::Buffer>(number, Err(DROPPED));
        } else if let Err(code) = self.system.decode(&current.session, &current.description, &job.sample, number) {
            self.line.heard::<S::Buffer>(number, Err(code));
        }
        Ok(())
    }

    /// Makes sure the decoder can receive the picture.
    fn prepare(&mut self, job: &Job, fresh: bool) -> Result<(), Fault> {
        let current = self.current.as_ref().filter(|c| c.shape == job.shape && !fresh);
        let has = |set: &&Raw| current.is_some_and(|c| c.listed.iter().any(|l| l.0 == set.0));
        // Parameters the picture does not use have to wait for a clean start.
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
                // A new decoder would lack all references.
                return Err(Fault::Gone("VideoToolbox can't change parameters midway".into()));
            }
        }
        // The old one must have answered everything before the new one is opened.
        self.current = None;
        let line = self.line.clone();
        let heard: Heard<S::Buffer> = Arc::new(move |number, result| line.heard(number, result));
        let session = self
            .system
            .open(&description, &job.shape, self.card, heard)
            .map_err(|code| match judge(code) {
                // An M1 Pro answers -12911, which otherwise means that it has crashed.
                _ if job.fields => Fault::Never(format!("the chip does not take fields ({code})")),
                fault => fault.unwrap_or_else(|| Fault::Gone(format!("VideoToolbox does not start ({code})"))),
            })?;
        self.current = Some(Current { session, description, shape: job.shape, listed });
        Ok(())
    }

    /// With all known parameters, or only those the picture uses if any of
    /// the others is broken.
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
        Err(Fault::Never(format!("VideoToolbox does not understand the stream's parameters ({code})")))
    }
}

fn shape(coded: (u32, u32), visible: (u32, u32, u32, u32), sampling: u8, depth: (u8, u8), full: bool) -> Result<Shape, Fault> {
    let sampling = match sampling {
        1 => Sampling::C420,
        2 => Sampling::C422,
        _ => return Err(Fault::Never("the color format is decoded in software".into())),
    };
    if depth.0 != depth.1 || !matches!(depth.0, 8 | 10) {
        return Err(Fault::Never("the bit depth is decoded in software".into()));
    }
    let [x, y, width, height] = [visible.0, visible.1, visible.2, visible.3].map(|v| v as usize);
    Ok(Shape { coded: (coded.0 as usize, coded.1 as usize), visible: (x, y, width, height), sampling, depth: depth.0, full })
}

/// The NAL units as they are laid out in an MP4 file.
fn sample<'a>(nals: impl Iterator<Item = &'a [u8]>) -> Vec<u8> {
    let mut out = Vec::new();
    for nal in nals {
        out.extend((nal.len() as u32).to_be_bytes());
        out.extend(nal);
    }
    out
}
