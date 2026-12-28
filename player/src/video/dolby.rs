//! Dolby Vision. Uppgifterna (RPU) följer med varje bild, och kurvorna i dem är
//! ur ETSI GS CCM 001, avsnitt 5.4.2. Resten av vägen står i uppgifterna, utom
//! ljusets väg från ögats tre färger till BT.2020.
//!
//! Profil 5 är ett enda lager i en egen färgrymd (IPT med PQ), som blir lila och
//! grön utan omräkningen. Profil 7 och 8 är en vanlig bild i HDR med uppgifter till:
//! då är kurvorna Dolbys egen färgsättning, och bilden är rätt också utan dem.
//!
//! Det som kommer ut är som en vanlig HDR10-bild: rött, grönt och blått i PQ
//! och BT.2020. Tonkurvan för skärmen kommer efteråt, i `light`.
use super::hevc::bits::{Bits, Fault, Res, unescape};
use super::light::{Grid, from_pq, inverse, times, to_pq, to_rgb, to_xyz};
use super::{Colour, Matrix, Picture, Pixels, Plane, Primaries, Sampling, Samples, Transfer, Vision};
use crate::demux::{Mastering, ts::crc32};
use std::sync::Arc;

/// Från XYZ till ögats tre sorters tappar (Hunt, Pointer och Estevez, för D65).
const EYE: Grid = [[0.400_24, 0.707_60, -0.080_81], [-0.226_30, 1.165_32, 0.045_70], [0.0, 0.0, 0.918_22]];
/// Så många delar har en kurva som mest.
const PIECES: usize = 16;
/// Tabellen för grafikkortet: så många par per rad, och så många rader.
pub const TABLE: (usize, usize) = (1024, 4);

#[derive(Debug, Clone, Copy, PartialEq)]
pub enum Piece {
    /// Talen framför 1, x och x².
    Curve([f64; 3]),
    /// Alla tre färgerna tillsammans: en konstant, och sju tal för varje potens.
    Mixed(f64, [[f64; 7]; 3]),
}

/// En färgs väg till HDR, i delar som var och en gäller från sin gräns.
#[derive(Debug, Clone, PartialEq)]
pub struct Curve {
    pub from: Vec<f64>,
    pub last: f64,
    pub pieces: Vec<Piece>,
}

#[derive(Debug, Clone, PartialEq)]
pub struct Dolby {
    pub curves: [Curve; 3],
    /// Dras av från det kurvorna ger, innan `matrix`.
    pub offset: [f64; 3],
    pub matrix: Grid,
    /// Från ögats tre färger till BT.2020, på ljus.
    pub linear: Grid,
    /// Ljusaste punkten på skärmen den gjordes för, i cd/m².
    pub brightest: Option<f64>,
    /// Bilden är en vanlig bild i HDR också utan det här (profil 7 och 8).
    pub over: bool,
}

/// Vad bilden bär för Dolby Vision, efter det som RPU:n säger. Kompatibiliteten i
/// profil 8 (HDR10 eller HLG) står inte där, utan i bildens egna färguppgifter.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Profile {
    /// Ett lager i egna färger.
    Five,
    /// HDR10 och ett lager till, som bara har kvar det RPU:n redan säger (MEL).
    Minimal,
    /// HDR10 och ett lager till med riktig bild (FEL).
    Full,
    /// En vanlig bild i HDR, med uppgifter till.
    Eight,
}

impl Profile {
    pub fn number(self) -> u8 {
        match self {
            Self::Five => 5,
            Self::Minimal | Self::Full => 7,
            Self::Eight => 8,
        }
    }
}

/// Kurvorna och numret som senare bilder pekar på dem med.
#[derive(Debug, Clone, PartialEq)]
pub struct Bend {
    id: u32,
    curves: [Curve; 3],
}

/// Uppgifterna om en bild.
#[derive(Debug, Clone, PartialEq)]
pub struct Rpu {
    pub profile: Profile,
    pub bend: Bend,
    /// Vägen till HDR. Saknas när uppgifterna inte har någon.
    pub dolby: Option<Dolby>,
    /// Ljusaste punkten i scenen, i PQ (0 till 1), när den är uppmätt.
    pub brightest: Option<f64>,
}

