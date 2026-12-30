//! Encrypted samples (ISO 23001-7). The key comes from outside; this only says how it is used.
use super::boxes::{Boxes, Fields, Kind, find};
use crate::demux::keys::Keys;
use crate::net::aes::{Cbc, Ctr};
use crate::protect::widevine::Seal;
use crate::protect::{Protection, System};
use std::sync::Arc;

const BLOCK: usize = 16;
/// This many `pssh` are read from the same header.
const MOST_BOXES: usize = 32;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Scheme {
    /// Counter, everything or a pattern of blocks.
    Cenc,
    Cens,
    /// Chain, everything or a pattern of blocks.
    Cbc1,
    Cbcs,
}

/// How a sample is encrypted: `tenc`, or a group with the name `seig`.
#[derive(Debug, Clone, PartialEq, Eq)]
struct Lock {
    id: [u8; 16],
    protected: bool,
    /// This many blocks encrypted and this many clear, alternating.
    crypt: usize,
    skip: usize,
    /// Each sample has this many bytes of its own.
    own: usize,
    iv: [u8; 16],
}

/// What the track says about its encryption.
pub struct Guard {
    scheme: Scheme,
    usual: Arc<Lock>,
    groups: Vec<Arc<Lock>>,
    /// For the samples in `moov`.
    pub table: Secrets,
}

/// What is needed to decrypt a sample.
#[derive(Clone)]
pub struct Secret {
    scheme: Scheme,
    lock: Arc<Lock>,
    iv: [u8; 16],
    /// Bytes that are clear and encrypted, alternating. Empty when everything is encrypted.
    parts: Vec<(u16, u32)>,
}

/// The samples in a table or a fragment.
#[derive(Clone, Default)]
pub struct Secrets {
    each: Arc<Vec<Option<Secret>>>,
    /// Applies to all, when nothing is stated about each one.
    all: Option<Secret>,
}

impl Secrets {
    /// `None` when it is not stated how the sample is encrypted.
    pub fn get(&self, at: u32) -> Option<&Secret> {
        self.all.as_ref().or_else(|| self.each.get(at as usize)?.as_ref())
    }
}

fn lock(data: &[u8]) -> Option<Lock> {
    let mut fields = Fields(data);
    fields.u8()?;
    let pattern = usize::from(fields.u8()?);
    let protected = fields.u8()? != 0;
    let own = usize::from(fields.u8()?);
    let id = *fields.take(16)?.first_chunk()?;
    let mut iv = [0; 16];
    if protected && own == 0 {
        let size = usize::from(fields.u8()?);
        iv.get_mut(..size)?.copy_from_slice(fields.take(size)?);
    }
    matches!(own, 0 | 8 | 16).then_some(Lock { id, protected, crypt: pattern >> 4, skip: pattern & 15, own, iv })
}

/// The groups in `sgpd` with the name `seig`.
fn groups(data: &[u8]) -> Vec<Arc<Lock>> {
    let mut out = Vec::new();
    for (_, d) in Boxes(data).filter(|b| &b.0 == b"sgpd") {
        let Some((version, _, mut fields)) = Fields::full(d) else { continue };
        if fields.take(4) != Some(b"seig") {
            continue;
        }
        let length = if version >= 1 { fields.u32().unwrap_or(0) } else { 20 };
        if version >= 2 {
            fields.u32();
        }
        for _ in 0..fields.u32().unwrap_or(0) {
            let length = if length == 0 { fields.u32() } else { Some(length) };
            let Some(entry) = length.and_then(|l| fields.take(l as usize)).and_then(lock) else { break };
            out.push(Arc::new(entry));
        }
    }
    out
}

