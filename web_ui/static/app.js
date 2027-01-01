/* 卫戍协议小助手 现代罗德岛战术终端主入口（ES 模块化架构） */
import {
  $, apiGet, apiPost, askConfirm, BENCH_MAPS, benchRows, closeConfirm, enabledActionMap, liveGearCap,
  invalidateRender, registerRenderers, renderAll, renderDirty, scheduleSave, sendCommand,
  setServerStateHandler, state, stripEliteName, toast, TOKEN, totalKeepCount, trimKeepToCap,
} from "./state.js";
import {
  renderBench, renderHeaderAndStatus, renderLiveFeed, renderShop, setBoardCallbacks,
} from "./board.js";
import {
  clearAllState, clearSlotsWithConfirm, quickAddGear, quickAddOperator,
  renderBeaconPanel, renderGearPage, renderTargetLists, renderToolsAndLogs,
  setSyncFromAuditCallback,
} from "./targets.js";
import {
  applyActiveStrategy, applyArcane999Preset, closeEstimateModal, closeStrategyModal, openEstimateModal,
  renderStrategyModal, renderStrategyStrip, runModalEstimate, runStrategyEstimate,
  setAllModalBondCaps, triggerPreflight,
} from "./strategy.js";
import {
  calibAffine, closeCalibrateModal, closeGearPicker, closePicker, grabCalibrateFrame,
  openCalibrateModal, openGearPicker, openPicker, renderCalibrateOverlay,
  renderGearPicker, renderPickerGrid, runCalibrateTest, setCalibrateMode, setPickersCallbacks,
} from "./pickers.js";

const HOTKEYS = [
  ...Array.from({ length: 12 }, (_, i) => `F${i + 1}`),
  "HOME", "END", "INSERT", "PAUSE", "PAGEUP", "PAGEDOWN",
];
const DEFAULT_HOTKEYS = { start_hotkey: "F8", stop_hotkey: "F9" };
const HOTKEY_FIELDS = { start_hotkey: "select-start-hotkey", stop_hotkey: "select-stop-hotkey" };
let savingHotkeys = false;

// 下拉框允许暂存新值，所有操作提示仅采用服务端确认过的按键。
function syncHotkeyFields() {
  for (const [field, id] of Object.entries(HOTKEY_FIELDS)) {
    const el = $(id);
    if (!el) continue;
    el.disabled = state.busy || savingHotkeys || !state.config;
    if (!savingHotkeys && state.config) {
      state.config[field] = state.hotkeys[field];
      if (el.value !== state.hotkeys[field]) el.value = state.hotkeys[field];
    }
  }
}

function bindHotkeys() {
  for (const [field, id] of Object.entries(HOTKEY_FIELDS)) {
    const el = $(id);
    if (!el) continue;
    for (const key of HOTKEYS) {
      const opt = document.createElement("option");
      opt.value = opt.textContent = key;
      el.appendChild(opt);
    }
    el.value = DEFAULT_HOTKEYS[field];
    el.addEventListener("change", async () => {
      if (state.busy || savingHotkeys || !state.config) return;
      const value = el.value;
      const other = field === "start_hotkey" ? "stop_hotkey" : "start_hotkey";
      if (!HOTKEYS.includes(value) || value === state.hotkeys[other]) {
        syncHotkeyFields();
        toast("请为启动和急停选择两个不同的功能键。", true);
        return;
      }
      savingHotkeys = true;
      state.config[field] = value;
      syncHotkeyFields();
      const saved = await scheduleSave(true);
      savingHotkeys = false;
      syncHotkeyFields();
      if (saved && state.hotkeys[field] !== value) {
        toast(`未能确认改键，当前急停键为 ${state.hotkeys.stop_hotkey}。`, true);
      } else if (saved) {
        const { start_hotkey, stop_hotkey } = state.hotkeys;
        toast(`已保存。启动 / 暂停 ${start_hotkey}，急停 ${stop_hotkey}。`);
      }
    });
  }
}

function switchTab(tabName) {
  state.activeTab = tabName;
  document.querySelectorAll(".nav-tab").forEach((t) => {
    t.classList.toggle("active", t.dataset.tab === tabName);
  });
  document.querySelectorAll(".tab-panel").forEach((p) => {
    p.classList.toggle("active", p.id === `tab-${tabName}`);
  });
  renderDirty();
}

/* 休整期一键切换「精简小窗」模式（不强行置顶遮挡游戏截图，点击游戏即自然切前台） */
function setCompactMode(enabled) {
  const next = Boolean(enabled);
  if (state.compactMode === next) return;
  state.compactMode = next;
  document.body.classList.toggle("is-compact", next);
  try {
    if (next) {
      if (window.outerWidth > 540) {
        state.savedWindowSize = { w: window.outerWidth, h: window.outerHeight };
      }
      window.resizeTo(460, 320);
    } else if (state.savedWindowSize) {
      window.resizeTo(state.savedWindowSize.w, state.savedWindowSize.h);
    } else {
      window.resizeTo(1240, 840);
    }
  } catch {
    // 浏览器标签页禁止窗口缩放时，仍丝滑切换为精简视图布局
  }
  renderDirty({ force: true });
}

function toggleCompactMode() {
  setCompactMode(!state.compactMode);
}

function syncFromAudit() {
  if (state.busy) return;
  const entries = Object.values(state.scannedBench);
  if (!entries.length) return;
  const c = state.config;
  const actions = enabledActionMap();
  const slotSet = new Set(c.slots);

  entries.forEach((e) => {
    const k = String(e.slot);
    if (e.state === "occupied" && e.tier === "elite" && e.name) {
      c.locks[k] = e.name;
      delete c.initial[k];
      slotSet.delete(e.slot);
    }
  });

  const normalByName = {};
  entries.forEach((e) => {
    const k = String(e.slot);
    if (e.state === "occupied" && e.tier === "normal" && e.name && !c.locks[k]) {
      (normalByName[e.name] ||= []).push(e.slot);
    }
  });

  entries.forEach((e) => {
    const k = String(e.slot);
    if (c.locks[k]) {
      slotSet.delete(e.slot);
      delete c.initial[k];
      state.bench[e.slot - 1] = e.state === "occupied" ? `锁 ${c.locks[k]}` : "锁格待核对";
      return;
    }
    if (c.gear_holders && Object.prototype.hasOwnProperty.call(c.gear_holders, k)) {
      slotSet.delete(e.slot);
      delete c.initial[k];
      return;
    }
    if (e.state === "empty") {
      delete c.initial[k];
      slotSet.add(e.slot);
      state.bench[e.slot - 1] = "空位";
    } else if (e.state === "unknown" || !e.name) {
      delete c.initial[k];
      slotSet.delete(e.slot);
      state.bench[e.slot - 1] = "待核对";
    } else if (e.tier === "unsure") {
      delete c.initial[k];
      slotSet.delete(e.slot);
      state.bench[e.slot - 1] = `${e.name}（疑似精锐）`;
    } else {
      const act = actions[e.name];
      const copies = normalByName[e.name] || [];
      if ((act === "凑精锐后卖" || act === "买战力留精锐") && copies.slice(0, 2).includes(e.slot)) {
        slotSet.add(e.slot);
        c.initial[k] = e.name;
        state.bench[e.slot - 1] = "有人";
      } else {
        delete c.initial[k];
        slotSet.delete(e.slot);
        state.bench[e.slot - 1] = `${e.name}（保护）`;
      }
    }
  });

  c.slots = Array.from(slotSet).sort((a, b) => a - b);
}