/// En NAL-enhet av typ 62, med huvudet. `before` är kurvorna från en tidigare bild i samma sekvens.
pub fn parse(nal: &[u8], before: Option<&Bend>) -> Res<Rpu> {
    let mut data = Vec::new();
    unescape(nal.get(2..).unwrap_or(&[]), &mut data, None);
    while data.pop_if(|b| *b == 0).is_some() {}
    // Först 0x19, sist en kontrollsumma och 0x80.
    let [0x19, inside @ .., _, _, _, _, 0x80] = &data[..] else { return Err(Fault::Invalid("RPU")) };
    if crc32(&data[1..data.len() - 1]) != 0 {
        return Err(Fault::Invalid("kontrollsumman i RPU"));
    }
    read(inside, before)
}

fn read(data: &[u8], before: Option<&Bend>) -> Res<Rpu> {
    let mut b = Bits::plain(data);
    if b.bits(6)? != 2 {
        return Err(Fault::Unsupported("rpu_type"));
    }
    let format = b.bits(11)?;
    let profile = b.bits(4)?;
    b.skip(4)?;
    if !b.flag()? || format & 0x700 != 0 {
        return Err(Fault::Unsupported("RPU utan sekvens"));
    }
    b.skip(1)?;
    let floats = match b.bits(2)? {
        0 => None,
        1 => Some(()),
        _ => return Err(Fault::Invalid("coefficient_data_type")),
    };
    let denominator = if floats.is_none() { b.ue_max(32, "coefficient_log2_denom")? } else { 0 };
    b.skip(2)?;
    let full = b.flag()?;
    // Bara profil 5 använder både den första sortens uppgifter och hela skalan.
    let five = match (profile, full) {
        (0, true) => true,
        (1, false) => false,
        _ => return Err(Fault::Unsupported("vdr_rpu_profile")),
    };
    let depth = b.ue_max(4, "BL_bit_depth_minus8")? + 8;
    // De övre åtta bitarna är något annat (ext_mapping_idc).
    let second = b.ue_max(0xffff, "EL_bit_depth_minus8")? & 0xff;
    if second > 8 {
        return Err(Fault::Invalid("EL_bit_depth_minus8"));
    }
    b.ue_max(8, "vdr_bit_depth_minus8")?;
    b.skip(5)?;
    let alone = b.flag()?;
    let (told, reused) = (b.flag()?, b.flag()?);
    if five && !alone {
        return Err(Fault::Unsupported("profil 5 med två lager"));
    }
    let mut profile = if five { Profile::Five } else if alone { Profile::Eight } else { Profile::Full };
    let bend = if reused {
        let id = b.ue()?;
        // Vilket lager det var står bara där kurvorna står.
        let same = before.filter(|bend| bend.id == id && alone);
        same.cloned().ok_or(Fault::Unsupported("RPU som bygger på något som saknas"))?
    } else {
        let (bend, minimal) = bend(&mut b, floats.is_some(), denominator, depth, (!alone).then_some(second + 8))?;
        if minimal {
            profile = Profile::Minimal;
        }
        bend
    };
    if !told {
        return Ok(Rpu { profile, bend, dolby: None, brightest: None });
    }
    for _ in 0..3 {
        b.ue()?; // Numren på uppgifterna, och om scenen är ny.
    }
    let mut grid = |unit: f64| -> Res<Grid> {
        let mut out = [[0.0; 3]; 3];
        for v in out.iter_mut().flatten() {
            *v = f64::from(b.bits(16)? as u16 as i16) / unit;
        }
        Ok(out)
    };
    let matrix = grid(8192.0)?;
    let mut offset = [0.0; 3];
    for v in &mut offset {
        *v = f64::from(b.bits(32)?) / 2f64.powi(28);
    }
    let mut eye = [[0.0; 3]; 3];
    for v in eye.iter_mut().flatten() {
        *v = f64::from(b.bits(16)? as u16 as i16) / 16384.0;
    }
    b.skip(16 * 3 + 32 + 5 + 2 + 2 + 2 + 12)?;
    let screen = from_pq(f64::from(b.bits(12)?) / 4095.0);
    b.skip(10)?;
    let dolby = Dolby {
        curves: bend.curves.clone(), offset, matrix, linear: times(from_eye(), eye), brightest: (screen >= 100.0).then_some(screen), over: !five,
    };
    // Det som följer är till för att ljuset ska bli bättre. Går det inte att läsa klarar vi oss utan.
    Ok(Rpu { profile, bend, dolby: Some(dolby), brightest: brightest(&mut b).ok().flatten() })
}

