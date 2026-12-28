//! Säger till Wayland att fönstret är i HDR, med protokollet color-management-v1.
//!
//! Skrivet efter protokollets egen beskrivning (wayland-protocols, staging/color-management). Det som
//! styr hur det är gjort:
//! - Förbindelsen och ytan är programmets. Våra svar går därför till en egen kö, som bara
//!   visningstråden läser, och ytans färger ändras först vid nästa `wl_surface.commit`, som är vårt
//!   byte av buffert. De sätts precis före det, så att ingen annan hinner emellan.
//! - En yta får bara ha en `wp_color_management_surface_v1`, och annars bryts hela förbindelsen. Den
//!   görs därför först när skärmen och filmen är i HDR och programmet har bett om det, och tas bort
//!   så fort bilden är vanlig igen. Att ta bort den tar också bort beskrivningen.
//! - Samma sak händer den som ber om något som inte finns. Allt frågas efter först.
//! - Inget får vänta: svaren läses när de har kommit.
use super::wide::{Answer, Dresser, Light};
use std::cell::Cell;
use std::ffi::{CStr, c_char, c_int, c_void};
use std::ptr::{null, null_mut};

type Proxy = *mut c_void;

crate::library::library! { "Wayland" in &[c"libwayland-client.so.0"];
    fn wl_display_create_queue(display: Proxy) -> *mut c_void;
    fn wl_event_queue_destroy(queue: *mut c_void);
    fn wl_display_get_fd(display: Proxy) -> c_int;
    fn wl_display_get_error(display: Proxy) -> c_int;
    fn wl_display_flush(display: Proxy) -> c_int;
    fn wl_display_prepare_read_queue(display: Proxy, queue: *mut c_void) -> c_int;
    fn wl_display_cancel_read(display: Proxy);
    fn wl_display_read_events(display: Proxy) -> c_int;
    fn wl_display_dispatch_queue_pending(display: Proxy, queue: *mut c_void) -> c_int;
    fn wl_proxy_create_wrapper(proxy: Proxy) -> *mut c_void;
    fn wl_proxy_wrapper_destroy(wrapper: *mut c_void);
    fn wl_proxy_set_queue(proxy: Proxy, queue: *mut c_void);
    fn wl_proxy_destroy(proxy: Proxy);
    fn wl_proxy_add_dispatcher(proxy: Proxy, dispatcher: Dispatcher, told: *const c_void, data: *mut c_void) -> c_int;
    fn wl_proxy_marshal_array_flags(proxy: Proxy, request: u32, kind: *const Interface, version: u32, flags: u32, values: *mut Value) -> Proxy;
}

unsafe extern "C" {
    fn poll(fds: *mut Poll, count: std::ffi::c_ulong, timeout: c_int) -> c_int;
    fn close(fd: c_int) -> c_int;
}

#[repr(C)]
struct Poll {
    fd: c_int,
    events: i16,
    found: i16,
}

/// `wl_argument`.
#[repr(C)]
#[derive(Clone, Copy)]
union Value {
    int: i32,
    uint: u32,
    text: *const c_char,
    object: *mut c_void,
}

type Dispatcher = unsafe extern "C" fn(*const c_void, Proxy, u32, *const Message, *const Value) -> c_int;

/// `wl_message`.
#[repr(C)]
struct Message {
    name: *const c_char,
    signature: *const c_char,
    types: *const *const Interface,
}

/// `wl_interface`.
#[repr(C)]
struct Interface {
    name: *const c_char,
    version: c_int,
    request_count: c_int,
    requests: *const Message,
    event_count: c_int,
    events: *const Message,
}

// SAFETY: allt de pekar på är konstanter.
unsafe impl Sync for Message {}
// SAFETY: som ovan.
unsafe impl Sync for Interface {}

/// Inget av det vi tar emot har objekt som biblioteket måste känna till.
struct Untyped([*const Interface; 8]);
// SAFETY: bara nollor.
unsafe impl Sync for Untyped {}
static UNTYPED: Untyped = Untyped([null(); 8]);

