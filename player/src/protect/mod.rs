//! Which protection a stream has: the system, the names of the keys, what the system needs in order
//! to ask for them (`pssh`) and where the license is. Here only what the playlists and the files say
//! is read. Decrypting is someone else's job: `demux::mp4` for ClearKey, `widevine` for Widevine
//! on Android, and for FairPlay the system's own part in the phone.
//!
//! After ISO 23001-7 (`pssh`, `tenc`, `cenc:default_KID`), the DASH-IF guidelines for
//! content protection (`Laurl`), RFC 8216 (`KEYFORMAT`) and the W3C format for `cenc`.
pub mod json;
pub mod license;
pub(crate) mod vault;
#[doc(hidden)]
pub mod widevine;

use std::fmt;
pub use license::License;
pub use vault::{Licensing, Outcome, Vault};

/// The name of a key.
pub type Id = [u8; 16];

/// A `pssh` is a few hundred bytes. Larger than this it is broken.
const MOST_PSSH: usize = 64 << 10;
const MOST_IDS: usize = 1000;

/// The numbers are the same in C and never change: they are bits, because a stream can have several.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
#[repr(u32)]
pub enum System {
    ClearKey = 1,
    Widevine = 2,
    PlayReady = 4,
    FairPlay = 8,
    /// Something we do not recognize.
    Unknown = 16,
    /// Only the names of the keys, for any system.
    Common = 32,
}

impl System {
    const ALL: [Self; 6] = [Self::ClearKey, Self::Widevine, Self::PlayReady, Self::FairPlay, Self::Unknown, Self::Common];

    pub fn of(id: &Id) -> Self {
        match u128::from_be_bytes(*id) {
            0xe2719d58_a985_b3c9_781a_b030af78d30e => Self::ClearKey,
            0x1077efec_c0b2_4d02_ace3_3c1e52e2fb4b => Self::Common,
            0xedef8ba9_79d6_4ace_a3c8_27dcd51d21ed => Self::Widevine,
            0x9a04f079_9840_4286_ab92_e65be0885f95 => Self::PlayReady,
            0x94ce86fb_07ff_4f43_adb8_93d2fa968ca2 => Self::FairPlay,
            _ => Self::Unknown,
        }
    }

    /// `urn:uuid:…` in DASH and HLS, and the names used in HLS, Android and Kodi.
    pub fn named(name: &str) -> Option<Self> {
        let name = name.trim().to_ascii_lowercase();
        if let Some(id) = name.strip_prefix("urn:uuid:") {
            return Some(id_of(id).map_or(Self::Unknown, |id| Self::of(&id)));
        }
        Some(match &name[..] {
            "org.w3.clearkey" | "clearkey" => Self::ClearKey,
            "com.widevine.alpha" | "com.widevine" | "widevine" => Self::Widevine,
            "com.microsoft.playready" | "com.microsoft.playready.recommendation" | "playready" => Self::PlayReady,
            "com.apple.streamingkeydelivery" | "com.apple.fps" | "com.apple.fps.1_0" | "fairplay" => Self::FairPlay,
            _ => return None,
        })
    }

    pub fn name(self) -> &'static str {
        match self {
            Self::ClearKey => "ClearKey",
            Self::Widevine => "Widevine",
            Self::PlayReady => "PlayReady",
            Self::FairPlay => "FairPlay",
            Self::Unknown => "an unknown protection",
            Self::Common => "Common Encryption",
        }
    }
}

/// Several systems at once.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub struct Systems(u32);

impl Systems {
    pub fn add(&mut self, system: System) {
        self.0 |= system as u32;
    }

    pub fn has(self, system: System) -> bool {
        self.0 & system as u32 != 0
    }

    /// As in C.
    pub fn bits(self) -> u32 {
        self.0
    }

    /// Only those whose name we know and that we cannot open ourselves.
    pub fn foreign(self) -> Self {
        Self(self.0 & (System::Widevine as u32 | System::PlayReady as u32 | System::FairPlay as u32))
    }

    pub fn is_empty(self) -> bool {
        self.0 == 0
    }
}

impl FromIterator<System> for Systems {
    fn from_iter<T: IntoIterator<Item = System>>(all: T) -> Self {
        let mut out = Self::default();
        all.into_iter().for_each(|s| out.add(s));
        out
    }
}

/// "Widevine", "Widevine and PlayReady".
impl fmt::Display for Systems {
    fn fmt(&self, f: &mut fmt::Formatter) -> fmt::Result {
        let names: Vec<_> = System::ALL.into_iter().filter(|s| self.has(*s)).map(System::name).collect();
        match &names[..] {
            [] => f.write_str("an unknown protection"),
            [one] => f.write_str(one),
            [first @ .., last] => write!(f, "{} and {last}", first.join(", ")),
        }
    }
}

/// A protection, the way the stream describes it.
#[derive(Clone, PartialEq, Eq)]
pub struct Protection {
    pub system: System,
    pub ids: Vec<Id>,
    /// The whole box, with its header: that is how Android wants it. Empty when it is missing.
    pub pssh: Vec<u8>,
    /// The address of the license server. For FairPlay the link that starts with `skd://`.
    pub address: Option<String>,
}

