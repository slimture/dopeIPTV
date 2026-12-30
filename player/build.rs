//! Builds the AV1 kernels for x86-64 a second time, for processors without AVX2.
//!
//! The kernels in `src/video/av1/*_x86.rs` are written with AVX2. Here a copy is made
//! of each file where AVX2 is replaced by SSE4.1 and the instructions are taken from
//! `m256.rs`, which makes them from two registers of 128 bits. The code then exists in only
//! one place, and the two paths cannot drift apart.
use std::path::Path;
use std::{env, fs};

/// The files in src/video/av1, without extension, and what the copy is called.
const FILES: [(&str, &str); 12] = [
    ("cdef_x86", "cdef_sse"),
    ("grain_x86", "grain_sse"),
    ("inter_x86", "inter_sse"),
    ("intra_x86", "intra_sse"),
    ("itx_simd", "itx_simd_sse"),
    ("itx_x86", "itx_sse"),
    ("lf_simd", "lf_simd_sse"),
    ("lf_x86", "lf_sse"),
    ("lr_x86", "lr_sse"),
    ("motion_x86", "motion_sse"),
    ("superres_x86", "superres_sse"),
    ("warp_x86", "warp_sse"),
];

fn main() {
    println!("cargo::rerun-if-changed=build.rs");
    let out = env::var("OUT_DIR").expect("cargo sätter OUT_DIR");
    for (from, to) in FILES {
        let path = format!("src/video/av1/{from}.rs");
        println!("cargo::rerun-if-changed={path}");
        let text = fs::read_to_string(&path).unwrap_or_else(|e| panic!("{path}: {e}"));
        let mut text = text
            // The file is included with include!, where module documentation is not allowed.
            .replace("//!", "//")
            .replace("\"avx2\"", "\"sse4.1\"")
            .replace("std::arch::x86_64::", "crate::video::av1::m256::")
            .replace("Level::Avx2", "Level::Sse41");
        for (inner, copy) in FILES {
            let file = format!("#[path = \"{inner}.rs\"]\nmod arch;");
            text = text.replace(&file, &format!("mod arch {{ include!(concat!(env!(\"OUT_DIR\"), \"/{copy}.rs\")); }}"));
        }
        fs::write(Path::new(&out).join(format!("{to}.rs")), text).expect("OUT_DIR går att skriva i");
    }
}
