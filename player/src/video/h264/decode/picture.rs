//! Det som gäller för en hel bild och för en skiva medan den avkodas:
//! referenserna, vikterna och trösklarna.
use std::cell::Cell;
use std::sync::Arc;

use super::pixel::Pixel;
use super::surface::{Geometry, Layout, Surface, ref_key};
use super::tables::chroma_qp;
use super::deblock::Limits;
use super::transform::Scales;
use crate::video::h264::bits::{Fault, Res};
use crate::video::h264::slice::SliceType;
use crate::video::h264::{Picture, Pps, Slice, Sps, Structure};

/// Varför en bild inte går att avkoda här, om den inte gör det.
pub fn unsupported(picture: &Picture) -> Option<&'static str> {
    let (sps, pps) = (&picture.sps, &picture.pps);
    if let Some(why) = sps.unsupported() {
        return Some(why);
    }
    if pps.slice_groups.is_some() {
        return Some("skivgrupper (FMO)");
    }
    if picture.slices.iter().any(|s| matches!(s.header.slice_type, SliceType::Sp | SliceType::Si)) {
        return Some("SP- och SI-skivor");
    }
    None
}

/// Formen på ytan som bilden behöver.
pub fn geometry(picture: &Picture) -> Geometry {
    let sps = &picture.sps;
    Geometry { mbw: sps.mb_width() as usize, mbh: sps.mb_height() as usize, chroma: sps.chroma_array_type(), depth: sps.bit_depth_luma }
}

/// En bild i bildminnet som den här bilden kan hämta från.
pub struct Reference<P: Pixel> {
    /// `None` när bilden saknas eller är den yta vi själva skriver i.
    pub surface: Option<Arc<Surface<P>>>,
    /// Den andra halvan av bilden vi avkodar: läses ur vår egen yta.
    pub own: bool,
    pub id: u32,
    /// Bildordning för övre och nedre fältet, och för hela bilden.
    pub poc: [i32; 2],
    pub frame_poc: i32,
    /// Så många rader och makroblock vet vi är färdiga.
    pub rows: Cell<usize>,
    pub mbs: Cell<usize>,
    pub layout: Cell<Layout>,
    /// Bilden har använts av något makroblock.
    pub used: Cell<bool>,
}

impl<P: Pixel> Reference<P> {
    /// Väntar tills lumaraden `row` är färdig, och minns att bilden används.
    #[inline(always)]
    pub fn ready(&self, row: usize) {
        self.used.set(true);
        if self.rows.get() <= row {
            self.await_row(row);
        }
    }

    #[cold]
    #[inline(never)]
    fn await_row(&self, row: usize) {
        if let Some(surface) = &self.surface {
            let progress = surface.wait_row(row);
            self.rows.set(if progress.done { usize::MAX } else { progress.rows });
        }
    }
}

/// En plats i en referenslista.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub struct Entry {
    /// Plats i `Frame::references`.
    pub frame: u8,
    /// 0 för hela bilden, 1 för övre fältet och 2 för nedre.
    pub part: u8,
    pub long_term: bool,
    /// Platsen var tom, eller bilden fanns inte: något annat står här.
    pub missing: bool,
}

/// Det som är lika för alla skivor i bilden.
pub struct Frame<P: Pixel> {
    pub picture: Box<Picture>,
    /// Kanterna filtreras inte, se `Decoder::set_coarse`.
    pub coarse: bool,
    pub geometry: Geometry,
    pub mbw: usize,
    /// Makroblockrader i det som avkodas: hela bilden eller ett fält.
    pub rows: usize,
    /// Ett fält avkodas, och i så fall om det är det nedre.
    pub field: Option<bool>,
    pub mbaff: bool,
    pub cabac: bool,
    pub depth: u8,
    /// Största provvärdet.
    pub max: i32,
    /// QpBdOffset.
    pub qp_offset: i32,
    /// QPc för Cb och Cr, för varje QPY + QpBdOffset (8.5.8 med 7-36).
    pub chroma_qp: [[i8; 88]; 2],
    pub scales: Box<Scales>,
    /// Makroblock med QP'Y noll är förlustfria.
    pub lossless: bool,
    /// Samma ordning som `Picture::refs`, och sist kanske en ersättare.
    pub references: Vec<Reference<P>>,
    /// Bilden som får stå i stället för en som saknas.
    pub stand_in: Option<u8>,
    /// Bildordning för övre fältet, nedre fältet och hela bilden.
    pub poc: [i32; 3],
}

