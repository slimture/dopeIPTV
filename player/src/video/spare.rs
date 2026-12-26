//! Vilka paket som går att hoppa över när datorn inte hinner avkoda allt.
use crate::demux::Codec;

/// Vad ett paket med en hel bild betyder för de andra.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Use {
    /// Inget annat byggs av den, så den kan hoppas över utan att det märks mer än så.
    Alone,
    /// Avkodningen kan börja om här.
    Start,
    Needed,
}

/// Läser bara paketens huvuden. Säger `Needed` om allt den inte är säker på.
#[derive(Default)]
pub struct Spare {
    /// Det högsta lagret i tiden som HEVC-strömmen har visat. Bilder i de lägre
    /// kan behövas av dem där, också när de säger att deras eget lager klarar sig.
    top: u8,
}

impl Spare {
    pub fn look(&mut self, codec: Codec, private: &[u8], data: &[u8]) -> Use {
        let hevc = match codec {
            Codec::H264 => false,
            Codec::Hevc => true,
            _ => return Use::Needed,
        };
        // Ligger längderna i filen är paketet alltid en hel bild.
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
        match found {
            Found { start: true, .. } => Use::Start,
            Found { needed: false, picture: true, whole: true, .. } => Use::Alone,
            _ => Use::Needed,
        }
    }
}

#[derive(Default)]
struct Found {
    /// Paketet börjar med en ny bild, så det är inte resten av den förra.
    whole: bool,
    picture: bool,
    needed: bool,
    start: bool,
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
                    // Jämna tal under 16 behövs inte av andra i samma lager.
                    self.needed |= kind >= 16 || kind % 2 == 1 || layer < *top;
                }
                32..=34 => self.needed = true,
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
                // En ny beskrivning kommer med en bild som går att börja på.
                7 => (self.needed, self.start) = (true, true),
                8 => self.needed = true,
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
        // Med fler lager är det bara det översta som ingen behöver.
        assert_eq!((hevc(1, 2), hevc(0, 1), hevc(2, 2)), (Use::Needed, Use::Needed, Use::Alone));

        // Med längder i stället för startkoder, som i Matroska.
        let avc = [1, 100, 0, 31, 0xff];
        assert_eq!(Spare::default().look(Codec::H264, &avc, &[0, 0, 0, 3, 0x01, 1, 2]), Use::Alone);
        assert_eq!(Spare::default().look(Codec::H264, &avc, &[0, 0, 0, 3, 0x41, 1, 2, 0, 0, 0, 2, 0x01, 1]), Use::Needed);
        assert_eq!(Spare::default().look(Codec::H264, &avc, &[255, 255, 255, 255, 0x01]), Use::Needed);
        assert_eq!(Spare::default().look(Codec::Vp9, &[], &[1, 2, 3]), Use::Needed);
    }
}
