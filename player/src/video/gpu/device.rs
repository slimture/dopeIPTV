//! Drivrutinen och kortet: laddas först när någon vill avkoda på kortet.
use std::ffi::{CStr, c_char};
use std::ptr::null;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex, MutexGuard};

use super::vk::*;
use crate::video::card::{Codec, Fault};

/// Fel som bara är text betyder att kortet inte duger för strömmen.
pub type Res<T> = Result<T, Fault>;

impl From<String> for Fault {
    fn from(why: String) -> Self {
        Self::Never(why)
    }
}

impl From<&str> for Fault {
    fn from(why: &str) -> Self {
        Self::Never(why.into())
    }
}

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
            /// `find` ger funktionen med det namnet, eller inget.
            unsafe fn load(find: impl Fn(*const c_char) -> Option<unsafe extern "system" fn()>) -> Res<Self> {
                Ok(Self { $($field: {
                    let found = find(concat!(stringify!($field), "\0").as_ptr().cast()).ok_or(concat!(stringify!($field), " saknas"))?;
                    // SAFETY: funktionen med det namnet har den typen.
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

/// Det som öppnar minne och semaforer för OpenGL.
pub(super) struct Share {
    pub memory: PFN_vkGetMemoryFdKHR,
    pub semaphore: Option<PFN_vkGetSemaphoreFdKHR>,
}

/// Fel från Vulkan med sitt namn. Bara det som beror på strömmen eller
/// drivrutinen är för alltid.
pub(super) fn check(what: &str, result: VkResult) -> Res<()> {
    let name = match result {
        VK_SUCCESS => return Ok(()),
        VK_ERROR_DEVICE_LOST => "kortet tappades",
        VK_ERROR_OUT_OF_DEVICE_MEMORY => "minnet på kortet är slut",
        VK_ERROR_OUT_OF_HOST_MEMORY => "minnet är slut",
        VK_ERROR_INITIALIZATION_FAILED => "drivrutinen gick inte att starta",
        VK_ERROR_INCOMPATIBLE_DRIVER => return Err(format!("{what}: ingen drivrutin passar").into()),
        VK_ERROR_VIDEO_PROFILE_OPERATION_NOT_SUPPORTED_KHR | VK_ERROR_VIDEO_PROFILE_FORMAT_NOT_SUPPORTED_KHR | VK_ERROR_VIDEO_PROFILE_CODEC_NOT_SUPPORTED_KHR => {
            return Err("kortet klarar inte formatet".into());
        }
        _ => return Err(Fault::Gone(format!("{what}: fel {result}"))),
    };
    Err(Fault::Gone(format!("{what}: {name}")))
}

/// Systemets Vulkan.
#[cfg(any(target_os = "linux", target_os = "android"))]
pub(super) fn loader() -> Res<PFN_vkGetInstanceProcAddr> {
    let library = crate::library::open(&[c"libvulkan.so.1", c"libvulkan.so"]).ok_or("Vulkan finns inte på datorn")?;
    // SAFETY: biblioteket är öppet, och funktionen har den typen.
    unsafe { Ok(std::mem::transmute::<*mut std::ffi::c_void, PFN_vkGetInstanceProcAddr>(crate::library::find(library, c"vkGetInstanceProcAddr")?)) }
}

/// Systemets Vulkan, bara ur Windows egen mapp, så att ingen kan lägga en annan bredvid appen.
#[cfg(target_os = "windows")]
pub(super) fn loader() -> Res<PFN_vkGetInstanceProcAddr> {
    use std::ffi::c_void;
    #[link(name = "kernel32", kind = "raw-dylib")]
    unsafe extern "system" {
        fn LoadLibraryExW(name: *const u16, file: *mut c_void, flags: u32) -> *mut c_void;
        fn GetProcAddress(library: *mut c_void, name: *const c_char) -> *mut c_void;
    }
    const SYSTEM32: u32 = 0x800;
    let name: Vec<u16> = "vulkan-1.dll\0".encode_utf16().collect();
    // SAFETY: namnen slutar med en nolla, biblioteket stängs aldrig, och funktionen har den typen.
    unsafe {
        let library = LoadLibraryExW(name.as_ptr(), std::ptr::null_mut(), SYSTEM32);
        if library.is_null() {
            return Err("Vulkan finns inte på datorn".into());
        }
        let found = GetProcAddress(library, c"vkGetInstanceProcAddr".as_ptr());
        std::mem::transmute::<*mut c_void, Option<PFN_vkGetInstanceProcAddr>>(found).ok_or("vkGetInstanceProcAddr saknas".into())
    }
}

#[cfg(not(any(target_os = "linux", target_os = "android", target_os = "windows")))]
pub(super) fn loader() -> Res<PFN_vkGetInstanceProcAddr> {
    Err("avkodning på grafikkortet finns inte för det här systemet än".into())
}

pub(super) struct Instance {
    handle: VkInstance,
    f: InstanceFunctions,
    video: VideoFunctions,
}

impl Instance {
    pub(super) fn new(get: PFN_vkGetInstanceProcAddr) -> Res<Self> {
        // SAFETY: anropen följer specifikationen, och pekarna lever tills de är klara.
        unsafe {
            let create = get(0, c"vkCreateInstance".as_ptr()).ok_or("vkCreateInstance saknas")?;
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
        // SAFETY: inget som hör till instansen finns kvar.
        unsafe { (self.f.vkDestroyInstance)(self.handle, null()) }
    }
}

const API_1_3: u32 = 1 << 22 | 3 << 12;

/// Det vi vet om ett kort innan det öppnas.
pub struct Card {
    pub(super) handle: VkPhysicalDevice,
    pub name: String,
    pub driver: String,
    pub api: (u32, u32, u32),
    kind: VkPhysicalDeviceType,
    pub(super) codecs: Vec<Codec>,
    /// Kön som avkodar, vad den klarar, och om den säger hur det gick.
    pub(super) decode: Option<(u32, u32, bool)>,
    /// Kön som kopierar.
    pub(super) copy: Option<u32>,
    /// Kortet och drivrutinen, för att OpenGL ska känna igen dem.
    pub(super) key: super::share::Key,
    /// Kortet kan lämna ut minne, och semaforer.
    pub(super) shares: (bool, bool),
    /// Vad som saknas, om kortet inte går att använda.
    pub missing: Option<String>,
}

pub(super) fn text(chars: &[c_char]) -> String {
    let bytes: Vec<u8> = chars.iter().take_while(|&&c| c != 0).map(|&c| c as u8).collect();
    String::from_utf8_lossy(&bytes).into_owned()
}

impl Instance {
    pub(super) fn cards(&self) -> Res<Vec<Card>> {
        let mut count = 0;
        // SAFETY: först antalet, sedan så många.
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
        // SAFETY: kedjorna pekar på det som lever här.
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
            card.missing = Some("en kö som avkodar".into());
            return card;
        };
        card.codecs = CODECS.into_iter().filter(|c| operations & c.operation() != 0 && has(c.extension())).collect();
        if card.codecs.contains(&Codec::Vp9) && !self.vp9(handle) {
            card.codecs.retain(|&c| c != Codec::Vp9);
        }
        // Helst en kö för beräkningar, som inte stör den som ritar. En
        // kö för bara kopiering får kräva grövre rutor än vi har.
        let find = |want: u32, not: u32| {
            families.iter().position(|(f, _)| f.queueCount > 0 && f.queueFlags & want != 0 && f.queueFlags & not == 0).map(|i| i as u32)
        };
        card.copy = find(VK_QUEUE_COMPUTE_BIT, VK_QUEUE_GRAPHICS_BIT).or_else(|| find(VK_QUEUE_GRAPHICS_BIT | VK_QUEUE_COMPUTE_BIT, 0)).or_else(|| {
            let f = &families[family as usize].0;
            let fine = f.minImageTransferGranularity.width == 1 && f.minImageTransferGranularity.height == 1;
            (f.queueFlags & VK_QUEUE_TRANSFER_BIT != 0 && fine).then_some(family)
        });
        // Kön ska också kunna kopiera från och till vilken punkt som helst.
        let free = card.copy.is_some_and(|copy| families[copy as usize].0.queueFlags & (VK_QUEUE_GRAPHICS_BIT | VK_QUEUE_COMPUTE_BIT) != 0);
        // SAFETY: vanligt anrop, med kedjor som lever.
        let ask = |info: &_, out: &mut _| unsafe { (self.f.vkGetPhysicalDeviceImageFormatProperties2)(handle, info, out) };
        let memory = free && has(VK_KHR_EXTERNAL_MEMORY_FD_EXTENSION_NAME) && super::share::exportable(ask);
        let info = VkPhysicalDeviceExternalSemaphoreInfo { handleType: VK_EXTERNAL_SEMAPHORE_HANDLE_TYPE_OPAQUE_FD_BIT, ..Default::default() };
        let mut answer = VkExternalSemaphoreProperties::default();
        // SAFETY: vanligt anrop.
        unsafe { (self.f.vkGetPhysicalDeviceExternalSemaphoreProperties)(handle, &info, &mut answer) };
        let semaphore = answer.externalSemaphoreFeatures & VK_EXTERNAL_SEMAPHORE_FEATURE_EXPORTABLE_BIT != 0;
        card.shares = (memory, memory && semaphore && has(VK_KHR_EXTERNAL_SEMAPHORE_FD_EXTENSION_NAME));
        if card.copy.is_none() {
            card.missing = Some("en kö som kopierar bilder".into());
        } else if card.codecs.is_empty() {
            card.missing = Some("tilläggen för formaten".into());
        } else if !self.features(handle) {
            card.missing = Some("synchronization2, timelineSemaphore eller samplerYcbcrConversion".into());
        }
        card
    }

    pub(super) fn extensions(&self, handle: VkPhysicalDevice) -> Vec<VkExtensionProperties> {
        let mut count = 0;
        // SAFETY: som ovan.
        unsafe {
            (self.f.vkEnumerateDeviceExtensionProperties)(handle, null(), &mut count, std::ptr::null_mut());
            let mut list = vec![VkExtensionProperties::default(); count as usize];
            (self.f.vkEnumerateDeviceExtensionProperties)(handle, null(), &mut count, list.as_mut_ptr());
            list.truncate(count as usize);
            list
        }
    }

    /// Köerna, vad de avkodar och om de säger hur det gick.
    pub(super) fn families(&self, handle: VkPhysicalDevice) -> Vec<(VkQueueFamilyProperties, (u32, bool))> {
        let mut count = 0;
        // SAFETY: `video` och `status` ligger stilla medan `families` pekar på dem.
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
        // SAFETY: vanligt anrop.
        unsafe { (self.f.vkGetPhysicalDeviceMemoryProperties)(handle, &mut memory) };
        memory
    }

    /// VP9 ska slås på för sig.
    fn vp9(&self, handle: VkPhysicalDevice) -> bool {
        let mut vp9 = VkPhysicalDeviceVideoDecodeVP9FeaturesKHR::default();
        let mut all = VkPhysicalDeviceFeatures2 { pNext: (&raw mut vp9).cast(), ..Default::default() };
        // SAFETY: som ovan.
        unsafe { (self.f.vkGetPhysicalDeviceFeatures2)(handle, &mut all) };
        vp9.videoDecodeVP9 != 0
    }

    fn features(&self, handle: VkPhysicalDevice) -> bool {
        let mut f13 = VkPhysicalDeviceVulkan13Features::default();
        let mut f12 = VkPhysicalDeviceVulkan12Features { pNext: (&raw mut f13).cast(), ..Default::default() };
        let mut f11 = VkPhysicalDeviceVulkan11Features { pNext: (&raw mut f12).cast(), ..Default::default() };
        let mut all = VkPhysicalDeviceFeatures2 { pNext: (&raw mut f11).cast(), ..Default::default() };
        // SAFETY: kedjan pekar på det som lever här.
        unsafe { (self.f.vkGetPhysicalDeviceFeatures2)(handle, &mut all) };
        f13.synchronization2 != 0 && f12.timelineSemaphore != 0 && f11.samplerYcbcrConversion != 0
    }
}

const CODECS: [Codec; 4] = [Codec::H264, Codec::Hevc, Codec::Vp9, Codec::Av1];
const NEEDED: [&CStr; 2] = [VK_KHR_VIDEO_QUEUE_EXTENSION_NAME, VK_KHR_VIDEO_DECODE_QUEUE_EXTENSION_NAME];

/// Ett öppnat kort. Delas av alla strömmar som avkodas på det.
pub struct Device {
    pub handle: VkDevice,
    pub f: DeviceFunctions,
    pub card: Card,
    pub decode_family: u32,
    pub copy_family: u32,
    /// Köerna, som bara en i taget får lämna in till.
    decode_queue: Mutex<VkQueue>,
    copy_queue: Option<Mutex<VkQueue>>,
    /// Kortet säger efteråt om en bild gick att avkoda.
    pub status: bool,
    pub(super) share: Option<Share>,
    memory: VkPhysicalDeviceMemoryProperties,
    lost: AtomicBool,
    /// Det kan fortfarande arbeta, så inget får rivas.
    hung: AtomicBool,
    // Sist: enheten ska bort före instansen.
    instance: Instance,
}

// SAFETY: handtagen är tal, och det som kräver en i taget ligger bakom lås.
unsafe impl Send for Device {}
unsafe impl Sync for Device {}

impl Drop for Device {
    fn drop(&mut self) {
        // SAFETY: allt som hör till enheten håller en `Arc` till den, så inget finns kvar.
        unsafe { (self.f.vkDestroyDevice)(self.handle, null()) }
    }
}

/// Det som bestämmer vad kortet ska klara.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Profile {
    pub codec: Codec,
    /// StdVideoH264ProfileIdc, StdVideoH265ProfileIdc, StdVideoVP9Profile eller StdVideoAV1Profile.
    pub idc: u32,
    pub depth: u8,
    /// Bilderna kan vara fält.
    pub interlaced: bool,
    /// Kortet lägger på filmkorn (AV1).
    pub grain: bool,
}

impl Profile {
    /// Beskrivningen som Vulkan vill ha den.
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

/// Vad kortet klarar för en profil.
#[derive(Clone, Copy)]
pub struct Caps {
    pub min: (u32, u32),
    pub max: (u32, u32),
    /// Bildernas mått ska vara jämnt delbara med det här.
    pub granularity: (u32, u32),
    /// Var skivorna får börja och hur långa de får vara.
    pub offset_alignment: u64,
    pub size_alignment: u64,
    pub max_slots: u32,
    pub max_active: u32,
    /// StdVideoH264LevelIdc eller StdVideoH265LevelIdc.
    pub max_level: u32,
    /// Varje referens får ligga i en egen bild.
    pub separate: bool,
    /// Bilden kan visas ur samma minne som den är referens i.
    pub coincide: bool,
    pub header: VkExtensionProperties,
    /// VkVideoCapabilityFlagsKHR och VkVideoDecodeCapabilityFlagsKHR.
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
        // SAFETY: kedjorna pekar på det som lever här.
        let result = profile.with(|p| unsafe { (self.video.vkGetPhysicalDeviceVideoCapabilitiesKHR)(card, p, &mut all) });
        check("vkGetPhysicalDeviceVideoCapabilitiesKHR", result)?;
        let has = |usage| self.has_format(card, profile, usage);
        let coincide = decode.flags & VK_VIDEO_DECODE_CAPABILITY_DPB_AND_OUTPUT_COINCIDE_BIT_KHR != 0 && has(USAGE_BOTH);
        let distinct = decode.flags & VK_VIDEO_DECODE_CAPABILITY_DPB_AND_OUTPUT_DISTINCT_BIT_KHR != 0 && has(USAGE_DPB) && has(USAGE_OUT);
        // Korn läggs på i en egen bild, också på kort som annars visar ur bildminnet.
        if !coincide && !distinct || profile.grain && !has(USAGE_OUT) {
            return Err("kortet kan inte lämna bilderna i ett format som vi läser".into());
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

    /// Finns vårt format för den användningen?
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
            // SAFETY: som ovan.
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
        let (Some((decode_family, _, status)), Some(copy_family)) = (card.decode, card.copy) else { return Err("kortet saknar en kö".into()) };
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
        // SAFETY: allt som pekas på lever här.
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

/// Öppnade kort, kvar till nästa kanal. Ett tappat kort tas bort.
static OPEN: Mutex<Vec<Arc<Device>>> = Mutex::new(Vec::new());
/// Så många gånger kort har tappats.
static LOSSES: std::sync::atomic::AtomicU32 = std::sync::atomic::AtomicU32::new(0);

impl Device {
    /// Ett kort som avkodar `codec`. Med `any` duger också en drivrutin
    /// som räknar på processorn.
    pub fn get(codec: Codec, any: bool) -> Res<Arc<Self>> {
        let mut open = lock(&OPEN);
        open.retain(|device| !device.lost());
        if let Some(device) = open.iter().find(|device| device.card.codecs.contains(&codec)) {
            return Ok(device.clone());
        }
        if LOSSES.load(Ordering::Relaxed) >= 3 {
            return Err("kortet har tappats tre gånger".into());
        }
        let device = Self::open(loader()?, codec, any)?;
        open.push(device.clone());
        Ok(device)
    }

    /// Öppnar ett kort genom `get`, som är systemets eller provens.
    pub fn open(get: PFN_vkGetInstanceProcAddr, codec: Codec, any: bool) -> Res<Arc<Self>> {
        let instance = Instance::new(get)?;
        let cards = instance.cards()?;
        let fits = |c: &Card| c.missing.is_none() && c.codecs.contains(&codec) && (any || matches!(c.kind, VK_PHYSICAL_DEVICE_TYPE_DISCRETE_GPU | VK_PHYSICAL_DEVICE_TYPE_INTEGRATED_GPU));
        let why = match cards.iter().find(|c| c.missing.is_some()) {
            Some(card) => format!("{} saknar {}", card.name, card.missing.as_deref().unwrap_or_default()),
            None if cards.is_empty() => "Vulkan hittar inget grafikkort".into(),
            None => format!("inget grafikkort avkodar {codec:?}"),
        };
        instance.open(cards.into_iter().find(fits).ok_or(why)?).map(Arc::new)
    }

    pub fn lost(&self) -> bool {
        self.lost.load(Ordering::Relaxed)
    }

    /// Som `check`, men minns att kortet är borta.
    pub fn check(&self, what: &str, result: VkResult) -> Res<()> {
        if result == VK_ERROR_DEVICE_LOST {
            self.lose();
        }
        check(what, result)
    }

    /// Kortet svarar inte, men kan fortfarande arbeta.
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
        // SAFETY: den som anropar har fyllt i `info`, och kön är låst.
        self.check("vkQueueSubmit2", unsafe { (self.f.vkQueueSubmit2)(*queue, 1, info, 0) })
    }

    /// Minnestypen som passar bäst: `must` krävs och `wish` är bra att ha.
    pub fn memory_type(&self, allowed: u32, must: u32, wish: u32) -> Res<(u32, u32)> {
        let types = &self.memory.memoryTypes[..self.memory.memoryTypeCount as usize];
        types
            .iter()
            .enumerate()
            .filter(|(i, t)| allowed & 1 << i != 0 && t.propertyFlags & must == must && t.propertyFlags & VK_MEMORY_PROPERTY_PROTECTED_BIT == 0)
            .max_by_key(|(i, t)| ((t.propertyFlags & wish).count_ones(), std::cmp::Reverse(*i)))
            .map(|(i, t)| (i as u32, t.propertyFlags))
            .ok_or("kortet saknar rätt sorts minne".into())
    }
}

#[cfg(all(test, target_os = "windows"))]
mod tests {
    /// Windows har alltid biblioteket, eller så säger felet att det saknas. Ett kort som inte
    /// avkodar ska sägas i klartext.
    #[test]
    fn systemets_vulkan_gar_att_ladda() {
        let get = super::loader().map_err(|e| e.why().to_string()).expect("Wine har vulkan-1.dll");
        // SAFETY: vanligt anrop, som är tillåtet utan instans.
        assert!(unsafe { get(0, c"vkCreateInstance".as_ptr()) }.is_some());
        match super::Device::get(super::Codec::H264, false) {
            Ok(device) => println!("avkodar på {}", device.card.name),
            Err(why) => {
                println!("inget kort: {}", why.why());
                assert!(!why.why().is_empty() && !why.why().contains("inte för det här systemet"));
            }
        }
    }
}
