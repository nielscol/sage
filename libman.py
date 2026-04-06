#!/usr/bin/env python3
"""
Circuit Library Manager GUI
Manages circuit design libraries organized as:
  libs.json  →  library_name: library_path
  <lib_path>/<cell_name>/cells.json
  <lib_path>/<cell_name>/<view_name>/[files, preview.png]
"""

import tkinter as tk
from tkinter import ttk, filedialog, messagebox, simpledialog
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

try:
    from PIL import Image, ImageTk
    PIL_AVAILABLE = True
except ImportError:
    PIL_AVAILABLE = False

# ── Paths ─────────────────────────────────────────────────────────
SCRIPT_DIR = Path(__file__).parent.resolve()
LIBS_JSON = SCRIPT_DIR / "libs.json"
CELL_TYPES_JSON = SCRIPT_DIR / "cell_types.json"
EDITORS_JSON = SCRIPT_DIR / "editors.json"
PORT_PURPOSES_JSON = SCRIPT_DIR / "port_purposes.json"

DEFAULT_CELL_TYPES = {
    "schematic": {"app": "sch",    "default_primary_file": "schematic.json"},
    "symbol":    {"app": "symbol", "default_primary_file": "symbol.json"},
    "netlist":   {"app": "netedit", "default_primary_file": "netlist.json"},
    "layout":    {"app": "",    "default_primary_file": "layout.json"},
    "verilog":   {"app": "",    "default_primary_file": "verilog.v"},
    "spice":     {"app": "",    "default_primary_file": "netlist.sp"},
}

DEFAULT_EDITORS = {
    "sch":    str(SCRIPT_DIR / "sch.py"),
    "symbol": str(SCRIPT_DIR / "symbol.py"),
    "netedit": str(SCRIPT_DIR / "netedit.py"),
}

DEFAULT_EDITORS_JSON = SCRIPT_DIR / "default_editors.json"

# Maps view type  →  default editor alias
DEFAULT_EDITORS_BY_TYPE = {
    "schematic": "sch",
    "symbol":    "symbol",
    "netlist":   "netedit",
    "layout":    "",
    "verilog":   "",
    "spice":     "",
}

# ── JSON helpers ──────────────────────────────────────────────────

def _load_json(path):
    p = Path(path)
    if p.exists():
        with open(p, "r") as f:
            return json.load(f)
    return {}

def _save_json(path, data):
    with open(path, "w") as f:
        json.dump(data, f, indent=2)

def load_libs():
    return _load_json(LIBS_JSON)

def save_libs(data):
    _save_json(LIBS_JSON, data)

def load_editors():
    """Return alias-to-path mapping from editors.json, bootstrapping it if absent."""
    if not EDITORS_JSON.exists():
        _save_json(EDITORS_JSON, DEFAULT_EDITORS)
    data = _load_json(EDITORS_JSON)
    # Ensure built-in aliases are always present
    changed = False
    for alias, path in DEFAULT_EDITORS.items():
        if alias not in data:
            data[alias] = path
            changed = True
    if changed:
        _save_json(EDITORS_JSON, data)
    return data

def alias_for_app(path):
    """Return the alias name for *path* if it matches a known editor, else return *path*."""
    if not path:
        return path
    editors = load_editors()
    try:
        resolved = Path(path).resolve()
        for alias, apath in editors.items():
            if apath and Path(apath).resolve() == resolved:
                return alias
    except Exception:
        pass
    return path

def resolve_app(s):
    """Resolve an editor alias or literal path to an executable/script path.
    If *s* is a key in editors.json the mapped path is returned; otherwise *s* is
    returned unchanged so that full paths stored in cells.json continue to work."""
    if not s:
        return s
    return load_editors().get(s, s)

def load_default_editors_by_type():
    """Return view-type → editor-alias mapping from default_editors.json."""
    if not DEFAULT_EDITORS_JSON.exists():
        _save_json(DEFAULT_EDITORS_JSON, DEFAULT_EDITORS_BY_TYPE)
    data = _load_json(DEFAULT_EDITORS_JSON)
    # Backfill any new types added to the built-in defaults
    changed = False
    for vtype, alias in DEFAULT_EDITORS_BY_TYPE.items():
        if vtype not in data:
            data[vtype] = alias
            changed = True
    if changed:
        _save_json(DEFAULT_EDITORS_JSON, data)
    return data

def load_cell_types():
    if not CELL_TYPES_JSON.exists():
        _save_json(CELL_TYPES_JSON, DEFAULT_CELL_TYPES)
    data = _load_json(CELL_TYPES_JSON)
    if not data:
        return DEFAULT_CELL_TYPES
    # Backfill any fields added to defaults after cell_types.json was first written
    # (e.g. the schematic app path added after initial creation)
    changed = False
    for vtype, defs in DEFAULT_CELL_TYPES.items():
        if vtype not in data:
            data[vtype] = defs
            changed = True
        else:
            for k, v in defs.items():
                # Fill in missing keys, or update an empty app with the default
                if k not in data[vtype] or (k == "app" and not data[vtype][k] and v):
                    data[vtype][k] = v
                    changed = True
    # Normalize any full paths stored in app fields back to their alias names
    editors = load_editors()
    alias_map = {}
    for alias, apath in editors.items():
        if apath:
            try:
                alias_map[Path(apath).resolve()] = alias
            except Exception:
                pass
    for vtype in data:
        app_val = data[vtype].get("app", "")
        if app_val and app_val not in editors:
            try:
                normalized = alias_map.get(Path(app_val).resolve(), app_val)
            except Exception:
                normalized = app_val
            if normalized != app_val:
                data[vtype]["app"] = normalized
                changed = True
    if changed:
        _save_json(CELL_TYPES_JSON, data)
    return data

def load_cell_json(cell_path):
    return _load_json(Path(cell_path) / "cells.json") or {"views": {}}

def save_cell_json(cell_path, data):
    _save_json(Path(cell_path) / "cells.json", data)


_NAT_SPLIT_RE = re.compile(r"(\d+)")


def _natural_sort_key(value):
    """Case-insensitive natural/alphanumeric sort key.

    Examples: item2 < item10, V1 < V2 < V10.
    """
    s = str(value)
    parts = _NAT_SPLIT_RE.split(s)
    key = []
    for part in parts:
        if part.isdigit():
            key.append((0, int(part)))
        else:
            key.append((1, part.casefold()))
    return key

def get_cells(lib_path):
    p = Path(lib_path)
    if not p.exists():
        return []
    return sorted((d.name for d in p.iterdir() if d.is_dir()),
                  key=_natural_sort_key)

def get_views(cell_path):
    data = load_cell_json(cell_path)
    return sorted(data.get("views", {}).keys(), key=_natural_sort_key)


def _iter_schematic_view_files(libs_dict):
    """Yield tuples of (owner_lib, owner_cell, owner_view, schematic_json_path)."""
    cell_types = load_cell_types()
    for owner_lib, lib_path_str in libs_dict.items():
        lib_path = Path(lib_path_str)
        if not lib_path.exists():
            continue
        for owner_cell in get_cells(lib_path):
            cell_path = lib_path / owner_cell
            cell_data = load_cell_json(cell_path)
            views = cell_data.get("views", {})
            for owner_view, vmeta in views.items():
                vtype = (vmeta or {}).get("type", "")
                if str(vtype).strip().lower() != "schematic":
                    continue
                view_dir = cell_path / owner_view
                pfile = (vmeta or {}).get("primary_file", "") or "schematic.json"
                sch_path = view_dir / pfile
                if sch_path.exists():
                    yield owner_lib, owner_cell, owner_view, sch_path


def _find_schematic_libinst_refs(libs_dict, old_lib_name, old_cell_name=None):
    """Find schematic views that reference matching LibInst masters.

    Returns list of dicts with keys:
      owner_lib, owner_cell, owner_view, schematic_path, instance_count
    """
    refs = []
    for owner_lib, owner_cell, owner_view, sch_path in _iter_schematic_view_files(libs_dict):
        try:
            sch_data = _load_json(sch_path)
        except Exception:
            continue
        comps = sch_data.get("components", []) if isinstance(sch_data, dict) else []
        count = 0
        for comp in comps:
            if not isinstance(comp, dict):
                continue
            if comp.get("comp_type") != "LibInst":
                continue
            if comp.get("lib_name") != old_lib_name:
                continue
            if old_cell_name is not None and comp.get("cell_name") != old_cell_name:
                continue
            count += 1
        if count:
            refs.append({
                "owner_lib": owner_lib,
                "owner_cell": owner_cell,
                "owner_view": owner_view,
                "schematic_path": sch_path,
                "instance_count": count,
            })
    return refs


