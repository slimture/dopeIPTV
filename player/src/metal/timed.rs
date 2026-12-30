//! The picture to a CAMetalLayer at a given time, for the display thread on a Mac.
use super::*;
use std::time::{Duration, Instant};

#[link(name = "QuartzCore", kind = "framework")]
unsafe extern "C" {
    fn CACurrentMediaTime() -> f64;
}

/// How many surfaces the layer has. One is visible, and the rest can be on their way.
pub(crate) const SURFACES: usize = 3;

/// How long the parts took.
#[derive(Clone, Copy)]
pub(crate) struct Parts {
    /// The wait for a free surface.
    pub(crate) wait: Duration,
    /// Including `upload`.
    pub(crate) draw: Duration,
    pub(crate) upload: Duration,
}

/// Returns the layer if it is a CAMetalLayer, with a share of its own.
///
/// # Safety
/// `layer` is null or a live object.
pub(crate) unsafe fn layer(layer: Raw) -> Option<Own> {
    // SAFETY: as stated above.
    unsafe {
        let own = Own::shared(layer)?;
        (send!(own.raw(), c"isKindOfClass:", class(c"CAMetalLayer") => Raw; i8) != 0).then_some(own)
    }
}

/// Sets up a layer for the display. Belongs to the window's thread, because the layer sits in its view.
///
/// # Safety
/// `device` is a live MTLDevice, and `layer` a live CAMetalLayer.
pub(crate) unsafe fn set_up(device: Raw, layer: Raw) {
    let _pool = Pool::new();
    // SAFETY: as stated above. What does not exist in all systems is asked for first.
    unsafe {
        dress(device, layer, None);
        let can = |name: &CStr| send!(layer, c"respondsToSelector:", selector(name) => Raw; i8) != 0;
        // The time for a picture applies when the layer follows the screen, and not the window's changes.
        if can(c"setDisplaySyncEnabled:") {
            send!(layer, c"setDisplaySyncEnabled:", 1 => i8);
        }
        send!(layer, c"setPresentsWithTransaction:", 0 => i8);
        // `nextDrawable` gives up after one second.
        if can(c"setAllowsNextDrawableTimeout:") {
            send!(layer, c"setAllowsNextDrawableTimeout:", 1 => i8);
        }
        if can(c"setMaximumDrawableCount:") {
            send!(layer, c"setMaximumDrawableCount:", SURFACES => usize);
        }
    }
}

/// Changes a layer that `set_up` has set up, for HDR or an ordinary picture. On the main thread, when
/// no surface is on its way.
///
/// # Safety
/// As for `set_up`.
pub(crate) unsafe fn change(device: Raw, layer: Raw, look: Option<u32>) {
    let _pool = Pool::new();
    let all = class(c"CATransaction");
    // SAFETY: as stated above. Everything is changed at once, and without a transition.
    unsafe {
        send!(all, c"begin");
        send!(all, c"setDisableActions:", 1 => i8);
        dress(device, layer, look);
        send!(all, c"commit");
    }
}

/// `at` on the clock that Metal uses. Nothing if it has already passed.
fn host(at: Instant) -> Option<f64> {
    let left = at.saturating_duration_since(Instant::now());
    // SAFETY: may always be called.
    (!left.is_zero()).then(|| unsafe { CACurrentMediaTime() } + left.as_secs_f64())
}

/// When the surface was visible, or nothing if it never was.
///
/// # Safety
/// `drawable` is a live surface from a CAMetalLayer, which has `presentedTime`.
pub(crate) unsafe fn seen(drawable: Raw) -> Option<Instant> {
    // SAFETY: as stated above.
    let (at, now) = unsafe { (send!(drawable, c"presentedTime"; f64), CACurrentMediaTime()) };
    moment(at, now)
}

/// A time on the system's clock, which is `now` at this moment. Zero means that it never happened.
fn moment(at: f64, now: f64) -> Option<Instant> {
    if !(at > 0.0 && at.is_finite()) {
        return None;
    }
    let part = |time: f64| Duration::try_from_secs_f64(time.max(0.0)).ok();
    Instant::now().checked_sub(part(now - at)?)?.checked_add(part(at - now)?)
}

