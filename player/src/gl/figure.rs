//! Draws the figures of the music, from `draw::figure`, on a surface that is already black.
use super::{CLAMP, LINEAR, NEAREST, Renderer, TEXTURE, UNPACK, BYTE, columns};
use crate::draw::figure::Figure;
use crate::video::{Primaries, light};
use std::ffi::CStr;
use std::sync::Arc;

pub(super) const FRAGMENT: &str = "
in vec2 at;
out vec4 color;
uniform sampler2D plane0;
uniform vec3 accent;
// Kind, number of columns and how tall a pixel on the screen is.
uniform vec3 shape;
uniform float wide;
uniform mat3 gamut;

float level(int column, int row) {
    return dot(texelFetch(plane0, ivec2(clamp(column, 0, int(shape.y) - 1), row), 0).rg, vec2(255.0, 65280.0)) / 65535.0;
}

void main() {
    if (shape.x > 1.5) {
        color.rgb = figure_dot(accent, texture(plane0, at).r);
    } else {
        float place = at.x * shape.y;
        if (shape.x < 0.5) {
            color.rgb = figure_column(accent, at, shape, level(int(place), 0), level(int(place), 1));
        } else {
            float before = floor(place - 0.5);
            float part = place - 0.5 - before;
            float low = mix(level(int(before), 0), level(int(before) + 1, 0), part) - shape.z * 0.75;
            float high = mix(level(int(before), 1), level(int(before) + 1, 1), part) + shape.z * 0.75;
            color.rgb = figure_column(accent, at, shape, low, high);
        }
    }
    color.a = 1.0;
    if (wide > 0.5) color.rgb = to_pq(gamut * pow(color.rgb, vec3(2.4)));
}";

impl Renderer {
    /// Drawn from the next `draw`, but only where there is no picture.
    pub fn set_figure(&mut self, figure: Option<Arc<Figure>>) {
        self.figure = figure;
    }

    pub(super) unsafe fn paint_figure(&mut self, figure: &Figure, width: i32, height: i32, turned: bool) {
        // SAFETY: the context is current, and the texture holds what is in the figure.
        unsafe {
            if self.figures == 0 {
                // Not made until someone wants it. If it fails, it is black.
                let Ok(program) = self.build(self.head, FRAGMENT) else { return };
                self.figures = program;
                (self.gl.gen_textures)(1, &mut self.figure_texture);
            }
            let (gl, program) = (&self.gl, self.figures);
            (gl.bind_buffer)(UNPACK, 0);
            (gl.bind_texture)(TEXTURE, self.figure_texture);
            for (what, value) in [(0x0cf5, 1), (0x0cf2, 0), (0x0cf3, 0), (0x0cf4, 0)] {
                (gl.pixel_store)(what, value);
            }
            let (inside, outside) = if figure.is_columns() { (0x822b, 0x8227) } else { (0x8229, 0x1903) };
            (gl.tex_image)(TEXTURE, 0, inside, figure.width as i32, figure.height as i32, 0, outside, BYTE, figure.data.as_ptr().cast());
            let filter = if figure.is_columns() { NEAREST } else { LINEAR };
            for (what, value) in [(0x2800, filter), (0x2801, filter), (0x2802, CLAMP), (0x2803, CLAMP)] {
                (gl.tex_parameter)(TEXTURE, what, value);
            }
            (gl.pixel_store)(0x0cf5, 4);
            let [x, y, w, h] = figure.kind.area(width, height);
            (gl.viewport)(x, y, w, h);
            (gl.use_program)(program);
            let place = |name: &CStr| (gl.uniform_location)(program, name.as_ptr());
            let [r, g, b, _] = figure.color.map(|c| f32::from(c) / 255.0);
            let [sort, count, pixel] = figure.shape(h);
            (gl.uniform_int)(place(c"plane0"), 0);
            (gl.uniform_vector)(place(c"accent"), r, g, b);
            (gl.uniform_vector)(place(c"shape"), sort, count, pixel);
            (gl.uniform_vector)(place(c"across"), 1.0, 0.0, 0.0);
            (gl.uniform_vector)(place(c"down"), 0.0, 1.0, 0.0);
            (gl.uniform_float)(place(c"turn"), if turned { 1.0 } else { 0.0 });
            (gl.uniform_float)(place(c"wide"), if self.wide { 1.0 } else { 0.0 });
            let gamut = columns(light::between(Primaries::Bt709, Primaries::Bt2020));
            (gl.uniform_matrix)(place(c"gamut"), 1, 0, gamut.as_ptr());
            (gl.bind_array)(self.array);
            (gl.draw_arrays)(5, 0, 4);
        }
    }
}
