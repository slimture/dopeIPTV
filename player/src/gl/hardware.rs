//! Receives pictures from Android's MediaCodec without them going through the CPU. The buffer
//! is opened as an EGLImage, and the GPU copies it to two ordinary textures: one with
//! luma and one with chroma. This way the picture is drawn exactly as when it comes through memory.
//!
//! OpenGL otherwise reads such a buffer already converted to red, green and blue, in the driver's way.
//! GL_EXT_YUV_target gives the picture's own values, but does not say how the chroma is spread out
//! between its samples. Therefore what the GPU read is compared with the same pixels from the
//! computer's memory, until it is proven that they are equal. If they are not, the pictures go through
//! memory: better the right colors that way than the wrong colors directly.
use super::share::{functions, has};
use crate::video::mediacodec::{Surface, Viewer, refuse};
use crate::video::{Picture, Pixels};
use std::ffi::{CStr, c_char, c_void};
use std::ptr::{null, null_mut};
use std::sync::Arc;

type Get<'a> = &'a dyn Fn(&CStr) -> *const c_void;

functions! {
    Calls {
        get_error = c"glGetError"() -> u32;
        get_integer = c"glGetIntegerv"(u32, *mut i32);
        get_string = c"glGetString"(u32) -> *const c_char;
        is_enabled = c"glIsEnabled"(u32) -> u8;
        enable = c"glEnable"(u32);
        disable = c"glDisable"(u32);
        gen_textures = c"glGenTextures"(i32, *mut u32);
        delete_textures = c"glDeleteTextures"(i32, *const u32);
        bind_texture = c"glBindTexture"(u32, u32);
        tex_parameter = c"glTexParameteri"(u32, u32, i32);
        tex_image = c"glTexImage2D"(u32, i32, i32, i32, i32, i32, u32, u32, *const c_void);
        gen_framebuffers = c"glGenFramebuffers"(i32, *mut u32);
        delete_framebuffers = c"glDeleteFramebuffers"(i32, *const u32);
        bind_framebuffer = c"glBindFramebuffer"(u32, u32);
        framebuffer_texture = c"glFramebufferTexture2D"(u32, u32, u32, u32, i32);
        check = c"glCheckFramebufferStatus"(u32) -> u32;
        gen_arrays = c"glGenVertexArrays"(i32, *mut u32);
        delete_arrays = c"glDeleteVertexArrays"(i32, *const u32);
        bind_array = c"glBindVertexArray"(u32);
        create_shader = c"glCreateShader"(u32) -> u32;
        shader_source = c"glShaderSource"(u32, i32, *const *const c_char, *const i32);
        compile_shader = c"glCompileShader"(u32);
        delete_shader = c"glDeleteShader"(u32);
        create_program = c"glCreateProgram"() -> u32;
        attach_shader = c"glAttachShader"(u32, u32);
        link_program = c"glLinkProgram"(u32);
        program_value = c"glGetProgramiv"(u32, u32, *mut i32);
        delete_program = c"glDeleteProgram"(u32);
        use_program = c"glUseProgram"(u32);
        uniform_location = c"glGetUniformLocation"(u32, *const c_char) -> i32;
        uniform_int = c"glUniform1i"(i32, i32);
        uniform_four = c"glUniform4f"(i32, f32, f32, f32, f32);
        viewport = c"glViewport"(i32, i32, i32, i32);
        draw = c"glDrawArrays"(u32, i32, i32);
        bind_buffer = c"glBindBuffer"(u32, u32);
        pixel_store = c"glPixelStorei"(u32, i32);
        read_pixels = c"glReadPixels"(i32, i32, i32, i32, u32, u32, *mut c_void);
        finish = c"glFinish"();
        fence = c"glFenceSync"(u32, u32) -> *mut c_void;
        wait = c"glClientWaitSync"(*mut c_void, u32, u64) -> u32;
        delete_fence = c"glDeleteSync"(*mut c_void);
        target_texture = c"glEGLImageTargetTexture2DOES"(u32, *mut c_void);
    }
    Egl {
        display = c"eglGetCurrentDisplay"() -> *mut c_void;
        query = c"eglQueryString"(*mut c_void, i32) -> *const c_char;
        buffer = c"eglGetNativeClientBufferANDROID"(*const c_void) -> *mut c_void;
        create = c"eglCreateImageKHR"(*mut c_void, *mut c_void, u32, *mut c_void, *const i32) -> *mut c_void;
        destroy = c"eglDestroyImageKHR"(*mut c_void, *mut c_void) -> u32;
    }
}

