//! Pixels and planes. A picture being decoded is shared between threads: each one
//! writes in its part and reads only what is finished. The planes are therefore
//! behind pointers, and whoever creates a view promises that the order is kept.
use std::marker::PhantomData;

/// A pixel: one byte with eight bits, otherwise two.
pub trait Pixel: Copy + Default + PartialEq + Eq + Send + Sync + std::fmt::Debug + 'static {
    const BYTES: usize;
    /// The value must already be within the bit depth.
    fn from_i32(value: i32) -> Self;
    fn to_i32(self) -> i32;
}

impl Pixel for u8 {
    const BYTES: usize = 1;
    #[inline(always)]
    fn from_i32(value: i32) -> Self {
        value as u8
    }
    #[inline(always)]
    fn to_i32(self) -> i32 {
        i32::from(self)
    }
}

impl Pixel for u16 {
    const BYTES: usize = 2;
    #[inline(always)]
    fn from_i32(value: i32) -> Self {
        value as u16
    }
    #[inline(always)]
    fn to_i32(self) -> i32 {
        i32::from(self)
    }
}

/// The slice seen as pixels of kind `Q`, if that is the kind it has.
/// This is how code written for a certain kind is reached from code that applies to both.
#[inline(always)]
pub fn same<P: Pixel, Q: Pixel>(slice: &[P]) -> Option<&[Q]> {
    if std::any::TypeId::of::<P>() != std::any::TypeId::of::<Q>() {
        return None;
    }
    // SAFETY: P and Q are the same type.
    Some(unsafe { std::slice::from_raw_parts(slice.as_ptr().cast(), slice.len()) })
}

/// Like `same`, for writing.
#[inline(always)]
pub fn same_mut<P: Pixel, Q: Pixel>(slice: &mut [P]) -> Option<&mut [Q]> {
    if std::any::TypeId::of::<P>() != std::any::TypeId::of::<Q>() {
        return None;
    }
    // SAFETY: P and Q are the same type.
    Some(unsafe { std::slice::from_raw_parts_mut(slice.as_mut_ptr().cast(), slice.len()) })
}

/// Like `same` for a whole plane.
#[inline(always)]
pub fn same_plane<'a, 'b, P: Pixel, Q: Pixel>(plane: &'b PlaneRef<'a, P>) -> Option<&'b PlaneRef<'a, Q>> {
    // SAFETY: P and Q are the same type, and then the planes are too.
    (std::any::TypeId::of::<P>() == std::any::TypeId::of::<Q>()).then(|| unsafe { &*std::ptr::from_ref(plane).cast() })
}

/// Like `same_plane`, for writing.
#[inline(always)]
pub fn same_plane_mut<'a, 'b, P: Pixel, Q: Pixel>(plane: &'b mut PlaneMut<'a, P>) -> Option<&'b mut PlaneMut<'a, Q>> {
    // SAFETY: P and Q are the same type, and then the planes are too.
    (std::any::TypeId::of::<P>() == std::any::TypeId::of::<Q>()).then(|| unsafe { &mut *std::ptr::from_mut(plane).cast() })
}

/// A plane for reading. `width` and `height` are what may be read, and everything
/// outside panics, never touches the wrong memory.
#[derive(Clone, Copy)]
pub struct PlaneRef<'a, P: Pixel> {
    data: *const P,
    stride: usize,
    width: usize,
    height: usize,
    life: PhantomData<&'a [P]>,
}

// SAFETY: see the introduction of the module. The view is only a pointer with dimensions.
unsafe impl<P: Pixel> Send for PlaneRef<'_, P> {}
unsafe impl<P: Pixel> Sync for PlaneRef<'_, P> {}

impl<'a, P: Pixel> PlaneRef<'a, P> {
    /// # Safety
    /// `data` must cover `stride * (height - 1) + width` pixels and live
    /// for `'a`, and nobody may write in what is read through the view.
    pub unsafe fn new(data: *const P, stride: usize, width: usize, height: usize) -> Self {
        assert!(width <= stride || height <= 1);
        Self { data, stride, width, height, life: PhantomData }
    }

    pub fn from_slice(data: &'a [P], stride: usize, width: usize, height: usize) -> Self {
        assert!(width <= stride && (height == 0 || stride * (height - 1) + width <= data.len()));
        Self { data: data.as_ptr(), stride, width, height, life: PhantomData }
    }

