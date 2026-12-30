/* 主目标干员、卫戍运营、联机信标批发、装备策略页、测试与日志页 */
import {
  $, ACTIONS, askConfirm, avatarUrl, canShopBuyGear, gearIconUrl, gearMeta,
  holdingSummary, liveGearCap, MODE_DESC, opMeta, REFRESH_DESC, renderDirty, ROMAN_TIER,
  scheduleSave, sendCommand, SPECIAL_SHOP_GEAR, SPEED_DESC, state,
  stripEliteName, toast, totalKeepCount, trimKeepToCap,
} from "./state.js";

let syncFromAuditCb = () => {};
export function setSyncFromAuditCallback(fn) {
  syncFromAuditCb = fn;
}

export function enabledMainStackers() {
  const c = state.config;
  if (!c) return [];
  const stackSet = new Set(state.stackers.map((x) => x.name));
  return (c.targets || []).filter((r) => r.enabled && stackSet.has(r.name)).map((r) => r.name);
}

export function renderOpList(containerId, listKey) {
  const list = state.config[listKey];
  const box = $(containerId);
  box.innerHTML = "";
  if (!list.length) {
    const empty = document.createElement("div");
    empty.className = "op-empty";
    empty.textContent = listKey === "targets"
      ? "点右上角「+ 选干员」挑选要刷的主目标干员"
      : "点右上角添加诗怀雅、黍、逻各斯等运营干员";
    box.appendChild(empty);
    return;
  }

  list.forEach((row, idx) => {
    const m = opMeta(row.name);
    const tRank = m.tier || m.rarity || 0;
    const el = document.createElement("div");
    el.className = "op-row"
      + (row.enabled ? "" : " is-disabled")
      + (tRank >= 1 ? ` tier-accent-${Math.min(6, tRank)}` : "");

    const sw = document.createElement("label");
    sw.className = "switch-row";
    const chk = document.createElement("input");
    chk.type = "checkbox";
    chk.name = `${listKey}_enabled_${idx}`;
    chk.checked = Boolean(row.enabled);
    chk.disabled = state.busy;
    chk.addEventListener("change", () => {
      row.enabled = chk.checked;
      if (Object.keys(state.scannedBench).length) syncFromAuditCb();
      renderDirty();
      scheduleSave();
    });
    const track = document.createElement("span");
    track.className = "switch-track";
    sw.append(chk, track);
    el.appendChild(sw);

    const img = document.createElement("img");
    img.className = "op-avatar";
    img.src = avatarUrl(row.name);
    img.alt = row.name;
    img.loading = "lazy";
    el.appendChild(img);

    const info = document.createElement("div");
    info.className = "op-info";
    const nameLine = document.createElement("div");
    nameLine.className = "op-name-line";
    const nm = document.createElement("span");
    nm.className = "op-name";
    nm.textContent = row.name;
    nameLine.appendChild(nm);
    if (m.tier) {
      const tb = document.createElement("span");
      tb.className = `op-tier-pill rank-${m.tier}`;
      tb.textContent = `${ROMAN_TIER[m.tier] || m.tier}阶`;
      nameLine.appendChild(tb);
    }
    const holdInfo = holdingSummary(row.name);
    const hd = document.createElement("div");
    hd.className = "op-hold" + (holdInfo.isLocked ? " is-locked" : "");
    hd.textContent = holdInfo.text;
    if ((m.bonds || []).length) {
      hd.title = `盟约：${m.bonds.join(" / ")}${m.on_gain ? ` · ${m.on_gain}` : ""}`;
    }
    info.append(nameLine, hd);
    el.appendChild(info);

    const ctrl = document.createElement("div");
    ctrl.className = "op-controls";

    const actSel = document.createElement("select");
    actSel.name = `${listKey}_action_${idx}`;
    actSel.className = "select-input";
    actSel.disabled = state.busy;
    ACTIONS.forEach((act) => {
      const opt = document.createElement("option");
      opt.value = act;
      opt.textContent = act;
      if (row.action === act) opt.selected = true;
      actSel.appendChild(opt);
    });
    actSel.addEventListener("change", () => {
      row.action = actSel.value;
      if (Object.keys(state.scannedBench).length) syncFromAuditCb();
      renderDirty();
      scheduleSave();
    });
    ctrl.appendChild(actSel);

    if (holdInfo.hasState) {
      const clr = document.createElement("button");
      clr.type = "button";
      clr.className = "btn btn-ghost btn-sm";
      clr.textContent = "清状态";
      clr.disabled = state.busy;
      clr.addEventListener("click", () => clearOperatorState(row.name));
      ctrl.appendChild(clr);
    }

    const up = document.createElement("button");
    up.type = "button";
    up.className = "icon-btn";
    up.textContent = "↑";
    up.title = "提高优先级";
    up.disabled = state.busy || idx === 0;
    up.addEventListener("click", () => {
      [list[idx - 1], list[idx]] = [list[idx], list[idx - 1]];
      renderDirty({ only: ["targets"] });
      scheduleSave();
    });
    ctrl.appendChild(up);

    const del = document.createElement("button");
    del.type = "button";
    del.className = "icon-btn";
    del.textContent = "×";
    del.title = "移出名单";
    del.disabled = state.busy;
    del.addEventListener("click", () => removeOperator(listKey, idx));
    ctrl.appendChild(del);

    el.appendChild(ctrl);
    box.appendChild(el);
  });
}