/// The address can be secret, so it is not shown.
impl fmt::Debug for Protection {
    fn fmt(&self, f: &mut fmt::Formatter) -> fmt::Result {
        write!(f, "{:?}({} keys, pssh {}, address {})", self.system, self.ids.len(), self.pssh.len(), self.address.is_some())
    }
}

impl Protection {
    pub fn new(system: System) -> Self {
        Self { system, ids: Vec::new(), pssh: Vec::new(), address: None }
    }

    /// From a whole `pssh` box.
    pub fn from_pssh(data: &[u8]) -> Option<Self> {
        let size = u32::from_be_bytes(*data.first_chunk()?) as usize;
        if data.len() > MOST_PSSH || size > data.len() || data.get(4..8)? != b"pssh" {
            return None;
        }
        let data = &data[..size];
        let version = *data.get(8)?;
        let mut this = Self::new(System::of(data.get(12..28)?.first_chunk()?));
        if version > 0 {
            let count = u32::from_be_bytes(*data.get(28..)?.first_chunk()?) as usize;
            let ids = data.get(32..32 + count.checked_mul(16).filter(|_| count <= MOST_IDS)?)?;
            this.ids = ids.as_chunks().0.to_vec();
        }
        this.pssh = data.to_vec();
        Some(this)
    }

    /// What a system's own data is when it lies without a box, as in `mspr:pro`.
    pub fn from_data(system: System, id: Id, data: &[u8]) -> Self {
        let mut this = Self::new(system);
        if data.len() + 32 <= MOST_PSSH {
            let head = [&(data.len() as u32 + 32).to_be_bytes()[..], b"pssh\0\0\0\0", &id, &(data.len() as u32).to_be_bytes()];
            this.pssh = head.concat();
            this.pssh.extend_from_slice(data);
        }
        this
    }
}

/// Sixteen bytes as hex digits, with or without dashes.
pub fn id_of(text: &str) -> Option<Id> {
    let text = text.trim();
    let digits: Vec<u8> = text.bytes().filter(|&b| b != b'-').take(33).collect();
    if digits.len() != 32 || !digits.iter().all(u8::is_ascii_hexdigit) {
        return None;
    }
    u128::from_str_radix(std::str::from_utf8(&digits).ok()?, 16).ok().map(u128::to_be_bytes)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn systemen_efter_nummer_och_namn() {
        for (name, system) in [
            ("urn:uuid:EDEF8BA9-79D6-4ACE-A3C8-27DCD51D21ED", System::Widevine), ("urn:uuid:9a04f079-9840-4286-ab92-e65be0885f95", System::PlayReady),
            ("urn:uuid:94ce86fb-07ff-4f43-adb8-93d2fa968ca2", System::FairPlay), ("urn:uuid:e2719d58-a985-b3c9-781a-b030af78d30e", System::ClearKey),
            ("urn:uuid:1077efec-c0b2-4d02-ace3-3c1e52e2fb4b", System::Common), ("urn:uuid:00", System::Unknown),
            ("com.apple.streamingkeydelivery", System::FairPlay), ("com.widevine.alpha", System::Widevine), ("com.microsoft.playready", System::PlayReady),
            ("org.w3.clearkey", System::ClearKey),
        ] {
            assert_eq!(System::named(name), Some(system), "{name}");
        }
        assert_eq!(System::named("identity"), None);
        let all: Systems = [System::FairPlay, System::Widevine, System::ClearKey].into_iter().collect();
        assert_eq!((all.to_string(), all.foreign().to_string(), all.bits()), ("ClearKey, Widevine and FairPlay".into(), "Widevine and FairPlay".into(), 11));
        assert!(Systems::from_iter([System::Unknown, System::Common, System::ClearKey]).foreign().is_empty());
    }

    #[test]
    fn pssh_med_och_utan_namn() {
        let widevine = 0xedef8ba9_79d6_4ace_a3c8_27dcd51d21ed_u128.to_be_bytes();
        let old = Protection::from_data(System::Widevine, widevine, b"abc");
        assert_eq!(Protection::from_pssh(&old.pssh), Some(old.clone()));
        let common = 0x1077efec_c0b2_4d02_ace3_3c1e52e2fb4b_u128.to_be_bytes();
        let new = [&68u32.to_be_bytes()[..], b"pssh\x01\0\0\0", &common, &2u32.to_be_bytes(), &[1; 16], &[2; 16], &0u32.to_be_bytes()].concat();
        // What lies after the box does not belong to it.
        let new = Protection::from_pssh(&[&new[..], b"mer"].concat()).unwrap();
        assert_eq!((new.system, new.ids, new.pssh.len()), (System::Common, vec![[1; 16], [2; 16]], 68));
        for end in 0..old.pssh.len() {
            assert_eq!(Protection::from_pssh(&old.pssh[..end]), None);
        }
        // More keys than there is room for.
        let wild = [&32u32.to_be_bytes()[..], b"pssh\x01\0\0\0", &common, &u32::MAX.to_be_bytes()].concat();
        assert_eq!(Protection::from_pssh(&wild), None);
        let secret = Protection { address: Some("https://server/hemlig".into()), ..old };
        assert!(!format!("{secret:?}").contains("hemlig") && !format!("{secret:?}").contains("server"));
    }
}
