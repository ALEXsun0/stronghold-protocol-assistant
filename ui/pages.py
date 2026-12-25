"""自动买卖各面板。目标与权限分开，启动前清楚说明哪些动作会消耗金币。"""
from collections import Counter, defaultdict
from functools import partial
import tkinter as tk

from app.rules import ACTIONS, KEEP, SELL, STACK
from .widgets import (BG, PAPER, INK, META, ACCENT, PALE, NIGHT, VIVID, SAND,
                      WARN, DANGER, LILAC, PURPLE, label, button,
                      check, combo, entry, Search)

EARN_MODE_LABELS = (
    ("off", "关闭"),
    ("mix", "边刷边运营（多管齐下）"),
    ("auto", "低金币自动切来运营"),
    ("focus", "专注只刷卫戍运营"),
)
EARN_LABEL_TO_MODE = {label_text: code for code, label_text in EARN_MODE_LABELS}
EARN_MODE_TO_LABEL = {code: label_text for code, label_text in EARN_MODE_LABELS}


def row(parent, gap=7, **kw):
    f = tk.Frame(parent, bg=kw.pop("bg", parent.cget("bg")), **kw)
    f.pack(fill="x", padx=17, pady=gap)
    return f


def heading(p, title, remark=""):
    f = row(p, (14, 6))
    label(f, title, INK, 17, True).pack(side="left")
    if remark:
        label(f, remark, META, 13).pack(side="left", padx=12)
    return f


def note(p, text, warning=False):
    f = row(p, 7, bg=SAND if warning else PALE)
    marker = WARN if warning else ACCENT
    msg = label(f, text, marker, 13, wraplength=710)
    msg.pack(fill="x", padx=10, pady=7)
    f.bind("<Configure>", lambda e: msg.configure(wraplength=max(490, e.width-28)))
    return msg


def clear(frame):
    for child in frame.winfo_children():
        child.destroy()


