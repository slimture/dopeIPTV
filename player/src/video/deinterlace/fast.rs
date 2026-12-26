//! Avflätningens rader med processorns breda register. Svaren är desamma som
//! den enkla kodens i `deinterlace.rs`, men allt räknas för några punkter i
//! taget. Då syns det direkt när resten inte behövs: står bilden still
//! spelar gissningen ingen roll, och är det jämnt rakt lodrätt kan ingen
//! lutning vinna.
use super::{DOUBT, PAD, PENALTY, REACH, SHARE, WIDE};
use crate::video::lanes::{Lanes, Path, Work};

/// En rad som saknas, och det den räknas ur. `T` är en eller två byte, och
/// värdena har högst tolv bitar.
pub struct Row<'a, T> {
    pub out: &'a mut [T],
    /// Raderna intill i den egna halvbilden, med `PAD` punkter extra i var ände.
    pub padded: [&'a [T]; 2],
    /// Nästa rad utåt på var sida.
    pub far: [&'a [T]; 2],
    /// Samma rad i halvbilderna före och efter.
    pub times: [&'a [T]; 2],
    /// Raderna intill, i bilden före och bilden efter.
    pub before: [&'a [T]; 2],
    pub after: [&'a [T]; 2],
    /// Rutor som inte behövs, och hur breda de är: 16 eller 32.
    pub whole: &'a [bool],
    pub block: usize,
    /// Bitar utöver åtta.
    pub extra: u32,
}

impl<T: Copy> Row<'_, T> {
    /// Räknar raden, eller säger nej när den enkla koden behövs.
    pub fn run(self, path: Path) -> bool {
        let n = self.out.len();
        if path == Path::PLAIN || n < 16 || self.extra > 4 || !matches!(self.block, 16 | 32) {
            return false;
        }
        assert!(matches!(size_of::<T>(), 1 | 2) && self.whole.len() * self.block >= n);
        assert!(self.padded.iter().all(|r| r.len() == n + 2 * PAD));
        assert!([self.far, self.times, self.before, self.after].iter().flatten().all(|r| r.len() == n));
        path.run(self);
        true
    }
}

impl<T: Copy> Work for Row<'_, T> {
    type Out = ();
    fn plain(self) {
        unreachable!("den enkla vägen har egen kod");
    }

    #[inline(always)]
    unsafe fn run<V: Lanes, H: Lanes>(self) {
        // SAFETY i hela metoden: `run` ovan har kontrollerat att alla rader är
        // `n` långa och att `n` är minst 16, som är det mesta `V` tar. `x` är
        // högst `n - V::N`. Från de längre raderna läses högst REACH + 1 = PAD
        // punkter åt var sida.
        let n = self.out.len();
        let [above, below] = self.padded.map(|r| unsafe { r.as_ptr().add(PAD) });
        let [far_above, far_below] = self.far.map(<[T]>::as_ptr);
        let [past, future] = self.times.map(<[T]>::as_ptr);
        let [above_before, below_before] = self.before.map(<[T]>::as_ptr);
        let [above_after, below_after] = self.after.map(<[T]>::as_ptr);
        let out = self.out.as_mut_ptr();
        let one = V::all(1);
        let most = V::all((256 << self.extra) - 1);
        let doubt = V::all(DOUBT << self.extra);
        let steps: [i16; REACH] = std::array::from_fn(|i| (PENALTY * (2 + i as i16)) << self.extra);
        let mut x = 0;
        while x < n {
            // Det sista steget tar om några punkter för att gå jämnt ut.
            if self.whole[x / self.block] {
                x += V::N;
                continue;
            }
            let at = x.min(n - V::N);
            x += V::N;
            unsafe {
                let (a, b) = (V::read_dots(above.add(at)), V::read_dots(below.add(at)));
                let (p, f) = (V::read_dots(past.add(at)), V::read_dots(future.add(at)));
                let still = p.plus(f).plus(one).down::<1>();
                let back = V::read_dots(above_before.add(at)).apart(a).plus(V::read_dots(below_before.add(at)).apart(b));
                let ahead = V::read_dots(above_after.add(at)).apart(a).plus(V::read_dots(below_after.add(at)).apart(b));
                let motion = p.apart(f).most(back).most(ahead).plus(one).down::<1>();
                if !motion.any() {
                    still.write_dots(out.add(at));
                    continue;
                }
                // ( 9 * ( a + b ) - far + 8 ) >> 4, med hälften av summan för sig
                // så att tolv bitar ryms.
                let sum = a.plus(b);
                let far = V::read_dots(far_above.add(at)).plus(V::read_dots(far_below.add(at)));
                let rest = sum.and(one).times(V::all(8)).plus(sum.minus(far)).plus(V::all(8));
                let mut guess = sum.down::<1>().plus(rest.down::<4>());

                let left = V::read_dots(above.add(at).sub(1)).apart(V::read_dots(below.add(at).sub(1)));
                let right = V::read_dots(above.add(at + 1)).apart(V::read_dots(below.add(at + 1)));
                let mut cost = left.plus(a.apart(b)).plus(right).down::<{ SHARE as i32 }>().minus(doubt);
                // En lutning kostar minst sitt första steg.
                if cost.above(V::all(steps[0])).any() {
                    for (i, &step) in steps.iter().enumerate() {
                        for lean in [-1 - i as isize, 1 + i as isize] {
                            let (a, b) = (above.add(at).offset(lean), below.add(at).offset(-lean));
                            let (middle_a, middle_b) = (V::read_dots(a), V::read_dots(b));
                            let left = V::read_dots(a.sub(1)).apart(V::read_dots(b.sub(1)));
                            let right = V::read_dots(a.add(1)).apart(V::read_dots(b.add(1)));
                            let new = left.plus(middle_a.apart(middle_b)).plus(right).plus(V::all(step));
                            let value = middle_a.plus(middle_b).plus(one).down::<1>();
                            guess = guess.choose(value, cost.above(new));
                            cost = cost.least(new);
                        }
                    }
                }
                let result = guess.most(still.minus(motion)).least(still.plus(motion));
                result.within(V::all(0), most).write_dots(out.add(at));
            }
        }
    }
}

/// Hur mycket en rad sticker ut från sina grannar, och har ändrats, i varje
/// ruta längs raden. Raderna kommer uppifrån, och alla är lika långa.
pub struct Measure<'a, T> {
    /// Den egna bilden: raden ovanför, raden själv och raden under.
    pub this: [&'a [T]; 3],
    pub before: [&'a [T]; 3],
    /// Raden ovanför och raden själv.
    pub after: [&'a [T]; 2],
    /// Mot den egna bilden, mot den före, och bilden efter mot den egna.
    pub combs: &'a mut [[u32; 3]],
    /// Mot bilden före och efter.
    pub changes: &'a mut [[u32; 2]],
}

impl<T: Copy> Measure<'_, T> {
    /// Räknar alla hela rutor, och svarar hur många de är.
    pub fn run(self, path: Path, extra: u32) -> usize {
        let n = self.this[0].len();
        if path == Path::PLAIN || extra > 4 {
            return 0;
        }
        assert!(matches!(size_of::<T>(), 1 | 2));
        assert!(self.this.iter().chain(&self.before).chain(&self.after).all(|r| r.len() == n));
        assert!(self.combs.len() >= n / WIDE && self.changes.len() >= n / WIDE);
        path.run(self);
        n / WIDE
    }
}

impl<T: Copy> Work for Measure<'_, T> {
    type Out = ();
    fn plain(self) {
        unreachable!("den enkla vägen har egen kod");
    }

    #[inline(always)]
    unsafe fn run<V: Lanes, H: Lanes>(self) {
        let n = self.this[0].len();
        let zero = V::all(0);
        let [t0, t1, t2] = self.this.map(<[T]>::as_ptr);
        let [b0, b1, b2] = self.before.map(<[T]>::as_ptr);
        let [a0, a1] = self.after.map(<[T]>::as_ptr);
        for (block, (combs, changes)) in self.combs.iter_mut().zip(self.changes.iter_mut()).enumerate().take(n / WIDE) {
            // Högst fyra varv, och tolv bitar, så summorna ryms i sexton.
            let (mut comb, mut change) = ([zero; 3], [zero; 2]);
            let mut at = block * WIDE;
            while at < (block + 1) * WIDE {
                // SAFETY: `run` ovan har kontrollerat att alla rader är `n`
                // långa, och hela rutan ligger före `n`.
                let [t0, t1, t2, b0, b1, b2, a0, a1] = [t0, t1, t2, b0, b1, b2, a0, a1].map(|p| unsafe { p.add(at) });
                let (t0, t1, t2) = unsafe { (V::read_dots(t0), V::read_dots(t1), V::read_dots(t2)) };
                let (b0, b1, b2) = unsafe { (V::read_dots(b0), V::read_dots(b1), V::read_dots(b2)) };
                let (a0, a1) = unsafe { (V::read_dots(a0), V::read_dots(a1)) };
                comb[0] = comb[0].plus(sticks_out(t1.minus(t0), t1.minus(t2)));
                comb[1] = comb[1].plus(sticks_out(t1.minus(b0), t1.minus(b2)));
                comb[2] = comb[2].plus(sticks_out(a1.minus(t0), a1.minus(t2)));
                change[0] = change[0].plus(t0.apart(b0)).plus(t1.apart(b1));
                change[1] = change[1].plus(t0.apart(a0)).plus(t1.apart(a1));
                at += V::N;
            }
            for i in 0..3 {
                combs[i] += comb[i].total() as u32;
            }
            for i in 0..2 {
                changes[i] += change[i].total() as u32;
            }
        }
    }
}

/// Det minsta av två avstånd när de pekar åt samma håll, annars noll.
#[inline(always)]
fn sticks_out<V: Lanes>(a: V, b: V) -> V {
    let zero = V::all(0);
    a.least(b).most(zero.minus(a.most(b))).most(zero)
}
