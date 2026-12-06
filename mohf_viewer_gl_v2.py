#!/usr/bin/env python3
"""
MOHF Viewer - OpenGL via GLFW
Dependencies: py -3.13 -m pip install -r requirements.txt
  (Python 3.13; reversebox is only used for the Morton self-check)

Controls:
  LMB drag = rotate    RMB drag = pan    Scroll = zoom
  R = reset   T = top   F = front   I = iso
  G = load CPT geometry   A = load ART.cpt textures   M = load MSH/MPK
  X = load XSH texture (shown on a quad)
  Tab/Shift+Tab = select texture (tinted yellow)
  B/Shift+B = cycle its render mode (auto, opaque, cutout, blend, blend+test, additive)
  Backspace = all textures back to the best guess
  H = hide/show the info overlay (file info + hotkeys, top left)
  ESC = quit
"""
import struct, os, sys, math, ctypes, datetime as _dt
import numpy as np

class _Log:
    def __init__(self):
        lp = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mohf_viewer.log")
        self.f = open(lp, "a", encoding="utf-8")
        # Under pythonw.exe sys.__stdout__ is None -> write to the log file only
        self.s = sys.__stdout__
        self.cap = None   # list while a load runs: its output becomes the overlay info
        self.f.write(f"\n=== " + _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S") + " ===\n")
    def write(self, s):
        if self.s is not None: self.s.write(s); self.s.flush()
        self.f.write(s); self.f.flush()
        if self.cap is not None: self.cap.append(s)
    def flush(self): pass
sys.stdout = sys.stderr = _Log()

try:
    import glfw
    from OpenGL.GL import *
    from OpenGL.GLU import *
    from PIL import Image, ImageDraw, ImageFont
except ImportError as e:
    print(f"Missing: {e}")
    print("py -3.13 -m pip install -r requirements.txt")
    if sys.stdin is not None: input("Press Enter...")
    sys.exit(1)

# EA-GM optional — put src/ (EA Graphics Manager) next to the viewer
try:
    from src.EA_Image.ea_image_main import EAImage as _; del _
    print("EA-GM available (all PAL8 textures active)")
except ImportError:
    print("NOTE: src/EA_Image not found — PAL8 palettes are read natively (no EA-GM fallback)")

# ── Binary helpers ─────────────────────────────────────────────────────────────
def u32(d, o): return struct.unpack_from('<I', d, o)[0] if o+4 <= len(d) else 0
def u16(d, o): return struct.unpack_from('<H', d, o)[0] if o+2 <= len(d) else 0
def f32(d, o): return struct.unpack_from('<f', d, o)[0] if o+4 <= len(d) else 0.0

def read_file(path):
    with open(path, 'rb') as f: return f.read()

# ── Morton-Unswizzle ───────────────────────────────────────────────────────────
# Port of reversebox.image.swizzling.swizzle_morton (ReverseBox 0.85.0, GPL-3.0,
# Bartlomiej Duda): same signature, block and bpp rules, and byte-identical output,
# but vectorized with numpy. ReverseBox walks every pixel in a Python loop,
# about 20-25x slower (~0.55 s vs ~0.02 s for 512x512). If reversebox is
# installed, a self-check at startup compares both implementations.
_MORTON_CACHE = {}

def _morton_indices(w, h):
    """Linear block index for every swizzled index t (bits alternate x/y).
    Vectorized form of reversebox calculate_morton_index()."""
    key = (w, h)
    idx = _MORTON_CACHE.get(key)
    if idx is None:
        t = np.arange(w * h, dtype=np.int64)
        x = np.zeros_like(t); y = np.zeros_like(t)
        n1 = n2 = 1; iw = w; ih = h
        while iw > 1 or ih > 1:
            if iw > 1: x += n2*(t&1); t >>= 1; n2 *= 2; iw >>= 1
            if ih > 1: y += n1*(t&1); t >>= 1; n1 *= 2; ih >>= 1
        idx = y*w + x
        if len(_MORTON_CACHE) > 64: _MORTON_CACHE.clear()
        _MORTON_CACHE[key] = idx
    return idx

def _morton_block_size(bpp, bw, bh):
    """Bytes per block, as in reversebox _convert_morton / convert_bpp_to_bytes_per_pixel."""
    if bpp in (1, 2, 4):
        size = (bw * bh * bpp) // 8
        if size == 0:
            raise ValueError(f"Morton: block {bw}x{bh} at {bpp} bpp is smaller than one byte")
        return size
    if bpp <= 0 or bpp > 32: raise ValueError(f"Morton: unsupported bpp {bpp}")
    return (1 if bpp <= 8 else 2 if bpp <= 16 else 3 if bpp <= 24 else 4) * bw * bh

def _convert_morton(data, w, h, bpp, bw, bh, swizzle):
    bds = _morton_block_size(bpp, bw, bh)
    w //= bw; h //= bh; n = w * h
    src = np.frombuffer(bytes(data), dtype=np.uint8)
    if len(src) < n*bds:  # short data: pad with zeros
        src = np.concatenate([src, np.zeros(n*bds - len(src), np.uint8)])
    out = np.zeros(max(len(data), n*bds), dtype=np.uint8)
    blocks_in = src[:n*bds].reshape(n, bds)
    blocks_out = out[:n*bds].reshape(n, bds)
    idx = _morton_indices(w, h)
    if swizzle: blocks_out[:] = blocks_in[idx]  # gather: linear -> Morton
    else:       blocks_out[idx] = blocks_in     # scatter: Morton -> linear
    return out[:len(data)].tobytes()

def unswizzle_morton(data, w, h, bpp, block_width=1, block_height=1):
    return _convert_morton(data, w, h, bpp, block_width, block_height, False)

def swizzle_morton(data, w, h, bpp, block_width=1, block_height=1):
    return _convert_morton(data, w, h, bpp, block_width, block_height, True)

def _morton_selfcheck():
    """Compare against reversebox (if installed) on small random textures."""
    try:
        from reversebox.image.swizzling import swizzle_morton as _rb
    except ImportError:
        print("Morton: numpy decoder (reversebox not installed)")
        return
    rng = np.random.default_rng(0)
    for w, h, bpp, bw, bh in ((64,64,32,1,1), (64,32,8,1,1), (32,128,32,1,1), (64,64,4,4,4)):
        n = (w*h*bpp)//8
        d = rng.integers(0, 256, n, dtype=np.uint8).tobytes()
        for ours, theirs in ((unswizzle_morton, _rb.unswizzle_morton),
                             (swizzle_morton, _rb.swizzle_morton)):
            if ours(d, w, h, bpp, bw, bh) != bytes(theirs(d, w, h, bpp, bw, bh)):
                print(f"WARNING: Morton cross-check with reversebox failed "
                      f"({ours.__name__} {w}x{h} bpp={bpp} block={bw}x{bh})")
                return
    print("Morton: numpy decoder, cross-check with reversebox OK")

_morton_selfcheck()

# ── SHPX decoder (EA-GM to locate palettes, inline Morton unswizzle) ─────────
try:
    import tempfile as _tempfile
    from src.EA_Image.ea_image_main import EAImage as _EAImage
    _EAGM_AVAILABLE = True
except ImportError:
    _EAGM_AVAILABLE = False

def decode_shpx(blob):
    """Decode a SHPX blob → (w, h, rgba_array) or None."""
    if len(blob) < 0x80: return None
    fmt = blob[0x70]
    w = u16(blob, 0x74); h = u16(blob, 0x76)
    if w == 0 or h == 0: return None
    po = 0x80; n = w * h

    if fmt in (96, 97):  # DXT1 / DXT3: NV2A stores S3TC blocks linearly (no Morton)
        bsz = 8 if fmt == 96 else 16
        size = max(1, (w+3)//4) * max(1, (h+3)//4) * bsz
        if po + size > len(blob): return None
        img = Image.frombytes('RGBA', (w, h), bytes(blob[po:po+size]), 'bcn', 1 if fmt == 96 else 2)
        return w, h, np.array(img, dtype=np.uint8)

    if fmt == 125:  # BGRA8888 Morton
        if po + n*4 > len(blob): return None
        raw = unswizzle_morton(blob[po:po+n*4], w, h, 32)
        pix = np.frombuffer(raw, dtype=np.uint8).reshape(n, 4)
        arr = np.zeros((h, w, 4), dtype=np.uint8)
        arr[np.arange(n)//w, np.arange(n)%w] = pix[:, [2,1,0,3]]
        # Alpha is kept as stored (Bullethole.xsh: 0..147); the draw pass picks
        # opaque/cutout/blend from the alpha content (see classify_alpha)
        return w, h, arr

    elif fmt == 123:  # PAL8 Morton — palette read natively, EA-GM as fallback
        if po + n > len(blob): return None
        # +0x7F high nibble = number of extra mip levels (EA FSH entry header byte 15).
        # They follow the base image, the palette comes after them. Verified on
        # 1_1_Uboat_bobbing.msh (128x128 with 4 mips, 64x64 with 3); 0 elsewhere so far.
        mips = blob[0x7F] >> 4
        pal_at = po + n + sum(max(1, w >> i) * max(1, h >> i) for i in range(1, mips + 1))
        pal_raw = _shpx_palette(blob, pal_at)
        if pal_raw is not None:
            return w, h, _pal8_to_rgba(blob[po:po+n], w, h, pal_raw)
        if not _EAGM_AVAILABLE: return None
        with _tempfile.NamedTemporaryFile(suffix='.shpx', delete=False) as tf:
            tf.write(blob); tf_path = tf.name
        try:
            ea = _EAImage()
            with open(tf_path,'rb') as f:
                status,_ = ea.check_file_signature_and_size(f)
                if status != 'OK': return None
                f.seek(0)
                ea.parse_header(f, tf_path, os.path.basename(tf_path))
                f.seek(16)
                ea.parse_directory(f)
                ea.parse_bin_attachments(f)
        finally:
            os.unlink(tf_path)

        for e in ea.dir_entry_list:
            pal_raw = None
            n_colors = 0
            for att in e.bin_attachments_list:
                if att.h_record_id == 42 and att.raw_data:
                    pal_raw = att.raw_data
                    n_colors = len(pal_raw) // 4
                    break
            if pal_raw is None or n_colors == 0: return None
            return w, h, _pal8_to_rgba(blob[po:po+n], w, h, pal_raw)

    return None

def _shpx_palette(blob, p):
    """Find the palette attachment (record id 0x2A) after the pixel data.
    Verified on crate.msh / 9mm.msh: zero padding to a 16-byte boundary, then a
    16-byte header (+0 u8 id 0x2A, +1 u24 next, +4 u16 width = entries,
    +6 u16 height = 1, +8 u32 entries), BGRA8888 entries from +0x10."""
    p = (p + 15) & ~15
    while p + 16 <= len(blob) and blob[p] == 0 and not any(blob[p:p+16]): p += 16
    if p + 16 > len(blob) or blob[p] != 0x2A: return None
    n_colors = u16(blob, p+4) * max(1, u16(blob, p+6))
    if n_colors == 0 or n_colors > 256 or p + 16 + n_colors*4 > len(blob): return None
    return bytes(blob[p+16:p+16+n_colors*4])

def _pal8_to_rgba(idx_data, w, h, pal_raw):
    n_colors = len(pal_raw) // 4
    raw = unswizzle_morton(idx_data, w, h, 8)
    pix = np.frombuffer(raw, dtype=np.uint8)[:w*h]
    pal = np.frombuffer(pal_raw, dtype=np.uint8)[:n_colors*4].reshape(n_colors, 4)
    # RGB=0 → alpha-only mask → no swap; otherwise BGRA→RGBA
    order = [0,1,2,3] if int(pal[:,:3].max()) == 0 else [2,1,0,3]
    return pal[np.clip(pix, 0, n_colors-1).reshape(h, w)][:,:,order].copy().astype(np.uint8)

def classify_alpha(arr):
    """Render mode from the texture's own alpha channel. No blend flag was
    found in SHPX (bytes 0x08-0x6F identical in every block).
    Used for ART/XSH textures; MSH materials use msh_render_mode instead.
      'opaque' all alpha 255         -> no blend, no alpha test
      'cutout' alpha only 0 or 255   -> alpha test, depth write
      'blend'  graded alpha          -> alpha blend, no test, no depth write"""
    a = arr[:,:,3]
    if a.min() == 255: return 'opaque'
    if np.all((a == 0) | (a == 255)): return 'cutout'
    return 'blend'

# ── NV2A Tristrip-Decoder ──────────────────────────────────────────────────────
def decode_nv2a(idx, vc):
    tris=[]; s=[]
    for v in idx:
        if v >= vc: s=[]; continue
        if s and v == s[-1]:
            for j in range(len(s)-2):
                a,b,c=s[j],s[j+1],s[j+2]
                if a!=b and b!=c and a!=c:
                    tris.append((a,b,c) if j%2==0 else (a,c,b))
            s=[v]
        else: s.append(v)
    for j in range(len(s)-2):
        a,b,c=s[j],s[j+1],s[j+2]
        if a!=b and b!=c and a!=c:
            tris.append((a,b,c) if j%2==0 else (a,c,b))
    return tris

# ── ART.cpt texture loader ─────────────────────────────────────────────────────
def load_art_textures(art_path):
    d = read_file(art_path)
    textures = {}
    p = 0; idx = 0
    while True:
        np_ = d.find(b'SHPX', p)
        if np_ < 0: break
        sz = u32(d, np_+4)
        if sz >= 16 and np_+sz <= len(d):
            r = decode_shpx(d[np_:np_+sz])
            if r: textures[idx] = r
        p = np_+4; idx += 1
    print(f"  ART.cpt: {idx} SHPX, {len(textures)} decoded")
    return textures

# ── Desc→ART-SHPX Mapping ─────────────────────────────────────────────────────
def build_mapping(cpt_paths, art_path):
    dart = read_file(art_path)
    art_nodes_off = u32(dart, 0x0c)
    shpx_offs_art = []
    p = 0
    while True:
        np_ = dart.find(b'SHPX', p)
        if np_ < 0: break
        shpx_offs_art.append(np_); p = np_+4

    def get_si(art_idx):
        if art_idx == 0: return -1
        sp = u32(dart, art_nodes_off + art_idx*128 + 0x70)
        return shpx_offs_art.index(sp) if sp in shpx_offs_art else -1

    mapping = {}
    for ci, cpt_path in enumerate(sorted(cpt_paths)):
        if not os.path.exists(cpt_path): continue
        dc = read_file(cpt_path)
        shpx_base = dc.find(b'SHPX'); shpx_base = shpx_base if shpx_base>0 else len(dc)
        ldata_off=u32(dc,0x1c); ldata_cnt=u32(dc,0x20)
        vtx0=u32(dc,0x4c); ib0=u32(dc,0x50); vc0=(ib0-vtx0)//28
        ic0=0; p=ib0
        while p+2<=shpx_base:
            if u16(dc,p)>=vc0: break
            ic0+=1; p+=2
        sm0_end=ib0+ic0*2; sm1_table=u32(dc,sm0_end+4)
        found=-1
        for sc in range(sm1_table,shpx_base-16,4):
            if u32(dc,sc)!=0: continue
            vp=u32(dc,sc+4)
            if vp!=sc+16: continue
            ip2=u32(dc,sc+8); vc2=u16(dc,sc+12); ic2=u16(dc,sc+14)
            if not(vp<ip2<shpx_base) or vc2==0 or vc2>10000 or ic2==0: continue
            if math.isfinite(f32(dc,vp)) and -500<f32(dc,vp)<500: found=sc; break
        if found<0: continue
        descs=[]
        pos=found
        while pos+16<=shpx_base:
            if u32(dc,pos)!=0: break
            vp=u32(dc,pos+4); ip2=u32(dc,pos+8); vc2=u16(dc,pos+12); ic2=u16(dc,pos+14)
            if vp!=pos+16 or not(vp<ip2<shpx_base) or vc2==0 or vc2>10000 or ic2==0: break
            if not(math.isfinite(f32(dc,vp)) and -500<f32(dc,vp)<500): break
            descs.append(pos); pos=((ip2+ic2*2+15)&~15)+8
        dhi={pos:di for di,pos in enumerate(descs)}
        entries=[]
        for i in range(ldata_cnt):
            base=ldata_off+i*20; v0=u32(dc,base); v2=u32(dc,base+8); v3=u32(dc,base+12)
            if v0==0: continue
            hdr=v3+8
            if hdr not in dhi: continue
            entries.append((dhi[hdr], get_si(u32(dc,v2+0x7c))))
        entries.sort()
        last=-1
        for di,si in entries:
            if si>=0: last=si
            if last>=0: mapping[(ci,di)]=last
        # Fill gaps
        last=-1
        for di in range(len(descs)):
            v=mapping.get((ci,di),-1)
            if v>=0: last=v
            elif last>=0: mapping[(ci,di)]=last
        print(f"  c{ci}: {len(descs)}descs {sum(1 for k in mapping if k[0]==ci)} mapped")
    return mapping

# ── Load CPT geometry + UVs ────────────────────────────────────────────────────
def load_geometry(cpt_paths, mapping):
    all_verts=[]; all_uvs=[]; all_tris=[]; all_tt=[]; voff=0
    nfiles=0
    for ci, path in enumerate(sorted(cpt_paths)):
        if not os.path.exists(path): continue
        t_start=len(all_tris)
        d=read_file(path)
        shpx_base=d.find(b'SHPX'); shpx_base=shpx_base if shpx_base>0 else len(d)
        vtx0=u32(d,0x4c); ib0=u32(d,0x50); vc0=(ib0-vtx0)//28
        ic0=0; p=ib0
        while p+2<=shpx_base:
            if u16(d,p)>=vc0: break
            ic0+=1; p+=2
        sm0_end=ib0+ic0*2; sm1_table=u32(d,sm0_end+4)
        found=-1
        for sc in range(sm1_table,shpx_base-16,4):
            if u32(d,sc)!=0: continue
            vp=u32(d,sc+4)
            if vp!=sc+16: continue
            ip2=u32(d,sc+8); vc2=u16(d,sc+12); ic2=u16(d,sc+14)
            if not(vp<ip2<shpx_base) or vc2==0 or vc2>10000 or ic2==0: continue
            if math.isfinite(f32(d,vp)) and -500<f32(d,vp)<500: found=sc; break
        if found<0: continue
        S=28; pos=found; di=0; nv=0
        while pos+16<=shpx_base:
            if u32(d,pos)!=0: break
            vp=u32(d,pos+4); ip2=u32(d,pos+8); vc2=u16(d,pos+12); ic2=u16(d,pos+14)
            if vp!=pos+16 or not(vp<ip2<shpx_base) or vc2==0 or vc2>10000 or ic2==0: break
            if not(math.isfinite(f32(d,vp)) and -500<f32(d,vp)<500): break
            ti=mapping.get((ci,di),-1)
            for i in range(vc2):
                b=vp+i*S
                all_verts.append([f32(d,b),f32(d,b+4),f32(d,b+8)])
                all_uvs.append([1.0 - f32(d,b+20), f32(d,b+24)])
            for a,b,c in decode_nv2a([u16(d,ip2+j*2) for j in range(ic2)],vc2):
                if a<vc2 and b<vc2 and c<vc2:
                    all_tris.append([a+voff,b+voff,c+voff]); all_tt.append(ti)
            voff+=vc2; nv+=vc2; di+=1; pos=((ip2+ic2*2+15)&~15)+8
        print(f"  {os.path.basename(path)}: {nv}v {len(all_tris)-t_start}t {di}descs"); nfiles+=1
    if not all_verts: return None,None,None,None,None
    V=np.array(all_verts,dtype=np.float32); UV=np.array(all_uvs,dtype=np.float32)
    T=np.array(all_tris,dtype=np.int32); TT=np.array(all_tt,dtype=np.int32)
    vn=np.zeros_like(V)
    if len(T):
        e1=V[T[:,1]]-V[T[:,0]]; e2=V[T[:,2]]-V[T[:,0]]
        fn=np.cross(e1,e2); l=np.linalg.norm(fn,axis=1,keepdims=True); l[l==0]=1; fn/=l
        np.add.at(vn,T[:,0],fn); np.add.at(vn,T[:,1],fn); np.add.at(vn,T[:,2],fn)
        l2=np.linalg.norm(vn,axis=1,keepdims=True); l2[l2==0]=1; vn/=l2
    if nfiles>1: print(f"  Total: {len(V)}v {len(T)}t")
    return V,UV,T,TT,vn.astype(np.float32)

# ── File dialogs ───────────────────────────────────────────────────────────────
# ── MSH/MPK Loader ────────────────────────────────────────────────────────────
def load_msh_block(d, base=0):
    """
    MSH/MPK implementation matching the .bt templates.
    VtxPtr/IdxPtr are relative to the block start (base).
    """
    if u32(d,base) != 0x0B: return None
    mesh_table_off = u32(d, base+0x18)
    mesh_cnt       = u32(d, base+0x1c)

    all_verts=[]; all_uvs=[]; all_cols=[]; all_tris=[]; all_tt=[]; mat_hashes=[]; voff=0

    for mi in range(mesh_cnt):
        mt     = base + mesh_table_off + mi*32
        mb_rel = u32(d, mt+8)
        mat_rel= u32(d, mt+4)
        if mb_rel == 0: continue
        mb_abs = base + mb_rel

        vtx_ptr = base + u32(d, mb_abs+12)
        idx_ptr = base + u32(d, mb_abs+16)
        vc      = u16(d, mb_abs+20)
        ic      = u16(d, mb_abs+22)

        if vc==0 or ic==0: continue
        if vtx_ptr+vc*28>len(d) or idx_ptr+ic*2>len(d): continue

        for vi in range(vc):
            b = vtx_ptr + vi*28
            x,y,z = f32(d,b), f32(d,b+4), f32(d,b+8)
            if not(abs(x)<1e6 and abs(y)<1e6 and abs(z)<1e6): x=y=z=0.0
            all_verts.append([x, y, z])
            all_uvs.append([f32(d,b+20), 1.0 - f32(d,b+24)])
            # +16 vertex color, read as Xbox D3DCOLOR (bytes B,G,R,A). Byte order
            # UNVERIFIED: grey values can't tell RGBA from BGRA apart
            all_cols.append([d[b+18], d[b+17], d[b+16]])

        strip = [u16(d, idx_ptr+i*2) for i in range(ic)]
        n_before = len(all_tris)
        for i in range(len(strip)-2):
            a,b_,c = strip[i], strip[i+1], strip[i+2]
            if a!=b_ and b_!=c and a!=c:
                if i%2==0: all_tris.append([a+voff, b_+voff, c+voff])
                else:       all_tris.append([a+voff, c+voff, b_+voff])
        # tex_idx = mi (mesh index = material index)
        all_tt.extend([mi] * (len(all_tris) - n_before))
        voff += vc

        if mat_rel:
            mat_abs = base + mat_rel
            if mat_abs+0x40 <= len(d):
                mat_hashes.append((u32(d,mat_abs+0x34), u32(d,mat_abs+0x38)))

    if not all_verts: return None
    return (np.array(all_verts, dtype=np.float32),
            np.array(all_uvs,   dtype=np.float32),
            np.array(all_tris,  dtype=np.int32),
            np.array(all_tt,    dtype=np.int32),
            mat_hashes,
            np.array(all_cols,  dtype=np.float32) / 255.0)

def load_msh_file(path):
    d = read_file(path)
    return load_msh_block(d, 0)

def msh_render_mode(d, mat_abs, arr):
    """Render mode of an MSH material. UNVERIFIED hypothesis from 5 files,
    checked against in-game rendering on 3 materials:
      +0x74 == 0       -> opaque, alpha ignored. 1_1mustangP47 (alpha-0 texels
                          render solid in-game) and crate (fully opaque).
      alpha all 255    -> opaque (cutout/blend would look the same).
      +0x3C bit 31 set -> cutout. Field_Phone_1_1 mesh 6 (graded alpha, but
                          cutout in-game); 9mm mesh 1 (alpha 0/255, not checked).
      +0x3C bit 31 clr -> blend. FieldSurgeonPack mesh 3 (+0x3C = 0x40030001).
    +0x48 (0xC vs 8) separates these cases equally well; the log prints both."""
    if u32(d, mat_abs+0x74) == 0: return 'opaque'
    if classify_alpha(arr) == 'opaque': return 'opaque'
    return 'cutout' if u32(d, mat_abs+0x3c) & 0x80000000 else 'blend'

def load_msh_textures(d, base=0, modes=None):
    """Load embedded SHPX textures from an MSH/MPK block. Returns {mesh_idx: (w,h,arr)}.
    If modes is a dict, mesh_idx -> render mode from the material (msh_render_mode)
    is stored in it."""
    textures = {}
    mesh_table_off = u32(d, base+0x18)
    mesh_cnt       = u32(d, base+0x1c)
    for mi in range(mesh_cnt):
        mt      = base + mesh_table_off + mi*32
        mat_rel = u32(d, mt+4)
        if not mat_rel: continue
        mat_abs = base + mat_rel
        pix_ptr_rel = u32(d, mat_abs+0x20)
        if pix_ptr_rel > 0x80:
            # pix_ptr is relative to base → SHPX header = base + pix_ptr_rel - 0x80
            shpx_base = base + pix_ptr_rel - 0x80
            if shpx_base+8 > len(d): continue
            if d[shpx_base:shpx_base+4] != b'SHPX': continue
            sz = u32(d, shpx_base+4)
            if sz > 0 and shpx_base+sz <= len(d):
                r = decode_shpx(d[shpx_base:shpx_base+sz])
                if r:
                    textures[mi] = r
                    rm = msh_render_mode(d, mat_abs, r[2])
                    if modes is not None: modes[mi] = rm
                    # Research aid (unverified): candidate render-state fields,
                    # to correlate with in-game rendering over more files
                    print(f"    mesh {mi}: {r[0]}x{r[1]} alpha={classify_alpha(r[2])} render={rm} "
                          f"mat+3C={u32(d,mat_abs+0x3c):08x} +48={u32(d,mat_abs+0x48):x} "
                          f"+74={u32(d,mat_abs+0x74)}")
    return textures

def load_mpk_file(path):
    d = read_file(path)
    if u32(d,0) != 0: return []
    n = u32(d, 0x0c)
    # Offset table after the 32B header
    offsets = [u32(d, 32+i*4) for i in range(n)]
    results = []
    for off in offsets:
        r = load_msh_block(d, off)
        if r: results.append(r)
    return results

def load_tpac_textures(path):
    """Read TPAC/TPK and return {hash: (w,h,arr)}."""
    d = read_file(path)
    textures = {}
    # TPAC: magic 'TPAC' or 'TPK\0'
    p = 0
    while True:
        np_ = d.find(b'SHPX', p)
        if np_ < 0: break
        sz = u32(d, np_+4)
        if sz >= 16 and np_+sz <= len(d):
            r = decode_shpx(d[np_:np_+sz])
            if r:
                # Offset used as the hash key
                textures[np_] = r
        p = np_+4
    print(f"  TPAC: {len(textures)} textures")
    return textures

def load_xsh_file(path):
    """Standalone XSH texture (one SHPX block) -> (w, h, rgba_array) or None."""
    d = read_file(path)
    if d[:4] != b'SHPX':
        print(f"  {os.path.basename(path)}: no SHPX header"); return None
    fmt = d[0x70]; w = u16(d, 0x74); h = u16(d, 0x76)
    r = decode_shpx(d)
    print(f"  {os.path.basename(path)}: fmt={fmt} {w}x{h} " + ("OK" if r else "could not decode"))
    return r

def ask_file(title, ft=None):
    import tkinter as tk; from tkinter import filedialog
    r=tk.Tk(); r.withdraw(); r.attributes('-topmost',True)
    res=filedialog.askopenfilename(title=title,filetypes=ft or [("All","*.*")],parent=r)
    r.destroy(); return res or None

def ask_files(title, ft=None):
    import tkinter as tk; from tkinter import filedialog
    r=tk.Tk(); r.withdraw(); r.attributes('-topmost',True)
    res=filedialog.askopenfilenames(title=title,filetypes=ft or [("All","*.*")],parent=r)
    r.destroy(); return list(res)

# ── App ────────────────────────────────────────────────────────────────────────
class App:
    def __init__(self):
        self.verts=self.uvs=self.tris=self.tri_tex=self.normals=self.colors=None
        self.gl_tex={}; self.art_data={}; self.tex_mode={}
        self.mode_override={}  # tex idx -> render mode from file data (MSH +0x74)
        self.tex_names={}      # tex idx -> display name (XSH file name; else "tex N")
        self.user_mode={}      # tex idx -> render mode chosen with B (beats the guess)
        self.sel=None          # texture selected with Tab (tinted), None = none
        self.rot_x=-45.0; self.rot_y=20.0; self.pan_x=0.0; self.pan_y=0.0; self.zoom=1.0
        self.center=np.zeros(3); self.scale=1.0; self.is_msh=False
        self.mb_l=self.mb_r=False; self.last_pos=(0,0)
        self.status="G=Geo  A=ART.cpt  ESC=quit"; self.W=1280; self.H=800
        self.pending=None; self.vbo=None; self.ibo=None; self.ibo_n=0
        self.cpt_paths=[]; self.art_path=None
        # Info overlay (H): output of the last load only, plus the hotkeys
        self.show_info=True; self.info_title="No file loaded"; self.info_lines=[]
        self.ov_tex=None; self.ov_key=None; self.ov_size=(0,0); self.ov_font=None

    HOTKEYS = [
        ("LMB / RMB drag", "rotate / pan"),
        ("Scroll", "zoom"),
        ("G", "load CPT geometry"),
        ("A", "load ART.cpt textures"),
        ("M", "load MSH/MPK"),
        ("X", "load XSH texture"),
        ("R / T / F / I", "camera: reset / top / front / iso"),
        ("Tab / Shift+Tab", "select texture"),
        ("B / Shift+B", "cycle its render mode"),
        ("Backspace", "reset render modes"),
        ("H", "hide info"),
        ("Esc / Q", "quit"),
    ]
    INFO_MAX_LINES = 32

    def set_info(self, title, text):
        lines = [l.rstrip() for l in text.splitlines()
                 if not l.strip().startswith("Level Radius:")]   # terminal only
        while lines and not lines[0]: lines.pop(0)
        while lines and not lines[-1]: lines.pop()
        if len(lines) > self.INFO_MAX_LINES:
            more = len(lines) - self.INFO_MAX_LINES + 1
            lines = lines[:self.INFO_MAX_LINES-1] + [f"  ... {more} more lines (see terminal / mohf_viewer.log)"]
        self.info_title = title; self.info_lines = lines

    def _overlay_image(self):
        """Render the overlay boxes with Pillow -> RGBA image."""
        if self.ov_font is None:
            for name in ('consola.ttf', 'cour.ttf', 'DejaVuSansMono.ttf'):
                try: self.ov_font = ImageFont.truetype(name, 14); break
                except OSError: pass
            else: self.ov_font = ImageFont.load_default()
        font = self.ov_font
        if self.show_info:
            kw = max(len(k) for k, _ in self.HOTKEYS)
            sel = self.sel_line()
            info = self.info_lines + (["", sel] if sel else [])
            blocks = [(self.info_title, info),
                      ("Hotkeys", [f"{k:<{kw}}  {v}" for k, v in self.HOTKEYS])]
        else:
            blocks = [("H = show info", [])]
        asc, desc = font.getmetrics(); lh = asc + desc + 2; pad = 8; gap = 14
        sizes = []
        for title, lines in blocks:
            w = max(font.getlength(l) for l in [title] + lines)
            sizes.append((int(w) + 2*pad, (1 + len(lines))*lh + 2*pad - 2))
        W = max(w for w, _ in sizes); H = sum(h for _, h in sizes) + gap*(len(blocks)-1)
        img = Image.new('RGBA', (W, H), (0, 0, 0, 0)); d = ImageDraw.Draw(img)
        y = 0
        for (title, lines), (bw, bh) in zip(blocks, sizes):
            d.rectangle([0, y, bw-1, y+bh-1], fill=(10, 12, 18, 200), outline=(80, 90, 110, 230))
            d.text((pad, y+pad), title, font=font, fill=(255, 205, 90, 255))
            for i, l in enumerate(lines):
                d.text((pad, y+pad+(i+1)*lh), l, font=font, fill=(222, 226, 234, 255))
            y += bh + gap
        return img

    def draw_vcolor(self, tri_arr):
        """Untextured MSH piece: vertex colors as stored, unlit (they look like
        baked lighting; Field_Phone_1_1 mesh 4 is near-black, as in-game)."""
        glDisable(GL_TEXTURE_2D); glDisable(GL_LIGHTING)
        glEnableClientState(GL_VERTEX_ARRAY); glEnableClientState(GL_COLOR_ARRAY)
        glVertexPointer(3,GL_FLOAT,0,self.verts[tri_arr].astype(np.float32).tobytes())
        glColorPointer(3,GL_FLOAT,0,self.colors[tri_arr].astype(np.float32).tobytes())
        glDrawArrays(GL_TRIANGLES,0,len(tri_arr))
        glDisableClientState(GL_COLOR_ARRAY)
        glEnable(GL_LIGHTING); glEnable(GL_TEXTURE_2D); glColor3f(1,1,1)

    def draw_overlay(self):
        key = (self.show_info, self.info_title, tuple(self.info_lines), self.sel_line())
        if key != self.ov_key:
            img = self._overlay_image()
            if self.ov_tex is None: self.ov_tex = glGenTextures(1)
            glBindTexture(GL_TEXTURE_2D, self.ov_tex)
            glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_NEAREST)
            glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_NEAREST)
            glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE)
            glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE)
            glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA, img.width, img.height, 0,
                         GL_RGBA, GL_UNSIGNED_BYTE, img.tobytes())
            self.ov_key = key; self.ov_size = img.size
        # Screen-space pass: pixel coordinates, y down
        glViewport(0, 0, self.W, self.H)
        glMatrixMode(GL_PROJECTION); glLoadIdentity(); glOrtho(0, self.W, self.H, 0, -1, 1)
        glMatrixMode(GL_MODELVIEW); glLoadIdentity()
        glDisable(GL_LIGHTING); glDisable(GL_DEPTH_TEST); glDisable(GL_ALPHA_TEST)
        glEnable(GL_BLEND); glBlendFunc(GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA)
        glEnable(GL_TEXTURE_2D); glBindTexture(GL_TEXTURE_2D, self.ov_tex); glColor4f(1, 1, 1, 1)
        x, y = 10, 10; w, h = self.ov_size
        glBegin(GL_QUADS)
        glTexCoord2f(0, 0); glVertex2f(x, y)
        glTexCoord2f(1, 0); glVertex2f(x+w, y)
        glTexCoord2f(1, 1); glVertex2f(x+w, y+h)
        glTexCoord2f(0, 1); glVertex2f(x, y+h)
        glEnd()
        # Restore the 3D state draw() expects (untextured path relies on no bound texture)
        glBindTexture(GL_TEXTURE_2D, 0); glDisable(GL_TEXTURE_2D)
        glEnable(GL_LIGHTING); glEnable(GL_DEPTH_TEST)

    def setup_gl(self):
        glEnable(GL_DEPTH_TEST); glEnable(GL_TEXTURE_2D)
        glEnable(GL_LIGHTING); glEnable(GL_LIGHT0)
        glEnable(GL_COLOR_MATERIAL); glEnable(GL_NORMALIZE)
        glEnable(GL_BLEND); glBlendFunc(GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA)
        glEnable(GL_ALPHA_TEST); glAlphaFunc(GL_GREATER, 0.1)
        glColorMaterial(GL_FRONT_AND_BACK,GL_AMBIENT_AND_DIFFUSE)
        glLightfv(GL_LIGHT0,GL_POSITION,[1,2,3,0])
        glLightfv(GL_LIGHT0,GL_DIFFUSE,[1,1,1,1])
        glLightfv(GL_LIGHT0,GL_AMBIENT,[0.4,0.4,0.4,1])
        glClearColor(0.07,0.08,0.11,1); glShadeModel(GL_SMOOTH)

    def upload_textures(self):
        if self.gl_tex: glDeleteTextures(list(self.gl_tex.values())); self.gl_tex={}
        for idx,(w,h,arr) in self.art_data.items():
            tid=glGenTextures(1); glBindTexture(GL_TEXTURE_2D,tid)
            glTexParameteri(GL_TEXTURE_2D,GL_TEXTURE_MIN_FILTER,GL_LINEAR_MIPMAP_LINEAR)
            glTexParameteri(GL_TEXTURE_2D,GL_TEXTURE_MAG_FILTER,GL_LINEAR)
            glTexParameteri(GL_TEXTURE_2D,GL_TEXTURE_WRAP_S,GL_REPEAT)
            glTexParameteri(GL_TEXTURE_2D,GL_TEXTURE_WRAP_T,GL_REPEAT)
            glTexImage2D(GL_TEXTURE_2D,0,GL_RGBA,w,h,0,GL_RGBA,GL_UNSIGNED_BYTE,np.flipud(arr).tobytes())
            glGenerateMipmap(GL_TEXTURE_2D); self.gl_tex[idx]=tid
        self.tex_mode={idx:self.mode_override.get(idx) or classify_alpha(arr)
                       for idx,(w,h,arr) in self.art_data.items()}
        self.user_mode={}; self.sel=None
        counts={m:list(self.tex_mode.values()).count(m) for m in ('opaque','cutout','blend')}
        print(f"  {len(self.gl_tex)} GL Textures Applied ({counts['opaque']} opaque, "
              f"{counts['cutout']} cutout, {counts['blend']} blend)")

    # ── Manual render modes (Tab = select texture, B = cycle its mode) ──
    # Best guess on load (tex_mode); B overrides it per texture, 'auto' returns to it.
    MODES = ('opaque', 'cutout', 'blend', 'blend+test', 'additive')

    def eff_mode(self, tx):
        return self.user_mode.get(tx) or self.tex_mode.get(tx, 'opaque')

    def selectable(self):
        if self.tri_tex is None: return []
        return sorted(set(int(t) for t in np.unique(self.tri_tex)) & set(self.gl_tex))

    def cycle_sel(self, step):
        """Tab: none -> first texture -> ... -> last -> none."""
        ids = self.selectable()
        if not ids: self.sel = None; return
        order = [None] + ids
        i = order.index(self.sel) if self.sel in order else 0
        self.sel = order[(i + step) % len(order)]

    def cycle_mode(self, step):
        """B: auto -> opaque -> cutout -> blend -> blend+test -> additive -> auto."""
        if self.sel is None: return
        order = [None] + list(self.MODES)
        cur = self.user_mode.get(self.sel)
        new = order[(order.index(cur) + step) % len(order)]
        if new is None: self.user_mode.pop(self.sel, None)
        else:           self.user_mode[self.sel] = new
        print(f"  tex {self.sel}: {self.eff_mode(self.sel)} "
              f"({'manual' if new else 'auto, guess=' + self.tex_mode.get(self.sel, 'opaque')})")

    def sel_line(self):
        """Overlay line for the texture selected with Tab, or None."""
        if self.sel is None or self.sel not in self.art_data: return None
        w, h, _ = self.art_data[self.sel]
        src = 'manual' if self.sel in self.user_mode else 'auto'
        name = self.tex_names.get(self.sel, f"tex {self.sel}")
        return f"Selected texture: {name}  {w}x{h}  {self.eff_mode(self.sel)} ({src})"

    def set_geo(self,V,UV,T,TT,N,C=None):
        self.verts=V; self.uvs=UV; self.tris=T; self.tri_tex=TT; self.normals=N
        self.colors=C   # per-vertex RGB (MSH only): used for untextured pieces
        self.center=V.mean(axis=0)
        # Radius = maximum extent from the center in any direction
        self.radius=float(np.linalg.norm(V-self.center,axis=1).max())
        horiz=np.abs(V[:,:2]-self.center[:2]).max()
        self.scale=1.0/max(horiz,1e-6)
        self.rot_x=-45; self.rot_y=20; self.pan_x=self.pan_y=0; self.zoom=1.0
        self.vbo=self.ibo=None
        print(f"  Level Radius: {self.radius:.1f} units")

    def draw(self):
        glClear(GL_COLOR_BUFFER_BIT|GL_DEPTH_BUFFER_BIT)
        if self.verts is None: return
        glViewport(0,0,self.W,self.H)
        glMatrixMode(GL_PROJECTION); glLoadIdentity()
        # Far plane = 4× level radius in world coordinates / scale, near = far/10000
        r = getattr(self,'radius',500.0)
        far  = max(r * self.scale * 4.0 / max(self.zoom,0.001), 20.0)
        near = far / 10000.0
        gluPerspective(60,self.W/max(self.H,1),near,far)
        glMatrixMode(GL_MODELVIEW); glLoadIdentity()
        glTranslatef(self.pan_x*0.004,self.pan_y*0.004,-3/max(self.zoom,0.001))
        glRotatef(self.rot_x,1,0,0); glRotatef(self.rot_y,0,0,1)
        glScalef(self.scale,self.scale,self.scale)
        if not self.is_msh:
            glMultMatrixf([1,0,0,0, 0,0,-1,0, 0,1,0,0, 0,0,0,1])
        glTranslatef(-self.center[0],-self.center[1],-self.center[2])
        glLightfv(GL_LIGHT0,GL_POSITION,[1,2,3,0])

        if self.gl_tex and self.tri_tex is not None:
            glEnable(GL_TEXTURE_2D); glColor3f(1,1,1)
            glEnableClientState(GL_VERTEX_ARRAY)
            glEnableClientState(GL_NORMAL_ARRAY)
            glEnableClientState(GL_TEXTURE_COORD_ARRAY)
            from collections import defaultdict

            # Render mode per texture: manual (B) or best guess (tex_mode);
            # groups without a texture draw opaque
            mode = self.eff_mode

            groups=defaultdict(list)
            for ti,tx in enumerate(self.tri_tex): groups[tx].append(ti)

            def render_group(tx, tlist):
                # Selected texture (Tab) is tinted yellow so it can be found
                if tx == self.sel: glColor3f(1,1,0.35)
                else:              glColor3f(1,1,1)
                glBindTexture(GL_TEXTURE_2D, self.gl_tex.get(tx,0))
                tri_arr=self.tris[tlist].flatten()
                if tx not in self.gl_tex and self.colors is not None:
                    self.draw_vcolor(tri_arr); return
                vd=self.verts[tri_arr].astype(np.float32)
                nd=self.normals[tri_arr].astype(np.float32)
                ud=self.uvs[tri_arr].astype(np.float32)
                glVertexPointer(3,GL_FLOAT,0,vd.tobytes())
                glNormalPointer(GL_FLOAT,0,nd.tobytes())
                glTexCoordPointer(2,GL_FLOAT,0,ud.tobytes())
                glDrawArrays(GL_TRIANGLES,0,len(tri_arr))

            # Pass 1: opaque (no blend, no test) and cutout (alpha test), Z-write on
            glDepthMask(GL_TRUE); glDisable(GL_BLEND)
            for tx,tlist in groups.items():
                m = mode(tx)
                if m not in ('opaque', 'cutout'): continue
                if m == 'cutout': glEnable(GL_ALPHA_TEST); glAlphaFunc(GL_GREATER, 0.5)
                else:             glDisable(GL_ALPHA_TEST)
                render_group(tx, tlist)

            # Pass 2: blended modes, no Z-write
            #   blend      = alpha blend, no test   (Noesis "Alpha (no test)")
            #   blend+test = alpha blend + test >0.1 (Noesis "Alpha + alpha test")
            #   additive   = src*alpha + dst
            glEnable(GL_BLEND); glDepthMask(GL_FALSE)
            for tx,tlist in groups.items():
                m = mode(tx)
                if m not in ('blend', 'blend+test', 'additive'): continue
                if m == 'blend+test': glEnable(GL_ALPHA_TEST); glAlphaFunc(GL_GREATER, 0.1)
                else:                 glDisable(GL_ALPHA_TEST)
                glBlendFunc(GL_SRC_ALPHA, GL_ONE if m == 'additive' else GL_ONE_MINUS_SRC_ALPHA)
                render_group(tx, tlist)
            glBlendFunc(GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA)
            glDisable(GL_ALPHA_TEST); glDepthMask(GL_TRUE); glColor3f(1,1,1)

            glDisableClientState(GL_VERTEX_ARRAY)
            glDisableClientState(GL_NORMAL_ARRAY)
            glDisableClientState(GL_TEXTURE_COORD_ARRAY)
            glDisable(GL_TEXTURE_2D)
        elif self.colors is not None:
            self.draw_vcolor(self.tris.flatten())
        else:
            glColor3f(0.72,0.65,0.54)
            glEnableClientState(GL_VERTEX_ARRAY); glEnableClientState(GL_NORMAL_ARRAY)
            flat=self.tris.flatten()
            glVertexPointer(3,GL_FLOAT,0,self.verts[flat].astype(np.float32).tobytes())
            glNormalPointer(GL_FLOAT,0,self.normals[flat].astype(np.float32).tobytes())
            glDrawArrays(GL_TRIANGLES,0,len(flat))
            glDisableClientState(GL_VERTEX_ARRAY); glDisableClientState(GL_NORMAL_ARRAY)

