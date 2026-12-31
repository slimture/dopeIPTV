//! The GPU's own clock in Direct3D 11, for `Ease`. It is not read until the answer is there, so no one has
//! to wait.
use crate::video::d3d11::system::{Com, Hresult, S_OK, call, make, run};
use std::ffi::c_void;

/// How many measurements can be on their way. If all are, a picture is skipped.
const WAITING: usize = 4;
/// D3D11_QUERY_TIMESTAMP, D3D11_QUERY_TIMESTAMP_DISJOINT, and to ask without handing over more work.
const TIME: u32 = 2;
const PACE: u32 = 3;
const DO_NOT_FLUSH: u32 = 1;

/// How fast the clock went, and whether it changed in the meantime.
#[repr(C)]
#[derive(Default)]
struct Pace {
    per_second: u64,
    uneven: i32,
}

/// How fast the clock goes, the start and the end.
struct Round([Com; 3], bool);

pub(super) struct Watch {
    rounds: [Round; WAITING],
    next: usize,
    running: bool,
}

/// An answer, if it is there.
unsafe fn answer<T: Default>(context: &Com, query: &Com) -> Option<T> {
    let mut out = T::default();
    // SAFETY: ID3D11DeviceContext::GetData. `T` is what the query answers with.
    let code = unsafe { call!(context, 29, query.0 => *mut c_void, (&raw mut out).cast() => *mut c_void, size_of::<T>() as u32 => u32, DO_NOT_FLUSH => u32) };
    (code == S_OK).then_some(out)
}

impl Watch {
    pub(super) fn new(device: &Com) -> Option<Self> {
        // SAFETY: ID3D11Device::CreateQuery.
        let query = |kind: u32| -> Result<Com, Hresult> { unsafe { make!(device, 24, &[kind, 0] => *const [u32; 2]) } };
        let round = || Some(Round([query(PACE).ok()?, query(TIME).ok()?, query(TIME).ok()?], false));
        Some(Self { rounds: [round()?, round()?, round()?, round()?], next: 0, running: false })
    }

    pub(super) fn begin(&mut self, context: &Com) {
        let Round([pace, start, _], asked) = &self.rounds[self.next];
        if !asked {
            // SAFETY: Begin, and End, which is how a single point in time is asked for.
            unsafe {
                run!(context, 27, pace.0 => *mut c_void);
                run!(context, 28, start.0 => *mut c_void);
            }
            self.running = true;
        }
    }

    pub(super) fn end(&mut self, context: &Com) {
        if std::mem::take(&mut self.running) {
            let Round([pace, _, end], asked) = &mut self.rounds[self.next];
            // SAFETY: End.
            unsafe {
                run!(context, 28, end.0 => *mut c_void);
                run!(context, 28, pace.0 => *mut c_void);
            }
            *asked = true;
            self.next = (self.next + 1) % WAITING;
        }
    }

    /// The seconds for the pictures that have finished, the oldest first.
    pub(super) fn done(&mut self, context: &Com, mut each: impl FnMut(f64)) {
        for n in 0..WAITING {
            let Round([pace, start, end], asked) = &mut self.rounds[(self.next + n) % WAITING];
            if !*asked {
                continue;
            }
            // SAFETY: the first answers with `Pace`, and the others with a number.
            let (pace, start, end) = unsafe {
                let Some(pace) = answer::<Pace>(context, pace) else { return };
                (pace, answer::<u64>(context, start), answer::<u64>(context, end))
            };
            *asked = false;
            if let (Some(start), Some(end)) = (start, end)
                && pace.uneven == 0
                && pace.per_second > 0
            {
                each(end.saturating_sub(start) as f64 / pace.per_second as f64);
            }
        }
    }
}
