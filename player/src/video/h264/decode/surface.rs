//! Ytan en bild avkodas till. Andra trådar får läsa den del som är
//! färdig medan resten ännu skrivs.
use std::marker::PhantomData;
use std::mem::ManuallyDrop;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Condvar, Mutex, MutexGuard};

use super::pixel::Pixel;
use crate::video::budget::{self, Charge, Ledger};
use crate::video::{Memory, View};

/// En del av ytans minne med en färdig början som alla får läsa och en
/// rest som bara den som skriver rör. Gränsen flyttas bara framåt.
struct Shared<T> {
    /// En pekare, så att ingen referens till allt på en gång behöver finnas.
    pointer: *mut T,
    length: usize,
    frozen: AtomicUsize,
}

// SAFETY: det enda som delas mellan trådar är den färdiga början, som
// aldrig skrivs igen. Resten nås bara genom den enda `Writer` som finns,
// och den lånar ut det med `&mut self`.
unsafe impl<T: Send> Send for Shared<T> {}
unsafe impl<T: Send + Sync> Sync for Shared<T> {}

impl<T> Shared<T> {
    fn pointer(&self) -> (*mut T, usize) {
        (self.pointer, self.length)
    }

    /// Den färdiga delen.
    fn frozen(&self) -> &[T] {
        let count = self.frozen.load(Ordering::Acquire);
        // SAFETY: gränsen är aldrig större än längden (se `publish`), och
        // det som ligger före den skrivs aldrig mer.
        unsafe { std::slice::from_raw_parts(self.pointer, count.min(self.length)) }
    }
}

/// Planen och makroblocken i en enda följd. I stycken på 16 byte, så att
/// systemet lämnar nollade sidor utan att de skrivs, och en följd så lång
/// att det kan ge stora sidor.
type Block = Vec<u128>;

/// Lägger ut `length` värden i blocket, från `at` och framåt.
fn part<T>(block: &mut Block, at: &mut usize, length: usize) -> Shared<T> {
    const { assert!(align_of::<T>() <= align_of::<u128>()) };
    let size = (length * size_of::<T>()).div_ceil(size_of::<u128>());
    assert!(*at + size <= block.len());
    // SAFETY: delen ryms i blocket, enligt provet ovan, och delarna går inte in i varandra.
    let pointer = unsafe { block.as_mut_ptr().add(*at) }.cast();
    *at += size;
    Shared { pointer, length, frozen: AtomicUsize::new(0) }
}

/// Vad som är sparat om varje makroblock i en färdig bild: det som
/// kantfiltret och senare bilders direkta förutsägelse behöver.
#[derive(Clone, Copy)]
pub struct MbInfo {
    /// Rörelsevektor för varje 4x4-block, rad för rad, per lista.
    pub mv: [[[i16; 2]; 16]; 2],
    /// Referensindex för varje 8x8-block, -1 där listan inte används.
    pub ref_idx: [[i8; 4]; 2],
    /// Vilken bild indexet pekar på, se `ref_key`.
    pub ref_key: [[u32; 4]; 2],
    /// 4x4-block som har koefficienter, en bit per block rad för rad.
    pub nz: u16,
    pub flags: u8,
    /// QPY, eller 0 för I_PCM.
    pub qp: i8,
    /// Skivans nummer i bilden, från 1. Noll: aldrig avkodat.
    pub slice: u16,
}

pub const INTRA: u8 = 1;
/// Makroblocket är ett fält i en bild med både fält och helbilder.
pub const FIELD: u8 = 2;
pub const T8X8: u8 = 4;
/// Inget fanns att avkoda: innehållet är lånat från en annan bild.
pub const CONCEALED: u8 = 8;

/// En enda rörelse gäller för hela makroblocket.
pub const WHOLE: u8 = 16;

pub const NO_REF: u32 = u32::MAX;

