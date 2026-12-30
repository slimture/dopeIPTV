//! VP9 and AV1 for VideoToolbox: whole pictures, and what the system must know about the stream first.
//!
//! H.264 and HEVC have their parameters in the stream. Here they are instead written the way they are
//! laid out in an MP4 file, in the box `vpcC` or `av1C`.
use super::{Answer, Engine, Fault, Job, Shape, Start, System};
use crate::video::av1::header::SequenceHeader;
use crate::video::{Raw, Sampling, av1, vp9};

/// OBUs in AV1.
const SEQUENCE: u8 = 1;
const HEADER: u8 = 3;
const FRAME: u8 = 6;
const AGAIN: u8 = 7;

fn never(why: &str) -> Fault {
    Fault::Never(why.into())
}

/// The buffer can have odd dimensions, but the chroma is counted on even ones.
fn shape(width: usize, height: usize, depth: u8, full: bool) -> Result<Shape, Fault> {
    if !matches!(depth, 8 | 10) {
        return Err(never("the bit depth is decoded in software"));
    }
    let coded = (width.next_multiple_of(2), height.next_multiple_of(2));
    Ok(Shape { coded, visible: (0, 0, width, height), sampling: Sampling::C420, depth, full })
}

/// The level is not in the stream, but follows from the picture's size.
fn level(points: usize) -> u8 {
    const MOST: [(usize, u8); 9] =
        [(36_864, 10), (73_728, 11), (122_880, 20), (245_760, 21), (552_960, 30), (983_040, 31), (2_228_224, 41), (8_912_896, 51), (35_651_584, 61)];
    MOST.iter().find(|(most, _)| points <= *most).map_or(62, |l| l.1)
}

/// The contents of `vpcC`, version 1.
fn vpcc(h: &vp9::Header) -> Vec<u8> {
    let matrix = h.colour.matrix();
    // The stream gives only the matrix. The other two are unknown.
    let packed = h.format.depth << 4 | 1 << 1 | u8::from(h.full_range);
    vec![1, 0, 0, 0, h.profile, level(h.format.width * h.format.height), packed, 2, 2, matrix, 0, 0]
}

/// The contents of `av1C`, with the sequence header as it was in the stream.
fn av1c(seq: &SequenceHeader, own: &[u8]) -> Vec<u8> {
    let flag = |on: bool, at: u8| u8::from(on) << at;
    let colours = flag(seq.bit_depth > 8, 6) | flag(seq.mono_chrome, 4) | seq.subsampling_x << 3 | seq.subsampling_y << 2 | seq.chroma_sample_position & 3;
    [&[0x81, seq.seq_profile << 5 | seq.seq_level_idx[0] & 31, seq.seq_tier[0] << 7 | colours, 0], own].concat()
}

/// The OBUs, which all include their length: the type, and the whole unit.
fn units(mut data: &[u8]) -> impl Iterator<Item = (u8, &[u8])> {
    std::iter::from_fn(move || {
        let length = av1::obu::obu_length(data).ok().filter(|&length| length > 0 && length <= data.len())?;
        let (one, rest) = data.split_at(length);
        data = rest;
        Some((one[0] >> 3 & 15, one))
    })
}

impl<S: System> Engine<S> {
    pub fn vp9(&mut self, picture: &vp9::Coded, answer: Answer) -> Result<(), Fault> {
        let h = &picture.header;
        if (h.format.sx, h.format.sy) != (1, 1) {
            return Err(never("the color format is decoded in software"));
        }
        let shape = shape(h.format.width, h.format.height, h.format.depth, h.full_range)?;
        let record = Raw::from(&vpcc(h)[..]);
        let refs = picture.held.to_vec();
        self.plain(shape, record, picture.data.clone(), picture.id, refs, h.key, !h.show, answer)
    }

    pub fn av1(&mut self, picture: &av1::Coded, answer: Answer) -> Result<(), Fault> {
        let (h, seq) = (&picture.header, &picture.header.seq);
        if h.film_grain_params.apply_grain {
            return Err(never("AV1 with film grain is decoded in software"));
        }
        if seq.mono_chrome || (seq.subsampling_x, seq.subsampling_y) != (1, 1) {
            return Err(never("the color format is decoded in software"));
        }
        if h.spatial_id > 0 || seq.operating_point_idc_selected >> 8 & 0b1110 != 0 {
            return Err(never("AV1 in several layers is decoded in software"));
        }
        let (before, _) = picture.data.split_at(picture.start.min(picture.data.len()));
        for (kind, unit) in units(before) {
            match kind {
                SEQUENCE => self.sequence = Some(unit.into()),
                // A key frame that was shown later: the system would give two pictures for one.
                HEADER | FRAME | AGAIN => return Err(never("a key frame that is shown afterwards")),
                _ => {}
            }
        }
        let Some(own) = &self.sequence else { return Err(Fault::Gone("the stream has no sequence header yet".into())) };
        let shape = shape(h.upscaled_width, h.frame_height, seq.bit_depth, seq.color_range)?;
        let record = Raw::from(&av1c(seq, own)[..]);
        let refs = picture.held.iter().map(|held| held.as_ref().map(|held| held.id)).collect();
        self.plain(shape, record, picture.data.clone(), picture.id, refs, h.frame_type == av1::consts::KEY_FRAME && h.show_frame, !h.show_frame, answer)
    }

    #[allow(clippy::too_many_arguments)]
    fn plain(&mut self, shape: Shape, record: Raw, sample: Vec<u8>, id: u32, held: Vec<Option<u32>>, key: bool, hidden: bool, answer: Answer) -> Result<(), Fault> {
        // A slot that is empty, or was filled before the decoder began, does not matter if no one reads it.
        // The caller has already made sure that what is read exists.
        let refs = held.into_iter().filter(|id| id.is_some_and(|id| self.given.contains(&id))).collect();
        let start = if key { Start::Clean } else { Start::No };
        self.submit(Job { shape, used: vec![&record], known: vec![&record], sample, id, poc: 0, refs, start, fields: false, hidden }, answer)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn nivan_foljer_storleken() {
        assert_eq!([(320, 180), (1280, 720), (1920, 1080), (3840, 2160), (7680, 4320), (16384, 8640)].map(|(w, h)| level(w * h)), [11, 31, 41, 51, 61, 62]);
    }

    #[test]
    fn enheterna_delas_ratt() {
        let all = [0x12, 0, 0x0a, 2, 9, 9, 0x32, 1, 7];
        assert_eq!(units(&all).collect::<Vec<_>>(), [(2, &all[..2]), (1, &all[2..6]), (6, &all[6..])]);
        assert_eq!(units(&[0x0a, 200, 1]).count(), 0, "trasigt");
    }
}
