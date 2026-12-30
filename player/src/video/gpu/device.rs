//! The driver and the GPU: loaded only when somebody wants to decode on the GPU.
use std::ffi::{CStr, c_char};
use std::ptr::null;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex, MutexGuard};

use super::vk::*;
use crate::video::card::{Codec, Fault};

/// Errors that are only text mean that the GPU will not do for the stream.
pub type Res<T> = Result<T, Fault>;

pub(super) fn lock<T>(mutex: &Mutex<T>) -> MutexGuard<'_, T> {
    mutex.lock().unwrap_or_else(|e| e.into_inner())
}

impl Codec {
    pub(super) fn operation(self) -> u32 {
        match self {
            Self::H264 => VK_VIDEO_CODEC_OPERATION_DECODE_H264_BIT_KHR,
            Self::Hevc => VK_VIDEO_CODEC_OPERATION_DECODE_H265_BIT_KHR,
            Self::Vp9 => VK_VIDEO_CODEC_OPERATION_DECODE_VP9_BIT_KHR,
            Self::Av1 => VK_VIDEO_CODEC_OPERATION_DECODE_AV1_BIT_KHR,
        }
    }

    fn extension(self) -> &'static CStr {
        match self {
            Self::H264 => VK_KHR_VIDEO_DECODE_H264_EXTENSION_NAME,
            Self::Hevc => VK_KHR_VIDEO_DECODE_H265_EXTENSION_NAME,
            Self::Vp9 => VK_KHR_VIDEO_DECODE_VP9_EXTENSION_NAME,
            Self::Av1 => VK_KHR_VIDEO_DECODE_AV1_EXTENSION_NAME,
        }
    }
}

macro_rules! functions {
    ($name:ident; $($field:ident: $kind:ident,)*) => {
        #[allow(non_snake_case)]
        pub struct $name { $(pub $field: $kind,)* }

        impl $name {
            /// # Safety
            /// `find` gives the function with that name, or nothing.
            unsafe fn load(find: impl Fn(*const c_char) -> Option<unsafe extern "system" fn()>) -> Res<Self> {
                Ok(Self { $($field: {
                    let found = find(concat!(stringify!($field), "\0").as_ptr().cast()).ok_or(concat!(stringify!($field), " is missing"))?;
                    // SAFETY: the function with that name has the type.
                    unsafe { std::mem::transmute::<unsafe extern "system" fn(), $kind>(found) }
                },)* })
            }
        }
    };
}

functions! { InstanceFunctions;
    vkDestroyInstance: PFN_vkDestroyInstance,
    vkEnumeratePhysicalDevices: PFN_vkEnumeratePhysicalDevices,
    vkGetPhysicalDeviceProperties2: PFN_vkGetPhysicalDeviceProperties2,
    vkGetPhysicalDeviceFeatures2: PFN_vkGetPhysicalDeviceFeatures2,
    vkGetPhysicalDeviceMemoryProperties: PFN_vkGetPhysicalDeviceMemoryProperties,
    vkGetPhysicalDeviceQueueFamilyProperties2: PFN_vkGetPhysicalDeviceQueueFamilyProperties2,
    vkEnumerateDeviceExtensionProperties: PFN_vkEnumerateDeviceExtensionProperties,
    vkCreateDevice: PFN_vkCreateDevice,
    vkGetDeviceProcAddr: PFN_vkGetDeviceProcAddr,
    vkGetPhysicalDeviceImageFormatProperties2: PFN_vkGetPhysicalDeviceImageFormatProperties2,
    vkGetPhysicalDeviceExternalSemaphoreProperties: PFN_vkGetPhysicalDeviceExternalSemaphoreProperties,
}

functions! { VideoFunctions;
    vkGetPhysicalDeviceVideoCapabilitiesKHR: PFN_vkGetPhysicalDeviceVideoCapabilitiesKHR,
    vkGetPhysicalDeviceVideoFormatPropertiesKHR: PFN_vkGetPhysicalDeviceVideoFormatPropertiesKHR,
}

