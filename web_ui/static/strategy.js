/* 一键策略条、策略预检与启动弹窗、叠层耗时与资金测算 */
import {
  $, apiPost, avatarUrl, opMeta, renderDirty, ROMAN_TIER, sendCommand, state, toast,
} from "./state.js";
import { enabledMainStackers } from "./targets.js";

function _formatBondCapsBrief(caps) {
  if (!caps || typeof caps !== "object") return "";
  const entries = Object.entries(caps).filter(([, v]) => Number(v) > 0);
  if (!entries.length) return "";
  return entries.map(([k, v]) => `${k}≤${v}`).join(" · ");
}

function _bondsForStackers(names) {
  const out = [];
  const seen = new Set();
  (names || []).forEach((n) => {
    const m = opMeta(n);
    (m.gain_bonds || []).forEach((b) => {
      if (b && !seen.has(b)) {
        seen.add(b);
        out.push(b);
      }
    });
  });
  return out;
}

function _syncModalBondCapsFromStackers() {
  const bonds = _bondsForStackers(state.modalStackers);
  const next = {};
  bonds.forEach((b) => {
    const prev = state.modalBondCaps[b];
    if (prev && typeof prev === "object") {
      next[b] = { enabled: Boolean(prev.enabled), cap: Math.max(1, Math.min(999, parseInt(prev.cap, 10) || 999)) };
    } else {
      next[b] = { enabled: true, cap: 999 };
    }
  });
  state.modalBondCaps = next;
}

function _collectEnabledBondCaps() {
  const out = {};
  Object.entries(state.modalBondCaps || {}).forEach(([b, row]) => {
    if (row && row.enabled) {
      out[b] = Math.max(1, Math.min(999, parseInt(row.cap, 10) || 999));
    }
  });
  return out;
}

export function setAllModalBondCaps(val) {
  const num = Math.max(1, Math.min(999, parseInt(val, 10) || 999));
  _syncModalBondCapsFromStackers();
  Object.keys(state.modalBondCaps).forEach((b) => {
    state.modalBondCaps[b] = { enabled: true, cap: num };
  });
  renderStrategyModal();
}

export function applyArcane999Preset() {
  const hasLogos = state.stackers.some((s) => s.name === "逻各斯");
  if (!hasLogos) return;
  state.modalStackers = ["逻各斯"];
  state.modalBondCaps = {
    "奥术": { enabled: true, cap: 999 },
    "远见": { enabled: false, cap: 999 },
  };
  if ($("strat-auto-upgrade")) $("strat-auto-upgrade").checked = true;
  renderStrategyModal();
  toast("已切为「只叠 999 奥术」：仅追踪【奥术】满 999 层停机。");
}
export function renderStrategyStrip() {
  const grid = $("strategy-grid");
  if (!grid) return;
  grid.innerHTML = "";
  const curStrat = (state.config && state.config.strategy) || "";
  state.strategies.forEach((s) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "strategy-card"
      + (s.ban_yan ? " is-warn-card" : "")
      + (curStrat === s.id ? " is-active" : "");
    btn.dataset.strategy = s.id;
    btn.disabled = state.busy;

    const top = document.createElement("div");
    top.className = "strategy-card-top";
    const nm = document.createElement("span");
    nm.className = "strategy-card-name";
    nm.textContent = s.name;
    const badge = document.createElement("span");
    badge.className = "strat-pill" + (s.ban_yan ? " is-warn" : "");
    badge.textContent = s.badge;
    top.append(nm, badge);

    const desc = document.createElement("div");
    desc.className = "strategy-card-desc";
    desc.textContent = s.summary;

    btn.append(top, desc);
    btn.addEventListener("click", () => openStrategyModal(s.id));
    grid.appendChild(btn);
  });

  const banner = $("strategy-active-banner");
  const badgeEl = $("strategy-active-badge");
  const descEl = $("strategy-active-desc");
  const meta = state.strategies.find((x) => x.id === curStrat);
  if (!meta) {
    banner.classList.add("hidden");
    return;
  }
  banner.classList.remove("hidden");
  banner.classList.toggle("is-warning", Boolean(meta.ban_yan));
  badgeEl.textContent = meta.name;
  const c = state.config;
  if (curStrat === "gold_99") {
    descEl.textContent = `专注刷金币，达 ${c.stop_money || 99} 金自动清尾停机（诗怀雅 / 黍 / 逻各斯）。`;
  } else if (curStrat === "ban_yan_999") {
    const names = (c.targets || []).filter((r) => r.enabled).map((r) => r.name).join(" / ") || "锏";
    const capBrief = _formatBondCapsBrief(c.bond_caps);
    descEl.textContent = `ban 炎模式（6 本起）：0 远见先买逻各斯冲 150 远见再买「${names}」`
      + (capBrief ? ` ｜ 上限 ${capBrief}` : "") + "，远见 999 自动停买防倒亏。";
  } else {
    const names = (c.targets || []).filter((r) => r.enabled).map((r) => r.name).join(" / ") || "锏";
    const upTxt = c.auto_upgrade_6 ? `攒足+${c.upgrade_buffer || 18}金自动升6本` : "按当前本数直叠";
    const capBrief = _formatBondCapsBrief(c.bond_caps);
    const stopTxt = c.stop_elites
      ? `卖满 ${c.stop_elites} 只精锐停`
      : (capBrief ? `上限 ${capBrief}` : `满 999 层停 / ${state.hotkeys.stop_hotkey} 手动停`);
    descEl.textContent = `目标「${names}」｜ ${upTxt} ｜ ${stopTxt}`;
  }
  $("clear-strategy-btn").disabled = state.busy;
}

