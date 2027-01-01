/* 顶栏状态、商店实况、游戏同款「上5装备+下10干员」拟真棋盘、智能上下文操作条与实时播报/暂停诊断 */
import {
  $, avatarUrl, enabledActionMap, gearIconUrl, gearMeta, liveGearCap, opMeta,
  renderDirty, ROMAN_TIER, scheduleSave, sendCommand, state, stripEliteName,
  toast, trimKeepToCap,
} from "./state.js";

let boardCallbacks = {
  quickAddOperator: () => {},
  quickAddGear: () => {},
  clearSlotsWithConfirm: () => {},
  clearAllState: () => {},
  openCalibrateModal: () => {},
  openPreviewModal: () => {},
  switchTab: () => {},
  enableSkipFree: () => {},
  copyDiagSummary: () => {},
};

export function setBoardCallbacks(cbs) {
  boardCallbacks = { ...boardCallbacks, ...cbs };
}

function tierAccentClass(name) {
  const m = opMeta(name);
  const t = m.tier || m.rarity || 0;
  return t >= 1 ? `tier-accent-${Math.min(6, t)}` : "";
}

/* 智能暂停诊断：根据真实停机原因给出 1～3 个一键修复动作 */
export function diagnosePause() {
  const errLogs = state.logs.filter((l) => l.kind === "error");
  const lastErr = errLogs.length ? errLogs[errLogs.length - 1] : null;
  const st = state.status || "";
  const isPausedErr = !state.busy && (
    state.statusError
    || st.startsWith("已暂停")
    || st.startsWith("请检查配置")
  );
  if (!isPausedErr) return null;

  const srvDiag = state.diagnosis && typeof state.diagnosis === "object" ? state.diagnosis : null;
  const reason = (srvDiag && srvDiag.reason)
    || (st.includes("：") ? st.split("：").slice(1).join("：").trim() : "")
    || (lastErr ? lastErr.text : "")
    || st;
  if (!reason || reason.includes("离线模式") || /按 (?:F\d+|HOME|END|INSERT|PAUSE|PAGEUP|PAGEDOWN) 停止/.test(reason) || reason.includes("倒计时已取消")) {
    return null;
  }

  let badge = "需要处理";
  if (srvDiag) {
    if (srvDiag.fatal) badge = "红线硬停";
    else if ((srvDiag.heal_streak || 0) >= (srvDiag.max_heal_streak || 3)) badge = "自愈满次停机";
  }
  const stage = srvDiag && srvDiag.stage ? srvDiag.stage : "";
  const healCount = srvDiag ? Number(srvDiag.heal_count || 0) : Number(state.healCount || 0);
  const attempts = (srvDiag && Array.isArray(srvDiag.attempts)) ? srvDiag.attempts.slice(-3) : [];
  const suggestion = (srvDiag && srvDiag.suggestion) ? srvDiag.suggestion : "";

  let title = "运行已暂停";
  let actions = [];
  const scale100 = Boolean(
    /UI\s*缩放疑似为\s*100%/.test(reason)
    || (!srvDiag && state.readout && state.readout.ui_scale_suspected_100)
  );
  if (scale100) {
    title = "检测到游戏 UI 缩放疑似为 100%";
    actions = [
      { label: "商店绿框校位", kind: "primary", onClick: () => boardCallbacks.openCalibrateModal("shop") },
      ...(state.hasPreview ? [{ label: "查看识别框", kind: "subtle", onClick: () => boardCallbacks.openPreviewModal() }] : []),
      { label: "复制排障摘要", kind: "subtle", onClick: () => boardCallbacks.copyDiagSummary() },
    ];
  } else if (/整备区|工作格|记录不符|未认清|空位|装备仓干员格|锁定/.test(reason)) {
    title = "备战区状态需要核对";
    actions = [
      { label: "一键盘点同步", kind: "primary", onClick: () => sendCommand("audit") },
      { label: "清空旧状态", kind: "subtle", onClick: () => boardCallbacks.clearAllState() },
      { label: "2秒校位", kind: "subtle", onClick: () => boardCallbacks.openCalibrateModal() },
    ];
  } else if (/精锐合成/.test(reason)) {
    title = "检测到意外精锐合成";
    actions = [
      { label: "一键盘点核对", kind: "primary", onClick: () => sendCommand("audit") },
      { label: "2秒校位", kind: "subtle", onClick: () => boardCallbacks.openCalibrateModal() },
    ];
  } else if (/确认购买|商店|FREE|换卡|余额|价格|变灰/.test(reason)) {
    title = "商店画面或条件待确认";
    const freeRelated = /FREE|未确认免费刷新/.test(reason) && !(state.config && state.config.skip_free_check);
    actions = [
      { label: "自动识别刷新状态", kind: "primary", onClick: () => sendCommand("preview") },
      { label: "商店绿框校位", kind: "subtle", onClick: () => boardCallbacks.openCalibrateModal("shop") },
      ...(freeRelated ? [{ label: "开启跳过FREE", kind: "subtle", onClick: () => boardCallbacks.enableSkipFree() }] : []),
      ...(state.hasPreview ? [{ label: "查看识别框", kind: "subtle", onClick: () => boardCallbacks.openPreviewModal() }] : []),
      { label: `${state.hotkeys.start_hotkey} 继续运行`, kind: "subtle", onClick: () => sendCommand("start") },
    ];
  } else {
    actions = [
      { label: "自动识别", kind: "subtle", onClick: () => sendCommand("preview") },
      { label: `${state.hotkeys.start_hotkey} 继续`, kind: "primary", onClick: () => sendCommand("start") },
    ];
  }
  return { badge, title, stage, healCount, reason, attempts, suggestion, actions };
}