functions! { DeviceFunctions;
    vkDestroyDevice: PFN_vkDestroyDevice,
    vkGetDeviceQueue: PFN_vkGetDeviceQueue,
    vkQueueSubmit2: PFN_vkQueueSubmit2,
    vkDeviceWaitIdle: PFN_vkDeviceWaitIdle,
    vkAllocateMemory: PFN_vkAllocateMemory,
    vkFreeMemory: PFN_vkFreeMemory,
    vkMapMemory: PFN_vkMapMemory,
    vkInvalidateMappedMemoryRanges: PFN_vkInvalidateMappedMemoryRanges,
    vkCreateBuffer: PFN_vkCreateBuffer,
    vkDestroyBuffer: PFN_vkDestroyBuffer,
    vkGetBufferMemoryRequirements: PFN_vkGetBufferMemoryRequirements,
    vkBindBufferMemory: PFN_vkBindBufferMemory,
    vkCreateImage: PFN_vkCreateImage,
    vkDestroyImage: PFN_vkDestroyImage,
    vkGetImageMemoryRequirements: PFN_vkGetImageMemoryRequirements,
    vkBindImageMemory: PFN_vkBindImageMemory,
    vkCreateImageView: PFN_vkCreateImageView,
    vkDestroyImageView: PFN_vkDestroyImageView,
    vkCreateSemaphore: PFN_vkCreateSemaphore,
    vkDestroySemaphore: PFN_vkDestroySemaphore,
    vkWaitSemaphores: PFN_vkWaitSemaphores,
    vkCreateQueryPool: PFN_vkCreateQueryPool,
    vkDestroyQueryPool: PFN_vkDestroyQueryPool,
    vkGetQueryPoolResults: PFN_vkGetQueryPoolResults,
    vkCreateCommandPool: PFN_vkCreateCommandPool,
    vkDestroyCommandPool: PFN_vkDestroyCommandPool,
    vkAllocateCommandBuffers: PFN_vkAllocateCommandBuffers,
    vkBeginCommandBuffer: PFN_vkBeginCommandBuffer,
    vkEndCommandBuffer: PFN_vkEndCommandBuffer,
    vkCmdPipelineBarrier2: PFN_vkCmdPipelineBarrier2,
    vkCmdCopyImageToBuffer: PFN_vkCmdCopyImageToBuffer,
    vkCmdCopyImage: PFN_vkCmdCopyImage,
    vkCmdResetQueryPool: PFN_vkCmdResetQueryPool,
    vkCmdBeginQuery: PFN_vkCmdBeginQuery,
    vkCmdEndQuery: PFN_vkCmdEndQuery,
    vkCreateVideoSessionKHR: PFN_vkCreateVideoSessionKHR,
    vkDestroyVideoSessionKHR: PFN_vkDestroyVideoSessionKHR,
    vkGetVideoSessionMemoryRequirementsKHR: PFN_vkGetVideoSessionMemoryRequirementsKHR,
    vkBindVideoSessionMemoryKHR: PFN_vkBindVideoSessionMemoryKHR,
    vkCreateVideoSessionParametersKHR: PFN_vkCreateVideoSessionParametersKHR,
    vkDestroyVideoSessionParametersKHR: PFN_vkDestroyVideoSessionParametersKHR,
    vkCmdBeginVideoCodingKHR: PFN_vkCmdBeginVideoCodingKHR,
    vkCmdControlVideoCodingKHR: PFN_vkCmdControlVideoCodingKHR,
    vkCmdDecodeVideoKHR: PFN_vkCmdDecodeVideoKHR,
    vkCmdEndVideoCodingKHR: PFN_vkCmdEndVideoCodingKHR,
}

/// What opens memory and semaphores for OpenGL.
pub(super) struct Share {
    pub memory: PFN_vkGetMemoryFdKHR,
    pub semaphore: Option<PFN_vkGetSemaphoreFdKHR>,
}

/// Errors from Vulkan with their name. Only what depends on the stream or
/// the driver is permanent.
pub(super) fn check(what: &str, result: VkResult) -> Res<()> {
    let name = match result {
        VK_SUCCESS => return Ok(()),
        VK_ERROR_DEVICE_LOST => "the GPU was lost",
        VK_ERROR_OUT_OF_DEVICE_MEMORY => "the memory on the GPU is full",
        VK_ERROR_OUT_OF_HOST_MEMORY => "the memory is full",
        VK_ERROR_INITIALIZATION_FAILED => "the driver could not be started",
        VK_ERROR_INCOMPATIBLE_DRIVER => return Err(Fault::Missing(format!("{what}: no driver fits"))),
        VK_ERROR_VIDEO_PROFILE_OPERATION_NOT_SUPPORTED_KHR | VK_ERROR_VIDEO_PROFILE_FORMAT_NOT_SUPPORTED_KHR | VK_ERROR_VIDEO_PROFILE_CODEC_NOT_SUPPORTED_KHR => {
            return Err("the GPU can't handle the format".into());
        }
        _ => return Err(Fault::Gone(format!("{what}: error {result}"))),
    };
    Err(Fault::Gone(format!("{what}: {name}")))
}

/// The system's Vulkan.
#[cfg(any(target_os = "linux", target_os = "android"))]
pub(super) fn loader() -> Res<PFN_vkGetInstanceProcAddr> {
    let library = crate::library::open(&[c"libvulkan.so.1", c"libvulkan.so"]).ok_or_else(|| Fault::Missing("Vulkan is not on this computer".into()))?;
    // SAFETY: the library is open, and the function has the type.
    unsafe { Ok(std::mem::transmute::<*mut std::ffi::c_void, PFN_vkGetInstanceProcAddr>(crate::library::find(library, c"vkGetInstanceProcAddr")?)) }
}

/// The system's Vulkan, only from Windows' own folder, so that nobody can put another one next to the app.
#[cfg(target_os = "windows")]
pub(super) fn loader() -> Res<PFN_vkGetInstanceProcAddr> {
    let found = crate::library::system32("vulkan-1.dll", c"vkGetInstanceProcAddr").ok_or_else(|| Fault::Missing("Vulkan is not on this computer".into()))?;
    // SAFETY: the function has that type.
    Ok(unsafe { std::mem::transmute::<*mut std::ffi::c_void, PFN_vkGetInstanceProcAddr>(found) })
}

#[cfg(not(any(target_os = "linux", target_os = "android", target_os = "windows")))]
pub(super) fn loader() -> Res<PFN_vkGetInstanceProcAddr> {
    Err("decoding on the GPU does not exist for this system yet".into())
}

