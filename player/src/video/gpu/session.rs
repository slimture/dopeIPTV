//! En ström på kortet: sessionen, bildminnet och trådarna mellan köerna.
//!
//! Varje bild blir två inlämningar: kön som avkodar skriver bilden, och kön
//! som kopierar lägger den i vanligt minne. Var kö räknar upp sin egen
//! tidslinje, och en tråd väntar på dem i tur och ordning.
use std::ffi::c_void;
use std::ptr::{null, null_mut};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::mpsc::{Receiver, Sender, channel};
use std::sync::{Arc, Condvar, Mutex};
use std::time::Duration;

use super::device::{Caps, Device, Profile, Res, USAGE_BOTH, USAGE_DPB, USAGE_OUT, lock};
use super::params::{Av1Info, Vp9Info};
use super::share::{Loader, Pool, Surface};
use super::vk::*;
use crate::video::card::{Codec, Fault, Reply};
use crate::video::{Pixels, Plane};

/// Så länge får kortet hålla på med en bild innan vi ger upp det.
const PATIENCE: Duration = Duration::from_secs(2);
/// Bilder på väg genom var kö.
const FLIGHT: usize = 6;
/// Bilder att visa ur, när kortet inte kan visa ur bildminnet.
const OUTPUTS: usize = 3;

/// Bilden ur kortets minne, där Cb och Cr ligger om vartannat.
fn planes(data: &[u8], width: usize, height: usize, deep: bool) -> Pixels {
    let (luma, chroma) = data.split_at(width * height * if deep { 2 } else { 1 });
    let half = width / 2;
    if !deep {
        let split = |n: usize| chroma.iter().skip(n).step_by(2).copied().collect();
        return [Plane { data: luma.to_vec(), stride: width }, Plane { data: split(0), stride: half }, Plane { data: split(1), stride: half }].into();
    }
    // Tio bitar ligger överst i sexton. Båda färgerna på en gång, rad för rad:
    // det går på halva tiden mot en i taget.
    let read = |pair: &[u8]| u16::from_le_bytes([pair[0], pair[1]]) >> 6;
    let mut colours = [vec![0; half * height / 2], vec![0; half * height / 2]];
    let [cb, cr] = &mut colours;
    for ((row, cb), cr) in chroma.chunks_exact(width * 2).zip(cb.chunks_exact_mut(half)).zip(cr.chunks_exact_mut(half)) {
        for ((both, cb), cr) in row.chunks_exact(4).zip(cb).zip(cr) {
            (*cb, *cr) = (read(both), read(&both[2..]));
        }
    }
    let [cb, cr] = colours;
    [Plane { data: luma.chunks_exact(2).map(read).collect(), stride: width }, Plane { data: cb, stride: half }, Plane { data: cr, stride: half }].into()
}

/// Så många byte tar en bild.
pub(super) fn bytes(width: u32, height: u32, deep: bool) -> u64 {
    u64::from(width) * u64::from(height) * 3 / 2 * if deep { 2 } else { 1 }
}

/// Varför kortet inte går att använda mer.
#[derive(Default)]
struct Trouble(Mutex<Option<Fault>>);

impl Trouble {
    fn get(&self) -> Option<Fault> {
        lock(&self.0).clone()
    }

    fn report(&self, why: Fault) {
        lock(&self.0).get_or_insert(why);
    }
}

pub(super) struct Buffer {
    pub handle: VkBuffer,
    memory: VkDeviceMemory,
    data: *mut u8,
    size: u64,
    /// Processorn måste be om att få se det som kortet skrev.
    stale: bool,
}

struct Encoder {
    commands: VkCommandBuffer,
    stream: Buffer,
    query: u32,
}

struct Copier {
    commands: VkCommandBuffer,
    pixels: Buffer,
}

// SAFETY: minnet som `data` pekar på ägs av den som har bufferten.
unsafe impl Send for Buffer {}

enum Task {
    Decode(u64, Encoder, Arc<AtomicBool>),
    /// Till minnet, eller till en bild som ritas från kortet.
    Copy(u64, Copier, Option<Surface>, Arc<AtomicBool>, Reply),
}

/// Det som finns så länge något av det kan användas av kortet.
pub(super) struct Shared {
    pub device: Arc<Device>,
    pub width: u32,
    pub height: u32,
    pub deep: bool,
    session: VkVideoSessionKHR,
    pools: [VkCommandPool; 2],
    queries: VkQueryPool,
    /// Tidslinjerna för avkodning och för kopiering.
    decoded: VkSemaphore,
    copied: VkSemaphore,
    /// Så långt har tråden sett att avkodningen är klar.
    passed: AtomicU64,
    encoders: Mutex<Vec<Encoder>>,
    copiers: Mutex<Vec<Copier>>,
    /// Något kom tillbaka till `encoders`, och till `copiers`. En var, för macOS
    /// tillåter inte att samma används med två lås.
    returned: [Condvar; 2],
    parameters: Mutex<Vec<VkVideoSessionParametersKHR>>,
    images: Mutex<Vec<(VkImage, VkDeviceMemory, Vec<VkImageView>)>>,
    memory: Mutex<Vec<VkDeviceMemory>>,
    /// Bilder som ritas från kortet, och det som hämtar dem när någon läser.
    pub pool: Mutex<Pool>,
    pub loader: Mutex<Option<Loader>>,
    trouble: Trouble,
    /// Kortet blev aldrig klart: låt allt vara hellre än att riva det.
    stuck: AtomicBool,
}

impl Shared {
    /// Avkodning och kopiering går i samma kö. Då säger vi också i barriärerna
    /// vad som kom före, fast semaforerna redan gör det.
    fn one_queue(&self) -> bool {
        self.device.decode_family == self.device.copy_family
    }

    pub fn wait(&self, semaphore: VkSemaphore, value: u64) -> Res<()> {
        let info = VkSemaphoreWaitInfo { semaphoreCount: 1, pSemaphores: &semaphore, pValues: &value, ..Default::default() };
        // SAFETY: semaforen lever lika länge som vi.
        let result = unsafe { (self.device.f.vkWaitSemaphores)(self.device.handle, &info, PATIENCE.as_nanos() as u64) };
        if result == VK_TIMEOUT {
            self.stuck.store(true, Ordering::Relaxed);
            self.device.hang();
            return Err(Fault::Gone("kortet svarar inte".into()));
        }
        self.device.check("vkWaitSemaphores", result)
    }

