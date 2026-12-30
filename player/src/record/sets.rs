//! H.264 and HEVC in the same way as in MP4 and Matroska: the length before each part, and
//! the parameters in a description (avcC and hvcC, ISO 14496-15) instead of in the picture.
use super::media::Setup;
use crate::demux::annexb::{parameter, units};
use crate::demux::{Codec, ColourInfo, VideoInfo};
use crate::video::{h264, hevc};

type Set = ((u8, u32), Vec<u8>);

pub struct Sets {
    hevc: bool,
    /// What the descriptions contain, in the same order as they do.
    known: Vec<Vec<Set>>,
    /// This many descriptions of other things lie before them in the track.
    before: usize,
    now: usize,
    /// If something has changed everything also stays in the pictures, for whoever does not see the change.
    changed: bool,
}

/// More descriptions than this is a broken stream.
const MOST: usize = 200;

impl Sets {
    pub fn new(codec: Codec, before: usize) -> Self {
        Self { hevc: codec == Codec::Hevc, known: Vec::new(), before, now: 0, changed: before > 0 }
    }

    /// The picture the way it is to be stored, and the number of the description that applies. A new
    /// description is put last in `setups`. Nothing when no description has come.
    pub fn convert(&mut self, data: &[u8], key: bool, setups: &mut Vec<Setup>) -> Option<(Vec<u8>, usize)> {
        let units = units(data);
        let found = |unit: &&[u8]| parameter(self.hevc, unit).map(|name| (name, unit.to_vec()));
        let new: Vec<Set> = units.iter().filter_map(found).collect();
        if key && !new.is_empty() {
            self.learn(new, setups);
        }
        let now = self.known.get(self.now)?;
        let mut out = Vec::with_capacity(data.len() + 16);
        for unit in units {
            let kind = if self.hevc { unit[0] >> 1 & 0x3f } else { unit[0] & 0x1f };
            // Delimiters and filler are needed only in a broadcast.
            let useless = if self.hevc { matches!(kind, 35 | 38) } else { matches!(kind, 9 | 12) };
            let told = !self.changed && parameter(self.hevc, unit).is_some_and(|name| now.iter().any(|s| s.0 == name && s.1 == unit));
            if !useless && !told {
                out.extend((unit.len() as u32).to_be_bytes());
                out.extend_from_slice(unit);
            }
        }
        Some((out, self.before + self.now))
    }

    fn learn(&mut self, new: Vec<Set>, setups: &mut Vec<Setup>) {
        let sequence = if self.hevc { 33 } else { 7 };
        let old = self.known.get(self.now).map_or(&[][..], |k| k);
        // With a new sequence none of the old applies.
        let restart = new.iter().any(|n| n.0.0 == sequence && !old.contains(n));
        let mut all: Vec<Set> = if restart { Vec::new() } else { old.to_vec() };
        for set in new {
            all.retain(|s| s.0 != set.0);
            all.push(set);
        }
        all.sort();
        if old == all {
            return;
        }
        if let Some(at) = self.known.iter().position(|k| *k == all) {
            (self.now, self.changed) = (at, true);
        } else if self.known.len() < MOST && let Some(setup) = describe(self.hevc, &all) {
            self.changed |= !self.known.is_empty();
            self.now = self.known.len();
            self.known.push(all);
            setups.push(setup);
        } else {
            self.changed = true;
        }
    }
}

fn shaped(width: u32, height: u32, sar: (u16, u16)) -> VideoInfo {
    let (w, h) = if sar.0 == 0 || sar.1 == 0 { (1, 1) } else { sar };
    let display = crate::demux::mp4::shorten(u64::from(width) * u64::from(w), u64::from(height) * u64::from(h));
    VideoInfo { width, height, display: display.filter(|_| w != h).unwrap_or((width, height)) }
}

