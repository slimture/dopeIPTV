//! Decoding on the GPU, through Vulkan Video. See docs/grafikkort.md.
//!
//! The stream parsing and the order in which the pictures are shown are the same as for
//! software; only the contents of the pictures come from the GPU. Everything that
//! the GPU cannot handle gives an error here, and then software takes over.
//!
//! Tested on a real GPU (RTX 4070 SUPER), and against our fake driver in
//! tests/gpu and Khronos' validation layer. AMD and Intel are untested.
mod describe;
mod device;
mod leave;
pub(super) mod params;
mod session;
mod share;
#[doc(hidden)]
pub mod vk;

use std::sync::Arc;

#[doc(hidden)]
pub use describe::describe_from;
pub use describe::describe;
pub use device::Device;
pub(crate) use share::{Image, Surface, Viewer, refuse};
#[cfg(not(target_vendor = "apple"))]
pub(crate) use share::{OWN, most};
#[doc(hidden)]
pub use share::{Key, reachable};

use self::device::Res;
use self::session::{Job, Needs, Reference, Session, Std};
use self::vk::*;
use super::card::{Engine, Fault, Reply};
use super::{av1, h264, hevc, vp9};

/// The parameters on the GPU for an SPS and a PPS. They are kept, so that
/// the addresses cannot become somebody else's.
struct Parameters<S, P> {
    sps: Arc<S>,
    pps: Arc<P>,
    handle: VkVideoSessionParametersKHR,
}

/// Those that already exist, or new ones from `make`.
fn parameters<S, P>(
    list: &mut Vec<Parameters<S, P>>,
    session: &mut Session,
    sps: &Arc<S>,
    pps: &Arc<P>,
    make: impl FnOnce() -> Res<params::Chain>,
) -> Res<VkVideoSessionParametersKHR> {
    list.retain(|p| session.knows(p.handle));
    if let Some(found) = list.iter().find(|p| Arc::ptr_eq(&p.sps, sps) && Arc::ptr_eq(&p.pps, pps)) {
        return Ok(found.handle);
    }
    let handle = session.parameters(make()?)?;
    list.push(Parameters { sps: sps.clone(), pps: pps.clone(), handle });
    Ok(handle)
}

fn gone(why: &str) -> Fault {
    Fault::Gone(why.into())
}

/// The sum of the flags that apply.
fn flags<const N: usize>(list: [(bool, u32); N]) -> u32 {
    list.iter().filter(|f| f.0).map(|f| f.1).sum()
}

pub(super) const INTERLACED: &str = "it is interlaced";

/// The GPU, the way a decoder uses it.
pub struct Card {
    device: Arc<Device>,
    /// The pictures are to stay on the GPU when possible.
    direct: bool,
    session: Option<Session>,
    h264: Vec<Parameters<h264::Sps, h264::Pps>>,
    hevc: Vec<Parameters<hevc::Sps, hevc::Pps>>,
    /// In AV1 they are just a sequence header.
    av1: Vec<Parameters<av1::header::SequenceHeader, av1::header::SequenceHeader>>,
}

pub fn identity() -> Option<(String, String)> {
    let card = Device::first().ok()?;
    Some((format!("{} (Vulkan)", card.name), card.driver.clone()))
}

impl Engine for Card {
    fn show_direct(&mut self) {
        self.direct = true;
    }

    fn path(&self) -> Option<String> {
        let session = self.session.as_ref().filter(|_| self.direct)?;
        Some(session.copies.map_or("the picture is shown straight from the GPU".into(), |why| format!("the picture goes through the computer's memory: {why}")))
    }

    fn waiting(&self) -> usize {
        if self.direct { 8 } else { super::card::WAITING }
    }

    fn name(&self) -> String {
        format!("{} (Vulkan)", self.device.card.name)
    }

    fn driver(&self) -> String {
        self.device.card.driver.clone()
    }

    fn h264(&mut self, fields: &[&h264::Picture], reply: Reply) -> Result<(), Fault> {
        fields.iter().try_for_each(|field| self.h264_picture(field))?;
        // Fields are interleaved in system memory, so they have to go there anyway.
        let sps = &fields[0].sps;
        self.fetch(if sps.frame_mbs_only { Ok(sps.visible()) } else { Err(INTERLACED) }, reply)
    }

