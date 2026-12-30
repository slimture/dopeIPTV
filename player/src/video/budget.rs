//! How much memory a decoder may take for pictures. A stream can ask for far more than
//! it shows: sixteen references in 8K with full color are several gigabytes out of a few kilobytes.
use std::sync::Arc;
use std::sync::atomic::{AtomicUsize, Ordering};

/// Phones and TV boxes have 2 to 4 GB for everything, and the system stops an app that takes
/// too much. 4K in 10 bits took 320 to 550 MB in the test (see docs/ide.md). A 32-bit
/// program cannot reach more than that anywhere else either.
const SMALL: bool = cfg!(any(target_os = "android", target_os = "ios", target_os = "tvos", target_pointer_width = "32"));

/// How many bytes the pictures may take when nobody has said otherwise.
pub const USUAL: usize = if SMALL { 768 << 20 } else { 3 << 30 };

/// The error for a picture that does not fit.
pub const TOO_MUCH: &str = "the picture needs more memory than the decoder may take";

/// The largest picture that is accepted, in luma pixels: 8192x4352, level 6 in HEVC.
pub const MAX_AREA: usize = 35_651_584;

/// Does any decoder accept pictures this large?
pub fn is_size(width: usize, height: usize) -> bool {
    width > 0 && height > 0 && width.saturating_mul(height) <= MAX_AREA
}

/// How many bytes are lent out right now, for one decoder.
#[derive(Clone, Default)]
pub struct Ledger(Arc<AtomicUsize>);

impl Ledger {
    pub fn bytes(&self) -> usize {
        self.0.load(Ordering::Acquire)
    }

    /// Records `bytes` until the returned value is dropped.
    pub fn charge(&self, bytes: usize) -> Charge {
        self.0.fetch_add(bytes, Ordering::AcqRel);
        Charge { ledger: self.clone(), bytes }
    }
}

/// An entry in the ledger.
pub struct Charge {
    ledger: Ledger,
    bytes: usize,
}

impl Drop for Charge {
    fn drop(&mut self) {
        self.ledger.0.fetch_sub(self.bytes, Ordering::AcqRel);
    }
}

/// What a decoder may take, and how it has gone. From two thirds of it fewer pictures are
/// decoded at the same time, and a picture that still does not fit is not decoded.
#[derive(Clone)]
pub struct Budget {
    pub most: usize,
    /// The pictures that somebody holds: the references, those being decoded and those waiting to
    /// be shown or being shown.
    pub lent: Ledger,
    /// Pictures that did not fit.
    pub refused: u64,
}

impl Default for Budget {
    fn default() -> Self {
        Self::new(USUAL)
    }
}

impl Budget {
    pub fn new(most: usize) -> Self {
        Self { most, lent: Ledger::default(), refused: 0 }
    }

    /// Makes sure that `need` more bytes fit, if necessary by waiting for pictures in
    /// progress. `fewer` waits until one of them is finished, and is false when there are already at
    /// most as many as it was told. `shrink` releases what is free down to that many bytes.
    pub fn make_room(&self, need: usize, mut fewer: impl FnMut(usize) -> bool, shrink: impl FnOnce(usize)) -> Result<(), &'static str> {
        let roomy = self.most / 3 * 2;
        let over = |limit: usize| self.lent.bytes().saturating_add(need) > limit;
        // One picture may be in progress next to the new one as long as possible, so that the threads
        // have work also when one picture is not enough for all of them.
        while over(roomy) && fewer(1) {}
        while over(self.most) && fewer(0) {}
        // What is free counts toward the same space.
        shrink(roomy.saturating_sub(self.lent.bytes()));
        if over(self.most) { Err(TOO_MUCH) } else { Ok(()) }
    }
}

/// Releases the oldest free ones until at most `most` bytes are left. Gives how many are left.
pub fn shrink<T>(free: &mut Vec<T>, most: usize, size: impl Fn(&T) -> usize) -> usize {
    let mut bytes: usize = free.iter().map(&size).sum();
    let mut gone = 0;
    while bytes > most && gone < free.len() {
        bytes -= size(&free[gone]);
        gone += 1;
    }
    free.drain(..gone);
    bytes
}

/// Free picture memories, for the next picture. The one that came back last is given out first,
/// so the oldest are the ones that are not needed.
pub struct Shelf<T> {
    pub free: Vec<T>,
    /// The fewest that have been left since the last look, and how many have been taken since then.
    least: usize,
    taken: u32,
}

impl<T> Default for Shelf<T> {
    fn default() -> Self {
        Self { free: Vec::new(), least: usize::MAX, taken: 0 }
    }
}

impl<T> Shelf<T> {
    /// No more than this are kept. The decoder never has more pictures than it needs at the same
    /// time, so this is only for streams that ask for unusually many. With a lower number the
    /// memory is released and fetched again all the time, and the system's allocator is left with
    /// holes between the pictures that nobody uses.
    const MOST: usize = 24;
    /// So many pictures between the looks. The decoding goes in bursts of up to twenty pictures, and
    /// everything that a burst needs must be allowed to stay.
    const LOOK: u32 = 64;

    /// A memory to use again, and one to release when it has been lying unused.
    pub fn take(&mut self, fits: impl Fn(&T) -> bool) -> (Option<T>, Option<T>) {
        self.free.retain(fits);
        let found = self.free.pop();
        self.least = self.least.min(self.free.len());
        self.taken += 1;
        // One at a time: if it turns out to be needed after all, that is one new memory in 64 pictures.
        let idle = self.taken >= Self::LOOK && std::mem::take(&mut self.taken) > 0 && std::mem::replace(&mut self.least, usize::MAX) > 1;
        (found, idle.then(|| self.free.remove(0)))
    }

