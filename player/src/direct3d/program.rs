//! The drawing program for Direct3D 11, in HLSL. The same calculation as in src/metal.rs and src/gl.rs.
use crate::draw::figure::SHADER;
use crate::gl::{SHARPEN, SHARP_ROOM, TO_PQ};
use crate::video::light;

/// `Values` in src/draw/values.rs. Some of the names there mean something else in HLSL.
const PROGRAM: &str = "
cbuffer Values : register(b0) {
    float4 across, down, size, shift, steps, last, packed, scale, black;
    float4 colors[3];
    float4 gamut[3];
    float4 soft;
    float4 tone[3];
    float4 after, how, what;
    float4 eye[3];
};

struct Corner {
    float4 place : SV_Position;
    float2 at : TEXCOORD0;
};

Corner corners(uint id : SV_VertexID) {
    float2 corner = float2(float(id & 1), float(id >> 1));
    float3 here = float3(corner, 1.0);
    Corner made;
    made.place = float4(corner.x * 2.0 - 1.0, 1.0 - corner.y * 2.0, 0.0, 1.0);
    made.at = float2(dot(across.xyz, here), dot(down.xyz, here));
    return made;
}

Texture2D<float4> plane0 : register(t0);
Texture2D<float4> plane1 : register(t1);
Texture2D<float4> plane2 : register(t2);
Buffer<float2> curves : register(t3);
Buffer<float2> bends : register(t4);
SamplerState smooth : register(s0);

float3 through(float4 a, float4 b, float4 c, float3 value) {
    return float3(dot(a.xyz, value), dot(b.xyz, value), dot(c.xyz, value));
}

float luma(int2 p) {
    return plane0.Load(int3(clamp(p, int2(0, 0), int2(last.xy)) + int2(shift.zw), 0)).r;
}

float2 chroma(int2 p) {
    int3 at = int3(clamp(p, int2(0, 0), int2(last.zw)) + int2(after.zw), 0);
    [branch] if (how.y > 0.5) return plane1.Load(at).rg;
    return float2(plane1.Load(at).r, plane2.Load(at).r);
}

float4 weights(float x) {
    float x2 = x * x;
    float x3 = x2 * x;
    return 0.5 * float4(2.0 * x2 - x3 - x, 3.0 * x3 - 5.0 * x2 + 2.0, 4.0 * x2 - 3.0 * x3 + x, x3 - x2);
}

// The mean of everything that fits in a pixel on the screen.
float area_luma(float2 place, float2 width) {
    float2 from = place - 0.5 * width;
    float2 to = place + 0.5 * width;
    int2 first = int2(floor(from));
    int2 count = min(int2(ceil(to)) - first, int2(17, 17));
    float sum = 0.0;
    float whole = 0.0;
    [loop] for (int y = 0; y < count.y; y++) {
        [loop] for (int x = 0; x < count.x; x++) {
            int2 p = first + int2(x, y);
            float2 inside = max(min(to, float2(p) + 1.0) - max(from, float2(p)), 0.0);
            sum += inside.x * inside.y * luma(p);
            whole += inside.x * inside.y;
        }
    }
    return sum / whole;
}

float2 area_chroma(float2 place, float2 width) {
    float2 from = place - 0.5 * width;
    float2 to = place + 0.5 * width;
    int2 first = int2(floor(from));
    int2 count = min(int2(ceil(to)) - first, int2(17, 17));
    float2 sum = float2(0.0, 0.0);
    float whole = 0.0;
    [loop] for (int y = 0; y < count.y; y++) {
        [loop] for (int x = 0; x < count.x; x++) {
            int2 p = first + int2(x, y);
            float2 inside = max(min(to, float2(p) + 1.0) - max(from, float2(p)), 0.0);
            sum += inside.x * inside.y * chroma(p);
            whole += inside.x * inside.y;
        }
    }
    return sum / whole;
}

