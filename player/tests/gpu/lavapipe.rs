//! Mesa's Vulkan in software, with mock video decoding on top: each picture
//! becomes a pattern. This tests the memory between a real Vulkan and a real
//! OpenGL. The driver does not belong to the repo: LAVAPIPE points out libvulkan_lvp.so.
#![allow(non_snake_case)]
use dopeplayer::video::gpu::vk::*;
use std::ffi::{CStr, CString, c_char, c_int, c_void};
use std::ptr::null;
use std::sync::atomic::{AtomicU32, AtomicU64, AtomicUsize, Ordering};
use std::sync::OnceLock;

unsafe extern "C" {
    fn dlopen(name: *const c_char, flags: c_int) -> *mut c_void;
    fn dlsym(library: *mut c_void, name: *const c_char) -> *mut c_void;
}

type Function = unsafe extern "system" fn();

static INSTANCE: AtomicUsize = AtomicUsize::new(0);
static DEVICE: AtomicUsize = AtomicUsize::new(0);
static PICTURES: AtomicU32 = AtomicU32::new(0);
static LAST: AtomicU64 = AtomicU64::new(1);

fn real() -> PFN_vkGetInstanceProcAddr {
    static REAL: OnceLock<PFN_vkGetInstanceProcAddr> = OnceLock::new();
    *REAL.get_or_init(|| {
        let path = CString::new(std::env::var("LAVAPIPE").expect("LAVAPIPE=libvulkan_lvp.so")).unwrap();
        // SAFETY: the driver is an ordinary library, and the function has that type.
        unsafe {
            let library = dlopen(path.as_ptr(), 2);
            assert!(!library.is_null(), "drivrutinen går inte att ladda");
            std::mem::transmute::<*mut c_void, PFN_vkGetInstanceProcAddr>(dlsym(library, c"vk_icdGetInstanceProcAddr".as_ptr()))
        }
    })
}

macro_rules! call {
    ($name:ident: $kind:ident ($($arg:expr),*)) => {{
        let name = CString::new(stringify!($name)).unwrap();
        let found = real()(INSTANCE.load(Ordering::Relaxed), name.as_ptr()).expect(stringify!($name));
        std::mem::transmute::<Function, $kind>(found)($($arg),*)
    }};
}

/// OpenGL's UUID for the GPU. Mesa writes its version in it, and a separately
/// downloaded lavapipe can be another one than the system's llvmpipe. Only here may they
/// count as the same.
pub static DEVICE_ID: OnceLock<[u8; 16]> = OnceLock::new();

unsafe extern "system" fn vkGetPhysicalDeviceProperties2(card: VkPhysicalDevice, out: *mut VkPhysicalDeviceProperties2) {
    unsafe {
        call!(vkGetPhysicalDeviceProperties2: PFN_vkGetPhysicalDeviceProperties2(card, out));
        let mut next = (*out).pNext.cast::<VkPhysicalDeviceIDProperties>();
        while !next.is_null() {
            if (*next).sType == VkPhysicalDeviceIDProperties::default().sType
                && let Some(&device) = DEVICE_ID.get()
            {
                let text = |id: &[u8]| String::from_utf8_lossy(id).into_owned();
                println!("Vulkan {:?}, OpenGL {:?}", text(&(*next).deviceUUID), text(&device));
                (*next).deviceUUID = device;
            }
            next = (*next).pNext.cast();
        }
    }
}

/// The pattern in picture `n`: the luma, and then the chroma interleaved.
pub fn pattern(n: u32, width: usize, height: usize) -> Vec<u8> {
    let luma = (0..width * height).map(|i| ((i % width) * 3 + (i / width) * 5 + n as usize * 7) as u8);
    let chroma = (0..width * height / 2).map(|i| ((i % width) * 2 + (i / width) * 11 + n as usize * 13) as u8);
    luma.chain(chroma).collect()
}

unsafe extern "system" fn vkCreateInstance(info: *const VkInstanceCreateInfo, a: *const VkAllocationCallbacks, out: *mut VkInstance) -> VkResult {
    unsafe {
        INSTANCE.store(0, Ordering::Relaxed);
        let result = call!(vkCreateInstance: PFN_vkCreateInstance(info, a, out));
        INSTANCE.store(*out, Ordering::Relaxed);
        result
    }
}

