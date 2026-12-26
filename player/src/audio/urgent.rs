//! Låter tråden som matar ljudkortet gå före andra när processorn är full. Vill
//! systemet inte det spelar det ingen roll: då går den som vanligt.

#[cfg(any(target_os = "linux", target_os = "android"))]
unsafe extern "C" {
    fn setpriority(which: std::ffi::c_int, who: u32, value: std::ffi::c_int) -> std::ffi::c_int;
}

/// Gäller tråden som anropar, tills den slutar.
#[cfg(target_os = "android")]
pub fn raise() {
    // SAFETY: noll är tråden själv. -19 är Androids egen nivå för ljud.
    unsafe { setpriority(0, 0, -19) };
}

#[cfg(target_vendor = "apple")]
pub fn raise() {
    unsafe extern "C" {
        fn pthread_set_qos_class_self_np(class: u32, relative: i32) -> i32;
    }
    // SAFETY: gäller bara tråden själv. 0x21 är QOS_CLASS_USER_INTERACTIVE.
    unsafe { pthread_set_qos_class_self_np(0x21, 0) };
}

#[cfg(windows)]
pub fn raise() {
    #[link(name = "avrt", kind = "raw-dylib")]
    unsafe extern "system" {
        fn AvSetMmThreadCharacteristicsW(task: *const u16, index: *mut u32) -> *mut std::ffi::c_void;
    }
    let task: Vec<u16> = "Pro Audio".encode_utf16().chain([0]).collect();
    // SAFETY: texten slutar med en nolla, och båda pekarna gäller under anropet.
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
        // SAFETY: gäller bara trådens eget nummer.
        let thread = unsafe { gettid() } as u32;
        // SAFETY: som ovan.
        if unsafe { super::setpriority(0, thread, LEVEL) } != 0 {
            // Vanliga användare får be RTKit, som skrivbord har för ljud. Det kan
            // dröja, så ljudet väntar inte på svaret.
            std::thread::spawn(move || ask(thread));
        }
    }

    fn ask(thread: u32) {
        if load().is_err() {
            return;
        }
        let name = c"org.freedesktop.RealtimeKit1".as_ptr();
        // SAFETY: allt som skapas släpps en gång. DBusMessageIter är 72 byte, och
        // utan plats för fel berättar biblioteket bara att det inte gick.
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