export function renderTargetLists() {
  const c = state.config;
  const mainOn = c.targets.filter((r) => r.enabled).length;
  const earnOn = c.earn_targets.filter((r) => r.enabled).length;
  $("main-count").textContent = `${mainOn}/${c.targets.length}`;
  $("earn-count").textContent = `${earnOn}/${c.earn_targets.length}`;

  const calcBtn = $("cockpit-calc-btn");
  if (calcBtn) {
    const stackPicked = enabledMainStackers();
    calcBtn.classList.toggle("hidden", stackPicked.length === 0);
    calcBtn.title = stackPicked.length ? `测算 ${stackPicked.join(" + ")} 冲 999 层耗时` : "";
  }

  document.querySelectorAll(".mode-segment .seg-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.mode === c.earn_mode);
    btn.disabled = state.busy;
  });
  const lowEl = $("input-low");
  const highEl = $("input-high");
  if (document.activeElement !== lowEl) lowEl.value = c.low;
  if (document.activeElement !== highEl) highEl.value = c.high;
  lowEl.disabled = state.busy;
  highEl.disabled = state.busy;
  const independent = c.earn_mode === "off" && c.balance;
  const fallback = ["auto", "mix"].includes(c.earn_mode) && (!earnOn || c.refill);
  const showRefill = Boolean(independent || fallback);
  $("refill-field").classList.toggle("hidden", !showRefill);
  const refill = $("select-refill");
  refill.disabled = state.busy || !showRefill;
  let desc = MODE_DESC[c.earn_mode] || "";
  if (showRefill) {
    const enabled = c.targets.filter((r) => r.enabled);
    const valid = enabled.some((r) => r.name === c.refill);
    const empty = c.refill && !valid ? "目标已失效，低金暂停" : "不指定，低金暂停";
    refill.replaceChildren(new Option(empty, ""),
      ...enabled.map((r) => new Option(r.name, r.name)));
    refill.value = valid ? c.refill : "";
    if (independent) {
      desc = valid ? "低于低线只买所选主目标，回到高线恢复。"
        : "独立余额保护已开，低于低线将暂停。";
    } else {
      desc += " 无可用运营干员时才用补金币主目标。";
    }
  }
  const descEl = $("earn-mode-desc");
  descEl.textContent = desc;
  descEl.title = desc;

  renderOpList("main-target-list", "targets");
  renderOpList("earn-target-list", "earn_targets");
}

