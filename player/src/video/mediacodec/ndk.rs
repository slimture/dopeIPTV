//! Det som används av Androids NDK: MediaCodec och AImageReader i `libmediandk.so`. Skrivet
//! för hand efter NDK:ns referens. Allt hämtas när kretsen ska användas, så biblioteket går
//! att ladda också där något saknas.
//!
//! | | Från Android |
//! |---|---|
//! | AMediaCodec, AMediaFormat | 5 (21) |
//! | AImageReader, AImage | 7 (24) |
//! | AImageReader_newWithUsage, AImage_getHardwareBuffer | 8 (26) |
//! | AMediaCodec_getName, AMediaCodec_releaseName | 9 (28), klarar sig utan |
use std::ffi::{CStr, c_char, c_int, c_long, c_void};
use std::ptr::null_mut;
use std::sync::Arc;
use std::sync::atomic::{AtomicU8, AtomicUsize};

/// AMediaCodecBufferInfo.
#[repr(C)]
#[derive(Debug, Clone, Copy, Default)]
pub struct Info {
    pub offset: i32,
    pub size: i32,
    pub time: i64,
    pub flags: u32,
}

/// AImageCropRect. Höger och nederst är utanför.
#[repr(C)]
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct Crop {
    pub left: i32,
    pub top: i32,
    pub right: i32,
    pub bottom: i32,
}

/// AMEDIACODEC_BUFFER_FLAG_END_OF_STREAM.
pub const END: u32 = 4;
/// AMEDIACODEC_INFO_TRY_AGAIN_LATER, _OUTPUT_FORMAT_CHANGED och _OUTPUT_BUFFERS_CHANGED.
pub const LATER: isize = -1;
pub const NEWS: [isize; 2] = [-2, -3];
/// AMEDIACODEC_ERROR_INSUFFICIENT_RESOURCE och _RECLAIMED: någon annan har kretsen.
pub const TAKEN: [i32; 2] = [1100, 1101];
/// AMEDIA_IMGREADER_NO_BUFFER_AVAILABLE.
pub const NO_IMAGE: i32 = -30001;
/// AIMAGE_FORMAT_YUV_420_888, och AHARDWAREBUFFER_FORMAT_YCbCr_P010.
pub const FLEXIBLE: i32 = 0x23;
pub const P010: i32 = 0x36;
/// AHARDWAREBUFFER_USAGE_CPU_READ_OFTEN och _GPU_SAMPLED_IMAGE.
pub const READ: u64 = 3;
pub const SAMPLED: u64 = 1 << 8;

type Raw = *mut c_void;