const fn message(name: &'static CStr, signature: &'static CStr) -> Message {
    Message { name: name.as_ptr(), signature: signature.as_ptr(), types: UNTYPED.0.as_ptr() }
}

macro_rules! interface {
    ($name:ident, $text:literal, [$($request:literal $sent:literal),*], [$($event:literal $got:literal),*]) => {
        static $name: Interface = {
            static REQUESTS: &[Message] = &[$(message($request, $sent)),*];
            static EVENTS: &[Message] = &[$(message($event, $got)),*];
            Interface {
                name: $text.as_ptr(), version: 1, request_count: REQUESTS.len() as c_int, requests: REQUESTS.as_ptr(), event_count: EVENTS.len() as c_int, events: EVENTS.as_ptr(),
            }
        };
    };
}

// Version 1 av allt, i protokollets ordning.
interface!(MANAGER, c"wp_color_manager_v1",
    [c"destroy" c"", c"get_output" c"no", c"get_surface" c"no", c"get_surface_feedback" c"no", c"create_icc_creator" c"n", c"create_parametric_creator" c"n", c"create_windows_scrgb" c"n"],
    [c"supported_intent" c"u", c"supported_feature" c"u", c"supported_tf_named" c"u", c"supported_primaries_named" c"u", c"done" c""]);
interface!(SURFACE, c"wp_color_management_surface_v1", [c"destroy" c"", c"set_image_description" c"ou", c"unset_image_description" c""], []);
interface!(FEEDBACK, c"wp_color_management_surface_feedback_v1",
    [c"destroy" c"", c"get_preferred" c"n", c"get_preferred_parametric" c"n"], [c"preferred_changed" c"u"]);
interface!(CREATOR, c"wp_image_description_creator_params_v1",
    [c"create" c"n", c"set_tf_named" c"u", c"set_tf_power" c"u", c"set_primaries_named" c"u", c"set_primaries" c"iiiiiiii", c"set_luminances" c"uuu",
     c"set_mastering_display_primaries" c"iiiiiiii", c"set_mastering_luminance" c"uu", c"set_max_cll" c"u", c"set_max_fall" c"u"], []);
interface!(DESCRIPTION, c"wp_image_description_v1", [c"destroy" c"", c"get_information" c"n"], [c"failed" c"us", c"ready" c"u"]);
interface!(INFORMATION, c"wp_image_description_info_v1", [],
    [c"done" c"", c"icc_file" c"hu", c"primaries" c"iiiiiiii", c"primaries_named" c"u", c"tf_power" c"u", c"tf_named" c"u", c"luminances" c"uuu",
     c"target_primaries" c"iiiiiiii", c"target_luminance" c"uu", c"target_max_cll" c"u", c"target_max_fall" c"u"]);

const DESTROY: u32 = 0;
const PERCEPTUAL: u32 = 0;
const PARAMETRIC: u32 = 1;
/// `set_mastering_display_primaries` och `set_mastering_luminance` finns.
const MASTERING: u32 = 5;
const BT2020: u32 = 6;
const PQ: u32 = 11;

#[derive(Clone, Copy, PartialEq, Default, Debug)]
enum State {
    #[default]
    Asked,
    Ready,
    Failed,
}

/// Det som servern har sagt. Skrivs bara av `hear`, som bara körs i visningstråden från `listen`.
#[derive(Default)]
struct Heard {
    /// Protokollets nummer hos servern.
    name: Cell<Option<u32>>,
    /// Alla protokoll är uppräknade, och allt som det här kan.
    listed: Cell<bool>,
    known: Cell<bool>,
    perceptual: Cell<bool>,
    parametric: Cell<bool>,
    mastering: Cell<bool>,
    pq: Cell<bool>,
    bt2020: Cell<bool>,
    /// Skärmen har andra egenskaper än sist.
    moved: Cell<bool>,
    /// Skärmens beskrivning, och vad den säger.
    preferred: Cell<State>,
    /// I cd/m²: vitt i vanlig bild, det ljusaste som formatet rymmer, och det ljusaste som skärmen klarar.
    white: Cell<u32>,
    room: Cell<u32>,
    most: Cell<u32>,
    told: Cell<bool>,
    /// Vår egen beskrivning.
    ours: Cell<State>,
}

