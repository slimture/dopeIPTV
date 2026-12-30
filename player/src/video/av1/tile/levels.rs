//! The first pass in coeffs, written by hand for processors with
//! AVX2, BMI2 and LZCNT. It does the same thing as `levels_between` in coef.rs,
//! which is the model for it and what the tests compare with.
//!
//! The loop is the hottest in the decoder, and almost the whole chain from one coefficient
//! to the next goes through the range and window of the symbol decoder. The compiler runs
//! out of registers here and puts part of the chain on the stack.
use super::super::consts::*;
use super::super::symbol::{Cdf, SymbolDecoder};
use super::coef::{FOUND, LEVELS, neighbours};
use std::arch::asm;
use std::mem::offset_of;

/// What the loop has in memory, all at fixed distances from one register.
#[repr(C, align(32))]
pub(super) struct Work {
    /// 32768 for each number and the counter.
    top: [u16; 8],
    /// f >> 6 << 6
    high: [u16; 8],
    /// 4 * ( N - 1 - i ), EC_MIN_PROB.
    least_wide: [u16; 8],
    /// What the counter counts to.
    full: [u16; 8],
    /// One step for the counter.
    one: [u16; 8],
    /// span >> 8 << 8
    range: [u16; 8],
    /// `high` for the first and the third number, each in 32 bits of its own.
    even: u64,
    /// `least_wide` for the same two, seven bits up.
    least: u64,
    /// Min( ( the sum + 1 ) >> 1, 4 ) for coeff_base.
    ctx: [u8; 16],
    zero: u64,
    six: u64,
    at: *const u8,
    end: *const u8,
    rbx: u64,
    rbp: u64,
    br: *mut Cdf<4, 4>,
    plan: *const u32,
    cdf: u64,
    stop: u64,
    pub(super) levels: [u16; LEVELS],
    pub(super) found: [u32; FOUND],
}

// SAFETY: the pointers are valid only while `levels` runs and are never read afterwards.
unsafe impl Send for Work {}

impl Work {
    pub(super) fn new() -> Box<Self> {
        Box::new(Self {
            top: [0x8000; 8],
            high: [0xffc0; 8],
            least_wide: [12, 8, 4, 0, 0, 0, 0, 0],
            full: [32; 8],
            one: [0, 0, 0, 1, 0, 0, 0, 0],
            range: [0xff00; 8],
            even: 0x7fc0_0000_7fc0,
            least: 12 << 7 | 4 << 39,
            ctx: [0, 1, 1, 2, 2, 3, 3, 4, 4, 4, 4, 4, 4, 4, 4, 4],
            zero: 0,
            six: 6,
            at: std::ptr::null(),
            end: std::ptr::null(),
            rbx: 0,
            rbp: 0,
            br: std::ptr::null_mut(),
            plan: std::ptr::null(),
            cdf: 0,
            stop: 0,
            levels: [0; LEVELS],
            found: [0; FOUND],
        })
    }
}

// The registers in the loop:
//   rsi  Work                   r11   the window
//   rdi  base_cdfs              r12d  the range (SymbolRange)
//   r8   the entry in the plan  r13w  bits read in below SymbolValue
//   r10  the count in `found`   r14w  SymbolValue
//   r15  the place in `levels`  r9d   the symbol or the level
//   rcx  the table being read   xmm6-xmm11 constants, xmm15 zero