    /// Gick bilden att avkoda, enligt kortet?
    fn sound(&self, query: u32) -> bool {
        let mut status = 0i32;
        let out = (&raw mut status).cast();
        // SAFETY: frågan är avslutad i bilden som nyss blev klar.
        let result = unsafe { (self.device.f.vkGetQueryPoolResults)(self.device.handle, self.queries, query, 1, 4, out, 4, VK_QUERY_RESULT_WITH_STATUS_BIT_KHR) };
        result != VK_SUCCESS || status >= 0
    }

    pub fn deliver(&self, pixels: &Buffer) -> Res<Pixels> {
        if pixels.stale {
            let range = VkMappedMemoryRange { memory: pixels.memory, size: VK_WHOLE_SIZE, ..Default::default() };
            // SAFETY: minnet är öppet så länge bufferten finns.
            let result = unsafe { (self.device.f.vkInvalidateMappedMemoryRanges)(self.device.handle, 1, &range) };
            self.device.check("vkInvalidateMappedMemoryRanges", result)?;
        }
        // SAFETY: kortet är klart med bufferten, och den är minst så stor.
        let data = unsafe { std::slice::from_raw_parts(pixels.data, bytes(self.width, self.height, self.deep) as usize) };
        Ok(planes(data, self.width as usize, self.height as usize, self.deep))
    }

    /// Tar emot det som kortet blir klart med.
    fn serve(&self, tasks: Receiver<Task>) {
        for task in tasks {
            let semaphore = if matches!(task, Task::Decode(..)) { self.decoded } else { self.copied };
            let (Task::Decode(value, ..) | Task::Copy(value, ..)) = task;
            // Efter ett fel ska allt på väg bara bort. Är kortet tappat är det
            // redan klart, och svarar det inte är det ingen idé att vänta igen.
            let waited = if self.stuck.load(Ordering::Relaxed) { Ok(false) } else { self.wait(semaphore, value).map(|()| true) };
            if let Err(why) = &waited {
                self.trouble.report(why.clone());
            }
            let ready = waited.unwrap_or(false);
            match task {
                Task::Decode(value, encoder, bad) => {
                    if ready {
                        if self.queries != 0 && !self.sound(encoder.query) {
                            bad.store(true, Ordering::Relaxed);
                        }
                        self.passed.store(value, Ordering::Release);
                    }
                    lock(&self.encoders).push(encoder);
                }
                Task::Copy(_, copier, surface, bad, reply) => {
                    let pixels = match surface {
                        _ if !ready => Err(Fault::Gone("kortet är borta".into())),
                        Some(surface) => Ok(Pixels::Card { owner: Arc::new(surface), at: (0, 0) }),
                        None => self.deliver(&copier.pixels),
                    };
                    lock(&self.copiers).push(copier);
                    match (pixels, self.trouble.get()) {
                        (_, Some(why)) | (Err(why), None) => {
                            self.trouble.report(why.clone());
                            reply.fail(why);
                        }
                        (Ok(pixels), None) => reply.done(pixels, !bad.load(Ordering::Relaxed)),
                    }
                }
            }
            self.returned.iter().for_each(Condvar::notify_all);
        }
    }

    /// En ledig plats i `list`, efter att ha väntat in kortet om det behövs.
    fn take<T>(&self, list: &Mutex<Vec<T>>, returned: &Condvar) -> Res<T> {
        let mut free = lock(list);
        loop {
            if let Some(why) = self.trouble.get() {
                return Err(why);
            }
            if let Some(item) = free.pop() {
                return Ok(item);
            }
            let (next, waited) = returned.wait_timeout(free, 2 * PATIENCE).unwrap_or_else(|e| e.into_inner());
            free = next;
            if waited.timed_out() && free.is_empty() {
                return Err(Fault::Gone("kortet lämnar inte tillbaka sina buffertar".into()));
            }
        }
    }

    fn allocate(&self, need: &VkMemoryRequirements, must: u32, wish: u32) -> Res<(VkDeviceMemory, u32)> {
        let (kind, flags) = self.device.memory_type(need.memoryTypeBits, must, wish)?;
        let info = VkMemoryAllocateInfo { allocationSize: need.size, memoryTypeIndex: kind, ..Default::default() };
        let mut memory = 0;
        // SAFETY: vanligt anrop.
        self.device.check("vkAllocateMemory", unsafe { (self.device.f.vkAllocateMemory)(self.device.handle, &info, null(), &mut memory) })?;
        Ok((memory, flags))
    }

    /// En buffert som processorn når: för strömmen i en profil, eller för
    /// punkterna i en bild.
    fn buffer(&self, stream: Option<&Profile>, size: u64) -> Res<Buffer> {
        let (f, handle) = (&self.device.f, self.device.handle);
        // SAFETY: anropen följer specifikationen; det som skapas lämnas ut eller tas bort.
        unsafe {
            let mut buffer = 0;
            let mut make = |next, usage| {
                let info = VkBufferCreateInfo { pNext: next, size, usage, ..Default::default() };
                self.device.check("vkCreateBuffer", (f.vkCreateBuffer)(handle, &info, null(), &mut buffer))
            };
            match stream {
                Some(profile) => profile.with(|p| {
                    let list = VkVideoProfileListInfoKHR { profileCount: 1, pProfiles: p, ..Default::default() };
                    make((&raw const list).cast(), VK_BUFFER_USAGE_VIDEO_DECODE_SRC_BIT_KHR)
                })?,
                None => make(null(), VK_BUFFER_USAGE_TRANSFER_DST_BIT)?,
            }
            let mut need = VkMemoryRequirements::default();
            (f.vkGetBufferMemoryRequirements)(handle, buffer, &mut need);
            let (must, wish) = if stream.is_some() {
                (VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT, 0)
            } else {
                (VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT, VK_MEMORY_PROPERTY_HOST_CACHED_BIT)
            };
            let made = self.allocate(&need, must, wish).and_then(|(memory, flags)| {
                let mut data: *mut c_void = null_mut();
                let result = self
                    .device
                    .check("vkBindBufferMemory", (f.vkBindBufferMemory)(handle, buffer, memory, 0))
                    .and_then(|()| self.device.check("vkMapMemory", (f.vkMapMemory)(handle, memory, 0, VK_WHOLE_SIZE, 0, &mut data)));
                if result.is_err() {
                    (f.vkFreeMemory)(handle, memory, null());
                }
                result.map(|()| Buffer { handle: buffer, memory, data: data.cast(), size, stale: flags & VK_MEMORY_PROPERTY_HOST_COHERENT_BIT == 0 })
            });
            if made.is_err() {
                (f.vkDestroyBuffer)(handle, buffer, null());
            }
            made
        }
    }

