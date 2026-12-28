//! Ritar bilden med Metal, i ett CAMetalLayer eller en textur. Samma väg som
//! src/gl.rs: `Recipe` är färgerna, `Placing` platserna och `Plan::show` facit.
//! En yta från VideoToolbox ritas som den är, utan att kopieras.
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

/// Så många bilder får grafikkortet ha på gång.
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

/// Det ritprogrammet får veta. Bara fyrtal, så att det ligger likadant i båda språken.
#[repr(C)]
#[derive(Clone, Copy, Default)]
struct Values {
    across: [f32; 4],
    down: [f32; 4],
    /// Bildens storlek i ljusets och färgens punkter.
    size: [f32; 4],
    /// Färgens förskjutning, och var den synliga bilden börjar i ytan.
    shift: [f32; 4],
    step: [f32; 4],
    /// Den sista synliga punkten i ljuset och i färgen.
    last: [f32; 4],
    /// Vad texturens värden gånger det här ger: bildens egna tal. Sedan om det är Dolby Vision.
    pack: [f32; 4],
    scale: [f32; 4],
    black: [f32; 4],
    matrix: [[f32; 4]; 3],
    gamut: [[f32; 4]; 3],
    /// Och utjämningen sist.
    soft: [f32; 4],
    tone: [[f32; 4]; 3],
    /// Tillägg, potens.
    after: [f32; 4],
    /// Större, båda färgerna i samma textur, räkna om ljuset, ljus framför kameran.
    how: [f32; 4],
    /// HDR ut, tittarens färger, skärpa, och om den gäller alla tre planen.
    what: [f32; 4],
    /// Från ögats tre färger, i Dolby Vision.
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

// Ett plan, eller två som ligger i varsin textur.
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

// Medelvärdet av allt som ryms i en punkt på skärmen.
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

// Det som skärpan lägger till ljusstyrkan. `own` är den utan.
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

// Samma uträkning som Plan::show i src/video/light.rs, där den förklaras.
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

// En färgs väg till HDR i Dolby Vision, som Dolby::show i src/video/dolby.rs.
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

// Profil 5 blir som en vanlig HDR10-bild i rött, grönt och blått.
float3 plain(constant Values &v, constant float2 *own, float3 signal) {
    constant float2 *ends = own + 3 * 1024 + 1021;
    float3 inside = clamp(signal, float3(ends[0].r, ends[1].r, ends[2].r), float3(ends[0].g, ends[1].g, ends[2].g));
    float3 eye = through(v.matrix, float3(bent(own, 0, signal, inside), bent(own, 1, signal, inside), bent(own, 2, signal, inside)) - v.black.xyz);
    return to_pq(through(v.linear, from_pq(eye)));
}

// Ett jämnt mönster på 8 gånger 8 punkter, i delar av ett steg.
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
    // Tittarens egna val, `Tone` i src/draw/view.rs.
    if (v.what.y > 0.5) full = pow(clamp(through(v.tone, clamp(full, 0.0, 1.0)) + v.after.x, 0.0, 1.0), float3(v.after.y));
    return float4(clamp(full + pattern(in.place.xy) * v.soft.w, 0.0, 1.0), 1.0);
}

// Undertexter och programmets egna bilder är redan ritade i rätt storlek.
fragment float4 writing(Corner in [[stage_in]], constant Values &v [[buffer(0)]], Plane text [[texture(0)]]) {
    float4 color = text.read(min(uint2(in.at * v.size.xy), uint2(v.size.xy) - 1));
    if (v.what.x > 0.5 && color.a > 0.0) color.rgb = to_pq(through(v.gamut, pow(color.rgb / color.a, float3(2.4)))) * color.a;
    return color;
}

float rim(Plane data, int column, int row) {
    return dot(data.read(uint2(clamp(column, 0, int(data.get_width()) - 1), row)).rg, float2(255.0, 65280.0)) / 65535.0;
}

