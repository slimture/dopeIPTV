//! Tar emot bilder från Androids MediaCodec utan att de går genom processorn. Bufferten
//! öppnas som en EGLImage, och kortet kopierar den till två vanliga texturer: en med
//! ljusstyrkan och en med färgerna. Så ritas bilden precis som när den kommer genom minnet.
//!
//! En sådan buffert läser OpenGL annars redan omräknad till rött, grönt och blått, på
//! drivrutinens sätt. GL_EXT_YUV_target ger bildens egna värden, men säger inte hur färgen
//! läggs ut mellan sina punkter. Därför jämförs det kortet läste med samma punkter ur datorns
//! minne, tills det är bevisat att de är lika. Är de inte det går bilderna genom minnet:
//! hellre rätt färger den vägen än fel färger direkt.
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
/// Så många bilder kan vara på väg till skärmen på en gång.
const SETS: usize = 3;

const VERTEX: &CStr = c"#version 300 es
void main() {
    gl_Position = vec4(gl_VertexID == 1 ? 3.0 : -1.0, gl_VertexID == 2 ? 3.0 : -1.0, 0.0, 1.0);
}
";

/// `at.xy` är där bilden börjar i bufferten, och `at.zw` ett genom buffertens mått.
/// `way.xy` är var i sin ruta om två gånger två punkter färgen läses. `way.x` är noll för
/// ljusstyrkan. `way.z` är skalan: tio bitar som ligger överst i sexton är en aning för små.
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

/// Ett sätt att få fram färgens egna punkter: var i rutan, och om kortet får blanda.
/// Mitt i rutan, till vänster eller i hörnet: så kan drivrutinen tro att färgen ligger.
type Way = ([f32; 2], i32, f32);

const WAYS: [([f32; 2], i32); 5] = [([1.0, 1.0], LINEAR), ([0.5, 1.0], LINEAR), ([0.5, 0.5], NEAREST), ([0.5, 0.5], LINEAR), ([1.0, 1.0], NEAREST)];

#[derive(Default)]
struct Set {
    textures: [u32; 2],
    /// Bredd, höjd och om det är tio bitar.
    made_for: Option<(usize, usize, bool)>,
}

/// En buffert som kortet kan läsa ännu.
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
    /// Sättet som ger rätt färger för buffertar av den här sorten, och om det är bevisat.
    way: Option<(((usize, usize), bool), Way, bool)>,
    leaving: Vec<Leaving>,
}

// SAFETY: som för `Renderer`: allt sker där sammanhanget är aktivt.
unsafe impl Send for Share {}

/// Bilden, om den ligger i en av MediaCodecs buffertar.
fn surface(picture: &Picture) -> Option<&Surface> {
    let Pixels::Card { owner, at } = &picture.pixels else { return None };
    let surface = owner.any().downcast_ref::<Surface>()?;
    (surface.shape.visible == (at.0, at.1, picture.format.width, picture.format.height)).then_some(surface)
}

/// En rad ur bilden, och raden under, att jämföra med. Bara den del där de skiljer sig nog
/// för att fel läge ska synas bevisar något.
struct Proof {
    /// Plan för plan: raden, och dess punkter.
    rows: Vec<(usize, Vec<Vec<u16>>)>,
    /// Räcker det för att skilja lägena åt?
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
    /// `None` när OpenGL inte kan ta emot något.
    ///
    /// # Safety
    /// Sammanhanget är aktivt, som för `Renderer`.
    pub unsafe fn new(get: Get) -> Option<Self> {
        let own = |name: &CStr| {
            let found = get(name);
            if found.is_null() { system(name) } else { found }
        };
        // Utan den är det inte en telefon.
        if own(c"eglGetNativeClientBufferANDROID").is_null() {
            return None;
        }
        // SAFETY: enligt ovan.
        let made = unsafe { Self::made(get, &own) };
        made.map_err(refuse).ok()
    }

