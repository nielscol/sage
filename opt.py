import tkinter as tk
from tkinter import simpledialog, messagebox

GRID = 20


class UnionFind:
    def __init__(self):
        self.parent = {}

    def add(self, x):
        if x not in self.parent:
            self.parent[x] = x

    def find(self, x):
        self.add(x)
        if self.parent[x] != x:
            self.parent[x] = self.find(self.parent[x])
        return self.parent[x]

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[rb] = ra


class SchematicApp:
    DEVICE_TYPES = [
        "NMOS", "PMOS", "VSource", "ISource",
        "Resistor", "Capacitor", "Inductor", "Diode"
    ]
    PREFIX = {
        "NMOS": "M", "PMOS": "M",
        "VSource": "V", "ISource": "I",
        "Resistor": "R", "Capacitor": "C",
        "Inductor": "L", "Diode": "D"
    }

    def __init__(self, root):
        self.root = root
        self.root.title("Tk Schematic Editor")

        self.tool = tk.StringVar(value="Select")
        self.move_mode = False

        self.objects = {}          # oid -> obj dict
        self.item_to_oid = {}      # canvas item -> oid
        self.next_oid = 1
        self.counters = {k: 1 for k in ["M", "V", "I", "R", "C", "L", "D"]}

        self.selected_oid = None
        self.wire_start = None
        self.drag_last = None

        self._build_ui()
        self._bind_events()
        self._draw_grid()

    def _build_ui(self):
        top = tk.Frame(self.root)
        top.pack(side="top", fill="x")

        tools = ["Select", "Wire"] + self.DEVICE_TYPES
        for t in tools:
            tk.Radiobutton(top, text=t, variable=self.tool, value=t, indicatoron=False, width=9).pack(side="left", padx=1, pady=2)

        tk.Button(top, text="Generate Netlist", command=self.generate_netlist).pack(side="right", padx=5)

        self.status = tk.Label(self.root, text="Tool: Select | m=move, r=rotate, h/v=flip, d=delete", anchor="w")
        self.status.pack(side="bottom", fill="x")

        self.canvas = tk.Canvas(self.root, bg="white", width=1200, height=760)
        self.canvas.pack(fill="both", expand=True)

    def _bind_events(self):
        self.canvas.bind("<Button-1>", self.on_click)
        self.canvas.bind("<B1-Motion>", self.on_drag)
        self.canvas.bind("<ButtonRelease-1>", self.on_release)
        self.canvas.bind("<Double-Button-1>", self.on_double_click)

        self.root.bind("<Key>", self.on_key)

    def _draw_grid(self):
        self.canvas.delete("grid")
        w = int(self.canvas.winfo_width() or 1200)
        h = int(self.canvas.winfo_height() or 760)
        for x in range(0, w, GRID):
            self.canvas.create_line(x, 0, x, h, fill="#f0f0f0", tags="grid")
        for y in range(0, h, GRID):
            self.canvas.create_line(0, y, w, y, fill="#f0f0f0", tags="grid")
        self.canvas.tag_lower("grid")

    def snap(self, x, y):
        return (round(x / GRID) * GRID, round(y / GRID) * GRID)

    def new_instance_name(self, dtype):
        p = self.PREFIX[dtype]
        n = self.counters[p]
        self.counters[p] += 1
        return f"{p}{n}"

    def on_click(self, event):
        x, y = self.snap(event.x, event.y)
        tool = self.tool.get()

        if tool == "Wire":
            if self.wire_start is None:
                self.wire_start = (x, y)
                self.status.config(text=f"Wire start at {self.wire_start}. Click end point.")
            else:
                self.add_wire(self.wire_start, (x, y))
                self.wire_start = None
                self.status.config(text="Wire placed.")
            return

        if tool in self.DEVICE_TYPES:
            self.add_device(tool, x, y)
            return

        # Select tool
        self.select_at(event.x, event.y)
        if self.move_mode and self.selected_oid is not None:
            self.drag_last = (x, y)

    def on_drag(self, event):
        if not self.move_mode or self.selected_oid is None or self.drag_last is None:
            return
        x, y = self.snap(event.x, event.y)
        dx, dy = x - self.drag_last[0], y - self.drag_last[1]
        if dx == 0 and dy == 0:
            return
        obj = self.objects[self.selected_oid]
        if obj["kind"] == "device":
            obj["x"] += dx
            obj["y"] += dy
        else:
            p1, p2 = obj["p1"], obj["p2"]
            obj["p1"] = (p1[0] + dx, p1[1] + dy)
            obj["p2"] = (p2[0] + dx, p2[1] + dy)
        self.redraw_object(self.selected_oid)
        self.drag_last = (x, y)

    def on_release(self, _event):
        self.drag_last = None

    def on_double_click(self, event):
        oid = self.find_oid_at(event.x, event.y)
        if oid is None:
            return
        obj = self.objects[oid]
        if obj["kind"] != "device":
            return
        old = obj["name"]
        new = simpledialog.askstring("Edit Instance Name", "Instance name:", initialvalue=old)
        if not new:
            return
        prefix = self.PREFIX[obj["dtype"]]
        if not new.startswith(prefix):
            messagebox.showerror("Invalid Name", f"Name must start with '{prefix}'.")
            return
        if any(o["kind"] == "device" and o["name"] == new and k != oid for k, o in self.objects.items()):
            messagebox.showerror("Duplicate Name", "Instance name must be unique.")
            return
        obj["name"] = new
        self.redraw_object(oid)

    def on_key(self, event):
        k = event.char.lower()
        if k == "m":
            self.move_mode = not self.move_mode
            self.status.config(text=f"Move mode: {'ON' if self.move_mode else 'OFF'}")
            return
        if self.selected_oid is None:
            return

        obj = self.objects[self.selected_oid]
        if k == "d":
            self.delete_object(self.selected_oid)
        elif k == "r" and obj["kind"] == "device":
            obj["rot"] = (obj["rot"] + 90) % 360
            self.redraw_object(self.selected_oid)
        elif k == "h" and obj["kind"] == "device":
            obj["flip_h"] = not obj["flip_h"]
            self.redraw_object(self.selected_oid)
        elif k == "v" and obj["kind"] == "device":
            obj["flip_v"] = not obj["flip_v"]
            self.redraw_object(self.selected_oid)

    def find_oid_at(self, x, y):
        items = self.canvas.find_overlapping(x - 2, y - 2, x + 2, y + 2)
        for it in reversed(items):
            if it in self.item_to_oid:
                return self.item_to_oid[it]
        return None

    def select_at(self, x, y):
        oid = self.find_oid_at(x, y)
        self.set_selected(oid)

    def set_selected(self, oid):
        self.selected_oid = oid
        for k in self.objects:
            self.update_highlight(k)

    def update_highlight(self, oid):
        obj = self.objects[oid]
        color = "dodgerblue3" if oid == self.selected_oid else "black"
        for it in obj["items"]:
            self.canvas.itemconfig(it, fill=color, outline=color)

    def add_device(self, dtype, x, y):
        oid = self.next_oid
        self.next_oid += 1
        self.objects[oid] = {
            "kind": "device",
            "dtype": dtype,
            "name": self.new_instance_name(dtype),
            "x": x,
            "y": y,
            "rot": 0,
            "flip_h": False,
            "flip_v": False,
            "items": []
        }
        self.redraw_object(oid)
        self.set_selected(oid)

    def add_wire(self, p1, p2):
        oid = self.next_oid
        self.next_oid += 1
        self.objects[oid] = {
            "kind": "wire",
            "p1": p1,
            "p2": p2,
            "items": []
        }
        self.redraw_object(oid)
        self.set_selected(oid)

    def delete_object(self, oid):
        obj = self.objects.get(oid)
        if not obj:
            return
        for it in obj["items"]:
            self.canvas.delete(it)
            self.item_to_oid.pop(it, None)
        self.objects.pop(oid, None)
        if self.selected_oid == oid:
            self.selected_oid = None

    def redraw_object(self, oid):
        obj = self.objects[oid]
        for it in obj["items"]:
            self.canvas.delete(it)
            self.item_to_oid.pop(it, None)
        obj["items"] = []

        if obj["kind"] == "wire":
            x1, y1 = obj["p1"]
            x2, y2 = obj["p2"]
            line = self.canvas.create_line(x1, y1, x2, y2, width=2, fill="black")
            dot1 = self.canvas.create_oval(x1 - 2, y1 - 2, x1 + 2, y1 + 2, fill="black", outline="black")
            dot2 = self.canvas.create_oval(x2 - 2, y2 - 2, x2 + 2, y2 + 2, fill="black", outline="black")
            obj["items"].extend([line, dot1, dot2])
        else:
            self.draw_device(oid)

        for it in obj["items"]:
            self.item_to_oid[it] = oid
        self.update_highlight(oid)
        self.canvas.tag_lower("grid")

    def transform(self, x, y, rot, fh, fv):
        if fh:
            x = -x
        if fv:
            y = -y
        r = rot % 360
        if r == 90:
            x, y = -y, x
        elif r == 180:
            x, y = -x, -y
        elif r == 270:
            x, y = y, -x
        return x, y

    def tpoint(self, obj, p):
        x, y = self.transform(p[0], p[1], obj["rot"], obj["flip_h"], obj["flip_v"])
        return obj["x"] + x, obj["y"] + y

    def _primitive_symbol(self, dtype):
        # Returns (primitives, pins_local, pin_order)
        # primitives: list of tuples: ("line", [x1,y1,x2,y2,...]) / ("oval", [x1,y1,x2,y2]) / ("poly", [...])
        if dtype == "Resistor":
            prim = [
                ("line", [-40, 0, -25, 0]),
                ("line", [25, 0, 40, 0]),
                ("line", [-25, 0, -15, -8, -5, 8, 5, -8, 15, 8, 25, 0])
            ]
            pins = [(-40, 0), (40, 0)]
            return prim, pins, ["1", "2"]

        if dtype == "Capacitor":
            prim = [
                ("line", [-40, 0, -10, 0]),
                ("line", [10, 0, 40, 0]),
                ("line", [-10, -14, -10, 14]),
                ("line", [10, -14, 10, 14])
            ]
            pins = [(-40, 0), (40, 0)]
            return prim, pins, ["1", "2"]

        if dtype == "Inductor":
            prim = [("line", [-40, 0, -30, 0]), ("line", [30, 0, 40, 0])]
            x = -30
            for _ in range(4):
                prim.append(("oval", [x, -10, x + 15, 10]))
                x += 15
            pins = [(-40, 0), (40, 0)]
            return prim, pins, ["1", "2"]

        if dtype == "Diode":
            prim = [
                ("line", [-40, 0, -20, 0]),
                ("line", [20, 0, 40, 0]),
                ("poly", [-20, -14, -20, 14, 10, 0]),
                ("line", [12, -14, 12, 14])
            ]
            pins = [(-40, 0), (40, 0)]
            return prim, pins, ["A", "K"]

        if dtype == "VSource":
            prim = [
                ("line", [-40, 0, -20, 0]),
                ("line", [20, 0, 40, 0]),
                ("oval", [-20, -20, 20, 20]),
                ("line", [-6, -6, 6, -6]),   # minus
                ("line", [0, 4, 0, 14]),     # plus vert
                ("line", [-6, 9, 6, 9])      # plus horiz
            ]
            pins = [(-40, 0), (40, 0)]
            return prim, pins, ["+", "-"]

        if dtype == "ISource":
            prim = [
                ("line", [-40, 0, -20, 0]),
                ("line", [20, 0, 40, 0]),
                ("oval", [-20, -20, 20, 20]),
                ("line", [0, 10, 0, -6]),
                ("line", [0, -6, -4, -1]),
                ("line", [0, -6, 4, -1])
            ]
            pins = [(-40, 0), (40, 0)]
            return prim, pins, ["+", "-"]

        if dtype in ("NMOS", "PMOS"):
            prim = [
                ("line", [0, -20, 0, 20]),         # channel
                ("line", [-30, 0, -10, 0]),        # gate wire
                ("line", [-10, -20, -10, 20]),     # gate bar
                ("line", [0, -20, 0, -35]),        # drain
                ("line", [0, 20, 0, 35])           # source
            ]
            if dtype == "PMOS":
                prim.append(("oval", [-14, -4, -6, 4]))  # gate bubble
            pins = [(0, -35), (-30, 0), (0, 35)]  # D,G,S
            return prim, pins, ["D", "G", "S"]

        return [], [], []

    def draw_device(self, oid):
        obj = self.objects[oid]
        prim, pins, _ = self._primitive_symbol(obj["dtype"])

        for p in prim:
            kind, pts = p
            if kind == "line":
                out = []
                for i in range(0, len(pts), 2):
                    gx, gy = self.tpoint(obj, (pts[i], pts[i + 1]))
                    out.extend([gx, gy])
                it = self.canvas.create_line(*out, width=2, fill="black")
                obj["items"].append(it)
            elif kind == "poly":
                out = []
                for i in range(0, len(pts), 2):
                    gx, gy = self.tpoint(obj, (pts[i], pts[i + 1]))
                    out.extend([gx, gy])
                it = self.canvas.create_polygon(*out, outline="black", fill="", width=2)
                obj["items"].append(it)
            elif kind == "oval":
                p1 = self.tpoint(obj, (pts[0], pts[1]))
                p2 = self.tpoint(obj, (pts[2], pts[3]))
                x1, y1 = min(p1[0], p2[0]), min(p1[1], p2[1])
                x2, y2 = max(p1[0], p2[0]), max(p1[1], p2[1])
                it = self.canvas.create_oval(x1, y1, x2, y2, outline="black", width=2)
                obj["items"].append(it)

        # draw connection pin dots
        for pin in pins:
            gx, gy = self.tpoint(obj, pin)
            it = self.canvas.create_oval(gx - 2, gy - 2, gx + 2, gy + 2, fill="black", outline="black")
            obj["items"].append(it)

        # instance label
        lx, ly = self.tpoint(obj, (0, 48))
        txt = self.canvas.create_text(lx, ly, text=obj["name"], fill="black", font=("TkDefaultFont", 10, "bold"))
        obj["items"].append(txt)

    def device_pin_coords(self, obj):
        _, pins, order = self._primitive_symbol(obj["dtype"])
        coords = [self.tpoint(obj, p) for p in pins]
        coords = [(int(round(x)), int(round(y))) for x, y in coords]
        return coords, order

    def generate_netlist(self):
        uf = UnionFind()
        points = set()

        # Wires union
        for obj in self.objects.values():
            if obj["kind"] == "wire":
                p1 = (int(obj["p1"][0]), int(obj["p1"][1]))
                p2 = (int(obj["p2"][0]), int(obj["p2"][1]))
                points.add(p1)
                points.add(p2)
                uf.union(p1, p2)

        # Add device pins
        devs = []
        for obj in self.objects.values():
            if obj["kind"] == "device":
                pins, order = self.device_pin_coords(obj)
                for p in pins:
                    points.add(p)
                    uf.add(p)
                devs.append((obj, pins, order))

        # Net naming
        reps = {}
        idx = 1
        for p in sorted(points):
            r = uf.find(p)
            if r not in reps:
                reps[r] = f"N{idx:03d}"
                idx += 1

        # Emit netlist
        lines = ["* Generated netlist"]
        for obj, pins, order in devs:
            nets = [reps[uf.find(p)] for p in pins]
            name = obj["name"]
            dtype = obj["dtype"]

            if dtype in ("NMOS", "PMOS"):  # D G S
                model = "NMOS" if dtype == "NMOS" else "PMOS"
                lines.append(f"{name} {nets[0]} {nets[1]} {nets[2]} {model}")
            else:  # two-pin devices
                lines.append(f"{name} {nets[0]} {nets[1]} {dtype}")

        txt = "\n".join(lines)

        win = tk.Toplevel(self.root)
        win.title("Netlist")
        t = tk.Text(win, width=90, height=28)
        t.pack(fill="both", expand=True)
        t.insert("1.0", txt)
        t.config(state="normal")


if __name__ == "__main__":
    root = tk.Tk()
    app = SchematicApp(root)
    root.bind("<Configure>", lambda e: app._draw_grid() if e.widget == root else None)
    root.mainloop()