    /// En buffert för en hel bild.
    pub fn pixels(&self) -> Res<Buffer> {
        self.buffer(None, bytes(self.width, self.height, self.deep))
    }

    pub fn free(&self, buffer: &Buffer) {
        // SAFETY: kortet är klart med bufferten. Minnet stängs när det lämnas.
        unsafe {
            (self.device.f.vkDestroyBuffer)(self.device.handle, buffer.handle, null());
            (self.device.f.vkFreeMemory)(self.device.handle, buffer.memory, null());
        }
    }

    /// En bild med `layers` lager, och en vy för varje.
    fn image(&self, profile: &Profile, extent: VkExtent3D, usage: u32, layers: u32) -> Res<Vec<Target>> {
        let (f, handle) = (&self.device.f, self.device.handle);
        let families = [self.device.decode_family, self.device.copy_family];
        let both = usage & VK_IMAGE_USAGE_TRANSFER_SRC_BIT != 0 && families[0] != families[1];
        let mut image = 0;
        // SAFETY: som i `buffer`. Det som skapas läggs i `images` och tas bort där.
        unsafe {
            profile.with(|p| {
                let list = VkVideoProfileListInfoKHR { profileCount: 1, pProfiles: p, ..Default::default() };
                let info = VkImageCreateInfo {
                    pNext: (&raw const list).cast(),
                    imageType: VK_IMAGE_TYPE_2D,
                    format: profile.format(),
                    extent,
                    mipLevels: 1,
                    arrayLayers: layers,
                    samples: VK_SAMPLE_COUNT_1_BIT,
                    tiling: VK_IMAGE_TILING_OPTIMAL,
                    usage,
                    sharingMode: if both { VK_SHARING_MODE_CONCURRENT } else { VK_SHARING_MODE_EXCLUSIVE },
                    queueFamilyIndexCount: if both { 2 } else { 0 },
                    pQueueFamilyIndices: if both { families.as_ptr() } else { null() },
                    initialLayout: VK_IMAGE_LAYOUT_UNDEFINED,
                    ..Default::default()
                };
                self.device.check("vkCreateImage", (f.vkCreateImage)(handle, &info, null(), &mut image))
            })?;
            let mut need = VkMemoryRequirements::default();
            (f.vkGetImageMemoryRequirements)(handle, image, &mut need);
            let memory = match self.allocate(&need, 0, VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT) {
                Ok((memory, _)) => memory,
                Err(e) => {
                    (f.vkDestroyImage)(handle, image, null());
                    return Err(e);
                }
            };
            let mut images = lock(&self.images);
            images.push((image, memory, Vec::new()));
            self.device.check("vkBindImageMemory", (f.vkBindImageMemory)(handle, image, memory, 0))?;
            let mut targets = Vec::new();
            for layer in 0..layers {
                let info = VkImageViewCreateInfo {
                    image,
                    viewType: VK_IMAGE_VIEW_TYPE_2D,
                    format: profile.format(),
                    subresourceRange: range(layer),
                    ..Default::default()
                };
                let mut view = 0;
                self.device.check("vkCreateImageView", (f.vkCreateImageView)(handle, &info, null(), &mut view))?;
                images.last_mut().expect("nyss inlagd").2.push(view);
                targets.push(Target { image, view, layer, copied: 0 });
            }
            Ok(targets)
        }
    }
}

impl Drop for Shared {
    fn drop(&mut self) {
        if self.stuck.load(Ordering::Relaxed) {
            // Enheten får inte heller rivas medan den arbetar.
            std::mem::forget(self.device.clone());
            return;
        }
        let (f, handle) = (&self.device.f, self.device.handle);
        if let Some(loader) = lock(&self.loader).take() {
            self.unload(&loader);
        }
        for encoder in std::mem::take(&mut *lock(&self.encoders)) {
            self.free(&encoder.stream);
        }
        for copier in std::mem::take(&mut *lock(&self.copiers)) {
            self.free(&copier.pixels);
        }
        // SAFETY: varje inlämning har inväntats av tråden, eller så är kortet
        // borta. Noll får lämnas till alla de här.
        unsafe {
            for &pool in &self.pools {
                (f.vkDestroyCommandPool)(handle, pool, null());
            }
            (f.vkDestroyQueryPool)(handle, self.queries, null());
            (f.vkDestroySemaphore)(handle, self.decoded, null());
            (f.vkDestroySemaphore)(handle, self.copied, null());
            for &parameters in &*lock(&self.parameters) {
                (f.vkDestroyVideoSessionParametersKHR)(handle, parameters, null());
            }
            (f.vkDestroyVideoSessionKHR)(handle, self.session, null());
            for (image, memory, views) in &*lock(&self.images) {
                for &view in views {
                    (f.vkDestroyImageView)(handle, view, null());
                }
                (f.vkDestroyImage)(handle, *image, null());
                (f.vkFreeMemory)(handle, *memory, null());
            }
            for &memory in &*lock(&self.memory) {
                (f.vkFreeMemory)(handle, memory, null());
            }
        }
    }
}

fn range(layer: u32) -> VkImageSubresourceRange {
    VkImageSubresourceRange { aspectMask: VK_IMAGE_ASPECT_COLOR_BIT, levelCount: 1, baseArrayLayer: layer, layerCount: 1, ..Default::default() }
}

/// Ett lager som kortet skriver en bild i.
#[derive(Clone, Copy)]
struct Target {
    image: VkImage,
    view: VkImageView,
    layer: u32,
    /// Kopieringen som ska vara klar innan bilden rörs igen.
    copied: u64,
}

impl Target {
    fn barrier(&self, from: VkImageLayout, to: VkImageLayout) -> VkImageMemoryBarrier2 {
        VkImageMemoryBarrier2 {
            oldLayout: from,
            newLayout: to,
            srcQueueFamilyIndex: VK_QUEUE_FAMILY_IGNORED,
            dstQueueFamilyIndex: VK_QUEUE_FAMILY_IGNORED,
            image: self.image,
            subresourceRange: range(self.layer),
            ..Default::default()
        }
    }
}

