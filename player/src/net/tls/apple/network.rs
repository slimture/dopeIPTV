//! Encryption through Network.framework, which really wants to handle the connection too. It gets a
//! UDP connection to the local computer that is never used: on top of it is a layer of our own (a
//! framer) that takes care of the encrypted data, and at the top TLS. .NET takes the same route
//! (pal_networkframework.m, MIT license), which is where the idea comes from.
use super::super::pump::{Machine, Mail};
use super::{Trust, reason};
use crate::apple::{Object, read};
use crate::block::{Block, answer};
use std::ffi::{CString, c_char, c_int, c_void};
use std::net::IpAddr;
use std::ptr::{null, null_mut};
use std::sync::{Arc, Mutex};

/// An object from the system, or null.
type Raw = *const c_void;

#[link(name = "Network", kind = "framework")]
unsafe extern "C" {
    static _nw_parameters_configure_protocol_default_configuration: Raw;
    static _nw_parameters_configure_protocol_disable: Raw;
    static _nw_content_context_default_message: Raw;
    fn nw_parameters_create_secure_udp(tls: Raw, udp: Raw) -> Raw;
    fn nw_parameters_copy_default_protocol_stack(parameters: Raw) -> Raw;
    fn nw_parameters_set_prefer_no_proxy(parameters: Raw, prefer: bool);
    fn nw_protocol_stack_prepend_application_protocol(stack: Raw, options: Raw);
    fn nw_tls_create_options() -> Raw;
    fn nw_tls_copy_sec_protocol_options(options: Raw) -> Raw;
    fn nw_framer_create_definition(name: *const c_char, flags: u32, start: Raw) -> Raw;
    fn nw_framer_create_options(definition: Raw) -> Raw;
    fn nw_framer_set_input_handler(framer: Raw, handler: Raw);
    fn nw_framer_set_output_handler(framer: Raw, handler: Raw);
    fn nw_framer_set_stop_handler(framer: Raw, handler: Raw);
    fn nw_framer_parse_output(framer: Raw, least: usize, most: usize, buffer: *mut u8, parse: Raw) -> bool;
    fn nw_framer_message_create(framer: Raw) -> Raw;
    fn nw_framer_deliver_input(framer: Raw, data: *const u8, size: usize, message: Raw, complete: bool);
    fn nw_framer_async(framer: Raw, run: Raw);
    fn nw_endpoint_create_host(name: *const c_char, port: *const c_char) -> Raw;
    fn nw_connection_create(endpoint: Raw, parameters: Raw) -> Raw;
    fn nw_connection_set_queue(connection: Raw, queue: Raw);
    fn nw_connection_set_state_changed_handler(connection: Raw, handler: Raw);
    fn nw_connection_start(connection: Raw);
    fn nw_connection_cancel(connection: Raw);
    fn nw_connection_send(connection: Raw, data: Raw, context: Raw, complete: bool, done: Raw);
    fn nw_connection_receive(connection: Raw, least: u32, most: u32, done: Raw);
    fn nw_error_get_error_domain(error: Raw) -> c_int;
    fn nw_error_get_error_code(error: Raw) -> c_int;
    fn nw_error_copy_cf_error(error: Raw) -> Raw;
    fn nw_retain(object: Raw) -> Raw;
    fn nw_release(object: Raw);
}

#[link(name = "Security", kind = "framework")]
unsafe extern "C" {
    fn sec_protocol_options_set_tls_server_name(options: Raw, name: *const c_char);
    fn sec_protocol_options_set_min_tls_protocol_version(options: Raw, version: u16);
    fn sec_protocol_options_set_verify_block(options: Raw, block: Raw, queue: Raw);
    fn sec_trust_copy_ref(trust: Raw) -> Raw;
    fn sec_release(object: Raw);
}

#[link(name = "CoreFoundation", kind = "framework")]
unsafe extern "C" {
    fn CFErrorCopyDescription(error: Raw) -> Raw;
}

#[link(name = "System", kind = "dylib")]
unsafe extern "C" {
    fn dispatch_queue_create(name: *const c_char, attributes: Raw) -> Raw;
    fn dispatch_get_global_queue(class: isize, flags: usize) -> Raw;
    fn dispatch_async_f(queue: Raw, context: *mut c_void, run: unsafe extern "C" fn(*mut c_void));
    fn dispatch_data_create(data: *const c_void, size: usize, queue: Raw, destructor: Raw) -> Raw;
    fn dispatch_data_create_map(data: Raw, out: *mut *const c_void, size: *mut usize) -> Raw;
    fn dispatch_release(object: Raw);
}

const TLS_1_2: u16 = 0x0303;
const POSIX: c_int = 1;
const TLS: c_int = 3;
const WAITING: c_int = 1;
const READY: c_int = 3;
const FAILED: c_int = 4;
/// nw_framer_start_result_ready
const STARTED: c_int = 1;
/// QOS_CLASS_USER_INITIATED
const SOON: isize = 0x19;