    fn hevc(&mut self, picture: &hevc::Picture, reply: Reply) -> Result<(), Fault> {
        self.hevc_picture(picture)?;
        let sps = &picture.sps;
        let interlaced = sps.vui.as_ref().is_some_and(|vui| vui.field_seq) || sps.ptl.interlaced_source && !sps.ptl.progressive_source;
        self.fetch(if interlaced { Err(INTERLACED) } else { Ok(sps.visible()) }, reply)
    }

    fn vp9(&mut self, picture: &vp9::Coded, reply: Reply) -> Result<(), Fault> {
        self.vp9_picture(picture)?;
        let format = &picture.header.format;
        self.fetch(Ok((0, 0, format.width as u32, format.height as u32)), reply)
    }

    fn av1(&mut self, picture: &av1::Coded, reply: Reply) -> Result<(), Fault> {
        self.av1_picture(picture)?;
        let h = &picture.header;
        self.fetch(Ok((0, 0, h.upscaled_width as u32, h.frame_height as u32)), reply)
    }
}

impl Card {
    pub fn new(device: Arc<Device>) -> Self {
        Self { device, direct: false, session: None, h264: Vec::new(), hevc: Vec::new(), av1: Vec::new() }
    }

    /// Fetches the picture that was decoded last.
    fn fetch(&mut self, visible: Result<(u32, u32, u32, u32), &'static str>, reply: Reply) -> Res<()> {
        let visible = if self.direct { visible } else { Err("it is set that way") };
        self.session.as_mut().ok_or("no session")?.fetch(visible, reply)
    }

    fn prepare(&mut self, needs: Needs) -> Res<&mut Session> {
        if self.session.as_ref().is_none_or(|session| session.needs != needs) {
            // The old one gives back what it has when the GPU is done with it.
            self.session = None;
            self.h264.clear();
            self.hevc.clear();
            self.av1.clear();
            self.session = Some(Session::new(&self.device, needs)?);
        }
        self.session.as_mut().ok_or("no session".into())
    }

    fn h264_picture(&mut self, picture: &h264::Picture) -> Res<()> {
        use h264::{Kind, Mark, Structure};
        let (sps, pps) = (&picture.sps, &picture.pps);
        let (width, height) = (sps.mb_width() * 16, sps.mb_height() * 16);
        let refs = u32::from(sps.max_num_ref_frames.max(1));
        let needs = Needs { profile: params::h264_profile(sps)?, width, height, refs, level: params::h264_level(sps.level_idc)? };
        self.prepare(needs)?;
        let session = self.session.as_mut().ok_or("no session")?;
        session.keep(|id| id == picture.id || picture.refs.iter().any(|r| r.id == id));
        let refs = super::card::lists::listed(picture, |id| session.slot(id).is_some())?;
        use StdVideoDecodeH264ReferenceInfoFlags as R;
        let mut listed = Vec::new();
        for r in &refs {
            let marked = r.fields.map(|f| f.mark != Mark::Unused);
            let fields = session.fields(r.id);
            if !fields && marked != [true; 2] {
                return Err("a single field of a frame as a reference".into());
            }
            let long = r.fields.iter().any(|f| f.mark == Mark::Long);
            let flags = flags([
                (fields && marked[0], R::top_field_flag),
                (fields && marked[1], R::bottom_field_flag),
                (long, R::used_for_long_term_reference),
            ]);
            let number = if long { r.long_term_frame_idx } else { r.frame_num };
            let info = StdVideoDecodeH264ReferenceInfo {
                flags: StdVideoDecodeH264ReferenceInfoFlags(flags),
                FrameNum: number as u16,
                PicOrderCnt: r.fields.map(|f| f.poc),
                ..Default::default()
            };
            listed.push(Reference { id: r.id, h264: info, ..Default::default() });
        }
        use StdVideoDecodeH264PictureInfoFlags as P;
        let field = picture.structure != Structure::Frame;
        let reference = picture.nal_ref_idc != 0;
        let std = StdVideoDecodeH264PictureInfo {
            flags: StdVideoDecodeH264PictureInfoFlags(flags([
                (field, P::field_pic_flag),
                (picture.kind == Kind::I, P::is_intra),
                (picture.idr, P::IdrPicFlag),
                (picture.structure == Structure::Bottom, P::bottom_field_flag),
                (reference, P::is_reference),
                (picture.second_field, P::complementary_field_pair),
            ])),
            seq_parameter_set_id: sps.id,
            pic_parameter_set_id: pps.id,
            frame_num: picture.frame_num as u16,
            idr_pic_id: picture.slices[0].header.idr_pic_id as u16,
            PicOrderCnt: picture.poc,
            ..Default::default()
        };
        let own = StdVideoDecodeH264ReferenceInfo {
            flags: StdVideoDecodeH264ReferenceInfoFlags(flags([
                (picture.structure == Structure::Top, R::top_field_flag),
                (picture.structure == Structure::Bottom, R::bottom_field_flag),
            ])),
            FrameNum: picture.frame_num as u16,
            PicOrderCnt: picture.poc,
            ..Default::default()
        };
        let parameters = parameters(&mut self.h264, session, sps, pps, || params::h264_parameters(sps, pps))?;
        session.decode(&Job {
            own: Reference { id: picture.id, h264: own, ..Default::default() },
            refs: listed,
            second: picture.second_field,
            field,
            reference,
            std: Std::H264(std),
            data: &picture.data,
            offsets: picture.slices.iter().map(|s| s.nal.start as u32 - 3).collect(),
            sizes: Vec::new(),
            grain: false,
            parameters,
        })
    }

