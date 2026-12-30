//! Receives pictures from VideoToolbox on a Mac without them going through the CPU. The picture's
//! IOSurface becomes a texture, which the GPU copies to an ordinary one: OpenGL can only read the
//! surface as a rectangle, and the shader is written for ordinary textures. This way the picture is
//! drawn exactly as when it comes through memory. If it fails, whoever draws reads the pixels from
//! memory instead.
use crate::library::library;
use crate::video::toolbox::system::Image;
use crate::video::toolbox::{Buffer, Surface};
use crate::video::{Picture, Pixels};
use std::ffi::{CStr, c_int, c_void};
use std::sync::{Arc, Mutex, PoisonError};

type Get<'a> = &'a dyn Fn(&CStr) -> *const c_void;

library! { "OpenGL" in &[c"/System/Library/Frameworks/OpenGL.framework/OpenGL"];
    fn CGLGetCurrentContext() -> *mut c_void;
    fn CGLTexImageIOSurface2D(
        context: *mut c_void, target: u32, inside: u32, width: i32, height: i32, format: u32, kind: u32, surface: *const c_void, plane: u32,
    ) -> c_int;
}

super::share::functions! {
    Calls {
        get_error = c"glGetError"() -> u32;
        get_integer = c"glGetIntegerv"(u32, *mut i32);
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
        blit = c"glBlitFramebuffer"(i32, i32, i32, i32, i32, i32, i32, i32, u32, u32);
        finish = c"glFinish"();
        fence = c"glFenceSync"(u32, u32) -> *mut c_void;
        wait = c"glClientWaitSync"(*mut c_void, u32, u64) -> u32;
        delete_fence = c"glDeleteSync"(*mut c_void);
    }
}

const TEXTURE: u32 = 0x0de1;
const RECTANGLE: u32 = 0x84f5;
const READ: u32 = 0x8ca8;
const DRAW: u32 = 0x8ca9;
const COMPLETE: u32 = 0x8cd5;
/// How many pictures can be on their way to the screen at once.
const SETS: usize = 3;

/// Why whoever draws could not receive, the last time it happened.
static REFUSED: Mutex<Option<&str>> = Mutex::new(None);

fn say(why: Option<&'static str>) {
    *REFUSED.lock().unwrap_or_else(PoisonError::into_inner) = why;
}

pub fn refused() -> Option<&'static str> {
    *REFUSED.lock().unwrap_or_else(PoisonError::into_inner)
}

#[derive(Default)]
struct Set {
    textures: [u32; 2],
    /// Width, height and whether it is sixteen bits.
    made_for: (usize, usize, bool),
}

pub struct Share {
    f: Calls,
    on: bool,
    sources: [u32; 2],
    framebuffers: [u32; 2],
    sets: [Set; SETS],
    set: usize,
    /// Pictures that the GPU may still read.
    leaving: Vec<(Arc<Picture>, *mut c_void)>,
}

// SAFETY: as for `Renderer`: everything happens where the context is current.
unsafe impl Send for Share {}

fn surface(picture: &Picture) -> Option<(&Surface<Image>, (usize, usize))> {
    let Pixels::Card { owner, at } = &picture.pixels else { return None };
    owner.any().downcast_ref::<Surface<Image>>().filter(|surface| surface.direct).map(|surface| (surface, *at))
}

impl Share {
    /// The textures are ordinary, and may be read like all others.
    pub fn plain(&self) -> bool {
        true
    }

    /// The value of a pixel that is full in the texture.
    pub fn whole(&self, depth: u8) -> f32 {
        // Ten bits are at the top of sixteen.
        if depth > 8 { 65535.0 / f32::from(1u16 << (16 - depth)) } else { 255.0 }
    }

    /// `None` when OpenGL cannot receive anything.
    ///
    /// # Safety
    /// The context is current, as for `Renderer`.
    pub unsafe fn new(get: Get) -> Option<Self> {
        let Some(f) = Calls::load(get).filter(|_| load().is_ok()) else {
            say(Some("OpenGL lacks what is needed"));
            return None;
        };
        let mut new = Self { f, on: true, sources: [0; 2], framebuffers: [0; 2], sets: Default::default(), set: 0, leaving: Vec::new() };
        // SAFETY: as stated above.
        unsafe {
            (new.f.gen_textures)(2, new.sources.as_mut_ptr());
            (new.f.gen_framebuffers)(2, new.framebuffers.as_mut_ptr());
            for set in &mut new.sets {
                (new.f.gen_textures)(2, set.textures.as_mut_ptr());
            }
        }
        say(None);
        Some(new)
    }

    pub fn enable(&mut self, on: bool) {
        self.on = on;
    }

