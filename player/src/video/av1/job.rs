//! En bild på väg genom avkodningen, uppdelad i steg för trådarna: först det
//! som ska hämtas från tidigare bilder, sedan för varje ruta (tile) en rad
//! av superblock i taget, tolkad och därefter återskapad, och efter dem
//! filtren. Tolkningen av en ruta får gå före återskapandet så långt den
//! vill, så att nästa bild kan börja tolkas medan den här räknas färdig.
use std::ops::Range;
use std::sync::atomic::Ordering;
use std::sync::{Arc, Mutex, MutexGuard, OnceLock};

use super::cdef::CdefFrame;
use super::cdf::Cdfs;
use super::consts::*;
use crate::video::budget::{Charge, Ledger};
use super::frame::{ALL_ROWS, AnyPicture, Decoded, Depth, Grid, Grids, Layout, Parsed, Picture, Pool, Pools};
use super::grain::apply_film_grain;
use super::header::FrameHeader;
use super::inter::{InterFrame, InterRef, Sources};
use super::lf::{Cell, LfFrame};
use super::lr::{LrFrame, LrPlane, count_units_in_frame};
use super::mvpred::{MfFrame, MfMv, MfRef, OrderInfo, SavedMv, motion_field_estimation, past_refs, save_motion_row};
use super::post::{Buffers, PostFrame, PostState};
use super::rec::RowRec;
use super::recon::{ReconFrame, TileArea, conceal, keep_last_row, recon_row, rows_needed};
use super::superres::UpscaleParams;
use super::tile::{TileParser, TileSetup};
use super::types::{FilmGrainParams, GridRef, MiView};
use super::work::{Scratch, Step, Task};

fn lock<T>(mutex: &Mutex<T>) -> MutexGuard<'_, T> {
    mutex.lock().unwrap_or_else(|e| e.into_inner())
}

/// Filter som går att stänga av vid felsökning.
#[derive(Clone, Copy, Debug)]
pub(super) struct Switches {
    pub deblock: bool,
    pub cdef: bool,
    pub restoration: bool,
}

/// Vilka steg efter återskapandet som bilden går igenom.
#[derive(Clone, Copy, Debug)]
struct Stages {
    lf: bool,
    cdef: bool,
    superres: bool,
    lr: bool,
}

impl Stages {
    fn of(hdr: &FrameHeader, switches: &Switches) -> Self {
        let lf = switches.deblock && (hdr.loop_filter_level[0] != 0 || hdr.loop_filter_level[1] != 0);
        // Med styrkan noll överallt ändrar CDEF ingenting.
        let colour = !hdr.seq.mono_chrome;
        let any_strength = (0..1usize << hdr.cdef_bits.min(3)).any(|i| {
            hdr.cdef_y_pri_strength[i] != 0
                || hdr.cdef_y_sec_strength[i] != 0
                || (colour && (hdr.cdef_uv_pri_strength[i] != 0 || hdr.cdef_uv_sec_strength[i] != 0))
        });
        let cdef = switches.cdef && hdr.seq.enable_cdef && !hdr.coded_lossless && !hdr.allow_intrabc && any_strength;
        let lr = switches.restoration && hdr.uses_lr;
        Self { lf, cdef, superres: hdr.use_superres, lr }
    }
}

/// Så mycket minne får ligga och vänta på att användas igen.
const POOL_BYTES: usize = 64 << 20;

/// Begagnade led mellan tolkning och återskapande, och hur mycket minne de
/// håller. En ström med mycket data per rad ska inte få oss att spara på
/// hundratals megabyte.
pub(super) struct RecPool {
    free: Mutex<(Vec<RowRec>, usize)>,
    /// Leden som väntar på att återskapas.
    waiting: Ledger,
}

/// Väntar mer än så här får tolkningen inte längre gå hur långt före den vill.
const WAITING_BYTES: usize = 256 << 20;

impl RecPool {
    pub fn new() -> Arc<Self> {
        Arc::new(Self { free: Mutex::new((Vec::new(), 0)), waiting: Ledger::default() })
    }

    fn take(&self) -> RowRec {
        let mut free = lock(&self.free);
        let rec = free.0.pop().unwrap_or_default();
        free.1 = free.1.saturating_sub(rec.bytes());
        rec
    }

    fn give(&self, mut rec: RowRec) {
        rec.clear();
        let bytes = rec.bytes();
        let mut free = lock(&self.free);
        if free.0.len() < 512 && free.1 + bytes <= POOL_BYTES {
            free.1 += bytes;
            free.0.push(rec);
        }
    }
}

/// En tolkad rad av superblock som väntar på att återskapas.
struct Rec {
    row: RowRec,
    /// Raden gick inte att tolka: den fylls i efter bästa förmåga.
    damaged: bool,
    /// Lumarader som ska vara färdiga i referenserna, och sist i bilden som
    /// lagningen hämtar ifrån.
    need: [usize; REFS_PER_FRAME + 1],
    /// Ledens minne, från att raden är tolkad.
    charge: Option<Charge>,
}

