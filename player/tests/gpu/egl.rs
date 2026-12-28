//! Det i EGL och OpenGL ES som öppnar en telefons buffertar, för den låtsade kretsen i
//! `ndk.rs`. Resten är Mesas riktiga OpenGL ES. Ritprogrammet översätts så att det läser
//! bufferten som en viss sorts drivrutin skulle göra, och kortet blir klart först när någon
//! har frågat några gånger: den som släpper en bild dessförinnan märks.
use super::ndk::{Buffer, opened};
use std::cell::{Cell, RefCell};
use std::collections::HashMap;
use std::ffi::{CStr, CString, c_char, c_void};
use std::sync::Arc;
use std::sync::atomic::Ordering::SeqCst;

/// Var drivrutinen tror att färgens punkter ligger, när den lägger ut dem på alla punkter.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub enum Place {
    #[default]
    Middle,
    Left,
    Corner,
    /// Blandar aldrig.
    Nearest,
    /// Blandar från närmaste punkt i ljusstyrkan, så att de egna värdena aldrig syns.
    Blurs,
    /// Räknar om till rött, grönt och blått fast den säger att den låter bli.
    Converts,
}

#[derive(Debug, Clone, Copy, Default)]
pub struct Driver {
    pub place: Place,
    /// Tio bitar läses som sexton.
    pub sixteen: bool,
    /// Tilläggen finns inte.
    pub without: bool,
    pub no_egl: bool,
    /// Den bilden går inte att öppna, eller inte att göra till en textur.
    pub refuse: Option<usize>,
    pub broken: Option<usize>,
}

type Get = Box<dyn Fn(&CStr) -> *const c_void>;

#[derive(Default)]
struct Here {
    get: Option<Get>,
    driver: Driver,
    images: HashMap<usize, Arc<Buffer>>,
    count: usize,
    targets: usize,
    program: u32,
    /// Buffertar som ritats ur sedan förra stängslet, och vad varje stängsel väntar på.
    current: Vec<Arc<Buffer>>,
    fences: HashMap<usize, (Vec<Arc<Buffer>>, usize)>,
}

thread_local! {
    static HERE: RefCell<Here> = RefCell::default();
    static ERROR: Cell<u32> = const { Cell::new(0) };
}

/// Bilder som har öppnats, och som är öppna.
pub fn count() -> (usize, usize) {
    HERE.with_borrow(|h| (h.count, h.images.len()))
}

macro_rules! real {
    ($name:literal, $($arg:expr => $kind:ty),*) => {{
        let at = HERE.with_borrow(|h| h.get.as_ref().unwrap()($name));
        // SAFETY: Mesas egen funktion, med rätt typer.
        unsafe { std::mem::transmute::<*const c_void, unsafe extern "C" fn($($kind),*) -> usize>(at)($($arg),*) }
    }};
}

extern "C" fn get_integer(what: u32, out: *mut i32) {
    real!(c"glGetIntegerv", what => u32, out => *mut i32);
    if what == 0x821d {
        // SAFETY: den som frågar äger platsen.
        unsafe { *out += 1 };
    }
}

extern "C" fn get_string(what: u32, n: u32) -> *const c_char {
    let mut count = 0;
    real!(c"glGetIntegerv", 0x821d => u32, &mut count => *mut i32);
    if n < count as u32 {
        return real!(c"glGetStringi", what => u32, n => u32) as *const c_char;
    }
    if HERE.with_borrow(|h| h.driver.without) { c"GL_PROV_ingenting".as_ptr() } else { c"GL_EXT_YUV_target".as_ptr() }
}

extern "C" fn get_error() -> u32 {
    let own = ERROR.take();
    if own != 0 { own } else { real!(c"glGetError",) as u32 }
}

extern "C" fn query(_: *mut c_void, what: i32) -> *const c_char {
    assert_eq!(what, 0x3055);
    if HERE.with_borrow(|h| h.driver.no_egl) { c"EGL_KHR_image_base".as_ptr() } else { c"EGL_KHR_image_base EGL_ANDROID_image_native_buffer EGL_ANDROID_get_native_client_buffer".as_ptr() }
}

extern "C" fn client(buffer: *const c_void) -> *mut c_void {
    buffer.cast_mut()
}

extern "C" fn create(_: *mut c_void, context: *mut c_void, kind: u32, buffer: *mut c_void, wishes: *const i32) -> *mut c_void {
    // SAFETY: listan slutar med EGL_NONE.
    assert!(context.is_null() && kind == 0x3140 && unsafe { std::slice::from_raw_parts(wishes, 3) } == [0x30d2, 1, 0x3038]);
    HERE.with_borrow_mut(|h| {
        h.count += 1;
        if h.driver.refuse == Some(h.count - 1) {
            return std::ptr::null_mut();
        }
        // SAFETY: bufferten kom från låtsasbiblioteket.
        let Some(buffer) = (unsafe { opened(buffer, |_, buffer| buffer.clone()) }) else { return std::ptr::null_mut() };
        // Öppen tills både bilden och allt som ritats ur den är borta.
        buffer.reads.fetch_add(1, SeqCst);
        h.images.insert(h.count, buffer);
        h.count as *mut c_void
    })
}