const VIDEO: [&CStr; 3] = [VK_KHR_VIDEO_QUEUE_EXTENSION_NAME, VK_KHR_VIDEO_DECODE_QUEUE_EXTENSION_NAME, VK_KHR_VIDEO_DECODE_H264_EXTENSION_NAME];

unsafe extern "system" fn vkEnumerateDeviceExtensionProperties(card: VkPhysicalDevice, layer: *const c_char, count: *mut u32, out: *mut VkExtensionProperties) -> VkResult {
    unsafe {
        let own = VIDEO.len() as u32;
        if !out.is_null() {
            *count -= own;
        }
        let result = call!(vkEnumerateDeviceExtensionProperties: PFN_vkEnumerateDeviceExtensionProperties(card, layer, count, out));
        if !out.is_null() {
            for (n, name) in VIDEO.iter().enumerate() {
                let text = std::array::from_fn(|i| name.to_bytes().get(i).map_or(0, |&b| b as c_char));
                *out.add(*count as usize + n) = VkExtensionProperties { extensionName: text, specVersion: 1 };
            }
        }
        *count += own;
        result
    }
}

unsafe extern "system" fn vkGetPhysicalDeviceQueueFamilyProperties2(card: VkPhysicalDevice, count: *mut u32, out: *mut VkQueueFamilyProperties2) {
    unsafe {
        if out.is_null() {
            return call!(vkGetPhysicalDeviceQueueFamilyProperties2: PFN_vkGetPhysicalDeviceQueueFamilyProperties2(card, count, out));
        }
        let mut plain = VkQueueFamilyProperties2::default();
        *count = 1;
        call!(vkGetPhysicalDeviceQueueFamilyProperties2: PFN_vkGetPhysicalDeviceQueueFamilyProperties2(card, count, &mut plain));
        (*out).queueFamilyProperties = plain.queueFamilyProperties;
        (*out).queueFamilyProperties.queueFlags |= VK_QUEUE_VIDEO_DECODE_BIT_KHR;
        (*(*out).pNext.cast::<VkQueueFamilyVideoPropertiesKHR>()).videoCodecOperations = VK_VIDEO_CODEC_OPERATION_DECODE_H264_BIT_KHR;
    }
}

unsafe extern "system" fn vkGetPhysicalDeviceVideoCapabilitiesKHR(_: VkPhysicalDevice, _: *const VkVideoProfileInfoKHR, out: *mut VkVideoCapabilitiesKHR) -> VkResult {
    unsafe {
        let out = &mut *out;
        out.flags = VK_VIDEO_CAPABILITY_SEPARATE_REFERENCE_IMAGES_BIT_KHR;
        (out.minCodedExtent, out.maxCodedExtent) = (VkExtent2D { width: 16, height: 16 }, VkExtent2D { width: 4096, height: 4096 });
        (out.maxDpbSlots, out.maxActiveReferencePictures) = (17, 32);
        let decode = &mut *out.pNext.cast::<VkVideoDecodeCapabilitiesKHR>();
        decode.flags = VK_VIDEO_DECODE_CAPABILITY_DPB_AND_OUTPUT_COINCIDE_BIT_KHR;
        (*decode.pNext.cast::<VkVideoDecodeH264CapabilitiesKHR>()).maxLevelIdc = STD_VIDEO_H264_LEVEL_IDC_6_2;
    }
    VK_SUCCESS
}

unsafe extern "system" fn vkGetPhysicalDeviceVideoFormatPropertiesKHR(
    _: VkPhysicalDevice,
    info: *const VkPhysicalDeviceVideoFormatInfoKHR,
    count: *mut u32,
    out: *mut VkVideoFormatPropertiesKHR,
) -> VkResult {
    unsafe {
        *count = 1;
        if !out.is_null() {
            ((*out).format, (*out).imageType, (*out).imageUsageFlags) = (VK_FORMAT_G8_B8R8_2PLANE_420_UNORM, VK_IMAGE_TYPE_2D, (*info).imageUsage);
        }
    }
    VK_SUCCESS
}