    #[inline(always)]
    pub fn width(&self) -> usize {
        self.width
    }

    #[inline(always)]
    pub fn height(&self) -> usize {
        self.height
    }

    #[inline(always)]
    pub fn stride(&self) -> usize {
        self.stride
    }

    /// A block of the plane, seen as a plane of its own.
    #[inline(always)]
    pub fn part(&self, x: usize, y: usize, width: usize, height: usize) -> PlaneRef<'a, P> {
        assert!(x < self.width && width <= self.width - x && y < self.height && height <= self.height - y);
        // SAFETY: the block lies within the plane.
        PlaneRef { data: unsafe { self.data.add(y * self.stride + x) }, stride: self.stride, width, height, life: PhantomData }
    }

    /// The whole row `y`.
    #[inline(always)]
    pub fn row(&self, y: usize) -> &'a [P] {
        assert!(y < self.height);
        // SAFETY: the row lies within what was promised in `new`.
        unsafe { std::slice::from_raw_parts(self.data.add(y * self.stride), self.width) }
    }

    #[inline(always)]
    pub fn get(&self, x: usize, y: usize) -> P {
        assert!(x < self.width && y < self.height);
        // SAFETY: the pixel lies within the plane.
        unsafe { *self.data.add(y * self.stride + x) }
    }

    /// The pixel nearest (x, y) that exists in the plane.
    #[inline(always)]
    pub fn get_clamped(&self, x: isize, y: isize) -> P {
        self.get(x.clamp(0, self.width as isize - 1) as usize, y.clamp(0, self.height as isize - 1) as usize)
    }

    /// Pointer to the pixel (x, y), for code that has checked the bounds itself.
    #[inline(always)]
    pub fn ptr(&self, x: usize, y: usize) -> *const P {
        assert!(x < self.width && y < self.height);
        // SAFETY: the pixel lies within the plane.
        unsafe { self.data.add(y * self.stride + x) }
    }
}

/// Copies a short row without a call: pieces of sixteen, eight or four pixels,
/// and what is left over with a piece that overlaps the previous one. Equally long.
#[inline(always)]
pub fn copy_short<P: Pixel>(to: &mut [P], from: &[P]) {
    #[inline(always)]
    fn pieces<P: Pixel, const N: usize>(to: &mut [P], from: &[P]) {
        for (to, from) in to.as_chunks_mut::<N>().0.iter_mut().zip(from.as_chunks::<N>().0) {
            *to = *from;
        }
        if let (Some(to), Some(from)) = (to.last_chunk_mut::<N>(), from.last_chunk::<N>()) {
            *to = *from;
        }
    }
    let from = &from[..to.len()];
    match to.len() {
        16.. => pieces::<P, 16>(to, from),
        8.. => pieces::<P, 8>(to, from),
        4.. => pieces::<P, 4>(to, from),
        _ => to.iter_mut().zip(from).for_each(|(to, from)| *to = *from),
    }
}

/// A plane for writing. Can be copied, so that several threads can write in
/// their own parts; whoever creates the view is responsible for the parts not meeting.
#[derive(Clone, Copy)]
pub struct PlaneMut<'a, P: Pixel> {
    data: *mut P,
    stride: usize,
    width: usize,
    height: usize,
    life: PhantomData<&'a mut [P]>,
}

// SAFETY: see the introduction of the module.
unsafe impl<P: Pixel> Send for PlaneMut<'_, P> {}
unsafe impl<P: Pixel> Sync for PlaneMut<'_, P> {}

impl<'a, P: Pixel> PlaneMut<'a, P> {
    /// # Safety
    /// Like `PlaneRef::new`, and in addition: nobody else may read or write
    /// what is written through the view in the meantime.
    pub unsafe fn new(data: *mut P, stride: usize, width: usize, height: usize) -> Self {
        assert!(width <= stride || height <= 1);
        Self { data, stride, width, height, life: PhantomData }
    }

    pub fn from_slice(data: &'a mut [P], stride: usize, width: usize, height: usize) -> Self {
        assert!(width <= stride && (height == 0 || stride * (height - 1) + width <= data.len()));
        Self { data: data.as_mut_ptr(), stride, width, height, life: PhantomData }
    }