pub(super) struct Instance {
    handle: VkInstance,
    f: InstanceFunctions,
    video: VideoFunctions,
}

impl Instance {
    pub(super) fn new(get: PFN_vkGetInstanceProcAddr) -> Res<Self> {
        // SAFETY: the calls follow the specification, and the pointers live until they are done.
        unsafe {
            let create = get(0, c"vkCreateInstance".as_ptr()).ok_or("vkCreateInstance is missing")?;
            let create = std::mem::transmute::<unsafe extern "system" fn(), PFN_vkCreateInstance>(create);
            let app = VkApplicationInfo { apiVersion: API_1_3, pEngineName: c"dopeplayer".as_ptr(), ..Default::default() };
            let info = VkInstanceCreateInfo { pApplicationInfo: &app, ..Default::default() };
            let mut handle = 0;
            check("vkCreateInstance", create(&info, null(), &mut handle))?;
            let find = |name| get(handle, name);
            Ok(Self { handle, f: InstanceFunctions::load(find)?, video: VideoFunctions::load(find)? })
        }
    }
}

impl Drop for Instance {
    fn drop(&mut self) {
        // SAFETY: nothing that belongs to the instance is left.
        unsafe { (self.f.vkDestroyInstance)(self.handle, null()) }
    }
}

const API_1_3: u32 = 1 << 22 | 3 << 12;

/// What we know about a GPU before it is opened.
pub struct Card {
    pub(super) handle: VkPhysicalDevice,
    pub name: String,
    pub driver: String,
    pub api: (u32, u32, u32),
    kind: VkPhysicalDeviceType,
    pub(super) codecs: Vec<Codec>,
    /// The queue that decodes, what it can handle, and whether it says how it went.
    pub(super) decode: Option<(u32, u32, bool)>,
    /// The queue that copies.
    pub(super) copy: Option<u32>,
    /// The GPU and the driver, for OpenGL to recognize them.
    pub(super) key: super::share::Key,
    /// The GPU can hand out memory, and semaphores.
    pub(super) shares: (bool, bool),
    /// What is missing, if the GPU cannot be used.
    pub missing: Option<String>,
}

pub(super) fn text(chars: &[c_char]) -> String {
    let bytes: Vec<u8> = chars.iter().take_while(|&&c| c != 0).map(|&c| c as u8).collect();
    String::from_utf8_lossy(&bytes).into_owned()
}

impl Instance {
    pub(super) fn cards(&self) -> Res<Vec<Card>> {
        let mut count = 0;
        // SAFETY: first the count, then that many.
        let handles = unsafe {
            check("vkEnumeratePhysicalDevices", (self.f.vkEnumeratePhysicalDevices)(self.handle, &mut count, std::ptr::null_mut()))?;
            let mut handles = vec![0; count as usize];
            let result = (self.f.vkEnumeratePhysicalDevices)(self.handle, &mut count, handles.as_mut_ptr());
            if result != VK_INCOMPLETE {
                check("vkEnumeratePhysicalDevices", result)?;
            }
            handles.truncate(count as usize);
            handles
        };
        Ok(handles.into_iter().map(|handle| self.card(handle)).collect())
    }

