//! AV1: OBU-lagret (avsnitt 5.3 till 5.11.1 och bilaga B i standarden).
//!
//! Här finns bitläsaren, uppdelningen av en byteström i OBU:er och [`Parser`],
//! som läser en OBU i taget och minns det som gäller mellan dem: sekvenshuvudet,
//! referensplatsernas huvudtillstånd och bilden som håller på att tas emot.
//!
//! ```text
//! for unit in obu::split(data) {                 // eller obu::annexb_obus(temporal_unit)
//!     match parser.obu_whole(unit) {
//!         Ok(Obu::Frame(header, tiles)) => ..    // huvud och alla rutor i ett
//!         Ok(Obu::FrameHeader(header)) => ..     // rutorna kommer sedan, eller show_existing_frame
//!         Ok(Obu::TileGroup(tiles)) => ..        // rutor till parser.frame_header()
//!         Ok(_) => ..
//!         Err(error) => ..                       // den här OBU:n gick inte att använda
//!     }
//! }
//! ```
//!
//! Referensplatserna (7.20) uppdaterar tolken själv i samma stund som bildens
//! sista ruta har kommit (`TileGroup::last`), och för show_existing_frame när
//! huvudet läses. Bildpunkterna behöver inte vara avkodade då: varje bildhuvud
//! bär en egen ögonblicksbild av platserna i `FrameHeader::refs`.
//!
//! En bild som aldrig blir hel (rutor saknas när nästa bild eller nästa
//! temporal delimiter kommer) räknas som förlorad: platserna den skulle ha
//! skrivit till blir ogiltiga, så att senare bilder som behöver den ger
//! `Error::MissingReference` i stället för fel bild. Den som hellre lagar en
//! trasig bild anropar [`Parser::end_frame`] innan nästa bild matas in.

use std::fmt;
use std::sync::Arc;

use super::consts::*;
use super::header::{self, FrameHeader, Metadata, RefSlot, SequenceHeader, State};

/// Varför en OBU inte gick att läsa.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Error {
    /// Datat tog slut mitt i något.
    Truncated,
    /// Ett värde som standarden förbjuder. Texten är namnet på det som var fel.
    Invalid(&'static str),
    /// Ett bildhuvud kom före första sekvenshuvudet.
    NoSequenceHeader,
    /// Huvudet pekar på en referensplats som inte är giltig: RefValid är 0
    /// eller bildens id stämmer inte. Talet är platsen.
    MissingReference(usize),
    /// Referensen på platsen har annat bitdjup, annan färgupplösning eller
    /// annan profil än bilden.
    ReferenceFormat(usize),
    /// Referensen på platsen är mer än dubbelt så stor eller mer än 16 gånger
    /// mindre än bilden (6.8.6).
    ReferenceScale(usize),
    /// Tillåtet i standarden, men mer än avkodaren tar emot.
    Unsupported(&'static str),
}

impl Error {
    pub fn as_str(&self) -> &'static str {
        match self {
            Error::Truncated => "data tog slut",
            Error::Invalid(_) => "otillåtet värde",
            Error::NoSequenceHeader => "sekvenshuvud saknas",
            Error::MissingReference(_) => "referensbild saknas",
            Error::ReferenceFormat(_) => "referensbild i annat format",
            Error::ReferenceScale(_) => "referensbild i otillåten storlek",
            Error::Unsupported(_) => "stöds inte",
        }
    }
}

impl Error {
    /// Det närmaste felet går att komma: namnet på det som var fel om det
    /// finns, annars sorten.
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
                write!(f, "{}: plats {slot}", self.as_str())
            }
            _ => f.write_str(self.as_str()),
        }
    }
}

impl std::error::Error for Error {}

/// Läser bitar ur en byteskiva, mest betydande bit först (4.10 och 8.1).
#[derive(Clone, Debug)]
pub struct BitReader<'a> {
    data: &'a [u8],
    pos: usize,
}

impl<'a> BitReader<'a> {
    pub fn new(data: &'a [u8]) -> Self {
        // Läget räknas i bitar, så mer än så här går inte att peka ut.
        let max = usize::MAX / 8;
        Self { data: if data.len() > max { &data[..max] } else { data }, pos: 0 }
    }