export function openStrategyModal(strategyId) {
  const meta = state.strategies.find((s) => s.id === strategyId);
  if (!meta) return;
  state.activeStrategyModal = strategyId;
  const c = state.config;
  if (meta.allow_custom_stackers) {
    const validSet = new Set(state.stackers.map((x) => x.name));
    const existing = (c.targets || []).filter((r) => r.enabled && validSet.has(r.name)).map((r) => r.name);
    state.modalStackers = existing.length ? existing : ["锏"];
    const savedCaps = (c.bond_caps && typeof c.bond_caps === "object") ? c.bond_caps : {};
    const hasSavedCaps = Object.keys(savedCaps).length > 0;
    const initBonds = _bondsForStackers(state.modalStackers);
    state.modalBondCaps = {};
    initBonds.forEach((b) => {
      if (hasSavedCaps) {
        const hit = Object.prototype.hasOwnProperty.call(savedCaps, b);
        state.modalBondCaps[b] = { enabled: hit, cap: hit ? Number(savedCaps[b]) : 999 };
      } else {
        state.modalBondCaps[b] = { enabled: true, cap: 999 };
      }
    });
    const needs6 = state.modalStackers.some((n) => (opMeta(n).tier || 0) >= 6);
    $("strat-auto-upgrade").checked = c.strategy === strategyId ? Boolean(c.auto_upgrade_6) : needs6;
    $("strat-upgrade-buffer").value = c.upgrade_buffer || 18;
    $("strat-stop-elites").value = c.strategy === strategyId ? (c.stop_elites || 0) : 0;
  }
  const estBox = $("strat-estimate-box");
  if (estBox) {
    estBox.classList.add("hidden");
    estBox.innerHTML = "";
  }
  const defLvl = (state.readout && state.readout.shop_level) || (meta.min_tier >= 6 ? 6 : 5);
  if ($("strat-est-level")) $("strat-est-level").value = String(defLvl >= 6 ? 6 : 5);
  $("strategy-modal").classList.remove("hidden");
  if (!state.offline && !state.busy) {
    triggerPreflight(strategyId);
  } else {
    state.preflightLoading = false;
    renderStrategyModal();
  }
}

export function closeStrategyModal() {
  state.activeStrategyModal = null;
  $("strategy-modal").classList.add("hidden");
}

export async function triggerPreflight(strategyId) {
  if (state.offline || state.busy) return;
  state.preflightLoading = true;
  state.preflight = null;
  renderStrategyModal();
  await sendCommand("preflight", { strategy_id: strategyId });
}

