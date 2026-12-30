"""Reference for tests/skrift: HarfBuzz, FriBidi and FreeType through ctypes.

Used only in tests. Reads lines from standard in and answers with one line each.
"""
import ctypes as C
import gettext
import glob
import random
import sys


def library(name):
    try:
        return C.CDLL(name)
    except OSError:
        sys.exit(77)  # Missing: the test is skipped.


def shape():
    hb = library("libharfbuzz.so.0")

    class Info(C.Structure):
        _fields_ = [("glyph", C.c_uint32), ("mask", C.c_uint32), ("cluster", C.c_uint32), ("a", C.c_uint32), ("b", C.c_uint32)]

    class Position(C.Structure):
        _fields_ = [("advance", C.c_int32), ("down", C.c_int32), ("x", C.c_int32), ("y", C.c_int32), ("a", C.c_uint32)]

    pointers = "hb_blob_create_from_file hb_face_create hb_font_create hb_buffer_create hb_language_from_string"
    for name in pointers.split():
        getattr(hb, name).restype = C.c_void_p
    hb.hb_buffer_get_glyph_infos.restype = C.POINTER(Info)
    hb.hb_buffer_get_glyph_positions.restype = C.POINTER(Position)
    fonts = {}
    for line in sys.stdin:
        path, index, rtl, language, text = line.rstrip("\n").split("\t")
        if (path, index) not in fonts:
            blob = hb.hb_blob_create_from_file(path.encode())
            face = hb.hb_face_create(C.c_void_p(blob), C.c_uint(int(index)))
            fonts[path, index] = hb.hb_font_create(C.c_void_p(face))
        buffer = C.c_void_p(hb.hb_buffer_create())
        codes = [int(c, 16) for c in text.split()]
        hb.hb_buffer_add_utf32(buffer, (C.c_uint32 * len(codes))(*codes), len(codes), 0, len(codes))
        hb.hb_buffer_set_direction(buffer, 5 if rtl == "1" else 4)
        hb.hb_buffer_set_flags(buffer, 8 | 16)  # No invisible characters, no dotted circles.
        # The language must not come from the computer's setting.
        hb.hb_buffer_set_language(buffer, C.c_void_p(hb.hb_language_from_string((language or "und").encode(), -1)))
        hb.hb_buffer_guess_segment_properties(buffer)
        hb.hb_shape(C.c_void_p(fonts[path, index]), buffer, None, 0)
        count = C.c_uint()
        infos = hb.hb_buffer_get_glyph_infos(buffer, C.byref(count))
        places = hb.hb_buffer_get_glyph_positions(buffer, None)
        print(" ".join(f"{infos[n].glyph},{places[n].advance},{places[n].x},{places[n].y}" for n in range(count.value)))
        hb.hb_buffer_destroy(buffer)


def bidi():
    fribidi = library("libfribidi.so.0")
    for line in sys.stdin:
        codes = [int(c, 16) for c in line.split()]
        size = len(codes)
        text = (C.c_uint32 * size)(*codes)
        types, brackets, levels = (C.c_uint32 * size)(), (C.c_uint32 * size)(), (C.c_int8 * size)()
        fribidi.fribidi_get_bidi_types(text, size, types)
        fribidi.fribidi_get_bracket_types(text, size, types, brackets)
        way = C.c_uint32(0x40)
        fribidi.fribidi_get_par_embedding_levels_ex(types, brackets, size, C.byref(way), levels)
        fribidi.fribidi_reorder_line(0, types, size, 0, way, levels, None, None)
        print(way.value & 1, " ".join(map(str, levels)))


def glyph():
    ft = library("libfreetype.so.6")
    handle = C.c_void_p()
    ft.FT_Init_FreeType(C.byref(handle))
    faces = {}
    for line in sys.stdin:
        path, index, size, number = line.rstrip("\n").split("\t")
        if (path, index) not in faces:
            face = C.c_void_p()
            ft.FT_New_Face(handle, path.encode(), C.c_long(int(index)), C.byref(face))
            faces[path, index] = face
        face = faces[path, index]
        ft.FT_Set_Pixel_Sizes(face, int(size), int(size))
        ft.FT_Load_Glyph(face, int(number), C.c_int32(2 | 4))  # Without hinting.
        slot = C.cast(face.value + 152, C.POINTER(C.c_void_p))[0]
        rows, width = C.cast(slot + 152, C.POINTER(C.c_uint32))[0:2]
        pitch = C.cast(slot + 160, C.POINTER(C.c_int32))[0]
        data = C.cast(slot + 168, C.POINTER(C.c_void_p))[0]
        left, top = C.cast(slot + 192, C.POINTER(C.c_int32))[0:2]
        cover = b"".join(C.string_at(data + pitch * y, width) for y in range(rows))
        print(left, -top, width, cover.hex())


def words():
    """Real texts: the translations of the programs on the computer."""
    for line in sys.stdin:
        language, most = line.split()
        found = set()
        for path in sorted(glob.glob(f"/usr/share/locale/{language}/LC_MESSAGES/*.mo")):
            try:
                with open(path, "rb") as file:
                    found.update(gettext.GNUTranslations(file)._catalog.values())
            except (OSError, UnicodeDecodeError, ValueError):
                continue
        lines = sorted({l.strip() for t in found if isinstance(t, str) for l in t.split("\n") if 2 < len(l.strip()) < 120})
        random.Random(1).shuffle(lines)
        print("\t".join(l.replace("\t", " ") for l in lines[: int(most)]))


{"shape": shape, "bidi": bidi, "glyph": glyph, "words": words}[sys.argv[1]]()
