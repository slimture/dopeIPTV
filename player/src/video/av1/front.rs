//! The parsing for whoever decodes on a GPU: the headers, where the tiles
//! are, and which pictures are still there. `decoder.rs` reads them itself.
use std::collections::VecDeque;
use std::sync::Arc;

use super::consts::*;
use super::decoder::{Colour, ContentLight, mastering};
use super::header::{FrameHeader, Metadata};
use super::obu::{self, Obu, TileGroup};
use crate::video::card::Event;

/// A coded picture.
#[derive(Clone)]
pub struct Coded {
    pub id: u32,
    pub header: Arc<FrameHeader>,
    /// The picture's OBUs, after what must be read before them: the sequence header,
    /// the light data and a key frame that was shown. All include their length.
    pub data: Vec<u8>,
    /// Where the picture's first OBU begins, and each tile.
    pub start: usize,
    pub tiles: Vec<(u32, u32)>,
    pub pts: Option<u64>,
    /// The pictures in the eight slots before this one.
    pub held: [Option<Held>; NUM_REF_FRAMES],
    /// Tiles are missing, in it or in something it builds on.
    pub broken: bool,
}

/// A picture that is still there.
#[derive(Clone)]
pub struct Held {
    pub id: u32,
    pub header: Arc<FrameHeader>,
    broken: bool,
}

impl Coded {
    /// The pictures it fetches from, from LAST_FRAME to ALTREF_FRAME.
    pub fn refs(&self) -> Vec<Option<&Held>> {
        if self.header.frame_is_intra { Vec::new() } else { self.header.ref_frame_idx.iter().map(|&slot| self.held[slot].as_ref()).collect() }
    }
}

/// A picture to show.
#[derive(Clone)]
pub struct Shown {
    pub id: u32,
    pub header: Arc<FrameHeader>,
    pub colour: Colour,
    pub pts: Option<u64>,
    pub broken: bool,
    /// It is already decoded, and this asked for it.
    pub again: Option<Vec<u8>>,
}

/// A picture being received.
struct Pending {
    header: Arc<FrameHeader>,
    data: Vec<u8>,
    start: usize,
    tiles: Vec<(u32, u32)>,
}

#[derive(Default)]
pub struct Frontend {
    parser: obu::Parser,
    slots: [Option<Held>; NUM_REF_FRAMES],
    pending: Option<Pending>,
    /// OBUs that belong to the next picture, and the ones a fresh start needs.
    ahead: Vec<u8>,
    sequence: Vec<u8>,
    /// The light in the pictures, and the display they are made for.
    light: [Vec<u8>; 2],
    colour: Colour,
    /// With layers: the highest picture so far in the time instant.
    layer: Option<(u8, Shown)>,
    count: u32,
    events: VecDeque<Event<Coded, Shown>>,
}

/// The OBU with its length in it. Also gives how far the payload moved.
fn sized(unit: &[u8]) -> (Vec<u8>, isize) {
    let Some(head) = obu::obu_header(unit).ok().filter(|head| !head.obu_has_size_field) else { return (unit.to_vec(), 0) };
    let mut out = unit[..head.header_len].to_vec();
    out[0] |= 2;
    let mut size = head.obu_size;
    while size > 0x7f {
        out.push(size as u8 | 0x80);
        size >>= 7;
    }
    out.push(size as u8);
    let moved = (out.len() - head.header_len) as isize;
    out.extend_from_slice(&unit[head.header_len..]);
    (out, moved)
}

impl Frontend {
    pub fn next(&mut self) -> Option<Event<Coded, Shown>> {
        self.events.pop_front()
    }

    /// The track's settings from Matroska or MP4 (av1C).
    pub fn configure(&mut self, record: &[u8]) {
        if let Ok(config) = obu::av1c(record) {
            self.units(config.config_obus, None);
        }
    }

