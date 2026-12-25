"""中文界面通用控件。只显示本地数据，不接触游戏窗口。"""
import tkinter as tk
from tkinter import ttk, messagebox

BG, PAPER, NIGHT = "#eaf0f4", "#ffffff", "#132e43"
INK, META, LINE = "#18394d", "#4e6778", "#cbdbe3"
ACCENT, PALE, VIVID = "#006f69", "#dcf4ef", "#85ecdf"
DANGER, ROSE, WARN, SAND = "#a02838", "#ffeaed", "#7c4810", "#fff1d3"
LILAC, PURPLE = "#ede7f7", "#614896"
FONT = "Microsoft YaHei UI"


def font(size=14, bold=False):
    return (FONT, -size, "bold" if bold else "normal")


def label(parent, text="", color=INK, size=14, bold=False, **kw):
    kw.setdefault("bg", parent.cget("bg"))
    kw.setdefault("anchor", "w")
    kw.setdefault("justify", "left")
    return tk.Label(parent, text=text, fg=color, font=font(size, bold), bd=0, **kw)


def button(parent, text, command, primary=False, danger=False, **kw):
    bg = ACCENT if primary else ROSE if danger else "#e7eff4"
    fg = PAPER if primary else DANGER if danger else INK
    kw.setdefault("padx", 13)
    kw.setdefault("pady", 7)
    kw.setdefault("font", font(14, primary or danger))
    return tk.Button(parent, text=text, command=command, bg=bg, fg=fg,
                     activebackground=("#005752" if primary else "#ffd9de" if danger else "#d7e6ee"),
                     activeforeground=fg, disabledforeground="#8194a0",
                     bd=0, relief="flat", cursor="hand2", takefocus=True,
                     highlightthickness=1, highlightbackground=bg,
                     highlightcolor="#2089ce", **kw)


def check(parent, text, variable, command=None, **kw):
    bg = parent.cget("bg")
    return tk.Checkbutton(parent, text=text, variable=variable, command=command,
                          font=font(), bg=bg, fg=INK, activebackground=bg,
                          activeforeground=ACCENT, selectcolor=PAPER, bd=0,
                          anchor="w", cursor="hand2", **kw)


def entry(parent, var, width=8):
    return tk.Entry(parent, textvariable=var, width=width, font=font(15),
                    bg=PAPER, fg=INK, relief="flat", bd=4, highlightthickness=1,
                    highlightbackground=LINE, highlightcolor=ACCENT)


def combo(parent, values, var, width=14):
    field = ttk.Combobox(parent, state="readonly", textvariable=var, values=values,
                         font=font(14), width=width, height=9)
    # 翻页时不允许滚轮悄悄改变买卖动作、保留件数或登记格号。
    field.bind("<MouseWheel>", lambda event: "break")
    return field


class ScrollPage(tk.Frame):
    """小尺寸桌面可纵横滚动。控件不随滚动区域压扁。"""

    def __init__(self, parent):
        super().__init__(parent, bg=PAPER)
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)
        c = self.canvas = tk.Canvas(self, bg=PAPER, highlightthickness=0, borderwidth=0)
        self.v = ttk.Scrollbar(self, command=c.yview)
        self.h = ttk.Scrollbar(self, orient="horizontal", command=c.xview)
        c.configure(yscrollcommand=self.v.set, xscrollcommand=self.h.set)
        c.grid(row=0, column=0, sticky="nsew")
        self.body = tk.Frame(c, bg=PAPER)
        self.window = c.create_window(0, 0, anchor="nw", window=self.body)
        c.bind("<Configure>", self._resize)
        self.body.bind("<Configure>", self._resize)

    def _resize(self, event=None):
        c, page = self.canvas, self.body
        w, h = c.winfo_width(), c.winfo_height()
        rw, rh = page.winfo_reqwidth(), page.winfo_reqheight()
        if rw > w:
            self.h.grid(row=1, column=0, sticky="ew")
        else:
            self.h.grid_remove()
        if rh > h:
            self.v.grid(row=0, column=1, sticky="ns")
        else:
            self.v.grid_remove()
        c.itemconfigure(self.window, width=max(w, rw))
        c.configure(scrollregion=(0, 0, max(w, rw), max(h, rh)))