const REGISTRY: u8 = 0;
const SYNC: u8 = 1;
const COLORS: u8 = 2;
const MOVED: u8 = 3;
const PREFERRED: u8 = 4;
const SCREEN: u8 = 5;
const OURS: u8 = 6;

/// # Safety
/// `told` är vår `Heard`, och värdena är av den sort som protokollet säger för `KIND`.
unsafe extern "C" fn hear<const KIND: u8>(told: *const c_void, _: Proxy, event: u32, _: *const Message, values: *const Value) -> c_int {
    // SAFETY: enligt ovan. Biblioteket läser bara värden som stämmer med signaturen.
    unsafe {
        let heard = &*told.cast::<Heard>();
        let uint = |at: usize| (*values.add(at)).uint;
        match (KIND, event) {
            (REGISTRY, 0) if CStr::from_ptr((*values.add(1)).text) == CStr::from_ptr(MANAGER.name) => heard.name.set(Some(uint(0))),
            (SYNC, 0) => heard.listed.set(true),
            (COLORS, 0) if uint(0) == PERCEPTUAL => heard.perceptual.set(true),
            (COLORS, 1) if uint(0) == PARAMETRIC => heard.parametric.set(true),
            (COLORS, 1) if uint(0) == MASTERING => heard.mastering.set(true),
            (COLORS, 2) if uint(0) == PQ => heard.pq.set(true),
            (COLORS, 3) if uint(0) == BT2020 => heard.bt2020.set(true),
            (COLORS, 4) => heard.known.set(true),
            (MOVED, 0) => heard.moved.set(true),
            (PREFERRED, _) => heard.preferred.set(if event == 1 { State::Ready } else { State::Failed }),
            (OURS, _) => heard.ours.set(if event == 1 { State::Ready } else { State::Failed }),
            (SCREEN, 0) => heard.told.set(true),
            (SCREEN, 1) => {
                close((*values).int);
            }
            (SCREEN, 6) => (heard.room.set(uint(1)), heard.white.set(uint(2))).1,
            (SCREEN, 8) => heard.most.set(uint(1)),
            _ => {}
        }
    }
    0
}

pub(crate) struct Colors {
    display: Proxy,
    queue: *mut c_void,
    wrapper: *mut c_void,
    registry: Proxy,
    sync: Proxy,
    manager: Proxy,
    heard: Box<Heard>,
    /// Programmets yta.
    window: usize,
    feedback: Proxy,
    preferred: Proxy,
    information: Proxy,
    /// Skärmen är i HDR, när det är känt.
    bright: Option<bool>,
    /// Vår egen beskrivning, vad den säger, och om den fick vara med allt.
    ours: Proxy,
    light: Option<Light>,
    plain: bool,
    /// Finns bara medan ytan är i HDR, och då med de här uppgifterna.
    surface: Proxy,
    shown: Option<Light>,
    /// Det senaste som någon frågade om.
    asked: Option<Light>,
}

// SAFETY: allt används i en tråd i taget.
unsafe impl Send for Colors {}

impl Colors {
    /// Säger inget till servern förrän någon frågar.
    ///
    /// # Safety
    /// `display` är en levande wl_display som lever längre än det här.
    pub unsafe fn new(display: Proxy) -> Option<Self> {
        load().ok()?;
        let none = null_mut();
        Some(Self {
            display, queue: none, wrapper: none, registry: none, sync: none, manager: none, heard: Box::default(), window: 0, feedback: none, preferred: none,
            information: none, bright: None, ours: none, light: None, plain: false, surface: none, shown: None, asked: None,
        })
    }

    /// Gör ett nytt objekt, som svarar till `hear::<KIND>`.
    ///
    /// # Safety
    /// `kind` hör ihop med anropet och med `KIND`, och `values` med anropets signatur.
    unsafe fn make<const KIND: u8>(&self, from: Proxy, request: u32, kind: *const Interface, values: &mut [Value]) -> Proxy {
        // SAFETY: enligt ovan. `heard` ligger still tills alla objekt är borta.
        unsafe {
            let made = wl_proxy_marshal_array_flags(from, request, kind, 1, 0, values.as_mut_ptr());
            if !made.is_null() {
                wl_proxy_add_dispatcher(made, hear::<KIND>, (&raw const *self.heard).cast(), null_mut());
            }
            made
        }
    }

