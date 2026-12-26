//! Bilder som OpenGL ritar direkt ur kortets minne.
//!
//! Avkodarens egna bilder går inte att lämna ut, så kopian som annars går till
//! datorns minne går i stället till två vanliga bilder på kortet: en för
//! ljusstyrkan och en med båda färgerna. Den som ritar öppnar deras minne en
//! gång (src/gl/share.rs), och bilderna används om och om igen.
use std::any::Any;
use std::collections::VecDeque;
use std::ptr::null;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Mutex, OnceLock};

use super::device::{Device, Res, lock};
use super::session::{Buffer, Shared, bytes, record, submit};
use super::vk::*;
use crate::video::card::{Codec, Fault};
use crate::video::{Card, Memory, Pixels, Plane, View};

/// Så mycket av kortets minne får bilderna ta, och så många blir de som mest.
const MEMORY: u64 = 640 << 20;
const MOST: usize = 40;
/// Så många behöver avkodaren själv: de som väntar på sin tur, är på väg eller
/// ritas. Resten kan ligga färdiga i förväg.
const OWN: usize = 24;

/// Kortet och drivrutinen, som både Vulkan och OpenGL känner dem.
pub type Key = [u8; 32];

/// De som ritar just nu, och på vilka kort. Utan dem går bilderna genom minnet.
static VIEWERS: Mutex<Vec<Key>> = Mutex::new(Vec::new());

/// Någon som kan rita ur minnet på det här kortet, så länge den här finns.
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

/// Varför den som ritar inte kunde ta emot, senast det hände.
static REFUSED: Mutex<Option<&str>> = Mutex::new(None);

pub fn refuse(why: &'static str) {
    *lock(&REFUSED) = Some(why);
}

/// Kan någon rita direkt från kortet som avkodar `codec`? För den som provar.
pub fn reachable(codec: Codec) -> Result<(), String> {
    let device = Device::get(codec, false).map_err(|fault| fault.why().to_string())?;
    hinder(&device).map_or(Ok(()), |why| Err(why.into()))
}

/// Varför bilderna inte kan ritas från det här kortet just nu.
fn hinder(device: &Device) -> Option<&'static str> {
    if device.share.is_none() {
        return Some("kortet kan inte lämna ut sitt minne");
    }
    let viewers = lock(&VIEWERS);
    match &viewers[..] {
        viewers if viewers.contains(&device.card.key) => None,
        [] => Some(lock(&REFUSED).unwrap_or("OpenGL har inte börjat rita")),
        _ => Some("OpenGL ritar på ett annat kort"),
    }
}

/// Ett plan i en bild som går att lämna ut.
pub struct Sheet {
    pub(super) image: VkImage,
    memory: VkDeviceMemory,
    /// Minnets storlek.
    pub size: u64,
    pub width: u32,
    pub height: u32,
}

/// En bild som går att lämna ut. Bara den som har den i en `Surface` rör den.
pub struct Image {
    device: Arc<Device>,
    /// Skiljer den från alla andra, också de som är borta.
    pub id: u64,
    pub sheets: [Sheet; 2],
    /// Slår om när kopian är klar, om kortet kan lämna ut den. Annars noll.
    semaphore: VkSemaphore,
    /// Ingen har väntat på semaforen än.
    signalled: AtomicBool,
}