/// Our own object, which is released with the right function.
struct Own(Raw, unsafe extern "C" fn(Raw));

// SAFETY: the system's objects count their owners and may be used from all threads.
unsafe impl Send for Own {}
unsafe impl Sync for Own {}

impl Own {
    fn network(raw: Raw) -> Option<Self> {
        (!raw.is_null()).then(|| Self(raw, nw_release))
    }

    fn raw(&self) -> Raw {
        self.0
    }

    fn dispatch(raw: Raw) -> Option<Self> {
        (!raw.is_null()).then(|| Self(raw, dispatch_release))
    }
}

impl Drop for Own {
    fn drop(&mut self) {
        // SAFETY: our share, which is released once.
        unsafe { self.1(self.0) };
    }
}

fn explain(error: Raw) -> String {
    // SAFETY: `error` lives during the call, and is not null.
    unsafe {
        let code = nw_error_get_error_code(error);
        match nw_error_get_error_domain(error) {
            TLS => reason(code),
            POSIX => std::io::Error::from_raw_os_error(code).kind().to_string(),
            _ => Object::new(nw_error_copy_cf_error(error))
                .and_then(|e| read(&Object::new(CFErrorCopyDescription(e.0))?))
                .unwrap_or_else(|| format!("error {code}")),
        }
    }
}

pub struct Network {
    connection: Own,
    /// All answers for the connection come here, in order.
    queue: Arc<Own>,
    /// Our layer, when the system has started it.
    framer: Arc<Mutex<Option<Own>>>,
    mail: Arc<Mail>,
}

impl Network {
    pub fn start(mail: Arc<Mail>, host: &str, trust: Arc<Trust>) -> Option<Self> {
        let framer = Arc::new(Mutex::new(None));
        // SAFETY: each object lives during the calls it takes part in, and the system copies the blocks.
        // Everything with "create" and "copy" in the name is ours.
        unsafe {
            let queue = Arc::new(Own::dispatch(dispatch_queue_create(c"dopeplayer.tls".as_ptr(), null()))?);
            let parameters =
                Own::network(nw_parameters_create_secure_udp(_nw_parameters_configure_protocol_disable, _nw_parameters_configure_protocol_default_configuration))?;
            nw_parameters_set_prefer_no_proxy(parameters.0, true);
            let stack = Own::network(nw_parameters_copy_default_protocol_stack(parameters.0))?;
            let layer = Own::network(Self::layer(mail.clone(), framer.clone()))?;
            nw_protocol_stack_prepend_application_protocol(stack.0, layer.0);
            let tls = Own::network(nw_tls_create_options())?;
            Self::secure(tls.0, mail.clone(), host, trust)?;
            nw_protocol_stack_prepend_application_protocol(stack.0, tls.0);
            // Any address: nothing is sent there.
            let nowhere = Own::network(nw_endpoint_create_host(c"127.0.0.1".as_ptr(), c"42".as_ptr()))?;
            let connection = Own::network(nw_connection_create(nowhere.0, parameters.0))?;
            nw_connection_set_queue(connection.0, queue.0);
            let to = mail.clone();
            let changed = Block::new2(move |state: c_int, error: Raw| match state {
                READY => to.ready(),
                WAITING | FAILED if !error.is_null() => to.failed(explain(error)),
                FAILED => to.failed("unknown why".into()),
                _ => {}
            });
            nw_connection_set_state_changed_handler(connection.0, changed.raw());
            nw_connection_start(connection.0);
            Some(Self { connection, queue, framer, mail })
        }
    }

    /// The layer that receives the encrypted data instead of the network.
    fn layer(mail: Arc<Mail>, place: Arc<Mutex<Option<Own>>>) -> Raw {
        let output = Block::new4(move |framer: Raw, _message: Raw, size: usize, _complete: bool| {
            let mail = mail.clone();
            let take = Block::new3(move |data: *mut u8, size: usize, _complete: bool| {
                if !data.is_null() {
                    // SAFETY: the system promises that `data` is this long during the call.
                    mail.raw(unsafe { std::slice::from_raw_parts(data, size) });
                }
                size
            });
            // SAFETY: `framer` lives during the call, and the block runs before the answer.
            unsafe { nw_framer_parse_output(framer, 1, size.max(1), null_mut(), take.raw()) };
        });
        let start = Block::new1(move |framer: Raw| {
            // Nothing ever comes from the connection below.
            let input = Block::new1(|_framer: Raw| 0usize);
            let stop = Block::new1(|_framer: Raw| true);
            // SAFETY: `framer` lives during the call, and `retain` gives us a share of our own.
            unsafe {
                nw_framer_set_input_handler(framer, input.raw());
                nw_framer_set_output_handler(framer, output.raw());
                nw_framer_set_stop_handler(framer, stop.raw());
                *place.lock().unwrap_or_else(|e| e.into_inner()) = Own::network(nw_retain(framer));
            }
            STARTED
        });
        // SAFETY: the system copies the block and the name.
        unsafe {
            match Own::network(nw_framer_create_definition(c"dopeplayer".as_ptr(), 0, start.raw())) {
                Some(definition) => nw_framer_create_options(definition.0),
                None => null(),
            }
        }
    }

