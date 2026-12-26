//! Innehållet i ordning och i sändarens takt (draft-sharabayko-srt-01, 4.5 och 4.6).
//! Varje paket lämnas ut en bestämd tid efter att det sändes. Det som fattas har så
//! länge på sig att komma en gång till, och hoppas sedan över.
use super::packet::NUMBERS;
use std::collections::VecDeque;
use std::time::{Duration, Instant};

/// Så många paket får vänta. Räcker till 20 Mbit/s i över tio sekunder.
pub const MOST: usize = 32_768;
/// Klockorna jämförs så ofta, och rättas högst så mycket varje gång.
const COMPARE: Duration = Duration::from_secs(5);
const STEP: i64 = 5_000;
/// Längre än så håller vi aldrig ett paket, vad det än står i det.
const HELD: Duration = Duration::from_millis(500);

enum Slot {
    /// När vi senast bad om det.
    Missing(Instant),
    Here(Instant, Vec<u8>),
    /// Sändaren har det inte längre.
    Gone,
}

pub struct Order {
    /// Numret på det första i kön.
    next: u32,
    slots: VecDeque<Slot>,
    /// När sändarens klocka var noll, hos oss.
    zero: Instant,
    latency: Duration,
    /// Den senaste tiden i ett paket, i mikrosekunder utan att slå runt.
    time: i64,
    /// Så mycket går klockorna isär, i mikrosekunder.
    drift: i64,
    /// Minsta tiden på vägen: i första jämförelsen, och i den som pågår.
    usual: Option<i64>,
    least: Option<(Instant, i64)>,
    /// Så många paket har aldrig kommit.
    pub lost: u64,
}

fn ahead(number: u32, of: u32) -> u32 {
    number.wrapping_sub(of) & NUMBERS
}

impl Order {
    /// `time` stod i ett paket som kom `now`.
    pub fn new(next: u32, time: u32, latency: Duration, now: Instant) -> Self {
        let zero = now.checked_sub(Duration::from_micros(time.into())).unwrap_or(now);
        Self { next, slots: VecDeque::new(), zero, latency, time: time.into(), drift: 0, usual: None, least: None, lost: 0 }
    }

    /// Är det ett av dem vi väntar på? Annars är det för sent, eller nonsens.
    pub fn expects(&self, number: u32) -> bool {
        (ahead(number, self.next) as usize) < MOST
    }

    /// Lägger in ett paket. Ger det som ligger före och aldrig har synts till.
    pub fn push(&mut self, number: u32, time: u32, data: Vec<u8>, now: Instant) -> Option<(u32, u32)> {
        let at = ahead(number, self.next) as usize;
        if at >= MOST {
            return None; // För sent, eller nonsens.
        }
        let long = self.time + i64::from(time.wrapping_sub(self.time as u32) as i32);
        self.time = self.time.max(long);
        let due = self.due(long, now);
        if let Some(slot) = self.slots.get_mut(at) {
            if !matches!(slot, Slot::Here(..)) {
                *slot = Slot::Here(due, data);
            }
            return None;
        }
        let before = self.slots.len();
        self.slots.extend((before..at).map(|_| Slot::Missing(now)));
        self.slots.push_back(Slot::Here(due, data));
        (before < at).then(|| (self.number(before), self.number(at - 1)))
    }

    /// När ett paket från `time` ska lämnas ut. Ser också hur klockorna går.
    fn due(&mut self, time: i64, now: Instant) -> Instant {
        let way = now.saturating_duration_since(self.zero).as_micros() as i64 - time;
        let (since, least) = self.least.map_or((now, way), |(since, least)| (since, least.min(way)));
        self.least = Some((since, least));
        if now.saturating_duration_since(since) >= COMPARE {
            let usual = *self.usual.get_or_insert(least);
            self.drift += (least - usual - self.drift).clamp(-STEP, STEP);
            self.least = None;
        }
        let due = self.zero + Duration::from_micros((time + self.drift).max(0) as u64) + self.latency;
        due.min(now + self.latency + HELD)
    }

    fn number(&self, at: usize) -> u32 {
        self.next.wrapping_add(at as u32) & NUMBERS
    }

    /// Fram hit har allt kommit, eller hoppats över.
    pub fn reached(&self) -> u32 {
        self.number(self.slots.iter().position(|s| matches!(s, Slot::Missing(_))).unwrap_or(self.slots.len()))
    }

    pub fn room(&self) -> usize {
        MOST - self.slots.len()
    }