    fn card(&self, handle: VkPhysicalDevice) -> Card {
        let mut id = VkPhysicalDeviceIDProperties::default();
        let mut driver = VkPhysicalDeviceDriverProperties { pNext: (&raw mut id).cast(), ..Default::default() };
        let mut properties = VkPhysicalDeviceProperties2 { pNext: (&raw mut driver).cast(), ..Default::default() };
        // SAFETY: the chains point at what lives here.
        unsafe { (self.f.vkGetPhysicalDeviceProperties2)(handle, &mut properties) };
        let p = &properties.properties;
        let mut card = Card {
            handle,
            name: text(&p.deviceName),
            driver: format!("{} {}", text(&driver.driverName), text(&driver.driverInfo)).trim().into(),
            api: (p.apiVersion >> 22 & 0x7f, p.apiVersion >> 12 & 0x3ff, p.apiVersion & 0xfff),
            kind: p.deviceType,
            codecs: Vec::new(),
            decode: None,
            copy: None,
            key: std::array::from_fn(|n| if n < 16 { id.deviceUUID[n] } else { id.driverUUID[n - 16] }),
            shares: (false, false),
            missing: None,
        };
        if p.apiVersion < API_1_3 {
            card.missing = Some("Vulkan 1.3".into());
            return card;
        }
        let extensions = self.extensions(handle);
        let has = |name: &CStr| extensions.iter().any(|e| text(&e.extensionName).as_bytes() == name.to_bytes());
        for name in NEEDED {
            if !has(name) {
                card.missing = Some(name.to_string_lossy().into_owned());
                return card;
            }
        }
        let families = self.families(handle);
        let both = CODECS.iter().map(|c| c.operation()).sum::<u32>();
        card.decode = families
            .iter()
            .enumerate()
            .filter(|(_, (f, (operations, _)))| f.queueCount > 0 && f.queueFlags & VK_QUEUE_VIDEO_DECODE_BIT_KHR != 0 && operations & both != 0)
            .max_by_key(|(i, (_, (operations, _)))| ((operations & both).count_ones(), std::cmp::Reverse(*i)))
            .map(|(i, (_, (operations, status)))| (i as u32, *operations, *status));
        let Some((family, operations, _)) = card.decode else {
            card.missing = Some("a queue that decodes".into());
            return card;
        };
        card.codecs = CODECS.into_iter().filter(|c| operations & c.operation() != 0 && has(c.extension())).collect();
        if card.codecs.contains(&Codec::Vp9) && !self.vp9(handle) {
            card.codecs.retain(|&c| c != Codec::Vp9);
        }
        // Preferably a compute queue, which does not disturb the one drawing. A
        // queue only for copying may require coarser blocks than we have.
        let find = |want: u32, not: u32| {
            families.iter().position(|(f, _)| f.queueCount > 0 && f.queueFlags & want != 0 && f.queueFlags & not == 0).map(|i| i as u32)
        };
        card.copy = find(VK_QUEUE_COMPUTE_BIT, VK_QUEUE_GRAPHICS_BIT).or_else(|| find(VK_QUEUE_GRAPHICS_BIT | VK_QUEUE_COMPUTE_BIT, 0)).or_else(|| {
            let f = &families[family as usize].0;
            let fine = f.minImageTransferGranularity.width == 1 && f.minImageTransferGranularity.height == 1;
            (f.queueFlags & VK_QUEUE_TRANSFER_BIT != 0 && fine).then_some(family)
        });
        // The queue must also be able to copy from and to any pixel.
        let free = card.copy.is_some_and(|copy| families[copy as usize].0.queueFlags & (VK_QUEUE_GRAPHICS_BIT | VK_QUEUE_COMPUTE_BIT) != 0);
        // SAFETY: an ordinary call, with chains that are alive.
        let ask = |info: &_, out: &mut _| unsafe { (self.f.vkGetPhysicalDeviceImageFormatProperties2)(handle, info, out) };
        let memory = free && has(VK_KHR_EXTERNAL_MEMORY_FD_EXTENSION_NAME) && super::share::exportable(ask);
        let info = VkPhysicalDeviceExternalSemaphoreInfo { handleType: VK_EXTERNAL_SEMAPHORE_HANDLE_TYPE_OPAQUE_FD_BIT, ..Default::default() };
        let mut answer = VkExternalSemaphoreProperties::default();
        // SAFETY: an ordinary call.
        unsafe { (self.f.vkGetPhysicalDeviceExternalSemaphoreProperties)(handle, &info, &mut answer) };
        let semaphore = answer.externalSemaphoreFeatures & VK_EXTERNAL_SEMAPHORE_FEATURE_EXPORTABLE_BIT != 0;
        card.shares = (memory, memory && semaphore && has(VK_KHR_EXTERNAL_SEMAPHORE_FD_EXTENSION_NAME));
        if card.copy.is_none() {
            card.missing = Some("a queue that copies pictures".into());
        } else if card.codecs.is_empty() {
            card.missing = Some("the extensions for the formats".into());
        } else if !self.features(handle) {
            card.missing = Some("synchronization2, timelineSemaphore or samplerYcbcrConversion".into());
        }
        card
    }

    pub(super) fn extensions(&self, handle: VkPhysicalDevice) -> Vec<VkExtensionProperties> {
        let mut count = 0;
        // SAFETY: as above.
        unsafe {
            (self.f.vkEnumerateDeviceExtensionProperties)(handle, null(), &mut count, std::ptr::null_mut());
            let mut list = vec![VkExtensionProperties::default(); count as usize];
            (self.f.vkEnumerateDeviceExtensionProperties)(handle, null(), &mut count, list.as_mut_ptr());
            list.truncate(count as usize);
            list
        }
    }

    /// The queues, what they decode and whether they say how it went.
    pub(super) fn families(&self, handle: VkPhysicalDevice) -> Vec<(VkQueueFamilyProperties, (u32, bool))> {
        let mut count = 0;
        // SAFETY: `video` and `status` stay in place while `families` points at them.
        unsafe {
            (self.f.vkGetPhysicalDeviceQueueFamilyProperties2)(handle, &mut count, std::ptr::null_mut());
            let mut status = vec![VkQueueFamilyQueryResultStatusPropertiesKHR::default(); count as usize];
            let mut video: Vec<_> = status
                .iter_mut()
                .map(|s| VkQueueFamilyVideoPropertiesKHR { pNext: (s as *mut VkQueueFamilyQueryResultStatusPropertiesKHR).cast(), ..Default::default() })
                .collect();
            let mut families: Vec<_> = video
                .iter_mut()
                .map(|v| VkQueueFamilyProperties2 { pNext: (v as *mut VkQueueFamilyVideoPropertiesKHR).cast(), ..Default::default() })
                .collect();
            (self.f.vkGetPhysicalDeviceQueueFamilyProperties2)(handle, &mut count, families.as_mut_ptr());
            let families: Vec<_> = families.iter().map(|f| f.queueFamilyProperties).collect();
            families.into_iter().zip(video.iter().zip(&status).map(|(v, s)| (v.videoCodecOperations, s.queryResultStatusSupport != 0))).collect()
        }
    }

    pub(super) fn memory(&self, handle: VkPhysicalDevice) -> VkPhysicalDeviceMemoryProperties {
        let mut memory = VkPhysicalDeviceMemoryProperties::default();
        // SAFETY: an ordinary call.
        unsafe { (self.f.vkGetPhysicalDeviceMemoryProperties)(handle, &mut memory) };
        memory
    }