// Som src/gl/figure.rs. `scale` är färgen och `size` är från Figure::shape.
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

/// Vad ett anrop i Metal gav för fel.
unsafe fn why(error: Raw) -> String {
    // SAFETY: ett NSError eller noll, och texten lever tills poolen töms.
    unsafe {
        if error.is_null() {
            return "okänt fel".into();
        }
        let text: *const c_char = send!(send!(error, c"localizedDescription"; Raw), c"UTF8String"; *const c_char);
        if text.is_null() { "okänt fel".into() } else { CStr::from_ptr(text).to_string_lossy().into_owned() }
    }
}

/// Texturerna till en bild, och det som måste leva medan den ritas.
#[derive(Default)]
struct Slot {
    textures: [Option<Own>; 3],
    /// Vad de är gjorda för, när de är våra egna och går att använda igen.
    made_for: [(usize, usize, usize); 3],
    /// CoreVideos egna objekt runt texturerna.
    around: Vec<Object>,
    picture: Option<Arc<Picture>>,
    /// Det senaste som ritades härifrån.
    work: Option<Own>,
    /// Båda färgerna i samma textur, var bilden börjar, och `Values::pack`.
    layout: (bool, [usize; 2], [f32; 2]),
}

/// Vart det ritas.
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
    /// Ritprogrammen för varje sorts yta som vi har ritat på: bilden, texten och musiken.
    pipelines: Vec<(usize, [Own; 3])>,
    slots: [Slot; FLIGHT],
    /// Den som har den senaste bilden.
    slot: usize,
    recipe: Option<Recipe>,
    curves: Own,
    /// Omräkningen för Dolby Vision, och vilken det är.
    dolby: Option<(Arc<Dolby>, Own)>,
    /// Skärmen tar emot HDR. Det används bara för bilder som har det.
    hdr: bool,
    view: (View, u8),
    painter: Option<Result<Subtitles, String>>,
    written: Option<Text>,
    signs: overlays::Signs,
    /// Musiken som figur.
    figure: Option<Arc<Figure>>,
    /// Hur lagret är inställt nu, och på vilket.
    layer: Option<(Raw, Option<u32>)>,
}

// SAFETY: `layer` är bara ett namn att jämföra med, och resten är `Send`.
unsafe impl Send for Renderer {}

impl Renderer {
    /// # Safety
    /// `device` är en MTLDevice, eller noll för systemets egen.
    pub unsafe fn new(device: Raw) -> Result<Self, String> {
        let _pool = Pool::new();
        // SAFETY: alla metoder och typer är de som Metal beskriver.
        unsafe {
            let device = if device.is_null() { Own::new(MTLCreateSystemDefaultDevice()) } else { Own::shared(device) };
            let device = device.ok_or("det finns inget grafikkort med Metal")?;
            let queue = Own::new(send!(device.raw(), c"newCommandQueue"; Raw)).ok_or("Metal ger ingen kö")?;
            let source = format!(
                "#include <metal_stdlib>\nusing namespace metal;\n#define vec2 float2\n#define vec3 float3\n#define vec4 float4\n#define REACH {:?}f\n#define SCENE {:?}f\n#define SCENE_PEAK {:?}f\n#define EDGE {:?}f\n#define SHARP_ROOM {:?}f\n{TO_PQ}{SHARPEN}{SHADER}{PROGRAM}",
                light::REACH, light::SCENE, light::SCENE_PEAK, light::EDGE, SHARP_ROOM,
            );
            let source = string(&source).ok_or("slut på minne")?;
            let mut error = null();
            let library = send!(device.raw(), c"newLibraryWithSource:options:error:", source.0 => Raw, null() => Raw, &mut error => *mut Raw; Raw);
            let library = Own::new(library).ok_or_else(|| format!("Metal godkänner inte ritprogrammet: {}", why(error)))?;
            let mut cache = null();
            CVMetalTextureCacheCreate(null(), null(), device.raw(), null(), &mut cache);
            let cache = Object::new(cache).ok_or("CoreVideo ger inga texturer")?;
            let curves = buffer(&device, &[[0f32; 2]; 1024])?;
            Ok(Self {
                device, queue, library, cache, pipelines: Vec::new(), slots: Default::default(), slot: 0, recipe: None, curves, dolby: None, hdr: false,
                view: (View::default(), 0), painter: None, written: None, signs: Default::default(), figure: None, layer: None,
            })
        }
    }

