//! A picture from slices to finished surface: the slices in order, row
//! by row with the deblocking filter one row behind, and what is missing filled in.
use std::rc::Rc;
use std::sync::Mutex;

use super::bits::unescape;
use super::mb::{Canvas, Coverage, Work, seen};
use super::picture::{Frame, SliceCtx};
use super::pixel::Pixel;
use super::scribe::{Dice, Scribe};
use super::surface::{self, Layout, MbInfo, Writer};
#[cfg(target_arch = "x86_64")]
use super::cabac::Bmi;
use super::syntax::{CabacSource, CavlcSource, Source};
use crate::video::h264::bits::Fault;

/// How the picture shares a surface with others.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Share {
    /// A frame: the surface is its alone.
    Whole,
    /// The first field: nothing is handed out until the second one is on its way.
    First,
    /// The second field, in the same surface as the first.
    Second,
}

/// How it went for a picture.
pub struct Outcome {
    /// Something was missing or could not be decoded.
    pub damaged: bool,
    /// The latest damage among the pictures that were used.
    pub inherited: Option<u64>,
    pub seen: Coverage,
    /// Something in the stream that we do not support.
    pub note: Option<&'static str>,
    /// The first error: the address of the macroblock and what was wrong.
    pub fault: Option<(usize, &'static str)>,
}

enum Reader<'a> {
    Cabac(CabacSource<'a>),
    #[cfg(target_arch = "x86_64")]
    Quick(CabacSource<'a, Bmi>),
    Cavlc(CavlcSource<'a>),
    /// For the tests: the macroblocks are made up instead of being read, and
    /// written with CAVLC or CABAC.
    Scribe(Box<Scribe<false>>),
    Coder(Box<Scribe<true>>),
}

/// For the tests: the slices are rewritten with made-up macroblocks, and what
/// is decoded is what was written.
pub struct Rewrite {
    pub seed: u64,
    /// Write nothing that FFmpeg decodes in another way than the standard.
    pub wary: bool,
    /// The NAL unit of every slice, as it came and as it became.
    pub written: Mutex<Vec<(Vec<u8>, Vec<u8>)>>,
}

/// Luma and chroma rows that the deblocking filter on the next row can still change.
pub(super) const MARGIN: usize = 4;

fn cabac(data: &[u8], start: usize, table: usize, qp: i32) -> Reader<'_> {
    #[cfg(target_arch = "x86_64")]
    if let Some(source) = CabacSource::quick(data, start, table, qp) {
        return Reader::Quick(source);
    }
    Reader::Cabac(CabacSource::new(data, start, table, qp))
}

/// Decodes a picture, a frame or a field, to the surface. `rewrite` is
/// for the tests, with the number of the picture.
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
    // The slices without emulation prevention bytes, and where they start.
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
                            // The slice must end at its terminating one.
                            if !finished {
                                damaged = true;
                                fault.get_or_insert((addr, "the slice does not end with its stop bit"));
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
                                Fault::End => "the slice ended too early",
                                Fault::Invalid(what) | Fault::Unsupported(what) => what,
                            };
                            fault.get_or_insert((addr, what));
                            reader = None;
                        }
                    }
                    continue;
                }
                // Slices that start behind us came in the wrong order, or
                // overlap each other.
                while starts.get(upcoming).is_some_and(|&start| start < addr) {
                    damaged = true;
                    if picture.sps.profile_idc == 66 && !picture.sps.constraint_set(1) {
                        note = Some("slices in arbitrary order (ASO)");
                    }
                    upcoming += 1;
                }
                if starts.get(upcoming) == Some(&addr) {
                    let slice = &picture.slices[upcoming];
                    let limit = starts[upcoming + 1..].iter().copied().find(|&start| start > addr).unwrap_or(total).min(total);
                    upcoming += 1;
                    let Ok(ctx) = SliceCtx::new(frame, slice, work.slices.len() as u16 + 1, limit) else {
                        damaged = true;
                        fault.get_or_insert((addr, "the slice header"));
                        continue;
                    };
                    let bytes = &data[upcoming - 1];
                    let at = slice.header.header_bits as usize;
                    let source = if let Some((rewrite, counter)) = rewrite {
                        // A separate flow of randomness for every slice.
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
                // Nothing is said about these macroblocks.
                let until = starts.get(upcoming).copied().unwrap_or(total).min(end);
                work.conceal(&mut canvas, addr, until);
                damaged = true;
                fault.get_or_insert((addr, "macroblocks are missing"));
                addr = until;
            }
        }
        // The deblocking filter runs one row behind: the row above is needed unfiltered
        // until the row below it is decoded.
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
    // Slices that never got their turn.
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
        fault.get_or_insert((0, "a reference picture is missing"));
    }
    // Damage in the pictures we fetched from follows along. Only when they
    // are finished do we know whether they became intact.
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

/// A field that never got its pair: what came gets to fill the whole picture.
pub fn fill_missing_field<P: Pixel>(writer: &mut Writer<P>, bottom: bool) {
    let g = writer.surface().geometry;
    let (mut planes, info) = writer.live();
    for (plane, live) in planes.iter_mut().enumerate() {
        let (stride, rows) = (g.stride(plane), g.rows(plane));
        // Nothing is handed out yet, but still count from where we may write.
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
