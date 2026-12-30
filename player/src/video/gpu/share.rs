//! Pictures that OpenGL draws directly from the GPU's memory.
//!
//! The decoder's own images cannot be handed out, so the copy that otherwise goes to
//! system memory goes instead to two ordinary images on the GPU: one for
//! luma and one with both chroma planes. The one drawing opens their memory
//! once (src/gl/share.rs), and the images are used over and over again.
use std::any::Any;
use std::collections::VecDeque;
use std::ptr::null;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Mutex, OnceLock};

use super::device::{Device, Res, lock};
use super::session::{Buffer, Shared, bytes, record, submit};
use super::vk::*;
use crate::video::card::{Codec, Fault, pixels::black};
use crate::video::{Card, Memory, Pixels, View};

/// How much of the GPU's memory the pictures may take, and how many there are at most.
const MEMORY: u64 = 640 << 20;
const MOST: usize = 40;
/// How many the decoder itself needs: those waiting for their turn, on their way or
/// being drawn. The rest can be finished in advance.
pub const OWN: usize = 24;

/// The GPU and the driver, as both Vulkan and OpenGL know them.
pub type Key = [u8; 32];

/// Those drawing right now, and on which GPUs. Without them the pictures go through memory.
static VIEWERS: Mutex<Vec<Key>> = Mutex::new(Vec::new());

/// Someone who can draw from the memory on this GPU, as long as this exists.
pub struct Viewer(Key);

impl Viewer {
    pub fn new(key: Key) -> Self {
        lock(&VIEWERS).push(key);
        Self(key)
    }
}

impl Drop for Viewer {
    fn drop(&mut self) {
        let mut viewers = lock(&VIEWERS);
        if let Some(at) = viewers.iter().position(|key| *key == self.0) {
            viewers.swap_remove(at);
        }
    }
}

/// Why the one drawing could not accept, the last time it happened.
static REFUSED: Mutex<Option<&str>> = Mutex::new(None);

pub fn refuse(why: &'static str) {
    *lock(&REFUSED) = Some(why);
}

/// Can anyone draw directly from the GPU that decodes `codec`? For the one testing.
pub fn reachable(codec: Codec) -> Result<(), String> {
    let device = Device::get(codec, false).map_err(|fault| fault.why().to_string())?;
    hinder(&device).map_or(Ok(()), |why| Err(why.into()))
}

/// Why the pictures cannot be drawn from this GPU right now.
fn hinder(device: &Device) -> Option<&'static str> {
    if device.share.is_none() {
        return Some("the GPU can't hand out its memory");
    }
    let viewers = lock(&VIEWERS);
    match &viewers[..] {
        viewers if viewers.contains(&device.card.key) => None,
        [] => Some(lock(&REFUSED).unwrap_or("OpenGL has not started drawing")),
        _ => Some("OpenGL draws on another GPU"),
    }
}

/// A plane in a picture that can be handed out.
pub struct Sheet {
    pub(super) image: VkImage,
    memory: VkDeviceMemory,
    /// The size of the memory.
    pub size: u64,
    pub width: u32,
    pub height: u32,
}

/// A picture that can be handed out. Only the one that has it in a `Surface` touches it.
pub struct Image {
    device: Arc<Device>,
    /// Tells it apart from all others, also those that are gone.
    pub id: u64,
    pub sheets: [Sheet; 2],
    /// Flips when the copy is done, if the GPU can hand it out. Otherwise null.
    semaphore: VkSemaphore,
    /// Nobody has waited for the semaphore yet.
    signalled: AtomicBool,
}

impl Drop for Image {
    fn drop(&mut self) {
        if self.device.hung() {
            return;
        }
        let (f, handle) = (&self.device.f, self.device.handle);
        // SAFETY: only the one that has the picture can reach it, and the GPU is done with it.
        // OpenGL holds its own memory. Null may be passed.
        unsafe {
            for sheet in &self.sheets {
                (f.vkDestroyImage)(handle, sheet.image, null());
                (f.vkFreeMemory)(handle, sheet.memory, null());
            }
            (f.vkDestroySemaphore)(handle, self.semaphore, null());
        }
    }
}

