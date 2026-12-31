/* 共享状态、接口请求、配置辅助与按块脏检查增量渲染器 */

export const TOKEN = window.__SESSION_TOKEN__ || "";
export const MAX_KEEP_TOTAL = 24;
export const ACTIONS = ["凑精锐后卖", "买战力留精锐", "直接秒卖"];

export const MODE_DESC = {
  off: "仅按主目标刷卡，可独立开启盟约之币秒拖。",
  mix: "低于低线保命；区间内主目标与运营同刷（对子优先）；达高线停赚防溢出。",
  auto: "低于低线自动切运营；涨回高线切回主目标并顺手清 2 只运营对子。",
  focus: "专注只刷启用的卫戍运营干员，不受高低线影响。",
};

export const SPEED_DESC = {
  fast: "贴游戏动画墙全速刷卡与拖币，死守买前同帧核对红线",
  steady: "保守冷却与键鼠等待，电脑掉帧或卡顿时可随时切回",
};

export const REFRESH_DESC = {
  click: "直接点击游戏内「刷新」按钮，完全不受中文输入法或自定义改键影响（推荐）",
  key: "发送键盘 D 键刷新，需保持游戏英文输入法且未改刷新快捷键",
};

export const MAJOR_BOND_NAMES = new Set([
  "炎", "萨尔贡", "维多利亚", "谢拉格", "阿戈尔",
  "叙拉古", "卡西米尔", "乌萨斯", "伊比利亚", "莱塔尼亚",
]);

export const ROMAN_TIER = { 6: "VI", 5: "V", 4: "IV", 3: "III", 2: "II", 1: "I" };
export const SPECIAL_SHOP_GEAR = new Set(["盟约之币", "信标", "拟态物质"]);

export const state = {
  offline: false,
  appVersion: "2.1.10",
  isAdmin: true,
  updateInfo: null,
  updateDismissedVersion: "",
  bootId: "",
  retiredBootIds: new Set(),
  restarting: false,
  activeTab: "cockpit",
  compactMode: false,
  savedWindowSize: null,
  version: 0,
  busy: false,
  status: "",
  statusError: false,
  config: null,
  operators: [],
  operatorMeta: {},
  bonds: [],
  strategies: [],
  stackers: [],
  estimatePresets: [],
  items: [],
  itemMeta: {},
  hotGear: [],
  defaultHotOperators: [],
  cards: ["待识别", "待识别", "待识别", "待识别", "待识别", "待识别"],
  bench: Array(10).fill("待识别"),
  equipment: ["", "", "", "", ""],
  readout: null,
  scanValid: false,
  scannedBench: {},
  auditSeq: 0,
  serverBench: null,
  savingBenches: new Set(),
  preflight: null,
  preflightSeq: 0,
  preflightLoading: false,
  hasPreview: false,
  previewSeq: 0,
  autoClearedSeq: 0,
  disabledSeq: 0,
  benchBgSlots: [],
  calibration: { manual: false, bench_dx: 0, gear_dx: 0, shop_cal: null },
  calibMode: "shop",
  calibStep: "shop1",
  calibDraft: {
    width: 1680, height: 1004, viewport: null, aspectHint: "", skin: "light", benchDy: 0,
    bench_dx: 0, gear_dx: 0, benchDone: false, gearDone: false, autoBench: 0, autoGear: 0,
    bench_slot_dx: [0, 0, 0, 0, 0, 0, 0, 0, 0, 0], benchSlotFocus: 0, benchSlotModified: false,
    shopModified: false, shop1Done: false, shop6Done: false, refreshDone: false,
    defaultShop: null, shop: null,
  },
  healCount: 0,
  diagnosis: null,
  logs: [],
  cachedAvatars: 0,
  cachedGearIcons: 0,
  selectedSlot: null,
  pickerKind: "targets",
  pickerAction: "凑精锐后卖",
  pickerSort: "tier",
  pickerFilter: "all",
  pickerBond: "all",
  pickerEditHot: false,
  pickerShowAll: false,
  gearPickerTier: "all",
  gearPickerAttr: "all",
  gearPickerAutoBuy: true,
  activeStrategyModal: null,
  modalStackers: ["锏"],
  modalBondCaps: {},
  estModalStackers: ["锏"],
  saveTimer: null,
  pollTimer: null,
  confirmResolve: null,
};

