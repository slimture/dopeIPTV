//! Huvudena i ISO 14496-2: strömmens (6.2.3) och bildens (6.2.5).
use super::sprite::Trajectory;
use super::tables::{INTER_MATRIX, INTRA_MATRIX, TABLES};
use crate::demux::ColourInfo;
use crate::video::mpeg2::bits::Bits;

/// Det som gäller för hela strömmen.
#[derive(Clone, PartialEq)]
pub struct Layer {
    pub width: usize,
    pub height: usize,
    /// En bildpunkts form.
    pub aspect: (u32, u32),
    /// Steg i sekunden i bildernas klocka, och hur många bitar de tar.
    pub resolution: u32,
    time_bits: u32,
    /// Steg per bild, när det alltid är lika.
    pub step: Option<u32>,
    pub interlaced: bool,
    /// Rörelse för hela bilden: antalet punkter som följs, och log2 av
    /// steget de räknas i.
    pub sprite: Option<(usize, u32)>,
    pub mpeg_quant: bool,
    /// Intra och inter.
    pub matrices: [[u8; 64]; 2],
    pub quarter: bool,
    /// Bilden kan vara delad i paket.
    pub packets: bool,
    pub partitioned: bool,
    /// Inga bilder visas i en annan ordning än de kommer.
    pub low_delay: bool,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Kind {
    I,
    P,
    B,
    /// Som P, men med en rörelse för hela bilden.
    S,
}

#[derive(Clone)]
pub struct Vop {
    pub kind: Kind,
    /// Hela sekunder sedan de som gällde, och steg efter dem.
    pub seconds: u32,
    pub steps: u32,
    pub coded: bool,
    /// 0 avrundar uppåt, 1 nedåt.
    pub rounding: i32,
    /// Under det här värdet har likströmmen en egen tabell.
    pub dc_limit: i32,
    pub top_first: bool,
    pub alternate_scan: bool,
    pub quant: i32,
    /// Framåt och bakåt.
    pub f_code: [u32; 2],
    pub trajectory: Trajectory,
}

impl Layer {
    pub const fn mbs(&self) -> (usize, usize) {
        (self.width.div_ceil(16), self.height.div_ceil(16))
    }

    /// Inget när strömmen är trasig, eller använder något vi inte kan: former,
    /// lager på varandra, fasta sprites eller fler bitar än åtta.
    pub fn parse(bits: &mut Bits, version: u32) -> Option<Self> {
        bits.skip(9);
        let version = if bits.flag() {
            let version = bits.take(4);
            bits.skip(3);
            version
        } else {
            version
        };
        let aspect = match bits.take(4) {
            2 => (12, 11),
            3 => (10, 11),
            4 => (16, 11),
            5 => (40, 33),
            15 => (bits.take(8), bits.take(8)),
            _ => (1, 1),
        };
        let mut low_delay = false;
        if bits.flag() {
            let chroma = bits.take(2);
            low_delay = bits.flag();
            if bits.flag() {
                bits.skip(79);
            }
            if chroma != 1 {
                return None;
            }
        }
        if bits.take(2) != 0 {
            return None;
        }
        bits.skip(1);
        let resolution = bits.take(16).max(1);
        bits.skip(1);
        let time_bits = (32 - (resolution - 1).leading_zeros()).max(1);
        let step = if bits.flag() { Some(bits.take(time_bits)).filter(|&s| s > 0) } else { None };
        bits.skip(1);
        let width = bits.take(13) as usize;
        bits.skip(1);
        let height = bits.take(13) as usize;
        bits.skip(1);
        let interlaced = bits.flag();
        // Överlappande rörelse finns inte i någon profil med rektangulär bild.
        bits.skip(1);
        let sprite = match bits.take(if version == 1 { 1 } else { 2 }) {
            0 => None,
            2 => {
                let sprite = (bits.take(6) as usize, bits.take(2) + 1);
                // Ljusare och mörkare sprites hör till en annan profil.
                if sprite.0 > 3 || bits.flag() {
                    return None;
                }
                Some(sprite)
            }
            _ => return None,
        };
        if bits.flag() {
            return None;
        }
        let mut matrices = [INTRA_MATRIX, INTER_MATRIX];
        let mpeg_quant = bits.flag();
        if mpeg_quant {
            for matrix in &mut matrices {
                if bits.flag() {
                    load(bits, matrix);
                }
            }
        }
        let quarter = version != 1 && bits.flag();
        // Uppgifter om hur tung strömmen är finns inte i riktiga filer.
        if !bits.flag() {
            return None;
        }
        let packets = !bits.flag();
        let partitioned = bits.flag();
        // Koder som går att läsa baklänges.
        if partitioned && bits.flag() {
            return None;
        }
        if version != 1 && (bits.flag() || bits.flag()) {
            return None;
        }
        // Lager på varandra. Slutar huvudet före den biten är den noll.
        if bits.flag() || bits.overrun() {
            return None;
        }
        // Större än så är en trasig längd, och ska inte ta minne.
        let sane = (1..=4096).contains(&width) && (1..=2304).contains(&height) && aspect.0 > 0 && aspect.1 > 0;
        sane.then_some(Self {
            width, height, aspect, resolution, time_bits, step, interlaced, sprite, mpeg_quant, matrices, quarter, packets, partitioned, low_delay,
        })
    }