const TEXTURE: u32 = 0x0de1;
const EXTERNAL: u32 = 0x8d65;
const FRAMEBUFFER: u32 = 0x8d40;
const COLOUR: u32 = 0x8ce0;
const COMPLETE: u32 = 0x8cd5;
const NEAREST: i32 = 0x2600;
const LINEAR: i32 = 0x2601;
const CLAMP: i32 = 0x812f;
/// How many pictures can be on their way to the screen at once.
const SETS: usize = 3;

const VERTEX: &CStr = c"#version 300 es
void main() {
    gl_Position = vec4(gl_VertexID == 1 ? 3.0 : -1.0, gl_VertexID == 2 ? 3.0 : -1.0, 0.0, 1.0);
}
";

/// `at.xy` is where the picture starts in the buffer, and `at.zw` is one over the dimensions of the
/// buffer. `way.xy` is where in its square of two by two pixels the chroma is read. `way.x` is zero for
/// luma. `way.z` is the scale: ten bits at the top of sixteen are slightly too small.
const FRAGMENT: &CStr = c"#version 300 es
#extension GL_EXT_YUV_target : require
precision highp float;
precision highp int;
uniform highp __samplerExternal2DY2YEXT plane;
uniform vec4 at;
uniform vec4 way;
out vec4 value;
void main() {
    vec2 here = floor(gl_FragCoord.xy);
    if (way.x == 0.0) {
        value = vec4(texture(plane, (at.xy + here + 0.5) * at.zw).r * way.z, 0.0, 0.0, 1.0);
    } else {
        value = vec4(texture(plane, (at.xy + here * 2.0 + way.xy) * at.zw).gb * way.z, 0.0, 1.0);
    }
}
";

/// A way to get the chroma's own samples: where in the square, and whether the GPU may blend. In the
/// middle of the square, to the left or in the corner: that is where the driver may think the chroma
/// lies.
type Way = ([f32; 2], i32, f32);

const WAYS: [([f32; 2], i32); 5] = [([1.0, 1.0], LINEAR), ([0.5, 1.0], LINEAR), ([0.5, 0.5], NEAREST), ([0.5, 0.5], LINEAR), ([1.0, 1.0], NEAREST)];

#[derive(Default)]
struct Set {
    textures: [u32; 2],
    /// Width, height and whether it is ten bits.
    made_for: Option<(usize, usize, bool)>,
}

/// A buffer that the GPU may still read.
struct Leaving {
    picture: Arc<Picture>,
    image: *mut c_void,
    texture: u32,
    fence: *mut c_void,
}

pub struct Share {
    f: Calls,
    egl: Egl,
    viewer: Option<Viewer>,
    program: u32,
    array: u32,
    framebuffers: [u32; 2],
    sets: [Set; SETS],
    set: usize,
    /// The way that gives the right colors for buffers of this kind, and whether it is proven.
    way: Option<(((usize, usize), bool), Way, bool)>,
    leaving: Vec<Leaving>,
}

// SAFETY: as for `Renderer`: everything happens where the context is current.
unsafe impl Send for Share {}

/// The picture, if it is in one of MediaCodec's buffers.
fn surface(picture: &Picture) -> Option<&Surface> {
    let Pixels::Card { owner, at } = &picture.pixels else { return None };
    let surface = owner.any().downcast_ref::<Surface>()?;
    (surface.shape.visible == (at.0, at.1, picture.format.width, picture.format.height)).then_some(surface)
}

/// A row from the picture, and the row below, to compare with. Only the part where they differ enough
/// for a wrong position to show proves anything.
struct Proof {
    /// Plane by plane: the row, and its samples.
    rows: Vec<(usize, Vec<Vec<u16>>)>,
    /// Is it enough to tell the positions apart?
    strong: bool,
}

