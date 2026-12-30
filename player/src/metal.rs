//! Draws the picture with Metal, in a CAMetalLayer or a texture. The same way as
//! src/gl.rs: `Recipe` is the colors, `Placing` the positions and `Plan::show` the reference.
//! A surface from VideoToolbox is drawn as it is, without being copied.
use crate::apple::objc::{Own, Pool, Raw, class, selector, send};
use crate::apple::{Object, text as string};
use crate::draw::view::{SHARPEST, Subject, View};
use crate::draw::{figure::{Figure, SHADER}, font::Fonts, subtitles::Subtitles};
use crate::gl::{SHARPEN, SHARP_ROOM, TO_PQ};
use crate::text::Cue;
use crate::video::dolby::Dolby;
use crate::video::light::{self, Grid, Placing, Recipe};
use crate::video::toolbox::{Surface, system::Image};
use crate::video::{Matrix, Picture, Pixels, Primaries, Samples, Sampling, Transfer, VideoFormat};
use std::ffi::{CStr, c_char, c_void};
use std::ptr::null;
use std::sync::Arc;

mod overlays;
#[cfg(target_os = "macos")]
pub(crate) mod timed;

#[link(name = "Metal", kind = "framework")]
unsafe extern "C" {
    fn MTLCreateSystemDefaultDevice() -> Raw;
}

#[link(name = "QuartzCore", kind = "framework")]
unsafe extern "C" {}

#[link(name = "CoreGraphics", kind = "framework")]
unsafe extern "C" {
    static kCGColorSpaceSRGB: Raw;
    static kCGColorSpaceITUR_2100_PQ: Raw;
    fn CGColorSpaceCreateWithName(name: Raw) -> Raw;
}

#[link(name = "CoreVideo", kind = "framework")]
unsafe extern "C" {
    fn CVMetalTextureCacheCreate(allocator: Raw, cache: Raw, device: Raw, texture: Raw, out: *mut Raw) -> i32;
    fn CVMetalTextureCacheCreateTextureFromImage(
        allocator: Raw, cache: Raw, image: Raw, attributes: Raw, format: usize, width: usize, height: usize, plane: usize, out: *mut Raw,
    ) -> i32;
    fn CVMetalTextureGetTexture(texture: Raw) -> Raw;
    fn CVMetalTextureCacheFlush(cache: Raw, options: u64);
}

/// MTLPixelFormat.
const R8: usize = 10;
const R16: usize = 20;
const RG8: usize = 30;
const RG16: usize = 60;
const RGBA8: usize = 70;
const BGRA8: usize = 80;
const BGR10A2: usize = 94;

/// How many pictures the GPU may have in progress.
const FLIGHT: usize = 3;

#[repr(C)]
#[derive(Clone, Copy)]
struct Region([usize; 6]);

impl Region {
    fn new(width: usize, height: usize) -> Self {
        Self([0, 0, 0, width, height, 1])
    }
}

#[repr(C)]
#[derive(Clone, Copy)]
struct Viewport([f64; 6]);

#[repr(C)]
#[derive(Clone, Copy)]
struct Size(f64, f64);

#[repr(C)]
#[derive(Clone, Copy)]
struct Clear(f64, f64, f64, f64);

/// What the shader gets to know. Only groups of four, so that the layout is the same in both languages.
#[repr(C)]
#[derive(Clone, Copy, Default)]
struct Values {
    across: [f32; 4],
    down: [f32; 4],
    /// The size of the picture in luma and chroma samples.
    size: [f32; 4],
    /// The offset of the chroma, and where the visible picture starts in the surface.
    shift: [f32; 4],
    step: [f32; 4],
    /// The last visible sample in luma and in chroma.
    last: [f32; 4],
    /// What the texture's values times this give: the picture's own numbers. Then whether it is Dolby
    /// Vision.
    pack: [f32; 4],
    scale: [f32; 4],
    black: [f32; 4],
    matrix: [[f32; 4]; 3],
    gamut: [[f32; 4]; 3],
    /// And the dithering last.
    soft: [f32; 4],
    tone: [[f32; 4]; 3],
    /// Offset, power.
    after: [f32; 4],
    /// Larger, both chroma components in the same texture, convert the light, light in front of the camera.
    how: [f32; 4],
    /// HDR out, the viewer's colors, sharpness, and whether it applies to all three planes.
    what: [f32; 4],
    /// From the three colors of the eye, in Dolby Vision.
    linear: [[f32; 4]; 3],
}

const PROGRAM: &str = "
struct Values {
    float4 across, down, size, shift, step, last, pack, scale, black;
    float4 matrix[3];
    float4 gamut[3];
    float4 soft;
    float4 tone[3];
    float4 after, how, what;
    float4 linear[3];
};

struct Corner {
    float4 place [[position]];
    float2 at;
};

vertex Corner corners(uint id [[vertex_id]], constant Values &v [[buffer(0)]]) {
    float2 corner = float2(id & 1, id >> 1);
    float3 here = float3(corner, 1.0);
    Corner out;
    out.place = float4(corner.x * 2.0 - 1.0, 1.0 - corner.y * 2.0, 0.0, 1.0);
    out.at = float2(dot(v.across.xyz, here), dot(v.down.xyz, here));
    return out;
}

float3 through(constant float4 *grid, float3 value) {
    return float3(dot(grid[0].xyz, value), dot(grid[1].xyz, value), dot(grid[2].xyz, value));
}

typedef texture2d<float, access::read> Plane;

// One plane, or two that are in a texture each.
struct Reader {
    Plane first, second;
    bool single;
    int2 from, last;
    float2 get(int2 p) const {
        uint2 at = uint2(clamp(p, int2(0), last) + from);
        return single ? first.read(at).rg : float2(first.read(at).r, second.read(at).r);
    }
};

float4 weights(float x) {
    float x2 = x * x;
    float x3 = x2 * x;
    return 0.5 * float4(2.0 * x2 - x3 - x, 3.0 * x3 - 5.0 * x2 + 2.0, 4.0 * x2 - 3.0 * x3 + x, x3 - x2);
}