/// The names of the keys to the tracks in `moov`, according to `tenc`. Also for systems we do not
/// support.
fn ids(moov: &[u8]) -> Vec<[u8; 16]> {
    let mut out = Vec::new();
    for (_, trak) in Boxes(moov).filter(|b| &b.0 == b"trak") {
        let inside = |data, path: &[&Kind]| path.iter().try_fold(data, |d, kind| find(d, kind));
        let Some(stsd) = inside(trak, &[b"mdia", b"minf", b"stbl", b"stsd"]).and_then(|s| s.get(8..)) else { continue };
        for (kind, entry) in Boxes(stsd) {
            // This much comes before the boxes in a description of picture, audio and text.
            let skip: &[usize] = if &kind == b"encv" { &[78] } else { &[28, 44, 64, 8] };
            let sinf = skip.iter().find_map(|s| find(entry.get(*s..)?, b"sinf"));
            let tenc = sinf.and_then(|s| inside(s, &[b"schi", b"tenc"])).and_then(|t| lock(t.get(4..)?));
            if let Some(lock) = tenc.filter(|l| l.protected && !out.contains(&l.id)) {
                out.push(lock.id);
            }
        }
    }
    out
}

/// The keys that the tracks in `moov` need, also those that only some of the samples point to.
pub fn needs(moov: &[u8]) -> Vec<[u8; 16]> {
    let mut out = ids(moov);
    for (_, trak) in Boxes(moov).filter(|b| &b.0 == b"trak") {
        let stbl = [b"mdia", b"minf", b"stbl"].iter().try_fold(trak, |d, kind| find(d, kind));
        out.extend(stbl.iter().flat_map(|s| groups(s)).filter(|l| l.protected).map(|l| l.id));
    }
    out
}

/// The keys that a fragment needs, when the tracks are encrypted the way `guards` says.
pub fn needs_here<'a>(moof: &[u8], guards: impl Iterator<Item = &'a Guard>) -> Vec<[u8; 16]> {
    let groups = Boxes(moof).filter(|b| &b.0 == b"traf").flat_map(|(_, traf)| groups(traf));
    let usual = guards.filter(|g| g.usual.protected).map(Guard::key);
    groups.filter(|l| l.protected).map(|l| l.id).chain(usual).collect()
}

/// The protections and the keys in the beginning of a fragmented file.
pub fn of_head(head: &[u8]) -> (Vec<Protection>, Vec<[u8; 16]>) {
    find(head, b"moov").map(|moov| (protections(moov), needs(moov))).unwrap_or_default()
}

/// How the file is encrypted: `pssh` for each system, and the keys that the tracks say they need.
pub fn protections(data: &[u8]) -> Vec<Protection> {
    let whole = |body: &[u8]| [&(body.len() as u32 + 8).to_be_bytes()[..], b"pssh", body].concat();
    let boxes = Boxes(data).filter(|b| &b.0 == b"pssh").take(MOST_BOXES);
    let mut out: Vec<_> = boxes.filter_map(|(_, body)| Protection::from_pssh(&whole(body))).collect();
    let ids = ids(data);
    if !ids.is_empty() {
        out.push(Protection { ids, ..Protection::new(System::Common) });
    }
    out
}

impl Guard {
    /// `sinf` belongs to the description. If `tenc` is missing it is another system.
    pub fn new(sinf: &[u8]) -> Option<Self> {
        let scheme = match find(sinf, b"schm")?.get(4..8)? {
            b"cenc" => Scheme::Cenc,
            b"cens" => Scheme::Cens,
            b"cbc1" => Scheme::Cbc1,
            b"cbcs" => Scheme::Cbcs,
            _ => return None,
        };
        let usual = lock(find(find(sinf, b"schi")?, b"tenc")?.get(4..)?)?;
        Some(Self { scheme, usual: Arc::new(usual), groups: Vec::new(), table: Secrets::default() })
    }

    pub fn can_open(&self, keys: &Keys) -> bool {
        !self.usual.protected || keys.get(&self.usual.id).is_some() || keys.session(&self.usual.id).is_some()
    }

    /// True when it is the system that decrypts the track. Then the clear samples also go there.
    pub fn is_sealed(&self, keys: &Keys) -> bool {
        self.usual.protected && keys.get(&self.usual.id).is_none() && keys.session(&self.usual.id).is_some()
    }

    /// The name of the key that applies when the fragment says nothing else.
    pub fn key(&self) -> [u8; 16] {
        self.usual.id
    }

    /// What is in `stbl`, for the samples in `moov` and groups that the fragments point to.
    pub fn tables(&mut self, stbl: &[u8], count: u32) {
        self.groups = groups(stbl);
        self.table = self.secrets(stbl, count, &|_, _| None);
    }

