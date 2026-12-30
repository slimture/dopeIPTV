//! Conversions that are not linear, like HDR and the viewer's own colors, on the CPU.
//! The same calculation as the GPU does, with the curves in tables, but many pixels
//! at a time. The loops are short and without conditions, so that the compiler vectorizes them.
use super::flat::{RUN, WHITE};
use crate::draw::view::Tone;
use crate::video::light::{EDGE, REACH, Recipe, SCENE, SCENE_PEAK};

/// This many pixels at a time, one color by itself.
type Few = [f32; RUN];

/// How many steps the tables have, by the fourth root. That way the values are dense where it is dark.
const STEPS: usize = 4096;
/// All values that exist in sixteen bits from zero to `WHITE`.
const VALUES: usize = 1 << 14;

/// A curve, and how far it is to the next step.
struct Table(Box<[[f32; 2]; STEPS]>);

impl Table {
    fn new(of: impl Fn(f64) -> f64) -> Self {
        let value = |n: usize| of((n as f64 / (STEPS - 1) as f64).powi(4)) as f32;
        let mut steps = vec![[0.0; 2]; STEPS];
        let mut next = value(STEPS - 1);
        for n in (0..STEPS).rev() {
            let own = value(n);
            (steps[n], next) = ([own, next - own], own);
        }
        Self(steps.try_into().unwrap_or_else(|_| unreachable!()))
    }

    /// Linear between the steps. Below zero and above one the ends apply.
    #[inline(always)]
    fn of(&self, light: &mut Few) {
        let (mut at, mut low, mut more) = ([0i32; RUN], [0f32; RUN], [0f32; RUN]);
        for n in 0..RUN {
            light[n] = light[n].max(0.0).sqrt().sqrt().min(1.0) * (STEPS - 1) as f32;
            // SAFETY: from zero to `STEPS`, and `max` removes what is not a number.
            at[n] = unsafe { light[n].to_int_unchecked() };
        }
        for n in 0..RUN {
            [low[n], more[n]] = self.0[at[n] as usize % STEPS];
        }
        for n in 0..RUN {
            light[n] = low[n] + more[n] * (light[n] - at[n] as f32);
        }
    }
}

pub(super) struct Curves {
    recipe: Recipe,
    tone: Option<Tone>,
    plan: Option<Plan>,
    /// The viewer's gamma.
    power: Table,
}

struct Plan {
    /// The light for each value.
    decode: Box<[f32; VALUES]>,
    /// How much the light should be reduced, and how bright it then is on the screen.
    less: Table,
    screen: Table,
    /// HLG: what all the light in the pixel does to each color.
    scene: Option<Table>,
    gamut: [[f32; 3]; 3],
    soft: [f32; 3],
}

impl Curves {
    pub fn new(recipe: &Recipe, tone: Option<Tone>) -> Self {
        let plan = recipe.plan.as_ref().map(|plan| Plan {
            decode: (0..VALUES).map(|n| plan.decode((n as f64 / f64::from(WHITE)).min(1.0)) as f32).collect::<Vec<_>>().try_into().unwrap_or_else(|_| unreachable!()),
            less: Table::new(|v| plan.less(REACH * v)),
            screen: Table::new(|v| plan.screen(v)),
            scene: plan.scene.then(|| Table::new(|v| SCENE_PEAK * v.powf(SCENE))),
            gamut: plan.gamut.map(|row| row.map(|v| v as f32)),
            soft: plan.soft.map(|v| v as f32),
        });
        let power = tone.map_or(1.0, |tone| f64::from(tone.power));
        Self { recipe: recipe.clone(), tone, plan, power: Table::new(|v| v.powf(power)) }
    }

    /// Do they compute the same thing?
    pub fn fits(&self, recipe: &Recipe, tone: Option<Tone>) -> bool {
        self.recipe.same(recipe) && self.tone == tone
    }

    /// Red, green and blue, from zero to `WHITE` both before and after. The loops are
    /// written out, because a loop in a closure is not vectorized.
    #[inline(always)]
    pub fn bend(&self, colours: &mut [[i16; RUN]; 3]) {
        let mut shown = [[0f32; RUN]; 3];
        if let Some(plan) = &self.plan {
            plan.show(colours, &mut shown);
        } else {
            for i in 0..3 {
                for n in 0..RUN {
                    shown[i][n] = f32::from(colours[i][n]) * (1.0 / WHITE);
                }
            }
        }
        if let Some(Tone { matrix: m, offset, .. }) = &self.tone {
            let [red, green, blue] = shown;
            for i in 0..3 {
                for n in 0..RUN {
                    shown[i][n] = m[i] * red[n] + m[i + 3] * green[n] + m[i + 6] * blue[n] + offset;
                }
                self.power.of(&mut shown[i]);
            }
        }
        for i in 0..3 {
            for n in 0..RUN {
                // SAFETY: from zero to `WHITE`, and `max` removes what is not a number.
                colours[i][n] = unsafe { (shown[i][n].max(0.0).min(1.0) * WHITE + 0.5).to_int_unchecked::<i32>() } as i16;
            }
        }
    }
}

