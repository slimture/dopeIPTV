//! Från HDR och andra färgrymder till en vanlig skärm: kurvorna i ITU-R
//! BT.2100 (PQ och HLG), och tonomräkningen i `tone`. Ljus räknas här i delar
//! av vitt på en vanlig skärm, `WHITE`.
//!
//! Allt som en ritare behöver räknas ut här, så att alla (OpenGL, Metal) visar
//! samma sak: `Recipe` är färgerna, `Plan::curves` tabellerna, `Placing` var
//! punkterna ligger och `Plan::show` det facit som ritprogrammet ska följa.
use super::tone::Mapping;
use super::{Colour, Matrix, Primaries, Sampling, Transfer, VideoFormat};
use crate::draw::view::Place;

/// Vitt i vanlig bild när den visas bredvid HDR, i cd/m² (BT.2408).
pub const WHITE: f64 = 203.0;
/// Den skärm som HLG räknas om för, och ljusaste punkten när inget är sagt.
const USUAL: f64 = 1000.0;
/// Så ljust räcker tonkurvans tabell. PQ slutar på 49, och en ren färg blir
/// högst 1,7 gånger större när färgrymden byts.
pub const REACH: f64 = 100.0;
/// Kurvan i en vanlig skärm (BT.1886).
const GAMMA: f64 = 2.4;
/// Färger så här nära kanten av skärmens färgrymd trycks ihop i stället för
/// att klippas, för att skillnaderna utanför inte ska försvinna.
pub const EDGE: f64 = 0.9;

const M1: f64 = 2610.0 / 16384.0;
const M2: f64 = 2523.0 / 32.0;
const C1: f64 = 3424.0 / 4096.0;
const C2: f64 = 2413.0 / 128.0;
const C3: f64 = 2392.0 / 128.0;

/// PQ-värde till cd/m² (BT.2100, tabell 4).
pub fn from_pq(value: f64) -> f64 {
    let v = value.clamp(0.0, 1.0).powf(1.0 / M2);
    10_000.0 * ((v - C1).max(0.0) / (C2 - C3 * v)).powf(1.0 / M1)
}

pub fn to_pq(light: f64) -> f64 {
    let y = (light / 10_000.0).clamp(0.0, 1.0).powf(M1);
    ((C1 + C2 * y) / (1.0 + C3 * y)).powf(M2)
}

/// HLG-värde till ljuset framför kameran, 0 till 1 (BT.2100, tabell 5).
pub fn from_hlg(value: f64) -> f64 {
    let (a, b, c) = (0.178_832_77, 0.284_668_92, 0.559_910_73);
    let v = value.clamp(0.0, 1.0);
    if v <= 0.5 { v * v / 3.0 } else { (((v - c) / a).exp() + b) / 12.0 }
}

/// Rad för rad.
pub type Grid = [[f64; 3]; 3];

pub(super) fn times(a: Grid, b: Grid) -> Grid {
    std::array::from_fn(|y| std::array::from_fn(|x| (0..3).map(|i| a[y][i] * b[i][x]).sum()))
}

pub(super) fn inverse(m: Grid) -> Grid {
    let minor = |y: usize, x: usize| {
        let (a, b, c, d) = ((y + 1) % 3, (y + 2) % 3, (x + 1) % 3, (x + 2) % 3);
        m[a][c] * m[b][d] - m[a][d] * m[b][c]
    };
    let whole: f64 = (0..3).map(|x| m[0][x] * minor(0, x)).sum();
    std::array::from_fn(|y| std::array::from_fn(|x| minor(x, y) / whole))
}