export const $ = (id) => document.getElementById(id);

export function avatarUrl(name, cacheBust = "") {
  const q = new URLSearchParams({ name });
  if (cacheBust) q.set("v", cacheBust);
  return `/api/avatar?${q.toString()}`;
}

export function stripEliteName(raw) {
  const s = String(raw || "").trim();
  if (s.startsWith("精锐·")) {
    return { base: s.slice(3), isElite: true };
  }
  return { base: s, isElite: false };
}

export function gearIconUrl(name, cacheBust = "") {
  const q = new URLSearchParams({ name: stripEliteName(name).base || name });
  if (cacheBust) q.set("v", cacheBust);
  return `/api/gear_icon?${q.toString()}`;
}

export function opMeta(name) {
  return state.operatorMeta[name] || { rarity: 0, tier: 0 };
}

export function gearMeta(name) {
  const base = stripEliteName(name).base;
  return state.itemMeta[base] || {
    tier: 0, price: 0, upgrade_num: 0, can_merge: false, in_shop: false, consumable: false, desc: "",
  };
}

export function canShopBuyGear(name) {
  if (!name || SPECIAL_SHOP_GEAR.has(name)) return false;
  return Boolean(gearMeta(name).in_shop);
}

export function liveGearCap(cfg = state.config) {
  const holders = (cfg && cfg.gear_holders) ? Object.keys(cfg.gear_holders).length : 0;
  return Math.min(MAX_KEEP_TOTAL, 4 + holders * 2);
}

export function totalKeepCount(cfg = state.config) {
  if (!cfg || !cfg.keep) return 0;
  return Object.values(cfg.keep).reduce((a, b) => a + Number(b || 0), 0);
}

export function trimKeepToCap(cfg = state.config) {
  const cap = liveGearCap(cfg);
  let excess = totalKeepCount(cfg) - cap;
  if (excess <= 0) return 0;
  const buySet = new Set(cfg.buy_keep || []);
  const entries = Object.keys(cfg.keep).sort((a, b) => {
    const ba = buySet.has(a) ? 1 : 0;
    const bb = buySet.has(b) ? 1 : 0;
    if (ba !== bb) return ba - bb;
    const ma = gearMeta(a);
    const mb = gearMeta(b);
    if ((ma.tier || 0) !== (mb.tier || 0)) return (ma.tier || 0) - (mb.tier || 0);
    return (cfg.keep[b] || 0) - (cfg.keep[a] || 0);
  });
  let removed = 0;
  while (excess > 0) {
    let changed = false;
    for (const name of entries) {
      if (excess <= 0) break;
      if ((cfg.keep[name] || 0) > 1) {
        cfg.keep[name] -= 1;
        excess -= 1;
        removed += 1;
        changed = true;
      }
    }
    if (!changed) break;
  }
  for (const name of entries) {
    if (excess <= 0) break;
    if ((cfg.keep[name] || 0) > 0) {
      excess -= cfg.keep[name];
      removed += cfg.keep[name];
      delete cfg.keep[name];
      cfg.buy_keep = (cfg.buy_keep || []).filter((x) => x !== name);
    }
  }
  return removed;
}

