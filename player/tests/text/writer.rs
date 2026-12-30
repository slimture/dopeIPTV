//! Writes subtitle streams from the standards. Written separately, without code from the decoders, so
//! that an error does not cancel itself out.

// Teletext: EN 300 706 and EN 300 472.

pub fn parity(c: u8) -> u8 {
    c | if c.count_ones() % 2 == 0 { 0x80 } else { 0 }
}

/// Hamming 8/4, the table worked out from the formulas in 8.2.
pub fn ham(value: u8) -> u8 {
    [0x15, 0x02, 0x49, 0x5e, 0x64, 0x73, 0x38, 0x2f, 0xd0, 0xc7, 0x8c, 0x9b, 0xa1, 0xb6, 0xfd, 0xea][usize::from(value)]
}

/// Hamming 24/18: 11 bits of data, 5 bits of mode and 7 bits, according to 8.3.
pub fn triplet(address: u32, mode: u32, data: u32) -> [u8; 3] {
    ham24(address | mode << 6 | data << 11)
}

pub fn ham24(value: u32) -> [u8; 3] {
    let mut word = [0u32; 25];
    let mut next = 0;
    for n in 1..=23usize {
        if !n.is_power_of_two() {
            word[n] = value >> next & 1;
            next += 1;
        }
    }
    for test in 0..5 {
        let ones: u32 = (1..=23usize).filter(|n| n >> test & 1 == 1).map(|n| word[n]).sum();
        word[1 << test] = 1 ^ ones & 1;
    }
    word[24] = 1 ^ word[1..24].iter().sum::<u32>() & 1;
    let all = (1..=24).fold(0, |v, n| v | word[n] << (n - 1));
    [all as u8, (all >> 8) as u8, (all >> 16) as u8]
}

#[derive(Clone, Copy, Default)]
pub struct Flags {
    pub erase: bool,
    pub subtitle: bool,
    pub newsflash: bool,
    pub hide_header: bool,
    pub inhibit: bool,
    pub serial: bool,
    /// C12 to C14 as a number.
    pub option: u8,
    pub subcode: u16,
}

fn address(magazine: u8, row: u8) -> [u8; 2] {
    [ham(magazine & 7 | (row & 1) << 3), ham(row >> 1)]
}

pub type Line = [u8; 42];

/// `text` is 32 characters or fewer.
pub fn header(magazine: u8, page: u8, f: Flags, text: &[u8]) -> Line {
    let mut line = [parity(b' '); 42];
    line[..2].copy_from_slice(&address(magazine, 0));
    let s = f.subcode;
    let codes = [
        page & 15,
        page >> 4,
        (s & 15) as u8,
        (s >> 4 & 7) as u8 | u8::from(f.erase) << 3,
        (s >> 8 & 15) as u8,
        (s >> 12 & 3) as u8 | u8::from(f.newsflash) << 2 | u8::from(f.subtitle) << 3,
        u8::from(f.hide_header) | u8::from(f.inhibit) << 3,
        u8::from(f.serial) | (f.option >> 2 & 1) << 1 | (f.option >> 1 & 1) << 2 | (f.option & 1) << 3,
    ];
    for (to, code) in line[2..].iter_mut().zip(codes) {
        *to = ham(code);
    }
    for (to, &c) in line[10..].iter_mut().zip(text) {
        *to = parity(c);
    }
    line
}

pub fn row(magazine: u8, row: u8, text: &[u8]) -> Line {
    let mut line = [parity(b' '); 42];
    line[..2].copy_from_slice(&address(magazine, row));
    for (to, &c) in line[2..].iter_mut().zip(text) {
        *to = parity(c);
    }
    line
}

/// Packets 26, 28 and 29. What is missing is filled with end marks.
pub fn enhancement(magazine: u8, packet: u8, number: u8, triplets: &[[u8; 3]]) -> Line {
    let mut line = [0; 42];
    line[..2].copy_from_slice(&address(magazine, packet));
    line[2] = ham(number);
    let end = triplet(63, 0x1f, 0);
    for n in 0..13 {
        line[3 + 3 * n..][..3].copy_from_slice(triplets.get(n).unwrap_or(&end));
    }
    line
}

/// The content of a PES packet.
pub fn teletext_pes(lines: &[Line]) -> Vec<u8> {
    let mut out = vec![0x10];
    for (n, line) in lines.iter().enumerate() {
        out.extend([3, 0x2c, 0xe0 | (7 + n as u8 % 16), 0xe4]);
        out.extend(line.iter().map(|b| b.reverse_bits()));
    }
    // The rest of the TS packet is filled.
    while (out.len() + 45) % 184 != 0 {
        let left = 184 - (out.len() + 45) % 184;
        if left < 2 {
            out.push(0xff);
            continue;
        }
        let length = (left - 2).min(0x2c);
        out.extend([0xff, length as u8]);
        out.extend(std::iter::repeat_n(0xff, length));
    }
    out
}

