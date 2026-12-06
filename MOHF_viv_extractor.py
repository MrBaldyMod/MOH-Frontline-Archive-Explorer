#!/usr/bin/env python3
"""
MOH Frontline PS2/Xbox VIV Extractor - GUI
Supports:
  - C0 FB xx xx (MOH custom format, PS2 and Xbox)
  - BIGF / BIG4 (EA Standard)

Requires: Python 3.6+, tkinter (standard library)
"""

import struct
import os
import sys
import tkinter as tk
from tkinter import ttk, filedialog, messagebox


# ─── VIV Parser ─────────────────────────────────────────────────────────────

def read_u24be(data, off):
    return struct.unpack('>I', b'\x00' + data[off:off+3])[0]

def fmt_size(n):
    if n >= 1024*1024:
        return f"{n/1024/1024:.2f} MB"
    if n >= 1024:
        return f"{n/1024:.1f} KB"
    return f"{n} B"

def parse_viv_c0fb(data):
    """C0 FB custom format (PS2 and Xbox, identical layout).

    HEADER (8 Byte):
      00  2B  magic       C0 FB
      02  2B  header_end  Big Endian; Byte offset where the header section ends
                          (= Start of the first data block before alignment)
      04  2B  num_files   Big Endian; Number of entries
      06  2B  redundant   = header_end >> 8 (High byte of header_end)

    ENTRY 0 (no explicit offset):
      00  1B  alignment   Alignment unit for data start:
                            0x40 -> align 64
                            0x80 -> align 128
                            0x00 -> align 256
                            otherwise -> Fallback 64
      01  3B  size        Big Endian
      04  ..  name        null-terminated

    ENTRY 1..n:
      00  3B  offset      Big Endian; absolute byte offset within the archive file
      03  3B  size        Big Endian
      06  ..  name        null-terminated

    After the last entry: null-byte padding up to the end of the header.
    From header_end: file data, aligned according to alignment settings.

    Observations:
      - BLOG archive:  num_files=3 or 4, unk1=0x0000
      - LEVEL archive: num_files=268..528
      - COMP archive:  num_files=8..28
      - PS2 and Xbox are structurally identical; only file sizes differ
    """
    header_end = struct.unpack('>H', data[2:4])[0]
    num_files  = struct.unpack('>H', data[4:6])[0]
    meta = {
        'format':     'MOH C0FB',
        'magic':      data[0:4].hex().upper(),
        'header_end': f"0x{header_end:04X}",
        'num_files':  num_files,
        'file_size':  len(data),
    }

    import math

    raw = []
    pos = 8
    for i in range(num_files):
        if pos + 7 > len(data):
            raise ValueError(f"Header EOF at entry {i} (pos={pos})")
        if i == 0:
            # First entry: [1B alignment][3B size][name\0]
            alignment = data[pos]
            size_raw  = read_u24be(data, pos + 1)
            ns        = pos + 4
        else:
            # All further entries: [3B offset][3B size][name\0]
            alignment = None
            size_raw  = read_u24be(data, pos + 3)
            ns        = pos + 6
        try:
            name_end = data.index(0x00, ns)
        except ValueError:
            raise ValueError(f"No null terminator in entry {i}")
        name = data[ns:name_end].decode('ascii', errors='replace')
        offset = read_u24be(data, pos)
        raw.append({'name': name, 'offset': offset, 'size_raw': size_raw,
                    'alignment': alignment if i == 0 else None})
        pos = name_end + 1

    # Calculate the actual offset for entry 0 (only if the alignment byte was set).
    # data[2:4] is the precalculated header end position (entered by the game packer).
    # The alignment byte specifies the alignment unit:
    #   0x40 → align 64  (PS2 files with a small abyte)
    #   0x80 → align 128 (Xbox files and larger PS2 files)
    #   otherwise → Fallback to 0x40 (e.g. abyte=0xC0)
    if raw and raw[0]['alignment'] is not None:
        abyte       = raw[0]['alignment']
        align       = {0x00: 0x100, 0x40: 0x40, 0x80: 0x80}.get(abyte, 0x40)
        base = header_end if header_end > pos - align else pos
        raw[0]['offset'] = math.ceil(base / align) * align

    # Second pass: Set status
    entries = []
    for i, e in enumerate(raw):
        size   = e['size_raw']
        external = size == 0
        valid  = not external and size > 0 and (e['offset'] + size) <= len(data)
        entries.append({'name': e['name'], 'offset': e['offset'],
                        'size': size, 'valid': valid, 'external': external})

    return meta, entries

