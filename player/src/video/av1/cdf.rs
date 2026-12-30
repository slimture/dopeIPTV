//! All tables that the symbol decoder adapts while a picture is read. The fields
//! are named as in the standard without the ending Cdf: YModeCdf is `y_mode`,
//! PaletteSize2YColorCdf is `palette_size_2_y_color`. Each innermost table
//! is laid out as the symbol decoder wants it, see `Cdf`.
use super::symbol::Cdf;
use super::tables as t;

/// The tables from the standard's form, `S`.
trait FromSpec<S> {
    fn of(spec: &S) -> Self;
}

trait Leaves {
    fn clear_counters(&mut self);
}

impl<const N: usize, const L: usize, const M: usize> FromSpec<[u16; M]> for Cdf<N, L> {
    fn of(spec: &[u16; M]) -> Self {
        Cdf::new(spec)
    }
}

impl<const N: usize, const L: usize> Leaves for Cdf<N, L> {
    fn clear_counters(&mut self) {
        self.clear_counter();
    }
}

impl<S, T: FromSpec<S>, const N: usize> FromSpec<[S; N]> for [T; N] {
    fn of(spec: &[S; N]) -> Self {
        std::array::from_fn(|i| T::of(&spec[i]))
    }
}

impl<T: Leaves, const N: usize> Leaves for [T; N] {
    fn clear_counters(&mut self) {
        for inner in self {
            inner.clear_counters();
        }
    }
}

/// Which set of the coefficient tables applies (init_coeff_cdfs).
fn coeff_set(base_q_idx: i32) -> usize {
    match base_q_idx {
        ..=20 => 0,
        21..=60 => 1,
        61..=120 => 2,
        _ => 3,
    }
}

macro_rules! cdfs {
    (
        övriga { $($name:ident: $ty:ty = $init:expr,)* }
        koefficienter { $($cname:ident: $cty:ty = $cinit:ident,)* }
    ) => {
        #[derive(Clone)]
        pub struct Cdfs {
            $(pub $name: $ty,)*
            $(pub $cname: $cty,)*
        }

        impl Cdfs {
            /// init_non_coeff_cdfs and init_coeff_cdfs: the initial values of the standard.
            pub fn new(base_q_idx: i32) -> Box<Cdfs> {
                let set = coeff_set(base_q_idx);
                Box::new(Cdfs {
                    $($name: FromSpec::of(&$init),)*
                    $($cname: FromSpec::of(&t::$cinit[set]),)*
                })
            }

            /// Resets the counter in every table, as load_cdfs does.
            pub fn clear_counters(&mut self) {
                $(self.$name.clear_counters();)*
                $(self.$cname.clear_counters();)*
            }
        }
    };
}