unsafe extern "system" fn vkCreateDevice(card: VkPhysicalDevice, info: *const VkDeviceCreateInfo, a: *const VkAllocationCallbacks, out: *mut VkDevice) -> VkResult {
    unsafe {
        let names = std::slice::from_raw_parts((*info).ppEnabledExtensionNames, (*info).enabledExtensionCount as usize);
        let names: Vec<_> = names.iter().copied().filter(|&n| !VIDEO.contains(&CStr::from_ptr(n))).collect();
        let info = VkDeviceCreateInfo { enabledExtensionCount: names.len() as u32, ppEnabledExtensionNames: names.as_ptr(), ..*info };
        let result = call!(vkCreateDevice: PFN_vkCreateDevice(card, &info, a, out));
        DEVICE.store(*out, Ordering::Relaxed);
        result
    }
}

const DECODE: u32 = VK_IMAGE_USAGE_VIDEO_DECODE_DPB_BIT_KHR | VK_IMAGE_USAGE_VIDEO_DECODE_DST_BIT_KHR;

unsafe extern "system" fn vkCreateImage(device: VkDevice, info: *const VkImageCreateInfo, a: *const VkAllocationCallbacks, out: *mut VkImage) -> VkResult {
    unsafe {
        let mut info = *info;
        if info.usage & DECODE != 0 {
            (info.pNext, info.usage) = (null(), info.usage & !DECODE | VK_IMAGE_USAGE_TRANSFER_DST_BIT);
        }
        call!(vkCreateImage: PFN_vkCreateImage(device, &info, a, out))
    }
}

unsafe extern "system" fn vkCreateBuffer(device: VkDevice, info: *const VkBufferCreateInfo, a: *const VkAllocationCallbacks, out: *mut VkBuffer) -> VkResult {
    unsafe {
        let info = VkBufferCreateInfo { pNext: null(), usage: VK_BUFFER_USAGE_TRANSFER_SRC_BIT | VK_BUFFER_USAGE_TRANSFER_DST_BIT, ..*info };
        call!(vkCreateBuffer: PFN_vkCreateBuffer(device, &info, a, out))
    }
}

/// The views are just the picture's own name.
unsafe extern "system" fn vkCreateImageView(_: VkDevice, info: *const VkImageViewCreateInfo, _: *const VkAllocationCallbacks, out: *mut VkImageView) -> VkResult {
    unsafe { *out = (*info).image };
    VK_SUCCESS
}

unsafe extern "system" fn nothing(_: VkDevice, _: u64, _: *const VkAllocationCallbacks) {}

unsafe extern "system" fn made(_: VkDevice, _: *const c_void, _: *const VkAllocationCallbacks, out: *mut u64) -> VkResult {
    unsafe { *out = LAST.fetch_add(1, Ordering::Relaxed) };
    VK_SUCCESS
}

unsafe extern "system" fn no_memory(_: VkDevice, _: u64, count: *mut u32, _: *mut c_void) -> VkResult {
    unsafe { *count = 0 };
    VK_SUCCESS
}

unsafe extern "system" fn quiet(_: VkCommandBuffer, _: *const c_void) {}

/// "Decodes": puts the next pattern in the picture.
unsafe extern "system" fn vkCmdDecodeVideoKHR(commands: VkCommandBuffer, info: *const VkVideoDecodeInfoKHR) {
    unsafe {
        let device = DEVICE.load(Ordering::Relaxed);
        let target = &(*info).dstPictureResource;
        let (w, h) = (target.codedExtent.width, target.codedExtent.height);
        let data = pattern(PICTURES.fetch_add(1, Ordering::Relaxed), w as usize, h as usize);
        // The buffer remains until the program ends.
        let (mut buffer, mut memory, mut place) = (0, 0, std::ptr::null_mut());
        assert_eq!(vkCreateBuffer(device, &VkBufferCreateInfo { size: data.len() as u64, ..Default::default() }, null(), &mut buffer), VK_SUCCESS);
        let mut need = VkMemoryRequirements::default();
        call!(vkGetBufferMemoryRequirements: PFN_vkGetBufferMemoryRequirements(device, buffer, &mut need));
        let wanted = VkMemoryAllocateInfo { allocationSize: need.size, memoryTypeIndex: need.memoryTypeBits.trailing_zeros(), ..Default::default() };
        assert_eq!(call!(vkAllocateMemory: PFN_vkAllocateMemory(device, &wanted, null(), &mut memory)), VK_SUCCESS);
        call!(vkBindBufferMemory: PFN_vkBindBufferMemory(device, buffer, memory, 0));
        call!(vkMapMemory: PFN_vkMapMemory(device, memory, 0, VK_WHOLE_SIZE, 0, &mut place));
        place.cast::<u8>().copy_from_nonoverlapping(data.as_ptr(), data.len());
        let region = |aspect, offset, width, height| VkBufferImageCopy {
            bufferOffset: offset,
            imageSubresource: VkImageSubresourceLayers { aspectMask: aspect, layerCount: 1, ..Default::default() },
            imageExtent: VkExtent3D { width, height, depth: 1 },
            ..Default::default()
        };
        let regions = [region(VK_IMAGE_ASPECT_PLANE_0_BIT, 0, w, h), region(VK_IMAGE_ASPECT_PLANE_1_BIT, u64::from(w * h), w / 2, h / 2)];
        call!(vkCmdCopyBufferToImage: PFN_vkCmdCopyBufferToImage(commands, buffer, target.imageViewBinding, VK_IMAGE_LAYOUT_GENERAL, 2, regions.as_ptr()));
    }
}