def parse_bigf(data):
    """BIGF/BIG4 format: [4B magic][4B archive_size LE/BE][4B num_files BE][4B header_size BE]
       Entries: [4B offset BE][4B size BE][name\0]
    """
    magic = data[0:4]
    is_big4 = (magic == b'BIG4')
    # archive_size: BIGF=BE, BIG4=LE
    if is_big4:
        arch_size = struct.unpack('<I', data[4:8])[0]
    else:
        arch_size = struct.unpack('>I', data[4:8])[0]
    num_files   = struct.unpack('>I', data[8:12])[0]
    header_size = struct.unpack('>I', data[12:16])[0]
    meta = {
        'format':      'BIG4' if is_big4 else 'BIGF',
        'magic':       magic.decode('ascii'),
        'num_files':   num_files,
        'archive_size': fmt_size(arch_size),
        'header_size': f"0x{header_size:X}",
        'file_size':   len(data),
    }
    entries = []
    pos = 16
    for i in range(num_files):
        if pos + 9 > len(data):
            raise ValueError(f"Header EOF at entry {i}")
        offset = struct.unpack('>I', data[pos:pos+4])[0]
        size   = struct.unpack('>I', data[pos+4:pos+8])[0]
        pos += 8
        try:
            name_end = data.index(0x00, pos)
        except ValueError:
            raise ValueError(f"No null terminator in entry {i}")
        name = data[pos:name_end].decode('ascii', errors='replace')
        entries.append({
            'name':    name,
            'offset':  offset,
            'size':    size,
            'valid':   (offset + size) <= len(data),
            'external': False,
        })
        pos = name_end + 1
    return meta, entries

def detect_and_parse(data):
    magic4 = data[0:4]
    if magic4[:2] == b'\xC0\xFB':
        return parse_viv_c0fb(data)
    elif magic4 in (b'BIGF', b'BIG4'):
        return parse_bigf(data)
    elif magic4[:3] == b'BIG':
        return parse_bigf(data)
    else:
        raise ValueError(f"Unknown Format: Magic = {magic4.hex().upper()}")


# ─── GUI ────────────────────────────────────────────────────────────────────