struct TileWork {
    /// Tolken, från att bilden är förberedd tills rutan är slut eller trasig.
    parser: Mutex<Option<TileParser<'static>>>,
    recs: Vec<Mutex<Option<Rec>>>,
    /// Rutans tabeller när den är färdigtolkad, om bilden ska spara dem.
    final_cdfs: Mutex<Option<Box<Cdfs>>>,
    data: Range<usize>,
    row: usize,
    col: usize,
    area: TileArea,
    sb_rows: usize,
    /// Rutans första rad av superblock, räknat i hela bilden.
    sb0: usize,
}

#[derive(Clone, Copy, Default)]
struct TileLane {
    parsed: usize,
    parsing: bool,
    reconned: usize,
    reconning: bool,
}

const WAITING: u8 = 0;
const RUNNING: u8 = 1;
const DONE: u8 = 2;

struct Lanes {
    setup: u8,
    wrap: u8,
    tiles: Vec<TileLane>,
    filtering: bool,
    /// Så många rader av superblock hade filtren att gå på senast.
    filtered: usize,
    running: usize,
    aborted: bool,
    finished: bool,
}

/// Det som hämtas från tidigare bilder innan rutorna kan tolkas.
struct Start {
    cdfs: Box<Cdfs>,
    /// PrevSegmentIds. `None` är bara nollor.
    prev_segment_ids: Option<Arc<Vec<u8>>>,
}

pub(super) struct FrameJob<P: Depth> {
    // Tolkarna pekar in i fälten efter dem, så de ska stå först och släppas först.
    tiles: Vec<TileWork>,
    hdr: Arc<FrameHeader>,
    layout: Layout,
    stages: Stages,
    data: Vec<u8>,
    /// LAST_FRAME till ALTREF_FRAME.
    refs: [Option<Arc<Decoded<P>>>; REFS_PER_FRAME],
    /// Bilden som trasiga delar lagas ur.
    patch: Option<Arc<Decoded<P>>>,
    out: Arc<Decoded<P>>,
    bufs: Buffers<P>,
    /// För varje ruta den senaste återskapade punktraden, som den var före
    /// filtren (se `keep_last_row`).
    over: Vec<Mutex<[Vec<P>; 3]>>,
    grids: Grids,
    /// MotionFieldMvs: `mi_rows >> 1` gånger `mi_cols >> 1`, eller tomt.
    motion_field: Grid<MfMv>,
    start: OnceLock<Start>,
    post: Mutex<PostState<P>>,
    lanes: Mutex<Lanes>,
    recs: Arc<RecPool>,
    /// Det som blir `Parsed::saved_mvs`: tolkningen fyller det rad för rad.
    saved_mvs: Arc<Grid<SavedMv>>,
    _charge: Charge,
}

/// Måtten på bilden som huvudet beskriver.
fn layout_of(hdr: &FrameHeader) -> Layout {
    let seq = &hdr.seq;
    Layout {
        frame_width: hdr.frame_width,
        frame_height: hdr.frame_height,
        upscaled_width: hdr.upscaled_width,
        mi_rows: hdr.mi_rows,
        mi_cols: hdr.mi_cols,
        sub: (seq.subsampling_x.min(1), seq.subsampling_y.min(1)),
        mono: seq.mono_chrome,
        bit_depth: seq.bit_depth,
        sb4: if seq.use_128x128_superblock { 32 } else { 16 },
    }
}

/// Så många byte tar bilden medan den avkodas, med kornet om `grain`: det som
/// `FrameJob::new` och `GrainJob::new` bokför.
pub(super) fn bytes_needed(hdr: &FrameHeader, switches: &Switches, grain: bool, data: usize) -> usize {
    let (layout, stages) = (layout_of(hdr), Stages::of(hdr, switches));
    let last = usize::from(stages.superres) + usize::from(grain);
    layout.picture_bytes(layout.work_size())
        + last * layout.picture_bytes(layout.final_size())
        + layout.grid_bytes()
        + layout.parsed_bytes()
        + data
}