async function handleAuditResult(audit) {
  const map = {};
  (audit.bench || []).forEach((item) => {
    map[Number(item.slot)] = { ...item };
  });
  state.scannedBench = map;
  if (Array.isArray(audit.gear) && audit.gear.length === 5) {
    state.equipment = [...audit.gear];
  }
  const stale = [];
  Object.entries(state.config.locks).sort((a, b) => Number(a[0]) - Number(b[0])).forEach(([k, oldName]) => {
    const entry = map[Number(k)];
    if (!entry) return;
    if (entry.state === "empty") {
      stale.push({ key: k, desc: `${k} 号格（原锁 ${oldName} → 已为空位）` });
    } else if (entry.state === "occupied" && entry.name && (entry.name !== oldName || entry.tier === "normal")) {
      stale.push({ key: k, desc: `${k} 号格（原锁 ${oldName} → 现为 ${entry.name}）` });
    }
  });
  if (stale.length) {
    const ok = await askConfirm(
      "旧精锐锁格已变化",
      `一键盘点发现以下旧精锐锁格已变空或换人：\n${stale.map((x) => x.desc).join("\n")}\n\n要解除这些旧锁格吗？`,
      "解除旧锁"
    );
    if (state.busy || state.scannedBench !== map) return;
    if (ok) {
      const unlockIds = stale.map((x) => Number(x.key));
      // 由服务端解除持久锁。请求失败或回包已过期时，不能把格子当作已解锁继续保存。
      const seq = state.auditSeq;
      const res = await sendCommand("unlock", { slots: unlockIds });
      if (state.busy || !res?.state || state.config !== res.state.config
          || res.state.mode !== "audit" || state.auditSeq !== seq
          || unlockIds.some(slot => state.config.locks[slot])) {
        if (state.scannedBench === map) state.scannedBench = {};
        return;
      }
      // 解锁回包改变了 locks，仅本次盘点仍可继续应用。
      state.scannedBench = map;
    }
  }
  syncFromAudit();
  renderAll();
  scheduleSave(true);
  toast("一键盘点已同步整备席和装备状态。");
}

function syncServerBench(config, replace, runningOrStopped) {
  const prev = state.serverBench;
  const next = benchRows(config);
  state.serverBench = next;
  if (!state.config) return;
  // 自己的保存回包可能比下一次手动勾格晚到，不能覆盖后一次编辑。
  if (!runningOrStopped && [...state.savingBenches].some(sent => sent.every((row, i) => row === next[i]))) return;
  const local = benchRows(state.config);
  const slots = new Set(state.config.slots);
  next.forEach((row, i) => {
    if (row === local[i] || (!runningOrStopped && !replace && row === prev?.[i])) return;
    state.scannedBench = {};
    if (replace) return;
    const slot = i + 1;
    if (config.slots.includes(slot)) slots.add(slot);
    else slots.delete(slot);
    for (const key of BENCH_MAPS) {
      if (config[key]?.[slot] !== undefined) state.config[key][slot] = config[key][slot];
      else delete state.config[key][slot];
    }
  });
  if (!replace) state.config.slots = [...slots].sort((a, b) => a - b);
}

function applyServerState(data, { preserveConfig = false } = {}) {
  // 拒绝已被新实例替换的旧 boot_id 迟到响应，并拒绝同实例下的过期 version（P1-10）！
  const incomingBoot = data.boot_id ? String(data.boot_id) : "";
  if (incomingBoot && state.retiredBootIds && state.retiredBootIds.has(incomingBoot)) {
    return;
  }
  const isNewBoot = Boolean(incomingBoot && state.bootId && incomingBoot !== state.bootId);
  if (isNewBoot) {
    if (state.retiredBootIds) state.retiredBootIds.add(state.bootId);
    state.bootId = incomingBoot;
    state.version = 0;
  } else if (
    Number(data.version || 0) > 0 && Number(state.version || 0) > 0
    && Number(data.version) < Number(state.version)
  ) {
    return;
  }
  if (incomingBoot && !state.bootId) state.bootId = incomingBoot;
  state.offline = Boolean(data.offline);
  if (data.app_version) state.appVersion = String(data.app_version);
  if (typeof data.is_admin === "boolean") state.isAdmin = data.is_admin;
  if (data.update && typeof data.update === "object") state.updateInfo = data.update;
  const prevBusy = state.busy;
  state.busy = Boolean(data.busy);
  const firstSnapshot = !state.config || isNewBoot;
  if (firstSnapshot || prevBusy || state.busy
      || (data.mode === "start" && Object.keys(state.scannedBench).length)) state.scannedBench = {};
  if (data.config) syncServerBench(data.config, firstSnapshot || !preserveConfig, prevBusy || state.busy);
  state.status = data.status || "";
  state.statusError = Boolean(data.status_error);
  state.cards = data.cards || state.cards;
  state.bench = data.bench || state.bench;
  state.equipment = data.equipment || state.equipment;
  state.readout = data.readout || null;
  state.scanValid = Boolean(data.scan_valid);
  state.hasPreview = Boolean(data.has_preview);
  state.previewSeq = data.preview_seq || 0;
  state.logs = data.logs || [];
  state.benchBgSlots = Array.isArray(data.bench_bg_slots) ? data.bench_bg_slots : [];
  if (data.calibration && typeof data.calibration === "object") {
    state.calibration = {
      manual: Boolean(data.calibration.manual),
      bench_dx: Number(data.calibration.bench_dx) || 0,
      gear_dx: Number(data.calibration.gear_dx) || 0,
      shop_cal: data.calibration.shop_cal || null,
    };
  }
  state.cachedAvatars = data.cached_avatars || 0;
  state.cachedGearIcons = data.cached_gear_icons || 0;
  state.healCount = Number(data.heal_count || 0);
  state.diagnosis = (data.diagnosis && typeof data.diagnosis === "object") ? data.diagnosis : null;

  if (firstSnapshot || !preserveConfig) {
    state.config = data.config;
    state.config.gear_holders = state.config.gear_holders || {};
    state.config.gear_holder_items = state.config.gear_holder_items || {};
    state.config.beacon_targets = state.config.beacon_targets || [];
    state.config.buy_keep = Array.isArray(state.config.buy_keep) ? state.config.buy_keep : [];
    state.config.bond_caps = state.config.bond_caps || {};
    state.config.refresh_mode = state.config.refresh_mode || "click";
    state.config.refresh_key = (state.config.refresh_key || "D").toUpperCase();
    state.config.sell_key = (state.config.sell_key || "X").toUpperCase();
  } else if (data.config && data.version !== state.version) {
    if (Array.isArray(data.config.beacon_targets)) {
      state.config.beacon_targets = data.config.beacon_targets;
    }
    const disabledMain = new Set(data.config.targets.filter((r) => !r.enabled).map((r) => r.name));
    const disabledEarn = new Set((data.config.earn_targets || []).filter((r) => !r.enabled).map((r) => r.name));
    const newlyDisabled = (data.disabled_seq && data.disabled_seq !== state.disabledSeq && Array.isArray(data.disabled_ops))
      ? new Set(data.disabled_ops)
      : new Set();
    if (data.disabled_seq && data.disabled_seq > state.disabledSeq) {
      state.disabledSeq = data.disabled_seq;
    }
    state.config.targets.forEach((r) => {
      if (disabledMain.has(r.name) && (newlyDisabled.has(r.name) || (data.config.locks && Object.values(data.config.locks).includes(r.name)))) {
        r.enabled = false;
      }
    });
    (state.config.earn_targets || []).forEach((r) => {
      if (disabledEarn.has(r.name) && (newlyDisabled.has(r.name) || (data.config.locks && Object.values(data.config.locks).includes(r.name)))) {
        r.enabled = false;
      }
    });
  }

  if (data.config) {
    const { start_hotkey = DEFAULT_HOTKEYS.start_hotkey, stop_hotkey = DEFAULT_HOTKEYS.stop_hotkey } = data.config;
    if (start_hotkey !== state.hotkeys?.start_hotkey || stop_hotkey !== state.hotkeys?.stop_hotkey) {
      state.hotkeys = { start_hotkey, stop_hotkey };
      invalidateRender("header", "feed", "strategy");
    }
    syncHotkeyFields();
  }

  if (data.auto_cleared_seq && data.auto_cleared_seq !== state.autoClearedSeq) {
    state.autoClearedSeq = data.auto_cleared_seq;
    if (data.auto_cleared_slots && data.auto_cleared_slots.length) {
      toast(`只读识别发现 ${data.auto_cleared_slots.join("、")} 号格已变空，已自动清锁并恢复勾选。`);
    }
  }

  // 服务端一直保留最后一次盘点。首次载入只记序号，盘点事件可能比空闲事件先到。
  if (firstSnapshot || data.mode !== "audit") {
    state.auditSeq = data.audit_seq || 0;
  } else if (!state.busy && data.audit_seq && data.audit_seq !== state.auditSeq && data.audit) {
    state.auditSeq = data.audit_seq;
    handleAuditResult(data.audit);
  }

  if (data.preflight_seq && data.preflight_seq !== state.preflightSeq && data.preflight) {
    state.preflightSeq = data.preflight_seq;
    state.preflight = data.preflight;
    state.preflightLoading = false;
    const lvl = data.preflight.readout && data.preflight.readout.shop_level;
    if (lvl && $("strat-est-level")) {
      $("strat-est-level").value = String(lvl >= 6 ? 6 : 5);
    }
  } else if (!state.busy && state.preflightLoading) {
    state.preflightLoading = false;
  }

  state.version = data.version || state.version;
  // 按块指纹增量刷新：日志滚动时只刷新播报区，绝不重画正在操作的下拉框与输入框
  renderDirty();
}