impl Proof {
    fn new(surface: &Surface, height: usize) -> Option<Self> {
        let chroma = height.div_ceil(2);
        let edge = if surface.shape.deep { 32 } else { 8 };
        let mut places: Vec<usize> = [1, 3, 5, 7].iter().flat_map(|n| [chroma * n / 8, (chroma * n / 8 + 1).min(chroma - 1)]).collect();
        places.dedup();
        let mut rows = vec![(0, vec![])];
        rows[0] = (height / 2, vec![surface.row(0, height / 2)?]);
        for &y in &places {
            rows.push((y, vec![surface.row(1, y)?, surface.row(2, y)?]));
        }
        let far = |a: &u16, b: &u16| a.abs_diff(*b) >= edge;
        let across = rows[1..].iter().flat_map(|(_, row)| row).map(|row| row.windows(2).filter(|w| far(&w[0], &w[1])).count()).sum::<usize>();
        let down = rows[1..].windows(2).filter(|w| w[1].0 == w[0].0 + 1).flat_map(|w| w[0].1.iter().zip(&w[1].1)).map(|(a, b)| a.iter().zip(b).filter(|(a, b)| far(a, b)).count()).sum::<usize>();
        Some(Self { rows, strong: across >= 4 && down >= 4 })
    }
}

impl Share {
    /// `None` when OpenGL cannot receive anything.
    ///
    /// # Safety
    /// The context is current, as for `Renderer`.
    pub unsafe fn new(get: Get) -> Option<Self> {
        let own = |name: &CStr| {
            let found = get(name);
            if found.is_null() { system(name) } else { found }
        };
        // Without it, it is not a phone.
        if own(c"eglGetNativeClientBufferANDROID").is_null() {
            return None;
        }
        // SAFETY: as stated above.
        let made = unsafe { Self::made(get, &own) };
        made.map_err(refuse).ok()
    }

