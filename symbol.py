#!/usr/bin/env python3
"""
Symbol Editor — Tkinter GUI for creating schematic symbols.

Saves symbols as JSON (symbol.json) within a libman library cell view.
Symbols created here are consumed by sch.py for schematic editing.

Keyboard shortcuts:
    w            — line tool
    r            — rectangle tool
    g            — triangle tool
    c            — circle tool
    a            — arc tool
    n / t        — text tool
    p            — port dialog
    d / Delete   — delete selected
    Ctrl+C       — copy (duplicate) selected
    m            — move mode: items follow cursor, click to place
    h            — flip selected horizontally
    v            — flip selected vertically
    u            — undo
    Shift+U      — redo
    + / =        — zoom in
    -            — zoom out
    Arrow keys   — pan canvas
    Escape       — commit in-progress drawing (if ≥2 pts) or cancel / deselect

Mouse:
    Left-click       — select / place
    Left-drag        — move selected items / rubber-band select
    Shift+click      — toggle item in selection
    Right-drag       — zoom to area
    Right-click      — context menu
    Middle-drag      — pan
    Scroll wheel     — zoom

Usage:
    python symbol.py [symbol.json]
"""

import tkinter as tk
from tkinter import ttk, messagebox, filedialog, simpledialog, colorchooser
import json
import math
import os
import sys
from pathlib import Path

try:
    from PIL import Image, ImageDraw, ImageFont
    PIL_AVAILABLE = True
except ImportError:
    PIL_AVAILABLE = False

# ── Constants ─────────────────────────────────────────────────────────────────

GRID_SIZE = 20
HALF_GRID = GRID_SIZE // 2
CANVAS_W  = 1200
CANVAS_H  = 800
ORIGIN_X  = CANVAS_W // 2
ORIGIN_Y  = CANVAS_H // 2

# ── Data Classes ──────────────────────────────────────────────────────────────

class SymPort:
    """A named connection port on the symbol."""
    _next_id = 0

    def __init__(self, name, x, y, direction='input',
                 label_dx=None, label_dy=None, global_net=False,
                 label_anchor=None, label_angle=0):
        self.uid = SymPort._next_id; SymPort._next_id += 1
        self.name      = name
        self.x         = x
        self.y         = y
        self.direction = direction   # input | output | inputOutput
        # Default label placement: inputs label right, outputs/io label left
        if label_dx is None:
            label_dx = HALF_GRID if direction == 'input' else -HALF_GRID
        if label_dy is None:
            label_dy = 0
        if label_anchor is None:
            label_anchor = 'w' if (label_dx or 0) >= 0 else 'e'
        self.label_dx  = label_dx
        self.label_dy  = label_dy
        self.label_anchor = str(label_anchor).lower()
        self.label_angle = int(label_angle or 0)
        self.global_net = bool(global_net)
        self.canvas_items = []
        self.label_item   = None

    def to_dict(self):
        return {
            'name': self.name, 'x': self.x, 'y': self.y,
            'direction': self.direction,
            'label_dx': self.label_dx, 'label_dy': self.label_dy,
            'label_anchor': self.label_anchor,
            'label_angle': self.label_angle,
            'global_net': self.global_net,
        }

    @classmethod
    def from_dict(cls, d):
        return cls(d['name'], d['x'], d['y'],
                   d.get('direction', 'input'),
                   d.get('label_dx', 0), d.get('label_dy', -15),
                   d.get('global_net', False),
                   d.get('label_anchor', None),
                   d.get('label_angle', 0))


class SymLine:
    """A polyline (2+ points). smooth=True renders as a B-spline."""
    _next_id = 0

    def __init__(self, points, width=2, smooth=False):
        self.uid = SymLine._next_id; SymLine._next_id += 1
        self.points = list(points)   # list of (x, y) tuples
        self.width  = width
        self.smooth = smooth
        self.canvas_item = None

    def to_dict(self):
        return {'points': self.points, 'width': self.width,
                'smooth': self.smooth}

    @classmethod
    def from_dict(cls, d):
        return cls([tuple(p) for p in d['points']], d.get('width', 2),
                   d.get('smooth', False))


class SymCircle:
    """A circle defined by centre and radius."""
    _next_id = 0

    def __init__(self, cx, cy, r, width=2):
        self.uid = SymCircle._next_id; SymCircle._next_id += 1
        self.cx = cx; self.cy = cy; self.r = r
        self.width = width
        self.canvas_item = None

    def to_dict(self):
        return {'cx': self.cx, 'cy': self.cy, 'r': self.r,
                'width': self.width}

    @classmethod
    def from_dict(cls, d):
        return cls(d['cx'], d['cy'], d['r'], d.get('width', 2))


class SymArc:
    """An arc defined by centre, radius, start angle, and extent (degrees)."""
    _next_id = 0

    def __init__(self, cx, cy, r, start=0, extent=180):
        self.uid = SymArc._next_id; SymArc._next_id += 1
        self.cx = cx; self.cy = cy; self.r = r
        self.start  = start
        self.extent = extent
        self.canvas_item = None

    def to_dict(self):
        return {'cx': self.cx, 'cy': self.cy, 'r': self.r,
                'start': self.start, 'extent': self.extent}

    @classmethod
    def from_dict(cls, d):
        return cls(d['cx'], d['cy'], d['r'],
                   d.get('start', 0), d.get('extent', 180))


class SymText:
    """A text annotation on the symbol body."""
    _next_id = 0

    def __init__(self, x, y, text, font_size=10, bold=False):
        self.uid = SymText._next_id; SymText._next_id += 1
        self.x = x; self.y = y
        self.text = text
        self.font_size = font_size
        self.bold = bool(bold)
        self.canvas_item = None

    def to_dict(self):
        return {'x': self.x, 'y': self.y,
                'text': self.text, 'font_size': self.font_size,
                'bold': self.bold}

    @classmethod
    def from_dict(cls, d):
        return cls(d['x'], d['y'], d['text'], d.get('font_size', 10),
                   d.get('bold', False))


class SymRect:
    """An axis-aligned rectangle defined by two opposite corners."""
    _next_id = 0

    def __init__(self, x1, y1, x2, y2, width=2):
        self.uid = SymRect._next_id; SymRect._next_id += 1
        self.x1 = x1; self.y1 = y1
        self.x2 = x2; self.y2 = y2
        self.width = width
        self.canvas_item = None
        self.handle_items = []

    def to_dict(self):
        return {'x1': self.x1, 'y1': self.y1,
                'x2': self.x2, 'y2': self.y2, 'width': self.width}

    @classmethod
    def from_dict(cls, d):
        return cls(d['x1'], d['y1'], d['x2'], d['y2'], d.get('width', 2))


class SymTriangle:
    """A triangle defined by 3 vertices; can be filled or outline-only."""
    _next_id = 0

    def __init__(self, p1, p2, p3, width=2, filled=False):
        self.uid = SymTriangle._next_id; SymTriangle._next_id += 1
        self.points = [tuple(p1), tuple(p2), tuple(p3)]
        self.width = width
        self.filled = bool(filled)
        self.canvas_item = None
        self.handle_items = []

    def to_dict(self):
        return {
            'points': self.points,
            'width': self.width,
            'filled': self.filled,
        }

    @classmethod
    def from_dict(cls, d):
        pts = d.get('points', [])
        if len(pts) != 3:
            pts = [(0, 0), (GRID_SIZE, 0), (0, GRID_SIZE)]
        return cls(
            tuple(pts[0]), tuple(pts[1]), tuple(pts[2]),
            d.get('width', 2), d.get('filled', False))


class SymBoundary:
    """Bounding box that indicates the extent of the symbol."""
    def __init__(self, x1=-40, y1=-40, x2=40, y2=40):
        self.x1 = x1; self.y1 = y1
        self.x2 = x2; self.y2 = y2
        self.canvas_item   = None
        self.handle_items  = []

    def to_dict(self):
        return {'x1': self.x1, 'y1': self.y1,
                'x2': self.x2, 'y2': self.y2}

    @classmethod
    def from_dict(cls, d):
        return cls(d['x1'], d['y1'], d['x2'], d['y2'])


# ── Symbol Data Container ────────────────────────────────────────────────────

class SymbolData:
    """Holds every element of a symbol."""

    def __init__(self):
        self.name     = 'NewSymbol'
        self.prefix   = 'X'         # default instance-name prefix
        self.lines    = []
        self.circles  = []
        self.arcs     = []
        self.texts    = []
        self.rects    = []
        self.triangles = []
        self.ports    = []
        self.boundary = SymBoundary()
        self.instance_label_dx   = 14
        self.instance_label_dy   = -20
        self.show_instance_label = True
        self.cell_name_anchor_dx = 14
        self.cell_name_anchor_dy = -10   # 0.5 grid units above centre
        self.prop_anchor_dx      = 14
        self.prop_anchor_dy      = 20
        self.show_cell_name      = True
        self.properties = {}        # key → {'range': str, 'visible': bool}

    # ── Serialization ────────────────────────────────────────────────

    @staticmethod
    def _normalize_symbol_dict(data):
        if not isinstance(data, dict):
            return {}, True

        changed = False

        instance_label = data.get('instance_label')
        if not isinstance(instance_label, dict):
            instance_label = {}
            data['instance_label'] = instance_label
            changed = True
        if 'dx' not in instance_label:
            instance_label['dx'] = 14
            changed = True
        if 'dy' not in instance_label:
            instance_label['dy'] = -20
            changed = True
        if 'show' not in instance_label:
            instance_label['show'] = True
            changed = True
        elif not isinstance(instance_label.get('show'), bool):
            instance_label['show'] = bool(instance_label.get('show'))
            changed = True

        cell_label = data.get('cell_label')
        if isinstance(cell_label, dict) and 'show' in cell_label and not isinstance(cell_label.get('show'), bool):
            cell_label['show'] = bool(cell_label.get('show'))
            changed = True

        graphics = data.get('graphics')
        if isinstance(graphics, dict):
            texts = graphics.get('texts')
            if isinstance(texts, list):
                for text in texts:
                    if isinstance(text, dict) and 'bold' not in text:
                        text['bold'] = False
                        changed = True

        ports = data.get('ports')
        if isinstance(ports, list):
            for port in ports:
                if isinstance(port, dict) and 'global_net' not in port:
                    port['global_net'] = False
                    changed = True

        return data, changed

    def to_dict(self):
        return {
            'name':   self.name,
            'prefix': self.prefix,
            'graphics': {
                'lines':   [l.to_dict() for l in self.lines],
                'circles': [c.to_dict() for c in self.circles],
                'arcs':    [a.to_dict() for a in self.arcs],
                'texts':   [t.to_dict() for t in self.texts],
                'rects':   [r.to_dict() for r in self.rects],
                'triangles': [t.to_dict() for t in self.triangles],
            },
            'ports': [p.to_dict() for p in self.ports],
            'boundary': self.boundary.to_dict(),
            'instance_label': {
                'dx': self.instance_label_dx,
                'dy': self.instance_label_dy,
                'show': self.show_instance_label,
            },
            'property_anchor': {
                'dx': self.prop_anchor_dx,
                'dy': self.prop_anchor_dy,
            },
            'cell_label': {
                'dx':   self.cell_name_anchor_dx,
                'dy':   self.cell_name_anchor_dy,
                'show': self.show_cell_name,
            },
            'properties': self.properties,
        }

    @classmethod
    def from_dict(cls, d):
        s = cls()
        s.name   = d.get('name', 'NewSymbol')
        s.prefix = d.get('prefix', 'X')
        g = d.get('graphics', {})
        s.lines   = [SymLine.from_dict(x)   for x in g.get('lines', [])]
        s.circles = [SymCircle.from_dict(x) for x in g.get('circles', [])]
        s.arcs    = [SymArc.from_dict(x)    for x in g.get('arcs', [])]
        s.texts   = [SymText.from_dict(x)   for x in g.get('texts', [])]
        s.rects   = [SymRect.from_dict(x)   for x in g.get('rects', [])]
        s.triangles = [SymTriangle.from_dict(x) for x in g.get('triangles', [])]
        s.ports   = [SymPort.from_dict(x)   for x in d.get('ports', [])]
        bd = d.get('boundary')
        if bd:
            s.boundary = SymBoundary.from_dict(bd)
        il = d.get('instance_label', {})
        s.instance_label_dx = il.get('dx', 14)
        s.instance_label_dy = il.get('dy', -20)
        s.show_instance_label = il.get('show', True)
        pa = d.get('property_anchor', {})
        s.prop_anchor_dx = pa.get('dx', 14)
        s.prop_anchor_dy = pa.get('dy', 20)
        cl = d.get('cell_label', {})
        s.cell_name_anchor_dx = cl.get('dx', 14)
        s.cell_name_anchor_dy = cl.get('dy', 0)
        s.show_cell_name      = cl.get('show', True)
        # Migrate old 'value' key in properties → 'range'
        props = {}
        for k, v in d.get('properties', {}).items():
            if isinstance(v, dict):
                if 'value' in v and 'range' not in v:
                    v = dict(v)
                    v['range'] = v.pop('value')
                props[k] = v
            else:
                props[k] = {'range': str(v), 'visible': False}
        s.properties = props
        return s

    def save_json(self, path):
        data, _ = self._normalize_symbol_dict(self.to_dict())
        with open(path, 'w') as f:
            json.dump(data, f, indent=2)

    @classmethod
    def load_json(cls, path):
        with open(path, 'r') as f:
            raw = json.load(f)
        normalized, changed = cls._normalize_symbol_dict(raw)
        if changed:
            with open(path, 'w') as f:
                json.dump(normalized, f, indent=2)
        return cls.from_dict(normalized)


# ═════════════════════════════════════════════════════════════════════════════
#  Symbol Editor GUI
# ═════════════════════════════════════════════════════════════════════════════