function waitForReconnectReload(oldBootId, timeoutMs = 15000) {
  const deadline = Date.now() + timeoutMs;
  const waitReady = async () => {
    try {
      const res = await fetch("/api/bootstrap", { cache: "no-store" });
      if (res.ok) {
        const data = await res.json();
        if (data.boot_id && data.boot_id !== oldBootId) {
          window.location.reload();
          return;
        }
      }
    } catch {
      // 等待新服务就绪
    }
    if (Date.now() < deadline) {
      setTimeout(waitReady, 250);
    } else {
      state.restarting = false;
      $("restart-btn").disabled = false;
      toast("重启超时，请检查小助手或重新打开。", true);
      pollLoop();
    }
  };
  setTimeout(waitReady, 350);
}

async function restartApp() {
  if (state.restarting) return;
  if (state.busy) {
    const ok = await askConfirm("停止并重启小助手", "当前正在运行任务，点击确认将先立即停止任务并在原窗口热重启。", "停止并重启", true);
    if (!ok) return;
  }
  state.restarting = true;
  if (state.pollTimer) {
    clearTimeout(state.pollTimer);
    state.pollTimer = null;
  }
  const oldBootId = state.bootId;
  $("restart-btn").disabled = true;
  $("status-text").textContent = "正在原地热重启小助手，马上自动重连…";
  $("status-strip").classList.add("is-busy");
  toast("正在原地热重启小助手…");
  try {
    await apiPost("/api/command", { mode: "restart", config: state.config });
  } catch {
    // 重启中连接可能瞬间断开
  }
  waitForReconnectReload(oldBootId, 12000);
}

async function checkForUpdateManual() {
  if (state.offline) {
    toast("离线预览模式不会联网检查更新。");
    return;
  }
  toast("正在通过国内加速镜像检查最新版本…");
  try {
    const res = await apiPost("/api/update/check", {});
    if (res.update) {
      state.updateInfo = res.update;
      state.updateDismissedVersion = "";
      renderDirty({ only: ["header", "tools"] });
      if (res.update.has_update) {
        toast(`发现新版本 v${res.update.latest_version}，已在顶栏提示！`);
      } else {
        toast(res.update.message || `当前已是最新版本 v${state.appVersion}。`);
      }
    }
  } catch (err) {
    toast(err.message || "检查更新失败", true);
  }
}

async function applyHotUpdate() {
  if (state.restarting || state.busy) return;
  const ver = (state.updateInfo && state.updateInfo.latest_version) || "新版";
  const ok = await askConfirm(
    `立即热更新至 v${ver}`,
    `将下载不到 1 MB 的轻量热更新包、校验 SHA256 并在原窗口重启生效（失败会自动回滚旧版）。确定开始吗？`,
    "立即热更新"
  );
  if (!ok) return;
  state.restarting = true;
  if (state.pollTimer) {
    clearTimeout(state.pollTimer);
    state.pollTimer = null;
  }
  const oldBootId = state.bootId;
  $("status-text").textContent = `正在下载校验 v${ver} 热更新并原地重启…`;
  $("status-strip").classList.add("is-busy");
  try {
    const res = await apiPost("/api/update/apply", {});
    if (res.update) state.updateInfo = res.update;
    renderDirty({ only: ["header"] });
    if (res.restarting) {
      toast(`v${ver} 校验通过，正在原地重启加载…`);
      waitForReconnectReload(oldBootId, 18000);
    } else {
      state.restarting = false;
      pollLoop();
    }
  } catch (err) {
    state.restarting = false;
    $("status-strip").classList.remove("is-busy");
    toast(err.message || "热更新失败", true);
    pollLoop();
  }
}

function openPreviewModal() {
  if (!state.hasPreview) return;
  $("preview-img").src = `/api/preview?v=${state.previewSeq || Date.now()}`;
  $("preview-modal").classList.remove("hidden");
}

function handleFileUpload(file) {
  if (!file) return;
  const reader = new FileReader();
  reader.onload = async () => {
    try {
      const res = await apiPost("/api/inspect_upload", {
        data_url: reader.result,
        config: state.config,
      });
      if (res.state) applyServerState(res.state, { preserveConfig: true });
      toast("正在分析上传的本地截图…");
    } catch (err) {
      toast(err.message, true);
    }
  };
  reader.readAsDataURL(file);
}

async function copyAllLogs() {
  const txt = state.logs.map((l) => `${l.t} ${l.text}`).join("\n");
  try {
    await navigator.clipboard.writeText(txt);
    toast("运行记录已复制到剪贴板。");
  } catch {
    toast("复制失败，请手动选中复制。", true);
  }
}

async function copyDiagSummary() {
  try {
    const res = await apiPost("/api/diag/summary", {});
    const txt = String(res.summary || "");
    if (!txt) throw new Error("未生成排障摘要。");
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(txt);
      toast("已复制脱敏排障摘要，可直接贴到评论区定位问题。");
    } else {
      toast("已生成排障摘要，请改用「导出排障包」保存。");
    }
    return txt;
  } catch (err) {
    toast(err.message || "生成排障摘要失败", true);
    return "";
  }
}

async function exportDiagBundle() {
  try {
    const headers = { "Content-Type": "application/json" };
    if (TOKEN) headers["X-Session-Token"] = TOKEN;
    const res = await fetch("/api/diag/bundle", {
      method: "POST",
      headers,
      body: "{}",
    });
    if (!res.ok) {
      let msg = "导出排障包失败";
      try {
        const j = await res.json();
        if (j && j.error) msg = j.error;
      } catch {}
      throw new Error(msg);
    }
    const blob = await res.blob();
    const fname = (res.headers && res.headers.get && res.headers.get("X-Diag-Filename")) || "garrison_diag.zip";
    if (typeof URL !== "undefined" && URL.createObjectURL) {
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = fname;
      if (document.body && document.body.appendChild) document.body.appendChild(a);
      if (a.click) a.click();
      if (a.remove) a.remove();
      setTimeout(() => URL.revokeObjectURL && URL.revokeObjectURL(url), 1000);
    }
    toast(`已导出脱敏排障包（${fname}），不含任何账号与隐私路径。`);
    return fname;
  } catch (err) {
    toast(err.message || "导出排障包失败", true);
    return "";
  }
}

function closeShareModal() {
  const modal = $("share-modal");
  if (modal) modal.classList.add("hidden");
}

async function openShareExportModal() {
  try {
    const res = await apiPost("/api/config/export_share", {});
    const txt = String(res.text || JSON.stringify(res.share || {}, null, 2));
    $("share-modal-title").textContent = "导出策略配置";
    $("share-modal-sub").textContent = "仅含策略、目标、盟约上限与装备清单；不包含本机锁格、校位与热键";
    const ta = $("share-textarea");
    ta.value = txt;
    ta.readOnly = true;
    $("share-foot-hint").textContent = `共 ${txt.length} 字符`;
    $("share-copy-btn").classList.remove("hidden");
    $("share-apply-btn").classList.add("hidden");
    $("share-modal").classList.remove("hidden");
  } catch (err) {
    toast(err.message || "导出策略配置失败", true);
  }
}

function openShareImportModal() {
  if (state.busy) {
    toast(`请先按 ${state.hotkeys.stop_hotkey} 停止当前任务后再导入配置。`, true);
    return;
  }
  $("share-modal-title").textContent = "导入策略配置";
  $("share-modal-sub").textContent = "粘贴他人分享的 JSON 后点导入；你的本机备战锁格、校位与快捷键会被完整保留";
  const ta = $("share-textarea");
  ta.value = "";
  ta.readOnly = false;
  $("share-foot-hint").textContent = "仅支持 garrison-share-v1 格式";
  $("share-copy-btn").classList.add("hidden");
  $("share-apply-btn").classList.remove("hidden");
  $("share-modal").classList.remove("hidden");
  if (ta.focus) ta.focus();
}