def _apply_schematic_libinst_ref_update(refs, old_lib_name, new_lib_name,
                                        old_cell_name=None, new_cell_name=None):
    """Apply LibInst master updates to schematic files listed in *refs*.

    Returns tuple (updated_files, updated_instances).
    """
    updated_files = 0
    updated_instances = 0
    for ref in refs:
        sch_path = Path(ref["schematic_path"])
        try:
            sch_data = _load_json(sch_path)
        except Exception:
            continue
        if not isinstance(sch_data, dict):
            continue
        comps = sch_data.get("components", [])
        changed = False
        local_count = 0
        for comp in comps:
            if not isinstance(comp, dict):
                continue
            if comp.get("comp_type") != "LibInst":
                continue
            if comp.get("lib_name") != old_lib_name:
                continue
            if old_cell_name is not None and comp.get("cell_name") != old_cell_name:
                continue
            comp["lib_name"] = new_lib_name
            if old_cell_name is not None and new_cell_name is not None:
                comp["cell_name"] = new_cell_name
            changed = True
            local_count += 1
        if changed:
            _save_json(sch_path, sch_data)
            updated_files += 1
            updated_instances += local_count
    return updated_files, updated_instances


def _prompt_update_renamed_master_refs(parent, libs_dict,
                                       old_lib_name, new_lib_name,
                                       old_cell_name=None, new_cell_name=None):
    """Ask user whether to update schematic LibInst references after rename."""
    refs = _find_schematic_libinst_refs(
        libs_dict, old_lib_name=old_lib_name, old_cell_name=old_cell_name)
    if not refs:
        return 0, 0

    target_old = f"{old_lib_name}/{old_cell_name}" if old_cell_name else old_lib_name
    target_new = (
        f"{new_lib_name}/{new_cell_name}"
        if old_cell_name is not None and new_cell_name is not None
        else new_lib_name
    )

    lines = [f"{r['owner_lib']}/{r['owner_cell']}/{r['owner_view']}  ({r['instance_count']} instance(s))"
             for r in refs]
    prompt = (
        f"Found schematic view(s) instantiating '{target_old}'.\n\n"
        f"Rename target:\n  {target_old}  →  {target_new}\n\n"
        f"Update LibInst references in these schematic view(s)?\n\n"
        + "\n".join(lines)
    )
    if not messagebox.askyesno("Update Schematic References", prompt, parent=parent):
        return 0, 0

    return _apply_schematic_libinst_ref_update(
        refs,
        old_lib_name=old_lib_name,
        new_lib_name=new_lib_name,
        old_cell_name=old_cell_name,
        new_cell_name=new_cell_name,
    )


# ═════════════════════════════════════════════════════════════════
#  Main Library Manager Window
# ═════════════════════════════════════════════════════════════════

