//! AV1: the OBU layer (sections 5.3 to 5.11.1 and annex B of the standard).
//!
//! Here are the bit reader, the splitting of a byte stream into OBUs and [`Parser`],
//! which reads one OBU at a time and remembers what applies between them: the sequence
//! header, the header state of the reference slots and the picture being received.
//!
//! ```text
//! for unit in obu::split(data) {                 // or obu::annexb_obus(temporal_unit)
//!     match parser.obu_whole(unit) {
//!         Ok(Obu::Frame(header, tiles)) => ..    // header and all tiles in one
//!         Ok(Obu::FrameHeader(header)) => ..     // the tiles come later, or show_existing_frame
//!         Ok(Obu::TileGroup(tiles)) => ..        // tiles for parser.frame_header()
//!         Ok(_) => ..
//!         Err(error) => ..                       // this OBU could not be used
//!     }
//! }
//! ```
//!
//! The parser updates the reference slots (7.20) itself at the moment the last
//! tile of the picture has arrived (`TileGroup::last`), and for show_existing_frame when
//! the header is read. The pixels do not need to be decoded then: each frame header
//! carries its own snapshot of the slots in `FrameHeader::refs`.
//!
//! A picture that never becomes whole (tiles are missing when the next picture or the next
//! temporal delimiter comes) counts as lost: the slots it would have
//! written to become invalid, so that later pictures that need it give
//! `Error::MissingReference` instead of a wrong picture. To repair a broken
//! picture instead, call [`Parser::end_frame`] before the next picture is fed in.

use std::fmt;
use std::sync::Arc;

use super::consts::*;
use super::header::{self, FrameHeader, Metadata, RefSlot, SequenceHeader, State};

/// Why an OBU could not be read.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Error {
    /// The data ended in the middle of something.
    Truncated,
    /// A value that the standard forbids. The text is the name of what was wrong.
    Invalid(&'static str),
    /// A frame header came before the first sequence header.
    NoSequenceHeader,
    /// The header points to a reference slot that is not valid: RefValid is 0
    /// or the id of the picture does not match. The number is the slot.
    MissingReference(usize),
    /// The reference in the slot has another bit depth, another chroma subsampling or
    /// another profile than the picture.
    ReferenceFormat(usize),
    /// The reference in the slot is more than twice as large or more than 16 times
    /// smaller than the picture (6.8.6).
    ReferenceScale(usize),
    /// Allowed by the standard, but more than the decoder accepts.
    Unsupported(&'static str),
}

impl Error {
    pub fn as_str(&self) -> &'static str {
        match self {
            Error::Truncated => "data ran out",
            Error::Invalid(_) => "forbidden value",
            Error::NoSequenceHeader => "the sequence header is missing",
            Error::MissingReference(_) => "a reference picture is missing",
            Error::ReferenceFormat(_) => "a reference picture in another format",
            Error::ReferenceScale(_) => "a reference picture of a forbidden size",
            Error::Unsupported(_) => "not supported",
        }
    }
}

impl Error {
    /// The closest description of the error: the name of what was wrong if there
    /// is one, otherwise the kind.
    pub fn what(&self) -> &'static str {
        match self {
            Error::Invalid(what) | Error::Unsupported(what) if !what.is_empty() => what,
            _ => self.as_str(),
        }
    }
}

impl fmt::Display for Error {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Error::Invalid(what) | Error::Unsupported(what) => write!(f, "{}: {what}", self.as_str()),
            Error::MissingReference(slot) | Error::ReferenceFormat(slot) | Error::ReferenceScale(slot) => {
                write!(f, "{}: slot {slot}", self.as_str())
            }
            _ => f.write_str(self.as_str()),
        }
    }
}

impl std::error::Error for Error {}

/// Reads bits from a byte slice, most significant bit first (4.10 and 8.1).
#[derive(Clone, Debug)]
pub struct BitReader<'a> {
    data: &'a [u8],
    pos: usize,
}

impl<'a> BitReader<'a> {
    pub fn new(data: &'a [u8]) -> Self {
        // The position is counted in bits, so nothing beyond this can be addressed.
        let max = usize::MAX / 8;
        Self { data: if data.len() > max { &data[..max] } else { data }, pos: 0 }
    }

    /// get_position(): the number of bits read.
    pub fn position(&self) -> usize {
        self.pos
    }

    /// The number of bits left.
    pub fn remaining(&self) -> usize {
        self.data.len() * 8 - self.pos
    }

    /// 4.10.2: f(n). Assumes n <= 32.
    pub fn f(&mut self, n: u32) -> Result<u32, Error> {
        let mut left = n as usize;
        if left > 32 {
            return Err(Error::Invalid("f(n)"));
        }
        if left > self.remaining() {
            return Err(Error::Truncated);
        }
        let mut x = 0u64;
        while left > 0 {
            // Within the slice: there is at least one bit left.
            let byte = u64::from(self.data[self.pos >> 3]);
            let free = 8 - (self.pos & 7);
            let take = free.min(left);
            x = (x << take) | ((byte >> (free - take)) & ((1 << take) - 1));
            self.pos += take;
            left -= take;
        }
        Ok(x as u32)
    }

    /// f(1) as a flag.
    pub fn flag(&mut self) -> Result<bool, Error> {
        Ok(self.f(1)? != 0)
    }

