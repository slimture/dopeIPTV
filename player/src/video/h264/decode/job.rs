//! En bild från skivor till färdig yta: skivorna i tur och ordning, rad
//! för rad med kantfiltret en rad efter, och det som saknas ifyllt.
use std::rc::Rc;
use std::sync::Mutex;

use super::bits::unescape;
use super::mb::{Canvas, Coverage, MbCtx, Work, seen};
use super::picture::{Frame, SliceCtx};
use super::pixel::Pixel;
use super::scribe::{Dice, Scribe};
use super::surface::{self, Layout, MbInfo, Writer};
#[cfg(target_arch = "x86_64")]
use super::cabac::Bmi;
use super::syntax::{CabacSource, CavlcSource, Source};
use crate::video::h264::bits::Fault;

/// Hur bilden delar yta med andra.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Share {
    /// En helbild: ytan är bara dess.
    Whole,
    /// Första fältet: inget lämnas ut förrän det andra är på väg.
    First,
    /// Andra fältet, i samma yta som det första.
    Second,
}

/// Hur det gick för en bild.
pub struct Outcome {
    /// Något saknades eller gick inte att avkoda.
    pub damaged: bool,
    /// Den senaste skadan bland bilderna som användes.
    pub inherited: Option<u64>,
    pub seen: Coverage,
    /// Något i strömmen som vi inte stöder.
    pub note: Option<&'static str>,
    /// Det första felet: makroblockets adress och vad som var fel.
    pub fault: Option<(usize, &'static str)>,
}

enum Reader<'a> {
    Cabac(CabacSource<'a>),
    #[cfg(target_arch = "x86_64")]
    Quick(CabacSource<'a, Bmi>),
    Cavlc(CavlcSource<'a>),
    /// För proven: makroblocken hittas på i stället för att läsas, och
    /// skrivs med CAVLC eller CABAC.
    Scribe(Box<Scribe<false>>),
    Coder(Box<Scribe<true>>),
}

/// För proven: skivorna skrivs om med påhittade makroblock, och det som
/// avkodas är det som skrevs.
pub struct Rewrite {
    pub seed: u64,
    /// Skriv inget som FFmpeg avkodar på annat sätt än standarden.
    pub wary: bool,
    /// Varje skivas NAL-enhet, som den kom och som den blev.
    pub written: Mutex<Vec<(Vec<u8>, Vec<u8>)>>,
}

/// Luma- och kromarader som kantfiltret på nästa rad ännu kan ändra.
const MARGIN: usize = 4;

impl<P: Pixel> Work<'_, P> {
    /// Fyller makroblock som inte gick att avkoda med det som står på
    /// samma plats i en annan bild, eller med grått om ingen finns.
    pub fn conceal(&mut self, canvas: &mut Canvas<P>, from: usize, to: usize) {
        let frame = self.frame;
        let g = frame.geometry;
        let stand_in = frame.stand_in.and_then(|at| frame.references.get(usize::from(at)));
        let grey = P::put(1 << (g.depth - 1));
        for addr in from..to {
            let at = self.place(addr, false);
            self.ctx[at.index] = MbCtx::default();
            canvas.info.data[at.index - canvas.info.start] = MbInfo { flags: surface::INTRA | surface::CONCEALED, ..MbInfo::default() };
            self.seen.counts[seen::CONCEALED] += 1;
            let mut source = None;
            if let Some(reference) = stand_in
                && let Some(other) = &reference.surface
            {
                // Sista raden vi läser, i luma och i kroma.
                let last = (at.luma / g.stride(0) + 15 * at.step) | 1;
                reference.used.set(true);
                if reference.rows.get() <= last {
                    let progress = other.wait_row(last);
                    reference.rows.set(if progress.done { usize::MAX } else { progress.rows });
                }
                source = Some(other);
            }
            for plane in 0..3 {
                let (w, h, start, stride) = match plane {
                    0 => (16, 16, at.luma, g.stride(0)),
                    _ if g.chroma != 0 => (g.chroma_width(), g.chroma_height(), at.chroma, g.stride(1)),
                    _ => continue,
                };
                let out = &mut canvas.planes[plane];
                for y in 0..h {
                    let line = start + y * at.step * stride;
                    let row = &mut out.data[line - out.start..][..w];
                    match source.and_then(|s| s.plane(plane).get(line..line + w)) {
                        Some(found) => row.copy_from_slice(found),
                        None => row.fill(grey),
                    }
                }
            }
        }
    }
}

fn cabac(data: &[u8], start: usize, table: usize, qp: i32) -> Reader<'_> {
    #[cfg(target_arch = "x86_64")]
    if let Some(source) = CabacSource::quick(data, start, table, qp) {
        return Reader::Quick(source);
    }
    Reader::Cabac(CabacSource::new(data, start, table, qp))
}

/// Avkodar en bild, en helbild eller ett fält, till ytan. `rewrite` är
/// för proven, med bildens nummer.
pub fn decode<P: Pixel>(frame: &Frame<P>, writer: &mut Writer<P>, share: Share, rewrite: Option<(&Rewrite, u64)>) -> Outcome {
    let picture = &frame.picture;
    let own = writer.surface().clone();
    let mut work = Work::new(frame, &own);
    let mbw = frame.mbw;
    let length = work.row_length();
    let total = work.total();
    let mut damaged = false;
    let mut note = None;
    let mut fault: Option<(usize, &'static str)> = None;
    if share != Share::Second {
        let layout = if frame.field.is_some() {
            Layout::Fields
        } else if frame.mbaff {
            Layout::Mbaff
        } else {
            Layout::Frame
        };
        writer.set_layout(layout);
    }
    // Skivorna utan skyddsbyte, och var de börjar.
    let data: Vec<Vec<u8>> = picture
        .slices
        .iter()
        .map(|slice| {
            let mut out = Vec::new();
            unescape(picture.data.get(slice.nal.clone()).unwrap_or(&[]), &mut out);
            out
        })
        .collect();
    let scale = if frame.mbaff { 2 } else { 1 };
    let starts: Vec<usize> = picture.slices.iter().map(|slice| (slice.header.first_mb_in_slice as usize).saturating_mul(scale)).collect();
    let mut upcoming = 0;
    let mut reader: Option<(Reader, Rc<SliceCtx>)> = None;
    let mut addr = 0;
    for unit in 0..total / length {
        let end = (unit + 1) * length;
        {
            let (planes, info) = writer.live();
            let mut canvas = Canvas { planes, info };
            while addr < end {
                if let Some((source, slice)) = &mut reader {
                    let (result, finished) = match source {
                        #[cfg(target_arch = "x86_64")]
                        Reader::Quick(source) => (work.run(source, slice, &mut canvas), source.finished()),
                        Reader::Cabac(source) => (work.run(source, slice, &mut canvas), source.finished()),
                        Reader::Cavlc(source) => (work.run(source, slice, &mut canvas), source.finished()),
                        Reader::Scribe(source) => (work.run(&mut **source, slice, &mut canvas), source.finished()),
                        Reader::Coder(source) => (work.run(&mut **source, slice, &mut canvas), source.finished()),
                    };
                    addr = work.next;
                    match result {
                        Ok(false) => {}
                        Ok(true) => {
                            // Skivan ska sluta på sin avslutande etta.
                            if !finished {
                                damaged = true;
                                fault.get_or_insert((addr, "skivan slutar inte på sin avslutande etta"));
                            }
                            let written = match reader.take() {
                                Some((Reader::Scribe(source), _)) => Some(source.finish()),
                                Some((Reader::Coder(source), _)) => Some(source.finish()),
                                _ => None,
                            };
                            if let (Some(written), Some((rewrite, _))) = (written, rewrite) {
                                let original = picture.data.get(picture.slices[upcoming - 1].nal.clone()).unwrap_or(&[]);
                                rewrite.written.lock().unwrap_or_else(|e| e.into_inner()).push((original.to_vec(), written));
                            }
                        }
                        Err(error) => {
                            damaged = true;
                            let what = match error {
                                Fault::End => "skivan tog slut för tidigt",
                                Fault::Invalid(what) | Fault::Unsupported(what) => what,
                            };
                            fault.get_or_insert((addr, what));
                            reader = None;
                        }
                    }
                    continue;
                }
                // Skivor som börjar bakom oss kom i fel ordning, eller
                // går in i varandra.
                while starts.get(upcoming).is_some_and(|&start| start < addr) {
                    damaged = true;
                    if picture.sps.profile_idc == 66 && !picture.sps.constraint_set(1) {
                        note = Some("skivor i godtycklig ordning (ASO)");
                    }
                    upcoming += 1;
                }
                if starts.get(upcoming) == Some(&addr) {
                    let slice = &picture.slices[upcoming];
                    let limit = starts[upcoming + 1..].iter().copied().find(|&start| start > addr).unwrap_or(total).min(total);
                    upcoming += 1;
                    let Ok(ctx) = SliceCtx::new(frame, slice, work.slices.len() as u16 + 1, limit) else {
                        damaged = true;
                        fault.get_or_insert((addr, "skivans huvud"));
                        continue;
                    };
                    let bytes = &data[upcoming - 1];
                    let at = slice.header.header_bits as usize;
                    let source = if let Some((rewrite, counter)) = rewrite {
                        // Ett eget flöde av slump för varje skiva.
                        let mut dice = Dice::new(rewrite.seed ^ counter.wrapping_mul(0x9e37_79b9_7f4a_7c15));
                        let seed = dice.next() ^ (upcoming as u64).wrapping_mul(0xbf58_476d_1ce4_e5b9);
                        if frame.cabac {
                            Reader::Coder(Box::new(Scribe::new(seed, rewrite.wary, frame, &ctx, bytes, at)))
                        } else {
                            Reader::Scribe(Box::new(Scribe::new(seed, rewrite.wary, frame, &ctx, bytes, at)))
                        }
                    } else if frame.cabac {
                        cabac(bytes, at.div_ceil(8), ctx.cabac_table, ctx.qp)
                    } else {
                        Reader::Cavlc(CavlcSource::new(bytes, at))
                    };
                    let ctx = Rc::new(ctx);
                    work.begin(ctx.clone());
                    reader = Some((source, ctx));
                    continue;
                }
                // Inget står om de här makroblocken.
                let until = starts.get(upcoming).copied().unwrap_or(total).min(end);
                work.conceal(&mut canvas, addr, until);
                damaged = true;
                fault.get_or_insert((addr, "makroblock saknas"));
                addr = until;
            }
        }
        // Kantfiltret går en rad efter: raden ovanför behövs ofiltrerad
        // tills raden under den är avkodad.
        for row in unit.saturating_sub(1)..=unit {
            if row == unit && unit + 1 < total / length {
                break;
            }
            let (planes, info) = writer.live();
            let mut canvas = Canvas { planes, info };
            if !frame.coarse {
                work.deblock(&mut canvas, row * length, (row + 1) * length);
            }
            drop(canvas);
            match share {
                Share::First => {}
                Share::Whole if !frame.mbaff => writer.publish(16 * (row + 1) - MARGIN, row * mbw),
                _ => writer.publish(32 * (row + 1) - 2 * MARGIN, 2 * row * mbw),
            }
        }
    }
    // Skivor som aldrig fick sin tur.
    damaged |= upcoming < starts.len() || reader.is_some();
    if picture.slices.len() > 1 {
        work.seen.counts[seen::MULTI_SLICE] += 1;
    }
    let counts = &mut work.seen.counts;
    counts[if frame.cabac { seen::CABAC } else { seen::CAVLC }] += 1;
    counts[if frame.field.is_some() {
        seen::FIELD_PICTURE
    } else if frame.mbaff {
        seen::MBAFF_PICTURE
    } else {
        seen::FRAME_PICTURE
    }] += 1;
    counts[seen::HIGH_DEPTH] += u64::from(frame.depth > 8);
    counts[seen::CHROMA_422] += u64::from(frame.geometry.chroma == 2);
    counts[seen::CHROMA_444] += u64::from(frame.geometry.chroma == 3);
    counts[seen::MONOCHROME] += u64::from(frame.geometry.chroma == 0);
    counts[seen::SCALING_LISTS] += u64::from(picture.sps.scaling_matrix_present || picture.pps.scaling_matrix_present);
    counts[seen::CONSTRAINED_INTRA] += u64::from(picture.pps.constrained_intra_pred);
    if work.missing {
        damaged = true;
        fault.get_or_insert((0, "en referensbild saknas"));
    }
    // Skador i bilderna vi hämtade från följer med hit. Vi vet först
    // när de är färdiga om de blev hela.
    let mut inherited = None;
    for reference in &frame.references {
        if reference.used.get()
            && let Some(other) = &reference.surface
        {
            inherited = inherited.max(other.wait_done().taint);
        }
    }
    Outcome { damaged, inherited, seen: work.seen, note, fault }
}

/// Ett fält som aldrig fick sitt par: det som kom får fylla hela bilden.
pub fn fill_missing_field<P: Pixel>(writer: &mut Writer<P>, bottom: bool) {
    let g = writer.surface().geometry;
    let (mut planes, info) = writer.live();
    for (plane, live) in planes.iter_mut().enumerate() {
        let (stride, rows) = (g.stride(plane), g.rows(plane));
        // Inget är utlämnat än, men räkna ändå från där vi får skriva.
        let first = live.start.div_ceil(2 * stride.max(1));
        for pair in first..rows / 2 {
            let top = 2 * pair * stride - live.start;
            let (from, to) = if bottom { (top + stride, top) } else { (top, top + stride) };
            live.data.copy_within(from..from + stride, to);
        }
    }
    for row in (0..g.mbh).filter(|row| (row % 2 == 1) != bottom) {
        for x in 0..g.mbw {
            if let Some(out) = (row * g.mbw + x).checked_sub(info.start).and_then(|at| info.data.get_mut(at)) {
                *out = MbInfo { flags: surface::INTRA | surface::CONCEALED, ..MbInfo::default() };
            }
        }
    }
}