/// A symbol from the table in rcx is added to r9d. The table is adapted with wide registers,
/// as in `SymbolDecoder::four`, and the limits are computed once more there to avoid
/// the path from ordinary registers. The ordinary ones compute two limits in one
/// multiplication. `cmov` does not touch the flags, so `adc` after them counts
/// the comparison before.
macro_rules! symbol { ($refill:literal, $back:literal) => { concat!(
    "mov rdx, [rcx]\n", "vmovq xmm0, qword ptr [rcx]\n",
    "mov eax, r12d\n", "shr eax, 8\n",
    "rorx r14, r11, 48\n",
    "vmovd xmm1, r12d\n", "vmovd xmm2, r14d\n",
    "vpshuflw xmm1, xmm1, 0\n", "vpshuflw xmm2, xmm2, 0\n",
    "vpand xmm1, xmm1, xmm9\n",
    "vpand xmm3, xmm0, xmm7\n", "vpaddw xmm3, xmm3, xmm3\n",
    "vpmulhuw xmm3, xmm3, xmm1\n", "vpaddw xmm3, xmm3, xmm8\n",
    "vpsubusw xmm3, xmm3, xmm2\n", "vpcmpeqw xmm3, xmm3, xmm15\n",
    "vpsrlq xmm4, xmm0, 52\n",
    "vpsubw xmm1, xmm6, xmm0\n", "vpsrlw xmm1, xmm1, 5\n", "vpsrlw xmm2, xmm0, 5\n",
    "vpsrlw xmm1, xmm1, xmm4\n", "vpsrlw xmm2, xmm2, xmm4\n",
    "vpcmpgtw xmm5, xmm10, xmm0\n",
    "vpaddw xmm1, xmm0, xmm1\n", "vpsubw xmm2, xmm0, xmm2\n",
    "vpand xmm5, xmm5, xmm11\n", "vpaddw xmm2, xmm2, xmm5\n",
    "vpblendvb xmm1, xmm1, xmm2, xmm3\n",
    "vmovq qword ptr [rcx], xmm1\n",
    "mov rbp, rdx\n", "shr rdx, 16\n", "and rbp, [rsi + {even}]\n", "and edx, 0x7fc0\n",
    "imul rbp, rax\n", "imul edx, eax\n",
    "add rbp, [rsi + {least}]\n", "add edx, 1024\n",
    "mov ebx, ebp\n", "shr ebx, 7\n", "shr edx, 7\n", "shr rbp, 39\n",
    "sub r12d, ebx\n", "mov eax, ebx\n", "sub eax, edx\n",
    "mov ecx, edx\n", "sub ecx, ebp\n",
    "cmp r14w, bp\n", "cmovb ecx, ebp\n", "cmovb ebp, [rsi + {zero}]\n", "adc r9d, 0\n",
    "cmp r14w, bx\n", "cmovb r12d, eax\n", "cmovb ebx, edx\n", "adc r9d, 0\n",
    "cmp r14w, dx\n", "cmovb r12d, ecx\n", "cmovb ebx, ebp\n", "adc r9d, 0\n",
    "shl rbx, 48\n", "sub r11, rbx\n",
    "lzcnt ax, r12w\n", "shlx r12d, r12d, eax\n", "shlx r11, r11, rax\n",
    "sub r13w, ax\n", "js ", $refill, "f\n", $back, ":\n",
) } }

/// The refill for `symbol!`, beside the loop: the same as `refill` in
/// symbol.rs, eight bytes at once or one at a time at the end of the tile.
macro_rules! refill { ($refill:literal, $back:literal, $byte:literal, $end:literal, $zero:literal) => { concat!(
    $refill, ":\n",
    "mov rbp, [rsi + {at}]\n", "lea rax, [rbp + 8]\n",
    "movsx r13d, r13w\n",
    "cmp rax, [rsi + {end}]\n", "ja ", $byte, "f\n",
    "mov rax, [rbp]\n", "bswap rax\n", "not rax\n", "lea ebx, [r13 + 16]\n", "shrx rax, rax, rbx\n", "or r11, rax\n",
    "mov eax, 48\n", "sub eax, r13d\n", "shr eax, 3\n", "add rbp, rax\n", "mov [rsi + {at}], rbp\n", "lea r13d, [r13 + rax * 8]\n",
    "jmp ", $back, "b\n",
    $byte, ":\n",
    "mov eax, 40\n", "sub eax, r13d\n",
    $end, ":\n", "mov ebx, 0xff\n", "cmp rbp, [rsi + {end}]\n", "jae ", $zero, "f\n", "movzx ebx, byte ptr [rbp]\n", "xor ebx, 0xff\n", $zero, ":\n",
    "shlx rbx, rbx, rax\n", "or r11, rbx\n", "inc rbp\n", "sub eax, 8\n", "jns ", $end, "b\n",
    "mov [rsi + {at}], rbp\n", "mov r13d, 40\n", "sub r13d, eax\n",
    "jmp ", $back, "b\n",
) } }

