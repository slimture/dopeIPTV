//! Ett block: från koefficienter till skillnader (bilaga A).

/// Koefficienterna, kolumn för kolumn: `[kolumn][rad]`.
pub type Block = [[i32; 8]; 8];
/// Skillnaderna, rad för rad.
pub type Residue = [[i32; 8]; 8];

/// Åtta tal i taget, i `N` spår bredvid varandra.
#[inline(always)]
fn eight(v: &mut [[i32; 8]; 8], from: usize, lanes: usize, add: i32, shift: u32, last: i32) {
    for n in from..from + lanes {
        let c: [i32; 8] = std::array::from_fn(|k| v[k][n]);
        let (a, b) = (12 * (c[0] + c[4]) + add, 12 * (c[0] - c[4]) + add);
        let (e, f) = (16 * c[2] + 6 * c[6], 6 * c[2] - 16 * c[6]);
        let even = [a + e, b + f, b - f, a - e];
        let odd = [
            16 * c[1] + 15 * c[3] + 9 * c[5] + 4 * c[7],
            15 * c[1] - 4 * c[3] - 16 * c[5] - 9 * c[7],
            9 * c[1] - 16 * c[3] + 4 * c[5] + 15 * c[7],
            4 * c[1] - 9 * c[3] + 15 * c[5] - 16 * c[7],
        ];
        for k in 0..4 {
            v[k][n] = (even[k] + odd[k]) >> shift;
            v[7 - k][n] = (even[k] - odd[k] + last) >> shift;
        }
    }
}

#[inline(always)]
fn four(v: &mut [[i32; 8]; 8], at: usize, from: usize, lanes: usize, add: i32, shift: u32) {
    for n in from..from + lanes {
        let c: [i32; 4] = std::array::from_fn(|k| v[at + k][n]);
        let (a, b) = (17 * (c[0] + c[2]) + add, 17 * (c[0] - c[2]) + add);
        let (e, f) = (22 * c[1] + 10 * c[3], 10 * c[1] - 22 * c[3]);
        v[at][n] = (a + e) >> shift;
        v[at + 1][n] = (b + f) >> shift;
        v[at + 2][n] = (b - f) >> shift;
        v[at + 3][n] = (a - e) >> shift;
    }
}

#[inline(always)]
fn turn(v: &Block) -> Residue {
    std::array::from_fn(|y| std::array::from_fn(|x| v[x][y]))
}

/// Alla koefficienter är noll utom den första.
pub fn flat(dc: i32) -> i32 {
    // Samma räkning som i `whole`, där den sista halvan avrundas lite uppåt.
    // Tillägget ändrar aldrig något när bara den första finns: 12 går inte
    // jämnt upp så att 127 rester nås.
    (12 * ((12 * dc + 4) >> 3) + 64) >> 7
}

pub fn whole(mut v: Block) -> Residue {
    eight(&mut v, 0, 8, 4, 3, 0);
    let mut out = turn(&v);
    eight(&mut out, 0, 8, 64, 7, 1);
    out
}

/// Ett delat block. Koefficienterna för varje del ligger där delen ligger.
pub fn split(mut v: Block, kind: u32) -> Residue {
    if kind == 1 {
        eight(&mut v, 0, 8, 4, 3, 0);
    } else {
        four(&mut v, 0, 0, 8, 4, 3);
        four(&mut v, 4, 0, 8, 4, 3);
    }
    let mut out = turn(&v);
    if kind == 2 {
        eight(&mut out, 0, 8, 64, 7, 1);
    } else {
        four(&mut out, 0, 0, 8, 64, 7);
        four(&mut out, 4, 0, 8, 64, 7);
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn bara_likstrom_ar_slatt() {
        for dc in -2048..2048 {
            let mut block = [[0; 8]; 8];
            block[0][0] = dc;
            let full = whole(block);
            if full != [[flat(dc); 8]; 8] {
                assert!(full[..4] == [[flat(dc); 8]; 4], "{dc}");
            }
        }
    }
}