/// Rött, grönt och blått till XYZ. Alla har samma vita punkt (D65).
pub(super) fn to_xyz(primaries: Primaries) -> Grid {
    let places = match primaries {
        Primaries::Bt2020 => [(0.708, 0.292), (0.170, 0.797), (0.131, 0.046)],
        Primaries::P3 => [(0.680, 0.320), (0.265, 0.690), (0.150, 0.060)],
        _ => [(0.640, 0.330), (0.300, 0.600), (0.150, 0.060)],
    };
    let xyz = |(x, y): (f64, f64)| [x / y, 1.0, (1.0 - x - y) / y];
    let columns = places.map(xyz);
    let plain: Grid = std::array::from_fn(|y| std::array::from_fn(|x| columns[x][y]));
    let white = xyz((0.3127, 0.3290));
    let back = inverse(plain);
    let share: [f64; 3] = std::array::from_fn(|y| (0..3).map(|i| back[y][i] * white[i]).sum());
    std::array::from_fn(|y| std::array::from_fn(|x| plain[y][x] * share[x]))
}

/// Byter färgrymd på ljus, rad för rad.
pub fn between(from: Primaries, to: Primaries) -> Grid {
    times(inverse(to_xyz(to)), to_xyz(from))
}

/// Allt som behövs för att visa bilden.
#[derive(Debug, Clone)]
pub struct Plan {
    /// Kurvan är HLG: ljuset beror på hela punktens ljusstyrka (OOTF).
    pub scene: bool,
    /// Från bildens färger till skärmens.
    pub gamut: Grid,
    /// Hur mjukt varje färg trycks ihop vid kanten.
    pub soft: [f64; 3],
    peak: f64,
    transfer: Transfer,
    wide: bool,
    mapping: Mapping,
}

/// Exponenten i HLG:s OOTF för en skärm på 1000 cd/m², minus ett.
pub const SCENE: f64 = 0.2;
/// Så ljust blir HLG:s högsta värde.
pub const SCENE_PEAK: f64 = USUAL / WHITE;

/// Bildens ljusaste punkt i cd/m², efter det som sägs om den.
pub fn peak(colour: &Colour) -> f64 {
    let measured = colour.light.map(|l| f64::from(l.0));
    let screen = colour.mastering.map(|m| f64::from(m.brightest) / 10_000.0);
    // Orimliga värden förekommer: då är det bättre att gissa.
    let sane = |v: &f64| (100.0..=10_000.0).contains(v);
    match colour.transfer {
        Transfer::Pq => measured.filter(sane).or(screen.filter(sane)).unwrap_or(USUAL),
        Transfer::Hlg => USUAL,
        Transfer::Sdr => WHITE,
    }
}

/// Det ljusaste som tonkurvan behöver rymma. Dolby Vision säger det för varje scen, och då slipper en
/// mörk scen bli mörkare för att det finns en explosion någon annanstans.
fn needed(colour: &Colour) -> f64 {
    let Some(scene) = colour.vision.map(|v| f64::from(v.brightest)).filter(|&b| b > 0.0) else { return peak(colour) };
    // Basbilden kan vara gjord för en mörkare skärm än uppgifterna.
    let said = colour.light.is_some() || colour.mastering.is_some() || colour.transfer == Transfer::Hlg;
    if said { scene.min(peak(colour)) } else { scene }
}

impl Plan {
    /// Inget när bilden redan passar skärmen. `wide` är en skärm som själv tar
    /// emot HDR (PQ i BT.2020). `colour` är från `Colour::resolved`.
    pub fn new(colour: &Colour, wide: bool) -> Option<Self> {
        Self::with(colour, wide, Mapping::default())
    }

