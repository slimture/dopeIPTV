//! Ett dåligt nät på låtsas, bara för prov: en resa med delar där det går olika
//! fort, kommer olika sent och ibland dör. Sitter mellan servern och den som
//! läser, efter krypteringen, så att HTTP, HTTPS, HLS och DASH bromsas lika.
//! Resan görs av `python/resa.py`, som bromsar på samma sätt.
use super::cancel::Cancel;
use super::error::{Error, Kind};
use super::socket::Stream;
use std::io::ErrorKind;
use std::str::FromStr;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex, MutexGuard};
use std::time::{Duration, Instant};

/// Så länge räcker det som får komma på en gång efter ett uppehåll, och minst.
const BURST: f64 = 0.25;
const LEAST: f64 = 65536.0;
/// Så lite är inte värt att läsa.
const PACKET: usize = 1400;
/// Så ofta ses det över, och när förbindelsen är död.
const NAP: Duration = Duration::from_millis(4);
const DEAD: Duration = Duration::from_millis(50);
/// Så många gånger fram och tillbaka tar en säker uppkoppling, mot en vanlig.
const SECURE: f64 = 3.0;
const MOST: usize = 10_000;

#[derive(Debug, Clone, Copy, PartialEq)]
enum Old {
    Keeps,
    Dies,
    Breaks,
}

#[derive(Debug, Clone, Copy, PartialEq)]
enum New {
    Opens,
    Waits,
    Refused,
    NoName,
}

#[derive(Debug, Clone, Copy)]
struct Part {
    from: f64,
    /// Så mycket har kommit innan den här delen, i bytes.
    sent: f64,
    /// Bytes per sekund.
    rate: f64,
    delay: f64,
    old: Old,
    new: New,
}

#[derive(Debug)]
pub struct Journey {
    parts: Vec<Part>,
    length: f64,
    total: f64,
    start: Instant,
    /// Det som har kommit fram, och det av det som får läsas.
    sent: f64,
    free: f64,
    begun: bool,
}

/// `sekunder sedan starten/del;del;...` där en del är `sekunder,kbit/s,ms,xy`.
impl FromStr for Journey {
    type Err = ();

    fn from_str(text: &str) -> Result<Self, ()> {
        let number = |text: &str, most: f64| text.parse::<f64>().ok().filter(|n| (0.0..=most).contains(n)).ok_or(());
        let (elapsed, rest) = text.split_once('/').ok_or(())?;
        let start = Instant::now().checked_sub(Duration::from_secs_f64(number(elapsed, 1e7)?)).ok_or(())?;
        let (mut parts, mut length, mut total) = (Vec::new(), 0.0, 0.0);
        for part in rest.split(';') {
            let [seconds, rate, delay, how] = part.split(',').collect::<Vec<_>>()[..] else { return Err(()) };
            let (seconds, rate, delay) = (number(seconds, 1e5)?, number(rate, 1e7)? * 125.0, number(delay, 1e4)? / 1000.0);
            let old = match how.as_bytes() {
                [b'k', _] => Old::Keeps,
                [b'd', _] => Old::Dies,
                [b'b', _] => Old::Breaks,
                _ => return Err(()),
            };
            let new = match how.as_bytes()[1] {
                b'o' => New::Opens,
                b'v' => New::Waits,
                b'n' => New::Refused,
                b'u' => New::NoName,
                _ => return Err(()),
            };
            if seconds <= 0.0 || parts.len() >= MOST {
                return Err(());
            }
            parts.push(Part { from: length, sent: total, rate, delay, old, new });
            length += seconds;
            total += seconds * rate;
        }
        Ok(Self { parts, length, total, start, sent: 0.0, free: 0.0, begun: false })
    }
}

impl Journey {
    /// Vilket varv, vilken del, och hur långt in i varvet.
    fn at(&self, time: f64) -> (f64, usize, f64) {
        let rounds = (time / self.length).floor();
        let time = time - rounds * self.length;
        (rounds, self.parts.partition_point(|p| p.from <= time).max(1) - 1, time)
    }