export function renderHeaderAndStatus() {
  $("offline-tag").classList.toggle("hidden", !state.offline);
  $("upload-label").classList.toggle("hidden", !state.offline);
  const verEl = $("app-version-tag");
  if (verEl) verEl.textContent = `v${state.appVersion || "2.1.0"}`;

  // 顶栏热更新提示条
  const uBanner = $("update-banner");
  const uInfo = state.updateInfo;
  if (uBanner && uInfo) {
    const showBanner = Boolean(
      uInfo.has_update
      && uInfo.latest_version
      && uInfo.latest_version !== state.updateDismissedVersion
    );
    uBanner.classList.toggle("hidden", !showBanner);
    if (showBanner) {
      const sizeKb = uInfo.hotfix_size ? `约 ${Math.max(1, Math.round(uInfo.hotfix_size / 1024))} KB` : "";
      const notes = (uInfo.changelog || []).slice(0, 2).join("；");
      $("update-banner-badge").textContent = `发现新版 v${uInfo.latest_version}`;
      $("update-banner-text").textContent = (
        uInfo.state === "downloading" || uInfo.state === "ready"
          ? (uInfo.message || "正在更新…")
          : `${notes || "包含最新修复与功能优化"}${sizeKb && uInfo.can_hot_update && !uInfo.needs_full_installer ? `（热更包 ${sizeKb}，约 2 秒完成）` : ""}`
      );
      const applyBtn = $("update-apply-btn");
      const dlLink = $("update-download-link");
      const canHot = Boolean(uInfo.can_hot_update && !uInfo.needs_full_installer);
      applyBtn.classList.toggle("hidden", !canHot);
      applyBtn.disabled = state.busy || uInfo.state === "downloading" || uInfo.state === "ready";
      applyBtn.textContent = uInfo.state === "downloading" ? "下载校验中…" : (uInfo.state === "ready" ? "即将重启…" : "一键热更新");
      dlLink.classList.toggle("hidden", canHot);
      dlLink.href = uInfo.needs_full_installer ? (uInfo.installer_url || uInfo.releases_url || "#") : (uInfo.releases_url || "#");
      dlLink.textContent = uInfo.needs_full_installer ? "下载新版安装程序" : "前往 Releases 下载";
    }
  }

  const startBtn = $("start-btn");
  const { start_hotkey: start, stop_hotkey: stop } = state.hotkeys;
  startBtn.textContent = state.offline ? "实机已禁用" : `${start} ${state.busy ? "暂停" : "开始 / 暂停"}`;
  $("stop-btn").textContent = state.offline ? "停止测试" : `${stop} 停止`;
  $("footer-hotkeys").textContent = state.offline ? "离线模式已禁用热键" : `${start} 启动，切窗或 ${stop} 立即停止`;
  $("limit-stop-key").textContent = ` ${stop} `;
  startBtn.disabled = state.offline;
  startBtn.classList.toggle("is-running", state.busy);

  const disableReal = state.offline || state.busy;
  ["audit-btn", "preview-btn", "tool-preview", "tool-choice", "tool-benchmark", "tool-refresh",
    "compact-preview-btn", "compact-audit-btn"].forEach((id) => {
    const el = $(id);
    if (el) el.disabled = disableReal;
  });

  const calBtn = $("calibrate-btn");
  if (calBtn) {
    const cal = state.calibration || { manual: false, bench_dx: 0, gear_dx: 0, shop_cal: null };
    calBtn.disabled = state.busy || (state.offline && !state.hasPreview);
    if (cal.manual) {
      const mir = (cal.gear_dx - cal.bench_dx) < -80 ? "·镜像" : "";
      calBtn.textContent = `已锁位${mir}`;
      calBtn.className = "btn btn-accent btn-sm";
      calBtn.title = `当前已手动锁定本局坐标（备战 ${cal.bench_dx >= 0 ? "+" : ""}${cal.bench_dx}，装备 ${cal.gear_dx >= 0 ? "+" : ""}${cal.gear_dx}）；点击可重新校位或恢复全自动`;
    } else {
      calBtn.textContent = "校位";
      calBtn.className = "btn btn-subtle btn-sm";
      calBtn.title = `当前全自动校位（备战 ${cal.bench_dx >= 0 ? "+" : ""}${cal.bench_dx}，装备 ${cal.gear_dx >= 0 ? "+" : ""}${cal.gear_dx}）；遇奇葩新图或镜像图点此 2 秒手动锁位`;
    }
  }
  const shopCalBtn = $("shop-calib-btn");
  if (shopCalBtn) {
    const sc = (state.calibration && state.calibration.shop_cal) || (state.config && state.config.shop_cal);
    shopCalBtn.disabled = state.busy || (state.offline && !state.hasPreview);
    if (sc && sc.w && sc.h) {
      shopCalBtn.textContent = `已校商店 (${sc.w}×${sc.h})`;
      shopCalBtn.className = "btn btn-accent btn-sm";
    } else {
      shopCalBtn.textContent = "商店校位";
      shopCalBtn.className = "btn btn-subtle btn-sm";
    }
  }
  const cCalBtn = $("compact-cal-btn");
  if (cCalBtn) {
    cCalBtn.disabled = state.busy || (state.offline && !state.hasPreview);
  }

  ["save-btn", "clear-all-btn", "tool-simulate"].forEach((id) => {
    const el = $(id);
    if (el) el.disabled = state.busy;
  });
  const viewPreviewBtn = $("tool-view-preview");
  if (viewPreviewBtn) viewPreviewBtn.disabled = !state.hasPreview;
  const shopPreviewBtn = $("shop-view-preview-btn");
  if (shopPreviewBtn) shopPreviewBtn.classList.toggle("hidden", !state.hasPreview);

  const strip = $("status-strip");
  strip.classList.toggle("is-busy", state.busy);
  strip.classList.toggle("is-error", !state.busy && state.statusError);
  $("status-text").textContent = state.status || "待机中";

  // 结构化状态胶囊，告别中点拼接字符串
  const metricsBox = $("status-metrics");
  metricsBox.innerHTML = "";
  const addChip = (text, cls = "", title = "") => {
    const sp = document.createElement("span");
    sp.className = "metric-chip" + (cls ? ` ${cls}` : "");
    sp.textContent = text;
    if (title) sp.title = title;
    metricsBox.appendChild(sp);
  };
  const spdFast = (state.config.speed_mode || "fast") === "fast";
  addChip(spdFast ? "⚡ 极速" : "稳健", spdFast ? "is-accent" : "");
  if (state.config && state.config.skip_free_check) {
    addChip("跳过FREE", "is-warn", "已开启「跳过 FREE 检测直接刷新」（请确认已满 328 奇迹）");
  }
  if (!state.offline && !state.isAdmin) {
    addChip("未用管理员运行", "is-warn");
  }
  if (state.readout && Array.isArray(state.readout.client_size) && state.readout.client_size.length === 2) {
    const ah = state.readout.aspect_hint || "";
    addChip(`${state.readout.client_size[0]}×${state.readout.client_size[1]}`, ah ? "is-warn" : "", ah);
    if (ah) addChip("建议改16:9", "is-warn", ah);
  }
  if (state.readout && state.readout.stable) {
    if (state.readout.money !== null && state.readout.money !== undefined) {
      addChip(`金币 ${state.readout.money}`, "is-gold");
    }
    if (state.readout.free) addChip("FREE 免费", "is-ok");
    else if (state.readout.kind === "choice") addChip("免费选卡", "is-accent");
  }
  const usableCount = state.config.slots.filter((s) => !state.config.locks[String(s)]).length;
  addChip(`工作格 ${usableCount}`, usableCount < 3 ? "is-warn" : "");
  const lockCount = Object.keys(state.config.locks).length;
  if (lockCount) addChip(`精锐锁 ${lockCount}`, "is-elite");
  const holderEntries = Object.entries(state.config.gear_holders || {});
  if (holderEntries.length) {
    const used = holderEntries.reduce((s, [, v]) => s + Number(v || 0), 0);
    addChip(`装备仓 ${used}/${holderEntries.length * 2}`, "is-gold");
  }
  if (state.healCount > 0) {
    addChip(`自愈 ${state.healCount} 次`, "is-ok");
  }

  const compactBtn = $("compact-toggle");
  if (compactBtn) {
    compactBtn.textContent = state.compactMode ? "展开" : "小窗";
    compactBtn.classList.toggle("is-active", state.compactMode);
  }

  $("footer-avatar-stat").textContent = `本地缓存：干员头像 ${state.cachedAvatars} 张 ｜ 装备图标 ${state.cachedGearIcons} 张`;
}