// The mean of everything that fits in a pixel on the screen.
float2 area(Reader plane, float2 place, float2 width) {
    float2 from = place - 0.5 * width;
    float2 to = place + 0.5 * width;
    int2 first = int2(floor(from));
    int2 count = min(int2(ceil(to)) - first, 17);
    float2 sum = 0.0;
    float whole = 0.0;
    for (int y = 0; y < count.y; y++) {
        for (int x = 0; x < count.x; x++) {
            int2 p = first + int2(x, y);
            float2 inside = max(min(to, float2(p + 1)) - max(from, float2(p)), 0.0);
            sum += inside.x * inside.y * plane.get(p);
            whole += inside.x * inside.y;
        }
    }
    return sum / whole;
}

float2 cubic(Reader plane, float2 place) {
    place -= 0.5;
    int2 corner = int2(floor(place));
    float4 across = weights(place.x - floor(place.x));
    float4 down = weights(place.y - floor(place.y));
    float2 sum = 0.0;
    for (int y = 0; y < 4; y++)
        for (int x = 0; x < 4; x++) sum += plane.get(corner + int2(x - 1, y - 1)) * across[x] * down[y];
    return sum;
}

float2 straight(Reader plane, float2 place) {
    place -= 0.5;
    int2 corner = int2(floor(place));
    float2 part = place - floor(place);
    float2 sum = 0.0;
    for (int n = 0; n < 4; n++) {
        int2 step = int2(n & 1, n >> 1);
        float2 share = mix(1.0 - part, part, float2(step));
        sum += share.x * share.y * plane.get(corner + step);
    }
    return sum;
}

float2 look(constant float2 *curves, float x) {
    float place = clamp(x, 0.0, 1.0) * 1023.0;
    int n = min(int(place), 1022);
    return mix(curves[n], curves[n + 1], place - float(n));
}

float less(constant float2 *curves, float light) {
    return look(curves, sqrt(sqrt(light / REACH))).g;
}

// What the sharpening adds to the luma. `own` is the luma without it.
float edge(Reader light, float2 place, float2 step, bool larger, float own, float sharp) {
    if (!larger) {
        float4 near = float4(area(light, place - float2(step.x, 0.0), step).r, area(light, place + float2(step.x, 0.0), step).r,
                             area(light, place - float2(0.0, step.y), step).r, area(light, place + float2(0.0, step.y), step).r);
        return sharper(own, around(own, near), sharp);
    }
    place -= 0.5;
    int2 corner = int2(floor(place));
    float4 wide = smoother(place.x - floor(place.x));
    float4 tall = smoother(place.y - floor(place.y));
    float2 soft = 0.0;
    for (int y = 0; y < 4; y++) {
        for (int x = 0; x < 4; x++) {
            float near = light.get(corner + int2(x - 1, y - 1)).r;
            soft += float2(near, near * near) * wide[x] * tall[y];
        }
    }
    return sharper(own, soft, sharp);
}

// The same calculation as Plan::show in src/video/light.rs, where it is explained.
float3 shown(constant Values &v, constant float2 *curves, float3 signal) {
    float3 light = float3(look(curves, signal.r).r, look(curves, signal.g).r, look(curves, signal.b).r);
    if (v.how.w > 0.5) light *= SCENE_PEAK * pow(max(dot(light, float3(0.2627, 0.6780, 0.0593)), 1e-9), SCENE);
    light = through(v.gamut, light);
    float top = max(max(light.r, light.g), light.b);
    if (top <= 0.0) return float3(0.0);
    float3 far = max(1.0 - light / top, 0.0);
    float3 over = max(far - EDGE, 0.0);
    light = max(top * (1.0 - min(far, EDGE) - over / (1.0 + over / v.soft.xyz)), 0.0);
    light *= 0.5 * (less(curves, top) + float3(less(curves, light.r), less(curves, light.g), less(curves, light.b)));
    return v.what.x > 0.5 ? to_pq(light) : pow(min(light, 1.0), float3(1.0 / 2.4));
}

// The way of one color to HDR in Dolby Vision, as Dolby::show in src/video/dolby.rs.
float bent(constant float2 *own, int row, float3 signal, float3 inside) {
    float place = clamp(signal[row], 0.0, 1.0) * 1024.0;
    int n = min(int(place), 1023);
    float2 here = own[row * 1024 + n];
    if (here.g < 0.5) return mix(here.r, own[row * 1024 + min(n + 1, 1023)].r, place - float(n));
    float part[22];
    for (int i = 0; i < 11; i++) {
        float2 pair = own[3 * 1024 + int(here.g) - 1 + i];
        part[2 * i] = pair.r;
        part[2 * i + 1] = pair.g;
    }
    float sum = part[0];
    float3 one = inside;
    float4 mixed = float4(inside.x * inside.yz, inside.y * inside.z, inside.x * inside.y * inside.z);
    float3 a = one;
    float4 b = mixed;
    for (int i = 0; i < 3; i++) {
        int at = 7 * i + 1;
        sum += dot(a, float3(part[at], part[at + 1], part[at + 2])) + dot(b, float4(part[at + 3], part[at + 4], part[at + 5], part[at + 6]));
        a *= one;
        b *= mixed;
    }
    return clamp(sum, 0.0, 1.0);
}

// Profile 5 becomes like an ordinary HDR10 picture in red, green and blue.
float3 plain(constant Values &v, constant float2 *own, float3 signal) {
    constant float2 *ends = own + 3 * 1024 + 1021;
    float3 inside = clamp(signal, float3(ends[0].r, ends[1].r, ends[2].r), float3(ends[0].g, ends[1].g, ends[2].g));
    float3 eye = through(v.matrix, float3(bent(own, 0, signal, inside), bent(own, 1, signal, inside), bent(own, 2, signal, inside)) - v.black.xyz);
    return to_pq(through(v.linear, from_pq(eye)));
}

