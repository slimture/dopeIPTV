//! What we use of Vulkan 1.3 and Vulkan Video. Written by `vk.py` from Khronos'
//! vk.xml and video.xml (Apache-2.0 OR MIT). Do not edit by hand.
#![allow(non_snake_case, non_upper_case_globals, non_camel_case_types, dead_code, clippy::all)]
#![cfg_attr(rustfmt, rustfmt_skip)]
use std::ffi::{CStr, c_char, c_void};

/// Everything is numbers and pointers, so zeros are a valid value.
macro_rules! zeroed {
    ($name:ident $(, sType: $kind:literal)?) => {
        impl Default for $name {
            fn default() -> Self {
                // SAFETY: see above.
                #[allow(unused_mut)]
                let mut new: Self = unsafe { std::mem::zeroed() };
                $(new.sType = $kind;)?
                new
            }
        }
    };
}

pub const STD_VIDEO_AV1_LEVEL_6_3: i32 = 19;
pub const STD_VIDEO_AV1_PROFILE_MAIN: i32 = 0;
pub const STD_VIDEO_H264_LEVEL_IDC_6_2: i32 = 18;
pub const STD_VIDEO_H264_PROFILE_IDC_BASELINE: i32 = 66;
pub const STD_VIDEO_H264_PROFILE_IDC_HIGH: i32 = 100;
pub const STD_VIDEO_H264_PROFILE_IDC_MAIN: i32 = 77;
pub const STD_VIDEO_H265_LEVEL_IDC_6_2: i32 = 12;
pub const STD_VIDEO_H265_PROFILE_IDC_MAIN: i32 = 1;
pub const STD_VIDEO_H265_PROFILE_IDC_MAIN_10: i32 = 2;
pub const STD_VIDEO_VP9_FRAME_TYPE_KEY: i32 = 0;
pub const STD_VIDEO_VP9_FRAME_TYPE_NON_KEY: i32 = 1;
pub const STD_VIDEO_VP9_LEVEL_6_2: i32 = 13;
pub const STD_VIDEO_VP9_PROFILE_0: i32 = 0;
pub const STD_VIDEO_VP9_PROFILE_2: i32 = 2;
pub const VK_ACCESS_2_HOST_READ_BIT: u64 = 8192;
pub const VK_ACCESS_2_TRANSFER_READ_BIT: u64 = 2048;
pub const VK_ACCESS_2_TRANSFER_WRITE_BIT: u64 = 4096;
pub const VK_ACCESS_2_VIDEO_DECODE_READ_BIT_KHR: u64 = 34359738368;
pub const VK_ACCESS_2_VIDEO_DECODE_WRITE_BIT_KHR: u64 = 68719476736;
pub const VK_BUFFER_USAGE_TRANSFER_DST_BIT: u32 = 2;
pub const VK_BUFFER_USAGE_TRANSFER_SRC_BIT: u32 = 1;
pub const VK_BUFFER_USAGE_VIDEO_DECODE_SRC_BIT_KHR: u32 = 8192;
pub const VK_COMMAND_BUFFER_LEVEL_PRIMARY: i32 = 0;
pub const VK_COMMAND_BUFFER_USAGE_ONE_TIME_SUBMIT_BIT: u32 = 1;
pub const VK_COMMAND_POOL_CREATE_RESET_COMMAND_BUFFER_BIT: u32 = 2;
pub const VK_DEBUG_UTILS_MESSAGE_SEVERITY_ERROR_BIT_EXT: u32 = 4096;
pub const VK_DEBUG_UTILS_MESSAGE_SEVERITY_WARNING_BIT_EXT: u32 = 256;
pub const VK_DEBUG_UTILS_MESSAGE_TYPE_VALIDATION_BIT_EXT: u32 = 2;
pub const VK_ERROR_DEVICE_LOST: i32 = -4;
pub const VK_ERROR_EXTENSION_NOT_PRESENT: i32 = -7;
pub const VK_ERROR_FORMAT_NOT_SUPPORTED: i32 = -11;
pub const VK_ERROR_IMAGE_USAGE_NOT_SUPPORTED_KHR: i32 = -1000023000;
pub const VK_ERROR_INCOMPATIBLE_DRIVER: i32 = -9;
pub const VK_ERROR_INITIALIZATION_FAILED: i32 = -3;
pub const VK_ERROR_MEMORY_MAP_FAILED: i32 = -5;
pub const VK_ERROR_OUT_OF_DEVICE_MEMORY: i32 = -2;
pub const VK_ERROR_OUT_OF_HOST_MEMORY: i32 = -1;
pub const VK_ERROR_TOO_MANY_OBJECTS: i32 = -10;
pub const VK_ERROR_VIDEO_PROFILE_CODEC_NOT_SUPPORTED_KHR: i32 = -1000023004;
pub const VK_ERROR_VIDEO_PROFILE_FORMAT_NOT_SUPPORTED_KHR: i32 = -1000023003;
pub const VK_ERROR_VIDEO_PROFILE_OPERATION_NOT_SUPPORTED_KHR: i32 = -1000023002;
pub const VK_EXTERNAL_MEMORY_FEATURE_EXPORTABLE_BIT: u32 = 2;
pub const VK_EXTERNAL_MEMORY_FEATURE_IMPORTABLE_BIT: u32 = 4;
pub const VK_EXTERNAL_MEMORY_HANDLE_TYPE_OPAQUE_FD_BIT: u32 = 1;
pub const VK_EXTERNAL_SEMAPHORE_FEATURE_EXPORTABLE_BIT: u32 = 1;
pub const VK_EXTERNAL_SEMAPHORE_FEATURE_IMPORTABLE_BIT: u32 = 2;
pub const VK_EXTERNAL_SEMAPHORE_HANDLE_TYPE_OPAQUE_FD_BIT: u32 = 1;
pub const VK_EXT_DEBUG_UTILS_EXTENSION_NAME: &CStr = c"VK_EXT_debug_utils";
pub const VK_EXT_VALIDATION_FEATURES_EXTENSION_NAME: &CStr = c"VK_EXT_validation_features";
pub const VK_FORMAT_FEATURE_SAMPLED_IMAGE_BIT: u32 = 1;
pub const VK_FORMAT_FEATURE_TRANSFER_DST_BIT: u32 = 32768;
pub const VK_FORMAT_FEATURE_TRANSFER_SRC_BIT: u32 = 16384;
pub const VK_FORMAT_FEATURE_VIDEO_DECODE_DPB_BIT_KHR: u32 = 67108864;
pub const VK_FORMAT_FEATURE_VIDEO_DECODE_OUTPUT_BIT_KHR: u32 = 33554432;
pub const VK_FORMAT_G10X6_B10X6R10X6_2PLANE_420_UNORM_3PACK16: i32 = 1000156013;
pub const VK_FORMAT_G8_B8R8_2PLANE_420_UNORM: i32 = 1000156003;
pub const VK_FORMAT_R16G16_UNORM: i32 = 77;
pub const VK_FORMAT_R16_UNORM: i32 = 70;
pub const VK_FORMAT_R8G8_UNORM: i32 = 16;
pub const VK_FORMAT_R8_UNORM: i32 = 9;
pub const VK_IMAGE_ASPECT_COLOR_BIT: u32 = 1;
pub const VK_IMAGE_ASPECT_PLANE_0_BIT: u32 = 16;
pub const VK_IMAGE_ASPECT_PLANE_1_BIT: u32 = 32;
pub const VK_IMAGE_LAYOUT_GENERAL: i32 = 1;
pub const VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL: i32 = 7;
pub const VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL: i32 = 6;
pub const VK_IMAGE_LAYOUT_UNDEFINED: i32 = 0;
pub const VK_IMAGE_LAYOUT_VIDEO_DECODE_DPB_KHR: i32 = 1000024002;
pub const VK_IMAGE_LAYOUT_VIDEO_DECODE_DST_KHR: i32 = 1000024000;
pub const VK_IMAGE_TILING_OPTIMAL: i32 = 0;
pub const VK_IMAGE_TYPE_2D: i32 = 1;
pub const VK_IMAGE_USAGE_SAMPLED_BIT: u32 = 4;
pub const VK_IMAGE_USAGE_TRANSFER_DST_BIT: u32 = 2;
pub const VK_IMAGE_USAGE_TRANSFER_SRC_BIT: u32 = 1;
pub const VK_IMAGE_USAGE_VIDEO_DECODE_DPB_BIT_KHR: u32 = 4096;
pub const VK_IMAGE_USAGE_VIDEO_DECODE_DST_BIT_KHR: u32 = 1024;
pub const VK_IMAGE_VIEW_TYPE_2D: i32 = 1;
pub const VK_INCOMPLETE: i32 = 5;
pub const VK_KHR_EXTERNAL_MEMORY_FD_EXTENSION_NAME: &CStr = c"VK_KHR_external_memory_fd";
pub const VK_KHR_EXTERNAL_SEMAPHORE_FD_EXTENSION_NAME: &CStr = c"VK_KHR_external_semaphore_fd";
pub const VK_KHR_VIDEO_DECODE_AV1_EXTENSION_NAME: &CStr = c"VK_KHR_video_decode_av1";
pub const VK_KHR_VIDEO_DECODE_H264_EXTENSION_NAME: &CStr = c"VK_KHR_video_decode_h264";
pub const VK_KHR_VIDEO_DECODE_H265_EXTENSION_NAME: &CStr = c"VK_KHR_video_decode_h265";
pub const VK_KHR_VIDEO_DECODE_QUEUE_EXTENSION_NAME: &CStr = c"VK_KHR_video_decode_queue";
pub const VK_KHR_VIDEO_DECODE_VP9_EXTENSION_NAME: &CStr = c"VK_KHR_video_decode_vp9";
pub const VK_KHR_VIDEO_QUEUE_EXTENSION_NAME: &CStr = c"VK_KHR_video_queue";
pub const VK_MEMORY_HEAP_DEVICE_LOCAL_BIT: u32 = 1;
pub const VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT: u32 = 1;
pub const VK_MEMORY_PROPERTY_HOST_CACHED_BIT: u32 = 8;
pub const VK_MEMORY_PROPERTY_HOST_COHERENT_BIT: u32 = 4;
pub const VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT: u32 = 2;
pub const VK_MEMORY_PROPERTY_PROTECTED_BIT: u32 = 32;
pub const VK_NOT_READY: i32 = 1;
pub const VK_PHYSICAL_DEVICE_TYPE_CPU: i32 = 4;
pub const VK_PHYSICAL_DEVICE_TYPE_DISCRETE_GPU: i32 = 2;
pub const VK_PHYSICAL_DEVICE_TYPE_INTEGRATED_GPU: i32 = 1;
pub const VK_PIPELINE_STAGE_2_ALL_COMMANDS_BIT: u64 = 65536;
pub const VK_PIPELINE_STAGE_2_COPY_BIT: u64 = 4294967296;
pub const VK_PIPELINE_STAGE_2_HOST_BIT: u64 = 16384;
pub const VK_PIPELINE_STAGE_2_VIDEO_DECODE_BIT_KHR: u64 = 67108864;
pub const VK_QUERY_RESULT_WITH_STATUS_BIT_KHR: u32 = 16;
pub const VK_QUERY_TYPE_RESULT_STATUS_ONLY_KHR: i32 = 1000023000;
pub const VK_QUEUE_COMPUTE_BIT: u32 = 2;
pub const VK_QUEUE_FAMILY_EXTERNAL: u32 = 4294967294;
pub const VK_QUEUE_FAMILY_IGNORED: u32 = 4294967295;
pub const VK_QUEUE_GRAPHICS_BIT: u32 = 1;
pub const VK_QUEUE_TRANSFER_BIT: u32 = 4;
pub const VK_QUEUE_VIDEO_DECODE_BIT_KHR: u32 = 32;
pub const VK_SAMPLE_COUNT_1_BIT: u32 = 1;
pub const VK_SEMAPHORE_TYPE_TIMELINE: i32 = 1;
pub const VK_SHARING_MODE_CONCURRENT: i32 = 1;
pub const VK_SHARING_MODE_EXCLUSIVE: i32 = 0;
pub const VK_STD_VULKAN_VIDEO_CODEC_AV1_DECODE_EXTENSION_NAME: &CStr = c"VK_STD_vulkan_video_codec_av1_decode";
pub const VK_STD_VULKAN_VIDEO_CODEC_H264_DECODE_EXTENSION_NAME: &CStr = c"VK_STD_vulkan_video_codec_h264_decode";
pub const VK_STD_VULKAN_VIDEO_CODEC_H265_DECODE_EXTENSION_NAME: &CStr = c"VK_STD_vulkan_video_codec_h265_decode";
pub const VK_STD_VULKAN_VIDEO_CODEC_VP9_DECODE_EXTENSION_NAME: &CStr = c"VK_STD_vulkan_video_codec_vp9_decode";
pub const VK_SUCCESS: i32 = 0;
pub const VK_TIMEOUT: i32 = 2;
pub const VK_VALIDATION_FEATURE_ENABLE_SYNCHRONIZATION_VALIDATION_EXT: i32 = 4;
pub const VK_VIDEO_CAPABILITY_SEPARATE_REFERENCE_IMAGES_BIT_KHR: u32 = 2;
pub const VK_VIDEO_CHROMA_SUBSAMPLING_420_BIT_KHR: u32 = 2;
pub const VK_VIDEO_CODEC_OPERATION_DECODE_AV1_BIT_KHR: u32 = 4;
pub const VK_VIDEO_CODEC_OPERATION_DECODE_H264_BIT_KHR: u32 = 1;
pub const VK_VIDEO_CODEC_OPERATION_DECODE_H265_BIT_KHR: u32 = 2;
pub const VK_VIDEO_CODEC_OPERATION_DECODE_VP9_BIT_KHR: u32 = 8;
pub const VK_VIDEO_CODING_CONTROL_RESET_BIT_KHR: u32 = 1;
pub const VK_VIDEO_COMPONENT_BIT_DEPTH_10_BIT_KHR: u32 = 4;
pub const VK_VIDEO_COMPONENT_BIT_DEPTH_8_BIT_KHR: u32 = 1;
pub const VK_VIDEO_DECODE_CAPABILITY_DPB_AND_OUTPUT_COINCIDE_BIT_KHR: u32 = 1;
pub const VK_VIDEO_DECODE_CAPABILITY_DPB_AND_OUTPUT_DISTINCT_BIT_KHR: u32 = 2;
pub const VK_VIDEO_DECODE_H264_PICTURE_LAYOUT_INTERLACED_INTERLEAVED_LINES_BIT_KHR: u32 = 1;
pub const VK_VIDEO_DECODE_H264_PICTURE_LAYOUT_PROGRESSIVE_KHR: i32 = 0;
pub const VK_WHOLE_SIZE: u64 = 18446744073709551615;

#[repr(C)]
#[derive(Clone, Copy)]
pub struct StdVideoAV1CDEF {
    pub cdef_damping_minus_3: u8,
    pub cdef_bits: u8,
    pub cdef_y_pri_strength: [u8; 8],
    pub cdef_y_sec_strength: [u8; 8],
    pub cdef_uv_pri_strength: [u8; 8],
    pub cdef_uv_sec_strength: [u8; 8],
}
zeroed!(StdVideoAV1CDEF);

#[repr(C)]
#[derive(Clone, Copy, PartialEq, Eq, Default)]
pub struct StdVideoAV1ColorConfigFlags(pub u32);
impl StdVideoAV1ColorConfigFlags {
    pub const mono_chrome: u32 = 0x1;
    pub const color_range: u32 = 0x2;
    pub const separate_uv_delta_q: u32 = 0x4;
    pub const color_description_present_flag: u32 = 0x8;
    pub const reserved: u32 = 0xfffffff0;
}

pub type StdVideoAV1ColorPrimaries = i32;

pub type StdVideoAV1TransferCharacteristics = i32;

pub type StdVideoAV1MatrixCoefficients = i32;

pub type StdVideoAV1ChromaSamplePosition = i32;

#[repr(C)]
#[derive(Clone, Copy)]
pub struct StdVideoAV1ColorConfig {
    pub flags: StdVideoAV1ColorConfigFlags,
    pub BitDepth: u8,
    pub subsampling_x: u8,
    pub subsampling_y: u8,
    pub reserved1: u8,
    pub color_primaries: StdVideoAV1ColorPrimaries,
    pub transfer_characteristics: StdVideoAV1TransferCharacteristics,
    pub matrix_coefficients: StdVideoAV1MatrixCoefficients,
    pub chroma_sample_position: StdVideoAV1ChromaSamplePosition,
}
zeroed!(StdVideoAV1ColorConfig);

#[repr(C)]
#[derive(Clone, Copy, PartialEq, Eq, Default)]
pub struct StdVideoAV1FilmGrainFlags(pub u32);
impl StdVideoAV1FilmGrainFlags {
    pub const chroma_scaling_from_luma: u32 = 0x1;
    pub const overlap_flag: u32 = 0x2;
    pub const clip_to_restricted_range: u32 = 0x4;
    pub const update_grain: u32 = 0x8;
    pub const reserved: u32 = 0xfffffff0;
}

#[repr(C)]
#[derive(Clone, Copy)]
pub struct StdVideoAV1FilmGrain {
    pub flags: StdVideoAV1FilmGrainFlags,
    pub grain_scaling_minus_8: u8,
    pub ar_coeff_lag: u8,
    pub ar_coeff_shift_minus_6: u8,
    pub grain_scale_shift: u8,
    pub grain_seed: u16,
    pub film_grain_params_ref_idx: u8,
    pub num_y_points: u8,
    pub point_y_value: [u8; 14],
    pub point_y_scaling: [u8; 14],
    pub num_cb_points: u8,
    pub point_cb_value: [u8; 10],
    pub point_cb_scaling: [u8; 10],
    pub num_cr_points: u8,
    pub point_cr_value: [u8; 10],
    pub point_cr_scaling: [u8; 10],
    pub ar_coeffs_y_plus_128: [i8; 24],
    pub ar_coeffs_cb_plus_128: [i8; 25],
    pub ar_coeffs_cr_plus_128: [i8; 25],
    pub cb_mult: u8,
    pub cb_luma_mult: u8,
    pub cb_offset: u16,
    pub cr_mult: u8,
    pub cr_luma_mult: u8,
    pub cr_offset: u16,
}
zeroed!(StdVideoAV1FilmGrain);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct StdVideoAV1GlobalMotion {
    pub GmType: [u8; 8],
    pub gm_params: [[i32; 6]; 8],
}
zeroed!(StdVideoAV1GlobalMotion);