impl Plan {
    #[inline(always)]
    fn show(&self, colours: &[[i16; RUN]; 3], shown: &mut [Few; 3]) {
        let mut signal = [[0f32; RUN]; 3];
        for i in 0..3 {
            for n in 0..RUN {
                signal[i][n] = self.decode[colours[i][n] as usize % VALUES];
            }
        }
        if let Some(scene) = &self.scene {
            let mut by = [0f32; RUN];
            for n in 0..RUN {
                by[n] = 0.2627 * signal[0][n] + 0.6780 * signal[1][n] + 0.0593 * signal[2][n];
            }
            scene.of(&mut by);
            for light in &mut signal {
                for n in 0..RUN {
                    light[n] *= by[n];
                }
            }
        }
        let mut light = [[0f32; RUN]; 3];
        for i in 0..3 {
            let [r, g, b] = self.gamut[i];
            for n in 0..RUN {
                light[i][n] = r * signal[0][n] + g * signal[1][n] + b * signal[2][n];
            }
        }
        const NEAR: f32 = EDGE as f32;
        const REACHED: f32 = 1.0 / REACH as f32;
        let (mut top, mut whole, mut under) = ([0f32; RUN], [0f32; RUN], [0f32; RUN]);
        for n in 0..RUN {
            // Black must not become zero divided by zero.
            top[n] = light[0][n].max(light[1][n]).max(light[2][n]).max(1e-9);
            whole[n] = top[n] * REACHED;
            under[n] = 1.0 / top[n];
        }
        self.less.of(&mut whole);
        for i in 0..3 {
            let soft = 1.0 / self.soft[i];
            let (mut kept, mut own) = ([0f32; RUN], [0f32; RUN]);
            for n in 0..RUN {
                let far = (1.0 - light[i][n] * under[n]).max(0.0);
                let over = (far - NEAR).max(0.0);
                kept[n] = top[n] * (1.0 - far.min(NEAR) - over / (1.0 + over * soft)).max(0.0);
                own[n] = kept[n] * REACHED;
            }
            self.less.of(&mut own);
            for n in 0..RUN {
                shown[i][n] = kept[n] * 0.5 * (whole[n] + own[n]);
            }
            self.screen.of(&mut shown[i]);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::draw::view::View;
    use crate::video::{Colour, Primaries, Transfer, VideoFormat};

    /// Against the exact calculation, for colors spread over everything there is.
    #[test]
    fn raknar_som_planen() {
        let odd = View { brightness: 10.0, contrast: 20.0, saturation: 30.0, gamma: -40.0, ..View::default() };
        for (primaries, transfer) in [(Primaries::Bt2020, Transfer::Pq), (Primaries::Bt2020, Transfer::Hlg), (Primaries::Bt2020, Transfer::Sdr), (Primaries::P3, Transfer::Sdr), (Primaries::Bt709, Transfer::Sdr)] {
            let format = VideoFormat { width: 1920, height: 1080, depth: (10, 10), colour: Colour { primaries, transfer, ..Colour::default() }, ..VideoFormat::default() };
            let recipe = Recipe::new(&format, false);
            for tone in [None, odd.tone(0.2126, 0.0722)] {
                let curves = Curves::new(&recipe, tone);
                let mut worst = 0f32;
                for run in 0..20_000 {
                    // Three numbers that do not follow each other, evenly spread. Black and white first.
                    let place = |n: usize| (run * RUN + n) as f64;
                    let one = |by: f64, n: usize| if run == 0 { (n % 2) as f64 } else { (place(n) * by).fract() };
                    let signal = [0.819_172_5, 0.671_043_6, 0.549_700_5].map(|by| std::array::from_fn::<_, RUN, _>(|n| (one(by, n) * f64::from(WHITE)) as i16));
                    let mut got = signal;
                    curves.bend(&mut got);
                    for n in 0..RUN {
                        let value = signal.map(|c| f64::from(c[n]) / f64::from(WHITE));
                        let right = recipe.plan.as_ref().map_or(value, |plan| plan.show(value)).map(|v| v.clamp(0.0, 1.0) as f32);
                        let right = tone.map_or(right, |tone| tone.apply(right));
                        for i in 0..3 {
                            worst = worst.max((right[i] * 255.0 - f32::from(got[i][n]) / 64.0).abs());
                        }
                    }
                }
                println!("{primaries:?} {transfer:?}, egna färger {}: störst {worst:.3} steg", tone.is_some());
                assert!(worst < 0.25, "{primaries:?} {transfer:?}: {worst}");
            }
        }
    }
}
