//! AVI, och bild från Windows i Matroska, säger när en bild ska avkodas men inte
//! när den ska visas. Bilder som bygger på en senare bild ligger efter den, och
//! här får de tiderna som gäller på skärmen. Delar också upp MPEG-4 där två
//! bilder har packats ihop, för att formatet inte har plats för en bild till.
use super::{Codec, Packet};
use crate::video::h264::{pps::Pps, slice::SliceHeader, sps::Sps};
use std::collections::VecDeque;

/// Efter ihoppackade bilder kommer en tom i stället. Större än så är den inte.
const EMPTY: usize = 19;
/// Fler bilder än så i rad bygger inte på en senare.
const MOST: usize = 32;
/// Och så mycket väntar som mest.
const MOST_BYTES: usize = 64 << 20;

pub struct Order {
    kind: Kind,
    out: VecDeque<Packet>,
}

enum Kind {
    Same,
    Mpeg4(Mpeg4),
    H264(H264),
}

#[derive(Default)]
struct Mpeg4 {
    /// Bilden som andra bygger på, och de efter den som ska visas före.
    group: Vec<Packet>,
    /// Bilder som var packade ihop med en tidigare.
    packed: VecDeque<Vec<u8>>,
    /// Tiden för det förra paketet, och hur långt det var dit.
    before: Option<u64>,
    step: u64,
    /// Formatet och beskrivningen när det är ett av Microsofts, som aldrig packar ihop.
    windows: Option<(Codec, Vec<u8>)>,
}

#[derive(Default)]
struct H264 {
    sps: Option<Sps>,
    pps: Vec<Pps>,
    /// Bilder sedan ordningen började om, och den senaste platsen i den.
    count: i64,
    place: i64,
}

impl Order {
    /// `private` är spårets beskrivning.
    pub fn new(codec: Codec, private: &[u8]) -> Self {
        let kind = match codec {
            Codec::Wmv3 | Codec::Vc1 => Kind::Mpeg4(Mpeg4 { windows: Some((codec, private.to_vec())), ..Mpeg4::default() }),
            Codec::Mpeg4 => Kind::Mpeg4(Mpeg4::default()),
            Codec::H264 => Kind::H264(H264::default()),
            _ => Kind::Same,
        };
        Self { kind, out: VecDeque::new() }
    }

    /// Ett tomt paket är en bild som aldrig kom, men som har en tid. `step` är
    /// hur länge en bild visas.
    pub fn push(&mut self, packet: Packet, step: u64) {
        match &mut self.kind {
            Kind::Mpeg4(m) => m.push(packet, step, &mut self.out),
            _ if packet.data.is_empty() => {}
            Kind::Same => self.out.push_back(packet),
            Kind::H264(h) => {
                let moved = h.moved(&packet.data) * step as i64;
                self.out.push_back(Packet { pts: packet.pts.map(|t| t.saturating_add_signed(moved)), ..packet });
            }
        }
    }

    /// Det kommer inget mer som hör ihop med det här.
    pub fn finish(&mut self) {
        if let Kind::Mpeg4(m) = &mut self.kind {
            while let Some(data) = m.packed.pop_front() {
                let pts = m.before.map(|t| t + m.step);
                m.one(Packet { pts, keyframe: false, data, ..m.like() }, &mut self.out);
            }
            self.out.extend(m.group.drain(..));
        }
    }

    pub fn next(&mut self) -> Option<Packet> {
        self.out.pop_front()
    }

    /// Någon har hoppat.
    pub fn reset(&mut self) {
        self.out.clear();
        match &mut self.kind {
            Kind::Same => {}
            Kind::Mpeg4(m) => *m = Mpeg4 { windows: m.windows.take(), ..Mpeg4::default() },
            Kind::H264(h) => (h.count, h.place) = (0, 0),
        }
    }
}

impl Mpeg4 {
    /// Ett paket i samma spår, utan innehåll.
    fn like(&self) -> Packet {
        Packet { track: self.group.first().map_or(0, |p| p.track), duration: Some(self.step), ..Packet::default() }
    }

    fn push(&mut self, packet: Packet, step: u64, out: &mut VecDeque<Packet>) {
        self.step = step;
        if self.windows.is_some() {
            // En tom bild visar den förra en gång till.
            return if packet.data.is_empty() { () } else { self.one(packet, out) };
        }
        let parts = pictures(&packet.data);
        // Den tomma bilden håller bara platsen åt en som redan har kommit.
        let holds = !self.packed.is_empty() && (packet.data.is_empty() || parts.len() == 1 && packet.data.len() <= EMPTY && kind(parts[0]) != Some(2));
        if !holds {
            if self.packed.is_empty() && parts.len() == 1 {
                return self.one(packet, out);
            }
            self.packed.extend(parts.into_iter().map(<[u8]>::to_vec));
        }
        if let Some(data) = self.packed.pop_front() {
            let keyframe = kind(&data) == Some(0);
            self.one(Packet { data, keyframe, ..packet }, out);
        }
        if self.packed.len() > MOST || self.packed.iter().map(Vec::len).sum::<usize>() > MOST_BYTES {
            self.packed.clear();
        }
    }