/// En plats i bildminnet.
#[derive(Default)]
struct Slot {
    /// Skapas först när platsen behövs, om korten låter bilderna vara fria.
    target: Option<Target>,
    id: Option<u32>,
    /// Bilden är avkodad som två fält.
    fields: bool,
    /// Platsen är i bruk också för kortet: bilden är en referens.
    active: bool,
}

/// Vad strömmen kräver av sessionen. Ändras något behövs en ny.
#[derive(Clone, Copy, PartialEq, Eq)]
pub struct Needs {
    pub profile: Profile,
    /// Kodad storlek i bildpunkter.
    pub width: u32,
    pub height: u32,
    /// Referenser som mest.
    pub refs: u32,
    pub level: u32,
}

/// En referens, med det som kortet ska veta om den. Bara den ena av
/// beskrivningarna används.
#[derive(Clone, Copy, Default)]
pub struct Reference {
    pub id: u32,
    pub h264: StdVideoDecodeH264ReferenceInfo,
    pub hevc: StdVideoDecodeH265ReferenceInfo,
    pub av1: StdVideoDecodeAV1ReferenceInfo,
}

pub enum Std {
    H264(StdVideoDecodeH264PictureInfo),
    Hevc(StdVideoDecodeH265PictureInfo),
    /// Med bilderna som den hämtar ur, och var de tre delarna börjar.
    Vp9(Box<Vp9Info>, [Option<u32>; 3], [u32; 3]),
    /// Med bilderna som den hämtar ur, och var huvudet och rutorna börjar.
    Av1(Box<Av1Info>, [Option<u32>; 7], u32),
}

/// En bild att avkoda.
pub struct Job<'a> {
    /// Bilden själv, som senare bilder ska se den.
    pub own: Reference,
    pub refs: Vec<Reference>,
    /// Andra fältet, i samma bild som det första.
    pub second: bool,
    pub field: bool,
    pub reference: bool,
    pub std: Std,
    pub data: &'a [u8],
    /// Var skivornas startkoder står, eller rutorna i AV1, och hur stora de är.
    pub offsets: Vec<u32>,
    pub sizes: Vec<u32>,
    /// Bilden får filmkorn, som inte ska finnas i den som referens.
    pub grain: bool,
    pub parameters: VkVideoSessionParametersKHR,
}

/// Bilden som avkodades sist, tills den är kopierad.
struct Open {
    id: u32,
    target: Target,
    slot: usize,
    /// Bilden att visa är en egen, och inte den i bildminnet.
    apart: bool,
    bad: Arc<AtomicBool>,
}

pub struct Session {
    shared: Arc<Shared>,
    pub needs: Needs,
    caps: Caps,
    max_active: u32,
    extent: VkExtent3D,
    slots: Vec<Slot>,
    outputs: Vec<Target>,
    turn: usize,
    open: Option<Open>,
    started: bool,
    /// Senaste värdet på var tidslinje.
    decoded: u64,
    copied: u64,
    /// När parametrarna senast användes.
    used: Vec<(VkVideoSessionParametersKHR, u64)>,
    tasks: Sender<Task>,
    /// Varför den senaste bilden gick genom datorns minne.
    pub copies: Option<&'static str>,
}

