//! A sound as WAV in 16 bits, 16 kHz and mono: whatever wants to hear speech wants it that way.
use super::Unit;
use super::container::Container;
use super::disk::Patch;
use super::recode::SPEECH;
use crate::demux::Track;

const HEAD: usize = 44;

#[derive(Default)]
pub struct WavFile {
    size: u64,
}

/// As long as the size is not known, the highest possible is stated, as is customary.
fn head(size: Option<u64>) -> Vec<u8> {
    let size = size.map_or(u32::MAX, |s| s.min(u64::from(u32::MAX) - 36) as u32);
    let mut out = b"RIFF".to_vec();
    out.extend(size.saturating_add(HEAD as u32 - 8).to_le_bytes());
    out.extend(b"WAVEfmt \x10\0\0\0\x01\0\x01\0");
    out.extend(SPEECH.to_le_bytes());
    out.extend((SPEECH * 2).to_le_bytes());
    out.extend(b"\x02\0\x10\0data");
    out.extend(size.to_le_bytes());
    out
}

impl Container for WavFile {
    fn add(&mut self, _track: &Track) -> usize {
        0
    }

    fn write(&mut self, _stream: usize, unit: Unit, out: &mut Vec<u8>) {
        if self.size == 0 {
            out.extend(head(None));
        }
        self.size += unit.data.len() as u64;
        out.extend(unit.data);
    }

    fn finish(&mut self, _out: &mut Vec<u8>) -> Vec<Patch> {
        if self.size == 0 { Vec::new() } else { vec![(0, head(Some(self.size)))] }
    }
}