export function enabledActionMap() {
  const c = state.config;
  const m = {};
  if (!c) return m;
  if (c.earn_mode === "focus") {
    c.earn_targets.filter((r) => r.enabled).forEach((r) => (m[r.name] = r.action));
  } else if (c.earn_mode === "auto" || c.earn_mode === "mix") {
    c.earn_targets.filter((r) => r.enabled).forEach((r) => (m[r.name] = r.action));
    c.targets.filter((r) => r.enabled).forEach((r) => (m[r.name] = r.action));
  } else {
    c.targets.filter((r) => r.enabled).forEach((r) => (m[r.name] = r.action));
  }
  return m;
}

export function holdingSummary(name) {
  const c = state.config;
  const held = Object.entries(c.initial).filter(([, v]) => v === name).map(([k]) => Number(k)).sort((a, b) => a - b);
  const locked = Object.entries(c.locks).filter(([, v]) => v === name).map(([k]) => Number(k)).sort((a, b) => a - b);
  const parts = [];
  if (held.length) parts.push(`持有 ${held.length} 只（${held.join("、")}号）`);
  if (locked.length) parts.push(`精锐锁（${locked.join("、")}号）`);
  return {
    text: parts.join(" · ") || "当前未持有",
    hasState: held.length > 0 || locked.length > 0,
    isLocked: locked.length > 0,
  };
}

export function toast(msg, isError = false) {
  const box = $("toast-box");
  if (!box) return;
  const el = document.createElement("div");
  el.className = "toast" + (isError ? " is-error" : "");
  el.textContent = msg;
  box.appendChild(el);
  setTimeout(() => el.remove(), 3200);
}

export function askConfirm(title, body, okText = "确认", danger = false) {
  return new Promise((resolve) => {
    state.confirmResolve = resolve;
    $("confirm-title").textContent = title;
    $("confirm-body").textContent = body;
    const okBtn = $("confirm-ok");
    okBtn.textContent = okText;
    okBtn.className = danger ? "btn btn-danger" : "btn btn-primary";
    $("confirm-modal").classList.remove("hidden");
    okBtn.focus();
  });
}

export function closeConfirm(result) {
  $("confirm-modal").classList.add("hidden");
  const fn = state.confirmResolve;
  state.confirmResolve = null;
  if (fn) fn(result);
}

export async function apiGet(path) {
  const res = await fetch(path, { cache: "no-store" });
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return res.json();
}

export async function apiPost(path, body) {
  const res = await fetch(path, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "X-Session-Token": TOKEN,
    },
    body: JSON.stringify(body),
  });
  const data = await res.json();
  if (!res.ok || !data.ok) {
    throw new Error(data.error || `请求失败 (${res.status})`);
  }
  return data;
}

let serverStateHandler = null;
export function setServerStateHandler(fn) {
  serverStateHandler = fn;
}

// 按格比较，服务端更新某一格时不丢弃另一格还没保存的手动操作。
export const BENCH_MAPS = ["initial", "locks", "gear_holders", "gear_holder_items"];
export function benchRows(c) {
  return Array.from({ length: 10 }, (_, i) => JSON.stringify([
    c.slots.includes(i + 1), ...BENCH_MAPS.map(key => c[key]?.[i + 1]),
  ]));
}

export function scheduleSave(immediate = false) {
  if (state.saveTimer) {
    clearTimeout(state.saveTimer);
    state.saveTimer = null;
  }
  const run = async () => {
    state.saveTimer = null;
    if (!state.config || state.busy) return false;
    const sent = benchRows(state.config);
    state.savingBenches.add(sent);
    try {
      const res = await apiPost("/api/config", { config: state.config });
      if (res.state && serverStateHandler) {
        serverStateHandler(res.state, { preserveConfig: true });
      }
      return true;
    } catch (err) {
      toast(err.message, true);
      return false;
    } finally {
      state.savingBenches.delete(sent);
    }
  };
  if (immediate) return run();
  state.saveTimer = setTimeout(run, 260);
  return Promise.resolve(true);
}