export function renderStrategyModal() {
  const sid = state.activeStrategyModal;
  const meta = state.strategies.find((s) => s.id === sid);
  if (!meta) return;

  $("strat-modal-title").textContent = meta.name;
  const badge = $("strat-modal-badge");
  badge.textContent = meta.badge;
  badge.className = "strat-pill" + (meta.ban_yan ? " is-warn" : "");
  $("strat-modal-summary").textContent = meta.summary;

  const warnBox = $("strat-warning-box");
  if (meta.warning) {
    warnBox.textContent = meta.warning;
    warnBox.classList.remove("hidden");
  } else {
    warnBox.classList.add("hidden");
  }

  const condUl = $("strat-conditions");
  condUl.innerHTML = "";
  (meta.conditions || []).forEach((line) => {
    const li = document.createElement("li");
    li.textContent = line;
    condUl.appendChild(li);
  });

  const pfBox = $("strat-preflight-list");
  pfBox.innerHTML = "";
  const addPfRow = (level, text) => {
    const row = document.createElement("div");
    row.className = `preflight-item is-${level}`;
    const ico = document.createElement("span");
    ico.className = "preflight-badge";
    ico.textContent = level === "ok" ? "✓" : level === "warn" ? "!" : level === "error" ? "×" : "i";
    const sp = document.createElement("span");
    sp.textContent = text;
    row.append(ico, sp);
    pfBox.appendChild(row);
  };

  let hasBlockingErr = false;
  if (state.offline) {
    addPfRow("info", "当前处于离线预览模式，无法直连游戏预检；可先调整参数并点「仅载入配置」预览总台效果。");
  } else if (state.preflightLoading) {
    addPfRow("info", "正在只读读取游戏商店本数、升级费用、金币、FREE 与顶部盟约…");
  } else if (state.preflight && state.preflight.strategy_id === sid) {
    const checks = state.preflight.checks || [];
    if (!checks.length) {
      addPfRow("info", "预检已完成，暂未读到明细，可点「重新预检」。");
    } else {
      checks.forEach((ch) => {
        if (ch.level === "error") hasBlockingErr = true;
        addPfRow(ch.level || "info", ch.text || "");
      });
    }
  } else {
    addPfRow("info", "点右上角「重新预检」可只读扫描当前游戏本数、金币与顶部盟约。");
  }
  $("strat-recheck-btn").disabled = state.offline || state.busy;

  const stackSec = $("strat-stacker-section");
  const optSec = $("strat-options-section");
  if (meta.allow_custom_stackers) {
    stackSec.classList.remove("hidden");
    optSec.classList.remove("hidden");
    $("strat-auto-upgrade-wrap").classList.toggle("hidden", !meta.allow_auto_upgrade);
    $("strat-buffer-wrap").classList.toggle("hidden", !meta.allow_auto_upgrade);
    const picked = new Set(state.modalStackers);
    $("strat-stacker-hint").textContent = `已选 ${picked.size} 位（共 ${state.stackers.length} 位）`;
    const sGrid = $("strat-stacker-grid");
    sGrid.innerHTML = "";
    state.stackers.forEach((op) => {
      const tile = document.createElement("button");
      tile.type = "button";
      const isPicked = picked.has(op.name);
      const hasYan = (op.bonds || []).includes("炎");
      tile.className = "stacker-tile" + (isPicked ? " is-picked" : "");
      tile.title = `${op.name}（${ROMAN_TIER[op.tier] || op.tier}阶）· ${op.on_gain || op.gain_bonds.join("/")}`;

      const img = document.createElement("img");
      img.src = avatarUrl(op.name);
      img.alt = op.name;
      img.loading = "lazy";

      const m = document.createElement("div");
      m.className = "stacker-meta";
      const nm = document.createElement("span");
      nm.className = "stacker-name";
      nm.textContent = `${op.name} · ${ROMAN_TIER[op.tier] || op.tier}阶`;
      const sub = document.createElement("span");
      sub.className = "stacker-sub" + (meta.ban_yan && hasYan ? " is-yan-warn" : "");
      sub.textContent = (meta.ban_yan && hasYan ? "[含炎] " : "") + (op.gain_bonds || []).join("/");
      m.append(nm, sub);
      tile.append(img, m);

      if (isPicked) {
        const mk = document.createElement("span");
        mk.className = "avatar-picked-mark";
        mk.textContent = "✓";
        tile.appendChild(mk);
      }

      tile.addEventListener("click", () => {
        const idx = state.modalStackers.indexOf(op.name);
        if (idx >= 0) {
          if (state.modalStackers.length <= 1) {
            toast("请至少保留 1 位 <获得时> 叠层干员。", true);
            return;
          }
          state.modalStackers.splice(idx, 1);
        } else {
          state.modalStackers.push(op.name);
        }
        if (meta.allow_auto_upgrade) {
          const needs6 = state.modalStackers.some((n) => (opMeta(n).tier || 0) >= 6);
          $("strat-auto-upgrade").checked = needs6;
        }
        _syncModalBondCapsFromStackers();
        renderStrategyModal();
      });
      sGrid.appendChild(tile);
    });

    // 按盟约自定义叠层上限列表
    const capSec = $("strat-bond-caps-section");
    const capList = $("strat-bond-caps-list");
    if (capSec && capList) {
      _syncModalBondCapsFromStackers();
      const bonds = Object.keys(state.modalBondCaps);
      capSec.classList.toggle("hidden", bonds.length === 0);
      capList.innerHTML = "";
      bonds.forEach((bname) => {
        const entry = state.modalBondCaps[bname] || { enabled: true, cap: 999 };
        const row = document.createElement("div");
        row.className = "bond-cap-row" + (entry.enabled ? "" : " is-off");

        const chkWrap = document.createElement("label");
        chkWrap.className = "bond-cap-check";
        const chk = document.createElement("input");
        chk.type = "checkbox";
        chk.checked = Boolean(entry.enabled);
        chk.addEventListener("change", () => {
          state.modalBondCaps[bname].enabled = chk.checked;
          row.classList.toggle("is-off", !chk.checked);
          numIn.disabled = !chk.checked;
        });
        const tag = document.createElement("span");
        tag.className = "bond-cap-name";
        tag.textContent = `【${bname}】`;
        chkWrap.append(chk, tag);

        const numWrap = document.createElement("label");
        numWrap.className = "inline-field";
        const numIn = document.createElement("input");
        numIn.type = "number";
        numIn.min = "1";
        numIn.max = "999";
        numIn.value = String(entry.cap || 999);
        numIn.className = "num-input";
        numIn.disabled = !entry.enabled;
        numIn.addEventListener("change", () => {
          const v = Math.max(1, Math.min(999, parseInt(numIn.value, 10) || 999));
          numIn.value = String(v);
          state.modalBondCaps[bname].cap = v;
        });
        const unit = document.createElement("span");
        unit.className = "hint-unit";
        unit.textContent = "层停";
        numWrap.append(numIn, unit);

        const presets = document.createElement("div");
        presets.className = "bond-cap-presets";
        [300, 420, 600, 999].forEach((pv) => {
          const pb = document.createElement("button");
          pb.type = "button";
          pb.className = "preset-chip" + (entry.enabled && entry.cap === pv ? " is-active" : "");
          pb.textContent = String(pv);
          pb.addEventListener("click", () => {
            state.modalBondCaps[bname] = { enabled: true, cap: pv };
            renderStrategyModal();
          });
          presets.appendChild(pb);
        });

        row.append(chkWrap, numWrap, presets);
        capList.appendChild(row);
      });
    }
  } else {
    stackSec.classList.add("hidden");
    optSec.classList.add("hidden");
    const capSec = $("strat-bond-caps-section");
    if (capSec) capSec.classList.add("hidden");
  }

  const launchBtn = $("strat-launch-btn");
  launchBtn.disabled = state.offline || state.busy;
  launchBtn.textContent = state.offline ? "实机已禁用" : (hasBlockingErr ? "忽略红标并强行启动" : "确认并立即启动");
  $("strat-load-btn").disabled = state.busy;
  $("strat-foot-hint").textContent = hasBlockingErr
    ? "预检存在红标项，请先核对本数/空位/FREE；也可先点「仅载入配置」"
    : (meta.allow_custom_stackers ? `当前叠层目标：${state.modalStackers.join("、")}` : "配置后保持整备席空位、装备仓与保留清单不变");
}