#[repr(C)]
#[derive(Clone, Copy, PartialEq, Eq, Default)]
pub struct StdVideoAV1LoopFilterFlags(pub u32);
impl StdVideoAV1LoopFilterFlags {
    pub const loop_filter_delta_enabled: u32 = 0x1;
    pub const loop_filter_delta_update: u32 = 0x2;
    pub const reserved: u32 = 0xfffffffc;
}

#[repr(C)]
#[derive(Clone, Copy)]
pub struct StdVideoAV1LoopFilter {
    pub flags: StdVideoAV1LoopFilterFlags,
    pub loop_filter_level: [u8; 4],
    pub loop_filter_sharpness: u8,
    pub update_ref_delta: u8,
    pub loop_filter_ref_deltas: [i8; 8],
    pub update_mode_delta: u8,
    pub loop_filter_mode_deltas: [i8; 2],
}
zeroed!(StdVideoAV1LoopFilter);

pub type StdVideoAV1FrameRestorationType = i32;

#[repr(C)]
#[derive(Clone, Copy)]
pub struct StdVideoAV1LoopRestoration {
    pub FrameRestorationType: [StdVideoAV1FrameRestorationType; 3],
    pub LoopRestorationSize: [u16; 3],
}
zeroed!(StdVideoAV1LoopRestoration);

pub type StdVideoAV1Profile = i32;

#[repr(C)]
#[derive(Clone, Copy, PartialEq, Eq, Default)]
pub struct StdVideoAV1QuantizationFlags(pub u32);
impl StdVideoAV1QuantizationFlags {
    pub const using_qmatrix: u32 = 0x1;
    pub const diff_uv_delta: u32 = 0x2;
    pub const reserved: u32 = 0xfffffffc;
}

#[repr(C)]
#[derive(Clone, Copy)]
pub struct StdVideoAV1Quantization {
    pub flags: StdVideoAV1QuantizationFlags,
    pub base_q_idx: u8,
    pub DeltaQYDc: i8,
    pub DeltaQUDc: i8,
    pub DeltaQUAc: i8,
    pub DeltaQVDc: i8,
    pub DeltaQVAc: i8,
    pub qm_y: u8,
    pub qm_u: u8,
    pub qm_v: u8,
}
zeroed!(StdVideoAV1Quantization);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct StdVideoAV1Segmentation {
    pub FeatureEnabled: [u8; 8],
    pub FeatureData: [[i16; 8]; 8],
}
zeroed!(StdVideoAV1Segmentation);

#[repr(C)]
#[derive(Clone, Copy, PartialEq, Eq, Default)]
pub struct StdVideoAV1SequenceHeaderFlags(pub u32);
impl StdVideoAV1SequenceHeaderFlags {
    pub const still_picture: u32 = 0x1;
    pub const reduced_still_picture_header: u32 = 0x2;
    pub const use_128x128_superblock: u32 = 0x4;
    pub const enable_filter_intra: u32 = 0x8;
    pub const enable_intra_edge_filter: u32 = 0x10;
    pub const enable_interintra_compound: u32 = 0x20;
    pub const enable_masked_compound: u32 = 0x40;
    pub const enable_warped_motion: u32 = 0x80;
    pub const enable_dual_filter: u32 = 0x100;
    pub const enable_order_hint: u32 = 0x200;
    pub const enable_jnt_comp: u32 = 0x400;
    pub const enable_ref_frame_mvs: u32 = 0x800;
    pub const frame_id_numbers_present_flag: u32 = 0x1000;
    pub const enable_superres: u32 = 0x2000;
    pub const enable_cdef: u32 = 0x4000;
    pub const enable_restoration: u32 = 0x8000;
    pub const film_grain_params_present: u32 = 0x10000;
    pub const timing_info_present_flag: u32 = 0x20000;
    pub const initial_display_delay_present_flag: u32 = 0x40000;
    pub const reserved: u32 = 0xfff80000;
}

#[repr(C)]
#[derive(Clone, Copy, PartialEq, Eq, Default)]
pub struct StdVideoAV1TimingInfoFlags(pub u32);
impl StdVideoAV1TimingInfoFlags {
    pub const equal_picture_interval: u32 = 0x1;
    pub const reserved: u32 = 0xfffffffe;
}

#[repr(C)]
#[derive(Clone, Copy)]
pub struct StdVideoAV1TimingInfo {
    pub flags: StdVideoAV1TimingInfoFlags,
    pub num_units_in_display_tick: u32,
    pub time_scale: u32,
    pub num_ticks_per_picture_minus_1: u32,
}
zeroed!(StdVideoAV1TimingInfo);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct StdVideoAV1SequenceHeader {
    pub flags: StdVideoAV1SequenceHeaderFlags,
    pub seq_profile: StdVideoAV1Profile,
    pub frame_width_bits_minus_1: u8,
    pub frame_height_bits_minus_1: u8,
    pub max_frame_width_minus_1: u16,
    pub max_frame_height_minus_1: u16,
    pub delta_frame_id_length_minus_2: u8,
    pub additional_frame_id_length_minus_1: u8,
    pub order_hint_bits_minus_1: u8,
    pub seq_force_integer_mv: u8,
    pub seq_force_screen_content_tools: u8,
    pub reserved1: [u8; 5],
    pub pColorConfig: *const StdVideoAV1ColorConfig,
    pub pTimingInfo: *const StdVideoAV1TimingInfo,
}
zeroed!(StdVideoAV1SequenceHeader);

#[repr(C)]
#[derive(Clone, Copy, PartialEq, Eq, Default)]
pub struct StdVideoAV1TileInfoFlags(pub u32);
impl StdVideoAV1TileInfoFlags {
    pub const uniform_tile_spacing_flag: u32 = 0x1;
    pub const reserved: u32 = 0xfffffffe;
}

#[repr(C)]
#[derive(Clone, Copy)]
pub struct StdVideoAV1TileInfo {
    pub flags: StdVideoAV1TileInfoFlags,
    pub TileCols: u8,
    pub TileRows: u8,
    pub context_update_tile_id: u16,
    pub tile_size_bytes_minus_1: u8,
    pub reserved1: [u8; 7],
    pub pMiColStarts: *const u16,
    pub pMiRowStarts: *const u16,
    pub pWidthInSbsMinus1: *const u16,
    pub pHeightInSbsMinus1: *const u16,
}
zeroed!(StdVideoAV1TileInfo);

#[repr(C)]
#[derive(Clone, Copy, PartialEq, Eq, Default)]
pub struct StdVideoDecodeAV1PictureInfoFlags(pub u32);
impl StdVideoDecodeAV1PictureInfoFlags {
    pub const error_resilient_mode: u32 = 0x1;
    pub const disable_cdf_update: u32 = 0x2;
    pub const use_superres: u32 = 0x4;
    pub const render_and_frame_size_different: u32 = 0x8;
    pub const allow_screen_content_tools: u32 = 0x10;
    pub const is_filter_switchable: u32 = 0x20;
    pub const force_integer_mv: u32 = 0x40;
    pub const frame_size_override_flag: u32 = 0x80;
    pub const buffer_removal_time_present_flag: u32 = 0x100;
    pub const allow_intrabc: u32 = 0x200;
    pub const frame_refs_short_signaling: u32 = 0x400;
    pub const allow_high_precision_mv: u32 = 0x800;
    pub const is_motion_mode_switchable: u32 = 0x1000;
    pub const use_ref_frame_mvs: u32 = 0x2000;
    pub const disable_frame_end_update_cdf: u32 = 0x4000;
    pub const allow_warped_motion: u32 = 0x8000;
    pub const reduced_tx_set: u32 = 0x10000;
    pub const reference_select: u32 = 0x20000;
    pub const skip_mode_present: u32 = 0x40000;
    pub const delta_q_present: u32 = 0x80000;
    pub const delta_lf_present: u32 = 0x100000;
    pub const delta_lf_multi: u32 = 0x200000;
    pub const segmentation_enabled: u32 = 0x400000;
    pub const segmentation_update_map: u32 = 0x800000;
    pub const segmentation_temporal_update: u32 = 0x1000000;
    pub const segmentation_update_data: u32 = 0x2000000;
    pub const UsesLr: u32 = 0x4000000;
    pub const usesChromaLr: u32 = 0x8000000;
    pub const apply_grain: u32 = 0x10000000;
    pub const reserved: u32 = 0xe0000000;
}

pub type StdVideoAV1FrameType = i32;

pub type StdVideoAV1InterpolationFilter = i32;

pub type StdVideoAV1TxMode = i32;

#[repr(C)]
#[derive(Clone, Copy)]
pub struct StdVideoDecodeAV1PictureInfo {
    pub flags: StdVideoDecodeAV1PictureInfoFlags,
    pub frame_type: StdVideoAV1FrameType,
    pub current_frame_id: u32,
    pub OrderHint: u8,
    pub primary_ref_frame: u8,
    pub refresh_frame_flags: u8,
    pub reserved1: u8,
    pub interpolation_filter: StdVideoAV1InterpolationFilter,
    pub TxMode: StdVideoAV1TxMode,
    pub delta_q_res: u8,
    pub delta_lf_res: u8,
    pub SkipModeFrame: [u8; 2],
    pub coded_denom: u8,
    pub reserved2: [u8; 3],
    pub OrderHints: [u8; 8],
    pub expectedFrameId: [u32; 8],
    pub pTileInfo: *const StdVideoAV1TileInfo,
    pub pQuantization: *const StdVideoAV1Quantization,
    pub pSegmentation: *const StdVideoAV1Segmentation,
    pub pLoopFilter: *const StdVideoAV1LoopFilter,
    pub pCDEF: *const StdVideoAV1CDEF,
    pub pLoopRestoration: *const StdVideoAV1LoopRestoration,
    pub pGlobalMotion: *const StdVideoAV1GlobalMotion,
    pub pFilmGrain: *const StdVideoAV1FilmGrain,
}
zeroed!(StdVideoDecodeAV1PictureInfo);

#[repr(C)]
#[derive(Clone, Copy, PartialEq, Eq, Default)]
pub struct StdVideoDecodeAV1ReferenceInfoFlags(pub u32);
impl StdVideoDecodeAV1ReferenceInfoFlags {
    pub const disable_frame_end_update_cdf: u32 = 0x1;
    pub const segmentation_enabled: u32 = 0x2;
    pub const reserved: u32 = 0xfffffffc;
}

#[repr(C)]
#[derive(Clone, Copy)]
pub struct StdVideoDecodeAV1ReferenceInfo {
    pub flags: StdVideoDecodeAV1ReferenceInfoFlags,
    pub frame_type: u8,
    pub RefFrameSignBias: u8,
    pub OrderHint: u8,
    pub SavedOrderHints: [u8; 8],
}
zeroed!(StdVideoDecodeAV1ReferenceInfo);

#[repr(C)]
#[derive(Clone, Copy, PartialEq, Eq, Default)]
pub struct StdVideoDecodeH264PictureInfoFlags(pub u32);
impl StdVideoDecodeH264PictureInfoFlags {
    pub const field_pic_flag: u32 = 0x1;
    pub const is_intra: u32 = 0x2;
    pub const IdrPicFlag: u32 = 0x4;
    pub const bottom_field_flag: u32 = 0x8;
    pub const is_reference: u32 = 0x10;
    pub const complementary_field_pair: u32 = 0x20;
}

#[repr(C)]
#[derive(Clone, Copy)]
pub struct StdVideoDecodeH264PictureInfo {
    pub flags: StdVideoDecodeH264PictureInfoFlags,
    pub seq_parameter_set_id: u8,
    pub pic_parameter_set_id: u8,
    pub reserved1: u8,
    pub reserved2: u8,
    pub frame_num: u16,
    pub idr_pic_id: u16,
    pub PicOrderCnt: [i32; 2],
}
zeroed!(StdVideoDecodeH264PictureInfo);

#[repr(C)]
#[derive(Clone, Copy, PartialEq, Eq, Default)]
pub struct StdVideoDecodeH264ReferenceInfoFlags(pub u32);
impl StdVideoDecodeH264ReferenceInfoFlags {
    pub const top_field_flag: u32 = 0x1;
    pub const bottom_field_flag: u32 = 0x2;
    pub const used_for_long_term_reference: u32 = 0x4;
    pub const is_non_existing: u32 = 0x8;
}

#[repr(C)]
#[derive(Clone, Copy)]
pub struct StdVideoDecodeH264ReferenceInfo {
    pub flags: StdVideoDecodeH264ReferenceInfoFlags,
    pub FrameNum: u16,
    pub reserved: u16,
    pub PicOrderCnt: [i32; 2],
}
zeroed!(StdVideoDecodeH264ReferenceInfo);

#[repr(C)]
#[derive(Clone, Copy, PartialEq, Eq, Default)]
pub struct StdVideoDecodeH265PictureInfoFlags(pub u32);
impl StdVideoDecodeH265PictureInfoFlags {
    pub const IrapPicFlag: u32 = 0x1;
    pub const IdrPicFlag: u32 = 0x2;
    pub const IsReference: u32 = 0x4;
    pub const short_term_ref_pic_set_sps_flag: u32 = 0x8;
}

#[repr(C)]
#[derive(Clone, Copy)]
pub struct StdVideoDecodeH265PictureInfo {
    pub flags: StdVideoDecodeH265PictureInfoFlags,
    pub sps_video_parameter_set_id: u8,
    pub pps_seq_parameter_set_id: u8,
    pub pps_pic_parameter_set_id: u8,
    pub NumDeltaPocsOfRefRpsIdx: u8,
    pub PicOrderCntVal: i32,
    pub NumBitsForSTRefPicSetInSlice: u16,
    pub reserved: u16,
    pub RefPicSetStCurrBefore: [u8; 8],
    pub RefPicSetStCurrAfter: [u8; 8],
    pub RefPicSetLtCurr: [u8; 8],
}
zeroed!(StdVideoDecodeH265PictureInfo);

#[repr(C)]
#[derive(Clone, Copy, PartialEq, Eq, Default)]
pub struct StdVideoDecodeH265ReferenceInfoFlags(pub u32);
impl StdVideoDecodeH265ReferenceInfoFlags {
    pub const used_for_long_term_reference: u32 = 0x1;
    pub const unused_for_reference: u32 = 0x2;
}

#[repr(C)]
#[derive(Clone, Copy)]
pub struct StdVideoDecodeH265ReferenceInfo {
    pub flags: StdVideoDecodeH265ReferenceInfoFlags,
    pub PicOrderCntVal: i32,
}
zeroed!(StdVideoDecodeH265ReferenceInfo);

#[repr(C)]
#[derive(Clone, Copy, PartialEq, Eq, Default)]
pub struct StdVideoDecodeVP9PictureInfoFlags(pub u32);
impl StdVideoDecodeVP9PictureInfoFlags {
    pub const error_resilient_mode: u32 = 0x1;
    pub const intra_only: u32 = 0x2;
    pub const allow_high_precision_mv: u32 = 0x4;
    pub const refresh_frame_context: u32 = 0x8;
    pub const frame_parallel_decoding_mode: u32 = 0x10;
    pub const segmentation_enabled: u32 = 0x20;
    pub const show_frame: u32 = 0x40;
    pub const UsePrevFrameMvs: u32 = 0x80;
    pub const reserved: u32 = 0xffffff00;
}

pub type StdVideoVP9Profile = i32;

pub type StdVideoVP9FrameType = i32;

pub type StdVideoVP9InterpolationFilter = i32;

#[repr(C)]
#[derive(Clone, Copy, PartialEq, Eq, Default)]
pub struct StdVideoVP9ColorConfigFlags(pub u32);
impl StdVideoVP9ColorConfigFlags {
    pub const color_range: u32 = 0x1;
    pub const reserved: u32 = 0xfffffffe;
}

pub type StdVideoVP9ColorSpace = i32;

#[repr(C)]
#[derive(Clone, Copy)]
pub struct StdVideoVP9ColorConfig {
    pub flags: StdVideoVP9ColorConfigFlags,
    pub BitDepth: u8,
    pub subsampling_x: u8,
    pub subsampling_y: u8,
    pub reserved1: u8,
    pub color_space: StdVideoVP9ColorSpace,
}
zeroed!(StdVideoVP9ColorConfig);

#[repr(C)]
#[derive(Clone, Copy, PartialEq, Eq, Default)]
pub struct StdVideoVP9LoopFilterFlags(pub u32);
impl StdVideoVP9LoopFilterFlags {
    pub const loop_filter_delta_enabled: u32 = 0x1;
    pub const loop_filter_delta_update: u32 = 0x2;
    pub const reserved: u32 = 0xfffffffc;
}

#[repr(C)]
#[derive(Clone, Copy)]
pub struct StdVideoVP9LoopFilter {
    pub flags: StdVideoVP9LoopFilterFlags,
    pub loop_filter_level: u8,
    pub loop_filter_sharpness: u8,
    pub update_ref_delta: u8,
    pub loop_filter_ref_deltas: [i8; 4],
    pub update_mode_delta: u8,
    pub loop_filter_mode_deltas: [i8; 2],
}
zeroed!(StdVideoVP9LoopFilter);

#[repr(C)]
#[derive(Clone, Copy, PartialEq, Eq, Default)]
pub struct StdVideoVP9SegmentationFlags(pub u32);
impl StdVideoVP9SegmentationFlags {
    pub const segmentation_update_map: u32 = 0x1;
    pub const segmentation_temporal_update: u32 = 0x2;
    pub const segmentation_update_data: u32 = 0x4;
    pub const segmentation_abs_or_delta_update: u32 = 0x8;
    pub const reserved: u32 = 0xfffffff0;
}

#[repr(C)]
#[derive(Clone, Copy)]
pub struct StdVideoVP9Segmentation {
    pub flags: StdVideoVP9SegmentationFlags,
    pub segmentation_tree_probs: [u8; 7],
    pub segmentation_pred_prob: [u8; 3],
    pub FeatureEnabled: [u8; 8],
    pub FeatureData: [[i16; 4]; 8],
}
zeroed!(StdVideoVP9Segmentation);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct StdVideoDecodeVP9PictureInfo {
    pub flags: StdVideoDecodeVP9PictureInfoFlags,
    pub profile: StdVideoVP9Profile,
    pub frame_type: StdVideoVP9FrameType,
    pub frame_context_idx: u8,
    pub reset_frame_context: u8,
    pub refresh_frame_flags: u8,
    pub ref_frame_sign_bias_mask: u8,
    pub interpolation_filter: StdVideoVP9InterpolationFilter,
    pub base_q_idx: u8,
    pub delta_q_y_dc: i8,
    pub delta_q_uv_dc: i8,
    pub delta_q_uv_ac: i8,
    pub tile_cols_log2: u8,
    pub tile_rows_log2: u8,
    pub reserved1: [u16; 3],
    pub pColorConfig: *const StdVideoVP9ColorConfig,
    pub pLoopFilter: *const StdVideoVP9LoopFilter,
    pub pSegmentation: *const StdVideoVP9Segmentation,
}
zeroed!(StdVideoDecodeVP9PictureInfo);

