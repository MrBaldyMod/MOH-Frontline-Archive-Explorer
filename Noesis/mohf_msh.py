# Medal of Honor: Frontline (Xbox) - MSH Mesh Loader
# Format reverse engineered by h3x3r & MrGravey on ReSHAX (Jan 2026)
# https://reshax.com/topic/18753-ps2-medal-of-honor-frontline/
#
# Usage: place in Noesis plugins folder, open .msh file in Noesis
# Tested with Noesis 4.474.
# Notes: UV's are flipped on export - use "Flip UV's" in export options
#        Textures are embedded per material as SHPX blocks (same decoder as mohf_xsh.py)
#
# Layout (verified against mohf_viewer_gl_v2.py load_msh_block / load_msh_textures):
#   Header  +0x00 u32 0x0B, +0x18 MeshTableOffset, +0x1C MeshCount
#   The material table fields at +0x08/+0x0C are NOT reliable: 1_1mustangP47.msh
#   has 0/0 there (its material sits at the +0x10 slot). Materials are therefore
#   taken from each mesh table entry instead.
#   MeshTable entry (32 B): +0x04 MaterialOffset, +0x08 MeshOffset
#   Mesh block: +0x0C VertexBufferOffset, +0x10 IndexBufferOffset,
#               +0x14 u16 VertexCount, +0x16 u16 IndexCount (triangle strip)
#   Vertex (28 B): XYZ float3, 8 B unknown, UV float2 at +20
#   Material: +0x20 pixel data pointer; SHPX header starts 0x80 before it.
#   Texture size comes from the SHPX header (+0x74/+0x76). Material +0x60/+0x64
#   is NOT width/height (holds 1 and 64/128); using it decoded a 1xN strip,
#   which showed up as "only the palette".

from inc_noesis import *
import noesis
import rapi
import struct


def registerNoesisTypes():
    handle = noesis.register("Medal of Honor Frontline - Mesh (Xbox)", ".msh")
    noesis.setHandlerTypeCheck(handle, noepyCheckType)
    noesis.setHandlerLoadModel(handle, noepyLoadModel)
    noesis.logPopup()
    return 1


def noepyCheckType(data):
    if len(data) < 0x20:
        return 0
    return 1 if struct.unpack_from('<I', data, 0)[0] == 0x0B else 0


def noepyLoadModel(data, mdlList):
    bs = NoeBitStream(data)
    baseName = rapi.getExtensionlessName(rapi.getLocalFileName(rapi.getInputName()))
    ctx = rapi.rpgCreateContext()

    texList = []
    matList = []
    matByOffset = {}  # material offset -> material name (meshes can share one)

    def materialFor(matOfs):
        if matOfs in matByOffset:
            return matByOffset[matOfs]
        matName = "{}_mat{}".format(baseName, len(matList))
        texName = ""
        if matOfs + 0x24 <= len(data):
            pixOfs = struct.unpack_from('<I', data, matOfs + 0x20)[0]
            shpx = pixOfs - 0x80
            if pixOfs > 0x80 and shpx + 8 <= len(data) and data[shpx:shpx + 4] == b'SHPX':
                size = struct.unpack_from('<I', data, shpx + 4)[0]
                if size > 0 and shpx + size <= len(data):
                    tex = shpxToTexture(data[shpx:shpx + size], "{}_tex{}".format(baseName, len(texList)))
                    if tex is not None:
                        texList.append(tex)
                        texName = tex.name
            else:
                print("MSH material @0x{:X}: no embedded SHPX (pixel ptr 0x{:X}, external texture?)".format(matOfs, pixOfs))
        matList.append(NoeMaterial(matName, texName))
        matByOffset[matOfs] = matName
        return matName

    bs.seek(0x18, NOESEEK_ABS)
    meshTableOffset = bs.readUInt()
    meshCount = bs.readUInt()

    for i in range(meshCount):
        bs.seek(meshTableOffset + i * 32 + 0x04, NOESEEK_ABS)
        matOfs = bs.readUInt()
        meshOfs = bs.readUInt()
        if meshOfs == 0:
            continue

        bs.seek(meshOfs + 0x0C, NOESEEK_ABS)
        vtxOfs = bs.readUInt()
        idxOfs = bs.readUInt()
        vtxCount = bs.readUShort()
        idxCount = bs.readUShort()
        if vtxCount == 0 or idxCount == 0:
            continue
        if vtxOfs + vtxCount * 28 > len(data) or idxOfs + idxCount * 2 > len(data):
            print("MSH mesh {}: buffers out of range, skipped".format(i))
            continue

        rapi.rpgClearBufferBinds()
        rapi.rpgSetName("{}_{:04d}".format(baseName, i))
        rapi.rpgSetMaterial(materialFor(matOfs) if matOfs else "")

        vtx = data[vtxOfs:vtxOfs + vtxCount * 28]
        rapi.rpgBindPositionBufferOfs(vtx, noesis.RPGEODATA_FLOAT, 28, 0)
        rapi.rpgBindUV1BufferOfs(vtx, noesis.RPGEODATA_FLOAT, 28, 20)
        idx = data[idxOfs:idxOfs + idxCount * 2]
        rapi.rpgCommitTriangles(idx, noesis.RPGEODATA_USHORT, idxCount, noesis.RPGEO_TRIANGLE_STRIP)

    mdl = rapi.rpgConstructModel()
    mdl.setModelMaterials(NoeModelMaterials(texList, matList))
    mdlList.append(mdl)
    return 1


# ---- SHPX helpers (copy of mohf_xsh.py, keep in sync) ---------------------------------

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