export function renderBeaconPanel() {
  const c = state.config;
  const panel = $("beacon-panel");
  if (!panel || !c) return;
  const enabled = Boolean(c.beacon_enabled);
  const list = c.beacon_targets || (c.beacon_targets = []);
  $("toggle-beacon-enabled").checked = enabled;
  $("toggle-beacon-enabled").disabled = state.busy;
  $("toggle-beacon-hold").checked = Boolean(c.beacon_hold_without);
  $("toggle-beacon-hold").disabled = state.busy;
  const minEl = $("beacon-min-money");
  if (document.activeElement !== minEl) minEl.value = c.beacon_min_money ?? 40;
  minEl.disabled = state.busy;
  const maxEl = $("beacon-max-stock");
  maxEl.value = String(c.beacon_max_stock ?? 2);
  maxEl.disabled = state.busy;
  $("pick-beacon-btn").disabled = state.busy;
  $("beacon-reset-sent-btn").disabled = state.busy;

  panel.classList.toggle("is-collapsed", !enabled);
  $("beacon-body").classList.toggle("hidden", !enabled);

  const activeRows = list.filter((r) => r.enabled);
  if (!enabled) {
    $("beacon-summary").textContent = activeRows.length
      ? `已配 ${activeRows.length} 位 · 打开开关展开`
      : "打开开关自动展开";
  } else {
    const brief = activeRows.map((r) => `${r.name} ${r.sent || 0}/${r.quota || "∞"}`).join("、") || "待添加发货干员";
    $("beacon-summary").textContent = `≥${c.beacon_min_money ?? 40}金 ｜ 囤${c.beacon_max_stock ?? 2}信标 ｜ ${brief}`;
  }

  const box = $("beacon-target-list");
  box.innerHTML = "";
  if (!list.length) {
    const emp = document.createElement("div");
    emp.className = "op-empty";
    emp.textContent = "点右上角「+ 选发货干员」（如 缪尔赛思），设好数量后自动顺手买信标批发送队友";
    box.appendChild(emp);
    return;
  }

  list.forEach((row, idx) => {
    const el = document.createElement("div");
    el.className = "op-row" + (row.enabled ? "" : " is-disabled");

    const sw = document.createElement("label");
    sw.className = "switch-row";
    const chk = document.createElement("input");
    chk.type = "checkbox";
    chk.checked = Boolean(row.enabled);
    chk.disabled = state.busy;
    chk.addEventListener("change", () => {
      row.enabled = chk.checked;
      renderDirty({ only: ["beacon"] });
      scheduleSave();
    });
    const trk = document.createElement("span");
    trk.className = "switch-track";
    sw.append(chk, trk);
    el.appendChild(sw);

    const img = document.createElement("img");
    img.className = "op-avatar";
    img.src = avatarUrl(row.name);
    img.alt = row.name;
    img.loading = "lazy";
    el.appendChild(img);

    const info = document.createElement("div");
    info.className = "op-info";
    const nm = document.createElement("div");
    nm.className = "op-name";
    nm.textContent = row.name;
    const meta = opMeta(row.name);
    const sub = document.createElement("div");
    sub.className = "op-hold";
    sub.textContent = (meta.tier ? `${ROMAN_TIER[meta.tier] || meta.tier}阶` : "本赛季干员")
      + ((meta.bonds || []).length ? ` · ${meta.bonds.join("/")}` : "");
    info.append(nm, sub);
    el.appendChild(info);

    const ctrl = document.createElement("div");
    ctrl.className = "op-controls";

    const qField = document.createElement("label");
    qField.className = "inline-field";
    const qSpan = document.createElement("span");
    qSpan.textContent = "发";
    const qIn = document.createElement("input");
    qIn.type = "number";
    qIn.min = "0";
    qIn.max = "99";
    qIn.value = String(row.quota ?? 3);
    qIn.className = "num-input";
    qIn.disabled = state.busy;
    qIn.title = "0 表示不限数量持续发给队友";
    qIn.addEventListener("change", () => {
      row.quota = Math.max(0, parseInt(qIn.value, 10) || 0);
      renderDirty({ only: ["beacon"] });
      scheduleSave();
    });
    const qUnit = document.createElement("span");
    qUnit.className = "hint-unit";
    qUnit.textContent = "只";
    qField.append(qSpan, qIn, qUnit);
    ctrl.appendChild(qField);

    const sent = Number(row.sent || 0);
    const quota = Number(row.quota || 0);
    const done = quota > 0 && sent >= quota;
    const pill = document.createElement("span");
    pill.className = "beacon-sent-pill" + (done ? " is-done" : "");
    pill.textContent = quota > 0 ? `已发 ${sent}/${quota}` : `已发 ${sent}`;
    ctrl.appendChild(pill);

    const del = document.createElement("button");
    del.type = "button";
    del.className = "icon-btn";
    del.textContent = "×";
    del.title = "移出发货名单";
    del.disabled = state.busy;
    del.addEventListener("click", () => {
      list.splice(idx, 1);
      renderDirty({ only: ["beacon"] });
      scheduleSave();
    });
    ctrl.appendChild(del);

    el.appendChild(ctrl);
    box.appendChild(el);
  });
}