float cubic(float2 place) {
    place -= 0.5;
    int2 corner = int2(floor(place));
    float2 part = place - floor(place);
    float4 wide = weights(part.x);
    float4 tall = weights(part.y);
    float4 row;
    row.x = dot(wide, float4(luma(corner + int2(-1, -1)), luma(corner + int2(0, -1)), luma(corner + int2(1, -1)), luma(corner + int2(2, -1))));
    row.y = dot(wide, float4(luma(corner + int2(-1, 0)), luma(corner), luma(corner + int2(1, 0)), luma(corner + int2(2, 0))));
    row.z = dot(wide, float4(luma(corner + int2(-1, 1)), luma(corner + int2(0, 1)), luma(corner + int2(1, 1)), luma(corner + int2(2, 1))));
    row.w = dot(wide, float4(luma(corner + int2(-1, 2)), luma(corner + int2(0, 2)), luma(corner + int2(1, 2)), luma(corner + int2(2, 2))));
    return dot(tall, row);
}

float straight_luma(float2 place) {
    place -= 0.5;
    int2 corner = int2(floor(place));
    float2 part = place - floor(place);
    float above = lerp(luma(corner), luma(corner + int2(1, 0)), part.x);
    float below = lerp(luma(corner + int2(0, 1)), luma(corner + int2(1, 1)), part.x);
    return lerp(above, below, part.y);
}

float2 straight(float2 place) {
    place -= 0.5;
    int2 corner = int2(floor(place));
    float2 part = place - floor(place);
    float2 above = lerp(chroma(corner), chroma(corner + int2(1, 0)), part.x);
    float2 below = lerp(chroma(corner + int2(0, 1)), chroma(corner + int2(1, 1)), part.x);
    return lerp(above, below, part.y);
}

float2 look(float x) {
    float place = clamp(x, 0.0, 1.0) * 1023.0;
    int n = min(int(place), 1022);
    return lerp(curves.Load(n), curves.Load(n + 1), place - float(n));
}

float less(float light) {
    return look(sqrt(sqrt(max(light, 0.0) / REACH))).g;
}

// What the sharpening adds to the luma. `own` is the luma without it.
float edge(float2 place, float own, float sharp) {
    [branch] if (how.x < 0.5) {
        float2 width = steps.xy;
        float4 near = float4(area_luma(place - float2(width.x, 0.0), width), area_luma(place + float2(width.x, 0.0), width),
                             area_luma(place - float2(0.0, width.y), width), area_luma(place + float2(0.0, width.y), width));
        return sharper(own, around(own, near), sharp);
    }
    place -= 0.5;
    int2 corner = int2(floor(place));
    float2 part = place - floor(place);
    float4 wide = smoother(part.x);
    float4 tall = smoother(part.y);
    float2 soft = float2(0.0, 0.0);
    [unroll] for (int n = 0; n < 4; n++) {
        float4 near = float4(luma(corner + int2(-1, n - 1)), luma(corner + int2(0, n - 1)), luma(corner + int2(1, n - 1)), luma(corner + int2(2, n - 1)));
        float share = n == 0 ? tall.x : n == 1 ? tall.y : n == 2 ? tall.z : tall.w;
        soft += float2(dot(near, wide), dot(near * near, wide)) * share;
    }
    return sharper(own, soft, sharp);
}

// The same calculation as Plan::show in src/video/light.rs, where it is explained.
float3 shown(float3 value) {
    float3 light = float3(look(value.r).r, look(value.g).r, look(value.b).r);
    if (how.w > 0.5) light *= SCENE_PEAK * pow(max(dot(light, float3(0.2627, 0.6780, 0.0593)), 1e-9), SCENE);
    light = through(gamut[0], gamut[1], gamut[2], light);
    float top = max(max(light.r, light.g), light.b);
    if (top <= 0.0) return float3(0.0, 0.0, 0.0);
    float3 far = max(1.0 - light / top, 0.0);
    float3 over = max(far - EDGE, 0.0);
    light = max(top * (1.0 - min(far, EDGE) - over / (1.0 + over / soft.xyz)), 0.0);
    light *= 0.5 * (less(top) + float3(less(light.r), less(light.g), less(light.b)));
    if (what.x > 0.5) return to_pq(light);
    return pow(max(min(light, 1.0), 0.0), 1.0 / 2.4);
}