impl Image {
    fn new(shared: &Shared, (width, height): (u32, u32)) -> Res<Self> {
        static NEXT: AtomicU64 = AtomicU64::new(1);
        let device = &shared.device;
        let (f, handle) = (&device.f, device.handle);
        let empty = || Sheet { image: 0, memory: 0, size: 0, width: 0, height: 0 };
        let mut new = Self { device: device.clone(), id: NEXT.fetch_add(1, Ordering::Relaxed), sheets: [empty(), empty()], semaphore: 0, signalled: AtomicBool::new(false) };
        let formats = if shared.deep { [VK_FORMAT_R16_UNORM, VK_FORMAT_R16G16_UNORM] } else { [VK_FORMAT_R8_UNORM, VK_FORMAT_R8G8_UNORM] };
        // SAFETY: the calls follow the specification. What gets created before
        // an error is removed when `new` is dropped.
        unsafe {
            for (n, (sheet, format)) in new.sheets.iter_mut().zip(formats).enumerate() {
                (sheet.width, sheet.height) = (width >> n, height >> n);
                let outside = VkExternalMemoryImageCreateInfo { handleTypes: OPAQUE, ..Default::default() };
                let info = VkImageCreateInfo {
                    pNext: (&raw const outside).cast(),
                    imageType: VK_IMAGE_TYPE_2D,
                    format,
                    extent: VkExtent3D { width: sheet.width, height: sheet.height, depth: 1 },
                    mipLevels: 1,
                    arrayLayers: 1,
                    samples: VK_SAMPLE_COUNT_1_BIT,
                    tiling: VK_IMAGE_TILING_OPTIMAL,
                    usage: USAGE,
                    sharingMode: VK_SHARING_MODE_EXCLUSIVE,
                    initialLayout: VK_IMAGE_LAYOUT_UNDEFINED,
                    ..Default::default()
                };
                device.check("vkCreateImage", (f.vkCreateImage)(handle, &info, null(), &mut sheet.image))?;
                let mut need = VkMemoryRequirements::default();
                (f.vkGetImageMemoryRequirements)(handle, sheet.image, &mut need);
                let (kind, _) = device.memory_type(need.memoryTypeBits, 0, VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT)?;
                let own = VkMemoryDedicatedAllocateInfo { image: sheet.image, ..Default::default() };
                let export = VkExportMemoryAllocateInfo { pNext: (&raw const own).cast(), handleTypes: OPAQUE, ..Default::default() };
                let info = VkMemoryAllocateInfo { pNext: (&raw const export).cast(), allocationSize: need.size, memoryTypeIndex: kind, ..Default::default() };
                device.check("vkAllocateMemory", (f.vkAllocateMemory)(handle, &info, null(), &mut sheet.memory))?;
                device.check("vkBindImageMemory", (f.vkBindImageMemory)(handle, sheet.image, sheet.memory, 0))?;
                sheet.size = need.size;
            }
            if device.share.as_ref().is_some_and(|share| share.semaphore.is_some()) {
                let export = VkExportSemaphoreCreateInfo { handleTypes: OPAQUE_SEMAPHORE, ..Default::default() };
                let info = VkSemaphoreCreateInfo { pNext: (&raw const export).cast(), ..Default::default() };
                device.check("vkCreateSemaphore", (f.vkCreateSemaphore)(handle, &info, null(), &mut new.semaphore))?;
            }
        }
        Ok(new)
    }

    /// Opens the memory for a plane. The one that gets the number must close it, or
    /// pass it to the one that does.
    pub fn memory(&self, sheet: usize) -> Result<i32, Fault> {
        let share = self.device.share.as_ref().ok_or("the GPU does not share memory")?;
        let info = VkMemoryGetFdInfoKHR { memory: self.sheets[sheet].memory, handleType: OPAQUE, ..Default::default() };
        let mut file = -1;
        // SAFETY: the memory is created to be handed out.
        self.device.check("vkGetMemoryFdKHR", unsafe { (share.memory)(self.device.handle, &info, &mut file) })?;
        Ok(file)
    }