/// En bild eller ett fält som referens: ytans nummer och delen, 0 för
/// hela bilden, 1 för övre fältet och 2 för nedre.
pub fn ref_key(id: u32, part: u8) -> u32 {
    (id & 0x3fff_ffff) << 2 | u32::from(part)
}

impl Default for MbInfo {
    fn default() -> Self {
        Self { mv: [[[0; 2]; 16]; 2], ref_idx: [[-1; 4]; 2], ref_key: [[NO_REF; 4]; 2], nz: 0, flags: 0, qp: 0, slice: 0 }
    }
}

/// Hur bilden i en yta är kodad, vilket avgör hur `MbInfo` ligger.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Layout {
    /// En helbild: makroblocken rad för rad.
    Frame,
    /// Par av makroblock som är helbild eller fält vart för sig. Platsen
    /// är ändå rad för rad, med parets övre på jämn rad.
    Mbaff,
    /// Två fält med raderna om vartannat: det övre fältets makroblock på
    /// jämna rader och det nedres på udda.
    Fields,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Geometry {
    /// Bredd och höjd i makroblock, för hela bilden.
    pub mbw: usize,
    pub mbh: usize,
    /// chroma_format_idc: 0, 1, 2 eller 3.
    pub chroma: u8,
    pub depth: u8,
}

impl Geometry {
    pub fn stride(&self, plane: usize) -> usize {
        if plane == 0 { self.mbw * 16 } else { self.mbw * self.chroma_width() }
    }

    /// Rader i ett plan.
    pub fn rows(&self, plane: usize) -> usize {
        match (plane, self.chroma) {
            (0, _) | (_, 2 | 3) => self.mbh * 16,
            (_, 1) => self.mbh * 8,
            _ => 0,
        }
    }

    /// Så många byte tar en yta.
    pub fn memory<P>(&self) -> usize {
        let samples: usize = (0..3).map(|i| self.stride(i) * self.rows(i)).sum();
        samples * size_of::<P>() + self.mbw * self.mbh * size_of::<MbInfo>()
    }

    /// Kromarader per makroblock.
    pub fn chroma_height(&self) -> usize {
        if self.chroma >= 2 { 16 } else { 8 }
    }

    /// Kromakolumner per makroblock.
    pub fn chroma_width(&self) -> usize {
        if self.chroma == 3 { 16 } else { 8 }
    }

    /// Kromat är glesare än luman och har egna sätt att kodas på. I 4:4:4
    /// kodas Cb och Cr precis som luman.
    pub fn sparse(&self) -> bool {
        matches!(self.chroma, 1 | 2)
    }
}

#[derive(Debug, Clone, Copy)]
pub struct Progress {
    /// Lumarader som är färdiga, uppifrån.
    pub rows: usize,
    /// Makroblock vars `MbInfo` är färdig, från början av listan.
    pub mbs: usize,
    pub done: bool,
    pub layout: Layout,
    /// Något i bilden saknades eller gick inte att avkoda.
    pub damaged: bool,
    /// Den senaste skadan som bilden bär på, egen eller ärvd: numret
    /// på den bild där skadan uppstod.
    pub taint: Option<u64>,
    /// Vilka fält som är avkodade och inte bara ifyllda.
    pub fields: [bool; 2],
}

pub struct Surface<P: Pixel> {
    pub geometry: Geometry,
    planes: [Shared<P>; 3],
    info: Shared<MbInfo>,
    /// Minnet som delarna ovan pekar in i. Rörs inte förrän ytan släpps.
    block: ManuallyDrop<Block>,
    progress: Mutex<Progress>,
    changed: Condvar,
    pool: Arc<Pool<P>>,
    _charge: Charge,
}

/// Minnen att använda igen, så att varje bild slipper begära nytt.
pub struct Pool<P> {
    free: Mutex<Vec<(Geometry, Block)>>,
    lent: Ledger,
    _samples: PhantomData<P>,
}

impl<P: Pixel> Pool<P> {
    pub fn new(lent: Ledger) -> Arc<Self> {
        Arc::new(Self { free: Mutex::new(Vec::new()), lent, _samples: PhantomData })
    }

