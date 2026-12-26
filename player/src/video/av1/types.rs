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

/// Det standarden sparar för varje ruta om 4x4 lumapunkter (MiRow, MiCol).
/// Namnen följer standardens fält: MiSizes, YModes, RefFrames, Mvs och så vidare.
///
/// Varje block skriver alla sina rutor, så storleken spelar roll: tre ord om
/// åtta byte, där det mittersta är det som kantfiltrets nivå beror på.
#[repr(C, align(8))]
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Mi {
    /// Mvs[row][col][lista].
    pub mv: [Mv; 2],
    /// RefFrames: INTRA_FRAME (0) till ALTREF_FRAME (7), eller NONE (-1).
    pub ref_frame: [i8; 2],
    /// YModes: läget inom bilden, eller NEARESTMV och uppåt.
    pub y_mode: u8,
    /// SegmentIds.
    pub segment_id: u8,
    /// DeltaLFs.
    pub delta_lf: [i8; 4],
    /// MiSizes: blockets storlek, BLOCK_4X4 och uppåt.
    pub mi_size: u8,
    /// UVModes.
    pub uv_mode: u8,
    /// MI_SKIP, MI_INTER och de andra.
    pub flags: u8,
    /// TxSizes.
    pub tx_size: u8,
    /// InterTxSizes.
    pub inter_tx_size: u8,
    /// InterpFilters, lodrätt och vågrätt som i standarden.
    pub interp_filter: [u8; 2],
    /// PaletteSizes för luma i de fyra lägsta bitarna och krominans i resten.
    pub palette_sizes: u8,
}

const _: () = assert!(size_of::<Mi>() == 24);

impl Default for Mi {
    fn default() -> Self {
        Self {
            mv: [[0; 2]; 2],
            ref_frame: [0, -1],
            mi_size: 0,
            y_mode: 0,
            uv_mode: 0,
            flags: 0,
            segment_id: 0,
            tx_size: 0,
            inter_tx_size: 0,
            interp_filter: [0; 2],
            palette_sizes: 0,
            delta_lf: [0; 4],
        }
    }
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

    /// PaletteSizes för luma (0) eller krominans (1).
    #[inline(always)]
    pub fn palette_size(&self, plane: usize) -> u8 {
        self.palette_sizes >> (4 * plane) & 15
    }

    /// Hela rutan som tre ord, att jämföra eller kopiera.
    #[inline(always)]
    pub fn words(&self) -> [u64; 3] {
        // SAFETY: `Mi` är 24 byte utan luckor, av heltal, med åtta bytes
        // placering i minnet.
        unsafe { *std::ptr::from_ref(self).cast() }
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
pub type MiView<'a> = GridRef<'a, Mi>;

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
        for r in row..(row + h).min(self.rows) {
            self.row_mut(r, col, w).fill(value);
        }
    }
}

impl GridMut<'_, Mi> {
    /// Som `fill`, men skriver hela ord. Kompilatorn skriver annars rutans
    /// fält ett i taget, och varje block skriver alla sina rutor.
    #[inline(always)]
    pub fn fill_block(&mut self, row: usize, col: usize, h: usize, w: usize, value: Mi) {
        let [a, b, c] = value.words();
        self.fill_words(row, col, h, w, a, b, c);
    }

    /// En egen funktion, så att orden är färdiga tal när den börjar.
    #[inline(never)]
    #[allow(clippy::too_many_arguments)]
    fn fill_words(&mut self, row: usize, col: usize, h: usize, w: usize, a: u64, b: u64, c: u64) {
        if col >= self.cols {
            return;
        }
        let w = w.min(self.cols - col);
        let one = [a, b, c];
        let two = [one, one];
        for r in row..(row + h).min(self.rows) {
            let (pairs, last) = self.row_mut(r, col, w).as_chunks_mut::<2>();
            for pair in pairs {
                // SAFETY: `Mi` är tre ord utan luckor (se provet av storleken
                // vid `Mi`), och alla ord ur `words` är giltiga rutor.
                unsafe { std::ptr::from_mut(pair).cast::<[[u64; 3]; 2]>().write(two) };
            }
            for cell in last {
                // SAFETY: som ovan.
                unsafe { std::ptr::from_mut(cell).cast::<[u64; 3]>().write(one) };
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
