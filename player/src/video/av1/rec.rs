//! What the parsing of a tile leaves for the one that reconstructs the picture.
//! The parsing never needs pixels, and the reconstruction never needs
//! the stream, so they can run in separate threads with a row of superblocks between them.
//!
//! Everything that applies to a 4x4 pixel block in the whole picture (mode, reference,
//! motion vector, filter) is in `Mi`. Here is what only the block
//! itself needs when it is reconstructed.

/// is_inter. Also set for intrabc.
pub const B_INTER: u16 = 1;
/// skip.
pub const B_SKIP: u16 = 1 << 1;
/// HasChroma.
pub const B_HAS_CHROMA: u16 = 1 << 2;
/// use_intrabc.
pub const B_INTRABC: u16 = 1 << 3;
/// Lossless for the segment of the block.
pub const B_LOSSLESS: u16 = 1 << 4;
/// use_filter_intra.
pub const B_FILTER_INTRA: u16 = 1 << 5;
/// interintra, IsInterIntra in the standard.
pub const B_INTER_INTRA: u16 = 1 << 6;
/// wedge_interintra.
pub const B_WEDGE_INTER_INTRA: u16 = 1 << 7;

/// A block, in the order the stream has them.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct BlockRec {
    pub mi_row: u16,
    pub mi_col: u16,
    pub mi_size: u8,
    /// B_INTER and the others.
    pub flags: u16,
    /// YMode: the intra mode, or NEARESTMV and up.
    pub y_mode: u8,
    /// UVMode.
    pub uv_mode: u8,
    /// AngleDeltaY and AngleDeltaUV.
    pub angle_delta: [i8; 2],
    pub filter_intra_mode: u8,
    /// CflAlphaU and CflAlphaV.
    pub cfl_alpha: [i8; 2],
    /// PaletteSizeY and PaletteSizeUV. Colors and maps are in `RowRec`.
    pub palette_size: [u8; 2],
    pub interintra_mode: u8,
    pub wedge_index: u8,
    pub wedge_sign: u8,
    pub mask_type: u8,
    /// COMPOUND_WEDGE, COMPOUND_DIFFWTD, COMPOUND_AVERAGE, COMPOUND_INTRA
    /// or COMPOUND_DISTANCE.
    pub compound_type: u8,
    /// SIMPLE, OBMC or LOCALWARP.
    pub motion_mode: u8,
    /// NumSamples. With LOCALWARP there are as many rows in `RowRec::warp`.
    pub num_samples: u8,
    /// Number of transform blocks in `RowRec::txs` that belong to the block.
    pub tx_count: u16,
}

impl BlockRec {
    #[inline(always)]
    pub fn has(&self, flag: u16) -> bool {
        self.flags & flag != 0
    }
}

/// A transform block that residual() visited, also when it has no
/// coefficients: the intra ones are predicted one at a time, and all are marked as
/// decoded (BlockDecoded). Those that start outside the picture are not included.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct TxRec {
    /// startX / 4 and startY / 4, in the plane's own pixels.
    pub x4: u16,
    pub y4: u16,
    /// eob: zero if the block has no coefficients in `RowRec::coefs`.
    pub eob: u16,
    pub tx_size: u8,
    /// The plane in the two lowest bits, PlaneTxType in the rest.
    packed: u8,
}

impl TxRec {
    pub fn new(plane: usize, x4: usize, y4: usize, tx_size: u8, tx_type: u8, eob: usize) -> Self {
        debug_assert!(plane < 3 && tx_type < 16);
        Self { x4: x4 as u16, y4: y4 as u16, eob: eob as u16, tx_size, packed: plane as u8 | tx_type << 2 }
    }

    #[inline(always)]
    pub fn plane(&self) -> usize {
        usize::from(self.packed & 3)
    }

    #[inline(always)]
    pub fn tx_type(&self) -> u8 {
        self.packed >> 2
    }
}

/// A coefficient after quantization (Dequant) that the stream gave a level:
/// the value, the position in the transform block and whether it is the block's last, in one word.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct Coef(u32);

impl Coef {
    const LAST: u32 = 1 << 10;

    /// `pos` is below 1024, and the value fits in 20 bits with sign: that is the largest
    /// it gets with 12 bits (7.12.3).
    #[inline(always)]
    pub fn new(pos: usize, value: i32) -> Self {
        debug_assert!(pos < 1024 && (-(1 << 19)..1 << 19).contains(&value));
        Self((value as u32) << 12 | pos as u32 & 1023)
    }

    /// The same coefficient, marked as the last of the block.
    #[inline(always)]
    pub fn ending(self) -> Self {
        Self(self.0 | Self::LAST)
    }

    #[inline(always)]
    pub fn pos(self) -> usize {
        (self.0 & 1023) as usize
    }

    #[inline(always)]
    pub fn value(self) -> i32 {
        self.0 as i32 >> 12
    }

    #[inline(always)]
    pub fn last(self) -> bool {
        self.0 & Self::LAST != 0
    }
}

/// A row of superblocks in a tile, ready to reconstruct. Everything is in the
/// order the blocks came, and the reader goes through the lists from the start.
#[derive(Default)]
pub struct RowRec {
    pub blocks: Vec<BlockRec>,
    pub txs: Vec<TxRec>,
    /// The coefficients that are not zero, in scan order. Every
    /// transform block with `eob` above zero has at least one, and the last is marked.
    pub coefs: Vec<Coef>,
    /// For blocks with a palette: first palette_colors_y, then palette_colors_u
    /// and palette_colors_v, as many as `palette_size` says.
    pub palette_colors: Vec<u16>,
    /// For blocks with a palette: ColorMapY row by row, the full width and
    /// height of the block, and then ColorMapUV in the same way with the chroma dimensions.
    pub color_maps: Vec<u8>,
    /// For blocks with LOCALWARP: CandList, `num_samples` rows.
    pub warp: Vec<[i32; 4]>,
}

impl RowRec {
    /// The memory that the lists hold, including what is empty.
    pub fn bytes(&self) -> usize {
        use std::mem::size_of;
        self.blocks.capacity() * size_of::<BlockRec>()
            + self.txs.capacity() * size_of::<TxRec>()
            + self.coefs.capacity() * size_of::<Coef>()
            + self.palette_colors.capacity() * size_of::<u16>()
            + self.color_maps.capacity()
            + self.warp.capacity() * size_of::<[i32; 4]>()
    }

    pub fn clear(&mut self) {
        self.blocks.clear();
        self.txs.clear();
        self.coefs.clear();
        self.palette_colors.clear();
        self.color_maps.clear();
        self.warp.clear();
    }
}
