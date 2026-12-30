"""Writes vk.rs: the part of Vulkan that the code mentions, from Khronos' own files.

    python3 src/video/gpu/vk.py FOLDER

FOLDER is https://github.com/KhronosGroup/Vulkan-Headers, where registry/vk.xml and
registry/video.xml are Apache-2.0 or MIT. Only names and numbers are taken from there.
"""
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
PLAIN = {"void": "c_void", "char": "c_char", "float": "f32", "double": "f64", "int8_t": "i8", "uint8_t": "u8", "int16_t": "i16",
         "uint16_t": "u16", "int32_t": "i32", "uint32_t": "u32", "int64_t": "i64", "uint64_t": "u64", "size_t": "usize", "int": "i32"}

types, commands, values, extends = {}, {}, {}, []


def text(node):
    return "".join(node.itertext())


def read(path):
    root = ET.parse(path).getroot()
    for t in root.iter("type"):
        name = t.get("name") or (t.findtext("name") if t.find("name") is not None else None)
        if name and t.get("api") != "vulkansc" and name not in types and t.get("category"):
            types[name] = t
    for c in root.iter("command"):
        if c.get("api") == "vulkansc":
            continue
        if c.get("alias"):
            commands.setdefault(c.get("name"), c.get("alias"))
        elif c.find("proto") is not None:
            commands[c.findtext("proto/name")] = c
    for block in root.iter("enums"):
        for e in block.iter("enum"):
            put(e, None)
    for scope in list(root.iter("feature")) + list(root.iter("extension")):
        if "vulkansc" == scope.get("supported") or scope.get("api") == "vulkansc":
            continue
        for e in scope.iter("enum"):
            if e.get("api") != "vulkansc":
                put(e, scope.get("number"))


def put(e, number):
    name = e.get("name")
    if e.get("alias"):
        values.setdefault(name, ("alias", e.get("alias")))
    elif e.get("bitpos"):
        values[name] = ("bit", int(e.get("bitpos")))
    elif e.get("value"):
        values.setdefault(name, ("value", e.get("value")))
    elif e.get("offset"):
        n = 1000000000 + (int(e.get("extnumber") or number) - 1) * 1000 + int(e.get("offset"))
        values[name] = ("value", str(-n if e.get("dir") == "-" else n))


def value(name):
    kind, v = values[name]
    if kind == "alias":
        return value(v)
    if kind == "bit":
        return 1 << v
    v = v.replace("(~0U)", "4294967295").replace("(~1U)", "4294967294").replace("(~0ULL)", str(2**64 - 1)).rstrip("UL")
    return v if v.startswith('"') else int(v, 0)


def size(expression):
    return value(expression) if expression in values else int(expression)


def kind(name):
    t = types.get(name)
    while t is not None and t.get("alias"):
        name = t.get("alias")
        t = types[name]
    return name, t


used, order = set(), []


def rust(base, stars, constant):
    if base in PLAIN:
        out = PLAIN[base]
    elif base.startswith("PFN_"):
        return "Option<unsafe extern \"system\" fn()>"
    else:
        want(base)
        out = base
    if stars == 0:
        return out
    # Only the innermost star cares about const.
    out = ("*const " if constant else "*mut ") + out
    return "*const " * (stars - 1) + out if constant else "*mut " * (stars - 1) + out


def member(node):
    """Name, type in Rust, and the number of bits if it is a bit field."""
    whole = text(node) if node.find("comment") is None else text(node).replace(node.findtext("comment"), "")
    base, name = node.findtext("type"), node.findtext("name")
    before, after = whole.split(base, 1)
    after = after.split(name)
    bits = re.search(r":\s*(\d+)", after[-1])
    if bits:
        return name, "u32", int(bits.group(1))
    t = rust(base, after[0].count("*"), "const" in before)
    for n in reversed(re.findall(r"\[(\w+)\]", after[-1])):
        t = f"[{t}; {size(n)}]"
    return name, t, None


