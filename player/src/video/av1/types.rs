//! What several parts of the decoder share: what is known about each 4x4 pixel
//! cell, and the film grain settings.
use std::marker::PhantomData;

/// A motion vector as in the standard: first vertical, then horizontal, in
/// eighths of a pixel.
pub type Mv = [i16; 2];

/// The block has no coefficients (Skips).
pub const MI_SKIP: u8 = 1;
/// The block predicts from another picture, or from the same one with intrabc (IsInters).
pub const MI_INTER: u8 = 2;
/// SkipModes.
pub const MI_SKIP_MODE: u8 = 4;
/// CompGroupIdxs.
pub const MI_COMP_GROUP_IDX: u8 = 8;
/// CompoundIdxs.
pub const MI_COMPOUND_IDX: u8 = 16;

/// How many bits up in `Mi::flags` SegmentIds is.
pub const MI_SEGMENT: u32 = 5;

/// What the standard saves for each cell of 4x4 luma pixels (MiRow, MiCol).
/// The names follow the arrays in the standard: MiSizes, YModes, RefFrames, Mvs and so on.
///
/// What only the block itself needs (TxSizes, DeltaLFs) is not here.
#[repr(C, align(8))]
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Mi {
    /// Mvs[row][col][list].
    pub mv: [Mv; 2],
    /// RefFrames: INTRA_FRAME (0) to ALTREF_FRAME (7), or NONE (-1).
    pub ref_frame: [i8; 2],
    /// YModes: the intra mode, or NEARESTMV and up.
    pub y_mode: u8,
    /// UVModes.
    pub uv_mode: u8,
    /// MiSizes: the size of the block, BLOCK_4X4 and up.
    pub mi_size: u8,
    /// InterTxSizes.
    pub inter_tx_size: u8,
    /// MI_SKIP, MI_INTER and the others, and SegmentIds from `MI_SEGMENT`.
    pub flags: u8,
    /// Two four-bit numbers (`pair`). With MI_INTER it is InterpFilters,
    /// otherwise PaletteSizes: a block never has both.
    pub either: u8,
}

const _: () = assert!(size_of::<Mi>() == 16);

impl Default for Mi {
    fn default() -> Self {
        Self { mv: [[0; 2]; 2], ref_frame: [0, -1], y_mode: 0, uv_mode: 0, mi_size: 0, inter_tx_size: 0, flags: 0, either: 0 }
    }
}

/// Two numbers below 16 in one byte, the first one lowest.
#[inline(always)]
pub const fn pair(two: [u8; 2]) -> u8 {
    two[0] & 15 | two[1] << 4
}

impl Mi {
    #[inline(always)]
    pub fn skip(&self) -> bool {
        self.flags & MI_SKIP != 0
    }

    #[inline(always)]
    pub fn is_inter(&self) -> bool {
        self.flags & MI_INTER != 0
    }

    /// SegmentIds.
    #[inline(always)]
    pub fn segment_id(&self) -> u8 {
        self.flags >> MI_SEGMENT
    }

    /// PaletteSizes for luma (0) or chroma (1).
    #[inline(always)]
    pub fn palette_size(&self, plane: usize) -> u8 {
        if self.is_inter() { 0 } else { self.either >> (4 * plane) & 15 }
    }

    /// InterpFilters, vertical and horizontal as in the standard. Only for blocks
    /// with MI_INTER.
    #[inline(always)]
    pub fn interp_filter(&self) -> [u8; 2] {
        [self.either & 15, self.either >> 4]
    }

    /// Mvs for both lists in one number, list 0 lowest and the row before
    /// the column.
    #[inline(always)]
    pub fn mvs(&self) -> u64 {
        // SAFETY: four 16-bit numbers are eight bytes without gaps.
        u64::from_le(unsafe { std::mem::transmute::<[Mv; 2], u64>(self.mv) })
    }

    #[inline(always)]
    pub fn skip_mode(&self) -> bool {
        self.flags & MI_SKIP_MODE != 0
    }
}

/// A grid for reading, row by row: `rows` by `cols`. Reading outside it
/// panics.
#[derive(Clone, Copy)]
pub struct GridRef<'a, T> {
    data: *const T,
    stride: usize,
    rows: usize,
    cols: usize,
    life: PhantomData<&'a [T]>,
}