// TS: ISO 13818-1.

pub struct Ts {
    counters: std::collections::HashMap<u16, u8>,
    pub data: Vec<u8>,
}

impl Ts {
    /// `streams`: pid, type and descriptions.
    pub fn new(streams: &[(u16, u8, Vec<u8>)]) -> Self {
        let mut ts = Self { counters: Default::default(), data: Vec::new() };
        ts.tables(streams);
        ts
    }

    pub fn tables(&mut self, streams: &[(u16, u8, Vec<u8>)]) {
        self.section(0, 0, &[0, 1, 0xe1, 0]);
        let mut body = vec![0xe1, 1, 0xf0, 0];
        for (pid, kind, info) in streams {
            body.extend([*kind, 0xe0 | (pid >> 8) as u8, *pid as u8, 0xf0, info.len() as u8]);
            body.extend(info);
        }
        self.section(0x100, 2, &body);
    }

    fn section(&mut self, pid: u16, table: u8, body: &[u8]) {
        let length = body.len() + 9;
        let mut s = vec![table, 0xb0 | (length >> 8) as u8, length as u8, 0, 1, 0xc1, 0, 0];
        s.extend(body);
        let crc = s.iter().fold(!0u32, |crc, &b| {
            (0..8).fold(crc ^ u32::from(b) << 24, |c, _| if c >> 31 == 1 { c << 1 ^ 0x04c1_1db7 } else { c << 1 })
        });
        s.extend(crc.to_be_bytes());
        s.insert(0, 0);
        self.packets(pid, &s, true);
    }

    pub fn pes(&mut self, pid: u16, pts: u64, body: &[u8]) {
        let length = body.len() + 8;
        let mut pes = vec![0, 0, 1, 0xbd, (length >> 8) as u8, length as u8, 0x84, 0x80, 5];
        pes.extend([
            0x21 | (pts >> 29) as u8 & 0x0e,
            (pts >> 22) as u8,
            (pts >> 14) as u8 | 1,
            (pts >> 7) as u8,
            (pts << 1) as u8 | 1,
        ]);
        pes.extend(body);
        self.packets(pid, &pes, false);
    }

    fn packets(&mut self, pid: u16, data: &[u8], table: bool) {
        for (n, part) in data.chunks(184).enumerate() {
            let counter = self.counters.entry(pid).or_insert(15);
            *counter = (*counter + 1) & 15;
            let start = if n == 0 { 0x40 } else { 0 };
            let pad = 184 - part.len();
            let control = if pad > 0 && !table { 0x30 } else { 0x10 };
            self.data.extend([0x47, start | (pid >> 8) as u8, pid as u8, control | *counter]);
            if pad > 0 && !table {
                self.data.push(pad as u8 - 1);
                if pad > 1 {
                    self.data.push(0);
                    self.data.extend(std::iter::repeat_n(0xff, pad - 2));
                }
            }
            self.data.extend(part);
            if table {
                self.data.extend(std::iter::repeat_n(0xff, pad));
            }
        }
    }
}

// DVB subtitles: EN 300 743.

pub fn segment(kind: u8, page: u16, body: &[u8]) -> Vec<u8> {
    [&[0x0f, kind][..], &page.to_be_bytes(), &(body.len() as u16).to_be_bytes(), body].concat()
}

/// A page: limit in seconds, state and regions with places.
pub fn composition(page: u16, timeout: u8, state: u8, regions: &[(u8, u16, u16)]) -> Vec<u8> {
    let mut body = vec![timeout, state << 2];
    for (id, x, y) in regions {
        body.extend([*id, 0xff]);
        body.extend(x.to_be_bytes());
        body.extend(y.to_be_bytes());
    }
    segment(0x10, page, &body)
}

#[derive(Clone)]
pub struct Region {
    pub id: u8,
    pub width: u16,
    pub height: u16,
    /// 2, 4 or 8 bits.
    pub depth: u8,
    pub clut: u8,
    pub fill: Option<u8>,
    pub objects: Vec<(u16, u16, u16)>,
}

impl Region {
    pub fn write(&self, page: u16) -> Vec<u8> {
        let mut body = vec![self.id, if self.fill.is_some() { 8 } else { 0 }];
        body.extend(self.width.to_be_bytes());
        body.extend(self.height.to_be_bytes());
        let depth = self.depth.trailing_zeros() as u8;
        let color = self.fill.unwrap_or(0);
        body.extend([depth << 5 | depth << 2, self.clut, color, color << 4 | (color & 3) << 2]);
        for (id, x, y) in &self.objects {
            body.extend(id.to_be_bytes());
            body.extend(x.to_be_bytes());
            body.extend(y.to_be_bytes());
        }
        segment(0x11, page, &body)
    }
}

