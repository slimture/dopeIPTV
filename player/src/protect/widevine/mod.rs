//! Widevine on Android: the system has the keys, and decrypts and decodes the protected parts for us.
//! We do the rest: fetch the license (`net::license`), read the file, keep the time and choose
//! which picture to show when.
//!
//! Everything goes through the NDK, so the app needs no Java of its own for it. Written after the
//! header files and source of AOSP, see `ndk`.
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

/// How the system's library is reached. If it is missing there is no Widevine.
pub type Maker = Arc<dyn Fn() -> Result<Arc<Ndk>, String> + Send + Sync>;

/// How a packet is encrypted, when it is the system that is to decrypt it.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Seal {
    /// Where the session with the key is, or will be.
    pub vault: Vault,
    pub id: Id,
    pub iv: Id,
    /// AES in a chain, otherwise with a counter.
    pub chained: bool,
    /// This many blocks encrypted and clear, alternately. Zero is everything.
    pub pattern: (u32, u32),
    /// Clear and encrypted bytes alternately. Together the whole packet.
    pub parts: Vec<(u32, u32)>,
}

/// The names of the keys in Widevine's own part of `pssh`, which is protobuf: field 2, one per key.
pub(crate) fn ids(pssh: &[u8]) -> Vec<Id> {
    const MOST: usize = 1000;
    // Size, name, version and system. Version 1 has its names before, and those we already have.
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