export function quickAddGear(rawName, { autoBuy = null } = {}) {
  const { base: name } = stripEliteName(rawName);
  if (!name || !state.items.includes(name)) return;
  const c = state.config;
  c.buy_keep = Array.isArray(c.buy_keep) ? c.buy_keep : [];
  const curCap = liveGearCap(c);
  const sumNow = totalKeepCount(c);
  if (c.keep[name]) {
    toast(`「${name}」已在保留清单中（当前 ${c.keep[name]} 件）。`);
    return;
  }
  if (sumNow >= curCap) {
    const holderSlots = Object.keys(c.gear_holders || {}).length * 2;
    toast(`已达当前容量上限 ${curCap} 件（装备栏 4 + 装备仓 ${holderSlots}），请先减少件数或去整备席加设装备仓。`, true);
    return;
  }
  c.keep[name] = 1;
  const wantBuy = autoBuy === null ? state.gearPickerAutoBuy : Boolean(autoBuy);
  let extra = "";
  if (wantBuy && canShopBuyGear(name)) {
    if (!c.buy_keep.includes(name)) c.buy_keep.push(name);
    if (!c.buy_gear_enabled) {
      c.buy_gear_enabled = true;
      extra = "（并已开启「顺手买」与自动买装备总开关）";
    } else {
      extra = "（已勾「顺手买」）";
    }
  }
  renderDirty();
  scheduleSave(true);
  toast(`已加入装备「${name}」×1${extra}。`);
}