    pub fn push(&mut self, data: &[u8], pts: Option<u64>) {
        self.units(data, pts);
        self.close(pts);
        self.flush();
    }

    /// Something is missing before the next packet: nothing is shown until the next key frame.
    pub fn discontinuity(&mut self) {
        self.pending = None;
        self.flush();
        self.parser.reset();
        self.slots = Default::default();
        self.ahead.clear();
        self.events.push_back(Event::Lost);
    }

    fn units(&mut self, data: &[u8], pts: Option<u64>) {
        let mut rest = data;
        while !rest.is_empty() {
            match obu::obu_length(rest) {
                Ok(length) => {
                    let (unit, tail) = rest.split_at(length.min(rest.len()));
                    rest = tail;
                    self.unit(unit, pts);
                }
                Err(error) => {
                    let kind = i16::from((rest[0] >> 3) & 15);
                    if error == obu::Error::Truncated && (kind == i16::from(OBU_FRAME_HEADER) || kind == i16::from(OBU_FRAME)) {
                        self.discontinuity();
                    }
                    break;
                }
            }
        }
    }

    fn unit(&mut self, unit: &[u8], pts: Option<u64>) {
        if self.pending.is_some() && self.parser.interrupts(unit) {
            self.close(pts);
        }
        match self.parser.obu_whole(unit) {
            Ok(Obu::TemporalDelimiter) => self.flush(),
            Ok(Obu::SequenceHeader(_, changed)) => {
                self.sequence = sized(unit).0;
                if changed {
                    self.light = Default::default();
                    self.colour = Colour::default();
                }
                self.ahead.extend_from_slice(&self.sequence);
            }
            Ok(Obu::Metadata(found)) => {
                let kind = match found {
                    Metadata::HdrCll { max_cll, max_fall } => {
                        self.colour.content_light = Some(ContentLight { max_cll, max_fall });
                        0
                    }
                    Metadata::HdrMdcv { .. } => {
                        self.colour.mastering_display = mastering(&found);
                        1
                    }
                    _ => return,
                };
                self.light[kind] = sized(unit).0;
                self.ahead.extend_from_slice(&self.light[kind]);
            }
            Ok(Obu::FrameHeader(header)) if header.show_existing_frame => self.existing(header, unit, pts),
            Ok(Obu::FrameHeader(header)) => {
                self.begin(header);
                self.add(unit, None);
            }
            Ok(Obu::Frame(header, group)) => {
                self.begin(header);
                self.add(unit, Some(&group));
                self.done(&group, pts);
            }
            Ok(Obu::TileGroup(group)) => {
                self.add(unit, Some(&group));
                self.done(&group, pts);
            }
            Ok(Obu::Ignored) => {}
            Err(_) => {
                // The header could be read but not the tiles: the software repairs that.
                if self.pending.is_none()
                    && let Some(header) = self.parser.frame_header().cloned()
                {
                    self.begin(header);
                    self.add(unit, None);
                }
            }
        }
    }

    fn begin(&mut self, header: Arc<FrameHeader>) {
        let mut data = std::mem::take(&mut self.ahead);
        if header.frame_type == KEY_FRAME {
            data = [&self.sequence[..], &self.light[0], &self.light[1], &data].concat();
        }
        self.pending = Some(Pending { start: data.len(), header, data, tiles: Vec::new() });
    }

    fn add(&mut self, unit: &[u8], group: Option<&TileGroup<'_>>) {
        let Some(pending) = &mut self.pending else { return };
        let (own, moved) = sized(unit);
        for tile in group.iter().flat_map(|group| &group.tiles) {
            // The tile is a slice of `unit`.
            let inside = tile.as_ptr() as usize - unit.as_ptr() as usize;
            let at = pending.data.len() + inside.wrapping_add_signed(moved);
            pending.tiles.push((at as u32, tile.len() as u32));
        }
        pending.data.extend(own);
    }

    fn done(&mut self, group: &TileGroup<'_>, pts: Option<u64>) {
        if group.last {
            self.submit(true, pts);
        }
    }

