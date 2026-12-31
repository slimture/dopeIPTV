//! Draws the picture with OpenGL in someone else's window. Requires OpenGL 3.0 or
//! OpenGL ES 3.0. All calls must be made on the thread where the context is current.
use crate::draw::view::{Place, SHARPEST, Subject, View};
use crate::draw::{figure::{Figure, SHADER}, font::Fonts, subtitles::Subtitles};
use crate::text::Cue;
use crate::video::dolby::{self, Dolby};
use crate::video::light::{self, Grid, Placing, Recipe};
use crate::video::{Matrix, Picture, Pixels, Primaries, Samples, VideoFormat};
use std::collections::BTreeMap;
use std::ffi::{CStr, c_char, c_void};
use std::ptr::null;
use std::sync::Arc;
use std::sync::atomic::Ordering::Relaxed;
use std::time::{Duration, Instant};

mod buffer;
pub(crate) mod ease;
mod figure;
mod curves;
mod flat;
#[cfg(windows)]
pub(crate) mod onto;
mod outlet;
mod overlays;
#[cfg_attr(target_os = "macos", allow(dead_code))]
mod share;
#[cfg(target_os = "linux")]
mod dmabuf;
#[cfg(not(target_vendor = "apple"))]
#[doc(hidden)]
pub mod dx;
#[cfg(target_os = "macos")]
pub(crate) mod iosurface;
#[cfg(not(target_vendor = "apple"))]
mod hardware;
#[cfg(not(target_vendor = "apple"))]
mod ways;
#[doc(hidden)]
pub use buffer::BUFFERED;
use buffer::Buffers;
use flat::Flat;
use outlet::{Outlet, Way};
pub use overlays::{Overlay, Overlays};
use ease::{Ease, Watch};
#[cfg(target_os = "macos")]
use iosurface::Share;
#[cfg(all(target_vendor = "apple", not(target_os = "macos")))]
use share::Share;
#[cfg(not(target_vendor = "apple"))]
use ways::Share;

macro_rules! functions {
    ($($name:ident = $gl:literal ($($arg:ty),*) $(-> $out:ty)?;)*) => {
        struct Gl { $($name: unsafe extern "system" fn($($arg),*) $(-> $out)?,)* }

        impl Gl {
            fn load(get: &dyn Fn(&CStr) -> *const c_void) -> Result<Self, String> {
                Ok(Self { $($name: {
                    let pointer = get($gl);
                    if pointer.is_null() {
                        return Err(format!("OpenGL lacks {}", $gl.to_string_lossy()));
                    }
                    // SAFETY: OpenGL promises that the function with that name has this signature.
                    unsafe { std::mem::transmute::<*const c_void, unsafe extern "system" fn($($arg),*) $(-> $out)?>(pointer) }
                },)* })
            }
        }
    };
}

functions! {
    get_string = c"glGetString"(u32) -> *const c_char;
    enable = c"glEnable"(u32);
    disable = c"glDisable"(u32);
    blend_equation = c"glBlendEquation"(u32);
    blend = c"glBlendFuncSeparate"(u32, u32, u32, u32);
    viewport = c"glViewport"(i32, i32, i32, i32);
    clear_color = c"glClearColor"(f32, f32, f32, f32);
    clear = c"glClear"(u32);
    color_mask = c"glColorMask"(u8, u8, u8, u8);
    pixel_store = c"glPixelStorei"(u32, i32);
    get_integer = c"glGetIntegerv"(u32, *mut i32);
    active_texture = c"glActiveTexture"(u32);
    gen_textures = c"glGenTextures"(i32, *mut u32);
    delete_textures = c"glDeleteTextures"(i32, *const u32);
    bind_texture = c"glBindTexture"(u32, u32);
    tex_parameter = c"glTexParameteri"(u32, u32, i32);
    tex_image = c"glTexImage2D"(u32, i32, i32, i32, i32, i32, u32, u32, *const c_void);
    tex_sub_image = c"glTexSubImage2D"(u32, i32, i32, i32, i32, i32, u32, u32, *const c_void);
    generate_mipmap = c"glGenerateMipmap"(u32);
    bind_buffer = c"glBindBuffer"(u32, u32);
    bind_framebuffer = c"glBindFramebuffer"(u32, u32);
    gen_framebuffers = c"glGenFramebuffers"(i32, *mut u32);
    delete_framebuffers = c"glDeleteFramebuffers"(i32, *const u32);
    framebuffer_texture = c"glFramebufferTexture2D"(u32, u32, u32, u32, i32);
    blit_framebuffer = c"glBlitFramebuffer"(i32, i32, i32, i32, i32, i32, i32, i32, u32, u32);
    get_error = c"glGetError"() -> u32;
    gen_arrays = c"glGenVertexArrays"(i32, *mut u32);
    delete_arrays = c"glDeleteVertexArrays"(i32, *const u32);
    bind_array = c"glBindVertexArray"(u32);
    draw_arrays = c"glDrawArrays"(u32, i32, i32);
    create_shader = c"glCreateShader"(u32) -> u32;
    shader_source = c"glShaderSource"(u32, i32, *const *const c_char, *const i32);
    compile_shader = c"glCompileShader"(u32);
    get_shader = c"glGetShaderiv"(u32, u32, *mut i32);
    shader_log = c"glGetShaderInfoLog"(u32, i32, *mut i32, *mut c_char);
    delete_shader = c"glDeleteShader"(u32);
    create_program = c"glCreateProgram"() -> u32;
    attach_shader = c"glAttachShader"(u32, u32);
    link_program = c"glLinkProgram"(u32);
    get_program = c"glGetProgramiv"(u32, u32, *mut i32);
    use_program = c"glUseProgram"(u32);
    delete_program = c"glDeleteProgram"(u32);
    uniform_location = c"glGetUniformLocation"(u32, *const c_char) -> i32;
    uniform_int = c"glUniform1i"(i32, i32);
    uniform_float = c"glUniform1f"(i32, f32);
    uniform_vector = c"glUniform3f"(i32, f32, f32, f32);
    uniform_matrix = c"glUniformMatrix3fv"(i32, i32, u8, *const f32);
}

/// The chroma in black and white, which still counts as zero.
static EMPTY: [u8; 2] = [0; 2];

/// Positions in `Renderer::textures`.
const CURVES: usize = 3;
const TEXT: usize = 4;
const DOLBY: usize = 5;
const FLAT: usize = 6;

const TEXTURE: u32 = 0x0de1;
const FRAMEBUFFER: u32 = 0x8d40;
const READ: u32 = 0x8ca8;
const UNPACK: u32 = 0x88ec;
const NEAREST: i32 = 0x2600;
const BYTE: u32 = 0x1401;
const LINEAR: i32 = 0x2601;
const MIPMAPS: i32 = 0x2703;
const CLAMP: i32 = 0x812f;
/// Blending, depth, scissor, culling and stencil: none of them may interfere.
const DISTURBING: [u32; 5] = [0x0be2, 0x0b71, 0x0c11, 0x0b44, 0x0b90];

/// A quad over the whole surface, without any vertices in memory. `across` and `down` are
/// `Place::map` in src/draw/view.rs: from the position on the screen to the one in the picture.
const VERTEX: &str = "
out vec2 at;
uniform float turn;
uniform vec3 across;
uniform vec3 down;
void main() {
    vec2 corner = vec2(float(gl_VertexID & 1), float(gl_VertexID >> 1));
    gl_Position = vec4(corner * 2.0 - 1.0, 0.0, 1.0);
    vec3 here = vec3(corner.x, turn > 0.5 ? 1.0 - corner.y : corner.y, 1.0);
    at = vec2(dot(across, here), dot(down, here));
}";

