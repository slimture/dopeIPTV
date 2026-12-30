mod bilder;
#[path = "../common/kort.rs"]
mod common;
mod direkt;
mod dolby;
mod farger;
mod fart;
mod granser;
mod kodare;
mod konformans;
// Vulkan. On Apple it is VideoToolbox, with its own tests in the library.
#[cfg(not(target_vendor = "apple"))]
#[path = "../gpu/mod.rs"]
mod gpu;
mod kort;
mod skrivare;
mod slump;
mod spelare;
mod tools;
mod tradar;
mod trasigt;
mod vagar;
