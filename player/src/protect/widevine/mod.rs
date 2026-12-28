//! Widevine på Android: systemet har nycklarna, och låser upp och avkodar det låsta åt oss.
//! Vi sköter resten: hämtar licensen (`net::license`), läser filen, håller tiden och väljer
//! vilken bild som ska visas när.
//!
//! Allt går genom NDK:n, så appen behöver ingen egen Java för det. Skrivet efter AOSP:s
//! huvudfiler och källa, se `ndk`.
pub mod drm;
pub mod form;
pub mod line;
pub mod ndk;
pub mod stage;

use super::{Id, Vault};
pub use drm::{Module, Session, Trouble};
pub use ndk::Ndk;
pub use stage::Stage;
use std::sync::Arc;

/// Hur systemets bibliotek nås. Saknas det finns inget Widevine.
pub type Maker = Arc<dyn Fn() -> Result<Arc<Ndk>, String> + Send + Sync>;

/// Hur ett paket är låst, när det är systemet som ska låsa upp det.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Seal {
    /// Där sessionen med nyckeln finns, eller kommer.
    pub vault: Vault,
    pub id: Id,
    pub iv: Id,
    /// AES i en kedja, annars med räknare.
    pub chained: bool,
    /// Så många block låsta och öppna, om vartannat. Noll är allt.
    pub pattern: (u32, u32),
    /// Öppna och låsta byte om vartannat. Tillsammans hela paketet.
    pub parts: Vec<(u32, u32)>,
}

/// Namnen på nycklarna i Widevines egen del av `pssh`, som är protobuf: fält 2, ett per nyckel.
pub(crate) fn ids(pssh: &[u8]) -> Vec<Id> {
    const MOST: usize = 1000;
    // Storlek, namn, version och system. Version 1 har sina namn före, och dem har vi redan.
    let version = pssh.get(8).copied();
    let Some(mut data) = pssh.get(32..).filter(|_| version == Some(0)) else { return Vec::new() };
    let mut out = Vec::new();
    let number = |data: &mut &[u8]| {
        let mut value = 0u64;
        for at in 0..10 {
            let (&byte, rest) = data.split_first()?;
            *data = rest;
            value |= u64::from(byte & 127) << (7 * at);
            if byte < 128 {
                return Some(value);
            }
        }
        None
    };
    while out.len() < MOST {
        let Some(tag) = number(&mut data) else { break };
        let size = match tag & 7 {
            0 => number(&mut data).map(|_| 0),
            1 => Some(8),
            2 => number(&mut data).and_then(|n| usize::try_from(n).ok()),
            5 => Some(4),
            _ => None,
        };
        let Some((part, rest)) = size.and_then(|s| data.split_at_checked(s)) else { break };
        if tag == 2 << 3 | 2 {
            out.extend(part.try_into().ok().map(|id: Id| id));
        }
        data = rest;
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::protect::{Protection, System};

    #[test]
    fn namnen_i_widevines_egen_del() {
        let data = [&[0x08, 1, 0x12, 16][..], &[7; 16], &[0x12, 16], &[8; 16], &[0x12, 3, 1, 2, 3, 0x22, 2, 9, 9, 0x48, 0xe3, 0xdc, 0x95, 0x9b, 6]].concat();
        let pssh = Protection::from_data(System::Widevine, drm::SYSTEM, &data).pssh;
        assert_eq!(ids(&pssh), [[7; 16], [8; 16]]);
        for end in 0..pssh.len() {
            assert!(ids(&pssh[..end]).len() <= 2);
        }
        assert!(ids(&[&[0; 32][..], &[0xff; 40]].concat()).is_empty());
    }
}
