//! Vorbis, written from Xiph's description of Vorbis I. Everything needed to read the packets is in
//! three headers, which Matroska puts in the track's description.
mod bits;
mod floor;
mod residue;

use super::aac::Speaker;
use super::dct::Dct4;
use super::layout;
use super::mp2::Format;
use bits::{Bits, Book, width};
use floor::Floor;
use residue::Residue;

/// All codebooks together may take this many values. Ordinary files have less than a hundredth.
const ROOM: usize = 1 << 23;

struct Mapping {
    /// Channels sent as magnitude and difference.
    pairs: Vec<(u8, u8)>,
    /// Which part each channel belongs to, and the curve and residue of the parts.
    part: Vec<u8>,
    parts: Vec<(u8, u8)>,
}

struct Mode {
    long: bool,
    mapping: u8,
}

pub struct Decoder {
    format: Format,
    /// Short and long blocks, in values.
    sizes: [usize; 2],
    books: Vec<Book>,
    floors: Vec<Floor>,
    residues: Vec<Residue>,
    mappings: Vec<Mapping>,
    modes: Vec<Mode>,
    transforms: [Dct4; 2],
    /// The rising half of the window, for short and long blocks.
    slopes: [Vec<f32>; 2],
    /// The second half of the previous block, without the window. Empty after a seek.
    last: Vec<Vec<f32>>,
    pub damaged: u64,
}

/// Matroska puts the three headers one after another with the lengths first.
fn laced(private: &[u8]) -> Option<[&[u8]; 3]> {
    let (&count, mut rest) = private.split_first()?;
    let mut sizes = [0; 2];
    for size in &mut sizes {
        loop {
            let (&byte, after) = rest.split_first()?;
            rest = after;
            *size += byte as usize;
            if byte < 255 {
                break;
            }
        }
    }
    let (first, rest) = rest.split_at_checked(sizes[0])?;
    let (second, third) = rest.split_at_checked(sizes[1])?;
    (count == 2).then_some([first, second, third])
}

impl Decoder {
    pub fn new(private: &[u8]) -> Result<Self, String> {
        let [first, _, setup] = laced(private).ok_or("Vorbis lacks its headers")?;
        let (format, sizes) = identify(first).ok_or("Vorbis has an invalid first header")?;
        let setup = setup.strip_prefix(b"\x05vorbis").ok_or("Vorbis lacks its codebooks")?;
        let mut bits = Bits::new(setup);
        let mut room = ROOM;
        let count = bits.take(8).ok_or("Vorbis lacks its codebooks")? + 1;
        let books = (0..count).map(|_| Book::read(&mut bits, &mut room)).collect::<Result<Vec<_>, _>>()?;
        let (floors, residues, mappings, modes) =
            configure(&mut bits, &books, format.channels, sizes).ok_or("Vorbis has an invalid third header")?;
        let slope = |size: usize| {
            let n = size / 2;
            (0..n)
                .map(|i| {
                    let inner = ((i as f64 + 0.5) / n as f64 * std::f64::consts::FRAC_PI_2).sin();
                    (inner * inner * std::f64::consts::FRAC_PI_2).sin() as f32
                })
                .collect()
        };
        Ok(Self {
            format,
            sizes,
            books,
            floors,
            residues,
            mappings,
            modes,
            transforms: sizes.map(|n| Dct4::new(n / 2, 1.0)),
            slopes: sizes.map(slope),
            last: Vec::new(),
            damaged: 0,
        })
    }