async function submitShareImport() {
  if (state.busy) {
    toast(`请先按 ${state.hotkeys.stop_hotkey} 停止后再导入。`, true);
    return;
  }
  const txt = String($("share-textarea").value || "").trim();
  if (!txt) {
    toast("请先粘贴策略配置 JSON。", true);
    return;
  }
  if (state.saveTimer) {
    clearTimeout(state.saveTimer);
    state.saveTimer = null;
  }
  try {
    const res = await apiPost("/api/config/import_share", { text: txt });
    if (res.state) applyServerState(res.state);
    closeShareModal();
    const rep = res.report || {};
    toast(`已导入策略配置（启用目标 ${rep.targets_enabled ?? 0} 位，保留装备 ${rep.keep_total ?? 0} 件；本机锁格/校位/热键未改动）。`);
  } catch (err) {
    toast(err.message || "导入策略配置失败", true);
  }
}

function initTheme() {
  const saved = localStorage.getItem("garrison_theme");
  const theme = saved === "dark" ? "dark" : "light";
  document.documentElement.dataset.theme = theme;
  $("theme-toggle").textContent = theme === "dark" ? "亮色" : "暗夜";
}

function syncSpeedButtons() {
  if (!state.config) return;
  const spd = state.config.speed_mode || "fast";
  document.querySelectorAll(".speed-segment .seg-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.speed === spd);
    btn.disabled = state.busy;
  });
}