    /// get_position(): antal bitar som är lästa.
    pub fn position(&self) -> usize {
        self.pos
    }

    /// Antal bitar som är kvar.
    pub fn remaining(&self) -> usize {
        self.data.len() * 8 - self.pos
    }

    /// 4.10.2: f(n). Förutsätter n <= 32.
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
            // Inom skivan: det finns minst en bit kvar.
            let byte = u64::from(self.data[self.pos >> 3]);
            let free = 8 - (self.pos & 7);
            let take = free.min(left);
            x = (x << take) | ((byte >> (free - take)) & ((1 << take) - 1));
            self.pos += take;
            left -= take;
        }
        Ok(x as u32)
    }

    /// f(1) som flagga.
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

    /// 4.10.4: le(n). Förutsätter n <= 4.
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

    /// 4.10.5: leb128(). Leb128Bytes är hur långt läget flyttade sig.
    pub fn leb128(&mut self) -> Result<u32, Error> {
        let mut value = 0u64;
        for i in 0..8 {
            let byte = self.f(8)?;
            value |= u64::from(byte & 0x7f) << (i * 7);
            if byte & 0x80 == 0 {
                // Krav: värdet ryms i 32 bitar.
                return u32::try_from(value).map_err(|_| Error::Invalid("leb128"));
            }
        }
        // Krav: den åttonde byten har inte fortsättningsbiten satt.
        Err(Error::Invalid("leb128"))
    }

    /// 4.10.6: su(n). Förutsätter 1 <= n <= 32.
    pub fn su(&mut self, n: u32) -> Result<i32, Error> {
        if n == 0 || n > 32 {
            return Err(Error::Invalid("su(n)"));
        }
        let value = i64::from(self.f(n)?);
        let sign_mask = 1i64 << (n - 1);
        Ok(if value & sign_mask != 0 { value - 2 * sign_mask } else { value } as i32)
    }

    /// 4.10.7: ns(n). Förutsätter n >= 1.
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

    /// 5.3.5: byte_alignment(). zero_bit ska vara 0.
    pub fn byte_alignment(&mut self) -> Result<(), Error> {
        while self.pos & 7 != 0 {
            if self.flag()? {
                return Err(Error::Invalid("zero_bit"));
            }
        }
        Ok(())
    }

    /// 5.3.4: trailing_bits(nbBits): en etta och sedan nollor.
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

/// 5.3.2 och 5.3.3: huvudet på en OBU, och var nyttolasten ligger.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct ObuHeader {
    pub obu_type: u8,
    pub obu_extension_flag: bool,
    pub obu_has_size_field: bool,
    /// 0 när förlängningen saknas.
    pub temporal_id: u8,
    /// 0 när förlängningen saknas.
    pub spatial_id: u8,
    /// Byte före nyttolasten: huvud, förlängning och storleksfält.
    pub header_len: usize,
    /// obu_size: nyttolastens längd i byte.
    pub obu_size: usize,
}

impl ObuHeader {
    /// Hela OBU:ns längd i byte.
    pub fn len(&self) -> usize {
        self.header_len + self.obu_size
    }

    pub fn is_empty(&self) -> bool {
        false
    }
}

/// 5.3.1 till 5.3.3: läser huvudet på OBU:n som börjar i `data`. Utan
/// storleksfält räknas resten av `data` som OBU:n (sz = data.len()).
pub fn obu_header(data: &[u8]) -> Result<ObuHeader, Error> {
    let mut r = BitReader::new(data);
    if r.flag()? {
        return Err(Error::Invalid("obu_forbidden_bit"));
    }
    let obu_type = r.f(4)? as u8;
    let obu_extension_flag = r.flag()?;
    let obu_has_size_field = r.flag()?;
    r.f(1)?; // obu_reserved_1bit: värdet ska inte påverka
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

/// Längden i byte på OBU:n som börjar i `data`.
pub fn obu_length(data: &[u8]) -> Result<usize, Error> {
    Ok(obu_header(data)?.len())
}

/// 5.2: OBU:erna i en byteskiva i formatet med storleksfält, en hel OBU i
/// taget. Stannar vid första stället som inte går att läsa som en OBU.
pub fn split(data: &[u8]) -> Split<'_> {
    Split { data }
}