    /// Säger att skärmen kan visa HDR. Vanliga bilder ritas som förut ändå.
    pub fn set_hdr(&mut self, on: bool) {
        self.hdr = on;
    }

    /// Tittarens färger, form, zoom, utsnitt och vridning, från nästa bild.
    /// `own` är filens vridning i kvarts varv medurs.
    pub fn set_view(&mut self, view: View, own: u8) {
        self.view = (view, own);
    }

    /// Musiken som figur, från nästa gång det ritas, men bara när där inte finns någon bild.
    pub fn set_figure(&mut self, figure: Option<Arc<Figure>>) {
        self.figure = figure;
    }

    /// Varför undertexter inte går att visa.
    pub fn text_error(&self) -> Option<&str> {
        self.painter.as_ref()?.as_ref().err().map(String::as_str)
    }

    /// Ritar i ett CAMetalLayer och visar det. Falskt när lagret inte har någon
    /// ledig yta, till exempel när appen ligger i bakgrunden.
    ///
    /// # Safety
    /// `layer` är ett levande CAMetalLayer, och bara den här tråden ritar i det.
    pub unsafe fn present(&mut self, layer: Raw, picture: Option<&Arc<Picture>>, text: Option<&Arc<Vec<Cue>>>, width: usize, height: usize) -> Result<bool, String> {
        if width == 0 || height == 0 {
            return Ok(false);
        }
        let _pool = Pool::new();
        let look = picture.filter(|_| self.hdr).and_then(|p| brightest(p));
        // SAFETY: som i `new`.
        unsafe {
            self.prepare(layer, look);
            send!(layer, c"setDrawableSize:", Size(width as f64, height as f64) => Size);
            let drawable: Raw = send!(layer, c"nextDrawable"; Raw);
            if drawable.is_null() {
                return Ok(false);
            }
            let texture = Own::shared(send!(drawable, c"texture"; Raw)).ok_or("lagret har ingen textur")?;
            let work = self.encode(&target(texture), look.is_some(), picture, text)?;
            send!(work.raw(), c"presentDrawable:", drawable => Raw);
            send!(work.raw(), c"commit");
        }
        Ok(true)
    }

    /// Ritar i en textur, till exempel till bild-i-bild eller en stillbild, och
    /// väntar tills det är klart. `wide`: som PQ i BT.2020.
    ///
    /// # Safety
    /// `texture` är en levande MTLTexture som går att rita i, från samma grafikkort.
    pub unsafe fn draw(&mut self, texture: Raw, wide: bool, picture: Option<&Arc<Picture>>, text: Option<&Arc<Vec<Cue>>>) -> Result<(), String> {
        let _pool = Pool::new();
        // SAFETY: som i `new`.
        unsafe {
            let texture = Own::shared(texture).ok_or("ingen textur")?;
            let work = self.encode(&target(texture), wide, picture, text)?;
            send!(work.raw(), c"commit");
            send!(work.raw(), c"waitUntilCompleted");
            let error = send!(work.raw(), c"error"; Raw);
            if error.is_null() { Ok(()) } else { Err(format!("Metal kunde inte rita: {}", why(error))) }
        }
    }

    /// Ställer in lagret för HDR eller vanlig bild, om det inte redan är det.
    unsafe fn prepare(&mut self, layer: Raw, look: Option<u32>) {
        if self.layer != Some((layer, look)) {
            // SAFETY: enligt den som anropar.
            unsafe { dress(self.device.raw(), layer, look) };
            self.layer = Some((layer, look));
        }
    }