extern "C" fn destroy(_: *mut c_void, image: *mut c_void) -> u32 {
    let buffer = HERE.with_borrow_mut(|h| h.images.remove(&(image as usize)).expect("en öppen bild"));
    buffer.reads.fetch_sub(1, SeqCst);
    1
}

const EXTERNAL: u32 = 0x8d65;

extern "C" fn bind_texture(target: u32, texture: u32) {
    real!(c"glBindTexture", if target == EXTERNAL { 0x0de1 } else { target } => u32, texture => u32);
}

extern "C" fn use_program(program: u32) {
    HERE.with_borrow_mut(|h| h.program = program);
    real!(c"glUseProgram", program => u32);
}

extern "C" fn tex_parameter(target: u32, what: u32, value: i32) {
    if target != EXTERNAL {
        real!(c"glTexParameteri", target => u32, what => u32, value => i32);
    } else if what == 0x2800 {
        let program = HERE.with_borrow(|h| h.program);
        let mode = real!(c"glGetUniformLocation", program => u32, c"blends".as_ptr() => *const c_char) as i32;
        real!(c"glUniform1i", mode => i32, i32::from(value == 0x2601) => i32);
    } else {
        assert!(matches!((what, value), (0x2801, 0x2600 | 0x2601) | (0x2802 | 0x2803, 0x812f)), "det tar inte en sådan textur");
    }
}

/// Bufferten som en textur: ljusstyrkan i rött, och färgens egna punkter i hörnet av grönt
/// och blått.
extern "C" fn target_texture(target: u32, image: *mut c_void) {
    assert_eq!(target, EXTERNAL);
    let (buffer, broken, sixteen) = HERE.with_borrow_mut(|h| {
        h.targets += 1;
        let buffer = h.images[&(image as usize)].clone();
        buffer.reads.fetch_add(1, SeqCst);
        h.current.push(buffer.clone());
        (buffer, h.driver.broken == Some(h.targets - 1), h.driver.sixteen)
    });
    if broken {
        return ERROR.set(0x502);
    }
    let (w, h) = buffer.size;
    let mut data = vec![[0f32; 4]; w * h];
    for (n, (begin, row, step)) in buffer.planes.into_iter().enumerate() {
        let shift = usize::from(n > 0);
        for y in 0..h >> shift {
            for x in 0..w >> shift {
                let at = begin + y * row + x * step;
                data[y * w + x][n] = match (buffer.deep, sixteen) {
                    (false, _) => f32::from(buffer.data[at]) / 255.0,
                    (true, true) => f32::from(u16::from_le_bytes([buffer.data[at], buffer.data[at + 1]])) / 65535.0,
                    (true, false) => f32::from(u16::from_le_bytes([buffer.data[at], buffer.data[at + 1]]) >> 6) / 1023.0,
                };
            }
        }
    }
    for (what, value) in [(0x0cf5, 4), (0x0cf2, 0), (0x0cf3, 0), (0x0cf4, 0)] {
        real!(c"glPixelStorei", what => u32, value => i32);
    }
    real!(c"glTexImage2D", 0x0de1 => u32, 0 => i32, 0x8814 => i32, w as i32 => i32, h as i32 => i32, 0 => i32, 0x1908 => u32, 0x1406 => u32, data.as_ptr().cast() => *const c_void);
    for (what, value) in [(0x2800, 0x2600), (0x2801, 0x2600), (0x2802, 0x812f), (0x2803, 0x812f)] {
        real!(c"glTexParameteri", 0x0de1 => u32, what => u32, value => i32);
    }
}