    fn hevc_picture(&mut self, picture: &hevc::Picture) -> Res<()> {
        let (sps, pps) = (&picture.sps, &picture.pps);
        if pps.range != Default::default() {
            return Err("HEVC with extensions".into());
        }
        let refs = sps.ordering.last().map_or(16, |o| u32::from(o.0)).saturating_sub(1).max(1);
        let needs = Needs { profile: params::hevc_profile(sps)?, width: sps.width, height: sps.height, refs, level: params::hevc_level(sps.ptl.level_idc)? };
        self.prepare(needs)?;
        let session = self.session.as_mut().ok_or("no session")?;
        session.keep(|id| picture.refs.iter().any(|r| r.id == Some(id)));
        let mut listed = Vec::new();
        let mut sets = [[0xffu8; 8]; 3];
        for (set, indices) in sets.iter_mut().zip([&picture.st_curr_before, &picture.st_curr_after, &picture.lt_curr]) {
            if indices.len() > set.len() {
                return Err("too many references".into());
            }
            for (place, &index) in set.iter_mut().zip(indices) {
                let r = &picture.refs[usize::from(index)];
                let Some((id, slot)) = r.id.and_then(|id| Some((id, session.slot(id)?))) else {
                    return Err(gone("a reference is not on the GPU"));
                };
                *place = slot as u8;
                let long = flags([(r.long_term, StdVideoDecodeH265ReferenceInfoFlags::used_for_long_term_reference)]);
                let info = StdVideoDecodeH265ReferenceInfo { flags: StdVideoDecodeH265ReferenceInfoFlags(long), PicOrderCntVal: r.poc };
                listed.push(Reference { id, hevc: info, ..Default::default() });
            }
        }
        use StdVideoDecodeH265PictureInfoFlags as P;
        let header = &picture.slices[0].header;
        let own_set = header.short_term_rps.as_ref().filter(|_| !header.short_term_ref_pic_set_sps);
        let std = StdVideoDecodeH265PictureInfo {
            flags: StdVideoDecodeH265PictureInfoFlags(flags([
                (picture.irap, P::IrapPicFlag),
                (picture.idr, P::IdrPicFlag),
                // Only later does the stream say which ones did not become references.
                (true, P::IsReference),
                (header.short_term_ref_pic_set_sps, P::short_term_ref_pic_set_sps_flag),
            ])),
            sps_video_parameter_set_id: sps.vps_id,
            pps_seq_parameter_set_id: sps.id,
            pps_pic_parameter_set_id: pps.id,
            // Needed to read past the set in the slice header.
            NumDeltaPocsOfRefRpsIdx: own_set.map_or(0, |set| set.source_delta_pocs),
            PicOrderCntVal: picture.poc,
            NumBitsForSTRefPicSetInSlice: own_set.map_or(0, |_| header.short_term_ref_pic_set_bits as u16),
            RefPicSetStCurrBefore: sets[0],
            RefPicSetStCurrAfter: sets[1],
            RefPicSetLtCurr: sets[2],
            ..Default::default()
        };
        let vps = picture.vps.as_deref();
        let parameters = parameters(&mut self.hevc, session, sps, pps, || params::hevc_parameters(vps, sps, pps))?;
        let own = StdVideoDecodeH265ReferenceInfo { PicOrderCntVal: picture.poc, ..Default::default() };
        session.decode(&Job {
            own: Reference { id: picture.id, hevc: own, ..Default::default() },
            refs: listed,
            second: false,
            field: false,
            reference: true,
            std: Std::Hevc(std),
            data: &picture.data,
            offsets: picture.slices.iter().map(|s| s.nal.start as u32 - 3).collect(),
            sizes: Vec::new(),
            grain: false,
            parameters,
        })
    }

