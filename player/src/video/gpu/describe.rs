//! Vad datorns grafikkort klarar, att läsa för en människa. Det råa är med, så att
//! det går att förstå ett fel på ett kort som vi inte har.
use std::fmt::Write;

use super::device::{Instance, Profile, Res, USAGE_BOTH, USAGE_DPB, USAGE_OUT, loader, text};
use super::vk::*;
use crate::video::card::Codec;

/// Det som behövs för att visa bilden utan omväg genom minnet.
const SHOW: [&str; 4] = ["VK_KHR_external_memory_fd", "VK_KHR_external_semaphore_fd", "VK_EXT_external_memory_dma_buf", "VK_EXT_image_drm_format_modifier"];

fn profiles() -> [(&'static str, Profile); 11] {
    let h264 = |idc, interlaced| Profile { codec: Codec::H264, idc: idc as u32, depth: 8, interlaced, grain: false };
    let hevc = |idc, depth| Profile { codec: Codec::Hevc, idc: idc as u32, depth, interlaced: false, grain: false };
    let vp9 = |idc, depth| Profile { codec: Codec::Vp9, idc: idc as u32, depth, interlaced: false, grain: false };
    let av1 = |depth, grain| Profile { codec: Codec::Av1, idc: STD_VIDEO_AV1_PROFILE_MAIN as u32, depth, interlaced: false, grain };
    [
        ("H.264 Baseline", h264(STD_VIDEO_H264_PROFILE_IDC_BASELINE, false)),
        ("H.264 Main", h264(STD_VIDEO_H264_PROFILE_IDC_MAIN, false)),
        ("H.264 High", h264(STD_VIDEO_H264_PROFILE_IDC_HIGH, false)),
        ("H.264 High med fält", h264(STD_VIDEO_H264_PROFILE_IDC_HIGH, true)),
        ("HEVC Main", hevc(STD_VIDEO_H265_PROFILE_IDC_MAIN, 8)),
        ("HEVC Main 10", hevc(STD_VIDEO_H265_PROFILE_IDC_MAIN_10, 10)),
        ("VP9 profil 0", vp9(STD_VIDEO_VP9_PROFILE_0, 8)),
        ("VP9 profil 2", vp9(STD_VIDEO_VP9_PROFILE_2, 10)),
        ("AV1 Main", av1(8, false)),
        ("AV1 Main, 10 bitar", av1(10, false)),
        ("AV1 Main, 10 bitar med filmkorn", av1(10, true)),
    ]
}

/// Nivån som i strömmen, till exempel 5.1.
fn level(codec: Codec, index: u32) -> &'static str {
    let names: &[&str] = match codec {
        Codec::H264 => &["1.0", "1.1", "1.2", "1.3", "2.0", "2.1", "2.2", "3.0", "3.1", "3.2", "4.0", "4.1", "4.2", "5.0", "5.1", "5.2", "6.0", "6.1", "6.2"],
        Codec::Hevc => &["1.0", "2.0", "2.1", "3.0", "3.1", "4.0", "4.1", "5.0", "5.1", "5.2", "6.0", "6.1", "6.2"],
        Codec::Vp9 => &["1.0", "1.1", "2.0", "2.1", "3.0", "3.1", "4.0", "4.1", "5.0", "5.1", "5.2", "6.0", "6.1", "6.2"],
        Codec::Av1 => &[
            "2.0", "2.1", "2.2", "2.3", "3.0", "3.1", "3.2", "3.3", "4.0", "4.1", "4.2", "4.3", "5.0", "5.1", "5.2", "5.3", "6.0", "6.1", "6.2", "6.3", "7.0", "7.1", "7.2", "7.3",
        ],
    };
    names.get(index as usize).unwrap_or(&"okänd")
}

pub fn describe() -> String {
    describe_from(loader()).unwrap_or_else(|e| format!("{}\n", e.why()))
}

/// Genom en annan drivrutin, för proven.
#[doc(hidden)]
pub fn describe_from(get: Res<PFN_vkGetInstanceProcAddr>) -> Res<String> {
    let instance = Instance::new(get?)?;
    let mut out = String::new();
    // Att skriva till en sträng går alltid.
    for card in instance.cards()? {
        let (a, b, c) = card.api;
        let _ = writeln!(out, "{} (drivrutin {}, Vulkan {a}.{b}.{c})", card.name, card.driver);
        for (i, (family, (codecs, status))) in instance.families(card.handle).iter().enumerate() {
            let size = family.minImageTransferGranularity;
            let _ = writeln!(out, "  kö {i}: {:#x}, {} st, rutor {}x{}, avkodar {codecs:#x}, säger hur det gick: {status}", family.queueFlags, family.queueCount, size.width, size.height);
        }
        let memory = instance.memory(card.handle);
        let kinds: Vec<String> = memory.memoryTypes.iter().take(memory.memoryTypeCount as usize).map(|t| format!("{:#x}", t.propertyFlags)).collect();
        let _ = writeln!(out, "  minnestyper: {}", kinds.join(" "));
        let extensions: Vec<String> = instance.extensions(card.handle).iter().map(|e| text(&e.extensionName)).collect();
        let video: Vec<&str> = extensions.iter().map(String::as_str).filter(|e| e.contains("video")).collect();
        let _ = writeln!(out, "  tillägg för video: {}", video.join(" "));
        for name in SHOW {
            let _ = writeln!(out, "  {name}: {}", if extensions.iter().any(|e| e == name) { "ja" } else { "nej" });
        }
        if let Some(missing) = &card.missing {
            let _ = writeln!(out, "  går inte att använda: saknar {missing}");
            continue;
        }
        let _ = writeln!(out, "  vi avkodar i kö {:?} och kopierar i kö {:?}", card.decode.map(|d| d.0), card.copy);
        for (name, profile) in profiles() {
            if !card.codecs.contains(&profile.codec) {
                let _ = writeln!(out, "  {name}: nej");
                continue;
            }
            match instance.caps(card.handle, &profile) {
                Ok(c) => {
                    let _ = writeln!(
                        out,
                        "  {name}: {}x{} till {}x{}, nivå {}, {} platser, {} referenser, {}, {}",
                        c.min.0,
                        c.min.1,
                        c.max.0,
                        c.max.1,
                        level(profile.codec, c.max_level),
                        c.max_slots,
                        c.max_active,
                        if c.coincide { "visas ur bildminnet" } else { "egen bild att visa" },
                        if c.separate { "fria bilder" } else { "en bild med lager" }
                    );
                    let (x, y) = c.granularity;
                    let _ = writeln!(out, "    flaggor {:#x} {:#x}, rutor {x}x{y}, strömmen {}/{}", c.flags.0, c.flags.1, c.offset_alignment, c.size_alignment);
                }
                Err(e) => {
                    let _ = writeln!(out, "  {name}: nej ({})", e.why());
                }
            }
            for (what, usage) in [("båda", USAGE_BOTH), ("bildminne", USAGE_DPB), ("visning", USAGE_OUT)] {
                let list = match instance.formats(card.handle, &profile, usage) {
                    Ok(list) => list.iter().map(|f| format!("{} användning {:#x} läge {} flaggor {:#x}", f.format, f.imageUsageFlags, f.imageTiling, f.imageCreateFlags)).collect::<Vec<_>>().join("; "),
                    Err(e) => e.why().into(),
                };
                let _ = writeln!(out, "    format för {what}: {list}");
            }
        }
    }
    if out.is_empty() { Err("Vulkan hittar inget grafikkort".into()) } else { Ok(out) }
}
