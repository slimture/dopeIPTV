//! Taktstyrningen: vilket QP varje bild ska ha.
//!
//! En bild kostar ungefär sin svårighet, från en första titt på den, delat
//! med steget som koefficienterna delas med. Hur mycket lär sig modellen av
//! bilderna som har varit. Steget växer långsammare än svårigheten: i en
//! svår bild syns felen mindre, och en lätt ska vara fin.
use super::mb::Slice;
use super::steps::{HIGHEST, LOWEST};

#[derive(Debug, Clone, Copy, PartialEq)]
pub enum Rate {
    /// Samma kvalitet hela tiden, som ett QP: 18 är nästan felfritt, 23 bra
    /// och 28 synligt sämre. Takten blir vad den blir.
    Quality(f32),
    /// Bitar per sekund.
    Target {
        average: u32,
        /// Så fort får det gå in i en mottagare vars buffert, i bitar, aldrig
        /// ska bli tom.
        most: u32,
        buffer: u32,
    },
}

/// Så mycket av svårigheten slår igenom i steget.
const BEND: f64 = 0.4;
/// Svårigheten per makroblock där `Rate::Quality` är just det QP som sägs.
const USUAL: f64 = 160.0;
/// En referensbild håller längre än den syns, och är värd mindre steg.
const FINER: [f64; 3] = [1.0, 1.3, 1.1];
/// En bild förutsagd från en annan är ofta så här mycket lättare än ensam.
const EASIER: f64 = 0.5;
/// QP för en bild som nästan inget får kosta.
pub const BARE: f64 = HIGHEST as f64 + 1.0;
/// Hur länge det som har varit håller igen, i sekunder, och hur mycket.
const MEMORY: f64 = 8.0;
const HOLD: f64 = 0.35;

pub struct Control {
    rate: Rate,
    blocks: f64,
    per_second: f64,
    /// Bilder av varje slag i en del av strömmen.
    share: [f64; 3],
    /// Bitar gånger steg delat med svårigheten, per bildslag.
    model: [f64; 3],
    /// På sistone, hos bilder som förutsägs från andra: svårigheten, och
    /// medlet för dem som hör ihop.
    recent: [Option<[f64; 2]>; 3],
    /// Steget, som logaritm, som har gett rätt takt. Det som är nyast väger
    /// mest, men hoppar inte med varje bild.
    long: Option<f64>,
    /// Så många bilder är med i det.
    seen: f64,
    /// Bitar för mycket sedan start, och bitar i mottagarens buffert.
    over: f64,
    fill: f64,
    /// QP i förra bilden av varje slag.
    last: [Option<f64>; 3],
}

/// Det som avgör en bilds QP.
#[derive(Debug, Clone, Copy)]
pub struct Need {
    pub slice: Slice,
    /// Svårigheten, från bilden före och ur bilden själv.
    pub effort: f64,
    pub alone: f64,
    /// Medel för bilderna som hör ihop: en P-bild och B-bilderna före den.
    pub usual: f64,
    /// Så många bilder är det till nästa som står för sig själv.
    pub until: f64,
    /// Något helt annat än bilden före.
    pub cut: bool,
}

fn step(qp: f64) -> f64 {
    ((qp - 4.0) / 6.0).exp2()
}

fn qp(step: f64) -> f64 {
    4.0 + 6.0 * step.log2()
}

impl Control {
    /// `share` är hur många bilder av varje slag som en del av strömmen har.
    pub fn new(rate: Rate, blocks: usize, per_second: f64, share: [f64; 3]) -> Self {
        let fill = if let Rate::Target { buffer, .. } = rate { 0.9 * f64::from(buffer) } else { 0.0 };
        Self { rate, blocks: blocks as f64, per_second, share, model: [1.1, 0.9, 1.1], recent: [None; 3], long: None, seen: 0.0, over: 0.0, fill, last: [None; 3] }
    }

    /// Också en stillastående bild kostar något.
    fn effort(&self, effort: f64) -> f64 {
        effort + 6.0 * self.blocks
    }

    fn guess(&self, slice: Slice, effort: f64, qp: f64) -> f64 {
        self.model[slice as usize] * self.effort(effort) / step(qp)
    }

    /// Steget för en bild, delat med det gemensamma steget.
    fn bent(&self, slice: Slice, effort: f64) -> f64 {
        let effort = self.effort(effort) / self.blocks;
        // En I-bild ska passa ihop med bilderna runt den, som är lättare.
        let effort = if slice == Slice::I { effort * 0.5 } else { effort };
        (effort / USUAL).powf(BEND) * FINER[slice as usize]
    }