class Search(tk.Frame):
    """按姓名的一部分筛选，允许直接手输未收录的完整名字。"""

    def __init__(self, parent, names, submit):
        super().__init__(parent, bg=parent.cget("bg"))
        self.names = sorted(set(names))
        self.value = tk.StringVar(self)
        self.entry = field = entry(self, self.value, width=21)
        field.pack(side="left", fill="x", expand=True)
        self.toggle = button(self, "▾", self._toggle, padx=10, pady=3)
        self.toggle.pack(side="left", fill="y")
        self.suggestions = tk.Listbox(parent.winfo_toplevel(), font=font(),
                                     background=PAPER, foreground=INK, exportselection=False,
                                     bd=1, highlightbackground=LINE, selectbackground=ACCENT,
                                     activestyle="none", takefocus=False)
        self.suggestions.bind("<ButtonRelease-1>", self._accept)
        self.suggestions.bind("<Return>", self._accept)
        self.suggestions.bind("<Escape>", self.hide)
        self.suggestions.bind("<FocusOut>", self._blur)
        field.bind("<KeyRelease>", self._filter)
        field.bind("<Down>", self._down)
        field.bind("<Return>", lambda event: (self.hide(), submit(), "break")[-1])
        field.bind("<Escape>", self.hide)
        field.bind("<FocusOut>", self._blur)
        field.bind("<Unmap>", self.hide)

    def _blur(self, event):
        def done():
            try:
                if self.focus_get() not in (self.entry, self.suggestions, self.toggle):
                    self.hide()
            except (tk.TclError, KeyError):
                self.hide()
        self.after_idle(done)

    def _down(self, event):
        if not self.suggestions.winfo_ismapped():
            self._filter()
        if self.suggestions.size():
            self.suggestions.focus_set()
            self.suggestions.selection_set(0)
            self.suggestions.activate(0)
        return "break"

    def _accept(self, event):
        sel = self.suggestions.curselection()
        if sel:
            self.value.set(self.suggestions.get(sel[0]))
            self.entry.focus_set()
            self.entry.icursor("end")
        self.hide()
        return "break"

    def _toggle(self):
        if self.suggestions.winfo_ismapped():
            self.hide()
        else:
            self.entry.focus_set()
            self._filter()

    def _filter(self, event=None):
        if event and event.keysym in {"Escape", "Return", "Down", "Tab", "Shift_L", "Shift_R"}:
            return
        if self.entry["state"] == "disabled":
            return
        key = self.value.get().strip().casefold()
        matches = [n for n in self.names if key in n.casefold()]
        box = self.suggestions
        box.delete(0, "end")
        if not matches:
            self.hide()
            return
        box.insert("end", *matches)
        root = self.winfo_toplevel()
        x = self.winfo_rootx() - root.winfo_rootx()
        y = self.winfo_rooty() - root.winfo_rooty()
        room = root.winfo_height() - y - self.winfo_height() - 5
        height = min(200, len(matches)*23 + 6)
        if room < height and y > room:
            height = min(height, y - 2)
            y -= height + 1
        else:
            height = min(height, room)
            y += self.winfo_height()
        if height < 20:
            self.hide()
            return
        box.place(x=x, y=y, height=height, width=self.winfo_width())
        box.lift()

    def hide(self, event=None):
        self.suggestions.place_forget()


def image_dialog(parent, path, name=None, done=None):
    """本地截图上的矩形经比例换算返回原图半开区间，不更改原图。"""
    from PIL import Image, ImageTk
    try:
        with Image.open(path) as image:
            w, h = image.size
            scale = min(1, (parent.winfo_screenwidth()-120)/w,
                        (parent.winfo_screenheight()-260)/h)
            if scale <= 0:
                raise ValueError("当前屏幕空间不足。")
            dw, dh = max(1, round(w*scale)), max(1, round(h*scale))
            shown = image.convert("RGB").resize((dw, dh), Image.Resampling.LANCZOS)
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        messagebox.showerror("打不开截图", str(exc), parent=parent)
        return
    panel = tk.Toplevel(parent, bg=PAPER)
    panel.title("框选本地截图" if done else "格位预览")
    panel.transient(parent)
    panel.resizable(False, False)
    if done:
        hint = "请沿金币外沿框选，避开角色和特效。" if name == "地面金币" else "请框住完整姓名，两边留少许空白。"
        label(panel, f"{name}　{hint}", ACCENT, 14, True).pack(anchor="w", padx=14, pady=10)
    c = tk.Canvas(panel, width=dw, height=dh, highlightthickness=0, bg=NIGHT)
    c.image = ImageTk.PhotoImage(shown, master=panel)
    c.create_image(0, 0, anchor="nw", image=c.image)
    c.pack()
    footer = tk.Frame(panel, bg=PAPER)
    footer.pack(fill="x", padx=12, pady=10)
    button(footer, "取消" if done else "关闭", panel.destroy).pack(side="right")
    if done:
        c.configure(cursor="crosshair")
        a = [0, 0]
        selected = []
        shape = c.create_rectangle(0, 0, 0, 0, outline="#35ffe7", width=2)

        def start(e):
            selected.clear()
            approve.configure(state="disabled")
            a[:] = e.x, e.y
            c.coords(shape, *a, *a)

        def change(e):
            x = min(dw, max(0, e.x))
            y = min(dh, max(0, e.y))
            c.coords(shape, *a, x, y)
            l, r = sorted((a[0], x))
            t, b = sorted((a[1], y))
            if r-l >= 5 and b-t >= 4:
                selected[:] = (round(l*w/dw), round(t*h/dh), round(r*w/dw), round(b*h/dh))
                approve.configure(state="normal")
            else:
                selected.clear()
                approve.configure(state="disabled")

        def save():
            if selected:
                panel.destroy()
                done(tuple(selected))

        approve = button(footer, "使用选区", save, primary=True)
        approve.configure(state="disabled")
        approve.pack(side="right", padx=10)
        c.bind("<ButtonPress-1>", start)
        c.bind("<B1-Motion>", change)
        c.bind("<ButtonRelease-1>", change)
    panel.bind("<Escape>", lambda event: panel.destroy())
    panel.grab_set()
    panel.wait_window()