    /// Med en annan tonkurva än den vanliga, för HDR på en vanlig skärm.
    pub fn with(colour: &Colour, wide: bool, mapping: Mapping) -> Option<Self> {
        let screen = if wide { Primaries::Bt2020 } else { Primaries::Bt709 };
        let right = if wide { Transfer::Pq } else { Transfer::Sdr };
        if (colour.primaries, colour.transfer) == (screen, right) {
            return None;
        }
        let gamut = between(colour.primaries, screen);
        // Hur långt utanför kanten rena färger och deras blandningar hamnar.
        let mut furthest = [1f64; 3];
        for mix in 1..7 {
            let light = gamut.map(|row| (0..3).filter(|i| mix >> i & 1 == 1).map(|i| row[i]).sum::<f64>());
            let top = light.into_iter().fold(0.0, f64::max);
            furthest = std::array::from_fn(|i| furthest[i].max(1.0 - light[i] / top));
        }
        // Det som ligger längst ut hamnar precis på kanten.
        let soft = furthest.map(|far| if far < 1.0 + 1e-6 { 1e9 } else { (far - EDGE) * (1.0 - EDGE) / (far - 1.0) });
        // Vanlig bild i en större färgrymd är inte ljusare än skärmen.
        let mapping = if colour.transfer == Transfer::Sdr { Mapping::default() } else { mapping };
        Some(Self { mapping, scene: colour.transfer == Transfer::Hlg, gamut, soft, peak: needed(colour), transfer: colour.transfer, wide })
    }

    /// Bildens värde till ljus. För HLG är det ljuset framför kameran.
    pub fn decode(&self, value: f64) -> f64 {
        match self.transfer {
            Transfer::Sdr => value.clamp(0.0, 1.0).powf(GAMMA),
            Transfer::Pq => from_pq(value) / WHITE,
            Transfer::Hlg => from_hlg(value),
        }
    }

    /// Så mycket ska ljuset minskas för att rymmas på skärmen.
    pub fn less(&self, light: f64) -> f64 {
        if self.wide {
            return 1.0;
        }
        let light = light.max(1e-9);
        let Mapping { curve, target } = self.mapping;
        curve.tone(light * WHITE, self.peak, target) / target / light
    }

    /// Kurvorna som tabell, 1024 par: `decode` av n / 1023, och `less` av
    /// REACH gånger (n / 1023) upphöjt till fyra. Däremellan rakt.
    pub fn curves(&self) -> Vec<[f32; 2]> {
        let place = |n: usize| n as f64 / 1023.0;
        (0..1024).map(|n| [self.decode(place(n)) as f32, self.less(REACH * place(n).powi(4)) as f32]).collect()
    }

    /// Hela vägen från bildens rött, grönt och blått till skärmens. Det är så
    /// här grafikkortet ska räkna, fast det slår upp kurvorna i tabeller.
    pub fn show(&self, signal: [f64; 3]) -> [f64; 3] {
        let mut light = signal.map(|v| self.decode(v));
        if self.scene {
            let whole = 0.2627 * light[0] + 0.6780 * light[1] + 0.0593 * light[2];
            light = light.map(|v| v * SCENE_PEAK * whole.powf(SCENE));
        }
        let light = self.gamut.map(|row| (0..3).map(|i| row[i] * light[i]).sum::<f64>());
        let top = light.into_iter().fold(0.0, f64::max);
        if top <= 0.0 {
            return [0.0; 3];
        }
        let shown: [f64; 3] = std::array::from_fn(|i| {
            let far = (1.0 - light[i] / top).max(0.0);
            let over = (far - EDGE).max(0.0);
            top * (1.0 - far.min(EDGE) - over / (1.0 + over / self.soft[i])).max(0.0)
        });
        // Varje färg för sig gör starkt ljus vitare, och alla lika mycket
        // behåller nyansen. Hälften av varje ser naturligast ut.
        let shown = shown.map(|v| v * 0.5 * (self.less(top) + self.less(v)));
        shown.map(|v| self.screen(v))
    }

    /// Ljuset som skärmens värde.
    pub fn screen(&self, light: f64) -> f64 {
        if self.wide { to_pq(light * WHITE) } else { light.min(1.0).powf(1.0 / GAMMA) }
    }
}