/// Kurvorna, och om lagret ovanpå är tomt (MEL). `second` är det lagrets bitar.
fn bend(b: &mut Bits, floats: bool, denominator: u32, depth: u32, second: Option<u32>) -> Res<(Bend, bool)> {
    let id = b.ue_max(15, "vdr_rpu_id")?;
    b.ue()?;
    b.ue()?;
    // Ett är ett steg över det högsta, även i standardens egen uträkning.
    let most = f64::from(1u32 << depth);
    let mut curves = [(); 3].map(|()| Curve { from: Vec::new(), last: 0.0, pieces: Vec::new() });
    for curve in &mut curves {
        let mut at = 0;
        for _ in 0..b.ue_max(PIECES as u32 - 1, "num_pivots_minus2")? + 2 {
            at += b.bits(depth)?;
            curve.from.push(f64::from(at) / most);
        }
        curve.last = curve.from.pop().unwrap();
    }
    if second.is_some() {
        if b.bits(3)? != 0 {
            return Err(Fault::Unsupported("NLQ_method_idc"));
        }
        b.skip(2 * depth)?;
    }
    if b.ue()? != 0 || b.ue()? != 0 {
        return Err(Fault::Unsupported("RPU i flera rutor"));
    }
    // Heltalet för sig och delen efter kommat för sig, eller ett flyttal.
    let single = |b: &mut Bits| b.bits(32).map(|v| f64::from(f32::from_bits(v))).and_then(|v| if v.is_finite() { Ok(v) } else { Err(Fault::Invalid("tal i RPU")) });
    let part = |b: &mut Bits| Ok(f64::from(b.bits(denominator)?) / 2f64.powi(denominator as i32));
    let number = |b: &mut Bits| if floats { single(b) } else { Ok(f64::from(b.se()?) + part(b)?) };
    for (n, curve) in curves.iter_mut().enumerate() {
        for _ in 0..curve.from.len() {
            curve.pieces.push(match b.ue_max(1, "mapping_idc")? {
                0 => {
                    let order = b.ue_max(1, "poly_order_minus1")? + 1;
                    if order == 1 && b.flag()? {
                        return Err(Fault::Unsupported("linear_interp_flag"));
                    }
                    let mut parts = [0.0; 3];
                    for part in &mut parts[..=order as usize] {
                        *part = number(b)?;
                    }
                    Piece::Curve(parts)
                }
                _ if n == 0 => return Err(Fault::Invalid("mapping_idc")),
                _ => {
                    let order = b.bits(2)? as usize + 1;
                    let constant = number(b)?;
                    let mut parts = [[0.0; 7]; 3];
                    for part in parts.get_mut(..order).ok_or(Fault::Invalid("mmr_order_minus1"))?.iter_mut().flatten() {
                        *part = number(b)?;
                    }
                    Piece::Mixed(constant, parts)
                }
            });
        }
    }
    let mut minimal = second.is_some();
    if let Some(bits) = second {
        for _ in 0..3 {
            let middle = b.bits(bits)?;
            let mut all = [0.0; 3]; // Största värdet, lutningen och tröskeln.
            for v in &mut all {
                *v = if floats { single(b)? } else { f64::from(b.ue()?) + part(b)? };
            }
            minimal &= middle == 0 && all == [1.0, 0.0, 0.0];
        }
    }
    Ok((Bend { id, curves }, minimal))
}

/// Scenens ljusaste punkt ur nivå 1 (max_pq). De andra nivåerna är för skärmar med Dolbys egen omräkning.
fn brightest(b: &mut Bits) -> Res<Option<f64>> {
    let count = b.ue_max(255, "num_ext_blocks")?;
    if count == 0 {
        return Ok(None);
    }
    while !b.aligned() {
        b.skip(1)?;
    }
    for _ in 0..count {
        let bits = b.ue_max(1024, "ext_block_length")? * 8;
        if b.bits(8)? == 1 && bits >= 36 {
            let [least, most, mean] = [b.bits(12)?, b.bits(12)?, b.bits(12)?];
            // Noll är inte uppmätt, och andra ordningar är nonsens.
            return Ok((most > 0 && least <= mean && mean <= most).then(|| f64::from(most) / 4095.0));
        }
        b.skip(bits)?;
    }
    Ok(None)
}