    /// `at` gives a part of the file, for values stored somewhere else.
    pub fn secrets<'a>(&self, data: &'a [u8], count: u32, at: &dyn Fn(u64, usize) -> Option<&'a [u8]>) -> Secrets {
        let own = groups(data);
        // Which group the samples belong to, in turn.
        let mut runs: Vec<(u32, Option<&Arc<Lock>>)> = Vec::new();
        for (_, d) in Boxes(data).filter(|b| &b.0 == b"sbgp") {
            let Some((version, _, mut fields)) = Fields::full(d) else { continue };
            if fields.take(4) != Some(b"seig") {
                continue;
            }
            fields.take(if version == 1 { 4 } else { 0 });
            for _ in 0..fields.u32().unwrap_or(0) {
                let (Some(samples), Some(group)) = (fields.u32(), fields.u32()) else { break };
                let lock = match group as usize {
                    0 => Some(&self.usual),
                    n if n > 0x1_0000 => own.get(n - 0x1_0001),
                    n => self.groups.get(n - 1),
                };
                runs.push((samples, lock));
            }
        }
        let mut entries = entries(data, at).filter(|e| !e.fields.0.is_empty());
        let secret = |lock: &Arc<Lock>, iv: Option<_>, parts| Secret { scheme: self.scheme, lock: lock.clone(), iv: iv.unwrap_or(lock.iv), parts };
        if entries.is_none() && runs.is_empty() {
            let all = (self.usual.own == 0 || !self.usual.protected).then(|| secret(&self.usual, None, Vec::new()));
            return Secrets { all, ..Secrets::default() };
        }
        let mut runs = runs.into_iter();
        let mut run = runs.next();
        let mut out = Vec::new();
        // Samples that really exist take up space in the tables.
        let count = count.min(data.len().max(1 << 16) as u32);
        for _ in 0..count {
            while run.is_some_and(|r| r.0 == 0) {
                run = runs.next();
            }
            let lock = run.as_mut().map_or(Some(&self.usual), |r| {
                r.0 -= 1;
                r.1
            });
            let found = lock.and_then(|lock| {
                let (iv, parts) = match &mut entries {
                    Some(entries) => entries.next(if lock.protected { lock.own } else { 0 })?,
                    None if lock.own == 0 || !lock.protected => (None, Vec::new()),
                    None => return None,
                };
                Some(secret(lock, iv, parts))
            });
            out.push(found);
        }
        Secrets { each: Arc::new(out), all: None }
    }
}

/// The values for each sample.
struct Entries<'a> {
    fields: Fields<'a>,
    /// Only when they are not in `senc`, which states whether the samples are divided.
    sizes: Option<(u8, Fields<'a>)>,
    split: bool,
}

fn entries<'a>(data: &'a [u8], at: &dyn Fn(u64, usize) -> Option<&'a [u8]>) -> Option<Entries<'a>> {
    if let Some((_, flags, mut fields)) = find(data, b"senc").and_then(Fields::full) {
        fields.u32()?;
        return Some(Entries { fields, sizes: None, split: flags & 2 != 0 });
    }
    // Both can have a name first, for different kinds of values.
    let get = |kind: &Kind| {
        let (version, flags, mut fields) = Fields::full(find(data, kind)?)?;
        fields.take(if flags & 1 != 0 { 8 } else { 0 })?;
        Some((version, fields))
    };
    let (_, mut sizes) = get(b"saiz")?;
    let (usual, count) = (sizes.u8()?, sizes.u32()?);
    let (version, mut places) = get(b"saio")?;
    if places.u32()? != 1 {
        return None;
    }
    let total = match usual {
        0 => sizes.0.iter().take(count as usize).map(|&s| usize::from(s)).sum(),
        same => usize::from(same) * count as usize,
    };
    Some(Entries { fields: Fields(at(places.time(version)?, total)?), sizes: Some((usual, sizes)), split: false })
}