// The way of one color to HDR in Dolby Vision, as Dolby::show in src/video/dolby.rs.
float bent(int row, float value, float3 inside) {
    float place = clamp(value, 0.0, 1.0) * 1024.0;
    int n = min(int(place), 1023);
    float2 here = bends.Load(row * 1024 + n);
    [branch] if (here.g < 0.5) return lerp(here.r, bends.Load(row * 1024 + min(n + 1, 1023)).r, place - float(n));
    int from = 3 * 1024 + int(here.g) - 1;
    float2 p0 = bends.Load(from), p1 = bends.Load(from + 1), p2 = bends.Load(from + 2), p3 = bends.Load(from + 3);
    float2 p4 = bends.Load(from + 4), p5 = bends.Load(from + 5), p6 = bends.Load(from + 6), p7 = bends.Load(from + 7);
    float2 p8 = bends.Load(from + 8), p9 = bends.Load(from + 9), p10 = bends.Load(from + 10);
    float4 mixed = float4(inside.x * inside.yz, inside.y * inside.z, inside.x * inside.y * inside.z);
    float sum = p0.x + dot(inside, float3(p0.y, p1)) + dot(mixed, float4(p2, p3));
    sum += dot(inside * inside, float3(p4, p5.x)) + dot(mixed * mixed, float4(p5.y, p6, p7.x));
    sum += dot(inside * inside * inside, float3(p7.y, p8)) + dot(mixed * mixed * mixed, float4(p9, p10));
    return clamp(sum, 0.0, 1.0);
}

// Profile 5 becomes like an ordinary HDR10 picture in red, green and blue.
float3 plain(float3 value) {
    float2 a = bends.Load(4 * 1024 - 3), b = bends.Load(4 * 1024 - 2), c = bends.Load(4 * 1024 - 1);
    float3 inside = clamp(value, float3(a.r, b.r, c.r), float3(a.g, b.g, c.g));
    float3 cones = float3(bent(0, value.x, inside), bent(1, value.y, inside), bent(2, value.z, inside)) - black.xyz;
    return to_pq(through(eye[0], eye[1], eye[2], from_pq(through(colors[0], colors[1], colors[2], cones))));
}

// An even pattern of 8 by 8 pixels, in fractions of a step.
float pattern(float2 place) {
    int2 p = int2(place);
    int a = p.x ^ p.y;
    int n = ((a & 1) << 5) | ((p.y & 1) << 4) | ((a & 2) << 2) | ((p.y & 2) << 1) | ((a & 4) >> 1) | ((p.y & 4) >> 2);
    return (float(n) + 0.5) / 64.0 - 0.5;
}

float4 picture(Corner corner) : SV_Target {
    float2 place0 = corner.at * size.xy;
    float2 place1 = corner.at * size.zw + shift.xy;
    float own, more = 0.0;
    float2 uv;
    [branch] if (how.x < 0.5) {
        own = area_luma(place0, steps.xy);
        uv = area_chroma(place1, steps.zw);
    } else {
        uv = straight(place1);
        [branch] if (scale.w > 0.5) own = luma(int2(floor(place0)));
        else {
            [branch] if (packed.w > 0.5) own = straight_luma(place0);
            else own = cubic(place0);
        }
    }
    [branch] if (what.z > 0.0) more = edge(place0, own, what.z);
    float3 yuv = float3(own * packed.x, uv * packed.y) + more * packed.x * float3(1.0, what.w, what.w);
    float3 full;
    [branch] if (packed.z > 0.5) full = plain(yuv * scale.xyz);
    else full = through(colors[0], colors[1], colors[2], yuv * scale.xyz - black.xyz);
    [branch] if (how.z > 0.5) full = shown(full);
    // The viewer's own choices, `Tone` in src/draw/view.rs.
    [branch] if (what.y > 0.5) full = pow(clamp(through(tone[0], tone[1], tone[2], clamp(full, 0.0, 1.0)) + after.x, 0.0, 1.0), after.y);
    return float4(clamp(full + pattern(corner.place.xy) * soft.w, 0.0, 1.0), 1.0);
}

