//! Det som flera delar av avkodaren delar: vad som är känt om varje ruta om
//! 4x4 bildpunkter, och filmkornets inställningar.
use std::marker::PhantomData;

/// En rörelsevektor som i standarden: först lodrätt, sedan vågrätt, i
/// åttondels bildpunkter.
pub type Mv = [i16; 2];

/// Blocket har inga koefficienter (Skips).
pub const MI_SKIP: u8 = 1;
/// Blocket hämtar från en annan bild, eller från samma med intrabc (IsInters).
pub const MI_INTER: u8 = 2;
/// SkipModes.
pub const MI_SKIP_MODE: u8 = 4;
/// CompGroupIdxs.
pub const MI_COMP_GROUP_IDX: u8 = 8;
/// CompoundIdxs.
pub const MI_COMPOUND_IDX: u8 = 16;

/// Så många steg upp i `Mi::flags` ligger SegmentIds.
pub const MI_SEGMENT: u32 = 5;

/// Det standarden sparar för varje ruta om 4x4 lumapunkter (MiRow, MiCol).
/// Namnen följer standardens fält: MiSizes, YModes, RefFrames, Mvs och så vidare.
///
/// Det som bara blocket självt behöver (TxSizes, DeltaLFs) ligger inte här.
#[repr(C, align(8))]
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Mi {
    /// Mvs[row][col][lista].
    pub mv: [Mv; 2],
    /// RefFrames: INTRA_FRAME (0) till ALTREF_FRAME (7), eller NONE (-1).
    pub ref_frame: [i8; 2],
    /// YModes: läget inom bilden, eller NEARESTMV och uppåt.
    pub y_mode: u8,
    /// UVModes.
    pub uv_mode: u8,
    /// MiSizes: blockets storlek, BLOCK_4X4 och uppåt.
    pub mi_size: u8,
    /// InterTxSizes.
    pub inter_tx_size: u8,
    /// MI_SKIP, MI_INTER och de andra, och SegmentIds från `MI_SEGMENT`.
    pub flags: u8,
    /// Två tal om fyra bitar (`pair`). Med MI_INTER är det InterpFilters,
    /// annars PaletteSizes: ett block har aldrig båda.
    pub either: u8,
}

const _: () = assert!(size_of::<Mi>() == 16);

impl Default for Mi {
    fn default() -> Self {
        Self { mv: [[0; 2]; 2], ref_frame: [0, -1], y_mode: 0, uv_mode: 0, mi_size: 0, inter_tx_size: 0, flags: 0, either: 0 }
    }
}

/// Två tal under 16 i en byte, det första nederst.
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

    /// PaletteSizes för luma (0) eller krominans (1).
    #[inline(always)]
    pub fn palette_size(&self, plane: usize) -> u8 {
        if self.is_inter() { 0 } else { self.either >> (4 * plane) & 15 }
    }

    /// InterpFilters, lodrätt och vågrätt som i standarden. Bara för block
    /// med MI_INTER.
    #[inline(always)]
    pub fn interp_filter(&self) -> [u8; 2] {
        [self.either & 15, self.either >> 4]
    }

    /// Mvs för båda listorna i ett tal, lista 0 nederst och raden före
    /// kolumnen.
    #[inline(always)]
    pub fn mvs(&self) -> u64 {
        // SAFETY: fyra tal om 16 bitar är åtta byte utan luckor.
        u64::from_le(unsafe { std::mem::transmute::<[Mv; 2], u64>(self.mv) })
    }

    #[inline(always)]
    pub fn skip_mode(&self) -> bool {
        self.flags & MI_SKIP_MODE != 0
    }
}

/// Ett rutnät att läsa, rad för rad: `rows` gånger `cols`. Läser man utanför
/// blir det panik.
#[derive(Clone, Copy)]
pub struct GridRef<'a, T> {
    data: *const T,
    stride: usize,
    rows: usize,
    cols: usize,
    life: PhantomData<&'a [T]>,
}