    /// VP9 has to be enabled separately.
    fn vp9(&self, handle: VkPhysicalDevice) -> bool {
        let mut vp9 = VkPhysicalDeviceVideoDecodeVP9FeaturesKHR::default();
        let mut all = VkPhysicalDeviceFeatures2 { pNext: (&raw mut vp9).cast(), ..Default::default() };
        // SAFETY: as above.
        unsafe { (self.f.vkGetPhysicalDeviceFeatures2)(handle, &mut all) };
        vp9.videoDecodeVP9 != 0
    }

    fn features(&self, handle: VkPhysicalDevice) -> bool {
        let mut f13 = VkPhysicalDeviceVulkan13Features::default();
        let mut f12 = VkPhysicalDeviceVulkan12Features { pNext: (&raw mut f13).cast(), ..Default::default() };
        let mut f11 = VkPhysicalDeviceVulkan11Features { pNext: (&raw mut f12).cast(), ..Default::default() };
        let mut all = VkPhysicalDeviceFeatures2 { pNext: (&raw mut f11).cast(), ..Default::default() };
        // SAFETY: the chain points at what lives here.
        unsafe { (self.f.vkGetPhysicalDeviceFeatures2)(handle, &mut all) };
        f13.synchronization2 != 0 && f12.timelineSemaphore != 0 && f11.samplerYcbcrConversion != 0
    }
}

const CODECS: [Codec; 4] = [Codec::H264, Codec::Hevc, Codec::Vp9, Codec::Av1];
const NEEDED: [&CStr; 2] = [VK_KHR_VIDEO_QUEUE_EXTENSION_NAME, VK_KHR_VIDEO_DECODE_QUEUE_EXTENSION_NAME];

/// An opened GPU. Shared by all streams that are decoded on it.
pub struct Device {
    pub handle: VkDevice,
    pub f: DeviceFunctions,
    pub card: Card,
    pub decode_family: u32,
    pub copy_family: u32,
    /// The queues, which only one at a time may submit to.
    decode_queue: Mutex<VkQueue>,
    copy_queue: Option<Mutex<VkQueue>>,
    /// The GPU says afterwards whether a picture could be decoded.
    pub status: bool,
    pub(super) share: Option<Share>,
    memory: VkPhysicalDeviceMemoryProperties,
    lost: AtomicBool,
    /// It may still be working, so nothing may be torn down.
    hung: AtomicBool,
    // Last: the device must go before the instance.
    instance: Instance,
}

// SAFETY: the handles are numbers, and what requires one at a time is behind locks.
unsafe impl Send for Device {}
unsafe impl Sync for Device {}

impl Drop for Device {
    fn drop(&mut self) {
        // SAFETY: everything that belongs to the device holds an `Arc` to it, so nothing is left.
        unsafe { (self.f.vkDestroyDevice)(self.handle, null()) }
    }
}

/// What decides what the GPU has to handle.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Profile {
    pub codec: Codec,
    /// StdVideoH264ProfileIdc, StdVideoH265ProfileIdc, StdVideoVP9Profile or StdVideoAV1Profile.
    pub idc: u32,
    pub depth: u8,
    /// The pictures can be fields.
    pub interlaced: bool,
    /// The GPU applies film grain (AV1).
    pub grain: bool,
}

impl Profile {
    /// The description the way Vulkan wants it.
    pub fn with<R>(&self, f: impl FnOnce(&VkVideoProfileInfoKHR) -> R) -> R {
        let h264 = VkVideoDecodeH264ProfileInfoKHR {
            stdProfileIdc: self.idc as _,
            pictureLayout: if self.interlaced { VK_VIDEO_DECODE_H264_PICTURE_LAYOUT_INTERLACED_INTERLEAVED_LINES_BIT_KHR } else { VK_VIDEO_DECODE_H264_PICTURE_LAYOUT_PROGRESSIVE_KHR as u32 },
            ..Default::default()
        };
        let hevc = VkVideoDecodeH265ProfileInfoKHR { stdProfileIdc: self.idc as _, ..Default::default() };
        let vp9 = VkVideoDecodeVP9ProfileInfoKHR { stdProfile: self.idc as _, ..Default::default() };
        let av1 = VkVideoDecodeAV1ProfileInfoKHR { stdProfile: self.idc as _, filmGrainSupport: u32::from(self.grain), ..Default::default() };
        let bits = if self.depth > 8 { VK_VIDEO_COMPONENT_BIT_DEPTH_10_BIT_KHR } else { VK_VIDEO_COMPONENT_BIT_DEPTH_8_BIT_KHR };
        f(&VkVideoProfileInfoKHR {
            pNext: match self.codec {
                Codec::H264 => (&raw const h264).cast(),
                Codec::Hevc => (&raw const hevc).cast(),
                Codec::Vp9 => (&raw const vp9).cast(),
                Codec::Av1 => (&raw const av1).cast(),
            },
            videoCodecOperation: self.codec.operation(),
            chromaSubsampling: VK_VIDEO_CHROMA_SUBSAMPLING_420_BIT_KHR,
            lumaBitDepth: bits,
            chromaBitDepth: bits,
            ..Default::default()
        })
    }

