//! The colors of broadcasts to RGB.
use super::Rgba;

/// BT.601 for standard TV, BT.709 for HD. Y goes from 16 to 235.
pub fn rgb(y: u8, cb: u8, cr: u8, alpha: u8, hd: bool) -> Rgba {
    let (kr, kb) = if hd { (0.2126, 0.0722) } else { (0.299, 0.114) };
    let y = (f64::from(y) - 16.0) / 219.0;
    let (cb, cr) = ((f64::from(cb) - 128.0) / 224.0, (f64::from(cr) - 128.0) / 224.0);
    let r = y + 2.0 * (1.0 - kr) * cr;
    let b = y + 2.0 * (1.0 - kb) * cb;
    let g = (y - kr * r - kb * b) / (1.0 - kr - kb);
    let byte = |v: f64| (v * 255.0).round().clamp(0.0, 255.0) as u8;
    [byte(r), byte(g), byte(b), alpha]
}
