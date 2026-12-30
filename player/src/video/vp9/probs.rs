//! The probabilities: how they are sent (6.3), counted (8.3) and adapted (8.4).
use super::bits::BoolDecoder;
use super::header::{Header, SWITCHABLE};
use super::tables as t;

/// The transform's size: 4x4, 8x8, 16x16 or 32x32.
pub const TX_4X4: u8 = 0;
pub const TX_8X8: u8 = 1;
pub const TX_16X16: u8 = 2;
pub const TX_32X32: u8 = 3;
/// The size is given at each block.
pub const TX_SELECT: u8 = 4;

/// [size][plane > 0][inter][band][context][node]
pub type CoefProbs = [[[[[[u8; 3]; 6]; 6]; 2]; 2]; 4];

#[derive(Clone)]
pub struct MvComponent {
    pub sign: u8,
    pub classes: [u8; 10],
    pub class0: u8,
    pub bits: [u8; 10],
    pub class0_fr: [[u8; 3]; 2],
    pub fr: [u8; 3],
    pub class0_hp: u8,
    pub hp: u8,
}

#[derive(Clone)]
pub struct Probs {
    pub coef: CoefProbs,
    pub skip: [u8; 3],
    pub tx: [[[u8; 3]; 2]; 4],
    pub inter_mode: [[u8; 3]; 7],
    pub interp_filter: [[u8; 2]; 4],
    pub is_inter: [u8; 4],
    pub comp_mode: [u8; 5],
    pub single_ref: [[u8; 2]; 5],
    pub comp_ref: [u8; 5],
    pub y_mode: [[u8; 9]; 4],
    pub uv_mode: [[u8; 9]; 10],
    pub partition: [[u8; 3]; 16],
    pub mv_joint: [u8; 3],
    pub mv: [MvComponent; 2],
}

impl Default for Probs {
    fn default() -> Self {
        Self {
            coef: t::COEF_PROBS,
            skip: t::SKIP_PROB,
            tx: t::TX_PROBS,
            inter_mode: t::INTER_MODE_PROBS,
            interp_filter: t::INTERP_FILTER_PROBS,
            is_inter: t::IS_INTER_PROB,
            comp_mode: t::COMP_MODE_PROB,
            single_ref: t::SINGLE_REF_PROB,
            comp_ref: t::COMP_REF_PROB,
            y_mode: t::Y_MODE_PROBS,
            uv_mode: t::UV_MODE_PROBS,
            partition: t::PARTITION_PROBS,
            mv_joint: t::MV_JOINT_PROBS,
            mv: [0, 1].map(|i| MvComponent {
                sign: t::MV_SIGN_PROB[i],
                classes: t::MV_CLASS_PROBS[i],
                class0: t::MV_CLASS0_BIT_PROB[i],
                bits: t::MV_BITS_PROB[i],
                class0_fr: t::MV_CLASS0_FR_PROBS[i],
                fr: t::MV_FR_PROBS[i],
                class0_hp: t::MV_CLASS0_HP_PROB[i],
                hp: t::MV_HP_PROB[i],
            }),
        }
    }
}

/// How many references a block may have.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum ReferenceMode {
    #[default]
    Single,
    Compound,
    Select,
}

/// The compressed header apart from the probabilities.
#[derive(Debug, Clone, Copy, Default)]
pub struct Modes {
    pub tx_mode: u8,
    pub reference: ReferenceMode,
}

/// 6.3.4 to 6.3.6
#[cold]
fn updated(r: &mut BoolDecoder, prob: u8) -> u8 {
    let delta = if !r.bit() {
        r.literal(4)
    } else if !r.bit() {
        r.literal(4) + 16
    } else if !r.bit() {
        r.literal(5) + 32
    } else {
        let v = r.literal(7);
        if v < 65 { v + 64 } else { (v << 1) - 1 + r.literal(1) }
    };
    // 255 is not allowed; then the last one in the table is used.
    let v = i32::from(t::INV_MAP[(delta as usize).min(254)]);
    let recenter = |m: i32| {
        if v > 2 * m {
            v
        } else if v & 1 != 0 {
            m - ((v + 1) >> 1)
        } else {
            m + (v >> 1)
        }
    };
    let m = i32::from(prob) - 1;
    let new = if m << 1 <= 255 { 1 + recenter(m) } else { 255 - recenter(254 - m) };
    new.clamp(1, 255) as u8
}