    /// Högst `most` byte ligger kvar lediga. Ger hur många som är kvar.
    pub fn shrink(&self, most: usize) -> usize {
        budget::shrink(&mut self.free.lock().unwrap_or_else(|e| e.into_inner()), most, |(g, _)| g.memory::<P>())
    }
}

/// Fler än så här sparas inte.
const POOLED: usize = 24;

impl<P: Pixel> Surface<P> {
    /// En ny yta och den enda som får skriva i den.
    pub fn new(geometry: Geometry, pool: &Arc<Pool<P>>) -> Writer<P> {
        let recycled = {
            let mut free = pool.free.lock().unwrap_or_else(|e| e.into_inner());
            free.retain(|(g, _)| *g == geometry);
            free.pop()
        };
        let sizes = [0, 1, 2].map(|i| geometry.stride(i) * geometry.rows(i));
        let mbs = geometry.mbw * geometry.mbh;
        let fresh = recycled.is_none();
        let mut block = recycled.map_or_else(
            || {
                let units = |bytes: usize| bytes.div_ceil(size_of::<u128>());
                vec![0; sizes.iter().map(|n| units(n * size_of::<P>())).sum::<usize>() + units(mbs * size_of::<MbInfo>())]
            },
            |(_, block)| block,
        );
        let mut at = 0;
        let planes = sizes.map(|length| part::<P>(&mut block, &mut at, length));
        let info = part::<MbInfo>(&mut block, &mut at, mbs);
        if fresh {
            for i in 0..mbs {
                // SAFETY: platsen finns i blocket, och ingen annan har det än.
                unsafe { info.pointer.add(i).write(MbInfo::default()) };
            }
        }
        let progress =
            Progress { rows: 0, mbs: 0, done: false, layout: Layout::Frame, damaged: false, taint: None, fields: [false; 2] };
        let surface = Arc::new(Self {
            geometry,
            planes,
            info,
            block: ManuallyDrop::new(block),
            progress: Mutex::new(progress),
            changed: Condvar::new(),
            pool: pool.clone(),
            _charge: pool.lent.charge(geometry.memory::<P>()),
        });
        Writer { surface, frozen: [0; 3], info_frozen: 0, closed: false }
    }

    fn lock(&self) -> MutexGuard<'_, Progress> {
        self.progress.lock().unwrap_or_else(|e| e.into_inner())
    }

    pub fn progress(&self) -> Progress {
        *self.lock()
    }

    /// Väntar tills lumaraden `row` är färdig. Svaret är läget då.
    pub fn wait_row(&self, row: usize) -> Progress {
        let mut progress = self.lock();
        while progress.rows <= row && !progress.done {
            progress = self.changed.wait(progress).unwrap_or_else(|e| e.into_inner());
        }
        *progress
    }

    /// Väntar tills makroblock nummer `index` i listan är färdigt.
    pub fn wait_mb(&self, index: usize) -> Progress {
        let mut progress = self.lock();
        while progress.mbs <= index && !progress.done {
            progress = self.changed.wait(progress).unwrap_or_else(|e| e.into_inner());
        }
        *progress
    }

    pub fn wait_done(&self) -> Progress {
        let mut progress = self.lock();
        while !progress.done {
            progress = self.changed.wait(progress).unwrap_or_else(|e| e.into_inner());
        }
        *progress
    }

    /// Den färdiga delen av ett plan.
    pub fn plane(&self, index: usize) -> &[P] {
        self.planes[index].frozen()
    }

    /// Var ett plan börjar. Bara det som är färdigt får läsas, se `wait_row`.
    pub fn start(&self, index: usize) -> *const P {
        self.planes[index].pointer.cast_const()
    }

    /// De makroblock som är färdiga.
    pub fn info(&self) -> &[MbInfo] {
        self.info.frozen()
    }
}