    /// 4.10.3: uvlc().
    pub fn uvlc(&mut self) -> Result<u32, Error> {
        let mut leading_zeros = 0u32;
        while !self.flag()? {
            leading_zeros = leading_zeros.saturating_add(1);
        }
        if leading_zeros >= 32 {
            return Ok(u32::MAX);
        }
        let value = self.f(leading_zeros)?;
        Ok(value + ((1u32 << leading_zeros) - 1))
    }

    /// 4.10.4: le(n). Assumes n <= 4.
    pub fn le(&mut self, n: u32) -> Result<u32, Error> {
        if n > 4 {
            return Err(Error::Invalid("le(n)"));
        }
        let mut t = 0u32;
        for i in 0..n {
            t |= self.f(8)? << (i * 8);
        }
        Ok(t)
    }

    /// 4.10.5: leb128(). Leb128Bytes is how far the position moved.
    pub fn leb128(&mut self) -> Result<u32, Error> {
        let mut value = 0u64;
        for i in 0..8 {
            let byte = self.f(8)?;
            value |= u64::from(byte & 0x7f) << (i * 7);
            if byte & 0x80 == 0 {
                // Requirement: the value fits in 32 bits.
                return u32::try_from(value).map_err(|_| Error::Invalid("leb128"));
            }
        }
        // Requirement: the eighth byte does not have the continuation bit set.
        Err(Error::Invalid("leb128"))
    }

    /// 4.10.6: su(n). Assumes 1 <= n <= 32.
    pub fn su(&mut self, n: u32) -> Result<i32, Error> {
        if n == 0 || n > 32 {
            return Err(Error::Invalid("su(n)"));
        }
        let value = i64::from(self.f(n)?);
        let sign_mask = 1i64 << (n - 1);
        Ok(if value & sign_mask != 0 { value - 2 * sign_mask } else { value } as i32)
    }

    /// 4.10.7: ns(n). Assumes n >= 1.
    pub fn ns(&mut self, n: u32) -> Result<u32, Error> {
        if n == 0 {
            return Err(Error::Invalid("ns(n)"));
        }
        let w = 32 - n.leading_zeros(); // FloorLog2(n) + 1
        let m = (1u64 << w) - u64::from(n);
        let v = u64::from(self.f(w - 1)?);
        if v < m {
            return Ok(v as u32);
        }
        let extra_bit = u64::from(self.f(1)?);
        Ok(((v << 1) - m + extra_bit) as u32)
    }

    /// 5.3.5: byte_alignment(). zero_bit must be 0.
    pub fn byte_alignment(&mut self) -> Result<(), Error> {
        while self.pos & 7 != 0 {
            if self.flag()? {
                return Err(Error::Invalid("zero_bit"));
            }
        }
        Ok(())
    }

    /// 5.3.4: trailing_bits(nbBits): a one and then zeros.
    pub fn trailing_bits(&mut self, nb_bits: usize) -> Result<(), Error> {
        if nb_bits == 0 {
            return Err(Error::Invalid("trailing_one_bit"));
        }
        if nb_bits > self.remaining() {
            return Err(Error::Truncated);
        }
        if !self.flag()? {
            return Err(Error::Invalid("trailing_one_bit"));
        }
        let mut left = nb_bits - 1;
        while left > 0 {
            let take = if self.pos & 7 == 0 { left.min(32) } else { left.min(8 - (self.pos & 7)) };
            if self.f(take as u32)? != 0 {
                return Err(Error::Invalid("trailing_zero_bit"));
            }
            left -= take;
        }
        Ok(())
    }
}

/// 5.3.2 and 5.3.3: the header of an OBU, and where the payload is.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct ObuHeader {
    pub obu_type: u8,
    pub obu_extension_flag: bool,
    pub obu_has_size_field: bool,
    /// 0 when the extension is missing.
    pub temporal_id: u8,
    /// 0 when the extension is missing.
    pub spatial_id: u8,
    /// Bytes before the payload: header, extension and size field.
    pub header_len: usize,
    /// obu_size: the length of the payload in bytes.
    pub obu_size: usize,
}

impl ObuHeader {
    /// The length of the whole OBU in bytes.
    pub fn len(&self) -> usize {
        self.header_len + self.obu_size
    }

    pub fn is_empty(&self) -> bool {
        false
    }
}

/// 5.3.1 to 5.3.3: reads the header of the OBU that starts in `data`. Without
/// a size field the rest of `data` counts as the OBU (sz = data.len()).
pub fn obu_header(data: &[u8]) -> Result<ObuHeader, Error> {
    let mut r = BitReader::new(data);
    if r.flag()? {
        return Err(Error::Invalid("obu_forbidden_bit"));
    }
    let obu_type = r.f(4)? as u8;
    let obu_extension_flag = r.flag()?;
    let obu_has_size_field = r.flag()?;
    r.f(1)?; // obu_reserved_1bit: the value must not matter
    let (mut temporal_id, mut spatial_id) = (0, 0);
    if obu_extension_flag {
        temporal_id = r.f(3)? as u8;
        spatial_id = r.f(2)? as u8;
        r.f(3)?; // extension_header_reserved_3bits
    }
    let left = |r: &BitReader| data.len() - r.position() / 8;
    let obu_size = if obu_has_size_field { r.leb128()? as usize } else { left(&r) };
    if obu_size > left(&r) {
        return Err(Error::Truncated);
    }
    Ok(ObuHeader {
        obu_type,
        obu_extension_flag,
        obu_has_size_field,
        temporal_id,
        spatial_id,
        header_len: r.position() / 8,
        obu_size,
    })
}