export async function applyActiveStrategy(launch) {
  const sid = state.activeStrategyModal;
  const meta = state.strategies.find((s) => s.id === sid);
  if (!meta) return;
  if (launch && state.offline) {
    toast("离线预览模式无法连接游戏，请点「仅载入配置」。", true);
    return;
  }
  const payload = {
    strategy_id: sid,
    launch: Boolean(launch),
    config: state.config,
  };
  if (meta.allow_custom_stackers) {
    payload.stackers = [...state.modalStackers];
    payload.bond_caps = _collectEnabledBondCaps();
    payload.stop_elites = Math.max(0, parseInt($("strat-stop-elites").value, 10) || 0);
    if (meta.allow_auto_upgrade) {
      payload.auto_upgrade_6 = Boolean($("strat-auto-upgrade").checked);
      payload.upgrade_buffer = Math.max(5, parseInt($("strat-upgrade-buffer").value, 10) || 18);
    }
  }
  const res = await sendCommand("apply_strategy", payload);
  if (res && res.ok) {
    closeStrategyModal();
    renderDirty({ force: true });
    toast(launch ? `已启动一键策略「${meta.name}」，请切回游戏！` : `已载入一键策略「${meta.name}」配置到总台。`);
  }
}

export function renderEstimateResult(container, est) {
  if (!container || !est) return;
  container.innerHTML = "";
  container.classList.remove("hidden");

  const title = document.createElement("div");
  title.className = "strat-section-title";
  title.textContent = est.title || "耗时测算结果";
  container.appendChild(title);

  if (Array.isArray(est.compare_vision) && est.compare_vision.length) {
    const grid = document.createElement("div");
    grid.className = "est-compare-grid";
    est.compare_vision.forEach((item, idx) => {
      const card = document.createElement("div");
      card.className = "est-card" + (idx === 0 ? " is-highlight" : "");
      const lb = document.createElement("div");
      lb.className = "est-card-label";
      lb.textContent = item.label;
      const tm = document.createElement("div");
      tm.className = "est-card-time";
      tm.textContent = (item.time && item.time.text) || "—";
      const meta = document.createElement("div");
      meta.className = "est-card-meta";
      const parts = [`预计刷新约 ${item.refreshes || 0} 次`];
      if (item.primary_bond) parts.unshift(`最快达标：【${item.primary_bond}】`);
      if (item.upgrade_sec > 0) parts.push(`含升6本约 ${Math.round(item.upgrade_sec)} 秒`);
      if (item.warmup_sec > 0) parts.push(`含逻各斯冲150远见约 ${Math.round(item.warmup_sec)} 秒`);
      meta.textContent = parts.join(" · ");
      card.append(lb, tm, meta);
      grid.appendChild(card);
    });
    container.appendChild(grid);
  }

  if (Array.isArray(est.per_bond) && est.per_bond.length) {
    const tbl = document.createElement("table");
    tbl.className = "est-bond-table";
    const thead = document.createElement("thead");
    thead.innerHTML = "<tr><th>盟约</th><th>贡献干员</th><th>预计耗时（0远见基准）</th><th>预计刷新</th><th>净耗金币</th></tr>";
    tbl.appendChild(thead);
    const tbody = document.createElement("tbody");
    est.per_bond.forEach((b) => {
      const tr = document.createElement("tr");
      const td1 = document.createElement("td");
      td1.textContent = `【${b.bond}】`;
      const td2 = document.createElement("td");
      td2.textContent = (b.operators || []).join("、");
      const td3 = document.createElement("td");
      td3.textContent = (b.time && b.time.text) || "—";
      const td4 = document.createElement("td");
      td4.textContent = b.reachable ? `约 ${b.refreshes} 次` : "—";
      const td5 = document.createElement("td");
      td5.textContent = b.reachable ? `约 ${b.net_gold} 金` : "—";
      tr.append(td1, td2, td3, td4, td5);
      tbody.appendChild(tr);
    });
    tbl.appendChild(tbody);
    container.appendChild(tbl);
  }

  if (Array.isArray(est.tips) && est.tips.length) {
    const ul = document.createElement("ul");
    ul.className = "est-tips";
    est.tips.forEach((t) => {
      const li = document.createElement("li");
      li.textContent = t;
      ul.appendChild(li);
    });
    container.appendChild(ul);
  }
}