    /// Bildens form på skärmen.
    pub fn shape(&self) -> (u32, u32) {
        if self.aspect == (1, 1) { (0, 0) } else { (self.width as u32 * self.aspect.0, self.height as u32 * self.aspect.1) }
    }

    /// Hela sekunder, som ettor, och steg.
    fn time(&self, bits: &mut Bits) -> Option<(u32, u32)> {
        let mut seconds = 0;
        while bits.flag() {
            seconds += 1;
        }
        bits.skip(1);
        let steps = bits.take(self.time_bits);
        bits.skip(1);
        (!bits.overrun()).then_some((seconds, steps))
    }

    pub fn vop(&self, bits: &mut Bits) -> Option<Vop> {
        let kind = [Kind::I, Kind::P, Kind::B, Kind::S][bits.take(2) as usize];
        let (seconds, steps) = self.time(bits)?;
        let mut vop = Vop {
            kind, seconds, steps, coded: bits.flag(), rounding: 0, dc_limit: 0, top_first: true, alternate_scan: false, quant: 1, f_code: [1; 2],
            trajectory: Trajectory::default(),
        };
        if !vop.coded {
            return Some(vop);
        }
        if matches!(kind, Kind::P | Kind::S) {
            vop.rounding = bits.take(1) as i32;
        }
        vop.dc_limit = dc_limit(bits);
        if self.interlaced {
            vop.top_first = bits.flag();
            vop.alternate_scan = bits.flag();
        }
        if kind == Kind::S {
            vop.trajectory = Trajectory::parse(bits, self.sprite?.0)?;
        }
        vop.quant = bits.take(5) as i32;
        if kind != Kind::I {
            vop.f_code[0] = bits.take(3);
        }
        if kind == Kind::B {
            vop.f_code[1] = bits.take(3);
        }
        (vop.quant > 0 && vop.f_code[0] > 0 && vop.f_code[1] > 0 && !bits.overrun()).then_some(vop)
    }

    /// Det som upprepas ur bildens huvud i ett paket (6.2.5.2).
    pub fn repeated(&self, bits: &mut Bits, vop: &Vop) -> Option<()> {
        self.time(bits)?;
        bits.skip(2);
        dc_limit(bits);
        if vop.kind == Kind::S {
            Trajectory::parse(bits, self.sprite?.0)?;
        }
        match vop.kind {
            Kind::I => {}
            Kind::P | Kind::S => bits.skip(3),
            Kind::B => bits.skip(6),
        }
        Some(())
    }
}

fn dc_limit(bits: &mut Bits) -> i32 {
    [32, 13, 15, 17, 19, 21, 23, 0][bits.take(3) as usize]
}

/// Tar matrisen slut gäller det sista värdet för resten.
fn load(bits: &mut Bits, matrix: &mut [u8; 64]) {
    let mut last = 8;
    let mut ended = false;
    for &at in &TABLES.scans[0] {
        if !ended {
            match bits.take(8) as u8 {
                0 => ended = true,
                value => last = value,
            }
        }
        matrix[usize::from(at)] = last;
    }
}

/// Visual object: versionen, och färgerna om de står där.
pub fn object(bits: &mut Bits) -> (u32, Option<ColourInfo>) {
    let mut version = 1;
    if bits.flag() {
        version = bits.take(4);
        bits.skip(3);
    }
    let kind = bits.take(4);
    let mut colour = None;
    if matches!(kind, 1 | 2) && bits.flag() {
        bits.skip(3);
        let mut info = ColourInfo { full_range: Some(bits.flag()), ..ColourInfo::default() };
        if bits.flag() {
            (info.primaries, info.transfer, info.matrix) = (bits.take(8) as u8, bits.take(8) as u8, bits.take(8) as u8);
        }
        colour = Some(info).filter(|_| !bits.overrun());
    }
    (version, colour)
}
