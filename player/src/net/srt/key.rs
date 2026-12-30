//! The encryption in SRT (draft-sharabayko-srt-01, 3.2.2 and chapter 6): the content with AES in
//! counter mode, and its key encrypted with the password.
use super::super::aes::{Ctr, unwrap, wrap};
use super::super::error::{Error, Kind};
use super::super::sum::pbkdf2;
use super::packet::{word, words};

const ROUNDS: usize = 2048;
const HEAD: usize = 16;
const SALT: usize = 16;
/// Version 1, the kind key, and a signature.
const SIGN: u32 = 0x1220_2900;
/// AES in counter mode, no authentication, and MPEG-TS in SRT.
const HOW: u32 = 0x0200_0200;

/// This many bytes that cannot be guessed, from the system.
#[cfg(unix)]
pub fn random(out: &mut [u8]) -> Result<(), Error> {
    use std::io::Read;
    let result = std::fs::File::open("/dev/urandom").and_then(|mut f| f.read_exact(out));
    result.map_err(|e| Kind::Io(e.kind()).into())
}

#[cfg(windows)]
pub fn random(out: &mut [u8]) -> Result<(), Error> {
    #[link(name = "bcryptprimitives", kind = "raw-dylib")]
    unsafe extern "system" {
        fn ProcessPrng(data: *mut u8, length: usize) -> i32;
    }
    // SAFETY: writes `length` bytes, which `out` has room for.
    let ok = unsafe { ProcessPrng(out.as_mut_ptr(), out.len()) };
    if ok == 0 { Err(Kind::Io(std::io::ErrorKind::Other).into()) } else { Ok(()) }
}

/// The keys to the content. They are changed during the live stream: a new one comes in advance in
/// the place that is not in use.
pub struct Lock {
    password: String,
    /// Even and odd, with the salt they came with.
    keys: [Option<(Vec<u8>, [u8; SALT])>; 2],
}

impl Lock {
    /// A new key, and the message that gives it to the server.
    pub fn new(password: &str, length: usize) -> Result<(Self, Vec<u8>), Error> {
        let (mut salt, mut key) = ([0; SALT], vec![0; length]);
        random(&mut salt)?;
        random(&mut key)?;
        let mut out = words(&[SIGN | 1, 0, HOW, (SALT as u32 / 4) << 8 | length as u32 / 4]);
        out.extend(salt);
        out.extend(wrap(&Self::from_password(password, &salt, length), &key));
        Ok((Self { password: password.to_owned(), keys: [Some((key, salt)), None] }, out))
    }

    fn from_password(password: &str, salt: &[u8], length: usize) -> Vec<u8> {
        pbkdf2(password.as_bytes(), &salt[salt.len() - 8..], ROUNDS, length)
    }

    /// New keys from the server. False when they cannot be opened.
    pub fn learn(&mut self, d: &[u8]) -> bool {
        let Some((first, sizes)) = word(d, 0).zip(word(d, 3)) else { return false };
        let (salt, length) = ((sizes >> 8 & 0xff) as usize * 4, (sizes & 0xff) as usize * 4);
        let which = first & 3;
        if first & 0x7fff_ff00 != SIGN || which == 0 || salt != SALT || !matches!(length, 16 | 24 | 32) {
            return false;
        }
        let Some((salt, locked)) = d[HEAD..].split_first_chunk::<SALT>() else { return false };
        let count = which.count_ones() as usize;
        let Some(open) = locked.get(..8 + count * length).and_then(|l| unwrap(&Self::from_password(&self.password, salt, length), l)) else {
            return false;
        };
        let places = [0, 1].into_iter().filter(|n| which >> n & 1 == 1);
        places.zip(open.chunks_exact(length)).for_each(|(at, key)| self.keys[at] = Some((key.to_vec(), *salt)));
        true
    }

    /// False when the key does not exist.
    pub fn open(&self, which: u8, number: u32, data: &mut [u8]) -> bool {
        let Some((key, salt)) = self.keys.get(usize::from(which).wrapping_sub(1)).and_then(Option::as_ref) else { return false };
        let mut counter = [0; 16];
        counter[..14].copy_from_slice(&salt[..14]);
        counter[10..14].iter_mut().zip(number.to_be_bytes()).for_each(|(c, n)| *c ^= n);
        Ctr::new(key, counter).apply(data);
        true
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn nyckeln_kommer_fram() {
        for length in [16, 24, 32] {
            let (ours, message) = Lock::new("ett långt lösenord", length).unwrap();
            let mut theirs = Lock { password: "ett långt lösenord".into(), keys: [None, None] };
            assert!(theirs.learn(&message));
            let mut data = *b"nagot som ska vara hemligt en stund";
            assert!(ours.open(1, 77, &mut data) && data != *b"nagot som ska vara hemligt en stund");
            assert!(theirs.open(1, 77, &mut data) && !theirs.open(2, 77, &mut data) && !theirs.open(0, 1, &mut []));
            assert_eq!(&data, b"nagot som ska vara hemligt en stund");
            assert!(!Lock { password: "fel".into(), keys: [None, None] }.learn(&message));
            for end in 0..message.len() {
                assert!(!theirs.learn(&message[..end]));
            }
        }
    }
}
