//! Tests drawing the picture directly from the GPU's memory: the same film from the GPU and
//! from software, drawn with the same OpenGL and compared pixel by pixel.
//! Without a window, so that it can run anywhere.
use crate::rapport::processor;
use dopeplayer::demux::{Codec, Packet};
use dopeplayer::gl::Renderer;
use dopeplayer::video::card::Choice;
use dopeplayer::video::{Decoder, Picture, card};
use std::collections::VecDeque;
use std::ffi::{CStr, c_char, c_int, c_void};
use std::fmt::Write;
use std::ptr::{null, null_mut};
use std::sync::Arc;
use std::time::Instant;

type Res<T> = Result<T, String>;
type Get = unsafe extern "C" fn(*const c_char) -> *const c_void;

#[cfg(unix)]
unsafe extern "C" {
    fn dlopen(name: *const c_char, flags: c_int) -> *mut c_void;
    fn dlsym(library: *mut c_void, name: *const c_char) -> *mut c_void;
}

/// Windows has no EGL to look for, and does not open a GPU yet.
#[cfg(not(unix))]
unsafe fn dlopen(_: *const c_char, _: c_int) -> *mut c_void {
    null_mut()
}

#[cfg(not(unix))]
unsafe fn dlsym(_: *mut c_void, _: *const c_char) -> *mut c_void {
    null_mut()
}

/// Calls a function at the address with integers and pointers.
macro_rules! call {
    ($at:expr, $out:ty, $($arg:expr => $kind:ty),*) => {{
        let at: *const c_void = $at;
        assert!(!at.is_null(), "a function is missing in OpenGL or EGL");
        // SAFETY: the types follow the description of EGL and OpenGL.
        unsafe { std::mem::transmute::<*const c_void, unsafe extern "C" fn($($kind),*) -> $out>(at)($($arg),*) }
    }};
}

/// OpenGL without a window, on one of the computer's GPUs, and a surface to draw on.
pub struct Screen {
    get: Get,
    display: *mut c_void,
    context: *mut c_void,
    pub framebuffer: u32,
    size: (i32, i32),
}

impl Drop for Screen {
    fn drop(&mut self) {
        let none = null_mut::<c_void>();
        call!(self.at(c"eglMakeCurrent"), u32, self.display => *mut c_void, none => *mut c_void, none => *mut c_void, none => *mut c_void);
        call!(self.at(c"eglDestroyContext"), u32, self.display => *mut c_void, self.context => *mut c_void);
    }
}

impl Screen {
    pub fn at(&self, name: &CStr) -> *const c_void {
        // SAFETY: a name with a terminating zero.
        unsafe { (self.get)(name.as_ptr()) }
    }