    fn sent(&self, time: f64) -> f64 {
        let (rounds, n, time) = self.at(time);
        rounds * self.total + self.parts[n].sent + (time - self.parts[n].from) * self.parts[n].rate
    }

    /// Så många bytes får läsas nu.
    fn room(&mut self, time: f64) -> usize {
        let part = self.parts[self.at(time).1];
        let sent = self.sent((time - part.delay / 2.0).max(0.0)).max(self.sent);
        if self.begun {
            self.free = (self.free + sent - self.sent).min((part.rate * BURST).max(LEAST));
        }
        (self.sent, self.begun) = (sent, true);
        // Utan nät kommer inte heller det som redan var på väg.
        if part.rate > 0.0 { self.free.max(0.0) as usize } else { 0 }
    }

    /// Vad som först har hänt med en förbindelse mellan två tider.
    fn fate(&self, since: f64, now: f64) -> Old {
        let (mut rounds, mut n, _) = self.at(since);
        loop {
            n += 1;
            if n == self.parts.len() {
                (rounds, n) = (rounds + 1.0, 0);
            }
            if rounds * self.length + self.parts[n].from > now {
                return Old::Keeps;
            }
            if self.parts[n].old != Old::Keeps {
                return self.parts[n].old;
            }
        }
    }
}

#[derive(Default)]
struct Shared {
    /// Vilken resa i ordningen. Noll är ingen.
    number: AtomicU64,
    journey: Mutex<Option<Journey>>,
}

/// Nätet som alla förbindelser delar. Går att byta medan de är öppna.
#[derive(Clone, Default)]
pub struct Simulation(Arc<Shared>);

/// En förbindelse: vilken resa den hör till, hur långt den är prövad och vad som hänt den.
#[derive(Debug, Clone, Copy)]
struct Life {
    number: u64,
    checked: f64,
    fate: Old,
}

impl Simulation {
    fn lock(&self) -> MutexGuard<'_, Option<Journey>> {
        self.0.journey.lock().unwrap_or_else(|e| e.into_inner())
    }

    pub fn set(&self, journey: Option<Journey>) {
        static NEXT: AtomicU64 = AtomicU64::new(1);
        let mut now = self.lock();
        let number = if journey.is_some() { NEXT.fetch_add(1, Ordering::Relaxed) } else { 0 };
        *now = journey;
        self.0.number.store(number, Ordering::Release);
    }

    fn is_on(&self) -> bool {
        self.0.number.load(Ordering::Acquire) != 0
    }

    /// Väntar så länge en uppkoppling tar, eller säger att det inte går.
    pub fn connect(&self, https: bool, cancel: &Cancel, deadline: Instant) -> Result<(), Error> {
        while self.is_on() {
            let Some(part) = self.lock().as_ref().map(|j| j.parts[j.at(j.start.elapsed().as_secs_f64()).1]) else { break };
            let left = deadline.saturating_duration_since(Instant::now());
            if left.is_zero() {
                return Err(Kind::Timeout.into());
            }
            if part.new == New::Waits {
                cancel.sleep(DEAD.min(left))?;
                continue;
            }
            let times = if https && part.new == New::Opens { SECURE } else { 1.0 };
            cancel.sleep(Duration::from_secs_f64(part.delay * times).min(left))?;
            return match part.new {
                New::Refused => Err(Kind::Io(ErrorKind::ConnectionRefused).into()),
                New::NoName => Err(Kind::Resolve.into()),
                _ => Ok(()),
            };
        }
        Ok(())
    }

    pub fn wrap(&self, inner: Box<dyn Stream>, cancel: &Cancel) -> Box<dyn Stream> {
        Box::new(Slow { inner, link: self.clone(), cancel: cancel.clone(), life: Life { number: 0, checked: 0.0, fate: Old::Keeps }, answer: None })
    }
}

struct Slow {
    inner: Box<dyn Stream>,
    link: Simulation,
    cancel: Cancel,
    life: Life,
    /// Tidigast då kommer svaret på det som skickades.
    answer: Option<Instant>,
}