// Subtitles and the program's own pictures are already drawn in the right size.
float4 writing(Corner corner) : SV_Target {
    int2 p = min(int2(corner.at * size.xy), int2(size.xy) - 1);
    float4 color = plane0.Load(int3(p, 0));
    [branch] if (what.x > 0.5 && color.a > 0.0)
        color.rgb = to_pq(through(gamut[0], gamut[1], gamut[2], pow(max(color.rgb / color.a, 0.0), 2.4))) * color.a;
    return color;
}

float rim(int column, int row) {
    return dot(plane0.Load(int3(clamp(column, 0, int(size.y) - 1), row, 0)).rg, float2(255.0, 65280.0)) / 65535.0;
}

// As src/gl/figure.rs. `scale` is the color and `size` is from Figure::shape.
float4 music(Corner corner) : SV_Target {
    float3 accent = scale.xyz;
    float3 shape = size.xyz;
    float3 color;
    [branch] if (shape.x > 1.5) {
        color = figure_dot(accent, plane0.SampleLevel(smooth, corner.at, 0.0).r);
    } else {
        float place = corner.at.x * shape.y;
        float low, high;
        [branch] if (shape.x < 0.5) {
            low = rim(int(place), 0);
            high = rim(int(place), 1);
        } else {
            float before = floor(place - 0.5);
            float part = place - 0.5 - before;
            low = lerp(rim(int(before), 0), rim(int(before) + 1, 0), part) - shape.z * 0.75;
            high = lerp(rim(int(before), 1), rim(int(before) + 1, 1), part) + shape.z * 0.75;
        }
        color = figure_column(accent, corner.at, shape, low, high);
    }
    if (what.x > 0.5) color = to_pq(through(gamut[0], gamut[1], gamut[2], pow(max(color, 0.0), 2.4)));
    return float4(color, 1.0);
}
";

/// What is shared with OpenGL is written in its language. There `vec3(1.0)` is a vector with the same
/// number everywhere, which HLSL wants as a conversion.
fn translated(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    let mut rest = text;
    while let Some(at) = rest.find("vec") {
        let (before, from) = rest.split_at(at);
        out.push_str(before);
        let count = &from[3..4];
        out.push_str("float");
        out.push_str(count);
        rest = &from[4..];
        let mut depth = 0;
        let inside = rest.strip_prefix('(').and_then(|inside| {
            let end = inside.find(|c: char| {
                depth += i32::from(c == '(') - i32::from(c == ')');
                depth < 0
            })?;
            Some(&inside[..end])
        });
        if inside.is_some_and(|inside| inside.parse::<f64>().is_ok() || inside.starts_with("1.0 / ")) {
            // `float3` has been written already.
            out.truncate(out.len() - 6);
            out.push_str(&format!("(float{count})"));
        }
    }
    out.push_str(rest);
    out
}

pub(super) fn whole() -> String {
    format!(
        "#define REACH {:?}\n#define SCENE {:?}\n#define SCENE_PEAK {:?}\n#define EDGE {:?}\n#define SHARP_ROOM {:?}\n#define mix lerp\n#define fract frac\n{}{PROGRAM}",
        light::REACH, light::SCENE, light::SCENE_PEAK, light::EDGE, SHARP_ROOM, translated(&format!("{TO_PQ}{SHARPEN}{SHADER}")),
    )
}

#[cfg(test)]
mod tests {
    /// Can be written out, to try it with other compilers: `DOPE_HLSL` is the file.
    #[test]
    fn programmet_ar_helt_oversatt() {
        let whole = super::whole();
        assert!(!whole.contains("vec") && whole.contains("(float3)(1.0)") && whole.contains("float3 y = pow("), "{whole}");
        if let Some(file) = std::env::var_os("DOPE_HLSL") {
            std::fs::write(file, &whole).unwrap();
        }
        for (entry, target) in [(c"corners", c"vs_4_0"), (c"picture", c"ps_4_0"), (c"writing", c"ps_4_0"), (c"music", c"ps_4_0")] {
            let start = std::time::Instant::now();
            let made = crate::video::d3d11::compile(&whole, entry, target).err();
            println!("{entry:?}: {:.1} ms {}", start.elapsed().as_secs_f64() * 1e3, made.unwrap_or_default());
        }
    }
}