export function validateBeforeStart() {
  const c = state.config;
  if (!c) return false;
  const hasBeacon = Boolean(c.beacon_enabled && (c.beacon_targets || []).some(
    (r) => r.enabled && (!r.quota || (r.sent || 0) < r.quota)
  ));
  const hasBuyGear = Boolean(c.buy_gear_enabled && (c.buy_keep || []).length);
  if (c.earn_mode === "focus") {
    if (!c.earn_targets.some((r) => r.enabled) && !hasBeacon && !hasBuyGear) {
      toast("请先在「卫戍运营」启用至少一名运营干员。", true);
      return false;
    }
  } else if (c.earn_mode === "mix") {
    if (!c.targets.some((r) => r.enabled) && !c.earn_targets.some((r) => r.enabled) && !hasBeacon && !hasBuyGear) {
      toast("请先在「主目标干员」或「卫戍运营」启用至少一名干员。", true);
      return false;
    }
  } else {
    if (!c.targets.some((r) => r.enabled) && !hasBeacon && !hasBuyGear) {
      toast("请先在「主目标干员」启用至少一名要买的干员（或开启联机信标批发 / 自动买装备）。", true);
      return false;
    }
    if (c.earn_mode === "auto" && !c.earn_targets.some((r) => r.enabled)
        && !c.targets.some((r) => r.enabled && r.name === c.refill)) {
      toast("已开启低金自动切，请启用运营干员或选择已启用的补金币主目标。", true);
      return false;
    }
  }
  const lockedSet = new Set(Object.keys(c.locks).map(Number));
  const usable = c.slots.filter((s) => !lockedSet.has(s));
  if (!usable.length) {
    toast("请先在整备席勾选至少一个允许操作的空位。", true);
    return false;
  }
  const slotSet = new Set(c.slots);
  const badInit = Object.keys(c.initial).map(Number).filter((s) => !slotSet.has(s));
  if (badInit.length) {
    toast(`已登记干员落在未勾选格（${badInit.join("、")} 号），请先核对。`, true);
    return false;
  }
  return true;
}

export async function sendCommand(mode, extra = {}) {
  if (mode !== "stop" && state.busy) {
    toast("当前任务正在运行，请先停止。", true);
    return null;
  }
  if (mode === "start" && !validateBeforeStart()) {
    return null;
  }
  if (["start", "apply_strategy", "unlock", "clear_state"].includes(mode)) {
    if (mode === "start" || mode === "apply_strategy") state.scannedBench = {};
    // 这些请求由服务端同步保存配置，旧的延迟保存不能再覆盖其结果。
    clearTimeout(state.saveTimer);
    state.saveTimer = null;
  }
  try {
    const payload = { mode, ...extra };
    const audit = state.scannedBench;
    if (mode !== "stop" && mode !== "prefetch_avatars" && mode !== "prefetch_gear_icons" && !payload.config) {
      payload.config = state.config;
    }
    const res = await apiPost("/api/command", payload);
    // 解锁请求在途时若已开始另一局或切换策略，即使解锁成功也不能再应用旧盘点。
    const staleUnlock = mode === "unlock" && audit !== state.scannedBench;
    if (res.state && serverStateHandler) {
      serverStateHandler(res.state, {
        preserveConfig: mode !== "clear_state" && mode !== "unlock" && mode !== "apply_strategy",
      });
    }
    return staleUnlock ? null : res;
  } catch (err) {
    toast(err.message, true);
    return null;
  }
}

/* 按块指纹脏检查：仅重画数据真正变化的模块，杜绝轮询整页重绘导致的闪烁与下拉重置 */
const renderers = {};
const lastFingerprints = {};

export function registerRenderers(map) {
  Object.assign(renderers, map);
}

export function invalidateRender(...keys) {
  if (!keys.length) {
    Object.keys(lastFingerprints).forEach((k) => delete lastFingerprints[k]);
    return;
  }
  keys.forEach((k) => delete lastFingerprints[k]);
}

