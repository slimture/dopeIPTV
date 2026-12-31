//! Draws the picture with Direct3D 11 in Windows, in a swap chain or a texture. The same way as src/gl.rs
//! and src/metal.rs: `Recipe` is the colors, `Placing` the positions and `Plan::show` the reference.
//!
//! A picture from the hardware decoder is drawn as it is. Through OpenGL it first had to be moved from one
//! to the other, and on some computers that took longer than the time between two pictures.
use crate::draw::view::View;
use crate::draw::{figure::Figure, font::Fonts, signs::Signs, subtitles::Subtitles, values::{Layout, Values}};
use crate::gl::{Overlays, ease::Ease};
use crate::text::Cue;
use crate::video::d3d11::direct::Luid;
use crate::video::d3d11::compile;
use crate::video::d3d11::system::{AdapterDesc, Com, DXGI_DEVICE, Hresult, MappedResource, S_OK, SourceDesc, TextureDesc, call, make, run};
use crate::video::dolby::Dolby;
use crate::video::light::Recipe;
use crate::video::{Picture, Samples, VideoFormat};
use std::ffi::{CStr, c_void};
use std::ptr::{null, null_mut};
use std::sync::{Arc, Mutex, PoisonError};
use std::time::{Duration, Instant};

mod direct;
mod program;
mod watch;
use direct::Direct;
use watch::Watch;

type Handle = *mut c_void;

/// DXGI_FORMAT.
const FLOATS: u32 = 16;
const TEN: u32 = 24;
const RGBA8: u32 = 28;
const RG8: u32 = 49;
const R16: u32 = 56;
const R8: u32 = 61;
const BGRA8: u32 = 87;

const DYNAMIC: u32 = 2;
const STAGING: u32 = 3;
const CONSTANTS: u32 = 4;
const SHADER_RESOURCE: u32 = 0x8;
const RENDER_TARGET: u32 = 0x20;
const CPU_WRITE: u32 = 0x10000;
const CPU_READ: u32 = 0x20000;

/// The largest side of a texture that every such GPU has.
const MOST: i32 = 8192;

#[repr(C)]
struct BufferDesc {
    size: u32,
    usage: u32,
    bind: u32,
    cpu: u32,
    misc: u32,
    stride: u32,
}

/// The contents from the start, and the distance between the rows.
#[repr(C)]
struct Contents {
    data: *const c_void,
    row: u32,
    slice: u32,
}

/// D3D11_BLEND_DESC with a single target.
#[repr(C)]
struct BlendDesc {
    coverage: i32,
    independent: i32,
    targets: [[u32; 8]; 8],
}

#[repr(C)]
struct SamplerDesc {
    filter: u32,
    address: [u32; 3],
    bias: f32,
    anisotropy: u32,
    compare: u32,
    border: [f32; 4],
    levels: [f32; 2],
}

const _: () = assert!(size_of::<BufferDesc>() == 24 && size_of::<BlendDesc>() == 264 && size_of::<SamplerDesc>() == 52);

fn failed(code: Hresult) -> String {
    format!("Direct3D can't make what the drawing needs ({code:#010x})")
}

/// The GPU, opened for drawing. Used in one thread at a time.
pub(crate) struct Card {
    pub device: Com,
    pub context: Com,
}

impl Card {
    /// The number of the GPU.
    fn luid(&self) -> Option<Luid> {
        let mut desc = AdapterDesc { description: [0; 128], ids: [0; 4], memory: [0; 3], luid: [0; 2] };
        // SAFETY: IDXGIDevice::GetAdapter and IDXGIAdapter::GetDesc.
        let code = unsafe {
            let adapter = make!(&self.device.query(&DXGI_DEVICE)?, 7).ok()?;
            call!(&adapter, 8, &mut desc => *mut AdapterDesc)
        };
        let mut luid = [0; 8];
        luid.iter_mut().zip(desc.luid.iter().flat_map(|part| part.to_ne_bytes())).for_each(|(to, from)| *to = from);
        (code >= 0).then_some(luid)
    }

    /// Is the GPU removed, or the driver restarted?
    pub(crate) fn lost(&self) -> bool {
        // SAFETY: GetDeviceRemovedReason.
        unsafe { call!(&self.device, 39) != S_OK }
    }