// An even pattern of 8 by 8 pixels, in fractions of a step.
float pattern(float2 place) {
    int2 p = int2(place);
    int a = p.x ^ p.y;
    int n = (a & 1) << 5 | (p.y & 1) << 4 | (a & 2) << 2 | (p.y & 2) << 1 | (a & 4) >> 1 | (p.y & 4) >> 2;
    return (float(n) + 0.5) / 64.0 - 0.5;
}

fragment float4 picture(Corner in [[stage_in]], constant Values &v [[buffer(0)]], constant float2 *curves [[buffer(1)]],
                        constant float2 *own_curves [[buffer(2)]],
                        Plane plane0 [[texture(0)]], Plane plane1 [[texture(1)]], Plane plane2 [[texture(2)]]) {
    Reader light = { plane0, plane0, true, int2(v.shift.zw), int2(v.last.xy) };
    Reader tint = { plane1, plane2, v.how.y > 0.5, int2(v.after.zw), int2(v.last.zw) };
    float2 place0 = in.at * v.size.xy;
    float2 place1 = in.at * v.size.zw + v.shift.xy;
    bool larger = v.how.x > 0.5;
    float own = (larger ? cubic(light, place0) : area(light, place0, v.step.xy)).r;
    float more = v.what.z > 0.0 ? edge(light, place0, v.step.xy, larger, own, v.what.z) : 0.0;
    float2 uv = (larger ? straight(tint, place1) : area(tint, place1, v.step.zw)) * v.pack.y;
    float3 yuv = float3(own * v.pack.x, uv) + more * v.pack.x * float3(1.0, v.what.w, v.what.w);
    float3 full = v.pack.z > 0.5 ? plain(v, own_curves, yuv * v.scale.xyz) : through(v.matrix, yuv * v.scale.xyz - v.black.xyz);
    if (v.how.z > 0.5) full = shown(v, curves, full);
    // The viewer's own choices, `Tone` in src/draw/view.rs.
    if (v.what.y > 0.5) full = pow(clamp(through(v.tone, clamp(full, 0.0, 1.0)) + v.after.x, 0.0, 1.0), float3(v.after.y));
    return float4(clamp(full + pattern(in.place.xy) * v.soft.w, 0.0, 1.0), 1.0);
}

// Subtitles and the program's own pictures are already drawn in the right size.
fragment float4 writing(Corner in [[stage_in]], constant Values &v [[buffer(0)]], Plane text [[texture(0)]]) {
    float4 color = text.read(min(uint2(in.at * v.size.xy), uint2(v.size.xy) - 1));
    if (v.what.x > 0.5 && color.a > 0.0) color.rgb = to_pq(through(v.gamut, pow(color.rgb / color.a, float3(2.4)))) * color.a;
    return color;
}

float rim(Plane data, int column, int row) {
    return dot(data.read(uint2(clamp(column, 0, int(data.get_width()) - 1), row)).rg, float2(255.0, 65280.0)) / 65535.0;
}

// As src/gl/figure.rs. `scale` is the color and `size` is from Figure::shape.
fragment float4 music(Corner in [[stage_in]], constant Values &v [[buffer(0)]], Plane data [[texture(0)]],
                      texture2d<float> dots [[texture(1)]]) {
    constexpr sampler smooth(filter::linear, address::clamp_to_edge);
    float3 accent = v.scale.xyz;
    float3 shape = v.size.xyz;
    float3 color;
    if (shape.x > 1.5) {
        color = figure_dot(accent, dots.sample(smooth, in.at).r);
    } else {
        float place = in.at.x * shape.y;
        if (shape.x < 0.5) {
            color = figure_column(accent, in.at, shape, rim(data, int(place), 0), rim(data, int(place), 1));
        } else {
            float before = floor(place - 0.5);
            float part = place - 0.5 - before;
            float low = mix(rim(data, int(before), 0), rim(data, int(before) + 1, 0), part) - shape.z * 0.75;
            float high = mix(rim(data, int(before), 1), rim(data, int(before) + 1, 1), part) + shape.z * 0.75;
            color = figure_column(accent, in.at, shape, low, high);
        }
    }
    if (v.what.x > 0.5) color = to_pq(through(v.gamut, pow(color, float3(2.4))));
    return float4(color, 1.0);
}
";

/// Which error a call in Metal gave.
unsafe fn why(error: Raw) -> String {
    // SAFETY: an NSError or null, and the text lives until the pool is drained.
    unsafe {
        if error.is_null() {
            return "unknown error".into();
        }
        let text: *const c_char = send!(send!(error, c"localizedDescription"; Raw), c"UTF8String"; *const c_char);
        if text.is_null() { "unknown error".into() } else { CStr::from_ptr(text).to_string_lossy().into_owned() }
    }
}

/// The textures for a picture, and what must live while it is drawn.
#[derive(Default)]
struct Slot {
    textures: [Option<Own>; 3],
    /// What they are made for, when they are our own and can be reused.
    made_for: [(usize, usize, usize); 3],
    /// CoreVideo's own objects around the textures.
    around: Vec<Object>,
    picture: Option<Arc<Picture>>,
    /// The latest that was drawn from here.
    work: Option<Own>,
    /// Both chroma components in the same texture, where the picture starts, and `Values::pack`.
    layout: (bool, [usize; 2], [f32; 2]),
}

/// Where it is drawn to.
struct Target {
    texture: Own,
    format: usize,
    width: usize,
    height: usize,
}

type Text = (Arc<Vec<Cue>>, [i32; 2], [i32; 4], Option<Own>);