impl<P: Pixel> Frame<P> {
    /// `surfaces` är ytorna för `picture.refs`, och `own` vår egen yta
    /// när bilden är det andra fältet. `previous` är en äldre bild att
    /// ta till när inget annat finns.
    pub fn new(
        picture: Box<Picture>,
        surfaces: Vec<Option<Arc<Surface<P>>>>,
        previous: Option<Arc<Surface<P>>>,
    ) -> Self {
        let (sps, pps): (&Sps, &Pps) = (&picture.sps, &picture.pps);
        let depth = sps.bit_depth_luma;
        let geometry = geometry(&picture);
        let field = match picture.structure {
            Structure::Frame => None,
            Structure::Top => Some(false),
            Structure::Bottom => Some(true),
        };
        let qp_offset = 6 * (i32::from(depth) - 8);
        let mut table = [[0i8; 88]; 2];
        for (out, offset) in table.iter_mut().zip([pps.chroma_qp_index_offset, pps.second_chroma_qp_index_offset]) {
            for (i, value) in out.iter_mut().enumerate() {
                let qpi = (i as i32 - qp_offset + i32::from(offset)).clamp(-qp_offset, 51);
                *value = chroma_qp(qpi) as i8;
            }
        }
        let mut references: Vec<Reference<P>> = picture
            .refs
            .iter()
            .zip(surfaces)
            .map(|(frame, surface)| {
                let own = frame.id == picture.id;
                let poc = [frame.fields[0].poc, frame.fields[1].poc];
                let frame_poc = match (frame.fields[0].decoded, frame.fields[1].decoded) {
                    (true, false) => poc[0],
                    (false, true) => poc[1],
                    _ => poc[0].min(poc[1]),
                };
                let surface = surface.filter(|s| !own && !frame.non_existing && s.geometry == geometry);
                Reference { surface, own, id: frame.id, poc, frame_poc, rows: Cell::new(0), mbs: Cell::new(0), layout: Cell::new(Layout::Frame), used: Cell::new(false) }
            })
            .collect();
        // Den som visas närmast i tiden är mest lik, och av två lika nära den som har visats.
        let own = picture.poc[0].min(picture.poc[1]);
        let near = |(_, r): &(usize, &Reference<P>)| (r.frame_poc.abs_diff(own), r.frame_poc > own);
        let mut stand_in = references.iter().enumerate().filter(|r| r.1.surface.is_some()).min_by_key(near).map(|(at, _)| at as u8);
        if let (None, Some(surface)) = (stand_in, previous.filter(|s| s.geometry == geometry)) {
            stand_in = Some(references.len() as u8);
            let reference = Reference {
                surface: Some(surface),
                own: false,
                id: u32::MAX,
                poc: [0; 2],
                frame_poc: 0,
                rows: Cell::new(0),
                mbs: Cell::new(0),
                layout: Cell::new(Layout::Frame),
                used: Cell::new(false),
            };
            references.push(reference);
        }
        let poc = [picture.poc[0], picture.poc[1], if field.is_some() { 0 } else { picture.poc[0].min(picture.poc[1]) }];
        Self {
            coarse: false,
            geometry,
            mbw: geometry.mbw,
            rows: if field.is_some() { geometry.mbh / 2 } else { geometry.mbh },
            field,
            mbaff: sps.mb_adaptive_frame_field && field.is_none(),
            cabac: pps.entropy_coding_mode,
            depth,
            max: (1 << depth) - 1,
            qp_offset,
            chroma_qp: table,
            scales: Scales::new(&pps.scaling),
            lossless: sps.qpprime_y_zero_transform_bypass,
            references,
            stand_in,
            poc,
            picture,
        }
    }