    /// Like `at`, independent of the surface.
    #[allow(dead_code)]
    pub fn get(&self) -> impl Fn(&CStr) -> *const c_void + 'static {
        let get = self.get;
        // SAFETY: like `at`.
        move |name| unsafe { get(name.as_ptr()) }
    }

    /// One context at a time on each GPU that EGL knows of, until `f` is satisfied.
    pub fn find<T>(f: impl FnMut(Self) -> Option<T>) -> Res<T> {
        Self::find_in(false, f)
    }

    /// With `es`, OpenGL ES, which phones have.
    pub fn find_in<T>(es: bool, mut f: impl FnMut(Self) -> Option<T>) -> Res<T> {
        // SAFETY: the system's EGL, and the function has that type.
        let get = unsafe {
            let library = dlopen(c"libEGL.so.1".as_ptr(), 2);
            let get = if library.is_null() { null_mut() } else { dlsym(library, c"eglGetProcAddress".as_ptr()) };
            if get.is_null() {
                return Err("EGL is not on this computer".into());
            }
            std::mem::transmute::<*mut c_void, Get>(get)
        };
        let at = |name: &CStr| -> *const c_void {
            // SAFETY: as above.
            unsafe { get(name.as_ptr()) }
        };
        let none = null_mut::<c_void>();
        let mut devices = [none; 16];
        let mut count = 0;
        if !at(c"eglQueryDevicesEXT").is_null() {
            call!(at(c"eglQueryDevicesEXT"), u32, 16 => i32, devices.as_mut_ptr() => *mut *mut c_void, &mut count => *mut i32);
        }
        for &device in &devices[..count.clamp(0, 16) as usize] {
            let display = call!(at(c"eglGetPlatformDisplayEXT"), *mut c_void, 0x313f => u32, device => *mut c_void, null() => *const i32);
            if display.is_null() || call!(at(c"eglInitialize"), u32, display => *mut c_void, null_mut() => *mut i32, null_mut() => *mut i32) == 0 {
                continue;
            }
            call!(at(c"eglBindAPI"), u32, if es { 0x30a0 } else { 0x30a2 } => u32);
            let wishes = [0x3098, 3, 0x30fb, if es { 0 } else { 2 }, 0x3038];
            let context = call!(at(c"eglCreateContext"), *mut c_void, display => *mut c_void, none => *mut c_void, none => *mut c_void, wishes.as_ptr() => *const i32);
            if context.is_null() || call!(at(c"eglMakeCurrent"), u32, display => *mut c_void, none => *mut c_void, none => *mut c_void, context => *mut c_void) == 0 {
                continue;
            }
            if let Some(found) = f(Self { get, display, context, framebuffer: 0, size: (0, 0) }) {
                return Ok(found);
            }
        }
        Err(format!("OpenGL on the same GPU can't be started without a window, of {count} GPUs in EGL"))
    }

    pub fn name(&self) -> String {
        let text = call!(self.at(c"glGetString"), *const c_char, 0x1f01 => u32);
        // SAFETY: OpenGL's own text.
        if text.is_null() { "unknown".into() } else { unsafe { CStr::from_ptr(text) }.to_string_lossy().into_owned() }
    }

    pub fn resize(&mut self, w: i32, h: i32) -> Res<()> {
        if self.size == (w, h) {
            return Ok(());
        }
        let mut buffer = 0;
        if self.framebuffer == 0 {
            call!(self.at(c"glGenFramebuffers"), (), 1 => i32, &mut self.framebuffer => *mut u32);
        }
        call!(self.at(c"glGenRenderbuffers"), (), 1 => i32, &mut buffer => *mut u32);
        call!(self.at(c"glBindRenderbuffer"), (), 0x8d41 => u32, buffer => u32);
        call!(self.at(c"glRenderbufferStorage"), (), 0x8d41 => u32, 0x8058 => u32, w => i32, h => i32);
        call!(self.at(c"glBindFramebuffer"), (), 0x8d40 => u32, self.framebuffer => u32);
        call!(self.at(c"glFramebufferRenderbuffer"), (), 0x8d40 => u32, 0x8ce0 => u32, 0x8d41 => u32, buffer => u32);
        if call!(self.at(c"glCheckFramebufferStatus"), u32, 0x8d40 => u32) != 0x8cd5 {
            return Err(format!("OpenGL gives no surface of {w}x{h}"));
        }
        self.size = (w, h);
        Ok(())
    }

    pub fn read(&self, out: &mut Vec<u8>) {
        let (w, h) = self.size;
        out.resize((w * h * 4) as usize, 0);
        call!(self.at(c"glBindFramebuffer"), (), 0x8d40 => u32, self.framebuffer => u32);
        call!(self.at(c"glReadPixels"), (), 0 => i32, 0 => i32, w => i32, h => i32, 0x1908 => u32, 0x1401 => u32, out.as_mut_ptr() => *mut u8);
    }

    pub fn error(&self) -> u32 {
        call!(self.at(c"glGetError"), u32,)
    }

    fn finish(&self) {
        call!(self.at(c"glFinish"), (),);
    }
}

/// Decodes everything and returns the pictures in order. A few wait in a queue, as in the player.
struct Film<'a> {
    decoder: Decoder,
    packets: std::slice::Iter<'a, Packet>,
    ready: VecDeque<Arc<Picture>>,
    ended: bool,
}

/// This many pictures lie finished ahead.
const AHEAD: usize = 4;

impl<'a> Film<'a> {
    fn new(codec: Codec, packets: &'a [Packet], choice: &Choice) -> Res<Self> {
        let mut decoder = Decoder::new(codec, &[]).ok_or("The decoder can't be started.")?;
        decoder.use_card(choice);
        Ok(Self { decoder, packets: packets.iter(), ready: VecDeque::new(), ended: false })
    }

    fn next(&mut self) -> Option<Arc<Picture>> {
        while self.ready.len() < AHEAD {
            if let Some(picture) = self.decoder.next_picture(self.ended) {
                self.ready.push_back(picture);
            } else if self.ended {
                break;
            } else if let Some(packet) = self.packets.next() {
                self.decoder.push(packet);
            } else {
                self.decoder.finish();
                self.ended = true;
            }
        }
        self.ready.pop_front()
    }
}

