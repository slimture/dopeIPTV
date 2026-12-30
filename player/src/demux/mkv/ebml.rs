//! EBML (RFC 8794): elements with name, length and content.

/// What is here is not EBML.
#[derive(Debug)]
pub struct Bad;

/// `None` means that more bytes are needed.
type Read<T> = Result<Option<T>, Bad>;

/// The name of the element, with the length bit kept, and how many bytes it took.
pub fn id(d: &[u8]) -> Read<(u32, usize)> {
    let Some(&first) = d.first() else { return Ok(None) };
    let length = first.leading_zeros() as usize + 1;
    if length > 4 {
        return Err(Bad);
    }
    let Some(bytes) = d.get(..length) else { return Ok(None) };
    Ok(Some((bytes.iter().fold(0, |v, &b| v << 8 | u32::from(b)), length)))
}

/// A number without the length bit. `None` as the number when all bits are ones: unknown length.
pub fn vint(d: &[u8]) -> Read<(Option<u64>, usize)> {
    let Some(&first) = d.first() else { return Ok(None) };
    let length = first.leading_zeros() as usize + 1;
    if length > 8 {
        return Err(Bad);
    }
    let Some(bytes) = d.get(..length) else { return Ok(None) };
    let mask = (1u64 << (7 * length)) - 1;
    let value = bytes.iter().fold(0, |v, &b| v << 8 | u64::from(b)) & mask;
    Ok(Some(((value != mask).then_some(value), length)))
}

/// The elements in content that has already been fetched. Ends at the first error.
pub struct Elements<'a>(pub &'a [u8]);

impl<'a> Iterator for Elements<'a> {
    type Item = (u32, &'a [u8]);

    fn next(&mut self) -> Option<Self::Item> {
        let (id, a) = id(self.0).ok()??;
        let (size, b) = vint(&self.0[a..]).ok()??;
        let rest = &self.0[a + b..];
        let (data, rest) = rest.split_at_checked(usize::try_from(size?).ok()?)?;
        self.0 = rest;
        Some((id, data))
    }
}

/// `None` for empty numbers: then the default of the element applies.
pub fn uint(d: &[u8]) -> Option<u64> {
    (1..=8).contains(&d.len()).then(|| d.iter().fold(0, |v, &b| v << 8 | u64::from(b)))
}

pub fn int(d: &[u8]) -> Option<i64> {
    let value = uint(d)?;
    let unused = 64 - 8 * d.len() as u32;
    Some(((value << unused) as i64) >> unused)
}

pub fn float(d: &[u8]) -> Option<f64> {
    match d.len() {
        4 => Some(f32::from_be_bytes(d.try_into().ok()?).into()),
        8 => Some(f64::from_be_bytes(d.try_into().ok()?)),
        _ => None,
    }
}

/// Text can be padded with zeros.
pub fn text(d: &[u8]) -> Option<String> {
    let end = d.iter().position(|&b| b == 0).unwrap_or(d.len());
    (end > 0).then(|| String::from_utf8_lossy(&d[..end]).into_owned())
}

/// Is the checksum right, if there is one? It comes first in that case.
pub fn intact(d: &[u8]) -> bool {
    let [0xbf, 0x84, a, b, c, e, rest @ ..] = d else { return true };
    let crc = rest.iter().fold(!0u32, |crc, &byte| {
        (0..8).fold(crc ^ u32::from(byte), |c, _| if c & 1 != 0 { c >> 1 ^ 0xedb8_8320 } else { c >> 1 })
    });
    !crc == u32::from_le_bytes([*a, *b, *c, *e])
}