function bindEvents() {
  document.querySelectorAll(".nav-tab").forEach((tab) => {
    tab.addEventListener("click", () => switchTab(tab.dataset.tab));
  });

  $("goto-gear-btn").addEventListener("click", () => switchTab("gear"));
  const gotoBenchHolder = $("goto-bench-holder-btn");
  if (gotoBenchHolder) {
    gotoBenchHolder.addEventListener("click", () => {
      switchTab("cockpit");
      toast("请点整备席任意保护格卡片，再点「设为装备仓」。");
    });
  }

  $("theme-toggle").addEventListener("click", () => {
    const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
    document.documentElement.dataset.theme = next;
    localStorage.setItem("garrison_theme", next);
    $("theme-toggle").textContent = next === "dark" ? "亮色" : "暗夜";
  });

  $("compact-toggle").addEventListener("click", toggleCompactMode);
  $("compact-expand-btn").addEventListener("click", () => setCompactMode(false));
  $("compact-start-btn").addEventListener("click", () => sendCommand("start"));
  $("compact-stop-btn").addEventListener("click", () => sendCommand("stop"));
  $("compact-preview-btn").addEventListener("click", () => sendCommand("preview"));
  $("compact-audit-btn").addEventListener("click", () => sendCommand("audit"));
  $("compact-cal-btn").addEventListener("click", () => {
    setCompactMode(false);
    openCalibrateModal();
  });

  $("rail-copy-log-btn").addEventListener("click", copyAllLogs);
  $("rail-all-log-btn").addEventListener("click", () => switchTab("tools"));

  $("restart-btn").addEventListener("click", restartApp);
  const updApplyBtn = $("update-apply-btn");
  if (updApplyBtn) updApplyBtn.addEventListener("click", applyHotUpdate);
  const updDismissBtn = $("update-dismiss-btn");
  if (updDismissBtn) {
    updDismissBtn.addEventListener("click", () => {
      if (state.updateInfo && state.updateInfo.latest_version) {
        state.updateDismissedVersion = state.updateInfo.latest_version;
        renderDirty({ only: ["header"] });
      }
    });
  }
  const shopPreviewBtn = $("shop-view-preview-btn");
  if (shopPreviewBtn) shopPreviewBtn.addEventListener("click", openPreviewModal);
  const toolCheckUpd = $("tool-check-update");
  if (toolCheckUpd) toolCheckUpd.addEventListener("click", checkForUpdateManual);
  document.querySelectorAll(".refresh-segment .seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const rMode = btn.dataset.refresh;
      if (rMode !== "click" && rMode !== "key") return;
      state.config.refresh_mode = rMode;
      renderDirty({ only: ["header", "tools"] });
      scheduleSave(true);
      toast(rMode === "click" ? "已切换为「直接点击刷新按钮」（不受中文输入法影响）" : "已切换为「键盘 D 键刷新」");
    });
  });
  const capArcane = $("strat-cap-arcane999");
  if (capArcane) capArcane.addEventListener("click", applyArcane999Preset);
  const cap420 = $("strat-cap-all420");
  if (cap420) cap420.addEventListener("click", () => setAllModalBondCaps(420));
  const cap999 = $("strat-cap-all999");
  if (cap999) cap999.addEventListener("click", () => setAllModalBondCaps(999));
  $("save-btn").addEventListener("click", async () => {
    const ok = await scheduleSave(true);
    if (ok) toast("配置已保存到本机。");
  });

  $("start-btn").addEventListener("click", () => sendCommand("start"));
  $("stop-btn").addEventListener("click", () => sendCommand("stop"));
  $("audit-btn").addEventListener("click", () => sendCommand("audit"));
  $("preview-btn").addEventListener("click", () => sendCommand("preview"));
  const calBtn = $("calibrate-btn");
  if (calBtn) calBtn.addEventListener("click", () => openCalibrateModal("bench"));
  const shopCalBtn = $("shop-calib-btn");
  if (shopCalBtn) shopCalBtn.addEventListener("click", () => openCalibrateModal("shop"));
  $("clear-all-btn").addEventListener("click", clearAllState);

  $("upload-input").addEventListener("change", (ev) => {
    handleFileUpload(ev.target.files[0]);
    ev.target.value = "";
  });
  $("tool-upload-input").addEventListener("change", (ev) => {
    handleFileUpload(ev.target.files[0]);
    ev.target.value = "";
  });

  // 整备席智能上下文格位操作条
  $("ins-close").addEventListener("click", () => {
    state.selectedSlot = null;
    renderDirty({ only: ["board"] });
  });
  $("ins-register").addEventListener("click", () => {
    const slot = state.selectedSlot;
    const name = $("inspector-name").value;
    if (!slot || !name) return;
    const c = state.config;
    const k = String(slot);
    if (Object.values(c.initial).filter((v) => v === name).length >= 2 && c.initial[k] !== name) {
      toast("同一干员最多登记 2 只普通干员。", true);
      return;
    }
    c.initial[k] = name;
    if (state.scannedBench) delete state.scannedBench[slot];
    if (!c.slots.includes(slot)) c.slots = [...c.slots, slot].sort((a, b) => a - b);
    if (c.gear_holders && Object.prototype.hasOwnProperty.call(c.gear_holders, k)) {
      delete c.gear_holders[k];
      if (c.gear_holder_items) delete c.gear_holder_items[k];
      trimKeepToCap(c);
    }
    renderDirty();
    scheduleSave(true);
    toast(`已登记 ${slot} 号格为普通「${name}」。`);
  });
  $("ins-holder-toggle").addEventListener("click", () => {
    const slot = state.selectedSlot;
    if (!slot) return;
    const c = state.config;
    const k = String(slot);
    c.gear_holders = c.gear_holders || {};
    c.gear_holder_items = c.gear_holder_items || {};
    if (state.scannedBench) delete state.scannedBench[slot];
    if (Object.prototype.hasOwnProperty.call(c.gear_holders, k)) {
      delete c.gear_holders[k];
      delete c.gear_holder_items[k];
      const trimmed = trimKeepToCap(c);
      renderDirty();
      scheduleSave(true);
      toast(trimmed > 0
        ? `已取消 ${slot} 号格装备仓，上限变为 ${liveGearCap(c)} 件，清单已自动缩减 ${trimmed} 件适配上限。`
        : `已取消 ${slot} 号格装备仓（当前容量上限 ${liveGearCap(c)} 件）。`);
      return;
    }
    delete c.initial[k];
    c.slots = c.slots.filter((x) => x !== slot);
    c.gear_holders[k] = 0;
    delete c.gear_holder_items[k];
    renderDirty();
    scheduleSave(true);
    toast(`已将 ${slot} 号格设为装备仓（0/2），容量上限升至 ${liveGearCap(c)} 件。`);
  });
  $("ins-holder-count").addEventListener("click", () => {
    const slot = state.selectedSlot;
    if (!slot) return;
    const c = state.config;
    const k = String(slot);
    if (!c.gear_holders || !Object.prototype.hasOwnProperty.call(c.gear_holders, k)) return;
    if (state.scannedBench) delete state.scannedBench[slot];
    const next = (Number(c.gear_holders[k] || 0) + 1) % 3;
    c.gear_holders[k] = next;
    if (c.gear_holder_items && Array.isArray(c.gear_holder_items[k])) {
      c.gear_holder_items[k] = c.gear_holder_items[k].slice(0, next);
      if (!c.gear_holder_items[k].length) delete c.gear_holder_items[k];
    }
    renderDirty();
    scheduleSave(true);
    toast(`${slot} 号格装备仓已存件数设为 ${next}/2。`);
  });
  $("ins-lock").addEventListener("click", () => {
    const slot = state.selectedSlot;
    if (!slot) return;
    const c = state.config;
    const k = String(slot);
    const name = c.initial[k] || $("inspector-name").value;
    if (!name) return;
    delete c.initial[k];
    if (state.scannedBench) delete state.scannedBench[slot];
    c.locks[k] = name;
    c.slots = c.slots.filter((x) => x !== slot);
    renderDirty();
    scheduleSave(true);
    toast(`已将 ${slot} 号格设为「${name}」精锐锁格。`);
  });
  $("ins-unlock").addEventListener("click", () => {
    const slot = state.selectedSlot;
    if (!slot) return;
    const k = String(slot);
    const name = state.config.locks[k];
    if (!name) return;
    clearSlotsWithConfirm([k], [], `解除 ${slot} 号格（${name}）精锐锁格`);
  });
  $("ins-unregister").addEventListener("click", () => {
    const slot = state.selectedSlot;
    if (!slot) return;
    const k = String(slot);
    const name = state.config.initial[k];
    if (!name) return;
    clearSlotsWithConfirm([], [k], `取消 ${slot} 号格（${name}）持有登记`);
  });

  // 装备快捷开关与刷卡速度
  $("toggle-coin-gear").addEventListener("change", (ev) => {
    state.config.use_coin_gear = ev.target.checked;
    scheduleSave();
  });
  const mimicToggle = $("toggle-mimic-gear");
  if (mimicToggle) {
    mimicToggle.addEventListener("change", (ev) => {
      state.config.use_mimic_gear = ev.target.checked;
      scheduleSave(true);
    });
  }
  document.querySelectorAll(".speed-segment .seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const mode = btn.dataset.speed;
      if (mode !== "fast" && mode !== "steady") return;
      state.config.speed_mode = mode;
      let extra = "";
      if (mode === "fast" && !state.config.turbo) {
        state.config.turbo = true;
        extra = "（并已开启极速局部截屏）";
      }
      renderDirty();
      scheduleSave(true);
      toast(mode === "fast" ? `已切换至 ⚡ 极速档${extra}` : "已切换至稳健档");
    });
  });
  $("toggle-clear-gear").addEventListener("change", async (ev) => {
    if (ev.target.checked) {
      const extra = Object.keys(state.config.keep).length
        ? "清单外的装备和超出保留件数的装备都会自动按 X 销毁。"
        : "当前保留清单为空，除盟约之币外的所有附赠装备都会自动按 X 销毁。";
      const ok = await askConfirm("开启自动销毁多余装备", extra + "\n确定开启吗？", "确认开启", true);
      if (!ok) {
        ev.target.checked = false;
        return;
      }
    }
    state.config.clear_gear = ev.target.checked;
    scheduleSave(true);
  });

  // 卫戍运营模式与高低线
  document.querySelectorAll(".mode-segment .seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.config.earn_mode = btn.dataset.mode;
      if (Object.keys(state.scannedBench).length) syncFromAudit();
      renderDirty();
      scheduleSave();
    });
  });
  $("select-refill").addEventListener("change", (ev) => {
    state.config.refill = ev.target.value;
    renderDirty();
    scheduleSave();
  });
  const syncThresholds = () => {
    const low = Math.max(0, parseInt($("input-low").value, 10) || 0);
    let high = Math.max(1, parseInt($("input-high").value, 10) || 1);
    if (high <= low) high = low + 1;
    state.config.low = low;
    state.config.high = high;
    scheduleSave();
  };
  $("input-low").addEventListener("change", syncThresholds);
  $("input-high").addEventListener("change", syncThresholds);

  // 选择器、测算、联机信标
  $("pick-main-btn").addEventListener("click", () => openPicker("targets"));
  $("pick-earn-btn").addEventListener("click", () => openPicker("earn_targets"));
  $("pick-beacon-btn").addEventListener("click", () => openPicker("beacon_targets"));
  $("cockpit-calc-btn").addEventListener("click", openEstimateModal);
  $("est-close").addEventListener("click", closeEstimateModal);
  $("est-done").addEventListener("click", closeEstimateModal);
  $("est-run-btn").addEventListener("click", runModalEstimate);
  $("estimate-modal").addEventListener("click", (ev) => {
    if (ev.target === $("estimate-modal")) closeEstimateModal();
  });
  $("strat-calc-btn").addEventListener("click", runStrategyEstimate);

  $("toggle-beacon-enabled").addEventListener("change", (ev) => {
    state.config.beacon_enabled = ev.target.checked;
    renderDirty({ only: ["beacon"] });
    scheduleSave(true);
  });
  $("toggle-beacon-hold").addEventListener("change", (ev) => {
    state.config.beacon_hold_without = ev.target.checked;
    scheduleSave(true);
  });
  $("beacon-min-money").addEventListener("change", (ev) => {
    state.config.beacon_min_money = Math.max(0, parseInt(ev.target.value, 10) || 0);
    renderDirty({ only: ["beacon"] });
    scheduleSave();
  });
  $("beacon-max-stock").addEventListener("change", (ev) => {
    state.config.beacon_max_stock = Math.max(1, Math.min(3, parseInt(ev.target.value, 10) || 2));
    renderDirty({ only: ["beacon"] });
    scheduleSave();
  });
  $("beacon-reset-sent-btn").addEventListener("click", () => {
    (state.config.beacon_targets || []).forEach((r) => (r.sent = 0));
    renderDirty({ only: ["beacon"] });
    scheduleSave(true);
    toast("已清零所有联机信标已发计数。");
  });

  $("picker-close").addEventListener("click", closePicker);
  $("picker-done").addEventListener("click", closePicker);
  $("picker-modal").addEventListener("click", (ev) => {
    if (ev.target === $("picker-modal")) closePicker();
  });
  $("picker-search").addEventListener("input", renderPickerGrid);
  document.querySelectorAll(".action-segment .seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.pickerAction = btn.dataset.action;
      document.querySelectorAll(".action-segment .seg-btn").forEach((b) =>
        b.classList.toggle("active", b === btn)
      );
    });
  });
  $("picker-prefetch").addEventListener("click", async () => {
    await sendCommand("prefetch_avatars", { names: state.config.hot_operators || state.defaultHotOperators });
    toast("已在后台预载常用干员头像到本地缓存。");
    setTimeout(() => renderPickerGrid(), 1200);
  });
  document.querySelectorAll(".sort-segment .seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.pickerSort = btn.dataset.sort;
      state.pickerFilter = "all";
      renderPickerGrid();
    });
  });
  $("picker-edit-hot").addEventListener("click", () => {
    state.pickerEditHot = !state.pickerEditHot;
    renderPickerGrid();
  });
  $("picker-reset-hot").addEventListener("click", async () => {
    const ok = await askConfirm("恢复默认常用干员", "把「卫戍常用快选」恢复为默认的 16 位干员吗？", "恢复默认");
    if (!ok) return;
    state.config.hot_operators = [...state.defaultHotOperators];
    renderPickerGrid();
    scheduleSave(true);
    toast("已恢复默认常用干员列表。");
  });

  // 装备页与图鉴弹窗
  $("pick-gear-btn").addEventListener("click", openGearPicker);
  $("gear-trim-cap-btn").addEventListener("click", () => {
    const trimmed = trimKeepToCap(state.config);
    if (trimmed > 0) {
      renderDirty();
      scheduleSave(true);
      toast(`已自动缩减 ${trimmed} 件，清单已适配至当前上限 ${liveGearCap(state.config)} 件。`);
    }
  });
  $("gear-picker-close").addEventListener("click", closeGearPicker);
  $("gear-picker-done").addEventListener("click", closeGearPicker);
  $("gear-picker-modal").addEventListener("click", (ev) => {
    if (ev.target === $("gear-picker-modal")) closeGearPicker();
  });
  $("gear-picker-search").addEventListener("input", renderGearPicker);
  $("gear-picker-auto-buy").addEventListener("change", (ev) => {
    state.gearPickerAutoBuy = ev.target.checked;
  });
  $("gear-picker-prefetch").addEventListener("click", async () => {
    await sendCommand("prefetch_gear_icons", { names: state.items });
    toast("已在后台预载装备图标到本地缓存。");
    setTimeout(() => renderGearPicker(), 1200);
  });
  $("toggle-buy-gear").addEventListener("change", (ev) => {
    state.config.buy_gear_enabled = ev.target.checked;
    renderDirty();
    scheduleSave(true);
  });
  $("buy-gear-min-money").addEventListener("change", (ev) => {
    state.config.buy_gear_min_money = Math.max(0, parseInt(ev.target.value, 10) || 0);
    renderDirty({ only: ["gear"] });
    scheduleSave(true);
  });
  $("keep-scanned-btn").addEventListener("click", () => {
    const found = {};
    state.equipment.forEach((rawN) => {
      const { base: n } = stripEliteName(rawN);
      if (state.items.includes(n)) found[n] = (found[n] || 0) + 1;
    });
    const names = Object.keys(found);
    if (!names.length) {
      toast("当前没有已识别的具体装备，请先点「一键盘点」。", true);
      return;
    }
    let added = 0;
    const capNow = liveGearCap(state.config);
    names.forEach((n) => {
      const cur = state.config.keep[n] || 0;
      const room = Math.max(0, capNow - totalKeepCount(state.config));
      const take = Math.min(Math.max(0, found[n] - cur), room);
      if (take > 0) {
        state.config.keep[n] = cur + take;
        added += take;
      }
    });
    renderDirty();
    if (added) {
      scheduleSave(true);
      toast(`已一键加入 ${added} 件当前装备到保留清单。`);
    } else {
      toast(`当前装备已在保留清单中或已满当前容量上限 ${capNow} 件。`);
    }
  });

  // 测试与日志页
  bindHotkeys();
  const populateKeySelect = (el, curVal) => {
    if (!el) return;
    if (!el.options.length) {
      for (let code = 65; code <= 90; code++) {
        const ch = String.fromCharCode(code);
        const opt = document.createElement("option");
        opt.value = ch;
        opt.textContent = `${ch} 键`;
        el.appendChild(opt);
      }
    }
    el.value = String(curVal || "D").toUpperCase();
  };
  const selRefreshKey = $("select-refresh-key");
  const selSellKey = $("select-sell-key");
  populateKeySelect(selRefreshKey, (state.config && state.config.refresh_key) || "D");
  populateKeySelect(selSellKey, (state.config && state.config.sell_key) || "X");
  if (selRefreshKey) {
    selRefreshKey.addEventListener("change", (ev) => {
      const val = String(ev.target.value || "D").toUpperCase();
      if (val === (state.config.sell_key || "X").toUpperCase()) {
        toast("刷新快捷键不能和售出快捷键相同。", true);
        ev.target.value = (state.config.refresh_key || "D").toUpperCase();
        return;
      }
      state.config.refresh_key = val;
      renderDirty({ only: ["tools"] });
      scheduleSave(true);
      toast(`已将刷新快捷键设为 ${val} 键`);
    });
  }
  if (selSellKey) {
    selSellKey.addEventListener("change", (ev) => {
      const val = String(ev.target.value || "X").toUpperCase();
      if (val === (state.config.refresh_key || "D").toUpperCase()) {
        toast("售出快捷键不能和刷新快捷键相同。", true);
        ev.target.value = (state.config.sell_key || "X").toUpperCase();
        return;
      }
      state.config.sell_key = val;
      renderDirty({ only: ["tools"] });
      scheduleSave(true);
      toast(`已将售出快捷键设为 ${val} 键`);
    });
  }
  $("toggle-turbo").addEventListener("change", (ev) => {
    state.config.turbo = ev.target.checked;
    scheduleSave();
  });
  $("toggle-balance").addEventListener("change", (ev) => {
    state.config.balance = ev.target.checked;
    renderDirty();
    scheduleSave();
  });
  const skipFreeToggle = $("toggle-skip-free");
  if (skipFreeToggle) {
    skipFreeToggle.addEventListener("change", async (ev) => {
      if (ev.target.checked) {
        const ok = await askConfirm(
          "开启「跳过 FREE 检测直接刷新」",
          "开启后不再校验绿色 FREE 标记，只要刷新按钮未变灰就会继续刷新。\n\n⚠️ 仅建议已满 328 奇迹（100% 免费刷新）但因皮肤/缩放实在扫不到 FREE 时开启；未满 328 奇迹请勿开启，否则会花金币刷新！",
          "确认开启（已满328奇迹）",
          true
        );
        if (!ok) {
          ev.target.checked = false;
          return;
        }
      }
      state.config.skip_free_check = ev.target.checked;
      renderDirty({ only: ["header", "shop", "tools"] });
      scheduleSave(true);
    });
  }
  $("input-limit").addEventListener("change", (ev) => {
    state.config.limit = Math.max(0, parseInt(ev.target.value, 10) || 0);
    scheduleSave();
  });
  $("tool-preview").addEventListener("click", () => sendCommand("preview"));
  $("tool-choice").addEventListener("click", () => sendCommand("choice"));
  $("tool-benchmark").addEventListener("click", () => sendCommand("benchmark"));
  $("tool-simulate").addEventListener("click", () => sendCommand("simulate"));
  $("tool-refresh").addEventListener("click", () => sendCommand("refresh"));
  $("tool-view-preview").addEventListener("click", openPreviewModal);
  $("preview-close").addEventListener("click", () => $("preview-modal").classList.add("hidden"));
  $("preview-modal").addEventListener("click", (ev) => {
    if (ev.target === $("preview-modal")) $("preview-modal").classList.add("hidden");
  });
  $("copy-log-btn").addEventListener("click", copyAllLogs);
  const copyDiagBtn = $("copy-diag-btn");
  if (copyDiagBtn) copyDiagBtn.addEventListener("click", copyDiagSummary);
  const exportDiagBtn = $("export-diag-btn");
  if (exportDiagBtn) exportDiagBtn.addEventListener("click", exportDiagBundle);
  const exportShareBtn = $("export-share-btn");
  if (exportShareBtn) exportShareBtn.addEventListener("click", openShareExportModal);
  const importShareBtn = $("import-share-btn");
  if (importShareBtn) importShareBtn.addEventListener("click", openShareImportModal);
  const shareClose = $("share-close");
  if (shareClose) shareClose.addEventListener("click", closeShareModal);
  const shareCancel = $("share-cancel-btn");
  if (shareCancel) shareCancel.addEventListener("click", closeShareModal);
  const shareModal = $("share-modal");
  if (shareModal) {
    shareModal.addEventListener("click", (ev) => {
      if (ev.target === shareModal) closeShareModal();
    });
  }
  const shareCopyBtn = $("share-copy-btn");
  if (shareCopyBtn) {
    shareCopyBtn.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText($("share-textarea").value || "");
        toast("策略配置已复制到剪贴板，发给朋友即可一键导入。");
      } catch {
        toast("复制失败，请手动全选复制。", true);
      }
    });
  }
  const shareApplyBtn = $("share-apply-btn");
  if (shareApplyBtn) shareApplyBtn.addEventListener("click", submitShareImport);

  // 一键策略退出与弹窗
  $("clear-strategy-btn").addEventListener("click", () => {
    const c = state.config;
    c.strategy = "";
    c.stop_money = 0;
    c.stop_elites = 0;
    c.stop_bond_999 = false;
    c.bond_caps = {};
    c.auto_upgrade_6 = false;
    c.vision_warmup = 0;
    renderAll();
    scheduleSave(true);
    toast("已退出一键策略模式，恢复自由手动配置。");
  });
  $("strat-close").addEventListener("click", closeStrategyModal);
  $("strat-cancel-btn").addEventListener("click", closeStrategyModal);
  $("strategy-modal").addEventListener("click", (ev) => {
    if (ev.target === $("strategy-modal")) closeStrategyModal();
  });
  $("strat-recheck-btn").addEventListener("click", () => {
    if (state.activeStrategyModal) triggerPreflight(state.activeStrategyModal);
  });
  $("strat-load-btn").addEventListener("click", () => applyActiveStrategy(false));
  $("strat-launch-btn").addEventListener("click", () => applyActiveStrategy(true));

  // 2 秒可视化校位弹窗（支持商店绿框 + 刷新键 + 备战/装备）
  $("calib-close").addEventListener("click", closeCalibrateModal);
  $("calib-cancel-btn").addEventListener("click", closeCalibrateModal);
  $("calibrate-modal").addEventListener("click", (ev) => {
    if (ev.target === $("calibrate-modal")) closeCalibrateModal();
  });
  const mShopBtn = $("calib-mode-shop");
  if (mShopBtn) mShopBtn.addEventListener("click", () => setCalibrateMode("shop"));
  const mBenchBtn = $("calib-mode-bench");
  if (mBenchBtn) mBenchBtn.addEventListener("click", () => setCalibrateMode("bench"));
  [["calib-step-shop1", "shop1"], ["calib-step-shop6", "shop6"], ["calib-step-refresh", "refresh"],
   ["calib-step-bench", "bench"], ["calib-step-gear", "gear"], ["calib-step-bench-slot", "bench_slot"]].forEach(([id, key]) => {
    const el = $(id);
    if (el) el.addEventListener("click", () => { state.calibStep = key; renderCalibrateOverlay(); });
  });
  const bSlotSel = $("calib-bench-slot-select");
  if (bSlotSel) {
    bSlotSel.addEventListener("change", (ev) => {
      state.calibDraft.benchSlotFocus = Math.max(0, Math.min(9, parseInt(ev.target.value, 10) || 0));
      state.calibStep = "bench_slot";
      renderCalibrateOverlay();
    });
  }
  const bSlotResetBtn = $("calib-bslot-reset-btn");
  if (bSlotResetBtn) {
    bSlotResetBtn.addEventListener("click", () => {
      state.calibDraft.bench_slot_dx = [0, 0, 0, 0, 0, 0, 0, 0, 0, 0];
      state.calibDraft.benchSlotModified = true;
      renderCalibrateOverlay();
      toast("已将 10 个备战单格微调归零。");
    });
  }
  $("calib-regrab-btn").addEventListener("click", () => grabCalibrateFrame(false));
  $("calib-auto-fill").addEventListener("click", () => {
    const d = state.calibDraft;
    if (state.calibMode === "shop") {
      if (d.defaultShop) d.shop = { ...d.defaultShop };
      d.shopModified = false;
      d.shop1Done = false;
      d.shop6Done = false;
      d.refreshDone = false;
      state.calibStep = "shop1";
    } else {
      d.bench_dx = d.autoBench;
      d.gear_dx = d.autoGear;
      d.benchDone = false;
      d.gearDone = false;
      state.calibStep = "bench";
    }
    renderCalibrateOverlay();
    toast("已还原为当前截图的自动检测位置。");
  });
  $("calib-canvas-wrap").addEventListener("click", (ev) => {
    const wrap = $("calib-canvas-wrap");
    const rect = wrap.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    const d = state.calibDraft;
    const w = Number(d.width) || 1680;
    const h = Number(d.height) || 1004;
    const clickX = ((ev.clientX - rect.left) / rect.width) * w;
    const clickY = ((ev.clientY - rect.top) / rect.height) * h;

    if (state.calibMode === "shop") {
      const defBny = d.skin === "dark" ? 958.0 : 948.0;
      d.shop = d.shop ? { ...d.shop } : { ...(d.defaultShop || { w, h, x1: 415, y1: defBny, x6: 1365, y6: defBny, rx: 1580, ry: 675, base_name_y: defBny }) };
      if (!d.shop.base_name_y) d.shop.base_name_y = defBny;
      if (state.calibStep === "shop1") {
        const dx = clickX - d.shop.x1;
        const dy = clickY - d.shop.y1;
        d.shop.x1 = Math.round(clickX * 10) / 10;
        d.shop.y1 = Math.round(clickY * 10) / 10;
        if (!d.shop6Done) {
          d.shop.x6 = Math.round((d.shop.x6 + dx) * 10) / 10;
          d.shop.y6 = Math.round((d.shop.y6 + dy) * 10) / 10;
        }
        if (!d.refreshDone) {
          d.shop.rx = null;
          d.shop.ry = null;
        }
        d.shopModified = true;
        d.shop1Done = true;
        state.calibStep = "shop6";
      } else if (state.calibStep === "shop6") {
        if (clickX <= d.shop.x1 + 100) {
          toast("第 6 张卡名必须在第 1 张卡名右侧，请重选。", true);
          return;
        }
        d.shop.x6 = Math.round(clickX * 10) / 10;
        d.shop.y6 = Math.round(clickY * 10) / 10;
        if (!d.refreshDone) {
          d.shop.rx = null;
          d.shop.ry = null;
        }
        d.shopModified = true;
        d.shop6Done = true;
        state.calibStep = "refresh";
      } else if (state.calibStep === "refresh") {
        d.shop.rx = Math.round(clickX * 10) / 10;
        d.shop.ry = Math.round(clickY * 10) / 10;
        d.shopModified = true;
        d.refreshDone = true;
      }
      renderCalibrateOverlay();
      return;
    }

    const { ox, sx } = calibAffine(d);
    const x1680 = (clickX - ox) / sx;
    if (state.calibStep === "bench_slot") {
      const idx = Math.max(0, Math.min(9, Number(d.benchSlotFocus) || 0));
      const baseBenchXs = [310, 415, 522, 626, 735, 840, 945, 1050, 1155, 1260];
      if (!Array.isArray(d.bench_slot_dx) || d.bench_slot_dx.length !== 10) {
        d.bench_slot_dx = [0, 0, 0, 0, 0, 0, 0, 0, 0, 0];
      }
      const cand = Math.max(-60, Math.min(60, Math.round(x1680 - (baseBenchXs[idx] + d.bench_dx))));
      const nextXs = baseBenchXs.map((bx, i) => bx + (i === idx ? cand : (Number(d.bench_slot_dx[i]) || 0)));
      if ((idx > 0 && nextXs[idx] - nextXs[idx - 1] < 75) || (idx < 9 && nextXs[idx + 1] - nextXs[idx] < 75)) {
        toast("相邻备战格间距过小（须 ≥75px），已拦截防重叠。", true);
        return;
      }
      d.bench_slot_dx[idx] = cand;
      d.benchSlotModified = true;
    } else if (state.calibStep === "bench") {
      const oldBdx = d.bench_dx;
      const newBdx = Math.max(-140, Math.min(140, Math.round(x1680 - 310)));
      d.bench_dx = newBdx;
      if (!d.gearDone) {
        d.gear_dx = Math.max(-480, Math.min(220, d.gear_dx + (newBdx - oldBdx)));
      }
      d.benchDone = true;
      state.calibStep = "gear";
    } else {
      const newGdx = Math.max(-480, Math.min(220, Math.round(x1680 - 735)));
      d.gear_dx = newGdx;
      d.gearDone = true;
    }
    renderCalibrateOverlay();
  });
  document.querySelectorAll("[data-nudge]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const [kind, deltaStr] = (btn.dataset.nudge || "").split(":");
      const delta = parseInt(deltaStr, 10) || 0;
      const d = state.calibDraft;
      if (kind === "bench") {
        d.bench_dx = Math.max(-140, Math.min(140, d.bench_dx + delta));
        d.benchDone = true;
      } else if (kind === "gear") {
        d.gear_dx = Math.max(-480, Math.min(220, d.gear_dx + delta));
        d.gearDone = true;
      } else if (kind === "bslot") {
        const idx = Math.max(0, Math.min(9, Number(d.benchSlotFocus) || 0));
        const baseBenchXs = [310, 415, 522, 626, 735, 840, 945, 1050, 1155, 1260];
        if (!Array.isArray(d.bench_slot_dx) || d.bench_slot_dx.length !== 10) {
          d.bench_slot_dx = [0, 0, 0, 0, 0, 0, 0, 0, 0, 0];
        }
        const cand = Math.max(-60, Math.min(60, (Number(d.bench_slot_dx[idx]) || 0) + delta));
        const nextXs = baseBenchXs.map((bx, i) => bx + (i === idx ? cand : (Number(d.bench_slot_dx[i]) || 0)));
        if ((idx > 0 && nextXs[idx] - nextXs[idx - 1] < 75) || (idx < 9 && nextXs[idx + 1] - nextXs[idx] < 75)) {
          toast("相邻备战格间距过小（须 ≥75px），已拦截防重叠。", true);
          return;
        }
        d.bench_slot_dx[idx] = cand;
        d.benchSlotModified = true;
        state.calibStep = "bench_slot";
      } else if ((kind === "shopx" || kind === "shopy" || kind === "refx" || kind === "refy" || kind === "freex" || kind === "freey") && d.shop) {
        if (kind === "shopx") {
          d.shop.x1 += delta;
          d.shop.x6 += delta;
        } else if (kind === "shopy") {
          d.shop.y1 += delta;
          d.shop.y6 += delta;
        } else if (kind === "refx" || kind === "refy") {
          if (d.shop.rx == null || d.shop.ry == null) {
            const defS = d.defaultShop || {};
            d.shop.rx = defS.rx != null ? defS.rx : Math.round(1580 * (d.width || 1680) / 1680);
            d.shop.ry = defS.ry != null ? defS.ry : Math.round(675 * (d.height || 1004) / 1004);
          }
          if (kind === "refx") d.shop.rx += delta;
          else d.shop.ry += delta;
          d.refreshDone = true;
        } else if (kind === "freex") {
          d.shop.free_dx = Math.max(-140, Math.min(140, (Number(d.shop.free_dx) || 0) + delta));
        } else if (kind === "freey") {
          d.shop.free_dy = Math.max(-90, Math.min(90, (Number(d.shop.free_dy) || 0) + delta));
        }
        d.shopModified = true;
      }
      renderCalibrateOverlay();
    });
  });
  const calibTestBtn = $("calib-test-btn");
  if (calibTestBtn) calibTestBtn.addEventListener("click", () => runCalibrateTest());
  $("calib-apply-btn").addEventListener("click", async () => {
    const d = state.calibDraft;
    try {
      const payload = {
        apply_bench: state.calibMode === "bench" || d.benchDone || d.gearDone,
        bench_dx: d.bench_dx,
        gear_dx: d.gear_dx,
      };
      if (state.calibMode === "shop" || d.shopModified) {
        payload.shop_cal = d.shopModified && d.shop ? d.shop : null;
      }
      if (state.calibMode === "bench" || d.benchSlotModified) {
        payload.bench_slot_dx = Array.isArray(d.bench_slot_dx) ? d.bench_slot_dx : [0, 0, 0, 0, 0, 0, 0, 0, 0, 0];
      }
      const res = await apiPost("/api/calibrate/apply", payload);
      if (state.config && res.calibration) {
        state.config.shop_cal = res.calibration.shop_cal ? { ...res.calibration.shop_cal } : null;
      }
      if (state.config && payload.bench_slot_dx) {
        state.config.bench_slot_dx = [...payload.bench_slot_dx];
      }
      if (res.state) applyServerState(res.state, { preserveConfig: true });
      closeCalibrateModal();
      toast("校位已锁定并保存！点「自动识别」立刻验证绿框效果。");
    } catch (err) {
      toast(err.message || "锁定校位失败", true);
    }
  });
  $("calib-reset-btn").addEventListener("click", async () => {
    try {
      const res = await apiPost("/api/calibrate/apply", { reset: true });
      if (state.config) {
        state.config.shop_cal = null;
        state.config.bench_slot_dx = [0, 0, 0, 0, 0, 0, 0, 0, 0, 0];
      }
      if (res.state) applyServerState(res.state, { preserveConfig: true });
      closeCalibrateModal();
      toast("已解除手动锁位，恢复全自动跨地图对齐。");
    } catch (err) {
      toast(err.message || "恢复自动失败", true);
    }
  });

  // 确认弹窗 & ESC 快捷键
  $("confirm-ok").addEventListener("click", () => closeConfirm(true));
  $("confirm-cancel").addEventListener("click", () => closeConfirm(false));
  $("confirm-x").addEventListener("click", () => closeConfirm(false));
  $("confirm-modal").addEventListener("click", (ev) => {
    if (ev.target === $("confirm-modal")) closeConfirm(false);
  });

  document.addEventListener("keydown", (ev) => {
    // Windows 负责监听；网页不再重复发命令，也避免 F5 刷新页面或 F1 打开帮助。
    if (!state.offline && state.hotkeys && !ev.ctrlKey && !ev.altKey && !ev.metaKey && !ev.shiftKey
        && Object.values(state.hotkeys).includes(ev.key.toUpperCase())) {
      ev.preventDefault();
      return;
    }
    if (ev.key === "Escape") {
      if (!$("confirm-modal").classList.contains("hidden")) closeConfirm(false);
      else if (!$("calibrate-modal").classList.contains("hidden")) closeCalibrateModal();
      else if (!$("estimate-modal").classList.contains("hidden")) closeEstimateModal();
      else if (!$("strategy-modal").classList.contains("hidden")) closeStrategyModal();
      else if (!$("gear-picker-modal").classList.contains("hidden")) closeGearPicker();
      else if (!$("picker-modal").classList.contains("hidden")) closePicker();
      else if ($("share-modal") && !$("share-modal").classList.contains("hidden")) closeShareModal();
      else if (!$("preview-modal").classList.contains("hidden")) $("preview-modal").classList.add("hidden");
    }
  });
  // 关闭窗口时发关闭信标（热重启或 F5 刷新由服务端 2.5s 重连宽限自动取消，绝不误杀）
  window.addEventListener("pagehide", () => {
    if (!state.restarting && TOKEN && navigator.sendBeacon) {
      navigator.sendBeacon(`/api/quit?token=${encodeURIComponent(TOKEN)}`, "");
    }
  });
}

