#!/usr/bin/env python3
"""Makes consts.rs and tables.rs from the tables in the AV1 standard.

The source is the standard's own text, "AV1 Bitstream & Decoding Process
Specification" from AOMedia, as it is in
https://github.com/AOMediaCodec/av1-spec (files 03 to 10). Nothing else
has been read. Run like this, with the folder where the standard is:

    python3 -I src/video/av1/tables.py FOLDER src/video/av1
"""
import re
import sys
from pathlib import Path

spec, out = Path(sys.argv[1]), Path(sys.argv[2])
FILES = ["03.symbols.md", "06.bitstream.syntax.md", "07.bitstream.semantics.md",
         "08.decoding.process.md", "09.parsing.process.md", "10.additional.tables.md"]
text = {name: (spec / name).read_text() for name in FILES}

# Values that are a choice among several, and are stored in one byte.
ENUM = re.compile(
    r"^(DCT_DCT|ADST_DCT|DCT_ADST|ADST_ADST|FLIPADST_\w+|\w+_FLIPADST|IDTX|[VH]_DCT|[VH]_ADST|"
    r"IDENTITY|TRANSLATION|ROTZOOM|AFFINE|SIMPLE|OBMC|LOCALWARP|BLOCK_INVALID|TX_CLASS_\w+)$")
# Numbers used in calculations, and that can stand next to negative numbers.
SIGNED = re.compile(
    r"^(WARP\w+|LS_MV_MAX|REF_CAT_LEVEL|MV_BORDER|REFMVS_LIMIT|DIV_LUT_\w*BITS|GM_\w+|SUBPEL_\w+|"
    r"SCALE_SUBPEL_BITS|REF_SCALE_SHIFT|FILTER_BITS|SGRPROJ_\w+|EC_\w+|SUPERRES_(?!FILTER_(SHIFTS|TAPS))\w+|"
    r"MAX_FRAME_DISTANCE|INTRABC_DELAY_PIXELS|MAX_LOOP_FILTER|INTRA_FILTER_SCALE_BITS|ANGLE_STEP|"
    r"MAX_ANGLE_DELTA|MAX_OFFSET_\w+|DELTA_\w+_SMALL|NUM_BASE_LEVELS|COEFF_BASE_RANGE|WIENER_COEFFS)$")

consts = {}   # name -> (value, type)


def value(expression):
    expression = expression.replace("\\", "").strip()
    names = {name: v for name, (v, _) in consts.items()}
    return int(eval(expression, {"__builtins__": {}}, names))


for row in re.finditer(r"^\| `(\w+)`\s*\|([^|]+)\|", text["03.symbols.md"], re.M):
    name = row.group(1)
    kind = "u8" if ENUM.match(name) else "i32" if SIGNED.match(name) else "usize"
    consts[name] = (value(row.group(2)), kind)

# The enumerations are tables in the chapter on semantics: | number | NAME |
for name in FILES[1:5]:
    for row in re.finditer(r"^\|[ \t]*(-?\d+)[ \t]*\|[ \t]*([A-Z][A-Z0-9_]+)\.?[ \t]*(\|[^\n]*)?$", text[name], re.M):
        number, key, rest = int(row.group(1)), row.group(2), row.group(3) or ""
        if key.startswith(("SCALABILITY_", "CFL_SIGN")) and re.search(r"CFL_SIGN", rest):
            continue
        if key == "NONE" or key.startswith("SCALABILITY_"):
            continue
        kind = "i8" if key.endswith("_FRAME") and not key.startswith(("KEY", "INTER_", "INTRA_ONLY", "SWITCH")) else "u8"
        if key in consts and consts[key][0] != number:
            sys.exit(f"{key} har två värden")
        consts.setdefault(key, (number, kind))