impl<P: Depth> FrameJob<P> {
    /// `tile_data` är var varje rutas data ligger i `data`, tomt för en ruta
    /// som saknas. Bilden som kommer tillbaka går att peka på genast.
    #[allow(clippy::too_many_arguments)]
    pub fn new(
        hdr: Arc<FrameHeader>,
        data: Vec<u8>,
        tile_data: Vec<Range<usize>>,
        refs: [Option<Arc<Decoded<P>>>; REFS_PER_FRAME],
        patch: Option<Arc<Decoded<P>>>,
        pools: &Pools,
        recs: &Arc<RecPool>,
        switches: &Switches,
    ) -> (Arc<Self>, Arc<Decoded<P>>) {
        let layout = layout_of(&hdr);
        let stages = Stages::of(&hdr, switches);
        let pool: &Arc<Pool<P>> = P::pool(pools);
        let picture = |(width, height): (usize, usize)| Arc::new(Picture::new(pool, width, height, layout.sub, layout.mono));
        let cur = picture(layout.work_size());
        let done = if stages.superres { picture(layout.final_size()) } else { cur.clone() };
        let out = Arc::new(Decoded::new(layout, done.clone(), &pools.lent));
        let bufs = Buffers { cur, done };

        let lr_units = std::array::from_fn(|plane| {
            // Också när filtret är avstängt här läser tolkningen enheterna.
            if plane >= layout.planes() || hdr.frame_restoration_type[plane] == RESTORE_NONE {
                return (0, 0);
            }
            let (sx, sy) = layout.sub_of(plane);
            let size = hdr.loop_restoration_size[plane];
            (count_units_in_frame(size, (layout.frame_height + sy) >> sy), count_units_in_frame(size, (layout.upscaled_width + sx) >> sx))
        });
        let grids = Grids::new(pools, &layout, lr_units);
        let motion_field = if hdr.use_ref_frame_mvs {
            Grid::used(&pools.field, layout.mi_rows >> 1, layout.mi_cols >> 1)
        } else {
            Grid::new(0, 0, MfMv::default())
        };

        // Bilder utan rörelsevektorer har inget att spara.
        let saved_mvs = if hdr.frame_is_intra {
            Grid::new(0, 0, SavedMv::default())
        } else {
            Grid::used(&pools.saved, layout.mi_rows >> 1, layout.mi_cols >> 1)
        };

        let tile_cols = hdr.tile_cols.max(1);
        let tiles: Vec<TileWork> = (0..hdr.num_tiles())
            .map(|index| {
                let (row, col) = (index / tile_cols, index % tile_cols);
                let area = TileArea {
                    mi_row_start: hdr.mi_row_starts[row],
                    mi_row_end: hdr.mi_row_starts[row + 1],
                    mi_col_start: hdr.mi_col_starts[col],
                    mi_col_end: hdr.mi_col_starts[col + 1],
                };
                let sb_rows = area.mi_row_end.saturating_sub(area.mi_row_start).div_ceil(layout.sb4);
                TileWork {
                    parser: Mutex::new(None),
                    recs: (0..sb_rows).map(|_| Mutex::new(None)).collect(),
                    final_cdfs: Mutex::new(None),
                    data: tile_data.get(index).cloned().unwrap_or(0..0),
                    row,
                    col,
                    area,
                    sb_rows,
                    sb0: area.mi_row_start / layout.sb4,
                }
            })
            .collect();
        let lanes = Lanes {
            setup: WAITING,
            wrap: WAITING,
            tiles: vec![TileLane::default(); tiles.len()],
            filtering: false,
            filtered: 0,
            running: 0,
            aborted: false,
            finished: false,
        };
        let charge = pools.lent.charge(layout.grid_bytes() + data.capacity());
        let over = tiles.iter().map(|_| Mutex::new(Default::default())).collect();
        let job = Self {
            tiles,
            hdr,
            layout,
            stages,
            data,
            refs,
            patch,
            out: out.clone(),
            bufs,
            over,
            grids,
            motion_field,
            start: OnceLock::new(),
            post: Mutex::new(PostState::new()),
            lanes: Mutex::new(lanes),
            recs: recs.clone(),
            saved_mvs: Arc::new(saved_mvs),
            _charge: charge,
        };
        (Arc::new(job), out)
    }

    fn order(&self) -> OrderInfo {
        let hdr = &*self.hdr;
        OrderInfo {
            enable_order_hint: hdr.seq.enable_order_hint,
            order_hint_bits: u32::from(hdr.seq.order_hint_bits),
            order_hint: hdr.order_hint,
            order_hints: hdr.order_hints,
        }
    }