    fn texture(&self, desc: &TextureDesc, contents: Option<&Contents>) -> Result<Com, Hresult> {
        // SAFETY: CreateTexture2D. The contents hold all the rows.
        unsafe { make!(&self.device, 5, desc => *const TextureDesc, contents.map_or(null(), |c| c) => *const Contents) }
    }

    /// A texture that never changes, and a view to read it through.
    fn filled(&self, format: u32, [w, h]: [usize; 2], pixels: &[u8], row: usize, bytes: usize) -> Result<Com, String> {
        if w == 0 || h == 0 || pixels.len() < row * (h - 1) + w * bytes {
            return Err("the picture is too short".into());
        }
        const NEVER: u32 = 1;
        let desc = TextureDesc { width: w as u32, height: h as u32, mips: 1, array: 1, format, samples: [1, 0], usage: NEVER, bind: SHADER_RESOURCE, cpu: 0, misc: 0 };
        let made = self.texture(&desc, Some(&Contents { data: pixels.as_ptr().cast(), row: row as u32, slice: 0 })).map_err(failed)?;
        // SAFETY: the texture is alive, and the view keeps it.
        unsafe { self.view(made.0) }.map_err(failed)
    }

    /// A view of a whole texture, to read in the drawing program.
    ///
    /// # Safety
    /// `texture` is an ID3D11Texture2D from this GPU context.
    unsafe fn view(&self, texture: Handle) -> Result<Com, Hresult> {
        // SAFETY: CreateShaderResourceView.
        unsafe { make!(&self.device, 7, texture => Handle, null() => *const c_void) }
    }

    /// Pairs of floats for the drawing program.
    fn table(&self, pairs: &[[f32; 2]]) -> Result<Com, String> {
        const BUFFER: u32 = 1;
        let desc = BufferDesc { size: size_of_val(pairs) as u32, usage: 1, bind: SHADER_RESOURCE, cpu: 0, misc: 0, stride: 0 };
        let contents = Contents { data: pairs.as_ptr().cast(), row: 0, slice: 0 };
        // For a buffer the two numbers after the kind are the first element and how many there are.
        let view = SourceDesc { format: FLOATS, dimension: BUFFER, first_mip: 0, mips: pairs.len() as u32, unused: [0; 2] };
        // SAFETY: CreateBuffer, and CreateShaderResourceView, which keeps the buffer.
        unsafe {
            let buffer = make!(&self.device, 3, &desc => *const BufferDesc, &contents => *const Contents).map_err(failed)?;
            make!(&self.device, 7, buffer.0 => Handle, &view => *const SourceDesc).map_err(failed)
        }
    }

    /// Something to draw in, from a texture that allows it.
    pub(crate) fn target(&self, texture: &Com) -> Result<Com, Hresult> {
        // SAFETY: CreateRenderTargetView on the whole texture.
        unsafe { make!(&self.device, 9, texture.0 => Handle, null() => *const c_void) }
    }
}

/// A plane from the computer's memory. Rewritten for every picture: the driver gives new memory each
/// time, so nobody waits for the GPU.
struct Plane {
    texture: Com,
    view: Com,
    made_for: (u32, usize, usize),
}

impl Plane {
    fn new(card: &Card, made_for: (u32, usize, usize)) -> Result<Self, String> {
        let (format, w, h) = made_for;
        let desc = TextureDesc { width: w as u32, height: h as u32, mips: 1, array: 1, format, samples: [1, 0], usage: DYNAMIC, bind: SHADER_RESOURCE, cpu: CPU_WRITE, misc: 0 };
        let texture = card.texture(&desc, None).map_err(failed)?;
        // SAFETY: just made.
        let view = unsafe { card.view(texture.0) }.map_err(failed)?;
        Ok(Self { texture, view, made_for })
    }

    /// `data` holds `height` rows with `stride` bytes between them.
    fn fill(&self, card: &Card, data: &[u8], stride: usize, row: usize) -> Result<(), String> {
        const DISCARD: u32 = 4;
        let mut mapped = MappedResource { data: null_mut(), row_pitch: 0, depth_pitch: 0 };
        // SAFETY: Map, where the texture has at least that many bytes in each row, and Unmap.
        unsafe {
            let code = call!(&card.context, 14, self.texture.0 => Handle, 0 => u32, DISCARD => u32, 0 => u32, &mut mapped => *mut MappedResource);
            if code < 0 || mapped.data.is_null() {
                return Err(failed(code));
            }
            for (n, from) in data.chunks(stride.max(1)).take(self.made_for.2).enumerate() {
                mapped.data.add(n * mapped.row_pitch as usize).copy_from_nonoverlapping(from[..row].as_ptr(), row);
            }
            run!(&card.context, 15, self.texture.0 => Handle, 0 => u32);
        }
        Ok(())
    }
}