export async function runStrategyEstimate() {
  const sid = state.activeStrategyModal;
  const meta = state.strategies.find((s) => s.id === sid);
  if (!meta) return;
  const ro = (state.preflight && state.preflight.readout) || state.readout || {};
  const lvl = parseInt($("strat-est-level").value, 10) || (ro.shop_level || (meta.min_tier >= 6 ? 6 : 5));
  const syns = ro.synergies || {};
  const enabledCaps = Object.values(_collectEnabledBondCaps());
  const targetStacks = enabledCaps.length ? Math.max(...enabledCaps) : 999;
  const payload = {
    strategy_id: sid,
    stackers: meta.allow_custom_stackers ? [...state.modalStackers] : [],
    shop_level: lvl,
    start_vision: syns["远见"] !== undefined ? syns["远见"] : null,
    start_money: ro.money !== undefined ? ro.money : null,
    target_stacks: targetStacks,
    ban_yan: Boolean(meta.ban_yan),
    upgrade_cost: ro.upgrade_cost || 12,
    upgrade_buffer: meta.allow_auto_upgrade ? (parseInt($("strat-upgrade-buffer").value, 10) || 18) : 18,
  };
  try {
    const res = await apiPost("/api/estimate", payload);
    const box = $("strat-estimate-box");
    renderEstimateResult(box, res.estimate);
    box.scrollIntoView({ behavior: "smooth", block: "nearest" });
  } catch (err) {
    toast(err.message, true);
  }
}