fn diff(r: &mut BoolDecoder, prob: &mut u8) {
    if r.read(252) {
        *prob = updated(r, *prob);
    }
}

fn diffs<'a>(r: &mut BoolDecoder, probs: impl IntoIterator<Item = &'a mut u8>) {
    for prob in probs {
        diff(r, prob);
    }
}

fn mv_update<'a>(r: &mut BoolDecoder, probs: impl IntoIterator<Item = &'a mut u8>) {
    for prob in probs {
        if r.read(252) {
            *prob = (r.literal(7) << 1 | 1) as u8;
        }
    }
}

/// Reads the compressed header (6.3) and changes the probabilities.
/// `None` when it cannot be read.
pub fn read_compressed(data: &[u8], h: &Header, p: &mut Probs) -> Option<Modes> {
    let r = &mut BoolDecoder::new(data)?;
    let mut tx_mode = TX_4X4;
    if !h.lossless {
        tx_mode = r.literal(2) as u8;
        if tx_mode == TX_32X32 {
            tx_mode += r.literal(1) as u8;
        }
    }
    if tx_mode == TX_SELECT {
        for size in 1..4 {
            for context in &mut p.tx[size] {
                diffs(r, &mut context[..size]);
            }
        }
    }
    for size in 0..=tx_mode.min(TX_32X32) {
        if r.bit() {
            for bands in p.coef[usize::from(size)].iter_mut().flatten() {
                for (band, contexts) in bands.iter_mut().enumerate() {
                    diffs(r, contexts[..if band == 0 { 3 } else { 6 }].iter_mut().flatten());
                }
            }
        }
    }
    diffs(r, &mut p.skip);
    let mut reference = ReferenceMode::Single;
    if !h.intra {
        diffs(r, p.inter_mode.iter_mut().flatten());
        if h.filter == SWITCHABLE {
            diffs(r, p.interp_filter.iter_mut().flatten());
        }
        diffs(r, &mut p.is_inter);
        if h.compound.is_some() && r.bit() {
            reference = if r.bit() { ReferenceMode::Select } else { ReferenceMode::Compound };
        }
        if reference == ReferenceMode::Select {
            diffs(r, &mut p.comp_mode);
        }
        if reference != ReferenceMode::Compound {
            diffs(r, p.single_ref.iter_mut().flatten());
        }
        if reference != ReferenceMode::Single {
            diffs(r, &mut p.comp_ref);
        }
        diffs(r, p.y_mode.iter_mut().flatten());
        diffs(r, p.partition.iter_mut().flatten());
        mv_update(r, &mut p.mv_joint);
        for c in &mut p.mv {
            mv_update(r, [&mut c.sign]);
            mv_update(r, &mut c.classes);
            mv_update(r, [&mut c.class0]);
            mv_update(r, &mut c.bits);
        }
        for c in &mut p.mv {
            mv_update(r, c.class0_fr.iter_mut().flatten());
            mv_update(r, &mut c.fr);
        }
        if h.high_precision {
            for c in &mut p.mv {
                mv_update(r, [&mut c.class0_hp]);
                mv_update(r, [&mut c.hp]);
            }
        }
    }
    (!r.overrun()).then_some(Modes { tx_mode, reference })
}

#[derive(Clone, Default)]
pub struct MvCounts {
    pub sign: [u32; 2],
    pub classes: [u32; 11],
    pub class0: [u32; 2],
    pub bits: [[u32; 2]; 10],
    pub class0_fr: [[u32; 4]; 2],
    pub fr: [u32; 4],
    pub class0_hp: [u32; 2],
    pub hp: [u32; 2],
}

/// One number for each band and context, at place band * 8 + context.
#[derive(Clone)]
pub struct ByPlace<T>(pub [T; 64]);

impl<T: Copy + Default> Default for ByPlace<T> {
    fn default() -> Self {
        Self([T::default(); 64])
    }
}

impl<T> ByPlace<T> {
    fn iter(&self) -> std::slice::Iter<'_, T> {
        self.0.iter()
    }
    fn iter_mut(&mut self) -> std::slice::IterMut<'_, T> {
        self.0.iter_mut()
    }
}

