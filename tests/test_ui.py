"""启动真实 Tk 控件但始终隐藏窗口。所有动作交给假服务，不读取屏幕或发送输入。"""
import tkinter as tk
from tkinter import ttk
import unittest
from unittest.mock import patch

from app.rules import KEEP, SELL, STACK, settings
from app.service import catalog
from ui import App, NAV, SECTIONS
from ui.widgets import VIVID


class FakeService:
    def __init__(self):
        self.offline = False
        self.calls = []
        self.messages = []
        self._busy = False

    def command(self, mode, config=None, **kw):
        self.calls.append((mode, config, kw))

    def poll(self):
        messages, self.messages = self.messages, []
        return messages


class LayoutHost(tk.Frame):
    """根窗口保持隐藏。给内容区分配像素，测量 Tk 排版，不改变外部窗口。"""
    def title(self, value):
        self.window_title = value

    def minsize(self, *size):
        self.minimum = size

    def geometry(self, size):
        width, height = map(int, size.split("+", 1)[0].split("x"))
        self.place(x=0, y=0, width=width, height=height)


def children(parent, visible_only=False):
    for w in parent.winfo_children():
        if visible_only and not w.winfo_manager():
            continue
        yield w
        yield from children(w, visible_only)


def button(parent, caption):
    return next(w for w in children(parent)
                if isinstance(w, tk.Button) and w["text"] == caption)


def target(name="逻各斯", action=STACK):
    return {"name": name, "enabled": True, "action": action}