    /// # Safety
    /// Värdena hör ihop med anropet, som inte gör något nytt objekt.
    unsafe fn send(object: Proxy, request: u32, values: &mut [Value]) {
        // SAFETY: enligt ovan.
        unsafe { wl_proxy_marshal_array_flags(object, request, null(), 1, 0, values.as_mut_ptr()) };
    }

    /// Tar bort ett objekt hos servern och hos oss, om det finns.
    fn drop_one(object: &mut Proxy) {
        let object = std::mem::replace(object, null_mut());
        if !object.is_null() {
            // SAFETY: det är vårt och används inte mer. Första anropet är `destroy` i alla som får hit.
            unsafe { wl_proxy_marshal_array_flags(object, DESTROY, null(), 1, 1, null_mut()) };
        }
    }

    /// Som `drop_one`, för dem som servern själv tar bort.
    fn forget(object: &mut Proxy) {
        let object = std::mem::replace(object, null_mut());
        if !object.is_null() {
            // SAFETY: som ovan.
            unsafe { wl_proxy_destroy(object) };
        }
    }

    /// Något har skickats som ska få ett svar.
    fn pending(&self) -> bool {
        !self.registry.is_null() && !self.heard.listed.get()
            || !self.manager.is_null() && !self.heard.known.get()
            || !self.preferred.is_null()
            || !self.ours.is_null() && self.heard.ours.get() == State::Asked
    }

    /// Tar emot det som har kommit, utan att vänta. `false` när förbindelsen är bruten.
    fn listen(&mut self) -> bool {
        // SAFETY: förbindelsen lever, och kön är vår egen. Varje `prepare` följs av `read` eller `cancel`.
        unsafe {
            if !self.pending() {
                return wl_display_dispatch_queue_pending(self.display, self.queue) >= 0 && wl_display_get_error(self.display) == 0;
            }
            wl_display_flush(self.display);
            while wl_display_prepare_read_queue(self.display, self.queue) != 0 {
                if wl_display_dispatch_queue_pending(self.display, self.queue) < 0 {
                    return false;
                }
            }
            let mut fd = Poll { fd: wl_display_get_fd(self.display), events: 1, found: 0 };
            // Utan något att läsa skulle `read` vänta på de andra trådarna.
            if poll(&mut fd, 1, 0) > 0 && fd.found & 1 != 0 {
                wl_display_read_events(self.display);
            } else {
                wl_display_cancel_read(self.display);
            }
            wl_display_dispatch_queue_pending(self.display, self.queue) >= 0 && wl_display_get_error(self.display) == 0
        }
    }

    /// Frågar vilka protokoll som finns. `false` när det inte gick.
    fn start(&mut self) -> bool {
        // SAFETY: skärmen lever, och biblioteket har de två beskrivningarna.
        unsafe {
            let Some(library) = crate::library::open(&[c"libwayland-client.so.0"]) else { return false };
            let find = |name| crate::library::find(library, name).map_or(null(), |found| found.cast_const().cast::<Interface>());
            let (registry, callback) = (find(c"wl_registry_interface"), find(c"wl_callback_interface"));
            if registry.is_null() || callback.is_null() {
                return false;
            }
            self.queue = wl_display_create_queue(self.display);
            self.wrapper = if self.queue.is_null() { null_mut() } else { wl_proxy_create_wrapper(self.display) };
            if self.wrapper.is_null() {
                return false;
            }
            wl_proxy_set_queue(self.wrapper, self.queue);
            let new = || [Value { object: null_mut() }];
            self.registry = self.make::<REGISTRY>(self.wrapper, 1, registry, &mut new());
            self.sync = self.make::<SYNC>(self.wrapper, 0, callback, &mut new());
            !self.registry.is_null() && !self.sync.is_null()
        }
    }