export function renderGearPage() {
  const c = state.config;
  c.buy_keep = Array.isArray(c.buy_keep) ? c.buy_keep : [];
  const totalKeep = totalKeepCount(c);
  const holderCountCfg = Object.keys(c.gear_holders || {}).length;
  const holderSlots = holderCountCfg * 2;
  const curCap = liveGearCap(c);
  const sumEl = $("gear-keep-summary");
  const capBadge = $("gear-list-cap-badge");
  const capAlert = $("gear-cap-alert");
  const trimBtn = $("gear-trim-cap-btn");

  if (totalKeep > curCap) {
    const over = totalKeep - curCap;
    const needHolders = Math.ceil(over / 2);
    sumEl.textContent = `清单 ${totalKeep} 件，超上限 ${curCap} 件（装备栏 4 + 装备仓 ${holderSlots}）`;
    sumEl.classList.add("is-warn-text");
    if (capBadge) {
      capBadge.textContent = `超上限 ${totalKeep} / ${curCap} 件`;
      capBadge.className = "cap-note is-warn";
    }
    if (capAlert) {
      capAlert.textContent = `当前清单共 ${totalKeep} 件，比实际容量上限 ${curCap} 件多了 ${over} 件（装备栏 4 格留 1 周转 + ${holderCountCfg} 位装备仓 ${holderSlots} 格）。请点「一键适配至上限」，或去整备席再设 ${needHolders} 位装备仓干员。`;
      capAlert.classList.remove("hidden");
    }
    if (trimBtn) {
      trimBtn.textContent = `一键适配至 ${curCap} 件`;
      trimBtn.classList.remove("hidden");
      trimBtn.disabled = state.busy;
    }
  } else {
    sumEl.textContent = `清单 ${totalKeep} / ${curCap} 件（装备栏 4 + 装备仓 ${holderSlots}）`;
    sumEl.classList.remove("is-warn-text");
    if (capBadge) {
      capBadge.textContent = `已选 ${totalKeep} / ${curCap} 件`;
      capBadge.className = "cap-note";
    }
    if (capAlert) capAlert.classList.add("hidden");
    if (trimBtn) trimBtn.classList.add("hidden");
  }

  const buyMaster = $("toggle-buy-gear");
  const buyMinEl = $("buy-gear-min-money");
  if (buyMaster) {
    buyMaster.checked = Boolean(c.buy_gear_enabled);
    buyMaster.disabled = state.busy;
  }
  if (buyMinEl) {
    if (document.activeElement !== buyMinEl) buyMinEl.value = String(c.buy_gear_min_money ?? 20);
    buyMinEl.disabled = state.busy;
  }
  const pickGearBtn = $("pick-gear-btn");
  if (pickGearBtn) pickGearBtn.disabled = state.busy;

  const full = $("gear-full-grid");
  full.innerHTML = "";
  const itemSet = new Set(state.items);
  for (let i = 0; i < 5; i++) {
    const rawName = state.equipment[i] || "";
    const { base, isElite } = stripEliteName(rawName);
    const cell = document.createElement("div");
    cell.className = "gear-full-cell" + (rawName ? " is-filled" : "") + (isElite ? " is-elite-gear" : "");
    const top = document.createElement("div");
    top.className = "shop-idx";
    top.textContent = `装备 ${i + 1} 号格`;
    cell.appendChild(top);
    if (base && itemSet.has(base)) {
      const ico = document.createElement("img");
      ico.className = "gear-cell-icon";
      ico.src = gearIconUrl(base);
      ico.alt = base;
      ico.loading = "lazy";
      cell.appendChild(ico);
    }
    const body = document.createElement("div");
    body.className = "shop-name";
    body.textContent = rawName || "空位";
    cell.appendChild(body);
    if (base && itemSet.has(base)) {
      cell.title = `点击直接把「${base}」加入保留清单`;
      cell.addEventListener("click", () => quickAddGear(base));
    }
    full.appendChild(cell);
  }

  const holderList = $("gear-holder-list");
  if (holderList) {
    holderList.innerHTML = "";
    const holders = c.gear_holders || {};
    const holderItems = c.gear_holder_items || {};
    const keys = Object.keys(holders).sort((a, b) => Number(a) - Number(b));
    const totalUsed = keys.reduce((s, k) => s + Number(holders[k] || 0), 0);
    $("gear-holder-summary").textContent = keys.length
      ? `${keys.length} 位装备仓 ｜ 已存 ${totalUsed} / ${keys.length * 2} 件`
      : "未指定装备仓（点整备席保护格可一键扩容）";
    if (!keys.length) {
      const empH = document.createElement("div");
      empH.className = "op-empty";
      empH.textContent = "推荐把 1～3 号位不动的工具人设为装备仓，想留的装备会自动拖进去保管（卖干员返还）";
      holderList.appendChild(empH);
    } else {
      keys.forEach((k) => {
        const slot = Number(k);
        const cnt = Number(holders[k] || 0);
        const items = Array.isArray(holderItems[k]) ? holderItems[k] : [];
        const audited = state.scannedBench[slot];
        const opName = c.locks[k] || (audited && audited.state === "occupied" ? audited.name : "") || state.bench[slot - 1] || "保护格干员";
        const row = document.createElement("div");
        row.className = "keep-row";
        const left = document.createElement("div");
        left.className = "gear-row-main";
        const b = document.createElement("strong");
        b.textContent = `${slot} 号格 · ${opName}`;
        const s = document.createElement("span");
        s.className = "panel-sub";
        s.textContent = `已存 ${cnt}/2`;
        left.append(b, s);
        if (items.length) {
          const chipWrap = document.createElement("span");
          chipWrap.className = "holder-items-wrap";
          items.forEach((rawItem) => {
            const { base, isElite } = stripEliteName(rawItem);
            const chip = document.createElement("span");
            chip.className = "holder-item-chip" + (isElite ? " is-elite" : "");
            const ci = document.createElement("img");
            ci.src = gearIconUrl(base);
            ci.alt = base;
            ci.loading = "lazy";
            const ct = document.createElement("span");
            ct.textContent = rawItem;
            chip.append(ci, ct);
            chipWrap.appendChild(chip);
          });
          left.appendChild(chipWrap);
        }

        const acts = document.createElement("div");
        acts.className = "holder-row-actions";
        const cyc = document.createElement("button");
        cyc.type = "button";
        cyc.className = "btn btn-subtle btn-sm";
        cyc.textContent = `改件数 (${cnt}/2)`;
        cyc.disabled = state.busy;
        cyc.addEventListener("click", () => {
          const next = (cnt + 1) % 3;
          c.gear_holders[k] = next;
          if (c.gear_holder_items && Array.isArray(c.gear_holder_items[k])) {
            c.gear_holder_items[k] = c.gear_holder_items[k].slice(0, next);
            if (!c.gear_holder_items[k].length) delete c.gear_holder_items[k];
          }
          renderDirty();
          scheduleSave(true);
        });
        const rm = document.createElement("button");
        rm.type = "button";
        rm.className = "btn btn-ghost btn-sm";
        rm.textContent = "取消仓库";
        rm.disabled = state.busy;
        rm.addEventListener("click", () => {
          delete c.gear_holders[k];
          if (c.gear_holder_items) delete c.gear_holder_items[k];
          const trimmed = trimKeepToCap(c);
          renderDirty();
          scheduleSave(true);
          if (trimmed > 0) {
            toast(`已取消 ${slot} 号装备仓，上限变为 ${liveGearCap(c)} 件，清单已自动缩减 ${trimmed} 件适配上限。`);
          }
        });
        acts.append(cyc, rm);
        row.append(left, acts);
        holderList.appendChild(row);
      });
    }
  }

  const list = $("gear-keep-list");
  list.innerHTML = "";
  const buySet = new Set(c.buy_keep || []);
  const entries = Object.entries(c.keep).sort(([a], [b]) => {
    const ma = gearMeta(a);
    const mb = gearMeta(b);
    return (mb.tier || 0) - (ma.tier || 0) || a.localeCompare(b, "zh-CN");
  });
  if (!entries.length) {
    const emp = document.createElement("div");
    emp.className = "op-empty";
    emp.textContent = "保留清单为空：点右上角「+ 选装备（图鉴）」挑选想留或想顺手买的装备";
    list.appendChild(emp);
  } else {
    entries.forEach(([name, qty]) => {
      const m = gearMeta(name);
      const buyable = canShopBuyGear(name);
      const isBuyOn = buyable && buySet.has(name);
      const row = document.createElement("div");
      row.className = "keep-row";

      const main = document.createElement("div");
      main.className = "gear-row-main";

      const icon = document.createElement("img");
      icon.className = "gear-row-icon";
      icon.src = gearIconUrl(name);
      icon.alt = name;
      icon.loading = "lazy";
      main.appendChild(icon);

      const info = document.createElement("div");
      info.className = "gear-row-info";

      const titleLine = document.createElement("div");
      titleLine.className = "gear-row-title-line";
      const b = document.createElement("strong");
      b.textContent = name;
      titleLine.appendChild(b);

      if (m.tier) {
        const tTag = document.createElement("span");
        tTag.className = `gear-tag is-tier-${m.tier}`;
        tTag.textContent = `${ROMAN_TIER[m.tier] || m.tier}阶` + (m.price ? ` · ${m.price}金` : "");
        titleLine.appendChild(tTag);
      } else {
        const tTag = document.createElement("span");
        tTag.className = "gear-tag is-nonshop";
        tTag.textContent = "专属/事件";
        titleLine.appendChild(tTag);
      }

      const mTag = document.createElement("span");
      mTag.className = `gear-tag ${m.can_merge ? "is-merge" : "is-single"}`;
      mTag.textContent = m.can_merge ? "可2合1精锐" : "单件不合";
      titleLine.appendChild(mTag);

      if (!buyable) {
        const nsTag = document.createElement("span");
        nsTag.className = "gear-tag is-nonshop";
        nsTag.textContent = SPECIAL_SHOP_GEAR.has(name) ? "专属策略接管" : "非商店直售";
        titleLine.appendChild(nsTag);
      } else if (isBuyOn && c.buy_gear_enabled && m.can_merge) {
        const bHint = document.createElement("span");
        bHint.className = "gear-tag is-buy-hint";
        bHint.textContent = `买齐 ${qty} 件精锐`;
        titleLine.appendChild(bHint);
      }

      info.appendChild(titleLine);

      if (m.desc) {
        const descEl = document.createElement("div");
        descEl.className = "gear-row-desc";
        descEl.textContent = m.desc;
        descEl.title = m.desc;
        info.appendChild(descEl);
      }
      main.appendChild(info);

      const acts = document.createElement("div");
      acts.className = "keep-row-actions";

      const buySw = document.createElement("label");
      buySw.className = "switch-row buy-inline-switch" + (!buyable ? " is-disabled" : "");
      buySw.title = !buyable
        ? (SPECIAL_SHOP_GEAR.has(name) ? "该消耗品由专属自动逻辑接管" : "非商店 1 号位直售装备，仅可保留掉落")
        : (m.can_merge
            ? `资金≥${c.buy_gear_min_money ?? 20}金时自动购买，2合1直到凑齐 ${qty} 件精锐`
            : `资金≥${c.buy_gear_min_money ?? 20}金时自动购买，凑齐 ${qty} 件即停`);
      const buyChk = document.createElement("input");
      buyChk.type = "checkbox";
      buyChk.dataset.buyKeep = name;
      buyChk.checked = isBuyOn;
      buyChk.disabled = state.busy || !buyable;
      buyChk.addEventListener("change", () => {
        const arr = new Set(c.buy_keep || []);
        if (buyChk.checked) {
          arr.add(name);
          if (!c.buy_gear_enabled) {
            c.buy_gear_enabled = true;
            toast(`已同时开启「资金充足自动买装备」总开关（≥${c.buy_gear_min_money ?? 20}金生效）。`);
          }
        } else {
          arr.delete(name);
        }
        c.buy_keep = Array.from(arr);
        renderDirty();
        scheduleSave(true);
      });
      const buyTrk = document.createElement("span");
      buyTrk.className = "switch-track";
      const buyLbl = document.createElement("span");
      buyLbl.textContent = "顺手买";
      buySw.append(buyChk, buyTrk, buyLbl);
      acts.appendChild(buySw);

      const stepper = document.createElement("div");
      stepper.className = "qty-stepper";
      stepper.setAttribute("aria-label", `调整 ${name} 保留件数`);

      const decBtn = document.createElement("button");
      decBtn.type = "button";
      decBtn.className = "qty-btn";
      decBtn.dataset.keepDec = name;
      decBtn.textContent = "−";
      decBtn.disabled = state.busy || qty <= 1;
      decBtn.addEventListener("click", () => {
        if ((c.keep[name] || 1) <= 1) return;
        c.keep[name] = c.keep[name] - 1;
        renderDirty({ only: ["gear"] });
        scheduleSave(true);
      });

      const valEl = document.createElement("span");
      valEl.className = "qty-val";
      valEl.textContent = `${qty} 件`;

      const incBtn = document.createElement("button");
      incBtn.type = "button";
      incBtn.className = "qty-btn";
      incBtn.dataset.keepInc = name;
      incBtn.textContent = "+";
      incBtn.disabled = state.busy || totalKeep >= curCap;
      incBtn.addEventListener("click", () => {
        const capNow = liveGearCap(c);
        if (totalKeepCount(c) >= capNow) {
          toast(`已达当前容量上限 ${capNow} 件，请先去整备席加设装备仓。`, true);
          return;
        }
        c.keep[name] = (c.keep[name] || 0) + 1;
        renderDirty({ only: ["gear"] });
        scheduleSave(true);
      });

      stepper.append(decBtn, valEl, incBtn);

      const rm = document.createElement("button");
      rm.type = "button";
      rm.className = "icon-btn";
      rm.textContent = "×";
      rm.title = `移出「${name}」`;
      rm.disabled = state.busy;
      rm.addEventListener("click", async () => {
        const ok = await askConfirm("移出装备保留", `不再保留「${name}」吗？开启自动销毁后将自动按 X 清理。`, "移出");
        if (!ok) return;
        delete c.keep[name];
        c.buy_keep = (c.buy_keep || []).filter((x) => x !== name);
        renderDirty();
        scheduleSave(true);
      });

      acts.append(stepper, rm);
      row.append(main, acts);
      list.appendChild(row);
    });
  }
}