    fn vp9_picture(&mut self, picture: &vp9::Coded) -> Res<()> {
        let h = &picture.header;
        let (width, height) = (h.format.width as u32, h.format.height as u32);
        // The level is not in the stream, so only the dimensions are compared with the GPU's.
        self.prepare(Needs { profile: params::vp9_profile(h)?, width, height, refs: 8, level: 0 })?;
        let session = self.session.as_mut().ok_or("no session")?;
        session.keep(|id| picture.held.contains(&Some(id)));
        let mut names = [None; 3];
        let mut refs: Vec<Reference> = Vec::new();
        for (name, id) in names.iter_mut().zip(picture.refs()) {
            let id = id.filter(|&id| session.slot(id).is_some()).ok_or_else(|| gone("a reference is not on the GPU"))?;
            *name = Some(id);
            // Several names may stand for the same picture.
            if refs.iter().all(|r| r.id != id) {
                refs.push(Reference { id, ..Default::default() });
            }
        }
        session.decode(&Job {
            own: Reference { id: picture.id, ..Default::default() },
            refs,
            second: false,
            field: false,
            reference: h.refresh != 0,
            std: Std::Vp9(Box::new(params::Vp9Info::new(picture)), names, [0, h.compressed as u32, h.payload as u32]),
            data: &picture.data,
            offsets: Vec::new(),
            sizes: Vec::new(),
            grain: false,
            parameters: 0,
        })
    }

    fn av1_picture(&mut self, picture: &av1::Coded) -> Res<()> {
        let (h, seq) = (&picture.header, &picture.header.seq);
        let (width, height) = (h.upscaled_width as u32, h.frame_height as u32);
        if width % 2 != 0 || height % 2 != 0 {
            return Err("AV1 with odd dimensions".into());
        }
        if (seq.max_frame_width_minus_1 + 1, seq.max_frame_height_minus_1 + 1) != (width, height) {
            return Err("AV1 with pictures of different sizes".into());
        }
        // 31 means that the stream does not promise any level.
        let level = seq.seq_level_idx[seq.operating_point];
        self.prepare(Needs { profile: params::av1_profile(seq)?, width, height, refs: 8, level: if level > 23 { 0 } else { level.into() } })?;
        let session = self.session.as_mut().ok_or("no session")?;
        session.keep(|id| picture.held.iter().flatten().any(|held| held.id == id));
        let mut names = [None; 7];
        let mut refs: Vec<Reference> = Vec::new();
        for (name, held) in names.iter_mut().zip(picture.refs()) {
            let held = held.filter(|held| session.slot(held.id).is_some()).ok_or_else(|| gone("a reference is not on the GPU"))?;
            *name = Some(held.id);
            // Several names may stand for the same picture.
            if refs.iter().all(|r| r.id != held.id) {
                refs.push(Reference { id: held.id, av1: params::av1_reference(&held.header), ..Default::default() });
            }
        }
        let parameters = parameters(&mut self.av1, session, seq, seq, || Ok(params::av1_parameters(seq)))?;
        session.decode(&Job {
            own: Reference { id: picture.id, av1: params::av1_reference(h), ..Default::default() },
            refs,
            second: false,
            field: false,
            reference: h.refresh_frame_flags != 0,
            std: Std::Av1(Box::new(params::Av1Info::new(h)), names, picture.start as u32),
            data: &picture.data,
            offsets: picture.tiles.iter().map(|tile| tile.0).collect(),
            sizes: picture.tiles.iter().map(|tile| tile.1).collect(),
            grain: h.film_grain_params.apply_grain,
            parameters,
        })
    }
}