/// The cells of the picture, 4x4 luma pixels each: `at(MiRow, MiCol)`.
///
/// The grid only has the number of the block that covers the cell, and the blocks are
/// stored separately in the order they were parsed. A block writes all its cells, and
/// a 4K picture has half a million: with the numbers it is a quarter as
/// much memory, and what is then read is close together.
#[derive(Clone, Copy)]
pub struct MiView<'a> {
    ids: GridRef<'a, u32>,
    blocks: *const Mi,
    len: usize,
}

// SAFETY: like `GridRef`.
unsafe impl Send for MiView<'_> {}
unsafe impl Sync for MiView<'_> {}

impl<'a> MiView<'a> {
    /// # Safety
    /// `blocks` must be `len` valid blocks that live for `'a`, and nobody
    /// may write in those that the numbers in the cells being read point to.
    pub unsafe fn new(ids: GridRef<'a, u32>, blocks: *const Mi, len: usize) -> Self {
        Self { ids, blocks, len }
    }

    /// A view where each cell is its own block, for the tests.
    #[cfg(test)]
    pub fn from_slice(data: &'a [Mi], stride: usize, rows: usize, cols: usize) -> Self {
        static EACH: std::sync::LazyLock<Vec<u32>> = std::sync::LazyLock::new(|| (0..1 << 20).collect());
        assert!(data.len() <= EACH.len());
        Self { ids: GridRef::from_slice(&EACH[..data.len()], stride, rows, cols), blocks: data.as_ptr(), len: data.len() }
    }

    #[inline(always)]
    pub fn rows(&self) -> usize {
        self.ids.rows()
    }

    #[inline(always)]
    pub fn cols(&self) -> usize {
        self.ids.cols()
    }

    #[inline(always)]
    pub fn at(&self, row: usize, col: usize) -> &'a Mi {
        self.block(*self.ids.at(row, col))
    }

    /// The numbers of the blocks in a part of a row. The same number is the same block.
    #[inline(always)]
    pub fn ids(&self, row: usize, col: usize, len: usize) -> &'a [u32] {
        self.ids.row(row, col, len)
    }

    #[inline(always)]
    pub fn block(&self, id: u32) -> &'a Mi {
        assert!((id as usize) < self.len);
        // SAFETY: the number is below `len`, and the rest was promised in `new`.
        unsafe { &*self.blocks.add(id as usize) }
    }
}

/// Block zero exists from the start and is a cell without content.
pub const BLANK: u32 = 0;

/// The number of blocks the grid needs room for: at most one per cell, and `BLANK`.
pub const fn blocks_in(rows: usize, cols: usize) -> usize {
    rows * cols + 1
}

/// The cells of the picture for writing, for one tile. Each tile has its own
/// part of the blocks.
pub struct MiMut<'a> {
    ids: GridMut<'a, u32>,
    blocks: *mut Mi,
    len: usize,
    /// The place for the next block, and the end of the tile's own part.
    next: usize,
    end: usize,
}

// SAFETY: like `GridMut`.
unsafe impl Send for MiMut<'_> {}

impl<'a> MiMut<'a> {
    /// # Safety
    /// `blocks` must be `len` valid blocks that live for `'a`. As for
    /// `GridMut::new`, and nobody else may write in the blocks that `area` gives.
    pub unsafe fn new(ids: GridMut<'a, u32>, blocks: *mut Mi, len: usize) -> Self {
        Self { ids, blocks, len, next: 0, end: 0 }
    }

    /// The tile's own part of the blocks: the cells in the rows and the columns. Parts that
    /// do not overlap in the picture do not overlap among the blocks either.
    pub fn area(&mut self, rows: std::ops::Range<usize>, cols: std::ops::Range<usize>) {
        // The blocks of the rows first, and within them those of the columns.
        let first = 1 + rows.start * self.ids.cols() + cols.start * rows.len();
        self.next = first.min(self.len);
        self.end = (first + rows.len() * cols.len()).min(self.len);
    }

    #[inline(always)]
    pub fn rows(&self) -> usize {
        self.ids.rows()
    }

    #[inline(always)]
    pub fn cols(&self) -> usize {
        self.ids.cols()
    }