/// Luma is enlarged with a smooth curve (Catmull-Rom), which gives sharper
/// edges than linear blending. More than eight bits are stored as two bytes in separate
/// channels: everything can handle that, but then each pixel must be fetched on its own.
const FRAGMENT: &str = "
in vec2 at;
out vec4 color;
uniform sampler2D plane0;
uniform sampler2D plane1;
uniform sampler2D plane2;
uniform sampler2D curves;
uniform sampler2D own;
uniform float dolby;
uniform mat3 linear;
uniform vec3 pack0;
uniform vec3 pack1;
uniform vec3 pack2;
uniform float larger;
uniform float deep;
uniform vec3 size0;
uniform vec3 size1;
uniform vec3 shift1;
uniform vec3 step0;
uniform vec3 step1;
uniform vec3 scale;
uniform vec3 black;
uniform mat3 matrix;
uniform float adapt;
uniform float scene;
uniform mat3 gamut;
uniform vec3 soft;
uniform float wide;
uniform float dither;
uniform float toned;
uniform mat3 tone;
uniform float offset;
uniform float power;
uniform float sharp;
uniform float every;
uniform float quick;

// What the sharpening adds to the luma. Zero when it is off.
float edge = 0.0;

float value(vec4 texel, vec3 pack) {
    return dot(texel.rg, pack.xy);
}

vec4 weights(float x) {
    float x2 = x * x;
    float x3 = x2 * x;
    return 0.5 * vec4(2.0 * x2 - x3 - x, 3.0 * x3 - 5.0 * x2 + 2.0, 4.0 * x2 - 3.0 * x3 + x, x3 - x2);
}

// The mean of everything that fits in a pixel on the screen.
float area(sampler2D plane, vec3 pack, vec2 place, vec2 width) {
    ivec2 last = textureSize(plane, 0) - 1;
    vec2 from = place - 0.5 * width;
    vec2 to = place + 0.5 * width;
    ivec2 first = ivec2(floor(from));
    ivec2 count = min(ivec2(ceil(to)) - first, 17);
    float sum = 0.0;
    float whole = 0.0;
    for (int y = 0; y < count.y; y++) {
        for (int x = 0; x < count.x; x++) {
            ivec2 p = first + ivec2(x, y);
            vec2 inside = max(min(to, vec2(p + 1)) - max(from, vec2(p)), 0.0);
            sum += inside.x * inside.y * value(texelFetch(plane, clamp(p, ivec2(0), last), 0), pack);
            whole += inside.x * inside.y;
        }
    }
    return sum / whole;
}

// The luma in a shrunk picture, that many pixels on the screen away.
float small(vec2 away) {
    vec2 place = at * size0.xy + away * step0.xy;
    return deep > 0.5 ? area(plane0, pack0, place, step0.xy) : value(texture(plane0, place / size0.xy), pack0);
}

// Linear blending of the four nearest pixels.
float four(sampler2D plane, vec3 pack, vec2 place) {
    ivec2 last = textureSize(plane, 0) - 1;
    place -= 0.5;
    ivec2 corner = ivec2(floor(place));
    vec2 part = place - floor(place);
    vec4 near = vec4(
        value(texelFetch(plane, clamp(corner, ivec2(0), last), 0), pack),
        value(texelFetch(plane, clamp(corner + ivec2(1, 0), ivec2(0), last), 0), pack),
        value(texelFetch(plane, clamp(corner + ivec2(0, 1), ivec2(0), last), 0), pack),
        value(texelFetch(plane, clamp(corner + ivec2(1, 1), ivec2(0), last), 0), pack));
    vec2 row = mix(near.xz, near.yw, part.x);
    return mix(row.x, row.y, part.y);
}

float light() {
    if (quick > 0.5) return deep > 0.5 ? four(plane0, pack0, at * size0.xy) : value(texture(plane0, at), pack0);
    if (larger < 0.5) {
        float own = small(vec2(0.0));
        if (sharp > 0.0) {
            vec4 near = vec4(small(vec2(-1.0, 0.0)), small(vec2(1.0, 0.0)), small(vec2(0.0, -1.0)), small(vec2(0.0, 1.0)));
            edge = sharper(own, around(own, near), sharp);
        }
        return own;
    }
    ivec2 size = textureSize(plane0, 0);
    vec2 place = at * vec2(size) - 0.5;
    ivec2 corner = ivec2(floor(place));
    vec2 part = place - floor(place);
    vec4 across = weights(part.x);
    vec4 down = weights(part.y);
    float sum = 0.0;
    for (int y = 0; y < 4; y++) {
        for (int x = 0; x < 4; x++) {
            ivec2 p = clamp(corner + ivec2(x - 1, y - 1), ivec2(0), size - 1);
            sum += value(texelFetch(plane0, p, 0), pack0) * across[x] * down[y];
        }
    }
    if (sharp > 0.0) {
        vec4 wide = smoother(part.x);
        vec4 tall = smoother(part.y);
        vec2 soft = vec2(0.0);
        for (int y = 0; y < 4; y++) {
            for (int x = 0; x < 4; x++) {
                float near = value(texelFetch(plane0, clamp(corner + ivec2(x - 1, y - 1), ivec2(0), size - 1), 0), pack0);
                soft += vec2(near, near * near) * wide[x] * tall[y];
            }
        }
        edge = sharper(sum, soft, sharp);
    }
    return sum;
}

// Blended here and not by the GPU, as GPUs round differently.
vec2 tint() {
    ivec2 size = textureSize(plane1, 0);
    vec2 place = at * size1.xy + shift1.xy;
    if (quick > 0.5 && deep > 0.5) return vec2(four(plane1, pack1, place), four(plane2, pack2, place));
    if (larger < 0.5 && deep > 0.5) return vec2(area(plane1, pack1, place, step1.xy), area(plane2, pack2, place, step1.xy));
    if (larger < 0.5 || quick > 0.5) {
        place /= vec2(size);
        return vec2(value(texture(plane1, place), pack1), value(texture(plane2, place), pack2));
    }
    place -= 0.5;
    ivec2 corner = ivec2(floor(place));
    vec2 part = place - floor(place);
    vec2 sum = vec2(0.0);
    for (int n = 0; n < 4; n++) {
        ivec2 step = ivec2(n & 1, n >> 1);
        ivec2 p = clamp(corner + step, ivec2(0), size - 1);
        vec2 share = mix(1.0 - part, part, vec2(step));
        sum += share.x * share.y * vec2(value(texelFetch(plane1, p, 0), pack1), value(texelFetch(plane2, p, 0), pack2));
    }
    return sum;
}

vec2 look(float x) {
    float place = clamp(x, 0.0, 1.0) * 1023.0;
    int n = min(int(place), 1022);
    return mix(texelFetch(curves, ivec2(n, 0), 0).rg, texelFetch(curves, ivec2(n + 1, 0), 0).rg, place - float(n));
}

float less(float light) {
    return look(sqrt(sqrt(light / REACH))).g;
}

// The same calculation as Plan::show in src/video/light.rs, where it is explained.
vec3 shown(vec3 signal) {
    vec3 light = vec3(look(signal.r).r, look(signal.g).r, look(signal.b).r);
    if (scene > 0.5) light *= SCENE_PEAK * pow(max(dot(light, vec3(0.2627, 0.6780, 0.0593)), 1e-9), SCENE);
    light = gamut * light;
    float top = max(max(light.r, light.g), light.b);
    if (top <= 0.0) return vec3(0.0);
    vec3 far = max(1.0 - light / top, 0.0);
    vec3 over = max(far - EDGE, 0.0);
    light = max(top * (1.0 - min(far, EDGE) - over / (1.0 + over / soft)), 0.0);
    light *= 0.5 * (less(top) + vec3(less(light.r), less(light.g), less(light.b)));
    return wide > 0.5 ? to_pq(light) : pow(min(light, 1.0), vec3(1.0 / 2.4));
}