export function renderShop() {
  const r = state.readout;
  const sumEl = $("readout-summary");
  if (r && r.stable) {
    const modeTxt = r.kind === "choice" ? "免费选卡" : (r.free ? "本次免费刷新" : (state.config && state.config.skip_free_check ? "已开启跳过 FREE" : "未确认 FREE"));
    const moneyTxt = (r.money !== null && r.money !== undefined) ? `金币 ${r.money}` : "余额待核对";
    const hintSuffix = r.aspect_hint ? " ｜ ⚠️ 16:10 建议改 16:9 更稳" : "";
    sumEl.textContent = `${modeTxt} ｜ ${moneyTxt}${hintSuffix}`;
    const emptyTxt = (r.empty && r.empty.length) ? r.empty.join("、") : "无";
    sumEl.title = `来源：${r.source}，当前空位：${emptyTxt}` + (r.aspect_hint ? `\n${r.aspect_hint}` : "");
  } else if (state.busy) {
    sumEl.textContent = "正在识别或执行…";
    sumEl.title = "";
  } else if (r && r.fail_reason) {
    sumEl.textContent = r.fail_reason;
    sumEl.title = r.fail_reason;
  } else {
    sumEl.textContent = "点干员卡快速加入目标";
    sumEl.title = "点击「自动识别」只读抓图，再点识别出的干员卡或装备卡快速加入名单";
  }

  const actions = enabledActionMap();
  const buyGearSet = new Set(state.config.buy_gear_enabled ? (state.config.buy_keep || []) : []);
  const grid = $("shop-grid");
  grid.innerHTML = "";
  const itemSet = new Set(state.items);

  state.cards.forEach((name, idx) => {
    const card = document.createElement("div");
    const clean = (name || "").trim();
    const isItem = Boolean(clean && itemSet.has(clean));
    const isValidOp = Boolean(clean && clean !== "待识别" && clean !== "确认购买" && !isItem);
    const isHit = Boolean(clean && (actions[clean] || buyGearSet.has(clean)));
    const clickable = state.scanValid && (isValidOp || isItem);
    const tCls = isValidOp ? tierAccentClass(clean) : "";
    card.className = "shop-slot"
      + (isHit ? " is-hit" : "")
      + (clickable ? " is-clickable" : "")
      + (tCls ? ` ${tCls}` : "");

    if (isValidOp || isItem) {
      const img = document.createElement("img");
      img.className = "shop-avatar";
      img.src = isItem ? gearIconUrl(clean) : avatarUrl(clean);
      img.alt = clean;
      img.loading = "lazy";
      card.appendChild(img);
    }

    const meta = document.createElement("div");
    meta.className = "shop-meta";
    const idxEl = document.createElement("span");
    idxEl.className = "shop-idx";
    idxEl.textContent = `槽位 ${idx + 1}`;
    const nameEl = document.createElement("span");
    nameEl.className = "shop-name";
    nameEl.textContent = clean || "—";
    meta.append(idxEl, nameEl);
    card.appendChild(meta);

    if (isHit) {
      const hitTag = document.createElement("span");
      hitTag.className = "shop-hit-dot";
      hitTag.title = "已命中当前目标";
      card.appendChild(hitTag);
    }

    if (isValidOp && state.scanValid) {
      card.title = `点击将「${clean}」加入主目标`;
      card.addEventListener("click", () => boardCallbacks.quickAddOperator("targets", clean));
    } else if (isItem && state.scanValid) {
      card.title = `点击将装备「${clean}」加入保留清单`;
      card.addEventListener("click", () => boardCallbacks.quickAddGear(clean));
    }
    grid.appendChild(card);
  });
}