pub struct Renderer {
    device: Own,
    queue: Own,
    library: Own,
    cache: Object,
    /// The shaders for each kind of surface that we have drawn on: the picture, the text and the music.
    pipelines: Vec<(usize, [Own; 3])>,
    slots: [Slot; FLIGHT],
    /// The one that has the latest picture.
    slot: usize,
    recipe: Option<Recipe>,
    curves: Own,
    /// The conversion for Dolby Vision, and which one it is.
    dolby: Option<(Arc<Dolby>, Own)>,
    /// The screen accepts HDR. That is only used for pictures that have it.
    hdr: bool,
    view: (View, u8),
    painter: Option<Result<Subtitles, String>>,
    written: Option<Text>,
    signs: overlays::Signs,
    /// The music as a figure.
    figure: Option<Arc<Figure>>,
    /// How the layer is set up now, and which layer.
    layer: Option<(Raw, Option<u32>)>,
}

// SAFETY: `layer` is just a name to compare with, and the rest is `Send`.
unsafe impl Send for Renderer {}

impl Renderer {
    /// # Safety
    /// `device` is an MTLDevice, or null for the system's own.
    pub unsafe fn new(device: Raw) -> Result<Self, String> {
        let _pool = Pool::new();
        // SAFETY: all methods and types are those that Metal describes.
        unsafe {
            let device = if device.is_null() { Own::new(MTLCreateSystemDefaultDevice()) } else { Own::shared(device) };
            let device = device.ok_or("there is no GPU with Metal")?;
            let queue = Own::new(send!(device.raw(), c"newCommandQueue"; Raw)).ok_or("Metal gives no queue")?;
            let source = format!(
                "#include <metal_stdlib>\nusing namespace metal;\n#define vec2 float2\n#define vec3 float3\n#define vec4 float4\n#define REACH {:?}f\n#define SCENE {:?}f\n#define SCENE_PEAK {:?}f\n#define EDGE {:?}f\n#define SHARP_ROOM {:?}f\n{TO_PQ}{SHARPEN}{SHADER}{PROGRAM}",
                light::REACH, light::SCENE, light::SCENE_PEAK, light::EDGE, SHARP_ROOM,
            );
            let source = string(&source).ok_or("out of memory")?;
            let mut error = null();
            let library = send!(device.raw(), c"newLibraryWithSource:options:error:", source.0 => Raw, null() => Raw, &mut error => *mut Raw; Raw);
            let library = Own::new(library).ok_or_else(|| format!("Metal rejects the drawing program: {}", why(error)))?;
            let mut cache = null();
            CVMetalTextureCacheCreate(null(), null(), device.raw(), null(), &mut cache);
            let cache = Object::new(cache).ok_or("CoreVideo gives no textures")?;
            let curves = buffer(&device, &[[0f32; 2]; 1024])?;
            Ok(Self {
                device, queue, library, cache, pipelines: Vec::new(), slots: Default::default(), slot: 0, recipe: None, curves, dolby: None, hdr: false,
                view: (View::default(), 0), painter: None, written: None, signs: Default::default(), figure: None, layer: None,
            })
        }
    }

