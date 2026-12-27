//! Det tolkningen av en ruta (tile) lämnar till den som återskapar bilden.
//! Tolkningen behöver aldrig bildpunkter, och återskapandet behöver aldrig
//! strömmen, så de kan gå i var sin tråd med en rad av superblock emellan.
//!
//! Allt som gäller en ruta om 4x4 bildpunkter i hela bilden (läge, referens,
//! rörelsevektor, filter) ligger i `Mi`. Här ligger det som bara blocket
//! självt behöver när det återskapas.

/// is_inter. Gäller även intrabc.
pub const B_INTER: u16 = 1;
/// skip.
pub const B_SKIP: u16 = 1 << 1;
/// HasChroma.
pub const B_HAS_CHROMA: u16 = 1 << 2;
/// use_intrabc.
pub const B_INTRABC: u16 = 1 << 3;
/// Lossless för blockets segment.
pub const B_LOSSLESS: u16 = 1 << 4;
/// use_filter_intra.
pub const B_FILTER_INTRA: u16 = 1 << 5;
/// interintra, IsInterIntra i standarden.
pub const B_INTER_INTRA: u16 = 1 << 6;
/// wedge_interintra.
pub const B_WEDGE_INTER_INTRA: u16 = 1 << 7;

/// Ett block, i den ordning strömmen har dem.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct BlockRec {
    pub mi_row: u16,
    pub mi_col: u16,
    pub mi_size: u8,
    /// B_INTER och de andra.
    pub flags: u16,
    /// YMode: läget inom bilden, eller NEARESTMV och uppåt.
    pub y_mode: u8,
    /// UVMode.
    pub uv_mode: u8,
    /// AngleDeltaY och AngleDeltaUV.
    pub angle_delta: [i8; 2],
    pub filter_intra_mode: u8,
    /// CflAlphaU och CflAlphaV.
    pub cfl_alpha: [i8; 2],
    /// PaletteSizeY och PaletteSizeUV. Färger och kartor ligger i `RowRec`.
    pub palette_size: [u8; 2],
    pub interintra_mode: u8,
    pub wedge_index: u8,
    pub wedge_sign: u8,
    pub mask_type: u8,
    /// COMPOUND_WEDGE, COMPOUND_DIFFWTD, COMPOUND_AVERAGE, COMPOUND_INTRA
    /// eller COMPOUND_DISTANCE.
    pub compound_type: u8,
    /// SIMPLE, OBMC eller LOCALWARP.
    pub motion_mode: u8,
    /// NumSamples. Med LOCALWARP ligger lika många rader i `RowRec::warp`.
    pub num_samples: u8,
    /// Antal transformblock som hör till blocket i `RowRec::txs`.
    pub tx_count: u16,
}

impl BlockRec {
    #[inline(always)]
    pub fn has(&self, flag: u16) -> bool {
        self.flags & flag != 0
    }
}

/// Ett transformblock som residual() besökte, också när det saknar
/// koefficienter: de inom bilden förutsägs ett i taget, och alla märks som
/// avkodade (BlockDecoded). De som börjar utanför bilden finns inte med.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct TxRec {
    /// startX / 4 och startY / 4, i planets egna bildpunkter.
    pub x4: u16,
    pub y4: u16,
    /// eob: noll om blocket saknar koefficienter i `RowRec::coefs`.
    pub eob: u16,
    pub tx_size: u8,
    /// Planet i de två lägsta bitarna, PlaneTxType i resten.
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

/// En koefficient efter kvantiseringen (Dequant) som strömmen gav en nivå:
/// värdet, platsen i transformblocket och om den är blockets sista, i ett ord.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct Coef(u32);

impl Coef {
    const LAST: u32 = 1 << 10;

    /// `pos` är under 1024, och värdet ryms i 20 bitar med tecken: så stort
    /// blir det som mest med 12 bitar (7.12.3).
    #[inline(always)]
    pub fn new(pos: usize, value: i32) -> Self {
        debug_assert!(pos < 1024 && (-(1 << 19)..1 << 19).contains(&value));
        Self((value as u32) << 12 | pos as u32 & 1023)
    }

    /// Samma koefficient, märkt som blockets sista.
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

/// En rad av superblock i en ruta, färdig att återskapa. Allt ligger i den
/// ordning blocken kom, och den som läser går igenom leden från början.
#[derive(Default)]
pub struct RowRec {
    pub blocks: Vec<BlockRec>,
    pub txs: Vec<TxRec>,
    /// Koefficienterna som inte är noll, i avsökningens ordning. Varje
    /// transformblock med `eob` över noll har minst en, och den sista är märkt.
    pub coefs: Vec<Coef>,
    /// För block med palett: först palette_colors_y, sedan palette_colors_u
    /// och palette_colors_v, så många som `palette_size` säger.
    pub palette_colors: Vec<u16>,
    /// För block med palett: ColorMapY rad för rad, hela blockets bredd och
    /// höjd, och sedan ColorMapUV på samma sätt med krominansens mått.
    pub color_maps: Vec<u8>,
    /// För block med LOCALWARP: CandList, `num_samples` rader.
    pub warp: Vec<[i32; 4]>,
}

impl RowRec {
    /// Minnet som leden håller, också det som står tomt.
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