/* 游戏同款「上 5 装备 + 下 10 干员」联动棋盘 */
export function renderBench() {
  const c = state.config;
  const slotSet = new Set(c.slots);
  const itemSet = new Set(state.items);

  // 1) 上排：5 格装备栏（与游戏内位于 5~9 号备战格正上方精准对齐）
  const gearGrid = $("gear-mini-grid");
  if (gearGrid) {
    gearGrid.innerHTML = "";
    for (let i = 0; i < 5; i++) {
      const rawName = state.equipment[i] || "";
      const { base, isElite } = stripEliteName(rawName);
      const hasIcon = Boolean(base && itemSet.has(base));
      const cell = document.createElement("div");
      cell.className = "gear-mini-cell"
        + (rawName ? " is-filled" : "")
        + (isElite ? " is-elite-gear" : "")
        + (hasIcon ? " is-clickable" : "");

      const idxBadge = document.createElement("span");
      idxBadge.className = "gear-mini-idx";
      idxBadge.textContent = `装${i + 1}`;
      cell.appendChild(idxBadge);

      if (hasIcon) {
        const ico = document.createElement("img");
        ico.className = "gear-mini-ico";
        ico.src = gearIconUrl(base);
        ico.alt = base;
        ico.loading = "lazy";
        cell.appendChild(ico);
      }

      const txt = document.createElement("span");
      txt.className = "gear-mini-name";
      txt.textContent = rawName || "空";
      cell.appendChild(txt);

      if (hasIcon) {
        const m = gearMeta(base);
        cell.title = `${rawName}${m.desc ? "\n" + m.desc : ""}\n点击加入保留清单`;
        cell.addEventListener("click", () => boardCallbacks.quickAddGear(base));
      } else {
        cell.title = rawName ? `装备 ${i + 1} 号格：${rawName}` : `装备 ${i + 1} 号格（空位）`;
      }
      gearGrid.appendChild(cell);
    }
  }

  $("toggle-coin-gear").checked = Boolean(c.use_coin_gear);
  $("toggle-coin-gear").disabled = state.busy;
  const mimicEl = $("toggle-mimic-gear");
  if (mimicEl) {
    mimicEl.checked = c.use_mimic_gear !== false;
    mimicEl.disabled = state.busy;
  }
  $("toggle-clear-gear").checked = Boolean(c.clear_gear);
  $("toggle-clear-gear").disabled = state.busy;

  // 2) 下排：10 格备战席干员
  const grid = $("bench-grid");
  grid.innerHTML = "";

  let usableCount = 0;
  const holders = c.gear_holders || {};
  const holderItems = c.gear_holder_items || {};

  for (let i = 1; i <= 10; i++) {
    const k = String(i);
    const lockName = c.locks[k];
    const initName = c.initial[k];
    const isHolder = Object.prototype.hasOwnProperty.call(holders, k);
    const holderCount = isHolder ? Number(holders[k] || 0) : 0;
    const storedNames = Array.isArray(holderItems[k]) ? holderItems[k] : [];
    const active = slotSet.has(i) && !lockName;
    if (active) usableCount++;

    const audited = state.scannedBench[i];
    const rawStatus = state.bench[i - 1] || "待识别";
    const displayOp = lockName || initName || (audited && audited.state === "occupied" ? audited.name : "");
    const warn = rawStatus.includes("待核对") || rawStatus.includes("疑似");
    const tCls = displayOp ? tierAccentClass(displayOp) : "";

    const cell = document.createElement("div");
    cell.className = "bench-cell"
      + (lockName ? " is-locked" : active ? " is-active" : " is-protected")
      + (isHolder ? " is-holder" : "")
      + (warn && !lockName ? " is-warn" : "")
      + (state.selectedSlot === i ? " is-selected" : "")
      + (tCls ? ` ${tCls}` : "");

    if (isHolder) {
      cell.title = `${i}号装备仓 ${holderCount}/2` + (storedNames.length ? `：${storedNames.join("、")}` : "（点击管理）");
    } else if (lockName) {
      cell.title = `${i}号精锐锁定：${lockName}（点右上角 × 解锁，点卡片可兼任装备仓）`;
    } else if (initName) {
      cell.title = `${i}号已登记普通干员：${initName}（点击可改状态）`;
    } else {
      cell.title = `${i}号格（${active ? "已勾选为工作格" : "保护格，不买卖"}；点击展开快捷管理）`;
    }

    const head = document.createElement("div");
    head.className = "bench-head";
    const num = document.createElement("span");
    num.className = "bench-num";
    num.textContent = `${i}`;
    head.appendChild(num);

    if (lockName) {
      const xBtn = document.createElement("button");
      xBtn.type = "button";
      xBtn.className = "bench-unlock-x";
      xBtn.textContent = "×";
      xBtn.title = `解除 ${i} 号格「${lockName}」精锐锁格`;
      xBtn.disabled = state.busy;
      xBtn.addEventListener("click", (ev) => {
        ev.stopPropagation();
        boardCallbacks.clearSlotsWithConfirm([k], [], `解除 ${i} 号格（${lockName}）的精锐锁格`);
      });
      head.appendChild(xBtn);
    } else {
      const chk = document.createElement("input");
      chk.type = "checkbox";
      chk.name = `bench_slot_${i}`;
      chk.className = "bench-check";
      chk.checked = active;
      chk.disabled = state.busy;
      chk.title = `允许操作 ${i} 号格`;
      chk.addEventListener("click", (ev) => ev.stopPropagation());
      chk.addEventListener("change", () => {
        if (chk.checked) {
          c.slots = Array.from(new Set([...c.slots, i])).sort((a, b) => a - b);
          if (c.gear_holders && Object.prototype.hasOwnProperty.call(c.gear_holders, k)) {
            delete c.gear_holders[k];
            if (c.gear_holder_items) delete c.gear_holder_items[k];
            const trimmed = trimKeepToCap(c);
            if (trimmed > 0) {
              toast(`取消 ${i} 号装备仓后上限变为 ${liveGearCap(c)} 件，清单已自动缩减 ${trimmed} 件适配上限。`);
            }
          }
        } else {
          c.slots = c.slots.filter((x) => x !== i);
        }
        if (state.scannedBench && Object.prototype.hasOwnProperty.call(state.scannedBench, i)) {
          delete state.scannedBench[i];
        }
        renderDirty();
        scheduleSave();
      });
      head.appendChild(chk);
    }
    cell.appendChild(head);

    if (displayOp) {
      const img = document.createElement("img");
      img.className = "bench-avatar";
      img.src = avatarUrl(displayOp);
      img.alt = displayOp;
      img.loading = "lazy";
      cell.appendChild(img);
    } else {
      const emptyBox = document.createElement("div");
      emptyBox.className = "bench-empty-icon";
      emptyBox.textContent = rawStatus === "空位" ? "空" : "—";
      cell.appendChild(emptyBox);
    }

    const lbl = document.createElement("div");
    lbl.className = "bench-label";
    lbl.textContent = displayOp || (rawStatus === "保护" ? "未识别" : rawStatus);
    cell.appendChild(lbl);

    const sub = document.createElement("div");
    sub.className = "bench-sub";
    if (isHolder) {
      const pill = document.createElement("span");
      pill.className = "holder-pill";
      pill.textContent = `仓 ${holderCount}/2`;
      sub.appendChild(pill);
    } else if (lockName) {
      sub.textContent = rawStatus === "空位" ? "锁待核对" : "精锐锁";
    } else if (initName) {
      sub.textContent = rawStatus === "空位" ? "待核对" : "已持有";
    } else if (active) {
      sub.textContent = "工作格";
    } else {
      sub.textContent = "保护";
    }
    cell.appendChild(sub);

    cell.addEventListener("click", () => {
      state.selectedSlot = state.selectedSlot === i ? null : i;
      renderDirty({ only: ["board"] });
    });
    grid.appendChild(cell);
  }

  const cap = Math.max(0, usableCount - 2);
  const capBanner = $("slot-cap-banner");
  if (usableCount < 3) {
    capBanner.textContent = `工作格 ${usableCount} · 凑精锐需 ≥3 格`;
    capBanner.className = "cap-note is-warn";
  } else {
    capBanner.textContent = `${usableCount} 工作格 · 可并养 ${cap} 种精锐`;
    capBanner.className = "cap-note";
  }

  const lockCount = Object.keys(c.locks).length;
  const initCount = Object.keys(c.initial).length;
  const holderKeys = Object.keys(c.gear_holders || {});
  const summaryEl = $("bench-summary");
  if (summaryEl) {
    summaryEl.textContent = `持有 ${initCount} ｜ 锁格 ${lockCount}` + (holderKeys.length ? ` ｜ 装备仓 ${holderKeys.length}` : "");
    summaryEl.title = "点击任意格子仅弹出该格当前可用的 2～3 个快捷按钮；右上角勾选框控制是否允许买卖";
  }

  renderSlotInspector();
}