impl<P: Pixel> Memory for Surface<P> {
    fn plane(&self, index: usize) -> View<'_> {
        let width = self.geometry.stride(index);
        View { samples: P::samples(self.planes[index].frozen()), stride: width, width, height: self.geometry.rows(index) }
    }
}

impl<P: Pixel> Drop for Surface<P> {
    fn drop(&mut self) {
        // SAFETY: ytan släpps, så ingen annan når delarna, och blocket tas bara här.
        let block = unsafe { ManuallyDrop::take(&mut self.block) };
        let mut free = self.pool.free.lock().unwrap_or_else(|e| e.into_inner());
        if free.len() < POOLED {
            free.push((self.geometry, block));
        }
    }
}

/// Det som går att skriva i just nu, och var i minnet det börjar.
pub struct Live<'a, T> {
    pub start: usize,
    pub data: &'a mut [T],
}

/// Rätten att skriva i en yta. Det finns bara en per yta.
pub struct Writer<P: Pixel> {
    surface: Arc<Surface<P>>,
    frozen: [usize; 3],
    info_frozen: usize,
    closed: bool,
}

impl<P: Pixel> Writer<P> {
    pub fn surface(&self) -> &Arc<Surface<P>> {
        &self.surface
    }

    /// Allt som inte är fryst: de tre planen och makroblocken.
    pub fn live(&mut self) -> ([Live<'_, P>; 3], Live<'_, MbInfo>) {
        let part = |shared: &Shared<P>, start: usize| {
            let (pointer, length) = shared.pointer();
            // SAFETY: bara den här skrivaren når det som ligger efter
            // gränsen, och `&mut self` gör lånet ensamt. Läsarna håller
            // sig före gränsen, som inte flyttas medan lånet lever.
            let data = unsafe { std::slice::from_raw_parts_mut(pointer.add(start), length - start) };
            Live { start, data }
        };
        let s = &self.surface;
        let planes = [part(&s.planes[0], self.frozen[0]), part(&s.planes[1], self.frozen[1]), part(&s.planes[2], self.frozen[2])];
        let (pointer, length) = s.info.pointer();
        // SAFETY: som ovan.
        let info = unsafe { std::slice::from_raw_parts_mut(pointer.add(self.info_frozen), length - self.info_frozen) };
        (planes, Live { start: self.info_frozen, data: info })
    }

    /// Hela ytan att läsa, också det som inte är fryst.
    #[cfg(test)]
    pub fn all(&self) -> ([&[P]; 3], &[MbInfo]) {
        let part = |shared: &Shared<P>| {
            let (pointer, length) = shared.pointer();
            // SAFETY: så länge det här lånet lever kan `live` inte
            // anropas, och ingen annan skriver.
            unsafe { std::slice::from_raw_parts(pointer.cast_const(), length) }
        };
        let s = &self.surface;
        let (pointer, length) = s.info.pointer();
        // SAFETY: som ovan.
        let info = unsafe { std::slice::from_raw_parts(pointer.cast_const(), length) };
        ([part(&s.planes[0]), part(&s.planes[1]), part(&s.planes[2])], info)
    }

    /// Hur bilden är kodad. Sätts innan något lämnas ut.
    pub fn set_layout(&mut self, layout: Layout) {
        self.surface.lock().layout = layout;
    }

    /// Lämnar ut de första `rows` lumaraderna och de första `mbs`
    /// makroblocken: de skrivs inte mer.
    pub fn publish(&mut self, rows: usize, mbs: usize) {
        let g = self.surface.geometry;
        let rows = rows.min(g.rows(0));
        let chroma_rows = match g.chroma {
            1 => rows / 2,
            2 | 3 => rows,
            _ => 0,
        };
        let mbs = mbs.min(g.mbw * g.mbh);
        for (plane, rows) in [rows, chroma_rows, chroma_rows].into_iter().enumerate() {
            self.frozen[plane] = self.frozen[plane].max(rows * g.stride(plane));
            // Aldrig bakåt, och aldrig förbi slutet: det som fryses har
            // den här tråden skrivit färdigt.
            self.surface.planes[plane].frozen.store(self.frozen[plane], Ordering::Release);
        }
        self.info_frozen = self.info_frozen.max(mbs);
        self.surface.info.frozen.store(self.info_frozen, Ordering::Release);
        let mut progress = self.surface.lock();
        progress.rows = progress.rows.max(rows);
        progress.mbs = progress.mbs.max(mbs);
        drop(progress);
        self.surface.changed.notify_all();
    }

    /// Märker bilden som skadad, eller som bärare av en äldre skada.
    pub fn taint(&mut self, damaged: bool, origin: Option<u64>) {
        let mut progress = self.surface.lock();
        progress.damaged |= damaged;
        progress.taint = progress.taint.max(origin);
    }

    pub fn set_field(&mut self, bottom: bool) {
        self.surface.lock().fields[usize::from(bottom)] = true;
    }

    /// Bilden är klar: allt lämnas ut.
    pub fn finish(mut self) {
        self.close();
    }

    fn close(&mut self) {
        let g = self.surface.geometry;
        self.publish(g.rows(0), g.mbw * g.mbh);
        self.surface.lock().done = true;
        self.surface.changed.notify_all();
        self.closed = true;
    }
}

impl<P: Pixel> Drop for Writer<P> {
    fn drop(&mut self) {
        // Den som väntar på bilden ska inte bli stående om avkodningen
        // avbröts, men bilden är då inte att lita på.
        if !self.closed {
            let mut progress = self.surface.lock();
            progress.damaged = true;
            progress.taint = Some(u64::MAX);
            drop(progress);
            self.close();
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const SMALL: Geometry = Geometry { mbw: 2, mbh: 2, chroma: 1, depth: 8 };

    #[test]
    fn det_frysta_gar_att_lasa_medan_resten_skrivs() {
        let pool = Pool::<u8>::new(Ledger::default());
        let mut writer = Surface::new(SMALL, &pool);
        let surface = writer.surface().clone();
        assert_eq!((surface.plane(0).len(), surface.info().len()), (0, 0));
        {
            let (planes, info) = writer.live();
            planes[0].data[..32 * 16].fill(7);
            planes[1].data[..16 * 8].fill(9);
            info.data[0].qp = 30;
        }
        writer.publish(16, 2);
        assert_eq!(surface.plane(0).len(), 32 * 16);
        assert_eq!(surface.plane(1).len(), 16 * 8);
        assert!(surface.plane(0).iter().all(|&p| p == 7));
        assert_eq!(surface.info().len(), 2);
        // Resten börjar där det frysta slutar.
        let reader = std::thread::spawn(move || {
            let progress = surface.wait_row(31);
            // Raden är klar. Att hela bilden är det sägs strax efter, och det väntar `wait_done` på.
            (progress.rows > 31, surface.plane(0)[32 * 16 + 5], surface.info()[3].qp)
        });
        {
            let (planes, info) = writer.live();
            assert_eq!((planes[0].start, info.start), (32 * 16, 2));
            planes[0].data[5] = 99;
            info.data[1].qp = 11;
            assert_eq!(writer.all().0[0][32 * 16 + 5], 99);
        }
        writer.finish();
        assert_eq!(reader.join().unwrap(), (true, 99, 11));
    }

    #[test]
    fn en_tappad_skrivare_slapper_dem_som_vantar() {
        let pool = Pool::<u16>::new(Ledger::default());
        let writer = Surface::new(SMALL, &pool);
        let surface = writer.surface().clone();
        let reader = std::thread::spawn(move || surface.wait_done());
        drop(writer);
        let progress = reader.join().unwrap();
        assert!(progress.done && progress.damaged && progress.taint.is_some());
        // Minnet kommer tillbaka när den sista släpper ytan.
        assert_eq!(pool.free.lock().unwrap().len(), 1);
        let again = Surface::new(SMALL, &pool);
        assert_eq!(pool.free.lock().unwrap().len(), 0);
        assert!(!again.surface().progress().done);
    }
}
