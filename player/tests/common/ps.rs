//! Writes random but valid PS, which is put in the SBR extension.
use crate::made::{Random, Writer};
use dopeplayer::audio::aac::ps_tables as tables;

/// How large the description may be, so that SBR also fits.
const ROOM: usize = 1300;

#[derive(Clone)]
struct Row {
    last: Vec<i32>,
}

#[derive(Clone)]
pub struct Source {
    /// (number of groups, fine scale) and (number of groups, method B).
    levels: Option<(usize, bool)>,
    likeness: Option<(usize, bool)>,
    phases: bool,
    rows: [Row; 4],
    fresh: bool,
}

type Codes = [(u8, u32)];

fn put_row(out: &mut Writer, random: &mut Random, row: &mut Row, groups: usize, by_time: bool, books: [&Codes; 2], limits: (i32, i32), around: bool) {
    let middle = if around { 0 } else { books[0].len() as i32 / 2 };
    let mut below = 0;
    for last in &mut row.last[..groups] {
        let value = limits.0 + random.below((limits.1 - limits.0) as usize + 1) as i32;
        let mut step = value - if by_time { *last } else { below };
        if around {
            step &= 7;
        }
        let (size, code) = books[usize::from(by_time)][(step + middle) as usize];
        out.put(code as usize, u32::from(size));
        *last = value;
        below = value;
    }
}

impl Source {
    /// With phases they are always on, and the division never goes from fine to coarse.
    /// There FFmpeg keeps old values that no longer apply.
    pub fn new(phases: bool) -> Self {
        let rows = std::array::from_fn(|_| Row { last: vec![0; 34] });
        Self { levels: None, likeness: None, phases, rows, fresh: true }
    }

    pub fn frame(&mut self, random: &mut Random) -> Writer {
        loop {
            let mut next = self.clone();
            let frame = next.try_frame(random);
            if frame.len() < ROOM {
                *self = next;
                return frame;
            }
        }
    }

    fn try_frame(&mut self, random: &mut Random) -> Writer {
        let mut out = Writer::default();
        // Number two in the extension is PS.
        out.put(2, 2);
        let header = self.fresh || random.one_in(8);
        out.put(usize::from(header), 1);
        // After a switch it is not possible to start from the previous time.
        let mut restart = false;
        if header {
            restart = self.fresh || random.one_in(2);
            if restart {
                let mode = |random: &mut Random| (!random.one_in(6)).then(|| ([10, 20, 34][random.below(3)], random.one_in(2)));
                let fine = |s: &Self| [s.levels, s.likeness].iter().flatten().any(|m| m.0 == 34);
                let before = fine(self);
                loop {
                    self.levels = mode(random);
                    self.likeness = mode(random);
                    if !self.phases || self.levels.is_some() && fine(self) >= before {
                        break;
                    }
                }
            }
            for mode in [self.levels, self.likeness] {
                out.put(usize::from(mode.is_some()), 1);
                if let Some((groups, second)) = mode {
                    out.put([10, 20, 34].iter().position(|&g| g == groups).unwrap() + if second { 3 } else { 0 }, 3);
                }
            }
            out.put(usize::from(self.phases), 1);
        }
        let free = random.one_in(2);
        let choice = if restart && !free { 1 + random.below(3) } else { random.below(4) };
        out.put(usize::from(free), 1);
        out.put(choice, 2);
        let count = if free { choice + 1 } else { [0, 1, 2, 4][choice] };
        if free {
            let mut ends: Vec<usize> = Vec::new();
            while ends.len() < count {
                let end = random.below(32);
                if !ends.contains(&end) {
                    ends.push(end);
                }
            }
            ends.sort_unstable();
            ends.iter().for_each(|&end| out.put(end, 5));
        }
        let flag = |out: &mut Writer, random: &mut Random, part: usize| {
            let by_time = !(restart && part == 0) && random.one_in(2);
            out.put(usize::from(by_time), 1);
            by_time
        };
        if let Some((groups, fine)) = self.levels {
            let (books, most): ([&Codes; 2], _) = if fine {
                ([&tables::IID_FINE_BAND, &tables::IID_FINE_TIME], 15)
            } else {
                ([&tables::IID_BAND, &tables::IID_TIME], 7)
            };
            for part in 0..count {
                let by_time = flag(&mut out, random, part);
                put_row(&mut out, random, &mut self.rows[0], groups, by_time, books, (-most, most), false);
            }
        }
        if let Some((groups, _)) = self.likeness {
            for part in 0..count {
                let by_time = flag(&mut out, random, part);
                put_row(&mut out, random, &mut self.rows[1], groups, by_time, [&tables::ICC_BAND, &tables::ICC_TIME], (0, 7), false);
            }
        }
        if self.phases {
            let mut extra = Writer::default();
            extra.put(0, 2);
            extra.put(1, 1);
            let groups = match self.levels.unwrap().0 {
                10 => 5,
                20 => 11,
                _ => 17,
            };
            let books: [[&Codes; 2]; 2] = [[&tables::IPD_BAND, &tables::IPD_TIME], [&tables::OPD_BAND, &tables::OPD_TIME]];
            for part in 0..count {
                for (kind, books) in books.into_iter().enumerate() {
                    let by_time = flag(&mut extra, random, part);
                    put_row(&mut extra, random, &mut self.rows[2 + kind], groups, by_time, books, (0, 7), true);
                }
            }
            extra.put(0, 1);
            extra.align();
            let size = extra.len() / 8;
            out.put(size.min(15), 4);
            if size >= 15 {
                out.put(size - 15, 8);
            }
            out.add(&extra);
        }
        self.fresh = false;
        out
    }
}
