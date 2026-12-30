//! Numbers for the GPU drivers, the way they are laid out in memory.

/// Plain numbers without padding between them, so that they can be read and written as bytes.
///
/// # Safety
/// The type must not have padding, and all bit patterns must be valid.
pub unsafe trait Plain: Copy {
    fn zero() -> Self {
        // SAFETY: all bit patterns are valid.
        unsafe { std::mem::zeroed() }
    }

    fn bytes(&self) -> &[u8] {
        // SAFETY: no padding, so every byte has a value.
        unsafe { std::slice::from_raw_parts((self as *const Self).cast(), size_of::<Self>()) }
    }

    fn read(data: &[u8]) -> Option<Self> {
        // SAFETY: the length is right, and the position does not have to be aligned.
        (data.len() == size_of::<Self>()).then(|| unsafe { data.as_ptr().cast::<Self>().read_unaligned() })
    }
}

/// Puts the fields one after the other, the first one lowest: the value and how many bits.
pub fn pack(fields: &[(u32, u32)]) -> u32 {
    let mut at = 0;
    fields.iter().fold(0, |all, &(value, bits)| {
        debug_assert!(value >> bits == 0);
        at += bits;
        all | (value & ((1 << bits) - 1)) << (at - bits)
    })
}

pub fn flags(list: &[bool]) -> u32 {
    list.iter().enumerate().map(|(at, &on)| u32::from(on) << at).sum()
}