# What the standard writes in running text or in tables of another shape.
for key, number, kind in [
    ("NONE", -1, "i8"), ("CFL_SIGN_ZERO", 0, "u8"), ("CFL_SIGN_NEG", 1, "u8"), ("CFL_SIGN_POS", 2, "u8"),
    ("RESTORE_NONE", 0, "u8"), ("RESTORE_WIENER", 1, "u8"), ("RESTORE_SGRPROJ", 2, "u8"),
    ("RESTORE_SWITCHABLE", 3, "u8"),
    ("TX_SET_DCTONLY", 0, "u8"), ("TX_SET_INTRA_1", 1, "u8"), ("TX_SET_INTRA_2", 2, "u8"),
    ("TX_SET_INTER_1", 1, "u8"), ("TX_SET_INTER_2", 2, "u8"), ("TX_SET_INTER_3", 3, "u8"),
    # The directions of the wedges have only names in the standard. The numbers are our own.
    ("WEDGE_HORIZONTAL", 0, "u8"), ("WEDGE_VERTICAL", 1, "u8"), ("WEDGE_OBLIQUE27", 2, "u8"),
    ("WEDGE_OBLIQUE63", 3, "u8"), ("WEDGE_OBLIQUE117", 4, "u8"), ("WEDGE_OBLIQUE153", 5, "u8"),
]:
    if key in consts and consts[key][0] != number:
        sys.exit(f"{key} har två värden")
    consts[key] = (number, kind)

tables = {}   # name -> (dimensions, values, file)


def flatten(body, where):
    # A comma is missing in one place in the standard, so the end of the line also ends a number.
    body = re.sub(r"//[^\n]*|/\*.*?\*/", "", body, flags=re.S)
    tokens = re.findall(r"[{}]|[^{},\s][^{},\n]*", body)
    depth, values, shape, counts = 0, [], [], []
    for token in tokens:
        if token == "{":
            depth += 1
            if len(counts) < depth:
                counts.append(0)
            counts[depth - 1] = 0
        elif token == "}":
            if len(shape) < depth:
                shape.extend([None] * (depth - len(shape)))
            if shape[depth - 1] is None:
                shape[depth - 1] = counts[depth - 1]
            elif shape[depth - 1] != counts[depth - 1]:
                sys.exit(f"{where}: ojämn tabell")
            depth -= 1
            if depth:
                counts[depth - 1] += 1
        else:
            values.append(value(token))
            counts[depth - 1] += 1
    return values, shape


START = re.compile(r"^[ \t]*([A-Z][A-Za-z0-9_]*)[ \t]*((?:\[[^\]\n]*\][ \t]*)+)=[ \t]*\{", re.M)
for name in FILES[1:]:
    source = text[name]
    for match in START.finditer(source):
        at, depth = match.end() - 1, 0
        end = at
        while True:
            depth += {"{": 1, "}": -1}.get(source[end], 0)
            end += 1
            if depth == 0:
                break
        key = match.group(1)
        dims = [value(d) for d in re.findall(r"\[([^\]]*)\]", match.group(2))]
        values, shape = flatten(source[at:end], key)
        if shape != dims:
            sys.exit(f"{key}: {dims} is stated, {shape} exists")
        if key in tables and tables[key][:2] != (dims, values):
            sys.exit(f"{key} exists twice")
        tables[key] = (dims, values, name)


def kind_of(values):
    low, high = min(values), max(values)
    for kind, a, b in [("u8", 0, 255), ("i8", -128, 127), ("u16", 0, 65535), ("i16", -32768, 32767)]:
        if a <= low and high <= b:
            return kind
    return "i32"


head = ("//! Generated by tables.py from the AV1 standard (AOMedia, AV1 Bitstream & Decoding\n"
        "//! Process Specification). Do not edit by hand.\n")

lines = [head, "#![allow(dead_code)]\n"]
for key, (number, kind) in consts.items():
    lines.append(f"pub const {key.upper()}: {kind} = {number};")
(out / "consts.rs").write_text("\n".join(lines) + "\n")

lines = [head, "#![allow(dead_code)]\n#![allow(clippy::all)]\n"]
for key, (dims, values, name) in tables.items():
    kind = kind_of(values)
    shape = kind
    for d in reversed(dims):
        shape = f"[{shape}; {d}]"

    def write(level, at):
        if level == len(dims):
            return str(values[at]), at + 1
        parts = []
        for _ in range(dims[level]):
            part, at = write(level + 1, at)
            parts.append(part)
        if level == len(dims) - 1:
            rows = [", ".join(parts[i:i + 16]) for i in range(0, len(parts), 16)]
            if len(rows) == 1:
                return f"[{rows[0]}]", at
            return "[\n    " + ",\n    ".join(rows) + ",\n]", at
        return "[\n" + ",\n".join(parts) + ",\n]", at

    body, _ = write(0, 0)
    lines.append(f"/// {key}, from {name}.")
    lines.append(f"pub static {key.upper()}: {shape} = {body};\n")
(out / "tables.rs").write_text("\n".join(lines))
print(len(consts), "numbers and", len(tables), "tables")
