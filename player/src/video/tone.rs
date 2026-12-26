//! Hur starkt ljus trycks ihop för att rymmas på en vanlig skärm: vilken kurva,
//! och hur ljus skärmen är. Kurvorna räknar i cd/m², med svart på noll.
use super::light::{WHITE, from_pq, to_pq};

/// En namngiven kurva. Alla lämnar ljuset i fred när det redan ryms.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub enum Curve {
    /// BT.2390, som håller mörkt och mellantoner orörda.
    #[default]
    Bt2390,
    /// Det som inte ryms blir vitt.
    Clip,
    /// Rak upp till en gräns och sedan en mjuk båge som når precis fram.
    Mobius,
    /// Reinhards från 2002, med ljusaste punkten som vitt.
    Reinhard,
    /// John Hables från 2010: mörkare mellantoner och mycket teckning i det ljusa.
    Hable,
}

/// Upp till så stor del av skärmens ljus är `Mobius` rak.
const STRAIGHT: f64 = 0.3;

impl Curve {
    /// Ljus på en skärm som når `peak`, till en som når `target`.
    pub fn tone(self, light: f64, peak: f64, target: f64) -> f64 {
        if peak <= target {
            return light.min(target);
        }
        // I delar av skärmens ljus.
        let (x, most) = (light.clamp(0.0, peak) / target, peak / target);
        target
            * match self {
                Self::Bt2390 => return bt2390(light, peak, target),
                Self::Clip => x.min(1.0),
                Self::Mobius if x <= STRAIGHT => x,
                Self::Mobius => {
                    // Lutar 1 vid gränsen, och är 1 vid `most`.
                    let bend = (most - STRAIGHT) * (1.0 - STRAIGHT) / (most - 1.0);
                    let over = x - STRAIGHT;
                    STRAIGHT + over / (1.0 + over / bend)
                }
                Self::Reinhard => x * (1.0 + x / (most * most)) / (1.0 + x),
                Self::Hable => filmic(x) / filmic(most),
            }
            .min(1.0)
    }
}

/// Hables kurva med hans egna sex tal.
fn filmic(x: f64) -> f64 {
    let (a, b, c, d, e, f) = (0.15, 0.50, 0.10, 0.20, 0.02, 0.30);
    (x * (a * x + c * b) + d * e) / (x * (a * x + b) + d * f) - e / f
}

/// Tonkurvan i BT.2390-10, avsnitt 5.4.1.
fn bt2390(light: f64, peak: f64, target: f64) -> f64 {
    let top = to_pq(peak);
    let most = to_pq(target) / top;
    let knee = 1.5 * most - 0.5;
    let e = (to_pq(light) / top).min(1.0);
    if e <= knee {
        return light;
    }
    let t = (e - knee) / (1.0 - knee);
    let (t2, t3) = (t * t, t * t * t);
    let bent = (2.0 * t3 - 3.0 * t2 + 1.0) * knee + (t3 - 2.0 * t2 + t) * (1.0 - knee) + (3.0 * t2 - 2.0 * t3) * most;
    from_pq(bent * top).min(target)
}

/// Gränserna för `Mapping::target`, i cd/m².
pub const DIMMEST: f64 = 50.0;
pub const BRIGHTEST: f64 = 2000.0;

/// Tittarens val. Gäller bara HDR på en vanlig skärm.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Mapping {
    pub curve: Curve,
    /// Så ljust är skärmens vita, i cd/m². Är den ljusare ryms mer av det starka
    /// ljuset, och resten blir i gengäld mörkare i signalen.
    pub target: f64,
}

impl Default for Mapping {
    fn default() -> Self {
        Self { curve: Curve::default(), target: WHITE }
    }
}

impl Mapping {
    /// Namnen i `dope_set`. "auto" är det vi tycker är bäst, just nu BT.2390.
    pub fn curve(name: &str) -> Option<Curve> {
        Some(match name {
            "" | "auto" | "bt.2390" => Curve::Bt2390,
            "clip" => Curve::Clip,
            "mobius" => Curve::Mobius,
            "reinhard" => Curve::Reinhard,
            "hable" => Curve::Hable,
            _ => return None,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const ALL: [Curve; 5] = [Curve::Bt2390, Curve::Clip, Curve::Mobius, Curve::Reinhard, Curve::Hable];

    #[test]
    fn alla_kurvor_stiger_och_nar_precis_fram() {
        for curve in ALL {
            for target in [DIMMEST, 100.0, WHITE, 600.0, BRIGHTEST] {
                for peak in [100.0, 203.0, 1000.0, 4000.0, 10_000.0] {
                    let shown: Vec<f64> = (0..=1000).map(|i| curve.tone(from_pq(f64::from(i) / 1000.0), peak, target)).collect();
                    assert!(shown.windows(2).all(|p| p[1] >= p[0] - 1e-9), "{curve:?} {peak} {target}");
                    assert!(shown[0].abs() < 1e-9 && shown.iter().all(|v| (0.0..=target).contains(v)), "{curve:?} {peak} {target}");
                    let top = curve.tone(peak, peak, target);
                    assert!((top - peak.min(target)).abs() < 1e-6, "{curve:?}: {peak} blir {top} av {target}");
                }
            }
        }
    }

    #[test]
    fn kurvorna_vid_kanda_punkter() {
        let at = |curve: Curve, light| curve.tone(light, 1000.0, 200.0) / 200.0;
        assert_eq!(at(Curve::Clip, 100.0), 0.5);
        assert_eq!(at(Curve::Clip, 500.0), 1.0);
        assert!((at(Curve::Mobius, 50.0) - 0.25).abs() < 1e-12, "rak i det mörka");
        // Gränsen är en jämn övergång: samma lutning på båda sidor.
        let slope = |x: f64| (at(Curve::Mobius, x + 0.01) - at(Curve::Mobius, x)) * 200.0 / 0.01;
        assert!((slope(59.98) - slope(60.0)).abs() < 1e-3);
        // L(1 + L/25) / (1 + L) vid L = 1.
        assert!((at(Curve::Reinhard, 200.0) - 0.52).abs() < 1e-12);
        // Hables tal för hand: ((0,15 + 0,05) + 0,004) / ((0,15 + 0,5) + 0,06) - 1/15 vid 1.
        let hand = |x: f64| (x * (0.15 * x + 0.05) + 0.004) / (x * (0.15 * x + 0.5) + 0.06) - 1.0 / 15.0;
        assert!((at(Curve::Hable, 200.0) - hand(1.0) / hand(5.0)).abs() < 1e-12);
    }

    #[test]
    fn namnen() {
        for name in ["", "auto", "bt.2390", "clip", "mobius", "reinhard", "hable"] {
            assert!(Mapping::curve(name).is_some(), "{name}");
        }
        assert!(Mapping::curve("Hable").is_none() && Mapping::curve("spline").is_none());
    }
}