    #[inline(always)]
    pub fn width(&self) -> usize {
        self.width
    }

    #[inline(always)]
    pub fn height(&self) -> usize {
        self.height
    }

    #[inline(always)]
    pub fn stride(&self) -> usize {
        self.stride
    }

    /// A block of the plane, seen as a plane of its own.
    #[inline(always)]
    pub fn part(&self, x: usize, y: usize, width: usize, height: usize) -> PlaneMut<'a, P> {
        assert!(x < self.width && width <= self.width - x && y < self.height && height <= self.height - y);
        // SAFETY: the block lies within the plane.
        PlaneMut { data: unsafe { self.data.add(y * self.stride + x) }, stride: self.stride, width, height, life: PhantomData }
    }

    /// The same plane for reading.
    #[inline(always)]
    pub fn as_ref(&self) -> PlaneRef<'a, P> {
        PlaneRef { data: self.data, stride: self.stride, width: self.width, height: self.height, life: PhantomData }
    }

    #[inline(always)]
    pub fn get(&self, x: usize, y: usize) -> P {
        assert!(x < self.width && y < self.height);
        // SAFETY: the pixel lies within the plane.
        unsafe { *self.data.add(y * self.stride + x) }
    }

    #[inline(always)]
    pub fn set(&mut self, x: usize, y: usize, value: P) {
        assert!(x < self.width && y < self.height);
        // SAFETY: the pixel lies within the plane.
        unsafe { *self.data.add(y * self.stride + x) = value }
    }

    /// Row `y` from `x` and `len` pixels onward, for reading.
    #[inline(always)]
    pub fn row(&self, x: usize, y: usize, len: usize) -> &[P] {
        assert!(y < self.height && x <= self.width && len <= self.width - x);
        // SAFETY: the piece lies within the plane.
        unsafe { std::slice::from_raw_parts(self.data.add(y * self.stride + x), len) }
    }

    /// Row `y` from `x` and `len` pixels onward, for writing.
    #[inline(always)]
    pub fn row_mut(&mut self, x: usize, y: usize, len: usize) -> &mut [P] {
        assert!(y < self.height && x <= self.width && len <= self.width - x);
        // SAFETY: the piece lies within the plane, and the borrow of `self` makes it the only
        // one in this view.
        unsafe { std::slice::from_raw_parts_mut(self.data.add(y * self.stride + x), len) }
    }

    /// Fills a block with a value. The widths of the transform blocks each have their own
    /// loop, so that a row is a few stores and no call.
    #[inline(always)]
    pub fn fill(&mut self, x: usize, y: usize, w: usize, h: usize, value: P) {
        match w {
            4 => self.fill_rows::<4>(x, y, h, value),
            8 => self.fill_rows::<8>(x, y, h, value),
            16 => self.fill_rows::<16>(x, y, h, value),
            32 => self.fill_rows::<32>(x, y, h, value),
            64 => self.fill_rows::<64>(x, y, h, value),
            _ => (y..y + h).for_each(|y| self.row_mut(x, y, w).fill(value)),
        }
    }

    #[inline(always)]
    fn fill_rows<const W: usize>(&mut self, x: usize, y: usize, h: usize, value: P) {
        let line = [value; W];
        for y in y..y + h {
            if let Some(to) = self.row_mut(x, y, W).first_chunk_mut::<W>() {
                *to = line;
            }
        }
    }

    /// Pointer to the pixel (x, y), for code that has checked the bounds itself.
    #[inline(always)]
    pub fn ptr(&mut self, x: usize, y: usize) -> *mut P {
        assert!(x < self.width && y < self.height);
        // SAFETY: the pixel lies within the plane.
        unsafe { self.data.add(y * self.stride + x) }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn samma_sort_ger_samma_skiva() {
        let mut bytes = [1u8, 2, 3];
        assert_eq!(same::<u8, u8>(&bytes), Some(&[1u8, 2, 3][..]));
        assert!(same::<u8, u16>(&bytes).is_none());
        same_mut::<u8, u8>(&mut bytes).unwrap()[1] = 9;
        assert_eq!(bytes, [1, 9, 3]);
        let mut words = [7u16, 8];
        assert!(same_mut::<u16, u8>(&mut words).is_none());
        assert_eq!(same::<u16, u16>(&words).unwrap().len(), 2);
    }
}