/// `levels_between` for a tile where the tables adapt.
///
/// # Safety
/// The processor must have AVX2, BMI2 and LZCNT, and `plan` must come from `Plans`:
/// the positions and the contexts in it are checked there and not here.
#[target_feature(enable = "avx2,bmi1,bmi2,lzcnt")]
#[inline(never)]
pub(super) unsafe fn levels<const CLASS: usize>(
    sym: &mut SymbolDecoder<'_>,
    work: &mut Work,
    count: usize,
    plan: &[u32],
    base_cdfs: &mut [Cdf<4, 4>; SIG_COEF_CONTEXTS],
    br_cdfs: &mut [Cdf<4, 4>; LEVEL_CONTEXTS],
) -> usize {
    assert!(sym.updates() && count <= FOUND && plan.len() <= FOUND - count);
    if plan.is_empty() {
        return count;
    }
    let data = sym.data.as_ptr_range();
    let mut count = count;
    work.at = data.start.wrapping_add(sym.pos);
    work.end = data.end;
    work.br = br_cdfs.as_mut_ptr();
    work.plan = plan.as_ptr();
    // SAFETY: the plan is read from the back to its start. The positions in it fit in
    // `levels` with the neighbors, and the contexts in the tables (`Plans::new` checks
    // both). `found` has room for the whole plan. Data is read only below `end`.
    // rbx and rbp must not be handed to asm! and are therefore saved in `Work`.
    unsafe {
        asm!(
            "mov [rsi + {rbx}], rbx",
            "mov [rsi + {rbp}], rbp",
            "vmovdqa xmm6, [rsi]",
            "vmovdqa xmm7, [rsi + 16]",
            "vmovdqa xmm8, [rsi + 32]",
            "vmovdqa xmm10, [rsi + 48]",
            "vmovdqa xmm11, [rsi + 64]",
            "vmovdqa xmm9, [rsi + 80]",
            "vpxor xmm15, xmm15, xmm15",
            ".p2align 5",
            "2:",
            "mov eax, [r8 - 4]",
            "sub r8, 4",
            "mov ebx, eax",
            "and ebx, 0x7ff",
            "mov [rsi + r10 * 4 + {found}], eax",
            "lea r15, [rsi + rbx * 2 + {levels}]",
            "shr eax, 26",
            "movzx ecx, word ptr [r15 + {n0}]",
            "add cx, [r15 + {n1}]",
            "add cx, [r15 + {n2}]",
            "add cx, [r15 + {n3}]",
            "add cx, [r15 + {n4}]",
            "movzx ecx, ch",
            "movzx ecx, byte ptr [rsi + rcx + {ctx}]",
            "add ecx, eax",
            "lea rcx, [rdi + rcx * 8]",
            "xor r9d, r9d",
            symbol!("3", "4"),
            "cmp r9d, 1",
            "sbb r10, -1",
            "cmp r9d, 2",
            "ja 5f",
            "imul r9d, r9d, 0x101",
            "7:",
            "mov [r15], r9w",
            "cmp r8, [rsi + {plan}]",
            "jne 2b",
            "jmp 9f",
            "5:",
            "movzx ecx, word ptr [r15 + {n0}]",
            "add cx, [r15 + {n1}]",
            "add cx, [r15 + {n2}]",
            "movzx ecx, cl",
            "inc ecx",
            "shr ecx, 1",
            "cmp ecx, 6",
            "cmova ecx, [rsi + {six}]",
            "mov eax, [r8]",
            "shr eax, 21",
            "and eax, 3",
            "imul eax, eax, 7",
            "add ecx, eax",
            "mov rax, [rsi + {br}]",
            "lea rcx, [rax + rcx * 8]",
            "mov [rsi + {cdf}], rcx",
            "mov dword ptr [rsi + {stop}], 6",
            "8:",
            symbol!("30", "31"),
            "mov eax, [rsi + {stop}]",
            "cmp r9d, eax",
            "jb 6f",
            "cmp eax, 15",
            "je 6f",
            "add eax, 3",
            "mov [rsi + {stop}], eax",
            "mov rcx, [rsi + {cdf}]",
            "jmp 8b",
            "6:",
            "or r9d, 0x300",
            "jmp 7b",
            refill!("3", "4", "20", "21", "22"),
            refill!("30", "31", "24", "25", "26"),
            "9:",
            "mov rbx, [rsi + {rbx}]",
            "mov rbp, [rsi + {rbp}]",
            even = const offset_of!(Work, even),
            least = const offset_of!(Work, least),
            ctx = const offset_of!(Work, ctx),
            zero = const offset_of!(Work, zero),
            six = const offset_of!(Work, six),
            at = const offset_of!(Work, at),
            end = const offset_of!(Work, end),
            rbx = const offset_of!(Work, rbx),
            rbp = const offset_of!(Work, rbp),
            br = const offset_of!(Work, br),
            plan = const offset_of!(Work, plan),
            cdf = const offset_of!(Work, cdf),
            stop = const offset_of!(Work, stop),
            levels = const offset_of!(Work, levels),
            found = const offset_of!(Work, found),
            n0 = const 2 * neighbours(CLASS).0[0],
            n1 = const 2 * neighbours(CLASS).0[1],
            n2 = const 2 * neighbours(CLASS).0[2],
            n3 = const 2 * neighbours(CLASS).1[0],
            n4 = const 2 * neighbours(CLASS).1[1],
            in("rsi") work,
            in("rdi") base_cdfs.as_mut_ptr(),
            inout("r8") plan.as_ptr_range().end => _,
            inout("r10") count,
            inout("r11") sym.window,
            inout("r12d") sym.span,
            inout("r13d") sym.ahead,
            out("rax") _, out("rcx") _, out("rdx") _, out("r9") _, out("r14") _, out("r15") _,
            out("xmm0") _, out("xmm1") _, out("xmm2") _, out("xmm3") _, out("xmm4") _, out("xmm5") _,
            out("xmm6") _, out("xmm7") _, out("xmm8") _, out("xmm9") _, out("xmm10") _, out("xmm11") _, out("xmm15") _,
            options(nostack)
        );
    }
    // Only the low 16 bits are counted in the loop.
    sym.ahead = i32::from(sym.ahead as i16);
    sym.pos = work.at as usize - data.start as usize;
    count
}