/// The length in bytes of the OBU that starts in `data`.
pub fn obu_length(data: &[u8]) -> Result<usize, Error> {
    Ok(obu_header(data)?.len())
}

/// 5.2: the OBUs in a byte slice in the format with size fields, one whole OBU at
/// a time. Stops at the first place that cannot be read as an OBU.
pub fn split(data: &[u8]) -> Split<'_> {
    Split { data }
}

#[derive(Clone, Debug)]
pub struct Split<'a> {
    data: &'a [u8],
}

impl<'a> Split<'a> {
    /// What is left. Not empty after the last OBU means garbage or truncated data.
    pub fn remainder(&self) -> &'a [u8] {
        self.data
    }
}

impl<'a> Iterator for Split<'a> {
    type Item = &'a [u8];

    fn next(&mut self) -> Option<&'a [u8]> {
        if self.data.is_empty() {
            return None;
        }
        // An OBU is at least one byte, so this always moves forward.
        let (unit, rest) = self.data.split_at_checked(obu_length(self.data).ok()?)?;
        self.data = rest;
        Some(unit)
    }
}

/// B.2: the parts of a slice where each part has its length as leb128 in front of it.
/// A stream gives temporal units, a temporal unit gives frame units and a frame
/// unit gives OBUs. Stops at a length that goes outside the slice.
pub fn annexb_units(data: &[u8]) -> AnnexB<'_> {
    AnnexB { data }
}

#[derive(Clone, Debug)]
pub struct AnnexB<'a> {
    data: &'a [u8],
}

impl<'a> AnnexB<'a> {
    /// What is left. Not empty after the last part means garbage or truncated data.
    pub fn remainder(&self) -> &'a [u8] {
        self.data
    }
}

impl<'a> Iterator for AnnexB<'a> {
    type Item = &'a [u8];

    fn next(&mut self) -> Option<&'a [u8]> {
        if self.data.is_empty() {
            return None;
        }
        let mut r = BitReader::new(self.data);
        let size = r.leb128().ok()? as usize;
        // The length field is at least one byte, so this always moves forward.
        let rest = self.data.get(r.position() / 8..)?;
        let (unit, rest) = rest.split_at_checked(size)?;
        self.data = rest;
        Some(unit)
    }
}

/// B.2: all OBUs in a temporal unit (without temporal_unit_size), frame unit
/// by frame unit. Each slice is a whole OBU and is given to [`Parser::obu_whole`].
pub fn annexb_obus(temporal_unit: &[u8]) -> AnnexBObus<'_> {
    AnnexBObus { frame_units: annexb_units(temporal_unit), obus: annexb_units(&[]) }
}

#[derive(Clone, Debug)]
pub struct AnnexBObus<'a> {
    frame_units: AnnexB<'a>,
    obus: AnnexB<'a>,
}

impl<'a> AnnexBObus<'a> {
    /// True when everything could be split without leftovers.
    pub fn is_clean(&self) -> bool {
        self.frame_units.remainder().is_empty() && self.obus.remainder().is_empty()
    }
}

impl<'a> Iterator for AnnexBObus<'a> {
    type Item = &'a [u8];

    fn next(&mut self) -> Option<&'a [u8]> {
        loop {
            if let Some(unit) = self.obus.next() {
                return Some(unit);
            }
            if !self.obus.remainder().is_empty() {
                return None;
            }
            self.obus = annexb_units(self.frame_units.next()?);
        }
    }
}

/// AV1CodecConfigurationRecord ("av1C") from the AV1 Codec ISO Media File Format
/// Binding, section 2.3: four bytes and then configOBUs.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Av1c<'a> {
    pub version: u8,
    pub seq_profile: u8,
    pub seq_level_idx_0: u8,
    pub seq_tier_0: u8,
    pub high_bitdepth: bool,
    pub twelve_bit: bool,
    pub monochrome: bool,
    pub chroma_subsampling_x: u8,
    pub chroma_subsampling_y: u8,
    pub chroma_sample_position: u8,
    pub initial_presentation_delay_present: bool,
    /// Only meaningful when initial_presentation_delay_present is set.
    pub initial_presentation_delay_minus_one: u8,
    /// OBUs with size fields, usually a sequence header. Can be given to [`split`].
    pub config_obus: &'a [u8],
}

/// Reads an av1C box (the content, without the length and name of the box).
pub fn av1c(data: &[u8]) -> Result<Av1c<'_>, Error> {
    let mut r = BitReader::new(data);
    let marker = r.flag()?;
    let version = r.f(7)? as u8;
    if !marker || version != 1 {
        return Err(Error::Invalid("av1C"));
    }
    let seq_profile = r.f(3)? as u8;
    let seq_level_idx_0 = r.f(5)? as u8;
    let seq_tier_0 = r.f(1)? as u8;
    let high_bitdepth = r.flag()?;
    let twelve_bit = r.flag()?;
    let monochrome = r.flag()?;
    let chroma_subsampling_x = r.f(1)? as u8;
    let chroma_subsampling_y = r.f(1)? as u8;
    let chroma_sample_position = r.f(2)? as u8;
    r.f(3)?; // reserved
    let initial_presentation_delay_present = r.flag()?;
    let initial_presentation_delay_minus_one = r.f(4)? as u8;
    Ok(Av1c {
        version,
        seq_profile,
        seq_level_idx_0,
        seq_tier_0,
        high_bitdepth,
        twelve_bit,
        monochrome,
        chroma_subsampling_x,
        chroma_subsampling_y,
        chroma_sample_position,
        initial_presentation_delay_present,
        initial_presentation_delay_minus_one,
        config_obus: &data[r.position() / 8..],
    })
}