/* 智能上下文格位管理条：按格子当前状态只显示 2～3 个相关按钮，彻底告别满排灰按钮 */
export function renderSlotInspector() {
  const box = $("slot-inspector");
  const slot = state.selectedSlot;
  if (!slot) {
    box.classList.add("hidden");
    return;
  }
  box.classList.remove("hidden");

  const c = state.config;
  const k = String(slot);
  const lockName = c.locks[k];
  const initName = c.initial[k];
  const holders = c.gear_holders || {};
  const holderItems = c.gear_holder_items || {};
  const isHolder = Object.prototype.hasOwnProperty.call(holders, k);
  const holderCount = isHolder ? Number(holders[k] || 0) : 0;
  const storedNames = Array.isArray(holderItems[k]) ? holderItems[k] : [];

  const baseDesc = lockName
    ? `精锐锁定：${lockName}`
    : initName
      ? `已登记普通：${initName}`
      : isHolder
        ? `保护格装备仓`
        : (state.bench[slot - 1] || "未登记");
  const holderDesc = isHolder
    ? ` ｜ 已存 ${holderCount}/2${storedNames.length ? `（${storedNames.join("、")}）` : ""}`
    : "";
  $("inspector-title").textContent = `${slot} 号格 · ${baseDesc}${holderDesc}`;

  const sel = $("inspector-name");
  const pool = Array.from(new Set([
    ...c.targets.map((r) => r.name),
    ...c.earn_targets.map((r) => r.name),
    ...(lockName ? [lockName] : []),
    ...(initName ? [initName] : []),
  ]));
  sel.innerHTML = "";
  if (!pool.length) {
    const opt = document.createElement("option");
    opt.value = "";
    opt.textContent = "先添加目标干员";
    sel.appendChild(opt);
  } else {
    pool.forEach((n) => {
      const opt = document.createElement("option");
      opt.value = n;
      opt.textContent = n;
      if (n === (lockName || initName)) opt.selected = true;
      sel.appendChild(opt);
    });
  }

  const regBtn = $("ins-register");
  const lockBtn = $("ins-lock");
  const holderBtn = $("ins-holder-toggle");
  const cntBtn = $("ins-holder-count");
  const unlockBtn = $("ins-unlock");
  const unregBtn = $("ins-unregister");

  // 根据 4 种明确状态裁剪按钮集合：每次只展示 2～3 个直接可用的按钮
  if (lockName) {
    // 状态 1：精锐锁格 -> 解锁 + 装备仓切换（若已设仓附带件数切换）
    sel.classList.add("hidden");
    regBtn.classList.add("hidden");
    lockBtn.classList.add("hidden");
    unregBtn.classList.add("hidden");
    unlockBtn.classList.remove("hidden");
    holderBtn.classList.remove("hidden");
    cntBtn.classList.toggle("hidden", !isHolder);
  } else if (initName) {
    // 状态 2：已登记普通干员 -> 取消登记 + 升级为精锐锁格
    sel.classList.add("hidden");
    regBtn.classList.add("hidden");
    unlockBtn.classList.add("hidden");
    holderBtn.classList.add("hidden");
    cntBtn.classList.add("hidden");
    unregBtn.classList.remove("hidden");
    lockBtn.classList.remove("hidden");
    lockBtn.textContent = "升级为精锐锁";
  } else if (isHolder) {
    // 状态 3：保护格装备仓 -> 改件数 + 取消装备仓
    sel.classList.add("hidden");
    regBtn.classList.add("hidden");
    lockBtn.classList.add("hidden");
    unlockBtn.classList.add("hidden");
    unregBtn.classList.add("hidden");
    cntBtn.classList.remove("hidden");
    holderBtn.classList.remove("hidden");
  } else {
    // 状态 4：空位/未登记 -> 下拉选人 + 登记普通 / 设为精锐锁 / 设为装备仓
    sel.classList.toggle("hidden", !pool.length);
    regBtn.classList.toggle("hidden", !pool.length);
    lockBtn.classList.toggle("hidden", !pool.length);
    lockBtn.textContent = "设为精锐锁";
    holderBtn.classList.remove("hidden");
    cntBtn.classList.add("hidden");
    unlockBtn.classList.add("hidden");
    unregBtn.classList.add("hidden");
  }

  regBtn.disabled = state.busy || !pool.length;
  lockBtn.disabled = state.busy || !pool.length;
  unlockBtn.disabled = state.busy || !lockName;
  unregBtn.disabled = state.busy || !initName;
  holderBtn.textContent = isHolder ? "取消装备仓" : "设为装备仓";
  holderBtn.className = isHolder ? "btn btn-ghost btn-sm" : "btn btn-accent btn-sm";
  holderBtn.disabled = state.busy;
  cntBtn.textContent = `已存 ${holderCount}/2（点切换）`;
  cntBtn.disabled = state.busy;
}

