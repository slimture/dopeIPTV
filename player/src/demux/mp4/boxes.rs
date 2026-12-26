//! Lådorna i en MP4-fil (ISO 14496-12, kapitel 4): längd, namn och innehåll.

pub type Kind = [u8; 4];

/// Det som ligger här är inte en låda.
#[derive(Debug)]
pub struct Bad;

pub struct Head {
    pub kind: Kind,
    /// Så långt är huvudet.
    pub header: usize,
    /// Hela längden. Saknas när lådan räcker till filens slut.
    pub size: Option<u64>,
}

impl Head {
    /// Namnen på den översta nivån är vanliga tecken. Annars är det skräp.
    pub fn is_plausible(&self) -> bool {
        self.kind.iter().all(|b| matches!(b, 0x20..=0x7e | 0xa9))
    }
}

/// `None` betyder att det behövs fler bytes.
pub fn head(d: &[u8]) -> Result<Option<Head>, Bad> {
    let Some((first, rest)) = d.split_at_checked(8) else { return Ok(None) };
    let kind = [first[4], first[5], first[6], first[7]];
    let (header, size) = match u32::from_be_bytes([first[0], first[1], first[2], first[3]]) {
        0 => (8, None),
        1 => {
            let Some(size) = rest.first_chunk() else { return Ok(None) };
            (16, Some(u64::from_be_bytes(*size)))
        }
        size => (8, Some(size.into())),
    };
    if size.is_some_and(|s| s < header as u64) {
        return Err(Bad);
    }
    Ok(Some(Head { kind, header, size }))
}

/// Lådorna i ett innehåll som redan är hämtat. Tar slut vid första felet.
pub struct Boxes<'a>(pub &'a [u8]);

impl<'a> Iterator for Boxes<'a> {
    type Item = (Kind, &'a [u8]);

    fn next(&mut self) -> Option<Self::Item> {
        let head = head(self.0).ok()??;
        let size = head.size.map_or(Some(self.0.len()), |s| usize::try_from(s).ok())?;
        let (this, rest) = self.0.split_at_checked(size)?;
        self.0 = rest;
        Some((head.kind, &this[head.header..]))
    }
}

pub fn find<'a>(data: &'a [u8], kind: &Kind) -> Option<&'a [u8]> {
    Boxes(data).find(|b| b.0 == *kind).map(|b| b.1)
}

/// Tal och bitar i tur och ordning. Allt ger `None` när innehållet är för kort.
#[derive(Clone, Copy)]
pub struct Fields<'a>(pub &'a [u8]);

impl<'a> Fields<'a> {
    /// En låda med version och flaggor först.
    pub fn full(data: &'a [u8]) -> Option<(u8, u32, Self)> {
        let mut fields = Self(data);
        let word = fields.u32()?;
        Some(((word >> 24) as u8, word & 0xff_ffff, fields))
    }

    pub fn take(&mut self, count: usize) -> Option<&'a [u8]> {
        let (data, rest) = self.0.split_at_checked(count)?;
        self.0 = rest;
        Some(data)
    }

    /// Ett tal på högst åtta bytes.
    pub fn uint(&mut self, bytes: usize) -> Option<u64> {
        Some(self.take(bytes)?.iter().fold(0, |v, &b| v << 8 | u64::from(b)))
    }

    pub fn u8(&mut self) -> Option<u8> {
        self.uint(1).map(|v| v as u8)
    }

    pub fn u16(&mut self) -> Option<u16> {
        self.uint(2).map(|v| v as u16)
    }

    pub fn u32(&mut self) -> Option<u32> {
        self.uint(4).map(|v| v as u32)
    }

    pub fn u64(&mut self) -> Option<u64> {
        self.uint(8)
    }

    /// Tider är fyra bytes i version 0 och åtta i version 1.
    pub fn time(&mut self, version: u8) -> Option<u64> {
        self.uint(if version == 0 { 4 } else { 8 })
    }
}
