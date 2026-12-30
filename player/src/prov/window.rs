//! The window, through SDL3.
use dopeplayer::draw::canvas::Canvas;
use dopeplayer::video::{Colour, Matrix, Picture};
use std::ffi::{CStr, CString, c_char, c_int, c_void};
use std::ptr::{null, null_mut};
use std::sync::{Arc, mpsc};
use std::time::Duration;

#[repr(C)]
struct FRect {
    x: f32,
    y: f32,
    w: f32,
    h: f32,
}

/// The start of SDL_Surface.
#[repr(C)]
struct Surface {
    flags: u32,
    format: u32,
    w: c_int,
    h: c_int,
    pitch: c_int,
    pixels: *const u8,
}

/// SDL_Event is 128 bytes and starts with its kind.
#[repr(C, align(8))]
struct Event([u32; 32]);

#[link(name = "SDL3")]
unsafe extern "C" {
    fn SDL_Init(flags: u32) -> bool;
    fn SDL_Quit();
    fn SDL_GetError() -> *const c_char;
    fn SDL_CreateWindowAndRenderer(
        title: *const c_char, w: c_int, h: c_int, flags: u64, window: *mut *mut c_void, renderer: *mut *mut c_void,
    ) -> bool;
    fn SDL_DestroyWindow(window: *mut c_void);
    fn SDL_DestroyRenderer(renderer: *mut c_void);
    fn SDL_SetWindowFullscreen(window: *mut c_void, on: bool) -> bool;
    fn SDL_DisableScreenSaver() -> bool;
    fn SDL_CreateProperties() -> u32;
    fn SDL_SetNumberProperty(properties: u32, name: *const c_char, value: i64) -> bool;
    fn SDL_DestroyProperties(properties: u32);
    fn SDL_CreateTextureWithProperties(renderer: *mut c_void, properties: u32) -> *mut c_void;
    fn SDL_DestroyTexture(texture: *mut c_void);
    fn SDL_UpdateYUVTexture(
        texture: *mut c_void, rect: *const c_void, y: *const u8, y_pitch: c_int, u: *const u8, u_pitch: c_int,
        v: *const u8, v_pitch: c_int,
    ) -> bool;
    fn SDL_GetRenderOutputSize(renderer: *mut c_void, w: *mut c_int, h: *mut c_int) -> bool;
    fn SDL_SetRenderDrawColor(renderer: *mut c_void, r: u8, g: u8, b: u8, a: u8) -> bool;
    fn SDL_RenderClear(renderer: *mut c_void) -> bool;
    fn SDL_RenderTexture(renderer: *mut c_void, texture: *mut c_void, from: *const FRect, to: *const FRect) -> bool;
    fn SDL_RenderPresent(renderer: *mut c_void) -> bool;
    fn SDL_RenderReadPixels(renderer: *mut c_void, rect: *const c_void) -> *mut Surface;
    fn SDL_ConvertSurface(surface: *mut Surface, format: u32) -> *mut Surface;
    fn SDL_DestroySurface(surface: *mut Surface);
    fn SDL_WaitEventTimeout(event: *mut Event, ms: i32) -> bool;
    fn SDL_CreateTexture(renderer: *mut c_void, format: u32, access: c_int, w: c_int, h: c_int) -> *mut c_void;
    fn SDL_SetTextureBlendMode(texture: *mut c_void, mode: u32) -> bool;
    fn SDL_UpdateTexture(texture: *mut c_void, rect: *const c_void, pixels: *const c_void, pitch: c_int) -> bool;
    fn SDL_GetWindowPixelDensity(window: *mut c_void) -> f32;
    fn SDL_GetWindowDisplayScale(window: *mut c_void) -> f32;
    fn SDL_SetWindowMinimumSize(window: *mut c_void, w: c_int, h: c_int) -> bool;
    fn SDL_StartTextInput(window: *mut c_void) -> bool;
    fn SDL_ShowCursor() -> bool;
    fn SDL_HideCursor() -> bool;
    fn SDL_GetClipboardText() -> *mut c_char;
    fn SDL_free(memory: *mut c_void);
    fn SDL_ShowOpenFileDialog(
        callback: extern "C" fn(*mut c_void, *const *const c_char, c_int), user: *mut c_void, window: *mut c_void,
        filters: *const c_void, count: c_int, start: *const c_char, many: bool,
    );
}