impl Session {
    pub fn new(device: &Arc<Device>, needs: Needs) -> Res<Self> {
        let profile = &needs.profile;
        let caps = device.caps(profile)?;
        let (width, height) = (needs.width, needs.height);
        if width < caps.min.0 || height < caps.min.1 || width > caps.max.0 || height > caps.max.1 {
            return Err(format!("storleken {width}x{height}").into());
        }
        if needs.level > caps.max_level {
            return Err("strömmens nivå är högre än kortet klarar".into());
        }
        let count = needs.refs + 1;
        // En bild i VP9 bygger på högst tre av dem som finns kvar, och i AV1 på sju.
        let least = match profile.codec {
            Codec::Vp9 => 3,
            Codec::Av1 => 7,
            _ => needs.refs,
        };
        let max_active = caps.max_active.min(least * if profile.interlaced { 2 } else { 1 });
        if count > caps.max_slots || max_active < least {
            return Err(format!("{} referenser", needs.refs).into());
        }
        let extent = VkExtent3D { width: width.next_multiple_of(caps.granularity.0), height: height.next_multiple_of(caps.granularity.1), depth: 1 };
        let (f, handle) = (&device.f, device.handle);
        let mut shared = Shared {
            device: device.clone(),
            width,
            height,
            deep: profile.depth > 8,
            session: 0,
            pools: [0; 2],
            queries: 0,
            decoded: 0,
            copied: 0,
            passed: AtomicU64::new(0),
            encoders: Mutex::default(),
            copiers: Mutex::default(),
            returned: Default::default(),
            parameters: Mutex::default(),
            images: Mutex::default(),
            memory: Mutex::default(),
            pool: Mutex::default(),
            loader: Mutex::default(),
            trouble: Trouble::default(),
            stuck: AtomicBool::new(false),
        };
        // SAFETY: anropen följer specifikationen. Det som hinner skapas före
        // ett fel tas bort när `shared` släpps.
        unsafe {
            profile.with(|p| {
                let info = VkVideoSessionCreateInfoKHR {
                    queueFamilyIndex: device.decode_family,
                    pVideoProfile: p,
                    pictureFormat: profile.format(),
                    maxCodedExtent: VkExtent2D { width: extent.width.min(caps.max.0), height: extent.height.min(caps.max.1) },
                    referencePictureFormat: profile.format(),
                    maxDpbSlots: count,
                    maxActiveReferencePictures: max_active,
                    pStdHeaderVersion: &caps.header,
                    ..Default::default()
                };
                device.check("vkCreateVideoSessionKHR", (f.vkCreateVideoSessionKHR)(handle, &info, null(), &mut shared.session))
            })?;
            let mut count = 0;
            device.check("vkGetVideoSessionMemoryRequirementsKHR", (f.vkGetVideoSessionMemoryRequirementsKHR)(handle, shared.session, &mut count, null_mut()))?;
            let mut needed = vec![VkVideoSessionMemoryRequirementsKHR::default(); count as usize];
            device.check(
                "vkGetVideoSessionMemoryRequirementsKHR",
                (f.vkGetVideoSessionMemoryRequirementsKHR)(handle, shared.session, &mut count, needed.as_mut_ptr()),
            )?;
            let mut binds = Vec::new();
            for need in needed.iter().take(count as usize) {
                let (memory, _) = shared.allocate(&need.memoryRequirements, 0, VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT)?;
                lock(&shared.memory).push(memory);
                binds.push(VkBindVideoSessionMemoryInfoKHR { memoryBindIndex: need.memoryBindIndex, memory, memorySize: need.memoryRequirements.size, ..Default::default() });
            }
            if !binds.is_empty() {
                let result = (f.vkBindVideoSessionMemoryKHR)(handle, shared.session, binds.len() as u32, binds.as_ptr());
                device.check("vkBindVideoSessionMemoryKHR", result)?;
            }
            for semaphore in [&mut shared.decoded, &mut shared.copied] {
                let kind = VkSemaphoreTypeCreateInfo { semaphoreType: VK_SEMAPHORE_TYPE_TIMELINE, ..Default::default() };
                let info = VkSemaphoreCreateInfo { pNext: (&raw const kind).cast(), ..Default::default() };
                device.check("vkCreateSemaphore", (f.vkCreateSemaphore)(handle, &info, null(), semaphore))?;
            }
            if device.status {
                profile.with(|p| {
                    let kind = VK_QUERY_TYPE_RESULT_STATUS_ONLY_KHR;
                    let info = VkQueryPoolCreateInfo { pNext: (p as *const VkVideoProfileInfoKHR).cast(), queryType: kind, queryCount: FLIGHT as u32, ..Default::default() };
                    device.check("vkCreateQueryPool", (f.vkCreateQueryPool)(handle, &info, null(), &mut shared.queries))
                })?;
            }
            let mut commands = [[0; FLIGHT]; 2];
            for (i, family) in [device.decode_family, device.copy_family].into_iter().enumerate() {
                let info = VkCommandPoolCreateInfo { flags: VK_COMMAND_POOL_CREATE_RESET_COMMAND_BUFFER_BIT, queueFamilyIndex: family, ..Default::default() };
                device.check("vkCreateCommandPool", (f.vkCreateCommandPool)(handle, &info, null(), &mut shared.pools[i]))?;
                let info = VkCommandBufferAllocateInfo {
                    commandPool: shared.pools[i],
                    level: VK_COMMAND_BUFFER_LEVEL_PRIMARY,
                    commandBufferCount: FLIGHT as u32,
                    ..Default::default()
                };
                device.check("vkAllocateCommandBuffers", (f.vkAllocateCommandBuffers)(handle, &info, commands[i].as_mut_ptr()))?;
            }
            // Bilderna är sällan större än en åttondel av det de blir.
            let pixels = bytes(width, height, shared.deep);
            for (query, (&decode, &copy)) in commands[0].iter().zip(&commands[1]).enumerate() {
                let stream = shared.buffer(Some(profile), (pixels / 8).max(1 << 16).next_multiple_of(caps.size_alignment))?;
                lock(&shared.encoders).push(Encoder { commands: decode, stream, query: query as u32 });
                let pixels = shared.pixels()?;
                lock(&shared.copiers).push(Copier { commands: copy, pixels });
            }
        }
        let mut slots: Vec<Slot> = (0..count).map(|_| Slot::default()).collect();
        if !caps.separate {
            // Alla referenser måste då vara lager i samma bild.
            let usage = if caps.coincide { USAGE_BOTH } else { USAGE_DPB };
            for (slot, target) in slots.iter_mut().zip(shared.image(profile, extent, usage, count)?) {
                slot.target = Some(target);
            }
        }
        let mut outputs = Vec::new();
        for _ in 0..if caps.coincide && !profile.grain { 0 } else { OUTPUTS } {
            outputs.extend(shared.image(profile, extent, USAGE_OUT, 1)?);
        }
        let shared = Arc::new(shared);
        let (tasks, queue) = channel();
        let thread = shared.clone();
        std::thread::Builder::new().name("grafikkort".into()).spawn(move || thread.serve(queue)).map_err(|e| Fault::Gone(format!("tråden gick inte att starta: {e}")))?;
        Ok(Self { shared, needs, caps, max_active, extent, slots, outputs, turn: 0, open: None, started: false, decoded: 0, copied: 0, used: Vec::new(), tasks, copies: None })
    }

    /// Parametrar för en SPS och en PPS. `chain` är kedjan ur `std`.
    pub fn parameters(&mut self, chain: *const c_void) -> Res<VkVideoSessionParametersKHR> {
        let shared = &self.shared;
        // Gamla parametrar som inte används mer får gå.
        if self.used.len() >= 32 {
            let passed = shared.passed.load(Ordering::Acquire);
            let (old, keep) = std::mem::take(&mut self.used).into_iter().partition(|&(_, value)| value <= passed);
            self.used = keep;
            let old: Vec<(VkVideoSessionParametersKHR, u64)> = old;
            for (parameters, _) in old {
                lock(&shared.parameters).retain(|&p| p != parameters);
                // SAFETY: kortet är klart med alla bilder som använde dem.
                unsafe { (shared.device.f.vkDestroyVideoSessionParametersKHR)(shared.device.handle, parameters, null()) };
            }
        }
        let info = VkVideoSessionParametersCreateInfoKHR { pNext: chain, videoSession: shared.session, ..Default::default() };
        let mut parameters = 0;
        // SAFETY: `chain` lever medan vi körs.
        let result = unsafe { (shared.device.f.vkCreateVideoSessionParametersKHR)(shared.device.handle, &info, null(), &mut parameters) };
        shared.device.check("vkCreateVideoSessionParametersKHR", result)?;
        lock(&shared.parameters).push(parameters);
        self.used.push((parameters, self.decoded));
        Ok(parameters)
    }

    /// Finns parametrarna kvar?
    pub fn knows(&self, parameters: VkVideoSessionParametersKHR) -> bool {
        self.used.iter().any(|&(p, _)| p == parameters)
    }

    /// Släpper alla bilder i bildminnet som inte står i `ids`.
    pub fn keep(&mut self, ids: impl Fn(u32) -> bool) {
        for slot in &mut self.slots {
            slot.id = slot.id.filter(|&id| ids(id));
        }
    }

    pub fn slot(&self, id: u32) -> Option<usize> {
        self.slots.iter().position(|slot| slot.id == Some(id))
    }

    /// Är bilden avkodad som fält?
    pub fn fields(&self, id: u32) -> bool {
        self.slot(id).is_some_and(|slot| self.slots[slot].fields)
    }

