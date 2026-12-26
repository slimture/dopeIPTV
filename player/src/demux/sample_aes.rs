//! HLS SAMPLE-AES i TS och rent ljud: bara en del av varje bild och ljudram är
//! låst, så att förpackningen går att läsa. Efter Apples beskrivning "MPEG-2
//! Stream Encryption Format for HTTP Live Streaming".
use super::bare;
use super::keys::Secret;
use super::Codec;
use crate::net::aes::Cbc;

/// Så här står det i strömmens tabell att innehållet är låst.
pub fn stream_type(kind: u8) -> u8 {
    match kind {
        0xdb => 0x1b,
        0xcf => 0x0f,
        0xc1 => 0x81,
        0xc2 => 0x87,
        other => other,
    }
}

pub fn open(codec: Codec, secret: &Secret, data: &mut Vec<u8>) {
    match codec {
        Codec::H264 => *data = pictures(secret, data),
        Codec::Aac | Codec::Ac3 | Codec::Eac3 => sound(secret, data),
        _ => {}
    }
}

/// Varje ram: huvudet och 16 bytes är öppna, och resten så långt hela block räcker.
fn sound(secret: &Secret, data: &mut [u8]) {
    let mut left = data;
    while let Some(frame) = bare::frame(left) {
        let header = match (frame.codec, left[1] & 1) {
            (Codec::Aac, 0) => 9,
            (Codec::Aac, _) => 7,
            _ => 0,
        };
        let Some((this, rest)) = left.split_at_mut_checked(frame.size) else { return };
        if let Some(locked) = this.get_mut(header + 16..) {
            Cbc::new(&secret.key, secret.iv).decrypt(locked);
        }
        left = rest;
    }
}

/// Var nästa NAL börjar, efter `00 00 01`.
fn next_start(data: &[u8], from: usize) -> Option<usize> {
    data.get(from..)?.windows(3).position(|w| w == [0, 0, 1]).map(|at| from + at + 3)
}

fn pictures(secret: &Secret, data: &[u8]) -> Vec<u8> {
    let mut out = Vec::with_capacity(data.len());
    let mut at = next_start(data, 0).unwrap_or(data.len());
    out.extend_from_slice(&data[..at]);
    while at < data.len() {
        let next = next_start(data, at);
        let end = next.map_or(data.len(), |n| n - 3);
        // Nollor före nästa början hör inte till bilden.
        let size = data[at..end].iter().rposition(|&b| b != 0).map_or(0, |last| last + 1);
        let nal = &data[at..at + size];
        if size > 48 && matches!(nal[0] & 0x1f, 1 | 5) {
            // De inskjutna treorna lades till efter att bilden låstes. Under dem
            // ligger bildens egna, så resultatet är en vanlig NAL.
            let begin = out.len();
            let mut zeros = 0;
            for &byte in nal {
                if zeros >= 2 && byte == 3 {
                    zeros = 0;
                    continue;
                }
                zeros = if byte == 0 { zeros + 1 } else { 0 };
                out.push(byte);
            }
            let mut cbc = Cbc::new(&secret.key, secret.iv);
            let mut place = begin + 32;
            // Ett block av tio är låst, men aldrig det sista som finns.
            while out.len() > place + 16 {
                cbc.decrypt(&mut out[place..place + 16]);
                place += 160;
            }
        } else {
            out.extend_from_slice(nal);
        }
        let after = next.unwrap_or(data.len());
        out.extend_from_slice(&data[at + size..after]);
        at = after;
    }
    out
}