/// True when every picture was drawn directly from the GPU and came out as from memory.
pub fn compare(codec: Codec, packets: &[Packet], again: usize, choice: &Choice, screen: &mut Screen, renderer: &mut Renderer, out: &mut String) -> Res<bool> {
    let (mut count, mut direct, mut same, mut most) = (0, 0, 0, 0);
    let (mut card, mut software) = (Film::new(codec, packets, choice)?, Film::new(codec, packets, &Choice::No)?);
    let (mut a, mut b) = (Vec::new(), Vec::new());
    loop {
        let (picture, other) = match (card.next(), software.next()) {
            (Some(picture), Some(other)) => (picture, other),
            (None, None) => break,
            _ => return Err("a different number of pictures".into()),
        };
        let (w, h) = (picture.format.width as i32, picture.format.height as i32);
        screen.resize(w, h)?;
        renderer.draw(Some(&picture), None, screen.framebuffer, w, h, true);
        direct += usize::from(renderer.direct());
        screen.read(&mut a);
        renderer.draw(Some(&other), None, screen.framebuffer, w, h, true);
        screen.read(&mut b);
        let far = a.iter().zip(&b).map(|(a, b)| a.abs_diff(*b)).max().unwrap_or(0);
        (count, same, most) = (count + 1, same + usize::from(far == 0), most.max(far));
    }
    while let Some(route) = card.decoder.news() {
        let _ = writeln!(out, "  {route}");
    }
    let _ = writeln!(out, "{direct} of {count} pictures were drawn straight from the GPU");
    let _ = writeln!(out, "{same} of {count} were exactly as from the software, the largest difference is {most} steps of 255");
    let error = screen.error();
    if error != 0 {
        let _ = writeln!(out, "OpenGL reports error {error:#x}");
    }
    drop((card, software));
    let longer = vec![packets; again].concat();
    for (name, on) in [("direkt", true), ("through memory", false)].into_iter().filter(|_| again > 0) {
        renderer.set_direct(on);
        let mut film = Film::new(codec, &longer, choice)?;
        let (start, used, mut count) = (Instant::now(), processor(), 0);
        while let Some(picture) = film.next() {
            let (w, h) = (picture.format.width as i32, picture.format.height as i32);
            renderer.draw(Some(&picture), None, screen.framebuffer, w, h, true);
            count += 1;
        }
        screen.finish();
        let time = start.elapsed().as_secs_f64();
        let _ = write!(out, "  {name}: {:.0} pictures/s", f64::from(count) / time.max(1e-6));
        if let Some((now, then)) = processor().zip(used) {
            let _ = write!(out, ", {:.2} ms of processor time per picture", (now - then).as_secs_f64() * 1e3 / f64::from(count.max(1)));
        }
        out.push('\n');
    }
    renderer.draw(None, None, screen.framebuffer, 1, 1, true);
    renderer.set_direct(true);
    // Ten bits lie in different ways in the texture, so there the rounding can differ by one step.
    Ok(count > 0 && direct == count && most <= 1 && error == 0)
}

/// On the computer's GPU. `Err` when it cannot be tested here.
pub fn run(codec: Codec, packets: &[Packet], again: usize, out: &mut String) -> Res<bool> {
    let kind = match codec {
        Codec::H264 => card::Codec::H264,
        Codec::Vp9 => card::Codec::Vp9,
        Codec::Av1 => card::Codec::Av1,
        _ => card::Codec::Hevc,
    };
    draw(codec, packets, again, &Choice::Direct, || card::reachable(kind), out)
}

/// Like `run`, with a certain GPU.
#[allow(dead_code)]
pub fn run_with(codec: Codec, packets: &[Packet], again: usize, choice: &Choice, out: &mut String) -> Res<bool> {
    draw(codec, packets, again, choice, || Ok(()), out)
}

fn draw(codec: Codec, packets: &[Packet], again: usize, choice: &Choice, reachable: impl Fn() -> Res<()>, out: &mut String) -> Res<bool> {
    let mut tried = Vec::new();
    let found = Screen::find(|screen| {
        // SAFETY: the context is current in this thread until `screen` is dropped,
        // and `renderer` is dropped before that.
        let result = unsafe { Renderer::new(&|name| screen.at(name)) }.and_then(|renderer| reachable().map(|()| renderer));
        match result {
            Ok(renderer) => Some((renderer, screen)),
            Err(why) => {
                tried.push(format!("{}: {why}", screen.name()));
                None
            }
        }
    });
    let (mut renderer, mut screen) = found.map_err(|why| format!("{why}\n  {}", tried.join("\n  ")))?;
    let _ = writeln!(out, "OpenGL: {}", screen.name());
    compare(codec, packets, again, choice, &mut screen, &mut renderer, out)
}