    /// Servern kan det som behövs, eller inget förrän den har svarat.
    fn able(&mut self) -> Option<bool> {
        let heard = &self.heard;
        if !heard.listed.get() {
            return None;
        }
        let Some(name) = heard.name.get() else { return Some(false) };
        if self.manager.is_null() {
            let mut values = [Value { uint: name }, Value { text: MANAGER.name }, Value { uint: 1 }, Value { object: null_mut() }];
            // SAFETY: `wl_registry.bind` med namnet, versionen och det nya objektet.
            self.manager = unsafe { self.make::<COLORS>(self.registry, 0, &MANAGER, &mut values) };
            return if self.manager.is_null() { Some(false) } else { None };
        }
        heard.known.get().then(|| [&heard.perceptual, &heard.parametric, &heard.pq, &heard.bt2020].iter().all(|can| can.get()))
    }

    /// Är skärmen som fönstret är på i HDR? Annars räknar vi om bilden bättre än servern.
    fn bright(&mut self) -> Option<bool> {
        let new = || Value { object: null_mut() };
        // SAFETY: servern kan det parametriska, ytan lever, och en beskrivning läses först när den är klar.
        unsafe {
            if self.feedback.is_null() {
                self.feedback = self.make::<MOVED>(self.manager, 3, &FEEDBACK, &mut [new(), Value { object: self.window as Proxy }]);
                self.heard.moved.set(true);
            }
            // En fråga i taget. Kommer en ändring under tiden frågas det om efteråt.
            if self.preferred.is_null() && self.heard.moved.replace(false) {
                self.heard.preferred.set(State::Asked);
                self.preferred = self.make::<PREFERRED>(self.feedback, 2, &DESCRIPTION, &mut [new()]);
            }
            match self.heard.preferred.get() {
                State::Failed if !self.preferred.is_null() => {
                    Self::drop_one(&mut self.preferred);
                    self.bright = Some(false);
                }
                State::Ready if !self.preferred.is_null() && self.information.is_null() => {
                    for cell in [&self.heard.white, &self.heard.room, &self.heard.most] {
                        cell.set(0);
                    }
                    self.heard.told.set(false);
                    self.information = self.make::<SCREEN>(self.preferred, 1, &INFORMATION, &mut [new()]);
                }
                _ => {}
            }
            if !self.information.is_null() && self.heard.told.get() {
                Self::forget(&mut self.information);
                Self::drop_one(&mut self.preferred);
                // Skärmen kan visa något som är ljusare än vitt.
                let (white, room, most) = (self.heard.white.get(), self.heard.room.get(), self.heard.most.get());
                self.bright = Some(white > 0 && if most > 0 { most } else { room } > white);
            }
        }
        self.bright
    }

    /// Beskriver bilden för servern.
    fn describe(&mut self, light: &Light) {
        Self::drop_one(&mut self.ours);
        self.heard.ours.set(State::Asked);
        self.light = Some(*light);
        let uint = |uint: u32| Value { uint };
        // SAFETY: servern har sagt att den kan allt som används, och varje uppgift sätts en gång. Ljuset är
        // större än det mörka och ryms i PQ, vilket `Light` ser till.
        unsafe {
            let mut creator = wl_proxy_marshal_array_flags(self.manager, 5, &CREATOR, 1, 0, [Value { object: null_mut() }].as_mut_ptr());
            if creator.is_null() {
                self.heard.ours.set(State::Failed);
                return;
            }
            Self::send(creator, 1, &mut [uint(PQ)]);
            Self::send(creator, 3, &mut [uint(BT2020)]);
            if !self.plain {
                if self.heard.mastering.get() {
                    let mut darkest = 50; // 0,005 cd/m²
                    let mut brightest = light.most;
                    if let Some(screen) = light.screen {
                        let [r, g, b] = screen.primaries;
                        let mut places = [r.0, r.1, g.0, g.1, b.0, b.1, screen.white.0, screen.white.1].map(|v| Value { int: i32::from(v) * 20 });
                        Self::send(creator, 6, &mut places);
                        (darkest, brightest) = (screen.darkest, brightest.max(screen.brightest.div_ceil(10_000)));
                    }
                    Self::send(creator, 7, &mut [uint(darkest), uint(brightest)]);
                }
                Self::send(creator, 8, &mut [uint(light.most)]);
                // Ett genomsnitt måste vara ljusare än det mörkaste, som är högst 1 cd/m².
                if light.average > 1 {
                    Self::send(creator, 9, &mut [uint(light.average)]);
                }
            }
            self.ours = self.make::<OURS>(creator, 0, &DESCRIPTION, &mut [Value { object: null_mut() }]);
            // `create` tog bort den hos servern.
            Self::forget(&mut creator);
        }
    }