    unsafe fn made(get: Get, own: Get) -> Result<Self, &'static str> {
        let missing = "OpenGL saknar det som behövs";
        // SAFETY: sammanhanget är aktivt.
        unsafe {
            if !has(get, c"GL_EXT_YUV_target") {
                return Err("OpenGL saknar EXT_YUV_target, och skulle räkna om färgerna själv");
            }
            let (f, egl) = (Calls::load(own).ok_or(missing)?, Egl::load(own).ok_or(missing)?);
            let version = (f.get_string)(0x1f02);
            if version.is_null() || !CStr::from_ptr(version).to_string_lossy().contains("OpenGL ES 3") {
                return Err("det är inte OpenGL ES 3");
            }
            let display = (egl.display)();
            let names = if display.is_null() { null() } else { (egl.query)(display, 0x3055) };
            let names = if names.is_null() { String::new() } else { CStr::from_ptr(names).to_string_lossy().into_owned() };
            if !["EGL_ANDROID_get_native_client_buffer", "EGL_ANDROID_image_native_buffer"].iter().all(|name| names.split(' ').any(|n| n == *name)) {
                return Err("EGL kan inte öppna kretsens bilder");
            }
            let mut new = Self { f, egl, viewer: None, program: 0, array: 0, framebuffers: [0; 2], sets: Default::default(), set: 0, way: None, leaving: Vec::new() };
            new.program = new.build().ok_or("OpenGL godkänner inte ritprogrammet för kretsens bilder")?;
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
        // SAFETY: sammanhanget är aktivt, och texterna slutar med en nolla.
        unsafe {
            let program = (f.create_program)();
            for (kind, text) in [(0x8b31, VERTEX), (0x8b30, FRAGMENT)] {
                let shader = (f.create_shader)(kind);
                (f.shader_source)(shader, 1, &text.as_ptr(), null());
                (f.compile_shader)(shader);
                (f.attach_shader)(program, shader);
                // Försvinner med ritprogrammet.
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

    /// Tar emot bilder från kretsen, eller låter dem gå genom minnet.
    pub fn enable(&mut self, on: bool) {
        self.viewer = on.then(Viewer::new);
    }

    /// Texturerna med bildens ljusstyrka och färger, om kretsens buffert gick att läsa.
    /// Anropas en gång när bilden är ny.
    ///
    /// # Safety
    /// Som `new`.
    pub unsafe fn textures(&mut self, picture: &Arc<Picture>) -> Option<[u32; 2]> {
        self.viewer.as_ref()?;
        let surface = surface(picture)?;
        // SAFETY: enligt ovan. Det som var valt väljs igen, för den som ritar har redan
        // ställt in sin yta.
        let result = unsafe {
            let f = &self.f;
            let (mut read, mut draw, mut pack) = (0, 0, 0);
            (f.get_integer)(0x8caa, &mut read);
            (f.get_integer)(0x8ca6, &mut draw);
            (f.get_integer)(0x88ed, &mut pack);
            let dither = (f.is_enabled)(0x0bd0) != 0;
            (f.disable)(0x0bd0);
            (f.bind_buffer)(0x88eb, 0);
            // Gamla fel är någon annans.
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
            // Den här bilden går genom minnet, och resten också.
            self.viewer = None;
            refuse(why);
            return None;
        }
        Some(self.sets[self.set].textures)
    }

    unsafe fn convert(&mut self, picture: &Arc<Picture>, surface: &Surface) -> Result<(), &'static str> {
        let refused = "OpenGL tog inte emot kretsens bild";
        let buffer = surface.hardware().ok_or("kretsens bilder går inte att dela")?;
        self.set = (self.set + 1) % SETS;
        // SAFETY: bufferten lever så länge bilden gör det, och bilden hålls kvar i `leaving`
        // tills kortet är klart. Bilden var färdigskriven när den hämtades ur läsaren.
        unsafe {
            let (f, egl) = (&self.f, &self.egl);
            let client = (egl.buffer)(buffer);
            if client.is_null() {
                return Err(refused);
            }
            // Innehållet ska vara kvar när bilden öppnas.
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

    /// Kopierar bilden till vanliga texturer, på ett sätt som ger rätt färger.
    unsafe fn read(&mut self, surface: &Surface, texture: u32) -> Result<(), &'static str> {
        let wrong = "OpenGL ger inte bildens egna färger";
        let (_, _, _, height) = surface.shape.visible;
        let deep = surface.shape.deep;
        // SAFETY: sammanhanget är aktivt.
        unsafe {
            if !self.prepare(surface) {
                return Err("OpenGL kan inte göra texturer för kretsens bild");
            }
            let kind = (surface.size, deep);
            if let Some((_, way, proven)) = self.way.filter(|way| way.0 == kind) {
                self.paint(surface, texture, way);
                if proven {
                    return Ok(());
                }
                // Tills det är bevisat prövas varje bild som har något att visa.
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

    /// Texturer i bildens storlek, och ytorna som ritar i dem.
    unsafe fn prepare(&mut self, surface: &Surface) -> bool {
        let (_, _, width, height) = surface.shape.visible;
        let deep = surface.shape.deep;
        let (f, set) = (&self.f, &mut self.sets[self.set]);
        // SAFETY: sammanhanget är aktivt.
        unsafe {
            let new = set.made_for != Some((width, height, deep));
            if new && set.made_for.take().is_some() {
                // Nya texturer har inga mellanstorlekar kvar från de gamla.
                (f.delete_textures)(2, set.textures.as_ptr());
                (f.gen_textures)(2, set.textures.as_mut_ptr());
            }
            for n in 0..2 {
                let (w, h) = (width.div_ceil(1 << n) as i32, height.div_ceil(1 << n) as i32);
                if new {
                    // GL_RGB10_A2 går att rita i överallt, och det gör inte sexton bitar.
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
        // SAFETY: sammanhanget är aktivt, och `plane0` är vald av den som ritar.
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

    /// Är det kortet ritade samma punkter som i minnet?
    unsafe fn fits(&self, surface: &Surface, proof: &Proof) -> bool {
        let f = &self.f;
        let width = surface.shape.visible.2;
        let mut out = vec![0u32; width];
        proof.rows.iter().enumerate().all(|(n, (y, row))| {
            let plane = usize::from(n > 0);
            // SAFETY: en rad ryms i `out`, med fyra byte per punkt, och ingen buffert är vald.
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
        // SAFETY: kortet är klart med bilden. Den släpps sist, när inget pekar på bufferten.
        unsafe {
            if !gone.fence.is_null() {
                (self.f.delete_fence)(gone.fence);
            }
            (self.f.delete_textures)(1, &gone.texture);
            (self.egl.destroy)((self.egl.display)(), gone.image);
        }
        drop(gone.picture);
    }

    /// Släpper det som kortet är klart med.
    ///
    /// # Safety
    /// Som `new`.
    pub unsafe fn sweep(&mut self) {
        while let Some(first) = self.leaving.first() {
            // Klar redan, klar nu, eller ett fel som aldrig blir bättre.
            // SAFETY: enligt ovan.
            if !first.fence.is_null() && !unsafe { matches!((self.f.wait)(first.fence, 1, 0), 0x911a | 0x911c | 0x911d) } {
                break;
            }
            let gone = self.leaving.remove(0);
            // SAFETY: enligt ovan.
            unsafe { self.delete(gone) };
        }
    }

    /// Lämnar alla bilder när inget mer ritas.
    ///
    /// # Safety
    /// Som `new`.
    pub unsafe fn settle(&mut self) {
        if self.leaving.is_empty() {
            return;
        }
        // SAFETY: enligt ovan. Efter `finish` är allt klart.
        unsafe {
            (self.f.finish)();
            for gone in std::mem::take(&mut self.leaving) {
                self.delete(gone);
            }
        }
    }

    /// När den som ritar släpps.
    ///
    /// # Safety
    /// Som `new`.
    pub unsafe fn end(&mut self) {
        // SAFETY: enligt ovan.
        unsafe {
            self.settle();
            (self.f.delete_program)(self.program);
            (self.f.delete_arrays)(1, &self.array);
            (self.f.delete_framebuffers)(2, self.framebuffers.as_ptr());
            self.sets.iter().for_each(|set| (self.f.delete_textures)(2, set.textures.as_ptr()));
        }
    }
}

/// EGL:s egna funktioner, om programmets `get` bara känner till OpenGL.
fn system(name: &CStr) -> *const c_void {
    #[cfg(target_os = "android")]
    if let Some(library) = crate::library::open(&[c"libEGL.so"]) {
        // SAFETY: öppnat nyss, och stängs aldrig.
        if let Ok(found) = unsafe { crate::library::find(library, name) } {
            return found.cast_const();
        }
        // SAFETY: som ovan. eglGetProcAddress ger tilläggen.
        if let Ok(get) = unsafe { crate::library::find(library, c"eglGetProcAddress") } {
            // SAFETY: så ser den ut enligt EGL.
            return unsafe { std::mem::transmute::<*mut c_void, unsafe extern "C" fn(*const c_char) -> *const c_void>(get)(name.as_ptr()) };
        }
    }
    let _ = name;
    null()
}