type Text = (Arc<Vec<Cue>>, [i32; 2], [i32; 4], Option<Com>);

/// The parts of the drawing program: the corners, the picture, what lies on top and the music.
struct Programs {
    corners: Com,
    picture: Com,
    writing: Com,
    /// Not made until someone wants it.
    music: Option<Com>,
    source: String,
}

/// What has been compiled. It takes a while, and a new window or a restarted driver needs the same again.
static COMPILED: Mutex<Vec<(&CStr, Vec<u8>)>> = Mutex::new(Vec::new());

fn compiled(source: &str, entry: &'static CStr, corners: bool) -> Result<Vec<u8>, String> {
    let mut all = COMPILED.lock().unwrap_or_else(PoisonError::into_inner);
    if let Some((_, code)) = all.iter().find(|(name, _)| *name == entry) {
        return Ok(code.clone());
    }
    let code = compile(source, entry, if corners { c"vs_4_0" } else { c"ps_4_0" })?;
    // SAFETY: GetBufferPointer and GetBufferSize. The code lives as long as `code`.
    let code = unsafe {
        let data = code.method::<unsafe extern "system" fn(Handle) -> *const u8>(3)(code.0);
        let size = code.method::<unsafe extern "system" fn(Handle) -> usize>(4)(code.0);
        std::slice::from_raw_parts(data, size).to_vec()
    };
    all.push((entry, code.clone()));
    Ok(code)
}

impl Programs {
    fn new(card: &Card) -> Result<Self, String> {
        let source = program::whole();
        let part = |entry, corners| Self::part(card, &source, entry, corners);
        Ok(Self { corners: part(c"corners", true)?, picture: part(c"picture", false)?, writing: part(c"writing", false)?, music: None, source })
    }

    fn part(card: &Card, source: &str, entry: &'static CStr, corners: bool) -> Result<Com, String> {
        let code = compiled(source, entry, corners)?;
        let (data, size) = (code.as_ptr().cast(), code.len());
        // SAFETY: CreateVertexShader or CreatePixelShader, which keeps nothing of `code`.
        unsafe {
            if corners {
                make!(&card.device, 12, data => *const c_void, size => usize, null_mut() => Handle).map_err(failed)
            } else {
                make!(&card.device, 15, data => *const c_void, size => usize, null_mut() => Handle).map_err(failed)
            }
        }
    }
}

pub struct Renderer {
    direct: Direct,
    programs: Programs,
    values: Com,
    over: Com,
    smooth: Com,
    planes: [Option<Plane>; 3],
    layout: Layout,
    /// The picture that is in `planes`, or that is on the GPU and drawn from there.
    loaded: Option<Arc<Picture>>,
    recipe: Option<Recipe>,
    curves: Com,
    /// The conversion for Dolby Vision, and which one it is.
    dolby: Option<(Arc<Dolby>, Com)>,
    view: (View, u8),
    painter: Option<Result<Subtitles, String>>,
    written: Option<Text>,
    signs: Signs<Com>,
    /// The music as a figure.
    figure: Option<Arc<Figure>>,
    ease: Ease,
    watch: Option<Watch>,
    upload_time: Duration,
    was_direct: bool,
    // Last, because the others are made with it.
    card: Card,
}

