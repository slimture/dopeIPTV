//! Ytan som gränssnittet ritas på, och som läggs ovanpå bilden.
use super::bidi;
use super::font::{Face, Fonts, Glyph};
use super::fonts::{Part, Piece};
use super::shape::Shape;

/// Röd, grön, blå och täckning.
pub type Color = [u8; 4];

#[derive(Debug, Clone, Copy, Default, PartialEq)]
pub struct Rect {
    pub x: f32,
    pub y: f32,
    pub w: f32,
    pub h: f32,
}

impl Rect {
    pub fn new(x: f32, y: f32, w: f32, h: f32) -> Self {
        Self { x, y, w, h }
    }

    pub fn holds(&self, x: f32, y: f32) -> bool {
        x >= self.x && x < self.x + self.w && y >= self.y && y < self.y + self.h
    }

    /// Krymper lika mycket åt alla håll.
    pub fn inside(&self, by: f32) -> Self {
        Self::new(self.x + by, self.y + by, self.w - 2.0 * by, self.h - 2.0 * by)
    }
}

pub struct Canvas {
    pub width: usize,
    pub height: usize,
    /// Fyra bytes per punkt, förmultiplicerade med täckningen.
    pub pixels: Vec<u8>,
    /// Inget ritas utanför.
    pub clip: Rect,
    pub fonts: Fonts,
    /// Vänster, överst, höger och nederst av det som är ritat.
    pub painted: Option<[usize; 4]>,
}

impl Canvas {
    pub fn new(fonts: Fonts) -> Self {
        Self { width: 0, height: 0, pixels: Vec::new(), clip: Rect::default(), fonts, painted: None }
    }

    /// Gör allt genomskinligt, i en ny storlek om det behövs.
    pub fn clear(&mut self, width: usize, height: usize) {
        let old = self.painted.take();
        if (self.width, self.height) == (width, height) {
            // Bara raderna som är ritade, för en hel yta i 4K tar tid.
            if let Some([_, top, _, bottom]) = old {
                self.pixels[top * width * 4..bottom * width * 4].fill(0);
            }
        } else {
            (self.width, self.height) = (width, height);
            self.pixels.clear();
            self.pixels.resize(width * height * 4, 0);
        }
        self.unclip();
    }

    pub fn unclip(&mut self) {
        self.clip = Rect::new(0.0, 0.0, self.width as f32, self.height as f32);
    }

    fn mark(&mut self, x0: i64, y0: i64, x1: i64, y1: i64) {
        if x0 < x1 && y0 < y1 {
            let new = [x0, y0, x1, y1].map(|v| v as usize);
            let old = self.painted.unwrap_or(new);
            self.painted = Some([old[0].min(new[0]), old[1].min(new[1]), old[2].max(new[2]), old[3].max(new[3])]);
        }
    }

    /// Ett tecken med vänsterkanten vid `x`, på raden vid `base`.
    pub fn glyph(&mut self, glyph: &Glyph, x: i32, base: i32, color: Color) {
        if glyph.width > 0 {
            let height = glyph.cover.len() / glyph.width;
            self.paint(x + glyph.left, base + glyph.top, glyph.width, height, color, |x, y| glyph.cover[y * glyph.width + x]);
        }
    }

    /// Lägger på en bild med fyra bytes per punkt, förmultiplicerade. Det som
    /// hamnar utanför ytan tas bort.
    pub fn picture(&mut self, left: i32, top: i32, width: usize, pixels: &[u8]) {
        let (left, top) = (i64::from(left), i64::from(top));
        let height = pixels.len().checked_div(width * 4).unwrap_or(0) as i64;
        let (x0, x1) = (left.max(0), (left + width as i64).min(self.width as i64));
        let (y0, y1) = (top.max(0), (top + height).min(self.height as i64));
        if x0 >= x1 || y0 >= y1 {
            return;
        }
        self.mark(x0, y0, x1, y1);
        for y in y0..y1 {
            let from = &pixels[((y - top) as usize * width + (x0 - left) as usize) * 4..][..(x1 - x0) as usize * 4];
            let to = &mut self.pixels[(y as usize * self.width + x0 as usize) * 4..][..from.len()];
            for (to, from) in to.chunks_exact_mut(4).zip(from.chunks_exact(4)) {
                let rest = 255 - u32::from(from[3]);
                for (t, &f) in to.iter_mut().zip(from) {
                    *t = (u32::from(f) + (u32::from(*t) * rest + 127) / 255).min(255) as u8;
                }
            }
        }
    }