pub type StdVideoH264LevelIdc = i32;

#[repr(C)]
#[derive(Clone, Copy, PartialEq, Eq, Default)]
pub struct StdVideoH264PpsFlags(pub u32);
impl StdVideoH264PpsFlags {
    pub const transform_8x8_mode_flag: u32 = 0x1;
    pub const redundant_pic_cnt_present_flag: u32 = 0x2;
    pub const constrained_intra_pred_flag: u32 = 0x4;
    pub const deblocking_filter_control_present_flag: u32 = 0x8;
    pub const weighted_pred_flag: u32 = 0x10;
    pub const bottom_field_pic_order_in_frame_present_flag: u32 = 0x20;
    pub const entropy_coding_mode_flag: u32 = 0x40;
    pub const pic_scaling_matrix_present_flag: u32 = 0x80;
}

pub type StdVideoH264WeightedBipredIdc = i32;

#[repr(C)]
#[derive(Clone, Copy)]
pub struct StdVideoH264ScalingLists {
    pub scaling_list_present_mask: u16,
    pub use_default_scaling_matrix_mask: u16,
    pub ScalingList4x4: [[u8; 16]; 6],
    pub ScalingList8x8: [[u8; 64]; 6],
}
zeroed!(StdVideoH264ScalingLists);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct StdVideoH264PictureParameterSet {
    pub flags: StdVideoH264PpsFlags,
    pub seq_parameter_set_id: u8,
    pub pic_parameter_set_id: u8,
    pub num_ref_idx_l0_default_active_minus1: u8,
    pub num_ref_idx_l1_default_active_minus1: u8,
    pub weighted_bipred_idc: StdVideoH264WeightedBipredIdc,
    pub pic_init_qp_minus26: i8,
    pub pic_init_qs_minus26: i8,
    pub chroma_qp_index_offset: i8,
    pub second_chroma_qp_index_offset: i8,
    pub pScalingLists: *const StdVideoH264ScalingLists,
}
zeroed!(StdVideoH264PictureParameterSet);

pub type StdVideoH264ProfileIdc = i32;

#[repr(C)]
#[derive(Clone, Copy, PartialEq, Eq, Default)]
pub struct StdVideoH264SpsFlags(pub u32);
impl StdVideoH264SpsFlags {
    pub const constraint_set0_flag: u32 = 0x1;
    pub const constraint_set1_flag: u32 = 0x2;
    pub const constraint_set2_flag: u32 = 0x4;
    pub const constraint_set3_flag: u32 = 0x8;
    pub const constraint_set4_flag: u32 = 0x10;
    pub const constraint_set5_flag: u32 = 0x20;
    pub const direct_8x8_inference_flag: u32 = 0x40;
    pub const mb_adaptive_frame_field_flag: u32 = 0x80;
    pub const frame_mbs_only_flag: u32 = 0x100;
    pub const delta_pic_order_always_zero_flag: u32 = 0x200;
    pub const separate_colour_plane_flag: u32 = 0x400;
    pub const gaps_in_frame_num_value_allowed_flag: u32 = 0x800;
    pub const qpprime_y_zero_transform_bypass_flag: u32 = 0x1000;
    pub const frame_cropping_flag: u32 = 0x2000;
    pub const seq_scaling_matrix_present_flag: u32 = 0x4000;
    pub const vui_parameters_present_flag: u32 = 0x8000;
}

pub type StdVideoH264ChromaFormatIdc = i32;

pub type StdVideoH264PocType = i32;

#[repr(C)]
#[derive(Clone, Copy, PartialEq, Eq, Default)]
pub struct StdVideoH264SpsVuiFlags(pub u32);
impl StdVideoH264SpsVuiFlags {
    pub const aspect_ratio_info_present_flag: u32 = 0x1;
    pub const overscan_info_present_flag: u32 = 0x2;
    pub const overscan_appropriate_flag: u32 = 0x4;
    pub const video_signal_type_present_flag: u32 = 0x8;
    pub const video_full_range_flag: u32 = 0x10;
    pub const color_description_present_flag: u32 = 0x20;
    pub const chroma_loc_info_present_flag: u32 = 0x40;
    pub const timing_info_present_flag: u32 = 0x80;
    pub const fixed_frame_rate_flag: u32 = 0x100;
    pub const bitstream_restriction_flag: u32 = 0x200;
    pub const nal_hrd_parameters_present_flag: u32 = 0x400;
    pub const vcl_hrd_parameters_present_flag: u32 = 0x800;
}

pub type StdVideoH264AspectRatioIdc = i32;

#[repr(C)]
#[derive(Clone, Copy)]
pub struct StdVideoH264HrdParameters {
    pub cpb_cnt_minus1: u8,
    pub bit_rate_scale: u8,
    pub cpb_size_scale: u8,
    pub reserved1: u8,
    pub bit_rate_value_minus1: [u32; 32],
    pub cpb_size_value_minus1: [u32; 32],
    pub cbr_flag: [u8; 32],
    pub initial_cpb_removal_delay_length_minus1: u32,
    pub cpb_removal_delay_length_minus1: u32,
    pub dpb_output_delay_length_minus1: u32,
    pub time_offset_length: u32,
}
zeroed!(StdVideoH264HrdParameters);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct StdVideoH264SequenceParameterSetVui {
    pub flags: StdVideoH264SpsVuiFlags,
    pub aspect_ratio_idc: StdVideoH264AspectRatioIdc,
    pub sar_width: u16,
    pub sar_height: u16,
    pub video_format: u8,
    pub colour_primaries: u8,
    pub transfer_characteristics: u8,
    pub matrix_coefficients: u8,
    pub num_units_in_tick: u32,
    pub time_scale: u32,
    pub max_num_reorder_frames: u8,
    pub max_dec_frame_buffering: u8,
    pub chroma_sample_loc_type_top_field: u8,
    pub chroma_sample_loc_type_bottom_field: u8,
    pub reserved1: u32,
    pub pHrdParameters: *const StdVideoH264HrdParameters,
}
zeroed!(StdVideoH264SequenceParameterSetVui);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct StdVideoH264SequenceParameterSet {
    pub flags: StdVideoH264SpsFlags,
    pub profile_idc: StdVideoH264ProfileIdc,
    pub level_idc: StdVideoH264LevelIdc,
    pub chroma_format_idc: StdVideoH264ChromaFormatIdc,
    pub seq_parameter_set_id: u8,
    pub bit_depth_luma_minus8: u8,
    pub bit_depth_chroma_minus8: u8,
    pub log2_max_frame_num_minus4: u8,
    pub pic_order_cnt_type: StdVideoH264PocType,
    pub offset_for_non_ref_pic: i32,
    pub offset_for_top_to_bottom_field: i32,
    pub log2_max_pic_order_cnt_lsb_minus4: u8,
    pub num_ref_frames_in_pic_order_cnt_cycle: u8,
    pub max_num_ref_frames: u8,
    pub reserved1: u8,
    pub pic_width_in_mbs_minus1: u32,
    pub pic_height_in_map_units_minus1: u32,
    pub frame_crop_left_offset: u32,
    pub frame_crop_right_offset: u32,
    pub frame_crop_top_offset: u32,
    pub frame_crop_bottom_offset: u32,
    pub reserved2: u32,
    pub pOffsetForRefFrame: *const i32,
    pub pScalingLists: *const StdVideoH264ScalingLists,
    pub pSequenceParameterSetVui: *const StdVideoH264SequenceParameterSetVui,
}
zeroed!(StdVideoH264SequenceParameterSet);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct StdVideoH265DecPicBufMgr {
    pub max_latency_increase_plus1: [u32; 7],
    pub max_dec_pic_buffering_minus1: [u8; 7],
    pub max_num_reorder_pics: [u8; 7],
}
zeroed!(StdVideoH265DecPicBufMgr);

pub type StdVideoH265LevelIdc = i32;

#[repr(C)]
#[derive(Clone, Copy)]
pub struct StdVideoH265LongTermRefPicsSps {
    pub used_by_curr_pic_lt_sps_flag: u32,
    pub lt_ref_pic_poc_lsb_sps: [u32; 32],
}
zeroed!(StdVideoH265LongTermRefPicsSps);

#[repr(C)]
#[derive(Clone, Copy, PartialEq, Eq, Default)]
pub struct StdVideoH265PpsFlags(pub u32);
impl StdVideoH265PpsFlags {
    pub const dependent_slice_segments_enabled_flag: u32 = 0x1;
    pub const output_flag_present_flag: u32 = 0x2;
    pub const sign_data_hiding_enabled_flag: u32 = 0x4;
    pub const cabac_init_present_flag: u32 = 0x8;
    pub const constrained_intra_pred_flag: u32 = 0x10;
    pub const transform_skip_enabled_flag: u32 = 0x20;
    pub const cu_qp_delta_enabled_flag: u32 = 0x40;
    pub const pps_slice_chroma_qp_offsets_present_flag: u32 = 0x80;
    pub const weighted_pred_flag: u32 = 0x100;
    pub const weighted_bipred_flag: u32 = 0x200;
    pub const transquant_bypass_enabled_flag: u32 = 0x400;
    pub const tiles_enabled_flag: u32 = 0x800;
    pub const entropy_coding_sync_enabled_flag: u32 = 0x1000;
    pub const uniform_spacing_flag: u32 = 0x2000;
    pub const loop_filter_across_tiles_enabled_flag: u32 = 0x4000;
    pub const pps_loop_filter_across_slices_enabled_flag: u32 = 0x8000;
    pub const deblocking_filter_control_present_flag: u32 = 0x10000;
    pub const deblocking_filter_override_enabled_flag: u32 = 0x20000;
    pub const pps_deblocking_filter_disabled_flag: u32 = 0x40000;
    pub const pps_scaling_list_data_present_flag: u32 = 0x80000;
    pub const lists_modification_present_flag: u32 = 0x100000;
    pub const slice_segment_header_extension_present_flag: u32 = 0x200000;
    pub const pps_extension_present_flag: u32 = 0x400000;
    pub const cross_component_prediction_enabled_flag: u32 = 0x800000;
    pub const chroma_qp_offset_list_enabled_flag: u32 = 0x1000000;
    pub const pps_curr_pic_ref_enabled_flag: u32 = 0x2000000;
    pub const residual_adaptive_colour_transform_enabled_flag: u32 = 0x4000000;
    pub const pps_slice_act_qp_offsets_present_flag: u32 = 0x8000000;
    pub const pps_palette_predictor_initializers_present_flag: u32 = 0x10000000;
    pub const monochrome_palette_flag: u32 = 0x20000000;
    pub const pps_range_extension_flag: u32 = 0x40000000;
}

#[repr(C)]
#[derive(Clone, Copy)]
pub struct StdVideoH265ScalingLists {
    pub ScalingList4x4: [[u8; 16]; 6],
    pub ScalingList8x8: [[u8; 64]; 6],
    pub ScalingList16x16: [[u8; 64]; 6],
    pub ScalingList32x32: [[u8; 64]; 2],
    pub ScalingListDCCoef16x16: [u8; 6],
    pub ScalingListDCCoef32x32: [u8; 2],
}
zeroed!(StdVideoH265ScalingLists);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct StdVideoH265PredictorPaletteEntries {
    pub PredictorPaletteEntries: [[u16; 128]; 3],
}
zeroed!(StdVideoH265PredictorPaletteEntries);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct StdVideoH265PictureParameterSet {
    pub flags: StdVideoH265PpsFlags,
    pub pps_pic_parameter_set_id: u8,
    pub pps_seq_parameter_set_id: u8,
    pub sps_video_parameter_set_id: u8,
    pub num_extra_slice_header_bits: u8,
    pub num_ref_idx_l0_default_active_minus1: u8,
    pub num_ref_idx_l1_default_active_minus1: u8,
    pub init_qp_minus26: i8,
    pub diff_cu_qp_delta_depth: u8,
    pub pps_cb_qp_offset: i8,
    pub pps_cr_qp_offset: i8,
    pub pps_beta_offset_div2: i8,
    pub pps_tc_offset_div2: i8,
    pub log2_parallel_merge_level_minus2: u8,
    pub log2_max_transform_skip_block_size_minus2: u8,
    pub diff_cu_chroma_qp_offset_depth: u8,
    pub chroma_qp_offset_list_len_minus1: u8,
    pub cb_qp_offset_list: [i8; 6],
    pub cr_qp_offset_list: [i8; 6],
    pub log2_sao_offset_scale_luma: u8,
    pub log2_sao_offset_scale_chroma: u8,
    pub pps_act_y_qp_offset_plus5: i8,
    pub pps_act_cb_qp_offset_plus5: i8,
    pub pps_act_cr_qp_offset_plus3: i8,
    pub pps_num_palette_predictor_initializers: u8,
    pub luma_bit_depth_entry_minus8: u8,
    pub chroma_bit_depth_entry_minus8: u8,
    pub num_tile_columns_minus1: u8,
    pub num_tile_rows_minus1: u8,
    pub reserved1: u8,
    pub reserved2: u8,
    pub column_width_minus1: [u16; 19],
    pub row_height_minus1: [u16; 21],
    pub reserved3: u32,
    pub pScalingLists: *const StdVideoH265ScalingLists,
    pub pPredictorPaletteEntries: *const StdVideoH265PredictorPaletteEntries,
}
zeroed!(StdVideoH265PictureParameterSet);

pub type StdVideoH265ProfileIdc = i32;

#[repr(C)]
#[derive(Clone, Copy, PartialEq, Eq, Default)]
pub struct StdVideoH265ProfileTierLevelFlags(pub u32);
impl StdVideoH265ProfileTierLevelFlags {
    pub const general_tier_flag: u32 = 0x1;
    pub const general_progressive_source_flag: u32 = 0x2;
    pub const general_interlaced_source_flag: u32 = 0x4;
    pub const general_non_packed_constraint_flag: u32 = 0x8;
    pub const general_frame_only_constraint_flag: u32 = 0x10;
}

#[repr(C)]
#[derive(Clone, Copy)]
pub struct StdVideoH265ProfileTierLevel {
    pub flags: StdVideoH265ProfileTierLevelFlags,
    pub general_profile_idc: StdVideoH265ProfileIdc,
    pub general_level_idc: StdVideoH265LevelIdc,
}
zeroed!(StdVideoH265ProfileTierLevel);

#[repr(C)]
#[derive(Clone, Copy, PartialEq, Eq, Default)]
pub struct StdVideoH265SpsFlags(pub u32);
impl StdVideoH265SpsFlags {
    pub const sps_temporal_id_nesting_flag: u32 = 0x1;
    pub const separate_colour_plane_flag: u32 = 0x2;
    pub const conformance_window_flag: u32 = 0x4;
    pub const sps_sub_layer_ordering_info_present_flag: u32 = 0x8;
    pub const scaling_list_enabled_flag: u32 = 0x10;
    pub const sps_scaling_list_data_present_flag: u32 = 0x20;
    pub const amp_enabled_flag: u32 = 0x40;
    pub const sample_adaptive_offset_enabled_flag: u32 = 0x80;
    pub const pcm_enabled_flag: u32 = 0x100;
    pub const pcm_loop_filter_disabled_flag: u32 = 0x200;
    pub const long_term_ref_pics_present_flag: u32 = 0x400;
    pub const sps_temporal_mvp_enabled_flag: u32 = 0x800;
    pub const strong_intra_smoothing_enabled_flag: u32 = 0x1000;
    pub const vui_parameters_present_flag: u32 = 0x2000;
    pub const sps_extension_present_flag: u32 = 0x4000;
    pub const sps_range_extension_flag: u32 = 0x8000;
    pub const transform_skip_rotation_enabled_flag: u32 = 0x10000;
    pub const transform_skip_context_enabled_flag: u32 = 0x20000;
    pub const implicit_rdpcm_enabled_flag: u32 = 0x40000;
    pub const explicit_rdpcm_enabled_flag: u32 = 0x80000;
    pub const extended_precision_processing_flag: u32 = 0x100000;
    pub const intra_smoothing_disabled_flag: u32 = 0x200000;
    pub const high_precision_offsets_enabled_flag: u32 = 0x400000;
    pub const persistent_rice_adaptation_enabled_flag: u32 = 0x800000;
    pub const cabac_bypass_alignment_enabled_flag: u32 = 0x1000000;
    pub const sps_scc_extension_flag: u32 = 0x2000000;
    pub const sps_curr_pic_ref_enabled_flag: u32 = 0x4000000;
    pub const palette_mode_enabled_flag: u32 = 0x8000000;
    pub const sps_palette_predictor_initializers_present_flag: u32 = 0x10000000;
    pub const intra_boundary_filtering_disabled_flag: u32 = 0x20000000;
}

pub type StdVideoH265ChromaFormatIdc = i32;

#[repr(C)]
#[derive(Clone, Copy, PartialEq, Eq, Default)]
pub struct StdVideoH265ShortTermRefPicSetFlags(pub u32);
impl StdVideoH265ShortTermRefPicSetFlags {
    pub const inter_ref_pic_set_prediction_flag: u32 = 0x1;
    pub const delta_rps_sign: u32 = 0x2;
}

#[repr(C)]
#[derive(Clone, Copy)]
pub struct StdVideoH265ShortTermRefPicSet {
    pub flags: StdVideoH265ShortTermRefPicSetFlags,
    pub delta_idx_minus1: u32,
    pub use_delta_flag: u16,
    pub abs_delta_rps_minus1: u16,
    pub used_by_curr_pic_flag: u16,
    pub used_by_curr_pic_s0_flag: u16,
    pub used_by_curr_pic_s1_flag: u16,
    pub reserved1: u16,
    pub reserved2: u8,
    pub reserved3: u8,
    pub num_negative_pics: u8,
    pub num_positive_pics: u8,
    pub delta_poc_s0_minus1: [u16; 16],
    pub delta_poc_s1_minus1: [u16; 16],
}
zeroed!(StdVideoH265ShortTermRefPicSet);