    /// The same grid for reading.
    #[inline(always)]
    pub fn as_ref(&self) -> MiView<'a> {
        MiView { ids: self.ids.as_ref(), blocks: self.blocks, len: self.len }
    }

    #[inline(always)]
    pub fn at(&self, row: usize, col: usize) -> &Mi {
        self.as_ref().at(row, col)
    }

    /// A block over `h` rows and `w` columns from (row, col). What
    /// ends up outside the grid is skipped.
    #[inline]
    pub fn put(&mut self, row: usize, col: usize, h: usize, w: usize, value: Mi) {
        // Each block has at least one cell of its own in the tile's own part, so there is
        // always room.
        if self.next >= self.end {
            debug_assert!(false, "more blocks than cells");
            return;
        }
        // SAFETY: the place lies in the tile's own part, and no number that
        // anyone reads points to it yet.
        unsafe { self.blocks.add(self.next).write(value) };
        self.ids.fill(row, col, h, w, self.next as u32);
        self.next += 1;
    }

    /// Cells without content.
    pub fn blank(&mut self, row: usize, col: usize, h: usize, w: usize) {
        self.ids.fill(row, col, h, w, BLANK);
    }
}

/// A grid of one's own, for code that parses tiles without the whole decoder.
pub struct MiGrid {
    ids: Vec<u32>,
    blocks: Vec<Mi>,
    rows: usize,
    cols: usize,
}

impl MiGrid {
    /// All cells are `value`.
    pub fn new(rows: usize, cols: usize, value: Mi) -> Self {
        Self { ids: vec![BLANK; rows * cols], blocks: vec![value; blocks_in(rows, cols)], rows, cols }
    }

    pub fn view(&self) -> MiView<'_> {
        MiView { ids: GridRef::from_slice(&self.ids, self.cols, self.rows, self.cols), blocks: self.blocks.as_ptr(), len: self.blocks.len() }
    }

    pub fn view_mut(&mut self) -> MiMut<'_> {
        let ids = GridMut::from_slice(&mut self.ids, self.cols, self.rows, self.cols);
        MiMut { ids, blocks: self.blocks.as_mut_ptr(), len: self.blocks.len(), next: 0, end: 0 }
    }
}

// SAFETY: the view is a pointer with dimensions; see `new`.
unsafe impl<T: Sync> Send for GridRef<'_, T> {}
unsafe impl<T: Sync> Sync for GridRef<'_, T> {}

impl<'a, T> GridRef<'a, T> {
    /// # Safety
    /// `data` must cover `stride * (rows - 1) + cols` cells and live for
    /// `'a`, and nobody may write in the cells that are read through the view.
    pub unsafe fn new(data: *const T, stride: usize, rows: usize, cols: usize) -> Self {
        assert!(cols <= stride || rows <= 1);
        Self { data, stride, rows, cols, life: PhantomData }
    }

    pub fn from_slice(data: &'a [T], stride: usize, rows: usize, cols: usize) -> Self {
        assert!(cols <= stride && (rows == 0 || stride * (rows - 1) + cols <= data.len()));
        Self { data: data.as_ptr(), stride, rows, cols, life: PhantomData }
    }

    #[inline(always)]
    pub fn rows(&self) -> usize {
        self.rows
    }

    #[inline(always)]
    pub fn cols(&self) -> usize {
        self.cols
    }

    #[inline(always)]
    pub fn at(&self, row: usize, col: usize) -> &'a T {
        assert!(row < self.rows && col < self.cols);
        // SAFETY: the cell lies within what was promised in `new`.
        unsafe { &*self.data.add(row * self.stride + col) }
    }

    /// A part of a row: `len` cells from `col`.
    #[inline(always)]
    pub fn row(&self, row: usize, col: usize, len: usize) -> &'a [T] {
        assert!(row < self.rows && col <= self.cols && len <= self.cols - col);
        // SAFETY: the piece lies within what was promised in `new`.
        unsafe { std::slice::from_raw_parts(self.data.add(row * self.stride + col), len) }
    }
}

/// A grid for writing. Several threads can each have a view of the same grid as
/// long as they keep to their own parts; whoever creates the view promises that. Reading
/// or writing outside it panics.
#[derive(Clone, Copy)]
pub struct GridMut<'a, T> {
    data: *mut T,
    stride: usize,
    rows: usize,
    cols: usize,
    life: PhantomData<&'a mut [T]>,
}

// SAFETY: the view is a pointer with dimensions; see `new`.
unsafe impl<T: Send + Sync> Send for GridMut<'_, T> {}
unsafe impl<T: Send + Sync> Sync for GridMut<'_, T> {}

impl<'a, T> GridMut<'a, T> {
    /// # Safety
    /// `data` must cover `stride * (rows - 1) + cols` cells and live for
    /// `'a`. Nobody else may at the same time read what is written through the view or
    /// write what is read through it.
    pub unsafe fn new(data: *mut T, stride: usize, rows: usize, cols: usize) -> Self {
        assert!(cols <= stride || rows <= 1);
        Self { data, stride, rows, cols, life: PhantomData }
    }