    fn mi(&self) -> MiView<'_> {
        // SAFETY: stegen läser bara rader som är färdigtolkade, och tolkningen
        // skriver bara i rader som ingen läser än (se `pick`).
        unsafe { self.grids.mi() }
    }

    fn recon_frame(&self) -> ReconFrame<'_, P> {
        let hdr = &*self.hdr;
        let layout = self.layout;
        let refs = std::array::from_fn(|i| {
            self.refs[i].as_ref().map(|decoded| InterRef {
                // SAFETY: bara rader som är färdiga i referensen läses: steget
                // körs först när `refs_ready` säger det.
                planes: unsafe { decoded.pic.views() },
                upscaled_width: decoded.layout.upscaled_width,
                frame_height: decoded.layout.frame_height,
            })
        });
        ReconFrame {
            layout,
            enable_intra_edge_filter: hdr.seq.enable_intra_edge_filter,
            mi: self.mi(),
            inter: InterFrame {
                sources: Sources::new(&refs, (layout.frame_width, layout.frame_height), layout.sub),
                mi: self.mi(),
                frame_width: layout.frame_width,
                frame_height: layout.frame_height,
                mi_rows: layout.mi_rows,
                mi_cols: layout.mi_cols,
                bit_depth: layout.bit_depth,
                subsampling_x: layout.sub.0,
                subsampling_y: layout.sub.1,
                force_integer_mv: hdr.force_integer_mv,
                gm_type: hdr.gm_type,
                gm_params: hdr.gm_params,
                enable_order_hint: hdr.seq.enable_order_hint,
                order_hint_bits: hdr.seq.order_hint_bits,
                order_hint: hdr.order_hint,
                order_hints: hdr.order_hints,
            },
        }
    }

    fn post_frame(&self) -> PostFrame<'_> {
        let hdr = &*self.hdr;
        let layout = self.layout;
        let planes = layout.planes();
        let small = |v: i32| v.clamp(0, 255) as u8;
        // SAFETY: som `mi`: filtren läser bara rader som är färdiga.
        let (cells, cdef_idx) = unsafe {
            ([self.grids.lf_cells[0].view(), self.grids.lf_cells[1].view(), self.grids.lf_cells[2].view()], self.grids.cdef_idx.view())
        };
        let lf = self.stages.lf.then(|| LfFrame {
            cells,
            mi_rows: layout.mi_rows,
            mi_cols: layout.mi_cols,
            frame_width: layout.frame_width,
            frame_height: layout.frame_height,
            subsampling_x: layout.sub.0,
            subsampling_y: layout.sub.1,
            num_planes: planes,
            bit_depth: layout.bit_depth,
            loop_filter_level: hdr.loop_filter_level.map(small),
            loop_filter_sharpness: small(hdr.loop_filter_sharpness),
        });
        let cdef = self.stages.cdef.then(|| CdefFrame {
            mi: self.mi(),
            cdef_idx,
            mi_rows: layout.mi_rows,
            mi_cols: layout.mi_cols,
            subsampling_x: layout.sub.0,
            subsampling_y: layout.sub.1,
            num_planes: planes,
            bit_depth: layout.bit_depth,
            cdef_damping: small(hdr.cdef_damping),
            cdef_y_pri_strength: hdr.cdef_y_pri_strength.map(small),
            cdef_y_sec_strength: hdr.cdef_y_sec_strength.map(small),
            cdef_uv_pri_strength: hdr.cdef_uv_pri_strength.map(small),
            cdef_uv_sec_strength: hdr.cdef_uv_sec_strength.map(small),
        });
        let superres = self.stages.superres.then(|| {
            std::array::from_fn(|plane| UpscaleParams {
                sub_x: if plane == 0 { 0 } else { layout.sub.0 },
                frame_width: layout.frame_width,
                upscaled_width: layout.upscaled_width,
                superres_denom: small(hdr.superres_denom),
                mi_cols: layout.mi_cols,
                bit_depth: layout.bit_depth,
            })
        });
        let lr = self.stages.lr.then(|| LrFrame {
            frame_height: layout.frame_height,
            upscaled_width: layout.upscaled_width,
            subsampling_x: layout.sub.0,
            subsampling_y: layout.sub.1,
            bit_depth: layout.bit_depth,
            planes: std::array::from_fn(|plane| {
                if plane >= planes {
                    return LrPlane::none();
                }
                LrPlane {
                    frame_restoration_type: hdr.frame_restoration_type[plane],
                    loop_restoration_size: hdr.loop_restoration_size[plane],
                    // SAFETY: enheterna är skrivna när raderna de gäller är tolkade.
                    units: unsafe { self.grids.lr_units[plane].view() },
                }
            }),
        });
        PostFrame { layout, lf, cdef, superres, lr }
    }

    /// Bilden som pekas ut som primary_ref_frame, om den finns.
    fn primary(&self) -> Option<&Arc<Decoded<P>>> {
        self.refs.get(self.hdr.primary_ref_frame)?.as_ref()
    }

    /// Det som 5.9.2 hämtar från tidigare bilder (load_cdfs,
    /// load_previous_segment_ids), rörelsefältet (7.9) och en tolk per ruta.
    fn setup(&self) {
        let hdr = &*self.hdr;
        let layout = &self.layout;
        if self.refs.iter().flatten().any(|decoded| decoded.is_damaged()) {
            self.out.damaged.store(true, Ordering::Relaxed);
        }
        let primary = self.primary().and_then(|decoded| Some((decoded, decoded.parsed.get()?)));
        if hdr.primary_ref_frame < REFS_PER_FRAME && primary.is_none() {
            self.out.fail("bilden att ärva tabellerna från saknas");
        }
        let start = self.start.get_or_init(|| {
            let cdfs = match primary {
                Some((_, parsed)) => {
                    let mut cdfs = parsed.cdfs.clone();
                    cdfs.clear_counters();
                    cdfs
                }
                None => Cdfs::new(hdr.base_q_idx),
            };
            let prev_segment_ids = match primary {
                Some((decoded, parsed))
                    if hdr.segmentation_enabled
                        && decoded.layout.mi_rows == layout.mi_rows
                        && decoded.layout.mi_cols == layout.mi_cols =>
                {
                    parsed.segment_ids.clone().filter(|ids| ids.len() >= layout.mi_rows * layout.mi_cols)
                }
                _ => None,
            };
            Start { cdfs, prev_segment_ids }
        });

        if hdr.use_ref_frame_mvs {
            let refs = std::array::from_fn(|ref_frame| {
                let index = ref_frame.checked_sub(1)?;
                let slot = &hdr.refs[hdr.ref_frame_idx[index]];
                let parsed = self.refs[index].as_ref()?.parsed.get()?;
                Some(MfRef {
                    // SAFETY: fältet skrevs innan `parsed` sattes och ändras inte mer.
                    saved: unsafe { parsed.saved_mvs.view() },
                    first_row8: 0,
                    mi_rows: slot.ref_mi_rows,
                    mi_cols: slot.ref_mi_cols,
                    intra: matches!(slot.ref_frame_type, KEY_FRAME | INTRA_ONLY_FRAME),
                    order_hints: slot.saved_order_hints,
                })
            });
            let field = MfFrame { order: self.order(), mi_rows: layout.mi_rows, mi_cols: layout.mi_cols, refs };
            // SAFETY: ingen annan rör fältet förrän det här steget är klart.
            motion_field_estimation(&field, 0..layout.mi_rows >> 1, unsafe { self.motion_field.as_mut_slice() });
        }

        for tile in &self.tiles {
            let data = self.data.get(tile.data.clone()).unwrap_or(&[]);
            if data.is_empty() {
                self.out.fail("en ruta saknas");
                continue;
            }
            // SAFETY: varje tolk skriver bara i sin egen rutas del av näten, och
            // det som läses där av andra är rader som tolken har lämnat (se `pick`).
            let setup = unsafe {
                TileSetup {
                    hdr,
                    data,
                    tile_row: tile.row,
                    tile_col: tile.col,
                    cdfs: &start.cdfs,
                    mi: self.grids.mi_mut(),
                    lf_cells: [self.grids.lf_cells[0].view_mut(), self.grids.lf_cells[1].view_mut(), self.grids.lf_cells[2].view_mut()],
                    cdef_idx: self.grids.cdef_idx.view_mut(),
                    lr_units: [self.grids.lr_units[0].view_mut(), self.grids.lr_units[1].view_mut(), self.grids.lr_units[2].view_mut()],
                    prev_segment_ids: start
                        .prev_segment_ids
                        .as_ref()
                        .map(|ids| GridRef::from_slice(ids, layout.mi_cols, layout.mi_rows, layout.mi_cols)),
                    motion_field: hdr.use_ref_frame_mvs.then(|| self.motion_field.view()),
                }
            };
            let parser = TileParser::new(setup);
            // SAFETY: tolken pekar på bildhuvudet, datat, tabellerna och näten,
            // som alla ligger på högen och ägs av `self`. De flyttas eller
            // ändras inte så länge `self` lever, och `tiles` släpps först.
            let parser = unsafe { std::mem::transmute::<TileParser<'_>, TileParser<'static>>(parser) };
            *lock(&tile.parser) = Some(parser);
        }
    }

    /// Resten av rutan från raden `row` går inte att tolka: allt där blir som
    /// i en bild utan innehåll, så att inget gammalt läses.
    fn blank(&self, tile: &TileWork, row: usize) {
        let layout = &self.layout;
        let area = &tile.area;
        let mi_row = area.mi_row_start + row * layout.sb4;
        let (rows, cols) = (area.mi_row_end.saturating_sub(mi_row), area.mi_col_end.saturating_sub(area.mi_col_start));
        // SAFETY: bara den här rutans tolkning skriver här, och ingen läser
        // raderna förrän steget är klart.
        unsafe {
            self.grids.mi_mut().blank(mi_row, area.mi_col_start, rows, cols);
            for plane in 0..layout.planes() {
                let (sx, sy) = layout.sub_of(plane);
                let grid = &self.grids.lf_cells[plane];
                grid.view_mut().fill(mi_row >> sy, area.mi_col_start >> sx, (rows + sy) >> sy, (cols + sx) >> sx, Cell::default());
            }
            self.grids.cdef_idx.view_mut().fill(mi_row >> 4, area.mi_col_start >> 4, rows.div_ceil(16), cols.div_ceil(16), -1);
        }
    }

    fn parse(&self, index: usize, row: usize, scratch: &mut Scratch) {
        let tile = &self.tiles[index];
        let Some(slot) = tile.recs.get(row) else { return };
        let mut rec = Rec { row: self.recs.take(), damaged: false, need: [0; REFS_PER_FRAME + 1], charge: None };
        let mut parser = lock(&tile.parser);
        let parsed = match parser.as_mut() {
            Some(parser) => match parser.parse_sb_row(&mut rec.row) {
                Ok(()) => true,
                Err(error) => {
                    self.out.fail(error.what());
                    false
                }
            },
            None => false,
        };
        if parsed {
            if row + 1 == tile.sb_rows
                && let Some(parser) = parser.take()
            {
                let (cdfs, clean) = parser.finish();
                if !clean {
                    self.out.fail("rutans data tog inte slut där den skulle");
                }
                if !self.hdr.disable_frame_end_update_cdf && index == self.hdr.context_update_tile_id {
                    *lock(&tile.final_cdfs) = Some(cdfs);
                }
            }
            if self.refs.iter().flatten().any(|decoded| !decoded.complete()) {
                let need = rows_needed(&self.recon_frame(), &tile.area, &mut scratch.recon, &rec.row);
                rec.need[..REFS_PER_FRAME].copy_from_slice(&need);
            }
        } else {
            if parser.take().is_some() || row == 0 {
                self.blank(tile, row);
            }
            self.out.damaged.store(true, Ordering::Relaxed);
            rec.row.clear();
            rec.damaged = true;
        }
        drop(parser);
        self.save_mvs(tile, row);
        // Lagningen läser samma rader i sin bild, också om raden visar sig
        // vara trasig först när den återskapas.
        let bottom = (tile.area.mi_row_start + (row + 1) * self.layout.sb4).min(tile.area.mi_row_end) * MI_SIZE;
        rec.need[REFS_PER_FRAME] = bottom;
        rec.charge = Some(self.recs.waiting.charge(rec.row.bytes()));
        *lock(slot) = Some(rec);
    }

    /// 7.19 för rutans del av en rad av superblock som just tolkades, medan
    /// rutorna ligger kvar nära.
    fn save_mvs(&self, tile: &TileWork, row: usize) {
        if self.saved_mvs.rows == 0 {
            return;
        }
        let area = &tile.area;
        let first = area.mi_row_start + row * self.layout.sb4;
        let last = (first + self.layout.sb4).min(area.mi_row_end).min(self.layout.mi_rows);
        let (left, right) = (area.mi_col_start, area.mi_col_end.min(self.layout.mi_cols));
        // SAFETY: varje rutas tolkning skriver bara platserna i sin egen del,
        // och de läses först när hela bilden är tolkad (`parsed`).
        let mut saved = unsafe { self.saved_mvs.view_mut() };
        let (mi, past) = (self.mi(), past_refs(&self.order()));
        for y8 in first >> 1..last >> 1 {
            let len = (right >> 1).saturating_sub(left >> 1);
            save_motion_row(mi, 2 * y8 + 1, left & !1, &past, saved.row_mut(y8, left >> 1, len));
        }
    }

    fn recon(&self, index: usize, row: usize, scratch: &mut Scratch) {
        let tile = &self.tiles[index];
        let Some(rec) = tile.recs.get(row).and_then(|slot| lock(slot).take()) else { return };
        // SAFETY: steget skriver bara i sin egen rad av superblock i sin egen
        // ruta, och läser ovanför den bara det som samma ruta redan har
        // återskapat. Filtren rör inte raden förrän steget är klart.
        let mut cur = unsafe { self.bufs.cur.views_mut() };
        let mut over = lock(&self.over[index]);
        let whole = !rec.damaged
            && match recon_row(&self.recon_frame(), &tile.area, &mut scratch.recon, &mut cur, &over, &rec.row) {
                Ok(()) => true,
                Err(why) => {
                    self.out.fail(why);
                    false
                }
            };
        if !whole {
            self.out.damaged.store(true, Ordering::Relaxed);
            let fits = |from: &&Arc<Decoded<P>>| {
                from.layout.upscaled_width == self.layout.frame_width
                    && from.layout.frame_height == self.layout.frame_height
                    && from.layout.sub == self.layout.sub
                    && from.layout.mono == self.layout.mono
                    && from.layout.bit_depth == self.layout.bit_depth
            };
            // SAFETY: raderna är färdiga i den bilden (se `refs_ready`).
            let from = self.patch.as_ref().filter(fits).map(|from| unsafe { from.pic.views() });
            conceal(&self.layout, &tile.area, row, &mut cur, from.as_ref());
        }
        if self.stages.lf {
            keep_last_row(&self.layout, &tile.area, row, &cur, &mut over);
        }
        self.recs.give(rec.row);
    }

    fn filter(&self, recon_sb: usize, scratch: &mut Scratch) {
        let mut post = lock(&self.post);
        let frame = self.post_frame();
        // SAFETY: bara ett filtersteg i taget körs för bilden, och raderna i
        // de `recon_sb` första raderna av superblock rör återskapandet inte mer.
        let rows = unsafe { post.advance(&frame, &self.bufs, recon_sb, &mut scratch.lr) };
        if rows != ALL_ROWS {
            self.out.rows_done.fetch_max(rows, Ordering::AcqRel);
        }
    }

    /// 7.20 för det som inte är bildpunkter: tabellerna, rörelsevektorerna
    /// (7.19) och segmenten.
    fn wrap(&self) {
        let hdr = &*self.hdr;
        let layout = &self.layout;
        let Some(start) = self.start.get() else { return };
        let saved = self.tiles.get(hdr.context_update_tile_id).and_then(|tile| lock(&tile.final_cdfs).take());
        let cdfs = saved.unwrap_or_else(|| start.cdfs.clone());
        let saved_mvs = self.saved_mvs.clone();
        let segment_ids = if !hdr.segmentation_enabled {
            None
        } else if !hdr.segmentation_update_map {
            // 7.4, steg 7.
            start.prev_segment_ids.clone()
        } else {
            let mi = self.mi();
            let mut ids = Vec::with_capacity(layout.mi_rows * layout.mi_cols);
            for row in 0..layout.mi_rows {
                ids.extend((0..layout.mi_cols).map(|col| mi.at(row, col).segment_id()));
            }
            Some(Arc::new(ids))
        };
        let _ = self.out.parsed.set(Parsed { cdfs, saved_mvs, segment_ids });
    }

    /// Bilden blir inte bättre än så här: det som väntar på den släpps.
    fn give_up(&self) {
        self.out.fail("avkodningen av bilden avbröts");
        self.out.parsed.get_or_init(|| Parsed {
            cdfs: match self.start.get() {
                Some(start) => start.cdfs.clone(),
                None => Cdfs::new(self.hdr.base_q_idx),
            },
            saved_mvs: Arc::new(Grid::new(0, 0, SavedMv::default())),
            segment_ids: None,
        });
        self.out.rows_done.store(ALL_ROWS, Ordering::Release);
    }

    /// Första raden av superblock, räknat i hela bilden, som någon ruta inte
    /// har återskapat än.
    fn recon_sb(&self, lanes: &Lanes) -> usize {
        let total = self.layout.sb_rows();
        let mut first = total;
        for (tile, lane) in self.tiles.iter().zip(&lanes.tiles) {
            if lane.reconned < tile.sb_rows {
                first = first.min(tile.sb0 + lane.reconned);
            }
        }
        first
    }

    /// Är raderna som `row` i rutan läser färdiga i de andra bilderna?
    fn refs_ready(&self, tile: &TileWork, row: usize) -> bool {
        let Some(slot) = tile.recs.get(row) else { return true };
        let slot = lock(slot);
        let Some(rec) = slot.as_ref() else { return true };
        let refs = self.refs.iter().chain(std::iter::once(&self.patch));
        refs.zip(rec.need).all(|(decoded, need)| match decoded {
            Some(decoded) => need == 0 || decoded.rows_done.load(Ordering::Acquire) >= need,
            None => true,
        })
    }
}