#[repr(C)]
#[derive(Clone, Copy, PartialEq, Eq, Default)]
pub struct StdVideoH265SpsVuiFlags(pub u32);
impl StdVideoH265SpsVuiFlags {
    pub const aspect_ratio_info_present_flag: u32 = 0x1;
    pub const overscan_info_present_flag: u32 = 0x2;
    pub const overscan_appropriate_flag: u32 = 0x4;
    pub const video_signal_type_present_flag: u32 = 0x8;
    pub const video_full_range_flag: u32 = 0x10;
    pub const colour_description_present_flag: u32 = 0x20;
    pub const chroma_loc_info_present_flag: u32 = 0x40;
    pub const neutral_chroma_indication_flag: u32 = 0x80;
    pub const field_seq_flag: u32 = 0x100;
    pub const frame_field_info_present_flag: u32 = 0x200;
    pub const default_display_window_flag: u32 = 0x400;
    pub const vui_timing_info_present_flag: u32 = 0x800;
    pub const vui_poc_proportional_to_timing_flag: u32 = 0x1000;
    pub const vui_hrd_parameters_present_flag: u32 = 0x2000;
    pub const bitstream_restriction_flag: u32 = 0x4000;
    pub const tiles_fixed_structure_flag: u32 = 0x8000;
    pub const motion_vectors_over_pic_boundaries_flag: u32 = 0x10000;
    pub const restricted_ref_pic_lists_flag: u32 = 0x20000;
}

pub type StdVideoH265AspectRatioIdc = i32;

#[repr(C)]
#[derive(Clone, Copy, PartialEq, Eq, Default)]
pub struct StdVideoH265HrdFlags(pub u32);
impl StdVideoH265HrdFlags {
    pub const nal_hrd_parameters_present_flag: u32 = 0x1;
    pub const vcl_hrd_parameters_present_flag: u32 = 0x2;
    pub const sub_pic_hrd_params_present_flag: u32 = 0x4;
    pub const sub_pic_cpb_params_in_pic_timing_sei_flag: u32 = 0x8;
    pub const fixed_pic_rate_general_flag: u32 = 0xff0;
    pub const fixed_pic_rate_within_cvs_flag: u32 = 0xff000;
    pub const low_delay_hrd_flag: u32 = 0xff00000;
}

#[repr(C)]
#[derive(Clone, Copy)]
pub struct StdVideoH265SubLayerHrdParameters {
    pub bit_rate_value_minus1: [u32; 32],
    pub cpb_size_value_minus1: [u32; 32],
    pub cpb_size_du_value_minus1: [u32; 32],
    pub bit_rate_du_value_minus1: [u32; 32],
    pub cbr_flag: u32,
}
zeroed!(StdVideoH265SubLayerHrdParameters);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct StdVideoH265HrdParameters {
    pub flags: StdVideoH265HrdFlags,
    pub tick_divisor_minus2: u8,
    pub du_cpb_removal_delay_increment_length_minus1: u8,
    pub dpb_output_delay_du_length_minus1: u8,
    pub bit_rate_scale: u8,
    pub cpb_size_scale: u8,
    pub cpb_size_du_scale: u8,
    pub initial_cpb_removal_delay_length_minus1: u8,
    pub au_cpb_removal_delay_length_minus1: u8,
    pub dpb_output_delay_length_minus1: u8,
    pub cpb_cnt_minus1: [u8; 7],
    pub elemental_duration_in_tc_minus1: [u16; 7],
    pub reserved: [u16; 3],
    pub pSubLayerHrdParametersNal: *const StdVideoH265SubLayerHrdParameters,
    pub pSubLayerHrdParametersVcl: *const StdVideoH265SubLayerHrdParameters,
}
zeroed!(StdVideoH265HrdParameters);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct StdVideoH265SequenceParameterSetVui {
    pub flags: StdVideoH265SpsVuiFlags,
    pub aspect_ratio_idc: StdVideoH265AspectRatioIdc,
    pub sar_width: u16,
    pub sar_height: u16,
    pub video_format: u8,
    pub colour_primaries: u8,
    pub transfer_characteristics: u8,
    pub matrix_coeffs: u8,
    pub chroma_sample_loc_type_top_field: u8,
    pub chroma_sample_loc_type_bottom_field: u8,
    pub reserved1: u8,
    pub reserved2: u8,
    pub def_disp_win_left_offset: u16,
    pub def_disp_win_right_offset: u16,
    pub def_disp_win_top_offset: u16,
    pub def_disp_win_bottom_offset: u16,
    pub vui_num_units_in_tick: u32,
    pub vui_time_scale: u32,
    pub vui_num_ticks_poc_diff_one_minus1: u32,
    pub min_spatial_segmentation_idc: u16,
    pub reserved3: u16,
    pub max_bytes_per_pic_denom: u8,
    pub max_bits_per_min_cu_denom: u8,
    pub log2_max_mv_length_horizontal: u8,
    pub log2_max_mv_length_vertical: u8,
    pub pHrdParameters: *const StdVideoH265HrdParameters,
}
zeroed!(StdVideoH265SequenceParameterSetVui);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct StdVideoH265SequenceParameterSet {
    pub flags: StdVideoH265SpsFlags,
    pub chroma_format_idc: StdVideoH265ChromaFormatIdc,
    pub pic_width_in_luma_samples: u32,
    pub pic_height_in_luma_samples: u32,
    pub sps_video_parameter_set_id: u8,
    pub sps_max_sub_layers_minus1: u8,
    pub sps_seq_parameter_set_id: u8,
    pub bit_depth_luma_minus8: u8,
    pub bit_depth_chroma_minus8: u8,
    pub log2_max_pic_order_cnt_lsb_minus4: u8,
    pub log2_min_luma_coding_block_size_minus3: u8,
    pub log2_diff_max_min_luma_coding_block_size: u8,
    pub log2_min_luma_transform_block_size_minus2: u8,
    pub log2_diff_max_min_luma_transform_block_size: u8,
    pub max_transform_hierarchy_depth_inter: u8,
    pub max_transform_hierarchy_depth_intra: u8,
    pub num_short_term_ref_pic_sets: u8,
    pub num_long_term_ref_pics_sps: u8,
    pub pcm_sample_bit_depth_luma_minus1: u8,
    pub pcm_sample_bit_depth_chroma_minus1: u8,
    pub log2_min_pcm_luma_coding_block_size_minus3: u8,
    pub log2_diff_max_min_pcm_luma_coding_block_size: u8,
    pub reserved1: u8,
    pub reserved2: u8,
    pub palette_max_size: u8,
    pub delta_palette_max_predictor_size: u8,
    pub motion_vector_resolution_control_idc: u8,
    pub sps_num_palette_predictor_initializers_minus1: u8,
    pub conf_win_left_offset: u32,
    pub conf_win_right_offset: u32,
    pub conf_win_top_offset: u32,
    pub conf_win_bottom_offset: u32,
    pub pProfileTierLevel: *const StdVideoH265ProfileTierLevel,
    pub pDecPicBufMgr: *const StdVideoH265DecPicBufMgr,
    pub pScalingLists: *const StdVideoH265ScalingLists,
    pub pShortTermRefPicSet: *const StdVideoH265ShortTermRefPicSet,
    pub pLongTermRefPicsSps: *const StdVideoH265LongTermRefPicsSps,
    pub pSequenceParameterSetVui: *const StdVideoH265SequenceParameterSetVui,
    pub pPredictorPaletteEntries: *const StdVideoH265PredictorPaletteEntries,
}
zeroed!(StdVideoH265SequenceParameterSet);

#[repr(C)]
#[derive(Clone, Copy, PartialEq, Eq, Default)]
pub struct StdVideoH265VpsFlags(pub u32);
impl StdVideoH265VpsFlags {
    pub const vps_temporal_id_nesting_flag: u32 = 0x1;
    pub const vps_sub_layer_ordering_info_present_flag: u32 = 0x2;
    pub const vps_timing_info_present_flag: u32 = 0x4;
    pub const vps_poc_proportional_to_timing_flag: u32 = 0x8;
}

#[repr(C)]
#[derive(Clone, Copy)]
pub struct StdVideoH265VideoParameterSet {
    pub flags: StdVideoH265VpsFlags,
    pub vps_video_parameter_set_id: u8,
    pub vps_max_sub_layers_minus1: u8,
    pub reserved1: u8,
    pub reserved2: u8,
    pub vps_num_units_in_tick: u32,
    pub vps_time_scale: u32,
    pub vps_num_ticks_poc_diff_one_minus1: u32,
    pub reserved3: u32,
    pub pDecPicBufMgr: *const StdVideoH265DecPicBufMgr,
    pub pHrdParameters: *const StdVideoH265HrdParameters,
    pub pProfileTierLevel: *const StdVideoH265ProfileTierLevel,
}
zeroed!(StdVideoH265VideoParameterSet);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkAllocationCallbacks {
    pub pUserData: *mut c_void,
    pub pfnAllocation: Option<unsafe extern "system" fn()>,
    pub pfnReallocation: Option<unsafe extern "system" fn()>,
    pub pfnFree: Option<unsafe extern "system" fn()>,
    pub pfnInternalAllocation: Option<unsafe extern "system" fn()>,
    pub pfnInternalFree: Option<unsafe extern "system" fn()>,
}
zeroed!(VkAllocationCallbacks);

pub type VkStructureType = i32;

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkApplicationInfo {
    pub sType: VkStructureType,
    pub pNext: *const c_void,
    pub pApplicationName: *const c_char,
    pub applicationVersion: u32,
    pub pEngineName: *const c_char,
    pub engineVersion: u32,
    pub apiVersion: u32,
}
zeroed!(VkApplicationInfo, sType: 0);

pub type VkDeviceMemory = u64;

pub type VkDeviceSize = u64;

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkBindVideoSessionMemoryInfoKHR {
    pub sType: VkStructureType,
    pub pNext: *const c_void,
    pub memoryBindIndex: u32,
    pub memory: VkDeviceMemory,
    pub memoryOffset: VkDeviceSize,
    pub memorySize: VkDeviceSize,
}
zeroed!(VkBindVideoSessionMemoryInfoKHR, sType: 1000023004);

pub type VkBuffer = u64;

pub type VkBufferCreateFlags = u32;

pub type VkBufferUsageFlags = u32;

pub type VkSharingMode = i32;

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkBufferCreateInfo {
    pub sType: VkStructureType,
    pub pNext: *const c_void,
    pub flags: VkBufferCreateFlags,
    pub size: VkDeviceSize,
    pub usage: VkBufferUsageFlags,
    pub sharingMode: VkSharingMode,
    pub queueFamilyIndexCount: u32,
    pub pQueueFamilyIndices: *const u32,
}
zeroed!(VkBufferCreateInfo, sType: 12);

pub type VkImageAspectFlags = u32;

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkImageSubresourceLayers {
    pub aspectMask: VkImageAspectFlags,
    pub mipLevel: u32,
    pub baseArrayLayer: u32,
    pub layerCount: u32,
}
zeroed!(VkImageSubresourceLayers);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkOffset3D {
    pub x: i32,
    pub y: i32,
    pub z: i32,
}
zeroed!(VkOffset3D);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkExtent3D {
    pub width: u32,
    pub height: u32,
    pub depth: u32,
}
zeroed!(VkExtent3D);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkBufferImageCopy {
    pub bufferOffset: VkDeviceSize,
    pub bufferRowLength: u32,
    pub bufferImageHeight: u32,
    pub imageSubresource: VkImageSubresourceLayers,
    pub imageOffset: VkOffset3D,
    pub imageExtent: VkExtent3D,
}
zeroed!(VkBufferImageCopy);

pub type VkCommandBuffer = usize;

pub type VkCommandPool = u64;

pub type VkCommandBufferLevel = i32;

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkCommandBufferAllocateInfo {
    pub sType: VkStructureType,
    pub pNext: *const c_void,
    pub commandPool: VkCommandPool,
    pub level: VkCommandBufferLevel,
    pub commandBufferCount: u32,
}
zeroed!(VkCommandBufferAllocateInfo, sType: 40);

pub type VkCommandBufferUsageFlags = u32;

pub type VkRenderPass = u64;

pub type VkFramebuffer = u64;

pub type VkBool32 = u32;

pub type VkQueryControlFlags = u32;

pub type VkQueryPipelineStatisticFlags = u32;

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkCommandBufferInheritanceInfo {
    pub sType: VkStructureType,
    pub pNext: *const c_void,
    pub renderPass: VkRenderPass,
    pub subpass: u32,
    pub framebuffer: VkFramebuffer,
    pub occlusionQueryEnable: VkBool32,
    pub queryFlags: VkQueryControlFlags,
    pub pipelineStatistics: VkQueryPipelineStatisticFlags,
}
zeroed!(VkCommandBufferInheritanceInfo, sType: 41);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkCommandBufferBeginInfo {
    pub sType: VkStructureType,
    pub pNext: *const c_void,
    pub flags: VkCommandBufferUsageFlags,
    pub pInheritanceInfo: *const VkCommandBufferInheritanceInfo,
}
zeroed!(VkCommandBufferBeginInfo, sType: 42);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkCommandBufferSubmitInfo {
    pub sType: VkStructureType,
    pub pNext: *const c_void,
    pub commandBuffer: VkCommandBuffer,
    pub deviceMask: u32,
}
zeroed!(VkCommandBufferSubmitInfo, sType: 1000314006);

pub type VkCommandPoolCreateFlags = u32;

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkCommandPoolCreateInfo {
    pub sType: VkStructureType,
    pub pNext: *const c_void,
    pub flags: VkCommandPoolCreateFlags,
    pub queueFamilyIndex: u32,
}
zeroed!(VkCommandPoolCreateInfo, sType: 39);

pub type VkDebugUtilsMessengerCallbackDataFlagsEXT = u32;

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkDebugUtilsLabelEXT {
    pub sType: VkStructureType,
    pub pNext: *const c_void,
    pub pLabelName: *const c_char,
    pub color: [f32; 4],
}
zeroed!(VkDebugUtilsLabelEXT, sType: 1000128002);

pub type VkObjectType = i32;

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkDebugUtilsObjectNameInfoEXT {
    pub sType: VkStructureType,
    pub pNext: *const c_void,
    pub objectType: VkObjectType,
    pub objectHandle: u64,
    pub pObjectName: *const c_char,
}
zeroed!(VkDebugUtilsObjectNameInfoEXT, sType: 1000128000);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkDebugUtilsMessengerCallbackDataEXT {
    pub sType: VkStructureType,
    pub pNext: *const c_void,
    pub flags: VkDebugUtilsMessengerCallbackDataFlagsEXT,
    pub pMessageIdName: *const c_char,
    pub messageIdNumber: i32,
    pub pMessage: *const c_char,
    pub queueLabelCount: u32,
    pub pQueueLabels: *const VkDebugUtilsLabelEXT,
    pub cmdBufLabelCount: u32,
    pub pCmdBufLabels: *const VkDebugUtilsLabelEXT,
    pub objectCount: u32,
    pub pObjects: *const VkDebugUtilsObjectNameInfoEXT,
}
zeroed!(VkDebugUtilsMessengerCallbackDataEXT, sType: 1000128003);

pub type VkDebugUtilsMessengerCreateFlagsEXT = u32;

pub type VkDebugUtilsMessageSeverityFlagsEXT = u32;

pub type VkDebugUtilsMessageTypeFlagsEXT = u32;

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkDebugUtilsMessengerCreateInfoEXT {
    pub sType: VkStructureType,
    pub pNext: *const c_void,
    pub flags: VkDebugUtilsMessengerCreateFlagsEXT,
    pub messageSeverity: VkDebugUtilsMessageSeverityFlagsEXT,
    pub messageType: VkDebugUtilsMessageTypeFlagsEXT,
    pub pfnUserCallback: Option<unsafe extern "system" fn()>,
    pub pUserData: *mut c_void,
}
zeroed!(VkDebugUtilsMessengerCreateInfoEXT, sType: 1000128004);

pub type VkDebugUtilsMessengerEXT = u64;

pub type VkDependencyFlags = u32;

pub type VkPipelineStageFlags2 = u64;

pub type VkAccessFlags2 = u64;

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkMemoryBarrier2 {
    pub sType: VkStructureType,
    pub pNext: *const c_void,
    pub srcStageMask: VkPipelineStageFlags2,
    pub srcAccessMask: VkAccessFlags2,
    pub dstStageMask: VkPipelineStageFlags2,
    pub dstAccessMask: VkAccessFlags2,
}
zeroed!(VkMemoryBarrier2, sType: 1000314000);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkBufferMemoryBarrier2 {
    pub sType: VkStructureType,
    pub pNext: *const c_void,
    pub srcStageMask: VkPipelineStageFlags2,
    pub srcAccessMask: VkAccessFlags2,
    pub dstStageMask: VkPipelineStageFlags2,
    pub dstAccessMask: VkAccessFlags2,
    pub srcQueueFamilyIndex: u32,
    pub dstQueueFamilyIndex: u32,
    pub buffer: VkBuffer,
    pub offset: VkDeviceSize,
    pub size: VkDeviceSize,
}
zeroed!(VkBufferMemoryBarrier2, sType: 1000314001);

pub type VkImageLayout = i32;

pub type VkImage = u64;

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkImageSubresourceRange {
    pub aspectMask: VkImageAspectFlags,
    pub baseMipLevel: u32,
    pub levelCount: u32,
    pub baseArrayLayer: u32,
    pub layerCount: u32,
}
zeroed!(VkImageSubresourceRange);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkImageMemoryBarrier2 {
    pub sType: VkStructureType,
    pub pNext: *const c_void,
    pub srcStageMask: VkPipelineStageFlags2,
    pub srcAccessMask: VkAccessFlags2,
    pub dstStageMask: VkPipelineStageFlags2,
    pub dstAccessMask: VkAccessFlags2,
    pub oldLayout: VkImageLayout,
    pub newLayout: VkImageLayout,
    pub srcQueueFamilyIndex: u32,
    pub dstQueueFamilyIndex: u32,
    pub image: VkImage,
    pub subresourceRange: VkImageSubresourceRange,
}
zeroed!(VkImageMemoryBarrier2, sType: 1000314002);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkDependencyInfo {
    pub sType: VkStructureType,
    pub pNext: *const c_void,
    pub dependencyFlags: VkDependencyFlags,
    pub memoryBarrierCount: u32,
    pub pMemoryBarriers: *const VkMemoryBarrier2,
    pub bufferMemoryBarrierCount: u32,
    pub pBufferMemoryBarriers: *const VkBufferMemoryBarrier2,
    pub imageMemoryBarrierCount: u32,
    pub pImageMemoryBarriers: *const VkImageMemoryBarrier2,
}
zeroed!(VkDependencyInfo, sType: 1000314003);

