//! Blocks in C, the way the clang compiler lays them out in memory: what many of
//! Apple's functions want instead of an ordinary function and a pointer.
//! The layout is described in clang's Block-ABI-Apple.
use std::ffi::{c_int, c_ulong, c_void};
use std::marker::PhantomData;
use std::sync::Arc;

/// The start of all blocks, including those the system gives us.
#[repr(C)]
struct Head {
    kind: *const c_void,
    flags: c_int,
    reserved: c_int,
    /// Takes the block itself first, and then its own arguments.
    invoke: *const c_void,
}

#[repr(C)]
struct Descriptor {
    reserved: c_ulong,
    size: c_ulong,
    copy: unsafe extern "C" fn(*mut c_void, *const c_void),
    dispose: unsafe extern "C" fn(*const c_void),
}

#[repr(C)]
struct Literal<F> {
    head: Head,
    descriptor: *const Descriptor,
    /// A share in an `Arc`, of which every copy of the block has its own.
    run: *const F,
}

/// The block has `copy` and `dispose`.
const HELPED: c_int = 1 << 25;

#[cfg(not(test))]
#[link(name = "System", kind = "dylib")]
unsafe extern "C" {
    #[link_name = "_NSConcreteStackBlock"]
    static STACK: [*const c_void; 32];
}
#[cfg(test)]
static STACK: [usize; 32] = [0; 32];

unsafe extern "C" fn copy<F>(_: *mut c_void, from: *const c_void) {
    // SAFETY: the system has just copied a block of our kind, including the pointer.
    unsafe { Arc::increment_strong_count((*from.cast::<Literal<F>>()).run) };
}

unsafe extern "C" fn dispose<F>(block: *const c_void) {
    // SAFETY: called once for every copy.
    unsafe { drop(Arc::from_raw((*block.cast::<Literal<F>>()).run)) };
}

/// A block that runs `F`. The system copies what it wants to keep, so it may be
/// dropped right after the call.
pub struct Block<F, A> {
    literal: Literal<F>,
    arguments: PhantomData<A>,
}

// SAFETY: a block is just a share in `F`, which is `Send` and `Sync` in `new`.
unsafe impl<F: Send + Sync, A> Send for Block<F, A> {}
unsafe impl<F: Send + Sync, A> Sync for Block<F, A> {}

impl<F, A> Block<F, A> {
    const DESCRIPTOR: &'static Descriptor =
        &Descriptor { reserved: 0, size: size_of::<Literal<F>>() as c_ulong, copy: copy::<F>, dispose: dispose::<F> };

    /// To give to the system.
    pub fn raw(&self) -> *const c_void {
        (&raw const self.literal).cast()
    }

    fn build(run: F, invoke: *const c_void) -> Self {
        let head = Head { kind: (&raw const STACK).cast(), flags: HELPED, reserved: 0, invoke };
        Self { literal: Literal { head, descriptor: Self::DESCRIPTOR, run: Arc::into_raw(Arc::new(run)) }, arguments: PhantomData }
    }
}

impl<F, A> Drop for Block<F, A> {
    fn drop(&mut self) {
        // SAFETY: our own share, released once.
        unsafe { drop(Arc::from_raw(self.literal.run)) };
    }
}

macro_rules! arguments {
    ($make:ident: $($name:ident $type:ident),*) => {
        impl<F: Fn($($type),*) -> R + Send + Sync + 'static, R, $($type),*> Block<F, (R, $($type,)*)> {
            /// The arguments and the answer must be exactly those the system promises.
            pub fn $make(run: F) -> Self {
                unsafe extern "C" fn invoke<F: Fn($($type),*) -> R, R, $($type),*>(block: *const Literal<F>, $($name: $type),*) -> R {
                    // SAFETY: the block lives while it runs, and therefore so does `run`.
                    unsafe { (*(*block).run)($($name),*) }
                }
                Self::build(run, invoke::<F, R, $($type),*> as *const c_void)
            }
        }
    };
}
arguments!(new0:);
arguments!(new1: a A);
arguments!(new2: a A, b B);
arguments!(new3: a A, b B, c C);
arguments!(new4: a A, b B, c C, d D);

/// Calls a block that the system gave us, which takes an answer.
///
/// # Safety
/// `block` must be a live block that takes a `bool` and returns nothing.
pub unsafe fn answer(block: *const c_void, value: bool) {
    // SAFETY: as stated above.
    unsafe {
        let invoke: unsafe extern "C" fn(*const c_void, bool) = std::mem::transmute((*block.cast::<Head>()).invoke);
        invoke(block, value);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicUsize, Ordering};

    /// What `_Block_copy` does: copies the memory and lets the block help.
    unsafe fn keep(block: *const c_void) -> *const c_void {
        unsafe {
            let descriptor = *block.byte_add(size_of::<Head>()).cast::<*const Descriptor>();
            let size = (*descriptor).size as usize;
            let new = Vec::leak(vec![0u64; size.div_ceil(8)]).as_mut_ptr().cast::<c_void>();
            std::ptr::copy_nonoverlapping(block.cast::<u8>(), new.cast(), size);
            ((*descriptor).copy)(new, block);
            new
        }
    }

    unsafe fn release(block: *const c_void) {
        unsafe {
            let descriptor = *block.byte_add(size_of::<Head>()).cast::<*const Descriptor>();
            let size = (*descriptor).size as usize;
            ((*descriptor).dispose)(block);
            drop(Vec::from_raw_parts(block.cast_mut().cast::<u64>(), size.div_ceil(8), size.div_ceil(8)));
        }
    }

    #[test]
    fn kopior_lever_vidare_och_slapper_allt() {
        assert_eq!((size_of::<Literal<u8>>(), size_of::<Head>()), (40, 24), "som clang lägger dem");
        let (sum, held) = (Arc::new(AtomicUsize::new(0)), Arc::new(()));
        let (to, inside) = (sum.clone(), held.clone());
        let block = Block::new2(move |a: usize, b: u8| {
            let _ = &inside;
            to.fetch_add(a + usize::from(b), Ordering::Relaxed) as u32
        });
        let copies = [0; 3].map(|_| unsafe { keep(block.raw()) });
        drop(block);
        assert_eq!(Arc::strong_count(&held), 2, "kopiorna delar på samma");
        for copy in copies {
            let invoke: unsafe extern "C" fn(*const c_void, usize, u8) -> u32 = unsafe { std::mem::transmute((*copy.cast::<Head>()).invoke) };
            unsafe {
                invoke(copy, 40, 2);
                release(copy);
            }
        }
        assert_eq!((sum.load(Ordering::Relaxed), Arc::strong_count(&held)), (126, 1));
    }

    #[test]
    fn svarar_pa_ett_block_som_vi_fick() {
        let got = Arc::new(AtomicUsize::new(0));
        let to = got.clone();
        let block = Block::new1(move |yes: bool| to.store(1 + usize::from(yes), Ordering::Relaxed));
        unsafe { answer(block.raw(), true) };
        assert_eq!(got.load(Ordering::Relaxed), 2);
    }
}