    unsafe fn made(get: Get, own: Get) -> Result<Self, &'static str> {
        let missing = "OpenGL lacks what is needed";
        // SAFETY: the context is current.
        unsafe {
            if !has(get, c"GL_EXT_YUV_target") {
                return Err("OpenGL lacks EXT_YUV_target, and would convert the colors itself");
            }
            let (f, egl) = (Calls::load(own).ok_or(missing)?, Egl::load(own).ok_or(missing)?);
            let version = (f.get_string)(0x1f02);
            if version.is_null() || !CStr::from_ptr(version).to_string_lossy().contains("OpenGL ES 3") {
                return Err("it is not OpenGL ES 3");
            }
            let display = (egl.display)();
            let names = if display.is_null() { null() } else { (egl.query)(display, 0x3055) };
            let names = if names.is_null() { String::new() } else { CStr::from_ptr(names).to_string_lossy().into_owned() };
            if !["EGL_ANDROID_get_native_client_buffer", "EGL_ANDROID_image_native_buffer"].iter().all(|name| names.split(' ').any(|n| n == *name)) {
                return Err("EGL can't open the chip's pictures");
            }
            let mut new = Self { f, egl, viewer: None, program: 0, array: 0, framebuffers: [0; 2], sets: Default::default(), set: 0, way: None, leaving: Vec::new() };
            new.program = new.build().ok_or("OpenGL rejects the drawing program for the chip's pictures")?;
            (new.f.gen_arrays)(1, &mut new.array);
            (new.f.gen_framebuffers)(2, new.framebuffers.as_mut_ptr());
            for set in &mut new.sets {
                (new.f.gen_textures)(2, set.textures.as_mut_ptr());
            }
            new.viewer = Some(Viewer::new());
            Ok(new)
        }
    }

    unsafe fn build(&self) -> Option<u32> {
        let f = &self.f;
        // SAFETY: the context is current, and the texts end with a zero.
        unsafe {
            let program = (f.create_program)();
            for (kind, text) in [(0x8b31, VERTEX), (0x8b30, FRAGMENT)] {
                let shader = (f.create_shader)(kind);
                (f.shader_source)(shader, 1, &text.as_ptr(), null());
                (f.compile_shader)(shader);
                (f.attach_shader)(program, shader);
                // Disappears with the program.
                (f.delete_shader)(shader);
            }
            (f.link_program)(program);
            let mut good = 0;
            (f.program_value)(program, 0x8b82, &mut good);
            if good == 0 {
                (f.delete_program)(program);
            }
            (good != 0).then_some(program)
        }
    }

    /// Receives pictures from the hardware decoder, or lets them go through memory.
    pub fn enable(&mut self, on: bool) {
        self.viewer = on.then(Viewer::new);
    }

    /// The textures with the picture's luma and chroma, if the hardware decoder's buffer could be read.
    /// Called once when the picture is new.
    ///
    /// # Safety
    /// As for `new`.
    pub unsafe fn textures(&mut self, picture: &Arc<Picture>) -> Option<[u32; 2]> {
        self.viewer.as_ref()?;
        let surface = surface(picture)?;
        // SAFETY: as stated above. What was bound is bound again, because whoever draws has already
        // set up its surface.
        let result = unsafe {
            let f = &self.f;
            let (mut read, mut draw, mut pack) = (0, 0, 0);
            (f.get_integer)(0x8caa, &mut read);
            (f.get_integer)(0x8ca6, &mut draw);
            (f.get_integer)(0x88ed, &mut pack);
            let dither = (f.is_enabled)(0x0bd0) != 0;
            (f.disable)(0x0bd0);
            (f.bind_buffer)(0x88eb, 0);
            // Old errors are someone else's.
            (0..16).take_while(|_| (f.get_error)() != 0).for_each(drop);
            let result = self.convert(picture, surface);
            let f = &self.f;
            (f.bind_texture)(EXTERNAL, 0);
            (f.bind_array)(0);
            (f.use_program)(0);
            (f.bind_buffer)(0x88eb, pack as u32);
            (f.bind_framebuffer)(0x8ca8, read as u32);
            (f.bind_framebuffer)(0x8ca9, draw as u32);
            if dither {
                (f.enable)(0x0bd0);
            }
            (0..16).take_while(|_| (f.get_error)() != 0).for_each(drop);
            result
        };
        if let Err(why) = result {
            // This picture goes through memory, and the rest too.
            self.viewer = None;
            refuse(why);
            return None;
        }
        Some(self.sets[self.set].textures)
    }

    unsafe fn convert(&mut self, picture: &Arc<Picture>, surface: &Surface) -> Result<(), &'static str> {
        let refused = "OpenGL did not accept the chip's picture";
        let buffer = surface.hardware().ok_or("the chip's pictures can't be shared")?;
        self.set = (self.set + 1) % SETS;
        // SAFETY: the buffer lives as long as the picture does, and the picture is kept in `leaving`
        // until the GPU has finished. The picture was completely written when it was taken from the reader.
        unsafe {
            let (f, egl) = (&self.f, &self.egl);
            let client = (egl.buffer)(buffer);
            if client.is_null() {
                return Err(refused);
            }
            // The contents must remain when the image is opened.
            let image = (egl.create)((egl.display)(), null_mut(), 0x3140, client, [0x30d2, 1, 0x3038].as_ptr());
            if image.is_null() {
                return Err(refused);
            }
            let mut texture = 0;
            (f.gen_textures)(1, &mut texture);
            (f.bind_texture)(EXTERNAL, texture);
            (f.target_texture)(EXTERNAL, image);
            for (what, value) in [(0x2802, CLAMP), (0x2803, CLAMP)] {
                (f.tex_parameter)(EXTERNAL, what, value);
            }
            let good = (f.get_error)() == 0;
            let result = if good { self.read(surface, texture) } else { Err(refused) };
            let fence = (self.f.fence)(0x9117, 0);
            self.leaving.push(Leaving { picture: picture.clone(), image, texture, fence });
            result
        }
    }

    /// Copies the picture to ordinary textures, in a way that gives the right colors.
    unsafe fn read(&mut self, surface: &Surface, texture: u32) -> Result<(), &'static str> {
        let wrong = "OpenGL does not give the picture's own colors";
        let (_, _, _, height) = surface.shape.visible;
        let deep = surface.shape.deep;
        // SAFETY: the context is current.
        unsafe {
            if !self.prepare(surface) {
                return Err("OpenGL can't make textures for the chip's picture");
            }
            let kind = (surface.size, deep);
            if let Some((_, way, proven)) = self.way.filter(|way| way.0 == kind) {
                self.paint(surface, texture, way);
                if proven {
                    return Ok(());
                }
                // Until it is proven, every picture that has something to show is tested.
                let proof = Proof::new(surface, height).ok_or(wrong)?;
                if !proof.strong {
                    return Ok(());
                }
                if self.fits(surface, &proof) {
                    self.way = Some((kind, way, true));
                    return Ok(());
                }
            }
            let proof = Proof::new(surface, height).ok_or(wrong)?;
            let scales = if deep { &[1.0, 65535.0 / 65472.0][..] } else { &[1.0] };
            for (place, filter, scale) in scales.iter().flat_map(|&scale| WAYS.map(|(place, filter)| (place, filter, scale))) {
                let way = (place, filter, scale);
                self.paint(surface, texture, way);
                if self.fits(surface, &proof) {
                    self.way = Some((kind, way, proof.strong));
                    return Ok(());
                }
            }
        }
        Err(wrong)
    }

    /// Textures in the size of the picture, and the framebuffers that draw into them.
    unsafe fn prepare(&mut self, surface: &Surface) -> bool {
        let (_, _, width, height) = surface.shape.visible;
        let deep = surface.shape.deep;
        let (f, set) = (&self.f, &mut self.sets[self.set]);
        // SAFETY: the context is current.
        unsafe {
            let new = set.made_for != Some((width, height, deep));
            if new && set.made_for.take().is_some() {
                // New textures have no mipmaps left from the old ones.
                (f.delete_textures)(2, set.textures.as_ptr());
                (f.gen_textures)(2, set.textures.as_mut_ptr());
            }
            for n in 0..2 {
                let (w, h) = (width.div_ceil(1 << n) as i32, height.div_ceil(1 << n) as i32);
                if new {
                    // GL_RGB10_A2 can be drawn into everywhere, and sixteen bits cannot.
                    let (inside, outside, kind) = if deep { (0x8059, 0x1908, 0x8368) } else { [(0x8229, 0x1903, 0x1401), (0x822b, 0x8227, 0x1401)][n] };
                    (f.bind_texture)(TEXTURE, set.textures[n]);
                    (f.tex_image)(TEXTURE, 0, inside, w, h, 0, outside, kind, null());
                    for (what, value) in [(0x2800, LINEAR), (0x2801, LINEAR), (0x2802, CLAMP), (0x2803, CLAMP)] {
                        (f.tex_parameter)(TEXTURE, what, value);
                    }
                }
                (f.bind_framebuffer)(FRAMEBUFFER, self.framebuffers[n]);
                (f.framebuffer_texture)(FRAMEBUFFER, COLOUR, TEXTURE, set.textures[n], 0);
                if new && (f.check)(FRAMEBUFFER) != COMPLETE {
                    return false;
                }
            }
            set.made_for = Some((width, height, deep));
        }
        true
    }

    unsafe fn paint(&self, surface: &Surface, texture: u32, ([x, y], filter, scale): Way) {
        let f = &self.f;
        let (_, _, width, height) = surface.shape.visible;
        // SAFETY: the context is current, and `plane0` is bound by the caller that draws.
        unsafe {
            (f.use_program)(self.program);
            (f.bind_array)(self.array);
            (f.uniform_int)((f.uniform_location)(self.program, c"plane".as_ptr()), 0);
            let at = (f.uniform_location)(self.program, c"at".as_ptr());
            (f.uniform_four)(at, surface.from.0 as f32, surface.from.1 as f32, 1.0 / surface.size.0 as f32, 1.0 / surface.size.1 as f32);
            let way = (f.uniform_location)(self.program, c"way".as_ptr());
            (f.bind_texture)(EXTERNAL, texture);
            for n in 0..2 {
                let filter = if n == 0 { NEAREST } else { filter };
                (f.tex_parameter)(EXTERNAL, 0x2800, filter);
                (f.tex_parameter)(EXTERNAL, 0x2801, filter);
                (f.bind_framebuffer)(FRAMEBUFFER, self.framebuffers[n]);
                (f.viewport)(0, 0, width.div_ceil(1 << n) as i32, height.div_ceil(1 << n) as i32);
                (f.uniform_four)(way, if n == 0 { 0.0 } else { x }, y, scale, 0.0);
                (f.draw)(4, 0, 3);
            }
        }
    }

    /// Is what the GPU drew the same pixels as in memory?
    unsafe fn fits(&self, surface: &Surface, proof: &Proof) -> bool {
        let f = &self.f;
        let width = surface.shape.visible.2;
        let mut out = vec![0u32; width];
        proof.rows.iter().enumerate().all(|(n, (y, row))| {
            let plane = usize::from(n > 0);
            // SAFETY: a row fits in `out`, with four bytes per pixel, and no buffer is bound.
            unsafe {
                (f.bind_framebuffer)(FRAMEBUFFER, self.framebuffers[plane]);
                for (what, value) in [(0x0d05, 4), (0x0d02, 0), (0x0d03, 0), (0x0d04, 0)] {
                    (f.pixel_store)(what, value);
                }
                let kind = if surface.shape.deep { 0x8368 } else { 0x1401 };
                (f.read_pixels)(0, *y as i32, width.div_ceil(1 << plane) as i32, 1, 0x1908, kind, out.as_mut_ptr().cast());
                if (f.get_error)() != 0 {
                    return false;
                }
            }
            let got = |point: u32, channel: usize| if surface.shape.deep { point >> (10 * channel) & 1023 } else { u32::from(point.to_ne_bytes()[channel]) };
            row.iter().enumerate().all(|(channel, row)| row.iter().zip(&out).all(|(&right, &point)| got(point, channel).abs_diff(right.into()) <= 1))
        })
    }

    unsafe fn delete(&self, gone: Leaving) {
        // SAFETY: the GPU has finished with the picture. It is dropped last, when nothing points to the
        // buffer.
        unsafe {
            if !gone.fence.is_null() {
                (self.f.delete_fence)(gone.fence);
            }
            (self.f.delete_textures)(1, &gone.texture);
            (self.egl.destroy)((self.egl.display)(), gone.image);
        }
        drop(gone.picture);
    }

    /// Releases what the GPU has finished with.
    ///
    /// # Safety
    /// As for `new`.
    pub unsafe fn sweep(&mut self) {
        while let Some(first) = self.leaving.first() {
            // Finished already, finished now, or an error that never gets better.
            // SAFETY: as stated above.
            if !first.fence.is_null() && !unsafe { matches!((self.f.wait)(first.fence, 1, 0), 0x911a | 0x911c | 0x911d) } {
                break;
            }
            let gone = self.leaving.remove(0);
            // SAFETY: as stated above.
            unsafe { self.delete(gone) };
        }
    }

    /// Hands over all pictures when nothing more is drawn.
    ///
    /// # Safety
    /// As for `new`.
    pub unsafe fn settle(&mut self) {
        if self.leaving.is_empty() {
            return;
        }
        // SAFETY: as stated above. After `finish` everything has finished.
        unsafe {
            (self.f.finish)();
            for gone in std::mem::take(&mut self.leaving) {
                self.delete(gone);
            }
        }
    }

    /// When whoever draws is dropped.
    ///
    /// # Safety
    /// As for `new`.
    pub unsafe fn end(&mut self) {
        // SAFETY: as stated above.
        unsafe {
            self.settle();
            (self.f.delete_program)(self.program);
            (self.f.delete_arrays)(1, &self.array);
            (self.f.delete_framebuffers)(2, self.framebuffers.as_ptr());
            self.sets.iter().for_each(|set| (self.f.delete_textures)(2, set.textures.as_ptr()));
        }
    }
}

/// EGL's own functions, if the program's `get` only knows OpenGL.
fn system(name: &CStr) -> *const c_void {
    #[cfg(target_os = "android")]
    if let Some(library) = crate::library::open(&[c"libEGL.so"]) {
        // SAFETY: just opened, and never closed.
        if let Ok(found) = unsafe { crate::library::find(library, name) } {
            return found.cast_const();
        }
        // SAFETY: as above. eglGetProcAddress gives the extensions.
        if let Ok(get) = unsafe { crate::library::find(library, c"eglGetProcAddress") } {
            // SAFETY: this is its signature according to EGL.
            return unsafe { std::mem::transmute::<*mut c_void, unsafe extern "C" fn(*const c_char) -> *const c_void>(get)(name.as_ptr()) };
        }
    }
    let _ = name;
    null()
}