pub type VkDevice = usize;

pub type VkDeviceCreateFlags = u32;

pub type VkDeviceQueueCreateFlags = u32;

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkDeviceQueueCreateInfo {
    pub sType: VkStructureType,
    pub pNext: *const c_void,
    pub flags: VkDeviceQueueCreateFlags,
    pub queueFamilyIndex: u32,
    pub queueCount: u32,
    pub pQueuePriorities: *const f32,
}
zeroed!(VkDeviceQueueCreateInfo, sType: 2);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkPhysicalDeviceFeatures {
    pub robustBufferAccess: VkBool32,
    pub fullDrawIndexUint32: VkBool32,
    pub imageCubeArray: VkBool32,
    pub independentBlend: VkBool32,
    pub geometryShader: VkBool32,
    pub tessellationShader: VkBool32,
    pub sampleRateShading: VkBool32,
    pub dualSrcBlend: VkBool32,
    pub logicOp: VkBool32,
    pub multiDrawIndirect: VkBool32,
    pub drawIndirectFirstInstance: VkBool32,
    pub depthClamp: VkBool32,
    pub depthBiasClamp: VkBool32,
    pub fillModeNonSolid: VkBool32,
    pub depthBounds: VkBool32,
    pub wideLines: VkBool32,
    pub largePoints: VkBool32,
    pub alphaToOne: VkBool32,
    pub multiViewport: VkBool32,
    pub samplerAnisotropy: VkBool32,
    pub textureCompressionETC2: VkBool32,
    pub textureCompressionASTC_LDR: VkBool32,
    pub textureCompressionBC: VkBool32,
    pub occlusionQueryPrecise: VkBool32,
    pub pipelineStatisticsQuery: VkBool32,
    pub vertexPipelineStoresAndAtomics: VkBool32,
    pub fragmentStoresAndAtomics: VkBool32,
    pub shaderTessellationAndGeometryPointSize: VkBool32,
    pub shaderImageGatherExtended: VkBool32,
    pub shaderStorageImageExtendedFormats: VkBool32,
    pub shaderStorageImageMultisample: VkBool32,
    pub shaderStorageImageReadWithoutFormat: VkBool32,
    pub shaderStorageImageWriteWithoutFormat: VkBool32,
    pub shaderUniformBufferArrayDynamicIndexing: VkBool32,
    pub shaderSampledImageArrayDynamicIndexing: VkBool32,
    pub shaderStorageBufferArrayDynamicIndexing: VkBool32,
    pub shaderStorageImageArrayDynamicIndexing: VkBool32,
    pub shaderClipDistance: VkBool32,
    pub shaderCullDistance: VkBool32,
    pub shaderFloat64: VkBool32,
    pub shaderInt64: VkBool32,
    pub shaderInt16: VkBool32,
    pub shaderResourceResidency: VkBool32,
    pub shaderResourceMinLod: VkBool32,
    pub sparseBinding: VkBool32,
    pub sparseResidencyBuffer: VkBool32,
    pub sparseResidencyImage2D: VkBool32,
    pub sparseResidencyImage3D: VkBool32,
    pub sparseResidency2Samples: VkBool32,
    pub sparseResidency4Samples: VkBool32,
    pub sparseResidency8Samples: VkBool32,
    pub sparseResidency16Samples: VkBool32,
    pub sparseResidencyAliased: VkBool32,
    pub variableMultisampleRate: VkBool32,
    pub inheritedQueries: VkBool32,
}
zeroed!(VkPhysicalDeviceFeatures);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkDeviceCreateInfo {
    pub sType: VkStructureType,
    pub pNext: *const c_void,
    pub flags: VkDeviceCreateFlags,
    pub queueCreateInfoCount: u32,
    pub pQueueCreateInfos: *const VkDeviceQueueCreateInfo,
    pub enabledLayerCount: u32,
    pub ppEnabledLayerNames: *const *const c_char,
    pub enabledExtensionCount: u32,
    pub ppEnabledExtensionNames: *const *const c_char,
    pub pEnabledFeatures: *const VkPhysicalDeviceFeatures,
}
zeroed!(VkDeviceCreateInfo, sType: 3);

pub type VkExternalMemoryHandleTypeFlags = u32;

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkExportMemoryAllocateInfo {
    pub sType: VkStructureType,
    pub pNext: *const c_void,
    pub handleTypes: VkExternalMemoryHandleTypeFlags,
}
zeroed!(VkExportMemoryAllocateInfo, sType: 1000072002);

pub type VkExternalSemaphoreHandleTypeFlags = u32;

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkExportSemaphoreCreateInfo {
    pub sType: VkStructureType,
    pub pNext: *const c_void,
    pub handleTypes: VkExternalSemaphoreHandleTypeFlags,
}
zeroed!(VkExportSemaphoreCreateInfo, sType: 1000077000);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkExtensionProperties {
    pub extensionName: [c_char; 256],
    pub specVersion: u32,
}
zeroed!(VkExtensionProperties);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkExtent2D {
    pub width: u32,
    pub height: u32,
}
zeroed!(VkExtent2D);

pub type VkExternalMemoryFeatureFlags = u32;

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkExternalMemoryProperties {
    pub externalMemoryFeatures: VkExternalMemoryFeatureFlags,
    pub exportFromImportedHandleTypes: VkExternalMemoryHandleTypeFlags,
    pub compatibleHandleTypes: VkExternalMemoryHandleTypeFlags,
}
zeroed!(VkExternalMemoryProperties);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkExternalImageFormatProperties {
    pub sType: VkStructureType,
    pub pNext: *mut c_void,
    pub externalMemoryProperties: VkExternalMemoryProperties,
}
zeroed!(VkExternalImageFormatProperties, sType: 1000071001);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkExternalMemoryImageCreateInfo {
    pub sType: VkStructureType,
    pub pNext: *const c_void,
    pub handleTypes: VkExternalMemoryHandleTypeFlags,
}
zeroed!(VkExternalMemoryImageCreateInfo, sType: 1000072001);

pub type VkExternalSemaphoreFeatureFlags = u32;

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkExternalSemaphoreProperties {
    pub sType: VkStructureType,
    pub pNext: *mut c_void,
    pub exportFromImportedHandleTypes: VkExternalSemaphoreHandleTypeFlags,
    pub compatibleHandleTypes: VkExternalSemaphoreHandleTypeFlags,
    pub externalSemaphoreFeatures: VkExternalSemaphoreFeatureFlags,
}
zeroed!(VkExternalSemaphoreProperties, sType: 1000076001);

pub type VkFence = u64;

pub type VkFormat = i32;

pub type VkFormatFeatureFlags = u32;

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkFormatProperties {
    pub linearTilingFeatures: VkFormatFeatureFlags,
    pub optimalTilingFeatures: VkFormatFeatureFlags,
    pub bufferFeatures: VkFormatFeatureFlags,
}
zeroed!(VkFormatProperties);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkFormatProperties2 {
    pub sType: VkStructureType,
    pub pNext: *mut c_void,
    pub formatProperties: VkFormatProperties,
}
zeroed!(VkFormatProperties2, sType: 1000059002);

pub type VkFormatFeatureFlags2 = u64;

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkFormatProperties3 {
    pub sType: VkStructureType,
    pub pNext: *mut c_void,
    pub linearTilingFeatures: VkFormatFeatureFlags2,
    pub optimalTilingFeatures: VkFormatFeatureFlags2,
    pub bufferFeatures: VkFormatFeatureFlags2,
}
zeroed!(VkFormatProperties3, sType: 1000360000);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkImageCopy {
    pub srcSubresource: VkImageSubresourceLayers,
    pub srcOffset: VkOffset3D,
    pub dstSubresource: VkImageSubresourceLayers,
    pub dstOffset: VkOffset3D,
    pub extent: VkExtent3D,
}
zeroed!(VkImageCopy);

pub type VkImageCreateFlags = u32;

pub type VkImageType = i32;

pub type VkSampleCountFlagBits = u32;

pub type VkImageTiling = i32;

pub type VkImageUsageFlags = u32;

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkImageCreateInfo {
    pub sType: VkStructureType,
    pub pNext: *const c_void,
    pub flags: VkImageCreateFlags,
    pub imageType: VkImageType,
    pub format: VkFormat,
    pub extent: VkExtent3D,
    pub mipLevels: u32,
    pub arrayLayers: u32,
    pub samples: VkSampleCountFlagBits,
    pub tiling: VkImageTiling,
    pub usage: VkImageUsageFlags,
    pub sharingMode: VkSharingMode,
    pub queueFamilyIndexCount: u32,
    pub pQueueFamilyIndices: *const u32,
    pub initialLayout: VkImageLayout,
}
zeroed!(VkImageCreateInfo, sType: 14);

pub type VkSampleCountFlags = u32;

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkImageFormatProperties {
    pub maxExtent: VkExtent3D,
    pub maxMipLevels: u32,
    pub maxArrayLayers: u32,
    pub sampleCounts: VkSampleCountFlags,
    pub maxResourceSize: VkDeviceSize,
}
zeroed!(VkImageFormatProperties);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkImageFormatProperties2 {
    pub sType: VkStructureType,
    pub pNext: *mut c_void,
    pub imageFormatProperties: VkImageFormatProperties,
}
zeroed!(VkImageFormatProperties2, sType: 1000059003);

pub type VkImageView = u64;

pub type VkImageViewCreateFlags = u32;

pub type VkImageViewType = i32;

pub type VkComponentSwizzle = i32;

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkComponentMapping {
    pub r: VkComponentSwizzle,
    pub g: VkComponentSwizzle,
    pub b: VkComponentSwizzle,
    pub a: VkComponentSwizzle,
}
zeroed!(VkComponentMapping);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkImageViewCreateInfo {
    pub sType: VkStructureType,
    pub pNext: *const c_void,
    pub flags: VkImageViewCreateFlags,
    pub image: VkImage,
    pub viewType: VkImageViewType,
    pub format: VkFormat,
    pub components: VkComponentMapping,
    pub subresourceRange: VkImageSubresourceRange,
}
zeroed!(VkImageViewCreateInfo, sType: 15);

pub type VkInstance = usize;

pub type VkInstanceCreateFlags = u32;

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkInstanceCreateInfo {
    pub sType: VkStructureType,
    pub pNext: *const c_void,
    pub flags: VkInstanceCreateFlags,
    pub pApplicationInfo: *const VkApplicationInfo,
    pub enabledLayerCount: u32,
    pub ppEnabledLayerNames: *const *const c_char,
    pub enabledExtensionCount: u32,
    pub ppEnabledExtensionNames: *const *const c_char,
}
zeroed!(VkInstanceCreateInfo, sType: 1);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkMappedMemoryRange {
    pub sType: VkStructureType,
    pub pNext: *const c_void,
    pub memory: VkDeviceMemory,
    pub offset: VkDeviceSize,
    pub size: VkDeviceSize,
}
zeroed!(VkMappedMemoryRange, sType: 6);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkMemoryAllocateInfo {
    pub sType: VkStructureType,
    pub pNext: *const c_void,
    pub allocationSize: VkDeviceSize,
    pub memoryTypeIndex: u32,
}
zeroed!(VkMemoryAllocateInfo, sType: 5);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkMemoryDedicatedAllocateInfo {
    pub sType: VkStructureType,
    pub pNext: *const c_void,
    pub image: VkImage,
    pub buffer: VkBuffer,
}
zeroed!(VkMemoryDedicatedAllocateInfo, sType: 1000127001);

pub type VkExternalMemoryHandleTypeFlagBits = u32;

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkMemoryGetFdInfoKHR {
    pub sType: VkStructureType,
    pub pNext: *const c_void,
    pub memory: VkDeviceMemory,
    pub handleType: VkExternalMemoryHandleTypeFlagBits,
}
zeroed!(VkMemoryGetFdInfoKHR, sType: 1000074002);

pub type VkMemoryHeapFlags = u32;

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkMemoryHeap {
    pub size: VkDeviceSize,
    pub flags: VkMemoryHeapFlags,
}
zeroed!(VkMemoryHeap);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkMemoryRequirements {
    pub size: VkDeviceSize,
    pub alignment: VkDeviceSize,
    pub memoryTypeBits: u32,
}
zeroed!(VkMemoryRequirements);

pub type VkPhysicalDevice = usize;

pub type VkDriverId = i32;

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkConformanceVersion {
    pub major: u8,
    pub minor: u8,
    pub subminor: u8,
    pub patch: u8,
}
zeroed!(VkConformanceVersion);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkPhysicalDeviceDriverProperties {
    pub sType: VkStructureType,
    pub pNext: *mut c_void,
    pub driverID: VkDriverId,
    pub driverName: [c_char; 256],
    pub driverInfo: [c_char; 256],
    pub conformanceVersion: VkConformanceVersion,
}
zeroed!(VkPhysicalDeviceDriverProperties, sType: 1000196000);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkPhysicalDeviceExternalImageFormatInfo {
    pub sType: VkStructureType,
    pub pNext: *const c_void,
    pub handleType: VkExternalMemoryHandleTypeFlagBits,
}
zeroed!(VkPhysicalDeviceExternalImageFormatInfo, sType: 1000071000);

pub type VkExternalSemaphoreHandleTypeFlagBits = u32;

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkPhysicalDeviceExternalSemaphoreInfo {
    pub sType: VkStructureType,
    pub pNext: *const c_void,
    pub handleType: VkExternalSemaphoreHandleTypeFlagBits,
}
zeroed!(VkPhysicalDeviceExternalSemaphoreInfo, sType: 1000076000);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkPhysicalDeviceFeatures2 {
    pub sType: VkStructureType,
    pub pNext: *mut c_void,
    pub features: VkPhysicalDeviceFeatures,
}
zeroed!(VkPhysicalDeviceFeatures2, sType: 1000059000);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkPhysicalDeviceIDProperties {
    pub sType: VkStructureType,
    pub pNext: *mut c_void,
    pub deviceUUID: [u8; 16],
    pub driverUUID: [u8; 16],
    pub deviceLUID: [u8; 8],
    pub deviceNodeMask: u32,
    pub deviceLUIDValid: VkBool32,
}
zeroed!(VkPhysicalDeviceIDProperties, sType: 1000071004);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkPhysicalDeviceImageFormatInfo2 {
    pub sType: VkStructureType,
    pub pNext: *const c_void,
    pub format: VkFormat,
    pub r#type: VkImageType,
    pub tiling: VkImageTiling,
    pub usage: VkImageUsageFlags,
    pub flags: VkImageCreateFlags,
}
zeroed!(VkPhysicalDeviceImageFormatInfo2, sType: 1000059004);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkPhysicalDeviceMaintenance3Properties {
    pub sType: VkStructureType,
    pub pNext: *mut c_void,
    pub maxPerSetDescriptors: u32,
    pub maxMemoryAllocationSize: VkDeviceSize,
}
zeroed!(VkPhysicalDeviceMaintenance3Properties, sType: 1000168000);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkPhysicalDeviceMaintenance4Properties {
    pub sType: VkStructureType,
    pub pNext: *mut c_void,
    pub maxBufferSize: VkDeviceSize,
}
zeroed!(VkPhysicalDeviceMaintenance4Properties, sType: 1000413001);

pub type VkMemoryPropertyFlags = u32;

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkMemoryType {
    pub propertyFlags: VkMemoryPropertyFlags,
    pub heapIndex: u32,
}
zeroed!(VkMemoryType);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkPhysicalDeviceMemoryProperties {
    pub memoryTypeCount: u32,
    pub memoryTypes: [VkMemoryType; 32],
    pub memoryHeapCount: u32,
    pub memoryHeaps: [VkMemoryHeap; 16],
}
zeroed!(VkPhysicalDeviceMemoryProperties);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkPhysicalDeviceMemoryProperties2 {
    pub sType: VkStructureType,
    pub pNext: *mut c_void,
    pub memoryProperties: VkPhysicalDeviceMemoryProperties,
}
zeroed!(VkPhysicalDeviceMemoryProperties2, sType: 1000059006);