/// How often each value has occurred in the picture (8.3).
#[derive(Clone, Default)]
pub struct Counts {
    /// Zero, one or more, or the end of the block.
    pub token: [[[ByPlace<[u32; 4]>; 2]; 2]; 4],
    /// The times the block was not over.
    pub more: [[[ByPlace<u32>; 2]; 2]; 4],
    pub skip: [[u32; 2]; 3],
    pub tx: [[[u32; 4]; 2]; 4],
    pub inter_mode: [[u32; 4]; 7],
    pub interp_filter: [[u32; 3]; 4],
    pub is_inter: [[u32; 2]; 4],
    pub comp_mode: [[u32; 2]; 5],
    pub single_ref: [[[u32; 2]; 2]; 5],
    pub comp_ref: [[u32; 2]; 5],
    pub y_mode: [[u32; 10]; 4],
    pub uv_mode: [[u32; 10]; 10],
    pub partition: [[u32; 4]; 16],
    pub mv_joint: [u32; 4],
    pub mv: [MvCounts; 2],
}

macro_rules! add_flat {
    ($to:expr, $from:expr, $($flat:ident)*) => {
        for (a, b) in $to.iter_mut()$(.$flat())*.zip($from.iter()$(.$flat())*) {
            *a = a.wrapping_add(*b);
        }
    };
}

impl Counts {
    /// Adds up the counts from two parts of the picture.
    pub fn add(&mut self, o: &Self) {
        for (a, b) in self.token.iter_mut().flatten().flatten().zip(o.token.iter().flatten().flatten()) {
            add_flat!(a, b, flatten);
        }
        for (a, b) in self.more.iter_mut().flatten().flatten().zip(o.more.iter().flatten().flatten()) {
            add_flat!(a, b,);
        }
        add_flat!(self.skip, o.skip, flatten);
        add_flat!(self.tx, o.tx, flatten flatten);
        add_flat!(self.inter_mode, o.inter_mode, flatten);
        add_flat!(self.interp_filter, o.interp_filter, flatten);
        add_flat!(self.is_inter, o.is_inter, flatten);
        add_flat!(self.comp_mode, o.comp_mode, flatten);
        add_flat!(self.single_ref, o.single_ref, flatten flatten);
        add_flat!(self.comp_ref, o.comp_ref, flatten);
        add_flat!(self.y_mode, o.y_mode, flatten);
        add_flat!(self.uv_mode, o.uv_mode, flatten);
        add_flat!(self.partition, o.partition, flatten);
        add_flat!(self.mv_joint, o.mv_joint,);
        for (a, b) in self.mv.iter_mut().zip(&o.mv) {
            add_flat!(a.sign, b.sign,);
            add_flat!(a.classes, b.classes,);
            add_flat!(a.class0, b.class0,);
            add_flat!(a.bits, b.bits, flatten);
            add_flat!(a.class0_fr, b.class0_fr, flatten);
            add_flat!(a.fr, b.fr,);
            add_flat!(a.class0_hp, b.class0_hp,);
            add_flat!(a.hp, b.hp,);
        }
    }
}

/// 8.4.1
fn merge(prob: u8, no: u32, yes: u32, saturation: u32, factor: u32) -> u8 {
    let total = no + yes;
    if total == 0 {
        return prob;
    }
    let seen = ((u64::from(no) * 256 + u64::from(total >> 1)) / u64::from(total)).clamp(1, 255) as u32;
    let factor = factor * total.min(saturation) / saturation;
    ((u32::from(prob) * (256 - factor) + seen * factor + 128) >> 8) as u8
}

fn adapt(prob: &mut u8, counts: &[u32; 2]) {
    *prob = merge(*prob, counts[0], counts[1], 20, 128);
}

/// Adapts a tree (8.4.2). Each node has two branches: a value, or
/// the next node as a negative number.
fn adapt_tree(probs: &mut [u8], counts: &[u32], tree: &[[i8; 2]]) {
    fn walk(node: usize, probs: &mut [u8], counts: &[u32], tree: &[[i8; 2]]) -> u32 {
        let [no, yes] = tree[node].map(|branch| {
            if branch < 0 { walk(-branch as usize, probs, counts, tree) } else { counts[branch as usize] }
        });
        probs[node] = merge(probs[node], no, yes, 20, 128);
        no + yes
    }
    walk(0, probs, counts, tree);
}