// The way of one color to HDR in Dolby Vision, as Dolby::show in src/video/dolby.rs.
float bent(int row, vec3 signal, vec3 inside) {
    float place = clamp(signal[row], 0.0, 1.0) * 1024.0;
    int n = min(int(place), 1023);
    vec2 here = texelFetch(own, ivec2(n, row), 0).rg;
    if (here.g < 0.5) return mix(here.r, texelFetch(own, ivec2(min(n + 1, 1023), row), 0).r, place - float(n));
    float part[22];
    for (int i = 0; i < 11; i++) {
        vec2 pair = texelFetch(own, ivec2(int(here.g) - 1 + i, 3), 0).rg;
        part[2 * i] = pair.r;
        part[2 * i + 1] = pair.g;
    }
    float sum = part[0];
    vec3 one = inside;
    vec4 mixed = vec4(inside.x * inside.yz, inside.y * inside.z, inside.x * inside.y * inside.z);
    vec3 a = one;
    vec4 b = mixed;
    for (int i = 0; i < 3; i++) {
        int at = 7 * i + 1;
        sum += dot(a, vec3(part[at], part[at + 1], part[at + 2])) + dot(b, vec4(part[at + 3], part[at + 4], part[at + 5], part[at + 6]));
        a *= one;
        b *= mixed;
    }
    return clamp(sum, 0.0, 1.0);
}

// Profile 5 becomes like an ordinary HDR10 picture in red, green and blue.
vec3 plain(vec3 signal) {
    vec2 first = texelFetch(own, ivec2(1021, 3), 0).rg;
    vec2 second = texelFetch(own, ivec2(1022, 3), 0).rg;
    vec2 third = texelFetch(own, ivec2(1023, 3), 0).rg;
    vec3 inside = clamp(signal, vec3(first.r, second.r, third.r), vec3(first.g, second.g, third.g));
    vec3 eye = matrix * (vec3(bent(0, signal, inside), bent(1, signal, inside), bent(2, signal, inside)) - black);
    return to_pq(linear * from_pq(eye));
}

// An even pattern of 8 by 8 pixels, in fractions of a step.
float pattern() {
    ivec2 p = ivec2(gl_FragCoord.xy);
    int a = p.x ^ p.y;
    int n = (a & 1) << 5 | (p.y & 1) << 4 | (a & 2) << 2 | (p.y & 2) << 1 | (a & 4) >> 1 | (p.y & 4) >> 2;
    return (float(n) + 0.5) / 64.0 - 0.5;
}

void main() {
    vec3 yuv = vec3(light(), tint());
    yuv += edge * vec3(1.0, every, every);
    vec3 full = dolby > 0.5 ? plain(yuv * scale) : matrix * (yuv * scale - black);
    if (adapt > 0.5) full = shown(full);
    // The viewer's own choices, `Tone` in src/draw/view.rs.
    if (toned > 0.5) full = pow(clamp(tone * clamp(full, 0.0, 1.0) + offset, 0.0, 1.0), vec3(power));
    color = vec4(clamp(full + pattern() * dither, 0.0, 1.0), 1.0);
}";

/// PQ (BT.2100), for a screen that accepts HDR and for Dolby Vision.
pub(crate) const TO_PQ: &str = "
vec3 to_pq(vec3 light) {
    vec3 y = pow(clamp(light * 0.0203, 0.0, 1.0), vec3(0.1593017578125));
    return pow((0.8359375 + 18.8515625 * y) / (1.0 + 18.6875 * y), vec3(78.84375));
}
vec3 from_pq(vec3 value) {
    vec3 v = pow(clamp(value, 0.0, 1.0), vec3(1.0 / 78.84375));
    return pow(max(v - 0.8359375, 0.0) / (18.8515625 - 18.6875 * v), vec3(1.0 / 0.1593017578125)) / 0.0203;
}
";

/// Subtitles and the program's own pictures are already drawn in the right size.
const OVERLAY: &str = "
in vec2 at;
out vec4 color;
uniform sampler2D plane0;
uniform float wide;
uniform float swapped;
uniform mat3 gamut;
void main() {
    color = texture(plane0, at);
    if (swapped > 0.5) color = color.bgra;
    if (wide > 0.5 && color.a > 0.0) color.rgb = to_pq(gamut * pow(color.rgb / color.a, vec3(2.4))) * color.a;
}";

/// The picture is already finished, pixel for pixel. So short that Mesa has a fast path of its own for
/// it.
const FINISHED: &str = "
in vec2 at;
out vec4 color;
uniform sampler2D plane0;
void main() {
    color = texture(plane0, at);
}";

/// The sharpening, for both OpenGL and Metal.
pub(crate) const SHARPEN: &str = "
// A smooth curve through the same four neighbors (cubic B-spline).
vec4 smoother(float x) {
    float y = 1.0 - x;
    return vec4(y * y * y, 4.0 - 6.0 * x * x + 3.0 * x * x * x, 4.0 - 6.0 * y * y + 3.0 * y * y * y, x * x * x) / 6.0;
}

// The difference from a softer picture, times the sharpness. `soft` is the mean around
// it, and of the squares. At most a fraction of the spread there, so that edges get no ring.
float sharper(float own, vec2 soft, float sharp) {
    float most = SHARP_ROOM * sqrt(max(soft.y - soft.x * soft.x, 0.0));
    return clamp(sharp * (own - soft.x), -most, most);
}

// The mean, and of the squares, in a shrunk picture: the pixel and the four nearest.
vec2 around(float own, vec4 near) {
    return vec2(2.0 * own + dot(near, vec4(1.0)), 2.0 * own * own + dot(near, near)) / 6.0;
}
";

/// How much the sharpening may change a pixel, in fractions of the spread (standard deviation) around
/// it.
pub const SHARP_ROOM: f64 = 0.5;

/// Words in the renderer's name when the CPU does the drawing, not a GPU.
const SOFTWARE: [&str; 7] =
    ["llvmpipe", "softpipe", "swiftshader", "software rasterizer", "software renderer", "gdi generic", "microsoft basic render"];

/// Choices in the shader that the CPU gets resolved instead of testing them for
/// every pixel, with a shader of its own for each choice. Zero is what is turned off.
const CHOICES: [&str; 8] = ["quick", "larger", "deep", "dolby", "adapt", "toned", "sharp", "dither"];

/// How many such shaders are kept.
const MOST_READY: usize = 8;

/// The textures that the picture is fetched from. The color calculation does not care where they
/// come from: a surface on the GPU can be put here instead of `textures`.
#[derive(Clone, Copy)]
struct Source {
    format: VideoFormat,
    textures: [u32; 3],
    /// What a texture gives in red and green, times this, is the value of the picture
    /// (0 to 1023 for ten bits). This way both chroma components can be in the same texture.
    pack: [[f32; 2]; 3],
    /// The picture came directly from the GPU.
    direct: bool,
    /// The textures are the GPU's own and have no mipmaps.
    bare: bool,
}

impl Source {
    /// Luma in one texture and both chroma components in another. `whole` is the value
    /// of a pixel that is full.
    fn direct(format: VideoFormat, [luma, chroma]: [u32; 2], whole: f32, bare: bool) -> Self {
        Self { format, textures: [luma, chroma, chroma], pack: [[whole, 0.0], [whole, 0.0], [0.0, whole]], direct: true, bare }
    }
}