pub type VkPhysicalDeviceType = i32;

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkPhysicalDeviceLimits {
    pub maxImageDimension1D: u32,
    pub maxImageDimension2D: u32,
    pub maxImageDimension3D: u32,
    pub maxImageDimensionCube: u32,
    pub maxImageArrayLayers: u32,
    pub maxTexelBufferElements: u32,
    pub maxUniformBufferRange: u32,
    pub maxStorageBufferRange: u32,
    pub maxPushConstantsSize: u32,
    pub maxMemoryAllocationCount: u32,
    pub maxSamplerAllocationCount: u32,
    pub bufferImageGranularity: VkDeviceSize,
    pub sparseAddressSpaceSize: VkDeviceSize,
    pub maxBoundDescriptorSets: u32,
    pub maxPerStageDescriptorSamplers: u32,
    pub maxPerStageDescriptorUniformBuffers: u32,
    pub maxPerStageDescriptorStorageBuffers: u32,
    pub maxPerStageDescriptorSampledImages: u32,
    pub maxPerStageDescriptorStorageImages: u32,
    pub maxPerStageDescriptorInputAttachments: u32,
    pub maxPerStageResources: u32,
    pub maxDescriptorSetSamplers: u32,
    pub maxDescriptorSetUniformBuffers: u32,
    pub maxDescriptorSetUniformBuffersDynamic: u32,
    pub maxDescriptorSetStorageBuffers: u32,
    pub maxDescriptorSetStorageBuffersDynamic: u32,
    pub maxDescriptorSetSampledImages: u32,
    pub maxDescriptorSetStorageImages: u32,
    pub maxDescriptorSetInputAttachments: u32,
    pub maxVertexInputAttributes: u32,
    pub maxVertexInputBindings: u32,
    pub maxVertexInputAttributeOffset: u32,
    pub maxVertexInputBindingStride: u32,
    pub maxVertexOutputComponents: u32,
    pub maxTessellationGenerationLevel: u32,
    pub maxTessellationPatchSize: u32,
    pub maxTessellationControlPerVertexInputComponents: u32,
    pub maxTessellationControlPerVertexOutputComponents: u32,
    pub maxTessellationControlPerPatchOutputComponents: u32,
    pub maxTessellationControlTotalOutputComponents: u32,
    pub maxTessellationEvaluationInputComponents: u32,
    pub maxTessellationEvaluationOutputComponents: u32,
    pub maxGeometryShaderInvocations: u32,
    pub maxGeometryInputComponents: u32,
    pub maxGeometryOutputComponents: u32,
    pub maxGeometryOutputVertices: u32,
    pub maxGeometryTotalOutputComponents: u32,
    pub maxFragmentInputComponents: u32,
    pub maxFragmentOutputAttachments: u32,
    pub maxFragmentDualSrcAttachments: u32,
    pub maxFragmentCombinedOutputResources: u32,
    pub maxComputeSharedMemorySize: u32,
    pub maxComputeWorkGroupCount: [u32; 3],
    pub maxComputeWorkGroupInvocations: u32,
    pub maxComputeWorkGroupSize: [u32; 3],
    pub subPixelPrecisionBits: u32,
    pub subTexelPrecisionBits: u32,
    pub mipmapPrecisionBits: u32,
    pub maxDrawIndexedIndexValue: u32,
    pub maxDrawIndirectCount: u32,
    pub maxSamplerLodBias: f32,
    pub maxSamplerAnisotropy: f32,
    pub maxViewports: u32,
    pub maxViewportDimensions: [u32; 2],
    pub viewportBoundsRange: [f32; 2],
    pub viewportSubPixelBits: u32,
    pub minMemoryMapAlignment: usize,
    pub minTexelBufferOffsetAlignment: VkDeviceSize,
    pub minUniformBufferOffsetAlignment: VkDeviceSize,
    pub minStorageBufferOffsetAlignment: VkDeviceSize,
    pub minTexelOffset: i32,
    pub maxTexelOffset: u32,
    pub minTexelGatherOffset: i32,
    pub maxTexelGatherOffset: u32,
    pub minInterpolationOffset: f32,
    pub maxInterpolationOffset: f32,
    pub subPixelInterpolationOffsetBits: u32,
    pub maxFramebufferWidth: u32,
    pub maxFramebufferHeight: u32,
    pub maxFramebufferLayers: u32,
    pub framebufferColorSampleCounts: VkSampleCountFlags,
    pub framebufferDepthSampleCounts: VkSampleCountFlags,
    pub framebufferStencilSampleCounts: VkSampleCountFlags,
    pub framebufferNoAttachmentsSampleCounts: VkSampleCountFlags,
    pub maxColorAttachments: u32,
    pub sampledImageColorSampleCounts: VkSampleCountFlags,
    pub sampledImageIntegerSampleCounts: VkSampleCountFlags,
    pub sampledImageDepthSampleCounts: VkSampleCountFlags,
    pub sampledImageStencilSampleCounts: VkSampleCountFlags,
    pub storageImageSampleCounts: VkSampleCountFlags,
    pub maxSampleMaskWords: u32,
    pub timestampComputeAndGraphics: VkBool32,
    pub timestampPeriod: f32,
    pub maxClipDistances: u32,
    pub maxCullDistances: u32,
    pub maxCombinedClipAndCullDistances: u32,
    pub discreteQueuePriorities: u32,
    pub pointSizeRange: [f32; 2],
    pub lineWidthRange: [f32; 2],
    pub pointSizeGranularity: f32,
    pub lineWidthGranularity: f32,
    pub strictLines: VkBool32,
    pub standardSampleLocations: VkBool32,
    pub optimalBufferCopyOffsetAlignment: VkDeviceSize,
    pub optimalBufferCopyRowPitchAlignment: VkDeviceSize,
    pub nonCoherentAtomSize: VkDeviceSize,
}
zeroed!(VkPhysicalDeviceLimits);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkPhysicalDeviceSparseProperties {
    pub residencyStandard2DBlockShape: VkBool32,
    pub residencyStandard2DMultisampleBlockShape: VkBool32,
    pub residencyStandard3DBlockShape: VkBool32,
    pub residencyAlignedMipSize: VkBool32,
    pub residencyNonResidentStrict: VkBool32,
}
zeroed!(VkPhysicalDeviceSparseProperties);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkPhysicalDeviceProperties {
    pub apiVersion: u32,
    pub driverVersion: u32,
    pub vendorID: u32,
    pub deviceID: u32,
    pub deviceType: VkPhysicalDeviceType,
    pub deviceName: [c_char; 256],
    pub pipelineCacheUUID: [u8; 16],
    pub limits: VkPhysicalDeviceLimits,
    pub sparseProperties: VkPhysicalDeviceSparseProperties,
}
zeroed!(VkPhysicalDeviceProperties);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkPhysicalDeviceProperties2 {
    pub sType: VkStructureType,
    pub pNext: *mut c_void,
    pub properties: VkPhysicalDeviceProperties,
}
zeroed!(VkPhysicalDeviceProperties2, sType: 1000059001);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkPhysicalDeviceTimelineSemaphoreProperties {
    pub sType: VkStructureType,
    pub pNext: *mut c_void,
    pub maxTimelineSemaphoreValueDifference: u64,
}
zeroed!(VkPhysicalDeviceTimelineSemaphoreProperties, sType: 1000207001);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkPhysicalDeviceVideoDecodeVP9FeaturesKHR {
    pub sType: VkStructureType,
    pub pNext: *mut c_void,
    pub videoDecodeVP9: VkBool32,
}
zeroed!(VkPhysicalDeviceVideoDecodeVP9FeaturesKHR, sType: 1000514000);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkPhysicalDeviceVideoFormatInfoKHR {
    pub sType: VkStructureType,
    pub pNext: *const c_void,
    pub imageUsage: VkImageUsageFlags,
}
zeroed!(VkPhysicalDeviceVideoFormatInfoKHR, sType: 1000023014);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkPhysicalDeviceVulkan11Features {
    pub sType: VkStructureType,
    pub pNext: *mut c_void,
    pub storageBuffer16BitAccess: VkBool32,
    pub uniformAndStorageBuffer16BitAccess: VkBool32,
    pub storagePushConstant16: VkBool32,
    pub storageInputOutput16: VkBool32,
    pub multiview: VkBool32,
    pub multiviewGeometryShader: VkBool32,
    pub multiviewTessellationShader: VkBool32,
    pub variablePointersStorageBuffer: VkBool32,
    pub variablePointers: VkBool32,
    pub protectedMemory: VkBool32,
    pub samplerYcbcrConversion: VkBool32,
    pub shaderDrawParameters: VkBool32,
}
zeroed!(VkPhysicalDeviceVulkan11Features, sType: 49);

pub type VkShaderStageFlags = u32;

pub type VkSubgroupFeatureFlags = u32;

pub type VkPointClippingBehavior = i32;

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkPhysicalDeviceVulkan11Properties {
    pub sType: VkStructureType,
    pub pNext: *mut c_void,
    pub deviceUUID: [u8; 16],
    pub driverUUID: [u8; 16],
    pub deviceLUID: [u8; 8],
    pub deviceNodeMask: u32,
    pub deviceLUIDValid: VkBool32,
    pub subgroupSize: u32,
    pub subgroupSupportedStages: VkShaderStageFlags,
    pub subgroupSupportedOperations: VkSubgroupFeatureFlags,
    pub subgroupQuadOperationsInAllStages: VkBool32,
    pub pointClippingBehavior: VkPointClippingBehavior,
    pub maxMultiviewViewCount: u32,
    pub maxMultiviewInstanceIndex: u32,
    pub protectedNoFault: VkBool32,
    pub maxPerSetDescriptors: u32,
    pub maxMemoryAllocationSize: VkDeviceSize,
}
zeroed!(VkPhysicalDeviceVulkan11Properties, sType: 50);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkPhysicalDeviceVulkan12Features {
    pub sType: VkStructureType,
    pub pNext: *mut c_void,
    pub samplerMirrorClampToEdge: VkBool32,
    pub drawIndirectCount: VkBool32,
    pub storageBuffer8BitAccess: VkBool32,
    pub uniformAndStorageBuffer8BitAccess: VkBool32,
    pub storagePushConstant8: VkBool32,
    pub shaderBufferInt64Atomics: VkBool32,
    pub shaderSharedInt64Atomics: VkBool32,
    pub shaderFloat16: VkBool32,
    pub shaderInt8: VkBool32,
    pub descriptorIndexing: VkBool32,
    pub shaderInputAttachmentArrayDynamicIndexing: VkBool32,
    pub shaderUniformTexelBufferArrayDynamicIndexing: VkBool32,
    pub shaderStorageTexelBufferArrayDynamicIndexing: VkBool32,
    pub shaderUniformBufferArrayNonUniformIndexing: VkBool32,
    pub shaderSampledImageArrayNonUniformIndexing: VkBool32,
    pub shaderStorageBufferArrayNonUniformIndexing: VkBool32,
    pub shaderStorageImageArrayNonUniformIndexing: VkBool32,
    pub shaderInputAttachmentArrayNonUniformIndexing: VkBool32,
    pub shaderUniformTexelBufferArrayNonUniformIndexing: VkBool32,
    pub shaderStorageTexelBufferArrayNonUniformIndexing: VkBool32,
    pub descriptorBindingUniformBufferUpdateAfterBind: VkBool32,
    pub descriptorBindingSampledImageUpdateAfterBind: VkBool32,
    pub descriptorBindingStorageImageUpdateAfterBind: VkBool32,
    pub descriptorBindingStorageBufferUpdateAfterBind: VkBool32,
    pub descriptorBindingUniformTexelBufferUpdateAfterBind: VkBool32,
    pub descriptorBindingStorageTexelBufferUpdateAfterBind: VkBool32,
    pub descriptorBindingUpdateUnusedWhilePending: VkBool32,
    pub descriptorBindingPartiallyBound: VkBool32,
    pub descriptorBindingVariableDescriptorCount: VkBool32,
    pub runtimeDescriptorArray: VkBool32,
    pub samplerFilterMinmax: VkBool32,
    pub scalarBlockLayout: VkBool32,
    pub imagelessFramebuffer: VkBool32,
    pub uniformBufferStandardLayout: VkBool32,
    pub shaderSubgroupExtendedTypes: VkBool32,
    pub separateDepthStencilLayouts: VkBool32,
    pub hostQueryReset: VkBool32,
    pub timelineSemaphore: VkBool32,
    pub bufferDeviceAddress: VkBool32,
    pub bufferDeviceAddressCaptureReplay: VkBool32,
    pub bufferDeviceAddressMultiDevice: VkBool32,
    pub vulkanMemoryModel: VkBool32,
    pub vulkanMemoryModelDeviceScope: VkBool32,
    pub vulkanMemoryModelAvailabilityVisibilityChains: VkBool32,
    pub shaderOutputViewportIndex: VkBool32,
    pub shaderOutputLayer: VkBool32,
    pub subgroupBroadcastDynamicId: VkBool32,
}
zeroed!(VkPhysicalDeviceVulkan12Features, sType: 51);

pub type VkShaderFloatControlsIndependence = i32;

pub type VkResolveModeFlags = u32;

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkPhysicalDeviceVulkan12Properties {
    pub sType: VkStructureType,
    pub pNext: *mut c_void,
    pub driverID: VkDriverId,
    pub driverName: [c_char; 256],
    pub driverInfo: [c_char; 256],
    pub conformanceVersion: VkConformanceVersion,
    pub denormBehaviorIndependence: VkShaderFloatControlsIndependence,
    pub roundingModeIndependence: VkShaderFloatControlsIndependence,
    pub shaderSignedZeroInfNanPreserveFloat16: VkBool32,
    pub shaderSignedZeroInfNanPreserveFloat32: VkBool32,
    pub shaderSignedZeroInfNanPreserveFloat64: VkBool32,
    pub shaderDenormPreserveFloat16: VkBool32,
    pub shaderDenormPreserveFloat32: VkBool32,
    pub shaderDenormPreserveFloat64: VkBool32,
    pub shaderDenormFlushToZeroFloat16: VkBool32,
    pub shaderDenormFlushToZeroFloat32: VkBool32,
    pub shaderDenormFlushToZeroFloat64: VkBool32,
    pub shaderRoundingModeRTEFloat16: VkBool32,
    pub shaderRoundingModeRTEFloat32: VkBool32,
    pub shaderRoundingModeRTEFloat64: VkBool32,
    pub shaderRoundingModeRTZFloat16: VkBool32,
    pub shaderRoundingModeRTZFloat32: VkBool32,
    pub shaderRoundingModeRTZFloat64: VkBool32,
    pub maxUpdateAfterBindDescriptorsInAllPools: u32,
    pub shaderUniformBufferArrayNonUniformIndexingNative: VkBool32,
    pub shaderSampledImageArrayNonUniformIndexingNative: VkBool32,
    pub shaderStorageBufferArrayNonUniformIndexingNative: VkBool32,
    pub shaderStorageImageArrayNonUniformIndexingNative: VkBool32,
    pub shaderInputAttachmentArrayNonUniformIndexingNative: VkBool32,
    pub robustBufferAccessUpdateAfterBind: VkBool32,
    pub quadDivergentImplicitLod: VkBool32,
    pub maxPerStageDescriptorUpdateAfterBindSamplers: u32,
    pub maxPerStageDescriptorUpdateAfterBindUniformBuffers: u32,
    pub maxPerStageDescriptorUpdateAfterBindStorageBuffers: u32,
    pub maxPerStageDescriptorUpdateAfterBindSampledImages: u32,
    pub maxPerStageDescriptorUpdateAfterBindStorageImages: u32,
    pub maxPerStageDescriptorUpdateAfterBindInputAttachments: u32,
    pub maxPerStageUpdateAfterBindResources: u32,
    pub maxDescriptorSetUpdateAfterBindSamplers: u32,
    pub maxDescriptorSetUpdateAfterBindUniformBuffers: u32,
    pub maxDescriptorSetUpdateAfterBindUniformBuffersDynamic: u32,
    pub maxDescriptorSetUpdateAfterBindStorageBuffers: u32,
    pub maxDescriptorSetUpdateAfterBindStorageBuffersDynamic: u32,
    pub maxDescriptorSetUpdateAfterBindSampledImages: u32,
    pub maxDescriptorSetUpdateAfterBindStorageImages: u32,
    pub maxDescriptorSetUpdateAfterBindInputAttachments: u32,
    pub supportedDepthResolveModes: VkResolveModeFlags,
    pub supportedStencilResolveModes: VkResolveModeFlags,
    pub independentResolveNone: VkBool32,
    pub independentResolve: VkBool32,
    pub filterMinmaxSingleComponentFormats: VkBool32,
    pub filterMinmaxImageComponentMapping: VkBool32,
    pub maxTimelineSemaphoreValueDifference: u64,
    pub framebufferIntegerColorSampleCounts: VkSampleCountFlags,
}
zeroed!(VkPhysicalDeviceVulkan12Properties, sType: 52);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkPhysicalDeviceVulkan13Features {
    pub sType: VkStructureType,
    pub pNext: *mut c_void,
    pub robustImageAccess: VkBool32,
    pub inlineUniformBlock: VkBool32,
    pub descriptorBindingInlineUniformBlockUpdateAfterBind: VkBool32,
    pub pipelineCreationCacheControl: VkBool32,
    pub privateData: VkBool32,
    pub shaderDemoteToHelperInvocation: VkBool32,
    pub shaderTerminateInvocation: VkBool32,
    pub subgroupSizeControl: VkBool32,
    pub computeFullSubgroups: VkBool32,
    pub synchronization2: VkBool32,
    pub textureCompressionASTC_HDR: VkBool32,
    pub shaderZeroInitializeWorkgroupMemory: VkBool32,
    pub dynamicRendering: VkBool32,
    pub shaderIntegerDotProduct: VkBool32,
    pub maintenance4: VkBool32,
}
zeroed!(VkPhysicalDeviceVulkan13Features, sType: 53);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkPhysicalDeviceVulkan13Properties {
    pub sType: VkStructureType,
    pub pNext: *mut c_void,
    pub minSubgroupSize: u32,
    pub maxSubgroupSize: u32,
    pub maxComputeWorkgroupSubgroups: u32,
    pub requiredSubgroupSizeStages: VkShaderStageFlags,
    pub maxInlineUniformBlockSize: u32,
    pub maxPerStageDescriptorInlineUniformBlocks: u32,
    pub maxPerStageDescriptorUpdateAfterBindInlineUniformBlocks: u32,
    pub maxDescriptorSetInlineUniformBlocks: u32,
    pub maxDescriptorSetUpdateAfterBindInlineUniformBlocks: u32,
    pub maxInlineUniformTotalSize: u32,
    pub integerDotProduct8BitUnsignedAccelerated: VkBool32,
    pub integerDotProduct8BitSignedAccelerated: VkBool32,
    pub integerDotProduct8BitMixedSignednessAccelerated: VkBool32,
    pub integerDotProduct4x8BitPackedUnsignedAccelerated: VkBool32,
    pub integerDotProduct4x8BitPackedSignedAccelerated: VkBool32,
    pub integerDotProduct4x8BitPackedMixedSignednessAccelerated: VkBool32,
    pub integerDotProduct16BitUnsignedAccelerated: VkBool32,
    pub integerDotProduct16BitSignedAccelerated: VkBool32,
    pub integerDotProduct16BitMixedSignednessAccelerated: VkBool32,
    pub integerDotProduct32BitUnsignedAccelerated: VkBool32,
    pub integerDotProduct32BitSignedAccelerated: VkBool32,
    pub integerDotProduct32BitMixedSignednessAccelerated: VkBool32,
    pub integerDotProduct64BitUnsignedAccelerated: VkBool32,
    pub integerDotProduct64BitSignedAccelerated: VkBool32,
    pub integerDotProduct64BitMixedSignednessAccelerated: VkBool32,
    pub integerDotProductAccumulatingSaturating8BitUnsignedAccelerated: VkBool32,
    pub integerDotProductAccumulatingSaturating8BitSignedAccelerated: VkBool32,
    pub integerDotProductAccumulatingSaturating8BitMixedSignednessAccelerated: VkBool32,
    pub integerDotProductAccumulatingSaturating4x8BitPackedUnsignedAccelerated: VkBool32,
    pub integerDotProductAccumulatingSaturating4x8BitPackedSignedAccelerated: VkBool32,
    pub integerDotProductAccumulatingSaturating4x8BitPackedMixedSignednessAccelerated: VkBool32,
    pub integerDotProductAccumulatingSaturating16BitUnsignedAccelerated: VkBool32,
    pub integerDotProductAccumulatingSaturating16BitSignedAccelerated: VkBool32,
    pub integerDotProductAccumulatingSaturating16BitMixedSignednessAccelerated: VkBool32,
    pub integerDotProductAccumulatingSaturating32BitUnsignedAccelerated: VkBool32,
    pub integerDotProductAccumulatingSaturating32BitSignedAccelerated: VkBool32,
    pub integerDotProductAccumulatingSaturating32BitMixedSignednessAccelerated: VkBool32,
    pub integerDotProductAccumulatingSaturating64BitUnsignedAccelerated: VkBool32,
    pub integerDotProductAccumulatingSaturating64BitSignedAccelerated: VkBool32,
    pub integerDotProductAccumulatingSaturating64BitMixedSignednessAccelerated: VkBool32,
    pub storageTexelBufferOffsetAlignmentBytes: VkDeviceSize,
    pub storageTexelBufferOffsetSingleTexelAlignment: VkBool32,
    pub uniformTexelBufferOffsetAlignmentBytes: VkDeviceSize,
    pub uniformTexelBufferOffsetSingleTexelAlignment: VkBool32,
    pub maxBufferSize: VkDeviceSize,
}
zeroed!(VkPhysicalDeviceVulkan13Properties, sType: 54);