    /// Gives the memory back if there is no room for it.
    pub fn give(&mut self, memory: T) -> Option<T> {
        if self.free.len() < Self::MOST {
            self.free.push(memory);
            return None;
        }
        Some(memory)
    }
}

/// The system may take back the pages right away. The allocator otherwise keeps a freed picture
/// that lies between others. Call it right before the memory is released.
///
/// # Safety
/// Nobody else reaches the memory, and what is in it may be lost: it can become zeros.
pub unsafe fn empty(data: *mut u8, bytes: usize) {
    #[cfg(any(target_os = "linux", target_os = "android"))]
    {
        use std::ffi::{c_int, c_long, c_void};
        unsafe extern "C" {
            fn madvise(at: *mut c_void, bytes: usize, advice: c_int) -> c_int;
            fn sysconf(name: c_int) -> c_long;
        }
        const DONTNEED: c_int = 4;
        const PAGESIZE: c_int = if cfg!(target_os = "android") { 39 } else { 30 };
        // SAFETY: no requirements.
        let Ok(page @ 1..) = usize::try_from(unsafe { sysconf(PAGESIZE) }) else { return };
        // Only whole pages: the rest of the first and the last one belongs to others.
        let skip = data.align_offset(page);
        if let Some(whole) = bytes.checked_sub(skip).map(|left| left / page * page).filter(|&whole| whole > 0) {
            // SAFETY: the pages lie inside the memory, which the caller gives up. If it does not
            // work, the memory simply stays.
            unsafe { madvise(data.add(skip).cast(), whole, DONTNEED) };
        }
    }
    #[cfg(not(any(target_os = "linux", target_os = "android")))]
    let _ = (data, bytes);
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn det_som_aldrig_behovs_slapps_ett_i_taget() {
        let mut shelf = Shelf::default();
        (0..20).for_each(|n| assert_eq!(shelf.give(n), None));
        // One picture at a time: nineteen are never used, and the oldest goes first.
        let mut gone = Vec::new();
        for _ in 0..64 * 30 {
            let (found, idle) = shelf.take(|_| true);
            assert_eq!(found, Some(19));
            gone.extend(idle);
            shelf.give(19);
        }
        assert_eq!(gone, (0..18).collect::<Vec<_>>());
        assert_eq!(shelf.free, [18, 19]);

        // In bursts all of them are needed now and then, and then they stay.
        let mut shelf = Shelf::default();
        (0..20).for_each(|n| _ = shelf.give(n));
        for _ in 0..100 {
            let taken: Vec<_> = (0..20).map(|_| shelf.take(|_| true)).collect();
            assert!(taken.iter().all(|(found, idle)| found.is_some() && idle.is_none()));
            taken.into_iter().for_each(|(found, _)| _ = shelf.give(found.unwrap()));
        }
        // Another size: none of them fit.
        assert_eq!((shelf.take(|_| false), shelf.free.len()), ((None, None), 0));
        (0..24).for_each(|n| assert_eq!(shelf.give(n), None));
        assert_eq!(shelf.give(24), Some(24));
    }

    #[test]
    fn bara_hela_sidor_toms() {
        for (from, bytes) in [(0, 300_000), (1, 299_999), (7, 100), (4096, 8192), (5000, 5000), (9, 0)] {
            let mut memory = vec![7u8; 300_000];
            // SAFETY: only the test has the memory, and the numbers fit in it.
            unsafe { empty(memory.as_mut_ptr().add(from), bytes) };
            assert!(memory[..from].iter().chain(&memory[from + bytes..]).all(|&b| b == 7), "{from} {bytes}");
        }
    }

    #[test]
    fn farre_pa_en_gang_innan_nagot_nekas() {
        let budget = Budget::new(900);
        let mut running: Vec<Charge> = (0..4).map(|_| budget.lent.charge(200)).collect();
        let mut asked = Vec::new();
        let mut free = usize::MAX;
        let mut fewer = |least: usize| {
            asked.push(least);
            running.len() > least && { running.pop(); true }
        };
        // 800 and 200 more is over 600: two have to finish, so that 400 and 200 fit.
        assert_eq!(budget.make_room(200, &mut fewer, |most| free = most), Ok(()));
        assert_eq!((budget.lent.bytes(), free), (400, 200));
        // One may be in progress as long as the ceiling holds, and none when it does not.
        assert_eq!(budget.make_room(600, &mut fewer, drop), Ok(()));
        assert_eq!(budget.lent.bytes(), 200);
        assert_eq!(budget.make_room(900, &mut fewer, drop), Ok(()));
        let _held = budget.lent.charge(1);
        assert_eq!(budget.make_room(900, &mut fewer, drop), Err(TOO_MUCH));
        assert_eq!(budget.make_room(usize::MAX, &mut fewer, drop), Err(TOO_MUCH));
        assert_eq!(asked, [1, 1, 1, 1, 1, 0, 1, 0, 1, 0]);
    }

    #[test]
    fn det_aldsta_lediga_slapps_forst() {
        let mut free = vec![5, 4, 3];
        assert_eq!((shrink(&mut free, 7, |n| *n), &free[..]), (7, &[4, 3][..]));
        assert_eq!((shrink(&mut free, 0, |n| *n), free.len()), (0, 0));
    }
}