impl Slow {
    /// Så många bytes får läsas nu, och vad som har hänt förbindelsen. Inget när ingen resa pågår.
    fn look(&mut self) -> Option<(usize, Old, f64)> {
        if !self.link.is_on() {
            return None;
        }
        let number = self.link.0.number.load(Ordering::Acquire);
        let mut journey = self.link.lock();
        let journey = journey.as_mut()?;
        let now = journey.start.elapsed().as_secs_f64();
        if self.life.number != number {
            self.life = Life { number, checked: now, fate: Old::Keeps };
        }
        if self.life.fate == Old::Keeps {
            self.life = Life { number, checked: now, fate: journey.fate(self.life.checked, now) };
        }
        Some((journey.room(now), self.life.fate, journey.parts[journey.at(now).1].delay))
    }
}

impl Stream for Slow {
    fn read(&mut self, out: &mut [u8], deadline: Instant) -> Result<usize, Error> {
        loop {
            let Some((room, fate, _)) = self.look() else { return self.inner.read(out, deadline) };
            let now = Instant::now();
            let left = deadline.saturating_duration_since(now);
            let nap = match fate {
                Old::Breaks => return Err(Kind::Io(ErrorKind::ConnectionReset).into()),
                Old::Dies => DEAD,
                Old::Keeps if room < PACKET.min(out.len()) => NAP,
                Old::Keeps => self.answer.map_or(Duration::ZERO, |at| at.saturating_duration_since(now)),
            };
            if !nap.is_zero() {
                self.cancel.sleep(nap.min(left))?;
                if nap >= left {
                    return Err(Kind::Timeout.into());
                }
                continue;
            }
            self.answer = None;
            let most = room.min(out.len());
            match self.inner.read(&mut out[..most], deadline.min(now + DEAD)) {
                Err(error) if error.kind == Kind::Timeout && left > DEAD => {}
                Ok(count) => {
                    if let Some(journey) = self.link.lock().as_mut() {
                        journey.free -= count as f64;
                    }
                    return Ok(count);
                }
                Err(error) => return Err(error),
            }
        }
    }

    fn write_all(&mut self, data: &[u8], deadline: Instant) -> Result<(), Error> {
        if let Some((_, fate, delay)) = self.look() {
            if fate == Old::Breaks {
                return Err(Kind::Io(ErrorKind::ConnectionReset).into());
            }
            self.answer = Some(Instant::now() + Duration::from_secs_f64(delay));
        }
        self.inner.write_all(data, deadline)
    }

    fn is_idle(&mut self) -> bool {
        self.look().is_none_or(|(_, fate, _)| fate != Old::Breaks) && self.inner.is_idle()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn raknar_ratt_over_varven() {
        let mut j: Journey = "0/2,800,100,ko;1,0,100,bn;1,1600,0,do".parse().unwrap();
        assert_eq!((j.length, j.total), (4.0, 400_000.0));
        for (time, sent) in [(1.0, 100_000.0), (2.5, 200_000.0), (3.5, 300_000.0), (5.0, 500_000.0)] {
            assert_eq!(j.sent(time), sent, "{time}");
        }
        for (since, now, fate) in [(0.0, 1.9, Old::Keeps), (0.0, 9.0, Old::Breaks), (2.1, 3.5, Old::Dies), (3.5, 5.9, Old::Keeps), (3.5, 6.0, Old::Breaks)] {
            assert_eq!(j.fate(since, now), fate, "{since} {now}");
        }
        assert_eq!(j.room(0.05), 0, "inget har hunnit fram");
        assert_eq!(j.room(0.55), 50_000);
        j.free -= 50_000.0;
        assert_eq!((j.room(1.95), j.room(2.5), j.room(3.0)), (65536, 0, 65536), "inget utan nät, och bara lite på en gång");
        for wrong in ["", "0/", "x/1,1,1,ko", "0/1,1,1", "0/0,1,1,ko", "0/1,1,1,k", "0/1,1,1,kx", "0/1,-1,1,ko", "0/1,NaN,1,ko", "-1/1,1,1,ko"] {
            assert!(wrong.parse::<Journey>().is_err(), "{wrong}");
        }
    }
}