/* 右侧战术播报条 + 暂停一键诊断卡 + 精简小窗 HUD 同步 */
export function renderLiveFeed() {
  const diag = diagnosePause();

  // 1) 右栏暂停自检诊断报告卡
  const recCard = $("pause-recovery-card");
  if (recCard) {
    if (!diag) {
      recCard.classList.add("hidden");
    } else {
      recCard.classList.remove("hidden");
      const badgeEl = $("pause-rec-badge");
      if (badgeEl) badgeEl.textContent = diag.badge || "需要处理";
      $("pause-rec-title").textContent = diag.title;
      const metaEl = $("pause-rec-meta");
      if (metaEl) {
        const metaParts = [];
        if (diag.stage) metaParts.push(`阶段：${diag.stage}`);
        if (diag.healCount > 0) metaParts.push(`本轮已自动自愈 ${diag.healCount} 次`);
        metaEl.textContent = metaParts.join(" · ");
        metaEl.classList.toggle("hidden", !metaParts.length);
      }
      $("pause-rec-reason").textContent = diag.reason;
      const attBox = $("pause-rec-attempts");
      if (attBox) {
        attBox.innerHTML = "";
        if (diag.attempts && diag.attempts.length) {
          attBox.classList.remove("hidden");
          diag.attempts.forEach((a) => {
            const row = document.createElement("div");
            row.className = "recovery-attempt-item" + (a.ok ? " is-ok" : " is-fail");
            row.textContent = `${a.ok ? "✓" : "×"} [${a.stage || "自愈"}] ${a.action || a.reason || ""}`;
            attBox.appendChild(row);
          });
        } else {
          attBox.classList.add("hidden");
        }
      }
      const sugEl = $("pause-rec-suggestion");
      if (sugEl) {
        sugEl.textContent = diag.suggestion ? `建议：${diag.suggestion}` : "";
        sugEl.classList.toggle("hidden", !diag.suggestion);
      }
      const actBox = $("pause-rec-actions");
      actBox.innerHTML = "";
      diag.actions.forEach((a) => {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = `btn btn-${a.kind} btn-sm`;
        btn.textContent = a.label;
        btn.disabled = state.busy || (state.offline && (/盘点|识别|继续/.test(a.label) || (/校位/.test(a.label) && !state.hasPreview)));
        btn.addEventListener("click", a.onClick);
        actBox.appendChild(btn);
      });
    }
  }

  // 2) 右栏状态速览胶囊
  const railDot = $("rail-live-dot");
  const railState = $("rail-live-state");
  if (railDot && railState) {
    railDot.className = "status-dot" + (state.busy ? " is-busy" : diag ? " is-error" : "");
    railState.textContent = state.busy ? "运行中" : diag ? "已暂停" : (state.offline ? "离线预览" : "就绪待机");
  }

  // 3) 右栏最近 24 条实时动作播报（增量渲染不抖动）
  const feedBox = $("live-feed-list");
  if (feedBox) {
    const recent = state.logs.slice(-24).reverse();
    feedBox.innerHTML = "";
    if (!recent.length) {
      const emp = document.createElement("div");
      emp.className = "feed-empty";
      emp.textContent = "等待操作指令…";
      feedBox.appendChild(emp);
    } else {
      recent.forEach((item, idx) => {
        const row = document.createElement("div");
        row.className = "feed-item"
          + (idx === 0 ? " is-latest" : "")
          + (item.kind === "error" ? " is-error" : item.kind === "metric" ? " is-metric" : "");
        const t = document.createElement("span");
        t.className = "feed-time";
        t.textContent = item.t;
        const txt = document.createElement("span");
        txt.className = "feed-text";
        txt.textContent = item.text;
        row.append(t, txt);
        feedBox.appendChild(row);
      });
    }
  }

  // 4) 精简小窗 HUD 同步
  const cHud = $("compact-hud");
  if (cHud) {
    const cDot = $("compact-dot");
    const cText = $("compact-status-text");
    const cStart = $("compact-start-btn");
    if (cDot) cDot.className = "status-dot" + (state.busy ? " is-busy" : state.statusError ? " is-error" : "");
    if (cText) cText.textContent = state.status || "待机中";
    if (cStart) {
      cStart.textContent = state.offline ? "已禁用" : `${state.hotkeys.start_hotkey} ${state.busy ? "暂停" : "开始"}`;
      $("compact-stop-btn").textContent = state.offline ? "停止" : `${state.hotkeys.stop_hotkey} 停`;
      cStart.disabled = state.offline;
      cStart.classList.toggle("is-running", state.busy);
    }

    const cChips = $("compact-chips");
    if (cChips) {
      cChips.innerHTML = "";
      const push = (txt, cls = "") => {
        const s = document.createElement("span");
        s.className = "metric-chip" + (cls ? ` ${cls}` : "");
        s.textContent = txt;
        cChips.appendChild(s);
      };
      push((state.config.speed_mode || "fast") === "fast" ? "⚡ 极速" : "稳健", "is-accent");
      const stratMeta = state.strategies.find((x) => x.id === state.config.strategy);
      if (stratMeta) push(stratMeta.name, stratMeta.ban_yan ? "is-warn" : "is-ok");
      if (state.readout && state.readout.stable && state.readout.money != null) {
        push(`金币 ${state.readout.money}`, "is-gold");
      }
      const usableCount = state.config.slots.filter((s) => !state.config.locks[String(s)]).length;
      push(`工作格 ${usableCount}`, usableCount < 3 ? "is-warn" : "");
      if (state.healCount > 0) {
        push(`自愈 ${state.healCount} 次`, "is-ok");
      }
    }

    const cRec = $("compact-recovery");
    if (cRec) {
      if (!diag) {
        cRec.classList.add("hidden");
      } else {
        cRec.classList.remove("hidden");
        $("compact-rec-text").textContent = diag.reason;
        const cActs = $("compact-rec-actions");
        cActs.innerHTML = "";
        diag.actions.slice(0, 2).forEach((a) => {
          const btn = document.createElement("button");
          btn.type = "button";
          btn.className = `btn btn-${a.kind} btn-sm`;
          btn.textContent = a.label;
          btn.disabled = state.busy || (state.offline && /盘点|识别|继续/.test(a.label));
          btn.addEventListener("click", a.onClick);
          cActs.appendChild(btn);
        });
      }
    }

    const cLogs = $("compact-log-list");
    if (cLogs) {
      cLogs.innerHTML = "";
      state.logs.slice(-4).reverse().forEach((item, idx) => {
        const row = document.createElement("div");
        row.className = "feed-item"
          + (idx === 0 ? " is-latest" : "")
          + (item.kind === "error" ? " is-error" : item.kind === "metric" ? " is-metric" : "");
        const t = document.createElement("span");
        t.className = "feed-time";
        t.textContent = item.t;
        const txt = document.createElement("span");
        txt.className = "feed-text";
        txt.textContent = item.text;
        row.append(t, txt);
        cLogs.appendChild(row);
      });
    }
  }
}
