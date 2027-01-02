//! Which packets can be skipped when the computer does not have time to decode everything.
use crate::demux::Codec;

/// What a packet with a whole picture means for the others.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Use {
    /// Nothing else is built from it, so it can be skipped without that showing in more than
    /// itself.
    Alone,
    /// The decoding can start over here.
    Start,
    Needed,
}

/// Reads only the packet headers. Says `Needed` about everything it is not sure of.
#[derive(Default)]
pub struct Spare {
    /// The highest temporal layer that the HEVC stream has shown. Pictures in the lower ones can be
    /// needed by those there, even when they say that their own layer manages without them.
    top: u8,
}

impl Spare {
    pub fn look(&mut self, codec: Codec, private: &[u8], data: &[u8]) -> Use {
        self.look_closer(codec, private, data).0
    }

    /// Also which parameter sets there are in the packet, one bit for each kind.
    pub fn look_closer(&mut self, codec: Codec, private: &[u8], data: &[u8]) -> (Use, u32) {
        let hevc = match codec {
            Codec::H264 => false,
            Codec::Hevc => true,
            _ => return (Use::Needed, 0),
        };
        // If the lengths are in the file, the packet is always a whole picture.
        let size = match (private, hevc) {
            ([1, _, _, _, size, ..], false) => Some(usize::from(size & 3) + 1),
            (private, true) if private.first() == Some(&1) && private.len() > 21 => Some(usize::from(private[21] & 3) + 1),
            _ => None,
        };
        let mut found = Found::default();
        match size {
            Some(size) => {
                let mut rest = data;
                while rest.len() > size {
                    let long = rest[..size].iter().fold(0, |n, b| n << 8 | usize::from(*b));
                    let end = size.saturating_add(long).min(rest.len());
                    found.nal(hevc, &rest[size..end], &mut self.top);
                    rest = &rest[end..];
                }
                found.whole = true;
            }
            None => {
                let mut at = 0;
                while let Some(next) = data[at..].windows(3).position(|w| w == [0, 0, 1]) {
                    at += next + 3;
                    found.nal(hevc, &data[at..], &mut self.top);
                }
            }
        }
        let used = match found {
            Found { start: true, .. } => Use::Start,
            Found { needed: false, picture: true, whole: true, .. } => Use::Alone,
            _ => Use::Needed,
        };
        (used, found.sets)
    }
}

#[derive(Default)]
struct Found {
    /// The packet starts with a new picture, so it is not the rest of the previous one.
    whole: bool,
    picture: bool,
    needed: bool,
    start: bool,
    sets: u32,
}

impl Found {
    fn nal(&mut self, hevc: bool, nal: &[u8], top: &mut u8) {
        let [head, second, ..] = nal else { return };
        if hevc {
            let (kind, layer) = (head >> 1 & 63, (second & 7).saturating_sub(1));
            match kind {
                35 => self.whole = true,
                0..32 => {
                    *top = layer.max(*top);
                    self.picture = true;
                    self.start |= (16..24).contains(&kind);
                    // Even numbers below 16 are not needed by others in the same layer.
                    self.needed |= kind >= 16 || kind % 2 == 1 || layer < *top;
                }
                32..=34 => (self.needed, self.sets) = (true, self.sets | 1 << (kind - 32)),
                _ => {}
            }
        } else {
            match head & 31 {
                9 => self.whole = true,
                kind @ 1..=5 => {
                    self.picture = true;
                    self.start |= kind == 5;
                    self.needed |= head >> 5 & 3 != 0;
                }
                // A new description comes with a picture that it is possible to start at.
                7 => (self.needed, self.start, self.sets) = (true, true, self.sets | 1),
                8 => (self.needed, self.sets) = (true, self.sets | 2),
                _ => {}
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn joined(nals: &[&[u8]]) -> Vec<u8> {
        nals.iter().flat_map(|nal| [&[0, 0, 0, 1], *nal].concat()).collect()
    }

    #[test]
    fn bara_bilder_som_ingen_behover_far_hoppas_over() {
        let mut spare = Spare::default();
        let mut h264 = |nals: &[&[u8]]| spare.look(Codec::H264, &[], &joined(nals));
        assert_eq!(h264(&[&[9, 0xf0], &[0x01, 1, 2], &[0x01, 3, 4]]), Use::Alone);
        assert_eq!(h264(&[&[0x01, 1, 2]]), Use::Needed, "kan vara resten av en annan bild");
        assert_eq!(h264(&[&[9, 0xf0], &[0x01, 1, 2], &[0x41, 3, 4]]), Use::Needed);
        assert_eq!(h264(&[&[9, 0xf0], &[0x68, 1], &[0x01, 1, 2]]), Use::Needed, "en beskrivning behövs");
        assert_eq!(h264(&[&[9, 0xf0], &[0x67, 1], &[0x68, 1], &[0x65, 1, 2]]), Use::Start);
        assert_eq!(h264(&[&[9, 0xf0]]), Use::Needed);

        let mut spare = Spare::default();
        let mut hevc = |kind: u8, layer: u8| spare.look(Codec::Hevc, &[], &joined(&[&[35 << 1, 1, 0], &[kind << 1, layer + 1, 0]]));
        assert_eq!((hevc(0, 0), hevc(1, 0), hevc(8, 0), hevc(19, 0)), (Use::Alone, Use::Needed, Use::Alone, Use::Start));
        // With more layers it is only the top one that nobody needs.
        assert_eq!((hevc(1, 2), hevc(0, 1), hevc(2, 2)), (Use::Needed, Use::Needed, Use::Alone));

        // With lengths instead of start codes, as in Matroska.
        let avc = [1, 100, 0, 31, 0xff];
        assert_eq!(Spare::default().look(Codec::H264, &avc, &[0, 0, 0, 3, 0x01, 1, 2]), Use::Alone);
        assert_eq!(Spare::default().look(Codec::H264, &avc, &[0, 0, 0, 3, 0x41, 1, 2, 0, 0, 0, 2, 0x01, 1]), Use::Needed);
        assert_eq!(Spare::default().look(Codec::H264, &avc, &[255, 255, 255, 255, 0x01]), Use::Needed);
        assert_eq!(Spare::default().look(Codec::Vp9, &[], &[1, 2, 3]), Use::Needed);
    }
}