impl Drop for Image {
    fn drop(&mut self) {
        if self.device.hung() {
            return;
        }
        let (f, handle) = (&self.device.f, self.device.handle);
        // SAFETY: bara den som har bilden når den, och kortet är klart med den.
        // OpenGL håller i sitt eget minne. Noll får lämnas.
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
        // SAFETY: anropen följer specifikationen. Det som hinner skapas före
        // ett fel tas bort när `new` släpps.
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

    /// Öppnar minnet för ett plan. Den som får numret ska stänga det, eller
    /// lämna det till den som gör det.
    pub fn memory(&self, sheet: usize) -> Result<i32, Fault> {
        let share = self.device.share.as_ref().ok_or("kortet delar inte minne")?;
        let info = VkMemoryGetFdInfoKHR { memory: self.sheets[sheet].memory, handleType: OPAQUE, ..Default::default() };
        let mut file = -1;
        // SAFETY: minnet är skapat för att lämnas ut.
        self.device.check("vkGetMemoryFdKHR", unsafe { (share.memory)(self.device.handle, &info, &mut file) })?;
        Ok(file)
    }

    /// Öppnar semaforen, om det finns en. Som `memory`.
    pub fn semaphore(&self) -> Result<Option<i32>, Fault> {
        let Some(open) = self.device.share.as_ref().and_then(|share| share.semaphore) else { return Ok(None) };
        let info = VkSemaphoreGetFdInfoKHR { semaphore: self.semaphore, handleType: OPAQUE_SEMAPHORE, ..Default::default() };
        let mut file = -1;
        // SAFETY: semaforen är skapad för att lämnas ut.
        self.device.check("vkGetSemaphoreFdKHR", unsafe { open(self.device.handle, &info, &mut file) })?;
        Ok(Some(file))
    }

    /// Sant en gång för varje kopia: den som får det ska vänta på semaforen.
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

    /// Tomma, redo att skrivas.
    fn fresh(&self) -> [VkImageMemoryBarrier2; 2] {
        self.sheets.each_ref().map(|sheet| VkImageMemoryBarrier2 {
            srcStageMask: VK_PIPELINE_STAGE_2_COPY_BIT,
            srcAccessMask: VK_ACCESS_2_TRANSFER_WRITE_BIT,
            dstStageMask: VK_PIPELINE_STAGE_2_COPY_BIT,
            dstAccessMask: VK_ACCESS_2_TRANSFER_WRITE_BIT,
            ..Self::barrier(sheet, VK_IMAGE_LAYOUT_UNDEFINED, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL)
        })
    }

    /// Till OpenGL, som läser dem i den allmänna layouten.
    fn leave(&self, from: VkImageLayout, access: u64) -> [VkImageMemoryBarrier2; 2] {
        self.sheets.each_ref().map(|sheet| VkImageMemoryBarrier2 {
            srcStageMask: VK_PIPELINE_STAGE_2_COPY_BIT,
            srcAccessMask: access,
            srcQueueFamilyIndex: self.device.copy_family,
            dstQueueFamilyIndex: VK_QUEUE_FAMILY_EXTERNAL,
            ..Self::barrier(sheet, from, VK_IMAGE_LAYOUT_GENERAL)
        })
    }

    /// Och tillbaka, för att läsas här.
    fn back(&self) -> [VkImageMemoryBarrier2; 2] {
        self.sheets.each_ref().map(|sheet| VkImageMemoryBarrier2 {
            dstStageMask: VK_PIPELINE_STAGE_2_COPY_BIT,
            dstAccessMask: VK_ACCESS_2_TRANSFER_READ_BIT,
            srcQueueFamilyIndex: VK_QUEUE_FAMILY_EXTERNAL,
            dstQueueFamilyIndex: self.device.copy_family,
            ..Self::barrier(sheet, VK_IMAGE_LAYOUT_GENERAL, VK_IMAGE_LAYOUT_GENERAL)
        })
    }

    /// Kopierar det synliga ur avkodarens bild. Bilden ligger i `layer` av
    /// `source`, i layouten för att kopieras ur.
    ///
    /// # Safety
    /// `commands` spelas in, och `source` är en bild i vårt format.
    pub(super) unsafe fn fill(&self, commands: VkCommandBuffer, source: VkImage, layer: u32, (x, y): (u32, u32)) {
        let f = &self.device.f;
        let (fresh, leave) = (self.fresh(), self.leave(VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, VK_ACCESS_2_TRANSFER_WRITE_BIT));
        // SAFETY: enligt ovan.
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

    /// Semaforen från förra kopian, om ingen väntade på den.
    pub(super) fn unseen(&self) -> Option<(VkSemaphore, u64)> {
        self.arrived().then_some((self.semaphore, 0))
    }

    /// Semaforen som den här kopian ska slå om.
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
/// `commands` spelas in.
unsafe fn barriers(device: &Device, commands: VkCommandBuffer, images: &[VkImageMemoryBarrier2], memory: Option<&VkMemoryBarrier2>) {
    let info = VkDependencyInfo {
        memoryBarrierCount: u32::from(memory.is_some()),
        pMemoryBarriers: memory.map_or(null(), |m| m),
        imageMemoryBarrierCount: images.len() as u32,
        pImageMemoryBarriers: images.as_ptr(),
        ..Default::default()
    };
    // SAFETY: enligt ovan.
    unsafe { (device.f.vkCmdPipelineBarrier2)(commands, &info) };
}

/// Bilderna i en session, och de som ingen har just nu.
#[derive(Default)]
pub(super) struct Pool {
    size: (u32, u32),
    free: VecDeque<Arc<Image>>,
    made: usize,
    /// Kortet hade inte plats för fler.
    full: bool,
}

fn most(width: u32, height: u32, deep: bool) -> usize {
    (MEMORY / bytes(width, height, deep).max(1)).clamp(6, MOST as u64) as usize
}

impl Shared {
    /// En ledig bild för den synliga delen, eller varför den får gå genom minnet.
    pub(super) fn surface(self: &Arc<Self>, visible: (u32, u32, u32, u32)) -> Result<Surface, &'static str> {
        if let Some(why) = hinder(&self.device) {
            return Err(why);
        }
        const FULL: &str = "minnet på kortet räckte inte till en bild";
        let (x, y, width, height) = visible;
        let mut pool = lock(&self.pool);
        if pool.size != (width, height) {
            // De andra försvinner när de kommer tillbaka.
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

/// En bild som ligger på kortet. Den går att rita därifrån, och hämtas till
/// datorns minne om någon vill läsa den.
pub struct Surface {
    shared: Arc<Shared>,
    pub image: Arc<Image>,
    /// Var i den kodade bilden den börjar.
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
        let pixels = self.memory.get_or_init(|| self.shared.load(&self.image, self.at).unwrap_or_else(|_| self.black()));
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

impl Surface {
    /// När kortet är borta och bilden med det.
    fn black(&self) -> Pixels {
        let (width, height) = (self.shared.width as usize, self.shared.height as usize);
        let plane = |n: usize, value: u16| {
            let (w, h) = (width >> n, height >> n);
            (vec![value; w * h], w)
        };
        let all = [plane(0, 16), plane(1, 128), plane(1, 128)];
        if self.shared.deep {
            return all.map(|(data, stride)| Plane { data: data.into_iter().map(|v| v << 2).collect::<Vec<u16>>(), stride }).into();
        }
        all.map(|(data, stride)| Plane { data: data.into_iter().map(|v| v as u8).collect::<Vec<u8>>(), stride }).into()
    }
}

/// Det som hämtar en bild till datorns minne när någon läser den.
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
        // SAFETY: vanliga anrop. Det som hinner skapas före ett fel tas bort.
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
        // SAFETY: kortet är klart med det, och noll får lämnas.
        unsafe {
            (self.device.f.vkDestroyCommandPool)(self.device.handle, loader.pool, null());
            (self.device.f.vkDestroySemaphore)(self.device.handle, loader.semaphore, null());
        }
    }

    /// Hämtar en bild till datorns minne, och väntar på den. Den synliga delen
    /// hamnar där den ligger i den kodade bilden.
    fn load(&self, image: &Image, (x, y): (u32, u32)) -> Res<Pixels> {
        let mut place = lock(&self.loader);
        if self.device.lost() {
            return Err(Fault::Gone("kortet är borta".into()));
        }
        let loader = match &mut *place {
            Some(loader) => loader,
            place => place.insert(self.loader()?),
        };
        let pixels = loader.pixels.as_ref().ok_or("ingen buffert")?;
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
            // SAFETY: bilden är vår, och bufferten rymmer hela den kodade bilden.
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

/// Kan kortet göra sådana bilder?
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