pub struct Renderer {
    gl: Gl,
    program: u32,
    /// The CPU does the drawing. Then it has to be fast: linear blending, and only what is needed.
    software: bool,
    /// A weak GPU gets it just as simple, when that turns out to be needed.
    ease: Ease,
    watch: Option<Watch>,
    /// The picture that the CPU has finished itself, and how the one in the texture was made.
    flat: Flat,
    flat_shown: Option<(Arc<Picture>, Place, View, bool)>,
    /// The size of the texture and its orientation, the way from there to the surface, and the buffer it is
    /// copied from.
    flat_kept: Option<([i32; 2], Way)>,
    outlet: Outlet,
    from: u32,
    finished: u32,
    /// The shaders for both, by which of `CHOICES` are on.
    ready: Vec<(u32, u32)>,
    /// Lays the subtitles on top.
    overlay: u32,
    array: u32,
    /// The three planes of the picture, the curves for HDR, the subtitles, Dolby Vision, and the finished
    /// picture.
    textures: [u32; 7],
    /// The conversion that is in the last one.
    dolby: Option<Arc<Dolby>>,
    /// The picture being drawn, wherever it came from.
    source: Source,
    /// How its colors are converted for the screen.
    recipe: Option<Recipe>,
    /// The surface accepts HDR: PQ in BT.2020.
    wide: bool,
    /// The viewer's choice of position and colors, and the file's rotation in quarter turns clockwise.
    view: (View, u8),
    /// Receives pictures from the GPU, if OpenGL can.
    share: Option<Share>,
    /// The same for Direct3D 11 in Windows.
    #[cfg(not(target_vendor = "apple"))]
    dx: Option<dx::Share>,
    /// Where the planes of the picture go to the GPU that way.
    buffers: Option<Buffers>,
    /// The picture that is in the textures.
    loaded: Option<Arc<Picture>>,
    /// The three planes of the picture when it comes through memory, and the format they are made for.
    planes: ([u32; 3], Option<VideoFormat>),
    /// Created when the first subtitle arrives. An error if fonts are missing.
    painter: Option<Result<Subtitles, String>>,
    /// The text that is in the texture, for which picture size, and where.
    written: Option<(Arc<Vec<Cue>>, [i32; 2], [i32; 4])>,
    /// The program's own pictures, and those that are on the GPU.
    overlays: Arc<Overlays>,
    on_card: BTreeMap<i32, overlays::Loaded>,
    overlay_uploads: usize,
    /// The beginning of the shaders in this context.
    head: &'static str,
    /// The music as a figure, and the shader and texture for it, when they are needed.
    figure: Option<Arc<Figure>>,
    figures: u32,
    figure_texture: u32,
    /// The time it took to hand the latest picture to the GPU, until someone asks.
    upload_time: Duration,
}

impl Renderer {
    /// `get` returns the address of a function in OpenGL.
    ///
    /// # Safety
    /// A context must be current on the thread, and `get` must return the right addresses.
    /// The same context must be current in all other calls, and when this is dropped.
    pub unsafe fn new(get: &dyn Fn(&CStr) -> *const c_void) -> Result<Self, String> {
        let gl = Gl::load(get)?;
        // SAFETY: as stated above.
        unsafe {
            let version = (gl.get_string)(0x1f02);
            if version.is_null() {
                return Err("OpenGL is not running in this thread".into());
            }
            let version = CStr::from_ptr(version).to_string_lossy();
            let name = (gl.get_string)(0x1f01);
            let name = if name.is_null() { String::new() } else { CStr::from_ptr(name).to_string_lossy().to_lowercase() };
            let head = if version.contains("OpenGL ES") {
                "#version 300 es\nprecision highp float;\nprecision highp int;\nprecision highp sampler2D;\n"
            } else if number(&version) >= (3, 2) {
                "#version 150\n"
            } else {
                "#version 130\n"
            };
            let mut this = Self {
                gl, program: 0, software: SOFTWARE.iter().any(|word| name.contains(word)), ease: Ease::default(), watch: None, flat: Flat::default(), flat_shown: None, flat_kept: None, outlet: Outlet::new(head.contains(" es")), from: 0, finished: 0, ready: Vec::new(), overlay: 0, array: 0, textures: [0; 7], dolby: None, source: Source { format: VideoFormat::default(), textures: [0; 3], pack: [[0.0; 2]; 3], direct: false, bare: false }, share: None, #[cfg(not(target_vendor = "apple"))] dx: None, buffers: None, recipe: None, wide: false, view: (View::default(), 0), loaded: None, planes: ([0; 3], None), painter: None, written: None,
                overlays: Arc::default(), on_card: BTreeMap::new(), overlay_uploads: 0,
                head, figure: None, figures: 0, figure_texture: 0, upload_time: Duration::ZERO,
            };
            this.program = this.build(head, FRAGMENT)?;
            this.overlay = this.build(head, OVERLAY)?;
            this.finished = this.build(head, FINISHED)?;
            (this.gl.gen_arrays)(1, &mut this.array);
            (this.gl.gen_framebuffers)(1, &mut this.from);
            (this.gl.gen_textures)(7, this.textures.as_mut_ptr());
            this.share = Share::new(get);
            #[cfg(not(target_vendor = "apple"))]
            {
                this.dx = dx::Share::new(get);
            }
            this.buffers = Buffers::new(get);
            let es = head.contains(" es");
            this.watch = Watch::new(get, es, if es { share::has(get, c"GL_EXT_disjoint_timer_query") } else { number(&version) >= (3, 3) || share::has(get, c"GL_ARB_timer_query") });
            Ok(this)
        }
    }

    unsafe fn build(&self, head: &str, fragment: &str) -> Result<u32, String> {
        // SAFETY: the context is current.
        unsafe {
            let program = (self.gl.create_program)();
            let constants = format!(
                "#define REACH {:?}\n#define SCENE {:?}\n#define SCENE_PEAK {:?}\n#define EDGE {:?}\n#define SHARP_ROOM {:?}\n{TO_PQ}{SHARPEN}{SHADER}",
                light::REACH, light::SCENE, light::SCENE_PEAK, light::EDGE, SHARP_ROOM,
            );
            let parts = [(0x8b31, VERTEX), (0x8b30, fragment)];
            let mut result = parts.iter().try_for_each(|(kind, text)| self.compile(program, *kind, &format!("{head}{constants}{text}")));
            (self.gl.link_program)(program);
            let mut linked = 0;
            (self.gl.get_program)(program, 0x8b82, &mut linked);
            if linked == 0 && result.is_ok() {
                result = Err("OpenGL can't link the drawing program".into());
            }
            if result.is_err() {
                (self.gl.delete_program)(program);
            }
            result.map(|()| program)
        }
    }

    /// The shader for these choices, in the order of `CHOICES`. GPUs that keep up have one for all.
    unsafe fn chosen(&mut self, on: [bool; 8]) -> u32 {
        if !self.software && !self.ease.is_simple() {
            return self.program;
        }
        let key = on.iter().enumerate().fold(0, |key, (n, &on)| key | u32::from(on) << n);
        if let Some(found) = self.ready.iter().find(|r| r.0 == key) {
            return found.1;
        }
        let mut text = FRAGMENT.to_string();
        for (name, on) in CHOICES.into_iter().zip(on) {
            // The sharpening and the pattern have a strength, which must be passed along when they are on.
            if !on || !matches!(name, "sharp" | "dither") {
                let fixed = format!("const float {name} = {:?};", f32::from(u8::from(on)));
                text = text.replace(&format!("uniform float {name};"), &fixed);
            }
        }
        // SAFETY: the context is current.
        unsafe {
            // If it fails, the ordinary one will do.
            let made = self.build(self.head, &text).unwrap_or(self.program);
            if self.ready.len() >= MOST_READY {
                self.forget(1);
            }
            self.ready.push((key, made));
            made
        }
    }

