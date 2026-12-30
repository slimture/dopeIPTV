//! Lets the thread that feeds the audio device go before others when the processor is full. If the
//! system refuses, it does not matter: the thread then runs as usual.

#[cfg(any(target_os = "linux", target_os = "android"))]
unsafe extern "C" {
    fn setpriority(which: std::ffi::c_int, who: u32, value: std::ffi::c_int) -> std::ffi::c_int;
}

/// Applies to the calling thread, until it ends.
#[cfg(target_os = "android")]
pub fn raise() {
    // SAFETY: zero is the thread itself. -19 is Android's own level for audio.
    unsafe { setpriority(0, 0, -19) };
}

#[cfg(target_vendor = "apple")]
pub fn raise() {
    unsafe extern "C" {
        fn pthread_set_qos_class_self_np(class: u32, relative: i32) -> i32;
    }
    // SAFETY: only affects the thread itself. 0x21 is QOS_CLASS_USER_INTERACTIVE.
    unsafe { pthread_set_qos_class_self_np(0x21, 0) };
}

#[cfg(windows)]
pub fn raise() {
    #[link(name = "avrt", kind = "raw-dylib")]
    unsafe extern "system" {
        fn AvSetMmThreadCharacteristicsW(task: *const u16, index: *mut u32) -> *mut std::ffi::c_void;
    }
    let task: Vec<u16> = "Pro Audio".encode_utf16().chain([0]).collect();
    // SAFETY: the text ends with a zero, and both pointers are valid during the call.
    unsafe { AvSetMmThreadCharacteristicsW(task.as_ptr(), &mut 0) };
}

#[cfg(target_os = "linux")]
pub use linux::raise;

#[cfg(target_os = "linux")]
mod linux {
    use crate::library::library;
    use std::ffi::{c_char, c_int, c_void};
    use std::ptr::null_mut;

    library! { "D-Bus" in &[c"libdbus-1.so.3"];
        fn dbus_bus_get_private(which: c_int, error: *mut c_void) -> *mut c_void;
        fn dbus_connection_set_exit_on_disconnect(connection: *mut c_void, exit: u32);
        fn dbus_connection_close(connection: *mut c_void);
        fn dbus_connection_unref(connection: *mut c_void);
        fn dbus_connection_send_with_reply_and_block(
            connection: *mut c_void, message: *mut c_void, timeout_ms: c_int, error: *mut c_void,
        ) -> *mut c_void;
        fn dbus_message_new_method_call(
            name: *const c_char, path: *const c_char, interface: *const c_char, method: *const c_char,
        ) -> *mut c_void;
        fn dbus_message_iter_init_append(message: *mut c_void, iter: *mut c_void);
        fn dbus_message_iter_append_basic(iter: *mut c_void, kind: c_int, value: *const c_void) -> u32;
        fn dbus_message_unref(message: *mut c_void);
    }

    unsafe extern "C" {
        fn gettid() -> c_int;
    }

    const LEVEL: c_int = -11;
    const SYSTEM_BUS: c_int = 1;

    pub fn raise() {
        // SAFETY: only concerns the thread's own number.
        let thread = unsafe { gettid() } as u32;
        // SAFETY: as above.
        if unsafe { super::setpriority(0, thread, LEVEL) } != 0 {
            // Ordinary users may ask RTKit, which desktops have for audio. It can take a while, so the audio
            // does not wait for the answer.
            std::thread::spawn(move || ask(thread));
        }
    }

    fn ask(thread: u32) {
        if load().is_err() {
            return;
        }
        let name = c"org.freedesktop.RealtimeKit1".as_ptr();
        // SAFETY: everything created is released once. DBusMessageIter is 72 bytes, and without a place for
        // errors the library only tells that it failed.
        unsafe {
            let connection = dbus_bus_get_private(SYSTEM_BUS, null_mut());
            if connection.is_null() {
                return;
            }
            dbus_connection_set_exit_on_disconnect(connection, 0);
            let message =
                dbus_message_new_method_call(name, c"/org/freedesktop/RealtimeKit1".as_ptr(), name, c"MakeThreadHighPriority".as_ptr());
            if !message.is_null() {
                let mut iter = [0u64; 16];
                let iter = iter.as_mut_ptr().cast();
                dbus_message_iter_init_append(message, iter);
                let thread = u64::from(thread);
                dbus_message_iter_append_basic(iter, b't'.into(), (&raw const thread).cast());
                dbus_message_iter_append_basic(iter, b'i'.into(), (&raw const LEVEL_NOW).cast());
                let answer = dbus_connection_send_with_reply_and_block(connection, message, 1000, null_mut());
                if !answer.is_null() {
                    dbus_message_unref(answer);
                }
                dbus_message_unref(message);
            }
            dbus_connection_close(connection);
            dbus_connection_unref(connection);
        }
    }

    static LEVEL_NOW: c_int = LEVEL;
}