impl Renderer {
    /// # Safety
    /// `device` and `context` are an ID3D11Device and its own ID3D11DeviceContext, which only this one uses.
    pub(crate) unsafe fn new(device: Com, context: Com) -> Result<Self, String> {
        let card = Card { device, context };
        let programs = Programs::new(&card)?;
        const ONE: u32 = 2;
        const LESS_COVERAGE: u32 = 6;
        // The colors are already multiplied by the coverage: one, and one minus the coverage.
        let target = [1, ONE, LESS_COVERAGE, 1, ONE, LESS_COVERAGE, 1, 0xf];
        let blend = BlendDesc { coverage: 0, independent: 0, targets: [target; 8] };
        const LINEAR: u32 = 0x15;
        const CLAMP: u32 = 3;
        let sampler = SamplerDesc { filter: LINEAR, address: [CLAMP; 3], bias: 0.0, anisotropy: 1, compare: 1, border: [0.0; 4], levels: [0.0, f32::MAX] };
        let values = BufferDesc { size: size_of::<Values>() as u32, usage: 0, bind: CONSTANTS, cpu: 0, misc: 0, stride: 0 };
        // SAFETY: CreateBuffer, CreateBlendState and CreateSamplerState.
        let (values, over, smooth) = unsafe {
            (
                make!(&card.device, 3, &values => *const BufferDesc, null() => *const Contents).map_err(failed)?,
                make!(&card.device, 20, &blend => *const BlendDesc).map_err(failed)?,
                make!(&card.device, 23, &sampler => *const SamplerDesc).map_err(failed)?,
            )
        };
        let curves = card.table(&[[0.0; 2]; 1024])?;
        Ok(Self {
            direct: Direct::new(&card), programs, values, over, smooth, planes: [None, None, None], layout: (false, [0; 2], [0.0; 2]), loaded: None, recipe: None, curves,
            dolby: None, view: (View::default(), 0), painter: None, written: None, signs: Signs::default(), figure: None, ease: Ease::default(), watch: Watch::new(&card.device),
            upload_time: Duration::ZERO, was_direct: false, card,
        })
    }

    /// On the computer's first GPU.
    pub fn open() -> Result<Self, String> {
        let [device, context, ..] = crate::show::dxgi::card(None).map_err(|code| format!("Direct3D 11 does not start ({code:#010x})"))?;
        // SAFETY: just made, and nobody else has them.
        unsafe { Self::new(device, context) }
    }

    pub(crate) fn card(&self) -> &Card {
        &self.card
    }

    /// The viewer's colors, shape, zoom, crop and rotation, from the next picture.
    /// `own` is the file's rotation in quarter turns clockwise.
    pub fn set_view(&mut self, view: View, own: u8) {
        self.view = (view, own);
    }

    /// The music as a figure, from the next time something is drawn, but only where there is no picture.
    pub fn set_figure(&mut self, figure: Option<Arc<Figure>>) {
        self.figure = figure;
    }

    /// The pictures laid on top from the next time something is drawn, in the surface's pixels.
    /// The video's colors, zoom and rotation do not affect them.
    pub fn set_overlays(&mut self, overlays: Arc<Overlays>) {
        self.signs.all = overlays;
    }

    /// How many times a picture has been sent to the GPU. For those who measure.
    pub fn overlay_uploads(&self) -> usize {
        self.signs.uploads
    }

    /// Why subtitles cannot be shown.
    pub fn text_error(&self) -> Option<&str> {
        self.painter.as_ref()?.as_ref().err().map(String::as_str)
    }

    /// Lets go of everything that is bound, and hands over what has been asked for.
    pub(crate) fn settle(&self) {
        // SAFETY: ClearState and Flush.
        unsafe {
            run!(&self.card.context, 110);
            run!(&self.card.context, 111);
        }
    }

    /// How long it took to hand the picture to the GPU, if that was done since the last time this was
    /// asked.
    pub(crate) fn take_upload_time(&mut self) -> Duration {
        std::mem::take(&mut self.upload_time)
    }

    /// The one drawn last came directly from the GPU.
    pub fn direct(&self) -> bool {
        self.was_direct
    }

    /// This many pictures were not drawn in time since the last call, with this many seconds between the
    /// pictures.
    pub(crate) fn missed(&mut self, count: u64, apart: f64) {
        if self.watch.is_some() {
            self.ease.missed(count, apart, Instant::now());
        }
    }

    /// The GPU cannot keep up with the careful drawing, so the drawing is simpler.
    pub(crate) fn eased(&self) -> bool {
        self.ease.is_simple()
    }