    /// Opens the semaphore, if there is one. Like `memory`.
    pub fn semaphore(&self) -> Result<Option<i32>, Fault> {
        let Some(open) = self.device.share.as_ref().and_then(|share| share.semaphore) else { return Ok(None) };
        let info = VkSemaphoreGetFdInfoKHR { semaphore: self.semaphore, handleType: OPAQUE_SEMAPHORE, ..Default::default() };
        let mut file = -1;
        // SAFETY: the semaphore is created to be handed out.
        self.device.check("vkGetSemaphoreFdKHR", unsafe { open(self.device.handle, &info, &mut file) })?;
        Ok(Some(file))
    }

    /// True once for every copy: the one that gets it must wait for the semaphore.
    pub fn arrived(&self) -> bool {
        self.signalled.swap(false, Ordering::Relaxed)
    }

    fn barrier(sheet: &Sheet, from: VkImageLayout, to: VkImageLayout) -> VkImageMemoryBarrier2 {
        VkImageMemoryBarrier2 {
            oldLayout: from,
            newLayout: to,
            srcQueueFamilyIndex: VK_QUEUE_FAMILY_IGNORED,
            dstQueueFamilyIndex: VK_QUEUE_FAMILY_IGNORED,
            image: sheet.image,
            subresourceRange: VkImageSubresourceRange { aspectMask: VK_IMAGE_ASPECT_COLOR_BIT, levelCount: 1, layerCount: 1, ..Default::default() },
            ..Default::default()
        }
    }

    /// Empty, ready to be written.
    fn fresh(&self) -> [VkImageMemoryBarrier2; 2] {
        self.sheets.each_ref().map(|sheet| VkImageMemoryBarrier2 {
            srcStageMask: VK_PIPELINE_STAGE_2_COPY_BIT,
            srcAccessMask: VK_ACCESS_2_TRANSFER_WRITE_BIT,
            dstStageMask: VK_PIPELINE_STAGE_2_COPY_BIT,
            dstAccessMask: VK_ACCESS_2_TRANSFER_WRITE_BIT,
            ..Self::barrier(sheet, VK_IMAGE_LAYOUT_UNDEFINED, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL)
        })
    }

    /// To OpenGL, which reads them in the general layout.
    fn leave(&self, from: VkImageLayout, access: u64) -> [VkImageMemoryBarrier2; 2] {
        self.sheets.each_ref().map(|sheet| VkImageMemoryBarrier2 {
            srcStageMask: VK_PIPELINE_STAGE_2_COPY_BIT,
            srcAccessMask: access,
            srcQueueFamilyIndex: self.device.copy_family,
            dstQueueFamilyIndex: VK_QUEUE_FAMILY_EXTERNAL,
            ..Self::barrier(sheet, from, VK_IMAGE_LAYOUT_GENERAL)
        })
    }

    /// And back, to be read here.
    fn back(&self) -> [VkImageMemoryBarrier2; 2] {
        self.sheets.each_ref().map(|sheet| VkImageMemoryBarrier2 {
            dstStageMask: VK_PIPELINE_STAGE_2_COPY_BIT,
            dstAccessMask: VK_ACCESS_2_TRANSFER_READ_BIT,
            srcQueueFamilyIndex: VK_QUEUE_FAMILY_EXTERNAL,
            dstQueueFamilyIndex: self.device.copy_family,
            ..Self::barrier(sheet, VK_IMAGE_LAYOUT_GENERAL, VK_IMAGE_LAYOUT_GENERAL)
        })
    }