    /// Drops the `count` oldest.
    unsafe fn forget(&mut self, count: usize) {
        for (_, program) in self.ready.drain(..count.min(self.ready.len())) {
            if program != self.program {
                // SAFETY: the context is current.
                unsafe { (self.gl.delete_program)(program) };
            }
        }
    }

    /// Adds a part to the program.
    unsafe fn compile(&self, program: u32, kind: u32, text: &str) -> Result<(), String> {
        let gl = &self.gl;
        // SAFETY: the context is current, and the text is valid during the call.
        unsafe {
            let shader = (gl.create_shader)(kind);
            (gl.shader_source)(shader, 1, &text.as_ptr().cast(), &(text.len() as i32));
            (gl.compile_shader)(shader);
            let mut done = 0;
            (gl.get_shader)(shader, 0x8b81, &mut done);
            let mut log = [0u8; 500];
            if done == 0 {
                (gl.shader_log)(shader, log.len() as i32 - 1, std::ptr::null_mut(), log.as_mut_ptr().cast());
            }
            (gl.attach_shader)(program, shader);
            (gl.delete_shader)(shader); // Lives on as long as the program does.
            if done == 0 {
                let log = CStr::from_bytes_until_nul(&log).unwrap_or_default().to_string_lossy();
                return Err(format!("OpenGL rejects the drawing program: {log}"));
            }
        }
        Ok(())
    }

    fn upload(&mut self, picture: &Arc<Picture>) {
        if self.loaded.as_ref().is_some_and(|l| Arc::ptr_eq(l, picture)) {
            return;
        }
        let begun = Instant::now();
        self.upload_new(picture);
        self.upload_time = begun.elapsed();
    }

    /// The picture that comes next, right after the previous one was shown. Only what may have to wait for
    /// the GPU is fetched now: in Windows.
    pub fn prepare(&mut self, _picture: &Arc<Picture>) {
        #[cfg(not(target_vendor = "apple"))]
        if let Some(dx) = &mut self.dx {
            // SAFETY: the context is current.
            unsafe { dx.prepare(_picture) };
        }
    }

    /// How long it took to hand the picture to the GPU, if that was done since the last time this was
    /// asked.
    pub fn take_upload_time(&mut self) -> Duration {
        std::mem::take(&mut self.upload_time)
    }

    fn upload_new(&mut self, picture: &Arc<Picture>) {
        let format = picture.format;
        let last = self.loaded.replace(picture.clone());
        if let Some(share) = &mut self.share {
            // SAFETY: the context is current.
            let direct = unsafe {
                if let Some(last) = last {
                    share.leave(last);
                }
                share.sweep();
                share.textures(picture)
            };
            if let Some(textures) = direct {
                self.source = Source::direct(format, textures, share.whole(format.depth.0), !share.plain());
                return;
            }
        }
        #[cfg(not(target_vendor = "apple"))]
        // SAFETY: the context is current.
        if let Some(textures) = self.dx.as_mut().and_then(|dx| unsafe { dx.textures(picture) }) {
            // Ten bits are at the top of sixteen.
            let whole = if format.depth.0 > 8 { 65535.0 / f32::from(1u16 << (16 - format.depth.0)) } else { 255.0 };
            self.source = Source::direct(format, textures, whole, false);
            return;
        }
        let gl = &self.gl;
        let kept = self.planes.1.is_some_and(|old| (0..3).all(|n| old.plane(n) == format.plane(n)) && old.sampling == format.sampling && old.depth == format.depth);
        if !kept {
            // New textures, not the old ones in a new size: if the previous picture was shrunk, its
            // mipmaps are still there, and then a Mac rearranges every new picture with the CPU.
            // SAFETY: the context is current, and zero may be deleted.
            unsafe {
                (gl.delete_textures)(3, self.planes.0.as_ptr());
                (gl.gen_textures)(3, self.planes.0.as_mut_ptr());
            }
        }
        let textures = self.planes.0;
        let buffers = self.buffers.as_ref().filter(|_| BUFFERED.load(Relaxed) && !self.software);
        // SAFETY: each plane holds its rows, and UNPACK_ROW_LENGTH says how far apart they are.
        unsafe {
            (gl.bind_buffer)(UNPACK, 0);
            for (what, value) in [(0x0cf5, 1), (0x0cf3, 0), (0x0cf4, 0)] {
                (gl.pixel_store)(what, value);
            }
            for n in 0..3 {
                let view = picture.plane(n);
                (gl.bind_texture)(TEXTURE, textures[n]);
                (gl.pixel_store)(0x0cf2, view.stride as i32);
                // Black and white has no chroma planes: one pixel is enough, and it counts as zero.
                let empty = view.width == 0 || view.height == 0;
                let (w, h) = if empty { (1, 1) } else { (view.width as i32, view.height as i32) };
                let buffers = buffers.filter(|_| !empty);
                let used = (view.stride * view.height.saturating_sub(1)) + view.width;
                let data: *const c_void = match view.samples {
                    _ if empty => EMPTY.as_ptr().cast(),
                    Samples::U8(samples) if buffers.is_some_and(|b| b.fill(n, &samples[..used])) => null(),
                    Samples::U16(samples) if buffers.is_some_and(|b| b.fill(n, &samples[..used])) => null(),
                    Samples::U8(samples) => samples.as_ptr().cast(),
                    Samples::U16(samples) => samples.as_ptr().cast(),
                };
                let (inside, outside) = if matches!(view.samples, Samples::U8(_)) { (0x8229, 0x1903) } else { (0x822b, 0x8227) };
                if kept {
                    (gl.tex_sub_image)(TEXTURE, 0, 0, 0, w, h, outside, BYTE, data);
                } else {
                    (gl.tex_image)(TEXTURE, 0, inside, w, h, 0, outside, BYTE, data);
                    for (what, value) in [(0x2800, LINEAR), (0x2801, LINEAR), (0x2802, CLAMP), (0x2803, CLAMP)] {
                        (gl.tex_parameter)(TEXTURE, what, value);
                    }
                }
                (gl.bind_buffer)(UNPACK, 0);
            }
            (gl.pixel_store)(0x0cf2, 0);
            (gl.pixel_store)(0x0cf5, 4);
        }
        self.source = Source { format, textures, pack: [[255.0, 65280.0]; 3], direct: false, bare: false };
        self.planes.1 = Some(format);
    }

    /// Releases the picture from the GPU, if the one drawn last was such a picture.
    fn release(&mut self) {
        #[cfg(not(target_vendor = "apple"))]
        if let Some(dx) = &mut self.dx {
            self.loaded.take_if(|picture| matches!(&picture.pixels, Pixels::Card { owner, .. } if dx::takes(&**owner)));
            dx.forget();
            // SAFETY: the context is current.
            unsafe { dx.sweep() };
        }
        let Some(share) = &mut self.share else { return };
        // SAFETY: the context is current.
        unsafe {
            if let Some(picture) = self.loaded.take_if(|picture| matches!(picture.pixels, Pixels::Card { .. })) {
                share.leave(picture);
            }
            share.settle();
        }
    }

    /// Draws from the GPU when possible, or always through the computer's memory. Says
    /// whether it is possible. For those who measure.
    pub fn set_direct(&mut self, on: bool) -> bool {
        self.release();
        #[cfg(not(target_vendor = "apple"))]
        if let Some(dx) = &mut self.dx {
            dx.enable(on);
        }
        if let Some(share) = &mut self.share {
            share.enable(on);
        }
        #[cfg(not(target_vendor = "apple"))]
        return self.share.is_some() || self.dx.is_some();
        #[cfg(target_vendor = "apple")]
        self.share.is_some()
    }