    pub fn from_slice(data: &'a mut [T], stride: usize, rows: usize, cols: usize) -> Self {
        assert!(cols <= stride && (rows == 0 || stride * (rows - 1) + cols <= data.len()));
        Self { data: data.as_mut_ptr(), stride, rows, cols, life: PhantomData }
    }

    #[inline(always)]
    pub fn rows(&self) -> usize {
        self.rows
    }

    #[inline(always)]
    pub fn cols(&self) -> usize {
        self.cols
    }

    /// The same grid for reading.
    #[inline(always)]
    pub fn as_ref(&self) -> GridRef<'a, T> {
        GridRef { data: self.data, stride: self.stride, rows: self.rows, cols: self.cols, life: PhantomData }
    }

    #[inline(always)]
    pub fn at(&self, row: usize, col: usize) -> &T {
        assert!(row < self.rows && col < self.cols);
        // SAFETY: the cell lies within what was promised in `new`.
        unsafe { &*self.data.add(row * self.stride + col) }
    }

    #[inline(always)]
    pub fn at_mut(&mut self, row: usize, col: usize) -> &mut T {
        assert!(row < self.rows && col < self.cols);
        // SAFETY: the cell lies within what was promised in `new`.
        unsafe { &mut *self.data.add(row * self.stride + col) }
    }

    /// A part of a row: `len` cells from `col`.
    #[inline(always)]
    pub fn row_mut(&mut self, row: usize, col: usize, len: usize) -> &mut [T] {
        assert!(row < self.rows && col <= self.cols && len <= self.cols - col);
        // SAFETY: the cells lie within what was promised in `new`.
        unsafe { std::slice::from_raw_parts_mut(self.data.add(row * self.stride + col), len) }
    }
}

impl<T: Copy> GridMut<'_, T> {
    /// Fills `h` rows and `w` columns from (row, col). What ends up
    /// outside the grid is skipped.
    #[inline]
    pub fn fill(&mut self, row: usize, col: usize, h: usize, w: usize, value: T) {
        if col >= self.cols {
            return;
        }
        let w = w.min(self.cols - col);
        // The block widths each have their own loop, so that a row is one store.
        match w {
            1 => self.fill_rows::<1>(row, col, h, value),
            2 => self.fill_rows::<2>(row, col, h, value),
            4 => self.fill_rows::<4>(row, col, h, value),
            8 => self.fill_rows::<8>(row, col, h, value),
            16 => self.fill_rows::<16>(row, col, h, value),
            _ => {
                for r in row..(row + h).min(self.rows) {
                    self.row_mut(r, col, w).fill(value);
                }
            }
        }
    }

    #[inline(always)]
    fn fill_rows<const W: usize>(&mut self, row: usize, col: usize, h: usize, value: T) {
        for r in row..(row + h).min(self.rows) {
            if let Some(cells) = self.row_mut(r, col, W).first_chunk_mut::<W>() {
                *cells = [value; W];
            }
        }
    }
}

/// film_grain_params, with the names of the standard.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct FilmGrainParams {
    pub apply_grain: bool,
    pub grain_seed: u16,
    pub update_grain: bool,
    pub num_y_points: u8,
    pub point_y_value: [u8; 14],
    pub point_y_scaling: [u8; 14],
    pub chroma_scaling_from_luma: bool,
    pub num_cb_points: u8,
    pub point_cb_value: [u8; 10],
    pub point_cb_scaling: [u8; 10],
    pub num_cr_points: u8,
    pub point_cr_value: [u8; 10],
    pub point_cr_scaling: [u8; 10],
    pub grain_scaling_minus_8: u8,
    pub ar_coeff_lag: u8,
    pub ar_coeffs_y_plus_128: [u8; 24],
    pub ar_coeffs_cb_plus_128: [u8; 25],
    pub ar_coeffs_cr_plus_128: [u8; 25],
    pub ar_coeff_shift_minus_6: u8,
    pub grain_scale_shift: u8,
    pub cb_mult: u8,
    pub cb_luma_mult: u8,
    pub cb_offset: u16,
    pub cr_mult: u8,
    pub cr_luma_mult: u8,
    pub cr_offset: u16,
    pub overlap_flag: bool,
    pub clip_to_restricted_range: bool,
}