export function renderToolsAndLogs() {
  const c = state.config;
  const spd = c.speed_mode || "fast";
  document.querySelectorAll(".speed-segment .seg-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.speed === spd);
    btn.disabled = state.busy;
  });
  const spdDesc = $("speed-mode-desc");
  if (spdDesc) spdDesc.textContent = SPEED_DESC[spd] || "";
  const rMode = c.refresh_mode || "click";
  const rKey = (c.refresh_key || "D").toUpperCase();
  const sKey = (c.sell_key || "X").toUpperCase();
  document.querySelectorAll(".refresh-segment .seg-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.refresh === rMode);
    btn.disabled = state.busy;
    if (btn.dataset.refresh === "key") btn.textContent = `键盘 ${rKey} 键`;
  });
  const rDesc = $("refresh-mode-desc");
  if (rDesc) rDesc.textContent = REFRESH_DESC[rMode] || "";
  const selRKey = $("select-refresh-key");
  if (selRKey) {
    selRKey.value = rKey;
    selRKey.disabled = state.busy;
  }
  const selSKey = $("select-sell-key");
  if (selSKey) {
    selSKey.value = sKey;
    selSKey.disabled = state.busy;
  }
  const rBtn = $("tool-refresh");
  if (rBtn) rBtn.textContent = rMode === "click" ? "实操：测试一次点击刷新" : `实操：测试一次刷新 (${rKey})`;
  const chkUpd = $("tool-check-update");
  if (chkUpd) chkUpd.disabled = state.offline || state.busy || Boolean(state.updateInfo && state.updateInfo.state === "checking");
  $("toggle-turbo").checked = Boolean(c.turbo);
  $("toggle-balance").checked = Boolean(c.balance);
  const skipFreeEl = $("toggle-skip-free");
  if (skipFreeEl) {
    skipFreeEl.checked = Boolean(c.skip_free_check);
    skipFreeEl.disabled = state.busy;
  }
  const lim = $("input-limit");
  if (document.activeElement !== lim) lim.value = c.limit;

  $("log-count").textContent = `${state.logs.length} 条`;
  const box = $("log-viewer");
  const atBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 36;
  box.innerHTML = "";
  state.logs.forEach((item) => {
    const line = document.createElement("div");
    line.className = "log-line" + (item.kind === "error" ? " is-error" : item.kind === "metric" ? " is-metric" : "");
    const t = document.createElement("span");
    t.className = "log-time";
    t.textContent = item.t;
    const txt = document.createElement("span");
    txt.textContent = item.text;
    line.append(t, txt);
    box.appendChild(line);
  });
  if (atBottom) {
    box.scrollTop = box.scrollHeight;
  }
}

