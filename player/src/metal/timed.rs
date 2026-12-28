//! Bilden till ett CAMetalLayer på en bestämd tid, för visningstråden på en Mac.
use super::*;
use std::time::{Duration, Instant};

#[link(name = "QuartzCore", kind = "framework")]
unsafe extern "C" {
    fn CACurrentMediaTime() -> f64;
}

/// Så många ytor har lagret. En syns, och resten kan vara på väg.
pub(crate) const SURFACES: usize = 3;

/// Hur lång tid delarna tog.
#[derive(Clone, Copy)]
pub(crate) struct Parts {
    /// Väntan på en ledig yta.
    pub(crate) wait: Duration,
    /// Med `upload`.
    pub(crate) draw: Duration,
    pub(crate) upload: Duration,
}

/// Ger lagret om det är ett CAMetalLayer, med en egen andel.
///
/// # Safety
/// `layer` är noll eller ett levande objekt.
pub(crate) unsafe fn layer(layer: Raw) -> Option<Own> {
    // SAFETY: enligt ovan.
    unsafe {
        let own = Own::shared(layer)?;
        (send!(own.raw(), c"isKindOfClass:", class(c"CAMetalLayer") => Raw; i8) != 0).then_some(own)
    }
}

/// Ställer in ett lager för visningen. Hör till fönstrets tråd, för lagret sitter i dess vy.
///
/// # Safety
/// `device` är en levande MTLDevice, och `layer` ett levande CAMetalLayer.
pub(crate) unsafe fn set_up(device: Raw, layer: Raw) {
    let _pool = Pool::new();
    // SAFETY: enligt ovan. Det som inte finns i alla system frågas efter först.
    unsafe {
        dress(device, layer, None);
        let can = |name: &CStr| send!(layer, c"respondsToSelector:", selector(name) => Raw; i8) != 0;
        // Tiden för en bild gäller när lagret följer skärmen, och inte fönstrets ändringar.
        if can(c"setDisplaySyncEnabled:") {
            send!(layer, c"setDisplaySyncEnabled:", 1 => i8);
        }
        send!(layer, c"setPresentsWithTransaction:", 0 => i8);
        // `nextDrawable` ger upp efter en sekund.
        if can(c"setAllowsNextDrawableTimeout:") {
            send!(layer, c"setAllowsNextDrawableTimeout:", 1 => i8);
        }
        if can(c"setMaximumDrawableCount:") {
            send!(layer, c"setMaximumDrawableCount:", SURFACES => usize);
        }
    }
}

/// Ställer om ett lager som `set_up` har ställt in, för HDR eller vanlig bild. I huvudtråden, när ingen
/// yta är på väg.
///
/// # Safety
/// Som `set_up`.
pub(crate) unsafe fn change(device: Raw, layer: Raw, look: Option<u32>) {
    let _pool = Pool::new();
    let all = class(c"CATransaction");
    // SAFETY: enligt ovan. Allt byts på en gång, och utan övergång.
    unsafe {
        send!(all, c"begin");
        send!(all, c"setDisableActions:", 1 => i8);
        dress(device, layer, look);
        send!(all, c"commit");
    }
}

/// `at` på den klocka som Metal använder. Inget om den redan har varit.
fn host(at: Instant) -> Option<f64> {
    let left = at.saturating_duration_since(Instant::now());
    // SAFETY: får alltid anropas.
    (!left.is_zero()).then(|| unsafe { CACurrentMediaTime() } + left.as_secs_f64())
}

/// När ytan syntes, eller inget om den aldrig gjorde det.
///
/// # Safety
/// `drawable` är en levande yta från ett CAMetalLayer, som har `presentedTime`.
pub(crate) unsafe fn seen(drawable: Raw) -> Option<Instant> {
    // SAFETY: enligt ovan.
    let (at, now) = unsafe { (send!(drawable, c"presentedTime"; f64), CACurrentMediaTime()) };
    moment(at, now)
}

/// En tid på systemets klocka, som är `now` just nu. Noll betyder att det aldrig hände.
fn moment(at: f64, now: f64) -> Option<Instant> {
    if !(at > 0.0 && at.is_finite()) {
        return None;
    }
    let part = |time: f64| Duration::try_from_secs_f64(time.max(0.0)).ok();
    Instant::now().checked_sub(part(now - at)?)?.checked_add(part(at - now)?)
}