/// Colors: number, Y, Cr, Cb and transparency, for one of the sizes.
pub fn clut(page: u16, id: u8, depth: u8, full: bool, colors: &[(u8, [u8; 4])]) -> Vec<u8> {
    let mut body = vec![id, 0];
    let which = [0x80, 0x40, 0x20][depth.trailing_zeros() as usize - 1];
    for (n, [y, cr, cb, t]) in colors {
        body.extend([*n, which | u8::from(full)]);
        if full {
            body.extend([y, cr, cb, t]);
        } else {
            let word = u16::from(y >> 2) << 10 | u16::from(cr >> 4) << 6 | u16::from(cb >> 4) << 2 | u16::from(t >> 6);
            body.extend(word.to_be_bytes());
        }
    }
    segment(0x12, page, &body)
}

/// A picture with one color per pixel, packed with `depth` bits. Can start each field with a table for
/// the colors.
pub fn object(page: u16, id: u16, width: usize, dots: &[u8], depth: u8, map: &[u8], keep_one: bool) -> Vec<u8> {
    let lines: Vec<&[u8]> = dots.chunks(width).collect();
    let mut fields = [map.to_vec(), map.to_vec()];
    for (n, line) in lines.iter().enumerate() {
        fields[n % 2].extend(pack(line, depth));
        fields[n % 2].push(0xf0);
    }
    if lines[0..].chunks(2).all(|p| p.len() == 2 && p[0] == p[1]) {
        fields[1].clear(); // The second half is like the first.
    }
    let mut body = id.to_be_bytes().to_vec();
    body.push(if keep_one { 2 } else { 0 });
    body.extend((fields[0].len() as u16).to_be_bytes());
    body.extend((fields[1].len() as u16).to_be_bytes());
    body.extend(fields.concat());
    if body.len() % 2 == 1 {
        body.push(0);
    }
    segment(0x13, page, &body)
}

struct Bits(Vec<u8>, usize);

impl Bits {
    fn put(&mut self, value: usize, count: usize) {
        for n in (0..count).rev() {
            if self.1.is_multiple_of(8) {
                self.0.push(0);
            }
            *self.0.last_mut().unwrap() |= ((value >> n & 1) as u8) << (7 - self.1 % 8);
            self.1 += 1;
        }
    }
}

/// A row with the codes in 7.2.5.2. All lengths that exist are used.
fn pack(line: &[u8], depth: u8) -> Vec<u8> {
    let mut b = Bits(vec![0x0f + depth.trailing_zeros() as u8], 8);
    let mut at = 0;
    while at < line.len() {
        let color = usize::from(line[at]);
        let run = line[at..].iter().take_while(|&&c| c == line[at]).count();
        let used = match depth {
            2 => match run {
                29.. => {
                    let n = run.min(284);
                    b.put(0b000011, 6);
                    b.put(n - 29, 8);
                    b.put(color, 2);
                    n
                }
                12.. => {
                    let n = run.min(27);
                    b.put(0b000010, 6);
                    b.put(n - 12, 4);
                    b.put(color, 2);
                    n
                }
                3.. => {
                    let n = run.min(10);
                    b.put(0b001, 3);
                    b.put(n - 3, 3);
                    b.put(color, 2);
                    n
                }
                2 if color == 0 => {
                    b.put(0b000001, 6);
                    2
                }
                _ if color == 0 => {
                    b.put(0b0001, 4);
                    1
                }
                _ => {
                    b.put(color, 2);
                    1
                }
            },
            4 => match run {
                25.. => {
                    let n = run.min(280);
                    b.put(0b0000_1111, 8);
                    b.put(n - 25, 8);
                    b.put(color, 4);
                    n
                }
                9.. => {
                    let n = run.min(24);
                    b.put(0b0000_1110, 8);
                    b.put(n - 9, 4);
                    b.put(color, 4);
                    n
                }
                3.. if color == 0 => {
                    b.put(run - 2, 8);
                    run
                }
                4.. => {
                    let n = run.min(7);
                    b.put(0b0000_10, 6);
                    b.put(n - 4, 2);
                    b.put(color, 4);
                    n
                }
                2 if color == 0 => {
                    b.put(0b0000_1101, 8);
                    2
                }
                _ if color == 0 => {
                    b.put(0b0000_1100, 8);
                    1
                }
                _ => {
                    b.put(color, 4);
                    1
                }
            },
            _ => {
                let n = run.min(127);
                if color == 0 {
                    b.put(n, 16);
                    n
                } else if n >= 3 {
                    b.put(0x80 | n, 16);
                    b.put(color, 8);
                    n
                } else {
                    b.put(color, 8);
                    1
                }
            }
        };
        at += used;
    }
    b.put(0, [0, 6, 8, 16][depth.trailing_zeros() as usize]);
    b.0
}

pub fn dvb_pes(segments: &[Vec<u8>]) -> Vec<u8> {
    [&[0x20, 0][..], &segments.concat(), &[0xff]].concat()
}