    fn pipeline(&mut self, format: usize) -> Result<usize, String> {
        if let Some(at) = self.pipelines.iter().position(|p| p.0 == format) {
            return Ok(at);
        }
        // SAFETY: som i `new`.
        unsafe {
            let function = |name: &str| {
                let name = string(name).ok_or("slut på minne")?;
                Own::new(send!(self.library.raw(), c"newFunctionWithName:", name.0 => Raw; Raw)).ok_or("ritprogrammet saknar en del")
            };
            let vertex = function("corners")?;
            let make = |name: &str, over: bool| {
                let part = function(name)?;
                let plan = Own::new(send!(class(c"MTLRenderPipelineDescriptor"), c"new"; Raw)).ok_or("slut på minne")?;
                send!(plan.raw(), c"setVertexFunction:", vertex.raw() => Raw);
                send!(plan.raw(), c"setFragmentFunction:", part.raw() => Raw);
                let color: Raw = send!(send!(plan.raw(), c"colorAttachments"; Raw), c"objectAtIndexedSubscript:", 0 => usize; Raw);
                send!(color, c"setPixelFormat:", format => usize);
                if over {
                    // Färgerna är redan multiplicerade med täckningen: ett, och ett minus täckningen.
                    send!(color, c"setBlendingEnabled:", 1 => i8);
                    send!(color, c"setSourceRGBBlendFactor:", 1 => usize);
                    send!(color, c"setSourceAlphaBlendFactor:", 1 => usize);
                    send!(color, c"setDestinationRGBBlendFactor:", 5 => usize);
                    send!(color, c"setDestinationAlphaBlendFactor:", 5 => usize);
                }
                let mut error = null();
                let made = send!(self.device.raw(), c"newRenderPipelineStateWithDescriptor:error:", plan.raw() => Raw, &mut error => *mut Raw; Raw);
                Own::new(made).ok_or_else(|| format!("Metal kan inte sätta ihop ritprogrammet: {}", why(error)))
            };
            let all = [make("picture", false)?, make("writing", true)?, make("music", false)?];
            self.pipelines.push((format, all));
        }
        Ok(self.pipelines.len() - 1)
    }

