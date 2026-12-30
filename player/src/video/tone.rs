//! How strong light is compressed to fit on an ordinary screen: which curve, and how bright the
//! screen is. The curves compute in cd/m², with black at zero.
use super::light::{WHITE, from_pq, to_pq};

/// A named curve. All leave the light alone when it already fits.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub enum Curve {
    /// BT.2390, which keeps dark and midtones untouched.
    #[default]
    Bt2390,
    /// What does not fit becomes white.
    Clip,
    /// Straight up to a limit and then a soft bend that just reaches the end.
    Mobius,
    /// Reinhard's from 2002, with the brightest pixel as white.
    Reinhard,
    /// John Hable's from 2010: darker midtones and much detail in the highlights.
    Hable,
}

/// Up to this large a part of the screen's light `Mobius` is straight.
const STRAIGHT: f64 = 0.3;

impl Curve {
    /// Light on a screen that reaches `peak`, to one that reaches `target`.
    pub fn tone(self, light: f64, peak: f64, target: f64) -> f64 {
        if peak <= target {
            return light.min(target);
        }
        // In parts of the screen's light.
        let (x, most) = (light.clamp(0.0, peak) / target, peak / target);
        target
            * match self {
                Self::Bt2390 => return bt2390(light, peak, target),
                Self::Clip => x.min(1.0),
                Self::Mobius if x <= STRAIGHT => x,
                Self::Mobius => {
                    // Has slope 1 at the limit, and is 1 at `most`.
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

/// Hable's curve with his own six numbers.
fn filmic(x: f64) -> f64 {
    let (a, b, c, d, e, f) = (0.15, 0.50, 0.10, 0.20, 0.02, 0.30);
    (x * (a * x + c * b) + d * e) / (x * (a * x + b) + d * f) - e / f
}

/// The tone curve in BT.2390-10, section 5.4.1.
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

/// The limits for `Mapping::target`, in cd/m².
pub const DIMMEST: f64 = 50.0;
pub const BRIGHTEST: f64 = 2000.0;

/// The viewer's choice. Applies only to HDR on an ordinary screen.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Mapping {
    pub curve: Curve,
    /// The screen's white is this bright, in cd/m². If it is brighter, more of the strong light
    /// fits, and the rest in return becomes darker in the signal.
    pub target: f64,
}

impl Default for Mapping {
    fn default() -> Self {
        Self { curve: Curve::default(), target: WHITE }
    }
}

impl Mapping {
    /// The names in `dope_set`. "auto" is what we think is best, right now BT.2390.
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
        // The limit is a smooth transition: the same slope on both sides.
        let slope = |x: f64| (at(Curve::Mobius, x + 0.01) - at(Curve::Mobius, x)) * 200.0 / 0.01;
        assert!((slope(59.98) - slope(60.0)).abs() < 1e-3);
        // L(1 + L/25) / (1 + L) at L = 1.
        assert!((at(Curve::Reinhard, 200.0) - 0.52).abs() < 1e-12);
        // Hable's numbers by hand: ((0.15 + 0.05) + 0.004) / ((0.15 + 0.5) + 0.06) - 1/15 at 1.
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