def want(name):
    if name in used or name in PLAIN:
        return
    used.add(name)
    real, t = kind(name)
    if real != name:
        want(real)
        order.append(f"pub type {name} = {real};")
        return
    if t is None:
        raise SystemExit(f"okänd typ {name}")
    category = t.get("category")
    if category in ("struct", "union"):
        fields = [member(m) for m in t.findall("member") if m.get("api") != "vulkansc"]
        if any(bits for _, _, bits in fields):
            assert all(bits for _, _, bits in fields) and sum(b for _, _, b in fields) <= 32, name
            at, lines = 0, []
            for field, _, bits in fields:
                lines.append(f"    pub const {field}: u32 = {(1 << bits) - 1 << at:#x};")
                at += bits
            order.append(f"#[repr(C)]\n#[derive(Clone, Copy, PartialEq, Eq, Default)]\npub struct {name}(pub u32);\nimpl {name} {{\n" + "\n".join(lines) + "\n}")
            return
        body = "\n".join(f"    pub {'r#type' if f == 'type' else f}: {t}," for f, t, _ in fields)
        stype = next((m.get("values") for m in t.findall("member") if m.findtext("name") == "sType"), None)
        first = f", sType: {value(stype)}" if stype else ""
        word = "struct" if category == "struct" else "union"
        order.append(f"#[repr(C)]\n#[derive(Clone, Copy)]\npub {word} {name} {{\n{body}\n}}\nzeroed!({name}{first});")
    elif category == "handle":
        order.append(f"pub type {name} = {'u64' if 'NON_DISPATCHABLE' in t.findtext('type') else 'usize'};")
    elif category == "bitmask":
        order.append(f"pub type {name} = {'u64' if '64' in t.findtext('type') else 'u32'};")
    elif category == "enum":
        order.append(f"pub type {name} = {'u32' if 'FlagBits' in name else 'i32'};")
    elif category == "basetype" and t.findtext("type") in PLAIN:
        order.append(f"pub type {name} = {PLAIN[t.findtext('type')]};")
    else:
        raise SystemExit(f"cannot do {category} {name}")


def signature(name):
    c = commands[name]
    if isinstance(c, str):
        c = commands[c]
    params = [p for p in c.findall("param") if p.get("api") != "vulkansc"]
    listed = []
    for p in params:
        n, t, _ = member(p)
        if t.startswith("["):  # An array as an argument is a pointer.
            t = "*const " + t[1:].split(";")[0]
        listed.append(f"{n}: {t}")
    back = c.findtext("proto/type")
    back = "" if back == "void" else f" -> {'Option<unsafe extern \"system\" fn()>' if back.startswith('PFN_') else rust(back, 0, False)}"
    order.append(f"pub type PFN_{name} = unsafe extern \"system\" fn({', '.join(listed)}){back};")


def main():
    registry = Path(sys.argv[1]) / "registry"
    read(registry / "vk.xml")
    read(registry / "video.xml")
    source = "".join(p.read_text() for p in sorted(HERE.rglob("*.rs")) + sorted((ROOT / "tests/gpu").rglob("*.rs")) if p.name != "vk.rs")
    names = sorted({n.removeprefix("PFN_") for n in re.findall(r"\b(?:PFN_vk\w+|vk[A-Z]\w+|Vk[A-Z]\w+|StdVideo\w+|(?:VK|STD)_\w+)\b", source)})
    lines, missing = [], []
    for name in names:
        if name in commands:
            signature(name)
        elif name in types:
            want(name)
        elif name in values:
            v = value(name)
            if isinstance(v, str):
                lines.append(f"pub const {name}: &CStr = c{v};")
            else:
                wide = "u64" if "_2_" in name and "_BIT" in name or v > 0xFFFFFFFF else "u32" if "_BIT" in name or v > 0x7FFFFFFF or name.isupper() and re.search(r"VK_(MAX|QUEUE_FAMILY|REMAINING)", name) else "i32"
                lines.append(f"pub const {name}: {wide} = {v};")
        else:
            missing.append(name)
    if missing:
        print("not in Vulkan:", *missing, file=sys.stderr)
    head = '''//! What we use of Vulkan 1.3 and Vulkan Video. Written by `vk.py` from Khronos'
//! vk.xml and video.xml (Apache-2.0 OR MIT). Do not edit by hand.
#![allow(non_snake_case, non_upper_case_globals, non_camel_case_types, dead_code, clippy::all)]
#![cfg_attr(rustfmt, rustfmt_skip)]
use std::ffi::{CStr, c_char, c_void};

/// Everything is numbers and pointers, so zeros are a valid value.
macro_rules! zeroed {
    ($name:ident $(, sType: $kind:literal)?) => {
        impl Default for $name {
            fn default() -> Self {
                // SAFETY: see above.
                #[allow(unused_mut)]
                let mut new: Self = unsafe { std::mem::zeroed() };
                $(new.sType = $kind;)?
                new
            }
        }
    };
}

'''
    (HERE / "vk.rs").write_text(head + "\n".join(lines) + "\n\n" + "\n\n".join(order) + "\n")


main()