/// Bildens rutor om 4x4 lumapunkter: `at(MiRow, MiCol)`.
///
/// Rutnätet har bara numret på blocket som täcker rutan, och blocken ligger
/// för sig i den ordning de tolkades. Ett block skriver alla sina rutor, och
/// en bild i 4K har en halv miljon: med numren blir det en fjärdedel så
/// mycket minne, och det som sedan läses ligger tätt.
#[derive(Clone, Copy)]
pub struct MiView<'a> {
    ids: GridRef<'a, u32>,
    blocks: *const Mi,
    len: usize,
}

// SAFETY: som `GridRef`.
unsafe impl Send for MiView<'_> {}
unsafe impl Sync for MiView<'_> {}

impl<'a> MiView<'a> {
    /// # Safety
    /// `blocks` ska vara `len` giltiga block som lever under `'a`, och ingen
    /// får skriva i dem som numren i de rutor som läses pekar ut.
    pub unsafe fn new(ids: GridRef<'a, u32>, blocks: *const Mi, len: usize) -> Self {
        Self { ids, blocks, len }
    }

    /// En vy där varje ruta är sitt eget block, för proven.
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

    /// Numren på blocken i en del av en rad. Samma nummer är samma block.
    #[inline(always)]
    pub fn ids(&self, row: usize, col: usize, len: usize) -> &'a [u32] {
        self.ids.row(row, col, len)
    }

    #[inline(always)]
    pub fn block(&self, id: u32) -> &'a Mi {
        assert!((id as usize) < self.len);
        // SAFETY: numret är under `len`, och resten lovades i `new`.
        unsafe { &*self.blocks.add(id as usize) }
    }
}

/// Block noll finns från början och är en ruta utan innehåll.
pub const BLANK: u32 = 0;

/// Så många block behöver nätet plats för: högst ett per ruta, och `BLANK`.
pub const fn blocks_in(rows: usize, cols: usize) -> usize {
    rows * cols + 1
}

/// Bildens rutor att skriva i, för en ruta (tile). Varje ruta har sin egen
/// del av blocken.
pub struct MiMut<'a> {
    ids: GridMut<'a, u32>,
    blocks: *mut Mi,
    len: usize,
    /// Platsen för nästa block, och slutet på den egna delen.
    next: usize,
    end: usize,
}

// SAFETY: som `GridMut`.
unsafe impl Send for MiMut<'_> {}

impl<'a> MiMut<'a> {
    /// # Safety
    /// `blocks` ska vara `len` giltiga block som lever under `'a`. Som för
    /// `GridMut::new`, och ingen annan får skriva i blocken som `area` ger.
    pub unsafe fn new(ids: GridMut<'a, u32>, blocks: *mut Mi, len: usize) -> Self {
        Self { ids, blocks, len, next: 0, end: 0 }
    }

    /// Den egna delen av blocken: rutorna i raderna och kolumnerna. Delar som
    /// inte går in i varandra i bilden gör det inte bland blocken heller.
    pub fn area(&mut self, rows: std::ops::Range<usize>, cols: std::ops::Range<usize>) {
        // Radernas block först, och i dem kolumnernas.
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

    /// Samma nät att läsa.
    #[inline(always)]
    pub fn as_ref(&self) -> MiView<'a> {
        MiView { ids: self.ids.as_ref(), blocks: self.blocks, len: self.len }
    }

    #[inline(always)]
    pub fn at(&self, row: usize, col: usize) -> &Mi {
        self.as_ref().at(row, col)
    }

    /// Ett block över `h` rader och `w` kolumner från (row, col). Det som
    /// hamnar utanför nätet hoppas över.
    #[inline]
    pub fn put(&mut self, row: usize, col: usize, h: usize, w: usize, value: Mi) {
        // Varje block har minst en egen ruta i den egna delen, så det finns
        // alltid plats.
        if self.next >= self.end {
            debug_assert!(false, "fler block än rutor");
            return;
        }
        // SAFETY: platsen ligger i den egna delen, och inget nummer som
        // någon läser pekar på den än.
        unsafe { self.blocks.add(self.next).write(value) };
        self.ids.fill(row, col, h, w, self.next as u32);
        self.next += 1;
    }

    /// Rutor utan innehåll.
    pub fn blank(&mut self, row: usize, col: usize, h: usize, w: usize) {
        self.ids.fill(row, col, h, w, BLANK);
    }
}