macro_rules! table {
    ($($(#[$note:meta])* $name:ident = $symbol:literal ($($arg:ty),*) $(-> $out:ty)?;)*) => {
        /// Funktionerna i `libmediandk.so`.
        pub struct Ndk {
            $($(#[$note])* pub $name: unsafe extern "C" fn($($arg),*) $(-> $out)?,)*
            /// Från Android 9.
            pub name: Option<(unsafe extern "C" fn(Raw, *mut *mut c_char) -> i32, unsafe extern "C" fn(Raw, *mut c_char))>,
            /// Trådar som fastnade i ett anrop. Så länge någon finns öppnas ingen ny avkodare.
            pub stuck: AtomicUsize,
            /// Format, en bit för varje, som kretsen inte började avkoda på en öppen nyckelbild.
            pub no_open: AtomicU8,
        }

        impl Ndk {
            /// `find` ger adressen till en funktion, eller noll.
            ///
            /// # Safety
            /// Det som `find` ger ser ut som i NDK:n.
            pub unsafe fn load(find: &dyn Fn(&CStr) -> *const c_void) -> Result<Arc<Self>, String> {
                // SAFETY: enligt ovan.
                unsafe {
                    let (name, release) = (find(c"AMediaCodec_getName"), find(c"AMediaCodec_releaseName"));
                    Ok(Arc::new(Self {
                        $($name: {
                            let found = find($symbol);
                            if found.is_null() {
                                return Err(format!("Android är för gammalt, {} saknas", $symbol.to_string_lossy()));
                            }
                            std::mem::transmute::<*const c_void, unsafe extern "C" fn($($arg),*) $(-> $out)?>(found)
                        },)*
                        name: (!name.is_null() && !release.is_null()).then(|| (
                            std::mem::transmute::<*const c_void, unsafe extern "C" fn(Raw, *mut *mut c_char) -> i32>(name),
                            std::mem::transmute::<*const c_void, unsafe extern "C" fn(Raw, *mut c_char)>(release),
                        )),
                        stuck: AtomicUsize::new(0),
                        no_open: AtomicU8::new(0),
                    }))
                }
            }
        }
    };
}

table! {
    create = c"AMediaCodec_createDecoderByType"(*const c_char) -> Raw;
    delete = c"AMediaCodec_delete"(Raw) -> i32;
    configure = c"AMediaCodec_configure"(Raw, Raw, Raw, Raw, u32) -> i32;
    start = c"AMediaCodec_start"(Raw) -> i32;
    stop = c"AMediaCodec_stop"(Raw) -> i32;
    flush = c"AMediaCodec_flush"(Raw) -> i32;
    dequeue_input = c"AMediaCodec_dequeueInputBuffer"(Raw, i64) -> isize;
    input = c"AMediaCodec_getInputBuffer"(Raw, usize, *mut usize) -> *mut u8;
    /// Läget är `off_t`, som i NDK:n alltid är lika stort som `long`.
    queue_input = c"AMediaCodec_queueInputBuffer"(Raw, usize, c_long, usize, u64, u32) -> i32;
    dequeue_output = c"AMediaCodec_dequeueOutputBuffer"(Raw, *mut Info, i64) -> isize;
    release_output = c"AMediaCodec_releaseOutputBuffer"(Raw, usize, bool) -> i32;
    format = c"AMediaFormat_new"() -> Raw;
    format_delete = c"AMediaFormat_delete"(Raw) -> i32;
    format_number = c"AMediaFormat_setInt32"(Raw, *const c_char, i32);
    format_text = c"AMediaFormat_setString"(Raw, *const c_char, *const c_char);
    format_bytes = c"AMediaFormat_setBuffer"(Raw, *const c_char, *const c_void, usize);
    reader = c"AImageReader_newWithUsage"(i32, i32, i32, u64, i32, *mut Raw) -> i32;
    reader_delete = c"AImageReader_delete"(Raw);
    window = c"AImageReader_getWindow"(Raw, *mut Raw) -> i32;
    /// Väntar själv in att kretsen har skrivit färdigt.
    acquire = c"AImageReader_acquireNextImage"(Raw, *mut Raw) -> i32;
    image_delete = c"AImage_delete"(Raw);
    width = c"AImage_getWidth"(Raw, *mut i32) -> i32;
    height = c"AImage_getHeight"(Raw, *mut i32) -> i32;
    crop = c"AImage_getCropRect"(Raw, *mut Crop) -> i32;
    data = c"AImage_getPlaneData"(Raw, c_int, *mut *mut u8, *mut c_int) -> i32;
    row_stride = c"AImage_getPlaneRowStride"(Raw, c_int, *mut i32) -> i32;
    pixel_stride = c"AImage_getPlanePixelStride"(Raw, c_int, *mut i32) -> i32;
    hardware = c"AImage_getHardwareBuffer"(Raw, *mut Raw) -> i32;
}

/// Koden när det gick, annars felet.
pub fn check(code: i32) -> Result<(), i32> {
    if code == 0 { Ok(()) } else { Err(code) }
}

/// Det som bilderna kommer genom. Den släpps när ingen längre har en bild ur den, för med
/// den försvinner alla.
pub struct Reader {
    ndk: Arc<Ndk>,
    raw: Raw,
}

// SAFETY: AImageReader och AImage har egna lås, och får användas från vilken tråd som helst.
unsafe impl Send for Reader {}
// SAFETY: som ovan.
unsafe impl Sync for Reader {}

impl Drop for Reader {
    fn drop(&mut self) {
        // SAFETY: ingen har kvar en bild, för varje bild håller i sin läsare.
        unsafe { (self.ndk.reader_delete)(self.raw) };
    }
}

impl Reader {
    pub fn new(ndk: &Arc<Ndk>, (width, height): (usize, usize), format: i32, usage: u64, images: usize) -> Result<Self, i32> {
        let mut raw = null_mut();
        // SAFETY: svaret läggs i `raw`.
        check(unsafe { (ndk.reader)(width as i32, height as i32, format, usage, images as i32, &mut raw) })?;
        if raw.is_null() { Err(0) } else { Ok(Self { ndk: ndk.clone(), raw }) }
    }

    /// Fönstret som kretsen ritar i. Det är läsarens, och ska inte släppas.
    pub fn window(&self) -> Result<Raw, i32> {
        let mut window = null_mut();
        // SAFETY: läsaren lever.
        check(unsafe { (self.ndk.window)(self.raw, &mut window) })?;
        if window.is_null() { Err(0) } else { Ok(window) }
    }

    /// Nästa bild, när den har kommit.
    pub fn next(self: &Arc<Self>) -> Result<Option<Image>, i32> {
        let mut raw = null_mut();
        // SAFETY: läsaren lever.
        match unsafe { (self.ndk.acquire)(self.raw, &mut raw) } {
            0 if !raw.is_null() => Ok(Some(Image { reader: self.clone(), raw })),
            NO_IMAGE => Ok(None),
            code => Err(code),
        }
    }
}

/// En bild ur läsaren. Kretsen får tillbaka den när den släpps.
pub struct Image {
    reader: Arc<Reader>,
    raw: Raw,
}

// SAFETY: som för läsaren.
unsafe impl Send for Image {}
// SAFETY: som för läsaren.
unsafe impl Sync for Image {}

impl Drop for Image {
    fn drop(&mut self) {
        // SAFETY: bilden är vår, och läsaren släpps först efter den.
        unsafe { (self.reader.ndk.image_delete)(self.raw) };
    }
}

/// Ett plan i datorns minne.
#[derive(Clone, Copy)]
pub struct Plane<'a> {
    pub data: &'a [u8],
    /// Byte mellan raderna, och mellan punkterna.
    pub row: usize,
    pub pixel: usize,
}

impl Image {
    /// Buffertens mått, och delen av den som är bilden.
    pub fn shape(&self) -> Result<((usize, usize), Crop), i32> {
        let ndk = &self.reader.ndk;
        let (mut width, mut height, mut crop) = (0, 0, Crop::default());
        // SAFETY: bilden lever.
        unsafe {
            check((ndk.width)(self.raw, &mut width))?;
            check((ndk.height)(self.raw, &mut height))?;
            check((ndk.crop)(self.raw, &mut crop))?;
        }
        Ok(((width.max(0) as usize, height.max(0) as usize), crop))
    }

    /// Första gången låser systemet bilden för läsning, tills den släpps.
    pub fn plane(&self, index: usize) -> Result<Plane<'_>, i32> {
        let ndk = &self.reader.ndk;
        let (mut data, mut length, mut row, mut pixel) = (null_mut(), 0, 0, 0);
        // SAFETY: bilden lever, och planet är så långt som systemet säger tills den släpps.
        // Ingen skriver i en bild som är hämtad.
        unsafe {
            check((ndk.data)(self.raw, index as c_int, &mut data, &mut length))?;
            check((ndk.row_stride)(self.raw, index as c_int, &mut row))?;
            check((ndk.pixel_stride)(self.raw, index as c_int, &mut pixel))?;
            if data.is_null() || length <= 0 || row <= 0 || pixel <= 0 {
                return Err(0);
            }
            Ok(Plane { data: std::slice::from_raw_parts(data, length as usize), row: row as usize, pixel: pixel as usize })
        }
    }

    /// Bufferten som OpenGL kan öppna, så länge bilden lever.
    pub fn hardware(&self) -> Option<Raw> {
        let mut raw = null_mut();
        // SAFETY: bilden lever.
        let code = unsafe { (self.reader.ndk.hardware)(self.raw, &mut raw) };
        (code == 0 && !raw.is_null()).then_some(raw)
    }
}

/// En avkodare. Bara tråden som har den rör den.
pub struct Codec {
    ndk: Arc<Ndk>,
    raw: Raw,
    started: bool,
}

impl Drop for Codec {
    fn drop(&mut self) {
        // SAFETY: avkodaren är vår.
        unsafe {
            if self.started {
                (self.ndk.stop)(self.raw);
            }
            (self.ndk.delete)(self.raw);
        }
    }
}

/// Inställningarna för en ström.
pub struct Settings<'a> {
    pub mime: &'a CStr,
    pub size: (usize, usize),
    /// Så stor kan en kodad bild bli.
    pub most: usize,
    /// csd-0 och csd-1.
    pub private: [&'a [u8]; 2],
}

impl Codec {
    pub fn new(ndk: &Arc<Ndk>, mime: &CStr) -> Option<Self> {
        // SAFETY: namnet slutar med en nolla.
        let raw = unsafe { (ndk.create)(mime.as_ptr()) };
        (!raw.is_null()).then(|| Self { ndk: ndk.clone(), raw, started: false })
    }

    /// Till exempel "c2.qti.avc.decoder". Från Android 9.
    pub fn name(&self) -> Option<String> {
        let (name, release) = self.ndk.name?;
        let mut text = null_mut();
        // SAFETY: texten är systemets, och lämnas tillbaka när den är läst.
        unsafe {
            if name(self.raw, &mut text) != 0 || text.is_null() {
                return None;
            }
            let copy = CStr::from_ptr(text).to_string_lossy().into_owned();
            release(self.raw, text);
            Some(copy)
        }
    }

    pub fn start(&mut self, settings: &Settings, window: Raw) -> Result<(), i32> {
        let ndk = &self.ndk;
        // SAFETY: formatet är vårt och släpps, och allt i det kopieras.
        unsafe {
            let format = (ndk.format)();
            if format.is_null() {
                return Err(0);
            }
            (ndk.format_text)(format, c"mime".as_ptr(), settings.mime.as_ptr());
            let numbers = [
                (c"width", settings.size.0),
                (c"height", settings.size.1),
                (c"max-input-size", settings.most),
                // Realtid, och ingen bild får hoppas över för att den förra inte är hämtad.
                (c"priority", 0),
                (c"allow-frame-drop", 0),
            ];
            for (key, value) in numbers {
                (ndk.format_number)(format, key.as_ptr(), value as i32);
            }
            for (key, data) in [c"csd-0", c"csd-1"].into_iter().zip(settings.private).filter(|(_, data)| !data.is_empty()) {
                (ndk.format_bytes)(format, key.as_ptr(), data.as_ptr().cast(), data.len());
            }
            let code = (ndk.configure)(self.raw, format, window, null_mut(), 0);
            (ndk.format_delete)(format);
            check(code)?;
            check((ndk.start)(self.raw))?;
        }
        self.started = true;
        Ok(())
    }

    /// Glömmer allt som är på väg. Nästa bild måste gå att börja på.
    pub fn flush(&mut self) -> Result<(), i32> {
        // SAFETY: avkodaren är i gång.
        check(unsafe { (self.ndk.flush)(self.raw) })
    }

    /// Lämnar en bild till kretsen. Falskt när den inte har plats just nu, och `Err(0)` när
    /// bilden är större än dess buffert.
    pub fn give(&mut self, data: &[u8], time: u64, flags: u32) -> Result<bool, i32> {
        // SAFETY: platsen är vår från det att vi får den tills vi lämnar den.
        unsafe {
            let at = (self.ndk.dequeue_input)(self.raw, 0);
            if at < 0 {
                return if at == LATER { Ok(false) } else { Err(at as i32) };
            }
            let mut room = 0;
            let to = (self.ndk.input)(self.raw, at as usize, &mut room);
            if !data.is_empty() {
                if to.is_null() || room < data.len() {
                    return Err(0);
                }
                to.copy_from_nonoverlapping(data.as_ptr(), data.len());
            }
            check((self.ndk.queue_input)(self.raw, at as usize, 0, data.len(), time, flags))?;
        }
        Ok(true)
    }

    /// Nästa färdiga bild, om det finns någon.
    pub fn output(&mut self) -> Result<Output, i32> {
        let mut info = Info::default();
        // SAFETY: avkodaren är i gång.
        match unsafe { (self.ndk.dequeue_output)(self.raw, &mut info, 0) } {
            at if at >= 0 => Ok(Output::Picture(at as usize, info)),
            LATER => Ok(Output::Nothing),
            at if NEWS.contains(&at) => Ok(Output::News),
            code => Err(code as i32),
        }
    }

    /// Skickar bilden till läsaren, eller släpper den.
    pub fn release(&mut self, at: usize, render: bool) -> Result<(), i32> {
        // SAFETY: platsen kom ur `output`.
        check(unsafe { (self.ndk.release_output)(self.raw, at, render) })
    }
}

pub enum Output {
    Picture(usize, Info),
    /// Formatet ändrades. Varje bild säger själv hur den ligger.
    News,
    Nothing,
}

/// Systemets eget bibliotek.
#[cfg(target_os = "android")]
pub fn system() -> Result<Arc<Ndk>, String> {
    use std::sync::LazyLock;
    static ALL: LazyLock<Result<Arc<Ndk>, String>> = LazyLock::new(|| {
        let library = crate::library::open(&[c"libmediandk.so"]).ok_or("libmediandk.so finns inte")? as usize;
        // SAFETY: biblioteket är öppet, stängs aldrig, och ser ut som i NDK:n.
        unsafe { Ndk::load(&|name| crate::library::find(library as *mut c_void, name).map_or(std::ptr::null(), |found| found.cast_const())) }
    });
    ALL.clone()
}

/// En av systemets egna uppgifter, som "ro.build.version.release".
#[cfg(target_os = "android")]
pub fn property(name: &CStr) -> String {
    unsafe extern "C" {
        fn __system_property_get(name: *const c_char, value: *mut c_char) -> c_int;
    }
    // PROP_VALUE_MAX är 92.
    let mut text = [0u8; 92];
    // SAFETY: systemet skriver högst 92 byte, med nollan.
    unsafe { __system_property_get(name.as_ptr(), text.as_mut_ptr().cast()) };
    CStr::from_bytes_until_nul(&text).unwrap_or_default().to_string_lossy().into_owned()
}