app=App()

def _reload_geo():
    if not app.cpt_paths: return
    if app.art_path and os.path.exists(app.art_path):
        print("  Build Mapping..."); m=build_mapping(app.cpt_paths,app.art_path)
    else:
        m={}
    r=load_geometry(app.cpt_paths,m)
    if r[0] is not None: app.set_geo(*r); app.is_msh=False

def cb_resize(win,w,h): app.W,app.H=w,max(h,1)
def cb_mb(win,btn,act,mod):
    if btn==glfw.MOUSE_BUTTON_LEFT: app.mb_l=(act==glfw.PRESS)
    if btn==glfw.MOUSE_BUTTON_RIGHT: app.mb_r=(act==glfw.PRESS)
    if act==glfw.PRESS: app.last_pos=glfw.get_cursor_pos(win)
def cb_cur(win,x,y):
    dx=x-app.last_pos[0]; dy=y-app.last_pos[1]; app.last_pos=(x,y)
    if app.mb_l: app.rot_y+=dx*0.4; app.rot_x+=dy*0.4
    elif app.mb_r: app.pan_x+=dx; app.pan_y-=dy
def cb_scroll(win,xo,yo): app.zoom*=1.1 if yo>0 else 0.9
def cb_key(win,key,sc,act,mod):
    if act not in (glfw.PRESS,glfw.REPEAT): return
    if key in (glfw.KEY_ESCAPE,glfw.KEY_Q): glfw.set_window_should_close(win,True)
    elif key==glfw.KEY_R: app.rot_x=-45;app.rot_y=20;app.pan_x=app.pan_y=0;app.zoom=1
    elif key==glfw.KEY_T: app.rot_x=-89;app.rot_y=0
    elif key==glfw.KEY_F: app.rot_x=0;app.rot_y=0
    elif key==glfw.KEY_I: app.rot_x=-45;app.rot_y=30
    elif key==glfw.KEY_G: app.pending='geo'
    elif key==glfw.KEY_A: app.pending='art'
    elif key==glfw.KEY_M: app.pending='msh'
    elif key==glfw.KEY_X: app.pending='xsh'
    elif key==glfw.KEY_H: app.show_info=not app.show_info
    elif key in (glfw.KEY_TAB, glfw.KEY_B, glfw.KEY_BACKSPACE):
        back = -1 if mod & glfw.MOD_SHIFT else 1
        if key==glfw.KEY_TAB: app.cycle_sel(back)
        elif key==glfw.KEY_B: app.cycle_mode(back)
        else: app.user_mode={}; print("  Render modes reset to best guess")