/// Hur ett formats värden blir färger på skärmen: värdena gånger `scale` minus
/// `black`, sedan `matrix`, sedan `plan` om den finns, sedan utjämningen.
#[derive(Debug, Clone)]
pub struct Recipe {
    pub scale: [f32; 3],
    pub black: [f32; 3],
    pub matrix: Grid,
    pub plan: Option<Plan>,
    /// Ett steg på skärmen, eller noll när ingen utjämning behövs.
    pub dither: f32,
    /// Ett steg på skärmen, också när `dither` är noll.
    pub step: f32,
    /// Hur mycket rött och blått väger i ljusheten på skärmen, för `View::tone`.
    pub weights: [f32; 2],
    made_for: (Colour, Sampling, (u8, u8), bool, bool, Mapping),
}

impl Recipe {
    pub fn new(format: &VideoFormat, wide: bool) -> Self {
        Self::with(format, wide, Mapping::default())
    }

    pub fn with(format: &VideoFormat, wide: bool, mapping: Mapping) -> Self {
        let colour = format.colours();
        let (mut scale, mut black) = ([0.0; 3], [0.0; 3]);
        for n in 0..3 {
            let light = n == 0 || colour.matrix == Matrix::Rgb;
            let unit = f64::from(1u32 << (format.bits(n).max(8) - 8));
            let most = 256.0 * unit - 1.0;
            let (low, span) = match (light, colour.full_range) {
                (true, true) => (0.0, most),
                (true, false) => (16.0 * unit, 219.0 * unit),
                (false, true) => (128.0 * unit, most),
                (false, false) => (128.0 * unit, 224.0 * unit),
            };
            // Färgen i svartvitt är noll, vad som än ligger i texturen.
            if n == 0 || format.sampling != Sampling::Mono {
                (scale[n], black[n]) = ((1.0 / span) as f32, (low / span) as f32);
            }
        }
        let plan = Plan::with(&colour, wide, mapping);
        // Åtta bitar som visas som de är behöver ingen utjämning. En yta för HDR har tio.
        let coarse = plan.is_none() && format.depth.0 <= 8 && format.depth.1 <= 8;
        let step = if wide { 1.0 / 1023.0 } else { 1.0 / 255.0 };
        let dither = if coarse { 0.0 } else { step };
        // Är färgerna omräknade är det skärmens som gäller.
        let shown = match &plan {
            Some(_) if wide => Matrix::Bt2020,
            Some(_) => Matrix::Bt709,
            None => colour.matrix,
        };
        let (red, blue) = weights(shown);
        Self { scale, black, matrix: to_rgb(colour.matrix), plan, dither, step, weights: [red as f32, blue as f32], made_for: Self::key(format, wide, mapping) }
    }

    fn key(format: &VideoFormat, wide: bool, mapping: Mapping) -> (Colour, Sampling, (u8, u8), bool, bool, Mapping) {
        // En skärm för HDR får inte scenens ljus, så där är receptet detsamma.
        let colour = Colour { vision: format.colour.vision.filter(|v| !wide && v.brightest > 0), ..format.colour };
        (colour, format.sampling, format.depth, format.height >= 720, wide, mapping)
    }

    /// Räknar de två likadant?
    pub fn same(&self, other: &Self) -> bool {
        self.made_for == other.made_for
    }

    /// Gäller receptet också för det här formatet?
    pub fn fits(&self, format: &VideoFormat, wide: bool, mapping: Mapping) -> bool {
        self.made_for == Self::key(format, wide, mapping)
    }
}

/// Hur mycket rött och blått väger i ljusheten.
fn weights(matrix: Matrix) -> (f64, f64) {
    match matrix {
        Matrix::Bt601 => (0.299, 0.114),
        Matrix::Bt2020 => (0.2627, 0.0593),
        _ => (0.2126, 0.0722),
    }
}

/// Från ljusstyrka och två färger till rött, grönt och blått.
pub(super) fn to_rgb(matrix: Matrix) -> Grid {
    if matrix == Matrix::Rgb {
        return [[0.0, 0.0, 1.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]];
    }
    let (red, blue) = weights(matrix);
    let green = 1.0 - red - blue;
    let (r, b) = (2.0 * (1.0 - red), 2.0 * (1.0 - blue));
    [[1.0, 0.0, r], [1.0, -b * blue / green, -r * red / green], [1.0, b, 0.0]]
}