async function pollLoop() {
  try {
    const data = await apiGet("/api/state");
    const updChanged = JSON.stringify(data.update || null) !== JSON.stringify(state.updateInfo || null);
    if (data.version !== state.version || data.busy !== state.busy
        || data.cached_avatars !== state.cachedAvatars
        || data.cached_gear_icons !== state.cachedGearIcons
        || updChanged) {
      applyServerState(data, { preserveConfig: true });
    }
  } catch {
    // 服务退出时静默等待
  } finally {
    state.pollTimer = setTimeout(pollLoop, 450);
  }
}

async function boot() {
  setServerStateHandler(applyServerState);
  setSyncFromAuditCallback(syncFromAudit);
  setPickersCallbacks({ syncFromAudit });
  setBoardCallbacks({
    quickAddOperator,
    quickAddGear,
    clearSlotsWithConfirm,
    clearAllState,
    openCalibrateModal,
    openPreviewModal,
    switchTab,
    copyDiagSummary,
    enableSkipFree: async () => {
      const ok = await askConfirm(
        "开启「跳过 FREE 检测直接刷新」",
        "开启后不再校验绿色 FREE 标记，只要刷新按钮未变灰就会继续刷新。\n\n⚠️ 仅建议已满 328 奇迹（100% 免费刷新）但因皮肤/缩放实在扫不到 FREE 时开启；未满 328 奇迹请勿开启！",
        "确认开启（已满328奇迹）",
        true
      );
      if (!ok) return;
      state.config.skip_free_check = true;
      renderDirty();
      const saved = await scheduleSave(true);
      if (!saved) {
        state.config.skip_free_check = false;
        renderDirty();
        return;
      }
      toast(`已开启「跳过 FREE 检测直接刷新」，可按 ${state.hotkeys.start_hotkey} 继续运行。`);
    },
  });
  registerRenderers({
    header: () => {
      renderHeaderAndStatus();
      syncSpeedButtons();
    },
    feed: renderLiveFeed,
    strategy: renderStrategyStrip,
    shop: renderShop,
    board: renderBench,
    targets: renderTargetLists,
    beacon: renderBeaconPanel,
    gear: renderGearPage,
    tools: renderToolsAndLogs,
    strategyModal: renderStrategyModal,
  });

  initTheme();
  bindEvents();
  try {
    const data = await apiGet("/api/bootstrap");
    state.bootId = data.boot_id || "";
    state.operators = data.operators || [];
    state.operatorMeta = data.operator_meta || {};
    state.bonds = data.bonds || [];
    state.strategies = data.strategies || [];
    state.stackers = data.stackers || [];
    state.estimatePresets = data.estimate_presets || [];
    state.items = data.items || [];
    state.itemMeta = data.item_meta || {};
    state.hotGear = data.hot_gear || [];
    state.defaultHotOperators = data.default_hot_operators || [];
    applyServerState(data, { preserveConfig: false });
    pollLoop();
  } catch (err) {
    $("status-text").textContent = "无法连接本地服务，请重新启动小助手。";
    $("status-strip").classList.add("is-error");
    toast(err.message, true);
  }
}

boot();
