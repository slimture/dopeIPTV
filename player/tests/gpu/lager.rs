//! Khronos' validation layer between the player and the mock driver, without
//! the system's loader. The layer does not belong to the repo: KHRONOS_LAGER points out
//! libVkLayer_khronos_validation.so. Without it the driver is used directly.
#![allow(non_snake_case)]
use super::drivrutin::{self, NEXT, World};
use dopeplayer::video::gpu::vk::*;
use std::ffi::{CStr, c_char, c_void};
use std::ptr::{null, null_mut};
use std::collections::HashMap;
use std::sync::{Arc, Mutex};

#[cfg(unix)]
unsafe extern "C" {
    fn dlopen(name: *const c_char, flags: std::ffi::c_int) -> *mut c_void;
    fn dlsym(library: *mut c_void, name: *const c_char) -> *mut c_void;
}

type Function = unsafe extern "system" fn();

/// The links that a loader passes along (vk_layer.h).
#[repr(C)]
struct Link {
    next: *mut Link,
    instance: PFN_vkGetInstanceProcAddr,
    /// For the GPU in an instance, and for the device.
    other: Option<Function>,
}

#[repr(C)]
struct Create {
    kind: i32,
    next: *const c_void,
    function: i32,
    link: *mut c_void,
    space: usize,
}

const INSTANCE: i32 = 47;
const DEVICE: i32 = 48;

#[cfg(not(unix))]
fn layer() -> Option<PFN_vkGetInstanceProcAddr> {
    None
}

#[cfg(unix)]
fn layer() -> Option<PFN_vkGetInstanceProcAddr> {
    static LAYER: std::sync::OnceLock<Option<PFN_vkGetInstanceProcAddr>> = std::sync::OnceLock::new();
    *LAYER.get_or_init(|| {
        let path = std::ffi::CString::new(std::env::var("KHRONOS_LAGER").ok()?).unwrap();
        // SAFETY: the layer is an ordinary library, and the function has that type.
        unsafe {
            let library = dlopen(path.as_ptr(), 2);
            assert!(!library.is_null(), "lagret går inte att ladda");
            let found = dlsym(library, c"vkGetInstanceProcAddr".as_ptr());
            assert!(!found.is_null());
            Some(std::mem::transmute::<*mut c_void, PFN_vkGetInstanceProcAddr>(found))
        }
    })
}

/// The driver, through the layer if it exists.
pub fn entry() -> PFN_vkGetInstanceProcAddr {
    if layer().is_some() { get } else { drivrutin::vkGetInstanceProcAddr }
}

unsafe extern "system" fn get(instance: VkInstance, name: *const c_char) -> Option<Function> {
    unsafe {
        match CStr::from_ptr(name).to_bytes() {
            b"vkCreateInstance" => Some(std::mem::transmute::<PFN_vkCreateInstance, Function>(create_instance)),
            b"vkDestroyInstance" => Some(std::mem::transmute::<PFN_vkDestroyInstance, Function>(destroy_instance)),
            b"vkCreateDevice" => Some(std::mem::transmute::<PFN_vkCreateDevice, Function>(create_device)),
            _ => layer().unwrap()(instance, name),
        }
    }
}

unsafe extern "system" fn heard(_: u32, _: u32, data: *const VkDebugUtilsMessengerCallbackDataEXT, world: *mut c_void) -> u32 {
    unsafe {
        let text = CStr::from_ptr((*data).pMessage).to_string_lossy();
        (*world.cast::<World>()).complain(format!("LAGRET: {text}"));
    }
    0
}