    /// Copies the visible part from the decoder's picture. The picture is in `layer` of
    /// `source`, in the layout for being copied from.
    ///
    /// # Safety
    /// `commands` is being recorded, and `source` is an image in our format.
    pub(super) unsafe fn fill(&self, commands: VkCommandBuffer, source: VkImage, layer: u32, (x, y): (u32, u32)) {
        let f = &self.device.f;
        let (fresh, leave) = (self.fresh(), self.leave(VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, VK_ACCESS_2_TRANSFER_WRITE_BIT));
        // SAFETY: according to the above.
        unsafe {
            barriers(&self.device, commands, &fresh, None);
            for (n, (sheet, aspect)) in self.sheets.iter().zip([VK_IMAGE_ASPECT_PLANE_0_BIT, VK_IMAGE_ASPECT_PLANE_1_BIT]).enumerate() {
                let part = |aspect, layer| VkImageSubresourceLayers { aspectMask: aspect, baseArrayLayer: layer, layerCount: 1, ..Default::default() };
                let region = VkImageCopy {
                    srcSubresource: part(aspect, layer),
                    srcOffset: VkOffset3D { x: (x >> n) as i32, y: (y >> n) as i32, z: 0 },
                    dstSubresource: part(VK_IMAGE_ASPECT_COLOR_BIT, 0),
                    extent: VkExtent3D { width: sheet.width, height: sheet.height, depth: 1 },
                    ..Default::default()
                };
                (f.vkCmdCopyImage)(commands, source, VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL, sheet.image, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, 1, &region);
            }
            barriers(&self.device, commands, &leave, None);
        }
    }

    /// The semaphore from the previous copy, if nobody waited for it.
    pub(super) fn unseen(&self) -> Option<(VkSemaphore, u64)> {
        self.arrived().then_some((self.semaphore, 0))
    }

    /// The semaphore that this copy is to flip.
    pub(super) fn done(&self) -> Option<(VkSemaphore, u64)> {
        (self.semaphore != 0).then_some((self.semaphore, 0))
    }

    pub(super) fn sent(&self) {
        self.signalled.store(self.semaphore != 0, Ordering::Relaxed);
    }
}

const USAGE: u32 = VK_IMAGE_USAGE_TRANSFER_DST_BIT | VK_IMAGE_USAGE_TRANSFER_SRC_BIT | VK_IMAGE_USAGE_SAMPLED_BIT;
const OPAQUE: u32 = VK_EXTERNAL_MEMORY_HANDLE_TYPE_OPAQUE_FD_BIT;
const OPAQUE_SEMAPHORE: u32 = VK_EXTERNAL_SEMAPHORE_HANDLE_TYPE_OPAQUE_FD_BIT;

/// # Safety
/// `commands` is being recorded.
unsafe fn barriers(device: &Device, commands: VkCommandBuffer, images: &[VkImageMemoryBarrier2], memory: Option<&VkMemoryBarrier2>) {
    let info = VkDependencyInfo {
        memoryBarrierCount: u32::from(memory.is_some()),
        pMemoryBarriers: memory.map_or(null(), |m| m),
        imageMemoryBarrierCount: images.len() as u32,
        pImageMemoryBarriers: images.as_ptr(),
        ..Default::default()
    };
    // SAFETY: according to the above.
    unsafe { (device.f.vkCmdPipelineBarrier2)(commands, &info) };
}

/// The pictures in a session, and those that nobody has right now.
#[derive(Default)]
pub(super) struct Pool {
    size: (u32, u32),
    free: VecDeque<Arc<Image>>,
    made: usize,
    /// The GPU did not have room for more.
    full: bool,
}

/// How many pictures of that size may be on the GPU.
pub fn most(width: u32, height: u32, deep: bool) -> usize {
    (MEMORY / bytes(width, height, deep).max(1)).clamp(6, MOST as u64) as usize
}

