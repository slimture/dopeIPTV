//! Bygger AV1-kärnorna för x86-64 en gång till för processorer utan AVX2.
//!
//! Kärnorna i `src/video/av1/*_x86.rs` är skrivna med AVX2. Här görs en kopia
//! av varje fil där AVX2 är bytt mot SSE4.1 och instruktionerna tas ur
//! `m256.rs`, som gör dem av två register om 128 bitar. Koden finns då bara
//! på ett ställe, och de två vägarna kan inte glida isär.
use std::path::Path;
use std::{env, fs};

/// Filerna i src/video/av1, utan ändelse, och vad kopian heter.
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
            // Filen läggs in med include!, där moduldokumentation inte får stå.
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
