//! Ytor från VA-API som OpenGL ritar som de är, utan datorns minne.
//!
//! Drivrutinen lämnar ut ytans minne som DMA-BUF:ar (`vaExportSurfaceHandle`), och den som ritar
//! tar in dem genom EGL (src/gl/dmabuf.rs). Bilden kopieras inte ens på kortet: OpenGL får läsa
//! den medan avkodaren har den som referens, och lånet i `card/loan.rs` ser till att ytan inte
//! får en ny bild så länge. Ytan lämnas ut på nytt för varje bild, för en drivrutin kan byta
//! minnet bakom den.
use std::any::Any;
use std::os::fd::{FromRawFd, OwnedFd};
use std::sync::{Mutex, OnceLock};

use crate::video::card::loan::Loan;
use crate::video::card::surfaces::lock;
use crate::video::{Card, Memory, Pixels, View};

/// Kortet, så som både VA-API och EGL kan säga det.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Key(String);

impl Key {
    /// Ur en fil i /dev/dri. Samma kort har en fil för skärmen och en för att räkna, och båda
    /// pekar på samma enhet i systemet.
    pub fn new(path: &str) -> Self {
        let name = path.rsplit('/').next().unwrap_or(path);
        let found = std::fs::canonicalize(format!("/sys/class/drm/{name}/device"));
        Self(found.map_or_else(|_| path.into(), |found| found.to_string_lossy().into_owned()))
    }
}

struct Entry {
    id: u64,
    key: Key,
    /// Tar emot åtta bitar, och tio.
    able: [bool; 2],
}

/// De som ritar just nu. Utan dem går bilderna genom minnet.
static VIEWERS: Mutex<Vec<Entry>> = Mutex::new(Vec::new());
/// Varför den som ritar inte kunde ta emot, senast det hände.
static REFUSED: Mutex<Option<&str>> = Mutex::new(None);

pub fn refuse(why: &'static str) {
    *lock(&REFUSED) = Some(why);
}

/// Någon som kan rita ytor från det här kortet, så länge den här finns.
pub struct Viewer(u64);

impl Viewer {
    pub fn new(key: Key) -> Self {
        static NEXT: Mutex<u64> = Mutex::new(0);
        let id = {
            let mut next = lock(&NEXT);
            *next += 1;
            *next
        };
        *lock(&REFUSED) = None;
        lock(&VIEWERS).push(Entry { id, key, able: [true; 2] });
        Self(id)
    }

    /// OpenGL tog inte emot en yta med åtta eller tio bitar. Då kommer inga fler sådana.
    pub fn unable(&self, deep: bool, why: &'static str) {
        refuse(why);
        if let Some(entry) = lock(&VIEWERS).iter_mut().find(|entry| entry.id == self.0) {
            entry.able[usize::from(deep)] = false;
        }
    }
}

impl Drop for Viewer {
    fn drop(&mut self) {
        lock(&VIEWERS).retain(|entry| entry.id != self.0);
    }
}

/// Varför ingen kan rita en yta från det här kortet just nu.
pub fn hinder(key: &Key, deep: bool, (x, y, ..): (u32, u32, u32, u32)) -> Option<&'static str> {
    if (x, y) != (0, 0) {
        return Some("bilden börjar inte i ytans hörn");
    }
    let viewers = lock(&VIEWERS);
    let here = |entry: &&Entry| entry.key == *key;
    if viewers.iter().filter(here).any(|entry| entry.able[usize::from(deep)]) {
        return None;
    }
    let why = *lock(&REFUSED);
    Some(match viewers.iter().find(here) {
        Some(_) => why.unwrap_or("OpenGL tog inte emot ytan"),
        None if viewers.is_empty() => why.unwrap_or("OpenGL har inte börjat rita"),
        None => "OpenGL ritar på ett annat kort",
    })
}

/// VADRMPRIMESurfaceDescriptor, ur libvas va_drmcommon.h (MIT).
#[repr(C)]
#[derive(Debug, Clone, Copy)]
pub struct Descriptor {
    pub fourcc: u32,
    pub width: u32,
    pub height: u32,
    pub num_objects: u32,
    pub objects: [Object; 4],
    pub num_layers: u32,
    pub layers: [Layer; 4],
}

#[repr(C)]
#[derive(Debug, Clone, Copy)]
pub struct Object {
    pub fd: i32,
    pub size: u32,
    pub modifier: u64,
}

#[repr(C)]
#[derive(Debug, Clone, Copy, Default)]
pub struct Layer {
    pub format: u32,
    pub num_planes: u32,
    pub object: [u32; 4],
    pub offset: [u32; 4],
    pub pitch: [u32; 4],
}

const _: () = {
    use std::mem::offset_of;
    assert!(size_of::<Object>() == 16 && size_of::<Layer>() == 56 && size_of::<Descriptor>() == 312);
    assert!(offset_of!(Descriptor, objects) == 16 && offset_of!(Descriptor, num_layers) == 80 && offset_of!(Descriptor, layers) == 84);
};