    /// Avkodar en bild. Den ligger sedan kvar i bildminnet tills `keep`
    /// släpper den, men ska hämtas med `fetch` innan nästa bild börjar.
    pub fn decode(&mut self, job: &Job) -> Res<()> {
        let active: u32 = job.refs.iter().map(|r| if r.h264.flags.0 & BOTH_FIELDS == BOTH_FIELDS { 2 } else { 1 }).sum();
        if active > self.max_active {
            return Err(format!("{active} referenser i en bild").into());
        }
        let shared = self.shared.clone();
        let index = match self.slot(job.own.id) {
            Some(index) if job.second => index,
            _ => self.free_slot()?,
        };
        let slot = &mut self.slots[index];
        let active = job.second && slot.active;
        (slot.id, slot.fields, slot.active) = (Some(job.own.id), job.field, job.reference);
        let setup = slot.target.ok_or("platsen saknar bild")?;
        let (output, bad) = match &self.open {
            Some(open) if job.second && open.id == job.own.id => (open.target, open.bad.clone()),
            _ if self.caps.coincide && !job.grain => (setup, Arc::default()),
            _ => {
                self.turn = (self.turn + 1) % self.outputs.len();
                (self.outputs[self.turn], Arc::default())
            }
        };
        let mut encoder = shared.take(&shared.encoders, &shared.returned[0])?;
        let size = (job.data.len() as u64).next_multiple_of(self.caps.size_alignment);
        if size > encoder.stream.size {
            let larger = shared.buffer(Some(&self.needs.profile), (size + size / 2).next_multiple_of(self.caps.size_alignment));
            shared.free(&encoder.stream);
            encoder.stream = larger?;
        }
        // SAFETY: bufferten är ledig och minst `size` stor.
        unsafe {
            std::ptr::copy_nonoverlapping(job.data.as_ptr(), encoder.stream.data, job.data.len());
            std::ptr::write_bytes(encoder.stream.data.add(job.data.len()), 0, size as usize - job.data.len());
        }

        // Referenserna, och sist platsen som bilden själv får.
        let coded = VkExtent2D { width: self.needs.width, height: self.needs.height };
        let resource = |target: &Target| VkVideoPictureResourceInfoKHR { codedExtent: coded, imageViewBinding: target.view, ..Default::default() };
        let mut listed: Vec<(i32, Target)> = Vec::new();
        for reference in &job.refs {
            let slot = self.slot(reference.id).ok_or("referensen finns inte på kortet")?;
            listed.push((slot as i32, self.slots[slot].target.ok_or("platsen saknar bild")?));
        }
        listed.push((index as i32, setup));
        let resources: Vec<_> = listed.iter().map(|(_, target)| resource(target)).collect();
        let infos: Vec<&Reference> = job.refs.iter().chain([&job.own]).collect();
        let h264: Vec<_> = infos.iter().map(|r| VkVideoDecodeH264DpbSlotInfoKHR { pStdReferenceInfo: &r.h264, ..Default::default() }).collect();
        let hevc: Vec<_> = infos.iter().map(|r| VkVideoDecodeH265DpbSlotInfoKHR { pStdReferenceInfo: &r.hevc, ..Default::default() }).collect();
        let av1: Vec<_> = infos.iter().map(|r| VkVideoDecodeAV1DpbSlotInfoKHR { pStdReferenceInfo: &r.av1, ..Default::default() }).collect();
        let slots: Vec<_> = (0..listed.len())
            .map(|i| VkVideoReferenceSlotInfoKHR {
                pNext: match self.needs.profile.codec {
                    Codec::H264 => (&raw const h264[i]).cast(),
                    Codec::Hevc => (&raw const hevc[i]).cast(),
                    Codec::Vp9 => null(),
                    Codec::Av1 => (&raw const av1[i]).cast(),
                },
                slotIndex: listed[i].0,
                pPictureResource: &resources[i],
                ..Default::default()
            })
            .collect();
        let count = job.refs.len();
        // Bilden är inte i bildminnet än. Det andra fältets plats är det, om
        // det första är en referens, och kan redan stå i listan.
        let mut bound = slots.clone();
        if !active {
            bound[count].slotIndex = -1;
        } else if job.refs.iter().any(|r| r.id == job.own.id) {
            bound.pop();
        }
        let offsets = &job.offsets;
        let h264_info = |std| VkVideoDecodeH264PictureInfoKHR { pStdPictureInfo: std, sliceCount: offsets.len() as u32, pSliceOffsets: offsets.as_ptr(), ..Default::default() };
        let hevc_info =
            |std| VkVideoDecodeH265PictureInfoKHR { pStdPictureInfo: std, sliceSegmentCount: offsets.len() as u32, pSliceSegmentOffsets: offsets.as_ptr(), ..Default::default() };
        let place = |id: &Option<u32>| id.and_then(|id| self.slot(id)).map_or(-1, |slot| slot as i32);
        let (h264, hevc, vp9, linked, av1, tiles, drawn);
        let next: *const c_void = match &job.std {
            Std::H264(std) => {
                h264 = h264_info(std);
                (&raw const h264).cast()
            }
            Std::Hevc(std) => {
                hevc = hevc_info(std);
                (&raw const hevc).cast()
            }
            Std::Vp9(info, names, starts) => {
                linked = info.link();
                vp9 = VkVideoDecodeVP9PictureInfoKHR {
                    pStdPictureInfo: &linked,
                    referenceNameSlotIndices: names.each_ref().map(place),
                    uncompressedHeaderOffset: starts[0],
                    compressedHeaderOffset: starts[1],
                    tilesOffset: starts[2],
                    ..Default::default()
                };
                (&raw const vp9).cast()
            }
            Std::Av1(info, names, start) => {
                tiles = info.tiles();
                drawn = info.link(&tiles);
                av1 = VkVideoDecodeAV1PictureInfoKHR {
                    pStdPictureInfo: &drawn,
                    referenceNameSlotIndices: names.each_ref().map(place),
                    frameHeaderOffset: *start,
                    tileCount: offsets.len() as u32,
                    pTileOffsets: offsets.as_ptr(),
                    pTileSizes: job.sizes.as_ptr(),
                    ..Default::default()
                };
                (&raw const av1).cast()
            }
        };
        let decode = VkVideoDecodeInfoKHR {
            pNext: next,
            srcBuffer: encoder.stream.handle,
            srcBufferRange: size,
            dstPictureResource: resource(&output),
            pSetupReferenceSlot: &slots[count],
            referenceSlotCount: count as u32,
            pReferenceSlots: if count == 0 { null() } else { slots.as_ptr() },
            ..Default::default()
        };

        // Det som skrevs av bilderna före ska synas, och en ny bild börjar tom.
        let (copy_stage, copy_access) = if shared.one_queue() { (VK_PIPELINE_STAGE_2_COPY_BIT, VK_ACCESS_2_TRANSFER_WRITE_BIT) } else { (0, 0) };
        let memory = VkMemoryBarrier2 {
            srcStageMask: VK_PIPELINE_STAGE_2_VIDEO_DECODE_BIT_KHR | copy_stage,
            srcAccessMask: VK_ACCESS_2_VIDEO_DECODE_WRITE_BIT_KHR | copy_access,
            dstStageMask: VK_PIPELINE_STAGE_2_VIDEO_DECODE_BIT_KHR,
            dstAccessMask: VK_ACCESS_2_VIDEO_DECODE_READ_BIT_KHR | VK_ACCESS_2_VIDEO_DECODE_WRITE_BIT_KHR,
            ..Default::default()
        };
        let fresh = |target: &Target, layout| VkImageMemoryBarrier2 {
            srcStageMask: VK_PIPELINE_STAGE_2_VIDEO_DECODE_BIT_KHR | copy_stage,
            srcAccessMask: VK_ACCESS_2_VIDEO_DECODE_WRITE_BIT_KHR | copy_access,
            dstStageMask: VK_PIPELINE_STAGE_2_VIDEO_DECODE_BIT_KHR,
            dstAccessMask: VK_ACCESS_2_VIDEO_DECODE_WRITE_BIT_KHR,
            ..target.barrier(VK_IMAGE_LAYOUT_UNDEFINED, layout)
        };
        let apart = output.image != setup.image || output.layer != setup.layer;
        let mut images = Vec::new();
        if !job.second {
            images.push(fresh(&setup, VK_IMAGE_LAYOUT_VIDEO_DECODE_DPB_KHR));
            if apart {
                images.push(fresh(&output, VK_IMAGE_LAYOUT_VIDEO_DECODE_DST_KHR));
            }
        }
        let barrier = VkDependencyInfo {
            memoryBarrierCount: 1,
            pMemoryBarriers: &memory,
            imageMemoryBarrierCount: images.len() as u32,
            pImageMemoryBarriers: images.as_ptr(),
            ..Default::default()
        };
        let begin = VkVideoBeginCodingInfoKHR {
            videoSession: shared.session,
            videoSessionParameters: job.parameters,
            referenceSlotCount: bound.len() as u32,
            pReferenceSlots: bound.as_ptr(),
            ..Default::default()
        };
        let (f, commands) = (&shared.device.f, encoder.commands);
        let wait = listed.iter().map(|(_, target)| target.copied).max().unwrap_or(0).max(output.copied);
        let waits = [(shared.copied, wait)];
        self.decoded += 1;
        let result = record(&shared.device, commands, || {
            // SAFETY: allt som pekas på lever till slutet av funktionen.
            unsafe {
                if shared.queries != 0 {
                    (f.vkCmdResetQueryPool)(commands, shared.queries, encoder.query, 1);
                }
                (f.vkCmdPipelineBarrier2)(commands, &barrier);
                (f.vkCmdBeginVideoCodingKHR)(commands, &begin);
                if !self.started {
                    let control = VkVideoCodingControlInfoKHR { flags: VK_VIDEO_CODING_CONTROL_RESET_BIT_KHR, ..Default::default() };
                    (f.vkCmdControlVideoCodingKHR)(commands, &control);
                }
                if shared.queries != 0 {
                    (f.vkCmdBeginQuery)(commands, shared.queries, encoder.query, 0);
                }
                (f.vkCmdDecodeVideoKHR)(commands, &decode);
                if shared.queries != 0 {
                    (f.vkCmdEndQuery)(commands, shared.queries, encoder.query);
                }
                (f.vkCmdEndVideoCodingKHR)(commands, &VkVideoEndCodingInfoKHR::default());
            }
        })
        .and_then(|()| submit(&shared.device, false, commands, if wait == 0 { &[] } else { &waits }, &[(shared.decoded, self.decoded)]));
        if let Err(e) = result {
            lock(&shared.encoders).push(encoder);
            return Err(e);
        }
        self.started = true;
        if let Some(used) = self.used.iter_mut().find(|(p, _)| *p == job.parameters) {
            used.1 = self.decoded;
        }
        let _ = self.tasks.send(Task::Decode(self.decoded, encoder, bad.clone()));
        self.open = Some(Open { id: job.own.id, target: output, slot: index, apart, bad });
        Ok(())
    }