unsafe extern "system" fn create_instance(info: *const VkInstanceCreateInfo, _: *const VkAllocationCallbacks, out: *mut VkInstance) -> VkResult {
    unsafe {
        let world = NEXT.with_borrow(|next| next.clone()).expect("ett kort");
        let mut link = Link { next: null_mut(), instance: drivrutin::vkGetInstanceProcAddr, other: None };
        let chain = Create { kind: INSTANCE, next: (*info).pNext, function: 0, link: (&raw mut link).cast(), space: 0 };
        let enabled = [VK_VALIDATION_FEATURE_ENABLE_SYNCHRONIZATION_VALIDATION_EXT];
        let features = VkValidationFeaturesEXT { pNext: (&raw const chain).cast(), enabledValidationFeatureCount: 1, pEnabledValidationFeatures: enabled.as_ptr(), ..Default::default() };
        let names = [VK_EXT_DEBUG_UTILS_EXTENSION_NAME.as_ptr(), VK_EXT_VALIDATION_FEATURES_EXTENSION_NAME.as_ptr()];
        let info = VkInstanceCreateInfo { pNext: (&raw const features).cast(), enabledExtensionCount: 2, ppEnabledExtensionNames: names.as_ptr(), ..*info };
        let create = layer().unwrap()(0, c"vkCreateInstance".as_ptr()).unwrap();
        let result = std::mem::transmute::<Function, PFN_vkCreateInstance>(create)(&info, null(), out);
        if result != VK_SUCCESS {
            return result;
        }
        let callback: unsafe extern "system" fn(u32, u32, *const VkDebugUtilsMessengerCallbackDataEXT, *mut c_void) -> u32 = heard;
        let wanted = VkDebugUtilsMessengerCreateInfoEXT {
            messageSeverity: VK_DEBUG_UTILS_MESSAGE_SEVERITY_ERROR_BIT_EXT | VK_DEBUG_UTILS_MESSAGE_SEVERITY_WARNING_BIT_EXT,
            messageType: VK_DEBUG_UTILS_MESSAGE_TYPE_VALIDATION_BIT_EXT,
            pfnUserCallback: Some(std::mem::transmute::<unsafe extern "system" fn(u32, u32, *const VkDebugUtilsMessengerCallbackDataEXT, *mut c_void) -> u32, Function>(callback)),
            // Never destroyed, just like the GPU in the tests.
            pUserData: Arc::into_raw(world).cast_mut().cast(),
            ..Default::default()
        };
        let mut messenger = 0;
        let listen = layer().unwrap()(*out, c"vkCreateDebugUtilsMessengerEXT".as_ptr()).expect("lagret säger inget");
        std::mem::transmute::<Function, PFN_vkCreateDebugUtilsMessengerEXT>(listen)(*out, &wanted, null(), &mut messenger);
        LISTENERS.lock().unwrap().get_or_insert_default().insert(*out, messenger);
        VK_SUCCESS
    }
}

/// The one that listens to the layer in each instance.
static LISTENERS: Mutex<Option<HashMap<VkInstance, VkDebugUtilsMessengerEXT>>> = Mutex::new(None);

unsafe extern "system" fn destroy_instance(instance: VkInstance, _: *const VkAllocationCallbacks) {
    let messenger = LISTENERS.lock().unwrap().get_or_insert_default().remove(&instance).unwrap();
    unsafe {
        let get = layer().unwrap();
        let quiet = get(instance, c"vkDestroyDebugUtilsMessengerEXT".as_ptr()).unwrap();
        std::mem::transmute::<Function, PFN_vkDestroyDebugUtilsMessengerEXT>(quiet)(instance, messenger, null());
        let destroy = get(instance, c"vkDestroyInstance".as_ptr()).unwrap();
        std::mem::transmute::<Function, PFN_vkDestroyInstance>(destroy)(instance, null());
    }
}

unsafe extern "system" fn loader_data(_: VkDevice, _: *mut c_void) -> VkResult {
    VK_SUCCESS
}

unsafe extern "system" fn create_device(card: VkPhysicalDevice, info: *const VkDeviceCreateInfo, _: *const VkAllocationCallbacks, out: *mut VkDevice) -> VkResult {
    unsafe {
        let next = std::mem::transmute::<PFN_vkGetDeviceProcAddr, Function>(drivrutin::vkGetDeviceProcAddr);
        let mut link = Link { next: null_mut(), instance: drivrutin::vkGetInstanceProcAddr, other: Some(next) };
        let data = Create { kind: DEVICE, next: (*info).pNext, function: 1, link: loader_data as *mut c_void, space: 0 };
        let chain = Create { kind: DEVICE, next: (&raw const data).cast(), function: 0, link: (&raw mut link).cast(), space: 0 };
        let info = VkDeviceCreateInfo { pNext: (&raw const chain).cast(), ..*info };
        let create = layer().unwrap()(0, c"vkCreateDevice".as_ptr()).expect("lagrets vkCreateDevice");
        std::mem::transmute::<Function, PFN_vkCreateDevice>(create)(card, &info, null(), out)
    }
}