export async function clearSlotsWithConfirm(lockKeys, initKeys, summaryLabel) {
  const original = state.config;
  const audit = state.scannedBench;
  const ok = await askConfirm(
    "确认清除旧状态",
    `确认${summaryLabel}并立即保存吗？\n游戏内不会卖人；已确认变空的格会自动恢复可用，未确认变空的格保持不勾选。`,
    "确认清除"
  );
  if (!ok) return;
  if (state.busy || state.config !== original || state.scannedBench !== audit) {
    toast("整备席已变化，取消本次清除，请重新核对。", true);
    return;
  }
  // 成功回包才替换本地状态，失败时保留原有锁格和登记。
  const c = { ...original, locks: { ...original.locks }, initial: { ...original.initial } };
  const freed = Array.from(new Set([...lockKeys, ...initKeys].map(Number))).sort((a, b) => a - b);
  lockKeys.forEach((k) => delete c.locks[k]);
  initKeys.forEach((k) => delete c.initial[k]);

  const slotSet = new Set(c.slots);
  const restored = [];
  freed.forEach((slot) => {
    const e = state.scannedBench[slot];
    const confirmedEmpty = state.bench[slot - 1] === "空位" || (e && e.state === "empty");
    if (confirmedEmpty) {
      slotSet.add(slot);
      restored.push(slot);
    } else if (lockKeys.includes(String(slot))) {
      slotSet.delete(slot);
    }
  });
  c.slots = Array.from(slotSet).sort((a, b) => a - b);

  const msg = `已${summaryLabel}。` + (restored.length ? `已变空的 ${restored.join("、")} 号格已自动恢复勾选。` : "");
  const res = await sendCommand("clear_state", {
    config: c,
    slots: lockKeys.map(Number),
    message: msg,
  });
  renderDirty({ force: true });
  if (res) toast(msg);
}