    /// The visible picture from the computer's memory.
    fn upload(&mut self, picture: &Picture) -> Result<(), String> {
        let mut pack = [255.0; 2];
        for (n, plane) in self.planes.iter_mut().enumerate() {
            let view = picture.plane(n);
            // Black and white has no chroma planes: one pixel is enough, and it counts as zero.
            let empty = view.width == 0 || view.height == 0;
            let (w, h) = if empty { (1, 1) } else { (view.width, view.height) };
            let (format, data, bytes): (_, &[u8], _) = match view.samples {
                _ if empty => (R8, &[0], 1),
                Samples::U8(samples) => (R8, samples, 1),
                // SAFETY: the same memory seen as bytes.
                Samples::U16(samples) => (R16, unsafe { std::slice::from_raw_parts(samples.as_ptr().cast(), samples.len() * 2) }, 2),
            };
            if bytes == 2 {
                pack[n.min(1)] = 65535.0;
            }
            if plane.as_ref().is_none_or(|plane| plane.made_for != (format, w, h)) {
                *plane = Some(Plane::new(&self.card, (format, w, h))?);
            }
            if let Some(plane) = plane {
                plane.fill(&self.card, data, if empty { 1 } else { view.stride * bytes }, w * bytes)?;
            }
        }
        self.layout = (false, [0; 2], pack);
        Ok(())
    }

    /// Computes how the colors of the picture are to be shown, when the information is new.
    fn adapt(&mut self, format: &VideoFormat, wide: bool) -> Result<(), String> {
        let mapping = self.view.0.mapping;
        if !self.recipe.as_ref().is_some_and(|r| r.fits(format, wide, mapping)) {
            let recipe = Recipe::with(format, wide, mapping);
            if let Some(plan) = &recipe.plan {
                self.curves = self.card.table(&plan.curves())?;
            }
            self.recipe = Some(recipe);
        }
        Ok(())
    }

    /// Draws the text in memory and makes a texture of it, when it is new, with the box it covers, counted
    /// from the top left corner of the picture.
    fn write(&mut self, cues: &Arc<Vec<Cue>>, width: i32, height: i32) -> Result<(), String> {
        if self.written.as_ref().is_some_and(|(old, size, ..)| Arc::ptr_eq(old, cues) && *size == [width, height]) {
            return Ok(());
        }
        let painter = self.painter.get_or_insert_with(|| Fonts::system().map(Subtitles::new));
        let Ok(painter) = painter else { return Ok(()) };
        painter.draw(&cues.iter().collect::<Vec<_>>(), width as usize, height as usize);
        let canvas = &painter.canvas;
        let area = canvas.painted.map_or([0; 4], |[l, t, r, b]| [l, t, r - l, b - t].map(|v| v as i32));
        let mut texture = None;
        if area[2] > 0 && area[3] > 0 {
            let first = (area[1] as usize * canvas.width + area[0] as usize) * 4;
            texture = Some(self.card.filled(RGBA8, [area[2] as usize, area[3] as usize], &canvas.pixels[first..], canvas.width * 4, 4)?);
        }
        self.written = Some((cues.clone(), [width, height], area, texture));
        Ok(())
    }

    /// Draws on a surface of that size. `wide`: as PQ in BT.2020. What has been asked for is handed to the
    /// GPU when the surface is shown.
    pub(crate) fn draw(&mut self, target: &Com, size: [usize; 2], wide: bool, picture: Option<&Arc<Picture>>, text: Option<&Arc<Vec<Cue>>>) -> Result<(), String> {
        self.direct.sweep();
        let begun = Instant::now();
        let fresh = !matches!((&self.loaded, picture), (Some(old), Some(new)) if Arc::ptr_eq(old, new));
        if fresh {
            self.loaded = None;
        }
        if let Some(picture) = picture {
            self.adapt(&picture.format, wide)?;
            // Usually it is the same for many pictures in a row.
            if let Some(own) = &picture.dolby
                && !self.dolby.as_ref().is_some_and(|old| Arc::ptr_eq(&old.0, own))
            {
                self.dolby = Some((own.clone(), self.card.table(&own.table())?));
            }
            // Taken out while the picture is held.
            let surface = direct::surface(picture).filter(|_| fresh || self.was_direct);
            let depth = picture.format.depth.0;
            let mut direct = std::mem::replace(&mut self.direct, Direct::none());
            let done = match surface.and_then(|surface| direct.hold(&self.card, surface)) {
                Some(taken) => {
                    // The bits are at the top of each word.
                    let whole = if depth > 8 { 65535.0 / f32::from(1u16 << (16 - depth)) } else { 255.0 };
                    (self.layout, self.was_direct) = ((true, [0; 2], [whole; 2]), true);
                    self.fetched(fresh, begun);
                    let done = self.compose(target, size, wide, Some(picture), text, Some(taken.views));
                    direct::unbind(&self.card);
                    done
                }
                None => {
                    let done = if fresh || self.was_direct { self.upload(picture) } else { Ok(()) };
                    self.was_direct = false;
                    self.fetched(fresh, begun);
                    done.and_then(|()| self.compose(target, size, wide, Some(picture), text, None))
                }
            };
            self.direct = direct;
            done?;
            self.loaded = Some(picture.clone());
            return Ok(());
        }
        self.was_direct = false;
        self.compose(target, size, wide, None, None, None)
    }