export function openEstimateModal() {
  const picked = enabledMainStackers();
  state.estModalStackers = picked.length ? picked : ["锏"];
  const ro = state.readout || {};
  const maxTier = Math.max(...state.estModalStackers.map((n) => opMeta(n).tier || 0), 5);
  $("est-level").value = String(ro.shop_level ? (ro.shop_level >= 6 ? 6 : 5) : (maxTier >= 6 ? 6 : 5));
  $("est-start-stacks").value = "0";
  $("est-target-stacks").value = "999";
  $("est-start-money").value = String(ro.money !== undefined && ro.money !== null ? ro.money : 12);
  $("est-ban-yan").checked = state.config.strategy === "ban_yan_999";

  const bar = $("est-preset-bar");
  bar.innerHTML = "";
  state.estimatePresets.forEach((p) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "preset-chip";
    btn.textContent = p.label;
    btn.addEventListener("click", () => {
      state.estModalStackers = [...(p.stackers || ["锏"])];
      $("est-level").value = String(p.shop_level || 6);
      $("est-ban-yan").checked = Boolean(p.ban_yan);
      $("est-start-stacks").value = "0";
      $("est-target-stacks").value = "999";
      $("est-start-money").value = p.ban_yan ? "6" : "12";
      runModalEstimate();
    });
    bar.appendChild(btn);
  });
  $("estimate-modal").classList.remove("hidden");
  runModalEstimate();
}

export function closeEstimateModal() {
  $("estimate-modal").classList.add("hidden");
}

export async function runModalEstimate() {
  const ro = state.readout || {};
  const syns = ro.synergies || {};
  const banYan = Boolean($("est-ban-yan").checked);
  const payload = {
    strategy_id: banYan ? "ban_yan_999" : "stack_999",
    stackers: [...state.estModalStackers],
    shop_level: parseInt($("est-level").value, 10) || 6,
    start_vision: syns["远见"] !== undefined ? syns["远见"] : null,
    start_money: parseInt($("est-start-money").value, 10) || 0,
    current_bond_stacks: parseInt($("est-start-stacks").value, 10) || 0,
    target_stacks: Math.max(1, parseInt($("est-target-stacks").value, 10) || 999),
    ban_yan: banYan,
  };
  $("est-foot-info").textContent = `当前测算干员：${state.estModalStackers.join(" + ")}`;
  try {
    const res = await apiPost("/api/estimate", payload);
    renderEstimateResult($("est-modal-result"), res.estimate);
  } catch (err) {
    toast(err.message, true);
  }
}