class LibraryManager(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Circuit Library Manager")
        self.geometry("1150x700")
        self.minsize(900, 580)

        self.selected_lib  = None
        self.selected_cell = None
        self.selected_view = None
        self._preview_img  = None   # keep reference to prevent GC

        self._build_ui()
        self._refresh_libraries()

    # ── UI construction ───────────────────────────────────────────

    def _build_ui(self):
        # ── Top toolbar ──────────────────────────────────────────
        toolbar = tk.Frame(self, bd=1, relief=tk.RAISED, pady=3)
        toolbar.pack(side=tk.TOP, fill=tk.X)

        btn_defs = [
            ("Edit Library Paths",    self._open_lib_path_editor),
            ("Create New Library",    self._create_library),
            ("Create New Cell/View",  self._create_cell_view),
            ("Copy",                  self._copy_selection),
            ("Delete",                self._delete_selection),
            ("Refresh",               self._refresh_libraries),
            ("Port Types",            self._open_port_types_editor),
        ]
        for label, cmd in btn_defs:
            tk.Button(toolbar, text=label, command=cmd, relief=tk.GROOVE,
                      padx=6).pack(side=tk.LEFT, padx=2, pady=1)

        # ── Main content ─────────────────────────────────────────
        content = tk.Frame(self)
        content.pack(fill=tk.BOTH, expand=True, padx=6, pady=4)

        # Three listboxes
        list_pane = tk.Frame(content)
        list_pane.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        self.lib_listbox  = self._make_listbox(list_pane, "Libraries")
        self.cell_listbox = self._make_listbox(list_pane, "Cells")
        self.view_listbox = self._make_listbox(list_pane, "Cell Views")

        self.lib_listbox.bind("<<ListboxSelect>>", self._on_lib_select)
        self.lib_listbox.bind("<Button-3>",         self._lib_ctx)
        self.cell_listbox.bind("<<ListboxSelect>>", self._on_cell_select)
        self.cell_listbox.bind("<Button-3>",         self._cell_ctx)
        self.view_listbox.bind("<<ListboxSelect>>", self._on_view_select)
        self.view_listbox.bind("<Double-Button-1>", self._open_cell_view)
        self.view_listbox.bind("<Button-3>",         self._view_ctx)

        # Preview panel
        preview_frame = tk.LabelFrame(content, text="Preview", width=270)
        preview_frame.pack(side=tk.RIGHT, fill=tk.Y, padx=(6, 0))
        preview_frame.pack_propagate(False)

        self.preview_label = tk.Label(
            preview_frame, text="No preview", bg="#2a2a2a", fg="#aaaaaa",
            wraplength=248, justify=tk.CENTER)
        self.preview_label.pack(fill=tk.BOTH, expand=True, padx=4, pady=(4, 2))

        # Properties sub-frame (editable cells.json view fields)
        self._props_frame = tk.LabelFrame(preview_frame, text="Properties", padx=6, pady=4)
        self._props_frame.pack(fill=tk.X, padx=4, pady=(0, 4))

        self._prop_vars: dict = {}
        prop_fields = [("type", "Type:"), ("app", "App:"), ("primary_file", "Primary File:")]
        for row_i, (key, label) in enumerate(prop_fields):
            tk.Label(self._props_frame, text=label, anchor=tk.W).grid(
                row=row_i, column=0, sticky=tk.W, pady=1)
            var = tk.StringVar()
            entry = tk.Entry(self._props_frame, textvariable=var, width=18)
            entry.grid(row=row_i, column=1, sticky=tk.EW, pady=1)
            self._prop_vars[key] = var
        self._props_frame.columnconfigure(1, weight=1)

        self._save_props_btn = tk.Button(
            self._props_frame, text="Save", command=self._save_view_props,
            bg="#4a8a4a", fg="black", padx=4)
        self._save_props_btn.grid(row=len(prop_fields), column=0, columnspan=2,
                                   pady=(4, 0))
        self._set_props_state(tk.DISABLED)

        # Status bar
        self.status_var = tk.StringVar(value="Ready")
        tk.Label(self, textvariable=self.status_var, anchor=tk.W,
                 relief=tk.SUNKEN, bd=1, padx=4
                 ).pack(side=tk.BOTTOM, fill=tk.X)

    @staticmethod
    def _make_listbox(parent, title):
        """Create a labelled, double-scrollbar listbox inside *parent*."""
        lf = tk.LabelFrame(parent, text=title)
        lf.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=2)

        sb_y = tk.Scrollbar(lf, orient=tk.VERTICAL)
        sb_x = tk.Scrollbar(lf, orient=tk.HORIZONTAL)
        lb = tk.Listbox(lf, selectmode=tk.SINGLE,
                        yscrollcommand=sb_y.set, xscrollcommand=sb_x.set,
                        exportselection=False, activestyle="dotbox")
        sb_y.config(command=lb.yview)
        sb_x.config(command=lb.xview)
        sb_y.pack(side=tk.RIGHT, fill=tk.Y)
        sb_x.pack(side=tk.BOTTOM, fill=tk.X)
        lb.pack(fill=tk.BOTH, expand=True)
        return lb

    # ── Data helpers ──────────────────────────────────────────────

    def _set_status(self, msg):
        self.status_var.set(msg)

    def _current_lib_path(self):
        libs = load_libs()
        return Path(libs.get(self.selected_lib, "")) if self.selected_lib else None

    def _current_cell_path(self):
        lp = self._current_lib_path()
        if lp and self.selected_cell:
            return lp / self.selected_cell
        return None

    # ── Refresh / selection ───────────────────────────────────────

    def _refresh_libraries(self, *_):
        self.selected_lib = self.selected_cell = self.selected_view = None
        self.lib_listbox.delete(0, tk.END)
        self.cell_listbox.delete(0, tk.END)
        self.view_listbox.delete(0, tk.END)
        self._clear_preview()

        libs = load_libs()
        for name in sorted(libs, key=_natural_sort_key):
            self.lib_listbox.insert(tk.END, name)
        self._set_status(f"Loaded {len(libs)} librar{'y' if len(libs)==1 else 'ies'}")

    def _on_lib_select(self, _event=None):
        sel = self.lib_listbox.curselection()
        if not sel:
            return
        self.selected_lib  = self.lib_listbox.get(sel[0])
        self.selected_cell = self.selected_view = None
        self.cell_listbox.delete(0, tk.END)
        self.view_listbox.delete(0, tk.END)
        self._clear_preview()

        lib_path = self._current_lib_path()
        if not lib_path or not lib_path.exists():
            self._set_status(f"Path not found for library '{self.selected_lib}'")
            return
        cells = get_cells(lib_path)
        for c in cells:
            self.cell_listbox.insert(tk.END, c)
        self._set_status(
            f"Library: {self.selected_lib}  |  {len(cells)} cell{'s' if len(cells)!=1 else ''}")

    def _on_cell_select(self, _event=None):
        sel = self.cell_listbox.curselection()
        if not sel:
            return
        prev_view = self.selected_view          # remember before clearing
        self.selected_cell = self.cell_listbox.get(sel[0])
        self.selected_view = None
        self.view_listbox.delete(0, tk.END)
        self._clear_preview()

        cp = self._current_cell_path()
        if not cp:
            return
        views = get_views(cp)
        for v in views:
            self.view_listbox.insert(tk.END, v)
        self._set_status(
            f"Cell: {self.selected_cell}  |  {len(views)} view{'s' if len(views)!=1 else ''}")

        # Re-select the same view name in the new cell if it exists
        if prev_view and prev_view in views:
            idx = views.index(prev_view)
            self.view_listbox.selection_set(idx)
            self.view_listbox.see(idx)
            self._on_view_select()

    def _on_view_select(self, _event=None):
        sel = self.view_listbox.curselection()
        if not sel:
            return
        self.selected_view = self.view_listbox.get(sel[0])
        self._load_preview()

        cp = self._current_cell_path()
        cell_data = load_cell_json(cp)
        vdata = cell_data.get("views", {}).get(self.selected_view, {})
        vtype = vdata.get("type", "unknown")
        self._set_status(
            f"View: {self.selected_view}  |  type: {vtype}  |  "
            f"app: {vdata.get('app', '(none)')}")

        # Populate editable properties panel
        for key, var in self._prop_vars.items():
            var.set(vdata.get(key, ""))
        self._set_props_state(tk.NORMAL)

    # ── Preview ───────────────────────────────────────────────────

    def _set_props_state(self, state):
        """Enable or disable all widgets in the properties panel."""
        for child in self._props_frame.winfo_children():
            try:
                child.configure(state=state)
            except tk.TclError:
                pass

    def _clear_preview(self):
        self._preview_img = None
        self.preview_label.config(image="", text="No preview")
        for var in self._prop_vars.values():
            var.set("")
        self._set_props_state(tk.DISABLED)

    def _save_view_props(self):
        """Write edited properties back to cells.json for the selected view."""
        cp = self._current_cell_path()
        if not cp or not self.selected_view:
            return
        cell_data = load_cell_json(cp)
        views = cell_data.setdefault("views", {})
        entry = views.setdefault(self.selected_view, {})
        for key, var in self._prop_vars.items():
            entry[key] = var.get().strip()
        save_cell_json(cp, cell_data)
        self._set_status(f"Saved properties for view '{self.selected_view}'")

    def _load_preview(self):
        self._clear_preview()
        cp = self._current_cell_path()
        if not cp or not self.selected_view:
            return
        preview = cp / self.selected_view / "preview.png"
        if not preview.exists():
            return
        if not PIL_AVAILABLE:
            self.preview_label.config(text="(PIL not installed;\ncannot display preview)")
            return
        try:
            img = Image.open(preview)
            img.thumbnail((248, 500))
            self._preview_img = ImageTk.PhotoImage(img)
            self.preview_label.config(image=self._preview_img, text="")
        except Exception as exc:
            self.preview_label.config(text=f"Preview error:\n{exc}")

    # ── Open cell view ─────────────────────────────────────────────

    def _is_sch_app(self, app):
        """Return True if *app* (alias or path) resolves to the bundled sch.py."""
        resolved = resolve_app(app)
        if not resolved:
            return False
        try:
            return Path(resolved).resolve() == (SCRIPT_DIR / "sch.py").resolve()
        except Exception:
            return False

    def _is_symbol_app(self, app):
        """Return True if *app* (alias or path) resolves to the bundled symbol.py."""
        resolved = resolve_app(app)
        if not resolved:
            return False
        try:
            return Path(resolved).resolve() == (SCRIPT_DIR / "symbol.py").resolve()
        except Exception:
            return False

    def _open_view_file(self, app, target,
                        lib_name=None, cell_name=None, view_name=None):
        """Launch *app* on *target* — in-process for sch.py/symbol.py, subprocess otherwise."""
        if self._is_sch_app(app):
            self._launch_schematic(target,
                                   lib_name=lib_name,
                                   cell_name=cell_name,
                                   view_name=view_name)
            return
        if self._is_symbol_app(app):
            self._launch_symbol(target,
                                lib_name=lib_name,
                                cell_name=cell_name,
                                view_name=view_name)
            return
        resolved = resolve_app(app)
        if not resolved:
            return
        try:
            cmd = ([sys.executable, resolved, str(target)]
                   if str(resolved).lower().endswith('.py')
                   else [resolved, str(target)])
            subprocess.Popen(cmd)
        except Exception as exc:
            messagebox.showerror("Launch Error", str(exc))

    def _launch_schematic(self, filepath,
                          lib_name=None, cell_name=None, view_name=None):
        """Open CircuitEditor in a Toplevel window, loading *filepath*."""
        import importlib.util, sys
        # Import sch module once; cache it
        if 'sch' not in sys.modules:
            spec = importlib.util.spec_from_file_location(
                'sch', SCRIPT_DIR / 'sch.py')
            mod = importlib.util.module_from_spec(spec)
            sys.modules['sch'] = mod
            spec.loader.exec_module(mod)
        else:
            mod = sys.modules['sch']

        win = tk.Toplevel(self)
        win.geometry("1200x800")
        mod.CircuitEditor(win, filepath=str(filepath),
                          lib_name=lib_name,
                          cell_name=cell_name,
                          view_name=view_name)

    def _launch_symbol(self, filepath,
                       lib_name=None, cell_name=None, view_name=None):
        """Open SymbolEditor in a Toplevel window, loading *filepath*."""
        import importlib.util, sys
        if 'symbol' not in sys.modules:
            spec = importlib.util.spec_from_file_location(
                'symbol', SCRIPT_DIR / 'symbol.py')
            mod = importlib.util.module_from_spec(spec)
            sys.modules['symbol'] = mod
            spec.loader.exec_module(mod)
        else:
            mod = sys.modules['symbol']

        win = tk.Toplevel(self)
        win.geometry("1200x800")
        mod.SymbolEditor(win, filepath=str(filepath),
                         lib_name=lib_name,
                         cell_name=cell_name,
                         view_name=view_name)

    def _open_cell_view(self, _event=None):
        if not (self.selected_lib and self.selected_cell and self.selected_view):
            return
        cp = self._current_cell_path()
        cell_data  = load_cell_json(cp)
        vdata      = cell_data.get("views", {}).get(self.selected_view, {})
        app        = vdata.get("app", "").strip()
        pfile      = vdata.get("primary_file", "").strip()
        view_dir   = cp / self.selected_view
        target     = view_dir / pfile if pfile else view_dir

        # ── In-process launch for the built-in schematic editor ──────
        if self._is_sch_app(app):
            self._launch_schematic(target,
                                   lib_name=self.selected_lib,
                                   cell_name=self.selected_cell,
                                   view_name=self.selected_view)
            self._set_status(
                f"Opened schematic: {self.selected_cell}/{self.selected_view}")
            return

        # ── In-process launch for the built-in symbol editor ─────────
        if self._is_symbol_app(app):
            self._launch_symbol(target,
                                lib_name=self.selected_lib,
                                cell_name=self.selected_cell,
                                view_name=self.selected_view)
            self._set_status(
                f"Opened symbol: {self.selected_cell}/{self.selected_view}")
            return

        # ── Generic subprocess launch ────────────────────────────────
        if not app:
            messagebox.showwarning(
                "No Application",
                f"No application set for view '{self.selected_view}'.\n"
                "Configure it in cell_types.json or cells.json.")
            return

        resolved = resolve_app(app)
        try:
            cmd = ([sys.executable, resolved, str(target)]
                   if str(resolved).lower().endswith('.py')
                   else [resolved, str(target)])
            subprocess.Popen(cmd)
            self._set_status(f"Opened {self.selected_view} with {Path(resolved).name}")
        except Exception as exc:
            messagebox.showerror("Launch Error", str(exc))

    # ── Top-level actions ─────────────────────────────────────────

    def _open_lib_path_editor(self):
        LibraryPathEditor(self)
        self._refresh_libraries()

    def _open_port_types_editor(self):
        PortTypesEditorDialog(self)

    def _create_library(self):
        CreateLibraryDialog(self)
        self._refresh_libraries()

    def _create_cell_view(self):
        CreateCellViewDialog(self,
                             selected_lib=self.selected_lib,
                             current_cell=self.selected_cell)
        # refresh the appropriate level
        if self.selected_cell:
            self._on_cell_select()
        else:
            self._on_lib_select()

    def _copy_selection(self):
        if self.selected_view and self.selected_cell and self.selected_lib:
            CopyViewDialog(self)
        elif self.selected_cell and self.selected_lib:
            CopyCellDialog(self)
        elif self.selected_lib:
            CopyLibraryDialog(self)
        else:
            messagebox.showwarning("Nothing Selected",
                                   "Select a library, cell, or view to copy.")

    def _delete_selection(self):
        if self.selected_view and self.selected_cell and self.selected_lib:
            self._delete_view()
        elif self.selected_cell and self.selected_lib:
            self._delete_cell()
        elif self.selected_lib:
            self._delete_library()
        else:
            messagebox.showwarning("Nothing Selected",
                                   "Select a library, cell, or view to delete.")

    # ── Delete helpers ────────────────────────────────────────────

    def _delete_view(self):
        vname = self.selected_view
        if not messagebox.askyesno(
                "Confirm Delete",
                f"Delete view '{vname}' from cell "
                f"'{self.selected_cell}' in library '{self.selected_lib}'?\n"
                "The view directory will be removed."):
            return
        cp = self._current_cell_path()
        vpath = cp / vname
        if vpath.exists():
            shutil.rmtree(vpath)
        cell_data = load_cell_json(cp)
        cell_data.get("views", {}).pop(vname, None)
        save_cell_json(cp, cell_data)
        self.selected_view = None
        self._on_cell_select()
        self._set_status(f"Deleted view '{vname}'")

    def _rename_view(self):
        if not (self.selected_lib and self.selected_cell and self.selected_view):
            messagebox.showwarning("No Selection", "Select a view to rename.", parent=self)
            return

        old_name = self.selected_view
        new_name = simpledialog.askstring(
            "Rename View",
            "New view name:",
            initialvalue=old_name,
            parent=self,
        )
        if new_name is None:
            return
        new_name = new_name.strip()
        if not new_name or new_name == old_name:
            return

        cp = self._current_cell_path()
        if not cp or not cp.exists():
            messagebox.showerror("Error", "Cell path not found.", parent=self)
            return

        src = cp / old_name
        dst = cp / new_name
        if not src.exists():
            messagebox.showerror("Error", f"View path not found:\n{src}", parent=self)
            return

        case_only_rename = (old_name != new_name and old_name.casefold() == new_name.casefold())
        if dst.exists() and not case_only_rename:
            messagebox.showwarning("Exists", f"View already exists:\n{dst}", parent=self)
            return

        try:
            if case_only_rename:
                tmp = cp / f".__libman_case_tmp__{old_name}"
                i = 1
                while tmp.exists():
                    tmp = cp / f".__libman_case_tmp__{old_name}_{i}"
                    i += 1
                src.rename(tmp)
                tmp.rename(dst)
            else:
                src.rename(dst)
        except Exception as exc:
            messagebox.showerror("Rename Failed", str(exc), parent=self)
            return

        cell_data = load_cell_json(cp)
        views = cell_data.setdefault("views", {})
        if old_name in views:
            views[new_name] = views.pop(old_name)
        save_cell_json(cp, cell_data)

        self.selected_view = new_name
        self._on_cell_select()
        view_names = get_views(cp)
        if new_name in view_names:
            idx = view_names.index(new_name)
            self.view_listbox.selection_set(idx)
            self.view_listbox.see(idx)
            self._on_view_select()
        self._set_status(f"Renamed view '{old_name}' → '{new_name}'")

    def _delete_cell(self):
        cname = self.selected_cell
        if not messagebox.askyesno(
                "Confirm Delete",
                f"Delete cell '{cname}' from library '{self.selected_lib}'?\n"
                "The entire cell directory will be removed."):
            return
        cp = self._current_cell_path()
        if cp and cp.exists():
            shutil.rmtree(cp)
        self.selected_cell = self.selected_view = None
        self._on_lib_select()
        self._set_status(f"Deleted cell '{cname}'")

    def _rename_cell(self):
        if not (self.selected_lib and self.selected_cell):
            messagebox.showwarning("No Selection", "Select a cell to rename.", parent=self)
            return

        old_name = self.selected_cell
        new_name = simpledialog.askstring(
            "Rename Cell",
            "New cell name:",
            initialvalue=old_name,
            parent=self,
        )
        if new_name is None:
            return
        new_name = new_name.strip()
        if not new_name or new_name == old_name:
            return

        lib_path = self._current_lib_path()
        if not lib_path or not lib_path.exists():
            messagebox.showerror("Error", "Library path not found.", parent=self)
            return

        src = lib_path / old_name
        dst = lib_path / new_name
        if not src.exists():
            messagebox.showerror("Error", f"Cell path not found:\n{src}", parent=self)
            return

        # On case-insensitive filesystems (common on macOS), case-only renames
        # need an intermediate temporary rename hop.
        case_only_rename = (old_name != new_name and old_name.casefold() == new_name.casefold())

        if dst.exists() and not case_only_rename:
            messagebox.showwarning("Exists", f"Cell already exists:\n{dst}", parent=self)
            return

        try:
            if case_only_rename:
                tmp = lib_path / f".__libman_case_tmp__{old_name}"
                i = 1
                while tmp.exists():
                    tmp = lib_path / f".__libman_case_tmp__{old_name}_{i}"
                    i += 1
                src.rename(tmp)
                tmp.rename(dst)
            else:
                src.rename(dst)
        except Exception as exc:
            messagebox.showerror("Rename Failed", str(exc), parent=self)
            return

        libs = load_libs()
        updated_files, updated_instances = _prompt_update_renamed_master_refs(
            self,
            libs,
            old_lib_name=self.selected_lib,
            new_lib_name=self.selected_lib,
            old_cell_name=old_name,
            new_cell_name=new_name,
        )

        self.selected_cell = new_name
        self.selected_view = None
        self._on_lib_select()
        cells = get_cells(lib_path)
        if new_name in cells:
            idx = cells.index(new_name)
            self.cell_listbox.selection_set(idx)
            self.cell_listbox.see(idx)
            self._on_cell_select()

        if updated_files:
            self._set_status(
                f"Renamed cell '{old_name}' → '{new_name}' and updated "
                f"{updated_instances} LibInst reference(s) in {updated_files} schematic view(s).")
        else:
            self._set_status(f"Renamed cell '{old_name}' → '{new_name}'")

    def _delete_library(self):
        lname = self.selected_lib
        if not messagebox.askyesno(
                "Confirm Remove",
                f"Remove library '{lname}' from the manager?\n"
                "Choose Yes to remove from libs.json.\n"
                "(The directory is NOT deleted unless you confirm next.)"):
            return
        libs = load_libs()
        lpath = Path(libs.get(lname, ""))
        if messagebox.askyesno(
                "Delete Directory?",
                f"Also permanently delete the library directory?\n{lpath}\n"
                "THIS CANNOT BE UNDONE."):
            if lpath.exists():
                shutil.rmtree(lpath)
        libs.pop(lname, None)
        save_libs(libs)
        self._refresh_libraries()
        self._set_status(f"Library '{lname}' removed")

    # ── Context menus ─────────────────────────────────────────────

    def _lib_ctx(self, event):
        m = tk.Menu(self, tearoff=0)
        m.add_command(label="Create New Library", command=self._create_library)
        m.add_command(label="Edit Library Paths", command=self._open_lib_path_editor)
        if self.selected_lib:
            m.add_separator()
            m.add_command(label="Copy Library…", command=lambda: (CopyLibraryDialog(self), self._refresh_libraries()))
            m.add_command(label="Delete Library", command=self._delete_library)
        m.tk_popup(event.x_root, event.y_root)

    def _cell_ctx(self, event):
        m = tk.Menu(self, tearoff=0)
        m.add_command(label="Create New Cell/View…", command=self._create_cell_view)
        if self.selected_cell:
            m.add_separator()
            m.add_command(label="Rename Cell…", command=self._rename_cell)
            m.add_command(label="Copy Cell…", command=lambda: (CopyCellDialog(self), self._on_lib_select()))
            m.add_command(label="Delete Cell", command=self._delete_cell)
        m.tk_popup(event.x_root, event.y_root)

    def _view_ctx(self, event):
        idx = self.view_listbox.nearest(event.y)
        if idx >= 0:
            self.view_listbox.selection_clear(0, tk.END)
            self.view_listbox.selection_set(idx)
            self.view_listbox.activate(idx)
            self._on_view_select()

        m = tk.Menu(self, tearoff=0)
        if self.selected_view:
            m.add_command(label="Open", command=self._open_cell_view)
            m.add_separator()
            m.add_command(label="Rename View…", command=self._rename_view)
            m.add_command(label="Copy View…", command=lambda: (CopyViewDialog(self), self._on_cell_select()))
            m.add_command(label="Delete View", command=self._delete_view)
        m.tk_popup(event.x_root, event.y_root)


