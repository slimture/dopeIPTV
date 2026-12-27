//! Bildpunkter och plan. En bild som avkodas delas mellan trådar: var och en
//! skriver i sin del och läser bara det som är färdigt. Därför ligger planen
//! bakom pekare, och den som skapar en vy lovar att ordningen hålls.
use std::marker::PhantomData;

/// En bildpunkt: en byte med åtta bitar, annars två.
pub trait Pixel: Copy + Default + PartialEq + Eq + Send + Sync + std::fmt::Debug + 'static {
    const BYTES: usize;
    /// Värdet ska redan ligga inom bitdjupet.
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

/// Skivan sedd som bildpunkter av sorten `Q`, om det är den sort den har.
/// Så når kod skriven för en viss sort fram från kod som gäller båda.
#[inline(always)]
pub fn same<P: Pixel, Q: Pixel>(slice: &[P]) -> Option<&[Q]> {
    if std::any::TypeId::of::<P>() != std::any::TypeId::of::<Q>() {
        return None;
    }
    // SAFETY: P och Q är samma typ.
    Some(unsafe { std::slice::from_raw_parts(slice.as_ptr().cast(), slice.len()) })
}

/// Som `same`, att skriva i.
#[inline(always)]
pub fn same_mut<P: Pixel, Q: Pixel>(slice: &mut [P]) -> Option<&mut [Q]> {
    if std::any::TypeId::of::<P>() != std::any::TypeId::of::<Q>() {
        return None;
    }
    // SAFETY: P och Q är samma typ.
    Some(unsafe { std::slice::from_raw_parts_mut(slice.as_mut_ptr().cast(), slice.len()) })
}

/// Som `same` för ett helt plan.
#[inline(always)]
pub fn same_plane<'a, 'b, P: Pixel, Q: Pixel>(plane: &'b PlaneRef<'a, P>) -> Option<&'b PlaneRef<'a, Q>> {
    // SAFETY: P och Q är samma typ, och då är planen det också.
    (std::any::TypeId::of::<P>() == std::any::TypeId::of::<Q>()).then(|| unsafe { &*std::ptr::from_ref(plane).cast() })
}

/// Som `same_plane`, att skriva i.
#[inline(always)]
pub fn same_plane_mut<'a, 'b, P: Pixel, Q: Pixel>(plane: &'b mut PlaneMut<'a, P>) -> Option<&'b mut PlaneMut<'a, Q>> {
    // SAFETY: P och Q är samma typ, och då är planen det också.
    (std::any::TypeId::of::<P>() == std::any::TypeId::of::<Q>()).then(|| unsafe { &mut *std::ptr::from_mut(plane).cast() })
}

/// Ett plan att läsa. `width` och `height` är det som får läsas, och allt
/// utanför ger panik, aldrig fel minne.
#[derive(Clone, Copy)]
pub struct PlaneRef<'a, P: Pixel> {
    data: *const P,
    stride: usize,
    width: usize,
    height: usize,
    life: PhantomData<&'a [P]>,
}

// SAFETY: se modulens inledning. Vyn är bara en pekare med mått.
unsafe impl<P: Pixel> Send for PlaneRef<'_, P> {}
unsafe impl<P: Pixel> Sync for PlaneRef<'_, P> {}

impl<'a, P: Pixel> PlaneRef<'a, P> {
    /// # Safety
    /// `data` ska räcka till `stride * (height - 1) + width` punkter och leva
    /// under `'a`, och ingen får skriva i det som läses genom vyn.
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

    /// En ruta ur planet, sedd som ett eget plan.
    #[inline(always)]
    pub fn part(&self, x: usize, y: usize, width: usize, height: usize) -> PlaneRef<'a, P> {
        assert!(x < self.width && width <= self.width - x && y < self.height && height <= self.height - y);
        // SAFETY: rutan ligger inom planet.
        PlaneRef { data: unsafe { self.data.add(y * self.stride + x) }, stride: self.stride, width, height, life: PhantomData }
    }

    /// Hela raden `y`.
    #[inline(always)]
    pub fn row(&self, y: usize) -> &'a [P] {
        assert!(y < self.height);
        // SAFETY: raden ligger inom det som lovades i `new`.
        unsafe { std::slice::from_raw_parts(self.data.add(y * self.stride), self.width) }
    }

    #[inline(always)]
    pub fn get(&self, x: usize, y: usize) -> P {
        assert!(x < self.width && y < self.height);
        // SAFETY: punkten ligger inom planet.
        unsafe { *self.data.add(y * self.stride + x) }
    }

    /// Punkten närmast (x, y) som finns i planet.
    #[inline(always)]
    pub fn get_clamped(&self, x: isize, y: isize) -> P {
        self.get(x.clamp(0, self.width as isize - 1) as usize, y.clamp(0, self.height as isize - 1) as usize)
    }

    /// Pekare till punkten (x, y), för kod som har prövat gränserna själv.
    #[inline(always)]
    pub fn ptr(&self, x: usize, y: usize) -> *const P {
        assert!(x < self.width && y < self.height);
        // SAFETY: punkten ligger inom planet.
        unsafe { self.data.add(y * self.stride + x) }
    }
}