function sectionFingerprint(key) {
  const c = state.config;
  const lastLog = state.logs.length ? state.logs[state.logs.length - 1] : null;
  const logSig = lastLog ? `${state.logs.length}|${lastLog.t}|${lastLog.text}` : "0";
  switch (key) {
    case "header":
      return JSON.stringify([
        state.offline, state.busy, state.status, state.statusError, state.compactMode,
        state.appVersion, state.isAdmin, state.updateInfo, state.updateDismissedVersion,
        c.speed_mode, c.refresh_mode, state.readout, c.slots, c.locks, c.gear_holders,
        state.calibration, state.healCount, state.hasPreview, state.cachedAvatars, state.cachedGearIcons,
      ]);
    case "feed":
      return JSON.stringify([
        state.offline, state.busy, state.status, state.statusError, state.compactMode,
        logSig, c.strategy, c.speed_mode, state.readout, c.slots, c.locks, c.gear_holders,
        state.healCount, state.diagnosis,
      ]);
    case "strategy":
      return JSON.stringify([
        state.busy, c.strategy, c.stop_money, c.stop_elites, c.auto_upgrade_6,
        c.upgrade_buffer, c.bond_caps, c.targets.filter((r) => r.enabled).map((r) => r.name),
        state.strategies.length,
      ]);
    case "shop":
      return JSON.stringify([
        state.busy, state.scanValid, state.hasPreview, state.readout, state.cards,
        c.earn_mode, c.targets.map((r) => [r.name, r.enabled]),
        c.earn_targets.map((r) => [r.name, r.enabled]),
        c.buy_gear_enabled, c.buy_keep,
      ]);
    case "board":
      return JSON.stringify([
        state.busy, c.slots, c.locks, c.initial, c.gear_holders, c.gear_holder_items,
        state.bench, state.equipment, state.scannedBench, state.selectedSlot,
        c.use_coin_gear, c.use_mimic_gear, c.clear_gear, state.calibration,
        c.targets.map((r) => r.name), c.earn_targets.map((r) => r.name),
      ]);
    case "targets":
      return JSON.stringify([
        state.busy, c.targets, c.earn_targets, c.earn_mode, c.low, c.high, c.balance, c.refill,
        c.initial, c.locks, state.stackers.length,
      ]);
    case "beacon":
      return JSON.stringify([
        state.busy, c.beacon_enabled, c.beacon_min_money, c.beacon_max_stock,
        c.beacon_hold_without, c.beacon_targets,
      ]);
    case "gear":
      return JSON.stringify([
        state.busy, c.keep, c.buy_keep, c.buy_gear_enabled, c.buy_gear_min_money,
        c.gear_holders, c.gear_holder_items, state.equipment, c.locks,
        state.scannedBench, state.bench,
      ]);
    case "tools":
      return JSON.stringify([
        state.busy, c.speed_mode, c.refresh_mode, c.turbo, c.balance, c.limit, state.updateInfo, logSig,
      ]);
    default:
      return String(Math.random());
  }
}

function runSection(key, force) {
  const fn = renderers[key];
  if (!fn) return;
  const fp = sectionFingerprint(key);
  if (!force && lastFingerprints[key] === fp) return;
  lastFingerprints[key] = fp;
  fn();
}

export function renderDirty({ force = false, only = null } = {}) {
  if (!state.config) return;
  if (only) {
    only.forEach((k) => runSection(k, force));
    return;
  }
  runSection("header", force);
  runSection("feed", force);
  if (state.compactMode) return;

  if (state.activeTab === "cockpit") {
    runSection("strategy", force);
    runSection("shop", force);
    runSection("board", force);
    runSection("targets", force);
    runSection("beacon", force);
  } else if (state.activeTab === "gear") {
    runSection("gear", force);
  } else if (state.activeTab === "tools") {
    runSection("tools", force);
  }
  if (state.activeStrategyModal && renderers.strategyModal) {
    renderers.strategyModal();
  }
}

export function renderAll() {
  renderDirty({ force: true });
}