    /// Says that the screen can show HDR. Ordinary pictures are still drawn as before.
    pub fn set_hdr(&mut self, on: bool) {
        self.hdr = on;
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

    /// Why subtitles cannot be shown.
    pub fn text_error(&self) -> Option<&str> {
        self.painter.as_ref()?.as_ref().err().map(String::as_str)
    }

    /// Draws in a CAMetalLayer and shows it. False when the layer has no
    /// free surface, for example when the app is in the background.
    ///
    /// # Safety
    /// `layer` is a live CAMetalLayer, and only this thread draws in it.
    pub unsafe fn present(&mut self, layer: Raw, picture: Option<&Arc<Picture>>, text: Option<&Arc<Vec<Cue>>>, width: usize, height: usize) -> Result<bool, String> {
        if width == 0 || height == 0 {
            return Ok(false);
        }
        let _pool = Pool::new();
        let look = picture.filter(|_| self.hdr).and_then(|p| brightest(p));
        // SAFETY: as in `new`.
        unsafe {
            self.prepare(layer, look);
            send!(layer, c"setDrawableSize:", Size(width as f64, height as f64) => Size);
            let drawable: Raw = send!(layer, c"nextDrawable"; Raw);
            if drawable.is_null() {
                return Ok(false);
            }
            let texture = Own::shared(send!(drawable, c"texture"; Raw)).ok_or("the layer has no texture")?;
            let work = self.encode(&target(texture), look.is_some(), picture, text)?;
            send!(work.raw(), c"presentDrawable:", drawable => Raw);
            send!(work.raw(), c"commit");
        }
        Ok(true)
    }

    /// Draws in a texture, for example for picture-in-picture or a still image, and
    /// waits until it has finished. `wide`: as PQ in BT.2020.
    ///
    /// # Safety
    /// `texture` is a live MTLTexture that can be drawn into, from the same GPU.
    pub unsafe fn draw(&mut self, texture: Raw, wide: bool, picture: Option<&Arc<Picture>>, text: Option<&Arc<Vec<Cue>>>) -> Result<(), String> {
        let _pool = Pool::new();
        // SAFETY: as in `new`.
        unsafe {
            let texture = Own::shared(texture).ok_or("no texture")?;
            let work = self.encode(&target(texture), wide, picture, text)?;
            send!(work.raw(), c"commit");
            send!(work.raw(), c"waitUntilCompleted");
            let error = send!(work.raw(), c"error"; Raw);
            if error.is_null() { Ok(()) } else { Err(format!("Metal could not draw: {}", why(error))) }
        }
    }

    /// Sets up the layer for HDR or an ordinary picture, if it is not already.
    unsafe fn prepare(&mut self, layer: Raw, look: Option<u32>) {
        if self.layer != Some((layer, look)) {
            // SAFETY: according to the caller.
            unsafe { dress(self.device.raw(), layer, look) };
            self.layer = Some((layer, look));
        }
    }

    fn pipeline(&mut self, format: usize) -> Result<usize, String> {
        if let Some(at) = self.pipelines.iter().position(|p| p.0 == format) {
            return Ok(at);
        }
        // SAFETY: as in `new`.
        unsafe {
            let function = |name: &str| {
                let name = string(name).ok_or("out of memory")?;
                Own::new(send!(self.library.raw(), c"newFunctionWithName:", name.0 => Raw; Raw)).ok_or("the drawing program lacks a part")
            };
            let vertex = function("corners")?;
            let make = |name: &str, over: bool| {
                let part = function(name)?;
                let plan = Own::new(send!(class(c"MTLRenderPipelineDescriptor"), c"new"; Raw)).ok_or("out of memory")?;
                send!(plan.raw(), c"setVertexFunction:", vertex.raw() => Raw);
                send!(plan.raw(), c"setFragmentFunction:", part.raw() => Raw);
                let color: Raw = send!(send!(plan.raw(), c"colorAttachments"; Raw), c"objectAtIndexedSubscript:", 0 => usize; Raw);
                send!(color, c"setPixelFormat:", format => usize);
                if over {
                    // The colors are already multiplied by the coverage: one, and one minus the coverage.
                    send!(color, c"setBlendingEnabled:", 1 => i8);
                    send!(color, c"setSourceRGBBlendFactor:", 1 => usize);
                    send!(color, c"setSourceAlphaBlendFactor:", 1 => usize);
                    send!(color, c"setDestinationRGBBlendFactor:", 5 => usize);
                    send!(color, c"setDestinationAlphaBlendFactor:", 5 => usize);
                }
                let mut error = null();
                let made = send!(self.device.raw(), c"newRenderPipelineStateWithDescriptor:error:", plan.raw() => Raw, &mut error => *mut Raw; Raw);
                Own::new(made).ok_or_else(|| format!("Metal can't link the drawing program: {}", why(error)))
            };
            let all = [make("picture", false)?, make("writing", true)?, make("music", false)?];
            self.pipelines.push((format, all));
        }
        Ok(self.pipelines.len() - 1)
    }

    /// The picture to textures, if it is not already there.
    unsafe fn load(&mut self, picture: &Arc<Picture>) -> Result<(), String> {
        if self.slots[self.slot].picture.as_ref().is_some_and(|p| Arc::ptr_eq(p, picture)) {
            return Ok(());
        }
        self.slot = (self.slot + 1) % FLIGHT;
        let slot = &mut self.slots[self.slot];
        // SAFETY: as in `new`.
        unsafe {
            if let Some(work) = slot.work.take() {
                // The GPU may still be reading the textures.
                send!(work.raw(), c"waitUntilCompleted");
            }
            slot.picture = None;
            if let Pixels::Card { owner, at } = &picture.pixels
                && let Some(surface) = owner.any().downcast_ref::<Surface<Image>>()
            {
                slot.wrap(&self.cache, surface, *at)?;
            } else {
                slot.upload(&self.device, picture)?;
            }
        }
        slot.picture = Some(picture.clone());
        Ok(())
    }

    /// Computes how the colors of the picture are to be shown, when the information is new.
    fn adapt(&mut self, format: &VideoFormat, wide: bool) -> Result<(), String> {
        let mapping = self.view.0.mapping;
        if !self.recipe.as_ref().is_some_and(|r| r.fits(format, wide, mapping)) {
            let recipe = Recipe::with(format, wide, mapping);
            if let Some(plan) = &recipe.plan {
                // A new one every time, because the GPU may still be reading the old one.
                self.curves = buffer(&self.device, &plan.curves())?;
            }
            self.recipe = Some(recipe);
        }
        Ok(())
    }

    /// Draws the text in memory and makes a texture of it, when it is new. Returns the box
    /// it covers, counted from the top left corner of the picture.
    unsafe fn write(&mut self, cues: &Arc<Vec<Cue>>, width: i32, height: i32) -> Result<(), String> {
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
            let (w, h) = (area[2] as usize, area[3] as usize);
            let first = (area[1] as usize * canvas.width + area[0] as usize) * 4;
            let data = canvas.pixels[first..].as_ptr();
            // SAFETY: the box lies within the surface, and the rows are as long as stated.
            unsafe {
                let made = new_texture(&self.device, RGBA8, w, h)?;
                fill(&made, w, h, data.cast(), canvas.width * 4);
                texture = Some(made);
            }
        }
        self.written = Some((cues.clone(), [width, height], area, texture));
        Ok(())
    }