impl<P: Depth> FrameJob<P> {
    /// Förberedelsen, om den är nästa steg. `Err` när inget annat kan göras
    /// före den.
    fn pick_setup(&self, lanes: &mut Lanes) -> Result<Option<Step>, ()> {
        if lanes.aborted || lanes.finished {
            return Err(());
        }
        match lanes.setup {
            WAITING => {
                // Tabellerna, segmenten och rörelsevektorerna hämtas ur
                // färdigtolkade bilder.
                if !self.refs.iter().flatten().all(|decoded| decoded.parsed.get().is_some()) {
                    return Err(());
                }
                lanes.setup = RUNNING;
                lanes.running += 1;
                Ok(Some(Step::Setup))
            }
            RUNNING => Err(()),
            _ => Ok(None),
        }
    }

    /// Tolkningen av nästa rad i någon ruta. Den får gå `ahead` rader före
    /// återskapandet.
    fn pick_parse(&self, lanes: &mut Lanes, ahead: usize) -> Option<Step> {
        for (index, tile) in self.tiles.iter().enumerate() {
            let lane = lanes.tiles[index];
            if !lane.parsing && lane.parsed < tile.sb_rows && lane.parsed - lane.reconned < ahead {
                lanes.tiles[index].parsing = true;
                lanes.running += 1;
                return Some(Step::Parse { tile: index, row: lane.parsed });
            }
        }
        None
    }