cdfs! {
    övriga {
        // Used only in pictures without prediction from other pictures, and they
        // always begin from the initial values. So it can be here, although the
        // standard resets it for every tile.
        intra_frame_y_mode: [[Cdf<13, 16>; 5]; 5] = t::DEFAULT_INTRA_FRAME_Y_MODE_CDF,
        y_mode: [Cdf<13, 16>; 4] = t::DEFAULT_Y_MODE_CDF,
        uv_mode_cfl_not_allowed: [Cdf<13, 16>; 13] = t::DEFAULT_UV_MODE_CFL_NOT_ALLOWED_CDF,
        uv_mode_cfl_allowed: [Cdf<14, 16>; 13] = t::DEFAULT_UV_MODE_CFL_ALLOWED_CDF,
        angle_delta: [Cdf<7, 8>; 8] = t::DEFAULT_ANGLE_DELTA_CDF,
        intrabc: Cdf<2, 2> = t::DEFAULT_INTRABC_CDF,
        partition_w8: [Cdf<4, 4>; 4] = t::DEFAULT_PARTITION_W8_CDF,
        partition_w16: [Cdf<10, 16>; 4] = t::DEFAULT_PARTITION_W16_CDF,
        partition_w32: [Cdf<10, 16>; 4] = t::DEFAULT_PARTITION_W32_CDF,
        partition_w64: [Cdf<10, 16>; 4] = t::DEFAULT_PARTITION_W64_CDF,
        partition_w128: [Cdf<8, 8>; 4] = t::DEFAULT_PARTITION_W128_CDF,
        segment_id: [Cdf<8, 8>; 3] = t::DEFAULT_SEGMENT_ID_CDF,
        segment_id_predicted: [Cdf<2, 2>; 3] = t::DEFAULT_SEGMENT_ID_PREDICTED_CDF,
        tx_8x8: [Cdf<2, 2>; 3] = t::DEFAULT_TX_8X8_CDF,
        tx_16x16: [Cdf<3, 4>; 3] = t::DEFAULT_TX_16X16_CDF,
        tx_32x32: [Cdf<3, 4>; 3] = t::DEFAULT_TX_32X32_CDF,
        tx_64x64: [Cdf<3, 4>; 3] = t::DEFAULT_TX_64X64_CDF,
        txfm_split: [Cdf<2, 2>; 21] = t::DEFAULT_TXFM_SPLIT_CDF,
        filter_intra_mode: Cdf<5, 8> = t::DEFAULT_FILTER_INTRA_MODE_CDF,
        filter_intra: [Cdf<2, 2>; 22] = t::DEFAULT_FILTER_INTRA_CDF,
        interp_filter: [Cdf<3, 4>; 16] = t::DEFAULT_INTERP_FILTER_CDF,
        motion_mode: [Cdf<3, 4>; 22] = t::DEFAULT_MOTION_MODE_CDF,
        new_mv: [Cdf<2, 2>; 6] = t::DEFAULT_NEW_MV_CDF,
        zero_mv: [Cdf<2, 2>; 2] = t::DEFAULT_ZERO_MV_CDF,
        ref_mv: [Cdf<2, 2>; 6] = t::DEFAULT_REF_MV_CDF,
        compound_mode: [Cdf<8, 8>; 8] = t::DEFAULT_COMPOUND_MODE_CDF,
        drl_mode: [Cdf<2, 2>; 3] = t::DEFAULT_DRL_MODE_CDF,
        is_inter: [Cdf<2, 2>; 4] = t::DEFAULT_IS_INTER_CDF,
        comp_mode: [Cdf<2, 2>; 5] = t::DEFAULT_COMP_MODE_CDF,
        skip_mode: [Cdf<2, 2>; 3] = t::DEFAULT_SKIP_MODE_CDF,
        skip: [Cdf<2, 2>; 3] = t::DEFAULT_SKIP_CDF,
        comp_ref: [[Cdf<2, 2>; 3]; 3] = t::DEFAULT_COMP_REF_CDF,
        comp_bwd_ref: [[Cdf<2, 2>; 2]; 3] = t::DEFAULT_COMP_BWD_REF_CDF,
        single_ref: [[Cdf<2, 2>; 6]; 3] = t::DEFAULT_SINGLE_REF_CDF,
        // The motion vectors' tables: first MvCtx, then (where the standard has
        // it) the component.
        mv_joint: [Cdf<4, 4>; 2] = [t::DEFAULT_MV_JOINT_CDF; 2],
        mv_class: [[Cdf<11, 16>; 2]; 2] = [t::DEFAULT_MV_CLASS_CDF; 2],
        mv_class0_bit: [[Cdf<2, 2>; 2]; 2] = [[t::DEFAULT_MV_CLASS0_BIT_CDF; 2]; 2],
        mv_fr: [[Cdf<4, 4>; 2]; 2] = [t::DEFAULT_MV_FR_CDF; 2],
        mv_class0_fr: [[[Cdf<4, 4>; 2]; 2]; 2] = [t::DEFAULT_MV_CLASS0_FR_CDF; 2],
        mv_class0_hp: [[Cdf<2, 2>; 2]; 2] = [[t::DEFAULT_MV_CLASS0_HP_CDF; 2]; 2],
        mv_sign: [[Cdf<2, 2>; 2]; 2] = [[t::DEFAULT_MV_SIGN_CDF; 2]; 2],
        mv_bit: [[[Cdf<2, 2>; 10]; 2]; 2] = [[t::DEFAULT_MV_BIT_CDF; 2]; 2],
        mv_hp: [[Cdf<2, 2>; 2]; 2] = [[t::DEFAULT_MV_HP_CDF; 2]; 2],
        palette_y_mode: [[Cdf<2, 2>; 3]; 7] = t::DEFAULT_PALETTE_Y_MODE_CDF,
        palette_uv_mode: [Cdf<2, 2>; 2] = t::DEFAULT_PALETTE_UV_MODE_CDF,
        palette_y_size: [Cdf<7, 8>; 7] = t::DEFAULT_PALETTE_Y_SIZE_CDF,
        palette_uv_size: [Cdf<7, 8>; 7] = t::DEFAULT_PALETTE_UV_SIZE_CDF,
        palette_size_2_y_color: [Cdf<2, 2>; 5] = t::DEFAULT_PALETTE_SIZE_2_Y_COLOR_CDF,
        palette_size_3_y_color: [Cdf<3, 4>; 5] = t::DEFAULT_PALETTE_SIZE_3_Y_COLOR_CDF,
        palette_size_4_y_color: [Cdf<4, 4>; 5] = t::DEFAULT_PALETTE_SIZE_4_Y_COLOR_CDF,
        palette_size_5_y_color: [Cdf<5, 8>; 5] = t::DEFAULT_PALETTE_SIZE_5_Y_COLOR_CDF,
        palette_size_6_y_color: [Cdf<6, 8>; 5] = t::DEFAULT_PALETTE_SIZE_6_Y_COLOR_CDF,
        palette_size_7_y_color: [Cdf<7, 8>; 5] = t::DEFAULT_PALETTE_SIZE_7_Y_COLOR_CDF,
        palette_size_8_y_color: [Cdf<8, 8>; 5] = t::DEFAULT_PALETTE_SIZE_8_Y_COLOR_CDF,
        palette_size_2_uv_color: [Cdf<2, 2>; 5] = t::DEFAULT_PALETTE_SIZE_2_UV_COLOR_CDF,
        palette_size_3_uv_color: [Cdf<3, 4>; 5] = t::DEFAULT_PALETTE_SIZE_3_UV_COLOR_CDF,
        palette_size_4_uv_color: [Cdf<4, 4>; 5] = t::DEFAULT_PALETTE_SIZE_4_UV_COLOR_CDF,
        palette_size_5_uv_color: [Cdf<5, 8>; 5] = t::DEFAULT_PALETTE_SIZE_5_UV_COLOR_CDF,
        palette_size_6_uv_color: [Cdf<6, 8>; 5] = t::DEFAULT_PALETTE_SIZE_6_UV_COLOR_CDF,
        palette_size_7_uv_color: [Cdf<7, 8>; 5] = t::DEFAULT_PALETTE_SIZE_7_UV_COLOR_CDF,
        palette_size_8_uv_color: [Cdf<8, 8>; 5] = t::DEFAULT_PALETTE_SIZE_8_UV_COLOR_CDF,
        delta_q: Cdf<4, 4> = t::DEFAULT_DELTA_Q_CDF,
        delta_lf: Cdf<4, 4> = t::DEFAULT_DELTA_LF_CDF,
        delta_lf_multi: [Cdf<4, 4>; 4] = [t::DEFAULT_DELTA_LF_CDF; 4],
        intra_tx_type_set1: [[Cdf<7, 8>; 13]; 2] = t::DEFAULT_INTRA_TX_TYPE_SET1_CDF,
        intra_tx_type_set2: [[Cdf<5, 8>; 13]; 3] = t::DEFAULT_INTRA_TX_TYPE_SET2_CDF,
        inter_tx_type_set1: [Cdf<16, 16>; 2] = t::DEFAULT_INTER_TX_TYPE_SET1_CDF,
        inter_tx_type_set2: Cdf<12, 16> = t::DEFAULT_INTER_TX_TYPE_SET2_CDF,
        inter_tx_type_set3: [Cdf<2, 2>; 4] = t::DEFAULT_INTER_TX_TYPE_SET3_CDF,
        use_obmc: [Cdf<2, 2>; 22] = t::DEFAULT_USE_OBMC_CDF,
        inter_intra: [Cdf<2, 2>; 3] = t::DEFAULT_INTER_INTRA_CDF,
        comp_ref_type: [Cdf<2, 2>; 5] = t::DEFAULT_COMP_REF_TYPE_CDF,
        cfl_sign: Cdf<8, 8> = t::DEFAULT_CFL_SIGN_CDF,
        uni_comp_ref: [[Cdf<2, 2>; 3]; 3] = t::DEFAULT_UNI_COMP_REF_CDF,
        wedge_inter_intra: [Cdf<2, 2>; 22] = t::DEFAULT_WEDGE_INTER_INTRA_CDF,
        comp_group_idx: [Cdf<2, 2>; 6] = t::DEFAULT_COMP_GROUP_IDX_CDF,
        compound_idx: [Cdf<2, 2>; 6] = t::DEFAULT_COMPOUND_IDX_CDF,
        compound_type: [Cdf<2, 2>; 22] = t::DEFAULT_COMPOUND_TYPE_CDF,
        inter_intra_mode: [Cdf<4, 4>; 3] = t::DEFAULT_INTER_INTRA_MODE_CDF,
        wedge_index: [Cdf<16, 16>; 22] = t::DEFAULT_WEDGE_INDEX_CDF,
        cfl_alpha: [Cdf<16, 16>; 6] = t::DEFAULT_CFL_ALPHA_CDF,
        use_wiener: Cdf<2, 2> = t::DEFAULT_USE_WIENER_CDF,
        use_sgrproj: Cdf<2, 2> = t::DEFAULT_USE_SGRPROJ_CDF,
        restoration_type: Cdf<3, 4> = t::DEFAULT_RESTORATION_TYPE_CDF,
    }
    koefficienter {
        txb_skip: [[Cdf<2, 2>; 13]; 5] = DEFAULT_TXB_SKIP_CDF,
        eob_pt_16: [[Cdf<5, 8>; 2]; 2] = DEFAULT_EOB_PT_16_CDF,
        eob_pt_32: [[Cdf<6, 8>; 2]; 2] = DEFAULT_EOB_PT_32_CDF,
        eob_pt_64: [[Cdf<7, 8>; 2]; 2] = DEFAULT_EOB_PT_64_CDF,
        eob_pt_128: [[Cdf<8, 8>; 2]; 2] = DEFAULT_EOB_PT_128_CDF,
        eob_pt_256: [[Cdf<9, 16>; 2]; 2] = DEFAULT_EOB_PT_256_CDF,
        eob_pt_512: [Cdf<10, 16>; 2] = DEFAULT_EOB_PT_512_CDF,
        eob_pt_1024: [Cdf<11, 16>; 2] = DEFAULT_EOB_PT_1024_CDF,
        eob_extra: [[[Cdf<2, 2>; 9]; 2]; 5] = DEFAULT_EOB_EXTRA_CDF,
        dc_sign: [[Cdf<2, 2>; 3]; 2] = DEFAULT_DC_SIGN_CDF,
        coeff_base_eob: [[[Cdf<3, 4>; 4]; 2]; 5] = DEFAULT_COEFF_BASE_EOB_CDF,
        coeff_base: [[[Cdf<4, 4>; 42]; 2]; 5] = DEFAULT_COEFF_BASE_CDF,
        coeff_br: [[[Cdf<4, 4>; 21]; 2]; 5] = DEFAULT_COEFF_BR_CDF,
    }
}