/// En ledig yta. Kan ta en sekund när fönstret är dolt, och ger då inget. Med `size` ändras först
/// storleken på ytorna, i skärmens punkter.
///
/// # Safety
/// `layer` är ett levande CAMetalLayer.
pub(crate) unsafe fn next(layer: Raw, size: Option<[i32; 2]>) -> Option<Own> {
    let _pool = Pool::new();
    // SAFETY: enligt ovan.
    unsafe {
        if let Some([width, height]) = size {
            send!(layer, c"setDrawableSize:", Size(width.into(), height.into()) => Size);
        }
        Own::shared(send!(layer, c"nextDrawable"; Raw))
    }
}

/// Kan ytan säga när den syntes?
///
/// # Safety
/// `drawable` är en levande yta.
pub(crate) unsafe fn tells(drawable: Raw) -> bool {
    // SAFETY: enligt ovan.
    unsafe { send!(drawable, c"respondsToSelector:", selector(c"addPresentedHandler:") => Raw; i8) != 0 }
}

/// När kortet började och slutade med arbetet, eller inget om det inte gick.
///
/// # Safety
/// `work` är en levande MTLCommandBuffer som är klar.
pub(crate) unsafe fn worked(work: Raw) -> Option<[Instant; 2]> {
    // SAFETY: enligt ovan.
    let (state, from, to, now) = unsafe { (send!(work, c"status"; usize), send!(work, c"GPUStartTime"; f64), send!(work, c"GPUEndTime"; f64), CACurrentMediaTime()) };
    (state == 4).then_some([moment(from, now)?, moment(to, now)?])
}

impl Renderer {
    pub(crate) fn device(&self) -> &Own {
        &self.device
    }

    /// Hur det gick för kortet att rita det senaste. Inget när det inte är klart än.
    pub(crate) fn finished(&self) -> Option<bool> {
        // SAFETY: arbetet lever.
        match unsafe { send!(self.slots[self.slot].work.as_ref()?.raw(), c"status"; usize) } {
            4 => Some(true),
            5 => Some(false),
            _ => None,
        }
    }

    /// När kortet började och slutade rita det senaste, om det är klart. För den som mäter.
    pub(crate) fn worked(&self) -> Option<[Instant; 2]> {
        let work = self.slots[self.slot].work.as_ref().filter(|_| self.finished() == Some(true))?.raw();
        // SAFETY: arbetet lever och är klart.
        unsafe { worked(work) }
    }

    /// Som `present`, men lagret är redan inställt med `set_up`, och bilden visas vid `at`, eller
    /// så fort det går. `next` ger ytan, och `last` får den och kortets arbete precis
    /// innan de lämnas. Falskt när det inte finns någon.
    ///
    /// # Safety
    /// Ytan kommer från ett CAMetalLayer på samma kort, och bara den här tråden ritar i den.
    pub(crate) unsafe fn hand_over(
        &mut self, next: impl FnOnce() -> Option<Own>, picture: Option<&Arc<Picture>>, text: Option<&Arc<Vec<Cue>>>, at: Option<Instant>, last: impl FnOnce(Raw, Raw, Parts),
    ) -> Result<bool, String> {
        let _pool = Pool::new();
        let begun = Instant::now();
        // SAFETY: som i `new`.
        unsafe {
            // Bilden först, så att lagrets yta är upptagen så kort tid som möjligt.
            let new = picture.filter(|new| !self.slots[self.slot].picture.as_ref().is_some_and(|old| Arc::ptr_eq(old, new)));
            if let Some(picture) = new {
                self.load(picture)?;
            }
            let loaded = Instant::now();
            let Some(own) = next() else { return Ok(false) };
            let drawable = own.raw();
            let given = Instant::now();
            let texture = Own::shared(send!(drawable, c"texture"; Raw)).ok_or("lagret har ingen textur")?;
            let target = target(texture);
            // Ytan avgör, så att en från före ett byte aldrig får fel sorts färger.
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