    /// The CPU does the drawing, so it has to be fast.
    pub fn software(&self) -> bool {
        self.software
    }

    /// This many pictures were not drawn in time since the last call, with this many seconds between the
    /// pictures.
    pub fn missed(&mut self, count: u64, apart: f64) {
        if !self.software && self.watch.is_some() {
            self.ease.missed(count, apart, Instant::now());
        }
    }

    /// The GPU cannot keep up with the careful drawing, so the drawing is simpler.
    pub fn eased(&self) -> bool {
        self.ease.is_simple()
    }

    /// Draws as on a GPU even if it is the CPU that does it, or
    /// the reverse. For those who test.
    pub fn set_software(&mut self, on: bool) {
        self.software = on;
    }

    /// The one drawn last came directly from the GPU.
    pub fn direct(&self) -> bool {
        self.source.direct
    }

    /// Says that the surface accepts HDR, as PQ in BT.2020. Then PQ is passed on as
    /// it is, and everything else is converted to it.
    pub fn set_hdr(&mut self, wide: bool) {
        self.wide = wide;
    }

    /// What `set_hdr` was told last.
    pub(crate) fn hdr(&self) -> bool {
        self.wide
    }

    /// The viewer's colors, shape, zoom, crop and rotation, from the next `draw`.
    /// `own` is the file's rotation in quarter turns clockwise.
    pub fn set_view(&mut self, view: View, own: u8) {
        self.view = (view, own);
    }

    /// Computes how the colors of the picture are to be shown, when the information is new.
    fn adapt(&mut self, format: &VideoFormat) {
        let mapping = self.view.0.mapping;
        if self.recipe.as_ref().is_some_and(|r| r.fits(format, self.wide, mapping)) {
            return;
        }
        let recipe = Recipe::with(format, self.wide, mapping);
        if let Some(plan) = &recipe.plan {
            self.table(CURVES, &plan.curves(), 1024);
        }
        self.recipe = Some(recipe);
    }

    /// Puts rows of pairs of floats in a texture.
    fn table(&self, texture: usize, pairs: &[[f32; 2]], width: usize) {
        let gl = &self.gl;
        // SAFETY: the table holds the rows.
        unsafe {
            (gl.bind_buffer)(UNPACK, 0);
            (gl.bind_texture)(TEXTURE, self.textures[texture]);
            for (what, value) in [(0x0cf5, 4), (0x0cf2, 0), (0x0cf3, 0), (0x0cf4, 0)] {
                (gl.pixel_store)(what, value);
            }
            (gl.tex_image)(TEXTURE, 0, 0x8230, width as i32, (pairs.len() / width) as i32, 0, 0x8227, 0x1406, pairs.as_ptr().cast());
            for (what, value) in [(0x2800, NEAREST), (0x2801, NEAREST), (0x2802, CLAMP), (0x2803, CLAMP)] {
                (gl.tex_parameter)(TEXTURE, what, value);
            }
        }
    }

    /// Why subtitles cannot be shown.
    pub fn text_error(&self) -> Option<&str> {
        self.painter.as_ref()?.as_ref().err().map(String::as_str)
    }

    /// Draws the text in memory and sends it to the GPU, when it is new.
    /// Returns the box it covers, counted from the top left corner of the picture.
    fn write(&mut self, cues: &Arc<Vec<Cue>>, width: i32, height: i32) -> Option<[i32; 4]> {
        if let Some((old, size, area)) = &self.written
            && Arc::ptr_eq(old, cues)
            && *size == [width, height]
        {
            return Some(*area);
        }
        let painter = self.painter.get_or_insert_with(|| Fonts::system().map(Subtitles::new)).as_mut().ok()?;
        painter.draw(&cues.iter().collect::<Vec<_>>(), width as usize, height as usize);
        let canvas = &painter.canvas;
        let area = canvas.painted.map_or([0; 4], |[l, t, r, b]| [l, t, r - l, b - t].map(|v| v as i32));
        let gl = &self.gl;
        if area[2] > 0 {
            // SAFETY: the box lies within the surface, and UNPACK_ROW_LENGTH says how long a row is.
            unsafe {
                (gl.bind_buffer)(UNPACK, 0);
                (gl.bind_texture)(TEXTURE, self.textures[TEXT]);
                for (what, value) in [(0x0cf5, 4), (0x0cf3, 0), (0x0cf4, 0), (0x0cf2, canvas.width as i32)] {
                    (gl.pixel_store)(what, value);
                }
                let first = (area[1] as usize * canvas.width + area[0] as usize) * 4;
                let data = canvas.pixels[first..].as_ptr().cast();
                (gl.tex_image)(TEXTURE, 0, 0x8058, area[2], area[3], 0, 0x1908, BYTE, data);
                for (what, value) in [(0x2800, 0x2600), (0x2801, 0x2600), (0x2802, CLAMP), (0x2803, CLAMP)] {
                    (gl.tex_parameter)(TEXTURE, what, value);
                }
                (gl.pixel_store)(0x0cf2, 0);
            }
        }
        self.written = Some((cues.clone(), [width, height], area));
        Some(area)
    }

    /// Lays the text over the picture, which is at `x`, `y`, `w` and `h`.
    unsafe fn overlay(&mut self, cues: &Arc<Vec<Cue>>, [x, y, w, h]: [i32; 4], turned: bool) {
        // SAFETY: the context is current.
        unsafe {
            (self.gl.active_texture)(0x84c0);
            let Some([left, top, width, height]) = self.write(cues, w, h).filter(|a| a[2] > 0) else { return };
            let down = if turned { h - top - height } else { top };
            self.lay(self.textures[TEXT], [x + left, y + down, width, height], turned, false);
        }
    }

    /// Lays a texture over what is already drawn. `swapped` when blue comes first.
    unsafe fn lay(&self, texture: u32, [x, y, width, height]: [i32; 4], turned: bool, swapped: bool) {
        let gl = &self.gl;
        // SAFETY: the context is current.
        unsafe {
            (gl.viewport)(x, y, width, height);
            (gl.bind_texture)(TEXTURE, texture);
            (gl.use_program)(self.overlay);
            (gl.uniform_int)((gl.uniform_location)(self.overlay, c"plane0".as_ptr()), 0);
            (gl.uniform_float)((gl.uniform_location)(self.overlay, c"turn".as_ptr()), if turned { 1.0 } else { 0.0 });
            (gl.uniform_vector)((gl.uniform_location)(self.overlay, c"across".as_ptr()), 1.0, 0.0, 0.0);
            (gl.uniform_vector)((gl.uniform_location)(self.overlay, c"down".as_ptr()), 0.0, 1.0, 0.0);
            (gl.uniform_float)((gl.uniform_location)(self.overlay, c"wide".as_ptr()), if self.wide { 1.0 } else { 0.0 });
            (gl.uniform_float)((gl.uniform_location)(self.overlay, c"swapped".as_ptr()), if swapped { 1.0 } else { 0.0 });
            let gamut = columns(light::between(Primaries::Bt709, Primaries::Bt2020));
            (gl.uniform_matrix)((gl.uniform_location)(self.overlay, c"gamut".as_ptr()), 1, 0, gamut.as_ptr());
            // The colors are already multiplied by the coverage.
            (gl.enable)(0x0be2);
            (gl.blend_equation)(0x8006);
            (gl.blend)(1, 0x0303, 1, 0x0303);
            (gl.draw_arrays)(5, 0, 4);
            (gl.disable)(0x0be2);
        }
    }