fn describe(hevc: bool, sets: &[Set]) -> Option<Setup> {
    let of = |kind: u8| sets.iter().filter(move |s| s.0.0 == kind).map(|s| &s.1);
    let add = |out: &mut Vec<u8>, kind: u8| {
        for set in of(kind) {
            out.extend((set.len() as u16).to_be_bytes());
            out.extend_from_slice(set);
        }
    };
    let count = |kind: u8| of(kind).count();
    if of(7).chain(of(8)).chain(of(32)).chain(of(33)).chain(of(34)).any(|s| s.len() > usize::from(u16::MAX)) {
        return None;
    }
    let mut out;
    let (video, colour) = if hevc {
        let sps = hevc::sps::Sps::parse(of(33).next()?).ok()?;
        let raw = plain(of(33).next()?);
        out = vec![1];
        // Profile, level and constraints lie the same way here as in the stream.
        out.extend_from_slice(raw.get(3..15)?);
        out.extend([0xf0, 0, 0xfc, 0xfc | sps.chroma_format_idc, 0xf8 | (sps.bit_depth_luma - 8), 0xf8 | (sps.bit_depth_chroma - 8), 0, 0]);
        out.push(sps.max_sub_layers << 3 | u8::from(sps.temporal_id_nesting) << 2 | 3);
        out.push([32, 33, 34].into_iter().filter(|&k| count(k) > 0).count() as u8);
        for kind in [32, 33, 34].into_iter().filter(|&k| count(k) > 0) {
            out.push(0x80 | kind);
            out.extend((count(kind) as u16).to_be_bytes());
            add(&mut out, kind);
        }
        let (x, y) = sps.chroma_shift();
        let [left, right, top, bottom] = sps.conformance_window.unwrap_or_default();
        let width = sps.width.checked_sub((left + right) << x)?;
        let height = sps.height.checked_sub((top + bottom) << y)?;
        let vui = sps.vui.unwrap_or_default();
        let colour = vui.video_signal_type_present.then_some((vui.colour_primaries, vui.transfer_characteristics, vui.matrix_coeffs, vui.full_range));
        (shaped(width, height, vui.sar), colour.map(|c| (c, vui.colour_description_present)))
    } else {
        let sps = h264::sps::Sps::parse(of(7).next()?).ok()?;
        out = vec![1, sps.profile_idc, sps.constraint_flags, sps.level_idc, 0xff, 0xe0 | count(7) as u8 & 31];
        add(&mut out, 7);
        out.push(count(8) as u8);
        add(&mut out, 8);
        if !matches!(sps.profile_idc, 66 | 77 | 88) {
            out.extend([0xfc | sps.chroma_format_idc, 0xf8 | (sps.bit_depth_luma - 8), 0xf8 | (sps.bit_depth_chroma - 8), 0]);
        }
        let (_, _, width, height) = sps.visible();
        let vui = sps.vui.unwrap_or_default();
        let colour = vui.video_signal_type_present.then_some((vui.colour_primaries, vui.transfer_characteristics, vui.matrix_coefficients, vui.full_range));
        (shaped(width, height, vui.sar), colour.map(|c| (c, vui.colour_description_present)))
    };
    let colour = colour.and_then(|((primaries, transfer, matrix, full), told)| {
        let (primaries, transfer, matrix) = if told { (primaries, transfer, matrix) } else { (2, 2, 2) };
        ColourInfo { primaries, transfer, matrix, full_range: Some(full), ..ColourInfo::default() }.known()
    });
    let codec = Some(if hevc { Codec::Hevc } else { Codec::H264 });
    Some(Setup { codec, private: out, video: Some(video), colour, ..Setup::default() })
}

/// The start of the part without the extra threes.
fn plain(unit: &[u8]) -> Vec<u8> {
    let mut out: Vec<u8> = Vec::new();
    let mut zeros = 0;
    for &byte in unit.iter().take(64) {
        if zeros >= 2 && byte == 3 {
            zeros = 0;
            continue;
        }
        zeros = if byte == 0 { zeros + 1 } else { 0 };
        out.push(byte);
    }
    out
}
