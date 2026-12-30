//! Memory that pictures take turns with. New memory has to be zeroed and handed out page by
//! page by the system, and that takes as long as computing the picture.
use super::{Memory, Pixels, Plane, View};
use std::sync::{Arc, Mutex};

/// This many planes may lie waiting. More are only needed when the viewer holds many pictures,
/// and then new memory is taken.
const SPARE: usize = 4;

/// Memory from pictures that nobody holds any longer.
pub struct Stock<T>(Arc<Mutex<Vec<[Plane<T>; 3]>>>);

impl<T> Clone for Stock<T> {
    fn clone(&self) -> Self {
        Self(self.0.clone())
    }
}

impl<T> Default for Stock<T> {
    fn default() -> Self {
        Self(Arc::default())
    }
}

impl<T: Copy + Default> Stock<T> {
    /// Planes with that width and height. What is in them is not defined.
    pub fn take(&self, sizes: [(usize, usize); 3]) -> [Plane<T>; 3] {
        let fits = |p: &[Plane<T>; 3]| p.iter().zip(sizes).all(|(p, (width, height))| p.stride == width && p.data.len() == width * height);
        let mut spare = self.0.lock().unwrap_or_else(|e| e.into_inner());
        spare.retain(fits);
        let old = spare.pop();
        drop(spare);
        old.unwrap_or_else(|| sizes.map(|(width, height)| Plane { data: vec![T::default(); width * height], stride: width }))
    }
}

/// A finished picture. The memory goes back when nobody holds it.
pub struct Frame<T: 'static> {
    pub planes: [Plane<T>; 3],
    stock: Stock<T>,
}

impl<T> Frame<T> {
    pub fn new(planes: [Plane<T>; 3], stock: Stock<T>) -> Self {
        Self { planes, stock }
    }

    pub fn pixels(self: Arc<Self>) -> Pixels
    where
        Self: Memory,
    {
        Pixels::Memory { owner: self, at: (0, 0) }
    }
}

impl<T: Send + Sync> Memory for Frame<T>
where
    [Plane<T>; 3]: Memory,
{
    fn plane(&self, index: usize) -> View<'_> {
        self.planes.plane(index)
    }
}

impl<T> Drop for Frame<T> {
    fn drop(&mut self) {
        let empty = [(); 3].map(|()| Plane { data: Vec::new(), stride: 0 });
        let planes = std::mem::replace(&mut self.planes, empty);
        let mut spare = self.stock.0.lock().unwrap_or_else(|e| e.into_inner());
        if spare.len() < SPARE {
            spare.push(planes);
        }
    }
}

#[cfg(test)]
mod prov {
    use super::*;

    #[test]
    fn minnet_kommer_tillbaka() {
        let (stock, sizes) = (Stock::<u8>::default(), [(4, 4), (2, 2), (2, 2)]);
        let frame = Frame::new(stock.take(sizes), stock.clone());
        let at = frame.planes[0].data.as_ptr();
        drop(frame);
        assert_eq!(stock.take(sizes)[0].data.as_ptr(), at);
        drop(Frame::new(stock.take(sizes), stock.clone()));
        assert_eq!(stock.take([(4, 6), (2, 3), (2, 3)])[0].data.len(), 24);
    }
}
