//! RTP (RFC 3550): the packets, their order, and the server's clock.
use std::collections::VecDeque;
use std::time::{Duration, Instant};

/// How long we wait for a packet that others have overtaken.
pub const PATIENCE: Duration = Duration::from_millis(100);
const MOST_WAITING: usize = 256;
/// A larger jump than this is a new count, not a packet that is late.
const JUMP: u16 = 3000;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Packet {
    pub marker: bool,
    pub kind: u8,
    pub number: u16,
    pub time: u32,
    pub source: u32,
    pub data: Vec<u8>,
}

impl Packet {
    pub fn parse(d: &[u8]) -> Option<Self> {
        let word = |at: usize| Some(u32::from_be_bytes(*d.get(at..)?.first_chunk()?));
        let first = *d.first()?;
        if first >> 6 != 2 {
            return None;
        }
        let mut from = 12 + 4 * usize::from(first & 15);
        if first & 0x10 != 0 {
            from += 4 + 4 * (word(from)? & 0xffff) as usize;
        }
        let fill = if first & 0x20 != 0 { usize::from(*d.last()?) } else { 0 };
        let data = d.get(from..d.len().checked_sub(fill)?)?.to_vec();
        Some(Self { marker: d[1] & 0x80 != 0, kind: d[1] & 0x7f, number: (word(0)? & 0xffff) as u16, time: word(4)?, source: word(8)?, data })
    }
}

/// Puts the packets in order, and tells when something is missing.
#[derive(Default)]
pub struct Order {
    source: Option<u32>,
    next: u16,
    waiting: VecDeque<(Packet, Instant)>,
    lost: bool,
}

impl Order {
    pub fn push(&mut self, packet: Packet, now: Instant) {
        let ahead = packet.number.wrapping_sub(self.next);
        let jump = ahead > JUMP && ahead < 0u16.wrapping_sub(JUMP);
        if self.source != Some(packet.source) || jump {
            self.lost |= self.source.is_some();
            (self.source, self.next) = (Some(packet.source), packet.number);
            self.waiting.clear();
            return self.waiting.push_back((packet, now));
        }
        if ahead >= 0x8000 {
            return; // Too late, or a repeat.
        }
        let place = |p: &Packet| p.number.wrapping_sub(self.next);
        let at = self.waiting.partition_point(|w| place(&w.0) < ahead);
        if self.waiting.get(at).is_none_or(|w| w.0.number != packet.number) {
            self.waiting.insert(at, (packet, now));
        }
    }

    /// The next packet, and whether something before it is lost.
    pub fn pop(&mut self, now: Instant) -> Option<(Packet, bool)> {
        let (first, _) = self.waiting.front()?;
        if first.number != self.next {
            if self.due().is_some_and(|due| now < due) && self.waiting.len() < MOST_WAITING {
                return None;
            }
            self.lost = true;
        }
        let (packet, _) = self.waiting.pop_front()?;
        self.next = packet.number.wrapping_add(1);
        Some((packet, std::mem::take(&mut self.lost)))
    }

    /// When we stop waiting for what is missing.
    pub fn due(&self) -> Option<Instant> {
        self.waiting.iter().map(|w| w.1).min().map(|t| t + PATIENCE)
    }
}

/// What we want to know from an RTCP packet.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Report {
    /// The server's clock in 90 kHz, and the RTP time at that moment.
    Clock(i64, u32),
    Bye,
}

pub fn reports(mut d: &[u8]) -> Vec<Report> {
    let mut out = Vec::new();
    while let &[first, kind, high, low, ..] = d {
        let length = 4 + 4 * (usize::from(high) << 8 | usize::from(low));
        let Some((this, rest)) = d.split_at_checked(length).filter(|_| first >> 6 == 2) else { break };
        match kind {
            200 if this.len() >= 20 => {
                let word = |at: usize| u32::from_be_bytes([this[at], this[at + 1], this[at + 2], this[at + 3]]);
                let parts = u64::from(word(12)) * 90_000 >> 32;
                // Zero means that the server does not know what the time is.
                if word(8) != 0 {
                    out.push(Report::Clock((u64::from(word(8)) * 90_000 + parts) as i64, word(16)));
                }
            }
            203 => out.push(Report::Bye),
            _ => {}
        }
        d = rest;
    }
    out
}

/// An empty report from us: it only says that we are listening.
pub fn listening() -> Vec<u8> {
    const US: [u8; 4] = [0x64, 0x6f, 0x70, 0x65];
    let mut out = vec![0x80, 201, 0, 1];
    out.extend(US);
    out.extend([0x81, 202, 0, 3]);
    out.extend(US);
    out.extend([1, 4, b'd', b'o', b'p', b'e', 0, 0]);
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    fn packet(number: u16) -> Packet {
        Packet { marker: false, kind: 33, number, time: 0, source: 7, data: vec![] }
    }

    #[test]
    fn ordning_och_hal() {
        let (mut order, start) = (Order::default(), Instant::now());
        let at = |ms| start + Duration::from_millis(ms);
        let drain = |order: &mut Order, now| std::iter::from_fn(|| order.pop(now)).map(|p| (p.0.number, p.1)).collect::<Vec<_>>();
        for number in [65_534, 65_535, 1, 0, 0, 65_535, 3, 4] {
            order.push(packet(number), at(0));
        }
        assert_eq!(drain(&mut order, at(50)), [(65_534, false), (65_535, false), (0, false), (1, false)]);
        assert_eq!(drain(&mut order, at(101)), [(3, true), (4, false)]);
        order.push(packet(2), at(102)); // Too late.
        assert_eq!(drain(&mut order, at(500)), []);
        order.push(packet(20_000), at(600)); // Starts over.
        assert_eq!(drain(&mut order, at(600)), [(20_000, true)]);
        order.push(Packet { source: 8, ..packet(5) }, at(700));
        assert_eq!(drain(&mut order, at(700)), [(5, true)]);
    }

    #[test]
    fn huvuden() {
        let mut d = vec![0xb1, 0x80 | 96, 1, 2, 0, 0, 0, 9, 0, 0, 0, 7, 1, 1, 1, 1, 0, 0, 0, 1, 2, 2, 2, 2, 5, 6, 0, 0, 3];
        let p = Packet::parse(&d).unwrap();
        assert_eq!((p.marker, p.kind, p.number, p.time, p.source, &p.data[..]), (true, 96, 258, 9, 7, &[5, 6][..]));
        *d.last_mut().unwrap() = 200;
        assert_eq!(Packet::parse(&d), None);
        for length in 0..d.len() {
            Packet::parse(&d[..length]);
            reports(&d[..length]);
        }
        let mut clock = vec![0x80, 200, 0, 6, 0, 0, 0, 7, 0, 0, 0, 2, 0x80, 0, 0, 0, 0, 0, 0, 5];
        clock.resize(28, 0);
        clock.extend([0x81, 203, 0, 1, 0, 0, 0, 7]);
        assert_eq!(reports(&clock), [Report::Clock(225_000, 5), Report::Bye]);
        assert_eq!(reports(&listening()), []);
        assert_eq!(listening().len(), 24);
    }
}