const PARTITION_TREE: [[i8; 2]; 3] = [[0, -1], [1, -2], [2, 3]];
const INTRA_MODE_TREE: [[i8; 2]; 9] = [[0, -1], [9, -2], [1, -3], [-4, -6], [2, -5], [4, 5], [3, -7], [8, -8], [6, 7]];
const INTER_MODE_TREE: [[i8; 2]; 3] = [[2, -1], [0, -2], [1, 3]];
const FILTER_TREE: [[i8; 2]; 2] = [[0, -1], [1, 2]];
const JOINT_TREE: [[i8; 2]; 3] = [[0, -1], [1, -2], [2, 3]];
const CLASS_TREE: [[i8; 2]; 10] =
    [[0, -1], [1, -2], [-3, -4], [2, 3], [-5, -6], [4, 5], [6, -7], [-8, -9], [7, 8], [9, 10]];
const CHAIN: [[i8; 2]; 3] = [[0, -1], [1, -2], [2, 3]];

/// The coefficients' probabilities after the picture (8.4.3). `before` is those
/// that were saved before it.
pub fn adapt_coefs(p: &mut Probs, before: &Probs, counts: &Counts, factor: u32) {
    p.coef = before.coef;
    for size in 0..4 {
        for (kind, bands) in p.coef[size].iter_mut().flatten().enumerate() {
            for (band, contexts) in bands.iter_mut().enumerate() {
                for (context, probs) in contexts[..if band == 0 { 3 } else { 6 }].iter_mut().enumerate() {
                    let place = 8 * band + context;
                    let [zero, one, two, end] = counts.token[size][kind >> 1][kind & 1].0[place];
                    let more = counts.more[size][kind >> 1][kind & 1].0[place];
                    probs[0] = merge(probs[0], end, more, 24, factor);
                    probs[1] = merge(probs[1], zero, one + two, 24, factor);
                    probs[2] = merge(probs[2], one, two, 24, factor);
                }
            }
        }
    }
}

/// Everything else (8.4.4).
pub fn adapt_rest(p: &mut Probs, before: &Probs, c: &Counts, h: &Header, modes: &Modes) {
    let coef = p.coef;
    *p = before.clone();
    p.coef = coef;
    fn pairs<'a>(probs: impl Iterator<Item = &'a mut u8>, counts: impl Iterator<Item = &'a [u32; 2]>) {
        probs.zip(counts).for_each(|(prob, counts)| adapt(prob, counts));
    }
    fn trees<const P: usize, const C: usize>(probs: &mut [[u8; P]], counts: &[[u32; C]], tree: &[[i8; 2]]) {
        probs.iter_mut().zip(counts).for_each(|(probs, counts)| adapt_tree(probs, counts, tree));
    }
    pairs(p.is_inter.iter_mut(), c.is_inter.iter());
    pairs(p.comp_mode.iter_mut(), c.comp_mode.iter());
    pairs(p.comp_ref.iter_mut(), c.comp_ref.iter());
    pairs(p.single_ref.iter_mut().flatten(), c.single_ref.iter().flatten());
    trees(&mut p.inter_mode, &c.inter_mode, &INTER_MODE_TREE);
    trees(&mut p.y_mode, &c.y_mode, &INTRA_MODE_TREE);
    trees(&mut p.uv_mode, &c.uv_mode, &INTRA_MODE_TREE);
    trees(&mut p.partition, &c.partition, &PARTITION_TREE);
    pairs(p.skip.iter_mut(), c.skip.iter());
    if h.filter == SWITCHABLE {
        trees(&mut p.interp_filter, &c.interp_filter, &FILTER_TREE);
    }
    if modes.tx_mode == TX_SELECT {
        const TREES: [&[[i8; 2]]; 4] = [&[], &[[0, 1]], &[[0, -1], [1, 2]], &CHAIN];
        for size in 1..4 {
            trees(&mut p.tx[size], &c.tx[size], TREES[size]);
        }
    }
    adapt_tree(&mut p.mv_joint, &c.mv_joint, &JOINT_TREE);
    for (p, c) in p.mv.iter_mut().zip(&c.mv) {
        adapt(&mut p.sign, &c.sign);
        adapt_tree(&mut p.classes, &c.classes, &CLASS_TREE);
        adapt(&mut p.class0, &c.class0);
        pairs(p.bits.iter_mut(), c.bits.iter());
        trees(&mut p.class0_fr, &c.class0_fr, &CHAIN);
        adapt_tree(&mut p.fr, &c.fr, &CHAIN);
        if h.high_precision {
            adapt(&mut p.class0_hp, &c.class0_hp);
            adapt(&mut p.hp, &c.hp);
        }
    }
}