    pub fn format(&self) -> VkFormat {
        if self.depth > 8 { VK_FORMAT_G10X6_B10X6R10X6_2PLANE_420_UNORM_3PACK16 } else { VK_FORMAT_G8_B8R8_2PLANE_420_UNORM }
    }
}

/// What the GPU can handle for a profile.
#[derive(Clone, Copy)]
pub struct Caps {
    pub min: (u32, u32),
    pub max: (u32, u32),
    /// The dimensions of the pictures must be evenly divisible by this.
    pub granularity: (u32, u32),
    /// Where the slices may start and how long they may be.
    pub offset_alignment: u64,
    pub size_alignment: u64,
    pub max_slots: u32,
    pub max_active: u32,
    /// StdVideoH264LevelIdc or StdVideoH265LevelIdc.
    pub max_level: u32,
    /// Every reference may be in an image of its own.
    pub separate: bool,
    /// The picture can be shown from the same memory that it is a reference in.
    pub coincide: bool,
    pub header: VkExtensionProperties,
    /// VkVideoCapabilityFlagsKHR and VkVideoDecodeCapabilityFlagsKHR.
    pub flags: (u32, u32),
}

pub(super) const USAGE_BOTH: u32 = VK_IMAGE_USAGE_VIDEO_DECODE_DPB_BIT_KHR | VK_IMAGE_USAGE_VIDEO_DECODE_DST_BIT_KHR | VK_IMAGE_USAGE_TRANSFER_SRC_BIT;
pub(super) const USAGE_DPB: u32 = VK_IMAGE_USAGE_VIDEO_DECODE_DPB_BIT_KHR;
pub(super) const USAGE_OUT: u32 = VK_IMAGE_USAGE_VIDEO_DECODE_DST_BIT_KHR | VK_IMAGE_USAGE_TRANSFER_SRC_BIT;

impl Instance {
    pub(super) fn caps(&self, card: VkPhysicalDevice, profile: &Profile) -> Res<Caps> {
        let mut h264 = VkVideoDecodeH264CapabilitiesKHR::default();
        let mut hevc = VkVideoDecodeH265CapabilitiesKHR::default();
        let mut vp9 = VkVideoDecodeVP9CapabilitiesKHR::default();
        let mut av1 = VkVideoDecodeAV1CapabilitiesKHR::default();
        let codec = match profile.codec {
            Codec::H264 => (&raw mut h264).cast(),
            Codec::Hevc => (&raw mut hevc).cast(),
            Codec::Vp9 => (&raw mut vp9).cast(),
            Codec::Av1 => (&raw mut av1).cast(),
        };
        let mut decode = VkVideoDecodeCapabilitiesKHR { pNext: codec, ..Default::default() };
        let mut all = VkVideoCapabilitiesKHR { pNext: (&raw mut decode).cast(), ..Default::default() };
        // SAFETY: the chains point at what lives here.
        let result = profile.with(|p| unsafe { (self.video.vkGetPhysicalDeviceVideoCapabilitiesKHR)(card, p, &mut all) });
        check("vkGetPhysicalDeviceVideoCapabilitiesKHR", result)?;
        let has = |usage| self.has_format(card, profile, usage);
        let coincide = decode.flags & VK_VIDEO_DECODE_CAPABILITY_DPB_AND_OUTPUT_COINCIDE_BIT_KHR != 0 && has(USAGE_BOTH);
        let distinct = decode.flags & VK_VIDEO_DECODE_CAPABILITY_DPB_AND_OUTPUT_DISTINCT_BIT_KHR != 0 && has(USAGE_DPB) && has(USAGE_OUT);
        // Grain is applied in an image of its own, also on GPUs that otherwise show from the picture memory.
        if !coincide && !distinct || profile.grain && !has(USAGE_OUT) {
            return Err("the GPU can't give the pictures in a format that we read".into());
        }
        Ok(Caps {
            min: (all.minCodedExtent.width, all.minCodedExtent.height),
            max: (all.maxCodedExtent.width, all.maxCodedExtent.height),
            granularity: (all.pictureAccessGranularity.width.max(1), all.pictureAccessGranularity.height.max(1)),
            offset_alignment: all.minBitstreamBufferOffsetAlignment.max(1),
            size_alignment: all.minBitstreamBufferSizeAlignment.max(1),
            max_slots: all.maxDpbSlots,
            max_active: all.maxActiveReferencePictures,
            max_level: match profile.codec {
                Codec::H264 => h264.maxLevelIdc as u32,
                Codec::Hevc => hevc.maxLevelIdc as u32,
                Codec::Vp9 => vp9.maxLevel as u32,
                Codec::Av1 => av1.maxLevel as u32,
            },
            separate: all.flags & VK_VIDEO_CAPABILITY_SEPARATE_REFERENCE_IMAGES_BIT_KHR != 0,
            coincide,
            header: all.stdHeaderVersion,
            flags: (all.flags, decode.flags),
        })
    }

    /// Does our format exist for that usage?
    fn has_format(&self, card: VkPhysicalDevice, profile: &Profile, usage: u32) -> bool {
        self.formats(card, profile, usage).is_ok_and(|all| {
            all.iter().any(|f| f.format == profile.format() && f.imageType == VK_IMAGE_TYPE_2D && f.imageTiling == VK_IMAGE_TILING_OPTIMAL && f.imageUsageFlags & usage == usage)
        })
    }

