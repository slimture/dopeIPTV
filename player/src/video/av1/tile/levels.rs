//! Den första genomgången i coeffs, skriven för hand för processorer med
//! AVX2, BMI2 och LZCNT. Den gör samma sak som `levels_between` i coef.rs,
//! som är förlagan och det som proven jämför med.
//!
//! Slingan är avkodarens hetaste, och nästan hela kedjan från en koefficient
//! till nästa går genom symbolavkodarens bredd och fönster. Kompilatorn får
//! slut på register här och lägger en del av kedjan på stacken.
use super::super::consts::*;
use super::super::symbol::{Cdf, SymbolDecoder};
use super::coef::{FOUND, LEVELS, neighbours};
use std::arch::asm;
use std::mem::offset_of;

/// Det som slingan har i minnet, allt på fasta avstånd från ett register.
#[repr(C, align(32))]
pub(super) struct Work {
    /// 32768 för varje tal och räknaren.
    top: [u16; 8],
    /// f >> 6 << 6
    high: [u16; 8],
    /// 4 * ( N - 1 - i ), EC_MIN_PROB.
    least_wide: [u16; 8],
    /// Dit räknaren räknar.
    full: [u16; 8],
    /// Ett steg för räknaren.
    one: [u16; 8],
    /// span >> 8 << 8
    range: [u16; 8],
    /// `high` för det första och det tredje talet, var för sig i 32 bitar.
    even: u64,
    /// `least_wide` för samma två, sju bitar upp.
    least: u64,
    /// Min( ( summan + 1 ) >> 1, 4 ) för coeff_base.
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

// SAFETY: pekarna gäller bara medan `levels` kör och läses aldrig efteråt.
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

// Registren i slingan:
//   rsi  Work                 r11   fönstret
//   rdi  base_cdfs            r12d  bredden (SymbolRange)
//   r8   posten i planen      r13w  inlästa bitar under SymbolValue
//   r10  antalet i `found`    r14w  SymbolValue
//   r15  platsen i `levels`   r9d   symbolen eller nivån
//   rcx  tabellen som läses   xmm6-xmm11 fasta tal, xmm15 noll

/// En symbol ur tabellen i rcx läggs till r9d. Tabellen anpassas brett, som i
/// `SymbolDecoder::four`, och gränserna räknas en gång till där för att slippa
/// vägen från vanliga register. De vanliga räknar två gränser i en
/// multiplikation. `cmov` rör inte flaggorna, så `adc` efter dem räknar
/// jämförelsen före.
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

/// Påfyllningen för `symbol!`, vid sidan av slingan: samma som `refill` i
/// symbol.rs, åtta byte på en gång eller en i taget vid rutans slut.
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

/// `levels_between` för en ruta där tabellerna anpassas.
///
/// # Safety
/// Processorn ska ha AVX2, BMI2 och LZCNT, och `plan` ska komma ur `Plans`:
/// platserna och kontexterna i den prövas där och inte här.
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
    // SAFETY: planen läses bakifrån till dess början. Platserna i den ryms i
    // `levels` med grannarna, och kontexterna i tabellerna (`Plans::new` prövar
    // båda). `found` har plats för hela planen. Data läses bara under `end`.
    // rbx och rbp får inte lämnas till asm! och sparas därför i `Work`.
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
    // Bara de låga 16 bitarna räknas i slingan.
    sym.ahead = i32::from(sym.ahead as i16);
    sym.pos = work.at as usize - data.start as usize;
    count
}
