"""卫戍协议小助手桌面界面。Tk 只在主线程更新。"""
from copy import deepcopy
import tkinter as tk
from tkinter import ttk, messagebox

from app.rules import settings
from .widgets import (PAPER, BG, INK, META, LINE, ACCENT, PALE, NIGHT, VIVID,
                      DANGER, SAND, WARN, FONT, font, button, label, ScrollPage)
from .pages import Pages
from .tools import Tools

NAV = ("自动买卖", "阵容推荐", "敌人预测", "站位推荐")
SECTIONS = ("目标干员", "卫戍运营", "整备区", "装备管理", "保护设置", "安全测试", "运行记录")
OPTIONS = ("clear_gear", "balance", "collect", "skip_coins", "turbo", "use_coin_gear")


class App(Pages, Tools):
    def __init__(self, root, service, config, operators, items):
        self.root, self.service = root, service
        self.offline = bool(getattr(service, "offline", False))
        self.operators, self.items = list(operators), list(items)
        data = settings(config)
        self.start_hotkey, self.stop_hotkey = data["start_hotkey"], data["stop_hotkey"]
        self.targets, self.earn_targets, self.keep = data["targets"], data["earn_targets"], data["keep"]
        self.initial, self.locks = data["initial"], data["locks"]
        self.gear_holders = dict(data.get("gear_holders", {}))
        self.gear_holder_items = {k: list(v) for k, v in data.get("gear_holder_items", {}).items()}
        self.fields = {k: tk.BooleanVar(root, data[k]) for k in OPTIONS}
        self.fields.update({k: tk.StringVar(root, str(data[k])) for k in ("low", "high", "refill", "limit", "earn_mode")})
        self.selected = {i: tk.BooleanVar(root, i in data["slots"]) for i in range(1, 11)}
        self.busy, self.modal = False, False
        self.preview_path = ""
        self.scan_valid = False
        self.bench = ["待识别"] * 10
        self.equipment = []
        self.scanned_bench = {}
        self.current = SECTIONS[0]
        self.module = NAV[0]
        self._disabled = {}
        self._pending_poll = None
        self._setup_window()
        self._build_shell()
        self._append("界面就绪。你可以先用“安全测试”检测本地截图。")
        self._append("已离线，真实快捷键和游戏连接均已关闭。可以检测本地截图或运行模拟。" if self.offline else
                     f"{self.start_hotkey} 启动后会实际操作游戏，{self.stop_hotkey} 立即停止。实机速度尚未验收。")
        self.show(self.current)
        self._pending_poll = root.after(80, self._poll)
        root.bind("<Destroy>", self._on_destroy, add="+")

    def _setup_window(self):
        r = self.root
        r.title("卫戍协议小助手  v0.1" + ("  ·  离线预览" if self.offline else ""))
        r.configure(bg=BG)
        w, h = r.winfo_screenwidth(), r.winfo_screenheight()
        desired = (min(1100, max(800, w-60)), min(754, max(510, h-100)))
        r.minsize(min(820, desired[0]), min(530, desired[1]))
        r.geometry(f"{desired[0]}x{desired[1]}+{max(0, (w-desired[0])//2)}+{max(0, (h-desired[1]-50)//2)}")
        r.option_add("*TCombobox*Listbox.font", f"{{{FONT}}} -14")
        style = ttk.Style(r)
        style.configure("TCombobox", padding=4, arrowsize=14)
        r.bind("<MouseWheel>", self._scroll, add="+")

    def _build_shell(self):
        top = tk.Frame(self.root, bg=NIGHT, pady=0)
        top.pack(fill="x")
        emblem = tk.Canvas(top, width=35, height=36, bg=NIGHT, highlightthickness=0)
        emblem.create_polygon(3, 7, 17, 2, 31, 7, 31, 22, 17, 34, 3, 22,
                              fill="#005e62", outline=VIVID, width=2)
        emblem.create_polygon(9, 12, 17, 8, 25, 12, 25, 21, 17, 28, 9, 21, fill=VIVID)
        emblem.create_polygon(14, 16, 17, 13, 20, 16, 20, 20, 17, 23, 14, 20, fill=NIGHT)
        emblem.pack(side="left", padx=(15, 8), pady=12)
        label(top, "卫戍协议小助手", PAPER, 19, True).pack(side="left")
        label(top, "v0.1", "#a5c1d1", 13).pack(side="left", padx=8)
        self.modules = {}
        for name in reversed(NAV):
            b = tk.Button(top, text=name, font=font(14), bg=NIGHT, fg="#bad2e0",
                          activebackground="#24495e", activeforeground=PAPER,
                          bd=0, relief="flat", padx=14, cursor="hand2",
                          command=lambda n=name: self.open_module(n))
            b.pack(side="right", fill="y", padx=4)
            self.modules[name] = b

        footer = tk.Frame(self.root, bg=SAND, pady=6, padx=14)
        footer.pack(fill="x", side="bottom")
        label(footer, "离线预览　·　已禁用游戏连接和真实快捷键　·　仅本地测试" if self.offline else
              f"实机性能待验收　·　{self.start_hotkey} 会操作游戏　·　自动操作存在账号处罚风险",
              WARN, 13).pack(side="left")
        self.footer_gear = label(footer, "", WARN, 13, True)
        self.footer_gear.pack(side="right")
        self.fields["clear_gear"].trace_add("write", self._gear_status)
        self._gear_status()

        bar = tk.Frame(self.root, bg=PAPER, padx=16, pady=10)
        bar.pack(fill="x", padx=1)
        self.start_button = self._game_button(bar, "实机已禁用" if self.offline else f"{self.start_hotkey}  开始 / 暂停",
                                              "start", primary=True)
        self.stop_button = button(bar, "停止测试" if self.offline else f"{self.stop_hotkey}  立即停止",
                                  lambda: self.command("stop"), danger=True)
        self.stop_button.pack(side="right")
        self.start_button.pack(side="right", padx=8)
        self.save_button = button(bar, "保存设置", lambda: self.command("save"))
        self.save_button.pack(side="right", padx=(7, 0))
        self.state_label = label(bar, self._idle_text(), ACCENT, 14, True, bg=PALE, padx=9, pady=6)
        self.state_label.pack(side="left", padx=(0, 10))
        self.status = label(bar, "可在安全测试里检查本地截图。" if self.offline else
                            "只看画面，直接点下方“自动截图识别”（无需切游戏）。", INK, 14,
                            wraplength=400, height=2)
        self.status.pack(side="left", expand=True, fill="x")
        bar.bind("<Configure>", lambda e: self.status.configure(wraplength=max(260, e.width-525)))

        self.shell = tk.Frame(self.root, bg=PAPER)
        self.shell.pack(fill="both", expand=True, padx=12, pady=10)
        self.sidebar = side = tk.Frame(self.shell, bg="#f4f8fa")
        side.pack(fill="y", side="left")
        label(side, "自动买卖", META, 13, True).pack(pady=(10, 6), padx=18, anchor="w")
        self.tabs = {}
        for name in SECTIONS:
            b = tk.Button(side, text=name, padx=17, pady=4, width=9, bd=0, relief="flat",
                          anchor="w", cursor="hand2", activeforeground=ACCENT,
                          activebackground=PALE, command=lambda n=name: self.show(n))
            self.tabs[name] = b
            b.pack(fill="x", padx=7, pady=1)
        self.pages = {}
        stage = tk.Frame(self.shell, bg=PAPER)
        stage.pack(fill="both", expand=True)
        for name, draw in zip(SECTIONS, (self._targets, self._earn, self._bench, self._gear,
                                         self._settings, self._tests, self._logs)):
            page = ScrollPage(stage)
            self.pages[name] = page
            draw(page.body)
        self.placeholder = tk.Frame(self.root, bg=PAPER)
        center = tk.Frame(self.placeholder, bg=PAPER)
        center.place(relx=.5, rely=.5, anchor="center")
        self.later_title = label(center, "", INK, 21, True, anchor="center")
        self.later_title.pack(pady=8)
        label(center, "后续赛季模块敬请期待", META, 15).pack()
        button(center, "回到自动买卖", lambda: self.open_module(NAV[0])).pack(pady=22)

    def _idle_text(self):
        return "离线预览" if self.offline else "待机"

    def _game_button(self, parent, title, mode, **kw):
        return button(parent, title, lambda: self.command(mode),
                      state="disabled" if self.offline else "normal", **kw)

    def _ask(self, title, question, **kwargs):
        previous, self.modal = self.modal, True
        try:
            return messagebox.askyesno(title, question, **kwargs)
        finally:
            self.modal = previous

    def _gear_status(self, *args):
        on = self.fields["clear_gear"].get()
        self.footer_gear.configure(text="自动卖装备已开启" if on else "自动卖装备已关闭",
                                   fg=DANGER if on else WARN)

    def _scroll(self, event):
        if self.module != NAV[0] or self.modal:
            return
        if isinstance(event.widget, (tk.Text, tk.Listbox)):
            return
        if isinstance(event.widget, ttk.Combobox):
            return "break"
        if (self.target_search.suggestions.winfo_ismapped()
                or self.earn_search.suggestions.winfo_ismapped()
                or self.gear_search.suggestions.winfo_ismapped()):
            return
        canvas = self.pages[self.current].canvas
        if canvas.yview()[1]-canvas.yview()[0] < .999:
            canvas.yview_scroll(-1 if event.delta > 0 else 1, "units")

    def _hide_search(self):
        self.target_search.hide()
        self.earn_search.hide()
        self.gear_search.hide()

    def open_module(self, name):
        self._hide_search()
        self.module = name
        for title, b in self.modules.items():
            selected = title == name
            b.configure(bg="#1a4558" if selected else NIGHT, fg=VIVID if selected else "#c5d8e4",
                        font=font(14, selected))
        if name == NAV[0]:
            self.placeholder.pack_forget()
            if not self.shell.winfo_manager():
                self.shell.pack(fill="both", expand=True, padx=12, pady=10)
        else:
            self.shell.pack_forget()
            self.later_title.configure(text=name)
            self.placeholder.pack(fill="both", expand=True, padx=12, pady=10)

    def show(self, name):
        self.open_module(NAV[0])
        if name != self.current:
            self.pages[self.current].pack_forget()
        self.current = name
        self.pages[name].pack(fill="both", expand=True)
        self.pages[name].canvas.yview_moveto(0)
        for title, b in self.tabs.items():
            selected = title == name
            b.configure(fg=ACCENT if selected else META, bg=PALE if selected else "#f4f8fa",
                        font=font(15, selected))

    def feedback(self, text):
        text = str(text).replace("\n", " ")
        if not self.busy:
            self.state_label.configure(text=self._idle_text(),fg=ACCENT,bg=PALE)
        self.status.configure(text=text if len(text) <= 32 else text[:23]+"… 详见记录",fg=INK,font=font(14))
        self._append(text)

    def _blocked(self, page, text):
        self.show(page)
        self.state_label.configure(text="未启动",fg=PAPER,bg=DANGER)
        self.status.configure(text=text,fg=DANGER,font=font(14,True))
        self._append("未启动。"+text)

    def _readout(self, scan):
        self.scan_valid=scan["stable"]
        if self.current=="安全测试":
            self.show("目标干员")
        if not self.scan_valid:
            self.scan_info.configure(text="画面未读清，不能导入卡名。请等商店停稳后重新识别。",fg=WARN)
            return
        state="免费三选一" if scan["kind"]=="choice" else ("本次刷新免费" if scan["free"] else "未确认 FREE")
        balance=scan["money"] if scan["money"] is not None else "待核对"
        empty="、".join(scan["empty"]) or "未发现"
        gear="、".join(scan["gear"]) or "未发现"
        extra="　部分格待核对" if scan["uncertain"] else ""
        text=f"{scan['source']}　{state}　金币 {balance}　干员空格 {empty}　有装备的格 {gear}{extra}"
        self.scan_info.configure(text=text,fg=ACCENT)

    def get_config(self):
        data = {k:v.get() for k,v in self.fields.items()}
        slots = [i for i,v in self.selected.items() if v.get()]
        slot_keys = {str(i) for i in slots} | set(self.initial)
        holders = {k: v for k, v in self.gear_holders.items() if k not in slot_keys}
        holder_items = {k: list(v) for k, v in self.gear_holder_items.items() if k in holders}
        data.update(start_hotkey=self.start_hotkey, stop_hotkey=self.stop_hotkey,
                    targets=deepcopy(self.targets), earn_targets=deepcopy(self.earn_targets),
                    slots=slots,
                    initial=dict(self.initial), locks=dict(self.locks),
                    gear_holders=holders, gear_holder_items=holder_items,
                    keep=dict(self.keep))
        for k in ("low", "high", "limit"):
            val = str(data[k]).strip()
            if not (val.isascii() and val.isdigit()):
                raise ValueError("保护设置中的余额上下限和刷新上限请填非负整数。")
        return settings(data)

    def command(self, mode, **kwargs):
        if mode == "stop" or (mode == "start" and self.busy):
            # 停止和暂停不能被无效输入或弹窗挡住。
            self.service.command("stop")
            return
        if self.busy or self.modal or self.root.grab_current() is not None:
            return
        if self.offline and mode not in {"file", "save", "simulate", "template", "unlock", "clear_state"}:
            self.feedback("离线预览不会连接游戏。可用本地截图或模拟测试。")
            return
        if mode in {"start", "refresh", "benchmark", "preview", "choice", "audit"} and hasattr(self.service, "generation"):
            # 确认框打开期间若收到 F9，关闭后也不能启动先前排队的动作。
            kwargs.setdefault("generation", self.service.generation)
        self._hide_search()
        try:
            cfg = self.get_config()
            if mode == "file" and not kwargs.get("path"):
                path = self._pick_file()
                if not path:
                    return
                kwargs["path"] = path
            if mode == "start":
                if cfg["earn_mode"] == "focus":
                    if not any(t["enabled"] for t in cfg["earn_targets"]):
                        self._blocked("卫戍运营", "请先在「卫戍运营」启用至少一名运营干员。")
                        return
                elif cfg["earn_mode"] == "mix":
                    if not any(t["enabled"] for t in cfg["targets"]) and not any(t["enabled"] for t in cfg["earn_targets"]):
                        self._blocked("目标干员", "请先在「目标干员」或「卫戍运营」启用至少一名干员。")
                        return
                else:
                    if not any(t["enabled"] for t in cfg["targets"]):
                        if self.target_search.value.get().strip():
                            tip="名字已填好，请点“添加干员”。"
                        elif self.targets:
                            tip="请勾选至少一名要买的干员。"
                        else:
                            tip="还没添加目标。只看画面请点“自动截图识别”。"
                        self._blocked("目标干员",tip)
                        return
                    if cfg["earn_mode"] == "auto" and not any(t["enabled"] for t in cfg["earn_targets"]) and not cfg["refill"]:
                        self._blocked("卫戍运营", "已开启低金币自动切来运营，请先启用至少一名运营干员。")
                        return
                if not set(cfg["slots"])-set(map(int, self.locks)):
                    self._blocked("整备区","请勾选允许操作的干员格，再点开始。")
                    return
                if set(map(int, self.initial)) - set(cfg["slots"]):
                    self._blocked("整备区","有登记落在未勾选格，请先核对。")
                    return
            if mode in ("simulate", "benchmark"):
                self.show("运行记录")
            self.service.command(mode, cfg, **kwargs)
            self._apply_messages()
        except (ValueError, RuntimeError, OSError) as exc:
            if mode=="start":
                self._blocked("保护设置",str(exc))
            else:
                self.feedback(str(exc))

    def _set_busy(self, busy):
        self.busy = bool(busy)
        self.state_label.configure(text="处理中" if busy else self._idle_text(), bg=PALE if not busy else SAND,
                                   fg=ACCENT if not busy else WARN)
        self.save_button.configure(state="disabled" if busy else "normal")
        if not busy:
            for widget, state in self._disabled.items():
                if widget.winfo_exists():
                    widget.configure(state=state)
            self._disabled.clear()
            self._draw_bench()
            return
        self._hide_search()
        self._disabled = {w: state for w, state in self._disabled.items() if w.winfo_exists()}
        widgets = list(self.pages.values())
        while widgets:
            w = widgets.pop()
            widgets.extend(w.winfo_children())
            if isinstance(w, (tk.Entry, ttk.Combobox, tk.Checkbutton, tk.Button)) and w not in self._disabled:
                if w is self.view_button:
                    continue
                self._disabled[w] = str(w["state"])
                w.configure(state="disabled")

    def _poll(self):
        try:
            self._apply_messages()
        finally:
            if self.root.winfo_exists():
                self._pending_poll = self.root.after(80, self._poll)

    def _apply_messages(self):
        redraw_targets = redraw_earn = redraw_bench = redraw_gear = False
        new_busy = self.busy
        pending_audit = None
        for event in self.service.poll():
            if "busy" in event:
                new_busy = bool(event["busy"])
            if event.get("mode") in {"preview","file","choice","refresh","start","audit"}:
                self.scan_valid=False
                self.scan_info.configure(text="正在等待新画面…",fg=META)
                for card in self.cards:
                    card.configure(text="待识别",fg=PAPER,cursor="")
            if "status" in event:
                self.status.configure(fg=DANGER if event.get("reason") else INK,font=font(14))
                if event.get("reason") and not self.scan_valid:
                    self.scan_info.configure(text="本次未能完成，详情见运行记录。",fg=WARN)
                status = str(event["status"]).replace("\n", " ")
                if event.get("reason"):
                    status += "，" + str(event["reason"]).replace("\n", " ")
                if len(status) > 32:
                    self.status.configure(text=status[:23]+"… 详见记录")
                    if not event.get("log"):
                        self._append(status)
                else:
                    self.status.configure(text=status)
            if event.get("log"):
                self._append(event["log"])
            if "preview_path" in event:
                self.preview_path = event["preview_path"]
                self.preview_hint.configure(text="定位图就绪，可打开核对。")
            if "readout" in event:
                self._readout(event["readout"])
            elif "cards" in event:
                self.scan_valid=False
                self.scan_info.configure(text="自动买卖中的商店结果。空白处可能是未命中目标的卡。",fg=META)
            if "cards" in event:
                mode = self.fields["earn_mode"].get()
                pool = (self.earn_targets if mode == "focus" else
                        self.targets + self.earn_targets if mode in ("auto", "mix") else self.targets)
                for w, text in zip(self.cards, event["cards"]):
                    hit = any(r["enabled"] and r["name"] == text for r in pool)
                    selectable=self.scan_valid and text and text!="确认购买" and text not in self.items
                    w.configure(text=text or "—", fg=VIVID if hit else PAPER,
                                cursor="hand2" if selectable else "")
            if "bench" in event and len(event["bench"]) == 10:
                updated = list(event["bench"])
                if updated != self.bench:
                    self.bench = updated
                    redraw_bench = True
            if "equipment" in event and list(event["equipment"]) != self.equipment:
                self.equipment = list(event["equipment"])
                redraw_gear = True
            for key in ("initial", "locks"):
                if key in event:
                    positions = {str(k):v for k,v in event[key].items()}
                    if getattr(self, key) != positions:
                        setattr(self, key, positions)
                        redraw_targets = redraw_earn = redraw_bench = True
            if "gear_holders" in event:
                self.gear_holders = {str(k): int(v) for k, v in event["gear_holders"].items()}
                redraw_bench = redraw_gear = True
            if "gear_holder_items" in event:
                self.gear_holder_items = {str(k): list(v) for k, v in event["gear_holder_items"].items()}
                redraw_bench = redraw_gear = True
            if event.get("auto_cleared_slots"):
                for slot in event["auto_cleared_slots"]:
                    i = int(slot)
                    if 1 <= i <= 10 and str(i) not in self.locks:
                        self.selected[i].set(True)
                redraw_bench = True
            if event.get("disable"):
                for rec in self.targets:
                    if rec["name"] == event["disable"] and rec["enabled"]:
                        rec["enabled"] = False
                        redraw_targets = True
                for rec in self.earn_targets:
                    if rec["name"] == event["disable"] and rec["enabled"]:
                        rec["enabled"] = False
                        redraw_earn = True
            if "audit" in event:
                pending_audit = event["audit"]
        if redraw_targets:
            self._draw_targets()
        if redraw_earn:
            self._draw_earn()
        if redraw_bench:
            self._draw_bench()
        if redraw_gear:
            self._draw_gear()
        if self.busy != new_busy or (new_busy and (redraw_targets or redraw_earn or redraw_gear)):
            self._set_busy(new_busy)
        if pending_audit is not None:
            self._apply_audit(pending_audit)

    def _on_destroy(self, event):
        if event.widget is self.root and self._pending_poll:
            self.root.after_cancel(self._pending_poll)
            self._pending_poll = None
