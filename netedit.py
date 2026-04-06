#!/usr/bin/env python3
import json
import os
import sys
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from tkinter import scrolledtext


class NetlistEditor:
    def __init__(self, master, filepath=None):
        self.master = master
        self.master.title("Netlist Editor")
        self.master.geometry("1100x760")

        self.filepath = filepath
        self._dirty = False
        self._base_data = {}
        self._properties_data = {}

        self._build_ui()
        self._bind_shortcuts()

        if self.filepath and os.path.isfile(self.filepath):
            self._load_file(self.filepath)
        else:
            self._set_default_template()

        self._set_dirty(False)

    def _build_ui(self):
        top = tk.Frame(self.master)
        top.pack(fill=tk.X, padx=6, pady=(6, 2))

        tk.Button(top, text="Open", command=self.open_file).pack(side=tk.LEFT, padx=(0, 4))
        tk.Button(top, text="Save", command=self.save_file).pack(side=tk.LEFT, padx=(0, 4))
        tk.Button(top, text="Save As", command=self.save_file_as).pack(side=tk.LEFT, padx=(0, 12))

        self.path_var = tk.StringVar(value="")
        tk.Label(top, textvariable=self.path_var, anchor="w").pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(12, 0))

        body = tk.PanedWindow(self.master, orient=tk.HORIZONTAL, sashrelief=tk.RAISED)
        body.pack(fill=tk.BOTH, expand=True, padx=6, pady=6)

        net_frame = tk.Frame(body)
        prop_frame = tk.Frame(body)
        body.add(net_frame, stretch="always")
        body.add(prop_frame, stretch="always")

        tk.Label(net_frame, text="Netlist Text", anchor="w").pack(fill=tk.X, pady=(0, 4))
        self.netlist_text = scrolledtext.ScrolledText(
            net_frame,
            wrap=tk.NONE,
            undo=True,
            font=("Courier", 11),
        )
        self.netlist_text.pack(fill=tk.BOTH, expand=True)
        self.netlist_text.bind("<<Modified>>", self._on_modified)

        tk.Label(prop_frame, text="Properties", anchor="w").pack(fill=tk.X, pady=(0, 4))
        tree_wrap = tk.Frame(prop_frame)
        tree_wrap.pack(fill=tk.BOTH, expand=True)
        self.properties_tree = ttk.Treeview(
            tree_wrap,
            columns=("value",),
            show="tree headings",
        )
        self.properties_tree.heading("#0", text="Property")
        self.properties_tree.heading("value", text="Value")
        self.properties_tree.column("#0", width=260, stretch=True)
        self.properties_tree.column("value", width=260, stretch=True)
        prop_y = tk.Scrollbar(tree_wrap, orient=tk.VERTICAL, command=self.properties_tree.yview)
        prop_x = tk.Scrollbar(tree_wrap, orient=tk.HORIZONTAL, command=self.properties_tree.xview)
        self.properties_tree.configure(yscrollcommand=prop_y.set, xscrollcommand=prop_x.set)
        self.properties_tree.grid(row=0, column=0, sticky="nsew")
        prop_y.grid(row=0, column=1, sticky="ns")
        prop_x.grid(row=1, column=0, sticky="ew")
        tree_wrap.rowconfigure(0, weight=1)
        tree_wrap.columnconfigure(0, weight=1)

        self.status_var = tk.StringVar(value="Ready")
        status = tk.Label(self.master, textvariable=self.status_var, anchor="w", relief=tk.SUNKEN)
        status.pack(fill=tk.X, side=tk.BOTTOM)

        self.master.protocol("WM_DELETE_WINDOW", self.on_close)

    def _bind_shortcuts(self):
        self.master.bind("<Command-s>", lambda _e: self.save_file())
        self.master.bind("<Command-S>", lambda _e: self.save_file())
        self.master.bind("<Command-o>", lambda _e: self.open_file())
        self.master.bind("<Command-O>", lambda _e: self.open_file())

    def _set_default_template(self):
        template = {
            "type": "netlist",
            "properties": {},
            "netlist": ""
        }
        self._base_data = {
            "type": template["type"],
            "format": "spice",
        }
        self._properties_data = template["properties"]
        self.netlist_text.delete("1.0", tk.END)
        self.netlist_text.insert("1.0", template["netlist"])
        self._reload_properties_tree()
        self.netlist_text.edit_modified(False)

    def _set_dirty(self, value):
        self._dirty = bool(value)
        title = "Netlist Editor"
        if self.filepath:
            title += f" - {os.path.basename(self.filepath)}"
        if self._dirty:
            title += " *"
        self.master.title(title)

    def _on_modified(self, _event=None):
        modified = False
        if self.netlist_text.edit_modified():
            self.netlist_text.edit_modified(False)
            modified = True
        if modified:
            self._set_dirty(True)

    def _load_file(self, path):
        try:
            raw = open(path, "r", encoding="utf-8").read()
        except Exception as exc:
            messagebox.showerror("Open Error", str(exc), parent=self.master)
            return

        try:
            data = json.loads(raw)
        except Exception as exc:
            messagebox.showerror("JSON Error", str(exc), parent=self.master)
            return
        if not isinstance(data, dict):
            messagebox.showerror("JSON Error", "Top-level JSON must be an object.", parent=self.master)
            return

        props = data.get("properties", {})

        self._base_data = {k: v for k, v in data.items() if k not in ("netlist", "properties")}
        self._properties_data = props
        self.filepath = path
        self.path_var.set(path)
        self.netlist_text.delete("1.0", tk.END)
        self.netlist_text.insert("1.0", str(data.get("netlist", "")))
        self._reload_properties_tree()
        self.netlist_text.edit_modified(False)
        self.status_var.set(f"Loaded: {path}")
        self._set_dirty(False)

    def _to_tree_value(self, value):
        if value is None:
            return "null"
        if isinstance(value, bool):
            return "true" if value else "false"
        if isinstance(value, (int, float)):
            return str(value)
        if isinstance(value, str):
            return value
        return ""

    def _insert_tree_item(self, parent, key, value):
        if isinstance(value, dict):
            node = self.properties_tree.insert(parent, tk.END, text=str(key), values=("{...}",), open=True)
            for child_key in value:
                self._insert_tree_item(node, child_key, value[child_key])
            return
        if isinstance(value, list):
            node = self.properties_tree.insert(parent, tk.END, text=str(key), values=("[...]",), open=True)
            for idx, child in enumerate(value):
                self._insert_tree_item(node, f"[{idx}]", child)
            return
        self.properties_tree.insert(parent, tk.END, text=str(key), values=(self._to_tree_value(value),))

    def _reload_properties_tree(self):
        self.properties_tree.delete(*self.properties_tree.get_children())
        props = self._properties_data
        if isinstance(props, dict):
            for key in props:
                self._insert_tree_item("", key, props[key])
            return
        if isinstance(props, list):
            for idx, value in enumerate(props):
                self._insert_tree_item("", f"[{idx}]", value)
            return
        self._insert_tree_item("", "value", props)

    def open_file(self):
        if not self._confirm_discard_if_dirty():
            return
        path = filedialog.askopenfilename(
            title="Open netlist JSON",
            filetypes=[("JSON files", "*.json"), ("All files", "*")],
            parent=self.master,
        )
        if path:
            self._load_file(path)

    def save_file(self):
        if not self.filepath:
            return self.save_file_as()

        data = dict(self._base_data)
        data["type"] = data.get("type", "netlist")
        data["format"] = data.get("format", "spice")
        data["netlist"] = self.netlist_text.get("1.0", "end-1c")
        data["properties"] = self._properties_data

        try:
            with open(self.filepath, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
                f.write("\n")
            self.path_var.set(self.filepath)
            self.status_var.set(f"Saved: {self.filepath}")
            self._set_dirty(False)
            return True
        except Exception as exc:
            messagebox.showerror("Save Error", str(exc), parent=self.master)
            return False

    def save_file_as(self):
        initial_name = os.path.basename(self.filepath) if self.filepath else "netlist.json"
        path = filedialog.asksaveasfilename(
            title="Save netlist JSON",
            defaultextension=".json",
            initialfile=initial_name,
            filetypes=[("JSON files", "*.json"), ("All files", "*")],
            parent=self.master,
        )
        if not path:
            return False
        self.filepath = path
        return self.save_file()

    def _confirm_discard_if_dirty(self):
        if not self._dirty:
            return True
        return messagebox.askyesno(
            "Unsaved Changes",
            "Discard unsaved changes?",
            parent=self.master,
        )

    def on_close(self):
        if not self._confirm_discard_if_dirty():
            return
        self.master.destroy()


def main(filepath=None):
    if filepath is None and len(sys.argv) > 1:
        filepath = sys.argv[1]

    root = tk.Tk()
    NetlistEditor(root, filepath=filepath)
    root.mainloop()


if __name__ == "__main__":
    main()