pub type VkQueryPool = u64;

pub type VkQueryPoolCreateFlags = u32;

pub type VkQueryType = i32;

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkQueryPoolCreateInfo {
    pub sType: VkStructureType,
    pub pNext: *const c_void,
    pub flags: VkQueryPoolCreateFlags,
    pub queryType: VkQueryType,
    pub queryCount: u32,
    pub pipelineStatistics: VkQueryPipelineStatisticFlags,
}
zeroed!(VkQueryPoolCreateInfo, sType: 11);

pub type VkQueue = usize;

pub type VkQueueFlags = u32;

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkQueueFamilyProperties {
    pub queueFlags: VkQueueFlags,
    pub queueCount: u32,
    pub timestampValidBits: u32,
    pub minImageTransferGranularity: VkExtent3D,
}
zeroed!(VkQueueFamilyProperties);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkQueueFamilyProperties2 {
    pub sType: VkStructureType,
    pub pNext: *mut c_void,
    pub queueFamilyProperties: VkQueueFamilyProperties,
}
zeroed!(VkQueueFamilyProperties2, sType: 1000059005);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkQueueFamilyQueryResultStatusPropertiesKHR {
    pub sType: VkStructureType,
    pub pNext: *mut c_void,
    pub queryResultStatusSupport: VkBool32,
}
zeroed!(VkQueueFamilyQueryResultStatusPropertiesKHR, sType: 1000023016);

pub type VkVideoCodecOperationFlagsKHR = u32;

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkQueueFamilyVideoPropertiesKHR {
    pub sType: VkStructureType,
    pub pNext: *mut c_void,
    pub videoCodecOperations: VkVideoCodecOperationFlagsKHR,
}
zeroed!(VkQueueFamilyVideoPropertiesKHR, sType: 1000023012);

pub type VkResult = i32;

pub type VkSemaphore = u64;

pub type VkSemaphoreCreateFlags = u32;

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkSemaphoreCreateInfo {
    pub sType: VkStructureType,
    pub pNext: *const c_void,
    pub flags: VkSemaphoreCreateFlags,
}
zeroed!(VkSemaphoreCreateInfo, sType: 9);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkSemaphoreGetFdInfoKHR {
    pub sType: VkStructureType,
    pub pNext: *const c_void,
    pub semaphore: VkSemaphore,
    pub handleType: VkExternalSemaphoreHandleTypeFlagBits,
}
zeroed!(VkSemaphoreGetFdInfoKHR, sType: 1000079001);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkSemaphoreSubmitInfo {
    pub sType: VkStructureType,
    pub pNext: *const c_void,
    pub semaphore: VkSemaphore,
    pub value: u64,
    pub stageMask: VkPipelineStageFlags2,
    pub deviceIndex: u32,
}
zeroed!(VkSemaphoreSubmitInfo, sType: 1000314005);

pub type VkSemaphoreType = i32;

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkSemaphoreTypeCreateInfo {
    pub sType: VkStructureType,
    pub pNext: *const c_void,
    pub semaphoreType: VkSemaphoreType,
    pub initialValue: u64,
}
zeroed!(VkSemaphoreTypeCreateInfo, sType: 1000207002);

pub type VkSemaphoreWaitFlags = u32;

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkSemaphoreWaitInfo {
    pub sType: VkStructureType,
    pub pNext: *const c_void,
    pub flags: VkSemaphoreWaitFlags,
    pub semaphoreCount: u32,
    pub pSemaphores: *const VkSemaphore,
    pub pValues: *const u64,
}
zeroed!(VkSemaphoreWaitInfo, sType: 1000207004);

pub type VkSubmitFlags = u32;

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkSubmitInfo2 {
    pub sType: VkStructureType,
    pub pNext: *const c_void,
    pub flags: VkSubmitFlags,
    pub waitSemaphoreInfoCount: u32,
    pub pWaitSemaphoreInfos: *const VkSemaphoreSubmitInfo,
    pub commandBufferInfoCount: u32,
    pub pCommandBufferInfos: *const VkCommandBufferSubmitInfo,
    pub signalSemaphoreInfoCount: u32,
    pub pSignalSemaphoreInfos: *const VkSemaphoreSubmitInfo,
}
zeroed!(VkSubmitInfo2, sType: 1000314004);

pub type VkValidationFeatureEnableEXT = i32;

pub type VkValidationFeatureDisableEXT = i32;

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkValidationFeaturesEXT {
    pub sType: VkStructureType,
    pub pNext: *const c_void,
    pub enabledValidationFeatureCount: u32,
    pub pEnabledValidationFeatures: *const VkValidationFeatureEnableEXT,
    pub disabledValidationFeatureCount: u32,
    pub pDisabledValidationFeatures: *const VkValidationFeatureDisableEXT,
}
zeroed!(VkValidationFeaturesEXT, sType: 1000247000);

pub type VkVideoBeginCodingFlagsKHR = u32;

pub type VkVideoSessionKHR = u64;

pub type VkVideoSessionParametersKHR = u64;

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkOffset2D {
    pub x: i32,
    pub y: i32,
}
zeroed!(VkOffset2D);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkVideoPictureResourceInfoKHR {
    pub sType: VkStructureType,
    pub pNext: *const c_void,
    pub codedOffset: VkOffset2D,
    pub codedExtent: VkExtent2D,
    pub baseArrayLayer: u32,
    pub imageViewBinding: VkImageView,
}
zeroed!(VkVideoPictureResourceInfoKHR, sType: 1000023002);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkVideoReferenceSlotInfoKHR {
    pub sType: VkStructureType,
    pub pNext: *const c_void,
    pub slotIndex: i32,
    pub pPictureResource: *const VkVideoPictureResourceInfoKHR,
}
zeroed!(VkVideoReferenceSlotInfoKHR, sType: 1000023011);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkVideoBeginCodingInfoKHR {
    pub sType: VkStructureType,
    pub pNext: *const c_void,
    pub flags: VkVideoBeginCodingFlagsKHR,
    pub videoSession: VkVideoSessionKHR,
    pub videoSessionParameters: VkVideoSessionParametersKHR,
    pub referenceSlotCount: u32,
    pub pReferenceSlots: *const VkVideoReferenceSlotInfoKHR,
}
zeroed!(VkVideoBeginCodingInfoKHR, sType: 1000023008);

pub type VkVideoCapabilityFlagsKHR = u32;

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkVideoCapabilitiesKHR {
    pub sType: VkStructureType,
    pub pNext: *mut c_void,
    pub flags: VkVideoCapabilityFlagsKHR,
    pub minBitstreamBufferOffsetAlignment: VkDeviceSize,
    pub minBitstreamBufferSizeAlignment: VkDeviceSize,
    pub pictureAccessGranularity: VkExtent2D,
    pub minCodedExtent: VkExtent2D,
    pub maxCodedExtent: VkExtent2D,
    pub maxDpbSlots: u32,
    pub maxActiveReferencePictures: u32,
    pub stdHeaderVersion: VkExtensionProperties,
}
zeroed!(VkVideoCapabilitiesKHR, sType: 1000023001);

pub type VkVideoCodingControlFlagsKHR = u32;

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkVideoCodingControlInfoKHR {
    pub sType: VkStructureType,
    pub pNext: *const c_void,
    pub flags: VkVideoCodingControlFlagsKHR,
}
zeroed!(VkVideoCodingControlInfoKHR, sType: 1000023010);

pub type StdVideoAV1Level = i32;

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkVideoDecodeAV1CapabilitiesKHR {
    pub sType: VkStructureType,
    pub pNext: *mut c_void,
    pub maxLevel: StdVideoAV1Level,
}
zeroed!(VkVideoDecodeAV1CapabilitiesKHR, sType: 1000512000);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkVideoDecodeAV1DpbSlotInfoKHR {
    pub sType: VkStructureType,
    pub pNext: *const c_void,
    pub pStdReferenceInfo: *const StdVideoDecodeAV1ReferenceInfo,
}
zeroed!(VkVideoDecodeAV1DpbSlotInfoKHR, sType: 1000512005);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkVideoDecodeAV1PictureInfoKHR {
    pub sType: VkStructureType,
    pub pNext: *const c_void,
    pub pStdPictureInfo: *const StdVideoDecodeAV1PictureInfo,
    pub referenceNameSlotIndices: [i32; 7],
    pub frameHeaderOffset: u32,
    pub tileCount: u32,
    pub pTileOffsets: *const u32,
    pub pTileSizes: *const u32,
}
zeroed!(VkVideoDecodeAV1PictureInfoKHR, sType: 1000512001);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkVideoDecodeAV1ProfileInfoKHR {
    pub sType: VkStructureType,
    pub pNext: *const c_void,
    pub stdProfile: StdVideoAV1Profile,
    pub filmGrainSupport: VkBool32,
}
zeroed!(VkVideoDecodeAV1ProfileInfoKHR, sType: 1000512003);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkVideoDecodeAV1SessionParametersCreateInfoKHR {
    pub sType: VkStructureType,
    pub pNext: *const c_void,
    pub pStdSequenceHeader: *const StdVideoAV1SequenceHeader,
}
zeroed!(VkVideoDecodeAV1SessionParametersCreateInfoKHR, sType: 1000512004);

pub type VkVideoDecodeCapabilityFlagsKHR = u32;

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkVideoDecodeCapabilitiesKHR {
    pub sType: VkStructureType,
    pub pNext: *mut c_void,
    pub flags: VkVideoDecodeCapabilityFlagsKHR,
}
zeroed!(VkVideoDecodeCapabilitiesKHR, sType: 1000024001);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkVideoDecodeH264CapabilitiesKHR {
    pub sType: VkStructureType,
    pub pNext: *mut c_void,
    pub maxLevelIdc: StdVideoH264LevelIdc,
    pub fieldOffsetGranularity: VkOffset2D,
}
zeroed!(VkVideoDecodeH264CapabilitiesKHR, sType: 1000040000);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkVideoDecodeH264DpbSlotInfoKHR {
    pub sType: VkStructureType,
    pub pNext: *const c_void,
    pub pStdReferenceInfo: *const StdVideoDecodeH264ReferenceInfo,
}
zeroed!(VkVideoDecodeH264DpbSlotInfoKHR, sType: 1000040006);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkVideoDecodeH264PictureInfoKHR {
    pub sType: VkStructureType,
    pub pNext: *const c_void,
    pub pStdPictureInfo: *const StdVideoDecodeH264PictureInfo,
    pub sliceCount: u32,
    pub pSliceOffsets: *const u32,
}
zeroed!(VkVideoDecodeH264PictureInfoKHR, sType: 1000040001);

pub type VkVideoDecodeH264PictureLayoutFlagBitsKHR = u32;

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkVideoDecodeH264ProfileInfoKHR {
    pub sType: VkStructureType,
    pub pNext: *const c_void,
    pub stdProfileIdc: StdVideoH264ProfileIdc,
    pub pictureLayout: VkVideoDecodeH264PictureLayoutFlagBitsKHR,
}
zeroed!(VkVideoDecodeH264ProfileInfoKHR, sType: 1000040003);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkVideoDecodeH264SessionParametersAddInfoKHR {
    pub sType: VkStructureType,
    pub pNext: *const c_void,
    pub stdSPSCount: u32,
    pub pStdSPSs: *const StdVideoH264SequenceParameterSet,
    pub stdPPSCount: u32,
    pub pStdPPSs: *const StdVideoH264PictureParameterSet,
}
zeroed!(VkVideoDecodeH264SessionParametersAddInfoKHR, sType: 1000040005);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkVideoDecodeH264SessionParametersCreateInfoKHR {
    pub sType: VkStructureType,
    pub pNext: *const c_void,
    pub maxStdSPSCount: u32,
    pub maxStdPPSCount: u32,
    pub pParametersAddInfo: *const VkVideoDecodeH264SessionParametersAddInfoKHR,
}
zeroed!(VkVideoDecodeH264SessionParametersCreateInfoKHR, sType: 1000040004);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkVideoDecodeH265CapabilitiesKHR {
    pub sType: VkStructureType,
    pub pNext: *mut c_void,
    pub maxLevelIdc: StdVideoH265LevelIdc,
}
zeroed!(VkVideoDecodeH265CapabilitiesKHR, sType: 1000187000);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkVideoDecodeH265DpbSlotInfoKHR {
    pub sType: VkStructureType,
    pub pNext: *const c_void,
    pub pStdReferenceInfo: *const StdVideoDecodeH265ReferenceInfo,
}
zeroed!(VkVideoDecodeH265DpbSlotInfoKHR, sType: 1000187005);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkVideoDecodeH265PictureInfoKHR {
    pub sType: VkStructureType,
    pub pNext: *const c_void,
    pub pStdPictureInfo: *const StdVideoDecodeH265PictureInfo,
    pub sliceSegmentCount: u32,
    pub pSliceSegmentOffsets: *const u32,
}
zeroed!(VkVideoDecodeH265PictureInfoKHR, sType: 1000187004);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkVideoDecodeH265ProfileInfoKHR {
    pub sType: VkStructureType,
    pub pNext: *const c_void,
    pub stdProfileIdc: StdVideoH265ProfileIdc,
}
zeroed!(VkVideoDecodeH265ProfileInfoKHR, sType: 1000187003);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkVideoDecodeH265SessionParametersAddInfoKHR {
    pub sType: VkStructureType,
    pub pNext: *const c_void,
    pub stdVPSCount: u32,
    pub pStdVPSs: *const StdVideoH265VideoParameterSet,
    pub stdSPSCount: u32,
    pub pStdSPSs: *const StdVideoH265SequenceParameterSet,
    pub stdPPSCount: u32,
    pub pStdPPSs: *const StdVideoH265PictureParameterSet,
}
zeroed!(VkVideoDecodeH265SessionParametersAddInfoKHR, sType: 1000187002);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkVideoDecodeH265SessionParametersCreateInfoKHR {
    pub sType: VkStructureType,
    pub pNext: *const c_void,
    pub maxStdVPSCount: u32,
    pub maxStdSPSCount: u32,
    pub maxStdPPSCount: u32,
    pub pParametersAddInfo: *const VkVideoDecodeH265SessionParametersAddInfoKHR,
}
zeroed!(VkVideoDecodeH265SessionParametersCreateInfoKHR, sType: 1000187001);

pub type VkVideoDecodeFlagsKHR = u32;

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkVideoDecodeInfoKHR {
    pub sType: VkStructureType,
    pub pNext: *const c_void,
    pub flags: VkVideoDecodeFlagsKHR,
    pub srcBuffer: VkBuffer,
    pub srcBufferOffset: VkDeviceSize,
    pub srcBufferRange: VkDeviceSize,
    pub dstPictureResource: VkVideoPictureResourceInfoKHR,
    pub pSetupReferenceSlot: *const VkVideoReferenceSlotInfoKHR,
    pub referenceSlotCount: u32,
    pub pReferenceSlots: *const VkVideoReferenceSlotInfoKHR,
}
zeroed!(VkVideoDecodeInfoKHR, sType: 1000024000);

pub type StdVideoVP9Level = i32;

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkVideoDecodeVP9CapabilitiesKHR {
    pub sType: VkStructureType,
    pub pNext: *mut c_void,
    pub maxLevel: StdVideoVP9Level,
}
zeroed!(VkVideoDecodeVP9CapabilitiesKHR, sType: 1000514001);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkVideoDecodeVP9PictureInfoKHR {
    pub sType: VkStructureType,
    pub pNext: *const c_void,
    pub pStdPictureInfo: *const StdVideoDecodeVP9PictureInfo,
    pub referenceNameSlotIndices: [i32; 3],
    pub uncompressedHeaderOffset: u32,
    pub compressedHeaderOffset: u32,
    pub tilesOffset: u32,
}
zeroed!(VkVideoDecodeVP9PictureInfoKHR, sType: 1000514002);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkVideoDecodeVP9ProfileInfoKHR {
    pub sType: VkStructureType,
    pub pNext: *const c_void,
    pub stdProfile: StdVideoVP9Profile,
}
zeroed!(VkVideoDecodeVP9ProfileInfoKHR, sType: 1000514003);

pub type VkVideoEndCodingFlagsKHR = u32;

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkVideoEndCodingInfoKHR {
    pub sType: VkStructureType,
    pub pNext: *const c_void,
    pub flags: VkVideoEndCodingFlagsKHR,
}
zeroed!(VkVideoEndCodingInfoKHR, sType: 1000023009);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkVideoFormatPropertiesKHR {
    pub sType: VkStructureType,
    pub pNext: *mut c_void,
    pub format: VkFormat,
    pub componentMapping: VkComponentMapping,
    pub imageCreateFlags: VkImageCreateFlags,
    pub imageType: VkImageType,
    pub imageTiling: VkImageTiling,
    pub imageUsageFlags: VkImageUsageFlags,
}
zeroed!(VkVideoFormatPropertiesKHR, sType: 1000023015);

pub type VkVideoCodecOperationFlagBitsKHR = u32;

pub type VkVideoChromaSubsamplingFlagsKHR = u32;