    fn fetched(&mut self, fresh: bool, begun: Instant) {
        if fresh {
            self.upload_time = begun.elapsed();
        }
    }

    /// All the drawing, when the picture is where it is to be read from.
    fn compose(&mut self, target: &Com, size: [usize; 2], wide: bool, picture: Option<&Arc<Picture>>, text: Option<&Arc<Vec<Cue>>>, held: Option<[Handle; 2]>) -> Result<(), String> {
        let (mut values, mut area) = (Values::default(), [0; 4]);
        if let (Some(picture), Some(recipe)) = (picture, &self.recipe) {
            (values, area) = Values::picture(picture, picture.dolby.as_deref(), recipe, &self.view, self.layout, size, wide);
            let own = picture.dolby.as_ref();
            let toned = self.view.0.tone(recipe.weights[0], recipe.weights[1]).is_some();
            let kind = [own.is_some(), recipe.plan.is_some(), toned, self.view.0.sharpness > 0.0].iter().fold(0, |kind, &on| kind << 1 | u32::from(on));
            let format = &picture.format;
            if self.ease.simple(([format.width, format.height], [area[2], area[3]], kind), Instant::now()) {
                // If there is no time, the base picture in profile 7 and 8 is shown. It is also correct.
                if own.is_some_and(|own| own.over) {
                    values = Values::picture(picture, None, recipe, &self.view, self.layout, size, wide).0;
                }
                values = values.simply();
            }
        }
        let seen = picture.is_some() && area[2] > 0 && area[3] > 0;
        if let Some(text) = text.filter(|_| seen) {
            self.write(text, area[2], area[3])?;
        }
        let card = &self.card;
        let signs = self.signs.ready(MOST, size, wide, |pixels, [w, h]| card.filled(BGRA8, [w, h], pixels, w * 4, 4))?;
        let figure = match self.figure.as_ref().filter(|_| picture.is_none()) {
            Some(figure) => {
                let (format, bytes) = if figure.is_columns() { (RG8, 2) } else { (R8, 1) };
                if figure.data.len() < figure.width * figure.height * bytes {
                    return Err("the figure is too short".into());
                }
                if self.programs.music.is_none() {
                    self.programs.music = Some(Programs::part(card, &self.programs.source, c"music", false)?);
                }
                let texture = card.filled(format, [figure.width, figure.height], &figure.data, figure.width * bytes, bytes)?;
                let (area, values) = Values::figure(figure, size, wide);
                Some((area, texture, values))
            }
            None => None,
        };
        let context = &card.context;
        // SAFETY: the methods of ID3D11DeviceContext, with things that are alive. It keeps what is bound.
        unsafe {
            let shader = |part: &Com| run!(context, 9, part.0 => Handle, null() => *const c_void, 0 => u32);
            let textures = |all: &[Handle]| run!(context, 8, 0 => u32, all.len() as u32 => u32, all.as_ptr() => *const Handle);
            let blend = |state: Handle| run!(context, 35, state => Handle, null() => *const [f32; 4], u32::MAX => u32);
            let rectangle = |[x, y, w, h]: [i32; 4], values: &Values| {
                let place = [x as f32, y as f32, w as f32, h as f32, 0.0, 1.0];
                run!(context, 44, 1 => u32, &place => *const [f32; 6]);
                run!(context, 48, self.values.0 => Handle, 0 => u32, null() => *const c_void, (&raw const *values).cast() => *const c_void, 0 => u32, 0 => u32);
                // Four corners in a strip.
                run!(context, 13, 4 => u32, 0 => u32);
            };
            // No vertices in memory, and a strip of triangles.
            run!(context, 17, null_mut() => Handle);
            run!(context, 24, 5 => u32);
            run!(context, 11, self.programs.corners.0 => Handle, null() => *const c_void, 0 => u32);
            run!(context, 7, 0 => u32, 1 => u32, &self.values.0 => *const Handle);
            run!(context, 16, 0 => u32, 1 => u32, &self.values.0 => *const Handle);
            run!(context, 10, 0 => u32, 1 => u32, &self.smooth.0 => *const Handle);
            run!(context, 33, 1 => u32, &target.0 => *const Handle, null_mut() => Handle);
            run!(context, 50, target.0 => Handle, &[0.0, 0.0, 0.0, 1.0] => *const [f32; 4]);
            if seen {
                blend(null_mut());
                shader(&self.programs.picture);
                let own = |n: usize| self.planes[n].as_ref().map_or(null_mut(), |plane| plane.view.0);
                // If the chroma components are together the third is never read.
                let [light, tint, third] = held.map_or_else(|| [own(0), own(1), own(2)], |[light, tint]| [light, tint, tint]);
                textures(&[light, tint, third, self.curves.0, self.dolby.as_ref().map_or(self.curves.0, |d| d.1.0)]);
                if let Some(watch) = &mut self.watch {
                    watch.done(context, |time| self.ease.took(time));
                    watch.begin(context);
                }
                rectangle(area, &values);
                if let Some(watch) = &mut self.watch {
                    watch.end(context);
                }
            }
            blend(self.over.0);
            shader(&self.programs.writing);
            if let (true, Some(text), Some((written, _, [left, top, w, h], Some(texture)))) = (seen, text, &self.written)
                && Arc::ptr_eq(text, written)
            {
                textures(&[texture.0]);
                rectangle([area[0] + left, area[1] + top, *w, *h], &Values::flat([*w, *h], wide));
            }
            if let (Some((area, texture, values)), Some(music)) = (&figure, &self.programs.music) {
                blend(null_mut());
                shader(music);
                textures(&[texture.0]);
                rectangle(*area, values);
                blend(self.over.0);
                shader(&self.programs.writing);
            }
            for (area, texture, values) in &signs {
                textures(&[texture.0]);
                rectangle(*area, values);
            }
            // A surface that is still bound can't be shown.
            run!(context, 33, 0 => u32, null() => *const Handle, null_mut() => Handle);
        }
        Ok(())
    }
}