    /// All the drawing, but not started yet.
    unsafe fn encode(&mut self, target: &Target, wide: bool, picture: Option<&Arc<Picture>>, text: Option<&Arc<Vec<Cue>>>) -> Result<Own, String> {
        let pipeline = self.pipeline(target.format)?;
        // SAFETY: as in `new`. Everything the shader reads lives until `work` has
        // finished: the queue's work holds on to textures and buffers, and the slot to the rest.
        unsafe {
            if let Some(picture) = picture {
                self.load(picture)?;
                self.adapt(&picture.format, wide)?;
                // Usually it is the same for many pictures in a row. The GPU may still be reading the old one.
                if let Some(own) = &picture.dolby
                    && !self.dolby.as_ref().is_some_and(|old| Arc::ptr_eq(&old.0, own))
                {
                    self.dolby = Some((own.clone(), buffer(&self.device, &own.table())?));
                }
            }
            let (mut values, area) = match (picture, &self.recipe) {
                (Some(picture), Some(recipe)) => self.slots[self.slot].values(picture, recipe, &self.view, target, wide),
                _ => (Values::default(), [0; 4]),
            };
            if let Some(text) = text.filter(|_| picture.is_some()) {
                self.write(text, area[2], area[3])?;
            }
            let signs = self.signs.ready(&self.device, target, wide)?;
            let figure = match self.figure.as_ref().filter(|_| picture.is_none()) {
                Some(figure) => Some(play(&self.device, figure, target, wide)?),
                None => None,
            };
            let work = Own::shared(send!(self.queue.raw(), c"commandBuffer"; Raw)).ok_or("Metal does not take any more")?;
            let pass: Raw = send!(class(c"MTLRenderPassDescriptor"), c"renderPassDescriptor"; Raw);
            let color: Raw = send!(send!(pass, c"colorAttachments"; Raw), c"objectAtIndexedSubscript:", 0 => usize; Raw);
            send!(color, c"setTexture:", target.texture.raw() => Raw);
            // Clear first, then store.
            send!(color, c"setLoadAction:", 2 => usize);
            send!(color, c"setStoreAction:", 1 => usize);
            send!(color, c"setClearColor:", Clear(0.0, 0.0, 0.0, 1.0) => Clear);
            let draw: Raw = send!(work.raw(), c"renderCommandEncoderWithDescriptor:", pass => Raw; Raw);
            if draw.is_null() {
                return Err("Metal can't draw on the surface".into());
            }
            let rectangle = |[x, y, w, h]: [i32; 4], program: &Own, values: &Values| {
                let place = Viewport([x.into(), y.into(), w.into(), h.into(), 0.0, 1.0]);
                send!(draw, c"setViewport:", place => Viewport);
                send!(draw, c"setRenderPipelineState:", program.raw() => Raw);
                for name in [true, false] {
                    let (data, size) = ((&raw const *values).cast::<c_void>(), size_of::<Values>());
                    if name {
                        send!(draw, c"setVertexBytes:length:atIndex:", data => *const c_void, size => usize, 0 => usize);
                    } else {
                        send!(draw, c"setFragmentBytes:length:atIndex:", data => *const c_void, size => usize, 0 => usize);
                    }
                }
                // Four corners in a strip.
                send!(draw, c"drawPrimitives:vertexStart:vertexCount:", 4 => usize, 0 => usize, 4 => usize);
            };
            let (_, [program, over, music]) = &self.pipelines[pipeline];
            if picture.is_some() && area[2] > 0 && area[3] > 0 {
                let slot = &self.slots[self.slot];
                for n in 0..3 {
                    // If the chroma components are together the third is never read, but there must be one.
                    let texture = slot.textures[n].as_ref().or(slot.textures[1].as_ref()).map_or(null(), Own::raw);
                    send!(draw, c"setFragmentTexture:atIndex:", texture => Raw, n => usize);
                }
                send!(draw, c"setFragmentBuffer:offset:atIndex:", self.curves.raw() => Raw, 0 => usize, 1 => usize);
                // Without Dolby Vision it is never read, but there must be one.
                let own = self.dolby.as_ref().map_or(&self.curves, |d| &d.1);
                send!(draw, c"setFragmentBuffer:offset:atIndex:", own.raw() => Raw, 0 => usize, 2 => usize);
                rectangle(area, program, &values);
                if let (Some(text), Some((written, _, place, Some(texture)))) = (text, &self.written)
                    && Arc::ptr_eq(text, written)
                {
                    let [left, top, w, h] = *place;
                    values.across = [1.0, 0.0, 0.0, 0.0];
                    values.down = [0.0, 1.0, 0.0, 0.0];
                    values.size = [w as f32, h as f32, 0.0, 0.0];
                    values.gamut = rows(light::between(Primaries::Bt709, Primaries::Bt2020));
                    send!(draw, c"setFragmentTexture:atIndex:", texture.raw() => Raw, 0 => usize);
                    rectangle([area[0] + left, area[1] + top, w, h], over, &values);
                }
            }
            if let Some((area, texture, values)) = &figure {
                for n in 0..2 {
                    send!(draw, c"setFragmentTexture:atIndex:", texture.raw() => Raw, n => usize);
                }
                rectangle(*area, music, values);
            }
            for (area, texture, values) in &signs {
                send!(draw, c"setFragmentTexture:atIndex:", texture.raw() => Raw, 0 => usize);
                rectangle(*area, over, values);
            }
            send!(draw, c"endEncoding");
            self.slots[self.slot].work = Own::shared(work.raw());
            Ok(work)
        }
    }
}

/// The picture's brightest point in cd/m² when it is in HDR, otherwise nothing. More distinct values
/// than this would make the layer be set up again unnecessarily.
pub(crate) fn brightest(picture: &Picture) -> Option<u32> {
    let colour = picture.format.colours();
    (colour.transfer != Transfer::Sdr).then(|| (light::peak(&colour) / 50.0).ceil() as u32 * 50)
}

/// The layer's settings for HDR with a brightest point this bright, or for an ordinary picture.
///
/// # Safety
/// `device` is a live MTLDevice, and `layer` a live CAMetalLayer.
unsafe fn dress(device: Raw, layer: Raw, look: Option<u32>) {
    let wide = look.is_some();
    // SAFETY: as in `Renderer::new`. What does not exist in all systems is asked for first.
    unsafe {
        let can = |name: &CStr| send!(layer, c"respondsToSelector:", selector(name) => Raw; i8) != 0;
        send!(layer, c"setDevice:", device => Raw);
        send!(layer, c"setPixelFormat:", if wide { BGR10A2 } else { BGRA8 } => usize);
        // An ordinary picture is marked as sRGB, so that it is not too saturated on a screen with more colors.
        if let Some(space) = Object::new(CGColorSpaceCreateWithName(if wide { kCGColorSpaceITUR_2100_PQ } else { kCGColorSpaceSRGB })) {
            send!(layer, c"setColorspace:", space.0 => Raw);
        }
        if can(c"setWantsExtendedDynamicRangeContent:") {
            send!(layer, c"setWantsExtendedDynamicRangeContent:", i8::from(wide) => i8);
        }
        let metadata = class(c"CAEDRMetadata");
        if can(c"setEDRMetadata:") && !metadata.is_null() {
            // One is 10,000 cd/m² in a format between zero and one, according to Apple. The system takes care of
            // what the screen cannot manage.
            let kind = if let Some(most) = look {
                send!(metadata, c"HDR10MetadataWithMinLuminance:maxLuminance:opticalOutputScale:", 0.005 => f32, most as f32 => f32, 10_000.0 => f32; Raw)
            } else {
                null()
            };
            send!(layer, c"setEDRMetadata:", kind => Raw);
        }
    }
}

