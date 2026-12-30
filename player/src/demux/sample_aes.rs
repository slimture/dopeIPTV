//! HLS SAMPLE-AES in TS and plain audio: only a part of each picture and audio frame is encrypted, so
//! that the container can be read. Follows Apple's description "MPEG-2 Stream Encryption Format for
//! HTTP Live Streaming".
use super::bare;
use super::keys::Secret;
use super::Codec;
use crate::net::aes::Cbc;

/// This is how the table of the stream says that the content is encrypted.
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

/// Each frame: the header and 16 bytes are clear, and the rest is encrypted as far as whole blocks
/// go.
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

/// Where the next NAL starts, after `00 00 01`.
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
        // Zeros before the next start do not belong to the picture.
        let size = data[at..end].iter().rposition(|&b| b != 0).map_or(0, |last| last + 1);
        let nal = &data[at..at + size];
        if size > 48 && matches!(nal[0] & 0x1f, 1 | 5) {
            // The inserted threes were added after the picture was encrypted. Under them are the picture's own,
            // so the result is an ordinary NAL.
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
            // One block of ten is encrypted, but never the last one there is.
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