def files_label(kind, n):
    return kind if n==1 else f"{kind} ({n} files)"

def set_title(win, text):
    glfw.set_window_title(win, f"MOHF Viewer  |  {text}")

def main():
    if not glfw.init(): sys.exit(1)
    glfw.window_hint(glfw.CONTEXT_VERSION_MAJOR,2)
    glfw.window_hint(glfw.CONTEXT_VERSION_MINOR,1)
    win=glfw.create_window(1280,800,"MOHF Viewer",None,None)
    if not win: glfw.terminate(); sys.exit(1)
    glfw.make_context_current(win); glfw.swap_interval(1)
    glfw.set_framebuffer_size_callback(win,cb_resize)
    glfw.set_mouse_button_callback(win,cb_mb)
    glfw.set_cursor_pos_callback(win,cb_cur)
    glfw.set_scroll_callback(win,cb_scroll)
    glfw.set_key_callback(win,cb_key)
    app.W,app.H=glfw.get_framebuffer_size(win); app.H=max(app.H,1)
    app.setup_gl()
    print("MOHF Viewer  |  G=Geo  A=ART.cpt  M=MSH/MPK  X=XSH  R=Reset  T=Top  F=Front  Tab/B=Render-Mode  H=Info  ESC=Quit")

    while not glfw.window_should_close(win):
        glfw.poll_events()
        if app.pending:
            kind=app.pending; app.pending=None
            cap=sys.stdout.cap=[]; info=None
            try:
                if kind=='geo':
                    paths=ask_files('CPT Files',[('CPT','*.cpt'),('All','*.*')])
                    if paths:
                        app.cpt_paths=sorted(paths)
                        info=(os.path.basename(paths[0]) if len(paths)==1
                              else f"CPT geometry ({len(paths)} files)")
                        print(); print(f"Load {len(app.cpt_paths)} CPTs..."); _reload_geo()
                        if app.verts is not None:
                            set_title(win,files_label("CPT geometry",len(paths)))
                elif kind=='art':
                    path=ask_file('Load ART.cpt',[('CPT','*.cpt'),('All','*.*')])
                    if path:
                        app.art_path=path; info=f"{os.path.basename(path)} (textures)"
                        print(); print(f"Load Textures {os.path.basename(path)}...")
                        app.art_data=load_art_textures(path); app.mode_override={}; app.tex_names={}
                        app.upload_textures()
                        if app.cpt_paths:
                            print("  Rebuild Mapping..."); _reload_geo()
                        set_title(win, files_label("CPT geometry",len(app.cpt_paths))+" + ART.cpt"
                                  if app.cpt_paths and not app.is_msh else "ART.cpt textures")
                elif kind=='msh':
                    paths=ask_files('MSH/MPK Files',[('MSH/MPK','*.msh *.mpk'),('All','*.*')])
                    if paths:
                        info=(os.path.basename(paths[0]) if len(paths)==1
                              else f"MSH/MPK ({len(paths)} files)")
                        print(); print(f"Load {len(paths)} MSH/MPK...")
                        all_v=[]; all_uv=[]; all_c=[]; all_t=[]; all_tt=[]; voff=0
                        msh_tex_data={}; msh_modes={}; tex_offset=0
                        for pi,path in enumerate(paths):
                            if pi: print()   # blank line between the files' blocks
                            v_start=voff; t_start=sum(len(t) for t in all_t)
                            d=read_file(path)
                            ext=os.path.splitext(path)[1].lower()
                            if ext=='.mpk':
                                n=u32(d,0x0c)
                                offsets=[u32(d,32+i*4) for i in range(n)]
                                blocks=[(d,off) for off in offsets]
                            else:
                                blocks=[(d,0)]
                            for d_,base in blocks:
                                r=load_msh_block(d_,base)
                                if r is None: continue
                                V,UV,T,TT,mh,C=r
                                if len(T)==0: continue
                                all_v.append(V); all_uv.append(UV); all_c.append(C)
                                all_t.append(T+voff)
                                all_tt.extend([ti+tex_offset for ti in TT])
                                # Load textures
                                modes={}
                                texs=load_msh_textures(d_,base,modes)
                                for mi,(w,h,arr) in texs.items():
                                    msh_tex_data[mi+tex_offset]=(w,h,arr)
                                for mi,m in modes.items():
                                    msh_modes[mi+tex_offset]=m
                                tex_offset+=len(mh) if mh else 1
                                voff+=len(V)
                            print(f"  {os.path.basename(path)}: {voff-v_start}v "
                                  f"{sum(len(t) for t in all_t)-t_start}t")
                        if all_v:
                            if len(paths)>1: print()
                            V=np.concatenate(all_v); UV=np.concatenate(all_uv); C=np.concatenate(all_c)
                            T=np.concatenate(all_t); TT=np.array(all_tt,dtype=np.int32)
                            vn=np.zeros_like(V)
                            if len(T):
                                e1=V[T[:,1]]-V[T[:,0]]; e2=V[T[:,2]]-V[T[:,0]]
                                fn=np.cross(e1,e2); l=np.linalg.norm(fn,axis=1,keepdims=True); l[l==0]=1; fn/=l
                                np.add.at(vn,T[:,0],fn); np.add.at(vn,T[:,1],fn); np.add.at(vn,T[:,2],fn)
                                l2=np.linalg.norm(vn,axis=1,keepdims=True); l2[l2==0]=1; vn/=l2
                            app.set_geo(V,UV,T,TT,vn.astype(np.float32),C)
                            app.is_msh=True
                            # Upload textures
                            if msh_tex_data:
                                app.art_data=msh_tex_data; app.mode_override=msh_modes; app.tex_names={}
                                app.upload_textures()
                                print(f"  {len(msh_tex_data)} Textures loaded")
                            else:
                                app.art_data={}; app.mode_override={}; app.tex_names={}
                                app.upload_textures()
                            exts=sorted({os.path.splitext(p_)[1][1:].upper() for p_ in paths})
                            set_title(win,files_label("/".join(exts) or "MSH",len(paths)))
                            if len(paths)>1: print(f"  Total: {len(V)}v {len(T)}t")
                elif kind=='xsh':
                    path=ask_file('XSH Texture',[('XSH','*.xsh'),('All','*.*')])
                    if path: info=os.path.basename(path); print(); print("Load XSH...")
                    r=load_xsh_file(path) if path else None
                    if r:
                        w,h,arr=r; a=w/max(w,h); b=h/max(w,h)
                        # Textured quad in the XY plane, facing +Z (front view)
                        V=np.array([[0,0,0],[a,0,0],[a,b,0],[0,b,0]],dtype=np.float32)
                        UV=np.array([[0,0],[1,0],[1,1],[0,1]],dtype=np.float32)
                        T=np.array([[0,1,2],[0,2,3]],dtype=np.int32)
                        N=np.tile(np.array([0,0,1],dtype=np.float32),(4,1))
                        app.set_geo(V,UV,T,np.zeros(2,dtype=np.int32),N); app.is_msh=True
                        app.rot_x=app.rot_y=0
                        app.art_data={0:r}; app.mode_override={}
                        app.tex_names={0:os.path.splitext(os.path.basename(path))[0]}; app.upload_textures()
                        set_title(win,"XSH texture")
            except Exception as e:
                import traceback; traceback.print_exc(); print(f"Error: {e}")
                info=info or "Load failed"
            finally:
                sys.stdout.cap=None
            if info: app.set_info(info, ''.join(cap))
        app.draw(); app.draw_overlay(); glfw.swap_buffers(win)
    glfw.terminate()

if __name__=='__main__': main()
