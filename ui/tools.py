"""只读工具和真实操作分区。所有操作通过上层服务分发。"""
from functools import partial
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
import tkinter as tk

from .pages import row, heading, note
from .widgets import (PAPER, META, INK, PALE, BG, SAND, WARN, DANGER, ACCENT, NIGHT,
                      button, check, entry, combo, label, image_dialog, font)


class Tools:
    def _settings(self, p):
        heading(p, "刷新保护", "每次都会检查 FREE，双灰时优先处理免费招募")
        f = row(p)
        check(f, "只截需要的区域，优先提速", self.fields["turbo"]).pack(side="left")
        label(f, "刷新总上限").pack(side="left", padx=(23, 6))
        entry(f, self.fields["limit"]).pack(side="left", ipady=1)
        label(f, "次，填 0 不限", META, 13).pack(side="left", padx=7)
        heading(p, "金币余额", "以画面右下角的游戏金币为准")
        f = row(p)
        check(f, "识别余额并保护资金", self.fields["balance"]).pack(side="left")
        for key, caption in (("low", "低于"), ("high", "恢复到")):
            label(f, caption).pack(side="left", padx=(18, 5))
            entry(f, self.fields[key], 6).pack(side="left", ipady=1)
        f = row(p)
        label(f, "补金币目标").pack(side="left", padx=(3, 8))
        self.refill_combo = combo(f, [], self.fields["refill"], 20)
        self.refill_combo.pack(side="left")
        self._update_names()
        label(f, "仅能选已启用的主目标；推荐在「卫戍运营」页配置独立运营名单。", META, 13).pack(side="left", padx=10)
        heading(p, "卫戍运营与盟约之币", "原收地面金币已升级为「盟约之币」自动秒拖")
        f = row(p)
        label(f, "诗怀雅产出的「盟约之币」自动使用、边刷边运营（多管齐下）、低金币自动切和专注运营已整合至独立页面。",
              META, 13, wraplength=540).pack(side="left")
        button(f, "前往「卫戍运营」设置", lambda: self.show("卫戍运营"), primary=True, pady=5).pack(side="right")
        note(p, f"离线预览已禁用真实操作，不会响应 {self.start_hotkey} 和 {self.stop_hotkey}。" if self.offline else
             f"{self.start_hotkey} 会开始或暂停真实操作。开始前有 2 秒切回游戏。切出游戏立即停止，{self.stop_hotkey} 可随时叫停。", True)

    def _tests(self, p):
        heading(p, "只读和模拟测试", "离线模式仅可检测本地截图和模拟速度" if self.offline else
                "以下项目不会向游戏发送按键或鼠标动作")
        actions = (
            ("只读预览", "preview", "直接读取游戏窗口画面，无需切回游戏（保持未最小化即可），不买卖不刷新。"),
            ("检测本地截图", "file", "打开本机图片检查识别结果，不需要游戏运行。"),
            ("仅测试一次三选一识别", "choice", "直接读取当前三张奖励卡，无需切回游戏，不点击领取。"),
            ("只读截图测速", "benchmark", "需 2 秒内切回游戏。直接读取游戏窗口，比较全图和商店区域的截图耗时。"),
            ("模拟速度自测", "simulate", "不连接游戏，模拟场景不能代替实机成绩。"),
        )
        for title, mode, description in actions:
            f = row(p, 3)
            if mode in ("file", "simulate"):
                button(f, title, partial(self.command, mode), width=22, pady=6).pack(side="left")
            else:
                self._game_button(f, title, mode, width=22, pady=6).pack(side="left")
            label(f, description, META, 13, wraplength=480).pack(side="left", padx=14)
        f = row(p, 5)
        self.view_button = button(f, "查看最近定位图", self._preview, width=22, pady=6)
        self.view_button.pack(side="left")
        if self.offline:
            self.view_button.configure(state="disabled")
        self.preview_hint = label(f, "实机只读预览后可查看格子编号和位置。", ACCENT, 13, wraplength=480)
        self.preview_hint.pack(side="left", padx=14)
        f = row(p, 10, bg=SAND)
        self._game_button(f, "仅测试一次刷新", "refresh", width=21, danger=True).pack(
            side="left", padx=9, pady=10)
        label(f, "离线预览不可刷新。" if self.offline else
              "实操　会真实按一次 D。先检查免费标记，测试后不会买卖。", WARN, 13, True,
              wraplength=460).pack(side="left", padx=6)
        f = row(p, 3)
        button(f, "查看运行记录", lambda: self.show("运行记录"), pady=5).pack(side="left")
        label(f, "启动、暂停原因和测速详情都保存在这里。", META, 13).pack(side="left", padx=12)

    def _logs(self, p):
        f = heading(p, "运行记录", "最新记录在下方，实机和模拟成绩分开")
        self.follow_log = tk.BooleanVar(self.root, value=True)
        check(f, "自动跟随", self.follow_log).pack(side="right")
        f = row(p, (5, 7), bg=NIGHT)
        view = self.log_box = tk.Text(f, width=64, height=15, wrap="word", state="disabled",
                                     padx=12, pady=10, spacing1=3, spacing3=3,
                                     fg="#e3eff7", bg=NIGHT, bd=0, font=font(14),
                                     selectbackground="#42788b", selectforeground=PAPER)
        scroll = ttk.Scrollbar(f, command=view.yview)
        view.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        view.pack(side="left", fill="both", expand=True)
        view.tag_configure("error", foreground="#ffb9b2")
        view.tag_configure("metric", foreground="#86eadf")
        note(p, "测试结果以记录里的来源为准。仅实际游戏数据可用于速度验收。暂停后请先核对最后一笔，再开始下一轮。")

    def _append(self, message):
        if not message:
            return
        view = self.log_box
        view.configure(state="normal")
        text = str(message).rstrip()
        tag = "error" if any(x in text for x in ("停止", "异常", "失败", "错误", "暂停")) else (
            "metric" if any(x in text for x in ("毫秒", "ms", "测速", "次/秒")) else "")
        view.insert("end", text + "\n", tag)
        count = int(view.index("end-1c").split(".")[0])
        if count > 1400:
            view.delete("1.0", f"{count-1200}.0")
        view.configure(state="disabled")
        if self.follow_log.get():
            view.see("end")

    def _pick_file(self):
        self.modal = True
        try:
            return filedialog.askopenfilename(
                parent=self.root, title="选择本机游戏截图",
                filetypes=[("屏幕截图", "*.png *.jpg *.jpeg *.bmp *.webp")])
        finally:
            self.modal = False

    def _preview(self):
        if not self.preview_path or not Path(self.preview_path).is_file():
            self.feedback("还没有定位图。实机只读预览后才能查看。")
            return
        self.modal = True
        try:
            image_dialog(self.root, self.preview_path)
        finally:
            self.modal = False

    def _name_template(self):
        name = self.target_search.value.get().strip()
        self.target_search.hide()
        if not name or name == "地面金币":
            self.feedback("请先在搜索框选出或输入完整干员姓名，再框选对应的名字。")
            return
        if self._operator_name(name):
            self._pick_template(name)

    def _pick_template(self, name):
        if self.busy:
            return
        path = self._pick_file()
        if not path:
            return
        self.modal = True
        try:
            areas = []
            image_dialog(self.root, path, name=name, done=areas.append)
        finally:
            self.modal = False
        if areas:
            self.command("template", name=name, path=path, rect=areas[0])