const INIT_VIDEO: u32 = 0x20;
const RESIZABLE: u64 = 0x20;
const HIGH_DENSITY: u64 = 0x2000;
const IYUV: i64 = 0x5655_5949;
const RGB24: u32 = 0x1710_1803;
const STREAMING: i64 = 1;
const BT601: i64 = 0x2110_18c6;
const BT709: i64 = 0x2110_0421;
/// BT.2020 without HDR: the colors 9, the curve 14 and the matrix 9.
const BT2020: i64 = 0x2110_25c9;
/// Red, green, blue and coverage in that order in memory.
const RGBA: u32 = if cfg!(target_endian = "little") { 0x1676_2004 } else { 0x1646_2004 };
const PREMULTIPLIED: u32 = 0x10;

/// The mouse is counted in points, not in pixels.
#[derive(Debug, Clone, PartialEq)]
pub enum Input {
    Close,
    /// The window needs to be redrawn.
    Redraw,
    /// SDL's number for the key: the letter itself when it is one.
    Key { key: u32, control: bool },
    Text(String),
    Move(f32, f32),
    Leave,
    Press { x: f32, y: f32, double: bool },
    /// Above zero is up.
    Wheel(f32),
    /// Files that were chosen in `choose_files`.
    Files(Vec<String>),
    /// A file or text that was dropped on the window.
    Dropped(String),
}

pub struct Window {
    window: *mut c_void,
    renderer: *mut c_void,
    texture: *mut c_void,
    /// Width, height and shape that `texture` was made for.
    shape: Option<(usize, usize, f32, Colour)>,
    fullscreen: bool,
    /// The user interface on top of the picture, and its size.
    overlay: *mut c_void,
    overlay_size: (usize, usize),
    overlay_shown: bool,
    chosen: (mpsc::Sender<Vec<String>>, mpsc::Receiver<Vec<String>>),
    pointer: bool,
}

fn error(what: &str) -> String {
    // SAFETY: SDL always returns a terminated text.
    let text = unsafe { CStr::from_ptr(SDL_GetError()) }.to_string_lossy();
    format!("{what}: {text}")
}

impl Window {
    /// May only be opened in the first thread of the program.
    pub fn open(title: &str, width: i32, height: i32) -> Result<Self, String> {
        let title = CString::new(title.replace('\0', "")).unwrap();
        let mut this = Self {
            window: null_mut(), renderer: null_mut(), texture: null_mut(), shape: None, fullscreen: false,
            overlay: null_mut(), overlay_size: (0, 0), overlay_shown: false, chosen: mpsc::channel(), pointer: true,
        };
        // SAFETY: the pointers are valid during the calls, and `Drop` cleans up.
        unsafe {
            if !SDL_Init(INIT_VIDEO) {
                return Err(error("The screen"));
            }
            let flags = RESIZABLE | HIGH_DENSITY;
            if !SDL_CreateWindowAndRenderer(
                title.as_ptr(), width, height, flags, &mut this.window, &mut this.renderer,
            ) {
                return Err(error("The window"));
            }
            SDL_SetWindowMinimumSize(this.window, 640, 360);
            SDL_StartTextInput(this.window);
            SDL_DisableScreenSaver();
        }
        Ok(this)
    }

    pub fn show(&mut self, picture: &Arc<Picture>) -> Result<(), String> {
        let f = picture.format;
        let aspect = match f.aspect {
            (0, _) | (_, 0) => f.width as f32 / f.height as f32,
            (w, h) => w as f32 / h as f32,
        };
        if self.shape != Some((f.width, f.height, aspect, f.colour)) {
            self.new_texture(f.width, f.height, f.colour)?;
            self.shape = Some((f.width, f.height, aspect, f.colour));
        }
        let plain = picture.plain();
        let [y, u, v] = [0, 1, 2].map(|i| plain.bytes(i));
        // SAFETY: the plane holds at least the rows of the picture times its stride.
        let updated = unsafe {
            SDL_UpdateYUVTexture(
                self.texture, null(), y.0.as_ptr(), y.1 as c_int, u.0.as_ptr(), u.1 as c_int, v.0.as_ptr(), v.1 as c_int,
            )
        };
        if !updated {
            return Err(error("The picture"));
        }
        self.redraw();
        Ok(())
    }

    /// Forgets the picture, so that it turns black.
    pub fn blank(&mut self) {
        self.shape = None;
    }