class TestUI(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()
        self.errors = []
        self.root.report_callback_exception = lambda *e: self.errors.append(e)
        self.service = FakeService()
        self.items = catalog("items")
        self.ops = catalog("operators")
        self.question = self._mock("tkinter.messagebox.askyesno", return_value=False)
        self.file = self._mock("tkinter.filedialog.askopenfilename", return_value="")
        self.image = self._mock("ui.tools.image_dialog")

    def _mock(self, path, **kwargs):
        m = patch(path, **kwargs)
        self.addCleanup(m.stop)
        return m.start()

    def tearDown(self):
        self.assertFalse(self.root.winfo_ismapped())
        self.root.destroy()
        self.assertEqual(self.errors, [])

    def make(self, host=None, **options):
        app = App(host or self.root, self.service, settings(options), self.ops, self.items)
        self.root.update_idletasks()
        return app

    def test_hidden_root_and_all_tabs(self):
        a = self.make()
        self.assertIn("卫戍协议小助手", self.root.title())
        for title in NAV[1:]:
            a.modules[title].invoke()
            self.assertEqual(a.later_title["text"], title)
            self.assertIn("后续赛季模块敬请期待", [w["text"] for w in children(a.placeholder)
                                                    if isinstance(w, tk.Label)])
            self.assertFalse(a.shell.winfo_manager())
        button(a.placeholder, "回到自动买卖").invoke()
        for name in SECTIONS:
            a.tabs[name].invoke()
            self.assertEqual(a.current, name)
            self.assertEqual([n for n, p in a.pages.items() if p.winfo_manager()], [name])
        self.assertFalse(self.service.calls)

    def test_exact_search_three_actions_and_reorder(self):
        a = self.make()
        field = a.target_search
        field.value.set("拉普")
        field._filter()
        names = field.suggestions.get(0, "end")
        for name in ("拉普兰德", "荒芜拉普兰德"):
            self.assertIn(name, names)
        field.suggestions.selection_set(names.index("荒芜拉普兰德"))
        field._accept(None)
        add = button(a.pages["目标干员"], "添加干员")
        add.invoke()
        for name, action in (("逻各斯", STACK), ("浊心斯卡蒂", KEEP)):
            field.value.set(name)
            a.new_action.set(action)
            add.invoke()
        self.assertEqual(a.get_config()["targets"],
                         [target("荒芜拉普兰德", SELL), target(), target("浊心斯卡蒂", KEEP)])
        a.target_vars[0][0].set(False)
        a.target_vars[1][1].set(SELL)
        a._up(1)
        self.assertFalse(a.targets[1]["enabled"])
        self.assertEqual(a.targets[0], target("逻各斯", SELL))
        self.assertFalse(self.service.calls)

    def test_known_equipment_and_ui_words_never_become_targets(self):
        a = self.make()
        self.question.return_value = True
        for name in ("不退者之盾", "地面金币", "确认购买", "待核对"):
            a.target_search.value.set(name)
            a._add_target()
            a._name_template()
        self.question.assert_not_called()
        self.file.assert_not_called()
        self.assertFalse(a.targets)
        a.target_search.value.set("测试新干员")
        a._add_target()
        self.question.assert_called_once()
        self.assertEqual(a.targets, [target("测试新干员", SELL)])

    def test_bench_with_gap_and_unknown_and_gear(self):
        a = self.make(targets=[target()])
        for i in (5, 6, 7, 8, 10):
            a.slot_buttons[i].invoke()
        self.assertEqual(a.get_config()["slots"], [5, 6, 7, 8, 10])
        self.service.messages.append(dict(
            bench=["有人"]*4 + ["空位"]*4 + ["有人", "空位"],
            equipment=["", "", "", "", "待核对"],
            cards=["不退者之盾", "卡达", "空弦", "莎草", "荒芜拉普兰德", "逻各斯"]))
        a._apply_messages()
        self.assertIn("可用空位 5 格", a.bench_summary["text"])
        self.assertIn("待核对", a.gear_labels[4]["text"])
        self.assertEqual(a.cell_labels[5]["text"], "空位")
        self.assertEqual(a.cards[-1]["fg"], VIVID)
        self.service.messages.append(dict(bench=["有人"]*4 + ["空位"]*5 + ["待核对"]))
        a._apply_messages()
        self.assertIn("可用空位 4 格，另有 1 格待核对", a.bench_summary["text"])
        for slot in (5, 6, 7):
            a.register_slot.set(str(slot))
            a._register()
        self.assertEqual(a.initial, {"5": "逻各斯", "6": "逻各斯"})
        a.slot_buttons[5].invoke()
        a.start_button.invoke()
        self.assertEqual(a.current, "整备区")
        self.assertFalse(self.service.calls)

    def test_locked_elite_removed_and_remains_protected(self):
        a = self.make(targets=[target(action=KEEP)], initial={"5":"逻各斯","6":"逻各斯"},
                      slots=[5, 6, 7, 8, 10])
        self.service.messages.extend([dict(busy=True), dict(disable="逻各斯",
                                       initial={}, locks={5:"逻各斯"}), dict(busy=False)])
        a._apply_messages()
        self.assertFalse(a.targets[0]["enabled"])
        self.assertEqual(a.initial, {})
        self.assertEqual(a.locks, {"5":"逻各斯"})
        self.assertIn("锁定", a.cell_labels[5]["text"])
        a.slot_buttons[5].invoke()
        self.assertNotIn(5, a.get_config()["slots"])
        self.assertEqual(a.slot_buttons[5]["state"], "disabled")
        self.assertIn("永久", next(w["text"] for w in children(a.pages["整备区"])
                                  if isinstance(w, tk.Label) and "永久" in w["text"]))

    def test_cleanup_confirm_and_total(self):
        a = self.make()
        a.clean_button.invoke()
        self.assertFalse(a.get_config()["clear_gear"])
        self.question.return_value=True
        a.clean_button.invoke()
        self.assertTrue(a.get_config()["clear_gear"])
        add = button(a.pages["装备管理"], "添加或修改")
        for n, q in ((self.items[0], 3), (self.items[1], 2)):
            a.gear_search.value.set(n)
            a.pieces.set(str(q))
            add.invoke()
        self.assertEqual(a.keep, {self.items[0]:3})
        a.pieces.set("1")
        add.invoke()
        self.assertEqual(sum(a.keep.values()), 4)
        self.service.messages.append(dict(equipment=[self.items[0]]*5))
        a._apply_messages()
        self.assertEqual(a.gear_table.grid_slaves(row=1, column=3)[0]["text"], "2")

    def test_offline_keeps_only_local_actions(self):
        self.service.offline = True
        a = self.make(targets=[target()], slots=[5, 6, 7, 8, 10])
        page = a.pages["安全测试"]
        self.assertIn("离线", self.root.title())
        self.assertEqual(a.start_button["state"], "disabled")
        a.command("start")
        for title in ("只读预览", "仅测试一次刷新", "仅测试一次三选一识别", "只读截图测速"):
            control = button(page, title)
            self.assertEqual(control["state"], "disabled")
            control.invoke()
        self.assertEqual(a.audit_button["state"], "disabled")
        a.audit_button.invoke()
        self.assertFalse(self.service.calls)
        self.file.return_value="模拟路径.png"
        button(page, "检测本地截图").invoke()
        button(page, "模拟速度自测").invoke()
        self.assertEqual([x[0] for x in self.service.calls], ["file", "simulate"])
        self.assertEqual(self.service.calls[0][-1]["path"], "模拟路径.png")
        self.assertEqual(a.current, "运行记录")

    def test_protection_coin_name_templates(self):
        a = self.make(targets=[target()])
        a.fields["balance"].set(True)
        a.fields["refill"].set("逻各斯")
        a.fields["low"].set("10")
        a.fields["high"].set("30")
        a.fields["limit"].set("21")
        a.save_button.invoke()
        saved = self.service.calls[0][1]
        self.assertEqual((saved["low"], saved["high"], saved["limit"]), (10, 30, 21))
        self.assertTrue(saved["balance"])
        self.assertEqual(saved["refill"], "逻各斯")
        button(a.pages["保护设置"], "前往「卫戍运营」设置").invoke()
        self.assertEqual(a.current, "卫戍运营")
        self.file.return_value="假截图.png"
        self.image.side_effect = lambda *args, **kw: kw["done"]((1, 2, 20, 30))
        a.target_search.value.set("逻各斯")
        button(a.pages["目标干员"], "框选名字截图").invoke()
        call = self.service.calls[1]
        self.assertEqual(call[0], "template")
        self.assertEqual(call[2], dict(rect=(1, 2, 20, 30), name="逻各斯", path="假截图.png"))
        a.target_vars[0][0].set(False)
        self.assertEqual(a.fields["refill"].get(), "")

    def test_earn_gold_tab_modes_and_targets(self):
        a = self.make(slots=[6, 7, 8, 9, 10])
        self.assertEqual(a.get_config()["earn_targets"],
                         [{"name": "诗怀雅", "enabled": True, "action": STACK},
                          {"name": "黍", "enabled": True, "action": STACK},
                          {"name": "逻各斯", "enabled": True, "action": STACK}])
        self.assertTrue(a.get_config()["use_coin_gear"])
        self.assertEqual(a.get_config()["earn_mode"], "off")
        self.assertIn("最多同时在手 3 种", a.target_slot_tip["text"])
        self.assertIn("最多同时在手 3 种", a.earn_slot_tip["text"])
        # 取消勾选到仅剩 2 格时切换为最少留 3 格提醒
        for i in (6, 7, 8):
            a.slot_buttons[i].invoke()
        self.assertIn("最少要留 3 个", a.target_slot_tip["text"])
        for i in (6, 7, 8):
            a.slot_buttons[i].invoke()
        # 切到专注运营模式：即使主目标为空也能直接启动
        a.earn_mode_label.set("专注只刷卫戍运营")
        self.assertEqual(a.get_config()["earn_mode"], "focus")
        a.start_button.invoke()
        self.assertEqual(self.service.calls[-1][0], "start")
        self.assertEqual(self.service.calls[-1][1]["earn_mode"], "focus")
        # 切到边刷边运营（多管齐下）模式
        a.earn_mode_label.set("边刷边运营（多管齐下）")
        self.assertEqual(a.get_config()["earn_mode"], "mix")
        # 新增其他卫戍运营干员并调整顺序
        a.earn_search.value.set("锡人")
        a.new_earn_action.set(SELL)
        button(a.pages["卫戍运营"], "添加干员").invoke()
        self.assertEqual([r["name"] for r in a.earn_targets], ["诗怀雅", "黍", "逻各斯", "锡人"])
        a._earn_up(3)
        self.assertEqual([r["name"] for r in a.earn_targets], ["诗怀雅", "黍", "锡人", "逻各斯"])
        a.earn_mode_label.set("低金币自动切来运营")
        self.assertEqual(a.get_config()["earn_mode"], "auto")

    def test_clear_state_buttons_and_preview_auto_clear_empty_locks(self):
        a = self.make(targets=[target("阿米娅", KEEP), target("锏", KEEP)],
                      slots=[5, 6, 8, 9, 10], initial={"10": "锏"}, locks={"7": "阿米娅"})
        # 7 号格尚未确认变空，10 号格确认变空
        a.bench = ["有人"] * 4 + ["空位", "空位", "有人", "空位", "空位", "空位"]
        self.question.return_value = True
        # 单行清除阿米娅的 7 号精锐锁（未确认变空，保持不勾选防误卖活人）
        a._clear_operator_state("阿米娅")
        self.assertEqual(a.locks, {})
        self.assertFalse(a.selected[7].get())
        self.assertEqual(self.service.calls[-1][0], "clear_state")
        self.assertEqual(self.service.calls[-1][2]["slots"], [7])
        # 清空全部状态：10 号格已确认空位，自动恢复勾选
        a.locks = {"7": "阿米娅"}
        a.bench[6] = "空位"
        a._clear_all_state()
        self.assertEqual(a.locks, {})
        self.assertEqual(a.initial, {})
        self.assertTrue(a.selected[7].get())
        self.assertTrue(a.selected[10].get())
        # 模拟只读预览自动清除变空旧锁事件
        a.locks = {"7": "阿米娅"}
        a.selected[7].set(False)
        self.service.messages.append(dict(initial={}, locks={}, auto_cleared_slots=[7]))
        a._apply_messages()
        self.assertEqual(a.locks, {})
        self.assertTrue(a.selected[7].get())

    def test_guarded_refresh_and_read_only_previews(self):
        a = self.make()
        page = a.pages["安全测试"]
        button(page, "仅测试一次刷新").invoke()
        self.question.assert_not_called()
        for title in ("只读预览","仅测试一次三选一识别","只读截图测速"):
            button(page, title).invoke()
        a.audit_button.invoke()
        self.assertEqual([x[0] for x in self.service.calls], ["refresh","preview","choice","benchmark","audit"])

    def test_pause_on_stale_busy_never_restarts(self):
        a = self.make(targets=[target()], slots=[5, 6, 7, 8, 10])
        a.start_button.invoke()
        self.service.messages.append(dict(busy=True))
        a._apply_messages()
        self.assertTrue(a.busy)
        self.assertFalse(self.service._busy)
        self.assertEqual(a.slot_buttons[5]["state"], "disabled")
        self.service.messages.append(dict(busy=False, status="已暂停", reason="请核对 5 号格。"))
        a.start_button.invoke()
        a.fields["limit"].set("错")
        a.stop_button.invoke()
        self.assertEqual([x[0] for x in self.service.calls], ["start", "stop", "stop"])
        self.assertIsNone(self.service.calls[1][1])
        a._apply_messages()
        self.assertIn("核对 5 号格", a.status["text"])
        self.assertEqual(a.slot_buttons[5]["state"], "normal")

    def test_dialog_cannot_trigger_start(self):
        a = self.make(targets=[target()], slots=[5, 6, 7, 8, 10])
        def nested(*args, **kwargs):
            a.command("start")
            a.command("stop")
            return False
        self.question.side_effect = nested
        a.clean_button.invoke()
        self.assertFalse(a.modal)
        self.assertEqual([x[0] for x in self.service.calls], ["stop"])

    def test_review_mismatched_locks_and_registrations(self):
        a = self.make(targets=[target()], slots=[5, 6, 7], locks={"5": "山"},
                      initial={"6": "逻各斯"})
        self.service.messages.append(dict(
            bench=["有人"]*4 + ["锁格待核对", "空位", "空位"] + ["有人"]*3,
            equipment=["", "", "待识别", "", "待核对"]))
        a._apply_messages()
        self.assertIn("锁格待核对", a.cell_labels[5]["text"])
        self.assertIn("登记待核对", a.cell_labels[6]["text"])
        self.assertIn("可用空位 1 格", a.bench_summary["text"])
        self.assertIn("1 格待核对", a.bench_summary["text"])
        self.assertIn("待识别", a.gear_labels[2]["text"])
        self.assertIn("有物品", a.gear_labels[4]["text"])

    def test_stop_during_confirmation_keeps_prior_generation(self):
        self.service.generation = 4
        a = self.make()
        a.command("refresh")
        self.assertEqual(self.service.calls[-1][2]["generation"], 4)
        self.service.generation = 5
        a.command("audit")
        self.assertEqual(self.service.calls[-1][2]["generation"], 5)

    def test_blocked_start_explains_actual_missing_step(self):
        a=self.make()
        a.start_button.invoke()
        self.assertEqual(a.state_label["text"],"未启动")
        self.assertIn("自动截图识别",a.status["text"])
        a.target_search.value.set("逻各斯")
        a.start_button.invoke()
        self.assertIn("添加干员",a.status["text"])
        button(a.pages["目标干员"],"添加干员").invoke()
        a.start_button.invoke()
        self.assertEqual(a.current,"整备区")
        self.assertIn("勾选",a.status["text"])
        self.assertFalse(self.service.calls)

    def test_read_only_import_without_purchase_or_permission(self):
        a=self.make()
        a.scan_button.invoke()
        self.assertEqual([c[0] for c in self.service.calls],["preview"])
        self.service.messages.extend([
            dict(mode="preview",busy=True),dict(
                cards=["不退者之盾","卡达","空弦","莎草","荒芜拉普兰德","真言"],
                bench=["有人"]*4+["空位"]*4+["有人","空位"],
                readout=dict(stable=True,source="游戏截图",kind="shop",money=91,
                             free=True,empty=["5","6","7","8","10"],gear=["5"],uncertain=False)),
            dict(busy=False)])
        a._apply_messages()
        for expected in ("金币 91","5、6、7、8、10","有装备的格 5","刷新免费"):
            self.assertIn(expected,a.scan_info["text"])
        self.assertIn("尚未授权",a.bench_summary["text"])
        a._pick_card(0)
        self.assertFalse(a.target_search.value.get())
        a._pick_card(4)
        self.assertEqual(a.target_search.value.get(),"荒芜拉普兰德")
        self.assertEqual(a.get_config()["targets"],[])
        self.assertEqual(a.get_config()["slots"],[])
        self.assertEqual(a.get_config()["initial"],{})
        self.assertEqual([c[0] for c in self.service.calls],["preview"])
        self.service.messages.extend([dict(mode="preview",busy=True),
            dict(busy=False,status="已暂停",reason="画面不完整")])
        a._apply_messages()
        self.assertFalse(a.scan_valid)
        self.assertEqual(a.cards[4]["text"],"待识别")

    def test_offline_front_page_uses_file_only(self):
        self.service.offline=True
        a=self.make()
        self.file.return_value="用户截图.png"
        a.scan_button.invoke()
        self.assertEqual(self.service.calls[0][0],"file")
        self.assertEqual(self.service.calls[0][2],{"path":"用户截图.png"})

    def test_unicode_digits_rejected_and_slots_sorted_numerically(self):
        a = self.make(targets=[target("逻各斯", STACK), target("山", KEEP)],
                      initial={"10": "逻各斯", "2": "逻各斯"},
                      locks={"9": "山", "1": "山"})
        self.assertIn("2、10 号", a.target_table.grid_slaves(row=1, column=3)[0]["text"])
        a.fields["low"].set("²")
        with self.assertRaises(ValueError):
            a.get_config()
        a.fields["low"].set("20")
        a.locks = {"10": "山", "2": "山"}
        a.initial = {"9": "逻各斯", "3": "逻各斯"}
        a._draw_targets()
        self.assertIn("2、10 号", a.target_table.grid_slaves(row=2, column=3)[0]["text"])
        self.assertIn("3、9 号", a.target_table.grid_slaves(row=1, column=3)[0]["text"])

    def test_audit_auto_sync_targets_elite_stale_lock_and_quick_gear(self):
        a = self.make(locks={"8": "旧精锐"})
        self.question.return_value = True
        audit_data = {
            "bench": [
                {"slot": 1, "state": "occupied", "name": "锡人", "tier": "normal"},
                {"slot": 2, "state": "occupied", "name": "逻各斯", "tier": "normal"},
                {"slot": 3, "state": "occupied", "name": "可露希尔", "tier": "elite"},
                {"slot": 4, "state": "occupied", "name": "山", "tier": "unsure"},
                {"slot": 5, "state": "empty", "name": "", "tier": "normal"},
                {"slot": 6, "state": "occupied", "name": "逻各斯", "tier": "normal"},
                {"slot": 7, "state": "unknown", "name": "", "tier": "unsure"},
                {"slot": 8, "state": "empty", "name": "", "tier": "normal"},
                {"slot": 9, "state": "empty", "name": "", "tier": "normal"},
                {"slot": 10, "state": "empty", "name": "", "tier": "normal"},
            ],
            "gear": ["", "", "", "", "维式重锤"],
        }
        self.service.messages.extend([
            dict(mode="audit", busy=True),
            dict(equipment=["", "", "", "", "维式重锤"], audit=audit_data),
            dict(busy=False, status="一键盘点完成"),
        ])
        a._apply_messages()
        # 旧锁 8 号已变空且用户确认解锁
        self.assertEqual(self.service.calls[0][0], "unlock")
        self.assertEqual(self.service.calls[0][2]["slots"], [8])
        self.assertEqual(a.locks, {"3": "可露希尔"})
        self.assertEqual(a.get_config()["slots"], [5, 8, 9, 10])
        self.assertIn("疑似精锐待核对", a.cell_labels[4]["text"])
        self.assertEqual(a.keep, {})

        # 先盘点后加目标：凑精锐后卖自动勾选并登记 2、6 号格
        a.target_search.value.set("逻各斯")
        a.new_action.set(STACK)
        a._add_target()
        self.assertEqual(a.initial, {"2": "逻各斯", "6": "逻各斯"})
        self.assertEqual(a.get_config()["slots"], [2, 5, 6, 8, 9, 10])

        # 改成直接秒卖：自动退回不勾选保护并标黄提示已有 2 只
        a.target_vars[0][1].set(SELL)
        self.assertEqual(a.initial, {})
        self.assertEqual(a.get_config()["slots"], [5, 8, 9, 10])
        self.assertIn("已有2只待核对", a.cell_labels[2]["text"])

        # 确认 4 号格疑似精锐为普通，并添加为买战力留精锐
        a._pick_bench_slot(4)
        a._mark_normal()
        a.target_search.value.set("山")
        a.new_action.set(KEEP)
        a._add_target()
        self.assertEqual(a.initial, {"4": "山"})
        self.assertIn(4, a.get_config()["slots"])

        # 装备点选填入 & 一键加入保留
        a._pick_gear_slot(4)
        self.assertEqual(a.gear_search.value.get(), "维式重锤")
        a._keep_scanned_gear()
        self.assertEqual(a.keep, {"维式重锤": 1})

    def test_layout_with_scrollbars(self):
        host = LayoutHost(self.root)
        a = self.make(host, targets=[target(), target("荒芜拉普兰德", KEEP), target("浊心斯卡蒂", SELL)],
                      slots=[5, 6, 7, 8, 10], keep={k:1 for k in self.items[:4]})
        self.service.messages.append(dict(cards=["荒芜拉普兰德"]*6, equipment=["不退者之盾"]*5))
        a._apply_messages()
        a.show("安全测试")
        self.root.update_idletasks()
        for size in ("1100x754","1100x620","820x530"):
            host.geometry(size)
            for section in SECTIONS:
                with self.subTest(size=size, section=section):
                    a.tabs[section].invoke()
                    page = a.pages[section]
                    # 未映射的 Tk 画布不自动布置嵌入框，按同样的宽度规则显式计算。
                    for _ in range(5):
                        self.root.update_idletasks()
                        page._resize()
                        page.body.place(x=0, y=0, width=max(page.body.winfo_reqwidth(),
                                        page.canvas.winfo_width()), height=page.body.winfo_reqheight())
                        self.root.update_idletasks()
                    for w in children(host, True):
                        if isinstance(w, (tk.Label, tk.Button, tk.Checkbutton, tk.Entry, ttk.Combobox)):
                            self.assertGreaterEqual(w.winfo_width()+1, w.winfo_reqwidth(), str(w))
                            self.assertGreaterEqual(w.winfo_height()+1, w.winfo_reqheight(), str(w))
                    if page.body.winfo_width() > page.canvas.winfo_width():
                        self.assertTrue(page.h.winfo_manager())
                    if page.body.winfo_height() > page.canvas.winfo_height():
                        self.assertTrue(page.v.winfo_manager())
                    if size.startswith("1100"):
                        self.assertFalse(page.h.winfo_manager())


if __name__ == "__main__":
    unittest.main()
