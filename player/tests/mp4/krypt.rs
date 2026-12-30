//! ClearKey. ffmpeg's own decryption is the reference for the files being made right.
use super::cenc::{BITS, KEY, KID, OTHER, PLAYREADY, WIDEVINE, bytes, convert, lock, pssh, rename, repair, within_head};
use super::{film, play};
use crate::common::{Temp, ffmpeg};
use dopeplayer::demux::keys::Keys;
use dopeplayer::demux::{Codec, Demuxer, Packet, mp4::Mp4Demuxer};
use dopeplayer::protect::{System, Vault};

fn open(data: &[u8], keys: &str) -> (Mp4Demuxer, Vec<Packet>) {
    let mut demuxer = Mp4Demuxer::new();
    demuxer.keys(&Keys::parse(keys).unwrap(), None);
    let packets = play(&mut demuxer, data, 5000).packets;
    (demuxer, packets)
}

fn same(name: &str, ours: &[Packet], plain: &[Packet]) {
    assert_eq!(ours.len(), plain.len(), "{name}");
    for (n, (a, b)) in ours.iter().zip(plain).enumerate() {
        assert_eq!((a.track, a.pts, a.keyframe, a.discontinuity, a.data.len()), (b.track, b.pts, b.keyframe, b.discontinuity, b.data.len()), "{name}: paket {n}");
        assert!(a.data == b.data, "{name}: innehållet i paket {n}");
    }
}

#[test]
fn alla_fyra_lasen() {
    let plain = film("krypt.mp4", &format!("-map 0 -map 1 -c:v libx264 -preset veryfast -g 25 -bf 2 -c:a aac {BITS}"));
    let (_, want) = open(&plain.read(), "");
    let one = repair(&lock(&plain, "krypt-cenc.mp4", BITS).read());
    assert_ne!(open(&one, KEY).1[0].data, [], "något kommer");
    let keys = format!("{KID}:{KEY}");
    same("cenc", &open(&one, &keys).1, &want);
    let sums = |path: &str, map: &str, key: bool| {
        let key: &[&str] = if key { &["-decryption_key", KEY] } else { &[] };
        ffmpeg(&[key, &["-i", path, "-map", map, "-c", "copy", "-f", "framemd5"]].concat(), &[])
    };
    for (scheme, fixed) in [(b"cens", false), (b"cbc1", false), (b"cbcs", false), (b"cbcs", true)] {
        let name = format!("{} {fixed}", std::str::from_utf8(scheme).unwrap());
        let data = convert(&one, scheme, fixed);
        let file = Temp::with(&format!("krypt-{name}.mp4"), &data);
        // In sound with `cens` ffmpeg also encrypts the end, which should be clear (ISO 23001-7, 9.7).
        let map = if scheme == b"cens" { "0:v" } else { "0" };
        assert!(sums(&file.0, map, true) == sums(&plain.0, map, false), "{name}: ffmpeg");
        same(&name, &open(&data, &keys).1, &want);
    }
}

#[test]
fn vanliga_filer_och_fel_nyckel() {
    for (name, args) in [
        ("krypt-hel.mp4", "-map 0 -map 1 -c:v libx264 -preset veryfast -c:a aac"),
        ("krypt.m4a", "-map 1 -c:a aac"),
    ] {
        let plain = film(name, args);
        let data = lock(&plain, &format!("last-{name}"), "").read();
        let (_, want) = open(&plain.read(), "");
        for keys in [KEY.to_string(), format!("{KEY}:{KEY},{KID}:{KEY}")] {
            let (demuxer, packets) = open(&data, &keys);
            assert_eq!(demuxer.error(), None);
            same(name, &packets, &want);
        }
        let (demuxer, packets) = open(&data, &format!("{KEY}:{KID}"));
        let error = demuxer.error().unwrap();
        assert!(packets.is_empty() && error.ends_with("the key does not fit"), "{error}");
        assert!(demuxer.tracks().iter().all(|t| matches!(t.codec, Codec::Unknown(_))));
        assert!(!format!("{error}{:?}", Keys::parse(KEY)).contains(&KEY[..4]), "nyckeln syns");
    }
}

/// The protection is visible without anything being possible to decrypt: the systems, and the keys the
/// tracks need.
#[test]
fn skydden_i_huvudet() {
    let plain = film("krypt-pssh.mp4", &format!("-t 1 -map 0 -map 1 -c:v libx264 -preset veryfast -c:a aac {BITS}"));
    let one = repair(&lock(&plain, "krypt-pssh-cenc.mp4", BITS).read());
    let data = within_head(&rename(&one, 1, OTHER), &[pssh(WIDEVINE), pssh(PLAYREADY)].concat());
    let vault = Vault::default();
    let mut demuxer = Mp4Demuxer::new();
    demuxer.keys(&Keys::default().within(&vault), None);
    demuxer.push(&data);
    let found = vault.protections();
    let of = |system| found.iter().find(|p| p.system == system).unwrap();
    assert_eq!((found.len(), of(System::Widevine).pssh.clone()), (3, pssh(WIDEVINE)));
    assert_eq!(of(System::Common).ids, [bytes(KID), bytes(OTHER)]);
}

/// Broken encryption may give anything except a crash or much memory.
#[test]
fn trasiga_las() {
    let plain = film("krypt-trasig.mp4", &format!("-t 1 -map 0 -map 1 -c:v libx264 -preset veryfast -c:a aac {BITS}"));
    let one = repair(&lock(&plain, "krypt-trasig-cenc.mp4", BITS).read());
    let whole = [one.clone(), convert(&one, b"cbcs", true), convert(&one, b"cbc1", false)];
    let mut random = 1u64;
    let mut next = |below: usize| {
        random = random.wrapping_mul(6_364_136_223_846_793_005).wrapping_add(1_442_695_040_888_963_407);
        (random >> 33) as usize % below
    };
    for round in 0..600 {
        let mut data = whole[round % 3].clone();
        let heads: Vec<usize> = (0..data.len() - 4)
            .filter(|&at| [&b"senc"[..], b"tenc", b"saiz", b"saio", b"schm"].contains(&&data[at..at + 4]))
            .collect();
        for _ in 0..1 + next(4) {
            let at = heads[next(heads.len())] + next(60);
            data[at] = [0, 0xff, 0x7f, next(256) as u8][next(4)];
        }
        open(&data, KEY);
    }
}
