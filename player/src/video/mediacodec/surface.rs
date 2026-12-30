//! A picture from MediaCodec: in the chip's buffer, which OpenGL can open (src/gl/hardware.rs),
//! and readable for those who want the pixels.
use super::ndk::{Image, Plane};
use crate::video::{Card, Memory, Pixels, Samples, View};
use std::any::Any;
use std::ffi::c_void;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering::Relaxed};
use std::sync::{Arc, Mutex, OnceLock, PoisonError};

/// The shape of the picture. Only 4:2:0, and even dimensions of the coded picture.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Shape {
    pub coded: (usize, usize),
    /// x, y, width and height.
    pub visible: (usize, usize, usize, usize),
    pub deep: bool,
}

/// Those that draw right now and can accept them. Without them the pictures go through memory.
static VIEWERS: AtomicUsize = AtomicUsize::new(0);
/// Why the one drawing could not accept them, the last time it happened.
static REFUSED: Mutex<Option<&str>> = Mutex::new(None);

/// Someone who can draw the chip's pictures as they are, for as long as this exists.
pub struct Viewer(());

impl Viewer {
    #[allow(clippy::new_without_default)]
    pub fn new() -> Self {
        VIEWERS.fetch_add(1, Relaxed);
        Self(())
    }
}

impl Drop for Viewer {
    fn drop(&mut self) {
        VIEWERS.fetch_sub(1, Relaxed);
    }
}

pub fn refuse(why: &'static str) {
    *REFUSED.lock().unwrap_or_else(PoisonError::into_inner) = Some(why);
}

/// Why the pictures cannot be drawn as they are right now.
pub fn hinder() -> Option<&'static str> {
    let why = REFUSED.lock().unwrap_or_else(PoisonError::into_inner).unwrap_or("OpenGL has not started drawing");
    (VIEWERS.load(Relaxed) == 0).then_some(why)
}

/// The pictures waiting to be drawn may take this much memory. Less than on a computer, because
/// here it is the same memory that everything else uses.
const MEMORY: usize = 256 << 20;
/// Of the reader's at most 64 slots the chip itself needs about twenty.
const MOST: usize = 24;
/// This many are needed for those being drawn and those waiting for their turn in the chip's
/// order.
const OWN: usize = 10;

pub fn most(shape: &Shape) -> usize {
    let bytes = shape.coded.0 * shape.coded.1 * 3 / 2 * if shape.deep { 2 } else { 1 };
    (MEMORY / bytes.max(1)).clamp(6, MOST)
}

pub struct Surface {
    image: Image,
    pub shape: Shape,
    /// The dimensions of the buffer, and where in it the visible picture starts.
    pub size: (usize, usize),
    pub from: (usize, usize),
    /// Pictures waiting to be drawn.
    out: Option<Arc<AtomicUsize>>,
    memory: OnceLock<Pixels>,
    /// Someone read, but it did not work.
    pub unread: AtomicBool,
}

impl Drop for Surface {
    fn drop(&mut self) {
        if let Some(out) = &self.out {
            out.fetch_sub(1, Relaxed);
        }
    }
}

impl Surface {
    /// The error says why the picture cannot be used.
    pub fn new(image: Image, shape: Shape) -> Result<Self, String> {
        let ((width, height), crop) = image.shape().map_err(|code| format!("the chip's picture has no shape ({code})"))?;
        let (x, y, w, h) = shape.visible;
        let at = |v: i32| v.max(0) as usize;
        let (left, top) = (at(crop.left), at(crop.top));
        let size = (at(crop.right).saturating_sub(left), at(crop.bottom).saturating_sub(top));
        // The chip says where the visible part is, or delivers the whole coded picture.
        let from = if size == (w, h) { (left, top) } else { (left + x, top + y) };
        let whole = size == (w, h) || size.0 >= shape.coded.0 && size.1 >= shape.coded.1;
        if !whole || from.0 % 2 != 0 || from.1 % 2 != 0 || from.0 + w > width || from.1 + h > height {
            return Err(format!("the chip gave a picture of the wrong size, {width}x{height} with {crop:?}"));
        }
        Ok(Self { image, shape, size: (width, height), from, out: None, memory: OnceLock::new(), unread: AtomicBool::new(false) })
    }

    /// Counted among those waiting to be drawn, until it is dropped.
    pub fn counted(mut self, out: &Arc<AtomicUsize>) -> Self {
        out.fetch_add(1, Relaxed);
        self.out = Some(out.clone());
        self
    }

    pub fn hardware(&self) -> Option<*mut c_void> {
        self.image.hardware()
    }

    /// The width and height of the visible part in a plane.
    fn room(&self, index: usize) -> (usize, usize) {
        let (_, _, w, h) = self.shape.visible;
        if index == 0 { (w, h) } else { (w.div_ceil(2), h.div_ceil(2)) }
    }

