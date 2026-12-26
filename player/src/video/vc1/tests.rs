use super::*;

/// Jämna tal som ser slumpade ut.
fn noise(seed: u64) -> impl FnMut() -> u8 {
    let mut state = seed | 1;
    move || {
        state ^= state << 13;
        state ^= state >> 7;
        state ^= state << 17;
        (state >> 32) as u8
    }
}

fn private(rest: &[u8]) -> Vec<u8> {
    [&64u32.to_le_bytes()[..], &48u32.to_le_bytes(), rest].concat()
}

#[test]
fn skrap_i_vanliga_strommar_kraschar_inte() {
    let mut pictures = 0;
    for seed in 0..3000u64 {
        let mut next = noise(seed * 7919 + 1);
        // Simple eller Main, med slumpade val.
        let profile = if seed % 3 == 0 { 0x00 } else { 0x40 };
        let mut decoder = Decoder::new(&private(&[profile | next() & 15, next(), next(), next()]));
        for n in 0..8 {
            let data = (0..2 + usize::from(next())).map(|_| next()).collect::<Vec<_>>();
            decoder.push(&Packet { pts: Some(n * 3000), data: data.into(), ..Packet::default() });
            while decoder.next_picture().is_some() {
                pictures += 1;
            }
        }
        decoder.finish();
    }
    assert!(pictures > 1000, "{pictures}");
}

#[test]
fn skyddet_mot_startkoder_tas_bort() {
    assert_eq!(&*plain(&[1, 0, 0, 3, 1, 0, 0, 3, 9, 0, 0, 3]), &[1, 0, 0, 1, 0, 0, 3, 9, 0, 0]);
    assert!(units(&[]).is_empty());
    let units = units(&[0, 0, 1, 0x0f, 7, 0, 0, 1, 0x0d, 8, 9]);
    assert_eq!(units.iter().map(|u| (u.0, u.1.len())).collect::<Vec<_>>(), [(SEQUENCE, 1), (FRAME, 2)]);
}

/// Bitar i ordning, för huvuden.
fn written(parts: &[(u32, u32)]) -> Vec<u8> {
    let text: String = parts.iter().map(|&(value, size)| format!("{value:0size$b}", size = size as usize)).collect();
    text.as_bytes().chunks(8).map(|c| c.iter().enumerate().fold(0, |v, (n, &b)| v | (b - b'0') << (7 - n))).collect()
}

#[test]
fn skrap_i_advanced_kraschar_inte() {
    let mut pictures = [0; 3];
    for seed in 0..4000u64 {
        let mut next = noise(seed * 104_729 + 1);
        let on = u32::from(next());
        // Profil, nivå, färg, ett skräpfält, storlek, radsprång och resten av.
        let sequence = written(&[(3, 2), (2, 3), (1, 2), (0, 9), (31, 12), (31, 12), (on & 1, 1), (1, 1), (0, 1), (0, 1), (1, 1), (0, 3)]);
        let entry = written(&[(0, 3), (on >> 1 & 1, 1), (on >> 2 & 1, 1), (0, 1), (on >> 3 & 1, 1), (0, 1), (on >> 4 & 1, 1), (on >> 5 & 1, 1), (on >> 6 & 1, 1), (0, 2), (0, 8)]);
        let mut decoder = Decoder::new(&[]);
        for n in 0..8 {
            let mut data = Vec::new();
            if n == 0 {
                data = [&[0, 0, 1, SEQUENCE], &sequence[..], &[0, 0, 1, ENTRY], &entry[..]].concat();
            }
            // Vanlig, hel med radsprång, eller två halvbilder; den första av I.
            let mode = [0x00, 0x80, 0xc0][(seed as usize + n) % 3];
            let first = if n == 0 { [0x60, 0xb0, 0xc0][(seed as usize) % 3] } else { mode | next() & if mode == 0 { 0x7f } else { 0x3f } };
            data.extend([0, 0, 1, FRAME, first]);
            data.extend((0..usize::from(next())).map(|_| next()));
            data.extend([0, 0, 1, if mode == 0xc0 { FIELD } else { SLICE }]);
            data.extend((0..usize::from(next())).map(|_| next()));
            decoder.push(&Packet { pts: Some(n as u64 * 3000), data: data.into(), ..Packet::default() });
            while let Some(p) = decoder.next_picture() {
                assert_eq!((p.format.width, p.format.height), (64, 64));
                pictures[usize::from(!p.progressive)] += 1;
            }
        }
        decoder.finish();
        pictures[2] += usize::from(decoder.next_picture().is_some());
    }
    assert!(pictures.iter().all(|&p| p > 300), "{pictures:?}");
}