/// Kopierar en kort rad utan anrop: bitar om sexton, åtta eller fyra punkter,
/// och det som blir över med en bit som går in över den förra. Lika långa.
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

/// Ett plan att skriva i. Går att kopiera, så att flera trådar kan skriva i
/// var sin del; den som skapar vyn svarar för att delarna inte möts.
#[derive(Clone, Copy)]
pub struct PlaneMut<'a, P: Pixel> {
    data: *mut P,
    stride: usize,
    width: usize,
    height: usize,
    life: PhantomData<&'a mut [P]>,
}

// SAFETY: se modulens inledning.
unsafe impl<P: Pixel> Send for PlaneMut<'_, P> {}
unsafe impl<P: Pixel> Sync for PlaneMut<'_, P> {}

impl<'a, P: Pixel> PlaneMut<'a, P> {
    /// # Safety
    /// Som `PlaneRef::new`, och dessutom: det som skrivs genom vyn får ingen
    /// annan läsa eller skriva under tiden.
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

    /// En ruta ur planet, sedd som ett eget plan.
    #[inline(always)]
    pub fn part(&self, x: usize, y: usize, width: usize, height: usize) -> PlaneMut<'a, P> {
        assert!(x < self.width && width <= self.width - x && y < self.height && height <= self.height - y);
        // SAFETY: rutan ligger inom planet.
        PlaneMut { data: unsafe { self.data.add(y * self.stride + x) }, stride: self.stride, width, height, life: PhantomData }
    }

    /// Samma plan att läsa.
    #[inline(always)]
    pub fn as_ref(&self) -> PlaneRef<'a, P> {
        PlaneRef { data: self.data, stride: self.stride, width: self.width, height: self.height, life: PhantomData }
    }

    #[inline(always)]
    pub fn get(&self, x: usize, y: usize) -> P {
        assert!(x < self.width && y < self.height);
        // SAFETY: punkten ligger inom planet.
        unsafe { *self.data.add(y * self.stride + x) }
    }

    #[inline(always)]
    pub fn set(&mut self, x: usize, y: usize, value: P) {
        assert!(x < self.width && y < self.height);
        // SAFETY: punkten ligger inom planet.
        unsafe { *self.data.add(y * self.stride + x) = value }
    }

    /// Raden `y` från `x` och `len` punkter framåt, att läsa.
    #[inline(always)]
    pub fn row(&self, x: usize, y: usize, len: usize) -> &[P] {
        assert!(y < self.height && x <= self.width && len <= self.width - x);
        // SAFETY: biten ligger inom planet.
        unsafe { std::slice::from_raw_parts(self.data.add(y * self.stride + x), len) }
    }

    /// Raden `y` från `x` och `len` punkter framåt, att skriva i.
    #[inline(always)]
    pub fn row_mut(&mut self, x: usize, y: usize, len: usize) -> &mut [P] {
        assert!(y < self.height && x <= self.width && len <= self.width - x);
        // SAFETY: biten ligger inom planet, och lånet av `self` gör den ensam
        // i den här vyn.
        unsafe { std::slice::from_raw_parts_mut(self.data.add(y * self.stride + x), len) }
    }

    /// Fyller en ruta med ett värde. Transformblockens bredder har var sin
    /// slinga, så att en rad är några få skrivningar och inget anrop.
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

    /// Pekare till punkten (x, y), för kod som har prövat gränserna själv.
    #[inline(always)]
    pub fn ptr(&mut self, x: usize, y: usize) -> *mut P {
        assert!(x < self.width && y < self.height);
        // SAFETY: punkten ligger inom planet.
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
