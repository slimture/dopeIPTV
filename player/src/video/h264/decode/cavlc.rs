//! Koefficienter i CAVLC (ITU-T H.264, 9.2).
use std::sync::LazyLock;

use super::bits::Reader;
use super::tables::{
    RUN_BEFORE, TOKEN_0, TOKEN_2, TOKEN_4, TOKEN_8, TOKEN_DC_420, TOKEN_DC_422, TOTAL_ZEROS_1, TOTAL_ZEROS_8,
    TOTAL_ZEROS_DC_420, TOTAL_ZEROS_DC_422,
};
use crate::video::h264::bits::{Fault, Res};

/// Slår upp ett kodord på de närmaste 16 bitarna, i två steg om åtta.
pub struct Vlc {
    /// Längd i den övre byten och värde i den undre. Med högsta biten
    /// satt är resten var nästa steg börjar i `more`.
    first: [u16; 256],
    more: Vec<u16>,
}

impl Vlc {
    fn new(codes: impl IntoIterator<Item = (&'static str, u8)>) -> Self {
        let (mut table, mut more) = ([0u16; 256], Vec::new());
        for (code, value) in codes {
            let length = code.len();
            let bits = usize::from_str_radix(code, 2).unwrap();
            let entry = (length as u16) << 8 | u16::from(value);
            if length <= 8 {
                let first = bits << (8 - length);
                table[first..first + (1 << (8 - length))].fill(entry);
            } else {
                let prefix = bits >> (length - 8);
                if table[prefix] == 0 {
                    table[prefix] = 0x8000 | more.len() as u16;
                    more.resize(more.len() + 256, 0);
                }
                let first = usize::from(table[prefix] & 0x7fff) + ((bits << (16 - length)) & 0xff);
                more[first..first + (1 << (16 - length))].fill(entry);
            }
        }
        Self { first: table, more }
    }

    /// Kodordet överst i `window`: hur långt det är, och värdet.
    #[inline(always)]
    fn read(&self, window: u64) -> Res<(u32, usize)> {
        let mut entry = self.first[(window >> 56) as usize];
        if entry & 0x8000 != 0 {
            entry = self.more[usize::from(entry & 0x7fff) + (window >> 48 & 0xff) as usize];
        }
        if entry == 0 {
            return Err(Fault::Invalid("kodord"));
        }
        Ok((u32::from(entry >> 8), usize::from(entry as u8)))
    }
}

pub struct Tables {
    /// För nC 0 till 1, 2 till 3, 4 till 7, från 8, och för kromats DC
    /// i 4:2:0 och 4:2:2. Värdet är TotalCoeff << 2 | TrailingOnes.
    token: [Vlc; 6],
    total_zeros: Vec<Vlc>,
    total_zeros_dc: [Vec<Vlc>; 2],
    /// För högst sex nollor kvar, och sedan för fler: de tre närmaste
    /// bitarna ger längden i de fyra övre bitarna och värdet i de undre.
    /// Med fler än sex nollor kvar är koderna från 7 bara nollor och en etta.
    run_before: [[u8; 8]; 7],
}

pub static TABLES: LazyLock<Tables> = LazyLock::new(|| {
    let token = |codes: &[(&'static str, u8, u8)]| Vlc::new(codes.iter().map(|&(code, ones, total)| (code, total << 2 | ones)));
    let plain = |tables: &[&[&'static str]]| -> Vec<Vlc> {
        tables.iter().map(|codes| Vlc::new(codes.iter().enumerate().map(|(i, &code)| (code, i as u8)))).collect()
    };
    let mut total_zeros = plain(&TOTAL_ZEROS_1);
    total_zeros.extend(plain(&TOTAL_ZEROS_8));
    Tables {
        token: [token(&TOKEN_0), token(&TOKEN_2), token(&TOKEN_4), token(&TOKEN_8), token(&TOKEN_DC_420), token(&TOKEN_DC_422)],
        total_zeros,
        total_zeros_dc: [plain(&TOTAL_ZEROS_DC_420), plain(&TOTAL_ZEROS_DC_422)],
        run_before: std::array::from_fn(|left| {
            let mut table = [0; 8];
            for (run, code) in RUN_BEFORE[left].iter().enumerate().filter(|(_, code)| code.len() <= 3) {
                let first = usize::from_str_radix(code, 2).unwrap() << (3 - code.len());
                table[first..first + (8 >> code.len())].fill((code.len() << 4 | run) as u8);
            }
            table
        }),
    }
});

/// Vad nC är för ett block.
#[derive(Clone, Copy)]
pub enum Context {
    /// Medelvärdet av grannarnas antal.
    Count(u32),
    /// Kromats DC i 4:2:0 (nC = -1) eller 4:2:2 (nC = -2).
    ChromaDc420,
    ChromaDc422,
}

/// residual_block_cavlc för ett block med högst `max` koefficienter.
/// Varje nivå lämnas till `put` med sin plats i listan. Svaret är
/// TotalCoeff.
#[inline]
pub fn residual(bits: &mut Reader, t: &Tables, context: Context, max: usize, mut put: impl FnMut(usize, i32)) -> Res<usize> {
    let mut found = Found { levels: [0; 16], places: [0; 16] };
    let total = read(bits, t, context, max, &mut found)?;
    for (&place, &level) in found.places.iter().zip(&found.levels).take(total) {
        put(place.into(), level);
    }
    Ok(total)
}

/// Nivåerna i ett block och deras platser, den sista först.
struct Found {
    levels: [i32; 16],
    places: [u8; 16],
}

/// Läsningen för sig, på ett enda ställe: utrullad hos alla som anropar
/// fyller den processorns minne för kod.
#[inline(never)]
fn read(bits: &mut Reader, t: &Tables, context: Context, max: usize, found: &mut Found) -> Res<usize> {
    let table = match context {
        Context::Count(0..=1) => 0,
        Context::Count(2..=3) => 1,
        Context::Count(4..=7) => 2,
        Context::Count(_) => 3,
        Context::ChromaDc420 => 4,
        Context::ChromaDc422 => 5,
    };
    // Högst sexton bitar och tre tecken: allt ryms i ett fönster.
    let window = bits.window();
    let (length, token) = t.token[table].read(window)?;
    let (total, ones) = (token >> 2, token & 3);
    bits.skip(length + ones as u32);
    if total == 0 {
        return Ok(0);
    }
    if total > max {
        return Err(Fault::Invalid("coeff_token"));
    }
    // Nivåerna, den sista i blocket först (9.2.2).
    let Found { levels, places } = found;
    // Alla tre skrivs alltid: de som inte är ettor skrivs över nedan.
    let signs = window << length;
    for (i, level) in levels[..3].iter_mut().enumerate() {
        *level = 1 - 2 * (signs >> (63 - i) & 1) as i32;
    }
    let mut suffix_length = u32::from(total > 10 && ones < 3);
    for i in ones..total {
        // Högst 26 bitar och sedan 22.
        let window = bits.window();
        let prefix = window.leading_zeros();
        if prefix > 25 {
            return Err(Fault::Invalid("level_prefix"));
        }
        // Det vanliga är en kort början, och de långa är bara några få.
        let (mut suffix_size, mut code) = (suffix_length, (prefix << suffix_length) as i32);
        if prefix >= 14 {
            if prefix >= 15 {
                suffix_size = prefix - 3;
                code = 15 << suffix_length;
                if suffix_length == 0 {
                    code += 15;
                }
                if prefix >= 16 {
                    code += (1 << (prefix - 3)) - 4096;
                }
            } else if suffix_length == 0 {
                suffix_size = 4;
            }
        }
        bits.skip(prefix + 1 + suffix_size);
        code += ((window << (prefix + 1)) >> 1 >> (63 - suffix_size)) as i32;
        if i == ones && ones < 3 {
            code += 2;
        }
        levels[i] = if code & 1 == 0 { (code + 2) >> 1 } else { (-code - 1) >> 1 };
        if suffix_length == 0 {
            suffix_length = 1;
        }
        if levels[i].unsigned_abs() > 3 << (suffix_length - 1) && suffix_length < 6 {
            suffix_length += 1;
        }
    }
    // Nollorna före varje nivå (9.2.3), och var nivåerna hamnar (9.2.4).
    let mut zeros_left = 0;
    let (mut window, mut used) = (bits.window(), 0);
    if total < max {
        let zeros = match context {
            Context::ChromaDc420 => &t.total_zeros_dc[0],
            Context::ChromaDc422 => &t.total_zeros_dc[1],
            Context::Count(_) => &t.total_zeros,
        };
        let (length, value) = zeros[total - 1].read(window)?;
        zeros_left = value;
        (window, used) = (window << length, length);
        if total + zeros_left > max {
            return Err(Fault::Invalid("total_zeros"));
        }
    }
    let mut at = total + zeros_left - 1;
    for (i, place) in places[..total].iter_mut().enumerate() {
        *place = at as u8;
        if i + 1 == total {
            break;
        }
        let mut run = 0;
        if zeros_left > 0 {
            if used > 57 - 11 {
                // Nästa kodord, på högst elva bitar, ryms kanske inte.
                bits.skip(used);
                (window, used) = (bits.window(), 0);
            }
            let entry = t.run_before[zeros_left.min(7) - 1][(window >> 61) as usize];
            let mut length = u32::from(entry >> 4);
            run = usize::from(entry & 15);
            if entry == 0 {
                length = window.leading_zeros() + 1;
                run = length as usize + 3;
                if length > 11 {
                    return Err(Fault::Invalid("run_before"));
                }
            }
            (window, used) = (window << length, used + length);
            if run > zeros_left {
                return Err(Fault::Invalid("run_before"));
            }
            zeros_left -= run;
        }
        at -= run + 1;
    }
    bits.skip(used);
    Ok(total)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn decode(data: &[u8], context: Context, max: usize) -> Res<(Vec<i32>, usize)> {
        let mut bits = Reader::new(data, 0);
        let mut list = vec![0; max];
        residual(&mut bits, &TABLES, context, max, |at, level| list[at] = level)?;
        Ok((list, bits.position()))
    }

    #[test]
    fn exemplet_med_tre_ettor() {
        // Listan 0, 3, 0, 1, -1, -1, 0, 1 och sedan nollor, med nC 0:
        // coeff_token 0000100 (TotalCoeff 5, TrailingOnes 3), tecknen
        // 0, 1, 1 bakifrån, nivån 1 (1), nivån 3 (0010), total_zeros 3
        // (111), och run_before 1 (10), 0 (1), 0 (1), 1 (01).
        let data = [0b0000_1000, 0b1110_0101, 0b1110_1101, 0b1000_0000];
        let (list, used) = decode(&data, Context::Count(0), 16).unwrap();
        assert_eq!(list, [0, 3, 0, 1, -1, -1, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0]);
        assert_eq!(used, 24);
    }

    #[test]
    fn tomt_block_och_fullt_block() {
        assert_eq!(decode(&[0x80], Context::Count(1), 16).unwrap(), (vec![0; 16], 1));
        // nC från 8: sex bitar, 0000 11 är ett tomt block.
        assert_eq!(decode(&[0b0000_1100], Context::Count(8), 15).unwrap(), (vec![0; 15], 6));
        // Kromats DC i 4:2:0: 000101 är tre ettor av tre, sedan tecknen
        // 000 och total_zeros 0 (1).
        let (list, used) = decode(&[0b0001_0100, 0b0100_0000], Context::ChromaDc420, 4).unwrap();
        assert_eq!((list, used), (vec![1, 1, 1, 0], 10));
    }

    #[test]
    fn stora_nivaer() {
        // Ett block med en enda nivå, nC 0: coeff_token 000101
        // (TotalCoeff 1, TrailingOnes 0). level_prefix 14 utan suffix
        // ger fyra bitar till: nivåkoden 14 + suffix + 2.
        // 000101, 000000000000001, 1111, total_zeros 0 (1).
        let data = [0b0001_0100, 0, 0b0000_1111, 0b1100_0000];
        let (list, used) = decode(&data, Context::Count(0), 16).unwrap();
        // Koden 14 + 15 + 2 = 31 är udda: (-31 - 1) >> 1 = -16.
        assert_eq!(list[0], -16);
        assert_eq!(used, 26);
        // level_prefix 15: tolv bitar till, och koden ökar med 15.
        // 000101, 15 nollor och en etta, 000000000000, total_zeros 0.
        let data = [0b0001_0100, 0, 0b0000_0100, 0, 0b0010_0000];
        let (list, used) = decode(&data, Context::Count(0), 16).unwrap();
        // 15 + 0 + 15 + 2 = 32: (32 + 2) >> 1 = 17.
        assert_eq!((list[0], used), (17, 35));
    }

    #[test]
    fn trasiga_block_ger_fel() {
        // Bara nollor finns inte som kodord.
        assert!(decode(&[0, 0, 0], Context::Count(0), 16).is_err());
        // Sexton koefficienter i ett block som rymmer femton.
        assert!(decode(&[0b1111_1100, 0, 0], Context::Count(8), 15).is_err());
    }
}