    /// Lägger på en färg, med täckningen från `cover` per punkt.
    fn paint(&mut self, left: i32, top: i32, width: usize, height: usize, color: Color, cover: impl Fn(usize, usize) -> u8) {
        let bound = |v: f32, most: usize| (v.round().max(0.0) as i64).min(most as i64);
        let c = self.clip;
        let (x0, x1) = (bound(c.x, self.width), bound(c.x + c.w, self.width));
        let (y0, y1) = (bound(c.y, self.height), bound(c.y + c.h, self.height));
        let (left, top) = (i64::from(left), i64::from(top));
        let (x0, x1, y0, y1) = (x0.max(left), x1.min(left + width as i64), y0.max(top), y1.min(top + height as i64));
        self.mark(x0, y0, x1, y1);
        for y in y0..y1 {
            for x in x0..x1 {
                let alpha = u32::from(cover((x - left) as usize, (y - top) as usize)) * u32::from(color[3]);
                if alpha == 0 {
                    continue;
                }
                let at = (y as usize * self.width + x as usize) * 4;
                let pixel = &mut self.pixels[at..at + 4];
                // Täckningen är nu av 255 gånger 255.
                const WHOLE: u32 = 255 * 255;
                for (p, c) in pixel.iter_mut().zip([color[0], color[1], color[2], 255]) {
                    *p = ((u32::from(c) * alpha + u32::from(*p) * (WHOLE - alpha) + WHOLE / 2) / WHOLE) as u8;
                }
            }
        }
    }

    pub fn fill(&mut self, r: Rect, radius: f32, color: Color) {
        let (left, top) = (r.x.floor(), r.y.floor());
        let (width, height) = ((r.x + r.w).ceil() - left, (r.y + r.h).ceil() - top);
        if width <= 0.0 || height <= 0.0 {
            return;
        }
        let radius = radius.min(r.w / 2.0).min(r.h / 2.0);
        let (cx, cy) = (r.x + r.w / 2.0 - left, r.y + r.h / 2.0 - top);
        self.paint(left as i32, top as i32, width as usize, height as usize, color, |x, y| {
            // Avståndet till kanten, över noll utanför.
            let dx = (x as f32 + 0.5 - cx).abs() - (r.w / 2.0 - radius);
            let dy = (y as f32 + 0.5 - cy).abs() - (r.h / 2.0 - radius);
            let away = dx.max(0.0).hypot(dy.max(0.0)) + dx.max(dy).min(0.0) - radius;
            ((0.5 - away).clamp(0.0, 1.0) * 255.0) as u8
        });
    }

    pub fn polygon(&mut self, points: &[(f32, f32)], color: Color) {
        let (left, top, width, cover) = Shape::polygon(points).fill();
        if width > 0 {
            self.paint(left, top, width, cover.len() / width, color, |x, y| cover[y * width + x]);
        }
    }

    /// En rad med överkanten vid `y`. Ger tillbaka var den slutar.
    pub fn text(&mut self, text: &str, x: f32, y: f32, size: f32, color: Color) -> f32 {
        let base = (y + self.fonts.ascent(size)).round();
        let text: Vec<char> = text.chars().filter(|c| !c.is_control()).collect();
        let (face, mut pieces) = (Face::default(), Vec::new());
        let (_, clusters) = self.fonts.line(&text, &[Part { end: text.len(), size, face }], None, &mut pieces);
        let levels: Vec<u8> = clusters.iter().map(|c| c.level).collect();
        let mut x = x;
        for cluster in bidi::order(&levels).into_iter().map(|n| &clusters[n]) {
            self.pieces(&pieces[cluster.pieces.0..cluster.pieces.1], x, base, size, face, 0.0, color);
            x += cluster.advance;
        }
        x
    }

    /// Formerna i en grupp från `Fonts::line`, med början vid `x`.
    #[allow(clippy::too_many_arguments)]
    pub fn pieces(&mut self, pieces: &[Piece], x: f32, base: f32, size: f32, face: Face, grow: f32, color: Color) {
        for piece in pieces {
            let (glyph, x) = self.fonts.piece(piece, size, face, grow, x);
            self.glyph(&glyph, x, (base - piece.y).round() as i32, color);
        }
    }

    pub fn centered(&mut self, text: &str, r: Rect, size: f32, color: Color) {
        let text = self.fonts.fit(text, size, r.w);
        let x = r.x + (r.w - self.fonts.width(&text, size)) / 2.0;
        self.text(&text, x, middle(r, size), size, color);
    }

    /// Till vänster i rutan, avkortad om den inte får plats.
    pub fn label(&mut self, text: &str, r: Rect, size: f32, color: Color) {
        let text = self.fonts.fit(text, size, r.w);
        self.text(&text, r.x, middle(r, size), size, color);
    }
}

/// Överkanten för en rad mitt i rutan.
fn middle(r: Rect, size: f32) -> f32 {
    r.y + (r.h - size * 1.36) / 2.0
}