class VivExtractorApp(tk.Tk):

    EXT_COLORS = {
        # Audio
        'abk': '#8B5CF6', 'ast': '#8B5CF6', 'asf': '#8B5CF6',
        'som': '#8B5CF6', 'aem': '#8B5CF6', 'mpf': '#8B5CF6',
        # Graphics/Textures
        'ssh': '#EC4899', 'dtx': '#EC4899', 'tpk': '#EC4899',
        # Scripts
        'cbs': '#3B82F6', 'sin': '#3B82F6',
        # Data/compressed
        'cdb': '#10B981', 'cpt': '#10B981',
        # Geometry
        'msh': '#F59E0B', 'dmf': '#F59E0B', 'skl': '#F59E0B', 'mpk': '#F59E0B',
        # Level
        'lfc': '#14B8A6',
        # Motion
        'mvd': '#F97316',
    }

    def __init__(self):
        super().__init__()
        self.title("MOH VIV Extractor")
        self.geometry("900x600")
        self.minsize(700, 450)
        self.configure(bg='#1a1a1a')

        self._viv_data = None
        self._viv_path = None
        self._all_entries = []
        self._meta = {}
        self._sort_col = 'name'
        self._sort_rev = False

        self._build_ui()
        self._apply_style()

        # Drag-and-Drop (Windows/Linux via TkDnD is optional, fallback: none)
        try:
            self.drop_target_register('DND_Files')
            self.dnd_bind('<<Drop>>', self._on_drop)
        except Exception:
            pass

    def _apply_style(self):
        style = ttk.Style(self)
        style.theme_use('clam')
        bg, fg, sel = '#1a1a1a', '#e5e5e5', '#2a2a2a'
        hdr = '#252525'
        style.configure('Treeview',
            background=bg, foreground=fg, fieldbackground=bg,
            rowheight=22, font=('Consolas', 10))
        style.configure('Treeview.Heading',
            background=hdr, foreground='#888', font=('Consolas', 10, 'bold'),
            relief='flat')
        style.map('Treeview',
            background=[('selected', '#2d4a7a')],
            foreground=[('selected', '#ffffff')])
        style.configure('TScrollbar', background='#2a2a2a', troughcolor='#111',
            arrowcolor='#555', bordercolor='#111')
        style.configure('TButton', background='#2a2a2a', foreground=fg,
            relief='flat', padding=(10, 4), font=('Segoe UI', 9))
        style.map('TButton',
            background=[('active', '#3a3a3a'), ('pressed', '#1a1a1a')])
        style.configure('Accent.TButton', background='#1d4ed8', foreground='white',
            font=('Segoe UI', 9, 'bold'), padding=(12, 5))
        style.map('Accent.TButton',
            background=[('active', '#2563eb'), ('pressed', '#1e40af')])
        style.configure('TEntry', fieldbackground='#252525', foreground=fg,
            insertcolor=fg, relief='flat')
        style.configure('TLabel', background='#1a1a1a', foreground=fg)
        style.configure('TFrame', background='#1a1a1a')
        style.configure('TSeparator', background='#333')

    def _build_ui(self):
        # ── Toolbar ──
        toolbar = tk.Frame(self, bg='#111', pady=6, padx=10)
        toolbar.pack(fill='x', side='top')

        btn_open = ttk.Button(toolbar, text="Open", command=self._open_file)
        btn_open.pack(side='left', padx=(0, 6))

        self._btn_extract_sel = ttk.Button(toolbar, text="Export Selection",
            command=lambda: self._extract(selected_only=True),
            style='Accent.TButton', state='disabled')
        self._btn_extract_sel.pack(side='left', padx=(0, 4))

        self._btn_extract_all = ttk.Button(toolbar, text="Export All",
            command=lambda: self._extract(selected_only=False),
            state='disabled')
        self._btn_extract_all.pack(side='left', padx=(0, 10))

        # Filter
        tk.Label(toolbar, text="Filter:", bg='#111', fg='#888',
            font=('Segoe UI', 9)).pack(side='left', padx=(6, 4))
        self._filter_var = tk.StringVar()
        self._filter_var.trace_add('write', lambda *_: self._refresh_list())
        filter_entry = ttk.Entry(toolbar, textvariable=self._filter_var, width=18)
        filter_entry.pack(side='left', padx=(0, 8))

        # Ext-Filter Dropdown
        tk.Label(toolbar, text="Type:", bg='#111', fg='#888',
            font=('Segoe UI', 9)).pack(side='left', padx=(0, 4))
        self._ext_var = tk.StringVar(value='All')
        self._ext_combo = ttk.Combobox(toolbar, textvariable=self._ext_var,
            values=['All'], state='readonly', width=8)
        self._ext_combo.pack(side='left')
        self._ext_combo.bind('<<ComboboxSelected>>', lambda _: self._refresh_list())

        # ── Info Bar ──
        self._info_frame = tk.Frame(self, bg='#111', padx=10, pady=4)
        self._info_frame.pack(fill='x', side='top')
        self._info_label = tk.Label(self._info_frame, text="No file loaded",
            bg='#111', fg='#555', font=('Consolas', 9), anchor='w')
        self._info_label.pack(fill='x')

        # ── Main area: Treeview ──
        main = tk.Frame(self, bg='#1a1a1a')
        main.pack(fill='both', expand=True, padx=10, pady=(6, 0))

        cols = ('name', 'ext', 'size', 'offset', 'status')
        self._tree = ttk.Treeview(main, columns=cols, show='headings',
            selectmode='extended')

        self._tree.heading('name',   text='File Name',    command=lambda: self._sort('name'))
        self._tree.heading('ext',    text='Type',          command=lambda: self._sort('ext'))
        self._tree.heading('size',   text='Size',        command=lambda: self._sort('size_raw'))
        self._tree.heading('offset', text='Offset',       command=lambda: self._sort('offset_raw'))
        self._tree.heading('status', text='Status',       command=lambda: self._sort('valid'))

        self._tree.column('name',   width=380, anchor='w', stretch=True)
        self._tree.column('ext',    width=60,  anchor='center', stretch=False)
        self._tree.column('size',   width=90,  anchor='e', stretch=False)
        self._tree.column('offset', width=100, anchor='e', stretch=False)
        self._tree.column('status', width=60,  anchor='center', stretch=False)

        vsb = ttk.Scrollbar(main, orient='vertical', command=self._tree.yview)
        self._tree.configure(yscrollcommand=vsb.set)
        self._tree.pack(side='left', fill='both', expand=True)
        vsb.pack(side='right', fill='y')

        self._tree.bind('<<TreeviewSelect>>', self._on_select)

        # Ext-tag colors
        for ext, color in self.EXT_COLORS.items():
            self._tree.tag_configure(f'ext_{ext}', foreground=color)
        self._tree.tag_configure('invalid', foreground='#ef4444')
        self._tree.tag_configure('external', foreground='#f59e0b')  # yellow = external

        # ── Status Bar ──
        statusbar = tk.Frame(self, bg='#111', padx=10, pady=4)
        statusbar.pack(fill='x', side='bottom')
        self._status_label = tk.Label(statusbar, text="",
            bg='#111', fg='#555', font=('Consolas', 9), anchor='w')
        self._status_label.pack(fill='x')

    # ── Load File ──────────────────────────────────────────────────────────

    def _open_file(self):
        path = filedialog.askopenfilename(
            title="Open VIV file",
            filetypes=[("VIV Archive", "*.viv *.VIV"), ("All Files", "*.*")])
        if path:
            self._load(path)

    def _on_drop(self, event):
        path = event.data.strip('{}')
        self._load(path)

    def _load(self, path):
        try:
            with open(path, 'rb') as f:
                data = f.read()
            meta, entries = detect_and_parse(data)
        except Exception as e:
            messagebox.showerror("Error", str(e))
            return

        self._viv_data  = data
        self._viv_path  = path
        # _idx as a stable, unique key for the Treeview iid
        for i, e in enumerate(entries):
            e['_idx'] = i
        self._all_entries = entries
        self._meta       = meta

        # Ext list for dropdown
        exts = sorted(set(
            os.path.splitext(e['name'])[1].lstrip('.').lower()
            for e in entries if '.' in e['name']
        ))
        self._ext_combo['values'] = ['All'] + exts
        self._ext_var.set('All')
        self._filter_var.set('')

        # Info Bar
        n_invalid = sum(1 for e in entries if not e['valid'] and not e.get('external'))
        n_external = sum(1 for e in entries if e.get('external'))
        fmt = meta.get('format', '?')
        info = (f"{os.path.basename(path)}  │  {fmt}  │  "
                f"{len(entries)} Files  │  "
                f"{fmt_size(len(data))}"
                + (f"  │  ⚠ {n_invalid} invalid entries" if n_invalid else "")
                + (f"  │  ⇗ {n_external} external" if n_external else ""))
        self._info_label.config(text=info, fg='#aaa')

        self._btn_extract_all.config(state='normal')
        self._refresh_list()

    # ── Populate Treeview ────────────────────────────────────────────────────

    def _refresh_list(self):
        q   = self._filter_var.get().lower()
        ext = self._ext_var.get()

        filtered = []
        for e in self._all_entries:
            name = e['name']
            e_ext = os.path.splitext(name)[1].lstrip('.').lower()
            if q and q not in name.lower():
                continue
            if ext != 'All' and e_ext != ext:
                continue
            filtered.append(e)

        # Sorting
        rev = self._sort_rev
        col = self._sort_col
        if col in ('size_raw', 'offset_raw'):
            key = 'size' if col == 'size_raw' else 'offset'
            filtered.sort(key=lambda e: e[key], reverse=rev)
        elif col == 'valid':
            filtered.sort(key=lambda e: e['valid'], reverse=not rev)
        elif col == 'ext':
            filtered.sort(key=lambda e: os.path.splitext(e['name'])[1].lower(), reverse=rev)
        else:
            filtered.sort(key=lambda e: e['name'].lower(), reverse=rev)

        # Clear and repopulate tree view
        for item in self._tree.get_children():
            self._tree.delete(item)

        for idx, e in enumerate(filtered):
            ext_tag = os.path.splitext(e['name'])[1].lstrip('.').lower()
            if e.get('external'):
                tag    = 'external'
                status = 'E'
            elif not e['valid']:
                tag    = 'invalid'
                status = 'X'
            else:
                tag    = f'ext_{ext_tag}' if ext_tag in self.EXT_COLORS else ''
                status = '✔'
            self._tree.insert('', 'end',
                iid=str(e['_idx']),
                values=(
                    e['name'],
                    ext_tag.upper() if ext_tag else '—',
                    fmt_size(e['size']),
                    f"0x{e['offset']:06X}",
                    status,
                ),
                tags=(tag,))

        self._update_status(len(filtered))

    def _sort(self, col):
        if self._sort_col == col:
            self._sort_rev = not self._sort_rev
        else:
            self._sort_col = col
            self._sort_rev = False
        self._refresh_list()

    def _on_select(self, _event=None):
        sel = self._tree.selection()
        self._btn_extract_sel.config(state='normal' if sel else 'disabled')
        self._update_status()

    def _update_status(self, visible=None):
        if visible is None:
            visible = len(self._tree.get_children())
        sel = self._tree.selection()  # iids = str(_idx)
        idx_map = {str(e['_idx']): e for e in self._all_entries}
        sel_size = sum(idx_map[iid]['size'] for iid in sel if iid in idx_map)
        msg = f"{visible} Entries visible"
        if sel:
            msg += f"  │  {len(sel)} selected ({fmt_size(sel_size)})"
        self._status_label.config(text=msg)

    # ── Extract ──────────────────────────────────────────────────────────

    def _extract(self, selected_only=False):
        if not self._viv_data:
            return

        out_dir = filedialog.askdirectory(
            title="Select output folder",
            initialdir=os.path.dirname(self._viv_path))
        if not out_dir:
            return

        if selected_only:
            sel_iids = set(self._tree.selection())
            entries  = [e for e in self._all_entries if str(e['_idx']) in sel_iids]
        else:
            entries = self._all_entries

        ok = errors = skipped = 0
        log = []
        for e in entries:
            name   = e['name']
            offset = e['offset']
            size   = e['size']
            if e.get('external'):
                log.append(f"EXTERNAL  {name}  (located in E:\\DATA\\PAUSE or a similar path)")
                skipped += 1
                continue
            if not e['valid']:
                log.append(f"ERROR  {name}  (offset+size outside the file)")
                errors += 1
                continue
            dest = os.path.join(out_dir, name)
            parent = os.path.dirname(dest)
            if parent:
                os.makedirs(parent, exist_ok=True)
            try:
                with open(dest, 'wb') as f:
                    f.write(self._viv_data[offset:offset+size])
                ok += 1
            except Exception as ex:
                log.append(f"ERROR  {name}: {ex}")
                errors += 1

        summary = f"Done: {ok} exported"
        if skipped:  summary += f", {skipped} external (not in file)"
        if errors:   summary += f", {errors} errors"
        summary += f"\n→ {out_dir}"
        if log:
            summary += "\n\nError details:\n" + "\n".join(log[:20])
            if len(log) > 20:
                summary += f"\n... ({len(log)-20} more)"

        messagebox.showinfo("Export complete", summary)


# ─── Main ────────────────────────────────────────────────────────────────────

if __name__ == '__main__':
    app = VivExtractorApp()
    # File passed as a command-line argument
    if len(sys.argv) > 1 and os.path.isfile(sys.argv[1]):
        app.after(100, lambda: app._load(sys.argv[1]))
    app.mainloop()