    /// The plane, from the first pixel of the visible picture, when it holds it.
    fn plane_from(&self, index: usize) -> Result<Plane<'_>, String> {
        let plane = self.image.plane(index).map_err(|code| format!("the chip's picture can't be read ({code})"))?;
        let ((w, h), one, half) = (self.room(index), if self.shape.deep { 2 } else { 1 }, usize::from(index > 0));
        if plane.pixel < one {
            return Err("the chip only gives eight bits".into());
        }
        let start = (self.from.1 >> half) * plane.row + (self.from.0 >> half) * plane.pixel;
        let used = start + (h - 1) * plane.row + (w - 1) * plane.pixel + one;
        if plane.pixel > 2 * one || plane.row < (w - 1) * plane.pixel + one || used > plane.data.len() {
            return Err(format!("the chip's picture has planes that do not add up, {} bytes per row, {} per pixel, {} bytes", plane.row, plane.pixel, plane.data.len()));
        }
        Ok(Plane { data: &plane.data[start..used], ..plane })
    }

    /// Can it be read? Tested with the first picture.
    pub fn readable(&self) -> Result<(), String> {
        (0..3).try_for_each(|index| self.plane_from(index).map(|_| ()))
    }

    /// A row of the visible picture, with the values in the low bits.
    pub fn row(&self, index: usize, y: usize) -> Option<Vec<u16>> {
        let plane = self.plane_from(index).ok()?;
        let row = plane.data.get(y * plane.row..)?;
        let points = (0..self.room(index).0).map(|x| x * plane.pixel);
        Some(if self.shape.deep { points.map(|at| u16::from_le_bytes([row[at], row[at + 1]]) >> 6).collect() } else { points.map(|at| row[at].into()).collect() })
    }

    /// The copy in the computer's memory, with the visible part in its place in the coded picture.
    pub fn copy(&self) -> Result<Pixels, String> {
        let (deep, (width, height)) = (self.shape.deep, self.shape.coded);
        let planes = [self.plane_from(0)?, self.plane_from(1)?, self.plane_from(2)?];
        macro_rules! all {
            ($grey:expr, $line:expr) => {
                [0, 1, 2].map(|n| {
                    let half = usize::from(n > 0);
                    let ((w, h), (stride, rows)) = (self.room(n), (width >> half, height >> half));
                    let (x, y) = (self.shape.visible.0 >> half, self.shape.visible.1 >> half);
                    let mut data = vec![$grey; stride * rows];
                    let plane = &planes[n];
                    for (to, from) in data[y * stride..].chunks_exact_mut(stride).zip(plane.data.chunks(plane.row)).take(h) {
                        $line(&mut to[x..x + w], from, plane.pixel);
                    }
                    crate::video::Plane { data, stride }
                })
                .into()
            };
        }
        Ok(if deep {
            all!(512u16, |to: &mut [u16], from: &[u8], step: usize| {
                let read = |pair: &[u8]| u16::from_le_bytes([pair[0], pair[1]]) >> 6;
                if step == 2 {
                    to.iter_mut().zip(from.chunks_exact(2)).for_each(|(to, pair)| *to = read(pair));
                } else {
                    to.iter_mut().zip(from.chunks(step)).for_each(|(to, pair)| *to = read(pair));
                }
            })
        } else {
            all!(128u8, |to: &mut [u8], from: &[u8], step: usize| {
                if step == 1 { to.copy_from_slice(&from[..to.len()]) } else { to.iter_mut().zip(from.iter().step_by(step)).for_each(|(to, &v)| *to = v) }
            })
        })
    }
}

/// A picture with nothing in it, when there is none to deliver.
pub fn grey(shape: &Shape) -> Pixels {
    let (width, height) = shape.coded;
    let sizes = [(width, height), (width / 2, height / 2), (width / 2, height / 2)];
    if shape.deep {
        return sizes.map(|(w, h)| crate::video::Plane { data: vec![512u16; w * h], stride: w }).into();
    }
    sizes.map(|(w, h)| crate::video::Plane { data: vec![128u8; w * h], stride: w }).into()
}

impl Memory for Surface {
    fn plane(&self, index: usize) -> View<'_> {
        let pixels = self.memory.get_or_init(|| {
            self.copy().unwrap_or_else(|_| {
                self.unread.store(true, Relaxed);
                grey(&self.shape)
            })
        });
        match pixels {
            Pixels::Memory { owner, .. } => owner.plane(index),
            Pixels::Card { .. } => View { samples: Samples::U8(&[]), stride: 0, width: 0, height: 0 },
        }
    }
}

impl Card for Surface {
    fn any(&self) -> &dyn Any {
        self
    }

    fn spare(&self) -> usize {
        most(&self.shape).saturating_sub(OWN)
    }
}