    /// QPc för ett QPY.
    #[inline]
    pub fn qpc(&self, plane: usize, qp: i32) -> i32 {
        i32::from(self.chroma_qp[plane][(qp + self.qp_offset) as usize])
    }
}

/// Vikt och förskjutning för en plats i en lista (8.4.2.3).
#[derive(Clone, Copy, Default)]
pub struct Weight {
    /// Luma, Cb och Cr.
    pub weight: [i32; 3],
    pub offset: [i32; 3],
    /// Något står i strömmen för luma, och för kroma.
    pub set: [bool; 2],
}

/// Vikter som står i skivans huvud.
pub struct Explicit {
    /// logWD för luma och för kroma.
    pub log_wd: [u32; 2],
    pub lists: [Vec<Weight>; 2],
}

/// "Ingen skalning" i `Slice::scale`: mvL0 = mvCol och mvL1 = 0.
pub const UNSCALED: i32 = i32::MAX;

/// Hur många platser en lista har som mest, räknat i fält för
/// fältmakroblock i en helbild.
pub const LIST: usize = 32;

/// Det som gäller för en skiva.
pub struct SliceCtx {
    /// 0 för P, 1 för B och 2 för I, som `Source::mb_type` vill ha det.
    pub kind: usize,
    /// Skivans nummer i bilden, från 1.
    pub id: u16,
    pub first_mb: usize,
    /// Första makroblocket som inte får höra till skivan.
    pub limit: usize,
    /// SliceQPY.
    pub qp: i32,
    pub cabac_table: usize,
    pub direct_spatial: bool,
    /// num_ref_idx_active.
    pub count: [u32; 2],
    pub lists: [Vec<Entry>; 2],
    pub explicit: Option<Explicit>,
    pub implicit: bool,
    /// w1 i det underförstådda läget för varje par av platser, för
    /// helbilder eller fält, och för fältmakroblock i övre och nedre
    /// fältet av en helbild.
    pub implicit_weights: [Vec<i16>; 3],
    /// DistScaleFactor för varje plats i lista 0, på samma tre sätt.
    pub scale: [[i32; LIST]; 3],
    /// Platsen i lista 0 för varje bild i `Frame::references`.
    pub map: Vec<i8>,
    /// Samma för fälten, när ett fält avkodas.
    pub field_map: Vec<[i8; 2]>,
    /// disable_deblocking_filter_idc, FilterOffsetA och FilterOffsetB.
    pub filter: (u8, i32, i32),
    /// Kantfiltrets trösklar för varje qPav.
    pub limits: [Limits; 52],
}

/// DistScaleFactor (8-197, 8-198, 8-201 och 8-202).
fn dist_scale(current: i32, poc0: i32, poc1: i32) -> i32 {
    let tb = current.wrapping_sub(poc0).clamp(-128, 127);
    let td = poc1.wrapping_sub(poc0).clamp(-128, 127);
    let tx = (16384 + (td / 2).abs()) / td;
    ((tb * tx + 32) >> 6).clamp(-1024, 1023)
}