# ═════════════════════════════════════════════════════════════════
#  Library Path Editor
# ═════════════════════════════════════════════════════════════════

class LibraryPathEditor(tk.Toplevel):
    def __init__(self, parent):
        super().__init__(parent)
        self.title("Library Path Editor")
        self.geometry("740x400")
        self.grab_set()
        self.resizable(True, True)
        self.libs = load_libs()
        self._build_ui()
        self.wait_window()

    def _build_ui(self):
        frame = tk.Frame(self)
        frame.pack(fill=tk.BOTH, expand=True, padx=8, pady=8)

        cols = ("Library Name", "Path")
        self.tree = ttk.Treeview(frame, columns=cols, show="headings",
                                  selectmode="browse")
        for col in cols:
            self.tree.heading(col, text=col, anchor=tk.W)
            self.tree.column(col, width=340 if col == "Path" else 200, anchor=tk.W)

        sb = ttk.Scrollbar(frame, orient=tk.VERTICAL, command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        self.tree.pack(fill=tk.BOTH, expand=True)
        self.tree.bind("<Double-Button-1>", lambda _e: self._edit_lib())
        self._populate_tree()

        btn_frame = tk.Frame(self)
        btn_frame.pack(fill=tk.X, padx=8, pady=6)
        tk.Button(btn_frame, text="Add",    command=self._add_lib).pack(side=tk.LEFT, padx=2)
        tk.Button(btn_frame, text="Edit",   command=self._edit_lib).pack(side=tk.LEFT, padx=2)
        tk.Button(btn_frame, text="Remove", command=self._remove_lib).pack(side=tk.LEFT, padx=2)
        tk.Button(btn_frame, text="Save & Close", command=self._save_close,
                  bg="#4a8a4a", fg="black").pack(side=tk.RIGHT, padx=2)
        tk.Button(btn_frame, text="Cancel", command=self.destroy).pack(side=tk.RIGHT, padx=2)

    def _populate_tree(self):
        for row in self.tree.get_children():
            self.tree.delete(row)
        for name, path in sorted(self.libs.items(), key=lambda kv: _natural_sort_key(kv[0])):
            self.tree.insert("", tk.END, values=(name, path))

    def _add_lib(self):
        EditLibEntryDialog(self, self.libs, None)
        self._populate_tree()

    def _edit_lib(self):
        sel = self.tree.selection()
        if not sel:
            messagebox.showwarning("No Selection", "Select a library to edit.", parent=self)
            return
        name = self.tree.item(sel[0])["values"][0]
        EditLibEntryDialog(self, self.libs, name)
        self._populate_tree()

    def _remove_lib(self):
        sel = self.tree.selection()
        if not sel:
            return
        name = self.tree.item(sel[0])["values"][0]
        if messagebox.askyesno("Confirm", f"Remove '{name}' from the library list?",
                               parent=self):
            self.libs.pop(name, None)
            self._populate_tree()

    def _save_close(self):
        save_libs(self.libs)
        self.destroy()


class EditLibEntryDialog(tk.Toplevel):
    """Add or edit a single libs.json entry."""

    def __init__(self, parent, libs_dict, existing_name):
        super().__init__(parent)
        self.libs_dict     = libs_dict
        self.existing_name = existing_name
        self.title("Edit Library Entry" if existing_name else "Add Library Entry")
        self.geometry("520x140")
        self.grab_set()
        self.resizable(True, False)
        self._build_ui()
        self.wait_window()

    def _build_ui(self):
        grid = tk.Frame(self, padx=10, pady=10)
        grid.pack(fill=tk.BOTH, expand=True)

        tk.Label(grid, text="Library Name:").grid(row=0, column=0, sticky=tk.W, pady=4)
        self.name_var = tk.StringVar(value=self.existing_name or "")
        tk.Entry(grid, textvariable=self.name_var, width=44).grid(
            row=0, column=1, columnspan=2, sticky=tk.EW, pady=4)

        tk.Label(grid, text="Directory Path:").grid(row=1, column=0, sticky=tk.W, pady=4)
        path_val = self.libs_dict.get(self.existing_name, "") if self.existing_name else ""
        self.path_var = tk.StringVar(value=path_val)
        tk.Entry(grid, textvariable=self.path_var, width=38).grid(
            row=1, column=1, sticky=tk.EW, pady=4)
        tk.Button(grid, text="Browse…", command=self._browse).grid(
            row=1, column=2, padx=(4, 0))

        grid.columnconfigure(1, weight=1)

        bf = tk.Frame(self)
        bf.pack(pady=6)
        tk.Button(bf, text="OK",     command=self._ok).pack(side=tk.LEFT, padx=4)
        tk.Button(bf, text="Cancel", command=self.destroy).pack(side=tk.LEFT, padx=4)

    def _browse(self):
        d = filedialog.askdirectory(title="Select Library Directory", parent=self)
        if d:
            self.path_var.set(d)
            if not self.name_var.get().strip():
                self.name_var.set(Path(d).name)

    def _ok(self):
        name = self.name_var.get().strip()
        path = self.path_var.get().strip()
        if not name:
            messagebox.showwarning("Invalid", "Library name cannot be empty.", parent=self)
            return
        if not path:
            messagebox.showwarning("Invalid", "Path cannot be empty.", parent=self)
            return

        # Exact-name collision guard (case-sensitive key semantics).
        if (name in self.libs_dict
                and (not self.existing_name or name != self.existing_name)):
            messagebox.showwarning(
                "Exists",
                f"Library '{name}' already exists.",
                parent=self)
            return

        old_name = self.existing_name
        renamed = bool(old_name and old_name != name)

        if self.existing_name and self.existing_name != name:
            self.libs_dict.pop(self.existing_name, None)
        self.libs_dict[name] = path

        if renamed:
            updated_files, updated_instances = _prompt_update_renamed_master_refs(
                self,
                self.libs_dict,
                old_lib_name=old_name,
                new_lib_name=name,
            )
            if updated_files:
                messagebox.showinfo(
                    "Schematic References Updated",
                    f"Updated {updated_instances} LibInst reference(s) in "
                    f"{updated_files} schematic view(s).",
                    parent=self)
        self.destroy()


# ═════════════════════════════════════════════════════════════════
#  Create New Library
# ═════════════════════════════════════════════════════════════════

class CreateLibraryDialog(tk.Toplevel):
    def __init__(self, parent):
        super().__init__(parent)
        self.title("Create New Library")
        self.geometry("520x160")
        self.grab_set()
        self.resizable(True, False)
        self._build_ui()
        self.wait_window()

    def _build_ui(self):
        grid = tk.Frame(self, padx=10, pady=10)
        grid.pack(fill=tk.BOTH, expand=True)

        tk.Label(grid, text="Library Name:").grid(row=0, column=0, sticky=tk.W, pady=4)
        self.name_var = tk.StringVar()
        tk.Entry(grid, textvariable=self.name_var, width=38).grid(
            row=0, column=1, columnspan=2, sticky=tk.EW, pady=4)

        tk.Label(grid, text="Parent Directory:").grid(row=1, column=0, sticky=tk.W, pady=4)
        self.parent_var = tk.StringVar(value=str(SCRIPT_DIR))
        tk.Entry(grid, textvariable=self.parent_var, width=38).grid(
            row=1, column=1, sticky=tk.EW, pady=4)
        tk.Button(grid, text="Browse…", command=self._browse).grid(
            row=1, column=2, padx=(4, 0))

        grid.columnconfigure(1, weight=1)

        bf = tk.Frame(self)
        bf.pack(pady=6)
        tk.Button(bf, text="Create", command=self._create,
                  bg="#4a8a4a", fg="black").pack(side=tk.LEFT, padx=4)
        tk.Button(bf, text="Cancel", command=self.destroy).pack(side=tk.LEFT, padx=4)

    def _browse(self):
        d = filedialog.askdirectory(title="Select Parent Directory", parent=self)
        if d:
            self.parent_var.set(d)

    def _create(self):
        name   = self.name_var.get().strip()
        parent = self.parent_var.get().strip()
        if not name:
            messagebox.showwarning("Invalid", "Library name cannot be empty.", parent=self)
            return
        if not parent:
            messagebox.showwarning("Invalid", "Parent directory cannot be empty.", parent=self)
            return
        lib_path = Path(parent) / name
        libs = load_libs()
        if name in libs:
            if not messagebox.askyesno(
                    "Overwrite?",
                    f"Library '{name}' already registered. Overwrite the entry?",
                    parent=self):
                return
        lib_path.mkdir(parents=True, exist_ok=True)
        libs[name] = str(lib_path)
        save_libs(libs)
        messagebox.showinfo("Created",
                            f"Library '{name}' created at:\n{lib_path}", parent=self)
        self.destroy()


# ═════════════════════════════════════════════════════════════════
#  Create New Cell / View
# ═════════════════════════════════════════════════════════════════

class CreateCellViewDialog(tk.Toplevel):
    def __init__(self, parent, selected_lib=None, current_cell=None):
        super().__init__(parent)
        self._parent      = parent
        self.title("Create Cell / View")
        self.geometry("540x420")
        self.grab_set()
        self.resizable(True, False)
        self.cell_types = load_cell_types()
        self._build_ui(selected_lib, current_cell)
        self.wait_window()

    def _build_ui(self, selected_lib, current_cell):
        # ── Cell section ──────────────────────────────────────────
        cell_lf = tk.LabelFrame(self, text="Cell", padx=8, pady=6)
        cell_lf.pack(fill=tk.X, padx=10, pady=6)

        libs = load_libs()
        lib_names = sorted(libs.keys(), key=_natural_sort_key)
        default_lib = selected_lib if selected_lib in lib_names else (lib_names[0] if lib_names else "")

        tk.Label(cell_lf, text="Library:").grid(row=0, column=0, sticky=tk.W, pady=2)
        self.lib_var = tk.StringVar(value=default_lib)
        lib_combo = ttk.Combobox(cell_lf, textvariable=self.lib_var,
                                  values=lib_names, state="readonly", width=30)
        lib_combo.grid(row=0, column=1, sticky=tk.EW)

        tk.Label(cell_lf, text="Cell Name:").grid(row=1, column=0, sticky=tk.W, pady=2)
        self.cell_name_var = tk.StringVar(value=current_cell or "")
        tk.Entry(cell_lf, textvariable=self.cell_name_var, width=32).grid(
            row=1, column=1, sticky=tk.EW)
        cell_lf.columnconfigure(1, weight=1)

        # ── View section ──────────────────────────────────────────
        view_lf = tk.LabelFrame(self, text="View", padx=8, pady=6)
        view_lf.pack(fill=tk.X, padx=10, pady=6)

        self.add_view_var = tk.BooleanVar(value=True)
        tk.Checkbutton(view_lf, text="Add a view",
                       variable=self.add_view_var,
                       command=self._toggle_view_fields).grid(
            row=0, column=0, columnspan=3, sticky=tk.W)

        type_opts = list(self.cell_types.keys()) or ["schematic"]
        # Prefer "schematic" as the initial type so the app defaults to "sch"
        default_type = "schematic" if "schematic" in type_opts else type_opts[0]

        tk.Label(view_lf, text="View Type:").grid(row=1, column=0, sticky=tk.W, pady=2)
        self.view_type_var = tk.StringVar(value=default_type)
        self.type_combo = ttk.Combobox(view_lf, textvariable=self.view_type_var,
                                        values=type_opts, state="readonly", width=20)
        self.type_combo.grid(row=1, column=1, sticky=tk.W)
        self.type_combo.bind("<<ComboboxSelected>>", self._on_type_select)

        tk.Label(view_lf, text="View Name:").grid(row=2, column=0, sticky=tk.W, pady=2)
        self.view_name_var = tk.StringVar(value=default_type)
        self.view_name_entry = tk.Entry(view_lf, textvariable=self.view_name_var, width=24)
        self.view_name_entry.grid(row=2, column=1, sticky=tk.W)

        tk.Label(view_lf, text="Primary File:").grid(row=3, column=0, sticky=tk.W, pady=2)
        default_pf = self.cell_types.get(default_type, {}).get("default_primary_file", "")
        self.primary_file_var = tk.StringVar(value=default_pf)
        self.pfile_entry = tk.Entry(view_lf, textvariable=self.primary_file_var, width=24)
        self.pfile_entry.grid(row=3, column=1, sticky=tk.W)

        tk.Label(view_lf, text="Application:").grid(row=4, column=0, sticky=tk.W, pady=2)
        _def_eds = load_default_editors_by_type()
        default_app = _def_eds.get(default_type, "") or self.cell_types.get(default_type, {}).get("app", "")
        self.app_var = tk.StringVar(value=default_app)
        editor_aliases = sorted(load_editors().keys())
        self.app_combo = ttk.Combobox(view_lf, textvariable=self.app_var,
                                       values=editor_aliases, width=22)
        self.app_combo.grid(row=4, column=1, sticky=tk.W)
        tk.Button(view_lf, text="Browse…", command=self._browse_app).grid(
            row=4, column=2, padx=(4, 0))

        view_lf.columnconfigure(1, weight=1)
        self._view_widgets = [self.type_combo, self.view_name_entry,
                               self.pfile_entry, self.app_combo]

        bf = tk.Frame(self)
        bf.pack(pady=8)
        tk.Button(bf, text="Create", command=self._create,
                  bg="#4a8a4a", fg="black").pack(side=tk.LEFT, padx=4)
        tk.Button(bf, text="Cancel", command=self.destroy).pack(side=tk.LEFT, padx=4)

    def _toggle_view_fields(self):
        st = tk.NORMAL if self.add_view_var.get() else tk.DISABLED
        for w in self._view_widgets:
            w.configure(state=st)

    def _on_type_select(self, _event=None):
        vtype = self.view_type_var.get()
        self.view_name_var.set(vtype)
        info = self.cell_types.get(vtype, {})
        self.primary_file_var.set(info.get("default_primary_file", ""))
        def_eds = load_default_editors_by_type()
        app = def_eds.get(vtype, "") or info.get("app", "")
        self.app_var.set(app)

    def _browse_app(self):
        path = filedialog.askopenfilename(title="Select Application", parent=self)
        if path:
            self.app_var.set(path)
            # Add custom path to combobox list if not already present
            current_vals = list(self.app_combo["values"])
            if path not in current_vals:
                self.app_combo["values"] = current_vals + [path]

    def _create(self):
        lib_name  = self.lib_var.get().strip()
        cell_name = self.cell_name_var.get().strip()
        if not lib_name:
            messagebox.showwarning("Invalid", "No library selected.", parent=self)
            return
        if not cell_name:
            messagebox.showwarning("Invalid", "Cell name cannot be empty.", parent=self)
            return

        libs = load_libs()
        lib_path = Path(libs.get(lib_name, ""))
        if not lib_path.exists():
            messagebox.showerror("Error",
                                 f"Library path not found:\n{lib_path}", parent=self)
            return

        cell_path = lib_path / cell_name
        cell_path.mkdir(exist_ok=True)
        cell_data = load_cell_json(cell_path)

        if self.add_view_var.get():
            view_name  = self.view_name_var.get().strip()
            view_type  = self.view_type_var.get().strip()
            pfile      = self.primary_file_var.get().strip()
            app        = self.app_var.get().strip()

            if not view_name:
                messagebox.showwarning("Invalid", "View name cannot be empty.", parent=self)
                return
            if not view_type:
                messagebox.showwarning("Invalid", "View type cannot be empty.", parent=self)
                return

            view_path = cell_path / view_name
            view_path.mkdir(exist_ok=True)

            # Create empty primary file stub
            if pfile and not (view_path / pfile).exists():
                primary_path = view_path / pfile
                if primary_path.suffix.lower() == ".json":
                    primary_path.write_text("{}\n", encoding="utf-8")
                else:
                    primary_path.touch()

            cell_data.setdefault("views", {})[view_name] = {
                "type":         view_type,
                "app":          app,
                "primary_file": pfile,
            }
            save_cell_json(cell_path, cell_data)
            msg = f"Cell '{cell_name}' with view '{view_name}' created."
        else:
            save_cell_json(cell_path, cell_data)
            msg = f"Cell '{cell_name}' created."
            app = ""
            view_path = None
            pfile = ""

        auto_open = bool(self.add_view_var.get() and app and view_path is not None)
        if not auto_open:
            messagebox.showinfo("Created", msg, parent=self)
        self.destroy()

        # Auto-open the editor for the new view if an app is configured
        if auto_open:
            target = view_path / pfile if pfile else view_path
            self._parent._open_view_file(app, target,
                                         lib_name=lib_name,
                                         cell_name=cell_name,
                                         view_name=view_name)


# ═════════════════════════════════════════════════════════════════
#  Copy dialogs
# ═════════════════════════════════════════════════════════════════

class CopyLibraryDialog(tk.Toplevel):
    def __init__(self, parent):
        super().__init__(parent)
        self.app = parent
        self.title("Copy Library")
        self.geometry("540x200")
        self.grab_set()
        self.resizable(True, False)

        libs = load_libs()
        src_path = libs.get(parent.selected_lib, "")

        pad = {"padx": 10, "pady": 3, "anchor": tk.W}
        tk.Label(self, text=f"Source:  {parent.selected_lib}  →  {src_path}",
                 wraplength=520).pack(**pad)

        tk.Label(self, text="New Library Name:").pack(**pad)
        self.new_name_var = tk.StringVar(value=f"{parent.selected_lib}_copy")
        tk.Entry(self, textvariable=self.new_name_var, width=42).pack(**pad)

        tk.Label(self, text="Destination Parent Directory:").pack(**pad)
        self.dest_var = tk.StringVar(value=str(Path(src_path).parent))
        row = tk.Frame(self)
        row.pack(fill=tk.X, padx=10, pady=3)
        tk.Entry(row, textvariable=self.dest_var, width=38).pack(side=tk.LEFT)
        tk.Button(row, text="Browse…", command=self._browse).pack(side=tk.LEFT, padx=4)

        bf = tk.Frame(self)
        bf.pack(pady=8)
        tk.Button(bf, text="Copy",   command=self._copy).pack(side=tk.LEFT, padx=4)
        tk.Button(bf, text="Cancel", command=self.destroy).pack(side=tk.LEFT, padx=4)
        self.wait_window()

    def _browse(self):
        d = filedialog.askdirectory(parent=self)
        if d:
            self.dest_var.set(d)

    def _copy(self):
        new_name = self.new_name_var.get().strip()
        dest_par = self.dest_var.get().strip()
        if not new_name or not dest_par:
            messagebox.showwarning("Invalid", "All fields required.", parent=self)
            return
        libs = load_libs()
        src  = Path(libs[self.app.selected_lib])
        dest = Path(dest_par) / new_name
        if dest.exists():
            messagebox.showwarning("Exists",
                                   f"Destination already exists:\n{dest}", parent=self)
            return
        shutil.copytree(str(src), str(dest))
        libs[new_name] = str(dest)
        save_libs(libs)
        messagebox.showinfo("Copied", f"Library '{new_name}' created at:\n{dest}",
                            parent=self)
        self.destroy()


class CopyCellDialog(tk.Toplevel):
    def __init__(self, parent):
        super().__init__(parent)
        self.app = parent
        self.title("Copy Cell")
        self.geometry("500x220")
        self.grab_set()
        self.resizable(True, False)

        libs      = load_libs()
        lib_names = sorted(libs, key=_natural_sort_key)

        pad = {"padx": 10, "pady": 3, "anchor": tk.W}
        tk.Label(self,
                 text=f"Source:  {parent.selected_lib} / {parent.selected_cell}"
                 ).pack(**pad)

        tk.Label(self, text="Destination Library:").pack(**pad)
        self.dest_lib_var = tk.StringVar(value=parent.selected_lib)
        ttk.Combobox(self, textvariable=self.dest_lib_var,
                     values=lib_names, state="readonly",
                     width=36).pack(**pad)

        tk.Label(self, text="New Cell Name:").pack(**pad)
        self.new_name_var = tk.StringVar(value=f"{parent.selected_cell}_copy")
        tk.Entry(self, textvariable=self.new_name_var, width=38).pack(**pad)

        bf = tk.Frame(self)
        bf.pack(pady=8)
        tk.Button(bf, text="Copy",   command=self._copy).pack(side=tk.LEFT, padx=4)
        tk.Button(bf, text="Cancel", command=self.destroy).pack(side=tk.LEFT, padx=4)
        self.wait_window()

    def _copy(self):
        dest_lib = self.dest_lib_var.get().strip()
        new_name = self.new_name_var.get().strip()
        if not dest_lib or not new_name:
            messagebox.showwarning("Invalid", "All fields required.", parent=self)
            return
        libs = load_libs()
        src  = Path(libs[self.app.selected_lib]) / self.app.selected_cell
        dest = Path(libs[dest_lib]) / new_name
        if dest.exists():
            messagebox.showwarning("Exists",
                                   f"Cell already exists:\n{dest}", parent=self)
            return
        shutil.copytree(str(src), str(dest))
        messagebox.showinfo("Copied",
                            f"Cell copied to {dest_lib} / {new_name}", parent=self)
        self.destroy()


class CopyViewDialog(tk.Toplevel):
    def __init__(self, parent):
        super().__init__(parent)
        self.app = parent
        self.title("Copy View")
        self.geometry("520x270")
        self.grab_set()
        self.resizable(True, False)

        libs      = load_libs()
        lib_names = sorted(libs, key=_natural_sort_key)

        pad = {"padx": 10, "pady": 3, "anchor": tk.W}
        tk.Label(self,
                 text=f"Source:  {parent.selected_lib} / "
                      f"{parent.selected_cell} / {parent.selected_view}"
                 ).pack(**pad)

        tk.Label(self, text="Destination Library:").pack(**pad)
        self.dest_lib_var = tk.StringVar(value=parent.selected_lib)
        self.dest_lib_cb  = ttk.Combobox(self, textvariable=self.dest_lib_var,
                                          values=lib_names, state="readonly", width=34)
        self.dest_lib_cb.pack(**pad)
        self.dest_lib_cb.bind("<<ComboboxSelected>>", self._refresh_cells)

        tk.Label(self, text="Destination Cell:").pack(**pad)
        self.dest_cell_var = tk.StringVar(value=parent.selected_cell)
        self.dest_cell_cb  = ttk.Combobox(self, textvariable=self.dest_cell_var,
                                           state="readonly", width=34)
        self.dest_cell_cb.pack(**pad)
        self._refresh_cells()

        tk.Label(self, text="New View Name:").pack(**pad)
        self.new_name_var = tk.StringVar(value=f"{parent.selected_view}_copy")
        tk.Entry(self, textvariable=self.new_name_var, width=36).pack(**pad)

        bf = tk.Frame(self)
        bf.pack(pady=8)
        tk.Button(bf, text="Copy",   command=self._copy).pack(side=tk.LEFT, padx=4)
        tk.Button(bf, text="Cancel", command=self.destroy).pack(side=tk.LEFT, padx=4)
        self.wait_window()

    def _refresh_cells(self, _event=None):
        libs     = load_libs()
        lib_path = Path(libs.get(self.dest_lib_var.get(), ""))
        cells    = sorted((d.name for d in lib_path.iterdir() if d.is_dir()),
                          key=_natural_sort_key) if lib_path.exists() else []
        self.dest_cell_cb["values"] = cells
        if self.dest_cell_var.get() not in cells:
            self.dest_cell_var.set(cells[0] if cells else "")

    def _copy(self):
        dest_lib  = self.dest_lib_var.get().strip()
        dest_cell = self.dest_cell_var.get().strip()
        new_name  = self.new_name_var.get().strip()
        if not dest_lib or not dest_cell or not new_name:
            messagebox.showwarning("Invalid", "All fields required.", parent=self)
            return

        libs       = load_libs()
        src_cell   = Path(libs[self.app.selected_lib]) / self.app.selected_cell
        src_view   = src_cell / self.app.selected_view
        dest_cell_p = Path(libs[dest_lib]) / dest_cell
        dest_view  = dest_cell_p / new_name

        if dest_view.exists():
            messagebox.showwarning("Exists",
                                   f"View already exists:\n{dest_view}", parent=self)
            return

        shutil.copytree(str(src_view), str(dest_view))

        # Mirror the view metadata into the destination cells.json
        src_data  = load_cell_json(src_cell)
        view_meta = dict(src_data.get("views", {}).get(self.app.selected_view, {}))
        dest_data = load_cell_json(dest_cell_p)
        dest_data.setdefault("views", {})[new_name] = view_meta
        save_cell_json(dest_cell_p, dest_data)

        messagebox.showinfo(
            "Copied",
            f"View copied to {dest_lib} / {dest_cell} / {new_name}",
            parent=self)
        self.destroy()


# ═════════════════════════════════════════════════════════════════
#  Port Types / Purposes Editor
# ═════════════════════════════════════════════════════════════════

class PortTypesEditorDialog(tk.Toplevel):
    """Dialog for editing port_purposes.json.

    Layout:
      Left pane  – list of port types
      Right pane – list of purposes for the selected type
    """

    def __init__(self, parent):
        super().__init__(parent)
        self.title('Port Types / Purposes')
        self.resizable(True, True)
        self.grab_set()
        self.minsize(520, 360)

        self._data = self._load()   # {type_name: [purpose, ...]}
        self._build_ui()
        self._refresh_type_list()

    # ── persistence ────────────────────────────────────────────

    def _load(self):
        try:
            with open(PORT_PURPOSES_JSON) as f:
                raw = json.load(f)
            return {k: list(v) for k, v in raw.items()}
        except Exception:
            return {
                'analog':    ['voltage', 'current', 'resistance',
                               'inductance', 'capacitance'],
                'digital':   ['data', 'clock', 'reset', 'enable', 'control'],
                'supply':    ['power'],
                'ground':    ['analog', 'digital', 'substrate', 'shield'],
                'reference': ['current', 'voltage', 'resistance',
                               'inductance', 'capacitance'],
            }

    def _save(self):
        try:
            with open(PORT_PURPOSES_JSON, 'w') as f:
                json.dump(self._data, f, indent=2)
        except Exception as e:
            messagebox.showerror('Save Error',
                                  f'Could not save port_purposes.json:\n{e}',
                                  parent=self)

    # ── UI ─────────────────────────────────────────────────────

    def _build_ui(self):
        # ── Types pane (left) ──────────────────────────────────
        left = tk.LabelFrame(self, text='Port Types', padx=4, pady=4)
        left.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(8, 4), pady=8)

        self._type_lb = tk.Listbox(left, exportselection=False, width=18)
        self._type_lb.pack(fill=tk.BOTH, expand=True)
        self._type_lb.bind('<<ListboxSelect>>', self._on_type_select)

        t_btns = tk.Frame(left)
        t_btns.pack(fill=tk.X, pady=(4, 0))
        tk.Button(t_btns, text='Add',    command=self._add_type,    width=6).pack(side=tk.LEFT, padx=2)
        tk.Button(t_btns, text='Rename', command=self._rename_type, width=6).pack(side=tk.LEFT, padx=2)
        tk.Button(t_btns, text='Remove', command=self._remove_type, width=6).pack(side=tk.LEFT, padx=2)

        # ── Purposes pane (right) ─────────────────────────────
        right = tk.LabelFrame(self, text='Purposes', padx=4, pady=4)
        right.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(4, 8), pady=8)

        self._purp_lb = tk.Listbox(right, exportselection=False, width=20)
        self._purp_lb.pack(fill=tk.BOTH, expand=True)

        p_btns = tk.Frame(right)
        p_btns.pack(fill=tk.X, pady=(4, 0))
        tk.Button(p_btns, text='Add',     command=self._add_purpose,    width=6).pack(side=tk.LEFT, padx=2)
        tk.Button(p_btns, text='Rename',  command=self._rename_purpose, width=6).pack(side=tk.LEFT, padx=2)
        tk.Button(p_btns, text='Remove',  command=self._remove_purpose, width=6).pack(side=tk.LEFT, padx=2)
        tk.Button(p_btns, text='Up',      command=self._move_purpose_up,   width=4).pack(side=tk.LEFT, padx=2)
        tk.Button(p_btns, text='Down',    command=self._move_purpose_down, width=4).pack(side=tk.LEFT, padx=2)

        # ── Bottom buttons ─────────────────────────────────────
        bot = tk.Frame(self)
        bot.pack(side=tk.BOTTOM, fill=tk.X, padx=8, pady=(0, 8))
        tk.Button(bot, text='Save & Close', command=self._on_save_close,
                  width=14).pack(side=tk.RIGHT, padx=4)
        tk.Button(bot, text='Cancel', command=self.destroy,
                  width=8).pack(side=tk.RIGHT)

    # ── helpers ────────────────────────────────────────────────

    def _refresh_type_list(self, select_name=None):
        self._type_lb.delete(0, tk.END)
        for name in self._data:
            self._type_lb.insert(tk.END, name)
        if select_name and select_name in list(self._data.keys()):
            idx = list(self._data.keys()).index(select_name)
            self._type_lb.selection_set(idx)
            self._type_lb.see(idx)
            self._refresh_purpose_list(select_name)
        else:
            self._purp_lb.delete(0, tk.END)

    def _refresh_purpose_list(self, type_name):
        self._purp_lb.delete(0, tk.END)
        for p in self._data.get(type_name, []):
            self._purp_lb.insert(tk.END, p)

    def _selected_type(self):
        sel = self._type_lb.curselection()
        if not sel:
            messagebox.showinfo('Select Type', 'Please select a port type first.',
                                parent=self)
            return None
        return self._type_lb.get(sel[0])

    def _selected_type_and_purpose(self):
        t = self._selected_type()
        if t is None:
            return None, None
        sel = self._purp_lb.curselection()
        if not sel:
            messagebox.showinfo('Select Purpose', 'Please select a purpose first.',
                                parent=self)
            return t, None
        return t, sel[0]

    def _ask_name(self, title, prompt, default=''):
        dlg = tk.Toplevel(self)
        dlg.title(title)
        dlg.resizable(False, False)
        dlg.grab_set()
        tk.Label(dlg, text=prompt).pack(padx=12, pady=(8, 2))
        var = tk.StringVar(value=default)
        e = tk.Entry(dlg, textvariable=var, width=22)
        e.pack(padx=12, pady=(0, 8))
        e.select_range(0, tk.END)
        e.focus_set()
        result = [None]
        def _ok(*_):
            v = var.get().strip()
            if v:
                result[0] = v
            dlg.destroy()
        e.bind('<Return>', _ok)
        tk.Button(dlg, text='OK', command=_ok, width=8).pack(pady=(0, 8))
        self.wait_window(dlg)
        return result[0]

    # ── type operations ────────────────────────────────────────

    def _on_type_select(self, _evt=None):
        t = self._type_lb.get(self._type_lb.curselection()) \
            if self._type_lb.curselection() else None
        if t:
            self._refresh_purpose_list(t)

    def _add_type(self):
        name = self._ask_name('Add Type', 'New type name:')
        if not name:
            return
        if name in self._data:
            messagebox.showwarning('Duplicate', f'Type "{name}" already exists.',
                                   parent=self)
            return
        self._data[name] = []
        self._refresh_type_list(select_name=name)

    def _rename_type(self):
        old = self._selected_type()
        if old is None:
            return
        new = self._ask_name('Rename Type', 'New name:', default=old)
        if not new or new == old:
            return
        if new in self._data:
            messagebox.showwarning('Duplicate', f'Type "{new}" already exists.',
                                   parent=self)
            return
        # Preserve insertion order
        data2 = {}
        for k, v in self._data.items():
            data2[new if k == old else k] = v
        self._data = data2
        self._refresh_type_list(select_name=new)

    def _remove_type(self):
        old = self._selected_type()
        if old is None:
            return
        if not messagebox.askyesno('Remove Type',
                                    f'Remove type "{old}" and all its purposes?',
                                    parent=self):
            return
        del self._data[old]
        self._refresh_type_list()

    # ── purpose operations ─────────────────────────────────────

    def _add_purpose(self):
        t = self._selected_type()
        if t is None:
            return
        name = self._ask_name('Add Purpose', f'New purpose for "{t}":')
        if not name:
            return
        if name in self._data[t]:
            messagebox.showwarning('Duplicate', f'Purpose "{name}" already exists.',
                                   parent=self)
            return
        self._data[t].append(name)
        self._refresh_purpose_list(t)
        self._purp_lb.selection_set(tk.END)

    def _rename_purpose(self):
        t, idx = self._selected_type_and_purpose()
        if idx is None:
            return
        old = self._data[t][idx]
        new = self._ask_name('Rename Purpose', 'New name:', default=old)
        if not new or new == old:
            return
        self._data[t][idx] = new
        self._refresh_purpose_list(t)
        self._purp_lb.selection_set(idx)

    def _remove_purpose(self):
        t, idx = self._selected_type_and_purpose()
        if idx is None:
            return
        del self._data[t][idx]
        self._refresh_purpose_list(t)

    def _move_purpose_up(self):
        t, idx = self._selected_type_and_purpose()
        if idx is None or idx == 0:
            return
        ps = self._data[t]
        ps[idx - 1], ps[idx] = ps[idx], ps[idx - 1]
        self._refresh_purpose_list(t)
        self._purp_lb.selection_set(idx - 1)

    def _move_purpose_down(self):
        t, idx = self._selected_type_and_purpose()
        if idx is None:
            return
        ps = self._data[t]
        if idx >= len(ps) - 1:
            return
        ps[idx], ps[idx + 1] = ps[idx + 1], ps[idx]
        self._refresh_purpose_list(t)
        self._purp_lb.selection_set(idx + 1)

    # ── save ───────────────────────────────────────────────────

    def _on_save_close(self):
        self._save()
        self.destroy()


# ═════════════════════════════════════════════════════════════════
#  Entry point
# ═════════════════════════════════════════════════════════════════

if __name__ == "__main__":
    app = LibraryManager()
    app.mainloop()