    fn free_slot(&mut self) -> Res<usize> {
        let free = |slot: &Slot| slot.id.is_none();
        // Den som har legat stilla längst är troligen redan kopierad.
        let ready = self.slots.iter().enumerate().filter(|(_, s)| free(s)).filter_map(|(i, s)| Some((s.target?.copied, i))).min();
        let index = match ready {
            Some((_, index)) => index,
            None => self.slots.iter().position(free).ok_or("bildminnet är fullt")?,
        };
        if self.slots[index].target.is_none() {
            let usage = if self.caps.coincide { USAGE_BOTH } else { USAGE_DPB };
            self.slots[index].target = self.shared.image(&self.needs.profile, self.extent, usage, 1)?.pop();
        }
        Ok(index)
    }

    /// Hämtar bilden som avkodades sist till vanligt minne. Går den att rita
    /// från kortet stannar den där: `visible` är den synliga delen (x, y,
    /// bredd och höjd), eller varför punkterna ska läsas.
    pub fn fetch(&mut self, visible: Result<(u32, u32, u32, u32), &'static str>, reply: Reply) -> Res<()> {
        let open = self.open.take().ok_or("ingen bild att hämta")?;
        let shared = &self.shared;
        let surface = visible.and_then(|visible| shared.surface(visible));
        self.copies = surface.as_ref().err().copied();
        let surface = surface.ok();
        let copier = shared.take(&shared.copiers, &shared.returned[1])?;
        let layout = if !open.apart { VK_IMAGE_LAYOUT_VIDEO_DECODE_DPB_KHR } else { VK_IMAGE_LAYOUT_VIDEO_DECODE_DST_KHR };
        let (stage, access) = if shared.one_queue() { (VK_PIPELINE_STAGE_2_VIDEO_DECODE_BIT_KHR, VK_ACCESS_2_VIDEO_DECODE_WRITE_BIT_KHR) } else { (0, 0) };
        let before = VkImageMemoryBarrier2 {
            srcStageMask: VK_PIPELINE_STAGE_2_COPY_BIT | stage,
            srcAccessMask: access,
            dstStageMask: VK_PIPELINE_STAGE_2_COPY_BIT,
            dstAccessMask: VK_ACCESS_2_TRANSFER_READ_BIT,
            ..open.target.barrier(layout, VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL)
        };
        let after = VkImageMemoryBarrier2 { srcStageMask: VK_PIPELINE_STAGE_2_COPY_BIT, ..open.target.barrier(VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL, layout) };
        let host = VkMemoryBarrier2 {
            srcStageMask: VK_PIPELINE_STAGE_2_COPY_BIT,
            srcAccessMask: VK_ACCESS_2_TRANSFER_WRITE_BIT,
            dstStageMask: VK_PIPELINE_STAGE_2_HOST_BIT,
            dstAccessMask: VK_ACCESS_2_HOST_READ_BIT,
            ..Default::default()
        };
        let first = VkDependencyInfo { imageMemoryBarrierCount: 1, pImageMemoryBarriers: &before, ..Default::default() };
        let last = VkDependencyInfo {
            memoryBarrierCount: u32::from(surface.is_none()),
            pMemoryBarriers: &host,
            // En egen bild att visa ur är tom när den används igen.
            imageMemoryBarrierCount: u32::from(!open.apart),
            pImageMemoryBarriers: &after,
            ..Default::default()
        };
        let (width, height) = (self.needs.width, self.needs.height);
        let luma = u64::from(width) * u64::from(height) * if shared.deep { 2 } else { 1 };
        let region = |aspect, offset, width, height| VkBufferImageCopy {
            bufferOffset: offset,
            imageSubresource: VkImageSubresourceLayers { aspectMask: aspect, baseArrayLayer: open.target.layer, layerCount: 1, ..Default::default() },
            imageExtent: VkExtent3D { width, height, depth: 1 },
            ..Default::default()
        };
        let regions = [region(VK_IMAGE_ASPECT_PLANE_0_BIT, 0, width, height), region(VK_IMAGE_ASPECT_PLANE_1_BIT, luma, width / 2, height / 2)];
        let (f, commands) = (&shared.device.f, copier.commands);
        self.copied += 1;
        let result = record(&shared.device, commands, || {
            // SAFETY: som i `decode`.
            unsafe {
                (f.vkCmdPipelineBarrier2)(commands, &first);
                match &surface {
                    Some(surface) => surface.image.fill(commands, open.target.image, open.target.layer, surface.at),
                    None => (f.vkCmdCopyImageToBuffer)(commands, open.target.image, VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL, copier.pixels.handle, 2, regions.as_ptr()),
                }
                (f.vkCmdPipelineBarrier2)(commands, &last);
            }
        })
        .and_then(|()| {
            let image = surface.as_ref().map(|surface| &surface.image);
            let waits: Vec<_> = [(shared.decoded, self.decoded)].into_iter().chain(image.and_then(|image| image.unseen())).collect();
            let signals: Vec<_> = [(shared.copied, self.copied)].into_iter().chain(image.and_then(|image| image.done())).collect();
            submit(&shared.device, true, commands, &waits, &signals)
        });
        if let Err(e) = result {
            lock(&shared.copiers).push(copier);
            return Err(e);
        }
        if !open.apart {
            if let Some(target) = &mut self.slots[open.slot].target {
                target.copied = self.copied;
            }
        } else {
            self.outputs[self.turn].copied = self.copied;
        }
        if let Some(surface) = &surface {
            surface.image.sent();
        }
        let _ = self.tasks.send(Task::Copy(self.copied, copier, surface, open.bad, reply));
        Ok(())
    }
}

