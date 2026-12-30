//! Writes bits with a name for each field, so that a stream the tests
//! build themselves can be compared field by field with what FFmpeg reads from it.

#[derive(Default, Clone)]
pub struct Writer {
    pub bytes: Vec<u8>,
    /// Bits written in the last byte.
    used: u32,
    /// Name, value and the position of the first bit, in the order the fields were written.
    pub fields: Vec<(String, i64, usize)>,
}

impl Writer {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn len(&self) -> usize {
        self.bytes.len() * 8 - ((8 - self.used) % 8) as usize
    }

    pub fn aligned(&self) -> bool {
        self.used % 8 == 0
    }

    /// Bits without a name, the top ones first.
    pub fn put(&mut self, value: u64, count: u32) {
        for bit in (0..count).rev() {
            if self.used % 8 == 0 {
                self.bytes.push(0);
                self.used = 0;
            }
            *self.bytes.last_mut().unwrap() |= ((value >> bit & 1) as u8) << (7 - self.used);
            self.used += 1;
        }
    }

    pub fn u(&mut self, name: &str, count: u32, value: u64) {
        assert!(count == 64 || value >> count == 0, "{name}: {value} ryms inte i {count} bitar");
        self.fields.push((name.into(), value as i64, self.len()));
        self.put(value, count);
    }

    pub fn flag(&mut self, name: &str, value: bool) {
        self.u(name, 1, u64::from(value));
    }

    pub fn ue(&mut self, name: &str, value: u32) {
        self.fields.push((name.into(), i64::from(value), self.len()));
        let code = u64::from(value) + 1;
        let length = 64 - code.leading_zeros();
        self.put(0, length - 1);
        self.put(code, length);
    }

    pub fn se(&mut self, name: &str, value: i32) {
        let code = if value > 0 { value as u32 * 2 - 1 } else { value.unsigned_abs() * 2 };
        self.ue(name, code);
        self.fields.last_mut().unwrap().1 = i64::from(value);
    }

    /// rbsp_trailing_bits and byte_alignment: a one and then zeros.
    pub fn trailing(&mut self) {
        self.put(1, 1);
        self.align();
    }

    pub fn align(&mut self) {
        while !self.aligned() {
            self.put(0, 1);
        }
    }

    pub fn append(&mut self, bytes: &[u8]) {
        assert!(self.aligned());
        self.bytes.extend(bytes);
    }
}

/// Emulation prevention bytes where needed (7.4.2), also after zeros at the end.
pub fn escape(payload: &[u8]) -> Vec<u8> {
    let mut out = Vec::with_capacity(payload.len() + 8);
    let mut zeros = 0;
    for &byte in payload {
        if zeros >= 2 && byte <= 3 {
            out.push(3);
            zeros = 0;
        }
        zeros = if byte == 0 { zeros + 1 } else { 0 };
        out.push(byte);
    }
    if payload.last() == Some(&0) {
        out.push(3);
    }
    out
}

/// A NAL unit with header and emulation prevention bytes, without start code.
pub fn nal(kind: u8, temporal: u8, payload: &[u8]) -> Vec<u8> {
    let mut out = vec![kind << 1, temporal + 1];
    out.extend(escape(payload));
    out
}