    /// Lowest version, the name and our own check of the certificate.
    unsafe fn secure(tls: Raw, mail: Arc<Mail>, host: &str, trust: Arc<Trust>) -> Option<()> {
        // SAFETY: as in `start`.
        unsafe {
            let options = nw_tls_copy_sec_protocol_options(tls);
            if options.is_null() {
                return None;
            }
            let options = Own(options, sec_release);
            sec_protocol_options_set_min_tls_protocol_version(options.0, TLS_1_2);
            // An address is not sent as a name.
            if host.parse::<IpAddr>().is_err() {
                let name = CString::new(host).ok()?;
                sec_protocol_options_set_tls_server_name(options.0, name.as_ptr());
            }
            let host = host.to_owned();
            let verify = Block::new3(move |_metadata: Raw, chain: Raw, complete: Raw| {
                let result = match Object::new(sec_trust_copy_ref(chain)) {
                    _ if !trust.verify => Ok(()),
                    Some(chain) => trust.check(&chain, &host),
                    None => Err("no certificate".to_owned()),
                };
                let good = result.is_ok();
                if let Err(why) = result {
                    mail.failed(why);
                }
                answer(complete, good);
            });
            // The check can fetch from the network, so it must not block anything else.
            sec_protocol_options_set_verify_block(options.0, verify.raw(), dispatch_get_global_queue(SOON, 0));
        }
        Some(())
    }

    /// Gives the encryption `data`, or the end if it is empty.
    fn deliver(&self, data: Vec<u8>) {
        let framer = self.framer.lock().unwrap_or_else(|e| e.into_inner());
        let Some(framer) = framer.as_ref() else { return self.mail.failed("the encryption is not running".into()) };
        // SAFETY: `framer` is our own share, and the system copies the block.
        unsafe {
            let Some(message) = Own::network(nw_framer_message_create(framer.0)) else { return self.mail.failed("the encryption is closed".into()) };
            let (mail, queue, Some(inside)) = (self.mail.clone(), self.queue.clone(), Own::network(nw_retain(framer.0))) else { return };
            let run = Block::new0(move || {
                nw_framer_deliver_input(inside.raw(), data.as_ptr(), data.len(), message.raw(), data.is_empty());
                // Through the queue, so that what the delivery led to comes first.
                let note = Box::into_raw(Box::new((mail.clone(), data.len())));
                dispatch_async_f(queue.raw(), note.cast(), digested);
            });
            nw_framer_async(framer.0, run.raw());
        }
    }
}

unsafe extern "C" fn digested(note: *mut c_void) {
    // SAFETY: from `deliver`, once.
    let (mail, size) = *unsafe { Box::from_raw(note.cast::<(Arc<Mail>, usize)>()) };
    mail.digested(size);
}

impl Machine for Network {
    fn feed(&mut self, raw: &[u8]) {
        self.deliver(raw.to_vec());
    }

    fn end(&mut self) {
        self.deliver(Vec::new());
    }

    fn seal(&mut self, plain: &[u8]) {
        let mail = self.mail.clone();
        let done = Block::new1(move |error: Raw| match error.is_null() {
            true => mail.sealed(),
            false => mail.failed(explain(error)),
        });
        // SAFETY: without a destructor of our own `plain` is copied, and the block too.
        unsafe {
            let Some(data) = Own::dispatch(dispatch_data_create(plain.as_ptr().cast(), plain.len(), null(), null())) else {
                return self.mail.failed("out of memory".into());
            };
            nw_connection_send(self.connection.0, data.0, _nw_content_context_default_message, false, done.raw());
        }
    }

    fn want(&mut self, most: usize) {
        let mail = self.mail.clone();
        let done = Block::new4(move |content: Raw, _context: Raw, complete: bool, error: Raw| {
            if !content.is_null() {
                let (mut from, mut size) = (null(), 0);
                // SAFETY: `from` is valid as long as `map` lives.
                unsafe {
                    let map = Own::dispatch(dispatch_data_create_map(content, &mut from, &mut size));
                    if map.is_some() && size > 0 {
                        return mail.plain(std::slice::from_raw_parts(from.cast(), size));
                    }
                }
            }
            match (error.is_null(), complete) {
                (false, _) => mail.drained(explain(error)),
                (true, true) => mail.closed(),
                // Empty, but more may come: the reader has to ask again.
                (true, false) => mail.plain(&[]),
            }
        });
        // SAFETY: the system copies the block.
        unsafe { nw_connection_receive(self.connection.0, 1, most as u32, done.raw()) };
    }
}

impl Drop for Network {
    fn drop(&mut self) {
        // SAFETY: the connection is ours. No more answers come that anyone reads.
        unsafe { nw_connection_cancel(self.connection.0) };
        *self.framer.lock().unwrap_or_else(|e| e.into_inner()) = None;
    }
}