impl Shared {
    /// A free picture for the visible part, or why it has to go through memory.
    pub(super) fn surface(self: &Arc<Self>, visible: (u32, u32, u32, u32)) -> Result<Surface, &'static str> {
        if let Some(why) = hinder(&self.device) {
            return Err(why);
        }
        const FULL: &str = "the memory on the GPU was not enough for a picture";
        let (x, y, width, height) = visible;
        let mut pool = lock(&self.pool);
        if pool.size != (width, height) {
            // The others disappear when they come back.
            *pool = Pool { size: (width, height), ..Pool::default() };
        }
        let most = most(width, height, self.deep);
        let image = match pool.free.pop_front() {
            Some(image) => image,
            None if pool.full || pool.made >= most => return Err(FULL),
            None => match Image::new(self, (width, height)) {
                Ok(image) => {
                    pool.made += 1;
                    Arc::new(image)
                }
                Err(_) => {
                    pool.full = true;
                    return Err(FULL);
                }
            },
        };
        Ok(Surface { shared: self.clone(), image, at: (x, y), memory: OnceLock::new() })
    }
}

/// A picture that is on the GPU. It can be drawn from there, and is fetched to
/// system memory if somebody wants to read it.
pub struct Surface {
    shared: Arc<Shared>,
    pub image: Arc<Image>,
    /// Where in the coded picture it starts.
    pub at: (u32, u32),
    memory: OnceLock<Pixels>,
}

impl Drop for Surface {
    fn drop(&mut self) {
        let mut pool = lock(&self.shared.pool);
        let sheet = &self.image.sheets[0];
        if pool.size == (sheet.width, sheet.height) {
            pool.free.push_back(self.image.clone());
        }
    }
}

impl Memory for Surface {
    fn plane(&self, index: usize) -> View<'_> {
        let pixels = self.memory.get_or_init(|| self.shared.load(&self.image, self.at).unwrap_or_else(|_| black(self.shared.width as usize, self.shared.height as usize, self.shared.deep)));
        match pixels {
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
        let sheet = &self.image.sheets[0];
        most(sheet.width, sheet.height, self.shared.deep).saturating_sub(OWN)
    }
}

/// What fetches a picture to system memory when somebody reads it.
pub(super) struct Loader {
    pub pool: VkCommandPool,
    commands: VkCommandBuffer,
    pub semaphore: VkSemaphore,
    value: u64,
    pub pixels: Option<Buffer>,
}

impl Shared {
    fn loader(&self) -> Res<Loader> {
        let (f, handle) = (&self.device.f, self.device.handle);
        let mut new = Loader { pool: 0, commands: 0, semaphore: 0, value: 0, pixels: None };
        // SAFETY: ordinary calls. What gets created before an error is removed.
        let made = unsafe {
            let mut make = || {
                let info = VkCommandPoolCreateInfo { flags: VK_COMMAND_POOL_CREATE_RESET_COMMAND_BUFFER_BIT, queueFamilyIndex: self.device.copy_family, ..Default::default() };
                self.device.check("vkCreateCommandPool", (f.vkCreateCommandPool)(handle, &info, null(), &mut new.pool))?;
                let info = VkCommandBufferAllocateInfo { commandPool: new.pool, level: VK_COMMAND_BUFFER_LEVEL_PRIMARY, commandBufferCount: 1, ..Default::default() };
                self.device.check("vkAllocateCommandBuffers", (f.vkAllocateCommandBuffers)(handle, &info, &mut new.commands))?;
                let kind = VkSemaphoreTypeCreateInfo { semaphoreType: VK_SEMAPHORE_TYPE_TIMELINE, ..Default::default() };
                let info = VkSemaphoreCreateInfo { pNext: (&raw const kind).cast(), ..Default::default() };
                self.device.check("vkCreateSemaphore", (f.vkCreateSemaphore)(handle, &info, null(), &mut new.semaphore))?;
                new.pixels = Some(self.pixels()?);
                Ok(())
            };
            make()
        };
        match made {
            Ok(()) => Ok(new),
            Err(why) => {
                self.unload(&new);
                Err(why)
            }
        }
    }

