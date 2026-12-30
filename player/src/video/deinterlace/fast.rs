//! The rows of the deinterlacing with the processor's wide registers. The answers are the same as
//! those of the plain code in `deinterlace.rs`, but everything is computed for a few pixels at a
//! time. Then it shows directly when the rest is not needed: if the picture stands still
//! the guess does not matter, and if it is even straight vertically no
//! slant can win.
use super::{DOUBT, PAD, PENALTY, REACH, SHARE, WIDE};
use crate::video::lanes::{Lanes, Path, Work};

/// A row that is missing, and what it is computed from. `T` is one or two bytes, and
/// the values have at most twelve bits.
pub struct Row<'a, T> {
    pub out: &'a mut [T],
    /// The adjacent rows in the field itself, with `PAD` extra pixels at each end.
    pub padded: [&'a [T]; 2],
    /// The next row outward on each side.
    pub far: [&'a [T]; 2],
    /// The same row in the fields before and after.
    pub times: [&'a [T]; 2],
    /// The adjacent rows, in the picture before and the picture after.
    pub before: [&'a [T]; 2],
    pub after: [&'a [T]; 2],
    /// Blocks that are not needed, and how wide they are: 16 or 32.
    pub whole: &'a [bool],
    pub block: usize,
    /// Bits beyond eight.
    pub extra: u32,
}

impl<T: Copy> Row<'_, T> {
    /// Computes the row, or says no when the plain code is needed.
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
        unreachable!("the plain path has its own code");
    }

    #[inline(always)]
    unsafe fn run<V: Lanes, H: Lanes>(self) {
        // SAFETY in the whole method: `run` above has checked that all rows are
        // `n` long and that `n` is at least 16, which is the most `V` takes. `x` is
        // at most `n - V::N`. From the longer rows at most REACH + 1 = PAD
        // pixels are read to each side.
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
            // The last step redoes a few pixels to come out even.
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
                // ( 9 * ( a + b ) - far + 8 ) >> 4, with half of the sum separately
                // so that twelve bits fit.
                let sum = a.plus(b);
                let far = V::read_dots(far_above.add(at)).plus(V::read_dots(far_below.add(at)));
                let rest = sum.and(one).times(V::all(8)).plus(sum.minus(far)).plus(V::all(8));
                let mut guess = sum.down::<1>().plus(rest.down::<4>());

                let left = V::read_dots(above.add(at).sub(1)).apart(V::read_dots(below.add(at).sub(1)));
                let right = V::read_dots(above.add(at + 1)).apart(V::read_dots(below.add(at + 1)));
                let mut cost = left.plus(a.apart(b)).plus(right).down::<{ SHARE as i32 }>().minus(doubt);
                // A slant costs at least its first step.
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

/// How much a row sticks out from its neighbors, and has changed, in every
/// block along the row. The rows come from the top, and all are equally long.
pub struct Measure<'a, T> {
    /// The picture itself: the row above, the row itself and the row below.
    pub this: [&'a [T]; 3],
    pub before: [&'a [T]; 3],
    /// The row above and the row itself.
    pub after: [&'a [T]; 2],
    /// Against the picture itself, against the one before, and the picture after against the picture itself.
    pub combs: &'a mut [[u32; 3]],
    /// Against the picture before and after.
    pub changes: &'a mut [[u32; 2]],
}

impl<T: Copy> Measure<'_, T> {
    /// Computes all complete blocks, and answers how many they are.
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
        unreachable!("the plain path has its own code");
    }

    #[inline(always)]
    unsafe fn run<V: Lanes, H: Lanes>(self) {
        let n = self.this[0].len();
        let zero = V::all(0);
        let [t0, t1, t2] = self.this.map(<[T]>::as_ptr);
        let [b0, b1, b2] = self.before.map(<[T]>::as_ptr);
        let [a0, a1] = self.after.map(<[T]>::as_ptr);
        for (block, (combs, changes)) in self.combs.iter_mut().zip(self.changes.iter_mut()).enumerate().take(n / WIDE) {
            // At most four rounds, and twelve bits, so the sums fit in sixteen.
            let (mut comb, mut change) = ([zero; 3], [zero; 2]);
            let mut at = block * WIDE;
            while at < (block + 1) * WIDE {
                // SAFETY: `run` above has checked that all rows are `n`
                // long, and the whole block is before `n`.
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

/// The smaller of two distances when they point the same way, otherwise zero.
#[inline(always)]
fn sticks_out<V: Lanes>(a: V, b: V) -> V {
    let zero = V::all(0);
    a.least(b).most(zero.minus(a.most(b))).most(zero)
}