    fn new_texture(&mut self, width: usize, height: usize, colour: Colour) -> Result<(), String> {
        let colours = match colour.resolved(height).matrix {
            Matrix::Bt601 => BT601,
            Matrix::Bt2020 => BT2020,
            _ => BT709,
        };
        // The full range instead of 16 to 235: the field in bits 24 to 27.
        let colours = if colour.full_range { colours & !0x0f00_0000 | 0x0200_0000 } else { colours };
        // SAFETY: the names are terminated and the texture replaces the old one.
        unsafe {
            let properties = SDL_CreateProperties();
            for (name, value) in [
                (c"SDL.texture.create.colorspace", colours),
                (c"SDL.texture.create.format", IYUV),
                (c"SDL.texture.create.access", STREAMING),
                (c"SDL.texture.create.width", width as i64),
                (c"SDL.texture.create.height", height as i64),
            ] {
                SDL_SetNumberProperty(properties, name.as_ptr(), value);
            }
            let texture = SDL_CreateTextureWithProperties(self.renderer, properties);
            SDL_DestroyProperties(properties);
            if texture.is_null() {
                return Err(error("The picture"));
            }
            if !self.texture.is_null() {
                SDL_DestroyTexture(self.texture);
            }
            self.texture = texture;
        }
        Ok(())
    }

    fn draw(&mut self) {
        // SAFETY: everything is open as long as `self` exists.
        unsafe {
            SDL_SetRenderDrawColor(self.renderer, 0, 0, 0, 255);
            SDL_RenderClear(self.renderer);
            if let Some((_, _, aspect, _)) = self.shape {
                let (mut w, mut h) = (0, 0);
                SDL_GetRenderOutputSize(self.renderer, &mut w, &mut h);
                let (w, h) = (w as f32, h as f32);
                let (width, height) = if w / h > aspect { (h * aspect, h) } else { (w, w / aspect) };
                let to = FRect { x: (w - width) / 2.0, y: (h - height) / 2.0, w: width, h: height };
                SDL_RenderTexture(self.renderer, self.texture, null(), &to);
            }
            if self.overlay_shown {
                SDL_RenderTexture(self.renderer, self.overlay, null(), null());
            }
        }
    }

    pub fn redraw(&mut self) {
        self.draw();
        // SAFETY: as above.
        unsafe { SDL_RenderPresent(self.renderer) };
    }

    /// Width and height in pixels, and how many of them there are to a point.
    pub fn size(&self) -> (usize, usize, f32) {
        let (mut w, mut h) = (0, 0);
        // SAFETY: the window is open.
        let scale = unsafe {
            SDL_GetRenderOutputSize(self.renderer, &mut w, &mut h);
            SDL_GetWindowDisplayScale(self.window)
        };
        (w.max(1) as usize, h.max(1) as usize, if scale > 0.0 { scale } else { 1.0 })
    }

    /// Puts the surface on top of the picture. Shows at the next `redraw` or `show`.
    pub fn overlay(&mut self, canvas: &Canvas) -> Result<(), String> {
        let size = (canvas.width, canvas.height);
        self.overlay_shown = false;
        if canvas.pixels.iter().all(|&p| p == 0) {
            return Ok(());
        }
        // SAFETY: the surface holds all rows, and the texture replaces the old one.
        unsafe {
            if self.overlay_size != size || self.overlay.is_null() {
                if !self.overlay.is_null() {
                    SDL_DestroyTexture(self.overlay);
                }
                let (w, h) = (size.0 as c_int, size.1 as c_int);
                self.overlay = SDL_CreateTexture(self.renderer, RGBA, STREAMING as c_int, w, h);
                self.overlay_size = size;
                if self.overlay.is_null() || !SDL_SetTextureBlendMode(self.overlay, PREMULTIPLIED) {
                    self.overlay_shown = false;
                    return Err(error("The interface"));
                }
            }
            let pitch = (size.0 * 4) as c_int;
            self.overlay_shown = SDL_UpdateTexture(self.overlay, null(), canvas.pixels.as_ptr().cast(), pitch);
        }
        if self.overlay_shown { Ok(()) } else { Err(error("The interface")) }
    }

    pub fn show_pointer(&mut self, shown: bool) {
        if self.pointer != shown {
            self.pointer = shown;
            // SAFETY: SDL is running.
            unsafe { if shown { SDL_ShowCursor() } else { SDL_HideCursor() } };
        }
    }

    /// Opens the system's file chooser. The answer comes as `Input::Files`.
    pub fn choose_files(&mut self) {
        extern "C" fn done(user: *mut c_void, files: *const *const c_char, _: c_int) {
            // SAFETY: `user` is the sender below, and the answer comes once.
            let sender = unsafe { Box::from_raw(user.cast::<mpsc::Sender<Vec<String>>>()) };
            let mut names = Vec::new();
            // SAFETY: the list ends with null, and is null if something went wrong.
            unsafe {
                let mut at = files;
                while !at.is_null() && !(*at).is_null() {
                    names.push(CStr::from_ptr(*at).to_string_lossy().into_owned());
                    at = at.add(1);
                }
            }
            let _ = sender.send(names);
        }
        let sender = Box::into_raw(Box::new(self.chosen.0.clone()));
        // SAFETY: the window is open and `done` takes care of the sender.
        unsafe { SDL_ShowOpenFileDialog(done, sender.cast(), self.window, null(), 0, null(), true) };
    }