#[derive(Clone, Debug)]
pub struct Split<'a> {
    data: &'a [u8],
}

impl<'a> Split<'a> {
    /// Det som är kvar. Inte tomt efter sista OBU:n betyder skräp eller avklippt data.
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
        // En OBU är minst en byte, så det går alltid framåt.
        let (unit, rest) = self.data.split_at_checked(obu_length(self.data).ok()?)?;
        self.data = rest;
        Some(unit)
    }
}

/// B.2: delarna i en skiva där varje del har sin längd som leb128 framför sig.
/// En ström ger temporal units, en temporal unit ger frame units och en frame
/// unit ger OBU:er. Stannar vid en längd som går utanför skivan.
pub fn annexb_units(data: &[u8]) -> AnnexB<'_> {
    AnnexB { data }
}

#[derive(Clone, Debug)]
pub struct AnnexB<'a> {
    data: &'a [u8],
}

impl<'a> AnnexB<'a> {
    /// Det som är kvar. Inte tomt efter sista delen betyder skräp eller avklippt data.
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
        // Längdfältet är minst en byte, så det går alltid framåt.
        let rest = self.data.get(r.position() / 8..)?;
        let (unit, rest) = rest.split_at_checked(size)?;
        self.data = rest;
        Some(unit)
    }
}

/// B.2: alla OBU:er i en temporal unit (utan temporal_unit_size), frame unit
/// för frame unit. Varje skiva är en hel OBU och ges till [`Parser::obu_whole`].
pub fn annexb_obus(temporal_unit: &[u8]) -> AnnexBObus<'_> {
    AnnexBObus { frame_units: annexb_units(temporal_unit), obus: annexb_units(&[]) }
}

#[derive(Clone, Debug)]
pub struct AnnexBObus<'a> {
    frame_units: AnnexB<'a>,
    obus: AnnexB<'a>,
}

impl<'a> AnnexBObus<'a> {
    /// Sant när allt gick att dela upp utan rester.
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

/// AV1CodecConfigurationRecord ("av1C") ur AV1 Codec ISO Media File Format
/// Binding, avsnitt 2.3: fyra byte och sedan configOBUs.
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
    /// Bara meningsfullt när initial_presentation_delay_present är satt.
    pub initial_presentation_delay_minus_one: u8,
    /// OBU:er med storleksfält, oftast ett sekvenshuvud. Går att ge till [`split`].
    pub config_obus: &'a [u8],
}

/// Läser en av1C-ruta (innehållet, utan rutans längd och namn).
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

/// 5.11.1: en tile group, uppdelad i en byteskiva per ruta.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct TileGroup<'a> {
    /// Första rutans nummer.
    pub tg_start: usize,
    /// Sista rutans nummer.
    pub tg_end: usize,
    /// Rutorna tg_start..=tg_end i ordning. Ingen skiva är tom. Varje skiva är
    /// det init_symbol( tileSize ) ska få.
    pub tiles: Vec<&'a [u8]>,
    /// Bildens sista tile group. Då är bilden hel och referensplatserna uppdaterade.
    pub last: bool,
}