/// Så mycket av en PQ-skala i ett steg när scenens ljus avrundas uppåt, så att tonkurvan inte räknas
/// om för varje bild som skiljer obetydligt.
const LIGHT_STEP: f64 = 1.0 / 256.0;

/// Det som gäller en bild.
#[derive(Debug, Clone, PartialEq)]
pub struct Told {
    pub vision: Vision,
    pub dolby: Option<Arc<Dolby>>,
}

/// Följer uppgifterna från bild till bild i en ström.
#[derive(Debug, Default)]
pub struct Follower {
    bend: Option<Bend>,
    /// Den senaste vägen till HDR, och om den går att använda.
    last: Option<(Arc<Dolby>, bool)>,
    vision: Option<Vision>,
}

impl Follower {
    /// Det som gäller en bild som inte har sagt något än. Profil 5 går inte att visa utan kurvorna, så
    /// där gäller de förra. Annars är basbilden rätt som den är, och bara ljuset står kvar.
    pub fn before(&self) -> Option<Told> {
        let dolby = self.last.as_ref().filter(|(dolby, used)| *used && !dolby.over).map(|l| l.0.clone());
        self.vision.map(|vision| Told { vision, dolby })
    }

    /// `ten` är att bilden är HDR10 (PQ och BT.2020) med tio bitar, som kurvorna i profil 7 och 8 här räknar med.
    /// Går uppgifterna inte att lita på blir det som i `before`.
    pub fn next(&mut self, nal: &[u8], ten: bool) -> Option<Told> {
        let Ok(rpu) = parse(nal, self.bend.as_ref()) else { return self.before() };
        // En bild i profil 5 utan färguppgifter får de förra.
        if rpu.profile == Profile::Five && rpu.dolby.is_none() {
            return self.before();
        }
        let light = rpu.brightest.map_or(0.0, |b| from_pq((b / LIGHT_STEP).ceil() * LIGHT_STEP).ceil());
        let vision = Vision { profile: rpu.profile.number(), brightest: light as u16 };
        self.bend = Some(rpu.bend);
        self.vision = Some(vision);
        // I FEL räknar kurvorna med att lagret ovanpå läggs till efteråt. Utan det är basbilden bättre.
        let mut dolby = None;
        if let Some(new) = rpu.dolby.filter(|_| rpu.profile != Profile::Full) {
            // Oftast är det samma som sist, och då slipper grafikkortet en ny tabell.
            if self.last.as_ref().is_none_or(|(old, _)| **old != new) {
                let used = !new.over || new.suits();
                self.last = Some((Arc::new(new), used));
            }
            dolby = self.last.as_ref().filter(|(d, used)| *used && (ten || !d.over)).map(|l| l.0.clone());
        }
        Some(Told { vision, dolby })
    }
}

fn from_eye() -> Grid {
    inverse(times(EYE, to_xyz(Primaries::Bt2020)))
}

fn apply(grid: &Grid, v: [f64; 3]) -> [f64; 3] {
    grid.map(|row| row[0] * v[0] + row[1] * v[1] + row[2] * v[2])
}

impl Curve {
    fn piece(&self, value: f64) -> usize {
        self.from.iter().rposition(|&from| value >= from).unwrap_or(0)
    }

    fn within(&self, value: f64) -> f64 {
        value.min(self.last).max(self.from[0])
    }
}

/// Så långt från basbilden får kurvorna hamna, i PQ, när de läggs på en vanlig HDR10-bild. Dolbys
/// egen färgsättning får vara en annan, men färgtonen ska gå att känna igen.
const FURTHEST: f64 = 0.2;
/// Så långt från grått får det grå bli.
const MOST_TINT: f64 = 0.05;
/// Skillnader under ett halvt steg i tio bitar syns inte.
const NOTHING: f64 = 0.5 / 1023.0;