impl SliceCtx {
    pub fn new<P: Pixel>(frame: &Frame<P>, slice: &Slice, id: u16, limit: usize) -> Res<Self> {
        let h = &slice.header;
        let (sps, pps) = (&frame.picture.sps, &frame.picture.pps);
        let kind = match h.slice_type {
            SliceType::P => 0,
            SliceType::B => 1,
            SliceType::I => 2,
            _ => return Err(Fault::Unsupported("SP- och SI-skivor")),
        };
        let qp = 26 + i32::from(pps.pic_init_qp_minus26) + i32::from(h.slice_qp_delta);
        if !(-frame.qp_offset..=51).contains(&qp) {
            return Err(Fault::Invalid("slice_qp_delta"));
        }
        let mut lists: [Vec<Entry>; 2] = [Vec::new(), Vec::new()];
        for (list, out) in slice.ref_lists.iter().zip(&mut lists) {
            for slot in list {
                let found = slot.filter(|r| {
                    let reference = &frame.references[usize::from(r.index)];
                    let whole = r.part == Structure::Frame;
                    // En helbild pekar på helbilder och ett fält på fält,
                    // och bara det andra fältet i en bild på sin egen yta.
                    whole == frame.field.is_none()
                        && if reference.own {
                            frame.picture.second_field && r.part != frame.picture.structure
                        } else {
                            reference.surface.is_some()
                        }
                });
                out.push(match found {
                    Some(r) => {
                        let part = match r.part {
                            Structure::Frame => 0,
                            Structure::Top => 1,
                            Structure::Bottom => 2,
                        };
                        Entry { frame: r.index, part, long_term: r.long_term, missing: false }
                    }
                    None => Entry {
                        frame: frame.stand_in.unwrap_or(u8::MAX),
                        part: frame.field.map_or(0, |bottom| 1 + u8::from(bottom)),
                        long_term: false,
                        missing: true,
                    },
                });
            }
        }
        let count = [lists[0].len() as u32, lists[1].len() as u32];
        if (kind < 2 && count[0] == 0) || (kind == 1 && count[1] == 0) {
            return Err(Fault::Invalid("num_ref_idx_active"));
        }
        let shift = frame.depth - 8;
        let explicit = h.weights.as_ref().map(|table| {
            let log_wd = [u32::from(table.luma_log2_weight_denom), u32::from(table.chroma_log2_weight_denom)];
            let convert = |weights: &[crate::video::h264::slice::Weight]| -> Vec<Weight> {
                weights
                    .iter()
                    .map(|w| {
                        let mut out = Weight { weight: [1 << log_wd[0], 1 << log_wd[1], 1 << log_wd[1]], ..Default::default() };
                        if let Some((weight, offset)) = w.luma {
                            (out.weight[0], out.offset[0], out.set[0]) = (i32::from(weight), i32::from(offset) << shift, true);
                        }
                        if let Some(chroma) = w.chroma {
                            for (i, (weight, offset)) in chroma.into_iter().enumerate() {
                                (out.weight[1 + i], out.offset[1 + i]) = (i32::from(weight), i32::from(offset) << shift);
                            }
                            out.set[1] = true;
                        }
                        out
                    })
                    .collect()
            };
            let mut lists = [convert(&table.l0), convert(&table.l1)];
            // Listorna ska vara så långa som skivan säger.
            for (list, &count) in lists.iter_mut().zip(&count) {
                let plain = Weight { weight: [1 << log_wd[0], 1 << log_wd[1], 1 << log_wd[1]], ..Default::default() };
                list.resize(count as usize, plain);
            }
            Explicit { log_wd, lists }
        });
        let mut this = Self {
            kind,
            id,
            first_mb: h.first_mb_in_slice as usize * if h.mbaff(sps) { 2 } else { 1 },
            limit,
            qp,
            cabac_table: if kind == 2 { 0 } else { usize::from(h.cabac_init_idc) + 1 },
            direct_spatial: h.direct_spatial_mv_pred,
            count,
            lists,
            explicit,
            implicit: kind == 1 && pps.weighted_bipred_idc == 2,
            implicit_weights: [Vec::new(), Vec::new(), Vec::new()],
            scale: [[UNSCALED; LIST]; 3],
            map: vec![-1; frame.references.len()],
            field_map: vec![[-1; 2]; frame.references.len()],
            filter: (
                h.disable_deblocking_filter_idc,
                i32::from(h.slice_alpha_c0_offset_div2) * 2,
                i32::from(h.slice_beta_offset_div2) * 2,
            ),
            limits: std::array::from_fn(|qp| {
                let (a, b) = (i32::from(h.slice_alpha_c0_offset_div2) * 2, i32::from(h.slice_beta_offset_div2) * 2);
                Limits::new(qp as i32, a, b, frame.depth)
            }),
        };
        for (at, entry) in this.lists[0].iter().enumerate().rev() {
            if entry.missing {
                continue;
            }
            let frame_at = usize::from(entry.frame);
            match entry.part {
                0 => this.map[frame_at] = at as i8,
                part => {
                    this.field_map[frame_at][usize::from(part - 1)] = at as i8;
                    this.map[frame_at] = at as i8;
                }
            }
        }
        if kind == 1 {
            this.distances(frame);
        }
        Ok(this)
    }