const BOTH_FIELDS: u32 = StdVideoDecodeH264ReferenceInfoFlags::top_field_flag | StdVideoDecodeH264ReferenceInfoFlags::bottom_field_flag;

pub(super) fn record(device: &Device, commands: VkCommandBuffer, f: impl FnOnce()) -> Res<()> {
    let info = VkCommandBufferBeginInfo { flags: VK_COMMAND_BUFFER_USAGE_ONE_TIME_SUBMIT_BIT, ..Default::default() };
    // SAFETY: kortet är klart med bufferten, som nollställs när den börjar om.
    unsafe {
        device.check("vkBeginCommandBuffer", (device.f.vkBeginCommandBuffer)(commands, &info))?;
        f();
        device.check("vkEndCommandBuffer", (device.f.vkEndCommandBuffer)(commands))
    }
}

/// Lämnar in kommandona: efter allt i `waits` och med `signals` när de är
/// klara. Varje semafor står med sitt värde, eller noll om den bara slår om.
pub(super) fn submit(device: &Device, copy: bool, commands: VkCommandBuffer, waits: &[(VkSemaphore, u64)], signals: &[(VkSemaphore, u64)]) -> Res<()> {
    let stage = if copy { VK_PIPELINE_STAGE_2_COPY_BIT } else { VK_PIPELINE_STAGE_2_VIDEO_DECODE_BIT_KHR };
    let list = |all: &[(VkSemaphore, u64)], stage| all.iter().map(|&(semaphore, value)| VkSemaphoreSubmitInfo { semaphore, value, stageMask: stage, ..Default::default() }).collect::<Vec<_>>();
    let (waits, signals) = (list(waits, stage), list(signals, VK_PIPELINE_STAGE_2_ALL_COMMANDS_BIT));
    let buffer = VkCommandBufferSubmitInfo { commandBuffer: commands, ..Default::default() };
    let info = VkSubmitInfo2 {
        waitSemaphoreInfoCount: waits.len() as u32,
        pWaitSemaphoreInfos: waits.as_ptr(),
        commandBufferInfoCount: 1,
        pCommandBufferInfos: &buffer,
        signalSemaphoreInfoCount: signals.len() as u32,
        pSignalSemaphoreInfos: signals.as_ptr(),
        ..Default::default()
    };
    device.submit(copy, &info)
}