impl Default for Descriptor {
    fn default() -> Self {
        let none = Object { fd: -1, size: 0, modifier: INVALID };
        Self { fourcc: 0, width: 0, height: 0, num_objects: 0, objects: [none; 4], num_layers: 0, layers: [Layer::default(); 4] }
    }
}

/// DRM_FORMAT_MOD_INVALID: drivrutinen säger inte hur minnet ligger, och den som tar emot vet själv.
pub const INVALID: u64 = 0x00ff_ffff_ffff_ffff;
/// DRM_FORMAT_R8 och GR88, och för tio bitar R16 och GR1616 (drm_fourcc.h).
pub const FORMATS: [[u32; 2]; 2] =
    [[u32::from_le_bytes(*b"R8  "), u32::from_le_bytes(*b"GR88")], [u32::from_le_bytes(*b"R16 "), u32::from_le_bytes(*b"GR32")]];

/// DRM_FORMAT_RG88 och RG1616. NVIDIA:s VA-API säger så om samma ordning på färgerna, och deras
/// EGL tar bara emot dem med det namnet.
const SWAPPED: [u32; 2] = [u32::from_le_bytes(*b"RG88"), u32::from_le_bytes(*b"RG32")];

/// Ett av minnena som ett plan ligger i: numret i `Frame::objects`, början, och längden på en rad.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Part {
    pub object: usize,
    pub offset: u32,
    pub pitch: u32,
}

/// En utlämnad yta. Filerna stängs när den släpps.
pub struct Frame {
    /// Den synliga delen, som börjar i ytans hörn.
    pub width: u32,
    pub height: u32,
    pub deep: bool,
    /// Planens format, som drivrutinen säger dem.
    pub formats: [u32; 2],
    pub objects: Vec<(OwnedFd, u64)>,
    /// Ljusstyrkan, och de två färgerna om vartannat. Ett plan kan ha mer än en del, som när
    /// kortet har uppgifter om packningen för sig.
    pub sheets: [Vec<Part>; 2],
}

impl Frame {
    /// Tar över filerna i `d`, också när den inte går att använda.
    ///
    /// # Safety
    /// `d` är ifylld av `vaExportSurfaceHandle`, och ingen annan stänger dess filer.
    pub unsafe fn take(d: &Descriptor, (width, height): (u32, u32), deep: bool) -> Result<Self, &'static str> {
        let objects: Vec<_> = d.objects.iter().take(d.num_objects as usize).filter(|o| o.fd >= 0)
            // SAFETY: enligt ovan.
            .map(|o| (unsafe { OwnedFd::from_raw_fd(o.fd) }, o.modifier)).collect();
        const ODD: &str = "ytan ligger på ett sätt som vi inte kan rita";
        if objects.is_empty() || objects.len() != d.num_objects as usize || d.num_layers != 2 || width > d.width || height > d.height {
            return Err(ODD);
        }
        let mut sheets = [Vec::new(), Vec::new()];
        for (n, sheet) in sheets.iter_mut().enumerate() {
            let layer = &d.layers[n];
            let known = layer.format == FORMATS[usize::from(deep)][n] || n == 1 && layer.format == SWAPPED[usize::from(deep)];
            if !known || !(1..=4).contains(&layer.num_planes) {
                return Err(ODD);
            }
            for plane in 0..layer.num_planes as usize {
                let part = Part { object: layer.object[plane] as usize, offset: layer.offset[plane], pitch: layer.pitch[plane] };
                // EGL tar talen som heltal med tecken.
                if part.object >= objects.len() || i32::try_from(part.offset).is_err() || i32::try_from(part.pitch).is_err() {
                    return Err(ODD);
                }
                sheet.push(part);
            }
            let first = sheet[0];
            let row = u64::from(width) * if deep { 2 } else { 1 };
            let end = u64::from(first.offset) + u64::from((height >> n).saturating_sub(1)) * u64::from(first.pitch) + row;
            // Bara när raderna ligger i ordning vet vi var planet slutar.
            let linear = objects[first.object].1 == 0;
            if u64::from(first.pitch) < row || linear && end > u64::from(d.objects[first.object].size) {
                return Err(ODD);
            }
        }
        Ok(Self { width, height, deep, formats: [0, 1].map(|n: usize| d.layers[n].format), objects, sheets })
    }
}

/// En bild som ligger på en utlånad yta. Den hämtas till datorns minne om någon vill läsa den.
pub struct Surface {
    // Före lånet, så att filerna är stängda när avkodaren får tillbaka ytan.
    pub frame: Frame,
    loan: Loan,
    memory: OnceLock<Pixels>,
}

impl Surface {
    pub fn new(frame: Frame, loan: Loan) -> Self {
        Self { frame, loan, memory: OnceLock::new() }
    }
}

impl Memory for Surface {
    fn plane(&self, index: usize) -> View<'_> {
        match self.memory.get_or_init(|| self.loan.pixels()) {
            Pixels::Memory { owner, .. } => owner.plane(index),
            Pixels::Card { owner, .. } => owner.plane(index),
        }
    }
}

impl Card for Surface {
    fn any(&self) -> &dyn Any {
        self
    }