    /// A picture that was not completed is repaired by the software, the same way here.
    fn close(&mut self, pts: Option<u64>) {
        let Some(pending) = &self.pending else { return };
        if self.parser.end_frame(&pending.header.clone()) {
            self.submit(false, pts);
        } else {
            let flags = pending.header.refresh_frame_flags;
            self.pending = None;
            let before = self.ids();
            for (i, slot) in self.slots.iter_mut().enumerate() {
                if flags >> i & 1 != 0 {
                    *slot = None;
                }
            }
            self.free(before);
        }
    }

    fn ids(&self) -> Vec<u32> {
        self.slots.iter().flatten().map(|held| held.id).collect()
    }

    /// Each picture is released once, when the last slot has got another one.
    fn free(&mut self, mut before: Vec<u32>) {
        before.sort_unstable();
        before.dedup();
        before.retain(|&id| self.slots.iter().flatten().all(|held| held.id != id));
        self.events.extend(before.into_iter().map(Event::Free));
    }

    fn submit(&mut self, whole: bool, pts: Option<u64>) {
        let Some(Pending { header, data, start, tiles }) = self.pending.take() else { return };
        self.count = self.count.wrapping_add(1);
        let mut coded = Coded { id: self.count, header: header.clone(), data, start, tiles, pts, held: self.slots.clone(), broken: !whole };
        coded.broken |= coded.refs().iter().any(|held| held.is_none_or(|held| held.broken));
        let own = Held { id: coded.id, header: header.clone(), broken: coded.broken };
        self.events.push_back(Event::Decode(Arc::new(coded)));
        if header.show_frame {
            self.show(own.clone(), header.clone(), pts, None);
        }
        let before = self.ids().into_iter().chain([own.id]).collect();
        for (i, slot) in self.slots.iter_mut().enumerate() {
            if header.refresh_frame_flags >> i & 1 != 0 {
                *slot = Some(own.clone());
            }
        }
        self.free(before);
    }

    fn existing(&mut self, header: Arc<FrameHeader>, unit: &[u8], pts: Option<u64>) {
        let Some(held) = self.slots[header.frame_to_show_map_idx].clone() else { return };
        let own = sized(unit).0;
        let again = [&self.ahead[..], &own].concat();
        let before = self.ids();
        if header.refresh_frame_flags != 0 {
            // It replaces all references. A decoder that starts over does not get
            // what has already been shown, so the next picture carries it along. Twice
            // does no harm: a key frame is shown only the first time.
            self.ahead.extend_from_slice(&own);
            self.slots = std::array::from_fn(|_| Some(held.clone()));
        }
        self.show(held, header, pts, Some(again));
        self.free(before);
    }

    fn show(&mut self, held: Held, header: Arc<FrameHeader>, pts: Option<u64>, again: Option<Vec<u8>>) {
        let seq = &header.seq;
        let colour = Colour {
            primaries: seq.color_primaries,
            transfer: seq.transfer_characteristics,
            matrix: seq.matrix_coefficients,
            full_range: seq.color_range,
            chroma_position: seq.chroma_sample_position,
            ..self.colour.clone()
        };
        let layers = (seq.operating_point_idc_selected >> 8) as u8;
        let layer = header.spatial_id;
        let shown = Shown { id: held.id, header, colour, pts, broken: held.broken, again };
        // With layers only the highest in each time instant is shown (7.18.1).
        if layers == 0 || layer >= 7 - layers.leading_zeros() as u8 {
            self.layer = None;
            self.events.push_back(Event::Show(shown));
        } else if self.layer.as_ref().is_none_or(|(before, _)| *before <= layer) {
            self.layer = Some((layer, shown));
        }
    }

    fn flush(&mut self) {
        if let Some((_, shown)) = self.layer.take() {
            self.events.push_back(Event::Show(shown));
        }
    }
}