impl Drop for Renderer {
    fn drop(&mut self) {
        let _pool = Pool::new();
        for work in self.slots.iter().filter_map(|s| s.work.as_ref()) {
            // SAFETY: as in `new`.
            unsafe { send!(work.raw(), c"waitUntilCompleted") };
        }
        // SAFETY: the cache is alive.
        unsafe { CVMetalTextureCacheFlush(self.cache.0, 0) };
    }
}

impl Slot {
    /// The hardware decoder's own surface, without a copy.
    unsafe fn wrap(&mut self, cache: &Object, surface: &Surface<Image>, at: (usize, usize)) -> Result<(), String> {
        let deep = surface.shape.depth > 8;
        let (width, height) = crate::video::toolbox::Buffer::size(&surface.buffer);
        let (sx, sy) = surface.shape.sampling.shift();
        (self.textures, self.made_for) = Default::default();
        self.around.clear();
        for n in 0..2 {
            let format = [[R8, RG8], [R16, RG16]][usize::from(deep)][n];
            let (w, h) = if n == 0 { (width, height) } else { (width.div_ceil(1 << sx), height.div_ceil(1 << sy)) };
            let mut out = null();
            // SAFETY: the buffer and the cache are alive, and CoreVideo holds on to what is needed.
            unsafe {
                let code = CVMetalTextureCacheCreateTextureFromImage(null(), cache.0, surface.buffer.raw(), null(), format, w, h, n, &mut out);
                let around = Object::new(out).filter(|_| code == 0).ok_or_else(|| format!("CoreVideo gives no texture ({code})"))?;
                self.textures[n] = Own::shared(CVMetalTextureGetTexture(around.0));
                self.around.push(around);
            }
        }
        let from = [at.0.saturating_sub(surface.from.0), at.1.saturating_sub(surface.from.1)];
        // The bits are at the top of each word.
        let pack = if deep { 65535.0 / f32::from(1u16 << (16 - surface.shape.depth)) } else { 255.0 };
        self.layout = (true, from, [pack; 2]);
        Ok(())
    }

    /// The visible picture from the computer's memory.
    unsafe fn upload(&mut self, device: &Own, picture: &Picture) -> Result<(), String> {
        self.around.clear();
        let mut pack = [255.0; 2];
        for n in 0..3 {
            let view = picture.plane(n);
            // Black and white has no chroma planes: one pixel is enough, and it counts as zero.
            let empty = view.width == 0 || view.height == 0;
            let (w, h) = if empty { (1, 1) } else { (view.width, view.height) };
            let (format, data, bytes): (_, *const c_void, _) = match view.samples {
                _ if empty => (R8, [0u8; 2].as_ptr().cast(), 1),
                Samples::U8(samples) => (R8, samples.as_ptr().cast(), 1),
                Samples::U16(samples) => (R16, samples.as_ptr().cast(), 2),
            };
            if bytes == 2 {
                pack[n.min(1)] = 65535.0;
            }
            if self.made_for[n] != (format, w, h) || self.textures[n].is_none() {
                self.made_for[n] = (format, w, h);
                // SAFETY: as in `Renderer::new`.
                self.textures[n] = Some(unsafe { new_texture(device, format, w, h)? });
            }
            if let Some(texture) = &self.textures[n] {
                // SAFETY: the plane holds its rows, and no one is drawing with the texture now.
                unsafe { fill(texture, w, h, data, if empty { 1 } else { view.stride * bytes }) };
            }
        }
        self.layout = (false, [0; 2], pack);
        Ok(())
    }

    /// What the shader is to know, and where on the surface the picture ends up.
    fn values(&self, picture: &Picture, recipe: &Recipe, (view, own): &(View, u8), target: &Target, wide: bool) -> (Values, [i32; 4]) {
        let format = &picture.format;
        let subject = Subject { size: (format.width, format.height), aspect: format.aspect, turn: *own };
        let place = view.place(subject, target.width as i32, target.height as i32);
        let placing = Placing::new(format, &place);
        let tone = view.tone(recipe.weights[0], recipe.weights[1]);
        let (paired, from, pack) = self.layout;
        let (sx, sy) = format.sampling.shift();
        let tint = if format.sampling == Sampling::Mono { (1, 1) } else { format.plane(1) };
        let map = place.map;
        let flag = |on: bool| f32::from(u8::from(on));
        let four = |a: [f32; 2], b: [f32; 2]| [a[0], a[1], b[0], b[1]];
        let three = |a: [f32; 3], b: f32| [a[0], a[1], a[2], b];
        let mut values = Values {
            across: [map[0], map[1], map[2], 0.0],
            down: [map[3], map[4], map[5], 0.0],
            size: four(placing.size0, placing.size1),
            shift: four(placing.shift1, from.map(|v| v as f32)),
            step: four(placing.step0, placing.step1),
            last: [format.width - 1, format.height - 1, tint.0 - 1, tint.1 - 1].map(|v| v as f32),
            pack: four(pack, [0.0; 2]),
            scale: three(recipe.scale, 0.0),
            black: three(recipe.black, 0.0),
            matrix: rows(recipe.matrix),
            // Changed colors end up between the steps, even with eight bits.
            soft: [0.0, 0.0, 0.0, if tone.is_some() { recipe.step } else { recipe.dither }],
            after: [0.0, 1.0, (from[0] >> sx) as f32, (from[1] >> sy) as f32],
            how: [flag(!placing.smaller), flag(paired), flag(recipe.plan.is_some()), 0.0],
            // In red, green and blue only green is in the first plane, but all should be changed equally.
            what: [flag(wide), flag(tone.is_some()), view.sharpness.clamp(0.0, SHARPEST), flag(format.colours().matrix == Matrix::Rgb)],
            ..Values::default()
        };
        if let Some(own) = &picture.dolby {
            values.pack[2] = 1.0;
            values.scale = three([1.0 / f32::from(1u16 << format.depth.0); 3], 0.0);
            values.black = three(own.offset.map(|v| v as f32), 0.0);
            values.matrix = rows(own.matrix);
            values.linear = rows(own.linear);
        }
        if let Some(plan) = &recipe.plan {
            values.how[3] = flag(plan.scene);
            values.soft = three(plan.soft.map(|v| v as f32), values.soft[3]);
            values.gamut = rows(plan.gamut);
        }
        if let Some(tone) = &tone {
            values.tone = [0, 1, 2].map(|n| [tone.matrix[n], tone.matrix[n + 3], tone.matrix[n + 6], 0.0]);
            (values.after[0], values.after[1]) = (tone.offset, tone.power);
        }
        (values, place.area)
    }
}