/// A free surface. Can take a second when the window is hidden, and then returns nothing. With `size`
/// the size of the surfaces is changed first, in screen pixels.
///
/// # Safety
/// `layer` is a live CAMetalLayer.
pub(crate) unsafe fn next(layer: Raw, size: Option<[i32; 2]>) -> Option<Own> {
    let _pool = Pool::new();
    // SAFETY: as stated above.
    unsafe {
        if let Some([width, height]) = size {
            send!(layer, c"setDrawableSize:", Size(width.into(), height.into()) => Size);
        }
        Own::shared(send!(layer, c"nextDrawable"; Raw))
    }
}

/// Can the surface say when it was visible?
///
/// # Safety
/// `drawable` is a live surface.
pub(crate) unsafe fn tells(drawable: Raw) -> bool {
    // SAFETY: as stated above.
    unsafe { send!(drawable, c"respondsToSelector:", selector(c"addPresentedHandler:") => Raw; i8) != 0 }
}

/// When the GPU started and finished the work, or nothing if it failed.
///
/// # Safety
/// `work` is a live MTLCommandBuffer that has finished.
pub(crate) unsafe fn worked(work: Raw) -> Option<[Instant; 2]> {
    // SAFETY: as stated above.
    let (state, from, to, now) = unsafe { (send!(work, c"status"; usize), send!(work, c"GPUStartTime"; f64), send!(work, c"GPUEndTime"; f64), CACurrentMediaTime()) };
    (state == 4).then_some([moment(from, now)?, moment(to, now)?])
}

impl Renderer {
    pub(crate) fn device(&self) -> &Own {
        &self.device
    }

    /// How it went for the GPU to draw the latest. Nothing when it has not finished yet.
    pub(crate) fn finished(&self) -> Option<bool> {
        // SAFETY: the work is alive.
        match unsafe { send!(self.slots[self.slot].work.as_ref()?.raw(), c"status"; usize) } {
            4 => Some(true),
            5 => Some(false),
            _ => None,
        }
    }

    /// When the GPU started and finished drawing the latest, if it has finished. For those who measure.
    pub(crate) fn worked(&self) -> Option<[Instant; 2]> {
        let work = self.slots[self.slot].work.as_ref().filter(|_| self.finished() == Some(true))?.raw();
        // SAFETY: the work is alive and has finished.
        unsafe { worked(work) }
    }

    /// Like `present`, but the layer has already been set up with `set_up`, and the picture is shown at
    /// `at`, or as soon as possible. `next` gives the surface, and `last` gets it and the GPU's work right
    /// before they are handed over. False when there is none.
    ///
    /// # Safety
    /// The surface comes from a CAMetalLayer on the same GPU, and only this thread draws in it.
    pub(crate) unsafe fn hand_over(
        &mut self, next: impl FnOnce() -> Option<Own>, picture: Option<&Arc<Picture>>, text: Option<&Arc<Vec<Cue>>>, at: Option<Instant>, last: impl FnOnce(Raw, Raw, Parts),
    ) -> Result<bool, String> {
        let _pool = Pool::new();
        let begun = Instant::now();
        // SAFETY: as in `new`.
        unsafe {
            // The picture first, so that the layer's surface is occupied for as short a time as possible.
            let new = picture.filter(|new| !self.slots[self.slot].picture.as_ref().is_some_and(|old| Arc::ptr_eq(old, new)));
            if let Some(picture) = new {
                self.load(picture)?;
            }
            let loaded = Instant::now();
            let Some(own) = next() else { return Ok(false) };
            let drawable = own.raw();
            let given = Instant::now();
            let texture = Own::shared(send!(drawable, c"texture"; Raw)).ok_or("the layer has no texture")?;
            let target = target(texture);
            // The surface decides, so that one from before a change never gets the wrong kind of colors.
            let wide = target.format == BGR10A2;
            let work = self.encode(&target, wide, picture, text)?;
            let upload = if new.is_some() { loaded - begun } else { Duration::ZERO };
            last(drawable, work.raw(), Parts { wait: given - loaded, draw: loaded - begun + given.elapsed(), upload });
            match at.and_then(host) {
                Some(at) => send!(work.raw(), c"presentDrawable:atTime:", drawable => Raw, at => f64),
                None => send!(work.raw(), c"presentDrawable:", drawable => Raw),
            }
            send!(work.raw(), c"commit");
        }
        Ok(true)
    }
}