impl Dolby {
    /// Så långt från basbilden (HDR10 med tio bitar) som mest hamnar färgerna, och så långt från grått
    /// det grå, i PQ. Provat på grått och på sex färger i fyra styrkor.
    pub fn distance(&self) -> (f64, f64) {
        let grid = to_rgb(Matrix::Bt2020);
        let back = inverse(grid);
        let (mut far, mut tinted) = (0f64, 0f64);
        for n in 0..17 + 24 {
            let wanted: [f64; 3] = if n < 17 {
                [0.05 * n as f64; 3]
            } else {
                let (mix, level) = ((n - 17) % 6 + 1, 0.2 + 0.15 * ((n - 17) / 6) as f64);
                std::array::from_fn(|i| if mix >> i & 1 == 1 { level } else { 0.6 * level })
            };
            let [y, b, r] = apply(&back, wanted);
            let signal = [64.0 + 876.0 * y, 512.0 + 896.0 * b, 512.0 + 896.0 * r].map(|v| v.round() / 1024.0);
            let plain = apply(&grid, [(signal[0] * 1024.0 - 64.0) / 876.0, (signal[1] * 1024.0 - 512.0) / 896.0, (signal[2] * 1024.0 - 512.0) / 896.0]);
            let shown = self.show(signal);
            far = (0..3).map(|i| (shown[i] - plain[i].clamp(0.0, 1.0)).abs()).fold(far, f64::max);
            if n < 17 {
                tinted = tinted.max(shown.into_iter().fold(0.0, f64::max) - shown.into_iter().fold(1.0, f64::min));
            }
        }
        (far, tinted)
    }

    /// Ska kurvorna läggas på en HDR10-bild? Inte när de inte ändrar något, och inte när de hamnar så
    /// långt bort att de hör till något annat.
    fn suits(&self) -> bool {
        let (far, tinted) = self.distance();
        (NOTHING..FURTHEST).contains(&far) && tinted < MOST_TINT
    }

    /// Hela vägen från bildens tre värden, i delar av 2 upphöjt till antalet bitar, till rött, grönt och blått
    /// i PQ. Det är så här grafikkortet ska räkna, fast med `table`.
    pub fn show(&self, signal: [f64; 3]) -> [f64; 3] {
        let s: [f64; 3] = std::array::from_fn(|n| self.curves[n].within(signal[n]));
        let bent: [f64; 3] = std::array::from_fn(|n| {
            let curve = &self.curves[n];
            let value = match &curve.pieces[curve.piece(signal[n])] {
                Piece::Curve([a, b, c]) => a + s[n] * (b + s[n] * c),
                Piece::Mixed(constant, parts) => {
                    let each = [s[0], s[1], s[2], s[0] * s[1], s[0] * s[2], s[1] * s[2], s[0] * s[1] * s[2]];
                    let power = |v: f64, n: usize| v.powi(n as i32 + 1);
                    constant + parts.iter().enumerate().map(|(n, p)| p.iter().zip(each).map(|(p, v)| p * power(v, n)).sum::<f64>()).sum::<f64>()
                }
            };
            value.clamp(0.0, 1.0) - self.offset[n]
        });
        let light = apply(&self.matrix, bent).map(from_pq);
        apply(&self.linear, light).map(to_pq)
    }

    /// Tabellen för grafikkortet, `TABLE` par. De tre första raderna är en färg
    /// var: vad en vanlig kurva ger, och var i sista raden talen för en blandad
    /// del börjar, plus ett. Noll är en vanlig kurva. Där ligger konstanten och
    /// sedan 21 tal, och allra sist i raden de tre färgernas gränser.
    pub fn table(&self) -> Vec<[f32; 2]> {
        let mut out = vec![[0.0; 2]; TABLE.0 * TABLE.1];
        let (rows, parts) = out.split_at_mut(TABLE.0 * 3);
        let mut free = 0;
        for (row, curve) in rows.chunks_exact_mut(TABLE.0).zip(&self.curves) {
            let mut places = Vec::new();
            for piece in &curve.pieces {
                places.push(match piece {
                    Piece::Curve(_) => 0,
                    Piece::Mixed(constant, all) => {
                        let mut all = std::iter::once(constant).chain(all.iter().flatten()).map(|&v| v as f32);
                        for pair in &mut parts[free..free + 11] {
                            *pair = [all.next().unwrap(), all.next().unwrap()];
                        }
                        free += 11;
                        free - 10
                    }
                });
            }
            for (n, pair) in row.iter_mut().enumerate() {
                let value = n as f64 / TABLE.0 as f64;
                let s = curve.within(value);
                let at = curve.piece(value);
                let bent = match curve.pieces[at] {
                    Piece::Curve([a, b, c]) => (a + s * (b + s * c)).clamp(0.0, 1.0),
                    Piece::Mixed(..) => s,
                };
                *pair = [bent as f32, places[at] as f32];
            }
        }
        for (pair, curve) in parts[TABLE.0 - 3..].iter_mut().zip(&self.curves) {
            *pair = [curve.from[0] as f32, curve.last as f32];
        }
        out
    }