/// The figure as a texture, where it lies and what the shader is to know.
fn play(device: &Own, figure: &Figure, target: &Target, wide: bool) -> Result<([i32; 4], Own, Values), String> {
    let area = figure.kind.area(target.width as i32, target.height as i32);
    let (format, bytes) = if figure.is_columns() { (RG8, 2) } else { (R8, 1) };
    let (w, h) = (figure.width, figure.height);
    if figure.data.len() < w * h * bytes {
        return Err("the figure is too short".into());
    }
    // SAFETY: the rows are tightly packed, and all of them exist. The texture is new every time, so no one
    // is reading it.
    let texture = unsafe {
        let made = new_texture(device, format, w, h)?;
        fill(&made, w, h, figure.data.as_ptr().cast(), w * bytes);
        made
    };
    let [r, g, b, _] = figure.color.map(|c| f32::from(c) / 255.0);
    let [sort, count, pixel] = figure.shape(area[3]);
    let values = Values {
        across: [1.0, 0.0, 0.0, 0.0],
        down: [0.0, 1.0, 0.0, 0.0],
        size: [sort, count, pixel, 0.0],
        scale: [r, g, b, 0.0],
        gamut: rows(light::between(Primaries::Bt709, Primaries::Bt2020)),
        what: [f32::from(u8::from(wide)), 0.0, 0.0, 0.0],
        ..Values::default()
    };
    Ok((area, texture, values))
}

fn rows(grid: Grid) -> [[f32; 4]; 3] {
    grid.map(|row| [row[0] as f32, row[1] as f32, row[2] as f32, 0.0])
}

/// # Safety
/// `texture` is an MTLTexture.
unsafe fn target(texture: Own) -> Target {
    // SAFETY: as stated above.
    unsafe {
        let number = |raw| -> [usize; 3] { [send!(raw, c"pixelFormat"; usize), send!(raw, c"width"; usize), send!(raw, c"height"; usize)] };
        let [format, width, height] = number(texture.raw());
        Target { texture, format, width, height }
    }
}

fn buffer(device: &Own, data: &[[f32; 2]]) -> Result<Own, String> {
    // SAFETY: the contents are copied.
    let made = unsafe {
        Own::new(send!(device.raw(), c"newBufferWithBytes:length:options:", data.as_ptr().cast() => *const c_void, size_of_val(data) => usize, 0 => usize; Raw))
    };
    made.ok_or_else(|| "out of memory on the GPU".into())
}

/// A texture that the shader can read.
unsafe fn new_texture(device: &Own, format: usize, width: usize, height: usize) -> Result<Own, String> {
    // SAFETY: as in `Renderer::new`.
    unsafe {
        let plan: Raw = send!(
            class(c"MTLTextureDescriptor"), c"texture2DDescriptorWithPixelFormat:width:height:mipmapped:",
            format => usize, width => usize, height => usize, 0 => i8; Raw
        );
        Own::new(send!(device.raw(), c"newTextureWithDescriptor:", plan => Raw; Raw)).ok_or_else(|| "out of memory on the GPU".into())
    }
}

/// # Safety
/// `data` holds `height` rows with `stride` bytes between them, and no one is drawing with the texture.
unsafe fn fill(texture: &Own, width: usize, height: usize, data: *const c_void, stride: usize) {
    // SAFETY: as stated above.
    unsafe {
        send!(
            texture.raw(), c"replaceRegion:mipmapLevel:withBytes:bytesPerRow:",
            Region::new(width, height) => Region, 0 => usize, data => *const c_void, stride => usize
        );
    }
}

/// A surface to draw on and read back, for still images and tests.
pub struct Canvas {
    texture: Own,
    width: usize,
    height: usize,
}

impl Canvas {
    /// Eight bits per color, or ten with `deep`.
    pub fn new(renderer: &Renderer, width: usize, height: usize, deep: bool) -> Result<Self, String> {
        let _pool = Pool::new();
        // SAFETY: as in `Renderer::new`.
        unsafe {
            let format = if deep { BGR10A2 } else { BGRA8 };
            let plan: Raw = send!(
                class(c"MTLTextureDescriptor"), c"texture2DDescriptorWithPixelFormat:width:height:mipmapped:",
                format => usize, width => usize, height => usize, 0 => i8; Raw
            );
            // Shared memory, and can be drawn into.
            send!(plan, c"setStorageMode:", 0 => usize);
            send!(plan, c"setUsage:", 5 => usize);
            let texture = Own::new(send!(renderer.device.raw(), c"newTextureWithDescriptor:", plan => Raw; Raw));
            Ok(Self { texture: texture.ok_or("out of memory on the GPU")?, width, height })
        }
    }

    pub fn raw(&self) -> Raw {
        self.texture.raw()
    }

    /// The pixels row by row, from the top, as they are in the surface: four bytes each.
    pub fn read(&self) -> Vec<u32> {
        let mut out = vec![0u32; self.width * self.height];
        // SAFETY: `out` holds all rows.
        unsafe {
            send!(
                self.texture.raw(), c"getBytes:bytesPerRow:fromRegion:mipmapLevel:",
                out.as_mut_ptr().cast() => *mut c_void, self.width * 4 => usize, Region::new(self.width, self.height) => Region, 0 => usize
            );
        }
        out
    }
}
