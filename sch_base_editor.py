import tkinter as tk
from tkinter import messagebox, scrolledtext, filedialog
import math
import json
import re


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
        self.param_display = {}   # key → bool; which params to show on schematic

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
        c.param_display  = dict(self.param_display)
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

    def midpoint(self):
        return (self.x1 + self.x2) / 2, (self.y1 + self.y2) / 2

    def clone(self):
        w = Wire(self.x1, self.y1, self.x2, self.y2)
        w.net_name        = self.net_name
        w.net_name_manual = self.net_name_manual
        return w


class Junction:
    """Manually placed junction dot."""
    def __init__(self, x, y):
        self.x = x
        self.y = y
        self.canvas_item = None
        self.selected    = False

    def clone(self):
        j = Junction(self.x, self.y)
        return j


class TextNote:
    def __init__(self, x, y, text, font_size=10):
        self.x           = x
        self.y           = y
        self.text        = text
        self.font_size   = font_size
        self.canvas_item = None
        self.selected    = False

    def clone(self):
        t = TextNote(self.x, self.y, self.text, self.font_size)
        return t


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
        # Join continuation lines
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
            # Separate net tokens from key=value params
            nets   = [t.upper() for t in toks[1:] if '=' not in t]
            params = {}
            for t in toks[1:]:
                if '=' in t:
                    k, v = t.split('=', 1)
                    params[k.lower()] = v

            if prefix == 'M' and len(nets) >= 4:
                model = nets[4] if len(nets) > 4 else ''
                ml    = model.lower()
                mtype = 'PMOS' if (
                    'pmos' in ml or 'pfet' in ml or 'pch' in ml or
                    (ml and ml.startswith('p') and 'nmos' not in ml)
                ) else 'NMOS'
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
                                  'nets': nets[:2], 'value': value, 'mos_params': {}})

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

    def __init__(self, root):
        self.root = root
        self.root.title("Circuit Schematic Editor")
        self.root.geometry("1200x800")

        self.components  = []
        self.wires       = []
        self.junctions   = []          # manually placed junction dots

        self.selected_component = None
        self.selected_wire      = None
        self.selected_junction  = None
        self.current_tool       = None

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
        self._sel_rect_start    = None # (cx, cy) canvas coords where drag began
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

        # Floating wire copy state (c key on a wire)
        self._copy_wire_in_progress = False
        self._copy_wire_pending     = None  # cloned Wire not yet in self.wires
        self._copy_wire_offsets     = (0, 0, 0, 0)  # (dx1,dy1,dx2,dy2) from cursor

        self.zoom_index = 5
        self.zoom       = self.ZOOM_LEVELS[self.zoom_index]

        self._undo_stack = []
        self._redo_stack = []
        self._current_file = None   # path of the last saved/loaded file

        # Last snapped world position of the cursor (updated in on_motion)
        self._cursor_x = 0
        self._cursor_y = 0

        # Text notes
        self.text_notes          = []
        self.selected_text_note  = None

        # Net hover highlight
        self._net_hover_wire      = None  # wire currently under the cursor
        self._net_hover_items     = []    # canvas item IDs for the glow overlay
        self._net_highlight_enabled = True  # toggled by toolbar button

        # Wire label queue (l key)
        self._label_queue        = []   # list of net-name strings to apply in order
        self._label_dlg          = None # Toplevel dialog, or None
        self._label_dlg_refresh  = None # callable to refresh dialog listbox

        # Set to the component being floated after a duplicate (c key)
        self._copy_in_progress = False

        # Pending settings used when placing a port via the 'p' dialog
        self._pending_port_name      = ''
        self._pending_port_direction = 'input'

        # Port placement queue (p key)
        self._port_queue         = []   # list of port names for batch placement
        self._port_dlg           = None # modeless Toplevel, or None
        self._port_dlg_refresh   = None # callable to refresh dialog listbox

        # Pending orientation used while placing any component (r/h/v keys)
        self._pending_rotation = 0
        self._pending_flip_h   = False
        self._pending_flip_v   = False

        self.setup_ui()
        self.setup_bindings()
        self.select_tool('Select')

    # ═══════════════════════════════════════════════════════════════ UNDO ════

    def _snapshot(self):
        comp_copies = [c.clone() for c in self.components]
        wire_copies = [w.clone() for w in self.wires]
        junc_copies = [j.clone() for j in self.junctions]
        note_copies = [n.clone() for n in self.text_notes]
        self._undo_stack.append((comp_copies, wire_copies, junc_copies, note_copies))
        if len(self._undo_stack) > self.MAX_UNDO:
            self._undo_stack.pop(0)
        self._redo_stack.clear()   # any new action kills the redo history

    def undo(self, event=None):
        if not self._undo_stack:
            return
        # Save current state onto redo stack before restoring
        rc = [c.clone() for c in self.components]
        rw = [w.clone() for w in self.wires]
        rj = [j.clone() for j in self.junctions]
        rn = [n.clone() for n in self.text_notes]
        self._redo_stack.append((rc, rw, rj, rn))
        comp_copies, wire_copies, junc_copies, *rest = self._undo_stack.pop()
        note_copies = rest[0] if rest else []
        self.selected_component  = None
        self.selected_wire       = None
        self.selected_junction   = None
        self.selected_text_note  = None
        self.components = [c.clone() for c in comp_copies]
        self.wires      = [w.clone() for w in wire_copies]
        self.junctions  = [j.clone() for j in junc_copies]
        self.text_notes = [n.clone() for n in note_copies]
        self.full_redraw()
        self.clear_properties()
        self.status_var.set("Undo.")

    def redo(self, event=None):
        if not self._redo_stack:
            return
        # Push current state onto undo stack before restoring
        cc = [c.clone() for c in self.components]
        cw = [w.clone() for w in self.wires]
        cj = [j.clone() for j in self.junctions]
        cn = [n.clone() for n in self.text_notes]
        self._undo_stack.append((cc, cw, cj, cn))
        comp_copies, wire_copies, junc_copies, *rest = self._redo_stack.pop()
        note_copies = rest[0] if rest else []
        self.selected_component  = None
        self.selected_wire       = None
        self.selected_junction   = None
        self.selected_text_note  = None
        self.components = [c.clone() for c in comp_copies]
        self.wires      = [w.clone() for w in wire_copies]
        self.junctions  = [j.clone() for j in junc_copies]
        self.text_notes = [n.clone() for n in note_copies]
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
        tk.Button(toolbar, text="Save As",
                  bg='#BBDEFB', fg='#0D47A1',
                  command=self.save_schematic_as).pack(side=tk.LEFT, padx=2)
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

        tk.Button(toolbar, text="Export PNG",
                  bg='#F3E5F5', fg='#4A148C',
                  command=self.export_png).pack(side=tk.LEFT, padx=2)

        tk.Frame(toolbar, width=2, bg='gray').pack(
            side=tk.LEFT, padx=5, fill=tk.Y)

        self._net_hl_btn_var = tk.StringVar(value='Net Highlight: ON')
        self._net_hl_btn = tk.Button(
            toolbar, textvariable=self._net_hl_btn_var,
            bg='#E1BEE7', fg='#6A1B9A',
            command=self._toggle_net_highlight)
        self._net_hl_btn.pack(side=tk.LEFT, padx=2)

        self.status_var = tk.StringVar(value="Select a tool to begin")
        tk.Label(toolbar, textvariable=self.status_var,
                 bg='#f0f0f0', fg='black', anchor=tk.W,
                 font=('Arial', 9)).pack(side=tk.RIGHT, padx=10)

        # ── Body: left panel | canvas | right panel ───────────────────────
        content = tk.Frame(main_frame)
        content.pack(fill=tk.BOTH, expand=True)

        # ── Left panel: component + tool buttons ──────────────────────────
        left_panel = tk.Frame(content, bg='#e8e8e8', relief=tk.RIDGE, bd=1,
                              width=100)
        left_panel.pack(side=tk.LEFT, fill=tk.Y)
        left_panel.pack_propagate(False)

        tk.Label(left_panel, text="Components", bg='#e8e8e8', fg='black',
                 font=('Arial', 9, 'bold')).pack(pady=(6, 2))

        self.tool_buttons = {}
        for comp in self.COMPONENT_TYPES:
            if comp == 'Port':
                cmd = self.prompt_port_and_place
            else:
                cmd = lambda c=comp: self.select_tool(c)
            btn = tk.Button(left_panel, text=comp, width=9,
                            command=cmd,
                            relief=tk.RAISED, bg='#d4d4d4', fg='black',
                            font=('Arial', 9))
            btn.pack(padx=4, pady=1)
            self.tool_buttons[comp] = btn

        tk.Frame(left_panel, height=2, bg='gray').pack(
            fill=tk.X, padx=4, pady=5)

        tk.Label(left_panel, text="Tools", bg='#e8e8e8', fg='black',
                 font=('Arial', 9, 'bold')).pack(pady=(0, 2))

        tool_cmds = {
            'Wire':     lambda: self.select_tool('Wire'),
            'Select':   lambda: self.select_tool('Select'),
            'Junction': lambda: self.select_tool('Junction'),
            'Text':     self.prompt_text_and_place,
        }
        for label, key in [("Wire", 'Wire'), ("Select", 'Select'),
                            ("Junction", 'Junction'), ("Text", 'Text')]:
            btn = tk.Button(left_panel, text=label, width=9,
                            command=tool_cmds[key],
                            relief=tk.RAISED, bg='#d4d4d4', fg='black',
                            font=('Arial', 9))
            btn.pack(padx=4, pady=1)
            self.tool_buttons[key] = btn

        # ── Canvas ────────────────────────────────────────────────────────
        canvas_frame = tk.Frame(content)
        canvas_frame.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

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

        # ── Right panel: properties + keyboard shortcuts ───────────────────
        right_panel = tk.Frame(content, width=220)
        right_panel.pack(side=tk.RIGHT, fill=tk.Y)
        right_panel.pack_propagate(False)

        props_frame = tk.LabelFrame(right_panel, text="Properties",
                                    padx=5, pady=5)
        props_frame.pack(fill=tk.BOTH, expand=True, padx=5, pady=5)
        self.props_content = tk.Frame(props_frame)
        self.props_content.pack(fill=tk.BOTH, expand=True)
        tk.Label(self.props_content,
                 text="Select a component\nto edit properties",
                 fg='gray').pack(pady=20)

        tk.Button(right_panel, text="? Keyboard Shortcuts", width=18,
                  bg='#FFF9C4', fg='#5D4037', font=('Arial', 9),
                  command=self.show_help_dialog).pack(
                      side=tk.BOTTOM, padx=5, pady=6)

        self.draw_grid()

    # ══════════════════════════════════════════════════════════ Bindings ════

    def setup_bindings(self):
        self.canvas.bind("<Button-1>",           self.on_click)
        self.canvas.bind("<B1-Motion>",           self.on_drag_motion)
        self.canvas.bind("<ButtonRelease-1>",     self.on_drag_release)
        self.canvas.bind("<Control-Button-1>",    self.on_ctrl_click_start)
        self.canvas.bind("<Control-B1-Motion>",   self.on_ctrl_drag_motion)
        self.canvas.bind("<Motion>",              self.on_motion)
        self.canvas.bind("<Button-3>",           self.on_right_click)
        self.canvas.bind("<Double-Button-1>",    self.on_double_click)
        self.canvas.bind("<Control-MouseWheel>", self.on_ctrl_mousewheel)
        self.canvas.bind("<MouseWheel>",          self.on_ctrl_mousewheel)  # plain scroll → zoom at cursor
        self.canvas.bind("<Control-Button-4>",   lambda e: self._zoom_at(e, +1))
        self.canvas.bind("<Control-Button-5>",   lambda e: self._zoom_at(e, -1))
        self.canvas.bind("<Button-4>",           lambda e: self._zoom_at(e, +1))  # Linux scroll up
        self.canvas.bind("<Button-5>",           lambda e: self._zoom_at(e, -1))  # Linux scroll down
        self.canvas.bind("<ButtonPress-2>",      self.pan_start)
        self.canvas.bind("<B2-Motion>",          self.pan_move)

        self.root.bind("<s>",      lambda e: self.select_tool('Select'))
        self.root.bind("<w>",      lambda e: self.start_wire_tool())
        self.root.bind("<p>",      lambda e: self.prompt_port_and_place())
        self.root.bind("<period>", lambda e: self.place_junction_at_cursor())
        self.root.bind("<r>",      self.rotate_selected)
        self.root.bind("<v>",      self.flip_vertical_selected)
        self.root.bind("<h>",      self.flip_horizontal_selected)
        self.root.bind("<d>",      self.delete_selected)
        self.root.bind("<Delete>",  self.delete_selected)
        self.root.bind("<c>",      self.duplicate_at_cursor)
        self.root.bind("<m>",      self.start_move)
        self.root.bind("<u>",      self.undo)
        self.root.bind("<U>",      self.redo)
        self.root.bind("<l>",      lambda e: self.label_selected_wire())
        self.root.bind("<t>",      lambda e: self.prompt_text_and_place())
        self.root.bind("<n>",      lambda e: self.prompt_text_and_place())
        self.root.bind("<Escape>", self.cancel_action)
        self.root.bind("<equal>",  lambda e: self.zoom_in())
        self.root.bind("<plus>",   lambda e: self.zoom_in())
        self.root.bind("<minus>",  lambda e: self.zoom_out())
        self.root.bind("<Control-s>",  lambda e: self.save_schematic())
        self.root.bind("<Control-S>",  lambda e: self.save_schematic_as())
        self.root.bind("<Control-o>",  lambda e: self.load_schematic())
        # Arrow key panning
        self.root.bind("<Left>",  lambda e: self.canvas.xview_scroll(-3, 'units'))
        self.root.bind("<Right>", lambda e: self.canvas.xview_scroll( 3, 'units'))
        self.root.bind("<Up>",    lambda e: self.canvas.yview_scroll(-3, 'units'))
        self.root.bind("<Down>",  lambda e: self.canvas.yview_scroll( 3, 'units'))

    # ════════════════════════════════════════════════════════════ Zoom ════

    def zoom_in(self):
        if self.zoom_index < len(self.ZOOM_LEVELS) - 1:
            self.zoom_index += 1
            self._apply_zoom()

    def zoom_out(self):
        if self.zoom_index > 0:
            self.zoom_index -= 1
            self._apply_zoom()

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
        fy = (cy_w * z - vh / 2 - sr_y0) / sr_h
        self.canvas.xview_moveto(max(0.0, min(1.0, fx)))
        self.canvas.yview_moveto(max(0.0, min(1.0, fy)))

    def on_ctrl_mousewheel(self, event):
        if event.delta > 0:
            self._zoom_at(event, +1)
        else:
            self._zoom_at(event, -1)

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
        wy = cy / old_zoom
        # After redraw, scroll so that same world point is under the cursor:
        # canvasx(0) = sr_x0 + f * sr_width
        # We want canvasx(event.x) = wx*new_zoom
        # => canvasx(0) = wx*new_zoom - event.x
        sr_x0 = -1000 * z;  sr_w = 4000 * z
        sr_y0 = -1000 * z;  sr_h = 4000 * z
        fx = (wx * z - event.x - sr_x0) / sr_w
        fy = (wy * z - event.y - sr_y0) / sr_h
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
        self._propagate_net_names()
        self._merge_colinear_wires()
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

    # ═══════════════════════════════════════════════════════════════ Pan ════

    def pan_start(self, event):
        self.canvas.scan_mark(event.x, event.y)

    def pan_move(self, event):
        self.canvas.scan_dragto(event.x, event.y, gain=1)

    # ══════════════════════════════════════════════════════════════ Grid ════

    def draw_grid(self):
        self.canvas.delete("grid")
        z, g = self.zoom, self.GRID_SIZE
        x0, y0, x1, y1 = -1000, -1000, 3000, 3000
        ix = int(x0 / g) * g
        while ix <= x1:
            col = '#c8c8c8' if (ix // g) % 5 == 0 else '#e8e8e8'
            self.canvas.create_line(ix*z, y0*z, ix*z, y1*z,
                                    fill=col, tags="grid")
            ix += g
        iy = int(y0 / g) * g
        while iy <= y1:
            col = '#c8c8c8' if (iy // g) % 5 == 0 else '#e8e8e8'
            self.canvas.create_line(x0*z, iy*z, x1*z, iy*z,
                                    fill=col, tags="grid")
            iy += g
        self.canvas.tag_lower("grid")

    # ══════════════════════════════════════════════ Coordinate helpers ════

    def snap(self, x, y):
        g = self.GRID_SIZE / 2
        return round(x / g) * g, round(y / g) * g

    def event_world_snapped(self, event):
        cx = self.canvas.canvasx(event.x)
        cy = self.canvas.canvasy(event.y)
        return self.snap(cx / self.zoom, cy / self.zoom)

    def w2c(self, wx, wy):
        return wx * self.zoom, wy * self.zoom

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
        # Always record press position for drag detection
        self._press_cx         = self.canvas.canvasx(event.x)
        self._press_cy         = self.canvas.canvasy(event.y)
        self._drag_comp        = None
        self._drag_active      = False
        self._drag_comp_connect = bool(event.state & 0x1)  # Shift held

        x, y = self.event_world_snapped(event)
        # Don't clobber the m-key wire-move anchor – _commit_wire_drag needs it
        if not self._wire_moving:
            self._press_wx, self._press_wy = x, y

        # If a multi-selection exists and the click lands inside its bbox,
        # arm the group drag without deselecting (tag bindings will also fire
        # but are guarded to preserve the selection).
        if (self._multi_sel_comps or self._multi_sel_wires or self._multi_sel_notes) and \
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
            self._snapshot()
            self.selected_component.x = x
            self.selected_component.y = y
            self.moving = False
            self._copy_in_progress = False
            self._clear_ghost()
            self.redraw_component(self.selected_component)
            self.draw_auto_junctions()
            self.status_var.set(
                f"Placed {self.selected_component.instance_name}")
            return

        if self.current_tool == 'Wire':
            self.handle_wire_click(x, y)
        elif self.current_tool == 'Junction':
            self.place_junction(x, y)
        elif self.current_tool == 'Text':
            self.place_text_note(x, y)
        elif self.current_tool == 'Select':
            self.handle_select_click(
                self.canvas.canvasx(event.x),
                self.canvas.canvasy(event.y))
        elif self.current_tool in self.COMPONENT_TYPES:
            self.place_component(self.current_tool, x, y)

    def on_motion(self, event):
        x, y = self.event_world_snapped(event)
        self._cursor_x, self._cursor_y = x, y
        self.status_var.set(
            f"Tool: {self.current_tool or 'None'}  |  ({x}, {y})")

        # Net hover highlight – find which wire (if any) is under the cursor
        if self._net_highlight_enabled:
            cx_raw = self.canvas.canvasx(event.x)
            cy_raw = self.canvas.canvasy(event.y)
            hovered_wire = None
            for w in self.wires:
                if self._hit_wire(w, cx_raw, cy_raw, thr=8):
                    hovered_wire = w
                    break
            if hovered_wire is not self._net_hover_wire:
                if hovered_wire:
                    self._apply_net_highlight(hovered_wire)
                else:
                    self._clear_net_highlight()
        elif self._net_hover_wire is not None:
            self._clear_net_highlight()

        if self.current_tool in self.COMPONENT_TYPES and not self.moving:
            kw = dict(rotation=self._pending_rotation,
                      flip_h=self._pending_flip_h,
                      flip_v=self._pending_flip_v)
            if self.current_tool == 'Port':
                kw['port_direction'] = self._pending_port_direction
            self._draw_ghost(self.current_tool, x, y, **kw)

        if self.current_tool == 'Junction':
            self._draw_junction_ghost(x, y)

        if self.current_tool == 'Text' and self._pending_text_content:
            self._draw_text_ghost(x, y)

        if self.moving and self.selected_component:
            c = self.selected_component
            self._draw_ghost(c.comp_type, x, y,
                             rotation=c.rotation,
                             flip_h=c.flip_h, flip_v=c.flip_v,
                             port_direction=c.port_direction)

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
                fx * z, fy * z, mx * z, my * z,
                fill='#4444cc', width=max(1, 2 * z), dash=(4, 4),
                tags='stretch_ghost')
            self._stretch_ghost.append(itm)

        # Floating wire copy ghost
        if self._copy_wire_in_progress and self._copy_wire_pending is not None:
            self._clear_ghost()
            dx1, dy1, dx2, dy2 = self._copy_wire_offsets
            lx1, ly1 = x + dx1, y + dy1
            lx2, ly2 = x + dx2, y + dy2
            cx1, cy1 = lx1 * self.zoom, ly1 * self.zoom
            cx2, cy2 = lx2 * self.zoom, ly2 * self.zoom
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
            x, y = self.snap(cx / self.zoom, cy / self.zoom)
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
            x, y = self.snap(cx / self.zoom, cy / self.zoom)
            self._draw_wire_drag_ghost(x, y)
            return

        # Wire endpoint stretch – draw ghost directly
        if self._stretch_wire is not None:
            if not self._stretch_active:
                dist = math.hypot(cx - self._press_cx, cy - self._press_cy)
                if dist < 6:
                    return
                self._stretch_active = True
            x, y = self.snap(cx / self.zoom, cy / self.zoom)
            self._clear_stretch_ghost()
            w = self._stretch_wire
            z = self.zoom
            fx, fy = (w.x2, w.y2) if self._stretch_endpt == 1 else (w.x1, w.y1)
            itm = self.canvas.create_line(
                fx * z, fy * z, x * z, y * z,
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
            x, y = self.snap(cx / self.zoom, cy / self.zoom)
            note = self._drag_text_note
            nx = note.x + (x - self._press_wx)
            ny = note.y + (y - self._press_wy)
            self._clear_ghost()
            z  = self.zoom
            fs = max(7, int(note.font_size * z))
            itm = self.canvas.create_text(
                nx * z, ny * z, text=note.text,
                font=('Arial', fs), fill='#4444cc', anchor=tk.W,
                tags='ghost')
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

    def _update_multi_sel_status(self):
        """Refresh the status bar and properties panel after any multi-sel change."""
        n = len(self._multi_sel_comps) + len(self._multi_sel_wires) + len(self._multi_sel_notes)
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
            self._cursor_x * self.zoom, self._cursor_y * self.zoom)
        x1c, y1c = end
        self._sel_rect_start = None
        self._sel_rect_end   = None
        additive = self._sel_rect_additive
        self._sel_rect_additive = False
        rx0 = min(x0c, x1c) / self.zoom
        rx1 = max(x0c, x1c) / self.zoom
        ry0 = min(y0c, y1c) / self.zoom
        ry1 = max(y0c, y1c) / self.zoom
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
        n = len(self._multi_sel_comps) + len(self._multi_sel_wires) + len(self._multi_sel_notes)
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
        self._multi_sel_comps.clear()
        self._multi_sel_wires.clear()
        self._multi_sel_notes.clear()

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
            items = self._render(tmp, color='#4444cc', ghost=True)
            self._multi_ghost_items.extend(items)
        z = self.zoom
        for w in self._multi_sel_wires:
            x1c = (w.x1 + dx) * z;  y1c = (w.y1 + dy) * z
            x2c = (w.x2 + dx) * z;  y2c = (w.y2 + dy) * z
            itm = self.canvas.create_line(
                x1c, y1c, x2c, y2c,
                fill='#4444cc', width=max(1, 2 * z),
                dash=(4, 4), tags='multi_ghost')
            self._multi_ghost_items.append(itm)
        for note in self._multi_sel_notes:
            fs = max(7, int(note.font_size * z))
            itm = self.canvas.create_text(
                (note.x + dx) * z, (note.y + dy) * z,
                text=note.text, font=('Arial', fs),
                fill='#4444cc', anchor=tk.W, tags='multi_ghost')
            self._multi_ghost_items.append(itm)

    def _commit_multi_move(self, x, y):
        dx = x - self._multi_move_anchor[0]
        dy = y - self._multi_move_anchor[1]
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
        self._multi_moving      = False
        self._multi_move_anchor = None
        self._clear_multi_ghosts()
        # Clear selected flags before redraw so highlights are removed
        for comp in self._multi_sel_comps:
            comp.selected = False
        for wire in self._multi_sel_wires:
            wire.selected = False
        for note in self._multi_sel_notes:
            note.selected = False
        self._multi_sel_comps.clear()
        self._multi_sel_wires.clear()
        self._multi_sel_notes.clear()
        self.full_redraw()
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
        # Finalise rubber-band selection if one was in progress
        if self._sel_rect_start is not None or self._sel_rect_item is not None:
            self._finish_rect_selection()

    def on_right_click(self, event):
        if self._copy_in_progress and self.selected_component:
            # Place the copy at the current cursor position
            x, y = self._cursor_x, self._cursor_y
            self._snapshot()
            self.selected_component.x = x
            self.selected_component.y = y
            self.moving = False
            self._copy_in_progress = False
            self._clear_ghost()
            self.redraw_component(self.selected_component)
            self.draw_auto_junctions()
            self.status_var.set(
                f"Placed {self.selected_component.instance_name}")
        else:
            self.cancel_action()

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
                self.edit_component_dialog(comp)
                return
        for wire in self.wires:
            if self._hit_wire(wire, cx, cy):
                self.edit_wire_dialog(wire)
                return

    def cancel_action(self, event=None):
        self._clear_ghost()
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
            self._multi_moving      = False
            self._multi_move_anchor = None
            self._multi_drag_active = False
            self._multi_drag_anchor = None
            self._deselect_multi()
            self.status_var.set("Multi-move cancelled.")
            return
        if self._sel_rect_start is not None or self._sel_rect_item is not None:
            if self._sel_rect_item:
                self.canvas.delete(self._sel_rect_item)
                self._sel_rect_item = None
            self._sel_rect_start = None
            self._sel_rect_end   = None
            self._deselect_multi()
            return
        if self._multi_sel_comps or self._multi_sel_wires:
            self._deselect_multi()
            self.status_var.set("Selection cleared.")
            return
        if self._copy_in_progress and self.selected_component:
            # Remove the uncommitted copy
            comp = self.selected_component
            for item in comp.canvas_items:
                self.canvas.delete(item)
            if comp.text_item:
                self.canvas.delete(comp.text_item)
            if comp in self.components:
                self.components.remove(comp)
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

    def _draw_ghost(self, comp_type, x, y,
                    rotation=0, flip_h=None, flip_v=None,
                    port_direction='input'):
        self._clear_ghost()
        tmp = Component.__new__(Component)
        tmp.comp_type      = comp_type
        tmp.x              = x
        tmp.y              = y
        tmp.instance_name  = ''
        tmp.rotation       = rotation
        tmp.port_direction = port_direction
        tmp.canvas_items   = []
        tmp.text_item      = None
        tmp.selected       = False
        tmp.terminals      = []
        tmp.value          = ''
        tmp.mos_params     = {}

        if flip_h is not None:
            tmp.flip_h = flip_h
        else:
            tmp.flip_h = False

        if flip_v is not None:
            tmp.flip_v = flip_v
        else:
            tmp.flip_v = (comp_type == 'PMOS')

        self._render(tmp, color='#4444cc', ghost=True)

    def _draw_junction_ghost(self, x, y):
        """Draw a semi-transparent preview dot for junction placement."""
        self._clear_ghost()
        z = self.zoom
        r = 5 * z
        cx, cy = x * z, y * z
        itm = self.canvas.create_oval(
            cx - r, cy - r, cx + r, cy + r,
            fill='#4444cc', outline='#4444cc',
            stipple='gray50', tags='ghost')
        self.ghost_items.append(itm)

    def _draw_text_ghost(self, x, y):
        """Draw a ghost of the pending text note at cursor position."""
        self._clear_ghost()
        if not self._pending_text_content:
            return
        z = self.zoom
        fs = max(7, int(10 * z))
        itm = self.canvas.create_text(
            x * z, y * z,
            text=self._pending_text_content,
            font=('Arial', fs), fill='#4444cc', anchor=tk.W,
            tags='ghost')
        self.ghost_items.append(itm)

    # ══════════════════════════════════════════════════════ Core renderer ════

    def _render(self, comp, color='black', ghost=False):
        items = []
        z = self.zoom

        def tp(lx, ly):
            wx, wy = comp.transform_point(lx, ly)
            return wx * z, wy * z

        def line(*local_pts, w=2):
            coords = []
            for lx, ly in local_pts:
                coords.extend(tp(lx, ly))
            itm = self.canvas.create_line(
                *coords, fill=color,
                width=max(1, w * z), tags='component')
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
            cx, cy = world_x * z, world_y * z
            r = 3 * z
            itm = self.canvas.create_rectangle(
                cx - r, cy - r, cx + r, cy + r,
                fill=color, outline=color, tags='component')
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
            fill_c    = '' if ghost else self.PORT_COLORS.get(direction, '#d0e8ff')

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
                    fill=badge_color,
                    anchor=tk.CENTER,
                    tags='component')
                items.append(itm)

                lbl_color = self.PORT_LABEL_COLORS.get(direction, '#005500')
                itm = self.canvas.create_text(
                    lbl_x, lbl_y,
                    text=comp.instance_name,
                    font=('Arial', max(8, int(10 * z)), 'bold'),
                    fill=lbl_color,
                    anchor=lbl_anchor,
                    tags='component')
                items.append(itm)
                comp.text_item = itm

        # ── Terminal dots ──────────────────────────────────────────────────
        for wx, wy in comp.terminals:
            term_dot(wx, wy)

        # ── Instance name label for non-Port components ────────────────────
        if comp.instance_name and not ghost and ct != 'Port':
            lbl_x_off = 24 if ct in ('VSource', 'ISource', 'Diode', 'Capacitor') else 14
            tx, ty = tp(lbl_x_off, -22)
            name_anchor = tk.E if comp.flip_h else tk.W
            t_item = self.canvas.create_text(
                tx, ty,
                text=comp.instance_name,
                font=('Arial', max(7, int(9 * z)), 'bold'),
                fill='#0000aa', anchor=name_anchor, tags='component')
            items.append(t_item)
            comp.text_item = t_item

        # ── Displayed parameters ───────────────────────────────────────────
        if not ghost and ct != 'Port' and comp.param_display:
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
                        itm = self.canvas.create_text(
                            ptx, pty, text=val_str,
                            font=('Arial', max(6, int(8 * z))),
                            fill='#006600', anchor=param_anchor,
                            tags='component')
                        items.append(itm)
                        py += 14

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

        color = '#cc0000' if comp.selected else 'black'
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
        cx, cy = junc.x * z, junc.y * z
        color = '#cc0000' if junc.selected else 'black'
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
        color = '#cf00ff' if wire.selected else 'black'
        wire.canvas_item = self.canvas.create_line(
            wire.x1 * z, wire.y1 * z,
            wire.x2 * z, wire.y2 * z,
            fill=color, width=max(1, 2 * z), tags='wire')

        if wire.net_name and wire.net_name_manual:
            mx, my = wire.midpoint()
            is_vert = (wire.x1 == wire.x2)
            lx = mx * z + (8 * z if is_vert else 0)
            ly = my * z + (0        if is_vert else -8 * z)
            wire.label_item = self.canvas.create_text(
                lx, ly,
                text=wire.net_name,
                angle=(90 if is_vert else 0),
                font=('Arial', max(6, int(8 * z))),
                fill='#006600', tags='wire_label')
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

        # Collect all endpoints and count how many wire ends land on each point
        endpoint_count: dict = {}
        for wire in self.wires:
            for pt in ((wire.x1, wire.y1), (wire.x2, wire.y2)):
                endpoint_count[pt] = endpoint_count.get(pt, 0) + 1

        all_endpoints = set(endpoint_count)

        junction_points = set()

        # Case 1: endpoint on another wire's interior
        for pt in all_endpoints:
            px, py = pt
            for wire in self.wires:
                if self._point_on_segment_interior(px, py, wire):
                    junction_points.add(pt)
                    break

        # Case 2: three or more wire ends share the same point
        for pt, count in endpoint_count.items():
            if count >= 3:
                junction_points.add(pt)

        for (x, y) in junction_points:
            r = 5 * z
            self.canvas.create_oval(
                x*z - r, y*z - r, x*z + r, y*z + r,
                fill='black', outline='black', tags='junction_auto')

    # ══════════════════════════════════════════════════════ Hit testing ════

    def _hit_component(self, comp, cx, cy):
        return math.hypot(cx - comp.x * self.zoom,
                          cy - comp.y * self.zoom) < 42 * self.zoom

    def _hit_wire(self, wire, cx, cy, thr=6):
        z  = self.zoom
        x1, y1 = wire.x1 * z, wire.y1 * z
        x2, y2 = wire.x2 * z, wire.y2 * z
        dx, dy = x2 - x1, y2 - y1
        lsq = dx*dx + dy*dy
        if lsq == 0:
            return math.hypot(cx - x1, cy - y1) < thr
        t = max(0.0, min(1.0, ((cx-x1)*dx + (cy-y1)*dy) / lsq))
        return math.hypot(cx - (x1+t*dx), cy - (y1+t*dy)) < thr

    def _hit_junction(self, junc, cx, cy):
        r = 7 * self.zoom
        return math.hypot(cx - junc.x * self.zoom,
                          cy - junc.y * self.zoom) < r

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
                w.x1 * z, w.y1 * z, w.x2 * z, w.y2 * z,
                fill='#cc66ff', width=glow_w,
                capstyle='round', stipple='gray50', tags='net_highlight')
            self._net_hover_items.append(itm)
            if w.canvas_item:
                self.canvas.tag_lower(itm, w.canvas_item)

        # Glow ovals around Port components on this net
        net_pts = set()
        for w in net_wires:
            net_pts.add((w.x1, w.y1))
            net_pts.add((w.x2, w.y2))
        for comp in self.components:
            if comp.comp_type == 'Port':
                for tx, ty in comp.terminals:
                    if (tx, ty) in net_pts or (comp.instance_name and
                            any(w.net_name == comp.instance_name for w in net_wires)):
                        r = 26 * z
                        cx, cy = comp.x * z, comp.y * z
                        itm = self.canvas.create_oval(
                            cx - r, cy - r, cx + r, cy + r,
                            outline='#cc66ff', width=max(2, int(3 * z)),
                            fill='', stipple='gray50', tags='net_highlight')
                        self._net_hover_items.append(itm)
                        if comp.canvas_items:
                            self.canvas.tag_lower(itm, comp.canvas_items[0])
                        break

    def _clear_net_highlight(self):
        for itm in self._net_hover_items:
            self.canvas.delete(itm)
        self._net_hover_items = []
        self._net_hover_wire = None

    # ════════════════════════════════════════════════════ Click handlers ════

    def click_component(self, event, comp):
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
        # Ctrl+click is handled by on_ctrl_click_start at canvas level.
        if event.state & 0x4:  # Control held
            return
        # If a label queue is active, consume the first name and apply it.
        if self._label_queue:
            name = self._label_queue.pop(0)
            self._snapshot()
            wire.net_name        = name
            wire.net_name_manual = True
            self.full_redraw()
            self.selected_wire = wire
            self.show_wire_properties(wire)
            if self._label_dlg_refresh:
                try:
                    self._label_dlg_refresh()
                except tk.TclError:
                    self._label_dlg = None
                    self._label_dlg_refresh = None
            self.status_var.set(
                f"Applied '{name}'." +
                (f"  Next: '{self._label_queue[0]}'" if self._label_queue else "  Queue empty."))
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
            ep1 = math.hypot(cx - wire.x1 * z, cy - wire.y1 * z)
            ep2 = math.hypot(cx - wire.x2 * z, cy - wire.y2 * z)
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
        cx, cy = note.x * z, note.y * z
        color = '#cc0000' if note.selected else '#333333'
        fs = max(7, int(note.font_size * z))
        note.canvas_item = self.canvas.create_text(
            cx, cy, text=note.text,
            font=('Arial', fs),
            fill=color, anchor=tk.W,
            tags='text_note')

    def show_help_dialog(self):
        """Open a non-modal window listing all keyboard shortcuts."""
        dlg = tk.Toplevel(self.root)
        dlg.title('Keyboard Shortcuts')
        dlg.resizable(False, False)
        dlg.transient(self.root)

        shortcuts = [
            ('s',           'Select mode'),
            ('w',           'Draw wire  (on wire: start from it)'),
            ('t / n',       'Text note dialog + ghost place'),
            ('p',           'Port placement dialog'),
            ('.',           'Place junction dot'),
            ('r',           'Rotate 90°'),
            ('v',           'Flip vertical'),
            ('h',           'Flip horizontal'),
            ('d / Del',     'Delete selected'),
            ('c',           'Duplicate (floating copy)'),
            ('m',           'Move selected'),
            ('l',           'Label wire (queue dialog)'),
            ('u',           'Undo'),
            ('U',           'Redo'),
            ('Double-click','End wire chain / Edit component'),
            ('Esc',         'Cancel current action'),
            ('',            ''),
            ('Ctrl+S',      'Save'),
            ('Ctrl+Shift+S','Save As'),
            ('Ctrl+O',      'Open'),
            ('',            ''),
            ('+  /  =',     'Zoom in'),
            ('-',           'Zoom out'),
            ('Scroll wheel','Zoom at cursor'),
            ('Middle drag', 'Pan canvas'),
            ('Arrow keys',  'Pan canvas'),
        ]

        frm = tk.Frame(dlg, padx=12, pady=10)
        frm.pack(fill=tk.BOTH, expand=True)
        for key, desc in shortcuts:
            if key == '':
                tk.Frame(frm, height=1, bg='#cccccc').pack(fill=tk.X, pady=3)
                continue
            row = tk.Frame(frm)
            row.pack(fill=tk.X, pady=1)
            tk.Label(row, text=key, width=18, anchor=tk.E,
                     font=('Courier', 9, 'bold'), fg='#1a237e').pack(side=tk.LEFT)
            tk.Label(row, text='  '+desc, anchor=tk.W,
                     font=('Arial', 9)).pack(side=tk.LEFT)

        tk.Button(dlg, text='Close', command=dlg.destroy,
                  bg='#e0e0e0').pack(pady=(0, 8))
        dlg.bind('<Escape>', lambda e: dlg.destroy())

    def prompt_text_and_place(self, event=None):
        """Open a dialog for text entry, then enter float/ghost placement mode."""
        dlg = tk.Toplevel(self.root)
        dlg.title('Text Note')
        dlg.resizable(False, False)
        dlg.transient(self.root)
        dlg.grab_set()

        tk.Label(dlg, text='Note text:', font=('Arial', 10)).pack(
            padx=10, pady=(10, 2), anchor=tk.W)
        entry_var = tk.StringVar()
        entry = tk.Entry(dlg, textvariable=entry_var, width=36,
                         font=('Arial', 10))
        entry.pack(padx=10, pady=2, fill=tk.X)
        entry.focus_set()

        btn_frame = tk.Frame(dlg)
        btn_frame.pack(padx=10, pady=(6, 10), fill=tk.X)

        def _ok(evt=None):
            txt = entry_var.get().strip()
            dlg.destroy()
            if txt:
                self._pending_text_content = txt
                self.select_tool('Text')
                self.status_var.set(
                    'Text – move cursor to position, click to place; Esc to cancel')

        def _cancel(evt=None):
            dlg.destroy()

        tk.Button(btn_frame, text='OK', command=_ok,
                  bg='#C8E6C9', fg='#1B5E20').pack(side=tk.LEFT, padx=(0, 4))
        tk.Button(btn_frame, text='Cancel',
                  command=_cancel).pack(side=tk.LEFT)
        entry.bind('<Return>', _ok)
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
        for wire in self.wires:
            if self._hit_wire(wire, cx, cy):
                self.selected_wire = wire
                wire.selected = True
                self.draw_wire(wire)
                self.show_wire_properties(wire)
                # Arm endpoint-stretch or body-drag so mouse drag works immediately
                z    = self.zoom
                ep1  = math.hypot(cx - wire.x1 * z, cy - wire.y1 * z)
                ep2  = math.hypot(cx - wire.x2 * z, cy - wire.y2 * z)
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
        for junc in self.junctions:
            if self._hit_junction(junc, cx, cy):
                self.selected_junction = junc
                junc.selected = True
                self.draw_junction(junc)
                self.status_var.set(
                    f"Junction at ({junc.x}, {junc.y})  –  press D to delete")
                return
        # Hit-test text notes (world coords, 20 px radius)
        wx, wy = cx / self.zoom, cy / self.zoom
        for note in self.text_notes:
            if abs(note.x - wx) < 30 and abs(note.y - wy) < 20:
                self.selected_text_note = note
                note.selected = True
                self.draw_text_note(note)
                self.show_text_note_properties(note)
                self._drag_text_note = note   # enable click+drag to move
                self.status_var.set("Text note selected – drag to move  D=delete")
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
        """If wa and wb are colinear and meet end-to-end, return merged Wire."""
        # Both horizontal (same y)
        if wa.y1 == wa.y2 == wb.y1 == wb.y2:
            y = wa.y1
            if wa.x2 == wb.x1:
                return Wire(wa.x1, y, wb.x2, y)
            if wa.x1 == wb.x2:
                return Wire(wb.x1, y, wa.x2, y)
        # Both vertical (same x)
        if wa.x1 == wa.x2 == wb.x1 == wb.x2:
            x = wa.x1
            if wa.y2 == wb.y1:
                return Wire(x, wa.y1, x, wb.y2)
            if wa.y1 == wb.y2:
                return Wire(x, wb.y1, x, wa.y2)
        return None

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
                ax * z, ay * z, bx * z, by * z,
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
        """Move the wire and add stub wires to maintain connectivity."""
        ox1, oy1, ox2, oy2 = self._drag_wire_origin
        dx = cursor_x - self._press_wx
        dy = cursor_y - self._press_wy
        if dx == 0 and dy == 0:
            return
        self._snapshot()
        wire = self._drag_wire
        need_stub1 = self._point_has_connection(ox1, oy1, wire)
        need_stub2 = self._point_has_connection(ox2, oy2, wire)
        wire.x1 = ox1 + dx;  wire.y1 = oy1 + dy
        wire.x2 = ox2 + dx;  wire.y2 = oy2 + dy
        # Endpoint-to-endpoint stubs: axis-aligned only
        if need_stub1:
            self._add_ortho_stubs(ox1, oy1, wire.x1, wire.y1)
        if need_stub2:
            self._add_ortho_stubs(ox2, oy2, wire.x2, wire.y2)
        # Reconnect wires whose endpoints touched the interior (T-junctions)
        seen = set()
        for w in list(self.wires):
            if w is wire:
                continue
            for ep_idx, (ex, ey) in enumerate([(w.x1, w.y1), (w.x2, w.y2)]):
                key = (ex, ey)
                if key not in seen and \
                        self._point_on_segment_coords(ex, ey, ox1, oy1, ox2, oy2):
                    seen.add(key)
                    tx, ty = ex + dx, ey + dy
                    if dx == 0 or dy == 0:
                        # Pure axis move: slide this wire's endpoint in place
                        if ep_idx == 0:
                            w.x1, w.y1 = tx, ty
                        else:
                            w.x2, w.y2 = tx, ty
                    else:
                        # Diagonal move: add axis-aligned stub wires
                        self._add_ortho_stubs(ex, ey, tx, ty)
        self.selected_wire = None
        wire.selected = False
        # Propagate first so net names are current, then prune leaves within
        # the net, then do a full redraw (which re-propagates and redraws).
        self._propagate_net_names()
        self._prune_net_segment_leaves(wire)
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
        if not xs:
            return None
        pad = self.GRID_SIZE * 3
        return min(xs) - pad, min(ys) - pad, max(xs) + pad, max(ys) + pad

    # ══════════════════════════════════════════════════════ Selection ops ════

    def deselect_all(self):
        self._deselect_multi()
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

    def rotate_selected(self, event=None):
        if self.current_tool in self.COMPONENT_TYPES:
            self._pending_rotation = (self._pending_rotation + 90) % 360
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
        if self.current_tool in self.COMPONENT_TYPES:
            self._pending_flip_v = not self._pending_flip_v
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
        if self.current_tool in self.COMPONENT_TYPES:
            self._pending_flip_h = not self._pending_flip_h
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
        if self._multi_sel_comps or self._multi_sel_wires or self._multi_sel_notes:
            self._snapshot()
            for comp in list(self._multi_sel_comps):
                comp.selected = False
                if comp in self.components:
                    self.components.remove(comp)
            for wire in list(self._multi_sel_wires):
                wire.selected = False
                if wire in self.wires:
                    self.wires.remove(wire)
            for note in list(self._multi_sel_notes):
                note.selected = False
                if note in self.text_notes:
                    self.text_notes.remove(note)
            self._multi_sel_comps.clear()
            self._multi_sel_wires.clear()
            self._multi_sel_notes.clear()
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
        if self.selected_component:
            self._snapshot()
            comp = self.selected_component
            for item in comp.canvas_items:
                self.canvas.delete(item)
            if comp.text_item:
                self.canvas.delete(comp.text_item)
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
            cx, cy = self._cursor_x * self.zoom, self._cursor_y * self.zoom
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

    def duplicate_at_cursor(self, event=None):
        """Duplicate all multi-selected items, or the item under the cursor."""
        g = self.GRID_SIZE

        # Multi-selection duplicate
        if self._multi_sel_comps or self._multi_sel_wires:
            new_comps = []
            new_wires = []
            for comp in self._multi_sel_comps:
                nc = comp.clone()
                nc.instance_name = self.get_next_instance_name(comp.comp_type)
                nc.x = comp.x
                nc.y = comp.y
                self.components.append(nc)
                new_comps.append(nc)
            for wire in self._multi_sel_wires:
                nw = wire.clone()
                self.wires.append(nw)
                new_wires.append(nw)
            # Deselect originals, select copies, enter multi-move
            self._deselect_multi()
            self._multi_sel_comps = new_comps
            self._multi_sel_wires = new_wires
            self._multi_moving      = True
            self._multi_move_anchor = (self._cursor_x, self._cursor_y)
            for nc in new_comps:
                nc.selected = True
            for nw in new_wires:
                nw.selected = True
            self.status_var.set(
                f"{len(new_comps)+len(new_wires)} items duplicated – "
                "move cursor, click to place")
            return

        cx, cy = self._cursor_x * self.zoom, self._cursor_y * self.zoom

        # Try component first
        for comp in reversed(self.components):
            if self._hit_component(comp, cx, cy):
                new_comp = comp.clone()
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
            names = entry_var.get().split()
            if names:
                self._port_queue = names
                self._pending_port_direction = dir_var.get()
                self._pending_port_name = names[0]
                _refresh()
                entry_var.set('')
                self.select_tool('Port')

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

    # ══════════════════════════════════════════════════ Properties panel ════

    def show_properties(self, comp):
        for w in self.props_content.winfo_children():
            w.destroy()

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

        dir_var = None
        if comp.comp_type == 'Port':
            tk.Label(frm, text="Direction:").grid(
                row=row, column=0, sticky=tk.W)
            dir_var = tk.StringVar(value=comp.port_direction)
            dir_menu = tk.OptionMenu(frm, dir_var, 'input', 'output')
            dir_menu.config(width=8)
            dir_menu.grid(row=row, column=1, sticky=tk.EW)
            row += 1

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

        def apply_props(*_):
            if not _snapped[0]:
                self._snapshot()
                _snapped[0] = True
            n = name_var.get().strip()
            if n:
                comp.instance_name = n
            if dir_var is not None:
                comp.port_direction = dir_var.get()
            if val_var is not None:
                comp.value = val_var.get().strip()
            for key, var in mos_vars.items():
                comp.mos_params[key] = var.get().strip()
            for key, bv in display_vars.items():
                comp.param_display[key] = bv.get()
            if comp.comp_type == 'Port':
                self.full_redraw()
            else:
                self.redraw_component(comp)

        # Auto-apply: commit on Return / FocusOut for text entries;
        # immediate trace for menus and checkboxes.
        all_entries = frm.winfo_children()
        for widget in frm.winfo_children():
            if isinstance(widget, tk.Entry):
                widget.bind('<Return>',   apply_props)
                widget.bind('<FocusOut>', apply_props)
        if dir_var is not None:
            dir_var.trace_add('write', apply_props)
        for bv in display_vars.values():
            bv.trace_add('write', apply_props)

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
            names = entry_var.get().split()
            if names:
                self._label_queue = names
                _refresh()
                entry_var.set('')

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

        _snapped = [False]

        def apply_net(*_):
            if not _snapped[0]:
                self._snapshot()
                _snapped[0] = True
            name = net_var.get().strip()
            wire.net_name        = name
            wire.net_name_manual = bool(name)
            self.full_redraw()

        # Auto-apply on Return / FocusOut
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
        tk.Label(frm, text="Text:").grid(row=0, column=0, sticky=tk.W)
        text_var = tk.StringVar(value=note.text)
        tk.Entry(frm, textvariable=text_var, width=16).grid(
            row=0, column=1, sticky=tk.EW)
        tk.Label(frm, text="Font size:").grid(row=1, column=0, sticky=tk.W)
        size_var = tk.StringVar(value=str(note.font_size))
        tk.Entry(frm, textvariable=size_var, width=6).grid(
            row=1, column=1, sticky=tk.W)
        tk.Label(self.props_content,
                 text=f"Pos: ({note.x}, {note.y})",
                 font=('Courier', 8), fg='#444444').pack()

        _snapped = [False]

        def apply_note(*_):
            if not _snapped[0]:
                self._snapshot()
                _snapped[0] = True
            note.text = text_var.get()
            try:
                note.font_size = max(6, int(size_var.get()))
            except ValueError:
                pass
            self.draw_text_note(note)

        for widget in frm.winfo_children():
            if isinstance(widget, tk.Entry):
                widget.bind('<Return>',   apply_note)
                widget.bind('<FocusOut>', apply_note)

    def show_multi_properties(self):
        """Properties panel for a multi-selection. Same-type items are editable."""
        for w in self.props_content.winfo_children():
            w.destroy()

        comps = self._multi_sel_comps
        wires = self._multi_sel_wires
        n = len(comps) + len(wires)

        tk.Label(self.props_content,
                 text=f"{n} items selected",
                 font=('Arial', 11, 'bold')).pack(pady=(5, 2))

        # --- Multiple wires only ---
        if wires and not comps:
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

            for widget in frm.winfo_children():
                if isinstance(widget, tk.Entry):
                    widget.bind('<Return>',   apply_wires)
                    widget.bind('<FocusOut>', apply_wires)
            return

        # --- Mixed comps + wires, or all comps ---
        types = {c.comp_type for c in comps}
        if wires and comps or len(types) > 1:
            type_str = ', '.join(sorted(types)) if types else ''
            if wires:
                type_str += (' + ' if type_str else '') + f'{len(wires)} wire(s)'
            tk.Label(self.props_content,
                     text=f"Types: {type_str}",
                     justify=tk.LEFT, fg='#555555').pack(padx=4, anchor=tk.W)
            tk.Label(self.props_content,
                     text="Select same-type items\nto edit together.",
                     justify=tk.LEFT, fg='#888888',
                     font=('Arial', 8)).pack(padx=4, anchor=tk.W)
            return

        # --- Same-type components ---
        comp_type = next(iter(types))
        tk.Label(self.props_content,
                 text=f"{len(comps)}× {comp_type}",
                 font=('Arial', 10)).pack()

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
            base_h += 30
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

        dir_var = None
        if is_port:
            tk.Label(frm, text="Direction:").grid(
                row=row, column=0, sticky=tk.W, pady=2)
            dir_var = tk.StringVar(value=comp.port_direction)
            dir_menu = tk.OptionMenu(frm, dir_var, 'input', 'output')
            dir_menu.config(width=8)
            dir_menu.grid(row=row, column=1, sticky=tk.EW)
            row += 1

        val_var = None
        if has_value:
            tk.Label(frm, text="Value:").grid(
                row=row, column=0, sticky=tk.W, pady=2)
            val_var = tk.StringVar(value=comp.value)
            tk.Entry(frm, textvariable=val_var).grid(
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
            comp.instance_name = name_var.get().strip() or comp.instance_name
            if dir_var is not None:
                new_dir = dir_var.get()
                comp.port_direction = new_dir
            if val_var is not None:
                comp.value = val_var.get().strip()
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

    def _build_net_map(self):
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
        best, best_d = 'UNCONNECTED', self.GRID_SIZE * 1.5
        for npt, name in net_map.items():
            d = math.hypot(pt[0]-npt[0], pt[1]-npt[1])
            if d < best_d:
                best_d, best = d, name
        return best

    def _mos_param_str(self, comp):
        parts = []
        p = comp.mos_params
        if p.get('model'):
            parts.append(p['model'])
        for key, spice_key in [('width',      'W'),
                                ('length',     'L'),
                                ('multiplier', 'm'),
                                ('nf',         'nf')]:
            if p.get(key):
                parts.append(f"{spice_key}={p[key]}")
        return ' '.join(parts)

    def generate_netlist(self):
        if not self.components:
            messagebox.showinfo("Netlist", "No components in schematic.")
            return
        net_map = self._build_net_map()
        lines   = ["* Netlist generated by Circuit Schematic Editor",
                   "* " + "=" * 52, ""]

        ports = [c for c in self.components if c.comp_type == 'Port']
        if ports:
            lines.append("* Ports:")
            for p in ports:
                lines.append(f"*   {p.instance_name}  ({p.port_direction})")
            lines.append("")

        for comp in self.components:
            if comp.comp_type == 'Port':
                continue
            if not comp.terminals:
                continue

            nets = [self._terminal_net(t, net_map) for t in comp.terminals]
            ct   = comp.comp_type

            if ct in ('Resistor', 'Capacitor', 'Inductor',
                      'VSource', 'ISource', 'Diode'):
                val  = comp.value.strip()
                line = f"{comp.instance_name} {nets[0]} {nets[1]}"
                if val:
                    line += f" {val}"
                lines.append(line)

            elif ct in ('NMOS', 'PMOS'):
                drain, source, gate, body = (nets[0], nets[1],
                                              nets[2], nets[3])
                line = (f"{comp.instance_name} {drain} {gate}"
                        f" {source} {body}")
                tail = self._mos_param_str(comp)
                if tail:
                    line += f" {tail}"
                lines.append(line)

        lines += ["", ".END"]
        netlist_text = "\n".join(lines)

        dlg = tk.Toplevel(self.root)
        dlg.title("Generated Netlist")
        dlg.geometry("640x540")
        tk.Label(dlg, text="SPICE Netlist",
                 font=('Arial', 12, 'bold')).pack(pady=5)
        txt = scrolledtext.ScrolledText(dlg, font=('Courier', 10),
                                         wrap=tk.NONE)
        txt.pack(fill=tk.BOTH, expand=True, padx=10, pady=5)
        txt.insert(tk.END, netlist_text)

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
                }
                for c in self.components
            ],
            'wires': [
                {
                    'x1': w.x1, 'y1': w.y1,
                    'x2': w.x2, 'y2': w.y2,
                    'net_name':        w.net_name,
                    'net_name_manual': w.net_name_manual,
                }
                for w in self.wires
            ],
            'junctions': [
                {'x': j.x, 'y': j.y}
                for j in self.junctions
            ],
            'text_notes': [
                {'x': n.x, 'y': n.y,
                 'text': n.text, 'font_size': n.font_size}
                for n in self.text_notes
            ],
        }

    def _schematic_from_dict(self, data):
        self.components.clear()
        self.wires.clear()
        self.junctions.clear()
        self.text_notes.clear()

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
            self.components.append(c)

        for wd in data.get('wires', []):
            w = Wire(wd['x1'], wd['y1'], wd['x2'], wd['y2'])
            w.net_name = wd.get('net_name', '')
            # Backward compat: old files have no net_name_manual; treat any
            # saved name as manual so nothing is lost on first load.
            w.net_name_manual = wd.get('net_name_manual',
                                       bool(w.net_name))
            self.wires.append(w)

        for jd in data.get('junctions', []):
            self.junctions.append(Junction(jd['x'], jd['y']))

        for nd in data.get('text_notes', []):
            self.text_notes.append(
                TextNote(nd['x'], nd['y'], nd['text'],
                         nd.get('font_size', 10)))

    def _write_file(self, path):
        with open(path, 'w') as f:
            json.dump(self._schematic_to_dict(), f, indent=2)
        self._current_file = path
        self.root.title(f"Circuit Schematic Editor – {path}")
        self.status_var.set(f"Saved: {path}")

    def save_schematic(self):
        if self._current_file:
            self._write_file(self._current_file)
        else:
            self.save_schematic_as()

    def save_schematic_as(self):
        path = filedialog.asksaveasfilename(
            defaultextension='.json',
            filetypes=[('Schematic JSON', '*.json'), ('All files', '*.*')],
            title='Save Schematic',
        )
        if path:
            self._write_file(path)

    def import_netlist_dialog(self):
        """Open a modeless dialog to paste / load a SPICE netlist for auto-placement."""
        dlg = tk.Toplevel(self.root)
        dlg.title('Import SPICE Netlist')
        dlg.geometry('640x520')
        dlg.transient(self.root)

        tk.Label(dlg, text='Paste SPICE netlist or load from file:',
                 font=('Arial', 10, 'bold')).pack(padx=8, pady=(8, 2), anchor=tk.W)
        txt = scrolledtext.ScrolledText(dlg, font=('Courier', 10), height=22)
        txt.pack(fill=tk.BOTH, expand=True, padx=8, pady=4)

        status = tk.Label(dlg, text='', fg='#cc0000', font=('Arial', 9),
                          wraplength=600, justify=tk.LEFT)
        status.pack(anchor=tk.W, padx=8, pady=(0, 2))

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
        self.selected_component = None
        self.selected_wire      = None
        self.selected_junction  = None
        self.selected_text_note = None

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
        self._schematic_from_dict(data)
        self._current_file = path
        self.root.title(f"Circuit Schematic Editor – {path}")
        self.full_redraw()
        self.clear_properties()
        self.status_var.set(f"Loaded: {path}")
        self.root.after(50, self.zoom_fit)

    # ══════════════════════════════════════════════════════════════ Export ════

    def export_png(self):
        """Export the schematic to a PNG by rendering canvas items into PIL."""
        try:
            from PIL import Image  # noqa – just verify Pillow is present
        except ImportError:
            messagebox.showerror('Export PNG',
                'Pillow is required for PNG export.\nInstall with: pip install Pillow')
            return

        choice = messagebox.askyesnocancel(
            'Export PNG',
            'Yes  \u2192  Full schematic extent\n'
            'No   \u2192  Visible window area only\n'
            'Cancel \u2192  Abort')
        if choice is None:
            return

        path = filedialog.asksaveasfilename(
            defaultextension='.png',
            filetypes=[('PNG Image', '*.png'), ('All files', '*.*')],
            title='Export PNG',
        )
        if not path:
            return

        img = self._render_to_pil(visible_only=not choice)
        try:
            img.save(path)
            self.status_var.set(f'Exported PNG: {path}')
        except Exception as exc:
            messagebox.showerror('Export PNG', str(exc))

    def _render_to_pil(self, visible_only=False, export_scale=2.0):
        """Render schematic canvas items into a PIL Image without screen capture.

        visible_only=False  →  full schematic extent at export_scale world-units/px
        visible_only=True   →  current viewport contents at 1:1 canvas pixels
        """
        from PIL import Image, ImageDraw, ImageFont

        # Only draw these semantic tags; skip grid, highlights, ghosts, etc.
        KEEP = {'wire', 'wire_label', 'component',
                'junction_auto', 'junction_manual', 'text_note'}

        render_items = []
        for iid in self.canvas.find_all():
            if not (set(self.canvas.gettags(iid)) & KEEP):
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
                    pts = [px(coords[i], coords[i+1])
                           for i in range(0, len(coords) - 1, 2)]
                    if len(pts) >= 3:
                        draw.polygon(pts, fill=fill or None, outline=outline)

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

        return img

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
            self.selected_component = None
            self.selected_wire      = None
            self.selected_junction  = None
            self.selected_text_note = None
            self.drawing_wire       = False
            self.ghost_items        = []
            self.clear_properties()
            self.draw_grid()
            self.status_var.set("Canvas cleared")


def main():
    root = tk.Tk()
    CircuitEditor(root)
    root.mainloop()


if __name__ == "__main__":
    main()