impl Entries<'_> {
    fn next(&mut self, own: usize) -> Option<(Option<[u8; 16]>, Vec<(u16, u32)>)> {
        let split = match &mut self.sizes {
            None => self.split,
            Some((0, sizes)) => usize::from(sizes.u8()?) > own,
            Some((same, _)) => usize::from(*same) > own,
        };
        let iv = if own > 0 {
            let mut iv = [0; 16];
            iv[..own].copy_from_slice(self.fields.take(own)?);
            Some(iv)
        } else {
            None
        };
        let mut parts = Vec::new();
        for _ in 0..if split { self.fields.u16()? } else { 0 } {
            parts.push((self.fields.u16()?, self.fields.u32()?));
        }
        Some((iv, parts))
    }
}

impl Secret {
    /// The name of the key, if the sample is encrypted.
    pub fn key(&self) -> Option<[u8; 16]> {
        self.lock.protected.then_some(self.lock.id)
    }

    /// The sample as it is, for the system to decrypt. None when it does not have the key, or when the
    /// parts do not fit. `usual` is the track's own key, for a clear sample.
    pub fn seal(&self, keys: &Keys, size: usize, usual: [u8; 16]) -> Option<Seal> {
        let id = self.key().unwrap_or(usual);
        if keys.get(&id).is_some() || keys.session(&id).is_none() {
            return None;
        }
        let size = u32::try_from(size).ok()?;
        let mut parts: Vec<_> = self.parts.iter().map(|&(open, locked)| (u32::from(open), locked)).collect();
        if !self.lock.protected {
            parts = vec![(size, 0)];
        } else if parts.is_empty() {
            parts = vec![(0, size)];
        }
        let used = parts.iter().try_fold(0u32, |sum, p| sum.checked_add(p.0)?.checked_add(p.1))?;
        match size.checked_sub(used)? {
            0 => {}
            rest => parts.push((rest, 0)),
        }
        let pattern = match (self.scheme, self.lock.crypt as u32, self.lock.skip as u32) {
            (Scheme::Cenc | Scheme::Cbc1, ..) | (_, 0, _) | (_, _, 0) => (0, 0),
            (_, crypt, skip) => (crypt, skip),
        };
        let chained = matches!(self.scheme, Scheme::Cbc1 | Scheme::Cbcs);
        Some(Seal { vault: keys.vault().clone(), id, iv: self.iv, chained, pattern, parts })
    }

    /// False when the key is missing or the parts do not fit.
    pub fn open(&self, keys: &Keys, data: &mut [u8]) -> bool {
        if !self.lock.protected {
            return true;
        }
        let Some(key) = keys.get(&self.lock.id) else { return false };
        let whole = [(0, data.len() as u32)];
        let parts: &mut dyn Iterator<Item = (u16, u32)> = match &self.parts[..] {
            [] => &mut whole.into_iter(),
            parts => &mut parts.iter().copied(),
        };
        let mut left = data;
        let mut ctr = Ctr::new(&key, self.iv);
        let mut cbc = Cbc::new(&key, self.iv);
        for (clear, locked) in parts {
            let Some((part, rest)) = left.split_at_mut_checked(usize::from(clear) + locked as usize) else { return false };
            let part = &mut part[usize::from(clear)..];
            match self.scheme {
                Scheme::Cenc => ctr.apply(part),
                Scheme::Cens => self.pattern(part, |blocks| ctr.apply(blocks)),
                Scheme::Cbc1 => cbc.decrypt(part),
                Scheme::Cbcs => {
                    cbc.restart(self.iv);
                    self.pattern(part, |blocks| cbc.decrypt(blocks));
                }
            }
            left = rest;
        }
        true
    }

    /// The encrypted blocks. What is not enough for a whole block is clear.
    fn pattern(&self, data: &mut [u8], mut open: impl FnMut(&mut [u8])) {
        let (crypt, skip) = match (self.lock.crypt, self.lock.skip) {
            (0, _) | (_, 0) => (data.len() / BLOCK + 1, 0),
            both => both,
        };
        for part in data.chunks_mut((crypt + skip) * BLOCK) {
            let length = part.len().min(crypt * BLOCK) / BLOCK * BLOCK;
            open(&mut part[..length]);
        }
    }
}
