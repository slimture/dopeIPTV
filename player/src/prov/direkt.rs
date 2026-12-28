//! Provar att rita bilden direkt ur kortets minne: samma film från kortet och
//! från programvaran, ritad med samma OpenGL och jämförd punkt för punkt.
//! Utan fönster, så att det går att köra varsomhelst.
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

/// Windows har inget EGL att leta efter, och öppnar inget kort än.
#[cfg(not(unix))]
unsafe fn dlopen(_: *const c_char, _: c_int) -> *mut c_void {
    null_mut()
}

#[cfg(not(unix))]
unsafe fn dlsym(_: *mut c_void, _: *const c_char) -> *mut c_void {
    null_mut()
}

/// Anropar en funktion på adressen med heltal och pekare.
macro_rules! call {
    ($at:expr, $out:ty, $($arg:expr => $kind:ty),*) => {{
        let at: *const c_void = $at;
        assert!(!at.is_null(), "en funktion saknas i OpenGL eller EGL");
        // SAFETY: typerna följer EGL:s och OpenGL:s beskrivning.
        unsafe { std::mem::transmute::<*const c_void, unsafe extern "C" fn($($kind),*) -> $out>(at)($($arg),*) }
    }};
}

/// OpenGL utan fönster, på ett av datorns kort, och en yta att rita på.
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
        // SAFETY: ett namn med avslutande nolla.
        unsafe { (self.get)(name.as_ptr()) }
    }

    /// Som `at`, fri från ytan.
    #[allow(dead_code)]
    pub fn get(&self) -> impl Fn(&CStr) -> *const c_void + 'static {
        let get = self.get;
        // SAFETY: som `at`.
        move |name| unsafe { get(name.as_ptr()) }
    }

    /// Ett sammanhang i taget på varje kort som EGL känner till, tills `f` är nöjd.
    pub fn find<T>(f: impl FnMut(Self) -> Option<T>) -> Res<T> {
        Self::find_in(false, f)
    }

    /// Med `es` OpenGL ES, som telefoner har.
    pub fn find_in<T>(es: bool, mut f: impl FnMut(Self) -> Option<T>) -> Res<T> {
        // SAFETY: systemets EGL, och funktionen har den typen.
        let get = unsafe {
            let library = dlopen(c"libEGL.so.1".as_ptr(), 2);
            let get = if library.is_null() { null_mut() } else { dlsym(library, c"eglGetProcAddress".as_ptr()) };
            if get.is_null() {
                return Err("EGL finns inte på datorn".into());
            }
            std::mem::transmute::<*mut c_void, Get>(get)
        };
        let at = |name: &CStr| -> *const c_void {
            // SAFETY: som ovan.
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
        Err(format!("OpenGL på samma kort går inte att få i gång utan fönster, av {count} kort i EGL"))
    }

    pub fn name(&self) -> String {
        let text = call!(self.at(c"glGetString"), *const c_char, 0x1f01 => u32);
        // SAFETY: OpenGL:s egen text.
        if text.is_null() { "okänt".into() } else { unsafe { CStr::from_ptr(text) }.to_string_lossy().into_owned() }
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
            return Err(format!("OpenGL ger ingen yta på {w}x{h}"));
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

/// Avkodar allt och lämnar bilderna i ordning. Några väntar i kö, som i spelaren.
struct Film<'a> {
    decoder: Decoder,
    packets: std::slice::Iter<'a, Packet>,
    ready: VecDeque<Arc<Picture>>,
    ended: bool,
}

/// Så många bilder ligger färdiga i förväg.
const AHEAD: usize = 4;

impl<'a> Film<'a> {
    fn new(codec: Codec, packets: &'a [Packet], choice: &Choice) -> Res<Self> {
        let mut decoder = Decoder::new(codec, &[]).ok_or("Avkodaren går inte att starta.")?;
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

/// Sant när varje bild ritades direkt från kortet och blev som från minnet.
pub fn compare(codec: Codec, packets: &[Packet], again: usize, choice: &Choice, screen: &mut Screen, renderer: &mut Renderer, out: &mut String) -> Res<bool> {
    let (mut count, mut direct, mut same, mut most) = (0, 0, 0, 0);
    let (mut card, mut software) = (Film::new(codec, packets, choice)?, Film::new(codec, packets, &Choice::No)?);
    let (mut a, mut b) = (Vec::new(), Vec::new());
    loop {
        let (picture, other) = match (card.next(), software.next()) {
            (Some(picture), Some(other)) => (picture, other),
            (None, None) => break,
            _ => return Err("olika många bilder".into()),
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
    let _ = writeln!(out, "{direct} av {count} bilder ritades direkt från kortet");
    let _ = writeln!(out, "{same} av {count} blev exakt som från programvaran, den största skillnaden är {most} steg av 255");
    let error = screen.error();
    if error != 0 {
        let _ = writeln!(out, "OpenGL säger fel {error:#x}");
    }
    drop((card, software));
    let longer = vec![packets; again].concat();
    for (name, on) in [("direkt", true), ("genom minnet", false)].into_iter().filter(|_| again > 0) {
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
        let _ = write!(out, "  {name}: {:.0} bilder/s", f64::from(count) / time.max(1e-6));
        if let Some((now, then)) = processor().zip(used) {
            let _ = write!(out, ", {:.2} ms processortid per bild", (now - then).as_secs_f64() * 1e3 / f64::from(count.max(1)));
        }
        out.push('\n');
    }
    renderer.draw(None, None, screen.framebuffer, 1, 1, true);
    renderer.set_direct(true);
    // Tio bitar ligger på olika sätt i texturen, så där kan avrundningen skilja ett steg.
    Ok(count > 0 && direct == count && most <= 1 && error == 0)
}

/// På datorns kort. `Err` när det inte går att prova här.
pub fn run(codec: Codec, packets: &[Packet], again: usize, out: &mut String) -> Res<bool> {
    let kind = match codec {
        Codec::H264 => card::Codec::H264,
        Codec::Vp9 => card::Codec::Vp9,
        Codec::Av1 => card::Codec::Av1,
        _ => card::Codec::Hevc,
    };
    draw(codec, packets, again, &Choice::Direct, || card::reachable(kind), out)
}

/// Som `run`, med ett visst kort.
#[allow(dead_code)]
pub fn run_with(codec: Codec, packets: &[Packet], again: usize, choice: &Choice, out: &mut String) -> Res<bool> {
    draw(codec, packets, again, choice, || Ok(()), out)
}

fn draw(codec: Codec, packets: &[Packet], again: usize, choice: &Choice, reachable: impl Fn() -> Res<()>, out: &mut String) -> Res<bool> {
    let mut tried = Vec::new();
    let found = Screen::find(|screen| {
        // SAFETY: sammanhanget är aktivt i den här tråden tills `screen` släpps,
        // och `renderer` släpps före.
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