    pub(super) fn unload(&self, loader: &Loader) {
        if let Some(pixels) = &loader.pixels {
            self.free(pixels);
        }
        // SAFETY: the GPU is done with it, and null may be passed.
        unsafe {
            (self.device.f.vkDestroyCommandPool)(self.device.handle, loader.pool, null());
            (self.device.f.vkDestroySemaphore)(self.device.handle, loader.semaphore, null());
        }
    }

    /// Fetches a picture to system memory, and waits for it. The visible part
    /// ends up where it is in the coded picture.
    fn load(&self, image: &Image, (x, y): (u32, u32)) -> Res<Pixels> {
        let mut place = lock(&self.loader);
        if self.device.lost() {
            return Err(Fault::Gone("the GPU is gone".into()));
        }
        let loader = match &mut *place {
            Some(loader) => loader,
            place => place.insert(self.loader()?),
        };
        let pixels = loader.pixels.as_ref().ok_or("no buffer")?;
        let commands = loader.commands;
        let (back, leave) = (image.back(), image.leave(VK_IMAGE_LAYOUT_GENERAL, 0));
        let host = VkMemoryBarrier2 {
            srcStageMask: VK_PIPELINE_STAGE_2_COPY_BIT,
            srcAccessMask: VK_ACCESS_2_TRANSFER_WRITE_BIT,
            dstStageMask: VK_PIPELINE_STAGE_2_HOST_BIT,
            dstAccessMask: VK_ACCESS_2_HOST_READ_BIT,
            ..Default::default()
        };
        let one = if self.deep { 2 } else { 1 };
        let whole = u64::from(self.width) * u64::from(self.height) * one;
        record(&self.device, commands, || {
            // SAFETY: the picture is ours, and the buffer has room for the whole coded picture.
            unsafe {
                barriers(&self.device, commands, &back, None);
                for (n, sheet) in image.sheets.iter().enumerate() {
                    let row = self.width >> n;
                    let pixel = one * (1 + n as u64);
                    let region = VkBufferImageCopy {
                        bufferOffset: whole * n as u64 + (u64::from(y >> n) * u64::from(row) + u64::from(x >> n)) * pixel,
                        bufferRowLength: row,
                        imageSubresource: VkImageSubresourceLayers { aspectMask: VK_IMAGE_ASPECT_COLOR_BIT, layerCount: 1, ..Default::default() },
                        imageExtent: VkExtent3D { width: sheet.width, height: sheet.height, depth: 1 },
                        ..Default::default()
                    };
                    (self.device.f.vkCmdCopyImageToBuffer)(commands, sheet.image, VK_IMAGE_LAYOUT_GENERAL, pixels.handle, 1, &region);
                }
                barriers(&self.device, commands, &leave, Some(&host));
            }
        })?;
        loader.value += 1;
        let value = loader.value;
        submit(&self.device, true, commands, &[], &[(loader.semaphore, value)])?;
        self.wait(loader.semaphore, value)?;
        self.deliver(pixels)
    }
}

/// Can the GPU make such images?
pub(super) fn exportable(ask: impl Fn(&VkPhysicalDeviceImageFormatInfo2, &mut VkImageFormatProperties2) -> VkResult) -> bool {
    [VK_FORMAT_R8_UNORM, VK_FORMAT_R8G8_UNORM].into_iter().all(|format| {
        let outside = VkPhysicalDeviceExternalImageFormatInfo { handleType: OPAQUE, ..Default::default() };
        let info = VkPhysicalDeviceImageFormatInfo2 {
            pNext: (&raw const outside).cast(),
            format,
            r#type: VK_IMAGE_TYPE_2D,
            tiling: VK_IMAGE_TILING_OPTIMAL,
            usage: USAGE,
            ..Default::default()
        };
        let mut answer = VkExternalImageFormatProperties::default();
        let mut all = VkImageFormatProperties2 { pNext: (&raw mut answer).cast(), ..Default::default() };
        ask(&info, &mut all) == VK_SUCCESS && answer.externalMemoryProperties.externalMemoryFeatures & VK_EXTERNAL_MEMORY_FEATURE_EXPORTABLE_BIT != 0
    })
}
