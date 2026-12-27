//! Tal till grafikkortens drivrutiner, så som de ligger i minnet.

/// Rena tal utan luft emellan, så att de kan läsas och skrivas som byte.
///
/// # Safety
/// Typen får inte ha luft, och alla bitmönster ska vara giltiga.
pub unsafe trait Plain: Copy {
    fn zero() -> Self {
        // SAFETY: alla bitmönster är giltiga.
        unsafe { std::mem::zeroed() }
    }

    fn bytes(&self) -> &[u8] {
        // SAFETY: ingen luft, så varje byte har ett värde.
        unsafe { std::slice::from_raw_parts((self as *const Self).cast(), size_of::<Self>()) }
    }

    fn read(data: &[u8]) -> Option<Self> {
        // SAFETY: längden stämmer, och läget behöver inte vara jämnt.
        (data.len() == size_of::<Self>()).then(|| unsafe { data.as_ptr().cast::<Self>().read_unaligned() })
    }
}

/// Lägger fälten efter varandra, det första lägst: värdet och hur många bitar.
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