macro_rules! ours {
    ($wanted:expr; $($name:ident: $kind:ident,)*) => {
        match $wanted {
            // SAFETY: the receiver of the function knows what type it has.
            $(stringify!($name) => return Some(unsafe { std::mem::transmute::<$kind, Function>($name) }),)*
            _ => {}
        }
    };
}

pub unsafe extern "system" fn entry(instance: VkInstance, name: *const c_char) -> Option<Function> {
    let wanted = unsafe { CStr::from_ptr(name) }.to_str().unwrap();
    ours! { wanted;
        vkCreateInstance: PFN_vkCreateInstance,
        vkEnumerateDeviceExtensionProperties: PFN_vkEnumerateDeviceExtensionProperties,
        vkGetPhysicalDeviceProperties2: PFN_vkGetPhysicalDeviceProperties2,
        vkGetPhysicalDeviceQueueFamilyProperties2: PFN_vkGetPhysicalDeviceQueueFamilyProperties2,
        vkGetPhysicalDeviceVideoCapabilitiesKHR: PFN_vkGetPhysicalDeviceVideoCapabilitiesKHR,
        vkGetPhysicalDeviceVideoFormatPropertiesKHR: PFN_vkGetPhysicalDeviceVideoFormatPropertiesKHR,
        vkCreateDevice: PFN_vkCreateDevice,
        vkGetDeviceProcAddr: PFN_vkGetDeviceProcAddr,
        vkCreateImage: PFN_vkCreateImage,
        vkCreateBuffer: PFN_vkCreateBuffer,
        vkCreateImageView: PFN_vkCreateImageView,
        vkCmdDecodeVideoKHR: PFN_vkCmdDecodeVideoKHR,
    }
    // SAFETY: the same number of arguments, and only what is used has a type.
    unsafe {
        match wanted {
            "vkCreateVideoSessionKHR" | "vkCreateVideoSessionParametersKHR" => {
                Some(std::mem::transmute::<unsafe extern "system" fn(VkDevice, *const c_void, *const VkAllocationCallbacks, *mut u64) -> VkResult, Function>(made))
            }
            "vkGetVideoSessionMemoryRequirementsKHR" => Some(std::mem::transmute::<unsafe extern "system" fn(VkDevice, u64, *mut u32, *mut c_void) -> VkResult, Function>(no_memory)),
            "vkBindVideoSessionMemoryKHR" | "vkDestroyVideoSessionKHR" | "vkDestroyVideoSessionParametersKHR" | "vkDestroyImageView" => {
                Some(std::mem::transmute::<unsafe extern "system" fn(VkDevice, u64, *const VkAllocationCallbacks), Function>(nothing))
            }
            "vkCmdBeginVideoCodingKHR" | "vkCmdEndVideoCodingKHR" | "vkCmdControlVideoCodingKHR" => {
                Some(std::mem::transmute::<unsafe extern "system" fn(VkCommandBuffer, *const c_void), Function>(quiet))
            }
            _ => real()(instance, name),
        }
    }
}

unsafe extern "system" fn vkGetDeviceProcAddr(_: VkDevice, name: *const c_char) -> Option<Function> {
    unsafe { entry(INSTANCE.load(Ordering::Relaxed), name) }
}