    /// Det gemensamma steget som ger en hel del av strömmen rätt storlek, om
    /// den fortsätter som nu.
    fn fitting(&self, need: &Need, average: f64) -> f64 {
        let cost = [Slice::P, Slice::B, Slice::I].into_iter().map(|slice| {
            let [effort, usual] = match slice {
                Slice::I => [need.alone; 2],
                _ => self.recent[slice as usize].filter(|_| !need.cut).unwrap_or([EASIER * need.alone; 2]),
            };
            self.share[slice as usize] * self.model[slice as usize] * self.effort(effort) / self.bent(slice, usual)
        });
        cost.sum::<f64>() * self.per_second / (average * self.share.iter().sum::<f64>())
    }

    /// Så här lång tid går från förra bilden till nästa, i sekunder.
    pub fn pass(&mut self, time: f64) {
        let Rate::Target { average, most, buffer } = self.rate else { return };
        // En lång stillbild ger ingen rätt att slösa sedan.
        self.over = (self.over - time * f64::from(average)).max(-2.0 * f64::from(average));
        self.fill = (self.fill + time * f64::from(most)).min(buffer.into());
    }

    pub fn choose(&mut self, need: &Need) -> f64 {
        let bent = self.bent(need.slice, need.usual);
        let (average, most, buffer) = match self.rate {
            Rate::Quality(quality) => return (f64::from(quality) + 6.0 * bent.log2()).clamp(f64::from(LOWEST), f64::from(HIGHEST)),
            Rate::Target { average, most, buffer } => (f64::from(average), f64::from(most), f64::from(buffer)),
        };
        let now = self.fitting(need, average).ln();
        let long = self.long.unwrap_or(now);
        let drift = (1.0 + self.over / (1.5 * average)).clamp(0.6, 2.0);
        let mut wanted = qp((now + HOLD * (long - now)).exp() * bent * drift);
        if let (Some(last), false) = (self.last[need.slice as usize], need.cut) {
            wanted = wanted.clamp(last - 3.0, last + 4.0);
        }
        // Bufferten: nästa I-bild ska få plats, och den här.
        let room = most / self.per_second;
        let next = self.guess(Slice::I, need.alone, wanted - 2.0).min(0.7 * buffer);
        let most = if need.slice == Slice::I {
            0.7 * self.fill
        } else {
            let until = need.until.max(1.0);
            let spare = (self.fill + until * room - 1.1 * next) / until;
            (1.5 * spare).max(0.4 * room).min(0.5 * self.fill)
        };
        let guess = self.guess(need.slice, need.effort, wanted);
        if guess > most {
            wanted += 6.0 * (guess / most.max(1.0)).log2();
        }
        wanted.clamp(f64::from(LOWEST) + 2.0, f64::from(HIGHEST))
    }

    /// Ett högre QP, om bilden blev större än mottagaren klarar. Är det redan
    /// det högsta blir svaret `BARE`.
    pub fn again(&self, bits: f64, qp: f64) -> Option<f64> {
        let Rate::Target { .. } = self.rate else { return None };
        let most = (0.9 * self.fill).max(1.0);
        let next = if qp >= f64::from(HIGHEST) { BARE } else { (qp + 1.0 + 7.0 * (bits / most).log2()).min(f64::from(HIGHEST)) };
        (bits > most && qp < BARE).then_some(next)
    }

    /// Bilden blev så här stor.
    pub fn settle(&mut self, need: &Need, qp: f64, bits: f64) {
        let kind = need.slice as usize;
        let seen = bits * step(qp) / self.effort(need.effort);
        if qp < BARE {
            self.model[kind] += 0.35 * (seen.clamp(self.model[kind] / 8.0, self.model[kind] * 8.0) - self.model[kind]);
        }
        self.last[kind] = Some(qp);
        if need.cut {
            self.recent = [None; 3];
        }
        if need.slice != Slice::I {
            let new = [need.effort, need.usual];
            let before = self.recent[kind].unwrap_or(new);
            self.recent[kind] = Some([0, 1].map(|n| before[n] + 0.3 * (new[n] - before[n])));
        }
        let Rate::Target { average, .. } = self.rate else { return };
        let now = self.fitting(need, average.into()).ln();
        let long = self.long.unwrap_or(now);
        self.seen = (self.seen + 1.0).min(MEMORY * self.per_second);
        self.long = Some(long + (now - long) / self.seen);
        self.over += bits;
        self.fill -= bits;
    }
}