export function clearOperatorState(name) {
  const c = state.config;
  const lockKeys = Object.entries(c.locks).filter(([, v]) => v === name).map(([k]) => k);
  const initKeys = Object.entries(c.initial).filter(([, v]) => v === name).map(([k]) => k);
  if (!lockKeys.length && !initKeys.length) {
    toast(`${name} 当前没有需要清除的状态。`);
    return;
  }
  clearSlotsWithConfirm(lockKeys, initKeys, `清除「${name}」的旧持有/锁格状态`);
}

export function clearAllState() {
  const c = state.config;
  const lockKeys = Object.keys(c.locks);
  const initKeys = Object.keys(c.initial);
  if (!lockKeys.length && !initKeys.length) {
    toast("当前没有任何已持有登记或精锐锁定状态。");
    return;
  }
  clearSlotsWithConfirm(lockKeys, initKeys, `清空全部 ${initKeys.length} 个持有登记和 ${lockKeys.length} 个精锐锁定`);
}

export function quickAddOperator(listKey, name) {
  const list = state.config[listKey];
  if (list.some((r) => r.name === name)) {
    toast(`「${name}」已在名单中。`);
    return;
  }
  list.push({ name, enabled: true, action: "凑精锐后卖" });
  if (Object.keys(state.scannedBench).length) syncFromAuditCb();
  renderDirty();
  scheduleSave();
  toast(`已添加「${name}」（凑精锐后卖）。`);
}

export async function removeOperator(listKey, idx) {
  const list = state.config[listKey];
  const name = list[idx].name;
  const otherKey = listKey === "targets" ? "earn_targets" : "targets";
  const inOther = state.config[otherKey].some((r) => r.name === name);
  const heldHere = Object.values(state.config.initial).includes(name);
  if (heldHere && !inOther) {
    toast(`「${name}」还有已持有登记，请先点「清状态」再移出。`, true);
    return;
  }
  list.splice(idx, 1);
  renderDirty({ only: ["targets", "shop", "board"] });
  scheduleSave();
  toast(`已移出「${name}」。`);
}