    /// Draws the picture in the middle of a surface of `width` by `height`, with black around it. `turned`
    /// when the first row should be at the top of the window, as in Qt. Without a picture it is black.
    /// Afterwards no program, no texture and no buffer is bound, and blending, depth and scissor are turned
    /// off. `text` is laid over the picture in the resolution of the screen, and on top whatever is from
    /// `set_overlays`.
    pub fn draw(
        &mut self, picture: Option<&Arc<Picture>>, text: Option<&Arc<Vec<Cue>>>, framebuffer: u32, width: i32, height: i32, turned: bool,
    ) {
        // SAFETY: the context is current, as promised in `new`.
        unsafe {
            let gl = &self.gl;
            (gl.active_texture)(0x84c0);
            (gl.bind_framebuffer)(FRAMEBUFFER, framebuffer);
            for state in DISTURBING {
                (gl.disable)(state);
            }
            (gl.color_mask)(1, 1, 1, 1);
            (gl.viewport)(0, 0, width, height);
            (gl.clear_color)(0.0, 0.0, 0.0, 1.0);
            // Without a GPU it has a cost, so there it waits until it is clear that it is needed.
            if picture.is_none() || !self.software {
                (gl.clear)(0x4000);
            }
            if picture.is_none() {
                self.release(); // So that the GPU gets its resources back when nothing is playing.
                self.flat_shown = None;
            }
            if width <= 0 || height <= 0 {
                return;
            }
            if let Some(picture) = picture {
                self.paint(picture, text, framebuffer, width, height, turned);
            } else if let Some(figure) = self.figure.clone() {
                self.paint_figure(&figure, width, height, turned);
            }
            self.cover(height, turned);
            let gl = &self.gl;
            (gl.bind_array)(0);
            (gl.use_program)(0);
            for n in (0..5).rev() {
                (gl.active_texture)(0x84c0 + n);
                (gl.bind_texture)(TEXTURE, 0);
            }
            (gl.viewport)(0, 0, width, height);
        }
    }

    /// Without a GPU: finishes the picture here and lets OpenGL put it out. Returns where it
    /// ended up, or `None` when OpenGL has to do the calculation itself.
    unsafe fn finish(&mut self, picture: &Arc<Picture>, framebuffer: u32, width: i32, height: i32, turned: bool) -> Option<[i32; 4]> {
        let (view, own) = &self.view;
        let recipe = self.recipe.as_ref()?;
        if !self.software || self.wide || view.sharpness > 0.0 || matches!(picture.pixels, Pixels::Card { .. }) {
            return None;
        }
        let format = &picture.format;
        let place = view.place(Subject { size: (format.width, format.height), aspect: format.aspect, turn: *own }, width, height);
        let [x, top, w, h] = place.area;
        if w <= 0 || h <= 0 {
            return None;
        }
        let area = [x, if turned { height - top - h } else { top }, w, h];
        let tone = view.tone(recipe.weights[0], recipe.weights[1]);
        let same = |(old, at, seen, up): &(Arc<Picture>, Place, View, bool)| Arc::ptr_eq(old, picture) && *at == place && seen == view && *up == turned;
        let gl = &self.gl;
        // SAFETY: the context is current, and each question has one answer.
        let ask = || unsafe {
            let mut answer = [0; 2];
            (gl.get_integer)(0x8b9b, &mut answer[0]);
            (gl.get_integer)(0x8b9a, &mut answer[1]);
            // Before 4.1 OpenGL may not know the question.
            while (gl.get_error)() != 0 {}
            (answer[0] as u32, answer[1] as u32)
        };
        let way = self.outlet.next(framebuffer, [width, height], ask);
        let untested = self.outlet.untested();
        let kept = self.flat_kept == Some(([w, h], way));
        // SAFETY: the context is current, and `pixels` holds the surface.
        unsafe {
            if !kept || !self.flat_shown.as_ref().is_some_and(same) {
                let texture = self.textures[FLAT];
                let mut put = |first: usize, pixels: &[[u8; 4]]| {
                    if first == 0 {
                        if untested {
                            while (gl.get_error)() != 0 {} // Someone else's.
                        }
                        (gl.bind_buffer)(UNPACK, 0);
                        (gl.bind_texture)(TEXTURE, texture);
                        for (what, value) in [(0x0cf5, 4), (0x0cf2, 0), (0x0cf3, 0), (0x0cf4, 0)] {
                            (gl.pixel_store)(what, value);
                        }
                    }
                    if kept {
                        let rows = pixels.len() / w as usize;
                        (gl.tex_sub_image)(TEXTURE, 0, 0, first as i32, w, rows as i32, way.order, BYTE, pixels.as_ptr().cast());
                    } else {
                        (gl.tex_image)(TEXTURE, 0, way.inside, w, h, 0, way.order, BYTE, pixels.as_ptr().cast());
                    }
                };
                self.flat.paint(picture, recipe, tone, &place, &Placing::new(format, &place), turned, way.blue_first(), kept, &mut put)?;
                if !kept {
                    for (what, value) in [(0x2800, NEAREST), (0x2801, NEAREST), (0x2802, CLAMP), (0x2803, CLAMP)] {
                        (gl.tex_parameter)(TEXTURE, what, value);
                    }
                    self.flat_kept = Some(([w, h], way));
                }
                self.flat_shown = Some((picture.clone(), place, *view, turned));
                // The picture from the old way should not stay in memory.
                self.release();
                self.loaded = None;
            }
            let gl = &self.gl;
            if area != [0, 0, width, height] {
                (gl.clear)(0x4000);
            }
            if way.copy {
                (gl.bind_framebuffer)(READ, self.from);
                (gl.framebuffer_texture)(READ, 0x8ce0, TEXTURE, self.textures[FLAT], 0);
                (gl.blit_framebuffer)(0, 0, w, h, area[0], area[1], area[0] + w, area[1] + h, 0x4000, NEAREST as u32);
                (gl.bind_framebuffer)(READ, framebuffer);
            } else {
                (gl.viewport)(area[0], area[1], w, h);
                (gl.bind_texture)(TEXTURE, self.textures[FLAT]);
                let place = |name: &CStr| (gl.uniform_location)(self.finished, name.as_ptr());
                (gl.use_program)(self.finished);
                (gl.uniform_int)(place(c"plane0"), 0);
                (gl.uniform_float)(place(c"turn"), 0.0);
                (gl.uniform_vector)(place(c"across"), 1.0, 0.0, 0.0);
                (gl.uniform_vector)(place(c"down"), 0.0, 1.0, 0.0);
                (gl.bind_array)(self.array);
                (gl.draw_arrays)(5, 0, 4);
            }
            if untested {
                // If it did not work at all, the same picture is drawn instead.
                let good = (gl.get_error)() == 0;
                self.outlet.went(good);
                if !good {
                    return self.finish(picture, framebuffer, width, height, turned);
                }
            }
        }
        // The subtitles are drawn on top, also after a copy.
        // SAFETY: as above.
        unsafe { (self.gl.bind_array)(self.array) };
        Some(area)
    }