    pub fn clipboard(&self) -> String {
        // SAFETY: the text is ours and is released here.
        unsafe {
            let text = SDL_GetClipboardText();
            if text.is_null() {
                return String::new();
            }
            let copy = CStr::from_ptr(text).to_string_lossy().into_owned();
            SDL_free(text.cast());
            copy
        }
    }

    pub fn is_fullscreen(&self) -> bool {
        self.fullscreen
    }

    pub fn toggle_fullscreen(&mut self) {
        self.fullscreen = !self.fullscreen;
        // SAFETY: the window is open.
        unsafe { SDL_SetWindowFullscreen(self.window, self.fullscreen) };
    }

    /// Waits at most this long for something to happen.
    pub fn wait(&mut self, time: Duration) -> Option<Input> {
        let mut event = Event([0; 32]);
        if let Ok(files) = self.chosen.1.try_recv() {
            return Some(Input::Files(files));
        }
        // SAFETY: `event` is the same size as SDL_Event.
        if !unsafe { SDL_WaitEventTimeout(&mut event, time.as_micros().div_ceil(1000) as i32) } {
            return None;
        }
        self.translate(&event)
    }

    fn translate(&self, event: &Event) -> Option<Input> {
        let e = &event.0;
        // With large text on the screen SDL's units are smaller than our points.
        // SAFETY: the window is open.
        let scale = unsafe { SDL_GetWindowPixelDensity(self.window) / SDL_GetWindowDisplayScale(self.window) };
        let scale = if scale.is_finite() && scale > 0.0 { scale } else { 1.0 };
        let number = |at: usize| f32::from_bits(e[at]) * scale;
        // SAFETY: SDL owns the text until the next event is fetched, and it may be missing.
        let text = |at: usize| unsafe {
            let text = event.0.as_ptr().add(at).cast::<*const c_char>().read();
            (!text.is_null()).then(|| CStr::from_ptr(text).to_string_lossy().into_owned())
        };
        match e[0] {
            0x100 => Some(Input::Close),
            // Exposed, or a new size in pixels.
            0x204 | 0x207 | 0x214 => Some(Input::Redraw),
            0x20d => Some(Input::Leave),
            // Ctrl, or Cmd on Mac.
            0x300 => Some(Input::Key { key: e[7], control: e[8] & 0x0cc0 != 0 }),
            0x303 => text(6).map(Input::Text),
            0x400 => Some(Input::Move(number(7), number(8))),
            // Left button. The number of clicks is in the third byte.
            0x401 if e[6].to_ne_bytes()[0] == 1 => {
                let double = e[6].to_ne_bytes()[2] == 2;
                Some(Input::Press { x: number(7), y: number(8), double })
            }
            0x403 => Some(Input::Wheel(f32::from_bits(e[7]))),
            0x1000 | 0x1001 => text(10).map(Input::Dropped),
            _ => None,
        }
    }

    /// What is shown, as RGB: width, height and pixels.
    pub fn pixels(&mut self) -> Result<(usize, usize, Vec<u8>), String> {
        self.draw();
        // SAFETY: the surfaces are checked and released here.
        unsafe {
            let raw = SDL_RenderReadPixels(self.renderer, null());
            if raw.is_null() {
                return Err(error("Read the screen"));
            }
            let rgb = SDL_ConvertSurface(raw, RGB24);
            SDL_DestroySurface(raw);
            if rgb.is_null() {
                return Err(error("Read the screen"));
            }
            let s = &*rgb;
            let (w, h) = (s.w as usize, s.h as usize);
            let mut out = Vec::with_capacity(w * h * 3);
            for y in 0..h {
                out.extend_from_slice(std::slice::from_raw_parts(s.pixels.add(y * s.pitch as usize), w * 3));
            }
            SDL_DestroySurface(rgb);
            Ok((w, h, out))
        }
    }
}

impl Drop for Window {
    fn drop(&mut self) {
        // SAFETY: cleaned up once, in the right order.
        unsafe {
            if !self.texture.is_null() {
                SDL_DestroyTexture(self.texture);
            }
            if !self.overlay.is_null() {
                SDL_DestroyTexture(self.overlay);
            }
            if !self.renderer.is_null() {
                SDL_DestroyRenderer(self.renderer);
            }
            if !self.window.is_null() {
                SDL_DestroyWindow(self.window);
            }
            SDL_Quit();
        }
    }
}