    pub(super) fn formats(&self, card: VkPhysicalDevice, profile: &Profile, usage: u32) -> Res<Vec<VkVideoFormatPropertiesKHR>> {
        profile.with(|p| {
            let list = VkVideoProfileListInfoKHR { profileCount: 1, pProfiles: p, ..Default::default() };
            let info = VkPhysicalDeviceVideoFormatInfoKHR { pNext: (&raw const list).cast(), imageUsage: usage, ..Default::default() };
            let mut count = 0;
            let name = "vkGetPhysicalDeviceVideoFormatPropertiesKHR";
            let ask = self.video.vkGetPhysicalDeviceVideoFormatPropertiesKHR;
            // SAFETY: as above.
            unsafe {
                check(name, ask(card, &info, &mut count, std::ptr::null_mut()))?;
                let mut formats = vec![VkVideoFormatPropertiesKHR::default(); count as usize];
                let result = ask(card, &info, &mut count, formats.as_mut_ptr());
                if result != VK_INCOMPLETE {
                    check(name, result)?;
                }
                formats.truncate(count as usize);
                Ok(formats)
            }
        })
    }

    fn open(self, card: Card) -> Res<Device> {
        let (Some((decode_family, _, status)), Some(copy_family)) = (card.decode, card.copy) else { return Err("the GPU lacks a queue".into()) };
        let priority = 1.0f32;
        let queue = |family| VkDeviceQueueCreateInfo { queueFamilyIndex: family, queueCount: 1, pQueuePriorities: &priority, ..Default::default() };
        let queues = [queue(decode_family), queue(copy_family)];
        let (memory_fd, semaphore_fd) = card.shares;
        let shares = [(memory_fd, VK_KHR_EXTERNAL_MEMORY_FD_EXTENSION_NAME), (semaphore_fd, VK_KHR_EXTERNAL_SEMAPHORE_FD_EXTENSION_NAME)];
        let shares = shares.into_iter().filter(|s| s.0).map(|s| s.1);
        let names: Vec<_> = NEEDED.into_iter().chain(card.codecs.iter().map(|c| c.extension())).chain(shares).map(CStr::as_ptr).collect();
        let mut vp9 = VkPhysicalDeviceVideoDecodeVP9FeaturesKHR { videoDecodeVP9: 1, ..Default::default() };
        let last = if card.codecs.contains(&Codec::Vp9) { (&raw mut vp9).cast() } else { std::ptr::null_mut() };
        let mut f13 = VkPhysicalDeviceVulkan13Features { pNext: last, synchronization2: 1, ..Default::default() };
        let mut f12 = VkPhysicalDeviceVulkan12Features { pNext: (&raw mut f13).cast(), timelineSemaphore: 1, ..Default::default() };
        let f11 = VkPhysicalDeviceVulkan11Features { pNext: (&raw mut f12).cast(), samplerYcbcrConversion: 1, ..Default::default() };
        let info = VkDeviceCreateInfo {
            pNext: (&raw const f11).cast(),
            queueCreateInfoCount: if copy_family == decode_family { 1 } else { 2 },
            pQueueCreateInfos: queues.as_ptr(),
            enabledExtensionCount: names.len() as u32,
            ppEnabledExtensionNames: names.as_ptr(),
            ..Default::default()
        };
        // SAFETY: everything pointed at lives here.
        unsafe {
            let mut handle = 0;
            check("vkCreateDevice", (self.f.vkCreateDevice)(card.handle, &info, null(), &mut handle))?;
            let get = self.f.vkGetDeviceProcAddr;
            let f = DeviceFunctions::load(|name| get(handle, name))?;
            let memory = self.memory(card.handle);
            let find = |wanted: bool, name: &CStr| if wanted { get(handle, name.as_ptr()) } else { None };
            type Any = unsafe extern "system" fn();
            let share = find(memory_fd, c"vkGetMemoryFdKHR").map(|open| Share {
                memory: std::mem::transmute::<Any, PFN_vkGetMemoryFdKHR>(open),
                semaphore: find(semaphore_fd, c"vkGetSemaphoreFdKHR").map(|open| std::mem::transmute::<Any, PFN_vkGetSemaphoreFdKHR>(open)),
            });
            let queue = |family| {
                let mut queue = 0;
                (f.vkGetDeviceQueue)(handle, family, 0, &mut queue);
                Mutex::new(queue)
            };
            let decode_queue = queue(decode_family);
            let copy_queue = (copy_family != decode_family).then(|| queue(copy_family));
            Ok(Device { handle, f, card, decode_family, copy_family, decode_queue, copy_queue, status, share, memory, lost: AtomicBool::new(false), hung: AtomicBool::new(false), instance: self })
        }
    }
}

/// Opened GPUs, kept until the next channel. A lost GPU is removed.
static OPEN: Mutex<Vec<Arc<Device>>> = Mutex::new(Vec::new());
/// How many times GPUs have been lost.
static LOSSES: std::sync::atomic::AtomicU32 = std::sync::atomic::AtomicU32::new(0);