/// En läst OBU.
#[derive(Clone, Debug)]
pub enum Obu<'a> {
    /// 5.6: en ny temporal unit börjar.
    TemporalDelimiter,
    /// 5.5: sekvenshuvudet som gäller från nu. Flaggan är sann när det är det
    /// första, eller skiljer sig från det förra i något annat än
    /// operating_parameters_info (7.5).
    SequenceHeader(Arc<SequenceHeader>, bool),
    /// 5.9: ett bildhuvud. Rutorna kommer i tile groups efteråt, utom när
    /// show_existing_frame är satt: då är bilden klar med detta.
    FrameHeader(Arc<FrameHeader>),
    /// 5.10: bildhuvud och alla bildens rutor i samma OBU.
    Frame(Arc<FrameHeader>, TileGroup<'a>),
    /// 5.11: rutor till bilden som [`Parser::frame_header`] ger.
    TileGroup(TileGroup<'a>),
    /// 5.8
    Metadata(Metadata),
    /// Inget att göra: utfyllnad, tile list, reserverade sorter, kopior av
    /// bildhuvudet och OBU:er utanför operating point 0.
    Ignored,
}

/// Läser OBU:er i ordning och håller reda på läget mellan dem.
#[derive(Clone, Debug)]
pub struct Parser {
    seq: Option<Arc<SequenceHeader>>,
    state: State,
    /// Bilden som håller på att tas emot. Satt betyder SeenFrameHeader = 1.
    current: Option<Arc<FrameHeader>>,
    /// TileNum: nästa ruta som väntas.
    tile_num: usize,
    /// Bildhuvudets bitar, för att känna igen kopior (frame_header_copy).
    header_bytes: Vec<u8>,
    header_bits: usize,
    /// operatingPoint som väljs i nästa sekvenshuvud.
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

    /// Driftpunkten (operatingPoint) som ska avkodas. Gäller från nästa
    /// sekvenshuvud; finns den inte där tas den sista som finns.
    pub fn set_operating_point(&mut self, operating_point: usize) {
        self.operating_point = operating_point;
    }

    /// Efter ett hopp i strömmen: alla referensplatser blir ogiltiga och en
    /// halvt mottagen bild glöms. Sekvenshuvudet behålls.
    pub fn reset(&mut self) {
        self.state = State::new();
        self.current = None;
        self.tile_num = 0;
    }

    /// Sekvenshuvudet som gäller.
    pub fn sequence_header(&self) -> Option<&Arc<SequenceHeader>> {
        self.seq.as_ref()
    }

    /// Bilden som väntar på fler rutor, om det finns någon.
    pub fn frame_header(&self) -> Option<&Arc<FrameHeader>> {
        self.current.as_ref()
    }

    /// Referensplatserna som de är just nu.
    pub fn refs(&self) -> &[Arc<RefSlot>; NUM_REF_FRAMES] {
        &self.state.refs
    }

    /// Läser OBU:n som börjar i `data` och säger hur många byte den tog. Utan
    /// storleksfält räknas resten av `data` som OBU:n. Vid fel går längden
    /// oftast ändå att få med [`obu_length`].
    pub fn obu<'a>(&mut self, data: &'a [u8]) -> Result<(Obu<'a>, usize), Error> {
        let hdr = obu_header(data)?;
        Ok((self.unit(&data[..hdr.len()], &hdr)?, hdr.len()))
    }

    /// Läser en OBU när längden är känd utifrån (bilaga B, eller en bit ur
    /// [`split`]): `data` är precis en OBU. Finns storleksfältet ändå ska det
    /// stämma med längden.
    pub fn obu_whole<'a>(&mut self, data: &'a [u8]) -> Result<Obu<'a>, Error> {
        let hdr = obu_header(data)?;
        if hdr.len() != data.len() {
            return Err(Error::Invalid("obu_size"));
        }
        self.unit(data, &hdr)
    }

    /// 7.20 på huvudnivå för en bild som inte blev hel: platserna i
    /// refresh_frame_flags får bildens värden och bilden räknas som klar.
    /// Behövs bara för att laga en trasig bild. Gör ingenting (och ger falskt)
    /// om `header` inte är bilden som väntar på rutor, till exempel för att
    /// den redan är klar.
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

    /// Sant om OBU:n som börjar i `data` gör att bilden som väntar på rutor
    /// räknas som förlorad: en ny temporal unit eller ett nytt bildhuvud. Den
    /// som vill laga bilden anropar [`Parser::end_frame`] först.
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

    /// drop_obu() i 5.3.1: OBU:n hör till ett lager utanför driftpunkten.
    fn dropped(&self, hdr: &ObuHeader) -> bool {
        let idc = self.seq.as_ref().map_or(0, |seq| u32::from(seq.operating_point_idc_selected));
        if hdr.obu_type == OBU_SEQUENCE_HEADER || hdr.obu_type == OBU_TEMPORAL_DELIMITER || idc == 0 || !hdr.obu_extension_flag {
            return false;
        }
        (idc >> hdr.temporal_id) & 1 == 0 || (idc >> (hdr.spatial_id + 8)) & 1 == 0
    }

    /// 5.3.1: `data` är precis en OBU.
    fn unit<'a>(&mut self, data: &'a [u8], hdr: &ObuHeader) -> Result<Obu<'a>, Error> {
        let payload = &data[hdr.header_len..];
        if self.dropped(hdr) {
            return Ok(Obu::Ignored);
        }
        match hdr.obu_type {
            OBU_SEQUENCE_HEADER => self.sequence_header_obu(payload),
            OBU_TEMPORAL_DELIMITER => {
                // SeenFrameHeader = 0. En bild som inte blev hel är förlorad.
                self.abandon();
                Ok(Obu::TemporalDelimiter)
            }
            // En kopia av huvudet (frame_header_copy) tillför inget. Kommer den
            // utan sitt original, eller när bilden redan är klar, går den inte
            // att använda: rutorna före den saknas ändå.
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
            // OBU_FRAME är i8 i consts.rs.
            t if i16::from(t) == i16::from(OBU_FRAME) => {
                // 5.10
                let (header, header_bytes) = self.frame_header_obu(payload, hdr, true)?;
                let tiles = self.tile_group_obu(&payload[header_bytes..], true)?;
                Ok(Obu::Frame(header, tiles))
            }
            // Tile list (bilaga D stöds inte), utfyllnad och reserverade sorter.
            _ => Ok(Obu::Ignored),
        }
    }

    /// 5.5
    fn sequence_header_obu<'a>(&mut self, payload: &[u8]) -> Result<Obu<'a>, Error> {
        let mut r = BitReader::new(payload);
        let mut new = header::sequence_header_obu(&mut r)?;
        r.trailing_bits(payload.len() * 8 - r.position())?;
        // choose_operating_point(): den som är vald, eller den sista som finns.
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

    /// Sant när nyttolasten börjar med samma bitar som bildhuvudet som gäller.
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

    /// En bild som väntade på rutor blir aldrig klar: platserna den skulle
    /// ha skrivit till har inte längre det strömmen räknar med.
    fn abandon(&mut self) {
        if let Some(current) = self.current.take() {
            header::invalidate(&mut self.state, current.refresh_frame_flags);
        }
    }

    /// 5.9.1 för ett nytt bildhuvud. Ger huvudet och hur många byte av
    /// nyttolasten det tog (med byte_alignment när det är en OBU_FRAME).
    fn frame_header_obu(&mut self, payload: &[u8], hdr: &ObuHeader, frame_obu: bool) -> Result<(Arc<FrameHeader>, usize), Error> {
        // Krav: SeenFrameHeader är 0 här. Annars blev förra bilden aldrig hel.
        self.abandon();
        let seq = self.seq.clone().ok_or(Error::NoSequenceHeader)?;
        let mut r = BitReader::new(payload);
        let mut work = self.state.clone();
        let mut refresh = None;
        let read: Result<(FrameHeader, usize), Error> = (|| {
            let h = header::uncompressed_header(&mut r, &seq, &mut work, hdr.temporal_id, hdr.spatial_id, &mut refresh)?;
            let header_bits = r.position();
            if frame_obu {
                // Krav i 6.8.2.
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
                // Bilden är förlorad. Vet vi vilka platser den skulle ha skrivit
                // till så gäller det huvudet sa om platserna, och de blir ogiltiga.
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

    /// 5.11.1: delar upp nyttolasten i en skiva per ruta.
    fn tile_group_obu<'a>(&mut self, payload: &'a [u8], frame_obu: bool) -> Result<TileGroup<'a>, Error> {
        let Some(h) = self.current.clone() else { return Err(Error::Invalid("tile group utan bildhuvud")) };
        let num_tiles = h.tile_cols * h.tile_rows;
        let mut r = BitReader::new(payload);
        let mut tile_start_and_end_present_flag = false;
        if num_tiles > 1 {
            tile_start_and_end_present_flag = r.flag()?;
        }
        // Krav i 6.10.1.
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
        // Krav i 6.10.1: rutorna kommer i ordning och ingen saknas.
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
                // En tom ruta går inte att avkoda (8.2.4 kräver minst en byte).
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
            // decode_frame_wrapup() på huvudnivå, SeenFrameHeader = 0.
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
        // 4.10.6: de n bitarna är talets lägsta bitar.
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
        // 4.10.7, exemplet med n = 5: 00 01 10 110 111.
        let mut r = BitReader::new(&[0b0001_1011, 0b0111_0000]);
        let values: Vec<u32> = (0..5).map(|_| r.ns(5).unwrap()).collect();
        assert_eq!(values, [0, 1, 2, 3, 4]);
        assert_eq!(r.position(), 12);
        // En potens av två är vanliga bitar, och n = 1 tar inga bitar alls.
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
            // Alla mönster med w bitar: samma värde ska alltid komma ur samma kod.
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
            // Kraft-summan är 1: koden är fullständig och inget värde saknas.
            let total: u32 = codes.iter().map(|code| 1 << (w as usize - code.unwrap().1)).sum();
            assert_eq!(total, 1 << w, "n = {n}");
        }
    }

    #[test]
    fn uvlc_och_le() {
        // 1 -> 0, 010 -> 1, 011 -> 2, 00100 -> 3
        let mut r = BitReader::new(&[0b1010_0110, 0b0100_0000]);
        assert_eq!([r.uvlc(), r.uvlc(), r.uvlc(), r.uvlc()], [Ok(0), Ok(1), Ok(2), Ok(3)]);
        // 32 nollor eller fler ger största värdet, och läsningen fortsätter till ettan.
        let mut r = BitReader::new(&[0, 0, 0, 0, 0b0100_0000]);
        assert_eq!(r.uvlc(), Ok(u32::MAX));
        assert_eq!(r.position(), 34);
        // 31 nollor: det största som går att skriva ut.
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
        // Onödigt långa kodningar är tillåtna.
        assert_eq!(read(&[0x81, 0x80, 0x80, 0x00]), Ok((1, 4)));
        assert_eq!(read(&[0xff, 0xff, 0xff, 0xff, 0x0f]), Ok((u32::MAX, 5)));
        assert_eq!(read(&[0xff, 0xff, 0xff, 0xff, 0x8f, 0x80, 0x80, 0x00]), Ok((u32::MAX, 8)));
        // Mer än 32 bitar, eller en åttonde byte som vill fortsätta, är förbjudet.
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
        // Temporal delimiter med storleksfält.
        let hdr = obu_header(&[0x12, 0x00, 0xaa]).unwrap();
        assert_eq!((hdr.obu_type, hdr.header_len, hdr.obu_size, hdr.len()), (OBU_TEMPORAL_DELIMITER, 2, 0, 2));
        // Förlängning: temporal_id 5, spatial_id 2. Utan storleksfält är resten nyttolast.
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
        // Bilaga B: längd, del, längd, del. En längd utanför skivan stoppar.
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
        // Två frame units: den första med två OBU:er, den andra med en.
        let unit = [5, 2, 0x10, 0x00, 1, 0x18, 3, 2, 0x20, 0x77];
        let mut obus = annexb_obus(&unit);
        assert_eq!(obus.next(), Some(&unit[2..4]));
        assert_eq!(obus.next(), Some(&unit[5..6]));
        assert_eq!(obus.next(), Some(&unit[8..10]));
        assert_eq!(obus.next(), None);
        assert!(obus.is_clean());
        // En OBU som säger sig vara längre än sin frame unit.
        let mut obus = annexb_obus(&[3, 9, 0x10, 0x00]);
        assert_eq!(obus.next(), None);
        assert!(!obus.is_clean());
    }

    #[test]
    fn av1c_falten() {
        // Profil 2, nivå 13, hög nivågrupp, 12 bitar, 4:2:2, fördröjning 4.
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