    /// Sändaren har kastat de här.
    pub fn give_up(&mut self, from: u32, to: u32) {
        let (mut from, to) = (ahead(from, self.next) as usize, ahead(to, self.next) as usize);
        if from > NUMBERS as usize / 2 {
            from = 0;
        }
        for slot in self.slots.iter_mut().take(if to < MOST { to + 1 } else { 0 }).skip(from) {
            if matches!(slot, Slot::Missing(_)) {
                *slot = Slot::Gone;
            }
        }
    }

    /// Det som ska begäras en gång till, för att det var så länge sedan.
    pub fn missing(&mut self, again: Duration, most: usize, now: Instant) -> Vec<(u32, u32)> {
        let mut out: Vec<(usize, usize)> = Vec::new();
        for (at, slot) in self.slots.iter_mut().enumerate() {
            let Slot::Missing(asked) = slot else { continue };
            if now.saturating_duration_since(*asked) < again {
                continue;
            }
            let full = out.len() == most;
            match out.last_mut() {
                Some((_, to)) if *to + 1 == at => *to = at,
                _ if full => break,
                _ => out.push((at, at)),
            }
            *asked = now;
        }
        out.into_iter().map(|(a, b)| (self.number(a), self.number(b))).collect()
    }

    /// När nästa paket ska lämnas ut.
    pub fn next_due(&self) -> Option<Instant> {
        self.slots.iter().find_map(|s| if let Slot::Here(due, _) = s { Some(*due) } else { None })
    }

    /// Nästa paket, när det är dags. Det som fattas före det är då för sent.
    pub fn pop(&mut self, now: Instant) -> Option<Vec<u8>> {
        let at = self.slots.iter().position(|s| matches!(s, Slot::Here(..)))?;
        if !matches!(&self.slots[at], Slot::Here(due, _) if *due <= now) {
            return None;
        }
        self.lost += at as u64;
        self.next = self.number(at + 1);
        let Slot::Here(_, data) = self.slots.drain(..=at).next_back()? else { return None };
        Some(data)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn vantar_ber_om_och_hoppar_over() {
        let start = Instant::now();
        let at = |ms: u64| start + Duration::from_millis(ms);
        let mut order = Order::new(NUMBERS - 1, 0, Duration::from_millis(100), start);
        let push = |order: &mut Order, number: u32, ms: u64, now: u64| order.push(number & NUMBERS, ms as u32 * 1000, vec![number as u8], at(now));
        assert_eq!(push(&mut order, NUMBERS - 1, 10, 12), None);
        assert_eq!(push(&mut order, 2, 40, 41), Some((NUMBERS, 1)));
        assert_eq!((order.reached(), order.pop(at(109)), order.pop(at(110))), (NUMBERS, None, Some(vec![0xfe])));
        assert_eq!(order.pop(at(111)), None);
        assert_eq!(order.missing(Duration::from_millis(50), 9, at(60)), []);
        assert_eq!(push(&mut order, 0, 20, 70), None);
        assert_eq!(order.missing(Duration::from_millis(50), 9, at(95)), [(NUMBERS, NUMBERS), (1, 1)]);
        assert_eq!(order.missing(Duration::from_millis(50), 9, at(96)), []);
        // Ett som aldrig kom hoppas över när nästa ska ut.
        assert_eq!((order.pop(at(119)), order.pop(at(120)), order.lost), (None, Some(vec![0]), 1));
        order.give_up(NUMBERS, 1);
        assert_eq!((order.reached(), order.pop(at(139)), order.pop(at(140)), order.lost), (3, None, Some(vec![2]), 2));
        assert_eq!(push(&mut order, 1, 30, 141), None);
        assert_eq!((order.pop(at(900)), order.room(), order.next_due()), (None, MOST, None));
        push(&mut order, 3 + MOST as u32, 50, 142);
        assert_eq!(order.room(), MOST);
        order.give_up(9, 3);
        order.give_up(3, 9);
    }

    /// Tiden slår runt efter 71 minuter, och en klocka som går fel följs.
    #[test]
    fn klockorna() {
        let start = Instant::now();
        let first = u32::MAX - 1_000_000;
        let mut order = Order::new(0, first, Duration::from_millis(100), start);
        // Sändarens klocka går en tiotusendel för sakta, i en timme.
        let (mut worst, mut previous) = (0i64, start);
        for n in 0..360_000u32 {
            let now = start + Duration::from_micros(u64::from(n) * 10_001);
            order.push(n, first.wrapping_add(n * 10_000), vec![], now);
            let due = order.next_due().unwrap();
            let wait = (due - now).as_micros() as i64;
            worst = worst.max((wait - 100_000).abs());
            assert!(due >= previous - Duration::from_millis(6));
            previous = due;
            assert!(order.pop(due).is_some());
        }
        assert!(worst < 3000, "{worst}");
    }
}