    /// Draws the picture with text, on a surface that is already black.
    unsafe fn paint(&mut self, picture: &Arc<Picture>, text: Option<&Arc<Vec<Cue>>>, framebuffer: u32, width: i32, height: i32, turned: bool) {
        // SAFETY: the context is current.
        unsafe {
            self.adapt(&picture.format);
            if let Some(area) = self.finish(picture, framebuffer, width, height, turned) {
                if let Some(text) = text {
                    self.overlay(text, area, turned);
                }
                return;
            }
            if self.software {
                (self.gl.clear)(0x4000);
            }
            self.upload(picture);
            // Usually the conversion is the same for many pictures in a row.
            if let Some(own) = picture.dolby.as_ref().filter(|own| self.dolby.as_ref().is_none_or(|old| !Arc::ptr_eq(old, own))) {
                self.table(DOLBY, &own.table(), dolby::TABLE.0);
                self.dolby = Some(own.clone());
            }
            let Source { format, textures: [t0, t1, t2], pack, bare, .. } = self.source;
            let Some(recipe) = &self.recipe else { return };
            let (view, own) = &self.view;
            let subject = Subject { size: (format.width, format.height), aspect: format.aspect, turn: *own };
            let place = view.place(subject, width, height);
            let tone = view.tone(recipe.weights[0], recipe.weights[1]);
            let placing = Placing::new(&format, &place);
            // The position is counted from the top, and OpenGL counts from the bottom.
            let [x, top, w, h] = place.area;
            let y = if turned { height - top - h } else { top };
            (self.gl.viewport)(x, y, w, h);
            let map = place.map;
            let (smaller, deep) = (placing.smaller, bare || format.depth.0 > 8 || format.depth.1 > 8);
            let sharp = view.sharpness.clamp(0.0, SHARPEST);
            // Changed colors end up between the steps, even with eight bits.
            let dither = if tone.is_some() { recipe.step } else { recipe.dither };
            let adapt = recipe.plan.is_some();
            // Whoever has chosen sharpness should get it.
            let quick = !smaller && sharp == 0.0;
            let kind = [deep, picture.dolby.is_some(), adapt, tone.is_some(), sharp > 0.0].iter().fold(0, |kind, &on| kind << 1 | u32::from(on));
            self.ease.simple(([format.width, format.height], [w, h], kind), Instant::now());
            // If there is no time, the base picture in profile 7 and 8 is shown. It is also correct.
            let slow = self.software || self.ease.is_simple();
            let bent = picture.dolby.as_ref().filter(|own| !own.over || !slow);
            let program = self.chosen([quick, !smaller, deep, bent.is_some(), adapt, tone.is_some(), sharp > 0.0, dither != 0.0]);
            let gl = &self.gl;
            let Some(recipe) = &self.recipe else { return };
            (gl.use_program)(program);
            for (n, name) in [c"plane0", c"plane1", c"plane2", c"curves", c"own"].into_iter().enumerate() {
                let texture = [t0, t1, t2, self.textures[CURVES], self.textures[DOLBY]][n];
                (gl.active_texture)(0x84c0 + n as u32);
                (gl.bind_texture)(TEXTURE, texture);
                if n < CURVES {
                    // Without mipmaps a picture that is shrunk a lot flickers.
                    // With more bits the shader computes the mean itself.
                    let between = smaller && !deep;
                    (gl.tex_parameter)(TEXTURE, 0x2801, if between { MIPMAPS } else { LINEAR });
                    if between {
                        (gl.generate_mipmap)(TEXTURE);
                    }
                }
                (gl.uniform_int)((gl.uniform_location)(program, name.as_ptr()), n as i32);
            }
            let place = |name: &CStr| (gl.uniform_location)(program, name.as_ptr());
            let float = |name: &CStr, value: f32| (gl.uniform_float)(place(name), value);
            let flag = |name: &CStr, value: bool| float(name, f32::from(u8::from(value)));
            let vector = |name: &CStr, [a, b, c]: [f32; 3]| (gl.uniform_vector)(place(name), a, b, c);
            flag(c"larger", !smaller);
            flag(c"deep", deep);
            flag(c"turn", turned);
            let pair = |name: &CStr, [a, b]: [f32; 2]| vector(name, [a, b, 0.0]);
            [c"pack0", c"pack1", c"pack2"].into_iter().zip(pack).for_each(|(name, pack)| pair(name, pack));
            pair(c"size0", placing.size0);
            pair(c"size1", placing.size1);
            pair(c"shift1", placing.shift1);
            pair(c"step0", placing.step0);
            pair(c"step1", placing.step1);
            let (mut scale, mut black, mut matrix) = (recipe.scale, recipe.black, recipe.matrix);
            flag(c"dolby", bent.is_some());
            if let Some(own) = bent {
                (scale, black, matrix) = ([1.0 / f32::from(1u16 << format.depth.0); 3], own.offset.map(|v| v as f32), own.matrix);
                (gl.uniform_matrix)(place(c"linear"), 1, 0, columns(own.linear).as_ptr());
            }
            vector(c"scale", scale);
            vector(c"black", black);
            (gl.uniform_matrix)(place(c"matrix"), 1, 0, columns(matrix).as_ptr());
            vector(c"across", [map[0], map[1], map[2]]);
            vector(c"down", [map[3], map[4], map[5]]);
            float(c"sharp", sharp);
            // In red, green and blue only green is in the first plane, but all should be changed equally.
            flag(c"every", format.colours().matrix == Matrix::Rgb);
            flag(c"toned", tone.is_some());
            if let Some(tone) = &tone {
                (gl.uniform_matrix)(place(c"tone"), 1, 0, tone.matrix.as_ptr());
                float(c"offset", tone.offset);
                float(c"power", tone.power);
            }
            float(c"dither", dither);
            flag(c"adapt", adapt);
            flag(c"wide", self.wide);
            if let Some(plan) = &recipe.plan {
                flag(c"scene", plan.scene);
                vector(c"soft", plan.soft.map(|v| v as f32));
                (gl.uniform_matrix)(place(c"gamut"), 1, 0, columns(plan.gamut).as_ptr());
            }
            (gl.bind_array)(self.array);
            if let Some(watch) = self.watch.as_mut().filter(|_| !self.software) {
                watch.done(|time| self.ease.took(time));
                watch.begin();
                (gl.draw_arrays)(5, 0, 4);
                watch.end();
            } else {
                (gl.draw_arrays)(5, 0, 4);
            }
            if let Some(text) = text {
                self.overlay(text, [x, y, w, h], turned);
            }
        }
    }
}

impl Drop for Renderer {
    fn drop(&mut self) {
        // SAFETY: as promised in `new`. Zero may be deleted.
        unsafe {
            self.release();
            if let Some(share) = &mut self.share {
                share.end();
            }
            #[cfg(not(target_vendor = "apple"))]
            if let Some(dx) = &mut self.dx {
                dx.end();
            }
            if let Some(buffers) = &self.buffers {
                buffers.end();
            }
            self.on_card.values().for_each(|old| (self.gl.delete_textures)(1, &old.texture));
            (self.gl.delete_textures)(7, self.textures.as_ptr());
            (self.gl.delete_textures)(3, self.planes.0.as_ptr());
            (self.gl.delete_arrays)(1, &self.array);
            (self.gl.delete_framebuffers)(1, &self.from);
            self.forget(usize::MAX);
            if let Some(watch) = &self.watch {
                watch.close();
            }
            (self.gl.delete_program)(self.program);
            (self.gl.delete_program)(self.overlay);
            (self.gl.delete_program)(self.finished);
            (self.gl.delete_program)(self.figures);
            (self.gl.delete_textures)(1, &self.figure_texture);
        }
    }
}

/// The first numbers in "4.6 (Core Profile) Mesa".
fn number(version: &str) -> (u32, u32) {
    let mut parts = version.split(|c: char| !c.is_ascii_digit()).map(|p| p.parse().unwrap_or(0));
    (parts.next().unwrap_or(0), parts.next().unwrap_or(0))
}

/// As OpenGL wants it, column by column.
fn columns(grid: Grid) -> [f32; 9] {
    std::array::from_fn(|n| grid[n % 3][n / 3] as f32)
}