    /// Bildordning och långtidsmärke för en plats i en lista. `way` är
    /// 0 för hela bilder eller ett fält som avkodas för sig, 1 och 2 för
    /// fältmakroblock i övre och nedre fältet av en helbild.
    fn poc<P: Pixel>(&self, frame: &Frame<P>, list: usize, index: usize, way: usize) -> Option<(i32, bool)> {
        let entry = if way == 0 { self.lists[list].get(index)? } else { self.lists[list].get(index / 2)? };
        let reference = frame.references.get(usize::from(entry.frame))?;
        let poc = match (way, entry.part) {
            (0, 0) => reference.frame_poc,
            (0, part) => reference.poc[usize::from(part - 1)],
            // Jämnt index: samma fält som makroblocket. Udda: det andra.
            (way, _) => reference.poc[(way - 1) ^ (index & 1)],
        };
        Some((poc, entry.long_term))
    }

    /// Avstånden i bildordning: skalan för tidsdirekt förutsägelse
    /// (8.4.1.2.3) och de underförstådda vikterna (8.4.3).
    fn distances<P: Pixel>(&mut self, frame: &Frame<P>) {
        let ways = if frame.mbaff { 3 } else { 1 };
        for way in 0..ways {
            let current = match (way, frame.field) {
                (0, None) => frame.poc[2],
                (0, Some(bottom)) => frame.poc[usize::from(bottom)],
                (way, _) => frame.poc[way - 1],
            };
            let lengths = if way == 0 { self.count } else { [self.count[0] * 2, self.count[1] * 2] };
            let lengths = [lengths[0].min(LIST as u32) as usize, lengths[1].min(LIST as u32) as usize];
            let first = self.poc(frame, 1, 0, way);
            for index in 0..lengths[0] {
                if let (Some((poc0, long)), Some((poc1, _))) = (self.poc(frame, 0, index, way), first)
                    && !long
                    && poc1 != poc0
                {
                    self.scale[way][index] = dist_scale(current, poc0, poc1);
                }
            }
            if !self.implicit {
                continue;
            }
            let mut weights = vec![32i16; lengths[0] * lengths[1]];
            for index0 in 0..lengths[0] {
                for index1 in 0..lengths[1] {
                    let (Some((poc0, long0)), Some((poc1, long1))) = (self.poc(frame, 0, index0, way), self.poc(frame, 1, index1, way)) else {
                        continue;
                    };
                    if long0 || long1 || poc0 == poc1 {
                        continue;
                    }
                    let w1 = dist_scale(current, poc0, poc1) >> 2;
                    if (-64..=128).contains(&w1) {
                        weights[index0 * lengths[1] + index1] = w1 as i16;
                    }
                }
            }
            self.implicit_weights[way] = weights;
        }
    }

    /// Bilden eller fältet som en plats i en lista pekar på, för ett
    /// makroblock som är ett fält i en helbild eller inte.
    #[inline]
    pub fn target(&self, list: usize, index: usize, field_mb: bool, bottom: bool) -> Entry {
        if field_mb {
            let mut entry = self.lists[list][index >> 1];
            entry.part = 1 + (u8::from(bottom) ^ (index as u8 & 1));
            entry
        } else {
            self.lists[list][index]
        }
    }

    /// Nyckeln för `MbInfo::ref_key`.
    #[inline]
    pub fn key<P: Pixel>(&self, frame: &Frame<P>, entry: Entry) -> u32 {
        match frame.references.get(usize::from(entry.frame)) {
            Some(reference) => ref_key(reference.id, entry.part),
            None => ref_key(u32::MAX - 1, entry.part),
        }
    }
}
