//! Motion candidates from the neighbors and the previous picture (6.5).
use super::tables::MV_REF_BLOCKS;
use super::tile::{HIGH_8, Mi, WIDE_8};

/// Row and column, in eighths of a pixel.
pub type Mv = [i16; 2];

/// Is the vector so small that it may have eighths? (use_mv_hp)
pub fn small(mv: Mv) -> bool {
    mv.iter().all(|v| v.unsigned_abs() >> 3 < 8)
}

/// The position of a block whose neighbors are searched.
pub struct Search<'a> {
    /// The units in the tile column, and the whole previous picture.
    pub grid: &'a [Mi],
    pub motion: Option<&'a [Mi]>,
    pub bias: &'a [bool; 4],
    pub row: usize,
    pub col: usize,
    pub start: usize,
    pub end: usize,
    pub mi_cols: usize,
    pub mi_rows: usize,
    pub size: usize,
    /// The parts nearest above and to the left.
    pub above: [[Mv; 2]; 2],
    pub left: [[Mv; 2]; 2],
    /// All neighbors in `MV_REF_BLOCKS` are inside the picture and the column.
    pub open: bool,
}

/// At most two different candidates.
#[derive(Default)]
struct List {
    mv: [Mv; 2],
    count: usize,
}

impl List {
    /// Tells whether the list is full.
    fn add(&mut self, mv: Mv) -> bool {
        if self.count == 0 {
            self.mv[0] = mv;
            self.count = 1;
        } else if mv != self.mv[0] {
            self.mv[1] = mv;
            return true;
        }
        false
    }
}

impl Search<'_> {
    #[inline(always)]
    fn candidate(&self, index: usize) -> Option<&Mi> {
        let [dy, dx] = MV_REF_BLOCKS[self.size][index];
        if self.open {
            let width = (self.end - self.start) as isize;
            let at = (self.row as isize + isize::from(dy)) * width + self.col as isize + isize::from(dx) - self.start as isize;
            return self.grid.get(at as usize);
        }
        let (row, col) = (self.row as isize + isize::from(dy), self.col as isize + isize::from(dx));
        let inside = row >= 0 && row < self.mi_rows as isize && col >= self.start as isize && col < self.end as isize;
        inside.then(|| &self.grid[row as usize * (self.end - self.start) + col as usize - self.start])
    }

    /// The context for inter_mode, from the two nearest.
    pub fn context(&self) -> usize {
        // mode_2_counter and counter_to_context: combined into one
        // table of what the two are: predicted, zero, new or intra.
        let weight = |i| match self.candidate(i).map(|mi| mi.mode) {
            None | Some(10 | 11) => 0,
            Some(13) => 1,
            Some(12) => 3,
            _ => 9,
        };
        match weight(0) + weight(1) {
            0 => 2,
            1 | 4 => 3,
            2 => 4,
            3 => 1,
            6 => 0,
            18 => 6,
            _ => 5,
        }
    }

    /// find_mv_refs. `part` is the part in a block below 8x8.
    pub fn find(&self, reference: u8, part: Option<usize>) -> [Mv; 2] {
        let mut list = List::default();
        self.collect(reference, part, &mut list);
        // MV_BORDER
        list.mv.map(|mv| self.clamp(mv, 128))
    }

    fn collect(&self, reference: u8, part: Option<usize>, list: &mut List) {
        for i in 0..8 {
            let Some(mi) = self.candidate(i) else { continue };
            let Some(which) = mi.refs.iter().position(|&r| r == reference) else { continue };
            let mv = match part {
                // idx_n_column_to_subblock
                Some(part) if i < 2 => {
                    if MV_REF_BLOCKS[self.size][i][1] == 0 { self.above[part & 1][which] } else { self.left[part >> 1][which] }
                }
                _ => mi.mv[which],
            };
            if list.add(mv) {
                return;
            }
        }
        let before = self.motion.map(|motion| motion[self.row * self.mi_cols + self.col]);
        if let Some(mi) = &before
            && let Some(which) = mi.refs.iter().position(|&r| r == reference)
            && list.add(mi.mv[which])
        {
            return;
        }
        for mi in (0..8).filter_map(|i| self.candidate(i)).chain(&before) {
            let turn = |which: usize| {
                let opposite = self.bias[usize::from(mi.refs[which])] != self.bias[usize::from(reference)];
                if opposite { mi.mv[which].map(|v| -v) } else { mi.mv[which] }
            };
            if mi.refs[0] > 0 && mi.refs[0] != reference && list.add(turn(0)) {
                return;
            }
            if mi.refs[1] > 0 && mi.refs[1] != reference && mi.mv[0] != mi.mv[1] && list.add(turn(1)) {
                return;
            }
        }
    }

    /// clamp_mv_row and clamp_mv_col
    fn clamp(&self, mv: Mv, border: i32) -> Mv {
        let side = |v: i16, at: usize, size: u8, total: usize| {
            let low = -(at as i32 * 64) - border;
            let high = (total as i32 - i32::from(size) - at as i32) * 64 + border;
            i32::from(v).max(low).min(high) as i16
        };
        [side(mv[0], self.row, HIGH_8[self.size], self.mi_rows), side(mv[1], self.col, WIDE_8[self.size], self.mi_cols)]
    }

    /// find_best_ref_mvs
    pub fn best(&self, mv: Mv, high_precision: bool) -> Mv {
        let mut mv = mv;
        if !(high_precision && small(mv)) {
            // Odd values are moved one step toward zero.
            mv = mv.map(|v| if v & 1 != 0 { v - v.signum() } else { v });
        }
        self.clamp(mv, (160 - 4) << 3)
    }
}

/// append_sub8x8_mvs. `done` is the parts that have already got their vector.
pub fn sub_block(search: &Search, reference: u8, part: usize, done: &[Mv; 4]) -> [Mv; 2] {
    let found = search.find(reference, Some(part));
    if part == 0 {
        return found;
    }
    let first = if part == 3 { done[2] } else { done[0] };
    let [a, b] = found;
    let rest = if part == 3 { [done[1], done[0], a, b] } else { [a, a, a, b] };
    [first, rest.into_iter().find(|mv| *mv != first).unwrap_or_default()]
}
