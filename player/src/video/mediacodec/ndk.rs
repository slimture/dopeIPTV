//! What is used of Android's NDK: MediaCodec and AImageReader in `libmediandk.so`. Written by
//! hand from the NDK reference. Everything is looked up when the chip is about to be used, so
//! the library can be loaded even where something is missing.
//!
//! | | From Android |
//! |---|---|
//! | AMediaCodec, AMediaFormat | 5 (21) |
//! | AImageReader, AImage | 7 (24) |
//! | AImageReader_newWithUsage, AImage_getHardwareBuffer | 8 (26) |
//! | AMediaCodec_getName, AMediaCodec_releaseName | 9 (28), can do without |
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

/// AImageCropRect. Right and bottom are outside.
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
/// AMEDIACODEC_INFO_TRY_AGAIN_LATER, _OUTPUT_FORMAT_CHANGED and _OUTPUT_BUFFERS_CHANGED.
pub const LATER: isize = -1;
pub const NEWS: [isize; 2] = [-2, -3];
/// AMEDIACODEC_ERROR_INSUFFICIENT_RESOURCE and _RECLAIMED: someone else has the chip.
pub const TAKEN: [i32; 2] = [1100, 1101];
/// AMEDIA_IMGREADER_NO_BUFFER_AVAILABLE.
pub const NO_IMAGE: i32 = -30001;
/// AIMAGE_FORMAT_YUV_420_888, and AHARDWAREBUFFER_FORMAT_YCbCr_P010.
pub const FLEXIBLE: i32 = 0x23;
pub const P010: i32 = 0x36;
/// AHARDWAREBUFFER_USAGE_CPU_READ_OFTEN and _GPU_SAMPLED_IMAGE.
pub const READ: u64 = 3;
pub const SAMPLED: u64 = 1 << 8;

type Raw = *mut c_void;