/// Var i planen en plats i bilden (0 till 1 åt varje håll) ligger: gånger
/// `size`, och för färgen plus `shift1`. `step` är hur många av planets punkter
/// som ryms i en på skärmen, minst en.
#[derive(Debug, Clone, Copy)]
pub struct Placing {
    pub smaller: bool,
    pub size0: [f32; 2],
    pub size1: [f32; 2],
    pub shift1: [f32; 2],
    pub step0: [f32; 2],
    pub step1: [f32; 2],
}

impl Placing {
    /// `at` är var bilden visas, från `View::place`.
    pub fn new(format: &VideoFormat, at: &Place) -> Self {
        // Så stor blir hela bilden på skärmen, åt bildens egna håll.
        let [wide, high] = [at.area[2] as f32, at.area[3] as f32];
        let whole = |a: f32, b: f32| if a != 0.0 { wide / a.abs() } else { high / b.abs() };
        let shown = [whole(at.map[0], at.map[1]), whole(at.map[3], at.map[4])];
        let place = format.colour.place;
        // Hur långt till höger om och under ljusets första punkt färgens
        // första ligger (chroma_sample_loc_type i H.273).
        let offset = [f32::from(place % 2) / 2.0, [0.5, 0.0, 1.0][usize::from(place / 2).min(2)]];
        let (sx, sy) = format.sampling.shift();
        let size0 = [format.width as f32, format.height as f32];
        let less = [(1 << sx) as f32, (1 << sy) as f32];
        let step = [size0[0] / shown[0], size0[1] / shown[1]];
        let each = |f: &dyn Fn(usize) -> f32| [f(0), f(1)];
        Self {
            smaller: at.smaller,
            size0,
            size1: each(&|i| size0[i] / less[i]),
            shift1: each(&|i| if less[i] > 1.0 { 0.5 - (0.5 + offset[i]) / less[i] } else { 0.0 }),
            step0: each(&|i| step[i].max(1.0)),
            step1: each(&|i| (step[i] / less[i]).max(1.0)),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::demux::Mastering;
    use crate::video::tone::Curve;

    fn near(a: f64, b: f64, most: f64) {
        assert!((a - b).abs() <= most, "{a} men borde vara {b}");
    }

    #[test]
    fn kurvorna_foljer_standarderna() {
        // BT.2408, tabell 1: 203 cd/m² är 58 % i PQ och 75 % i HLG.
        near(to_pq(203.0), 0.5807, 1e-4);
        near(to_pq(1000.0), 0.7518, 1e-4);
        near(to_pq(100.0), 0.5081, 1e-4);
        near(from_hlg(0.75), 0.2650, 1e-4);
        near(1000.0 * from_hlg(0.75).powf(1.2), 203.0, 0.5);
        near(from_hlg(1.0), 1.0, 1e-6);
        near(from_hlg(0.5), 1.0 / 12.0, 1e-9);
        for i in 0..=100 {
            near(to_pq(from_pq(f64::from(i) / 100.0)), f64::from(i) / 100.0, 1e-6);
        }
    }

    #[test]
    fn tonkurvan_ar_jamn_och_nar_precis_fram() {
        for peak in [203.0, 400.0, 1000.0, 4000.0, 10_000.0] {
            near(Curve::Bt2390.tone(peak, peak, WHITE), WHITE, 1e-6);
            let shown: Vec<f64> = (0..=1000).map(|i| Curve::Bt2390.tone(from_pq(f64::from(i) / 1000.0), peak, WHITE)).collect();
            assert!(shown.windows(2).all(|p| p[1] >= p[0]), "{peak}");
        }
        // Mörkt lämnas i fred. Vitt på 203 blir 79 % av det ljusaste.
        near(Curve::Bt2390.tone(50.0, 1000.0, WHITE), 50.0, 1e-9);
        near(Curve::Bt2390.tone(203.0, 1000.0, WHITE), 160.0, 1.0);
    }

    #[test]
    fn fargrymderna_foljer_bt2087() {
        let right = [[1.6605, -0.5876, -0.0728], [-0.1246, 1.1329, -0.0083], [-0.0182, -0.1006, 1.1187]];
        let grid = between(Primaries::Bt2020, Primaries::Bt709);
        grid.iter().flatten().zip(right.iter().flatten()).for_each(|(a, b)| near(*a, *b, 1e-4));
    }

    #[test]
    fn inget_klipps_och_ljusast_foljer_uppgifterna() {
        let colour = Colour { transfer: Transfer::Pq, ..Colour::default() }.resolved(2160);
        let plan = Plan::new(&colour, false).unwrap();
        let steps = [0.0, 0.2, 0.4, 0.55, 0.7, 0.75];
        for n in 0..216 {
            let signal = [steps[n / 36], steps[n / 6 % 6], steps[n % 6]];
            let shown = plan.show(signal);
            assert!(shown.iter().all(|v| (0.0..=1.0).contains(v)), "{signal:?}: {shown:?}");
            // Grått förblir grått.
            assert!(signal[0] != signal[1] || signal[1] != signal[2] || (shown[0] - shown[1]).abs() + (shown[1] - shown[2]).abs() < 1e-6);
        }
        // Olika mättade färger utanför kanten förblir olika.
        let green = [0.0, 0.1, 0.2].map(|r| plan.show([r, 0.5, 0.1])[0]);
        assert!(green[0] < green[1] && green[1] < green[2], "{green:?}");
        let mastering = Some(Mastering { primaries: [(0, 0); 3], white: (0, 0), brightest: 40_000_000, darkest: 1 });
        assert_eq!(peak(&colour), 1000.0);
        assert_eq!(peak(&Colour { mastering, ..colour }), 4000.0);
        assert_eq!(peak(&Colour { mastering, light: Some((650, 100)), ..colour }), 650.0);
        assert_eq!(peak(&Colour { mastering, light: Some((3, 1)), ..colour }), 4000.0);
        assert!(Plan::new(&Colour::default().resolved(1080), false).is_none());
        assert!(Plan::new(&colour, true).is_none());
    }

    #[test]
    fn valen_andrar_bara_hdr_pa_vanlig_skarm() {
        let pq = Colour { transfer: Transfer::Pq, ..Colour::default() }.resolved(2160);
        let dark = Mapping { curve: Curve::Hable, target: 400.0 };
        let grey = |colour: &Colour, wide, mapping| Plan::with(colour, wide, mapping).unwrap().show([0.5; 3])[0];
        assert_eq!(grey(&pq, false, Mapping::default()), Plan::new(&pq, false).unwrap().show([0.5; 3])[0]);
        assert!(grey(&pq, false, dark) < grey(&pq, false, Mapping::default()) - 0.05);
        // En ljusare skärm behöver en svagare signal för samma ljus: 50 cd/m² är en åttondel av 400.
        let bright = Mapping { target: 400.0, ..Mapping::default() };
        let shown = Plan::with(&pq, false, bright).unwrap().show([to_pq(50.0); 3])[0];
        near(shown.powf(GAMMA) * 400.0, 50.0, 0.01);
        let wide = Colour { primaries: Primaries::Bt2020, transfer: Transfer::Sdr, ..Colour::default() };
        assert_eq!(grey(&wide, false, dark), grey(&wide, false, Mapping::default()));
        let hlg = Colour { transfer: Transfer::Hlg, ..pq };
        assert_eq!(grey(&hlg, true, dark), grey(&hlg, true, Mapping::default()), "en skärm för HDR räknar själv");
    }
}