/// Ett eget rutnät, för den som tolkar rutor utan hela avkodaren.
pub struct MiGrid {
    ids: Vec<u32>,
    blocks: Vec<Mi>,
    rows: usize,
    cols: usize,
}

impl MiGrid {
    /// Alla rutor är `value`.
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

// SAFETY: vyn är en pekare med mått; se `new`.
unsafe impl<T: Sync> Send for GridRef<'_, T> {}
unsafe impl<T: Sync> Sync for GridRef<'_, T> {}

impl<'a, T> GridRef<'a, T> {
    /// # Safety
    /// `data` ska räcka till `stride * (rows - 1) + cols` rutor och leva under
    /// `'a`, och ingen får skriva i de rutor som läses genom vyn.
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
        // SAFETY: rutan ligger inom det som lovades i `new`.
        unsafe { &*self.data.add(row * self.stride + col) }
    }

    /// En del av en rad: `len` rutor från `col`.
    #[inline(always)]
    pub fn row(&self, row: usize, col: usize, len: usize) -> &'a [T] {
        assert!(row < self.rows && col <= self.cols && len <= self.cols - col);
        // SAFETY: biten ligger inom det som lovades i `new`.
        unsafe { std::slice::from_raw_parts(self.data.add(row * self.stride + col), len) }
    }
}

/// Ett rutnät att skriva i. Flera trådar kan ha var sin vy över samma nät så
/// länge de håller sig till var sin del; den som skapar vyn lovar det. Läser
/// eller skriver man utanför blir det panik.
#[derive(Clone, Copy)]
pub struct GridMut<'a, T> {
    data: *mut T,
    stride: usize,
    rows: usize,
    cols: usize,
    life: PhantomData<&'a mut [T]>,
}

// SAFETY: vyn är en pekare med mått; se `new`.
unsafe impl<T: Send + Sync> Send for GridMut<'_, T> {}
unsafe impl<T: Send + Sync> Sync for GridMut<'_, T> {}

impl<'a, T> GridMut<'a, T> {
    /// # Safety
    /// `data` ska räcka till `stride * (rows - 1) + cols` rutor och leva under
    /// `'a`. Ingen annan får samtidigt läsa det som skrivs genom vyn eller
    /// skriva det som läses genom den.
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

    /// Samma nät att läsa.
    #[inline(always)]
    pub fn as_ref(&self) -> GridRef<'a, T> {
        GridRef { data: self.data, stride: self.stride, rows: self.rows, cols: self.cols, life: PhantomData }
    }

    #[inline(always)]
    pub fn at(&self, row: usize, col: usize) -> &T {
        assert!(row < self.rows && col < self.cols);
        // SAFETY: rutan ligger inom det som lovades i `new`.
        unsafe { &*self.data.add(row * self.stride + col) }
    }

    #[inline(always)]
    pub fn at_mut(&mut self, row: usize, col: usize) -> &mut T {
        assert!(row < self.rows && col < self.cols);
        // SAFETY: rutan ligger inom det som lovades i `new`.
        unsafe { &mut *self.data.add(row * self.stride + col) }
    }

    /// En del av en rad: `len` rutor från `col`.
    #[inline(always)]
    pub fn row_mut(&mut self, row: usize, col: usize, len: usize) -> &mut [T] {
        assert!(row < self.rows && col <= self.cols && len <= self.cols - col);
        // SAFETY: rutorna ligger inom det som lovades i `new`.
        unsafe { std::slice::from_raw_parts_mut(self.data.add(row * self.stride + col), len) }
    }
}

impl<T: Copy> GridMut<'_, T> {
    /// Fyller `h` rader och `w` kolumner från (row, col). Det som hamnar
    /// utanför nätet hoppas över.
    #[inline]
    pub fn fill(&mut self, row: usize, col: usize, h: usize, w: usize, value: T) {
        if col >= self.cols {
            return;
        }
        let w = w.min(self.cols - col);
        // Blockens bredder har var sin slinga, så att en rad är en skrivning.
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

/// film_grain_params, med standardens namn.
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