macro_rules! table {
    ($($(#[$note:meta])* $name:ident = $symbol:literal ($($arg:ty),*) $(-> $out:ty)?;)*) => {
        /// The functions in `libmediandk.so`.
        pub struct Ndk {
            $($(#[$note])* pub $name: unsafe extern "C" fn($($arg),*) $(-> $out)?,)*
            /// From Android 9.
            pub name: Option<(unsafe extern "C" fn(Raw, *mut *mut c_char) -> i32, unsafe extern "C" fn(Raw, *mut c_char))>,
            /// Threads that got stuck in a call. As long as there is one, no new decoder is opened.
            pub stuck: AtomicUsize,
            /// Formats, one bit for each, that the chip did not start decoding on an open key frame.
            pub no_open: AtomicU8,
        }

        impl Ndk {
            /// `find` gives the address of a function, or zero.
            ///
            /// # Safety
            /// What `find` gives looks as in the NDK.
            pub unsafe fn load(find: &dyn Fn(&CStr) -> *const c_void) -> Result<Arc<Self>, String> {
                // SAFETY: as stated above.
                unsafe {
                    let (name, release) = (find(c"AMediaCodec_getName"), find(c"AMediaCodec_releaseName"));
                    Ok(Arc::new(Self {
                        $($name: {
                            let found = find($symbol);
                            if found.is_null() {
                                return Err(format!("Android is too old, {} is missing", $symbol.to_string_lossy()));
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
    /// The offset is `off_t`, which in the NDK is always the same size as `long`.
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
    /// Itself waits until the chip has finished writing.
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

/// The code when it worked, otherwise the error.
pub fn check(code: i32) -> Result<(), i32> {
    if code == 0 { Ok(()) } else { Err(code) }
}

/// What the pictures come through. It is dropped when nobody has a picture from it any longer,
/// because all of them disappear with it.
pub struct Reader {
    ndk: Arc<Ndk>,
    raw: Raw,
}

// SAFETY: AImageReader and AImage have their own locks, and may be used from any thread.
unsafe impl Send for Reader {}
// SAFETY: as above.
unsafe impl Sync for Reader {}

impl Drop for Reader {
    fn drop(&mut self) {
        // SAFETY: nobody still has a picture, because every picture holds on to its reader.
        unsafe { (self.ndk.reader_delete)(self.raw) };
    }
}

impl Reader {
    pub fn new(ndk: &Arc<Ndk>, (width, height): (usize, usize), format: i32, usage: u64, images: usize) -> Result<Self, i32> {
        let mut raw = null_mut();
        // SAFETY: the result is put in `raw`.
        check(unsafe { (ndk.reader)(width as i32, height as i32, format, usage, images as i32, &mut raw) })?;
        if raw.is_null() { Err(0) } else { Ok(Self { ndk: ndk.clone(), raw }) }
    }

    /// The window the chip draws in. It belongs to the reader, and must not be released.
    pub fn window(&self) -> Result<Raw, i32> {
        let mut window = null_mut();
        // SAFETY: the reader is alive.
        check(unsafe { (self.ndk.window)(self.raw, &mut window) })?;
        if window.is_null() { Err(0) } else { Ok(window) }
    }

    /// The next picture, when it has come.
    pub fn next(self: &Arc<Self>) -> Result<Option<Image>, i32> {
        let mut raw = null_mut();
        // SAFETY: the reader is alive.
        match unsafe { (self.ndk.acquire)(self.raw, &mut raw) } {
            0 if !raw.is_null() => Ok(Some(Image { reader: self.clone(), raw })),
            NO_IMAGE => Ok(None),
            code => Err(code),
        }
    }
}

/// A picture from the reader. The chip gets it back when it is dropped.
pub struct Image {
    reader: Arc<Reader>,
    raw: Raw,
}

// SAFETY: as for the reader.
unsafe impl Send for Image {}
// SAFETY: as for the reader.
unsafe impl Sync for Image {}

impl Drop for Image {
    fn drop(&mut self) {
        // SAFETY: the picture is ours, and the reader is dropped only after it.
        unsafe { (self.reader.ndk.image_delete)(self.raw) };
    }
}

/// A plane in the computer's memory.
#[derive(Clone, Copy)]
pub struct Plane<'a> {
    pub data: &'a [u8],
    /// Bytes between the rows, and between the pixels.
    pub row: usize,
    pub pixel: usize,
}

impl Image {
    /// The dimensions of the buffer, and the part of it that is the picture.
    pub fn shape(&self) -> Result<((usize, usize), Crop), i32> {
        let ndk = &self.reader.ndk;
        let (mut width, mut height, mut crop) = (0, 0, Crop::default());
        // SAFETY: the picture is alive.
        unsafe {
            check((ndk.width)(self.raw, &mut width))?;
            check((ndk.height)(self.raw, &mut height))?;
            check((ndk.crop)(self.raw, &mut crop))?;
        }
        Ok(((width.max(0) as usize, height.max(0) as usize), crop))
    }

    /// The first time, the system locks the picture for reading, until it is dropped.
    pub fn plane(&self, index: usize) -> Result<Plane<'_>, i32> {
        let ndk = &self.reader.ndk;
        let (mut data, mut length, mut row, mut pixel) = (null_mut(), 0, 0, 0);
        // SAFETY: the picture is alive, and the plane is as long as the system says until it is
        // dropped. Nobody writes in a picture that has been fetched.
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

    /// The buffer that OpenGL can open, as long as the picture is alive.
    pub fn hardware(&self) -> Option<Raw> {
        let mut raw = null_mut();
        // SAFETY: the picture is alive.
        let code = unsafe { (self.reader.ndk.hardware)(self.raw, &mut raw) };
        (code == 0 && !raw.is_null()).then_some(raw)
    }
}

/// A decoder. Only the thread that has it touches it.
pub struct Codec {
    ndk: Arc<Ndk>,
    raw: Raw,
    started: bool,
}

impl Drop for Codec {
    fn drop(&mut self) {
        // SAFETY: the decoder is ours.
        unsafe {
            if self.started {
                (self.ndk.stop)(self.raw);
            }
            (self.ndk.delete)(self.raw);
        }
    }
}

/// The settings for a stream.
pub struct Settings<'a> {
    pub mime: &'a CStr,
    pub size: (usize, usize),
    /// A coded picture can become this large.
    pub most: usize,
    /// csd-0 and csd-1.
    pub private: [&'a [u8]; 2],
}

impl Codec {
    pub fn new(ndk: &Arc<Ndk>, mime: &CStr) -> Option<Self> {
        // SAFETY: the name ends with a zero.
        let raw = unsafe { (ndk.create)(mime.as_ptr()) };
        (!raw.is_null()).then(|| Self { ndk: ndk.clone(), raw, started: false })
    }

    /// For example "c2.qti.avc.decoder". From Android 9.
    pub fn name(&self) -> Option<String> {
        let (name, release) = self.ndk.name?;
        let mut text = null_mut();
        // SAFETY: the text is the system's, and is returned once it is read.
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
        // SAFETY: the format is ours and is released, and everything in it is copied.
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
                // Real time, and no picture may be skipped because the previous one has not been fetched.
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

    /// Forgets everything that is on its way. The next picture must be one it is possible to start
    /// at.
    pub fn flush(&mut self) -> Result<(), i32> {
        // SAFETY: the decoder is running.
        check(unsafe { (self.ndk.flush)(self.raw) })
    }

    /// Hands a picture to the chip. False when it has no room right now, and `Err(0)` when the
    /// picture is larger than its buffer.
    pub fn give(&mut self, data: &[u8], time: u64, flags: u32) -> Result<bool, i32> {
        // SAFETY: the slot is ours from when we get it until we hand it over.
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

    /// The next finished picture, if there is one.
    pub fn output(&mut self) -> Result<Output, i32> {
        let mut info = Info::default();
        // SAFETY: the decoder is running.
        match unsafe { (self.ndk.dequeue_output)(self.raw, &mut info, 0) } {
            at if at >= 0 => Ok(Output::Picture(at as usize, info)),
            LATER => Ok(Output::Nothing),
            at if NEWS.contains(&at) => Ok(Output::News),
            code => Err(code as i32),
        }
    }

    /// Sends the picture to the reader, or drops it.
    pub fn release(&mut self, at: usize, render: bool) -> Result<(), i32> {
        // SAFETY: the slot came from `output`.
        check(unsafe { (self.ndk.release_output)(self.raw, at, render) })
    }
}

pub enum Output {
    Picture(usize, Info),
    /// The format changed. Each picture says itself how it is laid out.
    News,
    Nothing,
}

/// The system's own library.
#[cfg(target_os = "android")]
pub fn system() -> Result<Arc<Ndk>, String> {
    use std::sync::LazyLock;
    static ALL: LazyLock<Result<Arc<Ndk>, String>> = LazyLock::new(|| {
        let library = crate::library::open(&[c"libmediandk.so"]).ok_or("libmediandk.so does not exist")? as usize;
        // SAFETY: the library is open, is never closed, and looks as in the NDK.
        unsafe { Ndk::load(&|name| crate::library::find(library as *mut c_void, name).map_or(std::ptr::null(), |found| found.cast_const())) }
    });
    ALL.clone()
}

/// One of the system's own properties, such as "ro.build.version.release".
#[cfg(target_os = "android")]
pub fn property(name: &CStr) -> String {
    unsafe extern "C" {
        fn __system_property_get(name: *const c_char, value: *mut c_char) -> c_int;
    }
    // PROP_VALUE_MAX is 92.
    let mut text = [0u8; 92];
    // SAFETY: the system writes at most 92 bytes, including the zero.
    unsafe { __system_property_get(name.as_ptr(), text.as_mut_ptr().cast()) };
    CStr::from_bytes_until_nul(&text).unwrap_or_default().to_string_lossy().into_owned()
}