impl Device {
    /// A GPU that decodes `codec`. With `any` a driver that
    /// computes on the CPU will do too.
    pub fn get(codec: Codec, any: bool) -> Res<Arc<Self>> {
        let mut open = lock(&OPEN);
        open.retain(|device| !device.lost());
        if let Some(device) = open.iter().find(|device| device.card.codecs.contains(&codec)) {
            return Ok(device.clone());
        }
        if LOSSES.load(Ordering::Relaxed) >= 3 {
            return Err("the GPU has been lost three times".into());
        }
        let device = Self::open(loader()?, codec, any)?;
        open.push(device.clone());
        Ok(device)
    }

    /// A separate one, which is not shared with anyone and is closed when it is dropped.
    pub fn fresh(codec: Codec) -> Res<Arc<Self>> {
        Self::open(loader()?, codec, false)
    }

    /// Opens a GPU through `get`, which is the system's or the tests'.
    pub fn open(get: PFN_vkGetInstanceProcAddr, codec: Codec, any: bool) -> Res<Arc<Self>> {
        let instance = Instance::new(get)?;
        let cards = instance.cards()?;
        let real = |c: &Card| any || matches!(c.kind, VK_PHYSICAL_DEVICE_TYPE_DISCRETE_GPU | VK_PHYSICAL_DEVICE_TYPE_INTEGRATED_GPU);
        let fits = |c: &Card| c.missing.is_none() && c.codecs.contains(&codec) && real(c);
        let why = match cards.iter().find(|c| c.missing.is_some()) {
            Some(card) => format!("{} lacks {}", card.name, card.missing.as_deref().unwrap_or_default()),
            None if cards.is_empty() => "Vulkan finds no GPU".into(),
            None => format!("no GPU decodes {codec:?}"),
        };
        // A driver that computes on the CPU is not a GPU.
        let none = if cards.iter().any(real) { Fault::Never(why) } else { Fault::Missing(why) };
        let device = instance.open(cards.into_iter().find(fits).ok_or(none)?).map(Arc::new)?;
        super::leave::guard();
        Ok(device)
    }

    /// The first real GPU, whatever it decodes.
    pub fn first() -> Res<Card> {
        let real = |c: &Card| matches!(c.kind, VK_PHYSICAL_DEVICE_TYPE_DISCRETE_GPU | VK_PHYSICAL_DEVICE_TYPE_INTEGRATED_GPU);
        Instance::new(loader()?)?.cards()?.into_iter().find(real).ok_or_else(|| Fault::Missing("Vulkan finds no GPU".into()))
    }

    pub fn lost(&self) -> bool {
        self.lost.load(Ordering::Relaxed)
    }

    /// Like `check`, but remembers that the GPU is gone.
    pub fn check(&self, what: &str, result: VkResult) -> Res<()> {
        if result == VK_ERROR_DEVICE_LOST {
            self.lose();
        }
        check(what, result)
    }

    /// The GPU does not respond, but may still be working.
    pub fn hang(&self) {
        self.hung.store(true, Ordering::Relaxed);
        self.lose();
    }

    pub fn hung(&self) -> bool {
        self.hung.load(Ordering::Relaxed)
    }

    pub fn lose(&self) {
        if !self.lost.swap(true, Ordering::Relaxed) {
            LOSSES.fetch_add(1, Ordering::Relaxed);
        }
    }

    pub fn caps(&self, profile: &Profile) -> Res<Caps> {
        self.instance.caps(self.card.handle, profile)
    }

    pub fn submit(&self, copy: bool, info: &VkSubmitInfo2) -> Res<()> {
        let queue = lock(self.copy_queue.as_ref().filter(|_| copy).unwrap_or(&self.decode_queue));
        // SAFETY: the caller has filled in `info`, and the queue is locked.
        self.check("vkQueueSubmit2", unsafe { (self.f.vkQueueSubmit2)(*queue, 1, info, 0) })
    }

    /// The memory type that fits best: `must` is required and `wish` is good to have.
    pub fn memory_type(&self, allowed: u32, must: u32, wish: u32) -> Res<(u32, u32)> {
        let types = &self.memory.memoryTypes[..self.memory.memoryTypeCount as usize];
        types
            .iter()
            .enumerate()
            .filter(|(i, t)| allowed & 1 << i != 0 && t.propertyFlags & must == must && t.propertyFlags & VK_MEMORY_PROPERTY_PROTECTED_BIT == 0)
            .max_by_key(|(i, t)| ((t.propertyFlags & wish).count_ones(), std::cmp::Reverse(*i)))
            .map(|(i, t)| (i as u32, t.propertyFlags))
            .ok_or("the GPU lacks the right kind of memory".into())
    }
}

#[cfg(all(test, target_os = "windows"))]
mod tests {
    /// Windows always has the library, or the error says that it is missing. A GPU that does not
    /// decode must be reported in plain text.
    #[test]
    fn systemets_vulkan_gar_att_ladda() {
        let get = super::loader().map_err(|e| e.why().to_string()).expect("Wine has vulkan-1.dll");
        // SAFETY: an ordinary call, which is allowed without an instance.
        assert!(unsafe { get(0, c"vkCreateInstance".as_ptr()) }.is_some());
        match super::Device::get(super::Codec::H264, false) {
            Ok(device) => println!("decodes on {}", device.card.name),
            Err(why) => {
                println!("no GPU: {}", why.why());
                assert!(!why.why().is_empty() && !why.why().contains("not for this system"));
            }
        }
    }
}