impl Cdfs {
    /// The standard's initial values for the table that starts over in every tile.
    pub fn reset_intra_frame_y_mode(&mut self) {
        self.intra_frame_y_mode = FromSpec::of(&t::DEFAULT_INTRA_FRAME_Y_MODE_CDF);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn utgångsvärdena_väljs_efter_kvantiseringen() {
        assert_eq!(coeff_set(0), 0);
        assert_eq!(coeff_set(20), 0);
        assert_eq!(coeff_set(21), 1);
        assert_eq!(coeff_set(60), 1);
        assert_eq!(coeff_set(61), 2);
        assert_eq!(coeff_set(120), 2);
        assert_eq!(coeff_set(121), 3);
        assert_eq!(coeff_set(255), 3);
        let c = Cdfs::new(200);
        assert_eq!(c.txb_skip[4][12].table(), t::DEFAULT_TXB_SKIP_CDF[3][4][12]);
        assert_eq!(c.mv_bit[1][0][9].table(), t::DEFAULT_MV_BIT_CDF[9]);
        assert_eq!(c.delta_lf_multi[3].table(), t::DEFAULT_DELTA_LF_CDF);
        assert_eq!(c.wedge_index[21].table(), t::DEFAULT_WEDGE_INDEX_CDF[21]);
        assert_eq!(c.eob_pt_1024[1].table(), t::DEFAULT_EOB_PT_1024_CDF[3][1]);
    }

    #[test]
    fn räknarna_nollas_och_inget_annat() {
        use super::super::symbol::SymbolDecoder;
        let mut c = Cdfs::new(100);
        let mut d = SymbolDecoder::new(&[0x35, 0x9c, 0x11, 0xe0, 0x7b, 0x42], false);
        d.symbol(&mut c.skip[1]);
        d.symbol(&mut c.coeff_base[4][1][41]);
        d.symbol(&mut c.mv_class0_fr[1][1][0]);
        d.symbol(&mut c.intra_frame_y_mode[4][4]);
        let read = c.clone();
        c.clear_counters();
        let same = |a: Vec<u16>, b: Vec<u16>| {
            let n = a.len() - 1;
            assert_eq!((a[n], b[n]), (1, 0));
            assert_eq!(a[..n], b[..n]);
        };
        same(read.skip[1].table(), c.skip[1].table());
        same(read.coeff_base[4][1][41].table(), c.coeff_base[4][1][41].table());
        same(read.mv_class0_fr[1][1][0].table(), c.mv_class0_fr[1][1][0].table());
        same(read.intra_frame_y_mode[4][4].table(), c.intra_frame_y_mode[4][4].table());
    }
}
