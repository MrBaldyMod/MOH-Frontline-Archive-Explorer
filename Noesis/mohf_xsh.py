# Medal of Honor: Frontline (Xbox) - XSH Texture Loader
# Format reverse engineered by h3x3r on ReSHAX (Jan 2026)
# https://reshax.com/topic/18753-ps2-medal-of-honor-frontline/
#
# Usage: place in Noesis plugins folder, open .xsh file in Noesis
# Tested with Noesis 4.474.
#
# SHPX header (verified against mohf_viewer_gl_v2.py decode_shpx):
#   +0x00 "SHPX", +0x04 u32 block size, +0x0C name
#   +0x70 u8 pixel format, +0x74 u16 width, +0x76 u16 height, pixel data from +0x80
#
# Supported pixel formats:
#   96  = DXT1, linear blocks (verified: gold_metal-logo.xsh)
#   97  = DXT3, linear blocks (untested)
#   123 = PAL8, Morton order, palette in 0x2A attachment (verified: crate.msh, 9mm.msh)
#   125 = BGRA8888, always Morton order (verified: Bullethole.xsh).
#         The u32 at +0x7C is NOT a Morton flag: Bullethole.xsh has 0 there and is swizzled.
#
# Note: Noesis' Python has no noesis.log(); use print() (shown in the log popup).
# Keep the SHPX helpers in sync with the copy in mohf_msh.py.

from inc_noesis import *
import noesis
import rapi
import struct


def registerNoesisTypes():
    handle = noesis.register("Medal of Honor Frontline - Xbox Texture", ".xsh")
    noesis.setHandlerTypeCheck(handle, noepyCheckType)
    noesis.setHandlerLoadRGBA(handle, noepyLoadRGBA)
    noesis.logPopup()
    return 1


def noepyCheckType(data):
    return 1 if len(data) >= 0x80 and data[:4] == b'SHPX' else 0


def noepyLoadRGBA(data, texList):
    baseName = rapi.getExtensionlessName(rapi.getLocalFileName(rapi.getInputName()))
    tex = shpxToTexture(data, baseName)
    if tex is None:
        return 0
    texList.append(tex)
    return 1


# ---- SHPX helpers (shared with mohf_msh.py) ---------------------------------

def _mortonIndices(w, h):
    """Linear index for every swizzled index t (bits alternate x/y), same
    ordering as reversebox swizzle_morton / the viewer's _morton_indices.
    Each bit of t adds a fixed amount to the linear index, so the mapping is
    built from 8-bit lookup tables instead of a per-pixel bit loop."""
    contrib = []
    iw, ih, n1, n2 = w, h, 1, 1
    while iw > 1 or ih > 1:
        if iw > 1:
            contrib.append(n2); n2 *= 2; iw >>= 1
        if ih > 1:
            contrib.append(n1 * w); n1 *= 2; ih >>= 1
    tables = []
    for c in range(0, max(len(contrib), 1), 8):
        bits = contrib[c:c + 8]
        tbl = [0] * 256
        for v in range(256):
            s = 0
            for b in range(len(bits)):
                if v & (1 << b):
                    s += bits[b]
            tbl[v] = s
        tables.append(tbl)
    out = []
    for t in range(w * h):
        s = 0
        for k in range(len(tables)):
            s += tables[k][(t >> (8 * k)) & 255]
        out.append(s)
    return out


def unswizzleMorton(data, w, h, bytesPerPixel):
    n = w * h
    src = bytes(data[:n * bytesPerPixel]).ljust(n * bytesPerPixel, b'\0')
    out = bytearray(n * bytesPerPixel)
    idx = _mortonIndices(w, h)
    b = bytesPerPixel
    if b == 1:
        for t in range(n):
            out[idx[t]] = src[t]
    else:
        for t in range(n):
            d = idx[t] * b
            out[d:d + b] = src[t * b:t * b + b]
    return bytes(out)


def shpxPalette(blob, p):
    """Palette attachment (record id 0x2A) after the PAL8 pixel data.
    Verified on crate.msh / 9mm.msh: zero padding to a 16-byte boundary, then a
    16-byte header (+0 u8 id 0x2A, +1 u24 next, +4 u16 width = entries,
    +6 u16 height = 1, +8 u32 entries), BGRA8888 entries from +0x10."""
    p = (p + 15) & ~15
    while p + 16 <= len(blob) and not any(blob[p:p + 16]):
        p += 16
    if p + 16 > len(blob) or blob[p] != 0x2A:
        return None
    w, h = struct.unpack_from('<HH', blob, p + 4)
    nColors = w * max(1, h)
    if nColors == 0 or nColors > 256 or p + 16 + nColors * 4 > len(blob):
        return None
    pal = bytes(blob[p + 16:p + 16 + nColors * 4])
    return pal.ljust(256 * 4, b'\0')  # out-of-range indices -> transparent black


def shpxToTexture(blob, name):
    """Decode one SHPX block (bytes starting at 'SHPX') into a NoeTexture, or None."""
    if len(blob) < 0x80 or blob[:4] != b'SHPX':
        print("SHPX {}: no SHPX header".format(name))
        return None
    fmt = blob[0x70]
    w, h = struct.unpack_from('<HH', blob, 0x74)
    po = 0x80
    n = w * h
    print("SHPX {}: fmt={} size={}x{}".format(name, fmt, w, h))
    if w == 0 or h == 0:
        return None

    if fmt in (96, 97):
        size = max(1, (w + 3) // 4) * max(1, (h + 3) // 4) * (8 if fmt == 96 else 16)
        if po + size > len(blob):
            print("SHPX {}: DXT data truncated".format(name))
            return None
        dxt = noesis.NOESISTEX_DXT1 if fmt == 96 else noesis.NOESISTEX_DXT3
        rgba = rapi.imageDecodeDXT(bytes(blob[po:po + size]), w, h, dxt)

    elif fmt == 125:
        if po + n * 4 > len(blob):
            print("SHPX {}: BGRA data truncated".format(name))
            return None
        raw = unswizzleMorton(blob[po:po + n * 4], w, h, 4)
        rgba = rapi.imageDecodeRaw(raw, w, h, "b8g8r8a8")

    elif fmt == 123:
        if po + n > len(blob):
            print("SHPX {}: PAL8 data truncated".format(name))
            return None
        # +0x7F high nibble = extra mip levels (EA FSH entry byte 15); they sit
        # between the base image and the palette (verified: 1_1_Uboat_bobbing.msh)
        mips = blob[0x7F] >> 4
        palAt = po + n + sum(max(1, w >> i) * max(1, h >> i) for i in range(1, mips + 1))
        pal = shpxPalette(blob, palAt)
        if pal is None:
            print("SHPX {}: palette (0x2A attachment) not found".format(name))
            return None
        idx = unswizzleMorton(blob[po:po + n], w, h, 1)
        rgba = rapi.imageDecodeRawPal(idx, pal, w, h, 8, "b8g8r8a8")

    else:
        print("SHPX {}: unsupported pixel format {}".format(name, fmt))
        return None

    return NoeTexture(name, w, h, rgba, noesis.NOESISTEX_RGBA32)