class Pages:
    def _targets(self, p):
        f = heading(p, "商店识别", "点卡名填入搜索框")
        if self.offline:
            self.scan_button=button(f, "检测本地截图", lambda: self.command("file"), primary=True, pady=5)
        else:
            self.scan_button=self._game_button(f, "自动截图识别（只读）", "preview", primary=True, pady=5)
        self.scan_button.pack(side="right")
        self.audit_button=self._game_button(f, "一键盘点备战区和装备", "audit", pady=5)
        self.audit_button.pack(side="right", padx=(0, 8))
        self.scan_info=label(row(p,(0,3)), "选择一张完整游戏截图，不连接游戏。" if self.offline else
                             "只读识别无需切游戏；“一键盘点”需切回游戏 3～5 秒，挨个看详情，绝不买卖。",
                             ACCENT, 13, wraplength=670)
        self.scan_info.pack(anchor="w")
        deck = row(p, (2, 6), bg=NIGHT)
        self.cards = []
        for i in range(6):
            deck.columnconfigure(i, weight=1, uniform="cards")
            block = tk.Frame(deck, bg="#203f55", padx=8, pady=6)
            block.grid(row=0, column=i, padx=(2, 1), pady=2, sticky="nsew")
            label(block, f"第 {i+1} 槽", "#bfd2df", 12, bg="#203f55").pack(anchor="w")
            item = label(block, "待识别", PAPER, 14, True, wraplength=97)
            item.configure(bg="#203f55")
            item.pack(anchor="w", pady=(2, 0),fill="x")
            for widget in (item,block):
                widget.bind("<Button-1>",lambda event,slot=i:self._pick_card(slot))
            self.cards.append(item)
        f = heading(p, "目标干员", f"输入一两个字搜索，也能手输全名。已收录 {len(self.operators)} 名")
        self.target_count = label(f, "", ACCENT, 13, True)
        self.target_count.pack(side="right")
        f = row(p, (4, 9))
        self.target_search = Search(f, self.operators, self._add_target)
        self.target_search.pack(side="left", fill="x", expand=True)
        self.new_action = tk.StringVar(self.root, value=ACTIONS[0])
        combo(f, ACTIONS, self.new_action, 14).pack(side="left", padx=8)
        button(f, "添加干员", self._add_target, primary=True).pack(side="left")
        button(f, "框选名字截图", self._name_template).pack(side="left", padx=(8, 0))
        self.target_table = row(p, (2, 4))
        self._draw_targets()
        note(p, "FREE 只表示本次刷新免费，买卡仍扣游戏金币。免费招募和新赠送的启用目标也执行所选动作。"
                "未启用或不在名单的新赠干员会自动卖出，原有干员和锁格精锐不受影响。", True)
        f = row(p, 8)
        self.target_bench_summary = label(f, "", META, 13)
        self.target_bench_summary.pack(side="left")
        button(f, "去勾选格号", lambda: self.show("整备区"), pady=5).pack(side="right")
        button(f, "清空全部状态", self._clear_all_state, pady=5).pack(side="right", padx=(0, 8))
        self.target_slot_tip = note(p, "")

    def _pick_card(self,slot):
        if self.busy or self.modal:
            return
        name=str(self.cards[slot]["text"])
        if name in ("","—","确认购买","待识别") or not self.scan_valid:
            self.feedback("还没有读清这张卡，请重新识别。")
            return
        if name in self.items:
            self.feedback("这是装备，不能添加为干员。")
            return
        self.target_search.hide()
        self.target_search.value.set(name)
        self.target_search.entry.icursor("end")
        self.feedback(f"已填入{name}，选好动作后点“添加干员”。")

    def _draw_targets(self):
        table = self.target_table
        clear(table)
        table.columnconfigure(1, weight=2)
        table.columnconfigure(3, weight=1)
        self.target_vars = []
        self.holding_labels = []
        for col, name in enumerate(("启用", "干员全名", "每次获得后的动作", "已持有 · 格号", "顺序", "管理")):
            label(table, name, META, 13, bg=BG, padx=9, pady=6, anchor="center").grid(
                row=0, column=col, sticky="nsew")
        if not self.targets:
            label(table, "还没有目标。先添加干员，再到整备区勾选允许操作的格子。",
                  META, 14, anchor="center").grid(row=1, column=0, columnspan=6,
                                               sticky="ew", pady=24)
        for j, record in enumerate(self.targets):
            n, name = j+1, record["name"]
            enabled = tk.BooleanVar(self.root, record["enabled"])
            action = tk.StringVar(self.root, record["action"])
            self.target_vars.append((enabled, action))
            enabled.trace_add("write", partial(self._target_change, j))
            action.trace_add("write", partial(self._target_change, j))
            check(table, "", enabled).grid(row=n, column=0, pady=6)
            label(table, name, INK, 14, True, wraplength=160).grid(row=n, column=1, padx=8, pady=4)
            combo(table, ACTIONS, action, 14).grid(row=n, column=2, padx=6, pady=5)
            text, color = self._holding_text(name)
            hold = label(table, text, color, 13)
            hold.grid(row=n, column=3, padx=8)
            self.holding_labels.append((name, hold))
            move = button(table, "上移", partial(self._up, j), padx=10, pady=4)
            move.grid(row=n, column=4, padx=4)
            if not j:
                move.configure(state="disabled")
            ops = tk.Frame(table, bg=PAPER)
            ops.grid(row=n, column=5, padx=4)
            if self._has_operator_state(name):
                button(ops, "清状态", partial(self._clear_operator_state, name), padx=8, pady=4).pack(side="left", padx=(0, 4))
            button(ops, "移出", partial(self._remove, j), padx=10, pady=4).pack(side="left")
        self._update_names()

    def _holding_text(self, name):
        held = sorted((i for i, v in self.initial.items() if v == name), key=int)
        locked = sorted((i for i, v in self.locks.items() if v == name), key=int)
        parts = []
        if held:
            parts.append(f"{len(held)} 只 · {'、'.join(held)} 号")
        if locked:
            parts.append(f"精锐锁定 · {'、'.join(locked)} 号")
        return ("\n".join(parts) or "—"), (PURPLE if locked else META)

    def _refresh_holdings(self):
        for name, widget in (*getattr(self, "holding_labels", ()),
                             *getattr(self, "earn_holding_labels", ())):
            if widget.winfo_exists():
                text, color = self._holding_text(name)
                widget.configure(text=text, fg=color)

    def _target_change(self, index, *args):
        checked, action = self.target_vars[index]
        self.targets[index].update(enabled=bool(checked.get()), action=action.get())
        if self.scanned_bench:
            self._sync_from_audit(announce=True)
            self._draw_bench()
            self._refresh_holdings()
        self._update_names()

    def _update_names(self):
        active = [r["name"] for r in self.targets if r["enabled"]]
        self.target_count.configure(text=f"启用 {len(active)} / {len(self.targets)}")
        if hasattr(self, "earn_count"):
            earn_active = [r["name"] for r in self.earn_targets if r["enabled"]]
            self.earn_count.configure(text=f"启用 {len(earn_active)} / {len(self.earn_targets)}")
        if hasattr(self, "initial_name"):
            names = list(dict.fromkeys([r["name"] for r in self.targets] + [r["name"] for r in self.earn_targets]))
            self.initial_name.configure(values=names)
            if self.register_name.get() not in names:
                self.register_name.set(names[0] if names else "")
        if hasattr(self, "refill_combo"):
            self.refill_combo.configure(values=[""] + active)
            if self.fields["refill"].get() not in active:
                self.fields["refill"].set("")

    def _operator_name(self, name):
        if name in self.items or name in {"地面金币", "确认购买", "待识别", "待核对", "空位", "—"}:
            self.feedback("这里要填干员全名。装备请在装备管理中设置。")
            return False
        return True

    def _add_target(self):
        if self.busy:
            return
        search = self.target_search
        name = search.value.get().strip()
        search.hide()
        names = {r["name"] for r in self.targets}
        if not name or name in names:
            self.feedback("请先填写干员全名。" if not name else f"{name} 已经在名单中。")
            return
        if not self._operator_name(name):
            return
        if name not in self.operators:
            if not self._ask("核对手输全名", f"名录中没有“{name}”。按这个完整名字添加吗？",
                                      parent=self.root, default="no"):
                return
        self.targets.append(dict(name=name, enabled=True, action=self.new_action.get()))
        if self.scanned_bench:
            self._sync_from_audit(announce=True)
            self._draw_bench()
        self._draw_targets()
        search.value.set("")
        self.feedback(f"已添加 {name}，当前动作是“{self.new_action.get()}”。")

    def _up(self, index):
        if not self.busy and index > 0:
            self.targets[index-1], self.targets[index] = self.targets[index], self.targets[index-1]
            self._draw_targets()

    def _remove(self, index):
        if self.busy:
            return
        name = self.targets[index]["name"]
        if name in self.initial.values():
            self.feedback("先在整备区核对已有干员。登记中的干员不能直接移出。")
            return
        if self._ask("移出目标", f"把“{name}”从目标名单移出吗？精锐锁格会保留。",
                               default="no", parent=self.root):
            self.targets.pop(index)
            if self.scanned_bench:
                self._sync_from_audit()
                self._draw_bench()
            self._draw_targets()

    def _earn(self, p):
        heading(p, "卫戍运营模式", "诗怀雅产金币 + 黍/逻各斯叠远见降价，支持多管齐下")
        f = row(p)
        label(f, "运行模式").pack(side="left", padx=(0, 8))
        self._syncing_earn_mode = False
        self.earn_mode_label = tk.StringVar(
            self.root, value=EARN_MODE_TO_LABEL.get(self.fields["earn_mode"].get(), "关闭"))
        self.earn_mode_combo = combo(f, [txt for _, txt in EARN_MODE_LABELS], self.earn_mode_label, 20)
        self.earn_mode_combo.pack(side="left")
        label(f, "低于").pack(side="left", padx=(14, 4))
        entry(f, self.fields["low"], 5).pack(side="left", ipady=1)
        label(f, "保命运营，高线").pack(side="left", padx=(8, 4))
        entry(f, self.fields["high"], 5).pack(side="left", ipady=1)
        label(f, "停赚防溢出", META, 13).pack(side="left", padx=(6, 0))
        self.earn_mode_hint = label(row(p, (0, 6)), "", ACCENT, 13, wraplength=620)
        self.earn_mode_hint.pack(anchor="w")
        self.earn_mode_label.trace_add("write", self._on_earn_label_change)
        self.fields["earn_mode"].trace_add("write", self._on_earn_code_change)
        self._refresh_earn_mode_hint()

        heading(p, "附赠金币与装备处理", "诗怀雅附赠的「盟约之币」自动秒拖，其余装备按装备管理规则处理")
        f = row(p)
        self.coin_gear_check = check(f, "获得「盟约之币」后自动秒拖给干员使用（绝不销毁）",
                                     self.fields["use_coin_gear"])
        self.coin_gear_check.pack(side="left")
        button(f, "去「装备管理」设销毁", lambda: self.show("装备管理"), pady=4).pack(side="right")
        note(p, "买入或合精锐诗怀雅会附赠「盟约之币」（满层投资人会多倍触发并自动 2 合 1）。"
                "开启后会自动秒拖给刚买的诗怀雅立即换钱；若备战区暂时无可控干员会先保留不拆。"
                "其他附赠装备请在「装备管理」开启自动卖装备（保留清单留空即全部按 X 销毁）。")

        f = heading(p, "卫戍运营干员", "已预置诗怀雅、黍、逻各斯（禁炎时取消勾选诗怀雅和黍即可）")
        self.earn_count = label(f, "", ACCENT, 13, True)
        self.earn_count.pack(side="right")
        f = row(p, (4, 9))
        self.earn_search = Search(f, self.operators, self._add_earn_target)
        self.earn_search.pack(side="left", fill="x", expand=True)
        self.new_earn_action = tk.StringVar(self.root, value=STACK)
        combo(f, ACTIONS, self.new_earn_action, 14).pack(side="left", padx=8)
        button(f, "添加干员", self._add_earn_target, primary=True).pack(side="left")
        self.earn_table = row(p, (2, 4))
        self._draw_earn()
        self.earn_slot_tip = note(p, "")
        note(p, "边刷边运营：低于低线专心运营，低高线间同刷（主目标优先），高线停赚。\n低金币自动切：低于低线切运营；专注运营：只买本页启用的运营干员。", True)

    def _on_earn_label_change(self, *args):
        if self._syncing_earn_mode:
            return
        code = EARN_LABEL_TO_MODE.get(self.earn_mode_label.get(), "off")
        self._syncing_earn_mode = True
        try:
            if self.fields["earn_mode"].get() != code:
                self.fields["earn_mode"].set(code)
        finally:
            self._syncing_earn_mode = False
        self._refresh_earn_mode_hint()
        if self.scanned_bench:
            self._sync_from_audit()
            self._draw_bench()
            self._refresh_holdings()

    def _on_earn_code_change(self, *args):
        if self._syncing_earn_mode:
            return
        lbl = EARN_MODE_TO_LABEL.get(self.fields["earn_mode"].get(), "关闭")
        self._syncing_earn_mode = True
        try:
            if self.earn_mode_label.get() != lbl:
                self.earn_mode_label.set(lbl)
        finally:
            self._syncing_earn_mode = False
        self._refresh_earn_mode_hint()

    def _refresh_earn_mode_hint(self):
        mode = self.fields["earn_mode"].get()
        hints = {
            "off": "当前已关闭：按「目标干员」正常买卖，仍可单独开启下方「盟约之币」自动拖用。",
            "mix": "当前为边刷边运营（多管齐下）：低于低线专心运营保命；低线～高线主目标与运营同刷（主目标优先并留坑）；达到高线暂停运营防 99 溢出。",
            "auto": "当前为自动切换：金币低于低线时自动转刷下方运营干员，涨回高线后切回「目标干员」。",
            "focus": "当前为专注运营：启动后只刷下方启用的卫戍运营干员，不受余额上下限影响。",
        }
        self.earn_mode_hint.configure(text=hints.get(mode, hints["off"]),
                                      fg=ACCENT if mode != "off" else META)

    def _draw_earn(self):
        table = self.earn_table
        clear(table)
        table.columnconfigure(1, weight=2)
        table.columnconfigure(3, weight=1)
        self.earn_vars = []
        self.earn_holding_labels = []
        for col, name in enumerate(("启用", "干员全名", "每次获得后的动作", "已持有 · 格号", "顺序", "管理")):
            label(table, name, META, 13, bg=BG, padx=9, pady=6, anchor="center").grid(
                row=0, column=col, sticky="nsew")
        if not self.earn_targets:
            label(table, "还没有卫戍运营干员。可在上方搜索并添加（如诗怀雅、黍、逻各斯）。",
                  META, 14, anchor="center").grid(row=1, column=0, columnspan=6, sticky="ew", pady=20)
        for j, record in enumerate(self.earn_targets):
            n, name = j + 1, record["name"]
            enabled = tk.BooleanVar(self.root, record["enabled"])
            action = tk.StringVar(self.root, record["action"])
            self.earn_vars.append((enabled, action))
            enabled.trace_add("write", partial(self._earn_change, j))
            action.trace_add("write", partial(self._earn_change, j))
            check(table, "", enabled).grid(row=n, column=0, pady=6)
            label(table, name, INK, 14, True, wraplength=160).grid(row=n, column=1, padx=8, pady=4)
            combo(table, ACTIONS, action, 14).grid(row=n, column=2, padx=6, pady=5)
            text, color = self._holding_text(name)
            hold = label(table, text, color, 13)
            hold.grid(row=n, column=3, padx=8)
            self.earn_holding_labels.append((name, hold))
            move = button(table, "上移", partial(self._earn_up, j), padx=10, pady=4)
            move.grid(row=n, column=4, padx=4)
            if not j:
                move.configure(state="disabled")
            ops = tk.Frame(table, bg=PAPER)
            ops.grid(row=n, column=5, padx=4)
            if self._has_operator_state(name):
                button(ops, "清状态", partial(self._clear_operator_state, name), padx=8, pady=4).pack(side="left", padx=(0, 4))
            button(ops, "移出", partial(self._earn_remove, j), padx=10, pady=4).pack(side="left")
        self._update_names()

    def _earn_change(self, index, *args):
        checked, action = self.earn_vars[index]
        self.earn_targets[index].update(enabled=bool(checked.get()), action=action.get())
        if self.scanned_bench:
            self._sync_from_audit(announce=True)
            self._draw_bench()
            self._refresh_holdings()
        self._update_names()

    def _add_earn_target(self):
        if self.busy:
            return
        search = self.earn_search
        name = search.value.get().strip()
        search.hide()
        names = {r["name"] for r in self.earn_targets}
        if not name or name in names:
            self.feedback("请先填写干员全名。" if not name else f"{name} 已经在赚金币名单中。")
            return
        if not self._operator_name(name):
            return
        if name not in self.operators:
            if not self._ask("核对手输全名", f"名录中没有“{name}”。按这个完整名字加入赚金币名单吗？",
                             parent=self.root, default="no"):
                return
        self.earn_targets.append(dict(name=name, enabled=True, action=self.new_earn_action.get()))
        if self.scanned_bench:
            self._sync_from_audit(announce=True)
            self._draw_bench()
        self._draw_earn()
        search.value.set("")
        self.feedback(f"已添加赚金币干员 {name}，动作是“{self.new_earn_action.get()}”。")

    def _earn_up(self, index):
        if not self.busy and index > 0:
            self.earn_targets[index - 1], self.earn_targets[index] = self.earn_targets[index], self.earn_targets[index - 1]
            self._draw_earn()

    def _earn_remove(self, index):
        if self.busy:
            return
        name = self.earn_targets[index]["name"]
        if name in self.initial.values() and not any(r["name"] == name for r in self.targets):
            self.feedback("先在整备区核对已有干员。登记中的干员不能直接移出。")
            return
        if self._ask("移出赚金币干员", f"把“{name}”从赚金币名单移出吗？精锐锁格会保留。",
                     default="no", parent=self.root):
            self.earn_targets.pop(index)
            if self.scanned_bench:
                self._sync_from_audit()
                self._draw_bench()
            self._draw_earn()

    def _bench(self, p):
        heading(p, "允许操作的干员格", "按游戏里的原编号勾选，可跳过中间的格子")
        self.bench_summary = label(row(p, 3), "", ACCENT, 14, True)
        self.bench_summary.pack(anchor="w")
        strip = row(p)
        self.slot_buttons, self.cell_labels = {}, {}
        for i in range(1, 11):
            strip.columnconfigure(i-1, weight=1, uniform="bench")
            cell = tk.Frame(strip, bg=BG, bd=0, padx=2, pady=6)
            cell.grid(row=0, column=i-1, sticky="nsew", padx=2)
            tick = check(cell, str(i), self.selected[i], self._draw_bench)
            tick.pack(pady=(1, 5))
            self.slot_buttons[i] = tick
            state = label(cell, "待识别", META, 13, wraplength=60, anchor="center",
                          justify="center")
            state.pack(fill="both", expand=True)
            state.bind("<Button-1>", partial(self._pick_bench_slot, i))
            self.cell_labels[i] = state
        note(p, "【待部署区最少留位小贴士】凑精锐最少留 3 格（同时养 1 种，如单刷诗怀雅）；留 4 格同时养 2 种（如逻各斯+锏）；"
                "留 5 格同时养 3 种（四管齐下也会自动限流到 3 种轮换不卡死）。每多 1 个「买战力留精锐」锁格目标需额外多留 1 格；"
                "「直接秒卖」留 1～2 格即可。普通买入会进入最右边的实际空格。")
        f = heading(p, "登记已有干员", "点“一键盘点”可自动认人并配好空位，也可手动改")
        self._game_button(f, "只读预览", "preview", pady=4).pack(side="right")
        self._game_button(f, "一键盘点", "audit", pady=4).pack(side="right", padx=(0, 8))
        f = row(p)
        self.register_slot = tk.StringVar(self.root)
        self.register_name = tk.StringVar(self.root)
        label(f, "格号").pack(side="left", padx=(0, 6))
        self.initial_slot = combo(f, [], self.register_slot, 6)
        self.initial_slot.pack(side="left")
        label(f, "干员").pack(side="left", padx=(20, 6))
        self.initial_name = combo(f, [], self.register_name, 18)
        self.initial_name.pack(side="left")
        button(f, "登记这只", self._register, primary=True).pack(side="left", padx=10)
        button(f, "取消该格登记", self._unregister).pack(side="left")
        f2 = row(p, (0, 6))
        label(f2, "点上方格子可直接选格号：", META, 13).pack(side="left")
        button(f2, "确认为普通干员", self._mark_normal, pady=4).pack(side="left", padx=(6, 6))
        button(f2, "设为精锐锁格", self._mark_elite, pady=4).pack(side="left", padx=(0, 6))
        button(f2, "解除该格旧锁", self._unlock_selected, pady=4).pack(side="left", padx=(0, 6))
        button(f2, "清空全部状态", self._clear_all_state, pady=4).pack(side="left")
        self.registrations = label(row(p), "", INK, 14, wraplength=700)
        self.registrations.pack(anchor="w")
        self.lock_list = label(row(p, 4), "", PURPLE, 14, True, wraplength=700)
        self.lock_list.pack(anchor="w")
        note(p, "登记会影响三连判断，请先核对实际位置。精锐锁格会永久移出可操作格，暂停或重开也不会解除。", True)
        self._update_names()
        self._draw_bench()

    def _draw_bench(self):
        taken = 0
        chosen = []
        unknown = 0
        for i in range(1, 11):
            key = str(i)
            locked = key in self.locks
            if locked:
                self.selected[i].set(False)
            active = self.selected[i].get() and not locked
            status = self.bench[i-1]
            if locked:
                state = "锁格待核对" if status in ("锁格待核对", "待核对", "空位") else "锁定"
                status = self.locks[key] + "\n" + state
            elif key in self.initial:
                state = "登记待核对" if status in ("待核对", "空位") else "已登记"
                status = self.initial[key] + "\n" + state
            if active:
                chosen.append(key)
                if status in ("空", "空位"):
                    taken += 1
                elif status in ("未知", "待核对", "待识别", "", "？", "?") or status.endswith("待核对"):
                    unknown += 1
            bg, fg = (LILAC, PURPLE) if locked else (PALE, ACCENT) if active else (BG, META)
            if status.endswith("待核对"):
                bg, fg = SAND, WARN
            tick, item = self.slot_buttons[i], self.cell_labels[i]
            tick.master.configure(bg=bg)
            tick.configure(bg=bg, activebackground=bg, fg=fg,
                           state="disabled" if locked or self.busy else "normal")
            item.configure(bg=bg, fg=fg, text=status or "待识别")
        valid = sorted(set(chosen) | set(self.initial) | set(self.locks)
                       | {str(k) for k, v in self.scanned_bench.items() if v.get("state") == "occupied"},
                       key=int)
        self.initial_slot.configure(values=valid)
        if self.register_slot.get() not in valid:
            self.register_slot.set(valid[0] if valid else "")
        known = f"{taken} 格" if not unknown else f"{taken} 格，另有 {unknown} 格待核对"
        text = f"已勾选 {len(chosen)} 格　可用空位 {known}　精锐锁定 {len(self.locks)} 格"
        if not chosen:
            text = f"尚未授权任何格子　精锐锁定 {len(self.locks)} 格"
        self.bench_summary.configure(text=text)
        self.target_bench_summary.configure(text=text)
        self._refresh_slot_tips(len(chosen))
        self.registrations.configure(text="已登记　" + self._describe_slots(self.initial))
        self.lock_list.configure(text="锁定保护　" + self._describe_slots(self.locks))

    def _refresh_slot_tips(self, work_slots):
        cap = max(0, work_slots - 2)
        if work_slots < 3:
            tip = (f"【待部署区留位提醒】当前仅勾选 {work_slots} 格。凑精锐最少要留 3 个待部署区空位"
                   f"（留 3 格养 1 种 · 留 4 格养 2 种 · 留 5 格养 3 种；直接秒卖留 1～2 格即可）。")
            bg, fg = SAND, WARN
        else:
            tip = (f"【防卡死动态限流】当前 {work_slots} 个工作格 → 最多同时在手 {cap} 种凑精锐干员"
                   f"（名单可多勾，会自动轮换不卡死）。留位参考：3 格养 1 种 · 4 格养 2 种 · 5 格养 3 种。")
            bg, fg = PALE, ACCENT
        for widget in (getattr(self, "target_slot_tip", None), getattr(self, "earn_slot_tip", None)):
            if widget is not None and widget.winfo_exists():
                widget.configure(text=tip, bg=bg, fg=fg)
                widget.master.configure(bg=bg)

    @staticmethod
    def _describe_slots(entries):
        return "　·　".join(f"{i} 号 {entries[i]}" for i in sorted(entries, key=int)) or "无"

    def _register(self):
        if self.busy:
            return
        pos, name = self.register_slot.get(), self.register_name.get()
        if not pos or pos in self.locks or not self.selected[int(pos)].get():
            self.feedback("请先勾选要登记的空闲格号，锁定格不可登记。")
            return
        if not name:
            self.feedback("请先把已有干员添加到目标名单。")
            return
        if pos in self.initial and self.initial[pos] != name:
            self.feedback("这个格子已有登记，请先核对，必要时取消原登记。")
            return
        if list(self.initial.values()).count(name) >= 2 and self.initial.get(pos) != name:
            self.feedback("同一名干员最多登记 2 只。")
            return
        self.initial[pos] = name
        self._draw_targets()
        self._draw_earn()
        self._draw_bench()
        self.feedback(f"已登记 {pos} 号格的 {name}。")

    def _unregister(self):
        pos = self.register_slot.get()
        if self.busy or pos not in self.initial:
            return
        if self._ask("取消登记", f"取消 {pos} 号格的 {self.initial[pos]} 登记吗？游戏内不会卖人。",
                               parent=self.root, default="no"):
            self.initial.pop(pos)
            self._draw_targets()
            self._draw_earn()
            self._draw_bench()

    def _pick_bench_slot(self, slot, _event=None):
        if self.busy or self.modal:
            return
        key = str(slot)
        values = list(self.initial_slot["values"])
        if key not in values:
            values = sorted(set(values) | {key}, key=int)
            self.initial_slot.configure(values=values)
        self.register_slot.set(key)
        entry = self.scanned_bench.get(slot)
        if entry and entry.get("name"):
            self.feedback(f"已选中 {slot} 号格（{entry['name']}）。可确认普通/精锐或解除旧锁。")

    def _mark_normal(self):
        if self.busy:
            return
        pos = self.register_slot.get()
        if not pos:
            self.feedback("请先点选一个干员格号。")
            return
        slot = int(pos)
        if pos in self.locks:
            if not self._ask("解除精锐锁格", f"把 {pos} 号格的 {self.locks[pos]} 解除锁定并改按普通干员处理吗？",
                             parent=self.root, default="no"):
                return
            name = self.locks.pop(pos)
            self.service.command("unlock", self.get_config(), slots=[slot])
            entry = self.scanned_bench.setdefault(slot, {"slot": slot, "state": "occupied", "name": name, "tier": "normal"})
            entry["tier"] = "normal"
            if not entry.get("name"):
                entry["name"] = name
        else:
            entry = self.scanned_bench.get(slot)
            if not entry or entry.get("state") != "occupied":
                self.feedback(f"{pos} 号格尚未盘点出干员，无需改标普通。")
                return
            entry["tier"] = "normal"
        self._sync_from_audit(announce=True)
        self._draw_bench()
        self._draw_targets()
        self._draw_earn()
        self.feedback(f"已确认 {pos} 号格为普通干员并更新联动。")

    def _mark_elite(self):
        if self.busy:
            return
        pos = self.register_slot.get()
        if not pos:
            self.feedback("请先点选一个干员格号。")
            return
        slot = int(pos)
        entry = self.scanned_bench.get(slot)
        name = (entry.get("name") if entry else "") or self.initial.get(pos) or self.locks.get(pos) or self.register_name.get()
        if not name:
            self.feedback("无法确定该格干员名称，请先盘点或选择干员。")
            return
        if entry is not None:
            entry["state"] = "occupied"
            entry["name"] = name
            entry["tier"] = "elite"
        self.initial.pop(pos, None)
        self.locks[pos] = name
        self.selected[slot].set(False)
        self._draw_bench()
        self._draw_targets()
        self._draw_earn()
        self.feedback(f"已将 {pos} 号格的 {name} 设为精锐锁格保护。")

    def _has_operator_state(self, name):
        return any(v == name for v in self.initial.values()) or any(v == name for v in self.locks.values())

    def _apply_clear_slots(self, lock_keys, init_keys, message):
        freed_slots = sorted({int(k) for k in lock_keys} | {int(k) for k in init_keys})
        for k in lock_keys:
            self.locks.pop(k, None)
            slot = int(k)
            if slot in self.scanned_bench and self.scanned_bench[slot].get("tier") == "elite":
                self.scanned_bench[slot]["tier"] = "normal"
        for k in init_keys:
            self.initial.pop(k, None)
        restored = []
        for slot in freed_slots:
            confirmed_empty = (
                self.bench[slot - 1] == "空位"
                or (slot in self.scanned_bench and self.scanned_bench[slot].get("state") == "empty")
            )
            if confirmed_empty:
                self.selected[slot].set(True)
                restored.append(slot)
            elif str(slot) in lock_keys:
                self.selected[slot].set(False)
        self.service.command("clear_state", self.get_config(),
                             slots=[int(k) for k in lock_keys], message=message)
        self._draw_bench()
        self._draw_targets()
        self._draw_earn()
        tip = message
        if restored:
            tip += f" 已确认变空的 {'、'.join(str(s) for s in restored)} 号格已自动恢复勾选。"
        self.feedback(tip)

    def _clear_operator_state(self, name):
        if self.busy:
            return
        lock_keys = sorted((k for k, v in self.locks.items() if v == name), key=int)
        init_keys = sorted((k for k, v in self.initial.items() if v == name), key=int)
        if not lock_keys and not init_keys:
            self.feedback(f"{name} 当前没有已持有或精锐锁定状态。")
            return
        detail = []
        if init_keys:
            detail.append(f"已持有（{'、'.join(init_keys)} 号格）")
        if lock_keys:
            detail.append(f"精锐锁定（{'、'.join(lock_keys)} 号格）")
        if not self._ask("清除该干员状态",
                         f"确认清除「{name}」的 {' 与 '.join(detail)} 状态并保存吗？\n"
                         "游戏内不会卖人；已确认变空的格会自动恢复可用，未确认变空的格保持不勾选。",
                         parent=self.root, default="yes"):
            return
        self._apply_clear_slots(lock_keys, init_keys, f"已清除 {name} 的旧持有/锁格状态。")

    def _clear_all_state(self):
        if self.busy:
            return
        if not self.locks and not self.initial:
            self.feedback("当前没有任何已持有登记或精锐锁定状态。")
            return
        lock_keys = sorted(self.locks.keys(), key=int)
        init_keys = sorted(self.initial.keys(), key=int)
        if not self._ask("清空全部持有与锁格",
                         f"确认清空全部 {len(init_keys)} 个已持有登记和 {len(lock_keys)} 个精锐锁定并立即保存吗？\n"
                         "游戏内不会卖人；已确认变空的格会自动恢复可用，未确认变空的格保持不勾选。",
                         parent=self.root, default="no"):
            return
        self._apply_clear_slots(lock_keys, init_keys, "已清空全部旧持有登记与精锐锁格。")

    def _unlock_selected(self):
        if self.busy:
            return
        pos = self.register_slot.get()
        if not pos or pos not in self.locks:
            self.feedback("当前选中的格号没有精锐锁格。")
            return
        name = self.locks[pos]
        if not self._ask("解除旧精锐锁格", f"确认解除 {pos} 号格（原锁定 {name}）的锁格保护吗？\n请确认该格已变空或精锐已拖上场。",
                         parent=self.root, default="no"):
            return
        self.locks.pop(pos)
        slot = int(pos)
        if slot in self.scanned_bench and self.scanned_bench[slot].get("tier") == "elite":
            self.scanned_bench[slot]["tier"] = "normal"
        self.service.command("unlock", self.get_config(), slots=[slot])
        if self.scanned_bench:
            self._sync_from_audit()
        self._draw_bench()
        self._draw_targets()
        self._draw_earn()
        self.feedback(f"已解除 {pos} 号格旧锁格。")

    def _apply_audit(self, data):
        self.scanned_bench = {int(e["slot"]): dict(e) for e in data.get("bench", ())}
        if "gear" in data and len(data["gear"]) == 5:
            self.equipment = list(data["gear"])
        stale = []
        for k, old_name in sorted(self.locks.items(), key=lambda kv: int(kv[0])):
            entry = self.scanned_bench.get(int(k))
            if not entry:
                continue
            if entry["state"] == "empty":
                stale.append((k, f"{k} 号格（原锁定 {old_name} → 现为空位）"))
            elif entry["state"] == "occupied" and entry["name"] and (
                    entry["name"] != old_name or entry["tier"] == "normal"):
                desc = f"现为 {entry['name']}" + ("（普通）" if entry["tier"] == "normal" else "")
                stale.append((k, f"{k} 号格（原锁定 {old_name} → {desc}）"))
        if stale:
            detail = "\n".join(text for _, text in stale)
            if self._ask("旧精锐锁格已变化",
                         f"最新盘点发现以下旧精锐锁格已经变空或换人：\n{detail}\n\n要解除这些旧锁格吗？（点“否”保留原锁）",
                         parent=self.root, default="yes"):
                unlock_ids = [int(k) for k, _ in stale]
                for k, _ in stale:
                    self.locks.pop(k, None)
                self.service.command("unlock", self.get_config(), slots=unlock_ids)
        for k in list(self.initial):
            entry = self.scanned_bench.get(int(k))
            if not entry or entry["state"] != "occupied" or entry["name"] != self.initial[k] or entry["tier"] != "normal":
                self.initial.pop(k, None)
        self._sync_from_audit(announce=True)
        self._draw_targets()
        self._draw_earn()
        self._draw_bench()
        self._draw_gear()

    def _sync_from_audit(self, *, announce=False):
        if not self.scanned_bench:
            return
        mode = self.fields["earn_mode"].get()
        if mode == "focus":
            enabled_actions = {r["name"]: r["action"] for r in self.earn_targets if r["enabled"]}
        elif mode in ("auto", "mix"):
            enabled_actions = {**{r["name"]: r["action"] for r in self.earn_targets if r["enabled"]},
                               **{r["name"]: r["action"] for r in self.targets if r["enabled"]}}
        else:
            enabled_actions = {r["name"]: r["action"] for r in self.targets if r["enabled"]}
        # 1. 先锁定盘点确认的高置信精锐干员
        for slot in sorted(self.scanned_bench):
            entry = self.scanned_bench[slot]
            key = str(slot)
            if entry["state"] == "occupied" and entry["tier"] == "elite" and entry["name"]:
                self.locks[key] = entry["name"]
                self.initial.pop(key, None)
                self.selected[slot].set(False)
                if announce and enabled_actions.get(entry["name"]) == KEEP:
                    self._append(f"提示：{slot} 号格已有精锐 {entry['name']}，已自动锁格保护（未擅自关闭该目标）。")
        # 2. 统计每个名字目前有几只普通干员（不含锁格）
        normal_by_name = defaultdict(list)
        for slot in sorted(self.scanned_bench):
            entry = self.scanned_bench[slot]
            if (entry["state"] == "occupied" and entry["tier"] == "normal"
                    and entry["name"] and str(slot) not in self.locks):
                normal_by_name[entry["name"]].append(slot)
        warned_sell = set()
        # 3. 逐格联动勾选、登记与状态显示
        for slot in sorted(self.scanned_bench):
            entry = self.scanned_bench[slot]
            key = str(slot)
            if key in self.locks:
                self.selected[slot].set(False)
                self.initial.pop(key, None)
                self.bench[slot - 1] = "有人" if entry["state"] == "occupied" else "锁格待核对"
                continue
            if entry["state"] == "empty":
                self.initial.pop(key, None)
                self.selected[slot].set(True)
                self.bench[slot - 1] = "空位"
            elif entry["state"] == "unknown" or not entry["name"]:
                self.initial.pop(key, None)
                self.selected[slot].set(False)
                self.bench[slot - 1] = "待核对"
            elif entry["tier"] == "unsure":
                self.initial.pop(key, None)
                self.selected[slot].set(False)
                self.bench[slot - 1] = f"{entry['name']}\n疑似精锐待核对"
            else:
                name = entry["name"]
                action = enabled_actions.get(name)
                copies = normal_by_name[name]
                if action in (STACK, KEEP):
                    if slot in copies[:2]:
                        self.selected[slot].set(True)
                        self.initial[key] = name
                        self.bench[slot - 1] = "有人"
                    else:
                        self.initial.pop(key, None)
                        self.selected[slot].set(False)
                        self.bench[slot - 1] = f"{name}\n超2只待核对"
                elif action == SELL:
                    self.initial.pop(key, None)
                    self.selected[slot].set(False)
                    if len(copies) >= 2:
                        self.bench[slot - 1] = f"{name}\n已有2只待核对"
                        if announce and name not in warned_sell:
                            warned_sell.add(name)
                            self._append(f"注意：备战区已有 {len(copies)} 只「直接秒卖」目标 {name}，再买可能触发三连，请先核对。")
                    else:
                        self.bench[slot - 1] = f"{name}\n原有保护"
                else:
                    self.initial.pop(key, None)
                    self.selected[slot].set(False)
                    self.bench[slot - 1] = f"{name}\n原有保护"

    def _gear(self, p):
        f = heading(p, "装备保留清单", "上排共 5 格，点已识别装备可填入")
        self.gear_summary = label(f, "", ACCENT, 14, True)
        self.gear_summary.pack(side="right")
        button(f, "一键加入当前装备", self._keep_scanned_gear, pady=4).pack(side="right", padx=(0, 10))
        strip = row(p, 3)
        self.gear_labels = []
        for i in range(5):
            strip.columnconfigure(i, weight=1, uniform="gear")
            item = label(strip, "", META, 13, anchor="center", justify="center", wraplength=114, pady=5)
            item.grid(row=0, column=i, sticky="nsew", padx=2)
            item.bind("<Button-1>", partial(self._pick_gear_slot, i))
            self.gear_labels.append(item)
        f = row(p)
        self.clean_button = check(f, "开启自动卖装备", self.fields["clear_gear"], self._confirm_cleanup)
        self.clean_button.pack(side="left")
        self.clean_hint = label(f, "", WARN, 13, True)
        self.clean_hint.pack(side="left", padx=12)
        note(p, "开启后，已有和新获得的装备都会检查。清单外的全部卖掉，清单内只卖超出的件数。"
                "清单为空时会卖掉全部能确认的装备。最多保留 4 件，预留 1 格周转。", True)
        f = row(p)
        self.gear_search = Search(f, self.items, self._add_equipment)
        self.gear_search.pack(side="left", fill="x", expand=True)
        label(f, "保留件数").pack(side="left", padx=(14, 6))
        self.pieces = tk.StringVar(self.root, value="1")
        combo(f, ["1", "2", "3", "4"], self.pieces, 4).pack(side="left")
        button(f, "添加或修改", self._add_equipment, primary=True).pack(side="left", padx=(10, 0))
        self.gear_table = row(p)
        self._draw_gear()
        note(p, "输入装备名字可筛选。再次添加同名装备会改成新数量。"
                "只在开始或装备栏发生变化时核对，认不清会暂停。")

    def _draw_gear(self):
        table = self.gear_table
        clear(table)
        total = sum(self.keep.values())
        self.gear_summary.configure(text=f"保留 {total} / 4 件")
        enabled = self.fields["clear_gear"].get()
        self.clean_hint.configure(text="清理已启用，开跑后会卖装备" if enabled else "清理已关闭，装备不会卖出",
                                  fg=DANGER if enabled else META)
        table.columnconfigure(0, weight=1)
        for i, title in enumerate(("装备名称", "保留件数", "已识别件数", "超额件数", "管理")):
            label(table, title, META, 13, bg=BG, anchor="center", padx=16, pady=7).grid(
                row=0, column=i, sticky="nsew")
        for i, item in enumerate(self.gear_labels):
            name = self.equipment[i] if i < len(self.equipment) else "待识别"
            status = "有物品，待核对" if name == "待核对" else (name or "空位")
            clickable = name in self.items
            item.configure(text=f"装备 {i+1} 号\n{status}", bg=PALE if name and name != "待识别" else BG,
                           cursor="hand2" if clickable else "")
        known = len(self.equipment) == 5 and not {"待核对", "待识别"}.intersection(self.equipment)
        counts = Counter(self.equipment) if known else None
        for j, (name, limit) in enumerate(self.keep.items(), 1):
            label(table, name, INK, 14, True, wraplength=190).grid(row=j, column=0, pady=6)
            label(table, str(limit), ACCENT, 14, True).grid(row=j, column=1)
            label(table, str(counts[name]) if counts is not None else "—").grid(row=j, column=2)
            label(table, str(max(0, counts[name]-limit)) if counts is not None else "—").grid(
                row=j, column=3)
            button(table, "移出", partial(self._remove_equipment, name), pady=4).grid(
                row=j, column=4, pady=4)
        last = len(self.keep)+1
        label(table, "清单外所有装备", META).grid(row=last, column=0, pady=9)
        label(table, "0", DANGER).grid(row=last, column=1)
        extra = sum(1 for item in self.equipment if item and item not in self.keep) if counts is not None else None
        for col in (2, 3):
            label(table, str(extra) if extra is not None else "—").grid(row=last, column=col)

    def _confirm_cleanup(self):
        field = self.fields["clear_gear"]
        if field.get():
            warning = "开启后，助手会卖掉装备栏里未指定保留和超过保留数量的装备，包括已有装备。"
            if not self.keep:
                warning += "\n\n当前清单为空，将卖掉所有能识别的装备。"
            if not self._ask("确认自动卖装备", warning + "\n\n确定开启吗？",
                                       parent=self.root, default="no", icon="warning"):
                field.set(False)
        self._draw_gear()

    def _add_equipment(self):
        if self.busy:
            return
        name = self.gear_search.value.get().strip()
        self.gear_search.hide()
        if not name:
            self.feedback("请填入要保留的装备名称。")
            return
        if name not in self.items:
            self.feedback("清单里找不到这个名称，为避免误卖，请从装备下拉列表选择。")
            return
        quantity = int(self.pieces.get())
        if sum(self.keep.values()) - self.keep.get(name, 0) + quantity > 4:
            self.feedback("保留总数超过 4 件，请先调低数量。")
            return
        self.keep[name] = quantity
        self.gear_search.value.set("")
        self._draw_gear()
        self.feedback(f"{name} 已设为保留 {quantity} 件。")

    def _remove_equipment(self, name):
        if not self.busy and self._ask(
                "移出清单", f"移出“{name}”吗？启用清理后将不再保留该装备。",
                parent=self.root, default="no"):
            self.keep.pop(name)
            self._draw_gear()

    def _pick_gear_slot(self, index, _event=None):
        if self.busy or self.modal or index >= len(self.equipment):
            return
        name = self.equipment[index]
        if name not in self.items:
            self.feedback("该格尚未识别出具体装备，请先点“一键盘点备战区和装备”。")
            return
        self.gear_search.hide()
        self.gear_search.value.set(name)
        self.gear_search.entry.icursor("end")
        self.feedback(f"已填入装备 {name}，选好件数点“添加或修改”即可保留。")

    def _keep_scanned_gear(self):
        if self.busy:
            return
        found = Counter(n for n in self.equipment if n in self.items)
        if not found:
            self.feedback("当前没有已识别的装备，请先点首页的“一键盘点备战区和装备”。")
            return
        added = []
        capped = False
        for name, count in found.items():
            cur = self.keep.get(name, 0)
            need = max(0, count - cur)
            room = 4 - sum(self.keep.values())
            if room <= 0:
                if need:
                    capped = True
                break
            take = min(need, room)
            if take < need:
                capped = True
            if take > 0:
                self.keep[name] = cur + take
                added.append(f"{name}×{self.keep[name]}")
        self._draw_gear()
        if added:
            tip = "已加入保留清单：" + "、".join(added) + "。"
            if capped:
                tip += "（最多保留 4 件，超出部分未加入）"
            self.feedback(tip)
        elif capped:
            self.feedback("保留清单已满 4 件，无法继续自动加入。")
        else:
            self.feedback("当前已识别的装备均已在保留清单中。")