    fn answer(&mut self, light: &Light) -> Answer {
        if self.window == 0 || self.registry.is_null() && !self.start() || !self.listen() {
            return Answer::No;
        }
        match self.able() {
            Some(true) => {}
            Some(false) => return Answer::No,
            None => return Answer::Wait,
        }
        match self.bright() {
            Some(true) => {}
            Some(false) => return Answer::No,
            None => return Answer::Wait,
        }
        if self.light != Some(*light) {
            self.plain = false;
            self.describe(light);
        }
        if self.heard.ours.get() == State::Failed && !self.plain {
            // Filmens uppgifter kan vara mer än servern klarar. Bara färgrymden räcker långt.
            self.plain = true;
            self.describe(light);
        }
        match self.heard.ours.get() {
            State::Ready => Answer::Yes,
            State::Asked => Answer::Wait,
            State::Failed => Answer::No,
        }
    }
}

impl Dresser for Colors {
    fn window(&mut self, window: usize) {
        Self::drop_one(&mut self.surface);
        Self::drop_one(&mut self.feedback);
        Self::drop_one(&mut self.preferred);
        Self::forget(&mut self.information);
        (self.shown, self.bright, self.window) = (None, None, window);
        if !self.registry.is_null() {
            // SAFETY: förbindelsen lever.
            unsafe { wl_display_flush(self.display) };
        }
    }

    fn ask(&mut self, light: &Light) -> Answer {
        self.asked = Some(*light);
        let answer = self.answer(light);
        if answer == Answer::Wait && !self.registry.is_null() {
            // SAFETY: förbindelsen lever. Frågorna ska i väg nu, och inte med nästa bild.
            unsafe { wl_display_flush(self.display) };
        }
        answer
    }

    fn waiting(&mut self) -> bool {
        self.asked.is_some_and(|light| self.ask(&light) == Answer::Wait)
    }

    fn show(&mut self, _: *mut c_void, light: Option<&Light>) {
        if self.shown == light.copied() {
            return;
        }
        let Some(light) = light else {
            Self::drop_one(&mut self.surface);
            self.shown = None;
            return;
        };
        // Beskrivningen gäller alltid den som `ask` senast sa ja till.
        if self.ours.is_null() || self.heard.ours.get() != State::Ready || self.light != Some(*light) {
            return;
        }
        // SAFETY: ytan lever och har ingen annan, beskrivningen är klar, och servern kan `PERCEPTUAL`.
        unsafe {
            if self.surface.is_null() {
                let mut values = [Value { object: null_mut() }, Value { object: self.window as Proxy }];
                self.surface = wl_proxy_marshal_array_flags(self.manager, 2, &SURFACE, 1, 0, values.as_mut_ptr());
                if self.surface.is_null() {
                    return;
                }
            }
            Self::send(self.surface, 1, &mut [Value { object: self.ours }, Value { uint: PERCEPTUAL }]);
        }
        self.shown = Some(*light);
    }
}

impl Drop for Colors {
    fn drop(&mut self) {
        self.window(0);
        Self::drop_one(&mut self.ours);
        Self::drop_one(&mut self.manager);
        Self::forget(&mut self.sync);
        Self::forget(&mut self.registry);
        // SAFETY: inget objekt använder kön längre.
        unsafe {
            if !self.wrapper.is_null() {
                wl_proxy_wrapper_destroy(self.wrapper);
            }
            if !self.queue.is_null() {
                wl_display_flush(self.display);
                wl_event_queue_destroy(self.queue);
            }
        }
    }
}

#[cfg(test)]
mod tests;