/// 5.11.1: a tile group, split into one byte slice per tile.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct TileGroup<'a> {
    /// The number of the first tile.
    pub tg_start: usize,
    /// The number of the last tile.
    pub tg_end: usize,
    /// The tiles tg_start..=tg_end in order. No slice is empty. Each slice is
    /// what init_symbol( tileSize ) must be given.
    pub tiles: Vec<&'a [u8]>,
    /// The last tile group of the picture. The picture is then whole and the reference slots updated.
    pub last: bool,
}

/// An OBU that has been read.
#[derive(Clone, Debug)]
pub enum Obu<'a> {
    /// 5.6: a new temporal unit starts.
    TemporalDelimiter,
    /// 5.5: the sequence header that applies from now on. The flag is true when it is the
    /// first one, or differs from the previous one in anything other than
    /// operating_parameters_info (7.5).
    SequenceHeader(Arc<SequenceHeader>, bool),
    /// 5.9: a frame header. The tiles come in tile groups afterwards, except when
    /// show_existing_frame is set: the picture is then finished with this.
    FrameHeader(Arc<FrameHeader>),
    /// 5.10: frame header and all tiles of the picture in the same OBU.
    Frame(Arc<FrameHeader>, TileGroup<'a>),
    /// 5.11: tiles for the picture that [`Parser::frame_header`] gives.
    TileGroup(TileGroup<'a>),
    /// 5.8
    Metadata(Metadata),
    /// Nothing to do: padding, tile list, reserved types, copies of
    /// the frame header and OBUs outside operating point 0.
    Ignored,
}

/// Reads OBUs in order and keeps track of the state between them.
#[derive(Clone, Debug)]
pub struct Parser {
    seq: Option<Arc<SequenceHeader>>,
    state: State,
    /// The picture being received. Set means SeenFrameHeader = 1.
    current: Option<Arc<FrameHeader>>,
    /// TileNum: the next tile expected.
    tile_num: usize,
    /// The bits of the frame header, to recognize copies (frame_header_copy).
    header_bytes: Vec<u8>,
    header_bits: usize,
    /// The operatingPoint to choose in the next sequence header.
    operating_point: usize,
}

impl Default for Parser {
    fn default() -> Self {
        Self::new()
    }
}

impl Parser {
    pub fn new() -> Self {
        Self { seq: None, state: State::new(), current: None, tile_num: 0, header_bytes: Vec::new(), header_bits: 0, operating_point: 0 }
    }

    /// The operating point (operatingPoint) to decode. Applies from the next
    /// sequence header; if it does not exist there, the last one that does is used.
    pub fn set_operating_point(&mut self, operating_point: usize) {
        self.operating_point = operating_point;
    }

    /// After a seek in the stream: all reference slots become invalid and a
    /// half-received picture is forgotten. The sequence header is kept.
    pub fn reset(&mut self) {
        self.state = State::new();
        self.current = None;
        self.tile_num = 0;
    }

    /// The sequence header in effect.
    pub fn sequence_header(&self) -> Option<&Arc<SequenceHeader>> {
        self.seq.as_ref()
    }

    /// The picture waiting for more tiles, if there is one.
    pub fn frame_header(&self) -> Option<&Arc<FrameHeader>> {
        self.current.as_ref()
    }

    /// The reference slots as they are right now.
    pub fn refs(&self) -> &[Arc<RefSlot>; NUM_REF_FRAMES] {
        &self.state.refs
    }

    /// Reads the OBU that starts in `data` and says how many bytes it took. Without
    /// a size field the rest of `data` counts as the OBU. On error the length
    /// can usually still be had with [`obu_length`].
    pub fn obu<'a>(&mut self, data: &'a [u8]) -> Result<(Obu<'a>, usize), Error> {
        let hdr = obu_header(data)?;
        Ok((self.unit(&data[..hdr.len()], &hdr)?, hdr.len()))
    }

    /// Reads an OBU when the length is known from outside (annex B, or a piece from
    /// [`split`]): `data` is exactly one OBU. If the size field is there anyway it must
    /// match the length.
    pub fn obu_whole<'a>(&mut self, data: &'a [u8]) -> Result<Obu<'a>, Error> {
        let hdr = obu_header(data)?;
        if hdr.len() != data.len() {
            return Err(Error::Invalid("obu_size"));
        }
        self.unit(data, &hdr)
    }

    /// 7.20 at header level for a picture that did not become whole: the slots in
    /// refresh_frame_flags get the values of the picture and the picture counts as finished.
    /// Only needed to repair a broken picture. Does nothing (and returns false)
    /// if `header` is not the picture waiting for tiles, for example because
    /// it is already finished.
    pub fn end_frame(&mut self, header: &FrameHeader) -> bool {
        match self.current.take() {
            Some(current) if std::ptr::eq(&*current, header) => {
                header::reference_frame_update(&mut self.state, &current);
                true
            }
            other => {
                self.current = other;
                false
            }
        }
    }

    /// True if the OBU that starts in `data` makes the picture waiting for tiles
    /// count as lost: a new temporal unit or a new frame header. To repair
    /// the picture, call [`Parser::end_frame`] first.
    pub fn interrupts(&self, data: &[u8]) -> bool {
        if self.current.is_none() {
            return false;
        }
        let Ok(hdr) = obu_header(data) else { return false };
        match hdr.obu_type {
            OBU_TEMPORAL_DELIMITER => true,
            OBU_FRAME_HEADER => !self.dropped(&hdr) && !self.is_copy(&data[hdr.header_len..hdr.len()]),
            t if i16::from(t) == i16::from(OBU_FRAME) => !self.dropped(&hdr),
            _ => false,
        }
    }

    /// drop_obu() in 5.3.1: the OBU belongs to a layer outside the operating point.
    fn dropped(&self, hdr: &ObuHeader) -> bool {
        let idc = self.seq.as_ref().map_or(0, |seq| u32::from(seq.operating_point_idc_selected));
        if hdr.obu_type == OBU_SEQUENCE_HEADER || hdr.obu_type == OBU_TEMPORAL_DELIMITER || idc == 0 || !hdr.obu_extension_flag {
            return false;
        }
        (idc >> hdr.temporal_id) & 1 == 0 || (idc >> (hdr.spatial_id + 8)) & 1 == 0
    }

    /// 5.3.1: `data` is exactly one OBU.
    fn unit<'a>(&mut self, data: &'a [u8], hdr: &ObuHeader) -> Result<Obu<'a>, Error> {
        let payload = &data[hdr.header_len..];
        if self.dropped(hdr) {
            return Ok(Obu::Ignored);
        }
        match hdr.obu_type {
            OBU_SEQUENCE_HEADER => self.sequence_header_obu(payload),
            OBU_TEMPORAL_DELIMITER => {
                // SeenFrameHeader = 0. A picture that did not become whole is lost.
                self.abandon();
                Ok(Obu::TemporalDelimiter)
            }
            // A copy of the header (frame_header_copy) adds nothing. If it comes
            // without its original, or when the picture is already finished, it cannot
            // be used: the tiles before it are missing anyway.
            OBU_REDUNDANT_FRAME_HEADER => Ok(Obu::Ignored),
            OBU_FRAME_HEADER => {
                if self.current.is_some() && self.is_copy(payload) {
                    return Ok(Obu::Ignored);
                }
                let (header, _) = self.frame_header_obu(payload, hdr, false)?;
                Ok(Obu::FrameHeader(header))
            }
            OBU_TILE_GROUP => Ok(Obu::TileGroup(self.tile_group_obu(payload, false)?)),
            OBU_METADATA => Ok(Obu::Metadata(header::metadata_obu(payload)?)),
            // OBU_FRAME is i8 in consts.rs.
            t if i16::from(t) == i16::from(OBU_FRAME) => {
                // 5.10
                let (header, header_bytes) = self.frame_header_obu(payload, hdr, true)?;
                let tiles = self.tile_group_obu(&payload[header_bytes..], true)?;
                Ok(Obu::Frame(header, tiles))
            }
            // Tile list (annex D is not supported), padding and reserved types.
            _ => Ok(Obu::Ignored),
        }
    }

    /// 5.5
    fn sequence_header_obu<'a>(&mut self, payload: &[u8]) -> Result<Obu<'a>, Error> {
        let mut r = BitReader::new(payload);
        let mut new = header::sequence_header_obu(&mut r)?;
        r.trailing_bits(payload.len() * 8 - r.position())?;
        // choose_operating_point(): the one chosen, or the last one that exists.
        new.operating_point = self.operating_point.min(usize::from(new.operating_points_cnt_minus_1));
        new.operating_point_idc_selected = new.operating_point_idc[new.operating_point];
        let (seq, changed) = match &self.seq {
            Some(old) if **old == new => (old.clone(), false),
            Some(old) if old.same_sequence(&new) => (Arc::new(new), false),
            _ => (Arc::new(new), true),
        };
        self.seq = Some(seq.clone());
        Ok(Obu::SequenceHeader(seq, changed))
    }

    /// True when the payload starts with the same bits as the frame header in effect.
    fn is_copy(&self, payload: &[u8]) -> bool {
        let (whole, last_bits) = (self.header_bits / 8, self.header_bits % 8);
        if payload.len() * 8 < self.header_bits || self.header_bytes.len() * 8 < self.header_bits {
            return false;
        }
        if payload[..whole] != self.header_bytes[..whole] {
            return false;
        }
        last_bits == 0 || (payload[whole] ^ self.header_bytes[whole]) >> (8 - last_bits) == 0
    }

    /// A picture that was waiting for tiles will never be finished: the slots it would
    /// have written to no longer have what the stream counts on.
    fn abandon(&mut self) {
        if let Some(current) = self.current.take() {
            header::invalidate(&mut self.state, current.refresh_frame_flags);
        }
    }

    /// 5.9.1 for a new frame header. Returns the header and how many bytes of
    /// the payload it took (with byte_alignment when it is an OBU_FRAME).
    fn frame_header_obu(&mut self, payload: &[u8], hdr: &ObuHeader, frame_obu: bool) -> Result<(Arc<FrameHeader>, usize), Error> {
        // Requirement: SeenFrameHeader is 0 here. Otherwise the previous picture never became whole.
        self.abandon();
        let seq = self.seq.clone().ok_or(Error::NoSequenceHeader)?;
        let mut r = BitReader::new(payload);
        let mut work = self.state.clone();
        let mut refresh = None;
        let read: Result<(FrameHeader, usize), Error> = (|| {
            let h = header::uncompressed_header(&mut r, &seq, &mut work, hdr.temporal_id, hdr.spatial_id, &mut refresh)?;
            let header_bits = r.position();
            if frame_obu {
                // Requirement in 6.8.2.
                if h.show_existing_frame {
                    return Err(Error::Invalid("show_existing_frame"));
                }
                r.byte_alignment()?;
            } else {
                r.trailing_bits(payload.len() * 8 - header_bits)?;
            }
            Ok((h, header_bits))
        })();
        let (h, header_bits) = match read {
            Ok(done) => done,
            Err(error) => {
                // The picture is lost. If we know which slots it would have written
                // to, what the header said about the slots applies, and they become invalid.
                if let Some(mask) = refresh {
                    header::invalidate(&mut work, mask);
                    self.state = work;
                }
                return Err(error);
            }
        };
        self.state = work;
        let h = Arc::new(h);
        if !h.show_existing_frame {
            // TileNum = 0, SeenFrameHeader = 1
            self.current = Some(h.clone());
            self.tile_num = 0;
            self.header_bits = header_bits;
            self.header_bytes.clear();
            self.header_bytes.extend_from_slice(&payload[..header_bits.div_ceil(8)]);
        }
        Ok((h, r.position() / 8))
    }

    /// 5.11.1: splits the payload into one slice per tile.
    fn tile_group_obu<'a>(&mut self, payload: &'a [u8], frame_obu: bool) -> Result<TileGroup<'a>, Error> {
        let Some(h) = self.current.clone() else { return Err(Error::Invalid("tile group without a picture header")) };
        let num_tiles = h.tile_cols * h.tile_rows;
        let mut r = BitReader::new(payload);
        let mut tile_start_and_end_present_flag = false;
        if num_tiles > 1 {
            tile_start_and_end_present_flag = r.flag()?;
        }
        // Requirement in 6.10.1.
        if frame_obu && tile_start_and_end_present_flag {
            return Err(Error::Invalid("tile_start_and_end_present_flag"));
        }
        let (tg_start, tg_end) = if num_tiles == 1 || !tile_start_and_end_present_flag {
            (0, num_tiles - 1)
        } else {
            let tile_bits = (h.tile_cols_log2 + h.tile_rows_log2) as u32;
            (r.f(tile_bits)? as usize, r.f(tile_bits)? as usize)
        };
        r.byte_alignment()?;
        // Requirement in 6.10.1: the tiles come in order and none is missing.
        if tg_start != self.tile_num {
            return Err(Error::Invalid("tg_start"));
        }
        if tg_end < tg_start || tg_end >= num_tiles {
            return Err(Error::Invalid("tg_end"));
        }
        let mut rest = &payload[r.position() / 8..];
        let mut tiles = Vec::with_capacity(tg_end - tg_start + 1);
        for tile in tg_start..=tg_end {
            if tile == tg_end {
                // An empty tile cannot be decoded (8.2.4 requires at least one byte).
                if rest.is_empty() {
                    return Err(Error::Truncated);
                }
                tiles.push(rest);
            } else {
                let (size, data) = rest.split_at_checked(h.tile_size_bytes).ok_or(Error::Truncated)?;
                // tileSize = tile_size_minus_1 + 1
                let tile_size = u64::from(BitReader::new(size).le(h.tile_size_bytes as u32)?) + 1;
                let tile_size = usize::try_from(tile_size).map_err(|_| Error::Truncated)?;
                let (data, after) = data.split_at_checked(tile_size).ok_or(Error::Truncated)?;
                tiles.push(data);
                rest = after;
            }
        }
        self.tile_num = tg_end + 1;
        let last = tg_end == num_tiles - 1;
        if last {
            // decode_frame_wrapup() at header level, SeenFrameHeader = 0.
            header::reference_frame_update(&mut self.state, &h);
            self.current = None;
        }
        Ok(TileGroup { tg_start, tg_end, tiles, last })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn f_laser_bitar_med_hogsta_forst() {
        let mut r = BitReader::new(&[0b1010_0101, 0xff, 0x00, 0x12, 0x34, 0x56, 0x78, 0x9a]);
        assert_eq!(r.f(1), Ok(1));
        assert_eq!(r.f(3), Ok(0b010));
        assert_eq!(r.f(0), Ok(0));
        assert_eq!(r.f(8), Ok(0b0101_1111));
        assert_eq!(r.position(), 12);
        assert_eq!(r.f(12), Ok(0xf00));
        assert_eq!(r.f(32), Ok(0x1234_5678));
        assert_eq!(r.remaining(), 8);
        assert_eq!(r.f(9), Err(Error::Truncated));
        assert_eq!(r.f(33), Err(Error::Invalid("f(n)")));
        assert_eq!(r.f(8), Ok(0x9a));
        assert_eq!(r.f(1), Err(Error::Truncated));
    }

    #[test]
    fn su_ar_tvakomplement() {
        // 4.10.6: the n bits are the lowest bits of the number.
        let mut r = BitReader::new(&[0b0111_1111, 0b1000_0000, 0b0011_1111, 0b1100_0000]);
        assert_eq!(r.su(7), Ok(63));
        assert_eq!(r.f(1), Ok(1));
        assert_eq!(r.su(7), Ok(-64));
        assert_eq!(r.su(4), Ok(1));
        assert_eq!(r.su(7), Ok(-1));
        assert_eq!(r.su(0), Err(Error::Invalid("su(n)")));
        assert_eq!(BitReader::new(&[0x80, 0, 0, 0]).su(32), Ok(i32::MIN));
    }

    #[test]
    fn ns_foljer_tabellen_i_standarden() {
        // 4.10.7, the example with n = 5: 00 01 10 110 111.
        let mut r = BitReader::new(&[0b0001_1011, 0b0111_0000]);
        let values: Vec<u32> = (0..5).map(|_| r.ns(5).unwrap()).collect();
        assert_eq!(values, [0, 1, 2, 3, 4]);
        assert_eq!(r.position(), 12);
        // A power of two is ordinary bits, and n = 1 takes no bits at all.
        let mut r = BitReader::new(&[0b1011_0000]);
        assert_eq!(r.ns(8), Ok(5));
        assert_eq!(r.ns(1), Ok(0));
        assert_eq!(r.position(), 3);
        assert_eq!(r.ns(0), Err(Error::Invalid("ns(n)")));
    }

    #[test]
    fn ns_ger_varje_varde_en_egen_kod() {
        for n in 1..300u32 {
            let w = 32 - n.leading_zeros();
            // All patterns with w bits: the same value must always come from the same code.
            let mut codes: Vec<Option<(u32, usize)>> = vec![None; n as usize];
            for pattern in 0..1u32 << w {
                let bytes = (pattern << (32 - w)).to_be_bytes();
                let mut r = BitReader::new(&bytes);
                let value = r.ns(n).unwrap() as usize;
                let len = r.position();
                assert!(len == w as usize || len + 1 == w as usize);
                let code = (pattern >> (w as usize - len), len);
                assert_eq!(*codes[value].get_or_insert(code), code, "n = {n}");
            }
            // The Kraft sum is 1: the code is complete and no value is missing.
            let total: u32 = codes.iter().map(|code| 1 << (w as usize - code.unwrap().1)).sum();
            assert_eq!(total, 1 << w, "n = {n}");
        }
    }

    #[test]
    fn uvlc_och_le() {
        // 1 -> 0, 010 -> 1, 011 -> 2, 00100 -> 3
        let mut r = BitReader::new(&[0b1010_0110, 0b0100_0000]);
        assert_eq!([r.uvlc(), r.uvlc(), r.uvlc(), r.uvlc()], [Ok(0), Ok(1), Ok(2), Ok(3)]);
        // 32 zeros or more give the largest value, and the reading continues to the one.
        let mut r = BitReader::new(&[0, 0, 0, 0, 0b0100_0000]);
        assert_eq!(r.uvlc(), Ok(u32::MAX));
        assert_eq!(r.position(), 34);
        // 31 zeros: the largest that can be written out.
        let mut r = BitReader::new(&[0, 0, 0, 1, 0xff, 0xff, 0xff, 0xfe]);
        assert_eq!(r.uvlc(), Ok(u32::MAX - 1));
        assert_eq!(BitReader::new(&[0, 0]).uvlc(), Err(Error::Truncated));
        let mut r = BitReader::new(&[0x78, 0x56, 0x34, 0x12, 0xab]);
        assert_eq!(r.le(4), Ok(0x1234_5678));
        assert_eq!(r.le(0), Ok(0));
        assert_eq!(r.le(1), Ok(0xab));
        assert_eq!(r.le(1), Err(Error::Truncated));
    }

    #[test]
    fn leb128_med_gransfall() {
        let read = |bytes: &[u8]| {
            let mut r = BitReader::new(bytes);
            r.leb128().map(|value| (value, r.position() / 8))
        };
        assert_eq!(read(&[0x00]), Ok((0, 1)));
        assert_eq!(read(&[0x7f, 0xff]), Ok((127, 1)));
        assert_eq!(read(&[0xe5, 0x8e, 0x26]), Ok((624_485, 3)));
        // Unnecessarily long encodings are allowed.
        assert_eq!(read(&[0x81, 0x80, 0x80, 0x00]), Ok((1, 4)));
        assert_eq!(read(&[0xff, 0xff, 0xff, 0xff, 0x0f]), Ok((u32::MAX, 5)));
        assert_eq!(read(&[0xff, 0xff, 0xff, 0xff, 0x8f, 0x80, 0x80, 0x00]), Ok((u32::MAX, 8)));
        // More than 32 bits, or an eighth byte that wants to continue, is forbidden.
        assert_eq!(read(&[0xff, 0xff, 0xff, 0xff, 0x1f]), Err(Error::Invalid("leb128")));
        assert_eq!(read(&[0x80, 0x80, 0x80, 0x80, 0x80, 0x80, 0x80, 0x80, 0x00]), Err(Error::Invalid("leb128")));
        assert_eq!(read(&[0x80, 0x80]), Err(Error::Truncated));
        assert_eq!(read(&[]), Err(Error::Truncated));
    }

    #[test]
    fn avslutande_bitar() {
        let mut r = BitReader::new(&[0b1011_0000, 0, 0]);
        r.f(3).unwrap();
        assert_eq!(r.clone().trailing_bits(21), Ok(()));
        assert_eq!(r.clone().trailing_bits(22), Err(Error::Truncated));
        assert_eq!(r.clone().trailing_bits(0), Err(Error::Invalid("trailing_one_bit")));
        r.f(1).unwrap();
        assert_eq!(r.clone().trailing_bits(20), Err(Error::Invalid("trailing_one_bit")));
        assert_eq!(BitReader::new(&[0x80, 0, 0, 0, 0, 0, 1]).trailing_bits(56), Err(Error::Invalid("trailing_zero_bit")));
        let mut r = BitReader::new(&[0b1010_0000]);
        r.f(3).unwrap();
        assert_eq!(r.clone().byte_alignment(), Ok(()));
        r = BitReader::new(&[0b1010_0100]);
        r.f(3).unwrap();
        assert_eq!(r.byte_alignment(), Err(Error::Invalid("zero_bit")));
    }

    #[test]
    fn obu_huvud_och_langd() {
        // Temporal delimiter with a size field.
        let hdr = obu_header(&[0x12, 0x00, 0xaa]).unwrap();
        assert_eq!((hdr.obu_type, hdr.header_len, hdr.obu_size, hdr.len()), (OBU_TEMPORAL_DELIMITER, 2, 0, 2));
        // Extension: temporal_id 5, spatial_id 2. Without a size field the rest is payload.
        let hdr = obu_header(&[0x2c, 0b1011_0000, 1, 2, 3]).unwrap();
        assert_eq!((hdr.obu_type, hdr.temporal_id, hdr.spatial_id), (OBU_METADATA, 5, 2));
        assert_eq!((hdr.obu_has_size_field, hdr.header_len, hdr.obu_size), (false, 2, 3));
        assert_eq!(obu_header(&[0x80]), Err(Error::Invalid("obu_forbidden_bit")));
        assert_eq!(obu_header(&[]), Err(Error::Truncated));
        assert_eq!(obu_header(&[0x2c]), Err(Error::Truncated));
        assert_eq!(obu_length(&[0x12, 0x05, 1, 2, 3, 4]), Err(Error::Truncated));
        assert_eq!(obu_length(&[0x12, 0x05, 1, 2, 3, 4, 5, 6]), Ok(7));
    }

    #[test]
    fn delning_stannar_vid_skrap() {
        let data = [0x12, 0x00, 0x7a, 0x02, 9, 9, 0x12, 0x00, 0x7a, 0x09, 1];
        let mut units = split(&data);
        assert_eq!(units.next(), Some(&data[0..2]));
        assert_eq!(units.next(), Some(&data[2..6]));
        assert_eq!(units.next(), Some(&data[6..8]));
        assert_eq!(units.next(), None);
        assert_eq!(units.remainder(), &data[8..]);
        // Annex B: length, part, length, part. A length outside the slice stops it.
        let data = [2, 0xaa, 0xbb, 0, 0x81, 0x00, 0xcc, 5, 1];
        let mut units = annexb_units(&data);
        assert_eq!(units.next(), Some(&data[1..3]));
        assert_eq!(units.next(), Some(&data[3..3]));
        assert_eq!(units.next(), Some(&data[6..7]));
        assert_eq!(units.next(), None);
        assert_eq!(units.remainder(), &data[7..]);
    }

    #[test]
    fn bilaga_b_ger_obuerna_i_ordning() {
        // Two frame units: the first with two OBUs, the second with one.
        let unit = [5, 2, 0x10, 0x00, 1, 0x18, 3, 2, 0x20, 0x77];
        let mut obus = annexb_obus(&unit);
        assert_eq!(obus.next(), Some(&unit[2..4]));
        assert_eq!(obus.next(), Some(&unit[5..6]));
        assert_eq!(obus.next(), Some(&unit[8..10]));
        assert_eq!(obus.next(), None);
        assert!(obus.is_clean());
        // An OBU that claims to be longer than its frame unit.
        let mut obus = annexb_obus(&[3, 9, 0x10, 0x00]);
        assert_eq!(obus.next(), None);
        assert!(!obus.is_clean());
    }

    #[test]
    fn av1c_falten() {
        // Profile 2, level 13, high tier, 12 bits, 4:2:2, delay 4.
        let data = [0x81, 0b0100_1101, 0b1110_1010, 0b0001_0011, 0x0a, 0x0b];
        let c = av1c(&data).unwrap();
        assert_eq!((c.version, c.seq_profile, c.seq_level_idx_0, c.seq_tier_0), (1, 2, 13, 1));
        assert_eq!((c.high_bitdepth, c.twelve_bit, c.monochrome), (true, true, false));
        assert_eq!((c.chroma_subsampling_x, c.chroma_subsampling_y, c.chroma_sample_position), (1, 0, 2));
        assert_eq!((c.initial_presentation_delay_present, c.initial_presentation_delay_minus_one), (true, 3));
        assert_eq!(c.config_obus, &[0x0a, 0x0b]);
        assert_eq!(av1c(&data[..4]).unwrap().config_obus, &[] as &[u8]);
        assert_eq!(av1c(&data[..3]), Err(Error::Truncated));
        assert_eq!(av1c(&[0x01, 0, 0, 0]), Err(Error::Invalid("av1C")));
        assert_eq!(av1c(&[0x82, 0, 0, 0]), Err(Error::Invalid("av1C")));
    }
}