    /// Vad bilden är när den är omräknad.
    pub fn colour(&self, told: Colour) -> Colour {
        if self.over {
            return told;
        }
        let mastering = self.brightest.map(|b| Mastering { primaries: [(0, 0); 3], white: (0, 0), brightest: (b * 10_000.0) as u32, darkest: 0 });
        Colour {
            matrix: Matrix::Ipt, full_range: true, primaries: Primaries::Bt2020, transfer: Transfer::Pq,
            mastering: told.mastering.or(mastering), ..told
        }
    }

    /// Bilden som vanlig HDR10 med åtta bitar i 4:2:0, för dem som inte räknar
    /// om den själva. `picture` har redan åtta bitar.
    pub(super) fn plain(&self, picture: &Picture) -> (Colour, Pixels) {
        const SIDE: usize = 33;
        let part = |n: usize| n as f64 / (SIDE - 1) as f64;
        let table: Vec<[f32; 3]> = (0..SIDE * SIDE * SIDE)
            .map(|n| {
                let [r, g, b] = self.show([n / (SIDE * SIDE), n / SIDE % SIDE, n % SIDE].map(part));
                let y = 0.2627 * r + 0.6780 * g + 0.0593 * b;
                [16.0 + 219.0 * y, 128.0 + 224.0 * (b - y) / 1.8814, 128.0 + 224.0 * (r - y) / 1.4746].map(|v| v as f32)
            })
            .collect();
        let place = |v: u8| {
            let place = f32::from(v) / 256.0 * (SIDE - 1) as f32;
            let low = (place as usize).min(SIDE - 2);
            (low, place - low as f32)
        };
        let look = |s: [u8; 3]| {
            let place = s.map(place);
            let mut out = [0.0f32; 3];
            for corner in 0..8 {
                let (mut at, mut share) = (0, 1.0);
                for (n, (low, part)) in place.into_iter().enumerate() {
                    let up = corner >> n & 1;
                    at = at * SIDE + low + up;
                    share *= if up == 1 { part } else { 1.0 - part };
                }
                out.iter_mut().zip(table[at]).for_each(|(o, v)| *o += share * v);
            }
            out
        };
        let format = &picture.format;
        let (wide, high) = format.plane(1);
        let sources = [0, 1, 2].map(|n| {
            let view = picture.plane(n);
            let Samples::U8(samples) = view.samples else { unreachable!("åtta bitar") };
            (samples, view.stride)
        });
        let mut planes = [format.plane(0), (wide, high), (wide, high)].map(|(w, h)| Plane { data: vec![0u8; w * h], stride: w.max(1) });
        let size = format.plane(0);
        for y in 0..high {
            for x in 0..wide {
                let tints = [1, 2].map(|n| sources[n].0[y * sources[n].1 + x]);
                let (mut sum, mut count) = ([0.0; 2], 0.0);
                for (px, py) in [(0, 0), (1, 0), (0, 1), (1, 1)].map(|(i, j)| (2 * x + i, 2 * y + j)) {
                    if px < size.0 && py < size.1 {
                        let [light, a, b] = look([sources[0].0[py * sources[0].1 + px], tints[0], tints[1]]);
                        planes[0].data[py * size.0 + px] = (light + 0.5) as u8;
                        (sum, count) = ([sum[0] + a, sum[1] + b], count + 1.0);
                    }
                }
                for n in 0..2 {
                    planes[n + 1].data[y * wide + x] = (sum[n] / count + 0.5) as u8;
                }
            }
        }
        debug_assert!(format.sampling == Sampling::C420);
        (Colour { matrix: Matrix::Bt2020, full_range: false, ..format.colour }, planes.into())
    }
}