/// A surface to draw on and read back, for tests.
#[doc(hidden)]
pub struct Canvas {
    texture: Com,
    target: Com,
    stage: Com,
    size: [usize; 2],
}

impl Canvas {
    /// Eight bits per color, or ten with `deep`.
    pub fn new(renderer: &Renderer, width: usize, height: usize, deep: bool) -> Result<Self, String> {
        let card = &renderer.card;
        let desc = TextureDesc { width: width as u32, height: height as u32, mips: 1, array: 1, format: if deep { TEN } else { BGRA8 }, samples: [1, 0], usage: 0, bind: RENDER_TARGET, cpu: 0, misc: 0 };
        let texture = card.texture(&desc, None).map_err(failed)?;
        let stage = card.texture(&TextureDesc { usage: STAGING, bind: 0, cpu: CPU_READ, ..desc }, None).map_err(failed)?;
        Ok(Self { target: card.target(&texture).map_err(failed)?, texture, stage, size: [width, height] })
    }

    /// Draws, and waits until it has finished. The pixels row by row, from the top, as they are in the
    /// surface: four bytes each.
    pub fn draw(&self, renderer: &mut Renderer, wide: bool, picture: Option<&Arc<Picture>>, text: Option<&Arc<Vec<Cue>>>) -> Result<Vec<u32>, String> {
        renderer.draw(&self.target, self.size, wide, picture, text)?;
        let context = &renderer.card.context;
        let mut mapped = MappedResource { data: null_mut(), row_pitch: 0, depth_pitch: 0 };
        let mut out = Vec::with_capacity(self.size[0] * self.size[1]);
        // SAFETY: CopyResource, Map to read, which waits, and Unmap. Each row has that many pixels.
        unsafe {
            run!(context, 47, self.stage.0 => Handle, self.texture.0 => Handle);
            let code = call!(context, 14, self.stage.0 => Handle, 0 => u32, 1 => u32, 0 => u32, &mut mapped => *mut MappedResource);
            if code < 0 || mapped.data.is_null() {
                return Err(failed(code));
            }
            for y in 0..self.size[1] {
                out.extend_from_slice(std::slice::from_raw_parts(mapped.data.add(y * mapped.row_pitch as usize).cast(), self.size[0]));
            }
            run!(context, 15, self.stage.0 => Handle, 0 => u32);
        }
        Ok(out)
    }
}