    pub fn speakers(&self) -> &'static [Speaker] {
        layout::vorbis(self.format.channels)
    }

    /// The next packet does not belong with the previous one.
    pub fn reset(&mut self) {
        self.last.clear();
    }

    pub fn format(&self) -> Format {
        self.format
    }

    /// This is the block size of the packet. A packet gives a quarter of its own block and the previous
    /// one in samples.
    pub fn block(&self, packet: &[u8]) -> Option<usize> {
        let mut bits = Bits::new(packet);
        if bits.flag()? {
            return None;
        }
        let mode = self.modes.get(bits.take(width(self.modes.len() as u32 - 1))? as usize)?;
        Some(self.sizes[mode.long as usize])
    }

    /// The first packet after a start gives no audio, it waits for the next one.
    pub fn decode(&mut self, packet: &[u8]) -> Option<(Format, Vec<f32>)> {
        let Some((long, spectra)) = self.spectra(packet) else {
            // Empty packets are allowed and mean nothing.
            if !packet.is_empty() {
                self.damaged += 1;
                self.reset();
            }
            return None;
        };
        let channels = self.format.channels;
        let size = self.sizes[long as usize] / 2;
        let old = self.last.first().map_or(0, Vec::len);
        let slope = &self.slopes[(size.min(old) == self.sizes[1] / 2) as usize];
        let mut out = vec![0.0; (size + old) / 2 * channels];
        let half = size / 2;
        for (c, mut wave) in spectra.into_iter().enumerate() {
            self.transforms[long as usize].run(&mut wave);
            if old > 0 {
                // Both blocks in the time of the output audio. The sound changes over where they meet.
                let (last, edge) = (&self.last[c], (old - slope.len()) / 2);
                for (t, out) in out.iter_mut().skip(c).step_by(channels).enumerate() {
                    let part = |t: usize| {
                        let i = t + half - old / 2;
                        if i < half { wave[i + half] } else { -wave[size + half - 1 - i] }
                    };
                    *out = if t < edge {
                        last[t]
                    } else if let Some(up) = slope.get(t - edge) {
                        last[t] * slope[slope.len() - 1 - (t - edge)] + part(t) * up
                    } else {
                        part(t)
                    };
                }
            }
            let tail: Vec<f32> = (0..size).map(|i| if i < half { -wave[half - 1 - i] } else { -wave[i - half] }).collect();
            if c == 0 {
                self.last.resize(channels, Vec::new());
            }
            self.last[c] = tail;
        }
        (old > 0).then_some((self.format, out))
    }

    /// The frequencies of all channels in a packet.
    fn spectra(&self, packet: &[u8]) -> Option<(bool, Vec<Vec<f32>>)> {
        let mut bits = Bits::new(packet);
        if bits.flag()? {
            return None;
        }
        let mode = self.modes.get(bits.take(width(self.modes.len() as u32 - 1))? as usize)?;
        if mode.long {
            // The length of the neighbors. It can also be seen on the neighbors themselves.
            bits.take(2)?;
        }
        let mapping = &self.mappings[mode.mapping as usize];
        let size = self.sizes[mode.long as usize] / 2;
        let floor = |c: usize| &self.floors[mapping.parts[mapping.part[c] as usize].0 as usize];
        let curves =
            (0..self.format.channels).map(|c| floor(c).curve(&mut bits, &self.books)).collect::<Option<Vec<_>>>()?;
        let mut used: Vec<bool> = curves.iter().map(Option::is_some).collect();
        for &(a, b) in &mapping.pairs {
            let both = used[a as usize] || used[b as usize];
            (used[a as usize], used[b as usize]) = (both, both);
        }
        let mut spectra = vec![vec![0.0f32; size]; self.format.channels];
        for (i, part) in mapping.parts.iter().enumerate() {
            let mine = |c: usize| mapping.part[c] as usize == i;
            let used: Vec<bool> = used.iter().enumerate().filter(|(c, _)| mine(*c)).map(|(_, u)| *u).collect();
            let mut out: Vec<&mut [f32]> =
                spectra.iter_mut().enumerate().filter(|(c, _)| mine(*c)).map(|(_, s)| &mut s[..]).collect();
            if !out.is_empty() {
                self.residues[part.1 as usize].decode(&mut bits, &self.books, &used, &mut out);
            }
        }
        for &(a, b) in mapping.pairs.iter().rev() {
            let [first, second] = spectra.get_disjoint_mut([a as usize, b as usize]).ok()?;
            for (m, a) in first.iter_mut().zip(second) {
                (*m, *a) = match (*m > 0.0, *a > 0.0) {
                    (true, true) => (*m, *m - *a),
                    (true, false) => (*m + *a, *m),
                    (false, true) => (*m, *m + *a),
                    (false, false) => (*m - *a, *m),
                };
            }
        }
        for (c, (spectrum, curve)) in spectra.iter_mut().zip(&curves).enumerate() {
            match curve {
                Some(curve) => floor(c).apply(curve, mode.long, spectrum),
                None => spectrum.fill(0.0),
            }
        }
        Some((mode.long, spectra))
    }
}

fn identify(header: &[u8]) -> Option<(Format, [usize; 2])> {
    let mut bits = Bits::new(header.strip_prefix(b"\x01vorbis")?);
    let version = bits.take(32)?;
    let channels = bits.take(8)? as usize;
    let rate = bits.take(32)?;
    for _ in 0..3 {
        bits.take(32)?;
    }
    let sizes = [1 << bits.take(4)?, 1 << bits.take(4)?];
    let fine = version == 0 && channels > 0 && rate > 0 && sizes[0] >= 64 && sizes[0] <= sizes[1] && sizes[1] <= 8192;
    (fine && bits.flag()?).then_some((Format { rate, channels }, sizes))
}

type Setup = (Vec<Floor>, Vec<Residue>, Vec<Mapping>, Vec<Mode>);

fn configure(bits: &mut Bits, books: &[Book], channels: usize, sizes: [usize; 2]) -> Option<Setup> {
    for _ in 0..bits.take(6)? + 1 {
        if bits.take(16)? != 0 {
            return None;
        }
    }
    let count = bits.take(6)? + 1;
    let floors = (0..count).map(|_| Floor::read(bits, books, sizes)).collect::<Option<Vec<_>>>()?;
    let count = bits.take(6)? + 1;
    let residues = (0..count).map(|_| Residue::read(bits, books)).collect::<Option<Vec<_>>>()?;
    let mut mappings = Vec::new();
    for _ in 0..bits.take(6)? + 1 {
        if bits.take(16)? != 0 {
            return None;
        }
        let count = if bits.flag()? { bits.take(4)? + 1 } else { 1 };
        let mut pairs = Vec::new();
        if bits.flag()? {
            let size = width(channels as u32 - 1);
            for _ in 0..bits.take(8)? + 1 {
                let (a, b) = (bits.take(size)?, bits.take(size)?);
                if a == b || a.max(b) as usize >= channels {
                    return None;
                }
                pairs.push((a as u8, b as u8));
            }
        }
        if bits.take(2)? != 0 {
            return None;
        }
        let mut part = vec![0; channels];
        if count > 1 {
            for part in &mut part {
                *part = bits.take(4).filter(|p| *p < count)? as u8;
            }
        }
        let mut parts = Vec::new();
        for _ in 0..count {
            bits.take(8)?;
            let floor = bits.take(8).filter(|f| (*f as usize) < floors.len())?;
            let residue = bits.take(8).filter(|r| (*r as usize) < residues.len())?;
            parts.push((floor as u8, residue as u8));
        }
        mappings.push(Mapping { pairs, part, parts });
    }
    let mut modes = Vec::new();
    for _ in 0..bits.take(6)? + 1 {
        let long = bits.flag()?;
        if bits.take(32)? != 0 {
            return None;
        }
        let mapping = bits.take(8).filter(|m| (*m as usize) < mappings.len())? as u8;
        modes.push(Mode { long, mapping });
    }
    bits.flag()?.then_some((floors, residues, mappings, modes))
}