extern "C" fn shader_source(shader: u32, count: i32, texts: *const *const c_char, lengths: *const i32) {
    let one = |n: usize| {
        // SAFETY: texten är så lång som ritaren säger, eller slutar med en nolla.
        let text = unsafe { if lengths.is_null() { CStr::from_ptr(*texts.add(n)).to_bytes() } else { std::slice::from_raw_parts((*texts.add(n)).cast(), *lengths.add(n) as usize) } };
        String::from_utf8(text.to_vec()).unwrap()
    };
    let texts: Vec<String> = (0..count as usize).map(one).collect();
    let mut text = texts.concat();
    if text.contains("__samplerExternal2DY2YEXT") {
        let from = match HERE.with_borrow(|h| h.driver.place) {
            Place::Middle | Place::Converts => "bool near = blends == 0; vec2 i = (p - 1.0) / 2.0;",
            Place::Left => "bool near = blends == 0; vec2 i = (p - vec2(0.5, 1.0)) / 2.0;",
            Place::Corner => "bool near = false; vec2 i = (p - 0.5) / 2.0;",
            Place::Nearest => "bool near = true; vec2 i = vec2(0.0);",
            Place::Blurs => "bool near = false; vec2 i = (floor(p) - 0.5) / 2.0;",
        };
        let convert = if HERE.with_borrow(|h| h.driver.place == Place::Converts) { "return vec4(y + 1.4 * (c.y - 0.5), y - 0.5 * (c.x - 0.5), y + 1.8 * (c.x - 0.5), 1.0);" } else { "" };
        let own = format!(
            "uniform highp sampler2D plane;
uniform int blends;
vec2 one(ivec2 at) {{ return texelFetch(plane, clamp(at, ivec2(0), textureSize(plane, 0) / 2 - 1), 0).gb; }}
vec4 yuv(vec2 at) {{
    vec2 p = at * vec2(textureSize(plane, 0));
    float y = texelFetch(plane, ivec2(floor(p)), 0).r;
    {from}
    ivec2 b = ivec2(floor(i));
    vec2 f = i - floor(i);
    vec2 c = near ? one(ivec2(floor(p / 2.0))) : mix(mix(one(b), one(b + ivec2(1, 0)), f.x), mix(one(b + ivec2(0, 1)), one(b + ivec2(1, 1)), f.x), f.y);
    {convert}
    return vec4(y, c, 1.0);
}}
"
        );
        assert!(text.contains("#extension GL_EXT_YUV_target : require\n"));
        text = text.replace("#extension GL_EXT_YUV_target : require\n", "").replace("uniform highp __samplerExternal2DY2YEXT plane;\n", &own).replace("texture(plane,", "yuv(");
    }
    let text = CString::new(text).unwrap();
    real!(c"glShaderSource", shader => u32, 1 => i32, &text.as_ptr() => *const *const c_char, std::ptr::null() => *const i32);
}

extern "C" fn fence(_: u32, _: u32) -> *mut c_void {
    HERE.with_borrow_mut(|h| {
        let name = h.fences.keys().max().copied().unwrap_or(0) + 1;
        let current = std::mem::take(&mut h.current);
        h.fences.insert(name, (current, 0));
        name as *mut c_void
    })
}

/// Så många gånger får någon fråga innan kortet är klart.
const READY: usize = 3;

fn done(buffers: &mut Vec<Arc<Buffer>>) {
    buffers.drain(..).for_each(|buffer| {
        buffer.reads.fetch_sub(1, SeqCst);
    });
}

extern "C" fn finish() {
    real!(c"glFinish",);
    HERE.with_borrow_mut(|h| {
        done(&mut h.current);
        h.fences.values_mut().for_each(|(buffers, asked)| {
            *asked = READY;
            done(buffers);
        });
    });
}

extern "C" fn client_wait(fence: *mut c_void, _: u32, _: u64) -> u32 {
    HERE.with_borrow_mut(|h| {
        let (buffers, asked) = h.fences.get_mut(&(fence as usize)).expect("ett stängsel");
        *asked += 1;
        if *asked < READY {
            return 0x911b;
        }
        done(buffers);
        0x911c
    })
}

/// Den som släpper stängslet i förväg får inte bufferten i förväg.
extern "C" fn delete_fence(fence: *mut c_void) {
    HERE.with_borrow_mut(|h| {
        let (mut buffers, _) = h.fences.remove(&(fence as usize)).expect("ett stängsel");
        h.current.append(&mut buffers);
    });
}

/// OpenGL ES på den här telefonen, ovanpå `get`.
pub fn over(get: Get, driver: Driver) -> impl Fn(&CStr) -> *const c_void {
    HERE.set(Here { get: Some(get), driver, ..Here::default() });
    |name| match name.to_bytes() {
        b"glGetIntegerv" => get_integer as *const c_void,
        b"glGetStringi" => get_string as *const c_void,
        b"glGetError" => get_error as *const c_void,
        b"eglQueryString" => query as *const c_void,
        b"eglGetNativeClientBufferANDROID" => client as *const c_void,
        b"eglCreateImageKHR" => create as *const c_void,
        b"eglDestroyImageKHR" => destroy as *const c_void,
        b"glEGLImageTargetTexture2DOES" => target_texture as *const c_void,
        b"glBindTexture" => bind_texture as *const c_void,
        b"glTexParameteri" => tex_parameter as *const c_void,
        b"glUseProgram" => use_program as *const c_void,
        b"glShaderSource" => shader_source as *const c_void,
        b"glFinish" => finish as *const c_void,
        b"glFenceSync" => fence as *const c_void,
        b"glClientWaitSync" => client_wait as *const c_void,
        b"glDeleteSync" => delete_fence as *const c_void,
        _ => HERE.with_borrow(|h| h.get.as_ref().unwrap()(name)),
    }
}