    /// Bilden till texturer, om den inte redan är det.
    unsafe fn load(&mut self, picture: &Arc<Picture>) -> Result<(), String> {
        if self.slots[self.slot].picture.as_ref().is_some_and(|p| Arc::ptr_eq(p, picture)) {
            return Ok(());
        }
        self.slot = (self.slot + 1) % FLIGHT;
        let slot = &mut self.slots[self.slot];
        // SAFETY: som i `new`.
        unsafe {
            if let Some(work) = slot.work.take() {
                // Grafikkortet kan läsa texturerna än.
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

    /// Räknar ut hur bildens färger ska visas, när uppgifterna är nya.
    fn adapt(&mut self, format: &VideoFormat, wide: bool) -> Result<(), String> {
        let mapping = self.view.0.mapping;
        if !self.recipe.as_ref().is_some_and(|r| r.fits(format, wide, mapping)) {
            let recipe = Recipe::with(format, wide, mapping);
            if let Some(plan) = &recipe.plan {
                // En ny varje gång, för grafikkortet kan läsa den gamla än.
                self.curves = buffer(&self.device, &plan.curves())?;
            }
            self.recipe = Some(recipe);
        }
        Ok(())
    }

    /// Ritar texten i minnet och gör en textur av den, när den är ny. Ger rutan
    /// den täcker, räknat från bildens övre vänstra hörn.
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
            // SAFETY: rutan ligger inom ytan, och raderna är så långa som det sägs.
            unsafe {
                let made = new_texture(&self.device, RGBA8, w, h)?;
                fill(&made, w, h, data.cast(), canvas.width * 4);
                texture = Some(made);
            }
        }
        self.written = Some((cues.clone(), [width, height], area, texture));
        Ok(())
    }

    /// Allt ritande, men inte igångsatt än.
    unsafe fn encode(&mut self, target: &Target, wide: bool, picture: Option<&Arc<Picture>>, text: Option<&Arc<Vec<Cue>>>) -> Result<Own, String> {
        let pipeline = self.pipeline(target.format)?;
        // SAFETY: som i `new`. Allt som ritprogrammet läser lever tills `work` är
        // klar: köns arbete håller i texturer och buffertar, och platsen i resten.
        unsafe {
            if let Some(picture) = picture {
                self.load(picture)?;
                self.adapt(&picture.format, wide)?;
                // Oftast är den samma för många bilder i rad. Den gamla kan grafikkortet läsa än.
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
            let work = Own::shared(send!(self.queue.raw(), c"commandBuffer"; Raw)).ok_or("Metal tar inte emot mer")?;
            let pass: Raw = send!(class(c"MTLRenderPassDescriptor"), c"renderPassDescriptor"; Raw);
            let color: Raw = send!(send!(pass, c"colorAttachments"; Raw), c"objectAtIndexedSubscript:", 0 => usize; Raw);
            send!(color, c"setTexture:", target.texture.raw() => Raw);
            // Töm först, spara sedan.
            send!(color, c"setLoadAction:", 2 => usize);
            send!(color, c"setStoreAction:", 1 => usize);
            send!(color, c"setClearColor:", Clear(0.0, 0.0, 0.0, 1.0) => Clear);
            let draw: Raw = send!(work.raw(), c"renderCommandEncoderWithDescriptor:", pass => Raw; Raw);
            if draw.is_null() {
                return Err("Metal kan inte rita på ytan".into());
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
                // Fyra hörn i en remsa.
                send!(draw, c"drawPrimitives:vertexStart:vertexCount:", 4 => usize, 0 => usize, 4 => usize);
            };
            let (_, [program, over, music]) = &self.pipelines[pipeline];
            if picture.is_some() && area[2] > 0 && area[3] > 0 {
                let slot = &self.slots[self.slot];
                for n in 0..3 {
                    // Ligger färgerna ihop läses den tredje aldrig, men någon ska finnas.
                    let texture = slot.textures[n].as_ref().or(slot.textures[1].as_ref()).map_or(null(), Own::raw);
                    send!(draw, c"setFragmentTexture:atIndex:", texture => Raw, n => usize);
                }
                send!(draw, c"setFragmentBuffer:offset:atIndex:", self.curves.raw() => Raw, 0 => usize, 1 => usize);
                // Utan Dolby Vision läses den aldrig, men någon ska finnas.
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

/// Bildens ljusaste punkt i cd/m² när den är i HDR, annars inget. Fler värden än så här gör att
/// lagret ställs om i onödan.
pub(crate) fn brightest(picture: &Picture) -> Option<u32> {
    let colour = picture.format.colours();
    (colour.transfer != Transfer::Sdr).then(|| (light::peak(&colour) / 50.0).ceil() as u32 * 50)
}

/// Lagrets inställningar för HDR med så ljus ljusaste punkt, eller för vanlig bild.
///
/// # Safety
/// `device` är en levande MTLDevice, och `layer` ett levande CAMetalLayer.
unsafe fn dress(device: Raw, layer: Raw, look: Option<u32>) {
    let wide = look.is_some();
    // SAFETY: som i `Renderer::new`. Det som inte finns i alla system frågas efter först.
    unsafe {
        let can = |name: &CStr| send!(layer, c"respondsToSelector:", selector(name) => Raw; i8) != 0;
        send!(layer, c"setDevice:", device => Raw);
        send!(layer, c"setPixelFormat:", if wide { BGR10A2 } else { BGRA8 } => usize);
        // Vanlig bild märks som sRGB, så att den inte blir för mättad på en skärm med fler färger.
        if let Some(space) = Object::new(CGColorSpaceCreateWithName(if wide { kCGColorSpaceITUR_2100_PQ } else { kCGColorSpaceSRGB })) {
            send!(layer, c"setColorspace:", space.0 => Raw);
        }
        if can(c"setWantsExtendedDynamicRangeContent:") {
            send!(layer, c"setWantsExtendedDynamicRangeContent:", i8::from(wide) => i8);
        }
        let metadata = class(c"CAEDRMetadata");
        if can(c"setEDRMetadata:") && !metadata.is_null() {
            // Ett är 10 000 cd/m² i ett format mellan noll och ett, enligt Apple. Systemet sköter det
            // som skärmen inte orkar.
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
            // SAFETY: som i `new`.
            unsafe { send!(work.raw(), c"waitUntilCompleted") };
        }
        // SAFETY: cachen lever.
        unsafe { CVMetalTextureCacheFlush(self.cache.0, 0) };
    }
}

impl Slot {
    /// Kretsens egen yta, utan kopia.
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
            // SAFETY: bufferten och cachen lever, och CoreVideo håller i det som behövs.
            unsafe {
                let code = CVMetalTextureCacheCreateTextureFromImage(null(), cache.0, surface.buffer.raw(), null(), format, w, h, n, &mut out);
                let around = Object::new(out).filter(|_| code == 0).ok_or_else(|| format!("CoreVideo ger ingen textur ({code})"))?;
                self.textures[n] = Own::shared(CVMetalTextureGetTexture(around.0));
                self.around.push(around);
            }
        }
        let from = [at.0.saturating_sub(surface.from.0), at.1.saturating_sub(surface.from.1)];
        // Bitarna ligger högst upp i varje ord.
        let pack = if deep { 65535.0 / f32::from(1u16 << (16 - surface.shape.depth)) } else { 255.0 };
        self.layout = (true, from, [pack; 2]);
        Ok(())
    }

    /// Den synliga bilden ur datorns minne.
    unsafe fn upload(&mut self, device: &Own, picture: &Picture) -> Result<(), String> {
        self.around.clear();
        let mut pack = [255.0; 2];
        for n in 0..3 {
            let view = picture.plane(n);
            // Svartvitt har inga färgplan: en punkt räcker, och den räknas som noll.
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
                // SAFETY: som i `Renderer::new`.
                self.textures[n] = Some(unsafe { new_texture(device, format, w, h)? });
            }
            if let Some(texture) = &self.textures[n] {
                // SAFETY: planet rymmer sina rader, och ingen ritar med texturen nu.
                unsafe { fill(texture, w, h, data, if empty { 1 } else { view.stride * bytes }) };
            }
        }
        self.layout = (false, [0; 2], pack);
        Ok(())
    }

    /// Det ritprogrammet ska få veta, och var på ytan bilden hamnar.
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
            // Ändrade färger hamnar mellan stegen, även med åtta bitar.
            soft: [0.0, 0.0, 0.0, if tone.is_some() { recipe.step } else { recipe.dither }],
            after: [0.0, 1.0, (from[0] >> sx) as f32, (from[1] >> sy) as f32],
            how: [flag(!placing.smaller), flag(paired), flag(recipe.plan.is_some()), 0.0],
            // I rött, grönt och blått ligger bara grönt i första planet, men alla ska ändras lika.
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

/// Figuren som en textur, var den ligger och det ritprogrammet ska få veta.
fn play(device: &Own, figure: &Figure, target: &Target, wide: bool) -> Result<([i32; 4], Own, Values), String> {
    let area = figure.kind.area(target.width as i32, target.height as i32);
    let (format, bytes) = if figure.is_columns() { (RG8, 2) } else { (R8, 1) };
    let (w, h) = (figure.width, figure.height);
    if figure.data.len() < w * h * bytes {
        return Err("figuren är för kort".into());
    }
    // SAFETY: raderna ligger tätt, och alla finns. Texturen är ny varje gång, så ingen läser den.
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
/// `texture` är en MTLTexture.
unsafe fn target(texture: Own) -> Target {
    // SAFETY: enligt ovan.
    unsafe {
        let number = |raw| -> [usize; 3] { [send!(raw, c"pixelFormat"; usize), send!(raw, c"width"; usize), send!(raw, c"height"; usize)] };
        let [format, width, height] = number(texture.raw());
        Target { texture, format, width, height }
    }
}

fn buffer(device: &Own, data: &[[f32; 2]]) -> Result<Own, String> {
    // SAFETY: innehållet kopieras.
    let made = unsafe {
        Own::new(send!(device.raw(), c"newBufferWithBytes:length:options:", data.as_ptr().cast() => *const c_void, size_of_val(data) => usize, 0 => usize; Raw))
    };
    made.ok_or_else(|| "slut på minne på grafikkortet".into())
}

/// En textur som ritprogrammet kan läsa.
unsafe fn new_texture(device: &Own, format: usize, width: usize, height: usize) -> Result<Own, String> {
    // SAFETY: som i `Renderer::new`.
    unsafe {
        let plan: Raw = send!(
            class(c"MTLTextureDescriptor"), c"texture2DDescriptorWithPixelFormat:width:height:mipmapped:",
            format => usize, width => usize, height => usize, 0 => i8; Raw
        );
        Own::new(send!(device.raw(), c"newTextureWithDescriptor:", plan => Raw; Raw)).ok_or_else(|| "slut på minne på grafikkortet".into())
    }
}

/// # Safety
/// `data` rymmer `height` rader med `stride` byte mellan, och ingen ritar med texturen.
unsafe fn fill(texture: &Own, width: usize, height: usize, data: *const c_void, stride: usize) {
    // SAFETY: enligt ovan.
    unsafe {
        send!(
            texture.raw(), c"replaceRegion:mipmapLevel:withBytes:bytesPerRow:",
            Region::new(width, height) => Region, 0 => usize, data => *const c_void, stride => usize
        );
    }
}

/// En yta att rita på och läsa av, för stillbilder och prov.
pub struct Canvas {
    texture: Own,
    width: usize,
    height: usize,
}

impl Canvas {
    /// Åtta bitar per färg, eller tio med `deep`.
    pub fn new(renderer: &Renderer, width: usize, height: usize, deep: bool) -> Result<Self, String> {
        let _pool = Pool::new();
        // SAFETY: som i `Renderer::new`.
        unsafe {
            let format = if deep { BGR10A2 } else { BGRA8 };
            let plan: Raw = send!(
                class(c"MTLTextureDescriptor"), c"texture2DDescriptorWithPixelFormat:width:height:mipmapped:",
                format => usize, width => usize, height => usize, 0 => i8; Raw
            );
            // Delat minne, och går att rita i.
            send!(plan, c"setStorageMode:", 0 => usize);
            send!(plan, c"setUsage:", 5 => usize);
            let texture = Own::new(send!(renderer.device.raw(), c"newTextureWithDescriptor:", plan => Raw; Raw));
            Ok(Self { texture: texture.ok_or("slut på minne på grafikkortet")?, width, height })
        }
    }

    pub fn raw(&self) -> Raw {
        self.texture.raw()
    }

    /// Punkterna rad för rad, uppifrån, som de ligger i ytan: fyra byte var.
    pub fn read(&self) -> Vec<u32> {
        let mut out = vec![0u32; self.width * self.height];
        // SAFETY: `out` rymmer alla rader.
        unsafe {
            send!(
                self.texture.raw(), c"getBytes:bytesPerRow:fromRegion:mipmapLevel:",
                out.as_mut_ptr().cast() => *mut c_void, self.width * 4 => usize, Region::new(self.width, self.height) => Region, 0 => usize
            );
        }
        out
    }
}