    fn pick_wrap(&self, lanes: &mut Lanes) -> Option<Step> {
        if lanes.wrap == WAITING && self.tiles.iter().zip(&lanes.tiles).all(|(tile, lane)| lane.parsed >= tile.sb_rows) {
            lanes.wrap = RUNNING;
            lanes.running += 1;
            return Some(Step::Wrap);
        }
        None
    }
}

impl<P: Depth> Task for FrameJob<P> {
    /// Tolkningen är en enda lång kedja genom alla bilder: nästa bild kan
    /// börja först när den här är färdigtolkad. Den får inte vänta i onödan.
    fn pick_urgent(&self) -> Option<Step> {
        let mut lanes = lock(&self.lanes);
        match self.pick_setup(&mut lanes) {
            Err(()) => None,
            Ok(Some(step)) => Some(step),
            // Är det för mycket som väntar tas raderna i stället i `pick`, en i
            // taget. Det kan inte låsa sig: så arbetar en ensam tråd alltid.
            Ok(None) => {
                let ahead = if self.recs.waiting.bytes() > WAITING_BYTES { 1 } else { usize::MAX };
                self.pick_wrap(&mut lanes).or_else(|| self.pick_parse(&mut lanes, ahead))
            }
        }
    }

    /// Ordningen för en ensam tråd: en rad tolkas, återskapas och filtreras
    /// innan nästa börjar, så att det som räknas på ligger kvar nära.
    fn pick(&self) -> Option<Step> {
        let mut lanes = lock(&self.lanes);
        match self.pick_setup(&mut lanes) {
            Err(()) => return None,
            Ok(Some(step)) => return Some(step),
            Ok(None) => {}
        }
        if !lanes.filtering {
            let recon_sb = self.recon_sb(&lanes);
            if recon_sb > lanes.filtered {
                lanes.filtering = true;
                lanes.running += 1;
                return Some(Step::Filter { recon_sb });
            }
        }
        for (index, tile) in self.tiles.iter().enumerate() {
            let lane = lanes.tiles[index];
            if !lane.reconning && lane.reconned < lane.parsed && self.refs_ready(tile, lane.reconned) {
                lanes.tiles[index].reconning = true;
                lanes.running += 1;
                return Some(Step::Recon { tile: index, row: lane.reconned });
            }
        }
        self.pick_parse(&mut lanes, 1).or_else(|| self.pick_wrap(&mut lanes))
    }