class SymbolEditor:
    """Full-featured Tkinter symbol editor."""

    TOOL_SELECT   = 'select'
    TOOL_LINE     = 'line'
    TOOL_CIRCLE   = 'circle'
    TOOL_ARC      = 'arc'
    TOOL_TEXT     = 'text'
    TOOL_PORT     = 'port'
    TOOL_BBOX     = 'bbox'
    TOOL_INST_LBL = 'inst_label'
    TOOL_PROP_ANC = 'prop_anchor'
    TOOL_CELL_LBL = 'cell_label'
    TOOL_RECT     = 'rect'
    TOOL_TRIANGLE = 'triangle'
    TOOL_SPLINE   = 'spline'

    PORT_COLORS = {
        'input':       '#00aa00',
        'output':      '#aa0000',
        'inputOutput': '#0000aa',
    }

    ZOOM_LEVELS = [0.25, 0.33, 0.5, 0.67, 0.75, 1.0,
                   1.25, 1.5, 2.0, 2.5, 3.0]
    MAX_UNDO = 50

    def __init__(self, master, filepath=None,
                 lib_name=None, cell_name=None, view_name=None):
        self.master   = master
        self.filepath = filepath
        self.lib_name  = lib_name
        self.cell_name = cell_name
        self.view_name = view_name

        self.symbol = SymbolData()
        if (not filepath) and self.cell_name:
            self.symbol.name = self.cell_name
        self.zoom   = 1.0
        self.pan_x  = 0
        self.pan_y  = 0
        self.tool   = self.TOOL_SELECT

        # ── Drawing / placement state ─────────────────────────────
        self._line_pts    = []
        self._circle_ctr  = None
        self._arc_ctr     = None
        self._arc_radius  = None
        self._arc_start   = None
        self._bbox_corner = None
        self._rect_corner = None
        self._triangle_pts = []
        self._spline_pts  = []
        self._ghost_items = []
        self._copy_place_sources = []
        self._copy_place_anchor = None

        # ── Selection ─────────────────────────────────────────────
        self._selected    = set()    # set of (kind, uid) tuples
        self._modified    = False

        # ── Single-object drag (port label, line pt, bbox handle…) ─
        self._drag_target = None
        self._drag_kind   = None
        self._drag_data   = None
        self._drag_save   = None     # pre-drag state for undo

        # ── Multi-selection move (click-drag on selected objects) ──
        self._multi_move_start = None  # (lx, ly) snapped local
        self._multi_move_save  = None  # pre-move state dict
        self._multi_moving     = False

        # ── Move mode (via 'm' key) ──────────────────────────────
        self._move_mode     = False
        self._move_save     = None   # pre-move state dict
        self._move_last_pos = None   # (lx, ly) last cursor position

        # ── Rubber-band rectangle selection ───────────────────────
        self._rubber_start = None    # (sx, sy) screen coords
        self._rubber_rect  = None    # canvas item id

        # ── Right-click drag zoom ─────────────────────────────────
        self._right_drag_start = None
        self._right_drag_rect  = None
        self._right_dragged    = False

        # ── Port placement queue ─────────────────────────────────
        self._port_queue  = []   # list of (name, direction, global_net) pending placement

        # ── Text placement ──────────────────────────────────────
        self._pending_text   = None  # text queued for canvas placement

        # ── Inline canvas editor ─────────────────────────────────
        self._inline_entry  = None   # tk.Entry overlay for inline editing
        self._inline_win_id = None   # canvas window id of overlay

        # ── Undo / Redo ──────────────────────────────────────────
        self._undo_stack = []
        self._redo_stack = []

        # ── Panel refresh guard ──────────────────────────────────
        self._refreshing_panel = False

        # ── Cursor tracking (for key-guard bypass) ──────────────
        self._cursor_on_canvas = False

        # ── Tree-view update guard ──────────────────────────────
        self._tree_updating   = False
        self._tree_refresh_id = None   # after() id for debounced rebuild
        self._port_order_sel_idx = None

        # ── Snap intervals ──────────────────────────────────────
        # Ports snap to a configurable port-snap interval (default HALF_GRID).
        # Non-port geometry uses a separate configurable interval.
        self._geom_snap = GRID_SIZE // 4   # default 1/4 grid
        self._port_snap = HALF_GRID        # default 1/2 grid

        self._build_ui()
        self._bind_events()

        if hasattr(self.master, 'protocol'):
            self.master.protocol('WM_DELETE_WINDOW', self._on_window_close)

        if filepath and os.path.exists(filepath):
            self._load_file(filepath)
        self._redraw_all()

    # ═════════════════════════════════════════════════════════ UI BUILD ════

    def _build_ui(self):
        self.master.title(self._title_str())

        # ── Menu ──────────────────────────────────────────────────
        mbar = tk.Menu(self.master)
        self.master.config(menu=mbar)

        file_menu = tk.Menu(mbar, tearoff=0)
        file_menu.add_command(label='New',        accelerator='Ctrl+N',   command=self._new)
        file_menu.add_command(label='Open…',      accelerator='Ctrl+O',   command=self._open)
        file_menu.add_command(label='Save',       accelerator='Ctrl+S',   command=self._save)
        file_menu.add_command(label='Save As…',   accelerator='Ctrl+Shift+S', command=self._save_as)
        file_menu.add_separator()
        file_menu.add_command(label='Export Preview PNG', command=self._export_preview)
        mbar.add_cascade(label='File', menu=file_menu)

        edit_menu = tk.Menu(mbar, tearoff=0)
        edit_menu.add_command(label='Undo',             accelerator='U',         command=self.undo)
        edit_menu.add_command(label='Redo',             accelerator='Shift+U',   command=self.redo)
        edit_menu.add_separator()
        edit_menu.add_command(label='Delete Selected',  accelerator='D',         command=self._delete_selected)
        edit_menu.add_command(label='Copy',             accelerator='Ctrl+C',    command=self._copy_selected)
        edit_menu.add_command(label='Move',             accelerator='M',         command=self._start_move_mode)
        edit_menu.add_command(label='Flip Horizontal',  accelerator='H',         command=self._flip_h_selected)
        edit_menu.add_command(label='Flip Vertical',    accelerator='V',         command=self._flip_v_selected)
        edit_menu.add_separator()
        edit_menu.add_command(label='Symbol Properties…', command=self._open_symbol_props)
        mbar.add_cascade(label='Edit', menu=edit_menu)

        # ── Toolbar ───────────────────────────────────────────────
        tb = tk.Frame(self.master, bd=1, relief=tk.RAISED)
        tb.pack(side=tk.TOP, fill=tk.X)

        tb_row1 = tk.Frame(tb, pady=2)
        tb_row1.pack(side=tk.TOP, fill=tk.X)
        tb_row2 = tk.Frame(tb, pady=1)
        tb_row2.pack(side=tk.TOP, fill=tk.X)

        self._tool_var = tk.StringVar(value=self.TOOL_SELECT)
        tools_row1 = [
            ('Select',  self.TOOL_SELECT),
            ('Line',    self.TOOL_LINE),
            ('Rect',    self.TOOL_RECT),
            ('Triangle', self.TOOL_TRIANGLE),
            ('Circle',  self.TOOL_CIRCLE),
            ('Arc',     self.TOOL_ARC),
            ('Spline',  self.TOOL_SPLINE),
        ]
        tools_row2 = [
            ('Text',        self.TOOL_TEXT),
            ('Port',        self.TOOL_PORT),
            ('Inst Label',  self.TOOL_INST_LBL),
            ('Prop Anchor', self.TOOL_PROP_ANC),
            ('Cell Lbl',    self.TOOL_CELL_LBL),
        ]
        for label, val in tools_row1:
            tk.Radiobutton(tb_row1, text=label, variable=self._tool_var,
                           value=val, indicatoron=0, padx=6, pady=2,
                           command=self._tool_changed).pack(side=tk.LEFT, padx=1)
        for label, val in tools_row2:
            tk.Radiobutton(tb_row2, text=label, variable=self._tool_var,
                           value=val, indicatoron=0, padx=6, pady=2,
                           command=self._tool_changed).pack(side=tk.LEFT, padx=1)

        # Row 1 right-side action buttons
        tk.Button(tb_row1, text='?', command=self._show_help,
                  relief=tk.GROOVE, padx=6, fg='#1a1aff').pack(side=tk.RIGHT, padx=2)
        tk.Button(tb_row1, text='Zoom Fit', command=self._zoom_fit,
                  relief=tk.GROOVE, padx=6).pack(side=tk.RIGHT, padx=2)
        tk.Button(tb_row1, text='Fit Boundary', command=self._fit_boundary,
                  relief=tk.GROOVE, padx=6).pack(side=tk.RIGHT, padx=2)
        tk.Button(tb_row1, text='Center', command=self._center_symbol,
                  relief=tk.GROOVE, padx=6).pack(side=tk.RIGHT, padx=2)
        tk.Button(tb_row1, text='Regenerate', command=self._regenerate_symbol,
                  bg='#FFF3E0', fg='#E65100',
                  relief=tk.GROOVE, padx=6).pack(side=tk.RIGHT, padx=2)
        tk.Button(tb_row1, text='Save', command=self._save,
                  relief=tk.GROOVE, padx=6).pack(side=tk.RIGHT, padx=2)

        # Row 2 right-side: snap selectors
        _SNAP_OPTIONS = ['1/8 grid', '1/4 grid', '1/2 grid', '1 grid']
        _SNAP_VALUES  = {'1/8 grid': max(1, GRID_SIZE // 8),
                         '1/4 grid': GRID_SIZE // 4,
                         '1/2 grid': GRID_SIZE // 2,
                         '1 grid':   GRID_SIZE}

        # Geometry snap
        self._snap_var = tk.StringVar(value='1/4 grid')
        _snap_cb = ttk.Combobox(tb_row2, textvariable=self._snap_var,
                                values=_SNAP_OPTIONS, state='readonly', width=8)
        _snap_cb.pack(side=tk.RIGHT, padx=2)
        tk.Label(tb_row2, text='Geom snap:').pack(side=tk.RIGHT, padx=(6, 0))
        def _on_snap_changed(evt=None, _m=_SNAP_VALUES):
            self._geom_snap = _m.get(self._snap_var.get(), GRID_SIZE // 4)
        _snap_cb.bind('<<ComboboxSelected>>', _on_snap_changed)

        # Port snap
        self._port_snap_var = tk.StringVar(value='1/2 grid')
        _port_snap_cb = ttk.Combobox(tb_row2, textvariable=self._port_snap_var,
                                     values=_SNAP_OPTIONS, state='readonly', width=8)
        _port_snap_cb.pack(side=tk.RIGHT, padx=2)
        tk.Label(tb_row2, text='Port snap:').pack(side=tk.RIGHT, padx=(6, 0))
        def _on_port_snap_changed(evt=None, _m=_SNAP_VALUES):
            self._port_snap = _m.get(self._port_snap_var.get(), HALF_GRID)
        _port_snap_cb.bind('<<ComboboxSelected>>', _on_port_snap_changed)

        # ── Status bar (pack BEFORE body so it stays at bottom) ───
        self.status_var = tk.StringVar(value='Ready')
        tk.Label(self.master, textvariable=self.status_var, anchor=tk.W,
                 relief=tk.SUNKEN, bd=1, padx=4).pack(side=tk.BOTTOM, fill=tk.X)

        # ── Main body (PanedWindow gives a draggable sash) ───────
        body = tk.PanedWindow(self.master, orient=tk.HORIZONTAL,
                              sashrelief=tk.RAISED, sashwidth=5, bd=0)
        body.pack(fill=tk.BOTH, expand=True)

        # ── Left panel (properties column) ───────────────────────
        self._left_panel = tk.Frame(body, bd=1, relief=tk.SUNKEN)
        body.add(self._left_panel, width=320, minsize=140, stretch='never')
        self._build_props_panel()

        # ── Canvas ────────────────────────────────────────────────
        cf = tk.Frame(body)
        body.add(cf, minsize=200, stretch='always')

        self.canvas = tk.Canvas(cf, bg='white', width=CANVAS_W, height=CANVAS_H,
                                highlightthickness=0)
        self.canvas.pack(fill=tk.BOTH, expand=True)

        # ── Right panel (object tree) ─────────────────────────────
        self._right_panel = tk.Frame(body, bd=1, relief=tk.SUNKEN)
        body.add(self._right_panel, width=200, minsize=60, stretch='never')
        self._build_tree_panel()

    # ── Left panel construction ───────────────────────────────────────────

    def _build_props_panel(self):
        """Build the left-side properties panel contents."""
        parent = self._left_panel

        # ── Symbol name / prefix ─────────────────────────────────
        sym_lf = tk.LabelFrame(parent, text='Symbol', padx=6, pady=4)
        sym_lf.pack(fill=tk.X, padx=4, pady=(4, 2))

        tk.Label(sym_lf, text='Name:').grid(row=0, column=0, sticky=tk.W, pady=2)
        self._name_var = tk.StringVar(value=self.symbol.name)
        name_ent = tk.Entry(sym_lf, textvariable=self._name_var, width=18)
        name_ent.grid(row=0, column=1, padx=4, pady=2, sticky=tk.EW)

        tk.Label(sym_lf, text='Prefix:').grid(row=1, column=0, sticky=tk.W, pady=2)
        self._prefix_var = tk.StringVar(value=self.symbol.prefix)
        prefix_ent = tk.Entry(sym_lf, textvariable=self._prefix_var, width=18)
        prefix_ent.grid(row=1, column=1, padx=4, pady=2, sticky=tk.EW)

        sym_lf.columnconfigure(1, weight=1)

        # Apply on focus-out / Return
        for ent in (name_ent, prefix_ent):
            ent.bind('<FocusOut>', self._on_name_prefix_apply)
            ent.bind('<Return>',  self._on_name_prefix_apply)

        # Show instance label toggle
        tk.Label(sym_lf, text='Show instance label:').grid(
            row=2, column=0, sticky=tk.W, pady=2)
        self._show_instance_label_var = tk.BooleanVar(
            value=self.symbol.show_instance_label)
        tk.Checkbutton(sym_lf, variable=self._show_instance_label_var,
                       command=self._on_show_instance_label_toggle).grid(
            row=2, column=1, sticky=tk.W, pady=2)

        # Show cell name toggle
        tk.Label(sym_lf, text='Show cell name:').grid(
            row=3, column=0, sticky=tk.W, pady=2)
        self._show_cell_name_var = tk.BooleanVar(
            value=self.symbol.show_cell_name)
        tk.Checkbutton(sym_lf, variable=self._show_cell_name_var,
                       command=self._on_show_cell_name_toggle).grid(
            row=3, column=1, sticky=tk.W, pady=2)

        # ── Properties ───────────────────────────────────────────
        prop_lf = tk.LabelFrame(parent, text='Properties', padx=6, pady=4)
        prop_lf.pack(fill=tk.BOTH, expand=True, padx=4, pady=2)

        # Scrollable area
        canvas_frame = tk.Frame(prop_lf)
        canvas_frame.pack(fill=tk.BOTH, expand=True)
        self._prop_canvas = tk.Canvas(canvas_frame, highlightthickness=0)
        prop_sb = tk.Scrollbar(canvas_frame, orient=tk.VERTICAL,
                               command=self._prop_canvas.yview)
        self._prop_inner = tk.Frame(self._prop_canvas)
        self._prop_inner.bind(
            '<Configure>',
            lambda e: self._prop_canvas.configure(
                scrollregion=self._prop_canvas.bbox('all')))
        self._prop_canvas.create_window((0, 0), window=self._prop_inner,
                                        anchor=tk.NW)
        self._prop_canvas.configure(yscrollcommand=prop_sb.set)
        self._prop_canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        prop_sb.pack(side=tk.RIGHT, fill=tk.Y)

        self._prop_rows = []  # list of (key_var, val_var, vis_var)

        # Buttons
        btn_frame = tk.Frame(prop_lf)
        btn_frame.pack(fill=tk.X, pady=(4, 0))
        tk.Button(btn_frame, text='+ Add', command=self._add_property_row,
                  relief=tk.GROOVE, padx=4).pack(side=tk.LEFT, padx=2)
        tk.Button(btn_frame, text='Apply', command=self._apply_props_from_panel,
                  relief=tk.GROOVE, padx=4).pack(side=tk.LEFT, padx=2)

        self._refresh_props_panel()

    def _on_name_prefix_apply(self, event=None):
        """Apply name/prefix from the left-panel entries."""
        if self._refreshing_panel:
            return
        new_name   = self._name_var.get().strip() or 'NewSymbol'
        new_prefix = self._prefix_var.get().strip() or 'X'
        if new_name != self.symbol.name or new_prefix != self.symbol.prefix:
            self.symbol.name   = new_name
            self.symbol.prefix = new_prefix
            self._modified = True
            self.master.title(self._title_str())

    def _on_show_cell_name_toggle(self, event=None):
        """Apply show_cell_name checkbox from the left panel."""
        if self._refreshing_panel:
            return
        self._snapshot()
        self.symbol.show_cell_name = bool(self._show_cell_name_var.get())
        self._modified = True
        self._redraw_all()

    def _on_show_instance_label_toggle(self, event=None):
        """Apply show_instance_label checkbox from the left panel."""
        if self._refreshing_panel:
            return
        self._snapshot()
        self.symbol.show_instance_label = bool(self._show_instance_label_var.get())
        if not self.symbol.show_instance_label:
            self._selected.discard(('inst_label', 0))
        self._modified = True
        self._redraw_all()

    def _refresh_props_panel(self):
        """Refresh the properties panel to match self.symbol."""
        self._refreshing_panel = True
        self._name_var.set(self.symbol.name)
        self._prefix_var.set(self.symbol.prefix)
        if hasattr(self, '_show_instance_label_var'):
            self._show_instance_label_var.set(self.symbol.show_instance_label)
        if hasattr(self, '_show_cell_name_var'):
            self._show_cell_name_var.set(self.symbol.show_cell_name)

        # Clear existing rows
        for w in self._prop_inner.winfo_children():
            w.destroy()
        self._prop_rows = []

        # Headers
        f8b = ('Arial', 8, 'bold')
        for col, (lbl, w) in enumerate([
                ('Property', 10), ('Range', 4), ('Min', 5),
                ('Nom', 5), ('Max', 5), ('Visible', 5)]):
            tk.Label(self._prop_inner, text=lbl, font=f8b, width=w).grid(
                row=0, column=col, padx=1, pady=1)

        # Populate from model
        for key, pdata in self.symbol.properties.items():
            if isinstance(pdata, dict):
                use_range = pdata.get('use_range', False)
                nom  = pdata.get('nom',  pdata.get('range', pdata.get('value', '')))
                min_ = pdata.get('min', '')
                max_ = pdata.get('max', '')
                vis  = pdata.get('visible', False)
            else:
                use_range, nom, min_, max_, vis = False, str(pdata), '', '', False
            self._add_prop_row_widgets(key, use_range, min_, nom, max_, vis)

        self._refreshing_panel = False

    def _add_prop_row_widgets(self, key='', use_range=False,
                              min_='', nom='', max_='', visible=False):
        r = len(self._prop_rows) + 1
        f8 = ('Arial', 8)
        k_var   = tk.StringVar(value=key)
        rng_var = tk.BooleanVar(value=use_range)
        min_var = tk.StringVar(value=min_)
        nom_var = tk.StringVar(value=nom)
        max_var = tk.StringVar(value=max_)
        vis_var = tk.BooleanVar(value=visible)

        min_ent = tk.Entry(self._prop_inner, textvariable=min_var,
                           width=5, font=f8)
        max_ent = tk.Entry(self._prop_inner, textvariable=max_var,
                           width=5, font=f8)

        def _toggle_range(*_):
            st = tk.NORMAL if rng_var.get() else tk.DISABLED
            min_ent.config(state=st)
            max_ent.config(state=st)
        rng_var.trace_add('write', _toggle_range)

        tk.Entry(self._prop_inner, textvariable=k_var,
                 width=8, font=f8).grid(row=r, column=0, padx=1, pady=1)
        tk.Checkbutton(self._prop_inner, variable=rng_var,
                       font=f8).grid(row=r, column=1, padx=1)
        min_ent.grid(row=r, column=2, padx=1, pady=1)
        tk.Entry(self._prop_inner, textvariable=nom_var,
                 width=5, font=f8).grid(row=r, column=3, padx=1, pady=1)
        max_ent.grid(row=r, column=4, padx=1, pady=1)
        tk.Checkbutton(self._prop_inner, variable=vis_var).grid(
            row=r, column=5, padx=1)

        _toggle_range()  # set initial enabled state

        def remove():
            k_var.set('')
            nom_var.set('')
            self._apply_props_from_panel()
            self._refresh_props_panel()

        tk.Button(self._prop_inner, text='✕', command=remove, width=2,
                  fg='red', font=f8).grid(row=r, column=6, padx=1)
        self._prop_rows.append((k_var, rng_var, min_var, nom_var, max_var, vis_var))

    def _add_property_row(self):
        self._add_prop_row_widgets()

    def _apply_props_from_panel(self):
        """Collect properties from panel entries into self.symbol."""
        new_props = {}
        for k_var, rng_var, min_var, nom_var, max_var, vis_var in self._prop_rows:
            k = k_var.get().strip()
            if k:
                new_props[k] = {
                    'use_range': rng_var.get(),
                    'nom':       nom_var.get(),
                    'min':       min_var.get(),
                    'max':       max_var.get(),
                    'visible':   vis_var.get(),
                }
        self.symbol.properties = new_props
        self._modified = True

    # ── Title ─────────────────────────────────────────────────────────────

    def _title_str(self):
        if self.lib_name and self.cell_name and self.view_name:
            return f'{self.lib_name} / {self.cell_name} / {self.view_name}'
        if self.cell_name:
            return f'Symbol Editor — {self.cell_name}'
        if self.filepath:
            return f'Symbol Editor — {os.path.basename(os.path.dirname(self.filepath))}'
        return 'Symbol Editor'

    # ═══════════════════════════════════════════════════════ KEY BINDINGS ══

    def _bind_events(self):
        c = self.canvas

        # Canvas mouse events
        c.bind('<Button-1>',        self._on_click)
        c.bind('<B1-Motion>',       self._on_drag)
        c.bind('<ButtonRelease-1>', self._on_release)
        c.bind('<Motion>',          self._on_motion)
        c.bind('<Double-Button-1>', self._on_double_click)

        # Right-click: context menu or drag-zoom
        c.bind('<Button-3>',        self._on_right_press)
        c.bind('<B3-Motion>',       self._on_right_drag)
        c.bind('<ButtonRelease-3>', self._on_right_release)

        # Scroll / zoom (mouse wheel)
        c.bind('<MouseWheel>',      self._on_scroll)
        c.bind('<Button-4>',        self._on_scroll)
        c.bind('<Button-5>',        self._on_scroll)

        # ── Middle-button pan
        c.bind('<Button-2>',        self._pan_start)
        c.bind('<B2-Motion>',       self._pan_move)

        # Redraw when canvas first gets real dimensions (fixes grid on startup)
        c.bind('<Configure>', lambda e: self._redraw_all())

        # Track whether the mouse cursor is over the canvas
        c.bind('<Enter>', self._on_canvas_enter)
        c.bind('<Leave>', self._on_canvas_leave)

        # File shortcuts (always active)
        self.master.bind('<Control-n>', lambda e: self._new())
        self.master.bind('<Control-o>', lambda e: self._open())
        self.master.bind('<Control-s>', lambda e: self._save())
        self.master.bind('<Control-S>', lambda e: self._save_as())
        self.master.bind('<Escape>',    lambda e: self._esc_pressed())

        # Guarded shortcuts (disabled when typing in Entry/Text widgets)
        guarded = [
            ('<Delete>',    self._delete_selected),
            ('<BackSpace>', self._delete_selected),
            ('d',           self._delete_selected),
            ('u',           self.undo),
            ('U',           self.redo),
            ('m',           self._start_move_mode),
            ('h',           self._flip_h_selected),
            ('v',           self._flip_v_selected),
            ('p',           self._open_port_dialog),
            # Tool shortcuts
            ('w',           lambda: self._set_tool(self.TOOL_LINE)),
            ('r',           lambda: self._set_tool(self.TOOL_RECT)),
            ('g',           lambda: self._set_tool(self.TOOL_TRIANGLE)),
            ('c',           lambda: self._set_tool(self.TOOL_CIRCLE)),
            ('a',           lambda: self._set_tool(self.TOOL_ARC)),
            ('n',           lambda: self._set_tool(self.TOOL_TEXT)),
            ('t',           lambda: self._set_tool(self.TOOL_TEXT)),
            ('<plus>',      self._zoom_in_key),
            ('<equal>',     self._zoom_in_key),
            ('<minus>',     self._zoom_out_key),
        ]
        for key, fn in guarded:
            self.master.bind(key, self._key_guard(fn))

        # Arrow keys: pan whenever cursor is over canvas.
        # bind_all ensures this works regardless of focused widget.
        self.master.bind_all('<Left>',  self._on_arrow_pan, add='+')
        self.master.bind_all('<Right>', self._on_arrow_pan, add='+')
        self.master.bind_all('<Up>',    self._on_arrow_pan, add='+')
        self.master.bind_all('<Down>',  self._on_arrow_pan, add='+')
        # Copy shortcut (Ctrl+C, always active)
        self.master.bind('<Control-c>', lambda e: self._copy_selected())

    def _on_arrow_pan(self, event):
        """Pan with arrow keys whenever the mouse cursor is over canvas."""
        if not self._cursor_on_canvas:
            return
        if event.keysym == 'Left':
            self._pan_by(40, 0)
        elif event.keysym == 'Right':
            self._pan_by(-40, 0)
        elif event.keysym == 'Up':
            self._pan_by(0, 40)
        elif event.keysym == 'Down':
            self._pan_by(0, -40)
        return 'break'

    def _on_canvas_enter(self, _event=None):
        """Mark canvas hover and ensure arrow keys affect canvas, not snap selectors."""
        self._cursor_on_canvas = True
        w = self.master.focus_get()
        if isinstance(w, ttk.Combobox):
            self.canvas.focus_set()

    def _on_canvas_leave(self, _event=None):
        """Mark cursor leaving canvas area."""
        self._cursor_on_canvas = False

    def _key_guard(self, fn):
        """Wrap a key handler to ignore when focus is in an Entry/Text,
        UNLESS the mouse cursor is currently over the editing canvas."""
        def wrapper(event=None):
            if not self._cursor_on_canvas:
                w = self.master.focus_get()
                if isinstance(w, (tk.Entry, tk.Text, ttk.Entry)):
                    return
            return fn()
        return wrapper

    def _show_help(self):
        """Open a non-modal help dialog showing keyboard shortcuts and usage."""
        win = tk.Toplevel(self.master)
        win.title('Symbol Editor — Help')
        win.resizable(True, True)

        HELP_TEXT = """\
SYMBOL EDITOR — KEYBOARD SHORTCUTS & USAGE
═══════════════════════════════════════════

MOUSE
──────────────────────────────────────────
  Left-click            Select / place object
  Left-click + drag     Rubber-band select (on empty canvas)
  Shift + click         Add / remove from selection
  Double-click          Edit object (open properties dialog)
  Middle-click + drag   Pan canvas
  Right-click + drag    Zoom to rectangle
  Scroll wheel          Zoom in / out

FILE
──────────────────────────────────────────
  Ctrl+N                New symbol
  Ctrl+O                Open symbol file
  Ctrl+S                Save
  Ctrl+Shift+S          Save As

EDITING
──────────────────────────────────────────
  Del / Backspace / D   Delete selected objects
  U                     Undo
  Shift+U               Redo
  Ctrl+C                Copy selected
  M                     Move mode (selected objects follow cursor;
                          click to commit, Escape to cancel)
  H                     Flip selected horizontally
  V                     Flip selected vertically
  P                     Edit port (opens port dialog for selected port)
  Escape                Cancel current tool / action, return to Select

TOOL SHORTCUTS
──────────────────────────────────────────
  W                     Line tool
  R                     Rectangle tool
    G                     Triangle tool
  C                     Circle tool
  A                     Arc tool
  N  or  T              Text tool
    (toolbar buttons)     Select, Triangle, Spline, Port, Inst Label,
                          Prop Anchor, Cell Lbl, Bbox

VIEW
──────────────────────────────────────────
  +  /  =               Zoom in
  -                     Zoom out
  Arrow keys            Pan canvas
  Zoom Fit button       Fit all objects in view
  Fit Boundary button   Fit the boundary box in view
  Center button         Center the symbol origin

TOOL USAGE NOTES
──────────────────────────────────────────
  Line / Spline   Click to add vertices.  Double-click to finish.
                  Escape discards an in-progress segment.
  Circle / Rect   Click once for first corner/centre, again to finish.
    Triangle        Click three vertices to place; drag any vertex to reshape.
  Arc             Click three points: start, end, then a point on the arc.
  Port            Snaps to half-grid.  Double-click to edit name/direction.
  Bbox            Sets the component boundary; drag corners to resize.
  Inst Label      Click to place the instance-name anchor.
  Prop Anchor     Click to place the property-text anchor.
  Cell Lbl        Click to place the cell-name anchor.

SNAP SETTINGS  (toolbar dropdowns)
──────────────────────────────────────────
  Geom snap       Snap interval for lines, shapes, and text.
  Port snap       Snap interval for port terminals (typically ≥ 1 grid).
"""

        frame = tk.Frame(win)
        frame.pack(fill=tk.BOTH, expand=True, padx=8, pady=8)

        sb = tk.Scrollbar(frame, orient=tk.VERTICAL)
        sb.pack(side=tk.RIGHT, fill=tk.Y)

        txt = tk.Text(frame, wrap=tk.NONE, font=('Courier', 10),
                      yscrollcommand=sb.set, relief=tk.FLAT,
                      bg=win.cget('bg'), cursor='arrow',
                      width=60, height=38)
        txt.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        sb.config(command=txt.yview)

        txt.insert('1.0', HELP_TEXT)
        txt.config(state=tk.DISABLED)

        xsb = tk.Scrollbar(win, orient=tk.HORIZONTAL, command=txt.xview)
        xsb.pack(side=tk.BOTTOM, fill=tk.X)
        txt.config(xscrollcommand=xsb.set)

        tk.Button(win, text='Close', command=win.destroy,
                  relief=tk.GROOVE, padx=12).pack(pady=(0, 8))

        win.bind('<Escape>', lambda e: win.destroy())
        win.update_idletasks()
        # Centre over parent
        pw, ph = self.master.winfo_width(), self.master.winfo_height()
        px, py = self.master.winfo_rootx(), self.master.winfo_rooty()
        ww, wh = win.winfo_reqwidth(), win.winfo_reqheight()
        win.geometry(f'+{px + (pw - ww)//2}+{py + (ph - wh)//2}')

    # ═══════════════════════════════════════════════════════ UNDO / REDO ══

    def _snapshot(self):
        """Save the current symbol state for undo (call BEFORE mutation)."""
        state = self.symbol.to_dict()
        self._undo_stack.append(state)
        if len(self._undo_stack) > self.MAX_UNDO:
            self._undo_stack.pop(0)
        self._redo_stack.clear()

    def _snapshot_from_dict(self, state_dict):
        """Push a specific pre-computed state dict to the undo stack."""
        self._undo_stack.append(state_dict)
        if len(self._undo_stack) > self.MAX_UNDO:
            self._undo_stack.pop(0)
        self._redo_stack.clear()

    def undo(self):
        if not self._undo_stack:
            self.status_var.set('Nothing to undo')
            return
        self._redo_stack.append(self.symbol.to_dict())
        state = self._undo_stack.pop()
        self.symbol = SymbolData.from_dict(state)
        self._selected.clear()
        self._cancel_active_modes()
        self._modified = True
        self._refresh_props_panel()
        self._redraw_all()
        self.status_var.set('Undo')

    def redo(self):
        if not self._redo_stack:
            self.status_var.set('Nothing to redo')
            return
        self._undo_stack.append(self.symbol.to_dict())
        state = self._redo_stack.pop()
        self.symbol = SymbolData.from_dict(state)
        self._selected.clear()
        self._cancel_active_modes()
        self._modified = True
        self._refresh_props_panel()
        self._redraw_all()
        self.status_var.set('Redo')

    def _cancel_active_modes(self):
        """Reset all interactive modes without triggering full cancel logic."""
        self._move_mode = False
        self._move_save = None
        self._move_last_pos = None
        self._multi_move_start = None
        self._multi_move_save = None
        self._multi_moving = False
        self._rubber_start = None
        if self._rubber_rect:
            self.canvas.delete(self._rubber_rect)
            self._rubber_rect = None
        self._drag_target = None
        self._drag_kind = None
        self._drag_data = None
        self._drag_save = None

    # ── Coordinate transforms ─────────────────────────────────────────────

    def _to_screen(self, lx, ly):
        sx = (lx * self.zoom) + ORIGIN_X + self.pan_x
        sy = -(ly * self.zoom) + ORIGIN_Y + self.pan_y
        return sx, sy

    def _to_local(self, sx, sy):
        lx = (sx - ORIGIN_X - self.pan_x) / self.zoom
        ly = -(sy - ORIGIN_Y - self.pan_y) / self.zoom
        return lx, ly

    def _active_snap_screen(self, sx, sy):
        """Use port snap if any selected object is a port terminal, else geom snap."""
        if any(k == 'port' for k, _ in self._selected):
            return self._snap_screen(sx, sy)
        return self._snap_geom_screen(sx, sy)

    def _snap(self, val):
        """Snap to the port grid (configurable, default = HALF_GRID)."""
        g = self._port_snap
        return round(val / g) * g

    def _snap_pt(self, lx, ly):
        return self._snap(lx), self._snap(ly)

    def _snap_screen(self, sx, sy):
        """Snap a screen point to the port snap interval."""
        lx, ly = self._to_local(sx, sy)
        return self._snap_pt(lx, ly)

    def _snap_geom(self, val):
        """Snap to the configurable geometry grid interval."""
        g = self._geom_snap
        return round(val / g) * g

    def _snap_geom_pt(self, lx, ly):
        return self._snap_geom(lx), self._snap_geom(ly)

    def _snap_geom_screen(self, sx, sy):
        """Snap a screen point to the geometry grid interval."""
        lx, ly = self._to_local(sx, sy)
        return self._snap_geom_pt(lx, ly)

    # ── Tool switching ────────────────────────────────────────────────────

    def _tool_changed(self):
        self._cancel_tool()
        new_tool = self._tool_var.get()
        if new_tool == self.TOOL_PORT:
            # Reset radio to select; open dialog instead of raw tool mode
            self._tool_var.set(self.TOOL_SELECT)
            self.tool = self.TOOL_SELECT
            self._open_port_dialog()
            return
        if new_tool == self.TOOL_TEXT:
            # Ask for text up-front; then let user click canvas to place
            self._tool_var.set(self.TOOL_SELECT)
            self.tool = self.TOOL_SELECT
            text = simpledialog.askstring('Place Text', 'Enter text:',
                                          parent=self.master)
            if text and text.strip():
                self._pending_text = text.strip()
                self.tool = self.TOOL_TEXT
                self._tool_var.set(self.TOOL_TEXT)
                self.status_var.set(
                    f'Click canvas to place "{self._pending_text}"')
            return
        self.tool = new_tool
        self.status_var.set(f'Tool: {self.tool}')

    def _cancel_tool(self):
        """Cancel any in-progress placement or mode."""
        # Cancel move mode and restore state
        if self._move_mode and self._move_save:
            self.symbol = SymbolData.from_dict(self._move_save)
            self._move_mode = False
            self._move_save = None
            self._move_last_pos = None
            self._selected.clear()
            self._refresh_props_panel()
            self._redraw_all()
            self.status_var.set('Move cancelled')
            return

        # Cancel rubber band
        if self._rubber_start:
            self._rubber_start = None
            if self._rubber_rect:
                self.canvas.delete(self._rubber_rect)
                self._rubber_rect = None
            return

        # Cancel placement tools
        self._line_pts    = []
        self._circle_ctr  = None
        self._arc_ctr     = None
        self._arc_radius  = None
        self._arc_start   = None
        self._bbox_corner = None
        self._rect_corner = None
        self._triangle_pts = []
        self._spline_pts  = []
        self._port_queue  = []
        self._pending_text = None
        self._copy_place_sources = []
        self._copy_place_anchor = None
        self._destroy_inline_entry()
        self._clear_ghosts()

        # Deselect
        self._selected.clear()
        self._redraw_all()
        self.tool = self._tool_var.get()

    def _clear_ghosts(self):
        for item in self._ghost_items:
            self.canvas.delete(item)
        self._ghost_items.clear()

    def _draw_line_in_progress(self):
        """Draw committed vertices of the polyline being placed."""
        if self.tool != self.TOOL_LINE or len(self._line_pts) < 1:
            return
        # Dot on each committed point
        for px, py in self._line_pts:
            sx, sy = self._to_screen(px, py)
            self.canvas.create_oval(sx - 3, sy - 3, sx + 3, sy + 3,
                                    fill='#2244cc', outline='', tags='in_progress')
        # Solid segments between committed points
        if len(self._line_pts) >= 2:
            coords = []
            for px, py in self._line_pts:
                sx, sy = self._to_screen(px, py)
                coords.extend([sx, sy])
            self.canvas.create_line(*coords, fill='#2244cc', width=1.5,
                                    capstyle=tk.PROJECTING,
                                    joinstyle=tk.MITER,
                                    tags='in_progress')

    def _draw_spline_in_progress(self):
        """Draw committed vertices of the spline being placed."""
        if self.tool != self.TOOL_SPLINE or len(self._spline_pts) < 1:
            return
        for px, py in self._spline_pts:
            sx, sy = self._to_screen(px, py)
            self.canvas.create_oval(sx - 3, sy - 3, sx + 3, sy + 3,
                                    fill='#884400', outline='', tags='in_progress')
        if len(self._spline_pts) >= 2:
            coords = []
            for px, py in self._spline_pts:
                sx, sy = self._to_screen(px, py)
                coords.extend([sx, sy])
            self.canvas.create_line(*coords, fill='#884400', width=1.5,
                                    smooth=True,
                                    capstyle=tk.PROJECTING,
                                    joinstyle=tk.MITER,
                                    tags='in_progress')

    def _switch_to_select(self):
        """Switch back to the Select tool after a placement completes."""
        self.tool = self.TOOL_SELECT
        self._tool_var.set(self.TOOL_SELECT)
        self.status_var.set('Select')

    def _esc_pressed(self):
        """Handle Escape: commit in-progress drawing, or cancel and select."""
        if self.tool == self.TOOL_LINE and len(self._line_pts) >= 2:
            self._finish_line()
            return
        if self.tool == self.TOOL_SPLINE and len(self._spline_pts) >= 2:
            self._finish_spline()
            return
        self._cancel_tool()
        self._switch_to_select()

    def _set_tool(self, tool):
        """Activate a drawing tool programmatically (e.g., from a key binding)."""
        self._tool_var.set(tool)
        self._tool_changed()

    # ═══════════════════════════════════════════════════ DRAWING HELPERS ══

    def _draw_grid(self):
        self.canvas.delete('grid')
        _cw = self.canvas.winfo_width()
        _ch = self.canvas.winfo_height()
        cw = _cw if _cw > 1 else CANVAS_W
        ch = _ch if _ch > 1 else CANVAS_H
        lx0, ly0 = self._to_local(0, 0)
        lx1, ly1 = self._to_local(cw, ch)
        g = GRID_SIZE
        x_start = int(min(lx0, lx1) // g) * g - g
        x_end   = int(max(lx0, lx1) // g) * g + 2 * g
        y_start = int(min(ly0, ly1) // g) * g - g
        y_end   = int(max(ly0, ly1) // g) * g + 2 * g

        step = g
        nx = max(1, (x_end - x_start) // step + 1)
        ny = max(1, (y_end - y_start) // step + 1)
        max_lines = 1400
        if nx + ny > max_lines:
            scale = int((nx + ny) / max_lines) + 1
            step = g * scale

        # Vertical grid lines
        gx = int(x_start // step) * step
        while gx <= x_end:
            sx0, sy0 = self._to_screen(gx, y_start)
            sx1, sy1 = self._to_screen(gx, y_end)
            col = '#c8c8c8' if round(gx / GRID_SIZE) % 5 == 0 else '#e8e8e8'
            self.canvas.create_line(sx0, sy0, sx1, sy1, fill=col, tags='grid')
            gx += step

        # Horizontal grid lines
        gy = int(y_start // step) * step
        while gy <= y_end:
            sx0, sy0 = self._to_screen(x_start, gy)
            sx1, sy1 = self._to_screen(x_end, gy)
            col = '#c8c8c8' if round(gy / GRID_SIZE) % 5 == 0 else '#e8e8e8'
            self.canvas.create_line(sx0, sy0, sx1, sy1, fill=col, tags='grid')
            gy += step

        self.canvas.tag_lower('grid')

    def _redraw_canvas(self):
        """Redraw only the canvas (no tree interaction).  Safe to call from
        _on_tree_select without risking a <<TreeviewSelect>> feedback loop."""
        self._destroy_inline_entry()
        self.canvas.delete('all')
        self._draw_grid()
        self._draw_boundary()
        self._draw_all_lines()
        self._draw_all_rects()
        self._draw_all_triangles()
        self._draw_all_circles()
        self._draw_all_arcs()
        self._draw_all_texts()
        self._draw_all_ports()
        self._draw_instance_label_anchor()
        self._draw_prop_anchor()
        self._draw_cell_name_anchor()
        self._draw_line_in_progress()
        self._draw_spline_in_progress()

    def _redraw_all(self):
        self._redraw_canvas()
        # Sync tree highlight immediately; rebuild content lazily (debounced)
        self._sync_tree_selection()
        self._schedule_tree_refresh()
        self._refresh_port_order_panel()

    # ── Drawing individual elements ───────────────────────────────────────

    def _draw_boundary(self):
        b = self.symbol.boundary
        sx1, sy1 = self._to_screen(b.x1, b.y1)
        sx2, sy2 = self._to_screen(b.x2, b.y2)
        sel = ('boundary', 0) in self._selected
        bcolor = 'red' if sel else '#ff8800'
        bwidth = 3 if sel else 2
        b.canvas_item = self.canvas.create_rectangle(
            sx1, sy1, sx2, sy2,
            outline=bcolor, width=bwidth, dash=(6, 4), tags='boundary')
        b.handle_items = []

    def _draw_line(self, line_obj):
        if len(line_obj.points) < 2:
            return
        coords = []
        for px, py in line_obj.points:
            sx, sy = self._to_screen(px, py)
            coords.extend([sx, sy])
        sel = ('line', line_obj.uid) in self._selected
        color = 'red' if sel else 'black'
        w = max(1, line_obj.width * self.zoom)
        line_obj.canvas_item = self.canvas.create_line(
            *coords, fill=color, width=w,
            smooth=getattr(line_obj, 'smooth', False),
            capstyle=tk.PROJECTING,
            joinstyle=tk.MITER,
            tags='sym_line')

    def _draw_all_lines(self):
        for l in self.symbol.lines:
            self._draw_line(l)

    def _draw_rect(self, rect_obj):
        sx1, sy1 = self._to_screen(rect_obj.x1, rect_obj.y1)
        sx2, sy2 = self._to_screen(rect_obj.x2, rect_obj.y2)
        sel = ('rect', rect_obj.uid) in self._selected
        color = 'red' if sel else 'black'
        w = max(1, rect_obj.width * self.zoom)
        rect_obj.canvas_item = self.canvas.create_rectangle(
            sx1, sy1, sx2, sy2,
            outline=color, width=w, tags='sym_rect')
        rect_obj.handle_items = []
        if sel:
            # Draw resizable corner handles
            h = max(3, 4 * self.zoom)
            for (hsx, hsy) in [(sx1, sy1), (sx2, sy1), (sx1, sy2), (sx2, sy2)]:
                item = self.canvas.create_rectangle(
                    hsx - h, hsy - h, hsx + h, hsy + h,
                    fill='#4444ff', outline='#000088', width=1,
                    tags='sym_rect_handle')
                rect_obj.handle_items.append(item)

    def _draw_all_rects(self):
        for r in self.symbol.rects:
            self._draw_rect(r)

    def _draw_triangle(self, tri_obj):
        coords = []
        for px, py in tri_obj.points:
            sx, sy = self._to_screen(px, py)
            coords.extend([sx, sy])
        sel = ('triangle', tri_obj.uid) in self._selected
        color = 'red' if sel else 'black'
        w = max(1, tri_obj.width * self.zoom)
        tri_obj.canvas_item = self.canvas.create_polygon(
            *coords,
            outline=color,
            fill=(color if tri_obj.filled else ''),
            joinstyle=tk.MITER,
            width=w,
            tags='sym_triangle')
        tri_obj.handle_items = []

    def _draw_all_triangles(self):
        for t in self.symbol.triangles:
            self._draw_triangle(t)

    def _draw_circle(self, circ):
        sx, sy = self._to_screen(circ.cx, circ.cy)
        r = circ.r * self.zoom
        sel = ('circle', circ.uid) in self._selected
        color = 'red' if sel else 'black'
        circ.canvas_item = self.canvas.create_oval(
            sx - r, sy - r, sx + r, sy + r,
            outline=color, width=max(1, circ.width * self.zoom), tags='sym_circle')

    def _draw_all_circles(self):
        for c in self.symbol.circles:
            self._draw_circle(c)

    def _draw_arc(self, arc):
        sx, sy = self._to_screen(arc.cx, arc.cy)
        r = arc.r * self.zoom
        sel = ('arc', arc.uid) in self._selected
        color = 'red' if sel else 'black'
        arc.canvas_item = self.canvas.create_arc(
            sx - r, sy - r, sx + r, sy + r,
            start=arc.start, extent=arc.extent,
            style=tk.ARC, outline=color,
            width=max(1, 1.5 * self.zoom), tags='sym_arc')

    def _draw_all_arcs(self):
        for a in self.symbol.arcs:
            self._draw_arc(a)

    def _draw_text(self, txt):
        sx, sy = self._to_screen(txt.x, txt.y)
        sel = ('text', txt.uid) in self._selected
        color = 'red' if sel else 'black'
        fs = max(6, int(txt.font_size * self.zoom))
        fw = 'bold' if getattr(txt, 'bold', False) else 'normal'
        txt.canvas_item = self.canvas.create_text(
            sx, sy, text=txt.text, font=('Arial', fs, fw),
            fill=color, anchor=tk.CENTER, tags='sym_text')

    def _draw_all_texts(self):
        for t in self.symbol.texts:
            self._draw_text(t)

    def _port_label_angle(self, port):
        try:
            return int(getattr(port, 'label_angle', 0) or 0)
        except Exception:
            return 0

    def _port_label_anchor_tk(self, port):
        angle = self._port_label_angle(port)
        if angle % 180 != 0:
            if port.label_dy < 0:
                return tk.N
            if port.label_dy > 0:
                return tk.S
            return tk.CENTER
        if port.label_dx > 0:
            return tk.W
        if port.label_dx < 0:
            return tk.E
        raw = str(getattr(port, 'label_anchor', '') or '').lower()
        amap = {
            'w': tk.W, 'e': tk.E, 'n': tk.N, 's': tk.S,
            'center': tk.CENTER,
        }
        return amap.get(raw, tk.CENTER)

    def _draw_port(self, port):
        sx, sy = self._to_screen(port.x, port.y)
        sel = ('port', port.uid) in self._selected
        fill_color = 'red' if sel else self.PORT_COLORS.get(port.direction, '#00aa00')
        outline_color = '#880000' if sel else 'black'

        # Square terminal (quarter-grid size — 50% smaller than half-grid)
        h = max(2, HALF_GRID * self.zoom * 0.3)
        dot = self.canvas.create_rectangle(
            sx - h, sy - h, sx + h, sy + h,
            fill=fill_color, outline=outline_color, width=1, tags='sym_port')

        lsx = sx + port.label_dx * self.zoom
        lsy = sy - port.label_dy * self.zoom
        lbl_color = 'red' if sel else '#005500'
        anchor = self._port_label_anchor_tk(port)
        angle = self._port_label_angle(port)
        if angle % 180 != 0:
            anchor = tk.CENTER
        fs = max(7, int(9 * self.zoom))
        lbl = self.canvas.create_text(
            lsx, lsy, text=port.name,
            font=('Arial', fs, 'bold'), fill=lbl_color,
            anchor=anchor, angle=angle, tags='sym_port_label')

        if angle % 180 != 0 and port.label_dy != 0:
            bb = self.canvas.bbox(lbl)
            if bb:
                clearance_px = abs(port.label_dy) * self.zoom
                if port.label_dy < 0:
                    target_top = sy + clearance_px
                    adjust_dy = target_top - bb[1]
                else:
                    target_bottom = sy - clearance_px
                    adjust_dy = target_bottom - bb[3]
                if abs(adjust_dy) > 0.01:
                    self.canvas.move(lbl, 0, adjust_dy)

        port.canvas_items = [dot]
        port.label_item   = lbl

    def _draw_all_ports(self):
        for p in self.symbol.ports:
            self._draw_port(p)

    def _draw_instance_label_anchor(self):
        if not self.symbol.show_instance_label:
            return
        dx = self.symbol.instance_label_dx
        dy = self.symbol.instance_label_dy
        sx, sy = self._to_screen(dx, dy)
        sel = ('inst_label', 0) in self._selected
        color = 'red' if sel else '#0000aa'
        self.canvas.create_text(
            sx, sy, text='@inst', font=('Arial', max(7, int(9 * self.zoom)), 'italic'),
            fill=color, anchor=tk.W, tags='inst_label_anchor')
        self.canvas.create_rectangle(
            sx - 3, sy - 3, sx + 3, sy + 3,
            fill=color, outline='', tags='inst_label_anchor')

    def _draw_prop_anchor(self):
        dx = self.symbol.prop_anchor_dx
        dy = self.symbol.prop_anchor_dy
        sx, sy = self._to_screen(dx, dy)
        sel = ('prop_anchor', 0) in self._selected
        color = 'red' if sel else '#006600'
        self.canvas.create_text(
            sx, sy, text='@props', font=('Arial', max(7, int(9 * self.zoom)), 'italic'),
            fill=color, anchor=tk.W, tags='prop_anchor')
        self.canvas.create_rectangle(
            sx - 3, sy - 3, sx + 3, sy + 3,
            fill=color, outline='', tags='prop_anchor')

    def _draw_cell_name_anchor(self):
        if not self.symbol.show_cell_name:
            return
        dx = self.symbol.cell_name_anchor_dx
        dy = self.symbol.cell_name_anchor_dy
        sx, sy = self._to_screen(dx, dy)
        sel = ('cell_label', 0) in self._selected
        color = 'red' if sel else '#660066'
        self.canvas.create_text(
            sx, sy, text=f'@{self.symbol.name}',
            font=('Arial', max(7, int(9 * self.zoom)), 'italic'),
            fill=color, anchor=tk.W, tags='cell_name_anchor')
        self.canvas.create_rectangle(
            sx - 3, sy - 3, sx + 3, sy + 3,
            fill=color, outline='', tags='cell_name_anchor')

    def _hit_test(self, sx, sy, radius=8):
        """Find the closest object near screen coords (sx, sy).

        Priority tiers (lower number wins regardless of distance, within
        the tolerance radius):
            0 — ports / port labels  (highest)
            1 — lines, rects, circles, arcs, texts, anchors
            2 — boundary corner handles
            3 — boundary body  (lowest)

        Returns (kind, object) or (None, None)."""
        lx, ly = self._to_local(sx, sy)
        tol = radius / self.zoom

        # (priority, dist, kind, obj)
        candidates = []

        # ── Priority 0: Rect corner handles + Ports ───────────────
        # Rect corners are priority 0 so they beat the rect body (priority 1)
        for r in self.symbol.rects:
            for idx, (hx, hy) in enumerate([
                    (r.x1, r.y1), (r.x2, r.y1),
                    (r.x1, r.y2), (r.x2, r.y2)]):
                candidates.append(
                    (0, math.hypot(lx - hx, ly - hy), 'rect_corner', (r, idx)))

        for t in self.symbol.triangles:
            for idx, (hx, hy) in enumerate(t.points):
                candidates.append(
                    (0, math.hypot(lx - hx, ly - hy), 'triangle_vertex', (t, idx)))

        for p in self.symbol.ports:
            # Use canvas bbox for the port label when available
            lbl_placed = False
            if hasattr(p, 'label_item') and p.label_item:
                try:
                    bbox = self.canvas.bbox(p.label_item)
                    if bbox and bbox[0] <= sx <= bbox[2] and bbox[1] <= sy <= bbox[3]:
                        # Prefer label over terminal when both overlap under cursor.
                        candidates.append((0, -0.1, 'port_label', p))
                        lbl_placed = True
                except Exception:
                    pass
            if not lbl_placed:
                dl = math.hypot(lx - (p.x + p.label_dx),
                                ly - (p.y + p.label_dy))
                candidates.append((0, dl, 'port_label', p))
            d = math.hypot(lx - p.x, ly - p.y)
            candidates.append((0, d, 'port', p))

        # ── Priority 1: All other geometry / anchors ──────────────
        if self.symbol.show_instance_label:
            candidates.append((1,
                math.hypot(lx - self.symbol.instance_label_dx,
                           ly - self.symbol.instance_label_dy),
                'inst_label', None))
        candidates.append((1,
            math.hypot(lx - self.symbol.prop_anchor_dx,
                       ly - self.symbol.prop_anchor_dy),
            'prop_anchor', None))
        if self.symbol.show_cell_name:
            candidates.append((1,
                math.hypot(lx - self.symbol.cell_name_anchor_dx,
                           ly - self.symbol.cell_name_anchor_dy),
                'cell_label', None))

        for l in self.symbol.lines:
            for i, (px, py) in enumerate(l.points):
                # Priority 0: line endpoints beat the line body (like rect corners)
                candidates.append(
                    (0, math.hypot(lx - px, ly - py), 'line_pt', (l, i)))
            for i in range(len(l.points) - 1):
                ax, ay = l.points[i]
                bx, by = l.points[i + 1]
                candidates.append(
                    (1, self._pt_seg_dist(lx, ly, ax, ay, bx, by), 'line', l))

        for r in self.symbol.rects:
            rx1, rx2 = min(r.x1, r.x2), max(r.x1, r.x2)
            ry1, ry2 = min(r.y1, r.y2), max(r.y1, r.y2)
            if rx1 <= lx <= rx2 and ry1 <= ly <= ry2:
                d = min(lx - rx1, rx2 - lx, ly - ry1, ry2 - ly)
            else:
                ex = max(rx1 - lx, 0, lx - rx2)
                ey = max(ry1 - ly, 0, ly - ry2)
                d = math.sqrt(ex * ex + ey * ey)
            candidates.append((1, d, 'rect', r))

        for t in self.symbol.triangles:
            pts = t.points
            if len(pts) == 3:
                x1, y1 = pts[0]
                x2, y2 = pts[1]
                x3, y3 = pts[2]
                den = ((y2 - y3) * (x1 - x3) + (x3 - x2) * (y1 - y3))
                inside = False
                if abs(den) > 1e-9:
                    a = ((y2 - y3) * (lx - x3) + (x3 - x2) * (ly - y3)) / den
                    b = ((y3 - y1) * (lx - x3) + (x1 - x3) * (ly - y3)) / den
                    c = 1 - a - b
                    inside = (a >= 0) and (b >= 0) and (c >= 0)
                edge_d = min(
                    self._pt_seg_dist(lx, ly, x1, y1, x2, y2),
                    self._pt_seg_dist(lx, ly, x2, y2, x3, y3),
                    self._pt_seg_dist(lx, ly, x3, y3, x1, y1),
                )
                d = 0.0 if (inside and t.filled) else edge_d
                candidates.append((1, d, 'triangle', t))

        for c in self.symbol.circles:
            candidates.append(
                (1, abs(math.hypot(lx - c.cx, ly - c.cy) - c.r), 'circle', c))
            candidates.append(
                (1, math.hypot(lx - c.cx, ly - c.cy), 'circle_center', c))

        for a in self.symbol.arcs:
            d = abs(math.hypot(lx - a.cx, ly - a.cy) - a.r)
            angle = math.degrees(math.atan2(ly - a.cy, lx - a.cx)) % 360
            start = a.start % 360
            end   = (a.start + a.extent) % 360
            in_range = False
            if a.extent >= 0:
                in_range = (start <= angle <= end) if start <= end \
                           else (angle >= start or angle <= end)
            else:
                in_range = (end <= angle <= start) if end <= start \
                           else (angle <= start or angle >= end)
            if in_range:
                candidates.append((1, d, 'arc', a))

        for t in self.symbol.texts:
            # Use canvas bbox when the item has been drawn; fallback to point dist
            hit = False
            if hasattr(t, 'canvas_item') and t.canvas_item:
                try:
                    bbox = self.canvas.bbox(t.canvas_item)
                    if bbox and bbox[0] <= sx <= bbox[2] and bbox[1] <= sy <= bbox[3]:
                        candidates.append((1, 0.0, 'text', t))
                        hit = True
                except Exception:
                    pass
            if not hit:
                candidates.append(
                    (1, math.hypot(lx - t.x, ly - t.y), 'text', t))

        # ── Priority 2: Boundary corner handles ──────────────────
        b = self.symbol.boundary
        for idx, (hx, hy) in enumerate([(b.x1, b.y1), (b.x2, b.y1),
                                         (b.x1, b.y2), (b.x2, b.y2)]):
            candidates.append(
                (2, math.hypot(lx - hx, ly - hy), 'bbox_handle', idx))

        # ── Priority 3: Boundary body (lowest) ───────────────────
        bx1r = min(b.x1, b.x2); bx2r = max(b.x1, b.x2)
        by1r = min(b.y1, b.y2); by2r = max(b.y1, b.y2)
        if bx1r <= lx <= bx2r and by1r <= ly <= by2r:
            d_edge = min(lx - bx1r, bx2r - lx, ly - by1r, by2r - ly)
        else:
            ex = max(bx1r - lx, 0, lx - bx2r)
            ey = max(by1r - ly, 0, ly - by2r)
            d_edge = math.sqrt(ex * ex + ey * ey)
        candidates.append((3, d_edge, 'boundary', None))

        # ── Return best within tolerance, ordered by (priority, dist) ─
        within = [(pri, d, kind, obj)
                  for pri, d, kind, obj in candidates if d <= tol]
        if not within:
            return (None, None)
        within.sort(key=lambda x: (x[0], x[1]))
        _, _, kind, obj = within[0]
        return (kind, obj)

    @staticmethod
    def _pt_seg_dist(px, py, ax, ay, bx, by):
        dx, dy = bx - ax, by - ay
        if dx == 0 and dy == 0:
            return math.hypot(px - ax, py - ay)
        t = max(0, min(1, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)))
        nx = ax + t * dx
        ny = ay + t * dy
        return math.hypot(px - nx, py - ny)

    # ═══════════════════════════════════════════ SELECTION HELPERS ════

    def _make_sel_key(self, kind, obj):
        """Convert a hit-test (kind, obj) into a selection key (kind, uid)."""
        if kind in ('port', 'port_label'):
            return ('port', obj.uid)
        elif kind == 'line':
            return ('line', obj.uid)
        elif kind == 'line_pt':
            return ('line', obj[0].uid)
        elif kind in ('circle', 'circle_center'):
            return ('circle', obj.uid)
        elif kind == 'arc':
            return ('arc', obj.uid)
        elif kind == 'text':
            return ('text', obj.uid)
        elif kind == 'rect':
            return ('rect', obj.uid)
        elif kind == 'rect_corner':
            return ('rect', obj[0].uid)
        elif kind == 'triangle':
            return ('triangle', obj.uid)
        elif kind == 'triangle_vertex':
            return ('triangle', obj[0].uid)
        elif kind in ('boundary', 'bbox_handle'):
            return ('boundary', 0)
        elif kind == 'inst_label':
            return ('inst_label', 0)
        elif kind == 'prop_anchor':
            return ('prop_anchor', 0)
        elif kind == 'cell_label':
            return ('cell_label', 0)
        return None

    def _get_obj(self, kind, uid):
        """Resolve a (kind, uid) selection key to an object."""
        if kind == 'port':
            return next((p for p in self.symbol.ports if p.uid == uid), None)
        elif kind == 'line':
            return next((l for l in self.symbol.lines if l.uid == uid), None)
        elif kind == 'circle':
            return next((c for c in self.symbol.circles if c.uid == uid), None)
        elif kind == 'arc':
            return next((a for a in self.symbol.arcs if a.uid == uid), None)
        elif kind == 'text':
            return next((t for t in self.symbol.texts if t.uid == uid), None)
        elif kind == 'rect':
            return next((r for r in self.symbol.rects if r.uid == uid), None)
        elif kind == 'triangle':
            return next((t for t in self.symbol.triangles if t.uid == uid), None)
        elif kind == 'boundary':
            return self.symbol.boundary
        # inst_label / prop_anchor: no object, handled by kind alone in callers
        return None

    def _sel_bbox(self):
        """Return (min_x, min_y, max_x, max_y) of selected objects."""
        xs, ys = [], []
        for kind, uid in self._selected:
            if kind == 'inst_label':
                xs.append(self.symbol.instance_label_dx)
                ys.append(self.symbol.instance_label_dy)
                continue
            if kind == 'prop_anchor':
                xs.append(self.symbol.prop_anchor_dx)
                ys.append(self.symbol.prop_anchor_dy)
                continue
            if kind == 'cell_label':
                xs.append(self.symbol.cell_name_anchor_dx)
                ys.append(self.symbol.cell_name_anchor_dy)
                continue
            obj = self._get_obj(kind, uid)
            if obj is None:
                continue
            if kind == 'port':
                xs.append(obj.x); ys.append(obj.y)
            elif kind == 'line':
                for px, py in obj.points:
                    xs.append(px); ys.append(py)
            elif kind == 'circle':
                xs.extend([obj.cx - obj.r, obj.cx + obj.r])
                ys.extend([obj.cy - obj.r, obj.cy + obj.r])
            elif kind == 'arc':
                ax1, ay1, ax2, ay2 = self._arc_visible_bbox(obj)
                xs.extend([ax1, ax2])
                ys.extend([ay1, ay2])
            elif kind == 'text':
                xs.append(obj.x); ys.append(obj.y)
            elif kind == 'rect':
                xs.extend([obj.x1, obj.x2]); ys.extend([obj.y1, obj.y2])
            elif kind == 'triangle':
                for px, py in obj.points:
                    xs.append(px); ys.append(py)
            elif kind == 'boundary':
                xs.extend([obj.x1, obj.x2]); ys.extend([obj.y1, obj.y2])
        if not xs:
            return 0, 0, 0, 0
        return min(xs), min(ys), max(xs), max(ys)

    def _move_selected_by(self, dx, dy):
        """Move all selected objects by (dx, dy) in local coords."""
        for kind, uid in self._selected:
            if kind == 'inst_label':
                self.symbol.instance_label_dx += dx
                self.symbol.instance_label_dy += dy
                continue
            if kind == 'prop_anchor':
                self.symbol.prop_anchor_dx += dx
                self.symbol.prop_anchor_dy += dy
                continue
            if kind == 'cell_label':
                self.symbol.cell_name_anchor_dx += dx
                self.symbol.cell_name_anchor_dy += dy
                continue
            obj = self._get_obj(kind, uid)
            if obj is None:
                continue
            if kind == 'port':
                obj.x += dx; obj.y += dy
            elif kind == 'line':
                obj.points = [(px + dx, py + dy) for px, py in obj.points]
            elif kind == 'circle':
                obj.cx += dx; obj.cy += dy
            elif kind == 'arc':
                obj.cx += dx; obj.cy += dy
            elif kind == 'text':
                obj.x += dx; obj.y += dy
            elif kind == 'rect':
                obj.x1 += dx; obj.x2 += dx
                obj.y1 += dy; obj.y2 += dy
            elif kind == 'triangle':
                obj.points = [(px + dx, py + dy) for px, py in obj.points]
            elif kind == 'boundary':
                obj.x1 += dx; obj.x2 += dx
                obj.y1 += dy; obj.y2 += dy

    # ═══════════════════════════════════════════ MOUSE EVENT HANDLERS ════

    def _on_click(self, event):
        sx, sy = event.x, event.y
        # Ports snap to HALF_GRID; all other geometry uses the configurable interval.
        if self.tool == self.TOOL_PORT:
            lx, ly = self._snap_screen(sx, sy)
        else:
            lx, ly = self._snap_geom_screen(sx, sy)

        # ── Move mode commit (via 'm' key) ───────────────────────
        if self._move_mode:
            self._commit_move_mode()
            return

        if self._copy_place_sources:
            self._place_copied_objects(lx, ly)
            return

        if self.tool == self.TOOL_SELECT:
            self._handle_select_click(sx, sy, lx, ly, event)
        elif self.tool == self.TOOL_LINE:
            self._handle_line_click(lx, ly)
        elif self.tool == self.TOOL_CIRCLE:
            self._handle_circle_click(lx, ly)
        elif self.tool == self.TOOL_ARC:
            self._handle_arc_click(lx, ly, sx, sy)
        elif self.tool == self.TOOL_TEXT:
            self._handle_text_click(lx, ly)
        elif self.tool == self.TOOL_PORT:
            self._handle_port_click(lx, ly)
        elif self.tool == self.TOOL_BBOX:
            self._handle_bbox_click(lx, ly)
        elif self.tool == self.TOOL_RECT:
            self._handle_rect_click(lx, ly)
        elif self.tool == self.TOOL_TRIANGLE:
            self._handle_triangle_click(lx, ly)
        elif self.tool == self.TOOL_SPLINE:
            self._handle_spline_click(lx, ly)
        elif self.tool == self.TOOL_INST_LBL:
            self._snapshot()
            self.symbol.instance_label_dx = lx
            self.symbol.instance_label_dy = ly
            self._modified = True
            self._redraw_all()
            self.status_var.set(f'Instance label anchor placed at ({lx}, {ly})')
            self._switch_to_select()
        elif self.tool == self.TOOL_PROP_ANC:
            self._snapshot()
            self.symbol.prop_anchor_dx = lx
            self.symbol.prop_anchor_dy = ly
            self._modified = True
            self._redraw_all()
            self.status_var.set(f'Property anchor placed at ({lx}, {ly})')
            self._switch_to_select()
        elif self.tool == self.TOOL_CELL_LBL:
            self._snapshot()
            self.symbol.cell_name_anchor_dx = lx
            self.symbol.cell_name_anchor_dy = ly
            self._modified = True
            self._redraw_all()
            self.status_var.set(f'Cell name anchor placed at ({lx}, {ly})')
            self._switch_to_select()

    def _on_drag(self, event):
        sx, sy = event.x, event.y
        # Port-label drags use port snap; port-terminal multi-moves use port snap;
        # all other drags use geometry snap.
        if self._drag_kind == 'port_label':
            lx, ly = self._snap_screen(sx, sy)
        else:
            lx, ly = self._active_snap_screen(sx, sy)

        # ── Rubber-band selection ─────────────────────────────────
        if self._rubber_start is not None:
            if self._rubber_rect:
                self.canvas.delete(self._rubber_rect)
            x0, y0 = self._rubber_start
            self._rubber_rect = self.canvas.create_rectangle(
                x0, y0, sx, sy,
                outline='#4444ff', dash=(3, 3), width=1)
            return

        # ── Special single-object drags ──────────────────────────
        if self._drag_target is not None:
            kind = self._drag_kind
            if kind == 'port_label':
                port = self._drag_target
                port.label_dx = lx - port.x
                port.label_dy = ly - port.y
                self._modified = True
                self._redraw_all()
            elif kind == 'line_pt':
                line_obj, pt_idx = self._drag_data
                line_obj.points[pt_idx] = (lx, ly)
                self._modified = True
                self._redraw_all()
            elif kind == 'rect_corner':
                r_obj, idx = self._drag_data
                # idx: 0=(x1,y1), 1=(x2,y1), 2=(x1,y2), 3=(x2,y2)
                if idx == 0:   r_obj.x1, r_obj.y1 = lx, ly
                elif idx == 1: r_obj.x2, r_obj.y1 = lx, ly
                elif idx == 2: r_obj.x1, r_obj.y2 = lx, ly
                else:          r_obj.x2, r_obj.y2 = lx, ly
                self._modified = True
                self._redraw_all()
            elif kind == 'triangle_vertex':
                tri_obj, idx = self._drag_data
                tri_obj.points[idx] = (lx, ly)
                self._modified = True
                self._redraw_all()
            elif kind == 'bbox_handle':
                idx = self._drag_data
                b = self.symbol.boundary
                if idx == 0:   b.x1, b.y1 = lx, ly
                elif idx == 1: b.x2, b.y1 = lx, ly
                elif idx == 2: b.x1, b.y2 = lx, ly
                else:          b.x2, b.y2 = lx, ly
                self._modified = True
                self._redraw_all()
            return

        # ── Multi-selection move ─────────────────────────────────
        if self._selected and self._multi_move_start is not None:
            start_lx, start_ly = self._multi_move_start
            dx = lx - start_lx
            dy = ly - start_ly
            if dx == 0 and dy == 0:
                return
            self._multi_moving = True
            self._move_selected_by(dx, dy)
            self._multi_move_start = (lx, ly)
            self._modified = True
            self._redraw_all()

    def _on_release(self, event):
        # ── Rubber-band release ──────────────────────────────────
        if self._rubber_start is not None:
            self._finish_rubber_band(event)
            return

        # ── Multi-move release: push undo state ──────────────────
        if self._multi_moving and self._multi_move_save is not None:
            self._snapshot_from_dict(self._multi_move_save)
        self._multi_moving = False
        self._multi_move_start = None
        self._multi_move_save = None

        # ── Special drag release: push undo state ────────────────
        if self._drag_target is not None and self._drag_save is not None:
            self._snapshot_from_dict(self._drag_save)
        self._drag_target = None
        self._drag_kind   = None
        self._drag_data   = None
        self._drag_save   = None

    def _on_motion(self, event):
        sx, sy = event.x, event.y
        # Use port snap when placing ports or dragging port terminals; geom snap otherwise.
        if self.tool == self.TOOL_PORT:
            lx, ly = self._snap_screen(sx, sy)
        elif self._move_mode:
            lx, ly = self._active_snap_screen(sx, sy)
        else:
            lx, ly = self._snap_geom_screen(sx, sy)
        self.status_var.set(f'({lx}, {ly})  Tool: {self.tool}')

        # ── Move mode (via 'm' key): objects follow cursor ───────
        if self._move_mode:
            if self._move_last_pos is not None:
                ref_lx, ref_ly = self._move_last_pos
                dx = lx - ref_lx
                dy = ly - ref_ly
                if dx != 0 or dy != 0:
                    self._move_selected_by(dx, dy)
                    self._move_last_pos = (lx, ly)
                    self._modified = True
                    self._redraw_all()
            else:
                self._move_last_pos = (lx, ly)
            return

        self._clear_ghosts()

        if self._copy_place_sources:
            self._draw_copy_place_ghost(lx, ly)
            return

        # ── Placement tool ghosts ────────────────────────────────
        if self.tool == self.TOOL_LINE and self._line_pts:
            # Previously committed segments
            if len(self._line_pts) >= 2:
                for i in range(len(self._line_pts) - 1):
                    sxa, sya = self._to_screen(*self._line_pts[i])
                    sxb, syb = self._to_screen(*self._line_pts[i + 1])
                    g = self.canvas.create_line(sxa, sya, sxb, syb,
                                                fill='#2244cc', width=1.5,
                                                tags='ghost')
                    self._ghost_items.append(g)
            # Dot marker on each committed point
            for px, py in self._line_pts:
                sx2, sy2 = self._to_screen(px, py)
                g = self.canvas.create_oval(sx2 - 3, sy2 - 3, sx2 + 3, sy2 + 3,
                                            fill='#2244cc', outline='', tags='ghost')
                self._ghost_items.append(g)
            # Rubber-band segment to cursor
            last = self._line_pts[-1]
            sxl, syl = self._to_screen(*last)
            sxc, syc = self._to_screen(lx, ly)
            g = self.canvas.create_line(sxl, syl, sxc, syc,
                                         fill='#888888', dash=(4, 4), tags='ghost')
            self._ghost_items.append(g)

        elif self.tool == self.TOOL_CIRCLE and self._circle_ctr:
            cx, cy = self._circle_ctr
            r = math.hypot(lx - cx, ly - cy)
            scx, scy = self._to_screen(cx, cy)
            sr = r * self.zoom
            g = self.canvas.create_oval(
                scx - sr, scy - sr, scx + sr, scy + sr,
                outline='#888888', dash=(4, 4), tags='ghost')
            self._ghost_items.append(g)

        elif self.tool == self.TOOL_ARC:
            if self._arc_ctr and self._arc_radius is None:
                cx, cy = self._arc_ctr
                r = math.hypot(lx - cx, ly - cy)
                scx, scy = self._to_screen(cx, cy)
                sr = r * self.zoom
                g = self.canvas.create_oval(
                    scx - sr, scy - sr, scx + sr, scy + sr,
                    outline='#aaaaaa', dash=(2, 4), tags='ghost')
                self._ghost_items.append(g)
            elif (self._arc_ctr and self._arc_radius is not None
                  and self._arc_start is not None):
                cx, cy = self._arc_ctr
                r = self._arc_radius
                end_angle = math.degrees(math.atan2(ly - cy, lx - cx))
                extent = (end_angle - self._arc_start) % 360
                if extent > 180:
                    extent -= 360
                scx, scy = self._to_screen(cx, cy)
                sr = r * self.zoom
                g = self.canvas.create_arc(
                    scx - sr, scy - sr, scx + sr, scy + sr,
                    start=self._arc_start, extent=extent,
                    style=tk.ARC, outline='#888888', dash=(4, 4), tags='ghost')
                self._ghost_items.append(g)

                # Start-angle indicator: radius ray + start marker + tiny
                # tangent arrow (positive-angle direction) for orientation.
                a0 = math.radians(self._arc_start)
                sx0 = cx + r * math.cos(a0)
                sy0 = cy + r * math.sin(a0)
                ssx0, ssy0 = self._to_screen(sx0, sy0)

                g_ray = self.canvas.create_line(
                    scx, scy, ssx0, ssy0,
                    fill='#4466cc', dash=(2, 3), tags='ghost')
                self._ghost_items.append(g_ray)

                g_dot = self.canvas.create_oval(
                    ssx0 - 3, ssy0 - 3, ssx0 + 3, ssy0 + 3,
                    fill='#4466cc', outline='', tags='ghost')
                self._ghost_items.append(g_dot)

                tan_len = max(8.0 / max(self.zoom, 1e-6), GRID_SIZE * 0.2)
                tx1 = sx0 + (-math.sin(a0)) * tan_len
                ty1 = sy0 + ( math.cos(a0)) * tan_len
                stx1, sty1 = self._to_screen(tx1, ty1)
                g_tan = self.canvas.create_line(
                    ssx0, ssy0, stx1, sty1,
                    fill='#4466cc', width=1.2, arrow=tk.LAST,
                    arrowshape=(6, 7, 3), tags='ghost')
                self._ghost_items.append(g_tan)

        elif self.tool == self.TOOL_BBOX and self._bbox_corner:
            x0, y0 = self._bbox_corner
            sx0, sy0 = self._to_screen(x0, y0)
            sxc, syc = self._to_screen(lx, ly)
            g = self.canvas.create_rectangle(
                sx0, sy0, sxc, syc,
                outline='#ff8800', dash=(4, 4), tags='ghost')
            self._ghost_items.append(g)

        elif self.tool == self.TOOL_RECT and self._rect_corner:
            x0, y0 = self._rect_corner
            sx0, sy0 = self._to_screen(x0, y0)
            sxc, syc = self._to_screen(lx, ly)
            g = self.canvas.create_rectangle(
                sx0, sy0, sxc, syc,
                outline='#444444', dash=(4, 4), tags='ghost')
            self._ghost_items.append(g)

        elif self.tool == self.TOOL_TRIANGLE and self._triangle_pts:
            draw_pts = list(self._triangle_pts) + [(lx, ly)]
            if len(draw_pts) >= 2:
                coords = []
                for px, py in draw_pts:
                    sxx, syy = self._to_screen(px, py)
                    coords.extend([sxx, syy])
                if len(draw_pts) >= 3:
                    g = self.canvas.create_polygon(
                        *coords, outline='#666666', fill='',
                        dash=(4, 4), width=1.5, tags='ghost')
                else:
                    g = self.canvas.create_line(
                        *coords, fill='#666666', dash=(4, 4),
                        width=1.5, tags='ghost')
                self._ghost_items.append(g)
            for px, py in self._triangle_pts:
                sxx, syy = self._to_screen(px, py)
                g = self.canvas.create_oval(sxx - 3, syy - 3, sxx + 3, syy + 3,
                                            fill='#444444', outline='', tags='ghost')
                self._ghost_items.append(g)

        elif self.tool == self.TOOL_SPLINE and self._spline_pts:
            if len(self._spline_pts) >= 2:
                coords = []
                for px, py in self._spline_pts:
                    sxx, syy = self._to_screen(px, py)
                    coords.extend([sxx, syy])
                g = self.canvas.create_line(*coords, fill='#884400', width=1.5,
                                            smooth=True, tags='ghost')
                self._ghost_items.append(g)
            for px, py in self._spline_pts:
                sxx, syy = self._to_screen(px, py)
                g = self.canvas.create_oval(sxx - 3, syy - 3, sxx + 3, syy + 3,
                                            fill='#884400', outline='', tags='ghost')
                self._ghost_items.append(g)
            last = self._spline_pts[-1]
            sxl, syl = self._to_screen(*last)
            sxc, syc = self._to_screen(lx, ly)
            g = self.canvas.create_line(sxl, syl, sxc, syc,
                                        fill='#888888', dash=(4, 4), tags='ghost')
            self._ghost_items.append(g)

        elif self.tool == self.TOOL_PORT and self._port_queue:
            # Ghost: square terminal + label at cursor position
            next_name, next_dir, _next_global = self._port_queue[0]
            h = max(3, HALF_GRID * self.zoom * 0.6)
            sxc, syc = self._to_screen(lx, ly)
            ghost_color = self.PORT_COLORS.get(next_dir, '#00aa00')
            g = self.canvas.create_rectangle(
                sxc - h, syc - h, sxc + h, syc + h,
                fill=ghost_color, outline='black', dash=(3, 3), tags='ghost')
            self._ghost_items.append(g)
            # Label offset mirrors the final placement
            ldx = HALF_GRID if next_dir == 'input' else -HALF_GRID
            lsx = sxc + ldx * self.zoom
            lbl_anchor = tk.W if ldx >= 0 else tk.E
            fs = max(7, int(9 * self.zoom))
            g2 = self.canvas.create_text(
                lsx, syc, text=next_name,
                font=('Arial', fs, 'bold'), fill='#444444',
                anchor=lbl_anchor, tags='ghost')
            self._ghost_items.append(g2)

        elif self.tool == self.TOOL_TEXT and self._pending_text:
            # Ghost: text label following cursor
            sxc, syc = self._to_screen(lx, ly)
            fs = max(7, int(10 * self.zoom))
            g = self.canvas.create_text(
                sxc, syc, text=self._pending_text,
                font=('Arial', fs), fill='#888888',
                anchor=tk.CENTER, tags='ghost')
            self._ghost_items.append(g)

    # ═══════════════════════════════════════════ SELECT CLICK HANDLER ════

    def _handle_select_click(self, sx, sy, lx, ly, event):
        kind, obj = self._hit_test(sx, sy)
        shift = bool(event.state & 0x1)

        # ── Click on empty space → start rubber-band ─────────────
        if kind is None:
            if not shift:
                self._selected.clear()
            self._rubber_start = (sx, sy)
            self._redraw_all()
            return

        # ── Special drag-only interactions ───────────────────────
        if kind == 'rect_corner':
            # Select the rect AND activate corner drag for resize
            r_obj, corner_idx = obj
            sel_key = ('rect', r_obj.uid)
            if shift:
                self._selected.symmetric_difference_update({sel_key})
            else:
                if sel_key not in self._selected:
                    self._selected.clear()
                    self._selected.add(sel_key)
            self._drag_target = True
            self._drag_kind   = 'rect_corner'
            self._drag_data   = (r_obj, corner_idx)
            self._drag_save   = self.symbol.to_dict()
            self._redraw_all()
            return
        if kind == 'triangle_vertex':
            tri_obj, vertex_idx = obj
            sel_key = ('triangle', tri_obj.uid)
            if shift:
                self._selected.symmetric_difference_update({sel_key})
            else:
                if sel_key not in self._selected:
                    self._selected.clear()
                    self._selected.add(sel_key)
            self._drag_target = True
            self._drag_kind   = 'triangle_vertex'
            self._drag_data   = (tri_obj, vertex_idx)
            self._drag_save   = self.symbol.to_dict()
            self._redraw_all()
            return
        if kind == 'bbox_handle':
            # Select boundary AND activate handle drag for corner resize
            sel_key = ('boundary', 0)
            if shift:
                self._selected.symmetric_difference_update({sel_key})
            else:
                if sel_key not in self._selected:
                    self._selected.clear()
                    self._selected.add(sel_key)
            self._drag_target = True
            self._drag_kind   = 'bbox_handle'
            self._drag_data   = obj
            self._drag_save   = self.symbol.to_dict()
            self._redraw_all()
            return
        if kind == 'port_label':
            self._drag_target = obj
            self._drag_kind   = 'port_label'
            self._drag_save   = self.symbol.to_dict()
            self._selected    = {('port', obj.uid)}
            self._redraw_all()
            return
        if kind == 'line_pt':
            line_obj, idx = obj
            self._drag_target = line_obj
            self._drag_kind   = 'line_pt'
            self._drag_data   = (line_obj, idx)
            self._drag_save   = self.symbol.to_dict()
            self._selected    = {('line', line_obj.uid)}
            self._redraw_all()
            return

        # ── Normal selectable objects (including boundary, inst_label, prop_anchor)
        sel_key = self._make_sel_key(kind, obj)
        if sel_key is None:
            return

        if shift:
            self._selected.symmetric_difference_update({sel_key})
        else:
            if sel_key not in self._selected:
                self._selected.clear()
                self._selected.add(sel_key)
            # If already selected, keep current selection (enables multi-drag)

        # Save state for potential multi-move drag — use port snap if a port was clicked
        if kind == 'port':
            lx, ly = self._snap_screen(sx, sy)
        self._multi_move_save  = self.symbol.to_dict()
        self._multi_move_start = (lx, ly)
        self._multi_moving     = False

        self._redraw_all()

    # ── Rubber-band completion ────────────────────────────────────────────

    def _finish_rubber_band(self, event):
        if self._rubber_rect:
            self.canvas.delete(self._rubber_rect)
            self._rubber_rect = None

        if self._rubber_start is None:
            return

        sx0, sy0 = self._rubber_start
        sx1, sy1 = event.x, event.y
        self._rubber_start = None

        # Convert to local coords — normalize after conversion because y is flipped
        raw_lx0, raw_ly0 = self._to_local(sx0, sy0)
        raw_lx1, raw_ly1 = self._to_local(sx1, sy1)
        lx0 = min(raw_lx0, raw_lx1)
        lx1 = max(raw_lx0, raw_lx1)
        ly0 = min(raw_ly0, raw_ly1)
        ly1 = max(raw_ly0, raw_ly1)

        # Find objects within the rectangle
        found = set()

        for p in self.symbol.ports:
            if lx0 <= p.x <= lx1 and ly0 <= p.y <= ly1:
                found.add(('port', p.uid))

        for l in self.symbol.lines:
            if all(lx0 <= px <= lx1 and ly0 <= py <= ly1
                   for px, py in l.points):
                found.add(('line', l.uid))

        for c in self.symbol.circles:
            if (lx0 <= c.cx - c.r and c.cx + c.r <= lx1 and
                ly0 <= c.cy - c.r and c.cy + c.r <= ly1):
                found.add(('circle', c.uid))

        for a in self.symbol.arcs:
            ax1, ay1, ax2, ay2 = self._arc_visible_bbox(a)
            if (lx0 <= ax1 and ax2 <= lx1 and
                ly0 <= ay1 and ay2 <= ly1):
                found.add(('arc', a.uid))

        for t in self.symbol.texts:
            if lx0 <= t.x <= lx1 and ly0 <= t.y <= ly1:
                found.add(('text', t.uid))

        for r in self.symbol.rects:
            if (lx0 <= min(r.x1, r.x2) and max(r.x1, r.x2) <= lx1 and
                    ly0 <= min(r.y1, r.y2) and max(r.y1, r.y2) <= ly1):
                found.add(('rect', r.uid))

        for t in self.symbol.triangles:
            if all(lx0 <= px <= lx1 and ly0 <= py <= ly1 for px, py in t.points):
                found.add(('triangle', t.uid))

        # Boundary box (select if fully enclosed)
        b = self.symbol.boundary
        if (lx0 <= min(b.x1, b.x2) and max(b.x1, b.x2) <= lx1 and
                ly0 <= min(b.y1, b.y2) and max(b.y1, b.y2) <= ly1):
            found.add(('boundary', 0))

        # Instance label anchor
        if (lx0 <= self.symbol.instance_label_dx <= lx1 and
                ly0 <= self.symbol.instance_label_dy <= ly1):
            found.add(('inst_label', 0))

        # Property anchor
        if (lx0 <= self.symbol.prop_anchor_dx <= lx1 and
                ly0 <= self.symbol.prop_anchor_dy <= ly1):
            found.add(('prop_anchor', 0))

        if found:
            self._selected.update(found)
            self.status_var.set(f'Selected {len(self._selected)} item(s)')
        else:
            self.status_var.set('No items in selection')

        self._redraw_all()

    # ═══════════════════════════════════════ TOOL CLICK HANDLERS ════

    def _handle_line_click(self, lx, ly):
        self._line_pts.append((lx, ly))
        if len(self._line_pts) >= 2:
            self.status_var.set(
                f'Line: {len(self._line_pts)} pts — click to add, '
                'double-click or right-click to finish')

    def _finish_line(self):
        if len(self._line_pts) >= 2:
            self._snapshot()
            line = SymLine(list(self._line_pts))
            self.symbol.lines.append(line)
            self._modified = True
        self._line_pts = []
        self._clear_ghosts()
        self._redraw_all()
        self._switch_to_select()

    def _handle_circle_click(self, lx, ly):
        if self._circle_ctr is None:
            self._circle_ctr = (lx, ly)
            self.status_var.set(f'Circle center at ({lx}, {ly}) — click to set radius')
        else:
            cx, cy = self._circle_ctr
            r = math.hypot(lx - cx, ly - cy)
            if r < 1:
                r = GRID_SIZE
            self._snapshot()
            circ = SymCircle(cx, cy, r)
            self.symbol.circles.append(circ)
            self._circle_ctr = None
            self._modified = True
            self._clear_ghosts()
            self._redraw_all()
            self.status_var.set(f'Circle placed at ({cx}, {cy}) r={r:.0f}')
            self._switch_to_select()

    def _handle_arc_click(self, lx, ly, sx, sy):
        if self._arc_ctr is None:
            self._arc_ctr = (lx, ly)
            self.status_var.set(f'Arc center at ({lx}, {ly}) — click to set radius')
        elif self._arc_radius is None:
            cx, cy = self._arc_ctr
            self._arc_radius = math.hypot(lx - cx, ly - cy)
            if self._arc_radius < 1:
                self._arc_radius = GRID_SIZE
            self._arc_start = math.degrees(math.atan2(ly - cy, lx - cx))
            self.status_var.set(f'Arc radius={self._arc_radius:.0f} — click to set extent')
        else:
            cx, cy = self._arc_ctr
            end_angle = math.degrees(math.atan2(ly - cy, lx - cx))
            extent = (end_angle - self._arc_start) % 360
            if extent > 180:
                extent -= 360
            self._snapshot()
            arc = SymArc(cx, cy, self._arc_radius, self._arc_start, extent)
            self.symbol.arcs.append(arc)
            self._arc_ctr = None
            self._arc_radius = None
            self._arc_start = None
            self._modified = True
            self._clear_ghosts()
            self._redraw_all()
            self.status_var.set('Arc placed')
            self._switch_to_select()

    def _handle_text_click(self, lx, ly):
        if not self._pending_text:
            self._switch_to_select()
            return
        self._snapshot()
        t = SymText(lx, ly, self._pending_text)
        self.symbol.texts.append(t)
        self._pending_text = None
        self._modified = True
        self._clear_ghosts()
        self._redraw_all()
        self.status_var.set(f'Text placed at ({lx}, {ly})')
        self._switch_to_select()

    def _handle_port_click(self, lx, ly):
        """Place the next port from the queue at (lx, ly)."""
        if not self._port_queue:
            self._switch_to_select()
            return
        name, direction, global_net = self._port_queue.pop(0)
        # Direction-based label offset (0.5 grid = HALF_GRID)
        if direction == 'input':
            ldx, ldy = HALF_GRID, 0
        else:  # output or inputOutput → label on the left
            ldx, ldy = -HALF_GRID, 0
        self._snapshot()
        port = SymPort(name, lx, ly, direction,
                       label_dx=ldx, label_dy=ldy,
                       global_net=global_net)
        self.symbol.ports.append(port)
        self._modified = True
        self._redraw_all()
        if self._port_queue:
            next_name = self._port_queue[0][0]
            remaining = len(self._port_queue)
            self.status_var.set(
                f'Placed "{name}" — click to place "{next_name}" '
                f'({remaining} remaining)')
        else:
            self.status_var.set(f'Placed "{name}" — all ports placed')
            self._switch_to_select()

    def _open_port_dialog(self):
        """Show port-name/direction dialog; queue ports for canvas placement."""
        dlg = tk.Toplevel(self.master)
        dlg.title('Add Ports')
        dlg.transient(self.master)
        dlg.grab_set()
        dlg.resizable(False, False)

        # ── Names entry ──────────────────────────────────────────
        top = tk.Frame(dlg, padx=12, pady=8)
        top.pack(fill=tk.X)
        tk.Label(top, text='Port name(s):', anchor=tk.W).pack(fill=tk.X)
        tk.Label(top, text='(space-delimited for multiple)',
                 font=('Arial', 8), fg='gray', anchor=tk.W).pack(fill=tk.X)
        names_var = tk.StringVar()
        names_ent = tk.Entry(top, textvariable=names_var, width=32)
        names_ent.pack(fill=tk.X, pady=(4, 0))
        names_ent.focus_set()

        # ── Direction radios ─────────────────────────────────────
        dir_lf = tk.LabelFrame(dlg, text='Direction', padx=8, pady=4)
        dir_lf.pack(fill=tk.X, padx=12, pady=4)
        dir_var = tk.StringVar(value='input')
        for dval, dlabel in [('input', 'Input  (label right)'),
                              ('output', 'Output  (label left)'),
                              ('inputOutput', 'InputOutput  (label left)')]:
            tk.Radiobutton(dir_lf, text=dlabel,
                           variable=dir_var, value=dval).pack(anchor=tk.W)

        global_var = tk.BooleanVar(value=False)
        tk.Checkbutton(
            dlg,
            text='Bind to global net (uses port name)',
            variable=global_var
        ).pack(anchor=tk.W, padx=20, pady=(0, 2))

        # ── Button row ───────────────────────────────────────────
        btn_frame = tk.Frame(dlg, padx=12, pady=8)
        btn_frame.pack(fill=tk.X)

        result = [False]
        def ok(event=None):
            result[0] = True
            dlg.destroy()
        def cancel(event=None):
            dlg.destroy()

        tk.Button(btn_frame, text='OK', command=ok,
                  width=10, default=tk.ACTIVE).pack(side=tk.LEFT, padx=(0, 4))
        tk.Button(btn_frame, text='Cancel', command=cancel,
                  width=8).pack(side=tk.LEFT)

        dlg.bind('<Return>', ok)
        dlg.bind('<Escape>', cancel)
        dlg.wait_window()

        if not result[0]:
            return
        raw = names_var.get().strip()
        if not raw:
            return

        direction  = dir_var.get()
        port_names = raw.split()
        self._port_queue = [(n, direction, bool(global_var.get()))
                    for n in port_names]

        # Switch to PORT tool and prompt user to click canvas
        self.tool = self.TOOL_PORT
        self._tool_var.set(self.TOOL_PORT)
        first = self._port_queue[0][0]
        self.status_var.set(
            f'Click canvas to place "{first}" '
            f'({len(self._port_queue)} port(s) queued) — Esc to cancel')

    def _handle_bbox_click(self, lx, ly):
        if self._bbox_corner is None:
            self._bbox_corner = (lx, ly)
            self.status_var.set(
                f'Boundary corner 1 at ({lx}, {ly}) — click opposite corner')
        else:
            x0, y0 = self._bbox_corner
            self._snapshot()
            self.symbol.boundary = SymBoundary(
                min(x0, lx), min(y0, ly), max(x0, lx), max(y0, ly))
            self._bbox_corner = None
            self._modified = True
            self._clear_ghosts()
            self._redraw_all()
            self.status_var.set('Boundary box placed')
            self._switch_to_select()

    def _handle_rect_click(self, lx, ly):
        if self._rect_corner is None:
            self._rect_corner = (lx, ly)
            self.status_var.set(
                f'Rect corner 1 at ({lx}, {ly}) — click opposite corner')
        else:
            x0, y0 = self._rect_corner
            self._snapshot()
            rect = SymRect(min(x0, lx), min(y0, ly), max(x0, lx), max(y0, ly))
            self.symbol.rects.append(rect)
            self._rect_corner = None
            self._modified = True
            self._clear_ghosts()
            self._redraw_all()
            self.status_var.set('Rectangle placed')
            self._switch_to_select()

    def _handle_triangle_click(self, lx, ly):
        self._triangle_pts.append((lx, ly))
        if len(self._triangle_pts) < 3:
            self.status_var.set(
                f'Triangle: vertex {len(self._triangle_pts)} at ({lx}, {ly}) — click next vertex')
            return
        self._snapshot()
        tri = SymTriangle(self._triangle_pts[0], self._triangle_pts[1], self._triangle_pts[2])
        self.symbol.triangles.append(tri)
        self._triangle_pts = []
        self._modified = True
        self._clear_ghosts()
        self._redraw_all()
        self.status_var.set('Triangle placed')
        self._switch_to_select()

    def _handle_spline_click(self, lx, ly):
        self._spline_pts.append((lx, ly))
        if len(self._spline_pts) >= 2:
            self.status_var.set(
                f'Spline: {len(self._spline_pts)} pts — click to add, '
                'double-click or right-click to finish')

    def _finish_spline(self):
        if len(self._spline_pts) >= 2:
            self._snapshot()
            line = SymLine(list(self._spline_pts), smooth=True)
            self.symbol.lines.append(line)
            self._modified = True
        self._spline_pts = []
        self._clear_ghosts()
        self._redraw_all()
        self._switch_to_select()

    # ── Double-click / Right-click ────────────────────────────────────────

    def _on_double_click(self, event):
        if self.tool == self.TOOL_LINE and len(self._line_pts) >= 2:
            self._finish_line()
            return
        if self.tool == self.TOOL_SPLINE and len(self._spline_pts) >= 2:
            self._finish_spline()
            return

        sx, sy = event.x, event.y
        kind, obj = self._hit_test(sx, sy)

        if kind in ('port', 'port_label') and obj:
            self._inline_edit_port_name(obj)
        elif kind == 'text' and obj:
            self._inline_edit_text(obj)
        elif kind in ('line', 'line_pt') and obj:
            line_obj = obj if kind == 'line' else obj[0]
            self._edit_line_dialog(line_obj)
        elif kind in ('circle', 'circle_center') and obj:
            self._edit_circle_dialog(obj)
        elif kind == 'arc' and obj:
            self._edit_arc_dialog(obj)
        elif kind in ('triangle', 'triangle_vertex') and obj:
            tri_obj = obj if kind == 'triangle' else obj[0]
            self._edit_triangle_dialog(tri_obj)

    # ── Right-click: context menu or drag-zoom ────────────────────────────

    def _on_right_press(self, event):
        # Finish line/spline tool on right click
        if self.tool == self.TOOL_LINE and len(self._line_pts) >= 2:
            self._finish_line()
            return
        if self.tool == self.TOOL_SPLINE and len(self._spline_pts) >= 2:
            self._finish_spline()
            return
        self._right_drag_start = (event.x, event.y)
        self._right_dragged = False

    def _on_right_drag(self, event):
        if self._right_drag_start is None:
            return
        sx, sy = event.x, event.y
        x0, y0 = self._right_drag_start
        if abs(sx - x0) > 5 or abs(sy - y0) > 5:
            self._right_dragged = True
        if self._right_dragged:
            if self._right_drag_rect:
                self.canvas.delete(self._right_drag_rect)
            self._right_drag_rect = self.canvas.create_rectangle(
                x0, y0, sx, sy,
                outline='#ff4444', dash=(4, 4), width=2)

    def _on_right_release(self, event):
        if self._right_drag_rect:
            self.canvas.delete(self._right_drag_rect)
            self._right_drag_rect = None

        if self._right_dragged and self._right_drag_start:
            # Zoom to dragged rectangle
            x0, y0 = self._right_drag_start
            x1, y1 = event.x, event.y
            if abs(x1 - x0) > 10 and abs(y1 - y0) > 10:
                lx0, ly0 = self._to_local(min(x0, x1), min(y0, y1))
                lx1, ly1 = self._to_local(max(x0, x1), max(y0, y1))
                self._zoom_to_local_rect(lx0, ly0, lx1, ly1)
        elif not self._right_dragged:
            # Right-click context menu
            self._show_context_menu(event)

        self._right_drag_start = None
        self._right_dragged = False

    def _show_context_menu(self, event):
        sx, sy = event.x, event.y
        kind, obj = self._hit_test(sx, sy)
        copy_kind, copy_obj = self._normalize_context_target(kind, obj)

        menu = tk.Menu(self.canvas, tearoff=0)
        if copy_kind and copy_obj and (copy_kind, copy_obj.uid) in self._selected and self._selected:
            menu.add_command(label=f'Copy Selection ({len(self._selected)})',
                             command=self._start_copy_place_from_selection)
            menu.add_separator()
        elif copy_kind and copy_obj:
            menu.add_command(label='Copy Object',
                             command=lambda k=copy_kind, o=copy_obj: self._start_copy_place_from_object(k, o))
            menu.add_separator()
        elif self._selected:
            menu.add_command(label=f'Copy Selection ({len(self._selected)})',
                             command=self._start_copy_place_from_selection)
            menu.add_separator()

        if kind and obj:
            if kind in ('port', 'port_label'):
                menu.add_command(label=f'Edit Port "{obj.name}"…',
                                 command=lambda: self._edit_port_dialog(obj))
                menu.add_command(label='Delete Port',
                                 command=lambda: self._delete_obj('port', obj))
            elif kind == 'text':
                menu.add_command(label='Edit Text…',
                                 command=lambda: self._edit_text_dialog(obj))
                menu.add_command(label='Delete Text',
                                 command=lambda: self._delete_obj('text', obj))
            elif kind in ('line', 'line_pt'):
                lo = obj if kind == 'line' else obj[0]
                menu.add_command(label='Edit Line…',
                                 command=lambda: self._edit_line_dialog(lo))
                menu.add_command(label='Delete Line',
                                 command=lambda: self._delete_obj('line', lo))
            elif kind in ('circle', 'circle_center'):
                menu.add_command(label='Edit Circle…',
                                 command=lambda: self._edit_circle_dialog(obj))
                menu.add_command(label='Delete Circle',
                                 command=lambda: self._delete_obj('circle', obj))
            elif kind == 'arc':
                menu.add_command(label='Edit Arc…',
                                 command=lambda: self._edit_arc_dialog(obj))
                menu.add_command(label='Delete Arc',
                                 command=lambda: self._delete_obj('arc', obj))
            elif kind == 'rect':
                menu.add_command(label='Delete Rectangle',
                                 command=lambda: self._delete_obj('rect', obj))
            elif kind in ('triangle', 'triangle_vertex'):
                tobj = obj if kind == 'triangle' else obj[0]
                menu.add_command(label='Edit Triangle…',
                                 command=lambda o=tobj: self._edit_triangle_dialog(o))
                menu.add_command(label='Delete Triangle',
                                 command=lambda o=tobj: self._delete_obj('triangle', o))
        menu.add_separator()
        menu.add_command(label='Symbol Properties…', command=self._open_symbol_props)
        menu.tk_popup(event.x_root, event.y_root)

    def _normalize_context_target(self, kind, obj):
        """Map hit-test variants to a concrete copyable object kind."""
        if not kind or obj is None:
            return None, None
        if kind in ('line_pt', 'triangle_vertex'):
            return ('line', obj[0]) if kind == 'line_pt' else ('triangle', obj[0])
        if kind in ('port_label',):
            return ('port', obj)
        if kind in ('circle_center',):
            return ('circle', obj)
        if kind in ('port', 'line', 'circle', 'arc', 'text', 'rect', 'triangle'):
            return kind, obj
        return None, None

    def _copy_single_obj(self, kind, obj):
        """Duplicate one object with standard copy offset and select it."""
        self._snapshot()
        offset = GRID_SIZE
        result = self._duplicate_obj(kind, obj, offset, offset)
        if not result:
            self.status_var.set('Nothing to copy')
            return
        new_kind, new_obj = result
        self._selected = {(new_kind, new_obj.uid)}
        self._modified = True
        self._redraw_all()
        self.status_var.set('Copied 1 item')

    def _start_copy_place_from_selection(self):
        """Start right-click copy placement mode from current selection."""
        sources = []
        for kind, uid in list(self._selected):
            obj = self._get_obj(kind, uid)
            if obj is None:
                continue
            if kind in ('port', 'line', 'circle', 'arc', 'text', 'rect', 'triangle'):
                sources.append((kind, obj))
        if not sources:
            self.status_var.set('Nothing selected to copy')
            return
        self._start_copy_place_mode(sources)

    def _start_copy_place_from_object(self, kind, obj):
        """Start right-click copy placement mode from one object."""
        self._start_copy_place_mode([(kind, obj)])

    def _start_copy_place_mode(self, sources):
        """Enable ghost copy mode; click to place copies at cursor."""
        self._copy_place_sources = list(sources)
        self._copy_place_anchor = self._copy_sources_anchor(self._copy_place_sources)
        self.tool = self.TOOL_SELECT
        self._tool_var.set(self.TOOL_SELECT)
        self._clear_ghosts()
        self.status_var.set('Copy: move cursor and click to place')

    def _copy_sources_anchor(self, sources):
        """Return a stable anchor (center of source bounds) for ghost placement."""
        xs, ys = [], []
        for kind, obj in sources:
            if kind == 'port':
                xs.append(obj.x); ys.append(obj.y)
            elif kind == 'line':
                for px, py in obj.points:
                    xs.append(px); ys.append(py)
            elif kind == 'circle':
                xs.extend([obj.cx - obj.r, obj.cx + obj.r])
                ys.extend([obj.cy - obj.r, obj.cy + obj.r])
            elif kind == 'arc':
                ax1, ay1, ax2, ay2 = self._arc_visible_bbox(obj)
                xs.extend([ax1, ax2]); ys.extend([ay1, ay2])
            elif kind == 'text':
                xs.append(obj.x); ys.append(obj.y)
            elif kind == 'rect':
                xs.extend([obj.x1, obj.x2]); ys.extend([obj.y1, obj.y2])
            elif kind == 'triangle':
                for px, py in obj.points:
                    xs.append(px); ys.append(py)
        if not xs or not ys:
            return (0, 0)
        return ((min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2)

    def _draw_copy_place_ghost(self, lx, ly):
        """Draw ghosted copies translated so source anchor is at (lx, ly)."""
        if not self._copy_place_sources or self._copy_place_anchor is None:
            return
        ax, ay = self._copy_place_anchor
        dx = lx - ax
        dy = ly - ay
        for kind, obj in self._copy_place_sources:
            if kind == 'port':
                sx, sy = self._to_screen(obj.x + dx, obj.y + dy)
                h = max(3, HALF_GRID * self.zoom * 0.6)
                g = self.canvas.create_rectangle(
                    sx - h, sy - h, sx + h, sy + h,
                    fill=self.PORT_COLORS.get(obj.direction, '#00aa00'),
                    outline='black', dash=(3, 3), stipple='gray50', tags='ghost')
                self._ghost_items.append(g)
                ldx = obj.label_dx * self.zoom
                ldy = -obj.label_dy * self.zoom
                lbl_anchor = self._port_label_anchor_tk(obj)
                lbl_angle = self._port_label_angle(obj)
                fs = max(7, int(9 * self.zoom))
                g2 = self.canvas.create_text(
                    sx + ldx, sy + ldy, text=obj.name,
                    font=('Arial', fs, 'bold'), fill='#666666',
                    anchor=lbl_anchor, angle=lbl_angle, tags='ghost')
                self._ghost_items.append(g2)
            elif kind == 'line':
                coords = []
                for px, py in obj.points:
                    sxx, syy = self._to_screen(px + dx, py + dy)
                    coords.extend([sxx, syy])
                if len(coords) >= 4:
                    g = self.canvas.create_line(
                        *coords, fill='#666666', width=max(1, obj.width),
                        smooth=obj.smooth, dash=(4, 4), tags='ghost')
                    self._ghost_items.append(g)
            elif kind == 'circle':
                scx, scy = self._to_screen(obj.cx + dx, obj.cy + dy)
                sr = obj.r * self.zoom
                g = self.canvas.create_oval(
                    scx - sr, scy - sr, scx + sr, scy + sr,
                    outline='#666666', width=max(1, obj.width), dash=(4, 4), tags='ghost')
                self._ghost_items.append(g)
            elif kind == 'arc':
                scx, scy = self._to_screen(obj.cx + dx, obj.cy + dy)
                sr = obj.r * self.zoom
                g = self.canvas.create_arc(
                    scx - sr, scy - sr, scx + sr, scy + sr,
                    start=obj.start, extent=obj.extent,
                    style=tk.ARC, outline='#666666',
                    width=max(1, obj.width), dash=(4, 4), tags='ghost')
                self._ghost_items.append(g)
            elif kind == 'text':
                sx, sy = self._to_screen(obj.x + dx, obj.y + dy)
                fw = 'bold' if getattr(obj, 'bold', False) else 'normal'
                g = self.canvas.create_text(
                    sx, sy, text=obj.text,
                    font=('Arial', max(7, int(obj.font_size * self.zoom)), fw),
                    fill='#666666', anchor=tk.CENTER, tags='ghost')
                self._ghost_items.append(g)
            elif kind == 'rect':
                sx1, sy1 = self._to_screen(obj.x1 + dx, obj.y1 + dy)
                sx2, sy2 = self._to_screen(obj.x2 + dx, obj.y2 + dy)
                g = self.canvas.create_rectangle(
                    sx1, sy1, sx2, sy2,
                    outline='#666666', width=max(1, obj.width), dash=(4, 4), tags='ghost')
                self._ghost_items.append(g)
            elif kind == 'triangle':
                coords = []
                for px, py in obj.points:
                    sxx, syy = self._to_screen(px + dx, py + dy)
                    coords.extend([sxx, syy])
                g = self.canvas.create_polygon(
                    *coords, outline='#666666', fill='',
                    width=max(1, obj.width), dash=(4, 4), tags='ghost')
                self._ghost_items.append(g)

    def _place_copied_objects(self, lx, ly):
        """Commit copies from ghost mode at snapped point (lx, ly)."""
        if not self._copy_place_sources or self._copy_place_anchor is None:
            return
        ax, ay = self._copy_place_anchor
        dx = lx - ax
        dy = ly - ay
        self._snapshot()
        new_selection = set()
        for kind, obj in self._copy_place_sources:
            result = self._duplicate_obj(kind, obj, dx, dy)
            if result:
                nk, nobj = result
                new_selection.add((nk, nobj.uid))
        self._selected = new_selection
        self._copy_place_sources = []
        self._copy_place_anchor = None
        self._modified = True
        self._clear_ghosts()
        self._redraw_all()
        self.status_var.set(f'Copied {len(new_selection)} item(s)')

    # ═══════════════════════════════════════════ SELECTION OPERATIONS ════

    def _delete_selected(self):
        if not self._selected:
            return
        self._snapshot()
        for kind, uid in list(self._selected):
            if kind == 'port':
                self.symbol.ports = [p for p in self.symbol.ports if p.uid != uid]
            elif kind == 'line':
                self.symbol.lines = [l for l in self.symbol.lines if l.uid != uid]
            elif kind == 'circle':
                self.symbol.circles = [c for c in self.symbol.circles
                                       if c.uid != uid]
            elif kind == 'arc':
                self.symbol.arcs = [a for a in self.symbol.arcs if a.uid != uid]
            elif kind == 'text':
                self.symbol.texts = [t for t in self.symbol.texts if t.uid != uid]
            elif kind == 'rect':
                self.symbol.rects = [r for r in self.symbol.rects if r.uid != uid]
            elif kind == 'triangle':
                self.symbol.triangles = [t for t in self.symbol.triangles if t.uid != uid]
        self._selected.clear()
        self._modified = True
        self._redraw_all()

    def _delete_obj(self, kind, obj):
        self._snapshot()
        if kind == 'port':
            self.symbol.ports = [p for p in self.symbol.ports if p is not obj]
        elif kind == 'line':
            self.symbol.lines = [l for l in self.symbol.lines if l is not obj]
        elif kind == 'circle':
            self.symbol.circles = [c for c in self.symbol.circles if c is not obj]
        elif kind == 'arc':
            self.symbol.arcs = [a for a in self.symbol.arcs if a is not obj]
        elif kind == 'text':
            self.symbol.texts = [t for t in self.symbol.texts if t is not obj]
        elif kind == 'rect':
            self.symbol.rects = [r for r in self.symbol.rects if r is not obj]
        elif kind == 'triangle':
            self.symbol.triangles = [t for t in self.symbol.triangles if t is not obj]
        self._modified = True
        self._redraw_all()

    def _copy_selected(self):
        """Duplicate selected items with a small offset."""
        if not self._selected:
            self.status_var.set('Nothing selected to copy')
            return
        self._snapshot()
        offset = GRID_SIZE
        new_selection = set()
        for kind, uid in list(self._selected):
            obj = self._get_obj(kind, uid)
            if obj is None:
                continue
            result = self._duplicate_obj(kind, obj, offset, offset)
            if result:
                new_kind, new_obj = result
                new_selection.add((new_kind, new_obj.uid))
        self._selected = new_selection
        self._modified = True
        self._redraw_all()
        self.status_var.set(f'Copied {len(new_selection)} item(s)')

    def _duplicate_obj(self, kind, obj, dx, dy):
        """Create a copy of obj offset by (dx, dy). Returns (kind, new_obj)."""
        if kind == 'port':
            p = SymPort(obj.name, obj.x + dx, obj.y + dy,
                        obj.direction, obj.label_dx, obj.label_dy,
                        getattr(obj, 'global_net', False),
                        getattr(obj, 'label_anchor', None),
                        getattr(obj, 'label_angle', 0))
            self.symbol.ports.append(p)
            return ('port', p)
        elif kind == 'line':
            l = SymLine([(px + dx, py + dy) for px, py in obj.points],
                        obj.width)
            self.symbol.lines.append(l)
            return ('line', l)
        elif kind == 'circle':
            c = SymCircle(obj.cx + dx, obj.cy + dy, obj.r, obj.width)
            self.symbol.circles.append(c)
            return ('circle', c)
        elif kind == 'arc':
            a = SymArc(obj.cx + dx, obj.cy + dy, obj.r,
                       obj.start, obj.extent)
            self.symbol.arcs.append(a)
            return ('arc', a)
        elif kind == 'text':
            t = SymText(obj.x + dx, obj.y + dy, obj.text,
                        obj.font_size, getattr(obj, 'bold', False))
            self.symbol.texts.append(t)
            return ('text', t)
        elif kind == 'rect':
            r = SymRect(obj.x1 + dx, obj.y1 + dy, obj.x2 + dx, obj.y2 + dy,
                        obj.width)
            self.symbol.rects.append(r)
            return ('rect', r)
        elif kind == 'triangle':
            pts = [(px + dx, py + dy) for px, py in obj.points]
            t = SymTriangle(pts[0], pts[1], pts[2], obj.width, obj.filled)
            self.symbol.triangles.append(t)
            return ('triangle', t)
        return None

    def _flip_h_selected(self):
        """Flip selected items horizontally about their bounding-box center."""
        if not self._selected:
            self.status_var.set('Nothing selected to flip')
            return
        self._snapshot()
        x0, y0, x1, y1 = self._sel_bbox()
        cx = (x0 + x1) / 2
        for kind, uid in self._selected:
            obj = self._get_obj(kind, uid)
            if obj is None:
                continue
            if kind == 'port':
                obj.x = 2 * cx - obj.x
                obj.label_dx = -obj.label_dx
            elif kind == 'line':
                obj.points = [(2 * cx - px, py) for px, py in obj.points]
            elif kind == 'circle':
                obj.cx = 2 * cx - obj.cx
            elif kind == 'arc':
                obj.cx = 2 * cx - obj.cx
                obj.start = 180 - obj.start
                obj.extent = -obj.extent
            elif kind == 'text':
                obj.x = 2 * cx - obj.x
            elif kind == 'rect':
                new_x1 = 2 * cx - obj.x2
                new_x2 = 2 * cx - obj.x1
                obj.x1, obj.x2 = new_x1, new_x2
            elif kind == 'triangle':
                obj.points = [(2 * cx - px, py) for px, py in obj.points]
            elif kind == 'boundary':
                new_x1 = 2 * cx - obj.x2
                new_x2 = 2 * cx - obj.x1
                obj.x1, obj.x2 = new_x1, new_x2
        # Flip scalar anchors if selected
        if ('inst_label', 0) in self._selected:
            self.symbol.instance_label_dx = (
                2 * cx - self.symbol.instance_label_dx)
        if ('prop_anchor', 0) in self._selected:
            self.symbol.prop_anchor_dx = (
                2 * cx - self.symbol.prop_anchor_dx)
        if ('cell_label', 0) in self._selected:
            self.symbol.cell_name_anchor_dx = (
                2 * cx - self.symbol.cell_name_anchor_dx)
        self._modified = True
        self._redraw_all()
        self.status_var.set('Flipped horizontally')

    def _flip_v_selected(self):
        """Flip selected items vertically about their bounding-box center."""
        if not self._selected:
            self.status_var.set('Nothing selected to flip')
            return
        self._snapshot()
        x0, y0, x1, y1 = self._sel_bbox()
        cy = (y0 + y1) / 2
        for kind, uid in self._selected:
            obj = self._get_obj(kind, uid)
            if obj is None:
                continue
            if kind == 'port':
                obj.y = 2 * cy - obj.y
                obj.label_dy = -obj.label_dy
            elif kind == 'line':
                obj.points = [(px, 2 * cy - py) for px, py in obj.points]
            elif kind == 'circle':
                obj.cy = 2 * cy - obj.cy
            elif kind == 'arc':
                obj.cy = 2 * cy - obj.cy
                obj.start = -obj.start
                obj.extent = -obj.extent
            elif kind == 'text':
                obj.y = 2 * cy - obj.y
            elif kind == 'rect':
                new_y1 = 2 * cy - obj.y2
                new_y2 = 2 * cy - obj.y1
                obj.y1, obj.y2 = new_y1, new_y2
            elif kind == 'triangle':
                obj.points = [(px, 2 * cy - py) for px, py in obj.points]
            elif kind == 'boundary':
                new_y1 = 2 * cy - obj.y2
                new_y2 = 2 * cy - obj.y1
                obj.y1, obj.y2 = new_y1, new_y2
        # Flip scalar anchors if selected
        if ('inst_label', 0) in self._selected:
            self.symbol.instance_label_dy = (
                2 * cy - self.symbol.instance_label_dy)
        if ('prop_anchor', 0) in self._selected:
            self.symbol.prop_anchor_dy = (
                2 * cy - self.symbol.prop_anchor_dy)
        if ('cell_label', 0) in self._selected:
            self.symbol.cell_name_anchor_dy = (
                2 * cy - self.symbol.cell_name_anchor_dy)
        self._modified = True
        self._redraw_all()
        self.status_var.set('Flipped vertically')

    # ── Move mode (via 'm' key) ──────────────────────────────────────────

    def _start_move_mode(self):
        """Enter move mode: selected items follow cursor until click."""
        if not self._selected:
            self.status_var.set('Nothing selected to move')
            return
        self._move_mode = True
        self._move_save = self.symbol.to_dict()
        self._move_last_pos = None
        self.status_var.set('Move mode — click to place, Escape to cancel')

    def _commit_move_mode(self):
        """Commit the move and exit move mode."""
        if self._move_save:
            self._snapshot_from_dict(self._move_save)
        self._move_mode = False
        self._move_save = None
        self._move_last_pos = None
        self._modified = True
        self._redraw_all()
        self.status_var.set('Move committed')

    # ════════════════════════════════════════════ INLINE EDITING ════

    def _destroy_inline_entry(self):
        """Remove the in-canvas Entry overlay if present.
        Unbinds FocusOut first to prevent commit re-entrancy."""
        if self._inline_entry is not None:
            entry  = self._inline_entry
            win_id = self._inline_win_id
            self._inline_entry  = None
            self._inline_win_id = None
            try:
                entry.unbind('<FocusOut>')
                entry.destroy()
            except Exception:
                pass
            try:
                self.canvas.delete(win_id)
            except Exception:
                pass

    def _inline_edit_text(self, txt):
        """Place an Entry widget over a text object for inline editing."""
        self._destroy_inline_entry()
        sx, sy = self._to_screen(txt.x, txt.y)
        var = tk.StringVar(value=txt.text)
        entry = tk.Entry(self.canvas, textvariable=var,
                     font=('Arial',
                         max(9, int(txt.font_size * self.zoom)),
                         'bold' if getattr(txt, 'bold', False) else 'normal'),
                         width=max(10, len(txt.text) + 4),
                         relief=tk.SOLID, bd=1,
                         highlightthickness=1,
                         highlightbackground='#2244cc')
        win_id = self.canvas.create_window(sx, sy, window=entry, anchor=tk.CENTER)
        self._inline_entry  = entry
        self._inline_win_id = win_id
        entry.select_range(0, tk.END)
        entry.focus_set()

        committed = [False]

        def commit(event=None):
            if committed[0]:
                return
            committed[0] = True
            new_text = var.get().strip()
            if new_text and new_text != txt.text:
                self._snapshot()
                txt.text = new_text
                self._modified = True
            self._destroy_inline_entry()
            self._redraw_all()

        def cancel(event=None):
            if committed[0]:
                return
            committed[0] = True
            self._destroy_inline_entry()
            self._redraw_all()

        entry.bind('<Return>',   commit)
        entry.bind('<KP_Enter>', commit)
        entry.bind('<Escape>',   cancel)
        entry.bind('<FocusOut>', commit)

    def _inline_edit_port_name(self, port):
        """Place an Entry widget over a port label for inline name editing."""
        self._destroy_inline_entry()
        label_lx = port.x + port.label_dx
        label_ly = port.y + port.label_dy
        sx, sy   = self._to_screen(label_lx, label_ly)
        var   = tk.StringVar(value=port.name)
        fs    = max(9, int(9 * self.zoom))
        entry = tk.Entry(self.canvas, textvariable=var,
                         font=('Arial', fs, 'bold'),
                         width=max(8, len(port.name) + 4),
                         relief=tk.SOLID, bd=1,
                         highlightthickness=1,
                         highlightbackground='#005500')
        anchor = self._port_label_anchor_tk(port)
        win_id = self.canvas.create_window(sx, sy, window=entry, anchor=anchor)
        self._inline_entry  = entry
        self._inline_win_id = win_id
        entry.select_range(0, tk.END)
        entry.focus_set()

        committed = [False]

        def commit(event=None):
            if committed[0]:
                return
            committed[0] = True
            new_name = var.get().strip()
            if new_name and new_name != port.name:
                self._snapshot()
                port.name = new_name
                self._modified = True
            self._destroy_inline_entry()
            self._redraw_all()

        def cancel(event=None):
            if committed[0]:
                return
            committed[0] = True
            self._destroy_inline_entry()
            self._redraw_all()

        entry.bind('<Return>',   commit)
        entry.bind('<KP_Enter>', commit)
        entry.bind('<Escape>',   cancel)
        entry.bind('<FocusOut>', commit)

    # ═══════════════════════════════════════════════ EDIT DIALOGS ════

    def _edit_port_dialog(self, port):
        dlg = tk.Toplevel(self.master)
        dlg.title(f'Edit Port — {port.name}')
        dlg.transient(self.master)
        dlg.grab_set()
        dlg.geometry('320x240')
        dlg.resizable(False, False)
        row = 0

        tk.Label(dlg, text='Name:').grid(row=row, column=0,
                                         sticky=tk.W, padx=10, pady=4)
        name_var = tk.StringVar(value=port.name)
        tk.Entry(dlg, textvariable=name_var, width=20).grid(
            row=row, column=1, padx=10, pady=4)

        row += 1
        tk.Label(dlg, text='X:').grid(row=row, column=0,
                                       sticky=tk.W, padx=10, pady=4)
        x_var = tk.StringVar(value=str(port.x))
        tk.Entry(dlg, textvariable=x_var, width=20).grid(
            row=row, column=1, padx=10, pady=4)

        row += 1
        tk.Label(dlg, text='Y:').grid(row=row, column=0,
                                       sticky=tk.W, padx=10, pady=4)
        y_var = tk.StringVar(value=str(port.y))
        tk.Entry(dlg, textvariable=y_var, width=20).grid(
            row=row, column=1, padx=10, pady=4)

        row += 1
        tk.Label(dlg, text='Direction:').grid(row=row, column=0,
                                               sticky=tk.W, padx=10, pady=4)
        dir_var = tk.StringVar(value=port.direction)
        ttk.Combobox(dlg, textvariable=dir_var,
                      values=['input', 'output', 'inputOutput'],
                      state='readonly', width=17).grid(
            row=row, column=1, padx=10, pady=4)

        row += 1
        tk.Label(dlg, text='Label DX:').grid(row=row, column=0,
                                              sticky=tk.W, padx=10, pady=4)
        ldx_var = tk.StringVar(value=str(port.label_dx))
        tk.Entry(dlg, textvariable=ldx_var, width=20).grid(
            row=row, column=1, padx=10, pady=4)

        row += 1
        tk.Label(dlg, text='Label DY:').grid(row=row, column=0,
                                              sticky=tk.W, padx=10, pady=4)
        ldy_var = tk.StringVar(value=str(port.label_dy))
        tk.Entry(dlg, textvariable=ldy_var, width=20).grid(
            row=row, column=1, padx=10, pady=4)

        def do_apply():
            try:
                self._snapshot()
                port.name      = name_var.get().strip() or port.name
                port.x         = float(x_var.get())
                port.y         = float(y_var.get())
                port.direction = dir_var.get()
                port.label_dx  = float(ldx_var.get())
                port.label_dy  = float(ldy_var.get())
                port.global_net = bool(global_var.get())
                self._modified = True
                self._redraw_all()
            except ValueError:
                messagebox.showerror('Invalid Value',
                                     'Please enter valid numbers.', parent=dlg)

        def do_ok():
            do_apply()
            dlg.destroy()

        row += 1
        global_var = tk.BooleanVar(value=bool(getattr(port, 'global_net', False)))
        tk.Checkbutton(
            dlg,
            text='Bind to global net (uses port name)',
            variable=global_var
        ).grid(row=row, column=0, columnspan=2,
               sticky=tk.W, padx=10, pady=4)

        row += 1
        btn_frame = tk.Frame(dlg)
        btn_frame.grid(row=row, column=0, columnspan=2, pady=8)
        tk.Button(btn_frame, text='Apply', command=do_apply, width=10).pack(
            side=tk.LEFT, padx=6)
        tk.Button(btn_frame, text='OK', command=do_ok, width=10).pack(
            side=tk.LEFT, padx=6)
        dlg.bind('<Return>', lambda e: do_ok())
        dlg.bind('<Escape>', lambda e: dlg.destroy())

    def _edit_text_dialog(self, txt):
        dlg = tk.Toplevel(self.master)
        dlg.title('Edit Text')
        dlg.transient(self.master)
        dlg.grab_set()
        dlg.geometry('340x240')
        dlg.resizable(False, False)
        dlg.columnconfigure(1, weight=1)

        row = 0
        tk.Label(dlg, text='Text:').grid(row=row, column=0,
                                          sticky=tk.W, padx=10, pady=4)
        text_var = tk.StringVar(value=txt.text)
        tk.Entry(dlg, textvariable=text_var, width=25).grid(
            row=row, column=1, padx=10, pady=4)

        row += 1
        tk.Label(dlg, text='Font Size:').grid(row=row, column=0,
                                               sticky=tk.W, padx=10, pady=4)
        fs_var = tk.StringVar(value=str(txt.font_size))
        tk.Entry(dlg, textvariable=fs_var, width=25).grid(
            row=row, column=1, padx=10, pady=4)

        row += 1
        bold_var = tk.BooleanVar(value=bool(getattr(txt, 'bold', False)))
        tk.Checkbutton(
            dlg,
            text='Bold',
            variable=bold_var
        ).grid(row=row, column=0, columnspan=2,
               sticky=tk.W, padx=10, pady=4)

        row += 1
        tk.Label(dlg, text='X:').grid(row=row, column=0,
                                       sticky=tk.W, padx=10, pady=4)
        x_var = tk.StringVar(value=str(txt.x))
        tk.Entry(dlg, textvariable=x_var, width=25).grid(
            row=row, column=1, padx=10, pady=4)

        row += 1
        tk.Label(dlg, text='Y:').grid(row=row, column=0,
                                       sticky=tk.W, padx=10, pady=4)
        y_var = tk.StringVar(value=str(txt.y))
        tk.Entry(dlg, textvariable=y_var, width=25).grid(
            row=row, column=1, padx=10, pady=4)

        def apply():
            try:
                self._snapshot()
                txt.text      = text_var.get() or txt.text
                txt.font_size = int(fs_var.get())
                txt.bold      = bool(bold_var.get())
                txt.x         = float(x_var.get())
                txt.y         = float(y_var.get())
                self._modified = True
                self._redraw_all()
                dlg.destroy()
            except ValueError:
                messagebox.showerror('Invalid Value',
                                     'Enter valid numbers.', parent=dlg)

        row += 1
        tk.Button(dlg, text='Apply', command=apply, width=12).grid(
            row=row, column=0, columnspan=2, pady=8)
        dlg.bind('<Return>', lambda e: apply())
        dlg.bind('<Escape>', lambda e: dlg.destroy())

    def _edit_line_dialog(self, line_obj):
        dlg = tk.Toplevel(self.master)
        dlg.title('Edit Line')
        dlg.transient(self.master)
        dlg.grab_set()
        dlg.geometry('300x290')
        dlg.resizable(False, True)

        tk.Label(dlg, text='Line Width:').pack(pady=(10, 2))
        w_var = tk.StringVar(value=str(line_obj.width))
        tk.Entry(dlg, textvariable=w_var, width=10).pack(pady=2)

        tk.Label(dlg, text='Points (one per line, x y):').pack(pady=(10, 2))
        pts_text = tk.Text(dlg, width=30, height=6)
        pts_text.pack(padx=10, pady=2)
        for px, py in line_obj.points:
            pts_text.insert(tk.END, f'{px} {py}\n')

        def apply():
            try:
                self._snapshot()
                line_obj.width = float(w_var.get())
                pts = []
                for ln in pts_text.get('1.0', tk.END).strip().splitlines():
                    parts = ln.split()
                    if len(parts) >= 2:
                        pts.append((float(parts[0]), float(parts[1])))
                if len(pts) >= 2:
                    line_obj.points = pts
                self._modified = True
                self._redraw_all()
                dlg.destroy()
            except ValueError:
                messagebox.showerror('Invalid', 'Enter valid numbers.',
                                     parent=dlg)

        tk.Button(dlg, text='Apply', command=apply, width=12).pack(pady=8)
        dlg.bind('<Return>', lambda e: apply())
        dlg.bind('<Escape>', lambda e: dlg.destroy())

    def _edit_circle_dialog(self, circ):
        dlg = tk.Toplevel(self.master)
        dlg.title('Edit Circle')
        dlg.transient(self.master)
        dlg.grab_set()
        dlg.geometry('280x220')
        dlg.resizable(False, False)

        fields = [('Center X:', str(circ.cx)), ('Center Y:', str(circ.cy)),
                  ('Radius:', str(circ.r)), ('Line width:', str(circ.width))]
        vars_ = []
        for i, (lbl, val) in enumerate(fields):
            tk.Label(dlg, text=lbl).grid(row=i, column=0,
                                          sticky=tk.W, padx=10, pady=4)
            v = tk.StringVar(value=val)
            tk.Entry(dlg, textvariable=v, width=15).grid(
                row=i, column=1, padx=10, pady=4)
            vars_.append(v)

        def apply():
            try:
                self._snapshot()
                circ.cx = float(vars_[0].get())
                circ.cy = float(vars_[1].get())
                circ.r  = float(vars_[2].get())
                circ.width = float(vars_[3].get())
                self._modified = True
                self._redraw_all()
                dlg.destroy()
            except ValueError:
                messagebox.showerror('Invalid', 'Enter valid numbers.',
                                     parent=dlg)

        tk.Button(dlg, text='Apply', command=apply, width=12).grid(
            row=4, column=0, columnspan=2, pady=8)
        dlg.bind('<Return>', lambda e: apply())
        dlg.bind('<Escape>', lambda e: dlg.destroy())

    def _edit_arc_dialog(self, arc):
        dlg = tk.Toplevel(self.master)
        dlg.title('Edit Arc')
        dlg.transient(self.master)
        dlg.grab_set()
        dlg.geometry('280x240')
        dlg.resizable(False, False)

        fields = [('Center X:', str(arc.cx)), ('Center Y:', str(arc.cy)),
                  ('Radius:', str(arc.r)), ('Start Angle:', str(arc.start)),
                  ('Extent:', str(arc.extent))]
        vars_ = []
        for i, (lbl, val) in enumerate(fields):
            tk.Label(dlg, text=lbl).grid(row=i, column=0,
                                          sticky=tk.W, padx=10, pady=3)
            v = tk.StringVar(value=val)
            tk.Entry(dlg, textvariable=v, width=15).grid(
                row=i, column=1, padx=10, pady=3)
            vars_.append(v)

        def apply():
            try:
                self._snapshot()
                arc.cx     = float(vars_[0].get())
                arc.cy     = float(vars_[1].get())
                arc.r      = float(vars_[2].get())
                arc.start  = float(vars_[3].get())
                arc.extent = float(vars_[4].get())
                self._modified = True
                self._redraw_all()
                dlg.destroy()
            except ValueError:
                messagebox.showerror('Invalid', 'Enter valid numbers.',
                                     parent=dlg)

        tk.Button(dlg, text='Apply', command=apply, width=12).grid(
            row=5, column=0, columnspan=2, pady=8)
        dlg.bind('<Return>', lambda e: apply())
        dlg.bind('<Escape>', lambda e: dlg.destroy())

    def _edit_rect_dialog(self, rect_obj):
        dlg = tk.Toplevel(self.master)
        dlg.title('Edit Rectangle')
        dlg.transient(self.master)
        dlg.grab_set()
        dlg.geometry('280x220')
        dlg.resizable(False, False)

        fields = [('X1:', str(rect_obj.x1)), ('Y1:', str(rect_obj.y1)),
                  ('X2:', str(rect_obj.x2)), ('Y2:', str(rect_obj.y2)),
                  ('Line width:', str(rect_obj.width))]
        vars_ = []
        for i, (lbl, val) in enumerate(fields):
            tk.Label(dlg, text=lbl).grid(row=i, column=0,
                                          sticky=tk.W, padx=10, pady=3)
            v = tk.StringVar(value=val)
            tk.Entry(dlg, textvariable=v, width=15).grid(
                row=i, column=1, padx=10, pady=3)
            vars_.append(v)

        def apply():
            try:
                self._snapshot()
                rect_obj.x1    = float(vars_[0].get())
                rect_obj.y1    = float(vars_[1].get())
                rect_obj.x2    = float(vars_[2].get())
                rect_obj.y2    = float(vars_[3].get())
                rect_obj.width = float(vars_[4].get())
                self._modified = True
                self._redraw_all()
                dlg.destroy()
            except ValueError:
                messagebox.showerror('Invalid', 'Enter valid numbers.',
                                     parent=dlg)

        tk.Button(dlg, text='Apply', command=apply, width=12).grid(
            row=5, column=0, columnspan=2, pady=8)
        dlg.bind('<Return>', lambda e: apply())
        dlg.bind('<Escape>', lambda e: dlg.destroy())

    def _edit_triangle_dialog(self, tri_obj):
        dlg = tk.Toplevel(self.master)
        dlg.title('Edit Triangle')
        dlg.transient(self.master)
        dlg.grab_set()
        dlg.geometry('320x300')
        dlg.resizable(False, False)

        pts = tri_obj.points if len(tri_obj.points) == 3 else [(0, 0), (GRID_SIZE, 0), (0, GRID_SIZE)]
        fields = [
            ('X1:', str(pts[0][0])), ('Y1:', str(pts[0][1])),
            ('X2:', str(pts[1][0])), ('Y2:', str(pts[1][1])),
            ('X3:', str(pts[2][0])), ('Y3:', str(pts[2][1])),
            ('Line width:', str(tri_obj.width)),
        ]
        vars_ = []
        for i, (lbl, val) in enumerate(fields):
            tk.Label(dlg, text=lbl).grid(row=i, column=0,
                                          sticky=tk.W, padx=10, pady=3)
            v = tk.StringVar(value=val)
            tk.Entry(dlg, textvariable=v, width=15).grid(
                row=i, column=1, padx=10, pady=3)
            vars_.append(v)

        filled_var = tk.BooleanVar(value=bool(tri_obj.filled))
        tk.Label(dlg, text='Style:').grid(row=7, column=0,
                                           sticky=tk.W, padx=10, pady=3)
        style_frm = tk.Frame(dlg)
        style_frm.grid(row=7, column=1, sticky=tk.W, padx=10, pady=3)
        tk.Radiobutton(style_frm, text='Outline only',
                       variable=filled_var, value=False).pack(anchor=tk.W)
        tk.Radiobutton(style_frm, text='Filled solid',
                       variable=filled_var, value=True).pack(anchor=tk.W)

        def apply(close=False):
            try:
                self._snapshot()
                tri_obj.points = [
                    (float(vars_[0].get()), float(vars_[1].get())),
                    (float(vars_[2].get()), float(vars_[3].get())),
                    (float(vars_[4].get()), float(vars_[5].get())),
                ]
                tri_obj.width = float(vars_[6].get())
                tri_obj.filled = bool(filled_var.get())
                self._modified = True
                self._redraw_all()
                if close:
                    dlg.destroy()
            except ValueError:
                messagebox.showerror('Invalid', 'Enter valid numbers.',
                                     parent=dlg)

        btn_frame = tk.Frame(dlg)
        btn_frame.grid(row=8, column=0, columnspan=2, pady=8)
        tk.Button(btn_frame, text='Apply', command=lambda: apply(False), width=10).pack(
            side=tk.LEFT, padx=6)
        tk.Button(btn_frame, text='OK', command=lambda: apply(True), width=10).pack(
            side=tk.LEFT, padx=6)
        dlg.bind('<Return>', lambda e: apply(True))
        dlg.bind('<Escape>', lambda e: dlg.destroy())

    # ── Symbol Properties Dialog (secondary access) ───────────────────────

    def _open_symbol_props(self):
        dlg = tk.Toplevel(self.master)
        dlg.title('Symbol Properties')
        dlg.transient(self.master)
        dlg.grab_set()
        dlg.geometry('660x520')
        dlg.resizable(True, True)

        top = tk.LabelFrame(dlg, text='Symbol', padx=8, pady=6)
        top.pack(fill=tk.X, padx=10, pady=(10, 4))

        tk.Label(top, text='Name:').grid(row=0, column=0, sticky=tk.W, pady=2)
        name_var = tk.StringVar(value=self.symbol.name)
        tk.Entry(top, textvariable=name_var, width=25).grid(
            row=0, column=1, padx=6, pady=2)

        tk.Label(top, text='Prefix:').grid(row=1, column=0, sticky=tk.W, pady=2)
        prefix_var = tk.StringVar(value=self.symbol.prefix)
        tk.Entry(top, textvariable=prefix_var, width=25).grid(
            row=1, column=1, padx=6, pady=2)

        show_inst_var = tk.BooleanVar(value=self.symbol.show_instance_label)
        tk.Label(top, text='Show instance label:').grid(
            row=2, column=0, sticky=tk.W, pady=2)
        tk.Checkbutton(top, variable=show_inst_var).grid(
            row=2, column=1, sticky=tk.W, padx=6, pady=2)

        show_cell_var = tk.BooleanVar(value=self.symbol.show_cell_name)
        tk.Label(top, text='Show cell name:').grid(
            row=3, column=0, sticky=tk.W, pady=2)
        tk.Checkbutton(top, variable=show_cell_var).grid(
            row=3, column=1, sticky=tk.W, padx=6, pady=2)

        props_lf = tk.LabelFrame(dlg, text='User Properties (key:value pairs)',
                                  padx=8, pady=6)
        props_lf.pack(fill=tk.BOTH, expand=True, padx=10, pady=4)

        canvas_frame = tk.Frame(props_lf)
        canvas_frame.pack(fill=tk.BOTH, expand=True)
        prop_canvas = tk.Canvas(canvas_frame, highlightthickness=0)
        prop_scrollbar = tk.Scrollbar(canvas_frame, orient=tk.VERTICAL,
                                       command=prop_canvas.yview)
        prop_inner = tk.Frame(prop_canvas)
        prop_inner.bind(
            '<Configure>',
            lambda e: prop_canvas.configure(
                scrollregion=prop_canvas.bbox('all')))
        prop_canvas.create_window((0, 0), window=prop_inner, anchor=tk.NW)
        prop_canvas.configure(yscrollcommand=prop_scrollbar.set)
        prop_canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        prop_scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

        tk.Label(prop_inner, text='Property', font=('Arial', 9, 'bold'),
                 width=15).grid(row=0, column=0, padx=4, pady=2)
        tk.Label(prop_inner, text='Range',    font=('Arial', 9, 'bold'),
                 width=5).grid(row=0, column=1, padx=2, pady=2)
        tk.Label(prop_inner, text='Min',      font=('Arial', 9, 'bold'),
                 width=8).grid(row=0, column=2, padx=4, pady=2)
        tk.Label(prop_inner, text='Nom',      font=('Arial', 9, 'bold'),
                 width=8).grid(row=0, column=3, padx=4, pady=2)
        tk.Label(prop_inner, text='Max',      font=('Arial', 9, 'bold'),
                 width=8).grid(row=0, column=4, padx=4, pady=2)
        tk.Label(prop_inner, text='Visible',  font=('Arial', 9, 'bold'),
                 width=6).grid(row=0, column=5, padx=4, pady=2)
        tk.Label(prop_inner, text='', width=4).grid(row=0, column=6)

        prop_rows = []

        def add_prop_row(key='', use_range=False, min_='', nom='',
                         max_='', visible=False):
            r = len(prop_rows) + 1
            k_var   = tk.StringVar(value=key)
            rng_var = tk.BooleanVar(value=use_range)
            min_var = tk.StringVar(value=min_)
            nom_var = tk.StringVar(value=nom)
            max_var = tk.StringVar(value=max_)
            vis_var = tk.BooleanVar(value=visible)

            min_ent = tk.Entry(prop_inner, textvariable=min_var, width=8)
            max_ent = tk.Entry(prop_inner, textvariable=max_var, width=8)

            def _toggle(*_):
                st = tk.NORMAL if rng_var.get() else tk.DISABLED
                min_ent.config(state=st)
                max_ent.config(state=st)
            rng_var.trace_add('write', _toggle)

            tk.Entry(prop_inner, textvariable=k_var, width=14).grid(
                row=r, column=0, padx=4, pady=2)
            tk.Checkbutton(prop_inner, variable=rng_var).grid(
                row=r, column=1, padx=2, pady=2)
            min_ent.grid(row=r, column=2, padx=4, pady=2)
            tk.Entry(prop_inner, textvariable=nom_var, width=8).grid(
                row=r, column=3, padx=4, pady=2)
            max_ent.grid(row=r, column=4, padx=4, pady=2)
            tk.Checkbutton(prop_inner, variable=vis_var).grid(
                row=r, column=5, padx=4, pady=2)

            _toggle()  # set initial enabled state

            def remove():
                k_var.set('')
                nom_var.set('')
            tk.Button(prop_inner, text='✕', command=remove, width=3,
                      fg='red').grid(row=r, column=6, padx=2)
            prop_rows.append((k_var, rng_var, min_var, nom_var, max_var, vis_var))

        for key, pdata in self.symbol.properties.items():
            if isinstance(pdata, dict):
                add_prop_row(
                    key,
                    use_range=pdata.get('use_range', False),
                    min_=pdata.get('min', ''),
                    nom=pdata.get('nom', pdata.get('range', pdata.get('value', ''))),
                    max_=pdata.get('max', ''),
                    visible=pdata.get('visible', False))
            else:
                add_prop_row(key, nom=str(pdata))

        btn_frame = tk.Frame(props_lf)
        btn_frame.pack(fill=tk.X, pady=(4, 0))
        tk.Button(btn_frame, text='+ Add Property',
                  command=lambda: add_prop_row(),
                  relief=tk.GROOVE, padx=6).pack(side=tk.LEFT)

        bottom = tk.Frame(dlg)
        bottom.pack(fill=tk.X, padx=10, pady=8)

        def apply():
            self.symbol.name   = name_var.get().strip() or 'NewSymbol'
            self.symbol.prefix = prefix_var.get().strip() or 'X'
            self.symbol.show_instance_label = bool(show_inst_var.get())
            self.symbol.show_cell_name = bool(show_cell_var.get())
            if not self.symbol.show_instance_label:
                self._selected.discard(('inst_label', 0))
            if not self.symbol.show_cell_name:
                self._selected.discard(('cell_label', 0))
            new_props = {}
            for k_var, rng_var, min_var, nom_var, max_var, vis_var in prop_rows:
                k = k_var.get().strip()
                if k:
                    new_props[k] = {
                        'use_range': rng_var.get(),
                        'nom':       nom_var.get(),
                        'min':       min_var.get(),
                        'max':       max_var.get(),
                        'visible':   vis_var.get(),
                    }
            self.symbol.properties = new_props
            self._modified = True
            self.master.title(self._title_str())
            self._refresh_props_panel()
            dlg.destroy()

        tk.Button(bottom, text='OK', command=apply, width=10,
                  bg='#4a8a4a', fg='black').pack(side=tk.RIGHT, padx=4)
        tk.Button(bottom, text='Cancel', command=dlg.destroy,
                  width=10).pack(side=tk.RIGHT, padx=4)
        dlg.bind('<Escape>', lambda e: dlg.destroy())

    # ═══════════════════════════════════════════════════ ZOOM / PAN ════

    def _on_scroll(self, event):
        if event.num == 4 or (hasattr(event, 'delta') and event.delta > 0):
            factor = 1.15
        elif event.num == 5 or (hasattr(event, 'delta') and event.delta < 0):
            factor = 1 / 1.15
        else:
            return

        mx, my = event.x, event.y
        # Compute cursor local position with the OLD zoom BEFORE changing it
        lx = (mx - ORIGIN_X - self.pan_x) / self.zoom
        ly = -(my - ORIGIN_Y - self.pan_y) / self.zoom

        self.zoom = max(0.1, min(10.0, self.zoom * factor))
        # Adjust pan so the point under the cursor stays fixed
        self.pan_x = mx - ORIGIN_X - lx * self.zoom
        self.pan_y = my - ORIGIN_Y + ly * self.zoom
        self._redraw_all()

    def _pan_start(self, event):
        self._pan_sx = event.x
        self._pan_sy = event.y

    def _pan_move(self, event):
        dx = event.x - self._pan_sx
        dy = event.y - self._pan_sy
        self._pan_sx = event.x
        self._pan_sy = event.y
        self.pan_x += dx
        self.pan_y += dy
        self._redraw_all()

    def _fit_boundary(self):
        """Resize boundary to fit all ports, lines, circles, and arcs.
        Text labels are intentionally excluded."""
        xs, ys = [], []
        for p in self.symbol.ports:
            xs.append(p.x); ys.append(p.y)
        for l in self.symbol.lines:
            for px, py in l.points:
                xs.append(px); ys.append(py)
        for c in self.symbol.circles:
            xs.extend([c.cx - c.r, c.cx + c.r])
            ys.extend([c.cy - c.r, c.cy + c.r])
        for a in self.symbol.arcs:
            ax1, ay1, ax2, ay2 = self._arc_visible_bbox(a)
            xs.extend([ax1, ax2])
            ys.extend([ay1, ay2])
        for r in self.symbol.rects:
            xs.extend([r.x1, r.x2]); ys.extend([r.y1, r.y2])
        for t in self.symbol.triangles:
            for px, py in t.points:
                xs.append(px); ys.append(py)
        if not xs:
            self.status_var.set('No geometry found — boundary unchanged')
            return
        self._snapshot()
        self.symbol.boundary = SymBoundary(
            min(xs), min(ys), max(xs), max(ys))
        self._modified = True
        self._redraw_all()
        self.status_var.set('Boundary fitted to symbol extents')

    @staticmethod
    def _angle_on_arc(theta_deg, start_deg, extent_deg):
        """Return True if theta lies on the directed arc [start, start+extent]."""
        theta = theta_deg % 360.0
        start = start_deg % 360.0
        end = (start + extent_deg) % 360.0
        if extent_deg >= 0:
            return (start <= theta <= end) if start <= end else (theta >= start or theta <= end)
        return (end <= theta <= start) if end <= start else (theta <= start or theta >= end)

    def _arc_visible_bbox(self, arc_obj):
        """Bounding box of only the visible sweep of an arc (not full circle)."""
        cx, cy, r = arc_obj.cx, arc_obj.cy, abs(arc_obj.r)
        start = arc_obj.start
        end = arc_obj.start + arc_obj.extent

        angles = [start, end]
        for crit in (0.0, 90.0, 180.0, 270.0):
            if self._angle_on_arc(crit, start, arc_obj.extent):
                angles.append(crit)

        pts = []
        for ang in angles:
            rad = math.radians(ang)
            pts.append((cx + r * math.cos(rad), cy + r * math.sin(rad)))

        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        return min(xs), min(ys), max(xs), max(ys)

    def _center_symbol(self):
        """Translate all geometry so the bounding-box centre is at (0, 0)."""
        xs, ys = [], []
        for p in self.symbol.ports:
            xs.append(p.x); ys.append(p.y)
        for l in self.symbol.lines:
            for px, py in l.points:
                xs.append(px); ys.append(py)
        for c in self.symbol.circles:
            xs.extend([c.cx - c.r, c.cx + c.r])
            ys.extend([c.cy - c.r, c.cy + c.r])
        for a in self.symbol.arcs:
            ax1, ay1, ax2, ay2 = self._arc_visible_bbox(a)
            xs.extend([ax1, ax2])
            ys.extend([ay1, ay2])
        for r in self.symbol.rects:
            xs.extend([r.x1, r.x2]); ys.extend([r.y1, r.y2])
        for t in self.symbol.triangles:
            for px, py in t.points:
                xs.append(px); ys.append(py)
        if not xs:
            self.status_var.set('No geometry — nothing to centre')
            return
        cx = (min(xs) + max(xs)) / 2
        cy = (min(ys) + max(ys)) / 2
        # Snap shift to half-grid
        dx = round(-cx / HALF_GRID) * HALF_GRID
        dy = round(-cy / HALF_GRID) * HALF_GRID
        if dx == 0 and dy == 0:
            self.status_var.set('Symbol already centred on origin')
            return
        self._snapshot()
        for p in self.symbol.ports:
            p.x += dx; p.y += dy
        for l in self.symbol.lines:
            l.points = [(px + dx, py + dy) for px, py in l.points]
        for c in self.symbol.circles:
            c.cx += dx; c.cy += dy
        for a in self.symbol.arcs:
            a.cx += dx; a.cy += dy
        for t in self.symbol.texts:
            t.x += dx; t.y += dy
        for r in self.symbol.rects:
            r.x1 += dx; r.x2 += dx; r.y1 += dy; r.y2 += dy
        for t in self.symbol.triangles:
            t.points = [(px + dx, py + dy) for px, py in t.points]
        b = self.symbol.boundary
        b.x1 += dx; b.x2 += dx; b.y1 += dy; b.y2 += dy
        self.symbol.instance_label_dx += dx
        self.symbol.instance_label_dy += dy
        self.symbol.prop_anchor_dx += dx
        self.symbol.prop_anchor_dy += dy
        self.symbol.cell_name_anchor_dx += dx
        self.symbol.cell_name_anchor_dy += dy
        self._modified = True
        self._redraw_all()
        self.status_var.set(f'Centred (shifted {dx:+.0f}, {dy:+.0f})')

    def _zoom_fit(self):
        """Zoom and pan so all symbol content (geometry + labels) fills the canvas.
        Boundary box extents are also included but labels can extend beyond it."""
        xs, ys = [], []

        # Geometry
        for p in self.symbol.ports:
            xs.append(p.x);              ys.append(p.y)
            xs.append(p.x + p.label_dx); ys.append(p.y + p.label_dy)  # port label
        for l in self.symbol.lines:
            for px, py in l.points:
                xs.append(px); ys.append(py)
        for c in self.symbol.circles:
            xs.extend([c.cx - c.r, c.cx + c.r])
            ys.extend([c.cy - c.r, c.cy + c.r])
        for a in self.symbol.arcs:
            ax1, ay1, ax2, ay2 = self._arc_visible_bbox(a)
            xs.extend([ax1, ax2])
            ys.extend([ay1, ay2])
        for r in self.symbol.rects:
            xs.extend([r.x1, r.x2]); ys.extend([r.y1, r.y2])
        for t in self.symbol.triangles:
            for px, py in t.points:
                xs.append(px); ys.append(py)
        for t in self.symbol.texts:
            xs.append(t.x); ys.append(t.y)

        # Label anchors
        xs.append(self.symbol.instance_label_dx)
        ys.append(self.symbol.instance_label_dy)
        xs.append(self.symbol.prop_anchor_dx)
        ys.append(self.symbol.prop_anchor_dy)
        if self.symbol.show_cell_name:
            xs.append(self.symbol.cell_name_anchor_dx)
            ys.append(self.symbol.cell_name_anchor_dy)

        # Always include the boundary box itself
        b = self.symbol.boundary
        xs.extend([b.x1, b.x2]); ys.extend([b.y1, b.y2])

        x_min, x_max = min(xs), max(xs)
        y_min, y_max = min(ys), max(ys)
        bw = (x_max - x_min) or 100
        bh = (y_max - y_min) or 100
        cw = self.canvas.winfo_width() or CANVAS_W
        ch = self.canvas.winfo_height() or CANVAS_H
        margin = 60
        zx = (cw - margin) / bw
        zy = (ch - margin) / bh
        self.zoom = min(zx, zy, 10.0)
        cx = (x_min + x_max) / 2
        cy = (y_min + y_max) / 2
        self.pan_x = cw / 2 - ORIGIN_X - cx * self.zoom
        self.pan_y = ch / 2 - ORIGIN_Y + cy * self.zoom
        self._redraw_all()

    def _zoom_to_local_rect(self, lx0, ly0, lx1, ly1):
        """Zoom so that the local-coord rectangle fills the canvas."""
        rw = abs(lx1 - lx0) or 100
        rh = abs(ly1 - ly0) or 100
        cw = self.canvas.winfo_width() or CANVAS_W
        ch = self.canvas.winfo_height() or CANVAS_H
        margin = 40
        zx = (cw - margin) / rw
        zy = (ch - margin) / rh
        self.zoom = max(0.1, min(10.0, min(zx, zy)))
        cx = (lx0 + lx1) / 2
        cy = (ly0 + ly1) / 2
        self.pan_x = cw / 2 - ORIGIN_X - cx * self.zoom
        self.pan_y = ch / 2 - ORIGIN_Y + cy * self.zoom
        self._redraw_all()

    # ═══════════════════════════════════════ SYMBOL REGENERATION ════

    def _regenerate_symbol(self):
        """Re-derive symbol geometry from the sibling schematic view's ports.json.
        Preserves any custom graphics (lines, circles, arcs, texts) already in
        the symbol; replaces ports, the main body rect and label anchors."""
        import os, json as _json

        if not self.filepath:
            messagebox.showerror('Regenerate', 'Symbol has no file path — save first.',
                                 parent=self.master)
            return

        # Derive cell directory (symbol.json lives in <cell>/<view>/symbol.json)
        sym_view_dir = os.path.dirname(os.path.abspath(self.filepath))
        cell_dir     = os.path.dirname(sym_view_dir)

        # Find all sibling view directories that contain ports.json
        ports_candidates = {}
        if os.path.isdir(cell_dir):
            for entry in sorted(os.listdir(cell_dir)):
                p = os.path.join(cell_dir, entry, 'ports.json')
                if os.path.isfile(p):
                    ports_candidates[entry] = p

        ports_dict = {}
        if len(ports_candidates) == 1:
            try:
                with open(next(iter(ports_candidates.values()))) as f:
                    ports_dict = _json.load(f)
            except Exception:
                pass
        elif len(ports_candidates) > 1:
            # Let user pick which schematic view to use
            choice = [None]
            dlg = tk.Toplevel(self.master)
            dlg.title('Choose Schematic View')
            dlg.transient(self.master)
            dlg.grab_set()
            tk.Label(dlg, text='Multiple schematic views found.\nChoose source:',
                     font=('Arial', 10)).pack(padx=12, pady=(10, 4))
            lv = tk.Listbox(dlg, selectmode=tk.SINGLE, width=30, height=min(8, len(ports_candidates)))
            lv.pack(padx=12, pady=4)
            for view_name in ports_candidates:
                lv.insert(tk.END, view_name)
            lv.selection_set(0)
            def _pick():
                sel = lv.curselection()
                if sel:
                    choice[0] = list(ports_candidates.keys())[sel[0]]
                dlg.destroy()
            tk.Button(dlg, text='OK', command=_pick, default=tk.ACTIVE,
                      width=10).pack(pady=(0, 10))
            dlg.bind('<Return>', lambda e: _pick())
            dlg.wait_window()
            if choice[0] is None:
                return
            try:
                with open(ports_candidates[choice[0]]) as f:
                    ports_dict = _json.load(f)
            except Exception:
                pass

        if not ports_dict:
            if not messagebox.askyesno(
                    'No Ports',
                    'No ports.json found in any sibling schematic view.\n'
                    'Regenerate with an empty port list?',
                    parent=self.master):
                return

        assignments = self._regen_port_dialog(ports_dict)
        if assignments is None:
            return

        cell_name = self.symbol.name or os.path.basename(cell_dir) or 'Symbol'
        sym_dict  = self._regen_make_symbol_dict(
            cell_name,
            assignments['left'],
            assignments['right'],
            assignments['top'],
            assignments['bottom'],
            aspect_ratio=assignments.get('aspect_ratio', 1.0),
        )

        # Apply to in-memory symbol (snapshot for undo)
        self._snapshot()
        new_sym = SymbolData.from_dict(sym_dict)
        # Carry over any custom graphics the user added
        new_sym.lines   = self.symbol.lines
        new_sym.circles = self.symbol.circles
        new_sym.arcs    = self.symbol.arcs
        new_sym.texts   = self.symbol.texts
        new_sym.triangles = self.symbol.triangles
        new_sym.properties = self.symbol.properties
        self.symbol = new_sym
        # Fit boundary to all geometry (including any carried-over custom graphics)
        bxs, bys = [], []
        for p in self.symbol.ports:
            bxs.append(p.x); bys.append(p.y)
        for r in self.symbol.rects:
            bxs.extend([r.x1, r.x2]); bys.extend([r.y1, r.y2])
        for l in self.symbol.lines:
            for px, py in l.points:
                bxs.append(px); bys.append(py)
        for c in self.symbol.circles:
            bxs.extend([c.cx - c.r, c.cx + c.r])
            bys.extend([c.cy - c.r, c.cy + c.r])
        for a in self.symbol.arcs:
            ax1, ay1, ax2, ay2 = self._arc_visible_bbox(a)
            bxs.extend([ax1, ax2])
            bys.extend([ay1, ay2])
        for t in self.symbol.triangles:
            for px, py in t.points:
                bxs.append(px); bys.append(py)
        if bxs:
            self.symbol.boundary = SymBoundary(min(bxs), min(bys), max(bxs), max(bys))
        self._modified = True
        self._selected.clear()
        self._refresh_props_panel()
        self._redraw_all()
        self.master.after(80, self._zoom_fit)
        self.status_var.set('Symbol regenerated — Save to persist changes')

    def _regen_port_dialog(self, ports_dict):
        """Port-side assignment dialog used by Regenerate.
        Returns {'left':..., 'right':..., 'top':..., 'bottom':..., 'aspect_ratio':...}
        or None if cancelled."""
        sides = {'left': [], 'right': [], 'top': [], 'bottom': []}
        for name, entry in ports_dict.items():
            direction = entry.get('direction', entry) if isinstance(entry, dict) else str(entry)
            if direction == 'input':
                sides['left'].append((name, direction))
            elif direction == 'output':
                sides['right'].append((name, direction))
            else:
                sides['top'].append((name, direction))

        result = [None]
        dlg = tk.Toplevel(self.master)
        dlg.title('Port Assignment — Regenerate Symbol')
        dlg.transient(self.master)
        dlg.grab_set()
        dlg.resizable(True, True)
        dlg.geometry('700x480')

        tk.Label(dlg, text='Assign ports to symbol sides  '
                 '(double-click or select + Move-to button)',
                 font=('Arial', 10, 'bold')).pack(padx=10, pady=(8, 4), anchor=tk.W)

        lists_frame = tk.Frame(dlg)
        lists_frame.pack(fill=tk.BOTH, expand=True, padx=8, pady=4)
        lists_frame.columnconfigure((0, 1, 2, 3), weight=1)

        side_labels = [('left', 'Left (Input)'), ('right', 'Right (Output)'),
                       ('top', 'Top'),           ('bottom', 'Bottom')]
        listboxes = {}
        for col, (side, label) in enumerate(side_labels):
            f = tk.Frame(lists_frame)
            f.grid(row=0, column=col, sticky='nsew', padx=4)
            tk.Label(f, text=label, font=('Arial', 9, 'bold'), fg='#1B5E20').pack(anchor=tk.W)
            lb = tk.Listbox(f, selectmode=tk.SINGLE, width=16, height=14,
                            exportselection=False)
            sb = tk.Scrollbar(f, orient=tk.VERTICAL, command=lb.yview)
            lb.configure(yscrollcommand=sb.set)
            lb.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
            sb.pack(side=tk.RIGHT, fill=tk.Y)
            listboxes[side] = lb
            for name, _ in sides[side]:
                lb.insert(tk.END, name)

        _active = [None, None]

        def on_lb_select(side, event=None):
            lb = listboxes[side]
            sel = lb.curselection()
            if sel:
                _active[0] = side
                _active[1] = sel[0]
                for s, other in listboxes.items():
                    if s != side:
                        other.selection_clear(0, tk.END)

        for side, lb in listboxes.items():
            lb.bind('<<ListboxSelect>>', lambda e, s=side: on_lb_select(s, e))

        def move_selected_to(target_side):
            src = _active[0]; idx = _active[1]
            if src is None or idx is None:
                return
            lb_src = listboxes[src]
            if idx >= lb_src.size():
                return
            name = lb_src.get(idx)
            entry = None
            for i, (n, d) in enumerate(sides[src]):
                if n == name:
                    entry = sides[src].pop(i); break
            if entry is None:
                return
            sides[target_side].append(entry)
            lb_src.delete(idx)
            listboxes[target_side].insert(tk.END, entry[0])
            _active[0] = None; _active[1] = None

        def on_double_click(side, event):
            lb = listboxes[side]
            sel = lb.curselection()
            if not sel:
                return
            _active[0] = side; _active[1] = sel[0]
            order = ['left', 'right', 'top', 'bottom']
            move_selected_to(order[(order.index(side) + 1) % len(order)])

        for side, lb in listboxes.items():
            lb.bind('<Double-Button-1>', lambda e, s=side: on_double_click(s, e))

        btn_frame = tk.Frame(dlg)
        btn_frame.pack(fill=tk.X, padx=8, pady=(2, 4))
        tk.Label(btn_frame, text='Move to:').pack(side=tk.LEFT, padx=(0, 4))
        for side, label in side_labels:
            tk.Button(btn_frame, text=label,
                      command=lambda s=side: move_selected_to(s),
                      relief=tk.GROOVE, padx=4).pack(side=tk.LEFT, padx=2)

        ar_frame = tk.Frame(dlg)
        ar_frame.pack(fill=tk.X, padx=8, pady=(2, 4))
        tk.Label(ar_frame, text='Aspect ratio (W:H):',
                 font=('Arial', 9)).pack(side=tk.LEFT, padx=(0, 4))
        ar_var = tk.StringVar(value='1.5')
        tk.Entry(ar_frame, textvariable=ar_var, width=6).pack(side=tk.LEFT)
        tk.Label(ar_frame,
                 text='  (0 = no constraint)',
                 font=('Arial', 8), fg='grey').pack(side=tk.LEFT)

        def generate():
            try:
                ar = float(ar_var.get())
                if ar < 0:
                    ar = 0.0
            except ValueError:
                ar = 1.0
            result[0] = {
                'left':         list(sides['left']),
                'right':        list(sides['right']),
                'top':          list(sides['top']),
                'bottom':       list(sides['bottom']),
                'aspect_ratio': ar,
            }
            dlg.destroy()

        ab = tk.Frame(dlg)
        ab.pack(fill=tk.X, padx=8, pady=(4, 10))
        tk.Button(ab, text='Regenerate Symbol', command=generate,
                  bg='#FFF3E0', fg='#E65100', font=('Arial', 10, 'bold'),
                  width=18, default=tk.ACTIVE).pack(side=tk.LEFT)
        tk.Button(ab, text='Cancel', command=dlg.destroy,
                  width=8).pack(side=tk.LEFT, padx=(8, 0))
        dlg.bind('<Escape>', lambda e: dlg.destroy())
        dlg.wait_window()
        return result[0]

    @staticmethod
    def _regen_make_symbol_dict(cell_name, left_ports, right_ports,
                                top_ports, bottom_ports, aspect_ratio=1.0):
        """Generate a SymbolData-compatible dict from port side assignments.
        Uses the same layout rules as the schematic Create View → symbol flow."""
        import math
        G  = GRID_SIZE
        HG = HALF_GRID
        QG = G // 2

        n_left   = len(left_ports)
        n_right  = len(right_ports)
        n_top    = len(top_ports)
        n_bottom = len(bottom_ports)

        n_v = max(n_left, n_right)
        n_h = max(n_top,  n_bottom)

        height     = max(n_v + 1, 2) * G
        base_width = max(n_h + 2, 2) * G
        if aspect_ratio > 0:
            desired_width = math.ceil(height * aspect_ratio / G) * G
            width = max(base_width, desired_width)
        else:
            width = base_width

        cx = width  // 2
        cy = height // 2
        rx1, ry1 = -cx, -cy
        rx2, ry2 =  cx,  cy

        ports = []
        for i, (name, direction) in enumerate(left_ports):
            ports.append({'name': name, 'direction': direction,
                          'x': rx1, 'y': ry2 - G - i * G,
                          'label_dx': QG, 'label_dy': 0,
                          'label_anchor': 'w', 'label_angle': 0})
        for i, (name, direction) in enumerate(right_ports):
            ports.append({'name': name, 'direction': direction,
                          'x': rx2, 'y': ry2 - G - i * G,
                          'label_dx': -QG, 'label_dy': 0,
                          'label_anchor': 'e', 'label_angle': 0})
        top_x0 = -((len(top_ports) - 1) * G) / 2.0 if top_ports else 0.0
        for i, (name, direction) in enumerate(top_ports):
            ports.append({'name': name, 'direction': direction,
                          'x': top_x0 + i * G, 'y': ry2,
                          'label_dx': 0, 'label_dy': -QG,
                          'label_anchor': 'n', 'label_angle': 90})
        bot_x0 = -((len(bottom_ports) - 1) * G) / 2.0 if bottom_ports else 0.0
        for i, (name, direction) in enumerate(bottom_ports):
            ports.append({'name': name, 'direction': direction,
                          'x': bot_x0 + i * G, 'y': ry1,
                          'label_dx': 0, 'label_dy': QG,
                          'label_anchor': 's', 'label_angle': 90})

        return {
            'name':   cell_name or 'Symbol',
            'prefix': 'X',
            'graphics': {
                'lines': [], 'circles': [], 'arcs': [], 'texts': [],
                'rects': [{'x1': rx1, 'y1': ry1, 'x2': rx2, 'y2': ry2, 'width': 2}],
                'triangles': [],
            },
            'ports':           ports,
            'boundary':        {'x1': min(rx1, *[p['x'] for p in ports] or [rx1]),
                                 'y1': min(ry1, *[p['y'] for p in ports] or [ry1]),
                                 'x2': max(rx2, *[p['x'] for p in ports] or [rx2]),
                                 'y2': max(ry2, *[p['y'] for p in ports] or [ry2])},
            'instance_label':  {'dx': rx1, 'dy': ry2 + G},
            'cell_label':      {'dx': rx1, 'dy': ry2 + HG, 'show': True},
            'property_anchor': {'dx': 0, 'dy': 0},
            'properties':      {},
        }

    # ═══════════════════════════════════════════════════ ZOOM STEPS ════

    def _zoom_in_key(self):
        """Zoom in one step via keyboard."""
        cur = self.zoom
        for z in self.ZOOM_LEVELS:
            if z > cur + 0.01:
                self.zoom = z
                break
        else:
            self.zoom = self.ZOOM_LEVELS[-1]
        cw = self.canvas.winfo_width() or CANVAS_W
        ch = self.canvas.winfo_height() or CANVAS_H
        # Keep center stable
        cx_local = (cw / 2 - ORIGIN_X - self.pan_x) / cur
        cy_local = (ch / 2 - ORIGIN_Y - self.pan_y) / cur
        self.pan_x = cw / 2 - ORIGIN_X - cx_local * self.zoom
        self.pan_y = ch / 2 - ORIGIN_Y - cy_local * self.zoom
        self._redraw_all()

    def _zoom_out_key(self):
        """Zoom out one step via keyboard."""
        cur = self.zoom
        for z in reversed(self.ZOOM_LEVELS):
            if z < cur - 0.01:
                self.zoom = z
                break
        else:
            self.zoom = self.ZOOM_LEVELS[0]
        cw = self.canvas.winfo_width() or CANVAS_W
        ch = self.canvas.winfo_height() or CANVAS_H
        cx_local = (cw / 2 - ORIGIN_X - self.pan_x) / cur
        cy_local = (ch / 2 - ORIGIN_Y - self.pan_y) / cur
        self.pan_x = cw / 2 - ORIGIN_X - cx_local * self.zoom
        self.pan_y = ch / 2 - ORIGIN_Y - cy_local * self.zoom
        self._redraw_all()

    def _pan_by(self, dx, dy):
        """Pan the canvas by (dx, dy) pixels."""
        self.pan_x += dx
        self.pan_y += dy
        self._redraw_all()

    # ═══════════════════════════════════════════════════ FILE I/O ════

    def _new(self):
        if self._modified:
            if not messagebox.askyesno('New Symbol',
                                        'Discard unsaved changes?',
                                        parent=self.master):
                return
        self.symbol = SymbolData()
        if self.cell_name:
            self.symbol.name = self.cell_name
        self.filepath = None
        self._modified = False
        self._selected.clear()
        self._undo_stack.clear()
        self._redo_stack.clear()
        self.master.title(self._title_str())
        self._refresh_props_panel()
        self._redraw_all()

    def _on_window_close(self):
        """Prompt to save if modified, then close editor window."""
        if self._modified:
            resp = messagebox.askyesnocancel(
                'Unsaved Changes',
                'Save changes before closing?',
                parent=self.master)
            if resp is None:
                return
            if resp:
                self._save()
                if self._modified:
                    return
        self.master.destroy()

    def _open(self):
        path = filedialog.askopenfilename(
            title='Open Symbol',
            filetypes=[('Symbol JSON', '*.json'), ('All Files', '*.*')],
            parent=self.master)
        if path:
            self._load_file(path)

    def _load_file(self, path):
        try:
            with open(path, 'r') as f:
                raw = f.read()
            if raw.strip():
                self.symbol = SymbolData.from_dict(json.loads(raw))
            else:
                self.symbol = SymbolData()
                if self.cell_name:
                    self.symbol.name = self.cell_name
            self.filepath = path
            self._modified = False
            self._selected.clear()
            self._undo_stack.clear()
            self._redo_stack.clear()
            self.master.title(self._title_str())
            self._refresh_props_panel()
            self._redraw_all()
            self.status_var.set(f'Loaded: {path}')
            self.master.after_idle(self._zoom_fit)
            self.master.after(120, self._zoom_fit)
        except Exception as exc:
            messagebox.showerror('Load Error', str(exc), parent=self.master)

    def _save(self):
        if self.filepath:
            self._write_file(self.filepath)
        else:
            self._save_as()

    def _save_as(self):
        path = filedialog.asksaveasfilename(
            title='Save Symbol',
            defaultextension='.json',
            filetypes=[('Symbol JSON', '*.json'), ('All Files', '*.*')],
            parent=self.master)
        if path:
            self._write_file(path)

    def _write_file(self, path):
        # Apply any pending property edits from left panel
        self._apply_props_from_panel()
        self._on_name_prefix_apply()
        try:
            self.symbol.save_json(path)
            self.filepath = path
            self._modified = False
            self.master.title(self._title_str())
            self.status_var.set(f'Saved: {path}')
            self._auto_save_preview(path)
            self._write_symbol_ports_json(path)
            self._check_symbol_vs_schematic_ports(path)
        except Exception as exc:
            messagebox.showerror('Save Error', str(exc), parent=self.master)

    # ══════════════════════════════════════════ PREVIEW GENERATION ════

    def _write_symbol_ports_json(self, path):
        """Save {port_name: {direction}} for all symbol ports alongside symbol.json."""
        import json as _json
        ports = {p.name: {'direction': p.direction} for p in self.symbol.ports}
        ports_path = os.path.join(os.path.dirname(path), 'ports.json')
        try:
            with open(ports_path, 'w') as f:
                _json.dump(ports, f, indent=2)
        except Exception as e:
            self.status_var.set(f'Warning: could not write ports.json – {e}')

    def _check_symbol_vs_schematic_ports(self, path):
        """Compare the symbol's ports against any sibling schematic view's ports.json.
        If they differ, warn the user and offer to regenerate."""
        import json as _json
        sym_view_dir = os.path.dirname(os.path.abspath(path))
        cell_dir     = os.path.dirname(sym_view_dir)
        if not os.path.isdir(cell_dir):
            return

        def _dir(v): return v.get('direction', v) if isinstance(v, dict) else str(v)
        sym_ports = {p.name: {'direction': p.direction} for p in self.symbol.ports}

        # Locate sibling schematic views via cells.json, falling back to dir scan
        sch_views = {}   # view_name -> ports_json_path
        try:
            cells_file = os.path.join(cell_dir, 'cells.json')
            cells_data = {}
            if os.path.isfile(cells_file):
                with open(cells_file) as f:
                    cells_data = _json.load(f)
            for vname, vinfo in cells_data.get('views', {}).items():
                if vinfo.get('type') == 'schematic':
                    p = os.path.join(cell_dir, vname, 'ports.json')
                    if os.path.isfile(p):
                        sch_views[vname] = p
            if not sch_views:
                # Fallback: siblings that have ports.json but no symbol.json
                for entry in sorted(os.listdir(cell_dir)):
                    d = os.path.join(cell_dir, entry)
                    if os.path.isdir(d) and d != sym_view_dir:
                        if (os.path.isfile(os.path.join(d, 'ports.json')) and
                                not os.path.isfile(os.path.join(d, 'symbol.json'))):
                            sch_views[entry] = os.path.join(d, 'ports.json')
        except Exception:
            return

        for view_name, sch_ports_path in sch_views.items():
            try:
                with open(sch_ports_path) as f:
                    sch_ports = _json.load(f)
            except Exception:
                continue

            missing  = set(sch_ports) - set(sym_ports)
            extra    = set(sym_ports) - set(sch_ports)
            diff_dir = {n for n in sch_ports
                        if n in sym_ports and _dir(sch_ports[n]) != _dir(sym_ports[n])}

            if not (missing or extra or diff_dir):
                continue   # ports match — nothing to do

            lines = [f'Symbol ports do not match schematic view "{view_name}":']
            if missing:
                lines.append(f'  In schematic but not symbol: {", ".join(sorted(missing))}')
            if extra:
                lines.append(f'  In symbol but not schematic: {", ".join(sorted(extra))}')
            for n in sorted(diff_dir):
                lines.append(f'  "{n}": schematic={_dir(sch_ports[n])}, symbol={_dir(sym_ports[n])}')
            lines.append('\nRegenerate symbol now?')

            if messagebox.askyesno('Port Mismatch', '\n'.join(lines),
                                    parent=self.master):
                self._regenerate_symbol()
                break   # _regenerate_symbol updates state; stop checking further views

    def _auto_save_preview(self, symbol_path):
        try:
            img = self._render_to_image()
            preview_path = os.path.join(os.path.dirname(symbol_path),
                                        'preview.png')
            img.save(preview_path)
            self.status_var.set(f'Saved + preview: {preview_path}')
        except Exception as exc:
            self.status_var.set(f'Saved symbol, preview failed: {exc}')

    def _render_to_image(self, scale=2.0, max_size=512):
        if not PIL_AVAILABLE:
            raise ImportError('Pillow is required for preview generation')

        b = self.symbol.boundary
        bx1, by1 = min(b.x1, b.x2), min(b.y1, b.y2)
        bx2, by2 = max(b.x1, b.x2), max(b.y1, b.y2)

        margin = 20
        bx1 -= margin; by1 -= margin
        bx2 += margin; by2 += margin
        w = int((bx2 - bx1) * scale)
        h = int((by2 - by1) * scale)

        img = Image.new('RGB', (w, h), 'white')
        draw = ImageDraw.Draw(img)

        def tx(lx, ly):
            return int((lx - bx1) * scale), int((by2 - ly) * scale)

        # Boundary
        sx1, sy1 = tx(b.x1, b.y1)
        sx2, sy2 = tx(b.x2, b.y2)
        left, right = min(sx1, sx2), max(sx1, sx2)
        top, bottom = min(sy1, sy2), max(sy1, sy2)
        draw.rectangle([left, top, right, bottom], outline='#ff8800', width=2)

        # Lines
        for l in self.symbol.lines:
            if len(l.points) >= 2:
                pts = [tx(px, py) for px, py in l.points]
                lw = max(1, int(l.width * scale))
                for i in range(len(pts) - 1):
                    draw.line([pts[i], pts[i + 1]], fill='black', width=lw)

        # Circles
        for c in self.symbol.circles:
            cx_s, cy_s = tx(c.cx, c.cy)
            r = int(c.r * scale)
            draw.ellipse([cx_s - r, cy_s - r, cx_s + r, cy_s + r],
                         outline='black', width=max(1, int(c.width * scale)))

        # Triangles
        for t in self.symbol.triangles:
            pts = [tx(px, py) for px, py in t.points]
            lw = max(1, int(t.width * scale))
            fill_color = 'black' if t.filled else None
            if t.filled:
                draw.polygon(pts, outline='black', fill=fill_color)
            else:
                draw.line(pts + [pts[0]], fill='black', width=lw)

        # Rectangles
        for r in self.symbol.rects:
            x1, y1 = tx(r.x1, r.y1)
            x2, y2 = tx(r.x2, r.y2)
            left, right = min(x1, x2), max(x1, x2)
            top, bottom = min(y1, y2), max(y1, y2)
            lw = max(1, int(r.width * scale))
            draw.rectangle([left, top, right, bottom], outline='black', width=lw)

        # Arcs
        for a in self.symbol.arcs:
            cx_s, cy_s = tx(a.cx, a.cy)
            r = int(a.r * scale)
            draw.arc([cx_s - r, cy_s - r, cx_s + r, cy_s + r],
                     start=-a.start - a.extent, end=-a.start,
                     fill='black', width=max(1, int(1.5 * scale)))

        # Texts
        for t in self.symbol.texts:
            sx_t, sy_t = tx(t.x, t.y)
            _size = int(t.font_size * scale)
            _bold = bool(getattr(t, 'bold', False))
            try:
                if _bold:
                    font = ImageFont.truetype(
                        '/System/Library/Fonts/Supplemental/Arial Bold.ttf',
                        _size)
                else:
                    font = ImageFont.truetype(
                        '/System/Library/Fonts/Helvetica.ttc',
                        _size)
            except Exception:
                try:
                    font = ImageFont.truetype(
                        'arialbd.ttf' if _bold else 'arial.ttf',
                        _size)
                except Exception:
                    font = ImageFont.load_default()
            draw.text((sx_t, sy_t), t.text, fill='black', font=font,
                      anchor='mm')

        # Ports
        for p in self.symbol.ports:
            px_s, py_s = tx(p.x, p.y)
            pr = int(5 * scale)
            color = self.PORT_COLORS.get(p.direction, '#00aa00')
            draw.rectangle([px_s - pr, py_s - pr, px_s + pr, py_s + pr],
                           fill=color, outline='black')
            lx_s, ly_s = tx(p.x + p.label_dx, p.y + p.label_dy)
            try:
                font = ImageFont.truetype(
                    '/System/Library/Fonts/Helvetica.ttc', int(9 * scale))
            except Exception:
                try:
                    font = ImageFont.truetype('arial.ttf', int(9 * scale))
                except Exception:
                    font = ImageFont.load_default()
            draw.text((lx_s, ly_s), p.name, fill='#005500', font=font,
                      anchor='mm')

        # Instance label anchor
        if self.symbol.show_instance_label:
            ilx, ily = tx(self.symbol.instance_label_dx,
                           self.symbol.instance_label_dy)
            try:
                font = ImageFont.truetype(
                    '/System/Library/Fonts/Helvetica.ttc', int(9 * scale))
            except Exception:
                try:
                    font = ImageFont.truetype('arial.ttf', int(9 * scale))
                except Exception:
                    font = ImageFont.load_default()
            draw.text((ilx, ily), '@inst', fill='#0000aa', font=font,
                      anchor='lm')

        img.thumbnail((max_size, max_size))
        return img

    # ═════════════════════════════════════════════ OBJECT TREE PANEL ════

    def _sync_tree_selection(self):
        """Fast per-redraw: only update the tree's highlight without rebuilding."""
        if not hasattr(self, '_tree') or self._tree_updating:
            return
        self._tree_updating = True
        try:
            sel_iids = [f'{kind}_{uid}'
                        for kind, uid in self._selected
                        if self._tree.exists(f'{kind}_{uid}')]
            self._tree.selection_set(sel_iids)
        finally:
            self._tree_updating = False

    def _schedule_tree_refresh(self):
        """Debounced tree rebuild: cancels any pending rebuild and re-arms it."""
        if not hasattr(self, '_tree'):
            return
        if self._tree_refresh_id is not None:
            self.master.after_cancel(self._tree_refresh_id)
        self._tree_refresh_id = self.master.after(200, self._deferred_tree_refresh)

    def _deferred_tree_refresh(self):
        """Called 200ms after the last _redraw_all; does the full tree rebuild."""
        self._tree_refresh_id = None
        self._refresh_tree()

    _TREE_CATEGORIES = [
        ('port',   'Ports'),
        ('line',   'Lines'),
        ('rect',   'Rects'),
        ('triangle', 'Triangles'),
        ('circle', 'Circles'),
        ('arc',    'Arcs'),
        ('text',   'Texts'),
    ]

    _TREE_GETTERS = {
        'port':   lambda s: s.ports,
        'line':   lambda s: s.lines,
        'rect':   lambda s: s.rects,
        'triangle': lambda s: s.triangles,
        'circle': lambda s: s.circles,
        'arc':    lambda s: s.arcs,
        'text':   lambda s: s.texts,
    }

    def _build_tree_panel(self):
        parent = self._right_panel
        tk.Label(parent, text='Objects', font=('Arial', 9, 'bold'),
                 anchor=tk.W).pack(fill=tk.X, padx=4, pady=(4, 0))
        frame = tk.Frame(parent)
        frame.pack(fill=tk.BOTH, expand=True, padx=2, pady=2)
        self._tree = ttk.Treeview(frame, selectmode='extended', show='tree')
        vsb = tk.Scrollbar(frame, orient=tk.VERTICAL,
                           command=self._tree.yview)
        self._tree.configure(yscrollcommand=vsb.set)
        self._tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        vsb.pack(side=tk.RIGHT, fill=tk.Y)
        self._tree.bind('<<TreeviewSelect>>', self._on_tree_select)
        self._tree.bind('<Button-2>', self._on_tree_right_click)
        self._tree.bind('<Button-3>', self._on_tree_right_click)
        self._tree.bind('<Double-Button-1>', self._on_tree_double_click)

        # ── Netlist port-order panel (right pane) ─────────────────
        po_lf = tk.LabelFrame(parent, text='Port Order (Netlist)', padx=4, pady=4)
        po_lf.pack(fill=tk.X, padx=4, pady=(2, 4))

        po_row = tk.Frame(po_lf)
        po_row.pack(fill=tk.X)

        self._port_order_lb = tk.Listbox(po_row, height=8, exportselection=False)
        po_sb = tk.Scrollbar(po_row, orient=tk.VERTICAL,
                             command=self._port_order_lb.yview)
        self._port_order_lb.configure(yscrollcommand=po_sb.set)
        self._port_order_lb.pack(side=tk.LEFT, fill=tk.X, expand=True)
        po_sb.pack(side=tk.RIGHT, fill=tk.Y)
        self._port_order_lb.bind('<<ListboxSelect>>', self._on_port_order_select)

        po_btns = tk.Frame(po_lf)
        po_btns.pack(fill=tk.X, pady=(4, 0))
        tk.Button(po_btns, text='Up', width=8,
                  command=lambda: self._move_port_order(-1)).pack(side=tk.LEFT, padx=(0, 4))
        tk.Button(po_btns, text='Down', width=8,
                  command=lambda: self._move_port_order(1)).pack(side=tk.LEFT)

        self._refresh_port_order_panel()

    def _refresh_port_order_panel(self):
        """Refresh the right-pane netlist port-order listbox from symbol ports."""
        if not hasattr(self, '_port_order_lb'):
            return
        lb = self._port_order_lb
        lb.delete(0, tk.END)
        for p in self.symbol.ports:
            lb.insert(tk.END, f'{p.name} ({p.direction})')

        if not self.symbol.ports:
            self._port_order_sel_idx = None
            return

        if self._port_order_sel_idx is None:
            self._port_order_sel_idx = 0
        self._port_order_sel_idx = max(0, min(self._port_order_sel_idx,
                                               len(self.symbol.ports) - 1))
        lb.selection_set(self._port_order_sel_idx)
        lb.see(self._port_order_sel_idx)

    def _on_port_order_select(self, event=None):
        if not hasattr(self, '_port_order_lb'):
            return
        sel = self._port_order_lb.curselection()
        self._port_order_sel_idx = sel[0] if sel else None

    def _move_port_order(self, delta):
        """Move selected port up/down in netlist order list."""
        if not self.symbol.ports or not hasattr(self, '_port_order_lb'):
            return
        sel = self._port_order_lb.curselection()
        if not sel:
            return
        i = sel[0]
        j = i + delta
        if j < 0 or j >= len(self.symbol.ports):
            return

        self._snapshot()
        ports = self.symbol.ports
        ports[i], ports[j] = ports[j], ports[i]
        self._port_order_sel_idx = j
        self._modified = True
        self._redraw_all()
        self.status_var.set('Port netlist order updated')

    def _obj_tree_info(self, kind, obj):
        """Return (iid, display_text) for a tree view item."""
        if kind == 'port':
            return f'port_{obj.uid}', f'{obj.name}  ({obj.direction})'
        elif kind == 'line':
            tag = '  ~' if getattr(obj, 'smooth', False) else ''
            return f'line_{obj.uid}', f'Line  [{len(obj.points)} pts]{tag}'
        elif kind == 'rect':
            return (f'rect_{obj.uid}',
                    f'Rect  ({obj.x1:.0f},{obj.y1:.0f})'
                    f'–({obj.x2:.0f},{obj.y2:.0f})')
        elif kind == 'circle':
            return f'circle_{obj.uid}', f'Circle  r={obj.r:.0f}'
        elif kind == 'triangle':
            style = 'filled' if obj.filled else 'outline'
            return f'triangle_{obj.uid}', f'Triangle  ({style})'
        elif kind == 'arc':
            return f'arc_{obj.uid}', f'Arc  {obj.extent:.0f}°'
        elif kind == 'text':
            snippet = obj.text[:14] + ('…' if len(obj.text) > 14 else '')
            return f'text_{obj.uid}', f'"{snippet}"'
        return f'{kind}_{obj.uid}', str(obj.uid)

    def _refresh_tree(self):
        """Rebuild the tree view to match current symbol and selection."""
        if not hasattr(self, '_tree'):
            return
        self._tree_updating = True
        try:
            # Remember which categories were open
            open_cats = {iid for iid in self._tree.get_children()
                         if self._tree.item(iid, 'open')}
            first_run = len(self._tree.get_children()) == 0

            self._tree.delete(*self._tree.get_children())

            for kind, label in self._TREE_CATEGORIES:
                objs = self._TREE_GETTERS[kind](self.symbol)
                if not objs:
                    continue
                cat_iid = f'cat_{kind}'
                self._tree.insert('', 'end', iid=cat_iid,
                                  text=f'{label}  ({len(objs)})',
                                  open=(first_run or cat_iid in open_cats))
                for obj in objs:
                    item_iid, item_text = self._obj_tree_info(kind, obj)
                    self._tree.insert(cat_iid, 'end',
                                      iid=item_iid, text=item_text)

            # Sync canvas selection → tree selection
            sel_iids = [f'{kind}_{uid}'
                        for kind, uid in self._selected
                        if self._tree.exists(f'{kind}_{uid}')]
            if sel_iids:
                self._tree.selection_set(sel_iids)
                self._tree.see(sel_iids[0])
        finally:
            self._tree_updating = False

    def _on_tree_select(self, event=None):
        """Handle selection changes in the tree view."""
        if self._tree_updating:
            return
        sel = self._tree.selection()
        new_sel = set()
        for iid in sel:
            if iid.startswith('cat_'):
                # Click on a category header → select all its children
                for child in self._tree.get_children(iid):
                    parts = child.split('_', 1)
                    if len(parts) == 2:
                        try:
                            new_sel.add((parts[0], int(parts[1])))
                        except ValueError:
                            pass
            else:
                parts = iid.split('_', 1)
                if len(parts) == 2:
                    try:
                        new_sel.add((parts[0], int(parts[1])))
                    except ValueError:
                        pass
        self._selected = new_sel
        # Use canvas-only redraw: calling _redraw_all() here would invoke
        # _sync_tree_selection() → selection_set() which re-fires
        # <<TreeviewSelect>> asynchronously on macOS Tk, causing an
        # infinite redraw loop and GUI freeze.
        self._redraw_canvas()

    def _on_tree_double_click(self, event):
        """Open the editor dialog for the double-clicked tree item."""
        iid = self._tree.identify_row(event.y)
        if not iid or iid.startswith('cat_'):
            return
        parts = iid.split('_', 1)
        if len(parts) != 2:
            return
        kind, uid_str = parts
        try:
            uid = int(uid_str)
        except ValueError:
            return
        obj = self._get_obj(kind, uid)
        if obj is None:
            return
        if kind == 'port':
            self._edit_port_dialog(obj)
        elif kind == 'text':
            self._edit_text_dialog(obj)
        elif kind in ('line',):
            self._edit_line_dialog(obj)
        elif kind == 'circle':
            self._edit_circle_dialog(obj)
        elif kind == 'arc':
            self._edit_arc_dialog(obj)
        elif kind == 'rect':
            self._edit_rect_dialog(obj)
        elif kind == 'triangle':
            self._edit_triangle_dialog(obj)

    def _on_tree_right_click(self, event):
        """Right-click context menu on tree items."""
        iid = self._tree.identify_row(event.y)
        if not iid or iid.startswith('cat_'):
            return
        self._tree.selection_set(iid)
        parts = iid.split('_', 1)
        if len(parts) != 2:
            return
        kind, uid_str = parts
        try:
            uid = int(uid_str)
        except ValueError:
            return
        obj = self._get_obj(kind, uid)
        if obj is None:
            return
        menu = tk.Menu(self._tree, tearoff=0)
        if kind == 'port':
            menu.add_command(
                label='Edit Port…',
                command=lambda p=obj: self._edit_port_dialog(p))
            menu.add_separator()
        elif kind == 'text':
            menu.add_command(
                label='Edit Text…',
                command=lambda t=obj: self._edit_text_dialog(t))
            menu.add_separator()
        elif kind == 'line':
            menu.add_command(
                label='Edit Line…',
                command=lambda o=obj: self._edit_line_dialog(o))
            menu.add_separator()
        elif kind == 'circle':
            menu.add_command(
                label='Edit Circle…',
                command=lambda o=obj: self._edit_circle_dialog(o))
            menu.add_separator()
        elif kind == 'arc':
            menu.add_command(
                label='Edit Arc…',
                command=lambda o=obj: self._edit_arc_dialog(o))
            menu.add_separator()
        elif kind == 'rect':
            menu.add_command(
                label='Edit Rect…',
                command=lambda o=obj: self._edit_rect_dialog(o))
            menu.add_separator()
        elif kind == 'triangle':
            menu.add_command(
                label='Edit Triangle…',
                command=lambda o=obj: self._edit_triangle_dialog(o))
            menu.add_separator()
        menu.add_command(
            label='Delete',
            command=lambda: (
                self._selected.discard((kind, uid)),
                self._delete_obj(kind, obj)
            ))
        menu.tk_popup(event.x_root, event.y_root)

    def _export_preview(self):
        if not PIL_AVAILABLE:
            messagebox.showerror('Error',
                                 'Pillow is required for image export.\n'
                                 'pip install Pillow',
                                 parent=self.master)
            return
        path = filedialog.asksaveasfilename(
            title='Export Preview',
            defaultextension='.png',
            filetypes=[('PNG Image', '*.png')],
            parent=self.master)
        if path:
            try:
                img = self._render_to_image()
                img.save(path)
                self.status_var.set(f'Preview exported: {path}')
            except Exception as exc:
                messagebox.showerror('Export Error', str(exc),
                                     parent=self.master)


# ═════════════════════════════════════════════════════════════════════════════
#  Main entry point
# ═════════════════════════════════════════════════════════════════════════════

def main():
    filepath = None
    lib_name = cell_name = view_name = None

    if len(sys.argv) > 1:
        filepath = sys.argv[1]

    root = tk.Tk()
    root.geometry('1200x800')
    editor = SymbolEditor(root, filepath=filepath,
                          lib_name=lib_name,
                          cell_name=cell_name,
                          view_name=view_name)
    root.mainloop()


if __name__ == '__main__':
    main()