    fn spare(&self) -> usize {
        self.loan.spare()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::fd::{AsRawFd, IntoRawFd};

    /// En riktig fil för varje minne, och vad den heter så att det syns om den stängs.
    fn yta(deep: bool, objects: usize) -> (Descriptor, Vec<std::fs::File>) {
        let mut d = Descriptor { width: 1920, height: 1088, num_objects: objects as u32, num_layers: 2, ..Default::default() };
        let mut ends = Vec::new();
        for object in &mut d.objects[..objects] {
            let (end, file) = std::io::pipe().unwrap();
            // SAFETY: filen är vår.
            ends.push(unsafe { std::fs::File::from_raw_fd(end.into_raw_fd()) });
            *object = Object { fd: file.into_raw_fd(), size: 4096 * 1632, modifier: 0 };
        }
        for (n, layer) in d.layers[..2].iter_mut().enumerate() {
            let object = n.min(objects - 1);
            *layer = Layer { format: FORMATS[usize::from(deep)][n], num_planes: 1, object: [object as u32, 0, 0, 0], offset: [if object < n { 4096 * 1088 } else { 0 }, 0, 0, 0], pitch: [4096, 0, 0, 0] };
        }
        (d, ends)
    }

    /// Andra änden av varje rör är stängd: då tar läsningen slut i stället för att vänta.
    fn stangda(ends: Vec<std::fs::File>) {
        use std::io::Read;
        for mut end in ends {
            assert_eq!(end.read(&mut [0; 1]).unwrap(), 0);
        }
    }

    #[test]
    fn ytan_lases_ratt_och_filerna_stangs_alltid() {
        for (deep, objects) in [(false, 1), (false, 2), (true, 1), (true, 2)] {
            let (d, ends) = yta(deep, objects);
            // SAFETY: filerna är gjorda nyss, här och nedan.
            let frame = unsafe { Frame::take(&d, (1920, 1080), deep) }.unwrap_or_else(|why| panic!("{why}"));
            assert_eq!((frame.objects.len(), frame.objects[0].0.as_raw_fd()), (objects, d.objects[0].fd));
            assert_eq!(frame.sheets[1], [Part { object: objects - 1, offset: if objects == 1 { 4096 * 1088 } else { 0 }, pitch: 4096 }]);
            drop(frame);
            stangda(ends);
        }
        type Change = fn(&mut Descriptor);
        let wrong: [(&str, Change); 10] = [
            ("ett lager", |d| d.num_layers = 1),
            ("fel format", |d| d.layers[1].format = FORMATS[1][1]),
            ("inga delar", |d| d.layers[0].num_planes = 0),
            ("för många delar", |d| d.layers[0].num_planes = 5),
            ("ett minne som inte finns", |d| d.layers[1].object[0] = 2),
            ("för korta rader", |d| d.layers[0].pitch[0] = 1900),
            ("för litet minne", |d| d.objects[1].size = 4096 * 539),
            ("för liten yta", |d| d.height = 1072),
            ("början utanför talen", |d| d.layers[1].offset[0] = 1 << 31),
            ("en del till utanför talen", |d| (d.layers[1].num_planes, d.layers[1].pitch[1]) = (2, u32::MAX)),
        ];
        for (what, change) in wrong {
            let (mut d, ends) = yta(false, 2);
            change(&mut d);
            // SAFETY: som ovan.
            assert!(unsafe { Frame::take(&d, (1920, 1080), false) }.is_err(), "{what}");
            stangda(ends);
        }
        // Så säger NVIDIA:s drivrutin, och namnet går vidare till EGL.
        for deep in [false, true] {
            let (mut d, ends) = yta(deep, 2);
            d.layers[1].format = SWAPPED[usize::from(deep)];
            // SAFETY: som ovan.
            let frame = unsafe { Frame::take(&d, (1920, 1080), deep) }.unwrap_or_else(|why| panic!("{why}"));
            assert_eq!(frame.formats, [FORMATS[usize::from(deep)][0], SWAPPED[usize::from(deep)]]);
            drop(frame);
            stangda(ends);
        }
        // SAFETY: inga filer alls.
        assert!(unsafe { Frame::take(&Descriptor::default(), (16, 16), false) }.is_err());
    }

    #[test]
    fn bara_den_som_ritar_pa_samma_kort_far_ytan() {
        let whole = (0, 0, 16, 16);
        let (one, other) = (Key::new("/dev/dri/prov-ett"), Key::new("/dev/dri/prov-två"));
        let viewer = Viewer::new(one.clone());
        assert_eq!(hinder(&one, false, whole), None);
        assert_eq!(hinder(&other, false, whole), Some("OpenGL ritar på ett annat kort"));
        assert_eq!(hinder(&one, false, (2, 0, 16, 16)), Some("bilden börjar inte i ytans hörn"));
        viewer.unable(true, "nej tack");
        assert_eq!((hinder(&one, true, whole), hinder(&one, false, whole)), (Some("nej tack"), None));
        drop(viewer);
        assert_eq!(hinder(&one, false, whole), Some("nej tack"));
        drop(Viewer::new(other));
        assert_eq!(hinder(&one, false, whole), Some("OpenGL har inte börjat rita"));
    }
}