    fn run(&self, step: Step, scratch: &mut Scratch) {
        match step {
            Step::Setup => self.setup(),
            Step::Parse { tile, row } => self.parse(tile, row, scratch),
            Step::Recon { tile, row } => self.recon(tile, row, scratch),
            Step::Filter { recon_sb } => self.filter(recon_sb, scratch),
            Step::Wrap => self.wrap(),
            Step::Grain => {}
        }
    }

    fn complete(&self, step: Step, ok: bool) -> bool {
        let mut lanes = lock(&self.lanes);
        lanes.running = lanes.running.saturating_sub(1);
        if !ok {
            lanes.aborted = true;
        }
        if lanes.aborted {
            if lanes.running > 0 || lanes.finished {
                return false;
            }
            self.give_up();
            lanes.finished = true;
            return true;
        }
        match step {
            Step::Setup => lanes.setup = DONE,
            Step::Parse { tile, .. } => {
                lanes.tiles[tile].parsing = false;
                lanes.tiles[tile].parsed += 1;
            }
            Step::Recon { tile, .. } => {
                lanes.tiles[tile].reconning = false;
                lanes.tiles[tile].reconned += 1;
            }
            Step::Filter { recon_sb } => {
                lanes.filtering = false;
                lanes.filtered = recon_sb;
            }
            Step::Wrap => lanes.wrap = DONE,
            Step::Grain => {}
        }
        if lanes.wrap == DONE && lanes.filtered >= self.layout.sb_rows() {
            // En referens kan ha visat sig vara skadad först när den räknades
            // färdig, efter `setup`. Raderna som lästes var klara då, så det
            // som gick fel i dem syns här.
            if self.refs.iter().flatten().any(|decoded| decoded.is_damaged()) {
                self.out.damaged.store(true, Ordering::Relaxed);
            }
            self.out.rows_done.store(ALL_ROWS, Ordering::Release);
            lanes.finished = true;
            return true;
        }
        false
    }

