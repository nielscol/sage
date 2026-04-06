import tkinter as tk
from tkinter import ttk
from tkinter import messagebox, scrolledtext, filedialog, colorchooser
import math
import json
import re
import copy
import types
import sys
import os as _os

# Ensure the directory containing this script is on sys.path so that
# sibling modules (libman, etc.) can be imported regardless of CWD.
_SCH_DIR = _os.path.dirname(_os.path.abspath(__file__))
if _SCH_DIR not in sys.path:
    sys.path.insert(0, _SCH_DIR)

try:
    from libman import load_libs, get_cells
except ImportError:
    # Fallback: read libs.json directly from the same directory
    def load_libs():
        import json as _j
        from pathlib import Path as _P
        p = _P(_SCH_DIR) / 'libs.json'
        return _j.loads(p.read_text()) if p.exists() else {}

    def get_cells(lib_path):
        from pathlib import Path as _P
        p = _P(lib_path)
        if not p.is_dir():
            return []
        return sorted(d.name for d in p.iterdir() if d.is_dir())

# ── Cross-editor clipboard (shared across all CircuitEditor instances) ────────
# Stores a serialised snapshot of copied items so that Ctrl+C in one editor
# window and Ctrl+V in another (opened from the same libman process) works.
_CROSS_EDITOR_CLIPBOARD: dict | None = None


class Component:
    def __init__(self, comp_type, x, y, instance_name):
        self.comp_type = comp_type
        self.x = x
        self.y = y
        self.instance_name = instance_name
        self.rotation = 0
        self.flip_v = False
        self.flip_h = False
        self.canvas_items = []
        self.text_item = None
        self.selected = False
        self.terminals = []
        self.value = ''
        self.mos_params = {
            'model':      '',
            'width':      '',
            'length':     '',
            'multiplier': '',
            'nf':         '',
        }
        self.port_direction = 'input'
        self.port_type      = 'analog'
        self.port_purpose   = 'voltage'
        self.param_display = {}   # key → bool; which params to show on schematic
        self.color = None

        # Library instance fields (None for built-in components)
        self.lib_name    = None   # library name string, e.g. 'basic'
        self.cell_name   = None   # cell name string, e.g. 'Resistor'
        self.view_name   = None   # view name string, e.g. 'symbol'
        self.lib_props   = {}     # prop_name → {'value': str, 'visible': bool}
        self.lib_sym_data = None  # loaded symbol.json dict (transient, not saved)

        if comp_type == 'PMOS':
            self.flip_v = True

    def transform_point(self, lx, ly):
        angle = math.radians(self.rotation)
        cos_a = round(math.cos(angle))
        sin_a = round(math.sin(angle))
        sx = -1 if self.flip_h else 1
        sy = -1 if self.flip_v else 1
        lx, ly = lx * sx, ly * sy
        wx = lx * cos_a - ly * sin_a
        wy = lx * sin_a + ly * cos_a
        return self.x + wx, self.y + wy

    def clone(self):
        c = Component.__new__(Component)
        c.comp_type      = self.comp_type
        c.x              = self.x
        c.y              = self.y
        c.instance_name  = self.instance_name
        c.rotation       = self.rotation
        c.flip_v         = self.flip_v
        c.flip_h         = self.flip_h
        c.value          = self.value
        c.terminals      = list(self.terminals)
        c.mos_params     = dict(self.mos_params)
        c.port_direction = self.port_direction
        c.port_type      = self.port_type
        c.port_purpose   = self.port_purpose
        c.param_display  = dict(self.param_display)
        c.color          = self.color
        c.lib_name       = self.lib_name
        c.cell_name      = self.cell_name
        c.view_name      = self.view_name
        c.lib_props      = {k: dict(v) for k, v in self.lib_props.items()}
        c.lib_sym_data   = self.lib_sym_data  # shared ref, read-only
        c.canvas_items   = []
        c.text_item      = None
        c.selected       = False
        return c

    def is_port(self):
        return self.comp_type == 'Port'


class Wire:
    def __init__(self, x1, y1, x2, y2):
        self.x1 = x1
        self.y1 = y1
        self.x2 = x2
        self.y2 = y2
        self.canvas_item    = None
        self.label_item     = None
        self.selected       = False
        self.net_name       = ''
        self.net_name_manual = False  # True only when user explicitly set the name
        self.label_dx       = None   # manual label offset from midpoint X (world), None=auto
        self.label_dy       = None   # manual label offset from midpoint Y (world), None=auto
        self.color          = None

    def midpoint(self):
        return (self.x1 + self.x2) / 2, (self.y1 + self.y2) / 2

    def clone(self):
        w = Wire(self.x1, self.y1, self.x2, self.y2)
        w.net_name        = self.net_name
        w.net_name_manual = self.net_name_manual
        w.label_dx        = self.label_dx
        w.label_dy        = self.label_dy
        w.color           = self.color
        return w


class Junction:
    """Manually placed junction dot."""
    def __init__(self, x, y):
        self.x = x
        self.y = y
        self.canvas_item = None
        self.selected    = False
        self.color       = None

    def clone(self):
        j = Junction(self.x, self.y)
        j.color = self.color
        return j


class TextNote:
    def __init__(self, x, y, text, font_size=10, font_bold=False):
        self.x           = x
        self.y           = y
        self.text        = text
        self.font_size   = font_size
        self.font_bold   = bool(font_bold)
        self.canvas_item = None
        self.selected    = False
        self.color       = None

    def clone(self):
        t = TextNote(self.x, self.y, self.text,
                     self.font_size, self.font_bold)
        t.color = self.color
        return t


class Annotation:
    def __init__(self, kind, x1, y1, x2, y2, dashed=True):
        self.kind = kind  # line | arrow | rect | circle | ellipse
        self.x1 = x1
        self.y1 = y1
        self.x2 = x2
        self.y2 = y2
        self.dashed = dashed
        self.selected = False
        self.canvas_items = []
        self.color = None

    def clone(self):
        a = Annotation(self.kind, self.x1, self.y1,
                       self.x2, self.y2, self.dashed)
        a.selected = self.selected
        a.color = self.color
        return a


# ═══════════════════════════════════════════════════ Netlist auto-placer ════

class _NLPlacer:
    """Parse a SPICE netlist and produce a schematic placement with routing."""

    G  = 20   # placement / rail grid (full-grid, matches CircuitEditor.GRID_SIZE)
    HG = 10   # routing / terminal grid (half-grid, matches CircuitEditor.snap g = GRID_SIZE//2)

    _RE_PWR  = re.compile(r'^(vdd|avdd|vcc|vdda?|vddio|supply|vd)\d*$', re.I)
    _RE_GND  = re.compile(r'^(vss|gnd|agnd|avss|ground|vgnd)\d*$|^0$', re.I)
    _RE_INP  = re.compile(r'^(vin[pn+\-]?|vi[pn]|in[pn+\-]?|inp|inn|vinp|vinn|input|in)\d*$', re.I)
    _RE_OUT  = re.compile(r'^(vout[pn+\-]?|out[pn+\-]?|vo[pn]?|output|outp|outn)\d*$', re.I)
    _RE_BIAS = re.compile(r'(bias|^vb\d*$|^ib\d*$|^vref\d*$|^iref\d*$)', re.I)

    def __init__(self):
        self.instances = []
        self.placed    = []
        self.ports     = []
        self.wire_segs = []
        self.errors    = []       # filled by _verify()

    @staticmethod
    def parse(text):
        """Parse SPICE text and return list of instance dicts."""
        lines = []
        for raw in text.splitlines():
            s = raw.strip()
            if s.startswith('+') and lines:
                lines[-1] = lines[-1] + ' ' + s[1:].strip()
            else:
                lines.append(s)

        instances = []
        for line in lines:
            if not line or line.startswith(('*', '.', '$', '/')):
                continue
            toks   = line.split()
            name   = toks[0]
            prefix = name[0].upper()
            nets   = [t.upper() for t in toks[1:] if '=' not in t]
            params = {}
            for t in toks[1:]:
                if '=' in t:
                    k, v = t.split('=', 1)
                    params[k.lower()] = v

            if prefix == 'M' and len(nets) >= 4:
                model = nets[4] if len(nets) > 4 else ''
                mtype = 'PMOS' if model.upper().startswith('P') else 'NMOS'
                instances.append({
                    'name': name, 'type': mtype,
                    'nets': nets[:4], 'value': '',
                    'mos_params': {
                        'model':      model,
                        'width':      params.get('w',  params.get('width', '')),
                        'length':     params.get('l',  params.get('length', '')),
                        'multiplier': params.get('m',  params.get('mult', '')),
                        'nf':         params.get('nf', ''),
                    },
                })

            elif prefix in ('R', 'C', 'L') and len(nets) >= 2:
                stype = {'R': 'Resistor', 'C': 'Capacitor', 'L': 'Inductor'}[prefix]
                value = nets[2] if len(nets) > 2 else ''
                instances.append({'name': name, 'type': stype,
                                  'nets': nets[:2], 'value': value,
                                  'mos_params': {
                                      'multiplier': params.get('m', params.get('multiplier', '')),
                                  }})

            elif prefix == 'V' and len(nets) >= 2:
                value = ' '.join(toks[3:]) if len(toks) > 3 else ''
                instances.append({'name': name, 'type': 'VSource',
                                  'nets': nets[:2], 'value': value, 'mos_params': {}})

            elif prefix == 'I' and len(nets) >= 2:
                value = ' '.join(toks[3:]) if len(toks) > 3 else ''
                instances.append({'name': name, 'type': 'ISource',
                                  'nets': nets[:2], 'value': value, 'mos_params': {}})

            elif prefix == 'D' and len(nets) >= 2:
                model = nets[2] if len(nets) > 2 else ''
                instances.append({'name': name, 'type': 'Diode',
                                  'nets': nets[:2], 'value': model, 'mos_params': {}})
        return instances

    def _cls(self, net):
        """Classify a net name."""
        n = net.strip()
        if n == '0' or self._RE_GND.match(n):  return 'gnd'
        if self._RE_PWR.match(n):               return 'pwr'
        if self._RE_INP.match(n):               return 'input'
        if self._RE_OUT.match(n):               return 'output'
        if self._RE_BIAS.match(n):              return 'bias'
        return 'internal'

    def _all_nets(self):
        ns = set()
        for i in self.instances:
            ns.update(i.get('nets', []))
        return ns

    def _detect_diff_pairs(self):
        by_src = {}
        for i, inst in enumerate(self.instances):
            if inst['type'] in ('NMOS', 'PMOS') and len(inst['nets']) >= 3:
                key = (inst['type'], inst['nets'][2])
                by_src.setdefault(key, []).append(i)
        pairs = []
        for (mtype, src), idxs in by_src.items():
            if len(idxs) < 2:
                continue
            for a in range(len(idxs)):
                for b in range(a + 1, len(idxs)):
                    ia, ib = idxs[a], idxs[b]
                    ga = self.instances[ia]['nets'][1]
                    gb = self.instances[ib]['nets'][1]
                    if ga != gb:
                        pairs.append({
                            'type':    mtype,     'src':     src,
                            'idx_l':   ia,        'idx_r':   ib,
                            'gate_l':  ga,        'gate_r':  gb,
                            'drain_l': self.instances[ia]['nets'][0],
                            'drain_r': self.instances[ib]['nets'][0],
                        })
        return pairs

    def _detect_mirrors(self):
        mirrors = []; seen = set()
        for i, inst in enumerate(self.instances):
            if inst['type'] not in ('NMOS', 'PMOS') or len(inst['nets']) < 3:
                continue
            d, g, s = inst['nets'][0], inst['nets'][1], inst['nets'][2]
            if d == g and i not in seen:
                copies = [
                    j for j, oi in enumerate(self.instances)
                    if j != i and oi['type'] == inst['type']
                    and len(oi['nets']) >= 3
                    and oi['nets'][1] == g and oi['nets'][2] == s
                    and oi['nets'][0] != g
                ]
                if copies:
                    mirrors.append({'ref': i, 'copies': copies,
                                    'type': inst['type'],
                                    'gate_net': g, 'src_net': s})
                    seen.add(i); seen.update(copies)
        return mirrors

    def _is_cross_coupled(self, il, ir):
        dl = self.instances[il]['nets'][0]; gl = self.instances[il]['nets'][1]
        dr = self.instances[ir]['nets'][0]; gr = self.instances[ir]['nets'][1]
        return gl == dr and gr == dl

    def _find_load(self, drain_net, types, src_nets, excl):
        for i, inst in enumerate(self.instances):
            if i in excl or inst['type'] not in types:
                continue
            nts = inst.get('nets', [])
            if len(nts) >= 2 and nts[0] == drain_net:
                if not src_nets or nts[-1] in src_nets or (len(nts) > 2 and nts[2] in src_nets):
                    return i
        return None

    def _find_tail(self, tail_net, sink_nets, excl):
        for i, inst in enumerate(self.instances):
            if i in excl:
                continue
            nts = inst.get('nets', [])
            if inst['type'] in ('ISource', 'VSource') and len(nts) >= 2:
                if tail_net in nts and any(n in sink_nets for n in nts):
                    return i
            elif inst['type'] in ('NMOS', 'PMOS') and len(nts) >= 3:
                if nts[2] == tail_net and any(n in sink_nets for n in nts):
                    return i
        return None

    @staticmethod
    def _tp(cx, cy, flip_h, flip_v, rot, lx, ly):
        """Compute snapped world position of local terminal (lx, ly).
        Snaps to the half-grid (HG=10) so that half-grid terminals such as
        the MOS body pin at local (0, 10) are represented exactly."""
        g  = _NLPlacer.HG          # half-grid snapping
        ca = round(math.cos(math.radians(rot)))
        sa = round(math.sin(math.radians(rot)))
        lx2 = lx * (-1 if flip_h else 1)
        ly2 = ly * (-1 if flip_v else 1)
        wx  = lx2 * ca - ly2 * sa
        wy  = lx2 * sa + ly2 * ca
        return round((cx + wx) / g) * g, round((cy + wy) / g) * g

    def _term_positions(self, idx):
        """Return [(net, wx, wy), ...] for a placed instance."""
        inst = self.instances[idx]
        if 'x' not in inst:
            return []
        x, y   = inst['x'], inst['y']
        fh     = inst.get('flip_h', False)
        fv     = inst.get('flip_v', inst['type'] == 'PMOS')
        rot    = inst.get('rotation', 0)
        tp     = self._tp
        nts    = inst.get('nets', [])
        if inst['type'] in ('NMOS', 'PMOS'):
            # D  G    S    B (body)
            # B is at local (0, HG=10): exact half-grid position matching the
            # drawn body-terminal stub on the NMOS/PMOS symbol.  _tp now snaps
            # at HG resolution so this maps correctly to world (cx, cy+10).
            local = [(0,-40), (-40,0), (0,40), (0,10)]
        else:
            local = [(0,-40), (0,40)]           # top bottom
        return [(nts[i], *tp(x, y, fh, fv, rot, lx, ly))
                for i, (lx, ly) in enumerate(local) if i < len(nts)]

    def _net_term_map(self):
        """Return {net: [(wx,wy), ...]} for all placed instances + ports."""
        pos = {}
        for i in range(len(self.instances)):
            for net, wx, wy in self._term_positions(i):
                pos.setdefault(net, []).append((wx, wy))
        for p in self.ports:
            pos.setdefault(p['name'], []).append((p['x'], p['y']))
        return pos

    def _snap(self, v):
        g = self.G; return round(v / g) * g

    def _place_inst(self, idx, x, y, flip_h=False, flip_v=None, rotation=0):
        g    = self.G
        inst = self.instances[idx]
        inst['x']        = round(x / g) * g
        inst['y']        = round(y / g) * g
        inst['flip_h']   = flip_h
        inst['flip_v']   = (inst['type'] == 'PMOS') if flip_v is None else flip_v
        inst['rotation'] = rotation
        if inst not in self.placed:
            self.placed.append(inst)

    def _add_wire(self, x1, y1, x2, y2, net=''):
        g = self.HG              # snap to half-grid so half-grid terminals connect exactly
        x1 = round(x1/g)*g; y1 = round(y1/g)*g
        x2 = round(x2/g)*g; y2 = round(y2/g)*g
        if (x1, y1) != (x2, y2):
            self.wire_segs.append((x1, y1, x2, y2, net))

    def _add_port(self, x, y, name, direction, flip_h=False):
        g = self.G
        self.ports.append({'x': round(x/g)*g, 'y': round(y/g)*g,
                           'name': name, 'direction': direction,
                           'flip_h': flip_h})

    # ══════════════════════════════════════════════════════════════
    # Device symbol bounding-box obstacles
    # ══════════════════════════════════════════════════════════════

    def _device_blocked_pts(self):
        """Return the set of half-grid points that lie inside device symbol bodies.

        For MOS devices the body spans [-G, +G] × [-G, +G] at HG resolution.
        Three axes are left OPEN so that terminal stub wires can pass through:
          lx == 0         drain / source / body-terminal vertical approach
          ly == 0         gate horizontal approach
          ly == HG (=10)  body-terminal sideways exit row (B stub detours here)

        For passive/source devices (R, C, L, V, I, D) only the centre column
        is blocked at HG resolution (the device body is narrow and vertical).
        """
        G   = self.G
        HG  = self.HG
        blocked = set()
        for inst in self.instances:
            if 'x' not in inst:
                continue
            cx  = inst['x'];  cy = inst['y']
            fh  = inst.get('flip_h', False)
            fv  = inst.get('flip_v', False)
            rot = inst.get('rotation', 0)
            if inst['type'] in ('NMOS', 'PMOS'):
                # Solid half-grid block over [-G,+G]×[-G,+G] minus the three
                # open axes described above.
                local_pts = [
                    (lx, ly)
                    for lx in range(-G, G + HG, HG)
                    for ly in range(-G, G + HG, HG)
                    if lx != 0 and ly != 0 and ly != HG
                ]
            elif inst['type'] in ('Resistor', 'Capacitor', 'Inductor',
                                  'VSource',  'ISource',   'Diode'):
                # Narrow vertical body: block centre column at HG resolution,
                # excluding the terminal endpoints at ±2G.
                local_pts = [(0, ly) for ly in range(-G, G + HG, HG)]
            else:
                continue
            for lx, ly in local_pts:
                wx, wy = self._tp(cx, cy, fh, fv, rot, lx, ly)
                blocked.add((wx, wy))
        return blocked

    # ══════════════════════════════════════════════════════════════
    # Isolated routing step (called once per routing pass)
    # ══════════════════════════════════════════════════════════════

    def _run_routing(self, nc, pwr_all, Y_VDD, Y_VSS,
                     n_rail_wires, use_bbox=True):
        """Trim wire_segs back to rail-only, then redo supply stubs +
        signal routing.  Device bboxes are used as routing obstacles
        unless *use_bbox* is False (relaxed final-pass mode)."""
        G = self.G
        # Restore rail wires only
        self.wire_segs = self.wire_segs[:n_rail_wires]

        # Seed occupancy from rail wires
        occ = self._build_occ()

        # Device body obstacles
        if use_bbox:
            for pt in self._device_blocked_pts():
                occ.setdefault(pt, set()).add('__BLK__')

        # Supply stubs: each pwr/gnd terminal connects straight to its rail.
        # Body (B) terminals need special treatment at half-grid (HG) positions:
        #   B == S net → draw B→S short stub (S stub then routes S → rail).
        #   B != S net → detour sideways (±2G first) to miss the S terminal.
        for i, inst in enumerate(self.instances):
            if 'x' not in inst:
                continue
            is_mos  = inst['type'] in ('NMOS', 'PMOS')
            nts     = inst.get('nets', [])
            src_net = nts[2].upper() if (is_mos and len(nts) > 2) else ''
            for term_idx, (net, wx, wy) in enumerate(self._term_positions(i)):
                cls = nc.get(net, 'internal')
                is_body = is_mos and (term_idx == 3)
                is_supply = cls in ('pwr', 'gnd')
                if not is_supply:
                    continue
                rail_y = Y_VDD if cls == 'pwr' else Y_VSS
                if is_body and net.upper() != src_net:
                    # Body net differs from source net: detour sideways to avoid
                    # crossing the source terminal which lies directly in the path.
                    # Start with ±2G first: those steps land OUTSIDE the blocked
                    # device body ([-G,+G] box) so both legs are guaranteed clear.
                    for side_dx in (2*G, -2*G, 3*G, -3*G, G, -G):
                        side_x = wx + side_dx
                        # Check the short horizontal leg for conflicts
                        conf = self._seg_conflicts(wx, wy, side_x, wy, net, occ)
                        vconf = self._seg_conflicts(side_x, wy, side_x, rail_y, net, occ)
                        if conf == 0 and vconf == 0:
                            self._add_wire(wx, wy, side_x, wy, net)
                            self._add_wire(side_x, wy, side_x, rail_y, net)
                            self._update_occ(occ, wx, wy, side_x, wy, net)
                            self._update_occ(occ, side_x, wy, side_x, rail_y, net)
                            break
                    else:
                        # All offsets conflicted — fall back to straight stub
                        self._add_wire(wx, wy, wx, rail_y, net)
                        self._update_occ(occ, wx, wy, wx, rail_y, net)
                elif is_body and net.upper() == src_net:
                    # B == S net: connect B directly to the S terminal with a
                    # short stub along the device's lx=0 open axis.
                    # (The S stub, drawn for term_idx==2 above, routes S→rail.)
                    # B is at (wx, wy) = (cx, cy±HG).  S is at (cx, cy±2*G).
                    tpos = self._term_positions(i)
                    if len(tpos) > 2:
                        _, sx, sy = tpos[2]   # source terminal (index 2)
                        self._add_wire(wx, wy, sx, sy, net)
                        self._update_occ(occ, wx, wy, sx, sy, net)
                else:
                    self._add_wire(wx, wy, wx, rail_y, net)
                    self._update_occ(occ, wx, wy, wx, rail_y, net)

        # Pre-seed all terminal positions so they appear as obstacles
        # to routing of foreign nets.
        for i, inst in enumerate(self.instances):
            if 'x' not in inst:
                continue
            for net, wx, wy in self._term_positions(i):
                if net:
                    occ.setdefault((wx, wy), set()).add(net)
        for p in self.ports:
            if p['name']:
                occ.setdefault((p['x'], p['y']), set()).add(p['name'])

        # Route all signal nets in priority order
        net_map = self._net_term_map()
        priority = ['bias', 'internal', 'input', 'output']
        def _key(net):
            c = nc.get(net, 'internal')
            return priority.index(c) if c in priority else len(priority)
        for net in sorted(net_map, key=_key):
            if net in pwr_all:
                continue
            self._route_net_safe(net, net_map[net], occ)

        # Deduplicate coincident segments that multi-pass may create
        self.wire_segs = list(dict.fromkeys(self.wire_segs))
        return occ

    # ══════════════════════════════════════════════════════════════
    # Grid occupancy and short-avoiding routing
    # ══════════════════════════════════════════════════════════════

    def _wire_pts(self, x1, y1, x2, y2):
        """Enumerate every half-grid point on a Manhattan segment (inclusive).
        Uses HG=10 steps so that half-grid wire endpoints and terminals are
        represented at full resolution for conflict detection."""
        g = self.HG              # half-grid step
        pts = []
        if x1 == x2:                          # vertical
            lo, hi = (y1, y2) if y1 <= y2 else (y2, y1)
            y = lo
            while y <= hi:
                pts.append((x1, y)); y += g
        else:                                  # horizontal
            lo, hi = (x1, x2) if x1 <= x2 else (x2, x1)
            y = y1  # y1 == y2 for a valid horizontal segment
            x = lo
            while x <= hi:
                pts.append((x, y)); x += g
        return pts

    def _build_occ(self):
        """Build {(x,y): set(nets)} from current wire_segs."""
        occ = {}
        for x1, y1, x2, y2, net in self.wire_segs:
            for pt in self._wire_pts(x1, y1, x2, y2):
                occ.setdefault(pt, set()).add(net)
        return occ

    def _update_occ(self, occ, x1, y1, x2, y2, net):
        for pt in self._wire_pts(x1, y1, x2, y2):
            occ.setdefault(pt, set()).add(net)

    def _seg_conflicts(self, x1, y1, x2, y2, net, occ):
        """Count grid points on segment already occupied by a DIFFERENT net."""
        count = 0
        for pt in self._wire_pts(x1, y1, x2, y2):
            if pt in occ:
                foreign = {n for n in occ[pt] if n and n != net}
                if foreign:
                    count += 1
        return count

    def _route_net_safe(self, net, positions, occ):
        """Prim-MST Manhattan routing with short-avoidance.
        * L-corner selection scores both options and picks the cleaner one.
        * For straight (same-axis) segments that still cross a foreign net,
          a 3-segment U-shaped detour is attempted at successive x or y offsets.
        """
        G   = self.G
        pts = list(dict.fromkeys(positions))
        if len(pts) < 2:
            return
        pts.sort(key=lambda p: (p[1], p[0]))
        connected = [pts[0]]
        remaining = list(pts[1:])

        def _lay(x1, y1, x2, y2):
            """Commit a single straight segment (must be axis-aligned)."""
            self._add_wire(x1, y1, x2, y2, net)
            self._update_occ(occ, x1, y1, x2, y2, net)

        def _try_straight(x1, y1, x2, y2):
            """Route a straight segment; if blocked use a U-shaped detour."""
            if self._seg_conflicts(x1, y1, x2, y2, net, occ) == 0:
                _lay(x1, y1, x2, y2)
                return
            # Straight is blocked — try U-detours on the perpendicular axis
            if x1 == x2:                # vertical → step sideways
                for dx in [G, -G, 2*G, -2*G, 3*G, -3*G, 4*G, -4*G]:
                    mx = x1 + dx
                    c = (self._seg_conflicts(x1, y1, mx, y1, net, occ) +
                         self._seg_conflicts(mx, y1, mx, y2, net, occ) +
                         self._seg_conflicts(mx, y2, x2, y2, net, occ))
                    if c == 0:
                        _lay(x1, y1, mx, y1)
                        _lay(mx, y1, mx, y2)
                        _lay(mx, y2, x2, y2)
                        return
            else:                        # horizontal → step up or down
                for dy in [G, -G, 2*G, -2*G, 3*G, -3*G]:
                    my = y1 + dy
                    c = (self._seg_conflicts(x1, y1, x1, my, net, occ) +
                         self._seg_conflicts(x1, my, x2, my, net, occ) +
                         self._seg_conflicts(x2, my, x2, y2, net, occ))
                    if c == 0:
                        _lay(x1, y1, x1, my)
                        _lay(x1, my, x2, my)
                        _lay(x2, my, x2, y2)
                        return
            # Fallback: draw straight regardless (shows as short in verify)
            _lay(x1, y1, x2, y2)

        while remaining:
            best_d, best_c, best_r = float('inf'), None, None
            for c in connected:
                for r in remaining:
                    d = abs(r[0]-c[0]) + abs(r[1]-c[1])
                    if d < best_d:
                        best_d, best_c, best_r = d, c, r
            cx, cy = best_c
            rx, ry = best_r
            if cx == rx:
                _try_straight(cx, cy, rx, ry)
            elif cy == ry:
                _try_straight(cx, cy, rx, ry)
            else:
                # Score both L-corners
                s1 = (self._seg_conflicts(cx, cy, cx, ry, net, occ) +
                      self._seg_conflicts(cx, ry, rx, ry, net, occ))
                s2 = (self._seg_conflicts(cx, cy, rx, cy, net, occ) +
                      self._seg_conflicts(rx, cy, rx, ry, net, occ))
                if s1 <= s2:
                    _try_straight(cx, cy, cx, ry)
                    _try_straight(cx, ry, rx, ry)
                else:
                    _try_straight(cx, cy, rx, cy)
                    _try_straight(rx, cy, rx, ry)
            connected.append(best_r)
            remaining.remove(best_r)

    # ══════════════════════════════════════════════════════════════
    # Orientation optimisation
    # ══════════════════════════════════════════════════════════════

    def _est_wire_cost(self, idx):
        """Sum of Manhattan distances from each terminal of idx to its net partners."""
        other = {}
        for i, oi in enumerate(self.instances):
            if i == idx or 'x' not in oi:
                continue
            for net, wx, wy in self._term_positions(i):
                other.setdefault(net, []).append((wx, wy))
        for p in self.ports:
            other.setdefault(p['name'], []).append((p['x'], p['y']))
        total = 0
        for net, wx, wy in self._term_positions(idx):
            for ox, oy in other.get(net, []):
                total += abs(wx-ox) + abs(wy-oy)
        return total

    def _opt_orientation(self, idx):
        """Try flip_h × flip_v combinations; keep the orientation with lowest wire cost."""
        inst = self.instances[idx]
        if 'x' not in inst:
            return
        is_mos = inst['type'] in ('NMOS', 'PMOS')
        combos = [(False, False), (False, True)]
        if is_mos:
            combos += [(True, False), (True, True)]
        saved_fh = inst.get('flip_h', False)
        saved_fv = inst.get('flip_v', inst['type'] == 'PMOS')
        best_cost, best_fh, best_fv = float('inf'), saved_fh, saved_fv
        for fh, fv in combos:
            inst['flip_h'] = fh
            inst['flip_v'] = fv
            c = self._est_wire_cost(idx)
            if c < best_cost:
                best_cost, best_fh, best_fv = c, fh, fv
        inst['flip_h'] = best_fh
        inst['flip_v'] = best_fv

    # ══════════════════════════════════════════════════════════════
    # Smart placement for remaining (non-topology) devices
    # ══════════════════════════════════════════════════════════════

    def _net_centroids(self, idx):
        """Return {net: (cx, cy)} for nets of instance idx, based on already-placed peers."""
        G   = self.G
        pos = {}
        for i, oi in enumerate(self.instances):
            if i == idx or 'x' not in oi:
                continue
            for net, wx, wy in self._term_positions(i):
                pos.setdefault(net, []).append((wx, wy))
        for p in self.ports:
            pos.setdefault(p['name'], []).append((p['x'], p['y']))
        centroids = {}
        inst_nets = self.instances[idx].get('nets', [])
        for net in inst_nets:
            pts = pos.get(net, [])
            if pts:
                cx = round(sum(p[0] for p in pts) / len(pts) / G) * G
                cy = round(sum(p[1] for p in pts) / len(pts) / G) * G
                centroids[net] = (cx, cy)
        return centroids

    def _place_smart(self, idx, pwr_nets, gnd_nets, occ_xy, y_min, y_max):
        """Place device at its centroid, avoiding occupied positions."""
        G    = self.G
        inst = self.instances[idx]
        nets = inst.get('nets', [])
        centroids = self._net_centroids(idx)

        # Ideal centre = mean of all connected net centroids
        pts_all = list(centroids.values())
        if pts_all:
            cx = round(sum(p[0] for p in pts_all) / len(pts_all) / G) * G
            cy = round(sum(p[1] for p in pts_all) / len(pts_all) / G) * G
        else:
            cx, cy = 0, (y_min + y_max) // 2

        # Bias VDD-connected devices toward top; GND-connected toward bottom
        if nets:
            c0 = self._cls(nets[0])
            c1 = self._cls(nets[1]) if len(nets) > 1 else 'internal'
            if c0 == 'pwr' or c1 == 'pwr':
                cy = min(cy, y_min + 3*G)
            elif c0 == 'gnd' or c1 == 'gnd':
                cy = max(cy, y_max - 3*G)
        cy = max(y_min, min(y_max, cy))

        # Default orientation, then optimise
        inst['flip_h'] = False
        inst['flip_v'] = (inst['type'] == 'PMOS')

        # 5G spiral steps guarantee no terminal overlap regardless of flip orientation
        # (terminals span ±2G from centre; 5G > 2G+2G prevents collision in any single axis)
        MIN_SEP = 5 * G

        def _slot_free(tx, ty):
            """True if (tx,ty) is at least MIN_SEP away from all used centres
            in at least one axis — prevents terminal-level collision."""
            return all(abs(tx - ox) >= MIN_SEP or abs(ty - oy) >= MIN_SEP
                       for ox, oy in occ_xy)

        candidates = [(0, 0)]
        for r in range(1, 15):
            for dx in range(-r, r+1):
                for dy in range(-r, r+1):
                    if abs(dx) == r or abs(dy) == r:
                        candidates.append((dx * MIN_SEP, dy * MIN_SEP))

        for dx, dy in candidates:
            tx = cx + dx
            ty = max(y_min, min(y_max, cy + dy))
            if _slot_free(tx, ty):
                self._place_inst(idx, tx, ty)
                self._opt_orientation(idx)
                occ_xy.add((tx, ty))
                return
        # Fallback (should rarely trigger)
        self._place_inst(idx, cx, cy)
        self._opt_orientation(idx)
        occ_xy.add((cx, cy))

    # ══════════════════════════════════════════════════════════════
    # Connectivity verification (run after routing)
    # ══════════════════════════════════════════════════════════════

    def _verify(self):
        """Check placement completeness, connectivity, and shorts.
        Fills and returns self.errors.

        Short classification:
          - Two TERMINALS of different nets at the same point   → SHORT
          - Wire ENDPOINT of net A on the body of wire net B    → WIRE SHORT (T-junction)
          - Two wire ENDPOINTS of different nets coinciding     → WIRE SHORT
          - X-crossings (body-of-A crosses body-of-B)          → OK (no junction implied)

        Open classification:
          - A device terminal has no wire (or adjacent same-net terminal) → OPEN
        """
        self.errors = []
        G = self.G

        # ── 1. All instances must be placed ──────────────────────────────────
        for inst in self.instances:
            if 'x' not in inst:
                self.errors.append(
                    f"NOT PLACED: {inst.get('name','?')} ({inst.get('type','?')})")

        # ── 2. No two different nets at the same terminal point ───────────────
        pt_nets: dict = {}
        for i, inst in enumerate(self.instances):
            if 'x' not in inst:
                continue
            for net, wx, wy in self._term_positions(i):
                if net:
                    pt_nets.setdefault((wx, wy), set()).add(net)
        for p in self.ports:
            if p['name']:
                pt_nets.setdefault((p['x'], p['y']), set()).add(p['name'])
        for pt, nets in pt_nets.items():
            clean = {n for n in nets if n and n != '__BLK__'}
            if len(clean) > 1:
                self.errors.append(f"SHORT at {pt}: {sorted(clean)}")

        # ── 3. Wire segments: flag T-junctions and endpoint collisions ────────
        # Build endpoint / body occupancy (X-crossings are NOT flagged).
        ep_nets: dict  = {}   # point → set of nets with an endpoint here
        bod_nets: dict = {}   # point → set of nets that pass through (non-endpoint)
        for x1, y1, x2, y2, net in self.wire_segs:
            if not net or net == '__BLK__':
                continue
            seg_pts   = self._wire_pts(x1, y1, x2, y2)
            endpoints = {(x1, y1), (x2, y2)}
            for pt in seg_pts:
                if pt in endpoints:
                    ep_nets.setdefault(pt, set()).add(net)
                else:
                    bod_nets.setdefault(pt, set()).add(net)

        # Endpoint-on-endpoint collisions between different nets
        for pt, nets in ep_nets.items():
            clean = {n for n in nets if n and n != '__BLK__'}
            if len(clean) > 1:
                self.errors.append(
                    f"WIRE SHORT at {pt}: endpoint collision {sorted(clean)}")

        # Endpoint of net A lying on body of net B → unintended T-junction
        for pt, e_nets in ep_nets.items():
            if pt in bod_nets:
                b_nets = bod_nets[pt]
                for en in e_nets:
                    for bn in b_nets:
                        if en and bn and en != bn and en != '__BLK__' and bn != '__BLK__':
                            self.errors.append(
                                f"WIRE SHORT at {pt}: '{en}' endpoint on '{bn}' wire")

        # ── 4. Every device terminal must be reachable ────────────────────────
        # Build a mapping (port) → net for all wire points
        term_reach: dict = {}
        for x1, y1, x2, y2, net in self.wire_segs:
            if not net or net == '__BLK__':
                continue
            for pt in self._wire_pts(x1, y1, x2, y2):
                term_reach[pt] = net

        for i, inst in enumerate(self.instances):
            if 'x' not in inst:
                continue
            for net, wx, wy in self._term_positions(i):
                if not net:
                    continue
                # Acceptable if: wire at (wx,wy) carries this net, OR any
                # immediately adjacent point (±G or ±HG) has a wire of this
                # net (tolerance for stubs and half-grid rounding), OR two
                # same-net terminals are adjacent (direct connection, no wire).
                HG = G // 2
                neighbors = [
                    (wx,      wy),
                    (wx+G,    wy),   (wx-G,    wy),
                    (wx,      wy+G), (wx,      wy-G),
                    (wx+HG,   wy),   (wx-HG,   wy),
                    (wx,      wy+HG),(wx,      wy-HG),
                ]
                wire_ok = any(term_reach.get(p) == net for p in neighbors)
                term_ok = any(
                    net2 == net and abs(wx-wx2) + abs(wy-wy2) <= G
                    for j, oi in enumerate(self.instances)
                    if j != i and 'x' in oi
                    for net2, wx2, wy2 in self._term_positions(j)
                )
                if not wire_ok and not term_ok:
                    self.errors.append(
                        f"OPEN: {inst.get('name','?')} terminal '{net}' "
                        f"at ({wx},{wy}) has no wire")
        return self.errors

    # ══════════════════════════════════════════════════════════════
    # Post-routing port position adjuster
    # ══════════════════════════════════════════════════════════════

    def _fix_port_positions(self, occ):
        """Relocate any port whose grid point intersects the body of a
        foreign-net wire.  Ports are stepped in their outward direction
        (away from the circuit) in G increments until a clear point is
        found.  This prevents ports from accidentally T-junctioning onto
        wires they do not belong to."""
        G = self.G
        for p in self.ports:
            # Determine outward step direction.
            # flip_h=False → port chevron exits leftward  → step left to clear
            # flip_h=True  → port chevron exits rightward → step right to clear
            dx = -G if not p.get('flip_h', False) else G
            for _ in range(12):          # at most 12 × G steps = 240 px
                here = occ.get((p['x'], p['y']), set())
                # Only conflict if a DIFFERENT net's wire body passes through
                # this point (endpoint on endpoint is fine; same net is fine).
                foreign = {
                    n for n in here
                    if n and n != p['name'] and n != '__BLK__'
                }
                if not foreign:
                    break
                p['x'] += dx

    # ══════════════════════════════════════════════════════════════
    # Main placement entry point
    # ══════════════════════════════════════════════════════════════

    def place(self):
        G  = self.G
        nc = {n: self._cls(n) for n in self._all_nets()}

        pwr_nets = {n for n,c in nc.items() if c == 'pwr'}
        gnd_nets = {n for n,c in nc.items() if c == 'gnd'}
        pwr_all  = {n for n,c in nc.items() if c in ('pwr', 'gnd')}
        placed_set = set()
        occ_xy  = set()  # set of (x,y) centre positions already used

        diff_pairs = self._detect_diff_pairs()

        # ── Rail bounds (determined per circuit; defaults updated below) ──
        Y_VDD = 0
        Y_VSS = 0
        X_RAIL_L = 0
        X_RAIL_R = 0

        # ══════════════════════════════════════════════════════════
        # Differential pair block
        # ══════════════════════════════════════════════════════════
        if diff_pairs:
            dp = diff_pairs[0]
            il, ir = dp['idx_l'], dp['idx_r']

            # Gate naming heuristic: INP/VIP → left; INN/VIM → right
            for flip in range(2):
                gl = dp['gate_l']; gr = dp['gate_r']
                gcl = nc.get(gl, 'internal'); gcr = nc.get(gr, 'internal')
                swap = False
                if gcr == 'input' and gcl != 'input':
                    swap = True
                elif gcl == gcr and gl > gr:
                    swap = True
                elif re.search(r'[pn]$', gl, re.I) and re.search(r'[pn]$', gr, re.I):
                    if re.search(r'p$|\+$', gr, re.I) and re.search(r'n$|\-$', gl, re.I):
                        swap = True
                if swap:
                    il, ir = ir, il
                    dp['gate_l'],  dp['gate_r']  = dp['gate_r'],  dp['gate_l']
                    dp['drain_l'], dp['drain_r'] = dp['drain_r'], dp['drain_l']
                else:
                    break

            mtype = dp['type']
            COL = 6*G
            X_L, X_R, X_C = -COL, COL, 0

            # ── Grid rows (generous spacing to reduce routing congestion) ──
            if mtype == 'NMOS':
                # From top: VDD rail → PMOS loads → NMOS pair → source node →
                #           tail ISource → VSS rail
                Y_VDD  = 0
                Y_LOAD = 4*G
                Y_PAIR = 10*G    # NMOS drain coincides with PMOS drain
                Y_SRC  = Y_PAIR + 4*G  # source/tail node (Y_PAIR + half-height)
                Y_TAIL = Y_PAIR + 8*G  # tail ISource centre
                Y_VSS  = Y_PAIR + 14*G

                self._place_inst(il, X_L, Y_PAIR, flip_h=False, flip_v=False)
                self._place_inst(ir, X_R, Y_PAIR, flip_h=True,  flip_v=False)
                fv_load = True   # PMOS loads
                Y_LOAD_ACTUAL = Y_LOAD
            else:
                # PMOS diff pair: VDD rail → tail ISource → PMOS pair →
                #                 drain node → NMOS loads → VSS rail
                Y_VDD   = 0
                Y_TAIL  = 4*G
                Y_PAIR  = 10*G
                Y_LOAD  = Y_PAIR + 6*G
                Y_VSS   = Y_PAIR + 14*G

                self._place_inst(il, X_L, Y_PAIR, flip_h=False, flip_v=True)
                self._place_inst(ir, X_R, Y_PAIR, flip_h=True,  flip_v=True)
                fv_load = False  # NMOS/resistor loads
                Y_LOAD_ACTUAL = Y_LOAD
                Y_LOAD = Y_LOAD_ACTUAL

            placed_set.update([il, ir])
            occ_xy.update([(X_L, Y_PAIR), (X_R, Y_PAIR)])

            # ── Load devices ──────────────────────────────────────────────
            load_types = ['PMOS', 'Resistor'] if mtype == 'NMOS' else ['NMOS', 'Resistor']
            load_sinks = pwr_nets if mtype == 'NMOS' else gnd_nets

            lo = self._find_load(dp['drain_l'], load_types, load_sinks, placed_set)
            ro = self._find_load(dp['drain_r'], load_types, load_sinks, placed_set)

            if lo is not None:
                self._place_inst(lo, X_L, Y_LOAD_ACTUAL, flip_h=False, flip_v=fv_load)
                placed_set.add(lo); occ_xy.add((X_L, Y_LOAD_ACTUAL))
            if ro is not None:
                self._place_inst(ro, X_R, Y_LOAD_ACTUAL, flip_h=True,  flip_v=fv_load)
                placed_set.add(ro); occ_xy.add((X_R, Y_LOAD_ACTUAL))

            # ── Tail current source ───────────────────────────────────────
            sink_nets  = gnd_nets if mtype == 'NMOS' else pwr_nets
            Y_TAIL_POS = Y_TAIL
            ts = self._find_tail(dp['src'], sink_nets, placed_set)
            if ts is not None:
                inst_ts = self.instances[ts]
                nts     = inst_ts['nets']
                if inst_ts['type'] in ('ISource', 'VSource'):
                    # For NMOS: want nets[0] (top terminal) = tail node
                    if mtype == 'NMOS':
                        flip_ts = (nts[0] != dp['src']) and (nts[1] == dp['src'])
                    else:
                        # PMOS: tail ABOVE pair; top = VDD, bottom = tail node
                        flip_ts = nts[0] == dp['src']
                else:
                    flip_ts = (inst_ts['type'] == 'PMOS')
                self._place_inst(ts, X_C, Y_TAIL_POS, flip_h=False, flip_v=flip_ts)
                placed_set.add(ts); occ_xy.add((X_C, Y_TAIL_POS))

            # ── Current mirrors ───────────────────────────────────────────
            mirrors  = self._detect_mirrors()
            m_x_base = X_L - 10*G
            for m in mirrors:
                if m['ref'] in placed_set:
                    continue
                my = Y_PAIR
                fv_m = (m['type'] == 'PMOS')
                self._place_inst(m['ref'], m_x_base, my, flip_h=False, flip_v=fv_m)
                placed_set.add(m['ref']); occ_xy.add((m_x_base, my))
                for k, c_idx in enumerate(m['copies']):
                    if c_idx not in placed_set:
                        mx = m_x_base + (k+1)*6*G
                        self._place_inst(c_idx, mx, my, flip_h=False, flip_v=fv_m)
                        placed_set.add(c_idx); occ_xy.add((mx, my))

            # ── Rail geometry ─────────────────────────────────────────────
            X_RAIL_L = X_L - 8*G
            X_RAIL_R = X_R + 8*G

            pwr_net = sorted(pwr_nets)[0] if pwr_nets else 'VDD'
            gnd_net = sorted(gnd_nets)[0] if gnd_nets else 'VSS'
            self._add_wire(X_RAIL_L, Y_VDD, X_RAIL_R, Y_VDD, pwr_net)
            self._add_wire(X_RAIL_L, Y_VSS, X_RAIL_R, Y_VSS, gnd_net)

            # Supply ports at left ends of rails
            self._add_port(X_RAIL_L - G, Y_VDD, pwr_net, 'input')
            self._add_port(X_RAIL_L - G, Y_VSS, gnd_net, 'input')

            # ── Signal ports ──────────────────────────────────────────────
            gl_net  = dp['gate_l'];  gr_net  = dp['gate_r']
            port_y  = Y_PAIR
            # Input ports — left gate gets body pointing left (flip_h=False),
            # right gate gets body pointing right (flip_h=True) so the chevron
            # tip always points away from the diff-pair centre.
            self._add_port(X_L - 5*G, port_y, gl_net, 'input', flip_h=False)
            self._add_port(X_R + 5*G, port_y, gr_net, 'input', flip_h=True)

            # Output ports: placed at the drain Y of each side transistor
            # (NMOS: drain above centre = Y_PAIR-2G; PMOS: drain below = Y_PAIR+2G)
            # Output chevron points away from centre: left output flip_h=True,
            # right output flip_h=False.
            drain_y = Y_PAIR - 2*G if mtype == 'NMOS' else Y_PAIR + 2*G
            for onet, ox, pfh in [(dp['drain_l'], X_L - 4*G, True),
                                   (dp['drain_r'], X_R + 4*G, False)]:
                if nc.get(onet, 'internal') == 'output':
                    self._add_port(ox, drain_y, onet, 'output', flip_h=pfh)

        # ══════════════════════════════════════════════════════════
        # Remaining devices (centroid-based smart placement)
        # ══════════════════════════════════════════════════════════
        remaining = [i for i in range(len(self.instances)) if i not in placed_set]

        if not diff_pairs:
            # Stand-alone circuit: create rail frame sized to fit devices
            n       = max(len(remaining), 1)
            cols    = max(1, math.ceil(math.sqrt(n)))
            rows    = math.ceil(n / cols)
            Y_VDD   = 0
            Y_VSS   = (rows + 3) * 8*G
            X_RAIL_L = -(cols + 1) * 4*G
            X_RAIL_R =  (cols + 1) * 4*G
            pwr_net = sorted(pwr_nets)[0] if pwr_nets else None
            gnd_net = sorted(gnd_nets)[0] if gnd_nets else None
            if pwr_net:
                self._add_wire(X_RAIL_L, Y_VDD, X_RAIL_R, Y_VDD, pwr_net)
                self._add_port(X_RAIL_L - G, Y_VDD, pwr_net, 'input')
            if gnd_net:
                self._add_wire(X_RAIL_L, Y_VSS, X_RAIL_R, Y_VSS, gnd_net)
                self._add_port(X_RAIL_L - G, Y_VSS, gnd_net, 'input')

            # Place current mirrors symmetrically in standalone mode
            mirrors  = self._detect_mirrors()
            m_x_base = -int(len(mirrors)) * 5 * G // 2
            for m in mirrors:
                if m['ref'] in placed_set:
                    continue
                my = (Y_VDD + Y_VSS) // 2
                fv_m = (m['type'] == 'PMOS')
                # Ref (diode-connected) on the left
                while (m_x_base, my) in occ_xy:
                    m_x_base += 5 * G
                self._place_inst(m['ref'], m_x_base, my, flip_h=False, flip_v=fv_m)
                placed_set.add(m['ref']); occ_xy.add((m_x_base, my))
                remaining = [i for i in remaining if i != m['ref']]
                for k, c_idx in enumerate(m['copies']):
                    if c_idx not in placed_set:
                        cx_copy = m_x_base + (k + 1) * 5 * G
                        while (cx_copy, my) in occ_xy:
                            cx_copy += 5 * G
                        self._place_inst(c_idx, cx_copy, my, flip_h=False, flip_v=fv_m)
                        placed_set.add(c_idx); occ_xy.add((cx_copy, my))
                        remaining = [i for i in remaining if i != c_idx]
                m_x_base += (len(m['copies']) + 2) * 5 * G

        Y_CORE_TOP = Y_VDD + 4*G
        Y_CORE_BOT = Y_VSS - 4*G

        # Pass 1: centroid placement for each remaining device
        for idx in remaining:
            self._place_smart(idx, pwr_nets, gnd_nets, occ_xy,
                              Y_CORE_TOP, Y_CORE_BOT)

        # Pass 2: orientation refinement for remaining (non-topology) instances
        for idx in remaining:
            if 'x' in self.instances[idx]:
                self._opt_orientation(idx)

        # ── Auto-ports for singleton signal nets ──────────────────────────────
        # A net that appears on only one device terminal has no peer terminal to
        # wire to.  Create a schematic port so it can be routed and the terminal
        # is not left open.
        existing_port_nets = {p['name'] for p in self.ports}
        seen_single_nets = set()
        for net, positions in self._net_term_map().items():
            if net in pwr_all or net in existing_port_nets:
                continue
            if len(positions) == 1:
                wx, wy = positions[0]
                is_out  = (nc.get(net, 'internal') == 'output')
                direction = 'output' if is_out else 'input'
                # Place port on opposite side from the device terminal.
                # Input: port to the LEFT, chevron tip points right (flip_h=False)
                # Output: port to the RIGHT, chevron tip points left (flip_h=True)
                if is_out:
                    port_x, pfh = wx + 4*G, True
                else:
                    port_x, pfh = wx - 4*G, False
                self._add_port(port_x, wy, net, direction, flip_h=pfh)
                seen_single_nets.add(net)

        # Store rail geometry so _run_routing and callers can re-use it
        self._Y_VDD         = Y_VDD
        self._Y_VSS         = Y_VSS
        self._n_rail_wires  = len(self.wire_segs)  # count of wires added so far (rails only)

        # ══════════════════════════════════════════════════════════
        # Multi-pass routing + verification loop
        # ══════════════════════════════════════════════════════════
        MAX_ROUTE_PASSES = 5
        for pass_num in range(MAX_ROUTE_PASSES):
            # Always keep device-body blocking; _try_straight already has a
            # per-segment fallback that draws through a body only when every
            # detour direction is blocked, so pass-level relaxation is unneeded.
            occ = self._run_routing(nc, pwr_all, Y_VDD, Y_VSS,
                                    self._n_rail_wires, use_bbox=True)
            # Move any port that lands on a foreign-net wire body
            self._fix_port_positions(occ)
            self._verify()

            open_errs  = [e for e in self.errors if e.startswith('OPEN')]
            short_errs = [e for e in self.errors if 'SHORT' in e]

            if not open_errs and not short_errs:
                break   # clean result — done

            if pass_num >= MAX_ROUTE_PASSES - 1:
                break   # no more retries

            # ── Jitter devices that have unresolved OPEN terminals ──────────
            moved = set()
            for err in open_errs:
                m = re.match(r'OPEN:\s*(\S+)', err)
                if not m:
                    continue
                iname = m.group(1).rstrip("'")
                idx   = next((k for k, inst in enumerate(self.instances)
                              if inst.get('name', '').upper() == iname.upper()
                              and 'x' in inst), None)
                if idx is None or idx in moved:
                    continue
                inst  = self.instances[idx]
                dist  = (pass_num + 1) * G
                offsets = [(0, dist), (0, -dist), (dist, 0), (-dist, 0),
                           (dist, dist), (dist, -dist), (-dist, dist), (-dist, -dist)]
                best_cost = self._est_wire_cost(idx)
                best_pos  = (inst['x'], inst['y'])
                orig_x, orig_y = inst['x'], inst['y']
                for dx, dy in offsets:
                    nx = orig_x + dx
                    ny = max(Y_VDD + 2*G, min(Y_VSS - 2*G, orig_y + dy))
                    inst['x'] = nx;  inst['y'] = ny
                    c = self._est_wire_cost(idx)
                    if c < best_cost:
                        best_cost, best_pos = c, (nx, ny)
                inst['x'], inst['y'] = best_pos
                moved.add(idx)

        # Final authoritative verify
        self._verify()


class CircuitEditor:
    GRID_SIZE = 20

    # Valid identifier: starts with letter, followed by letters/digits/underscores
    IDENT_RE = re.compile(r'^[A-Za-z][A-Za-z0-9_]*$')

    COMPONENT_TYPES = [
        'NMOS', 'PMOS', 'Resistor', 'Capacitor', 'Inductor',
        'VSource', 'ISource', 'Diode', 'Port',
    ]

    PREFIX_MAP = {
        'NMOS': 'M', 'PMOS': 'M', 'Resistor': 'R',
        'Capacitor': 'C', 'Inductor': 'L',
        'VSource': 'V', 'ISource': 'I', 'Diode': 'D',
        'Port': 'PORT',
    }

    HAS_VALUE = {'Resistor', 'Capacitor', 'Inductor', 'VSource', 'ISource', 'Diode'}

    PORT_COLORS = {
        'input':       '#d0ffd0',
        'output':      '#ffd0d0',
        'inputOutput': '#d0d0ff',
    }
    PORT_LABEL_COLORS = {
        'input':       '#005500',
        'output':      '#880000',
        'inputOutput': '#000088',
    }

    ZOOM_LEVELS = [0.25, 0.33, 0.5, 0.67, 0.75, 1.0,
                   1.25, 1.5, 2.0, 2.5, 3.0]

    MAX_UNDO = 50

    def __init__(self, root, filepath=None,
                 lib_name=None, cell_name=None, view_name=None):
        self.root = root
        self._lib_name  = lib_name
        self._cell_name = cell_name
        self._view_name = view_name
        self.root.title("Circuit Schematic Editor")
        if not isinstance(root, tk.Tk):
            # Running inside a Toplevel – set a reasonable size
            root.geometry("1200x800")
        else:
            self.root.geometry("1200x800")

        self.components  = []
        self.wires       = []
        self.junctions   = []          # manually placed junction dots
        self.annotations = []          # schematic annotations (non-electrical)

        self.selected_component = None
        self.selected_wire      = None
        self.selected_junction  = None
        self.current_tool       = None
        self.selected_annotation = None

        self.drawing_wire = False
        self.wire_start   = None
        self.wire_preview = None

        self.ghost_items = []
        self.moving      = False

        # Drag-to-move state
        self._drag_comp         = None   # component under the pressed button
        self._drag_active       = False  # True once mouse has moved past threshold
        self._drag_comp_connect = False  # True when Shift held at press (add reconnect wires)
        self._press_cx          = 0      # canvas x at button-press
        self._press_cy          = 0      # canvas y at button-press

        # Multi-selection state
        self._multi_sel_comps   = []   # components in rubber-band selection
        self._multi_sel_wires   = []   # wires in rubber-band selection
        self._multi_sel_notes   = []   # text notes in rubber-band selection
        self._multi_sel_juncs   = []   # junctions in rubber-band selection
        self._sel_rect_start    = None # (cx, cy) canvas coords where drag began
        self._rzoom_start        = None  # (event.x, event.y) RMB press screen pos
        self._rzoom_item         = None  # canvas rect item for drag preview
        self._drc_items          = []    # canvas items drawn by schematic-check DRC
        self._sel_rect_item     = None # canvas item for the rubber-band rectangle
        self._multi_moving      = False
        self._multi_move_anchor = None  # world (x, y) where move was initiated
        self._multi_ghost_items = []    # canvas items drawn during multi-move preview
        self._sel_rect_end      = None  # canvas (cx, cy) of last drag end point
        self._sel_rect_additive = False # True → Ctrl drag: add to existing selection
        self._multi_drag_active = False # True once pixel threshold exceeded in drag
        self._multi_drag_anchor = None  # world (x, y) at button-press inside sel

        # Wire drag state
        self._drag_wire        = None   # Wire being dragged
        self._drag_wire_origin = None   # (x1,y1,x2,y2) at press time
        self._drag_wire_ghost  = []     # canvas items for wire-drag preview
        self._press_wx         = 0      # snapped world x at last button-press
        self._press_wy         = 0      # snapped world y at last button-press
        self._wire_moving      = False  # True when m-key wire move is in progress

        # Wire endpoint stretch state (drag on an endpoint rather than body)
        self._stretch_wire   = None  # Wire whose endpoint is being stretched
        self._stretch_endpt  = 0     # 1 = (x1,y1) end;  2 = (x2,y2) end
        self._stretch_active = False # True once mouse crossed pixel threshold
        self._stretch_ghost  = []    # canvas items for the stretch preview

        # Text note drag state
        self._drag_text_note = None  # TextNote being dragged by mouse
        self._pending_text_content = ''  # text to float+place (set by prompt_text_and_place)

        # Annotation drawing / drag state
        self._ann_pending_kind = 'rect'
        self._ann_pending_dashed = True  # default dashed
        self._ann_start = None           # first corner/endpoint for draw
        self._drag_annotation = None
        self._drag_ann_handle = None     # move | p1 | p2 | c1..c4
        self._drag_ann_origin = None     # (x1, y1, x2, y2) snapshot at drag start
        self._drag_ann_saved = False

        # Wire label drag state
        self._drag_wire_label = None  # Wire whose label is being repositioned

        # Floating wire copy state (c key on a wire)
        self._copy_wire_in_progress = False
        self._copy_wire_pending     = None  # cloned Wire not yet in self.wires
        self._copy_wire_offsets     = (0, 0, 0, 0)  # (dx1,dy1,dx2,dy2) from cursor

        self.zoom_index = 5
        self.zoom       = self.ZOOM_LEVELS[self.zoom_index]

        self._undo_stack = []
        self._redo_stack = []
        self._current_file = None   # path of the last saved/loaded file
        self._modified = False

        # When launched from libman, pre-set the save path immediately so
        # Ctrl+S works even before the deferred _load_file_direct fires.
        if filepath:
            import os as _os
            self._current_file = _os.path.abspath(filepath)

        # Last snapped world position of the cursor (updated in on_motion)
        self._cursor_x = 0
        self._cursor_y = 0

        # Text notes
        self.text_notes          = []
        self.selected_text_note  = None

        # Net hover highlight
        self._net_hover_wire      = None  # wire currently under the cursor
        self._net_hover_port      = None  # port comp currently under the cursor
        self._net_hover_items     = []    # canvas item IDs for the glow overlay
        self._net_highlight_enabled = True  # toggled by toolbar button

        # Wire label queue (l key)
        self._label_queue        = []   # list of net-name strings to apply in order
        self._label_dlg          = None # Toplevel dialog, or None
        self._label_dlg_refresh  = None # callable to refresh dialog listbox

        # Set to the component being floated after a duplicate (c key)
        self._copy_in_progress = False

        # True while _multi_moving holds unplaced *copies* (duplicate / paste).
        # Esc removes those items from the schematic rather than just deselecting.
        self._multi_move_is_copy = False

        # Pending settings used when placing a port via the 'p' dialog
        self._pending_port_name      = ''
        self._pending_port_direction = 'input'
        self._pending_port_type      = 'analog'
        self._pending_port_purpose   = 'voltage'

        # Port placement queue (p key)
        self._port_queue         = []   # list of port names for batch placement
        self._port_dlg           = None # modeless Toplevel, or None
        self._port_dlg_refresh   = None # callable to refresh dialog listbox

        # Pending orientation used while placing any component (r/h/v keys)
        self._pending_rotation = 0
        self._pending_flip_h   = False
        self._pending_flip_v   = False

        # Pending state for Add Instance (library cell placement)
        self._pending_lib_name  = None  # library name being placed
        self._pending_cell_name = None  # cell name being placed
        self._pending_view_name = None  # view name being placed
        self._pending_sym_data  = None  # loaded symbol.json dict
        self._pending_lib_props = {}    # prop_name → {'value': str, 'visible': bool}
        self._add_inst_dlg      = None  # reference to open Add Instance dialog

        # True while the mouse is hovering over the schematic canvas;
        # used to gate single-key shortcuts so they don't fire in text entries.
        self._canvas_hover = False
        self._scroll_accum  = 0   # accumulated MouseWheel delta for trackpad zoom

        # Constraint groups: ordered dict of group_name → list of constraint strings
        self.constraint_groups = {}

        # UI refs for constraints panel (set in setup_ui)
        self._cg_name_var  = None   # StringVar for the group-name entry
        self._cg_tree      = None   # ttk.Treeview replacing the old Listbox
        self._cg_tab_nb    = 'Property'  # active constraint tab name
        self._cg_tab_vars  = {}     # {tab_name: {field: StringVar/...}}
        self._cg_prop_combo = None  # ttk.Combobox for property name selection
        self._cg_group_type_var = tk.StringVar(value='Devices')
        self._cg_highlighted_names: set = set()  # instance names in selected CG group
        self._cg_highlighted_nets:  set = set()  # net names in selected Nets CG group

        self.setup_ui()
        self.setup_bindings()
        self.root.protocol('WM_DELETE_WINDOW', self._on_window_close)
        self.select_tool('Select')
        self._update_title()

        if filepath:
            self.root.after(100, lambda p=filepath: self._load_file_direct(p))

    # ──────────────────────────────────────── Title ───────────────────────────

    def _update_title(self):
        """Refresh the window title from cell-view context and current file path."""
        if self._lib_name and self._cell_name and self._view_name:
            self.root.title(
                f"{self._lib_name} / {self._cell_name} / {self._view_name}"
                "  –  Circuit Schematic Editor")
        elif self._current_file:
            self.root.title(f"Circuit Schematic Editor – {self._current_file}")
        else:
            self.root.title("Circuit Schematic Editor")

    def _is_recursive_master_target(self, lib_name, cell_name):
        """True when target master equals the currently edited library/cell."""
        if not self._lib_name or not self._cell_name:
            return False
        return (str(lib_name).strip() == str(self._lib_name).strip() and
                str(cell_name).strip() == str(self._cell_name).strip())

    # ──────────────────────────────────────── Direct file load ───────────────

    def _load_file_direct(self, path):
        """Load a schematic from *path* without opening a file dialog.
        If the file does not yet exist (new cell view), set the save path
        and display a friendly status message without raising any errors."""
        import os
        path = os.path.abspath(path)
        if not os.path.exists(path) or os.path.getsize(path) == 0:
            # Brand-new schematic (missing or empty stub) — will be created on first save
            self._current_file = path
            self._modified = False
            self._update_title()
            self.status_var.set("New schematic — Ctrl+S to save")
            return
        try:
            with open(path) as f:
                data = json.load(f)
        except Exception as exc:
            messagebox.showerror('Load Error', str(exc))
            return
        self._undo_stack.clear()
        self._redo_stack.clear()
        self.selected_component  = None
        self.selected_wire       = None
        self.selected_junction   = None
        self.selected_text_note  = None
        self.selected_annotation = None
        self._schematic_from_dict(data)
        self._current_file = path
        self._modified = False
        self._update_title()
        self.full_redraw()
        self.clear_properties()
        self.status_var.set(f"Loaded: {path}")
        self.root.after(50, self.zoom_fit)

    # ═══════════════════════════════════════════════════════════════ UNDO ════

    def _snapshot(self):
        comp_copies = [c.clone() for c in self.components]
        wire_copies = [w.clone() for w in self.wires]
        junc_copies = [j.clone() for j in self.junctions]
        note_copies = [n.clone() for n in self.text_notes]
        ann_copies  = [a.clone() for a in self.annotations]
        cg_copy     = copy.deepcopy(self.constraint_groups)
        self._undo_stack.append((comp_copies, wire_copies, junc_copies,
                                 note_copies, ann_copies, cg_copy))
        if len(self._undo_stack) > self.MAX_UNDO:
            self._undo_stack.pop(0)
        self._redo_stack.clear()   # any new action kills the redo history
        self._modified = True

    def _on_window_close(self):
        """Prompt to save unsaved schematic changes before closing."""
        if self._modified:
            resp = messagebox.askyesnocancel(
                'Unsaved Changes',
                'Save schematic changes before closing?',
                parent=self.root)
            if resp is None:
                return
            if resp:
                self.save_schematic()
                if self._modified:
                    return
        self.root.destroy()

    def undo(self, event=None):
        if not self._undo_stack:
            return
        # Save current state onto redo stack before restoring
        rc  = [c.clone() for c in self.components]
        rw  = [w.clone() for w in self.wires]
        rj  = [j.clone() for j in self.junctions]
        rn  = [n.clone() for n in self.text_notes]
        ra  = [a.clone() for a in self.annotations]
        rcg = copy.deepcopy(self.constraint_groups)
        self._redo_stack.append((rc, rw, rj, rn, ra, rcg))
        comp_copies, wire_copies, junc_copies, *rest = self._undo_stack.pop()
        note_copies = rest[0] if rest else []
        ann_copies  = []
        cg_copy     = None
        if len(rest) >= 3:
            ann_copies = rest[1]
            cg_copy = rest[2]
        elif len(rest) == 2:
            if isinstance(rest[1], list):
                ann_copies = rest[1]
            else:
                cg_copy = rest[1]
        self.selected_component  = None
        self.selected_wire       = None
        self.selected_junction   = None
        self.selected_text_note  = None
        self.selected_annotation = None
        self.components = [c.clone() for c in comp_copies]
        self.wires      = [w.clone() for w in wire_copies]
        self.junctions  = [j.clone() for j in junc_copies]
        self.text_notes = [n.clone() for n in note_copies]
        self.annotations = [a.clone() for a in ann_copies]
        if cg_copy is not None:
            self.constraint_groups = copy.deepcopy(cg_copy)
            # Keep only highlighted names that still exist in the restored groups
            all_insts = {i for gd in self.constraint_groups.values()
                         for i in gd.get('instances', [])}
            self._cg_highlighted_names &= all_insts
            self._cg_highlighted_nets  &= all_insts
            self._cg_refresh()
        self.full_redraw()
        self.clear_properties()
        self.status_var.set("Undo.")

    def redo(self, event=None):
        if not self._redo_stack:
            return
        # Push current state onto undo stack before restoring
        cc  = [c.clone() for c in self.components]
        cw  = [w.clone() for w in self.wires]
        cj  = [j.clone() for j in self.junctions]
        cn  = [n.clone() for n in self.text_notes]
        ca  = [a.clone() for a in self.annotations]
        ccg = copy.deepcopy(self.constraint_groups)
        self._undo_stack.append((cc, cw, cj, cn, ca, ccg))
        comp_copies, wire_copies, junc_copies, *rest = self._redo_stack.pop()
        note_copies = rest[0] if rest else []
        ann_copies  = []
        cg_copy     = None
        if len(rest) >= 3:
            ann_copies = rest[1]
            cg_copy = rest[2]
        elif len(rest) == 2:
            if isinstance(rest[1], list):
                ann_copies = rest[1]
            else:
                cg_copy = rest[1]
        self.selected_component  = None
        self.selected_wire       = None
        self.selected_junction   = None
        self.selected_text_note  = None
        self.selected_annotation = None
        self.components = [c.clone() for c in comp_copies]
        self.wires      = [w.clone() for w in wire_copies]
        self.junctions  = [j.clone() for j in junc_copies]
        self.text_notes = [n.clone() for n in note_copies]
        self.annotations = [a.clone() for a in ann_copies]
        if cg_copy is not None:
            self.constraint_groups = copy.deepcopy(cg_copy)
            all_insts = {i for gd in self.constraint_groups.values()
                         for i in gd.get('instances', [])}
            self._cg_highlighted_names &= all_insts
            self._cg_highlighted_nets  &= all_insts
            self._cg_refresh()
        self.full_redraw()
        self.clear_properties()
        self.status_var.set("Redo.")

    # ═══════════════════════════════════════════════════════════════════ UI ══

    def setup_ui(self):
        main_frame = tk.Frame(self.root)
        main_frame.pack(fill=tk.BOTH, expand=True)

        # ── Top toolbar (zoom / file / netlist) ───────────────────────────
        toolbar = tk.Frame(main_frame, bg='#f0f0f0', relief=tk.RAISED, bd=1)
        toolbar.pack(side=tk.TOP, fill=tk.X)

        tk.Label(toolbar, text="Zoom:", bg='#f0f0f0', fg='black').pack(
            side=tk.LEFT, padx=2)
        tk.Button(toolbar, text="−", width=2, fg='black', bg='#e0e0e0',
                  command=self.zoom_out).pack(side=tk.LEFT, padx=1)
        self.zoom_label = tk.Label(toolbar, text="100%",
                                   bg='#f0f0f0', fg='black', width=5)
        self.zoom_label.pack(side=tk.LEFT)
        tk.Button(toolbar, text="+", width=2, fg='black', bg='#e0e0e0',
                  command=self.zoom_in).pack(side=tk.LEFT, padx=1)
        tk.Button(toolbar, text="Fit", width=3, fg='black', bg='#e0e0e0',
                  command=self.zoom_fit).pack(side=tk.LEFT, padx=2)

        tk.Frame(toolbar, width=2, bg='gray').pack(
            side=tk.LEFT, padx=5, fill=tk.Y)

        tk.Button(toolbar, text="Save",
                  bg='#BBDEFB', fg='#0D47A1', font=('Arial', 10, 'bold'),
                  command=self.save_schematic).pack(side=tk.LEFT, padx=2)
        tk.Button(toolbar, text="Create View",
                  bg='#E8F5E9', fg='#1B5E20', font=('Arial', 10, 'bold'),
                  command=self.create_view).pack(side=tk.LEFT, padx=2)
        tk.Button(toolbar, text="Open",
                  bg='#FFE0B2', fg='#BF360C',
                  command=self.load_schematic).pack(side=tk.LEFT, padx=2)
        tk.Button(toolbar, text="Import Netlist",
                  bg='#FFF9C4', fg='#F57F17',
                  command=self.import_netlist_dialog).pack(side=tk.LEFT, padx=2)

        tk.Frame(toolbar, width=2, bg='gray').pack(
            side=tk.LEFT, padx=5, fill=tk.Y)

        tk.Button(toolbar, text="Generate Netlist",
                  bg='#C8E6C9', fg='#1B5E20', font=('Arial', 10, 'bold'),
                  command=self.generate_netlist).pack(side=tk.LEFT, padx=5)

        tk.Frame(toolbar, width=2, bg='gray').pack(
            side=tk.LEFT, padx=5, fill=tk.Y)

        tk.Button(toolbar, text="Export Graphic",
                  bg='#F3E5F5', fg='#4A148C',
              command=self.export_graphic).pack(side=tk.LEFT, padx=2)

        self.status_var = tk.StringVar(value="Select a tool to begin")
        tk.Label(toolbar, textvariable=self.status_var,
                 bg='#f0f0f0', fg='black', anchor=tk.W,
                 font=('Arial', 9)).pack(side=tk.RIGHT, padx=10)

        # ── Second top row: tool buttons ────────────────────────────────
        tool_row = tk.Frame(main_frame, bg='#e8e8e8', relief=tk.RAISED, bd=1)
        tool_row.pack(side=tk.TOP, fill=tk.X)

        tool_cmds = {
            'Wire':     lambda: self.select_tool('Wire'),
            'Select':   lambda: self.select_tool('Select'),
            'Junction': lambda: self.select_tool('Junction'),
            'Text':     self.prompt_text_and_place,
            'Annotate': self.open_annotation_dialog,
            'Port':     self.prompt_port_and_place,
            'Add Inst': self.open_add_instance_dialog,
        }

        self.tool_buttons = {}
        for label, key in [("Wire", 'Wire'), ("Select", 'Select'),
                           ("Junction", 'Junction'), ("Text", 'Text'),
                           ("Annotate", 'Annotate'), ("Port", 'Port'),
                           ("Add Inst", 'Add Inst')]:
            btn = tk.Button(tool_row, text=label,
                            command=tool_cmds[key],
                            relief=tk.RAISED, bg='#d4d4d4', fg='black',
                            font=('Arial', 9))
            btn.pack(side=tk.LEFT, padx=2, pady=2)
            self.tool_buttons[key] = btn

        tk.Button(tool_row, text='Edit Color',
                  command=self.edit_color_for_objects,
                  relief=tk.RAISED, bg='#d4d4d4', fg='black',
                  font=('Arial', 9)).pack(side=tk.LEFT, padx=(8, 2), pady=2)

        tk.Frame(tool_row, width=2, bg='gray').pack(
            side=tk.LEFT, padx=6, fill=tk.Y)

        self._net_hl_btn_var = tk.StringVar(value='Net Highlight: ON')
        self._net_hl_btn = tk.Button(
            tool_row, textvariable=self._net_hl_btn_var,
            bg='#E1BEE7', fg='#6A1B9A', font=('Arial', 9),
            command=self._toggle_net_highlight)
        self._net_hl_btn.pack(side=tk.LEFT, padx=2, pady=2)

        tk.Button(tool_row, text="Help",
                  bg='#FFF9C4', fg='#5D4037', font=('Arial', 9),
                  command=self.show_help_dialog).pack(
                      side=tk.LEFT, padx=(6, 2), pady=2)

        # ── Body: left panel | canvas | right panel ───────────────────────
        content = tk.Frame(main_frame)
        content.pack(fill=tk.BOTH, expand=True)

        paned = tk.PanedWindow(content, orient=tk.HORIZONTAL,
                               sashrelief=tk.RAISED, sashwidth=5,
                               bg='#cccccc')
        paned.pack(fill=tk.BOTH, expand=True)

        # ── Left panel: objects tree (top) + properties (bottom) ─────────
        left_panel = tk.Frame(paned, bg='#e8e8e8', relief=tk.RIDGE, bd=1)

        self._obj_tree_updating = False
        self._obj_tree_item_map = {}
        self._obj_tree_reverse_map = {}

        self._obj_vpaned = tk.PanedWindow(left_panel, orient=tk.VERTICAL,
                          sashrelief=tk.RAISED, sashwidth=5,
                          bg='#cccccc')
        self._obj_vpaned.pack(fill=tk.BOTH, expand=True, padx=5, pady=5)

        # Top: Objects tree
        obj_frame = tk.LabelFrame(self._obj_vpaned, text="Objects", padx=4, pady=4)
        obj_tv_frame = tk.Frame(obj_frame)
        obj_tv_frame.pack(fill=tk.BOTH, expand=True)
        obj_vsb = tk.Scrollbar(obj_tv_frame, orient=tk.VERTICAL)
        obj_vsb.pack(side=tk.RIGHT, fill=tk.Y)
        obj_hsb = tk.Scrollbar(obj_tv_frame, orient=tk.HORIZONTAL)
        obj_hsb.pack(side=tk.BOTTOM, fill=tk.X)
        self._obj_tree = ttk.Treeview(
            obj_tv_frame, columns=(), show='tree', selectmode='browse',
            yscrollcommand=obj_vsb.set, xscrollcommand=obj_hsb.set)
        self._obj_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        obj_vsb.config(command=self._obj_tree.yview)
        obj_hsb.config(command=self._obj_tree.xview)
        self._obj_tree.bind('<<TreeviewSelect>>', self._obj_tree_select)
        self._obj_tree.bind('<Button-2>', self._obj_tree_right_click)  # macOS
        self._obj_tree.bind('<Button-3>', self._obj_tree_right_click)  # Windows/Linux
        self._obj_tree.tag_configure('cat', font=('Arial', 9, 'bold'))
        self._obj_tree.tag_configure('item', font=('Arial', 9))

        # Bottom: Properties panel
        props_frame = tk.LabelFrame(self._obj_vpaned, text="Properties",
                                    padx=5, pady=5)

        props_outer = tk.Frame(props_frame)
        props_outer.pack(fill=tk.BOTH, expand=True)
        props_vsb = tk.Scrollbar(props_outer, orient=tk.VERTICAL)
        props_vsb.pack(side=tk.RIGHT, fill=tk.Y)
        self._props_canvas = tk.Canvas(
            props_outer, highlightthickness=0,
            yscrollcommand=props_vsb.set)
        self._props_canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        props_vsb.config(command=self._props_canvas.yview)

        self.props_content = tk.Frame(self._props_canvas)
        self._props_canvas_window = self._props_canvas.create_window(
            (0, 0), window=self.props_content, anchor=tk.NW)

        def _props_on_content_configure(_event=None):
            try:
                self._props_canvas.configure(
                    scrollregion=self._props_canvas.bbox('all'))
            except tk.TclError:
                pass

        def _props_on_canvas_configure(event=None):
            try:
                if event is not None:
                    self._props_canvas.itemconfigure(
                        self._props_canvas_window, width=event.width)
                self._props_canvas.configure(
                    scrollregion=self._props_canvas.bbox('all'))
            except tk.TclError:
                pass

        def _props_on_mousewheel(event):
            self._props_canvas.yview_scroll(int(-1 * (event.delta / 120)), 'units')
            return 'break'

        self.props_content.bind('<Configure>', _props_on_content_configure)
        self._props_canvas.bind('<Configure>', _props_on_canvas_configure)
        self._props_canvas.bind('<MouseWheel>', _props_on_mousewheel)
        self.props_content.bind('<MouseWheel>', _props_on_mousewheel)
        self._props_canvas.bind('<Button-4>', lambda e: self._props_canvas.yview_scroll(-1, 'units'))
        self._props_canvas.bind('<Button-5>', lambda e: self._props_canvas.yview_scroll(1, 'units'))

        tk.Label(self.props_content,
                 text="Select a component\nto edit properties",
                 fg='gray').pack(pady=20)

        self._obj_vpaned.add(obj_frame, minsize=120, stretch='always')
        self._obj_vpaned.add(props_frame, minsize=120, stretch='always')

        paned.add(left_panel, minsize=120, width=200, stretch='never')

        # ── Canvas ────────────────────────────────────────────────────────
        canvas_frame = tk.Frame(paned)

        h_scroll = tk.Scrollbar(canvas_frame, orient=tk.HORIZONTAL)
        h_scroll.pack(side=tk.BOTTOM, fill=tk.X)
        v_scroll = tk.Scrollbar(canvas_frame, orient=tk.VERTICAL)
        v_scroll.pack(side=tk.RIGHT, fill=tk.Y)

        self.canvas = tk.Canvas(
            canvas_frame, bg='white', cursor='crosshair',
            xscrollcommand=h_scroll.set, yscrollcommand=v_scroll.set,
            scrollregion=(-1000, -1000, 3000, 3000))
        self.canvas.pack(fill=tk.BOTH, expand=True)
        h_scroll.config(command=self.canvas.xview)
        v_scroll.config(command=self.canvas.yview)

        paned.add(canvas_frame, minsize=200, stretch='always')

        # ── Right panel: Constraints ───────────────────────────────────────
        right_panel = tk.Frame(paned, bg='#e8e8e8', relief=tk.RIDGE, bd=1)

        cg_frame = tk.LabelFrame(right_panel, text='Constraints',
                                  padx=5, pady=5)
        cg_frame.pack(fill=tk.BOTH, expand=True, padx=5, pady=(0, 4))

        # Vertical paned window: top 60% → tree, bottom 40% → constraint editor
        self._cg_vpaned = tk.PanedWindow(cg_frame, orient=tk.VERTICAL,
                                         sashrelief=tk.RAISED, sashwidth=5,
                                         bg='#cccccc')
        self._cg_vpaned.pack(fill=tk.BOTH, expand=True)

        # ── Top pane: group management ────────────────────────────────────
        top_pane = tk.Frame(self._cg_vpaned)

        # ── Group type selector ───────────────────────────────────────────
        type_row = tk.Frame(top_pane)
        type_row.pack(fill=tk.X, pady=(0, 3))
        tk.Label(type_row, text='Type:', font=('Arial', 9)).pack(side=tk.LEFT)
        _type_om = tk.OptionMenu(type_row, self._cg_group_type_var,
                                 'Devices', 'Ports', 'Nets')
        _type_om.config(font=('Arial', 8), width=7, pady=1)
        _type_om['menu'].config(font=('Arial', 8))
        _type_om.pack(side=tk.LEFT, padx=(4, 0))
        self._cg_type_om = _type_om

        tk.Label(top_pane, text='Group name:',
                 font=('Arial', 9)).pack(anchor=tk.W)
        name_row = tk.Frame(top_pane)
        name_row.pack(fill=tk.X, pady=(2, 4))
        self._cg_name_var = tk.StringVar()
        name_entry = tk.Entry(name_row, textvariable=self._cg_name_var,
                              font=('Arial', 9))
        name_entry.pack(side=tk.LEFT, fill=tk.X, expand=True)
        name_entry.bind('<Return>', lambda e: self._cg_add())
        tk.Button(name_row, text='Add', width=4,
                  bg='#C8E6C9', fg='#1B5E20', font=('Arial', 9),
                  command=self._cg_add).pack(side=tk.LEFT, padx=(3, 0))

        # ── Groups treeview ───────────────────────────────────────────────
        tk.Label(top_pane, text='Groups:', font=('Arial', 9)).pack(anchor=tk.W)
        tv_frame = tk.Frame(top_pane)
        tv_frame.pack(fill=tk.BOTH, expand=True, pady=(2, 4))
        tv_vsb = tk.Scrollbar(tv_frame, orient=tk.VERTICAL)
        tv_vsb.pack(side=tk.RIGHT, fill=tk.Y)
        tv_hsb = tk.Scrollbar(tv_frame, orient=tk.HORIZONTAL)
        tv_hsb.pack(side=tk.BOTTOM, fill=tk.X)
        self._cg_tree = ttk.Treeview(
            tv_frame, columns=(), show='tree',
            selectmode='browse',
            yscrollcommand=tv_vsb.set, xscrollcommand=tv_hsb.set)
        self._cg_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        tv_vsb.config(command=self._cg_tree.yview)
        tv_hsb.config(command=self._cg_tree.xview)
        self._cg_tree.bind('<<TreeviewSelect>>', lambda e: self._cg_on_group_select())
        self._cg_tree.bind('<Button-2>', self._cg_tree_right_click)  # macOS
        self._cg_tree.bind('<Button-3>', self._cg_tree_right_click)  # Windows/Linux
        # tag styling
        self._cg_tree.tag_configure('group',  font=('Arial', 9, 'bold'))
        self._cg_tree.tag_configure('subhdr', font=('Arial', 9, 'italic'),
                                    foreground='#555555')
        self._cg_tree.tag_configure('leaf',   font=('Arial', 9))

        # ── Instance buttons ──────────────────────────────────────────────
        tk.Button(top_pane, text='Add Selected to Group',
                  bg='#C8E6C9', fg='#1B5E20', font=('Arial', 9),
                  command=self._cg_add_instances).pack(fill=tk.X, pady=(0, 2))

        self._cg_vpaned.add(top_pane, stretch='always', minsize=80)

        # ── Bottom pane: constraint editor ────────────────────────────────
        bot_pane = tk.Frame(self._cg_vpaned)

        tk.Label(bot_pane, text='Add constraint:',
                 font=('Arial', 9)).pack(anchor=tk.W, pady=(4, 1))

        # Custom two-row tab bar (ttk.Notebook doesn't support multi-row)
        nb_outer = tk.Frame(bot_pane, relief=tk.FLAT)
        nb_outer.pack(fill=tk.BOTH, expand=True)

        tab_bar = tk.Frame(nb_outer, bg='#d0d0d0')
        tab_bar.pack(fill=tk.X)
        tab_row1 = tk.Frame(tab_bar, bg='#d0d0d0')
        tab_row1.pack(fill=tk.X)
        tab_row2 = tk.Frame(tab_bar, bg='#d0d0d0')
        tab_row2.pack(fill=tk.X)

        content_outer = tk.Frame(nb_outer, relief=tk.SUNKEN, bd=1)
        content_outer.pack(fill=tk.BOTH, expand=True)

        _CG_TAB_NAMES = ['Property', 'Electrical', 'Topology', 'Matching', 'Layout']
        _tab_frames   = {}
        for tn in _CG_TAB_NAMES:
            f = tk.Frame(content_outer, padx=4, pady=4)
            f.place(relx=0, rely=0, relwidth=1, relheight=1)
            _tab_frames[tn] = f

        _tab_btns = {}
        _ACT_BG   = '#ddeeff'
        _INACT_BG = '#e8e8e8'
        _DIS_BG   = '#cccccc'

        def _switch_tab(name):
            _tab_frames[name].lift()
            self._cg_tab_nb = name   # track active tab name
            for n, b in _tab_btns.items():
                if b['state'] == 'disabled':
                    continue
                on = (n == name)
                b.config(relief=tk.SUNKEN if on else tk.RAISED,
                         bg=_ACT_BG if on else _INACT_BG)

        for tn in ['Property', 'Electrical', 'Topology']:
            b = tk.Button(tab_row1, text=tn, font=('Arial', 8),
                          relief=tk.RAISED, bg=_INACT_BG, bd=1,
                          command=lambda n=tn: _switch_tab(n))
            b.pack(side=tk.LEFT, fill=tk.X, expand=True)
            _tab_btns[tn] = b

        for tn in ['Matching', 'Layout']:
            b = tk.Button(tab_row2, text=tn, font=('Arial', 8),
                          relief=tk.RAISED, bg=_INACT_BG, bd=1,
                          command=lambda n=tn: _switch_tab(n))
            b.pack(side=tk.LEFT, fill=tk.X, expand=True)
            _tab_btns[tn] = b

        def _sv(val=''):  return tk.StringVar(value=val)
        def _row(parent):
            f = tk.Frame(parent, padx=4, pady=4)
            f.pack(fill=tk.X)
            return f
        def _lbl(parent, text):
            tk.Label(parent, text=text, font=('Arial', 8)).pack(side=tk.LEFT)
        def _entry(parent, var, w=7):
            tk.Entry(parent, textvariable=var, font=('Arial', 8),
                     width=w).pack(side=tk.LEFT, padx=(1, 3))
        def _opt(parent, var, choices, w=10):
            om = tk.OptionMenu(parent, var, *choices)
            om.config(font=('Arial', 8), width=w, pady=1)
            om['menu'].config(font=('Arial', 8))
            om.pack(side=tk.LEFT, padx=(1, 3))
        def _add_btn(parent, ctype):
            tk.Button(parent, text='Add', font=('Arial', 8), width=3,
                      bg='#C8E6C9', fg='#1B5E20', pady=1,
                      command=lambda t=ctype: self._cg_add_constraint(t)
                      ).pack(side=tk.LEFT)

        # ── Property tab ─────────────────────────────────────────────────
        prop_frame = _tab_frames['Property']
        pv = {'param': _sv(), 'mode': _sv('Exact'),
              'value': _sv(), 'vmin': _sv(), 'vmax': _sv()}

        # Row 1 – param selector (combobox updated from group instances)
        r1p = tk.Frame(prop_frame)
        r1p.pack(fill=tk.X, padx=4, pady=(4, 1))
        tk.Label(r1p, text='Param', font=('Arial', 8)).pack(side=tk.LEFT)
        prop_combo = ttk.Combobox(r1p, textvariable=pv['param'],
                                  font=('Arial', 8), width=14, state='normal')
        prop_combo.pack(side=tk.LEFT, padx=(3, 0))
        self._cg_prop_combo = prop_combo

        # Row 2 – mode selector + dynamic value fields
        r2p = tk.Frame(prop_frame)
        r2p.pack(fill=tk.X, padx=4, pady=(0, 1))
        tk.Label(r2p, text='Mode', font=('Arial', 8)).pack(side=tk.LEFT)
        mode_om = tk.OptionMenu(r2p, pv['mode'], 'Exact', 'Range', 'Min', 'Max')
        mode_om.config(font=('Arial', 8), width=4, pady=1)
        mode_om['menu'].config(font=('Arial', 8))
        mode_om.pack(side=tk.LEFT, padx=(2, 6))

        # Sub-frames for each mode – packed/unpacked on mode change
        exact_frm = tk.Frame(r2p)
        tk.Label(exact_frm, text='Val', font=('Arial', 8)).pack(side=tk.LEFT)
        tk.Entry(exact_frm, textvariable=pv['value'],
                 font=('Arial', 8), width=7).pack(side=tk.LEFT, padx=(2, 0))

        range_frm = tk.Frame(r2p)
        tk.Label(range_frm, text='Min', font=('Arial', 8)).pack(side=tk.LEFT)
        tk.Entry(range_frm, textvariable=pv['vmin'],
                 font=('Arial', 8), width=5).pack(side=tk.LEFT, padx=(2, 4))
        tk.Label(range_frm, text='Max', font=('Arial', 8)).pack(side=tk.LEFT)
        tk.Entry(range_frm, textvariable=pv['vmax'],
                 font=('Arial', 8), width=5).pack(side=tk.LEFT, padx=(2, 0))

        min_frm = tk.Frame(r2p)
        tk.Label(min_frm, text='Min', font=('Arial', 8)).pack(side=tk.LEFT)
        tk.Entry(min_frm, textvariable=pv['vmin'],
                 font=('Arial', 8), width=7).pack(side=tk.LEFT, padx=(2, 0))

        max_frm = tk.Frame(r2p)
        tk.Label(max_frm, text='Max', font=('Arial', 8)).pack(side=tk.LEFT)
        tk.Entry(max_frm, textvariable=pv['vmax'],
                 font=('Arial', 8), width=7).pack(side=tk.LEFT, padx=(2, 0))

        _prop_val_frms = {'Exact': exact_frm, 'Range': range_frm,
                          'Min': min_frm,   'Max': max_frm}

        def _prop_mode_trace(*_):
            for f in _prop_val_frms.values():
                f.pack_forget()
            _prop_val_frms.get(pv['mode'].get(), exact_frm).pack(side=tk.LEFT)

        pv['mode'].trace_add('write', _prop_mode_trace)
        _prop_mode_trace()   # set initial visibility

        # Row 3 – Add button
        r3p = tk.Frame(prop_frame)
        r3p.pack(anchor=tk.W, padx=4, pady=(0, 4))
        _add_btn(r3p, 'Property')
        self._cg_tab_vars['Property'] = pv

        # ── Electrical tab ───────────────────────────────────────────────
        elec_frame = _tab_frames['Electrical']
        _ELEC_KINDS = ['Voltage', 'Current', 'Resistance', 'gmoverid', 'vdsat_marg']
        _ELEC_UNITS = {'Voltage': 'V', 'Current': 'A', 'Resistance': '\u03a9',
                       'gmoverid': '', 'vdsat_marg': 'V'}
        ev = {'kind': _sv('Voltage'), 'mode': _sv('Exact'),
              'value': _sv(), 'vmin': _sv(), 'vmax': _sv(),
              'unit': _sv('V')}

        # Row 1 – kind selector
        r1e = tk.Frame(elec_frame)
        r1e.pack(fill=tk.X, padx=4, pady=(4, 0))
        tk.Label(r1e, text='Kind', font=('Arial', 8)).pack(side=tk.LEFT)
        kind_om = tk.OptionMenu(r1e, ev['kind'], *_ELEC_KINDS)
        kind_om.config(font=('Arial', 8), width=10, pady=1)
        kind_om['menu'].config(font=('Arial', 8))
        kind_om.pack(side=tk.LEFT, padx=(3, 0))
        self._cg_elec_kind_om = kind_om   # stored for dynamic kind-list swapping

        # Note
        tk.Label(elec_frame,
                 text='MOS: Voltage=|Vds|,  Current=|Ids|,  Resistance=|Rds|',
                 font=('Arial', 7, 'italic'), fg='#555555'
                 ).pack(anchor=tk.W, padx=6, pady=(1, 0))

        # Row 2 – mode + dynamic value fields + unit
        r2e = tk.Frame(elec_frame)
        r2e.pack(fill=tk.X, padx=4, pady=(2, 1))
        tk.Label(r2e, text='Mode', font=('Arial', 8)).pack(side=tk.LEFT)
        emode_om = tk.OptionMenu(r2e, ev['mode'], 'Exact', 'Range', 'Min', 'Max')
        emode_om.config(font=('Arial', 8), width=4, pady=1)
        emode_om['menu'].config(font=('Arial', 8))
        emode_om.pack(side=tk.LEFT, padx=(2, 4))

        eexact_frm = tk.Frame(r2e)
        tk.Label(eexact_frm, text='Val', font=('Arial', 8)).pack(side=tk.LEFT)
        tk.Entry(eexact_frm, textvariable=ev['value'],
                 font=('Arial', 8), width=6).pack(side=tk.LEFT, padx=(2, 0))

        erange_frm = tk.Frame(r2e)
        tk.Label(erange_frm, text='Min', font=('Arial', 8)).pack(side=tk.LEFT)
        tk.Entry(erange_frm, textvariable=ev['vmin'],
                 font=('Arial', 8), width=5).pack(side=tk.LEFT, padx=(2, 3))
        tk.Label(erange_frm, text='Max', font=('Arial', 8)).pack(side=tk.LEFT)
        tk.Entry(erange_frm, textvariable=ev['vmax'],
                 font=('Arial', 8), width=5).pack(side=tk.LEFT, padx=(2, 0))

        emin_frm = tk.Frame(r2e)
        tk.Label(emin_frm, text='Min', font=('Arial', 8)).pack(side=tk.LEFT)
        tk.Entry(emin_frm, textvariable=ev['vmin'],
                 font=('Arial', 8), width=6).pack(side=tk.LEFT, padx=(2, 0))

        emax_frm = tk.Frame(r2e)
        tk.Label(emax_frm, text='Max', font=('Arial', 8)).pack(side=tk.LEFT)
        tk.Entry(emax_frm, textvariable=ev['vmax'],
                 font=('Arial', 8), width=6).pack(side=tk.LEFT, padx=(2, 0))

        _elec_val_frms = {'Exact': eexact_frm, 'Range': erange_frm,
                          'Min': emin_frm,     'Max': emax_frm}

        elec_unit_lbl = tk.Label(r2e, textvariable=ev['unit'], font=('Arial', 8))

        def _elec_mode_trace(*_):
            for f in _elec_val_frms.values():
                f.pack_forget()
            elec_unit_lbl.pack_forget()
            _elec_val_frms.get(ev['mode'].get(), eexact_frm).pack(side=tk.LEFT)
            elec_unit_lbl.pack(side=tk.LEFT, padx=(4, 0))

        def _elec_kind_trace(*_):
            ev['unit'].set(_ELEC_UNITS.get(ev['kind'].get(), ''))

        ev['mode'].trace_add('write', _elec_mode_trace)
        ev['kind'].trace_add('write', _elec_kind_trace)
        _elec_mode_trace()

        # Row 3 – Add button
        r3e = tk.Frame(elec_frame)
        r3e.pack(anchor=tk.W, padx=4, pady=(0, 4))
        _add_btn(r3e, 'Electrical')
        self._cg_tab_vars['Electrical'] = ev

        # ── Topology tab ─────────────────────────────────────────────────
        topo_frame = _tab_frames['Topology']
        _TOPO_ROLES = [
            'Current mirror', 'Differential pair', 'Cross-coupled pair', 'Cascode',
            'Logic', 'Switch', 'Load', 'Pass device', 'Follower', 'CS', 'CD',
        ]
        tv2 = {'kind': _sv('Current mirror')}
        r1t = tk.Frame(topo_frame)
        r1t.pack(fill=tk.X, padx=4, pady=(4, 2))
        tk.Label(r1t, text='Role', font=('Arial', 8)).pack(side=tk.LEFT)
        topo_om = tk.OptionMenu(r1t, tv2['kind'], *_TOPO_ROLES)
        topo_om.config(font=('Arial', 8), width=15, pady=1)
        topo_om['menu'].config(font=('Arial', 8))
        topo_om.pack(side=tk.LEFT, padx=(3, 0))
        r2t = tk.Frame(topo_frame)
        r2t.pack(anchor=tk.W, padx=4, pady=(0, 4))
        _add_btn(r2t, 'Topology')
        self._cg_tab_vars['Topology'] = tv2

        # ── Matching tab ─────────────────────────────────────────────────
        self._cg_tab_vars['Matching'] = {}
        mf = _tab_frames['Matching']

        # Two stacked sub-panes — switched by _cg_refresh_match_tab()
        match_dev_pane  = tk.Frame(mf)
        match_nets_pane = tk.Frame(mf)
        match_dev_pane.place(relx=0, rely=0, relwidth=1, relheight=1)
        match_nets_pane.place(relx=0, rely=0, relwidth=1, relheight=1)
        self._cg_match_dev_pane  = match_dev_pane
        self._cg_match_nets_pane = match_nets_pane

        # ── Devices sub-pane: multiplicity ──────────────────────────────
        tk.Label(match_dev_pane, text='Multiplier ratios',
                 font=('Arial', 8, 'bold')).pack(
                     anchor=tk.W, padx=6, pady=(6, 2))

        mult_list_frame = tk.Frame(match_dev_pane, relief=tk.SUNKEN, bd=1)
        mult_list_frame.pack(fill=tk.X, padx=4, pady=(0, 4))
        self._cg_mult_dev_frame = mult_list_frame
        self._cg_mult_vars = {}

        mult_btn_frm = tk.Frame(match_dev_pane)
        mult_btn_frm.pack(anchor=tk.W, padx=4, pady=(0, 4))
        tk.Button(mult_btn_frm, text='Add Multiplicity', font=('Arial', 8),
                  bg='#C8E6C9', fg='#1B5E20', pady=1,
                  command=self._cg_add_mult_constraint).pack(side=tk.LEFT)

        # ── Nets sub-pane: Area + Symmetry ─────────────────────────────
        tk.Label(match_nets_pane, text='Area',
                 font=('Arial', 8, 'bold')).pack(
                     anchor=tk.W, padx=6, pady=(6, 0))
        tk.Label(match_nets_pane,
                 text='Constrain routed area of nets to match.',
                 font=('Arial', 7, 'italic'), fg='#555555').pack(
                     anchor=tk.W, padx=8, pady=(1, 2))
        area_btn_row = tk.Frame(match_nets_pane)
        area_btn_row.pack(anchor=tk.W, padx=4, pady=(0, 4))
        tk.Button(area_btn_row, text='Add Area Match', font=('Arial', 8),
                  bg='#C8E6C9', fg='#1B5E20', pady=1,
                  command=self._cg_add_nets_area_match).pack(side=tk.LEFT)

        tk.Label(match_nets_pane, text='Symmetry',
                 font=('Arial', 8, 'bold')).pack(
                     anchor=tk.W, padx=6, pady=(6, 0))
        tk.Label(match_nets_pane,
                 text='Route nets symmetrically.',
                 font=('Arial', 7, 'italic'), fg='#555555').pack(
                     anchor=tk.W, padx=8, pady=(1, 2))
        sym_btn_row = tk.Frame(match_nets_pane)
        sym_btn_row.pack(anchor=tk.W, padx=4, pady=(0, 4))
        tk.Button(sym_btn_row, text='Add Symmetry', font=('Arial', 8),
                  bg='#C8E6C9', fg='#1B5E20', pady=1,
                  command=self._cg_add_nets_symmetry).pack(side=tk.LEFT)

        # ── Voltage Match ─────────────────────────────────────────────
        tk.Label(match_nets_pane, text='Voltage Match',
                 font=('Arial', 8, 'bold')).pack(
                     anchor=tk.W, padx=6, pady=(8, 0))
        tk.Label(match_nets_pane,
                 text='Constrain nets to match closely in voltage.',
                 font=('Arial', 7, 'italic'), fg='#555555').pack(
                     anchor=tk.W, padx=8, pady=(1, 2))
        vmatch_row = tk.Frame(match_nets_pane)
        vmatch_row.pack(anchor=tk.W, padx=4, pady=(0, 6))
        tk.Button(vmatch_row, text='Add Voltage Match', font=('Arial', 8),
                  bg='#C8E6C9', fg='#1B5E20', pady=1,
                  command=self._cg_add_nets_voltage_match).pack(side=tk.LEFT)

        match_dev_pane.lift()   # Devices pane shown by default

        # ── Layout tab ───────────────────────────────────────────────────
        lf = _tab_frames['Layout']
        self._cg_tab_vars['Layout'] = {}

        # Two stacked sub-panes — switched by _cg_refresh_layout_tab()
        lf_dev  = tk.Frame(lf)
        lf_port = tk.Frame(lf)
        lf_dev.place(relx=0, rely=0, relwidth=1, relheight=1)
        lf_port.place(relx=0, rely=0, relwidth=1, relheight=1)
        self._cg_layout_dev_pane  = lf_dev
        self._cg_layout_port_pane = lf_port

        # ── Devices sub-pane ─────────────────────────────────────────────
        # Style
        tk.Label(lf_dev, text='Style', font=('Arial', 8, 'bold')).pack(
            anchor=tk.W, padx=6, pady=(6, 0))
        style_row = tk.Frame(lf_dev)
        style_row.pack(fill=tk.X, padx=4, pady=(2, 0))
        _LAYOUT_STYLES = ['Interdigitation', 'Common centroid', 'Grid', 'Digital']
        self._cg_layout_style_var = _sv(_LAYOUT_STYLES[0])
        style_om = tk.OptionMenu(style_row, self._cg_layout_style_var,
                                 *_LAYOUT_STYLES)
        style_om.config(font=('Arial', 8), width=14, pady=1)
        style_om['menu'].config(font=('Arial', 8))
        style_om.pack(side=tk.LEFT, padx=(0, 4))
        tk.Button(style_row, text='Add', font=('Arial', 8), width=3,
                  bg='#C8E6C9', fg='#1B5E20', pady=1,
                  command=self._cg_add_layout_style).pack(side=tk.LEFT)

        # Grid (rows / cols)
        tk.Label(lf_dev, text='Grid', font=('Arial', 8, 'bold')).pack(
            anchor=tk.W, padx=6, pady=(6, 0))
        grid_row = tk.Frame(lf_dev)
        grid_row.pack(fill=tk.X, padx=4, pady=(2, 0))
        self._cg_layout_rows_var = _sv()
        self._cg_layout_cols_var = _sv()
        tk.Label(grid_row, text='Rows', font=('Arial', 8)).pack(side=tk.LEFT)
        tk.Entry(grid_row, textvariable=self._cg_layout_rows_var,
                 font=('Arial', 8), width=4).pack(side=tk.LEFT, padx=(2, 6))
        tk.Label(grid_row, text='Cols', font=('Arial', 8)).pack(side=tk.LEFT)
        tk.Entry(grid_row, textvariable=self._cg_layout_cols_var,
                 font=('Arial', 8), width=4).pack(side=tk.LEFT, padx=(2, 6))
        tk.Button(grid_row, text='Add', font=('Arial', 8), width=3,
                  bg='#C8E6C9', fg='#1B5E20', pady=1,
                  command=self._cg_add_layout_grid).pack(side=tk.LEFT)

        # Area
        tk.Label(lf_dev, text='Area', font=('Arial', 8, 'bold')).pack(
            anchor=tk.W, padx=6, pady=(6, 0))
        area_mode_row = tk.Frame(lf_dev)
        area_mode_row.pack(fill=tk.X, padx=4, pady=(2, 0))
        self._cg_layout_area_mode_var = _sv('Exact')
        self._cg_layout_area_val_var  = _sv()
        self._cg_layout_area_min_var  = _sv()
        self._cg_layout_area_max_var  = _sv()
        self._cg_layout_area_unit_var = _sv('um²')
        tk.Label(area_mode_row, text='Mode', font=('Arial', 8)).pack(side=tk.LEFT)
        area_mode_om = tk.OptionMenu(area_mode_row, self._cg_layout_area_mode_var,
                                     'Exact', 'Range', 'Min', 'Max')
        area_mode_om.config(font=('Arial', 8), width=4, pady=1)
        area_mode_om['menu'].config(font=('Arial', 8))
        area_mode_om.pack(side=tk.LEFT, padx=(2, 4))

        # Reactive value frames
        area_val_row = tk.Frame(lf_dev)
        area_val_row.pack(fill=tk.X, padx=4, pady=(2, 0))

        _area_exact_frm = tk.Frame(area_val_row)
        tk.Label(_area_exact_frm, text='Val', font=('Arial', 8)).pack(side=tk.LEFT)
        tk.Entry(_area_exact_frm, textvariable=self._cg_layout_area_val_var,
                 font=('Arial', 8), width=7).pack(side=tk.LEFT, padx=(2, 4))

        _area_range_frm = tk.Frame(area_val_row)
        tk.Label(_area_range_frm, text='Min', font=('Arial', 8)).pack(side=tk.LEFT)
        tk.Entry(_area_range_frm, textvariable=self._cg_layout_area_min_var,
                 font=('Arial', 8), width=5).pack(side=tk.LEFT, padx=(2, 4))
        tk.Label(_area_range_frm, text='Max', font=('Arial', 8)).pack(side=tk.LEFT)
        tk.Entry(_area_range_frm, textvariable=self._cg_layout_area_max_var,
                 font=('Arial', 8), width=5).pack(side=tk.LEFT, padx=(2, 4))

        _area_min_frm = tk.Frame(area_val_row)
        tk.Label(_area_min_frm, text='Min', font=('Arial', 8)).pack(side=tk.LEFT)
        tk.Entry(_area_min_frm, textvariable=self._cg_layout_area_min_var,
                 font=('Arial', 8), width=7).pack(side=tk.LEFT, padx=(2, 4))

        _area_max_frm = tk.Frame(area_val_row)
        tk.Label(_area_max_frm, text='Max', font=('Arial', 8)).pack(side=tk.LEFT)
        tk.Entry(_area_max_frm, textvariable=self._cg_layout_area_max_var,
                 font=('Arial', 8), width=7).pack(side=tk.LEFT, padx=(2, 4))

        _area_val_frms = {'Exact': _area_exact_frm, 'Range': _area_range_frm,
                          'Min': _area_min_frm, 'Max': _area_max_frm}

        area_unit_lbl = tk.Label(area_val_row,
                                 textvariable=self._cg_layout_area_unit_var,
                                 font=('Arial', 8))

        def _area_mode_trace(*_):
            for f in _area_val_frms.values():
                f.pack_forget()
            area_unit_lbl.pack_forget()
            _area_val_frms.get(self._cg_layout_area_mode_var.get(),
                               _area_exact_frm).pack(side=tk.LEFT)
            area_unit_lbl.pack(side=tk.LEFT)

        self._cg_layout_area_mode_var.trace_add('write', _area_mode_trace)
        _area_mode_trace()   # initial visibility

        area_unit_row = tk.Frame(lf_dev)
        area_unit_row.pack(fill=tk.X, padx=4, pady=(2, 0))
        tk.Label(area_unit_row, text='Unit', font=('Arial', 8)).pack(side=tk.LEFT)
        tk.Entry(area_unit_row, textvariable=self._cg_layout_area_unit_var,
                 font=('Arial', 8), width=6).pack(side=tk.LEFT, padx=(2, 0))

        area_btn_frm = tk.Frame(lf_dev)
        area_btn_frm.pack(anchor=tk.W, padx=4, pady=(4, 4))
        tk.Button(area_btn_frm, text='Add Area', font=('Arial', 8),
                  bg='#C8E6C9', fg='#1B5E20', pady=1,
                  command=self._cg_add_layout_area).pack(side=tk.LEFT)

        # ── Ports sub-pane ───────────────────────────────────────────────
        # Port Location
        tk.Label(lf_port, text='Port Location', font=('Arial', 8, 'bold')).pack(
            anchor=tk.W, padx=6, pady=(6, 0))
        port_loc_row = tk.Frame(lf_port)
        port_loc_row.pack(fill=tk.X, padx=4, pady=(2, 0))
        self._cg_port_loc_var = _sv('Boundary')
        loc_om = tk.OptionMenu(port_loc_row, self._cg_port_loc_var,
                               'Boundary', 'Anywhere')
        loc_om.config(font=('Arial', 8), width=9, pady=1)
        loc_om['menu'].config(font=('Arial', 8))
        loc_om.pack(side=tk.LEFT, padx=(0, 4))
        tk.Button(port_loc_row, text='Add', font=('Arial', 8), width=3,
                  bg='#C8E6C9', fg='#1B5E20', pady=1,
                  command=self._cg_add_port_location).pack(side=tk.LEFT)

        # Port Size
        tk.Label(lf_port, text='Port Size', font=('Arial', 8, 'bold')).pack(
            anchor=tk.W, padx=6, pady=(6, 0))
        port_size_row = tk.Frame(lf_port)
        port_size_row.pack(fill=tk.X, padx=4, pady=(2, 0))
        self._cg_port_width_var  = _sv()
        self._cg_port_length_var = _sv()
        tk.Label(port_size_row, text='W', font=('Arial', 8)).pack(side=tk.LEFT)
        tk.Entry(port_size_row, textvariable=self._cg_port_width_var,
                 font=('Arial', 8), width=5).pack(side=tk.LEFT, padx=(2, 6))
        tk.Label(port_size_row, text='L', font=('Arial', 8)).pack(side=tk.LEFT)
        tk.Entry(port_size_row, textvariable=self._cg_port_length_var,
                 font=('Arial', 8), width=5).pack(side=tk.LEFT, padx=(2, 6))
        tk.Button(port_size_row, text='Add', font=('Arial', 8), width=3,
                  bg='#C8E6C9', fg='#1B5E20', pady=1,
                  command=self._cg_add_port_size).pack(side=tk.LEFT)

        # Metal Layer
        tk.Label(lf_port, text='Metal Layer', font=('Arial', 8, 'bold')).pack(
            anchor=tk.W, padx=6, pady=(6, 0))
        metal_row = tk.Frame(lf_port)
        metal_row.pack(fill=tk.X, padx=4, pady=(2, 0))
        self._cg_port_metal_var = _sv()
        tk.Label(metal_row, text='Layer', font=('Arial', 8)).pack(side=tk.LEFT)
        tk.Entry(metal_row, textvariable=self._cg_port_metal_var,
                 font=('Arial', 8), width=8).pack(side=tk.LEFT, padx=(2, 6))
        tk.Button(metal_row, text='Add', font=('Arial', 8), width=3,
                  bg='#C8E6C9', fg='#1B5E20', pady=1,
                  command=self._cg_add_port_metal).pack(side=tk.LEFT)

        lf_dev.lift()   # Devices pane shown by default

        # ── Nets sub-pane ────────────────────────────────────────────
        lf_nets = tk.Frame(lf)
        lf_nets.place(relx=0, rely=0, relwidth=1, relheight=1)
        self._cg_layout_nets_pane = lf_nets

        # Metal layers
        tk.Label(lf_nets, text='Metal Layers', font=('Arial', 8, 'bold')).pack(
            anchor=tk.W, padx=6, pady=(6, 0))
        ml_row = tk.Frame(lf_nets)
        ml_row.pack(fill=tk.X, padx=4, pady=(2, 0))
        self._cg_nets_metal_var = _sv()
        tk.Label(ml_row, text='Layers', font=('Arial', 8)).pack(side=tk.LEFT)
        tk.Entry(ml_row, textvariable=self._cg_nets_metal_var,
                 font=('Arial', 8), width=10).pack(side=tk.LEFT, padx=(2, 4))
        tk.Button(ml_row, text='Add', font=('Arial', 8), width=3,
                  bg='#C8E6C9', fg='#1B5E20', pady=1,
                  command=self._cg_add_nets_metal_layers).pack(side=tk.LEFT)
        tk.Label(lf_nets, text='Comma-separated, e.g. M1, M2',
                 font=('Arial', 7, 'italic'), fg='#555555').pack(
                     anchor=tk.W, padx=8, pady=(1, 4))

        # Wire width
        tk.Label(lf_nets, text='Wire Width', font=('Arial', 8, 'bold')).pack(
            anchor=tk.W, padx=6, pady=(4, 0))
        ww_mode_row = tk.Frame(lf_nets)
        ww_mode_row.pack(fill=tk.X, padx=4, pady=(2, 0))
        self._cg_nets_ww_mode_var = _sv('Exact')
        self._cg_nets_ww_val_var  = _sv()
        self._cg_nets_ww_min_var  = _sv()
        self._cg_nets_ww_max_var  = _sv()
        self._cg_nets_ww_unit_var = _sv('um')
        tk.Label(ww_mode_row, text='Mode', font=('Arial', 8)).pack(side=tk.LEFT)
        ww_mode_om = tk.OptionMenu(ww_mode_row, self._cg_nets_ww_mode_var,
                                   'Exact', 'Range', 'Min', 'Max')
        ww_mode_om.config(font=('Arial', 8), width=4, pady=1)
        ww_mode_om['menu'].config(font=('Arial', 8))
        ww_mode_om.pack(side=tk.LEFT, padx=(2, 4))

        ww_val_row = tk.Frame(lf_nets)
        ww_val_row.pack(fill=tk.X, padx=4, pady=(2, 0))

        _ww_exact_frm = tk.Frame(ww_val_row)
        tk.Label(_ww_exact_frm, text='Val', font=('Arial', 8)).pack(side=tk.LEFT)
        tk.Entry(_ww_exact_frm, textvariable=self._cg_nets_ww_val_var,
                 font=('Arial', 8), width=6).pack(side=tk.LEFT, padx=(2, 4))

        _ww_range_frm = tk.Frame(ww_val_row)
        tk.Label(_ww_range_frm, text='Min', font=('Arial', 8)).pack(side=tk.LEFT)
        tk.Entry(_ww_range_frm, textvariable=self._cg_nets_ww_min_var,
                 font=('Arial', 8), width=5).pack(side=tk.LEFT, padx=(2, 4))
        tk.Label(_ww_range_frm, text='Max', font=('Arial', 8)).pack(side=tk.LEFT)
        tk.Entry(_ww_range_frm, textvariable=self._cg_nets_ww_max_var,
                 font=('Arial', 8), width=5).pack(side=tk.LEFT, padx=(2, 4))

        _ww_min_frm = tk.Frame(ww_val_row)
        tk.Label(_ww_min_frm, text='Min', font=('Arial', 8)).pack(side=tk.LEFT)
        tk.Entry(_ww_min_frm, textvariable=self._cg_nets_ww_min_var,
                 font=('Arial', 8), width=6).pack(side=tk.LEFT, padx=(2, 4))

        _ww_max_frm = tk.Frame(ww_val_row)
        tk.Label(_ww_max_frm, text='Max', font=('Arial', 8)).pack(side=tk.LEFT)
        tk.Entry(_ww_max_frm, textvariable=self._cg_nets_ww_max_var,
                 font=('Arial', 8), width=6).pack(side=tk.LEFT, padx=(2, 4))

        _ww_val_frms = {'Exact': _ww_exact_frm, 'Range': _ww_range_frm,
                        'Min': _ww_min_frm, 'Max': _ww_max_frm}
        ww_unit_lbl = tk.Label(ww_val_row, textvariable=self._cg_nets_ww_unit_var,
                               font=('Arial', 8))

        def _ww_mode_trace(*_):
            for f in _ww_val_frms.values():
                f.pack_forget()
            ww_unit_lbl.pack_forget()
            _ww_val_frms.get(self._cg_nets_ww_mode_var.get(),
                             _ww_exact_frm).pack(side=tk.LEFT)
            ww_unit_lbl.pack(side=tk.LEFT)
        self._cg_nets_ww_mode_var.trace_add('write', _ww_mode_trace)
        _ww_mode_trace()

        ww_unit_row = tk.Frame(lf_nets)
        ww_unit_row.pack(fill=tk.X, padx=4, pady=(2, 0))
        tk.Label(ww_unit_row, text='Unit', font=('Arial', 8)).pack(side=tk.LEFT)
        tk.Entry(ww_unit_row, textvariable=self._cg_nets_ww_unit_var,
                 font=('Arial', 8), width=5).pack(side=tk.LEFT, padx=(2, 0))

        ww_btn_frm = tk.Frame(lf_nets)
        ww_btn_frm.pack(anchor=tk.W, padx=4, pady=(4, 4))
        tk.Button(ww_btn_frm, text='Add Width', font=('Arial', 8),
                  bg='#C8E6C9', fg='#1B5E20', pady=1,
                  command=self._cg_add_nets_wire_width).pack(side=tk.LEFT)

        # Shielding
        tk.Label(lf_nets, text='Shielding', font=('Arial', 8, 'bold')).pack(
            anchor=tk.W, padx=6, pady=(4, 0))
        sh_sides_row = tk.Frame(lf_nets)
        sh_sides_row.pack(fill=tk.X, padx=4, pady=(2, 0))
        self._cg_nets_sh_sides_var  = _sv('Top')
        self._cg_nets_sh_top_var    = _sv()
        self._cg_nets_sh_bot_var    = _sv()
        self._cg_nets_sh_net_var    = _sv()
        tk.Label(sh_sides_row, text='Sides', font=('Arial', 8)).pack(side=tk.LEFT)
        sh_om = tk.OptionMenu(sh_sides_row, self._cg_nets_sh_sides_var,
                              'Top', 'Bottom', 'All sides')
        sh_om.config(font=('Arial', 8), width=7, pady=1)
        sh_om['menu'].config(font=('Arial', 8))
        sh_om.pack(side=tk.LEFT, padx=(2, 0))

        sh_top_row = tk.Frame(lf_nets)
        sh_top_row.pack(fill=tk.X, padx=4, pady=(2, 0))
        tk.Label(sh_top_row, text='Top layer', font=('Arial', 8)).pack(side=tk.LEFT)
        tk.Entry(sh_top_row, textvariable=self._cg_nets_sh_top_var,
                 font=('Arial', 8), width=6).pack(side=tk.LEFT, padx=(2, 0))

        sh_bot_row = tk.Frame(lf_nets)
        sh_bot_row.pack(fill=tk.X, padx=4, pady=(2, 0))
        tk.Label(sh_bot_row, text='Bot layer', font=('Arial', 8)).pack(side=tk.LEFT)
        tk.Entry(sh_bot_row, textvariable=self._cg_nets_sh_bot_var,
                 font=('Arial', 8), width=6).pack(side=tk.LEFT, padx=(2, 0))

        sh_net_row = tk.Frame(lf_nets)
        sh_net_row.pack(fill=tk.X, padx=4, pady=(2, 0))
        tk.Label(sh_net_row, text='Shield net', font=('Arial', 8)).pack(side=tk.LEFT)
        tk.Entry(sh_net_row, textvariable=self._cg_nets_sh_net_var,
                 font=('Arial', 8), width=7).pack(side=tk.LEFT, padx=(2, 0))

        sh_btn_frm = tk.Frame(lf_nets)
        sh_btn_frm.pack(anchor=tk.W, padx=4, pady=(4, 4))
        tk.Button(sh_btn_frm, text='Add Shielding', font=('Arial', 8),
                  bg='#C8E6C9', fg='#1B5E20', pady=1,
                  command=self._cg_add_nets_shielding).pack(side=tk.LEFT)

        _switch_tab('Property')   # activate first tab
        self._cg_tab_btns  = _tab_btns   # expose for availability updates
        self._cg_switch_tab = _switch_tab
        # Update tab availability and sub-pane content when group type changes
        def _on_type_write(*_):
            self._cg_update_tab_availability()
            self._cg_refresh_elec_tab()
            self._cg_refresh_layout_tab()
            self._cg_refresh_match_tab()
        self._cg_group_type_var.trace_add('write', _on_type_write)

        self._cg_vpaned.add(bot_pane, stretch='always', minsize=120)
        # Position sash at 60 % from the top after the window is rendered
        self.root.after(150, self._cg_init_sash)
        # Position objects/properties sash at 50 % height by default
        self.root.after(150, self._obj_init_sash)

        paned.add(right_panel, minsize=120, width=260, stretch='never')

        self.draw_grid()

    # ══════════════════════════════════════════════ Constraints editor ════

    # Treeview item-id prefixes (group name embedded after separator)
    _CG_PFX_GRP  = 'g::'    # top-level group node
    _CG_PFX_INST = 'gi::'   # 'Instances' sub-header node
    _CG_PFX_IL   = 'gil::'  # instance leaf node
    _CG_PFX_CT   = 'gc::'   # constraint-type sub-header node
    _CG_PFX_CV   = 'gcv::'  # constraint-value leaf node

    def _cg_grp_iid(self, name):               return f'g::{name}'
    def _cg_inst_hdr_iid(self, name):          return f'gi::{name}'
    def _cg_inst_leaf_iid(self, name, inst):   return f'gil::{name}::{inst}'
    def _cg_ctype_iid(self, name, ctype):      return f'gc::{name}::{ctype}'
    def _cg_cval_iid(self, name, ctype, idx):  return f'gcv::{name}::{ctype}::{idx}'

    def _cg_refresh(self):
        """Rebuild the entire Treeview from self.constraint_groups."""
        tv = self._cg_tree
        if tv is None:
            return
        # Remember which group node was expanded/selected
        sel_group = self._cg_selected_group()
        expanded  = {iid for iid in tv.get_children()
                     if tv.item(iid, 'open')}

        tv.delete(*tv.get_children())

        for gname, gdata in self.constraint_groups.items():
            giid  = self._cg_grp_iid(gname)
            gtype = gdata.get('group_type', 'Devices')
            was_open = giid in expanded or (sel_group == gname)
            tv.insert('', tk.END, iid=giid, text=f'{gname} ({gtype})',
                      open=was_open, tags=('group',))

            # ─ Instances sub-tree ──────────────────────────────────────────
            insts    = gdata.get('instances', [])
            inst_hdr = self._cg_inst_hdr_iid(gname)
            tv.insert(giid, tk.END, iid=inst_hdr,
                      text=f'{gtype} ({len(insts)})',
                      open=True, tags=('subhdr',))
            for inst in insts:
                tv.insert(inst_hdr, tk.END,
                          iid=self._cg_inst_leaf_iid(gname, inst),
                          text=inst, tags=('leaf',))

            # ─ Constraint-type sub-trees ───────────────────────────────
            for ctype, cvals in gdata.get('constraints', {}).items():
                if not cvals:
                    continue
                ct_iid = self._cg_ctype_iid(gname, ctype)
                tv.insert(giid, tk.END, iid=ct_iid,
                          text=ctype, open=True, tags=('subhdr',))
                for idx, cval in enumerate(cvals):
                    tv.insert(ct_iid, tk.END,
                              iid=self._cg_cval_iid(gname, ctype, idx),
                              text=cval, tags=('leaf',))

        # Restore selection
        if sel_group and self._cg_grp_iid(sel_group) in tv.get_children():
            iid = self._cg_grp_iid(sel_group)
            tv.selection_set(iid)
            tv.see(iid)

    def _cg_selected_group(self):
        """Return the name of the currently-selected group, or None.

        Works regardless of which node in the group subtree is selected.
        """
        tv = self._cg_tree
        if tv is None:
            return None
        sel = tv.selection()
        if not sel:
            return None
        iid = sel[0]
        # Walk up to the top-level group node
        while tv.parent(iid):
            iid = tv.parent(iid)
        if iid.startswith(self._CG_PFX_GRP):
            return iid[len(self._CG_PFX_GRP):]
        return None

    def _cg_commit_instances(self, name, instances):
        """Save *instances* to the data model and rebuild that group's subtree."""
        if name is None or name not in self.constraint_groups:
            return
        self.constraint_groups[name]['instances'] = instances
        self._cg_refresh()
        self._cg_highlight_group()
        self._cg_refresh_mult_entries()

    def _cg_on_group_select(self):
        """Called when the Treeview selection changes."""
        self._cg_refresh_type()
        self._cg_refresh_prop_choices()
        self._cg_refresh_mult_entries()
        self._cg_highlight_group()
        # Sync the type OptionMenu to the selected group
        gname = self._cg_selected_group()
        if gname and gname in self.constraint_groups:
            gtype = self.constraint_groups[gname].get('group_type', 'Devices')
            self._cg_group_type_var.set(gtype)
        self._cg_update_tab_availability()
        self._cg_refresh_elec_tab()
        self._cg_refresh_layout_tab()
        self._cg_refresh_match_tab()

    def _cg_refresh_type(self):
        """No-op: constraint tabs are stateless w.r.t. group selection."""
        pass

    # Electrical kind lists per group type
    _ELEC_KINDS_DEVICES = ['Voltage', 'Current', 'Resistance', 'gmoverid', 'vdsat_marg']
    _ELEC_KINDS_PORTS   = ['Voltage', 'Current']
    _ELEC_KINDS_NETS    = ['Voltage']

    # Allowed constraint tabs per group type
    _CG_ALLOWED_TABS = {
        'Devices': ['Property', 'Electrical', 'Topology', 'Matching', 'Layout'],
        'Ports':   ['Electrical', 'Layout'],
        'Nets':    ['Electrical', 'Matching', 'Layout'],
    }

    def _cg_update_tab_availability(self):
        """Enable/disable constraint tabs based on the current group type."""
        if not getattr(self, '_cg_tab_btns', None):
            return
        gname = self._cg_selected_group()
        if gname and gname in self.constraint_groups:
            gtype = self.constraint_groups[gname].get('group_type', 'Devices')
        else:
            gtype = self._cg_group_type_var.get()
        allowed = self._CG_ALLOWED_TABS.get(gtype,
                  self._CG_ALLOWED_TABS['Devices'])
        _ACT_BG = '#ddeeff'
        _INACT_BG = '#e8e8e8'
        _DIS_BG   = '#cccccc'
        for name, btn in self._cg_tab_btns.items():
            if name in allowed:
                on = (self._cg_tab_nb == name)
                btn.config(state=tk.NORMAL,
                           relief=tk.SUNKEN if on else tk.RAISED,
                           bg=_ACT_BG if on else _INACT_BG)
            else:
                btn.config(state=tk.DISABLED, relief=tk.RAISED, bg=_DIS_BG)
        # If the active tab is now disabled, switch to the first allowed tab
        if self._cg_tab_nb not in allowed and allowed:
            self._cg_switch_tab(allowed[0])

    # Maps comp_type → property names shown in the Property-constraint combobox
    _CG_PROP_MAP = {
        'NMOS':  ['model', 'width', 'length', 'multiplier', 'nf'],
        'PMOS':  ['model', 'width', 'length', 'multiplier', 'nf'],
        'R':     ['value', 'multiplier'],
        'C':     ['value', 'multiplier'],
        'L':     ['value', 'multiplier'],
        'V':     ['value'],
        'I':     ['value'],
        'Port':  ['port_direction'],
    }

    def _cg_refresh_prop_choices(self):
        """Populate the property combobox from the selected group's instances."""
        combo = getattr(self, '_cg_prop_combo', None)
        if combo is None:
            return
        group_name = self._cg_selected_group()
        if not group_name or group_name not in self.constraint_groups:
            combo['values'] = []
            return
        instances = self.constraint_groups[group_name].get('instances', [])
        name_to_comp = {c.instance_name: c for c in self.components}
        prop_set: set = set()
        for inst in instances:
            comp = name_to_comp.get(inst)
            if comp is None:
                continue
            for p in self._CG_PROP_MAP.get(comp.comp_type, ['value']):
                prop_set.add(p)
        combo['values'] = sorted(prop_set)

    def _cg_refresh_mult_entries(self):
        """Rebuild the per-device multiplier entry widgets in the Matching tab."""
        frame = getattr(self, '_cg_mult_dev_frame', None)
        if frame is None:
            return
        for w in frame.winfo_children():
            w.destroy()
        self._cg_mult_vars = {}
        group_name = self._cg_selected_group()
        if not group_name or group_name not in self.constraint_groups:
            return
        gdata = self.constraint_groups[group_name]
        if gdata.get('group_type', 'Devices') != 'Devices':
            return
        instances = gdata.get('instances', [])
        for inst in instances:
            row = tk.Frame(frame)
            row.pack(fill=tk.X, pady=2, padx=6)
            tk.Label(row, text=inst, font=('Arial', 8, 'bold'),
                     anchor='w').pack(side=tk.LEFT, padx=(0, 6))
            sv = tk.StringVar(value='1')
            tk.Entry(row, textvariable=sv, font=('Arial', 8),
                     width=4).pack(side=tk.LEFT)
            self._cg_mult_vars[inst] = sv

    def _cg_add_mult_constraint(self):
        """Build and add a multiplicity constraint from the per-device entries."""
        name = self._cg_selected_group()
        if name is None:
            messagebox.showwarning('No Group Selected',
                                   'Select a group in the tree first.')
            return
        if not getattr(self, '_cg_mult_vars', {}):
            messagebox.showwarning('No Devices',
                                   'No devices in this group to set multiplicity for.')
            return
        parts = []
        for inst, sv in self._cg_mult_vars.items():
            raw = sv.get().strip()
            try:
                val = int(raw)
                if val < 1:
                    raise ValueError
            except ValueError:
                messagebox.showwarning('Invalid Value',
                    f'Multiplicity for {inst!r} must be a positive integer.')
                return
            parts.append(f'{inst}={val}')
        cstr = 'multiplicity: ' + ' '.join(parts)
        gdata = self.constraint_groups[name]
        constraints = gdata.setdefault('constraints', {})
        clist = constraints.setdefault('Matching', [])
        ckey = self._cg_constraint_key('Matching', cstr)
        clist[:] = [c for c in clist
                    if self._cg_constraint_key('Matching', c) != ckey]
        clist.append(cstr)
        self._cg_refresh()
        self._cg_tree.item(self._cg_grp_iid(name), open=True)
        ct_iid = self._cg_ctype_iid(name, 'Matching')
        if self._cg_tree.exists(ct_iid):
            self._cg_tree.see(ct_iid)

    # ── Layout dedicated add-helpers ──────────────────────────────────────

    def _cg_layout_append(self, cstr):
        """Append *cstr* to the Layout constraints of the selected group."""
        name = self._cg_selected_group()
        if name is None:
            messagebox.showwarning('No Group Selected',
                                   'Select a group in the tree first.')
            return False
        gdata = self.constraint_groups[name]
        clist = gdata.setdefault('constraints', {}).setdefault('Layout', [])
        ckey = self._cg_constraint_key('Layout', cstr)
        clist[:] = [c for c in clist
                    if self._cg_constraint_key('Layout', c) != ckey]
        clist.append(cstr)
        self._cg_refresh()
        self._cg_tree.item(self._cg_grp_iid(name), open=True)
        ct_iid = self._cg_ctype_iid(name, 'Layout')
        if self._cg_tree.exists(ct_iid):
            self._cg_tree.see(ct_iid)
        return True

    def _cg_add_layout_style(self):
        """Add a style constraint (Interdigitation / Common centroid / …)."""
        style = getattr(self, '_cg_layout_style_var', None)
        if style is None:
            return
        self._cg_layout_append(f'style: {style.get()}')

    def _cg_add_layout_grid(self):
        """Add rows and columns as separate layout constraints."""
        rows_sv = getattr(self, '_cg_layout_rows_var', None)
        cols_sv = getattr(self, '_cg_layout_cols_var', None)
        if rows_sv is None or cols_sv is None:
            return
        rows = rows_sv.get().strip()
        cols = cols_sv.get().strip()
        if not rows and not cols:
            messagebox.showwarning('Incomplete',
                                   'Enter at least one of Rows or Cols.')
            return
        for label, val in (('Rows', rows), ('Cols', cols)):
            if val:
                try:
                    if int(val) < 1:
                        raise ValueError
                except ValueError:
                    messagebox.showwarning('Invalid Value',
                        f'{label} must be a positive integer.')
                    return
        if rows:
            self._cg_layout_append(f'rows: {rows}')
        if cols:
            self._cg_layout_append(f'cols: {cols}')

    def _cg_add_layout_area(self):
        """Add an area constraint (Exact / Range / Min / Max)."""
        mode_sv = getattr(self, '_cg_layout_area_mode_var', None)
        if mode_sv is None:
            return
        mode = mode_sv.get()
        unit = self._cg_layout_area_unit_var.get().strip()
        u    = f' {unit}' if unit else ''
        val  = self._cg_layout_area_val_var.get().strip()
        lo   = self._cg_layout_area_min_var.get().strip()
        hi   = self._cg_layout_area_max_var.get().strip()
        if mode == 'Exact':
            if not val:
                messagebox.showwarning('Incomplete', 'Enter a value for area.')
                return
            cstr = f'area = {val}{u}'
        elif mode == 'Range':
            if not lo or not hi:
                messagebox.showwarning('Incomplete',
                                       'Enter both Min and Max for area range.')
                return
            cstr = f'{lo}{u} \u2264 area \u2264 {hi}{u}'
        elif mode == 'Min':
            if not lo:
                messagebox.showwarning('Incomplete', 'Enter a Min value for area.')
                return
            cstr = f'area \u2265 {lo}{u}'
        elif mode == 'Max':
            if not hi:
                messagebox.showwarning('Incomplete', 'Enter a Max value for area.')
                return
            cstr = f'area \u2264 {hi}{u}'
        else:
            return
        self._cg_layout_append(cstr)

    def _cg_refresh_elec_tab(self):
        """Restrict Electrical Kind choices to those valid for the current group type."""
        om = getattr(self, '_cg_elec_kind_om', None)
        if om is None:
            return
        gname = self._cg_selected_group()
        if gname and gname in self.constraint_groups:
            gtype = self.constraint_groups[gname].get('group_type', 'Devices')
        else:
            gtype = self._cg_group_type_var.get()
        kinds = (self._ELEC_KINDS_PORTS if gtype == 'Ports'
                 else self._ELEC_KINDS_NETS if gtype == 'Nets'
                 else self._ELEC_KINDS_DEVICES)
        ev = self._cg_tab_vars.get('Electrical', {})
        menu = om['menu']
        menu.delete(0, 'end')
        for k in kinds:
            menu.add_command(label=k, command=lambda v=k: ev['kind'].set(v))
        if ev.get('kind') and ev['kind'].get() not in kinds:
            ev['kind'].set(kinds[0])
            _ELEC_UNITS = {'Voltage': 'V', 'Current': 'A', 'Resistance': '\u03a9',
                           'gmoverid': '', 'vdsat_marg': 'V'}
            ev['unit'].set(_ELEC_UNITS.get(kinds[0], ''))

    def _cg_refresh_layout_tab(self):
        """Lift the Devices, Ports, or Nets sub-pane in the Layout tab."""
        dev_pane  = getattr(self, '_cg_layout_dev_pane',  None)
        port_pane = getattr(self, '_cg_layout_port_pane', None)
        nets_pane = getattr(self, '_cg_layout_nets_pane', None)
        if dev_pane is None:
            return
        gname = self._cg_selected_group()
        if gname and gname in self.constraint_groups:
            gtype = self.constraint_groups[gname].get('group_type', 'Devices')
        else:
            gtype = self._cg_group_type_var.get()
        if gtype == 'Ports' and port_pane:
            port_pane.lift()
        elif gtype == 'Nets' and nets_pane:
            nets_pane.lift()
        else:
            dev_pane.lift()

    def _cg_refresh_match_tab(self):
        """Lift the Devices or Nets sub-pane in the Matching tab."""
        dev_pane  = getattr(self, '_cg_match_dev_pane',  None)
        nets_pane = getattr(self, '_cg_match_nets_pane', None)
        if dev_pane is None or nets_pane is None:
            return
        gname = self._cg_selected_group()
        if gname and gname in self.constraint_groups:
            gtype = self.constraint_groups[gname].get('group_type', 'Devices')
        else:
            gtype = self._cg_group_type_var.get()
        if gtype == 'Nets':
            nets_pane.lift()
        else:
            dev_pane.lift()

    # ── Nets matching add-helpers ──────────────────────────────────────

    def _cg_matching_append(self, cstr):
        """Append *cstr* to the Matching constraints of the selected group."""
        name = self._cg_selected_group()
        if name is None:
            messagebox.showwarning('No Group Selected',
                                   'Select a group in the tree first.')
            return False
        gdata = self.constraint_groups[name]
        clist = gdata.setdefault('constraints', {}).setdefault('Matching', [])
        ckey = self._cg_constraint_key('Matching', cstr)
        clist[:] = [c for c in clist
                    if self._cg_constraint_key('Matching', c) != ckey]
        clist.append(cstr)
        self._cg_refresh()
        self._cg_tree.item(self._cg_grp_iid(name), open=True)
        ct_iid = self._cg_ctype_iid(name, 'Matching')
        if self._cg_tree.exists(ct_iid):
            self._cg_tree.see(ct_iid)
        return True

    def _cg_add_nets_area_match(self):
        """Add an area-match constraint for a Nets group."""
        self._cg_matching_append('area match')

    def _cg_add_nets_symmetry(self):
        """Add a symmetry constraint for a Nets group."""
        self._cg_matching_append('symmetric')

    def _cg_add_nets_voltage_match(self):
        """Add a voltage-matching constraint for a Nets group."""
        self._cg_matching_append('voltage match')

    # ── Nets layout add-helpers ──────────────────────────────────────

    def _cg_add_nets_metal_layers(self):
        """Add an allowed-metal-layers constraint."""
        mv = getattr(self, '_cg_nets_metal_var', None)
        if mv is None:
            return
        layers = mv.get().strip()
        if not layers:
            messagebox.showwarning('Incomplete', 'Enter at least one layer name.')
            return
        self._cg_layout_append(f'metal layers: {layers}')

    def _cg_add_nets_wire_width(self):
        """Add a wire-width constraint (Exact / Range / Min / Max)."""
        mode_sv = getattr(self, '_cg_nets_ww_mode_var', None)
        if mode_sv is None:
            return
        mode = mode_sv.get()
        unit = self._cg_nets_ww_unit_var.get().strip()
        u    = f' {unit}' if unit else ''
        val  = self._cg_nets_ww_val_var.get().strip()
        lo   = self._cg_nets_ww_min_var.get().strip()
        hi   = self._cg_nets_ww_max_var.get().strip()
        if mode == 'Exact':
            if not val:
                messagebox.showwarning('Incomplete', 'Enter a width value.')
                return
            cstr = f'wire width = {val}{u}'
        elif mode == 'Range':
            if not lo or not hi:
                messagebox.showwarning('Incomplete',
                                       'Enter both Min and Max for width range.')
                return
            cstr = f'{lo}{u} \u2264 wire width \u2264 {hi}{u}'
        elif mode == 'Min':
            if not lo:
                messagebox.showwarning('Incomplete', 'Enter a Min value.')
                return
            cstr = f'wire width \u2265 {lo}{u}'
        elif mode == 'Max':
            if not hi:
                messagebox.showwarning('Incomplete', 'Enter a Max value.')
                return
            cstr = f'wire width \u2264 {hi}{u}'
        else:
            return
        self._cg_layout_append(cstr)

    def _cg_add_nets_shielding(self):
        """Add a shielding constraint."""
        sides_sv = getattr(self, '_cg_nets_sh_sides_var', None)
        if sides_sv is None:
            return
        sides  = sides_sv.get()
        top    = self._cg_nets_sh_top_var.get().strip()
        bot    = self._cg_nets_sh_bot_var.get().strip()
        net    = self._cg_nets_sh_net_var.get().strip()
        parts  = [sides]
        if top:
            parts.append(f'top={top}')
        if bot:
            parts.append(f'bottom={bot}')
        if net:
            parts.append(f'net={net}')
        self._cg_layout_append('shielding: ' + ' | '.join(parts))

    # ── Port layout add-helpers ───────────────────────────────────────

    def _cg_add_port_location(self):
        """Add a port-location constraint (Boundary / Anywhere)."""
        loc = getattr(self, '_cg_port_loc_var', None)
        if loc is None:
            return
        self._cg_layout_append(f'port location: {loc.get()}')

    def _cg_add_port_size(self):
        """Add a port-size constraint (W x L)."""
        w = getattr(self, '_cg_port_width_var',  None)
        l = getattr(self, '_cg_port_length_var', None)
        if w is None or l is None:
            return
        wv = w.get().strip()
        lv = l.get().strip()
        if not wv and not lv:
            messagebox.showwarning('Incomplete',
                                   'Enter at least one of W or L for port size.')
            return
        parts = []
        if wv:
            parts.append(f'W={wv}')
        if lv:
            parts.append(f'L={lv}')
        self._cg_layout_append('port size: ' + ' '.join(parts))

    def _cg_add_port_metal(self):
        """Add a metal-layer constraint."""
        mv = getattr(self, '_cg_port_metal_var', None)
        if mv is None:
            return
        layer = mv.get().strip()
        if not layer:
            messagebox.showwarning('Incomplete', 'Enter a metal layer name.')
            return
        self._cg_layout_append(f'metal layer: {layer}')

    def _cg_on_type_change(self, value=None):
        """No-op: kept for any lingering call-sites."""
        pass

    # ── Constraint-from-tab helpers ───────────────────────────────────────

    def _cg_build_constraint_str(self, ctype):
        """Build a human-readable constraint string from the active tab fields."""
        v = self._cg_tab_vars.get(ctype, {})
        if ctype == 'Property':
            param = v['param'].get().strip()
            mode  = v.get('mode', tk.StringVar()).get() if 'mode' in v else 'Exact'
            val   = v['value'].get().strip()
            vmin  = v['vmin'].get().strip()
            vmax  = v['vmax'].get().strip()
            if not param:
                return None
            if mode == 'Exact':
                return f'{param} = {val}' if val else param
            if mode == 'Range':
                if not vmin or not vmax:
                    return None
                return f'{vmin} ≤ {param} ≤ {vmax}'
            if mode == 'Min':
                if not vmin:
                    return None
                return f'{param} ≥ {vmin}'
            if mode == 'Max':
                if not vmax:
                    return None
                return f'{param} ≤ {vmax}'
            return param
        if ctype == 'Electrical':
            kind  = v['kind'].get()
            mode  = v.get('mode', tk.StringVar()).get() if 'mode' in v else 'Exact'
            val   = v['value'].get().strip()
            vmin  = v['vmin'].get().strip() if 'vmin' in v else ''
            vmax  = v['vmax'].get().strip() if 'vmax' in v else ''
            unit  = v['unit'].get().strip()
            u     = f' {unit}' if unit else ''
            if mode == 'Exact':
                if not val:
                    return None
                return f'{kind} = {val}{u}'
            if mode == 'Range':
                if not vmin or not vmax:
                    return None
                return f'{vmin}{u} ≤ {kind} ≤ {vmax}{u}'
            if mode == 'Min':
                if not vmin:
                    return None
                return f'{kind} ≥ {vmin}{u}'
            if mode == 'Max':
                if not vmax:
                    return None
                return f'{kind} ≤ {vmax}{u}'
            return kind
        if ctype == 'Topology':
            return v['kind'].get()
        if ctype == 'Matching':
            # Matching uses the dedicated multiplicity add-button; not active.
            return None
        if ctype == 'Layout':
            # Layout uses dedicated add-buttons; this path is not active.
            return None
        return None

    def _cg_add_constraint(self, ctype):
        """Add a constraint of *ctype* to the currently selected group."""
        name = self._cg_selected_group()
        if name is None:
            messagebox.showwarning('No Group Selected',
                                   'Select a group in the tree first.')
            return
        cstr = self._cg_build_constraint_str(ctype)
        if not cstr:
            messagebox.showwarning('Incomplete Constraint',
                                   'Fill in the required fields before adding.')
            return
        gdata = self.constraint_groups[name]
        constraints = gdata.setdefault('constraints', {})
        clist = constraints.setdefault(ctype, [])
        ckey = self._cg_constraint_key(ctype, cstr)
        # Replace any existing constraint with the same subtype key
        clist[:] = [c for c in clist
                    if self._cg_constraint_key(ctype, c) != ckey]
        clist.append(cstr)
        self._cg_refresh()
        # Expand the matching sub-header in the tree
        self._cg_tree.item(self._cg_grp_iid(name), open=True)
        ct_iid = self._cg_ctype_iid(name, ctype)
        if self._cg_tree.exists(ct_iid):
            self._cg_tree.see(ct_iid)

    def _cg_owner(self, instance_name):
        """Return the group name that owns *instance_name*, or None."""
        for gname, gdata in self.constraint_groups.items():
            if instance_name in gdata.get('instances', []):
                return gname
        return None

    def _cg_add_instances(self):
        """Append currently selected schematic items to the active group.

        Filters candidates by the group's type (Devices / Ports / Nets).
        """
        name = self._cg_selected_group()
        if name is None:
            messagebox.showwarning('No Group Selected',
                                   'Select a constraints group first.')
            return
        gtype    = self.constraint_groups[name].get('group_type', 'Devices')
        existing = set(self.constraint_groups[name].get('instances', []))

        if gtype == 'Nets':
            # Collect net names from selected wires
            wires = list(self._multi_sel_wires)
            if self.selected_wire and self.selected_wire not in wires:
                wires.append(self.selected_wire)

            # Also collect net names from selected Port components
            port_comps = list(self._multi_sel_comps)
            if self.selected_component and self.selected_component not in port_comps:
                port_comps.append(self.selected_component)
            port_comps = [c for c in port_comps if c.comp_type == 'Port']

            if not wires and not port_comps:
                messagebox.showwarning('No Wires or Ports Selected',
                                       'Select one or more wires or port components first.')
                return
            new_names = []
            no_name   = []
            for w in wires:
                n = w.net_name.strip() if w.net_name else ''
                if not n:
                    no_name.append(w)
                    continue
                if n not in existing and n not in new_names:
                    new_names.append(n)
            for c in port_comps:
                n = (c.instance_name or '').strip()
                if not n:
                    continue
                if n not in existing and n not in new_names:
                    new_names.append(n)
            if no_name:
                messagebox.showwarning(
                    'Unnamed Nets',
                    f'{len(no_name)} selected wire(s) have no net name and were skipped.\n'
                    'Use the Label (L) command to name a net first.')
            if new_names:
                updated = list(existing) + new_names
                self._cg_commit_instances(name, updated)
            return

        # Devices or Ports — filter components by comp_type
        selected = list(self._multi_sel_comps)
        if self.selected_component and self.selected_component not in selected:
            selected.append(self.selected_component)

        if gtype == 'Devices':
            selected = [c for c in selected if c.comp_type != 'Port']
        elif gtype == 'Ports':
            selected = [c for c in selected if c.comp_type == 'Port']

        if not selected:
            kind = 'ports' if gtype == 'Ports' else 'devices (non-port components)'
            messagebox.showwarning('No Matching Selection',
                                   f'Select one or more {kind} on the schematic first.')
            return
        blocked   = []
        new_names = []
        for c in selected:
            if not c.instance_name:
                continue
            if c.instance_name in existing:
                continue
            owner = self._cg_owner(c.instance_name)
            if owner is None or owner == name:
                new_names.append(c.instance_name)
            else:
                blocked.append(f"{c.instance_name} (in '{owner}')")
        if blocked:
            messagebox.showwarning(
                'Instance Already Assigned',
                'The following instance(s) already belong to another group\n'
                'and were skipped:\n\n' + '\n'.join(blocked))
        if new_names:
            updated = list(existing) + new_names
            self._cg_commit_instances(name, updated)

    def _cg_init_sash(self):
        """Position the vertical sash so the constraint pane gets ~40 % height."""
        h = self._cg_vpaned.winfo_height()
        if h > 20:
            self._cg_vpaned.sash_place(0, 0, int(h * 0.60))
        else:
            # Window not yet mapped; retry after a short delay
            self.root.after(100, self._cg_init_sash)

    def _obj_init_sash(self):
        """Position the objects/properties sash at 50 % height."""
        if not hasattr(self, '_obj_vpaned') or self._obj_vpaned is None:
            return
        h = self._obj_vpaned.winfo_height()
        if h > 20:
            self._obj_vpaned.sash_place(0, 0, int(h * 0.50))
        else:
            self.root.after(100, self._obj_init_sash)

    def _cg_add(self):
        """Add a new constraint group using the name in the entry box."""
        name = self._cg_name_var.get().strip()
        if not name:
            return
        if name in self.constraint_groups:
            messagebox.showwarning('Duplicate Group',
                                   f"A group named '{name}' already exists.")
            return
        gtype = self._cg_group_type_var.get()
        self.constraint_groups[name] = {'instances': [], 'constraints': {},
                                        'group_type': gtype}
        self._cg_name_var.set('')
        self._cg_refresh()
        iid = self._cg_grp_iid(name)
        self._cg_tree.selection_set(iid)
        self._cg_tree.see(iid)

    def _cg_highlight_group(self):
        """Update highlighted sets from the selected group and redraw."""
        name = self._cg_selected_group()
        if name and name in self.constraint_groups:
            gdata = self.constraint_groups[name]
            gtype = gdata.get('group_type', 'Devices')
            insts = set(gdata.get('instances', []))
            if gtype == 'Nets':
                self._cg_highlighted_nets  = insts
                self._cg_highlighted_names = set()
            else:
                self._cg_highlighted_names = insts
                self._cg_highlighted_nets  = set()
        else:
            self._cg_highlighted_names = set()
            self._cg_highlighted_nets  = set()
        self.full_redraw()

    def _cg_clear_highlight(self):
        """Clear group highlighting and deselect in the treeview."""
        if not self._cg_highlighted_names and not self._cg_highlighted_nets:
            return
        self._cg_highlighted_names = set()
        self._cg_highlighted_nets  = set()
        if self._cg_tree is not None:
            self._cg_tree.selection_remove(self._cg_tree.selection())
        self.full_redraw()

    def _cg_rename_net(self, old_name, new_name):
        """Rename a net string across all Nets constraint groups.

        Called when a wire label is changed.  If *new_name* is empty the
        entry is simply removed (the wire no longer carries that label).
        """
        if not old_name or old_name == new_name:
            return
        changed = False
        for gdata in self.constraint_groups.values():
            if gdata.get('group_type') != 'Nets':
                continue
            insts = gdata.get('instances', [])
            if old_name not in insts:
                continue
            if new_name and new_name not in insts:
                insts[insts.index(old_name)] = new_name
            else:
                insts.remove(old_name)
            changed = True
        if old_name in self._cg_highlighted_nets:
            self._cg_highlighted_nets.discard(old_name)
            if new_name:
                self._cg_highlighted_nets.add(new_name)
        if changed:
            self._cg_refresh()

    def _cg_prune_missing_nets(self):
        """Remove net names from Nets groups that no longer exist on any wire.

        Called automatically from full_redraw so deletions are tracked.
        """
        present = {w.net_name for w in self.wires if w.net_name}
        changed = False
        for gdata in self.constraint_groups.values():
            if gdata.get('group_type') != 'Nets':
                continue
            insts    = gdata.get('instances', [])
            missing  = [n for n in insts if n not in present]
            for n in missing:
                insts.remove(n)
                changed = True
        if changed:
            stale = self._cg_highlighted_nets - present
            self._cg_highlighted_nets -= stale
            self._cg_refresh()

    def _cg_on_type_change(self, value):
        """Constraint-type OptionMenu changed — no-op (UI selection aid only)."""
        pass

    def _cg_rename_instance(self, old_name, new_name):
        """Rename an instance across all constraint groups."""
        if not old_name or old_name == new_name:
            return
        for gdata in self.constraint_groups.values():
            insts = gdata.get('instances', [])
            for i, v in enumerate(insts):
                if v == old_name:
                    insts[i] = new_name
        if old_name in self._cg_highlighted_names:
            self._cg_highlighted_names.discard(old_name)
            self._cg_highlighted_names.add(new_name)
        self._cg_refresh()

    def _cg_remove_instance(self, name):
        """Remove an instance from every constraint group (called on deletion)."""
        if not name:
            return
        changed = False
        for gdata in self.constraint_groups.values():
            insts = gdata.get('instances', [])
            if name in insts:
                insts.remove(name)
                changed = True
        if not changed:
            return
        self._cg_highlighted_names.discard(name)
        self._cg_refresh()

    def _cg_tree_right_click(self, event):
        """Show a context menu appropriate to the treeview item under the cursor."""
        tv = self._cg_tree
        iid = tv.identify_row(event.y)
        if not iid:
            return
        # Select the clicked item so it's clear what the menu acts on
        tv.selection_set(iid)

        menu = tk.Menu(self.root, tearoff=0)

        if iid.startswith(self._CG_PFX_GRP):
            # Top-level group node
            gname = iid[len(self._CG_PFX_GRP):]
            menu.add_command(label='Rename group…',
                             command=lambda n=gname: self._cg_rename_group_dialog(n))
            menu.add_separator()
            menu.add_command(label='Delete group',
                             command=lambda n=gname: self._cg_delete_by_name(n))

        elif iid.startswith(self._CG_PFX_IL):
            # Instance leaf  —  iid form:  gil::GroupName::InstName
            parts = iid[len(self._CG_PFX_IL):].split('::', 1)
            if len(parts) == 2:
                gname, inst = parts
                menu.add_command(
                    label=f'Remove \u201c{inst}\u201d from group',
                    command=lambda g=gname, i=inst: self._cg_remove_one_instance(g, i))

        elif iid.startswith(self._CG_PFX_CV):
            # Constraint-value leaf  —  iid form:  gcv::GroupName::ctype::idx
            rest  = iid[len(self._CG_PFX_CV):]
            parts = rest.split('::', 2)
            if len(parts) == 3:
                gname, ctype, idx_s = parts
                try:
                    idx = int(idx_s)
                except ValueError:
                    return
                menu.add_command(
                    label='Edit constraint\u2026',
                    command=lambda g=gname, t=ctype, i=idx:
                        self._cg_edit_constraint(g, t, i))
                menu.add_separator()
                menu.add_command(
                    label='Delete constraint',
                    command=lambda g=gname, t=ctype, i=idx:
                        self._cg_delete_constraint(g, t, i))
        else:
            return  # no menu for sub-headers

        menu.tk_popup(event.x_root, event.y_root)

    def _cg_rename_group_dialog(self, old_name):
        """Inline rename dialog for a constraint group."""
        dlg = tk.Toplevel(self.root)
        dlg.title('Rename Group')
        dlg.resizable(False, False)
        dlg.grab_set()
        dlg.transient(self.root)

        tk.Label(dlg, text='New name:', font=('Arial', 10)).grid(
            row=0, column=0, padx=12, pady=(14, 4), sticky=tk.W)
        var = tk.StringVar(value=old_name)
        entry = tk.Entry(dlg, textvariable=var, font=('Arial', 10), width=22)
        entry.grid(row=0, column=1, padx=(0, 12), pady=(14, 4))
        entry.select_range(0, tk.END)
        entry.focus_set()

        def do_rename():
            new_name = var.get().strip()
            if not new_name:
                return
            if new_name == old_name:
                dlg.destroy()
                return
            if new_name in self.constraint_groups:
                messagebox.showwarning('Duplicate Group',
                                       f"A group named \u2018{new_name}\u2019 already exists.",
                                       parent=dlg)
                return
            # Rebuild ordered dict preserving position
            new_groups = {}
            for k, v in self.constraint_groups.items():
                new_groups[new_name if k == old_name else k] = v
            self.constraint_groups = new_groups
            # Update highlight set if needed
            # (highlighted names are instance names, not group names — no change needed)
            self._cg_refresh()
            iid = self._cg_grp_iid(new_name)
            self._cg_tree.selection_set(iid)
            self._cg_tree.see(iid)
            dlg.destroy()

        btn_row = tk.Frame(dlg)
        btn_row.grid(row=1, column=0, columnspan=2, pady=(4, 12))
        tk.Button(btn_row, text='Rename', font=('Arial', 9),
                  bg='#C8E6C9', fg='#1B5E20',
                  command=do_rename).pack(side=tk.LEFT, padx=6)
        tk.Button(btn_row, text='Cancel', font=('Arial', 9),
                  command=dlg.destroy).pack(side=tk.LEFT)
        dlg.bind('<Return>', lambda e: do_rename())
        dlg.bind('<Escape>', lambda e: dlg.destroy())

        dlg.update_idletasks()
        rx, ry = self.root.winfo_rootx(), self.root.winfo_rooty()
        rw, rh = self.root.winfo_width(), self.root.winfo_height()
        dw, dh = dlg.winfo_width(), dlg.winfo_height()
        dlg.geometry(f'+{rx + (rw - dw)//2}+{ry + (rh - dh)//2}')

    # ── Constraint uniqueness key ─────────────────────────────────────────

    @staticmethod
    def _cg_constraint_key(ctype, cstr):
        """Return a subtype key for *cstr* within *ctype* used for uniqueness.

        Two constraints with the same (ctype, key) are considered the same
        subtype and the newer one replaces the older one.
        """
        import re as _re
        if ctype == 'Topology':
            return 'role'
        if ctype == 'Electrical':
            for k in ('gmoverid', 'vdsat_marg', 'Voltage', 'Current', 'Resistance'):
                if k in cstr:
                    return k
            return cstr.split()[0]
        if ctype == 'Property':
            # Range: 'vmin ≤ param ≤ vmax'  — param is middle token
            m = _re.search(r'\u2264\s*(\S+)\s*\u2264', cstr)
            if m:
                return m.group(1)
            return cstr.split()[0]  # Exact/Min/Max: param is first word
        # Matching / Layout: key is prefix before ':' when present
        if ':' in cstr:
            return cstr.split(':')[0].strip()
        # Multi-word keys without colon
        for kw in ('wire width', 'area match', 'voltage match'):
            if kw in cstr:
                return kw
        if 'area' in cstr:
            return 'area'
        return cstr.split()[0] if cstr.split() else cstr

    # ── Constraint delete / edit ──────────────────────────────────────────

    def _cg_delete_constraint(self, gname, ctype, idx):
        """Delete a single constraint by index (called from context menu)."""
        if gname not in self.constraint_groups:
            return
        gdata = self.constraint_groups[gname]
        clist = gdata.get('constraints', {}).get(ctype, [])
        if 0 <= idx < len(clist):
            del clist[idx]
        if not clist:
            gdata.get('constraints', {}).pop(ctype, None)
        self._cg_refresh()
        iid = self._cg_grp_iid(gname)
        if self._cg_tree.exists(iid):
            self._cg_tree.selection_set(iid)
            self._cg_tree.item(iid, open=True)

    def _cg_edit_constraint(self, gname, ctype, idx):
        """Pre-fill the appropriate tab for re-entry then delete the old constraint."""
        if gname not in self.constraint_groups:
            return
        gdata = self.constraint_groups[gname]
        clist = gdata.get('constraints', {}).get(ctype, [])
        if idx < 0 or idx >= len(clist):
            return
        cstr = clist[idx]
        # Select the group so context (type etc.) is correct
        iid = self._cg_grp_iid(gname)
        if self._cg_tree.exists(iid):
            self._cg_tree.selection_set(iid)
            self._cg_on_group_select()
        self._cg_populate_for_edit(ctype, cstr)
        # Remove the old constraint after pre-filling fields
        del clist[idx]
        if not clist:
            gdata.get('constraints', {}).pop(ctype, None)
        self._cg_refresh()
        if self._cg_tree.exists(iid):
            self._cg_tree.item(iid, open=True)

    def _cg_populate_for_edit(self, ctype, cstr):
        """Parse *cstr* and pre-populate the constraint-tab form fields."""
        _ELEC_UNITS = {'Voltage': 'V', 'Current': 'A',
                       'Resistance': '\u03a9', 'gmoverid': '', 'vdsat_marg': 'V'}

        def _split_vu(s):
            """Split 'value unit' string into (value, unit) tuple."""
            parts = s.strip().split()
            if len(parts) >= 2:
                return parts[0], parts[1]
            return (parts[0], '') if parts else ('', '')

        if ctype == 'Topology':
            v = self._cg_tab_vars.get('Topology', {})
            if 'kind' in v:
                v['kind'].set(cstr.strip())
            self._cg_switch_tab('Topology')
            return

        if ctype == 'Electrical':
            v = self._cg_tab_vars.get('Electrical', {})
            for k in self._ELEC_KINDS_DEVICES:
                if k in cstr:
                    if 'kind' in v:
                        v['kind'].set(k)
                    break
            if '\u2264' in cstr and cstr.index('\u2264') != cstr.rindex('\u2264'):
                # Range: 'vmin unit ≤ kind ≤ vmax unit'
                parts = cstr.split('\u2264')
                vmin_val = parts[0].strip().split()[0]
                vmax_val, unit_s = _split_vu(parts[2].strip())
                if 'mode'  in v: v['mode'].set('Range')
                if 'vmin'  in v: v['vmin'].set(vmin_val)
                if 'vmax'  in v: v['vmax'].set(vmax_val)
                if 'unit'  in v: v['unit'].set(unit_s)
            elif '\u2265' in cstr:
                right = cstr.split('\u2265', 1)[1].strip()
                vmin_s, unit_s = _split_vu(right)
                if 'mode'  in v: v['mode'].set('Min')
                if 'vmin'  in v: v['vmin'].set(vmin_s)
                if 'unit'  in v: v['unit'].set(unit_s)
            elif '\u2264' in cstr:
                right = cstr.split('\u2264', 1)[1].strip()
                vmax_s, unit_s = _split_vu(right)
                if 'mode'  in v: v['mode'].set('Max')
                if 'vmax'  in v: v['vmax'].set(vmax_s)
                if 'unit'  in v: v['unit'].set(unit_s)
            elif '=' in cstr:
                right = cstr.split('=', 1)[1].strip()
                val_s, unit_s = _split_vu(right)
                if 'mode'  in v: v['mode'].set('Exact')
                if 'value' in v: v['value'].set(val_s)
                if 'unit'  in v: v['unit'].set(unit_s)
            self._cg_switch_tab('Electrical')
            return

        if ctype == 'Property':
            import re as _re
            v = self._cg_tab_vars.get('Property', {})
            m = _re.search(r'\u2264\s*(\S+)\s*\u2264', cstr)
            if m:
                param = m.group(1)
                parts = cstr.split('\u2264')
                if 'param' in v: v['param'].set(param)
                if 'vmin'  in v: v['vmin'].set(parts[0].strip())
                if 'vmax'  in v: v['vmax'].set(parts[2].strip())
                if 'mode'  in v: v['mode'].set('Range')
            elif '\u2265' in cstr:
                left, right = cstr.split('\u2265', 1)
                if 'param' in v: v['param'].set(left.strip())
                if 'vmin'  in v: v['vmin'].set(right.strip())
                if 'mode'  in v: v['mode'].set('Min')
            elif '\u2264' in cstr:
                left, right = cstr.split('\u2264', 1)
                if 'param' in v: v['param'].set(left.strip())
                if 'vmax'  in v: v['vmax'].set(right.strip())
                if 'mode'  in v: v['mode'].set('Max')
            elif '=' in cstr:
                left, right = cstr.split('=', 1)
                if 'param' in v: v['param'].set(left.strip())
                if 'value' in v: v['value'].set(right.strip())
                if 'mode'  in v: v['mode'].set('Exact')
            else:
                if 'param' in v: v['param'].set(cstr.strip())
                if 'mode'  in v: v['mode'].set('Exact')
            self._cg_switch_tab('Property')
            return

        self._cg_switch_tab(ctype)
        if ctype not in ('Layout', 'Matching'):
            return

        # Determine group type for Layout sub-pane routing
        gname = self._cg_selected_group()
        gtype = 'Devices'
        if gname and gname in self.constraint_groups:
            gtype = self.constraint_groups[gname].get('group_type', 'Devices')

        def _set(attr, val):
            sv = getattr(self, attr, None)
            if sv is not None:
                sv.set(val)

        if ctype == 'Matching':
            # Multiplicity values are device-specific entries — skip pre-fill
            return

        # Layout
        if gtype == 'Devices':
            if cstr.startswith('style:'):
                _set('_cg_layout_style_var', cstr.split(':', 1)[1].strip())
            elif cstr.startswith('rows:'):
                _set('_cg_layout_rows_var', cstr.split(':', 1)[1].strip())
            elif cstr.startswith('cols:'):
                _set('_cg_layout_cols_var', cstr.split(':', 1)[1].strip())
            elif 'area' in cstr:
                if '=' in cstr:
                    right = cstr.split('=', 1)[1].strip()
                    val_s, unit_s = _split_vu(right)
                    _set('_cg_layout_area_mode_var', 'Exact')
                    _set('_cg_layout_area_val_var',  val_s)
                    _set('_cg_layout_area_unit_var', unit_s)
                elif '\u2264' in cstr and cstr.index('\u2264') != cstr.rindex('\u2264'):
                    parts = cstr.split('\u2264')
                    vmin_s = parts[0].strip().split()[0]
                    vmax_s, unit_s = _split_vu(parts[2].strip())
                    _set('_cg_layout_area_mode_var', 'Range')
                    _set('_cg_layout_area_min_var',  vmin_s)
                    _set('_cg_layout_area_max_var',  vmax_s)
                    _set('_cg_layout_area_unit_var', unit_s)
                elif '\u2265' in cstr:
                    val_s, unit_s = _split_vu(cstr.split('\u2265', 1)[1].strip())
                    _set('_cg_layout_area_mode_var', 'Min')
                    _set('_cg_layout_area_min_var',  val_s)
                    _set('_cg_layout_area_unit_var', unit_s)
                elif '\u2264' in cstr:
                    val_s, unit_s = _split_vu(cstr.split('\u2264', 1)[1].strip())
                    _set('_cg_layout_area_mode_var', 'Max')
                    _set('_cg_layout_area_max_var',  val_s)
                    _set('_cg_layout_area_unit_var', unit_s)

        elif gtype == 'Ports':
            if cstr.startswith('port location:'):
                _set('_cg_port_loc_var', cstr.split(':', 1)[1].strip())
            elif cstr.startswith('port size:'):
                for pair in cstr.split(':', 1)[1].strip().split():
                    k, _, pv = pair.partition('=')
                    if k == 'W': _set('_cg_port_width_var',  pv)
                    elif k == 'L': _set('_cg_port_length_var', pv)
            elif cstr.startswith('metal layer:'):
                _set('_cg_port_metal_var', cstr.split(':', 1)[1].strip())

        elif gtype == 'Nets':
            if cstr.startswith('metal layers:'):
                _set('_cg_nets_metal_var', cstr.split(':', 1)[1].strip())
            elif 'wire width' in cstr:
                if '=' in cstr:
                    val_s, unit_s = _split_vu(cstr.split('=', 1)[1].strip())
                    _set('_cg_nets_ww_mode_var', 'Exact')
                    _set('_cg_nets_ww_val_var',  val_s)
                    _set('_cg_nets_ww_unit_var', unit_s)
                elif '\u2264' in cstr and cstr.index('\u2264') != cstr.rindex('\u2264'):
                    parts = cstr.split('\u2264')
                    vmin_s = parts[0].strip().split()[0]
                    vmax_s, unit_s = _split_vu(parts[2].strip())
                    _set('_cg_nets_ww_mode_var', 'Range')
                    _set('_cg_nets_ww_min_var',  vmin_s)
                    _set('_cg_nets_ww_max_var',  vmax_s)
                    _set('_cg_nets_ww_unit_var', unit_s)
                elif '\u2265' in cstr:
                    val_s, unit_s = _split_vu(cstr.split('\u2265', 1)[1].strip())
                    _set('_cg_nets_ww_mode_var', 'Min')
                    _set('_cg_nets_ww_min_var',  val_s)
                    _set('_cg_nets_ww_unit_var', unit_s)
                elif '\u2264' in cstr:
                    val_s, unit_s = _split_vu(cstr.split('\u2264', 1)[1].strip())
                    _set('_cg_nets_ww_mode_var', 'Max')
                    _set('_cg_nets_ww_max_var',  val_s)
                    _set('_cg_nets_ww_unit_var', unit_s)
            elif cstr.startswith('shielding:'):
                parts = [p.strip() for p in cstr.split(':', 1)[1].split('|')]
                if parts:
                    _set('_cg_nets_sh_sides_var', parts[0])
                for p in parts[1:]:
                    k, _, pv = p.partition('=')
                    k = k.strip()
                    if k == 'top':    _set('_cg_nets_sh_top_var', pv.strip())
                    elif k == 'bottom': _set('_cg_nets_sh_bot_var', pv.strip())
                    elif k == 'net':    _set('_cg_nets_sh_net_var', pv.strip())

    def _cg_delete_by_name(self, name):
        """Delete a constraint group by name (called from context menu)."""
        if not messagebox.askyesno('Delete Group', f"Delete group \u2018{name}\u2019?"):
            return
        del self.constraint_groups[name]
        self._cg_highlighted_names = set()
        self._cg_highlighted_nets  = set()
        self._cg_refresh()
        self.full_redraw()

    def _cg_remove_one_instance(self, group_name, inst_name):
        """Remove a single instance from a group (called from context menu)."""
        if group_name not in self.constraint_groups:
            return
        insts = list(self.constraint_groups[group_name].get('instances', []))
        if inst_name in insts:
            insts.remove(inst_name)
            self._cg_commit_instances(group_name, insts)
            self._cg_highlighted_names.discard(inst_name)
            self.full_redraw()

    def _cg_delete(self):
        """Delete the currently selected constraint group."""
        name = self._cg_selected_group()
        if name is None:
            return
        self._cg_delete_by_name(name)

    # ═══════════════════════════════════════════════════ Objects Tree ════

    def _obj_tree_refresh(self):
        if not hasattr(self, '_obj_tree') or self._obj_tree is None:
            return
        tv = self._obj_tree
        self._obj_tree_updating = True
        try:
            open_cats = {iid for iid in tv.get_children() if tv.item(iid, 'open')}
            tv.delete(*tv.get_children())
            self._obj_tree_item_map = {}
            self._obj_tree_reverse_map = {}

            comps = [c for c in self.components if c.comp_type != 'Port']
            ports = [c for c in self.components if c.comp_type == 'Port']
            nets = sorted({w.net_name for w in self.wires if (w.net_name or '').strip()})

            cats = [
                ('components', 'Components', comps),
                ('ports', 'Ports', ports),
                ('nets', 'Nets', nets),
                ('wires', 'Wires', self.wires),
                ('text', 'Text', self.text_notes),
                ('annotations', 'Annotations', self.annotations),
            ]

            for key, label, data in cats:
                cat_iid = f'cat_{key}'
                tv.insert('', 'end', iid=cat_iid,
                          text=f'{label} ({len(data)})',
                          open=(cat_iid in open_cats), tags=('cat',))
                for idx, obj in enumerate(data):
                    iid = f'obj_{key}_{idx}'
                    if key == 'components':
                        if obj.comp_type == 'LibInst':
                            lib = obj.lib_name or '?'
                            cell = obj.cell_name or '?'
                            text = f"{obj.instance_name} ({lib} {cell})"
                        else:
                            text = f"{obj.instance_name} ({obj.comp_type})"
                        meta = ('component', obj)
                    elif key == 'ports':
                        text = f"{obj.instance_name}"
                        meta = ('port', obj)
                    elif key == 'nets':
                        text = str(obj)
                        meta = ('net', str(obj))
                    elif key == 'wires':
                        n = obj.net_name if (obj.net_name or '').strip() else '(unnamed)'
                        text = f"{n}: ({obj.x1:.0f},{obj.y1:.0f})-({obj.x2:.0f},{obj.y2:.0f})"
                        meta = ('wire', obj)
                    elif key == 'text':
                        snip = obj.text.replace('\n', ' ')
                        if len(snip) > 28:
                            snip = snip[:28] + '…'
                        text = snip or '(empty)'
                        meta = ('text', obj)
                    else:
                        text = f"{obj.kind}"
                        meta = ('annotation', obj)
                    tv.insert(cat_iid, 'end', iid=iid, text=text, tags=('item',))
                    self._obj_tree_item_map[iid] = meta
                    if meta[0] != 'net':
                        self._obj_tree_reverse_map[id(meta[1])] = iid
        finally:
            self._obj_tree_updating = False

        self._obj_tree_sync_selection()

    def _obj_tree_sync_selection(self):
        if not hasattr(self, '_obj_tree') or self._obj_tree is None:
            return
        tv = self._obj_tree
        sel_iid = None
        if self.selected_component is not None:
            sel_iid = self._obj_tree_reverse_map.get(id(self.selected_component))
        elif self.selected_wire is not None:
            sel_iid = self._obj_tree_reverse_map.get(id(self.selected_wire))
        elif self.selected_text_note is not None:
            sel_iid = self._obj_tree_reverse_map.get(id(self.selected_text_note))
        elif self.selected_annotation is not None:
            sel_iid = self._obj_tree_reverse_map.get(id(self.selected_annotation))

        self._obj_tree_updating = True
        try:
            if sel_iid and tv.exists(sel_iid):
                tv.selection_set(sel_iid)
                tv.see(sel_iid)
            else:
                tv.selection_remove(tv.selection())
        finally:
            self._obj_tree_updating = False

    def _obj_tree_select(self, event=None):
        if self._obj_tree_updating:
            return
        tv = self._obj_tree
        sel = tv.selection()
        if not sel:
            return
        iid = sel[0]
        if iid.startswith('cat_'):
            key = iid[len('cat_'):]
            self.deselect_all()

            if key == 'components':
                comps = [c for c in self.components if c.comp_type != 'Port']
                self._multi_sel_comps = list(comps)
                for c in comps:
                    c.selected = True
                    self.redraw_component(c)
                if comps:
                    self.show_multi_properties()
                    self.status_var.set(f"Selected {len(comps)} component(s)")
                else:
                    self.clear_properties()
                    self.status_var.set("No components to select")
                return

            if key == 'ports':
                ports = [c for c in self.components if c.comp_type == 'Port']
                self._multi_sel_comps = list(ports)
                for c in ports:
                    c.selected = True
                    self.redraw_component(c)
                if ports:
                    self.show_multi_properties()
                    self.status_var.set(f"Selected {len(ports)} port(s)")
                else:
                    self.clear_properties()
                    self.status_var.set("No ports to select")
                return

            if key == 'wires':
                wires = list(self.wires)
                self._multi_sel_wires = wires
                for w in wires:
                    w.selected = True
                    self.draw_wire(w)
                if wires:
                    self.show_multi_properties()
                    self.status_var.set(f"Selected {len(wires)} wire(s)")
                else:
                    self.clear_properties()
                    self.status_var.set("No wires to select")
                return

            if key == 'text':
                notes = list(self.text_notes)
                self._multi_sel_notes = notes
                for n in notes:
                    n.selected = True
                    self.draw_text_note(n)
                if notes:
                    self.show_multi_properties()
                    self.status_var.set(f"Selected {len(notes)} text note(s)")
                else:
                    self.clear_properties()
                    self.status_var.set("No text notes to select")
                return

            if key == 'nets':
                sel_wires = [w for w in self.wires if (w.net_name or '').strip()]
                sel_ports = [c for c in self.components if c.comp_type == 'Port']
                self._multi_sel_wires = list(sel_wires)
                self._multi_sel_comps = list(sel_ports)
                for w in sel_wires:
                    w.selected = True
                    self.draw_wire(w)
                for c in sel_ports:
                    c.selected = True
                    self.redraw_component(c)
                if sel_wires or sel_ports:
                    self.show_multi_properties()
                    self.status_var.set(
                        f"Selected nets: {len(sel_wires)} wire(s), {len(sel_ports)} port(s)")
                else:
                    self.clear_properties()
                    self.status_var.set("No named nets to select")
                return

            if key == 'annotations':
                anns = list(self.annotations)
                for a in anns:
                    a.selected = True
                    self.draw_annotation(a)
                if anns:
                    self.selected_annotation = anns[0]
                    self.status_var.set(f"Selected {len(anns)} annotation(s)")
                else:
                    self.clear_properties()
                    self.status_var.set("No annotations to select")
                return

            return

        meta = self._obj_tree_item_map.get(iid)
        if not meta:
            return
        kind, obj = meta

        self.deselect_all()
        if kind in ('component', 'port'):
            self.selected_component = obj
            obj.selected = True
            self.redraw_component(obj)
            self.show_properties(obj)
            self.status_var.set(f"Selected: {obj.instance_name} ({obj.comp_type})")
        elif kind == 'wire':
            self.selected_wire = obj
            obj.selected = True
            self.draw_wire(obj)
            self.show_wire_properties(obj)
            self.status_var.set(f"Wire selected  net: {obj.net_name or '(unnamed)'}")
        elif kind == 'text':
            self.selected_text_note = obj
            obj.selected = True
            self.draw_text_note(obj)
            self.show_text_note_properties(obj)
            self.status_var.set('Text note selected')
        elif kind == 'annotation':
            self.selected_annotation = obj
            obj.selected = True
            self.draw_annotation(obj)
            self.status_var.set('Annotation selected')
        elif kind == 'net':
            net_name = obj
            sel_wires = [w for w in self.wires if w.net_name == net_name]
            sel_ports = [c for c in self.components
                         if c.comp_type == 'Port' and c.instance_name == net_name]
            self._multi_sel_wires = list(sel_wires)
            self._multi_sel_comps = list(sel_ports)
            for w in sel_wires:
                w.selected = True
                self.draw_wire(w)
            for c in sel_ports:
                c.selected = True
                self.redraw_component(c)
            if sel_wires or sel_ports:
                self.show_multi_properties()
            self.status_var.set(f"Net selected: {net_name}")

    def _obj_tree_right_click(self, event):
        if not hasattr(self, '_obj_tree') or self._obj_tree is None:
            return
        tv = self._obj_tree
        iid = tv.identify_row(event.y)
        if not iid or iid.startswith('cat_'):
            return
        tv.selection_set(iid)
        self._obj_tree_select()

        meta = self._obj_tree_item_map.get(iid)
        if not meta:
            return
        kind, obj = meta
        menu = tk.Menu(tv, tearoff=0)

        if kind in ('component', 'port'):
            menu.add_command(label='Edit', command=lambda c=obj: self._edit_component_like_q(c))
            menu.add_command(label='Edit Color', command=lambda c=obj: self.edit_color_for_objects([c]))
            menu.add_command(label='Delete', command=self.delete_selected)
        elif kind == 'wire':
            menu.add_command(label='Edit', command=lambda w=obj: self.edit_wire_dialog(w))
            menu.add_command(label='Edit Color', command=lambda w=obj: self.edit_color_for_objects([w]))
            menu.add_command(label='Delete', command=self.delete_selected)
        elif kind == 'text':
            menu.add_command(label='Edit', command=lambda n=obj: self.show_text_note_properties(n))
            menu.add_command(label='Edit Color', command=lambda n=obj: self.edit_color_for_objects([n]))
            menu.add_command(label='Delete', command=self.delete_selected)
        elif kind == 'annotation':
            menu.add_command(label='Edit', command=self.open_annotation_dialog)
            menu.add_command(label='Edit Color', command=lambda a=obj: self.edit_color_for_objects([a]))
            menu.add_command(label='Delete', command=self.delete_selected)
        elif kind == 'net':
            net_name = obj

            def _edit_net():
                wire = next((w for w in self.wires if w.net_name == net_name), None)
                if wire is not None:
                    self.deselect_all()
                    self.selected_wire = wire
                    wire.selected = True
                    self.draw_wire(wire)
                    self.edit_wire_dialog(wire)

            def _delete_net():
                self.deselect_all()
                self._multi_sel_wires = [w for w in self.wires if w.net_name == net_name]
                for w in self._multi_sel_wires:
                    w.selected = True
                self.delete_selected()

            menu.add_command(label='Edit', command=_edit_net)
            menu.add_command(label='Delete', command=_delete_net)

        menu.tk_popup(event.x_root, event.y_root)

    def _edit_component_like_q(self, comp):
        """Match the behavior of pressing q over a component on canvas."""
        if comp.comp_type == 'LibInst':
            self.edit_lib_inst_dialog(comp)
        else:
            self.edit_component_dialog(comp)

    # ══════════════════════════════════════════════════════════ Bindings ════

    def setup_bindings(self):
        self.canvas.bind("<Button-1>",           self.on_click)
        self.canvas.bind("<B1-Motion>",           self.on_drag_motion)
        self.canvas.bind("<ButtonRelease-1>",     self.on_drag_release)
        self.canvas.bind("<Control-Button-1>",    self.on_ctrl_click_start)
        self.canvas.bind("<Control-B1-Motion>",   self.on_ctrl_drag_motion)
        self.canvas.bind("<Motion>",              self.on_motion)
        self.canvas.bind("<Button-3>",           self.on_right_press)
        self.canvas.bind("<B3-Motion>",          self.on_right_drag_motion)
        self.canvas.bind("<ButtonRelease-3>",    self.on_right_release)
        self.canvas.bind("<Double-Button-1>",    self.on_double_click)
        self.canvas.bind("<Control-MouseWheel>", self.on_ctrl_mousewheel)
        self.canvas.bind("<MouseWheel>",          self.on_mousewheel)  # canvas-direct (works when canvas has focus)
        self.canvas.bind("<Control-Button-4>",   lambda e: self._zoom_at(e, +1))
        self.canvas.bind("<Control-Button-5>",   lambda e: self._zoom_at(e, -1))
        self.canvas.bind("<Button-4>",           lambda e: self._zoom_at(e, +1))  # Linux scroll up
        self.canvas.bind("<Button-5>",           lambda e: self._zoom_at(e, -1))  # Linux scroll down
        self.canvas.bind("<ButtonPress-2>",      self.pan_start)
        self.canvas.bind("<B2-Motion>",          self.pan_move)

        # Track hover so single-key shortcuts only fire over the canvas
        self.canvas.bind("<Enter>", self._on_canvas_enter)
        self.canvas.bind("<Leave>", lambda e: setattr(self, '_canvas_hover', False))

        # Bind mouse-wheel at root level so macOS trackpad events are always
        # received regardless of canvas focus state.
        self.root.bind("<MouseWheel>",       self.on_mousewheel)
        self.root.bind("<Shift-MouseWheel>", lambda e: 'break')  # suppress horizontal trackpad swipe

        cs = self._cs   # shorthand for the canvas-hover guard

        self.root.bind("<s>",      cs(lambda e: self.select_tool('Select')))
        self.root.bind("<w>",      cs(lambda e: self.start_wire_tool()))
        self.root.bind("<p>",      cs(lambda e: self.prompt_port_and_place()))
        self.root.bind("<period>", cs(lambda e: self.place_junction_at_cursor()))
        self.root.bind("<r>",      cs(self.rotate_selected))
        self.root.bind("<v>",      cs(self.flip_vertical_selected))
        self.root.bind("<h>",      cs(self.flip_horizontal_selected))
        self.root.bind("<d>",      cs(self.delete_selected))
        self.root.bind("<Delete>",  cs(self.delete_selected))
        self.root.bind("<c>",      cs(self.duplicate_at_cursor))
        self.root.bind("<m>",      cs(self.start_move))
        self.root.bind("<u>",      cs(self.undo))
        self.root.bind("<U>",      cs(self.redo))
        self.root.bind("<l>",      cs(lambda e: self.label_selected_wire()))
        self.root.bind("<t>",      cs(lambda e: self.prompt_text_and_place()))
        self.root.bind("<N>",      cs(lambda e: self.prompt_text_and_place()))
        self.root.bind("<n>",      cs(lambda e: self.open_annotation_dialog()))
        self.root.bind("<q>",      cs(lambda e: self.edit_at_cursor()))
        self.root.bind("<i>",      cs(lambda e: self.open_add_instance_dialog()))
        self.root.bind("<space>",  cs(lambda e: self.create_pin_stubs_for_selected()))
        self.root.bind("<Escape>", cs(self.cancel_action))
        self.root.bind("<equal>",  cs(lambda e: self.zoom_in()))
        self.root.bind("<plus>",   cs(lambda e: self.zoom_in()))
        self.root.bind("<minus>",  cs(lambda e: self.zoom_out()))
        self.root.bind("<Control-s>",  lambda e: self.save_schematic())
        self.root.bind("<Control-S>",  lambda e: self.save_schematic_as())
        self.root.bind("<Control-o>",  lambda e: self.load_schematic())
        self.root.bind("<Control-c>",  lambda e: self.copy_to_cross_clipboard())
        self.root.bind("<Control-v>",  lambda e: self.paste_from_cross_clipboard())
        self.root.bind("<FocusIn>",    self._on_root_focus_in)
        # Arrow key panning
        self.root.bind("<Left>",  cs(lambda e: self.canvas.xview_scroll(-3, 'units')))
        self.root.bind("<Right>", cs(lambda e: self.canvas.xview_scroll( 3, 'units')))
        self.root.bind("<Up>",    cs(lambda e: self.canvas.yview_scroll(-3, 'units')))
        self.root.bind("<Down>",  cs(lambda e: self.canvas.yview_scroll( 3, 'units')))

    def _cs(self, fn):
        """Canvas-shortcut guard: wraps a key handler so it only fires
        when the cursor is hovering over the schematic canvas."""
        def _wrapper(e):
            if self._canvas_hover:
                fn(e)
        return _wrapper

    def edit_at_cursor(self):
        """Open the edit dialog for whichever item the cursor is over."""
        cx = self._cursor_x * self.zoom
        cy = -self._cursor_y * self.zoom
        wx, wy = self._cursor_x, self._cursor_y
        for comp in reversed(self.components):
            if self._hit_component(comp, cx, cy):
                if comp.comp_type == 'LibInst':
                    self.edit_lib_inst_dialog(comp)
                else:
                    self.edit_component_dialog(comp)
                return
        for wire in self.wires:
            if self._hit_wire(wire, cx, cy):
                self.edit_wire_dialog(wire)
                return
        for note in self.text_notes:
            if abs(note.x - wx) < 30 and abs(note.y - wy) < 20:
                self.show_text_note_properties(note)
                return

    def create_pin_stubs_for_selected(self, event=None):
        """Create 2-grid outward wire stubs with pin-name net labels."""
        comp = self._selected_instance_for_pin_stubs()
        if comp is None:
            self.status_var.set('Select one instance to create pin stubs.')
            return

        pin_specs = self._component_pin_specs(comp)
        if not pin_specs:
            self.status_var.set('Selected instance has no pin terminals.')
            return

        created = 0
        self._snapshot()
        step = int(2 * self.GRID_SIZE)
        for spec in pin_specs:
            name = str(spec.get('name', '')).strip()
            if not name:
                continue
            tx, ty = self.snap(*spec['terminal'])
            sx, sy = self._outward_world_axis_for_pin(comp, spec)
            ex, ey = self.snap(tx + sx * step, ty + sy * step)
            if (tx, ty) == (ex, ey):
                continue
            if self._wire_exists_between(tx, ty, ex, ey):
                continue
            w = Wire(tx, ty, ex, ey)
            w.net_name = name
            w.net_name_manual = True
            self.wires.append(w)
            created += 1

        if created:
            self._merge_colinear_wires()
            self.full_redraw()
            self.status_var.set(f'Created {created} pin stub(s) for {comp.instance_name}.')
        else:
            self._undo_stack.pop()
            self.status_var.set('No new pin stubs created.')

    def _selected_instance_for_pin_stubs(self):
        if self.selected_component and self.selected_component.comp_type != 'Port':
            return self.selected_component
        comps = [c for c in self._multi_sel_comps if c.comp_type != 'Port']
        if len(comps) == 1:
            return comps[0]
        return None

    def _component_pin_specs(self, comp):
        if comp.comp_type == 'LibInst':
            sym = comp.lib_sym_data
            if sym is None and comp.lib_name and comp.cell_name:
                sym = self._load_symbol_data(comp.lib_name,
                                             comp.cell_name,
                                             comp.view_name or 'symbol')
                if sym is not None:
                    comp.lib_sym_data = sym
            ports = (sym or {}).get('ports', [])
            specs = []
            for idx, t in enumerate(comp.terminals):
                p = ports[idx] if idx < len(ports) else {}
                pname = str(p.get('name', '')).strip() or f'PIN{idx + 1}'
                local = (float(p.get('x', 0)), float(p.get('y', 0))) if p else None
                specs.append({'name': pname, 'terminal': t, 'local': local})
            return specs

        pin_defs = {
            'NMOS': [('D', (0, -40)), ('S', (0, 40)), ('G', (-40, 0)), ('B', (0, 10))],
            'PMOS': [('D', (0, -40)), ('S', (0, 40)), ('G', (-40, 0)), ('B', (0, 10))],
            'Resistor': [('PIN1', (0, -40)), ('PIN2', (0, 40))],
            'Capacitor': [('PIN1', (0, -40)), ('PIN2', (0, 40))],
            'Inductor': [('PIN1', (0, -40)), ('PIN2', (0, 40))],
            'VSource': [('PIN1', (0, -40)), ('PIN2', (0, 40))],
            'ISource': [('PIN1', (0, -40)), ('PIN2', (0, 40))],
            'Diode': [('PIN1', (0, -40)), ('PIN2', (0, 40))],
        }
        defs = pin_defs.get(comp.comp_type, [])
        specs = []
        for pname, (lx, ly) in defs:
            wx, wy = comp.transform_point(lx, ly)
            specs.append({
                'name': pname,
                'terminal': self.snap(wx, wy),
                'local': (lx, ly),
            })
        return specs

    def _component_local_bounds(self, comp):
        if comp.comp_type == 'LibInst' and comp.lib_sym_data:
            b = comp.lib_sym_data.get('boundary', {})
            x1 = float(b.get('x1', -40)); y1 = float(b.get('y1', -40))
            x2 = float(b.get('x2', 40));  y2 = float(b.get('y2', 40))
            return min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2)
        if comp.comp_type in ('NMOS', 'PMOS'):
            return -40.0, -40.0, 0.0, 40.0
        return -20.0, -40.0, 20.0, 40.0

    def _local_vec_to_world_axis(self, comp, vx, vy):
        sx = -1 if comp.flip_h else 1
        sy = -1 if comp.flip_v else 1
        vx *= sx
        vy *= sy
        ang = math.radians(comp.rotation)
        cos_a = round(math.cos(ang))
        sin_a = round(math.sin(ang))
        wx = vx * cos_a - vy * sin_a
        wy = vx * sin_a + vy * cos_a
        if abs(wx) >= abs(wy):
            return (1 if wx >= 0 else -1), 0
        return 0, (1 if wy >= 0 else -1)

    def _outward_world_axis_for_pin(self, comp, spec):
        local = spec.get('local')
        if local is not None:
            lx, ly = local
            x1, y1, x2, y2 = self._component_local_bounds(comp)
            dists = [
                (abs(lx - x1), (-1, 0)),
                (abs(lx - x2), (1, 0)),
                (abs(ly - y1), (0, -1)),
                (abs(ly - y2), (0, 1)),
            ]
            dists.sort(key=lambda item: item[0])
            lvx, lvy = dists[0][1]
            return self._local_vec_to_world_axis(comp, lvx, lvy)

        tx, ty = spec['terminal']
        dx = tx - comp.x
        dy = ty - comp.y
        if abs(dx) >= abs(dy):
            return (1 if dx >= 0 else -1), 0
        return 0, (1 if dy >= 0 else -1)

    def _wire_exists_between(self, x1, y1, x2, y2):
        for w in self.wires:
            if (w.x1, w.y1, w.x2, w.y2) == (x1, y1, x2, y2):
                return True
            if (w.x1, w.y1, w.x2, w.y2) == (x2, y2, x1, y1):
                return True
        return False

    # ════════════════════════════════════════════════════════════ Zoom ════

    def _cursor_fake_event(self):
        """Return a SimpleNamespace with canvas-widget-relative x/y at the
        current cursor world position, suitable for passing to _zoom_at."""
        return types.SimpleNamespace(
            x=self._cursor_x * self.zoom - self.canvas.canvasx(0),
            y=-self._cursor_y * self.zoom - self.canvas.canvasy(0),
        )

    def zoom_in(self):
        self._zoom_at(self._cursor_fake_event(), +1)

    def zoom_out(self):
        self._zoom_at(self._cursor_fake_event(), -1)

    def zoom_fit(self):
        """Fit all schematic content in the viewport and center the view on it."""
        xs, ys = [], []
        for comp in self.components:
            xs.append(comp.x); ys.append(comp.y)
        for wire in self.wires:
            xs += [wire.x1, wire.x2]; ys += [wire.y1, wire.y2]
        for junc in self.junctions:
            xs.append(junc.x); ys.append(junc.y)
        for note in self.text_notes:
            xs.append(note.x); ys.append(note.y)

        if not xs:
            self.zoom_index = 5
            self._apply_zoom()
            return

        pad = 80  # world-unit padding around content
        xmin, xmax = min(xs) - pad, max(xs) + pad
        ymin, ymax = min(ys) - pad, max(ys) + pad
        cx_w = (xmin + xmax) / 2
        cy_w = (ymin + ymax) / 2
        bbox_w = xmax - xmin
        bbox_h = ymax - ymin

        vw = max(self.canvas.winfo_width(),  200)
        vh = max(self.canvas.winfo_height(), 200)

        # Pick the largest zoom level that fits the bounding box
        best_idx = 0
        for i, z in enumerate(self.ZOOM_LEVELS):
            if bbox_w * z <= vw and bbox_h * z <= vh:
                best_idx = i
        self.zoom_index = best_idx
        self._apply_zoom()

        # Scroll so the bbox centre is in the middle of the viewport
        z = self.zoom
        sr_x0, sr_w = -1000 * z, 4000 * z
        sr_y0, sr_h = -1000 * z, 4000 * z
        fx = (cx_w * z - vw / 2 - sr_x0) / sr_w
        fy = (-cy_w * z - vh / 2 - sr_y0) / sr_h
        self.canvas.xview_moveto(max(0.0, min(1.0, fx)))
        self.canvas.yview_moveto(max(0.0, min(1.0, fy)))

    def on_ctrl_mousewheel(self, event):
        if event.delta > 0:
            self._zoom_at(event, +1)
        else:
            self._zoom_at(event, -1)
        return 'break'

    # Threshold in macOS delta units before committing one zoom step.
    # macOS trackpad sends small deltas (~3-10 per event); 20 ≈ 3-6 events.
    _SCROLL_THRESHOLD = 20

    def on_mousewheel(self, event):
        """Two-finger trackpad zoom on macOS.
        Works whether fired from the canvas-level binding (canvas has focus)
        or the root-level fallback binding.
        Always converts via screen coords so event.x/y source doesn't matter."""
        # Root-level fallback: ignore if cursor is not over the canvas.
        if event.widget is not self.canvas:
            try:
                under = self.root.winfo_containing(event.x_root, event.y_root)
            except Exception:
                return
            if under is not self.canvas:
                return
        self._scroll_accum += event.delta
        if abs(self._scroll_accum) >= self._SCROLL_THRESHOLD:
            direction = +1 if self._scroll_accum > 0 else -1
            self._scroll_accum = 0
            # Use screen-root coords → canvas-local; works from any binding source.
            cx = event.x_root - self.canvas.winfo_rootx()
            cy = event.y_root - self.canvas.winfo_rooty()
            fake = types.SimpleNamespace(x=cx, y=cy)
            self._zoom_at(fake, direction)
        return 'break'

    def _zoom_at(self, event, direction):
        """Zoom in or out keeping the world point under event.x/y stationary."""
        cx = self.canvas.canvasx(event.x)
        cy = self.canvas.canvasy(event.y)
        old_zoom = self.zoom
        if direction > 0:
            if self.zoom_index >= len(self.ZOOM_LEVELS) - 1:
                return
            self.zoom_index += 1
        else:
            if self.zoom_index <= 0:
                return
            self.zoom_index -= 1
        new_zoom = self.ZOOM_LEVELS[self.zoom_index]
        self.zoom = new_zoom
        self.zoom_label.config(text=f"{int(new_zoom * 100)}%")
        # Update scrollregion to match new zoom scale
        z = new_zoom
        self.canvas.config(scrollregion=(-1000*z, -1000*z, 3000*z, 3000*z))
        self.full_redraw()
        # World point that was under the cursor
        wx = cx / old_zoom
        wy = -cy / old_zoom
        # After redraw, scroll so that same world point is under the cursor:
        # canvasx(0) = sr_x0 + f * sr_width
        # We want canvasx(event.x) = wx*new_zoom
        # => canvasx(0) = wx*new_zoom - event.x
        sr_x0 = -1000 * z;  sr_w = 4000 * z
        sr_y0 = -1000 * z;  sr_h = 4000 * z
        fx = (wx * z - event.x - sr_x0) / sr_w
        fy = (-wy * z - event.y - sr_y0) / sr_h
        self.canvas.xview_moveto(max(0.0, min(1.0, fx)))
        self.canvas.yview_moveto(max(0.0, min(1.0, fy)))

    def _apply_zoom(self):
        self.zoom = self.ZOOM_LEVELS[self.zoom_index]
        z = self.zoom
        self.zoom_label.config(text=f"{int(z * 100)}%")
        self.canvas.config(scrollregion=(-1000*z, -1000*z, 3000*z, 3000*z))
        self.full_redraw()

    def full_redraw(self):
        # canvas.delete("all") will remove all items including highlight overlays
        self._net_hover_items = []
        self._net_hover_wire  = None
        self._net_hover_port  = None
        self._propagate_net_names()
        self._merge_colinear_wires()
        self._propagate_net_names()  # re-run so merged wires get their names
        self.canvas.delete("all")
        self.draw_grid()
        for wire in self.wires:
            self.draw_wire(wire)
        for comp in self.components:
            self.draw_component(comp)
        self.draw_auto_junctions()
        self._prune_invalid_junctions()
        for junc in self.junctions:
            self.draw_junction(junc)
        for note in self.text_notes:
            self.draw_text_note(note)
        for ann in self.annotations:
            self.draw_annotation(ann)
        self._draw_cg_highlight_boxes()
        self._obj_tree_refresh()

    def _draw_cg_highlight_boxes(self):
        """Draw dashed bounding boxes around highlighted instances and net-ports."""
        PAD = 6
        name_to_comp = {c.instance_name: c for c in self.components if c.instance_name}

        def _box(comp):
            xs, ys = [], []
            for item in comp.canvas_items:
                try:
                    b = self.canvas.bbox(item)
                except Exception:
                    continue
                if b:
                    xs += [b[0], b[2]]
                    ys += [b[1], b[3]]
            if not xs:
                return
            self.canvas.create_rectangle(
                min(xs) - PAD, min(ys) - PAD,
                max(xs) + PAD, max(ys) + PAD,
                outline='#0055cc', width=2, dash=(8, 4), tags='cg_highlight')

        # Highlight component/port instances by name
        for inst_name in self._cg_highlighted_names:
            comp = name_to_comp.get(inst_name)
            if comp is not None:
                _box(comp)

        # Highlight Port components whose instance_name matches a highlighted net
        if self._cg_highlighted_nets:
            for comp in self.components:
                if comp.comp_type == 'Port' and comp.instance_name in self._cg_highlighted_nets:
                    _box(comp)

    # ═══════════════════════════════════════════════════════════════ Pan ════

    def _on_canvas_enter(self, event):
        """Track canvas hover; lift main window to foreground when a
        port or wire-label placement dialog is open.
        Also take keyboard/scroll focus so <MouseWheel> fires on the canvas."""
        self._canvas_hover = True
        self.canvas.focus_set()   # ensures macOS routes scroll events here
        if self._label_dlg is not None or self._port_dlg is not None:
            try:
                self.root.lift()
                self.root.focus_force()
            except tk.TclError:
                pass

    def pan_start(self, event):
        self.canvas.scan_mark(event.x, event.y)

    def pan_move(self, event):
        self.canvas.scan_dragto(event.x, event.y, gain=1)

    # ══════════════════════════════════════════════════════════════ Grid ════

    def draw_grid(self):
        self.canvas.delete("grid")
        z, g = self.zoom, self.GRID_SIZE
        # Scroll region bounds (canvas coords)
        cx0, cy0, cx1, cy1 = -1000 * z, -1000 * z, 3000 * z, 3000 * z
        gs = g * z  # grid step in canvas pixels
        # Vertical lines (constant canvas-x)
        ix = int(cx0 / gs) * gs
        while ix <= cx1:
            wx = ix / z  # world x
            col = '#c8c8c8' if round(wx / g) % 5 == 0 else '#e8e8e8'
            self.canvas.create_line(ix, cy0, ix, cy1, fill=col, tags="grid")
            ix += gs
        # Horizontal lines (constant canvas-y)
        iy = int(cy0 / gs) * gs
        while iy <= cy1:
            wy = -iy / z  # world y (positive-up)
            col = '#c8c8c8' if round(wy / g) % 5 == 0 else '#e8e8e8'
            self.canvas.create_line(cx0, iy, cx1, iy, fill=col, tags="grid")
            iy += gs
        self.canvas.tag_lower("grid")

    # ══════════════════════════════════════════════ Coordinate helpers ════

    def snap(self, x, y):
        g = self.GRID_SIZE / 2
        return round(x / g) * g, round(y / g) * g

    def event_world_snapped(self, event):
        cx = self.canvas.canvasx(event.x)
        cy = self.canvas.canvasy(event.y)
        return self.snap(cx / self.zoom, -cy / self.zoom)

    def w2c(self, wx, wy):
        return wx * self.zoom, -wy * self.zoom

    # ══════════════════════════════════════════════════════ Tool selection ════

    def start_wire_tool(self):
        """Switch to Wire mode; if cursor is on a terminal, wire interior, or wire
        endpoint (e.g. two wires meeting at 90°), begin drawing immediately."""
        x, y = self._cursor_x, self._cursor_y

        # ── Case 1: cursor is on the interior of one or more wires ─────────
        # place_junction handles splitting ALL wires whose interior passes
        # through (x,y), so X-crossings and unformalized T-junctions are both
        # covered in a single call.
        for wire in self.wires:
            if self._point_on_segment_interior(x, y, wire):
                self.place_junction(x, y)   # splits wire(s), may switch to Select
                self.select_tool('Wire')    # override back to wire mode
                self.drawing_wire = True
                self.wire_start   = (x, y)
                self.status_var.set(
                    f"Wire from junction ({x},{y}) – click next point; "
                    f"double-click to end")
                return

        # ── Case 2: cursor is at a wire endpoint (corner / T-node already
        #            formed, e.g. two wires meeting at 90°) ─────────────────
        # No new junction is needed — the wires already share this node.
        for wire in self.wires:
            if (wire.x1 == x and wire.y1 == y) or \
               (wire.x2 == x and wire.y2 == y):
                self.select_tool('Wire')
                self.drawing_wire = True
                self.wire_start   = (x, y)
                self.status_var.set(
                    f"Wire from node ({x},{y}) – click next point; "
                    f"double-click to end")
                return

        self.select_tool('Wire')
        if self._is_at_terminal(x, y):
            self.drawing_wire = True
            self.wire_start   = (x, y)
            self.status_var.set(
                f"Wire from terminal ({x},{y}) – click next point; "
                f"double-click to end")

    def select_tool(self, tool):
        for btn in self.tool_buttons.values():
            btn.config(relief=tk.RAISED, bg='#e0e0e0')
        self.current_tool = tool
        if tool in self.tool_buttons:
            self.tool_buttons[tool].config(relief=tk.SUNKEN, bg='#c0c0ff')

        self._clear_ghost()
        self.drawing_wire = False
        self.wire_start   = None
        if self.wire_preview:
            self.canvas.delete(self.wire_preview)
            self.wire_preview = None
        self.moving = False
        self._ann_start = None
        self._drag_annotation = None
        self._drag_ann_handle = None
        self._drag_ann_origin = None
        self._drag_ann_saved = False
        self.deselect_all()
        # Reset pending placement orientation each time the tool changes
        self._pending_rotation = 0
        self._pending_flip_h   = False
        self._pending_flip_v   = (tool == 'PMOS')

        msgs = {
            'Wire':     "Wire (w) – click start point",
            'Select':   "Select (s) – click a component or wire",
            'Port':     "Port (p) – click to place; double-click to edit",
            'Junction': "Junction (.) – click to place a junction dot",
            'Text':     "Text – click to place a text note",
            'Annotate': "Annotate (n) – click start and end points",
        }
        self.status_var.set(msgs.get(tool, f"Tool: {tool} – click to place"))

    # ════════════════════════════════════════════════════ Instance naming ════

    def get_next_instance_name(self, comp_type):
        if comp_type == 'Port':
            existing = {c.instance_name for c in self.components
                        if c.comp_type == 'Port'}
            n = 1
            while f"PORT{n}" in existing:
                n += 1
            return f"PORT{n}"

        prefix = self.PREFIX_MAP[comp_type]
        is_mos = comp_type in ('NMOS', 'PMOS')
        existing = {
            c.instance_name for c in self.components
            if (c.comp_type in ('NMOS', 'PMOS') if is_mos
                else c.comp_type == comp_type)
        }
        n = 1
        while f"{prefix}{n}" in existing:
            n += 1
        return f"{prefix}{n}"

    # ═══════════════════════════════════════════════════════ Event handlers ══

    def on_click(self, event):
        # Clear constraint-group highlight on any canvas interaction
        if self._cg_highlighted_names:
            self._cg_clear_highlight()

        # Commit a text-note move/copy started with 'm' or the context menu.
        # Must be checked BEFORE the state-reset block below.
        if self._drag_text_note is not None:
            x, y = self.event_world_snapped(event)
            note = self._drag_text_note
            self._snapshot()
            note.x = x
            note.y = y
            self._drag_text_note = None
            self._drag_active    = False
            self._clear_ghost()
            self.draw_text_note(note)
            self.status_var.set(f'Text note moved to ({x:.0f}, {y:.0f}).')
            return

        # Wire-label queue takes priority: if the label dialog is open and the
        # queue has items, consume the next label on any wire click, overriding
        # normal tool routing.
        if self._label_queue:
            cx_raw = self.canvas.canvasx(event.x)
            cy_raw = self.canvas.canvasy(event.y)
            hit_wire = None
            for w in self.wires:
                if self._hit_wire(w, cx_raw, cy_raw, thr=10):
                    hit_wire = w
                    break
            if hit_wire is not None:
                # ── Conflict checks ────────────────────────────────────────
                net_map    = self._build_net_map()
                w_pt       = self.snap(hit_wire.x1, hit_wire.y1)
                target_net = net_map.get(w_pt)

                # Check 1: a Port already names this net → reject label.
                port_names = {c.instance_name for c in self.components
                              if c.comp_type == 'Port' and c.instance_name}
                if target_net and target_net in port_names:
                    self.status_var.set(
                        f"Cannot label: port '{target_net}' already names this net.")
                    return

                # Check 2: other wires on this net already carry manual labels.
                existing_labels: set = set()
                if target_net:
                    for w in self.wires:
                        if w is hit_wire:
                            continue
                        if w.net_name_manual and w.net_name:
                            wp = self.snap(w.x1, w.y1)
                            if net_map.get(wp) == target_net:
                                existing_labels.add(w.net_name)

                new_label = self._label_queue[0]   # peek – don't pop yet
                if existing_labels:
                    choices = sorted(existing_labels)
                    if new_label not in existing_labels:
                        choices.append(new_label)
                    chosen = self._pick_net_label(choices, new_label)
                    if chosen is None:
                        return   # user cancelled – keep queue intact
                    self._label_queue.pop(0)        # consume now
                    name = chosen
                else:
                    name = self._label_queue.pop(0)

                # ── Apply ──────────────────────────────────────────────────
                self._snapshot()
                # Remove conflicting manual labels from other wires on this net,
                # then place the chosen label only on hit_wire.
                for w in self.wires:
                    if w is hit_wire:
                        continue
                    if not w.net_name_manual or not w.net_name:
                        continue
                    wp = self.snap(w.x1, w.y1)
                    if net_map.get(wp) == target_net and w.net_name != name:
                        self._cg_rename_net(w.net_name, '')
                        w.net_name        = ''
                        w.net_name_manual = False
                old_name = hit_wire.net_name
                hit_wire.net_name        = name
                hit_wire.net_name_manual = True
                if old_name != name:
                    self._cg_rename_net(old_name, name)
                self.full_redraw()
                self.selected_wire = hit_wire
                self.show_wire_properties(hit_wire)
                if self._label_dlg_refresh:
                    try:
                        self._label_dlg_refresh()
                    except tk.TclError:
                        self._label_dlg = None
                        self._label_dlg_refresh = None
                self.status_var.set(
                    f"Applied '{name}'." +
                    (f"  Next: '{self._label_queue[0]}'" if self._label_queue
                     else "  Queue empty."))
                return

        # Always record press position for drag detection
        self._press_cx         = self.canvas.canvasx(event.x)
        self._press_cy         = self.canvas.canvasy(event.y)
        self._drag_comp        = None
        self._drag_annotation  = None
        self._drag_active      = False
        self._drag_comp_connect = bool(event.state & 0x1)  # Shift held

        x, y = self.event_world_snapped(event)
        # Don't clobber the m-key wire-move anchor – _commit_wire_drag needs it
        if not self._wire_moving:
            self._press_wx, self._press_wy = x, y

        # If a multi-selection exists and the click lands inside its bbox,
        # arm the group drag without deselecting (tag bindings will also fire
        # but are guarded to preserve the selection).
        if (self._multi_sel_comps or self._multi_sel_wires or self._multi_sel_notes or self._multi_sel_juncs) and \
                self.current_tool in (None, 'Select') and not self._multi_moving:
            bbox = self._multi_sel_bbox()
            if bbox:
                bx0, by0, bx1, by1 = bbox
                if bx0 <= x <= bx1 and by0 <= y <= by1:
                    self._multi_drag_anchor = (x, y)
                    self._multi_drag_active = False
                    return  # tag bindings will re-arm the anchor; that's fine

        # Commit floating wire copy if one is in progress
        if self._copy_wire_in_progress and self._copy_wire_pending is not None:
            self._place_copy_wire(x, y)
            return

        # Commit a multi-move if in progress
        if self._multi_moving:
            self._commit_multi_move(x, y)
            return

        # Commit a wire move started with the m key
        if self._wire_moving and self._drag_wire is not None:
            self._commit_wire_drag(x, y)
            self._clear_wire_drag_ghost()
            self._drag_wire        = None
            self._drag_wire_origin = None
            self._drag_active      = False
            self._wire_moving      = False
            return

        if self.moving and self.selected_component:
            # snapshot was already taken before the copy was created;
            # for plain (non-copy) moves we still need one here.
            was_copy = self._copy_in_progress
            if not self._copy_in_progress:
                self._snapshot()
            self.selected_component.x = x
            self.selected_component.y = y
            self.moving = False
            self._copy_in_progress = False
            self._clear_ghost()
            self.redraw_component(self.selected_component)
            self.draw_auto_junctions()
            if was_copy:
                self._clear_cross_clipboard()
            self.status_var.set(
                f"Placed {self.selected_component.instance_name}")
            return

        if self.current_tool == 'Wire':
            self.handle_wire_click(x, y)
        elif self.current_tool == 'Junction':
            self.place_junction(x, y)
        elif self.current_tool == 'Text':
            self.place_text_note(x, y)
        elif self.current_tool == 'Annotate':
            self._handle_annotate_click(x, y)
        elif self.current_tool in ('Select', None):
            self.handle_select_click(
                self.canvas.canvasx(event.x),
                self.canvas.canvasy(event.y))
        elif self.current_tool in self.COMPONENT_TYPES:
            self.place_component(self.current_tool, x, y)
        elif self.current_tool == 'LibInst':
            self._place_lib_component(x, y)

    def on_motion(self, event):
        x, y = self.event_world_snapped(event)
        self._cursor_x, self._cursor_y = x, y
        self.status_var.set(
            f"Tool: {self.current_tool or 'None'}  |  ({x}, {y})")

        # Net hover highlight – find which wire or port (if any) is under cursor
        if self._net_highlight_enabled:
            cx_raw = self.canvas.canvasx(event.x)
            cy_raw = self.canvas.canvasy(event.y)
            hovered_wire = None
            for w in self.wires:
                if self._hit_wire(w, cx_raw, cy_raw, thr=8):
                    hovered_wire = w
                    break
            hovered_port = None
            if hovered_wire is None:
                for comp in self.components:
                    if comp.comp_type == 'Port' and self._hit_component(
                            comp, cx_raw, cy_raw):
                        hovered_port = comp
                        break
            if hovered_wire is not None:
                if hovered_wire is not self._net_hover_wire or \
                        self._net_hover_port is not None:
                    self._net_hover_port = None
                    self._apply_net_highlight(hovered_wire)
            elif hovered_port is not None:
                if hovered_port is not self._net_hover_port:
                    # Find a wire on this port's net to use as seed
                    seed = None
                    pname = hovered_port.instance_name
                    if pname:
                        for w in self.wires:
                            if w.net_name == pname:
                                seed = w
                                break
                    if seed is None:
                        pts = {(tx, ty) for tx, ty in hovered_port.terminals}
                        for w in self.wires:
                            if (w.x1, w.y1) in pts or (w.x2, w.y2) in pts:
                                seed = w
                                break
                    self._net_hover_port = hovered_port
                    if seed is not None:
                        self._apply_net_highlight(seed)
                    else:
                        self._clear_net_highlight()
                        self._net_hover_port = hovered_port
            else:
                self._net_hover_port = None
                self._clear_net_highlight()
        elif self._net_hover_wire is not None or self._net_hover_port is not None:
            self._clear_net_highlight()

        if self.current_tool in self.COMPONENT_TYPES and not self.moving:
            kw = dict(rotation=self._pending_rotation,
                      flip_h=self._pending_flip_h,
                      flip_v=self._pending_flip_v)
            if self.current_tool == 'Port':
                kw['port_direction'] = self._pending_port_direction
                if self._port_queue:
                    kw['instance_name'] = self._port_queue[0]
            self._draw_ghost(self.current_tool, x, y, **kw)

        if self.current_tool == 'LibInst' and self._pending_sym_data and not self.moving:
            self._draw_lib_ghost(self._pending_sym_data,
                                  self._pending_lib_name,
                                  self._pending_cell_name,
                                  x, y,
                                  rotation=self._pending_rotation,
                                  flip_h=self._pending_flip_h,
                                  flip_v=self._pending_flip_v)

        if self.current_tool == 'Junction':
            self._draw_junction_ghost(x, y)

        if self.current_tool == 'Text' and self._pending_text_content:
            self._draw_text_ghost(x, y)

        if self.current_tool == 'Annotate' and self._ann_start is not None:
            ax, ay = self._ann_start
            self._draw_annotation_ghost(
                self._ann_pending_kind, ax, ay, x, y,
                dashed=self._ann_pending_dashed)

        if self._label_queue:
            self._draw_wire_label_ghost(x, y)

        if self.moving and self.selected_component:
            c = self.selected_component
            if c.comp_type == 'LibInst':
                sym_data = c.lib_sym_data
                if sym_data is None and c.lib_name and c.cell_name:
                    sym_data = self._load_symbol_data(
                        c.lib_name, c.cell_name, c.view_name or 'symbol')
                    if sym_data:
                        c.lib_sym_data = sym_data  # cache for future moves
                self._draw_lib_ghost(sym_data, c.lib_name, c.cell_name,
                                     x, y,
                                     rotation=c.rotation,
                                     flip_h=c.flip_h, flip_v=c.flip_v)
            else:
                self._draw_ghost(c.comp_type, x, y,
                                 rotation=c.rotation,
                                 flip_h=c.flip_h, flip_v=c.flip_v,
                                 port_direction=c.port_direction)

        # Text note floating ghost (m-key move or context-menu copy)
        if self._drag_text_note is not None:
            note = self._drag_text_note
            self._clear_ghost()
            z  = self.zoom
            fs = max(7, int(note.font_size * z))
            ff = ('Arial', fs, 'bold') if note.font_bold else ('Arial', fs)
            itm = self.canvas.create_text(
                x * z, -y * z, text=note.text,
                font=ff, fill='#4444cc', anchor=tk.W,
                tags='ghost')
            self.ghost_items.append(itm)

        if self.drawing_wire and self.wire_start:
            if self.wire_preview:
                self.canvas.delete(self.wire_preview)
            x1, y1 = self.wire_start
            cx1, cy1 = self.w2c(x1, y1)
            cx2, cy2 = self.w2c(x, y)
            self.wire_preview = self.canvas.create_line(
                cx1, cy1, cx2, cy2,
                fill='gray', width=max(1, 2 * self.zoom), dash=(4, 4))

        # Wire drag preview
        if self._drag_wire is not None and self._drag_active:
            self._draw_wire_drag_ghost(x, y)

        # Wire endpoint stretch preview
        if self._stretch_wire is not None and self._stretch_active:
            self._clear_stretch_ghost()
            w  = self._stretch_wire
            z  = self.zoom
            # Fixed end and moving end
            if self._stretch_endpt == 1:
                fx, fy, mx, my = w.x2, w.y2, x, y
            else:
                fx, fy, mx, my = w.x1, w.y1, x, y
            itm = self.canvas.create_line(
                fx * z, -fy * z, mx * z, -my * z,
                fill='#4444cc', width=max(1, 2 * z), dash=(4, 4),
                tags='stretch_ghost')
            self._stretch_ghost.append(itm)

        # Floating wire copy ghost
        if self._copy_wire_in_progress and self._copy_wire_pending is not None:
            self._clear_ghost()
            dx1, dy1, dx2, dy2 = self._copy_wire_offsets
            lx1, ly1 = x + dx1, y + dy1
            lx2, ly2 = x + dx2, y + dy2
            cx1, cy1 = lx1 * self.zoom, -ly1 * self.zoom
            cx2, cy2 = lx2 * self.zoom, -ly2 * self.zoom
            itm = self.canvas.create_line(
                cx1, cy1, cx2, cy2,
                fill='#4444cc', width=max(1, 2 * self.zoom),
                dash=(4, 4), tags='ghost')
            self.ghost_items.append(itm)

        # Multi-move preview: render actual component shapes + wires as ghosts
        if self._multi_moving and self._multi_move_anchor:
            ax, ay = self._multi_move_anchor
            dx, dy = x - ax, y - ay
            self._draw_multi_ghost(dx, dy)

    def on_drag_motion(self, event):
        """B1-Motion: drag a component/multi-selection, or draw a rubber-band rect."""
        cx = self.canvas.canvasx(event.x)
        cy = self.canvas.canvasy(event.y)

        # Plain-drag rubber-band selection (started on empty canvas space)
        if self._sel_rect_start is not None and self._drag_comp is None \
                and self._drag_wire is None and self._stretch_wire is None \
                and self._multi_drag_anchor is None:
            dist = math.hypot(cx - self._press_cx, cy - self._press_cy)
            if dist >= 4:
                self._sel_rect_end = (cx, cy)
                x0, y0 = self._sel_rect_start
                if self._sel_rect_item:
                    self.canvas.delete(self._sel_rect_item)
                self._sel_rect_item = self.canvas.create_rectangle(
                    x0, y0, cx, cy,
                    outline='#0044cc', dash=(4, 4), width=1, tags='sel_rect')
            return

        # Multi-selection drag
        if self._multi_drag_anchor is not None:
            if not self._multi_drag_active:
                dist = math.hypot(cx - self._press_cx, cy - self._press_cy)
                if dist < 6:
                    return
                self._multi_drag_active = True
                self._multi_moving      = True
                self._multi_move_anchor = self._multi_drag_anchor
            # Draw actual ghost shapes directly here
            x, y = self.snap(cx / self.zoom, -cy / self.zoom)
            ax, ay = self._multi_move_anchor
            self._draw_multi_ghost(x - ax, y - ay)
            return

        # Wire drag – draw ghost directly so it shows even during B1 drag
        if self._drag_wire is not None:
            if not self._drag_active:
                dist = math.hypot(cx - self._press_cx, cy - self._press_cy)
                if dist < 6:
                    return
                self._drag_active = True
            x, y = self.snap(cx / self.zoom, -cy / self.zoom)
            self._draw_wire_drag_ghost(x, y)
            return

        # Wire endpoint stretch – draw ghost directly
        if self._stretch_wire is not None:
            if not self._stretch_active:
                dist = math.hypot(cx - self._press_cx, cy - self._press_cy)
                if dist < 6:
                    return
                self._stretch_active = True
            x, y = self.snap(cx / self.zoom, -cy / self.zoom)
            self._clear_stretch_ghost()
            w = self._stretch_wire
            z = self.zoom
            fx, fy = (w.x2, w.y2) if self._stretch_endpt == 1 else (w.x1, w.y1)
            itm = self.canvas.create_line(
                fx * z, -fy * z, x * z, -y * z,
                fill='#4444cc', width=max(1, 2 * z), dash=(4, 4),
                tags='stretch_ghost')
            self._stretch_ghost.append(itm)
            return

        # Text note drag – draw ghost directly
        if self._drag_text_note is not None:
            if not self._drag_active:
                dist = math.hypot(cx - self._press_cx, cy - self._press_cy)
                if dist < 6:
                    return
                self._drag_active = True
            x, y = self.snap(cx / self.zoom, -cy / self.zoom)
            note = self._drag_text_note
            nx = note.x + (x - self._press_wx)
            ny = note.y + (y - self._press_wy)
            self._clear_ghost()
            z  = self.zoom
            fs = max(7, int(note.font_size * z))
            ff = ('Arial', fs, 'bold') if note.font_bold else ('Arial', fs)
            itm = self.canvas.create_text(
                nx * z, -ny * z, text=note.text,
                font=ff, fill='#4444cc', anchor=tk.W,
                tags='ghost')
            self.ghost_items.append(itm)
            return

        # Annotation drag/edit
        if self._drag_annotation is not None:
            if not self._drag_active:
                dist = math.hypot(cx - self._press_cx, cy - self._press_cy)
                if dist < 4:
                    return
                self._drag_active = True
            x, y = self.snap(cx / self.zoom, -cy / self.zoom)
            ann = self._drag_annotation
            if not self._drag_ann_saved:
                self._snapshot()
                self._drag_ann_saved = True
            if self._drag_ann_handle == 'move' and self._drag_ann_origin is not None:
                ox1, oy1, ox2, oy2 = self._drag_ann_origin
                dx = x - self._press_wx
                dy = y - self._press_wy
                ann.x1 = ox1 + dx; ann.y1 = oy1 + dy
                ann.x2 = ox2 + dx; ann.y2 = oy2 + dy
            elif self._drag_ann_handle == 'p1':
                ann.x1 = x; ann.y1 = y
            elif self._drag_ann_handle == 'p2':
                ann.x2 = x; ann.y2 = y
            elif self._drag_ann_handle == 'c1':
                ann.x1 = x; ann.y1 = y
            elif self._drag_ann_handle == 'c2':
                ann.x2 = x; ann.y1 = y
            elif self._drag_ann_handle == 'c3':
                ann.x1 = x; ann.y2 = y
            elif self._drag_ann_handle == 'c4':
                ann.x2 = x; ann.y2 = y
            self.draw_annotation(ann)
            return

        # Wire label drag – show ghost label following cursor
        if self._drag_wire_label is not None:
            if not self._drag_active:
                dist = math.hypot(cx - self._press_cx, cy - self._press_cy)
                if dist < 4:
                    return
                self._drag_active = True
            wire = self._drag_wire_label
            z = self.zoom
            is_vert = (wire.x1 == wire.x2)
            if wire.label_item:
                self.canvas.delete(wire.label_item)
                wire.label_item = None
            self._clear_ghost()
            fs = max(6, int(8 * z))
            itm = self.canvas.create_text(
                cx, cy, text=wire.net_name, angle=(90 if is_vert else 0),
                font=('Arial', fs), fill='#4444cc', tags='ghost')
            self.ghost_items.append(itm)
            return

        if self._drag_comp is None or self.current_tool not in (None, 'Select'):
            return
        if not self._drag_active:
            dist = math.hypot(cx - self._press_cx, cy - self._press_cy)
            if dist < 6:   # pixel threshold before drag begins
                return
            self._drag_active = True
        # Show ghost at snapped world position
        x, y = self.event_world_snapped(event)
        c = self._drag_comp
        if c.comp_type == 'LibInst':
            sym_data = c.lib_sym_data
            if sym_data is None and c.lib_name and c.cell_name:
                sym_data = self._load_symbol_data(
                    c.lib_name, c.cell_name, c.view_name or 'symbol')
                if sym_data:
                    c.lib_sym_data = sym_data
            self._draw_lib_ghost(sym_data, c.lib_name, c.cell_name,
                                 x, y,
                                 rotation=c.rotation,
                                 flip_h=c.flip_h, flip_v=c.flip_v)
        else:
            self._draw_ghost(c.comp_type, x, y,
                             rotation=c.rotation,
                             flip_h=c.flip_h, flip_v=c.flip_v,
                             port_direction=c.port_direction)

    # ══════════════════════════════════════ Multi-selection rubber-band ════

    def on_ctrl_click_start(self, event):
        """Ctrl+click: toggle item in/out of multi-selection, or start additive rubber-band."""
        if self._multi_moving:
            x, y = self.event_world_snapped(event)
            self._commit_multi_move(x, y)
            return 'break'
        cx = self.canvas.canvasx(event.x)
        cy = self.canvas.canvasy(event.y)
        # Toggle component under cursor
        for comp in reversed(self.components):
            if self._hit_component(comp, cx, cy):
                self._ctrl_toggle_comp(comp)
                return 'break'
        # Toggle junction under cursor
        for junc in self.junctions:
            if self._hit_junction(junc, cx, cy):
                self._ctrl_toggle_junction(junc)
                return 'break'
        # Toggle wire under cursor
        for wire in self.wires:
            if self._hit_wire(wire, cx, cy):
                self._ctrl_toggle_wire(wire)
                return 'break'
        # Nothing hit — start an ADDITIVE rubber-band (keeps existing selection)
        self._absorb_single_selection()
        self._sel_rect_additive = True
        self._sel_rect_start = (cx, cy)
        if self._sel_rect_item:
            self.canvas.delete(self._sel_rect_item)
            self._sel_rect_item = None
        return 'break'

    def _absorb_single_selection(self):
        """Move the current single selected_component/wire into multi-sel."""
        if self.selected_component and \
                self.selected_component not in self._multi_sel_comps:
            self._multi_sel_comps.append(self.selected_component)
            self.selected_component = None
        if self.selected_wire and \
                self.selected_wire not in self._multi_sel_wires:
            self._multi_sel_wires.append(self.selected_wire)
            self.selected_wire = None
        if self.selected_text_note and \
                self.selected_text_note not in self._multi_sel_notes:
            self._multi_sel_notes.append(self.selected_text_note)
            self.selected_text_note = None
        if self.selected_junction and \
                self.selected_junction not in self._multi_sel_juncs:
            self._multi_sel_juncs.append(self.selected_junction)
            self.selected_junction = None

    def _ctrl_toggle_comp(self, comp):
        """Toggle a component's presence in the multi-selection."""
        self._absorb_single_selection()
        if comp in self._multi_sel_comps:
            self._multi_sel_comps.remove(comp)
            comp.selected = False
            self.redraw_component(comp)
        else:
            self._multi_sel_comps.append(comp)
            comp.selected = True
            self.redraw_component(comp)
        self._update_multi_sel_status()

    def _ctrl_toggle_wire(self, wire):
        """Toggle a wire's presence in the multi-selection."""
        self._absorb_single_selection()
        if wire in self._multi_sel_wires:
            self._multi_sel_wires.remove(wire)
            wire.selected = False
            self.draw_wire(wire)
        else:
            self._multi_sel_wires.append(wire)
            wire.selected = True
            self.draw_wire(wire)
        self._update_multi_sel_status()

    def _ctrl_toggle_junction(self, junc):
        """Toggle a junction's presence in the multi-selection."""
        self._absorb_single_selection()
        if junc in self._multi_sel_juncs:
            self._multi_sel_juncs.remove(junc)
            junc.selected = False
            self.draw_junction(junc)
        else:
            self._multi_sel_juncs.append(junc)
            junc.selected = True
            self.draw_junction(junc)
        self._update_multi_sel_status()

    def _update_multi_sel_status(self):
        """Refresh the status bar and properties panel after any multi-sel change."""
        n = (len(self._multi_sel_comps) + len(self._multi_sel_wires) +
             len(self._multi_sel_notes) + len(self._multi_sel_juncs))
        if n == 0:
            self.clear_properties()
            self.status_var.set("No selection.")
            return
        self.status_var.set(
            f"{n} item(s) selected  –  d=delete  m=move  c=copy")
        self.show_multi_properties()

    def on_ctrl_drag_motion(self, event):
        """Update the rubber-band rectangle as the mouse moves."""
        if self._sel_rect_start is None:
            return
        cx = self.canvas.canvasx(event.x)
        cy = self.canvas.canvasy(event.y)
        self._sel_rect_end = (cx, cy)   # store for _finish_rect_selection
        x0, y0 = self._sel_rect_start
        if self._sel_rect_item:
            self.canvas.delete(self._sel_rect_item)
        self._sel_rect_item = self.canvas.create_rectangle(
            x0, y0, cx, cy,
            outline='#0044cc', dash=(4, 4), width=1, tags='sel_rect')

    def _finish_rect_selection(self):
        """Collect all components/wires within the rubber-band rect.
        Additive mode (Ctrl+drag): keeps existing selection and adds new items.
        Replacement mode (plain drag): clears existing selection first."""
        if self._sel_rect_item:
            self.canvas.delete(self._sel_rect_item)
            self._sel_rect_item = None
        if self._sel_rect_start is None:
            return
        x0c, y0c = self._sel_rect_start
        end = getattr(self, '_sel_rect_end', None) or (
            self._cursor_x * self.zoom, -self._cursor_y * self.zoom)
        x1c, y1c = end
        self._sel_rect_start = None
        self._sel_rect_end   = None
        additive = self._sel_rect_additive
        self._sel_rect_additive = False
        rx0 = min(x0c, x1c) / self.zoom
        rx1 = max(x0c, x1c) / self.zoom
        ry0 = -max(y0c, y1c) / self.zoom
        ry1 = -min(y0c, y1c) / self.zoom
        if abs(rx1 - rx0) < 4 and abs(ry1 - ry0) < 4:
            return  # too small – treat as normal click miss
        if not additive:
            self._deselect_multi()
        for comp in self.components:
            if rx0 <= comp.x <= rx1 and ry0 <= comp.y <= ry1:
                if comp not in self._multi_sel_comps:
                    self._multi_sel_comps.append(comp)
                    comp.selected = True
                    self.redraw_component(comp)
        for wire in self.wires:
            mx, my = wire.midpoint()
            if rx0 <= mx <= rx1 and ry0 <= my <= ry1:
                if wire not in self._multi_sel_wires:
                    self._multi_sel_wires.append(wire)
                    wire.selected = True
                    self.draw_wire(wire)
        for note in self.text_notes:
            if rx0 <= note.x <= rx1 and ry0 <= note.y <= ry1:
                if note not in self._multi_sel_notes:
                    self._multi_sel_notes.append(note)
                    note.selected = True
                    self.draw_text_note(note)
        for junc in self.junctions:
            if rx0 <= junc.x <= rx1 and ry0 <= junc.y <= ry1:
                if junc not in self._multi_sel_juncs:
                    self._multi_sel_juncs.append(junc)
                    junc.selected = True
                    self.draw_junction(junc)
        for ax, ay in self._auto_junction_points():
            if not (rx0 <= ax <= rx1 and ry0 <= ay <= ry1):
                continue
            junc = self._promote_auto_junction(ax, ay)
            if junc not in self._multi_sel_juncs:
                self._multi_sel_juncs.append(junc)
                junc.selected = True
                self.draw_junction(junc)
        n = (len(self._multi_sel_comps) + len(self._multi_sel_wires) +
             len(self._multi_sel_notes) + len(self._multi_sel_juncs))
        if n:
            self.status_var.set(
                f"{n} item(s) selected  –  d=delete  m=move  c=copy")
            self.show_multi_properties()
        else:
            self.status_var.set("No items in selection area.")

    def _deselect_multi(self):
        for comp in self._multi_sel_comps:
            comp.selected = False
            self.redraw_component(comp)
        for wire in self._multi_sel_wires:
            wire.selected = False
            self.draw_wire(wire)
        for note in self._multi_sel_notes:
            note.selected = False
            self.draw_text_note(note)
        for junc in self._multi_sel_juncs:
            junc.selected = False
            self.draw_junction(junc)
        self._multi_sel_comps.clear()
        self._multi_sel_wires.clear()
        self._multi_sel_notes.clear()
        self._multi_sel_juncs.clear()

    def _clear_multi_ghosts(self):
        for item in self._multi_ghost_items:
            self.canvas.delete(item)
        self._multi_ghost_items.clear()

    def _draw_multi_ghost(self, dx, dy):
        """Render actual ghost shapes for each item in the multi-selection,
        offset by world delta (dx, dy)."""
        self._clear_multi_ghosts()
        for c in self._multi_sel_comps:
            tmp = Component.__new__(Component)
            tmp.comp_type      = c.comp_type
            tmp.x              = c.x + dx
            tmp.y              = c.y + dy
            tmp.instance_name  = ''
            tmp.rotation       = c.rotation
            tmp.flip_h         = c.flip_h
            tmp.flip_v         = c.flip_v
            tmp.port_direction = c.port_direction
            tmp.canvas_items   = []
            tmp.text_item      = None
            tmp.selected       = False
            tmp.terminals      = []
            tmp.value          = ''
            tmp.mos_params     = {}
            tmp.color          = c.color
            tmp.lib_name       = c.lib_name
            tmp.cell_name      = c.cell_name
            tmp.view_name      = c.view_name
            tmp.lib_props      = {}
            tmp.lib_sym_data   = c.lib_sym_data
            tmp.param_display  = {}
            items = self._render(tmp, color='#4444cc', ghost=True)
            self._multi_ghost_items.extend(items)
        z = self.zoom
        for w in self._multi_sel_wires:
            x1c = (w.x1 + dx) * z;  y1c = -(w.y1 + dy) * z
            x2c = (w.x2 + dx) * z;  y2c = -(w.y2 + dy) * z
            itm = self.canvas.create_line(
                x1c, y1c, x2c, y2c,
                fill='#4444cc', width=max(1, 2 * z),
                dash=(4, 4), tags='multi_ghost')
            self._multi_ghost_items.append(itm)
        for note in self._multi_sel_notes:
            fs = max(7, int(note.font_size * z))
            ff = ('Arial', fs, 'bold') if note.font_bold else ('Arial', fs)
            itm = self.canvas.create_text(
                (note.x + dx) * z, -(note.y + dy) * z,
                text=note.text, font=ff,
                fill='#4444cc', anchor=tk.W, tags='multi_ghost')
            self._multi_ghost_items.append(itm)

    def _clear_cross_clipboard(self):
        """Mark the cross-editor copy operation as complete."""
        global _CROSS_EDITOR_CLIPBOARD, _CROSS_EDITOR_CLIPBOARD_SOURCE
        _CROSS_EDITOR_CLIPBOARD        = None
        _CROSS_EDITOR_CLIPBOARD_SOURCE = None

    def _commit_multi_move(self, x, y):
        dx = x - self._multi_move_anchor[0]
        dy = y - self._multi_move_anchor[1]
        # For copy operations the snapshot was already taken before the copies
        # were created, so we only snapshot here for plain moves.
        if not self._multi_move_is_copy:
            self._snapshot()
        for comp in self._multi_sel_comps:
            comp.x += dx
            comp.y += dy
        for wire in self._multi_sel_wires:
            wire.x1 += dx; wire.y1 += dy
            wire.x2 += dx; wire.y2 += dy
        for note in self._multi_sel_notes:
            note.x += dx
            note.y += dy
        was_copy = self._multi_move_is_copy
        self._multi_moving       = False
        self._multi_move_is_copy = False
        self._multi_move_anchor  = None
        self._clear_multi_ghosts()
        # Clear selected flags before redraw so highlights are removed
        for comp in self._multi_sel_comps:
            comp.selected = False
        for wire in self._multi_sel_wires:
            wire.selected = False
        for note in self._multi_sel_notes:
            note.selected = False
        for junc in self._multi_sel_juncs:
            junc.selected = False
        self._multi_sel_comps.clear()
        self._multi_sel_wires.clear()
        self._multi_sel_notes.clear()
        self._multi_sel_juncs.clear()
        self.full_redraw()
        if was_copy:
            self._clear_cross_clipboard()
        self.status_var.set("Multi-selection moved.")

    def on_drag_release(self, event):
        """ButtonRelease-1: commit drag move if the mouse actually moved."""
        if self._drag_comp is not None and self._drag_active:
            x, y = self.event_world_snapped(event)
            self._snapshot()
            comp = self._drag_comp
            old_terminals = list(comp.terminals)
            comp.x = x
            comp.y = y
            self._clear_ghost()
            self.redraw_component(comp)   # updates comp.terminals to new positions
            if self._drag_comp_connect and old_terminals:
                for old_t, new_t in zip(old_terminals, comp.terminals):
                    if old_t != new_t:
                        self._add_ortho_stubs(old_t[0], old_t[1],
                                              new_t[0], new_t[1])
                self.full_redraw()
            else:
                self.draw_auto_junctions()
            self.status_var.set(f"Moved {comp.instance_name} to ({x}, {y})")
        _was_drag_active  = self._drag_active
        self._drag_comp   = None
        self._drag_active = False
        # Commit a multi-selection drag-move if one was in progress
        if self._multi_drag_anchor is not None:
            if self._multi_drag_active:
                x, y = self.event_world_snapped(event)
                self._commit_multi_move(x, y)
            else:
                # Was a plain click inside the bbox with no movement — keep sel
                self._multi_moving      = False
                self._multi_move_anchor = None
                self._clear_multi_ghosts()
            self._multi_drag_active = False
            self._multi_drag_anchor = None
            return
        # Commit wire drag if one was in progress (skip if _wire_moving — on_click
        # commits that mode instead, to avoid double-commit on the placing click)
        if self._drag_wire is not None and not self._wire_moving:
            if _was_drag_active:
                x, y = self.event_world_snapped(event)
                self._commit_wire_drag(x, y)
            self._clear_wire_drag_ghost()
            self._drag_wire        = None
            self._drag_wire_origin = None
            self._drag_active      = False
            return
        # Commit wire endpoint stretch
        if self._stretch_wire is not None:
            if self._stretch_active:
                x, y = self.event_world_snapped(event)
                self._commit_wire_stretch(x, y)
            self._clear_stretch_ghost()
            self._stretch_wire   = None
            self._stretch_endpt  = 0
            self._stretch_active = False
            return
        # Commit text note drag
        if self._drag_text_note is not None:
            if _was_drag_active:
                x, y = self.event_world_snapped(event)
                note = self._drag_text_note
                self._snapshot()
                note.x += x - self._press_wx
                note.y += y - self._press_wy
                self._clear_ghost()
                self.draw_text_note(note)
                self.status_var.set(
                    f"Text note moved to ({note.x:.0f}, {note.y:.0f}).")
            else:
                self._clear_ghost()
            self._drag_text_note = None
            self._drag_active    = False
            return
        # Finalise annotation drag/edit
        if self._drag_annotation is not None:
            self._drag_annotation = None
            self._drag_ann_handle = None
            self._drag_ann_origin = None
            self._drag_ann_saved  = False
            self._drag_active     = False
            return
        # Commit wire label drag
        if self._drag_wire_label is not None:
            wire = self._drag_wire_label
            self._drag_wire_label = None
            if _was_drag_active:
                cx2 = self.canvas.canvasx(event.x)
                cy2 = self.canvas.canvasy(event.y)
                mx, my = wire.midpoint()
                self._snapshot()
                wire.label_dx = cx2 / self.zoom - mx
                wire.label_dy = -cy2 / self.zoom - my
            self._clear_ghost()
            self.draw_wire(wire)
            self._drag_active = False
            return
        # Finalise rubber-band selection if one was in progress
        if self._sel_rect_start is not None or self._sel_rect_item is not None:
            self._finish_rect_selection()

    def on_right_press(self, event):
        """Record the start of a right-button drag (for zoom-to-rect)."""
        self._rzoom_start = (event.x, event.y)
        if self._rzoom_item:
            self.canvas.delete(self._rzoom_item)
            self._rzoom_item = None

    def on_right_drag_motion(self, event):
        """Draw a rubber-band rectangle while right-button is dragged."""
        if self._rzoom_start is None:
            return
        x0s, y0s = self._rzoom_start
        dist = math.hypot(event.x - x0s, event.y - y0s)
        if dist < 4:
            return
        if self._rzoom_item:
            self.canvas.delete(self._rzoom_item)
        cx0 = self.canvas.canvasx(x0s)
        cy0 = self.canvas.canvasy(y0s)
        cx1 = self.canvas.canvasx(event.x)
        cy1 = self.canvas.canvasy(event.y)
        self._rzoom_item = self.canvas.create_rectangle(
            cx0, cy0, cx1, cy1,
            outline='#cc4400', width=2, dash=(6, 3),
            fill='', tags='rzoom_rect')

    def on_right_release(self, event):
        """On release: zoom to the dragged rect if large enough, else cancel."""
        start = self._rzoom_start
        self._rzoom_start = None
        if self._rzoom_item:
            self.canvas.delete(self._rzoom_item)
            self._rzoom_item = None
        if start is None:
            return
        dist = math.hypot(event.x - start[0], event.y - start[1])
        if dist >= 8:
            cx0 = self.canvas.canvasx(start[0])
            cy0 = self.canvas.canvasy(start[1])
            cx1 = self.canvas.canvasx(event.x)
            cy1 = self.canvas.canvasy(event.y)
            self._zoom_to_canvas_rect(
                min(cx0, cx1), min(cy0, cy1),
                max(cx0, cx1), max(cy0, cy1))
        else:
            self.on_right_click(event)

    def _zoom_to_canvas_rect(self, cx0, cy0, cx1, cy1):
        """Zoom and pan so the given canvas-coordinate rectangle fills the viewport."""
        z_old = self.zoom
        wx0, wy0 = cx0 / z_old, -cy0 / z_old
        wx1, wy1 = cx1 / z_old, -cy1 / z_old
        bbox_w = abs(wx1 - wx0)
        bbox_h = abs(wy1 - wy0)
        if bbox_w < 1 or bbox_h < 1:
            return
        cx_w = (wx0 + wx1) / 2
        cy_w = (wy0 + wy1) / 2
        vw = max(self.canvas.winfo_width(),  200)
        vh = max(self.canvas.winfo_height(), 200)
        PAD = 0.05  # 5% padding
        best_idx = 0
        for i, z in enumerate(self.ZOOM_LEVELS):
            if bbox_w * z * (1 + PAD) <= vw and bbox_h * z * (1 + PAD) <= vh:
                best_idx = i
        self.zoom_index = best_idx
        self._apply_zoom()
        z = self.zoom
        sr_x0, sr_w = -1000 * z, 4000 * z
        sr_y0, sr_h = -1000 * z, 4000 * z
        fx = (cx_w * z - vw / 2 - sr_x0) / sr_w
        fy = (-cy_w * z - vh / 2 - sr_y0) / sr_h
        self.canvas.xview_moveto(max(0.0, min(1.0, fx)))
        self.canvas.yview_moveto(max(0.0, min(1.0, fy)))

    def _default_object_color(self, obj):
        if isinstance(obj, TextNote):
            return '#333333'
        if isinstance(obj, Annotation):
            return '#777777'
        return 'black'

    def _lighter_color(self, color, amount=0.9):
        try:
            r16, g16, b16 = self.root.winfo_rgb(color)
            r = int(r16 / 257)
            g = int(g16 / 257)
            b = int(b16 / 257)
        except Exception:
            r, g, b = (0, 0, 0)
        a = max(0.0, min(1.0, float(amount)))
        rl = int(round(r + (255 - r) * a))
        gl = int(round(g + (255 - g) * a))
        bl = int(round(b + (255 - b) * a))
        return f'#{rl:02x}{gl:02x}{bl:02x}'

    def _selected_objects_for_color(self):
        objs = []
        objs.extend(self._multi_sel_comps)
        objs.extend(self._multi_sel_wires)
        objs.extend(self._multi_sel_notes)
        objs.extend(self._multi_sel_juncs)
        for obj in (
            self.selected_component,
            self.selected_wire,
            self.selected_junction,
            self.selected_text_note,
            self.selected_annotation,
        ):
            if obj is not None and getattr(obj, 'selected', False):
                objs.append(obj)
        deduped = []
        seen = set()
        for obj in objs:
            if obj is None:
                continue
            key = id(obj)
            if key in seen:
                continue
            seen.add(key)
            deduped.append(obj)
        return deduped

    def _redraw_objects_after_color(self, objects):
        for obj in objects:
            if isinstance(obj, Component):
                self.redraw_component(obj)
            elif isinstance(obj, Wire):
                self.draw_wire(obj)
            elif isinstance(obj, Junction):
                self.draw_junction(obj)
            elif isinstance(obj, TextNote):
                self.draw_text_note(obj)
            elif isinstance(obj, Annotation):
                self.draw_annotation(obj)
        self.draw_auto_junctions()

    def edit_color_for_objects(self, objects=None):
        targets = [o for o in (objects or self._selected_objects_for_color()) if o is not None]
        if not targets:
            messagebox.showinfo('Edit Color', 'No objects selected.')
            return

        preview_color = next((getattr(o, 'color', None) for o in targets if getattr(o, 'color', None)),
                             self._default_object_color(targets[0]))
        state = {'color': preview_color, 'reset': False}

        dlg = tk.Toplevel(self.root)
        dlg.title('Edit Color')
        dlg.resizable(False, False)
        dlg.transient(self.root)
        dlg.grab_set()

        tk.Label(dlg, text=f'Apply color to {len(targets)} object(s)').pack(
            anchor='w', padx=12, pady=(12, 6))

        swatch = tk.Label(dlg, text='       ', bg=preview_color, relief=tk.SUNKEN, bd=1)
        swatch.pack(anchor='w', padx=12, pady=(0, 10))

        def _update_swatch():
            if state['reset']:
                swatch.config(bg='#ffffff', text='default')
            else:
                swatch.config(bg=state['color'], text='       ')

        def _pick_color():
            initial = state['color'] or self._default_object_color(targets[0])
            chosen = colorchooser.askcolor(color=initial, parent=dlg, title='Choose Color')[1]
            if chosen:
                state['color'] = chosen
                state['reset'] = False
                _update_swatch()

        def _reset_default():
            state['reset'] = True
            _update_swatch()

        def _apply():
            self._snapshot()
            for obj in targets:
                obj.color = None if state['reset'] else state['color']
            self._redraw_objects_after_color(targets)
            self._modified = True
            self._update_title()
            self.status_var.set(f'Updated color on {len(targets)} object(s)')
            dlg.destroy()

        btn_row = tk.Frame(dlg)
        btn_row.pack(fill=tk.X, padx=12, pady=(0, 10))
        tk.Button(btn_row, text='Choose Color…', command=_pick_color).pack(side=tk.LEFT)
        tk.Button(btn_row, text='Reset to Default', command=_reset_default).pack(side=tk.LEFT, padx=(8, 0))

        action_row = tk.Frame(dlg)
        action_row.pack(fill=tk.X, padx=12, pady=(0, 12))
        tk.Button(action_row, text='Apply', command=_apply,
                  bg='#C8E6C9', fg='#1B5E20').pack(side=tk.LEFT)
        tk.Button(action_row, text='Cancel', command=dlg.destroy).pack(side=tk.LEFT, padx=(8, 0))
        dlg.bind('<Escape>', lambda e: dlg.destroy())

        _update_swatch()

    def on_right_click(self, event):
        # ── If a copy is already in-progress, right-click places the copy ──
        if self._copy_in_progress and self.selected_component:
            x, y = self._cursor_x, self._cursor_y
            # snapshot was already taken when the copy was created
            self.selected_component.x = x
            self.selected_component.y = y
            self.moving = False
            self._copy_in_progress = False
            self._clear_ghost()
            self.redraw_component(self.selected_component)
            self.draw_auto_junctions()
            self._clear_cross_clipboard()
            self.status_var.set(
                f"Placed {self.selected_component.instance_name}")
            return

        # ── Hit-test under cursor ───────────────────────────────────────
        cx = self.canvas.canvasx(event.x)
        cy = self.canvas.canvasy(event.y)
        wx, wy = cx / self.zoom, -cy / self.zoom

        hit_comp = hit_wire = hit_junc = hit_note = hit_ann = None

        # Junctions first (they sit on top of wires at intersections)
        for junc in self.junctions:
            if self._hit_junction(junc, cx, cy):
                hit_junc = junc
                break
        if hit_junc is None:
            for comp in reversed(self.components):
                if self._hit_component(comp, cx, cy):
                    hit_comp = comp
                    break
        if hit_comp is None and hit_junc is None:
            for wire in self.wires:
                if self._hit_wire(wire, cx, cy):
                    hit_wire = wire
                    break
        if hit_comp is None and hit_wire is None and hit_junc is None:
            for note in self.text_notes:
                if self._hit_text_note(note, cx, cy):
                    hit_note = note
                    break
        if hit_comp is None and hit_wire is None and hit_junc is None and hit_note is None:
            for ann in reversed(self.annotations):
                if self._hit_annotation_handle(ann, cx, cy) is not None or \
                        self._hit_annotation(ann, cx, cy):
                    hit_ann = ann
                    break

        # Nothing hit → fall back to cancel
        if not any((hit_comp, hit_wire, hit_junc, hit_note, hit_ann)):
            self.cancel_action()
            return

        # ── Select the hit item (preserve multi-selection when applicable) ──
        current_sel = self._selected_objects_for_color()
        hit_obj = hit_comp or hit_wire or hit_junc or hit_note or hit_ann
        keep_multi = bool(hit_obj and hit_obj in current_sel and len(current_sel) > 1)

        if not keep_multi:
            self.deselect_all()
            if hit_comp:
                hit_comp.selected = True
                self.selected_component = hit_comp
                self.redraw_component(hit_comp)
            elif hit_wire:
                hit_wire.selected = True
                self.selected_wire = hit_wire
                self.draw_wire(hit_wire)
            elif hit_junc:
                hit_junc.selected = True
                self.selected_junction = hit_junc
                self.draw_junction(hit_junc)
            elif hit_note:
                hit_note.selected = True
                self.selected_text_note = hit_note
                self.draw_text_note(hit_note)
            elif hit_ann:
                hit_ann.selected = True
                self.selected_annotation = hit_ann
                self.draw_annotation(hit_ann)

        # ── Build and show context menu ─────────────────────────────────
        menu = tk.Menu(self.root, tearoff=0)

        # Move
        if hit_comp or hit_wire or hit_note or hit_ann:
            menu.add_command(label='Move', command=self.start_move)
        else:
            menu.add_command(label='Move', state=tk.DISABLED)

        # Edit
        if hit_comp:
            menu.add_command(
                label='Edit',
                command=lambda c=hit_comp: self.edit_component_dialog(c))
        elif hit_wire:
            menu.add_command(
                label='Edit',
                command=lambda w=hit_wire: self.edit_wire_dialog(w))
        elif hit_note:
            menu.add_command(
                label='Edit',
                command=lambda n=hit_note: self.show_text_note_properties(n))
        elif hit_ann:
            menu.add_command(
                label='Edit',
                command=self.open_annotation_dialog)
        else:
            menu.add_command(label='Edit', state=tk.DISABLED)

        # Edit Color
        color_targets = self._selected_objects_for_color() if keep_multi else ([hit_obj] if hit_obj else [])
        if color_targets:
            menu.add_command(
                label='Edit Color',
                command=lambda objs=list(color_targets): self.edit_color_for_objects(objs))
        else:
            menu.add_command(label='Edit Color', state=tk.DISABLED)

        # Copy
        if hit_comp or hit_wire:
            def _ctx_copy():
                # Select the hit item into multi-sel, then duplicate
                if hit_comp and hit_comp not in self._multi_sel_comps:
                    self._multi_sel_comps = [hit_comp]
                    hit_comp.selected = True
                elif hit_wire and hit_wire not in self._multi_sel_wires:
                    self._multi_sel_wires = [hit_wire]
                    hit_wire.selected = True
                self.duplicate_at_cursor()
            menu.add_command(label='Copy', command=_ctx_copy)
        elif hit_note:
            def _copy_note(n=hit_note):
                new_note = TextNote(n.x + 20, n.y + 20, n.text,
                                    n.font_size, n.font_bold)
                new_note.color = n.color
                self._snapshot()
                self.text_notes.append(new_note)
                # Enter drag mode so user can position it
                new_note.selected        = True
                self.selected_text_note  = new_note
                self._drag_text_note     = new_note
                self._press_wx           = new_note.x
                self._press_wy           = new_note.y
                self._drag_active        = True
                self.draw_text_note(new_note)
                self.status_var.set(
                    'Text note copied – move cursor, click to place')
            menu.add_command(label='Copy', command=_copy_note)
        else:
            menu.add_command(label='Copy', state=tk.DISABLED)

        menu.add_separator()
        menu.add_command(label='Delete', command=self.delete_selected)

        menu.tk_popup(event.x_root, event.y_root)

    def on_double_click(self, event):
        # Cancel any in-progress drag so the release doesn't commit a move
        self._drag_comp   = None
        self._drag_active = False
        self._clear_ghost()
        # While drawing wires, double-click terminates the chain.
        if self.current_tool == 'Wire':
            if self.wire_preview:
                self.canvas.delete(self.wire_preview)
                self.wire_preview = None
            self.drawing_wire = False
            self.wire_start   = None
            self.status_var.set("Wire ended.")
            self.select_tool('Select')
            return
        cx = self.canvas.canvasx(event.x)
        cy = self.canvas.canvasy(event.y)
        for comp in reversed(self.components):
            if self._hit_component(comp, cx, cy):
                if comp.comp_type == 'LibInst':
                    self.edit_lib_inst_dialog(comp)
                else:
                    self.edit_component_dialog(comp)
                return
        # Check wire labels before wire bodies so double-clicking a label
        # triggers inline rename rather than the full wire edit dialog.
        for wire in self.wires:
            if self._hit_wire_label(wire, cx, cy):
                self._start_inline_wire_label_edit(wire)
                return
        for wire in self.wires:
            if self._hit_wire(wire, cx, cy):
                self.edit_wire_dialog(wire)
                return
        for note in self.text_notes:
            if self._hit_text_note(note, cx, cy):
                self._start_inline_text_edit(note)
                return

    def cancel_action(self, event=None):
        self._cg_clear_highlight()
        self._clear_drc_highlights()
        self._clear_ghost()
        self._ann_start = None
        self._drag_annotation = None
        self._drag_ann_handle = None
        self._drag_ann_origin = None
        self._drag_ann_saved = False
        self._clear_multi_ghosts()
        self._clear_wire_drag_ghost()
        self._clear_stretch_ghost()
        if self._stretch_wire is not None:
            self._stretch_wire.selected = False
            self.draw_wire(self._stretch_wire)
            self._stretch_wire   = None
            self._stretch_endpt  = 0
            self._stretch_active = False
            self.status_var.set("Stretch cancelled.")
            return
        if self._copy_wire_in_progress:
            self._copy_wire_in_progress = False
            self._copy_wire_pending     = None
            self._copy_wire_offsets     = (0, 0, 0, 0)
            self._clear_ghost()
            self.status_var.set("Wire copy cancelled.")
            return
        if self._drag_text_note is not None:
            self._drag_text_note = None
            self._drag_active    = False
            self._clear_ghost()
            self.status_var.set("Text note drag cancelled.")
            return
        if self._drag_wire_label is not None:
            self._drag_wire_label = None
            self._drag_active     = False
            self._clear_ghost()
            self.full_redraw()
            self.status_var.set("Wire label drag cancelled.")
            return
        if self._drag_wire is not None:
            self._drag_wire.selected = False
            self.draw_wire(self._drag_wire)
            self._drag_wire        = None
            self._drag_wire_origin = None
            self._drag_active      = False
            self._wire_moving      = False
            self.status_var.set("Wire drag cancelled.")
            return
        if self._multi_moving:
            if self._multi_move_is_copy:
                # Discard the unplaced copies that were already added to the schematic
                for comp in list(self._multi_sel_comps):
                    for item in getattr(comp, 'canvas_items', []):
                        self.canvas.delete(item)
                    if getattr(comp, 'text_item', None):
                        self.canvas.delete(comp.text_item)
                    if comp in self.components:
                        self.components.remove(comp)
                for wire in list(self._multi_sel_wires):
                    if wire in self.wires:
                        self.wires.remove(wire)
                for note in list(self._multi_sel_notes):
                    if note in self.text_notes:
                        self.text_notes.remove(note)
                # Discard the pre-copy snapshot so undo history is not polluted
                if self._undo_stack:
                    self._undo_stack.pop()
                msg = "Copy cancelled."
            else:
                msg = "Multi-move cancelled."
            self._multi_moving       = False
            self._multi_move_is_copy = False
            self._multi_move_anchor  = None
            self._multi_drag_active  = False
            self._multi_drag_anchor  = None
            self._multi_sel_comps.clear()
            self._multi_sel_wires.clear()
            self._multi_sel_notes.clear()
            self._multi_sel_juncs.clear()
            self._clear_multi_ghosts()
            self.full_redraw()
            self.status_var.set(msg)
            return
        if self._sel_rect_start is not None or self._sel_rect_item is not None:
            if self._sel_rect_item:
                self.canvas.delete(self._sel_rect_item)
                self._sel_rect_item = None
            self._sel_rect_start = None
            self._sel_rect_end   = None
            self._deselect_multi()
            return
        if self._multi_sel_comps or self._multi_sel_wires or self._multi_sel_juncs:
            self._deselect_multi()
            self.status_var.set("Selection cleared.")
            return
        if self._copy_in_progress and self.selected_component:
            # Remove the uncommitted copy and discard the undo snapshot that
            # was taken when the copy was initiated.
            comp = self.selected_component
            for item in comp.canvas_items:
                self.canvas.delete(item)
            if comp.text_item:
                self.canvas.delete(comp.text_item)
            if comp in self.components:
                self.components.remove(comp)
            if self._undo_stack:
                self._undo_stack.pop()  # remove pre-copy snapshot
            self.selected_component = None
            self._copy_in_progress = False
            self.moving = False
            self.select_tool('Select')
            self.status_var.set("Copy cancelled.")
            return
        if self.current_tool == 'Text' and self._pending_text_content:
            self._pending_text_content = ''
            self._clear_ghost()
            self.select_tool('Select')
            self.status_var.set('Text placement cancelled.')
            return
        if self.current_tool == 'LibInst':
            self._clear_ghost()
            self.select_tool('Select')
            self.status_var.set('Instance placement cancelled.')
            # Re-show the dialog if it was hidden
            if self._add_inst_dlg is not None:
                try:
                    self._add_inst_dlg.deiconify()
                    self._add_inst_dlg.lift()
                    self._add_inst_dlg.focus_force()
                except tk.TclError:
                    self._add_inst_dlg = None
            return
        if self.drawing_wire:
            self.drawing_wire = False
            self.wire_start   = None
            if self.wire_preview:
                self.canvas.delete(self.wire_preview)
                self.wire_preview = None
        self.moving = False
        self.select_tool('Select')

    # ══════════════════════════════════════════════════════════════ Ghost ════

    def _clear_ghost(self):
        for item in self.ghost_items:
            self.canvas.delete(item)
        self.ghost_items = []

    def _load_symbol_data(self, lib_name, cell_name, view_name='symbol'):
        """Load and return the symbol.json dict for a library cell.
        Returns None if the symbol view does not exist or the lib is unknown."""
        try:
            from pathlib import Path as _Path
            libs = load_libs()
            lib_path = libs.get(lib_name, '')
            if not lib_path:
                return None
            sym_path = _Path(lib_path) / cell_name / view_name / 'symbol.json'
            if sym_path.exists():
                return json.loads(sym_path.read_text())
        except Exception:
            pass
        return None

    def _draw_ghost(self, comp_type, x, y,
                    rotation=0, flip_h=None, flip_v=None,
                    port_direction='input', instance_name=''):
        self._clear_ghost()
        tmp = Component.__new__(Component)
        tmp.comp_type      = comp_type
        tmp.x              = x
        tmp.y              = y
        tmp.instance_name  = instance_name
        tmp.rotation       = rotation
        tmp.port_direction = port_direction
        tmp.canvas_items   = []
        tmp.text_item      = None
        tmp.selected       = False
        tmp.terminals      = []
        tmp.value          = ''
        tmp.mos_params     = {}
        tmp.color          = None

        if flip_h is not None:
            tmp.flip_h = flip_h
        else:
            tmp.flip_h = False

        if flip_v is not None:
            tmp.flip_v = flip_v
        else:
            tmp.flip_v = (comp_type == 'PMOS')

        # For lib symbols set the extra fields
        tmp.lib_name     = None
        tmp.cell_name    = None
        tmp.view_name    = None
        tmp.lib_props    = {}
        tmp.lib_sym_data = None
        tmp.param_display = {}

        self._render(tmp, color='#4444cc', ghost=True)

    def _draw_lib_ghost(self, sym_data, lib_name, cell_name, x, y,
                        rotation=0, flip_h=False, flip_v=False):
        """Draw a ghost preview of a library symbol at (x, y)."""
        self._clear_ghost()
        tmp = Component.__new__(Component)
        tmp.comp_type     = 'LibInst'
        tmp.x             = x
        tmp.y             = y
        tmp.instance_name = ''
        tmp.rotation      = rotation
        tmp.flip_h        = flip_h
        tmp.flip_v        = flip_v
        tmp.canvas_items  = []
        tmp.text_item     = None
        tmp.selected      = False
        tmp.terminals     = []
        tmp.value         = ''
        tmp.mos_params    = {}
        tmp.color         = None
        tmp.lib_name      = lib_name
        tmp.cell_name     = cell_name
        tmp.view_name     = 'symbol'
        tmp.lib_props     = {}
        tmp.lib_sym_data  = sym_data
        tmp.param_display = {}
        self._render(tmp, color='#4444cc', ghost=True)

    def _draw_junction_ghost(self, x, y):
        """Draw a semi-transparent preview dot for junction placement."""
        self._clear_ghost()
        z = self.zoom
        r = 5 * z
        cx, cy = x * z, -y * z
        itm = self.canvas.create_oval(
            cx - r, cy - r, cx + r, cy + r,
            fill='#4444cc', outline='#4444cc',
            stipple='gray50', tags='ghost')
        self.ghost_items.append(itm)

    def _draw_wire_label_ghost(self, x, y):
        """Draw a ghost of the next wire label in the queue at cursor position."""
        self._clear_ghost()
        if not self._label_queue:
            return
        z    = self.zoom
        name = self._label_queue[0]
        itm  = self.canvas.create_text(
            x * z, -y * z,
            text=name,
            font=('Arial', max(6, int(8 * z)), 'bold'),
            fill='#4444cc',
            anchor=tk.W,
            tags='ghost')
        self.ghost_items.append(itm)

    def _draw_text_ghost(self, x, y):
        """Draw a ghost of the pending text note at cursor position."""
        self._clear_ghost()
        if not self._pending_text_content:
            return
        z = self.zoom
        fs = max(7, int(10 * z))
        itm = self.canvas.create_text(
            x * z, -y * z,
            text=self._pending_text_content,
            font=('Arial', fs), fill='#4444cc', anchor=tk.W,
            justify=tk.LEFT,
            tags='ghost')
        self.ghost_items.append(itm)

    # ══════════════════════════════════════════════════════ Core renderer ════

    def _render(self, comp, color='black', ghost=False):
        items = []
        z = self.zoom

        def tp(lx, ly):
            wx, wy = comp.transform_point(lx, ly)
            return wx * z, -wy * z

        def line(*local_pts, w=2):
            coords = []
            for lx, ly in local_pts:
                coords.extend(tp(lx, ly))
            itm = self.canvas.create_line(
                *coords, fill=color,
                width=max(1, w * z),
                capstyle=tk.PROJECTING,
                joinstyle=tk.MITER,
                tags='component')
            items.append(itm)

        def poly(local_pts, fill_c=''):
            coords = []
            for lx, ly in local_pts:
                coords.extend(tp(lx, ly))
            itm = self.canvas.create_polygon(
                *coords, outline=color, fill=fill_c, tags='component')
            items.append(itm)

        def arc_circle(lx, ly, r):
            pts = []
            for a in range(0, 361, 10):
                rad = math.radians(a)
                pts.append((lx + r * math.cos(rad),
                             ly + r * math.sin(rad)))
            coords = []
            for px, py in pts:
                coords.extend(tp(px, py))
            itm = self.canvas.create_line(
                *coords, fill=color,
                width=max(1, 1.5 * z), tags='component')
            items.append(itm)

        def term_dot(world_x, world_y):
            cx, cy = world_x * z, -world_y * z
            r = 3 * z
            itm = self.canvas.create_rectangle(
                cx - r, cy - r, cx + r, cy + r,
                fill=color, outline=color,
                tags=('component', 'terminal_square'))
            items.append(itm)

        ct = comp.comp_type

        if ct == 'Resistor':
            line((0, -40), (0, -15))
            line((0, -15), (8, -10), (-8, -5), (8, 0),
                 (-8, 5), (8, 10), (0, 15))
            line((0, 15), (0, 40))
            comp.terminals = [
                self.snap(*comp.transform_point(0, -40)),
                self.snap(*comp.transform_point(0,  40)),
            ]

        elif ct == 'Capacitor':
            line((0, -40), (0, -6))
            line((0,   6), (0,  40))
            line((-15, -6), (15, -6), w=3)
            line((-15,  6), (15,  6), w=3)
            comp.terminals = [
                self.snap(*comp.transform_point(0, -40)),
                self.snap(*comp.transform_point(0,  40)),
            ]

        elif ct == 'Inductor':
            line((0, -40), (0, -20))
            line((0,  20), (0,  40))
            bump_coords = []
            for i in range(4):
                cy_bump = -20 + i * 10 + 5
                for a in range(0, 181, 12):
                    rad = math.radians(a)
                    bx =  10 * math.sin(rad)
                    by = cy_bump - 5 * math.cos(rad)
                    bump_coords.append((bx, by))
            coords = []
            for lx, ly in bump_coords:
                coords.extend(tp(lx, ly))
            itm = self.canvas.create_line(
                *coords, fill=color,
                width=max(1, 2 * z), tags='component')
            items.append(itm)
            comp.terminals = [
                self.snap(*comp.transform_point(0, -40)),
                self.snap(*comp.transform_point(0,  40)),
            ]

        elif ct == 'VSource':
            arc_circle(0, 0, 20)
            line((0, -40), (0, -20))
            line((0,  20), (0,  40))
            line((0, -15), (0,  -8))
            line((-4, -12), (4, -12))
            line((-4,  12), (4,  12))
            comp.terminals = [
                self.snap(*comp.transform_point(0, -40)),
                self.snap(*comp.transform_point(0,  40)),
            ]

        elif ct == 'ISource':
            arc_circle(0, 0, 20)
            line((0, -40), (0, -20))
            line((0,  20), (0,  40))
            line((0, -14), (0,  14))
            line((0, -14), (-5, -6))
            line((0, -14), ( 5, -6))
            comp.terminals = [
                self.snap(*comp.transform_point(0, -40)),
                self.snap(*comp.transform_point(0,  40)),
            ]

        elif ct == 'Diode':
            line((0, -40), (0, -12))
            line((0,  12), (0,  40))
            poly([(-12, -12), (12, -12), (0, 12)])
            line((-12, 12), (12, 12), w=3)
            comp.terminals = [
                self.snap(*comp.transform_point(0, -40)),
                self.snap(*comp.transform_point(0,  40)),
            ]

        elif ct == 'NMOS':
            line((-20, -20), (-20,  20), w=3)
            line((-15, -20), (-15,  20), w=1)
            line((-15, -20), (  0, -20))
            line((  0, -20), (  0, -40))
            line((-15,  20), (  0,  20))
            line((  0,  20), (  0,  40))
            line((-40,   0), (-20,   0))
            line(( 0, 20), (-8, 14))
            line(( 0, 20), (-8, 26))
            line(( 0, 20), (-8, 20))
            comp.terminals = [
                self.snap(*comp.transform_point(  0, -40)),
                self.snap(*comp.transform_point(  0,  40)),
                self.snap(*comp.transform_point(-40,   0)),
                self.snap(*comp.transform_point(  0,  10)),
            ]
            if not ghost:
                for lbl, lx, ly in [('D', 7.5, -40), ('S', 7.5,  40),
                                     ('G', -50, -10), ('B', 7.5, 17.5)]:
                    tx, ty = tp(lx, ly)
                    if lbl in ('D', 'S', 'B'):
                        pin_anchor = tk.E if comp.flip_h else tk.W
                    else:
                        pin_anchor = tk.CENTER
                    itm = self.canvas.create_text(
                        tx, ty, text=lbl,
                        font=('Arial', max(6, int(7 * z))),
                        fill='#505050', anchor=pin_anchor, tags='component')
                    items.append(itm)

        elif ct == 'PMOS':
            line((-20, -20), (-20,  20), w=3)
            line((-15, -20), (-15,  20), w=1)
            line((-15, -20), (  0, -20))
            line((  0, -20), (  0, -40))
            line((-15,  20), (  0,  20))
            line((  0,  20), (  0,  40))
            line((-40,   0), (-20,   0))
            line((-15, 20), (-7, 14))
            line((-15, 20), (-7, 26))
            line((-15, 20), (-7, 20))
            comp.terminals = [
                self.snap(*comp.transform_point(  0, -40)),
                self.snap(*comp.transform_point(  0,  40)),
                self.snap(*comp.transform_point(-40,   0)),
                self.snap(*comp.transform_point(  0,  10)),
            ]
            if not ghost:
                for lbl, lx, ly in [('D', 7.5, -40), ('S', 7.5,  40),
                                     ('G', -50, -10), ('B', 7.5, 17.5)]:
                    tx, ty = tp(lx, ly)
                    if lbl in ('D', 'S', 'B'):
                        pin_anchor = tk.E if comp.flip_h else tk.W
                    else:
                        pin_anchor = tk.CENTER
                    itm = self.canvas.create_text(
                        tx, ty, text=lbl,
                        font=('Arial', max(6, int(7 * z))),
                        fill='#505050', anchor=pin_anchor, tags='component')
                    items.append(itm)

        # ══════════════════════════════════════════════════════════════════
        # PORT
        #
        # Both port types use a rightward-pointing chevron shape.
        # The anchor point (comp.x, comp.y) is always the terminal.
        #
        #   Input  port:
        #     Terminal on the RIGHT (local x=50, which is comp.x in world).
        #     Body extends LEFT from terminal (local x=0..50, anchor=x=50).
        #     Label to the LEFT of the body (local x=-5, anchor E).
        #     Layout:  LABEL ◁[■■■▷] —(terminal)—
        #
        #   Output port:
        #     Terminal on the LEFT (local x=0, which is comp.x in world).
        #     Body extends RIGHT from terminal (local x=0..50).
        #     Label to the RIGHT of the body (local x=55, anchor W).
        #     Layout:  —(terminal)—[■■■▷] LABEL
        # ══════════════════════════════════════════════════════════════════
        elif ct == 'Port':
            direction = comp.port_direction
            is_input  = (direction == 'input')
            is_io     = (direction == 'inputOutput')
            has_custom_color = bool(comp.color)
            if ghost:
                fill_c = ''
            elif has_custom_color:
                fill_c = self._lighter_color(color, 0.9)
            else:
                fill_c = self.PORT_COLORS.get(direction, '#d0e8ff')

            # Chevron (right-pointing) used for input and output ports.
            # Flat face on left (x=0), chevron tip on right (x=50).
            shape = [(0, -10), (40, -10), (50, 0), (40, 10), (0, 10)]

            if is_io:
                # Hexagon with triangles on BOTH ends (◁[body]▷).
                # Left tip at local (0,0), right tip at (50,0).
                io_shape = [(0, 0), (10, -10), (40, -10), (50, 0),
                            (40, 10), (10, 10)]
                poly(io_shape, fill_c=fill_c)
                # Terminal at local origin = left tip (world comp.x, comp.y)
                comp.terminals = [
                    self.snap(*comp.transform_point(0, 0)),
                ]
                badge_cx, badge_cy = tp(25, 0)    # centre of body
                lbl_x, lbl_y = tp(58, 0)           # just right of right tip
                lbl_anchor = tk.W
            elif is_input:
                # Anchor = terminal on right; body is offset so tip is at anchor.
                # We shift the shape left by 50 so the tip (x=50 in local) sits
                # at local origin when rendered via transform_point.
                shifted = [(lx - 50, ly) for lx, ly in shape]
                poly(shifted, fill_c=fill_c)
                # Terminal at local origin = world (comp.x, comp.y)  [RIGHT side]
                comp.terminals = [
                    self.snap(*comp.transform_point(0, 0)),
                ]
                badge_cx, badge_cy = tp(-25, 0)   # centre of body
                lbl_x, lbl_y = tp(-55, 0)          # just left of flat face
                lbl_anchor = tk.E
            else:
                # Anchor = terminal on left; body extends right from anchor.
                poly(shape, fill_c=fill_c)
                # Terminal at local origin = world (comp.x, comp.y)  [LEFT side]
                comp.terminals = [
                    self.snap(*comp.transform_point(0, 0)),
                ]
                badge_cx, badge_cy = tp(25, 0)     # centre of body
                lbl_x, lbl_y = tp(55, 0)            # just right of chevron tip
                lbl_anchor = tk.W

            # When flip_h is active transform_point already moves the label to
            # the correct world position; only the text anchor needs mirroring.
            if comp.flip_h:
                lbl_anchor = tk.W if lbl_anchor == tk.E else tk.E

            if not ghost:
                if is_io:
                    badge_text  = 'I/O'
                    badge_color = '#000066'
                elif is_input:
                    badge_text  = 'IN'
                    badge_color = '#004400'
                else:
                    badge_text  = 'OUT'
                    badge_color = '#660000'
                itm = self.canvas.create_text(
                    badge_cx, badge_cy,
                    text=badge_text,
                    font=('Arial', max(6, int(7 * z)), 'bold'),
                    fill=(color if has_custom_color else badge_color),
                    anchor=tk.CENTER,
                    tags='component')
                items.append(itm)

                lbl_color = self.PORT_LABEL_COLORS.get(direction, '#005500')
                itm = self.canvas.create_text(
                    lbl_x, lbl_y,
                    text=comp.instance_name,
                    font=('Arial', max(8, int(10 * z)), 'bold'),
                    fill=(color if has_custom_color else lbl_color),
                    anchor=lbl_anchor,
                    tags='component')
                items.append(itm)
                comp.text_item = itm
            elif comp.instance_name:  # ghost mode – show name in ghost colour
                itm = self.canvas.create_text(
                    lbl_x, lbl_y,
                    text=comp.instance_name,
                    font=('Arial', max(8, int(10 * z)), 'bold'),
                    fill='#4444cc',
                    anchor=lbl_anchor,
                    tags='component')
                items.append(itm)

        elif ct == 'LibInst':
            sym = comp.lib_sym_data
            if sym is None:
                # Fallback: draw a question-mark box
                fallback_pts = [(-20, -20), (20, -20), (20, 20), (-20, 20), (-20, -20)]
                coords_ = []
                for px_, py_ in fallback_pts:
                    cx_, cy_ = tp(px_, py_)
                    coords_.extend([cx_, cy_])
                itm = self.canvas.create_line(*coords_, fill=color,
                    width=max(1, 2 * z), tags='component')
                items.append(itm)
                tx_, ty_ = tp(0, 0)
                itm = self.canvas.create_text(tx_, ty_, text='?',
                    font=('Arial', max(8, int(12 * z))), fill=color,
                    anchor=tk.CENTER, tags='component')
                items.append(itm)
                comp.terminals = []
            else:
                gfx = sym.get('graphics', {})

                # Lines
                for seg in gfx.get('lines', []):
                    pts_ = seg.get('points', [])
                    if len(pts_) >= 2:
                        w_ = seg.get('width', 2)
                        coords_ = []
                        for px_, py_ in pts_:
                            cx_, cy_ = tp(px_, py_)
                            coords_.extend([cx_, cy_])
                        itm = self.canvas.create_line(
                            *coords_, fill=color, width=max(1, w_ * z),
                            smooth=seg.get('smooth', False),
                            capstyle=tk.PROJECTING,
                            joinstyle=tk.MITER,
                            tags='component')
                        items.append(itm)

                # Circles (approximate as polygon)
                for circ_ in gfx.get('circles', []):
                    cx0_, cy0_, r0_ = circ_['cx'], circ_['cy'], circ_['r']
                    w_ = circ_.get('width', 2)
                    cpts_ = []
                    for a_ in range(0, 361, 10):
                        rad_ = math.radians(a_)
                        cpts_.append((cx0_ + r0_ * math.cos(rad_),
                                      cy0_ + r0_ * math.sin(rad_)))
                    coords_ = []
                    for px_, py_ in cpts_:
                        cx_, cy_ = tp(px_, py_)
                        coords_.extend([cx_, cy_])
                    itm = self.canvas.create_line(*coords_, fill=color,
                        width=max(1, w_ * z),
                        capstyle=tk.PROJECTING,
                        joinstyle=tk.MITER,
                        tags='component')
                    items.append(itm)

                # Arcs (polyline approximation)
                for arc_d_ in gfx.get('arcs', []):
                    acx_, acy_ = arc_d_['cx'], arc_d_['cy']
                    ar_ = arc_d_['r']
                    a_start_  = arc_d_.get('start', 0)
                    a_extent_ = arc_d_.get('extent', 180)
                    w_ = arc_d_.get('width', 2)
                    steps_ = max(12, int(abs(a_extent_) / 5))
                    apts_ = []
                    for i_ in range(steps_ + 1):
                        a_deg_ = a_start_ + (a_extent_ * i_ / steps_)
                        rad_ = math.radians(a_deg_)
                        apts_.append((acx_ + ar_ * math.cos(rad_),
                                      acy_ + ar_ * math.sin(rad_)))
                    coords_ = []
                    for px_, py_ in apts_:
                        cx_, cy_ = tp(px_, py_)
                        coords_.extend([cx_, cy_])
                    if len(coords_) >= 4:
                        itm = self.canvas.create_line(*coords_, fill=color,
                            width=max(1, w_ * z),
                            capstyle=tk.PROJECTING,
                            joinstyle=tk.MITER,
                            tags='component')
                        items.append(itm)

                # Rects
                for rect_ in gfx.get('rects', []):
                    rx1_, ry1_, rx2_, ry2_ = (rect_['x1'], rect_['y1'],
                                              rect_['x2'], rect_['y2'])
                    w_ = rect_.get('width', 2)
                    rpts_ = [(rx1_, ry1_), (rx2_, ry1_),
                             (rx2_, ry2_), (rx1_, ry2_), (rx1_, ry1_)]
                    coords_ = []
                    for px_, py_ in rpts_:
                        cx_, cy_ = tp(px_, py_)
                        coords_.extend([cx_, cy_])
                    itm = self.canvas.create_line(*coords_, fill=color,
                        width=max(1, w_ * z),
                        capstyle=tk.PROJECTING,
                        joinstyle=tk.MITER,
                        tags='component')
                    items.append(itm)

                # Triangles
                for tri_ in gfx.get('triangles', []):
                    pts_ = tri_.get('points', [])
                    if len(pts_) != 3:
                        continue
                    w_ = tri_.get('width', 2)
                    filled_ = bool(tri_.get('filled', False))
                    coords_ = []
                    for px_, py_ in pts_:
                        cx_, cy_ = tp(px_, py_)
                        coords_.extend([cx_, cy_])
                    itm = self.canvas.create_polygon(
                        *coords_,
                        outline=color,
                        fill=(color if filled_ else ''),
                        joinstyle=tk.MITER,
                        width=max(1, w_ * z),
                        tags='component')
                    items.append(itm)

                # Text annotations
                for txt_ in gfx.get('texts', []):
                    tx_, ty_ = tp(txt_['x'], txt_['y'])
                    fs_ = max(6, int(txt_.get('font_size', 10) * z))
                    itm = self.canvas.create_text(
                        tx_, ty_, text=txt_.get('text', ''),
                        font=('Arial', fs_), fill=color,
                        anchor=tk.CENTER, tags='component')
                    items.append(itm)

                # Port terminals and terminal name labels
                comp.terminals = []
                for port_ in sym.get('ports', []):
                    pwx_, pwy_ = comp.transform_point(port_['x'], port_['y'])
                    comp.terminals.append(self.snap(pwx_, pwy_))
                    # Draw terminal name label in gray
                    pname_ = port_.get('name', '')
                    if pname_:
                        _ldx = port_.get('label_dx', 0)
                        _ldy = port_.get('label_dy', 0)
                        _anchor = str(port_.get('label_anchor', 'center')).lower()
                        _anchor_map = {
                            'w': tk.W, 'e': tk.E, 'n': tk.N, 's': tk.S,
                            'center': tk.CENTER,
                        }
                        _label_anchor = _anchor_map.get(_anchor, tk.CENTER)
                        _label_angle = int(port_.get('label_angle', 0) or 0)
                        if _label_angle % 180 != 0:
                            _label_anchor = tk.CENTER
                        tlx_, tly_ = tp(port_['x'] + _ldx, port_['y'] + _ldy)
                        tsx_, tsy_ = tp(port_['x'], port_['y'])
                        itm = self.canvas.create_text(
                            tlx_, tly_, text=pname_,
                            font=('Arial', max(5, int(7 * z))),
                            fill='#888888', anchor=_label_anchor,
                            angle=_label_angle,
                            tags=('component', 'terminal_label'))
                        if _label_angle % 180 != 0 and _ldy != 0:
                            bb = self.canvas.bbox(itm)
                            if bb:
                                clearance_px = abs(_ldy) * z
                                if _ldy < 0:
                                    target_top = tsy_ + clearance_px
                                    adjust_dy = target_top - bb[1]
                                else:
                                    target_bottom = tsy_ - clearance_px
                                    adjust_dy = target_bottom - bb[3]
                                if abs(adjust_dy) > 0.01:
                                    self.canvas.move(itm, 0, adjust_dy)
                        items.append(itm)

                # Cell label (cell_name shown on symbol body)
                if not ghost:
                    _cl = sym.get('cell_label', {})
                    if _cl.get('show', True) and comp.cell_name:
                        ctx_, cty_ = tp(_cl.get('dx', 14), _cl.get('dy', -8))
                        c_anchor_ = tk.E if comp.flip_h else tk.W
                        _cell_label_color = comp.color or '#886600'
                        itm = self.canvas.create_text(
                            ctx_, cty_, text=comp.cell_name,
                            font=('Arial', max(6, int(8 * z)), 'italic'),
                            fill=_cell_label_color, anchor=c_anchor_,
                            tags=('component', 'cell_label_export'))
                        items.append(itm)

        # ── Terminal dots ──────────────────────────────────────────────────
        for wx, wy in comp.terminals:
            term_dot(wx, wy)

        # ── Instance name label for non-Port components ────────────────────
        if comp.instance_name and not ghost and ct != 'Port':
            if ct == 'LibInst' and comp.lib_sym_data:
                _il = comp.lib_sym_data.get('instance_label', {})
                if not _il.get('show', True):
                    lbl_x_off = lbl_y_off = None
                else:
                    lbl_x_off = _il.get('dx', 14)
                    lbl_y_off = _il.get('dy', -22)
            else:
                lbl_x_off = 24 if ct in ('VSource', 'ISource', 'Diode', 'Capacitor') else 14
                lbl_y_off = -22
            if lbl_x_off is not None and lbl_y_off is not None:
                tx, ty = tp(lbl_x_off, lbl_y_off)
                name_anchor = tk.E if comp.flip_h else tk.W
                _inst_name_color = comp.color or '#0000aa'
                t_item = self.canvas.create_text(
                    tx, ty,
                    text=comp.instance_name,
                    font=('Arial', max(7, int(9 * z)), 'bold'),
                    fill=_inst_name_color, anchor=name_anchor,
                    tags=('component', 'instance_label_export'))
                items.append(t_item)
                comp.text_item = t_item

        # ── Displayed parameters (built-in components) ────────────────────
        if not ghost and ct not in ('Port', 'LibInst') and comp.param_display:
            _PARAM_FMT = {
                'value':      lambda c: c.value,
                'model':      lambda c: c.mos_params.get('model', ''),
                'width':      lambda c: f"W={c.mos_params.get('width', '')}",
                'length':     lambda c: f"L={c.mos_params.get('length', '')}",
                'multiplier': lambda c: f"m={c.mos_params.get('multiplier', '')}",
                'nf':         lambda c: f"nf={c.mos_params.get('nf', '')}",
            }
            param_anchor = tk.E if comp.flip_h else tk.W
            lbl_x_off = 24 if ct in ('VSource', 'ISource', 'Diode', 'Capacitor') else 14
            py = -8
            for key, fmt in _PARAM_FMT.items():
                if comp.param_display.get(key):
                    val_str = fmt(comp)
                    if val_str:
                        ptx, pty = tp(lbl_x_off, py)
                        _param_color = comp.color or '#006600'
                        itm = self.canvas.create_text(
                            ptx, pty, text=val_str,
                            font=('Arial', max(6, int(8 * z))),
                            fill=_param_color, anchor=param_anchor,
                            tags=('component', 'property_label_export'))
                        items.append(itm)
                        py += 14

        # ── Library instance property labels ──────────────────────────────
        if not ghost and ct == 'LibInst' and comp.lib_props:
            _panch = (comp.lib_sym_data or {}).get('property_anchor', {})
            _panx = _panch.get('dx', 14)
            _pany = _panch.get('dy', -8)
            param_anchor = tk.E if comp.flip_h else tk.W
            py = _pany
            for _pkey, _pdata in comp.lib_props.items():
                if _pdata.get('visible', False):
                    _pval = _pdata.get('value', '')
                    if _pval:
                        ptx, pty = tp(_panx, py)
                        _lib_prop_color = comp.color or '#006600'
                        itm = self.canvas.create_text(
                            ptx, pty, text=f'{_pkey}={_pval}',
                            font=('Arial', max(6, int(8 * z))),
                            fill=_lib_prop_color, anchor=param_anchor,
                            tags=('component', 'property_label_export'))
                        items.append(itm)
                        py -= 14

        if ghost:
            self.ghost_items.extend(items)
        else:
            comp.canvas_items = items

        return items

    # ══════════════════════════════════════════════ Component draw/redraw ════

    def draw_component(self, comp):
        for item in comp.canvas_items:
            self.canvas.delete(item)
        if comp.text_item and comp.text_item not in comp.canvas_items:
            self.canvas.delete(comp.text_item)
        comp.canvas_items = []
        comp.text_item    = None

        if comp.selected:
            color = '#cc0000'
        elif comp.instance_name and comp.instance_name in self._cg_highlighted_names:
            color = '#0055cc'
        elif (comp.comp_type == 'Port' and comp.instance_name
              and comp.instance_name in self._cg_highlighted_nets):
            color = '#0055cc'
        else:
            color = comp.color or 'black'
        self._render(comp, color=color, ghost=False)

        tag = f'comp_{id(comp)}'
        for item in comp.canvas_items:
            self.canvas.addtag_withtag(tag, item)
        self.canvas.tag_bind(
            tag, '<Button-1>',
            lambda e, c=comp: self.click_component(e, c))

    def redraw_component(self, comp):
        self.draw_component(comp)

    # ══════════════════════════════════════════════════ Junction drawing ════

    def draw_junction(self, junc):
        """Draw a single manually placed Junction object onto the canvas."""
        if junc.canvas_item:
            self.canvas.delete(junc.canvas_item)
        z = self.zoom
        r = 5 * z
        cx, cy = junc.x * z, -junc.y * z
        color = '#cc0000' if junc.selected else (junc.color or 'black')
        junc.canvas_item = self.canvas.create_oval(
            cx - r, cy - r, cx + r, cy + r,
            fill=color, outline=color, tags='junction_manual')
        self.canvas.tag_bind(
            junc.canvas_item, '<Button-1>',
            lambda e, j=junc: self.click_junction(e, j))

    def place_junction(self, x, y):
        """Place a manual junction dot at (x, y), avoiding duplicates.
        If (x,y) lies on the interior of any wire, that wire is split in two."""
        for j in self.junctions:
            if j.x == x and j.y == y:
                self.status_var.set("Junction already exists here.")
                return
        self._snapshot()
        junc = Junction(x, y)
        self.junctions.append(junc)
        # Split any wire whose interior passes through the junction point
        split_any = False
        for w in list(self.wires):
            if self._point_on_segment_interior(x, y, w):
                net = w.net_name
                w1 = Wire(w.x1, w.y1, x, y);  w1.net_name = net
                w2 = Wire(x, y, w.x2, w.y2);  w2.net_name = net
                idx = self.wires.index(w)
                for item in (w.canvas_item, w.label_item):
                    if item:
                        self.canvas.delete(item)
                self.wires.remove(w)
                self.wires.insert(idx, w2)
                self.wires.insert(idx, w1)
                split_any = True
        if split_any:
            self.full_redraw()
        else:
            self.draw_junction(junc)
            self._prune_invalid_junctions()
        if any(j.x == x and j.y == y for j in self.junctions):
            self.status_var.set(f"Junction placed at ({x}, {y}).")
        else:
            self.status_var.set("Junction requires 3 or more wires at that point.")
        self.select_tool('Select')

    def place_junction_at_cursor(self):
        """If cursor is at a wire crossing, place a junction immediately.
        Otherwise enter Junction placement mode as usual."""
        x, y = self._cursor_x, self._cursor_y
        # Count how many wires pass through this point (endpoint or interior)
        wires_here = []
        for wire in self.wires:
            at_ep = ((wire.x1 == x and wire.y1 == y) or
                     (wire.x2 == x and wire.y2 == y))
            at_int = self._point_on_segment_interior(x, y, wire)
            if at_ep or at_int:
                wires_here.append(wire)
        if len(wires_here) >= 2:
            self.place_junction(x, y)
        else:
            self.select_tool('Junction')

    # ════════════════════════════════════════════════════════ Wire draw ════

    def draw_wire(self, wire):
        if wire.canvas_item:
            self.canvas.delete(wire.canvas_item)
        if wire.label_item:
            self.canvas.delete(wire.label_item)

        z     = self.zoom
        is_net_hl = bool(self._cg_highlighted_nets) and wire.net_name in self._cg_highlighted_nets
        base_color = wire.color or 'black'
        color = '#cf00ff' if (wire.selected or is_net_hl) else base_color
        wire.canvas_item = self.canvas.create_line(
            wire.x1 * z, -wire.y1 * z,
            wire.x2 * z, -wire.y2 * z,
            fill=color, width=max(1, 2 * z), tags='wire')

        if wire.net_name and wire.net_name_manual:
            mx, my = wire.midpoint()
            is_vert = (wire.x1 == wire.x2)
            if wire.label_dx is not None and wire.label_dy is not None:
                lx = (mx + wire.label_dx) * z
                ly = -(my + wire.label_dy) * z
            else:
                lx = mx * z + (8 * z if is_vert else 0)
                ly = -my * z + (0 if is_vert else -8 * z)
            wire.label_item = self.canvas.create_text(
                lx, ly,
                text=wire.net_name,
                angle=(90 if is_vert else 0),
                font=('Arial', max(6, int(8 * z))),
                fill=color, tags='wire_label')
        else:
            wire.label_item = None

        self.canvas.tag_bind(
            wire.canvas_item, '<Button-1>',
            lambda e, w=wire: self.click_wire(e, w))

    # ══════════════════════════════════════════════════════ Auto junctions ════

    def _point_on_segment_coords(self, px, py, x1, y1, x2, y2):
        """Like _point_on_segment_interior but takes raw coord pairs."""
        if px == x1 and py == y1:
            return False
        if px == x2 and py == y2:
            return False
        dx = x2 - x1
        dy = y2 - y1
        cross = (px - x1) * dy - (py - y1) * dx
        if abs(cross) > 0.5:
            return False
        if dx != 0:
            t = (px - x1) / dx
        elif dy != 0:
            t = (py - y1) / dy
        else:
            return False
        return 0.0 < t < 1.0

    def _point_on_segment_interior(self, px, py, wire):
        if (px == wire.x1 and py == wire.y1):
            return False
        if (px == wire.x2 and py == wire.y2):
            return False
        dx = wire.x2 - wire.x1
        dy = wire.y2 - wire.y1
        cross = (px - wire.x1) * dy - (py - wire.y1) * dx
        if abs(cross) > 0.5:
            return False
        if dx != 0:
            t = (px - wire.x1) / dx
        elif dy != 0:
            t = (py - wire.y1) / dy
        else:
            return False
        return 0.0 < t < 1.0

    def draw_auto_junctions(self):
        """Draw junction dots automatically at T-junctions and multi-wire nodes.

        Two cases are handled:
        1. A wire endpoint lies on the interior of another wire (classic T).
        2. Three or more wire endpoints meet at the same point (formed when a
           new wire branches off an existing corner/node).
        """
        self.canvas.delete("junction_auto")
        z = self.zoom

        junction_points = self._auto_junction_points()

        for (x, y) in junction_points:
            r = 5 * z
            self.canvas.create_oval(
                x*z - r, -y*z - r, x*z + r, -y*z + r,
                fill='black', outline='black', tags='junction_auto')

    def _auto_junction_points(self):
        endpoint_count: dict = {}
        for wire in self.wires:
            for pt in ((wire.x1, wire.y1), (wire.x2, wire.y2)):
                endpoint_count[pt] = endpoint_count.get(pt, 0) + 1

        all_endpoints = set(endpoint_count)
        junction_points = set()

        for pt in all_endpoints:
            px, py = pt
            for wire in self.wires:
                if self._point_on_segment_interior(px, py, wire):
                    junction_points.add(pt)
                    break

        for pt, count in endpoint_count.items():
            if count >= 3:
                junction_points.add(pt)

        return junction_points

    def _manual_junction_at(self, x, y):
        for j in self.junctions:
            if j.x == x and j.y == y:
                return j
        return None

    def _promote_auto_junction(self, x, y):
        existing = self._manual_junction_at(x, y)
        if existing is not None:
            return existing
        j = Junction(x, y)
        self.junctions.append(j)
        return j

    def _hit_auto_junction(self, cx, cy):
        r = 7 * self.zoom
        for x, y in self._auto_junction_points():
            if self._manual_junction_at(x, y) is not None:
                continue
            if math.hypot(cx - x * self.zoom, cy + y * self.zoom) < r:
                return (x, y)
        return None

    # ══════════════════════════════════════════════════════ Hit testing ════

    def _hit_component(self, comp, cx, cy):
        if comp.comp_type == 'LibInst' and comp.lib_sym_data:
            # Use transformed bounding box from symbol.json boundary
            bnd = comp.lib_sym_data.get('boundary', {})
            if bnd:
                lx1, ly1 = bnd.get('x1', -40), bnd.get('y1', 40)
                lx2, ly2 = bnd.get('x2',  40), bnd.get('y2', -40)
                # Build four corners and transform each
                z = self.zoom
                corners = [(lx1, ly1), (lx2, ly1), (lx2, ly2), (lx1, ly2)]
                xs = [comp.transform_point(lx, ly)[0] * z for lx, ly in corners]
                ys = [-comp.transform_point(lx, ly)[1] * z for lx, ly in corners]
                return min(xs) <= cx <= max(xs) and min(ys) <= cy <= max(ys)
        return math.hypot(cx - comp.x * self.zoom,
                          cy + comp.y * self.zoom) < 42 * self.zoom

    def _hit_wire(self, wire, cx, cy, thr=6):
        z  = self.zoom
        x1, y1 = wire.x1 * z, -wire.y1 * z
        x2, y2 = wire.x2 * z, -wire.y2 * z
        dx, dy = x2 - x1, y2 - y1
        lsq = dx*dx + dy*dy
        if lsq == 0:
            return math.hypot(cx - x1, cy - y1) < thr
        t = max(0.0, min(1.0, ((cx-x1)*dx + (cy-y1)*dy) / lsq))
        return math.hypot(cx - (x1+t*dx), cy - (y1+t*dy)) < thr

    def _hit_junction(self, junc, cx, cy):
        r = 7 * self.zoom
        return math.hypot(cx - junc.x * self.zoom,
                          cy + junc.y * self.zoom) < r

    def _hit_text_note(self, note, cx, cy):
        """Return True if canvas point (cx, cy) falls inside the text note's bounding box."""
        if note.canvas_item is None:
            return False
        try:
            x1, y1, x2, y2 = self.canvas.bbox(note.canvas_item)
            return x1 <= cx <= x2 and y1 <= cy <= y2
        except Exception:
            return False

    def _hit_wire_label(self, wire, cx, cy):
        """Return True if canvas point (cx, cy) falls inside the wire label's bounding box."""
        if wire.label_item is None:
            return False
        try:
            x1, y1, x2, y2 = self.canvas.bbox(wire.label_item)
            return x1 <= cx <= x2 and y1 <= cy <= y2
        except Exception:
            return False

    # ══════════════════════════════════════════════ Net hover highlight ════

    def _toggle_net_highlight(self):
        self._net_highlight_enabled = not self._net_highlight_enabled
        if self._net_highlight_enabled:
            self._net_hl_btn_var.set('Net Highlight: ON')
            self._net_hl_btn.config(bg='#E1BEE7', fg='#6A1B9A')
        else:
            self._net_hl_btn_var.set('Net Highlight: OFF')
            self._net_hl_btn.config(bg='#e0e0e0', fg='#888888')
            self._clear_net_highlight()

    def _connected_wires(self, seed_wire):
        """Return the set of all Wire objects transitively connected to seed_wire."""
        result = set()
        stack = [seed_wire]
        while stack:
            w = stack.pop()
            if w in result:
                continue
            result.add(w)
            for ex, ey in [(w.x1, w.y1), (w.x2, w.y2)]:
                for other in self.wires:
                    if other in result:
                        continue
                    if ((other.x1 == ex and other.y1 == ey) or
                            (other.x2 == ex and other.y2 == ey) or
                            self._point_on_segment_interior(ex, ey, other) or
                            self._point_on_segment_interior(other.x1, other.y1, w) or
                            self._point_on_segment_interior(other.x2, other.y2, w)):
                        stack.append(other)
        return result

    def _net_wires(self, seed_wire):
        """Return all wires on the same net as seed_wire.

        Combines physical connectivity (drawn connections) with net-name
        equality so that wires labelled with the same name highlight together
        even when there is no drawn wire between them.
        """
        # 1. All physically connected wires
        connected = self._connected_wires(seed_wire)

        # 2. Determine the net name of this group (after propagation)
        net_name = None
        for w in connected:
            if w.net_name:
                net_name = w.net_name
                break

        # 3. If there is a net name, also include all wires elsewhere that
        #    share it (they may be on a disjoint but identically named net)
        if net_name:
            for w in self.wires:
                if w.net_name == net_name:
                    if w not in connected:
                        connected |= self._connected_wires(w)

        return connected

    def _apply_net_highlight(self, wire):
        """Draw a purple glow behind all wires and ports sharing wire's net."""
        self._clear_net_highlight()
        self._net_hover_wire = wire
        z = self.zoom
        glow_w = max(6, int(10 * z))
        net_wires = self._net_wires(wire)

        # Glow lines behind each wire in the net
        for w in net_wires:
            itm = self.canvas.create_line(
                w.x1 * z, -w.y1 * z, w.x2 * z, -w.y2 * z,
                fill='#cc66ff', width=glow_w,
                capstyle='round', stipple='gray50', tags='net_highlight')
            self._net_hover_items.append(itm)
            if w.canvas_item:
                self.canvas.tag_lower(itm, w.canvas_item)

        # Highlight Port shape polygons for Port components on this net
        net_pts = set()
        for w in net_wires:
            net_pts.add((w.x1, w.y1))
            net_pts.add((w.x2, w.y2))
        for comp in self.components:
            if comp.comp_type == 'Port' and comp.canvas_items:
                on_net = any((tx, ty) in net_pts for tx, ty in comp.terminals)
                if not on_net and comp.instance_name:
                    on_net = any(w.net_name == comp.instance_name
                                 for w in net_wires)
                if on_net:
                    poly_id = comp.canvas_items[0]
                    coords = self.canvas.coords(poly_id)
                    if coords:
                        itm = self.canvas.create_polygon(
                            *coords,
                            fill='#cc66ff', outline='#aa44ee',
                            stipple='gray50', tags='net_highlight')
                        self._net_hover_items.append(itm)
                        self.canvas.tag_lower(itm, poly_id)
                    # Dashed bounding box around the whole port shape
                    xs = [coords[i]     for i in range(0, len(coords), 2)]
                    ys = [coords[i + 1] for i in range(0, len(coords), 2)]
                    if xs and ys:
                        PAD = 4 * z
                        box = self.canvas.create_rectangle(
                            min(xs) - PAD, min(ys) - PAD,
                            max(xs) + PAD, max(ys) + PAD,
                            outline='#aa44ee', width=max(1, int(2 * z)),
                            dash=(6, 4), fill='', tags='net_highlight')
                        self._net_hover_items.append(box)
                        self.canvas.tag_lower(box, comp.canvas_items[0])

    def _clear_net_highlight(self):
        for itm in self._net_hover_items:
            self.canvas.delete(itm)
        self._net_hover_items = []
        self._net_hover_wire  = None
        self._net_hover_port  = None

    # ════════════════════════════════════════════════════ Click handlers ════

    def click_component(self, event, comp):
        if self.current_tool == 'Annotate':
            return
        # Ctrl+click is handled by on_ctrl_click_start; skip here so the
        # canvas-level binding can toggle the component cleanly.
        if event.state & 0x4:  # Control held
            return
        # If this component is part of a multi-selection keep it and start a
        # group drag (on_drag_motion will do the actual move).
        if comp in self._multi_sel_comps:
            self._multi_drag_anchor = (self._cursor_x, self._cursor_y)
            self._multi_drag_active = False
            self._drag_comp = None   # prevent single-comp drag
            return
        if self.current_tool not in self.COMPONENT_TYPES + ['Wire']:
            self.deselect_all()
            self.selected_component = comp
            comp.selected = True
            self.redraw_component(comp)
            self.show_properties(comp)
            self._drag_comp = comp   # enable drag from this click
            self.status_var.set(
                f"Selected: {comp.instance_name} ({comp.comp_type})")

    def click_wire(self, event, wire):
        if self.current_tool == 'Annotate':
            return
        # Ctrl+click is handled by on_ctrl_click_start at canvas level.
        if event.state & 0x4:  # Control held
            return
        # Label-queue clicks are handled with priority in on_click; skip here.
        if self._label_queue:
            return
        # If this wire is part of a multi-selection keep it and start a group drag.
        if wire in self._multi_sel_wires:
            self._multi_drag_anchor = (self._cursor_x, self._cursor_y)
            self._multi_drag_active = False
            self._drag_comp = None
            return
        if self.current_tool not in self.COMPONENT_TYPES + ['Wire']:
            self.deselect_all()
            self.selected_wire = wire
            wire.selected = True
            self.draw_wire(wire)
            self.show_wire_properties(wire)

            # Decide: endpoint-stretch or body-drag?
            z   = self.zoom
            cx  = self.canvas.canvasx(event.x)
            cy  = self.canvas.canvasy(event.y)
            ep1 = math.hypot(cx - wire.x1 * z, cy + wire.y1 * z)
            ep2 = math.hypot(cx - wire.x2 * z, cy + wire.y2 * z)
            EP_THR = 10  # pixels
            if ep1 < EP_THR or ep2 < EP_THR:
                # Endpoint stretch mode
                self._stretch_wire   = wire
                self._stretch_endpt  = 1 if ep1 <= ep2 else 2
                self._stretch_active = False
                self.status_var.set(
                    f"Wire endpoint selected – drag to stretch")
            else:
                # Body drag mode
                self._drag_wire        = wire
                self._drag_wire_origin = (wire.x1, wire.y1, wire.x2, wire.y2)
                self.status_var.set(
                    f"Wire selected  net: {wire.net_name or '(unnamed)'}  – drag to move")

    def click_junction(self, event, junc):
        if self.current_tool == 'Annotate':
            return
        if event.state & 0x4:  # Control held — handled by canvas-level binding
            return
        if self.current_tool not in self.COMPONENT_TYPES + ['Wire']:
            self.deselect_all()
            self.selected_junction = junc
            junc.selected = True
            self.draw_junction(junc)
            self.status_var.set(
                f"Junction selected at ({junc.x}, {junc.y})  –  press D to delete")

    # ══════════════════════════════════════════ Text Notes ════

    def draw_text_note(self, note):
        """Render a TextNote on the canvas."""
        if note.canvas_item:
            self.canvas.delete(note.canvas_item)
        z = self.zoom
        cx, cy = note.x * z, -note.y * z
        color = '#cc0000' if note.selected else (note.color or '#333333')
        fs = max(7, int(note.font_size * z))
        ff = ('Arial', fs, 'bold') if note.font_bold else ('Arial', fs)
        note.canvas_item = self.canvas.create_text(
            cx, cy, text=note.text,
            font=ff,
            fill=color, anchor=tk.W,
            justify=tk.LEFT,
            tags='text_note')

    def _ann_shape_bbox(self, ann):
        x1, x2 = (ann.x1, ann.x2) if ann.x1 <= ann.x2 else (ann.x2, ann.x1)
        y1, y2 = (ann.y1, ann.y2) if ann.y1 <= ann.y2 else (ann.y2, ann.y1)
        return x1, y1, x2, y2

    def _ann_circle_geom(self, ann):
        cx = (ann.x1 + ann.x2) / 2
        cy = (ann.y1 + ann.y2) / 2
        r = min(abs(ann.x2 - ann.x1), abs(ann.y2 - ann.y1)) / 2
        return cx, cy, r

    def draw_annotation(self, ann):
        """Render a schematic annotation (non-electrical, gray)."""
        for it in ann.canvas_items:
            self.canvas.delete(it)
        ann.canvas_items = []

        z = self.zoom
        dash = (6, 4) if ann.dashed else None
        color = ann.color or '#777777'
        width = max(1, 2 * z)
        x1c, y1c = ann.x1 * z, -ann.y1 * z
        x2c, y2c = ann.x2 * z, -ann.y2 * z

        if ann.kind == 'line':
            it = self.canvas.create_line(
                x1c, y1c, x2c, y2c,
                fill=color, width=width, dash=dash,
                tags='annotation')
            ann.canvas_items.append(it)
        elif ann.kind == 'arrow':
            it = self.canvas.create_line(
                x1c, y1c, x2c, y2c,
                fill=color, width=width, dash=dash,
                arrow=tk.LAST, arrowshape=(10, 12, 4),
                tags='annotation')
            ann.canvas_items.append(it)
        elif ann.kind == 'rect':
            bx1, by1, bx2, by2 = self._ann_shape_bbox(ann)
            it = self.canvas.create_rectangle(
                bx1 * z, -by1 * z, bx2 * z, -by2 * z,
                outline=color, width=width, dash=dash,
                tags='annotation')
            ann.canvas_items.append(it)
        elif ann.kind == 'ellipse':
            bx1, by1, bx2, by2 = self._ann_shape_bbox(ann)
            it = self.canvas.create_oval(
                bx1 * z, -by1 * z, bx2 * z, -by2 * z,
                outline=color, width=width, dash=dash,
                tags='annotation')
            ann.canvas_items.append(it)
        elif ann.kind == 'circle':
            cx, cy, r = self._ann_circle_geom(ann)
            it = self.canvas.create_oval(
                (cx - r) * z, -(cy - r) * z,
                (cx + r) * z, -(cy + r) * z,
                outline=color, width=width, dash=dash,
                tags='annotation')
            ann.canvas_items.append(it)

        if ann.selected and ann.kind in ('line', 'arrow', 'rect'):
            handles = []
            if ann.kind in ('line', 'arrow'):
                handles = [(ann.x1, ann.y1), (ann.x2, ann.y2)]
            else:
                handles = [(ann.x1, ann.y1), (ann.x2, ann.y1),
                           (ann.x1, ann.y2), (ann.x2, ann.y2)]
            hr = max(3, int(4 * z))
            for hx, hy in handles:
                hxc, hyc = hx * z, -hy * z
                it = self.canvas.create_rectangle(
                    hxc - hr, hyc - hr, hxc + hr, hyc + hr,
                    fill=color, outline='#555555',
                    tags='annotation')
                ann.canvas_items.append(it)

    def _draw_annotation_ghost(self, kind, x1, y1, x2, y2, dashed=True):
        self._clear_ghost()
        z = self.zoom
        dash = (6, 4) if dashed else None
        color = '#888888'
        width = max(1, 2 * z)
        x1c, y1c = x1 * z, -y1 * z
        x2c, y2c = x2 * z, -y2 * z
        if kind == 'line':
            it = self.canvas.create_line(x1c, y1c, x2c, y2c,
                                         fill=color, width=width,
                                         dash=dash, tags='ghost')
            self.ghost_items.append(it)
        elif kind == 'arrow':
            it = self.canvas.create_line(x1c, y1c, x2c, y2c,
                                         fill=color, width=width,
                                         dash=dash,
                                         arrow=tk.LAST,
                                         arrowshape=(10, 12, 4),
                                         tags='ghost')
            self.ghost_items.append(it)
        elif kind == 'rect':
            bx1, by1 = (x1, y1)
            bx2, by2 = (x2, y2)
            if bx1 > bx2:
                bx1, bx2 = bx2, bx1
            if by1 > by2:
                by1, by2 = by2, by1
            it = self.canvas.create_rectangle(
                bx1 * z, -by1 * z, bx2 * z, -by2 * z,
                outline=color, width=width, dash=dash, tags='ghost')
            self.ghost_items.append(it)
        elif kind == 'ellipse':
            bx1, by1 = (x1, y1)
            bx2, by2 = (x2, y2)
            if bx1 > bx2:
                bx1, bx2 = bx2, bx1
            if by1 > by2:
                by1, by2 = by2, by1
            it = self.canvas.create_oval(
                bx1 * z, -by1 * z, bx2 * z, -by2 * z,
                outline=color, width=width, dash=dash, tags='ghost')
            self.ghost_items.append(it)
        elif kind == 'circle':
            cx = (x1 + x2) / 2
            cy = (y1 + y2) / 2
            r = min(abs(x2 - x1), abs(y2 - y1)) / 2
            it = self.canvas.create_oval(
                (cx - r) * z, -(cy - r) * z,
                (cx + r) * z, -(cy + r) * z,
                outline=color, width=width, dash=dash, tags='ghost')
            self.ghost_items.append(it)

    def _hit_annotation_handle(self, ann, cx, cy):
        thr = max(7, int(8 * self.zoom))
        z = self.zoom
        if ann.kind in ('line', 'arrow'):
            p1 = (ann.x1 * z, -ann.y1 * z)
            p2 = (ann.x2 * z, -ann.y2 * z)
            if math.hypot(cx - p1[0], cy - p1[1]) <= thr:
                return 'p1'
            if math.hypot(cx - p2[0], cy - p2[1]) <= thr:
                return 'p2'
        elif ann.kind == 'rect':
            corners = [
                ('c1', ann.x1 * z, -ann.y1 * z),
                ('c2', ann.x2 * z, -ann.y1 * z),
                ('c3', ann.x1 * z, -ann.y2 * z),
                ('c4', ann.x2 * z, -ann.y2 * z),
            ]
            for tag, xh, yh in corners:
                if math.hypot(cx - xh, cy - yh) <= thr:
                    return tag
        return None

    def _hit_annotation(self, ann, cx, cy):
        z = self.zoom
        thr = max(6, int(6 * z))
        if ann.kind in ('line', 'arrow'):
            x1, y1 = ann.x1 * z, -ann.y1 * z
            x2, y2 = ann.x2 * z, -ann.y2 * z
            dx, dy = x2 - x1, y2 - y1
            lsq = dx * dx + dy * dy
            if lsq == 0:
                return math.hypot(cx - x1, cy - y1) <= thr
            t = max(0.0, min(1.0, ((cx - x1) * dx + (cy - y1) * dy) / lsq))
            px = x1 + t * dx
            py = y1 + t * dy
            return math.hypot(cx - px, cy - py) <= thr
        if ann.kind == 'rect':
            x1, y1, x2, y2 = self._ann_shape_bbox(ann)
            x1c, y1c = x1 * z, -y1 * z
            x2c, y2c = x2 * z, -y2 * z
            left, right = min(x1c, x2c), max(x1c, x2c)
            top, bot = min(y1c, y2c), max(y1c, y2c)
            on_h = left - thr <= cx <= right + thr and (
                abs(cy - top) <= thr or abs(cy - bot) <= thr)
            on_v = top - thr <= cy <= bot + thr and (
                abs(cx - left) <= thr or abs(cx - right) <= thr)
            return on_h or on_v
        if ann.kind == 'ellipse':
            x1, y1, x2, y2 = self._ann_shape_bbox(ann)
            cx0 = (x1 + x2) / 2
            cy0 = (y1 + y2) / 2
            rx = max(1e-6, abs(x2 - x1) / 2)
            ry = max(1e-6, abs(y2 - y1) / 2)
            lx, ly = cx / z, -cy / z
            v = ((lx - cx0) / rx) ** 2 + ((ly - cy0) / ry) ** 2
            return abs(v - 1.0) <= 0.25
        if ann.kind == 'circle':
            cx0, cy0, r = self._ann_circle_geom(ann)
            lx, ly = cx / z, -cy / z
            return abs(math.hypot(lx - cx0, ly - cy0) - r) <= max(1.0, thr / z)
        return False

    def open_annotation_dialog(self, event=None):
        dlg = tk.Toplevel(self.root)
        dlg.title('Annotation Tool')
        dlg.resizable(False, False)
        dlg.transient(self.root)
        dlg.grab_set()

        tk.Label(dlg, text='Shape:', font=('Arial', 10)).grid(
            row=0, column=0, sticky=tk.W, padx=10, pady=(10, 4))
        kind_var = tk.StringVar(value='rect')
        ttk.Combobox(dlg, textvariable=kind_var,
                     values=['rect', 'line', 'circle', 'ellipse', 'arrow'],
                     state='readonly', width=14).grid(
            row=0, column=1, sticky=tk.W, padx=10, pady=(10, 4))

        tk.Label(dlg, text='Line style:', font=('Arial', 10)).grid(
            row=1, column=0, sticky=tk.W, padx=10, pady=4)
        style_var = tk.StringVar(value='dashed')
        st_frm = tk.Frame(dlg)
        st_frm.grid(row=1, column=1, sticky=tk.W, padx=10, pady=4)
        tk.Radiobutton(st_frm, text='Dashed', value='dashed',
                       variable=style_var).pack(side=tk.LEFT)
        tk.Radiobutton(st_frm, text='Solid', value='solid',
                       variable=style_var).pack(side=tk.LEFT, padx=(8, 0))

        def _ok(evt=None):
            self._ann_pending_kind = kind_var.get()
            self._ann_pending_dashed = (style_var.get() == 'dashed')
            self._ann_start = None
            dlg.destroy()
            self.select_tool('Annotate')
            self.status_var.set(
                f"Annotate ({self._ann_pending_kind}, "
                f"{'dashed' if self._ann_pending_dashed else 'solid'}) – "
                "click start point")

        def _cancel(evt=None):
            dlg.destroy()

        btns = tk.Frame(dlg)
        btns.grid(row=2, column=0, columnspan=2, padx=10, pady=(8, 10), sticky=tk.W)
        tk.Button(btns, text='OK', command=_ok,
                  bg='#C8E6C9', fg='#1B5E20').pack(side=tk.LEFT, padx=(0, 5))
        tk.Button(btns, text='Cancel', command=_cancel).pack(side=tk.LEFT)
        dlg.bind('<Return>', _ok)
        dlg.bind('<Escape>', _cancel)

    def _handle_annotate_click(self, x, y):
        if self._ann_start is None:
            self._ann_start = (x, y)
            self.status_var.set(
                f"Annotate ({self._ann_pending_kind}) – click end point")
            return

        x1, y1 = self._ann_start
        self._ann_start = None
        self._clear_ghost()
        if x1 == x and y1 == y:
            return
        self._snapshot()
        ann = Annotation(self._ann_pending_kind, x1, y1, x, y,
                         self._ann_pending_dashed)
        self.annotations.append(ann)
        self.draw_annotation(ann)
        self.status_var.set("Annotation placed")

    def _start_inline_wire_label_edit(self, wire):
        """Place a canvas Entry widget over a wire net label for in-place renaming.
        Applies the same net-merge / collision checks as edit_wire_dialog."""
        if wire.label_item is None:
            return
        try:
            bx1, by1, bx2, by2 = self.canvas.bbox(wire.label_item)
        except Exception:
            return

        z  = self.zoom
        fs = max(7, int(8 * z))
        wx_off = self.canvas.canvasx(0)
        wy_off = self.canvas.canvasy(0)
        ex = bx1 - wx_off
        ey = by1 - wy_off

        entry_var = tk.StringVar(value=wire.net_name)
        ent = tk.Entry(self.canvas, textvariable=entry_var,
                       font=('Arial', fs), bd=1, relief=tk.SOLID,
                       width=max(8, int((bx2 - bx1 + 24) / max(1, fs * 0.6))))
        ent.place(x=ex, y=ey)
        ent.focus_set()
        ent.select_range(0, tk.END)

        committed = [False]

        def _commit(evt=None):
            if committed[0]:
                return
            committed[0] = True
            name = entry_var.get().strip()
            ent.destroy()
            if name == wire.net_name:
                self.draw_wire(wire)
                return 'break'
            self._snapshot()
            wire.net_name        = name
            wire.net_name_manual = bool(name)
            self._maybe_prompt_net_merge(wire)
            self.full_redraw()
            self.show_wire_properties(wire)
            return 'break'

        def _cancel(evt=None):
            if committed[0]:
                return
            committed[0] = True
            ent.destroy()
            self.draw_wire(wire)
            return 'break'

        ent.bind('<Return>',   _commit)
        ent.bind('<KP_Enter>', _commit)
        ent.bind('<Escape>',   _cancel)
        ent.bind('<FocusOut>', _commit)

    def _start_inline_text_edit(self, note):
        if note.canvas_item is None:
            self.draw_text_note(note)
        try:
            bx1, by1, bx2, by2 = self.canvas.bbox(note.canvas_item)
        except Exception:
            return
        z  = self.zoom
        fs = max(7, int(note.font_size * z))
        ef = ('Arial', fs, 'bold') if note.font_bold else ('Arial', fs)
        # Convert canvas coords to canvas widget coords (account for scrolling)
        wx_off = self.canvas.canvasx(0)
        wy_off = self.canvas.canvasy(0)
        ex = bx1 - wx_off
        ey = by1 - wy_off
        entry_px_w = max(120, bx2 - bx1 + 24)
        # Use a Text widget to support multi-line notes
        txt_w = tk.Text(self.canvas,
                        font=ef,
                        width=max(12, int(entry_px_w / max(1, fs * 0.6))),
                        height=max(1, note.text.count('\n') + 1),
                        bd=1, relief=tk.SOLID, wrap=tk.NONE)
        txt_w.insert('1.0', note.text)
        txt_w.place(x=ex, y=ey)
        txt_w.focus_set()
        txt_w.tag_add(tk.SEL, '1.0', tk.END)

        committed = [False]

        def _commit(evt=None):
            if committed[0]:
                return
            committed[0] = True
            new_text = txt_w.get('1.0', 'end-1c')
            txt_w.destroy()
            if new_text != note.text:
                self._snapshot()
                note.text = new_text
            note.selected = False
            self.draw_text_note(note)
            return 'break'

        def _cancel(evt=None):
            if committed[0]:
                return
            committed[0] = True
            txt_w.destroy()
            self.draw_text_note(note)
            return 'break'

        def _commit_enter(evt=None):
            # Ctrl+Enter commits; plain Enter inserts a newline
            return _commit(evt)

        txt_w.bind('<Control-Return>', _commit_enter)
        txt_w.bind('<KP_Enter>',       _commit)
        txt_w.bind('<Escape>',         _cancel)
        txt_w.bind('<FocusOut>',       _commit)

    def show_help_dialog(self):
        """Open a non-modal window listing all keyboard shortcuts and usage."""
        win = tk.Toplevel(self.root)
        win.title('Schematic Editor \u2014 Help')
        win.resizable(True, True)

        HELP_TEXT = """\
SCHEMATIC EDITOR \u2014 KEYBOARD SHORTCUTS & USAGE
\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550

MOUSE
\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500
  Left-click              Select / place object / start wire
  Left-click + drag       Rubber-band select (on empty canvas)
  Shift + click           Add / remove from selection
  Double-click            End wire chain; edit component properties
  Middle-click + drag     Pan canvas
  Right-click + drag      Zoom to rectangle
  Scroll wheel            Zoom in / out at cursor

FILE
\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500
  Ctrl+S                  Save
  Ctrl+Shift+S            Save As
  Ctrl+O                  Open

TOOLS
\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500
  S                       Select tool
  W                       Wire tool (click on existing wire to branch)
    T  or  Shift+N          Text note (opens dialog, then ghost-place)
    N                       Annotate tool dialog
  P                       Port placement dialog
  I                       Add Instance (place library component)

EDITING
\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500
  D  /  Del               Delete selected
  C                       Duplicate (floating copy of selection)
  M                       Move selected (objects follow cursor;
                            click to commit, Escape to cancel)
  R                       Rotate 90\u00b0
  H                       Flip horizontal
  V                       Flip vertical
  L                       Label wire (opens label dialog)
  .  (period)             Place junction dot
  U                       Undo
  Shift+U                 Redo
  Escape                  Cancel current action / return to Select

VIEW
\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500
  +  /  =                 Zoom in
  -                       Zoom out
  Arrow keys              Pan canvas

TOOL USAGE NOTES
\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500
  Wire          Click to start; each click adds a vertex.
                  Double-click or click on a wire/port to finish.
                  Clicking on an existing wire starts a branch.
                  Escape cancels an in-progress wire.
  Components    Select from the component panel and click to place.
                  After placing, the tool stays active for repeat
                  placement; Escape or S to stop.
  Port          Opens a dialog for name and direction, then
                  click-places the port pin.
  Text note     Opens a text entry dialog, then ghost-places the
                  note; click to drop it, Escape to cancel.
    Annotate      Press N to choose shape/style, then click start/end.
                                    Shapes: line, arrow, rectangle, circle, ellipse.
                                    Annotation lines are gray and default dashed.
                                    Line/arrow endpoints and rectangle corners are draggable.
  Junction      Press \u2018.\u2019 and click to drop a junction dot.
  Select        Click to select; Shift+click to extend.
                  Drag on empty canvas for rubber-band selection.
                  Drag a selected object to move the whole selection.
  Add Instance  Press I or click 'Add Inst' to open the dialog.
                  Select a library and cell; if a symbol view exists,
                  click 'Place' then click on the canvas to drop.
                  R / H / V rotate and flip while placing.
                  Escape cancels and re-opens the dialog.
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
        pw, ph = self.root.winfo_width(), self.root.winfo_height()
        px, py = self.root.winfo_rootx(), self.root.winfo_rooty()
        ww, wh = win.winfo_reqwidth(), win.winfo_reqheight()
        win.geometry(f'+{px + (pw - ww)//2}+{py + (ph - wh)//2}')

    def prompt_text_and_place(self, event=None):
        """Open a dialog for text entry, then enter float/ghost placement mode."""
        dlg = tk.Toplevel(self.root)
        dlg.title('Text Note')
        dlg.resizable(True, True)
        dlg.transient(self.root)
        dlg.grab_set()

        tk.Label(dlg, text='Note text  (Ctrl+Enter to confirm):',
                 font=('Arial', 10)).pack(padx=10, pady=(10, 2), anchor=tk.W)

        txt_frame = tk.Frame(dlg)
        txt_frame.pack(padx=10, pady=2, fill=tk.BOTH, expand=True)
        txt_vsb = tk.Scrollbar(txt_frame, orient=tk.VERTICAL)
        text_widget = tk.Text(txt_frame, width=36, height=6,
                              font=('Arial', 10), wrap=tk.WORD,
                              yscrollcommand=txt_vsb.set)
        txt_vsb.config(command=text_widget.yview)
        txt_vsb.pack(side=tk.RIGHT, fill=tk.Y)
        text_widget.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        text_widget.focus_set()

        btn_frame = tk.Frame(dlg)
        btn_frame.pack(padx=10, pady=(6, 10), fill=tk.X)

        def _ok(evt=None):
            txt = text_widget.get('1.0', 'end-1c').strip()
            dlg.destroy()
            if txt:
                self._pending_text_content = txt
                self.select_tool('Text')
                self.status_var.set(
                    'Text – move cursor to position, click to place; Esc to cancel')
            return 'break'

        def _cancel(evt=None):
            dlg.destroy()

        tk.Button(btn_frame, text='OK', command=_ok,
                  bg='#C8E6C9', fg='#1B5E20').pack(side=tk.LEFT, padx=(0, 4))
        tk.Button(btn_frame, text='Cancel',
                  command=_cancel).pack(side=tk.LEFT)
        text_widget.bind('<Control-Return>', _ok)
        dlg.bind('<Escape>', _cancel)
        dlg.protocol('WM_DELETE_WINDOW', _cancel)

    def place_text_note(self, x, y):
        """Place a TextNote at world position (x, y).
        Uses _pending_text_content if set (ghost placement flow),
        otherwise falls back to a simpledialog prompt."""
        if self._pending_text_content:
            txt = self._pending_text_content
            self._pending_text_content = ''
        else:
            from tkinter import simpledialog
            txt = simpledialog.askstring(
                'Text Note', 'Enter note text:',
                parent=self.root)
        if not txt:
            return
        self._clear_ghost()
        self._snapshot()
        note = TextNote(x, y, txt)
        self.text_notes.append(note)
        self.draw_text_note(note)
        self.status_var.set(f'Text note placed at ({x}, {y}).')
        self.select_tool('Select')

    def _is_at_terminal(self, x, y):
        """Return True if world point (x, y) coincides with any component terminal."""
        for comp in self.components:
            for tx, ty in comp.terminals:
                if tx == x and ty == y:
                    return True
        return False

    def handle_wire_click(self, x, y):
        if not self.drawing_wire:
            self.drawing_wire = True
            self.wire_start   = (x, y)
            self.status_var.set(
                f"Wire start ({x},{y}) – click to add segments; "
                f"double-click to end")
        else:
            if self.wire_preview:
                self.canvas.delete(self.wire_preview)
                self.wire_preview = None
            x1, y1 = self.wire_start
            if (x, y) != (x1, y1):
                self._snapshot()
                w = Wire(x1, y1, x, y)
                self.wires.append(w)
                had_conflict = self._maybe_prompt_net_merge(w)
                if had_conflict:
                    self.full_redraw()
                else:
                    self.draw_wire(w)
                    self.draw_auto_junctions()
                if self._is_at_terminal(x, y):
                    # Snapped onto a device terminal – end the chain
                    self.drawing_wire = False
                    self.wire_start   = None
                    self.status_var.set("Wire connected to terminal.")
                    self.select_tool('Select')
                    return
                else:
                    # Continue from this point
                    self.wire_start = (x, y)
                    self.status_var.set(
                        f"Segment placed ({x},{y}) – click to continue; "
                        f"double-click to end")
            # same-point click while drawing → ignore (wait for double-click)

    def handle_select_click(self, cx, cy):
        self.deselect_all()
        for comp in reversed(self.components):
            if self._hit_component(comp, cx, cy):
                self.selected_component = comp
                comp.selected = True
                self.redraw_component(comp)
                self.show_properties(comp)
                self._drag_comp = comp          # enable drag from this press
                self.status_var.set(f"Selected: {comp.instance_name}")
                return
        # Junctions checked before wires so clicking a dot at a T-junction
        # selects the junction rather than the wire underneath.
        for junc in self.junctions:
            if self._hit_junction(junc, cx, cy):
                self.selected_junction = junc
                junc.selected = True
                self.draw_junction(junc)
                # Also arm replacement rubber-band selection so click+drag
                # starting on a junction can collect nearby items.
                self._sel_rect_additive = False
                self._sel_rect_start    = (cx, cy)
                self._sel_rect_end      = (cx, cy)
                if self._sel_rect_item:
                    self.canvas.delete(self._sel_rect_item)
                    self._sel_rect_item = None
                self.status_var.set(
                    f"Junction at ({junc.x}, {junc.y})  –  press D to delete")
                return
        auto_pt = self._hit_auto_junction(cx, cy)
        if auto_pt is not None:
            junc = self._promote_auto_junction(*auto_pt)
            self.selected_junction = junc
            junc.selected = True
            self.draw_junction(junc)
            self._sel_rect_additive = False
            self._sel_rect_start    = (cx, cy)
            self._sel_rect_end      = (cx, cy)
            if self._sel_rect_item:
                self.canvas.delete(self._sel_rect_item)
                self._sel_rect_item = None
            self.status_var.set(
                f"Junction at ({junc.x}, {junc.y})  –  press D to delete")
            return
        # Check wire labels first so clicking a label repositions it rather
        # than dragging the underlying wire.
        for wire in self.wires:
            if self._hit_wire_label(wire, cx, cy):
                self._drag_wire_label  = wire
                self._drag_active      = False
                wire.selected          = True
                self.selected_wire     = wire
                self.draw_wire(wire)
                self.show_wire_properties(wire)
                self.status_var.set(
                    f"Wire label '{wire.net_name}' \u2013 drag to reposition")
                return
        for wire in self.wires:
            if self._hit_wire(wire, cx, cy):
                self.selected_wire = wire
                wire.selected = True
                self.draw_wire(wire)
                self.show_wire_properties(wire)
                # Arm endpoint-stretch or body-drag so mouse drag works immediately
                z    = self.zoom
                ep1  = math.hypot(cx - wire.x1 * z, cy + wire.y1 * z)
                ep2  = math.hypot(cx - wire.x2 * z, cy + wire.y2 * z)
                EP_THR = 10
                if ep1 < EP_THR or ep2 < EP_THR:
                    self._stretch_wire   = wire
                    self._stretch_endpt  = 1 if ep1 <= ep2 else 2
                    self._stretch_active = False
                    self.status_var.set(
                        "Wire endpoint selected – drag to stretch")
                else:
                    self._drag_wire        = wire
                    self._drag_wire_origin = (wire.x1, wire.y1, wire.x2, wire.y2)
                    self.status_var.set(
                        f"Wire selected  net: {wire.net_name or '(unnamed)'}  "
                        f"– drag to move")
                return
        # Hit-test text notes using canvas item bounding box
        for note in self.text_notes:
            if self._hit_text_note(note, cx, cy):
                self.selected_text_note = note
                note.selected = True
                self.draw_text_note(note)
                self.show_text_note_properties(note)
                self._drag_text_note = note   # enable click+drag to move
                self.status_var.set("Text note selected – drag to move  D=delete")
                return
        # Hit-test annotations (non-electrical overlays)
        for ann in reversed(self.annotations):
            h = self._hit_annotation_handle(ann, cx, cy)
            if h is not None or self._hit_annotation(ann, cx, cy):
                self.selected_annotation = ann
                ann.selected = True
                self.draw_annotation(ann)
                self._drag_annotation = ann
                self._drag_ann_handle = h if h is not None else 'move'
                self._drag_ann_origin = (ann.x1, ann.y1, ann.x2, ann.y2)
                self._drag_ann_saved = False
                self.status_var.set("Annotation selected – drag to edit")
                return
        # Missed everything – arm a plain (replacement) rubber-band selection
        self._sel_rect_additive = False
        self._sel_rect_start    = (cx, cy)
        if self._sel_rect_item:
            self.canvas.delete(self._sel_rect_item)
            self._sel_rect_item = None
        self.clear_properties()

    def _place_copy_wire(self, cursor_x, cursor_y):
        """Commit a floating wire copy at the current cursor position."""
        w = self._copy_wire_pending
        dx1, dy1, dx2, dy2 = self._copy_wire_offsets
        w.x1 = cursor_x + dx1;  w.y1 = cursor_y + dy1
        w.x2 = cursor_x + dx2;  w.y2 = cursor_y + dy2
        self._snapshot()
        self.wires.append(w)
        self._copy_wire_in_progress = False
        self._copy_wire_pending     = None
        self._copy_wire_offsets     = (0, 0, 0, 0)
        self._clear_ghost()
        had_conflict = self._maybe_prompt_net_merge(w)
        if had_conflict:
            self.full_redraw()
        else:
            self.draw_wire(w)
        w.selected = True
        self.selected_wire = w
        self.draw_wire(w)
        if not had_conflict:
            self.draw_auto_junctions()
        self.show_wire_properties(w)
        self.status_var.set("Wire copy placed.")

    # ════════════════════════════════════════════════════ Wire drag ════

    def _point_has_connection(self, x, y, exclude_wire=None):
        """Return True if any wire endpoint or component terminal is at (x, y),
        ignoring exclude_wire itself."""
        for w in self.wires:
            if w is exclude_wire:
                continue
            if (w.x1 == x and w.y1 == y) or (w.x2 == x and w.y2 == y):
                return True
        for comp in self.components:
            for tx, ty in comp.terminals:
                if tx == x and ty == y:
                    return True
        return False

    def _add_ortho_stubs(self, ax, ay, bx, by):
        """Append one or two axis-aligned Wire segments from (ax,ay) to (bx,by)."""
        if ax == bx or ay == by:
            self.wires.append(Wire(ax, ay, bx, by))
        else:
            # horizontal leg first, then vertical
            self.wires.append(Wire(ax, ay, bx, ay))
            self.wires.append(Wire(bx, ay, bx, by))

    def _try_merge_two(self, wa, wb):
        """If wa and wb are colinear and contiguous, return merged Wire using
        the farthest endpoint pair on the shared axis."""
        merged = None
        # Both horizontal (same y)
        if wa.y1 == wa.y2 == wb.y1 == wb.y2:
            y = wa.y1
            a0, a1 = sorted((wa.x1, wa.x2))
            b0, b1 = sorted((wb.x1, wb.x2))
            # Merge only if the two colinear segments are joined/contiguous.
            if max(a0, b0) <= min(a1, b1):
                endpoints = [wa.x1, wa.x2, wb.x1, wb.x2]
                left = min(endpoints)
                right = max(endpoints)
                merged = Wire(left, y, right, y)
        # Both vertical (same x)
        if merged is None and wa.x1 == wa.x2 == wb.x1 == wb.x2:
            x = wa.x1
            a0, a1 = sorted((wa.y1, wa.y2))
            b0, b1 = sorted((wb.y1, wb.y2))
            # Merge only if the two colinear segments are joined/contiguous.
            if max(a0, b0) <= min(a1, b1):
                endpoints = [wa.y1, wa.y2, wb.y1, wb.y2]
                bottom = min(endpoints)
                top = max(endpoints)
                merged = Wire(x, bottom, x, top)
        if merged is not None:
            # Preserve manual net label from whichever segment has one
            if wa.net_name_manual and wa.net_name:
                merged.net_name        = wa.net_name
                merged.net_name_manual = True
            elif wb.net_name_manual and wb.net_name:
                merged.net_name        = wb.net_name
                merged.net_name_manual = True
        return merged

    def _merge_colinear_wires(self):
        """Merge any colinear end-to-end wire pairs; repeat until stable.
        Pairs separated by a junction at their shared endpoint are left alone."""
        changed = True
        while changed:
            changed = False
            wires = self.wires
            for i in range(len(wires)):
                for j in range(i + 1, len(wires)):
                    # Skip if a junction sits at the shared endpoint
                    endpoints_i = {(wires[i].x1, wires[i].y1), (wires[i].x2, wires[i].y2)}
                    endpoints_j = {(wires[j].x1, wires[j].y1), (wires[j].x2, wires[j].y2)}
                    shared_pts = endpoints_i & endpoints_j
                    if any(any(junc.x == px and junc.y == py
                               for junc in self.junctions)
                           for px, py in shared_pts):
                        continue
                    merged = self._try_merge_two(wires[i], wires[j])
                    if merged is not None:
                        for w in (wires[i], wires[j]):
                            if w.canvas_item:
                                self.canvas.delete(w.canvas_item)
                            if w.label_item:
                                self.canvas.delete(w.label_item)
                        wires.remove(wires[j])
                        wires.remove(wires[i])
                        wires.append(merged)
                        changed = True
                        break
                if changed:
                    break

    def _net_conflict_dialog(self, candidates):
        """Modal dialog: pick one net name from candidates list.
        Returns the chosen string, or None if the user cancelled."""
        dlg = tk.Toplevel(self.root)
        dlg.title("Net Name Conflict")
        dlg.resizable(False, False)
        dlg.grab_set()
        dlg.transient(self.root)

        tk.Label(
            dlg,
            text="Connecting nets with different names.\nChoose which name to keep:",
            font=('Arial', 10)
        ).pack(padx=16, pady=(12, 6))

        chosen_var = tk.StringVar(value=candidates[0])
        for name in candidates:
            tk.Radiobutton(
                dlg, text=name, variable=chosen_var, value=name,
                font=('Arial', 10)
            ).pack(anchor=tk.W, padx=24, pady=2)

        result = [candidates[0]]

        def on_ok():
            result[0] = chosen_var.get()
            dlg.destroy()

        def on_cancel():
            result[0] = None
            dlg.destroy()

        btn_frame = tk.Frame(dlg)
        btn_frame.pack(pady=10)
        tk.Button(btn_frame, text="OK",     command=on_ok,
                  width=8, bg='#C8E6C9', fg='#1B5E20').pack(side=tk.LEFT, padx=6)
        tk.Button(btn_frame, text="Cancel", command=on_cancel,
                  width=8).pack(side=tk.LEFT, padx=6)

        dlg.bind("<Return>", lambda e: on_ok())
        dlg.bind("<Escape>", lambda e: on_cancel())
        dlg.wait_window()
        return result[0]

    def _maybe_prompt_net_merge(self, new_wire):
        """If new_wire bridges two differently-named nets, prompt the user to
        pick a winner.  Clears the losing manual labels so propagation yields
        the chosen name.  Returns True if a conflict was detected (dialog shown
        or auto-resolved), False if nothing needed to be done."""
        n = len(self.wires)
        if n == 0:
            return False

        # Build union-find on current wire topology
        parent = list(range(n))
        def find(x):
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x
        def union(a, b):
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[ra] = rb

        for i, wi in enumerate(self.wires):
            for ex, ey in [(wi.x1, wi.y1), (wi.x2, wi.y2)]:
                for j, wj in enumerate(self.wires):
                    if j == i:
                        continue
                    if ((wj.x1 == ex and wj.y1 == ey) or
                            (wj.x2 == ex and wj.y2 == ey) or
                            self._point_on_segment_interior(ex, ey, wj)):
                        union(i, j)

        idx  = self.wires.index(new_wire)
        root = find(idx)

        # Collect seed names in this component, split by source type
        port_names   = set()
        manual_names = set()
        for comp in self.components:
            if comp.comp_type == 'Port':
                for tx, ty in comp.terminals:
                    for i, w in enumerate(self.wires):
                        if find(i) == root and (
                                (w.x1 == tx and w.y1 == ty) or
                                (w.x2 == tx and w.y2 == ty) or
                                self._point_on_segment_interior(tx, ty, w)):
                            port_names.add(comp.instance_name)
        for i, w in enumerate(self.wires):
            if find(i) == root and w.net_name_manual and w.net_name:
                manual_names.add(w.net_name)

        # Determine whether a conflict exists
        if len(port_names) > 1:
            # Multiple ports on one net: user must pick
            candidates = sorted(port_names)
        elif len(port_names) == 1:
            # One port + possibly manual names: port always wins, no dialog;
            # clear manual names that differ from the port name so propagation
            # doesn't fight with the port.
            port_name = next(iter(port_names))
            for i, w in enumerate(self.wires):
                if find(i) == root and w.net_name_manual and \
                        w.net_name and w.net_name != port_name:
                    w.net_name_manual = False
                    w.net_name = ''
            return len(manual_names) > 0  # topology changed
        elif len(manual_names) > 1:
            # Multiple manual labels: user must pick
            candidates = sorted(manual_names)
        else:
            return False  # no conflict

        chosen = self._net_conflict_dialog(candidates)
        if chosen is None:
            return True  # user cancelled – leave as-is, propagation will sort it

        # Clear manual flag from every wire in this component that has a
        # different name, so propagation yields only the chosen winner.
        for i, w in enumerate(self.wires):
            if find(i) == root and w.net_name_manual and w.net_name != chosen:
                w.net_name_manual = False
                w.net_name = ''
        return True

    def _propagate_net_names(self):
        """Flood-fill net names from ports and manually-named wires to all
        connected wire segments.  Ports always override manual wire labels."""
        n = len(self.wires)
        if n == 0:
            return
        # Clear previously-propagated names so stale values don't linger
        for w in self.wires:
            if not w.net_name_manual:
                w.net_name = ''

        # Union-find over wire indices
        parent = list(range(n))
        def find(x):
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x
        def union(a, b):
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[ra] = rb

        for i, wi in enumerate(self.wires):
            for ex, ey in [(wi.x1, wi.y1), (wi.x2, wi.y2)]:
                for j, wj in enumerate(self.wires):
                    if j == i:
                        continue
                    if ((wj.x1 == ex and wj.y1 == ey) or
                            (wj.x2 == ex and wj.y2 == ey) or
                            self._point_on_segment_interior(ex, ey, wj)):
                        union(i, j)

        # Collect seed names per component root, separated by source type.
        # Port names always beat manual wire labels.
        from collections import defaultdict
        port_seeds   = defaultdict(list)   # root -> [port_name, ...]
        manual_seeds = defaultdict(list)   # root -> [wire_name, ...]

        for comp in self.components:
            if comp.comp_type == 'Port':
                for tx, ty in comp.terminals:
                    for i, w in enumerate(self.wires):
                        if ((w.x1 == tx and w.y1 == ty) or
                                (w.x2 == tx and w.y2 == ty) or
                                self._point_on_segment_interior(tx, ty, w)):
                            port_seeds[find(i)].append(comp.instance_name)

        for i, w in enumerate(self.wires):
            if w.net_name_manual and w.net_name:
                manual_seeds[find(i)].append(w.net_name)

        for i, w in enumerate(self.wires):
            root = find(i)
            if root in port_seeds:
                # Port name wins for every wire in this component, including
                # manually-labelled ones (port always overrides).
                w.net_name = sorted(port_seeds[root])[0]
            elif not w.net_name_manual:
                w.net_name = sorted(manual_seeds[root])[0] \
                    if root in manual_seeds else ''

    def _wires_at_point(self, x, y):
        """Count wire segments that have an endpoint at (x,y) or pass through
        (x,y) in their interior."""
        count = 0
        for w in self.wires:
            at_ep = (w.x1 == x and w.y1 == y) or (w.x2 == x and w.y2 == y)
            if at_ep or self._point_on_segment_interior(x, y, w):
                count += 1
        return count

    def _prune_invalid_junctions(self):
        """Remove manual junctions that no longer have 3+ wire segments meeting."""
        for j in list(self.junctions):
            if self._wires_at_point(j.x, j.y) < 3:
                if j.canvas_item:
                    self.canvas.delete(j.canvas_item)
                self.junctions.remove(j)

    def _endpoint_is_connected(self, wire, ex, ey):
        """Return True if endpoint (ex,ey) of wire touches another wire or
        component terminal."""
        for w in self.wires:
            if w is wire:
                continue
            if (w.x1 == ex and w.y1 == ey) or (w.x2 == ex and w.y2 == ey):
                return True
            if self._point_on_segment_interior(ex, ey, w):
                return True
        for comp in self.components:
            for tx, ty in comp.terminals:
                if tx == ex and ty == ey:
                    return True
        return False

    def _prune_dangling_wires(self, exclude=frozenset()):
        """Remove wires without a visible (manual) label that have at least one
        unconnected endpoint.  Iterates to fixpoint.
        exclude: set of Wire objects that must never be removed."""
        changed = True
        while changed:
            changed = False
            for w in list(self.wires):
                if w in exclude:
                    continue
                if w.net_name_manual:   # has a visible label – keep it
                    continue
                for ex, ey in [(w.x1, w.y1), (w.x2, w.y2)]:
                    if not self._endpoint_is_connected(w, ex, ey):
                        for item in (w.canvas_item, w.label_item):
                            if item:
                                self.canvas.delete(item)
                        self.wires.remove(w)
                        changed = True
                        break

    def _clear_wire_drag_ghost(self):
        for item in self._drag_wire_ghost:
            self.canvas.delete(item)
        self._drag_wire_ghost.clear()

    def _clear_stretch_ghost(self):
        for item in self._stretch_ghost:
            self.canvas.delete(item)
        self._stretch_ghost.clear()

    def _commit_wire_stretch(self, nx, ny):
        """Move one endpoint of self._stretch_wire to (nx, ny) and add stubs."""
        wire = self._stretch_wire
        if self._stretch_endpt == 1:
            ox, oy = wire.x1, wire.y1
        else:
            ox, oy = wire.x2, wire.y2
        if ox == nx and oy == ny:
            return
        self._snapshot()
        # Add ortho stubs from old endpoint to new if anything was connected there
        if self._point_has_connection(ox, oy, wire):
            self._add_ortho_stubs(ox, oy, nx, ny)
        if self._stretch_endpt == 1:
            wire.x1, wire.y1 = nx, ny
        else:
            wire.x2, wire.y2 = nx, ny
        self.selected_wire = None
        wire.selected = False
        self._propagate_net_names()
        self._prune_net_segment_leaves(wire)
        self.full_redraw()
        self.status_var.set("Wire endpoint moved.")

    def _draw_wire_drag_ghost(self, cursor_x, cursor_y):
        """Show the moved wire plus stubs from connected original endpoints."""
        self._clear_wire_drag_ghost()
        z  = self.zoom
        ox1, oy1, ox2, oy2 = self._drag_wire_origin
        dx = cursor_x - self._press_wx
        dy = cursor_y - self._press_wy
        nx1, ny1 = ox1 + dx, oy1 + dy
        nx2, ny2 = ox2 + dx, oy2 + dy

        def ghost_line(ax, ay, bx, by):
            itm = self.canvas.create_line(
                ax * z, -ay * z, bx * z, -by * z,
                fill='#4444cc', width=max(1, 2 * z), dash=(4, 4),
                tags='wire_drag_ghost')
            self._drag_wire_ghost.append(itm)

        def ghost_ortho(ax, ay, bx, by):
            if ax == bx or ay == by:
                ghost_line(ax, ay, bx, by)
            else:
                ghost_line(ax, ay, bx, ay)
                ghost_line(bx, ay, bx, by)

        ghost_line(nx1, ny1, nx2, ny2)   # the moved wire
        if self._point_has_connection(ox1, oy1, self._drag_wire):
            ghost_ortho(ox1, oy1, nx1, ny1)
        if self._point_has_connection(ox2, oy2, self._drag_wire):
            ghost_ortho(ox2, oy2, nx2, ny2)
        # Connections from wires whose endpoints touch the interior of the moved wire
        seen_ghost = set()
        for w in self.wires:
            if w is self._drag_wire:
                continue
            for (ex, ey) in [(w.x1, w.y1), (w.x2, w.y2)]:
                if (ex, ey) not in seen_ghost and \
                        self._point_on_segment_coords(ex, ey, ox1, oy1, ox2, oy2):
                    seen_ghost.add((ex, ey))
                    ghost_ortho(ex, ey, ex + dx, ey + dy)

    def _prune_net_orphans(self, net_name, exclude=frozenset()):
        """After a wire move: delete non-manually-labelled wires that carry
        net_name (stale, pre-propagation) and now have at least one endpoint
        that is not connected to anything.  When net_name is empty, fall through
        to _prune_dangling_wires which already handles the nameless case.
        exclude: set of Wire objects that must never be removed."""
        if not net_name:
            return
        changed = True
        while changed:
            changed = False
            for w in list(self.wires):
                if w in exclude:
                    continue
                if w.net_name_manual:
                    continue
                if w.net_name != net_name:
                    continue
                for ex, ey in [(w.x1, w.y1), (w.x2, w.y2)]:
                    if not self._endpoint_is_connected(w, ex, ey):
                        for item in (w.canvas_item, w.label_item):
                            if item:
                                self.canvas.delete(item)
                        self.wires.remove(w)
                        changed = True
                        break

    def _prune_net_segment_leaves(self, moved_wire):
        """After a wire move (with propagation already run), iteratively remove
        wire segments on the same net as moved_wire that have an endpoint which
        connects to nothing else on that net.  moved_wire itself is never
        removed.  Wires with a visible (manual) label are never removed."""
        net = moved_wire.net_name  # fresh after _propagate_net_names

        if net:
            # Named net: membership is determined by net_name alone.
            net_wires = {w for w in self.wires if w.net_name == net}
        else:
            # Unnamed net: use union-find to identify the connected component
            # that contains moved_wire (net_name=='' could span many isolated nets).
            all_w = self.wires
            n = len(all_w)
            parent = list(range(n))
            def find(x):
                while parent[x] != x:
                    parent[x] = parent[parent[x]]
                    x = parent[x]
                return x
            def union(a, b):
                ra, rb = find(a), find(b)
                if ra != rb:
                    parent[ra] = rb
            for i, wi in enumerate(all_w):
                for ex, ey in [(wi.x1, wi.y1), (wi.x2, wi.y2)]:
                    for j, wj in enumerate(all_w):
                        if j == i:
                            continue
                        if ((wj.x1 == ex and wj.y1 == ey) or
                                (wj.x2 == ex and wj.y2 == ey) or
                                self._point_on_segment_interior(ex, ey, wj)):
                            union(i, j)
            root = find(all_w.index(moved_wire))
            net_wires = {all_w[i] for i in range(n) if find(i) == root}

        def ep_connects_within_net(w, ex, ey):
            """True if (ex,ey) touches another wire in net_wires or a terminal."""
            for other in net_wires:
                if other is w:
                    continue
                if ((other.x1 == ex and other.y1 == ey) or
                        (other.x2 == ex and other.y2 == ey)):
                    return True
                if self._point_on_segment_interior(ex, ey, other):
                    return True
            for comp in self.components:
                for tx, ty in comp.terminals:
                    if tx == ex and ty == ey:
                        return True
            return False

        changed = True
        while changed:
            changed = False
            for w in list(net_wires):
                if w is moved_wire:
                    continue
                if w.net_name_manual:
                    continue
                for ex, ey in [(w.x1, w.y1), (w.x2, w.y2)]:
                    if not ep_connects_within_net(w, ex, ey):
                        for item in (w.canvas_item, w.label_item):
                            if item:
                                self.canvas.delete(item)
                        self.wires.remove(w)
                        net_wires.discard(w)
                        changed = True
                        break

    def _commit_wire_drag(self, cursor_x, cursor_y):
        """Move one selected wire while preserving existing net connectivity.

        Any wire endpoint or device terminal that was connected to the original
        wire is kept connected after the move, and old-node connectivity is
        preserved by adding bridge stubs when needed.
        """
        ox1, oy1, ox2, oy2 = self._drag_wire_origin
        dx = cursor_x - self._press_wx
        dy = cursor_y - self._press_wy
        if dx == 0 and dy == 0:
            return
        self._snapshot()
        wire = self._drag_wire

        def _retarget_endpoint_preserve_orientation(target_wire, endpoint_idx,
                                                    target_x, target_y):
            """Retarget one endpoint while preserving axis-aligned orientation."""
            if endpoint_idx == 0:
                fixed_x, fixed_y = target_wire.x2, target_wire.y2
            else:
                fixed_x, fixed_y = target_wire.x1, target_wire.y1

            is_vertical = (target_wire.x1 == target_wire.x2)
            is_horizontal = (target_wire.y1 == target_wire.y2)

            if is_vertical and not is_horizontal:
                return fixed_x, target_y
            if is_horizontal and not is_vertical:
                return target_x, fixed_y
            return target_x, target_y

        def _point_has_other_connection_for_wire(point_x, point_y, this_wire,
                                                 exclude_wires=frozenset()):
            """True when node (point_x, point_y) touches any other wire/terminal.
            Excludes this_wire and any wires in exclude_wires."""
            for ow in self.wires:
                if ow is this_wire or ow in exclude_wires:
                    continue
                if ((ow.x1 == point_x and ow.y1 == point_y) or
                        (ow.x2 == point_x and ow.y2 == point_y) or
                        self._point_on_segment_interior(point_x, point_y, ow)):
                    return True
            for comp in self.components:
                for tx, ty in comp.terminals:
                    if tx == point_x and ty == point_y:
                        return True
            return False

        # Wires with an endpoint on moved-wire endpoints before the move.
        endpoint_hits = {
            (ox1, oy1): [],
            (ox2, oy2): [],
        }
        for ow in self.wires:
            if ow is wire:
                continue
            for ep_idx, (ex, ey) in enumerate(((ow.x1, ow.y1), (ow.x2, ow.y2))):
                if (ex, ey) in endpoint_hits:
                    endpoint_hits[(ex, ey)].append((ow, ep_idx, ex, ey))

        # Wires with an endpoint on the moved wire interior before the move
        # (T-junction relationships to be preserved).
        interior_hits = []
        for ow in self.wires:
            if ow is wire:
                continue
            for ep_idx, (ex, ey) in enumerate(((ow.x1, ow.y1), (ow.x2, ow.y2))):
                if self._point_on_segment_coords(ex, ey, ox1, oy1, ox2, oy2):
                    had_other_conn = _point_has_other_connection_for_wire(ex, ey, ow, exclude_wires={wire})
                    interior_hits.append((ow, ep_idx, ex, ey, had_other_conn))

        # Device terminals touching moved wire interior before the move.
        interior_terminals = set()
        for comp in self.components:
            for tx, ty in comp.terminals:
                if self._point_on_segment_coords(tx, ty, ox1, oy1, ox2, oy2):
                    interior_terminals.add((tx, ty))

        # Decide whether old moved-wire endpoint nodes need bridge stubs after
        # moving connected endpoint-participant wires to the new node.
        endpoint_bridge_needed = {}
        for old_pt, participants in endpoint_hits.items():
            px, py = old_pt
            participant_wires = {ow for (ow, _ep_idx, _ex, _ey) in participants}
            endpoint_bridge_needed[old_pt] = _point_has_other_connection_for_wire(
                px, py, wire, exclude_wires=participant_wires
            )

        wire.x1 = ox1 + dx;  wire.y1 = oy1 + dy
        wire.x2 = ox2 + dx;  wire.y2 = oy2 + dy

        # Move endpoint-participating wire endpoints with the dragged wire so
        # endpoint connectivity is maintained by endpoint retargeting.
        for old_pt, participants in endpoint_hits.items():
            for ow, ep_idx, ex, ey in participants:
                tx, ty = ex + dx, ey + dy
                nx, ny = _retarget_endpoint_preserve_orientation(ow, ep_idx, tx, ty)
                if ep_idx == 0:
                    ow.x1, ow.y1 = nx, ny
                else:
                    ow.x2, ow.y2 = nx, ny
                if nx != tx or ny != ty:
                    self._add_ortho_stubs(nx, ny, tx, ty)

        # Keep old endpoint nodes connected to the moved node when there were
        # pre-existing non-participating connections at those old nodes.
        if endpoint_bridge_needed[(ox1, oy1)]:
            self._add_ortho_stubs(ox1, oy1, wire.x1, wire.y1)
        if endpoint_bridge_needed[(ox2, oy2)]:
            self._add_ortho_stubs(ox2, oy2, wire.x2, wire.y2)

        # Reconnect wires whose endpoints touched the original interior.
        # Move those endpoints with the wire translation so the T-junction stays,
        # and add bridge stubs when that old endpoint had other pre-existing
        # connections that must be preserved.
        for ow, ep_idx, ex, ey, had_other_conn in interior_hits:
            tx, ty = ex + dx, ey + dy
            nx, ny = _retarget_endpoint_preserve_orientation(ow, ep_idx, tx, ty)
            if ep_idx == 0:
                ow.x1, ow.y1 = nx, ny
            else:
                ow.x2, ow.y2 = nx, ny
            if nx != tx or ny != ty:
                self._add_ortho_stubs(nx, ny, tx, ty)
            if had_other_conn:
                self._add_ortho_stubs(ex, ey, nx, ny)

        # Keep any devices that were attached on the moved wire interior
        # connected after the translation.
        for tx, ty in interior_terminals:
            self._add_ortho_stubs(tx, ty, tx + dx, ty + dy)

        self.selected_wire = None
        wire.selected = False
        # Recompute net naming after topology updates and redraw.
        self._propagate_net_names()
        self.full_redraw()
        self.status_var.set("Wire moved.")

    def _multi_sel_bbox(self):
        """World bounding box (wx0,wy0,wx1,wy1) of the current multi-selection."""
        xs, ys = [], []
        for c in self._multi_sel_comps:
            xs.append(c.x); ys.append(c.y)
        for w in self._multi_sel_wires:
            xs += [w.x1, w.x2]; ys += [w.y1, w.y2]
        for n in self._multi_sel_notes:
            xs.append(n.x); ys.append(n.y)
        for j in self._multi_sel_juncs:
            xs.append(j.x); ys.append(j.y)
        if not xs:
            return None
        pad = self.GRID_SIZE * 3
        return min(xs) - pad, min(ys) - pad, max(xs) + pad, max(ys) + pad

    # ══════════════════════════════════════════════════════ Selection ops ════

    def deselect_all(self):
        self._deselect_multi()
        for ann in self.annotations:
            if ann.selected:
                ann.selected = False
                self.draw_annotation(ann)
        if self.selected_component:
            self.selected_component.selected = False
            self.redraw_component(self.selected_component)
            self.selected_component = None
        if self.selected_wire:
            self.selected_wire.selected = False
            self.draw_wire(self.selected_wire)
            self.selected_wire = None
        if self.selected_junction:
            self.selected_junction.selected = False
            self.draw_junction(self.selected_junction)
            self.selected_junction = None
        if self.selected_text_note:
            self.selected_text_note.selected = False
            self.draw_text_note(self.selected_text_note)
            self.selected_text_note = None
        if self.selected_annotation:
            self.selected_annotation.selected = False
            self.draw_annotation(self.selected_annotation)
            self.selected_annotation = None

    def rotate_selected(self, event=None):
        if self.current_tool in self.COMPONENT_TYPES or self.current_tool == 'LibInst':
            self._pending_rotation = (self._pending_rotation + 90) % 360
            if self.current_tool == 'LibInst' and self._pending_sym_data:
                self._draw_lib_ghost(self._pending_sym_data,
                                      self._pending_lib_name,
                                      self._pending_cell_name,
                                      self._cursor_x, self._cursor_y,
                                      rotation=self._pending_rotation,
                                      flip_h=self._pending_flip_h,
                                      flip_v=self._pending_flip_v)
            else:
                self._draw_ghost(self.current_tool, self._cursor_x, self._cursor_y,
                                 rotation=self._pending_rotation,
                                 flip_h=self._pending_flip_h, flip_v=self._pending_flip_v,
                                 port_direction=self._pending_port_direction)
            return
        if self.selected_component:
            self._snapshot()
            self.selected_component.rotation = \
                (self.selected_component.rotation + 90) % 360
            self.redraw_component(self.selected_component)
            self.show_properties(self.selected_component)

    def flip_vertical_selected(self, event=None):
        if self.current_tool in self.COMPONENT_TYPES or self.current_tool == 'LibInst':
            self._pending_flip_v = not self._pending_flip_v
            if self.current_tool == 'LibInst' and self._pending_sym_data:
                self._draw_lib_ghost(self._pending_sym_data,
                                      self._pending_lib_name,
                                      self._pending_cell_name,
                                      self._cursor_x, self._cursor_y,
                                      rotation=self._pending_rotation,
                                      flip_h=self._pending_flip_h,
                                      flip_v=self._pending_flip_v)
            else:
                self._draw_ghost(self.current_tool, self._cursor_x, self._cursor_y,
                                 rotation=self._pending_rotation,
                                 flip_h=self._pending_flip_h, flip_v=self._pending_flip_v,
                                 port_direction=self._pending_port_direction)
            return
        if self.selected_component:
            self._snapshot()
            self.selected_component.flip_v = \
                not self.selected_component.flip_v
            self.redraw_component(self.selected_component)

    def flip_horizontal_selected(self, event=None):
        if self.current_tool in self.COMPONENT_TYPES or self.current_tool == 'LibInst':
            self._pending_flip_h = not self._pending_flip_h
            if self.current_tool == 'LibInst' and self._pending_sym_data:
                self._draw_lib_ghost(self._pending_sym_data,
                                      self._pending_lib_name,
                                      self._pending_cell_name,
                                      self._cursor_x, self._cursor_y,
                                      rotation=self._pending_rotation,
                                      flip_h=self._pending_flip_h,
                                      flip_v=self._pending_flip_v)
            else:
                self._draw_ghost(self.current_tool, self._cursor_x, self._cursor_y,
                                 rotation=self._pending_rotation,
                                 flip_h=self._pending_flip_h, flip_v=self._pending_flip_v,
                                 port_direction=self._pending_port_direction)
            return
        if self.selected_component:
            self._snapshot()
            self.selected_component.flip_h = \
                not self.selected_component.flip_h
            self.redraw_component(self.selected_component)

    def delete_selected(self, event=None):
        # Multi-selection takes priority
        if self._multi_sel_comps or self._multi_sel_wires or self._multi_sel_notes or self._multi_sel_juncs:
            self._snapshot()
            for comp in list(self._multi_sel_comps):
                comp.selected = False
                if comp in self.components:
                    self._cg_remove_instance(comp.instance_name)
                    self.components.remove(comp)
            for wire in list(self._multi_sel_wires):
                wire.selected = False
                if wire in self.wires:
                    self.wires.remove(wire)
            for note in list(self._multi_sel_notes):
                note.selected = False
                if note in self.text_notes:
                    self.text_notes.remove(note)
            for junc in list(self._multi_sel_juncs):
                junc.selected = False
                if junc in self.junctions:
                    self.junctions.remove(junc)
            self._multi_sel_comps.clear()
            self._multi_sel_wires.clear()
            self._multi_sel_notes.clear()
            self._multi_sel_juncs.clear()
            self._cg_prune_missing_nets()
            self._merge_colinear_wires()
            self.full_redraw()
            self.clear_properties()
            self.status_var.set("Selection deleted.")
            return
        if self.selected_text_note:
            self._snapshot()
            note = self.selected_text_note
            if note.canvas_item:
                self.canvas.delete(note.canvas_item)
            self.text_notes.remove(note)
            self.selected_text_note = None
            self.clear_properties()
            self.status_var.set("Text note deleted")
            return
        if self.selected_annotation:
            self._snapshot()
            ann = self.selected_annotation
            for it in ann.canvas_items:
                self.canvas.delete(it)
            if ann in self.annotations:
                self.annotations.remove(ann)
            self.selected_annotation = None
            self.clear_properties()
            self.status_var.set("Annotation deleted")
            return
        if self.selected_component:
            self._snapshot()
            comp = self.selected_component
            for item in comp.canvas_items:
                self.canvas.delete(item)
            if comp.text_item:
                self.canvas.delete(comp.text_item)
            self._cg_remove_instance(comp.instance_name)
            self.components.remove(comp)
            self.selected_component = None
            self.clear_properties()
            self.status_var.set("Component deleted")
        elif self.selected_wire:
            self._snapshot()
            wire = self.selected_wire
            self.canvas.delete(wire.canvas_item)
            if wire.label_item:
                self.canvas.delete(wire.label_item)
            self.wires.remove(wire)
            self.selected_wire = None
            self._cg_prune_missing_nets()
            self.full_redraw()
            self.status_var.set("Wire deleted")
        elif self.selected_junction:
            self._snapshot()
            junc = self.selected_junction
            jx, jy = junc.x, junc.y
            if junc.canvas_item:
                self.canvas.delete(junc.canvas_item)
            self.junctions.remove(junc)
            self.selected_junction = None
            self._merge_colinear_wires()
            self.full_redraw()
            self.status_var.set("Junction deleted")
        else:
            # Nothing selected – delete whatever is under the cursor
            cx, cy = self._cursor_x * self.zoom, -self._cursor_y * self.zoom
            for comp in reversed(self.components):
                if self._hit_component(comp, cx, cy):
                    self._snapshot()
                    for item in comp.canvas_items:
                        self.canvas.delete(item)
                    if comp.text_item:
                        self.canvas.delete(comp.text_item)
                    self.components.remove(comp)
                    self.clear_properties()
                    self.status_var.set(f"Deleted {comp.instance_name}")
                    return
            for wire in self.wires:
                if self._hit_wire(wire, cx, cy):
                    self._snapshot()
                    self.canvas.delete(wire.canvas_item)
                    if wire.label_item:
                        self.canvas.delete(wire.label_item)
                    self.wires.remove(wire)
                    self._cg_prune_missing_nets()
                    self.full_redraw()
                    self.status_var.set("Wire deleted")
                    return
            for junc in self.junctions:
                if self._hit_junction(junc, cx, cy):
                    self._snapshot()
                    if junc.canvas_item:
                        self.canvas.delete(junc.canvas_item)
                    self.junctions.remove(junc)
                    self._merge_colinear_wires()
                    self.full_redraw()
                    self.status_var.set("Junction deleted")
                    return

    def start_move(self, event=None):
        if self._multi_sel_comps or self._multi_sel_wires:
            self._multi_moving      = True
            self._multi_move_anchor = (self._cursor_x, self._cursor_y)
            self.status_var.set(
                "Multi-move: move cursor to new position, click to place")
            return
        if self.selected_component:
            self.moving = True
            self.status_var.set(
                f"Moving {self.selected_component.instance_name}"
                " – click new location")
        elif self.selected_wire:
            wire = self.selected_wire
            self._drag_wire        = wire
            self._drag_wire_origin = (wire.x1, wire.y1, wire.x2, wire.y2)
            self._drag_active      = True
            self._wire_moving      = True
            self._press_wx         = self._cursor_x
            self._press_wy         = self._cursor_y
            self.status_var.set(
                "Moving wire – move cursor, click to place, Esc to cancel")
        elif self.selected_text_note:
            note = self.selected_text_note
            self._drag_text_note = note
            # Anchor at the note's current position so the note snaps to cursor
            self._press_wx       = note.x
            self._press_wy       = note.y
            self._drag_active    = True   # skip mouse-distance threshold
            self.status_var.set(
                "Moving text note – move cursor, click to place, Esc to cancel")
        elif self.selected_annotation:
            ann = self.selected_annotation
            self._drag_annotation = ann
            self._drag_ann_handle = 'move'
            self._drag_ann_origin = (ann.x1, ann.y1, ann.x2, ann.y2)
            self._press_wx = self._cursor_x
            self._press_wy = self._cursor_y
            self._drag_active = True
            self._drag_ann_saved = False
            self.status_var.set(
                "Moving annotation – move cursor, drag/click to place")

    def _update_cross_clipboard_from_multi(self):
        """Write current multi-selection to the cross-editor clipboard."""
        global _CROSS_EDITOR_CLIPBOARD, _CROSS_EDITOR_CLIPBOARD_SOURCE
        comps = list(self._multi_sel_comps)
        wires = list(self._multi_sel_wires)
        notes = list(self._multi_sel_notes)
        if not (comps or wires or notes):
            return
        _CROSS_EDITOR_CLIPBOARD = {
            'components': [
                {
                    'comp_type':      c.comp_type,
                    'x':              c.x, 'y': c.y,
                    'instance_name':  c.instance_name,
                    'rotation':       c.rotation,
                    'flip_v':         c.flip_v, 'flip_h': c.flip_h,
                    'value':          c.value,
                    'mos_params':     c.mos_params,
                    'port_direction': c.port_direction,
                    'param_display':  c.param_display,
                    'lib_name':       c.lib_name,
                    'cell_name':      c.cell_name,
                    'view_name':      c.view_name,
                    'lib_props':      c.lib_props,
                    'color':          c.color,
                } for c in comps
            ],
            'wires': [
                {'x1': w.x1, 'y1': w.y1, 'x2': w.x2, 'y2': w.y2,
                 'net_name': w.net_name, 'net_name_manual': w.net_name_manual,
                 'color': w.color}
                for w in wires
            ],
            'text_notes': [
                {'x': n.x, 'y': n.y, 'text': n.text,
                 'font_size': n.font_size, 'font_bold': n.font_bold,
                 'color': n.color}
                for n in notes
            ],
        }
        _CROSS_EDITOR_CLIPBOARD_SOURCE = id(self)

    def _on_root_focus_in(self, event=None):
        """When this editor window gains focus, auto-enter paste mode if another
        editor has a copy floating in the cross-editor clipboard."""
        if _CROSS_EDITOR_CLIPBOARD is None:
            return
        if _CROSS_EDITOR_CLIPBOARD_SOURCE == id(self):
            return  # it's our own copy – don't auto-paste
        if self._multi_moving:
            return  # already in a move/paste operation
        self.paste_from_cross_clipboard()

    def copy_to_cross_clipboard(self, event=None):
        """Ctrl+C: serialise the current multi-selection into the module-level
        cross-editor clipboard so it can be pasted into any open editor."""
        global _CROSS_EDITOR_CLIPBOARD, _CROSS_EDITOR_CLIPBOARD_SOURCE
        comps = list(self._multi_sel_comps)
        wires = list(self._multi_sel_wires)
        notes = list(self._multi_sel_notes)
        if not (comps or wires or notes):
            self.status_var.set("Nothing selected to copy")
            return
        self._update_cross_clipboard_from_multi()
        total = len(comps) + len(wires) + len(notes)
        self.status_var.set(
            f"{total} item{'s' if total != 1 else ''} copied – "
            "Ctrl+V in any open editor to paste")

    def paste_from_cross_clipboard(self, event=None):
        """Ctrl+V: paste items from the cross-editor clipboard at the cursor,
        enter multi-move so the user can position them before placing."""
        global _CROSS_EDITOR_CLIPBOARD
        if not _CROSS_EDITOR_CLIPBOARD:
            self.status_var.set("Clipboard is empty")
            return
        data = _CROSS_EDITOR_CLIPBOARD
        # Compute centroid of clipboard items
        xs, ys = [], []
        for cd in data.get('components', []):
            xs.append(cd['x']); ys.append(cd['y'])
        for wd in data.get('wires', []):
            xs += [wd['x1'], wd['x2']]; ys += [wd['y1'], wd['y2']]
        for nd in data.get('text_notes', []):
            xs.append(nd['x']); ys.append(nd['y'])
        cx = (min(xs) + max(xs)) / 2 if xs else 0
        cy = (min(ys) + max(ys)) / 2 if ys else 0
        dx = self._cursor_x - cx
        dy = self._cursor_y - cy
        # Snap offset to grid
        g = self.GRID_SIZE
        dx = round(dx / g) * g
        dy = round(dy / g) * g
        # Reconstruct items offset to cursor
        new_comps, new_wires, new_notes = [], [], []
        for cd in data.get('components', []):
            c = Component(cd['comp_type'], cd['x'] + dx, cd['y'] + dy, 'TMP')
            if cd['comp_type'] == 'LibInst':
                _sym_data = self._load_symbol_data(
                    cd.get('lib_name'), cd.get('cell_name'),
                    cd.get('view_name', 'symbol'))
                _prefix = (_sym_data or {}).get('prefix', 'X')
                _exist  = {e.instance_name for e in self.components}
                _n = 1
                while f'{_prefix}{_n}' in _exist:
                    _n += 1
                c.instance_name = f'{_prefix}{_n}'
                c.lib_name     = cd.get('lib_name')
                c.cell_name    = cd.get('cell_name')
                c.view_name    = cd.get('view_name', 'symbol')
                c.lib_props    = cd.get('lib_props', {})
                c.lib_sym_data = _sym_data
            else:
                c.instance_name = self.get_next_instance_name(cd['comp_type'])
                c.lib_name     = None
                c.cell_name    = None
                c.view_name    = None
                c.lib_props    = {}
                c.lib_sym_data = None
            c.rotation       = cd.get('rotation', 0)
            c.flip_v         = cd.get('flip_v', False)
            c.flip_h         = cd.get('flip_h', False)
            c.value          = cd.get('value', '')
            c.mos_params     = cd.get('mos_params', {})
            c.port_direction = cd.get('port_direction', 'input')
            c.param_display  = cd.get('param_display', {})
            c.color          = cd.get('color', None)
            c.selected = True
            self.components.append(c)
            new_comps.append(c)
        for wd in data.get('wires', []):
            w = Wire(wd['x1'] + dx, wd['y1'] + dy,
                     wd['x2'] + dx, wd['y2'] + dy)
            w.net_name        = wd.get('net_name', '')
            w.net_name_manual = wd.get('net_name_manual', bool(w.net_name))
            w.color           = wd.get('color', None)
            w.selected = True
            self.wires.append(w)
            new_wires.append(w)
        for nd in data.get('text_notes', []):
            n = TextNote(nd['x'] + dx, nd['y'] + dy,
                         nd['text'], nd.get('font_size', 10),
                         nd.get('font_bold', False))
            n.color = nd.get('color', None)
            n.selected = True
            self.text_notes.append(n)
            new_notes.append(n)
        self._deselect_multi()
        self._multi_sel_comps    = new_comps
        self._multi_sel_wires    = new_wires
        self._multi_sel_notes    = new_notes
        self._multi_moving       = True
        self._multi_move_is_copy = True
        self._multi_move_anchor  = (self._cursor_x, self._cursor_y)
        total = len(new_comps) + len(new_wires) + len(new_notes)
        self._snapshot()
        self.full_redraw()
        self.status_var.set(
            f"{total} item{'s' if total != 1 else ''} pasted – "
            "move cursor, click to place")

    def duplicate_at_cursor(self, event=None):
        """Duplicate all multi-selected items, or the item under the cursor."""
        g = self.GRID_SIZE

        # Multi-selection duplicate
        if self._multi_sel_comps or self._multi_sel_wires or self._multi_sel_notes:
            new_comps = []
            new_wires = []
            new_notes = []
            # Snapshot BEFORE copies are appended so a single undo removes everything
            self._snapshot()
            # Write to cross-editor clipboard so other windows can paste
            self._update_cross_clipboard_from_multi()
            for comp in self._multi_sel_comps:
                nc = comp.clone()
                if comp.comp_type == 'LibInst':
                    _px = (comp.lib_sym_data or {}).get('prefix', 'X')
                    _ex = {e.instance_name for e in self.components}
                    _ni = 1
                    while f'{_px}{_ni}' in _ex:
                        _ni += 1
                    nc.instance_name = f'{_px}{_ni}'
                else:
                    nc.instance_name = self.get_next_instance_name(comp.comp_type)
                nc.x = comp.x
                nc.y = comp.y
                self.components.append(nc)
                new_comps.append(nc)
            for wire in self._multi_sel_wires:
                nw = wire.clone()
                self.wires.append(nw)
                new_wires.append(nw)
            for note in self._multi_sel_notes:
                nn = TextNote(note.x, note.y, note.text,
                              note.font_size, note.font_bold)
                nn.color = note.color
                self.text_notes.append(nn)
                new_notes.append(nn)
            # Deselect originals, select copies, enter multi-move
            self._deselect_multi()
            self._multi_sel_comps    = new_comps
            self._multi_sel_wires    = new_wires
            self._multi_sel_notes    = new_notes
            self._multi_moving       = True
            self._multi_move_is_copy = True
            self._multi_move_anchor  = (self._cursor_x, self._cursor_y)
            for nc in new_comps:
                nc.selected = True
            for nw in new_wires:
                nw.selected = True
            for nn in new_notes:
                nn.selected = True
            self.status_var.set(
                f"{len(new_comps)+len(new_wires)+len(new_notes)} items duplicated – "
                "move cursor, click to place")
            return

        cx, cy = self._cursor_x * self.zoom, -self._cursor_y * self.zoom

        # Try component first
        for comp in reversed(self.components):
            if self._hit_component(comp, cx, cy):
                self._snapshot()   # capture state before copy is added
                new_comp = comp.clone()
                if comp.comp_type == 'LibInst':
                    _px = (comp.lib_sym_data or {}).get('prefix', 'X')
                    _ex = {e.instance_name for e in self.components}
                    _ni = 1
                    while f'{_px}{_ni}' in _ex:
                        _ni += 1
                    new_comp.instance_name = f'{_px}{_ni}'
                else:
                    new_comp.instance_name = self.get_next_instance_name(comp.comp_type)
                new_comp.x = self._cursor_x
                new_comp.y = self._cursor_y
                self.components.append(new_comp)
                # Select the copy and enter floating move mode
                self.deselect_all()
                self.select_tool('Select')
                new_comp.selected = True
                self.selected_component = new_comp
                self._copy_in_progress = True
                self.moving = True
                self.status_var.set(
                    f"Duplicated as {new_comp.instance_name} – move to position, right-click to place, Esc to cancel")
                return

        # Try wire – float copy with cursor until click places it
        g = self.GRID_SIZE
        for wire in self.wires:
            if self._hit_wire(wire, cx, cy):
                new_wire = wire.clone()
                self._copy_wire_pending = new_wire
                self._copy_wire_offsets = (
                    wire.x1 - self._cursor_x, wire.y1 - self._cursor_y,
                    wire.x2 - self._cursor_x, wire.y2 - self._cursor_y,
                )
                self._copy_wire_in_progress = True
                self.deselect_all()
                self.select_tool('Select')
                self.status_var.set(
                    "Wire copied – move to position, click to place, Esc to cancel")
                return

        # Try text note
        wx, wy = self._cursor_x, self._cursor_y
        for note in self.text_notes:
            if abs(note.x - wx) < 30 and abs(note.y - wy) < 20:
                new_note = TextNote(note.x, note.y, note.text,
                                    note.font_size, note.font_bold)
                new_note.color = note.color
                self._snapshot()
                self.text_notes.append(new_note)
                self.deselect_all()
                new_note.selected       = True
                self.selected_text_note = new_note
                self._drag_text_note    = new_note
                self._press_wx          = new_note.x
                self._press_wy          = new_note.y
                self._drag_active       = True
                self.draw_text_note(new_note)
                self.status_var.set(
                    'Text note copied – move cursor, click to place, Esc to cancel')
                return

    # ═══════════════════════════════════════════════════ Place component ════

    def prompt_port_and_place(self, event=None):
        """Open a modeless port-queue dialog; clicking canvas places ports in order."""
        if self._port_dlg is not None:
            try:
                self._port_dlg.lift()
                self._port_dlg.focus_force()
                return
            except tk.TclError:
                self._port_dlg = None

        dlg = tk.Toplevel(self.root)
        dlg.title("Place Ports")
        dlg.resizable(False, False)
        dlg.transient(self.root)
        self._port_dlg = dlg

        tk.Label(dlg, text="Port names (space-separated):",
                 font=('Arial', 10)).pack(padx=8, pady=(8, 2), anchor=tk.W)
        entry_var = tk.StringVar()
        entry = tk.Entry(dlg, textvariable=entry_var, width=32, font=('Arial', 10))
        entry.pack(padx=8, pady=2, fill=tk.X)
        entry.focus_set()

        tk.Label(dlg, text="Direction:",
                 font=('Arial', 9)).pack(padx=8, pady=(4, 1), anchor=tk.W)
        dir_var = tk.StringVar(value=self._pending_port_direction)
        dir_frame = tk.Frame(dlg)
        dir_frame.pack(padx=8, fill=tk.X)
        tk.Radiobutton(dir_frame, text='input',       variable=dir_var,
                       value='input').pack(side=tk.LEFT)
        tk.Radiobutton(dir_frame, text='output',      variable=dir_var,
                       value='output').pack(side=tk.LEFT)
        tk.Radiobutton(dir_frame, text='inputOutput', variable=dir_var,
                       value='inputOutput').pack(side=tk.LEFT)

        _pp = self._load_port_purposes()
        _pt_list = list(_pp.keys())
        tp_frame = tk.Frame(dlg)
        tp_frame.pack(padx=8, fill=tk.X, pady=(4, 0))
        tk.Label(tp_frame, text='Port Type:',
                 font=('Arial', 9)).pack(side=tk.LEFT, padx=(0, 4))
        type_var = tk.StringVar(value=self._pending_port_type)
        _type_cb3 = ttk.Combobox(tp_frame, textvariable=type_var, values=_pt_list,
                                   state='readonly', width=14)
        _type_cb3.pack(side=tk.LEFT)
        pu_frame = tk.Frame(dlg)
        pu_frame.pack(padx=8, fill=tk.X, pady=(2, 0))
        tk.Label(pu_frame, text='Purpose:',
                 font=('Arial', 9)).pack(side=tk.LEFT, padx=(0, 4))
        purpose_var = tk.StringVar(value=self._pending_port_purpose)
        _purpose_cb3 = ttk.Combobox(pu_frame, textvariable=purpose_var,
                                     values=_pp.get(self._pending_port_type, []),
                                     state='readonly', width=14)
        _purpose_cb3.pack(side=tk.LEFT)
        def _upd_psp3(*_, _pp=_pp, _pcb=_purpose_cb3):
            t = type_var.get()
            ps = _pp.get(t, [])
            _pcb['values'] = ps
            if purpose_var.get() not in ps and ps:
                purpose_var.set(ps[0])
        type_var.trace_add('write', _upd_psp3)

        tk.Label(dlg, text="Pending:",
                 font=('Arial', 9, 'bold')).pack(padx=8, pady=(6, 1), anchor=tk.W)
        listbox = tk.Listbox(dlg, height=5, width=30, font=('Courier', 10),
                             selectmode=tk.SINGLE)
        listbox.pack(padx=8, pady=2, fill=tk.BOTH)

        status_lbl = tk.Label(dlg, text="Enter names then click canvas to place.",
                              font=('Arial', 9), fg='#444444')
        status_lbl.pack(padx=8, pady=(2, 4))

        def _refresh():
            listbox.delete(0, tk.END)
            for name in self._port_queue:
                listbox.insert(tk.END, name)
            if self._port_queue:
                listbox.itemconfig(0, bg='#C8E6C9', fg='#1B5E20')
                status_lbl.config(
                    text=f"Click canvas  \u2192  '{self._port_queue[0]}'  ({len(self._port_queue)} left)")
            else:
                status_lbl.config(text="Queue empty \u2013 enter more names or close.")

        def _set_queue(evt=None):
            raw   = entry_var.get().split()
            valid = [n for n in raw if self.IDENT_RE.match(n)]
            bad   = [n for n in raw if not self.IDENT_RE.match(n)]
            if bad:
                messagebox.showwarning(
                    'Invalid names',
                    'Names must start with a letter and contain only '
                    'letters, digits, and underscores.\n\n'
                    'Rejected: ' + ', '.join(bad),
                    parent=dlg)
            if valid:
                self._port_queue = valid
                self._pending_port_direction = dir_var.get()
                self._pending_port_type      = type_var.get()
                self._pending_port_purpose   = purpose_var.get()
                self._pending_port_name = valid[0]
                _refresh()
                entry_var.set('')
                self.select_tool('Port')
                self.root.lift()
                self.root.focus_force()

        def _clear_queue():
            self._port_queue = []
            self._pending_port_name = ''
            self.select_tool('Select')
            _refresh()

        def _on_close():
            self._port_queue        = []
            self._pending_port_name = ''
            self._port_dlg          = None
            self._port_dlg_refresh  = None
            self.select_tool('Select')
            dlg.destroy()

        btn_frame = tk.Frame(dlg)
        btn_frame.pack(padx=8, pady=(0, 8), fill=tk.X)
        tk.Button(btn_frame, text="Set Queue", command=_set_queue,
                  bg='#C8E6C9', fg='#1B5E20').pack(side=tk.LEFT, padx=(0, 4))
        tk.Button(btn_frame, text="Clear",
                  command=_clear_queue).pack(side=tk.LEFT, padx=4)
        tk.Button(btn_frame, text="Close",
                  command=_on_close).pack(side=tk.RIGHT)

        entry.bind('<Return>', _set_queue)
        dlg.protocol("WM_DELETE_WINDOW", _on_close)
        dlg.bind('<Escape>', lambda e: _on_close())
        self._port_dlg_refresh = _refresh

    def place_component(self, comp_type, x, y):
        self._snapshot()
        if comp_type == 'Port' and self._pending_port_name:
            name = self._pending_port_name
            self._pending_port_name = ''          # consume so next auto-name is fresh
        else:
            name = self.get_next_instance_name(comp_type)
        comp = Component(comp_type, x, y, name)
        if comp_type == 'Port':
            comp.port_direction = self._pending_port_direction
            comp.port_type      = self._pending_port_type
            comp.port_purpose   = self._pending_port_purpose
        comp.rotation = self._pending_rotation
        comp.flip_h   = self._pending_flip_h
        comp.flip_v   = self._pending_flip_v
        self.components.append(comp)
        self.draw_component(comp)
        self.status_var.set(f"Placed {name}.")
        # Port queue: advance to next name or exit placement mode
        if comp_type == 'Port' and self._port_queue:
            if self._port_queue:
                self._port_queue.pop(0)   # remove the name just placed
            if self._port_queue:
                self._pending_port_name = self._port_queue[0]
                if self._port_dlg_refresh:
                    try:
                        self._port_dlg_refresh()
                    except tk.TclError:
                        self._port_dlg = None
                        self._port_dlg_refresh = None
                return   # stay in Port tool mode
            else:
                if self._port_dlg_refresh:
                    try:
                        self._port_dlg_refresh()
                    except tk.TclError:
                        self._port_dlg = None
                        self._port_dlg_refresh = None
        self.select_tool('Select')

    def _place_lib_component(self, x, y):
        """Place the pending library component at world (x, y)."""
        if not self._pending_sym_data:
            self.status_var.set("No symbol selected.")
            return
        if self._is_recursive_master_target(self._pending_lib_name,
                                            self._pending_cell_name):
            messagebox.showwarning(
                'Recursive Definition Blocked',
                'Placing a cell inside its own schematic is not allowed.',
                parent=self.root)
            self.select_tool('Select')
            return
        self._snapshot()
        # Derive instance prefix from symbol.json prefix field
        _prefix = self._pending_sym_data.get('prefix', 'X')
        # Check against ALL component instance names to avoid any collision
        existing = {c.instance_name for c in self.components}
        _n = 1
        while f"{_prefix}{_n}" in existing:
            _n += 1
        name = f"{_prefix}{_n}"
        comp = Component('LibInst', x, y, name)
        comp.rotation     = self._pending_rotation
        comp.flip_h       = self._pending_flip_h
        comp.flip_v       = self._pending_flip_v
        comp.lib_name     = self._pending_lib_name
        comp.cell_name    = self._pending_cell_name
        comp.view_name    = self._pending_view_name or 'symbol'
        comp.lib_props    = {k: dict(v) for k, v in self._pending_lib_props.items()}
        comp.lib_sym_data = self._pending_sym_data
        self.components.append(comp)
        self.draw_component(comp)
        self.status_var.set(
            f"Placed {name} ({comp.lib_name}/{comp.cell_name}) – "
            "click to place another; Esc to stop")

    def open_add_instance_dialog(self):
        """Open (or raise) the Add Instance dialog for placing library cells."""
        if self._add_inst_dlg is not None:
            try:
                self._add_inst_dlg.deiconify()
                self._add_inst_dlg.lift()
                self._add_inst_dlg.focus_force()
                return
            except tk.TclError:
                self._add_inst_dlg = None

        dlg = tk.Toplevel(self.root)
        dlg.title("Add Instance")
        dlg.resizable(True, True)
        self._add_inst_dlg = dlg

        def _on_close():
            self._add_inst_dlg = None
            if self.current_tool == 'LibInst':
                self.select_tool('Select')
            dlg.destroy()

        dlg.protocol("WM_DELETE_WINDOW", _on_close)

        # ── Library / Cell chooser ───────────────────────────────────────
        top_frm = tk.Frame(dlg)
        top_frm.pack(fill=tk.BOTH, expand=True, padx=8, pady=(8, 0))

        # Library list
        lib_frm = tk.LabelFrame(top_frm, text="Library", font=('Arial', 9, 'bold'))
        lib_frm.grid(row=0, column=0, sticky=tk.NSEW, padx=(0, 4))
        top_frm.columnconfigure(0, weight=1)
        lib_sb = tk.Scrollbar(lib_frm, orient=tk.VERTICAL)
        lib_lb = tk.Listbox(lib_frm, height=8, exportselection=False,
                             yscrollcommand=lib_sb.set, font=('Courier', 9))
        lib_sb.config(command=lib_lb.yview)
        lib_sb.pack(side=tk.RIGHT, fill=tk.Y)
        lib_lb.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        # Cell list
        cell_frm = tk.LabelFrame(top_frm, text="Cell", font=('Arial', 9, 'bold'))
        cell_frm.grid(row=0, column=1, sticky=tk.NSEW, padx=(4, 0))
        top_frm.columnconfigure(1, weight=2)
        cell_sb = tk.Scrollbar(cell_frm, orient=tk.VERTICAL)
        cell_lb = tk.Listbox(cell_frm, height=8, exportselection=False,
                              yscrollcommand=cell_sb.set, font=('Courier', 9))
        cell_sb.config(command=cell_lb.yview)
        cell_sb.pack(side=tk.RIGHT, fill=tk.Y)
        cell_lb.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        # Symbol availability indicator
        sym_status_var = tk.StringVar(value="")
        sym_status_lbl = tk.Label(dlg, textvariable=sym_status_var,
                                   font=('Arial', 9), fg='gray')
        sym_status_lbl.pack(fill=tk.X, padx=8, pady=(4, 0))

        # ── Properties editor ────────────────────────────────────────────
        props_outer = tk.LabelFrame(dlg, text="Properties",
                                     font=('Arial', 9, 'bold'))
        props_outer.pack(fill=tk.BOTH, expand=True, padx=8, pady=(4, 0))
        props_canvas = tk.Canvas(props_outer, height=140, highlightthickness=0)
        props_scroll = tk.Scrollbar(props_outer, orient=tk.VERTICAL,
                                     command=props_canvas.yview)
        props_canvas.config(yscrollcommand=props_scroll.set)
        props_scroll.pack(side=tk.RIGHT, fill=tk.Y)
        props_canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        props_frm = tk.Frame(props_canvas)
        props_canvas.create_window((0, 0), window=props_frm, anchor=tk.NW)

        def _resize_props(e):
            props_canvas.configure(scrollregion=props_canvas.bbox('all'))
        props_frm.bind('<Configure>', _resize_props)

        # State
        _state = {
            'lib':       None,
            'lib_path':  None,
            'cell':      None,
            'sym_data':  None,
            'prop_vars': {},   # key → (StringVar, BooleanVar)
        }

        def _build_props_editor(sym_data):
            """Rebuild the properties editor rows from sym_data."""
            for w in props_frm.winfo_children():
                w.destroy()
            _state['prop_vars'] = {}
            props = sym_data.get('properties', {}) if sym_data else {}
            if not props:
                tk.Label(props_frm, text="(no properties)",
                         fg='gray', font=('Arial', 9)).grid(
                    row=0, column=0, columnspan=3, sticky=tk.W, padx=4, pady=2)
                return

            props_frm.columnconfigure(1, weight=1)
            tk.Label(props_frm, text="Property", font=('Arial', 8, 'bold')).grid(
                row=0, column=0, sticky=tk.W, padx=2)
            tk.Label(props_frm, text="Value", font=('Arial', 8, 'bold')).grid(
                row=0, column=1, sticky=tk.W, padx=2)
            tk.Label(props_frm, text="Show", font=('Arial', 8, 'bold')).grid(
                row=0, column=2, sticky=tk.W, padx=2)

            for row_i, (key, pdef) in enumerate(props.items(), start=1):
                nom    = pdef.get('nom', '')
                vis    = pdef.get('visible', False)
                use_r  = pdef.get('use_range', False)
                pmin   = pdef.get('min', '')
                pmax   = pdef.get('max', '')

                tk.Label(props_frm, text=key + ':', font=('Courier', 9)).grid(
                    row=row_i, column=0, sticky=tk.W, padx=4, pady=1)
                val_var = tk.StringVar(value=nom)
                vis_var = tk.BooleanVar(value=bool(vis))
                ent = tk.Entry(props_frm, textvariable=val_var, width=16)
                ent.grid(row=row_i, column=1, sticky=tk.EW, padx=2, pady=1)
                tk.Checkbutton(props_frm, variable=vis_var).grid(
                    row=row_i, column=2, padx=2)

                if use_r and (pmin != '' or pmax != ''):
                    range_str = ''
                    try:
                        _lo = float(pmin) if pmin != '' else None
                        _hi = float(pmax) if pmax != '' else None
                    except (ValueError, TypeError):
                        _lo = _hi = None

                    def _check_range(event, _k=key, _lo=_lo, _hi=_hi,
                                     _v=val_var):
                        raw = _v.get().strip()
                        try:
                            fv = float(raw)
                        except ValueError:
                            return   # non-numeric, let it pass
                        clamped = fv
                        msg = None
                        if _lo is not None and fv < _lo:
                            clamped = _lo
                            msg = (f'"{_k}" value {fv} is below minimum {_lo}. '
                                   f'Clamped to {_lo}.')
                        elif _hi is not None and fv > _hi:
                            clamped = _hi
                            msg = (f'"{_k}" value {fv} is above maximum {_hi}. '
                                   f'Clamped to {_hi}.')
                        if msg:
                            import tkinter.messagebox as _mb
                            _mb.showwarning(
                                'Out of Range',
                                msg + f'\nAllowed range: [{_lo}, {_hi}]',
                                parent=dlg)
                            _v.set(str(clamped))
                    ent.bind('<FocusOut>', _check_range)
                    ent.bind('<Return>',   _check_range)

                _state['prop_vars'][key] = (val_var, vis_var)

        def _get_lib_props():
            """Return lib_props dict from current prop_vars state."""
            result = {}
            for key, (vv, bv) in _state['prop_vars'].items():
                result[key] = {'value': vv.get().strip(),
                                'visible': bv.get()}
            return result

        def _on_lib_select(event=None):
            sel = lib_lb.curselection()
            if not sel:
                return
            lib_name = lib_lb.get(sel[0])
            _state['lib'] = lib_name
            libs_dict = load_libs()
            _state['lib_path'] = libs_dict.get(lib_name, '')
            # Populate cells
            cell_lb.delete(0, tk.END)
            _state['cell'] = None
            _state['sym_data'] = None
            sym_status_var.set("")
            _build_props_editor(None)
            try:
                cells = get_cells(_state['lib_path'])
            except Exception:
                cells = []
            for c in cells:
                cell_lb.insert(tk.END, c)

        def _on_cell_select(event=None):
            sel = cell_lb.curselection()
            if not sel:
                return
            cell_name = cell_lb.get(sel[0])
            _state['cell'] = cell_name
            # Check for symbol view
            from pathlib import Path
            cell_path = Path(_state['lib_path']) / cell_name
            sym_path  = cell_path / 'symbol' / 'symbol.json'
            if sym_path.exists():
                try:
                    sym_data = json.loads(sym_path.read_text())
                    _state['sym_data'] = sym_data
                    sym_status_var.set(
                        f"✓ Symbol view found  ({_state['lib']}/{cell_name}/symbol)")
                    sym_status_lbl.config(fg='#006600')
                    _build_props_editor(sym_data)
                except Exception as e:
                    _state['sym_data'] = None
                    sym_status_var.set(f"Error reading symbol: {e}")
                    sym_status_lbl.config(fg='#cc0000')
                    _build_props_editor(None)
            else:
                _state['sym_data'] = None
                sym_status_var.set("✗ No symbol view available for this cell")
                sym_status_lbl.config(fg='#cc0000')
                _build_props_editor(None)

        lib_lb.bind('<<ListboxSelect>>', _on_lib_select)
        cell_lb.bind('<<ListboxSelect>>', _on_cell_select)

        # Populate library list
        try:
            libs_dict = load_libs()
            for lib_name in sorted(libs_dict.keys()):
                lib_lb.insert(tk.END, lib_name)
        except Exception:
            pass

        # ── Buttons ──────────────────────────────────────────────────────
        btn_frm = tk.Frame(dlg)
        btn_frm.pack(fill=tk.X, padx=8, pady=(6, 8))

        def _do_place():
            if _state['sym_data'] is None:
                import tkinter.messagebox as _mb
                _mb.showwarning('No Symbol',
                                'Please select a cell with a symbol view.',
                                parent=dlg)
                return
            if self._is_recursive_master_target(_state['lib'], _state['cell']):
                messagebox.showwarning(
                    'Recursive Definition Blocked',
                    'Placing a cell inside its own schematic is not allowed.',
                    parent=dlg)
                return
            # Commit pending state
            self._pending_lib_name  = _state['lib']
            self._pending_cell_name = _state['cell']
            self._pending_view_name = 'symbol'
            self._pending_sym_data  = _state['sym_data']
            self._pending_lib_props = _get_lib_props()
            self._pending_rotation  = 0
            self._pending_flip_h    = False
            self._pending_flip_v    = False
            self.select_tool('LibInst')
            dlg.withdraw()   # hide but keep alive for re-use
            self._add_inst_dlg = dlg
            self.status_var.set(
                f"Placing {_state['lib']}/{_state['cell']} – "
                "click to place; r/h/v to rotate/flip; Esc to cancel")
            # Re-open when Escape or after placing (handled externally)

        def _do_cancel():
            _on_close()

        ttk.Button(btn_frm, text='Place', command=_do_place).pack(
            side=tk.LEFT, padx=(0, 4))
        ttk.Button(btn_frm, text='Cancel', command=_do_cancel).pack(
            side=tk.LEFT)

        dlg.bind('<Return>', lambda e: _do_place())
        dlg.bind('<Escape>', lambda e: _do_cancel())
        dlg.focus_force()

    def _get_selected_libinst_targets(self, fallback_comp=None):
        """Return selected LibInst components (or fallback if none selected)."""
        targets = []
        for c in self._multi_sel_comps:
            if c.comp_type == 'LibInst' and c not in targets:
                targets.append(c)
        if self.selected_component and self.selected_component.comp_type == 'LibInst':
            if self.selected_component not in targets:
                targets.append(self.selected_component)
        if fallback_comp is not None and fallback_comp.comp_type == 'LibInst':
            if fallback_comp not in targets:
                targets.append(fallback_comp)
        return targets

    def _apply_libinst_master_change(self, targets, lib_name, cell_name, sym_data,
                                     view_name='symbol'):
        """Apply a new master to targets, preserving common properties by name."""
        schema = sym_data.get('properties', {}) if sym_data else {}
        for comp in targets:
            old_props = comp.lib_props or {}
            new_props = {}
            for key, pdef in schema.items():
                if key in old_props:
                    prev = old_props.get(key, {})
                    new_props[key] = {
                        'value': prev.get('value', pdef.get('nom', '')),
                        'visible': bool(prev.get('visible', pdef.get('visible', False))),
                    }
                else:
                    new_props[key] = {
                        'value': pdef.get('nom', ''),
                        'visible': bool(pdef.get('visible', False)),
                    }
            comp.lib_name = lib_name
            comp.cell_name = cell_name
            comp.view_name = view_name
            comp.lib_sym_data = sym_data
            comp.lib_props = new_props

    def open_edit_master_dialog(self, fallback_comp=None):
        """Choose a new library/cell master for selected LibInst components."""
        targets = self._get_selected_libinst_targets(fallback_comp)
        if not targets:
            messagebox.showwarning('No LibInst Selection',
                                   'Select one or more library instances first.',
                                   parent=self.root)
            return

        ref = targets[0]
        dlg = tk.Toplevel(self.root)
        dlg.title('Edit Master')
        dlg.resizable(True, True)
        dlg.transient(self.root)
        dlg.grab_set()

        top_frm = tk.Frame(dlg)
        top_frm.pack(fill=tk.BOTH, expand=True, padx=8, pady=(8, 0))

        lib_frm = tk.LabelFrame(top_frm, text='Library', font=('Arial', 9, 'bold'))
        lib_frm.grid(row=0, column=0, sticky=tk.NSEW, padx=(0, 4))
        top_frm.columnconfigure(0, weight=1)
        lib_sb = tk.Scrollbar(lib_frm, orient=tk.VERTICAL)
        lib_lb = tk.Listbox(lib_frm, height=8, exportselection=False,
                            yscrollcommand=lib_sb.set, font=('Courier', 9))
        lib_sb.config(command=lib_lb.yview)
        lib_sb.pack(side=tk.RIGHT, fill=tk.Y)
        lib_lb.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        cell_frm = tk.LabelFrame(top_frm, text='Cell', font=('Arial', 9, 'bold'))
        cell_frm.grid(row=0, column=1, sticky=tk.NSEW, padx=(4, 0))
        top_frm.columnconfigure(1, weight=2)
        cell_sb = tk.Scrollbar(cell_frm, orient=tk.VERTICAL)
        cell_lb = tk.Listbox(cell_frm, height=8, exportselection=False,
                             yscrollcommand=cell_sb.set, font=('Courier', 9))
        cell_sb.config(command=cell_lb.yview)
        cell_sb.pack(side=tk.RIGHT, fill=tk.Y)
        cell_lb.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        sym_status_var = tk.StringVar(value='')
        sym_status_lbl = tk.Label(dlg, textvariable=sym_status_var,
                                  font=('Arial', 9), fg='gray')
        sym_status_lbl.pack(fill=tk.X, padx=8, pady=(4, 0))

        info_var = tk.StringVar(
            value=(f'Selected LibInst objects: {len(targets)}\n'
                   f'Current: {ref.lib_name or "?"}/{ref.cell_name or "?"}/{ref.view_name or "symbol"}'))
        tk.Label(dlg, textvariable=info_var, justify=tk.LEFT,
                 font=('Arial', 8), fg='#666666').pack(fill=tk.X, padx=8, pady=(2, 0))

        _state = {
            'lib': ref.lib_name,
            'lib_path': None,
            'cell': ref.cell_name,
            'sym_data': None,
        }

        def _on_lib_select(event=None):
            sel = lib_lb.curselection()
            if not sel:
                return
            lib_name = lib_lb.get(sel[0])
            _state['lib'] = lib_name
            libs_dict = load_libs()
            _state['lib_path'] = libs_dict.get(lib_name, '')
            cell_lb.delete(0, tk.END)
            _state['cell'] = None
            _state['sym_data'] = None
            sym_status_var.set('')
            try:
                cells = get_cells(_state['lib_path'])
            except Exception:
                cells = []
            for c in cells:
                cell_lb.insert(tk.END, c)

        def _on_cell_select(event=None):
            sel = cell_lb.curselection()
            if not sel:
                return
            cell_name = cell_lb.get(sel[0])
            _state['cell'] = cell_name
            from pathlib import Path
            cell_path = Path(_state['lib_path']) / cell_name
            sym_path = cell_path / 'symbol' / 'symbol.json'
            if sym_path.exists():
                try:
                    sym_data = json.loads(sym_path.read_text())
                    _state['sym_data'] = sym_data
                    sym_status_var.set(
                        f"✓ Symbol view found  ({_state['lib']}/{cell_name}/symbol)")
                    sym_status_lbl.config(fg='#006600')
                except Exception as e:
                    _state['sym_data'] = None
                    sym_status_var.set(f'Error reading symbol: {e}')
                    sym_status_lbl.config(fg='#cc0000')
            else:
                _state['sym_data'] = None
                sym_status_var.set('✗ No symbol view available for this cell')
                sym_status_lbl.config(fg='#cc0000')

        lib_lb.bind('<<ListboxSelect>>', _on_lib_select)
        cell_lb.bind('<<ListboxSelect>>', _on_cell_select)

        try:
            libs_dict = load_libs()
            lib_names = sorted(libs_dict.keys())
            for lib_name in lib_names:
                lib_lb.insert(tk.END, lib_name)
            if ref.lib_name in lib_names:
                i = lib_names.index(ref.lib_name)
                lib_lb.selection_set(i)
                lib_lb.see(i)
                _on_lib_select()
                try:
                    cells = list(cell_lb.get(0, tk.END))
                    if ref.cell_name in cells:
                        ci = cells.index(ref.cell_name)
                        cell_lb.selection_set(ci)
                        cell_lb.see(ci)
                        _on_cell_select()
                except Exception:
                    pass
        except Exception:
            pass

        btn_frm = tk.Frame(dlg)
        btn_frm.pack(fill=tk.X, padx=8, pady=(6, 8))

        def _do_ok():
            if _state['sym_data'] is None:
                messagebox.showwarning('No Symbol',
                                       'Please select a cell with a symbol view.',
                                       parent=dlg)
                return
            if self._is_recursive_master_target(_state['lib'], _state['cell']):
                messagebox.showwarning(
                    'Recursive Definition Blocked',
                    'A cell cannot reference itself as its master.',
                    parent=dlg)
                return
            targets_now = self._get_selected_libinst_targets(fallback_comp)
            if not targets_now:
                messagebox.showwarning('No LibInst Selection',
                                       'No selected library instances to update.',
                                       parent=dlg)
                return
            self._snapshot()
            self._apply_libinst_master_change(
                targets_now, _state['lib'], _state['cell'], _state['sym_data'], 'symbol')
            self.full_redraw()
            self.deselect_all()
            if len(targets_now) == 1:
                c = targets_now[0]
                c.selected = True
                self.selected_component = c
                self.redraw_component(c)
                self.show_properties(c)
            else:
                self._multi_sel_comps = list(targets_now)
                for c in targets_now:
                    c.selected = True
                    self.redraw_component(c)
                self.show_multi_properties()
            self.status_var.set(
                f"Updated master to {_state['lib']}/{_state['cell']} for {len(targets_now)} instance(s)")
            dlg.destroy()

        ttk.Button(btn_frm, text='OK', command=_do_ok).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(btn_frm, text='Cancel', command=dlg.destroy).pack(side=tk.LEFT)

        dlg.bind('<Return>', lambda e: _do_ok())
        dlg.bind('<Escape>', lambda e: dlg.destroy())
        dlg.focus_force()

    # ══════════════════════════════════════════════════ Properties panel ════

    def show_properties(self, comp):
        for w in self.props_content.winfo_children():
            w.destroy()

        # ── Library instance properties ────────────────────────────────────
        if comp.comp_type == 'LibInst':
            info_frm = tk.Frame(self.props_content)
            info_frm.pack(fill=tk.X, padx=4, pady=(4, 2))
            info_frm.columnconfigure(1, weight=1)
            _irow = 0
            for _lbl, _val in [('Library:', comp.lib_name or ''),
                                 ('Cell:',    comp.cell_name or ''),
                                 ('Symbol:',  comp.view_name or 'symbol')]:
                tk.Label(info_frm, text=_lbl,
                         font=('Arial', 9, 'bold')).grid(
                    row=_irow, column=0, sticky=tk.W)
                tk.Label(info_frm, text=_val,
                         font=('Arial', 9)).grid(
                    row=_irow, column=1, sticky=tk.W)
                _irow += 1

            tk.Button(info_frm, text='Edit master',
                      command=lambda c=comp: self.open_edit_master_dialog(c)).grid(
                          row=_irow, column=0, columnspan=2,
                          sticky=tk.W, pady=(4, 0))
            tk.Frame(self.props_content, height=1, bg='#cccccc').pack(
                fill=tk.X, padx=4, pady=2)

            frm = tk.Frame(self.props_content)
            frm.pack(fill=tk.X, padx=4)
            frm.columnconfigure(1, weight=1)

            tk.Label(frm, text="Name:").grid(row=0, column=0, sticky=tk.W)
            name_var = tk.StringVar(value=comp.instance_name)
            tk.Entry(frm, textvariable=name_var, width=11).grid(
                row=0, column=1, sticky=tk.EW)
            tk.Label(frm, text=f"Pos: ({comp.x}, {comp.y})").grid(
                row=1, column=0, columnspan=2, sticky=tk.W)
            tk.Label(frm, text=f"Rot:{comp.rotation}°  "
                                f"FH:{comp.flip_h}  FV:{comp.flip_v}").grid(
                row=2, column=0, columnspan=2, sticky=tk.W)

            # Properties section
            sym = comp.lib_sym_data
            sym_props = sym.get('properties', {}) if sym else {}
            lib_prop_vars = {}  # key → (StringVar, BooleanVar)

            if sym_props or comp.lib_props:
                tk.Frame(self.props_content, height=1, bg='#cccccc').pack(
                    fill=tk.X, padx=4, pady=(4, 2))
                pfm = tk.Frame(self.props_content)
                pfm.pack(fill=tk.X, padx=4)
                pfm.columnconfigure(1, weight=1)
                tk.Label(pfm, text="Property",
                         font=('Arial', 8, 'bold')).grid(row=0, column=0, sticky=tk.W)
                tk.Label(pfm, text="Value",
                         font=('Arial', 8, 'bold')).grid(row=0, column=1, sticky=tk.W)
                tk.Label(pfm, text="Vis",
                         font=('Arial', 8, 'bold')).grid(row=0, column=2, sticky=tk.W)

                # Use sym_props as schema for ranges; fallback to comp.lib_props keys
                all_keys = list(sym_props.keys()) if sym_props else list(comp.lib_props.keys())
                for ri, key in enumerate(all_keys, start=1):
                    pdef = sym_props.get(key, {})
                    pdata = comp.lib_props.get(key, {})
                    cur_val = pdata.get('value', pdef.get('nom', ''))
                    cur_vis = pdata.get('visible', pdef.get('visible', False))
                    use_r   = pdef.get('use_range', False)
                    pmin    = pdef.get('min', '')
                    pmax    = pdef.get('max', '')
                    try:
                        _lo = float(pmin) if pmin != '' else None
                        _hi = float(pmax) if pmax != '' else None
                    except (ValueError, TypeError):
                        _lo = _hi = None

                    tk.Label(pfm, text=key + ':', font=('Courier', 9)).grid(
                        row=ri, column=0, sticky=tk.W, padx=2)
                    val_var = tk.StringVar(value=cur_val)
                    vis_var = tk.BooleanVar(value=bool(cur_vis))
                    ent = tk.Entry(pfm, textvariable=val_var, width=11)
                    ent.grid(row=ri, column=1, sticky=tk.EW, padx=2, pady=1)
                    tk.Checkbutton(pfm, variable=vis_var).grid(
                        row=ri, column=2, padx=2)
                    lib_prop_vars[key] = (val_var, vis_var)

                    if use_r and (_lo is not None or _hi is not None):
                        def _rng_check(event, _k=key, _lo=_lo, _hi=_hi, _v=val_var):
                            raw = _v.get().strip()
                            try:
                                fv = float(raw)
                            except ValueError:
                                return
                            clamped = fv
                            msg = None
                            if _lo is not None and fv < _lo:
                                clamped = _lo
                                msg = (f'"{_k}" value {fv} is below minimum {_lo}.'
                                       f'\nAllowed range: [{_lo}, {_hi}]')
                            elif _hi is not None and fv > _hi:
                                clamped = _hi
                                msg = (f'"{_k}" value {fv} is above maximum {_hi}.'
                                       f'\nAllowed range: [{_lo}, {_hi}]')
                            if msg:
                                import tkinter.messagebox as _mb
                                _mb.showwarning('Out of Range', msg,
                                                parent=self.root)
                                _v.set(str(clamped))
                        ent.bind('<FocusOut>', _rng_check)
                        ent.bind('<Return>',   _rng_check)

            _lib_snap = [False]
            _lib_applying = [False]

            def _apply_lib_props(*_):
                if _lib_applying[0]:
                    return
                _lib_applying[0] = True
                try:
                    if not _lib_snap[0]:
                        self._snapshot()
                        _lib_snap[0] = True
                    n = name_var.get().strip()
                    if n:
                        old = comp.instance_name
                        comp.instance_name = n
                        self._cg_rename_instance(old, n)
                    for key, (vv, bv) in lib_prop_vars.items():
                        comp.lib_props[key] = {
                            'value':   vv.get().strip(),
                            'visible': bv.get(),
                        }
                    self.redraw_component(comp)
                finally:
                    _lib_applying[0] = False

            name_var.trace_add('write', _apply_lib_props)
            for vv, bv in lib_prop_vars.values():
                vv.trace_add('write', _apply_lib_props)
                bv.trace_add('write', _apply_lib_props)
            return   # done for LibInst – don't fall through to built-in path

        tk.Label(self.props_content, text=comp.comp_type,
                 font=('Arial', 11, 'bold')).pack(pady=(5, 2))

        frm = tk.Frame(self.props_content)
        frm.pack(fill=tk.X, padx=4)
        frm.columnconfigure(1, weight=1)

        row = 0
        display_vars = {}   # key → BooleanVar for "show on schematic"

        name_label = "Port Name:" if comp.comp_type == 'Port' else "Name:"
        tk.Label(frm, text=name_label).grid(row=row, column=0, sticky=tk.W)
        name_var = tk.StringVar(value=comp.instance_name)
        tk.Entry(frm, textvariable=name_var, width=11).grid(
            row=row, column=1, sticky=tk.EW)
        row += 1

        dir_var     = None
        type_var    = None
        purpose_var = None
        if comp.comp_type == 'Port':
            tk.Label(frm, text="Direction:").grid(
                row=row, column=0, sticky=tk.W)
            dir_var = tk.StringVar(value=comp.port_direction)
            dir_menu = tk.OptionMenu(frm, dir_var, 'input', 'output', 'inputOutput')
            dir_menu.config(width=10)
            dir_menu.grid(row=row, column=1, sticky=tk.EW)
            row += 1
            _pp      = self._load_port_purposes()
            _pt_list = list(_pp.keys())
            tk.Label(frm, text="Type:").grid(row=row, column=0, sticky=tk.W)
            type_var = tk.StringVar(value=getattr(comp, 'port_type', _pt_list[0] if _pt_list else 'analog'))
            _type_cb = ttk.Combobox(frm, textvariable=type_var, values=_pt_list,
                                     state='readonly', width=10)
            _type_cb.grid(row=row, column=1, sticky=tk.EW)
            row += 1
            tk.Label(frm, text="Purpose:").grid(row=row, column=0, sticky=tk.W)
            _init_p = _pp.get(getattr(comp, 'port_type', ''), [])
            purpose_var = tk.StringVar(value=getattr(comp, 'port_purpose', _init_p[0] if _init_p else 'voltage'))
            _purpose_cb = ttk.Combobox(frm, textvariable=purpose_var,
                                        values=_init_p, state='readonly', width=10)
            _purpose_cb.grid(row=row, column=1, sticky=tk.EW)
            row += 1
            def _upd_psp(*_, _pp=_pp, _pcb=_purpose_cb):
                t = type_var.get()
                ps = _pp.get(t, [])
                _pcb['values'] = ps
                if purpose_var.get() not in ps and ps:
                    purpose_var.set(ps[0])
            type_var.trace_add('write', _upd_psp)

        val_var = None
        if comp.comp_type in self.HAS_VALUE:
            tk.Label(frm, text="Value:").grid(row=row, column=0, sticky=tk.W)
            val_var = tk.StringVar(value=comp.value)
            tk.Entry(frm, textvariable=val_var, width=11).grid(
                row=row, column=1, sticky=tk.EW)
            bv = tk.BooleanVar(value=bool(comp.param_display.get('value')))
            tk.Checkbutton(frm, variable=bv, text='Show').grid(
                row=row, column=2, sticky=tk.W)
            display_vars['value'] = bv
            row += 1

        rcl_mult_var = None
        if comp.comp_type in ('Resistor', 'Capacitor', 'Inductor'):
            tk.Label(frm, text="Mult (m):").grid(row=row, column=0, sticky=tk.W)
            rcl_mult_var = tk.StringVar(value=comp.mos_params.get('multiplier', ''))
            tk.Entry(frm, textvariable=rcl_mult_var, width=11).grid(
                row=row, column=1, sticky=tk.EW)
            bv = tk.BooleanVar(value=bool(comp.param_display.get('multiplier')))
            tk.Checkbutton(frm, variable=bv, text='Show').grid(
                row=row, column=2, sticky=tk.W)
            display_vars['multiplier'] = bv
            row += 1

        mos_vars = {}
        if comp.comp_type in ('NMOS', 'PMOS'):
            tk.Frame(frm, height=1, bg='#cccccc').grid(
                row=row, column=0, columnspan=3,
                sticky=tk.EW, pady=(4, 2))
            row += 1
            for key, label in [('model',      'Model:'),
                                ('width',      'Width:'),
                                ('length',     'Length:'),
                                ('multiplier', 'Mult (m):'),
                                ('nf',         'NF:')]:
                tk.Label(frm, text=label).grid(
                    row=row, column=0, sticky=tk.W)
                var = tk.StringVar(value=comp.mos_params.get(key, ''))
                tk.Entry(frm, textvariable=var, width=11).grid(
                    row=row, column=1, sticky=tk.EW)
                bv = tk.BooleanVar(value=bool(comp.param_display.get(key)))
                tk.Checkbutton(frm, variable=bv, text='Show').grid(
                    row=row, column=2, sticky=tk.W)
                display_vars[key] = bv
                mos_vars[key] = var
                row += 1

        tk.Label(frm, text=f"Pos: ({comp.x}, {comp.y})").grid(
            row=row, column=0, columnspan=3, sticky=tk.W)
        row += 1
        tk.Label(frm,
                 text=f"Rot:{comp.rotation}°  "
                      f"FV:{comp.flip_v}  FH:{comp.flip_h}").grid(
            row=row, column=0, columnspan=3, sticky=tk.W)

        _snapped = [False]

        _applying = [False]

        def apply_props(*_):
            if _applying[0]:
                return
            _applying[0] = True
            try:
                if not _snapped[0]:
                    self._snapshot()
                    _snapped[0] = True
                n = name_var.get().strip()
                if n:
                    if comp.comp_type == 'Port' and not self.IDENT_RE.match(n):
                        self.status_var.set(
                            'Port name must start with a letter and contain only '
                            'letters, digits, and underscores.')
                        name_var.set(comp.instance_name)
                    else:
                        old_iname = comp.instance_name
                        comp.instance_name = n
                        self._cg_rename_instance(old_iname, n)
                if dir_var is not None:
                    comp.port_direction = dir_var.get()
                if type_var is not None:
                    comp.port_type = type_var.get()
                if purpose_var is not None:
                    comp.port_purpose = purpose_var.get()
                if val_var is not None:
                    comp.value = val_var.get().strip()
                if rcl_mult_var is not None:
                    comp.mos_params['multiplier'] = rcl_mult_var.get().strip()
                for key, var in mos_vars.items():
                    comp.mos_params[key] = var.get().strip()
                for key, bv in display_vars.items():
                    comp.param_display[key] = bv.get()
                if comp.comp_type == 'Port':
                    self.full_redraw()
                else:
                    self.redraw_component(comp)
            finally:
                _applying[0] = False

        # Auto-apply: trace every text StringVar so values commit on each
        # keystroke; keep FocusOut/Return as fallback for checkboxes/menus.
        for var in ([name_var]
                    + ([val_var]       if val_var       is not None else [])
                    + ([rcl_mult_var]  if rcl_mult_var  is not None else [])
                    + list(mos_vars.values())):
            var.trace_add('write', apply_props)
        for widget in frm.winfo_children():
            if isinstance(widget, tk.Entry):
                widget.bind('<Return>',   apply_props)
                widget.bind('<FocusOut>', apply_props)
        if dir_var is not None:
            dir_var.trace_add('write', apply_props)
        if type_var is not None:
            type_var.trace_add('write', apply_props)
        if purpose_var is not None:
            purpose_var.trace_add('write', apply_props)
        for bv in display_vars.values():
            bv.trace_add('write', apply_props)

    def _pick_net_label(self, choices, preferred):
        """Show a small modal dialog letting the user pick one net name from
        *choices* using radio buttons.  Returns the chosen string or None if
        cancelled."""
        win = tk.Toplevel(self.root)
        win.title("Net label conflict")
        win.resizable(False, False)
        win.grab_set()
        result = [None]

        tk.Label(win, text="Multiple net names exist on this net.\nPick the one to keep:",
                 wraplength=300, justify='left').pack(padx=14, pady=(12, 4))

        var = tk.StringVar(value=preferred)
        rb_frame = tk.Frame(win)
        rb_frame.pack(padx=20, pady=4, anchor='w')
        for choice in choices:
            tk.Radiobutton(rb_frame, text=choice, variable=var, value=choice,
                           anchor='w').pack(fill='x', pady=1)

        def _ok():
            result[0] = var.get()
            win.destroy()

        def _cancel():
            win.destroy()

        bf = ttk.Frame(win)
        bf.pack(padx=14, pady=(8, 12))
        ttk.Button(bf, text='OK',     command=_ok).pack(side='left', padx=4)
        ttk.Button(bf, text='Cancel', command=_cancel).pack(side='left', padx=4)
        win.bind('<Return>', lambda e: _ok())
        win.bind('<Escape>', lambda e: _cancel())
        win.wait_window()
        return result[0]

    def label_selected_wire(self):
        """Open a modeless label-queue dialog; clicking wires consumes names in order."""
        # Bring existing dialog to front if already open.
        if self._label_dlg is not None:
            try:
                self._label_dlg.lift()
                self._label_dlg.focus_force()
                return
            except tk.TclError:
                self._label_dlg = None

        dlg = tk.Toplevel(self.root)
        dlg.title("Wire Labels")
        dlg.resizable(False, False)
        dlg.transient(self.root)  # stays above main window but is NOT modal
        self._label_dlg = dlg

        tk.Label(dlg, text="Net names (space-separated):",
                 font=('Arial', 10)).pack(padx=8, pady=(8, 2), anchor=tk.W)
        entry_var = tk.StringVar()
        entry = tk.Entry(dlg, textvariable=entry_var, width=32, font=('Arial', 10))
        entry.pack(padx=8, pady=2, fill=tk.X)
        entry.focus_set()

        tk.Label(dlg, text="Pending:",
                 font=('Arial', 9, 'bold')).pack(padx=8, pady=(6, 1), anchor=tk.W)
        listbox = tk.Listbox(dlg, height=6, width=30, font=('Courier', 10),
                             selectmode=tk.SINGLE)
        listbox.pack(padx=8, pady=2, fill=tk.BOTH)

        status_lbl = tk.Label(dlg, text="Enter names then click wires to label them.",
                              font=('Arial', 9), fg='#444444')
        status_lbl.pack(padx=8, pady=(2, 4))

        def _refresh():
            listbox.delete(0, tk.END)
            for name in self._label_queue:
                listbox.insert(tk.END, name)
            if self._label_queue:
                listbox.itemconfig(0, bg='#C8E6C9', fg='#1B5E20')
                status_lbl.config(
                    text=f"Click a wire  →  '{self._label_queue[0]}'  ({len(self._label_queue)} left)")
            else:
                status_lbl.config(text="Queue empty – enter more names or close.")

        def _set_queue(evt=None):
            raw   = entry_var.get().split()
            valid = [n for n in raw if self.IDENT_RE.match(n)]
            bad   = [n for n in raw if not self.IDENT_RE.match(n)]
            if bad:
                messagebox.showwarning(
                    'Invalid names',
                    'Names must start with a letter and contain only '
                    'letters, digits, and underscores.\n\n'
                    'Rejected: ' + ', '.join(bad),
                    parent=dlg)
            if valid:
                self._label_queue = valid
                _refresh()
                entry_var.set('')
                self.root.lift()
                self.root.focus_force()

        def _clear_queue():
            self._label_queue = []
            _refresh()

        def _on_close():
            self._label_queue       = []
            self._label_dlg         = None
            self._label_dlg_refresh = None
            dlg.destroy()

        btn_frame = tk.Frame(dlg)
        btn_frame.pack(padx=8, pady=(0, 8), fill=tk.X)
        tk.Button(btn_frame, text="Set Queue", command=_set_queue,
                  bg='#C8E6C9', fg='#1B5E20').pack(side=tk.LEFT, padx=(0, 4))
        tk.Button(btn_frame, text="Clear", command=_clear_queue
                  ).pack(side=tk.LEFT, padx=4)
        tk.Button(btn_frame, text="Close", command=_on_close
                  ).pack(side=tk.RIGHT)

        entry.bind('<Return>', _set_queue)
        dlg.protocol("WM_DELETE_WINDOW", _on_close)
        dlg.bind('<Escape>', lambda e: _on_close())

        self._label_dlg_refresh = _refresh

    def show_wire_properties(self, wire):
        for w in self.props_content.winfo_children():
            w.destroy()
        tk.Label(self.props_content, text="Wire / Net",
                 font=('Arial', 11, 'bold')).pack(pady=(5, 2))
        frm = tk.Frame(self.props_content)
        frm.pack(fill=tk.X, padx=4)
        tk.Label(frm, text="Net name:").grid(row=0, column=0, sticky=tk.W)
        net_var = tk.StringVar(value=wire.net_name)
        tk.Entry(frm, textvariable=net_var, width=14).grid(
            row=0, column=1, sticky=tk.EW)
        frm.columnconfigure(1, weight=1)
        if wire.net_name and not wire.net_name_manual:
            tk.Label(self.props_content, text="(propagated – not shown on schematic)",
                     font=('Arial', 7), fg='#888888').pack()
        tk.Label(self.props_content,
                 text=f"({wire.x1},{wire.y1})→({wire.x2},{wire.y2})",
                 font=('Courier', 8), fg='#444444').pack()

        _snapped  = [False]
        _applying = [False]

        def apply_net(*_):
            if _applying[0]:
                return
            _applying[0] = True
            try:
                if not _snapped[0]:
                    self._snapshot()
                    _snapped[0] = True
                old_name = wire.net_name
                name = net_var.get().strip()
                if name and not self.IDENT_RE.match(name):
                    self.status_var.set(
                        'Net name must start with a letter and contain only '
                        'letters, digits, and underscores.')
                    net_var.set(old_name)
                    return
                wire.net_name        = name
                wire.net_name_manual = bool(name)
                if old_name != name:
                    self._cg_rename_net(old_name, name)
                self.full_redraw()
            finally:
                _applying[0] = False

        # Auto-apply: trace StringVar so every keystroke commits the value.
        net_var.trace_add('write', apply_net)
        for widget in frm.winfo_children():
            if isinstance(widget, tk.Entry):
                widget.bind('<Return>',   apply_net)
                widget.bind('<FocusOut>', apply_net)

    def show_text_note_properties(self, note):
        for w in self.props_content.winfo_children():
            w.destroy()
        tk.Label(self.props_content, text="Text Note",
                 font=('Arial', 11, 'bold')).pack(pady=(5, 2))
        frm = tk.Frame(self.props_content)
        frm.pack(fill=tk.X, padx=4)
        frm.columnconfigure(1, weight=1)
        tk.Label(frm, text="Text:").grid(row=0, column=0, sticky=tk.NW, pady=(2, 0))
        txt_frame = tk.Frame(frm)
        txt_frame.grid(row=0, column=1, sticky=tk.EW, pady=(2, 0))
        txt_vsb = tk.Scrollbar(txt_frame, orient=tk.VERTICAL)
        text_widget = tk.Text(txt_frame, width=16, height=4,
                              font=('Arial', 9), wrap=tk.WORD,
                              yscrollcommand=txt_vsb.set)
        txt_vsb.config(command=text_widget.yview)
        txt_vsb.pack(side=tk.RIGHT, fill=tk.Y)
        text_widget.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        text_widget.insert('1.0', note.text)
        tk.Label(frm, text="Font size:").grid(row=1, column=0, sticky=tk.W, pady=(4, 0))
        size_var = tk.StringVar(value=str(note.font_size))
        tk.Entry(frm, textvariable=size_var, width=6).grid(
            row=1, column=1, sticky=tk.W, pady=(4, 0))
        tk.Label(frm, text="Bold:").grid(row=2, column=0, sticky=tk.W, pady=(4, 0))
        bold_var = tk.BooleanVar(value=bool(note.font_bold))
        tk.Checkbutton(frm, variable=bold_var).grid(
            row=2, column=1, sticky=tk.W, pady=(4, 0))
        tk.Label(self.props_content,
                 text=f"Pos: ({note.x}, {note.y})",
                 font=('Courier', 8), fg='#444444').pack()

        _snapped = [False]

        def apply_note(*_):
            if not _snapped[0]:
                self._snapshot()
                _snapped[0] = True
            note.text = text_widget.get('1.0', 'end-1c')
            try:
                note.font_size = max(6, int(size_var.get()))
            except ValueError:
                pass
            note.font_bold = bool(bold_var.get())
            self.draw_text_note(note)

        text_widget.bind('<KeyRelease>', apply_note)
        text_widget.bind('<FocusOut>',   apply_note)
        size_var.trace_add('write', apply_note)
        bold_var.trace_add('write', apply_note)
        size_entry = frm.grid_slaves(row=1, column=1)[0]
        size_entry.bind('<Return>',   apply_note)
        size_entry.bind('<FocusOut>', apply_note)

    def show_multi_properties(self):
        """Properties panel for a multi-selection. Same-type items are editable."""
        for w in self.props_content.winfo_children():
            w.destroy()

        comps = self._multi_sel_comps
        wires = self._multi_sel_wires
        juncs = self._multi_sel_juncs
        n = len(comps) + len(wires) + len(juncs)

        title_text = f"{n} items selected"
        types = {c.comp_type for c in comps}
        if n > 1 and comps and not wires and len(types) == 1 and 'LibInst' in types:
            masters = {(c.lib_name or '?', c.cell_name or '?') for c in comps}
            if len(masters) == 1:
                lib, cell = next(iter(masters))
                title_text = f"{n}× {lib} {cell}"
            else:
                title_text = f"{n}× multiple masters"

        tk.Label(self.props_content,
                 text=title_text,
                 font=('Arial', 11, 'bold')).pack(pady=(5, 2))

        # --- Multiple wires only ---
        if juncs and not comps and not wires:
            tk.Label(self.props_content, text=f"{len(juncs)} junctions",
                     font=('Arial', 9)).pack()
            tk.Label(self.props_content,
                     text="Use Edit Color or Delete for selected junctions.",
                     justify=tk.LEFT, fg='#666666').pack(padx=4, anchor=tk.W)
            return

        if wires and not comps and not juncs:
            tk.Label(self.props_content, text=f"{len(wires)} wires",
                     font=('Arial', 9)).pack()
            frm = tk.Frame(self.props_content)
            frm.pack(fill=tk.X, padx=4)
            frm.columnconfigure(1, weight=1)
            common_net = wires[0].net_name if all(
                w.net_name == wires[0].net_name for w in wires) else ''
            tk.Label(frm, text="Net name:").grid(row=0, column=0, sticky=tk.W)
            net_var = tk.StringVar(value=common_net)
            tk.Entry(frm, textvariable=net_var, width=14).grid(
                row=0, column=1, sticky=tk.EW)

            _snapped = [False]

            def apply_wires(*_):
                if not _snapped[0]:
                    self._snapshot()
                    _snapped[0] = True
                name = net_var.get().strip()
                for w in wires:
                    w.net_name        = name
                    w.net_name_manual = bool(name)
                self.full_redraw()

            net_var.trace_add('write', apply_wires)
            for widget in frm.winfo_children():
                if isinstance(widget, tk.Entry):
                    widget.bind('<Return>',   apply_wires)
                    widget.bind('<FocusOut>', apply_wires)
            return

        # --- Mixed comps + wires, or all comps ---
        if wires and comps or len(types) > 1 or juncs:
            type_str = ', '.join(sorted(types)) if types else ''
            if wires:
                type_str += (' + ' if type_str else '') + f'{len(wires)} wire(s)'
            if juncs:
                type_str += (' + ' if type_str else '') + f'{len(juncs)} junction(s)'
            tk.Label(self.props_content,
                     text=f"Types: {type_str}",
                     justify=tk.LEFT, fg='#555555').pack(padx=4, anchor=tk.W)
            if any(c.comp_type == 'LibInst' for c in comps):
                tk.Button(self.props_content, text='Edit master',
                          command=lambda: self.open_edit_master_dialog(comps[0])).pack(
                              pady=(2, 2), anchor=tk.W, padx=4)
            tk.Label(self.props_content,
                     text="Select same-type items\nto edit together.",
                     justify=tk.LEFT, fg='#888888',
                     font=('Arial', 8)).pack(padx=4, anchor=tk.W)
            return

        # --- Same-type components ---
        comp_type = next(iter(types))

        # --- LibInst same-type multi-edit ---
        if comp_type == 'LibInst':
            tk.Button(self.props_content, text='Edit master',
                      command=lambda: self.open_edit_master_dialog(comps[0])).pack(
                          pady=(2, 2), anchor=tk.W, padx=4)
            cell_names = {c.cell_name for c in comps}
            if len(cell_names) > 1:
                tk.Label(self.props_content,
                         text="Mixed cells:\n" + ", ".join(sorted(cell_names)),
                         fg='#888888', font=('Arial', 8),
                         justify=tk.LEFT).pack(padx=4, anchor=tk.W)
                tk.Label(self.props_content,
                         text="Select same-cell instances\nto edit together.",
                         fg='#888888', font=('Arial', 8)).pack(padx=4, anchor=tk.W)
                return
            ref_comp = comps[0]
            sym = ref_comp.lib_sym_data
            sym_props = sym.get('properties', {}) if sym else {}
            all_keys = list(sym_props.keys()) if sym_props else list(ref_comp.lib_props.keys())
            lib_prop_vars = {}
            if all_keys:
                tk.Frame(self.props_content, height=1, bg='#cccccc').pack(
                    fill=tk.X, padx=4, pady=(2, 2))
                pfm = tk.Frame(self.props_content)
                pfm.pack(fill=tk.X, padx=4)
                pfm.columnconfigure(1, weight=1)
                tk.Label(pfm, text="Property",
                         font=('Arial', 8, 'bold')).grid(row=0, column=0, sticky=tk.W)
                tk.Label(pfm, text="Value",
                         font=('Arial', 8, 'bold')).grid(row=0, column=1, sticky=tk.W)
                tk.Label(pfm, text="Vis",
                         font=('Arial', 8, 'bold')).grid(row=0, column=2, sticky=tk.W)
                for ri, key in enumerate(all_keys, start=1):
                    pdef = sym_props.get(key, {})
                    vals = [c.lib_props.get(key, {}).get('value',
                            pdef.get('nom', '')) for c in comps]
                    vis_vals = [c.lib_props.get(key, {}).get('visible',
                                pdef.get('visible', False)) for c in comps]
                    cv = vals[0] if len(set(vals)) == 1 else ''
                    cv_vis = vis_vals[0] if len(set(vis_vals)) == 1 else False
                    use_r = pdef.get('use_range', False)
                    pmin = pdef.get('min', '')
                    pmax = pdef.get('max', '')
                    try:
                        _lo = float(pmin) if pmin != '' else None
                        _hi = float(pmax) if pmax != '' else None
                    except (ValueError, TypeError):
                        _lo = _hi = None
                    tk.Label(pfm, text=key + ':', font=('Courier', 9)).grid(
                        row=ri, column=0, sticky=tk.W, padx=2)
                    val_var = tk.StringVar(value=cv)
                    vis_var = tk.BooleanVar(value=bool(cv_vis))
                    ent = tk.Entry(pfm, textvariable=val_var, width=11)
                    ent.grid(row=ri, column=1, sticky=tk.EW, padx=2, pady=1)
                    if len(set(vals)) > 1:
                        tk.Label(pfm, text='(mixed)', fg='#888888',
                                 font=('Arial', 7)).grid(row=ri, column=1, sticky=tk.E)
                    tk.Checkbutton(pfm, variable=vis_var).grid(
                        row=ri, column=2, padx=2)
                    lib_prop_vars[key] = (val_var, vis_var)
                    if use_r and (_lo is not None or _hi is not None):
                        def _rng_check(event, _k=key, _lo=_lo, _hi=_hi, _v=val_var):
                            raw = _v.get().strip()
                            try:
                                fv = float(raw)
                            except ValueError:
                                return
                            clamped = fv
                            msg = None
                            if _lo is not None and fv < _lo:
                                clamped = _lo
                                msg = (f'"{_k}" value {fv} is below minimum {_lo}.'
                                       f'\nAllowed range: [{_lo}, {_hi}]')
                            elif _hi is not None and fv > _hi:
                                clamped = _hi
                                msg = (f'"{_k}" value {fv} is above maximum {_hi}.'
                                       f'\nAllowed range: [{_lo}, {_hi}]')
                            if msg:
                                import tkinter.messagebox as _mb
                                _mb.showwarning('Out of Range', msg, parent=self.root)
                                _v.set(str(clamped))
                        ent.bind('<FocusOut>', _rng_check)
                        ent.bind('<Return>',   _rng_check)
            _li_snapped = [False]

            def apply_lib_multi(*_):
                if not _li_snapped[0]:
                    self._snapshot()
                    _li_snapped[0] = True
                for c in comps:
                    for key, (vv, bv) in lib_prop_vars.items():
                        v = vv.get().strip()
                        if key not in c.lib_props:
                            c.lib_props[key] = {}
                        if v:
                            c.lib_props[key]['value'] = v
                        c.lib_props[key]['visible'] = bv.get()
                    self.redraw_component(c)

            for vv, bv in lib_prop_vars.values():
                vv.trace_add('write', apply_lib_multi)
                bv.trace_add('write', apply_lib_multi)
            if all_keys:
                for widget in pfm.winfo_children():
                    if isinstance(widget, tk.Entry):
                        widget.bind('<Return>',   apply_lib_multi)
                        widget.bind('<FocusOut>', apply_lib_multi)
            return

        frm = tk.Frame(self.props_content)
        frm.pack(fill=tk.X, padx=4)
        frm.columnconfigure(1, weight=1)
        row = 0

        # Helper: show "(mixed)" placeholder if values differ
        def common_val(extract):
            vals = [extract(c) for c in comps]
            return vals[0] if len(set(vals)) == 1 else ''

        val_var = None
        if comp_type in self.HAS_VALUE:
            tk.Label(frm, text="Value:").grid(row=row, column=0, sticky=tk.W)
            val_var = tk.StringVar(value=common_val(lambda c: c.value))
            tk.Entry(frm, textvariable=val_var, width=14).grid(
                row=row, column=1, sticky=tk.EW)
            if len({c.value for c in comps}) > 1:
                tk.Label(frm, text="(mixed)", fg='#888888',
                         font=('Arial', 7)).grid(row=row, column=1, sticky=tk.E)
            row += 1

        dir_var = None
        if comp_type == 'Port':
            tk.Label(frm, text="Direction:").grid(row=row, column=0, sticky=tk.W)
            dir_var = tk.StringVar(
                value=common_val(lambda c: c.port_direction) or 'input')
            tk.OptionMenu(frm, dir_var, 'input', 'output').grid(
                row=row, column=1, sticky=tk.EW)
            row += 1

        rcl_mult_var = None
        if comp_type in ('Resistor', 'Capacitor', 'Inductor'):
            tk.Label(frm, text="Mult (m):").grid(row=row, column=0, sticky=tk.W)
            cv = common_val(lambda c: c.mos_params.get('multiplier', ''))
            rcl_mult_var = tk.StringVar(value=cv)
            tk.Entry(frm, textvariable=rcl_mult_var, width=14).grid(
                row=row, column=1, sticky=tk.EW)
            row += 1

        mos_vars = {}
        if comp_type in ('NMOS', 'PMOS'):
            tk.Frame(frm, height=1, bg='#cccccc').grid(
                row=row, column=0, columnspan=2,
                sticky=tk.EW, pady=(4, 2))
            row += 1
            for key, label in [('model', 'Model:'), ('width', 'Width:'),
                                ('length', 'Length:'),
                                ('multiplier', 'Mult (m):'), ('nf', 'NF:')]:
                tk.Label(frm, text=label).grid(row=row, column=0, sticky=tk.W)
                cv = common_val(lambda c, k=key: c.mos_params.get(k, ''))
                var = tk.StringVar(value=cv)
                tk.Entry(frm, textvariable=var, width=14).grid(
                    row=row, column=1, sticky=tk.EW)
                mos_vars[key] = var
                row += 1

        _snapped = [False]

        def apply_multi(*_):
            if not _snapped[0]:
                self._snapshot()
                _snapped[0] = True
            for c in comps:
                if val_var is not None:
                    v = val_var.get().strip()
                    if v:
                        c.value = v
                if rcl_mult_var is not None:
                    v = rcl_mult_var.get().strip()
                    if v:
                        c.mos_params['multiplier'] = v
                if dir_var is not None:
                    c.port_direction = dir_var.get()
                for key, var in mos_vars.items():
                    v = var.get().strip()
                    if v:
                        c.mos_params[key] = v
            if comp_type == 'Port':
                self.full_redraw()
                for c in comps:
                    c.selected = True
                    self.redraw_component(c)
            else:
                for c in comps:
                    self.redraw_component(c)

        for var in ([val_var]      if val_var      is not None else []) + \
                    ([rcl_mult_var] if rcl_mult_var is not None else []) + \
                    list(mos_vars.values()):
            var.trace_add('write', apply_multi)
        for widget in frm.winfo_children():
            if isinstance(widget, tk.Entry):
                widget.bind('<Return>',   apply_multi)
                widget.bind('<FocusOut>', apply_multi)
        if dir_var is not None:
            dir_var.trace_add('write', apply_multi)

    def clear_properties(self):
        for w in self.props_content.winfo_children():
            w.destroy()
        tk.Label(self.props_content,
                 text="Select a component\nor wire to edit",
                 fg='gray').pack(pady=20)

    # ════════════════════════════════════════════════════ Edit dialogs ════

    def edit_component_dialog(self, comp):
        is_mos    = comp.comp_type in ('NMOS', 'PMOS')
        is_port   = comp.comp_type == 'Port'
        has_value = comp.comp_type in self.HAS_VALUE

        base_h = 160
        if is_port:
            base_h += 90  # direction + type + purpose
        if has_value:
            base_h += 30
        if is_mos:
            base_h += 30 + 5 * 30

        dlg = tk.Toplevel(self.root)
        dlg.title(f"Edit {comp.instance_name}")
        dlg.geometry(f"320x{base_h}")
        dlg.grab_set()
        dlg.transient(self.root)

        tk.Label(dlg, text=comp.comp_type,
                 font=('Arial', 12, 'bold')).pack(pady=8)

        frm = tk.Frame(dlg)
        frm.pack(padx=16, fill=tk.X)
        frm.columnconfigure(1, weight=1)

        row = 0

        name_label = "Port Name:" if is_port else "Instance Name:"
        tk.Label(frm, text=name_label).grid(
            row=row, column=0, sticky=tk.W, pady=2)
        name_var = tk.StringVar(value=comp.instance_name)
        entry = tk.Entry(frm, textvariable=name_var)
        entry.grid(row=row, column=1, sticky=tk.EW)
        entry.focus_set()
        row += 1

        dir_var     = None
        type_var    = None
        purpose_var = None
        if is_port:
            tk.Label(frm, text="Direction:").grid(
                row=row, column=0, sticky=tk.W, pady=2)
            dir_var = tk.StringVar(value=comp.port_direction)
            dir_menu = tk.OptionMenu(frm, dir_var, 'input', 'output', 'inputOutput')
            dir_menu.config(width=10)
            dir_menu.grid(row=row, column=1, sticky=tk.EW)
            row += 1
            _pp      = self._load_port_purposes()
            _pt_list = list(_pp.keys())
            tk.Label(frm, text="Type:").grid(row=row, column=0, sticky=tk.W, pady=2)
            type_var = tk.StringVar(value=getattr(comp, 'port_type', _pt_list[0] if _pt_list else 'analog'))
            _type_cb2 = ttk.Combobox(frm, textvariable=type_var, values=_pt_list,
                                      state='readonly', width=10)
            _type_cb2.grid(row=row, column=1, sticky=tk.EW)
            row += 1
            tk.Label(frm, text="Purpose:").grid(row=row, column=0, sticky=tk.W, pady=2)
            _init_p2 = _pp.get(getattr(comp, 'port_type', ''), [])
            purpose_var = tk.StringVar(value=getattr(comp, 'port_purpose', _init_p2[0] if _init_p2 else 'voltage'))
            _purpose_cb2 = ttk.Combobox(frm, textvariable=purpose_var,
                                         values=_init_p2, state='readonly', width=10)
            _purpose_cb2.grid(row=row, column=1, sticky=tk.EW)
            row += 1
            def _upd_psp2(*_, _pp=_pp, _pcb=_purpose_cb2):
                t = type_var.get()
                ps = _pp.get(t, [])
                _pcb['values'] = ps
                if purpose_var.get() not in ps and ps:
                    purpose_var.set(ps[0])
            type_var.trace_add('write', _upd_psp2)

        val_var = None
        if has_value:
            tk.Label(frm, text="Value:").grid(
                row=row, column=0, sticky=tk.W, pady=2)
            val_var = tk.StringVar(value=comp.value)
            tk.Entry(frm, textvariable=val_var).grid(
                row=row, column=1, sticky=tk.EW)
            row += 1

        rcl_mult_var = None
        if comp.comp_type in ('Resistor', 'Capacitor', 'Inductor'):
            tk.Label(frm, text="Mult (m):").grid(
                row=row, column=0, sticky=tk.W, pady=2)
            rcl_mult_var = tk.StringVar(value=comp.mos_params.get('multiplier', ''))
            tk.Entry(frm, textvariable=rcl_mult_var).grid(
                row=row, column=1, sticky=tk.EW)
            row += 1

        mos_vars = {}
        if is_mos:
            tk.Frame(frm, height=1, bg='#cccccc').grid(
                row=row, column=0, columnspan=2,
                sticky=tk.EW, pady=(6, 2))
            row += 1
            for key, label in [('model',      'Model:'),
                                ('width',      'Width:'),
                                ('length',     'Length:'),
                                ('multiplier', 'Mult (m):'),
                                ('nf',         'NF:')]:
                tk.Label(frm, text=label).grid(
                    row=row, column=0, sticky=tk.W, pady=2)
                var = tk.StringVar(value=comp.mos_params.get(key, ''))
                tk.Entry(frm, textvariable=var).grid(
                    row=row, column=1, sticky=tk.EW)
                mos_vars[key] = var
                row += 1

        def apply():
            self._snapshot()
            new_iname = name_var.get().strip() or comp.instance_name
            old_iname = comp.instance_name
            comp.instance_name = new_iname
            self._cg_rename_instance(old_iname, new_iname)
            if dir_var is not None:
                new_dir = dir_var.get()
                comp.port_direction = new_dir
            if type_var is not None:
                comp.port_type = type_var.get()
            if purpose_var is not None:
                comp.port_purpose = purpose_var.get()
            if val_var is not None:
                comp.value = val_var.get().strip()
            if rcl_mult_var is not None:
                comp.mos_params['multiplier'] = rcl_mult_var.get().strip()
            for key, var in mos_vars.items():
                comp.mos_params[key] = var.get().strip()
            if comp.comp_type == 'Port':
                self.full_redraw()
            else:
                self.redraw_component(comp)
            self.show_properties(comp)
            dlg.destroy()

        tk.Button(dlg, text="Apply", command=apply,
                  bg='#C8E6C9', fg='#1B5E20').pack(pady=10)
        dlg.bind("<Return>", lambda e: apply())
        dlg.bind("<Escape>", lambda e: dlg.destroy())

    def edit_lib_inst_dialog(self, comp):
        """Dialog for editing a library instance (mirrors the properties pane).
        The Apply button is always visible; content scrolls if it would overflow."""
        sym = comp.lib_sym_data
        sym_props = sym.get('properties', {}) if sym else {}
        all_keys = list(sym_props.keys()) if sym_props else list(comp.lib_props.keys())

        dlg = tk.Toplevel(self.root)
        dlg.title(f"Edit {comp.cell_name or 'LibInst'} \u2013 {comp.instance_name}")
        dlg.grab_set()
        dlg.transient(self.root)
        dlg.resizable(True, True)

        # ── Apply button pinned at the very bottom, built first ──────────
        lib_prop_vars = {}

        def apply():
            self._snapshot()
            n = name_var.get().strip()
            if n:
                old = comp.instance_name
                comp.instance_name = n
                self._cg_rename_instance(old, n)
            for key, (vv, bv) in lib_prop_vars.items():
                comp.lib_props[key] = {'value': vv.get().strip(), 'visible': bv.get()}
            self.redraw_component(comp)
            self.show_properties(comp)
            dlg.destroy()

        btn_frm = tk.Frame(dlg)
        btn_frm.pack(side=tk.BOTTOM, fill=tk.X)
        tk.Frame(btn_frm, height=1, bg='#cccccc').pack(fill=tk.X)
        tk.Button(btn_frm, text="Apply", command=apply,
                  bg='#C8E6C9', fg='#1B5E20').pack(pady=6)

        # ── Scrollable content area above the button ─────────────────────
        _sc = tk.Canvas(dlg, borderwidth=0, highlightthickness=0)
        _vsb = tk.Scrollbar(dlg, orient='vertical', command=_sc.yview)
        _sc.configure(yscrollcommand=_vsb.set)
        _vsb.pack(side=tk.RIGHT, fill=tk.Y)
        _sc.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        inner = tk.Frame(_sc)
        _win_id = _sc.create_window((0, 0), window=inner, anchor='nw')

        def _on_inner_configure(event):
            _sc.configure(scrollregion=_sc.bbox('all'))
        inner.bind('<Configure>', _on_inner_configure)

        def _on_sc_configure(event):
            _sc.itemconfig(_win_id, width=event.width)
        _sc.bind('<Configure>', _on_sc_configure)

        def _on_mousewheel(event):
            _sc.yview_scroll(int(-1 * (event.delta / 120)), 'units')
        _sc.bind_all('<MouseWheel>', _on_mousewheel)
        dlg.bind('<Destroy>', lambda e: _sc.unbind_all('<MouseWheel>'))

        # ── Content ───────────────────────────────────────────────────────
        tk.Label(inner, text=comp.cell_name or 'LibInst',
                 font=('Arial', 11, 'bold')).pack(pady=(8, 2))

        info_frm = tk.Frame(inner)
        info_frm.pack(fill=tk.X, padx=12, pady=(0, 2))
        info_frm.columnconfigure(1, weight=1)
        for _r, (_lbl, _val) in enumerate([('Library:', comp.lib_name or ''),
                                            ('Cell:',    comp.cell_name or ''),
                                            ('View:',    comp.view_name or 'symbol')]):
            tk.Label(info_frm, text=_lbl, font=('Arial', 9, 'bold')).grid(
                row=_r, column=0, sticky=tk.W)
            tk.Label(info_frm, text=_val, font=('Arial', 9)).grid(
                row=_r, column=1, sticky=tk.W)

        tk.Frame(inner, height=1, bg='#cccccc').pack(fill=tk.X, padx=12, pady=4)

        frm = tk.Frame(inner)
        frm.pack(fill=tk.X, padx=12)
        frm.columnconfigure(1, weight=1)

        tk.Label(frm, text="Name:").grid(row=0, column=0, sticky=tk.W)
        name_var = tk.StringVar(value=comp.instance_name)
        name_ent = tk.Entry(frm, textvariable=name_var, width=18)
        name_ent.grid(row=0, column=1, sticky=tk.EW)
        name_ent.focus_set()

        if all_keys:
            tk.Frame(inner, height=1, bg='#cccccc').pack(fill=tk.X, padx=12, pady=(6, 2))
            tk.Label(inner, text="Properties", font=('Arial', 9, 'bold')).pack(
                anchor=tk.W, padx=12)
            pfm = tk.Frame(inner)
            pfm.pack(fill=tk.X, padx=12, pady=(0, 4))
            pfm.columnconfigure(1, weight=1)
            tk.Label(pfm, text="Property", font=('Arial', 8, 'bold')).grid(
                row=0, column=0, sticky=tk.W)
            tk.Label(pfm, text="Value", font=('Arial', 8, 'bold')).grid(
                row=0, column=1, sticky=tk.W)
            tk.Label(pfm, text="Vis", font=('Arial', 8, 'bold')).grid(
                row=0, column=2, sticky=tk.W)

            for ri, key in enumerate(all_keys, start=1):
                pdef = sym_props.get(key, {})
                pdata = comp.lib_props.get(key, {})
                cur_val = pdata.get('value', pdef.get('nom', ''))
                cur_vis = pdata.get('visible', pdef.get('visible', False))
                use_r = pdef.get('use_range', False)
                pmin = pdef.get('min', '')
                pmax = pdef.get('max', '')
                try:
                    _lo = float(pmin) if pmin != '' else None
                    _hi = float(pmax) if pmax != '' else None
                except (ValueError, TypeError):
                    _lo = _hi = None
                tk.Label(pfm, text=key + ':', font=('Courier', 9)).grid(
                    row=ri, column=0, sticky=tk.W, padx=2)
                val_var = tk.StringVar(value=cur_val)
                vis_var = tk.BooleanVar(value=bool(cur_vis))
                ent = tk.Entry(pfm, textvariable=val_var, width=14)
                ent.grid(row=ri, column=1, sticky=tk.EW, padx=2, pady=1)
                tk.Checkbutton(pfm, variable=vis_var).grid(row=ri, column=2, padx=2)
                lib_prop_vars[key] = (val_var, vis_var)
                if use_r and (_lo is not None or _hi is not None):
                    def _rng_check(event, _k=key, _lo=_lo, _hi=_hi, _v=val_var):
                        raw = _v.get().strip()
                        try:
                            fv = float(raw)
                        except ValueError:
                            return
                        clamped = fv
                        msg = None
                        if _lo is not None and fv < _lo:
                            clamped = _lo
                            msg = (f'"{_k}" value {fv} is below minimum {_lo}.'
                                   f'\nAllowed range: [{_lo}, {_hi}]')
                        elif _hi is not None and fv > _hi:
                            clamped = _hi
                            msg = (f'"{_k}" value {fv} is above maximum {_hi}.'
                                   f'\nAllowed range: [{_lo}, {_hi}]')
                        if msg:
                            import tkinter.messagebox as _mb
                            _mb.showwarning('Out of Range', msg, parent=dlg)
                            _v.set(str(clamped))
                    ent.bind('<FocusOut>', _rng_check)
                    ent.bind('<Return>',   _rng_check)

        # Size the dialog: fit content up to 80% of screen height
        dlg.update_idletasks()
        content_h = inner.winfo_reqheight()
        btn_h     = btn_frm.winfo_reqheight() + 4
        screen_h  = dlg.winfo_screenheight()
        desired_h = content_h + btn_h + 20
        final_h   = min(desired_h, int(screen_h * 0.80))
        dlg.geometry(f"360x{final_h}")

        dlg.bind("<Return>", lambda e: apply())
        dlg.bind("<Escape>", lambda e: dlg.destroy())

    def edit_wire_dialog(self, wire):
        dlg = tk.Toplevel(self.root)
        dlg.title("Edit Wire / Net Name")
        dlg.geometry("280x140")
        dlg.grab_set()
        dlg.transient(self.root)
        tk.Label(dlg, text="Wire / Net",
                 font=('Arial', 12, 'bold')).pack(pady=8)
        frm = tk.Frame(dlg)
        frm.pack(padx=20, fill=tk.X)
        tk.Label(frm, text="Net name:").grid(
            row=0, column=0, sticky=tk.W, pady=3)
        net_var = tk.StringVar(value=wire.net_name)
        entry = tk.Entry(frm, textvariable=net_var)
        entry.grid(row=0, column=1, sticky=tk.EW)
        entry.focus_set()
        frm.columnconfigure(1, weight=1)

        def apply():
            self._snapshot()
            name = net_var.get().strip()
            wire.net_name        = name
            wire.net_name_manual = bool(name)
            self.full_redraw()
            self.show_wire_properties(wire)
            dlg.destroy()

        tk.Button(dlg, text="Apply", command=apply,
                  bg='#C8E6C9', fg='#1B5E20').pack(pady=10)
        dlg.bind("<Return>", lambda e: apply())
        dlg.bind("<Escape>", lambda e: dlg.destroy())

    # ══════════════════════════════════════════════════════ Netlist engine ════

    def _build_net_map(self, include_terminal_proximity=True):
        adj = {}
        for wire in self.wires:
            p1 = self.snap(wire.x1, wire.y1)
            p2 = self.snap(wire.x2, wire.y2)
            adj.setdefault(p1, set()).add(p2)
            adj.setdefault(p2, set()).add(p1)
        for comp in self.components:
            for t in comp.terminals:
                adj.setdefault(self.snap(*t), set())

        # Connect T-junctions: when a wire endpoint lies on the interior of
        # another wire, link that endpoint to both of the other wire's endpoints.
        all_endpoints = list(adj.keys())
        for pt in all_endpoints:
            px, py = pt
            for wire in self.wires:
                if self._point_on_segment_interior(px, py, wire):
                    wp1 = self.snap(wire.x1, wire.y1)
                    wp2 = self.snap(wire.x2, wire.y2)
                    adj[pt].add(wp1);  adj[wp1].add(pt)
                    adj[pt].add(wp2);  adj[wp2].add(pt)

        if include_terminal_proximity:
            g = self.GRID_SIZE
            all_pts = list(adj.keys())
            for comp in self.components:
                for t in comp.terminals:
                    tpt = self.snap(*t)
                    for wpt in all_pts:
                        if wpt != tpt and math.hypot(
                                tpt[0]-wpt[0], tpt[1]-wpt[1]) <= g:
                            adj[tpt].add(wpt)
                            adj[wpt].add(tpt)

        explicit = {}
        for wire in self.wires:
            if wire.net_name:
                for pt in [self.snap(wire.x1, wire.y1),
                            self.snap(wire.x2, wire.y2)]:
                    explicit.setdefault(pt, set()).add(wire.net_name)

        for comp in self.components:
            if comp.comp_type == 'Port' and comp.instance_name:
                pt = self.snap(*comp.terminals[0])
                explicit.setdefault(pt, set()).add(comp.instance_name)

        visited  = {}
        auto_idx = [0]

        def flood(start):
            queue, cluster = [start], []
            while queue:
                pt = queue.pop()
                if pt in visited:
                    continue
                visited[pt] = True
                cluster.append(pt)
                for nb in adj.get(pt, []):
                    if nb not in visited:
                        queue.append(nb)
            names = set()
            for p in cluster:
                names |= explicit.get(p, set())
            if names:
                port_names = {
                    c.instance_name for c in self.components
                    if c.comp_type == 'Port'
                }
                port_hits = names & port_names
                name = sorted(port_hits)[0] if port_hits else sorted(names)[0]
            else:
                auto_idx[0] += 1
                name = f"net{auto_idx[0]}"
            return cluster, name

        net_map = {}
        for pt in adj:
            if pt not in visited:
                cluster, name = flood(pt)
                for p in cluster:
                    net_map[p] = name
        return net_map

    def _terminal_net(self, terminal, net_map):
        pt = self.snap(*terminal)
        if pt in net_map:
            return net_map[pt]
        return 'UNCONNECTED'

    def _mos_param_str(self, comp):
        return self._mos_param_str_opts(comp,
                                        include_model=True,
                                        include_params=True)

    def _mos_param_str_opts(self, comp, include_model=True, include_params=True):
        parts = []
        p = comp.mos_params
        if include_model and p.get('model'):
            parts.append(p['model'])
        if include_params:
            for key, spice_key in [('width',      'W'),
                                   ('length',     'L'),
                                   ('multiplier', 'm'),
                                   ('nf',         'nf')]:
                if p.get(key):
                    parts.append(f"{spice_key}={p[key]}")
        return ' '.join(parts)

    def _libinst_node_list(self, comp, net_map):
        """Return LibInst node names in symbol.json port order."""
        sym = comp.lib_sym_data
        if sym is None and comp.lib_name and comp.cell_name:
            sym = self._load_symbol_data(comp.lib_name,
                                         comp.cell_name,
                                         'symbol')
            if sym is not None:
                comp.lib_sym_data = sym

        ports = (sym or {}).get('ports', [])
        if ports:
            nodes = []
            for p in ports:
                if bool(p.get('global_net', False)):
                    gname = str(p.get('name', '')).strip()
                    if gname:
                        nodes.append(gname)
                        continue
                wx, wy = comp.transform_point(p.get('x', 0), p.get('y', 0))
                nodes.append(self._terminal_net(self.snap(wx, wy), net_map))
            return nodes

        # Fallback for legacy/invalid symbols with no explicit ports list
        return [self._terminal_net(t, net_map) for t in comp.terminals]

    def _libinst_param_tail(self, comp):
        """Return 'k=v ...' string with only non-empty LibInst properties."""
        parts = []
        model_keys = {'model', 'model_name', 'subckt', 'master', 'device'}
        for key, pdata in (comp.lib_props or {}).items():
            if not isinstance(pdata, dict):
                continue
            if str(key).strip().lower() in model_keys:
                continue
            val = str(pdata.get('value', '')).strip()
            if val != '':
                parts.append(f"{key}={val}")
        return ' '.join(parts)

    def _libinst_model_name(self, comp):
        """Resolve LibInst model name without falling back to cell name."""
        for key in ('model', 'model_name', 'subckt', 'master', 'device'):
            pdata = (comp.lib_props or {}).get(key)
            if isinstance(pdata, dict):
                val = str(pdata.get('value', '')).strip()
                if val:
                    return val
        return ''

    def _sanitize_netlist_identifier(self, text, fallback='N'):
        s = re.sub(r'[^A-Za-z0-9_]+', '_', str(text or '').strip())
        if not s:
            s = fallback
        if not re.match(r'^[A-Za-z_]', s):
            s = f"{fallback}_{s}"
        return s

    def _load_schematic_view_dict(self, lib_name, cell_name, view_name='schematic'):
        """Load a schematic view JSON dict for a library cell, or None."""
        try:
            libs = load_libs()
            lib_path = libs.get(lib_name, '')
            if not lib_path:
                return None
            cell_dir = _os.path.join(lib_path, cell_name)
            vdir = _os.path.join(cell_dir, view_name)

            pfile = 'schematic.json'
            cells_json = _os.path.join(cell_dir, 'cells.json')
            if _os.path.isfile(cells_json):
                with open(cells_json) as f:
                    cdata = json.load(f)
                v = (cdata.get('views', {}) or {}).get(view_name, {})
                pfile = v.get('pfile', pfile) or pfile

            fpath = _os.path.join(vdir, pfile)
            if not _os.path.isfile(fpath):
                return None
            with open(fpath) as f:
                data = json.load(f)
            return data if isinstance(data, dict) else None
        except Exception:
            return None

    def _populate_component_terminals_for_netlist(self, comp):
        ct = comp.comp_type
        terminal_map = {
            'Resistor':  [(0, -40), (0, 40)],
            'Capacitor': [(0, -40), (0, 40)],
            'Inductor':  [(0, -40), (0, 40)],
            'VSource':   [(0, -40), (0, 40)],
            'ISource':   [(0, -40), (0, 40)],
            'Diode':     [(0, -40), (0, 40)],
            'NMOS':      [(0, -40), (0, 40), (-40, 0), (0, 10)],
            'PMOS':      [(0, -40), (0, 40), (-40, 0), (0, 10)],
            'Port':      [(0, 0)],
        }
        if ct in terminal_map:
            comp.terminals = [
                self.snap(*comp.transform_point(lx, ly))
                for lx, ly in terminal_map[ct]
            ]
            return

        if ct == 'LibInst':
            sym = comp.lib_sym_data
            if sym is None and comp.lib_name and comp.cell_name:
                sym = self._load_symbol_data(comp.lib_name,
                                             comp.cell_name,
                                             comp.view_name or 'symbol')
                if sym is not None:
                    comp.lib_sym_data = sym
            ports = (sym or {}).get('ports', [])
            if ports:
                comp.terminals = [
                    self.snap(*comp.transform_point(p.get('x', 0), p.get('y', 0)))
                    for p in ports
                ]
            else:
                comp.terminals = []
            return

        comp.terminals = []

    def _build_snapshot_from_dict(self, data):
        """Return (components, wires) parsed from a schematic JSON dict."""
        components = []
        wires = []

        for cd in data.get('components', []):
            c = Component(cd.get('comp_type', ''),
                          cd.get('x', 0),
                          cd.get('y', 0),
                          cd.get('instance_name', ''))
            c.rotation       = cd.get('rotation', 0)
            c.flip_v         = cd.get('flip_v', False)
            c.flip_h         = cd.get('flip_h', False)
            c.value          = cd.get('value', '')
            c.mos_params     = cd.get('mos_params', {
                'model': '', 'width': '', 'length': '', 'multiplier': '', 'nf': ''
            })
            c.port_direction = cd.get('port_direction', 'input')
            c.port_type      = cd.get('port_type', 'analog')
            c.port_purpose   = cd.get('port_purpose', 'voltage')
            c.param_display  = cd.get('param_display', {})
            c.lib_name       = cd.get('lib_name', None)
            c.cell_name      = cd.get('cell_name', None)
            c.view_name      = cd.get('view_name', None)
            c.lib_props      = cd.get('lib_props', {})
            if c.comp_type == 'LibInst' and c.lib_name and c.cell_name:
                c.lib_sym_data = self._load_symbol_data(
                    c.lib_name, c.cell_name, c.view_name or 'symbol')
            else:
                c.lib_sym_data = None
            self._populate_component_terminals_for_netlist(c)
            components.append(c)

        for wd in data.get('wires', []):
            w = Wire(wd.get('x1', 0), wd.get('y1', 0), wd.get('x2', 0), wd.get('y2', 0))
            w.net_name = wd.get('net_name', '')
            w.net_name_manual = wd.get('net_name_manual', bool(w.net_name))
            wires.append(w)

        return components, wires

    def _build_net_map_for_snapshot(self, components, wires,
                                    include_terminal_proximity=False):
        adj = {}
        for wire in wires:
            p1 = self.snap(wire.x1, wire.y1)
            p2 = self.snap(wire.x2, wire.y2)
            adj.setdefault(p1, set()).add(p2)
            adj.setdefault(p2, set()).add(p1)
        for comp in components:
            for t in comp.terminals:
                adj.setdefault(self.snap(*t), set())

        all_endpoints = list(adj.keys())
        for pt in all_endpoints:
            px, py = pt
            for wire in wires:
                if self._point_on_segment_interior(px, py, wire):
                    wp1 = self.snap(wire.x1, wire.y1)
                    wp2 = self.snap(wire.x2, wire.y2)
                    adj[pt].add(wp1);  adj[wp1].add(pt)
                    adj[pt].add(wp2);  adj[wp2].add(pt)

        if include_terminal_proximity:
            g = self.GRID_SIZE
            all_pts = list(adj.keys())
            for comp in components:
                for t in comp.terminals:
                    tpt = self.snap(*t)
                    for wpt in all_pts:
                        if wpt != tpt and math.hypot(
                                tpt[0]-wpt[0], tpt[1]-wpt[1]) <= g:
                            adj[tpt].add(wpt)
                            adj[wpt].add(tpt)

        explicit = {}
        for wire in wires:
            if wire.net_name:
                for pt in [self.snap(wire.x1, wire.y1),
                           self.snap(wire.x2, wire.y2)]:
                    explicit.setdefault(pt, set()).add(wire.net_name)

        for comp in components:
            if comp.comp_type == 'Port' and comp.instance_name and comp.terminals:
                pt = self.snap(*comp.terminals[0])
                explicit.setdefault(pt, set()).add(comp.instance_name)

        port_names = {
            c.instance_name for c in components
            if c.comp_type == 'Port' and c.instance_name
        }
        visited = {}
        auto_idx = [0]

        def flood(start):
            queue, cluster = [start], []
            while queue:
                pt = queue.pop()
                if pt in visited:
                    continue
                visited[pt] = True
                cluster.append(pt)
                for nb in adj.get(pt, []):
                    if nb not in visited:
                        queue.append(nb)

            names = set()
            for p in cluster:
                names |= explicit.get(p, set())
            if names:
                port_hits = names & port_names
                name = sorted(port_hits)[0] if port_hits else sorted(names)[0]
            else:
                auto_idx[0] += 1
                name = f"net{auto_idx[0]}"
            return cluster, name

        net_map = {}
        for pt in adj:
            if pt not in visited:
                cluster, name = flood(pt)
                for p in cluster:
                    net_map[p] = name
        return net_map

    def _libinst_named_net_map(self, comp, net_map):
        """Return {port_name: connected_net} for a LibInst using symbol ports."""
        named = {}
        sym = comp.lib_sym_data
        if sym is None and comp.lib_name and comp.cell_name:
            sym = self._load_symbol_data(comp.lib_name,
                                         comp.cell_name,
                                         comp.view_name or 'symbol')
            if sym is not None:
                comp.lib_sym_data = sym
        ports = (sym or {}).get('ports', [])
        if ports:
            for p in ports:
                pname = str(p.get('name', '')).strip()
                if not pname:
                    continue
                if bool(p.get('global_net', False)):
                    named[pname] = pname
                    continue
                wx, wy = comp.transform_point(p.get('x', 0), p.get('y', 0))
                named[pname] = self._terminal_net(self.snap(wx, wy), net_map)
            return named

        for idx, t in enumerate(comp.terminals, start=1):
            named[f'P{idx}'] = self._terminal_net(t, net_map)
        return named

    def generate_netlist(self):
        if not self.components:
            messagebox.showinfo("Netlist", "No components in schematic.")
            return
        if not self._drc_and_ask():
            return

        # Netlist formatting option (default OFF): wrap node lists in parentheses.
        if not hasattr(self, '_netlist_parenthesized_nodes'):
            self._netlist_parenthesized_nodes = False
        if not hasattr(self, '_netlist_include_models'):
            self._netlist_include_models = True
        if not hasattr(self, '_netlist_include_parameters'):
            self._netlist_include_parameters = True
        if not hasattr(self, '_netlist_ports_mode'):
            self._netlist_ports_mode = 'subckt'
        if not hasattr(self, '_netlist_hierarchy_mode'):
            self._netlist_hierarchy_mode = 'hierarchical'
        if not hasattr(self, '_netlist_flat_hier_names'):
            self._netlist_flat_hier_names = True

        def _fmt_nodes(nodes, use_paren):
            ns = ' '.join(nodes)
            return f"({ns})" if use_paren else ns

        def _resolve_net_name(name, port_bindings):
            return port_bindings.get(name, name)

        def _instance_name_with_collision(base_name, used_names):
            name = (base_name or '').strip() or 'X'
            if name not in used_names:
                used_names.add(name)
                return name
            m = re.match(r'^(.*?)(\d+)$', name)
            if m:
                stem = m.group(1)
                idx = int(m.group(2))
            else:
                stem = name
                idx = 1
            while True:
                cand = f"{stem}{idx}"
                if cand not in used_names:
                    used_names.add(cand)
                    return cand
                idx += 1

        schematic_cache = {}
        formal_ports_cache = {}

        def _master_key(lib_name, cell_name):
            return (str(lib_name or '').strip(), str(cell_name or '').strip())

        def _child_snapshot(lib_name, cell_name):
            key = _master_key(lib_name, cell_name)
            if key in schematic_cache:
                return schematic_cache[key]
            data = self._load_schematic_view_dict(lib_name, cell_name, 'schematic')
            if not data:
                schematic_cache[key] = None
                return None
            comps, wires = self._build_snapshot_from_dict(data)
            snap = {'components': comps, 'wires': wires}
            schematic_cache[key] = snap
            return snap

        def _formal_ports_for_master(lib_name, cell_name, sym_view='symbol'):
            key = (_master_key(lib_name, cell_name), sym_view or 'symbol')
            if key in formal_ports_cache:
                return list(formal_ports_cache[key])

            ports = []
            seen = set()

            sym = self._load_symbol_data(lib_name, cell_name, sym_view or 'symbol')
            if sym is None and (sym_view or 'symbol') != 'symbol':
                sym = self._load_symbol_data(lib_name, cell_name, 'symbol')
            for p in (sym or {}).get('ports', []):
                if bool(p.get('global_net', False)):
                    continue
                pname = str(p.get('name', '')).strip()
                if pname and pname not in seen:
                    ports.append(pname)
                    seen.add(pname)

            if not ports:
                snap = _child_snapshot(lib_name, cell_name)
                if snap:
                    for c in snap['components']:
                        if c.comp_type == 'Port' and c.instance_name and c.instance_name not in seen:
                            ports.append(c.instance_name)
                            seen.add(c.instance_name)

            formal_ports_cache[key] = list(ports)
            return ports

        def _subckt_name(lib_name, cell_name):
            l = self._sanitize_netlist_identifier(lib_name, 'lib')
            c = self._sanitize_netlist_identifier(cell_name, 'cell')
            return f"{l}__{c}"

        def _leaf_line(comp, net_map, use_paren, include_models,
                       include_parameters, port_bindings=None,
                       inst_name_override=None):
            port_bindings = port_bindings or {}
            ct = comp.comp_type
            name = inst_name_override or comp.instance_name

            if ct in ('Resistor', 'Capacitor', 'Inductor', 'VSource', 'ISource', 'Diode'):
                nets = [self._terminal_net(t, net_map) for t in comp.terminals]
                nets = [_resolve_net_name(n, port_bindings) for n in nets]
                val = comp.value.strip()
                node_part = _fmt_nodes(nets[:2], use_paren)
                line = f"{name} {node_part}"
                if val and (include_models or ct != 'Diode'):
                    line += f" {val}"
                if include_parameters and ct in ('Resistor', 'Capacitor', 'Inductor'):
                    m = comp.mos_params.get('multiplier', '').strip()
                    if m:
                        line += f" m={m}"
                return line

            if ct in ('NMOS', 'PMOS'):
                nets = [self._terminal_net(t, net_map) for t in comp.terminals]
                nets = [_resolve_net_name(n, port_bindings) for n in nets]
                if len(nets) < 4:
                    return ''
                drain, source, gate, body = nets[0], nets[1], nets[2], nets[3]
                node_part = _fmt_nodes([drain, gate, source, body], use_paren)
                line = f"{name} {node_part}"
                tail = self._mos_param_str_opts(comp,
                                                include_model=include_models,
                                                include_params=include_parameters)
                if tail:
                    line += f" {tail}"
                return line

            if ct == 'LibInst':
                nodes = [
                    _resolve_net_name(n, port_bindings)
                    for n in self._libinst_node_list(comp, net_map)
                ]
                if not nodes:
                    return ''
                model = self._libinst_model_name(comp)
                node_part = _fmt_nodes(nodes, use_paren)
                line = f"{name} {node_part}"
                if include_models and model:
                    line += f" {model}"
                tail = self._libinst_param_tail(comp) if include_parameters else ''
                if tail:
                    line += f" {tail}"
                return line

            return ''

        def _build_netlist_text(use_paren=False,
                                include_models=True,
                                include_parameters=True,
                                ports_mode='subckt',
                                hierarchy_mode='hierarchical',
                                flat_hier_names=True):
            import os
            lines = ["* Netlist generated by Circuit Schematic Editor",
                     "* " + "=" * 52, ""]

            ports = [c for c in self.components if c.comp_type == 'Port']
            use_subckt = bool(ports) and (ports_mode == 'subckt')
            top_subckt_name = (self._cell_name or
                               (self._current_file and os.path.basename(
                                   os.path.dirname(os.path.dirname(self._current_file)))) or
                               'subckt')

            def _emit_scope_lines(components, wires,
                                  hierarchy_mode_now='hierarchical',
                                  port_bindings=None,
                                  flatten_prefix='',
                                  used_names=None,
                                  stack=None):
                port_bindings = port_bindings or {}
                used_names = used_names if used_names is not None else set()
                stack = stack or []
                net_map = self._build_net_map_for_snapshot(
                    components, wires, include_terminal_proximity=False)
                out = []

                for comp in components:
                    if comp.comp_type == 'Port':
                        continue
                    if comp.comp_type != 'LibInst' and not comp.terminals:
                        continue

                    if comp.comp_type == 'LibInst' and comp.lib_name and comp.cell_name:
                        child_snap = _child_snapshot(comp.lib_name, comp.cell_name)
                        child_key = _master_key(comp.lib_name, comp.cell_name)

                        if hierarchy_mode_now == 'hierarchical' and child_snap is not None:
                            if child_key in stack:
                                fallback = _leaf_line(comp, net_map, use_paren,
                                                      include_models,
                                                      include_parameters,
                                                      port_bindings=port_bindings)
                                if fallback:
                                    out.append(fallback + "  * recursive hierarchy fallback")
                                continue

                            child_formals = _formal_ports_for_master(
                                comp.lib_name, comp.cell_name, comp.view_name or 'symbol')
                            named_map = self._libinst_named_net_map(comp, net_map)
                            nodes = [
                                _resolve_net_name(named_map.get(pn, 'UNCONNECTED'), port_bindings)
                                for pn in child_formals
                            ]
                            node_part = _fmt_nodes(nodes, use_paren)
                            out.append(
                                f"{comp.instance_name} {node_part} {_subckt_name(comp.lib_name, comp.cell_name)}".rstrip()
                            )
                            continue

                        if hierarchy_mode_now == 'flatten' and child_snap is not None:
                            if child_key in stack:
                                continue
                            child_formals = _formal_ports_for_master(
                                comp.lib_name, comp.cell_name, comp.view_name or 'symbol')
                            named_map = self._libinst_named_net_map(comp, net_map)
                            child_bindings = {
                                pn: _resolve_net_name(named_map.get(pn, 'UNCONNECTED'), port_bindings)
                                for pn in child_formals
                            }
                            child_prefix = (f"{flatten_prefix}_{comp.instance_name}"
                                            if flatten_prefix else comp.instance_name)
                            out.extend(_emit_scope_lines(
                                child_snap['components'],
                                child_snap['wires'],
                                hierarchy_mode_now='flatten',
                                port_bindings=child_bindings,
                                flatten_prefix=child_prefix,
                                used_names=used_names,
                                stack=stack + [child_key]))
                            continue

                    flat_name = None
                    if hierarchy_mode_now == 'flatten':
                        if flat_hier_names:
                            cand = (f"{flatten_prefix}_{comp.instance_name}"
                                    if flatten_prefix else comp.instance_name)
                            flat_name = _instance_name_with_collision(cand, used_names)
                        else:
                            flat_name = _instance_name_with_collision(comp.instance_name, used_names)

                    line = _leaf_line(comp,
                                      net_map,
                                      use_paren,
                                      include_models,
                                      include_parameters,
                                      port_bindings=port_bindings,
                                      inst_name_override=flat_name)
                    if line:
                        out.append(line)

                return out

            if hierarchy_mode == 'hierarchical':
                emitted = set()
                subckt_blocks = []

                def _emit_subckt_for_master(lib_name, cell_name, stack=None):
                    stack = stack or []
                    key = _master_key(lib_name, cell_name)
                    if key in emitted or key in stack:
                        return
                    child_snap = _child_snapshot(lib_name, cell_name)
                    if child_snap is None:
                        return

                    stack2 = stack + [key]
                    for c in child_snap['components']:
                        if c.comp_type == 'LibInst' and c.lib_name and c.cell_name:
                            _emit_subckt_for_master(c.lib_name, c.cell_name, stack=stack2)

                    formals = _formal_ports_for_master(lib_name, cell_name, 'symbol')
                    body = _emit_scope_lines(child_snap['components'],
                                             child_snap['wires'],
                                             hierarchy_mode_now='hierarchical',
                                             port_bindings={p: p for p in formals},
                                             stack=stack2)

                    head = f".SUBCKT {_subckt_name(lib_name, cell_name)} {' '.join(formals)}".rstrip()
                    block = [head] + body + [f".ENDS {_subckt_name(lib_name, cell_name)}", ""]
                    subckt_blocks.extend(block)
                    emitted.add(key)

                for comp in self.components:
                    if comp.comp_type == 'LibInst' and comp.lib_name and comp.cell_name:
                        _emit_subckt_for_master(comp.lib_name, comp.cell_name, stack=[])

                if subckt_blocks:
                    lines.extend(subckt_blocks)

                top_body = _emit_scope_lines(self.components,
                                             self.wires,
                                             hierarchy_mode_now='hierarchical',
                                             port_bindings={},
                                             stack=[])
            elif hierarchy_mode == 'flatten':
                top_body = _emit_scope_lines(self.components,
                                             self.wires,
                                             hierarchy_mode_now='flatten',
                                             port_bindings={},
                                             flatten_prefix='',
                                             used_names=set(),
                                             stack=[])
            else:
                top_body = _emit_scope_lines(self.components,
                                             self.wires,
                                             hierarchy_mode_now='single',
                                             port_bindings={},
                                             stack=[])

            if use_subckt:
                port_nodes = [p.instance_name for p in ports if p.instance_name]
                lines.append(f".SUBCKT {top_subckt_name} {' '.join(port_nodes)}".rstrip())
                lines.append("")
            elif ports:
                lines.append("* Ports:")
                for p in ports:
                    lines.append(f"*   {p.instance_name}  ({p.port_direction})")
                lines.append("")

            lines.extend(top_body)

            if use_subckt:
                lines += ["", f".ENDS {top_subckt_name}"]
            else:
                lines += ["", ".END"]
            return "\n".join(lines)

        netlist_text = _build_netlist_text(
            self._netlist_parenthesized_nodes,
            self._netlist_include_models,
            self._netlist_include_parameters,
            self._netlist_ports_mode,
            self._netlist_hierarchy_mode,
            self._netlist_flat_hier_names)

        dlg = tk.Toplevel(self.root)
        dlg.title("Generated Netlist")
        dlg.geometry("640x540")
        tk.Label(dlg, text="SPICE Netlist",
                 font=('Arial', 12, 'bold')).pack(pady=5)
        _paren_var = tk.BooleanVar(value=self._netlist_parenthesized_nodes)
        tk.Checkbutton(
            dlg,
            text='Wrap node lists in parentheses',
            variable=_paren_var
        ).pack(anchor=tk.W, padx=12, pady=(0, 4))
        _models_var = tk.BooleanVar(value=self._netlist_include_models)
        tk.Checkbutton(
            dlg,
            text='Include device models',
            variable=_models_var
        ).pack(anchor=tk.W, padx=12, pady=(0, 4))
        _params_var = tk.BooleanVar(value=self._netlist_include_parameters)
        tk.Checkbutton(
            dlg,
            text='Include parameters',
            variable=_params_var
        ).pack(anchor=tk.W, padx=12, pady=(0, 4))

        _hier_mode_var = tk.StringVar(value=self._netlist_hierarchy_mode)
        hier_frm = tk.Frame(dlg)
        hier_frm.pack(fill=tk.X, padx=12, pady=(0, 4))
        tk.Label(hier_frm, text='Hierarchy mode:').pack(side=tk.LEFT)
        tk.Radiobutton(
            hier_frm,
            text='Single-level',
            variable=_hier_mode_var,
            value='single'
        ).pack(side=tk.LEFT, padx=(8, 4))
        tk.Radiobutton(
            hier_frm,
            text='Hierarchical',
            variable=_hier_mode_var,
            value='hierarchical'
        ).pack(side=tk.LEFT, padx=4)
        tk.Radiobutton(
            hier_frm,
            text='Flattened',
            variable=_hier_mode_var,
            value='flatten'
        ).pack(side=tk.LEFT, padx=4)

        _flat_hier_names_var = tk.BooleanVar(value=self._netlist_flat_hier_names)
        _flat_names_cb = tk.Checkbutton(
            dlg,
            text='Flattened mode: use hierarchical instance names',
            variable=_flat_hier_names_var
        )
        _flat_names_cb.pack(anchor=tk.W, padx=28, pady=(0, 4))

        _ports = [c for c in self.components if c.comp_type == 'Port']
        _ports_mode_var = tk.StringVar(value=self._netlist_ports_mode)
        ports_mode_frm = tk.Frame(dlg)
        ports_mode_frm.pack(fill=tk.X, padx=12, pady=(0, 4))
        tk.Label(ports_mode_frm, text='If ports exist:').pack(side=tk.LEFT)
        tk.Radiobutton(
            ports_mode_frm,
            text='Generate as subcircuit',
            variable=_ports_mode_var,
            value='subckt',
            state=(tk.NORMAL if _ports else tk.DISABLED)
        ).pack(side=tk.LEFT, padx=(8, 4))
        tk.Radiobutton(
            ports_mode_frm,
            text='Ignore ports (top-level)',
            variable=_ports_mode_var,
            value='top',
            state=(tk.NORMAL if _ports else tk.DISABLED)
        ).pack(side=tk.LEFT, padx=4)
        txt = scrolledtext.ScrolledText(dlg, font=('Courier', 10),
                                         wrap=tk.NONE)
        txt.pack(fill=tk.BOTH, expand=True, padx=10, pady=5)

        def _refresh_netlist_text():
            nonlocal netlist_text
            netlist_text = _build_netlist_text(
                _paren_var.get(),
                _models_var.get(),
                _params_var.get(),
                _ports_mode_var.get(),
                _hier_mode_var.get(),
                _flat_hier_names_var.get())
            txt.delete('1.0', tk.END)
            txt.insert(tk.END, netlist_text)

        def _on_toggle_paren(*_):
            self._netlist_parenthesized_nodes = bool(_paren_var.get())
            self._netlist_include_models = bool(_models_var.get())
            self._netlist_include_parameters = bool(_params_var.get())
            self._netlist_ports_mode = _ports_mode_var.get()
            self._netlist_hierarchy_mode = _hier_mode_var.get()
            self._netlist_flat_hier_names = bool(_flat_hier_names_var.get())

            if _hier_mode_var.get() == 'flatten':
                _flat_names_cb.config(state=tk.NORMAL)
            else:
                _flat_names_cb.config(state=tk.DISABLED)

            _refresh_netlist_text()

        _paren_var.trace_add('write', _on_toggle_paren)
        _models_var.trace_add('write', _on_toggle_paren)
        _params_var.trace_add('write', _on_toggle_paren)
        _ports_mode_var.trace_add('write', _on_toggle_paren)
        _hier_mode_var.trace_add('write', _on_toggle_paren)
        _flat_hier_names_var.trace_add('write', _on_toggle_paren)
        _refresh_netlist_text()

        def _netlist_json_payload():
            import datetime as _dt
            ports = [c for c in self.components if c.comp_type == 'Port']
            return {
                'format': 'spice',
                'netlist': netlist_text,
                'properties': {
                    'generated_at': _dt.datetime.now().isoformat(timespec='seconds'),
                    'generated_by': 'Circuit Schematic Editor',
                    'source': {
                        'library': self._lib_name,
                        'cell': self._cell_name,
                        'view': self._view_name or 'schematic',
                        'file': self._current_file,
                    },
                    'options': {
                        'parenthesized_nodes': bool(_paren_var.get()),
                        'include_device_models': bool(_models_var.get()),
                        'include_parameters': bool(_params_var.get()),
                        'ports_mode': _ports_mode_var.get(),
                        'hierarchy_mode': _hier_mode_var.get(),
                        'flatten_hierarchical_instance_names': bool(_flat_hier_names_var.get()),
                    },
                    'ports': [
                        {
                            'name': p.instance_name,
                            'direction': p.port_direction,
                            'type': getattr(p, 'port_type', 'analog'),
                            'purpose': getattr(p, 'port_purpose', 'voltage'),
                        }
                        for p in ports if p.instance_name
                    ],
                }
            }

        def create_view_cb():
            if not self._current_file:
                messagebox.showwarning(
                    'Save Required',
                    'Save this schematic first to create a netlist cell view.',
                    parent=dlg)
                return
            import os
            cell_dir = os.path.dirname(os.path.dirname(os.path.abspath(self._current_file)))
            view_name = 'netlist'
            view_type = 'netlist'
            app = 'netedit'
            pfile = 'netlist.json'
            view_dir = os.path.join(cell_dir, view_name)
            os.makedirs(view_dir, exist_ok=True)
            payload = _netlist_json_payload()
            out_file = os.path.join(view_dir, pfile)
            try:
                with open(out_file, 'w') as f:
                    json.dump(payload, f, indent=2)
                self._register_view_in_cells_json(
                    cell_dir, view_name, view_type, app, pfile)
                messagebox.showinfo(
                    'Netlist View Created',
                    f"Netlist view written to:\n{out_file}",
                    parent=dlg)
                dlg.destroy()
            except Exception as exc:
                messagebox.showerror('Create Netlist View Error', str(exc), parent=dlg)

        def copy_cb():
            self.root.clipboard_clear()
            self.root.clipboard_append(netlist_text)
            messagebox.showinfo("Copied", "Netlist copied to clipboard!",
                                parent=dlg)

        def save_cb():
            import os
            default = ''
            if self._current_file:
                default = os.path.splitext(self._current_file)[0] + '.sp'
            p = filedialog.asksaveasfilename(
                parent=dlg,
                initialfile=os.path.basename(default) if default else '',
                initialdir=os.path.dirname(default) if default else '',
                defaultextension='.sp',
                filetypes=[
                    ('SPICE netlist', '*.sp'),
                    ('SPICE netlist', '*.cir'),
                    ('Text file',     '*.txt'),
                    ('All files',     '*.*'),
                ],
                title='Save Netlist',
            )
            if not p:
                return
            try:
                with open(p, 'w') as f:
                    f.write(netlist_text)
                messagebox.showinfo("Saved", f"Netlist saved to:\n{p}",
                                    parent=dlg)
            except Exception as exc:
                messagebox.showerror("Save Error", str(exc), parent=dlg)

        bf = tk.Frame(dlg)
        bf.pack(pady=6)
        tk.Button(bf, text="Copy to Clipboard",
                  command=copy_cb).pack(side=tk.LEFT, padx=6)
        tk.Button(bf, text="Save to File…",
                  bg='#BBDEFB', fg='#0D47A1',
                  command=save_cb).pack(side=tk.LEFT, padx=6)
        tk.Button(bf, text='Create Netlist View',
              bg='#E8F5E9', fg='#1B5E20',
              command=create_view_cb).pack(side=tk.LEFT, padx=6)
        tk.Button(bf, text="Close",
                  command=dlg.destroy).pack(side=tk.LEFT, padx=6)
        dlg.bind('<Escape>', lambda e: dlg.destroy())

    # ═══════════════════════════════════════════════════════ Save / Load ════

    def _schematic_to_dict(self):
        return {
            'components': [
                {
                    'comp_type':      c.comp_type,
                    'x':              c.x,
                    'y':              c.y,
                    'instance_name':  c.instance_name,
                    'rotation':       c.rotation,
                    'flip_v':         c.flip_v,
                    'flip_h':         c.flip_h,
                    'value':          c.value,
                    'mos_params':     c.mos_params,
                    'port_direction': c.port_direction,
                    'param_display':  c.param_display,
                    # Library instance fields (None for built-in)
                    'lib_name':       c.lib_name,
                    'cell_name':      c.cell_name,
                    'view_name':      c.view_name,
                    'lib_props':      c.lib_props,
                    'color':          c.color,
                }
                for c in self.components
            ],
            'wires': [
                {
                    'x1': w.x1, 'y1': w.y1,
                    'x2': w.x2, 'y2': w.y2,
                    'net_name':        w.net_name,
                    'net_name_manual': w.net_name_manual,
                    'label_dx':        w.label_dx,
                    'label_dy':        w.label_dy,
                    'color':           w.color,
                }
                for w in self.wires
            ],
            'junctions': [
                {'x': j.x, 'y': j.y, 'color': j.color}
                for j in self.junctions
            ],
            'text_notes': [
                {'x': n.x, 'y': n.y,
                 'text': n.text,
                 'font_size': n.font_size,
                 'font_bold': n.font_bold,
                 'color': n.color}
                for n in self.text_notes
            ],
            'annotations': [
                {
                    'kind': a.kind,
                    'x1': a.x1, 'y1': a.y1,
                    'x2': a.x2, 'y2': a.y2,
                    'dashed': a.dashed,
                    'color': a.color,
                }
                for a in self.annotations
            ],
            'constraint_groups': dict(self.constraint_groups),
        }

    def _schematic_from_dict(self, data):
        self.components.clear()
        self.wires.clear()
        self.junctions.clear()
        self.text_notes.clear()
        self.annotations.clear()

        for cd in data.get('components', []):
            c = Component(cd['comp_type'], cd['x'], cd['y'], cd['instance_name'])
            c.rotation       = cd.get('rotation', 0)
            c.flip_v         = cd.get('flip_v', False)
            c.flip_h         = cd.get('flip_h', False)
            c.value          = cd.get('value', '')
            c.mos_params     = cd.get('mos_params', {
                'model': '', 'width': '', 'length': '',
                'multiplier': '', 'nf': ''
            })
            c.port_direction = cd.get('port_direction', 'input')
            c.param_display  = cd.get('param_display', {})
            # Library instance fields
            c.lib_name   = cd.get('lib_name', None)
            c.cell_name  = cd.get('cell_name', None)
            c.view_name  = cd.get('view_name', None)
            c.lib_props  = cd.get('lib_props', {})
            c.color      = cd.get('color', None)
            # Re-load symbol data for LibInst components
            if cd['comp_type'] == 'LibInst' and c.lib_name and c.cell_name:
                c.lib_sym_data = self._load_symbol_data(
                    c.lib_name, c.cell_name, c.view_name or 'symbol')
            else:
                c.lib_sym_data = None
            self.components.append(c)

        for wd in data.get('wires', []):
            w = Wire(wd['x1'], wd['y1'], wd['x2'], wd['y2'])
            w.net_name = wd.get('net_name', '')
            # Backward compat: old files have no net_name_manual; treat any
            # saved name as manual so nothing is lost on first load.
            w.net_name_manual = wd.get('net_name_manual',
                                       bool(w.net_name))
            w.label_dx = wd.get('label_dx', None)
            w.label_dy = wd.get('label_dy', None)
            w.color = wd.get('color', None)
            self.wires.append(w)

        for jd in data.get('junctions', []):
            j = Junction(jd['x'], jd['y'])
            j.color = jd.get('color', None)
            self.junctions.append(j)

        for nd in data.get('text_notes', []):
            n = TextNote(nd['x'], nd['y'], nd['text'],
                         nd.get('font_size', 10),
                         nd.get('font_bold', False))
            n.color = nd.get('color', None)
            self.text_notes.append(n)

        for ad in data.get('annotations', []):
            a = Annotation(ad.get('kind', 'rect'),
                           ad.get('x1', 0), ad.get('y1', 0),
                           ad.get('x2', 0), ad.get('y2', 0),
                           ad.get('dashed', True))
            a.color = ad.get('color', None)
            self.annotations.append(a)

        self.constraint_groups = data.get('constraint_groups', {})
        # Migrate legacy formats
        for k, v in list(self.constraint_groups.items()):
            if isinstance(v, list):
                self.constraint_groups[k] = {'instances': v, 'constraints': {}}
            else:
                if 'devices' in v and 'instances' not in v:
                    v['instances'] = v.pop('devices')
                if 'instances' not in v:
                    v['instances'] = []
                # Migrate old single constraint_type string → constraints dict
                if 'constraint_type' in v:
                    old_ct = v.pop('constraint_type')
                    if 'constraints' not in v:
                        v['constraints'] = {}
                if 'constraints' not in v:
                    v['constraints'] = {}
                if 'group_type' not in v:
                    v['group_type'] = 'Devices'
        self._cg_refresh()

    def _write_file(self, path):
        with open(path, 'w') as f:
            json.dump(self._schematic_to_dict(), f, indent=2)
        self._current_file = path
        self._modified = False
        self._update_title()
        self.status_var.set(f"Saved: {path}")
        # Write ports.json alongside the schematic
        self._write_ports_json(path)
        # Check if any sibling symbol view's ports are out of sync
        self._check_sch_vs_symbol_ports(path)
        # Auto-generate preview.png alongside the saved schematic
        self._auto_save_preview(path)

    def _write_ports_json(self, schematic_path):
        """Save {port_name: {direction, type, purpose}, …} to ports.json."""
        import os
        ports = {}
        for c in self.components:
            if c.comp_type == 'Port' and c.instance_name:
                ports[c.instance_name] = {
                    'direction': c.port_direction,
                    'type':      getattr(c, 'port_type',    'analog'),
                    'purpose':   getattr(c, 'port_purpose', 'voltage'),
                }
        ports_path = os.path.join(os.path.dirname(schematic_path), 'ports.json')
        try:
            with open(ports_path, 'w') as f:
                json.dump(ports, f, indent=2)
        except Exception as e:
            self.status_var.set(f"Warning: could not write ports.json – {e}")

    def _load_port_purposes(self):
        """Return {port_type: [purpose, …]} from port_purposes.json.
        Falls back to built-in defaults if the file is absent or unreadable."""
        import os
        default = {
            'analog':    ['voltage', 'current', 'resistance', 'inductance', 'capacitance'],
            'digital':   ['data', 'clock', 'reset', 'enable', 'control'],
            'supply':    ['power'],
            'ground':    ['analog', 'digital', 'substrate', 'shield'],
            'reference': ['current', 'voltage', 'resistance', 'inductance', 'capacitance'],
        }
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'port_purposes.json')
        if not os.path.isfile(path):
            return default
        try:
            with open(path) as f:
                data = json.load(f)
            if isinstance(data, dict):
                return data
        except Exception:
            pass
        return default

    def _check_sch_vs_symbol_ports(self, schematic_path):
        """After saving a schematic, compare its ports.json with any sibling
        symbol view's ports.json.  If they differ, offer to regenerate the symbol."""
        import os
        sch_view_dir = os.path.dirname(os.path.abspath(schematic_path))
        cell_dir     = os.path.dirname(sch_view_dir)
        if not os.path.isdir(cell_dir):
            return

        # Read the just-written schematic ports.json
        sch_ports_path = os.path.join(sch_view_dir, 'ports.json')
        try:
            with open(sch_ports_path) as f:
                sch_ports = json.load(f)
        except Exception:
            return

        # Locate sibling symbol views via cells.json, falling back to dir scan
        symbol_views = {}   # view_name -> (ports_json_path, app)
        try:
            cells_file  = os.path.join(cell_dir, 'cells.json')
            cells_data  = {}
            if os.path.isfile(cells_file):
                with open(cells_file) as f:
                    cells_data = json.load(f)
            for vname, vinfo in cells_data.get('views', {}).items():
                if vinfo.get('type') == 'symbol':
                    p = os.path.join(cell_dir, vname, 'ports.json')
                    if os.path.isfile(p):
                        symbol_views[vname] = (p, vinfo.get('app', 'symbol'))
            if not symbol_views:
                # Fallback: siblings that contain symbol.json
                for entry in sorted(os.listdir(cell_dir)):
                    d = os.path.join(cell_dir, entry)
                    if os.path.isdir(d) and d != sch_view_dir:
                        if os.path.isfile(os.path.join(d, 'symbol.json')):
                            p = os.path.join(d, 'ports.json')
                            if os.path.isfile(p):
                                symbol_views[entry] = (p, 'symbol')
        except Exception:
            return

        for view_name, (sym_ports_path, sym_app) in symbol_views.items():
            try:
                with open(sym_ports_path) as f:
                    sym_ports = json.load(f)
            except Exception:
                continue

            def _dir(v): return v.get('direction', v) if isinstance(v, dict) else str(v)
            missing  = set(sch_ports) - set(sym_ports)
            extra    = set(sym_ports) - set(sch_ports)
            diff_dir = {n for n in sch_ports
                        if n in sym_ports and _dir(sch_ports[n]) != _dir(sym_ports[n])}

            if not (missing or extra or diff_dir):
                continue   # ports match — nothing to do

            lines = [f'Symbol view "{view_name}" has ports that do not match the schematic:']
            if missing:
                lines.append(f'  In schematic but not symbol: {", ".join(sorted(missing))}')
            if extra:
                lines.append(f'  In symbol but not schematic: {", ".join(sorted(extra))}')
            for n in sorted(diff_dir):
                lines.append(f'  "{n}": schematic={_dir(sch_ports[n])}, symbol={_dir(sym_ports[n])}')
            lines.append('\nRegenerate symbol view now?')

            if messagebox.askyesno('Port Mismatch', '\n'.join(lines),
                                    parent=self.root):
                self._create_symbol_view(
                    cell_dir, sch_view_dir,
                    view_name=view_name, app=sym_app)

    def _auto_save_preview(self, schematic_path):
        """Silently render and save preview.png next to *schematic_path*."""
        import os
        try:
            img = self._render_to_pil(visible_only=False)
            img.thumbnail((512, 512))
            preview_path = os.path.join(os.path.dirname(schematic_path), 'preview.png')
            img.save(preview_path)
        except Exception:
            pass  # Pillow not installed or render failed – skip silently

    # ─────────────────────────────────────── Schematic DRC ───────────────────

    def _clear_drc_highlights(self):
        """Remove all DRC error overlays from the canvas."""
        for item in self._drc_items:
            self.canvas.delete(item)
        self._drc_items.clear()

    def _run_drc(self):
        """Check schematic connectivity; draw red highlights; return issues dict.

        Net connectivity rules:
          - All wire endpoints connected directly or through a chain of wires
            are on the same net.
          - A wire endpoint (or component terminal) that lies on the INTERIOR
            of another wire is also on that wire's net (T-junction).
          - A net's name is the wire label found on any wire in that net, or
            (if no label is present) the Port instance_name on that net.

        Compliance checks:
          1. Every net must have >= 2 terminal connections (device + port).
          2. Two or more Port components on the same net is a port short.
          3. (per-wire) Wire must belong to a net — physical or virtual via
             shared net label/port name — with at least one device terminal.
          4. (per-wire) Wire with any open end must have a net label AND at least
             one end anchored at a junction, 90-degree wire connection, T-junction,
             or device/port terminal.
        """
        self._clear_drc_highlights()

        # Terminal pin labels by component type (index matches comp.terminals order)
        TERM_NAMES = {
            'NMOS':      ['D', 'S', 'G', 'B'],
            'PMOS':      ['D', 'S', 'G', 'B'],
            'Resistor':  ['p', 'n'],
            'Capacitor': ['p', 'n'],
            'Inductor':  ['p', 'n'],
            'VSource':   ['+', '-'],
            'ISource':   ['+', '-'],
            'Diode':     ['A', 'K'],
        }

        def _pt(x, y):
            return (round(x), round(y))

        def _on_interior(px, py, wire):
            """True if (px,py) is strictly between the two endpoints of wire."""
            if (px == wire.x1 and py == wire.y1) or \
               (px == wire.x2 and py == wire.y2):
                return False
            dx = wire.x2 - wire.x1
            dy = wire.y2 - wire.y1
            cross = (px - wire.x1) * dy - (py - wire.y1) * dx
            if abs(cross) > 0.5:
                return False
            d = dx if dx != 0 else dy
            if d == 0:
                return False
            t = (px - wire.x1) / d if dx != 0 else (py - wire.y1) / d
            return 0.0 < t < 1.0

        # ── Union-Find ───────────────────────────────────────────────────
        parent = {}

        def _find(p):
            root = p
            while parent.get(root, root) != root:
                root = parent[root]
            while parent.get(p, p) != root:
                parent[p], p = root, parent.get(p, p)
            return root

        def _union(a, b):
            a, b = _find(a), _find(b)
            if a != b:
                parent[a] = b

        # ── Lookup tables (used by union-find and per-wire checks) ──────
        wire_pts = {}   # (x,y) -> [wire, ...]   (wires with an endpoint here)
        for wire in self.wires:
            wire_pts.setdefault(_pt(wire.x1, wire.y1), []).append(wire)
            wire_pts.setdefault(_pt(wire.x2, wire.y2), []).append(wire)

        comp_pts = {}   # (x,y) -> [comp, ...]   (component terminals here)
        for comp in self.components:
            for tx, ty in comp.terminals:
                comp_pts.setdefault(_pt(tx, ty), []).append(comp)

        junc_pts = {_pt(j.x, j.y) for j in self.junctions}

        # Seed all wire endpoints and component terminals
        for pt in list(wire_pts) + list(comp_pts):
            parent.setdefault(pt, pt)

        # Connect wire endpoints along each segment
        for wire in self.wires:
            _union(_pt(wire.x1, wire.y1), _pt(wire.x2, wire.y2))

        # Connect T-junctions: wire endpoint (or component terminal) lying on
        # the interior of another wire is part of that wire's net.
        all_pts = list(wire_pts) + list(comp_pts)
        for pt in all_pts:
            px, py = pt
            for wire in self.wires:
                if _on_interior(px, py, wire):
                    _union(pt, _pt(wire.x1, wire.y1))

        # ── Net names per group ──────────────────────────────────────────
        # Priority 1: explicit wire label
        # Priority 2: Port instance_name on that net
        grp_net_name = {}
        for wire in self.wires:
            if wire.net_name and wire.net_name.strip():
                gid = _find(_pt(wire.x1, wire.y1))
                if gid not in grp_net_name:
                    grp_net_name[gid] = wire.net_name.strip()
        for comp in self.components:
            if comp.comp_type == 'Port' and comp.terminals:
                gid = _find(_pt(*comp.terminals[0]))
                if gid not in grp_net_name:
                    grp_net_name[gid] = comp.instance_name

        # ── Per-group terminal inventory ─────────────────────────────────
        # grp_info[gid] = {'dev_terms': [(comp, pin_label), ...],
        #                  'ports':     [comp, ...]}
        grp_info = {}
        for comp in self.components:
            pin_labels = TERM_NAMES.get(comp.comp_type, [])
            for idx, (tx, ty) in enumerate(comp.terminals):
                gid  = _find(_pt(tx, ty))
                info = grp_info.setdefault(gid, {'dev_terms': [], 'ports': []})
                if comp.comp_type == 'Port':
                    if comp not in info['ports']:
                        info['ports'].append(comp)
                else:
                    lbl = pin_labels[idx] if idx < len(pin_labels) else str(idx)
                    info['dev_terms'].append((comp, lbl))

        # ── Check: under-connected nets (< 2 total terminals) ────────────
        # Virtual connectivity: physical groups that share the same net name
        # (via wire label or port instance_name) belong to the same logical
        # net.  Aggregate their terminals before applying the >= 2 rule.

        # Step 1: build virtual-net buckets keyed by net name.
        # Groups with no name are checked individually (can't be virtually
        # connected to anything).
        vnet_buckets = {}   # net_name -> {'gids': [...], 'dev_terms': [...], 'ports': [...]}
        unnamed_groups = []  # (gid, info) for groups with no net name

        for gid, info in grp_info.items():
            name = grp_net_name.get(gid, '')
            if name:
                bucket = vnet_buckets.setdefault(
                    name, {'gids': [], 'dev_terms': [], 'ports': []})
                bucket['gids'].append(gid)
                bucket['dev_terms'].extend(info['dev_terms'])
                bucket['ports'].extend(info['ports'])
            else:
                unnamed_groups.append((gid, info))

        under_connected = []

        # Step 2: check each virtual net
        for name, bucket in vnet_buckets.items():
            total = len(bucket['dev_terms']) + len(bucket['ports'])
            if total < 2:
                under_connected.append({
                    'gids':      bucket['gids'],
                    'net_name':  name,
                    'dev_terms': bucket['dev_terms'],
                    'ports':     bucket['ports'],
                })

        # Step 3: check unnamed physical groups individually
        for gid, info in unnamed_groups:
            total = len(info['dev_terms']) + len(info['ports'])
            if total < 2:
                under_connected.append({
                    'gids':      [gid],
                    'net_name':  '',
                    'dev_terms': info['dev_terms'],
                    'ports':     info['ports'],
                })

        # ── Check: port shorts ───────────────────────────────────────────
        port_groups = {}
        for comp in self.components:
            if comp.comp_type == 'Port' and comp.terminals:
                gid = _find(_pt(*comp.terminals[0]))
                port_groups.setdefault(gid, []).append(comp)
        port_shorts = [
            [c.instance_name for c in comps]
            for comps in port_groups.values() if len(comps) > 1
        ]

        # ── Per-wire helpers ─────────────────────────────────────────────
        def _wire_dir(w):
            return (w.x2 - w.x1, w.y2 - w.y1)

        def _end_open(pt, wire):
            """True if this wire endpoint is completely unconnected."""
            others = [w for w in wire_pts.get(pt, []) if w is not wire]
            if others:
                return False
            if comp_pts.get(pt):
                return False
            if pt in junc_pts:
                return False
            px, py = pt
            for w in self.wires:
                if w is not wire and _on_interior(px, py, w):
                    return False
            return True

        def _end_anchored(pt, wire):
            """True if endpoint satisfies rule (b) anchor conditions:
            junction, 90-degree wire connection, T-junction, or device/port terminal."""
            if pt in junc_pts:
                return True
            if comp_pts.get(pt):          # device or port terminal here
                return True
            dx1, dy1 = _wire_dir(wire)
            for w in wire_pts.get(pt, []):
                if w is not wire:
                    dx2, dy2 = _wire_dir(w)
                    if dx1 * dx2 + dy1 * dy2 == 0:   # perpendicular → 90°
                        return True
                    # parallel/collinear endpoint-to-endpoint also counts
                    return True
            # T-junction: this point is on the interior of another wire
            px, py = pt
            for w in self.wires:
                if w is not wire and _on_interior(px, py, w):
                    return True
            return False

        # ── Virtual-net device-terminal index ────────────────────────────
        # Two physically disjoint wire groups that share the same net name
        # (wire label or port name) are on the same logical net.  Build a
        # lookup: net_name -> True if ANY physical group with that name
        # contains at least one device terminal.
        vnet_has_device = {}   # net_name (str) -> bool
        for gid, info in grp_info.items():
            name = grp_net_name.get(gid, '')
            if name:
                if info['dev_terms']:
                    vnet_has_device[name] = True
                else:
                    vnet_has_device.setdefault(name, False)

        def _wire_net_has_device(wire):
            """Return True if the wire's logical net has >= 1 device terminal,
            accounting for virtual connectivity via shared net names."""
            gid  = _find(_pt(wire.x1, wire.y1))
            info = grp_info.get(gid, {'dev_terms': [], 'ports': []})
            if info['dev_terms']:
                return True
            # Fall back to virtual net: any peer group with same name?
            name = grp_net_name.get(gid, '')
            if name:
                return vnet_has_device.get(name, False)
            return False

        # ── Check (a): wire on a net with no device-terminal connectivity ─
        # Rule: every wire must belong to a net (physical or virtual) that has
        # at least one device terminal.
        wire_no_device = []   # [(wire, net_name)]
        for wire in self.wires:
            if not _wire_net_has_device(wire):
                gid = _find(_pt(wire.x1, wire.y1))
                wire_no_device.append((wire, grp_net_name.get(gid, '')))

        # ── Check (b): wire open on one (or both) end(s) ────────────────
        # Compliant only if: has net label AND at least one end is anchored
        # (junction, 90° wire connection, T-junction, or device/port terminal).
        wire_open_end = []   # [(wire, net_name, open_p1, open_p2)]
        for wire in self.wires:
            # Skip wires already flagged by rule (a) — avoid double-reporting
            if not _wire_net_has_device(wire):
                continue
            p1 = _pt(wire.x1, wire.y1)
            p2 = _pt(wire.x2, wire.y2)
            open1 = _end_open(p1, wire)
            open2 = _end_open(p2, wire)
            if not (open1 or open2):
                continue           # both ends connected — not an open-end wire
            has_label = bool(wire.net_name and wire.net_name.strip())
            anchored  = _end_anchored(p1, wire) or _end_anchored(p2, wire)
            if not (has_label and anchored):
                wire_open_end.append(
                    (wire, grp_net_name.get(gid, ''), open1, open2))

        # ── Draw highlights ──────────────────────────────────────────────
        z = self.zoom
        R = 6

        # Under-connected terminals → red circle at each involved terminal
        drawn_pts = set()
        for entry in under_connected:
            entry_gids = set(entry['gids'])
            for comp, _lbl in entry['dev_terms']:
                for tx, ty in comp.terminals:
                    if _find(_pt(tx, ty)) in entry_gids:
                        pt = _pt(tx, ty)
                        if pt not in drawn_pts:
                            drawn_pts.add(pt)
                            cx, cy = tx * z, -ty * z
                            self._drc_items.append(self.canvas.create_oval(
                                cx - R*z, cy - R*z, cx + R*z, cy + R*z,
                                outline='#dd0000', width=2, fill='',
                                tags='drc_error'))
            for comp in entry['ports']:
                if comp.terminals:
                    tx, ty = comp.terminals[0]
                    pt = _pt(tx, ty)
                    if pt not in drawn_pts:
                        drawn_pts.add(pt)
                        cx, cy = tx * z, -ty * z
                        self._drc_items.append(self.canvas.create_oval(
                            cx - R*z, cy - R*z, cx + R*z, cy + R*z,
                            outline='#dd0000', width=2, fill='',
                            tags='drc_error'))

        # Port shorts → red X at each shorted port terminal
        for group in port_shorts:
            for comp in self.components:
                if comp.instance_name in group and comp.terminals:
                    tx, ty = comp.terminals[0]
                    cx, cy = tx * z, -ty * z
                    D = 8 * z
                    self._drc_items.append(self.canvas.create_line(
                        cx-D, cy-D, cx+D, cy+D,
                        fill='#dd0000', width=3, tags='drc_error'))
                    self._drc_items.append(self.canvas.create_line(
                        cx+D, cy-D, cx-D, cy+D,
                        fill='#dd0000', width=3, tags='drc_error'))

        # Rule (a) wires → solid red line overlay
        for wire, _net in wire_no_device:
            self._drc_items.append(self.canvas.create_line(
                wire.x1 * z, -wire.y1 * z, wire.x2 * z, -wire.y2 * z,
                fill='#dd0000', width=max(2, int(3 * z)),
                tags='drc_error'))

        # Rule (b) wires → solid red line overlay + small red square at each open end
        for wire, _net, open1, open2 in wire_open_end:
            self._drc_items.append(self.canvas.create_line(
                wire.x1 * z, -wire.y1 * z, wire.x2 * z, -wire.y2 * z,
                fill='#dd0000', width=max(2, int(3 * z)),
                tags='drc_error'))
            for (ox, oy), is_open in (
                    ((wire.x1, wire.y1), open1),
                    ((wire.x2, wire.y2), open2)):
                if is_open:
                    cx, cy = ox * z, -oy * z
                    self._drc_items.append(self.canvas.create_rectangle(
                        cx - R*z, cy - R*z, cx + R*z, cy + R*z,
                        outline='#dd0000', width=2, fill='',
                        tags='drc_error'))

        return {
            'under_connected': under_connected,
            'port_shorts':     port_shorts,
            'wire_no_device':  wire_no_device,
            'wire_open_end':   wire_open_end,
        }

    def _drc_and_ask(self):
        """Run DRC. Highlight issues in red and ask user whether to save anyway.
        Returns True to proceed with save, False to abort."""
        CHECK_TERMINAL_COUNT = "Net must have \u2265 2 terminal connections"
        CHECK_PORT_SHORT     = "Ports may not be shorted together"
        CHECK_WIRE_NO_DEV    = "Wire must connect to a net with at least one device terminal"
        CHECK_WIRE_OPEN_END  = ("Wire with open end must have a net label and "
                                "at least one end at a junction, 90\u00b0 connection, "
                                "or device/port terminal")

        issues = self._run_drc()
        lines = []

        for entry in issues['under_connected']:
            net_label = entry['net_name'] or '(unlabeled)'
            dev_strs  = [f"{c.instance_name}[{lbl}]"
                         for c, lbl in entry['dev_terms']]
            port_strs = [c.instance_name for c in entry['ports']]
            all_items = dev_strs + port_strs
            items_str = ', '.join(all_items) if all_items else '(no terminals)'
            total = len(all_items)
            lines.append(
                f"\u2022 [{CHECK_TERMINAL_COUNT}] "
                f"Net '{net_label}': {total} terminal(s) \u2014 {items_str}")

        for grp in issues['port_shorts']:
            lines.append(
                f"\u2022 [{CHECK_PORT_SHORT}] "
                f"Shorted ports: {', '.join(grp)}")

        # Group rule-(a) violations by net name for compactness
        no_dev_by_net = {}
        for wire, net_name in issues['wire_no_device']:
            key = net_name or '(unlabeled)'
            no_dev_by_net.setdefault(key, 0)
            no_dev_by_net[key] += 1
        for net_name, count in no_dev_by_net.items():
            lines.append(
                f"\u2022 [{CHECK_WIRE_NO_DEV}] "
                f"Net '{net_name}': {count} wire(s) have no device-terminal connectivity")

        for wire, net_name, open1, open2 in issues['wire_open_end']:
            net_label  = net_name or '(unlabeled)'
            wire_label = wire.net_name.strip() if wire.net_name and wire.net_name.strip() \
                         else '(no label)'
            open_ends  = []
            if open1:
                open_ends.append(f"({round(wire.x1)},{round(wire.y1)})")
            if open2:
                open_ends.append(f"({round(wire.x2)},{round(wire.y2)})")
            ends_str = ', '.join(open_ends)
            lines.append(
                f"\u2022 [{CHECK_WIRE_OPEN_END}] "
                f"Net '{net_label}', wire label '{wire_label}', "
                f"open end(s) at: {ends_str}")

        if not lines:
            return True   # no issues — proceed silently

        # Summary of all unique non-compliant names
        nc_dev_names  = dict.fromkeys(
            c.instance_name
            for e in issues['under_connected'] for c, _ in e['dev_terms'])
        nc_port_names = dict.fromkeys(
            c.instance_name
            for e in issues['under_connected'] for c in e['ports'])
        nc_net_names  = dict.fromkeys(
            e['net_name'] for e in issues['under_connected'] if e['net_name'])
        # Also include nets from wire checks
        for wire, net_name in issues['wire_no_device']:
            if net_name:
                nc_net_names[net_name] = None
        for wire, net_name, *_ in issues['wire_open_end']:
            if net_name:
                nc_net_names[net_name] = None

        summary_parts = []
        if nc_dev_names:
            summary_parts.append("Devices: " + ', '.join(nc_dev_names))
        if nc_port_names:
            summary_parts.append("Ports: " + ', '.join(nc_port_names))
        if nc_net_names:
            summary_parts.append("Nets: " + ', '.join(nc_net_names))
        summary = '\n'.join(summary_parts)

        msg = ("Schematic compliance issues detected:\n\n"
               + (summary + "\n\n" if summary else "")
               + "\n".join(lines)
               + "\n\nErrors are highlighted in red on the canvas.\n"
                 "Press Esc to clear the highlights.\n\n"
                 "Save anyway?")
        return messagebox.askyesno('Schematic Check', msg,
                                   icon='warning', parent=self.root)

    def save_schematic(self):
        if not self._drc_and_ask():
            return
        if self._current_file:
            self._write_file(self._current_file)
        else:
            self.save_schematic_as(skip_drc=True)

    def save_schematic_as(self, skip_drc=False):
        if not skip_drc and not self._drc_and_ask():
            return
        import os
        init_dir  = os.path.dirname(self._current_file) if self._current_file else None
        init_file = os.path.basename(self._current_file) if self._current_file else ''
        kwargs = dict(
            defaultextension='.json',
            filetypes=[('Schematic JSON', '*.json'), ('All files', '*.*')],
            title='Save Schematic',
        )
        if init_dir:
            kwargs['initialdir']  = init_dir
        if init_file:
            kwargs['initialfile'] = init_file
        path = filedialog.asksaveasfilename(**kwargs)
        if path:
            self._write_file(path)

    # ─────────────────────────────────────── Create View ─────────────────────

    def create_view(self):
        """Save schematic then open a dialog to create a new view for this cell."""
        # Save first
        if not self._drc_and_ask():
            return
        if self._current_file:
            self._write_file(self._current_file)
        else:
            self.save_schematic_as(skip_drc=True)
            if not self._current_file:
                return

        import os
        view_dir = os.path.dirname(os.path.abspath(self._current_file))
        cell_dir = os.path.dirname(view_dir)

        # ── Load config from JSON files alongside this script ──────────────
        script_dir = os.path.dirname(os.path.abspath(__file__))

        def _lj(path):
            try:
                with open(path) as _f:
                    return json.load(_f)
            except Exception:
                return {}

        _default_cell_types = {
            'symbol':     {'app': 'symbol', 'default_primary_file': 'symbol.json'},
            'netlist':    {'app': 'netedit','default_primary_file': 'netlist.json'},
            'verilog':    {'app': '',       'default_primary_file': 'verilog.v'},
            'verilog-a':  {'app': '',       'default_primary_file': 'behavioral.vams'},
            'verilog-ams':{'app': '',       'default_primary_file': 'behavioral.vams'},
        }
        cell_types_data = _lj(os.path.join(script_dir, 'cell_types.json')) or _default_cell_types
        editors_data    = _lj(os.path.join(script_dir, 'editors.json'))
        def_eds_data    = _lj(os.path.join(script_dir, 'default_editors.json'))

        type_opts      = list(cell_types_data.keys()) or list(_default_cell_types.keys())
        editor_aliases = sorted(editors_data.keys())
        default_type   = 'symbol' if 'symbol' in type_opts else type_opts[0]
        default_app    = (def_eds_data.get(default_type, '')
                          or cell_types_data.get(default_type, {}).get('app', ''))

        # ── Dialog ─────────────────────────────────────────────────────────
        dlg = tk.Toplevel(self.root)
        dlg.title('Create View')
        dlg.transient(self.root)
        dlg.grab_set()
        dlg.resizable(True, False)

        view_lf = tk.LabelFrame(dlg, text='View', padx=8, pady=6)
        view_lf.pack(fill=tk.X, padx=10, pady=(10, 4))

        tk.Label(view_lf, text='View Type:').grid(row=0, column=0, sticky=tk.W, pady=2)
        view_type_var = tk.StringVar(value=default_type)
        type_combo = ttk.Combobox(view_lf, textvariable=view_type_var,
                                   values=type_opts, state='readonly', width=22)
        type_combo.grid(row=0, column=1, sticky=tk.EW)

        tk.Label(view_lf, text='View Name:').grid(row=1, column=0, sticky=tk.W, pady=2)
        view_name_var = tk.StringVar(value=default_type)
        view_name_entry = tk.Entry(view_lf, textvariable=view_name_var, width=24)
        view_name_entry.grid(row=1, column=1, sticky=tk.EW)

        tk.Label(view_lf, text='Application:').grid(row=2, column=0, sticky=tk.W, pady=2)
        app_var = tk.StringVar(value=default_app)
        app_combo = ttk.Combobox(view_lf, textvariable=app_var,
                                  values=editor_aliases, width=22)
        app_combo.grid(row=2, column=1, sticky=tk.EW)

        def browse_app():
            path = filedialog.askopenfilename(title='Select Application', parent=dlg)
            if path:
                app_var.set(path)
                current_vals = list(app_combo['values'])
                if path not in current_vals:
                    app_combo['values'] = current_vals + [path]

        tk.Button(view_lf, text='Browse…', command=browse_app).grid(
            row=2, column=2, padx=(4, 0))
        view_lf.columnconfigure(1, weight=1)

        def on_type_select(_event=None):
            vtype = view_type_var.get()
            view_name_var.set(vtype)
            info = cell_types_data.get(vtype, {})
            app  = def_eds_data.get(vtype, '') or info.get('app', '')
            app_var.set(app)

        type_combo.bind('<<ComboboxSelected>>', on_type_select)

        result = [None]

        def ok(event=None):
            vtype = view_type_var.get().strip()
            vname = view_name_var.get().strip()
            app   = app_var.get().strip()
            if not vname:
                messagebox.showwarning('Invalid', 'View name cannot be empty.', parent=dlg)
                return
            if not vtype:
                messagebox.showwarning('Invalid', 'View type cannot be empty.', parent=dlg)
                return
            result[0] = (vtype, vname, app)
            dlg.destroy()

        bf = tk.Frame(dlg)
        bf.pack(fill=tk.X, padx=10, pady=(4, 10))
        tk.Button(bf, text='Create', command=ok, width=10,
                  default=tk.ACTIVE, bg='#4a8a4a', fg='black').pack(side=tk.LEFT, padx=(0, 4))
        tk.Button(bf, text='Cancel', command=dlg.destroy,
                  width=8).pack(side=tk.LEFT)
        dlg.bind('<Return>', ok)
        dlg.bind('<Escape>', lambda e: dlg.destroy())
        dlg.wait_window()

        if result[0] is None:
            return
        view_type, view_name, app = result[0]
        created = False
        if view_type == 'symbol':
            self._create_symbol_view(cell_dir, view_dir, view_name, app)
            created = True
        else:
            self._create_text_view(cell_dir, view_name, view_type, app)
            created = True

        if created:
            try:
                if dlg.winfo_exists():
                    dlg.destroy()
            except Exception:
                pass

    def _create_text_view(self, cell_dir, view_name, view_type, app=''):
        """Create a stub text-based view (verilog / verilog-a / verilog-ams / etc.)."""
        import os
        pfile_map = {
            'verilog':     'behavioral.v',
            'verilog-a':   'behavioral.vams',
            'verilog-ams': 'behavioral.vams',
        }
        pfile = pfile_map.get(view_type, f'{view_name}.txt')
        vdir = os.path.join(cell_dir, view_name)
        os.makedirs(vdir, exist_ok=True)
        fpath = os.path.join(vdir, pfile)
        if not os.path.exists(fpath):
            open(fpath, 'w').close()
        self._register_view_in_cells_json(cell_dir, view_name, view_type, app, pfile)
        messagebox.showinfo(
            'View Created',
            f"'{view_name}' view created at:\n{fpath}",
            parent=self.root)

    def _create_symbol_view(self, cell_dir, schematic_view_dir, view_name='symbol', app='symbol'):
        """Read ports.json from the schematic view dir, run the port-side dialog,
        generate a symbol file and open the symbol editor."""
        import os
        ports_file = os.path.join(schematic_view_dir, 'ports.json')
        ports_dict = {}   # {name: direction}
        if os.path.exists(ports_file):
            try:
                with open(ports_file) as f:
                    ports_dict = json.load(f)
            except Exception:
                pass

        if not ports_dict:
            if not messagebox.askyesno(
                    'No Ports Found',
                    'No ports.json found in the schematic view.\n'
                    'Continue with an empty symbol?',
                    parent=self.root):
                return

        # Run the port-side assignment dialog
        assignments = self._port_side_dialog(ports_dict)
        if assignments is None:
            return   # user cancelled

        # Determine cell name (best-effort)
        cell_name = (self._cell_name or os.path.basename(cell_dir) or 'Symbol')

        # Generate symbol JSON dict
        sym_dict = self._generate_symbol_dict(
            cell_name,
            assignments['left'],
            assignments['right'],
            assignments['top'],
            assignments['bottom'],
            aspect_ratio=assignments.get('aspect_ratio', 1.0),
        )

        # Write symbol.json to the symbol view directory
        sym_view_dir = os.path.join(cell_dir, view_name)
        os.makedirs(sym_view_dir, exist_ok=True)
        sym_file = os.path.join(sym_view_dir, 'symbol.json')
        with open(sym_file, 'w') as f:
            json.dump(sym_dict, f, indent=2)

        # Register in cells.json
        self._register_view_in_cells_json(
            cell_dir, view_name, 'symbol', app, 'symbol.json')

        # Launch symbol editor
        self._launch_symbol_from_sch(
            sym_file,
            cell_name=cell_name,
            view_name=view_name)

    def _port_side_dialog(self, ports_dict):
        """Show a dialog to assign ports to Left / Right / Top / Bottom sides.

        Default assignment: input→left, output→right, inputOutput→top.
        Returns {'left': [(name,dir),...], 'right':..., 'top':..., 'bottom':...}
        or None if cancelled."""
        # Build initial assignment (ports_dict values may be strings or dicts)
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

        dlg = tk.Toplevel(self.root)
        dlg.title('Symbol Port Assignment')
        dlg.transient(self.root)
        dlg.grab_set()
        dlg.resizable(True, True)
        dlg.geometry('700x440')

        tk.Label(dlg, text='Assign ports to symbol sides  '
                 '(double-click or select + Move-to button)',
                 font=('Arial', 10, 'bold')).pack(padx=10, pady=(8, 4), anchor=tk.W)

        # Four listboxes in a row
        lists_frame = tk.Frame(dlg)
        lists_frame.pack(fill=tk.BOTH, expand=True, padx=8, pady=4)
        lists_frame.columnconfigure((0, 1, 2, 3), weight=1)

        side_labels = [('left', 'Left (Input)'), ('right', 'Right (Output)'),
                       ('top', 'Top'),           ('bottom', 'Bottom')]
        listboxes = {}

        for col, (side, label) in enumerate(side_labels):
            f = tk.Frame(lists_frame)
            f.grid(row=0, column=col, sticky='nsew', padx=4)
            tk.Label(f, text=label, font=('Arial', 9, 'bold'),
                     fg='#1B5E20').pack(anchor=tk.W)
            lb = tk.Listbox(f, selectmode=tk.SINGLE, width=16, height=14,
                            exportselection=False)
            sb = tk.Scrollbar(f, orient=tk.VERTICAL, command=lb.yview)
            lb.configure(yscrollcommand=sb.set)
            lb.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
            sb.pack(side=tk.RIGHT, fill=tk.Y)
            listboxes[side] = lb
            for name, _ in sides[side]:
                lb.insert(tk.END, name)

        # Track which (side,index) is active across all listboxes
        _active = [None, None]   # [side, idx]

        def on_lb_select(side, event=None):
            lb = listboxes[side]
            sel = lb.curselection()
            if sel:
                _active[0] = side
                _active[1] = sel[0]
                # Deselect other listboxes
                for s, other in listboxes.items():
                    if s != side:
                        other.selection_clear(0, tk.END)

        for side, lb in listboxes.items():
            lb.bind('<<ListboxSelect>>', lambda e, s=side: on_lb_select(s, e))

        def move_selected_to(target_side):
            src_side = _active[0]
            idx = _active[1]
            if src_side is None or idx is None:
                return
            lb_src = listboxes[src_side]
            if idx >= lb_src.size():
                return
            name = lb_src.get(idx)
            # Update data
            entry = None
            for i, (n, d) in enumerate(sides[src_side]):
                if n == name:
                    entry = sides[src_side].pop(i)
                    break
            if entry is None:
                return
            sides[target_side].append(entry)
            # Update display
            lb_src.delete(idx)
            listboxes[target_side].insert(tk.END, entry[0])
            _active[0] = None
            _active[1] = None

        def on_double_click(side, event):
            lb = listboxes[side]
            sel = lb.curselection()
            if not sel:
                return
            _active[0] = side
            _active[1] = sel[0]
            # Cycle through sides: left→right→top→bottom→left
            order = ['left', 'right', 'top', 'bottom']
            next_side = order[(order.index(side) + 1) % len(order)]
            move_selected_to(next_side)

        for side, lb in listboxes.items():
            lb.bind('<Double-Button-1>', lambda e, s=side: on_double_click(s, e))

        # Move-to buttons
        btn_frame = tk.Frame(dlg)
        btn_frame.pack(fill=tk.X, padx=8, pady=(2, 4))
        tk.Label(btn_frame, text='Move to:').pack(side=tk.LEFT, padx=(0, 4))
        for side, label in side_labels:
            tk.Button(btn_frame, text=label,
                      command=lambda s=side: move_selected_to(s),
                      relief=tk.GROOVE, padx=4).pack(side=tk.LEFT, padx=2)

        # Aspect ratio option
        ar_frame = tk.Frame(dlg)
        ar_frame.pack(fill=tk.X, padx=8, pady=(2, 4))
        tk.Label(ar_frame, text='Aspect ratio (W:H):',
                 font=('Arial', 9)).pack(side=tk.LEFT, padx=(0, 4))
        ar_var = tk.StringVar(value='1.5')
        tk.Entry(ar_frame, textvariable=ar_var, width=6).pack(side=tk.LEFT)
        tk.Label(ar_frame,
                 text='  (width is increased to meet ratio; 0 = no constraint)',
                 font=('Arial', 8), fg='grey').pack(side=tk.LEFT)

        # Action buttons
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
        tk.Button(ab, text='Generate Symbol', command=generate,
                  bg='#C8E6C9', fg='#1B5E20', font=('Arial', 10, 'bold'),
                  width=16, default=tk.ACTIVE).pack(side=tk.LEFT)
        tk.Button(ab, text='Cancel', command=dlg.destroy,
                  width=8).pack(side=tk.LEFT, padx=(8, 0))
        dlg.bind('<Escape>', lambda e: dlg.destroy())
        dlg.wait_window()
        return result[0]

    def _generate_symbol_dict(self, cell_name, left_ports, right_ports,
                               top_ports, bottom_ports, aspect_ratio=1.0):
        """Build a SymbolData-compatible dict from port side assignments.

        Layout rules:
          - Ports spaced 1 grid unit (G=20) apart on each side
          - Height: largest number of ports on left/right + 2 grid units
          - Width: largest number of ports on top/bottom + 2 grid units
            (increased further to satisfy aspect_ratio if needed)
          - Symbol centred at (0, 0)
          - Instance label & cell name: just outside upper-left corner
          - Properties anchor: centre (0, 0)
          - Bounding box: symbol rectangle + 1–2 grid margin
        """
        import math
        G  = 20   # grid size  (matches GRID_SIZE in symbol.py)
        HG = 10   # half grid  (matches HALF_GRID)
        QG = G // 2  # half-grid inset for default port label justification

        n_left   = len(left_ports)
        n_right  = len(right_ports)
        n_top    = len(top_ports)
        n_bottom = len(bottom_ports)

        n_v = max(n_left, n_right)   # max vertical ports on either side
        n_h = max(n_top, n_bottom)   # max horizontal ports on either side

        # Height: largest left/right pin count + 1 grid unit.
        # This gives 1 grid unit clearance from top/bottom edge to nearest pin.
        height = max(n_v + 1, 2) * G
        # Width: at least 2 grid units wider than largest port count on top/bottom
        base_width = max(n_h + 2, 2) * G
        # Optionally expand width to meet the desired aspect ratio (W:H)
        if aspect_ratio > 0:
            desired_width = math.ceil(height * aspect_ratio / G) * G
            width = max(base_width, desired_width)
        else:
            width = base_width

        # Centre offset (integer grid multiples)
        cx = width  // 2    # = (n_h_pad//2 + 1) * G
        cy = height // 2    # = (n_v_pad//2 + 1) * G

        rx1 = -cx;  ry1 = -cy
        rx2 =  cx;  ry2 =  cy

        ports = []

        # Left ports: place from top downward.
        for i, (name, direction) in enumerate(left_ports):
            ports.append({
                'name': name, 'direction': direction,
                'x': rx1, 'y': ry2 - G - i * G,
                'label_dx': QG, 'label_dy': 0,
                'label_anchor': 'w', 'label_angle': 0,
            })

        # Right ports: place from top downward.
        for i, (name, direction) in enumerate(right_ports):
            ports.append({
                'name': name, 'direction': direction,
                'x': rx2, 'y': ry2 - G - i * G,
                'label_dx': -QG, 'label_dy': 0,
                'label_anchor': 'e', 'label_angle': 0,
            })

        # Top ports: centered along top edge, then fan outward by list order.
        top_x0 = -((len(top_ports) - 1) * G) / 2.0 if top_ports else 0.0
        for i, (name, direction) in enumerate(top_ports):
            ports.append({
                'name': name, 'direction': direction,
                'x': top_x0 + i * G, 'y': ry2,
                'label_dx': 0, 'label_dy': -QG,
                'label_anchor': 'n', 'label_angle': 90,
            })

        # Bottom ports: centered along bottom edge, then fan outward by list order.
        bot_x0 = -((len(bottom_ports) - 1) * G) / 2.0 if bottom_ports else 0.0
        for i, (name, direction) in enumerate(bottom_ports):
            ports.append({
                'name': name, 'direction': direction,
                'x': bot_x0 + i * G, 'y': ry1,
                'label_dx': 0, 'label_dy': QG,
                'label_anchor': 's', 'label_angle': 90,
            })

        # Rectangle graphic (body)
        rect = {'x1': rx1, 'y1': ry1, 'x2': rx2, 'y2': ry2, 'width': 2}

        # Label anchors
        # Local coordinates are +Y up, so top edge is ry2 (not ry1).
        # Align labels to the symbol left edge and place them above the body.
        inst_label   = {'dx': rx1, 'dy': ry2 + G}
        cell_label   = {'dx': rx1, 'dy': ry2 + HG, 'show': True}
        prop_anchor  = {'dx': 0,         'dy': 0}

        # Bounding box: fitted to actual geometry (ports + body rect)
        fit_xs = [rx1, rx2] + [p['x'] for p in ports]
        fit_ys = [ry1, ry2] + [p['y'] for p in ports]
        boundary = {
            'x1': min(fit_xs),
            'y1': min(fit_ys),
            'x2': max(fit_xs),
            'y2': max(fit_ys),
        }

        return {
            'name':   cell_name or 'Symbol',
            'prefix': 'X',
            'graphics': {
                'lines':   [],
                'circles': [],
                'arcs':    [],
                'texts':   [],
                'rects':   [rect],
                'triangles': [],
            },
            'ports':            ports,
            'boundary':         boundary,
            'instance_label':   inst_label,
            'property_anchor':  prop_anchor,
            'cell_label':       cell_label,
            'properties':       {},
        }

    def _register_view_in_cells_json(self, cell_dir, view_name, view_type, app, pfile):
        """Add or update a view entry in <cell_dir>/cells.json."""
        import os
        cells_file = os.path.join(cell_dir, 'cells.json')
        data = {}
        if os.path.exists(cells_file):
            try:
                with open(cells_file) as f:
                    data = json.load(f)
            except Exception:
                pass
        views = data.setdefault('views', {})
        views[view_name] = {
            'type':         view_type,
            'app':          app,
            'primary_file': pfile,
        }
        try:
            with open(cells_file, 'w') as f:
                json.dump(data, f, indent=2)
        except Exception as e:
            self.status_var.set(f'Warning: could not update cells.json – {e}')

    def _launch_symbol_from_sch(self, filepath,
                                 lib_name=None, cell_name=None, view_name=None):
        """Open SymbolEditor in a Toplevel, loading *filepath*."""
        import importlib.util, sys as _sys, os as _os
        script_dir = _os.path.dirname(_os.path.abspath(__file__))
        sym_py = _os.path.join(script_dir, 'symbol.py')

        if 'symbol' not in _sys.modules:
            spec = importlib.util.spec_from_file_location('symbol', sym_py)
            mod  = importlib.util.module_from_spec(spec)
            _sys.modules['symbol'] = mod
            spec.loader.exec_module(mod)
        else:
            mod = _sys.modules['symbol']

        win = tk.Toplevel(self.root)
        win.geometry('1200x800')
        mod.SymbolEditor(
            win,
            filepath=str(filepath),
            lib_name=lib_name   or self._lib_name,
            cell_name=cell_name or self._cell_name,
            view_name=view_name or 'symbol',
        )

    def import_netlist_dialog(self):
        """Open a modeless dialog to paste / load a SPICE netlist for auto-placement."""
        dlg = tk.Toplevel(self.root)
        dlg.title('Import SPICE Netlist')
        dlg.geometry('640x580')
        dlg.transient(self.root)

        tk.Label(dlg, text='Paste SPICE netlist or load from file:',
                 font=('Arial', 10, 'bold')).pack(padx=8, pady=(8, 2), anchor=tk.W)
        txt = scrolledtext.ScrolledText(dlg, font=('Courier', 10), height=22)
        txt.pack(fill=tk.BOTH, expand=True, padx=8, pady=4)

        # ── Placement mode ────────────────────────────────────────────────
        mode_var = tk.StringVar(value='autoroute')
        mode_frm = tk.LabelFrame(dlg, text='Placement mode', padx=8, pady=4)
        mode_frm.pack(fill=tk.X, padx=8, pady=(2, 0))
        tk.Radiobutton(mode_frm, text='Auto-route  (full placement + wiring)',
                       variable=mode_var, value='autoroute').pack(anchor=tk.W)
        tk.Radiobutton(mode_frm, text='Place only  (ports on left, devices in grid, no wires)',
                       variable=mode_var, value='placeonly').pack(anchor=tk.W)

        status = tk.Label(dlg, text='', fg='#cc0000', font=('Arial', 9),
                          wraplength=600, justify=tk.LEFT)
        status.pack(anchor=tk.W, padx=8, pady=(4, 2))

        def load_file():
            p = filedialog.askopenfilename(
                filetypes=[('SPICE netlist', '*.sp *.cir *.net *.txt'),
                           ('All files', '*.*')],
                title='Open Netlist', parent=dlg)
            if p:
                try:
                    with open(p) as f:
                        txt.delete('1.0', tk.END)
                        txt.insert(tk.END, f.read())
                    status.config(text=f'Loaded: {p}', fg='#006600')
                except Exception as exc:
                    status.config(text=str(exc), fg='#cc0000')

        def do_import():
            raw = txt.get('1.0', tk.END)
            try:
                if mode_var.get() == 'placeonly':
                    self._import_netlist_place_only(raw)
                else:
                    self._import_netlist(raw)
                dlg.destroy()
            except Exception as exc:
                status.config(text=f'Error: {exc}', fg='#cc0000')

        bf = tk.Frame(dlg)
        bf.pack(pady=6, fill=tk.X, padx=8)
        tk.Button(bf, text='Load File\u2026', command=load_file
                  ).pack(side=tk.LEFT, padx=4)
        tk.Button(bf, text='Import & Place',
                  bg='#C8E6C9', fg='#1B5E20', font=('Arial', 10, 'bold'),
                  command=do_import).pack(side=tk.LEFT, padx=4)
        tk.Button(bf, text='Cancel',
                  command=dlg.destroy).pack(side=tk.RIGHT, padx=4)
        dlg.bind('<Escape>', lambda e: dlg.destroy())

    def _import_netlist_place_only(self, text):
        """Parse SPICE text, place ports in a left column and devices in a
        square grid to the right.  No wires are drawn."""
        instances = _NLPlacer.parse(text)
        if not instances:
            raise ValueError('No recognisable SPICE elements found in the text.')

        G  = _NLPlacer.G
        nc = {n: _NLPlacer._cls(_NLPlacer(), n) for n in
              {net for inst in instances for net in inst.get('nets', [])}}

        # ── Identify port nets (non-internal, non-power/gnd unless only
        #    supply signals – everything gets a port so the schematic is
        #    self-contained even with no routing).
        port_nets_ordered = []
        seen_pnets = set()
        # Priority order: inputs first, then outputs, then bias/power/gnd
        for cls_filter in ('input', 'output', 'bias', 'pwr', 'gnd'):
            for n, c in nc.items():
                if c == cls_filter and n not in seen_pnets:
                    port_nets_ordered.append((n, c))
                    seen_pnets.add(n)
        # Also add any net that appears only once (dangling – likely a port)
        net_counts = {}
        for inst in instances:
            for n in inst.get('nets', []):
                net_counts[n] = net_counts.get(n, 0) + 1
        for n, cnt in net_counts.items():
            if cnt == 1 and n not in seen_pnets:
                port_nets_ordered.append((n, nc.get(n, 'internal')))
                seen_pnets.add(n)

        def _dir(cls):
            if cls == 'input':  return 'input'
            if cls == 'output': return 'output'
            return 'inputOutput'

        # ── Layout constants ──────────────────────────────────────────────
        PORT_X   = 0            # port terminal X (ports anchor at terminal)
        PORT_DY  = 6 * G        # vertical spacing between ports
        DEV_COLS = max(1, math.ceil(math.sqrt(len(instances))))
        DEV_DX   = 8 * G        # horizontal spacing between devices
        DEV_DY   = 10 * G       # vertical spacing between devices
        DEV_X0   = 160          # X origin for device grid (right of port column)
        DEV_Y0   = 0            # Y origin for device grid

        self._snapshot()
        self.components.clear()
        self.wires.clear()
        self.junctions.clear()
        self.text_notes.clear()
        self.annotations.clear()
        self.selected_component = None
        self.selected_wire      = None
        self.selected_junction  = None
        self.selected_text_note = None
        self.selected_annotation = None

        # ── Place ports ───────────────────────────────────────────────────
        n_ports = len(port_nets_ordered)
        y_start = -((n_ports - 1) * PORT_DY) // 2   # centre vertically
        for idx, (net_name, cls) in enumerate(port_nets_ordered):
            py = y_start + idx * PORT_DY
            comp = Component('Port', PORT_X, py, net_name)
            comp.port_direction = _dir(cls)
            comp.flip_h = False   # output direction (terminal on left)
            self.components.append(comp)

        # ── Place devices in a grid ───────────────────────────────────────
        for k, inst in enumerate(instances):
            col = k % DEV_COLS
            row = k // DEV_COLS
            dx = DEV_X0 + col * DEV_DX
            dy = DEV_Y0 + row * DEV_DY
            # Centre the grid vertically on the port column
            n_rows = math.ceil(len(instances) / DEV_COLS)
            dy -= (n_rows - 1) * DEV_DY // 2
            cx = round(dx / G) * G
            cy = round(dy / G) * G
            comp = Component(inst['type'], cx, cy, inst['name'])
            comp.rotation    = 0
            comp.flip_h      = False
            comp.flip_v      = (inst['type'] == 'PMOS')
            comp.value       = inst.get('value', '')
            comp.mos_params  = inst.get('mos_params', {
                'model': '', 'width': '', 'length': '',
                'multiplier': '', 'nf': ''})
            comp.port_direction = inst.get('port_direction', 'input')
            self.components.append(comp)

        self.full_redraw()
        self.zoom_fit()
        self.status_var.set(
            f'Imported {len(instances)} device(s) and '
            f'{len(port_nets_ordered)} port(s) – no routing.')

    def _import_netlist(self, text):
        """Parse SPICE text, auto-place components, route wires, build schematic."""
        instances = _NLPlacer.parse(text)
        if not instances:
            raise ValueError('No recognisable SPICE elements found in the text.')

        placer = _NLPlacer()
        placer.instances = instances
        placer.place()

        if not placer.placed:
            raise ValueError('Placement produced no components.')

        # ── Completeness guard ────────────────────────────────────────────
        # Every parsed instance must end up placed.  If place() missed any,
        # force-place them below the circuit and re-route.
        placed_names = {p.get('name', '').upper() for p in placer.placed}
        unplaced = [inst for inst in placer.instances
                    if inst.get('name', '').upper() not in placed_names
                    and 'x' not in inst]
        if unplaced:
            G     = _NLPlacer.G
            y_bot = max((p.get('y', 0) for p in placer.placed), default=0)
            x_c   = round(sum(p.get('x', 0) for p in placer.placed)
                          / max(len(placer.placed), 1) / G) * G
            for k, inst in enumerate(unplaced):
                col  = k - len(unplaced) // 2
                inst['x']        = x_c + col * 8*G
                inst['y']        = y_bot + 10*G
                inst['flip_h']   = False
                inst['flip_v']   = (inst.get('type') == 'PMOS')
                inst['rotation'] = 0
                if inst not in placer.placed:
                    placer.placed.append(inst)
            # Re-run routing only (placement positions are set above)
            nc      = {n: placer._cls(n) for n in placer._all_nets()}
            pwr_all = {n for n, c in nc.items() if c in ('pwr', 'gnd')}
            Y_VDD   = getattr(placer, '_Y_VDD', 0)
            Y_VSS   = getattr(placer, '_Y_VSS', y_bot + 20*G)
            placer._run_routing(nc, pwr_all, Y_VDD, Y_VSS,
                                getattr(placer, '_n_rail_wires', 0))
            placer._verify()

        self._snapshot()
        self.components.clear()
        self.wires.clear()
        self.junctions.clear()
        self.text_notes.clear()
        self.annotations.clear()
        self.selected_component = None
        self.selected_wire      = None
        self.selected_junction  = None
        self.selected_text_note = None
        self.selected_annotation = None

        # Build Component objects from placed instances
        for inst in placer.placed:
            comp = Component(inst['type'], inst['x'], inst['y'], inst['name'])
            comp.rotation    = inst.get('rotation', 0)
            comp.flip_h      = inst.get('flip_h', False)
            comp.flip_v      = inst.get('flip_v', comp.comp_type == 'PMOS')
            comp.value       = inst.get('value', '')
            comp.mos_params  = inst.get('mos_params', {
                'model': '', 'width': '', 'length': '',
                'multiplier': '', 'nf': ''})
            comp.port_direction = inst.get('port_direction', 'input')
            self.components.append(comp)

        # Build Port components
        for p in placer.ports:
            comp = Component('Port', p['x'], p['y'], p['name'])
            comp.port_direction = p.get('direction', 'input')
            comp.flip_h         = p.get('flip_h', False)
            self.components.append(comp)

        # Build Wire objects
        for x1, y1, x2, y2, net in placer.wire_segs:
            w = Wire(x1, y1, x2, y2)
            w.net_name        = net
            w.net_name_manual = bool(net)
            self.wires.append(w)

        self.full_redraw()
        self.root.after(100, self.zoom_fit)
        n_comp = len([c for c in self.components if c.comp_type != 'Port'])
        n_port = len([c for c in self.components if c.comp_type == 'Port'])
        n_wire = len(self.wires)
        errs   = placer.errors
        if errs:
            summary = f'Imported {n_comp} dev, {n_port} ports, {n_wire} wires. ' \
                      f'WARNINGS ({len(errs)}): ' + ' | '.join(errs[:3])
            if len(errs) > 3:
                summary += f' (+{len(errs)-3} more)'
            self.status_var.set(summary)
            messagebox.showwarning(
                'Netlist Import — Warnings',
                f'{len(errs)} issue(s) found after routing:\n\n' +
                '\n'.join(errs[:20]) +
                (f'\n...and {len(errs)-20} more' if len(errs) > 20 else ''),
                parent=self.root)
        else:
            self.status_var.set(
                f'Imported {n_comp} devices, {n_port} ports, {n_wire} wires — '
                f'no connectivity errors.')

    def load_schematic(self):
        path = filedialog.askopenfilename(
            filetypes=[('Schematic JSON', '*.json'), ('All files', '*.*')],
            title='Open Schematic',
        )
        if not path:
            return
        try:
            with open(path) as f:
                data = json.load(f)
        except Exception as exc:
            messagebox.showerror('Load Error', str(exc))
            return
        self._undo_stack.clear()
        self._redo_stack.clear()
        self.selected_component  = None
        self.selected_wire       = None
        self.selected_junction   = None
        self.selected_text_note  = None
        self.selected_annotation = None
        self._schematic_from_dict(data)
        self._current_file = path
        self._modified = False
        self.root.title(f"Circuit Schematic Editor – {path}")
        self.full_redraw()
        self.clear_properties()
        self.status_var.set(f"Loaded: {path}")
        self.root.after(50, self.zoom_fit)

    # ══════════════════════════════════════════════════════════════ Export ════

    def export_graphic(self):
        """Export schematic graphics to PNG or vector PDF."""
        dlg = tk.Toplevel(self.root)
        dlg.title('Export Graphic')
        dlg.resizable(False, False)
        dlg.transient(self.root)
        dlg.grab_set()

        fmt_var = tk.StringVar(value='png')
        extent_var = tk.StringVar(value='full')
        no_terms_var = tk.BooleanVar(value=False)
        no_inst_labels_var = tk.BooleanVar(value=False)
        no_cell_labels_var = tk.BooleanVar(value=False)
        no_prop_labels_var = tk.BooleanVar(value=False)
        gray_var = tk.BooleanVar(value=False)

        row = 0
        tk.Label(dlg, text='Renderer:', font=('Arial', 10, 'bold')).grid(
            row=row, column=0, sticky=tk.W, padx=10, pady=(10, 4))
        row += 1
        tk.Radiobutton(dlg, text='PIL (preview renderer)',
                       variable=fmt_var, value='png').grid(
            row=row, column=0, sticky=tk.W, padx=20)
        row += 1
        tk.Radiobutton(dlg, text='reportlab (publication-quality)',
                       variable=fmt_var, value='pdf').grid(
            row=row, column=0, sticky=tk.W, padx=20)

        row += 1
        tk.Label(dlg, text='Extent:', font=('Arial', 10, 'bold')).grid(
            row=row, column=0, sticky=tk.W, padx=10, pady=(8, 4))
        row += 1
        tk.Radiobutton(dlg, text='Full schematic extent',
                       variable=extent_var, value='full').grid(
            row=row, column=0, sticky=tk.W, padx=20)
        row += 1
        tk.Radiobutton(dlg, text='Current canvas window extent',
                       variable=extent_var, value='visible').grid(
            row=row, column=0, sticky=tk.W, padx=20)

        row += 1
        tk.Checkbutton(dlg, text='Exclude terminals (squares + labels)',
                       variable=no_terms_var).grid(
            row=row, column=0, sticky=tk.W, padx=10, pady=(8, 0))
        row += 1
        tk.Checkbutton(dlg, text='Exclude instance labels',
                       variable=no_inst_labels_var).grid(
            row=row, column=0, sticky=tk.W, padx=10)
        row += 1
        tk.Checkbutton(dlg, text='Exclude cell name labels',
                       variable=no_cell_labels_var).grid(
            row=row, column=0, sticky=tk.W, padx=10)
        row += 1
        tk.Checkbutton(dlg, text='Exclude property labels',
                       variable=no_prop_labels_var).grid(
            row=row, column=0, sticky=tk.W, padx=10)
        row += 1
        tk.Checkbutton(dlg, text='Gray-scale only',
                       variable=gray_var).grid(
            row=row, column=0, sticky=tk.W, padx=10)

        def _do_export():
            fmt = fmt_var.get()
            visible_only = (extent_var.get() == 'visible')
            exclude_terms = bool(no_terms_var.get())
            exclude_inst_labels = bool(no_inst_labels_var.get())
            exclude_cell_labels = bool(no_cell_labels_var.get())
            exclude_prop_labels = bool(no_prop_labels_var.get())
            grayscale = bool(gray_var.get())

            if fmt == 'png':
                try:
                    from PIL import Image  # noqa
                except ImportError:
                    messagebox.showerror(
                        'Export Graphic',
                        'Pillow is required for PNG export.\n'
                        'Install with: pip install Pillow',
                        parent=dlg)
                    return
                path = filedialog.asksaveasfilename(
                    parent=dlg,
                    defaultextension='.png',
                    filetypes=[('PNG Image', '*.png'), ('All files', '*.*')],
                    title='Export Graphic (PNG)',
                )
                if not path:
                    return
                try:
                    img = self._render_to_pil(
                        visible_only=visible_only,
                        exclude_terminal_squares=exclude_terms,
                        exclude_instance_labels=exclude_inst_labels,
                        exclude_cell_labels=exclude_cell_labels,
                        exclude_property_labels=exclude_prop_labels,
                        grayscale_only=grayscale)
                    img.save(path)
                    self.status_var.set(f'Exported graphic: {path}')
                    dlg.destroy()
                except Exception as exc:
                    messagebox.showerror('Export Graphic', str(exc), parent=dlg)
                return

            path = filedialog.asksaveasfilename(
                parent=dlg,
                defaultextension='.pdf',
                filetypes=[('PDF Document', '*.pdf'), ('All files', '*.*')],
                title='Export Graphic (PDF)',
            )
            if not path:
                return
            try:
                self._render_to_pdf(
                    path,
                    visible_only=visible_only,
                    exclude_terminal_squares=exclude_terms,
                    exclude_instance_labels=exclude_inst_labels,
                    exclude_cell_labels=exclude_cell_labels,
                    exclude_property_labels=exclude_prop_labels,
                    grayscale_only=grayscale)
                png_path = _os.path.splitext(path)[0] + '.png'
                self._render_pdf_to_png(path, png_path, grayscale_only=grayscale)
                exported = [path, png_path]
                self.status_var.set('Exported graphic: ' + ', '.join(exported))
                dlg.destroy()
            except Exception as exc:
                messagebox.showerror('Export Graphic', str(exc), parent=dlg)

        btnf = tk.Frame(dlg)
        btnf.grid(row=row + 1, column=0, sticky=tk.W, padx=10, pady=(10, 10))
        tk.Button(btnf, text='Export', command=_do_export,
                  bg='#C8E6C9', fg='#1B5E20').pack(side=tk.LEFT, padx=(0, 6))
        tk.Button(btnf, text='Cancel', command=dlg.destroy).pack(side=tk.LEFT)
        dlg.bind('<Escape>', lambda e: dlg.destroy())
        dlg.bind('<Return>', lambda e: _do_export())

    def export_png(self):
        """Backward-compatible wrapper for legacy callers."""
        self.export_graphic()

    def _render_to_pil(self, visible_only=False, export_scale=2.0,
                       exclude_terminal_squares=False,
                       exclude_instance_labels=False,
                       exclude_cell_labels=False,
                       exclude_property_labels=False,
                       grayscale_only=False):
        """Render schematic canvas items into a PIL Image without screen capture.

        visible_only=False  →  full schematic extent at export_scale world-units/px
        visible_only=True   →  current viewport contents at 1:1 canvas pixels
        """
        from PIL import Image, ImageDraw, ImageFont

        # Only draw these semantic tags; skip grid, highlights, ghosts, etc.
        KEEP = {'wire', 'wire_label', 'component',
            'junction_auto', 'junction_manual', 'text_note', 'annotation'}

        render_items = []
        for iid in self.canvas.find_all():
            tags = set(self.canvas.gettags(iid))
            if not (tags & KEEP):
                continue
            if exclude_terminal_squares:
                if 'terminal_square' in tags or 'terminal_label' in tags:
                    continue
            if exclude_instance_labels and 'instance_label_export' in tags:
                continue
            if exclude_cell_labels and 'cell_label_export' in tags:
                continue
            if exclude_property_labels and 'property_label_export' in tags:
                continue
            item_type = self.canvas.type(iid)
            coords    = self.canvas.coords(iid)
            if coords:
                render_items.append((iid, item_type, coords))

        # ── Coordinate transform ──────────────────────────────────────────
        if visible_only:
            x_off = self.canvas.canvasx(0)
            y_off = self.canvas.canvasy(0)
            s     = 1.0
            img_w = max(1, self.canvas.winfo_width())
            img_h = max(1, self.canvas.winfo_height())
        else:
            if render_items:
                all_x = [c[i] for _, _, c in render_items
                         for i in range(0, len(c) - 1, 2)]
                all_y = [c[i] for _, _, c in render_items
                         for i in range(1, len(c),     2)]
                pad   = max(20, int(40 * self.zoom))
                x_off = min(all_x) - pad
                y_off = min(all_y) - pad
                s     = export_scale / self.zoom
                img_w = max(1, int((max(all_x) + pad - x_off) * s))
                img_h = max(1, int((max(all_y) + pad - y_off) * s))
            else:
                x_off, y_off, s = 0.0, 0.0, 1.0
                img_w, img_h    = 400, 300

        def px(cx, cy):
            return (cx - x_off) * s, (cy - y_off) * s

        # ── Font helper ───────────────────────────────────────────────────
        _font_cache = {}
        def get_font(font_str):
            key = (font_str, s)
            if key in _font_cache:
                return _font_cache[key]
            parts = font_str.replace('{', '').replace('}', '').split()
            size  = 10
            bold  = False
            for p in parts:
                try:    size = int(p)
                except ValueError:
                    if p.lower() == 'bold':
                        bold = True
            px_size = max(6, int(size * s))
            font    = None
            for fpath in [
                '/Library/Fonts/Arial Bold.ttf'  if bold else '/Library/Fonts/Arial.ttf',
                '/Library/Fonts/Arial.ttf',
                '/System/Library/Fonts/Helvetica.ttc',
                '/System/Library/Fonts/SFNS.ttf',
            ]:
                try:
                    font = ImageFont.truetype(fpath, px_size); break
                except Exception:
                    pass
            if font is None:
                try:    font = ImageFont.load_default(size=px_size)
                except Exception: font = ImageFont.load_default()
            _font_cache[key] = font
            return font

        TK_ANCHOR = {
            'center': 'mm', 'nw': 'lt', 'n': 'mt', 'ne': 'rt',
            'w':      'lm', 'e': 'rm',  'sw': 'lb', 's': 'mb', 'se': 'rb',
        }

        # ── Render ────────────────────────────────────────────────────────
        img  = Image.new('RGB', (img_w, img_h), 'white')
        draw = ImageDraw.Draw(img)

        for iid, itype, coords in render_items:
            try:
                if itype == 'line':
                    fill  = self.canvas.itemcget(iid, 'fill') or 'black'
                    width = max(1, round(float(
                        self.canvas.itemcget(iid, 'width') or 1) * s))
                    pts = [px(coords[i], coords[i+1])
                           for i in range(0, len(coords) - 1, 2)]
                    if len(pts) >= 2:
                        dash_str = self.canvas.itemcget(iid, 'dash')
                        if dash_str:
                            # PIL draw.line has no native dash support; keep solid fallback.
                            pass
                        draw.line(pts, fill=fill, width=width)

                elif itype == 'oval':
                    fill    = self.canvas.itemcget(iid, 'fill')    or None
                    outline = self.canvas.itemcget(iid, 'outline') or 'black'
                    width   = max(1, round(float(
                        self.canvas.itemcget(iid, 'width') or 1) * s))
                    x0, y0 = px(coords[0], coords[1])
                    x1, y1 = px(coords[2], coords[3])
                    draw.ellipse([x0, y0, x1, y1],
                                 fill=fill or None, outline=outline, width=width)

                elif itype == 'rectangle':
                    fill    = self.canvas.itemcget(iid, 'fill')    or None
                    outline = self.canvas.itemcget(iid, 'outline') or 'black'
                    width   = max(1, round(float(
                        self.canvas.itemcget(iid, 'width') or 1) * s))
                    x0, y0 = px(coords[0], coords[1])
                    x1, y1 = px(coords[2], coords[3])
                    draw.rectangle([x0, y0, x1, y1],
                                   fill=fill or None, outline=outline, width=width)

                elif itype == 'polygon':
                    fill    = self.canvas.itemcget(iid, 'fill')    or None
                    outline = self.canvas.itemcget(iid, 'outline') or 'black'
                    width   = max(1, round(float(
                        self.canvas.itemcget(iid, 'width') or 1) * s))
                    pts = [px(coords[i], coords[i+1])
                           for i in range(0, len(coords) - 1, 2)]
                    if len(pts) >= 3:
                        if fill:
                            draw.polygon(pts, fill=fill, outline=outline)
                        else:
                            draw.line(pts + [pts[0]], fill=outline, width=width)

                elif itype == 'text':
                    text = self.canvas.itemcget(iid, 'text')
                    if not text:
                        continue
                    fill      = self.canvas.itemcget(iid, 'fill') or 'black'
                    anchor_tk = self.canvas.itemcget(iid, 'anchor').lower()
                    font_str  = self.canvas.itemcget(iid, 'font')
                    cx, cy    = px(coords[0], coords[1])
                    draw.text((cx, cy), text, fill=fill,
                              font=get_font(font_str),
                              anchor=TK_ANCHOR.get(anchor_tk, 'lm'))
            except Exception:
                pass  # skip any single item that fails

        if grayscale_only:
            img = img.convert('L').convert('RGB')

        return img

    def _render_to_pdf(self, path, visible_only=False,
                       exclude_terminal_squares=False,
                       exclude_instance_labels=False,
                       exclude_cell_labels=False,
                       exclude_property_labels=False,
                       grayscale_only=False,
                       line_cap='square'):
        """Render schematic as vector PDF using reportlab."""
        try:
            import importlib
            _pdf_canvas = importlib.import_module('reportlab.pdfgen.canvas')
            _colors_mod = importlib.import_module('reportlab.lib.colors')
            _pdf_metrics = importlib.import_module('reportlab.pdfbase.pdfmetrics')
            Color = _colors_mod.Color
        except Exception:
            raise RuntimeError(
                'reportlab is required for PDF export.\n'
                'Install with: pip install reportlab')

        KEEP = {'wire', 'wire_label', 'component',
                'junction_auto', 'junction_manual', 'text_note', 'annotation'}

        render_items = []
        for iid in self.canvas.find_all():
            tags = set(self.canvas.gettags(iid))
            if not (tags & KEEP):
                continue
            if exclude_terminal_squares and ('terminal_square' in tags or 'terminal_label' in tags):
                continue
            if exclude_instance_labels and 'instance_label_export' in tags:
                continue
            if exclude_cell_labels and 'cell_label_export' in tags:
                continue
            if exclude_property_labels and 'property_label_export' in tags:
                continue
            item_type = self.canvas.type(iid)
            coords = self.canvas.coords(iid)
            if coords:
                render_items.append((iid, item_type, coords))

        if visible_only:
            x_off = self.canvas.canvasx(0)
            y_off = self.canvas.canvasy(0)
            s = 1.0
            page_w = max(1, self.canvas.winfo_width())
            page_h = max(1, self.canvas.winfo_height())
        else:
            if render_items:
                all_x = [c[i] for _, _, c in render_items for i in range(0, len(c) - 1, 2)]
                all_y = [c[i] for _, _, c in render_items for i in range(1, len(c), 2)]
                pad = max(20, int(40 * self.zoom))
                x_off = min(all_x) - pad
                y_off = min(all_y) - pad
                s = 2.0 / self.zoom
                page_w = max(1, int((max(all_x) + pad - x_off) * s))
                page_h = max(1, int((max(all_y) + pad - y_off) * s))
            else:
                x_off, y_off, s = 0.0, 0.0, 1.0
                page_w, page_h = 400, 300

        def pxy(cx, cy):
            x = (cx - x_off) * s
            y = (cy - y_off) * s
            return x, page_h - y

        def _parse_color(cstr):
            cstr = (cstr or '').strip()
            if not cstr:
                cstr = 'black'
            try:
                r16, g16, b16 = self.root.winfo_rgb(cstr)
                r = r16 / 65535.0
                g = g16 / 65535.0
                b = b16 / 65535.0
            except Exception:
                r = g = b = 0.0
            if grayscale_only:
                y = 0.299 * r + 0.587 * g + 0.114 * b
                r = g = b = y
            return Color(r, g, b)

        c = _pdf_canvas.Canvas(path, pagesize=(page_w, page_h))
        c.setLineCap(2)
        c.setLineJoin(1)

        for iid, itype, coords in render_items:
            try:
                if itype == 'line':
                    stroke = _parse_color(self.canvas.itemcget(iid, 'fill') or 'black')
                    width = max(0.5, float(self.canvas.itemcget(iid, 'width') or 1) * s)
                    dash_str = self.canvas.itemcget(iid, 'dash')
                    c.setStrokeColor(stroke)
                    c.setLineWidth(width)
                    if dash_str:
                        c.setDash(6, 4)
                    else:
                        c.setDash()
                    pts = [pxy(coords[i], coords[i + 1])
                           for i in range(0, len(coords) - 1, 2)]
                    if len(pts) >= 2:
                        p = c.beginPath()
                        p.moveTo(*pts[0])
                        for qx, qy in pts[1:]:
                            p.lineTo(qx, qy)
                        c.drawPath(p, stroke=1, fill=0)
                        arrow = (self.canvas.itemcget(iid, 'arrow') or '').lower()
                        if arrow in ('last', 'both'):
                            (ax0, ay0), (ax1, ay1) = pts[-2], pts[-1]
                            ang = math.atan2(ay1 - ay0, ax1 - ax0)
                            l = 10 * s
                            w = 4 * s
                            bx = ax1 - l * math.cos(ang)
                            by = ay1 - l * math.sin(ang)
                            lx = bx + w * math.cos(ang + math.pi / 2)
                            ly = by + w * math.sin(ang + math.pi / 2)
                            rx = bx + w * math.cos(ang - math.pi / 2)
                            ry = by + w * math.sin(ang - math.pi / 2)
                            c.setFillColor(stroke)
                            c.setStrokeColor(stroke)
                            ap = c.beginPath()
                            ap.moveTo(ax1, ay1)
                            ap.lineTo(lx, ly)
                            ap.lineTo(rx, ry)
                            ap.close()
                            c.drawPath(ap, stroke=0, fill=1)
                        if arrow in ('first', 'both'):
                            (ax1, ay1), (ax0, ay0) = pts[1], pts[0]
                            ang = math.atan2(ay0 - ay1, ax0 - ax1)
                            l = 10 * s
                            w = 4 * s
                            bx = ax0 - l * math.cos(ang)
                            by = ay0 - l * math.sin(ang)
                            lx = bx + w * math.cos(ang + math.pi / 2)
                            ly = by + w * math.sin(ang + math.pi / 2)
                            rx = bx + w * math.cos(ang - math.pi / 2)
                            ry = by + w * math.sin(ang - math.pi / 2)
                            c.setFillColor(stroke)
                            c.setStrokeColor(stroke)
                            ap = c.beginPath()
                            ap.moveTo(ax0, ay0)
                            ap.lineTo(lx, ly)
                            ap.lineTo(rx, ry)
                            ap.close()
                            c.drawPath(ap, stroke=0, fill=1)

                elif itype == 'rectangle':
                    fill_str = self.canvas.itemcget(iid, 'fill')
                    outline_str = self.canvas.itemcget(iid, 'outline') or 'black'
                    x0, y0 = pxy(coords[0], coords[1])
                    x1, y1 = pxy(coords[2], coords[3])
                    left, right = min(x0, x1), max(x0, x1)
                    bot, top = min(y0, y1), max(y0, y1)
                    w = right - left
                    h = top - bot
                    lw = max(0.5, float(self.canvas.itemcget(iid, 'width') or 1) * s)
                    c.setLineWidth(lw)
                    c.setStrokeColor(_parse_color(outline_str))
                    if fill_str:
                        c.setFillColor(_parse_color(fill_str))
                        c.rect(left, bot, w, h, stroke=1, fill=1)
                    else:
                        c.rect(left, bot, w, h, stroke=1, fill=0)

                elif itype == 'oval':
                    fill_str = self.canvas.itemcget(iid, 'fill')
                    outline_str = self.canvas.itemcget(iid, 'outline') or 'black'
                    x0, y0 = pxy(coords[0], coords[1])
                    x1, y1 = pxy(coords[2], coords[3])
                    left, right = min(x0, x1), max(x0, x1)
                    bot, top = min(y0, y1), max(y0, y1)
                    lw = max(0.5, float(self.canvas.itemcget(iid, 'width') or 1) * s)
                    c.setLineWidth(lw)
                    c.setStrokeColor(_parse_color(outline_str))
                    if fill_str:
                        c.setFillColor(_parse_color(fill_str))
                        c.ellipse(left, bot, right, top, stroke=1, fill=1)
                    else:
                        c.ellipse(left, bot, right, top, stroke=1, fill=0)

                elif itype == 'polygon':
                    pts = [pxy(coords[i], coords[i + 1])
                           for i in range(0, len(coords) - 1, 2)]
                    if len(pts) >= 3:
                        outline_str = self.canvas.itemcget(iid, 'outline') or 'black'
                        fill_str = self.canvas.itemcget(iid, 'fill')
                        lw = max(0.5, float(self.canvas.itemcget(iid, 'width') or 1) * s)
                        c.setLineWidth(lw)
                        c.setStrokeColor(_parse_color(outline_str))
                        if len(pts) == 3:
                            c.setLineJoin(0)  # miter join for pointed triangle vertices
                        else:
                            c.setLineJoin(1)
                        if fill_str:
                            c.setFillColor(_parse_color(fill_str))
                        p = c.beginPath()
                        p.moveTo(*pts[0])
                        for qx, qy in pts[1:]:
                            p.lineTo(qx, qy)
                        p.close()
                        c.drawPath(p, stroke=1, fill=1 if fill_str else 0)

                elif itype == 'text':
                    txt = self.canvas.itemcget(iid, 'text')
                    if not txt:
                        continue
                    fill = _parse_color(self.canvas.itemcget(iid, 'fill') or 'black')
                    font_str = self.canvas.itemcget(iid, 'font') or 'Arial 10'
                    anchor_tk = (self.canvas.itemcget(iid, 'anchor') or 'center').lower()
                    parts = font_str.replace('{', '').replace('}', '').split()
                    fsize = 10
                    bold = False
                    for p in parts:
                        try:
                            fsize = int(p)
                        except ValueError:
                            if p.lower() == 'bold':
                                bold = True
                    font_name = 'Helvetica-Bold' if bold else 'Helvetica'
                    font_size = max(6.0, float(fsize) * s)
                    c.setFillColor(fill)
                    c.setFont(font_name, font_size)

                    tx, ty = pxy(coords[0], coords[1])
                    lines = txt.split('\n') if '\n' in txt else [txt]

                    ascent = (_pdf_metrics.getAscent(font_name) / 1000.0) * font_size
                    descent = abs((_pdf_metrics.getDescent(font_name) / 1000.0) * font_size)
                    line_h = max(font_size, font_size * 1.2)
                    total_h = ascent + descent + line_h * (len(lines) - 1)

                    widths = [_pdf_metrics.stringWidth(line, font_name, font_size)
                              for line in lines]
                    max_w = max(widths) if widths else 0.0

                    if anchor_tk in ('nw', 'w', 'sw'):
                        left_x = tx
                    elif anchor_tk in ('n', 'center', 's'):
                        left_x = tx - (max_w / 2.0)
                    else:  # ne, e, se
                        left_x = tx - max_w

                    if anchor_tk in ('nw', 'n', 'ne'):
                        top_y = ty
                    elif anchor_tk in ('w', 'center', 'e'):
                        top_y = ty + (total_h / 2.0)
                    else:  # sw, s, se
                        top_y = ty + total_h

                    for idx, line in enumerate(lines):
                        baseline_y = top_y - ascent - (idx * line_h)
                        c.drawString(left_x, baseline_y, line)
            except Exception:
                pass

        c.showPage()
        c.save()

    def _render_pdf_to_png(self, pdf_path, png_path, grayscale_only=False):
        """Rasterize a PDF into PNG using pypdfium2."""
        try:
            import importlib
            _pdfium = importlib.import_module('pypdfium2')
        except Exception:
            raise RuntimeError(
                'pypdfium2 is required for PDF to PNG conversion.\n'
                'Install with: pip install pypdfium2')

        pdf = _pdfium.PdfDocument(pdf_path)
        if len(pdf) < 1:
            raise RuntimeError('PDF to PNG conversion failed: empty PDF document.')
        page = pdf[0]
        try:
            bitmap = page.render(scale=3.0)
            img = bitmap.to_pil()
        finally:
            try:
                page.close()
            except Exception:
                pass
            try:
                pdf.close()
            except Exception:
                pass

        if grayscale_only:
            img = img.convert('L').convert('RGB')
        img.save(png_path)

    # ══════════════════════════════════════════════════════════════ Clear ════

    def clear_all(self):
        if messagebox.askyesno("Clear All",
                               "Remove all components and wires?"):
            self._snapshot()
            self.canvas.delete("all")
            self.components.clear()
            self.wires.clear()
            self.junctions.clear()
            self.text_notes.clear()
            self.annotations.clear()
            self.selected_component = None
            self.selected_wire      = None
            self.selected_junction  = None
            self.selected_text_note = None
            self.selected_annotation = None
            self.drawing_wire       = False
            self.ghost_items        = []
            self.clear_properties()
            self.draw_grid()
            self.status_var.set("Canvas cleared")


def _smoke_wire_merge_longest_endpoints():
    """Non-GUI smoke test for colinear merge longest-endpoint behavior."""
    helper = object.__new__(CircuitEditor)

    # Horizontal contiguous merge should pick farthest x endpoints.
    wa = Wire(10, 20, 30, 20)
    wb = Wire(30, 20, 70, 20)
    merged_h = CircuitEditor._try_merge_two(helper, wa, wb)
    assert merged_h is not None, "Expected horizontal wires to merge"
    assert (merged_h.x1, merged_h.y1, merged_h.x2, merged_h.y2) == (10, 20, 70, 20), \
        f"Unexpected horizontal merge result: {(merged_h.x1, merged_h.y1, merged_h.x2, merged_h.y2)}"

    # Vertical contiguous merge should pick farthest y endpoints.
    wc = Wire(40, 5, 40, 15)
    wd = Wire(40, 15, 40, 80)
    merged_v = CircuitEditor._try_merge_two(helper, wc, wd)
    assert merged_v is not None, "Expected vertical wires to merge"
    assert (merged_v.x1, merged_v.y1, merged_v.x2, merged_v.y2) == (40, 5, 40, 80), \
        f"Unexpected vertical merge result: {(merged_v.x1, merged_v.y1, merged_v.x2, merged_v.y2)}"

    # Disjoint segments must not merge.
    we = Wire(0, 0, 10, 0)
    wf = Wire(20, 0, 30, 0)
    merged_none = CircuitEditor._try_merge_two(helper, we, wf)
    assert merged_none is None, "Disjoint colinear wires should not merge"

    print("wire_merge_longest_endpoints_smoke: PASS")


def _smoke_wire_move_connectivity_preserved():
    """Non-GUI smoke test for single-wire move connectivity preservation."""
    helper = object.__new__(CircuitEditor)

    class _Status:
        def set(self, _msg):
            return None

    helper.status_var = _Status()
    helper.canvas = None
    helper._snapshot = lambda: None
    helper._propagate_net_names = lambda: None
    helper.full_redraw = lambda: None
    helper.selected_wire = None

    moved = Wire(0, 0, 100, 0)
    t_wire = Wire(50, -40, 50, 0)      # endpoint on moved-wire interior
    branch = Wire(50, 0, 50, 40)       # old-node branch that must stay connected
    ep_wire = Wire(0, -30, 0, 0)       # endpoint on moved-wire endpoint
    ep_cross = Wire(0, -60, 0, 60)     # non-participating crossing through old endpoint
    term_keeper = Component('Port', 70, 0, 'P1')
    term_keeper.terminals = [(70, 0)]  # interior terminal that must stay connected

    helper.wires = [moved, t_wire, branch, ep_wire, ep_cross]
    helper.components = [term_keeper]
    helper._drag_wire = moved
    helper._drag_wire_origin = (moved.x1, moved.y1, moved.x2, moved.y2)
    helper._press_wx = 0
    helper._press_wy = 0

    # Translate moved wire by +20 in y.
    CircuitEditor._commit_wire_drag(helper, 0, 20)

    # Moved wire translated.
    assert (moved.x1, moved.y1, moved.x2, moved.y2) == (0, 20, 100, 20), \
        f"Moved wire not translated correctly: {(moved.x1, moved.y1, moved.x2, moved.y2)}"

    # Interior endpoint retargeted to stay on moved wire.
    assert (t_wire.x2, t_wire.y2) == (50, 20), \
        f"Affected endpoint not retargeted: {(t_wire.x2, t_wire.y2)}"

    # Endpoint-participating wire endpoint retargeted with moved endpoint.
    assert (ep_wire.x2, ep_wire.y2) == (0, 20), \
        f"Endpoint participant not retargeted: {(ep_wire.x2, ep_wire.y2)}"

    # Adjusted orthogonal wires must remain orthogonal (no diagonal mutation).
    assert (t_wire.x1 == t_wire.x2) or (t_wire.y1 == t_wire.y2), \
        "Interior participant became diagonal"
    assert (ep_wire.x1 == ep_wire.x2) or (ep_wire.y1 == ep_wire.y2), \
        "Endpoint participant became diagonal"

    # Bridge for old-node branch exists (old node -> translated node).
    has_old_bridge = any(
        { (w.x1, w.y1), (w.x2, w.y2) } == {(50, 0), (50, 20)}
        for w in helper.wires if w is not moved and w is not t_wire and w is not branch
    )
    assert has_old_bridge, "Missing bridge preserving old-node wire connectivity"

    # Terminal bridge exists (terminal at old interior point remains connected).
    has_term_bridge = any(
        { (w.x1, w.y1), (w.x2, w.y2) } == {(70, 0), (70, 20)}
        for w in helper.wires
    )
    assert has_term_bridge, "Missing bridge preserving terminal connectivity"

    # Bridge for moved-wire endpoint old node exists.
    has_ep_bridge = any(
        { (w.x1, w.y1), (w.x2, w.y2) } == {(0, 0), (0, 20)}
        for w in helper.wires if w is not moved and w is not ep_wire and w is not ep_cross
    )
    assert has_ep_bridge, "Missing bridge preserving endpoint-node connectivity"

    # Critical connection points remain electrically connected.
    assert CircuitEditor._endpoint_is_connected(helper, branch, 50, 0), \
        "Branch endpoint lost connectivity at old node"
    assert CircuitEditor._endpoint_is_connected(helper, t_wire, 50, 20), \
        "Retargeted endpoint not connected to moved net"
    assert CircuitEditor._endpoint_is_connected(helper, ep_wire, 0, 20), \
        "Endpoint participant not connected to moved net"

    print("wire_move_connectivity_smoke: PASS")


def _smoke_wire_cleanup():
    """Non-GUI wire cleanup smoke checks."""
    _smoke_wire_merge_longest_endpoints()
    _smoke_wire_move_connectivity_preserved()
    print("wire_cleanup_smoke: PASS")


def main(filepath=None):
    import sys
    args = sys.argv[1:]
    if '--smoke-wire-cleanup' in args:
        _smoke_wire_cleanup()
        return
    if '--smoke-wire-merge-longest-endpoints' in args:
        _smoke_wire_merge_longest_endpoints()
        return
    if filepath is None and len(args) > 0:
        filepath = args[0]
    root = tk.Tk()
    CircuitEditor(root, filepath=filepath)
    root.mainloop()


if __name__ == "__main__":
    main()