    fn one(&mut self, mut packet: Packet, out: &mut VecDeque<Packet>) {
        let before = std::mem::replace(&mut self.before, packet.pts);
        let sort = match &self.windows {
            Some((codec, private)) => super::windows::kind(*codec, private, &packet.data),
            None => kind(&packet.data),
        };
        if sort == Some(2) && self.group.len() < MOST && self.group.iter().map(|p| p.data.len()).sum::<usize>() < MOST_BYTES {
            // Alla flyttas ett steg fram, och bilden de bygger på tar den sista platsen.
            if let Some(first) = self.group.first_mut() {
                first.pts = std::mem::replace(&mut packet.pts, before);
            }
        } else {
            out.extend(self.group.drain(..));
        }
        self.group.push(packet);
    }
}

/// Startkoderna i MPEG-4: var de börjar.
fn starts(data: &[u8]) -> impl Iterator<Item = usize> {
    data.windows(4).enumerate().filter(|(_, w)| w[..3] == [0, 0, 1]).map(|(at, _)| at)
}

/// Delarna med var sin bild, och det som ligger före den.
fn pictures(data: &[u8]) -> Vec<&[u8]> {
    let (mut parts, mut from, mut whole) = (Vec::new(), 0, false);
    for at in starts(data) {
        if whole {
            parts.push(&data[from..at]);
            (from, whole) = (at, false);
        }
        whole |= data[at + 3] == 0xb6;
    }
    if whole || parts.is_empty() && !data.is_empty() {
        parts.push(&data[from..]);
    }
    parts
}

/// 0 är en hel bild, 1 bygger på en tidigare, 2 också på en senare och 3 på en
/// tidigare som har rört sig.
fn kind(data: &[u8]) -> Option<u8> {
    starts(data).find(|at| data[at + 3] == 0xb6).and_then(|at| data.get(at + 4)).map(|b| b >> 6)
}

impl H264 {
    /// Så många bilder senare än den avkodas ska den visas.
    fn moved(&mut self, data: &[u8]) -> i64 {
        let mut nals: Vec<usize> = starts(data).map(|at| at + 3).collect();
        nals.push(data.len() + 3);
        for pair in nals.windows(2) {
            let nal = &data[pair[0]..pair[1] - 3];
            match nal[0] & 0x1f {
                7 => self.sps = Sps::parse(nal).ok(),
                8 => {
                    if let Some(pps) = self.sps.as_ref().and_then(|sps| Pps::parse(nal, sps).ok()) {
                        self.pps.retain(|p| p.id != pps.id);
                        self.pps.push(pps);
                    }
                }
                1 | 5 => return self.picture(nal).unwrap_or(0),
                _ => {}
            }
        }
        0
    }

    /// ITU-T H.264, 8.2.1.1. Med de andra två sätten att räkna finns inget att flytta.
    fn picture(&mut self, nal: &[u8]) -> Option<i64> {
        let sps = self.sps.as_ref().filter(|s| s.pic_order_cnt_type == 0)?;
        let id = SliceHeader::pps_id(nal).ok()?;
        let slice = SliceHeader::parse(nal, sps, self.pps.iter().find(|p| p.id == id)?).ok()?;
        if slice.idr {
            (self.count, self.place) = (0, 0);
        }
        let (whole, low) = (1i64 << sps.log2_max_pic_order_cnt_lsb, i64::from(slice.pic_order_cnt_lsb));
        // Det varv som ligger närmast den förra bilden.
        let near = self.place - (self.place - low + whole / 2).rem_euclid(whole) + whole / 2;
        let moved = near.div_euclid(2) - self.count;
        self.place = near;
        self.count += 1;
        (moved.unsigned_abs() < MOST as u64).then_some(moved)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn vop(kind: u8, size: usize) -> Vec<u8> {
        let mut data = vec![0, 0, 1, 0xb6, kind << 6 | 1];
        data.resize(size, 0xaa);
        data
    }

    fn run(chunks: &[Vec<u8>]) -> Vec<(u64, u8)> {
        let mut order = Order::new(Codec::Mpeg4, &[]);
        for (n, data) in chunks.iter().enumerate() {
            order.push(Packet { pts: Some(n as u64 * 10), data: data.clone(), ..Packet::default() }, 10);
        }
        order.finish();
        std::iter::from_fn(|| order.next()).map(|p| (p.pts.unwrap(), kind(&p.data).unwrap())).collect()
    }

    #[test]
    fn bilder_som_visas_fore_den_de_bygger_pa() {
        let [i, p, b] = [0, 1, 2].map(|k| vop(k, 50));
        assert_eq!(run(&[i.clone(), p.clone(), p.clone()]), [(0, 0), (10, 1), (20, 1)]);
        let right = [(0, 0), (30, 1), (10, 2), (20, 2), (50, 1), (40, 2)];
        assert_eq!(run(&[i.clone(), p.clone(), b.clone(), b.clone(), p.clone(), b.clone()]), right);
        // Samma film ihoppackad: den tomma bilden håller platsen.
        let both = [p.clone(), b.clone()].concat();
        assert_eq!(run(&[i.clone(), both.clone(), b.clone(), vop(1, 7), both.clone(), vop(1, 7)]), right);
        assert_eq!(run(&[i, both.clone(), b, Vec::new(), both]), right);
    }
}