    fn abandon(&self) {
        let mut lanes = lock(&self.lanes);
        lanes.aborted = true;
        lanes.finished = true;
        self.give_up();
    }
}

/// Filmkornet till en bild som ska visas (7.18.3). Bilden som sparas som
/// referens är utan korn, så resultatet får eget minne.
pub(super) struct GrainJob<P: Depth> {
    source: Arc<Decoded<P>>,
    picture: Arc<Picture<P>>,
    params: FilmGrainParams,
    matrix_coefficients: u8,
    state: Mutex<u8>,
}

impl<P: Depth> GrainJob<P> {
    pub fn new(source: Arc<Decoded<P>>, params: FilmGrainParams, matrix_coefficients: u8, pools: &Pools) -> Arc<Self> {
        let layout = &source.layout;
        let (width, height) = layout.final_size();
        let picture = Arc::new(Picture::new(P::pool(pools), width, height, layout.sub, layout.mono));
        Arc::new(Self { source, picture, params, matrix_coefficients, state: Mutex::new(WAITING) })
    }

    pub fn done(&self) -> bool {
        *lock(&self.state) == DONE
    }

    pub fn picture(&self) -> AnyPicture {
        P::any_picture(self.picture.clone())
    }
}

impl<P: Depth> Task for GrainJob<P> {
    fn pick(&self) -> Option<Step> {
        let mut state = lock(&self.state);
        if *state != WAITING || !self.source.complete() {
            return None;
        }
        *state = RUNNING;
        Some(Step::Grain)
    }

    fn run(&self, _step: Step, scratch: &mut Scratch) {
        let layout = &self.source.layout;
        // SAFETY: källan är färdig och ändras inte mer, och ingen annan har
        // bilden som skrivs förrän steget är klart.
        let (src, mut dst) = unsafe { (self.source.pic.views(), self.picture.views_mut()) };
        apply_film_grain(
            &self.params,
            &src,
            &mut dst,
            layout.upscaled_width,
            layout.frame_height,
            layout.sub.0,
            layout.sub.1,
            layout.bit_depth,
            layout.mono,
            self.matrix_coefficients,
            &mut scratch.grain,
        );
    }

    fn complete(&self, _step: Step, _ok: bool) -> bool {
        *lock(&self.state) = DONE;
        true
    }

    fn abandon(&self) {
        *lock(&self.state) = DONE;
    }
}
