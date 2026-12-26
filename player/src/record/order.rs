//! Bara TS säger när en bild ska avkodas. För allt annat räknas det ut: bilderna
//! ligger i den ordning de avkodas, och tiderna är desamma som de visas, sorterade.
use super::Unit;
use std::cmp::Reverse;
use std::collections::BinaryHeap;

/// Så många bilder räcker för att se hur mycket de byter plats.
const LOOK: usize = 20;
/// Byter ingen plats i början kan de göra det senare. Att avkoda lite för tidigt
/// skadar inte, men för sent gör det.
const SPARE: i64 = 3;

#[derive(Default)]
pub struct Order {
    /// Det som väntar tills vi vet.
    held: Vec<Unit>,
    known: bool,
    /// Tiderna som inte är använda. Alltid lika många som bilder kan ligga före sin plats.
    times: BinaryHeap<Reverse<i64>>,
    last: Option<i64>,
}

impl Order {
    pub fn push(&mut self, unit: Unit, out: &mut impl FnMut(Unit)) {
        self.held.push(unit);
        if self.known || self.held.len() >= LOOK {
            self.flush(out);
        }
    }

    /// Lämnar ut allt, för att det inte kommer mer eller för att det räcker.
    pub fn flush(&mut self, out: &mut impl FnMut(Unit)) {
        if !self.known {
            self.look();
        }
        for mut unit in std::mem::take(&mut self.held) {
            if let Some(pts) = unit.pts {
                self.times.push(Reverse(pts));
                let least = self.times.peek().map_or(pts, |t| t.0);
                unit.order = match self.last {
                    // De byter plats mer än i början: då blir det en till som väntar.
                    Some(last) if least <= last => last + 1,
                    _ => {
                        self.times.pop();
                        least
                    }
                };
                self.last = Some(unit.order);
            } else {
                unit.order = self.last.unwrap_or(unit.order);
            }
            out(unit);
        }
    }

    fn look(&mut self) {
        let times: Vec<i64> = self.held.iter().filter_map(|u| u.pts).collect();
        if times.is_empty() {
            return;
        }
        let after = |(at, time): (usize, &i64)| times[..at].iter().filter(|t| *t > time).count() as i64;
        let delay = times.iter().enumerate().map(after).max().filter(|&d| d > 0).unwrap_or(SPARE);
        let mut sorted = times.clone();
        sorted.sort_unstable();
        let step = sorted.windows(2).map(|w| w[1] - w[0]).filter(|&s| s > 0).min().unwrap_or(3600);
        self.times.extend((1..=delay).map(|n| Reverse(sorted[0] - n * step)));
        self.known = true;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn orders(times: &[i64]) -> Vec<i64> {
        let mut order = Order::default();
        let mut out = Vec::new();
        let mut take = |u: Unit| out.push((u.order, u.pts.unwrap()));
        for &pts in times {
            order.push(Unit { pts: Some(pts), ..Unit::default() }, &mut take);
        }
        order.flush(&mut take);
        assert!(out.iter().all(|(order, pts)| order <= pts), "{out:?}");
        assert!(out.windows(2).all(|w| w[0].0 < w[1].0), "{out:?}");
        out.into_iter().map(|o| o.0).collect()
    }

    #[test]
    fn avkodas_fore_den_visas() {
        assert_eq!(orders(&[0, 10, 20, 30]), [-30, -20, -10, 0]);
        // I P B B, som i mpeg2, och en pyramid.
        assert_eq!(orders(&[0, 30, 10, 20, 60, 40, 50]), [-10, 0, 10, 20, 30, 40, 50]);
        assert_eq!(orders(&[0, 40, 20, 10, 30, 80, 60, 50, 70]), [-20, -10, 0, 10, 20, 30, 40, 50, 60]);
        // Pyramiden kommer först efter en stund.
        let mut late: Vec<i64> = (0..30).map(|n| n * 100).collect();
        late.extend([3400, 3200, 3100, 3300, 3800, 3600, 3500, 3700]);
        assert_eq!(orders(&late).len(), 38);
    }
}