pub type VkVideoComponentBitDepthFlagsKHR = u32;

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkVideoProfileInfoKHR {
    pub sType: VkStructureType,
    pub pNext: *const c_void,
    pub videoCodecOperation: VkVideoCodecOperationFlagBitsKHR,
    pub chromaSubsampling: VkVideoChromaSubsamplingFlagsKHR,
    pub lumaBitDepth: VkVideoComponentBitDepthFlagsKHR,
    pub chromaBitDepth: VkVideoComponentBitDepthFlagsKHR,
}
zeroed!(VkVideoProfileInfoKHR, sType: 1000023000);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkVideoProfileListInfoKHR {
    pub sType: VkStructureType,
    pub pNext: *const c_void,
    pub profileCount: u32,
    pub pProfiles: *const VkVideoProfileInfoKHR,
}
zeroed!(VkVideoProfileListInfoKHR, sType: 1000023013);

pub type VkVideoSessionCreateFlagsKHR = u32;

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkVideoSessionCreateInfoKHR {
    pub sType: VkStructureType,
    pub pNext: *const c_void,
    pub queueFamilyIndex: u32,
    pub flags: VkVideoSessionCreateFlagsKHR,
    pub pVideoProfile: *const VkVideoProfileInfoKHR,
    pub pictureFormat: VkFormat,
    pub maxCodedExtent: VkExtent2D,
    pub referencePictureFormat: VkFormat,
    pub maxDpbSlots: u32,
    pub maxActiveReferencePictures: u32,
    pub pStdHeaderVersion: *const VkExtensionProperties,
}
zeroed!(VkVideoSessionCreateInfoKHR, sType: 1000023005);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkVideoSessionMemoryRequirementsKHR {
    pub sType: VkStructureType,
    pub pNext: *mut c_void,
    pub memoryBindIndex: u32,
    pub memoryRequirements: VkMemoryRequirements,
}
zeroed!(VkVideoSessionMemoryRequirementsKHR, sType: 1000023003);

pub type VkVideoSessionParametersCreateFlagsKHR = u32;

#[repr(C)]
#[derive(Clone, Copy)]
pub struct VkVideoSessionParametersCreateInfoKHR {
    pub sType: VkStructureType,
    pub pNext: *const c_void,
    pub flags: VkVideoSessionParametersCreateFlagsKHR,
    pub videoSessionParametersTemplate: VkVideoSessionParametersKHR,
    pub videoSession: VkVideoSessionKHR,
}
zeroed!(VkVideoSessionParametersCreateInfoKHR, sType: 1000023006);

pub type PFN_vkAllocateCommandBuffers = unsafe extern "system" fn(device: VkDevice, pAllocateInfo: *const VkCommandBufferAllocateInfo, pCommandBuffers: *mut VkCommandBuffer) -> VkResult;

pub type PFN_vkAllocateMemory = unsafe extern "system" fn(device: VkDevice, pAllocateInfo: *const VkMemoryAllocateInfo, pAllocator: *const VkAllocationCallbacks, pMemory: *mut VkDeviceMemory) -> VkResult;

pub type PFN_vkBeginCommandBuffer = unsafe extern "system" fn(commandBuffer: VkCommandBuffer, pBeginInfo: *const VkCommandBufferBeginInfo) -> VkResult;

pub type PFN_vkBindBufferMemory = unsafe extern "system" fn(device: VkDevice, buffer: VkBuffer, memory: VkDeviceMemory, memoryOffset: VkDeviceSize) -> VkResult;

pub type PFN_vkBindImageMemory = unsafe extern "system" fn(device: VkDevice, image: VkImage, memory: VkDeviceMemory, memoryOffset: VkDeviceSize) -> VkResult;

pub type PFN_vkBindVideoSessionMemoryKHR = unsafe extern "system" fn(device: VkDevice, videoSession: VkVideoSessionKHR, bindSessionMemoryInfoCount: u32, pBindSessionMemoryInfos: *const VkBindVideoSessionMemoryInfoKHR) -> VkResult;

pub type PFN_vkCmdBeginQuery = unsafe extern "system" fn(commandBuffer: VkCommandBuffer, queryPool: VkQueryPool, query: u32, flags: VkQueryControlFlags);

pub type PFN_vkCmdBeginVideoCodingKHR = unsafe extern "system" fn(commandBuffer: VkCommandBuffer, pBeginInfo: *const VkVideoBeginCodingInfoKHR);

pub type PFN_vkCmdControlVideoCodingKHR = unsafe extern "system" fn(commandBuffer: VkCommandBuffer, pCodingControlInfo: *const VkVideoCodingControlInfoKHR);

pub type PFN_vkCmdCopyBufferToImage = unsafe extern "system" fn(commandBuffer: VkCommandBuffer, srcBuffer: VkBuffer, dstImage: VkImage, dstImageLayout: VkImageLayout, regionCount: u32, pRegions: *const VkBufferImageCopy);

pub type PFN_vkCmdCopyImage = unsafe extern "system" fn(commandBuffer: VkCommandBuffer, srcImage: VkImage, srcImageLayout: VkImageLayout, dstImage: VkImage, dstImageLayout: VkImageLayout, regionCount: u32, pRegions: *const VkImageCopy);

pub type PFN_vkCmdCopyImageToBuffer = unsafe extern "system" fn(commandBuffer: VkCommandBuffer, srcImage: VkImage, srcImageLayout: VkImageLayout, dstBuffer: VkBuffer, regionCount: u32, pRegions: *const VkBufferImageCopy);

pub type PFN_vkCmdDecodeVideoKHR = unsafe extern "system" fn(commandBuffer: VkCommandBuffer, pDecodeInfo: *const VkVideoDecodeInfoKHR);

pub type PFN_vkCmdEndQuery = unsafe extern "system" fn(commandBuffer: VkCommandBuffer, queryPool: VkQueryPool, query: u32);

pub type PFN_vkCmdEndVideoCodingKHR = unsafe extern "system" fn(commandBuffer: VkCommandBuffer, pEndCodingInfo: *const VkVideoEndCodingInfoKHR);

pub type PFN_vkCmdPipelineBarrier2 = unsafe extern "system" fn(commandBuffer: VkCommandBuffer, pDependencyInfo: *const VkDependencyInfo);

pub type PFN_vkCmdResetQueryPool = unsafe extern "system" fn(commandBuffer: VkCommandBuffer, queryPool: VkQueryPool, firstQuery: u32, queryCount: u32);

pub type PFN_vkCreateBuffer = unsafe extern "system" fn(device: VkDevice, pCreateInfo: *const VkBufferCreateInfo, pAllocator: *const VkAllocationCallbacks, pBuffer: *mut VkBuffer) -> VkResult;

pub type PFN_vkCreateCommandPool = unsafe extern "system" fn(device: VkDevice, pCreateInfo: *const VkCommandPoolCreateInfo, pAllocator: *const VkAllocationCallbacks, pCommandPool: *mut VkCommandPool) -> VkResult;

pub type PFN_vkCreateDebugUtilsMessengerEXT = unsafe extern "system" fn(instance: VkInstance, pCreateInfo: *const VkDebugUtilsMessengerCreateInfoEXT, pAllocator: *const VkAllocationCallbacks, pMessenger: *mut VkDebugUtilsMessengerEXT) -> VkResult;

pub type PFN_vkCreateDevice = unsafe extern "system" fn(physicalDevice: VkPhysicalDevice, pCreateInfo: *const VkDeviceCreateInfo, pAllocator: *const VkAllocationCallbacks, pDevice: *mut VkDevice) -> VkResult;

pub type PFN_vkCreateImage = unsafe extern "system" fn(device: VkDevice, pCreateInfo: *const VkImageCreateInfo, pAllocator: *const VkAllocationCallbacks, pImage: *mut VkImage) -> VkResult;

pub type PFN_vkCreateImageView = unsafe extern "system" fn(device: VkDevice, pCreateInfo: *const VkImageViewCreateInfo, pAllocator: *const VkAllocationCallbacks, pView: *mut VkImageView) -> VkResult;

pub type PFN_vkCreateInstance = unsafe extern "system" fn(pCreateInfo: *const VkInstanceCreateInfo, pAllocator: *const VkAllocationCallbacks, pInstance: *mut VkInstance) -> VkResult;

pub type PFN_vkCreateQueryPool = unsafe extern "system" fn(device: VkDevice, pCreateInfo: *const VkQueryPoolCreateInfo, pAllocator: *const VkAllocationCallbacks, pQueryPool: *mut VkQueryPool) -> VkResult;

pub type PFN_vkCreateSemaphore = unsafe extern "system" fn(device: VkDevice, pCreateInfo: *const VkSemaphoreCreateInfo, pAllocator: *const VkAllocationCallbacks, pSemaphore: *mut VkSemaphore) -> VkResult;

pub type PFN_vkCreateVideoSessionKHR = unsafe extern "system" fn(device: VkDevice, pCreateInfo: *const VkVideoSessionCreateInfoKHR, pAllocator: *const VkAllocationCallbacks, pVideoSession: *mut VkVideoSessionKHR) -> VkResult;

pub type PFN_vkCreateVideoSessionParametersKHR = unsafe extern "system" fn(device: VkDevice, pCreateInfo: *const VkVideoSessionParametersCreateInfoKHR, pAllocator: *const VkAllocationCallbacks, pVideoSessionParameters: *mut VkVideoSessionParametersKHR) -> VkResult;

pub type PFN_vkDestroyBuffer = unsafe extern "system" fn(device: VkDevice, buffer: VkBuffer, pAllocator: *const VkAllocationCallbacks);

pub type PFN_vkDestroyCommandPool = unsafe extern "system" fn(device: VkDevice, commandPool: VkCommandPool, pAllocator: *const VkAllocationCallbacks);

pub type PFN_vkDestroyDebugUtilsMessengerEXT = unsafe extern "system" fn(instance: VkInstance, messenger: VkDebugUtilsMessengerEXT, pAllocator: *const VkAllocationCallbacks);

pub type PFN_vkDestroyDevice = unsafe extern "system" fn(device: VkDevice, pAllocator: *const VkAllocationCallbacks);

pub type PFN_vkDestroyImage = unsafe extern "system" fn(device: VkDevice, image: VkImage, pAllocator: *const VkAllocationCallbacks);

pub type PFN_vkDestroyImageView = unsafe extern "system" fn(device: VkDevice, imageView: VkImageView, pAllocator: *const VkAllocationCallbacks);

pub type PFN_vkDestroyInstance = unsafe extern "system" fn(instance: VkInstance, pAllocator: *const VkAllocationCallbacks);

pub type PFN_vkDestroyQueryPool = unsafe extern "system" fn(device: VkDevice, queryPool: VkQueryPool, pAllocator: *const VkAllocationCallbacks);

pub type PFN_vkDestroySemaphore = unsafe extern "system" fn(device: VkDevice, semaphore: VkSemaphore, pAllocator: *const VkAllocationCallbacks);

pub type PFN_vkDestroyVideoSessionKHR = unsafe extern "system" fn(device: VkDevice, videoSession: VkVideoSessionKHR, pAllocator: *const VkAllocationCallbacks);

pub type PFN_vkDestroyVideoSessionParametersKHR = unsafe extern "system" fn(device: VkDevice, videoSessionParameters: VkVideoSessionParametersKHR, pAllocator: *const VkAllocationCallbacks);

pub type PFN_vkDeviceWaitIdle = unsafe extern "system" fn(device: VkDevice) -> VkResult;

pub type PFN_vkEndCommandBuffer = unsafe extern "system" fn(commandBuffer: VkCommandBuffer) -> VkResult;

pub type PFN_vkEnumerateDeviceExtensionProperties = unsafe extern "system" fn(physicalDevice: VkPhysicalDevice, pLayerName: *const c_char, pPropertyCount: *mut u32, pProperties: *mut VkExtensionProperties) -> VkResult;

pub type PFN_vkEnumeratePhysicalDevices = unsafe extern "system" fn(instance: VkInstance, pPhysicalDeviceCount: *mut u32, pPhysicalDevices: *mut VkPhysicalDevice) -> VkResult;

pub type PFN_vkFreeMemory = unsafe extern "system" fn(device: VkDevice, memory: VkDeviceMemory, pAllocator: *const VkAllocationCallbacks);

pub type PFN_vkGetBufferMemoryRequirements = unsafe extern "system" fn(device: VkDevice, buffer: VkBuffer, pMemoryRequirements: *mut VkMemoryRequirements);

pub type PFN_vkGetDeviceProcAddr = unsafe extern "system" fn(device: VkDevice, pName: *const c_char) -> Option<unsafe extern "system" fn()>;

pub type PFN_vkGetDeviceQueue = unsafe extern "system" fn(device: VkDevice, queueFamilyIndex: u32, queueIndex: u32, pQueue: *mut VkQueue);

pub type PFN_vkGetImageMemoryRequirements = unsafe extern "system" fn(device: VkDevice, image: VkImage, pMemoryRequirements: *mut VkMemoryRequirements);

pub type PFN_vkGetInstanceProcAddr = unsafe extern "system" fn(instance: VkInstance, pName: *const c_char) -> Option<unsafe extern "system" fn()>;

pub type PFN_vkGetMemoryFdKHR = unsafe extern "system" fn(device: VkDevice, pGetFdInfo: *const VkMemoryGetFdInfoKHR, pFd: *mut i32) -> VkResult;

pub type PFN_vkGetPhysicalDeviceExternalSemaphoreProperties = unsafe extern "system" fn(physicalDevice: VkPhysicalDevice, pExternalSemaphoreInfo: *const VkPhysicalDeviceExternalSemaphoreInfo, pExternalSemaphoreProperties: *mut VkExternalSemaphoreProperties);

pub type PFN_vkGetPhysicalDeviceFeatures = unsafe extern "system" fn(physicalDevice: VkPhysicalDevice, pFeatures: *mut VkPhysicalDeviceFeatures);

pub type PFN_vkGetPhysicalDeviceFeatures2 = unsafe extern "system" fn(physicalDevice: VkPhysicalDevice, pFeatures: *mut VkPhysicalDeviceFeatures2);

pub type PFN_vkGetPhysicalDeviceFormatProperties = unsafe extern "system" fn(physicalDevice: VkPhysicalDevice, format: VkFormat, pFormatProperties: *mut VkFormatProperties);

pub type PFN_vkGetPhysicalDeviceFormatProperties2 = unsafe extern "system" fn(physicalDevice: VkPhysicalDevice, format: VkFormat, pFormatProperties: *mut VkFormatProperties2);

pub type PFN_vkGetPhysicalDeviceImageFormatProperties2 = unsafe extern "system" fn(physicalDevice: VkPhysicalDevice, pImageFormatInfo: *const VkPhysicalDeviceImageFormatInfo2, pImageFormatProperties: *mut VkImageFormatProperties2) -> VkResult;

pub type PFN_vkGetPhysicalDeviceMemoryProperties = unsafe extern "system" fn(physicalDevice: VkPhysicalDevice, pMemoryProperties: *mut VkPhysicalDeviceMemoryProperties);

pub type PFN_vkGetPhysicalDeviceMemoryProperties2 = unsafe extern "system" fn(physicalDevice: VkPhysicalDevice, pMemoryProperties: *mut VkPhysicalDeviceMemoryProperties2);

pub type PFN_vkGetPhysicalDeviceProperties = unsafe extern "system" fn(physicalDevice: VkPhysicalDevice, pProperties: *mut VkPhysicalDeviceProperties);

pub type PFN_vkGetPhysicalDeviceProperties2 = unsafe extern "system" fn(physicalDevice: VkPhysicalDevice, pProperties: *mut VkPhysicalDeviceProperties2);

pub type PFN_vkGetPhysicalDeviceQueueFamilyProperties = unsafe extern "system" fn(physicalDevice: VkPhysicalDevice, pQueueFamilyPropertyCount: *mut u32, pQueueFamilyProperties: *mut VkQueueFamilyProperties);

pub type PFN_vkGetPhysicalDeviceQueueFamilyProperties2 = unsafe extern "system" fn(physicalDevice: VkPhysicalDevice, pQueueFamilyPropertyCount: *mut u32, pQueueFamilyProperties: *mut VkQueueFamilyProperties2);

pub type PFN_vkGetPhysicalDeviceVideoCapabilitiesKHR = unsafe extern "system" fn(physicalDevice: VkPhysicalDevice, pVideoProfile: *const VkVideoProfileInfoKHR, pCapabilities: *mut VkVideoCapabilitiesKHR) -> VkResult;

pub type PFN_vkGetPhysicalDeviceVideoFormatPropertiesKHR = unsafe extern "system" fn(physicalDevice: VkPhysicalDevice, pVideoFormatInfo: *const VkPhysicalDeviceVideoFormatInfoKHR, pVideoFormatPropertyCount: *mut u32, pVideoFormatProperties: *mut VkVideoFormatPropertiesKHR) -> VkResult;

pub type VkQueryResultFlags = u32;

pub type PFN_vkGetQueryPoolResults = unsafe extern "system" fn(device: VkDevice, queryPool: VkQueryPool, firstQuery: u32, queryCount: u32, dataSize: usize, pData: *mut c_void, stride: VkDeviceSize, flags: VkQueryResultFlags) -> VkResult;

pub type PFN_vkGetSemaphoreFdKHR = unsafe extern "system" fn(device: VkDevice, pGetFdInfo: *const VkSemaphoreGetFdInfoKHR, pFd: *mut i32) -> VkResult;

pub type PFN_vkGetVideoSessionMemoryRequirementsKHR = unsafe extern "system" fn(device: VkDevice, videoSession: VkVideoSessionKHR, pMemoryRequirementsCount: *mut u32, pMemoryRequirements: *mut VkVideoSessionMemoryRequirementsKHR) -> VkResult;

pub type PFN_vkInvalidateMappedMemoryRanges = unsafe extern "system" fn(device: VkDevice, memoryRangeCount: u32, pMemoryRanges: *const VkMappedMemoryRange) -> VkResult;

pub type VkMemoryMapFlags = u32;

pub type PFN_vkMapMemory = unsafe extern "system" fn(device: VkDevice, memory: VkDeviceMemory, offset: VkDeviceSize, size: VkDeviceSize, flags: VkMemoryMapFlags, ppData: *mut *mut c_void) -> VkResult;

pub type PFN_vkQueueSubmit2 = unsafe extern "system" fn(queue: VkQueue, submitCount: u32, pSubmits: *const VkSubmitInfo2, fence: VkFence) -> VkResult;

pub type PFN_vkWaitSemaphores = unsafe extern "system" fn(device: VkDevice, pWaitInfo: *const VkSemaphoreWaitInfo, timeout: u64) -> VkResult;