    /// The textures with the picture's luma and chroma. Called once when the picture is new.
    ///
    /// # Safety
    /// As for `new`.
    pub unsafe fn textures(&mut self, picture: &Picture) -> Option<[u32; 2]> {
        let (surface, at) = surface(picture).filter(|_| self.on)?;
        self.set = (self.set + 1) % SETS;
        // SAFETY: as stated above. What was bound is bound again, because whoever draws has already set up its
        // surface.
        let copied = unsafe {
            let (mut read, mut draw) = (0, 0);
            (self.f.get_integer)(0x8caa, &mut read);
            (self.f.get_integer)(0x8ca6, &mut draw);
            // Video that is shrunk leaves mipmaps behind, and with those left in another size
            // macOS moves all the pixels around at every draw. New textures have none.
            let set = &mut self.sets[self.set];
            if set.made_for != Default::default() && set.made_for != (picture.format.width, picture.format.height, surface.shape.depth > 8) {
                (self.f.delete_textures)(2, set.textures.as_ptr());
                (self.f.gen_textures)(2, set.textures.as_mut_ptr());
                set.made_for = Default::default();
            }
            // Old errors are someone else's.
            (0..16).take_while(|_| (self.f.get_error)() != 0).for_each(drop);
            let copied = (0..2).all(|n| self.copy(picture, surface, at, n));
            (self.f.bind_texture)(RECTANGLE, 0);
            (self.f.bind_framebuffer)(READ, read as u32);
            (self.f.bind_framebuffer)(DRAW, draw as u32);
            copied && (self.f.get_error)() == 0
        };
        if !copied {
            // The rest go through memory.
            self.on = false;
            say(Some("OpenGL did not accept the surface"));
            return None;
        }
        let set = &mut self.sets[self.set];
        set.made_for = (picture.format.width, picture.format.height, surface.shape.depth > 8);
        Some(set.textures)
    }

    unsafe fn copy(&self, picture: &Picture, surface: &Surface<Image>, at: (usize, usize), n: usize) -> bool {
        let (f, set) = (&self.f, &self.sets[self.set]);
        let deep = surface.shape.depth > 8;
        let (sx, sy) = if n == 0 { (0, 0) } else { surface.shape.sampling.shift() };
        let (inside, outside) = [[(0x8229, 0x1903), (0x822b, 0x8227)], [(0x822a, 0x1903), (0x822c, 0x8227)]][usize::from(deep)][n];
        let kind = if deep { 0x1403 } else { 0x1401 };
        let size = |(w, h): (usize, usize)| (w.div_ceil(1 << sx) as i32, h.div_ceil(1 << sy) as i32);
        let whole = size(surface.buffer.size());
        let visible = (picture.format.width, picture.format.height);
        let (w, h) = size(visible);
        let (x, y) = ((at.0.saturating_sub(surface.from.0) >> sx) as i32, (at.1.saturating_sub(surface.from.1) >> sy) as i32);
        let Some(io) = surface.buffer.surface().filter(|_| x + w <= whole.0 && y + h <= whole.1) else { return false };
        // SAFETY: the surface lives as long as the picture does, and it is kept until the GPU has finished.
        unsafe {
            (f.bind_texture)(RECTANGLE, self.sources[n]);
            if CGLTexImageIOSurface2D(CGLGetCurrentContext(), RECTANGLE, inside, whole.0, whole.1, outside, kind, io, n as u32) != 0 {
                return false;
            }
            for (what, value) in [(0x2800, 0x2600), (0x2801, 0x2600), (0x2802, 0x812f), (0x2803, 0x812f)] {
                (f.tex_parameter)(RECTANGLE, what, value);
            }
            (f.bind_texture)(TEXTURE, set.textures[n]);
            let new = set.made_for != (visible.0, visible.1, deep);
            if new {
                (f.tex_image)(TEXTURE, 0, inside as i32, w, h, 0, outside, kind, std::ptr::null());
                for (what, value) in [(0x2800, 0x2601), (0x2801, 0x2601), (0x2802, 0x812f), (0x2803, 0x812f)] {
                    (f.tex_parameter)(TEXTURE, what, value);
                }
            }
            (f.bind_framebuffer)(READ, self.framebuffers[0]);
            (f.framebuffer_texture)(READ, 0x8ce0, RECTANGLE, self.sources[n], 0);
            (f.bind_framebuffer)(DRAW, self.framebuffers[1]);
            (f.framebuffer_texture)(DRAW, 0x8ce0, TEXTURE, set.textures[n], 0);
            if new && [READ, DRAW].iter().any(|&which| (f.check)(which) != COMPLETE) {
                return false;
            }
            (f.blit)(x, y, x + w, y + h, 0, 0, w, h, 0x4000, 0x2600);
        }
        true
    }

    /// The picture is no longer drawn. The decoder gets it when the GPU has finished with it.
    ///
    /// # Safety
    /// As for `new`.
    pub unsafe fn leave(&mut self, picture: Arc<Picture>) {
        if surface(&picture).is_some() {
            // SAFETY: as stated above.
            let fence = unsafe { (self.f.fence)(0x9117, 0) };
            self.leaving.push((picture, fence));
        }
    }

    /// Releases what the GPU has finished with.
    ///
    /// # Safety
    /// As for `new`.
    pub unsafe fn sweep(&mut self) {
        while let Some(&(_, fence)) = self.leaving.first() {
            // Finished already, finished now, or an error that never gets better.
            // SAFETY: as stated above.
            if !fence.is_null() && !unsafe { matches!((self.f.wait)(fence, 0, 0), 0x911a | 0x911c | 0x911d) } {
                break;
            }
            let (_picture, fence) = self.leaving.remove(0);
            if !fence.is_null() {
                // SAFETY: as stated above.
                unsafe { (self.f.delete_fence)(fence) };
            }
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
            for (_, fence) in std::mem::take(&mut self.leaving) {
                if !fence.is_null() {
                    (self.f.delete_fence)(fence);
                }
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
            (self.f.delete_textures)(2, self.sources.as_ptr());
            (self.f.delete_framebuffers)(2, self.framebuffers.as_ptr());
            self.sets.iter().for_each(|set| (self.f.delete_textures)(2, set.textures.as_ptr()));
        }
    }
}
